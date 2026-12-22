from dataclasses import replace
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import forbidden
from app.core.timeutil import TZ
from app.models import CsTicket, SyncWecomApproval, SysDepartment, SysUser
from app.services import technical_orders, xiaoju_ticket_answers as tickets
from app.services.xiaoju_business import BusinessExecutor
from tests.test_admin_department_roles import isolated_db  # noqa: F401


def test_monthly_counts_keep_submission_and_completion_periods_separate(isolated_db, monkeypatch, tmp_path):
    db = isolated_db
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(tickets, "today", lambda: date(2025, 12, 22))
    department = SysDepartment(dept_code="TORDER", name="工单时间核对部门")
    monkeypatch.setattr(technical_orders, "TECHNICAL_DEPARTMENT", department.name)
    db.add(department)
    db.flush()
    db.add(SysUser(wecom_userid="ticket-check", name="售后工单复测", department_id=department.id, position="售后工程师"))
    start = datetime(2025, 10, 1, tzinfo=TZ)
    for i in range(4):
        db.add(CsTicket(ticket_no=f"XJ-CHECK-{i}", channel="企微", category="硬件", customer_name="工单复测",
                        problem_desc="复测", dedupe_hash=f"check-{i}",
                        created_at=start if i < 3 else start.replace(month=11)))
    for i, (owner, month, done, status) in enumerate([
        ("ticket-check", 10, 10, 2), ("ticket-check", 10, 11, 2), ("admin", 10, None, 1),
        ("ticket-check", 9, 10, 2), ("ticket-check", 10, None, 4),
    ]):
        db.add(SyncWecomApproval(sp_no=f"XJ-CHECK-ORDER-{i}", sp_name="项目工单", template_key="unknown",
            apply_time=start.replace(month=month), status=status, detail={"technical_order": {
                "owner_id": owner, "checked_at": "2025-12-11T23:40:00+00:00",
                "completed_at": int(start.replace(month=done, day=4).timestamp()) if done else None}}))
    db.commit()
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin")))
    executor = BusinessExecutor(p.id, read_only=True)
    initial = "十月份，公司有多少个工单"
    result = tickets.answer(initial, [], p, executor)
    assert "全部项目工单" in result and "当月提交 **3 张**" in result
    assert "已完成 2 张" in result and "当月完成 2 张" in result and "其中 1 张由以前月份转入" in result
    assert "2025-12-12 07:40" in result
    assert "当月登记 **3 张**" in result and "分开统计" in result
    assert [r["operation_id"] for r in executor.results] == ["technical_orders.monthly_orders", "service.tickets"]
    assert all(len(r["data"]["items"]) == 1 for r in executor.results)
    history = [{"role": "user", "content": initial}, {"role": "assistant", "content": result}]
    followup = tickets.answer("售后工单", history, p, executor)
    assert "2025 年 10 月" in followup and "售后工程师工单" in followup
    assert "当月提交 **2 张**" in followup and "客服工单" not in followup
    assert executor.results[-1]["data"]["scope"] == "after_sales" and not executor.actions


@pytest.mark.parametrize("message, expected", [
    ("2025年11月公司有多少个工单", ("both", "2025-11")),
    ("上个月项目工单一共有几张", ("all", "2025-12")),
    ("十月的售后工程师工单", ("after_sales", "2026-10")),
    ("2024-02客服工单数", ("service", "2024-02")),
    ("售后10月有多少个工单", ("after_sales", "2026-10")),
    ("11月客服和项目工单", None),
    ("去年十二月技术服务部的工单", ("department", "2025-12")),
    ("帮我登记一个售后工单", None),
    ("按月份列出10月和11月的工单", None),
    ("十月份公司有多少个工单，发给我经理", None),
    ("技术工程师工单", None),
    ("2025年13月份工单", None),
])
def test_month_and_task_recognition(message, expected, monkeypatch):
    monkeypatch.setattr(tickets, "today", lambda: date(2026, 1, 10))
    assert tickets._question(message, None) == expected


def test_missing_or_failed_tickets_cannot_be_reported_as_zero(db):
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin")))
    limited = replace(p, role_codes=["EMP"], menus={"technical_orders"}, buttons=set())
    result = tickets.answer("售后工单", [], limited, None)
    assert "无法核实售后工程师汇总" in result
    result = tickets.answer("十月份，公司有多少个工单", [], replace(limited, menus=set()), None)
    assert "未开通技术部工单" in result and "未开通客服工单" in result and "0 张" not in result

    def fetch(operation, request):
        if operation == "service.tickets":
            raise forbidden("访问范围已变更")
        return {"ok": True, "data": {"scope": "all", "basis": "submitted", "month": "2026-10", "total": 0}}

    result = tickets.answer("2026年10月工单统计", [], p, SimpleNamespace(execute=fetch))
    assert "访问范围已变更" in result and "尚未核实" in result and "0 张" not in result


@pytest.mark.parametrize("department, scope, label", [
    (False, "mine", "本人负责的项目工单"), (True, "department", "技术服务部工单"),
])
def test_monthly_read_respects_returned_scope(db, department, scope, label):
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin")))
    buttons = {"technical_orders:department"} if department else set()
    limited = replace(p, role_codes=["EMP"], menus={"technical_orders"}, buttons=buttons)

    def fetch(operation, request):
        assert operation == "technical_orders.monthly_orders"
        assert request["query"]["scope"] == ("department" if department else "all")
        return {"ok": True, "data": {"scope": scope, "basis": "submitted", "month": "2026-10",
                                    "total": 7, "totals": {"order_count": 7}}}

    result = tickets.answer("2026年10月份，公司有多少个工单", [], limited, SimpleNamespace(execute=fetch))
    assert label in result and "当月提交 **7 张**" in result and "未开通客服" in result


def test_project_order_followups_use_department_receipts_only(db, monkeypatch):
    monkeypatch.setattr(tickets, "today", lambda: date(2026, 2, 10))
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin")))
    limited = replace(p, role_codes=["EMP"], menus={"technical_orders"}, buttons={"technical_orders:department"})
    calls, history = [], []

    def fetch(operation, request):
        calls.append(operation)
        assert request["query"] == {"month": "2026-01", "scope": "department", "basis": "submitted", "page": 1, "page_size": 1}
        return {"ok": True, "data": {"scope": "department", "basis": "submitted", "month": "2026-01",
                "total": 4, "totals": {"order_count": 4, "submitted_completed_count": 3,
                                        "completed_count": 5, "carryover_completed_count": 2}}}

    for question in ("1月份有多少项目工单", "企业微信流程审批中，1月有多少个项目工单",
                     "全公司的项目工单", "公司管理后台的项目工单里1月份有几个项目工单记录"):
        result = tickets.answer(question, history, limited, SimpleNamespace(execute=fetch))
        assert "当前账号未获全部项目工单汇总权限" in result and "仅含技术服务部" in result
        assert "2026 年 1 月" in result and "当月提交 **4 张**" in result
        assert "已完成 3 张" in result and "当月完成 5 张" in result and "其中 2 张由以前月份转入" in result
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": "2月份已核对。"}]
    assert calls == ["technical_orders.monthly_orders"] * 4


@pytest.mark.parametrize("message", ["审批中的项目工单", "企业微信审批中的项目工单数量", "管理后台项目工单里7月的异常记录",
                                      "公司管理后台的项目工单里1月份有多少个已完成项目工单", "企业微信流程审批中，1月项目工单发给客户"])
def test_project_order_does_not_collapse_scoped_requests(message):
    assert tickets._question(message, []) is None
