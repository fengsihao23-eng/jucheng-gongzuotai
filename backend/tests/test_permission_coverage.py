"""目录、页面和同一登录会话的实际权限必须一致。"""

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.permission_catalog import MENU_SECTIONS, combined_sections
from app.core.permissions import BUTTONS, MENUS
from app.models import SysUser
from app.services import xiaoju_business_catalog as catalog
from tests.conftest import data

BASE = "/api/v1"


@pytest.fixture
def employee(client, login, db):
    admin, headers = login("admin"), login("xiekai")
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "xiekai"))
    path = f"{BASE}/admin/users/{user.id}"
    def state():
        return data(client.get(path + "/effective-permissions", headers=admin))
    original = state()
    def save(menus, sections, buttons=()):
        response = data(client.put(path + "/permissions", headers=admin, json={
            "expected_revision": state()["permission_revision"], "role_codes": original["assigned_roles"],
            "permissions": {"menus": menus, "sections": sections, "buttons": list(buttons), "data_scope": "self"}}))
        actual = data(client.get(BASE + "/auth/me", headers=headers))
        assert actual["sections"] == response["sections"]
        assert actual["permission_revision"] == response["login_permission_revision"]
        db.expire_all()
        return actual
    try:
        yield headers, save, user
    finally:
        data(client.put(path + "/permissions", headers=admin, json={"role_codes": original["assigned_roles"],
            "expected_revision": state()["permission_revision"], "permissions": original["individual_permissions"]}))


def test_permission_catalog_covers_all_registered_buttons_and_sections(client, login):
    result = data(client.get(BASE + "/admin/roles", headers=login("admin")))
    groups = result["permission_groups"]
    assert set(MENUS) == {g["key"] for g in groups if g["key"]}
    assert set(BUTTONS) - {"operations:view_all"} <= {key for g in groups for key in g["buttons"]}
    assert {g["key"] or g["id"]: g["sections"] for g in groups if g["sections"]} == MENU_SECTIONS
    assert set(MENU_SECTIONS["workspace"]) == {"meetings", "wecom_sync", "xiaoju_governance", "organizer"}


def test_service_select_one_without_ticket_or_siblings(employee, client, db):
    headers, save, user = employee
    endpoints = {"tickets": "/service/kpi", "consult": "/cs-workbench/consult/summary",
                 "xft": "/cs-workbench/xft/summary", "performance": "/cs-workbench/performance"}
    save(["service"], None)
    assert all(client.get(BASE + path, headers=headers).status_code == 200 for path in endpoints.values())
    for selected in endpoints:
        save(["service"], {"service": [selected]})
        for key, path in endpoints.items():
            assert client.get(BASE + path, headers=headers).status_code == (200 if selected == key else 403)
        ops = catalog.available(build_principal(user), db)
        assert ("cs_workbench.consult_summary" in ops) == (selected == "consult")
        assert ("cs_workbench.xft_summary" in ops) == (selected == "xft")
        assert ("cs_workbench.performance" in ops) == (selected == "performance")
        assert ("service.tickets" in ops) == (selected == "tickets")
        assert client.get(BASE + "/cs-workbench/consult/source", headers=headers).status_code == 403


def test_hikvision_restrictions_and_technical_order_independence(employee, client, db, hikvision_test_scope):
    headers, save, user = employee
    uri = BASE + "/technical-orders"
    save(["technical_orders"], {"technical_orders": ["hikvision"]})
    assert client.get(uri + "/hikvision", headers=headers).status_code == 403  # 仍须具备参与人资格
    save(["technical_orders"], {"technical_orders": ["hikvision"]}, ["technical_orders:team"])
    assert client.get(uri + "/hikvision", headers=headers).status_code == 200
    assert client.get(uri, headers=headers).status_code == 403
    assert "hikvision_monitor.dashboard" in catalog.available(build_principal(user), db)
    save(["technical_orders"], {"technical_orders": ["orders"]}, ["technical_orders:team"])
    assert client.get(uri, headers=headers).status_code == 200
    assert client.get(uri + "/hikvision", headers=headers).status_code == 403
    assert "hikvision_monitor.dashboard" not in catalog.available(build_principal(user), db)


