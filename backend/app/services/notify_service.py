"""消息通知中心（FR-12）：企微应用消息 + 站内通知，发送记录入 sys_notify，失败重试 3 次。"""
import logging
from collections.abc import Iterable
from datetime import timedelta
from hashlib import sha256

from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.timeutil import utcnow
from app.integration.wecom import get_wecom
from app.integration.wecom.base import MessageDto
from app.models import RptReport, SysNotify, SysRole, SysUser, SysUserRole

log = logging.getLogger("notify")
MAX_RETRY = 3


def _abs(link: str | None) -> str | None:
    if link and link.startswith("/"):
        return settings.public_base_url.rstrip("/") + link
    return link


def send(db: Session, users: Iterable[SysUser], msg_type: str, title: str, content: str, *, link: str | None = None,
         ref_type: str | None = None, ref_id: str | None = None, wecom: bool = True, md: bool = True,
         defer: bool = False, wecom_content: str | None = None) -> list[SysNotify]:
    """对每个用户写一条站内通知；wecom=True 时同时推企微（每人一条 wecom_app 记录，便于逐条追踪状态）。"""
    users = [u for u in users if u and u.status == 1 and not u.is_deleted and u.workbench_enabled]
    rows: list[SysNotify] = []
    for u in users:
        rows.append(SysNotify(user_id=u.id, channel="inapp", msg_type=msg_type, title=title, content=content,
                              link=link, ref_type=ref_type, ref_id=ref_id, send_status=1, sent_at=utcnow()))
        if wecom:
            rows.append(SysNotify(user_id=u.id, channel="wecom_app", msg_type=msg_type, title=title, content=wecom_content if wecom_content is not None else content,
                                  link=link, ref_type=ref_type, ref_id=ref_id, send_status=0))
    db.add_all(rows)
    db.flush()
    pending = [r for r in rows if r.channel == "wecom_app"]
    if pending and not defer:
        _deliver(db, pending, "markdown" if md else "textcard")
    return rows


