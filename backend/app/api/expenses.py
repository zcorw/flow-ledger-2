import hashlib
import json
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import CurrentAuthDependency
from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.session import get_db
from app.models.asset import Account
from app.models.audit import AuditLog
from app.models.common import utc_now
from app.models.expense import Expense
from app.models.fx import FxRate
from app.models.institution import Institution
from app.models.receipt import Receipt
from app.schemas.asset import AccountResponse
from app.schemas.expense import (
    ExpenseAccountResponse,
    ExpenseCategory,
    ExpenseCreate,
    ExpenseFields,
    ExpenseResponse,
)
from app.schemas.receipt import ReceiptCandidate
from app.services.expense_export import build_expenses_xml
from app.services.fx import enabled_currency_codes, historical_rate_query
from app.services.receipt import (
    MAX_IMAGE_BYTES,
    normalize_image,
    receipt_configuration,
    recognize_receipt,
    reserve_archive,
)
from app.services.receipt_autofill import autofill_from_history

router = APIRouter()
DbDependency = Annotated[Session, Depends(get_db)]


@router.get("/receipt-recognition")
def receipt_status(auth: CurrentAuthDependency):
    return receipt_configuration(get_settings())


@router.post("/receipt-recognition", response_model=ReceiptCandidate)
async def receipt_recognition(
    request: Request,
    response: Response,
    auth: CurrentAuthDependency,
    db: DbDependency,
    x_receipt_upload: Annotated[str | None, Header()] = None,
):
    return await recognize_receipt_request(
        request, str(auth.user.id), x_receipt_upload, db=db, response=response
    )


async def recognize_receipt_request(
    request: Request,
    user_id: str,
    x_receipt_upload: str | None,
    reauthorize: Callable[[], None] = lambda: None,
    *,
    db: Session | None = None,
    response: Response | None = None,
):
    # A non-simple header requires CORS preflight, preventing cross-site form uploads.
    if x_receipt_upload != "1":
        raise ApiError(400, "RECEIPT_UPLOAD_HEADER", "请从票据识别入口上传")
    settings = get_settings()
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"image/png", "image/jpeg", "image/webp"}:
        raise ApiError(415, "RECEIPT_IMAGE_TYPE", "仅支持 PNG、JPEG、WebP 图片")
    # Raw bounded streaming avoids multipart uploads spooling private images to disk.
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_IMAGE_BYTES:
            raise ApiError(413, "RECEIPT_IMAGE_SIZE", "图片须为 1 字节至 8 MB")
        raw.extend(chunk)
    image = await run_in_threadpool(normalize_image, bytes(raw), content_type)
    reauthorize()
    # The unmounted, isolated capability experiment has no database. Both
    # production routes supply db/response and always archive valid originals.
    if db is None:
        return await recognize_receipt(image, settings, user_id)
    reserve_archive(user_id, settings.receipt_requests_per_minute)
    receipt = Receipt(
        id=uuid.uuid4(),
        user_id=uuid.UUID(user_id),
        original_image=bytes(raw),
        mime_type=content_type,
        byte_length=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        status="recognizing",
    )
    db.add(receipt)
    try:
        db.commit()  # The private original is durable before any paid recognition call.
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "RECEIPT_ARCHIVE_FAILED", "原图保存失败，请稍后重试") from None
    receipt_id = receipt.id
    try:
        result = await recognize_receipt(image, settings, user_id)
        reauthorize()
    except BaseException as failure:
        receipt.status = "failed"
        receipt.failure_code = (
            failure.code if isinstance(failure, ApiError) else "RECEIPT_INTERRUPTED"
        )
        db.commit()
        if isinstance(failure, ApiError):
            raise ApiError(
                failure.status_code,
                failure.code,
                failure.message,
                [*failure.details, {"receiptId": str(receipt_id)}],
            ) from None
        raise
    result = autofill_from_history(
        db, uuid.UUID(user_id), result, exclude_receipt_id=receipt.id
    )
    receipt.status = "recognized"
    receipt.amount, receipt.expense_date = result.amount, result.expenseDate
    receipt.currency_code, receipt.merchant = result.currencyCode, result.merchant
    receipt.suggested_category = result.category or None
    receipt.suggested_account_id = uuid.UUID(result.accountId) if result.accountId else None
    receipt.warnings = result.warnings
    db.commit()
    if response is not None:
        response.headers["X-Receipt-Id"] = str(receipt_id)
        response.headers["Cache-Control"] = "no-store"
    return result


