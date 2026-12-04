"""Keep warehouse reports as verified, project-scoped WeCom snapshots."""
from datetime import datetime, timedelta
from pathlib import PurePosixPath
import logging
import re
import unicodedata

from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError, bad_request, forbidden
from app.core.timeutil import utcnow
from app.services import contract_workbook_sync as contracts, dict_service, operations_performance as performance
from app.services import warehouse_report_layout as layout, wecom_sync_reader as reader

log = logging.getLogger(__name__)
JOB = "operations_warehouse_report_sync"
FOLDER = ("综合部月度报表共享库", "仓库报表")
BUCKETS = ("一键报警", "智慧校园", "体育综合", "安全管理中心", "无人机", "英语听说", "阳光饭堂", "其他")
PROJECTS = {name: (name, None) for name in BUCKETS}
PROJECTS.update({"阳光智慧饭堂": ("阳光饭堂", None), "学科运营": ("其他", "学科项目"), "学科项目": ("其他", "学科项目")})
FILE_SUFFIXES = {".xls", ".xlsx", ".xlsm"}


def _normalized(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _file_info(item):
    if not isinstance(item, dict) or item.get("type") != "file" or not reader.FILE_ID.fullmatch(str(item.get("id") or "")):
        return None
    title = str(item.get("file_name") or "")
    path = _normalized(item.get("path"))
    parts = path.split("/")
    if len(parts) != 6 or tuple(parts[:2]) != FOLDER or parts[-1] != _normalized(title) or not item.get("space_id"):
        return None
    month = re.fullmatch(r"(1[0-2]|[1-9])月份", parts[2])
    folder = re.fullmatch(r"(20\d{2})[.年](0?[1-9]|1[0-2])月库存", parts[3])
    project = re.fullmatch(r"(?:\d+[、.]\s*)?(.+?)项目", parts[4])
    suffix = PurePosixPath(title).suffix.lower()
    if not month or not folder or not project or suffix not in FILE_SUFFIXES:
        return None
    year, number = int(folder[1]), int(folder[2])
    bucket = project[1]
    expected = rf"{re.escape(bucket)}项目{year}年0?{number}月商品库存余额表"
    if number != int(month[1]) or bucket not in BUCKETS or not re.fullmatch(expected, _normalized(PurePosixPath(title).stem)):
        return None
    return {**{key: item.get(key) for key in ("id", "file_name", "file_size", "path", "update_time", "space_id")},
            "period": f"{year}-{number:02d}", "bucket": bucket, "suffix": suffix}


def catalog(fetch):
    files = {}
    cursor = ""
    for _ in range(12):
        query = {"keywords": ["库存"], "space_keywords": [FOLDER[0]], "search_type": "file", "limit": 100}
        if cursor:
            query["cursor"] = cursor
        result = fetch("disk.files.search", query)
        items = result.get("files")
        if not isinstance(items, list):
            raise bad_request("企业微信没有返回完整库存目录")
        for item in items:
            if source := _file_info(item):
                files[source["id"]] = source
        cursor = result.get("next_cursor")
        if not cursor:
            break
    else:
        raise bad_request("库存目录未读完，请核对微盘来源")
    if len({file["space_id"] for file in files.values()}) != 1:
        raise bad_request("未能唯一识别库存报表共享库")
    return files.values()


def _newest(files, bucket):
    ranked = sorted((file for file in files if file["bucket"] == bucket),
                    key=lambda file: (file["period"], file["update_time"] or ""), reverse=True)
    if not ranked:
        raise bad_request("指定仓库目录暂无对应项目的商品库存余额表")
    if len(ranked) > 1 and all(ranked[0][k] == ranked[1][k] for k in ("period", "update_time")):
        raise bad_request("同一时点有多份库存原表，请核对微盘目录")
    return ranked[0]


def _can_sync(workbook, principal):
    return performance._can_sync(workbook, principal)


def _state(db, workbook, bucket):
    snapshot = dict_service.get(db, JOB, bucket) or {}
    return snapshot if workbook and snapshot.get("workbook_id") == workbook.id else {}


def _sheet_view(sheet, group_name):
    flow = sheet["name"] == layout.MOVEMENTS
    groups = []
    for group in sheet["groups"]:
        if not flow and group_name and _normalized(group["name"]) != group_name:
            continue
        start = group["offset"]
        end = start + len(group["columns"])
        rows = []
        for row in sheet["rows"]:
            if flow and group_name and _normalized(row["fields"][sheet["fields"].index("仓库")]) != group_name:
                continue
            numbers = row["numbers"][start:end]
            if not flow and not any(value is not None for value in numbers):
                continue
            rows.append([*row["fields"], *numbers])
        groups.append({"name": group["name"], "columns": group["columns"], "rows": rows,
                       "totals": None if flow and group_name else group["totals"], "stock": group["period_stock"],
                       "parents": group.get("parents")})
    return {"name": sheet["name"], "fields": sheet["fields"], "groups": groups,
            "notes": [] if group_name else sheet["notes"]}


def view(db, principal, project):
    bucket, group = PROJECTS.get(_normalized(project.name), (None, None))
    workbook = performance._fixed_source(db)
    state = _state(db, workbook, bucket) if bucket else {}
    file = state.get("file") or {}
    sheets = state.get("sheets") or []
    checked_at = state.get("checked_at")
    status = {"mapped": bool(bucket), "period": file.get("period"), "title": file.get("file_name"),
              "checked_at": checked_at, "synced_at": state.get("synced_at"),
              "poll_minutes": SYNC_MINUTES, "can_sync": bool(bucket and _can_sync(workbook, principal)),
              "last_error": state.get("last_error"),
              "stale": bool(state.get("last_error") or (checked_at and utcnow() - datetime.fromisoformat(checked_at)
                            > timedelta(minutes=SYNC_MINUTES + 10)))}
    if status["can_sync"]:
        status.update({key: state[key] for key in ("authorization_url", "authorization_label") if state.get(key)})
    reports = [_sheet_view(sheet, group) for sheet in sheets if not group or sheet["name"] in (layout.BALANCE, layout.MOVEMENTS)]
    return {"source": status, "reports": [report for report in reports if report["groups"]]}


def sync(db, principal=None, project=None):
    workbook = performance._fixed_source(db)
    if principal is not None and not _can_sync(workbook, principal):
        raise forbidden("仅绑定账号可检查仓库报表更新")
    if not workbook or not workbook.config.get("enabled") or not workbook.config.get("binding_id"):
        return {"rows": 0, "message": "尚未绑定企业微信仓库报表读取账号"}
    available = BUCKETS if project is None else (PROJECTS.get(_normalized(project.name), (None, None))[0],)
    if available == (None,):
        raise bad_request("该项目在微盘仓库报表目录中暂无独立分类")
    contracts.lock(db, JOB)
    now = utcnow().isoformat()
    previous = {bucket: _state(db, workbook, bucket) for bucket in available}
    rows = failures = 0
    last_exception = None
    try:
        actor = contracts.reader(db, workbook.config)
        with reader._request(actor, workbook.config["binding_id"]) as (request, fetch):
            files = tuple(catalog(fetch))
            for bucket in available:
                old = previous[bucket]
                state = {**old, "workbook_id": workbook.id, "checked_at": now, "last_error": None,
                         "authorization_url": None, "authorization_label": None}
                try:
                    file = _newest(files, bucket)
                    if old.get("file") and file["period"] < old["file"]["period"]:
                        raise bad_request("微盘暂未返回最近一期库存表，已保留已核对数据")
                    if file != old.get("file"):
                        metadata = fetch("disk.files.get", {"file_id": file["id"]}).get("file")
                        if _file_info(metadata) != file:
                            raise bad_request("库存原表在读取期间已更新，请稍后检查")
                        _, _, payload, _ = reader._file(fetch, request, reader.location(file_id=file["id"]),
                                                        inspect=False, metadata=metadata, extra_extensions={".xls"})
                        sheets = layout.parse_report(payload, file["suffix"], file["period"])
                        state.update(file=file, sheets=sheets, synced_at=utcnow().isoformat())
                        rows += sum(len(sheet["rows"]) for sheet in sheets)
                except Exception as exc:
                    last_exception = exc
                    failures += 1
                    state.update(_error_state(exc))
                dict_service.put(db, JOB, bucket, state)
    except Exception as exc:
        last_exception = exc
        failures = len(available)
        for bucket in available:
            dict_service.put(db, JOB, bucket, {**previous[bucket], "workbook_id": workbook.id, "checked_at": now, **_error_state(exc)})
    db.commit()
    if principal is not None and last_exception:
        if isinstance(last_exception, BizError):
            raise last_exception
        raise bad_request("仓库报表未完成更新，已保留最近一次成功数据") from None
    return {"rows": rows, "status": "failed" if failures else "success",
            "message": f"检查 {len(available)} 类仓库报表，更新 {rows} 行，待核对 {failures} 类"}


def _error_state(exc):
    if not isinstance(exc, BizError):
        log.warning("warehouse report sync failed (%s)", type(exc).__name__)
    action = contracts._authorization_action(exc)
    return {"last_error": exc.message if isinstance(exc, BizError) else "库存报表暂未完成更新，已保留最近一次成功数据",
            "authorization_url": action[0] if action else None, "authorization_label": action[1] if action else None}
