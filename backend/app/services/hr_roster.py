"""人事花名册。只在当前人员范围内核对，确认时重新授权、加锁并重建变更。"""
import csv
import io
import json
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload

from app.core.deps import build_principal
from app.core.response import BizError, bad_request, conflict, forbidden
from app.models import HrEmployee, SysRole, SysUser, SysUserPermission, SysUserRole
from app.services import hr_service

MAX_BYTES = 10 * 1024**2
MAX_FILES = 20
MAX_TOTAL_BYTES = 50 * 1024**2
MAX_ROWS = 1000
FIELDS = {
    "name": "姓名", "userid": "企微ID", "employee_no": "工号", "hire_date": "入职日期",
    "probation_end_date": "试用期结束日期", "contract_start_date": "合同开始日期",
    "contract_end_date": "合同结束日期", "leave_date": "离职日期", "leave_reason": "离职原因",
    "gender": "性别", "education": "学历", "employ_type": "用工类型", "annual_leave_days": "年假天数",
}
_ALIASES = {
    "name": "员工姓名|人员姓名|职工姓名|员工名称|名字|真实姓名",
    "userid": "企微账号|企业微信账号|企业微信ID|企业微信userid|企微用户ID|企微userid|wecom_userid|wecomid",
    "employee_no": "员工编号|员工工号|人员编号|职工编号|员工号|员工编码|员工代码|职工号|雇员编号|统一工号",
    "hire_date": "入职时间|入职日|入司日期|入司时间|参加公司日期|入职年月日|到岗日期|入职",
    "probation_end_date": "试用期截止日期|试用期截止日|试用期到期日|试用期结束|试用期满日期|转正日期|转正时间|预计转正日期",
    "contract_start_date": "合同起始日期|合同开始日|合同生效日期|合同起始日|劳动合同开始日期|劳动合同起始日|合同起",
    "contract_end_date": "合同截止日期|合同终止日期|合同到期日|合同到期日期|合同结束日|劳动合同结束日期|劳动合同到期日|合同止",
    "leave_date": "离职时间|离职日|离司日期|离司时间",
    "leave_reason": "离职事由|离司原因",
    "gender": "员工性别",
    "education": "最高学历|文化程度|学历层次|最终学历",
    "employ_type": "用工性质|员工类型|员工类别|用工形式|聘用类型|雇佣类型|人员类型",
    "annual_leave_days": "年假|年休假|年休假天数|年度年假天数|可休年假天数|年假额度|年假天数(天)|年假(天)",
}
_IDENTITY = {"name", "userid", "employee_no"}
_META = {"action", "sheet", "row", "matched_name", "matched_userid", "changes", "errors", "warnings"}
_PROHIBITED = re.compile(
    r"角色|权限|密码|口令|授权|管理员|工作台|启用账号|禁用账号|登录账号|账号状态|账户状态|"
    r"^(?:user_id|status|roles?|role_codes?|buttons|menus|permissions?|sections|is_admin|data_scope|"
    r"workbench_enabled|all_project_access|all_business_access|password(?:_hash)?|is_deleted|access_token)$", re.I)
_NO_MATCH = "未匹配到可处理的员工，请核对姓名、工号或企微ID"
_TYPES = {"正式": "正式", "正式员工": "正式", "正式工": "正式", "试用": "试用", "试用期": "试用",
          "试用员工": "试用", "实习": "实习", "实习生": "实习", "外包": "外包", "外包员工": "外包"}


def require(p):
    hr_service.require_access(p, "employees", button="hr:write")
    if p.user.is_deleted or p.user.status != 1:
        raise forbidden("账号不可用")
    return p


def _key(value):
    return re.sub(r"[\s*：:]", "", unicodedata.normalize("NFKC", str(value))).lower().removesuffix("(必填)")


_KEYS = {_key(label): field for field in FIELDS
         for label in (field, FIELDS[field], *_ALIASES[field].split("|"))}


def _display(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value).strip()


