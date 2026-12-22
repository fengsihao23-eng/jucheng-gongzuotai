"""花名册核对和确认只使用隔离测试库中的合成员工，禁止模型调用。"""
import io
import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from openpyxl import Workbook
from sqlalchemy import func, select

from app.core.deps import build_principal
from app.core.response import BizError
from app.integration import llm
from app.models import HrEmployee, SysDepartment, SysUser, SysUserPermission
from app.services import hr_roster as roster


def _person(db, name, department="RS", *, writer=False, scope="dept"):
    d = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == department))
    u = SysUser(name=name, wecom_userid="test-" + uuid4().hex, department=d, workbench_enabled=True, status=1)
    db.add(u)
    db.flush()
    if writer:
        db.add(SysUserPermission(user_id=u.id, menus=["hr"], buttons=["hr:write"],
                                 data_scope=scope, sections={"hr": ["employees"]}))
        db.flush()
        db.expire(u, ["permission_override"])
    return u


@pytest.fixture
def actor(db, monkeypatch):
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("禁止外发"))
    return build_principal(_person(db, "人事录入人", writer=True))


def _employee(db, u, number):
    emp = HrEmployee(user_id=u.id, employee_no=number, hire_date=date(2023, 4, 5), gender="男",
                     annual_leave_days=Decimal("12.5"), education="本科", leave_reason="原记录")
    db.add(emp)
    db.flush()
    return emp


def _xlsx(book):
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def test_multi_sheet_preview_update_create_and_no_identity_changes(db, actor):
    first, second = _person(db, "甲员工"), _person(db, "乙员工")
    original = _employee(db, first, "JC-X01")
    before = db.scalar(select(func.count(SysUser.id)))
    book = Workbook()
    book.active.title = "说明"
    book.active.append(["请按部门归集"])
    tab = book.create_sheet("在职员工")
    tab.append(["2026 年档案完善"])
    tab.append(["员工姓名", "员工编号", "最高学历", "性别", "身份证号码", "电话"])
    tab.append([first.name, original.employee_no, "硕士", None, "不应返回证件", "不应返回电话"])
    tab = book.create_sheet("补录")
    tab.append(["企微账号", "工号", "入职时间", "劳动合同到期日", "员工类型", "年假天数"])
    tab.append([second.wecom_userid, 42, date(2026, 1, 1), "2029年2月28日", "试用期", "0.5 天"])
    tab["B2"].number_format = "00000"
    result = roster.plan(db, actor, filename="登记表.XLSX", data=_xlsx(book))
    assert result["create_count"] == result["update_count"] == 1 and not result["errors"]
    assert result["rows"][0]["row"] == 3 and result["rows"][1]["sheet"] == "补录"
    assert result["rows"][0]["changes"] == [{"field": "education", "label": "学历", "before": "本科", "after": "硕士"}]
    assert set(result["skipped_fields"]) == {"身份证号码", "电话"}
    assert "不应返回" not in json.dumps(result, ensure_ascii=False)
    assert original.education == "本科" and result["warnings"]
    applied = roster.apply(db, actor, result)
    assert applied["employee_nos"] == ["JC-X01", "00042"] and applied["employee_ids"][0] == original.id
    assert original.education == "硕士" and original.hire_date == date(2023, 4, 5)
    assert original.gender == "男" and original.leave_reason == "原记录" and original.annual_leave_days == Decimal("12.5")
    added = db.get(HrEmployee, applied["employee_ids"][1])
    assert added.user_id == second.id and added.employ_type == "试用" and added.annual_leave_days == Decimal(".50")
    assert added.contract_end_date == date(2029, 2, 28)
    assert db.scalar(select(func.count(SysUser.id))) == before and second.workbench_enabled
    assert not second.roles and not second.permission_override
    repeated = roster.plan(db, actor, records=result["rows"])
    assert repeated["unchanged_count"] == 2
    with pytest.raises(BizError) as changed:
        roster.apply(db, actor, result)
    assert changed.value.http_status == 409