def test_workspace_pages_same_session_and_no_admin_elevation(employee, client, db):
    headers, save, user = employee
    paths = {"meetings": "/meetings", "xiaoju_governance": "/assistant/proactive/subscriptions",
             "wecom_sync": "/wecom-sync/modules", "organizer": "/organizer/summary"}
    initial = save([], None)
    for selected in paths:
        current = save([], {"workspace": [selected]})
        assert current["permission_revision"] != initial["permission_revision"]
        for key, endpoint in paths.items():
            response = client.get(BASE + endpoint, headers=headers)
            assert response.status_code == (200 if selected == key else 403), (selected, endpoint, response.text[:160])
        assert client.get(BASE + "/assistant/governance/overview", headers=headers).status_code == 403
        assert client.get(BASE + "/admin/roles", headers=headers).status_code == 403
    save([], {"workspace": []})
    assert all(client.get(BASE + path, headers=headers).status_code == 403 for path in paths.values())
    assert client.get(BASE + "/meetings/options", headers=headers).status_code == 403
    assert client.get(BASE + "/wecom-sync/modules/operations", headers=headers).status_code == 403
    assert client.get(BASE + "/notifications", headers=headers).status_code == 200
    available = catalog.available(build_principal(user), db)
    assert "organizer.summary" not in available and "wecom_sync.records" not in available


def test_operating_statement_read_only_grant(employee, client, db):
    from app.models import OpsProject
    headers, save, user = employee
    base = BASE + "/reports/profit/operating"
    ops = OpsProject(owner_id=user.id, name="经营查看权限测试")
    db.add(ops)
    db.commit()
    params = {"project": f"ops:{ops.id}", "year": 2026}
    try:
        def visible():
            return {r["key"]: r for r in data(client.get(base + "/projects", headers=headers))["projects"]}

        sections = {"profit": ["operating", "review", "management"]}
        save(["profit"], sections, ["cost:write"])
        assert params["project"] not in visible()
        save(["profit"], sections, ["profit:operations_read", "cost:write"])
        assert visible()[params["project"]]["report_only"]
        statement = data(client.get(base, params=params, headers=headers))
        assert len(statement["rows"]) == 12 and "history" not in statement["reconciliation"][0]
        for extra in [{"details": True}, {"view": "review"}]:
            assert client.get(base, params={**params, **extra}, headers=headers).status_code == 403
        assert client.post(base + "/entries", headers=headers, params=params,
                           json={"date":"2026-12-03","metric":"traffic","amount":1}).status_code == 403
        assert client.get(base + "/template", headers=headers, params=params).status_code == 403
        assert client.get(BASE + f"/operations/{ops.id}", headers=headers).status_code == 403
        save(["profit"], {"profit": ["management"]}, ["profit:operations_read"])
        assert params["project"] not in visible()
        assert client.get(base, params=params, headers=headers).status_code == 403
    finally:
        db.delete(ops)
        db.commit()