def _normalize(field, value):
    text = _display(value)
    if not text:
        return ""
    if len(text) > 256 or "\x00" in text:
        raise ValueError("长度过长或含无效字符")
    normalized = unicodedata.normalize("NFKC", text)
    if field.endswith("_date"):
        raw = re.sub(r"(?:T| )00:00:00$", "", normalized).rstrip("日")
        match = re.fullmatch(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", raw) or re.fullmatch(
            r"(\d{4})(\d\d)(\d\d)", raw)
        if match:
            try:
                return date(*map(int, match.groups())).isoformat()
            except ValueError:
                pass
        raise ValueError("请填写完整有效的年月日")
    if field == "gender":
        gender = {"男": "男", "女": "女", "m": "男", "f": "女", "男性": "男", "女性": "女"}.get(normalized.lower())
        if not gender:
            raise ValueError("请填写男或女")
        return gender
    if field == "employ_type":
        if normalized not in _TYPES:
            raise ValueError("请填写正式、试用、实习或外包")
        return _TYPES[normalized]
    if field == "annual_leave_days":
        raw = normalized.removesuffix("天").strip()
        if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", raw) or Decimal(raw) > 366:
            raise ValueError("请填写 0 到 366 之间的天数，最多两位小数")
        return _display(Decimal(raw))
    limit = {"name": 64, "userid": 64, "employee_no": 16, "education": 16, "leave_reason": 128}[field]
    if len(text) > limit:
        raise ValueError(f"最多 {limit} 字")
    return text


def _record(pairs, sheet, row, skipped):
    result = {k: "" for k in FIELDS}
    errors = []
    for label, value in pairs:
        key = _key(label)
        field = _KEYS.get(key)
        if not field:
            if label and label not in _META:
                # 只列出忽略的列名，个人证件、联系方式等列的内容不进入草稿。
                skipped.add(str(label).strip()[:36] if not re.search(r"\d{6}", str(label)) else "未识别列")
                if _PROHIBITED.search(key) and _display(value):
                    errors.append("请移除账号或权限设置字段，仅允许录入人事档案")
            continue
        if value is None or value == "":
            continue
        if isinstance(value, (dict, list, bool)):
            errors.append(f"{FIELDS[field]}须为单个有效值，公式请先粘贴为值")
            continue
        try:
            text = _normalize(field, value)
        except ValueError as exc:
            errors.append(f"{FIELDS[field]}{exc}")
            text = _display(value)[:256].replace("\0", "")
        if result[field] and text and result[field] != text:
            errors.append(f"{FIELDS[field]}重复且内容冲突")
        if text:
            result[field] = text
    result.update(row=row, sheet=sheet, errors=list(dict.fromkeys(errors)), warnings=[], changes=[],
                  matched_name="", matched_userid="", action="error")
    return result


def _text_fields(text):
    # 每项必须有明确标签，避免把一段叙述错误拆成人事字段。
    line = re.sub(r"[\s,，;；。]+$", "", text.strip())
    line = re.sub(r"(企微|企业微信)\s+(id|userid)", r"\1\2", line, flags=re.I)
    parts = re.split(r"[\n\r,，;；]+|\s+(?=[^\s:：=,，;；]{1,24}\s*[:：=])", line)
    for part in parts:
        part = part.strip()
        if not part:
            continue
        pieces = re.split(r"\s*[:：=]\s*|\s+", part, maxsplit=1)
        if len(pieces) < 2:
            raise bad_request("请输入带字段名的单人资料，如“姓名：张三，工号：JC001，入职日期：2026-01-01”")
        yield pieces[0], pieces[1]


def _excel_rows(sheet):
    # 导出的文件可能没有有效 dimension。读取实际行列，并拒绝将公式当作原始人事数据。
    sheet.reset_dimensions()
    for cells in sheet.iter_rows():
        row = []
        for cell in cells:
            value = cell.value
            if cell.data_type in ("e", "f"):
                value = False
            elif isinstance(value, int) and not isinstance(value, bool) and re.fullmatch(r"0{2,16}", cell.number_format or ""):
                value = str(value).zfill(len(cell.number_format))
            row.append(value)
        yield row


