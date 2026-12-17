import base64
import hashlib
import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from sqlalchemy import Date, DateTime, LargeBinary, Numeric, Uuid, delete, select
from sqlalchemy.orm import Session

from app.models.asset import Account, MonthlySnapshot, Project
from app.models.audit import AuditLog
from app.models.common import utc_now
from app.models.configuration import AppSetting, UserCurrency
from app.models.debt import DebtEvent, DebtItem
from app.models.expense import Expense, ExpenseAmount
from app.models.fx import FxRate, FxSyncRun
from app.models.institution import Institution
from app.models.operations import BackupExport
from app.models.receipt import Receipt
from app.schemas.expense import ExpenseCategory, ExpenseFields

USER_TABLES = {
    "user_currencies": UserCurrency,
    "institutions": Institution,
    "accounts": Account,
    "projects": Project,
    "monthly_snapshots": MonthlySnapshot,
    "debt_items": DebtItem,
    "debt_events": DebtEvent,
    "expenses": Expense,
    "receipts": Receipt,
    "audit_logs": AuditLog,
}
GLOBAL_TABLES = {
    "app_settings": AppSetting,
    "fx_rates": FxRate,
    "fx_sync_runs": FxSyncRun,
}
RESTORE_ORDER = [
    "app_settings",
    "fx_rates",
    "fx_sync_runs",
    "user_currencies",
    "institutions",
    "accounts",
    "projects",
    "monthly_snapshots",
    "debt_items",
    "debt_events",
    "receipts",
    "expenses",
    "audit_logs",
]


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (uuid.UUID, Decimal, date, datetime)):
        return str(value)
    return value


def _rows(items: list[Any]) -> list[dict[str, Any]]:
    return [
        {column.name: _json_value(getattr(item, column.name)) for column in item.__table__.columns}
        for item in items
    ]


