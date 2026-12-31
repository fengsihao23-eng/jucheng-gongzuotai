from copy import deepcopy
from decimal import Decimal

from sqlalchemy import select

from app.core.permissions import COLLECTION_PROJECT_EDIT as EDIT
from app.models import LogOperation, SysUserPermission, WorkbookCollectionEdit
from app.services import collection_amounts, xiaoju_business_catalog
from tests.conftest import data, deletion_body
from tests.test_business_workbook import source_only  # noqa: F401
from tests.test_collection_amount_selection import reviewed  # noqa: F401
from tests.test_collection_workbook import collection_source  # noqa: F401
from tests.test_record_followups import send

BASE = "/api/v1/business-workbook/collections"
PATH = BASE + "/items/sales-sheet/3/correction"


def listing(client, headers, **params):
    return data(client.get(BASE, headers=headers, params={"unpaid_only": True, **params}))


def row(page, number=3, sheet="sales-sheet"):
    return next(r for r in page["items"] if r["row"] == number and r["sheet_id"] == sheet)


def change(page, number=3, sheet="sales-sheet", **changes):
    return deletion_body(revision=page["source"]["revision"], edit_token=row(page, number, sheet)["edit"]["token"],
                         changes=changes)


def test_edit_checks_password_grant_record_and_revocation(client, login, db, collection_source):
    wb, user_id = collection_source
    admin, worker = login("admin"), login("xiekai")
    roles = data(client.get("/api/v1/admin/roles", headers=admin))
    assert next(g for g in roles["permission_groups"] if g["key"] == "collections")["buttons"][EDIT] == "修改回款项目数据"
    assert "business_workbook.edit_collection_project" not in xiaoju_business_catalog.operations()
    page = listing(client, admin)
    body = change(page, note="修改核对")
    assert "edit" not in row(listing(client, worker))
    assert client.put(PATH, headers=worker, json=body).status_code == 403
    assert client.put(PATH, headers=admin, json={**body, "password": ""}).status_code == 400
    assert client.put(PATH, headers=admin, json={**body, "password": "incorrect-test"}).status_code == 400
    assert not db.scalar(select(WorkbookCollectionEdit).where(WorkbookCollectionEdit.workbook_id == wb.id))
    account = f"/api/v1/admin/users/{user_id}"
    prior = data(client.get(account + "/effective-permissions", headers=admin))

    def grant(*buttons):
        state = data(client.get(account + "/effective-permissions", headers=admin))
        return data(client.put(account + "/permissions", headers=admin, json={
            "permissions": {**prior["individual_permissions"], "buttons": list(buttons)},
            "expected_revision": state["permission_revision"], "role_codes": prior["assigned_roles"]}))

    try:
        grant("record:delete", "collections:request")
        assert client.put(PATH, headers=worker, json=body).status_code == 403
        grant(EDIT)
        own = row(listing(client, worker))
        assert not own["edit"]["can_reassign"]
        assert client.put(PATH, headers=worker, json=change(page, owner="admin")).status_code == 403
        assert client.put(PATH.replace("/3/", "/4/"), headers=worker,
                          json=change(page, 4, name="不能跨人修改")).status_code == 404
        assert data(client.put(PATH, headers=worker, json=body))["saved"]
        assert row(listing(client, worker))["note"] == "修改核对"
        assert client.request("DELETE", "/api/v1/record-deletions/workbook-collections/3",
                              params={"sheet": "sales-sheet", "revision": wb.revision},
                              json=deletion_body(), headers=worker).status_code == 403
        latest = change(listing(client, worker), customer="撤权后不可保存")
        grant()
        assert client.put(PATH, headers=worker, json=latest).status_code == 403
    finally:
        grant(*prior["individual_permissions"]["buttons"])
    log = db.scalar(select(LogOperation).where(LogOperation.action == "collections.project.edit",
                                                LogOperation.user_id == user_id).order_by(LogOperation.id.desc()))
    assert log.after["fields"] == {"note": "修改核对"} and "password" not in str(log.after)


