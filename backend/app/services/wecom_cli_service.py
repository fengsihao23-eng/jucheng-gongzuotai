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


def saved_binding(user_id):
    """仅用于判断配置是否存在、撤销和重新核验，不代表可使用。"""
    folder = home(user_id)
    try:
        document = json.loads((folder / "binding.json").read_text())
        if (not isinstance(document, dict) or document.get("user_id") != user_id
                or not re.fullmatch(r"[a-f0-9]{32}", document.get("binding_id", ""))
                or not isinstance(document.get("services"), list)
                or any(not isinstance(s, dict) or not isinstance(s.get("methods", []), list)
                       or any(not isinstance(m, dict) for m in s.get("methods", []))
                       for s in document["services"])):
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
    "directory_unavailable": "本站尚未启用企业通讯录身份核验，暂不能使用个人企微连接。工作台登录不受影响。",
    "identity_unverified": "无法核实扫码者与工作台为同一名在职员工，个人连接已暂停。请重新核验或联系管理员核对企业通讯录。",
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


IDENTITY_VERSION = 2


def identity_key(user):
    # 只保存本地账号与公司目录的归属摘要，绝不保存机器人上下文和通讯录原始回包。
    return hashlib.sha256(json.dumps([IDENTITY_VERSION, settings.wecom_corp_id, user.id, user.wecom_userid,
                                      settings.source_mode("wecom"), settings.wecom_agent_id, settings.wecom_api_base,
                                      bool(settings.wecom_secret)], ensure_ascii=False).encode()).hexdigest()


def _expected(user_id):
    from app.core.db import SessionLocal
    from app.models import SysUser
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        if not user or user.is_deleted or user.status != 1 or not user.workbench_enabled:
            raise connection_error("identity_mismatch")
        directory = (user.preferences or {}).get("company_directory")
        if not isinstance(directory, dict):
            raise connection_error("identity_unverified")
        company, employee = directory.get("corp_id"), directory.get("userid")
        if not all(type(s) is str and s and s == s.strip() for s in (company, employee, settings.wecom_corp_id)):
            raise connection_error("identity_unverified")
        if company != settings.wecom_corp_id or employee != user.wecom_userid:
            raise connection_error("identity_mismatch")
        return company, employee, account_stamp(user), identity_key(user)


def account_matches(user_id, document):
    if not document or document.get("user_id") != user_id or not document.get("account_stamp"):
        return False
    try:
        _, _, stamp, _ = _expected(user_id)
        return document["account_stamp"] == stamp
    except BizError:
        return False


def _author_id(result):
    # 仅接受官方 CLI 的独立授权人段，拒绝重名、歧义、截断和注入的第二个身份段。
    context = result.get("extra_identity_context") if isinstance(result, dict) else None
    if not isinstance(context, str) or len(context) > 16000:
        raise connection_error("identity_unverified")
    lines = context.strip().splitlines()
    if not (8 <= len(lines) <= 40 and lines[0] == "<extra_identity_context>"
            and lines[-1] == "</extra_identity_context>" and lines[1] == "机器人身份："
            and lines[2].startswith("名字：") and re.fullmatch(r"ID：[a-zA-Z0-9_-]{1,128}", lines[3])
            and lines[4] == "授权真人用户身份：" and lines[5].startswith("名字：")
            and context.count("授权真人用户身份") == 1 and context.count("机器人身份：") == 1
            and context.count("<extra_identity_context>") == 1 and context.count("</extra_identity_context>") == 1):
        raise connection_error("identity_unverified")
    matched = re.fullmatch(r"ID：(wo[A-Za-z0-9_-]{30})", lines[6])
    if (not matched or lines[6] == lines[3]
            or any(re.search(r"(?i)(?:^|\s)(?:user_?|corp_?)?id\s*[:：]", line) for line in lines[7:-1])):
        raise connection_error("identity_unverified")
    return matched[1]


def directory_ready():
    from app.integration.wecom.credentials import Gateway
    return (settings.source_mode("wecom") == "live" and Gateway.configured("app")
            and settings.wecom_api_base.rstrip("/") == "https://qyapi.weixin.qq.com")


def _directory_lookup(opaque_id):
    """使用当前企业自建应用核实成员。模拟服务、应用未配置或无通讯录范围均不提供身份结论。"""
    from app.integration.wecom.credentials import Gateway, WeComApiError
    if not directory_ready():
        raise connection_error("identity_unverified")
    try:
        return Gateway.call("app", "GET", "/cgi-bin/user/get", params={"userid": opaque_id}, timeout=8)
    except WeComApiError as exc:
        # 通讯录无可见性时，不能推断是否同名、离职或不属于本企业。
        raise connection_error("unavailable" if exc.errcode in {-1, 45009, 45033} else "identity_unverified") from None
    except (BizError, OSError, ValueError, KeyError, TypeError):
        raise connection_error("unavailable") from None


def check_identity(config, services, user_id):
    expected = _expected(user_id)
    if not any(m.get("name") == "identity.whoami" for s in services if s.get("name") == "identity"
               for m in s.get("methods", [])):
        raise connection_error("identity_unverified")
    opaque = _author_id(_probe(config, ["identity", "whoami"]))
    data = _directory_lookup(opaque)
    if (not isinstance(data, dict) or data.get("errcode", 0) != 0 or not data.get("userid")
            or type(data.get("status")) is not int or type(data.get("enable")) is not int):
        raise connection_error("identity_unverified")
    company, employee, stamp, key = expected
    if (data["userid"] != employee or data["status"] != 1 or data["enable"] != 1
            or data.get("corp_id", company) != company or data.get("corpid", company) != company
            or _expected(user_id) != expected):
        raise connection_error("identity_mismatch")
    return True


