"""优先识别有明确业务去向的资料，所有写入沿用当前人员的业务权限。"""
import hashlib
import re
from pathlib import Path

from app.core.db import SessionLocal
from app.core.response import BizError, bad_request, forbidden
from app.services import kb_privacy, xiaoju_business_state as state

_ROSTER = re.compile(r"花名册|员工档案|人事档案|员工名册|人员档案|入职登记|人事资料|在职人员|职工档案|员工信息|人员信息|员工登记|新员工入职")
_FIELDS = re.compile(r"入职(?:日期|时间|日)?|工号|员工编号|年假天数|最高学历|合同到期日|试用期截止|转正日期|用工类型|离职日期")
_SUBMIT = re.compile(r"录入|建档|归入|归到|归档|导入|登记|存入|放到|写入|保存到|提交到|入库|记到|同步到|添加到|录到|传到|上传到|整理到|放进|更新到|添加至|记入")
_READ_ONLY = re.compile(r"(?:只(?:看|读|做|核|要|查|分析|预览)|暂不|不要|禁止|不需要|无需|别)(?:写|入|导|保存|录|改|提交|登记|归档|处理|分析|预览)?")
_TICKET = re.compile(r"(?:新建|创建|登记|开一?[张个]|录入|提交|添加)(?:一?[条张个份])?(?:客服|报修|维修|售后)?工单[：:,，\s]+(.+)", re.S)
_REGISTRY = re.compile(r"合同(?:信息|明细|台账|清单|表格|数据)|合同导入|(?:项目|商机|回款|收款|客户)(?:信息|明细|台账|清单|表格|数据)|台账|业务数据")
_KINDS = {"project": "项目", "opportunity": "商机", "payment": "回款", "contract": "合同"}


def classify_attachment(filename, content):
    from app.services import import_service
    if kb_privacy.sensitive(filename) or _ROSTER.search(filename):
        return True
    suffix = Path(filename).suffix.lower()
    if suffix in {".csv", ".xlsx", ".tsv"}:
        return import_service._private_table(content, filename)
    if suffix in {".md", ".txt"}:
        return kb_privacy.sensitive(content[:64000].decode("utf-8", "ignore"))
    return False


def roster_request(message, files):
    tagged = any(f.get("personnel") or _ROSTER.search(f["filename"]) for f in files)
    if tagged or kb_privacy.sensitive(message):
        return True
    if files and (_ROSTER.search(message) or "人事" in message and "考勤" not in message and
                  not re.search("招聘|简历|制度|文书|通知", message)):
        return True
    return bool((_ROSTER.search(message) and (_FIELDS.search(message) or _SUBMIT.search(message)))
                or _FIELDS.search(message) and re.search(r"姓名|员工编号|工号|企微ID|新员工", message)
                and not re.search("考勤|统计|查询|查询我的", message))


def _person_text(message):
    # 仅提取用户明确给出的字段；人名不在当前可见目录时不会建立新账号。
    start = re.search(r"(?:员工姓名|姓名|员工编号|工号|企微ID|员工工号|企业微信ID)\s*[:：= ]?", message)
    if start:
        text = message[start.start():]
        if not re.search("姓名", text):
            name = re.search(r"(?:为|给|员工|同事|新入职)([\u4e00-\u9fa5·]{2,6}?)(?=建档|办理入职|登记入职|入职|[，,。 ])", message[:start.start()])
            if name and name[1] not in {"人事", "员工", "员工档案", "资料"}:
                text = "姓名：" + name[1] + "，" + text
    else:
        person = re.search(r"(?:新员工|员工|同事|给|为)([\u4e00-\u9fa5·]{2,5})(?=[，,。 ]|入职|离职)", message)
        if not person:
            raise bad_request("请补充员工资料，例如“姓名：张三，工号：JC102，入职日期：2026-11-05，学历：本科”。")
        text = "姓名：" + message[person.start(1):]
    text = re.split(r"[。；;\n](?:请|等我|确认|先给|不要|帮我)", text)[0]
    return re.sub(r"(员工姓名|姓名|员工编号|工号|企微ID|入职日期|离职日期|学历|性别|用工类型|年假天数)(?:为|是)?(?=[^，,;；：:\s=])", r"\1：", text)


def roster(db, p, message, ids, task_id, session_id):
    from app.services import hr_roster, roster_cards
    hr_roster.require(p)
    args = {}
    sources = []
    if ids:
        files = []
        size = 0
        for ident in ids:
            meta, path = state.attachment(ident, p.id)
            if source := meta.get("wecom_source"):
                sources.append(source)
            size += meta["size"]
            if meta["size"] > hr_roster.MAX_BYTES or size > hr_roster.MAX_TOTAL_BYTES:
                raise bad_request("人事档案单份不超过 10 MB，合计不超过 50 MB。")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != meta["sha256"]:
                raise bad_request("原件已变化，请重新上传")
            files.append((meta["filename"], content))
        args["files"] = files
    else:
        args["text"] = _person_text(message)
    return roster_cards.preview(db, p, task_id=task_id, session_id=session_id, sources=sources, **args)