def _deliver(db: Session, rows: list[SysNotify], msg_type: str = "markdown") -> None:
    by_user = {u.id: u for u in db.scalars(select(SysUser).where(SysUser.id.in_({r.user_id for r in rows})))}
    allowed = []
    for row in rows:
        user = by_user.get(row.user_id)
        if row.msg_type == "job_failed":
            # Revalidate stale queued recipients. Previously queued network errors must not repeat.
            if (not user or not build_principal(user).is_admin or
                    "暂时无法核实企业微信连接" in row.content or row.ref_id == "wecom:unavailable"):
                row.send_status, row.retry_count = 2, MAX_RETRY
                row.error_msg = "连接告警已合并或接收人权限发生变化"
                continue
        if user and user.status == 1 and not user.is_deleted and user.workbench_enabled:
            allowed.append(row)
        else:
            row.send_status, row.error_msg, row.retry_count = 2, "账号未获工作台使用权限或已停用", MAX_RETRY
    rows = allowed
    if settings.source_mode("wecom") == "live":
        allowed = []
        for r in rows:
            user = by_user.get(r.user_id)
            marker = (user.preferences or {}).get("company_directory", {}) if user else {}
            if user and user.status == 1 and not user.is_deleted and isinstance(marker, dict) and marker.get("corp_id") == settings.wecom_corp_id:
                allowed.append(r)
            else:
                r.send_status, r.error_msg, r.retry_count = 2, "未绑定公司通讯录的账号不发送企业微信消息", MAX_RETRY
        rows = allowed
        if not rows:
            db.flush()
            return
    from app.services.operations_notifications import TYPES as OPS_TYPES, eligible as ops_eligible
    from app.services.collection_followups import NOTICE_TYPES as COLLECTION_TYPES, eligible_notice as collection_eligible
    from app.services.collection_reminders import NOTICE as REMINDER_TYPE, OWNER_NOTICE, PAYMENT_NOTICE, eligible as reminder_eligible
    from app.services import key_projects, milestone_notices, vehicle_notices
    from app.services.market_service import TEAM_SCOPED_REPORT_TYPES, can_read_project_report
    from app.services.task_feedback_deadlines import KEY_OVERDUE, PROJECT_OVERDUE
    project_checks = {
        key_projects.NOTICE: key_projects.eligible_notice,
        key_projects.GENERAL_NOTICE: key_projects.eligible_notice,
        key_projects.ASSIGNMENT_NOTICE: key_projects.eligible_assignment,
        key_projects.GENERAL_ASSIGNMENT_NOTICE: key_projects.eligible_assignment,
        key_projects.TASK_ASSIGNMENT_NOTICE: key_projects.eligible_task_assignment,
        key_projects.GENERAL_TASK_ASSIGNMENT_NOTICE: key_projects.eligible_task_assignment,
        key_projects.TEAM_NOTICE: key_projects.eligible_team_notice,
        KEY_OVERDUE: key_projects.eligible_feedback_deadline,
        PROJECT_OVERDUE: key_projects.eligible_feedback_deadline,
        "milestone_due": key_projects.eligible_workflow_notice,
        "milestone_delay": key_projects.eligible_workflow_notice,
        "project_weekly": key_projects.eligible_workflow_notice,
    }
    pending_rows = []
    monthly_recipients = {}
    for r in rows:
        if r.ref_type == "submission" and (r.ref_id or "").startswith("monthly:"):
            # 重试也按最新名单复核，已补交的个人不再催交。
            from app.services import submission_service as submissions
            period = r.ref_id.split(":", 1)[1]
            if period not in monthly_recipients:
                roster = submissions.monthly_roster(db)
                submitted = submissions._submitted(db, "monthly", [period]).get(period, {})
                monthly_recipients[period] = roster, submitted
            roster, submitted = monthly_recipients[period]
            if ((roster is not None and by_user[r.user_id].wecom_userid not in roster)
                    or (r.title.startswith("月报提交提醒") and r.user_id in submitted)):
                r.send_status, r.error_msg, r.retry_count = 2, "月报已提交或接收人已不在指定名单", MAX_RETRY
                continue
        if r.ref_type == vehicle_notices.REF or r.msg_type == vehicle_notices.NOTICE:
            if not vehicle_notices.eligible(db, r):
                r.send_status, r.error_msg, r.retry_count = 2, "车辆提醒已失效或接收人已无权限", MAX_RETRY
                continue
        if r.ref_type in ("hr_alert", "hr_monthly"):
            from app.services import hr_service
            if not hr_service.eligible_notice(build_principal(by_user[r.user_id]), r.ref_type):
                r.send_status, r.error_msg, r.retry_count = 2, "人事资料已不可见", MAX_RETRY
                continue
        if r.ref_type == "import_batch":
            from app.services import kb_privacy
            if not kb_privacy.eligible_import_notice(db, build_principal(by_user[r.user_id]), r.ref_id):
                r.send_status, r.error_msg, r.retry_count = 2, "资料已不可见", MAX_RETRY
                continue
        if r.ref_type == "kb_share":
            from app.services import kb_sharing
            if not kb_sharing.eligible_notice(db, build_principal(by_user[r.user_id]), r.ref_id):
                r.send_status, r.error_msg, r.retry_count = 2, "申请状态或处理权限已变化", MAX_RETRY
                continue
        if r.ref_type == "kb_document":
            from app.services import kb_service
            if not kb_service.eligible_notice(db, build_principal(by_user[r.user_id]), r.ref_id):
                r.send_status, r.error_msg, r.retry_count = 2, "知识文档已不可见", MAX_RETRY
                continue
        if r.ref_type == "morning_report":
            r.send_status, r.error_msg, r.retry_count = 2, "旧版晨报未按项目团队授权", MAX_RETRY
            continue
        if r.ref_type == "rpt_report":
            report = db.get(RptReport, int(r.ref_id)) if (r.ref_id or "").isdigit() else None
            if not report or (report.report_type in TEAM_SCOPED_REPORT_TYPES and
                              not can_read_project_report(db, build_principal(by_user[r.user_id]), report, team_only=True)):
                r.send_status, r.error_msg, r.retry_count = 2, "已无权查看项目报告", MAX_RETRY
                continue
        if r.msg_type in project_checks and not project_checks[r.msg_type](db, r):
            r.send_status, r.error_msg, r.retry_count = 2, "项目、负责人或节点状态已变化", MAX_RETRY
            continue
        if r.msg_type in (REMINDER_TYPE, PAYMENT_NOTICE, OWNER_NOTICE) and not reminder_eligible(db, r):
            r.send_status, r.error_msg, r.retry_count = 2, "回款节点、负责人或权限已变化", MAX_RETRY
        else:
            pending_rows.append(r)
    rows = pending_rows
    if not rows:
        db.flush()
        return
    if any(r.msg_type in OPS_TYPES for r in rows):
        allowed = []
        for r in rows:
            if r.msg_type in OPS_TYPES:
                u = by_user.get(r.user_id)
                can_receive = u and u.status == 1 and not u.is_deleted and ops_eligible(db, build_principal(u), r)
                if not can_receive:
                    r.send_status, r.error_msg, r.retry_count = 2, "事项状态、负责人、权限或项目提醒设置已变更", MAX_RETRY
                    continue
            allowed.append(r)
        rows = allowed
        if not rows:
            db.flush()
            return
    if any(r.msg_type in COLLECTION_TYPES for r in rows):
        allowed = []
        for r in rows:
            if r.msg_type in COLLECTION_TYPES and not collection_eligible(db, r):
                r.send_status, r.error_msg, r.retry_count = 2, '回款跟进已处理或接收人不匹配', MAX_RETRY
                continue
            allowed.append(r)
        rows = allowed
        if not rows:
            db.flush()
            return
    from app.services.record_followups import NOTICE as RECORD_FOLLOWUP, eligible_notice as record_followup_eligible
    from app.services import hikvision_monitor

    allowed = []
    for r in rows:
        if r.msg_type == hikvision_monitor.NOTICE and not hikvision_monitor.eligible_notice(db, by_user.get(r.user_id), r):
            r.send_status, r.error_msg, r.retry_count = 2, "巡检参与人或工作台权限已变化", MAX_RETRY
            continue
        if r.msg_type == RECORD_FOLLOWUP and not record_followup_eligible(db, build_principal(by_user[r.user_id]), r):
            r.send_status, r.error_msg, r.retry_count = 2, "留言接收人或记录访问权限已变化", MAX_RETRY
            continue
        allowed.append(r)
    rows = allowed
    if not rows:
        db.flush()
        return
    # 同一内容批量发送（企微 touser 支持 | 分隔，最多 1000 人）
    groups: dict[tuple, list[SysNotify]] = {}
    card_types = OPS_TYPES | COLLECTION_TYPES | set(project_checks) | {
        REMINDER_TYPE, OWNER_NOTICE, vehicle_notices.NOTICE, hikvision_monitor.NOTICE,
    }
    for r in rows:
        # 带业务入口的提醒在首次投递和重试中使用同一格式。
        delivery_type = "textcard" if (r.msg_type in card_types or r.msg_type == RECORD_FOLLOWUP) and r.link else msg_type
        content = milestone_notices.display_content(r) if r.msg_type in milestone_notices.TYPES else r.content
        groups.setdefault((delivery_type, r.title, content, r.link), []).append(r)
    try:
        provider = get_wecom()
    except Exception as exc:  # noqa: BLE001  凭证未配置等
        for r in rows:
            r.send_status, r.error_msg, r.retry_count = 2, str(exc)[:500], r.retry_count + 1
        return
    for (delivery_type, title, content, link), grp in groups.items():
        ids = [by_user[r.user_id].wecom_userid for r in grp]
        err = ""
        try:
            res = provider.send_app_message(ids, MessageDto(delivery_type, title, content, _abs(link)))
        except Exception as exc:  # noqa: BLE001
            res = None
            err = str(exc)
        for r in grp:
            delivered = bool(res and res.ok and by_user[r.user_id].wecom_userid not in res.invalid_users)
            r.retry_count += 0 if delivered else 1
            if delivered:
                r.send_status, r.sent_at, r.error_msg = 1, utcnow(), None
            else:
                r.send_status = 2
                r.error_msg = (res.error if res else err) or "invalid user"
    db.flush()


