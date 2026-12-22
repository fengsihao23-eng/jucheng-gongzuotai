"""过期节点提醒不得占用站内通知列表、分页或工作台未读数。"""
from datetime import date, datetime

import pytest
from sqlalchemy import select

from app.core.security import create_jwt
from app.core.timeutil import TZ
from app.models import (BizProject, BizProjectFollowSetting, BizProjectMilestone, KeyProjectMember, SysNotify, SysUser)
from app.services.user_service import role_by_code
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401

INBOX = "/api/v1/notifications"
DUE = date(2026, 10, 22)


@pytest.fixture
def setup(isolated_db, client, monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", "2026-10-20")
    db = isolated_db
    account = SysUser(wecom_userid="milestone_inbox", name="节点提醒接收人", roles=[role_by_code(db, "XM-01")])
    manager = SysUser(wecom_userid="milestone_manager", name="其他项目人员")
    db.add_all([account, manager])
    db.flush()
    project = BizProject(name="进度验收", project_code="INBOX-ALERT-01", customer_name="验收客户",
                         business_line="AF", status=2, owner_id=manager.id, is_key=False)
    db.add(project)
    db.flush()
    db.add(KeyProjectMember(project_id=project.id, user_id=account.id))
    item = BizProjectMilestone(project_id=project.id, owner_id=account.id, node_name="进度管理", seq=1,
                               status=2, plan_date=DUE)
    db.add(item)
    db.flush()
    headers = {"Authorization": "Bearer " + create_jwt(account.id)[0]}
    return db, headers, account, manager, project, item


def notice(db, account, item, kind="milestone_due", **changes):
    body = dict(user_id=account.id, channel="inapp", msg_type=kind, title="项目节点即将到期",
                content=f"节点「{item.node_name}」计划 {item.plan_date} 完成，剩余 2 天。",
                link="/projects/INBOX-ALERT-01", ref_type="milestone", ref_id=str(item.id),
                send_status=1, created_at=datetime(2026, 10, 20, 9, tzinfo=TZ))
    row = SysNotify(**(body | changes))
    db.add(row)
    db.flush()
    return row


def inbox(client, headers, **params):
    return data(client.get(INBOX, headers=headers, params=params))


def portal_unread(client, headers):
    cards = data(client.get("/api/v1/portal/cards", headers=headers))["cards"]
    todo = next(card for card in cards if card["key"] == "my_todo")
    return [row["text"] for row in todo["data"]["items"] if row.get("to", {}).get("path") == "/notifications"]


def test_collapse_before_unread_and_pagination_and_preserve_history(setup, client):
    db, headers, receiver, manager, _, item = setup
    unrelated = notice(db, receiver, item, "reminder", title="普通通知", ref_type=None, ref_id=None)
    previous = notice(db, receiver, item, created_at=datetime(2026, 10, 19, 8, tzinfo=TZ))
    latest = notice(db, receiver, item, content="**进度验收**\n节点「进度管理」计划 2026-10-22 完成，剩余 3 天。",
                    created_at=datetime(2026, 10, 19, 9, tzinfo=TZ))
    invalid = notice(db, receiver, item, ref_type=None)
    other = notice(db, manager, item)
    notice(db, receiver, item, channel="wecom_app")
    db.commit()

    page = inbox(client, headers, page_size=1)
    assert page["total"] == page["unread"] == 2
    assert [i["id"] for i in page["items"]] == [latest.id]
    message = page["items"][0]["content"]
    assert "2026-10-22" in message and "**" not in message and "剩余 3 天" not in message
    assert [i["id"] for i in inbox(client, headers, page_size=1, page=2)["items"]] == [unrelated.id]
    assert portal_unread(client, headers) == ["2 条未读通知"]

    data(client.post(INBOX + "/read", json={"ids": [latest.id, invalid.id]}, headers=headers))
    remaining = inbox(client, headers, unread=True)
    assert remaining["total"] == remaining["unread"] == 1
    assert [i["id"] for i in remaining["items"]] == [unrelated.id]
    assert portal_unread(client, headers) == ["1 条未读通知"]

    item.status, item.finish_date = 3, date(2026, 10, 20)
    db.commit()
    assert [i["id"] for i in inbox(client, headers)["items"]] == [unrelated.id]
    data(client.post(INBOX + "/read", json={}, headers=headers))
    assert inbox(client, headers)["unread"] == 0
    assert not portal_unread(client, headers)
    db.expire_all()
    assert db.get(SysNotify, latest.id).read_status
    for row in (previous, invalid, other):
        assert not db.get(SysNotify, row.id).read_status


@pytest.mark.parametrize("change", ["finished", "reassigned", "rescheduled", "paused", "removed", "closed", "overdue"])
def test_existing_session_rechecks_milestone_eligibility(setup, client, monkeypatch, change):
    db, headers, receiver, manager, project, item = setup
    old = notice(db, receiver, item)
    db.commit()
    assert inbox(client, headers)["unread"] == 1
    if change == "finished":
        item.status, item.finish_date = 3, date(2026, 10, 20)
    elif change == "reassigned":
        item.owner_id = manager.id
    elif change == "rescheduled":
        item.plan_date = date(2026, 10, 23)
    elif change == "paused":
        db.add(BizProjectFollowSetting(project_id=project.id, paused=True))
    elif change == "removed":
        db.delete(db.get(KeyProjectMember, (project.id, receiver.id)))
    elif change == "closed":
        project.status = 5
    elif change == "overdue":
        monkeypatch.setenv("FAKE_TODAY", "2026-10-23")
    db.commit()
    result = inbox(client, headers)
    assert result["unread"] == result["total"] == 0 and not result["items"]
    assert not portal_unread(client, headers)
    assert db.scalar(select(SysNotify.id).where(SysNotify.id == old.id)) == old.id


def test_delay_replaces_due_and_disappears_after_completion(setup, client):
    db, headers, receiver, _, _, item = setup
    notice(db, receiver, item)
    item.plan_date = date(2026, 10, 19)
    item.status, item.alert_flag = 4, True
    delay = notice(db, receiver, item, "milestone_delay", title="项目节点延期",
                   content="节点「进度管理」计划 2026-10-19 未完成，已延期 1 天并标红。")
    db.commit()
    assert [i["id"] for i in inbox(client, headers)["items"]] == [delay.id]
    item.status, item.finish_date = 3, date(2026, 10, 20)
    db.commit()
    assert inbox(client, headers)["total"] == 0
    assert not portal_unread(client, headers)


@pytest.mark.parametrize("all_projects", [False, True])
def test_portal_task_cards_exclude_inactive_nodes(setup, client, all_projects):
    db, headers, receiver, _, project, item = setup
    receiver.all_project_access = all_projects
    item.node_name = "验收进度"
    item.plan_date = date(2026, 10, 19)
    item.status = 4
    db.commit()

    def cards():
        result = data(client.get("/api/v1/portal/cards", headers=headers))
        rows = {card["key"]: card["data"] for card in result["cards"] if card["key"].startswith("pm_")}
        return len(rows["pm_my_nodes"]["rows"]), rows["pm_delayed"]["value"], rows["pm_acceptance"]["total"]

    assert cards() == (1, 1, 1)
    item.finish_date = date(2026, 10, 20)
    db.commit()
    assert cards() == (0, 0, 0)
    item.finish_date = None
    db.add(BizProjectFollowSetting(project_id=project.id, paused=True))
    db.commit()
    assert cards() == (0, 0, 0)


def test_template_placeholder_hidden_until_maintained(setup, client):
    db, headers, receiver, _, project, item = setup
    project.remark = "由已签合同台账批量建档，待核对"
    item.status = 1
    item.duty = "项目经理编制总进度计划，按周更新进度并上报偏差"
    notice(db, receiver, item)
    db.commit()

    def node_names():
        cards = data(client.get("/api/v1/portal/cards", headers=headers))["cards"]
        card = next(c for c in cards if c["key"] == "pm_my_nodes")
        return [r["node"] for r in card["data"]["rows"]]

    assert not node_names()
    assert inbox(client, headers)["unread"] == 0
    item.status = 2
    item.progress_note = "项目经理已核对计划日"
    db.commit()
    assert node_names() == ["进度管理"]


def test_starter_general_team_does_not_grant_project_ledger(setup, client):
    from app.core.permissions import STARTER_ROLE
    from app.models import SysUserPermission

    db, headers, receiver, _, project, item = setup
    receiver.roles = [role_by_code(db, STARTER_ROLE)]
    db.add(SysUserPermission(user_id=receiver.id, menus=["general_projects"], buttons=[], data_scope="self"))
    notice(db, receiver, item)
    db.commit()
    db.expire_all()
    assert not inbox(client, headers)["items"]
    project.in_general_workspace = True
    db.commit()
    assert inbox(client, headers)["total"] == 1


def test_removing_latest_notice_does_not_revive_older_duplicates(setup, client):
    from app.core.deps import build_principal
    from app.services import record_removals

    db, headers, receiver, _, _, item = setup
    earlier = notice(db, receiver, item)
    latest = notice(db, receiver, item)
    db.commit()
    assert [i["id"] for i in inbox(client, headers)["items"]] == [latest.id]
    record_removals.mark(db, build_principal(receiver), SysNotify.__tablename__, latest.id, name=latest.title)
    db.commit()
    assert inbox(client, headers)["total"] == 0
    assert not portal_unread(client, headers)
    assert db.get(SysNotify, earlier.id) is not None


def test_system_creation_requires_actual_schedule(setup, client):
    from app.models import BizMilestoneLog

    db, headers, receiver, _, project, item = setup
    item.status = 1
    db.add(BizMilestoneLog(action="create", source="system", operator_id=None, created_at=datetime(2026, 10, 19, tzinfo=TZ),
                           project_id=project.id, milestone_id=item.id))
    notice(db, receiver, item)
    db.commit()
    assert inbox(client, headers)["unread"] == 0
    assert not portal_unread(client, headers)
    cards = data(client.get("/api/v1/portal/cards", headers=headers))["cards"]
    assert not next(c for c in cards if c["key"] == "pm_my_nodes")["data"]["rows"]


def test_removed_milestone_is_not_exposed_through_inbox(setup, client):
    from app.core.deps import build_principal
    from app.services import record_removals

    db, headers, receiver, _, _, item = setup
    notice(db, receiver, item)
    db.commit()
    assert inbox(client, headers)["unread"] == 1
    record_removals.mark(db, build_principal(receiver), BizProjectMilestone.__tablename__, item.id, name=item.node_name)
    db.commit()
    assert not inbox(client, headers)["items"]
    assert not portal_unread(client, headers)
