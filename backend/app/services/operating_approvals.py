"""企微项目支出。只读取指定模板，不按事由猜项目，也不为报表写入报销台账。"""
import ast
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
import unicodedata

from app.core.timeutil import TZ
from app.integration.wecom.live import normalize_contents
from app.services.finance_ledger_fields import parse_date, parse_money

START = datetime(2026, 12, 9, tzinfo=TZ)
PURCHASE = "采购付款申请"
PAYMENT = "费用支付申请"
PERSONAL = ("个人报销", "个人报销报销")
TEMPLATES = (PURCHASE, PAYMENT, *PERSONAL)
EQUIPMENT_TYPES = {
    "设备", "设备费", "设备款", "设备成本", "设备采购", "设备采购款", "设备采购费", "采购设备",
    "设备/平台采购", "平台采购", "项目设备相关零配件", "设备配件", "设备零配件", "硬件采购",
}
PROJECT_FIELDS = ("项目编码", "项目编号", "所属项目", "项目名称", "归属项目", "项目")
EXPENSES = {
    "快递费": "courier", "人工费": "project_expense", "安装费": "project_expense",
    "人工费、安装费": "project_expense", "人工费/安装费": "project_expense",
    "其他": "project_expense",
}
PERSONAL_TYPES = {
    **EXPENSES, "交通费": "traffic", "外出餐费": "meals", "招待费": "entertainment",
    "项目支出": "project_expense", "项目费用": "project_expense",
    "项目专线/话费": "project_expense", "项目专线": "project_expense", "话费": "project_expense",
}
HOSPITALITY = {"茶叶/酒/其他": "tea_wine", "茶叶": "tea_wine", "酒": "tea_wine", "酒水": "tea_wine",
               "酒水费": "tea_wine", "茶叶费": "tea_wine", "奖金池": "bonus"}


def clean(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).casefold()


def pick(values, *keys):
    for key in keys:
        value = values.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def category(template, label, method=""):
    label = clean(label)
    head = label.partition("(")[0]
    if template in (PURCHASE, PAYMENT) and head in EQUIPMENT_TYPES:
        return "equipment"
    if template == PURCHASE:
        return "equipment" if head == "其他" else None
    if template not in (*PERSONAL, PAYMENT):
        return None
    if head in HOSPITALITY:
        return HOSPITALITY[head]
    if template in PERSONAL:
        return PERSONAL_TYPES.get(head)
    if head == "施工费":
        mode = clean(method) or label
        company = any(word in mode for word in ("公户", "对公", "公司账户"))
        cash = "现金" in mode
        if company != cash:
            return "other_cost" if company else "project_expense"
        return None
    return {**EXPENSES, "项目费用": "project_expense"}.get(head)


def _table(value):
    # The live adapter historically stored str(Table.children). New and imported
    # records can also supply JSON or already normalized rows.
    if isinstance(value, str):
        if len(value) > 500_000:
            raise ValueError
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            value = ast.literal_eval(value)
    if isinstance(value, dict):
        value = value.get("children")
    if not isinstance(value, list) or not value or len(value) > 1000:
        raise ValueError
    result = []
    for row in value:
        if not isinstance(row, dict):
            raise ValueError
        result.append(normalize_contents(row["list"]) if "list" in row else row)
    return result


def lines(approval, allocated=None):
    """One amount per detail, never the parent total as well. Keep malformed lines for a warning."""
    detail = approval.detail or {}
    fields = {str(k).strip(): v for k, v in (detail.get("fields") or {}).items()}
    project = pick(fields, *PROJECT_FIELDS)
    if allocated is not None:
        project = allocated.project_code or ""
    template = approval.sp_name
    purpose = pick(fields, "费用支付类型", "采购付款类型", "报销类型")
    if purpose.startswith("行政") or clean(project) in {"公共费用", "公共", "无", "public"} or (
            allocated is not None and not project):
        return
    table = fields.get("报销明细") if template in PERSONAL else fields.get("付款明细") or fields.get("费用明细")
    try:
        items = _table(table) if table else [fields]
    except (ValueError, TypeError, KeyError, AttributeError, SyntaxError, OverflowError, RecursionError, OSError):
        yield project, None, None, None, "", ""
        return
    for index, row in enumerate(items):
        row = {str(k).strip(): v for k, v in row.items()}
        target = project if allocated is not None else pick(row, *PROJECT_FIELDS) or project
        keys = ("项目报销类型", "费用类型", "采购类别", "报销类型", "费用类别")
        if template in (PURCHASE, PAYMENT):
            keys += ("采购类型", "支出类型", "付款类别")
        label = pick(row, *keys) or pick(fields, *keys)
        if not label and allocated is not None:
            label = allocated.category
        if not label and category(template, purpose) == "equipment":
            label = purpose
        method = pick(row, "付款方式", "支付方式") or pick(fields, "付款方式", "支付方式")
        metric = category(template, label, method)
        raw = pick(row, "费用金额", "付款金额", "报销金额", "支付金额", "金额")
        day = pick(row, "发生时间", "费用日期", "发生日期", "付款日期", "支付日期", "报销日期", "日期")
        if not day and table and metric == "equipment":
            day = pick(fields, "付款日期", "支付日期", "费用日期", "发生日期", "日期")
        try:
            amount = Decimal(parse_money(unicodedata.normalize("NFKC", raw))) if raw else (
                allocated.amount if allocated is not None and not table else None)
            if day:
                on = parse_date(day)
            elif allocated is not None:
                on = allocated.expense_date
            else:
                stamp = detail.get("approved_time")
                on = (datetime.fromisoformat(stamp) if stamp else approval.apply_time).astimezone(TZ).date()
        except (ValueError, TypeError, InvalidOperation, OverflowError, AttributeError):
            on = amount = None
        identity = json.dumps([approval.sp_no, template, index, label, method, str(on), str(amount), target],
                              ensure_ascii=False)
        yield target, metric, on, amount, label, sha256(identity.encode()).hexdigest()


def choices(template, metric, label=""):
    """A finance review may fill an empty type but cannot override a known mapping."""
    if metric:
        return [metric]
    if template == PURCHASE:
        return ["equipment"]
    if template == PAYMENT:
        options = ["other_cost", "courier", "project_expense"]
        if not label:
            options.append("equipment")
        return options
    return ["traffic", "meals", "courier", "entertainment", "project_expense", "tea_wine", "bonus"]