def verified_fields(user_id, stamp):
    _, _, current, key = _expected(user_id)
    if not stamp or stamp != current:
        raise connection_error("identity_mismatch")
    return {"identity_version": IDENTITY_VERSION, "identity_verified": True,
            "account_stamp": current, "identity_key": key}


def _local_state(user_id, document):
    if not document:
        return "expired" if (home(user_id) / "binding.json").is_file() else "unbound"
    state = _health(user_id, document).get("state")
    if state in {"expired", "identity_mismatch", "identity_unverified", "unavailable"}:
        return state
    if (document.get("identity_version") != IDENTITY_VERSION or document.get("identity_verified") is not True
            or not document.get("identity_key") or not document.get("account_stamp")):
        return "identity_unverified"
    try:
        _, _, stamp, key = _expected(user_id)
    except BizError as exc:
        return exc.data["binding_state"]
    if document["identity_key"] != key or document["account_stamp"] != stamp:
        return "identity_mismatch"
    return "ready"


def binding(user_id):
    """供业务调用、历史资料和后台同步使用。旧配置、过期或不匹配的连接不提供权限。"""
    document = saved_binding(user_id)
    return document if document and _local_state(user_id, document) == "ready" else None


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
    document = saved_binding(user_id)
    state = _local_state(user_id, document)
    if not launcher().is_file():
        state = "unavailable"
    needs_password = bool(document and requires_password_change(user_id))
    if needs_password:
        state = "password_required"
    ready = state == "ready"
    return {"available": ready, "configured": bool(document), "binding_state": state,
            "identity_verified": ready, "requires_password_change": needs_password,
            "scope": "personal", "provider": "wecom-cli",
            "services": len(document["services"]) if ready else 0,
            "operations": len(eligible_methods(document)) if ready else 0, "message": MESSAGES[state]}


def checked_status(user_id):
    """持有当前账号独占锁。旧连接也要重新向企业核身，不能只刷新旧标记。"""
    from app.services.xiaoju_tools import private_write
    info = status(user_id)
    document = saved_binding(user_id)
    if not document or info["binding_state"] in {"password_required", "expired", "identity_mismatch"}:
        if not document and requires_password_change(user_id):
            return {**info, "binding_state": "password_required", "requires_password_change": True,
                    "message": MESSAGES["password_required"]}
        return info
    config = home(user_id) / "config"
    try:
        _, _, stamp, _ = _expected(user_id)
        if document.get("account_stamp") and document["account_stamp"] != stamp:
            raise connection_error("identity_mismatch")
        _probe(config, ["auth", "show", "--status"])
        if check_identity(config, document["services"], user_id) is not True:
            raise connection_error("identity_unverified")
        updated = {**document, **verified_fields(user_id, stamp)}
        if updated != document:
            private_write(home(user_id) / "binding.json", updated)
        _mark(user_id, updated, "ready", True)
    except BizError as error:
        state = (error.data or {}).get("binding_state", "identity_unverified")
        _mark(user_id, document, state)
    return status(user_id)


def connection_status(user_id):
    if not directory_ready():
        return {"available": False, "configured": bool(saved_binding(user_id)), "identity_verified": False,
                "binding_state": "directory_unavailable", "message": MESSAGES["directory_unavailable"],
                "requires_password_change": False, "scope": "personal", "provider": "wecom-cli",
                "services": 0, "operations": 0}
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
    document = saved_binding(user_id)
    state = _local_state(user_id, document)
    if state != "ready":
        raise connection_error(state)
    if not launcher().is_file():
        raise connection_error("unavailable")
    if requires_password_change(user_id):
        raise connection_error("password_required")
    if binding_id and document["binding_id"] != binding_id:
        raise forbidden("企业微信连接已变化，请重新准备业务操作")
    return document


def _run(user_id, args, *, workspace_id=None, binding_id=None):
    with connection_lock(user_id, shared=True):
        document = _owned(user_id, binding_id)
        if args[0] != "schema":
            try:
                if check_identity(home(user_id) / "config", document["services"], user_id) is not True:
                    raise connection_error("identity_unverified")
                _owned(user_id, document["binding_id"])
            except BizError as exc:
                _mark(user_id, document, (exc.data or {}).get("binding_state", "identity_unverified"))
                raise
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
IMPORT_READ_METHODS = frozenset({"disk.files.list", "disk.files.search", "disk.files.get", "disk.files.download", "doc.search",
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


def recover_sync_reader(user_id, binding_id):
    """Only re-check the same previously verified source after a transient failure. Never retry a business call."""
    def due():
        document = saved_binding(user_id)
        if (not document or document.get("binding_id") != binding_id
                or document.get("identity_version") != IDENTITY_VERSION or not document.get("identity_verified")):
            return False
        health = _health(user_id, document)
        return (health.get("state") == "unavailable" and isinstance(health.get("checked_at"), (int, float))
                and time.time() - health["checked_at"] >= 60)
    if not due():
        return None
    with connection_lock(user_id):
        if not due():
            return None
        info = checked_status(user_id)
        return info["binding_state"]