def _deliver_queue(db: Session, *conditions) -> int:
    rows = db.scalars(select(SysNotify).where(SysNotify.channel == "wecom_app", SysNotify.retry_count < MAX_RETRY,
        *conditions).order_by(SysNotify.id).limit(500).with_for_update(skip_locked=True)).all()
    if rows:
        _deliver(db, list(rows))
    return len(rows)


def deliver_pending(db: Session, ids: list[int]) -> int:
    """Try newly committed notifications without racing the periodic retry worker."""
    return _deliver_queue(db, SysNotify.id.in_(ids), SysNotify.send_status == 0) if ids else 0


def deliver_committed(ids: list[int]) -> None:
    """Give newly committed messages an immediate attempt; the retry worker handles failures."""
    try:
        with SessionLocal() as db:
            deliver_pending(db, ids)
            db.commit()
    except Exception:
        log.exception("Could not deliver committed notifications")


def retry_failed(db: Session) -> int:
    return _deliver_queue(db, SysNotify.send_status.in_([0, 2]))


def delivery_status(db, records, *, user_id=None):
    q = select(SysNotify, SysUser.name).join(SysUser, SysUser.id == SysNotify.user_id).where(SysNotify.channel == "wecom_app", records)
    if user_id is not None:
        q = q.where(SysNotify.user_id == user_id)
    labels = {0: "等待发送", 1: "企微已受理", 2: "投递失败/已停止"}
    return [{"id": n.id, "recipient": name, "title": n.title, "status": labels.get(n.send_status),
             "sent_at": n.sent_at, "retry_count": n.retry_count, "error": n.error_msg}
            for n, name in db.execute(q.order_by(SysNotify.id.desc()).limit(20))]


