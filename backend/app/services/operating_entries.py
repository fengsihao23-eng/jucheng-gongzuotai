"""Finance uploads and reversible, report-only adjustments."""
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from hmac import compare_digest, new as hmac_new
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile, BadZipFile
from xml.etree.ElementTree import ParseError

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select, text

from app.core.audit import log_op
from app.core.config import settings
from app.core.response import bad_request, conflict, forbidden
from app.models import FinOperatingAmount
from app.services.finance_ledger_fields import parse_money
from app.services import operating_access
from app.services.operating_report import LABELS, UPLOAD, can_assign, permission, report, stored_amounts

HEADERS = ("核算编号", "项目名称", "月份", "工资、社保", "税费")
MAX_BYTES = 2 * 1024 * 1024


def writable(p, metric):
    if metric not in LABELS or not operating_access.writable(p, metric):
        raise forbidden("无权维护该科目")


def require_upload(p):
    if not any(operating_access.writable(p, metric) for metric in UPLOAD):
        raise forbidden("需要项目成本登记或税务上传权限")


def lock(db, project):
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(261216, hashtext(:key))"), {"key": project.key})


def template(project, year):
    book = Workbook()
    sheet = book.active
    sheet.title = "项目财务数据"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="087888")
        cell.alignment = Alignment(horizontal="center")
    for month in range(1, 13):
        sheet.append([project.key, project.name, f"{year}-{month:02}", None, None])
        sheet.cell(month + 1, 2).data_type = "s"
        for col in (4, 5):
            cell = sheet.cell(month + 1, col)
            cell.number_format = "#,##0.00"
            cell.fill = PatternFill("solid", fgColor="E4F7F9")
    for letter, width in zip("ABCDE", (24, 42, 16, 20, 20)):
        sheet.column_dimensions[letter].width = width
    sheet.column_dimensions["A"].hidden = True
    sheet.freeze_panes = "D2"
    notes = book.create_sheet("口径说明")
    notes.column_dimensions["A"].width = 104
    for note in ("请在「项目财务数据」蓝色区域填写月度合计，单位为元，保留两位小数。",
                 "工资、社保合并填一个数。请勿上传个人工资明细或公式。",
                 "留空保留原值，填写 0 表示确认金额为零。确认后按项目、月份和科目替换原值。",
                 "项目或年度不同，请回到工作台重新下载对应模板。"):
        notes.append([note])
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def read_rows(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise bad_request("请选择 2 MB 以内的 Excel 模板")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if len(archive.infolist()) > 100 or sum(i.file_size for i in archive.infolist()) > 8 * MAX_BYTES:
                raise bad_request("工作簿过大，请使用下载的模板")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            if book.sheetnames not in (["项目财务数据"], ["项目财务数据", "口径说明"]):
                raise bad_request("工作表名称不符，请使用本项目模板")
            sheet = book.worksheets[0]
            if (sheet.max_row or 0) > 13 or (sheet.max_column or 0) > 5:
                raise bad_request("请勿在模板范围外填写内容")
            sheet.reset_dimensions()
            rows = []
            for row in sheet.iter_rows(values_only=True):
                if len(rows) >= 13 or len(row) > 5:
                    raise bad_request("请勿在模板范围外填写内容")
                rows.append((*row, *([None] * (5 - len(row)))))
            if not rows or rows[0] != HEADERS:
                raise bad_request("表头不符，请使用本项目模板")
            return rows[1:]
        finally:
            book.close()
    except (BadZipFile, KeyError, ValueError, TypeError, IndexError, AttributeError, OSError, EOFError,
            InvalidFileException, ParseError, RuntimeError):
        raise bad_request("无法读取文件，请使用未加密的 .xlsx 模板") from None


def monthly_key(period, metric):
    return f"{period}:{metric}"


def upload(db, p, project, year, raw, preview, ip):
    require_upload(p)
    rows = read_rows(raw)
    if preview:
        lock(db, project)
    existing = {r.entry_key: r for r in stored_amounts(db, project, date(year, 12, 31))}
    changes, seen = [], set()
    fingerprint = sha256(raw).hexdigest()
    context = [p.id, project.key, year, fingerprint]
    for index, (key, name, period, payroll, tax) in enumerate(rows, 2):
        if payroll is None and tax is None:
            continue
        if key != project.key or name != project.name:
            raise bad_request(f"第 {index} 行与当前项目不符，请重新下载模板")
        if isinstance(period, date):
            period = period.strftime("%Y-%m")
        if period not in {f"{year}-{m:02}" for m in range(1, 13)} or period in seen:
            raise bad_request(f"第 {index} 行月份重复或不属于 {year} 年")
        seen.add(period)
        for metric, value in zip(UPLOAD, (payroll, tax)):
            if value is None:
                continue
            writable(p, metric)
            try:
                amount = Decimal(parse_money(str(value).strip()))
            except (ValueError, InvalidOperation):
                raise bad_request(f"第 {index} 行{LABELS[metric]}请填写精确到分的数值，不支持公式") from None
            saved = existing.get(monthly_key(period, metric))
            context.append((saved.id, saved.updated_at.isoformat()) if saved else None)
            before = saved.amount if saved else None
            changes.append({"period": period, "metric": metric, "before": before, "amount": amount,
                            "changed": amount != before})
    if not changes:
        raise bad_request("请填写至少一项金额，空白单元格不会修改原值")
    token = hmac_new(settings.secret_key.encode(), repr(context).encode(), sha256).hexdigest()
    if not preview:
        return {"preview": token, "items": changes}
    if not compare_digest(preview, token):
        raise conflict("文件或已登记金额发生变化，请重新预览后确认")
    updated = 0
    for item in changes:
        if not item["changed"]:
            continue
        key = monthly_key(item["period"], item["metric"])
        saved = existing.get(key) or FinOperatingAmount(
            project_key=project.key, entry_key=key, entry_date=date.fromisoformat(item["period"] + "-01"),
            metric=item["metric"])
        saved.kind, saved.note, saved.amount = "upload", "月度合计", item["amount"]
        saved.file_sha256, saved.operator_id = fingerprint, p.id
        db.add(saved)
        updated += 1
    log_op(db, p.id, "operating.upload", "operating", project.key[-64:],
           after={"project": project.key, "sha256": fingerprint, "items": changes}, ip=ip)
    db.commit()
    return {"updated": updated}


def create(db, p, project, body, ip):
    writable(p, body.metric)
    lock(db, project)
    key = uuid4().hex
    if body.metric in UPLOAD:
        key = monthly_key(body.date.strftime("%Y-%m"), body.metric)
        if db.scalar(select(FinOperatingAmount.id).where(
                FinOperatingAmount.project_key == project.key, FinOperatingAmount.entry_key == key)):
            raise conflict("该月已有该科目合计，请在财务核对中修改，或删除原值后新增")
    elif not body.amount:
        raise bad_request("明细金额不能为零")
    row = FinOperatingAmount(project_key=project.key, entry_key=key, entry_date=body.date, metric=body.metric,
                             amount=body.amount, kind="manual", note=body.note.strip(), operator_id=p.id)
    db.add(row)
    db.flush()
    log_op(db, p.id, "operating.add", "operating", row.id, after=body.model_dump(), ip=ip)
    db.commit()
    return {"id": row.id}


def assign(db, p, directory, project, year, key, metric, ip):
    if not can_assign(p, directory):
        raise forbidden("无权归集未匹配的项目审批")
    lock(db, project)
    # Different projects can claim the same line. Serialize by source, then re-read its status and amount.
    db.execute(text("SELECT pg_advisory_xact_lock(261217, hashtext(:key))"), {"key": key})
    unmatched = report(db, p, directory, project, year, details=True)["unmatched"]
    item = next((line for line in unmatched if line["key"] == key), None)
    if not item or metric not in item["choices"]:
        raise conflict("明细已归集、已变更或科目不符，请重新核对")
    db.add(FinOperatingAmount(project_key=project.key, entry_key=key, entry_date=item["date"],
                              metric=metric, amount=item["amount"], note=item["note"],
                              kind="assignment", operator_id=p.id))
    log_op(db, p.id, "operating.assign", "operating", key,
           after={"project": project.key, "metric": metric, "source": item["note"]}, ip=ip)
    db.commit()


def change(db, p, directory, project, year, key, ip, *, restore=False):
    lock(db, project)
    result = report(db, p, directory, project, year, details=True)
    entries = result["entries"] + [r for r in result["withheld_equipment"] if r["kind"] == "assignment"]
    item = next((e for e in entries if e["key"] == key and e["excluded"] == restore), None)
    if not item:
        raise conflict("明细已发生变化，请刷新后重试")
    if item["kind"] == "assignment" and not can_assign(p, directory):
        raise forbidden("无权取消归集")
    if restore:
        writable(p, item["metric"])
    elif not p.can_delete(permission(item["metric"])):
        raise forbidden("无权删除该项数据")
    if restore or item["stored_id"]:
        condition = (FinOperatingAmount.entry_key == key if restore else
                     FinOperatingAmount.id == item["stored_id"])
        saved = db.scalar(select(FinOperatingAmount).where(
            FinOperatingAmount.project_key == project.key, condition))
        if saved is None:
            raise conflict("明细已发生变化，请刷新后重试")
        db.delete(saved)
    else:
        # Never delete or edit a source payment, invoice, cost or approval.
        db.add(FinOperatingAmount(project_key=project.key, entry_key=key, entry_date=item["date"],
                                  metric=item["metric"], amount=item["amount"], note=item["source"],
                                  kind="exclude", operator_id=p.id))
    log_op(db, p.id, "operating.restore" if restore else "operating.remove", "operating", key,
           before={"project": project.key, **item}, after={"restored": restore}, ip=ip)
    db.commit()