def _period(message):
    match = re.search(r"(20\d\d)[年./-](1[012]|0?[1-9])(?:月|\b)", message)
    return {"period": f"{match[1]}-{int(match[2]):02}"} if match else {}


def destination(message, filename):
    """只接受明确的目标，不把普通的附件分析转成写操作。"""
    if _READ_ONLY.search(message) or not _SUBMIT.search(message):
        return None
    label = message + " " + filename
    if "知识库" in message:
        return "kb.upload", {}
    if "考勤" in label:
        return "hr.import_attendance", _period(label)
    if re.search(r"银行流水|银行对账单|网银流水", label):
        return "flows.import_flow", {}
    if re.search(r"记账凭证|柠檬云凭证|财务凭证", label):
        return "finance_data.upload", _period(label)
    if re.search("纳税申报|税务申报", label):
        return "finance_data.tax_upload", _period(label)
    if re.search("招标文件|投标文件|投标材料|标书助手", label):
        kind = "tender" if "招标文件" in label else "bid" if "投标文件" in label else "material"
        return "tender.upload", {"doc_type": kind}
    if _REGISTRY.search(label) and not re.search("运营项目|重点项目|项目反馈", label):
        return "imports.upload", {"intelligent": True, "ledger_only": True, "purpose": message[:255]}
    return None


def _intake(runner, p, request, message):
    from app.services import intake_agent
    targets = [key for key, name in _KINDS.items() if name in message]
    if any(not intake_agent.chat_ledger_allowed(p, k) for k in targets):
        raise forbidden("当前账号没有目标台账的写入权限，未导入或转交资料")
    if not targets and not any(intake_agent.chat_ledger_allowed(p, k) for k in _KINDS):
        raise forbidden("当前账号没有对应台账的写入权限")
    first = runner.execute("imports.upload", request)
    batch_id = first["data"]["id"]
    with SessionLocal() as db:
        from app.services import import_service
        b = import_service._get(db, p, batch_id)
        plan = (b.suggestion or {}).get("agent_plan") or {}
        if b.status != "pending" or plan.get("state") != "draft":
            raise bad_request("资料已接收，尚未形成可确认的业务清单，请检查列名或补充目标模块。")
        for step in plan.get("steps", []):
            target = step.get("target")
            if (step["kind"] != "ledger" or not intake_agent.chat_ledger_allowed(p, target)
                    or (targets and target not in targets)):
                raise forbidden("清单包含未指定或当前无权写入的去向，尚未提交。请核对资料导入清单。")
        totals = [s.get("stats", {}) for s in plan.get("steps", [])]
        if not any(s.get("importable") for s in totals):
            reasons = "；".join(plan.get("warnings", [])[:3]) or plan.get("summary") or "请核对重复记录与必填字段"
            raise bad_request(f"没有可写入的新记录。{reasons}")
    return runner.execute("imports.decision", {"path": {"batch_id": batch_id},
            "body": {"approve": True, "version": plan["version"]}})


def prepare(tools, p, message, files):
    from app.services import xiaoju_business as business
    if not files:
        match = _TICKET.search(message)
        if not match or _READ_ONLY.search(message) or "怎么" in message[:match.start()]:
            return None
        details = match[1].strip()
        if not details or len(details) > 2000 or "然后" in details or "并通知" in details:
            return None
        tools.business.execute("service.register", {"body": {"text": details}})
        return "awaiting_confirmation", "请核对工单内容"
    tasks = [(f, destination(message, f["filename"])) for f in files]
    if not any(dest for f, dest in tasks):
        return None
    if any(dest is None for f, dest in tasks):
        return "waiting_input", "部分文件的去向不明确，请分组选择文件并指定业务模块。"
    for f, (op, body) in tasks:
        business.current_operation(op, p.id)
    failed = []
    for index, (f, (op, body)) in enumerate(tasks):
        runner = business.BusinessExecutor(p.id, tools.task_id, tools.workflow_id, message, confirm_writes=True)
        request = {"files": {"file": f["id"]}, "body": body}
        try:
            if op == "imports.upload":
                _intake(runner, p, request, message)
            else:
                runner.execute(op, request)
        except BizError as exc:
            failed.append(f"第 {index + 1} 份：{exc.message}")
        tools.business.results.extend(runner.results)
        tools.business.actions.extend(runner.actions)
    if failed:
        tools.business_errors.append({"message": "；".join(failed), "status": "failed"})
    if tools.business.actions:
        return "awaiting_confirmation", "请逐份核对后确认。"
    return "waiting_input", "；".join(failed) or "没有可以提交的变更。"