def _owned(db: Session, user_id: uuid.UUID, entity_id: uuid.UUID) -> Expense:
    item = db.scalar(
        select(Expense).where(
            Expense.id == entity_id, Expense.user_id == user_id, Expense.deleted_at.is_(None)
        )
    )
    if item is None:
        raise ApiError(404, "EXPENSE_NOT_FOUND", "开销记录不存在")
    return item


def _validate_links(
    db: Session, user_id: uuid.UUID, payload: ExpenseFields, previous: Expense | None = None
) -> None:
    if payload.currency_code not in enabled_currency_codes(db, user_id) and (
        previous is None or previous.currency_code != payload.currency_code
    ):
        raise ApiError(400, "CURRENCY_NOT_ENABLED", "请先在设置中启用该币种")
    if payload.account_id is not None and not db.scalar(
        select(Account.id).where(Account.id == payload.account_id, Account.user_id == user_id)
    ):
        raise ApiError(404, "ACCOUNT_NOT_FOUND", "关联账户不存在")
    if payload.account_id is not None and (
        previous is None or previous.account_id != payload.account_id
    ):
        linked_account = db.scalar(select(Account).where(Account.id == payload.account_id))
        eligible = linked_account.institution_id is None or db.scalar(
            select(Institution.can_be_payment_account).where(
                Institution.id == linked_account.institution_id,
                Institution.user_id == user_id,
            )
        ) is True
        if not eligible:
            raise ApiError(400, "ACCOUNT_NOT_PAYMENT_ELIGIBLE", "该机构不可作为支付账户")
    if payload.receipt_id is not None:
        receipt = db.scalar(
            select(Receipt).where(Receipt.id == payload.receipt_id, Receipt.user_id == user_id)
        )
        if receipt is None:
            raise ApiError(404, "RECEIPT_NOT_FOUND", "关联单据不存在")
        linked = db.scalar(select(Expense).where(Expense.receipt_id == payload.receipt_id))
        if linked is not None and (previous is None or linked.id != previous.id):
            raise ApiError(409, "RECEIPT_ALREADY_LINKED", "该单据已关联开销记录")


def _data(item: Expense) -> dict:
    return ExpenseResponse.model_validate(item).model_dump(mode="json", by_alias=False)


def _request_hash(payload: ExpenseCreate) -> str:
    values = payload.model_dump(mode="json", exclude={"request_key", "allow_duplicate"})
    if values.get("receipt_id") is None:
        values.pop("receipt_id", None)  # Preserve replay hashes for pre-attachment clients.
    values["amount"] = str(payload.amount.quantize(Decimal("0.000001")))
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _replay(item: Expense, digest: str) -> Expense:
    if item.request_hash != digest:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该请求已用于不同内容，请重新开始录入")
    if item.deleted_at is not None:
        raise ApiError(409, "EXPENSE_ALREADY_DELETED", "该请求对应的开销已删除，请重新开始录入")
    return item


@router.get("/accounts", response_model=list[ExpenseAccountResponse])
def expense_accounts(auth: CurrentAuthDependency, db: DbDependency):
    rows = db.execute(
        select(Account, Institution.name, Institution.can_be_payment_account)
        .outerjoin(
            Institution,
            (Institution.id == Account.institution_id) & (Institution.user_id == auth.user.id),
        )
        .where(Account.user_id == auth.user.id)
        .order_by(Institution.name, Account.name, Account.id)
    )
    return [
        ExpenseAccountResponse(
            **AccountResponse.model_validate(account).model_dump(),
            institution_name=institution_name,
            can_be_payment_account=account.institution_id is None or eligible is True,
        )
        for account, institution_name, eligible in rows
    ]


