"""按登录账号隔离的企业微信扫码会话。替换连接前先在独立目录验证新授权。"""
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from app.core.response import BizError, bad_request, conflict, not_found
from app.services import wecom_cli_service as cli
from app.services.xiaoju_tools import private_write

SESSION_TTL = 300
QR_TIMEOUT = 30
LINK_RE = re.compile(r"https://work\.weixin\.qq\.com/[^\s\"'<>]+")
_children = {}
_timers = {}


def _root(user_id: int) -> Path:
    return cli.home(user_id) / ".bind"


def _session_path(user_id: int) -> Path:
    return _root(user_id) / "session.json"


def _read(user_id, *, terminal=False):
    path = cli.home(user_id) / ".bind-result.json" if terminal else _session_path(user_id)
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("user_id") == user_id else None


def _alive(record):
    child = _children.get(record["id"])
    if child:
        return child.poll() is None
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _stop(user_id, record):
    """只停止本次创建的进程。跨进程轮询须核对工作目录，避免停止复用同一个 PID 的其他业务。"""
    timer = _timers.pop(record["id"], None)
    if timer:
        timer.cancel()
    child = _children.pop(record["id"], None)
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 1:
        return
    try:
        if child:
            if child.pid != pid or child.poll() is not None:
                return
        elif not Path(f"/proc/{pid}/cwd").samefile(_root(user_id) / "work"):
            return
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGTERM)
        if child:
            child.wait(timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _view(record):
    pending = record["state"] == "pending"
    return {"session_id": record["id"], "state": record["state"],
            "expires_at": record["started_at"] + SESSION_TTL if pending else 0,
            "link": record.get("link", "") if pending else "", "message": record.get("message", ""),
            "operations": record.get("operations", 0), "services": record.get("services", 0),
            "binding_state": record.get("binding_state", record["state"]),
            "identity_verified": record["state"] == "ready" and record.get("identity_verified") is True,
            "reused": bool(record.get("reused"))}


def _finish(user_id, record, state, message, **extra):
    _stop(user_id, record)
    result = {"id": record["id"], "user_id": user_id, "state": state, "message": message, **extra}
    private_write(cli.home(user_id) / ".bind-result.json", result)
    shutil.rmtree(_root(user_id), ignore_errors=True)
    return _view(result)


def _expired(record):
    return time.time() >= record["started_at"] + SESSION_TTL


def _expire(user_id, record):
    return _finish(user_id, record, "expired", "二维码已过期，请重新获取。")


def _watch(user_id, session, folder):
    # 浏览器关闭后无人轮询也要清理二维码。其他 worker 完成或取消时只回收本机进程对象。
    _timers.pop(session, None)
    if cli.home(user_id) != folder:
        _children.pop(session, None)
        return
    with cli.connection_lock(user_id):
        record = _read(user_id)
        if record and record["id"] == session and _expired(record):
            _expire(user_id, record)
        _children.pop(session, None)


def _authorized(config_dir):
    try:
        cli._probe(config_dir, ["auth", "show", "--status"])
        return True
    except BizError:
        return False


def _services(config):
    try:
        result = subprocess.run([str(cli.launcher()), "schema", "list"], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, timeout=12, cwd=config, env=cli.cli_env(config))
        data = json.loads(result.stdout)
        if (result.returncode or not isinstance(data, list) or not data
                or not all(isinstance(s, dict) and isinstance(s.get("name"), str)
                           and isinstance(s.get("methods"), list) and all(isinstance(m, dict)
                           and isinstance(m.get("name"), str) for m in s["methods"]) for s in data)):
            raise ValueError()
        return data
    except (subprocess.TimeoutExpired, OSError, TypeError, ValueError):
        raise cli.connection_error("unavailable") from None


def _finalize(user_id, record):
    stage = _root(user_id)
    config = stage / "config"
    cli._probe(config, ["auth", "show", "--status"])
    services = _services(config)
    verified = cli.check_identity(config, services, user_id)
    if verified is not True:
        raise cli.connection_error("identity_unverified")
    if _expired(record):
        return _expire(user_id, record)
    if cli.requires_password_change(user_id):
        raise cli.connection_error("password_required")
    if not cli.account_matches(user_id, record):
        raise cli.connection_error("identity_mismatch")
    target, prior = cli.home(user_id) / "config", stage / "previous"
    document = {"user_id": user_id, "binding_id": uuid.uuid4().hex, "services": services,
                **cli.verified_fields(user_id, record["account_stamp"]), "keyring": not (config / ".encryption_key").is_file(),
                "created_at": time.time(), "source": "self-service", "session_id": record["id"]}
    # 所有验证完成再换位；持锁至清单原子写入完成。失败时还原原连接，绝不主动解绑。
    if target.exists():
        target.rename(prior)
    try:
        config.rename(target)
        private_write(cli.home(user_id) / "binding.json", document)
    except OSError:
        if target.exists():
            target.rename(config)
        if prior.exists():
            prior.rename(target)
        raise cli.connection_error("unavailable") from None
    return _finish(user_id, record, "ready", "已核实本人身份并绑定企业微信", identity_verified=True,
                   binding_id=document["binding_id"],
                   operations=len(cli.eligible_methods(document)), services=len(services))


def _poll(user_id, record):
    if _expired(record):
        return _expire(user_id, record)
    if not cli.account_matches(user_id, record):
        return _finish(user_id, record, "failed", cli.MESSAGES["identity_mismatch"], binding_state="identity_mismatch")
    if (_root(user_id) / "config" / "credentials.enc").is_file():
        try:
            return _finalize(user_id, record)
        except BizError as error:
            if error.data and error.data.get("binding_state") == "unavailable":
                return _view({**record, "message": "企业微信暂时不可达，正在重试授权核验。"})
            reason = (error.data or {}).get("binding_state", "identity_unverified")
            return _finish(user_id, record, "failed", cli.MESSAGES[reason], binding_state=reason)
    if not _alive(record):
        return _finish(user_id, record, "failed", "扫码已取消或授权未完成，请重新获取二维码。")
    return _view(record)


def start(user_id: int, *, replace=False, account_stamp=None) -> dict:
    with cli.connection_lock(user_id):
        if cli.requires_password_change(user_id):
            raise cli.connection_error("password_required")
        if not cli.launcher().is_file():
            raise bad_request("服务器未安装企业微信 CLI，请联系管理员")
        if not cli.directory_ready():
            raise cli.connection_error("directory_unavailable")
        _, _, stamp, _ = cli._expected(user_id)
        if account_stamp is not None and account_stamp != stamp:
            raise cli.connection_error("identity_mismatch")
        account_stamp = stamp
        current = _read(user_id)
        if current:
            found = _poll(user_id, current)
            if found["state"] in ("pending", "ready"):
                return found
        if not replace and cli.saved_binding(user_id):
            info = cli.checked_status(user_id)
            if info["available"]:
                session = cli.binding(user_id).get("session_id") or uuid.uuid4().hex
                return _finish(user_id, {"id": session}, "ready", "已复用当前账号的企业微信连接",
                               reused=True, binding_id=cli.binding(user_id)["binding_id"],
                               operations=info["operations"], services=info["services"],
                               identity_verified=info["identity_verified"])
            if info["binding_state"] not in ("expired", "identity_mismatch"):
                raise cli.connection_error(info["binding_state"])
        stage = _root(user_id)
        shutil.rmtree(stage, ignore_errors=True)
        config, work = stage / "config", stage / "work"
        for folder in (cli.home(user_id), stage, config, work):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        log_path = work / "bind.log"
        record = {"id": uuid.uuid4().hex, "state": "pending", "started_at": time.time(),
                  "user_id": user_id, "account_stamp": account_stamp}
        try:
            with log_path.open("w") as log:
                os.fchmod(log.fileno(), 0o600)
                process = subprocess.Popen(
                    [str(cli.launcher()), "auth", "init", "--noninteractive", "--no-browser", "--output-qrcode", "qr.png"],
                    cwd=work, env=cli.cli_env(config), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True)
            _children[record["id"]] = process
            record["pid"] = process.pid
            deadline = time.monotonic() + QR_TIMEOUT
            qr = work / "qr.png"
            while time.monotonic() < deadline:
                if qr.is_file() and qr.stat().st_size > 512:
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.15)
            if not qr.is_file() or qr.stat().st_size <= 512:
                raise OSError()
            qr.chmod(0o600)
            match = LINK_RE.search(log_path.read_text(errors="ignore"))
            record["link"] = match.group(0) if match else ""
            private_write(_session_path(user_id), record)
        except OSError:
            _stop(user_id, record)
            shutil.rmtree(stage, ignore_errors=True)
            raise bad_request("未能获取企业微信授权二维码，请稍后重试") from None
        timer = threading.Timer(SESSION_TTL, _watch, (user_id, record["id"], cli.home(user_id)))
        timer.daemon = True
        _timers[record["id"]] = timer
        timer.start()
        return _view(record)


