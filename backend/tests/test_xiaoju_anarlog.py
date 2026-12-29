"""本地 Anarlog MCP/CLI 连接的权限、分页和安全边界。"""
from app.core.config import settings
from app.services import anarlog_local
from sqlalchemy import select
from app.models import SysUser


def test_anarlog_is_disabled_without_host_access(monkeypatch):
    monkeypatch.setattr(settings, "assistant_host_access", False)
    result = anarlog_local.status()
    assert result["ok"] and not result["available"] and "本机" in result["message"]


def test_list_meetings_uses_local_json_cli_and_pagination(monkeypatch):
    monkeypatch.setattr(settings, "assistant_host_access", True)
    monkeypatch.setattr(anarlog_local, "executable", lambda: "/tmp/anarlog")
    calls = []

    def fake_run(args, **_kwargs):
        calls.append(args)
        return {"ok": True, "available": True, "data": {"meetings": [], "pagination": {"next_offset": None}}}

    monkeypatch.setattr(anarlog_local, "_run", fake_run)
    result = anarlog_local.list_meetings("planning", limit=12, offset=24)
    assert result["ok"]
    assert calls == [["/tmp/anarlog", "--json", "meetings", "--source", "local", "list",
                      "--query", "planning", "--limit", "12", "--offset", "24"]]


def test_proposal_is_staged_and_never_claimed_as_applied(monkeypatch):
    monkeypatch.setattr(settings, "assistant_host_access", True)
    monkeypatch.setattr(anarlog_local, "executable", lambda: "/tmp/anarlog")
    monkeypatch.setattr(anarlog_local, "_run", lambda *_args, **_kwargs: {"ok": True, "available": True, "data": {"id": "p1"}})
    result = anarlog_local.propose_summary("m1", "新的摘要")
    assert result["ok"] and result["pending"] and "尚未应用" in result["message"]


def test_tool_specs_expose_anarlog_reads_and_proposal():
    from app.services.xiaoju_tools import TOOL_SPECS
    names = {item["name"] for item in TOOL_SPECS}
    assert {"anarlog_status", "anarlog_list_meetings", "anarlog_get_meeting",
            "anarlog_get_transcript", "anarlog_propose_summary"} <= names


def test_connector_chat_does_not_describe_anarlog_as_lemoncloud(db):
    from app.core.deps import build_principal
    from app.services import assistant_service
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    reply = assistant_service.chat("检查 Anarlog 接入情况", [], build_principal(user), db=db)
    assert "Anarlog" in reply["message"] and "柠檬云" not in reply["message"]
