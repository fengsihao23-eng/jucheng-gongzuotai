"""Pi 原生工具运行于无网络、无密钥的独立 Docker 容器。"""
import json
import logging
import os
import shutil
import stat
import subprocess
import threading
import time
import uuid
from pathlib import Path, PurePosixPath

from app.core.config import settings
from app.core.response import bad_request, forbidden, not_found
from app.services import xiaoju_sessions as sessions

log = logging.getLogger("xiaoju.workspace")

TOOLS = {"read", "write", "edit", "bash", "grep", "find", "ls"}
MAX_FILE = 50 * 1024 * 1024
MAX_WORKSPACE = 200 * 1024 * 1024
FALLBACK_SANDBOX_IMAGE = "jucheng-xiaoju-workspace:1.3.0"
IMAGE_PROBE_TTL_SECONDS = 30.0

_V2_PACKAGES = [
    "python3", "pandas", "numpy", "matplotlib", "pypdf", "openpyxl",
    "python-docx", "pillow", "chardet", "python-pptx", "PyMuPDF", "pdfplumber", "fonts-noto-cjk",
]
_V1_PACKAGES = ["python3", "openpyxl", "python-docx", "pillow"]

_probe_lock = threading.Lock()
_probe_cache: dict[str, tuple[float, str, dict]] = {}
_task_containers_lock = threading.Lock()
_task_containers: dict[str, tuple[str, int, str]] = {}  # task_id -> (container_name, user_id, session_id)


class WorkspaceLimit(ValueError):
    pass


def clear_image_cache() -> None:
    """清除沙箱镜像能力探针缓存（便于测试或镜像升级后立即生效）。"""
    with _probe_lock:
        _probe_cache.clear()


def _image_exists(image: str) -> bool:
    if not image or not shutil.which("docker"):
        return False
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True, text=True, timeout=5,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def _image_version(image: str) -> str:
    _, _, tag = image.rpartition(":")
    return tag if ":" in image and tag else "unknown"


def _packages_for_image(image: str) -> list[str]:
    version = _image_version(image)
    if version.startswith("2.") or version == "latest":
        return list(_V2_PACKAGES)
    return list(_V1_PACKAGES)


def resolve_sandbox_image(*, force_refresh: bool = False) -> tuple[str, dict]:
    """探测宿主机沙箱镜像：优先使用配置镜像（默认 v2.0.0），未构建时优雅回退至 v1.3.0。"""
    configured = (settings.assistant_sandbox_image or "jucheng-xiaoju-workspace:2.0.0").strip()
    docker_ok = bool(shutil.which("docker"))
    cache_key = f"{int(settings.assistant_sandbox_enabled)}:{int(docker_ok)}:{configured}"
    now = time.monotonic()
    if not force_refresh:
        with _probe_lock:
            cached = _probe_cache.get(cache_key)
            if cached and now - cached[0] < IMAGE_PROBE_TTL_SECONDS:
                return cached[1], dict(cached[2])

    active = configured
    fallback = False
    image_present = False

    if docker_ok:
        if _image_exists(configured):
            image_present = True
        elif configured != FALLBACK_SANDBOX_IMAGE and _image_exists(FALLBACK_SANDBOX_IMAGE):
            active = FALLBACK_SANDBOX_IMAGE
            fallback = True
            image_present = True
            log.warning("沙箱镜像 %s 尚未构建，已自动降级使用兼容镜像 %s", configured, active)

    version = _image_version(active)
    info = {
        "enabled": bool(settings.assistant_sandbox_enabled),
        "docker_available": docker_ok,
        "configured_image": configured,
        "active_image": active,
        "fallback": fallback,
        "image_present": image_present,
        "version": version,
        "cjk_fonts": version.startswith("2.") or version == "latest",
        "packages": _packages_for_image(active),
    }
    with _probe_lock:
        _probe_cache[cache_key] = (now, active, info)
    return active, dict(info)


def capabilities(*, force_refresh: bool = False) -> dict:
    """返回当前沙箱镜像与运行能力探针结果。"""
    _, info = resolve_sandbox_image(force_refresh=force_refresh)
    return info


def over_limit(path):
    stack, total, count = [(path, 0)], 0, 0
    while stack:
        directory, depth = stack.pop()
        if depth > 64:
            return True
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    count += 1
                    if count > 10000:
                        return True
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
                    elif stat.S_ISDIR(info.st_mode):
                        stack.append((Path(entry.path), depth + 1))
                    if total > MAX_WORKSPACE:
                        return True
        except FileNotFoundError:
            continue
        except PermissionError:
            return True
    return False


def root():
    return settings.assistant_workspace_root or settings.storage_dir.parent / "xiaoju" / "workspaces"


def folder(user_id, session_id):
    return root() / str(int(user_id)) / sessions.identifier(session_id)


def available():
    return settings.assistant_sandbox_enabled and bool(shutil.which("docker"))


def prepare(user_id, session_id):
    path = folder(user_id, session_id)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.geteuid() == 0:
        os.chown(path, 10001, 10001)
    return path


