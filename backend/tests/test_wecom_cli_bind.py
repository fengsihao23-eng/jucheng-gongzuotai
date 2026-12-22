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
    monkeypatch.setattr(cli, "directory_ready", lambda: True)
    return binary


LOOKUP = cli._directory_lookup
READY = cli.directory_ready
OPAQUE = "wo" + "a" * 30
WHO = ("<extra_identity_context>\n机器人身份：\n名字：测试机器人\nID：bot\n"
       f"授权真人用户身份：\n名字：同名员工\nID：{OPAQUE}\n</extra_identity_context>")
IDENTITY = {"name": "identity", "methods": [{"name": "identity.whoami"}]}


@pytest.fixture(autouse=True)
def directory(db, monkeypatch):
    corp = "test-corp"
    monkeypatch.setattr(settings, "wecom_corp_id", corp)
    people = list(db.scalars(select(SysUser).where(SysUser.wecom_userid.in_(["sunyan","chenjing","zhaoli"]))))
    original = {u.id: u.preferences for u in people}
    for u in people:
        u.preferences = {**(u.preferences or {}), "company_directory": {"corp_id": corp, "userid": u.wecom_userid}}
    db.commit()
    current, probe, services = {}, cli._probe, bind._services
    def reply(config, args):
        if args != ["identity", "whoami"]:
            return probe(config, args)
        uid = int(config.parent.parent.name if config.parent.name == ".bind" else config.parent.name)
        current["userid"] = next(u.wecom_userid for u in people if u.id == uid)
        return {"extra_identity_context": WHO}

    monkeypatch.setattr(cli, "_probe", reply)
    monkeypatch.setattr(bind, "_services", lambda config: services(config) + [IDENTITY])
    monkeypatch.setattr(cli, "_directory_lookup", lambda opaque: {"userid":current["userid"],"status":1,"enable":1})
    try:
        yield next(u for u in people if u.wecom_userid == "sunyan")
    finally:
        db.rollback()
        for uid, prefs in original.items():
            db.get(SysUser, uid).preferences = prefs
        db.commit()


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
        '{"user_id": %d, "binding_id": "%s", "services": [{"name":"identity","methods":[{"name":"identity.whoami"}]}]}' % (uid, "a" * 32))
    response = client.post("/api/v1/wecom-personal/bind", headers=login("sunyan"))
    assert response.json()["data"]["reused"] and response.json()["data"]["state"] == "ready"


def test_unauthorized_is_not_authorized(cli_env):
    cli_env.write_text(FAKE.replace("Status: authorized", "unauthorized"))
    assert not bind._authorized(cli_env.parent)
    cli_env.write_text(FAKE.replace("Status: authorized", "authorized"))
    assert bind._authorized(cli_env.parent)


def test_only_exact_session_completes_and_concurrent_poll_is_idempotent(cli_env, monkeypatch, directory):
    uid = directory.id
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


def test_multi_tab_cancel_and_expire_keep_existing_connection(cli_env, monkeypatch, directory):
    uid = directory.id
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


def test_expired_connection_can_replace_without_early_unbind(cli_env, monkeypatch, directory):
    uid = directory.id
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    bind.status(uid, bind.start(uid)["session_id"])
    old_id = cli.binding(uid)["binding_id"]
    cli_env.write_text(FAKE.replace("Status: authorized", "unauthorized"))
    assert cli.connection_status(uid)["binding_state"] == "expired"
    sid = bind.start(uid)["session_id"]
    assert not cli.binding(uid) and cli.saved_binding(uid)["binding_id"] == old_id
    cli_env.write_text(FAKE)
    assert bind.status(uid, sid)["state"] == "ready"
    assert cli.binding(uid)["binding_id"] != old_id
    with pytest.raises(BizError, match="连接已变化"):
        cli._owned(uid, old_id)


def test_manifest_failure_restores_original_binding(cli_env, monkeypatch, directory):
    uid = directory.id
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


@pytest.mark.parametrize("context", [
    "", None, "机器人 UserID: sunyan\nCorpID: test-corp", "授权人 UserID: sunyan\nCorpID: test-corp",
    WHO.replace(OPAQUE, "sunyan"), WHO.replace("授权真人用户身份：", "机器人身份："),
    WHO.replace("\n</extra", "\nID：wo" + "z"*30 + "\n</extra"),
    WHO.replace("同名员工", "另一个\nID：" + OPAQUE), WHO + WHO, WHO[:-1],
])
def test_identity_requires_one_canonical_human_section(cli_env, directory, monkeypatch, context):
    monkeypatch.setattr(cli, "_probe", lambda *a: {"extra_identity_context":context})
    monkeypatch.setattr(cli, "_directory_lookup", lambda *a: pytest.fail("无明确授权人不得查询其他成员"))
    with pytest.raises(BizError) as error:
        cli.check_identity(cli.home(directory.id) / "config", [IDENTITY], directory.id)
    assert error.value.data["binding_state"] == "identity_unverified"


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
    assert done["state"] == "ready" and done["identity_verified"] is True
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
    with pytest.raises(BizError):
        bind.start(user.id, account_stamp="old-directory-identity")
    sid = bind.start(user.id)["session_id"]
    with monkeypatch.context() as change:
        change.setattr(cli, "account_stamp", lambda _: "moved")
        assert bind.status(user.id, sid)["state"] == "failed"
    assert not cli.binding(user.id)
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    sid = bind.start(user.id, account_stamp=cli.account_stamp(user))["session_id"]
    assert bind.status(user.id, sid)["state"] == "ready"
    monkeypatch.setattr(cli, "account_stamp", lambda _: "different-company")
    assert cli.status(user.id)["binding_state"] == "identity_mismatch"
    with pytest.raises(BizError):
        cli._owned(user.id)


