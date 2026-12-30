"""Tests for asynchronous receipt recognition job submission and polling."""

import asyncio
import hashlib
import io
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import select

from app.api import expenses
from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.session import get_session_factory
from app.main import app
from app.models.receipt import Receipt
from app.schemas.receipt import ReceiptCandidate
from app.services import receipt_device as devices
from app.services import receipt_job
from tests.test_expenses import bootstrap
from tests.test_receipt_devices import BASE, grant


def _png_bytes(color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 90), color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def job_rig(client, monkeypatch):
    receipt_job.reset_runtime_state()
    bootstrap(client)
    clock = [datetime(2026, 12, 30, 5, 0, tzinfo=UTC)]
    monkeypatch.setattr(devices, "now", lambda: clock[0])
    monkeypatch.setattr(get_settings(), "app_base_url", "https://ledger.example")
    monkeypatch.setattr(get_settings(), "ai_api_key", SecretStr("synthetic-never-sent"))
    calls = []
    gate = {"delay": 0.0, "error": None, "merchant": "SEIYU 本八幡店"}

    async def fake_recognize(image, settings, owner):
        calls.append((image, owner))
        if gate["delay"] > 0:
            await asyncio.sleep(gate["delay"])
        if gate["error"] is not None:
            raise gate["error"]
        return ReceiptCandidate(
            amount="1280",
            expenseDate="2026-12-30",
            currencyCode="",
            merchant=gate["merchant"],
            warnings=[],
        )

    monkeypatch.setattr(expenses, "recognize_receipt", fake_recognize)
    with TestClient(app) as device:
        yield client, device, clock, calls, gate
    receipt_job.reset_runtime_state()


def _submit(device, token, image=None, request_key=None):
    headers = {
        "Authorization": "Bearer " + token,
        "Content-Type": "image/png",
        "X-Receipt-Upload": "1",
    }
    if request_key is not None:
        headers["X-Receipt-Request-Key"] = request_key
    return device.post(
        BASE + "/receipt-recognition/jobs",
        headers=headers,
        content=image if image is not None else _png_bytes(),
    )


def _poll_until_done(device, token, receipt_id, timeout_s=3.0):
    deadline = time.monotonic() + timeout_s
    seen = []
    while time.monotonic() < deadline:
        resp = device.get(
            f"{BASE}/receipt-recognition/jobs/{receipt_id}",
            headers={"Authorization": "Bearer " + token},
        )
        seen.append((resp.status_code, resp.json()))
        if resp.status_code == 200:
            return resp, seen
        time.sleep(0.03)
    raise AssertionError(f"job {receipt_id} did not finish in {timeout_s}s; seen={seen}")


def test_async_job_submit_poll_progress_and_autofill_institution_label(job_rig):
    owner, device, _, calls, gate = job_rig
    # Create an institution with default "资产账户" and a prior expense so autofill populates it.
    inst = owner.post(
        "/api/v1/institutions",
        json={"name": "PayPay", "institutionType": "cash", "canBePaymentAccount": True},
    )
    assert inst.status_code == 201
    acc = owner.post(
        "/api/v1/accounts",
        json={
            "name": "资产账户",
            "accountType": "cash_wallet",
            "institutionId": inst.json()["id"],
        },
    )
    assert acc.status_code == 201
    exp = owner.post(
        "/api/v1/expenses",
        json={
            "amount": "980",
            "currencyCode": "JPY",
            "category": "groceries",
            "expenseDate": "2026-12-29",
            "merchant": "SEIYU 本八幡店",
            "accountId": acc.json()["id"],
            "note": "",
            "requestKey": str(uuid.uuid4()),
        },
    )
    assert exp.status_code == 201

    token = grant((owner, device, None, None))["accessToken"]
    gate["delay"] = 0.12
    req_key = str(uuid.uuid4())
    image = _png_bytes("white")

    started = _submit(device, token, image=image, request_key=req_key)
    assert started.status_code == 202
    assert started.headers["cache-control"] == "no-store"
    body = started.json()
    receipt_id = body["receiptId"]
    assert started.headers["x-receipt-id"] == receipt_id
    assert body["status"] == "recognizing"
    assert body["stage"] == "queued"
    assert body["progress"] == 30
    assert body["pollIntervalMs"] == 1000

    # Re-submitting with the same request key is idempotent (same receiptId, no duplicate AI call).
    replay = _submit(device, token, image=image, request_key=req_key)
    assert replay.status_code in {200, 202}
    assert replay.json()["receiptId"] == receipt_id

    # Re-submitting a different image with the same request key is rejected with 409.
    conflict = _submit(device, token, image=_png_bytes("black"), request_key=req_key)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    final_resp, seen = _poll_until_done(device, token, receipt_id)
    assert any(status == 202 and item["status"] == "recognizing" for status, item in seen)
    assert final_resp.status_code == 200
    assert final_resp.headers["x-receipt-id"] == receipt_id
    done = final_resp.json()
    assert done["status"] == "recognized"
    assert done["stage"] == "recognized"
    assert done["progress"] == 100
    assert done["candidate"]["amount"] == "1280"
    assert done["candidate"]["merchant"] == "SEIYU 本八幡店"
    assert done["candidate"]["currencyCode"] == "JPY"
    assert done["candidate"]["category"] == "groceries"
    assert done["candidate"]["accountId"] == acc.json()["id"]
    assert done["candidate"]["accountName"] == "PayPay"
    assert len(calls) == 1

    # Re-submitting after completion still replays the finished job cleanly.
    post_replay = _submit(device, token, image=image, request_key=req_key)
    assert post_replay.status_code == 200
    assert post_replay.json()["receiptId"] == receipt_id
    assert post_replay.json()["status"] == "recognized"
    assert len(calls) == 1


