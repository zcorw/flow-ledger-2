"""Conservative history-based autofill tests for web and device receipt recognition."""

import hashlib
import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app.db.session import get_session_factory
from app.models.asset import Account
from app.models.expense import Expense
from app.models.institution import Institution
from app.models.receipt import Receipt
from app.models.user import User
from app.schemas.receipt import ReceiptCandidate
from app.services.backup import (
    build_backup_payload,
    restore_backup_payload,
    validate_backup_payload,
)
from app.services.receipt_autofill import _account_label, autofill_from_history
from tests.test_expenses import bootstrap
from tests.test_receipt import HEADERS, URL, response_body, synthetic_image
from tests.test_receipt_devices import BASE, grant, upload

pytest_plugins = ["tests.test_receipt", "tests.test_receipt_devices"]


def test_glasses_label_keeps_unassigned_names_and_fits_device_review():
    assert _account_label("现金钱包", None) == "现金钱包"
    assert _account_label("乙银行", "乙银行") == "乙银行"
    assert _account_label("资产账户", "银" * 149 + "💳") == "银" * 149
    assert _account_label("卡" * 150, "乙银行") == "乙银行 · " + "卡" * 144


def _create_account(
    client,
    *,
    name: str,
    institution_name: str | None = None,
    can_be_payment_account: bool = True,
    is_active: bool = True,
) -> dict:
    institution = client.post(
        "/api/v1/institutions",
        json={
            "name": institution_name or f"{name}机构",
            "institutionType": "bank",
            "canBePaymentAccount": can_be_payment_account,
        },
    ).json()
    return client.post(
        "/api/v1/accounts",
        json={
            "name": name,
            "accountType": "savings",
            "institutionId": institution["id"],
            "isActive": is_active,
        },
    ).json()


def _add_expense(
    client,
    *,
    merchant: str,
    currency: str = "JPY",
    category: str = "groceries",
    account_id: str | None = None,
    expense_date: str = "2026-11-01",
    amount: str = "500",
    note: str = "历史备注",
) -> dict:
    res = client.post(
        "/api/v1/expenses",
        json={
            "expenseDate": expense_date,
            "amount": amount,
            "currencyCode": currency,
            "category": category,
            "merchant": merchant,
            "accountId": account_id,
            "note": note,
            "requestKey": str(uuid.uuid4()),
        },
    )
    assert res.status_code == 201
    return res.json()


def test_web_recognition_autofills_blank_stable_fields_without_touching_amount_or_date(
    client, provider
):
    bootstrap(client)
    wallet = _create_account(client, name="常用支付卡")
    _add_expense(
        client,
        merchant="lawson渋谷店",
        currency="JPY",
        category="groceries",
        account_id=wallet["id"],
        expense_date="2026-10-15",
        amount="999",
        note="绝不能复制的备注",
    )

    provider["body"] = response_body(
        amount=None,
        expense_date=None,
        currency_code=None,
        merchant="LAWSON 渋谷店",
    )
    res = client.post(URL, headers=HEADERS, content=synthetic_image())
    assert res.status_code == 200
    body = res.json()
    assert body["amount"] == ""
    assert body["expenseDate"] == ""
    assert body["currencyCode"] == "JPY"
    assert body["category"] == "groceries"
    assert body["accountId"] == wallet["id"]
    assert body["accountName"] == "常用支付卡机构 · 常用支付卡"
    assert "币种不明确，请手工选择。" not in body["warnings"]
    assert any(
        "已参考过往近似单据（lawson渋谷店）补全币种、分类、支付账户" in w
        for w in body["warnings"]
    )

    receipt_id = res.headers["X-Receipt-Id"]
    archived = client.get(f"/api/v1/receipts/{receipt_id}").json()
    assert archived["currencyCode"] == "JPY"
    assert archived["draftRevision"] == 0
    assert client.get("/api/v1/expenses").json()["total"] == 1


