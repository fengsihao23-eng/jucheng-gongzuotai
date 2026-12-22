"""用同账号业务接口检验小聚按月份、按人统计的任务数。"""
from datetime import date, datetime
from uuid import uuid4

import pytest

from app.core.config import settings
from app.core.timeutil import TZ
from app.models import KeyProjectMember, OpsProject, OpsTaskDelay, SysUser
from app.services import dict_service, technical_engineer_orders as engineers, xiaoju_business as business
from app.services.xiaoju_task_answers import answer
from tests.conftest import data
from tests.test_technical_engineer_orders import _headers, _ops_task, _project_task
from tests.test_xiaoju_catalog_access import principal


MONTHLY = ("请查询 2026-09 的运营月度任务表。按负责人汇总任务数、按时完成、逾期完成和未完成，"
           "指出跨月和需要处理的事项。使用实际统计，延期认可不改变准时结果。")
OWNER = "帮我看一下职员甲9月份在运营项目和重点项目，一共有多少个任务，完成情况如何？"
PAST = date(2026, 8, 14)
DUE = date(2026, 9, 14)


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setenv("FAKE_TODAY", "2026-10-20")


def _run(p, message=OWNER):
    executor = business.BusinessExecutor(p.id, read_only=True)
    result = answer(message, [], p, executor)
    assert not executor.actions
    return result, executor.results


def _person(db, name="职员甲"):
    row = SysUser(wecom_userid="owner" + uuid4().hex[:12], name=name, workbench_enabled=True)
    db.add(row)
    db.flush()
    return row


def _project(db, viewer):
    project = OpsProject(name="运营项目", owner_id=viewer.id)
    db.add(project)
    db.flush()
    return project


def test_summary_handles_carryover_and_approval_and_full_receipt(db, client):
    p = principal(db, "operations")
    project = _project(db, p)
    person = _person(db)
    for i in range(15):
        _ops_task(db, project, person, DUE).title = f"待办{i}"
    _ops_task(db, project, person, DUE, approval="department_pending")
    _ops_task(db, project, person, DUE, approval="rejected")
    _ops_task(db, project, person, DUE, status="done")
    _ops_task(db, project, person, DUE, status="done").completed_at = None
    _ops_task(db, project, person, PAST, status="done")  # 8月完成，不应延续到9月
    later = _ops_task(db, project, person, PAST, status="done")
    later.title = "延期任务"
    later.completed_at = datetime(2026, 9, 1, 0, 0, tzinfo=TZ)
    db.add(OpsTaskDelay(task_id=later.id, author_id=person.id, reason="延期原因", original_due_date=PAST,
                        decision="accepted", reviewer_id=p.id, reviewed_at=later.completed_at))
    _ops_task(db, project, person, DUE, status="blocked").title = "受阻任务"
    db.commit()

    original = data(client.get("/api/v1/operations/monthly", params={"month": "2026-09"}, headers=_headers(p.user)))
    summary, receipts = _run(p, MONTHLY)
    assert receipts[0]["data_truncated"] and len(receipts[0]["data"]["items"]) == 12
    assert len(original["items"]) == 21 and original["stats"]["total"] == 19
    assert "共 21 条记录" in summary and "待审核 1 项、已退回 1 项" in summary
    assert "| 职员甲 | 19 | 1 | 1 | 1 | 16 | 1 |" in summary
    assert "受阻 1 项" in summary and "待办14" in summary and "从 2026-08 延续" in summary
    assert "完成日期待核实" in summary