def test_text_csv_edit_and_no_new_login(db, actor):
    employee = _person(db, "全名测试")
    text = f"姓名：{employee.name}，工号：MAN001；入职日期：2026/2/1\n性别：女，最高学历：本科，银行卡号：不要保存"
    preview = roster.plan(db, actor, text=text)
    row = preview["rows"][0]
    assert row["action"] == "create" and row["matched_userid"] == employee.wecom_userid
    assert row["hire_date"] == "2026-02-01" and row["annual_leave_days"] == "5"
    assert "不要保存" not in json.dumps(preview, ensure_ascii=False)
    row["education"] = "硕士"
    with pytest.raises(BizError):
        roster.apply(db, actor, preview)
    revised = roster.plan(db, actor, records=[row])
    res = roster.apply(db, actor, revised)
    saved = db.get(HrEmployee, res["employee_ids"][0])
    assert saved.education == "硕士"
    csv = "2026 年更新\n工号,年休假天数,试用期截止日期\nMAN001,0,20260328".encode("gb18030")
    update = roster.plan(db, actor, filename="补充.csv", data=csv)
    assert update["update_count"] == 1
    roster.apply(db, actor, update)
    assert saved.annual_leave_days == 0 and saved.probation_end_date == date(2026, 3, 28)


def test_mismatches_missing_required_fields_and_duplicates(db, actor):
    x = _person(db, "同名甲")
    y = _person(db, "同名甲")
    old = _employee(db, x, "TEST-X")
    assert roster.plan(db, actor, text="姓名：同名甲，学历：大专")["error_count"] == 1
    assert roster.plan(db, actor, text="姓名：同名甲，工号：TEST-X，学历：大专")["update_count"] == 1
    incomplete = roster.plan(db, actor, records=[{"userid": y.wecom_userid}])
    assert "工号" in str(incomplete["errors"]) and "入职日期" in str(incomplete["errors"])
    mismatch = roster.plan(db, actor, records=[{"userid": y.wecom_userid, "employee_no": old.employee_no}])
    assert mismatch["errors"] and not mismatch["rows"][0]["matched_userid"]
    dup = roster.plan(db, actor, records=[{"employee_no": old.employee_no, "education": "博士"},
                                        {"userid": x.wecom_userid, "gender": "女"}])
    assert dup["error_count"] == 2
    with pytest.raises(BizError):
        roster.apply(db, actor, dup)
    assert old.education == "本科"


def test_department_unknown_and_cross_scope_are_indistinguishable(db, actor):
    far = _person(db, "异部门同事", "CW")
    old = _employee(db, far, "TEST-OTHER")
    for key, actual in (("userid", far.wecom_userid), ("name", far.name), ("employee_no", old.employee_no)):
        rows = [{key: actual, "gender": "女"}, {key: "无匹配对象", "gender": "女"}]
        result = roster.plan(db, actor, records=rows)
        records = result["rows"]
        assert records[0]["errors"] == records[1]["errors"] and records[0]["errors"]
        assert not records[0]["matched_userid"] and not records[0]["changes"]
    self_only = build_principal(_person(db, "仅自己", writer=True, scope="self"))
    assert roster.plan(db, self_only, text="姓名：仅自己，工号：SELF，入职日期：20250601")["create_count"] == 1
    assert roster.plan(db, self_only, text="姓名：人事录入人，工号：OTHER，入职日期：20250601")["error_count"] == 1
    company = build_principal(_person(db, "全公司", writer=True, scope="all"))
    assert roster.plan(db, company, text="姓名：异部门同事，性别：女")["update_count"] == 1


@pytest.mark.parametrize("field,value", [("hire_date", "2026-02-30"), ("annual_leave_days", "-1"),
                                          ("contract_end_date", "2021-01-01"), ("角色", "测试角色"),
                                          ("workbench_enabled", True), ("status", 1), ("user_id", 12)])
def test_invalid_or_control_fields_never_written(db, actor, field, value):
    x = _person(db, "测试员工")
    old = _employee(db, x, "CONTROL-X")
    result = roster.plan(db, actor, records=[{"employee_no": old.employee_no, "gender": "女", field: value}])
    assert result["error_count"] == 1 and result["rows"][0]["errors"]
    with pytest.raises(BizError):
        roster.apply(db, actor, result)
    assert old.gender == "男"


def test_stale_employee_and_actor_scope_rechecked(db, actor):
    x = _person(db, "档案回读")
    old = _employee(db, x, "MOD-Y")
    preview = roster.plan(db, actor, text="工号：MOD-Y，学历：博士")
    old.leave_reason = "并发更改"
    db.flush()
    with pytest.raises(BizError) as stale:
        roster.apply(db, actor, preview)
    assert stale.value.http_status == 409 and old.education == "本科"
    current = roster.plan(db, actor, records=preview["rows"])
    db.get(SysUserPermission, actor.id).buttons = []
    db.flush()
    with pytest.raises(BizError) as denied:
        roster.apply(db, actor, current)
    assert denied.value.http_status == 403 and old.education == "本科"


