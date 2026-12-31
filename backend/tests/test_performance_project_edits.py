"""Password-protected edits of the fixed 经营业绩 ledger and its shared collection records."""
from copy import deepcopy
from decimal import Decimal

from sqlalchemy import select

from app.core.permissions import COLLECTION_PROJECT_EDIT, PERFORMANCE_PROJECT_EDIT as EDIT
from app.models import LogOperation, WorkbookCollectionEdit
from app.services import collection_amounts, xiaoju_business_catalog
from tests.conftest import data, deletion_body
from tests.test_business_owner_access import make_user
from tests.test_business_workbook import sales_row, source_only  # noqa: F401
from tests.test_collection_amount_selection import reviewed  # noqa: F401
from tests.test_collection_project_edits import change, listing, row
from tests.test_contract_workbook import older, sales
from tests.test_workbook_year_rollover import annual

BASE = "/api/v1/business-workbook/contracts"
PATH = BASE + "/items/sales-sheet/3/correction"
COLLECTION = PATH.replace("/contracts/", "/collections/")


def page(client, headers, **query):
    return data(client.get(BASE, headers=headers, params={"year": "2026", **query}))


def test_edit_is_independent_of_delete_legacy_and_collections(client, login, db, source_only):
    wb, _ = source_only
    user, employee = make_user(db, "业绩修改验收甲", menus=["contracts", "collections"])
    mine = sales_row(3, "本人合同", "甲学校", 100, received=30)
    mine["cells"][3], mine["cells"][9] = user.name, 70
    wb.sheets = [sales(mine, sales_row(4, "他人合同", "乙学校", 500)), older()]
    db.commit()
    admin = login("admin")
    groups = data(client.get("/api/v1/admin/roles", headers=admin))["permission_groups"]
    assert next(g for g in groups if g["key"] == "contracts")["buttons"][EDIT] == "修改经营业绩项目数据"
    assert EDIT not in next(g for g in groups if g["key"] == "collections")["buttons"]
    assert "business_workbook.edit_performance_project" not in xiaoju_business_catalog.operations()
    account = f"/api/v1/admin/users/{user.id}"

    def grant(buttons, menus=("contracts", "collections"), scope="all"):
        state = data(client.get(account + "/effective-permissions", headers=admin))
        return data(client.put(account + "/permissions", headers=admin, json={
            "role_codes": [], "permissions": {"menus": list(menus), "buttons": buttons, "data_scope": scope},
            "expected_revision": state["permission_revision"]}))

    initial = page(client, admin)
    body = change(initial, name="授权后修改")
    grant(["contracts:write", "record:delete", COLLECTION_PROJECT_EDIT])
    assert "edit" not in row(page(client, employee))
    assert client.put(PATH, headers=employee, json=body).status_code == 403
    grant([EDIT])
    own = page(client, employee)
    assert own["total"] == 1 and not row(own)["edit"]["can_reassign"]
    assert "edit" not in row(listing(client, employee))
    assert client.put(COLLECTION, headers=employee, json=body).status_code == 403
    assert client.put(PATH.replace("/3/", "/4/"), headers=employee, json=change(initial, 4, note="越权")).status_code == 404
    assert client.put(PATH, headers=employee, json=change(own, owner="admin")).status_code == 403
    assert client.request("DELETE", "/api/v1/record-deletions/workbook-contracts/3", headers=employee,
                          params={"sheet": "sales-sheet", "revision": wb.revision}, json=deletion_body()).status_code == 403
    for bad in ("", "bad-edit-password"):
        assert client.put(PATH, headers=employee, json={**body, "password": bad}).status_code == 400
    assert not db.scalar(select(WorkbookCollectionEdit).where(WorkbookCollectionEdit.workbook_id == wb.id))
    grant([EDIT], ["contracts"], scope="self")
    assert client.put(PATH, headers=employee, json=body).status_code == 403  # fixed source permission
    grant([EDIT], ["contracts"])
    assert data(client.put(PATH, headers=employee, json=body))["saved"]
    assert row(page(client, employee))["name"] == "授权后修改"
    assert client.get("/api/v1/business-workbook/collections", headers=employee).status_code == 403
    next_body = change(page(client, employee), note="撤权后不可保存")
    grant([])
    assert client.put(PATH, headers=employee, json=next_body).status_code == 403
    audit = db.scalar(select(LogOperation).where(LogOperation.action == "contracts.project.edit",
                                                 LogOperation.user_id == user.id))
    assert audit.before == {"name": "本人合同"} and audit.after["fields"] == {"name": "授权后修改"}
    assert "password" not in str(audit.after)