def build_backup_payload(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    tables: dict[str, list[dict[str, Any]]] = {}
    for name, model in GLOBAL_TABLES.items():
        tables[name] = _rows(list(db.scalars(select(model))))
    for name, model in USER_TABLES.items():
        tables[name] = _rows(
            list(db.scalars(select(model).where(model.user_id == user_id)))  # type: ignore[attr-defined]
        )
    return {
        "version": (
            4
            if any(row.get("draft_revision", 0) for row in tables["receipts"])
            else 3
            if tables["receipts"]
            else 2
        ),
        "exported_at": utc_now().isoformat(),
        "tables": tables,
    }


def backup_checksum(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def validate_backup_payload(payload: dict[str, Any]) -> None:
    if payload.get("version") not in (1, 2, 3, 4) or not isinstance(payload.get("tables"), dict):
        raise ValueError("不支持的备份格式")
    tables = payload["tables"]
    for table_name in RESTORE_ORDER:
        if table_name == "receipts" and payload["version"] in (1, 2) and table_name not in tables:
            continue
        if table_name == "expenses" and payload["version"] == 1 and table_name not in tables:
            continue
        rows = tables.get(table_name)
        if not isinstance(rows, list):
            raise ValueError(f"备份缺少数据表：{table_name}")
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError(f"备份数据表格式无效：{table_name}")
    for row in tables["institutions"]:
        if "can_be_payment_account" in row and type(row["can_be_payment_account"]) is not bool:
            raise ValueError("Institution payment eligibility must be a boolean")
    account_ids = {str(row.get("id")) for row in tables["accounts"]}
    receipt_ids = set()
    for row in tables.get("receipts", []):
        from app.services.receipt import MAX_IMAGE_BYTES, normalize_image

        receipt_id = str(uuid.UUID(str(row.get("id"))))
        if receipt_id in receipt_ids:
            raise ValueError("单据标识重复")
        receipt_ids.add(receipt_id)
        try:
            original = base64.b64decode(row.get("original_image", ""), validate=True)
            if not 0 < len(original) <= MAX_IMAGE_BYTES:
                raise ValueError("单据原图过大或为空")
            normalize_image(original, row.get("mime_type", ""))
        except Exception as exc:
            raise ValueError("单据原图无效") from exc
        if len(original) != row.get("byte_length") or hashlib.sha256(
            original
        ).hexdigest() != row.get("sha256"):
            raise ValueError("单据原图校验不匹配")
        if row.get("status") not in ("recognizing", "recognized", "failed"):
            raise ValueError("单据识别状态无效")
        from app.schemas.receipt import ReceiptCandidate

        ReceiptCandidate.model_validate(
            {
                "amount": row.get("amount"),
                "expenseDate": row.get("expense_date"),
                "currencyCode": row.get("currency_code"),
                "merchant": row.get("merchant"),
                "warnings": row.get("warnings"),
            }
        )
        suggested_id = row.get("suggested_account_id")
        if suggested_id is not None and str(suggested_id) not in account_ids:
            raise ValueError("单据候选账户不属于该备份")
        category = row.get("suggested_category")
        if category is not None and category not in get_args(ExpenseCategory):
            raise ValueError("单据候选分类无效")
        revision = row.get("draft_revision", 0)
        if type(revision) is not int or revision < 0:
            raise ValueError("草稿版本无效")
        if revision:
            from app.schemas.receipt_review import ReviewFields

            draft = ReviewFields.model_validate(row.get("draft_values"))
            if draft.account_id and draft.account_id not in account_ids:
                raise ValueError("草稿账户不属于该备份")
            if draft.category and draft.category not in get_args(ExpenseCategory):
                raise ValueError("草稿分类无效")
            uuid.UUID(str(row.get("draft_request_key")))
            digest = row.get("draft_request_hash", "")
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
            ):
                raise ValueError("草稿请求摘要无效")
    seen_keys = set()
    linked_receipts = set()
    for row in tables.get("expenses", []):
        ExpenseFields.model_validate(
            {
                name: row.get(name)
                for name in (
                    "expense_date",
                    "amount",
                    "currency_code",
                    "category",
                    "merchant",
                    "account_id",
                    "note",
                )
            }
        )
        key = uuid.UUID(str(row.get("request_key")))
        if key in seen_keys:
            raise ValueError("开销幂等键重复")
        seen_keys.add(key)
        uuid.UUID(str(row.get("id")))
        if row.get("source") not in ("manual", "receipt_ocr"):
            raise ValueError("开销来源无效")
        if row.get("account_id") is not None and str(row["account_id"]) not in account_ids:
            raise ValueError("开销关联账户不属于该备份")
        if row.get("receipt_id") is not None:
            receipt_id = str(row["receipt_id"])
            if receipt_id not in receipt_ids or receipt_id in linked_receipts:
                raise ValueError("开销关联单据缺失或重复")
            linked_receipts.add(receipt_id)
        digest = row.get("request_hash", "")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise ValueError("开销请求摘要无效")


def create_backup(db: Session, user_id: uuid.UUID, purpose: str = "manual") -> BackupExport:
    payload = build_backup_payload(db, user_id)
    if len(json.dumps(payload, ensure_ascii=False, indent=2).encode()) > 64 * 1024 * 1024:
        from app.core.errors import ApiError

        raise ApiError(
            413, "BACKUP_FILE_TOO_LARGE", "网页备份超过 64 MB，请使用服务器全量备份（包含原图）"
        )
    timestamp = utc_now().strftime("%Y%m%d-%H%M%S")
    item = BackupExport(
        id=uuid.uuid4(),
        user_id=user_id,
        file_name=f"flow-ledger-{purpose}-{timestamp}.json",
        checksum=backup_checksum(payload),
        payload=payload,
        purpose=purpose,
    )
    db.add(item)
    db.flush()
    return item


def _decoded_row(model: type[Any], raw: dict[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for column in model.__table__.columns:
        default = None
        if model is Receipt and column.name == "draft_revision":
            default = 0
        if model is Institution and column.name == "can_be_payment_account":
            default = True
        value = raw.get(column.name, default)
        if value is None:
            values[column.name] = None
        elif isinstance(column.type, Uuid):
            values[column.name] = uuid.UUID(str(value))
        elif isinstance(column.type, DateTime):
            values[column.name] = datetime.fromisoformat(str(value))
        elif isinstance(column.type, Date):
            values[column.name] = date.fromisoformat(str(value))
        elif isinstance(column.type, (Numeric, ExpenseAmount)):
            values[column.name] = Decimal(str(value))
        elif isinstance(column.type, LargeBinary):
            values[column.name] = base64.b64decode(value, validate=True)
        else:
            values[column.name] = value
    return values


def restore_backup_payload(db: Session, user_id: uuid.UUID, payload: dict[str, Any]) -> None:
    tables = payload["tables"]
    for model in (
        AuditLog,
        Expense,
        Receipt,
        DebtEvent,
        DebtItem,
        MonthlySnapshot,
        Project,
        Account,
        Institution,
        UserCurrency,
    ):
        db.execute(delete(model).where(model.user_id == user_id))  # type: ignore[attr-defined]
    for model in (FxSyncRun, FxRate, AppSetting):
        db.execute(delete(model))
    db.flush()
    models = {**GLOBAL_TABLES, **USER_TABLES}
    for table_name in RESTORE_ORDER:
        model = models[table_name]
        for raw in tables.get(table_name, []):
            values = _decoded_row(model, raw)
            if "user_id" in values:
                values["user_id"] = user_id
            if table_name == "fx_sync_runs" and values["triggered_by_user_id"] is not None:
                values["triggered_by_user_id"] = user_id
            db.add(model(**values))
        db.flush()
