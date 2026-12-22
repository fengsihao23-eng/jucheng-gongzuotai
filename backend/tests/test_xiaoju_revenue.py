"""签约与回款分别核实；PDF 文件和人工追问严格限定在同一个会话。"""
import pymupdf
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import build_principal
from app.models import SysUser
from app.services import xiaoju_revenue as service, xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services.xiaoju_tools import XiaoJuTools
from tests.test_business_workbook import source_only, sales_row
from tests.test_workbook_reports_and_execution import rich_workbook
from tests.test_contract_workbook import sales, older


@pytest.fixture
def ask(db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "data/files")
    monkeypatch.setattr(settings, "assistant_workspace_root", tmp_path / "workspace")
    monkeypatch.setenv("FAKE_TODAY", "2026-11-15")

    def create(name="admin"):
        p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == name)))
        session = sessions.create(p.id)
        history = []
        def run(message):
            tools = XiaoJuTools(p.id, allow_writes=False, session_id=session["id"])
            result = service.answer(message, history, p, tools)
            assert not tools.business.actions and not any(row.get("changed") for row in tools.business.results)
            history.append({"role": "user", "content": message})
            files = [workspace.read_file(p.id, session["id"], f)[0] for f in tools.documents]
            return result, files
        return run
    return create


@pytest.fixture
def fixed(db, source_only):
    wb, p = source_only
    current = sales_row(3, "当月新签样例", "测试客户", 103.45, received=21)
    current["cells"][3] = "事务甲"
    current["cells"][7] = "2026-11-05"
    current["cells"][9] = 82
    current["cells"][10] = 45
    current["cells"][11] = "11月10日已完成本月回款21元"
    old = sales_row(4, "上月合同样例", "测试客户", 320, received=20)
    old["cells"][3] = "事务乙"
    old["cells"][7] = "2026-10-05"
    old["cells"][9] = 300
    old["cells"][10] = 111
    old["cells"][11] = "等待复核"
    base = sales(current, old)
    past = older()
    for sheet in [base, past]:
        sheet["rows"][0]["cells"][10:12] = ["11月预计可回款金额", "11月回款进度"]
    base["rows"].append({"row": 10, "cells": [None] * 10 + [156, 21]})
    past["rows"].append({"row": 10, "cells": [None] * 10 + [0, 0]})
    wb.sheets = [base, past]
    db.commit()
    return wb


def _contents(payload):
    with pymupdf.open(stream=payload, filetype="pdf") as doc:
        assert doc[0].get_pixmap().width >= 590
        return "".join(p.get_text() for p in doc)


def test_business_receipts_do_not_sum_plans_or_infer_unpaid(fixed, ask):
    answer, files = ask()("本月新签合同和回款情况汇总")
    assert "103.45" in answer and "21.00" in answer and "82.00" in answer
    assert "11 已核实到账 1 笔，金额 21.00" in answer
    assert "预估回款 156.00" in answer
    assert "未收余额 382.00" in answer
    assert not files


def test_previous_month_detail_scope_does_not_create_file(fixed, ask):
    answer, files = ask()("请只查询上个月新签合同及回款，给出合同数量、总金额、已收、未收及逐项明细。只查询汇总，不导出文件，不创建或修改业务记录。")
    assert "2026-10-01 至 2026-10-31" in answer
    assert all(word in answer for word in ["上月合同样例", "320.00", "300.00", "20.00"])
    assert "当月新签样例" not in answer and not files


def test_pdf_year_groups_and_latest_copy(fixed, ask):
    question = ask()
    text, files = question("对本年度的业务负责人及区域业绩进行分析汇总，并以pdf的形式输出结果")
    assert len(files) == 1
    doc = _contents(files[0])
    assert all(label in doc for label in ["423.45", "业务负责人", "按区域汇总", "事务甲", "事务乙", "阳春"])
    text, copy = question("上述pdf文件改名为当前阶段业绩")
    assert "当前阶段业绩.pdf" in text and files == copy


