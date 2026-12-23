"""部门共享前的本地人事资料检查。不记录原文或匹配字段。"""
import re
import unicodedata

from app.core.response import BizError, bad_request

NOTICE = "检测到可能含员工个人信息的档案，请在人事模块处理，不能作为共享知识提交。"
_RECORD = re.compile(
    r"(?:在职|离职|入职|新进|应聘|员工|人员|职工|人事|个人|教职工|职员|人才)(?:基本|个人|员工|人员|人事|资料|档案|信息|情况|数据){0,4}"
    r"(?:登记表|采集表|汇总表|明细表|花名册|信息表|档案表|名册|薪资表|工资表)|"
    r"(?:人事|员工|职工|入职|在职人员)档案(?:清单|明细|汇总|数据|表格|登记|信息|表|库|$)|"
    r"(?:工资|薪酬|薪资|奖金|社保缴费)(?:发放|统计|核算|明细|汇总|实发|清单){0,3}(?:表|单|明细)|"
    r"(?:银行卡|社保卡|公积金)号|工资账号"
)
_FIELDS = re.compile(r"身份证(?:号码?|复印件|正反面|扫描件|照片)|开户账号")
_REQUIREMENT = re.compile(
    r"(?:需要?|须|应当?|请|要求|不得)[^。；;！!？?:|]{0,8}(?:提供|提交|附上?|携带|出示|上传|填写|核验)[^。；;！!？?:|]{0,32}$"
)
_COMPANY = re.compile(r"(?:企业|公司|投标单位|供应商|投标人|单位|对公)(?:的|银行|基本|结算){0,2}$")
_CLAUSE_END = re.compile(r"(?:$|[。；;，,！!？?、]|及|或|和|各|等|并|一份|须|应当?|需|加盖|盖章)")
_IMAGE_LABEL = re.compile(r"身份证|证件照|银行卡|社保卡")
_ID_CARD = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[012])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_COLUMNS = re.compile(r"姓名|员工编号|工号|性别|出生日期|手机号码?|联系电话|家庭住址|婚姻状况|政治面貌|户籍|紧急联系人|入职日期|身份证|基本工资|实发工资|开户行")

_IDENTIFIERS = {"姓名", "工号", "员工编号"}
_CONTACT = {"姓名", "手机号", "手机号码", "联系电话", "开户行"}
_FILE = re.compile(r"(?:.*[/\\])?信息登记表(?:\d+)?\.(?:xlsx?|csv|docx?|pdf|xlsm)", re.I)
_GAP = re.compile(r"[\s·_\-（）()【】\[\]《》\u200b-\u200d\ufeff]")


def _has_record(text):
    # Labels are weak evidence alone. A tender often mentions a representative, contact
    # number and the company's bank in separate clauses. Look for a local group of fields.
    compact = _GAP.sub("", text)
    if _RECORD.search(compact) or _FILE.fullmatch(compact) or _ID_CARD.search(text) or _ID_CARD.search(compact):
        return True
    for match in _FIELDS.finditer(compact):
        start, end = match.span()
        prefix = compact[max(0, start - 64):start]
        # A clause may request an attachment without actually containing it. Never
        # exempt a heading, filled field or plain label on the strength of a file name.
        requirement = _REQUIREMENT.search(prefix)
        company = match.group() == "开户账号" and _COMPANY.search(prefix)
        if not (requirement or company) or not _CLAUSE_END.match(compact, end):
            return True
    recent = {}
    for match in _COLUMNS.finditer(compact):
        start = match.start()
        if match.group() == "身份证" and _FIELDS.match(compact, start):
            continue
        recent[match.group()] = start
        fields = {key for key, pos in recent.items() if start - pos <= 160}
        if "姓名" in fields and fields & {"工号", "员工编号"}:
            return True
        if len(fields) >= 3 and fields & _IDENTIFIERS:
            if fields - _CONTACT:
                return True
            # A table of individuals and bank contacts still requires privacy review.
            block = compact[max(0, min(recent[k] for k in fields) - 16):match.end()]
            if ("员工姓名" in block or not re.search(r"(?:企业|公司|投标单位|供应商|投标人|对公)开户行", block)
                    or re.search(r"[|,，;；]", block)):
                return True
    return False


