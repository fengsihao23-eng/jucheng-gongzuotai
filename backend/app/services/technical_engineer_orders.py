"""Monthly project tasks for the configured technical engineers."""
from datetime import datetime, time
from typing import Literal

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.deps import Principal
from app.core.response import forbidden, not_found, page_data
from app.core.timeutil import TZ, month_of, month_range, today
from app.models import (BizProject, BizProjectFeedback, BizProjectMilestone, KeyProjectTaskUpdate, MILESTONE_STATUS,
                        OpsProject, OpsTask, OpsTaskUpdate, SysDepartment, SysUser)
from app.services import dict_service, key_projects, operations_policy
from app.services.operations_service import STATUS_LABELS
from app.services.technical_orders import can_view_team, lead_userid

ROSTER_TYPE = "technical_orders"
ROSTER_KEY = "engineer_roster"
TaskSource = Literal["operations", "key", "general"]


def _require_view(p: Principal):
    if not (can_view_team(p) or p.can("technical_orders:department")):
        raise forbidden("需要技术部工单汇总权限")


def _can_manage_roster(db: Session, p: Principal) -> bool:
    return p.is_admin or p.is_system_manager or p.user.wecom_userid == lead_userid(db)


def _require_manage(db: Session, p: Principal):
    _require_view(p)
    if not _can_manage_roster(db, p):
        raise forbidden("仅工作台管理员和技术部工单牵头人可维护人员名单")


def roster_ids(db: Session) -> list[int]:
    roster = dict_service.get(db, ROSTER_TYPE, ROSTER_KEY, [])
    return list(dict.fromkeys(roster))


def _operations_tasks(ids, month, first):
    task = OpsTask
    done = task.status == "done"
    start = datetime.combine(first, time.min, TZ)
    # Match the operations monthly plan's treatment of carryover work.
    carryover = (task.plan_month < month) & or_(~done, task.completed_at >= start)
    return select(task.id).join(OpsProject, OpsProject.id == task.project_id).where(
        task.owner_id.in_(ids), task.approval_status == "approved", OpsProject.status != "deleted",
        ~operations_policy.archived(), or_(task.plan_month == month, carryover))


def _project_tasks(ids, first, last):
    task, project = BizProjectMilestone, BizProject
    done = task.status == 3
    carryover = (task.plan_date < first) & or_(~done, task.finish_date >= first)
    return select(task.id).join(project, project.id == task.project_id).where(
        task.owner_id.in_(ids), project.is_deleted.is_(False), project.status != 5,
        or_(project.is_key.is_(True), project.in_general_workspace.is_(True)),
        or_(task.plan_date.between(first, last), carryover))


def monthly(db: Session, p: Principal, month: str | None = None) -> dict:
    _require_view(p)
    month = month or month_of(today())
    first, last = month_range(month)
    ids = roster_ids(db)
    result = {"month": month, "can_manage_roster": _can_manage_roster(db, p), "people": []}
    if not ids:
        return result
    names = dict(db.execute(select(SysUser.id, SysUser.name).where(
        SysUser.id.in_(ids), SysUser.is_deleted.is_(False))).all())
    rows = {uid: {"user_id": uid, "name": names[uid], "operations_count": 0, "key_count": 0, "general_count": 0,
                  "completed_count": 0} for uid in ids if uid in names}
    if rows:
        operations = _operations_tasks(rows.keys(), month, first).with_only_columns(
            OpsTask.owner_id, func.count(), func.count().filter(OpsTask.status == "done")).group_by(OpsTask.owner_id)
        projects = _project_tasks(rows.keys(), first, last).with_only_columns(
            BizProjectMilestone.owner_id, BizProject.is_key, func.count(), func.count().filter(BizProjectMilestone.status == 3)
        ).group_by(BizProjectMilestone.owner_id, BizProject.is_key)
        for uid, total, completed in db.execute(operations):
            rows[uid]["operations_count"] = total
            rows[uid]["completed_count"] += completed
        for uid, is_key, total, completed in db.execute(projects):
            rows[uid]["key_count" if is_key else "general_count"] = total
            rows[uid]["completed_count"] += completed
    for row in rows.values():
        total = row["operations_count"] + row["key_count"] + row["general_count"]
        result["people"].append({**row, "completion_rate": row["completed_count"] / total if total else None})
    return result


