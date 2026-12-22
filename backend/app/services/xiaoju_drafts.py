"""小聚写入草稿。只允许修改业务表单内容，记录、接收人、权限和并发版本由服务端锁定。"""
import copy
import re
import unicodedata

from pydantic import ValidationError
from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.response import bad_request, conflict, forbidden
from app.core.timeutil import today
from app.models import OpsTask, OpsTaskUpdate
from app.schemas.operations import FeedbackIn
from app.services import operations_service as ops

FEEDBACK = {"operations.operation_feedback", "mcp.ops.task_feedback"}
LABELS = {
    "station": "加油站", "fuel_type": "油品", "occurred_on": "日期", "inspection_due": "年检日期",
    "insurance_due": "保险到期", "service_due": "下次保养", "model": "车型",
    "content_text": "知识正文", "category": "一级分类", "subcategory": "二级分类",
    "preparation_on": "准备日期", "requirements": "任务要求",
    "content": "内容", "title": "标题", "description": "说明", "next_step": "下一步", "next_plan": "下一步计划",
    "next_due_date": "计划完成日期", "next_due_on": "下次跟进日期", "due_date": "截止日期", "due_on": "完成日期",
    "progress": "进展", "problems": "遇到的问题", "incomplete_reason": "未完成原因", "comment": "意见",
    "remark": "备注", "reason": "原因", "note": "说明", "problem_desc": "问题描述", "solution": "处理方案",
    "summary": "摘要", "text": "正文", "message": "消息内容", "response": "回复", "feedback": "反馈内容",
    "requirements": "任务要求", "objective": "项目目标", "details": "具体情况", "latest_update": "最新进展", "result": "办理结果", "plan": "安排",
}


def _normalized(value):
    return re.sub(r"[\s·，。/、_-]+", "", unicodedata.normalize("NFKC", value)).casefold()


def _task_name(value):
    return re.sub(r"欠费催收|费用催收|催缴欠费|欠费催缴|催费", "催费", _normalized(value))


def find_feedback_task(user_id, project_name, task_title, task_id=None):
    """先固定可访问项目，再匹配任务。精确项目没有该任务时绝不能转到名称相近的项目。"""
    from app.services.xiaoju_business import current_operation, principal
    current_operation("operations.operation_feedback", user_id)
    p = principal(user_id)
    project, title = _normalized(project_name), _task_name(task_title)
    if not project or not title:
        raise bad_request("请说明项目和要反馈的任务")
    with SessionLocal() as db:
        projects = {row.id: _normalized(row.name) for row in db.scalars(ops.visible_projects(p))}
        exact = {i for i, name in projects.items() if name == project}
        if not exact and project.endswith("项目"):
            exact = {i for i, name in projects.items() if name == project.removesuffix("项目")}
        matches = exact or {i for i, name in projects.items() if project in name}
        rows = ops.tasks(db, p, project_id=next(iter(matches)) if len(matches) == 1 else None) if matches else []
    rows = [t for t in rows if t["project_id"] in matches and title in _task_name(t["title"])]
    if task_id is not None:
        rows = [t for t in rows if t["id"] == task_id]
    elif len(matches) == 1:
        literal = [t for t in rows if _normalized(t["title"]) == _normalized(task_title)]
        exact_titles = [t for t in rows if _task_name(t["title"]) == title]
        rows = literal or exact_titles or rows
    if len(rows) != 1:
        fields = ("project_id", "project_name", "id", "title", "owner_name", "due_date", "status", "can_feedback")
        return {"ok": False, "match_count": len(rows),
                "message": "找到多个匹配任务，请先让用户选定，再带 task_id 办理。" if rows else "当前账号未找到与项目、任务名称和指定编号相符的任务，请核对。",
                "matches": [dict({k: t[k] for k in fields}, task_id=t["id"]) for t in rows[:10]]}
    task = rows[0]
    if not task["can_feedback"]:
        raise forbidden("该任务已结束、未生效或当前账号没有反馈权限，未准备写入")
    return {"ok": True, "task": task}


def feedback_identity(request):
    """同一工作流中用原始意图识别重试。API 与 MCP 表达相同操作，自动补入的版本不改变意图。"""
    body = request["body"]
    return {"task_id": body.get("task_id", request["path"].get("task_id")), "content": body["content"].strip(),
            "status": body["status"], "node_id": body.get("node_id"), "progress": body.get("progress"),
            "completed_node_ids": sorted(set(body.get("completed_node_ids") or [])),
            "next_step": body.get("next_step", "").strip(), "incomplete_reason": body.get("incomplete_reason", "").strip()}


def require_task_access(user_id, task_id):
    """项目成员仍可能失去某条任务的可见权限，读取历史卡片及回执时也要检查。"""
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    with SessionLocal() as db:
        ops.get_task(db, p, task_id)


def receipt_tasks(data):
    if not isinstance(data, dict):
        return []
    candidates = [data]
    for key in ("items", "tasks", "todos"):
        if isinstance(data.get(key), list):
            candidates.extend(data[key])
    return [t for t in candidates if isinstance(t, dict) and "plan_month" in t and t.get("project_id") and t.get("id")]


