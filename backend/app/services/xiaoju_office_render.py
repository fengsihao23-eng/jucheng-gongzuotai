"""Office 原版式预览。转换器与主程序只交换文档和 PDF 字节，不挂载业务目录。"""
import fcntl
import hashlib
import io
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from app.core.config import settings
from app.core.response import bad_request, BizError

FORMATS = {"doc", "docx", "ppt", "pptx"}
MAX_PDF = 96 * 1024**2
CACHE_BYTES = 384 * 1024**2
TTL = 20 * 60
TIMEOUT = 42


class RenderUnavailable(Exception):
    pass


def _validate(ext, content):
    if ext not in FORMATS:
        raise bad_request("不支持的文档类型")
    if ext in {"ppt", "doc"}:
        if not content.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
            raise bad_request("无法识别旧版 Office 文件，请检查文件格式")
        return
    try:
        with ZipFile(io.BytesIO(content)) as doc:
            files = doc.infolist()
            if len(files) > 5000 or sum(f.file_size for f in files) > 128 * 1024**2:
                raise bad_request("文档解压后超过预览限制")
            doc.getinfo("word/document.xml" if ext == "docx" else "ppt/presentation.xml")
    except (BadZipFile, KeyError, ValueError, OSError):
        raise bad_request("未能打开文档，请检查文件格式或是否已加密") from None


def _docker_pdf(ext, content):
    name = "xiaoju-render-" + uuid.uuid4().hex
    args = [
        "docker", "run", "--pull=never", "--rm", "--name", name, "--network", "none",
        "--read-only", "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--cpus", "1.5", "--memory", "1024m", "--memory-swap", "1024m", "--pids-limit", "128",
        "--ulimit", f"fsize={MAX_PDF}:{MAX_PDF}", "--tmpfs", "/tmp:rw,nosuid,nodev,size=384m,mode=1777",
        "-i", settings.assistant_office_image, ext,
    ]
    try:
        result = subprocess.run(args, input=content, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=6)
        raise
    if result.returncode:
        raise RenderUnavailable()
    return result.stdout


def _fixture_pdf(ext, content):
    """仅供本机独立测试库用合成样本验收，不作为生产环境回退。"""
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        source = path / ("input." + ext)
        source.write_bytes(content)
        exporter = "impress" if ext.startswith("ppt") else "writer"
        options = '{"ExportHiddenSlides":{"type":"boolean","value":"true"},"UseLosslessCompression":{"type":"boolean","value":"true"}}'
        subprocess.run(["soffice", "-env:UserInstallation=" + (path / "profile").as_uri(),
                        "--headless", "--norestore", "--nologo", "--nodefault", "--convert-to",
                        f"pdf:{exporter}_pdf_Export:{options}", "--outdir", temp, str(source)],
                       cwd=temp, env={"PATH": os.environ["PATH"], "HOME": temp, "LANG": "en_US.UTF-8"},
                       check=True, capture_output=True, timeout=TIMEOUT)
        output = path / "input.pdf"
        if output.stat().st_size > MAX_PDF:
            raise RenderUnavailable()
        return output.read_bytes()


@contextmanager
def _conversion_slot(root):
    # 多个 API worker 共享两把锁，避免高并发文档挤占业务进程内存。
    for i in range(2):
        with (root / f"slot-{i}").open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            yield
            return
    raise BizError(42901, "正在为其他文件排版，请稍后重试")


def _cached(path):
    try:
        if time.time() - path.stat().st_mtime < TTL:
            return path.read_bytes()
    except FileNotFoundError:
        pass
    return None


def _prune(root, keep):
    now = time.time()
    files = []
    for path in root.glob("*.pdf"):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        files.append((info.st_mtime, path, info.st_size))
    total = sum(i[2] for i in files)
    for modified, path, size in sorted(files):
        if path != keep and (now - modified >= TTL or total > CACHE_BYTES):
            path.unlink(missing_ok=True)
            total -= size


def office_pdf(ext, content, user_id):
    """每次在上游重新检查原件权限，再按账号和实际内容复用转换结果。"""
    _validate(ext, content)
    local = settings.environment == "test" and not settings.assistant_sandbox_enabled and shutil.which("soffice")
    engine = "test-soffice" if local else settings.assistant_office_image
    key = hashlib.sha256(f"{int(user_id)}:{engine}:{ext}:".encode())
    key.update(content)
    digest = key.hexdigest()
    root = Path(tempfile.gettempdir()) / f"xiaoju-office-{os.geteuid()}"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.geteuid() or root.stat().st_mode & 0o077:
        raise RenderUnavailable()
    path = root / (digest + ".pdf")
    cached = _cached(path)
    if cached:
        return cached
    try:
        # 有界分片锁，同一文件同时打开只转换一次。
        with (root / ("lock-" + digest[:2])).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            cached = _cached(path)
            if cached:
                return cached
            with _conversion_slot(root):
                pdf = _fixture_pdf(ext, content) if local else _docker_pdf(ext, content)
            if not pdf.startswith(b"%PDF-") or len(pdf) > MAX_PDF:
                raise RenderUnavailable()
            with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
                tmp.write(pdf)
            os.replace(tmp.name, path)
            _prune(root, path)
            return pdf
    except (OSError, subprocess.SubprocessError):
        raise RenderUnavailable() from None