def _read_file(filename, data, skipped, warnings, *, prefix="", remaining=MAX_ROWS):
    from openpyxl import load_workbook
    from openpyxl.utils.datetime import from_excel

    rows = []
    ext = Path(filename).suffix.lower()
    if ext not in {".csv", ".xlsx"} or not isinstance(data, bytes) or not data or len(data) > MAX_BYTES:
        raise bad_request("请上传 10 MB 以内的非空 XLSX 或 CSV 文件")

    def consume(sheet, grid, epoch=None):
        sheet = prefix + sheet
        header = None
        for number, row in enumerate(grid, 1):
            if number > 5000 or len(row) > 256:
                raise bad_request("工作表空白行或列过多，请删除无关行列后重试")
            if header is None:
                names = {_KEYS.get(_key(v)) for v in row}
                if not names.intersection(_IDENTITY) or len(names - {None}) < 2:
                    if number >= 60:
                        break
                    continue
                header = [_display(h) for h in row]
                continue
            if not any(_display(v) for v in row):
                continue
            if len(row) > len(header) and any(_display(v) for v in row[len(header):]):
                skipped.add("无表头列")
            pairs = []
            for label, value in zip(header, row):
                field = _KEYS.get(_key(label))
                if epoch and field and field.endswith("_date") and type(value) in (int, float) and 1 <= value <= 80000:
                    value = from_excel(value, epoch)
                if not label and _display(value):
                    skipped.add("无表头列")
                pairs.append((label, value))
            if len(rows) >= remaining:
                raise bad_request(f"一次最多录入 {MAX_ROWS} 条，请分批处理")
            rows.append(_record(pairs, sheet, number, skipped))
        if header is None:
            warnings.append(f"已跳过工作表《{sheet}》，未识别到员工表头")

    try:
        if ext == ".csv":
            if data.startswith((b"\xff\xfe", b"\xfe\xff")):
                content = data.decode("utf-16")
            else:
                try:
                    content = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    content = data.decode("gb18030")
            delimiter = max((",", "\t", ";"), key=lambda c: content[:4096].count(c))
            consume("CSV", csv.reader(io.StringIO(content, newline=""), delimiter=delimiter, strict=True))
        else:
            with ZipFile(io.BytesIO(data)) as book:
                if len(book.infolist()) > 5000 or sum(x.file_size for x in book.infolist()) > 80 * 1024**2:
                    raise bad_request("表格解压后超过处理上限，请分批上传")
            xlsx = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
            try:
                for sheet in xlsx.worksheets:
                    if sheet.sheet_state != "visible":
                        warnings.append(f"已跳过隐藏工作表《{prefix}{sheet.title}》")
                        continue
                    consume(sheet.title, _excel_rows(sheet), xlsx.epoch)
            finally:
                xlsx.close()
    except BizError:
        raise
    except Exception:
        raise bad_request("文件无法解析，请检查文件格式、编码、加密状态或是否损坏") from None
    if not rows:
        raise bad_request("未发现员工记录，请检查表头是否包含姓名、企微ID或工号，以及其他人事字段")
    return rows


def _inputs(*, filename="", data=None, text="", records=None, files=None):
    if sum([data is not None, bool((text or "").strip()), records is not None, files is not None]) != 1:
        raise bad_request("请选择一种录入方式，上传表格、输入单人文字或提交编辑后的记录")
    skipped, warnings = set(), []
    if files is not None:
        if not isinstance(files, (list, tuple)) or not 1 <= len(files) <= MAX_FILES:
            raise bad_request(f"一次请选择 1 至 {MAX_FILES} 份文件")
        if any(not isinstance(f, (tuple, list)) or len(f) != 2 or not isinstance(f[0], str)
               or not isinstance(f[1], bytes) for f in files):
            raise bad_request("文件格式不正确，请重新上传")
        if sum(len(f[1]) for f in files) > MAX_TOTAL_BYTES:
            raise bad_request("选择的文件合计不能超过 50 MB")
        rows = []
        for index, (file, payload) in enumerate(files, 1):
            file = Path(file.replace(chr(92), "/")).name
            prefix = f"{index} · {file} / " if len(files) > 1 else ""
            try:
                rows.extend(_read_file(file, payload, skipped, warnings,
                                       prefix=prefix, remaining=MAX_ROWS - len(rows)))
            except BizError as exc:
                raise bad_request(f"第 {index} 份文件《{file}》{exc.message}") from None
    elif data is not None:
        rows = _read_file(filename, data, skipped, warnings)
    elif records is not None:
        if not isinstance(records, list) or not 1 <= len(records) <= MAX_ROWS:
            raise bad_request(f"请提供 1 至 {MAX_ROWS} 条人事记录")
        rows = []
        for number, record in enumerate(records, 1):
            if not isinstance(record, dict) or len(record) > 256:
                raise bad_request("人事记录须为字段和值组成的对象")
            rows.append(_record(record.items(), "人工核对", number, skipped))
    else:
        if len(text) > 16000:
            raise bad_request("文字录入仅限单人，请缩短内容或上传表格")
        rows = [_record(_text_fields(text), "文字录入", 1, skipped)]
    if skipped:
        warnings.append("已跳过不属于花名册的字段，仅处理支持的人事信息")
    return rows, sorted(skipped), warnings


