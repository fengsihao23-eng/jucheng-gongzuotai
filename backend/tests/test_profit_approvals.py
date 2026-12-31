from datetime import date
from decimal import Decimal as D

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.api.reports import project_detail
from app.core.config import settings
from app.core.deps import build_principal
from app.models import (BizExpenseReport, BizProject, BizProjectCost, FinProfitApproval, OpsDailyReceipt,
                        OpsProject, SyncWecomApproval, SysUser)
from app.services import operating_approvals as oa, operating_report, profit_approvals, profit_mirror, profit_service
from app.services.operating_projects import Directory

DAY = date(2026, 12, 10)
CODE = "KP-TEST-SUPPLEMENT"


def setup_lines(db):
    project = BizProject(project_code=CODE, name="考场甲", business_line="KP", customer_name="客户甲")
    db.add(project)
    approvals = []
    for number, template, category, amount in [("TEST-AP-1", oa.PURCHASE, "设备", "1800.10"),
                                                ("TEST-AP-2", "个人报销", "项目费用", "36.80"),
                                                ("TEST-AP-3", "个人报销", "项目费用", "36.80")]:
        approval = SyncWecomApproval(sp_no=number, sp_name=template, status=2, apply_time=oa.START,
            template_key="unknown", dispatch_status=3, detail={"fields": {"所属项目": project.name,
                "日期": DAY.isoformat(), "金额": amount, "费用类型": category, "备注": "not-for-export"}})
        db.add(approval)
        approvals.append(approval)
    db.flush()
    for approval in approvals[:2]:
        key = next(oa.lines(approval))[-1]
        for _ in range(2):
            profit_approvals.confirm(db, project, approval, key)
    return project, approvals


def profit(db, start=DAY, end=DAY):
    return profit_service.project_profit(db, start, end, [CODE])["rows"]


def test_supplement_is_exact_reversible_and_replaced_by_originals(db):
    project, approvals = setup_lines(db)
    try:
        assert len(db.scalars(select(FinProfitApproval).where(FinProfitApproval.project_code == CODE)).all()) == 2
        assert not profit(db, DAY.replace(day=9), DAY.replace(day=9))
        row = profit(db)[0]
        assert row["period_cost"] == row["cost"] == D("1836.90")
        assert row["period_project_cost"] == D("1800.10") and row["period_expense"] == D("36.80")
        later = profit(db, DAY.replace(day=20), DAY.replace(day=27))[0]
        assert later["period_cost"] == 0 and later["cost"] == D("1836.90")
        detail = project_detail(db, CODE, DAY, DAY, profit_service.caliber(db))
        assert [v["approval_no"] for v in detail["costs"]] == ["TEST-AP-1"]
        assert [v["approval_no"] for v in detail["expenses"]] == ["TEST-AP-2"]
        approvals[0].status = 4
        db.flush()
        assert profit(db)[0]["cost"] == D("36.80")
        approvals[0].status = 2
        db.add(BizProjectCost(project_code=CODE, cost_date=DAY, amount=D("1800.10"), cost_type="采购"))
        db.add(BizExpenseReport(approval_no=approvals[1].sp_no, status=4, project_code=CODE,
                                category="其他", amount=D("36.80"), expense_date=DAY))
        db.flush()
        assert profit(db)[0]["cost"] == D("1836.90")
        assert not profit_approvals.supplements(db, DAY, ["expense", "project_cost"], [CODE])
    finally:
        db.rollback()


def test_secondary_uses_the_same_lines_and_receipts_once(db, client, monkeypatch):
    url = "/api/v1/reports/profit/operating/source-feed"
    monkeypatch.setattr(settings, "profit_feed_key", SecretStr("test-only" * 5))
    monkeypatch.setenv("FAKE_TODAY", "2026-12-31")
    assert client.get(url).status_code == 403
    assert client.get(url, headers={"X-Profit-Feed-Key": "wrong"}).status_code == 403
    assert client.get(url, headers={"X-Profit-Feed-Key": "test-only" * 5}).status_code == 200
    project, approvals = setup_lines(db)
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin")))
    operation = OpsProject(name="专项测试运营项目", owner_id=p.id)
    db.add(operation)
    db.flush()
    db.add(OpsDailyReceipt(project_id=operation.id, received_on=DAY, source="bank", amount=D("275.50"),
        sheet_id="test", sheet_name="测试", source_row=1, fingerprint="test-approval", project_label=operation.name,
        memo="not-for-export"))
    db.flush()
    try:
        directory = Directory(db, p, reading=True)
        key = f"ops:{operation.id}"
        def read(k):
            return operating_report.report(db, p, directory, directory.require(k), 2026)["rows"][-1]
        original = [read(key), read("biz:" + CODE)]
        assert original[0]["received"] == D("275.50")
        assert original[1]["equipment"] == D("1800.10") and original[1]["project_expense"] == D("73.60")
        snapshot = profit_mirror.collect(db)
        assert "not-for-export" not in str(snapshot)
        monkeypatch.setattr(settings, "scheduler_sync_only", True)
        for _ in range(2):
            assert profit_mirror.install(db, snapshot) >= 4
        assert [read(key), read("biz:" + CODE)] == original
        assert profit(db)[0]["cost"] == D("1836.90")
        assert client.get(url, headers={"X-Profit-Feed-Key": "test-only" * 5}).status_code == 403
        with pytest.raises(ValueError):
            profit_mirror.install(db, {**snapshot, "projects": {}})
    finally:
        db.rollback()
