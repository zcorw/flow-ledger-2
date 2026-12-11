"""Atomic deletion of unlinked receipt originals with audit logging."""

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ApiError
from app.models.audit import AuditLog
from app.models.expense import Expense
from app.models.receipt import Receipt


def delete_unlinked_receipts(
    db: Session,
    user_id: uuid.UUID,
    receipt_ids: list[uuid.UUID],
    *,
    action: str,
    linked_message: str,
    audit_extra: dict[str, Any] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> list[uuid.UUID]:
    """Delete owned receipts that are not linked to any expense atomically."""
    unique_ids = list(dict.fromkeys(receipt_ids))
    if not unique_ids:
        raise ApiError(422, "VALIDATION_ERROR", "请选择要删除的单据")

    rows = db.scalars(
        select(Receipt)
        .where(Receipt.user_id == user_id, Receipt.id.in_(unique_ids))
        .order_by(Receipt.id)
        .with_for_update()
    ).all()
    by_id = {row.id: row for row in rows}
    missing = [rid for rid in unique_ids if rid not in by_id]
    if missing:
        raise ApiError(
            404,
            "RECEIPT_NOT_FOUND",
            "单据不存在" if len(unique_ids) == 1 else "部分单据不存在或无权删除",
            details=[{"receiptId": str(rid)} for rid in missing] if len(unique_ids) > 1 else None,
        )

    linked = set(
        db.scalars(select(Expense.receipt_id).where(Expense.receipt_id.in_(unique_ids))).all()
    )
    if linked:
        linked_ordered = [rid for rid in unique_ids if rid in linked]
        raise ApiError(
            409,
            "RECEIPT_ALREADY_LINKED",
            linked_message,
            details=(
                [{"receiptId": str(rid)} for rid in linked_ordered] if len(unique_ids) > 1 else None
            ),
        )

    extra = audit_extra or {}
    for rid in unique_ids:
        row = by_id[rid]
        status = row.status
        db.delete(row)
        db.add(
            AuditLog(
                user_id=user_id,
                action=action,
                entity_type="receipt",
                entity_id=rid,
                after_data={**extra, "status": status},
            )
        )

    if before_commit is not None:
        before_commit()

    try:
        db.commit()
    except IntegrityError:
        # A concurrent expense write can link one of these receipts before commit.
        db.rollback()
        raise ApiError(409, "RECEIPT_ALREADY_LINKED", linked_message) from None

    return unique_ids
