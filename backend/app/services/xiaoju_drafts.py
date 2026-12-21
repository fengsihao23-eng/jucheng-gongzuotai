"""小聚写入草稿。只允许修改业务表单内容，记录、接收人、权限和并发版本由服务端锁定。"""
import copy
import re

from pydantic import ValidationError

from app.core.db import SessionLocal
from app.core.response import bad_request, conflict, forbidden
from app.core.timeutil import today
from app.schemas.operations import FeedbackIn
from app.services import operations_service as ops

FEEDBACK = {"operations.operation_feedback", "mcp.ops.task_feedback"}
LABELS = {
    "content": "内容", "title": "标题", "description": "说明", "next_step": "下一步", "next_plan": "下一步计划",
    "next_due_date": "计划完成日期", "next_due_on": "下次跟进日期", "due_date": "截止日期", "due_on": "完成日期",
    "progress": "进展", "problems": "遇到的问题", "incomplete_reason": "未完成原因", "comment": "意见",
    "remark": "备注", "reason": "原因", "note": "说明", "problem_desc": "问题描述", "solution": "处理方案",
    "summary": "摘要", "text": "正文", "message": "消息内容", "response": "回复", "feedback": "反馈内容",
    "requirements": "任务要求", "objective": "项目目标", "details": "具体情况", "latest_update": "最新进展", "result": "办理结果", "plan": "安排",
}


def _normalized(value):
    text = re.sub(r"[\s·，。/、_-]+", "", value).lower()
    return re.sub(r"欠费催收|费用催收|催缴欠费|欠费催缴|催费", "催费", text)


def find_feedback_task(user_id, project_name, task_title):
    """先走可见范围，再做名称匹配，不能用第一条结果猜任务。"""
    from app.services.xiaoju_business import current_operation, principal
    current_operation("operations.operation_feedback", user_id)
    p = principal(user_id)
    project, title = _normalized(project_name), _normalized(task_title)
    if not project or not title:
        raise bad_request("请说明项目和要反馈的任务")
    with SessionLocal() as db:
        rows = ops.tasks(db, p)
    rows = [t for t in rows if project in _normalized(t["project_name"]) and title in _normalized(t["title"])]
    for key, target in (("project_name", project), ("title", title)):
        exact = [t for t in rows if _normalized(t[key]) == target]
        if exact:
            rows = exact
    if len(rows) != 1:
        return {"ok": False, "message": "找到多个匹配任务，请让用户选定一项。不要自行选取。" if rows else "未找到当前账号可见的匹配任务，请核对项目名和任务名。",
                "matches": [{k: t[k] for k in ("project_name", "title", "owner_name", "due_date", "status")} for t in rows[:10]]}
    task = rows[0]
    if not task["can_feedback"]:
        raise forbidden("该任务已结束、未生效或当前账号没有反馈权限，未准备写入")
    return {"ok": True, "task": task}


def feedback_target(op, request, user_id, *, strict=False, refresh=False):
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    body = request["body"]
    ident = body["task_id"] if op.source == "mcp" else request["path"]["task_id"]
    with SessionLocal() as db:
        task = ops.get_task(db, p, ident)
        project = ops.get_project(db, p, task.project_id)
        ops.active(project)
        if not ops.can_feedback(db, p, project, task) or task.status == "done":
            raise forbidden("该任务已结束或当前账号没有反馈权限，未提交")
        if refresh:
            body.update(expected_revision=task.revision, status=task.status, next_step=task.next_step or "",
                        completed_node_ids=[], progress=None, incomplete_reason="")
            body.pop("node_id", None)
        if body.get("expected_revision") not in (None, task.revision):
            raise conflict("任务已变化，请重新读取后确认")
        body["expected_revision"] = task.revision
        body.setdefault("next_step", task.next_step or "")
        overdue = task.due_date < today()
        remaining = [{"id": n.id, "name": n.name, "overdue": n.due_date < today()}
                     for n in task.nodes if not n.completed_at]
        requires_reason = overdue or any(n["overdue"] and n["id"] not in (body.get("completed_node_ids") or []) for n in remaining)
        if (not strict and body["status"] != "done" and (requires_reason or body["status"] == "blocked")
                and not body.get("incomplete_reason") and task.incomplete_reason):
            body["incomplete_reason"] = task.incomplete_reason
        try:
            validated = FeedbackIn.model_validate({k: v for k, v in body.items() if k != "task_id"})
        except ValidationError:
            raise bad_request("请检查反馈内容、进度和任务状态") from None
        if strict:
            ops.validate_feedback(task, validated)
        body.update(validated.model_dump(mode="json", exclude_unset=True))
        return {"项目": project.name, "任务": task.title, "负责人": task.owner.name, "当前进度": task.progress,
                "当前状态": ops.STATUS_LABELS[task.status], "截止日期": task.due_date.isoformat(),
                "逾期": requires_reason, "任务超期": overdue, "已有原因": task.incomplete_reason or "",
                "待完成节点": remaining, "任务入口": f"/operations/{task.project_id}?task={task.id}",
                "反馈节点": next((node.name for node in task.nodes if node.id == validated.node_id), "")}


