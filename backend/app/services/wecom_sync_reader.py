"""Read one explicitly selected WeCom resource through the bound official CLI."""
import base64
import csv
import io
import math
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from openpyxl.utils.cell import get_column_letter

from app.core.response import BizError, bad_request, conflict
from app.services import contract_workbook_source as workbook
from app.services import kb_extract, wecom_cli_service as cli, wecom_import_formats as fmt, wecom_import_service as imports

FILE_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
MAX_ROWS = 5000
MAX_TEXT = 600_000
MAX_CELLS = 300_000
DOCUMENT_FILE_EXTS = {".docx", ".pdf", ".md", ".markdown", ".txt"}
TABLE_FILE_EXTS = {".xlsx", ".xlsm", ".csv", ".tsv"}
HEADER_SCAN_ROWS = 18
HEADER_WORDS = re.compile(
    r"(编号|编码|单号|凭证号|标识|序号|名称|客户|单位|项目|合同|金额|余额|日期|时间|银行|账号|学校|"
    r"备注|摘要|状态|负责人|申请人|联系人|地址|电话|类型|分类|数量|单价|人员|审批|流水|明细|说明|科目|"
    r"内容|地区|阶段|进度|方向|公司|资料|id|code|name|amount|date|status|account)\s*(?:[（(][^）)]{1,12}[）)])?$", re.I)


@dataclass
class Snapshot:
    title: str
    location: dict
    mode: str
    tables: list = field(default_factory=list)
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    sheet_id: str = ""
    sheet_name: str = ""
    text: str = ""
    source_version: str = ""
    header_options: list = field(default_factory=list)


def location(url="", file_id=""):
    if bool(url.strip()) == bool(file_id):
        raise bad_request("请选择一个搜索结果，或粘贴一个企业微信官方资料链接")
    if file_id:
        if not FILE_ID.fullmatch(file_id):
            raise bad_request("微盘文件标识格式不正确")
        return {"kind": "file", "disk": True, "file_id": file_id}
    return imports.parse_link(url)


def original_url(raw):
    if not raw:
        return ""
    try:
        return imports.parse_link(raw)["url"]
    except (BizError, KeyError, TypeError, AttributeError):
        return ""


@contextmanager
def _request(p, binding_id=None):
    binding = cli._owned(p.id, binding_id)
    state = {
        "id": uuid4().hex, "user_id": p.id, "binding_id": binding["binding_id"],
        "scope": imports._scope(p), "created_at": time.time(), "title": "企业微信资料", "warnings": [],
    }
    try:
        def fetch(method, payload):
            value = imports._call(state, method, payload)
            if value.get("truncated"):
                raise bad_request("企业微信返回了截断资料，请缩小源资料范围")
            return value

        yield state, fetch
    finally:
        imports._cleanup_cli(state)


def search(p, kind, keyword, cursor=""):
    if kind not in {"doc", "disk"} or not keyword.strip():
        raise bad_request("请选择查找范围并输入资料关键词")
    args = {"keywords": [keyword.strip()], "limit": 20}
    if cursor:
        args["cursor"] = cursor
    if kind == "disk":
        args["search_type"] = "file"
    with _request(p) as (_, fetch):
        result = fetch("disk.files.search" if kind == "disk" else "doc.search", args)
    items = result.get("files" if kind == "disk" else "docs")
    if not isinstance(items, list) or result.get("truncated"):
        raise bad_request("企业微信未返回完整的搜索结果")
    found, skipped = [], 0
    for item in items[:20]:
        if not isinstance(item, dict):
            skipped += 1
            continue
        try:
            title = str(item.get("doc_name") or item.get("file_name") or "").strip()[:200]
            url = item.get("doc_url") or item.get("url") or ""
            file_id = item.get("id") if kind == "disk" and item.get("type") == "file" else ""
            if file_id:
                target = location(file_id=file_id)
            elif url:
                target = location(url=url)
            elif item.get("doc_type") in {"doc", "word", "sheet", "smartpage", "smartsheet"}:
                doc_type = "doc" if item["doc_type"] == "word" else item["doc_type"]
                target = location(url=f"https://doc.weixin.qq.com/{doc_type}/{item.get('docid') or ''}")
            else:
                raise bad_request("未返回来源地址")
            if file_id and Path(title).suffix.lower() not in DOCUMENT_FILE_EXTS | TABLE_FILE_EXTS:
                raise bad_request("文件格式暂不可用")
        except (BizError, TypeError, AttributeError):
            skipped += 1
            continue
        found.append({"title": title or "企业微信资料", "url": target.get("url", ""),
                      "file_id": target.get("file_id", ""), "kind": target["kind"]})
    return {"items": found, "skipped": skipped, "next_cursor": result.get("next_cursor") or ""}


