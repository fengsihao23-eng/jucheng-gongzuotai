"""Publish only the operations section of the cumulative market performance report."""
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from io import BytesIO
import logging
import re
import unicodedata
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select
from sqlalchemy.orm import defer

from app.core.audit import log_op
from app.core.config import settings
from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError, bad_request, forbidden
from app.core.timeutil import utcnow
from app.models import ContractWorkbook
from app.services import business_workbook as business, contract_workbook_sync as contracts
from app.services import dict_service, wecom_import_formats, wecom_sync_reader as reader
from app.services.contract_workbook_layout import norm, text
from app.services.xlsx_compat import repair_empty_fills

log = logging.getLogger(__name__)
JOB = DICTIONARY = "operations_performance_sync"
FILENAME = re.compile(r"(20\d{2})年市场部业绩月统计\(1[-–—~至](1[0-2]|[1-9])月\)\.xlsx")
FOLDER = "市场部月度报表共享库/市场业绩明细报表"
SHEET = "总体业绩"
KEYWORD = "市场部业绩月统计"
ZERO = Decimal("0.00")
TOLERANCE = Decimal("0.000001")


def _period(name):
    normalized = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text(name))).lower()
    match = FILENAME.fullmatch(normalized)
    return tuple(map(int, match.groups())) if match else None


def _amount(value):
    if norm(value) in {"", "-", "—", "–", "/"}:
        return ZERO
    amount = business.number(value)
    if amount is None:
        raise bad_request("运营项目业绩有无法读取的金额，请先在原表更新并保存计算结果")
    return amount


def _matches(left, right):
    return all(abs(a - b) <= TOLERANCE for a, b in zip(left, right, strict=True))


def parse_report(payload, name):
    period = _period(name)
    if not period:
        raise bad_request("请选择文件名标有 1 至 N 月的累计市场业绩统计表")
    year, end_month = period
    try:
        with ZipFile(BytesIO(payload)) as archive:
            entries = archive.infolist()
            if len(entries) > 2000 or sum(entry.file_size for entry in entries) > 4 * wecom_import_formats.MAX_BYTES:
                raise bad_request("市场业绩表解压后超出同步上限")
            payload = repair_empty_fills(archive, payload)
        workbook = load_workbook(BytesIO(payload), read_only=True, data_only=True, keep_links=False)
        try:
            if SHEET not in workbook.sheetnames:
                raise bad_request(f"最新工作簿中找不到「{SHEET}」子表")
            sheet = workbook[SHEET]
            if sheet.max_row is not None and sheet.max_row > 2000:
                raise bad_request("总体业绩行数超出同步上限")
            values = list(sheet.iter_rows(max_row=min(sheet.max_row or 2001, 2001), max_col=64, values_only=True))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, ValueError):
        raise bad_request("市场业绩明细报表原件无法读取") from None

    headings = [i for i, row in enumerate(values)
                if tuple(map(norm, row[:4])) == ("项目类型", "区域", "实际跟进", "项目性质")]
    if len(headings) != 1:
        raise bad_request("总体业绩的项目或月份表头待核对")
    header_index = headings[0]
    header = [norm(value) for value in values[header_index]]
    months = [f"{month}月" for month in range(1, end_month + 1)]
    labels = months + ["总计"]
    if any(header.count(label) != 1 for label in labels):
        raise bad_request("总体业绩的月份或总计列不完整")
    columns = [header.index(label) for label in labels]
    later_months = {f"{m}月" for m in range(end_month + 1, 13)}
    later_columns = [i for i, label in enumerate(header) if label in later_months]

    body = values[header_index + 1:]
    groups = [i for i, row in enumerate(body) if norm(row[0]) == "运营项目"]
    if len(groups) != 1:
        raise bad_request("总体业绩中无法唯一识别「运营项目」分组")
    start = groups[0]
    end = next((i for i in range(start + 1, len(body)) if norm(body[i][0])), len(body))
    total = [_amount(body[start][col]) for col in columns]
    if any(_amount(body[start][col]) for col in later_columns):
        raise bad_request("源表包含超出文件名统计月份的运营业绩，请核对累计月份")

    projects = defaultdict(lambda: [ZERO] * len(columns))
    for row in body[start + 1:end]:
        name = text(row[2])
        # Column B contains the region subtotal; column D contains project subcategories.
        if not name or norm(row[3]) or norm(name) in {"-", "—", "总计", "小计"}:
            continue
        amounts = [_amount(row[col]) for col in columns]
        if (any(_amount(row[col]) for col in later_columns)
                or abs(sum(amounts[:-1], ZERO) - amounts[-1]) > TOLERANCE):
            raise bad_request("运营项目分项的月份或合计有差异，请核对原表")
        projects[name] = [prior + value for prior, value in zip(projects[name], amounts, strict=True)]
    computed = [sum((values[i] for values in projects.values()), ZERO) for i in range(len(columns))]
    if not projects or not _matches(computed, total) or abs(sum(total[:-1], ZERO) - total[-1]) > TOLERANCE:
        raise bad_request("运营项目分项或月份合计与原表不一致，已保留上次成功数据")

    def brief(name, amounts):
        return {"name": name, "amounts": [business.decimal_text(amount) for amount in amounts[:-1]],
                "total": business.decimal_text(amounts[-1])}

    return {"year": year, "months": list(range(1, end_month + 1)), "summary": brief("运营项目合计", total),
            "projects": [brief(name, amounts) for name, amounts in projects.items()]}