def test_async_job_surfaces_provider_failure_cleanly_while_archiving_original(job_rig):
    owner, device, _, calls, gate = job_rig
    token = grant((owner, device, None, None))["accessToken"]
    gate["error"] = ApiError(422, "RECEIPT_NOT_FOUND", "未识别到单张有效票据，请换图或手工录入")

    started = _submit(device, token)
    assert started.status_code == 202
    receipt_id = started.json()["receiptId"]

    final_resp, _ = _poll_until_done(device, token, receipt_id)
    assert final_resp.status_code == 200
    done = final_resp.json()
    assert done["status"] == "failed"
    assert done["stage"] == "failed"
    assert done["progress"] == 100
    assert done["candidate"] is None
    assert done["error"]["code"] == "RECEIPT_NOT_FOUND"
    assert "未识别到" in done["error"]["message"]
    assert len(calls) == 1

    with get_session_factory()() as db:
        row = db.scalar(select(Receipt).where(Receipt.id == uuid.UUID(receipt_id)))
        assert row is not None
        assert row.status == "failed"
        assert row.failure_code == "RECEIPT_NOT_FOUND"


def test_async_job_auth_validation_and_stale_recovery(job_rig, monkeypatch):
    owner, device, _, _, _ = job_rig
    token = grant((owner, device, None, None))["accessToken"]

    # Unauthenticated poll and submit are rejected.
    assert device.post(BASE + "/receipt-recognition/jobs", content=b"x").status_code == 401
    assert device.get(f"{BASE}/receipt-recognition/jobs/{uuid.uuid4()}").status_code == 401

    # Invalid request key returns 422.
    bad_key = _submit(device, token, request_key="not-a-uuid")
    assert bad_key.status_code == 422

    # Missing AI key rejects immediately with 503 without archiving.
    monkeypatch.setattr(get_settings(), "ai_api_key", SecretStr(""))
    unconfigured = _submit(device, token)
    assert unconfigured.status_code == 503
    assert unconfigured.json()["error"]["code"] == "RECEIPT_NOT_CONFIGURED"
    with get_session_factory()() as db:
        assert db.scalars(select(Receipt)).all() == []

    # Unknown receipt ID returns 404.
    missing = device.get(
        f"{BASE}/receipt-recognition/jobs/{uuid.uuid4()}",
        headers={"Authorization": "Bearer " + token},
    )
    assert missing.status_code == 404

    # Stale orphaned recognizing row converges to failed/RECEIPT_INTERRUPTED.
    raw = _png_bytes("white")
    stale_id = uuid.uuid4()
    with get_session_factory()() as db:
        owner_id = db.scalar(select(Receipt.user_id))
        if owner_id is None:
            from app.models.user import User

            owner_id = db.scalar(select(User.id))
        stale_row = Receipt(
            id=stale_id,
            user_id=owner_id,
            original_image=raw,
            mime_type="image/png",
            byte_length=len(raw),
            sha256=hashlib.sha256(raw).hexdigest(),
            status="recognizing",
            created_at=datetime.now(UTC) - timedelta(minutes=5),
            updated_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        db.add(stale_row)
        db.commit()

    stale_resp = device.get(
        f"{BASE}/receipt-recognition/jobs/{stale_id}",
        headers={"Authorization": "Bearer " + token},
    )
    assert stale_resp.status_code == 200
    assert stale_resp.json()["status"] == "failed"
    assert stale_resp.json()["error"]["code"] == "RECEIPT_INTERRUPTED"