def test_edit_survives_sync_updates_reports_and_preserves_receipts(client, login, db, collection_source):
    wb, _ = collection_source
    admin = login("admin")
    tracking = "/api/v1/record-followups/workbook-collections/"
    initial = deepcopy(wb.sheets)
    before = data(send(client, admin, tracking + "3?sheet=sales-sheet&revision=1", "note", "原合同跟进记录"))
    followup_id = before["items"][0]["id"]
    page = listing(client, admin)
    actual = listing(client, admin, basis="current")["summary"]
    body = change(page, name="新合同名称", customer="本地客户", date_value="2026-11-14", amount="111.125",
                  received="40.125", outstanding="71", note="本人核对说明")
    for bad in ({"name": " "}, {"amount": "-1"}, {"amount": "100.001"}, {"received": "NaN"},
                {"date_value": "2025-01-10"}, {"unexpected": "test"}, {"owner": "不存在的验收人"}):
        assert client.put(PATH, headers=admin, json={**body, "changes": bad}).status_code == 400
    assert data(client.put(PATH, headers=admin, json=body))["version"] == 1
    assert client.put(PATH, headers=admin, json=body).status_code == 409
    db.refresh(wb)
    assert wb.sheets == initial
    result = listing(client, admin, keyword="本人核对说明")
    assert result["total"] == 1 and result["overall_summary"]["amount"]["value"] == "111.125"
    assert result["overall_summary"]["outstanding"]["value"] == "71.00"
    assert row(result)["name"] == "新合同名称" and row(result)["date"] == "2026-11-14"
    assert listing(client, admin, keyword="本周项目")["total"] == 0
    assert listing(client, admin, basis="current")["summary"] == actual
    current = data(client.get(BASE + "/items/sales-sheet/3", headers=admin))
    assert current["contract"]["name"] == "新合同名称" and "本人核对说明" in current["notes"]
    performance = data(client.get("/api/v1/business-workbook/contracts?keyword=新合同名称", headers=admin))
    assert performance["total"] == 1 and Decimal(performance["summary"]["received"]["value"]) == Decimal("40.125")
    revised = deepcopy(wb.sheets)
    revised[0]["rows"][2]["row"], revised[0]["rows"][3]["row"] = 4, 3
    revised[0]["rows"][2]["cells"][14] = "同步备注"
    revised[0]["rows"].sort(key=lambda r: r["row"])
    wb.revision, wb.sheets = "next-version", revised
    db.commit()
    assert client.put(PATH, headers=admin, json=change(result, name="旧版本")).status_code == 409
    moved = listing(client, admin)
    history = data(client.get(tracking + "4?sheet=sales-sheet&revision=next-version", headers=admin))
    assert history["items"][0]["id"] == followup_id and history["items"][0]["content"] == "原合同跟进记录"
    assert row(moved, 3)["name"] == "月内前一周项目"
    assert row(moved, 4)["name"] == "新合同名称" and row(moved, 4)["source_changed"]
    assert row(moved, 4)["edit"]["originals"]["note"] == "同步备注"
    other_path = PATH.replace("/3/", "/4/")
    assert data(client.put(other_path, headers=admin, json=change(moved, 4, outstanding="0", received="111.125")))["saved"]
    assert not any(item["name"] == "新合同名称" for item in listing(client, admin)["items"])
    edited = listing(client, admin, collection_state="edited")
    assert edited["total"] == 1 and row(edited, 4)["collection_state"] == "cleared"
    assert data(client.put(other_path, headers=admin, json={**change(edited, 4), "restore": True}))["restored"]
    restored = row(listing(client, admin), 4)
    assert restored["name"] == "本周项目" and restored["note"] == "同步备注"
    assert not restored.get("edited_fields") and restored["outstanding"] == "55.00"


def test_edit_preserves_owner_isolation_and_delete(client, login, db, collection_source):
    wb, _ = collection_source
    admin, worker = login("admin"), login("xiekai")
    page = listing(client, admin)
    assert row(listing(client, worker))["name"] == "本周项目"
    assert data(client.put(PATH, headers=admin, json=change(page, owner="admin", name="新负责人项目")))["saved"]
    assert listing(client, worker)["total"] == 0
    assert client.get(BASE + "/items/sales-sheet/3", headers=worker).status_code == 404
    saved = change(listing(client, admin), name="已经删除的项目")
    assert data(client.request("DELETE", "/api/v1/record-deletions/workbook-collections/3",
                               params={"sheet": "sales-sheet", "revision": wb.revision},
                               headers=admin, json=deletion_body()))["deleted"]
    assert client.put(PATH, headers=admin, json=saved).status_code == 404
    assert listing(client, admin, keyword="新负责人项目")["total"] == 0


def test_merged_values_and_reviewed_amount_are_not_double_counted(client, login, db, reviewed):
    wb, _, review = reviewed
    admin = login("admin")
    wb.config = {**wb.config, collection_amounts.CONFIG: collection_amounts.build_policy(wb, review)}
    sheets = deepcopy(wb.sheets)
    sheets[1]["merges"] = ["I3:I4"]
    wb.sheets = sheets
    db.commit()
    page = listing(client, admin)
    endpoint = BASE + "/items/older/3/correction"
    assert {"amount", "received"} <= set(row(page, 3, "older")["edit"]["locked_amounts"])
    for field in ("amount", "received"):
        assert client.put(endpoint, headers=admin, json=change(page, 3, "older", **{field: "99"})).status_code == 400
    assert data(client.put(endpoint, headers=admin, json=change(page, 3, "older", name="修订后的名称")))["saved"]
    updated = listing(client, admin)
    assert row(updated, 3, "older")["collection_amount_state"] == "excluded"
    assert updated["overall_summary"]["amount"]["value"] == page["overall_summary"]["amount"]["value"]