def test_legacy_flag_not_authority_and_only_exact_corporate_lookup_upgrades(directory, cli_env, monkeypatch):
    from app.services.xiaoju_tools import private_bytes, private_write

    uid = directory.id
    config = cli.home(uid) / "config"
    private_bytes(config / "credentials.enc", b"fixture")
    private_bytes(config / ".encryption_key", b"fixture")
    original = {"user_id": uid, "binding_id": uuid.uuid4().hex, "services": [IDENTITY],
                "identity_verified": True, "account_stamp": cli.account_stamp(directory)}
    private_write(cli.home(uid) / "binding.json", original)
    cli._mark(uid, original, "ready", True)
    assert cli.saved_binding(uid) and not cli.binding(uid) and not cli.status(uid)["available"]
    assert not cli.operations(uid)
    with pytest.raises(BizError):
        cli._owned(uid)
    with monkeypatch.context() as c:
        c.setattr(cli, "_directory_lookup", lambda _: {"userid":directory.wecom_userid})
        assert cli.connection_status(uid)["binding_state"] == "identity_unverified"
    assert cli.saved_binding(uid) == original and cli.binding(uid) is None
    info = cli.connection_status(uid)
    assert info["available"] and info["identity_verified"] is True
    assert cli.binding(uid)["binding_id"] == original["binding_id"]
    assert OPAQUE not in str(cli.binding(uid)) and OPAQUE not in str(info)


@pytest.mark.parametrize("response", [None, {}, {"userid":"sunyan"}, {"userid":"sunyan","enable":1,"status":0},
    {"userid":"SUNYAN","status":1,"enable":1}, {"userid":"sunyan","enable":True,"status":True},
    {"userid":"sunyan","corp_id":"wrong","status":1,"enable":1}, {"userid":"sunyan","status":1,"enable":0},
    {"errcode":60111,"userid":"sunyan","status":1,"enable":1}])
def test_issuer_exact_account_and_active_membership_required(cli_env, directory, response, monkeypatch):
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    monkeypatch.setattr(cli, "_directory_lookup", lambda opaque: response)
    sid = bind.start(directory.id)["session_id"]
    result = bind.status(directory.id, sid)
    assert result["state"] == "failed" and not result["identity_verified"]
    assert result["binding_state"] in ("identity_unverified", "identity_mismatch")
    assert not cli.saved_binding(directory.id) and not bind._root(directory.id).exists()


def test_cli_read_and_write_recheck_before_dispatch(cli_env, directory, monkeypatch):
    uid = directory.id
    monkeypatch.setenv("JC_FAKE_COMPLETE", "1")
    ready = bind.status(uid, bind.start(uid)["session_id"])
    assert ready["state"] == "ready"
    old = cli.binding(uid)
    monkeypatch.setattr(cli, "_invoke", lambda *args: pytest.fail("不应调用真实业务接口"))
    monkeypatch.setattr(cli, "_directory_lookup", lambda _: {"userid":"foreign","status":1,"enable":1})
    for command in (["doc","create"], ["doc","search"]):
        with pytest.raises(BizError) as e:
            cli._run(uid, command, binding_id=old["binding_id"])
        assert e.value.data["binding_state"] == "identity_mismatch"
        assert OPAQUE not in str(e.value)
    assert not cli.binding(uid) and not cli.operations(uid)
    assert bind.status(uid, ready["session_id"])["state"] == "failed"


def test_no_mock_fallback_even_if_local_names_match(cli_env, directory, monkeypatch):
    from app.integration.wecom.credentials import Gateway
    from app.services import wecom_cli_service as service
    monkeypatch.setattr(service, "_directory_lookup", LOOKUP)
    monkeypatch.setattr(cli, "directory_ready", READY)
    monkeypatch.setattr(settings, "data_source_overrides", "wecom:mock")
    monkeypatch.setattr(Gateway, "call", lambda *a, **k: pytest.fail("不能用模拟通讯录证明身份"))
    assert cli.connection_status(directory.id)["binding_state"] == "directory_unavailable"
    with pytest.raises(BizError):
        bind.start(directory.id)
    with pytest.raises(BizError) as err:
        cli.check_identity(cli.home(directory.id) / "config", [IDENTITY], directory.id)
    assert err.value.data["binding_state"] == "identity_unverified"


def test_directory_gateway_only_receives_the_author_id(cli_env, directory, monkeypatch):
    from app.integration.wecom.credentials import Gateway, WeComApiError
    monkeypatch.setattr(cli, "_directory_lookup", LOOKUP)
    monkeypatch.setattr(cli, "directory_ready", READY)
    monkeypatch.setattr(settings,"data_source_overrides","wecom:live")
    monkeypatch.setattr(settings, "wecom_secret", "fixture-only")
    def lookup(provider, method, path, **kwargs):
        assert (provider, method, path) == ("app", "GET", "/cgi-bin/user/get")
        assert kwargs["params"] == {"userid": OPAQUE}
        return {"userid": "sunyan", "status": 1, "enable": 1}
    monkeypatch.setattr(Gateway, "call", lookup)
    assert cli.check_identity(cli.home(directory.id) / "config", [IDENTITY], directory.id)
    def failed(*args, **kwargs):
        raise WeComApiError(60111, "hidden internal details")
    monkeypatch.setattr(Gateway, "call", failed)
    with pytest.raises(BizError) as error:
        cli.check_identity(cli.home(directory.id) / "config", [IDENTITY], directory.id)
    assert error.value.code == 40301 and "hidden internal details" not in str(error.value)
