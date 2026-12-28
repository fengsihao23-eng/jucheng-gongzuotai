"""小聚生态互联与安全治理综合测试（U19 / U20 / U21 / U22 / U24）。

覆盖范围：
- U19：企微端直接与小聚对话闭环、账号权限映射、msg_id 幂等去重、语音转写文本、确定性快路径、
       写入确认态安全红线（生成带一次性 HMAC 签名的工作台确认卡链接，绝不企微直写）。
- U20：MCP Server 24 工具（含新增 7 个安全只读工具）权限/限流/审计校验，及 /mcp-config/stats?days=30 聚合统计。
- U21：SHA-256 防篡改审计哈希链正常验真 + 篡改某行后精准检出 intact=False 与 broken_ids。
- U22：小聚 AI 治理遥测采集、确认单采纳更新、看板聚合统计与管理员权限路由校验。
- U24：deploy/backup-full.sh 与 deploy/prune-images.sh 语法检查、备份验真与 --dry-run 安全保护预演。
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tarfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.db import engine
from app.core.response import BizError
from app.models import (
    HrVehicle,
    HrVehicleEvent,
    KbDocument,
    LogMcpAudit,
    LogOperation,
    SysUser,
    SysWecomInbound,
)
from app.models.ext_xiaoju_governance import AuditHashChain, XiaojuTelemetryEvent
from tests.conftest import data

REPO_ROOT = Path(__file__).resolve().parents[2]
H_MCP = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}


@pytest.fixture(scope="module", autouse=True)
def governance_tables(seeded):
    """不修改 app/models/__init__.py，在测试会话内直接创建新增治理表。"""
    AuditHashChain.__table__.create(bind=engine, checkfirst=True)
    XiaojuTelemetryEvent.__table__.create(bind=engine, checkfirst=True)
    yield


@pytest.fixture(scope="module")
def mcp_token(client, login):
    cache: dict[str, str] = {}

    def get(userid: str) -> str:
        if userid not in cache:
            cache[userid] = data(client.post("/api/v1/auth/mcp-token/reset", headers=login(userid)))["token"]
        return cache[userid]

    return get


@pytest.fixture(scope="module")
def gov_client(seeded):
    """独立挂载 governance_router 的测试 FastAPI 应用（遵守不修改 app/main.py 边界）。"""
    from app.api.xiaoju_governance import governance_router

    app = FastAPI()

    @app.exception_handler(BizError)
    async def biz_err(_req, exc: BizError):
        return JSONResponse(status_code=exc.http_status, content={"code": exc.code, "message": exc.message, "data": exc.data})

    app.include_router(governance_router, prefix="/api/v1")
    with TestClient(app) as c:
        yield c


def mcp_rpc(client, token: str | None, method: str, params: dict | None = None, rid: int = 1):
    hdr = {**H_MCP, **({"Authorization": f"Bearer {token}"} if token else {})}
    return client.post("/mcp", headers=hdr, json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def mcp_call(client, token: str, tool: str, **args) -> dict:
    resp = mcp_rpc(client, token, "tools/call", {"name": tool, "arguments": args})
    assert resp.status_code == 200, resp.text
    return json.loads(resp.json()["result"]["content"][0]["text"])


# ==============================================================================
# U19：企业微信端直接与小聚对话闭环
# ==============================================================================
def test_wecom_chat_access_and_dedup(db):
    from app.services import xiaoju_wecom_chat as wchat

    # 1. 未绑定账号被安全拒绝且返回友好中文提示
    r_unbound = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="nonexistent_user_999",
        msg_type="text",
        content="我有哪些权限",
        msg_id="msg-unbound-001",
    )
    assert r_unbound["ok"] is False
    assert r_unbound["status"] == "denied"
    assert "未绑定" in r_unbound["message"] or "停用" in r_unbound["message"]

    # 1b. 已停用或未开通工作台账号被拒绝（不越权）
    disabled_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zengli"))
    orig_wb = disabled_user.workbench_enabled
    try:
        disabled_user.workbench_enabled = False
        db.commit()
        r_disabled = wchat.handle_wecom_agent_message(
            db,
            wecom_userid="zengli",
            msg_type="text",
            content="我有哪些权限",
            msg_id="msg-disabled-001",
        )
        assert r_disabled["ok"] is False and r_disabled["status"] == "denied"
    finally:
        disabled_user.workbench_enabled = orig_wb
        db.commit()

    # 1c. 包含密钥的消息被安全拦截
    r_secret = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="chenjing",
        msg_type="text",
        content="帮我保存 api_key=sk-1234567890abcdef1234567890",
        msg_id="msg-secret-001",
    )
    assert r_secret["ok"] is False and r_secret["status"] == "blocked"

    # 2. 合法账号文本快路径 + msg_id 幂等去重
    r1 = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="chenjing",
        msg_type="text",
        content="我有哪些权限",
        msg_id="msg-dedup-001",
    )
    assert r1["ok"] is True
    assert r1["status"] == "fastpath"
    assert r1["fastpath"] is True
    assert "财务经理" in r1["message"]

    # 相同 msg_id 重试 → 幂等去重，不再执行
    r2 = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="chenjing",
        msg_type="text",
        content="我有哪些权限",
        msg_id="msg-dedup-001",
    )
    assert r2["ok"] is True
    assert r2["duplicate"] is True
    assert r2["status"] == "duplicate"

    # 3. 语音消息携带 Recognition 转写文本直达小聚快路径
    r_voice = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="zhengyu",
        msg_type="voice",
        content="",
        recognition="搜 年休假",
        media_id="voice_media_001",
        msg_id="msg-voice-001",
    )
    assert r_voice["ok"] is True
    assert r_voice["status"] == "fastpath"
    assert "知识库" in r_voice["message"]

    # 4. 语音无转写文本 → 友好提示
    r_voice_empty = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="zhengyu",
        msg_type="voice",
        content="",
        media_id="voice_media_empty",
        msg_id="msg-voice-empty-001",
    )
    assert r_voice_empty["ok"] is True
    assert r_voice_empty["status"] == "ignored"
    assert "语音转写" in r_voice_empty["message"]

    # 5. 企微中试图直接要求跳过确认写库 → 安全拦截
    r_direct_write = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="chenjing",
        msg_type="text",
        content="请直接确认执行确认单 action_999 写库",
        msg_id="msg-block-write-001",
    )
    assert r_direct_write["status"] == "blocked_direct_confirm"
    assert r_direct_write["direct_write_blocked"] is True
    assert r_direct_write["reply"]["msg_type"] == "textcard"

    # 6. 单行接驳函数：文本接管、图片事件返回 None
    assert wchat.maybe_handle_wecom_xiaoju_message(db, {"msg_type": "image", "from_user": "chenjing"}) is None
    assert wchat.maybe_handle_wecom_xiaoju_message(db, {"msg_type": "event", "event": "click", "from_user": "chenjing"}) is None
    hook_res = wchat.maybe_handle_wecom_xiaoju_message(
        db,
        {"msg_type": "text", "from_user": "chenjing", "content": "帮助", "msg_id": "msg-hook-001"},
    )
    assert hook_res is not None and hook_res["status"] == "fastpath"


def test_wecom_confirmation_card_hmac_and_no_direct_write(db, monkeypatch):
    from app.services import xiaoju_service, xiaoju_wecom_chat as wchat

    # 验证 format_wecom_reply_card 遇到 awaiting_confirmation / pending_actions 必须生成带签名工作台链接
    task_view = {
        "id": "a" * 32,
        "user_id": 42,
        "session_id": "b" * 32,
        "state": "awaiting_confirmation",
        "message": "已准备「登记客服工单」，请核对后在工作台确认。",
        "pending_actions": [{"id": "act_demo_001", "title": "登记客服工单", "state": "pending"}],
    }
    card = wchat.format_wecom_reply_card(task_view, "https://work.jucheng.example")
    assert card["msg_type"] == "textcard"
    assert card["requires_confirmation"] is True
    assert card["direct_write_blocked"] is True
    assert card["action_id"] == "act_demo_001"
    assert card["url"].startswith(f"https://work.jucheng.example/xiaoju/{'b' * 32}?action=act_demo_001")

    parsed = urlparse(card["url"])
    qs = parse_qs(parsed.query)
    assert wchat.verify_confirmation_sig(
        session_id="b" * 32,
        action_id=qs["action"][0],
        user_id=42,
        exp=int(qs["exp"][0]),
        sig=qs["sig"][0],
    ) is True
    # 篡改 action_id 或 user_id 后验签必须失败
    assert wchat.verify_confirmation_sig(
        session_id="b" * 32,
        action_id="act_tampered",
        user_id=42,
        exp=int(qs["exp"][0]),
        sig=qs["sig"][0],
    ) is False
    assert wchat.verify_confirmation_sig(
        session_id="b" * 32,
        action_id=qs["action"][0],
        user_id=99,
        exp=int(qs["exp"][0]),
        sig=qs["sig"][0],
    ) is False

    # 端到端模拟复杂任务返回 awaiting_confirmation，验证企微推送的是确认卡而非直接执行写库
    dispatched: list[dict] = []
    orig_dispatch = wchat.dispatch_wecom_reply

    def capture_dispatch(uid, payload):
        dispatched.append(payload)
        return orig_dispatch(uid, payload)

    monkeypatch.setattr(wchat, "dispatch_wecom_reply", capture_dispatch)
    monkeypatch.setattr(xiaoju_service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(wchat, "_ensure_wecom_session", lambda _db, _u: "c" * 32)
    monkeypatch.setattr(
        xiaoju_service,
        "create",
        lambda *_a, **_kw: {"id": "d" * 32, "session_id": "c" * 32, "state": "queued"},
    )
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "chenjing"))
    monkeypatch.setattr(
        xiaoju_service,
        "read",
        lambda _tid, _uid: {
            "id": "d" * 32,
            "user_id": user.id,
            "session_id": "c" * 32,
            "model": "deepseek-v4.1-flash-1214",
            "source_mode": "business",
            "state": "awaiting_confirmation",
            "message": "已准备「登记出纳日记账」，请到工作台核对金额并点击确认。",
            "business_actions": [{"id": "act_cash_77", "title": "登记出纳日记账", "state": "pending"}],
            "metrics": {"latency_ms": 420, "turns": 2, "input_tokens": 800, "output_tokens": 200},
        },
    )

    res = wchat.handle_wecom_agent_message(
        db,
        wecom_userid="chenjing",
        msg_type="text",
        content="帮我记一笔今天出纳日记账 500 元办公用品采购",
        msg_id="msg-async-confirm-001",
        wait_sync=True,
    )
    assert res["ok"] is True
    assert res["status"] == "completed"
    assert res["reply"]["requires_confirmation"] is True
    assert res["reply"]["direct_write_blocked"] is True
    assert f"/xiaoju/{'c' * 32}?action=act_cash_77" in res["reply"]["url"]
    assert any(p.get("requires_confirmation") for p in dispatched)


# ==============================================================================
# U20：MCP Server 扩容 7 个只读工具（总计 24 工具）与 /mcp-config/stats?days=30
# ==============================================================================
def test_mcp_24_tools_registered(client, mcp_token):
    tok = mcp_token("admin")
    tools = mcp_rpc(client, tok, "tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert len(names) == 24
    new_seven = {
        "jc_vehicle_summary",
        "jc_tender_overview",
        "jc_finance_ledger_summary",
        "jc_hikvision_patrol",
        "jc_kb_wiki_graph",
        "jc_xiaoju_brief",
        "jc_my_permissions",
    }
    assert new_seven <= names


def test_mcp_new_7_tools_permissions_and_outputs(client, db, login, mcp_token, hikvision_test_scope):
    admin_tok = mcp_token("admin")
    hr_tok = mcp_token("caofang")       # RS-01：有 hr(vehicles)，无 tender/finance_data/collections
    cp_tok = mcp_token("xiekai")        # CP-01：有 tender，无 vehicles/finance_data
    fin_tok = mcp_token("chenjing")     # CW-01：有 finance_data + collections，无 tender/vehicles
    mkt_tok = mcp_token("zhengyu")      # SC-02：无 vehicles/tender/finance_data/collections/hikvision，有 kb

    # 1. jc_vehicle_summary：先造一辆测试车与油费记录
    hr_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "caofang"))
    v = HrVehicle(plate="粤A88899", model="比亚迪汉", active=True, odometer=12000)
    db.add(v)
    db.flush()
    db.add(
        HrVehicleEvent(
            vehicle_id=v.id,
            kind="fuel",
            occurred_on=date(2026, 10, 15),
            amount=Decimal("320.50"),
            liters=Decimal("40.000"),
            created_by=hr_user.id,
        )
    )
    db.commit()

    r_veh_ok = mcp_call(client, hr_tok, "jc_vehicle_summary", start="2026-10-01", end="2026-10-31")
    assert r_veh_ok["ok"] is True
    assert r_veh_ok["data"]["vehicle_count"] >= 1
    assert float(r_veh_ok["data"]["totals"]["fuel_amount"]) >= 320.5

    r_veh_deny = mcp_call(client, mkt_tok, "jc_vehicle_summary")
    assert r_veh_deny["ok"] is False and "无权" in r_veh_deny["message"]

    # 2. jc_tender_overview
    r_tender_ok = mcp_call(client, cp_tok, "jc_tender_overview")
    assert r_tender_ok["ok"] is True
    assert "tender_docs" in r_tender_ok["data"]
    assert "招投标概况" in r_tender_ok["summary"]

    r_tender_deny = mcp_call(client, mkt_tok, "jc_tender_overview")
    assert r_tender_deny["ok"] is False and "无权" in r_tender_deny["message"]

    # 3. jc_finance_ledger_summary
    r_fin_ok = mcp_call(client, fin_tok, "jc_finance_ledger_summary", period="2026-10")
    assert r_fin_ok["ok"] is True
    assert set(r_fin_ok["data"]["authorized_sections"]) == {"finance_data", "collections"}
    assert "vouchers" in r_fin_ok["data"]["finance_data"]
    assert "collections" in r_fin_ok["data"]

    r_fin_deny = mcp_call(client, mkt_tok, "jc_finance_ledger_summary", period="2026-10")
    assert r_fin_deny["ok"] is False and "无权" in r_fin_deny["message"]

    # 4. jc_hikvision_patrol
    r_hik_ok = mcp_call(client, admin_tok, "jc_hikvision_patrol")
    assert r_hik_ok["ok"] is True
    assert "feeds" in r_hik_ok["data"] and "collector" in r_hik_ok["data"]

    r_hik_deny = mcp_call(client, mkt_tok, "jc_hikvision_patrol")
    assert r_hik_deny["ok"] is False and "无权" in r_hik_deny["message"]

    # 5. jc_kb_wiki_graph：验证双链提取与部门/私密文档严格权限隔离
    cw_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "chenjing"))
    sc_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zhengyu"))
    doc_sc_a = KbDocument(
        source="local",
        source_doc_id="wiki_test_sc_a",
        title="智慧校园交付规范",
        category="方案模板",
        tags=["智慧校园", "交付"],
        url="/kb/sc-a",
        content_text="参见 [[智慧校园验收清单]] 与内部私密 [[财务薪酬保密方案]]。",
        visibility="dept",
        visible_depts=["SC"],
        visible_roles=[],
        status="published",
        uploader_id=sc_user.id,
    )
    doc_sc_b = KbDocument(
        source="local",
        source_doc_id="wiki_test_sc_b",
        title="智慧校园验收清单",
        category="方案模板",
        tags=["智慧校园", "验收"],
        url="/kb/sc-b",
        content_text="本清单配合 [[智慧校园交付规范]] 使用。",
        visibility="dept",
        visible_depts=["SC"],
        visible_roles=[],
        status="published",
        uploader_id=sc_user.id,
    )
    doc_secret = KbDocument(
        source="local",
        source_doc_id="wiki_test_secret_cw",
        title="财务薪酬保密方案",
        category="制度",
        tags=["机密"],
        url="/kb/secret-cw",
        content_text="仅财务本人可见机密内容。",
        visibility="private",
        visible_depts=[],
        visible_roles=[],
        status="published",
        uploader_id=cw_user.id,
    )
    db.add_all([doc_sc_a, doc_sc_b, doc_secret])
    db.commit()

    r_wiki_mkt = mcp_call(client, mkt_tok, "jc_kb_wiki_graph", query="智慧校园")
    assert r_wiki_mkt["ok"] is True
    mkt_titles = {n["title"] for n in r_wiki_mkt["data"]["nodes"]}
    assert "智慧校园交付规范" in mkt_titles and "智慧校园验收清单" in mkt_titles
    # 市场专员绝不能看到财务私密文档，也不应出现指向私密文档的边
    assert "财务薪酬保密方案" not in mkt_titles
    assert any(e["type"] == "wikilink" for e in r_wiki_mkt["data"]["edges"])
    # 财务经理不可跨部门看到市场部专属文档，但可以看到自己的私密文档
    r_wiki_fin = mcp_call(client, fin_tok, "jc_kb_wiki_graph")
    assert r_wiki_fin["ok"] is True
    fin_titles = {n["title"] for n in r_wiki_fin["data"]["nodes"]}
    assert "财务薪酬保密方案" in fin_titles
    assert "智慧校园交付规范" not in fin_titles

    # 6. jc_xiaoju_brief：按账号权限动态拼接板块，绝不越权
    r_brief_admin = mcp_call(client, admin_tok, "jc_xiaoju_brief", period="2026-10")
    assert r_brief_admin["ok"] is True
    assert "board" in r_brief_admin["data"]["covered_sections"]
    assert "collections" in r_brief_admin["data"]["covered_sections"]

    r_brief_mkt = mcp_call(client, mkt_tok, "jc_xiaoju_brief", period="2026-10")
    assert r_brief_mkt["ok"] is True
    assert "board" not in r_brief_mkt["data"]["covered_sections"]
    assert "collections" not in r_brief_mkt["data"]["covered_sections"]

    # 7. jc_my_permissions
    r_perm = mcp_call(client, fin_tok, "jc_my_permissions")
    assert r_perm["ok"] is True
    assert r_perm["data"]["user"]["wecom_userid"] == "chenjing"
    assert "CW-01" in r_perm["data"]["role_codes"]
    assert "finance_data" in r_perm["data"]["menu_keys"]
    assert r_perm["data"]["callable_tools_count"] >= 10

    # 8. 验证新增工具走同一套热配置开关 + 限流治理
    client.patch("/api/v1/mcp-config/tools/jc_my_permissions", json={"enabled": False}, headers=login("admin"))
    try:
        r_off = mcp_call(client, fin_tok, "jc_my_permissions")
        assert r_off["ok"] is False and "已停用" in r_off["message"]
    finally:
        client.patch("/api/v1/mcp-config/tools/jc_my_permissions", json={"enabled": True}, headers=login("admin"))
    assert mcp_call(client, fin_tok, "jc_my_permissions")["ok"] is True

    # 确认全部越权拒绝均已进入 LogMcpAudit 审计表
    db.expire_all()
    denied_tools = set(
        db.scalars(
            select(LogMcpAudit.tool_code).where(
                LogMcpAudit.outcome == "denied",
                LogMcpAudit.tool_code.in_(
                    ["jc_vehicle_summary", "jc_tender_overview", "jc_finance_ledger_summary", "jc_hikvision_patrol"]
                ),
            )
        ).all()
    )
    assert denied_tools == {
        "jc_vehicle_summary",
        "jc_tender_overview",
        "jc_finance_ledger_summary",
        "jc_hikvision_patrol",
    }


def test_mcp_config_stats_30d(client, login):
    st_admin = data(client.get("/api/v1/mcp-config/stats?days=30", headers=login("admin")))
    assert st_admin["days"] == 30
    assert st_admin["scope"] == "all"
    assert st_admin["total"] >= 10
    assert st_admin["ok_count"] >= 5
    assert st_admin["denied_count"] >= 4
    assert 0.0 <= st_admin["success_rate"] <= 1.0
    assert isinstance(st_admin["by_tool"], list) and len(st_admin["by_tool"]) >= 5
    assert isinstance(st_admin["by_user"], list) and len(st_admin["by_user"]) >= 2
    assert len(st_admin["trend"]) == 30
    assert st_admin["tools_total"] == 24
    assert len(st_admin["tool_status"]) == 24

    # 普通员工仅查看本人维度（不泄露其他同事调用统计）
    st_self = data(client.get("/api/v1/mcp-config/stats?days=30", headers=login("zhengyu")))
    assert st_self["scope"] == "self"
    assert all(row["user"] == "郑宇" for row in st_self["by_user"])


# ==============================================================================
# U21：审计日志 SHA-256 防篡改哈希链与验真
# ==============================================================================
def test_audit_hash_chain_verify_and_tamper_detection(db):
    from app.services import audit_chain

    # 清空历史测试链以做干净验真测试
    db.execute(text("DELETE FROM audit_hash_chain"))
    db.commit()

    n1 = audit_chain.append_audit_hash(
        db,
        log_operation_id=101,
        user_id=1,
        action="contract.update",
        target_type="biz_contract",
        target_id="HT-2026-001",
        payload={"amount": 500000, "mobile": "13812345678", "api_key": "sk-secret-raw"},
    )
    n2 = audit_chain.append_audit_hash(
        db,
        log_operation_id=102,
        user_id=2,
        action="mcp.tool_update",
        target_type="mcp_tool",
        target_id="jc_vehicle_summary",
        payload={"enabled": True},
    )
    n3 = audit_chain.append_audit_hash(
        db,
        log_operation_id=103,
        user_id=1,
        action="xiaoju.confirm.accepted",
        target_type="xiaoju_task",
        target_id="task_xyz",
        payload={"result": "ok"},
    )
    db.commit()

    assert n1 is not None and n2 is not None and n3 is not None
    assert n1.seq == 1 and n1.prev_hash == audit_chain.GENESIS_HASH
    assert n2.seq == 2 and n2.prev_hash == n1.entry_hash
    assert n3.seq == 3 and n3.prev_hash == n2.entry_hash

    # 正常链验真必须 intact=True
    ok_res = audit_chain.verify_audit_chain(db)
    assert ok_res["intact"] is True
    assert ok_res["total_chained"] == 3
    assert ok_res["verified"] == 3
    assert ok_res["broken_ids"] == []
    assert ok_res["last_seq"] == 3
    assert ok_res["last_hash"] == n3.entry_hash

    # 场景 A：直接篡改第 2 行的 action 字段 → 精准检出 intact=False 与 broken_ids=[n2.id]
    db.execute(text("UPDATE audit_hash_chain SET action = 'tampered.action' WHERE id = :id"), {"id": n2.id})
    db.commit()
    db.expire_all()
    tampered_a = audit_chain.verify_audit_chain(db)
    assert tampered_a["intact"] is False
    assert n2.id in tampered_a["broken_ids"]

    # 场景 B：即使攻击者重算了第 2 行的 entry_hash，第 3 行因 prev_hash 不匹配仍会被精准检出！
    fake_hash = audit_chain.compute_entry_hash(
        seq=n2.seq,
        prev_hash=n2.prev_hash,
        action="tampered.action",
        target_type=n2.target_type,
        target_id=n2.target_id,
        payload_digest=n2.payload_digest,
        created_at=n2.created_at,
    )
    db.execute(text("UPDATE audit_hash_chain SET entry_hash = :h WHERE id = :id"), {"h": fake_hash, "id": n2.id})
    db.commit()
    db.expire_all()
    tampered_b = audit_chain.verify_audit_chain(db)
    assert tampered_b["intact"] is False
    assert n3.id in tampered_b["broken_ids"]

    # 清理篡改脏数据，恢复链干净状态供后续看板测试使用
    db.execute(text("DELETE FROM audit_hash_chain"))
    db.commit()


# ==============================================================================
# U22：小聚 AI 治理观测看板服务与路由
# ==============================================================================
def test_governance_telemetry_and_api(gov_client, db, login):
    from app.services import xiaoju_telemetry

    db.execute(text("DELETE FROM xiaoju_telemetry_events"))
    db.execute(text("DELETE FROM audit_hash_chain"))
    db.commit()

    admin_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    fin_user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "chenjing"))

    # 写入 4 条不同模型/状态的遥测记录
    e1 = xiaoju_telemetry.record_task_telemetry(
        db,
        {
            "id": "gov_task_001",
            "session_id": "sess_001",
            "model": "deepseek-v4.1-flash-1214",
            "source_mode": "business",
            "state": "succeeded",
            "metrics": {"latency_ms": 1200, "turns": 2, "input_tokens": 100000, "output_tokens": 20000},
            "business_results": [{"operation_id": "collections.collection_board"}],
        },
        user_id=fin_user.id,
        fastpath=False,
        fallback_used=False,
        persona_id="finance_analyst",
    )
    e2 = xiaoju_telemetry.record_task_telemetry(
        db,
        {
            "id": "gov_task_002",
            "session_id": "sess_002",
            "model": "fastpath/rule",
            "source_mode": "business",
            "state": "succeeded",
            "metrics": {"latency_ms": 35, "turns": 1, "input_tokens": 0, "output_tokens": 0},
            "operations": ["xiaoju.account_permissions"],
        },
        user_id=admin_user.id,
        fastpath=True,
        fallback_used=False,
    )
    e3 = xiaoju_telemetry.record_task_telemetry(
        db,
        {
            "id": "gov_task_003",
            "session_id": "sess_003",
            "model": "qwen3.8-max",
            "source_mode": "business",
            "state": "awaiting_confirmation",
            "metrics": {"latency_ms": 2600, "turns": 3, "input_tokens": 50000, "output_tokens": 10000},
            "business_actions": [{"operation_id": "operations.operation_feedback", "state": "pending"}],
        },
        user_id=fin_user.id,
        fastpath=False,
        fallback_used=True,
    )
    e4 = xiaoju_telemetry.record_task_telemetry(
        db,
        {
            "id": "gov_task_004",
            "session_id": "sess_004",
            "model": "kimi-k3.1-pro",
            "source_mode": "business",
            "state": "failed",
            "message": "调用模型网关超时 timeout",
            "metrics": {"latency_ms": 9500, "turns": 1, "input_tokens": 10000, "output_tokens": 0},
        },
        user_id=admin_user.id,
    )
    db.commit()

    assert e1.est_cost_cny > 0
    assert e2.est_cost_cny == 0.0
    assert e4.error_category == "timeout"

    # 更新确认单采纳结果
    updated = xiaoju_telemetry.record_confirm_outcome(db, "gov_task_003", "edited", user_id=fin_user.id, commit=True)
    assert updated is not None and updated.confirm_outcome == "edited"

    # 非管理员访问必须 403 拒绝
    r_deny_ov = gov_client.get("/api/v1/assistant/governance/overview?days=30", headers=login("zhengyu"))
    assert r_deny_ov.status_code == 403
    r_deny_ver = gov_client.post("/api/v1/assistant/governance/audit-verify", headers=login("zhengyu"))
    assert r_deny_ver.status_code == 403

    # 管理员访问治理观测看板
    ov = data(gov_client.get("/api/v1/assistant/governance/overview?days=30", headers=login("admin")))
    assert ov["total_tasks"] == 4
    assert ov["succeeded_tasks"] == 2
    assert ov["failed_tasks"] == 1
    assert ov["fastpath_count"] == 1 and ov["fastpath_hit_rate"] == 0.25
    assert ov["fallback_count"] == 1 and ov["fallback_rate"] == 0.25
    assert ov["p95_latency_ms"] >= ov["avg_latency_ms"] > 0
    assert ov["active_users"] == 2
    assert ov["confirm_stats"]["total"] == 1 and ov["confirm_stats"]["edited"] == 1
    assert ov["token_usage"]["total_tokens"] == 190000
    assert ov["token_usage"]["est_cost_cny"] > 0
    assert len(ov["by_model"]) == 4
    assert len(ov["daily_trend"]) == 30
    assert any(item["category"] == "timeout" for item in ov["error_breakdown"])
    assert any(item["operation"] == "collections.collection_board" for item in ov["top_operations"])
    assert ov["audit_chain"]["intact"] is True
    assert ov["audit_chain"]["total_chained"] >= 5

    # 管理员执行哈希链验真端点并验证审计留痕
    ver = data(gov_client.post("/api/v1/assistant/governance/audit-verify", headers=login("admin")))
    assert ver["intact"] is True and ver["broken_ids"] == []
    db.expire_all()
    op = db.scalar(select(LogOperation).where(LogOperation.action == "governance.audit_verify").order_by(LogOperation.id.desc()))
    assert op is not None


# ==============================================================================
# U24：运维备份与历史 Docker 镜像清理脚本检查
# ==============================================================================
def test_deploy_scripts_syntax_and_safety(tmp_path):
    backup_script = REPO_ROOT / "deploy" / "backup-full.sh"
    prune_script = REPO_ROOT / "deploy" / "prune-images.sh"
    assert backup_script.is_file() and prune_script.is_file()

    # 1. bash -n 语法检查
    chk = subprocess.run(["bash", "-n", str(backup_script), str(prune_script)], capture_output=True, text=True)
    assert chk.returncode == 0, chk.stderr

    # 2. 验证 backup-full.sh --verify 正常通过 + 篡改检测 + 明文密钥拦截
    bdir = tmp_path / "full-20261225-023000"
    bdir.mkdir()
    (bdir / "database.dump").write_bytes(b"PGDMP\x01\x0e\x00dummy-pg-custom-header")

    def make_tar(name: str, files: dict[str, bytes]) -> None:
        with tarfile.open(bdir / name, "w:gz") as tf:
            for fname, content in files.items():
                p = tmp_path / f"_tmp_{fname}"
                p.write_bytes(content)
                tf.add(p, arcname=fname)

    make_tar("files.tar.gz", {"sample.txt": b"hello"})
    make_tar("xiaoju-workspaces.tar.gz", {"ws.txt": b"workspace"})
    make_tar("xiaoju-state.tar.gz", {"session.json": b"{}"})
    make_tar(
        "config-metadata-redacted.tar.gz",
        {"deploy.env.redacted": b"DB_PASSWORD=***REDACTED***\nPUBLIC_BASE_URL=https://work.example\n"},
    )

    # 构造 SHA256SUMS（无 pg_restore 在 PATH 时走 PGDMP 魔数校验分支）
    lines = []
    for fname in (
        "database.dump",
        "files.tar.gz",
        "xiaoju-workspaces.tar.gz",
        "xiaoju-state.tar.gz",
        "config-metadata-redacted.tar.gz",
    ):
        digest = hashlib.sha256((bdir / fname).read_bytes()).hexdigest()
        lines.append(f"{digest}  {fname}")
    (bdir / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    # 屏蔽本机 pg_restore 以免把伪造 dump 交给真实 pg_restore，从而纯测试魔数 + SHA256 + 脱敏扫描闭环
    fake_bin = tmp_path / "bin_verify"
    fake_bin.mkdir()
    # 用安全最小 env 仅提供标准工具（不带 pg_restore / docker）
    clean_env = {"PATH": "/usr/bin:/bin", "DEPLOY_DIR": str(tmp_path / "no_deploy")}
    v_ok = subprocess.run([str(backup_script), "--verify", str(bdir)], capture_output=True, text=True, env=clean_env)
    assert v_ok.returncode == 0, v_ok.stdout + v_ok.stderr

    # 篡改文件后 --verify 必须失败
    (bdir / "files.tar.gz").write_bytes((bdir / "files.tar.gz").read_bytes() + b"x")
    v_tamper = subprocess.run([str(backup_script), "--verify", str(bdir)], capture_output=True, text=True, env=clean_env)
    assert v_tamper.returncode != 0

    # 配置包混入未脱敏明文密钥即使 SHA256 匹配也必须被 --verify 拦截
    bdir_leak = tmp_path / "full-20261225-leak"
    bdir_leak.mkdir()
    (bdir_leak / "database.dump").write_bytes(b"PGDMP\x01\x0e\x00dummy-pg-custom-header")
    for name, files in (
        ("files.tar.gz", {"a.txt": b"1"}),
        ("xiaoju-workspaces.tar.gz", {"w.txt": b"2"}),
        ("xiaoju-state.tar.gz", {"s.json": b"{}"}),
        ("config-metadata-redacted.tar.gz", {"deploy.env.redacted": b"DB_PASSWORD=PlainLeakedPass999\n"}),
    ):
        with tarfile.open(bdir_leak / name, "w:gz") as tf:
            for fname, content in files.items():
                p = tmp_path / f"_leak_{name}_{fname}"
                p.write_bytes(content)
                tf.add(p, arcname=fname)
    leak_sums = [
        f"{hashlib.sha256((bdir_leak / f).read_bytes()).hexdigest()}  {f}"
        for f in ("database.dump", "files.tar.gz", "xiaoju-workspaces.tar.gz", "xiaoju-state.tar.gz", "config-metadata-redacted.tar.gz")
    ]
    (bdir_leak / "SHA256SUMS").write_text("\n".join(leak_sums) + "\n")
    v_leak = subprocess.run([str(backup_script), "--verify", str(bdir_leak)], capture_output=True, text=True, env=clean_env)
    assert v_leak.returncode != 0 and "密钥明文" in (v_leak.stdout + v_leak.stderr)

    # 3. 使用 mock docker 验证 prune-images.sh --dry-run 安全保护铁律与空间估算
    mock_bin = tmp_path / "mock_docker_bin"
    mock_bin.mkdir()
    mock_docker = mock_bin / "docker"
    mock_docker.write_text(
        """#!/usr/bin/env bash
