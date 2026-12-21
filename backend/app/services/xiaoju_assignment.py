"""为项目派单核对负责人、日期和已有任务，避免不同窗口或不同成员重复派单。"""
import re

from pydantic import ValidationError

from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.response import bad_request, conflict, forbidden
from app.models import SysUser
from app.schemas.key_projects import KeyTaskIn
from app.services import key_projects as keys

CREATES = {"market.create_key_task", "projects.create_project_task"}


def target(operation_id, request, user_id):
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    is_key = operation_id == "market.create_key_task"
    code = request["path"]["project_code" if is_key else "code"]
    try:
        body = KeyTaskIn.model_validate(request["body"])
    except ValidationError:
        raise bad_request("请核对任务名称、负责人以及准备和截止日期") from None
    with SessionLocal() as db:
        row = keys.project(db, p, code, is_key=is_key)
        keys.active(db, row)
        if not keys.can_manage(db, p, row):
            raise forbidden("仅项目负责人或项目管理者可安排任务")
        owner = db.get(SysUser, body.owner_id)
        if (not owner or owner.status != 1 or owner.is_deleted or not owner.workbench_enabled
                or not keys.can_assign_to(db, row, build_principal(owner))):
            raise bad_request("负责人须为本项目中可接收任务的在职成员")
        if (row.start_date and body.preparation_on < row.start_date or
                row.plan_end_date and body.due_on > row.plan_end_date):
            raise bad_request("任务准备和截止日期应在项目计划内")
        keys.require_new_assignment(db, row, body)
        return {"项目": row.name, "负责人": owner.name, "任务": body.title,
                "准备日期": str(body.preparation_on), "截止日期": str(body.due_on)}


def existing_answer(message, p, tools):
    """明确点名的重点项目、任务和成员，先核查相同待办。未命中时交给正常的办事流程。"""
    if not p.has_menu("market") or not re.search("重点项目|重点任务", message):
        return None
    match = re.search(r"(?:颁布|安排|派发|分配|新建|创建|布置|发布)(?:一[项个条份])?"
                      r"[「“\"]?([^，。；,\n]{1,64}?)[」”\"]?任务[，, ]*(?:分配给|指派给|交给|给)"
                      r"\s*([^，。；,\n\s]{1,32})[。！! ]*$", message.strip())
    if not match:
        return None
    title, name = match.groups()
    with SessionLocal() as db:
        projects = [row for row in db.scalars(keys.visible_projects(p, overview=True))
                    if row.name in message[:match.start()] or row.project_code in message[:match.start()]]
        if len(projects) != 1:
            return None
        row = projects[0]
        if not keys.can_manage(db, p, row):
            return None
        people = [owner for owner in keys.available_people(db)
                  if (owner.name == name or name == "我" and owner.id == p.id)
                  and keys.can_assign_to(db, row, build_principal(owner))]
        if len(people) != 1:
            return None
        owner = people[0]
        tasks = keys.same_assignments(db, row, title, owner.id)
        if not tasks:
            return None
        lines = [f"「{row.name}」已有 **{len(tasks)} 条**由{owner.name}负责的同名未完成任务，未重复派发。"]
        for item in tasks[:5]:
            receipt = tools.business.execute("market.key_task_detail", {"path": {"project_code": row.project_code,
                                                                                "task_id": item.id}})
            detail = receipt["data"]
            if detail.get("owner_id") != owner.id or detail.get("status") == 3:
                raise conflict("任务状态刚刚发生变化，请重新核对。")
            lines.append(f"- #{item.id} {item.node_name} · 截止 {item.plan_date or '未填写'}")
            tools.links.append({"label": f"查看任务 #{item.id}", "path": keys.task_link(row, item.id)})
        lines.append("\n如需另行安排，请说明新任务的区别及截止日期。")
        return "\n".join(lines)
