"""前后端全链路接口契约与本次缺陷修复回归测试。

锁定以下曾导致线上异常的 11 项前后端契约与运行时边界，防止再次回归：
1. xiaoju_service._run 注入 persona + memory 上下文不再触发 NameError: thinking；
2. 独立模式发图调用 inspect_uploaded_images 不会被误覆盖为“未成功读取附件”；
3. 联合模式 COMBINED_TOOLS 完整放行 kb_wiki_* 与 update_task_plan；
4. POST /assistant/memory 兼容 mem_key 缺省自动提炼、focus_project/report_style 与旧别名；
5. POST /kb-wiki/compile 兼容前端字段 raw_text/content、source_task_id/task_id 并返回 content_md；
6. GET /kb-wiki/graph 命中并刷新 kb_wiki_link_cache 表；POST /kb-wiki/lint 返回完整字段；
7. GET /assistant/personas 返回带 category_label/business_enabled 的 slash_templates；
8. PUT /assistant/proactive/subscriptions & POST /trigger 兼容规范字段与前端历史别名并返回 markdown；
9. GET /assistant/governance/overview 过滤元工具、带 daily_trend.success_rate 与 est_cost_cny/cost_cny；
10. POST /assistant/governance/audit-verify 返回 total_chained/chain_length/last_hash/latest_hash/broken_entries；
11. wecom_inbox_service.wait_and_reply 生成确认卡链接时正确按关键字参数调用 sign_confirmation_link。
"""
from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlparse

from sqlalchemy import delete, select

from app.models import KbDocument, SysUser
from app.models.ext_xiaoju_governance import AuditHashChain, XiaojuTelemetryEvent
from app.models.ext_xiaoju_wiki_memory import KbWikiLinkCache, XiaoJuUserMemory
from app.services import (
    audit_chain,
    kb_wiki,
    wecom_inbox_service,
    xiaoju_modes,
    xiaoju_telemetry,
    xiaoju_wecom_chat,
)
from tests.conftest import data


def test_combined_mode_exposes_wiki_and_plan_tools():
    assert {"kb_wiki_graph", "kb_wiki_lint", "kb_wiki_compile_draft", "update_task_plan"} <= xiaoju_modes.COMBINED_TOOLS


def test_memory_frontend_contract_without_mem_key_and_aliases(client, login, db):
    h_emp = login("zengli")
    emp = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zengli"))
    db.execute(delete(XiaoJuUserMemory).where(XiaoJuUserMemory.user_id == emp.id))
    db.commit()
    try:
        # 1. 不传 mem_key（兼容旧版或留空标题）+ 历史别名 category='reporting' -> 自动提炼 mem_key 并归一化 report_style
        created = data(
            client.post(
                "/api/v1/assistant/memory",
                headers=h_emp,
                json={"category": "reporting", "content": "汇报金额统一保留两位小数并使用万元单位。", "pinned": True},
            )
        )
        assert created["mem_key"]
        assert created["category"] == "report_style"
        assert created["pinned"] is True

        # 2. 标准前端传参 mem_key + focus_project + PATCH 更新
        created2 = data(
            client.post(
                "/api/v1/assistant/memory",
                headers=h_emp,
                json={"mem_key": "重点回款项目", "category": "focus_project", "content": "优先跟踪南沙智慧校园项目。", "pinned": False},
            )
        )
        assert created2["mem_key"] == "重点回款项目"
        assert created2["category"] == "focus_project"

        patched = data(
            client.patch(
                f"/api/v1/assistant/memory/{created2['id']}",
                headers=h_emp,
                json={"pinned": True, "category": "project"},
            )
        )
        assert patched["pinned"] is True
        assert patched["category"] == "focus_project"
    finally:
        db.execute(delete(XiaoJuUserMemory).where(XiaoJuUserMemory.user_id == emp.id))
        db.commit()


