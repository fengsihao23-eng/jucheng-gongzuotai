"""部门共享前的本地人事资料检查。不记录原文或匹配字段。"""
import re
import unicodedata

from app.core.response import bad_request

NOTICE = "检测到可能含员工个人信息的档案，请在人事模块处理，不能作为共享知识提交。"
_RECORD = re.compile(
    r"(?:在职|离职|入职|新进|应聘|员工|人员|职工|人事|个人|教职工|职员|人才)(?:基本|个人|员工|人员|人事|资料|档案|信息|情况|数据){0,4}"
    r"(?:登记表|采集表|汇总表|明细表|花名册|信息表|档案表|名册|薪资表|工资表)|"
    r"(?:人事|员工|职工|入职|在职人员)档案(?:清单|明细|汇总|数据|表格|登记|信息|表|库|$)|"
    r"(?:工资|薪酬|薪资|奖金|社保缴费)(?:发放|统计|核算|明细|汇总|实发|清单){0,3}(?:表|单|明细)|"
    r"身份证(?:号码?|复印件|正反面)|(?:银行卡|社保卡|公积金)号|(?:开户|工资)账号|"
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[012])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_COLUMNS = re.compile(r"姓名|员工编号|工号|性别|出生日期|手机号码?|联系电话|家庭住址|婚姻状况|政治面貌|户籍|紧急联系人|入职日期|身份证|基本工资|实发工资|开户行")


def sensitive(*texts):
    for value in texts:
        if not value:
            continue
        text = unicodedata.normalize("NFKC", str(value)[:500_000])
        compact = re.sub(r"[\s·_\-（）()【】\[\]《》]", "", text)
        if _RECORD.search(compact) or re.fullmatch(r"(?:.*[/\\])?信息登记表(?:\d+)?\.(?:xlsx?|csv|docx?|pdf|xlsm)", compact, re.I):
            return True
        fields = set(_COLUMNS.findall(compact[:16000]))
        if len(fields) >= 3 and fields.intersection({"姓名", "工号", "员工编号"}):
            return True
    return False


def protected_batch(batch):
    if not batch:
        return False
    if getattr(batch, "route", "") == "private":
        return True
    suggestion = getattr(batch, "suggestion", None) or {}
    if isinstance(suggestion, dict) and suggestion.get("sensitive") is True:
        return True
    if isinstance(suggestion, dict):
        table = suggestion.get("table_profile")
        source = suggestion.get("external_source")
        if sensitive(table.get("columns") if isinstance(table, dict) else "",
                     source.get("title") if isinstance(source, dict) else ""):
            return True
    return sensitive(getattr(batch, "filename", ""), getattr(batch, "archive_name", ""),
                     getattr(batch, "purpose", ""), str(suggestion)[:16000],
                     (getattr(batch, "content", "") or "")[:16000])


def eligible_import_notice(db, p, ref):
    from app.models import ImportBatch
    from app.services.intake_access import can_view_batch
    batch = db.get(ImportBatch, int(ref)) if str(ref).isdigit() else None
    return bool(batch and batch.status != "withdrawn" and not protected_batch(batch) and can_view_batch(p, batch))


def check(*texts):
    if sensitive(*texts):
        raise bad_request(NOTICE)
