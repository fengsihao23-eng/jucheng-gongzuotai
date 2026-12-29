"""Safe local Anarlog CLI/MCP access for Xiaoju.

Anarlog owns the local SQLite schema and exposes a stable JSON CLI alongside
its stdio MCP server.  Xiaoju calls that CLI through the explicitly enabled
host-access boundary.  The production server keeps host access disabled, so a
cloud request can never read a user's local meeting database by accident.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from app.core.config import settings

MAX_OUTPUT_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 30
MEETING_ID_LIMIT = 200
TRANSCRIPT_LIMIT = 500


def _candidates() -> list[str]:
    configured = str(getattr(settings, "anarlog_bin", "") or "").strip()
    home = Path(settings.assistant_host_home).expanduser()
    values = [
        configured,
        shutil.which("anarlog") or "",
        shutil.which("anarlog-cli") or "",
        str(home / ".local/bin/anarlog"),
        str(home / ".cargo/bin/anarlog"),
    ]
    result: list[str] = []
    for value in values:
        if not value or value in result:
            continue
        path = Path(value).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            result.append(str(path))
    return result


def executable() -> str | None:
    return _candidates()[0] if _candidates() else None


def _base_args(binary: str) -> list[str]:
    return [binary, "--json"]


def _run(args: list[str], *, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    if not settings.assistant_host_access:
        return {"ok": False, "available": False,
                "message": "当前服务器未连接本机执行环境，Anarlog 本地 MCP 仅能在用户电脑上的小聚实例使用。"}
    binary = executable()
    if not binary:
        return {"ok": False, "available": False,
                "message": "未找到 anarlog CLI。请先在 Anarlog 桌面端安装 CLI & MCP，或配置 ANARLOG_BIN。"}
    try:
        env = {key: value for key, value in os.environ.items()
               if key not in {"ANARLOG_API_KEY", "ANARLOG_CLOUD_API_KEY"}}
        proc = subprocess.run(
            args,
            cwd=str(settings.assistant_host_home),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "available": True, "message": "Anarlog CLI 执行超时，已停止本次读取。"}
    except OSError:
        return {"ok": False, "available": False, "message": "Anarlog CLI 无法启动，请检查本机安装。"}
    raw = (proc.stdout or b"")[:MAX_OUTPUT_BYTES]
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except (TypeError, ValueError):
        detail = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:500]
        return {"ok": False, "available": True,
                "message": "Anarlog CLI 返回了无法解析的结果。" + (f" {detail}" if detail else "")}
    if proc.returncode != 0:
        if isinstance(data, dict):
            message = data.get("message") or data.get("error") or "Anarlog CLI 执行失败"
        else:
            message = "Anarlog CLI 执行失败"
        return {"ok": False, "available": True, "message": str(message)[:1000], "data": data}
    return {"ok": True, "available": True, "data": data}


async def _mcp_call_async(binary: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call the official local stdio MCP server, never a network endpoint."""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {key: value for key, value in os.environ.items()
           if key not in {"ANARLOG_API_KEY", "ANARLOG_CLOUD_API_KEY"}}
    params = StdioServerParameters(command=binary, args=["mcp"], env=env,
                                   cwd=str(settings.assistant_host_home))
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool(tool, arguments)
    if getattr(result, "isError", False):
        return {"ok": False, "available": True, "message": "Anarlog 本地 MCP 返回错误。"}
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return {"ok": True, "available": True, "data": structured}
    contents = getattr(result, "content", None) or []
    texts = [getattr(item, "text", "") for item in contents if getattr(item, "type", "") == "text"]
    if texts:
        try:
            data = json.loads("\n".join(texts))
        except ValueError:
            data = {"text": "\n".join(texts)}
        return {"ok": True, "available": True, "data": data}
    return {"ok": True, "available": True, "data": {}}


def _mcp_or_cli(tool: str, arguments: dict[str, Any], cli_args: list[str]) -> dict[str, Any]:
    """Prefer local MCP. Keep the official JSON CLI as a compatibility fallback."""
    if settings.assistant_host_access:
        binary = executable()
        if binary:
            try:
                import anyio
                return anyio.run(_mcp_call_async, binary, tool, arguments)
            except Exception:
                # Older Anarlog builds can ship the JSON CLI before the local
                # MCP tool surface is available. Fall back to that same local
                # database interface with no network access.
                pass
    return _run(cli_args)