def test_permissions_and_file_errors(db, actor):
    plain = build_principal(_person(db, "无权录入"))
    with pytest.raises(BizError):
        roster.plan(db, plain, text="工号：xyz，学历：博士")
    for params in ({"filename": "a.xls", "data": b"invalid"}, {"filename": "a.xlsx", "data": b"broken"},
                   {"filename": "a.csv", "data": b"foo,bar\n1,2"}, {"text": "随便写一些无结构的正文"}):
        with pytest.raises(BizError):
            roster.plan(db, actor, **params)
    actor.sections = {"hr": ["attendance"]}
    with pytest.raises(BizError):
        roster.plan(db, actor, filename="a.xlsx", data=b"broken")


def test_multi_file_cross_sheet_duplicate_conflict_and_scope(db, actor):
    allowed = _person(db, "员工甲")
    outsider = _person(db, "员工外", "CW")
    old = _employee(db, allowed, "JC-TEST-1")
    _employee(db, outsider, "JC-OTHER")
    book = Workbook()
    book.active.title = "第一组"
    book.active.append(["姓名", "最高学历"])
    book.active.append([allowed.name, "硕士"])
    files = [("员工A.xlsx", _xlsx(book)), ("员工B.csv", "工号,学历\nJC-TEST-1,博士\nJC-OTHER,本科".encode())]
    preview = roster.plan(db, actor, files=files)
    assert preview["error_count"] == 3 and preview["total"] == 3
    assert all("重复" in str(r["errors"]) for r in preview["rows"][:2])
    assert preview["rows"][0]["sheet"].endswith("员工A.xlsx / 第一组")
    assert preview["rows"][1]["sheet"].endswith("员工B.csv / CSV")
    assert not preview["rows"][2]["matched_name"]
    with pytest.raises(BizError):
        roster.apply(db, actor, preview)
    assert old.education == "本科"
    other = _person(db, "补档乙")
    files[1] = ("员工B.csv", "姓名,工号,入职日期\n补档乙,JC-TEST-2,2026-01-05".encode())
    result = roster.apply(db, actor, roster.plan(db, actor, files=files))
    assert old.education == "硕士" and result["create_count"] == result["update_count"] == 1
    assert db.get(HrEmployee, result["employee_ids"][-1]).user_id == other.id


def test_multi_file_limits_are_combined(db, actor, monkeypatch):
    a = ("A.csv", "姓名,学历\n张三,本科\n李四,本科\n".encode())
    with pytest.raises(BizError, match="20"):
        roster.plan(db, actor, files=[a] * 21)
    monkeypatch.setattr(roster, "MAX_TOTAL_BYTES", len(a[1]) + 1)
    with pytest.raises(BizError, match="50 MB"):
        roster.plan(db, actor, files=[a, a])
    monkeypatch.setattr(roster, "MAX_TOTAL_BYTES", len(a[1]) * 2)
    monkeypatch.setattr(roster, "MAX_ROWS", 3)
    with pytest.raises(BizError, match="最多录入"):
        roster.plan(db, actor, files=[a, a])
    with pytest.raises(BizError):
        roster.plan(db, actor, files=[a], text="姓名：张三")


def test_atomic_write_rolls_back_unrelated_updates_on_number_conflict(db, actor):
    # 工号唯一约束覆盖全公司，但预览不读取不可见的员工档案。
    inside = _person(db, "已建档同事")
    changed = _employee(db, inside, "INTERNAL")
    outside = _person(db, "异部门员工", "CP")
    _employee(db, outside, "OTHERNUM")
    new = _person(db, "待建档同事")
    preview = roster.plan(db, actor, records=[{"name": inside.name, "education": "博士"},
                                             {"name": new.name, "employee_no": "OTHERNUM", "hire_date": "20261222"}])
    assert outside.name not in str(preview)
    with pytest.raises(BizError) as exc:
        roster.apply(db, actor, preview)
    assert exc.value.http_status == 409 and outside.name not in str(exc.value)
    db.refresh(changed)
    assert changed.education == "本科"
    assert not db.scalar(select(HrEmployee.id).where(HrEmployee.user_id == new.id))


def test_transfer_and_duplicate_name_since_preview_require_new_confirmation(db, actor):
    target = _person(db, "复核员工")
    original = _employee(db, target, "CHECK-X")
    preview = roster.plan(db, actor, text="姓名：复核员工，学历：博士")
    _person(db, "复核员工")
    with pytest.raises(BizError):
        roster.apply(db, actor, preview)
    explicit = roster.plan(db, actor, text=f"姓名：复核员工，企微 ID：{target.wecom_userid}，学历：博士")
    assert explicit["update_count"] == 1
    target.department = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == "CW"))
    db.flush()
    with pytest.raises(BizError):
        roster.apply(db, actor, explicit)
    assert original.education == "本科"