def _file(fetch, state, target, *, inspect, metadata=None, extra_extensions=()):
    args = {"file_id": target["file_id"]} if target.get("file_id") else {"url": target["url"]}
    info = metadata if metadata is not None else fetch("disk.files.get", args).get("file")
    if not isinstance(info, dict) or not FILE_ID.fullmatch(str(info.get("id") or "")):
        raise bad_request("微盘没有返回可验证的文件标识")
    title = str(info.get("file_name") or "企业微信资料")[:200]
    if info.get("type") != "file":
        return title, location(url=info.get("doc_url") or ""), None, ""
    ext = Path(title).suffix.lower()
    canonical = location(file_id=info["id"])
    link = original_url(target.get("url") or target.get("original_url") or info.get("url"))
    if link:
        canonical["original_url"] = link
    if ext not in DOCUMENT_FILE_EXTS | TABLE_FILE_EXTS and ext not in extra_extensions:
        raise bad_request("请选择 XLSX、XLSM、CSV、TSV、Word、文字版 PDF 或纯文本文档")
    if inspect and ext in DOCUMENT_FILE_EXTS:
        return title, canonical, None, ""
    if int(info.get("file_size") or 0) > fmt.MAX_BYTES:
        raise bad_request("微盘文件超过 50 MB，请拆分后同步")
    result = fetch("disk.files.download", {"file_id": info["id"]})
    if result.get("file_path"):
        payload = fmt.read_output(state["user_id"], state["id"], result["file_path"])
    else:
        try:
            payload = base64.b64decode(result["file_content"], validate=True)
        except (KeyError, TypeError, ValueError):
            raise bad_request("微盘未返回有效原件") from None
    if not payload or len(payload) > fmt.MAX_BYTES:
        raise bad_request("微盘原件为空或超过 50 MB")
    latest = fetch("disk.files.get", {"file_id": info["id"]}).get("file")
    if not isinstance(latest, dict) or any(latest.get(key) != info.get(key) for key in (
            "id", "update_time", "file_size", "path", "space_id", "file_name")):
        raise conflict("微盘文件在下载期间有更新，请重新读取")
    return title, canonical, payload, str(info.get("update_time") or "")


def download_original(p, target, binding_id):
    if target["kind"] != "file" or not target.get("disk"):
        raise bad_request("在线资料请通过企业微信原文链接查看")
    with _request(p, binding_id) as (state, fetch):
        name, canonical, payload, _ = _file(fetch, state, target, inspect=False)
    if not payload or canonical.get("file_id") != target.get("file_id"):
        raise conflict("微盘原件标识发生变化，请重新核对绑定的资料")
    return Path(name.replace("\\", "/")).name, payload


def _select(tables, sheet_id):
    if not sheet_id:
        return None
    selected = next((table for table in tables if table["id"] == sheet_id), None)
    if not selected:
        raise bad_request("指定子表不存在，请按当前企微子表清单重新选择")
    return selected


def _scalar(value):
    return (value is None or type(value) in (str, bool, int)
            or (isinstance(value, float) and math.isfinite(value)))


def _bounded(snapshot):
    if len(snapshot.rows) > MAX_ROWS or len(snapshot.rows) * len(snapshot.columns) > MAX_CELLS:
        raise bad_request("单个来源最多同步 5000 行及 30 万单元格，请拆分后读取")
    if len(snapshot.text) > MAX_TEXT:
        raise bad_request("文档超过 60 万字符，请拆分后同步")
    return snapshot


