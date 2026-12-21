"""同一任务在不同窗口、不同账号和修改草稿后，均以当前项目实际记录为准。"""
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import BizProjectMilestone, SysUser
from app.services import xiaoju_business as business, xiaoju_service as service
from tests.conftest import data
from tests.test_key_projects import key_project, task_body, ident


@pytest.fixture
def work(key_project, db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "data/files")
    path, project, details = key_project
    request = {"path": {"project_code": project["project_code"]},
               "body": task_body(db, title="交付核对", nodes=[])}
    return path, project, details, request


def prepare(db, request, who="wujun"):
    return business.BusinessExecutor(ident(db, who), intent="在重点项目中安排任务", confirm_writes=True).execute(
        "market.create_key_task", request)["action"]


def test_visible_existing_tasks_are_not_dispatched_again(client, login, work, db, monkeypatch):
    path, project, details, request = work
    item = data(client.post(path + "/tasks", headers=login("admin"), json=request["body"]))
    actor = ident(db, "wujun")
    name = db.get(SysUser, request["body"]["owner_id"]).name
    question = f"在重点任务里面的{details['name']}，颁布一个交付核对任务，给{name}"
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *a: None)
    created = service.create(question, [], actor)
    service._run(service.task_root(), created["id"], question, [], actor)
    result = service.read(created["id"], actor)
    assert result["state"] == "succeeded" and "未重复派发" in result["message"]
    assert result["business_results"][0]["data"]["id"] == item["id"]
    assert not result["business_actions"] and str(item["id"]) in result["links"][0]["path"]
    with pytest.raises(BizError, match="未重复派发"):
        prepare(db, request)


def test_existing_assignment_after_card_is_stale_and_other_dates_work(client, login, db, work):
    path, project, details, request = work
    actor = ident(db, "wujun")
    first = prepare(db, request)
    assert first["targets"]["项目"] == details["name"]
    assert {"title", "preparation_on", "due_on", "requirements"} <= {field["key"] for field in first["fields"]}
    data(client.post(path + "/tasks", headers=login("admin"), json={**request["body"], "title": "交付 核对任务"}))
    with pytest.raises(BizError, match="未重复派发"):
        business.confirm(first["id"], actor)
    assert business.read_action(first["id"], actor)["state"] == "stale"
    request["body"]["due_on"] = "2026-12-01"
    other = prepare(db, request)
    with pytest.raises(BizError, match="未重复派发"):
        business.revise(other["id"], actor, 0, {"due_on": "2026-11-30"})
    assert business.read_action(other["id"], actor)["version"] == 0


def test_parallel_project_cards_do_not_duplicate_actual_tasks(db, work):
    path, project, details, request = work
    cards = [(prepare(db, request, who)["id"], ident(db, who)) for who in ("wujun", "admin")]

    def decide(pair):
        try:
            return business.confirm(*pair)["action"]["state"]
        except BizError as exc:
            assert "未重复派发" in exc.message
            return "duplicate"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(decide, cards)) == ["duplicate", "executed"]
    rows = list(db.scalars(select(BizProjectMilestone).where(BizProjectMilestone.project_id == project["id"])))
    assert len(rows) == 1 and rows[0].owner_id == request["body"]["owner_id"]


def test_read_only_and_wrong_assignee_never_prepare_usable_card(db, work):
    _, _, _, request = work
    with pytest.raises(BizError):
        prepare(db, request, "dingrui")
    request["body"]["owner_id"] = ident(db, "chenjing")
    with pytest.raises(BizError, match="项目中可接收任务"):
        prepare(db, request)


@pytest.mark.parametrize("content,expected,step", [
    ("写测试。看看你能不能做到", "测试", None),
    ("写「按原文保留。」", "按原文保留。", None),
    ("内容为等待审批。下一步安排下周一跟进。\n\n请核对后让我确认，我需要修改草稿。",
     "等待审批。", "下周一跟进"),
])
def test_feedback_literal_and_instructions_are_separate(content, expected, step):
    from app.services.xiaoju_drafts import explicit_feedback
    draft = explicit_feedback(f"请在运营项目中找到销售项目下面的材料回收任务，填写一个反馈，{content}")
    assert draft == {"project_name": "销售项目", "task_title": "材料回收", "content": expected, "next_step": step}


@pytest.mark.parametrize("suffix", ["确认后生成 Word", "再帮我更新进度", "同步给同事", "\n\n请安排一项任务", "进度改成百分之五十"])
def test_compound_requests_not_swallowed(suffix):
    from app.services.xiaoju_drafts import explicit_feedback
    assert explicit_feedback("在运营项目里找到销售项目里的回收任务，填写反馈：已联系。" + suffix) is None


def test_feedback_replay_is_editable_and_has_no_write_before_confirmation(client, login, db, monkeypatch, tmp_path):
    from tests.test_operations import BASE, task, uid
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *a: None)
    project = data(client.post(BASE, headers=login("admin"), json={"owner_id": uid(db, "wujun"), "name": "待办校验"}))
    item = task(client, login, db, project, title="移动欠费催收落地")
    actor = uid(db, "xiekai")
    question = ("帮我在运营项目里找到待办校验项目下面的移动催费任务，填写反馈：今天已联系。下一步安排下周一跟进。"
                "\n\n请确认，我需要直接修改内容。")
    initial = service.create(question, [], actor)
    service._run(service.task_root(), initial["id"], question, [], actor)
    result = service.read(initial["id"], actor)
    assert result["state"] == "awaiting_confirmation"
    card = result["business_actions"][0]
    assert card["request"]["path"]["task_id"] == item["id"]
    assert card["request"]["body"]["content"] == "今天已联系。"
    assert card["request"]["body"]["next_step"] == "下周一跟进"
    changed = business.revise(card["id"], actor, 0, {"content": "核对后的最新内容"})
    assert changed["request"]["body"]["content"] == "核对后的最新内容"
    assert data(client.get(f"{BASE}/tasks/{item['id']}", headers=login("xiekai")))["revision"] == item["revision"]
