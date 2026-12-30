"""阳江政府采购日报云端流水线。

完整步骤：
1. 采集（全链路过滤集 + 范围/类型全量集），遇接口错误自动重试并执行历史日期连通性抽查；
2. 调用小聚 DeepSeek V4 Flash 模型为每个有效项目撰写推荐理由（reason，仅供 Excel 台账使用）；
3. 重建当月累计表 data/output/招标信息汇总.xlsx（历史月份页签原样保留）；
4. 推送渠道 A：企业微信群机器人（主群 + 附加群，Markdown 日报正文 + 当月累计 Excel）；
5. 推送渠道 B：企业微信自建应用「聚成工作台」（按配置名单选人推送，Markdown 自动分段 + Excel 文件消息 + 站内留痕）。
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.storage import save_bytes, signed_url
from app.core.timeutil import TZ, now as current_now, utcnow
from app.integration.wecom import get_wecom
from app.integration.wecom.base import MessageDto
from app.models import SysNotify, SysUser
from app.services.gpcg import config_store, reasoner
from app.services.notify_service import MAX_RETRY

log = logging.getLogger("gpcg.pipeline")

VENDOR_DIR = Path(__file__).resolve().parent / "vendor"
VENDOR_SCRIPTS_DIR = VENDOR_DIR / "scripts"
_VENDOR_LOCK = threading.RLock()

MSG_TYPE = "yangjiang_gpcg_daily"
REF_TYPE = "gpcg_daily"
WORKBENCH_MARKDOWN_MAX_BYTES = 1950
GROUP_MARKDOWN_MAX_BYTES = 3950
ATTACHMENT_RETENTION_DAYS = 14

_FONT_TAG_RE = re.compile(r"</?font(?:\s+[^>]*)?>", re.IGNORECASE)


def default_target_date() -> str:
    """默认日报口径为昨天（Asia/Shanghai）。"""
    return (current_now() - timedelta(days=1)).strftime("%Y-%m-%d")


def resolve_target_date(params: dict[str, Any] | None = None) -> str:
    raw = str((params or {}).get("date") or "").strip()
    if raw:
        datetime.strptime(raw, "%Y-%m-%d")
        return raw
    return default_target_date()


def strip_font_tags(markdown_text: str) -> str:
    return _FONT_TAG_RE.sub("", markdown_text or "").strip()


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _split_oversized_line(line: str, max_bytes: int) -> list[str]:
    parts: list[str] = []
    buf = ""
    for ch in line:
        if _utf8_len(buf + ch) > max_bytes:
            if buf:
                parts.append(buf)
            buf = ch
        else:
            buf += ch
    if buf:
        parts.append(buf)
    return parts


def split_markdown_chunks(text: str, max_bytes: int = WORKBENCH_MARKDOWN_MAX_BYTES,
                          continuation_title: str = "") -> list[str]:
    """按段落/卡片空行边界切分 Markdown，确保每段严格不超过企微 UTF-8 字节上限。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if _utf8_len(cleaned) <= max_bytes:
        return [cleaned]

    blocks = [b.strip() for b in re.split(r"\n{2,}", cleaned) if b.strip()]
    raw_chunks: list[str] = []
    header_reserve = _utf8_len(f"{continuation_title}\n\n") + 24 if continuation_title else 0
    limit = max(200, max_bytes - header_reserve)
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            raw_chunks.append(current.strip())
        current = ""

    for block in blocks:
        if _utf8_len(block) <= limit:
            cand = f"{current}\n\n{block}" if current else block
            if _utf8_len(cand) <= limit:
                current = cand
            else:
                flush()
                current = block
            continue

        # 单块超限：降级按行拆分
        flush()
        line_buf = ""
        for line in block.splitlines():
            if _utf8_len(line) > limit:
                if line_buf:
                    raw_chunks.append(line_buf.strip())
                    line_buf = ""
                raw_chunks.extend(_split_oversized_line(line, limit))
                continue
            cand = f"{line_buf}\n{line}" if line_buf else line
            if _utf8_len(cand) <= limit:
                line_buf = cand
            else:
                if line_buf:
                    raw_chunks.append(line_buf.strip())
                line_buf = line
        if line_buf:
            raw_chunks.append(line_buf.strip())

    flush()
    if len(raw_chunks) <= 1 or not continuation_title:
        return raw_chunks

    total = len(raw_chunks)
    result = [raw_chunks[0]]
    for idx, chunk in enumerate(raw_chunks[1:], start=2):
        prefix = f"## {continuation_title}（续 {idx}/{total}）\n\n"
        if _utf8_len(prefix + chunk) <= max_bytes:
            result.append(prefix + chunk)
        else:
            result.append(chunk)
    return result