def check_task_receipt(user_id, data):
    """读取历史任务列表时也核对逐条可见范围，避免撤销指定可见后还能从旧摘要读取。"""
    from app.services import operations_policy as policy
    from app.services.xiaoju_business import principal
    rows = receipt_tasks(data)
    if not rows:
        return
    p = principal(user_id)
    with SessionLocal() as db:
        active = {t["id"] for t in rows if not t.get("archived_at")}
        if active:
            visible = db.scalars(select(OpsTask.id).where(OpsTask.id.in_(active), policy.task_access(p)))
            if active != set(visible):
                raise forbidden("任务可见范围已变化，请重新查询")
        for row in rows:
            if row.get("archived_at"):
                ops.read_task(db, p, row["id"], archived=True)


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
        if strict and body.get("expected_revision") is None:
            raise conflict("旧确认卡缺少任务版本，请重新读取并核对")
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
        if validated.status == "done":
            body["progress"] = 100
        return {"项目": project.name, "任务": task.title, "负责人": task.owner.name, "当前进度": task.progress,
                "当前状态": ops.STATUS_LABELS[task.status], "截止日期": task.due_date.isoformat(),
                "逾期": requires_reason, "任务超期": overdue, "已有原因": task.incomplete_reason or "",
                "待完成节点": remaining, "任务入口": f"/operations/{task.project_id}?task={task.id}",
                "反馈节点": next((node.name for node in task.nodes if node.id == validated.node_id), "")}


def verified_feedback(op, request, data, user_id):
    """原业务接口提交事务后已重新查出反馈列表，按版本及当次内容校验回执。"""
    body = request["body"]
    detail = data.get("data") if op.source == "mcp" else data
    if not isinstance(detail, dict):
        return None
    ident = body.get("task_id") if op.source == "mcp" else request["path"].get("task_id")
    if detail.get("id") != ident or detail.get("revision") != body["expected_revision"] + 1:
        return None
    event = next((u for u in detail.get("updates", []) if u.get("kind") == "feedback"), None)
    if not event or event.get("node_id") != body.get("node_id"):
        return None
    if not (event["content"] == body["content"] or event["content"].startswith(body["content"] + "\n")):
        return None
    if (event.get("next_step") != body.get("next_step", "") or event.get("status") != body["status"]
            or detail.get("status") != event["status"] or detail.get("progress") != event["progress"]):
        return None
    # 回执必须对应实际落库的本人反馈，不能仅凭标题与最新一条文本相似就判定成功。
    with SessionLocal() as db:
        saved = db.get(OpsTaskUpdate, event["id"])
        if (not saved or saved.author_id != user_id or saved.task_id != ident or saved.kind != "feedback"
                or any(getattr(saved, k) != event[k] for k in ("content", "next_step", "status", "progress"))):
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


# 仅提取用户明确分隔的项目、任务与反馈原文。多步指令和含状态变更的请求交给正常工具流程。
_FEEDBACK_REQUEST = re.compile(
    r"(?:请|麻烦)?(?:帮我)?在运营项目(?:里|中)?[，, ]*(?:找到|查找)?"
    r"(?P<project>[^。；，,\n]{1,128}?)(?:里面|下面|里|下|中)的"
    r"(?P<task>[^。；，,\n]{1,140}?)(?:任务)?[。，, ]*(?:填写|写|添加|登记)(?:一[个条份])?反馈"
    r"(?:[，, ]*(?:内容(?:是|为)?|只写|写入|写)[：: ]*|[：: ]+)(?P<text>[^\n]{1,3000})")


def explicit_feedback(message):
    parts = re.split(r"\n+", message.strip(), maxsplit=1)
    if len(parts) > 1:
        # 如果第二段还要求办理其他事项，不能在准备第一张卡片时忽略这些要求。
        clauses = [part.strip() for part in re.split(r"[，,。！!\n]+", parts[1]) if part.strip()]
        if not clauses or any(len(part) > 40 or not re.search(r"查找|定位|核对|确认|修改|编辑|暂不提交|先别提交", part)
                              for part in clauses):
            return None
    match = _FEEDBACK_REQUEST.fullmatch(parts[0])
    if not match:
        return None
    body = match["text"].strip()
    if not body or re.search(r"写入后|提交后|确认后|生成|导出|发给|通知|同步|%|进度改|标记为|删除|再帮我|状态改|附件|未完成原因|取消|不要填写|不要写", message):
        return None
    # 聊天中的试用询问不属于反馈。引号内的内容则逐字保留。
    body = re.sub(r"[。！!][ ]*(?:看看|看下)你(?:能不能|能否|可不可以)(?:做到|办到|完成)[。？?！!]*$", "", body)
    if re.search(r"[「“\"]", body):
        if not re.fullmatch(r'[「“"][^」”"]+[」”"][。]?', body):
            return None
        body = body.removesuffix("。")[1:-1]
        next_step = None
    else:
        chunks = re.split(r"(?<=[。！!；;])\s*下一步(?:安排)?[：: ]*", body, maxsplit=1)
        body = chunks[0].strip()
        next_step = chunks[1].strip().removesuffix("。") if len(chunks) > 1 else None
        if re.search(r"确认|你|帮我|可以吗|请先|下[一1]步|[？?]", body + (next_step or "")):
            return None
    if not body or next_step == "":
        return None
    return {"project_name": match["project"].strip("「」“” "), "task_title": match["task"].strip("「」“” "),
            "content": body, "next_step": next_step}