def users_by_roles(db: Session, role_codes: Iterable[str]) -> list[SysUser]:
    return list(db.scalars(select(SysUser).join(SysUserRole, SysUserRole.user_id == SysUser.id)
                           .join(SysRole, SysRole.id == SysUserRole.role_id)
                           .where(SysRole.role_code.in_(list(role_codes)), SysUser.status == 1).distinct()))


def users_by_userids(db: Session, userids: Iterable[str]) -> list[SysUser]:
    return list(db.scalars(select(SysUser).where(SysUser.wecom_userid.in_(list(userids)))))


def alert_admins(db: Session, title: str, content: str, *, binding_state=None, manual=False) -> None:
    """Coalesce related failures across workers. Each run still has its own complete SyncJobLog."""
    transient = binding_state == "unavailable" or "暂时无法核实企业微信连接" in content
    if transient:
        incident = "wecom:unavailable"
        title = "企业微信同步暂缓"
        content = "连接核验暂未完成，已保留原绑定和上次数据。系统会再次核验，受影响的任务可在运行记录中查看。"
    elif binding_state in {"expired", "identity_mismatch", "identity_unverified", "directory_unavailable"}:
        incident = "wecom:" + binding_state
        title = "企业微信同步需要核对"
        content = "请检查同步来源的授权与企业身份，系统不会使用其他账号代替。"
    else:
        incident = "job:" + sha256(title.encode()).hexdigest()[:40]
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:incident))"), {"incident": incident})
    recipients = {u.id:u for u in users_by_roles(db, ["ADMIN-01"]) if build_principal(u).is_admin}
    # A manual run already has a result on the jobs page. It cannot silence a later scheduled alert.
    if not recipients or manual:
        return
    recent = db.scalars(select(SysNotify).where(
        SysNotify.user_id.in_(recipients), SysNotify.msg_type == "job_failed", SysNotify.channel == "inapp",
        or_(SysNotify.ref_id == incident, SysNotify.content.contains("暂时无法核实企业微信连接") if transient else False),
        SysNotify.created_at >= utcnow() - timedelta(hours=6 if transient else 2),
    ).order_by(SysNotify.id.desc()))
    for entry in recent:
        if recipients.pop(entry.user_id, None) is not None and transient:
            entry.title, entry.content = title, content
            entry.ref_type, entry.ref_id = "sync_incident", incident
    if recipients:
        send(db, recipients.values(), "job_failed", title, content, link="/admin?tab=jobs",
             ref_type="sync_incident", ref_id=incident, wecom=not transient)
    db.flush()
