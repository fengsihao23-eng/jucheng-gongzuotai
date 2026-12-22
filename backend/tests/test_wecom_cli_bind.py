"""企业微信个人连接自助绑定：扫码会话、状态推进、凭证落位与账号隔离。"""
from concurrent.futures import ThreadPoolExecutor
import stat
import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import SysUser
from app.services import wecom_cli_bind as bind, wecom_cli_service as cli

FAKE = """#!/bin/sh
case "$1 $2" in
  "auth init")
    mkdir -p "$WECOM_CLI_CONFIG_DIR"
    if [ "$JC_FAKE_COMPLETE" = "1" ]; then
      printf 'encrypted-test-only' > "$WECOM_CLI_CONFIG_DIR/credentials.enc"
      printf 'test-key-only' > "$WECOM_CLI_CONFIG_DIR/.encryption_key"
    fi
    head -c 4096 /dev/zero | tr '\\0' 'x' > qr.png
    sleep 4
    ;;
  "auth show")
    echo "Status: authorized"
    ;;
  "schema list")
    echo '[{"name":"doc","methods":[{"name":"doc.search","description":"检索文档"}]}]'
    ;;
esac
"""


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    binary = tmp_path / "wecom-cli"
    binary.write_text(FAKE)
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(settings, "wecom_cli_bin", str(binary))
    monkeypatch.setenv("JC_FAKE_COMPLETE", "0")
    return binary


def test_scan_session_turns_into_binding(cli_env, db):
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    started = bind.start(uid)
    assert started["state"] == "pending"
    qr = bind.qr_path(uid, started["session_id"])
    assert qr.is_file() and qr.stat().st_size > 512
    assert bind.status(uid, started["session_id"])["state"] == "pending"

    # 模拟员工在企业微信里扫码确认：CLI 把凭证写进本次会话目录
    config = cli.home(uid) / ".bind" / "config"
    (config / "credentials.enc").write_bytes(b"encrypted-test-only")
    (config / ".encryption_key").write_bytes(b"test-key-only")

    done = bind.status(uid, started["session_id"])
    assert done["state"] == "ready" and done["operations"] == 1
    document = cli.binding(uid)
    assert document["user_id"] == uid and document["source"] == "self-service"
    assert (cli.home(uid) / "config" / "credentials.enc").is_file()
    assert not (cli.home(uid) / ".bind").exists()

    # 会话目录清理后继续轮询仍返回就绪，不会报会话不存在
    assert bind.status(uid, started["session_id"])["state"] == "ready"

    assert bind.unbind(uid)["state"] == "unbound"
    assert cli.binding(uid) is None


def test_only_owner_can_read_session(cli_env, db):
    owner = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "zhaoli"))
    other = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "wujun"))
    started = bind.start(owner)
    with pytest.raises(BizError):
        bind.status(other, started["session_id"])
    with pytest.raises(BizError):
        bind.qr_path(other, started["session_id"])
    bind.cancel(owner, started["session_id"])
    assert bind.status(owner, started["session_id"])["state"] == "cancelled"


def test_api_reuses_existing_binding_for_bound_account(cli_env, db, client, login):
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "sunyan"))
    config = cli.home(uid) / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "credentials.enc").write_bytes(b"enc")
    (config / ".encryption_key").write_bytes(b"key")
    (cli.home(uid) / "binding.json").write_text(
        '{"user_id": %d, "binding_id": "%s", "services": []}' % (uid, "a" * 32))
    response = client.post("/api/v1/wecom-personal/bind", headers=login("sunyan"))
    assert response.json()["data"]["reused"] and response.json()["data"]["state"] == "ready"


def test_unauthorized_is_not_authorized(cli_env):
    cli_env.write_text(FAKE.replace("Status: authorized", "unauthorized"))
    assert not bind._authorized(cli_env.parent)
    cli_env.write_text(FAKE.replace("Status: authorized", "authorized"))
    assert bind._authorized(cli_env.parent)


def test_only_exact_session_completes_and_concurrent_poll_is_idempotent(cli_env, monkeypatch):
    uid = 98701
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    sid = bind.start(uid)["session_id"]
    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(lambda _: bind.status(uid, sid), (1, 2)))
    assert done[0] == done[1] and done[0]["state"] == "ready"
    with pytest.raises(BizError):
        bind.status(uid, uuid.uuid4().hex)
    with pytest.raises(BizError):
        bind.qr_bytes(uid, sid)
    assert bind.cancel(uid, sid)["state"] == "ready"
    assert bind.start(uid)["reused"]


def test_multi_tab_cancel_and_expire_keep_existing_connection(cli_env, monkeypatch):
    uid = 98702
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    first = bind.start(uid)
    bind.status(uid, first["session_id"])
    active = cli.binding(uid)["binding_id"]
    monkeypatch.setenv("JC_FAKE_COMPLETE", "0")
    sid = bind.start(uid, replace=True)["session_id"]
    assert sid != first["session_id"] and bind.start(uid, replace=True)["session_id"] == sid
    assert bind.cancel(uid, sid)["state"] == "cancelled"
    assert bind.cancel(uid, sid)["state"] == "cancelled"
    third = bind.start(uid, replace=True)
    with pytest.raises(BizError):
        bind.qr_path(uid, sid)
    monkeypatch.setattr(bind, "SESSION_TTL", 0)
    with pytest.raises(BizError):
        bind.qr_bytes(uid, third["session_id"])
    assert bind.status(uid, third["session_id"])["state"] == "expired"
    assert cli.binding(uid)["binding_id"] == active


