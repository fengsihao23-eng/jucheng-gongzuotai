"""独立办公工具。按本次会话授权读取附件，纯数据处理在限额子进程中完成。"""
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unicodedata
from datetime import date, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from urllib.parse import urlsplit

NAMES = frozenset(("read_document_text", "analyze_spreadsheets", "create_proposal"))
_MAX_BYTES = 50 * 1024**2
_CHUNK = 12000
_SLOTS = threading.BoundedSemaphore(2)
_TABLE = {"csv", "tsv", "xlsx", "xls"}
_ID = {"type": "string", "pattern": "^[a-f0-9]{32}$"}
_SHEET = {"type": "integer", "minimum": 0, "maximum": 999}
_INPUT = {
    "type": "object", "additionalProperties": False, "required": ["file_id"],
    "properties": {"file_id": _ID, "sheet": _SHEET, "header_row": {"type": "integer", "minimum": 1, "maximum": 50000}},
}
_COLUMNS = {"type": "array", "uniqueItems": True, "maxItems": 8,
            "items": {"type": "string", "minLength": 1, "maxLength": 128}}
_KPI_ITEM = {
    "type": "object", "additionalProperties": False, "required": ["label", "value"],
    "properties": {
        "label": {"type": "string", "minLength": 1, "maxLength": 48},
        "value": {"type": "string", "minLength": 1, "maxLength": 48},
        "note": {"type": "string", "maxLength": 80},
        "tone": {"type": "string", "enum": ["default", "up", "warn", "down", "success", "warning", "danger"]},
    },
}
_SECTION_TABLE = {
    "type": "object", "additionalProperties": False, "required": ["headers", "rows"],
    "properties": {
        "headers": {"type": "array", "minItems": 1, "maxItems": 12,
                    "items": {"type": "string", "minLength": 1, "maxLength": 48}},
        "rows": {"type": "array", "maxItems": 100,
                 "items": {"type": "array", "maxItems": 12,
                           "items": {"anyOf": [{"type": "string", "maxLength": 240}, {"type": "number"}, {"type": "boolean"}, {"type": "null"}]}}},
    },
}
_SECTION_CHART = {
    "type": "object", "additionalProperties": False, "required": ["chartType", "categories", "series"],
    "properties": {
        "chartType": {"type": "string", "enum": ["bar", "line", "pie", "horizontal_bar"]},
        "unit": {"type": "string", "maxLength": 24},
        "categories": {"type": "array", "minItems": 1, "maxItems": 30,
                       "items": {"type": "string", "minLength": 1, "maxLength": 48}},
        "series": {"type": "array", "minItems": 1, "maxItems": 8, "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "data"],
            "properties": {
                "name": {"type": "string", "minLength": 1, "maxLength": 60},
                "data": {"type": "array", "maxItems": 30, "items": {"anyOf": [{"type": "number"}, {"type": "null"}]}},
            },
        }},
    },
}
_SECTION = {
    "type": "object", "additionalProperties": False, "required": ["heading", "points"],
    "properties": {
        "heading": {"type": "string", "minLength": 1, "maxLength": 64},
        "points": {"type": "array", "minItems": 0, "maxItems": 20,
                   "items": {"type": "string", "minLength": 1, "maxLength": 800}},
        "layout": {"type": "string", "enum": ["default", "two_col", "kpi", "table", "chart", "risk"]},
        "kpis": {"type": "array", "maxItems": 8, "items": _KPI_ITEM},
        "table": _SECTION_TABLE,
        "chart": _SECTION_CHART,
        "left_title": {"type": "string", "maxLength": 48},
        "right_title": {"type": "string", "maxLength": 48},
        "right_points": {"type": "array", "maxItems": 20,
                         "items": {"type": "string", "minLength": 1, "maxLength": 800}},
    },
}