def _directory(db, p, rows, lock):
    names = {r["name"] for r in rows if r["name"]}
    accounts = {r["userid"].lower() for r in rows if r["userid"]}
    numbers = {r["employee_no"].lower() for r in rows if r["employee_no"]}
    visible = hr_service.visible_user_ids(p)
    matches = select(HrEmployee.user_id).where(HrEmployee.user_id.in_(visible),
                                               func.lower(HrEmployee.employee_no).in_(numbers))
    query = select(SysUser.id, SysUser.name, SysUser.wecom_userid, SysUser.department_id, SysUser.status).where(
        SysUser.id.in_(visible), or_(SysUser.id.in_(matches), SysUser.name.in_(names),
                                     func.lower(SysUser.wecom_userid).in_(accounts))).order_by(SysUser.id)
    users = {u.id: u for u in db.execute(query.with_for_update() if lock else query)}
    employees = (select(HrEmployee).options(lazyload(HrEmployee.user))
                 .where(HrEmployee.user_id.in_(users)).order_by(HrEmployee.user_id).execution_options(populate_existing=True))
    existing = {e.user_id: e for e in db.scalars(employees.with_for_update() if lock else employees)}
    by = {k: defaultdict(set) for k in _IDENTITY}
    for uid, u in users.items():
        by["name"][u.name].add(uid)
        by["userid"][u.wecom_userid.lower()].add(uid)
        if uid in existing:
            by["employee_no"][existing[uid].employee_no.lower()].add(uid)
    return users, existing, by


def _match(row, by, existing):
    name, userid, no = row["name"], row["userid"].lower(), row["employee_no"].lower()
    candidates = []
    if userid:
        candidates.append(by["userid"][userid])
    if name:
        candidates.append(by["name"][name])
    if no and by["employee_no"][no]:
        candidates.append(by["employee_no"][no])
    ids = set.intersection(*candidates) if candidates else set()
    if len(ids) != 1:
        row["errors"].append("存在同名或重复标识，请补充准确的企微ID或工号" if len(ids) > 1 else _NO_MATCH)
        return None
    uid = next(iter(ids))
    if no and uid in existing and existing[uid].employee_no.lower() != no:
        row["errors"].append(_NO_MATCH)
        return None
    return uid


def _changes(row, old):
    if not old:
        for key in ("employee_no", "hire_date"):
            if not row[key]:
                row["errors"].append(f"新建档案须填写{FIELDS[key]}")
        for key, default in (("employ_type", "正式"), ("annual_leave_days", "5")):
            if not row[key]:
                row[key] = default
                row["warnings"].append(f"未填写{FIELDS[key]}，将使用默认值 {default}")
    if row["errors"]:
        return
    dates = {}
    for key, label in FIELDS.items():
        if key in ("name", "userid") or (key == "employee_no" and old):
            continue
        before = _display(getattr(old, key, None))
        after = row[key]
        if after and after != before:
            row["changes"].append({"field": key, "label": label, "before": before, "after": after})
        if key.endswith("_date"):
            dates[key] = after or before
    for first, last in (("hire_date", "probation_end_date"), ("hire_date", "leave_date"),
                        ("hire_date", "contract_end_date"), ("contract_start_date", "contract_end_date")):
        if (row[first] or row[last]) and dates[first] and dates[last] and dates[first] > dates[last]:
            row["errors"].append(f"{FIELDS[last]}不能早于{FIELDS[first]}")
    if old and not row["changes"]:
        row["action"] = "unchanged"
        row["warnings"].append("没有需要更新的字段")
    else:
        row["action"] = "update" if old else "create"


