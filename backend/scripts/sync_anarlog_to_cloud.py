#!/usr/bin/env python3
"""Anarlog 本地会议一键云同步工具（零第三方依赖，仅用 Python 3 标准库）。

用途：在安装了 Anarlog 桌面端 / CLI 的员工电脑上运行，读取本机 Anarlog 会议、
摘要、行动项与完整分页转写，幂等推送到聚成数智工作台云端共享会议库。

用法示例：
  python3 sync_anarlog_to_cloud.py --server https://juchengcc.com --token <工作台令牌>
  python3 sync_anarlog_to_cloud.py --server https://juchengcc.com --username admin --password <密码>
  python3 sync_anarlog_to_cloud.py --server https://juchengcc.com --token <令牌> --limit 20 --auto-analyze
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def find_anarlog(explicit: str = "") -> str:
    candidates = [
        explicit,
        os.environ.get("ANARLOG_BIN", ""),
        shutil.which("anarlog") or "",
        shutil.which("anarlog-cli") or "",
        str(Path.home() / ".local/bin/anarlog"),
        str(Path.home() / ".cargo/bin/anarlog"),
    ]
    for item in candidates:
        if item and Path(item).expanduser().is_file():
            return str(Path(item).expanduser())
    raise SystemExit("未找到 anarlog CLI。请先在 Anarlog 桌面端安装 CLI，或用 --anarlog-bin 指定路径。")


def run_anarlog(binary: str, args: list[str], timeout: int = 30) -> Any:
    proc = subprocess.run(
        [binary, "--json", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    raw = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"anarlog {' '.join(args)} 失败: {err or raw}")
    return json.loads(raw) if raw else {}


def extract_list(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "meetings", "items", "segments", "utterances"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                nested = extract_list(val)
                if nested:
                    return nested
    return []


def fetch_transcript(binary: str, meeting_id: str) -> list[dict]:
    segments: list[dict] = []
    offset = 0
    for _ in range(30):
        res = run_anarlog(binary, ["meetings", "--source", "local", "transcript", meeting_id, "--offset", str(offset), "--limit", "200"])
        batch = extract_list(res)
        if not batch:
            break
        segments.extend(batch)
        pg = res.get("pagination") if isinstance(res, dict) and isinstance(res.get("pagination"), dict) else {}
        next_offset = pg.get("next_offset")
        if next_offset is None or len(batch) < 200:
            break
        offset = int(next_offset)
    return segments


def api_request(server: str, path: str, body: dict, token: str = "") -> dict:
    url = server.rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"云端接口错误 HTTP {exc.code}: {detail[:400]}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"无法连接工作台服务器 {server}: {exc}") from None
    if isinstance(parsed, dict) and parsed.get("code", 0) != 0:
        raise SystemExit(f"工作台返回错误: {parsed.get('message') or parsed}")
    return parsed.get("data", parsed) if isinstance(parsed, dict) else {}


def main() -> None:
    parser = argparse.ArgumentParser(description="将本机 Anarlog 会议同步到聚成数智工作台共享会议库")
    parser.add_argument("--server", required=True, help="工作台地址，例如 https://juchengcc.com")
    parser.add_argument("--token", default="", help="工作台登录令牌（可从共享会议库同步弹窗复制）")
    parser.add_argument("--username", default="", help="工作台登录账号（未提供 --token 时使用）")
    parser.add_argument("--password", default="", help="工作台登录密码")
    parser.add_argument("--anarlog-bin", default="", help="anarlog 可执行文件路径")
    parser.add_argument("--query", default="", help="按关键词筛选本机会议")
    parser.add_argument("--limit", type=int, default=20, help="最多同步多少场最新会议（默认 20）")
    parser.add_argument("--visibility", choices=["company", "department", "selected"], default="company")
    parser.add_argument("--auto-analyze", action="store_true", help="同步后自动执行 AI 分析与白板构建")
    parser.add_argument("--dry-run", action="store_true", help="仅预览将要同步的会议，不上传云端")
    args = parser.parse_args()

    binary = find_anarlog(args.anarlog_bin)
    doc = run_anarlog(binary, ["doctor"])
    if not (doc.get("data") or {}).get("ready", True):
        raise SystemExit(f"Anarlog 本机数据库未就绪: {doc}")

    list_cmd = ["meetings", "--source", "local", "list", "--limit", str(max(1, min(args.limit, 100))), "--offset", "0"]
    if args.query:
        list_cmd += ["--query", args.query]
    listed = run_anarlog(binary, list_cmd)
    meetings = extract_list(listed)
    if not meetings:
        print("本机 Anarlog 中没有匹配的会议记录。")
        return

    print(f"在本机 Anarlog 中发现 {len(meetings)} 场会议，开始采集详情与转写…")
    bundle: list[dict] = []
    for item in meetings:
        mid = str(item.get("id") or item.get("meeting_id") or "").strip()
        if not mid:
            continue
        detail = run_anarlog(binary, ["meetings", "--source", "local", "get", mid])
        record = dict(detail.get("data") if isinstance(detail, dict) and isinstance(detail.get("data"), dict) else detail)
        record.setdefault("id", mid)
        record["transcript_segments"] = fetch_transcript(binary, mid)
        bundle.append(record)
        print(f"  - {record.get('title') or mid} ({len(record['transcript_segments'])} 段转写)")

    if args.dry_run:
        print(f"[Dry-Run] 共准备 {len(bundle)} 场会议，未执行上传。")
        return

    token = args.token.strip()
    if not token:
        if not (args.username and args.password):
            raise SystemExit("请提供 --token 或 --username 与 --password")
        auth_data = api_request(args.server, "/api/v1/auth/login", {"username": args.username, "password": args.password})
        token = str(auth_data.get("token") or "")
        if not token:
            raise SystemExit("登录失败，未获得令牌")

    result = api_request(
        args.server,
        "/api/v1/meetings/anarlog/import",
        {
            "meetings": bundle,
            "visibility": args.visibility,
            "auto_analyze": args.auto_analyze,
        },
        token=token,
    )
    print(result.get("message") or f"同步完成：新增 {result.get('created', 0)}，更新 {result.get('updated', 0)}")


if __name__ == "__main__":
    main()