def _file_info(item):
    if not isinstance(item, dict) or item.get("type") != "file" or not _period(item.get("file_name")):
        return None
    ident = item.get("id") or ""
    path = unicodedata.normalize("NFKC", text(item.get("path")))
    parts = path.split("/")
    if not reader.FILE_ID.fullmatch(ident) or parts[:2] != FOLDER.split("/") or len(parts) < 3:
        return None
    if any(part in {"", ".", ".."} for part in parts) or parts[-1] != unicodedata.normalize("NFKC", item["file_name"]):
        return None
    return {key: item.get(key) for key in ("id", "file_name", "file_size", "space_id", "update_time", "path")}


def _newest_file(fetch, space_id):
    candidates = {}
    cursor = ""
    for _ in range(10):
        query = {"keywords": [KEYWORD], "search_type": "file", "limit": 20}
        if cursor:
            query["cursor"] = cursor
        result = fetch("disk.files.search", query)
        if not isinstance(result.get("files"), list):
            raise bad_request("微盘未返回完整的市场业绩文件列表")
        for item in result["files"]:
            if info := _file_info(item):
                if info["space_id"] and (not space_id or info["space_id"] == space_id):
                    candidates[info["id"]] = info
        cursor = result.get("next_cursor") or ""
        if not cursor:
            break
    else:
        raise bad_request("市场业绩文件搜索结果未读完整，请核对共享库")
    if not candidates:
        raise bad_request("在指定微盘目录中未找到累计市场业绩统计表")
    if len({file["space_id"] for file in candidates.values()}) != 1:
        raise bad_request("找到同名市场业绩共享库，请核对企业微信微盘授权")
    ranked = sorted(candidates.values(), key=lambda file: (_period(file["file_name"]), file["update_time"] or ""), reverse=True)
    best = ranked[0]
    if (len(ranked) > 1 and _period(best["file_name"]) == _period(ranked[1]["file_name"])
            and best["update_time"] == ranked[1]["update_time"]):
        raise bad_request("最新月份有多个同时间更新的累计业绩表，请核对微盘文件")
    return best


def _fixed_source(db):
    config = dict_service.get(db, business.CONFIG, "primary") or {}
    if not config.get("enabled"):
        return None
    return db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == config.get("source_key"))
                     .options(defer(ContractWorkbook.sheets)))


def _can_sync(workbook, principal):
    return bool(workbook and workbook.config.get("enabled") and workbook.config.get("binding_id")
                and principal.id == workbook.config["reader_id"] and principal.can("contracts:write"))


def _state(db, workbook):
    state = dict_service.get(db, DICTIONARY, "latest") or {}
    return state if workbook and state.get("workbook_id") == workbook.id else {}


def view(db, principal):
    workbook = _fixed_source(db)
    if workbook and not business.can_access_view(principal, workbook.config, "contracts"):
        raise forbidden()
    return _view(db, principal, workbook)


PROJECT_REPORT_NAMES = {"阳光饭堂": "阳光智慧饭堂", "学科运营": "学科项目"}