def import_attachment(user_id, session_id, attachment_id):
    from app.services import xiaoju_business_state as state
    record, source = state.attachment(attachment_id, user_id)
    target = prepare(user_id, session_id) / "uploads"
    target.mkdir(exist_ok=True)
    name = attachment_id + "_" + Path(record["filename"]).name
    dest = target / name
    if dest.is_symlink() or target.is_symlink():
        raise forbidden("工作文件目录无效")
    # 按附件大小与内容摘要幂等复用，避免长对话每轮重复全量拷贝大文件。
    expected_size = int(record.get("size") or 0)
    expected_sha = str(record.get("sha256") or "")
    stamp = target / f".{attachment_id}.sha256"
    if (dest.is_file() and not dest.is_symlink() and expected_size > 0
            and dest.stat().st_size == expected_size and expected_sha
            and stamp.is_file() and not stamp.is_symlink()):
        try:
            if stamp.read_text().strip() == expected_sha:
                return "/workspace/uploads/" + name
        except OSError:
            pass
    from app.services.xiaoju_tools import private_bytes
    private_bytes(dest, source.read_bytes())
    if expected_sha:
        private_bytes(stamp, expected_sha.encode("utf-8"))
    if os.geteuid() == 0:
        os.chown(target, 10001, 10001)
        os.chown(dest, 10001, 10001)
        if stamp.exists():
            os.chown(stamp, 10001, 10001)
    return "/workspace/uploads/" + name


def _mount(user_id, session_id):
    relative = f"{int(user_id)}/{sessions.identifier(session_id)}"
    if settings.assistant_workspace_volume:
        return f"type=volume,src={settings.assistant_workspace_volume},dst=/workspace,volume-subpath={relative}"
    return f"type=bind,src={folder(user_id, session_id).resolve()},dst=/workspace"


def _base_docker_args(container: str, user_id: int, session_id: str, task_id: str, mem_limit: str) -> list[str]:
    uid, gid = (10001, 10001) if os.geteuid() == 0 else (os.getuid(), os.getgid())
    return [
        "--name", container, "--network", "none", "--read-only",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", f"{uid}:{gid}",
        "--cpus", "1", "--memory", mem_limit, "--memory-swap", mem_limit, "--pids-limit", "64",
        "--ulimit", f"fsize={MAX_FILE}:{MAX_FILE}", "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
        "--mount", _mount(user_id, session_id), "--workdir", "/workspace", "--env", "HOME=/tmp",
        "--env", "MPLCONFIGDIR=/tmp/.matplotlib", "--env", "FONTCONFIG_CACHE=/tmp/.fontconfig",
        "--env", "PI_OFFLINE=1", "--label", "jucheng.xiaoju=true", "--label", f"jucheng.task={task_id}",
    ]