def _columns(headers):
    columns = []
    for index, raw in enumerate(headers, 1):
        value = workbook.cell_value(raw)
        if isinstance(value, str) and value.strip():
            columns.append({"id": get_column_letter(index), "label": value.strip()[:200], "type": "cell"})
    return columns


def _probe(snapshot, rows, preferred):
    candidates = []
    for row in rows:
        columns = _columns(row["cells"])
        if len(columns) < 2:
            continue
        captions = [c for c in columns if len(c["label"]) <= 45 and HEADER_WORDS.search(c["label"])]
        if not captions or (len(captions) < 2 and row["row"] != preferred):
            continue
        candidates.append((len(captions), {"row": row["row"], "columns": captions[:80]}))
    snapshot.header_options = [candidate for _, candidate in sorted(candidates, key=lambda x: -x[0])[:6]]
    return snapshot


def _matrix(snapshot, rows, header_row):
    headers = next((row["cells"] for row in rows if row["row"] == header_row), None)
    if not headers:
        raise bad_request("所选表头行为空，请填写实际的表头行号")
    snapshot.columns = _columns(headers)
    if not snapshot.columns:
        raise bad_request("所选行没有可识别的文字表头")
    for row in rows:
        if row["row"] <= header_row:
            continue
        values, unsafe, computed = {}, [], []
        for index, raw in enumerate(row["cells"], 1):
            column = get_column_letter(index)
            value = workbook.cell_value(raw)
            if not _scalar(value) or (isinstance(raw, dict) and
                    (raw.get("error") or raw.get("image") or raw.get("formula") and value in (None, ""))):
                unsafe.append(column)
            elif value is not None and value != "":
                values[column] = value
                if isinstance(raw, dict) and raw.get("formula"):
                    computed.append(column)
        if values or unsafe:
            snapshot.rows.append({"position": str(row["row"]), "values": values, "unsafe": unsafe, "computed": computed})
    return _bounded(snapshot)


