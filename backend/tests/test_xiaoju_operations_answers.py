"""小聚运营项目答复应与当前账号看到的项目详情和项目列表一致。"""
from datetime import date
from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook
import pytest

from app.core.config import settings
from app.core.timeutil import now
from app.models import OpsMember, OpsProduct, OpsProject, OpsProjectProgress, OpsTaskUpdate
from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services.xiaoju_operations_answers import answer
from app.services.xiaoju_tools import XiaoJuTools
from tests.conftest import data
from tests.test_technical_engineer_orders import _headers, _ops_task
from tests.test_xiaoju_catalog_access import principal

BASE = "/api/v1/operations"


@pytest.fixture(autouse=True)
def storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    monkeypatch.setattr(settings, "assistant_workspace_root", tmp_path / "workspace")
    monkeypatch.setenv("FAKE_TODAY", "2026-10-20")


def _prompt(project):
    return (f"请查询运营项目「{project.name}」（运营项目 ID：{project.id}）的实际记录，分负责人计划和公司安排，"
            "说明当前进展、逾期受阻事项和下一步；如有自行安排另列。请标明尚未反馈或缺少信息的部分。")


def _project(db, actor, name="校园服务", status="active"):
    result = OpsProject(name=name, owner_id=actor.id, status=status)
    db.add(result)
    db.flush()
    return result


def _ask(actor, message, previous=None):
    history = [{"role": "user", "content": previous}, {"role": "assistant", "content": "过去的错误总数 999"}] if previous else []
    conversation = sessions.create(actor.id)
    tools = XiaoJuTools(actor.id, intent=message, session_id=conversation["id"])
    reply = answer(message, history, actor, tools)
    assert not tools.business.actions and all(r["ok"] and not r["changed"] for r in tools.business.results)
    return reply, tools


def test_task_progress_matches_detail_and_rechecks_context(db, client):
    p = principal(db, "operations")
    project = _project(db, p)
    for i in range(15):
        task = _ops_task(db, project, p, date(2026, 10, 22))
        task.title = f"项目任务{i}"
    task.source = "self"
    task.next_step = "周五回访"
    task.last_feedback_at = now()
    db.add(OpsTaskUpdate(task_id=task.id, author_id=p.id, status="doing", content="最后一项已核对", progress=15))
    db.add(OpsProjectProgress(project_id=project.id, author_id=p.id, progress="正在验收", problems="待签字"))
    _ops_task(db, project, p, date(2026, 9, 12), status="blocked").source = "project_plan"
    _ops_task(db, project, p, date(2026, 9, 10), status="done")
    _ops_task(db, project, p, date(2026, 10, 20), approval="department_pending")
    _ops_task(db, project, p, date(2026, 10, 20), approval="rejected")
    db.commit()
    page = data(client.get(f"{BASE}/{project.id}", headers=_headers(p.user)))
    assert page["stats"]["total"] == 17
    for previous, prompt in [(None, _prompt(project)), (_prompt(project), "请对当前任务执行情况进行汇总")]:
        reply, tools = _ask(p, prompt, previous)
        assert tools.business.results[0]["data_truncated"]
        assert all(t["title"] in reply for t in page["tasks"] if t["approval_status"] == "approved")
        assert "生效 **17 项**" in reply and "已完成 1 项" in reply and "未完成 16 项" in reply
        assert "1 项从以前月份延续" in reply and "逾期 1 项" in reply and "受阻 1 项" in reply
        assert "待审核 1 项" in reply and "已退回 1 项" in reply and "15 项尚无文字反馈" in reply
        assert "负责人计划**　生效 1 项" in reply and "自行安排**　生效 1 项" in reply and "公司安排**　生效 15 项" in reply
        assert all(word in reply for word in ["正在验收", "最后一项已核对", "周五回访"])
        assert "999" not in reply


def test_all_projects_distinguishes_inactive_no_tasks_and_hidden(db, client):
    p = principal(db, "operations")
    active, paused, closed, empty = [_project(db, p, name, state) for name, state in [
        ("本期", "active"), ("暂停项目", "paused"), ("已完成项目", "completed"), ("暂无任务", "active")]]
    private = _project(db, principal(db, "operations"), "不可见项目")
    for prj in (active, paused, closed, private):
        _ops_task(db, prj, p, date(2026, 10, 10))
    db.commit()
    page = data(client.get(BASE, headers=_headers(p.user)))
    assert len(page["items"]) == 4 and page["stats"]["total"] == 1
    reply, _ = _ask(p, "现在所有项目执行情况怎样，请对每个项目执行进度进行汇报", _prompt(active))
    assert "4 个项目" in reply and "2 个项目合计生效 1 项" in reply
    assert all(prj.name in reply for prj in [active, paused, closed, empty])
    assert private.name not in reply and "已暂停" in reply and "已完成" in reply


