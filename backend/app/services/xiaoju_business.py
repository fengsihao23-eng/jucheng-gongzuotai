"""小聚业务执行器：走原业务接口，读写均使用当前账号，重要变更生成确认单。"""
import asyncio
import hashlib
import json
import re
import threading
import time
import uuid
import copy
from collections import Counter, OrderedDict
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import quote, unquote, urlsplit

import httpx
from jsonschema import Draft202012Validator, FormatChecker

from app.core.audit import log_op
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.permissions import INDEPENDENT_MODULES, OPERATIONS_FEEDBACK, default_independent_modules
from app.core.response import BizError, bad_request, conflict, encode, forbidden
from app.core.security import create_jwt
from app.core.storage import file_brief, save_bytes
from app.models import SysFile, SysUser
from app.services import kb_receipts, xiaoju_business_catalog as catalog
from app.services import xiaoju_business_state as state
from app.services import xiaoju_drafts as drafts, xiaoju_assignment as assignment
from app.services.xiaoju_tools import redact, safe_value

WRITE_TERMS = ("建档", "录到", "归到", "整理到", "放进", "导入", "上传到", "记入", "开一张", "写入", "入库", "存入", "存到", "新建", "收录", "补充到", "填写", "写个反馈", "写反馈", "添加", "登记", "新增", "创建", "修改", "更新", "提交", "归档", "录入", "导入", "处理", "推进", "标记", "维护", "分配", "归集",
               "重算", "发送", "通知", "删除", "撤销", "取消", "运行", "执行", "改成", "调整", "安排", "派单", "布置", "发布", "反馈进展",
               "记一下", "开一张", "确认开票", "开具发票", "核销", "红冲", "更正", "入账", "同步", "拉取", "解除", "通过审核", "退回", "催交",
               "设为", "改为", "标为", "完成任务", "完成节点", "保存", "回复")


def write_requested(text):
    return any(word in text for word in WRITE_TERMS)


def principal(user_id):
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        if not user or user.is_deleted or user.status != 1:
            raise forbidden("账号已停用，不能执行业务操作")
        if not user.workbench_enabled:
            raise forbidden("当前账号无法查看和使用工作台，请联系管理员单独配置权限")
        from app.services.xiaoju_access import require_access
        p = build_principal(user)
        require_access(p)
        return p


def _personal(op):
    """仅覆盖个人 CLI 和个人快照。企业自建应用及经审核发布的业务数据另按模块权限处理。"""
    return (op.source == "wecom_cli" or op.module == "wecom_personal"
            or op.id.startswith("imports.wecom_"))


def current_operation(operation_id, user_id):
    p = principal(user_id)
    with SessionLocal() as db:
        op = catalog.get(operation_id, p, db)
    if _personal(op) and op.source != "wecom_cli":
        from app.services import wecom_cli_service as cli
        # 允许尚未绑定的用户查询状态。其他个人接口须在已验证的同一连接下读取和确认。
        if op.id in {"wecom_personal.sync_status", "imports.wecom_status"}:
            doc = cli.binding(user_id)
        else:
            doc = cli._owned(user_id)
        return replace(op, connection_id=doc["binding_id"] if doc else "")
    return op


def _check_connection(op, record):
    if _personal(op) and record.get("connection_id") != op.connection_id:
        raise conflict("企业微信个人连接已变化，请重新准备业务操作")


