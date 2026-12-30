"""体育综合售后。只发布同一版、年表与月表逐项相符的跳绳问题汇总。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
import re
import secrets
import unicodedata

import httpx

from app.core.audit import log_op
from app.core.config import settings
from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError, bad_request, forbidden, not_found
from app.core.timeutil import utcnow
from app.models import OpsProject
from app.services import contract_workbook_sync as contracts, dict_service, operations_scope as scope
from app.services import operations_performance as performance
from app.services.contract_workbook_source import cell_value, fetch_workbook

log = logging.getLogger(__name__)
JOB = "sports_after_sales_sync"
YEAR = 2026
TITLE = f"{YEAR}年跳绳问题汇总"
FEED_URL = "https://juchengcc.com/api/v1/operations/sports-after-sales/feed"


def _text(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))


def _number(raw, *, share=False):
    text = _text(raw) if isinstance(raw, str) else str(raw)
    try:
        value = Decimal(text.rstrip("%")) / 100 if share and text.endswith("%") else Decimal(text)
    except (InvalidOperation, ValueError):
        raise bad_request("跳绳汇总包含空白或非数字，请核对条数和占比") from None
    if not value.is_finite() or value < 0 or value > (1 if share else 10**9):
        raise bad_request("跳绳汇总的条数或占比超出范围")
    if not share and value != int(value):
        raise bad_request("问题条数应为整数")
    return float(value) if share else int(value)


def _month(raw):
    text = _text(raw)
    match = re.fullmatch(r"(?:(\d{4})[年./-])?(\d{1,2})月?", text)
    if match and int(match[1] or YEAR) == YEAR and 1 <= int(match[2]) <= 12:
        return int(match[2])
    if re.fullmatch(r"\d{5}(?:\.\d+)?", text):
        # 企微返回 Excel 日期序号，不能按行号或每 30 天推算月份。
        day = date(1899, 12, 30) + timedelta(days=int(float(text)))
        if day.year == YEAR:
            return day.month
    raise bad_request(f"按月汇总存在无法识别的 {YEAR} 年月份")


def _tables(sheets):
    if len(sheets) != 2 or {s["name"].strip() for s in sheets} != {"按年汇总", "按月汇总"}:
        raise bad_request("企微子表有变化，请核对按年汇总和按月汇总")
    tables = {}
    for sheet in sheets:
        rows = []
        for entry in sheet["rows"]:
            cells = [cell_value(c) for c in entry["cells"]]
            while cells and cells[-1] in (None, ""):
                cells.pop()
            if cells:
                rows.append(cells)
        tables[sheet["name"].strip()] = rows
    return tables


def parse(tables):
    """保留源表序号、完整问题描述、原表占比和所有零值。按名称对齐列，拒绝不完整的更改。"""
    annual, monthly = tables["按年汇总"], tables["按月汇总"]
    if (len(annual) < 3 or any(len(row) != 4 for row in annual)
            or list(map(_text, annual[0])) != ["序号", "问题类别", "全年条数(每日求和)", "占比"]
            or _text(annual[-1][1]) != "全年总计"):
        raise bad_request("按年汇总的表头、行或总计不完整")
    if (len(monthly) != 14 or any(len(row) != len(annual) for row in monthly)
            or _text(monthly[0][0]) != "月份" or _text(monthly[0][-1]) != "月度合计"
            or _text(monthly[-1][0]) != "全年总计"):
        raise bad_request("按月汇总须包含全部类别、12 个月和总计")

    columns = {_text(name): i for i, name in enumerate(monthly[0][1:-1], 1)}
    names = {_text(row[1]) for row in annual[1:-1]}
    if not all(names) or len(names) != len(annual) - 2 or names != set(columns):
        raise bad_request("年表和月表的问题类别缺失、重复或不一致")
    months = sorted((_month(row[0]), [_number(c) for c in row[1:]]) for row in monthly[1:-1])
    if [m for m, _ in months] != list(range(1, 13)):
        raise bad_request("按月汇总有重复或缺失的月份")
    for month, values in months:
        if sum(values[:-1]) != values[-1]:
            raise bad_request(f"{month} 月的问题条数与月度合计不符")
    total = _number(annual[-1][2])
    if (not total or total != sum(row[-1] for _, row in months) or total != _number(monthly[-1][-1])
            or _number(annual[-1][3], share=True) != 1):
        raise bad_request("跳绳全年总计为空或与月表合计不符")

    categories = []
    for index, label, count, raw_share in annual[1:-1]:
        column = columns[_text(label)]
        values = [row[column - 1] for _, row in months]
        count, share = _number(count), _number(raw_share, share=True)
        if count != sum(values) or count != _number(monthly[-1][column]):
            raise bad_request("同一类别在年表、月表及全年总计中的条数不一致")
        if abs(share - count / total) > 0.000501:
            raise bad_request("按年汇总的类别占比与全年条数不符")
        categories.append({"index": _number(index), "label": str(label).strip(), "total": count,
                           "share": share, "values": values})
    if len({c["index"] for c in categories}) != len(categories):
        raise bad_request("按年汇总的问题序号重复")
    return {"year": YEAR, "total": total, "categories": categories,
            "monthly": [row[-1] for _, row in months]}


def _project(db):
    ident = settings.sports_after_sales_project_id
    project = db.get(OpsProject, ident) if ident else None
    if scope.sports_project(project) and "after_sales" in scope.enabled_features(db, project):
        return project
    return None


def _state(db, project):
    value = dict_service.get(db, JOB, str(project.id)) or {}
    return value if value.get("docid") == settings.sports_after_sales_docid else {}


def _stale(checked_at, *, replica=False):
    # 同步专用实例在奇数小时执行，主站在偶数小时执行。
    limit = SYNC_MINUTES + 10 + (60 if replica else 0)
    return not checked_at or utcnow() - datetime.fromisoformat(checked_at) > timedelta(minutes=limit)


def view(db, principal, project):
    if not scope.sports_project(project):
        raise not_found("售后处理登记")
    state = _state(db, project)
    replica = settings.sports_after_sales_replica
    checked = state.get("source_checked_at")
    return {"source": {"title": TITLE, "url": (f"https://doc.weixin.qq.com/sheet/{settings.sports_after_sales_docid}"
                                             if settings.sports_after_sales_docid else ""),
                       "revision": state.get("revision"), "checked_at": state.get("checked_at"),
                       "source_checked_at": checked, "synced_at": state.get("synced_at"),
                       "last_error": state.get("last_error"), "replica": replica, "poll_minutes": SYNC_MINUTES,
                       "stale": bool(state.get("last_error") or _stale(checked, replica=replica)
                                     or _stale(state.get("checked_at"))),
                       "can_sync": performance._can_sync(performance._fixed_source(db), principal)},
            "report": parse(state["tables"]) if state.get("tables") else None}


def feed(db, key):
    """副站专用，固定单表，只返回校验通过的汇总值，不接受来源、用户或项目参数。"""
    expected = settings.sports_after_sales_feed_key.get_secret_value()
    if (settings.sports_after_sales_replica or len(expected) < 32
            or not secrets.compare_digest(key.encode(), expected.encode())):
        raise forbidden()
    project = _project(db)
    state = _state(db, project) if project else {}
    if state.get("last_error") or not state.get("tables") or _stale(state.get("source_checked_at")):
        raise bad_request("主站暂无最新的已核对跳绳汇总")
    parse(state["tables"])
    return {k: state[k] for k in ("docid", "revision", "tables", "source_checked_at", "synced_at")}


def _replicated():
    key = settings.sports_after_sales_feed_key.get_secret_value()
    if len(key) < 32:
        raise bad_request("尚未配置售后汇总只读同步")
    try:
        response = httpx.get(FEED_URL, headers={"X-Sports-Feed-Key": key}, timeout=12,
                             follow_redirects=False, trust_env=False)
        response.raise_for_status()
        payload = response.json()["data"]
        if payload["docid"] != settings.sports_after_sales_docid or _stale(payload["source_checked_at"]):
            raise ValueError()
        return {k: payload[k] for k in ("tables", "revision", "source_checked_at", "synced_at")}
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise bad_request("暂时无法获取主站最新的已核对跳绳汇总") from None


def _wecom(db, workbook, previous):
    if not workbook or not workbook.config.get("enabled") or not workbook.config.get("binding_id"):
        raise bad_request("请检查工作台的企业微信固定来源授权")
    actor = contracts.reader(db, workbook.config)
    config = {"reader_id": actor.id, "binding_id": workbook.config["binding_id"], "docid": settings.sports_after_sales_docid,
              "format": "workbook", "arrears_only": True}  # 与客服表相同，只读缓存值、版本复核、限流重试
    revision, sheets = fetch_workbook(config, previous, max_cells=20000)
    now = utcnow().isoformat()
    update = {"revision": revision, "source_checked_at": now}
    if sheets is not None:
        update.update(tables=_tables(sheets), synced_at=now)
    return update


def sync(db, principal=None, project=None):
    if project is not None and not scope.sports_project(project):
        raise not_found("售后处理登记")
    project = _project(db)
    if not project:
        return {"status": "skipped", "rows": 0, "message": "未启用体育综合售后处理登记"}
    workbook = performance._fixed_source(db)
    if principal and not performance._can_sync(workbook, principal):
        raise forbidden("仅绑定账号可手动检查售后汇总")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{5,200}", settings.sports_after_sales_docid):
        raise bad_request("请先配置跳绳汇总的企微文档标识")
    contracts.lock(db, JOB)
    old = _state(db, project)
    previous = old.get("revision") if old.get("tables") else None
    try:
        update = _replicated() if settings.sports_after_sales_replica else _wecom(db, workbook, previous)
        if previous and int(update["revision"]) < int(previous):
            raise bad_request("返回的跳绳汇总版本早于已发布版本")
        candidate = {**old, **update}
        report = parse(candidate["tables"])
        changed = previous != candidate["revision"]
        if not changed and old["tables"] != candidate["tables"]:
            raise bad_request("同一版本的跳绳汇总内容不一致")
    except Exception as exc:
        message = exc.message if isinstance(exc, BizError) else "售后汇总暂未完成同步，请检查来源"
        log.warning("sports after-sales sync failed (%s)", type(exc).__name__)
        dict_service.put(db, JOB, str(project.id), {**old, "docid": settings.sports_after_sales_docid, "checked_at": utcnow().isoformat(),
                                                   "last_error": message})
        db.commit()
        if principal:
            raise bad_request(message) from None
        return {"status": "failed", "rows": 0, "message": message}

    candidate.update(docid=settings.sports_after_sales_docid, checked_at=utcnow().isoformat(), last_error=None)
    dict_service.put(db, JOB, str(project.id), candidate)
    log_op(db, principal.id if principal else None, "operations.after_sales.sync", "ops_project", project.id,
           after={"revision": candidate["revision"], "total": report["total"], "changed": changed})
    db.commit()
    return {"changed": changed, "rows": len(report["categories"]) + 12 if changed else 0,
            "message": f"已同步跳绳问题 {report['total']} 条" if changed else "已是最新的跳绳问题汇总"}