def test_name_and_number_must_both_match_and_unauthorized_items_stay_hidden(db):
    p = principal(db, "operations")
    visible = _project(db, p, "新校区")
    hidden = _project(db, principal(db, "operations"), "其他团队")
    _project(db, p, "新校区一期")
    deleted = _project(db, p, "已移除", "deleted")
    db.commit()
    for prompt in [_prompt(hidden), _prompt(visible).replace("新校区", "新校区一期"), _prompt(deleted)]:
        reply, tools = _ask(p, prompt)
        assert "未找到" in reply and not tools.business.results and not tools.links
    bad_id = _prompt(visible).replace(f"ID：{visible.id}", "ID：0")
    reply, tools = _ask(p, bad_id)
    assert "编号未能识别" in reply and not tools.business.results
    reply, _ = _ask(p, _prompt(visible))
    assert "暂无未归档" in reply


def test_restricted_project_does_not_claim_empty_tasks_or_export_products(db):
    owner = principal(db, "operations")
    member = principal(db, "operations", sections={"operations": ["progress"]})
    project = _project(db, owner)
    db.add(OpsMember(project_id=project.id, user_id=member.id, role="member"))
    db.add(OpsProduct(project_id=project.id, name="不可见设备"))
    _ops_task(db, project, owner, date(2026, 10, 10))
    db.commit()
    reply, _ = _ask(member, _prompt(project))
    assert "未向你开放任务分区" in reply and "生效 0" not in reply
    reply, tools = _ask(member, f"帮我把{project.name}的产品清单导出来")
    assert "未向你开放产品库" in reply and "不可见设备" not in reply and not tools.documents


def test_full_product_export_preserves_precision_zero_and_missing(db, client):
    p = principal(db, "operations")
    project = _project(db, p)
    db.add(OpsProduct(project_id=_project(db, p, "其他项目").id, name="其他设备"))
    for i in range(205):
        db.add(OpsProduct(project_id=project.id, name=f"设备{i}", model="=1+1", unit="套",
                          reference_price=Decimal(i) if i < 203 else None if i == 203 else Decimal("123456789012.345678")))
    db.commit()
    page = data(client.get(f"{BASE}/{project.id}", headers=_headers(p.user)))
    reply, tools = _ask(p, f"帮我把{project.name}的产品清单导出来")
    assert "**205 条**" in reply and "1 条未登记" in reply
    assert len(tools.documents) == 1 and tools.documents[0].endswith(".xlsx")
    content = workspace.read_file(p.id, tools.session_id, tools.documents[0])[0]
    sheet = load_workbook(BytesIO(content)).worksheets[0]
    rows = list(sheet.values)[1:]
    assert [r[1] for r in rows] == [r["name"] for r in page["products"]]
    assert sheet["D2"].data_type == "s"
    assert rows[0][5] == 0 and rows[-2][5] is None and rows[-1][5] == "123456789012.345678"


@pytest.mark.parametrize("message", [
    "帮我填写运营项目「校园服务」的项目进度。", "帮我统计11月份的任务",
    "查询运营项目「校园服务」的执行情况，生成 Word", "在运营项目里反馈进度，先让我确认。",
    "帮我把校园服务的产品清单导出来然后发送给客户", "请汇总当前任务执行情况",
])
def test_unsupported_or_compound_requests_pass_to_normal_workflow(message):
    assert answer(message, [], None, None) is None


def test_project_worker_full_receipt_then_followup_and_export(monkeypatch, db, client):
    from app.services import xiaoju_service as service
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda fn, *args: fn(*args))
    p = principal(db, "operations")
    project = _project(db, p)
    db.add(OpsProduct(project_id=project.id, name="设备"))
    db.commit()
    sid = None
    for message, expected in [(_prompt(project), "暂无未归档"),
                              ("现在所有项目执行情况怎样，请对每个项目执行进度进行汇报", "当前可见"),
                              (f"帮我把{project.name}的产品清单导出来", "已导出")]:
        task = service.create(message, [], p.id, session_id=sid)
        sid = task["session_id"]
        result = service.read(task["id"], p.id)
        assert result["state"] == "succeeded" and expected in result["message"]
        assert not result.get("business_actions") and result["business_results"]
    assert result["workspace_files"][0]["path"].endswith(".xlsx")