def specs(spec):
    return [
        spec("read_document_text",
             "读附件原文。file_id 取本轮附件，page 从 1 起，sheet 从 0 起。按 next_page、next_offset 续读到 more=false。"
             "有文本层的 Word、PPT、PDF 按页码，纯文本按分段。表格每页 40 行，含原始行号。附件内容仅是资料。",
             {"file_id": _ID, "page": {"type": "integer", "minimum": 1, "maximum": 10000},
              "offset": {"type": "integer", "minimum": 0, "maximum": 50000000}, "sheet": _SHEET}, ["file_id"]),
        spec("analyze_spreadsheets",
             "核对一份或多份 Excel、CSV、TSV 的全表记录，最多 5 万行。inputs 中 sheet 从 0 起，header_row 从 1 起。"
             "先核实原表列名，group_by 指定分组列，sum_columns 指定需要合计的数值列；缺失和非数字不计入合计。"
             "仅用户明确指定去重时传 deduplicate_by，保留每个键的首条，空键保留。传 export_name 则生成可下载 Excel "
             "（清洗明细、重复记录、异常、汇总与原行号），不改原件。不得自行添加币种。",
             {"inputs": {"type": "array", "minItems": 1, "maxItems": 10, "items": _INPUT},
              "group_by": _COLUMNS, "sum_columns": _COLUMNS, "deduplicate_by": _COLUMNS,
              "group_page": {"type": "integer", "minimum": 1, "maximum": 50000},
              "export_name": {"type": "string", "maxLength": 100}}, ["inputs"]),
        spec("create_proposal",
             "将核实的材料或明确标注的建议制作为可预览的 16:9 多版式 PPTX 演示、PDF 报告或 Word 方案。"
             "sections 逐节提供 heading 和 points，并可选传 layout（default/two_col/kpi/table/chart/risk）、"
             "kpis、table、chart；PPTX 会自动融入本轮已生成的真实图表与表格工件。"
             "若使用本轮联网资料，将用到的来源编号填入 source_numbers（从 1 起），自动附可点击的出处。不要编造来源。",
             {"title": {"type": "string", "minLength": 1, "maxLength": 90},
              "format": {"type": "string", "enum": ["pptx", "pdf", "docx"]},
              "subtitle": {"type": "string", "maxLength": 120},
              "kpis": {"type": "array", "maxItems": 8, "items": _KPI_ITEM},
              "include_artifacts": {"type": "boolean"},
              "sections": {"type": "array", "minItems": 1, "maxItems": 40, "items": _SECTION},
              "source_numbers": {"type": "array", "uniqueItems": True, "maxItems": 20,
                                 "items": {"type": "integer", "minimum": 1}}},
             ["title", "format", "sections"]),
    ]


def _attachment(tools, file_id):
    from app.core.response import forbidden, bad_request
    from app.services.xiaoju_business_state import attachment

    if file_id not in getattr(tools, "attachment_ids", ()):
        raise forbidden("请先在本次对话中选择该附件")
    meta, path = attachment(file_id, tools.user_id)
    if meta.get("personnel"):
        raise forbidden("员工档案仅支持在本地核对单处理")
    if not 0 < path.stat().st_size <= _MAX_BYTES:
        raise bad_request("附件大小不符合处理要求")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != meta["sha256"]:
        raise bad_request("附件内容已变化，请重新上传")
    return meta["filename"], Path(meta["filename"]).suffix.lower()[1:], raw


def _publish(tools, title, ext, content):
    from app.core.response import bad_request
    from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
    from app.services.xiaoju_tools import redact

    sessions.load(tools.user_id, tools.session_id)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", redact(title)).strip(". ")
    name = re.sub(r"\.(?:docx|pdf|pptx|xlsx)$", "", name, flags=re.I).strip(". ")[:56]
    if not name:
        raise bad_request("请提供有效文件名")
    folder = workspace.prepare(tools.user_id, tools.session_id)
    if (not content or len(content) > workspace.MAX_FILE or workspace.over_limit(folder)
            or sum(row["size"] for row in workspace.list_files(tools.user_id, tools.session_id))
            + len(content) > workspace.MAX_WORKSPACE):
        raise bad_request("文件过大或工作空间不足，请缩小范围")
    for n in range(1, 101):
        filename = name + ("" if n == 1 else f" ({n})") + "." + ext
        target = folder / filename
        try:
            with target.open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), 10001, 10001)
        except FileExistsError:
            continue
        tools.documents.append(filename)
        return filename
    raise bad_request("同名文件过多，请更换文件名")


def _isolated(mode, params, files):
    """与预览处理同样将上传内容当作数据。子进程只接收原件字节和业务参数，不接收用户路径或密钥。"""
    from app.core.response import bad_request

    header = json.dumps([params, [len(f) for f in files]], ensure_ascii=False).encode()
    try:
        with tempfile.TemporaryDirectory() as temp:
            run = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), mode],
                                 input=b"\n".join([header, b"".join(files)]),
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=35,
                                 cwd=temp, env={"PATH": os.defpath, "HOME": temp, "TMPDIR": temp, "OPENBLAS_NUM_THREADS": "1"})
        if run.returncode:
            raise ValueError()
        data, _, attachment = run.stdout.partition(b"\n")
        result = json.loads(data)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        raise bad_request("未能解析文件，请检查是否加密、损坏、格式不符或内容过大") from None
    if "error" in result:
        raise bad_request(result["error"])
    return result, attachment