def _bounded(value: Any, *, default: int, maximum: int) -> int:
    try:
        return max(0, min(maximum, int(value if value is not None else default)))
    except (TypeError, ValueError):
        return default


def status() -> dict[str, Any]:
    if not settings.assistant_host_access:
        return {"ok": True, "available": False, "host_access": False,
                "message": "生产服务器已关闭主机访问。请在本机开发实例或本地小聚客户端启用后使用。"}
    binary = executable()
    if not binary:
        return {"ok": True, "available": False, "host_access": True,
                "message": "未找到 anarlog CLI。"}
    result = _run([*_base_args(binary), "doctor"], timeout=15)
    return {"ok": result.get("ok", False), "available": bool(result.get("ok")),
            "host_access": True, "binary": binary,
            "message": result.get("message") or "Anarlog 本地 CLI 已就绪。",
            "data": result.get("data")}


def _meeting_args(command: str, meeting_id: str | None = None) -> list[str] | dict[str, Any]:
    binary = executable()
    if not settings.assistant_host_access or not binary:
        return {"ok": False, "available": False,
                "message": status().get("message") or "Anarlog 本地 CLI 不可用。"}
    args = [*_base_args(binary), "meetings", "--source", "local", command]
    if meeting_id:
        clean = str(meeting_id).strip()
        if not clean or len(clean) > 256 or any(ch in clean for ch in "\r\n\x00"):
            return {"ok": False, "message": "meeting_id 格式不正确。"}
        args.append(clean)
    return args


