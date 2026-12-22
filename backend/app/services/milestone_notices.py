"""流程节点的排期来源、接收人和有效期。扫描、投递和站内列表共用。"""
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import String, and_, cast, exists, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB

from app.core.deps import build_principal
from app.core.timeutil import today
from app.models import (BizMilestoneLog as Log, BizProject as Project, BizProjectFollowSetting as Setting,
                        BizProjectMilestone as Node, KeyProjectTaskPlan as Plan, SysDict, SysNotify, SysUser)

DUE = "milestone_due"
DELAY = "milestone_delay"
TYPES = (DUE, DELAY)
LEAD_DAYS = 3


def has_task_plan():
    return exists().where(Plan.milestone_id == Node.id).correlate(Node)


def provisional_clause():
    """仅系统补排且尚未人工维护的节点。历史补排没有日志，按原建档标记或模板内容识别。"""
    auto = exists().where(Log.milestone_id == Node.id, Log.source == "system",
                          Log.action == "create").correlate(Node)
    manual = exists().where(Log.milestone_id == Node.id, Log.source != "system",
                            Log.action.in_(("create", "update", "complete"))).correlate(Node)
    template = exists().where(
        SysDict.dict_type == "milestone_template",
        cast(SysDict.dict_value, JSONB).contains(func.jsonb_build_array(
            func.jsonb_build_object("node", Node.node_name, "duty", Node.duty)))).correlate(Node)
    legacy = and_(Project.milestone_template.is_(None), Node.duty.is_not(None),
                  or_(func.coalesce(Project.remark, "").startswith("由已签合同台账批量建档"), template))
    return and_(or_(auto, legacy), ~manual, ~has_task_plan(), Node.status.in_((1, 4)),
                Node.finish_date.is_(None), func.coalesce(Node.progress_note, "") == "")


def provisional_ids(db, projects):
    ids = [project.id for project in projects if project.id]
    if not ids:
        return set()
    return set(db.scalars(select(Node.id).join(Project, Project.id == Node.project_id)
                          .where(Project.id.in_(ids), provisional_clause())))


def actionable_clause():
    paused = exists().where(Setting.project_id == Project.id, Setting.paused.is_(True)).correlate(Project)
    return and_(Project.is_deleted.is_(False), Project.status != 5, ~paused,
                Node.status.in_((1, 2, 4)), Node.finish_date.is_(None), ~provisional_clause())


def workflow_clause():
    # 任务计划的反馈提醒由独立队列负责，不能叠加标准流程节点通知。
    return and_(actionable_clause(), Project.status.in_((2, 3, 4)), Project.is_key.is_(False),
                ~has_task_plan(), Node.plan_date.is_not(None))


def schedule(notice):
    """新消息从链接读取排期，老消息只认明确的节点计划日期。"""
    try:
        params = parse_qs(urlsplit(notice.link or "").query)
        if "plan_date" in params:
            return date.fromisoformat(params["plan_date"][0])
        match = re.search(r"节点「[^\n]*?」计划\s*(\d{4}-\d{2}-\d{2})\s*(?:未)?完成", notice.content or "")
        return date.fromisoformat(match[1]) if match else None
    except (ValueError, IndexError):
        return None


def display_content(notice):
    text = notice.content
    if notice.msg_type not in TYPES or notice.ref_type != "milestone":
        return text
    text = text.replace("**", "").replace('<font color="warning">', "").replace("</font>", "")
    return re.sub(r"，(?:剩余\s*\d+ 天|已延期\s*\d+ 天并标红)", "", text)


def _current(notice, plan, status, owner, manager, day):
    if schedule(notice) != plan:
        return False
    if notice.msg_type == DUE:
        return (notice.user_id == owner and status in (1, 2)
                and day <= plan <= day + timedelta(days=LEAD_DAYS))
    return (notice.msg_type == DELAY and notice.user_id in (owner, manager)
            and status == 4 and plan < day)


def _active_query():
    return select(Node, Project).join(Project, Project.id == Node.project_id).where(workflow_clause())


def visible_ids(db, p):
    """仅保留本人仍有权处理的最新一条。先去重再做未读计数和分页。"""
    from app.services import key_projects
    if not p.workbench_enabled or p.user.status != 1 or p.user.is_deleted:
        return set()
    # 已移除的最新通知也要参加去重，避免露出更早的重复项。最终的列表仍由 ORM 隐藏它。
    from app.models import BusinessRecordDeletion as Deleted
    deleted_node = exists().where(Deleted.resource == Node.__tablename__,
                                  Deleted.record_key == cast(Node.id, String)).correlate(Node)
    q = (select(SysNotify, Node.plan_date, Node.status, Node.owner_id, Project.owner_id)
         .execution_options(include_removed_records=True)
         .where(~deleted_node)
         .select_from(SysNotify).join(Node, cast(Node.id, String) == SysNotify.ref_id)
         .join(Project, Project.id == Node.project_id)
         .where(SysNotify.channel == "inapp", SysNotify.user_id == p.id, SysNotify.ref_type == "milestone",
                SysNotify.msg_type.in_(TYPES), workflow_clause(), key_projects.membership_scope(p, is_key=False))
         .order_by(SysNotify.id.desc()))
    if p.starter_access and not p.has_menu("projects"):
        q = q.where(Project.in_general_workspace.is_(True), p.has_menu("general_projects"))
    current = {}
    day = today()
    for notice, plan, status, owner, manager in db.execute(q):
        if _current(notice, plan, status, owner, manager, day):
            current.setdefault((notice.ref_id, notice.msg_type), notice.id)
    return set(current.values())


def eligible(db, notice):
    """投递和失败重试均重新读取实际节点，不使用排队时的旧状态。"""
    from app.services import key_projects
    if notice.ref_type != "milestone" or not re.fullmatch(r"[0-9]{1,18}", notice.ref_id or ""):
        return False
    match = db.execute(_active_query().where(Node.id == int(notice.ref_id))
                       .execution_options(populate_existing=True)).first()
    if not match:
        return False
    item, row = match
    user = db.get(SysUser, notice.user_id, populate_existing=True)
    if (not user or user.status != 1 or user.is_deleted or not key_projects.is_member(db, build_principal(user), row)
            or not _current(notice, item.plan_date, item.status, item.owner_id, row.owner_id, today())):
        return False
    # 兼容升级前已重复入队的消息：有成功投递或更早的有效队列项时不再推送。
    if notice.id is None:
        return True
    from app.services.notify_service import MAX_RETRY
    other = select(SysNotify).execution_options(include_removed_records=True).where(
        SysNotify.channel == "wecom_app", SysNotify.ref_type == "milestone", SysNotify.ref_id == notice.ref_id,
        SysNotify.msg_type == notice.msg_type, SysNotify.user_id == notice.user_id, SysNotify.id != notice.id,
        or_(SysNotify.send_status == 1,
            and_(SysNotify.id < notice.id, SysNotify.retry_count < MAX_RETRY)))
    return not any(schedule(r) == item.plan_date for r in db.scalars(other))
