"""小聚全方位升级（U1–U24）总集成分支端到端联调验收测试。"""
from app.core.config import settings
from app.jobs import load_all, registry
from app.main import app
from app.services import (
    xiaoju_business_catalog as catalog,
    xiaoju_plan,
    xiaoju_service,
    xiaoju_tools,
    xiaoju_vision,
    xiaoju_voice,
)


def _ok(resp):
    assert resp.status_code == 200, f"HTTP {resp.status_code}: {resp.text[:300]}"
    body = resp.json()
    assert body["code"] == 0, body
    return body["data"]


def test_full_upgrade_routes_tools_jobs_and_runtime_mounted(db, client, login):
    # 1. 运行时特性与状态齐全
    info = xiaoju_service.runtime_info()
    expected_features = {
        "read_parallel_write_serial",
        "priority_queue",
        "model_fallback",
        "fastpaths_v2",
        "catalog_cache",
        "sandbox_v2",
        "html_artifact",
        "vision_chat",
        "llm_wiki",
        "user_memory",
        "personas",
        "proactive_brief",
        "plan_checklist",
        "audit_hash_chain",
        "governance_dashboard",
    }
    assert expected_features.issubset(set(info["features"]))
    assert "vision" in info and "voice" in info
    assert info["max_workers"] >= 6

    # 2. 新注册的一级小聚工具全部在 TOOL_SPECS 中
    tool_names = {t["name"] for t in xiaoju_tools.TOOL_SPECS}
    for name in (
        "render_html_artifact",
        "inspect_uploaded_images",
        "kb_wiki_graph",
        "kb_wiki_lint",
        "kb_wiki_compile_draft",
        "read_my_memory",
        "save_my_memory",
        "update_task_plan",
    ):
        assert name in tool_names

    # 3. 主动定时任务已注册进 registry.JOBS
    load_all()
    assert "xiaoju_daily_brief" in registry.JOBS
    assert "xiaoju_weekly_risk" in registry.JOBS

    # 4. 全部新增 HTTP 端点通过主 app（/api/v1）真实可达且受权限保护
    admin_hdr = login("admin")
    emp_hdr = login("zengli")

    # 语音 & 视觉状态
    v_status = _ok(client.get("/api/v1/assistant/voice/status", headers=admin_hdr))
    assert "hotword_count" in v_status and v_status["hotword_count"] >= 20
    vis_status = _ok(client.get("/api/v1/assistant/vision/status", headers=admin_hdr))
    assert vis_status["mode"] in {"dedicated", "shared", "unconfigured"}

    # 岗位角色与 `/` 模板
    personas_data = _ok(client.get("/api/v1/assistant/personas", headers=emp_hdr))
    assert len(personas_data["personas"]) == 10
    assert len(personas_data["slash_templates"]) >= 12

    # 个人长期记忆全生命周期（含新增 PATCH）
    created_mem = _ok(
        client.post(
            "/api/v1/assistant/memory",
            json={"key": "汇报风格", "content": "优先列金额与同比，结论放在最前面", "category": "report_style"},
            headers=emp_hdr,
        )
    )
    mem_id = created_mem["id"]
    patched = _ok(
        client.patch(
            f"/api/v1/assistant/memory/{mem_id}",
            json={"pinned": True, "content": "优先列金额与同比，附风险清单"},
            headers=emp_hdr,
        )
    )
    assert patched["pinned"] is True
    mem_list = _ok(client.get("/api/v1/assistant/memory", headers=emp_hdr))
    assert any(item["id"] == mem_id for item in mem_list["items"])
    # 跨用户隔离：管理员删普通员工记忆必须 404
    cross_del = client.delete(f"/api/v1/assistant/memory/{mem_id}", headers=admin_hdr)
    assert cross_del.status_code == 404
    _ok(client.delete(f"/api/v1/assistant/memory/{mem_id}", headers=emp_hdr))

    # 权限感知 LLM Wiki 图谱 / 体检 / 编译草稿
    graph = _ok(client.get("/api/v1/kb-wiki/graph", headers=admin_hdr))
    assert "nodes" in graph and "edges" in graph and "stats" in graph
    lint = _ok(client.post("/api/v1/kb-wiki/lint", json={"stale_days": 180}, headers=admin_hdr))
    assert 0 <= lint["health_score"] <= 100
    draft = _ok(
        client.post(
            "/api/v1/kb-wiki/compile",
            json={"title": "智慧校园回款复盘要点", "raw_text": "本月智慧校园项目回款推进顺利，需持续跟进验收单据。"},
            headers=admin_hdr,
        )
    )
    assert draft["requires_confirmation"] is True

    # 主动数字员工订阅与纯只读试跑
    sub = _ok(client.get("/api/v1/assistant/proactive/subscriptions", headers=emp_hdr))
    assert "daily_brief_enabled" in sub
    _ok(
        client.put(
            "/api/v1/assistant/proactive/subscriptions",
            json={"daily_brief_enabled": True, "daily_brief_hour": 8, "channel_workbench": True},
            headers=emp_hdr,
        )
    )
    trig = _ok(
        client.post(
            "/api/v1/assistant/proactive/trigger",
            json={"kind": "daily", "deliver": False},
            headers=emp_hdr,
        )
    )
    assert "report" in trig and trig["delivered"] is False

    # AI 治理观测台 & SHA-256 审计哈希链验真（普通员工被拒，管理员放行）
    assert client.get("/api/v1/assistant/governance/overview", headers=emp_hdr).status_code == 403
    gov = _ok(client.get("/api/v1/assistant/governance/overview", params={"days": 30}, headers=admin_hdr))
    assert "summary" in gov and "audit_chain" in gov
    verify = _ok(client.post("/api/v1/assistant/governance/audit-verify", headers=admin_hdr))
    assert verify["intact"] is True

    # MCP 统计监控
    mcp_stats = _ok(client.get("/api/v1/mcp-config/stats", params={"days": 30}, headers=admin_hdr))
    assert "total" in mcp_stats and "tool_status" in mcp_stats


