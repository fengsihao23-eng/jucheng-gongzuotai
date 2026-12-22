"""补充信息、纯数字任务名和同名项目均须先核实业务目标。"""
from datetime import date

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import BizProjectMilestone, OpsProject, OpsTask, SysUser
from app.services import xiaoju_safe_followups as safe, xiaoju_tools
from tests.conftest import data
from tests.test_key_projects import ident, key_project, task_body
from tests.test_technical_engineer_orders import _ops_task
from tests.test_xiaoju_catalog_access import principal


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")


def _ask(p, *turns):
    tools = xiaoju_tools.XiaoJuTools(p.id, intent=turns[-1])
    history = [{"role": "user", "content": message} for message in turns[:-1]]
    state, response = safe.answer(turns[-1], history, p, tools)
    assert state == "waiting_input"
    assert not tools.business.actions and all(not r["changed"] for r in tools.business.results)
    return response, tools


def _ops(db, p, name="校园示例", status="active"):
    row = OpsProject(name=name, owner_id=p.id, status=status)
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("tail", [[], ["你随便填"], ["你随便填", "继续"]])
def test_no_implicit_assignment_without_required_information(db, tail):
    actor = principal(db, "operations")
    response, tools = _ask(actor, "帮我布置项目任务", *tail)
    assert "负责人和截止日期" in response and "未自行选择项目" in response
    if tail and tail[-1] == "继续":
        assert "不能代替确认" in response
    assert not tools.business.results


def test_no_fabricated_progress_or_fallback_to_another_project_after_deletion(db):
    actor = principal(db, "operations")
    _ops(db, actor)
    old = _ops(db, actor, "样板", status="deleted")
    _ops(db, actor, "样板")
    _ops(db, actor, "样板升级")
    db.commit()
    response, tools = _ask(actor, "帮我填写运营项目「校园示例」的项目进度。进度情况： 遇到的问题："
                                  " 下一步计划和计划完成日期： 你随便帮我填一些内容进去")
    assert "未代编进度" in response
    assert [r["operation_id"] for r in tools.business.results] == ["operations.list_operations"]
    history = [f"请查询运营项目「样板」（运营项目 ID：{old.id}）的进度", "帮我布置任务到样板项目里"]
    for turns in (history, [*history, "你帮我随便布置一项任务进去"]):
        refused, tools = _ask(actor, *turns)
        assert "未改用其他项目" in refused and f"项目编号 {old.id}" in refused
        assert not tools.links and "样板升级" not in refused
    assert not db.scalar(select(OpsTask.id).where(OpsTask.project_id == old.id))


def test_cannot_treat_a_list_position_as_a_task_or_a_filter_as_delete(db):
    actor = principal(db, "operations")
    project = _ops(db, actor)
    for i in range(14):
        item = _ops_task(db, project, actor.user, date(2026, 11, 1))
        item.title = f"验收任务{i}"
    number = item.id + 1
    other = _ops(db, actor, "不同项目")
    outside = _ops_task(db, other, actor.user, date(2026, 11, 1))
    outside.title = f"{number}任务"
    db.commit()
    first = f"请查询运营项目「校园示例」（运营项目 ID：{project.id}）的实际记录"
    for message in (f"校园示例中，{number}任务已经完成",
                    f"完成校园示例任务中的{number}任务，不再显示在已完成任务栏"):
        response, tools = _ask(actor, first, message)
        assert "14 条可见任务" in response and "未能按编号或标题唯一匹配" in response
        assert "未更改状态、作废或删除" in response and "不同项目" not in response
        assert [r["operation_id"] for r in tools.business.results] == ["operations.list_operations", "operations.operation_tasks"]
        if "不再显示" in message:
            assert "状态筛选" in response
    existing, _ = _ask(actor, first, f"校园示例中，{item.id}任务已经完成")
    assert item.title in existing and "进行中" in existing and "未更改状态" in existing
    db.refresh(item)
    assert item.status == "doing"


def test_followup_checks_hidden_project_in_actual_scope(db):
    owner = principal(db, "operations")
    reader = principal(db, "operations")
    private = _ops(db, owner, "专属")
    _ops(db, reader, "专属")
    db.commit()
    reply, tools = _ask(reader, f"运营项目「专属」（运营项目 ID：{private.id}）", "安排任务到专属项目里")
    assert "未改用其他项目" in reply
    assert all(row["id"] != private.id for row in tools.business.results[0]["data"]["items"])


def test_combined_project_and_task_request_reads_existing_records_before_and_after_acknowledgment(
        db, client, login, key_project):
    from app.core.deps import build_principal
    path, project, details = key_project
    submitted = [data(client.post(path + "/tasks", headers=login("admin"), json=task_body(
        db, title="A I验收", nodes=[]))) for _ in range(2)]
    actor = build_principal(db.get(SysUser, ident(db, "wujun")))
    name = db.get(SysUser, ident(db, "xuhao")).name
    question = f"帮我在重点项目那里，新建一个{details['name']}，然后在里面新建一个ai验收任务给{name}"
    for turns in ([question], [question, "可以"]):
        answer, tools = _ask(actor, *turns)
        assert "未重复新建" in answer and "2 条同名任务" in answer and "未重复派发" in answer
        assert all(f"#{row['id']}" in answer for row in submitted)
        assert len(tools.links) == 2 and "未开始" in answer and "截止 2026-11-30" in answer
        assert [r["operation_id"] for r in tools.business.results] == ["market.board", "market.key_project_detail"]
        if len(turns) > 1:
            assert "不能代替确认" in answer
    assert len(db.scalars(select(BizProjectMilestone).where(BizProjectMilestone.project_id == project["id"])).all()) == 2


@pytest.mark.parametrize("message", [
    "我已在界面确认执行单，请先核对已执行回执，继续完成刚才任务的剩余步骤；已完成的操作不要重复提交。",
    "在重点任务里面的某项目，颁布一个测试任务给李四", "请查询运营项目「新园区」的实际记录",
    "帮我填写运营项目「新园区」的项目进度。进度情况：现场完成调查。", "继续", "可以",
    "请按照示例写一份虚构的项目计划，用于培训", "帮我在新园区安排李四下周五核对档案",
])
def test_unrelated_prompts_and_explicit_confirmation_workflows_are_left_to_the_worker(message):
    assert safe.answer(message, [], None, None) is None


def test_no_random_task_in_fresh_conversation(db):
    actor = principal(db, "operations")
    response, tools = _ask(actor, "你帮我随便布置一项任务进去")
    assert "未随意派单" in response and not tools.business.results
