"""Conservative autofill of blank stable receipt fields from similar user history."""

import uuid
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import get_args

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.asset import Account
from app.models.expense import Expense
from app.models.institution import Institution
from app.models.receipt import Receipt
from app.schemas.expense import ExpenseCategory
from app.schemas.receipt import ReceiptCandidate
from app.services import receipt_field_review
from app.services.fx import enabled_currency_codes

HISTORY_SCAN_LIMIT = 500
SIMILARITY_THRESHOLD = 0.72
SIMILARITY_LEAD = 0.15
CURRENCY_MISSING_WARNING = "币种不明确，请手工选择。"


def _account_label(name: str, institution: str | None) -> str:
    label = name
    if institution:
        label = institution if name in ("资产账户", institution) else f"{institution} · {name}"
    # The glasses slice at 150 JavaScript UTF-16 units. Avoid splitting a surrogate pair.
    return label.encode("utf-16-le")[:300].decode("utf-16-le", errors="ignore").removesuffix(" · ")


@dataclass(frozen=True)
class _HistoryEntry:
    merchant: str
    currency_code: str
    category: str
    account_id: str
    account_name: str


def _match_merchant_key(target_norm: str, keys: list[str]) -> str | None:
    if target_norm in keys:
        return target_norm
    if len(target_norm) >= 2:
        contained = [
            key for key in keys if len(key) >= 2 and (target_norm in key or key in target_norm)
        ]
        if len(contained) == 1:
            return contained[0]
    if len(target_norm) >= 3:
        scores = sorted(
            (
                (SequenceMatcher(None, target_norm, key).ratio(), key)
                for key in keys
                if len(key) >= 3
            ),
            key=lambda item: item[0],
            reverse=True,
        )
        if scores and scores[0][0] >= SIMILARITY_THRESHOLD:
            if len(scores) > 1 and scores[0][0] - scores[1][0] < SIMILARITY_LEAD:
                return None
            return scores[0][1]
    return None


def _collect_history(
    db: Session,
    user_id: uuid.UUID,
    *,
    exclude_receipt_id: uuid.UUID | None,
    enabled_currencies: set[str],
    accounts_by_id: dict[str, str],
    valid_categories: set[str],
) -> dict[str, list[_HistoryEntry]]:
    entries: list[_HistoryEntry] = []

    # Priority 1: confirmed non-deleted expenses, newest first.
    expenses = db.scalars(
        select(Expense)
        .where(
            Expense.user_id == user_id,
            Expense.deleted_at.is_(None),
            Expense.merchant.is_not(None),
            Expense.merchant != "",
        )
        .order_by(Expense.expense_date.desc(), Expense.created_at.desc(), Expense.id.desc())
        .limit(HISTORY_SCAN_LIMIT)
    ).all()
    for row in expenses:
        merchant = (row.merchant or "").strip()
        if not merchant:
            continue
        acc_id = str(row.account_id) if row.account_id else ""
        if acc_id not in accounts_by_id:
            acc_id = ""
        entries.append(
            _HistoryEntry(
                merchant=merchant,
                currency_code=row.currency_code if row.currency_code in enabled_currencies else "",
                category=row.category if row.category in valid_categories else "",
                account_id=acc_id,
                account_name=accounts_by_id.get(acc_id, ""),
            )
        )

    # Priority 2: prior recognized receipts or saved drafts, newest first.
    receipt_query = (
        select(Receipt)
        .where(
            Receipt.user_id == user_id,
            or_(Receipt.status == "recognized", Receipt.draft_revision > 0),
        )
        .order_by(Receipt.created_at.desc(), Receipt.id.desc())
        .limit(HISTORY_SCAN_LIMIT)
    )
    if exclude_receipt_id is not None:
        receipt_query = receipt_query.where(Receipt.id != exclude_receipt_id)
    for row in db.scalars(receipt_query).all():
        draft = row.draft_values if isinstance(row.draft_values, dict) else {}
        merchant = str(draft.get("merchant") or row.merchant or "").strip()
        if not merchant:
            continue
        raw_currency = str(draft.get("currencyCode") or row.currency_code or "").strip()
        raw_category = str(draft.get("category") or "").strip()
        raw_acc_id = str(draft.get("accountId") or "").strip()
        acc_id = raw_acc_id if raw_acc_id in accounts_by_id else ""
        entries.append(
            _HistoryEntry(
                merchant=merchant,
                currency_code=raw_currency if raw_currency in enabled_currencies else "",
                category=raw_category if raw_category in valid_categories else "",
                account_id=acc_id,
                account_name=accounts_by_id.get(acc_id, ""),
            )
        )

    groups: dict[str, list[_HistoryEntry]] = {}
    for entry in entries:
        key = receipt_field_review.normalized(entry.merchant)
        if key:
            groups.setdefault(key, []).append(entry)
    return groups


def autofill_from_history(
    db: Session,
    user_id: uuid.UUID,
    candidate: ReceiptCandidate,
    *,
    exclude_receipt_id: uuid.UUID | None = None,
) -> ReceiptCandidate:
    """Fill blank currency, category, and payment account from a similar prior record.

    Amount, expenseDate, and note are never autofilled from history.
    """
    if candidate.currencyCode and candidate.category and candidate.accountId:
        return candidate
    target_norm = receipt_field_review.normalized(candidate.merchant)
    if not target_norm:
        return candidate

    enabled_currencies = enabled_currency_codes(db, user_id)
    accounts = db.execute(
        receipt_field_review.payment_accounts(user_id)
        .with_only_columns(Account.id, Account.name, Institution.name)
        .outerjoin_from(
            Account,
            Institution,
            (Institution.id == Account.institution_id) & (Institution.user_id == user_id),
        )
    )
    accounts_by_id = {
        str(account_id): _account_label(name, institution)
        for account_id, name, institution in accounts
    }
    valid_categories = set(get_args(ExpenseCategory)) - {"uncategorized"}

    groups = _collect_history(
        db,
        user_id,
        exclude_receipt_id=exclude_receipt_id,
        enabled_currencies=enabled_currencies,
        accounts_by_id=accounts_by_id,
        valid_categories=valid_categories,
    )
    if not groups:
        return candidate

    matched_key = _match_merchant_key(target_norm, list(groups))
    if matched_key is None:
        return candidate

    matched = groups[matched_key]
    currency = candidate.currencyCode
    category = candidate.category
    account_id = candidate.accountId
    account_name = candidate.accountName
    filled_labels: list[str] = []

    if not currency:
        for entry in matched:
            if entry.currency_code:
                currency = entry.currency_code
                filled_labels.append("币种")
                break
    if not category:
        for entry in matched:
            if entry.category:
                category = entry.category
                filled_labels.append("分类")
                break
    if not account_id:
        for entry in matched:
            if entry.account_id:
                account_id = entry.account_id
                account_name = entry.account_name
                filled_labels.append("支付账户")
                break

    if not filled_labels:
        return candidate

    warnings = list(candidate.warnings)
    if currency and not candidate.currencyCode:
        warnings = [w for w in warnings if w != CURRENCY_MISSING_WARNING]
    ref_merchant = matched[0].merchant[:60]
    warnings.append(
        f"已参考过往近似单据（{ref_merchant}）补全{'、'.join(filled_labels)}，请对照原图核对。"
    )
    return candidate.model_copy(
        update={
            "currencyCode": currency,
            "category": category,
            "accountId": account_id,
            "accountName": account_name,
            "warnings": list(dict.fromkeys(warnings)),
        }
    )
