"""Account configuration remains stable through login, role edits and personal grants."""
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.permissions import STARTER_ROLE, TECHNICAL_DEPARTMENT
from app.core.security import hash_password
from app.models import SysDepartment, SysUser, SysUserRole
from app.services.user_service import role_by_code
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401


def account(db, *, role=None):
    department = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == "CW"))
    user = SysUser(wecom_userid="role-stability-test", name="角色配置测试", department_id=department.id,
                   workbench_enabled=True, password_hash=hash_password(settings.demo_password))
    db.add(user)
    db.flush()
    if role:
        db.add(SysUserRole(user_id=user.id, role_id=role_by_code(db, role).id))
    db.commit()
    db.refresh(user)
    return user, f"/api/v1/admin/users/{user.id}"


def sign_in(client, user):
    return data(client.post("/api/v1/auth/login", json={"username": user.wecom_userid,
                                                       "password": settings.demo_password}))["profile"]


def test_default_department_role_only_initializes_once(client, login, isolated_db):
    user, path = account(isolated_db)
    admin = login("admin")
    first = sign_in(client, user)
    assert [row["code"] for row in first["roles"]] == ["CW-03"]
    assert "finance_data" in first["menus"]
    data(client.put(path + "/roles", headers=admin, json={"role_codes": []}))
    saved = data(client.get(path + "/effective-permissions", headers=admin))
    assert not saved["assigned_roles"]
    again = sign_in(client, user)
    assert again["menus"] == saved["menu_keys"] and "finance_data" not in again["menus"]
    assert [row["code"] for row in again["roles"]] == ["EMP"]
    assert not user.roles


@pytest.mark.parametrize("endpoint", ["roles", "already_empty", "permissions", "personal"])
def test_explicit_role_choice_before_first_login_is_preserved(client, login, isolated_db, endpoint):
    user, path = account(isolated_db, role="CW-02" if endpoint == "roles" else None)
    admin = login("admin")
    if endpoint in {"roles", "already_empty"}:
        data(client.put(path + "/roles", headers=admin, json={"role_codes": []}))
        # 请求结束后必须已写入选择，不能依赖下一次请求意外提交。
        assert not isolated_db.new
    else:
        before = data(client.get(path + "/effective-permissions", headers=admin))
        personal = {"menus": ["imports"], "buttons": [], "data_scope": "self"}
        data(client.put(path + "/permissions", headers=admin, json={
            "role_codes": [], "permissions": personal if endpoint == "personal" else None,
            "expected_revision": before["permission_revision"]}))
    saved = data(client.get(path + "/effective-permissions", headers=admin))
    first = sign_in(client, user)
    assert not user.roles
    assert first["menus"] == saved["menu_keys"] and "finance_data" not in first["menus"]
    assert first["permission_revision"] == saved["login_permission_revision"]


def test_stale_shared_role_edits_and_new_assignments_require_review(client, login, isolated_db):
    user, path = account(isolated_db, role="EMP")
    admin = login("admin")
    role = role_by_code(isolated_db, "CW-02")
    role.permissions = {"portal": "finance"}
    isolated_db.commit()

    def cashier():
        rules = data(client.get("/api/v1/admin/roles", headers=admin))["roles"]
        return next(row for row in rules if row["code"] == "CW-02")

    before = data(client.get(path + "/effective-permissions", headers=admin))
    initial = cashier()
    change = {"menus": ["contracts"], "buttons": ["contracts:export"], "data_scope": "dept",
              "expected_revision": initial["revision"]}
    endpoint = "/api/v1/admin/roles/CW-02"
    for invalid in ({"buttons": ["not:a:button"]}, {"buttons": ["*"]}, {"menus": ["admin"]}):
        assert client.put(endpoint, headers=admin, json={**change, **invalid}).status_code == 400
    data(client.put(endpoint, headers=admin, json=change))
    current = cashier()
    assert current["revision"] != initial["revision"] and current["portal"] == "finance"
    assert client.put(endpoint, headers=admin, json={**change, "buttons": []}).status_code == 409
    grant = {"role_codes": ["CW-02"], "expected_revision": before["permission_revision"],
             "expected_role_revisions": {"CW-02": initial["revision"]}}
    assert client.put(path + "/permissions", headers=admin, json=grant).status_code == 409
    grant["expected_role_revisions"] = {"CW-02": current["revision"]}
    updated = data(client.put(path + "/permissions", headers=admin, json=grant))
    actual = sign_in(client, user)
    assert actual["buttons"] == updated["buttons"] == ["contracts:export"]
    assert actual["menus"] == updated["menu_keys"] and "contracts" in actual["menus"]
    assert actual["data_scope"] == updated["data_scope"] == "dept"


def test_account_card_explains_starter_and_feedback_limits(client, login, isolated_db):
    db = isolated_db
    user, path = account(db, role=STARTER_ROLE)
    admin = login("admin")
    department = SysDepartment(dept_code="TECHTEST", name=TECHNICAL_DEPARTMENT)
    db.add(department)
    user.department = department
    db.commit()
    before = data(client.get(path + "/effective-permissions", headers=admin))
    assert not before["xiaoju_enabled"] and before["feedback_denial"]
    assert before["department_menus"] == ["technical_orders"]
    assert "technical_orders" not in before["menu_keys"]
    assert any("小聚" in note for note in before["access_notes"])
    opened = data(client.put(path + "/permissions", headers=admin, json={
        "role_codes": [STARTER_ROLE], "expected_revision": before["permission_revision"],
        "permissions": {"menus": ["portal", "operations"], "buttons": [], "data_scope": "self"}}))
    assert opened["xiaoju_enabled"] and "反馈运营任务" in opened["feedback_denial"]
    limited = data(client.put(path + "/permissions", headers=admin, json={
        "role_codes": [STARTER_ROLE], "expected_revision": opened["permission_revision"],
        "permissions": {"menus": ["portal", "operations"], "buttons": ["operations:feedback"],
                        "sections": {"operations": []}, "data_scope": "self"}}))
    assert limited["xiaoju_enabled"] and "任务情况" in limited["feedback_denial"]
    user.access_token_hint = "test-hint"
    db.commit()
    data(client.put(path + "/status", headers=admin, json={"status": 2}))
    stopped = data(client.get(path + "/effective-permissions", headers=admin))
    assert not stopped["xiaoju_enabled"] and not stopped["menu_keys"] and not user.access_token_hint