def test_owner_receipt_matches_both_workspaces_and_excludes_hidden_general_and_closed(db, client):
    p = principal(db, "operations")
    owner = _person(db)
    ops_project = _project(db, p)
    _ops_task(db, ops_project, owner, PAST)
    _ops_task(db, ops_project, owner, DUE, status="done")
    _ops_task(db, ops_project, owner, DUE, approval="rejected")
    _ops_task(db, _project(db, owner), owner, DUE)  # 其他团队
    outside = _project_task(db, "HIDDEN", owner, DUE, key=True)
    for code, params in (("GENERAL", {"general": True}), ("CLOSED", {"key": True, "project_status": 5}),
                         ("EARLIER", {"key": True, "done": True}), ("ONGOING", {"key": True}),
                         ("VISIBLE", {"key": True, "done": True})):
        task = _project_task(db, code, owner, PAST if code in {"EARLIER", "ONGOING"} else DUE, **params)
        db.add(KeyProjectMember(project_id=task.project_id, user_id=p.id))
    db.commit()
    original = data(client.get("/api/v1/market/tasks/monthly", headers=_headers(p.user),
                               params={"month": "2026-09", "owner_name": owner.name}))
    assert {item["project_name"] for item in original["items"]} == {"VISIBLE", "ONGOING"}
    assert original["total"] == 2 and original["done"] == 1 and original["carryover_count"] == 1
    assert outside.id not in {item["id"] for item in original["items"]}
    result, receipts = _run(p)
    assert [r["operation_id"] for r in receipts] == ["operations.monthly_plan", "market.key_monthly_tasks"]
    assert "可见任务合计 **4 项**，已完成 2 项，未完成 2 项" in result
    assert "| 运营项目 | 2 | 1 | 1 | 1 |" in result and "| 重点项目 | 2 | 1 | 1 | 1 |" in result
    assert "完成率 50.0%" in result and "1 条未生效运营记录" in result


def test_authorized_engineer_with_no_tasks_is_distinct_from_unknown_person(db, client):
    p = principal(db, "operations", "market", "technical_orders", buttons=["technical_orders:team"])
    _project(db, p)
    owner = _person(db)
    old = engineers.roster_ids(db)
    dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [owner.id])
    db.commit()
    try:
        result, receipts = _run(p)
        assert "可见任务合计 **0 项**" in result and "完成率不适用" in result
        assert "已在技术部工程师月表中核对" in result
        assert receipts[-1]["operation_id"] == "technical_orders.engineer_monthly_orders"
        unmatched = _run(p, OWNER.replace("职员甲", "未匹配人员"))[0]
        assert "未能匹配" in unmatched and "合计 **0 项**" not in unmatched
        other = principal(db, "operations", "technical_orders")
        _project(db, other)
        db.commit()
        no_access, records = _run(other)
        assert "未能匹配" in no_access and "技术部工程师" not in no_access
        assert [r["operation_id"] for r in records] == ["operations.monthly_plan"]
        assert client.get("/api/v1/market/tasks/monthly", headers=_headers(other.user),
                          params={"month": "2026-09", "owner_name": owner.name}).status_code == 403
    finally:
        dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, old)
        db.commit()


def test_denied_half_is_not_counted_as_zero_and_namesakes_are_not_merged(db):
    p = principal(db, "operations")
    project = _project(db, p)
    _ops_task(db, project, _person(db), DUE)
    db.commit()
    result, _ = _run(p)
    assert "已核实部分" in result and "重点项目未计入" in result and "可见任务合计" not in result
    _ops_task(db, project, _person(db), DUE)
    db.commit()
    result, _ = _run(p)
    assert "同名" in result and "合计" not in result


@pytest.mark.parametrize("message", [OWNER.replace("职员甲", ""), OWNER.replace("帮我看一下", "提醒"),
                                     MONTHLY + "请用 Word 导出。", OWNER + "然后提醒他", "请把运营任务改成完成",
                                     "统计2026年13月份的运营月度任务", "请查询 2026-11 的运营月度任务表，项目ID 520"])
def test_do_not_intercept_compound_or_scoped_requests(message):
    assert answer(message, [], None, None) is None



@pytest.mark.parametrize("query", [OWNER, MONTHLY])
def test_worker_keeps_verified_receipts_without_needing_model(query, db, monkeypatch):
    from app.services import xiaoju_service as service
    p = principal(db, "operations", "market")
    project = _project(db, p)
    _ops_task(db, project, _person(db), DUE)
    db.commit()
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)
    started = service.create(query, [], p.id)
    service._run(service.task_root(), started["id"], query, [], p.id)
    result = service.read(started["id"], p.id)
    assert result["state"] == "succeeded" and "职员甲" in result["message"]
    assert "2026-09" in result["message"] and result["metrics"]["tool_count"] in {1, 2}
    assert not result["business_actions"]
    assert all(r["ok"] and not r["changed"] for r in result["business_results"])


ENGINEER_GROUP = ("我们公司技术工程师有职员甲、职员乙。你帮我拉一下工作台里面的运营项目、重点项目、一般项目，"
                  "公司和他们自己布置的任务，9月份有多少件任务，完成了多少件任务，以表格形式数据呈现给我看")
ENGINEER_ONE = "帮我统计技术工程师（职员甲）在运营项目、重点项目、一般项目，9月份有多少任务布置给到他们，完成情况怎么样"