def project_income(db, principal, project):
    """The income endpoint already checks the project's income permission."""
    result = _view(db, principal, _fixed_source(db))
    report = result["report"]
    if report is None:
        return result
    project_name = text(project.name)
    name = norm(PROJECT_REPORT_NAMES.get(project_name, project_name))
    matches = [row for row in report["projects"] if norm(row["name"]) == name]
    result["report"] = {"year": report["year"], "months": report["months"], "summary": matches[0]} if len(matches) == 1 else None
    return result


def _view(db, principal, workbook):
    state = _state(db, workbook)
    checked_at = state.get("checked_at")
    synced_at = state.get("synced_at")
    can_sync = _can_sync(workbook, principal)
    enabled = bool(workbook and workbook.config.get("binding_id") and
                   workbook.config.get("enabled") and (settings.scheduler_enabled or settings.scheduler_sync_only))
    return {"report": state.get("report") if workbook else None, "source": {
        "title": (state.get("file") or {}).get("file_name"), "sheet": SHEET, "enabled": enabled,
        "checked_at": checked_at, "synced_at": synced_at, "last_error": state.get("last_error"),
        "stale": bool(state.get("last_error") or (checked_at and utcnow() - datetime.fromisoformat(checked_at)
                      > timedelta(minutes=SYNC_MINUTES + 10))),
        "poll_minutes": SYNC_MINUTES, "can_sync": can_sync, "authorization_required": bool(state.get("authorization_url")),
        **({key: state[key] for key in ("authorization_url", "authorization_label") if state.get(key)} if can_sync else {}),
    }}


def sync(db, principal=None):
    workbook = _fixed_source(db)
    if principal is not None and not _can_sync(workbook, principal):
        raise forbidden("仅绑定账号可主动检查运营项目业绩")
    if not workbook or not workbook.config.get("binding_id") or not workbook.config.get("enabled"):
        return {"rows": 0, "message": "未启用企业微信市场业绩来源"}

    contracts.lock(db, JOB)
    previous = _state(db, workbook)
    checked = utcnow().isoformat()
    state = {**previous, "workbook_id": workbook.id, "checked_at": checked, "last_error": None,
             "authorization_url": None, "authorization_label": None}
    old_file = previous.get("file") or {}
    changed = False
    try:
        actor = contracts.reader(db, workbook.config)
        with reader._request(actor, workbook.config["binding_id"]) as (request, fetch):
            candidate = _newest_file(fetch, old_file.get("space_id"))
            if candidate != old_file:
                target = reader.location(file_id=candidate["id"])
                metadata = fetch("disk.files.get", {"file_id": candidate["id"]}).get("file")
                if _file_info(metadata) != candidate:
                    raise bad_request("市场业绩文件信息已变化，请等待下一次同步或重新检查")
                if old_file and _period(candidate["file_name"]) < _period(old_file["file_name"]):
                    raise bad_request("微盘暂未返回已同步的统计月份，已保留最近一期数据")
                name, _, payload, _ = reader._file(fetch, request, target, inspect=False, metadata=metadata)
                result = parse_report(payload, name)
                state.update(file=candidate, report=result, synced_at=utcnow().isoformat())
                log_op(db, actor.id, "operations.performance.sync", DICTIONARY, "latest",
                       after={"title": name, "months": len(result["months"]), "projects": len(result["projects"])})
                changed = True
    except Exception as exc:
        message = exc.message if isinstance(exc, BizError) else "运营项目业绩同步未完成，已保留最近一期数据"
        if not isinstance(exc, BizError):
            log.warning("operations performance sync failed (%s)", type(exc).__name__)
        state["last_error"] = message
        if authorization := contracts._authorization_action(exc):
            state["authorization_url"], state["authorization_label"] = authorization
        dict_service.put(db, DICTIONARY, "latest", state)
        db.commit()
        if principal is not None:
            if isinstance(exc, BizError):
                raise
            raise bad_request(message) from None
        return {"status": "failed", "rows": 0, "message": message}

    dict_service.put(db, DICTIONARY, "latest", state)
    db.commit()
    return {"changed": changed, "rows": len(state["report"]["projects"]) if changed else 0,
            "message": "运营项目业绩已更新" if changed else "已是最新累计业绩表"}
