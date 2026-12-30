"""Asynchronous receipt recognition jobs with polling status & stage progress."""

import asyncio
import contextlib
import hashlib
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.concurrency import run_in_threadpool

from app.api import expenses as expenses_api
from app.core.config import Settings, get_settings
from app.core.errors import ApiError
from app.db.session import get_engine, get_session_factory
from app.models.asset import Account
from app.models.common import utc_now
from app.models.institution import Institution
from app.models.receipt import Receipt
from app.models.receipt_device import ReceiptDevice
from app.schemas.receipt import (
    ReceiptCandidate,
    ReceiptJobError,
    ReceiptRecognitionJobResponse,
)
from app.services import receipt_device as devices
from app.services import receipt_field_review
from app.services.receipt import MAX_IMAGE_BYTES, normalize_image, reserve_archive
from app.services.receipt_autofill import autofill_from_history

logger = logging.getLogger("app.receipt_job")

POLL_INTERVAL_MS = 1000
REQUEST_KEY_TTL_SECONDS = 15 * 60
JOB_STATE_TTL_SECONDS = 30 * 60
MAX_TRACKED_KEYS = 1024

_FAILURE_MESSAGES: dict[str, str] = {
    "RECEIPT_NOT_FOUND": "未识别到单张有效票据，请换图或手工录入",
    "RECEIPT_NOT_CONFIGURED": "收据识别尚未配置，请联系管理员或手工录入",
    "RECEIPT_BUSY": "识别服务正忙，请稍后再试",
    "RECEIPT_RATE_LIMIT": "识别次数过多，请稍后再试或手工录入",
    "RECEIPT_PROVIDER_CONFIG": "识别服务密钥或模型不可用，请联系管理员",
    "RECEIPT_PROVIDER_LIMIT": "识别服务额度或速率受限，请稍后再试",
    "RECEIPT_PROVIDER_ERROR": "识别服务暂不可用，请稍后再试或手工录入",
    "RECEIPT_CONNECTION": "无法连接识别服务，请稍后再试或手工录入",
    "RECEIPT_TIMEOUT": "识别超时，未自动重试；可手工录入或稍后重试",
    "RECEIPT_INVALID_RESULT": "识别结果无效，请换图或手工录入",
    "RECEIPT_INCOMPLETE": "识别未完成，请换图或手工录入",
    "RECEIPT_REFUSED": "此图片无法识别，请换图或手工录入",
    "RECEIPT_INTERRUPTED": "识别任务已中断，请重试或手工录入",
}


@dataclass
class _JobState:
    stage: str
    started_at: float
    updated_at: float
    error_message: str = ""


_active_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
_job_states: dict[uuid.UUID, _JobState] = {}
_request_keys: dict[tuple[uuid.UUID, str], tuple[uuid.UUID, str, float]] = {}
_static_pool_lock = threading.Lock()


def _db_guard():
    """Serialize DB access only when SQLite :memory: StaticPool shares one connection."""
    if isinstance(get_engine().pool, StaticPool):
        return _static_pool_lock
    return contextlib.nullcontext()


@contextlib.contextmanager
def db_session():
    with _db_guard():
        with get_session_factory()() as session:
            yield session


def reset_runtime_state() -> None:
    """Clear in-memory job tracking (for isolated unit tests)."""
    for task in list(_active_tasks.values()):
        if not task.done():
            task.cancel()
    _active_tasks.clear()
    _job_states.clear()
    _request_keys.clear()


def _prune_tracking(now_mono: float) -> None:
    for key, (_, _, created_at) in list(_request_keys.items()):
        if now_mono - created_at > REQUEST_KEY_TTL_SECONDS:
            _request_keys.pop(key, None)
    while len(_request_keys) > MAX_TRACKED_KEYS:
        oldest = min(_request_keys.items(), key=lambda item: item[1][2])[0]
        _request_keys.pop(oldest, None)
    for receipt_id, state in list(_job_states.items()):
        if (
            receipt_id not in _active_tasks
            and now_mono - state.updated_at > JOB_STATE_TTL_SECONDS
        ):
            _job_states.pop(receipt_id, None)


