"""流程节点扫描和企微重试共用排期、人员与有效状态，测试仅向本地桩投递。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.db import SessionLocal
from app.integration.wecom.base import SendResult
from app.jobs.market import project_milestone_scan
from app.jobs.registry import run_job
from app.models import (BizMilestoneLog, BizProject, BizProjectFollowSetting, BizProjectMilestone,
                        KeyProjectMember, KeyProjectTaskPlan, SysNotify, SysUser)
from app.services import milestone_notices as rules, notify_service, project_service as projects
from tests.test_admin_department_roles import isolated_db  # noqa: F401

DAY = date(2026, 12, 21)
DUE = DAY + timedelta(days=3)


@pytest.fixture
def deliveries(monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", str(DAY))
    sent = []

    def deliver(users, message):
        sent.extend((user, message) for user in users if user.startswith("scan-test-"))
        return SendResult(ok=True)

    monkeypatch.setattr(notify_service, "get_wecom", lambda: SimpleNamespace(send_app_message=deliver))
    return sent


@pytest.fixture
def case(isolated_db, deliveries):
    db = isolated_db
    owner = SysUser(wecom_userid="scan-test-owner", name="节点责任人")
    manager = SysUser(wecom_userid="scan-test-manager", name="项目经理")
    db.add_all([owner, manager])
    db.flush()
    project = BizProject(project_code="SCAN-MILESTONE", name="项目排期验收", business_line="AF",
                         owner_id=manager.id, customer_name="测试客户", status=2)
    db.add(project)
    db.flush()
    db.add(KeyProjectMember(project_id=project.id, user_id=owner.id))
    node = BizProjectMilestone(project_id=project.id, seq=1, node_name="现场验收",
                               owner_id=owner.id, plan_date=DUE, status=1)
    db.add(node)
    db.commit()
    return db, project, node, owner, manager


def notices(db, node, kind=rules.DUE, channel="wecom_app"):
    return db.scalars(select(SysNotify).where(SysNotify.ref_type == "milestone", SysNotify.ref_id == str(node.id),
                      SysNotify.msg_type == kind, SysNotify.channel == channel).order_by(SysNotify.id)).all()


def legacy(db, node, recipient, *, plan=DUE, kind=rules.DUE, sent=False):
    body = (f"**排期验收**\n节点「{node.node_name}」计划 {plan} 完成，剩余 3 天。" if kind == rules.DUE else
            f'**排期验收**\n<font color="warning">节点「{node.node_name}」计划 {plan} 未完成，已延期 1 天并标红。</font>')
    notice = SysNotify(user_id=recipient.id, channel="wecom_app", msg_type=kind, ref_type="milestone",
                       ref_id=str(node.id), title="节点提醒", content=body, link="/projects/SCAN-MILESTONE",
                       send_status=1 if sent else 2, retry_count=0 if sent else 1)
    db.add(notice)
    db.flush()
    return notice


def test_once_per_window_even_on_forced_rescan_and_distinct_delay(case, deliveries, monkeypatch):
    db, _, node, owner, manager = case
    for offset in (0, 0, 1, 2, 3, 4, 5):
        day = DAY + timedelta(days=offset)
        monkeypatch.setenv("FAKE_TODAY", str(day))
        run = run_job("project_milestone_scan", {"date": str(day)}, trigger="manual", db=db, force=True)
        assert run.status == "success", run.error_msg
    for channel in ("wecom_app", "inapp"):
        due = notices(db, node, channel=channel)
        assert len(due) == 1 and due[0].user_id == owner.id and rules.schedule(due[0]) == DUE
        delayed = notices(db, node, rules.DELAY, channel)
        assert sorted(n.user_id for n in delayed) == sorted([owner.id, manager.id])
        assert all(n.send_status == 1 for n in due + delayed)
    assert node.status == 4 and node.alert_flag
    assert len(deliveries) == 3
    for _, card in deliveries:
        assert card.msg_type == "textcard" and str(DUE) in card.content
        assert "**" not in card.content and "<font" not in card.content


def test_reschedule_reenters_window_and_reassignment_targets_new_owner(case, deliveries, monkeypatch):
    db, project, node, owner, manager = case
    project_milestone_scan(db, {})
    new_date = DUE + timedelta(days=2)
    projects.edit_milestone(db, project, node, {"plan_date": new_date}, manager.id)
    db.commit()
    project_milestone_scan(db, {})
    assert len(deliveries) == 1
    monkeypatch.setenv("FAKE_TODAY", str(DAY + timedelta(days=2)))
    project_milestone_scan(db, {})
    projects.edit_milestone(db, project, node, {"owner_id": manager.id}, manager.id)
    db.commit()
    project_milestone_scan(db, {})
    assert [(n.user_id, rules.schedule(n)) for n in notices(db, node)] == [
        (owner.id, DUE), (owner.id, new_date), (manager.id, new_date)]
    assert [who for who, _ in deliveries] == [owner.wecom_userid, owner.wecom_userid, manager.wecom_userid]


@pytest.mark.parametrize("change", ["completed", "finished_date", "closed", "deleted", "paused", "task_plan",
                                    "lost_member", "inactive", "no_workbench"])
def test_scan_and_retry_skip_invalid_targets(case, deliveries, change):
    db, project, node, owner, _ = case
    queued = legacy(db, node, owner)
    if change == "completed":
        node.status = 3
    elif change == "finished_date":
        node.finish_date = DAY  # 旧记录的状态和完成日期可能不一致
    elif change == "closed":
        project.status = 5
    elif change == "deleted":
        project.is_deleted = True
    elif change == "paused":
        db.add(BizProjectFollowSetting(project_id=project.id, paused=True))
    elif change == "task_plan":
        db.add(KeyProjectTaskPlan(milestone_id=node.id))
    elif change == "lost_member":
        db.delete(db.get(KeyProjectMember, (project.id, owner.id)))
    elif change == "inactive":
        owner.status = 2
    else:
        owner.workbench_enabled = False
    db.commit()
    notify_service.retry_failed(db)
    db.commit()
    assert queued.send_status == 2 and queued.retry_count == notify_service.MAX_RETRY
    # 改期后仍不应进入新队列，防止仅靠历史排期去重而掩盖扫描资格错误。
    node.plan_date = DAY + timedelta(days=1)
    db.commit()
    project_milestone_scan(db, {})
    assert not deliveries and not notices(db, node, channel="inapp")


@pytest.mark.parametrize("legacy_source", ["contract", "template", "new_system_log"])
def test_automatic_schedule_requires_individual_confirmation(case, deliveries, monkeypatch, legacy_source):
    db, _, _, _, manager = case
    imported = BizProject(project_code="IMPORT-PROVISIONAL", name="历史项目", customer_name="历史客户",
                          business_line="AF", owner_id=manager.id, status=2)
    db.add(imported)
    db.flush()
    # 原模板从 11 月 9 日开始，第 2 节点恰好在 12 月 24 日到期。
    monkeypatch.setenv("FAKE_TODAY", "2026-11-09")
    nodes = projects.ensure_nodes(db, imported)
    node = nodes[1]
    assert node.plan_date == DUE and node.node_name == "进度管理"
    if legacy_source == "new_system_log":
        imported.milestone_template = "standard"
        assert db.scalar(select(BizMilestoneLog.id).where(BizMilestoneLog.milestone_id == node.id,
                         BizMilestoneLog.action == "create", BizMilestoneLog.source == "system"))
    else:
        db.execute(delete(BizMilestoneLog).where(BizMilestoneLog.project_id == imported.id))
        if legacy_source == "contract":
            imported.remark = "由已签合同台账批量建档（历史记录）"
            node.duty = "早期模板中的旧职责"
    queued = legacy(db, node, manager)
    db.commit()
    monkeypatch.setenv("FAKE_TODAY", str(DAY))
    assert node.id in rules.provisional_ids(db, [imported])
    project_milestone_scan(db, {})
    notify_service.retry_failed(db)
    db.commit()
    assert queued.retry_count == notify_service.MAX_RETRY and not notices(db, node, channel="inapp")
    assert not notices(db, nodes[0], rules.DELAY) and nodes[0].status == 1
    # 只维护一条节点，其它补录节点仍然不应提醒。
    projects.edit_milestone(db, imported, node, {"plan_date": DAY + timedelta(days=2)}, manager.id)
    db.commit()
    project_milestone_scan(db, {})
    assert node.id not in rules.provisional_ids(db, [imported])
    assert len(notices(db, node, channel="inapp")) == 1
    assert len([card for recipient, card in deliveries if recipient == manager.wecom_userid]) == 1


@pytest.mark.parametrize("change", ["reschedule", "reassign", "expired", "already_sent", "duplicate"])
def test_old_queue_does_not_resend_stale_or_duplicate_cards(case, deliveries, change, monkeypatch):
    db, _, node, owner, manager = case
    first = legacy(db, node, owner)
    if change == "reschedule":
        node.plan_date = DUE - timedelta(days=1)
    elif change == "reassign":
        node.owner_id = manager.id
    elif change == "expired":
        monkeypatch.setenv("FAKE_TODAY", str(DUE + timedelta(days=1)))
    else:
        second = legacy(db, node, owner, sent=change == "already_sent")
    db.commit()
    notify_service.retry_failed(db)
    db.commit()
    if change == "duplicate":
        assert first.send_status == 1 and second.retry_count == notify_service.MAX_RETRY
        assert len(deliveries) == 1
        assert "剩余" not in deliveries[0][1].content and "**" not in deliveries[0][1].content
    else:
        assert first.send_status == 2 and first.retry_count == notify_service.MAX_RETRY
        assert not deliveries
    if change in ("already_sent", "duplicate"):
        project_milestone_scan(db, {})
        assert len(notices(db, node)) == 2


def test_legacy_delay_retry_uses_plain_text_and_excludes_old_schedule(case, deliveries):
    db, _, node, owner, manager = case
    node.status, node.plan_date = 4, DAY - timedelta(days=1)
    pending = legacy(db, node, manager, kind=rules.DELAY, plan=node.plan_date)
    outdated = legacy(db, node, owner, kind=rules.DELAY, plan=node.plan_date - timedelta(days=1))
    db.commit()
    notify_service.retry_failed(db)
    db.commit()
    assert pending.send_status == 1 and outdated.retry_count == notify_service.MAX_RETRY
    assert len(deliveries) == 1 and deliveries[0][0] == manager.wecom_userid
    card = deliveries[0][1]
    assert "<font" not in card.content and "**" not in card.content and "1 天" not in card.content


def test_failed_delivery_retries_same_row_instead_of_creating_a_new_one(case, deliveries, monkeypatch):
    db, _, node, owner, _ = case
    with monkeypatch.context() as patch:
        failing = SimpleNamespace(send_app_message=lambda *_: SendResult(ok=False, error="模拟发送失败"))
        patch.setattr(notify_service, "get_wecom", lambda: failing)
        project_milestone_scan(db, {})
    queued, = notices(db, node)
    assert queued.send_status == 2 and queued.retry_count == 1
    monkeypatch.setenv("FAKE_TODAY", str(DAY + timedelta(days=1)))
    project_milestone_scan(db, {})
    assert not deliveries
    notify_service.retry_failed(db)
    db.commit()
    assert [(n.id, n.send_status) for n in notices(db, node)] == [(queued.id, 1)]
    assert len(notices(db, node, channel="inapp")) == 1
    assert [who for who, _ in deliveries] == [owner.wecom_userid]


def test_concurrent_scans_lock_the_same_milestone(db, deliveries, monkeypatch):
    # 两条独立连接才能验证跨进程锁。只让本用例的节点参与扫描，避免影响其它测试数据。
    project = BizProject(name="并发扫描", project_code="PAR-" + uuid4().hex[:10], customer_name="测试客户",
                         business_line="AF", owner_id=db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "xuhao")),
                         status=2)
    db.add(project)
    db.flush()
    node = BizProjectMilestone(project_id=project.id, owner_id=project.owner_id, seq=1, node_name="试运行",
                               plan_date=DUE, status=2)
    db.add(node)
    db.commit()
    ident = node.id
    original = rules.actionable_clause
    monkeypatch.setattr(rules, "actionable_clause", lambda: original() & (BizProjectMilestone.id == ident))
    barrier = Barrier(2)

    def run(_):
        with SessionLocal() as worker:
            barrier.wait(timeout=10)
            project_milestone_scan(worker, {})

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, range(2)))
        assert len(notices(db, node)) == 1 and len(notices(db, node, channel="inapp")) == 1
        assert notices(db, node)[0].send_status == 1
    finally:
        db.rollback()
        db.execute(delete(SysNotify).where(SysNotify.ref_type == "milestone", SysNotify.ref_id == str(ident)))
        db.delete(project)
        db.commit()
