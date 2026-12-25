"""企业微信个人数据同步：落库、幂等、移除标记与账号隔离。"""
import uuid

import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.integration.wecom.crypto import parse_contact_event
from app.models import SysUser, SysWecomItem
from app.services import wecom_cli_service as cli, wecom_sync_service as sync
from app.services.xiaoju_tools import private_bytes, private_write

TODO = {"items": [{"todo_id": "todo-1", "title": "提交项目周报", "description": "本周进度与风险",
                   "status": "pending", "deadline": {"time": "2026-10-25 18:00:00"}}], "has_more": False}
SCHEDULE = {"schedule_list": [{"schedule_id": "sch-1", "subject": "项目周会", "begin_time": "2026-10-24 10:00:00",
                               "end_time": "2026-10-24 11:00:00", "description": "会议室 A"}]}


def _bind(uid: int) -> None:
    from app.core.db import SessionLocal
    with SessionLocal() as local:
        user = local.get(SysUser, uid)
        marker = {"account_stamp": cli.account_stamp(user), "identity_verified": True,
                  "identity_version": 2, "identity_key": cli.identity_key(user)}
    private_write(cli.home(uid) / "binding.json",
                  {"user_id": uid, "binding_id": uuid.uuid4().hex, "services": [], **marker})
    private_bytes(cli.home(uid) / "config/credentials.enc", b"enc")
    private_bytes(cli.home(uid) / "config/.encryption_key", b"key")


@pytest.fixture
def synced(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    binary = tmp_path / "wecom-cli"
    binary.touch()
    monkeypatch.setattr(settings, "wecom_cli_bin", str(binary))
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    other = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "zhaoli"))
    monkeypatch.setattr(settings, "wecom_corp_id", "test-personal-sync")
    person = db.get(SysUser, uid)
    original = person.preferences
    person.preferences = {**(original or {}), "company_directory": {
        "corp_id": settings.wecom_corp_id, "userid": person.wecom_userid}}
    db.execute(delete(SysWecomItem).where(SysWecomItem.user_id.in_([uid, other])))
    db.commit()
    calls = []

    def fake_run(user_id, args, **kwargs):
        calls.append(args)
        return TODO if args[0] == "todo" else SCHEDULE

    monkeypatch.setattr(cli, "_run", fake_run)
    try:
        _bind(uid)
        yield uid, other, calls
    finally:
        db.rollback()
        db.get(SysUser, uid).preferences = original
        db.execute(delete(SysWecomItem).where(SysWecomItem.user_id == uid))
        db.commit()


def test_sync_writes_then_updates_without_duplicates(synced, db):
    uid, _, calls = synced
    first = sync.sync_user(db, uid)
    assert first["todo"] == {"items": 1, "created": 1, "updated": 0}
    assert first["calendar"] == {"items": 1, "created": 1, "updated": 0}

    second = sync.sync_user(db, uid)
    assert second["todo"] == {"items": 1, "created": 0, "updated": 1}
    rows = db.scalars(select(SysWecomItem).where(SysWecomItem.user_id == uid)).all()
    assert len(rows) == 2
    todo = next(row for row in rows if row.service == "todo")
    assert todo.title == "提交项目周报" and todo.ends_at is not None

    status = sync.status(db, uid)
    assert status["bound"] is True and status["last_sync_at"] is not None
    assert status["available"] and status["identity_verified"] and status["binding_state"] == "ready"
    assert {item["service"]: item["items"] for item in status["counts"]} == {"todo": 1, "calendar": 1}
    assert calls and calls[0][0] == "todo"  # 确实通过 CLI 拉取过


def test_removed_todo_is_marked_not_deleted(synced, db, monkeypatch):
    uid, _, _ = synced
    sync.sync_user(db, uid)
    monkeypatch.setattr(cli, "_run", lambda user_id, args, **kwargs: {"items": [], "has_more": False}
                        if args[0] == "todo" else SCHEDULE)
    sync.sync_user(db, uid)
    todo = db.scalar(select(SysWecomItem).where(SysWecomItem.user_id == uid, SysWecomItem.service == "todo"))
    assert todo.status == "removed"
    assert all(item["service"] != "todo" for item in sync.items(db, uid))


def test_items_are_isolated_per_account(synced, db):
    uid, other, _ = synced
    sync.sync_user(db, uid)
    assert len(sync.items(db, uid)) == 2
    assert sync.items(db, other) == []


def test_status_records_sync_time_even_without_items(synced, db, monkeypatch):
    uid, _, _ = synced
    monkeypatch.setattr(cli, "_run", lambda user_id, args, **kwargs: {"items": [], "has_more": False}
                        if args[0] == "todo" else {"schedule_list": []})
    assert sync.sync_user(db, uid)["todo"]["items"] == 0
    status = sync.status(db, uid)
    assert status["last_sync_at"] is not None
    assert all(item["items"] == 0 for item in status["counts"])


