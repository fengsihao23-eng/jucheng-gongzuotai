from datetime import date, timedelta
from decimal import Decimal as D
from io import BytesIO

from openpyxl import load_workbook
import pytest
from sqlalchemy import delete, select

from app.integration.wecom.base import ApprovalDto
from app.integration.wecom.mock import put_approval
from app.models import (BizContract, BizExpenseReport, BizPayment, BizProject, BizProjectCost, FinLedgerEntry,
                        FinLedgerImport, FinOperatingAmount, FinSalesInvoice, OpsDailyReceipt, OpsProject,
                        SyncWecomApproval, SysUser)
from app.services import dispatch_service, operating_approvals as oa
from tests.conftest import data, deletion_body

URL = "/api/v1/reports/profit/operating"


@pytest.mark.parametrize("template,label,method,metric", [
    ("采购付款申请", "设备/平台采购", "", "equipment"),
    ("采购付款申请", "项目设备相关零配件", "", "equipment"),
    ("采购付款申请", "其他", "", "equipment"),
    ("费用支付申请", "施工费", "公户转账", "other_cost"),
    ("费用支付申请", "施工费", "对公付款", "other_cost"),
    ("费用支付申请", "施工费", "现金支付", "project_expense"),
    ("费用支付申请", "施工费", "", None),
    ("费用支付申请", "快递费（运输、搬运、邮寄跑腿费等）", "", "courier"),
    ("费用支付申请", "人工费、安装费", "", "project_expense"),
    ("费用支付申请", "项目费用（配件/耗材零星采购、杂费）", "", "project_expense"),
    ("费用支付申请", "其他", "", "project_expense"),
    ("个人报销", "交通费（加油、充电费）", "", "traffic"),
    ("个人报销", "外出餐费", "", "meals"), ("个人报销", "招待费", "", "entertainment"),
    ("个人报销", "项目支出（零星采购、杂费）", "", "project_expense"),
    ("个人报销报销", "快递费（运输、搬运、邮寄跑腿费等）", "", "courier"),
    ("个人报销", "人工费", "", "project_expense"), ("个人报销", "安装费", "", "project_expense"),
    ("个人报销", "项目专线/话费", "", "project_expense"), ("个人报销", "其他", "", "project_expense"),
    ("个人报销", "茶叶/酒/其他", "", "tea_wine"), ("个人报销", "奖金池", "", "bonus"),
    ("行政费用支付申请", "其他", "", None), ("采购付款申请", "未确认", "", None),
])
def test_mapping(template, label, method, metric):
    assert oa.category(template, label, method) == metric


def project(db, code, owner="chenjing"):
    ident = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == owner))
    db.add(BizProject(project_code=code, name=f"经营-{code}项目", owner_id=ident, business_line="AF", customer_name=code))
    db.commit()
    return {"project": "biz:" + code, "year": 2026}


def approval(no, label, fields, status=2, submitted=oa.START):
    return ApprovalDto(sp_no=no, template_id="new-project-form", sp_name=label, sp_status=status,
                       apply_time=submitted, applicant_userid="admin", fields=fields)