def test_engineer_counts_match_authorized_roster_without_ticket_or_node_counts(db, client):
    p = principal(db, "operations", "technical_orders", buttons=["technical_orders:department"])
    project = _project(db, p)
    a, b = _person(db), _person(db, "职员乙")
    extra = [_person(db, f"名单占位{i}") for i in range(12)]
    old = engineers.roster_ids(db)
    dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [x.id for x in [*extra, a, b]])
    _ops_task(db, project, a, DUE, status="done").source = "company"
    _ops_task(db, project, a, PAST).source = "self"
    _ops_task(db, project, b, DUE).source = "project_plan"
    _ops_task(db, project, a, DUE, approval="department_pending")
    _project_task(db, "PERSONAL-KEY", a, DUE, key=True, done=True)
    _project_task(db, "PERSONAL-GENERAL", a, PAST, general=True)
    _project_task(db, "PERSONAL-HISTORY", b, DUE, key=True, project_status=5)
    _project_task(db, "PERSONAL-OUT", b, DUE)
    db.commit()
    try:
        result, receipts = _run(p, ENGINEER_GROUP)
        assert [r["operation_id"] for r in receipts] == ["technical_orders.engineer_monthly_orders", "operations.monthly_plan"]
        assert receipts[0]["data_truncated"] and "名单占位" not in result
        assert "| 职员甲 | 2 | 1 | 1 | 4 | 2 | 2 | 50.0% |" in result
        assert "| 职员乙 | 1 | 0 | 0 | 1 | 0 | 1 | 0.0% |" in result
        assert "| 合计 | 3 | 1 | 1 | 5 | 2 | 3 | 40.0% |" in result
        assert "公司安排 1 项（已完成 1 项）" in result and "自行安排 1 项（已完成 0 项）" in result
        assert "负责人计划 1 项（已完成 0 项）" in result
        single, records = _run(p, ENGINEER_ONE)
        assert [r["operation_id"] for r in records] == ["technical_orders.engineer_monthly_orders"]
        assert "职员乙" not in single and "已核实 1 人，共 **4 项**" in single
        # 同一工程师的其他项目明细不可见时，只展示授权的月表合计，不用可见子集填充分类。
        outside = _project(db, a)
        _ops_task(db, outside, a, DUE, status="done").source = "company"
        db.commit()
        partial = _run(p, ENGINEER_GROUP)[0]
        assert "| 职员甲 | 3 | 1 | 1 | 5 | 3 | 2 | 60.0% |" in partial
        assert "来源明细未完整核实" in partial and "公司安排 1 项" not in partial
    finally:
        dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, old)
        db.commit()


def test_engineer_list_match_requires_permission_and_preserves_ambiguities(db):
    p = principal(db, "technical_orders", buttons=["technical_orders:team"])
    a, b = _person(db), _person(db, "职员乙")
    namesake = _person(db, "职员乙")
    old = engineers.roster_ids(db)
    dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, [a.id, b.id, namesake.id])
    staff = principal(db, "technical_orders")
    db.commit()
    try:
        result, receipts = _run(p, ENGINEER_GROUP.replace("职员乙", "职员甲、职员乙、职员丙"))
        assert len(receipts) == 1
        assert "已核实 1 人" in result and "| 职员甲 | 0 | 0 | 0 | 0 | 0 | 0 | 不适用 |" in result
        assert "职员乙”存在同名" in result and "职员丙”未匹配" in result and "来源明细未完整核实" in result
        unmatched = _run(p, ENGINEER_ONE.replace("职员甲", "职员丙"))[0]
        assert "未按零计算" in unmatched and "0 项" not in unmatched
        refused, calls = _run(staff, ENGINEER_GROUP)
        assert "没有技术工程师月表" in refused and not calls and "职员甲" not in refused
    finally:
        dict_service.put(db, engineers.ROSTER_TYPE, engineers.ROSTER_KEY, old)
        db.commit()


@pytest.mark.parametrize("message", [ENGINEER_GROUP + "，然后提醒各负责人", ENGINEER_ONE + "，请给出明细",
                                     ENGINEER_GROUP + "，生成Excel", ENGINEER_ONE.replace("9月份", "8月和9月"),
                                     ENGINEER_ONE.replace("9月份", "13月份"), ENGINEER_ONE + "，只看已完成"])
def test_three_source_statistics_respect_other_constraints(message):
    assert answer(message, [], None, None) is None