def test_xiaoju_tools_end_to_end_html_and_plan_execution(db):
    from sqlalchemy import select
    from app.models import SysUser

    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    tools = xiaoju_tools.XiaoJuTools(admin.id, task_id="t_int_001", session_id="s_int_001")

    # 1. HTML 交互简报工具实际调用 + 安全清洗
    html_res = tools.execute(
        "render_html_artifact",
        {
            "title": "Q4 经营态势简报",
            "subtitle": "合成集成验收",
            "html": "<h1>经营总览</h1><script src='https://evil.example/a.js'></script><p>一切正常</p>",
        },
    )
    assert html_res["ok"] is True
    assert len(tools.artifacts) == 1
    assert tools.artifacts[0]["type"] == "html"
    assert "evil.example" not in tools.artifacts[0]["html"]

    # 2. 显式任务计划工具调用 + build_task_plan 融合
    plan_res = tools.execute(
        "update_task_plan",
        {
            "steps": [
                {"id": "s1", "title": "核查回款台账", "status": "done"},
                {"id": "s2", "title": "准备确认卡", "status": "awaiting_confirmation"},
            ]
        },
    )
    assert plan_res["ok"] is True
    plan = xiaoju_plan.build_task_plan({"explicit_plan": tools.explicit_plan, "steps": [], "state": "awaiting_confirmation"})
    assert len(plan["steps"]) == 2
    assert plan["progress"]["awaiting_confirmation"] == 1

    # 3. 个人记忆工具直接读写
    save_res = tools.execute("save_my_memory", {"key": "常用口径", "content": "默认按自然月汇总"})
    assert save_res["ok"] is True
    read_res = tools.execute("read_my_memory", {})
    assert read_res["ok"] is True
    assert any(it["mem_key"] == "常用口径" for it in read_res["items"])