def sensitive(*texts):
    for value in texts:
        if not value:
            continue
        text = unicodedata.normalize("NFKC", str(value))
        # Scan all sections, including late attachments. Overlap windows so that a field
        # group, a split identifier or a payroll heading spanning a boundary is retained.
        for i in range(0, len(text), 128_000):
            if _has_record(text[max(0, i-512):i+128_000]):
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
                     getattr(batch, "content", ""))


def eligible_import_notice(db, p, ref):
    from app.models import ImportBatch
    from app.services.intake_access import can_view_batch
    batch = db.get(ImportBatch, int(ref)) if str(ref).isdigit() else None
    return bool(batch and batch.status != "withdrawn" and not protected_batch(batch) and can_view_batch(p, batch))


class SensitiveDocument(BizError):
    def __init__(self):
        super().__init__(40001, NOTICE)


def check(*texts):
    if sensitive(*texts):
        raise SensitiveDocument()


def _check_pictures(package):
    from lxml import etree

    # Look for evidence of an actual image in or adjacent to an identity caption.
    names = package.namelist()
    if not any("/media/" in name for name in names):
        return
    if any(_IMAGE_LABEL.search(name) for name in names if "/media/" in name):
        raise SensitiveDocument()
    for name in names:
        if not (name == "word/document.xml" or re.fullmatch(r"ppt/slides/slide\d+\.xml", name)):
            continue
        root = etree.fromstring(package.read(name), etree.XMLParser(resolve_entities=False, no_network=True))
        last_label = last_picture = -10
        index = 0
        for p in root.iter("{*}p"):
            label = False
            image = False
            words = []
            for node in p.iter():
                if not isinstance(node.tag, str):
                    continue
                tag = node.tag.rsplit("}", 1)[-1]
                if tag == "t" and node.text:
                    words.append(node.text)
                if tag in ("blip", "imagedata"):
                    image = True
                if tag in ("docPr", "cNvPr") and any(_IMAGE_LABEL.search(v) for v in node.attrib.values()):
                    label = True
            if label or _IMAGE_LABEL.search(_GAP.sub("", "".join(words))):
                last_label = index
            if image:
                last_picture = index
            if min(last_label, last_picture) >= index - 2:
                raise SensitiveDocument()
            if image or words:
                index += 1
        if name.startswith("ppt/") and last_label >= 0 and next(root.iter("{*}blip"), None) is not None:
            raise SensitiveDocument()


def check_embedded(data, filename):
    """Check embedded Office files locally without including their content in the AI prompt."""
    import io
    from zipfile import ZipFile

    from app.services import kb_extract as extract

    if extract.ext_of(filename) == ".pdf":
        import pymupdf
        try:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                if not doc.needs_pass:
                    previous = False
                    for page in doc:
                        caption = bool(_IMAGE_LABEL.search(_GAP.sub("", page.get_text("text"))))
                        if (previous or caption) and page.get_images():
                            raise SensitiveDocument()
                        previous = caption
        except BizError:
            raise
        except Exception:
            raise bad_request("无法核验 PDF，请先检查文件是否完整") from None
        return
    readers = {".docx": extract._docx, ".pptx": extract._pptx, ".xlsx": extract._xlsx, ".xlsm": extract._xlsx}
    if extract.ext_of(filename) not in readers or not data.startswith(b"PK"):
        return
    budget = 200 * 1024**2

    def visit(raw, depth):
        nonlocal budget
        extract.validate_archive(raw)
        with ZipFile(io.BytesIO(raw)) as package:
            budget -= sum(info.file_size for info in package.infolist())
            if budget < 0 or depth > 3:
                raise bad_request("嵌入文档过大或嵌套层数过多，请拆分后再上传")
            _check_pictures(package)
            for info in package.infolist():
                name = info.filename
                if "/embeddings/" not in name.lower() or info.is_dir():
                    continue
                check(name)
                reader = readers.get(extract.ext_of(name))
                if reader:
                    payload = package.read(info)
                    visit(payload, depth + 1)
                    check(reader(payload))

    try:
        visit(data, 0)
    except BizError:
        raise
    except Exception:
        raise bad_request("无法核验嵌入的 Office 文档，请检查附件或分开上传") from None
