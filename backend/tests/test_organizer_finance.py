"""Synthetic-only evidence, permissions, invariance and source-conflict checks."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import models as m
from app.core.deps import build_principal
from app.core.timeutil import now
from app.services.organizer import finance
from tests.test_business_workbook import sales_row, source_only
from tests.test_contract_workbook import older, sales

DAY = date(2026, 3, 5)


@pytest.fixture
def actor(db):
    return build_principal(db.scalar(select(m.SysUser).where(m.SysUser.wecom_userid == "admin")))


def edges(db, p, *names):
    rows = list(finance.collect(db, p, names or finance.MODULES))
    out = {(e.module, e.key): e for e in rows}
    assert len(out) == len(rows)
    for row in rows:
        assert row.path.startswith("/") and (not row.auto or len(row.targets) == 1)
        assert len({t.key for t in row.targets}) == len(row.targets)
    return out


def test_organizer_global_read_only_and_visibility(db, actor):
    assert len(finance.MODULES) == 14
    global_rows = edges(db, None)
    visible = edges(db, actor)
    assert global_rows and visible
    for ident in visible.keys() & global_rows.keys():
        assert visible[ident].version == global_rows[ident].version
    assert not edges(db, replace(actor, menus=set()))
    assert not edges(db, replace(actor, data_scope="self"), "journal", "receivables", "flows", "finance_data")
    assert not db.new and not db.deleted and not db.dirty


def contract(actor):
    return m.BizContract(contract_no="XZ-FIN-3801", owner_id=actor.id, name="演示工程", customer_name="演示客户",
                         business_line="XY", sign_date=DAY, amount=100)


def test_organizer_uses_only_routed_workbook(db, source_only):
    wb, actor = source_only
    db.add(contract(actor))
    good = sales_row(3, "演示工程", "演示客户", 100, raw_code="XZ-FIN-3801", received=30)
    good["cells"][9] = 70
    market = {"id": "market", "name": "5、市场商机", "range": "A1:I10", "merges": [], "rows": [
        {"row": 1, "cells": ["市场商机"]},
        {"row": 2, "cells": ["工单编号", "工单模板", "联系人", "责任人", "协同人", "工单状态", "工单主题", "发起时间", "描述"]},
        {"row": 4, "cells": ["XZ-01", "模板", "示例", actor.user.name, "乙", "已接受", "新商机", "2026-03-10", ""]}]}
    wb.sheets = [sales(good), older(), market]
    wb.revision = "2"
    db.flush()
    found = edges(db, actor, *finance.SALES)
    assert any(r.module == "contracts" and r.auto and r.kind == "关联" for r in found.values())
    assert any(r.module == "opportunities" and r.auto and r.kind == "商机工单" for r in found.values())
    assert any(r.module == "collections" and "sales-sheet/3" in r.path for r in found.values())
    for module in ("board", "performance"):
        assert found[module, "signing:2026-03"].auto
    changed = sales_row(4, "演示工程", "演示客户", 101, raw_code="XZ-FIN-3801", received=30)
    wb.sheets = [sales(good, changed), older()]
    wb.revision = "3"
    db.flush()
    disputed = edges(db, actor, "contracts")
    decisions = [r for r in disputed.values() if r.kind == "关联"]
    assert len(decisions) == 2 and all(not r.auto and r.reviewer for r in decisions)
    wb.sheets = []
    db.flush()
    assert not edges(db, actor, *finance.SALES)
    db.rollback()  # source_only commits its own cleanup


def test_organizer_legacy_expense_approval_and_project_permissions(db, actor):
    c = contract(actor)
    c.project_code = "XZ-FIN-P1"
    proj = m.BizProject(project_code=c.project_code, owner_id=actor.id, name=c.name,
                        business_line="XY", customer_name=c.customer_name)
    opp = m.BizOpportunity(opp_no="XZ-FIN-OP1", owner_id=actor.id, name=c.name, stage="won", status="won",
                           customer_name=c.customer_name, business_line="XY", amount=100, contract_no=c.contract_no)
    a = m.SyncWecomApproval(sp_no="XZ-FIN-AP1", status=2, dispatch_status=1, template_key="expense",
                            applicant_userid=actor.user.wecom_userid, dispatch_target="XZ-FIN-AP1",
                            detail={"test": "不应输出的审批原文"})
    e = m.BizExpenseReport(approval_no=a.sp_no, applicant_id=actor.id, amount=100, expense_date=DAY, category="交通",
                            project_code=c.project_code, status=4)
    db.add_all([c, proj, opp, a, e])
    db.flush()
    found = edges(db, actor)
    assert found["contracts", f"contract:{c.id}"].auto
    assert found["opportunities", f"opp:{opp.id}"].auto
    assert found["expenses", f"expense:{e.id}"].auto
    assert found["approvals", f"approval:{a.id}"].auto
    assert found["approvals", f"template:{a.id}"].auto
    assert found["expenses", f"expense-source:{e.id}"].auto
    assert "不应输出的审批原文" not in str(found)
    restricted = replace(actor, menus={"contracts", "expenses"})
    assert ("contracts", f"contract:{c.id}") not in edges(db, restricted)
    assert ("approvals", f"approval:{a.id}") not in edges(db, replace(actor, menus={"approvals"}))
    a.status = 4
    e.status = 2
    db.flush()
    current = edges(db, actor, "expenses", "approvals")
    assert current["approvals", f"approval:{a.id}"].native
    assert ("expenses", f"expense-source:{e.id}") not in current
    assert "已撤销" in current["approvals", f"template:{a.id}"].title
    assert current["expenses", f"expense:{e.id}"].native


def _entry(batch, kind, n, **values):
    return m.FinLedgerEntry(import_id=batch.id, source_sheet="模拟", source_row=n, kind=kind,
                            identity=f"test-organizer-finance-{n}", signature=f"row-{n}", ledger_date=DAY,
                            period="2026-03", search_text="演示", inflow=100, values=values)


def test_organizer_bank_receipt_requires_two_sided_proof(db, actor):
    batch = m.FinLedgerImport(token="organizer-finance-test", owner_id=actor.id, filename="test.xlsx", draft={})
    db.add(batch)
    db.flush()
    bank = _entry(batch, "bank_receipt", 1, payer="演示公司", reference="XZ-TR-9311")
    receipt = _entry(batch, "collection_receipt", 2, name="演示公司", reference="XZ-TR-9311")
    db.add_all([bank, receipt])
    db.flush()
    key = ("journal", f"entry:{bank.id}:receipt")
    assert edges(db, actor, "journal")[key].auto
    assert key not in edges(db, replace(actor, menus={"journal"}), "journal")
    other = _entry(batch, "collection_receipt", 3, name="演示公司", reference="XZ-TR-9311")
    db.add(other)
    db.flush()
    item = edges(db, actor, "journal")[key]
    assert not item.auto and item.reviewer and not item.native and len(item.targets) == 2
    other.deleted_at = now()
    receipt.inflow = Decimal("200")
    db.flush()
    item = edges(db, actor, "journal")[key]
    assert not item.auto and len(item.targets) == 1
    assert not edges(db, replace(actor, buttons=set()), "journal")[key].reviewer


def test_organizer_invoice_evidence_and_disputed_source(db, actor):
    c = contract(actor)
    batch = m.FinLedgerImport(token="organizer-online-test", owner_id=actor.id, filename="original.xlsx",
                              draft={}, result={"selection": {"invoice": 1, "collection_receipt": 1}})
    online = m.FinLedgerOnlineSource(kind="invoice", docid="test-smart", title="模拟来源",
                                     legacy_filename="test-original.xlsx", reader_id=actor.id, binding_id="mock",
                                     config={}, enabled=True, source_version="verified", summary={})
    db.add_all([c, batch, online])
    db.flush()
    issued = m.FinSalesInvoice(customer=c.customer_name, contract_id=c.id, state="issued", invoice_no="XZ-1",
                               requested_amount=100, issued_amount=100, issued_on=DAY)
    rec = m.FinReceipt(received_on=DAY, kind="contract", contract_id=c.id, amount=100, payer="演示公司",
                       account="测试账户", reference="org-receipt")
    inv = _entry(batch, "invoice", 10, invoice_no="XZ-1", customer=c.customer_name,
                 issuer="演示主体", contract_no=c.contract_no)
    inv.online_source_id = online.id
    receipt = _entry(batch, "collection_receipt", 11, name=c.customer_name, issuer="演示主体", invoice_date=str(DAY))
    db.add_all([issued, inv, receipt, rec])
    db.flush()
    allocation = m.FinReceiptAllocation(invoice_id=issued.id, receipt_id=rec.id, amount=100)
    db.add(allocation)
    db.flush()
    found = edges(db, actor, "receivables")
    inv_key = "receivables", f"entry:{inv.id}:invoice"
    bill = "receivables", f"entry:{receipt.id}:bill"
    link = "receivables", f"allocation:{allocation.id}"
    assert found[inv_key].auto
    assert found["receivables", f"entry:{inv.id}:contract"].auto
    assert not found[bill].auto and not found[bill].native and found[bill].reviewer
    assert found[link].auto and not found[link].native
    assert found["receivables", f"import:invoice:{batch.id}"].auto
    issued.reduced_amount = Decimal("5")
    db.flush()
    found = edges(db, actor, "receivables")
    assert not found[inv_key].auto and not found[link].auto and found[link].native
    # A correction may have moved to a new row. Never treat the former position as verified.
    online.summary = {"counts": {"corrections": 1}, "issues": [{"sheet": "模拟", "row": 21}]}
    db.flush()
    found = edges(db, actor, "receivables")
    assert inv_key not in found and bill not in found
    assert found["receivables", f"online:{online.id}"].native


def test_organizer_financial_reconciliation_no_posting(db, actor):
    batch = m.SyncLemonBatch(batch_no="xz-batch-440", channel="api", period="2026-03", reconcile_status="pass",
                              voucher_count=1, debit_total=100, credit_total=100)
    vouchers = [m.FinVoucher(voucher_no="XZ-V77", voucher_date=DAY, line_no=i, summary="模拟", direction=i,
                              subject_code="S1", subject_name="测试", amount=100, sync_batch=batch.batch_no)
                for i in (1, 2)]
    flow = m.FinBankFlow(trade_date=DAY, bank_account="测试账号", direction=1, amount=100,
                         fingerprint="flow-organizer-test", match_status=2)
    bank_import = m.FinBankImport(filename="流水.csv", bank_template="模拟", inserted_rows=1)
    db.add(bank_import)
    db.flush()
    flow.import_id = bank_import.id
    db.add_all([batch, flow, *vouchers])
    db.flush()
    journal = m.FinCashJournal(journal_date=DAY, direction=1, amount=100, account_type="bank",
                               bank_account=flow.bank_account, bank_flow_id=flow.id, category="回款", summary="模拟")
    db.add(journal)
    db.flush()
    batch_key, flow_key = ("finance_data", f"batch:{batch.id}"), ("flows", f"flow:{flow.id}")
    found = edges(db, actor, "finance_data", "flows")
    assert found[batch_key].auto and found[flow_key].auto
    assert found["flows", f"import:{bank_import.id}"].auto
    assert flow_key not in edges(db, replace(actor, menus={"flows"}), "flows")
    vouchers[1].amount = Decimal("99")
    journal.amount = Decimal("99")
    db.flush()
    found = edges(db, actor, "finance_data", "flows")
    assert not found[batch_key].auto and found[batch_key].native
    assert not found[flow_key].auto and found[flow_key].native
    assert batch.reconcile_status == "pass" and flow.match_status == 2
    assert not db.dirty


def test_organizer_snapshot_period_and_submission_scope(db, actor):
    p = m.BizProject(project_code="XZ-FIN-113", owner_id=actor.id, name="测试项目",
                     business_line="XY", customer_name="测试客户")
    report = m.RptReport(report_type="weekly_profit", period="2026-W10", title="示例表",
                         metrics={"rows": [{"project_code": p.project_code}], "project_count": 1})
    sub = m.OaSubmission(report_type="weekly", period="2026-W10", user_id=actor.id, submit_time=now(),
                         content={"private": "不得输出汇报正文"})
    db.add_all([p, report, sub])
    db.flush()
    item = m.RptProjectProfit(week_no="2026-W10", project_code=p.project_code, income=100,
                               cost=70, gross_profit=30, report_id=report.id)
    db.add(item)
    db.flush()
    snapshot_key = "profit", f"snapshot:{report.id}"
    report_key = "reports", f"report:{report.id}"
    submission_key = "submissions", f"submission:{sub.id}"
    old = edges(db, actor, "profit", "reports", "submissions")
    assert all(old[k].auto for k in (snapshot_key, report_key, submission_key))
    assert "不得输出汇报正文" not in str(old)
    other = db.scalar(select(m.SysUser).where(m.SysUser.wecom_userid == "songjia"))
    limited = replace(actor, user=other, data_scope="self", role_codes=[])
    hidden = edges(db, limited, "profit", "reports", "submissions")
    assert all(k not in hidden for k in (snapshot_key, report_key, submission_key))
    item.week_no = "2026-W11"
    db.flush()
    disputed = edges(db, actor, "profit", "reports")
    assert snapshot_key not in disputed and disputed[report_key].native
    assert disputed[report_key].version != old[report_key].version


def test_organizer_unmapped_template_is_only_classified_and_never_dispatched(db, actor):
    a = m.SyncWecomApproval(sp_no="TEST-AP-640", template_key="unknown", template_id="test-template",
                            sp_name="项目工单", status=2, dispatch_status=3, applicant_userid=actor.user.wecom_userid)
    b = m.SyncWecomApproval(sp_no="TEST-AP-641", template_key="unknown", template_id="private",
                            sp_name="员工休假", status=2, dispatch_status=3)
    db.add_all([a, b])
    db.flush()
    rows = edges(db, actor, "approvals")
    assert rows["approvals", f"template:{a.id}"].auto
    assert ("approvals", f"approval:{a.id}") not in rows
    assert ("approvals", f"template:{b.id}") not in rows
    assert a.dispatch_status == 3 and a.dispatch_target is None and not db.dirty
