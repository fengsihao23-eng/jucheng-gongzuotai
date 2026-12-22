"""从企微审批原表读取用车、加油和车辆费用。不创建车辆档案、费用或里程记录。"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from sqlalchemy import and_, func, or_, select

from app.core.timeutil import TZ
from app.models import SyncWecomApproval
from app.services.finance_ledger_fields import parse_date, parse_money
from app.services.operating_approvals import _table

USE = "用车管理"
ADMIN = "行政费用支付申请"
PAYMENT = "费用支付申请"
TEMPLATES = (USE, ADMIN, PAYMENT)
STATUS_NAMES = {1: "审批中", 2: "已通过", 3: "已驳回", 4: "已撤销", 6: "通过后撤销", 7: "已删除", 10: "已支付"}
CHECKED = "vehicle_checked_at"
_PROVINCE = "[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领]"
_BODY = "[A-Z0-9]{4,5}[A-Z0-9挂学警港澳领使]"
_FULL = re.compile(_PROVINCE + "[A-Z]" + _BODY)
_IN_TEXT = re.compile(_PROVINCE + r"\s*[A-Z][\s.·•-]*(?:" + _BODY
                      + r"|[A-Z0-9]{1,2}\s+[0-9]{4})(?=ETC|[^A-Z0-9]|$)")
_TAIL = re.compile(r"(?:车牌(?:号|尾号)?|车辆尾号)\s*[:为]?\s*([A-Z0-9]{3,5})(?![A-Z0-9])")
_PLATE_FIELDS = ("车牌", "车牌号", "车牌号码", "车辆车牌", "车辆车牌号", "车牌尾号", "加油车牌", "备注(用车备注车牌号)")
_TYPES = ("费用类型", "费用类别", "行政费用类型", "行政费用类别")
_REASONS = ("申请事由", "支付事由", "费用说明", "付款事由", "事由", "用途")
_AMOUNTS = ("费用金额", "支付金额", "付款金额", "加油金额", "金额")
_CAR_LABEL = re.compile(r"车辆(?:费用|费|维护|维修|保养|保险|油费|年检|通行)|公务用车|公车|汽车(?:维修|保养|保险)|车险|车船税|加油费|燃油费|停车费|过路费")
_CAR_REASON = re.compile(r"(?:车辆|公车|汽车|公务车|商务车|小车)[^，。;；]{0,8}(?:维修|修理|保养|换胎|轮胎|保险|年检|加油|通行|停车|洗车)"
                         r"|车险|车船税|交强险|ETC.{0,8}(?:充值|扣费|缴费|通行费)|(?:充值|通行费).{0,6}ETC", re.I)
_CATEGORIES = (
    ("保险", r"车险|保险|交强险|商业险|车船税"), ("年检", r"年检|年审|验车"),
    ("通行费", r"ETC|过路|过桥|高速费|通行费"), ("停车费", r"停车|车位"),
    ("轮胎", r"轮胎|补胎|换胎"), ("保养", r"保养|换机油"), ("维修", r"维修|更换|修理|修车|配件"),
    ("燃油费", r"加油|油费|燃油|汽油|柴油"), ("充电费", r"充电"), ("洗车费", r"洗车"),
)


def _text(value):
    if value is None or isinstance(value, (list, dict, tuple, bool)):
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(value)).split())


def _fields(values):
    return {re.sub(r"\s+", "", _text(key)): value for key, value in values.items()} if isinstance(values, dict) else {}


def _pick(fields, *names):
    return next((s for key in names if (s := _text(fields.get(key)))), "")


def normalize_plate(value):
    """只规范明确车牌字段。尾号保留前导零，不能将金额、日期或纯字母缩写拼成车牌。"""
    value = _text(value).upper()
    if re.fullmatch(r"\d{3,5}\.0+", value):
        value = value.split(".")[0]
    if value[:1] and re.fullmatch(_PROVINCE, value[0]):
        value = re.sub(r"[\s.·•-]+", "", value)
        return value if _FULL.fullmatch(value) else ""
    if re.fullmatch(r"[A-Z0-9]{3,5}", value) and re.search(r"\d", value):
        return value
    return ""


def full_plate(value):
    return bool(_FULL.fullmatch(normalize_plate(value)))


def _plate_candidates(fields, text):
    candidates = {normalize_plate(fields.get(k)) for k in _PLATE_FIELDS}
    text = " ".join([text, *(_text(fields.get(k)) for k in _PLATE_FIELDS)]).upper()
    candidates.update(normalize_plate(v) for v in _IN_TEXT.findall(text))
    candidates.update(normalize_plate(v) for v in _TAIL.findall(text))
    return candidates - {""}


def _one_plate(candidates):
    # 同一车牌同时出现在专用字段和事由时只算一次。多车或互相矛盾时留给人工核对。
    if candidates:
        longest = max(candidates, key=len)
        if all(longest.endswith(plate) for plate in candidates):
            return longest
    return ""


def _day(value):
    if isinstance(value, datetime):
        return (value.astimezone(TZ) if value.tzinfo else value).date()
    if isinstance(value, date):
        return value
    try:
        return parse_date(_text(value))
    except (ValueError, OverflowError):
        return None


def _number(text, *, money=False):
    if not text:
        return None
    try:
        if money:
            return Decimal(parse_money(text))
        value = re.sub(r"(?i)\s*(?:公里|千米|km)$", "", text)
        if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value):
            return None
        km = Decimal(value.replace(",", ""))
        return km if km < 100_000_000 else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _safe(text, limit=160):
    # 费用申请中的付款对象、银行资料与联系方式不属于车辆明细。
    text = re.split(r"收款人|收款方|收款单位|开户行|银行账号|银行卡|账号[: ]|身份证|联系人|联系电话|手机号", text[:512])[0]
    text = re.sub(r"(?<!\d)(?:\d[ -]?){7,}\d[Xx]?", "…", text)
    return text.strip(" ,;，；")[:limit]


def _expense(fields):
    label = _pick(fields, *_TYPES)
    reason = _pick(fields, *_REASONS)
    text = " ".join((reason, _pick(fields, "备注")))
    plates = _plate_candidates(fields, text)
    if not (_CAR_LABEL.search(label) or plates or _CAR_REASON.search(text)):
        return None
    category = next((name for name, pattern in _CATEGORIES if re.search(pattern, label + " " + text, re.I)), "车辆费用")
    return category, plates, _number(_pick(fields, *_AMOUNTS), money=True), reason


def _expense_details(fields):
    parent = _expense(fields)
    raw = fields.get("付款明细") or fields.get("费用明细")
    if not raw:
        return parent
    try:
        lines = _table(raw)
    except (ValueError, TypeError, SyntaxError, AttributeError, IndexError, KeyError, OverflowError, RecursionError):
        # 明细无法区分时不把整张付款单金额计入车辆费用。
        return (parent[0], parent[1], None, parent[3]) if parent else None
    selected = [entry for line in lines if (entry := _expense(_fields(line)))]
    if not selected:
        return (parent[0], parent[1], None, parent[3]) if parent else None
    categories = {item[0] for item in selected}
    plates = set().union(*(item[1] for item in selected))
    totals = [item[2] for item in selected]
    amount = sum(totals, Decimal(0)) if None not in totals else None
    if len(selected) == len(lines) and parent:
        plates.update(parent[1])
    reason = "、".join(dict.fromkeys(item[3] for item in selected if item[3]))
    category = next(iter(categories)) if len(categories) == 1 else "车辆费用"
    return category, plates, amount, reason


def parse(row, *, with_evidence=False):
    """解析一条 SyncWecomApproval 或 ApprovalDto。状态和申请金额分开，只有 2 计入已批。"""
    template = _text(getattr(row, "sp_name", None))
    if template not in TEMPLATES:
        return None
    detail = getattr(row, "detail", None)
    fields = _fields(getattr(row, "fields", None) or (detail.get("fields") if isinstance(detail, dict) else {}))
    applied_on = _day(getattr(row, "apply_time", None))
    try:
        status = int(getattr(row, "status", None) or getattr(row, "sp_status", 0))
    except (ValueError, TypeError):
        status = 0
    amount = start = end = km = odometer = None
    destination = ""
    if template == USE:
        mode = _pick(fields, "申请用车/添加燃油", "用车类型", "申请类型")
        if mode in ("申请用车", "用车申请"):
            kind, category = "use", "用车"
            start = _day(_pick(fields, "用车开始时间", "用车开始日期"))
            end = _day(_pick(fields, "用车结束时间", "用车结束日期"))
            occurred = start or applied_on
            km = _number(_pick(fields, "用车所需里程", "预计里程"))
            destination = _pick(fields, "目的地")
            note = _pick(fields, "用车事由", "申请事由")
        elif mode in ("添加燃油", "加油", "加油申请"):
            kind, category = "fuel", "加油"
            occurred = _day(_pick(fields, "加油日期", "加油时间", "支付日期")) or applied_on
            amount = _number(_pick(fields, *_AMOUNTS), money=True)
            note = _pick(fields, "加油事由", "用车事由", "申请事由")
        else:
            return None
        odo_keys = ("车辆当前里程数", "车辆当前里程") if kind == "fuel" else ("车辆当前里程", "车辆当前里程数")
        odometer = _number(_pick(fields, *odo_keys))
        remark = _pick(fields, "备注")
        plates = _plate_candidates(fields, note + " " + remark)
        # 旧版用车申请将车牌尾号单独放在备注中，费用备注里的金额不按车牌解释。
        if kind == "use" and not plates and re.fullmatch(r"[A-Za-z0-9]{3,5}", remark):
            tail = normalize_plate(remark)
            if tail:
                plates.add(tail)
    else:
        if template == PAYMENT and _pick(fields, "费用支付类型") != "行政费用支付":
            return None
        parsed = _expense_details(fields)
        if not parsed:
            return None
        category, plates, amount, note = parsed
        kind = "expense"
        occurred = _day(_pick(fields, "支付日期", "付款日期", "费用日期", "发生日期")) or applied_on
    plate = _one_plate(plates)
    item = {"sp_no": row.sp_no, "template": template, "kind": kind, "category": category, "plate": plate,
            "plate_ambiguous": bool(plates and not plate), "applicant_userid": getattr(row, "applicant_userid", None) or "",
            "operator": _safe(_pick(fields, "使用人", "用车人", "驾驶人"), 64),
            "department": _safe(_pick(fields, "使用部门", "用车部门"), 64),
            "destination": _safe(destination, 100), "status": status,
            "status_name": STATUS_NAMES.get(status, "未知状态"), "approved": status == 2,
            "applied_on": applied_on, "occurred_on": occurred, "start_on": start, "end_on": end,
            "amount": amount, "approved_amount": amount if status == 2 else None,
            "distance_km": km, "odometer": odometer, "note": _safe(note)}
    if with_evidence:
        item["_plates"] = sorted(plates)
        item["_fields"] = fields
    return item


def candidate_filter():
    """通用费用模板先在库内排除项目付款等不相干的表单。"""
    a = SyncWecomApproval
    purpose = a.detail["fields"]["费用支付类型"].as_string()
    return or_(a.sp_name.in_((USE, ADMIN)), and_(a.sp_name == PAYMENT, func.trim(purpose) == "行政费用支付"))


def rows(db, start=None, end=None):
    """按业务日筛选，首尾日期都包含。支付日/用车日可能与申请日跨月，不能先用申请日截断。"""
    stmt = select(SyncWecomApproval).where(candidate_filter())
    result = []
    for row in db.scalars(stmt.execution_options(yield_per=200)):
        item = parse(row)
        if not item:
            continue
        day = item["occurred_on"]
        if (start and (not day or day < start)) or (end and (not day or day > end)):
            continue
        result.append(item)
    return sorted(result, key=lambda item: (item["occurred_on"] or date.min, item["sp_no"]), reverse=True)