case "$1" in
  ps)
    echo "cid_api"
    echo "cid_db"
    ;;
  inspect)
    if [[ "$*" == *"cid_api"* ]]; then
      [[ "$*" == *"Config.Image"* ]] && echo "deploy-api:current" || echo "sha256:api_running_id"
    elif [[ "$*" == *"cid_db"* ]]; then
      [[ "$*" == *"Config.Image"* ]] && echo "postgres:17" || echo "sha256:pg17_id"
    fi
    ;;
  image)
    shift
    # inspect --format ... <ref>
    target="${!#}"
    if [[ "$*" == *"{{.Size}}"* ]]; then
      case "$target" in
        sha256:review_id) echo "104857600" ;;   # 100 MB
        sha256:studio_id) echo "209715200" ;;   # 200 MB
        sha256:rb_old_id) echo "52428800" ;;    # 50 MB
        *) echo "10485760" ;;
      esac
    elif [[ "$*" == *"{{.Created}}"* ]]; then
      case "$target" in
        sha256:rb_1_id) echo "2026-12-25T05:00:00Z" ;;
        sha256:rb_2_id) echo "2026-12-24T05:00:00Z" ;;
        sha256:rb_3_id) echo "2026-12-23T05:00:00Z" ;;
        sha256:rb_old_id) echo "2026-12-20T05:00:00Z" ;;
        *) echo "2026-12-01T00:00:00Z" ;;
      esac
    else
      case "$target" in
        postgres:17) echo "sha256:pg17_id" ;;
        nginx:1.27) echo "sha256:nginx_id" ;;
        jucheng-office-preview:1.0.0) echo "sha256:office_id" ;;
        jucheng-xiaoju-workspace:1.3.0) echo "sha256:ws_id" ;;
        deploy-api:current) echo "sha256:api_running_id" ;;
        *) echo "" ;;
      esac
    fi
    ;;
  images)
    if [[ "$*" == *"dangling=true"* ]]; then
      exit 0
    fi
    printf 'sha256:pg17_id\tpostgres\t17\t2026-10-01\n'
    printf 'sha256:nginx_id\tnginx\t1.27\t2026-10-01\n'
    printf 'sha256:picker_id\tjucheng-wecom-picker\tlatest\t2026-10-01\n'
    printf 'sha256:office_id\tjucheng-office-preview\t1.0.0\t2026-10-01\n'
    printf 'sha256:ws_id\tjucheng-xiaoju-workspace\t1.3.0\t2026-10-01\n'
    printf 'sha256:api_running_id\tdeploy-api\tcurrent\t2026-12-25\n'
    printf 'sha256:review_id\tjucheng-xiaoju-review\told\t2026-11-01\n'
    printf 'sha256:studio_id\tjucheng-xiaoju-studio\told\t2026-11-02\n'
    printf 'sha256:rb_1_id\tjucheng-api-rollback\t20261225\t2026-12-25\n'
    printf 'sha256:rb_2_id\tjucheng-api-rollback\t20261224\t2026-12-24\n'
    printf 'sha256:rb_3_id\tjucheng-api-rollback\t20261223\t2026-12-23\n'
    printf 'sha256:rb_old_id\tjucheng-api-rollback\t20261220\t2026-12-20\n'
    ;;
  system)
    printf 'Build Cache\t128MB (100%%)\n'
    ;;
