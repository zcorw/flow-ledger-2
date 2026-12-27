import uuid
import xml.etree.ElementTree as ET

from sqlalchemy import select

from app.db.session import get_session_factory
from app.models.audit import AuditLog
from tests.test_expenses import bootstrap


def test_export_expenses_xml_requires_auth(client):
    resp = client.get("/api/v1/expenses/export.xml")
    assert resp.status_code == 401


def test_export_expenses_xml_filters_escaping_accounts_and_audit(client):
    bootstrap(client)

    inst = client.post(
        "/api/v1/institutions",
        json={"name": "A&B <Bank>", "institutionType": "bank"},
    )
    assert inst.status_code == 201
    acc = client.post(
        "/api/v1/accounts",
        json={
            "name": "主卡",
            "accountType": "savings",
            "institutionId": inst.json()["id"],
            "maskedIdentifier": "尾号 8888",
        },
    )
    assert acc.status_code == 201
    account_id = acc.json()["id"]

    # Create 3 expenses across dates/currencies/categories, plus 1 soft-deleted expense
    e1 = client.post(
        "/api/v1/expenses",
        json={
            "expenseDate": "2026-12-01",
            "amount": "45.50",
            "currencyCode": "CNY",
            "category": "food",
            "merchant": "Cafe <One> & \"Two\"",
            "accountId": account_id,
            "note": "Line1\nWith <xml> & special chars",
            "requestKey": str(uuid.uuid4()),
        },
    )
    assert e1.status_code == 201

    e2 = client.post(
        "/api/v1/expenses",
        json={
            "expenseDate": "2026-12-05",
            "amount": "1000",
            "currencyCode": "JPY",
            "category": "transport",
            "merchant": "JR East",
            "requestKey": str(uuid.uuid4()),
        },
    )
    assert e2.status_code == 201

    e3 = client.post(
        "/api/v1/expenses",
        json={
            "expenseDate": "2026-12-02",
            "amount": "99",
            "currencyCode": "CNY",
            "category": "food",
            "merchant": "Deleted Row",
            "requestKey": str(uuid.uuid4()),
        },
    )
    assert e3.status_code == 201
    assert client.delete(f"/api/v1/expenses/{e3.json()['id']}").status_code == 204

    # Invalid date range rejected
    bad_range = client.get("/api/v1/expenses/export.xml?startDate=2026-12-10&endDate=2026-12-01")
    assert bad_range.status_code == 400
    assert bad_range.json()["error"]["code"] == "INVALID_DATE_RANGE"

    # Filtered export (CNY + food)
    resp = client.get(
        "/api/v1/expenses/export.xml?startDate=2026-12-01&endDate=2026-12-10&currency=CNY&category=food"
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/xml")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert (
        resp.headers["content-disposition"]
        == 'attachment; filename="expenses-2026-12-01_to_2026-12-10-CNY-food.xml"'
    )

    root = ET.fromstring(resp.content)
    assert root.tag == "expenseExport"
    assert root.attrib["baseCurrency"] == "CNY"
    assert root.attrib["totalCount"] == "1"

    filters = root.find("filters")
    assert filters is not None
    assert filters.attrib == {
        "startDate": "2026-12-01",
        "endDate": "2026-12-10",
        "currency": "CNY",
        "category": "food",
    }

    base_total = root.find("./summary/baseTotal")
    assert base_total is not None
    assert base_total.attrib == {"currency": "CNY", "amount": "45.50"}

    items = root.findall("./expenses/expense")
    assert len(items) == 1
    item = items[0]
    assert item.findtext("merchant") == 'Cafe <One> & "Two"'
    assert item.findtext("note") == "Line1\nWith <xml> & special chars"
    assert item.findtext("category") == "餐饮"
    assert item.find("category").attrib["code"] == "food"  # type: ignore[union-attr]
    acc_el = item.find("account")
    assert acc_el is not None
    assert acc_el.attrib["id"] == account_id
    assert acc_el.attrib["institutionName"] == "A&B <Bank>"
    assert acc_el.text == "A&B <Bank> · 主卡 · 尾号 8888"

    # Unfiltered export includes both active expenses (2) and missing FX rate for JPY
    all_resp = client.get("/api/v1/expenses/export.xml")
    assert all_resp.status_code == 200
    assert all_resp.headers["content-disposition"] == 'attachment; filename="expenses-all.xml"'
    all_root = ET.fromstring(all_resp.content)
    assert all_root.attrib["totalCount"] == "2"
    assert len(all_root.findall("./expenses/expense")) == 2
    assert "amount" not in all_root.find("./summary/baseTotal").attrib  # type: ignore[union-attr]
    missing = all_root.findall("./summary/missingRates/missingRate")
    assert len(missing) == 1
    assert missing[0].attrib == {"currency": "JPY", "date": "2026-12-05"}

    with get_session_factory()() as db:
        audits = db.scalars(
            select(AuditLog).where(AuditLog.action == "expense.exported")
        ).all()
        assert len(audits) == 2