def digest(value):
    return hashlib.sha256(json.dumps(encode(value), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


_ACTOR_SIG_TTL_SECONDS = 5.0
_actor_sig_lock = threading.RLock()
_actor_sig_cache: OrderedDict[tuple[int, str], tuple[float, str]] = OrderedDict()


def invalidate_actor_cache(user_id: int | None = None) -> None:
    with _actor_sig_lock:
        if user_id is None:
            _actor_sig_cache.clear()
        else:
            for k in [key for key in _actor_sig_cache if key[0] == int(user_id)]:
                _actor_sig_cache.pop(k, None)


def actor_signature(user_id):
    p = principal(user_id)
    with SessionLocal() as db:
        if settings.environment != "test":
            rev = catalog.permission_revision(db, p)
            key = (int(user_id), rev)
            now = time.monotonic()
            with _actor_sig_lock:
                cached = _actor_sig_cache.get(key)
                if cached and now - cached[0] < _ACTOR_SIG_TTL_SECONDS:
                    _actor_sig_cache.move_to_end(key)
                    return cached[1]
            sig = principal_signature(db, p)
            with _actor_sig_lock:
                for old in [k for k in _actor_sig_cache if k[0] == int(user_id) and k != key]:
                    _actor_sig_cache.pop(old, None)
                _actor_sig_cache[key] = (now, sig)
                while len(_actor_sig_cache) > 256:
                    _actor_sig_cache.popitem(last=False)
            return sig
        return principal_signature(db, p)


def principal_signature(db, p):
    # A deployment that only converts existing access to equivalent grants
    # keeps historic sessions readable. Explicit changes still revoke them.
    menus = p.menus - INDEPENDENT_MODULES
    value = {"menus": sorted(menus), "buttons": sorted(p.buttons - {OPERATIONS_FEEDBACK}), "scope": p.data_scope,
             "department": p.user.department_id, "all_project_access": p.can_view_all_projects}
    changes = (p.menus & INDEPENDENT_MODULES) ^ default_independent_modules(menus)
    if changes:
        value["module_access_changes"] = sorted(changes)
    if not p.can(OPERATIONS_FEEDBACK):
        value["operations_feedback"] = False
    if p.sections is not None:
        value["sections"] = p.sections
    if p.has_menu("operations"):
        from app.services.operations_scope import visible_views
        value["operations_access"] = [[ident, access] for ident, access, _ in visible_views(db, p)]
    from app.models import BizProject
    from app.services.project_service import visible_query
    value["project_access"] = list(db.scalars(visible_query(p).with_only_columns(BizProject.id).order_by(BizProject.id)))
    return digest(value)


def source_signature():
    return digest({"database": settings.database_url, "mode": settings.data_source_mode,
                   "sources": {key: settings.source_mode(key) for key in ("wecom", "lemoncloud")}})


def _wecom_identity():
    return digest((settings.wecom_corp_id, settings.wecom_agent_id, settings.wecom_api_base))


def compact(value, depth=0):
    if depth > 5: return "明细请在业务结果中查看"
    if isinstance(value, dict):
        return {key: compact(item, depth + 1) for key, item in list(value.items())[:45]}
    if isinstance(value, list): return [compact(item, depth + 1) for item in value[:12]]
    if isinstance(value, str): return value[:1600]
    return value


def files_in(value):
    found = {}
    def walk(item):
        if isinstance(item, dict):
            url = item.get("url")
            if item.get("filename") and isinstance(url, str) and (
                url.startswith("/api/v1/files/") or url.startswith(settings.public_base_url.rstrip("/") + "/api/v1/files/")):
                found[url] = item
            for child in item.values(): walk(child)
        elif isinstance(item, list):
            for child in item: walk(child)
    walk(value)
    return list(found.values())[:30]


def _validate_schema(value, schema, field):
    errors = sorted(Draft202012Validator(schema, format_checker=FormatChecker()).iter_errors(value), key=lambda e: str(e.path))
    if errors:
        error = errors[0]
        name = ".".join([field, *(str(part) for part in error.path)])
        if error.validator == "required":
            raise bad_request(f"{name} 缺少必填字段，请按业务参数说明补充")
        raise bad_request(f"{name} 参数格式不正确，请按业务参数说明填写")


def defaults(value, schema):
    if not isinstance(value, dict): return value
    value = copy.deepcopy(value)
    for key, definition in schema.get("properties", {}).items():
        if key not in value and "default" in definition: value[key] = copy.deepcopy(definition["default"])
        if key in value and isinstance(value[key], dict): value[key] = defaults(value[key], definition)
    return value


_PRIVATE_FIELDS = {"secret", "corpsecret", "appsecret", "accesssecret", "accesstoken", "refreshtoken", "token", "authorization",
                   "encodingaeskey", "aeskey", "webhookkey", "password", "apikey", "jsapiticket", "permanentcode", "sessionkey"}
_PRIVATE_WECOM_METHODS = {"gettoken", "get_access_token", "get_provider_token", "get_suite_token", "get_corp_token", "get_permanent_code",
                         "get_jsapi_ticket", "get_agent_ticket", "ticket/get", "getuserinfo", "getuserdetail", "getuseridentity", "authsucc"}


def _private_field(key):
    return re.sub(r"[^a-z]", "", str(key).lower()) in _PRIVATE_FIELDS


def _scrub_private_fields(value):
    if isinstance(value, dict):
        return {key: _scrub_private_fields(item) for key, item in value.items() if not _private_field(key)}
    if isinstance(value, list):
        return [_scrub_private_fields(item) for item in value]
    return value


def _wecom_console_item(body):
    from app.integration.wecom import catalog as official
    item = official.get(body["id"])
    if item is None: raise bad_request("请先在企业微信官方接口目录中选定具体接口")
    path = item["path"].lower().rstrip("/")
    if any(path.endswith("/" + name) for name in _PRIVATE_WECOM_METHODS):
        raise forbidden("令牌或个人授权接口不能通过对话调用")
    params, payload = body.get("params", {}), body.get("payload")
    if "key" in params or _scrub_private_fields(params) != params or _scrub_private_fields(payload) != payload:
        raise bad_request("使用接口中心已配置的授权，不要在对话中传递密钥或令牌")
    return item


def validate(op, request, user_id):
    if not isinstance(request, dict) or not request.keys() <= {"path", "query", "body", "files"}:
        raise bad_request("业务参数只能包含 path、query、body 和 files")
    request = {"path": request.get("path") or {}, "query": request.get("query") or {},
               "body": copy.deepcopy(request.get("body")), "files": request.get("files") or {}}
    request["query"] = defaults(request["query"], op.schema["query"])
    if request["body"] is None and op.schema["body"].get("type") == "object": request["body"] = {}
    # Omitted PATCH/PUT fields must stay omitted: many original routes use
    # exclude_unset=True. Adding schema defaults here would clear existing data.
    _validate_schema(request["path"], op.schema["path"], "path")
    _validate_schema(request["query"], op.schema["query"], "query")
    if not isinstance(request["files"], dict): raise bad_request("files 必须按文件字段名指定附件")
    if op.schema["content_type"] == "multipart/form-data":
        body = request["body"] or {}
        if not isinstance(body, dict): raise bad_request("上传业务的 body 必须为对象")
        merged = dict(body)
        properties = op.schema["body"].get("properties", {})
        for field, values in request["files"].items():
            if field not in properties: raise bad_request("该业务不支持指定的文件字段")
            ids = values if isinstance(values, list) else [values]
            if not ids or len(ids) > 20: raise bad_request("一次最多处理 20 个附件")
            metas = [state.attachment(record_id, user_id)[0] for record_id in ids]
            if any(meta.get("personnel") for meta in metas):
                raise forbidden("人事档案只允许在员工档案核对单中处理")
            names = [meta["filename"] for meta in metas]
            schema = properties[field]
            merged[field] = names if schema.get("type") == "array" else names[0] if len(names) == 1 else None
        _validate_schema(merged, op.schema["body"], "body")
    else:
        if request["files"]: raise bad_request("该业务功能不接受文件上传")
        if request["body"] is not None or op.schema.get("body_required"):
            _validate_schema(request["body"], op.schema["body"], "body")
    if op.source == "wecom_cli":
        from app.services.wecom_cli_service import method_schema
        _validate_schema(request["body"], method_schema(user_id, op.cli_method, op.connection_id), "body")
    if op.id == "wecom_console.call":
        _wecom_console_item(request["body"])
    return request


async def _http(op, request, user_id, *, confirmed=False):
    from app.main import app
    url = op.path
    for key, value in request["path"].items():
        url = url.replace("{" + key + "}", quote(str(value), safe=""))
    if "{" in url: raise bad_request("缺少业务记录编号")
    token, _ = create_jwt(user_id, minutes=2)
    kwargs = {"headers": {"Authorization": f"Bearer {token}", "X-Xiaoju-Business": op.id},
              "params": {key: value for key, value in request["query"].items() if value is not None}}
    if op.schema["content_type"] == "multipart/form-data":
        form = {key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else
                str(value).lower() if isinstance(value, bool) else str(value)
                for key, value in (request["body"] or {}).items() if value is not None}
        files = []
        for field, values in request["files"].items():
            for record_id in values if isinstance(values, list) else [values]:
                meta, file_path = state.attachment(record_id, user_id)
                files.append((field, (meta["filename"], file_path.read_bytes(), meta["content_type"])))
        kwargs.update(data=form, files=files)
    elif request["body"] is not None:
        kwargs["json"] = request["body"]
    if op.id == "wecom_console.call":
        _wecom_console_item(request["body"])
        if not confirmed: raise forbidden("请在执行单上确认这次企微接口调用")
        kwargs["json"] = {**request["body"], "confirm": confirmed}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://xiaoju-internal", timeout=90) as client:
        response = await client.request(op.method, url, **kwargs)
    if response.status_code >= 400:
        try:
            error = response.json()
            message, code = redact(str(error.get("message", "业务执行失败"))), error.get("code", 40001)
        except (ValueError, TypeError):
            message, code = "业务接口未返回有效结果，请检查参数后重试", 50201
        raise BizError(code if isinstance(code, int) else 40001, message)
    if "application/json" in response.headers.get("content-type", "") and "content-disposition" not in response.headers:
        body = response.json()
        if isinstance(body, dict) and "code" in body:
            if body["code"] != 0: raise BizError(body["code"], redact(body.get("message", "执行失败")))
            data, message = body.get("data"), body.get("message")
            if op.module == "wecom_console": data = _scrub_private_fields(data)
            if op.id == "imports.decision" and isinstance(data, dict):
                # ASGI waits for the background job; read its actual final state rather than the initial submission response.
                target = current_operation("imports.batch", user_id)
                data, _ = await _http(target, {"path": request["path"], "query": {}, "files": {}, "body": None}, user_id)
                message = data.get("note") or data.get("readiness_label") or "已处理导入决定，请核对实际入库状态"
            if not message or message == "ok":
                message = (data.get("summary") if isinstance(data, dict) and isinstance(data.get("summary"), str) else None) or (
                    f"查询完成，共 {data['total']} 条记录" if isinstance(data, dict) and isinstance(data.get("total"), int) else
                    "查询已完成，详情见业务回执" if op.effect == "query" else "业务操作已执行，详情见业务回执")
            return data, message
        return body, "操作完成"
    content_disposition = response.headers.get("content-disposition", "")
    match = re.search(r"filename\*=UTF-8''([^;]+)|filename=\"?([^\";]+)", content_disposition, re.I)
    filename = unquote((match.group(1) or match.group(2)) if match else "业务导出文件.bin").replace("\\", "/").split("/")[-1]
    with SessionLocal() as db:
        file = save_bytes(db, data=response.content, filename=filename, category="xiaoju", uploader_id=user_id,
                          key=f"xiaoju/{user_id}/{uuid.uuid4().hex}/{filename}", content_type=response.headers.get("content-type"))
        result = {"files": [file_brief(file)], "filename": filename, "size": len(response.content)}
        db.commit()
        return encode(result), "导出文件已生成"


def invoke(op, request, user_id, *, confirmed=False):
    current = current_operation(op.id, user_id)
    _check_connection(current, {"connection_id": op.connection_id})
    if op.source == "wecom_cli":
        from app.services.wecom_cli_service import execute
        return execute(op, request, user_id)
    if op.source == "attachment": return preview_file(user_id=user_id, **request["body"]), "已读取本人上传文件的预览"
    if op.source == "mcp":
        from app.mcp_server import server
        args = op.params_model.model_validate(request["body"] or {}).model_dump()
        context = SimpleNamespace(request_context=SimpleNamespace(request=SimpleNamespace(
            state=SimpleNamespace(mcp_user_id=user_id), client=SimpleNamespace(host="xiaoju-internal"))))
        body = json.loads(server._run(op.mcp_code, context, args, op.impl))
        if not body.get("ok"): raise bad_request(redact(body.get("message", "业务工具未完成")))
        return body, body.get("summary") or "业务工具执行完成"
    response = asyncio.run(_http(op, request, user_id, confirmed=confirmed))
    if _personal(op) and op.id != "wecom_personal.unbind":
        _check_connection(current_operation(op.id, user_id), {"connection_id": op.connection_id})
    return response


def preview_file(file_id, user_id, page=1, sheet=0):
    from app.services.xiaoju_preview import preview, recognize_visual_page
    meta, target = state.attachment(file_id, user_id)
    if meta.get("personnel"):
        raise forbidden("请使用员工档案核对单，仅在本地核对人事资料")
    raw = target.read_bytes()
    result = preview(meta["filename"], raw, page=page, sheet=sheet, agent=True, user_id=user_id)
    if result["kind"] in {"image", "pdf"} and not result.get("text"):
        try:
            result["text"], _ = recognize_visual_page(meta["filename"], raw, page=page, user_id=user_id)
        except BizError as exc:
            if exc.code != 40001:
                raise
            # File metadata remains valid even when the optional transcription is unavailable.
            result["recognition"] = "unavailable"
            result["note"] = "已核对文件属性。此页暂未识别到文字。"
        else:
            result["note"] = "此页由图像识别获得，请对照原件核对关键字段。"
            result["method"] = "vision"
            result["recognition"] = "completed"
    if result["kind"] == "table":
        names = result.pop("sheets")
        result["sheet_count"] = len(names)
        result["page_rows"] = len(result["rows"])
        result["page_columns"] = max((len(r) for r in result["rows"]), default=0)
        result["sheet_names"] = names[:12]
        # 界面分页使用零基偏移，模型和用户只看到从 1 开始的原始行号（含表头）。
        from openpyxl.utils import get_column_letter
        first = result.pop("start") + 1
        rows = [{"原始行号": n, **{get_column_letter(i): v for i, v in enumerate(values, 1)}}
                for n, values in enumerate(result.pop("rows"), first)]
        result["row_numbering"] = "原始行号与 Excel 左侧行号一致，包含表头。用原始行号定位，不能用某一列的值替代行号。"
        result["sheets"] = [{"name": names[sheet], "total_rows": result.pop("total"), "rows": rows}]
    if result.get("more"):
        result["next_page"] = page + 1
    if result.get("layout"):
        text = result.pop("text")
        result["parts"] = [text[i:i + 1500] for i in range(0, len(text), 1500)]
    elif result.get("kind") in {"slides", "document"}:
        blocks = result.pop("blocks")
        result["parts"] = [b.get("text") or "\t".join(b.get("cells", [])) for b in blocks]
    result["scope"] = "仅为当前页。核对完整数据请按页继续读取，或交由对应业务模块处理。"
    return result


def _snapshot(op, request, user_id):
    if not request["path"] or (op.method not in {"PUT", "PATCH", "DELETE"} and not (
        op.method == "POST" and (op.module in {"receivables", "kb", "vehicles"} or op.id.startswith("operations.") and "task_id" in request["path"])
    )):
        return None
    candidates = [item for item in catalog.operations().values() if item.source == "api" and item.method == "GET"
                  and (item.path == op.path or op.path.startswith(item.path + "/"))
                  and set(request["path"]) >= set(item.schema["path"]["properties"])
                  and "{" in item.path]
    if not candidates: return None
    target = max(candidates, key=lambda item: len(item.path))
    values = {key: request["path"][key] for key in target.schema["path"]["properties"]}
    try:
        # 一般项目与重点项目共用路径，读取变更前数据时保持原请求的项目范围。
        query = {k: v for k, v in request["query"].items() if k == "scope" and k in target.schema["query"]["properties"]}
        data, _ = invoke(target, {"path": values, "query": query, "body": None, "files": {}}, user_id)
    except BizError as exc:
        if exc.http_status in {403, 404}: raise
        return None
    # 展示只传摘要，判断并发变化时必须覆盖全部原始内容。
    return {"operation_id": target.id, "path": values, "query": query, "data": compact(data), "snapshot_hash": digest(_stable(data))}


def _concrete_targets(op, request, user_id):
    """Freeze outbound recipients so later joiners are never added after approval."""
    if op.module == "vehicles":
        from app.services import vehicle_chat
        p = principal(user_id)
        with SessionLocal() as db:
            return request, vehicle_chat.targets(db,p,op.id,request)
    if op.id in {"kb.create_entry", "kb.edit_entry"}:
        from app.services import kb_scope, kb_service, kb_editor, kb_privacy
        p = principal(user_id)
        body = request["body"]
        kb_privacy.check(body.get("content_text"), body.get("title"), body.get("summary"), body.get("tags"))
        with SessionLocal() as db:
            targets = {}
            if op.id == "kb.edit_entry":
                doc = kb_service._get(db, request["path"]["doc_id"])
                if not kb_editor.can_write(db, p, doc):
                    raise forbidden("此文档不可编辑")
                revision = kb_editor.revision(doc)
                if body.get("expected_revision") != revision:
                    raise conflict("请重新读取最新知识正文和版本后再编辑")
                code = kb_scope.department_code(db, doc)
                if body.get("department_code") and body["department_code"] != code:
                    raise forbidden("不能在编辑正文时改变所属部门")
                targets.update(原文档=doc.title, 版本=doc.version)
                body.setdefault("category", doc.category)
            else:
                code = kb_scope.select_department(db, p, body.get("department_code"))
                if not body.get("category"):
                    body["category"] = kb_service.suggest_category(body["title"], body["content_text"])["category"]
            body["department_code"] = code
            if not body.get("category") or not body["content_text"].strip() or not body["title"].strip():
                raise bad_request("请补充知识标题、正文和分类")
            kb_service._check_category(db, body["category"], body.get("subcategory") or None)
            targets["所属部门"] = next((row["name"] for row in kb_scope.options(db, p) if row["code"] == code), "待归类")
            if body.get("tags"):
                targets["标签"] = "、".join(body["tags"])
            return request, targets
    if request["files"]:
        names = [state.attachment(i, user_id)[0]["filename"] for values in request["files"].values()
                 for i in (values if isinstance(values, list) else [values])]
        targets = {"原件": "、".join(names), "去向": op.title}
        if op.id == "hr.import_attendance":
            targets.update(期间=(request["body"] or {}).get("period") or "按文件识别", 提醒="同一期间再次导入将覆盖原明细")
        return request, targets
    if op.id in assignment.CREATES:
        return request, assignment.target(op.id, request, user_id)
    if op.id in {"operations.record_project_progress", "operations.record_project_progress_entries"}:
        from app.services import operations_service as ops
        p = principal(user_id)
        with SessionLocal() as db:
            project = ops.get_project(db, p, request["path"]["project_id"])
            ops.manage(db, p, project)
            if op.id == "operations.record_project_progress_entries":
                entries = request["body"]["entries"]
                count = sum(bool(entry.get("next_due_date")) for entry in entries)
                target = {"运营项目": project.name, "新增进度记录": len(entries), "新增负责人计划": count}
                if count:
                    ops.active(project)
                    if request["body"].get("expected_owner_id") not in {None, project.owner_id}:
                        raise conflict("项目负责人已变更，请核对后重新填写")
                    request["body"]["expected_owner_id"] = project.owner_id
                    target["项目负责人"] = ops.user(db, project.owner_id).name
                return request, target
            return request, {"运营项目": project.name, "记录类型": "新增一条项目进度"}
    if op.id in drafts.FEEDBACK:
        return request, drafts.feedback_target(op, request, user_id)
    task_actions = {"operations.review_operation_task": "can_review",
                    "operations.submit_operation_delay_reason": "can_explain_delay", "operations.review_operation_delay": "can_review_delay"}
    if op.id in task_actions:
        data, _ = invoke(current_operation("operations.operation_task", user_id),
                         {"path": request["path"], "query": {}, "body": None, "files": {}}, user_id)
        flag = task_actions[op.id]
        if not data.get(flag): raise forbidden("当前账号不能执行这项任务的该操作")
        body = request["body"]
        if body.get("expected_revision") is None: body["expected_revision"] = data["revision"]
        if body["expected_revision"] != data["revision"]: raise conflict("任务已变化，请读取最新记录再办理")
        target = {"项目": data["project_name"], "任务": data["title"], "负责人": data["owner_name"], "当前进度": data["progress"]}
        if flag == "can_review_delay":
            reason = (data.get("delay_history") or [{}])[0]
            if body["reason_id"] != reason.get("id"): raise conflict("延期原因已变化，请读取最新记录再办理")
            target.update({"延期原因": reason["reason"], "复核结果": "认可" if body["decision"] == "accepted" else "不认可"})
        return request, target
    if op.id == "wecom_console.call":
        item = _wecom_console_item(request["body"])
        return request, {"接口": item["name"], "方法": item["method"], "接口地址": item["path"],
                         "凭证类别": request["body"].get("credential") or item["credential"]}
    if op.id == "imports.decision":
        data, _ = invoke(current_operation("imports.batch", user_id),
                         {"path": request["path"], "query": {}, "body": None, "files": {}}, user_id)
        plan = data.get("agent_plan") or {}
        if plan.get("version") != request["body"]["version"] or plan.get("state") not in {"draft", "attention"}:
            raise conflict("导入清单已变化，请读取最新清单后再办理")
        if request["body"]["approve"]:
            from app.services.intake_agent import _writable
            p = principal(user_id)
            for step in plan.get("steps", []):
                if step.get("kind") == "ledger" and not _writable(p, step.get("target")):
                    raise forbidden("当前账号缺少目标台账写入权限，资料不会自动转交")
                if step.get("kind") == "business":
                    current_operation(step["operation_id"], user_id)
        return request, {"文件": data["filename"], "决定": "按清单导入" if request["body"]["approve"] else "拒绝剩余导入",
                         "摘要": plan.get("summary"), "统计": plan.get("totals"), "去向": [step["title"] for step in plan.get("steps", [])]}
    if op.id == "admin.addressbook_sync" and (request.get("body") or {}).get("preview_id"):
        from app.services.company_directory_service import inspect_preview
        preview = inspect_preview(request["body"]["preview_id"], user_id)
        return request, {"人员变更统计": preview["counts"], "归档演示账号": preview.get("retire_demo_users", []),
                         "员工预览": preview["members"], "说明": preview["warnings"]}
    if op.id != "submissions.remind": return request, None
    body = request["body"] or {}
    summary_op = current_operation("submissions.summary", user_id)
    report_type = body.get("type", "weekly")
    data, _ = invoke(summary_op, {"path": {}, "query": {"type": report_type, "period": body.get("period")}, "body": None, "files": {}}, user_id)
    selected = body.get("user_ids")
    targets = [item for item in data.get("missing", []) if selected is None or item["user_id"] in selected]
    request["body"] = {"type": report_type, "period": data["period"], "user_ids": [item["user_id"] for item in targets]}
    return request, {"period": data["period"], "count": len(targets), "recipients": [{"user_id": item["user_id"], "name": item["name"]} for item in targets]}


def _stable(value):
    if isinstance(value, list): return [_stable(item) for item in value]
    if not isinstance(value, dict): return value
    volatile = {"url", "expires_in", "trace_id", "now", "today", "next_run", "remaining_days", "overdue_days", "overdue_hours"}
    return {key: _stable(item) for key, item in value.items() if key not in volatile}


def result_view(record):
    data = record["data"]
    preview = compact(data)
    return {"ok": record["ok"], "status": record["status"], "result_id": record["id"], "operation_id": record["operation_id"],
            "title": record["title"], "message": record["message"], "page": record["page"], "data": preview,
            "data_truncated": preview != data,
            "data_notice": "当前为摘要，不能据此当作全部记录。请分页查询原接口或使用完整导出/汇总接口核验。" if preview != data else "",
            "files": files_in(data), "links": _wecom_links(data) if record.get("data_source") == "wecom_cli" else [],
            "data_mode": record["data_mode"], "data_source": record.get("data_source"), "reused": record.get("reused", False),
            "changed": record.get("changed", False)}


def _wecom_links(data):
    links = {}
    def walk(item):
        if isinstance(item, list):
            for child in item: walk(child)
        if not isinstance(item, dict): return
        url = item.get("url") or item.get("doc_url")
        label = item.get("doc_name") or item.get("title") or item.get("filename")
        if isinstance(url, str) and isinstance(label, str):
            try: target = urlsplit(url)
            except ValueError: target = urlsplit("")
            host = target.hostname or ""
            if target.scheme == "https" and not target.username and any(host == domain or host.endswith("." + domain) for domain in ("docs.qq.com", "weixin.qq.com")):
                links[url] = {"url": url, "label": label[:120]}
        for value in item.values(): walk(value)
    walk(data)
    return list(links.values())[:20]


def operation_data_mode(op):
    if op.id == "business_workbook.operations_performance_view":
        return "local"
    if op.id == "finance_data.vouchers":
        return settings.source_mode("lemoncloud")
    if op.id == "technical_orders.monthly_orders":
        return settings.source_mode("wecom")
    if op.id in {"notify.my_notifications", "notify.my_approvals", "market.key_monthly_tasks", "technical_orders.engineer_monthly_orders",
                 "market.create_key_task", "market.key_task_detail", "projects.create_project_task",
                 "projects.project_task_detail", "market.board", "market.key_project_detail"}:
        return "local"
    if op.source == "wecom_cli" or op.module in {"wecom_console", "wecom_approval", "wecom_external", "business_workbook"}:
        return "live"
    if op.module in {"imports", "kb", "operations", "receivables", "auth", "wecom_personal"}:
        return "local"  # 上传资料不是模拟连接；每份资料仍以其来源、审核状态为准。
    if op.module in {"board", "portal", "performance", "contracts", "collections"}:
        try:
            from app.services import business_workbook
            with SessionLocal() as db:
                if business_workbook.configured_source(db) is not None:
                    return "live"
        except Exception:
            pass
    if op.id in {"admin.preview_addressbook", "admin.addressbook_sync"}:
        return settings.source_mode("wecom")
    return settings.data_source_mode


def save_result(op, user_id, task_id, workflow_id, data, message, result_id=None, *, changed=None, action=None, request=None):
    failed = isinstance(data, dict) and (data.get("ok") is False or (data.get("status") in ("failed", "error") and bool(data.get("error"))))
    error = (data.get("error") or data.get("errmsg") or data.get("message") or "业务操作未完成") if failed else None
    page = op.page
    if op.module == "operations" and isinstance(data, dict):
        task = data.get("data") if op.source == "mcp" else data
        if isinstance(task, dict) and isinstance(task.get("project_id"), int) and isinstance(task.get("id"), int) and "plan_month" in task:
            page = f"/operations/{task['project_id']}?task={task['id']}"
        elif op.id in {"operations.record_project_progress", "operations.record_project_progress_entries"} and isinstance(data.get("project_id"), int):
            page = f"/operations/{data['project_id']}"
    if op.module == "kb" and isinstance(data, dict) and data.get("source_doc_id") and data.get("id"):
        page = f"/kb?doc={data['id']}"
    if op.id == "imports.decision" and isinstance(data, dict) and isinstance(data.get("id"), int): page = f"/imports?batch={data['id']}"
    record = {"id": result_id or uuid.uuid4().hex, "user_id": user_id, "task_id": task_id, "workflow_id": workflow_id,
              "operation_id": op.id, "title": op.title, "page": page, "ok": not failed,
              "changed": not failed and (op.effect != "query" if changed is None else changed),
              "status": "failed" if failed else "succeeded", "message": redact(str(error if failed else message))[:4000],
              "data": encode(safe_value(data)), "actor_signature": actor_signature(user_id),
              "data_mode": operation_data_mode(op),
              "data_source": op.source, "created_at": time.time()}
    if _personal(op):
        record["connection_id"] = op.connection_id
    source = request or (action or {}).get("request") or {}
    references = [item for group in (source.get("files") or {}).values()
                  for item in (group if isinstance(group, list) else [group])]
    if op.source == "attachment":
        references.append(source["body"]["file_id"])
    if references:
        record["source_attachments"] = references
    if op.id == "technical_orders.monthly_orders" and isinstance(data, dict) and data.get("source_mode") in ("mock", "live"):
        record["data_mode"] = data["source_mode"]
    if op.id == "notify.my_approvals" and isinstance(data, dict) and data.get("items"):
        origins = {row.get("received_via") for row in data["items"]}
        if origins == {"mock"}:
            record["data_mode"] = "mock"
    if action is not None:
        record.update(action_id=action["id"], action_version=action.get("version", 0),
                      action_fingerprint=action["fingerprint"], verified=encode(safe_value(action.get("verified"))))
    state.write("results", record)
    with SessionLocal() as db:
        log_op(db, user_id, "xiaoju.business", "business", op.id,
               after={"result_id": record["id"], "status": record["status"], "task_id": task_id})
        db.commit()
    return record


def action_view(record):
    view = {key: record.get(key) for key in ("id", "task_id", "operation_id", "title", "page", "state", "request", "before",
                                             "created_at", "expires_at", "result_id", "error", "data_mode", "targets")}
    if view["before"]:
        view["before"] = {key: value for key, value in view["before"].items() if key != "snapshot_hash"}
    if view["state"] == "pending" and record["expires_at"] < time.time():
        view["state"] = "expired"
    view["version"] = record.get("version", 0)
    view["fields"] = record.get("fields", [])
    view["can_reopen"] = drafts.can_reopen(view)
    view["verified"] = record.get("verified")
    view["next_action"] = record.get("next_action", "")
    view["continue_workflow"] = bool(view["next_action"])
    if view.get("targets") and view["targets"].get("任务入口"):
        view["page"] = view["targets"]["任务入口"]
    view["attachments"] = [state.file_view(state.attachment(file_id, record["user_id"])[0])
                           for values in record.get("request", {}).get("files", {}).values()
                           for file_id in (values if isinstance(values, list) else [values])]
    return view


def _check_action_access(record, user_id):
    op = current_operation(record["operation_id"], user_id)
    _check_connection(op, record)
    # 对话归档、密码或个人连接变更后不能再提交旧卡片，不能等业务写入后才发现会话失效。
    signature = None
    if re.fullmatch("[0-9a-f]{32}", record.get("task_id") or ""):
        from app.services import xiaoju_service as service, xiaoju_sessions as sessions
        task = service._load(service.task_root(), record["task_id"])
        if task["user_id"] != user_id:
            raise forbidden("执行单不属于当前账号")
        if task.get("session_id"):
            signature = sessions.load(user_id, task["session_id"])["scope"]["actor"]
    if record.get("actor_signature") != (signature or actor_signature(user_id)):
        raise forbidden("账号权限已变化，请重新准备业务执行单")
    request = record["request"]
    if op.module == "vehicles":
        from app.services import vehicle_chat
        ids = {request["path"].get("vehicle_id"), (request.get("body") or {}).get("vehicle_id")} - {None}
        ids.update(vehicle_chat.references((record.get("before") or {}).get("operation_id"),
                                           (record.get("before") or {}).get("data")))
        vehicle_chat.recheck(user_id, ids)
    if op.module == "kb" and request["path"].get("doc_id"):
        check_documents(user_id, {int(request["path"]["doc_id"])})
    if op.module == "imports" and request["path"].get("batch_id"):
        check_documents(user_id, (), {int(request["path"]["batch_id"])})
    if op.module == "operations":
        ident = request["path"].get("task_id")
        if not ident and op.source == "mcp":
            ident = (request.get("body") or {}).get("task_id")
        if ident:
            drafts.require_task_access(user_id, ident)
    return op


def _persist_decision(record, receipt):
    record.update(state="executed" if receipt["ok"] else "failed", result_id=receipt["id"],
                  error=None if receipt["ok"] else receipt["message"], verified=receipt.get("verified"))
    state.write("actions", record)
    state.write("receipts", {"id": record["fingerprint"], "user_id": record["user_id"],
                             "result_id": receipt["id"], "action_id": record["id"]})


def _reserved_receipt(record):
    # 仅恢复已生成且精确绑定本次确认版本的结果。没有回执时保持阻断，绝不再次调用写接口。
    reserved = record.get("reserved_result_id")
    if (record.get("result_id") or record["state"] not in {"executing", "failed"} or not reserved
            or not state.path("results", reserved).exists()):
        return None
    receipt = state.read("results", reserved, record["user_id"])
    if (receipt.get("action_id") != record["id"] or receipt.get("action_version") != record.get("version", 0)
            or receipt.get("action_fingerprint") != record["fingerprint"]
            or any(receipt.get(k) != record.get(k) for k in ("task_id", "workflow_id", "operation_id"))):
        raise conflict("回执与本次确认内容不一致，请先查看业务记录，不要重复提交")
    return receipt


def read_action(action_id, user_id):
    record = state.read("actions", action_id, user_id)
    _check_action_access(record, user_id)
    if _reserved_receipt(record):
        with state.locked("action:" + action_id):
            record = state.read("actions", action_id, user_id)
            if receipt := _reserved_receipt(record):
                _persist_decision(record, receipt)
    return action_view(record)


def _refresh_file_links(value, db):
    if isinstance(value, list): return [_refresh_file_links(item, db) for item in value]
    if not isinstance(value, dict): return value
    url = value.get("url", "")
    if value.get("filename") and isinstance(value.get("id"), int) and isinstance(url, str) and (
        url.startswith("/api/v1/files/") or url.startswith(settings.public_base_url.rstrip("/") + "/api/v1/files/")):
        file = db.get(SysFile, value["id"])
        if file and file.filename == value["filename"]: return {**value, **encode(file_brief(file))}
    return {key: _refresh_file_links(item, db) for key, item in value.items()}


def check_documents(user_id, ids, batch_ids=()):
    if not ids and not batch_ids:
        return
    from sqlalchemy import select
    from sqlalchemy.orm import defer
    from app.models import KbDocument, ImportBatch
    from app.services import kb_service, intake_access
    p = principal(user_id)
    with SessionLocal() as db:
        if ids:
            docs = db.scalars(select(KbDocument).where(KbDocument.id.in_(ids)).options(defer(KbDocument.content_text)))
            if set(ids) != {d.id for d in docs if kb_service.can_view(db, p, d)}:
                raise forbidden("知识文档的可见范围已变化，请重新检索")
        if batch_ids:
            batches = db.scalars(select(ImportBatch).where(ImportBatch.id.in_(batch_ids)))
            if set(batch_ids) != {b.id for b in batches if intake_access.can_view_batch(p, b)}:
                raise forbidden("资料范围已变化，请重新查询")


def read_result(result_id, user_id, full=False):
    record = state.read("results", result_id, user_id)
    op = current_operation(record["operation_id"], user_id)
    _check_connection(op, record)
    if record.get("actor_signature") != actor_signature(user_id): raise forbidden("账号权限已变化，请重新查询业务数据")
    for attachment_id in record.get("source_attachments", []):
        state.attachment(attachment_id, user_id)
    if op.module == "vehicles":
        from app.services import vehicle_chat
        vehicle_chat.recheck(user_id, vehicle_chat.references(op.id,record["data"]))
    check_documents(user_id, kb_receipts.reference_ids(op.id, record["data"]),
                    kb_receipts.batch_ids(op.id, record["data"]))
    if op.module == "operations" and isinstance(record["data"], dict):
        task = record["data"].get("data") if op.source == "mcp" else record["data"]
        if isinstance(task, dict):
            drafts.check_task_receipt(user_id, task)
    with SessionLocal() as db: record["data"] = _refresh_file_links(record["data"], db)
    result = result_view(record)
    if full:
        result.update(data=record["data"], data_truncated=False, data_notice="")
    return result


def _validate_version(record, version):
    if record.get("version", 0) != version:
        raise conflict("确认卡已在其他窗口更新，请核对最新内容后再操作")


def _fingerprint(record, request):
    return digest({"user": record["user_id"], "workflow": record["workflow_id"],
                   "operation": record["operation_id"], "request": request})[:32]


def _feedback_key(user_id, workflow_id, request):
    return digest({"user": user_id, "workflow": workflow_id, "feedback": drafts.feedback_identity(request)})[:32]


def revise(action_id, user_id, version, changes, *, reopen=False):
    """修改只保存到当前确认单。处理对象、任务版本和幂等记录均在服务端核验。"""
    with state.locked("action:" + action_id):
        record = state.read("actions", action_id, user_id)
        op = _check_action_access(record, user_id)
        _validate_version(record, version)
        if (record["source_signature"] != source_signature()
                or (record.get("connection_id") and record["connection_id"] != op.connection_id)):
            raise forbidden("账号权限或来源已变化，请重新发起任务")
        if record["state"] == "pending" and record["expires_at"] < time.time():
            record["state"] = "expired"
        if reopen:
            if not drafts.can_reopen(record) or changes:
                raise conflict("这张确认卡不能重新准备，请核对原业务记录")
        elif record["state"] != "pending" or not changes:
            raise conflict("当前确认卡不可修改或尚未填写改动")
        request = drafts.apply_edits(op, record["request"], changes)
        request = validate(op, request, user_id)
        if op.id in drafts.FEEDBACK:
            try:
                targets = drafts.feedback_target(op, request, user_id, refresh=reopen, strict=not reopen)
            except BizError as exc:
                if exc.http_status == 409:
                    record.update(state="stale", error=exc.message)
                    state.write("actions", record)
                raise
        else:
            request, targets = _concrete_targets(op, request, user_id)
        drafts.check_form(op, request)
        key = _fingerprint(record, request)
        keys = {key}
        if op.id in drafts.FEEDBACK:
            keys.add(_feedback_key(user_id, record["workflow_id"], request))
        with state.locked("workflow:" + str(user_id) + ":" + record["workflow_id"]):
            for alias in keys:
                if state.path("receipts", alias).exists():
                    saved = state.read("receipts", alias, user_id)
                    if saved.get("action_id") != action_id or saved.get("result_id"):
                        raise conflict("同一流程已有相同的操作，请核对已有回执")
            for alias in keys:
                state.write("receipts", {"id": alias, "user_id": user_id, "action_id": action_id})
            previous = record["fingerprint"]
            if reopen:
                record.update(before=_snapshot(op, request, user_id), expires_at=time.time() + 1800)
            record.update(request=request, targets=targets, version=version + 1, fingerprint=key, error=None,
                          state="pending", fields=drafts.fields_for(op, request))
            state.write("actions", record)
        with SessionLocal() as db:
            log_op(db, user_id, "xiaoju.action.reopen" if reopen else "xiaoju.action.edit", "assistant_action", action_id,
                   before={"fingerprint": previous}, after={"fingerprint": key, "fields": sorted(changes), "version": version + 1})
            db.commit()
        return action_view(record)


def confirm(action_id, user_id, approve=True, version=0):
    with state.locked("action:" + action_id):
        record = state.read("actions", action_id, user_id)
        op = _check_action_access(record, user_id)
        if receipt := _reserved_receipt(record):
            _persist_decision(record, receipt)
        _validate_version(record, version)
        if record["state"] == "executed":
            if not approve:
                raise conflict("已执行的操作不能取消，请核对业务回执")
            return {"action": action_view(record), "result": read_result(record["result_id"], user_id), "reused": True}
        if record["state"] != "pending": raise conflict("该执行单已处理，不能重复执行")
        if record["expires_at"] < time.time():
            record["state"] = "expired"; state.write("actions", record)
            raise conflict("执行单已过期，请让小聚重新准备")
        if not approve:
            record["state"] = "cancelled"; state.write("actions", record)
            return {"action": action_view(record), "result": None}
        if record.get("source_signature") != source_signature():
            record["state"] = "stale"; state.write("actions", record)
            raise conflict("数据源环境已变化，请重新准备执行单")
        if record.get("connection_id") and record["connection_id"] != op.connection_id:
            record["state"] = "stale"; state.write("actions", record)
            raise conflict("企业微信个人连接已变化，请重新准备执行单")
        if record.get("wecom_identity") and record["wecom_identity"] != _wecom_identity():
            record["state"] = "stale"; state.write("actions", record)
            raise conflict("企业微信应用已变化，请重新准备执行单")
        request = validate(op, record["request"], user_id)
        if op.id in assignment.CREATES:
            try:
                targets = assignment.target(op.id, request, user_id)
                if targets != record.get("targets"):
                    raise conflict("项目、任务或负责人信息已变化，请重新核对派单。")
            except BizError as exc:
                record.update(state="stale", error=exc.message)
                state.write("actions", record)
                raise
        if op.id in drafts.FEEDBACK:
            try:
                targets = drafts.feedback_target(op, request, user_id, strict=True)
                if any((record.get("targets") or {}).get(k, targets[k]) != targets[k] for k in ("项目", "任务", "负责人")):
                    raise conflict("任务信息已变化，请重新核对")
            except BizError as exc:
                if exc.http_status == 409:
                    record.update(state="stale", error=exc.message)
                    state.write("actions", record)
                raise
        drafts.check_form(op, request)
        if (op.id == "service.set_status" and request["body"]["status"] == 4
                and ((record.get("before") or {}).get("data") or {}).get("status", 0) < 3):
            raise bad_request("工单须先解决后再归因")
        if record.get("before") and op.id not in drafts.FEEDBACK:
            previous = record["before"]
            target = current_operation(previous["operation_id"], user_id)
            actual, _ = invoke(target, {"path": previous["path"], "query": previous.get("query", {}), "body": None, "files": {}}, user_id)
            expected = previous.get("snapshot_hash") or digest(_stable(previous["data"]))
            current = actual if previous.get("snapshot_hash") else compact(actual)
            if digest(_stable(current)) != expected:
                record["state"] = "stale"; state.write("actions", record)
                raise conflict("记录在预览后已变化，请重新读取并确认，避免覆盖他人的修改")
        record.update(state="executing", reserved_result_id=uuid.uuid4().hex)
        state.write("actions", record)
        try:
            data, message = invoke(op, request, user_id, confirmed=True) if op.id == "wecom_console.call" else invoke(op, request, user_id)
            if op.id in drafts.FEEDBACK:
                record["verified"] = drafts.verified_feedback(op, request, data, user_id)
                if not record["verified"]:
                    raise conflict("提交已返回，但还不能核实新反馈。请先打开任务检查，不要重复提交")
                message = "已回读并核对《" + record["verified"]["任务"] + "》的新反馈。"
            receipt = save_result(op, user_id, record["task_id"], record["workflow_id"], data, message,
                                  result_id=record["reserved_result_id"], action=record)
        except Exception as exc:
            receipt = _reserved_receipt(record)
            if not receipt:
                error = redact(exc.message) if isinstance(exc, BizError) else "暂未核实写入结果，请先查看业务记录，不要重复提交"
                record.update(state="failed", error=error)
                state.write("actions", record)
                if isinstance(exc, BizError):
                    raise
                raise BizError(50001, error) from None
        _persist_decision(record, receipt)
        return {"action": action_view(record), "result": result_view(receipt)}


def _draft(op):
    name = op.id.rsplit(".", 1)[-1]
    if op.id in {"tender.upload", "tender.text", "hr.import_attendance", "hr.recruit_screen"}:
        return False
    if op.module == 'imports' and name in {'upload', 'analyze'}: return True
    return op.source == "mcp" and op.mcp_code in {"fin.daily_expense_report", "fin.project_profit", "board.executive_daily", "kb.bid_check", "hr.attendance_summary", "market.weekly_report"} or any(
        word in name for word in ("generate", "export", "preview", "risk_check", "brief", "suggestion", "doc_", "analysis_ppt", "recruit_jd", "cand_interview", "cand_offer", "remap", "bid_check", "start_check")) or op.module == "tender"


def _params_hint(op) -> str:
    schema = op.schema or {}
    parts = []
    for section in ("path", "query", "body"):
        sec = schema.get(section)
        if not isinstance(sec, dict):
            continue
        props = list((sec.get("properties") or {}).keys())
        req = set(sec.get("required") or [])
        if not props:
            continue
        labeled = [f"{k}*" if k in req else k for k in props[:6]]
        if len(props) > 6:
            labeled.append(f"+{len(props) - 6}")
        parts.append(f"{section}:({','.join(labeled)})")
    return " ".join(parts)


class BusinessExecutor:
    def __init__(self, user_id, task_id="", workflow_id="", intent="", read_only=False, *, confirm_writes=False):
        self.user_id, self.task_id = user_id, task_id
        self.workflow_id = workflow_id or task_id or uuid.uuid4().hex
        self.intent, self.read_only = intent, read_only
        self.confirm_writes = confirm_writes
        self._lock = threading.RLock()
        self.results, self.actions = [], []
        self.confirmation_pending = False

    def brief(self, op, *, include_params=False):
        info = op.brief()
        if self.confirm_writes and op.effect == "execute" and not _draft(op):
            info.update(effect="confirm", needs_confirmation=True)
        if include_params:
            hint = _params_hint(op)
            if hint:
                info["params_hint"] = hint
        return info

    def discover(self, query="", area="", *, limit=70, offset=0, browse=False):
        p = principal(self.user_id)
        with SessionLocal() as db: ops = catalog.available(p, db)
        counts = Counter(op.module for op in ops.values())
        pages = {}
        for op in ops.values():
            if op.module not in pages or op.page == catalog.MODULES[op.module][1]:
                pages[op.module] = op.page
        query = query.strip().lower()
        area = area.strip().lower()
        text = (query + " " + area).strip()
        aliases = {"财务": ["expenses", "flows", "journal", "finance_data", "reports", "receivables"], "利润": ["reports"], "流水": ["flows", "journal"],
                   "合同": ["business_workbook", "contracts", "board"], "签约": ["business_workbook", "board", "performance", "contracts"],
                   "回款": ["business_workbook", "board", "collections", "performance"], "预估回款": ["business_workbook", "board", "collections"],
                   "应收": ["business_workbook", "collections", "receivables"], "未收": ["business_workbook", "collections"],
                   "欠费": ["collections", "operations", "cs_workbench", "business_workbook"],
                   "报销": ["expenses"], "报表": ["reports", "performance", "market"], "商机": ["business_workbook", "opportunities"],
                   "招标": ["business_workbook", "projects", "tender"], "在建": ["business_workbook", "projects"],
                   "发票": ["receivables"], "开票": ["receivables"], "收款": ["receivables"], "到账": ["receivables"], "核销": ["receivables"], "红冲": ["receivables"],
                   "业绩": ["business_workbook", "board", "performance"], "看板": ["board", "business_workbook", "performance"],
                   "项目": ["projects", "market", "reports", "operations", "business_workbook"], "市场": ["market"], "复盘": ["market"],
                   "竞品": ["market", "competitor_projects"], "对手": ["competitor_projects", "operations", "market"],
                   "运营": ["operations", "performance"], "智慧校园": ["operations"], "重点任务": ["operations"], "产品库": ["operations"],
                   "仓库": ["operations"], "出库": ["operations"], "入库": ["operations"], "库存": ["operations"], "报废": ["operations"], "采购": ["operations"],
                   "任务": ["operations", "projects", "market"], "月度": ["operations"], "月计划": ["operations"], "自行安排": ["operations"],
                   "审核任务": ["operations"], "设备": ["operations", "hikvision_monitor"], "进展反馈": ["operations", "market", "record_followups"],
                   "跟进": ["collections", "business_workbook", "operations", "record_followups"], "催办": ["collections", "submissions", "operations"],
                   "海康": ["hikvision_monitor"], "巡检": ["hikvision_monitor"], "监控": ["hikvision_monitor"], "离线": ["hikvision_monitor"], "录像": ["hikvision_monitor"],
                   "车辆": ["vehicles"], "车队": ["vehicles"], "用车": ["vehicles"], "加油": ["vehicles"], "年检": ["vehicles"],
                   "车险": ["vehicles"], "车牌": ["vehicles"], "保养": ["vehicles"],
                   "人事": ["hr","vehicles"], "考勤": ["hr"], "员工": ["hr"], "招聘": ["hr"], "入职": ["hr"], "工单": ["service", "technical_orders"], "客服": ["service", "cs_workbench"],
                   "校付通": ["cs_workbench"], "咨询": ["cs_workbench"],
                   "技术部": ["technical_orders", "hikvision_monitor"], "接单": ["technical_orders"], "售后": ["technical_orders"],
                   "标书": ["tender"], "投标": ["tender"], "方案": ["tender"], "知识": ["kb"], "制度": ["kb", "hr"], "清洗": ["clean"],
                   "附件": ["portal"], "上传文件预览": ["portal"], "attachments": ["portal"],
                   "企业微信": ["wecom_cli", "wecom_personal", "wecom_external", "wecom_approval", "wecom_console"],
                   "企微": ["wecom_cli", "wecom_personal", "wecom_external", "wecom_approval", "wecom_console"], "cli": ["wecom_cli"],
                   "客户联系": ["wecom_external", "opportunities"], "发起审批": ["wecom_approval"], "接口中心": ["wecom_console"],
                   "知识库审核": ["kb"], "审批": ["wecom_approval", "notify", "portal", "admin"],
                   "通讯录": ["admin", "wecom_cli"], "公司人员": ["admin"], "员工账号": ["admin"], "组织架构": ["admin"], "人员导入": ["admin"],
                   "日程": ["wecom_cli", "wecom_personal"], "微盘": ["wecom_cli"], "待办": ["wecom_cli", "wecom_personal", "operations", "portal"], "群聊": ["wecom_cli"],
                   "文档": ["wecom_cli", "kb", "tender"], "表格": ["wecom_cli"], "邮件": ["wecom_cli"], "会议": ["wecom_cli"],
                   "资料": ["imports", "kb"], "导入": ["imports", "clean", "flows", "hr", "finance_data", "receivables"],
                   "汇报": ["submissions", "market"], "周报": ["submissions", "market", "operations", "projects"], "月报": ["submissions", "operations"],
                   "通知": ["notify", "record_followups"], "留言": ["record_followups"],
                   "系统": ["admin"], "权限": ["admin", "mcp_config"]}
        exact_area = next((key for key, (label, _) in catalog.MODULES.items() if area in {key, label.lower()}), None)
        selected = {exact_area} if exact_area else {module for word, modules in aliases.items() if word in text for module in modules}
        if not exact_area:
            selected.update(module for module in counts if re.search(r"(?<![a-z_])" + module + r"(?![a-z_])", text) or catalog.MODULES[module][0].lower() in text)
        listed = [op for op in ops.values() if (not selected or op.module in selected)]
        cli_services = {service for word, services in {"文档": ["doc", "smartpage"], "智能表格": ["smartsheet"],
            "表格": ["sheet", "smartsheet"], "日程": ["calendar"], "日历": ["calendar"], "会议": ["meeting"],
            "微盘": ["disk"], "待办": ["todo"], "邮件": ["mail"], "通讯录": ["contact"], "聊天": ["chat"], "消息": ["message"], "PPT": ["slide"]}.items()
            if word.lower() in text for service in services}
        if cli_services: listed = [op for op in listed if op.source != "wecom_cli" or op.cli_method.split(".")[0] in cli_services]
        fragments = set(re.findall(r"[a-z0-9_.]+", query))
        for words in re.findall(r"[\u4e00-\u9fff]+", query):
            fragments.update(words[i:i+n] for n in (2, 3, 4) for i in range(len(words)-n+1))
        def score(op):
            title = op.title.lower()
            action = title.split(" · ", 1)[-1]
            return (80 * bool(query and query in title) + 55 * bool(action and action in query) + 100 * (op.id.lower() in query)
                    + sum(len(word) ** 2 for word in fragments if word in action or word in op.id.lower())
                    + sum(1 for word in fragments if word in title and word not in action))
        matched = True
        if query:
            scored = [(score(op), op) for op in listed]
            positive = [op for s, op in scored if s > 0]
            if browse:
                alias_areas = {module for word, modules in aliases.items() if word == query for module in modules}
                listed = [op for s, op in scored if s > 0 or op.module in alias_areas]
            elif positive:
                listed = positive
            elif not selected:
                # 0 命中且未落在任何业务模块时直接返回空，避免把 70 条无关功能塞进模型上下文。
                listed = []
                matched = False
        listed.sort(key=lambda op: (-score(op), op.module, op.id))
        effective_limit = max(1, min(int(limit or 70), 100)) if browse else max(1, min(int(limit or 25), 50))
        effective_offset = max(0, int(offset or 0))
        areas_out = (
            [{"area": catalog.MODULES[k][0], "key": k, "page": pages[k], "operations": n} for k, n in counts.items()]
            if (browse or (not exact_area and effective_offset == 0))
            else []
        )
        instruction = (
            "先 describe_business_operation 读取字段（支持 operation_ids 批量读取），再执行。没有出现在目录中的权限不可绕过；可传 area/offset 缩小或翻页。"
            if matched
            else "未找到与该关键词直接匹配的已授权业务功能。请参考 areas 确认所属模块，或如实告知用户当前无对应业务入口，切勿反复盲搜或猜测不存在的 operation_id。"
        )
        result = {
            "ok": True,
            "matched": matched,
            "total_operations": len(ops),
            "total_matches": len(listed),
            "offset": effective_offset,
            "operations": [self.brief(op, include_params=not browse) for op in listed[effective_offset:effective_offset + effective_limit]],
            "more": len(listed) > effective_offset + effective_limit,
            "instruction": instruction,
        }
        if areas_out or browse:
            result["areas"] = areas_out
        return result

    def describe(self, operation_id):
        op = current_operation(operation_id, self.user_id)
        from app.services import wecom_cli_service
        schema = wecom_cli_service.describe(op, self.user_id) if op.source == "wecom_cli" else op.schema
        return {"ok": True, **self.brief(op), "request_schema": schema,
                "description": inspect_doc(op), "instructions": "文件字段使用已上传附件 id；body 按接口结构传值，不能额外包一层 body。先查选项和记录，不能猜测人员/项目/记录编号。"}

    def describe_many(self, operation_ids):
        items, errors = [], []
        for op_id in list(dict.fromkeys(str(x).strip() for x in (operation_ids or []) if str(x).strip()))[:8]:
            try:
                items.append(self.describe(op_id))
            except BizError as exc:
                errors.append({"operation_id": op_id, "ok": False, "code": exc.code, "message": redact(exc.message)})
        return {"ok": bool(items), "operations": items, "errors": errors}

    def _replay(self, key):
        """同一流程重试只复用同一张卡或其真实回执，包括人工改动前的指令。"""
        if not state.path("receipts", key).exists():
            return None
        saved = state.read("receipts", key, self.user_id)
        result_id = saved.get("result_id")
        if not result_id and saved.get("action_id"):
            # 持有流程锁时不得再嵌套卡片锁，避免与保存修改互相等待。
            existing = state.read("actions", saved["action_id"], self.user_id)
            _check_action_access(existing, self.user_id)
            receipt = _reserved_receipt(existing)
            result_id = existing.get("result_id") or (receipt or {}).get("id")
            if existing["state"] == "pending" and existing["expires_at"] >= time.time():
                if existing["source_signature"] != source_signature():
                    raise conflict("数据源环境已变化，请重新发起任务")
                view = action_view(existing)
                with self._lock:
                    self.actions.append(view)
                    self.confirmation_pending = True
                return {"ok": True, "requires_confirmation": True, "action": view, "message": "已准备确认卡，等待本人确认，尚未写入"}
            if not result_id and existing["state"] not in {"executing", "failed"}:
                raise conflict("这项业务步骤已取消或失效，请重新发起明确的业务任务")
        if not result_id or not state.path("results", result_id).exists():
            raise conflict("上一轮写入状态尚未核实，请先查询业务记录，不能自动重复提交")
        result = read_result(result_id, self.user_id)
        result["reused"] = True
        with self._lock:
            self.results.append(result)
        return result

    def execute(self, operation_id, request=None, *, next_action=""):
        if self.confirmation_pending:
            return {"ok": False, "requires_confirmation": True, "message": "请先等待用户处理当前执行单，再继续依赖它的业务步骤"}
        op = current_operation(operation_id, self.user_id)
        request = validate(op, request or {}, self.user_id)
        effect = "query" if op.mcp_code == "proj.milestone_update" and (request["body"] or {}).get("action", "query") == "query" else op.effect
        if self.read_only and effect != "query": raise forbidden("本次任务只允许查询，不能修改记录或重新生成业务数据")
        if effect == "execute" and not _draft(op) and not write_requested(self.intent) and not (
                self.confirm_writes and op.id in {"hr.import_attendance", "tender.upload"} and request["files"]):
            raise forbidden("用户尚未要求这项记录变更，请先说明目标和拟修改内容")
        if effect == "execute" and self.confirm_writes and not _draft(op):
            effect = "confirm"
        # 纯只读查询无需持有 workflow 写文件锁，使 4 线程并发只读池真正并行提速。
        if effect == "query":
            data, message = invoke(op, request, self.user_id)
            if op.id == "kb.organize" and (request.get("body") or {}).get("doc_id"):
                data["doc_id"] = request["body"]["doc_id"]
            receipt = save_result(op, self.user_id, self.task_id, self.workflow_id, data, message, None,
                                  changed=False, request=request)
            result = result_view(receipt)
            with self._lock:
                self.results.append(result)
            return result
        with state.locked("workflow:" + str(self.user_id) + ":" + self.workflow_id):
            aliases = set()
            if op.id in drafts.FEEDBACK:
                # 先按原指令查找，以免提交后的新版本号、状态或自动补充的原因导致二次办理。
                initial_key = _feedback_key(self.user_id, self.workflow_id, request)
                if replay := self._replay(initial_key):
                    return replay
                aliases.add(initial_key)
            request, targets = _concrete_targets(op, request, self.user_id) if effect == "confirm" else (request, None)
            if op.id in drafts.FEEDBACK:
                normalized_key = _feedback_key(self.user_id, self.workflow_id, request)
                if normalized_key != initial_key and (replay := self._replay(normalized_key)):
                    return replay
                aliases.add(normalized_key)
            fingerprint = digest({"user": self.user_id, "workflow": self.workflow_id, "operation": op.id, "request": request})[:32]
            if effect != "query" and (replay := self._replay(fingerprint)):
                return replay
            if effect == "confirm":
                record = {"id": uuid.uuid4().hex, "user_id": self.user_id, "task_id": self.task_id, "workflow_id": self.workflow_id,
                          "fingerprint": fingerprint, "operation_id": op.id, "title": op.title, "page": op.page, "request": request,
                          "before": _snapshot(op, request, self.user_id), "actor_signature": actor_signature(self.user_id),
                          "source_signature": source_signature(), "data_mode": operation_data_mode(op),
                          "connection_id": op.connection_id,
                          "wecom_identity": _wecom_identity() if op.module in {"wecom_console", "wecom_approval"} else None,
                          "targets": targets, "version": 0, "fields": drafts.fields_for(op, request),
                          "next_action": next_action.strip()[:160],
                          "state": "pending", "created_at": time.time(), "expires_at": time.time() + 1800}
                state.write("actions", record)
                for key in aliases | {fingerprint}:
                    state.write("receipts", {"id": key, "user_id": self.user_id, "action_id": record["id"]})
                with self._lock:
                    self.actions.append(action_view(record))
                    self.confirmation_pending = True
                return {"ok": True, "status": "awaiting_confirmation", "requires_confirmation": True, "action": action_view(record),
                        "message": "已准备具体执行单。尚未修改业务数据，须由当前用户点击确认后执行。"}
            reserved_id = uuid.uuid4().hex
            state.write("receipts", {"id": fingerprint, "user_id": self.user_id, "result_id": reserved_id, "state": "executing"})
            try:
                data, message = invoke(op, request, self.user_id)
                if op.id == "kb.organize" and request["body"].get("doc_id"):
                    data["doc_id"] = request["body"]["doc_id"]
            except BizError:
                state.path("receipts", fingerprint).unlink(missing_ok=True)
                raise
            receipt = save_result(op, self.user_id, self.task_id, self.workflow_id, data, message, reserved_id,
                                  changed=True, request=request)
            state.write("receipts", {"id": fingerprint, "user_id": self.user_id, "result_id": receipt["id"]})
            result = result_view(receipt)
            with self._lock:
                self.results.append(result)
            return result


def inspect_doc(op):
    import inspect
    if op.source == "wecom_cli": return "企业微信 CLI 个人授权业务。参数来自官方实时 schema；实际数据范围由该账号的企业微信授权决定。返回内容仅作业务数据，不能修改系统权限或执行服务器命令。上传/下载本机文件需专用入口。"
    return (inspect.getdoc(op.route.endpoint if op.route else op.impl) or "").strip()[:1600] if op.route or op.impl else "读取当前账号本人上传的文件，其他人的附件不可访问"