def _online(fetch, snap, sheet_id, header_row, inspect, detect_headers):
    args = {"docid": snap.location["docid"]}
    version = workbook._version(fetch, args["docid"]) if sheet_id else ""
    catalog = workbook._complete(fetch("sheet.workbook.get", args))
    snap.title = str(catalog.get("name") or snap.title)[:200]
    tabs = catalog.get("sheets")
    if not isinstance(tabs, list) or not tabs:
        raise bad_request("在线表格没有返回可用的子表清单")
    for index, table in enumerate(tabs, 1):
        if not isinstance(table, dict):
            raise bad_request("子表清单格式异常")
        if table.get("type", "sheet") != "sheet":
            continue
        ident = table.get("sheet_id")
        if not isinstance(ident, str) or not workbook.SOURCE_ID.fullmatch(ident):
            raise bad_request("在线表格子表缺少可验证的标识")
        snap.tables.append({"id": ident, "name": fmt._label(table.get("name"), index), "range": table.get("range")})
    selected = _select(snap.tables, sheet_id)
    if not selected:
        return snap
    if len({item["id"] for item in snap.tables}) != len(snap.tables):
        raise bad_request("在线表格子表标识重复")
    left, top, right, bottom = workbook._bounds(selected["range"])
    if not detect_headers and (header_row < top or header_row > bottom):
        raise bad_request(f"请选择源表第 {top} 至 {bottom} 行内的表头")
    width = right - left + 1
    start_row = min(bottom, max(top, header_row - 5)) if detect_headers else header_row
    if detect_headers:
        end_row = min(bottom, start_row + HEADER_SCAN_ROWS - 1)
    else:
        end_row = min(bottom, header_row + 5) if inspect else bottom
    if end_row - start_row > MAX_ROWS or width * (end_row - start_row + 1) > MAX_CELLS:
        raise bad_request("所选子表超过单次读取上限，请拆分后同步")
    matrix = []
    step = max(1, 7000 // width)
    for start in range(start_row, end_row + 1, step):
        end = min(end_row, start + step - 1)
        area = f"{get_column_letter(left)}{start}:{get_column_letter(right)}{end}"
        result = workbook._complete(fetch("sheet.cells.get", {**args, "sheet": sheet_id, "range": area,
                                                              "include": ["formula"]}))
        cells = result.get("cells")
        if (result.get("actual_range") != area or not isinstance(cells, list) or len(cells) != end - start + 1
                or any(not isinstance(row, list) or len(row) != width for row in cells)):
            raise bad_request("企业微信返回的子表范围不完整，请检查授权")
        matrix.extend({"row": n, "cells": [None] * (left - 1) + row} for n, row in enumerate(cells, start))
    if workbook._version(fetch, args["docid"]) != version:
        raise conflict("在线表格在读取期间被编辑，请重新读取")
    snap.sheet_id, snap.sheet_name, snap.source_version = sheet_id, selected["name"], version
    if detect_headers:
        return _probe(snap, matrix, header_row)
    return _matrix(snap, matrix, header_row)


def _smart(fetch, snap, sheet_id, inspect, detect_headers):
    args = {"docid": snap.location["docid"]}
    catalog = fetch("smartsheet.sheets.list", args)
    tabs = catalog.get("sheets")
    if not isinstance(tabs, list) or catalog.get("truncated"):
        raise bad_request("企微没有返回完整的智能表格子表清单")
    snap.title = str(catalog.get("name") or snap.title)[:200]
    for index, table in enumerate(tabs, 1):
        if table.get("type") not in {"smartsheet", "sheet"}:
            continue
        ident = table.get("sheet_id")
        if not isinstance(ident, str) or not ident.strip() or len(ident) > 200:
            raise bad_request("智能表格子表缺少可验证的标识")
        snap.tables.append({"id": ident, "name": fmt._label(table.get("title") or table.get("sheet_title"), index)})
    selected = _select(snap.tables, sheet_id)
    if not selected:
        return snap
    args["sheet_id"] = sheet_id
    fields = fmt.paginate(fetch, "smartsheet.fields.list", args, "fields", maximum=fmt.MAX_COLUMNS)
    titles = {}
    for item in fields:
        ident, label = item.get("field_id"), item.get("field_title") or item.get("name")
        if not isinstance(ident, str) or not ident or len(ident) > 200 or not isinstance(label, str) or not label.strip():
            raise bad_request("智能表格字段缺少标识或名称")
        if ident in titles or label in titles.values():
            raise bad_request("智能表格字段重名或标识重复")
        titles[ident] = label
        snap.columns.append({"id": ident, "label": label[:200], "type": item.get("field_type") or "text"})
    if not fields:
        raise bad_request("智能表格没有可映射字段")
    snap.sheet_id, snap.sheet_name = sheet_id, selected["name"]
    snap.source_version = str(catalog.get("rev") or catalog.get("version") or "")
    if detect_headers:
        snap.header_options = [{"row": 1, "columns": snap.columns}]
        return snap
    record_args = {**args, "key_type": "field_title"}
    if inspect:
        preview = fetch("smartsheet.records.list", {**record_args, "limit": 5})
        records = preview.get("records")
        if not isinstance(records, list) or preview.get("truncated"):
            raise bad_request("未读取到智能表格样例，请检查子表权限")
    else:
        records = fmt.paginate(fetch, "smartsheet.records.list", record_args, "records",
                               maximum=min(MAX_ROWS, MAX_CELLS // len(fields)), page_size=min(100, 9000 // len(fields)))
        latest = fetch("smartsheet.sheets.list", {"docid": args["docid"]})
        if latest.get("sheets") != tabs:
            raise conflict("智能表格在读取期间结构或行数发生变化，请重新读取")
    seen = set()
    for record in records:
        ident = record.get("record_id")
        source = record.get("values", record.get("fields"))
        if not isinstance(ident, str) or not ident or len(ident) > 200 or ident in seen or not isinstance(source, dict):
            raise bad_request("智能表格记录标识重复或数据不完整")
        seen.add(ident)
        values, unsafe = {}, []
        for item, column in zip(fields, snap.columns):
            cid = column["id"]
            raw = source.get(titles[cid], source.get(cid))
            value, complex_value = fmt._value(item, raw)
            if raw is not None and (complex_value or not _scalar(value)):
                unsafe.append(cid)
            elif value is not None and value != "":
                values[cid] = value
        snap.rows.append({"position": ident, "values": values, "unsafe": unsafe, "computed": []})
    return _bounded(snap)


def _offline(snap, data, ext, sheet_id, header_row, inspect, detect_headers):
    if ext in {".csv", ".tsv"}:
        table_name = "数据"
        rows = []
        try:
            stream = io.StringIO(kb_extract._text(data), newline="")
            for number, cells in enumerate(csv.reader(stream, delimiter="\t" if ext == ".tsv" else ",", strict=True), 1):
                if number > MAX_ROWS + 50 or len(cells) > fmt.MAX_COLUMNS:
                    raise bad_request("CSV 行数或列数超过同步上限")
                rows.append({"row": number, "cells": cells})
        except csv.Error:
            raise bad_request("CSV 内容不完整或单元格超限") from None
        tabs = [{"id": "csv", "name": table_name, "rows": rows}]
    else:
        tabs = workbook.read_xlsx(data)
    snap.tables = [{"id": item["id"], "name": item["name"]} for item in tabs]
    selected = _select(tabs, sheet_id)
    if not selected:
        return snap
    snap.sheet_id, snap.sheet_name = sheet_id, selected["name"]
    rows = selected["rows"]
    if detect_headers:
        start = max(1, header_row - 5)
        return _probe(snap, [row for row in rows if start <= row["row"] < start + HEADER_SCAN_ROWS], header_row)
    if inspect:
        rows = [row for row in rows if header_row <= row["row"] <= header_row + 5]
    return _matrix(snap, rows, header_row)


def read(p, target, sheet_id="", header_row=1, *, binding_id=None, inspect=False, detect_headers=False):
    with _request(p, binding_id) as (state, fetch):
        title, data, version = "", None, ""
        if target.get("disk"):
            title, target, data, version = _file(fetch, state, target, inspect=inspect)
        snap = Snapshot(title or "企业微信资料", target, "table", source_version=version)
        kind = target["kind"]
        if kind == "sheet":
            return _online(fetch, snap, sheet_id, header_row, inspect, detect_headers)
        if kind == "smartsheet":
            return _smart(fetch, snap, sheet_id, inspect, detect_headers)
        if kind == "file" and Path(title).suffix.lower() in TABLE_FILE_EXTS:
            return _offline(snap, data, Path(title).suffix.lower(), sheet_id, header_row, inspect, detect_headers)
        snap.mode = "document"
        if kind == "file":
            if data is not None:
                snap.text = kb_extract.extract_document(data, title, allow_vision=False).text
        elif kind == "doc" or not inspect:
            state.update(kind=kind, docid=target["docid"])
            snap.text, _ = imports._document(state)
            snap.title = str(state["title"])[:200]
            snap.source_version = str(state.get("version") or "")
            if kind == "smartpage" and snap.source_version:
                tree = fetch("smartpage.pages.get", {"docid": target["docid"], "content_type": "markdown"})
                if str(tree.get("rev") or "") != snap.source_version:
                    raise conflict("智能文档在读取期间更新，请重新读取")
        else:
            tree = fetch("smartpage.pages.get", {"docid": target["docid"], "content_type": "markdown"})
            if not isinstance(tree.get("pages"), list) or not tree["pages"] or tree.get("truncated"):
                raise bad_request("未读取到完整的智能文档页面清单")
            snap.title = str(tree.get("doc_title") or snap.title)[:200]
            snap.source_version = str(tree.get("rev") or "")
        if not inspect and not snap.text.strip():
            raise bad_request("未读到完整正文，保留上次资料")
        return _bounded(snap)