def test_detail_rows_cutoff_and_no_double_count(client, db, login):
    params = project(db, "OPS-DETAIL")
    def cell(title, control, value):
        return {"title": [{"text": title}], "control": control, "value": value}

    def line(label, amount):
        return {"list": [
            cell("发生时间", "Date", {"date": {"s_timestamp": str(int(oa.START.timestamp()))}}),
            cell("项目报销类型", "Selector", {"selector": {"options": [{"value": [{"text": label}]}]}}),
            cell("费用金额", "Money", {"new_money": amount})]}

    fields = {"所属项目": "经营-OPS-DETAIL项目", "报销类型": "项目支出报销", "报销金额": "999",
              "报销明细": str([line("外出餐费", "92.00"), line("交通费（加油、充电费）", "665"),
                               line("奖金池", "800"), line("茶叶/酒/其他", "60"), line("招待费", "1000")])}
    for rec in (approval("OP-TABLE", "个人报销", fields), approval("OP-TABLE", "个人报销", fields),
                approval("OP-DENIED", "个人报销", fields, 3), approval("OP-WITHDRAWN", "个人报销", fields, 4),
                approval("OP-OLD", "个人报销", fields, 2, oa.START - timedelta(seconds=1)),
                approval("OP-BAD", "个人报销", {**fields, "报销明细": "[bad]"}),
                approval("OP-FOREIGN", "个人报销", {**fields, "所属项目": "经营-OPS-DETAIL项目二期"})):
        dispatch_service.ingest(db, rec.sp_no, detail=rec)
    db.add(BizExpenseReport(approval_no="OP-TABLE", amount=D("2617"), status=4, project_code="OPS-DETAIL",
                            category="其他", approved_at=oa.START, expense_date=oa.START.date()))
    db.commit()
    result = data(client.get(URL, params=params, headers=login("chenjing")))
    assert len(result["rows"]) == 12
    dec = result["rows"][11]
    assert (dec["traffic"], dec["meals"], dec["entertainment"], dec["bonus"], dec["tea_wine"]) == (
        "665.00", "92.00", "1860.00", "800.00", "60.00")
    assert dec["project_expense"] == "0.00" and dec["profit"] == "-2617.00"
    assert result["counts"] == {"个人报销": 5} and result["review"]["invalid"] == 1
    assert "entries" not in result


def test_payment_status_revisited_and_cross_year(client, db, login, monkeypatch):
    params = project(db, "OPS-SYNC")
    fields = {"所属项目": "OPS-SYNC 名称", "付款方式": "公户转账", "费用类型": "施工费",
              "付款日期": "2027-01-02", "付款金额": "1,057.05"}
    original = approval("OP-STATUS", "费用支付申请", fields, 1)
    dispatch_service.ingest(db, original.sp_no, detail=original)
    params["year"] = 2027
    def read():
        return data(client.get(URL, params=params, headers=login("chenjing")))
    assert read()["review"]["pending"] == 1
    content = {**vars(original), "apply_time": oa.START.isoformat(), "sp_status": 2}
    put_approval(content)
    monkeypatch.setattr(dispatch_service, "now", lambda: oa.START + timedelta(days=55))
    dispatch_service.reconcile(db)
    assert read()["rows"][0]["other_cost"] == "1057.05"
    dispatch_service.ingest(db, original.sp_no, detail=approval(original.sp_no, original.sp_name, fields, 4))
    assert not read()["has_data"]


def test_management_upload_and_permissions(client, db, login):
    params = project(db, "OPS-FIN")
    finance, viewer = login("chenjing"), login("wujun")
    assert client.get(URL + "/projects", headers=viewer).status_code == 403
    assert client.get(URL, params=project(db, "OPS-PRIVATE", "wujun"), headers=finance).status_code == 403
    assert client.get(URL + "/template", params=params, headers=viewer).status_code == 403
    template = client.get(URL + "/template", params=params, headers=finance)
    book = load_workbook(BytesIO(template.content))
    sheet = book.active
    sheet["D2"], sheet["E2"], sheet["D3"] = 17490.25, 0, 17120.30
    def upload(token="", args=params):
        buf = BytesIO()
        book.save(buf)
        return client.post(URL + "/upload", headers=finance, params=args, data={"preview": token},
                           files={"file": ("项目.xlsx", buf.getvalue())})
    def read():
        return data(client.get(URL, params={**params, "details": True}, headers=finance))
    def add(metric, value):
        return client.post(URL + "/entries", params=params, headers=finance,
                           json={"date": "2026-01-04", "amount": value, "metric": metric, "note": "财务核对"})
    def remove(key, password=None):
        return client.request("DELETE", URL + "/entries/" + key, params=params, headers=finance,
                              json=deletion_body() if password is None else {"password": password})
    initial = data(upload())
    assert len(initial["items"]) == 3 and read()["total"]["payroll"] is None
    assert upload(args={**params, "year": 2025}).status_code == 400
    assert add("profit", 500).status_code == 403 and add("traffic", "1.123").status_code == 400
    assert add("tax", "12").status_code == 200
    assert upload(initial["preview"]).status_code == 409
    buf = BytesIO()
    book.save(buf)
    def confirm():
        def post(token):
            return data(client.post(URL + "/upload", headers=finance, params=params, data={"preview": token},
                                    files={"file": ("模板.xlsx", buf.getvalue())}))
        return post(post("")["preview"])
    assert confirm()["updated"] == 3 and confirm()["updated"] == 0
    assert read()["total"]["payroll"] == "34610.55"
    assert read()["rows"][0]["tax"] == "0.00" and read()["rows"][1]["tax"] is None
    assert add("payroll", 100).status_code == 409
    for metric, amount in (("traffic", 665), ("meals", 92), ("entertainment", 1860)):
        data(add(metric, amount))
    assert read()["rows"][0]["profit"] == "-20107.25"
    key = next(e["key"] for e in read()["entries"] if e["metric"] == "traffic")
    assert remove(key, "wrong").status_code == 400
    data(remove(key))
    assert read()["total"]["traffic"] == "0.00"
    assert remove(key).status_code == 409
    sheet["D2"] = "=1+1"
    assert upload().status_code == 400
    sheet["D2"], sheet["C3"] = 15, "2026-01"
    assert upload().status_code == 400
    assert db.scalar(select(FinOperatingAmount).where(FinOperatingAmount.metric == "payroll"))


