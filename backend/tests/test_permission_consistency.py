"""Saved grants and runtime authorization must agree across an existing session."""
from uuid import uuid4

from sqlalchemy import select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.security import hash_password
from app.models import BizProject, SysUser
from tests.conftest import data
from tests.test_business_workbook import source_only  # noqa: F401
from tests.test_contract_workbook import tender


def test_current_session_updates_grants_and_runtime_revision(client,login,db):
    admin,worker=login("admin"),login("xiekai")
    u=db.scalar(select(SysUser).where(SysUser.wecom_userid=="xiekai"))
    path=f"/api/v1/admin/users/{u.id}"
    before=data(client.get(path+"/effective-permissions",headers=admin))
    old=data(client.get("/api/v1/auth/me",headers=worker))
    try:
        body={"role_codes":before["assigned_roles"],"permissions":{"menus":["operations","kb","operation_records"],
             "buttons":["kb:manage"],"data_scope":"self"},"expected_revision":before["permission_revision"]}
        saved=data(client.put(path+"/permissions",json=body,headers=admin))
        actual=data(client.get("/api/v1/auth/me",headers=worker))
        assert actual["menus"]==saved["menu_keys"]
        assert actual["permission_revision"]==saved["login_permission_revision"]!=old["permission_revision"]
        assert actual["buttons"]==["kb:manage"]
        assert client.get("/api/v1/operations",headers=worker).status_code==200
        assert client.get("/api/v1/operation-records",headers=worker).status_code==200
        assert client.get("/api/v1/admin/roles",headers=worker).status_code==403
        current=data(client.get(path+"/effective-permissions",headers=admin))
        data(client.put(path+"/permissions",headers=admin,json={**body,"permissions":{"menus":["kb"],"buttons":[],"data_scope":"self"},
                    "expected_revision":current["permission_revision"]}))
        revoked=data(client.get("/api/v1/auth/me",headers=worker))
        assert "operations" not in revoked["menus"] and "operation_records" not in revoked["menus"]
        assert revoked["permission_revision"]!=actual["permission_revision"]
        assert client.get("/api/v1/operation-records",headers=worker).status_code==403
    finally:
        current=data(client.get(path+"/effective-permissions",headers=admin))
        client.put(path+"/permissions",headers=admin,json={"role_codes":before["assigned_roles"],
                   "permissions":before["individual_permissions"],"expected_revision":current["permission_revision"]})


def test_explicit_company_module_grant_matches_source_view_but_not_other_modules(client,login,db,source_only):
    wb,admin_principal=source_only
    wb.sheets=[tender()]
    db.commit()
    admin,worker=login("admin"),login("xiekai")
    u=db.scalar(select(SysUser).where(SysUser.wecom_userid=="xiekai"))
    path=f"/api/v1/admin/users/{u.id}"
    before=data(client.get(path+"/effective-permissions",headers=admin))
    base="/api/v1/business-workbook"
    body={"role_codes":before["assigned_roles"],"permissions":{"menus":["tender_projects"],"buttons":[],"data_scope":"all"},
          "all_business_access":True}
    try:
        saved=data(client.put(path+"/permissions",headers=admin,json={**body,"expected_revision":before["permission_revision"]}))
        result=data(client.get(base+"/tender",headers=worker))
        assert result["items"] and not result["source"]["can_sync"]
        row=result["items"][0]
        assert client.get(base+"/tender/rows/"+row["sheet_id"]+"/"+str(row["row"]),
                          params={"revision":wb.revision},headers=worker).status_code==200
        assert client.get(base+"/contracts",headers=worker).status_code==403
        assert client.get(base+"/opportunities",headers=worker).status_code==403
        assert client.post(base+"/sync?view=tender",headers=worker).status_code==403
        restricted=data(client.put(path+"/permissions",headers=admin,json={**body,
            "all_business_access":False,"expected_revision":saved["permission_revision"]}))
        assert not restricted["all_business_access"]
        assert data(client.get(base+"/tender",headers=worker))["items"] == []
    finally:
        current=data(client.get(path+"/effective-permissions",headers=admin))
        client.put(path+"/permissions",headers=admin,json={"role_codes":before["assigned_roles"],
                   "permissions":before["individual_permissions"],"all_business_access":before["all_business_access"],
                   "expected_revision":current["permission_revision"]})