@router.get("/export.xml")
def export_expenses_xml(
    auth: CurrentAuthDependency,
    db: DbDependency,
    start_date: Annotated[date | None, Query(alias="startDate")] = None,
    end_date: Annotated[date | None, Query(alias="endDate")] = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    category: ExpenseCategory | None = None,
) -> Response:
    if start_date and end_date and start_date > end_date:
        raise ApiError(400, "INVALID_DATE_RANGE", "开始日期不能晚于结束日期")
    exported = build_expenses_xml(
        db,
        auth.user.id,
        base_currency=get_settings().base_currency,
        start_date=start_date,
        end_date=end_date,
        currency=currency,
        category=category,
    )
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="expense.exported",
            entity_type="expense",
            after_data={
                "format": "xml",
                "rowCount": exported.row_count,
                "startDate": start_date.isoformat() if start_date else None,
                "endDate": end_date.isoformat() if end_date else None,
                "currency": currency,
                "category": category,
            },
        )
    )
    db.commit()
    return Response(
        content=exported.content,
        media_type="application/xml; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{exported.filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("")
def list_expenses(
    auth: CurrentAuthDependency,
    db: DbDependency,
    start_date: Annotated[date | None, Query(alias="startDate")] = None,
    end_date: Annotated[date | None, Query(alias="endDate")] = None,
    currency: Annotated[str | None, Query(pattern=r"^[A-Z]{3}$")] = None,
    category: ExpenseCategory | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    if start_date and end_date and start_date > end_date:
        raise ApiError(400, "INVALID_DATE_RANGE", "开始日期不能晚于结束日期")
    statement = select(Expense).where(Expense.user_id == auth.user.id, Expense.deleted_at.is_(None))
    if start_date:
        statement = statement.where(Expense.expense_date >= start_date)
    if end_date:
        statement = statement.where(Expense.expense_date <= end_date)
    if currency:
        statement = statement.where(Expense.currency_code == currency)
    if category:
        statement = statement.where(Expense.category == category)
    base = get_settings().base_currency
    rate_query = historical_rate_query(base, Expense.currency_code, Expense.expense_date)
    # Fetch rates in the same query, but keep arithmetic in Decimal even on SQLite.
    aggregates = db.execute(
        statement.with_only_columns(
            Expense.expense_date,
            Expense.currency_code,
            Expense.category,
            Expense.amount,
            rate_query.with_only_columns(FxRate.rate_to_base).scalar_subquery(),
        )
    )
    totals: dict[str, Decimal] = defaultdict(Decimal)
    days: dict[tuple, Decimal] = defaultdict(Decimal)
    categories: dict[str, Decimal | None] = defaultdict(Decimal)
    missing_rates: dict[str, date] = {}
    count = 0
    with localcontext() as context:
        context.prec = 50  # Both the amount and the rate may have 20 significant digits.
        for day, code, cat, amount, rate in aggregates:
            count += 1
            totals[code] += amount
            days[(day.isoformat(), code)] += amount
            if code == base:
                rate = Decimal(1)
            if rate is None or rate <= 0:
                missing_rates[code] = min(day, missing_rates.get(code, day))
                categories[cat] = None
            elif categories[cat] is not None:
                categories[cat] += amount * rate

        # Round once per category so the displayed rows add up to the grand total.
        # JPY is the only supported currency without fractional units.
        minor_unit = Decimal("1") if base == "JPY" else Decimal("0.01")
        base_total = Decimal(0).quantize(minor_unit)
        for cat, subtotal in categories.items():
            if subtotal is not None:
                rounded = subtotal.quantize(minor_unit, rounding=ROUND_HALF_UP)
                categories[cat] = rounded
                base_total += rounded
    items = db.scalars(
        statement.order_by(
            Expense.expense_date.desc(), Expense.created_at.desc(), Expense.id.desc()
        )
        .offset(offset)
        .limit(limit)
    )
    return {
        "items": [_data(item) for item in items],
        "total": count,
        "base_total": {"currency": base, "amount": None if missing_rates else str(base_total)},
        "missing_rates": [
            {"currency": code, "date": day.isoformat()}
            for code, day in sorted(missing_rates.items())
        ],
        "totals": [
            {"currency": code, "amount": str(amount)} for code, amount in sorted(totals.items())
        ],
        "by_day": [
            {"date": day, "currency": code, "amount": str(amount)}
            for (day, code), amount in sorted(days.items(), reverse=True)
        ],
        "by_category": [
            {
                "category": cat,
                "currency": base,
                "amount": str(amount) if amount is not None else None,
            }
            for cat, amount in sorted(categories.items())
        ],
    }


@router.post("", response_model=ExpenseResponse, status_code=201, response_model_by_alias=False)
def create_expense(
    payload: ExpenseCreate, auth: CurrentAuthDependency, db: DbDependency, response: Response
):
    return create_expense_for_user(payload, auth.user.id, db, response)


def create_expense_for_user(
    payload: ExpenseCreate, user_id: uuid.UUID, db: Session, response: Response
):
    digest = _request_hash(payload)
    previous = db.scalar(
        select(Expense).where(
            Expense.user_id == user_id, Expense.request_key == payload.request_key
        )
    )
    if previous:
        response.status_code = 200
        return _replay(previous, digest)
    _validate_links(db, user_id, payload)
    duplicate = db.scalar(
        select(Expense.id)
        .where(
            Expense.user_id == user_id,
            Expense.deleted_at.is_(None),
            Expense.expense_date == payload.expense_date,
            Expense.amount == payload.amount,
            Expense.currency_code == payload.currency_code,
            Expense.merchant == payload.merchant,
        )
        .limit(1)
    )
    if duplicate and not payload.allow_duplicate:
        # A same-key concurrent request may commit between the first lookup and
        # the duplicate query. Return its result rather than a false warning.
        winner = db.scalar(
            select(Expense).where(
                Expense.user_id == user_id, Expense.request_key == payload.request_key
            )
        )
        if winner is not None:
            response.status_code = 200
            return _replay(winner, digest)
        raise ApiError(
            409, "POSSIBLE_DUPLICATE", "同日存在相同币种、金额和商户的记录，请核对后确认仍保存"
        )
    item = Expense(
        id=uuid.uuid4(),
        user_id=user_id,
        request_hash=digest,
        **payload.model_dump(exclude={"allow_duplicate"}),
    )
    db.add(item)
    try:
        db.flush()
        db.add(
            AuditLog(
                user_id=user_id,
                action="expense.create",
                entity_type="expense",
                entity_id=item.id,
                after_data=_data(item),
            )
        )
        db.commit()
    except IntegrityError:
        # The DB unique constraint arbitrates concurrent requests, including retries.
        db.rollback()
        winner = db.scalar(
            select(Expense).where(
                Expense.user_id == user_id, Expense.request_key == payload.request_key
            )
        )
        if winner is None:
            if payload.receipt_id is not None and db.scalar(
                select(Expense.id).where(Expense.receipt_id == payload.receipt_id)
            ):
                raise ApiError(409, "RECEIPT_ALREADY_LINKED", "该单据已关联开销记录") from None
            raise
        response.status_code = 200
        return _replay(winner, digest)
    return item


@router.put("/{entity_id}", response_model=ExpenseResponse, response_model_by_alias=False)
def update_expense(
    entity_id: uuid.UUID, payload: ExpenseFields, auth: CurrentAuthDependency, db: DbDependency
):
    item = _owned(db, auth.user.id, entity_id)
    _validate_links(db, auth.user.id, payload, item)
    before = _data(item)
    updates = payload.model_dump()
    if "receipt_id" not in payload.model_fields_set:
        updates.pop("receipt_id", None)
    for key, value in updates.items():
        setattr(item, key, value)
    db.flush()
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="expense.update",
            entity_type="expense",
            entity_id=item.id,
            before_data=before,
            after_data=_data(item),
        )
    )
    db.commit()
    return item


@router.delete("/{entity_id}", status_code=204)
def delete_expense(entity_id: uuid.UUID, auth: CurrentAuthDependency, db: DbDependency):
    item = _owned(db, auth.user.id, entity_id)
    db.add(
        AuditLog(
            user_id=auth.user.id,
            action="expense.delete",
            entity_type="expense",
            entity_id=item.id,
            before_data=_data(item),
        )
    )
    item.deleted_at = utc_now()
    db.commit()
    return Response(status_code=204)