def test_autofill_priority_expenses_over_receipts_and_never_overwrites_ocr(client):
    bootstrap(client)
    older_acc = _create_account(client, name="旧账户")
    newer_acc = _create_account(client, name="新账户")

    # Older expense has account; newer expense has category but no account.
    _add_expense(
        client,
        merchant="星巴克",
        currency="CNY",
        category="food",
        account_id=older_acc["id"],
        expense_date="2026-10-01",
    )
    _add_expense(
        client,
        merchant="星巴克",
        currency="CNY",
        category="entertainment",
        account_id=None,
        expense_date="2026-11-05",
    )

    # Also seed a receipt draft for another merchant with no expense yet.
    with get_session_factory()() as db:
        owner_id = db.scalar(select(User.id))
        draft_receipt = Receipt(
            user_id=owner_id,
            original_image=b"img",
            mime_type="image/png",
            byte_length=3,
            sha256=hashlib.sha256(b"img").hexdigest(),
            status="recognized",
            merchant="草稿咖啡馆",
            currency_code="CNY",
            draft_revision=1,
            draft_values={
                "merchant": "草稿咖啡馆",
                "currencyCode": "JPY",
                "category": "food",
                "accountId": newer_acc["id"],
                "accountName": newer_acc["name"],
                "amount": "320",
                "expenseDate": "2026-11-10",
                "note": "草稿备注",
            },
        )
        db.add(draft_receipt)
        db.commit()

        # OCR already recognized USD -> must NOT be overwritten by CNY from history.
        res1 = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="45",
                expenseDate="2026-11-20",
                currencyCode="USD",
                merchant="星巴克",
                warnings=[],
            ),
        )
        assert res1.currencyCode == "USD"
        assert res1.category == "entertainment"
        assert res1.accountId == older_acc["id"]
        assert res1.accountName == "旧账户机构 · 旧账户"

        # Fallback to prior receipt draft when no expense matches.
        res2 = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="350",
                expenseDate="2026-11-21",
                currencyCode="",
                merchant="草稿咖啡馆",
                warnings=[],
            ),
        )
        assert res2.currencyCode == "JPY"
        assert res2.category == "food"
        assert res2.accountId == newer_acc["id"]
        assert res2.accountName == "新账户机构 · 新账户"

        # Excluding the only matching receipt itself yields no autofill.
        res3 = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="350",
                expenseDate="2026-11-21",
                currencyCode="",
                merchant="草稿咖啡馆",
                warnings=[],
            ),
            exclude_receipt_id=draft_receipt.id,
        )
        assert res3.currencyCode == ""
        assert res3.category == ""
        assert res3.accountId == ""


def test_fuzzy_similarity_unique_containment_and_ambiguity_rejection(client):
    bootstrap(client)
    wallet = _create_account(client, name="模糊测试卡")
    _add_expense(
        client,
        merchant="Starbucks Coffee",
        currency="USD",
        category="food",
        account_id=wallet["id"],
    )
    _add_expense(
        client,
        merchant="全家便利店北京朝阳店",
        currency="CNY",
        category="groceries",
        account_id=wallet["id"],
    )
    _add_expense(
        client,
        merchant="罗森朝阳店",
        currency="CNY",
        category="food",
        account_id=wallet["id"],
    )
    _add_expense(
        client,
        merchant="罗森海淀店",
        currency="CNY",
        category="shopping",
        account_id=wallet["id"],
    )

    with get_session_factory()() as db:
        owner_id = db.scalar(select(User.id))

        # Typo / close similarity >= 0.72 matches uniquely.
        fuzzy = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="5.50",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="Starbucks Coffe",
                warnings=[],
            ),
        )
        assert fuzzy.currencyCode == "USD"
        assert fuzzy.category == "food"
        assert fuzzy.accountId == wallet["id"]

        # Unique containment matches cleanly.
        contained = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="12",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="全家便利店",
                warnings=[],
            ),
        )
        assert contained.currencyCode == "CNY"
        assert contained.category == "groceries"

        # Ambiguous candidates ("罗森" matches both 朝阳店 and 海淀店 equally) must not guess.
        ambiguous = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="15",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="罗森",
                warnings=[],
            ),
        )
        assert ambiguous.currencyCode == ""
        assert ambiguous.category == ""
        assert ambiguous.accountId == ""

        # Blank merchant never guesses.
        blank = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="15",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="",
                warnings=[],
            ),
        )
        assert blank.currencyCode == ""
        assert blank.category == ""


def test_autofill_ignores_deleted_expenses_ineligible_accounts_disabled_currencies_and_other_users(
    client,
):
    bootstrap(client)
    disabled_inst_acc = _create_account(client, name="不可支付账户", can_be_payment_account=True)
    inactive_acc = _create_account(client, name="已停用账户", can_be_payment_account=True)
    _add_expense(
        client,
        merchant="风控商户",
        currency="USD",
        category="transport",
        account_id=disabled_inst_acc["id"],
        expense_date="2026-11-02",
    )
    deleted_exp = _add_expense(
        client,
        merchant="已删商户",
        currency="JPY",
        category="travel",
        account_id=inactive_acc["id"],
        expense_date="2026-11-03",
    )
    assert client.delete(f"/api/v1/expenses/{deleted_exp['id']}").status_code == 204

    # Disable USD currency, disable payment eligibility on institution, deactivate inactive_acc.
    assert (
        client.put(
            "/api/v1/currencies/enabled",
            json={"enabledCurrencyCodes": ["CNY", "JPY"]},
        ).status_code
        == 200
    )
    with get_session_factory()() as db:
        owner_id = db.scalar(select(User.id))
        acc1 = db.get(Account, uuid.UUID(disabled_inst_acc["id"]))
        inst1 = db.get(Institution, acc1.institution_id)
        inst1.can_be_payment_account = False
        db.get(Account, uuid.UUID(inactive_acc["id"])).is_active = False

        # Another user has an expense for "隔离商户".
        other = User(
            id=uuid.uuid4(),
            email="isolated-autofill@example.com",
            display_name="Other",
            password_hash="syn",
        )
        db.add(other)
        db.flush()
        db.add(
            Expense(
                user_id=other.id,
                expense_date=date(2026, 11, 1),
                amount="88",
                currency_code="CNY",
                category="health",
                merchant="隔离商户",
                request_key=uuid.uuid4(),
                request_hash="e" * 64,
            )
        )
        db.commit()

        # Disabled USD and ineligible payment account are skipped; valid category still fills.
        res = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="30",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="风控商户",
                warnings=[],
            ),
        )
        assert res.currencyCode == ""
        assert res.accountId == ""
        assert res.category == "transport"

        # Soft-deleted expense is ignored.
        deleted_res = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="30",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="已删商户",
                warnings=[],
            ),
        )
        assert deleted_res.currencyCode == ""
        assert deleted_res.category == ""

        # Other user's data is never visible.
        isolated_res = autofill_from_history(
            db,
            owner_id,
            ReceiptCandidate(
                amount="30",
                expenseDate="2026-11-20",
                currencyCode="",
                merchant="隔离商户",
                warnings=[],
            ),
        )
        assert isolated_res.currencyCode == ""
        assert isolated_res.category == ""


