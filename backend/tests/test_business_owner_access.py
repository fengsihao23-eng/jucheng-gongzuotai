"""API tests for starter accounts and owner visibility across fixed business views."""

from io import BytesIO
from uuid import uuid4

from openpyxl import load_workbook
from sqlalchemy import select

from app.core.permissions import STARTER_ROLE
from app.core.security import create_jwt
from app.models import SysUser, SysUserPermission, SysUserRole
from app.services.user_service import role_by_code
from tests.conftest import data
from tests.test_business_workbook import BASE, sales_row, source_only  # noqa: F401
from tests.test_contract_workbook import older, sales, tender


def make_user(db, name, *, role=None, menus=None):
    user = SysUser(wecom_userid=f"scope-{uuid4().hex[:10]}", name=name, workbench_enabled=True)
    db.add(user)
    db.flush()
    if role:
        db.add(SysUserRole(user_id=user.id, role_id=role_by_code(db, role).id))
    if menus:
        db.add(SysUserPermission(user_id=user.id, menus=menus, buttons=[], data_scope="all"))
    db.commit()
    return user, {"Authorization": f"Bearer {create_jwt(user.id)[0]}"}


def test_starter_gets_kb_alongside_imports_and_mcp(db, client):
    _, headers = make_user(db, "验收基础账号", role=STARTER_ROLE)
    profile = data(client.get("/api/v1/auth/me", headers=headers))
    assert profile["workbench_enabled"] and profile["menus"] == ["kb", "imports", "mcp"] and profile["buttons"] == []
    assert profile["starter_access"] and profile["xiaoju_enabled"]
    meta = data(client.get("/api/v1/kb/meta", headers=headers))
    assert meta["departments"] == [] and not meta["can_manage"]
    assert client.post("/api/v1/kb/categories", headers=headers, json={"name": "新分类"}).status_code == 403
    assert client.get("/api/v1/imports/limits", headers=headers).is_success
    for path in ("/portal/cards", "/market/board", "/operations", "/business-workbook/collections", "/admin/roles"):
        assert client.get(f"/api/v1{path}", headers=headers).status_code == 403