def test_contact_event_parsed():
    xml = ("<xml><ToUserName>ww1</ToUserName><Event>change_contact</Event>"
           "<ChangeType>update_user</ChangeType><UserID>zhangsan</UserID></xml>")
    event = parse_contact_event(xml)
    assert event == {"change_type": "update_user", "user_id": "zhangsan", "department_id": "", "name": ""}
    assert parse_contact_event("<xml><Event>sys_approval_change</Event></xml>") is None


def test_switching_binding_hides_old_items_counts_and_last_attempt(synced, db):
    from app.services.wecom_cli_bind import unbind
    uid, _, _ = synced
    sync.sync_user(db, uid)
    assert len(sync.items(db, uid)) == 2
    unbind(uid)
    assert not sync.items(db, uid)
    _bind(uid)
    status = sync.status(db, uid)
    assert not status["last_attempt_at"] and not status["last_sync_at"]
    assert not any(item["items"] for item in status["counts"])
    assert not sync.items(db, uid)
    sync.sync_user(db, uid)
    assert len(sync.items(db, uid)) == 2


def test_switch_during_sync_rolls_back_old_binding(synced, db, monkeypatch):
    from app.core.response import BizError
    uid, _, _ = synced

    def changed(user_id, args, **kwargs):
        assert kwargs["binding_id"]
        if args[0] == "calendar":
            _bind(uid)
            return SCHEDULE
        return TODO

    monkeypatch.setattr(cli, "_run", changed)
    with pytest.raises(BizError, match="连接已变化"):
        sync.sync_user(db, uid)
    assert not sync.items(db, uid)
    assert not list(db.scalars(select(SysWecomItem).where(SysWecomItem.user_id == uid)))


def test_unverified_user_cannot_access_stored_snapshots(synced, db, monkeypatch):
    uid, _, calls = synced
    sync.sync_user(db, uid)
    calls.clear()
    monkeypatch.setattr(cli, "status", lambda _: {"available": False, "identity_verified": False,
                                                  "binding_state": "identity_unverified", "message": "未核验身份"})
    info = sync.status(db, uid)
    assert not info["bound"] and not info["available"] and not info["identity_verified"]
    assert info["binding_state"] == "identity_unverified"
    assert not info["last_attempt_at"] and not info["last_sync_at"]
    assert not any(row["items"] for row in info["counts"])
    assert not sync.items(db, uid)
    assert sync.sync_user(db, uid)["skipped"] and not calls


def test_receipts_cannot_survive_binding_change(synced, db):
    from app.core.response import BizError
    from app.services import xiaoju_business as business
    uid, _, _ = synced
    sync.sync_user(db, uid)
    runner = business.BusinessExecutor(uid)
    result = runner.execute("wecom_personal.sync_items", {})
    assert business.read_result(result["result_id"], uid)["data"]["items"]
    _bind(uid)
    with pytest.raises(BizError, match="连接已变化"):
        business.read_result(result["result_id"], uid)


def test_legacy_binding_and_replaced_account_cannot_inherit_snapshots(synced, db, client, login):
    from tests.conftest import data
    uid, _, calls = synced
    headers = login("chenjing")
    sync.sync_user(db, uid)
    api = "/api/v1/wecom-personal/sync"
    assert len(data(client.get(api + "/items", headers=headers))["items"]) == 2
    calls.clear()
    manifest = cli.saved_binding(uid)
    for key in ("identity_version", "identity_key"):
        manifest.pop(key)
    private_write(cli.home(uid) / "binding.json", manifest)
    assert not cli.binding(uid)
    info = data(client.get(api, headers=headers))
    assert not info["available"] and not info["identity_verified"] and info["binding_state"] == "identity_unverified"
    assert not data(client.get(api + "/items", headers=headers))["items"]
    _bind(uid)
    user = db.get(SysUser, uid)
    user.preferences = {"company_directory": {"corp_id": settings.wecom_corp_id, "userid": "other-directory-user"}}
    db.commit()
    assert not cli.binding(uid)
    assert not sync.items(db, uid)
    assert sync.sync_user(db, uid)["skipped"] and not calls


@pytest.mark.parametrize("shape", ["missing_rows", "missing_cursor", "partial"])
def test_incomplete_upstream_snapshot_preserves_previous_todos(db, synced, monkeypatch, shape):
    uid, _, _ = synced
    assert sync.sync_outcome(sync.sync_user(db, uid)) == "success"

    def incomplete(user_id, args, **kwargs):
        if args[0] == "calendar":
            return SCHEDULE
        if shape == "missing_rows":
            return {"unexpected": []}
        if shape == "missing_cursor":
            return {"items": [], "has_more": True}
        import json
        cursor = int(json.loads(args[-1]).get("cursor") or 0)
        return {"items": [{"todo_id": f"probe-{cursor}"}], "has_more": True, "next_cursor": str(cursor + 1)}

    monkeypatch.setattr(cli, "_run", incomplete)
    result = sync.sync_user(db, uid)
    assert sync.sync_outcome(result) == "partial"
    assert [item["title"] for item in sync.items(db, uid, service="todo")] == ["提交项目周报"]
    assert any(c["service"] == "todo" and c["last_result"] == "failed" for c in sync.status(db, uid)["counts"])
