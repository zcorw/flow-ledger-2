"""Private original-byte storage, accounting links and coherent backup tests."""

import base64
import hashlib
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.security import SESSION_COOKIE_NAME
from app.db.session import get_session_factory
from app.main import app
from app.models.audit import AuditLog
from app.models.expense import Expense
from app.models.receipt import Receipt
from app.models.user import User
from app.services.auth import create_session
from app.services.backup import (
    build_backup_payload,
    restore_backup_payload,
    validate_backup_payload,
)
from tests.test_expenses import bootstrap
from tests.test_receipt import provider, synthetic_image  # noqa: F401

URL = "/api/v1/expenses/receipt-recognition"
pytestmark = pytest.mark.usefixtures("provider")


def test_suggestion_migration_preserves_old_receipts(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    url = f"sqlite+pysqlite:///{(tmp_path / 'archive.db').as_posix()}"
    monkeypatch.setattr(get_settings(), "database_url", url)
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "alembic"))
    command.upgrade(config, "0017_oidc_identities")
    engine = create_engine(url)
    image = synthetic_image()
    with engine.begin() as db:
        db.execute(
            text(
                "INSERT INTO receipts (id,user_id,original_image,mime_type,byte_length,sha256,"
                "status,amount,expense_date,currency_code,merchant,warnings,failure_code,"
                "created_at,updated_at) VALUES (:id,:uid,:image,'image/png',:size,:hash,"
                "'recognized','15','2026-11-01','JPY','Old','[]','',"
                "CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
            ),
            {
                "id": uuid.uuid4().hex,
                "uid": uuid.uuid4().hex,
                "image": image,
                "size": len(image),
                "hash": hashlib.sha256(image).hexdigest(),
            },
        )
    command.upgrade(config, "0018_receipt_suggestions")
    with engine.connect() as db:
        assert db.execute(
            text("SELECT original_image,suggested_category,suggested_account_id FROM receipts")
        ).one() == (image, None, None)
    command.downgrade(config, "0017_oidc_identities")
    with engine.connect() as db:
        assert db.scalar(text("SELECT original_image FROM receipts")) == image
    engine.dispose()


def upload(client, raw, mime="image/png"):
    return client.post(URL, headers={"Content-Type": mime, "X-Receipt-Upload": "1"}, content=raw)