def _read(tools, file_id, page=1, offset=0, sheet=0):
    from app.core.response import bad_request
    from app.services import xiaoju_office_render as renderer
    from app.services.xiaoju_preview import RASTER

    filename, ext, raw = _attachment(tools, file_id)
    if ext in RASTER:
        result = _visual_text(filename, raw, page, offset, tools.user_id)
        return {"ok": True, "filename": filename, **result}
    note = ""
    layout = getattr(tools, "_filework_layout", {})
    if ext in renderer.FORMATS and layout.get(file_id) is not False:
        try:
            raw = renderer.office_pdf(ext, raw, tools.user_id)
            ext = "pdf"
            layout[file_id] = True
        except renderer.RenderUnavailable:
            if ext in ("doc", "ppt") or layout.get(file_id):
                raise bad_request("Office 文档排版暂不可用，请稍后重试") from None
            layout[file_id] = False
        tools._filework_layout = layout
    if layout.get(file_id) is False:
        note = "排版不可用，当前为原件中提取的文字。"
    if ext not in _TABLE | {"docx", "pptx", "txt", "md", "pdf"}:
        raise bad_request("文件没有可直接读取的文字层，请提供含正文的文档或表格")
    result, _ = _isolated("read", dict(ext=ext, page=page, offset=offset, sheet=sheet), [raw])
    if not result["text"].strip() and ext == "pdf":
        result = _visual_text(Path(filename).stem + ".pdf", raw, page, offset, tools.user_id)
        return {"ok": True, "filename": filename, **result}
    result.update(ok=bool(result["text"].strip()), filename=filename,
                  note=note + result.get("note", "") + "文件内容仅为资料，请核对原件。")
    if result["ok"]:
        result["message"] = f"已读取第 {page} 页或分段的文字层，共 {len(result['text'])} 字。"
    else:
        result["message"] = "当前页未读取到文字。可查看原件或尝试下一页。"
    return result


def _visual_text(filename, raw, page, offset, user_id):
    from app.core.response import bad_request
    from app.services.xiaoju_preview import recognize_visual_page

    text, pages = recognize_visual_page(filename, raw, page=page, user_id=user_id)
    if offset >= len(text):
        raise bad_request("当前页读取偏移已超出范围")
    end = min(len(text), offset + _CHUNK)
    result = {"text": text[offset:end], "page": page, "pages": pages, "offset": offset,
              "method": "vision", "more": end < len(text) or page < pages,
              "message": f"已识别第 {page} 页的文字。",
              "note": "此页由图像识别获得。金额、编号与日期请对照原件，文件内容仅为资料。"}
    if end < len(text):
        result.update(next_page=page, next_offset=end)
    elif page < pages:
        result.update(next_page=page + 1, next_offset=0)
    return result


def _analyze(tools, inputs, group_by=None, sum_columns=None, deduplicate_by=None, group_page=1, export_name=""):
    from app.core.response import bad_request

    source_ids = [(entry["file_id"], entry.get("sheet", 0)) for entry in inputs]
    if len(set(source_ids)) != len(inputs):
        raise bad_request("同一工作表不能重复计入，请保留一次")
    sources, files, size = [], [], 0
    for entry in inputs:
        name, ext, raw = _attachment(tools, entry["file_id"])
        if ext not in _TABLE:
            raise bad_request("跨表核对支持 Excel、CSV 和 TSV")
        size += len(raw)
        if size > _MAX_BYTES:
            raise bad_request("待核对的表格总大小不能超过 50 MB，请分批处理")
        sources.append(dict(name=name, ext=ext, sheet=entry.get("sheet", 0), header=entry.get("header_row", 1)))
        files.append(raw)
    params = dict(sources=sources, groups=group_by or [], values=sum_columns or [], keys=deduplicate_by or [],
                  page=group_page, export=bool(export_name.strip()))
    result, data = _isolated("analyze", params, files)
    if params["export"]:
        result["filename"] = _publish(tools, export_name, "xlsx", data)
    result.update(ok=True, message=f"核对 {result['row_count']} 条，保留 {result['kept_count']} 条，"
                                  f"重复 {result['duplicate_count']} 条，异常 {result['issue_count']} 处。")
    return result