def test_owner_scope_blocks_direct_reads_export_and_global_totals(db, client, login, source_only):
    wb, _ = source_only
    user, headers = make_user(db, "验收负责人甲", menus=["portal", "contracts", "collections", "tender_projects", "opportunities"])
    other, _ = make_user(db, "验收负责人乙")
    own = sales_row(3, "甲的应收", "甲客户", 100)
    own["cells"][3], own["cells"][9], own["cells"][10] = user.name, 100, 30
    outside = sales_row(4, "乙的应收", "乙客户", 900)
    outside["cells"][3], outside["cells"][9], outside["cells"][10] = other.name, 900, 270
    sales_sheet, past = sales(own, outside), older()
    for sheet in (sales_sheet, past):
        sheet["rows"][0]["cells"][10] = "10月预计可回款金额"
        sheet["rows"].append({"row": 12, "cells": [None] * 10 + [300 if sheet is sales_sheet else 0]})
    tender_sheet = tender()
    tender_sheet["rows"][1]["cells"][1] = user.name
    tender_sheet["rows"].append({"row": 4, "cells": [2, other.name, "乙的招标", "跟进", None, None, None, None, None, 90, 80]})
    market = {"id": "market-scope", "name": "5、市场商机", "range": "A1:I8", "merges": [], "rows": [
        {"row": 1, "cells": ["市场商机"]},
        {"row": 2, "cells": ["工单编号", "工单模板", "联系人", "责任人", "协同人", "工单状态", "工单主题", "发起时间", "描述"]},
        {"row": 3, "cells": ["scope-1", "模板", "甲联系人", user.wecom_userid, "", "已接受", "甲的商机", "2026-10-20", ""]},
        {"row": 4, "cells": ["scope-2", "模板", "乙联系人", other.name, user.name, "待处理", "乙的商机", "2026-10-20", ""]},
    ]}
    wb.sheets = [sales_sheet, past, tender_sheet, market]
    db.commit()

    collections = data(client.get(BASE + "/collections?unpaid_only=true", headers=headers))
    assert collections["total"] == 1 and collections["items"][0]["name"] == "甲的应收"
    assert collections["overall_summary"]["amount"]["value"] == "100.00"
    assert collections["sheets"][0]["controls"] == [] and collections["source"]["url"] is None
    plans = data(client.get(BASE + "/collections/periods/2026-10", headers=headers))
    assert plans["amount"] == "30.00" and plans["count"] == 1 and plans["controls"] == []
    tenders = data(client.get(BASE + "/tender?raw=true", headers=headers))
    assert [r["row"] for r in tenders["items"]] == [2, 3]
    opportunities = data(client.get(BASE + "/opportunities", headers=headers))
    assert opportunities["stats"]["total"] == opportunities["stats"]["month"]["count"] == 1
    assert opportunities["options"]["contact"] == ["甲联系人"]
    for path in ("/collections/items/sales-sheet/4", "/collections/items/sales-sheet/4/execution",
                 "/collections/items/sales-sheet/4/report", "/tender/rows/tender-sheet/4",
                 "/tender/rows/tender-sheet/4/feedback", "/opportunities/rows/market-scope/4",
                 "/opportunities/rows/market-scope/4/feedback"):
        assert client.get(BASE + path, params={"revision": wb.revision}, headers=headers).status_code == 404
    export = client.get(BASE + "/opportunities/export", params={"revision": wb.revision}, headers=headers)
    book = load_workbook(BytesIO(export.content), read_only=True)
    assert [row[6] for row in list(book.worksheets[0].values)[1:]] == ["甲的商机"]
    book.close()

    uid = user.id
    actor = login("admin")
    endpoint = f"/api/v1/admin/users/{uid}"
    for grant, expected in ((True, 2), (False, 1)):
        prior = data(client.get(endpoint + "/effective-permissions", headers=actor))
        result = data(client.put(endpoint + "/permissions", json={
            "permissions": prior["individual_permissions"], "role_codes": prior["assigned_roles"],
            "all_business_access": grant, "expected_revision": prior["permission_revision"],
        }, headers=actor))
        assert result["all_business_access"] is grant and not result["all_project_access"]
        assert data(client.get(BASE + "/opportunities", headers=headers))["total"] == expected
    assert db.scalar(select(SysUser.id).where(SysUser.id == uid, SysUser.all_business_access.is_(False))) == uid