@contextlib.contextmanager
def _vendor_runtime(root: Path):
    """线程安全地加载原厂模块，并将数据读写路径重定向到持久化目录 root。"""
    with _VENDOR_LOCK:
        for p in (str(VENDOR_SCRIPTS_DIR), str(VENDOR_DIR)):
            if p not in sys.path:
                sys.path.insert(0, p)

        import full_collect  # type: ignore[import-not-found]
        import gdgpo_spider  # type: ignore[import-not-found]
        import monthly_xlsx  # type: ignore[import-not-found]
        import report_v2  # type: ignore[import-not-found]
        import wecom_client  # type: ignore[import-not-found]

        out_dir = root / "data" / "output"
        full_dir = out_dir / "full"
        import_dir = out_dir / "imported"
        workbook_path = out_dir / "招标信息汇总.xlsx"
        out_dir.mkdir(parents=True, exist_ok=True)
        full_dir.mkdir(parents=True, exist_ok=True)

        saved = {
            "spider_base": gdgpo_spider.BASE_DIR,
            "wecom_base": wecom_client.BASE_DIR,
            "wecom_token": wecom_client.TOKEN_CACHE,
            "wecom_ledger": wecom_client.LEDGER_PATH,
            "report_base": report_v2.BASE_DIR,
            "monthly_base": monthly_xlsx.BASE_DIR,
            "monthly_out": monthly_xlsx.OUT_DIR,
            "monthly_full": monthly_xlsx.FULL_DIR,
            "monthly_imp": monthly_xlsx.IMPORT_DIR,
            "monthly_wb": monthly_xlsx.WORKBOOK,
            "full_base": full_collect.BASE_DIR,
            "full_out": full_collect.OUT_DIR,
        }
        try:
            gdgpo_spider.BASE_DIR = str(root)
            wecom_client.BASE_DIR = str(root)
            wecom_client.TOKEN_CACHE = str(root / "data" / ".wecom_token.json")
            wecom_client.LEDGER_PATH = str(root / "data" / ".written_ids.json")
            report_v2.BASE_DIR = str(root)
            monthly_xlsx.BASE_DIR = str(root)
            monthly_xlsx.OUT_DIR = str(out_dir)
            monthly_xlsx.FULL_DIR = str(full_dir)
            monthly_xlsx.IMPORT_DIR = str(import_dir)
            monthly_xlsx.WORKBOOK = str(workbook_path)
            full_collect.BASE_DIR = str(root)
            full_collect.OUT_DIR = str(full_dir)
            yield {
                "spider": gdgpo_spider,
                "wecom": wecom_client,
                "report": report_v2,
                "monthly": monthly_xlsx,
                "full": full_collect,
            }
        finally:
            gdgpo_spider.BASE_DIR = saved["spider_base"]
            wecom_client.BASE_DIR = saved["wecom_base"]
            wecom_client.TOKEN_CACHE = saved["wecom_token"]
            wecom_client.LEDGER_PATH = saved["wecom_ledger"]
            report_v2.BASE_DIR = saved["report_base"]
            monthly_xlsx.BASE_DIR = saved["monthly_base"]
            monthly_xlsx.OUT_DIR = saved["monthly_out"]
            monthly_xlsx.FULL_DIR = saved["monthly_full"]
            monthly_xlsx.IMPORT_DIR = saved["monthly_imp"]
            monthly_xlsx.WORKBOOK = saved["monthly_wb"]
            full_collect.BASE_DIR = saved["full_base"]
            full_collect.OUT_DIR = saved["full_out"]


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _find_recent_nonempty_sample(root: Path, target_date: str) -> tuple[str, str, str, int] | None:
    """从历史 full/<date>.json 找最近一条有数据的样本，用于站点连通性复核。

    返回 (date_str, region_code, notice_type_name, expected_day_total)。
    """
    full_dir = root / "data" / "output" / "full"
    if not full_dir.is_dir():
        return None
    target_dt = datetime.strptime(target_date, "%Y-%m-%d")
    for delta in range(1, 15):
        cand_date = (target_dt - timedelta(days=delta)).strftime("%Y-%m-%d")
        fp = full_dir / f"{cand_date}.json"
        if not fp.is_file():
            continue
        try:
            payload = json.loads(fp.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        projects = payload.get("projects") or []
        if not projects:
            continue
        sample = projects[0]
        rcode = str(sample.get("_region_code") or "").strip()
        ntype = str(sample.get("notice_type") or "").strip()
        if rcode and ntype:
            return cand_date, rcode, ntype, len(projects)
    return None


def _probe_connectivity(mods: dict[str, Any], root: Path, target_date: str, cfg: dict[str, Any]) -> tuple[bool, str]:
    """抽查已知有数据的历史日期，区分「当日站点确实无新公告」与「站点接口故障」。"""
    sample = _find_recent_nonempty_sample(root, target_date)
    notice_types = (cfg.get("site") or {}).get("notice_types") or {}
    client = mods["spider"].GdgpoClient(cfg)

    if sample is not None:
        prev_date, region_code, notice_type_name, expected = sample
        raw_code = notice_types.get(notice_type_name)
        type_code = str(raw_code[0] if isinstance(raw_code, list) else (raw_code or "00101"))
        try:
            records, _ = client.query(region_code, type_code, f"{prev_date} 00:00:00", f"{prev_date} 23:59:59")
            if len(records) > 0:
                return True, f"抽查 {prev_date}（{region_code}/{type_code}）返回 {len(records)} 条（历史日全量 {expected} 条），站点正常"
            return False, f"抽查 {prev_date}（{region_code}/{type_code}）返回 0 条（历史应有数据），疑似接口异常"
        except Exception as exc:  # noqa: BLE001
            return False, f"抽查 {prev_date} 失败：{exc}"

    # 尚无历史台账时，退化为对市本级最近 3 天做一次最小查询
    start_dt = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=3)).strftime("%Y-%m-%d 00:00:00")
    end_dt = f"{target_date} 23:59:59"
    try:
        client.query("441701", "00101", start_dt, end_dt)
        return True, "接口最小连通性探测正常"
    except Exception as exc:  # noqa: BLE001
        return False, f"接口连通性探测失败：{exc}"


