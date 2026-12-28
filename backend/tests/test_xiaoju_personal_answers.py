"""个人接入只说明已验证的事实，不能拿连接或回执文字替代授权与确认。"""
import io
from pathlib import Path

import pytest
from docx import Document

from app.core.config import settings
from app.services import wecom_cli_service as cli, wecom_sync_service as sync
from app.services import xiaoju_access as access, xiaoju_business as business, xiaoju_personal_answers as answers
from app.services import xiaoju_service as service, xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services.xiaoju_tools import XiaoJuTools
from tests.test_wecom_sync import synced


@pytest.fixture
def tools(synced):
    uid, _, _ = synced
    return XiaoJuTools(uid, session_id=sessions.create(uid)["id"])


def test_failed_sync_does_not_report_zero_or_invent_identity(synced, db, monkeypatch, tools):
    uid, _, _ = synced
    monkeypatch.setattr(cli, "launcher", lambda: Path(__file__))
    sync._write_stamp(uid, {"todo": {"error": "private-message"}, "calendar": {"error": "private-message"}}, cli.binding(uid)["binding_id"])
    status = sync.status(db, uid)
    assert status["last_attempt_at"] and not status["last_sync_at"]
    assert all(item["last_result"] == "failed" for item in status["counts"])
    p = business.principal(uid)
    for message in ("你能读到我企业微信的哪些东西", "开好了", "现在绑定的企业微信是谁的"):
        reply = answers.answer(message, [{"role": "user", "content": "绑定我的企业微信"}], p, {}, tools)
        assert "最近同步失败" in reply and "0 条" not in reply and "private-message" not in reply
    assert "无法仅凭" in reply
    assert not tools.business.actions


def test_mixed_success_and_removed_items(synced, db):
    uid, _, _ = synced
    sync.sync_user(db, uid)
    sync._write_stamp(uid, {"todo": {"error": "retry"}, "calendar": {"items": 1}}, cli.binding(uid)["binding_id"])
    status = sync.status(db, uid)
    assert {r["service"]: r["last_result"] for r in status["counts"]} == {"calendar": "ok", "todo": "failed"}
    assert status["last_sync_at"]


def test_credentials_not_regenerated_for_status_or_missing_menu(tools, monkeypatch):
    p = business.principal(tools.user_id)
    monkeypatch.setattr(tools, "execute", lambda *_: pytest.fail("状态询问不应写入个人配置"))
    answer = answers.answer("连上了吗", [{"role": "user", "content": "帮我接入 WorkBuddy"}], p, {}, tools)
    assert "WorkBuddy" in answer
    p.menus.discard("mcp")
    assert "未开通" in answers.answer("帮我接入 WorkBuddy", [], p, {}, tools)


def test_explicit_workbuddy_setup_always_runs_real_prepare(tools, monkeypatch):
    p = business.principal(tools.user_id)
    p.user.access_token = "already-has-a-token"
    calls = []
    monkeypatch.setattr(tools, "execute", lambda name, args: calls.append((name, args)) or {
        "status": "partial", "message": "已自检并生成配置"
    })
    state, reply = answers.answer("直接帮我接好 WorkBuddy", [], p, {}, tools)
    assert state == "partial" and "自检" in reply
    assert calls == [("prepare_personal_workbuddy", {})]


def test_open_wecom_chat_window_reports_client_boundary(tools, monkeypatch):
    p = business.principal(tools.user_id)
    monkeypatch.setattr(cli, "status", lambda _: {"available": True})
    state, reply = answers.answer("打开和谢斌揆的企微消息界面", [], p, {}, tools)
    assert state == "waiting_input" and "不能直接打开" in reply
    assert not tools.business.actions


def test_local_workbuddy_task_sync_is_not_falsely_reported(tools):
    p = business.principal(tools.user_id)
    state, reply = answers.answer("接入并同步本地workbuddy正在运行的任务", [], p, {}, tools)
    assert state == "waiting_input" and "未标记" in reply


def test_document_is_blank_real_and_local_only(tools):
    result = answers.answer("在企业微信创建一个空的word文档", [], business.principal(tools.user_id), {}, tools)
    assert result[0] == "partial" and "未向企微上传" in result[1]
    raw, _ = workspace.read_file(tools.user_id, tools.session_id, tools.documents[0])
    assert not Document(io.BytesIO(raw)).paragraphs
    assert not tools.business.actions


@pytest.mark.parametrize("matches", [[], [{"name": "甲", "userid": "1"}, {"name": "甲", "userid": "2"}]])
def test_message_never_guesses_recipient(tools, monkeypatch, matches):
    p = business.principal(tools.user_id)
    monkeypatch.setattr(cli, "status", lambda _: {"available": True})
    def read(op, request):
        assert op == "wecom_cli.contact.users.search"
        return {"ok": True, "data": {"users": matches}}
    monkeypatch.setattr(tools.business, "execute", read)
    state, result = answers.answer("帮我在企业微信向 甲 发个信息：你好", [], p, {}, tools)
    assert state == "waiting_input" and "尚未发送" in result


def test_verified_address_still_requires_confirmation(tools, monkeypatch):
    p = business.principal(tools.user_id)
    monkeypatch.setattr(cli, "status", lambda _: {"available": True})
    def lookup(op, request):
        if op == "wecom_cli.contact.users.search":
            return {"ok": True, "data": {"users": [{"name": "甲", "userid": "staff-one"}]}}
        assert op == "wecom_cli.message.send"
        assert request["body"]["chat_id"] == "staff-one" and request["body"]["text"]["content"] == "OK"
        return {"requires_confirmation": True}
    monkeypatch.setattr(tools.business, "execute", lookup)
    state, result = answers.answer("在企微给甲发消息：OK", [], p, {}, tools)
    assert state == "awaiting_confirmation" and "确认前" in result


def test_confirmed_requires_real_successful_receipt():
    text = "我已在界面确认执行单，请先核对已执行回执，继续完成刚才任务的剩余步骤；已完成的操作不要重复提交。"
    action = {"state": "executed", "title": "任务反馈", "result_id": "real"}
    previous = {"business_actions": [action], "business_results": [{"result_id": "other", "ok": True}]}
    assert answers.confirmation_followup(text, previous)[0] == "waiting_input"
    previous["business_results"][0]["result_id"] = "real"
    assert "成功回执" in answers.confirmation_followup(text, previous)
    action["next_action"] = "汇总进度"
    assert answers.confirmation_followup(text, previous) is None


def test_no_fabricated_tender_or_external_actions(db, tools, monkeypatch):
    uid = tools.user_id
    p = business.principal(uid)
    reply = answers.answer("帮我写一份标书", [], p, {}, tools)
    assert "尚未" in str(reply) or "没有标书" in str(reply)
    assert not tools.business.results and not tools.business.actions
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *a: None)
    monkeypatch.setattr(settings, "assistant_host_access", False)
    q = "小聚能替我办哪些事"
    t = service.create(q, [], uid)
    service._run(service.task_root(), t["id"], q, [], uid)
    result = service.read(t["id"], uid)
    assert result["message"].endswith(access.account_answer(access.summary(db, p)))
    assert result["state"] == "succeeded" and not result.get("business_actions")