esac
"""
    )
    mock_docker.chmod(mock_docker.stat().st_mode | stat.S_IEXEC)

    prune_env = {**os.environ, "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}"}
    p_res = subprocess.run(
        [
            str(prune_script),
            "--dry-run",
            "--keep-rollbacks",
            "3",
            "--compose-file",
            str(REPO_ROOT / "deploy" / "docker-compose.yml"),
        ],
        capture_output=True,
        text=True,
        env=prune_env,
    )
    assert p_res.returncode == 0, p_res.stdout + p_res.stderr
    out = p_res.stdout
    # 截取待删镜像清单表格段（位于分隔线之下，汇总日志之上）
    assert "----------------------------------------------------------------------------------------------------" in out
    table_part = out.split("----------------------------------------------------------------------------------------------------", 1)[1]
    table_part = table_part.split("\n\n", 1)[0]
    # 废弃镜像和第 4 个回滚镜像在清理名单内
    assert "jucheng-xiaoju-review:old" in table_part
    assert "jucheng-xiaoju-studio:old" in table_part
    assert "jucheng-api-rollback:20261220" in table_part
    # 受保护镜像与最新保留镜像绝不能出现在待删除清单中（350 MB = 100+200+50）
    assert "350.00 MB" in out
    assert "DRY-RUN" in out
    assert "postgres:17" not in table_part
    assert "nginx:1.27" not in table_part
    assert "wecom-picker" not in table_part
    assert "jucheng-office-preview:1.0.0" not in table_part
    assert "jucheng-xiaoju-workspace:1.3.0" not in table_part
    assert "deploy-api:current" not in table_part
    assert "jucheng-api-rollback:20261225" not in table_part
    assert "jucheng-api-rollback:20261224" not in table_part
    assert "jucheng-api-rollback:20261223" not in table_part
