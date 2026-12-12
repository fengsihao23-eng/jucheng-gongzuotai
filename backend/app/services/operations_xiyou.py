"""Review and import manually exported Xiyou orders into project daily receipts."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from sqlalchemy import select
import xlrd

from app.core.audit import log_op
from app.core.response import BizError, bad_request, conflict, forbidden
from app.core.timeutil import today, utcnow
from app.models import OpsDailyReceipt
from app.services import dict_service, finance_ledger_fields as fields
from app.services import operations_service as ops

SOURCE = "xiyou"
TITLE = "西柚订单收入"
PROJECT = "英语听说"
IMPORTS = "operations_xiyou_import"
MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50_000
MAX_COLUMNS = 128
REQUIRED = ("订单编号", "交易金额", "付款时间", "状态")
PRODUCT = "商品名称"
SCHOOL = "学校名称"
ZERO = Decimal("0.00")


def enabled(project):
    return project.name.strip() == PROJECT


def upload_project(db, principal, project_id, *, lock=False):
    project = ops.get_project(db, principal, project_id, lock=lock)
    ops.content_scope.require(db, principal, project, "income")
    ops.manage(db, principal, project)
    if not enabled(project):
        raise forbidden("仅英语听说项目支持上传西柚订单")
    return project


def status(db, principal, project):
    last = dict_service.get(db, IMPORTS, str(project.id)) or {}
    return {"can_upload": ops.role(db, principal, project) == "manager",
            "uploaded_at": last.get("uploaded_at"), "filename": last.get("filename")}


@contextmanager
def worksheet(raw):
    if raw.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        # Some Xiyou BIFF exports include harmless padding after the workbook.
        book = xlrd.open_workbook(file_contents=raw, logfile=io.StringIO(), on_demand=True)
        try:
            if book.nsheets != 1:
                raise bad_request("请上传只有一个工作表的西柚订单导出文件")
            sheet = book.sheet_by_index(0)
            rows = (tuple(xlrd.xldate_as_datetime(cell.value, book.datemode) if cell.ctype == xlrd.XL_CELL_DATE
                          else cell.value for cell in sheet.row_slice(row, end_colx=MAX_COLUMNS))
                    for row in range(sheet.nrows))
            yield sheet.name, rows
        finally:
            book.release_resources()
        return

    with ZipFile(io.BytesIO(raw)) as archive:
        parts = archive.infolist()
        if len(parts) > 150 or sum(part.file_size for part in parts) > 20 * MAX_BYTES:
            raise bad_request("工作簿内容太大，请分批导出订单")
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            raise bad_request("请上传只有一个工作表的西柚订单导出文件")
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        yield sheet.title, sheet.iter_rows(min_row=1, max_col=MAX_COLUMNS, values_only=True)
    finally:
        book.close()


@dataclass(frozen=True)
class Order:
    line: int
    paid_on: date | None = None
    amount: Decimal = ZERO
    product: str = ""
    school_name: str | None = None

    @property
    def values(self):
        return self.paid_on, self.amount, self.product, self.school_name


def order_key(value):
    if isinstance(value, str):
        number = value.strip()
    elif type(value) in (int, float) and 0 < value < 10**15 and value == int(value):
        number = str(int(value))
    else:
        number = ""
    if not number or len(number) > 128:
        raise ValueError("订单编号无效，较长的编号须保留为文本")
    return hashlib.sha256(number.encode()).hexdigest()


def parse(raw, filename):
    filename = Path(filename.replace("\\", "/")).name
    if Path(filename).suffix.lower() not in {".xls", ".xlsx"}:
        raise bad_request("请选择西柚导出的 XLS 或 XLSX 文件")
    if not raw or len(raw) > MAX_BYTES:
        raise bad_request("请选择 5 MB 以内的西柚订单文件")

    orders = {}
    max_date = today()
    try:
        with worksheet(raw) as (sheet, rows):
            headers = [fields.header(value) for value in next(rows, ())]
            if any(headers.count(name) != 1 for name in REQUIRED):
                raise bad_request("订单表须包含唯一的订单编号、交易金额、付款时间和状态列")
            if any(headers.count(name) > 1 for name in (PRODUCT, SCHOOL)):
                raise bad_request("订单表的商品名称和学校名称列不能重复")
            columns = {name: headers.index(name) for name in (*REQUIRED, PRODUCT, SCHOOL) if name in headers}
            for line, cells in enumerate(rows, 2):
                if line > MAX_ROWS + 1:
                    raise bad_request("单次最多导入 5 万行订单，请分批导出")
                row = {name: cells[index] for name, index in columns.items()}
                if not any(value is not None and str(value).strip() for value in row.values()):
                    continue
                try:
                    key = order_key(row["订单编号"])
                    state = row["状态"]
                    if not isinstance(state, str) or not state.strip():
                        raise ValueError("订单状态为空或无效")
                    order = Order(line)
                    if state.strip() == "已付款":
                        paid_on = fields.parse_date(str(row["付款时间"]).strip())
                        if not 2000 <= paid_on.year <= max_date.year or paid_on > max_date:
                            raise ValueError("付款日期超出可登记范围")
                        amount = Decimal(fields.parse_money(str(row["交易金额"])))
                        if amount < 0:
                            raise ValueError("已付款订单的交易金额须为非负数")
                        product = str(row.get(PRODUCT) or "").strip()[:1000]
                        school = str(row.get(SCHOOL) or "").strip()
                        if len(school) > 200:
                            raise ValueError("学校名称须在 200 字以内")
                        order = Order(line, paid_on, amount, product, school or None)
                except (InvalidOperation, ValueError) as exc:
                    message = str(exc) if isinstance(exc, ValueError) else "交易金额无效"
                    raise bad_request(f"第 {line} 行：{message}") from exc

                previous = orders.setdefault(key, order)
                if previous.values != order.values:
                    raise bad_request(f"第 {previous.line} 行和第 {line} 行订单编号相同，但订单内容不一致")
    except BizError:
        raise
    except Exception as exc:
        raise bad_request("无法读取订单工作簿，请重新从西柚导出") from exc
    if not orders:
        raise bad_request("订单文件没有数据")
    return filename[:150], sheet, orders


def prepare(db, project, raw, filename):
    filename, sheet, orders = parse(raw, filename)
    receipt = OpsDailyReceipt
    sheet_id = f"manual:{project.id}"
    prior = {row.fingerprint: row for row in db.scalars(
        select(receipt).where(receipt.project_id == project.id, receipt.source == SOURCE,
                              receipt.sheet_id == sheet_id, receipt.fingerprint.in_(orders.keys())))}
    added = updated = removed = 0
    changes, baseline = [], []
    net = ZERO
    for key, order in orders.items():
        existing = prior.get(key)
        old = (existing.received_on, existing.amount, existing.memo, existing.school_name) if existing else None
        if existing and existing.school_name and order.paid_on and order.school_name is None:
            order = replace(order, school_name=existing.school_name)
        new = order.values if order.paid_on else None
        if old == new:
            continue
        added += old is None
        removed += new is None
        updated += old is not None and new is not None
        net += (order.amount if new else ZERO) - (existing.amount if old else ZERO)
        changes.append((key, existing, order))
        baseline.append((key, old))

    paid = [order for order in orders.values() if order.paid_on]
    dates = [order.paid_on for order in paid]
    sha256 = hashlib.sha256(raw).hexdigest()
    preview_token = hashlib.sha256(json.dumps([filename, sha256, baseline], default=str).encode()).hexdigest()
    report = {"filename": filename, "paid_count": len(paid), "excluded_count": len(orders) - len(paid),
              "paid_amount": sum((order.amount for order in paid), ZERO), "net_amount": net,
              "first_date": min(dates, default=None), "last_date": max(dates, default=None),
              "added": added, "updated": updated, "removed": removed, "preview_token": preview_token}
    return report, changes, f"{filename} / {sheet}"[:200]


def confirm(db, project, actor_id, raw, filename, expected_preview):
    # The caller holds the project row lock before recomputing this preview.
    report, changes, location = prepare(db, project, raw, filename)
    if changes and report["preview_token"] != expected_preview:
        raise conflict("订单文件或已导入订单有变化，请重新核对")
    if not changes:
        return report

    for key, row, order in changes:
        if not order.paid_on:
            db.delete(row)
            continue
        if row is None:
            row = OpsDailyReceipt(project_id=project.id, source=SOURCE, sheet_id=f"manual:{project.id}", fingerprint=key)
            db.add(row)
        row.received_on, row.amount, row.memo, row.school_name = order.values
        row.sheet_name, row.source_row, row.project_label = location, order.line, project.name

    uploaded_at = utcnow().isoformat()
    dict_service.put(db, IMPORTS, str(project.id), {"filename": report["filename"], "uploaded_at": uploaded_at})
    log_op(db, actor_id, "operations.daily_income.xiyou_import", "ops_project", project.id,
           after={key: value for key, value in report.items() if key != "preview_token"})
    return report