def list_meetings(query: str = "", folder_path: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
    args = _meeting_args("list")
    if isinstance(args, dict):
        return args
    if query:
        args += ["--query", str(query)[:200]]
    if folder_path:
        args += ["--folder", str(folder_path)[:300]]
    args += ["--limit", str(_bounded(limit, default=20, maximum=MEETING_ID_LIMIT)),
             "--offset", str(_bounded(offset, default=0, maximum=1000000))]
    arguments = {"query": query, "limit": _bounded(limit, default=20, maximum=MEETING_ID_LIMIT),
                 "offset": _bounded(offset, default=0, maximum=1000000)}
    if folder_path:
        arguments["folder_path"] = folder_path
    return _mcp_or_cli("list_meetings", arguments, args)


def list_folders(query: str = "", limit: int = 100, offset: int = 0) -> dict[str, Any]:
    args = _meeting_args("folders")
    if isinstance(args, dict):
        return args
    if query:
        args += ["--query", str(query)[:300]]
    args += ["--limit", str(_bounded(limit, default=100, maximum=MEETING_ID_LIMIT)),
             "--offset", str(_bounded(offset, default=0, maximum=1000000))]
    return _mcp_or_cli("list_folders", {"query": query, "limit": _bounded(limit, default=100, maximum=MEETING_ID_LIMIT),
                                        "offset": _bounded(offset, default=0, maximum=1000000)}, args)


def get_meeting(meeting_id: str) -> dict[str, Any]:
    args = _meeting_args("get", meeting_id)
    return _mcp_or_cli("get_meeting", {"meeting_id": meeting_id}, args) if isinstance(args, list) else args


def transcript(meeting_id: str, offset: int = 0, limit: int = 200) -> dict[str, Any]:
    args = _meeting_args("transcript", meeting_id)
    if isinstance(args, dict):
        return args
    args += ["--offset", str(_bounded(offset, default=0, maximum=100000000)),
             "--limit", str(_bounded(limit, default=200, maximum=TRANSCRIPT_LIMIT))]
    values = {"meeting_id": meeting_id, "offset": _bounded(offset, default=0, maximum=100000000),
              "limit": _bounded(limit, default=200, maximum=TRANSCRIPT_LIMIT)}
    return _mcp_or_cli("get_meeting_transcript", values, args)


def history(meeting_id: str, offset: int = 0, limit: int = 20) -> dict[str, Any]:
    args = _meeting_args("history", meeting_id)
    if isinstance(args, dict):
        return args
    args += ["--offset", str(_bounded(offset, default=0, maximum=1000000)),
             "--limit", str(_bounded(limit, default=20, maximum=MEETING_ID_LIMIT))]
    values = {"meeting_id": meeting_id, "offset": _bounded(offset, default=0, maximum=1000000),
              "limit": _bounded(limit, default=20, maximum=MEETING_ID_LIMIT)}
    return _mcp_or_cli("get_recurring_meeting_history", values, args)


def proposals(meeting_id: str = "", status_value: str = "pending", offset: int = 0, limit: int = 20) -> dict[str, Any]:
    binary = executable()
    if not settings.assistant_host_access or not binary:
        return status()
    status_value = status_value if status_value in {"pending", "applied", "declined", "all"} else "pending"
    args = [*_base_args(binary), "proposals", "list"]
    if meeting_id:
        args += ["--meeting", str(meeting_id)[:256]]
    args += ["--status", status_value, "--offset", str(_bounded(offset, default=0, maximum=1000000)),
             "--limit", str(_bounded(limit, default=20, maximum=MEETING_ID_LIMIT))]
    values = {"meeting_id": meeting_id or None, "status": status_value,
              "offset": _bounded(offset, default=0, maximum=1000000),
              "limit": _bounded(limit, default=20, maximum=MEETING_ID_LIMIT)}
    return _mcp_or_cli("list_proposals", values, args)


def get_proposal(proposal_id: str) -> dict[str, Any]:
    binary = executable()
    if not settings.assistant_host_access or not binary:
        return status()
    cli_args = [*_base_args(binary), "proposals", "show", str(proposal_id)[:256]]
    return _mcp_or_cli("get_proposal", {"proposal_id": proposal_id}, cli_args)


def propose_summary(meeting_id: str, content: str, target_id: str = "") -> dict[str, Any]:
    """Stage a local proposal. Anarlog itself never applies the edit here."""
    binary = executable()
    if not settings.assistant_host_access or not binary:
        return status()
    if not str(meeting_id).strip() or not str(content).strip():
        return {"ok": False, "message": "meeting_id 和摘要内容都不能为空。"}
    args = [*_base_args(binary), "proposals", "create", "--meeting", str(meeting_id)[:256],
            "--kind", "summary", "--content", str(content)[:32000]]
    if target_id:
        args += ["--target-id", str(target_id)[:256]]
    result = _mcp_or_cli("propose_summary_edit", {
        "meeting_id": meeting_id, "content": content, **({"target_id": target_id} if target_id else {})
    }, args)
    if result.get("ok"):
        result["message"] = "已在 Anarlog 本地暂存摘要提案，尚未应用。请在 Anarlog 桌面端审核并应用或拒绝。"
        result["pending"] = True
    return result


def execute(name: str, args: dict[str, Any], *, allow_writes: bool = True) -> dict[str, Any]:
    if name == "anarlog_status":
        return status()
    if name == "anarlog_list_meetings":
        return list_meetings(**args)
    if name == "anarlog_list_folders":
        return list_folders(**args)
    if name == "anarlog_get_meeting":
        return get_meeting(args.get("meeting_id", ""))
    if name == "anarlog_get_transcript":
        return transcript(args.get("meeting_id", ""), args.get("offset", 0), args.get("limit", 200))
    if name == "anarlog_get_history":
        return history(args.get("meeting_id", ""), args.get("offset", 0), args.get("limit", 20))
    if name == "anarlog_list_proposals":
        return proposals(args.get("meeting_id", ""), args.get("status", "pending"), args.get("offset", 0), args.get("limit", 20))
    if name == "anarlog_get_proposal":
        return get_proposal(args.get("proposal_id", ""))
    if name == "anarlog_propose_summary":
        if not allow_writes:
            return {"ok": False, "message": "本轮只允许查询。若要暂存 Anarlog 摘要提案，请明确提出修改请求。"}
        return propose_summary(args.get("meeting_id", ""), args.get("content", ""), args.get("target_id", ""))
    return {"ok": False, "message": "未知的 Anarlog 工具。"}