def _failure_message(code: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    return _FAILURE_MESSAGES.get(code, "识别失败，请重试或手工录入")


def _stage_progress(stage: str, elapsed_ms: int) -> tuple[str, int]:
    if stage == "queued":
        return "后端已收到照片，等待AI识别…", 30
    if stage == "autofilling":
        return "正在参考历史单据补全…", 93
    elapsed_s = max(0.0, elapsed_ms / 1000.0)
    progress = min(88, 35 + int(53 * (1.0 - math.exp(-elapsed_s / 14.0))))
    label = "AI识别耗时较长，仍在处理中…" if elapsed_s >= 20 else "AI正在识别票据…"
    return label, progress


def _resolve_account_suggestion(
    db: Session, user_id: uuid.UUID, account_id: uuid.UUID | None
) -> tuple[str, str]:
    if account_id is None:
        return "", ""
    row = db.execute(
        receipt_field_review.payment_accounts(user_id)
        .with_only_columns(Account.id, Account.name, Institution.name)
        .outerjoin_from(
            Account,
            Institution,
            (Institution.id == Account.institution_id) & (Institution.user_id == user_id),
        )
        .where(Account.id == account_id)
    ).first()
    if row is None:
        return "", ""
    matched_id, name, institution = row
    return str(matched_id), receipt_field_review.account_label(name, institution)


def _elapsed_ms_for(receipt: Receipt, state: _JobState | None) -> int:
    if state is not None:
        return max(0, int((time.monotonic() - state.started_at) * 1000))
    created = receipt.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return max(0, int((utc_now() - created).total_seconds() * 1000))


def _set_stage(receipt_id: uuid.UUID, stage: str, *, error_message: str = "") -> None:
    now_mono = time.monotonic()
    existing = _job_states.get(receipt_id)
    if existing is None:
        _job_states[receipt_id] = _JobState(
            stage=stage, started_at=now_mono, updated_at=now_mono, error_message=error_message
        )
    else:
        existing.stage = stage
        existing.updated_at = now_mono
        if error_message:
            existing.error_message = error_message


def _persist_job_failure(receipt_id: uuid.UUID, user_id: uuid.UUID, code: str) -> None:
    try:
        with db_session() as db:
            row = db.scalar(
                select(Receipt).where(
                    Receipt.id == receipt_id, Receipt.user_id == user_id
                )
            )
            if row is not None and row.status == "recognizing":
                row.status = "failed"
                row.failure_code = code
                db.commit()
    except SQLAlchemyError:
        logger.exception(
            "receipt.job.persist_failure_error",
            extra={"receipt_id": str(receipt_id)},
        )


def _persist_job_success(
    receipt_id: uuid.UUID, user_id: uuid.UUID, result: ReceiptCandidate
) -> None:
    with db_session() as db:
        row = db.scalar(
            select(Receipt).where(
                Receipt.id == receipt_id, Receipt.user_id == user_id
            )
        )
        if row is None or row.status != "recognizing":
            return
        enriched = autofill_from_history(
            db, user_id, result, exclude_receipt_id=row.id
        )
        row.status = "recognized"
        row.amount = enriched.amount
        row.expense_date = enriched.expenseDate
        row.currency_code = enriched.currencyCode
        row.merchant = enriched.merchant
        row.suggested_category = enriched.category or None
        row.suggested_account_id = (
            uuid.UUID(enriched.accountId) if enriched.accountId else None
        )
        row.warnings = enriched.warnings
        db.commit()


async def _run_job(
    receipt_id: uuid.UUID,
    user_id: uuid.UUID,
    image: bytes,
    settings: Settings,
) -> None:
    _set_stage(receipt_id, "recognizing")
    try:
        result = await expenses_api.recognize_receipt(image, settings, str(user_id))
    except BaseException as failure:
        code = failure.code if isinstance(failure, ApiError) else "RECEIPT_INTERRUPTED"
        message = (
            failure.message if isinstance(failure, ApiError) else _failure_message(code)
        )
        if not isinstance(failure, ApiError):
            logger.exception(
                "receipt.job.failed",
                extra={"receipt_id": str(receipt_id), "failure_code": code},
            )
        await run_in_threadpool(_persist_job_failure, receipt_id, user_id, code)
        _set_stage(receipt_id, "failed", error_message=message)
        if isinstance(failure, asyncio.CancelledError):
            raise
        return

    _set_stage(receipt_id, "autofilling")
    try:
        await run_in_threadpool(_persist_job_success, receipt_id, user_id, result)
        _set_stage(receipt_id, "recognized")
    except BaseException:
        logger.exception(
            "receipt.job.save_error",
            extra={"receipt_id": str(receipt_id)},
        )
        await run_in_threadpool(
            _persist_job_failure, receipt_id, user_id, "RECEIPT_INTERRUPTED"
        )
        _set_stage(
            receipt_id,
            "failed",
            error_message=_failure_message("RECEIPT_INTERRUPTED"),
        )


def get_recognition_job(
    db: Session,
    user_id: uuid.UUID,
    receipt_id: uuid.UUID,
    *,
    settings: Settings | None = None,
) -> tuple[int, ReceiptRecognitionJobResponse]:
    settings = settings or get_settings()
    db.expire_all()
    row = db.scalar(
        select(Receipt).where(Receipt.id == receipt_id, Receipt.user_id == user_id)
    )
    if row is None:
        raise ApiError(404, "RECEIPT_NOT_FOUND", "单据不存在")
    state = _job_states.get(receipt_id)
    elapsed_ms = _elapsed_ms_for(row, state)

    if row.status == "recognized":
        account_id, account_name = _resolve_account_suggestion(
            db, user_id, row.suggested_account_id
        )
        candidate = ReceiptCandidate(
            amount=row.amount,
            expenseDate=row.expense_date,
            currencyCode=row.currency_code,
            merchant=row.merchant,
            warnings=list(row.warnings or []),
            category=row.suggested_category or "",
            accountId=account_id,
            accountName=account_name,
        )
        return 200, ReceiptRecognitionJobResponse(
            receiptId=str(row.id),
            status="recognized",
            stage="recognized",
            stageLabel="识别完成",
            progress=100,
            pollIntervalMs=0,
            elapsedMs=elapsed_ms,
            candidate=candidate,
        )

    if row.status == "failed":
        code = row.failure_code or "RECEIPT_INTERRUPTED"
        message = _failure_message(code, state.error_message if state else "")
        return 200, ReceiptRecognitionJobResponse(
            receiptId=str(row.id),
            status="failed",
            stage="failed",
            stageLabel="识别失败",
            progress=100,
            pollIntervalMs=0,
            elapsedMs=elapsed_ms,
            error=ReceiptJobError(code=code, message=message),
        )

    stale_limit_ms = max(settings.receipt_timeout_seconds + 30.0, 90.0) * 1000.0
    if receipt_id not in _active_tasks and (
        elapsed_ms > stale_limit_ms or (state is not None and state.stage == "failed")
    ):
        row.status = "failed"
        row.failure_code = "RECEIPT_INTERRUPTED"
        db.commit()
        return 200, ReceiptRecognitionJobResponse(
            receiptId=str(row.id),
            status="failed",
            stage="failed",
            stageLabel="识别失败",
            progress=100,
            pollIntervalMs=0,
            elapsedMs=elapsed_ms,
            error=ReceiptJobError(
                code="RECEIPT_INTERRUPTED",
                message=_failure_message("RECEIPT_INTERRUPTED"),
            ),
        )

    stage = (
        state.stage
        if state and state.stage in {"queued", "recognizing", "autofilling"}
        else "recognizing"
    )
    stage_label, progress = _stage_progress(stage, elapsed_ms)
    return 202, ReceiptRecognitionJobResponse(
        receiptId=str(row.id),
        status="recognizing",
        stage=stage,
        stageLabel=stage_label,
        progress=progress,
        pollIntervalMs=POLL_INTERVAL_MS,
        elapsedMs=elapsed_ms,
    )


async def submit_recognition_job(
    request: Request,
    grant: ReceiptDevice,
    db: Session,
    reauthorize: Callable[[], ReceiptDevice],
) -> tuple[int, ReceiptRecognitionJobResponse]:
    if request.headers.get("x-receipt-upload") != "1":
        raise ApiError(400, "RECEIPT_UPLOAD_HEADER", "请从票据识别入口上传")
    settings = get_settings()
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise ApiError(415, "RECEIPT_IMAGE_TYPE", "仅支持 PNG、JPEG、WebP 图片")

    raw_key = (request.headers.get("x-receipt-request-key") or "").strip()
    request_key = ""
    if raw_key:
        try:
            request_key = str(uuid.UUID(raw_key))
        except ValueError:
            raise ApiError(422, "DEVICE_BODY_INVALID", "请求标识无效") from None

    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_IMAGE_BYTES:
            raise ApiError(413, "RECEIPT_IMAGE_SIZE", "图片须为 1 字节至 8 MB")
        raw.extend(chunk)
    raw_bytes = bytes(raw)
    digest = hashlib.sha256(raw_bytes).hexdigest()

    now_mono = time.monotonic()
    _prune_tracking(now_mono)
    user_id = grant.user_id

    if request_key:
        existing = _request_keys.get((user_id, request_key))
        if existing is not None:
            existing_id, existing_digest, _ = existing
            if existing_digest != digest:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该请求标识已用于不同照片")
            row = db.scalar(
                select(Receipt).where(Receipt.id == existing_id, Receipt.user_id == user_id)
            )
            if row is not None:
                return get_recognition_job(db, user_id, existing_id, settings=settings)

    if not settings.ai_api_key.get_secret_value().strip():
        raise ApiError(503, "RECEIPT_NOT_CONFIGURED", "收据识别尚未配置，请联系管理员或手工录入")

    image = await run_in_threadpool(normalize_image, raw_bytes, content_type)
    grant = reauthorize()
    reserve_archive(str(user_id), settings.receipt_requests_per_minute)

    receipt = Receipt(
        id=uuid.uuid4(),
        user_id=user_id,
        original_image=raw_bytes,
        mime_type=content_type,
        byte_length=len(raw_bytes),
        sha256=digest,
        status="recognizing",
    )
    db.add(receipt)
    grant.last_used_at = devices.now()
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "RECEIPT_ARCHIVE_FAILED", "原图保存失败，请稍后重试") from None

    receipt_id = receipt.id
    if request_key:
        _request_keys[(user_id, request_key)] = (receipt_id, digest, now_mono)
    _job_states[receipt_id] = _JobState(
        stage="queued", started_at=now_mono, updated_at=now_mono
    )
    task = asyncio.create_task(_run_job(receipt_id, user_id, image, settings))
    _active_tasks[receipt_id] = task
    task.add_done_callback(lambda _done, rid=receipt_id: _active_tasks.pop(rid, None))

    stage_label, progress = _stage_progress("queued", 0)
    return 202, ReceiptRecognitionJobResponse(
        receiptId=str(receipt_id),
        status="recognizing",
        stage="queued",
        stageLabel=stage_label,
        progress=progress,
        pollIntervalMs=POLL_INTERVAL_MS,
        elapsedMs=0,
    )