def _completed(user_id, done):
    if done["state"] == "ready":
        info = cli.status(user_id)
        document = cli.binding(user_id)
        if (not info["available"] or not info["identity_verified"] or not document
                or done.get("identity_verified") is not True or done.get("binding_id") != document["binding_id"]):
            reason = info["binding_state"] if not info["available"] else "identity_unverified"
            return _view({"id": done["id"], "state": "failed", "binding_state": reason,
                          "message": cli.MESSAGES[reason]})
    return _view(done)


def status(user_id: int, session_id: str) -> dict:
    with cli.connection_lock(user_id):
        record = _read(user_id)
        if record and record["id"] == session_id:
            return _poll(user_id, record)
        done = _read(user_id, terminal=True)
        if done and done["id"] == session_id:
            return _completed(user_id, done)
        raise not_found("企业微信绑定会话")


def _qr_path(user_id, session_id):
    record = _read(user_id)
    if (not record or record["id"] != session_id or record.get("state") != "pending"
            or not cli.account_matches(user_id, record)):
        raise not_found("企业微信绑定会话")
    if _expired(record):
        _expire(user_id, record)
        raise not_found("二维码")
    path = _root(user_id) / "work" / "qr.png"
    if not path.is_file():
        raise not_found("二维码")
    return path


def qr_path(user_id: int, session_id: str) -> Path:
    with cli.connection_lock(user_id):
        return _qr_path(user_id, session_id)


def qr_bytes(user_id, session_id):
    with cli.connection_lock(user_id):
        return _qr_path(user_id, session_id).read_bytes()


def cancel(user_id: int, session_id: str) -> dict:
    with cli.connection_lock(user_id):
        record = _read(user_id)
        if record and record["id"] == session_id:
            return _finish(user_id, record, "cancelled", "已取消本次扫码。")
        done = _read(user_id, terminal=True)
        if done and done["id"] == session_id:
            return _completed(user_id, done)
        raise not_found("企业微信绑定会话")


def unbind(user_id: int) -> dict:
    with cli.connection_lock(user_id):
        record = _read(user_id)
        if not (cli.home(user_id) / "binding.json").exists() and not record:
            raise conflict("当前账号尚未绑定企业微信个人连接")
        if record:
            _stop(user_id, record)
        shutil.rmtree(cli.home(user_id))
        return {"state": "unbound"}