def test_ledger_opening_costs_and_exclusion(client, db, login):
    params = project(db, "OPS-CASH")
    headers = login("chenjing")
    contract = BizContract(contract_no="OP-CASH-A", project_code="OPS-CASH", name="核对甲",
                           sign_date=date(2026, 1, 1), amount=D("800"), customer_name="客户甲", business_line="AF")
    db.add(contract)
    db.flush()
    db.add_all([
        BizPayment(contract_id=contract.id, payment_date=date(2026, 2, 5), amount=D("200.10")),
        FinSalesInvoice(contract_id=contract.id, customer="客户甲", requested_amount=400, issued_amount=400,
                        reduced_amount=50, issued_on=date(2025, 12, 30), state="issued", invoice_no="OP-ISSUE"),
        BizProjectCost(project_code="OPS-CASH", cost_date=date(2026, 2, 5), amount=10, cost_type="分包"),
    ])
    batch = FinLedgerImport(token="op-import", owner_id=db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing")),
                            filename="测试", draft={})
    db.add(batch)
    db.flush()
    for i, (kind, amount, values) in enumerate([
            ("invoice", 400, {"invoice_no": "OP-ISSUE"}), ("invoice", 100, {"contract_no": contract.contract_no}),
            ("collection_receipt", D("200.10"), {"name": contract.name})]):
        db.add(FinLedgerEntry(import_id=batch.id, source_sheet="测试", source_row=i, identity=f"op-{i}",
                              signature=f"op-{i}", ledger_date=date(2026, 2, 5), kind=kind,
                              inflow=amount, search_text="", project=contract.name, values=values))
    db.commit()
    rec = approval("OP-PROC", "采购付款申请", {"所属项目": "核对甲", "采购类别": "设备/平台采购",
                                               "付款金额": "30", "付款日期": "2026-12-10"})
    dispatch_service.ingest(db, rec.sp_no, detail=rec)
    def read():
        return data(client.get(URL, headers=headers, params={**params, "details": True}))
    result = read()
    assert result["opening"] == "350.00" and result["rows"][0]["contract"] == "800.00"
    assert result["rows"][1]["profit"] == "190.10" and result["total"]["profit"] == "160.10"
    assert result["total"]["unreceived"] == "249.90" and result["total"]["equipment"] == "30.00"
    key = next(e["key"] for e in result["entries"] if e["metric"] == "equipment")
    path = URL + "/entries/" + key
    data(client.request("DELETE", path, params=params, headers=headers, json=deletion_body()))
    assert read()["total"]["profit"] == "190.10" and read()["review"]["excluded"] == 1
    assert db.scalar(select(SyncWecomApproval.status).where(SyncWecomApproval.sp_no == rec.sp_no)) == 2
    data(client.post(path + "/restore", headers=headers, params=params))
    assert read()["total"] == result["total"]


