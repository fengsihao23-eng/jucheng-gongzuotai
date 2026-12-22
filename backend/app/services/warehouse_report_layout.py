"""Read the original inventory report headings and cached cell values."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
import unicodedata
from zipfile import ZipFile

from openpyxl import load_workbook
from xlrd import XL_CELL_DATE, XL_CELL_ERROR, open_workbook, xldate_as_datetime

from app.core.response import BizError, bad_request
from app.services.xlsx_compat import repair_empty_fills

BALANCE = "商品库存余额表"
MOVEMENTS = "商品收发明细表"
COUNT_HEADERS = ("期初库存数量", "入库数量", "出库数量", "月末库存数量")
COST_HEADERS = ("单位数量", "多单位数量", "单位成本", "成本小计")
BASE_HEADERS = {"序号", "商品名称", "商品类别", "规格型号", "单位"}
FLOW_HEADERS = {"序号", "商品名称", "规格型号", "单据日期", "业务类型", "仓库", "单位", "商品明细备注"}
ALIASES = {"入库存数量": "入库数量", "出库存数量": "出库数量"}
MAX_ROWS = 5000
MAX_COLUMNS = 160
MAX_EXPANDED_BYTES = 32 * 1024 * 1024


def _key(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value if value is not None else "")))


def _label(value):
    return str(value or "").strip().replace("\n", "").replace("\r", "")


def _value(value):
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float):
        return format(Decimal(str(value)).normalize(), "f")
    return str(value)


def _number(value):
    if value is None:
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise bad_request("库存表数量或金额列存在非数字，请核对原表") from None
    if not number.is_finite():
        raise bad_request("库存表存在无效数量")
    return number


def _read_sheets(payload, suffix):
    if suffix == ".xls":
        workbook = open_workbook(file_contents=payload, on_demand=True)
        try:
            for sheet in workbook.sheets():
                if sheet.nrows > MAX_ROWS or sheet.ncols > MAX_COLUMNS:
                    raise bad_request("库存工作表超过读取上限")
                rows = []
                for row_index in range(sheet.nrows):
                    row = []
                    for cell in sheet.row(row_index):
                        if cell.ctype == XL_CELL_ERROR:
                            raise bad_request("库存原表有公式错误，请核对后保存")
                        row.append(xldate_as_datetime(cell.value, workbook.datemode) if cell.ctype == XL_CELL_DATE else cell.value)
                    rows.append(row)
                yield sheet.name, rows
        finally:
            workbook.release_resources()
    else:
        with ZipFile(BytesIO(payload)) as archive:
            files = archive.infolist()
            if len(files) > 1500 or sum(part.file_size for part in files) > MAX_EXPANDED_BYTES:
                raise bad_request("库存表解压后超过读取上限")
            payload = repair_empty_fills(archive, payload)
        workbook = load_workbook(BytesIO(payload), data_only=True, read_only=True, keep_links=False)
        try:
            for sheet in workbook.worksheets:
                if (sheet.max_row or 0) > MAX_ROWS or (sheet.max_column or 0) > MAX_COLUMNS:
                    raise bad_request("库存工作表超过读取上限")
                rows = []
                for row in sheet.iter_rows(max_row=sheet.max_row or MAX_ROWS + 1, max_col=sheet.max_column or MAX_COLUMNS + 1):
                    if len(rows) >= MAX_ROWS or len(row) > MAX_COLUMNS:
                        raise bad_request("库存工作表超过读取上限")
                    if any(cell.data_type == "e" for cell in row):
                        raise bad_request("库存原表有公式错误，请核对后保存")
                    rows.append([cell.value for cell in row])
                yield sheet.title, rows
        finally:
            workbook.close()


def _parse_sheet(name, rows, period):
    header_index = next((i for i, row in enumerate(rows[:15]) if len(row) >= 2
                         and _key(row[0]) == "序号" and _key(row[1]) == "商品名称"), None)
    if header_index is None or header_index + 1 >= len(rows):
        raise bad_request(f"「{name}」缺少商品报表表头")
    title = " ".join(str(cell or "") for row in rows[:header_index] for cell in row)
    dates = re.findall(r"(?<!\d)(20\d\d)-([01]\d)-([0-3]\d)(?!\d)", title)
    if not dates or any("-".join(parts[:2]) != period for parts in dates):
        raise bad_request(f"「{name}」表内日期与目录月份不一致")
    header, subheader = rows[header_index:header_index + 2]
    width = max((i + 1 for i, v in enumerate(header) if _key(v)), default=0)
    width = max(width, max((i + 1 for i, v in enumerate(subheader) if _key(v)), default=0))
    header = (list(header) + [None] * width)[:width]
    subheader = (list(subheader) + [None] * width)[:width]
    begin = next((i for i, v in enumerate(subheader) if _key(v)), width)
    base = [_label(v) for v in header[:begin]]
    allowed = FLOW_HEADERS if name == MOVEMENTS else BASE_HEADERS
    if len(set(base)) != len(base) or not set(base) <= allowed or "单位" not in base:
        raise bad_request(f"「{name}」基础表头需要核对")
    if name == MOVEMENTS:
        if (tuple(map(_key, header[begin:width])) != ("入库", "出库", "结存")
                or tuple(map(_key, subheader[begin:width])) != ("入库数量", "出库数量", "单位数量")
                or not {"单据日期", "业务类型", "仓库"} <= set(base)):
            raise bad_request("商品收发明细表数量表头需要核对")
        groups = [{"name": "", "columns": [_label(v) for v in subheader[begin:width]], "period_stock": None,
                   "parents": [_label(v) for v in header[begin:width]]}]
        group_width = 3
    else:
        if begin == width or (width - begin) % 4:
            raise bad_request(f"「{name}」的库存分组不完整")
        groups = []
        group_width = 4
        for start in range(begin, width, group_width):
            labels = [_label(v) for v in subheader[start:start + group_width]]
            keys = tuple(ALIASES.get(_key(label), _key(label)) for label in labels)
            label = _label(header[start])
            if keys not in {COUNT_HEADERS, COST_HEADERS} or not label or any(_key(v) for v in header[start + 1:start + 4]):
                raise bad_request(f"「{name}」的库存数量表头需要核对")
            groups.append({"name": label, "columns": labels, "period_stock": 3 if keys == COUNT_HEADERS else 0})
        if len({_key(group["name"]) for group in groups}) != len(groups):
            raise bad_request(f"「{name}」有重名仓库分组")
    items, totals, notes = [], None, []
    for row_num, raw in enumerate(rows[header_index + 2:], start=header_index + 3):
        values = [_value(v) for v in (list(raw) + [None] * width)[:width]]
        if not any(v is not None for v in values):
            continue
        if _key(values[0]) in {"合计", "总计"}:
            if totals is not None:
                raise bad_request(f"「{name}」包含多个总计行")
            totals = values[begin:]
            continue
        if values[0] is None and all(v is None for v in values[2:]) and values[1]:
            notes.append(values[1])
            continue
        # An otherwise empty footer can contain a stray letter in a quantity column.
        # Retain it as a note only after the total. Never discard numbers or item rows.
        if totals is not None and items:
            cells = [(i, _key(v)) for i, v in enumerate(raw) if _key(v)]
            if not cells:
                continue
            if len(cells) == 1 and begin <= cells[0][0] < width and re.fullmatch(r"[a-zA-Z]", cells[0][1]):
                notes.append(f"原表第 {row_num} 行合计后标记 {cells[0][1]}")
                continue
        if totals is not None or not values[1] or not values[0] or not _key(values[0]).isdigit():
            raise bad_request(f"「{name}」第 {row_num} 行的序号或商品名称待核对")
        for v in values[begin:]:
            _number(v)
        items.append({"row": row_num, "fields": values[:begin], "numbers": values[begin:]})
    if totals is None:
        raise bad_request(f"「{name}」缺少原表合计")
    for v in totals:
        _number(v)
    for i, group in enumerate(groups):
        span = slice(i * group_width, (i + 1) * group_width)
        group["totals"] = totals[span]
        group["offset"] = span.start
    return {"name": name, "fields": base, "groups": groups, "rows": items, "notes": notes}


def parse_report(payload, suffix, period):
    try:
        sheets = [_parse_sheet(name, rows, period) for name, rows in _read_sheets(payload, suffix)]
    except BizError:
        raise
    except Exception:
        raise bad_request("企微库存原表无法读取，请核对 Excel 文件格式") from None
    if len({sheet["name"] for sheet in sheets}) != len(sheets) or not any(sheet["name"] == BALANCE for sheet in sheets):
        raise bad_request("库存原件缺少可识别的商品库存余额表")
    return sheets