def _ensure_task_container(user_id: int, session_id: str, task_id: str, active_image: str, mem_limit: str) -> str | None:
    """在单次任务生命周期内复用同一个无网受限容器，消除重复冷启动 1.94GB 镜像开销。"""
    if not task_id or not getattr(settings, "assistant_sandbox_reuse", True):
        return None
    with _task_containers_lock:
        existing = _task_containers.get(task_id)
        if existing and existing[1] == int(user_id) and existing[2] == session_id:
            return existing[0]
    container = "xiaoju-pool-" + uuid.uuid4().hex[:16]
    ttl = max(120, int(settings.assistant_task_timeout_seconds) + 60)
    cmd = ["docker", "run", "-d", "--rm", *_base_docker_args(container, user_id, session_id, task_id, mem_limit),
           active_image, "sleep", str(ttl)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if proc.returncode != 0:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    with _task_containers_lock:
        _task_containers[task_id] = (container, int(user_id), session_id)
    return container


def release_task_container(task_id: str) -> None:
    """任务结束、取消或异常退出时立即销毁复用的任务级沙箱容器。"""
    if not task_id:
        return
    with _task_containers_lock:
        entry = _task_containers.pop(task_id, None)
    if entry:
        try:
            subprocess.run(["docker", "rm", "-f", entry[0]], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


def _decode_workspace_output(output: bytes | str):
    """Decode one JSON response without letting malformed bytes kill a task."""
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    return json.loads(output)


def execute(user_id, session_id, tool, args, task_id=""):
    sessions.load(user_id, session_id)  # 每次调用重新核对权限，含密码/连接变更。
    if not available():
        return {"content": [{"type": "text", "text": "独立执行环境尚未启用，请联系管理员完成部署。"}], "isError": True}
    if tool not in TOOLS or not isinstance(args, dict):
        raise bad_request("未知的工作文件工具")
    prepare(user_id, session_id)
    active_image, image_info = resolve_sandbox_image()
    # v2.0 镜像内置 pandas/matplotlib，预留 512MB 内存上限避免图表渲染 OOM，仍严守无网络与只读根文件系统。
    mem_limit = "512m" if image_info.get("cjk_fonts") else "384m"
    reused_container = _ensure_task_container(user_id, session_id, task_id, active_image, mem_limit)
    ephemeral_container = None
    if reused_container:
        command = ["docker", "exec", "-i", reused_container, "node", "/runtime/workspace.mjs"]
    else:
        ephemeral_container = "xiaoju-" + uuid.uuid4().hex
        command = ["docker", "run", "--rm", *_base_docker_args(ephemeral_container, user_id, session_id, task_id, mem_limit),
                   "-i", active_image, "node", "/runtime/workspace.mjs"]
    # 容器文件系统中没有 API 配置、数据库凭证、Docker socket 或其他员工工作文件。
    aborted = False
    try:
        # Keep the protocol on bytes until the JSON frame is decoded below.  A
        # workspace command may accidentally emit a non-UTF-8 byte sequence
        # while inspecting a binary attachment.  ``text=True`` makes
        # ``subprocess`` decode stdout before we can contain that bad output,
        # which used to abort the whole Xiaoju task with UnicodeDecodeError.
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + settings.assistant_sandbox_timeout_seconds
        last_limit_check = time.monotonic()
        initial = json.dumps({"tool": tool, "args": args})
        while True:
            try:
                payload = initial.encode("utf-8") if initial is not None else None
                output, _ = process.communicate(input=payload, timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                initial = None
                now_t = time.monotonic()
                if now_t - last_limit_check >= 2.0:
                    last_limit_check = now_t
                    if over_limit(folder(user_id, session_id)):
                        aborted = True
                        raise WorkspaceLimit()
                if task_id:
                    from app.services.xiaoju_service import _load, task_root
                    if _load(task_root(), task_id).get("cancel_requested"):
                        aborted = True
                        raise subprocess.TimeoutExpired(command, 0)
                if now_t > deadline:
                    aborted = True
                    raise subprocess.TimeoutExpired(command, settings.assistant_sandbox_timeout_seconds)
        if process.returncode:
            if reused_container:
                # 复用容器可能意外退出，清理缓存下次重建。
                release_task_container(task_id)
            return {"content": [{"type": "text", "text": "工作文件工具未完成，请核对文件或脚本后重试。"}], "isError": True}
        if len(output) > 8 * 1024 * 1024:
            raise ValueError("tool response too large")
        # Replacement keeps the JSON frame parseable and marks only the
        # malformed characters in the returned text.  The workspace tool
        # result remains bounded by the Node-side truncation above.
        value = _decode_workspace_output(output)
        if over_limit(folder(user_id, session_id)):
            aborted = True
            raise WorkspaceLimit()
        return value
    except WorkspaceLimit:
        return {"content": [{"type": "text", "text": "工作文件超过 200MB、10000 个文件或目录层级限制，已停止脚本；请清理后重试。"}], "isError": True}
    except subprocess.TimeoutExpired:
        return {"content": [{"type": "text", "text": "脚本超过执行时限，已停止；已保存的工作文件仍在。"}], "isError": True}
    except (OSError, ValueError):
        if reused_container:
            release_task_container(task_id)
        return {"content": [{"type": "text", "text": "独立执行环境暂时不可用，请稍后重试。"}], "isError": True}
    finally:
        if aborted and reused_container:
            # 超时、超配额或取消时立刻销毁复用容器，彻底杀掉容器内遗留子进程。
            release_task_container(task_id)
        if ephemeral_container and (aborted or ('process' in locals() and process.poll() is None)):
            try:
                subprocess.run(["docker", "rm", "-f", ephemeral_container], capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
        if 'process' in locals():
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def list_files(user_id, session_id):
    sessions.load(user_id, session_id)
    path = folder(user_id, session_id)
    files = []
    if not path.exists():
        return files
    stack = [(path, 0)]
    while stack:
        directory, depth = stack.pop()
        if depth > 64:
            continue
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.name.startswith("."):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    target = Path(entry.path)
                    if stat.S_ISDIR(info.st_mode):
                        if len(stack) < 1000:
                            stack.append((target, depth + 1))
                    elif stat.S_ISREG(info.st_mode):
                        files.append({"path": target.relative_to(path).as_posix(), "size": info.st_size, "modified": info.st_mtime_ns // 1000000})
                    if len(files) >= 500:
                        return files
        except (FileNotFoundError, PermissionError):
            continue
    return sorted(files, key=lambda f: f["path"])


def read_file(user_id, session_id, name):
    sessions.load(user_id, session_id)
    parts = PurePosixPath(name).parts
    if not parts or len(parts) > 64 or len(name) > 4096 or name.startswith("/") or any(p in {"..", "."} or p.startswith(".") for p in parts):
        raise forbidden("只能下载当前对话的工作文件")
    # openat + O_NOFOLLOW 逐级打开，避免脚本创建目录/文件软链接绕过账号范围。
    descriptors = []
    try:
        fd = os.open(folder(user_id, session_id), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(fd)
        for part in parts[:-1]:
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            descriptors.append(fd)
        handle = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        descriptors.append(handle)
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            raise bad_request("文件不可下载或超过 50MB")
        with os.fdopen(os.dup(handle), "rb") as stream:
            return stream.read(MAX_FILE + 1), parts[-1]
    except OSError:
        raise not_found("工作文件") from None
    finally:
        for fd in reversed(descriptors):
            os.close(fd)
