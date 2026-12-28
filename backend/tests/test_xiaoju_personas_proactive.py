"""小聚 U15（岗位角色与 `/` 模板）、U16（6 业务 Skills）、U17（主动数字员工）、U18（Plan Checklist）全量测试。"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.api.xiaoju_personas import personas_router, proactive_router
from app.core.config import BASE_DIR, settings
from app.core.db import Base, engine
from app.core.deps import build_principal
from app.core.response import BizError
from app.core.timeutil import TZ
from app.main import biz_error, validation_error
from app.models import SysNotify, SysUser
from app.models.ext_xiaoju_personas_proactive import XiaojuProactiveSubscription, XiaojuPromptTemplate
from app.services import xiaoju_personas, xiaoju_plan, xiaoju_proactive
from tests.conftest import data

SKILLS_ROOT = BASE_DIR / "agent_runtime" / "resources" / "skills"
EXPECTED_SKILLS = {
    "finance-receivables": ("collections.collection_board", "receivables", "待核实", "预估回款"),
    "tender-bid-review": ("tender", "read_document_text", "废标", "read_web_source"),
    "operations-monthly": ("operations.monthly_plan", "project_plan", "revision", "daily_receipts"),
    "wecom-collaboration": ("wecom_approval.template", "wecom_external", "wecom_cli", "确认单"),
    "data-analysis-sandbox": ("analyze_spreadsheets", "/workspace", "matplotlib", "行号"),
    "executive-briefing": ("render_chart_artifact", "render_table_artifact", "create_proposal", "create_office_document"),
}


@pytest.fixture(scope="module", autouse=True)
def ensure_tables(seeded):
    """确保本分支新增的两张扩展表在测试库中已建立。"""
    Base.metadata.create_all(
        engine,
        tables=[XiaojuPromptTemplate.__table__, XiaojuProactiveSubscription.__table__],
    )
    yield


@pytest.fixture(scope="module")
def personas_client(ensure_tables):
    """独立挂载 U15/U17 路由的 TestClient（不改动 app/main.py）。"""
    test_app = FastAPI()
    test_app.add_exception_handler(BizError, biz_error)
    test_app.add_exception_handler(RequestValidationError, validation_error)
    test_app.include_router(personas_router, prefix="/api/v1")
    test_app.include_router(proactive_router, prefix="/api/v1")
    with TestClient(test_app) as c:
        yield c


@pytest.fixture
def clean_ext_tables(db):
    """每用例隔离清理模板与订阅测试数据，避免用例间污染。"""
    db.execute(delete(XiaojuPromptTemplate))
    db.execute(delete(XiaojuProactiveSubscription))
    db.execute(delete(SysNotify).where(SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE))
    db.commit()
    yield
    db.rollback()
    db.execute(delete(XiaojuPromptTemplate))
    db.execute(delete(XiaojuProactiveSubscription))
    db.execute(delete(SysNotify).where(SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE))
    db.commit()


def _user(db, wecom_userid: str) -> SysUser:
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == wecom_userid))
    assert user is not None, f"missing seeded user: {wecom_userid}"
    return user


# =====================================================================
# U16 · 6 个模块化 Skills 文件与 Frontmatter 解析校验
# =====================================================================
def _parse_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    raw = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, flags=re.S)
    assert match, f"{path} 缺少合法 YAML Frontmatter"
    fm: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip():
            continue
        assert ":" in line, f"{path} Frontmatter 行格式错误: {line}"
        k, v = line.split(":", 1)
        fm[k.strip()] = v.strip().strip('"').strip("'")
    return fm, match.group(2).strip()


def test_u16_six_skills_frontmatter_and_content():
    for skill_name, keywords in EXPECTED_SKILLS.items():
        skill_file = SKILLS_ROOT / skill_name / "SKILL.md"
        assert skill_file.is_file(), f"缺少 Skill 文件：{skill_file}"
        fm, body = _parse_frontmatter(skill_file)
        assert fm.get("name") == skill_name, f"Frontmatter name 与目录不一致：{fm}"
        assert fm.get("description") and len(fm["description"]) >= 12
        assert len(body) >= 200, f"{skill_name} 正文内容过短"
        for kw in keywords:
            assert kw in body, f"{skill_name} 缺少关键实战约束：{kw}"


def test_u16_pi_runtime_loads_all_skills():
    """直接用 pi-coding-agent DefaultResourceLoader 验证全部 Skill 可被 Node 运行时零错误加载。"""
    node_script = (
        "import { join } from 'node:path';"
        "import { DefaultResourceLoader, SettingsManager } from '@earendil-works/pi-coding-agent';"
        "const sm = SettingsManager.inMemory({});"
        f"const loader = new DefaultResourceLoader({{cwd:'/tmp',agentDir:'/tmp',settingsManager:sm,"
        "noContextFiles:true,noSkills:true,noPromptTemplates:true,noThemes:true,noExtensions:true,"
        f"additionalSkillPaths:[{json.dumps(str(SKILLS_ROOT))}]}});"
        "await loader.reload();"
        "const loaded = loader.getSkills();"
        "console.log(JSON.stringify({names: loaded.skills.map(s=>s.name), diagnostics: loaded.diagnostics || []}));"
    )
    proc = subprocess.run(
        [settings.assistant_node_bin, "--input-type=module", "-e", node_script],
        cwd=BASE_DIR / "agent_runtime",
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    names = set(payload["names"])
    assert {"company-business", "work-files", *EXPECTED_SKILLS.keys()}.issubset(names), payload


# =====================================================================
# U15 · 10 岗位专家角色预设 & `/` 斜杠模板 CRUD & 权限校验
# =====================================================================
def test_u15_builtin_personas_structure_and_prompt_resolution(db):
    assert len(xiaoju_personas.BUILTIN_PERSONAS) == 10
    expected_ids = [
        "omni", "finance_reconcile", "operations_director", "tender_reviewer", "contract_legal",
        "exec_briefing", "fleet_admin", "hr_attendance", "cs_ticket", "wiki_curator",
    ]
    assert [p["id"] for p in xiaoju_personas.BUILTIN_PERSONAS] == expected_ids

    existing_skill_dirs = {p.name for p in SKILLS_ROOT.iterdir() if p.is_dir()}
    for persona in xiaoju_personas.BUILTIN_PERSONAS:
        for field in (
            "id", "name", "badge", "icon", "description", "role_hint",
            "thinking", "default_business", "default_web", "skills",
            "system_addon", "sample_prompts", "required_menus",
        ):
            assert field in persona, f"{persona['id']} 缺少字段 {field}"
        assert persona["thinking"] in {"low", "medium", "high"}
        assert 2 <= len(persona["sample_prompts"]) <= 3
        assert set(persona["skills"]).issubset(existing_skill_dirs), f"{persona['id']} 引用了不存在的 skill"

    # 验证 12+ 内置斜杠指令全覆盖
    builtin_cmds = {item["command"] for item in xiaoju_personas.BUILTIN_SLASH_TEMPLATES}
    assert len(builtin_cmds) >= 12
    for must_have in (
        "/早报", "/回款", "/周报", "/逾期", "/标书审查", "/车管月报",
        "/表格清洗", "/PPT汇报", "/Wiki体检", "/合同风险", "/海康巡检", "/待办汇总",
    ):
        assert must_have in builtin_cmds

    # resolve_persona_prompt：未知 ID 返回 (None, "")；合法角色注入安全边界且检测缺权菜单
    assert xiaoju_personas.resolve_persona_prompt("nonexistent") == (None, "")
    emp_principal = build_principal(_user(db, "zengli"))
    persona, addon = xiaoju_personas.resolve_persona_prompt("finance_reconcile", emp_principal, db=db)
    assert persona is not None and persona["id"] == "finance_reconcile"
    assert "财务回款与账务对账官" in addon
    assert "不授予超出当前登录账号" in addon
    assert "未开通该角色关联的部分业务入口" in addon


def test_u15_personas_smart_ordering_and_templates_crud_api(personas_client, login, clean_ext_tables):
    h_admin = login("admin")
    h_finance = login("chenjing")  # CW-01 财务经理
    h_emp = login("zengli")        # EMP 普通员工
    h_emp2 = login("panhui")       # EMP 普通员工 2

    # 1. GET /assistant/personas：智能排序且 omni 永远在首位
    fin_data = data(personas_client.get("/api/v1/assistant/personas", headers=h_finance))
    assert len(fin_data["personas"]) == 10
    assert fin_data["personas"][0]["id"] == "omni"
    assert fin_data["personas"][1]["id"] == "finance_reconcile"
    assert fin_data["personas"][1]["recommended"] is True
    assert len(fin_data["slash_templates"]) >= 12

    emp_data = data(personas_client.get("/api/v1/assistant/personas", headers=h_emp))
    assert emp_data["personas"][0]["id"] == "omni"
    assert emp_data["personas"][0]["recommended"] is True
    fin_for_emp = next(p for p in emp_data["personas"] if p["id"] == "finance_reconcile")
    assert fin_for_emp["recommended"] is False

    # 2. 普通员工创建个人模板成功（自动补 `/` 前缀）
    created_personal = data(
        personas_client.post(
            "/api/v1/assistant/personas/templates",
            headers=h_emp,
            json={
                "command": "my-daily",
                "title": "我的早间核查",
                "description": "每日快速过一遍我的待办",
                "prompt": "帮我列出今天我名下的所有待办和未读提醒",
                "category": "daily",
                "scope": "personal",
                "persona_id": "omni",
            },
        )
    )
    assert created_personal["command"] == "/my-daily"
    assert created_personal["scope"] == "personal"
    assert created_personal["deletable"] is True
    personal_id = created_personal["id"]

    # 重复命令返回 409
    dup_resp = personas_client.post(
        "/api/v1/assistant/personas/templates",
        headers=h_emp,
        json={
            "command": "/my-daily",
            "title": "重复测试",
            "prompt": "重复内容",
            "scope": "personal",
        },
    )
    assert dup_resp.status_code == 409

    # 3. 普通员工尝试创建团队公共模板 -> 403 拒绝
    forbidden_team = personas_client.post(
        "/api/v1/assistant/personas/templates",
        headers=h_emp,
        json={
            "command": "/team-brief",
            "title": "团队早报",
            "prompt": "全员团队早报模板",
            "scope": "team",
        },
    )
    assert forbidden_team.status_code == 403

    # 4. 平台管理员创建团队公共模板 -> 200 成功，普通员工可见但不可删除
    created_team = data(
        personas_client.post(
            "/api/v1/assistant/personas/templates",
            headers=h_admin,
            json={
                "command": "/team-weekly",
                "title": "全员标准周报",
                "description": "公司统一周报格式",
                "prompt": "按聚成统一周报结构生成本周汇报草稿",
                "category": "report",
                "scope": "team",
                "persona_id": "exec_briefing",
            },
        )
    )
    team_id = created_team["id"]
    assert created_team["scope"] == "team"
    assert created_team["owner_user_id"] is None

    # 员工 2 看不到员工 1 的个人模板，但看得到团队模板
    emp2_templates = data(personas_client.get("/api/v1/assistant/personas", headers=h_emp2))["slash_templates"]
    emp2_cmds = {t["command"] for t in emp2_templates}
    assert "/team-weekly" in emp2_cmds
    assert "/my-daily" not in emp2_cmds

    # 5. 删除权限隔离校验
    # 员工 2 不可删员工 1 的个人模板
    assert personas_client.delete(f"/api/v1/assistant/personas/templates/{personal_id}", headers=h_emp2).status_code == 403
    # 普通员工不可删团队公共模板
    assert personas_client.delete(f"/api/v1/assistant/personas/templates/{team_id}", headers=h_emp).status_code == 403
    # 本人可删个人模板
    deleted_p = data(personas_client.delete(f"/api/v1/assistant/personas/templates/{personal_id}", headers=h_emp))
    assert deleted_p == {"deleted": True, "id": personal_id}
    # 管理员可删团队模板
    deleted_t = data(personas_client.delete(f"/api/v1/assistant/personas/templates/{team_id}", headers=h_admin))
    assert deleted_t == {"deleted": True, "id": team_id}
    # 删除不存在的模板返回 404
    assert personas_client.delete(f"/api/v1/assistant/personas/templates/{team_id}", headers=h_admin).status_code == 404


# =====================================================================
# U17 · 主动型定时数字员工（只读权限隔离、防重复派发、企微降级与 API）
# =====================================================================
def test_u17_daily_and_weekly_permission_isolation(db):
    # 普通员工（EMP）：无 collections、无 contracts、无 service、无海康权限
    emp = _user(db, "zengli")
    emp_p = build_principal(emp)
    emp_daily = xiaoju_proactive.generate_daily_brief(db, emp_p)
    assert emp_daily["read_only"] is True
    assert emp_daily["deep_link"].startswith("/xiaoju?prompt=")
    assert "collections" in emp_daily["skipped_modules"]
    assert "hikvision" in emp_daily["skipped_modules"]
    assert "collections" not in emp_daily["visible_modules"]
    assert "回款进展" not in emp_daily["markdown"]
    assert "海康离线" not in emp_daily["markdown"]

    emp_weekly = xiaoju_proactive.generate_weekly_risk_review(db, emp_p)
    assert emp_weekly["read_only"] is True
    assert "collections" in emp_weekly["skipped_modules"]
    assert "contracts" in emp_weekly["skipped_modules"]
    assert "service" in emp_weekly["skipped_modules"]
    assert "hikvision" in emp_weekly["skipped_modules"]
    assert all(item["module"] not in {"高账龄应收", "低回款合同", "临期合同节点", "异常工单", "海康巡检"}
               for item in emp_weekly["red_list"] + emp_weekly["yellow_list"])

    # 管理员（admin）：拥有全模块权限，能聚合回款、运营、重点项目、合同与海康
    adm = _user(db, "admin")
    adm_p = build_principal(adm)
    adm_daily = xiaoju_proactive.generate_daily_brief(db, adm_p)
    assert "collections" in adm_daily["visible_modules"]
    assert "operations" in adm_daily["visible_modules"]
    assert "hikvision" in adm_daily["visible_modules"]
    assert "昨日/本月回款进展" in adm_daily["markdown"]
    assert adm_daily["suggestions"]

    adm_weekly = xiaoju_proactive.generate_weekly_risk_review(db, adm_p)
    assert "collections" in adm_weekly["visible_modules"]
    assert "contracts" in adm_weekly["visible_modules"]
    assert "service" in adm_weekly["visible_modules"]
    assert "红榜" in adm_weekly["markdown"] and "黄榜" in adm_weekly["markdown"]

    # 离职停用用户拒绝生成
    left_user = _user(db, "tianye")
    with pytest.raises(BizError) as exc_info:
        xiaoju_proactive.generate_daily_brief(db, build_principal(left_user))
    assert exc_info.value.http_status == 403


def test_u17_scheduled_dispatch_dedup_and_wecom_degradation(db, clean_ext_tables, monkeypatch):
    admin_u = _user(db, "admin")
    emp_u = _user(db, "zengli")
    left_u = _user(db, "tianye")

    # 配置订阅：都在 08 点每日早报，每周二（2026-10-20 为周二，ISO weekday=2）周度风险
    xiaoju_proactive.update_subscription(db, admin_u.id, {
        "daily_brief_enabled": True, "daily_brief_hour": 8,
        "weekly_risk_enabled": True, "weekly_risk_weekday": 2,
        "channel_workbench": True, "channel_wecom": True,
    })
    xiaoju_proactive.update_subscription(db, emp_u.id, {
        "daily_brief_enabled": True, "daily_brief_hour": 8,
        "weekly_risk_enabled": True, "weekly_risk_weekday": 2,
        "channel_workbench": True, "channel_wecom": False,
    })
    # 离职用户即使有订阅记录，也必须安全跳过
    xiaoju_proactive.update_subscription(db, left_u.id, {
        "daily_brief_enabled": True, "daily_brief_hour": 8,
        "weekly_risk_enabled": True, "weekly_risk_weekday": 2,
        "channel_workbench": True, "channel_wecom": False,
    })
    db.commit()

    run_dt_9 = datetime(2026, 10, 20, 9, 5, tzinfo=TZ)
    # 9 点不命中 8 点订阅
    res_9 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="daily", now=run_dt_9)
    assert res_9["matched"] == 0 and res_9["sent"] == 0

    run_dt_8 = datetime(2026, 10, 20, 8, 5, tzinfo=TZ)
    # 模拟企微为 live 且 _deliver 抛出网络异常：必须仅降级 admin 的企微通道，绝不中断 emp 的正常派发
    monkeypatch.setattr(settings, "data_source_overrides", "wecom:live")
    with patch("app.services.notify_service._deliver", side_effect=RuntimeError("wecom gateway timeout")):
        res_1 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="daily", now=run_dt_8)
    monkeypatch.setattr(settings, "data_source_overrides", "")
    assert res_1["matched"] == 3
    assert res_1["sent"] == 2
    assert res_1["skipped"] == 1
    assert res_1["failed"] == 0
    assert res_1["wecom_degraded"] == 1
    # 校验超长提示词深链也严格不超过 sys_notify.link(255)
    assert len(xiaoju_proactive._prompt_link("超长测试指令" * 40)) <= 240

    # 校验站内通知确已落库 2 条，且各自按权限隔离
    inapp_rows = db.scalars(
        select(SysNotify).where(
            SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE,
            SysNotify.channel == "inapp",
            SysNotify.msg_type == xiaoju_proactive.MSG_DAILY_BRIEF,
        )
    ).all()
    assert {r.user_id for r in inapp_rows} == {admin_u.id, emp_u.id}
    emp_notice = next(r for r in inapp_rows if r.user_id == emp_u.id)
    assert "回款进展" not in emp_notice.content

    # 同一天 8 点再次运行 -> 防重复派发生效（0 新增）
    res_2 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="daily", now=run_dt_8)
    assert res_2["matched"] == 1  # 仅未成功的离职记录仍未打标
    assert res_2["sent"] == 0
    assert res_2["skipped"] == 1

    # 次日 8 点运行 -> 可正常再次派发
    run_next_day = datetime(2026, 10, 21, 8, 5, tzinfo=TZ)
    res_3 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="daily", now=run_next_day)
    assert res_3["sent"] == 2

    # 周度风险巡检（2026-10-20 为周二，weekday=2）：首次派发 2 人，同周再跑 0 人
    weekly_1 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="weekly", now=run_dt_8)
    assert weekly_1["sent"] == 2
    assert weekly_1["skipped"] == 1
    weekly_2 = xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="weekly", now=run_dt_8)
    assert weekly_2["sent"] == 0


def test_u17_jobs_module_registration_and_execution(db, clean_ext_tables):
    from app.jobs import registry
    from app.jobs.xiaoju_proactive import job_xiaoju_daily_brief, job_xiaoju_weekly_risk

    assert "xiaoju_daily_brief" in registry.JOBS
    assert "xiaoju_weekly_risk" in registry.JOBS

    emp_u = _user(db, "zengli")
    xiaoju_proactive.update_subscription(db, emp_u.id, {
        "daily_brief_enabled": True, "daily_brief_hour": 7,
        "weekly_risk_enabled": True, "weekly_risk_weekday": 2,
        "channel_workbench": True, "channel_wecom": False,
    })
    db.commit()

    out_daily = job_xiaoju_daily_brief(db, {"now": "2026-10-20T07:05:00+08:00"})
    assert out_daily["rows"] == 1
    # 无参独立 Session 调用也应正常执行
    out_weekly = job_xiaoju_weekly_risk(params={"now": "2026-10-20T08:30:00+08:00"})
    assert out_weekly["rows"] == 1


def test_u17_proactive_api_endpoints(personas_client, login, db, clean_ext_tables):
    h_emp = login("zengli")
    emp_u = _user(db, "zengli")

    # 1. GET 默认订阅
    sub0 = data(personas_client.get("/api/v1/assistant/proactive/subscriptions", headers=h_emp))
    assert sub0["daily_brief_enabled"] is False
    assert sub0["daily_brief_hour"] == 8
    assert sub0["weekly_risk_weekday"] == 1
    assert sub0["channel_workbench"] is True

    # 2. PUT 非法参数被拦截
    bad_resp = personas_client.put(
        "/api/v1/assistant/proactive/subscriptions",
        headers=h_emp,
        json={"daily_brief_enabled": True, "daily_brief_hour": 25},
    )
    assert bad_resp.status_code == 400

    # 3. PUT 更新订阅成功并持久化
    sub1 = data(
        personas_client.put(
            "/api/v1/assistant/proactive/subscriptions",
            headers=h_emp,
            json={
                "daily_brief_enabled": True,
                "daily_brief_hour": 9,
                "weekly_risk_enabled": True,
                "weekly_risk_weekday": 5,
                "anomaly_alert_enabled": True,
                "channel_workbench": True,
                "channel_wecom": False,
            },
        )
    )
    assert sub1["daily_brief_enabled"] is True
    assert sub1["daily_brief_hour"] == 9
    assert sub1["weekly_risk_weekday"] == 5
    assert sub1["anomaly_alert_enabled"] is True

    # 4. POST /trigger 预览（deliver=False 不写站内通知，也不改 last_daily_sent_date）
    preview = data(
        personas_client.post(
            "/api/v1/assistant/proactive/trigger",
            headers=h_emp,
            json={"kind": "daily", "deliver": False},
        )
    )
    assert preview["delivered"] is False
    assert preview["delivery"] is None
    assert preview["report"]["kind"] == "daily"
    assert preview["report"]["read_only"] is True
    assert preview["report"]["deep_link"].startswith("/xiaoju?prompt=")
    assert db.scalar(
        select(func.count()).select_from(SysNotify).where(
            SysNotify.user_id == emp_u.id, SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE
        )
    ) == 0

    # 5. POST /trigger 试跑推送（deliver=True 写一条站内试跑通知，且不污染定时防重字段）
    delivered = data(
        personas_client.post(
            "/api/v1/assistant/proactive/trigger",
            headers=h_emp,
            json={"kind": "weekly", "deliver": True},
        )
    )
    assert delivered["delivered"] is True
    assert delivered["delivery"]["workbench_sent"] is True
    assert delivered["report"]["kind"] == "weekly"
    assert db.scalar(
        select(func.count()).select_from(SysNotify).where(
            SysNotify.user_id == emp_u.id,
            SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE,
            SysNotify.msg_type == xiaoju_proactive.MSG_WEEKLY_RISK,
        )
    ) == 1
    sub_after = data(personas_client.get("/api/v1/assistant/proactive/subscriptions", headers=h_emp))
    assert sub_after["last_weekly_sent_week"] is None


# =====================================================================
# U18 · 多步复合工作流计划清单（Plan Checklist）各状态映射验证
# =====================================================================
def test_u18_plan_checklist_states():
    # 1. running 状态
    running_plan = xiaoju_plan.build_task_plan({
        "state": "running",
        "steps": [
            {"tool": "list_business_capabilities", "label": "查找可执行的业务功能", "state": "succeeded", "duration_ms": 120},
            {"tool": "execute_business_operation", "label": "查询本月回款数据", "state": "running"},
        ],
    })
    assert running_plan["progress"] == {"done": 1, "total": 2, "awaiting_confirmation": 0, "pct": 50}
    assert running_plan["steps"][0]["status"] == "completed"
    assert running_plan["steps"][0]["duration_ms"] == 120
    assert running_plan["steps"][1]["status"] == "running"
    assert "执行中" in running_plan["summary"]

    # 2. awaiting_confirmation + next_action（清晰标出 已完成 → 待本人确认 → 待续办下一步）
    confirm_plan = xiaoju_plan.build_task_plan({
        "state": "awaiting_confirmation",
        "steps": [
            {"tool": "prepare_task_feedback", "label": "匹配项目和任务，核对反馈要求", "state": "succeeded", "duration_ms": 260},
        ],
        "business_actions": [
            {
                "id": "act001",
                "title": "提交运营任务反馈",
                "state": "pending",
                "targets": {"项目": "智慧校园", "任务": "学校验收"},
                "next_action": "生成本周运营汇报文档",
            }
        ],
    })
    assert confirm_plan["progress"] == {"done": 1, "total": 3, "awaiting_confirmation": 1, "pct": 33}
    assert [s["status"] for s in confirm_plan["steps"]] == ["completed", "awaiting_confirmation", "pending"]
    assert confirm_plan["steps"][1]["action_id"] == "act001"
    assert "生成本周运营汇报文档" in confirm_plan["steps"][2]["title"]
    assert "待本人确认" in confirm_plan["summary"]
    assert "待续办下一步" in confirm_plan["summary"]

    # 3. succeeded 状态（含已执行回执 + 图表产物）
    done_plan = xiaoju_plan.build_task_plan({
        "state": "succeeded",
        "business_results": [
            {"result_id": "res001", "title": "本月回款看板", "ok": True, "message": "查询完成"},
        ],
        "business_actions": [
            {"id": "act002", "title": "记录回款跟进", "state": "executed", "result_id": "res002"},
        ],
        "artifacts": [
            {"type": "chart", "title": "各业务线回款对比"},
        ],
    })
    assert done_plan["progress"] == {"done": 3, "total": 3, "awaiting_confirmation": 0, "pct": 100}
    assert all(s["status"] == "completed" for s in done_plan["steps"])
    assert done_plan["steps"][0]["receipt_id"] == "res001"
    assert done_plan["steps"][1]["action_id"] == "act002"
    assert done_plan["steps"][1]["receipt_id"] == "res002"
    assert "100%" in done_plan["summary"]

    # 4. failed 状态（运行中步骤在任务失败时转为 failed，且支持空步骤兜底）
    failed_plan = xiaoju_plan.build_task_plan({
        "state": "failed",
        "message": "网关超时中断",
        "steps": [
            {"tool": "describe_business_operation", "label": "读取业务字段", "state": "succeeded", "duration_ms": 80},
            {"tool": "execute_business_operation", "label": "执行业务查询", "state": "running"},
        ],
    })
    assert [s["status"] for s in failed_plan["steps"]] == ["completed", "failed"]
    assert failed_plan["progress"]["done"] == 1
    assert "失败" in failed_plan["summary"]

    empty_failed = xiaoju_plan.build_task_plan({"state": "failed", "message": "执行异常"})
    assert empty_failed["steps"][0]["status"] == "failed"
    assert "执行异常" in empty_failed["steps"][0]["detail"]

    # 5. 显式计划更新与执行单联动
    base_plan = xiaoju_plan.parse_explicit_plan([
        {"id": "p1", "title": "核对合同与付款节点", "status": "completed", "receipt_id": "r1"},
        {"id": "p2", "title": "提交开票确认单", "status": "pending", "action_id": "a9"},
        {"id": "p3", "title": "导出对账明细 Excel", "status": "pending"},
    ])
    merged = xiaoju_plan.apply_plan_update(base_plan, [
        {"id": "p2", "title": "提交开票确认单", "status": "running", "action_id": "a9"},
    ])
    live = xiaoju_plan.build_task_plan({
        "state": "awaiting_confirmation",
        "plan_steps": merged,
        "business_actions": [
            {"id": "a9", "title": "登记开票", "state": "pending"},
        ],
    })
    assert [s["status"] for s in live["steps"]] == ["completed", "awaiting_confirmation", "pending"]
    assert live["progress"]["awaiting_confirmation"] == 1

    # 6. pending_actions 兼容与 cancelled 状态
    cancelled_plan = xiaoju_plan.build_task_plan({
        "state": "cancelled",
        "pending_actions": [
            {"id": "pa1", "title": "发送企微催办通知", "state": "cancelled", "next_action": "生成催办记录表"},
        ],
    })
    assert [s["status"] for s in cancelled_plan["steps"]] == ["cancelled", "cancelled"]
    assert "取消" in cancelled_plan["summary"]


def test_security_guards_auth_xss_and_wecom_only_channel(personas_client, login, db, clean_ext_tables):
    # 1. 未登录被拦截（401）
    assert personas_client.get("/api/v1/assistant/personas").status_code == 401
    assert personas_client.get("/api/v1/assistant/proactive/subscriptions").status_code == 401

    h_emp = login("zengli")
    # 2. 非法命令字符 / XSS 注入字符 / 不存在的 persona_id 均被 400 拦截
    assert personas_client.post(
        "/api/v1/assistant/personas/templates",
        headers=h_emp,
        json={"command": "/<script>alert(1)</script>", "title": "非法命令", "prompt": "测试", "scope": "personal"},
    ).status_code == 400
    assert personas_client.post(
        "/api/v1/assistant/personas/templates",
        headers=h_emp,
        json={"command": "/valid-cmd", "title": "无效角色", "prompt": "测试", "scope": "personal", "persona_id": "unknown_role"},
    ).status_code == 400

    # 3. 仅开启企微渠道（非 live）且关闭工作台站内渠道时，不写多余站内通知且安全完成
    emp_u = _user(db, "zengli")
    report = xiaoju_proactive.generate_daily_brief(db, build_principal(emp_u))
    res = xiaoju_proactive.deliver_report_to_user(
        db, emp_u, report, channel_workbench=False, channel_wecom=True
    )
    assert res["workbench_sent"] is False
    assert res["wecom_sent"] is False
    assert res["wecom_note"] == "skipped_non_live"
    assert db.scalar(
        select(func.count()).select_from(SysNotify).where(
            SysNotify.user_id == emp_u.id, SysNotify.ref_type == xiaoju_proactive.REF_PROACTIVE
        )
    ) == 0

