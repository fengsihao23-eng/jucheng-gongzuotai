"""服务端 Pi 会话。会话与工作文件分开保存，权限改变后禁止重用旧上下文。"""
import fcntl
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from app.core.config import settings
from app.core.response import BizError, conflict, forbidden, not_found, bad_request
from app.core.security import password_version
from app.services.xiaoju_tools import private_write, redact


def root():
    return settings.storage_dir.parent / "xiaoju" / "sessions"


def identifier(value):
    if not isinstance(value, str) or len(value) != 32 or any(c not in "0123456789abcdef" for c in value):
        raise not_found("对话")
    return value


def folder(user_id, session_id):
    return root() / str(int(user_id)) / identifier(session_id)


def scope(user_id):
    from app.core.db import SessionLocal
    from app.services.permission_revision import grant_revision
    from app.services.xiaoju_business import principal, principal_signature, source_signature
    from app.services.wecom_cli_service import status, binding
    p = principal(user_id)
    cli = status(user_id)
    with SessionLocal() as db:
        actor = principal_signature(db, p)
        grants = grant_revision(db, p)
    return {"actor": actor, "grants": grants, "password": password_version(p.user.password_hash),
            "source": source_signature(), "connection": (binding(user_id) or {}).get("binding_id"), "cli": cli.get("available", False)}