def _build(db, p, rows, skipped, warnings, *, lock=False):
    users, existing, by = _directory(db, p, rows, lock)
    targets, codes = defaultdict(list), defaultdict(list)
    signatures, errors = [], []
    for row in rows:
        uid = _match(row, by, existing)
        if row["employee_no"]:
            codes[row["employee_no"].lower()].append(row)
        if uid is None:
            continue
        targets[uid].append(row)
        user, old = users[uid], existing.get(uid)
        row["matched_name"], row["matched_userid"] = user.name, user.wecom_userid
        _changes(row, old)
        version = [old.id, old.updated_at.isoformat(), *(_display(getattr(old, k)) for k in FIELDS
                                                       if k not in ("name", "userid"))] if old else None
        signatures.append([list(user), version, [row[k] for k in FIELDS]])
    for groups, msg in ((targets, "同一员工在本批次重复出现，请合并后再提交"), (codes, "本批次工号重复")):
        for repeated in groups.values():
            if len(repeated) > 1:
                for row in repeated:
                    row["errors"].append(msg)
    for row in rows:
        if row["errors"]:
            row["action"], row["changes"] = "error", []
            errors.append(f"{row['sheet']}第 {row['row']} 行，" + "，".join(row["errors"]))
    payload = [p.id, p.user.department_id, p.data_scope, signatures]
    revision = sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    summary = {action + "_count": sum(row["action"] == action for row in rows)
               for action in ("create", "update", "unchanged", "error")}
    if len(errors) > 3:
        errors = [f"有 {len(errors)} 行需要修正，请逐行查看错误原因"]
    result = {"rows": rows, "total": len(rows), "errors": errors, "warnings": warnings,
              "skipped_fields": skipped, "revision": revision, **summary}
    return result, targets, existing


def plan(db, p, *, filename="", data=None, text="", records=None, files=None) -> dict:
    """只读核对。没有匹配结果或字段有误的行仍返回给录入人修改。"""
    require(p)
    source = _inputs(filename=filename, data=data, text=text, records=records, files=files)
    return _build(db, p, *source)[0]


def _current_actor(db, actor_id):
    # 与档案更新在同一事务内复核授权，阻止并发任务在确认与写入间更换录入人权限。
    if db.get_bind().dialect.name == "postgresql":
        db.scalar(select(func.pg_advisory_xact_lock(func.hashtext("hr_roster_batch"))))
    db.scalar(select(SysUser.id).where(SysUser.id == actor_id).with_for_update())
    db.scalar(select(SysUserPermission.user_id).where(SysUserPermission.user_id == actor_id).with_for_update())
    db.execute(select(SysUserRole.role_id).where(SysUserRole.user_id == actor_id).with_for_update()).all()
    db.execute(select(SysRole.id).join(SysUserRole, SysUserRole.role_id == SysRole.id)
               .where(SysUserRole.user_id == actor_id).with_for_update(read=True, of=SysRole)).all()
    user = db.get(SysUser, actor_id, populate_existing=True)
    if not user:
        raise forbidden("账号不可用")
    return require(build_principal(user))


def _cast(key, value):
    if key.endswith("_date"):
        return date.fromisoformat(value)
    if key == "annual_leave_days":
        return Decimal(value)
    return value


def apply(db, p, plan) -> dict:
    """仅接受用户已确认的预览，由调用方提交事务。绝不直接信任客户端提供的目标、旧值或动作。"""
    require(p)
    if not isinstance(plan, dict) or not plan.get("revision") or not plan.get("rows") or plan.get("errors"):
        raise bad_request("请先完成全表预览并修正错误")
    actor = _current_actor(db, p.id)
    result, targets, existing = _build(db, actor, *_inputs(records=plan["rows"]), lock=True)
    if result["errors"] or result["revision"] != plan["revision"]:
        raise conflict("人员范围、档案或录入内容已变化，请重新预览后确认")
    touched = []
    try:
        with db.begin_nested():
            for uid, (row,) in targets.items():
                if row["action"] == "unchanged":
                    continue
                record = existing.get(uid) or HrEmployee(user_id=uid)
                for change in row["changes"]:
                    key = change["field"]
                    setattr(record, key, _cast(key, change["after"]))
                db.add(record)
                touched.append((record, row["changes"]))
            db.flush()
            ids = [record.id for record, _ in touched]
            verified = {r.id: r for r in db.scalars(select(HrEmployee).options(lazyload(HrEmployee.user)).where(
                HrEmployee.id.in_(ids), HrEmployee.user_id.in_(hr_service.visible_user_ids(actor))
            ).execution_options(populate_existing=True))}
            for record, changes in touched:
                if record.id not in verified or any(
                        _display(getattr(verified[record.id], c["field"])) != c["after"] for c in changes):
                    raise conflict("未能核对保存结果，已取消本批次写入")
    except IntegrityError:
        raise conflict("工号或档案已发生冲突，请重新核对员工资料") from None
    return {"create_count": result["create_count"], "update_count": result["update_count"],
            "unchanged_count": result["unchanged_count"], "employee_ids": ids,
            "employee_nos": [r.employee_no for r, _ in touched]}
