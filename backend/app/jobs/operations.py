"""运营任务反馈、待回复要求和定期报告。"""
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.timeutil import now, today
from app.jobs.registry import data_sync_job, job
from app.models import OpsProject, OpsTask, OpsTaskDiscussion, SysNotify, SysUser
from app.services import notify_service, operations_service as ops
from app.services.operations_policy import archived
from app.services import operations_policy as policy
from app.services import operations_scope as scope


FEEDBACK_CRON = {"day_of_week": "tue,fri", "hour": 10, "minute": 0}
FEEDBACK_SCHEDULE = "每周二、周五 10:00（北京时间）"


@data_sync_job("sports_after_sales_sync", "体育综合售后处理登记企微同步", 27)
def sync_sports_after_sales(db, params):
    from app.services import sports_after_sales

    return sports_after_sales.sync(db)


def _deliver(db, notices):
    pending_ids = [n.id for n in notices if n.channel == "wecom_app"]
    db.commit()
    if pending_ids:
        db.expire_all()
        notify_service.deliver_pending(db, pending_ids)
        db.commit()
    sent = len(notices) - len(pending_ids)
    return {"rows": sent, "message": f"已生成 {sent} 条站内提醒、{len(pending_ids)} 条企业微信通知"}


@job("operations_task_reminder", "运营项目任务反馈提醒", FEEDBACK_CRON, FEEDBACK_SCHEDULE,
     idempotency=lambda _: f"operations_task_reminder:{today()}:10")
def operations_task_reminder(db, params):
    notices = []
    day = today()
    tasks = db.execute(select(OpsTask, OpsProject).join(OpsProject, OpsProject.id == OpsTask.project_id).where(
        OpsProject.status == "active", OpsTask.status != "done", OpsTask.approval_status == "approved", ~archived()))
    for task, project in tasks:
        owner = task.owner
        if not owner or owner.status != 1 or owner.is_deleted:
            continue
        p = build_principal(owner)
        if not ops.can_feedback(db, p, project, task) or not db.scalar(select(OpsTask.id).where(
                OpsTask.id == task.id, policy.task_access(p, team_only=True))):
            continue
        reference = f"{task.id}:{day}:10"
        if db.scalar(select(SysNotify.id).where(SysNotify.ref_type == "ops_task_reminder", SysNotify.ref_id == reference,
                                               SysNotify.user_id == owner.id).limit(1)):
            continue
        notices.extend(notify_service.send(db, [owner], "operations_reminder", "运营项目任务反馈提醒",
            f"{project.name} · {task.title}仍未完成，请打开任务填写反馈。",
            link=f"/operations/{project.id}?task={task.id}", ref_type="ops_task_reminder", ref_id=reference,
            wecom=scope.controls(db, project.id)["wecom_reminders"], defer=True,
            wecom_content="你负责的运营项目任务仍未完成，请打开工作台填写反馈。"))
    return _deliver(db, notices)


@job("operations_discussion_reminder", "运营任务待回复要求提醒", {"hour": "9,15", "minute": 0}, "每日 09:00、15:00")
def operations_discussion_reminder(db, params):
    day = today()
    notices = []
    projects = db.scalars(select(OpsProject).where(OpsProject.status == "active")).all()
    for project in projects:
        wecom = scope.controls(db, project.id)["wecom_reminders"]
        requests = db.scalars(select(OpsTaskDiscussion).join(OpsTask, OpsTask.id == OpsTaskDiscussion.task_id).where(
            OpsTask.project_id == project.id, OpsTask.status != "done", ~archived(), OpsTask.approval_status == "approved",
            OpsTaskDiscussion.kind == "request", OpsTaskDiscussion.resolved_at.is_(None))).all()
        for request in requests:
            recipient = db.get(SysUser, request.recipient_id)
            if not recipient or recipient.status != 1 or recipient.is_deleted:
                continue
            principal = build_principal(recipient)
            if not principal.has_menu("operations") or not db.scalar(select(OpsTask.id).where(
                    OpsTask.id == request.task_id, policy.task_access(principal, team_only=True))):
                continue
            reference = f"{request.id}:{day}"
            if db.scalar(select(SysNotify.id).where(SysNotify.ref_type == "ops_request_reminder", SysNotify.ref_id == reference,
                                                   SysNotify.user_id == recipient.id)):
                continue
            notices.extend(notify_service.send(db, [recipient], "operations_request", "还有一条任务要求待回复",
                "请打开原任务查看要求并回复。已读通知不会结束待回复事项。",
                link=f"/operations/{project.id}?task={request.task_id}", ref_type="ops_request_reminder", ref_id=reference,
                wecom=wecom, defer=True,
                wecom_content="你有一条运营任务要求待回复，请打开工作台查看。"))
    return _deliver(db, notices)