def test_expired_connection_can_replace_without_early_unbind(cli_env, monkeypatch):
    uid = 98703
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    bind.status(uid, bind.start(uid)["session_id"])
    old_id = cli.binding(uid)["binding_id"]
    cli_env.write_text(FAKE.replace("Status: authorized", "unauthorized"))
    assert cli.connection_status(uid)["binding_state"] == "expired"
    sid = bind.start(uid)["session_id"]
    assert cli.binding(uid)["binding_id"] == old_id
    cli_env.write_text(FAKE)
    assert bind.status(uid, sid)["state"] == "ready"
    assert cli.binding(uid)["binding_id"] != old_id
    with pytest.raises(BizError, match="连接已变化"):
        cli._owned(uid, old_id)


def test_manifest_failure_restores_original_binding(cli_env, monkeypatch):
    uid = 98704
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    bind.status(uid, bind.start(uid)["session_id"])
    old_id = cli.binding(uid)["binding_id"]
    sid = bind.start(uid, replace=True)["session_id"]
    original = bind.private_write

    def fail(path, doc):
        if path.name == "binding.json":
            raise OSError()
        original(path, doc)

    monkeypatch.setattr(bind, "private_write", fail)
    assert bind.status(uid, sid)["state"] == "pending"
    assert cli._owned(uid)["binding_id"] == old_id
    bind.cancel(uid, sid)


def test_identity_check_needs_employee_and_company(cli_env, monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext
    from app.core import db as core_db
    account = SimpleNamespace(wecom_userid="test-employee", is_deleted=False, status=1, workbench_enabled=True,
                              preferences={"company_directory": {"corp_id": "test-corp", "userid": "test-employee"}})
    monkeypatch.setattr(core_db, "SessionLocal", lambda: nullcontext(SimpleNamespace(get=lambda *args: account)))
    monkeypatch.setattr(settings, "wecom_corp_id", "test-corp")
    services = [{"name": "identity", "methods": [{"name": "identity.whoami"}]}]

    def check(text):
        monkeypatch.setattr(cli, "_probe", lambda *a: {"extra_identity_context": text})
        return cli.check_identity(cli_env.parent, services, 1)

    assert not check("机器人 UserID: test-employee\n昵称：张三\nCorpID: test-corp")
    assert check("授权真人用户 UserID: test-employee\nCorpID: test-corp")
    for context in ["授权人 UserID: different", "CorpID: other"]:
        with pytest.raises(BizError) as error:
            check(context)
        assert error.value.data["binding_state"] == "identity_mismatch"
        assert context not in str(error.value)


def test_personal_api_only_serves_live_owner_qr(cli_env, client, login, db):
    p = login("sunyan")
    other = login("wujun")
    base = "/api/v1/wecom-personal/bind"
    response = client.post(base, headers=p)
    assert "no-store" in response.headers["Cache-Control"]
    session_id = response.json()["data"]["session_id"]
    path = f"{base}/{session_id}"
    assert client.get(path + "/qr", headers=p).content == b"x" * 4096
    for url in [path, path + "/qr"]:
        assert client.get(url, headers=other).status_code == 404
    assert client.delete(path, headers=other).status_code == 404
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "sunyan"))
    config = bind._root(uid) / "config"
    (config / "credentials.enc").write_bytes(b"test-only")
    (config / ".encryption_key").write_bytes(b"test-only")
    done = client.get(path, headers=p).json()["data"]
    assert done["state"] == "ready" and not done["identity_verified"]
    assert client.get(path + "/qr", headers=p).status_code == 404
    assert client.post(base, headers=p).json()["data"]["reused"]
    replacement = client.post(base + "?replace=true", headers=p).json()["data"]["session_id"]
    assert replacement != session_id
    assert client.delete(base + "/" + replacement, headers=p).json()["data"]["state"] == "cancelled"
    assert cli.status(uid)["available"]
    assert client.delete("/api/v1/wecom-personal/binding", headers=p).json()["data"]["state"] == "unbound"
    assert not cli.binding(uid)


def test_directory_change_stops_pending_and_bound_sessions(cli_env, db, monkeypatch):
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "sunyan"))
    sid = bind.start(user.id, account_stamp="old-directory-identity")["session_id"]
    assert bind.status(user.id, sid)["state"] == "failed"
    assert not cli.binding(user.id)
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    sid = bind.start(user.id, account_stamp=cli.account_stamp(user))["session_id"]
    assert bind.status(user.id, sid)["state"] == "ready"
    monkeypatch.setattr(cli, "account_stamp", lambda _: "different-company")
    assert cli.status(user.id)["binding_state"] == "identity_mismatch"
    with pytest.raises(BizError):
        cli._owned(user.id)
