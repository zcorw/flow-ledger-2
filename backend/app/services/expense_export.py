import re
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.asset import Account
from app.models.common import utc_now
from app.models.expense import Expense
from app.models.fx import FxRate
from app.models.institution import Institution
from app.services.fx import historical_rate_query

CATEGORY_LABELS: dict[str, str] = {
    "uncategorized": "未分类",
    "food": "餐饮",
    "groceries": "日用食品",
    "transport": "交通",
    "housing": "居住",
    "utilities": "水电通信",
    "shopping": "购物",
    "health": "医疗健康",
    "entertainment": "休闲娱乐",
    "education": "学习",
    "travel": "旅行",
    "other": "其他",
}

_ILLEGAL_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass(frozen=True)
class ExpenseXmlExport:
    content: bytes
    row_count: int
    filename: str


def _clean(value: str | None) -> str:
    if not value:
        return ""
    return _ILLEGAL_XML_CHARS.sub("", value)


def _export_filename(
    start_date: date | None,
    end_date: date | None,
    currency: str | None,
    category: str | None,
) -> str:
    parts = ["expenses"]
    if start_date and end_date:
        parts.append(f"{start_date.isoformat()}_to_{end_date.isoformat()}")
    elif start_date:
        parts.append(f"from_{start_date.isoformat()}")
    elif end_date:
        parts.append(f"until_{end_date.isoformat()}")
    else:
        parts.append("all")
    if currency:
        parts.append(currency)
    if category:
        parts.append(category)
    return f"{'-'.join(parts)}.xml"


def build_expenses_xml(
    db: Session,
    user_id: uuid.UUID,
    *,
    base_currency: str,
    start_date: date | None = None,
    end_date: date | None = None,
    currency: str | None = None,
    category: str | None = None,
) -> ExpenseXmlExport:
    statement = select(Expense).where(
        Expense.user_id == user_id,
        Expense.deleted_at.is_(None),
    )
    if start_date:
        statement = statement.where(Expense.expense_date >= start_date)
    if end_date:
        statement = statement.where(Expense.expense_date <= end_date)
    if currency:
        statement = statement.where(Expense.currency_code == currency)
    if category:
        statement = statement.where(Expense.category == category)

    rate_query = historical_rate_query(base_currency, Expense.currency_code, Expense.expense_date)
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
    days: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    categories_map: dict[str, Decimal | None] = defaultdict(Decimal)
    missing_rates: dict[str, date] = {}
    count = 0

    with localcontext() as context:
        context.prec = 50
        for day, code, cat, amount, rate in aggregates:
            count += 1
            totals[code] += amount
            days[(day.isoformat(), code)] += amount
            if code == base_currency:
                rate = Decimal(1)
            if rate is None or rate <= 0:
                missing_rates[code] = min(day, missing_rates.get(code, day))
                categories_map[cat] = None
            elif categories_map[cat] is not None:
                categories_map[cat] += amount * rate

        minor_unit = Decimal("1") if base_currency == "JPY" else Decimal("0.01")
        base_total = Decimal(0).quantize(minor_unit)
        for cat, subtotal in categories_map.items():
            if subtotal is not None:
                rounded = subtotal.quantize(minor_unit, rounding=ROUND_HALF_UP)
                categories_map[cat] = rounded
                base_total += rounded

    rows = list(
        db.execute(
            statement.outerjoin(
                Account,
                (Account.id == Expense.account_id) & (Account.user_id == user_id),
            )
            .outerjoin(
                Institution,
                (Institution.id == Account.institution_id) & (Institution.user_id == user_id),
            )
            .add_columns(Account.name, Account.masked_identifier, Institution.name)
            .order_by(Expense.expense_date.desc(), Expense.created_at.desc(), Expense.id.desc())
        )
    )

    root = ET.Element(
        "expenseExport",
        {
            "exportedAt": utc_now().isoformat(),
            "baseCurrency": base_currency,
            "totalCount": str(count),
        },
    )

    ET.SubElement(
        root,
        "filters",
        {
            "startDate": start_date.isoformat() if start_date else "",
            "endDate": end_date.isoformat() if end_date else "",
            "currency": currency or "",
            "category": category or "",
        },
    )

    summary_el = ET.SubElement(root, "summary")
    base_total_attrs = {"currency": base_currency}
    if not missing_rates:
        base_total_attrs["amount"] = str(base_total)
    ET.SubElement(summary_el, "baseTotal", base_total_attrs)

    if missing_rates:
        missing_el = ET.SubElement(summary_el, "missingRates")
        for code, missing_day in sorted(missing_rates.items()):
            ET.SubElement(
                missing_el,
                "missingRate",
                {"currency": code, "date": missing_day.isoformat()},
            )

    orig_totals_el = ET.SubElement(summary_el, "originalTotals")
    for code, amount in sorted(totals.items()):
        ET.SubElement(orig_totals_el, "total", {"currency": code, "amount": str(amount)})

    by_day_el = ET.SubElement(summary_el, "byDay")
    for (day_str, code), amount in sorted(days.items(), reverse=True):
        ET.SubElement(
            by_day_el,
            "day",
            {"date": day_str, "currency": code, "amount": str(amount)},
        )

    by_cat_el = ET.SubElement(summary_el, "byCategory")
    for cat, amount in sorted(categories_map.items()):
        cat_attrs = {
            "code": cat,
            "label": CATEGORY_LABELS.get(cat, cat),
            "currency": base_currency,
        }
        if amount is not None:
            cat_attrs["amount"] = str(amount)
        ET.SubElement(by_cat_el, "category", cat_attrs)

    expenses_el = ET.SubElement(root, "expenses")
    for expense, account_name, masked_id, institution_name in rows:
        item_el = ET.SubElement(expenses_el, "expense", {"id": str(expense.id)})
        ET.SubElement(item_el, "expenseDate").text = expense.expense_date.isoformat()
        ET.SubElement(item_el, "amount").text = str(expense.amount)
        ET.SubElement(item_el, "currencyCode").text = expense.currency_code
        cat_el = ET.SubElement(item_el, "category", {"code": expense.category})
        cat_el.text = CATEGORY_LABELS.get(expense.category, expense.category)
        ET.SubElement(item_el, "merchant").text = _clean(expense.merchant)
        if expense.account_id is not None:
            acc_attrs = {"id": str(expense.account_id)}
            if institution_name:
                acc_attrs["institutionName"] = _clean(institution_name)
            if account_name:
                acc_attrs["name"] = _clean(account_name)
            if masked_id:
                acc_attrs["maskedIdentifier"] = _clean(masked_id)
            label_parts = [
                p for p in (_clean(institution_name), _clean(account_name), _clean(masked_id)) if p
            ]
            acc_el = ET.SubElement(item_el, "account", acc_attrs)
            acc_el.text = " · ".join(label_parts)
        else:
            ET.SubElement(item_el, "account").text = ""
        ET.SubElement(item_el, "source").text = expense.source
        ET.SubElement(item_el, "note").text = _clean(expense.note)
        ET.SubElement(item_el, "createdAt").text = expense.created_at.isoformat()
        ET.SubElement(item_el, "updatedAt").text = expense.updated_at.isoformat()

    ET.indent(root, space="  ")
    content = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    filename = _export_filename(start_date, end_date, currency, category)
    return ExpenseXmlExport(content=content, row_count=count, filename=filename)