def test_all_financial_statements_without_source_modules(employee, client, db, monkeypatch):
    from datetime import date
    from decimal import Decimal
    from pydantic import SecretStr
    from sqlalchemy import delete
    from app.core.config import settings
    from app.models import BizProject, FinOperatingAmount, FinOperatingReview, LogOperation, OpsDailyReceipt, OpsProject
    from app.services import operating_link as link

    headers, save, user = employee
    url = BASE + "/reports/profit/operating"
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    op = OpsProject(name="财务专用范围校验", owner_id=admin.id)
    other = BizProject(project_code="TEST-REPORT-SCOPE", name="其他团队台账测试", business_line="XY",
                       customer_name="测试单位", owner_id=admin.id)
    db.add_all([op, other])
    db.flush()
    receipt = OpsDailyReceipt(project_id=op.id, received_on=date(2026, 12, 8), amount=Decimal("111.33"),
        source="bank", sheet_id="scope", sheet_name="2026", source_row=1, fingerprint="statement-scope",
        project_label=op.name, memo="")
    db.add(receipt)
    db.commit()
    project = f"ops:{op.id}"
    label_key = None
    args = {"project": project, "year": 2026}
    sections = {"profit": ["operating", "review", "management"]}
    grant = ["profit:all_statements"]
    def read():
        return data(client.get(url, headers=headers, params={**args, "view":"review"}))
    def adjustment(statement, value):
        check = statement["reconciliation"][11]
        return {"month":12, "revision":check["revision"], "source_hash":check["source_hash"],
                "note":"测试核对", "amounts":{"received":value, "equipment":"11.33", "tax":"1.00", "profit":"42.00"}}
    try:
        save(["profit"], {"profit":["operating"]}, grant)
        assert client.get(url, params=args, headers=headers).status_code == 200
        assert client.get(url, params={**args, "view":"review"}, headers=headers).status_code == 403
        assert not data(client.get(url + "/projects", headers=headers))["writable"]
        save(["profit"], sections, grant)
        me = data(client.get(BASE + "/auth/me", headers=headers))
        assert not {"operations","finance_data","receivables","contracts"} & set(me["menus"])
        assert not {"tax:upload","cost:write","operations:manage"} & set(me["buttons"])
        assert client.get(BASE + f"/operations/{op.id}", headers=headers).status_code == 403
        catalog = data(client.get(url + "/projects", headers=headers))
        assert catalog["all_statements"] and "tax" in catalog["writable"] and "received" in catalog["writable"]
        assert {project, "biz:" + other.project_code} <= {r["key"] for r in catalog["projects"] if not r["report_only"]}
        label_key = next(r["key"] for r in catalog["projects"] if r["group"] == "企微项目")
        label_args = {"project": label_key, "year": 2026}
        label_data = data(client.get(url, params={**label_args, "view":"review"}, headers=headers))
        data(client.post(url + "/reconcile", params=label_args, headers=headers, json=adjustment(label_data, "12.10")))
        logged = db.scalar(select(LogOperation).where(LogOperation.action == "operating.reconcile",
                           LogOperation.target_id == label_key[-64:]).order_by(LogOperation.id.desc()))
        assert len(label_key) == 70 and logged.after["project"] == label_key
        assert client.get(url + "/template", headers=headers, params=args).status_code == 200
        orig = read()
        assert orig["rows"][11]["received"] == "111.33"
        body = adjustment(orig, "105.43")
        data(client.post(url + "/reconcile", params=args, headers=headers, json=body))
        assert client.post(url + "/reconcile", params=args, headers=headers, json=body).status_code == 409
        row = read()["rows"][11]
        assert (row["received"], row["tax"], row["profit"]) == ("105.43","1.00","42.00")
        assert receipt.amount == Decimal("111.33")
        monkeypatch.setattr(settings, "profit_statement_key", SecretStr("testing-finance-bridge-1234567890abcdef"))
        sent = []
        def deliver(endpoint, **kwargs):
            assert endpoint == link.URL
            sent.append(kwargs["content"])
            with monkeypatch.context() as local:
                local.setattr(settings, "scheduler_sync_only", False)
                return client.post(url + "/linked", content=sent[-1], headers=kwargs["headers"])
        monkeypatch.setattr(link.httpx, "post", deliver)
        monkeypatch.setattr(settings, "scheduler_sync_only", True)
        assert data(client.get(url + "/projects", headers=headers))["projects"] == catalog["projects"]
        assert client.get(url + "/template", headers=headers, params=args).content.startswith(b"PK")
        body = adjustment(read(), "123.45")
        data(client.post(url + "/reconcile", params=args, headers=headers, json=body))
        token = sent[-1]
        assert read()["rows"][11]["received"] == "123.45"
        data(client.post(url + "/entries", params=args, headers=headers,
                         json={"date":"2026-12-09", "metric":"traffic", "amount":"2.35"}))
        assert read()["rows"][11]["traffic"] == "2.35"
        monkeypatch.setattr(settings, "scheduler_sync_only", False)
        assert read()["reconciliation"][11]["revision"] == 2
        def replay(raw):
            return client.post(url + "/linked", content=raw, headers={"content-type":"application/jwt"})
        assert replay(token).status_code == 409
        assert replay(b"not-a-signed-request").status_code == 403
        save(["profit"], {"profit":["operating"]}, grant)
        assert replay(token).status_code == 403
        save(["profit"], sections)
        assert replay(sent[0]).status_code == 403
        assert client.get(url, params=args, headers=headers).status_code == 403
    finally:
        db.execute(delete(FinOperatingAmount).where(FinOperatingAmount.project_key == project))
        db.execute(delete(FinOperatingReview).where(FinOperatingReview.project_key.in_([project, label_key]),
                                                  FinOperatingReview.operator_id == user.id))
        db.delete(receipt)
        db.flush()
        db.delete(other)
        db.delete(op)
        db.commit()