def test_device_recognition_endpoint_also_autofills_from_history(rig, monkeypatch):
    owner, device, _, _ = rig
    _create_account(owner, name="资产账户", institution_name="甲银行")
    wallet = _create_account(owner, name="资产账户", institution_name="乙银行")
    _add_expense(
        owner,
        merchant="合成商户",
        currency="CNY",
        category="food",
        account_id=wallet["id"],
        expense_date="2026-11-10",
    )

    from app.api import expenses as expenses_api

    async def recognize_missing_currency(image, settings, user_id):
        return ReceiptCandidate(
            amount="88.50",
            expenseDate="2026-11-15",
            currencyCode="",
            merchant="合成商户",
            warnings=["币种不明确，请手工选择。"],
        )

    monkeypatch.setattr(expenses_api, "recognize_receipt", recognize_missing_currency)
    token = grant(rig)["accessToken"]
    res = upload(device, token)
    assert res.status_code == 200
    body = res.json()
    assert body["currencyCode"] == "CNY"
    assert body["category"] == "food"
    assert body["accountId"] == wallet["id"]
    assert body["accountName"] == "乙银行"
    assert any(
        "已参考过往近似单据（合成商户）补全币种、分类、支付账户" in w
        for w in body["warnings"]
    )
    receipt_id = res.headers["X-Receipt-Id"]
    path = "/api/v1/receipts/" + receipt_id
    detail = owner.get(path).json()
    assert owner.get("/api/v1/receipts").json()["items"] == [detail]
    assert detail["category"] == "food" and detail["accountId"] == wallet["id"]
    assert detail["draftRevision"] == 0 and detail["draftValues"] is None
    assert detail["expenseId"] is None

    # Only a note requires the glasses to write a draft after recognition.
    values = {key: value for key, value in body.items() if key != "warnings"}
    saved = device.post(
        BASE + "/receipt-drafts",
        headers={"Authorization": "Bearer " + token},
        json={
            "receiptId": receipt_id,
            "expectedRevision": 0,
            "requestKey": str(uuid.uuid4()),
            "values": {**values, "note": "午餐"},
        },
    )
    assert saved.status_code == 200
    updated = owner.get(path).json()
    assert updated["expenseId"] is None and updated["draftRevision"] == 1
    draft = updated["draftValues"]
    assert draft["category"] == "food" and draft["accountId"] == wallet["id"]
    assert draft["note"] == "午餐"


def test_archived_suggestions_respect_account_eligibility_and_old_backups(rig):
    owner, device, _, _ = rig
    wallet = _create_account(owner, name="钱包")
    _add_expense(owner, merchant="合成商户", category="food", account_id=wallet["id"])
    response = upload(device, grant(rig)["accessToken"])
    path = "/api/v1/receipts/" + response.headers["X-Receipt-Id"]
    original = owner.get(path + "/image").content
    with get_session_factory()() as db:
        uid = db.scalar(select(User.id))
        backup = build_backup_payload(db, uid)
        row = backup["tables"]["receipts"][0]
        assert row["suggested_account_id"] == wallet["id"]
        assert row["suggested_category"] == "food"
        db.get(Account, uuid.UUID(wallet["id"])).is_active = False
        db.commit()
        assert owner.get(path).json()["accountId"] == ""
        assert owner.get("/api/v1/receipts").json()["items"][0]["accountId"] == ""
        validate_backup_payload(backup)
        restore_backup_payload(db, uid, backup)
        db.commit()
        assert owner.get(path).json()["accountId"] == wallet["id"]
        assert owner.get(path).json()["category"] == "food"

        row["suggested_account_id"] = str(uuid.uuid4())
        with pytest.raises(ValueError, match="候选账户"):
            validate_backup_payload(backup)
        del row["suggested_account_id"]
        row["suggested_category"] = "unknown"
        with pytest.raises(ValueError, match="候选分类"):
            validate_backup_payload(backup)
        del row["suggested_category"]
        validate_backup_payload(backup)
        restore_backup_payload(db, uid, backup)
        db.commit()
        legacy = owner.get(path).json()
        assert legacy["accountId"] == legacy["category"] == ""
        assert owner.get(path + "/image").content == original
        assert db.scalar(select(Expense)).account_id == uuid.UUID(wallet["id"])
