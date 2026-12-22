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
    assert profile["starter_access"] and not profile["xiaoju_enabled"]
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