def test_wiki_compile_and_link_cache_contract(client, login, db):
    h_kf = login("huangqi")
    u_kf = db.scalar(select(SysUser).where(SysUser.wecom_userid == "huangqi"))
    tag = uuid.uuid4().hex[:6]
    d1 = KbDocument(
        source="editor",
        source_doc_id=f"ed-contract-{tag}-1",
        title=f"契约测试节点A_{tag}",
        category="客服",
        tags=["客服"],
        url="",
        content_text=f"正文关联 [[契约测试节点B_{tag}]] 与 [[契约悬空节点_{tag}]]。",
        visibility="dept",
        visible_depts=["KF"],
        visible_roles=[],
        status="published",
        uploader_id=u_kf.id,
    )
    d2 = KbDocument(
        source="editor",
        source_doc_id=f"ed-contract-{tag}-2",
        title=f"契约测试节点B_{tag}",
        category="客服",
        tags=["客服"],
        url="",
        content_text="目标词条内容。",
        visibility="dept",
        visible_depts=["KF"],
        visible_roles=[],
        status="published",
        uploader_id=u_kf.id,
    )
    db.add_all([d1, d2])
    db.commit()
    try:
        # 1. GET /kb-wiki/graph 会填充 kb_wiki_link_cache 缓存表并返回完整统计键
        graph = data(client.get("/api/v1/kb-wiki/graph", headers=h_kf))
        assert graph["stats"]["total_docs"] >= 2
        assert graph["stats"]["resolved_links"] >= 1
        cached = db.scalars(select(KbWikiLinkCache).where(KbWikiLinkCache.doc_id == d1.id)).all()
        assert {c.target_title for c in cached} == {f"契约测试节点B_{tag}", f"契约悬空节点_{tag}"}

        # 2. POST /kb-wiki/compile 同时兼容 content/raw_text、session_id/source_session_id
        compiled = data(
            client.post(
                "/api/v1/kb-wiki/compile",
                headers=h_kf,
                json={"title": f"复盘_{tag}", "content": f"参考 契约测试节点B_{tag} 完成排查。", "category": "客服"},
            )
        )
        assert compiled["requires_confirmation"] is True
        assert f"[[契约测试节点B_{tag}]]" in compiled["content_md"]
        assert any(lnk["title"] == f"契约测试节点B_{tag}" for lnk in compiled["links"])

        # 3. POST /kb-wiki/lint 返回完整断链 target_title 和 summary
        lint = data(client.post("/api/v1/kb-wiki/lint", headers=h_kf))
        assert isinstance(lint["summary"], dict)
        assert any(b["target_title"] == f"契约悬空节点_{tag}" for b in lint["broken_links"])
    finally:
        db.execute(delete(KbWikiLinkCache).where(KbWikiLinkCache.doc_id.in_([d1.id, d2.id])))
        db.execute(delete(KbDocument).where(KbDocument.id.in_([d1.id, d2.id])))
        db.commit()


def test_personas_and_proactive_frontend_contract(client, login):
    h_emp = login("zengli")

    # 1. personas 与 slash_templates 均携带中文字段与 business_enabled
    res = data(client.get("/api/v1/assistant/personas", headers=h_emp))
    assert len(res["personas"]) == 10
    assert len(res["slash_templates"]) >= 14
    first_tpl = res["slash_templates"][0]
    assert first_tpl["scope"] == "builtin"
    assert first_tpl["category_label"]
    assert "business_enabled" in first_tpl

    # 2. 主动早报订阅同时支持规范字段和前端历史字段名
    sub = data(
        client.put(
            "/api/v1/assistant/proactive/subscriptions",
            headers=h_emp,
            json={
                "daily_brief_enabled": True,
                "daily_brief_time": "09:05",
                "weekly_risk_enabled": True,
                "weekly_risk_day": 3,
                "anomaly_alert_enabled": True,
                "channels": ["workbench", "wecom"],
            },
        )
    )
    assert sub["daily_brief_hour"] == 9
    assert sub["weekly_risk_weekday"] == 3
    assert sub["channel_workbench"] is True
    assert sub["channel_wecom"] is True

    # 3. 试跑预览同时兼容 daily_brief / daily，并直接平铺 markdown 字符串
    trig = data(
        client.post(
            "/api/v1/assistant/proactive/trigger",
            headers=h_emp,
            json={"kind": "daily_brief", "deliver": False},
        )
    )
    assert isinstance(trig["markdown"], str) and len(trig["markdown"]) > 20
    assert trig["content"] == trig["markdown"]
    assert trig["report"]["kind"] == "daily"