def _cleanup_old_attachments(root: Path, retain_days: int = ATTACHMENT_RETENTION_DAYS) -> int:
    attach_root = root / "data" / "attachments"
    if not attach_root.is_dir():
        return 0
    cutoff = (current_now() - timedelta(days=retain_days)).date()
    removed = 0
    for child in attach_root.iterdir():
        if not child.is_dir():
            continue
        try:
            d = datetime.strptime(child.name[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if d < cutoff:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed


def _filter_live_directory_users(users: list[SysUser]) -> tuple[list[SysUser], list[SysUser]]:
    """Live 模式下仅向已绑定当前企业微信通讯录的账号发送应用消息。"""
    if settings.source_mode("wecom") != "live":
        return users, []
    allowed: list[SysUser] = []
    skipped: list[SysUser] = []
    for u in users:
        marker = (u.preferences or {}).get("company_directory")
        if isinstance(marker, dict) and marker.get("corp_id") == settings.wecom_corp_id:
            allowed.append(u)
        else:
            skipped.append(u)
    return allowed, skipped


def _push_to_groups(
    mods: dict[str, Any],
    cfg_dict: dict[str, Any],
    groups: list[config_store.WebhookGroup],
    md: str,
    xlsx_path: Path,
    *,
    push_excel: bool,
    dry_run: bool,
) -> dict[str, Any]:
    active = [g for g in groups if g.enabled and g.key]
    result: dict[str, Any] = {"configured": len(active), "succeeded": [], "failed": []}
    if not active:
        return result

    chunks = split_markdown_chunks(md, max_bytes=GROUP_MARKDOWN_MAX_BYTES)
    for g in active:
        if dry_run:
            result["succeeded"].append({"name": g.name, "dry_run": True, "chunks": len(chunks)})
            continue
        client = mods["wecom"].WeComClient(cfg_dict)
        client.webhook_key = g.key
        client.dry_run = False
        try:
            for chunk in chunks:
                client.push_markdown(chunk)
            if push_excel and xlsx_path.is_file():
                client.push_file(str(xlsx_path))
            result["succeeded"].append({"name": g.name, "chunks": len(chunks), "excel": push_excel and xlsx_path.is_file()})
        except Exception as exc:  # noqa: BLE001
            log.warning("gpcg group push failed group=%s err=%s", g.name, exc)
            result["failed"].append({"name": g.name, "error": str(exc)[:300]})
    return result


def _push_to_workbench(
    db: Session,
    recipients: list[SysUser],
    date_str: str,
    md: str,
    xlsx_path: Path,
    file_link: str | None,
    *,
    push_excel: bool,
    dry_run: bool,
) -> dict[str, Any]:
    title = f"阳江政府采购日报 {date_str}"
    chunks = split_markdown_chunks(md, max_bytes=WORKBENCH_MARKDOWN_MAX_BYTES, continuation_title=title)
    allowed, skipped_dir = _filter_live_directory_users(recipients)
    result: dict[str, Any] = {
        "selected": len(recipients),
        "eligible_wecom": len(allowed),
        "recipient_names": [u.name for u in allowed],
        "skipped_unlinked": [u.name for u in skipped_dir],
        "chunks": len(chunks),
        "markdown_ok": False,
        "file_ok": False,
        "errors": [],
    }
    if not recipients:
        return result
    if dry_run:
        result["dry_run"] = True
        return result

    inapp_body = strip_font_tags(md)
    safe_link = file_link if (file_link and len(file_link) <= 255) else None
    for u in recipients:
        db.add(SysNotify(
            user_id=u.id,
            channel="inapp",
            msg_type=MSG_TYPE,
            title=title,
            content=inapp_body,
            link=safe_link,
            ref_type=REF_TYPE,
            ref_id=date_str,
            send_status=1,
            sent_at=utcnow(),
        ))
    db.flush()

    if not allowed:
        result["errors"].append("选定成员均未绑定当前企业微信通讯录")
        return result

    user_ids = [u.wecom_userid for u in allowed]
    invalid_users: set[str] = set()
    try:
        provider = get_wecom()
        md_ok = True
        for chunk in chunks:
            res = provider.send_app_message(user_ids, MessageDto("markdown", "", chunk))
            if not res.ok:
                md_ok = False
                result["errors"].append(f"日报正文推送失败：{res.error or '未知错误'}")
                break
            invalid_users.update(res.invalid_users or [])
        result["markdown_ok"] = md_ok

        if push_excel and xlsx_path.is_file():
            fres = provider.send_app_file(user_ids, xlsx_path.name, xlsx_path.read_bytes())
            if fres.ok:
                result["file_ok"] = True
                invalid_users.update(fres.invalid_users or [])
            else:
                result["errors"].append(f"Excel 附件推送失败：{fres.error or '未知错误'}")
    except Exception as exc:  # noqa: BLE001
        log.exception("gpcg workbench push failed")
        result["errors"].append(str(exc)[:300])

    err_summary = "；".join(result["errors"])[:500] or None
    for u in allowed:
        delivered = result["markdown_ok"] and (u.wecom_userid not in invalid_users)
        db.add(SysNotify(
            user_id=u.id,
            channel="wecom_app",
            msg_type=MSG_TYPE,
            title=title,
            content=inapp_body[:2000],
            link=safe_link,
            ref_type=REF_TYPE,
            ref_id=date_str,
            send_status=1 if delivered else 2,
            retry_count=0 if delivered else MAX_RETRY,
            sent_at=utcnow() if delivered else None,
            error_msg=None if delivered else (err_summary or "invalid user"),
        ))
    db.flush()
    return result


def run_daily_pipeline(
    db: Session,
    *,
    date_str: str | None = None,
    dry_run: bool = False,
    skip_group: bool = False,
    skip_workbench: bool = False,
    force_reason: bool = False,
    crawl_client=None,
) -> dict[str, Any]:
    """执行阳江政府采购日报完整流水线（采集 -> DeepSeek 推理 -> 月表更新 -> 双渠道推送）。"""
    target_date = resolve_target_date({"date": date_str} if date_str else None)
    root = config_store.data_root()
    rt_cfg = config_store.load_config(db)

    with _vendor_runtime(root) as mods:
        spider = mods["spider"]
        vendor_cfg = spider.load_config()
        json_path = root / vendor_cfg["output"]["json_dir"] / f"{target_date}.json"
        full_path = root / "data" / "output" / "full" / f"{target_date}.json"

        # ---------- 1) 采集 + 全量采集 + 异常重试与连通性复核 ----------
        def _do_crawl() -> tuple[dict[str, Any], dict[str, Any]]:
            start_dt = datetime.strptime(target_date, "%Y-%m-%d")
            end_dt = start_dt + timedelta(days=1) - timedelta(seconds=1)
            filtered = spider.run_collect(
                target_date, vendor_cfg, client=crawl_client,
                start_dt=start_dt, end_dt=end_dt, verbose=False,
            )
            full_res = spider.run_collect(
                target_date, mods["full"].table_config(), client=crawl_client,
                start_dt=start_dt, end_dt=end_dt, download_attachments=False, verbose=False,
            )
            return filtered, full_res

        crawl_res, full_res = _do_crawl()
        retried = False
        if crawl_res.get("errors") or full_res.get("errors"):
            retried = True
            log.warning("gpcg crawl hit errors on %s, retrying once: %s", target_date, crawl_res.get("errors"))
            time.sleep(3)
            crawl_res, full_res = _do_crawl()

        probe_note = ""
        if crawl_res.get("errors") or full_res.get("errors") or (crawl_res.get("stats") or {}).get("fetched", 0) == 0:
            probe_ok, probe_note = _probe_connectivity(mods, root, target_date, vendor_cfg)
            log.info("gpcg connectivity probe (%s): ok=%s %s", target_date, probe_ok, probe_note)
            if (crawl_res.get("errors") or full_res.get("errors")) and not probe_ok:
                errs = (crawl_res.get("errors") or []) + (full_res.get("errors") or [])
                raise RuntimeError(f"阳江政采网采集失败，已跳过推送（{probe_note}；错误 {len(errs)} 项：{errs[0][:120]}）")

        # 若历史已写过同日 reason 且未要求重算，保留已有 reason 避免重复消耗 token
        if json_path.is_file() and not force_reason:
            try:
                old = json.loads(json_path.read_text("utf-8"))
                old_reasons = {
                    str(p.get("id")): str(p.get("reason") or "").strip()
                    for p in (old.get("projects") or [])
                    if p.get("id") and str(p.get("reason") or "").strip()
                }
                for p in crawl_res.get("projects") or []:
                    pid = str(p.get("id") or "")
                    if pid in old_reasons and not str(p.get("reason") or "").strip():
                        p["reason"] = old_reasons[pid]
            except (OSError, ValueError):
                pass

        _atomic_write_json(json_path, crawl_res)
        _atomic_write_json(full_path, full_res)

        # ---------- 2) 小聚 DeepSeek V4 Flash 推荐理由推理 ----------
        projects = crawl_res.get("projects") or []
        rejected = crawl_res.get("rejected") or []
        reason_stats = reasoner.enrich_reasons(
            projects,
            base_dir=root,
            model_name=rt_cfg.llm_model,
            force=force_reason,
        )
        _atomic_write_json(json_path, crawl_res)

        # ---------- 3) 更新当月累计 Excel + 归档至工作台文件库 ----------
        xlsx_str, month_rows = mods["monthly"].update(date_str=target_date)
        xlsx_path = Path(xlsx_str)
        file_link = None
        if xlsx_path.is_file() and not dry_run:
            saved_file = save_bytes(
                db,
                data=xlsx_path.read_bytes(),
                filename=xlsx_path.name,
                category="gpcg_daily",
                key=f"gpcg/{target_date[:7]}/{xlsx_path.name}",
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            file_link = signed_url(saved_file, ttl=7 * 24 * 3600)

        # ---------- 4) 生成 v2 日报 Markdown ----------
        md = mods["report"].build_report(target_date, projects, len(rejected), "")

        # ---------- 5) 渠道 A：企业微信群机器人推送（图一 + 附加群） ----------
        if skip_group or not rt_cfg.group_enabled:
            group_result = {"skipped": True, "configured": len([g for g in rt_cfg.groups if g.enabled])}
        else:
            group_result = _push_to_groups(
                mods, vendor_cfg, rt_cfg.groups, md, xlsx_path,
                push_excel=rt_cfg.push_excel, dry_run=dry_run,
            )

        # ---------- 6) 渠道 B：聚成工作台自建应用选人推送（图二 + 图三名单） ----------
        if skip_workbench or not rt_cfg.workbench_enabled:
            wb_result = {"skipped": True}
        else:
            recipients = config_store.resolve_workbench_recipients(db, rt_cfg)
            wb_result = _push_to_workbench(
                db, recipients, target_date, md, xlsx_path, file_link,
                push_excel=rt_cfg.push_excel, dry_run=dry_run,
            )

    cleaned_dirs = _cleanup_old_attachments(root)

    group_failures = group_result.get("failed") or []
    wb_errors = wb_result.get("errors") or []
    status = "success"
    if not dry_run and (group_failures or wb_errors):
        status = "partial"

    stats = crawl_res.get("stats") or {}
    summary_parts = [
        f"口径 {target_date}：新增 {len(full_res.get('projects') or [])} 条",
        f"符合 {len(projects)} / 淘汰 {len(rejected)}",
        f"AI({reason_stats['model']}) {reason_stats['llm_ok']} 命中/{reason_stats['fallback']} 兜底",
        f"月表 {month_rows} 条",
    ]
    if dry_run:
        summary_parts.append("演练模式（未外发）")
    else:
        if not group_result.get("skipped"):
            summary_parts.append(f"群推送成功 {len(group_result.get('succeeded') or [])}/{group_result.get('configured', 0)}")
        if not wb_result.get("skipped"):
            summary_parts.append(
                f"工作台推送 {wb_result.get('eligible_wecom', 0)} 人"
                f"（正文{'成功' if wb_result.get('markdown_ok') else '失败'}"
                f"/Excel{'成功' if wb_result.get('file_ok') else '未发'}）"
            )
    if group_failures:
        summary_parts.append(f"群失败：{group_failures[0]['name']}")
    if wb_errors:
        summary_parts.append(f"工作台异常：{wb_errors[0]}")

    db.commit()
    return {
        "status": status,
        "rows": len(projects),
        "message": "；".join(summary_parts),
        "date": target_date,
        "retried": retried,
        "probe_note": probe_note,
        "stats": stats,
        "full_count": len(full_res.get("projects") or []),
        "month_rows": month_rows,
        "reason_stats": reason_stats,
        "group_result": group_result,
        "workbench_result": wb_result,
        "markdown": md,
        "xlsx_path": str(xlsx_path),
        "cleaned_attachment_dirs": cleaned_dirs,
    }