@pytest.mark.parametrize(
    ("fmt", "mime"), [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")]
)
def test_original_survives_recognition_byte_for_byte_and_is_private(client, fmt, mime):
    bootstrap(client)
    raw = synthetic_image(fmt)
    response = upload(client, raw, mime)
    assert response.status_code == 200
    assert set(response.json()) == {
        "amount",
        "expenseDate",
        "currencyCode",
        "merchant",
        "warnings",
        "category",
        "accountId",
        "accountName",
    }
    receipt_id = str(uuid.UUID(response.headers["X-Receipt-Id"]))
    metadata = client.get("/api/v1/receipts/" + receipt_id).json()
    assert metadata["status"] == "recognized"
    assert metadata["sha256"] == hashlib.sha256(raw).hexdigest()
    assert metadata["expenseId"] is None
    image = client.get(f"/api/v1/receipts/{receipt_id}/image")
    assert image.content == raw
    assert image.headers["content-type"] == mime
    assert image.headers["cache-control"] == "private, no-store"
    with TestClient(app) as anonymous:
        assert anonymous.get(f"/api/v1/receipts/{receipt_id}/image").status_code == 401
        assert anonymous.get("/api/v1/receipts").status_code == 401
    assert client.get("/api/v1/expenses").json()["total"] == 0
    assert "original_image" not in client.get("/api/v1/receipts").text


def test_expense_link_replay_and_backups_keep_the_original(client):
    bootstrap(client)
    raw = synthetic_image()
    receipt_id = upload(client, raw).headers["X-Receipt-Id"]
    payload = {
        "expenseDate": "2026-11-01",
        "amount": "1234",
        "currencyCode": "JPY",
        "merchant": "合成商户",
        "requestKey": str(uuid.uuid4()),
        "source": "receipt_ocr",
        "receiptId": receipt_id,
    }
    created = client.post("/api/v1/expenses", json=payload)
    assert created.status_code == 201
    expense_id = created.json()["id"]
    assert created.json()["receipt_id"] == receipt_id
    assert client.post("/api/v1/expenses", json=payload).json()["id"] == expense_id
    assert (
        client.post(
            "/api/v1/expenses", json={**payload, "requestKey": str(uuid.uuid4())}
        ).status_code
        == 409
    )
    assert client.get("/api/v1/receipts/" + receipt_id).json()["expenseId"] == expense_id
    # Old clients omit receiptId when editing: the existing relation survives.
    fields = {key: payload[key] for key in ("expenseDate", "amount", "currencyCode", "merchant")}
    assert (
        client.put("/api/v1/expenses/" + expense_id, json=fields).json()["receipt_id"] == receipt_id
    )
    with get_session_factory()() as db:
        user_id = db.scalar(select(User.id))
        backup = build_backup_payload(db, user_id)
        assert backup["version"] == 3
        assert base64.b64decode(backup["tables"]["receipts"][0]["original_image"]) == raw
        validate_backup_payload(backup)
        db.get(Receipt, uuid.UUID(receipt_id)).original_image = b"changed"
        db.flush()
        restore_backup_payload(db, user_id, backup)
        db.commit()
        assert db.get(Receipt, uuid.UUID(receipt_id)).original_image == raw
        assert db.get(Expense, uuid.UUID(expense_id)).receipt_id == uuid.UUID(receipt_id)
        backup["tables"]["receipts"][0]["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="校验"):
            validate_backup_payload(backup)


def test_failed_recognition_keeps_original_but_invalid_images_do_not_create_records(
    client, request
):
    bootstrap(client)
    assert upload(client, b"not an image").status_code == 422
    assert client.get("/api/v1/receipts").json()["total"] == 0
    request.getfixturevalue("provider")["status"] = 502
    raw = synthetic_image()
    response = upload(client, raw)
    assert response.status_code == 502
    receipt_id = response.json()["error"]["details"][-1]["receiptId"]
    assert client.get(f"/api/v1/receipts/{receipt_id}/image").content == raw
    assert client.get("/api/v1/receipts").json()["items"][0]["status"] == "failed"
    assert client.get("/api/v1/expenses").json()["total"] == 0


def test_other_signed_in_owner_cannot_read_or_link_private_original(client, monkeypatch):
    bootstrap(client)
    receipt_id = upload(client, synthetic_image()).headers["X-Receipt-Id"]
    with get_session_factory()() as db:
        original = db.scalar(select(User))
        other = User(
            id=uuid.uuid4(),
            email="another@example.com",
            display_name="Another owner",
            password_hash=original.password_hash,
        )
        db.add(other)
        token = create_session(db, other)
        db.commit()
    monkeypatch.setattr("app.api.expenses.enabled_currency_codes", lambda db, user: {"JPY"})
    with TestClient(app) as other_client:
        other_client.cookies.set(SESSION_COOKIE_NAME, token)
        assert other_client.get(f"/api/v1/receipts/{receipt_id}").status_code == 404
        assert other_client.get(f"/api/v1/receipts/{receipt_id}/image").status_code == 404
        assert other_client.get("/api/v1/receipts").json()["total"] == 0
        response = other_client.post(
            "/api/v1/expenses",
            json={
                "expenseDate": "2026-11-17",
                "amount": "42",
                "currencyCode": "JPY",
                "receiptId": receipt_id,
                "requestKey": str(uuid.uuid4()),
            },
        )
        assert response.status_code == 404


def test_failed_original_commit_never_calls_paid_provider(client, monkeypatch, request):
    bootstrap(client)
    original_commit = Session.commit

    def reject_original(db):
        if any(isinstance(item, Receipt) for item in db.new):
            raise SQLAlchemyError("private-image-data-must-not-leak")
        return original_commit(db)

    monkeypatch.setattr(Session, "commit", reject_original)
    response = upload(client, synthetic_image())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "RECEIPT_ARCHIVE_FAILED"
    assert "private-image-data" not in response.text
    assert request.getfixturevalue("provider")["calls"] == []
    assert client.get("/api/v1/receipts").json()["total"] == 0


def test_archive_rate_limit_rejects_before_persisting_another_image(client, monkeypatch):
    bootstrap(client)
    monkeypatch.setattr(get_settings(), "receipt_requests_per_minute", 1)
    assert upload(client, synthetic_image()).status_code == 200
    assert upload(client, synthetic_image()).status_code == 429
    assert client.get("/api/v1/receipts").json()["total"] == 1


def _seed_receipt(db: Session, user_id: uuid.UUID, *, status: str, merchant: str = "") -> uuid.UUID:
    raw = b"synthetic-image-bytes"
    row = Receipt(
        user_id=user_id,
        original_image=raw,
        mime_type="image/png",
        byte_length=len(raw),
        sha256=hashlib.sha256(raw).hexdigest(),
        status=status,
        merchant=merchant,
    )
    db.add(row)
    db.flush()
    return row.id


def test_receipt_list_filters_unlinked_failed_linked_and_drafts(client):
    bootstrap(client)
    with get_session_factory()() as db:
        user_id = db.scalar(select(User.id))
        failed_unlinked = _seed_receipt(db, user_id, status="failed", merchant="失败未入账")
        recognizing_unlinked = _seed_receipt(
            db, user_id, status="recognizing", merchant="卡住识别中"
        )
        recognized_unlinked = _seed_receipt(
            db, user_id, status="recognized", merchant="已识别未入账"
        )
        draft_unlinked = _seed_receipt(db, user_id, status="recognized", merchant="草稿商户")
        db.get(Receipt, draft_unlinked).draft_revision = 1
        db.get(Receipt, draft_unlinked).draft_values = {"merchant": "草稿商户"}

        linked_active = _seed_receipt(db, user_id, status="recognized", merchant="已关联")
        linked_deleted = _seed_receipt(db, user_id, status="failed", merchant="软删仍占位")
        db.add_all(
            [
                Expense(
                    user_id=user_id,
                    receipt_id=linked_active,
                    expense_date=date(2026, 11, 1),
                    amount="100",
                    currency_code="JPY",
                    category="food",
                    request_key=uuid.uuid4(),
                    request_hash="a" * 64,
                ),
                Expense(
                    user_id=user_id,
                    receipt_id=linked_deleted,
                    expense_date=date(2026, 11, 2),
                    amount="200",
                    currency_code="JPY",
                    category="food",
                    request_key=uuid.uuid4(),
                    request_hash="b" * 64,
                    deleted_at=datetime(2026, 11, 3, tzinfo=UTC),
                ),
            ]
        )
        db.commit()

    def ids(params: dict[str, str] | None = None) -> set[uuid.UUID]:
        res = client.get("/api/v1/receipts", params=params or {})
        assert res.status_code == 200
        return {uuid.UUID(item["id"]) for item in res.json()["items"]}

    assert ids() == {
        failed_unlinked,
        recognizing_unlinked,
        recognized_unlinked,
        draft_unlinked,
        linked_active,
        linked_deleted,
    }
    assert ids({"linked": "false"}) == {
        failed_unlinked,
        recognizing_unlinked,
        recognized_unlinked,
        draft_unlinked,
    }
    assert ids({"linked": "true"}) == {linked_active, linked_deleted}
    assert ids({"status": "failed"}) == {failed_unlinked, linked_deleted}
    assert ids({"status": "failed", "linked": "false"}) == {failed_unlinked}
    assert ids({"status": "recognizing"}) == {recognizing_unlinked}
    assert ids({"drafts": "true"}) == {draft_unlinked}


def test_web_single_and_batch_delete_ownership_atomicity_and_audit(client):
    bootstrap(client)
    with get_session_factory()() as db:
        owner = db.scalar(select(User))
        failed_id = _seed_receipt(db, owner.id, status="failed")
        recognizing_id = _seed_receipt(db, owner.id, status="recognizing")
        recognized_id = _seed_receipt(db, owner.id, status="recognized")
        draft_id = _seed_receipt(db, owner.id, status="recognized")
        db.get(Receipt, draft_id).draft_revision = 2
        db.get(Receipt, draft_id).draft_values = {"merchant": "未入账草稿"}

        linked_active_id = _seed_receipt(db, owner.id, status="recognized")
        linked_soft_deleted_id = _seed_receipt(db, owner.id, status="failed")
        db.add_all(
            [
                Expense(
                    user_id=owner.id,
                    receipt_id=linked_active_id,
                    expense_date=date(2026, 11, 1),
                    amount="50",
                    currency_code="JPY",
                    category="food",
                    request_key=uuid.uuid4(),
                    request_hash="c" * 64,
                ),
                Expense(
                    user_id=owner.id,
                    receipt_id=linked_soft_deleted_id,
                    expense_date=date(2026, 11, 2),
                    amount="60",
                    currency_code="JPY",
                    category="food",
                    request_key=uuid.uuid4(),
                    request_hash="d" * 64,
                    deleted_at=datetime(2026, 11, 3, tzinfo=UTC),
                ),
            ]
        )

        other = User(
            id=uuid.uuid4(),
            email="other-web-delete@example.com",
            display_name="Other",
            password_hash=owner.password_hash,
        )
        db.add(other)
        db.flush()
        other_receipt_id = _seed_receipt(db, other.id, status="failed")
        other_token = create_session(db, other)
        db.commit()

    # Unauthenticated requests are rejected.
    with TestClient(app) as anonymous:
        assert anonymous.delete(f"/api/v1/receipts/{failed_id}").status_code == 401
        assert (
            anonymous.post(
                "/api/v1/receipts/batch-delete", json={"receiptIds": [str(failed_id)]}
            ).status_code
            == 401
        )

    # Another user cannot single-delete or batch-delete the owner's receipts atomically.
    with TestClient(app) as other_client:
        other_client.cookies.set(SESSION_COOKIE_NAME, other_token)
        assert other_client.delete(f"/api/v1/receipts/{failed_id}").status_code == 404
        atomic_404 = other_client.post(
            "/api/v1/receipts/batch-delete",
            json={"receiptIds": [str(other_receipt_id), str(failed_id)]},
        )
        assert atomic_404.status_code == 404
        assert atomic_404.json()["error"]["code"] == "RECEIPT_NOT_FOUND"
        assert other_client.get("/api/v1/receipts").json()["total"] == 1

    # Single delete works for failed unlinked receipt and returns no-store.
    single = client.delete(f"/api/v1/receipts/{failed_id}")
    assert single.status_code == 204
    assert single.headers["cache-control"] == "no-store"
    assert client.delete(f"/api/v1/receipts/{failed_id}").status_code == 404

    # Linked receipts (active or soft-deleted expense) block both single and atomic batch delete.
    for linked_id in (linked_active_id, linked_soft_deleted_id):
        res_single = client.delete(f"/api/v1/receipts/{linked_id}")
        assert res_single.status_code == 409
        assert res_single.json()["error"]["code"] == "RECEIPT_ALREADY_LINKED"

        res_batch = client.post(
            "/api/v1/receipts/batch-delete",
            json={"receiptIds": [str(recognized_id), str(linked_id)]},
        )
        assert res_batch.status_code == 409
        assert res_batch.json()["error"]["code"] == "RECEIPT_ALREADY_LINKED"
        assert res_batch.json()["error"]["details"] == [{"receiptId": str(linked_id)}]
        # Atomic guarantee: recognized_id was NOT deleted when batch failed.
        assert client.get(f"/api/v1/receipts/{recognized_id}").status_code == 200

    # Validation rejects empty batch or extra fields.
    assert client.post("/api/v1/receipts/batch-delete", json={"receiptIds": []}).status_code == 422
    assert (
        client.post(
            "/api/v1/receipts/batch-delete",
            json={"receiptIds": [str(recognized_id)], "extra": 1},
        ).status_code
        == 422
    )

    # Batch delete deduplicates repeated IDs and removes unlinked receipts.
    batch = client.post(
        "/api/v1/receipts/batch-delete",
        json={
            "receiptIds": [
                str(recognizing_id),
                str(recognized_id),
                str(draft_id),
                str(recognized_id),
            ]
        },
    )
    assert batch.status_code == 200
    assert batch.headers["cache-control"] == "no-store"
    assert batch.json() == {
        "deletedCount": 3,
        "deletedIds": [str(recognizing_id), str(recognized_id), str(draft_id)],
    }
    assert client.get("/api/v1/receipts").json()["total"] == 2

    with get_session_factory()() as db:
        logs = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "receipt.deleted")
            .order_by(AuditLog.created_at.asc())
        ).all()
        assert len(logs) == 4
        assert {log.entity_id for log in logs} == {
            failed_id,
            recognizing_id,
            recognized_id,
            draft_id,
        }
        assert all(
            log.entity_type == "receipt" and "original_image" not in str(log.after_data)
            for log in logs
        )


def test_delete_unlinked_receipts_handles_concurrent_fk_integrity_error(client, monkeypatch):
    bootstrap(client)
    with get_session_factory()() as db:
        owner_id = db.scalar(select(User.id))
        receipt_id = _seed_receipt(db, owner_id, status="recognized")
        db.commit()

    def raise_integrity_error(_db):
        raise IntegrityError("DELETE", {}, Exception("fk_expenses_receipt"))

    monkeypatch.setattr(Session, "commit", raise_integrity_error)
    response = client.delete(f"/api/v1/receipts/{receipt_id}")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "RECEIPT_ALREADY_LINKED"