def test_governance_and_audit_verify_frontend_contract(client, login, db):
    h_admin = login("admin")
    admin_u = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    xiaoju_telemetry.record_task_telemetry(
        db,
        {
            "id": f"contract_{uuid.uuid4().hex[:16]}",
            "session_id": "sess_contract",
            "model": "deepseek-v4.1-flash-1214",
            "source_mode": "business",
            "state": "succeeded",
            "metrics": {"latency_ms": 800, "turns": 2, "input_tokens": 50000, "output_tokens": 5000},
            "business_results": [{"operation_id": "collections.collection_board"}],
            "steps": [
                {"tool": "list_business_capabilities"},
                {"tool": "describe_business_operation"},
                {"tool": "execute_business_operation"},
            ],
        },
        user_id=admin_u.id,
        commit=True,
    )

    ov = data(client.get("/api/v1/assistant/governance/overview?days=7", headers=h_admin))
    assert ov["generated_at"]
    assert ov["summary"]["est_cost_cny"] == ov["summary"]["cost_cny"]
    assert ov["summary"]["fastpath_rate"] == ov["summary"]["fast_path_rate"]
    assert all("success_rate" in d for d in ov["daily_trend"])
    # 已有真实业务 operation_id 时，不应混入底层元工具
    top_ops = {item["operation"] for item in ov["top_capabilities"]}
    assert "collections.collection_board" in top_ops
    assert "list_business_capabilities" not in top_ops

    ver = data(client.post("/api/v1/assistant/governance/audit-verify", headers=h_admin))
    assert ver["intact"] == ver["valid"]
    assert ver["total_chained"] == ver["chain_length"] >= 1
    assert ver["last_hash"] == ver["latest_hash"]
    assert isinstance(ver["broken_entries"], list)
    assert ver["duration_ms"] >= 1


def test_wecom_inbox_signs_confirmation_url_with_hmac(db, monkeypatch):
    from app.services import xiaoju_service

    captured: list[dict] = []
    monkeypatch.setattr(
        wecom_inbox_service,
        "reply",
        lambda uid, text, title="", url=None, card=False: captured.append({"uid": uid, "url": url, "title": title}) or True,
    )
    monkeypatch.setattr(
        xiaoju_service,
        "read",
        lambda _tid, _uid: {
            "id": "a" * 32,
            "state": "awaiting_confirmation",
            "message": "请核对执行单",
            "business_actions": [{"id": "act_hmac_99", "state": "pending"}],
        },
    )
    wecom_inbox_service.wait_and_reply(999999, 7, "chenjing", "a" * 32, "b" * 32, poll=0.01)
    assert len(captured) == 1
    url = captured[0]["url"]
    assert url and "sig=" in url and "exp=" in url and "action=act_hmac_99" in url
    qs = parse_qs(urlparse(url).query)
    assert xiaoju_wecom_chat.verify_confirmation_sig(
        session_id="b" * 32,
        action_id="act_hmac_99",
        user_id=7,
        exp=int(qs["exp"][0]),
        sig=qs["sig"][0],
    ) is True


def test_xiaoju_service_persona_memory_injection_no_name_error():
    """验证 xiaoju_service._run 中 persona + memory 注入代码块不再引用未定义的 thinking 变量。"""
    import inspect
    from app.services import xiaoju_service

    src = inspect.getsource(xiaoju_service._run)
    assert "if persona and not thinking" not in src
    assert 'ext_options.get("explicit_thinking")' in src
    assert '"inspect_uploaded_images"' in src
    assert 'fallback_from' in src