def test_contract_owner_controls_every_total_and_direct_link(db, client, login, source_only):
    from decimal import Decimal

    wb, _ = source_only
    user, headers = make_user(db, "签约负责人甲", role="SC-01", menus=["contracts", "board", "performance"])
    other, _ = make_user(db, "签约负责人乙")
    user.all_project_access = True
    own = sales_row(3, "自己的合同", "甲客户", 100, received=25)
    own["cells"][3], own["cells"][7], own["cells"][9] = user.name, "2026-10-20", 75
    outside = sales_row(4, "他人合同", "乙客户", 900, received=600)
    outside["cells"][3], outside["cells"][7], outside["cells"][9] = other.name, "2026-10-20", 300
    outside["cells"][18] = "外部地区"
    mine_id = sales_row(5, "账号匹配", "甲客户", 60, received=10)
    mine_id["cells"][3], mine_id["cells"][7], mine_id["cells"][9] = user.wecom_userid, "2026-10-10", 50
    missing = sales_row(6, "没有负责人", "其他客户", 500)
    missing["cells"][7] = "待定"
    current = sales(own, outside, mine_id, missing)
    current["rows"].append({"row": 7, "cells": ["合计", None, None, None, None, 1560]})
    past = older((3, "往年他人", 600, "2025-10-10", 300, 300), (4, "往年本人", 50, "2025-10-10", 10, 40))
    past["rows"][-1]["cells"][4] = user.name
    wb.sheets = [current, past]
    db.commit()

    def contracts(**params):
        return data(client.get(BASE + "/contracts", params=params, headers=headers))

    def report():
        return data(client.post(BASE + "/contracts/report-query", json={"question": "按负责人统计签约业绩"}, headers=headers))

    result = contracts(size=1)
    assert result["access_scope"] == "owner" and result["total"] == 2 and len(result["items"]) == 1
    assert result["source"]["url"] is None and not result["source"]["can_sync"]
    assert {k: result["summary"][k]["value"] for k in ("amount", "received", "outstanding")} == {
        "amount": "160.00", "received": "35.00", "outstanding": "125.00"}
    assert result["filter_options"]["undated_count"] == 0
    assert set(result["filter_options"]["owners"]) == {user.name, user.wecom_userid}
    assert result["filter_options"]["regions"] == ["阳春"]
    for brief in [result["sheet"], *result["sheets"]]:
        assert brief["controls"] == [] and brief["source_rows"] == 2
        assert brief["summary"]["amount"]["value"] == "160.00"
    assert contracts(year="2025")["summary"]["amount"]["value"] == "50.00"
    assert contracts(year="undated")["total"] == 0
    assert contracts(owner=other.name)["total"] == contracts(keyword="乙客户")["total"] == 0
    assert contracts(start="2025-01-01", end="2026-12-31")["total"] == 3
    assert contracts(page=2, size=1)["items"][0]["name"] == "账号匹配"
    assert [Decimal(result["quick_stats"][k]["amount"]) for k in ("month", "week")] == [160, 100]
    assert [Decimal(x["amount"]) for x in data(client.get("/api/v1/contracts/signing", headers=headers))["items"]] == [160, 160, 100, 100]
    assert report()["summary"]["amount"] == "160.00"
    assert {r["group_name"] for r in report()["rows"]} == {user.name, user.wecom_userid}
    perf = data(client.get("/api/v1/performance/overview", headers=headers))
    assert Decimal(perf["year_sign"]["amount"]) == Decimal(perf["trend"][-1]["sign"]) == 160
    assert other.name not in {r["owner_name"] for r in perf["by_owner"]}
    assert data(client.get("/api/v1/performance/reports", headers=headers)) == []
    assert client.post("/api/v1/performance/reports/generate", headers=headers).status_code == 403
    export = client.get("/api/v1/performance/export", headers=headers)
    book = load_workbook(BytesIO(export.content), read_only=True)
    assert book["业绩总览"]["B2"].value == book["业绩总览"]["B3"].value == 160
    book.close()
    board = data(client.get("/api/v1/board/overview", headers=headers))["sign"]
    assert Decimal(board["year"]["amount"]) == 160 and len(board["items"]) == 2
    ops = data(client.get("/api/v1/performance/board", headers=headers))
    assert {r["name"] for r in ops["projects"]} == {"自己的合同", "账号匹配", "往年本人"}
    assert Decimal(data(client.get("/api/v1/board/monthly?year=2026", headers=headers))["totals"]["sign_amount"]) == 160
    assert data(client.get(BASE + "/contracts/items/sales-sheet/3", headers=headers))["contract"]["name"] == "自己的合同"

    admin = login("admin")
    endpoint = f"/api/v1/admin/users/{user.id}"
    state = data(client.get(endpoint + "/effective-permissions", headers=admin))
    for allowed in (True, False):
        state = data(client.put(endpoint + "/permissions", headers=admin, json={
            "permissions": state["individual_permissions"], "role_codes": state["assigned_roles"],
            "all_business_access": allowed, "expected_revision": state["permission_revision"]}))
        assert state["all_project_access"] and state["data_scope"] == "all"
        assert contracts()["total"] == (3 if allowed else 2)
        assert report()["summary"]["amount"] == ("1060.00" if allowed else "160.00")
        for path in (BASE + "/contracts/items/sales-sheet/4", BASE + "/contracts/rows/sales-sheet/4",
                     "/api/v1/record-followups/workbook-contracts/4"):
            response = client.get(path, params={"revision": wb.revision, "sheet": "sales-sheet"}, headers=headers)
            assert response.status_code == (200 if allowed else 404), response.text