def _task_page(db, all_tasks, access, page, size):
    counted, total = db.execute(all_tasks.with_only_columns(func.count(), func.count().filter(access))).one()
    page = min(page, max(1, (total + size - 1) // size))
    return total, counted - total, page


def _operation_details(db, p, uid, month, first, page, size):
    task, update = OpsTask, OpsTaskUpdate
    all_tasks = _operations_tasks([uid], month, first)
    access = operations_policy.task_access(p)
    total, restricted, page = _task_page(db, all_tasks, access, page, size)
    items = []
    if total:
        tasks = db.execute(all_tasks.where(access).with_only_columns(
            task.id, task.title, OpsProject.name, task.project_id, task.status, task.plan_month, task.due_date
        ).order_by(task.status == "done", task.due_date, task.id).offset((page - 1) * size).limit(size)).all()
        updates = db.execute(select(update.task_id, update.content, update.created_at).where(
            update.task_id.in_(row.id for row in tasks), update.kind == "feedback"
        ).order_by(update.task_id, update.id.desc()).distinct(update.task_id))
        latest = {ident: {"content": content, "created_at": stamp} for ident, content, stamp in updates}
        items = [{"id": ident, "title": title, "project": name, "status": STATUS_LABELS.get(status, "待核对"),
                  "completed": status == "done", "due_on": due, "carryover": plan_month < month,
                  "latest_feedback": latest.get(ident), "path": f"/operations/{project_id}?task={ident}"}
                 for ident, title, name, project_id, status, plan_month, due in tasks]
    return page_data(items, total, page, size, restricted_count=restricted)


def _project_details(db, p, uid, source, first, last, page, size):
    task, project, update = BizProjectMilestone, BizProject, KeyProjectTaskUpdate
    is_key = source == "key"
    all_tasks = _project_tasks([uid], first, last).where(project.is_key.is_(is_key))
    visible_projects = key_projects.visible_projects(p, is_key=is_key).with_only_columns(project.id)
    access = task.project_id.in_(visible_projects)
    total, restricted, page = _task_page(db, all_tasks, access, page, size)
    items = []
    if total:
        tasks = db.execute(all_tasks.where(access).with_only_columns(
            task.id, task.node_name, task.status, task.plan_date, task.progress_note, project
        ).order_by(task.status == 3, task.plan_date, task.id).offset((page - 1) * size).limit(size)).all()
        feedback = BizProjectFeedback
        updates = db.execute(select(update.milestone_id, update.values, feedback.content, feedback.created_at)
                             .join(feedback, feedback.id == update.feedback_id)
                             .where(update.milestone_id.in_(row.id for row in tasks))
                             .order_by(update.milestone_id, update.id.desc()).distinct(update.milestone_id))
        latest = {ident: {"content": (values or {}).get("content") or content, "created_at": stamp}
                  for ident, values, content, stamp in updates}
        items = [{"id": ident, "title": title, "project": parent.name, "status": MILESTONE_STATUS.get(status, "待核对"),
                  "completed": status == 3, "due_on": due, "carryover": due < first,
                  "latest_feedback": latest.get(ident) or ({"content": legacy, "created_at": None} if legacy else None),
                  "path": key_projects.task_link(parent, ident)}
                 for ident, title, status, due, legacy, parent in tasks]
    return page_data(items, total, page, size, restricted_count=restricted)


def monthly_tasks(db: Session, p: Principal, user_id: int, source: TaskSource, month: str, page: int, size: int) -> dict:
    _require_view(p)
    if user_id not in roster_ids(db) or not db.scalar(select(SysUser.id).where(SysUser.id == user_id, SysUser.is_deleted.is_(False))):
        raise not_found("名单内工程师")
    first, last = month_range(month)
    if source == "operations":
        return _operation_details(db, p, user_id, month, first, page, size)
    return _project_details(db, p, user_id, source, first, last, page, size)


def _active_staff():
    return (SysUser.status == 1, SysUser.is_deleted.is_(False))


def candidates(db: Session, p: Principal, keyword: str) -> list[dict]:
    _require_manage(db, p)
    query = (select(SysUser.id, SysUser.name, SysDepartment.name).outerjoin(SysDepartment, SysDepartment.id == SysUser.department_id)
             .where(*_active_staff(), SysUser.id.not_in(roster_ids(db))))
    if keyword.strip():
        query = query.where(SysUser.name.icontains(keyword.strip(), autoescape=True))
    return [{"user_id": uid, "name": name, "department": department} for uid, name, department
            in db.execute(query.order_by(SysUser.name, SysUser.id).limit(60))]


def add_engineer(db: Session, p: Principal, user_id: int, ip: str | None = None) -> dict:
    _require_manage(db, p)
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('technical_engineer_roster'))"))
    employee = db.execute(select(SysUser.id, SysUser.name).where(SysUser.id == user_id, *_active_staff())).first()
    if not employee:
        raise not_found("在职员工")
    ids = roster_ids(db)
    if user_id not in ids:
        dict_service.put(db, ROSTER_TYPE, ROSTER_KEY, [*ids, user_id], "技术工程师月度任务人员名单")
        log_op(db, p.id, "technical_orders.engineer.add", "user", user_id, after={"name": employee.name}, ip=ip)
    return {"user_id": user_id, "name": employee.name}