def test_profit_subpages_are_enforced_on_requests(employee, client, db):
    headers, save, user = employee
    base = BASE + "/reports/profit"
    save(["profit"], {"profit": ["operating"]}, ["cost:write", "tax:upload"])
    page = data(client.get(base, headers=headers))
    assert not page["can_manage"] and not page["archived"] and not page["removed"]
    assert client.get(base + "/operating/projects", headers=headers).status_code == 200
    params = {"project": "biz:not-available", "year": 2026}
    assert client.get(base + "/operating/template", params=params, headers=headers).status_code == 403
    assert client.get(BASE + "/reports/project-sources", headers=headers).status_code == 403
    assert client.post(base + "/operating/entries", params=params, headers=headers,
                       json={"date":"2026-01-01","metric":"traffic","amount":1}).status_code == 403
    save(["profit"], {"profit": ["history", "position"]}, ["cost:write"])
    assert data(client.get(base, headers=headers))["can_manage"]
    assert client.get(base + "/operating/projects", headers=headers).status_code == 403
    assert client.get(BASE + "/reports/project-sources", headers=headers).status_code == 200
    save(["profit"], {"profit": ["review"]})
    assert not data(client.get(base + "/operating/projects", headers=headers))["writable"]


def test_shared_role_grants_and_personal_precedence(db, client, login):
    admin, employee = login("admin"), login("yangyue")
    api = BASE + "/admin/roles"
    def role():
        return next(r for r in data(client.get(api, headers=admin))["roles"] if r["code"] == "KF-01")
    old = role()
    def save(sections):
        return client.put(api + "/KF-01", headers=admin, json={"expected_revision": role()["revision"],
            "menus":old["menus"], "buttons":old["buttons"], "data_scope":old["data_scope"], "sections":sections})
    try:
        assert save({"service":["missing"]}).status_code == 400
        assert save({"profit":["review"]}).status_code == 400
        data(save({"service":["xft"], "workspace":["meetings"]}))
        assert data(client.get(BASE + "/auth/me", headers=employee))["sections"]["service"] == ["xft"]
        assert client.get(BASE + "/cs-workbench/xft/summary", headers=employee).status_code == 200
        assert client.get(BASE + "/cs-workbench/performance", headers=employee).status_code == 403
        assert client.get(BASE + "/service/kpi", headers=employee).status_code == 403
        assert client.get(BASE + "/meetings", headers=employee).status_code == 200
        assert client.get(BASE + "/wecom-sync/modules", headers=employee).status_code == 403
    finally:
        data(save(old["sections"]))
    assert client.get(BASE + "/service/kpi", headers=employee).status_code == 200
    restricted = {"menus":["service"], "sections":{"service":["consult"]}}
    other = {"menus":["service"], "sections":{"service":["xft"]}}
    assert combined_sections([restricted, other]) == {"service":["consult","xft"]}
    assert combined_sections([restricted, {"menus":["service"]}]) is None