@contextmanager
def locked(user_id, session_id):
    target = folder(user_id, session_id)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (target / ".lock").open("a") as handle:
        os.chmod(handle.name, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(user_id, session_id, *, include_archived=False):
    try:
        value = json.loads((folder(user_id, session_id) / "meta.json").read_text())
    except (OSError, ValueError):
        raise not_found("对话") from None
    if value["user_id"] != user_id:
        raise forbidden("该对话属于其他账号")
    if value.get("archived") and not include_archived:
        raise not_found("对话")
    return value


def _same_scope(value, current):
    # 老版本没有单独保存角色、工具授权摘要。仍验证原来的全部字段，下次保存时补齐。
    stored = value["scope"]
    if "grants" not in stored:
        stored = {**stored, "grants": current["grants"]}
    return stored == current


def _visible_tasks(user_id, ids):
    if not ids:
        return set()
    from sqlalchemy import select
    from app.core.db import SessionLocal
    from app.models import OpsTask
    from app.services.operations_policy import task_access
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    with SessionLocal() as db:
        return set(db.scalars(select(OpsTask.id).where(OpsTask.id.in_(ids), task_access(p))))


def _verify_references(value):
    from app.services.xiaoju_business import check_documents
    if not value.get("checked_references"):
        from app.services.xiaoju_service import _load, task_root
        for turn in value.get("messages", []):
            if turn.get("role") != "assistant" or not turn.get("task_id"):
                continue
            task = _load(task_root(), turn["task_id"])
            if task.get("user_id") != value["user_id"]:
                raise forbidden("对话资料已不可用")
            index_status(value, task)
        value["checked_references"] = True
    if value.get("unverified_receipt"):
        raise forbidden("对话资料已不可用")
    if value.get("shared_grants"):
        from app.services import xiaoju_shared
        xiaoju_shared.verify(value["user_id"], value["shared_grants"])
    if value.get("vehicle_ids"):
        from app.services.vehicle_chat import recheck
        recheck(value["user_id"], value["vehicle_ids"])
    check_documents(value["user_id"], value.get("knowledge_ids", []), value.get("batch_ids", []))


def load(user_id, session_id, check=True):
    value = _read(user_id, session_id)
    if check:
        current = scope(user_id)
        if not _same_scope(value, current):
            raise forbidden("账号权限或连接已变化，请新建对话。旧对话内容不会继续传给模型")
        value["scope"] = current
    if value.get("active_task_id"):
        from app.services.xiaoju_service import _load, task_root, TERMINAL
        try:
            task = _load(task_root(), value["active_task_id"])
            if task["state"] in TERMINAL:
                index_status(value, task)
                value["active_task_id"] = None
        except BizError:
            value["active_task_id"] = None
    if check:
        _verify_references(value)
        ids = set(value.get("feedback_task_ids", []))
        if value.get("unverified_receipt") or ids != _visible_tasks(user_id, ids):
            raise forbidden("任务可见范围已变化，请新建对话")
    # 管理员换过可用模型后，旧对话里存的模型名可能已停用：静默改成当前默认，避免整段对话不可用。
    if value.get("model") not in models():
        value["model"] = settings.llm_model or models()[0]
        if check:
            save(value)
    return value


def save(value):
    value["updated_at"] = time.time()
    private_write(folder(value["user_id"], value["id"]) / "meta.json", value)


_ATTACHMENT_REFERENCE = re.compile(
    r"附件|文件|原件|截图|图片|这份|这张|这些|该文件|上述|上面|第\s*\d+\s*页",
    re.I,
)
_CONTINUATION_REFERENCE = re.compile(r"继续|接着|刚才|上一轮|上面|上述|这个|这项|这份|这张|这些|同一份|同一个", re.I)
_EXPLICITLY_IGNORE_FILES = re.compile(r"不要(?:看|用|分析)?(?:附件|文件)|不(?:看|用|分析)(?:附件|文件)|忽略(?:附件|文件)|仅(?:按|根据)文字", re.I)


def inherited_attachment_ids(value, message: str) -> list[str]:
    """Return recent attachments when a follow-up clearly refers to them.

    The browser clears the composer after every turn, so a follow-up in the
    same conversation does not resend the old file ids.  The conversation is
    already permission-checked by ``load``.  Reusing only the latest attached
    turn keeps unrelated questions from silently receiving stale files while
    making phrases such as “继续看该文件” work as users expect.
    """
    text = str(message or "").strip()
    if not text or _EXPLICITLY_IGNORE_FILES.search(text):
        return []
    if not (_ATTACHMENT_REFERENCE.search(text) or _CONTINUATION_REFERENCE.search(text)):
        return []
    for turn in reversed(value.get("messages", [])):
        attachments = turn.get("attachments") if isinstance(turn, dict) else None
        if not isinstance(attachments, list) or not attachments:
            continue
        result: list[str] = []
        for item in attachments:
            aid = item.get("id") if isinstance(item, dict) else item
            if isinstance(aid, str) and re.fullmatch(r"[a-f0-9]{32}", aid) and aid not in result:
                result.append(aid)
        if result:
            return result[:20]
    return []


def archive(user_id, session_id):
    from app.services.xiaoju_service import _load, task_root, TERMINAL

    _read(user_id, session_id)
    with locked(user_id, session_id):
        value = _read(user_id, session_id)
        task_id = value.get("active_task_id")
        if task_id:
            try:
                running = _load(task_root(), task_id)["state"] not in TERMINAL
            except BizError:
                # A request may have reserved the session and be writing its task file.
                running = time.time() - value["updated_at"] < 60
            if running:
                raise conflict("请先等待当前对话执行结束，再删除")
        value["active_task_id"] = None
        value["archived"] = True
        save(value)
        return value["title"]


def accept_first_binding(user_id, session_id):
    """只允许未绑定的同一员工首次连接时保留草稿。曾绑定的对话不能更换身份。"""
    with locked(user_id, session_id):
        value = _read(user_id, session_id)
        current = scope(user_id)
        if _same_scope(value, current):
            return
        old = value["scope"]
        if (value.get("active_task_id") or old.get("connection") or old.get("cli")
                or not current.get("connection") or not current.get("cli")
                or any(old.get(key) != current[key] for key in ("actor", "source", "password", "grants"))):
            raise forbidden("当前对话授权已变化，请新建对话再添加企微文件")
        _verify_references(value)
        value["scope"] = current
        save(value)


def refresh_connection_scope(user_id, session_id):
    with locked(user_id, session_id):
        value = load(user_id, session_id, check=False)
        current = scope(user_id)
        if any(value["scope"].get(key, current[key]) != current[key]
               for key in ("actor", "password", "grants", "connection", "cli")):
            raise forbidden("账号权限或个人连接已变化，请新建对话")
        value["scope"] = current
        save(value)


AUTHORIZED_MODEL_CATALOG = [
    {
        "id": "deepseek-v4.1-flash-1214",
        "name": "DeepSeek v4.1 Flash (1214)",
        "vendor": "DeepSeek",
        "badge": "默认旗舰",
        "desc": "最新 1214 推理旗舰，极速响应 + 强工具调用 + 深度思维链",
        "reasoning": True,
        "contextWindow": 128000,
    },
    {
        "id": "qwen3.8-max",
        "name": "Qwen 3.8 Max",
        "vendor": "通义千问",
        "badge": "综合旗舰",
        "desc": "中文公文、经营分析与复杂多步业务规划旗舰模型",
        "reasoning": True,
        "contextWindow": 128000,
    },
    {
        "id": "kimi-k3.1-pro",
        "name": "Kimi K3.1 Pro",
        "vendor": "月之暗面",
        "badge": "长文推理",
        "desc": "超长上下文知识汇总、合同排雷与深度方案写作专家",
        "reasoning": True,
        "contextWindow": 256000,
    },
    {
        "id": "minimax-m4",
        "name": "MiniMax M4",
        "vendor": "MiniMax",
        "badge": "新一代主力",
        "desc": "均衡高效的多轮业务对话与多工具编排模型",
        "reasoning": True,
        "contextWindow": 200000,
    },
    {
        "id": "glm-5.3-flashx",
        "name": "GLM-5.3 FlashX",
        "vendor": "智谱 AI",
        "badge": "极速低延迟",
        "desc": "低延迟快速响应与高频日常业务查询执行模型",
        "reasoning": True,
        "contextWindow": 128000,
    },
    {
        "id": "deepseek-v4.1-flash-1017",
        "name": "DeepSeek v4.1 Flash (1017)",
        "vendor": "DeepSeek",
        "badge": "稳定长测",
        "desc": "DeepSeek v4.1 1017 稳定长测版本",
        "reasoning": True,
        "contextWindow": 128000,
    },
    {
        "id": "kimi-k3",
        "name": "Kimi K3",
        "vendor": "月之暗面",
        "badge": "经典均衡",
        "desc": "Kimi K3 经典长上下文对话与知识整理模型",
        "reasoning": True,
        "contextWindow": 128000,
    },
]
_MODEL_META_BY_ID = {item["id"]: item for item in AUTHORIZED_MODEL_CATALOG}


def model_meta(model_id: str) -> dict:
    clean = str(model_id or "").strip()
    if clean in _MODEL_META_BY_ID:
        return dict(_MODEL_META_BY_ID[clean])
    return {
        "id": clean,
        "name": clean,
        "vendor": "授权网关",
        "badge": "已启用",
        "desc": "管理员已启用的大模型",
        "reasoning": True,
    }


def models():
    raw = settings.assistant_models or settings.llm_model or "deepseek-v4.1-flash-1214"
    return list(dict.fromkeys(x.strip() for x in raw.split(",") if x.strip()))


def model_catalog():
    return [model_meta(m) for m in models()]


def validate_options(model=None, thinking=None):
    model = model or settings.llm_model or models()[0]
    thinking = thinking or settings.assistant_thinking_level
    if model not in models():
        raise bad_request("该模型尚未由管理员启用")
    if thinking not in {"off", "minimal", "low", "medium", "high"}:
        raise bad_request("不支持的思考等级")
    return model, thinking


def create(user_id, title="新对话", model=None, thinking=None):
    model, thinking = validate_options(model, thinking)
    value = {"id": uuid.uuid4().hex, "user_id": user_id, "checked_references": True, "title": redact(title)[:80], "model": model,
             "thinking": thinking, "scope": scope(user_id), "messages": [], "active_task_id": None,
             "last_task_id": None, "created_at": time.time(), "updated_at": time.time()}
    save(value)
    return value


def view(value, full=False):
    keys = ("id", "title", "model", "thinking", "active_task_id", "last_task_id", "created_at", "updated_at")
    result = {key: value.get(key) for key in keys}
    pending = {key: meta["state"] for key, meta in value.get("pending", {}).items()
               if meta.get("expires_at", 0) > time.time()}
    if pending:
        result["pending"] = pending
    if full:
        result["messages"] = value.get("messages", [])[-200:]
        if value.get("forked"):
            result["forked"] = True
    return result


def _visible_docs_and_batches(user_id, doc_ids, batch_ids):
    """一次性批量校验候选会话引用的全部知识文档与导入批次可见性，消除 list_for_user N+1 查询。"""
    valid_docs: set[int] = set()
    valid_batches: set[int] = set()
    if not doc_ids and not batch_ids:
        return valid_docs, valid_batches
    from sqlalchemy import select
    from app.core.db import SessionLocal
    from app.models import ImportBatch, KbDocument
    from app.services import intake_access, kb_scope, kb_service
    from app.services.xiaoju_business import principal
    p = principal(user_id)
    with SessionLocal() as db:
        if doc_ids:
            if kb_scope._enabled(p):
                for doc in db.scalars(select(KbDocument).where(KbDocument.id.in_(doc_ids))):
                    if kb_scope.can_access_doc(db, p, doc) and kb_service.can_view(db, p, doc):
                        valid_docs.add(doc.id)
        if batch_ids:
            for batch in db.scalars(select(ImportBatch).where(ImportBatch.id.in_(batch_ids))):
                try:
                    intake_access.require_batch_access(db, p, batch)
                    valid_batches.add(batch.id)
                except BizError:
                    continue
    return valid_docs, valid_batches


def list_for_user(user_id, active=None):
    path = root() / str(user_id)
    if not path.exists():
        if active:
            raise not_found("对话")
        return []
    current = scope(user_id)
    candidates = []
    all_doc_ids: set[int] = set()
    all_batch_ids: set[int] = set()
    all_task_ids: set[int] = set()
    for target in path.glob("*/meta.json"):
        try:
            value = json.loads(target.read_text())
            if value["user_id"] != user_id or not _same_scope(value, current) or value.get("archived"):
                continue
            if value.get("active_task_id"):
                from app.services.xiaoju_service import _load, task_root, TERMINAL
                try:
                    task = _load(task_root(), value["active_task_id"])
                    if task["state"] in TERMINAL:
                        index_status(value, task)
                        value["active_task_id"] = None
                except BizError:
                    value["active_task_id"] = None
            if not value.get("checked_references"):
                from app.services.xiaoju_service import _load, task_root
                for turn in value.get("messages", []):
                    if turn.get("role") != "assistant" or not turn.get("task_id"):
                        continue
                    task = _load(task_root(), turn["task_id"])
                    if task.get("user_id") != value["user_id"]:
                        raise forbidden("对话资料已不可用")
                    index_status(value, task)
                value["checked_references"] = True
            if value.get("unverified_receipt"):
                continue
            if value.get("shared_grants"):
                from app.services import xiaoju_shared
                xiaoju_shared.verify(value["user_id"], value["shared_grants"])
            if value.get("vehicle_ids"):
                from app.services.vehicle_chat import recheck
                recheck(value["user_id"], value["vehicle_ids"])
            doc_set = set(value.get("knowledge_ids", []))
            batch_set = set(value.get("batch_ids", []))
            task_set = set(value.get("feedback_task_ids", []))
            all_doc_ids.update(doc_set)
            all_batch_ids.update(batch_set)
            all_task_ids.update(task_set)
            candidates.append((view(value), doc_set, batch_set, task_set))
        except (OSError, ValueError, KeyError, BizError):
            continue
    # 批量校验所有会话引用的知识文档、导入批次与运营任务，彻底消除 N+1 数据库查询。
    visible_docs, visible_batches = _visible_docs_and_batches(user_id, all_doc_ids, all_batch_ids)
    visible_tasks = _visible_tasks(user_id, all_task_ids)
    allowed = [
        row for row, doc_set, batch_set, task_set in candidates
        if doc_set <= visible_docs and batch_set <= visible_batches and task_set <= visible_tasks
    ]
    if active and all(row["id"] != active for row in allowed):
        raise forbidden("当前对话已不可用，请新建对话")
    return [s for i, s in enumerate(sorted(allowed, key=lambda s: s["updated_at"], reverse=True))
            if i < 100 or s.get("active_task_id") or s.get("pending")]


def reserve(user_id, session_id, task_id, message, model=None, thinking=None, attachments=None, *, initialize=None, expected_parent=None):
    with locked(user_id, session_id):
        value = load(user_id, session_id)
        if expected_parent and value.get("last_task_id") != expected_parent:
            raise conflict("该对话已有更新，请在最新对话中继续办理")
        active = value.get("active_task_id")
        if active:
            from app.services.xiaoju_service import read, TERMINAL
            try:
                previous = read(active, user_id)
            except BizError as exc:
                if exc.http_status != 404:
                    raise
                previous = {"state": "failed"}
            if previous["state"] not in TERMINAL:
                raise conflict("当前对话还在执行，请等待完成或先停止")
        value["model"], value["thinking"] = validate_options(model or value["model"], thinking or value["thinking"])
        if not value["messages"]:
            value["title"] = redact(message)[:60]
        turn = {"role": "user", "text": redact(message), "task_id": task_id}
        if attachments:
            turn["attachments"] = attachments
        value["messages"].append(turn)
        value["active_task_id"] = task_id
        value["last_task_id"] = task_id
        if initialize:
            initialize(value)
        save(value)
        return value


def index_status(value, task):
    """对话列表只存任务指针和有效期，具体内容仍通过业务权限检查后加载。"""
    task_id = task["id"]
    pending = value.setdefault("pending", {})
    pending.pop(task_id, None)
    for doc_id, stamp in (task.get("shared_grants") or {}).items():
        existing = value.setdefault("shared_grants", {}).setdefault(doc_id, stamp)
        if existing != stamp:
            value["unverified_receipt"] = True
    actions = [a for a in task.get("business_actions", []) if a.get("task_id") == task_id]
    guarded = set(value.get("feedback_task_ids", []))
    from app.services import xiaoju_business_state as state, xiaoju_drafts as drafts
    from app.services import kb_receipts
    knowledge = set(value.get("knowledge_ids", []))
    if task.get("reference_doc_id"):
        knowledge.add(task["reference_doc_id"])
    batches = set(value.get("batch_ids", []))
    vehicles = set(value.get("vehicle_ids", []))
    for receipt in task.get("business_results", []):
        operation = receipt.get("operation_id") or ""
        if not kb_receipts.relevant(operation) and not operation.startswith(("operations.", "mcp.ops.", "vehicles.")):
            continue
        data = receipt.get("data")
        if receipt.get("data_truncated") and not receipt.get("result_id"):
            value["unverified_receipt"] = True
            continue
        if receipt.get("data_truncated") and receipt.get("result_id"):
            # 回执卡只返回前几行，权限需要覆盖实际读取到的全部任务。
            try:
                data = state.read("results", receipt["result_id"], value["user_id"])["data"]
            except BizError:
                # 缺失回执时无法验证完整范围。保留记录供核对，不能继续使用该上下文。
                value["unverified_receipt"] = True
                continue
        if operation.startswith("vehicles."):
            from app.services.vehicle_chat import references
            vehicles.update(references(operation,data))
            continue
        if kb_receipts.relevant(operation):
            knowledge.update(kb_receipts.reference_ids(operation, data))
            batches.update(kb_receipts.batch_ids(operation, data))
            continue
        if receipt["operation_id"].startswith("mcp.") and isinstance(data, dict):
            data = data.get("data")
        guarded.update(row["id"] for row in drafts.receipt_tasks(data) if not row.get("archived_at"))
    for option in (task.get("selection") or {}).get("matches", []):
        if option.get("id"):
            guarded.add(option["id"])
    for action in actions:
        if (action.get("operation_id") or "").startswith("vehicles."):
            req = action.get("request") or {}
            for part in ("path","body"):
                if vehicle_id := (req.get(part) or {}).get("vehicle_id"):
                    vehicles.add(vehicle_id)
        if (action.get("operation_id") or "").startswith("imports."):
            batch_id = ((action.get("request") or {}).get("path") or {}).get("batch_id")
            if batch_id:
                batches.add(int(batch_id))
        if (action.get("operation_id") or "").startswith("kb."):
            doc_id = ((action.get("request") or {}).get("path") or {}).get("doc_id")
            if doc_id:
                knowledge.add(int(doc_id))
        if (action.get("operation_id") or "").startswith(("operations.", "mcp.ops.")):
            request = action.get("request") or {}
            ident = (request.get("path") or {}).get("task_id") or (request.get("body") or {}).get("task_id")
            if ident:
                guarded.add(ident)
    if vehicles:
        value["vehicle_ids"] = sorted(vehicles)
    if batches:
        value["batch_ids"] = sorted(batches)
    if knowledge:
        value["knowledge_ids"] = sorted(knowledge)
    if guarded:
        value["feedback_task_ids"] = sorted(guarded)
    own = [a for a in actions if a.get("state") == "pending"]
    if task.get("roster_id") and task["state"] == "awaiting_confirmation":
        pending[task_id] = {"state": "confirm", "expires_at": task["roster_expires"]}
    elif own:
        pending[task_id] = {"state": "confirm", "expires_at": own[-1]["expires_at"]}
    elif task.get("selection") and task["state"] == "waiting_input":
        pending[task_id] = {"state": "choose", "expires_at": task["updated_at"] + 86400}


def finish(user_id, session_id, task_id, message):
    if not session_id:
        return
    with locked(user_id, session_id):
        value = _read(user_id, session_id, include_archived=True)
        from app.services.xiaoju_service import _load, task_root
        task = {}
        try:
            task = _load(task_root(), task_id)
            index_status(value, task)
            if task.get("business_actions"):
                message = task.get("message") or message
        except BizError:
            pass
        if task.get("roster_id"):
            message = task["message"]
            for turn in value["messages"]:
                if turn.get("task_id") == task_id and turn["role"] == "assistant":
                    turn["text"] = redact(message)
        if not any(m.get("task_id") == task_id and m["role"] == "assistant" for m in value["messages"]):
            # 若上一轮的 finally 晚于下一轮入队，回复仍应排在原问题后。
            index = max((i + 1 for i, m in enumerate(value["messages"]) if m.get("task_id") == task_id),
                        default=len(value["messages"]))
            value["messages"].insert(index, {"role": "assistant", "text": redact(message), "task_id": task_id,
                                             **({"shared_read_only": True, "links": task.get("links", [])}
                                                if task.get("shared_read_only") else {}),
                                             **({"source_mode": task["source_mode"]} if task.get("source_mode") else {}),
                                             **({"web_sources": task["web_sources"]} if task.get("web_sources") else {})})
        if value.get("active_task_id") == task_id:
            value["active_task_id"] = None
        save(value)


def configure(user_id, session_id, model, thinking):
    with locked(user_id, session_id):
        value = load(user_id, session_id)
        if value.get("active_task_id"):
            raise conflict("执行完成后再调整对话设置")
        value["model"], value["thinking"] = validate_options(model, thinking)
        save(value)
        return view(value, True)


def fork(user_id, session_id):
    import subprocess
    from app.core.config import BASE_DIR
    with locked(user_id, session_id):
        source = load(user_id, session_id)
        if source.get("shared_grants"):
            raise forbidden("跨部门资料对话不能复制，请从原授权重新查阅。")
        if source.get("active_task_id"):
            raise conflict("执行完成后再复制对话")
        target = create(user_id, source["title"] + " · 副本", source["model"], source["thinking"])
        if target["scope"] != source["scope"]:
            (folder(user_id, target["id"]) / "meta.json").unlink(missing_ok=True)
            raise forbidden("账号权限或连接已变化，请新建对话")
        source_dir = folder(user_id, session_id)
        target_dir = folder(user_id, target["id"])
        # 同时兼容根路径 session.jsonl 与显式来源模式目录 sources/<mode>/session.jsonl。
        session_files: list[tuple[Path, Path]] = []
        root_session = source_dir / "session.jsonl"
        if root_session.exists():
            session_files.append((root_session, target_dir))
        sources_dir = source_dir / "sources"
        if sources_dir.is_dir():
            for sub_file in sorted(sources_dir.glob("*/session.jsonl")):
                mode_name = sub_file.parent.name
                dest_sub = target_dir / "sources" / mode_name
                dest_sub.mkdir(parents=True, exist_ok=True, mode=0o700)
                session_files.append((sub_file, dest_sub))
        for src_file, dest_dir in session_files:
            result = subprocess.run([settings.assistant_node_bin, str(BASE_DIR / "agent_runtime/run.mjs")],
                                    input=json.dumps({"action": "fork", "sourceFile": str(src_file),
                                                      "sessionDir": str(dest_dir)}),
                                    text=True, capture_output=True, timeout=30,
                                    env={"PATH": os.environ.get("PATH", ""), "PI_OFFLINE": "1"})
            if result.returncode:
                raise bad_request("未能复制对话，请稍后重试")
        # 副本沿用内容和账号范围，不复用原工作流的可执行确认单。
        target["messages"] = [{k: v for k, v in m.items() if k != "task_id"} for m in source["messages"]]
        target["feedback_task_ids"] = list(source.get("feedback_task_ids", []))
        target["knowledge_ids"] = list(source.get("knowledge_ids", []))
        target["batch_ids"] = list(source.get("batch_ids", []))
        target["vehicle_ids"] = list(source.get("vehicle_ids", []))
        target["forked"] = True
        from app.services import xiaoju_workspace as workspace
        for item in workspace.list_files(user_id, session_id):
            content, _ = workspace.read_file(user_id, session_id, item["path"])
            dest = workspace.prepare(user_id, target["id"]) / item["path"]
            from app.services.xiaoju_tools import private_bytes
            private_bytes(dest, content)
            if os.geteuid() == 0:
                os.chown(dest, 10001, 10001)
                parent = dest.parent
                base = workspace.folder(user_id, target["id"])
                while parent != base:
                    os.chown(parent, 10001, 10001)
                    parent = parent.parent
        save(target)
        return view(target, True)
