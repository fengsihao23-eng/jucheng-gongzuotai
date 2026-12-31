"""经营分析表的设备审批兜底。所有数据仅写入测试库。"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.integration.wecom.live import normalize_contents
from app.models import BizProjectCost, SyncWecomApproval
from app.services import dispatch_service, operating_approvals as oa
from tests.conftest import data, deletion_body
from tests.test_operating import URL, approval, project


def pay(db, code, number, template, amount, *, status=2, day="2026-12-15", label="设备采购", **extra):
    fields = {"所属项目": code, "付款日期": day, "付款金额": str(amount),
              "采购类别" if template == oa.PURCHASE else "费用类型": label, **extra}
    rec = approval(number, template, fields, status)
    return dispatch_service.ingest(db, rec.sp_no, detail=rec)


def read(client, headers, params):
    return data(client.get(URL, params={**params, "details": True}, headers=headers))


def test_candidate_payments_never_stack_on_top_of_project_or_manual_cost(client, login, db):
    finance = login("chenjing")
    code = "OP-EQ-PRIMARY"
    params = project(db, code)
    pay(db, code, "EQ-D1", oa.PURCHASE, 120)
    pay(db, code, "EQ-D2", oa.PAYMENT, 200, label="设备费")
    pay(db, code, "EQ-D3", oa.PAYMENT, 8, label="快递费")
    pay(db, code, "EQ-D4", oa.PAYMENT, 25, day="2026-11-28")
    base = read(client, finance, params)
    assert base["total"]["equipment"] == "345.00"
    assert base["total"]["profit"] == "-353.00"
    db.add(BizProjectCost(project_code=code, cost_date=date(2026, 12, 1), amount=150, cost_type="采购"))
    db.commit()
    after = read(client, finance, params)
    assert after["rows"][11]["equipment"] == "150.00"
    assert after["rows"][10]["equipment"] == "25.00"
    assert after["total"]["profit"] == "-183.00"
    assert after["equipment_fallback"] == {"amount": "25.00", "count": 1, "skipped": 2}
    assert len(after["withheld_equipment"]) == 2
    assert after["counts"] == {"费用支付申请": 2, "项目成本": 1}
    data(client.post(URL + "/entries", params=params, headers=finance,
                     json={"date": "2026-11-03", "metric": "equipment", "amount": "30.04"}))
    manual = read(client, finance, params)
    assert manual["total"]["equipment"] == "180.04" and manual["equipment_fallback"]["count"] == 0
    assert manual["total"] == read(client, finance, params)["total"]
    # 移除原始成本不能让同月审批自动顶回。
    source = next(e for e in manual["entries"] if e["source"] == "项目成本")
    data(client.request("DELETE", URL + "/entries/" + source["key"], headers=finance, params=params, json=deletion_body()))
    assert read(client, finance, params)["rows"][11]["equipment"] == "0.00"


def test_approval_detail_and_cross_template_identity(client, login, db):
    finance = login("chenjing")
    code = "OP-EQ-DETAIL"
    params = project(db, code)
    pay(db, code, "EQ-P1", oa.PURCHASE, 100, 对方账户名称="示例单位")
    for _ in range(2):
        pay(db, code, "EQ-F1", oa.PAYMENT, 100, **{" 收款人全称": "示例单位 "})
    pay(db, code, "EQ-F2", oa.PAYMENT, 100, 收款人全称="另一单位")
    pay(db, code, "EQ-P2", oa.PURCHASE, 40)
    pay(db, code, "EQ-F3", oa.PAYMENT, 40, day="2026-12-16", 关联申请单="EQ-P2")
    pay(db, code, "EQ-F4", oa.PAYMENT, "999", 费用明细=[
        {"费用类型": "设备成本", "金额": "12.13"}, {"费用类型": "设备费", "金额": "12.13"},
        {"费用类型": "快递费", "金额": "4.01"}])
    result = read(client, finance, params)
    assert result["total"]["equipment"] == "264.26" and result["total"]["courier"] == "4.01"
    assert result["total"]["profit"] == "-268.27"
    assert result["equipment_fallback"]["count"] == 5
    assert {r["note"].split()[0] for r in result["withheld_equipment"]} == {"EQ-F1", "EQ-F3"}
    assert all("收款人" not in str(e) for e in result["entries"])
    pay(db, code, "EQ-P1", oa.PURCHASE, 100, status=4, 对方账户名称="示例单位")
    changed = read(client, finance, params)
    assert changed["total"]["equipment"] == "264.26"
    assert len(changed["withheld_equipment"]) == 1
    assert normalize_contents([{"title": [{"text": "关联申请单"}], "control": "RelatedApproval",
                                "value": {"related_approval": [{"sp_no": "EQ-P2"}]}}]) == {"关联申请单": "EQ-P2"}


def test_only_approved_non_admin_equipment_costs(client, login, db):
    code = "OP-EQ-GUARD"
    params = project(db, code)
    finance = login("chenjing")
    for status in [1, 3, 4]:
        pay(db, code, f"EQ-G{status}", oa.PAYMENT, 20, status=status)
    pay(db, code, "EQ-ADM", oa.PAYMENT, 80, 费用支付类型="行政费用支付")
    pay(db, code, "EQ-ADMIN", oa.PURCHASE, 80, 采购付款类型="行政采购支付")
    pay(db, code, "EQ-BAD", oa.PURCHASE, 100)
    db.scalar(select(SyncWecomApproval).where(SyncWecomApproval.sp_no == "EQ-BAD")).dispatch_status = 2
    db.commit()
    pay(db, code, "EQ-PERSONAL", "个人报销", 44)
    pay(db, code, "EQ-OTHER", oa.PAYMENT, 10, label="其他", 付款事由="设备安装服务")
    pay(db, code, "EQ-EXP", oa.PAYMENT, 15, label="项目费用（配件/耗材零星采购、杂费）")
    pay(db, "OP-EQ-OTHER", "EQ-OTHERPROJECT", oa.PAYMENT, 45)
    old = approval("EQ-BEFORE", oa.PURCHASE, {"所属项目": code, "付款金额": "150", "采购类别": "设备"},
                   submitted=oa.START - timedelta(days=1))
    dispatch_service.ingest(db, old.sp_no, detail=old)
    result = read(client, finance, params)
    assert result["total"]["equipment"] == "0.00"
    assert result["total"]["project_expense"] == "25.00"
    assert result["review"]["pending"] == 1


@pytest.mark.parametrize("already_counted", [True, False])
def test_manual_review_before_or_after_fallback(client, login, db, already_counted):
    code = "OP-EQ-REVIEW-" + str(int(already_counted))
    params = project(db, code)
    finance = login("chenjing")
    if already_counted:
        pay(db, code, code + "-ORIG", oa.PURCHASE, "87.37")
    current = read(client, finance, params)
    def save(report, value):
        m = report["reconciliation"][11]
        data(client.post(URL + "/reconcile", params=params, headers=finance, json={
            "month": 12, "revision": m["revision"], "source_hash": m["source_hash"],
            "amounts": {"equipment": value}, "note": "对照设备支出"}))
    save(current, "95.36")
    pay(db, code, code + "-NEW", oa.PAYMENT, "95.36")
    verified = read(client, finance, params)
    assert verified["total"]["equipment"] == "95.36"
    assert verified["equipment_fallback"]["skipped"] == 1
    assert verified["equipment_fallback"]["count"] == int(already_counted)
    save(verified, None)
    assert read(client, finance, params)["total"]["equipment"] == ("182.73" if already_counted else "95.36")


def test_manual_assignment_obeys_month_priority_and_can_be_released(client, login, db):
    code = "OP-EQ-ASSIGN"
    params = project(db, code)
    user = login("admin")
    pay(db, "", "EQ-UNMATCHED", oa.PAYMENT, 20, label="")
    db.add(BizProjectCost(project_code=code, amount=Decimal("35"), cost_type="设备", cost_date=date(2026,12,1)))
    db.commit()
    initial = read(client, user, params)
    item = next(x for x in initial["unmatched"] if x["note"].startswith("EQ-UNMATCHED "))
    assert "equipment" in item["choices"]
    endpoint = URL + "/entries/" + item["key"] + "/assign"
    data(client.post(endpoint, params={**params, "metric": "equipment"}, headers=user))
    assigned = read(client, user, params)
    assert assigned["total"]["equipment"] == "35.00"
    [skipped] = assigned["withheld_equipment"]
    assert skipped["kind"] == "assignment"
    data(client.request("DELETE", URL + "/entries/" + skipped["key"], params=params, headers=user, json=deletion_body()))
    assert not read(client, user, params)["withheld_equipment"]


def test_linked_payment_booked_elsewhere_is_not_added_again(client, login, db):
    code = "OP-EQ-BOOKED"
    params = project(db, code)
    pay(db, code, "EQ-FEE-ORIG", oa.PAYMENT, "336.91", label="施工费", 付款方式="对公转账")
    pay(db, code, "EQ-EQUIP-LINK", oa.PURCHASE, "336.91", 关联申请="EQ-FEE-ORIG")
    result = read(client, login("chenjing"), params)
    assert result["total"]["other_cost"] == "336.91"
    assert result["total"]["equipment"] == "0.00"
    assert result["total"]["profit"] == "-336.91"
    assert "其他支出科目" in result["withheld_equipment"][0]["reason"]