def verified_feedback(op, request, data):
    """原业务接口提交事务后已重新查出反馈列表，按版本及当次内容校验回执。"""
    body = request["body"]
    detail = data.get("data") if op.source == "mcp" else data
    if not isinstance(detail, dict):
        return None
    ident = body.get("task_id") if op.source == "mcp" else request["path"].get("task_id")
    if detail.get("id") != ident or detail.get("revision") != body["expected_revision"] + 1:
        return None
    event = next((u for u in detail.get("updates", []) if u.get("kind") == "feedback"), None)
    if not event or not (event["content"] == body["content"] or event["content"].startswith(body["content"] + "\n")):
        return None
    return {"项目": detail["project_name"], "任务": detail["title"], "反馈内容": event["content"],
            "下一步": event["next_step"], "进度": detail["progress"], "状态": ops.STATUS_LABELS[detail["status"]],
            "反馈编号": event["id"], "记录时间": event["created_at"]}


def fields_for(op, request):
    """按真实 schema 生成可编辑字段。禁止通过编辑草稿改目标、审批决定、权限、密钥或接收范围。"""
    body = request.get("body")
    if not isinstance(body, dict) or op.module in {"admin", "wecom_console", "mcp_config", "wecom_cli", "imports"}:
        return []
    if op.id in FEEDBACK:
        return [
            {"key": "content", "label": "反馈内容", "type": "textarea", "required": True},
            {"key": "status", "label": "反馈后状态", "type": "select", "options": ops.STATUS_LABELS, "required": True},
            {"key": "progress", "label": "进度（%）", "type": "number"},
            {"key": "next_step", "label": "下一步", "type": "textarea"},
            {"key": "incomplete_reason", "label": "未完成原因", "type": "textarea"},
            {"key": "completed_node_ids", "label": "本次完成的节点", "type": "nodes"},
        ]
    if op.id == "service.set_status":
        from app.services.cs_service import ROOT_CAUSE_TYPES, STATUS
        return [
            {"key": "status", "label": "工单状态", "type": "select", "options": STATUS, "numeric": True, "required": True},
            {"key": "root_cause_type", "label": "根因类型", "type": "select",
             "options": {"": "未选择", **{s: s for s in ROOT_CAUSE_TYPES}}},
            {"key": "root_cause", "label": "根因说明", "type": "textarea", "limit": 255},
            {"key": "solution", "label": "解决方案", "type": "textarea", "limit": 4000},
        ]
    fields = []

    def add(schema, values, prefix="", title=""):
        if not isinstance(values, dict):
            return
        for key, spec in schema.get("properties", {}).items():
            if key not in LABELS or (key not in values and key not in schema.get("required", [])):
                continue
            value = values.get(key)
            kind = next((s for s in spec.get("anyOf", [spec]) if s.get("type") == "string"), None)
            if not kind or kind.get("enum") or value is not None and not isinstance(value, str):
                continue
            fields.append({"key": prefix + key, "label": title + LABELS[key],
                           "type": "date" if kind.get("format") == "date" else "textarea",
                           "required": key in schema.get("required", []) or bool(kind.get("minLength")),
                           "limit": min(16000, kind.get("maxLength", 6000))})

    schema = op.schema["body"]
    add(schema, body)
    if op.id == "operations.record_project_progress_entries":
        for i, entry in enumerate(body["entries"]):
            add(schema["properties"]["entries"]["items"], entry, f"entries.{i}.", f"事项 {i + 1} · ")
    return fields


def apply_edits(op, request, changes):
    request = copy.deepcopy(request)
    allowed = {f["key"]: f for f in fields_for(op, request)}
    if not changes.keys() <= allowed.keys():
        raise forbidden("这些字段不能在确认卡中修改，请重新准备任务")
    for key, value in changes.items():
        target = request["body"]
        if key.startswith("entries."):
            _, index, key = key.split(".")
            target = target["entries"][int(index)]
        if isinstance(value, str):
            value = value.strip()
        if isinstance(value, dict) or (isinstance(value, list) and key != "completed_node_ids"):
            raise bad_request("请按确认卡字段填写")
        target[key] = value
    return request


def check_form(op, request):
    # 依赖解析的复合模型还有跨字段校验，在真正开始写入之前完成，失败时保留草稿。
    if op.id == "service.set_status":
        from app.services.cs_service import ROOT_CAUSE_TYPES, STATUS
        body = request["body"]
        if body["status"] not in STATUS:
            raise bad_request("请选择有效的工单状态")
        if body["status"] == 3 and (body.get("root_cause_type") not in ROOT_CAUSE_TYPES or not body.get("solution")):
            raise bad_request("标记已解决须填写根因类型与解决方案")
    if op.id == "service.register" and not (request["body"].get("text") or request["body"].get("problem_desc")):
        raise bad_request("请填写工单问题描述")
    if not op.route:
        return
    for dep in op.route.dependant.dependencies:
        model = getattr(dep.call, "feedback_model", None)
        if model:
            try:
                model.model_validate(request["body"])
            except ValidationError as exc:
                raise bad_request("请核对表单：" + exc.errors()[0]["msg"][:180]) from None


def can_reopen(record):
    if record["operation_id"] not in FEEDBACK or record.get("result_id"):
        return False
    return record["state"] in {"expired", "stale"} or (
        record["state"] == "failed" and "受阻或逾期任务请填写未完成原因" in (record.get("error") or ""))
