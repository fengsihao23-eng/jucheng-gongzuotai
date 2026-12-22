"""按账号隔离的企业微信官方 CLI。只执行 discovery 中的业务方法，凭证不进入模型。"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from app.core.config import BASE_DIR, settings
from app.core.response import BizError, bad_request, forbidden

_lock = threading.RLock()
SERVICES = {"calendar": "日程", "chat": "聊天记录", "contact": "通讯录", "disk": "微盘", "doc": "文档",
            "mail": "邮件", "message": "消息", "meeting": "会议", "sheet": "在线表格", "smartpage": "智能文档",
            "smartsheet": "智能表格", "todo": "待办", "identity": "当前身份", "slide": "演示文稿"}
READ_METHODS = {"get", "list", "search", "whoami"}
LOCAL_FILE_METHODS = {"upload", "download", "import", "export"}


def home(user_id):
    return settings.storage_dir.parent / "xiaoju" / "wecom-cli" / str(int(user_id))


def launcher():
    return Path(settings.wecom_cli_bin) if settings.wecom_cli_bin else BASE_DIR / "agent_runtime/node_modules/.bin/wecom-cli"


def binding(user_id):
    folder = home(user_id)
    try:
        document = json.loads((folder / "binding.json").read_text())
        if (not isinstance(document, dict) or document.get("user_id") != user_id
                or not re.fullmatch(r"[a-f0-9]{32}", document.get("binding_id", ""))
                or not isinstance(document.get("services"), list)):
            return None
        names = ("credentials.enc",) if document.get("keyring") else ("credentials.enc", ".encryption_key")
        if not all((folder / "config" / name).is_file() for name in names):
            return None
        return document
    except (OSError, ValueError, TypeError):
        return None


def eligible_methods(document):
    result = {}
    for service in document.get("services", []):
        # 身份上下文只供绑定校验，原文和内部标识不得进入模型。
        if service.get("name") not in SERVICES or service.get("name") == "identity": continue
        for method in service.get("methods", []):
            name = method.get("name", "")
            parts = name.split(".")
            if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+", name) or parts[0] != service["name"]: continue
            # Local file paths must use a future ownership-aware upload/download
            # adapter; the model cannot pass arbitrary server files to the CLI.
            if any(part in LOCAL_FILE_METHODS for part in parts): continue
            result[name] = method
    return result


@contextmanager
def connection_lock(user_id, *, shared=False):
    """绑定切换与业务调用互斥。锁保存在账号目录之外，解绑时不移除锁文件。"""
    folder = home(user_id)
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder.parent / f".{int(user_id)}.lock").open("a") as guard:
        os.fchmod(guard.fileno(), 0o600)
        fcntl.flock(guard, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


def cli_env(config):
    env = {k: v for k, v in os.environ.items() if not k.startswith("WECOM_CLI_")}
    env["WECOM_CLI_CONFIG_DIR"] = str(config)
    return env


MESSAGES = {
    "password_required": "请先在个人中心更换演示密码，再使用真实企业微信个人连接",
    "unbound": "当前账号没有可用的企业微信 CLI 个人连接，请使用本人企业微信扫码",
    "unavailable": "暂时无法核实企业微信连接，请检查网络或稍后重试。已有绑定已保留。",
    "expired": "企业微信个人连接已失效，请使用本人的企业微信重新扫码。",
    "identity_mismatch": "扫码授权的企业或员工与当前账号不一致，请使用本人的公司企业微信。",
    "ready": "已连接本账号的企业微信，实际可用功能由企业微信授权决定。",
}


def connection_error(state):
    return BizError(50201 if state == "unavailable" else 40301, MESSAGES[state], {"binding_state": state})


def _probe(config, args):
    try:
        proc = subprocess.run([str(launcher()), *args], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=8, cwd=config, env=cli_env(config))
        out = (proc.stdout or "").strip()
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        raise connection_error("unavailable") from None
    if args[0] == "auth":
        # 必须整行匹配，unauthorized 包含 authorized。
        state = re.sub(r"^status:\s*", "", out.lower())
        if state == "unauthorized":
            raise connection_error("expired")
        if proc.returncode == 0 and state == "authorized":
            return {}
    try:
        result = json.loads(out)
    except (ValueError, TypeError):
        raise connection_error("unavailable") from None
    if isinstance(result, dict):
        error = result.get("error")
        code = error.get("code") if isinstance(error, dict) else result.get("errcode", 0)
        if str(code) == "853004":
            raise connection_error("expired")
        if args[0] != "auth" and not proc.returncode and not error and str(code) == "0":
            return result
    raise connection_error("unavailable")


def account_stamp(user):
    """记录工作台账号所关联的企业与通讯录身份。该摘要不等同于扫码者身份核验。"""
    marker = (user.preferences or {}).get("company_directory") or {}
    corp_id = marker.get("corp_id") if isinstance(marker, dict) else None
    employee = marker.get("userid") if isinstance(marker, dict) else None
    return hashlib.sha256(json.dumps([user.id, user.wecom_userid, corp_id, employee], ensure_ascii=False).encode()).hexdigest()


def account_matches(user_id, document):
    if not document or not document.get("account_stamp"):
        return True
    from app.core.db import SessionLocal
    from app.models import SysUser
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        return bool(user and not user.is_deleted and user.status == 1 and user.workbench_enabled
                    and account_stamp(user) == document["account_stamp"])


def check_identity(config, services, user_id):
    """只认明确标注的授权人 UserID 与 CorpID，不从机器人 ID、昵称或聊天 ID 猜测身份。"""
    if not any(m.get("name") == "identity.whoami" for s in services if s.get("name") == "identity"
               for m in s.get("methods", [])):
        return False
    result = _probe(config, ["identity", "whoami"])
    text = result.get("extra_identity_context")
    if not isinstance(text, str):
        return False
    # 官方版本只承诺自然语言说明。仅接受完整单行且唯一的明确字段，原文不保存、不记录。
    def field(label):
        values = set(re.findall(r"^[ \t]*(?:[-*][ \t]*)?" + label + r"[ \t]*[:：][ \t]*([a-z0-9_@.-]{1,128})[ \t]*$",
                                text[:32000], re.M | re.I))
        return next(iter(values)) if len(values) == 1 else None

    corp = field(r"(?:当前企业|企业)?[ \t]*corp_?id")
    employee = field(r"(?:授权真人用户|授权用户|授权人|授权员工)[ \t]*(?:企业通讯录|通讯录)?[ \t]*user_?id")
    from app.core.db import SessionLocal
    from app.models import SysUser
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        if not user or user.is_deleted or user.status != 1 or not user.workbench_enabled:
            raise connection_error("identity_mismatch")
        directory = (user.preferences or {}).get("company_directory") or {}
        expected = directory.get("corp_id") if isinstance(directory, dict) else None
        company = expected or settings.wecom_corp_id
        if corp and company and corp != company:
            raise connection_error("identity_mismatch")
        if not expected:
            return False
        if ((employee and employee != (directory.get("userid") or user.wecom_userid))
                or (settings.wecom_corp_id and expected != settings.wecom_corp_id)):
            raise connection_error("identity_mismatch")
        return bool(corp and employee)


def _health(user_id, document):
    if not document:
        return {}
    try:
        record = json.loads((home(user_id) / "connection.json").read_text())
        if isinstance(record, dict) and record.get("binding_id") == document["binding_id"]:
            return record
    except (ValueError, OSError):
        pass
    return {}


def _mark(user_id, document, state, verified=False):
    from app.services.xiaoju_tools import private_write
    private_write(home(user_id) / "connection.json", {"binding_id": document["binding_id"],
                  "state": state, "checked_at": time.time(), "verified": verified})


def status(user_id):
    """高频入口只读本地状态。不会因临时断网清除授权，也不调用外部 CLI。"""
    document = binding(user_id)
    health = _health(user_id, document)
    state = health.get("state", "ready") if document else "unbound"
    if not document and (home(user_id) / "binding.json").is_file():
        state = "expired"
    if not launcher().is_file():
        state = "unavailable"
    if not account_matches(user_id, document):
        state = "identity_mismatch"
    needs_password = bool(document and requires_password_change(user_id))
    if needs_password:
        state = "password_required"
    return {"available": state == "ready", "configured": bool(document), "binding_state": state,
            "identity_verified": bool(state == "ready" and health.get("verified", (document or {}).get("identity_verified"))),
            "requires_password_change": needs_password, "scope": "personal", "provider": "wecom-cli",
            "services": len(document["services"]) if document else 0,
            "operations": len(eligible_methods(document)) if document else 0, "message": MESSAGES[state]}


def checked_status(user_id):
    """调用方持有账号锁。明确失效只由新扫码解除，不能让本地缓存掩盖远端拒绝。"""
    info = status(user_id)
    if info["binding_state"] != "ready":
        if not info["configured"] and requires_password_change(user_id):
            return {**info, "binding_state": "password_required", "requires_password_change": True,
                    "message": MESSAGES["password_required"]}
        return info
    document = binding(user_id)
    if not document:
        return status(user_id)
    config = home(user_id) / "config"
    try:
        _probe(config, ["auth", "show", "--status"])
        verified = check_identity(config, document["services"], user_id)
    except BizError as error:
        state = error.data["binding_state"]
        if state in ("expired", "identity_mismatch"):
            _mark(user_id, document, state)
        return {**info, "available": False, "identity_verified": False,
                "binding_state": state, "message": MESSAGES[state]}
    if info["identity_verified"] != verified:
        _mark(user_id, document, "ready", verified)
    return {**info, "identity_verified": verified}


def connection_status(user_id):
    with connection_lock(user_id):
        return checked_status(user_id)


def requires_password_change(user_id):
    if settings.environment != "prod" or not settings.password_login_enabled: return False
    from app.core.db import SessionLocal
    from app.models import SysUser
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        return bool(user and _demo_password_hash(user.password_hash, settings.demo_password))


@lru_cache(maxsize=128)
def _demo_password_hash(encoded, configured_demo_password):
    from app.core.security import verify_password
    return any(verify_password(password, encoded) for password in {configured_demo_password, "Jc@2026"} if password)


def _owned(user_id, binding_id=None):
    document = binding(user_id)
    if not document:
        raise connection_error("expired" if (home(user_id) / "binding.json").is_file() else "unbound")
    if not launcher().is_file():
        raise connection_error("unavailable")
    if requires_password_change(user_id):
        raise connection_error("password_required")
    if not account_matches(user_id, document):
        raise connection_error("identity_mismatch")
    state = _health(user_id, document).get("state")
    if state in ("expired", "identity_mismatch"):
        raise connection_error(state)
    if binding_id and document["binding_id"] != binding_id: raise forbidden("企业微信连接已变化，请重新准备业务操作")
    return document


def _run(user_id, args, *, workspace_id=None, binding_id=None):
    with connection_lock(user_id, shared=True):
        document = _owned(user_id, binding_id)
        return _invoke(user_id, args, document, workspace_id)


def _invoke(user_id, args, document, workspace_id):
    folder = home(user_id)
    work = folder / "work"
    if workspace_id is not None:
        if not re.fullmatch(r"[a-f0-9]{32}", workspace_id):
            raise bad_request("企业微信导入工作区无效")
        work = work / "imports" / workspace_id
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = cli_env(folder / "config")
    try:
        process = subprocess.run([str(launcher()), *args, *(["--output-dir", str(work)] if workspace_id else [])], capture_output=True, text=True, timeout=70,
                                 cwd=work, env=env)
    except subprocess.TimeoutExpired:
        raise BizError(50201, "企业微信调用超时，写入结果需要先核实，不能自动重复提交",
                       {"binding_state": "unavailable"}) from None
    except OSError:
        raise bad_request("企业微信 CLI 运行环境不可用，请检查安装") from None
    if len(process.stdout) > 4 * 1024 * 1024: raise bad_request("企业微信结果过大，请缩小查询范围或分页")
    try: result = json.loads(process.stdout)
    except (ValueError, TypeError): raise bad_request("企业微信 CLI 未返回有效结果，请检查连接") from None
    error = result.get("error") if isinstance(result, dict) else None
    remote_code = result.get("errcode", 0) if isinstance(result, dict) else 0
    if process.returncode or error or str(remote_code) != "0":
        code = error.get("code", "unknown") if isinstance(error, dict) else remote_code or "unknown"
        code = int(code) if re.fullmatch(r"-?[0-9]{1,10}", str(code)) else "unknown"
        if code == 853004:
            _mark(user_id, document, "expired")
            raise connection_error("expired")
        if isinstance(error, dict) and error.get("type") in ("NetworkError", "TransportError", "TimeoutError"):
            raise connection_error("unavailable")
        if str(code) == "850005":
            raise BizError(42901, "企业微信机器人当前调用较频繁，请稍后重试")
        if code in {850003, 851008}:
            help_text = str(result.get("help_message") or "")
            for url in re.findall(r'https?://[^\s)"<>]+', help_text):
                try: target = urlsplit(url)
                except ValueError: continue
                if target.scheme == "https" and target.hostname in {"work.weixin.qq.com", "open.work.weixin.qq.com"} and not target.username:
                    # 850003 是机器人授权过期，851008 是从未开通；两种都要给官方入口，不能只报一个错误码。
                    scope = (re.search(r"未被授权[「『](.*?)[」』]", help_text)
                             or re.search(r"[「『](.*?)[」』][^\n]{0,12}使用权限已过期", help_text))
                    label = scope.group(1)[:100] if scope else "当前业务能力"
                    if code == 850003:
                        raise BizError(40301, f"企业微信机器人「{label}」使用权限已过期，需要重新授权；机器人创建者可在官方入口确认，其他人请联系机器人创建者处理",
                                       data={"authorization_url": url, "authorization_label": "重新授权" + label})
                    raise BizError(40301, f"企业微信个人连接已绑定，尚需开通「{label}」；机器人创建者可通过官方入口授权，其他情况需机器人管理员处理",
                                   data={"authorization_url": url, "authorization_label": "开通" + label})
        # Third party errors can echo headers or credentials. Return the code only.
        raise bad_request(f"企业微信调用未完成（错误码 {code}），请检查该账号的授权与业务参数")
    _owned(user_id, document["binding_id"])
    return result


# 专用资料入口可下载微盘原件，但通用模型工具仍不能自由传入文件路径。
IMPORT_READ_METHODS = frozenset({"disk.files.search", "disk.files.get", "disk.files.download", "doc.search",
    "doc.contents.get", "smartpage.pages.get", "smartpage.databases.get", "smartsheet.sheets.list",
    "smartsheet.fields.list", "smartsheet.records.list", "sheet.workbook.get", "sheet.cells.get",
    "sheet.version.get", "sheet.merge.get"})


def import_read(user_id, method, payload, binding_id, workspace_id):
    document = _owned(user_id, binding_id)
    declared = {m.get("name") for s in document.get("services", []) for m in s.get("methods", [])}
    if method not in IMPORT_READ_METHODS or method not in declared:
        raise forbidden("当前企业微信连接未提供这项资料读取功能")
    schema = _run(user_id, ["schema", "get", method], binding_id=binding_id)
    if schema.get("method") != method:
        raise bad_request("企业微信接口定义不匹配，请重新连接后再试")
    request = resolve(schema.get("request", {}), schema.get("schemas", {}))
    # CLI 的部分数组参数把元素枚举写在数组本层（如 include），按其接口语义规范化。
    def normalize(node):
        if isinstance(node, list): return [normalize(x) for x in node]
        if not isinstance(node, dict): return node
        value = {k: normalize(v) for k, v in node.items()}
        if value.get("type") == "array" and value.get("enum") and not any(isinstance(x, list) for x in value["enum"]):
            value["items"] = {**value.get("items", {}), "enum": value.pop("enum")}
        return value
    request = normalize(request)
    request["additionalProperties"] = False
    if list(Draft202012Validator(request).iter_errors(payload)):
        raise bad_request("当前企业微信接口参数已变化，请联系管理员核对读取适配")
    return _run(user_id, [*method.split("."), "--json", json.dumps(payload, ensure_ascii=False)],
                binding_id=binding_id, workspace_id=workspace_id)


def resolve(schema, definitions, trail=()):
    if isinstance(schema, list): return [resolve(item, definitions, trail) for item in schema]
    if not isinstance(schema, dict): return schema
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if name in trail: return {"type": "object"}
        target = definitions.get(name)
        if not isinstance(target, dict): raise bad_request("企业微信参数定义不完整，请刷新能力目录")
        return resolve({**target, **{key: value for key, value in schema.items() if key != "$ref"}}, definitions, (*trail, name))
    return {key: resolve(value, definitions, trail) for key, value in schema.items()}


def method_schema(user_id, method, binding_id=None):
    document = _owned(user_id, binding_id)
    if method not in eligible_methods(document): raise forbidden("该企业微信方法未开放或需要专用的文件处理入口")
    folder = home(user_id) / "schemas"
    target = folder / (method + ".json")
    with _lock:
        if target.exists():
            try: record = json.loads(target.read_text())
            except (ValueError, OSError): record = None
            if record and record.get("binding_id") == document["binding_id"]: return record["schema"]
        remote = _run(user_id, ["schema", "get", method], binding_id=document["binding_id"])
        if remote.get("method") != method: raise bad_request("企业微信返回的方法定义不匹配")
        schema = resolve(remote.get("request", {}), remote.get("schemas", {}))
        def has_local_file(node):
            if isinstance(node, list): return any(has_local_file(item) for item in node)
            if not isinstance(node, dict): return False
            unsafe = {"file_path", "local_path", "output_path", "input_path", "source_path", "source_file", "input_file", "local_file", "local_file_path", "filepath"}
            if unsafe & set(node.get("properties", {})): return True
            return any(has_local_file(item) for item in node.values())
        if has_local_file(schema): raise forbidden("该企业微信方法包含本机文件参数，需要专用的本人附件处理入口")
        if schema.get("type") == "object": schema["additionalProperties"] = False
        Draft202012Validator.check_schema(schema)
        from app.services.xiaoju_tools import private_write
        private_write(target, {"binding_id": document["binding_id"], "schema": schema})
        return schema


def operations(user_id):
    document = binding(user_id)
    if not document or not status(user_id)["available"]: return {}
    from app.services.xiaoju_business_catalog import Operation
    result = {}
    for name, metadata in eligible_methods(document).items():
        parts = name.split(".")
        operation_id = "wecom_cli." + name
        effect = "query" if parts[-1] in READ_METHODS else "confirm"
        result[operation_id] = Operation(operation_id, "wecom_cli",
            f"企业微信 · {SERVICES[parts[0]]} · {metadata.get('description', name)}"[:120], "wecom_cli", effect, page="/workbuddy",
            schema={"path": {"type": "object", "additionalProperties": False}, "query": {"type": "object", "additionalProperties": False},
                    "body": {"type": "object"}, "body_required": True, "content_type": "application/json"},
            cli_method=name, connection_id=document["binding_id"])
    return result


def describe(op, user_id):
    return {**op.schema, "body": method_schema(user_id, op.cli_method, op.connection_id)}


def execute(op, request, user_id):
    _owned(user_id, op.connection_id)
    schema = method_schema(user_id, op.cli_method, op.connection_id)
    payload = request.get("body") or {}
    errors = list(Draft202012Validator(schema).iter_errors(payload))
    if errors: raise bad_request("企业微信业务参数不符合实际接口定义，请先读取功能参数")
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode()) > 48000: raise bad_request("企业微信参数过长，请分批处理")
    result = _run(user_id, [*op.cli_method.split("."), "--json", serialized], binding_id=op.connection_id)
    return result, "已从企业微信读取真实数据" if op.effect == "query" else "企业微信业务操作已执行"