@job("task_feedback_deadline_reminders", "项目任务逾期未反馈提醒", {"minute": "*/5"}, "每 5 分钟")
def task_feedback_deadline_reminders(db, params):
    from app.services import key_projects, operations_notifications

    at = now()
    notices = operations_notifications.scan_feedback_deadlines(db, at) + key_projects.scan_feedback_deadlines(db, at)
    pending = [notice.id for notice in notices if notice.channel == "wecom_app"]
    db.commit()
    if pending:
        db.expire_all()
        notify_service.deliver_pending(db, pending)
        db.commit()
    sent = len(notices) - len(pending)
    return {"rows": sent, "message": f"已生成 {sent} 条逾期未反馈提醒、{len(pending)} 条企业微信通知"}


def generate_period_reports(db, mode):
    from app.models import OpsDigestPreference, OpsDigestSnapshot
    from app.services import operations_reports as reports
    from app.core.timeutil import last_week, prev_month
    period = last_week() if mode == "week" else prev_month(today().strftime("%Y-%m"))
    count = 0
    for project in db.scalars(select(OpsProject).where(OpsProject.status == "active")):
        setting = db.get(OpsDigestPreference, project.id)
        if setting and not (setting.weekly if mode == "week" else setting.monthly):
            continue
        owner = db.get(SysUser, project.owner_id)
        if not owner or owner.status != 1 or owner.is_deleted or not build_principal(owner).has_menu("operations"):
            continue
        users = {m["user_id"] for m in ops.members(db, project) if m["active"] and m["role"] != "viewer"}
        control = scope.controls(db, project.id)
        if control["report_audience"] == "selected":
            users &= set(control["report_user_ids"])
        for user_id, mine in [(owner.id, False), *[(uid, True) for uid in sorted(users)]]:
            user = db.get(SysUser, user_id)
            if not user or user.status != 1 or user.is_deleted:
                continue
            principal = build_principal(user)
            if not principal.has_menu("operations") or not scope.can(db, principal, project, "reports"):
                continue
            audience = "personal" if mine else "project"
            exists = db.scalar(select(OpsDigestSnapshot.id).where(OpsDigestSnapshot.project_id == project.id,
                OpsDigestSnapshot.owner_id == user_id, OpsDigestSnapshot.audience == audience,
                OpsDigestSnapshot.mode == mode, OpsDigestSnapshot.period == period))
            if exists:
                continue
            report = reports.generate(db, principal, project.id, mode, period, mine, automatic=True)
            notify_service.send(db, [user], "operations_digest", "运营工作总结已生成", f"{period} 的工作总结已保存，可查看原任务依据。",
                link=f"/operations/{project.id}?digest={report.id}", ref_type="ops_digest", ref_id=str(report.id), wecom=False)
            count += 1
    db.commit()
    return {"rows": count, "message": f"已生成 {count} 份 {period} 文字总结；重复运行保留已有版本"}


@job("operations_weekly_digest", "运营个人与项目周报", {"day_of_week": "mon", "hour": 8, "minute": 15}, "每周一 08:15")
def weekly_digest(db, params):
    return generate_period_reports(db, "week")


@job("operations_monthly_digest", "运营个人与项目月报", {"day": 1, "hour": 8, "minute": 20}, "每月 1 日 08:20")
def monthly_digest(db, params):
    return generate_period_reports(db, "month")

@data_sync_job("operations_daily_income_sync", "运营项目日收入企微同步", 22)
def sync_daily_income(db, params):
    from app.services import operations_daily_income

    return operations_daily_income.scheduled(db)


@job("operations_daily_income_retry", "日收入同步重试", {"minute": "*/5"}, "每 5 分钟检查待重试的日收入同步",
     automatic_sync=True)
def retry_daily_income(db, params):
    from app.services import operations_daily_income

    return operations_daily_income.scheduled(db, retry=True)