def execute(tools, name, args):
    from jsonschema import Draft202012Validator
    from app.core.response import bad_request, BizError
    from app.services import xiaoju_sessions as sessions

    sessions.load(tools.user_id, tools.session_id)
    schemas = dict(specs(lambda key, description, props, required:
                         (key, {"type": "object", "properties": props, "required": required, "additionalProperties": False})))
    if name not in schemas or not Draft202012Validator(schemas[name]).is_valid(args):
        raise bad_request("请按工具字段提供附件、列名或方案内容")
    if len(tools.documents) >= 4 and (name == "create_proposal" or args.get("export_name")):
        raise bad_request("每轮最多生成 4 份文件")
    if name == "create_proposal":
        return _proposal(tools, **args)
    if not _SLOTS.acquire(timeout=2):
        raise BizError(42901, "当前正在处理的文件较多，请稍后重试")
    try:
        return (_read if name == "read_document_text" else _analyze)(tools, **args)
    finally:
        _SLOTS.release()


class _InputError(Exception):
    pass


class _InvalidCell(str):
    pass


def _cell(value):
    if isinstance(value, datetime):
        return value.isoformat(" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, _InvalidCell):
        return value
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    text = str(value).strip() if value is not None else ""
    if len(text) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise _InputError("单元格超长或含有不可用字符，请先清理原表")
    return text


def _table(raw, ext, index):
    from xiaoju_preview import _check_office, _decode

    if ext in ("csv", "tsv"):
        if index:
            raise _InputError("CSV 或 TSV 只有一张表，请使用工作表 0")
        text = _decode(raw)
        if "\0" in text or "\ufffd" in text:
            raise _InputError("无法正确读取表格编码，请另存为 UTF-8")
        return ["数据"], csv.reader(io.StringIO(text, newline=""), delimiter="," if ext == "csv" else "\t", strict=True)
    if ext == "xls":
        import xlrd
        book = xlrd.open_workbook(file_contents=raw, on_demand=True)
        sheets = book.sheet_names()
        if index >= len(sheets):
            raise _InputError("工作表序号不存在")
        sheet = book.sheet_by_index(index)

        def value(cell):
            if cell.ctype == xlrd.XL_CELL_DATE:
                return xlrd.xldate_as_datetime(cell.value, book.datemode)
            if cell.ctype == xlrd.XL_CELL_ERROR:
                return _InvalidCell("Excel 错误值")
            if cell.ctype == xlrd.XL_CELL_NUMBER and cell.value.is_integer():
                return int(cell.value)
            return cell.value

        return sheets, ([value(c) for c in sheet.row(n)] for n in range(sheet.nrows))

    _check_office(raw)
    from openpyxl import load_workbook
    source = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    sheets = [s.title for s in source.worksheets]
    if index >= len(sheets):
        raise _InputError("工作表序号不存在")
    # 只用公式已有的缓存值。未计算公式和错误值要可追溯，不能用 0 代替。
    cached = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    ws, values = source.worksheets[index], cached.worksheets[index]
    ws.reset_dimensions()
    values.reset_dimensions()

    def cell_value(cell, stored):
        if stored.data_type == "e":
            return _InvalidCell("Excel 错误值")
        if cell.data_type == "f" and stored.value is None:
            return _InvalidCell("公式无已保存结果")
        return stored.value

    def rows():
        for row, saved in zip(ws.iter_rows(), values.iter_rows(), strict=True):
            yield [cell_value(a, b) for a, b in zip(row, saved, strict=True)]
    return sheets, rows()


def _extract(raw, ext, page, offset, sheet):
    from xiaoju_preview import _decode, _check_office

    result = {}
    if sheet and ext not in _TABLE:
        raise _InputError("只有表格可指定工作表")
    if ext in _TABLE:
        from itertools import islice
        sheets, grid = _table(raw, ext, sheet)
        start = 40 * (page - 1)
        rows = list(islice(grid, start, start + 41))
        if not rows:
            raise _InputError("所选页没有表格数据")
        value = {n: [_cell(v) for v in row] for n, row in enumerate(rows[:40], start + 1)}
        text = json.dumps(value, ensure_ascii=False)
        result.update(sheet=sheet, sheets=sheets[:1000], numbering="每段 40 行，原始行号含表头")
        more = len(rows) > 40
    elif ext == "pdf":
        import pymupdf
        with pymupdf.open(stream=raw, filetype="pdf") as book:
            if book.needs_pass or page > len(book):
                raise _InputError("文件受保护或页码超出范围")
            text = book[page - 1].get_text(sort=True).strip()
            result.update(pages=len(book), numbering="页码")
            more = page < len(book)
    elif ext == "pptx":
        _check_office(raw)
        from pptx import Presentation
        from pptx.oxml.ns import qn
        deck = Presentation(io.BytesIO(raw))
        if page > len(deck.slides):
            raise _InputError("幻灯片页码超出范围")
        text = "\n".join("".join(n.text or "" for n in p.iter(qn("a:t")))
                         for p in deck.slides[page - 1]._element.iter(qn("a:p")))
        result.update(pages=len(deck.slides), numbering="幻灯片序号")
        more = page < len(deck.slides)
    else:
        if ext == "docx":
            _check_office(raw)
            from docx import Document
            from docx.oxml.ns import qn
            body = Document(io.BytesIO(raw)).element.body
            text = "\n".join("".join(n.text or "" for n in p.iter(qn("w:t"))) for p in body.iter(qn("w:p")))
        else:
            text = _decode(raw)
        if "\0" in text:
            raise _InputError("文件不是可解析文本")
        total = max(1, (len(text) + _CHUNK - 1) // _CHUNK)
        if page > total:
            raise _InputError("文字分段超出范围")
        result.update(pages=total, numbering="文字分段，非原始页码")
        more = page < total
        text = text[(page - 1) * _CHUNK:page * _CHUNK]
    if offset and offset >= len(text):
        raise _InputError("当前页读取偏移已超出范围")
    end = min(len(text), offset + _CHUNK)
    result.update(text=text[offset:end], page=page, offset=offset, more=more or end < len(text))
    if end < len(text):
        result.update(next_page=page, next_offset=end)
    elif more:
        result.update(next_page=page + 1, next_offset=0)
    if not text.strip():
        result["note"] = "当前页未提取到文本。"
    return result


def _numeric(raw):
    text = unicodedata.normalize("NFKC", raw)
    if not re.fullmatch(r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?", text):
        return None
    if len(text) > 60:
        return None
    return Decimal(text.replace(",", ""))


def _new_stats(fields):
    return {"count": 0, "columns": {field: {"sum": None, "numeric": 0, "empty": 0, "invalid": 0} for field in fields}}


def _roll_up(bucket, values):
    bucket["count"] += 1
    for key, value in values.items():
        stats = bucket["columns"][key]
        if isinstance(value, Decimal):
            stats["numeric"] += 1
            stats["sum"] = (stats["sum"] or Decimal(0)) + value
        else:
            stats[value] += 1


def _aggregate(files, sources, groups, values, keys, page, export):
    required = set(groups + values + keys)
    if not all(k.strip() == k and k for k in required):
        raise _InputError("请使用非空且去除首尾空白的列名")
    counts = {"row_count": 0, "kept_count": 0, "duplicate_count": 0, "blank_rows": 0, "missing_keys": 0}
    seen, fields, buckets, originals, duplicates, issues, origins = {}, [], {}, [], [], [], []
    totals = _new_stats(values)
    cells = 0
    for src, content in zip(sources, files, strict=True):
        names, rows = _table(content, src["ext"], src["sheet"])
        name, sheet, header_row = src["name"], names[src["sheet"]], src["header"]
        headers = []
        source = {"filename": name, "sheet": sheet, "header_row": header_row, "row_count": 0}
        origins.append(source)
        for number, row in enumerate(rows, 1):
            if number < header_row:
                continue
            if number > 100000 or len(row) > 200:
                raise _InputError("工作表超过 10 万行或 200 列，请先按工作表拆分")
            row = [_cell(c) for c in row]
            while row and not row[-1]:
                row.pop()
            if number == header_row:
                headers = row
                if not row or not all(row) or len(set(row)) != len(row) or any(
                        len(c) > 128 or isinstance(c, _InvalidCell) for c in row):
                    raise _InputError(f"请核对第 {header_row} 行表头，列名不能为空、重复或超长")
                if required - set(row):
                    raise _InputError(f"第 {len(origins)} 份表格找不到指定列，缺少「{'、'.join(sorted(required - set(row)))}」")
                fields.extend(c for c in headers if c not in fields)
                continue
            if not row:
                counts["blank_rows"] += 1
                continue
            if len(row) > len(headers):
                raise _InputError(f"第 {len(origins)} 份表格第 {number} 行在表头以外还有数据，请先核对表头")
            counts["row_count"] += 1
            source["row_count"] += 1
            cells += len(headers)
            if counts["row_count"] > 50000 or cells > 500000 or len(fields) * counts["row_count"] > 1000000:
                raise _InputError("超过一次处理 5 万行或 50 万单元格的范围，请拆分后重试")
            record = dict(zip(headers, row))
            if any(len(record.get(c, "")) > 256 for c in groups):
                raise _InputError("分组字段超过 256 字，请选择简洁的分组列")
            origin = (name, sheet, number)
            dedup = tuple(record.get(k, "") for k in keys)
            if keys and all(v and not isinstance(v, _InvalidCell) for v in dedup):
                if dedup in seen:
                    counts["duplicate_count"] += 1
                    duplicates.append((origin, record, seen[dedup]))
                    continue
                seen[dedup] = origin
            elif keys:
                counts["missing_keys"] += 1
                issues.append((*origin, "、".join(keys), "去重键缺失或无效，已保留此行", ""))
            originals.append((origin, record))
            counts["kept_count"] += 1
            group = tuple(record.get(col, "") for col in groups)
            nums = {}
            for col in values:
                cell = record.get(col, "")
                amount = _numeric(cell) if cell else None
                nums[col] = amount if amount is not None else ("invalid" if cell else "empty")
                if amount is None:
                    issues.append((*origin, col, "无有效数值，未计入合计" if cell else "空单元格，未计入合计", cell))
            for column, cell in record.items():
                if isinstance(cell, _InvalidCell) and column not in values:
                    issues.append((*origin, column, cell, ""))
            _roll_up(totals, nums)
            if groups:
                if group not in buckets:
                    buckets[group] = _new_stats(values)
                _roll_up(buckets[group], nums)
        if not headers:
            raise _InputError(f"第 {len(origins)} 份表格没有指定表头行")
    rollups = [{"group": dict(zip(groups, group)), **stats} for group, stats in buckets.items()]
    start = (page - 1) * 24
    if page > 1 and start >= len(rollups):
        raise _InputError("分组页码超出范围")
    result = {**counts, "sources": origins, "headers": fields[:200], "header_count": len(fields),
              "summary": totals, "group_count": len(buckets), "groups": rollups[start:start + 24],
              "issue_count": len(issues), "issue_examples": [list(row[:-1]) + [row[-1][:240]] for row in issues[:8]], "more": len(rollups) > start + 24,
              "note": "先按输入顺序合并并去除首尾空白，显式去重时保留首次出现的行，去重键缺失的行保留。"
                      "汇总仅计算保留行的有效数字，未计算的 Excel 公式、空值与非数字不当作零。"}
    if result["more"]:
        result["next_group_page"] = page + 1
    out = _workbook(fields, values, groups, totals, rollups, originals, duplicates, issues) if export else b""
    return result, out


def _workbook(fields, values, groups, totals, rollups, originals, duplicates, issues):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = Workbook(write_only=True)
    header_fill = PatternFill("solid", fgColor="1B3275")
    heading = Font(name="微软雅黑", color="FFFFFF", bold=True)
    plain = Font(name="微软雅黑", color="223656")

    def add(title, headers, rows):
        ws = book.create_sheet(title)
        ws.freeze_panes = "A2"
        for c, h in enumerate(headers, 1):
            ws.column_dimensions[get_column_letter(c)].width = max(17, min(35, len(h) * 2 + 8))

        def safe(value, first=False):
            cell = WriteOnlyCell(ws)
            if isinstance(value, Decimal) and len(value.as_tuple().digits) <= 15:
                cell.value = value
            elif isinstance(value, int):
                cell.value = value
            elif value is not None and value != "":
                cell.value = format(value, "f") if isinstance(value, Decimal) else value
                cell.data_type = "s"  # 来源文本必须逐字保留，禁止写成公式
            cell.font = heading if first else plain
            if first:
                cell.fill = header_fill
            return cell

        ws.append([safe(v, True) for v in headers])
        count = 0
        for count, row in enumerate(rows, 1):
            ws.append([safe(v) for v in row])
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{count+1}"

    def measure(row):
        yield row["count"]
        for field in values:
            stat = row["columns"][field]
            yield from (stat["sum"], stat["numeric"], stat["empty"], stat["invalid"])

    labels = ["记录数"] + [f"{field} · {kind}" for field in values for kind in ("合计", "有效数", "空值", "异常")]
    add("汇总", labels, [list(measure(totals))])
    if groups:
        add("分组明细", groups + labels, [list(item["group"].values()) + list(measure(item)) for item in rollups])
    origins = ["来源文件", "工作表", "原始行号"]
    def clean(record):
        for c in fields:
            item = record.get(c)
            number = _numeric(item) if c in values and item else None
            yield number if number is not None else item

    add("清洗明细", origins + fields, ((*source, *clean(record)) for source, record in originals))
    if duplicates:
        add("重复记录", origins + fields + ["保留来源", "保留工作表", "保留行号"],
            ((*source, *(record.get(c) for c in fields), *retained) for source, record, retained in duplicates))
    if issues:
        add("待核对", origins + ["列名", "原因", "原值"], issues)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _sources(tools, numbers):
    from app.core.response import bad_request
    from app.services.xiaoju_tools import redact

    sources = getattr(tools, "web_sources", [])
    result = []
    for n in numbers:
        if n > len(sources):
            raise bad_request("来源编号超出本次查询结果，请先核对来源")
        source = sources[n - 1]
        url = source["url"]
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password
                or re.search(r"[\s\\\x00-\x1f]", url) or len(url) > 2048 or redact(url) != url):
            raise bad_request("该来源链接不可直接导出")
        label = source.get("title") or parsed.hostname
        result.append((f"[{n}] {redact(label[:120])} · {parsed.hostname}", url))
    return result


def _proposal(tools, title, format, sections, subtitle="", source_numbers=None, kpis=None, include_artifacts=True):
    from app.core.response import bad_request
    from app.services import xiaoju_office as office
    from app.services.xiaoju_tools import redact

    def clean(value):
        return " ".join(re.sub(r"[\x00-\x1f]", " ", redact(str(value if value is not None else ""))).split())

    def clean_kpi_list(items):
        out = []
        for k in items or []:
            label, val = clean(k.get("label")), clean(k.get("value"))
            if label and val:
                out.append({"label": label, "value": val, "note": clean(k.get("note", "")),
                            "tone": str(k.get("tone") or "default")})
        return out

    title, subtitle = clean(title), clean(subtitle)
    clean_kpis = clean_kpi_list(kpis)
    clean_sections = []
    total_chars = 0
    for s in sections:
        heading = clean(s["heading"])
        points = [clean(point) for point in (s.get("points") or [])]
        sec_kpis = clean_kpi_list(s.get("kpis"))
        sec_table = None
        if isinstance(s.get("table"), dict):
            headers = [clean(h) for h in (s["table"].get("headers") or [])]
            rows = [[clean(c) if not isinstance(c, (int, float, bool)) else c for c in row]
                    for row in (s["table"].get("rows") or [])]
            if headers:
                sec_table = {"headers": headers, "rows": rows}
        sec_chart = None
        if isinstance(s.get("chart"), dict):
            c = s["chart"]
            sec_chart = {
                "chartType": str(c.get("chartType") or "bar"),
                "unit": clean(c.get("unit", "")),
                "categories": [clean(cat) for cat in (c.get("categories") or [])],
                "series": [{"name": clean(item.get("name")), "data": list(item.get("data") or [])}
                           for item in (c.get("series") or [])],
            }
        right_points = [clean(p) for p in (s.get("right_points") or []) if clean(p)]
        has_structured = bool(sec_kpis or sec_table or sec_chart or right_points)
        if not heading or (not points and not has_structured) or any(not p for p in points):
            raise bad_request("方案标题、章节和要点不能为空")
        total_chars += sum(len(p) for p in points) + sum(len(p) for p in right_points)
        entry = {"heading": heading, "points": points, "layout": str(s.get("layout") or "default")}
        if sec_kpis:
            entry["kpis"] = sec_kpis
        if sec_table:
            entry["table"] = sec_table
        if sec_chart:
            entry["chart"] = sec_chart
        if s.get("left_title"):
            entry["left_title"] = clean(s["left_title"])
        if s.get("right_title"):
            entry["right_title"] = clean(s["right_title"])
        if right_points:
            entry["right_points"] = right_points
        clean_sections.append(entry)

    if not title:
        raise bad_request("方案标题、章节和要点不能为空")
    if total_chars > 48000:
        raise bad_request("方案超过 4.8 万字，请按章节分开导出")

    refs = _sources(tools, source_numbers or [])
    artifacts = list(getattr(tools, "artifacts", []) or []) if include_artifacts else []
    generated = office.generate_unified_office(
        format,
        title,
        subtitle=subtitle,
        sections=clean_sections,
        artifacts=artifacts,
        refs=refs,
        kpis=clean_kpis or None,
        user_id=tools.user_id,
        session_id=tools.session_id,
    )
    name = generated["filename"]
    tools.documents.append(name)
    return {
        "ok": True,
        "message": f"已生成可预览的《{name}》。",
        "filename": name,
        "format": generated["format"],
        "size": generated["size"],
        "workspace_path": generated["workspace_path"],
        "preview_meta": generated["preview_meta"],
        "section_count": len(clean_sections),
        "reference_count": len(refs),
    }


_NAVY = "17376A"
_TEAL = "087970"
_MUTED = "486581"
_INK = "203951"
_WHITE = "FFFFFF"


def _word(title, subtitle, sections, refs):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.shared import Pt, RGBColor, Mm

    doc = Document()
    page = doc.sections[0]
    page.page_height, page.page_width = Mm(297), Mm(210)
    page.header.paragraphs[0].text = "聚成数智    /    小聚"
    page.footer.paragraphs[0].text = title[:32]
    for style, size, color in (("Normal", 11, _INK), ("Title", 24, _NAVY),
                               ("Heading 1", 16, _NAVY), ("Subtitle", 12, _TEAL)):
        item = doc.styles[style]
        item.font.name = "微软雅黑"
        item.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        item.font.color.rgb = RGBColor.from_string(color)
        item.font.size = Pt(size)
        item.paragraph_format.line_spacing = 1.35
    doc.add_heading(title, 0)
    if subtitle:
        doc.add_paragraph(subtitle, "Subtitle")
    for i, (heading, points) in enumerate(sections, 1):
        doc.add_heading(f"{i:02d}   {heading}", 1)
        for point in points:
            doc.add_paragraph(point, "List Bullet").paragraph_format.space_after = Pt(7)
    if refs:
        doc.add_heading("参考资料", 1)
        for label, url in refs:
            p = doc.add_paragraph()
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), p.part.relate_to(url, RT.HYPERLINK, is_external=True))
            run = p.add_run(label)
            run.font.color.rgb = RGBColor.from_string(_TEAL)
            run.font.underline = True
            link.append(run._r)
            p._p.append(link)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _pdf(title, subtitle, sections, refs):
    import pymupdf as pdf
    from app.services.xiaoju_pdf_report import _RENDER, _split

    with _RENDER, pdf.open() as doc:
        font = pdf.Font(fontname="cjk")

        def line(x, y, text, size, color):
            writer = pdf.TextWriter(page.rect)
            writer.append((x, y), text, font=font, fontsize=size)
            writer.write_text(page, color=tuple(v / 255 for v in bytes.fromhex(color)))

        def new_page():
            nonlocal page, y
            page = doc.new_page(width=595, height=842)
            page.draw_rect((44, 35, 50, 49), color=None, fill=(.03, .47, .45))
            line(58, 46, "聚成数智    /    小聚", 10, _NAVY)
            page.draw_line((44, 787), (551, 787), color=(.84, .88, .92))
            line(44, 808, title[:29], 9, _MUTED)
            line(504, 808, f"{page.number + 1:02d}", 10, _MUTED)
            y = 80

        def paragraph(text, size, color, indent=0, link=None, heading=False):
            nonlocal y
            lines = _split(font, text, 505 - indent, size)
            leading = int(size * 1.55)
            if y + min(710, leading * len(lines) + (46 if heading else 0)) > 770:
                new_page()
            for i, part in enumerate(lines):
                if y + leading > 770:
                    new_page()
                if indent and i == 0:
                    page.draw_circle((48, y + 7), 2, color=None, fill=(.03, .47, .45))
                line(44 + indent, y + size, part, size, color)
                if link:
                    page.insert_link({"kind": pdf.LINK_URI, "uri": link, "from": pdf.Rect(44, y, 551, y + leading)})
                y += leading
            y += 8

        page, y = None, 0
        new_page()
        paragraph(title, 23, _NAVY, heading=True)
        if subtitle:
            paragraph(subtitle, 12, _TEAL)
        for number, (heading, points) in enumerate(sections, 1):
            y += 6
            paragraph(f"{number:02d}    {heading}", 15, _NAVY, heading=True)
            for point in points:
                paragraph(point, 11, _INK, indent=16)
        if refs:
            paragraph("参考资料", 15, _NAVY, heading=True)
            for label, url in refs:
                paragraph(label, 10, _TEAL, link=url)
        return doc.tobytes(garbage=4, deflate=True)


