"""登录和滑动续期独立于个人企微连接。仅使用测试库、模拟 OAuth 和临时 CLI。"""
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.api import auth
from app.core.config import settings
from app.core.security import decode_jwt
from app.integration.wecom.mock import MockWeCom
from app.models import SysUser
from app.services import wecom_cli_bind as bind, wecom_cli_service as cli
from tests.conftest import data
from tests.test_wecom_cli_bind import cli_env  # noqa: F401

LOGIN = "/api/v1/auth/login"
OAUTH = "/api/v1/auth/wecom/oauth"
ME = "/api/v1/auth/me"
BIND = "/api/v1/wecom-personal/bind"
EMPLOYEE = "limingyuan"
CORP = "wecom-fixture-corp"
OPAQUE = "wo" + "A" * 30


@pytest.fixture
def employee(db, cli_env, monkeypatch):
    """测试平台现有 OAuth 样例账号，补充仅本用例有效的合成企业标记。"""
    def no_network(*args, **kwargs):
        pytest.fail("隔离回归不调用外部企业接口")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    monkeypatch.setattr(settings, "wecom_corp_id", CORP)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 120)
    monkeypatch.setattr(settings, "password_login_enabled", True)
    monkeypatch.setattr(settings, "data_source_overrides", "wecom:mock")
    monkeypatch.setattr(auth, "get_wecom", MockWeCom)
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    person = db.scalar(select(SysUser).where(SysUser.wecom_userid == EMPLOYEE))
    original = person.preferences, person.status, person.workbench_enabled, person.last_login_at
    person.preferences = {**(person.preferences or {}), "company_directory": {"corp_id": CORP, "userid": EMPLOYEE}}
    db.commit()
    try:
        yield person
    finally:
        db.rollback()
        db.refresh(person)
        person.preferences, person.status, person.workbench_enabled, person.last_login_at = original
        db.commit()


@pytest.fixture
def scanner(employee, monkeypatch):
    # 复用现有 CLI 夹具的扫码目录、状态检查、服务发现和解绑，补齐授权人字段。
    identity = SimpleNamespace(employee=EMPLOYEE, corp=CORP, status=1, enable=1)
    services, probe = bind._services, cli._probe

    def available(config):
        return [s for s in services(config) if s.get("name") != "identity"] + [
            {"name": "identity", "methods": [{"name": "identity.whoami"}]}]

    def query(config, args):
        if args == ["identity", "whoami"]:
            return {"extra_identity_context": (
                "<extra_identity_context>\n机器人身份：\n名字：测试机器人\nID：bot123\n"
                f"授权真人用户身份：\n名字：测试人\nID：{OPAQUE}\n</extra_identity_context>")}
        return probe(config, args)

    def lookup(opaque_id):
        assert opaque_id == OPAQUE
        return {"userid": identity.employee, "corp_id": identity.corp, "status": identity.status, "enable": identity.enable}

    monkeypatch.setattr(bind, "_services", available)
    monkeypatch.setattr(cli, "_probe", query)
    monkeypatch.setattr(cli, "_directory_lookup", lookup)
    return identity


def _login(client, method):
    if method == "password":
        return client.post(LOGIN, json={"username": EMPLOYEE, "password": settings.demo_password})
    return client.post(OAUTH, json={"code": f"mock-{EMPLOYEE}"})


def _headers(token):
    return {"Authorization": "Bearer " + token}


def _open(client, employee, method):
    signed_in = data(_login(client, method))
    profile = signed_in["profile"]
    assert profile["id"] == employee.id and profile["userid"] == EMPLOYEE
    assert profile["workbench_enabled"] and profile["menus"]
    return signed_in["token"], profile


def _assert_same_login(client, token, expected):
    response = client.get(ME, headers=_headers(token))
    assert response.status_code == 200
    profile = data(response)
    for field in ("id", "userid", "name", "roles", "menus", "buttons", "data_scope", "permission_revision",
                  "workbench_enabled", "is_admin"):
        assert profile[field] == expected[field]
    return response