def test_contract_empty_owner_does_not_fall_back_to_company(db, client, source_only):
    wb, _ = source_only
    user, headers = make_user(db, "同名签约测试", menus=["contracts"])
    make_user(db, user.name)
    duplicate = sales_row(3, "重名合同", "验收客户", 500)
    duplicate["cells"][3], duplicate["cells"][7] = user.name, "2026-10-20"
    wb.config = {**wb.config, "view_user_ids": [user.id]}
    wb.sheets = [sales(duplicate, sales_row(4, "无负责人", "验收客户", 50))]
    db.commit()
    result = data(client.get(BASE + "/contracts", headers=headers))
    assert result["summary"]["count"] == result["total"] == result["sheets"][0]["source_rows"] == 0
    assert result["filter_options"]["owners"] == [] and result["items"] == []
    assert all(result["summary"][k]["value"] == "0.00" for k in ("amount", "received", "outstanding"))
    assert all(x["count"] == 0 and float(x["amount"]) == 0 for x in result["quick_stats"].values())
    assert client.get(BASE + "/contracts/items/sales-sheet/3", headers=headers).status_code == 404
    assert client.get(BASE + "/contracts/rows/sales-sheet/4?revision=1", headers=headers).status_code == 404
    assert client.get("/api/v1/contracts/workbooks/" + wb.source_key, headers=headers).status_code == 404


def test_contract_card_only_counts_owned_operations_with_income_access(db, client):
    from datetime import date
    from sqlalchemy import delete
    from app.models import OpsDailyReceipt, OpsProject, OpsProjectFeatures

    user, headers = make_user(db, "业绩运营负责人", menus=["contracts", "operations"])
    other, _ = make_user(db, "另一运营负责人")
    user.all_project_access = True
    own = OpsProject(name="本人运营项目", owner_id=user.id)
    foreign = OpsProject(name="他人运营项目", owner_id=other.id)
    hidden = OpsProject(name="未授权营收", owner_id=user.id)
    db.add_all([own, foreign, hidden])
    db.flush()
    ids = [own.id, foreign.id, hidden.id]
    db.add(OpsProjectFeatures(project_id=hidden.id, updated_by=user.id, sections=["tasks", "team"]))
    for project, amount in [(own, 125), (foreign, 875), (hidden, 600)]:
        db.add(OpsDailyReceipt(project_id=project.id, received_on=date(2026, 10, 20), amount=amount,
                               source="bank", sheet_id=f"scope-{project.id}", sheet_name="日收入", source_row=3,
                               fingerprint=f"scope-{project.id}", project_label=project.name, memo=""))
    db.commit()
    try:
        path = BASE + "/contracts/operations-performance"
        result = data(client.get(path, headers=headers))["report"]
        assert result["summary"]["total"] == "125.00"
        assert [r["name"] for r in result["projects"]] == [own.name]
        user.all_business_access = True
        db.commit()
        result = data(client.get(path, headers=headers))["report"]
        assert {r["name"] for r in result["projects"]} >= {own.name, foreign.name}
        assert hidden.name not in {r["name"] for r in result["projects"]}
        user.all_project_access = False
        db.commit()
        result = data(client.get(path, headers=headers))["report"]
        assert result["summary"]["total"] == "125.00"
    finally:
        db.execute(delete(OpsDailyReceipt).where(OpsDailyReceipt.project_id.in_(ids)))
        db.execute(delete(OpsProjectFeatures).where(OpsProjectFeatures.project_id.in_(ids)))
        db.execute(delete(OpsProject).where(OpsProject.id.in_(ids)))
        db.commit()


def test_contract_archive_download_rechecks_viewer(db, client, login):
    from app.models import BizContract

    user, headers = make_user(db, "合同文件验收", menus=["contracts"])
    contract = db.scalar(select(BizContract).where(BizContract.archive_file_id.is_not(None),
                                                   ~BizContract.is_deleted, BizContract.owner_id != user.id))
    file = data(client.get(f"/api/v1/contracts/{contract.id}", headers=login("admin")))["archive_file"]
    assert client.get(file["url"], headers=headers).status_code == 404
    user.all_business_access = True
    db.commit()
    assert client.get(file["url"], headers=headers).status_code == 200
    user.all_business_access = False
    db.commit()
    assert client.get(file["url"], headers=headers).status_code == 404