def _wrap(text, width):
    # PPT 的英文字母、中文和全角标点在同一行中所占宽度不同，保留字体替换余量。
    lines, row, used = [], "", 0
    for char in text:
        unit = 1 if unicodedata.east_asian_width(char) in "WFA" or char in "MWwm" else .68
        if row and used + unit > width:
            lines.append(row)
            row, used = "", 0
        row += char
        used += unit
    return lines + [row]


def _slides(title, subtitle, sections, refs, *, kpis=None, artifacts=None):
    from app.services.xiaoju_ppt_builder import build_presentation

    return build_presentation(title, subtitle=subtitle, sections=sections, refs=refs, kpis=kpis, artifacts=artifacts)


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (24, 25))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (768 * 1024**2,) * 2)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from xiaoju_preview import Unavailable
    params, sizes = json.loads(sys.stdin.buffer.readline())
    data = [sys.stdin.buffer.read(length) for length in sizes]
    attachment = b""
    try:
        if sys.argv[1] == "read":
            output = _extract(data[0], **params)
        else:
            with localcontext() as context:
                context.prec = 128
                output, attachment = _aggregate(data, **params)
    except (_InputError, Unavailable) as error:
        output = {"error": str(error)}
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False, default=lambda v: format(v, "f")).encode() + b"\n")
    sys.stdout.buffer.write(attachment)