def test_shared_version_recalculates_totals_and_preserves_source(client, login, db, source_only, monkeypatch):
    wb, _ = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-03-06")
    first = sales_row(3, "修订前", "甲方", 100, received=20)
    first["cells"][9] = 80
    wb.sheets = [sales(first), older()]
    db.commit()
    original = deepcopy(wb.sheets)
    admin = login("admin")
    current = page(client, admin)
    stale = change(listing(client, admin), note="回款旧版本")
    assert client.put(PATH, headers=admin, json=stale).status_code == 409
    assert client.put(COLLECTION, headers=admin, json=change(listing(client, admin), region="越权区域")).status_code == 403
    for patch in ({"date_value": "2025-03-01"}, {"amount": "1.01"}, {"received": "-88"}, {"other": "1"}):
        assert client.put(PATH, headers=admin, json=change(current, **patch)).status_code == 400
    body = change(current, name="修订后", customer="新客户", owner="admin", region="阳东",
                  date_value="2026-03-04", amount="151.125", received="31.125", outstanding="120", note="已核对")
    assert data(client.put(PATH, headers=admin, json=body))["version"] == 1
    assert client.put(PATH, headers=admin, json=body).status_code == 409
    assert client.put(COLLECTION, headers=admin, json=stale).status_code == 409
    result = page(client, admin, region="阳东", keyword="已核对")
    assert result["total"] == 1 and result["summary"]["amount"]["value"] == "151.125"
    for key in ("month", "week"):
        assert Decimal(result["quick_stats"][key]["amount"]) == Decimal("151.125")
    assert row(result)["edit"]["originals"]["region"] == "阳春"
    report = data(client.post(BASE + "/report-query", headers=admin, json={"question": "统计各区域合同金额"}))
    assert report["rows"][0]["group_name"] == "阳东" and report["summary"]["amount"] == "151.125"
    other = listing(client, admin)
    assert row(other)["name"] == "修订后" and row(other)["outstanding"] == "120.00"
    assert "region" not in row(other)["edit"]["originals"]
    assert data(client.put(COLLECTION, headers=admin, json=change(other, customer="再核对")))["version"] == 2
    assert client.put(PATH, headers=admin, json=change(result, name="过期窗口")).status_code == 409
    latest = page(client, admin)
    assert row(latest)["customer"] == "再核对" and row(latest)["region"] == "阳东"
    assert data(client.put(PATH, headers=admin, json={**change(latest), "restore": True}))["restored"]
    db.refresh(wb)
    assert wb.sheets == original and row(page(client, admin))["name"] == "修订前"
    assert row(listing(client, admin))["outstanding"] == "80.00"


def test_paid_history_year_and_deleted_contracts(client, login, db, source_only):
    wb, _ = source_only
    admin = login("admin")
    settled = sales_row(3, "结清合同", "学校", 50, received=50)
    settled["cells"][9] = 0
    wb.sheets = [sales(settled), older((3, "存量合同", 10, "2025-08-05", 10, 0)), annual(2027)]
    db.commit()
    initial = page(client, admin)
    assert data(client.put(PATH, headers=admin, json=change(initial, name="结清后更名")))["saved"]
    for year, sid in [("2025", "older"), ("2027", "tab-2027")]:
        payload = change(page(client, admin, year=year), 3, sid, note="年度核对")
        path = BASE + f"/items/{sid}/3/correction"
        assert data(client.put(path, headers=admin, json=payload))["saved"]
        assert row(page(client, admin, year=year), 3, sid)["note"] == "年度核对"
    assert client.put(BASE + "/items/tab-2027/4/correction", headers=admin, json=payload).status_code == 404
    before = change(page(client, admin), note="删除之前")
    assert data(client.request("DELETE", "/api/v1/record-deletions/workbook-contracts/3", headers=admin,
                               params={"sheet": "sales-sheet", "revision": wb.revision}, json=deletion_body()))["deleted"]
    assert client.put(PATH, headers=admin, json=before).status_code == 404
    assert page(client, admin)["total"] == 0


def test_performance_preserves_shared_amount_locks(client, login, db, reviewed):
    wb, _, review = reviewed
    wb.config = {**wb.config, collection_amounts.CONFIG: collection_amounts.build_policy(wb, review)}
    sheets = deepcopy(wb.sheets)
    sheets[1]["merges"] = ["I3:I4"]
    wb.sheets = sheets
    db.commit()
    admin = login("admin")
    history = page(client, admin, year="2024")
    item = row(history, 3, "older")
    assert item["amount"] == "800.00"
    assert {"amount", "received"} <= set(item["edit"]["locked_amounts"])
    path = BASE + "/items/older/3/correction"
    for patch in ({"amount": "900"}, {"received": "30"}):
        assert client.put(path, headers=admin, json=change(history, 3, "older", **patch)).status_code == 400