def _scan(client, token, replace=False):
    headers = _headers(token)
    start = data(client.post(BIND, params={"replace": replace}, headers=headers))
    assert start["state"] == "pending"
    return data(client.get(BIND + "/" + start["session_id"], headers=headers))


@pytest.mark.parametrize("method", ["password", "oauth"])
def test_normal_sign_in_and_renewal_never_depend_on_personal_cli(employee, client, monkeypatch, method):
    def unused(*args, **kwargs):
        pytest.fail("工作台登录不应依赖个人企微绑定或探测")

    monkeypatch.setattr(cli, "binding", unused)
    monkeypatch.setattr(cli, "saved_binding", unused)
    monkeypatch.setattr(cli, "_directory_lookup", unused)
    monkeypatch.setattr(cli, "_probe", unused)
    # 从实际登录接口签发临近续期窗口的会话，之后恢复正常有效期。
    with monkeypatch.context() as short:
        short.setattr(settings, "jwt_expire_minutes", 10)
        old, profile = _open(client, employee, method)
    renewal = _assert_same_login(client, old, profile)
    renewed = renewal.headers["X-Refresh-Token"]
    before, after = decode_jwt(old), decode_jwt(renewed)
    assert before["sub"] == after["sub"] == str(employee.id)
    assert before["verified_at"] == after["verified_at"] and after["exp"] > before["exp"]
    _assert_same_login(client, renewed, profile)


@pytest.mark.parametrize("method", ["password", "oauth"])
def test_failed_scan_and_timeout_keep_current_login(employee, client, cli_env, monkeypatch, method):
    token, profile = _open(client, employee, method)
    headers = _headers(token)
    with monkeypatch.context() as missing:
        missing.setattr(settings, "wecom_cli_bin", str(cli_env.parent / "absent-test-cli"))
        assert client.post(BIND, headers=headers).status_code == 400
        _assert_same_login(client, token, profile)
        assert _open(client, employee, method)[1]["userid"] == EMPLOYEE
    monkeypatch.setenv("JC_FAKE_COMPLETE", "0")
    session = data(client.post(BIND, headers=headers))["session_id"]
    monkeypatch.setattr(bind, "SESSION_TTL", 0)
    assert data(client.get(BIND + "/" + session, headers=headers))["state"] == "expired"
    assert cli.binding(employee.id) is None and cli.saved_binding(employee.id) is None
    _assert_same_login(client, token, profile)


@pytest.mark.parametrize("field,value", [("employee", "another-test-employee"), ("corp", "another-test-corp"),
                                         ("status", 2), ("enable", 0)])
def test_mismatched_scanner_cannot_change_authenticated_identity(employee, scanner, client, field, value):
    password, profile = _open(client, employee, "password")
    oauth, _ = _open(client, employee, "oauth")
    setattr(scanner, field, value)
    result = _scan(client, oauth)
    assert result["state"] == "failed" and not result.get("identity_verified")
    assert result["binding_state"] == "identity_mismatch"
    assert OPAQUE not in str(result)
    assert cli.binding(employee.id) is None and cli.saved_binding(employee.id) is None
    _assert_same_login(client, password, profile)
    _assert_same_login(client, oauth, profile)
    assert _open(client, employee, "oauth")[1]["id"] == profile["id"]