def test_operations_scoped_income_and_project_alias(db, client, login):
    actor = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    op = OpsProject(name="专项运营核算", owner_id=actor)
    db.add(op)
    db.flush()
    db.add(OpsDailyReceipt(project_id=op.id, received_on=date(2026, 12, 9), amount=D("123.01"), source="bank",
                           sheet_id="OP-bank", sheet_name="2026", source_row=1, fingerprint="op-income",
                           project_label=op.name, memo=""))
    db.commit()
    rec = approval("OP-ALLOC", "费用支付申请", {"所属项目": op.name + "项目", "费用类型": "其他",
                                               "付款金额": "3.01", "付款日期": "2026-12-10"})
    dispatch_service.ingest(db, rec.sp_no, detail=rec)
    try:
        params = {"year": 2026, "project": f"ops:{op.id}"}
        result = data(client.get(URL, params=params, headers=login("chenjing")))
        assert result["total"]["profit"] == "120.00" and result["daily"]
        assert client.get(URL, params=params, headers=login("zhangzhenhua")).status_code == 403
    finally:
        db.execute(delete(OpsDailyReceipt).where(OpsDailyReceipt.project_id == op.id))
        db.delete(op)
        db.commit()



def test_finance_assigns_missing_project_once_and_revocation_stops_it(db, client, login):
    first = project(db, "OPS-ALLOC-1")
    second = project(db, "OPS-ALLOC-2")
    headers, limited = login("admin"), login("chenjing")
    fields = {"费用类型": "施工费", "付款方式": "现金", "付款金额": "183.15", "付款日期": "2026-12-10"}
    rec = approval("OP-WAITING", "费用支付申请", fields)
    admin = approval("OP-ADMIN", "费用支付申请", {**fields, "费用支付类型": "行政费用支付"})
    for row in (rec, admin):
        dispatch_service.ingest(db, row.sp_no, detail=row)

    def read(params=first, user=headers):
        return data(client.get(URL, params={**params, "details": True}, headers=user))
    assert "unmatched" not in read(user=limited)
    assert not read()["has_data"]
    assert all("OP-ADMIN" not in line["note"] for line in read()["unmatched"])
    item = next(line for line in read()["unmatched"] if "OP-WAITING" in line["note"])
    assert item["choices"] == ["project_expense"]
    path = URL + "/entries/" + item["key"] + "/assign"
    args = {**first, "metric": "project_expense"}
    assert client.post(path, params=args, headers=limited).status_code == 403
    assert client.post(path, params={**args, "metric": "other_cost"}, headers=headers).status_code == 409
    data(client.post(path, params=args, headers=headers))
    assert read()["total"]["profit"] == "-183.15"
    assert client.post(path, params={**args, **second}, headers=headers).status_code == 409
    assert read(second)["total"]["profit"] == "0.00"
    key = read()["entries"][0]["key"]
    data(client.request("DELETE", URL + "/entries/" + key, params=first, json=deletion_body(), headers=headers))
    assert not read()["has_data"]
    data(client.post(path, params=args, headers=headers))
    dispatch_service.ingest(db, rec.sp_no, detail=approval(rec.sp_no, rec.sp_name, fields, 4))
    assert not read()["has_data"] and all("OP-WAITING" not in line["note"] for line in read()["unmatched"])


def test_recovery_window_starts_at_cutoff_paginates_and_deduplicates(db, monkeypatch):
    from app.integration.wecom.live import LiveWeCom
    rec = approval("OP-PAGES", "采购付款申请", {"采购类别": "其他", "所属项目": "无人机项目", "付款金额": "1.50"})
    dispatch_service.ingest(db, rec.sp_no, detail=rec)
    provider = LiveWeCom.__new__(LiveWeCom)
    calls = []

    def fetch(method, path, *, json):
        assert path == "/cgi-bin/oa/getapprovalinfo" and method == "POST"
        assert json["filters"] == [{"key": "template_id", "value": rec.template_id}]
        assert json["endtime"] - json["starttime"] <= 29 * 86400
        calls.append(json)
        if not json["new_cursor"]:
            return {"sp_no_list": ["shared"], "new_next_cursor": "next"}
        return {"sp_no_list": [str(len(calls))]}
    monkeypatch.setattr(provider, "_call", fetch)
    found = dispatch_service.operating_numbers(db, provider, oa.START - timedelta(days=70), oa.START + timedelta(days=30))
    assert found == ["shared", "2", "4"] and len(calls) == 4
    assert calls[0]["starttime"] == int(oa.START.timestamp())
    assert calls[0]["endtime"] == calls[2]["starttime"]