def test_tracking_reissue_and_clearance(fixed, ask):
    question = ask()
    text, files = question("请帮我把当月欠费跟进情况进行分析，以pdf文件输出")
    assert "当月跟进总览" in _contents(files[0])
    text, copy = question("上述pdf文件改名为当月欠费跟进汇报")
    assert files == copy
    text, issued = question("上面报告删除第一条，每三条，第六条，第七条，要求对每一条记录跟进列出跟进情况，并重新输出")
    doc = _contents(issued[0])
    assert "逐项跟进明细" in doc and "当月跟进总览" not in doc
    assert "第三条" in text and all(word in doc.replace("\n", "") for word in ("事务甲", "事务乙", "等待复核"))


def test_receivables_is_explicit_about_snapshot(ask):
    result, _ = ask()("查一下上月应收账款")
    assert "2026-10" in result and "无法据此还原历史月末" in result


def test_accounts_with_no_contract_permission_do_not_get_artifacts(ask, fixed):
    result, files = ask("zengli")("本月新签合同和回款情况汇总")
    assert result[0] == "waiting_input" and "未获授权" in result[1] and "103.45" not in result[1] and not files


def test_pdf_preserves_paged_detail_and_decimal_precision(ask, source_only, db):
    wb, p = source_only
    raw = sales(*[sales_row(i, f"合同第{i}行", "客户", 12.345) for i in range(3, 126)])
    wb.sheets = [raw, older()]
    db.commit()
    result, files = ask()("逐笔回款汇报")
    assert "123 条" in result and len(files) == 1
    assert all(word in _contents(files[0]) for word in ["合同第3行", "合同第125行"])


def test_financial_report_is_not_signing_amount(fixed, ask):
    question = ask()
    text, files = question("生成本月的营收经营财报，PDF")
    content = _contents(files[0])
    assert "新签合同" in content and "账务收入" in content and "营业收入待核实" in content
    _, second = question("是pdf")
    assert len(second) == 1


@pytest.mark.parametrize("message", ["请帮我创建新签合同", "删除本月欠费跟进情况", "帮我写一份项目报告",
                                     "本月新签合同和回款情况汇总，然后发送给同事", "你好，帮我看看预测收入",
                                     "查一下个人上月应收账款", "本月新签合同，只看深圳地区的", "汇总春风小学本月新签合同"])
def test_unrelated_or_writing_requests_not_intercepted(message):
    assert service.answer(message, [], None, None) is None

def test_followup_does_not_depend_on_forecast_columns(db, rich_workbook, ask):
    from datetime import datetime
    from app.core.timeutil import TZ
    from app.models import WorkbookCollectionRequest, WorkbookCollectionProgress
    from app.services import collection_followups as follows
    from app.services import business_workbook as workbook
    wb, person = rich_workbook
    raw = sales(sales_row(3, "计划列缺失的记录", "客户", 800, received=800))
    raw["rows"][2]["cells"][3] = person.name
    raw["rows"][2]["cells"][9] = 0
    wb.sheets = [raw, older()]
    db.commit()
    sheet = workbook.collection_sheets(wb)[0]
    key = follows._keys(sheet.rows[3]["record"])[0]
    req = WorkbookCollectionRequest(workbook_id=wb.id, sheet_id=sheet.id, row_key=key, content="请核实到账",
         contract_name="计划列缺失的记录", author_id=person.id, recipient_id=person.id,
         created_at=datetime(2026, 10, 28, tzinfo=TZ), replied_at=datetime(2026, 11, 10, tzinfo=TZ))
    db.add(req)
    db.flush()
    for month, note in ((11, "十一月核对记录"), (12, "十二月核对记录")):
        db.add(WorkbookCollectionProgress(request_id=req.id, author_id=person.id, stage="contact", content=note,
                                          created_at=datetime(2026, month, 10, tzinfo=TZ)))
    db.commit()
    chat = ask("xiekai")
    answer, files = chat("请帮我把当月欠费跟进情况进行分析，以pdf文件输出")
    assert "有线上跟进记录 1 条" in answer
    doc = _contents(files[0]).replace("\n", "")
    assert "11-10" in doc and "十一月核对记录" in doc
    assert "最新可见进度" in doc and "十二月核对记录" in doc
    assert "10-28" not in doc


def test_contract_menu_without_fixed_source_read_is_not_schema_failure(db, ask, source_only):
    # 财务用户有经营业绩入口，但不在来源查看名单内。
    answer, files = ask("chenjing")("上个月新签合同汇总")
    assert answer[0] == "waiting_input" and "来源授权" in answer[1] and not files