def test_project_menu_grants_are_independent_with_full_project_scope(client, login, db):
    admin = login("admin")
    owner = data(client.get("/api/v1/auth/me", headers=admin))["id"]
    suffix = uuid4().hex[:8]
    account = SysUser(wecom_userid=f"project-menu-{suffix}", name="项目权限验收",
                      password_hash=hash_password(settings.demo_password), workbench_enabled=True)
    ledger = BizProject(project_code=f"PERM-L-{suffix}", name="台账项目", customer_name="验收客户",
                        business_line="XY", status=2, owner_id=owner)
    history = BizProject(project_code=f"PERM-H-{suffix}", name="历史项目", customer_name="验收客户",
                         business_line="XY", status=5, owner_id=owner)
    db.add_all([account, ledger, history])
    db.commit()
    actor = login(account.wecom_userid)
    user_path = f"/api/v1/admin/users/{account.id}"
    current = data(client.get(user_path + "/effective-permissions", headers=admin))
    general = data(client.post("/api/v1/market/projects?scope=general", headers=admin, json={
        "name": "一般项目权限验收", "owner_id": owner, "preparation_on": "2026-10-21", "due_on": "2026-11-08",
    }))
    endpoints = {
        "general_projects": "/api/v1/market/board?scope=general",
        "projects": "/api/v1/projects",
        "history_projects": "/api/v1/projects?scope=history",
        "tender_projects": "/api/v1/projects?scope=pipeline",
        "competitor_projects": "/api/v1/competitor-projects",
    }
    for selected in (*endpoints, None):
        current = data(client.put(user_path + "/permissions", headers=admin, json={
            "role_codes": [], "expected_revision": current["permission_revision"], "all_project_access": True,
            "permissions": {"menus": [selected] if selected else [], "buttons": [], "data_scope": "all"},
        }))
        profile = data(client.get("/api/v1/auth/me", headers=actor))
        assert profile["all_project_access"] and profile["menus"] == current["menu_keys"]
        assert set(profile["menus"]) == ({"portal", "kb", selected} if selected else {"portal", "kb"})
        for key, endpoint in endpoints.items():
            assert client.get(endpoint, headers=actor).status_code == (200 if key == selected else 403)
        if selected == "general_projects":
            path = "/api/v1/market/projects/{}?scope=general"
            assert client.get(path.format(general["project_code"]), headers=actor).status_code == 200
            assert client.get(path.format(ledger.project_code), headers=actor).status_code == 403
            report = data(client.post("/api/v1/market/reports/generate?scope=general", headers=actor,
                                      json={"period_type": "weekly"}))
            listing = data(client.get("/api/v1/market/reports?scope=general", headers=actor))
            assert report["id"] in {row["id"] for row in listing["items"]}
            assert client.get(report["files"][0]["url"], headers=actor).content.startswith(b"PK")
        if selected == "history_projects":
            path = "/api/v1/projects/{}?scope=history"
            archived = data(client.get(path.format(history.project_code), headers=actor))
            assert archived["name"] == history.name and not archived["can_edit"]
            assert client.get(path.format(ledger.project_code), headers=actor).status_code == 404
            assert client.get(f"/api/v1/projects/{history.project_code}", headers=actor).status_code == 403


def test_kb_is_included_for_every_active_workbench_account(db):
    users = db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False))).all()
    assert any(user.workbench_enabled for user in users)
    for user in users:
        actor = build_principal(user)
        assert actor.has_menu("kb") == user.workbench_enabled


def test_disabling_workbench_revokes_kb_in_current_session(client, login, db):
    account = SysUser(wecom_userid=f"kb-access-{uuid4().hex}", name="知识库授权验收", workbench_enabled=True,
                      password_hash=hash_password(settings.demo_password), status=1)
    db.add(account)
    db.commit()
    actor = login(account.wecom_userid)
    base = "/api/v1"
    assert client.get(base + "/kb/meta", headers=actor).status_code == 200
    active = data(client.get(base + "/auth/me", headers=actor))
    assert "kb" in active["menus"]
    account.workbench_enabled = False
    db.commit()
    revoked = data(client.get(base + "/auth/me", headers=actor))
    assert "kb" not in revoked["menus"] and revoked["permission_revision"] != active["permission_revision"]
    assert not build_principal(account).has_menu("kb")
    for path in ("/kb/meta", "/kb/tree", "/kb/docs", "/kb/search?q=制度"):
        assert client.get(base + path, headers=actor).status_code == 403
    assert client.post(base + "/kb/organize", headers=actor, json={"instruction": "试写"}).status_code == 403
    assert client.post(base + "/kb/entries", headers=actor,
                       json={"title": "设备", "content_text": "设备确认验收", "category": "制度"}).status_code == 403