@pytest.mark.parametrize("method", ["password", "oauth"])
def test_personal_connection_lifecycle_does_not_mutate_login(employee, scanner, client, cli_env, monkeypatch, method):
    with monkeypatch.context() as short:
        short.setattr(settings, "jwt_expire_minutes", 10)
        token, profile = _open(client, employee, method)
    ready = _scan(client, token)
    assert ready["state"] == "ready" and ready["identity_verified"]
    original = cli.binding(employee.id)["binding_id"]
    refresh = _assert_same_login(client, token, profile).headers["X-Refresh-Token"]
    scanner.employee = "other-test-employee"
    failure = _scan(client, refresh, replace=True)
    assert failure["state"] == "failed" and cli.binding(employee.id)["binding_id"] == original
    _assert_same_login(client, refresh, profile)
    scanner.employee = EMPLOYEE
    cli_env.write_text(cli_env.read_text().replace("Status: authorized", "unauthorized"))
    expired = cli.connection_status(employee.id)
    assert expired["binding_state"] == "expired" and not expired["identity_verified"]
    assert cli.saved_binding(employee.id)["binding_id"] == original
    assert cli.binding(employee.id) is None
    _assert_same_login(client, refresh, profile)
    logged_in, _ = _open(client, employee, method)
    result = data(client.delete("/api/v1/wecom-personal/binding", headers=_headers(logged_in)))
    assert result["state"] == "unbound" and cli.binding(employee.id) is None
    assert cli.saved_binding(employee.id) is None
    _assert_same_login(client, refresh, profile)
    _assert_same_login(client, logged_in, profile)


def test_oauth_follows_company_directory_after_unbinding(db, employee, scanner, client, monkeypatch):
    # 切换至正式企业身份核对分支，交换器仍固定为 MockWeCom，不连接外部企业微信。
    monkeypatch.setattr(settings, "data_source_overrides", "wecom:live")
    token, profile = _open(client, employee, "oauth")
    assert _scan(client, token)["state"] == "ready"
    data(client.delete("/api/v1/wecom-personal/binding", headers=_headers(token)))
    _assert_same_login(client, token, profile)
    assert _open(client, employee, "oauth")[1]["id"] == employee.id
    employee.preferences = {"company_directory": {"corp_id": "other-fixture-corp", "userid": EMPLOYEE}}
    db.commit()
    assert _login(client, "oauth").status_code == 403


def test_disabled_account_cannot_use_previous_session_or_login_again(db, employee, scanner, client):
    password, _ = _open(client, employee, "password")
    oauth, _ = _open(client, employee, "oauth")
    assert _scan(client, oauth)["state"] == "ready"
    employee.status = 2
    db.commit()
    for token in (password, oauth):
        denied = client.get(ME, headers=_headers(token))
        assert denied.status_code == 401 and "X-Refresh-Token" not in denied.headers
        assert client.post(BIND, headers=_headers(token)).status_code == 401
    for method in ("password", "oauth"):
        assert _login(client, method).status_code == 403


def test_workbench_revocation_keeps_only_disabled_profile(db, employee, scanner, client):
    token, _ = _open(client, employee, "oauth")
    assert _scan(client, token)["state"] == "ready"
    employee.workbench_enabled = False
    db.commit()
    headers = _headers(token)
    profile = data(client.get(ME, headers=headers))
    assert not profile["workbench_enabled"] and profile["menus"] == [] and profile["buttons"] == []
    assert client.post(BIND, headers=headers).status_code == 403
    assert client.get("/api/v1/wecom-personal/sync", headers=headers).status_code == 403


def test_directory_only_oauth_has_no_dependency_on_local_password(employee, scanner, client, db, monkeypatch):
    # 企业通讯录导入的员工默认没有本地密码，仍可登录并在个人解绑后继续使用原会话。
    monkeypatch.setattr(settings, "data_source_overrides", "wecom:live")
    monkeypatch.setattr(settings, "password_login_enabled", False)
    original = employee.password_hash
    try:
        employee.password_hash = None
        db.commit()
        token, profile = _open(client, employee, "oauth")
        assert _scan(client, token)["state"] == "ready"
        data(client.delete("/api/v1/wecom-personal/binding", headers=_headers(token)))
        _assert_same_login(client, token, profile)
        assert _open(client, employee, "oauth")[1]["id"] == employee.id
        db.refresh(employee)
        assert employee.password_hash is None
    finally:
        employee.password_hash = original
        db.commit()
