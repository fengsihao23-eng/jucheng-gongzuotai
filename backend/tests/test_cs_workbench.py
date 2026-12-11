"""客服部工作模块后端测试（独立库 TEST_DB=jucheng_test_cs_workbench）。

覆盖技术方案 8.1 的 T01~T15。不连接真实企业微信：同步测试通过 mock
``cs_consult_source.fetch_workbook`` 与 ``wecom_authorization.global_binding`` 模拟
表格版本号、子表清单与单元格内容。断言写成相对增量，不依赖执行顺序。
"""
from datetime import datetime, time, timedelta

import pytest
from conftest import data
from sqlalchemy import delete, func, select

from app.core.response import BizError
from app.core.timeutil import TZ
from app.models import CsConsultRecord, CsConsultSource, CsPerformanceMonthly, CsXftConsult, OpsProject, SysUser
from app.services import cs_xft_source
from app.services.cs_consult_source import (EXCEL_EPOCH, SOURCE_KEY, channel_prefix, default_config,
                                            parse_fill_time, parse_sheet, pick_sheet)

BASE = "/api/v1/cs-workbench"
TEST_SOURCE_URL = "https://doc.weixin.qq.com/sheet/example_cs_test_source"
HEADERS = ["客户昵称", "咨询来源", "所属项目", "问题类型", "填写时间", "问题描述", "负责人", "进度情况"]


def _dt(*args) -> datetime:
    return datetime(*args, tzinfo=TZ)


def _add_record(db, **kw) -> CsConsultRecord:
    defaults = dict(year=2026, customer_name="", source_text="", source_prefix="", project_name="",
                    problem_type="", filled_at=None, filled_raw="", description="", owner_name="",
                    progress="", resolved=False, sheet_name="2026年", source_row=0)
    defaults.update(kw)
    row = CsConsultRecord(**defaults)
    db.add(row)
    return row


def make_sheet(rows, name="2026年"):
    """构造企微在线表格快照。rows 每行是 8 列取值列表（第 1 行视为标题行）。"""
    all_rows = [HEADERS, *rows]
    out = []
    for i, row in enumerate(all_rows, start=1):
        cells = [{"value": v} if v is not None else None for v in row]
        if any(c is not None for c in cells):
            out.append({"row": i, "cells": cells})
    return {"id": "s1", "name": name, "range": f"A1:H{len(all_rows)}", "merges": [], "rows": out}


def cs_refresh(db):
    from app.services import cs_consult_source
    return cs_consult_source.refresh(db)


@pytest.fixture
def fake_sync(monkeypatch, db):
    """把同步的企微读取与授权替换为可控 mock。设置 revision/sheets 后再调用 refresh。"""
    from app.services import cs_consult_source as svc
    from app.services import wecom_authorization

    state = {"revision": "r1", "sheets": None}

    def fake_fetch(config, previous, *, select_sheets, **options):
        if previous == state["revision"]:
            return state["revision"], None
        return state["revision"], select_sheets(state["sheets"])

    monkeypatch.setattr(svc, "fetch_workbook", fake_fetch)
    monkeypatch.setattr(wecom_authorization, "global_binding",
                        lambda db: {"reader_id": 1, "binding_id": "b" * 32, "configured": True})
    svc.configure(db, {"url": TEST_SOURCE_URL})
    return state


def _source_row(db) -> CsConsultSource:
    return db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY))


def _count(db, *scope) -> int:
    return int(db.scalar(select(func.count()).select_from(CsConsultRecord).where(*scope)) or 0)


def _ensure_source(db) -> CsConsultSource:
    row = _source_row(db)
    if row is None:
        row = CsConsultSource(source_key=SOURCE_KEY, config=default_config(), summary={})
        db.add(row)
        db.commit()
        row = _source_row(db)
    return row


# ---------- T01 找当年的工作表 ----------


def test_t01_pick_sheet():
    assert pick_sheet(["2026年"], 2026) == "2026年"
    assert pick_sheet(["2026"], 2026) == "2026"
    assert pick_sheet(["2026", "2026年"], 2026) == "2026年"  # 两个都存在时优先「2026年」
    assert pick_sheet(["2025年", "汇总"], 2026) == ""


# ---------- T02 读取工作表内容 ----------


def test_t02_parse_sheet():
    # 打乱 8 列顺序后仍能按标题找到各列
    order = [4, 6, 0, 7, 1, 5, 3, 2]
    values = ["张三", "企业微信-智威清阳校园电话卡", "智慧校园", "信息咨询", "2026-10-01", "删除亲情电话", "甲", "已解决"]
    sheet = {"id": "s", "name": "2026年", "range": "A1:H2", "merges": [], "rows": [
        {"row": 1, "cells": [{"value": HEADERS[i]} for i in order]},
        {"row": 2, "cells": [{"value": values[i]} for i in order]},
    ]}
    records, stats = parse_sheet(sheet, 2026)
    assert len(records) == 1 and stats["rows"] == 1
    rec = records[0]
    assert (rec["customer_name"], rec["source_text"], rec["source_prefix"], rec["project_name"],
            rec["problem_type"], rec["owner_name"]) == (
        "张三", "企业微信-智威清阳校园电话卡", "企业微信", "智慧校园", "信息咨询", "甲")
    assert rec["resolved"] is True and rec["filled_at"] == _dt(2026, 10, 1)

    # 整行（8 个字段全部为空）被跳过；进度为空/处理中 → 未解决
    sheet2 = {"id": "s", "name": "2026年", "range": "A1:H3", "merges": [], "rows": [
        {"row": 1, "cells": [{"value": h} for h in HEADERS]},
        {"row": 2, "cells": [None] * 8 + [{"value": "其它列备注"}]},  # 8 个目标字段全空
        {"row": 3, "cells": [{"value": "李四"}, {"value": "电话-x"}, {"value": ""}, {"value": "信息咨询"},
                             {"value": "2026/10/2"}, {"value": "问题"}, {"value": "乙"}, {"value": "处理中"}]},
    ]}
    records2, stats2 = parse_sheet(sheet2, 2026)
    assert stats2["rows"] == 1 and stats2["skipped"] == 1
    assert records2[0]["resolved"] is False and records2[0]["source_prefix"] == "电话"

    # 缺少必须有列（填写时间）时报错
    bad_rows = [
        {"row": 1, "cells": [{"value": h} for h in HEADERS[:4] + ["问题描述", "负责人", "进度情况"]]},
        {"row": 2, "cells": [{"value": "张三"}, {"value": "企业微信"}, {"value": "智慧校园"},
                             {"value": "信息咨询"}, {"value": "描述"}, {"value": "甲"}, {"value": "已解决"}]},
    ]
    with pytest.raises(BizError, match="缺少列"):
        parse_sheet({"id": "s", "name": "2026年", "range": "A1:G2", "merges": [], "rows": bad_rows}, 2026)


# ---------- T03 填写时间的识别 ----------


def test_t03_parse_fill_time():
    assert parse_fill_time(datetime(2026, 1, 2, 10, 30), 2026)[0] == _dt(2026, 1, 2, 10, 30)
    expected_serial = datetime.combine(EXCEL_EPOCH + timedelta(days=45000), time(0), tzinfo=TZ)
    assert parse_fill_time(45000, 2026)[0] == expected_serial
    assert parse_fill_time("2026-01-02", 2026)[0] == _dt(2026, 1, 2)
    assert parse_fill_time("2026/1/2 10:30", 2026)[0] == _dt(2026, 1, 2, 10, 30)
    assert parse_fill_time("2026年1月2日", 2026)[0] == _dt(2026, 1, 2)
    assert parse_fill_time("1月2日", 2026)[0] == _dt(2026, 1, 2)  # 只有月日：年份取工作表年份
    assert parse_fill_time("1/2", 2027)[0] == _dt(2027, 1, 2)
    at, raw = parse_fill_time("上周三", 2026)
    assert at is None and raw == "上周三"
    assert parse_fill_time("", 2026) == (None, "")
    assert channel_prefix("企业微信-智威清阳校园电话卡") == "企业微信"
    assert channel_prefix("企业微信－全角横线") == "企业微信"
    assert channel_prefix("线下咨询") == "线下咨询"
    assert channel_prefix("") == ""


# ---------- T04 完整同步 ----------


def test_t04_full_sync(client, login, db, fake_sync):
    base = _count(db)
    fake_sync["revision"], fake_sync["sheets"] = "r1", [make_sheet([
        ["客户A", "企业微信-群", "智慧校园", "信息咨询", "2026-10-01", "问题1", "甲", "已解决"],
        ["客户B", "电话-x", "综合安防", "故障报修", "2026-10-02", "问题2", "乙", "处理中"],
        ["客户C", "", "", "", "无法识别", "问题3", "", ""],
    ])]
    result = cs_refresh(db)
    assert result["changed"] is True and result["rows"] == 3
    assert _count(db) == base + 3
    src = _source_row(db)
    assert src.revision == "r1" and src.sheet_name == "2026年" and src.data_year == 2026
    assert src.synced_at is not None and src.last_error is None
    assert (src.summary or {}).get("unparsed_time") == 1
    # 版本号没变时第二次同步被跳过
    result2 = cs_refresh(db)
    assert result2["changed"] is False and _count(db) == base + 3
    # 版本号变化后旧记录被整体替换
    fake_sync["revision"] = "r2"
    fake_sync["sheets"] = [make_sheet([
        ["客户D", "企业微信-群", "智慧校园", "信息咨询", "2026-10-03", "问题4", "甲", "已解决"],
        ["客户E", "电话-y", "", "投诉建议", "2026-10-04", "问题5", "丙", "已解决"],
    ])]
    result3 = cs_refresh(db)
    assert result3["changed"] is True and result3["rows"] == 2
    assert _count(db) == base + 2
    assert _source_row(db).revision == "r2"


def test_large_workbook_reads_consult_columns_through_the_last_row(db, monkeypatch, tmp_path):
    from openpyxl.utils.cell import range_boundaries

    from app.services import contract_workbook_source as workbook, cs_consult_source as svc, wecom_authorization

    svc.configure(db, {"url": TEST_SOURCE_URL})
    monkeypatch.setattr(wecom_authorization, "global_binding", lambda db: {"reader_id": 1, "binding_id": "bound"})
    monkeypatch.setattr(workbook.cli, "_owned", lambda reader_id, binding_id: {"binding_id": binding_id})
    monkeypatch.setattr(workbook.cli, "home", lambda reader_id: tmp_path)
    last_row = 55_454
    revision = 76
    requests = []
    cells_by_row = {
        1: HEADERS,
        20_001: ["甲", "", "智慧校园", "", "2026-10-08", "超过原上限的记录", "客服甲", "已解决"],
        last_row: ["乙", "", "智慧校园", "", "2026-10-09", "最后一行", "客服乙", "已解决"],
    }

    def fetch(reader_id, method, args, binding_id, request_id):
        if method == "sheet.version.get":
            return {"version": revision}
        if method == "sheet.workbook.get":
            return {"sheets": [{"sheet_id": "past", "name": "2025年"},
                               {"sheet_id": "current", "name": "2026年", "range": f"A1:AA{last_row}"}]}
        assert method == "sheet.cells.get" and args["sheet"] == "current"
        left, top, right, bottom = range_boundaries(args["range"])
        requests.append((left, top, right, bottom))
        assert (right - left + 1) * (bottom - top + 1) <= workbook.PAGE_CELLS
        if top == 1:
            assert (left, right, bottom) == (1, 27, 20)
        else:
            assert (left, right) == (2, 9)
        if revision == 77 and bottom == last_row:
            return {"actual_range": args["range"], "cells": [], "truncated": True}
        cells = []
        for index in range(top, bottom + 1):
            values = [None, *cells_by_row.get(index, [None] * 8), *([None] * 18)]
            cells.append(values[left - 1:right])
        return {"actual_range": args["range"], "cells": cells}

    monkeypatch.setattr(workbook.cli, "import_read", fetch)
    result = svc.refresh(db)
    assert result["rows"] == 2
    assert requests[-1][-1] == last_row
    assert all(prior[3] + 1 == following[1] for prior, following in zip(requests, requests[1:]))
    records = select(CsConsultRecord.source_row, CsConsultRecord.description).where(CsConsultRecord.year == 2026)
    expected = [(20_001, "超过原上限的记录"), (last_row, "最后一行")]
    assert list(db.execute(records.order_by(CsConsultRecord.source_row))) == expected

    revision = 77
    with pytest.raises(BizError, match="截断"):
        svc.refresh(db)
    assert _source_row(db).revision == "76"
    assert list(db.execute(records.order_by(CsConsultRecord.source_row))) == expected


# ---------- T05 只动当年数据 ----------


def test_t05_keep_other_years(client, login, db, fake_sync):
    old = _add_record(db, year=2025, customer_name="往年", filled_at=_dt(2025, 5, 10), source_row=1)
    db.commit()
    fake_sync["revision"] = "r5"
    fake_sync["sheets"] = [make_sheet([["客户F", "", "", "", "2026-10-05", "问题", "甲", "已解决"]])]
    cs_refresh(db)
    assert db.get(CsConsultRecord, old.id) is not None  # 往年记录不动
    assert _count(db, CsConsultRecord.year == 2025) == 1


# ---------- T06 同步失败时的保护 ----------


def test_t06_sync_failure(client, login, db, fake_sync):
    _ensure_source(db)
    fake_sync["revision"], fake_sync["sheets"] = "r6", [make_sheet([
        ["客户G", "", "", "", "2026-10-06", "问题", "甲", "已解决"]])]
    cs_refresh(db)
    base = _count(db)
    # 在线表格里没有当年的工作表：原有数据保持不变，错误原因被记录
    fake_sync["revision"] = "r6b"
    fake_sync["sheets"] = [make_sheet([["x", "", "", "", "2025-01-01", "y", "z", "已解决"]], name="2025年")]
    with pytest.raises(BizError, match="工作表"):
        cs_refresh(db)
    assert _count(db) == base
    src = _source_row(db)
    assert src.last_error and "工作表" in src.last_error and src.synced_at is not None


# ---------- T07 定时任务登记 ----------


def test_t07_job_registered():
    import importlib

    importlib.import_module("app.jobs.cs_workbench")
    from app.jobs.registry import JOBS
    job = JOBS.get("cs_consult_sync")
    assert job is not None
    assert job.cron == {"hour": "*/2", "minute": 52}


# ---------- T08 汇总接口 ----------


def test_t08_summary(client, login, db):
    h = login("yangyue")
    base = data(client.get(f"{BASE}/consult/summary", headers=h))
    bk, bm = base["kpi"], base["monthly"]
    with db.begin_nested():
        _add_record(db, customer_name="今A", filled_at=_dt(2026, 10, 20, 9), owner_name="甲",
                    progress="已解决", resolved=True)
        _add_record(db, customer_name="月A", filled_at=_dt(2026, 10, 5), progress="已解决", resolved=True)
        _add_record(db, customer_name="月B", filled_at=_dt(2026, 10, 19), progress="处理中")
        _add_record(db, customer_name="九A", filled_at=_dt(2026, 9, 10), progress="已解决", resolved=True)
        _add_record(db, customer_name="九B", filled_at=_dt(2026, 9, 25), progress="已解决", resolved=True)
        _add_record(db, customer_name="年A", filled_at=_dt(2026, 1, 15), progress="已解决", resolved=True)
        _add_record(db, customer_name="无时", filled_at=None, filled_raw="上周三")
        _add_record(db, year=2025, customer_name="往A", filled_at=_dt(2025, 5, 10), progress="已解决", resolved=True)
        db.commit()
    result = data(client.get(f"{BASE}/consult/summary", headers=h))
    kpi = result["kpi"]
    assert kpi["today"] == bk["today"] + 1            # 当日咨询数量：始终是今天
    assert kpi["month"] == bk["month"] + 3            # 本月（2026-10）
    assert kpi["year"] == bk["year"] + 6              # 年度累计：6 条有填写时间的 2026 记录
    assert kpi["total"] == bk["total"] + 8            # 累计：含无法识别时间与往年的记录
    assert kpi["pending"] == bk["pending"] + 2        # 未解决：月B（处理中）+ 无时
    assert (result["monthly"][9], result["monthly"][8], result["monthly"][0]) == (bm[9] + 3, bm[8] + 2, bm[0] + 1)
    assert sum(result["monthly"]) == kpi["year"]      # 12 个月之和 = 年度累计
    assert result["period"] == {"year": 2026, "month": 10, "label": "2026 年 10 月"}
    assert result["years"][0] == 2026 and 2025 in result["years"]
    assert {"synced_at", "last_error", "sheet_name"} <= set(result["sync"])


# ---------- T09 待处理接口 ----------


def test_t09_pending(client, login, db):
    h = login("yangyue")
    base = data(client.get(f"{BASE}/consult/pending", params={"page_size": 100}, headers=h))
    base_pending = data(client.get(f"{BASE}/consult/summary", headers=h))["kpi"]["pending"]
    with db.begin_nested():
        keep1 = _add_record(db, customer_name="待1", filled_at=_dt(2026, 10, 1), progress="处理中")
        keep2 = _add_record(db, customer_name="待2", filled_at=_dt(2026, 10, 2), progress="")
        _add_record(db, customer_name="决1", filled_at=_dt(2026, 10, 3), progress="已解决", resolved=True)
        db.commit()
    ids = {keep1.id, keep2.id}
    result = data(client.get(f"{BASE}/consult/pending", params={"page_size": 100}, headers=h))
    assert result["total"] == base["total"] + 2
    mine = [item for item in result["items"] if item["id"] in ids]
    assert {item["id"] for item in mine} == ids and all(not item["resolved"] for item in mine)
    kpi = data(client.get(f"{BASE}/consult/summary", headers=h))["kpi"]
    assert kpi["pending"] == base_pending + 2  # 列表总条数 = 待处理问题数量


# ---------- T10 渠道分布和项目分布 ----------


def test_t10_distributions(client, login, db):
    h = login("yangyue")
    base = data(client.get(f"{BASE}/consult/summary", headers=h))
    base_channels = {c["name"]: c["count"] for c in base["channels"]}
    base_projects = {p["name"]: p["count"] for p in base["projects"]}
    with db.begin_nested():
        _add_record(db, customer_name="c1", source_text="企业微信-智威清阳校园电话卡",
                    source_prefix="企业微信", filled_at=_dt(2026, 10, 11), project_name="智慧校园")
        _add_record(db, customer_name="c2", source_text="企业微信-智慧校园技术群",
                    source_prefix="企业微信", filled_at=_dt(2026, 10, 12), project_name="智慧校园")
        _add_record(db, customer_name="c3", source_text="渠道商-某某公司", source_prefix="渠道商",
                    filled_at=_dt(2026, 10, 13), project_name="综合安防")
        _add_record(db, customer_name="c4", source_text="线下咨询", source_prefix="线下咨询",
                    filled_at=_dt(2026, 10, 14), project_name="")
        _add_record(db, customer_name="c5", source_text="", source_prefix="",
                    filled_at=_dt(2026, 10, 15), project_name="")
        db.commit()
    result = data(client.get(f"{BASE}/consult/summary", headers=h))
    channels = {c["name"]: c for c in result["channels"]}
    # 渠道名称 = 咨询来源里第一个短横线前面的文字；无短横线整段作为渠道；空归入「其他」
    assert channels["企业微信"]["count"] == base_channels.get("企业微信", 0) + 2
    assert channels["渠道商"]["count"] == base_channels.get("渠道商", 0) + 1
    assert channels["线下咨询"]["count"] == base_channels.get("线下咨询", 0) + 1
    assert channels["其他"]["count"] == base_channels.get("其他", 0) + 1
    assert sum(c["count"] for c in result["channels"]) == result["kpi"]["month"]  # 各组之和 = 本月条数
    assert abs(sum(c["ratio"] for c in result["channels"]) - 1) < 0.01            # 占比合计 100%
    projects = {p["name"]: p for p in result["projects"]}
    assert projects["智慧校园"]["count"] == base_projects.get("智慧校园", 0) + 2
    assert projects["未填写项目"]["count"] == base_projects.get("未填写项目", 0) + 2
    assert sum(p["count"] for p in result["projects"]) == result["kpi"]["month"]


# ---------- T11 明细接口 ----------


def test_t11_records(client, login, db):
    h = login("yangyue")
    with db.begin_nested():
        late = _add_record(db, customer_name="晚", filled_at=_dt(2026, 10, 20, 18))
        mid = _add_record(db, customer_name="中", filled_at=_dt(2026, 10, 15, 12))
        early = _add_record(db, customer_name="早", filled_at=_dt(2026, 10, 1))
        sep = _add_record(db, customer_name="九月", filled_at=_dt(2026, 9, 30))
        db.commit()
    ids = {late.id, mid.id, early.id}
    first = data(client.get(f"{BASE}/consult/records", headers=h, params={"year": 2026, "month": 10, "page_size": 2}))
    assert first["page_size"] == 2 and first["total"] >= 3 and len(first["items"]) == 2  # 每页 2 条
    collected, page = list(first["items"]), 2
    while len(collected) < first["total"] and page <= 20:
        chunk = data(client.get(f"{BASE}/consult/records", headers=h,
                                params={"year": 2026, "month": 10, "page": page, "page_size": 2}))
        collected.extend(chunk["items"])
        page += 1
    mine = [item for item in collected if item["id"] in ids]
    assert len(mine) == 3
    assert [item["id"] for item in mine] == [late.id, mid.id, early.id]  # 按填写时间从新到旧
    assert first["items"][0]["id"] == late.id                            # 全表最新的记录排在第 1 页第 1 行
    sep_ids = {item["id"] for item in data(client.get(
        f"{BASE}/consult/records", headers=h, params={"year": 2026, "month": 9}))["items"]}
    assert sep.id in sep_ids and not (ids & sep_ids)  # 只返回所选月份的记录


# ---------- T12 客服绩效与结果保存（固化） ----------


def test_t12_performance_and_settle(client, login, db, fake_sync):
    from app.core.db import SessionLocal

    with SessionLocal.begin() as db2:
        db2.execute(delete(CsConsultRecord))
        db2.execute(delete(CsPerformanceMonthly))
        for i in range(5):  # 甲 2026-09 共 5 条，其中 3 条已解决
            _add_record(db2, customer_name=f"a{i}", owner_name="甲", filled_at=_dt(2026, 9, 5, i + 8),
                        progress="已解决" if i < 3 else "处理中", resolved=i < 3)
        for i in range(3):  # 乙 2026-09 共 3 条，其中 1 条已解决
            _add_record(db2, customer_name=f"b{i}", owner_name="乙", filled_at=_dt(2026, 9, 6, i + 8),
                        progress="已解决" if i < 1 else "处理中", resolved=i < 1)
        _add_record(db2, customer_name="o1", owner_name="甲", filled_at=_dt(2026, 10, 12), progress="已解决", resolved=True)
        _add_record(db2, customer_name="o2", owner_name="甲", filled_at=_dt(2026, 10, 13))
        src = _ensure_source(db2)
        src.revision = "r12"  # 让下一次同步走「表格没有变化」路径，只触发固化
        src.data_year = 2026
        db2.commit()
    fake_sync["revision"] = "r12"
    cs_refresh(db)
    # 实时计算：部门 8 条、2 人、人均 4；甲 5/3 → 比值 1.25 封顶 1.2 → 处理量 60，解决率 30，分数 90
    rows = {row.agent_name: row for row in db.scalars(
        select(CsPerformanceMonthly).where(CsPerformanceMonthly.year == 2026, CsPerformanceMonthly.month == 9)).all()}
    assert set(rows) == {"甲", "乙"}
    jia, yi = rows["甲"], rows["乙"]
    assert (jia.handled, jia.resolved, jia.dept_total, jia.agent_count) == (5, 3, 8, 2)
    assert float(jia.dept_avg) == 4.0 and abs(float(jia.resolve_rate) - 0.6) < 1e-6
    assert (float(jia.volume_score), float(jia.resolve_score), float(jia.score)) == (60.0, 30.0, 90.0)
    assert (float(yi.volume_score), float(yi.resolve_score), float(yi.score)) == (37.5, 16.7, 54.2)
    # 已结束的月份接口返回固化结果
    h = login("yangyue")
    settled = data(client.get(f"{BASE}/performance", headers=h, params={"year": 2026, "month": 9}))
    assert settled["settled"] is True and settled["dept_total"] == 8
    assert {row["agent"]: (row["handled"], round(row["score"], 1)) for row in settled["rows"]} == {
        "甲": (5, 90.0), "乙": (3, 54.2)}
    # 模拟表格后来把 9 月的一条改成「已解决」：固化结果不变，当前月实时变化
    changed_id = db.scalar(select(CsConsultRecord.id).where(
        CsConsultRecord.owner_name == "甲", CsConsultRecord.resolved.is_(False),
        CsConsultRecord.filled_at >= _dt(2026, 9, 1), CsConsultRecord.filled_at < _dt(2026, 10, 1)))
    with SessionLocal.begin() as db2:
        row = db2.get(CsConsultRecord, changed_id)
        row.resolved, row.progress = True, "已解决"
    cs_refresh(db)
    settled2 = data(client.get(f"{BASE}/performance", headers=h, params={"year": 2026, "month": 9}))
    assert {row["agent"]: row["resolved"] for row in settled2["rows"]}["甲"] == 3  # 固化结果不变
    current = data(client.get(f"{BASE}/performance", headers=h, params={"year": 2026, "month": 10}))
    assert current["settled"] is False and current["dept_total"] == 2 and current["agent_count"] == 1
    row10 = next(row for row in current["rows"] if row["agent"] == "甲")
    assert (row10["handled"], row10["resolved"]) == (2, 1)
    assert (round(row10["volume_score"], 1), round(row10["resolve_score"], 1), round(row10["score"], 1)) == (50.0, 25.0, 75.0)
    # 再执行一次同步：上个月的结果不会重复写入
    cs_refresh(db)
    assert db.scalar(select(func.count()).select_from(CsPerformanceMonthly).where(
        CsPerformanceMonthly.year == 2026, CsPerformanceMonthly.month == 9)) == 2


# ---------- T13 校付通接口 ----------


def test_t13_xft(client, login, db):
    h = login("yangyue")
    base = data(client.get(f"{BASE}/xft/summary", headers=h))
    base_records = data(client.get(f"{BASE}/xft/records", headers=h))
    pending_base = data(client.get(f"{BASE}/xft/records", headers=h, params={"pending": True}))["total"]
    with db.begin_nested():
        db.add(CsXftConsult(complaint_type="投诉", customer_account="13800000001", order_amount=59.5,
                            problem_type="信息咨询", description="x", contact="13800000001", complaint_count=1,
                            escalated="否", created_on=_dt(2026, 10, 20, 10), channel="企业微信",
                            status="已解决", resolved=True))
        db.add(CsXftConsult(complaint_type="投诉", customer_account="13800000002", order_amount=200,
                            problem_type="投诉建议", description="y", contact="13800000002", complaint_count=2,
                            escalated="是", created_on=_dt(2026, 10, 19, 10), channel="电话",
                            status="处理中", resolved=False))
        db.add(CsXftConsult(complaint_type="咨询", customer_account="13800000003", order_amount=29.9,
                            problem_type="信息咨询", description="z", contact="13800000003", complaint_count=1,
                            escalated="否", created_on=_dt(2026, 9, 1, 10), channel="公众号",
                            status="处理中", resolved=False))
        db.commit()
    kpi = data(client.get(f"{BASE}/xft/summary", headers=h))["kpi"]
    assert kpi["today"] == base["kpi"]["today"] + 1
    assert kpi["month"] == base["kpi"]["month"] + 2
    assert kpi["year"] == base["kpi"]["year"] + 3
    assert kpi["total"] == base["kpi"]["total"] + 3
    assert kpi["pending"] == base["kpi"]["pending"] + 2
    # 同步状态块与 A1 相同的三个字段（数据来自共享 Excel 同步）
    assert {"synced_at", "last_error", "sheet_name"} <= set(
        data(client.get(f"{BASE}/xft/summary", headers=h))["sync"])
    result = data(client.get(f"{BASE}/xft/records", headers=h, params={"year": 2026, "month": 10}))
    assert result["total"] == base_records["total"] + 2
    first = result["items"][0]
    assert first["order_amount"] == "59.50" and first["resolved"] is True  # 金额两位小数字符串、按创建时间倒序
    empty = data(client.get(f"{BASE}/xft/records", headers=h, params={"year": 2025, "month": 1}))
    assert empty["total"] == 0 and empty["items"] == []
    # pending=true：只返回处理状态非「已解决」的全部记录（不限年月），总条数与卡片数字一致
    pending = data(client.get(f"{BASE}/xft/records", headers=h, params={"pending": True, "page_size": 100}))
    assert pending["total"] == pending_base + 2
    assert pending["total"] == kpi["pending"]
    assert all(not item["resolved"] for item in pending["items"])
    # 待处理模式忽略 year/month 参数（卡片数字是全部时间的口径）
    forced = data(client.get(f"{BASE}/xft/records", headers=h,
                             params={"pending": True, "year": 2025, "month": 1, "page_size": 100}))
    assert forced["total"] == pending["total"]
    # 分页仍生效：每页 1 条时 items 只有 1 条
    paged = data(client.get(f"{BASE}/xft/records", headers=h, params={"pending": True, "page": 1, "page_size": 1}))
    assert paged["total"] == pending["total"] and len(paged["items"]) == 1


# ---------- T14 权限 ----------


def test_t14_permissions(client, login):
    outsider = login("zengli")  # 普通员工，没有 service 菜单键
    for url in ("consult/summary", "consult/records", "consult/pending", "xft/summary", "xft/records",
                "xft/source", "performance"):
        assert client.get(f"{BASE}/{url}", headers=outsider).status_code == 403
    staff = login("yangyue")  # 客服专员可以正常访问
    assert client.get(f"{BASE}/consult/summary", headers=staff).status_code == 200
    assert client.get(f"{BASE}/performance", headers=staff).status_code == 200
    # 数据来源配置仅系统管理员（咨询记录与校付通都是）
    assert client.get(f"{BASE}/consult/source", headers=staff).status_code == 403
    assert client.put(f"{BASE}/consult/source", headers=staff, json={"url": TEST_SOURCE_URL}).status_code == 403
    assert client.get(f"{BASE}/xft/source", headers=staff).status_code == 403
    assert client.put(f"{BASE}/xft/source", headers=staff, json={"url": TEST_SOURCE_URL}).status_code == 403
    admin = login("admin")
    assert client.get(f"{BASE}/consult/source", headers=admin).status_code == 200
    saved = data(client.put(f"{BASE}/consult/source", headers=admin, json={"url": TEST_SOURCE_URL, "enabled": True}))
    assert saved["config"]["url"] == TEST_SOURCE_URL and saved["config"]["enabled"] is True
    assert client.put(f"{BASE}/consult/source", headers=admin,
                      json={"url": "wedrive:not_a_sheet"}).status_code == 400  # 只接受在线表格链接
    assert client.put(f"{BASE}/consult/source", headers=admin, json={"url": "不合法地址"}).status_code == 400
    # 校付通来源：GET 可读；链接非法时拒绝保存（不落库，保持未配置状态，由 T16 完成配置）
    assert client.get(f"{BASE}/xft/source", headers=admin).status_code == 200
    assert client.put(f"{BASE}/xft/source", headers=admin, json={"url": "不合法地址"}).status_code == 400
    assert client.put(f"{BASE}/xft/source", headers=admin, json={"url": "wedrive:not_a_sheet"}).status_code == 400


# ---------- T15 入口接口 D1 ----------


@pytest.fixture(scope="module")
def alarm_project(client):
    from app.core.db import SessionLocal

    with SessionLocal.begin() as db:
        admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
        existing = db.scalars(select(OpsProject).where(
            func.trim(OpsProject.name) == "一键报警", OpsProject.status != "deleted")).all()
        saved = {row.id: row.name for row in existing}
        for row in existing:
            row.name = "其他测试中的同名项目"
        project = OpsProject(name="一键报警", category="一键报警", owner_id=admin.id)
        db.add(project)
        db.flush()
        pid = project.id
    yield pid
    with SessionLocal.begin() as db:
        db.execute(delete(OpsProject).where(OpsProject.id == pid))
        for ident, name in saved.items():
            db.get(OpsProject, ident).name = name


def test_t15_alarm_entry(client, login, alarm_project):
    admin = data(client.get(f"{BASE}/alarm-entry", headers=login("admin")))
    assert admin["accessible"] is True and admin["project_id"] == alarm_project
    staff = data(client.get(f"{BASE}/alarm-entry", headers=login("yangyue")))
    assert staff["accessible"] is False and staff["project_id"] is None  # 非项目成员不报错、返回不可查看


# ---------- T16 校付通数据来源与同步 ----------


XFT_HEADERS = ["投诉类型", "客户账号", "订单金额", "问题类型", "问题描述", "投诉人联系方式",
               "投诉次数", "是否升级投诉", "创建时间", "最近处理时间", "渠道来源", "处理状态"]


def make_xft_sheet(rows, name="2026年"):
    """构造校付通共享 Excel 快照。rows 每行是 12 列取值列表（第 1 行视为标题行）。"""
    all_rows = [XFT_HEADERS, *rows]
    out = []
    for i, row in enumerate(all_rows, start=1):
        cells = [{"value": v} if v is not None else None for v in row]
        if any(c is not None for c in cells):
            out.append({"row": i, "cells": cells})
    return {"id": "s1", "name": name, "range": f"A1:L{len(all_rows)}", "merges": [], "rows": out}


def _xft_count(db, *scope) -> int:
    return int(db.scalar(select(func.count()).select_from(CsXftConsult).where(*scope)) or 0)


@pytest.fixture
def fake_xft_sync(monkeypatch):
    """把校付通同步的企微读取与授权替换为可控 mock（与 fake_sync 同一套方式）。"""
    from app.services import wecom_authorization

    state = {"revision": "x1", "sheets": None}

    def fake_fetch(config, previous):
        if previous == state["revision"]:
            return state["revision"], None
        return state["revision"], state["sheets"]

    monkeypatch.setattr(cs_xft_source, "fetch_workbook", fake_fetch)
    monkeypatch.setattr(wecom_authorization, "global_binding",
                        lambda db: {"reader_id": 1, "binding_id": "b" * 32, "configured": True})
    return state


def test_t16_xft_source_sync(client, login, db, fake_xft_sync):
    h = login("yangyue")
    admin = login("admin")
    # 未配置链接时：状态 configured=False，同步直接跳过
    assert data(client.get(f"{BASE}/xft/source", headers=admin))["configured"] is False
    skipped = cs_xft_source.refresh(db)
    assert skipped["skipped"] is True and skipped["changed"] is False
    # 管理员配置共享 Excel 链接后开始同步：只读当年工作表，整体替换当年数据
    saved = data(client.put(f"{BASE}/xft/source", headers=admin, json={"url": TEST_SOURCE_URL}))
    assert saved["configured"] is True and saved["config"]["url"] == TEST_SOURCE_URL
    old = _xft_count(db)
    fake_xft_sync["sheets"] = [
        make_xft_sheet([["投诉", "", "", "", "往年行不读", "", "", "", "2025-05-10", "", "", "已解决"]], name="2025年"),
        make_xft_sheet([
            ["投诉", "13800000001", "¥1,234.50", "退款咨询", "支付失败", "13800000001", "2次", "是",
             "2026-10-01 10:00", "10-03 15:00", "电话", "已解决"],
            ["咨询", "13800000002", "", "订单查询", "查物流", "13800000002", "", "否",
             "无法识别", "", "公众号", "处理中"],
        ]),
    ]
    result = cs_xft_source.refresh(db)
    assert result["changed"] is True and result["rows"] == 2
    assert result["sheet_name"] == "2026年" and result["year"] == 2026
    assert result["message"].startswith("校付通咨询已更新")
    assert _xft_count(db) == old + 2  # 只读入当年工作表的 2 条，2025年 工作表不读
    row = db.scalar(select(CsXftConsult).where(CsXftConsult.year == 2026,
                                               CsXftConsult.customer_account == "13800000001"))
    assert float(row.order_amount) == 1234.5 and row.complaint_count == 2 and row.escalated == "是"
    assert row.resolved is True and row.year == 2026 and row.sheet_name == "2026年" and row.source_row == 2
    assert row.created_on == _dt(2026, 10, 1, 10, 0)
    assert row.handled_on == _dt(2026, 10, 3, 15, 0)  # 只有月日时年份取创建时间的年份
    pending_row = db.scalar(select(CsXftConsult).where(CsXftConsult.year == 2026,
                                                       CsXftConsult.customer_account == "13800000002"))
    assert pending_row.created_on is None and pending_row.created_raw == "无法识别"
    assert pending_row.resolved is False and pending_row.order_amount is None
    st = data(client.get(f"{BASE}/xft/source", headers=admin))
    assert st["last_error"] is None and st["synced_at"] is not None and st["sheet_name"] == "2026年"
    assert st["summary"] == {"rows": 2, "skipped": 0, "unparsed_time": 1}
    # 版本号没变时第二次同步被跳过
    result2 = cs_xft_source.refresh(db)
    assert result2["changed"] is False and _xft_count(db) == old + 2
    # 版本号变化后当年数据整体替换；直接插入的往年数据不动
    with db.begin_nested():
        db.add(CsXftConsult(year=2025, complaint_type="投诉", customer_account="old2025", problem_type="信息咨询",
                            description="往年演示数据", created_on=_dt(2025, 5, 10),
                            status="已解决", resolved=True, sheet_name="2025年", source_row=1))
        db.commit()
    fake_xft_sync["revision"] = "x2"
    fake_xft_sync["sheets"] = [make_xft_sheet([
        ["咨询", "13800000003", 59.5, "信息咨询", "新版内容", "13800000003", 1, "否",
         "2026-10-20 09:00", "", "企业微信", "处理中"],
    ])]
    result3 = cs_xft_source.refresh(db)
    assert result3["changed"] is True and result3["rows"] == 1
    assert _xft_count(db, CsXftConsult.year == 2026) == 1  # 当年旧数据被替换
    assert db.scalar(select(CsXftConsult.customer_account).where(
        CsXftConsult.year == 2026)) == "13800000003"
    assert _xft_count(db, CsXftConsult.year == 2025) == 1  # 往年数据不动
    # 共享 Excel 里没有当年的工作表：报错、原有数据保持不变、错误原因被记录
    fake_xft_sync["revision"] = "x3"
    fake_xft_sync["sheets"] = [make_xft_sheet([[]], name="2025年")]
    before_fail = _xft_count(db)
    with pytest.raises(BizError, match="工作表"):
        cs_xft_source.refresh(db)
    assert _xft_count(db) == before_fail
    st2 = data(client.get(f"{BASE}/xft/source", headers=admin))
    assert st2["last_error"] and "工作表" in st2["last_error"]


# ---------- T17 校付通工作表解析 ----------


def test_t17_xft_parse_sheet():
    # 打乱 12 列顺序后仍能按标题找到各列（物理顺序与标题行顺序一致地打乱）
    order = [8, 0, 2, 3, 4, 5, 6, 7, 9, 10, 11, 1]  # order[i] = 该物理列对应的 XFT_HEADERS 下标
    values = ["投诉", "13800000001", "¥1,234.50", "退款咨询", "支付失败", "13800000001",
              "3次", "是", "2026-10-01 10:00", "10-02", "电话", "处理中"]
    sheet = {"id": "s", "name": "2026年", "range": "A1:L2", "merges": [], "rows": [
        {"row": 1, "cells": [{"value": XFT_HEADERS[i]} for i in order]},
        {"row": 2, "cells": [{"value": values[i]} for i in order]},
    ]}
    records, stats = cs_xft_source.parse_sheet(sheet, 2026)
    assert len(records) == 1 and stats["rows"] == 1
    rec = records[0]
    assert (rec["complaint_type"], rec["customer_account"], rec["problem_type"], rec["contact"]) == (
        "投诉", "13800000001", "退款咨询", "13800000001")
    assert float(rec["order_amount"]) == 1234.5 and rec["complaint_count"] == 3 and rec["escalated"] == "是"
    assert rec["created_on"] == _dt(2026, 10, 1, 10, 0) and rec["created_raw"] == ""
    assert rec["handled_on"] == _dt(2026, 10, 2)  # 只有月日，年份取创建时间
    assert rec["channel"] == "电话" and rec["status"] == "处理中" and rec["resolved"] is False
    assert rec["year"] == 2026 and rec["sheet_name"] == "2026年" and rec["source_row"] == 2

    # 整行（12 个字段全部为空）被跳过；金额/次数取不到时为 None/0
    sheet2 = {"id": "s", "name": "2026年", "range": "A1:L3", "merges": [], "rows": [
        {"row": 1, "cells": [{"value": h} for h in XFT_HEADERS]},
        {"row": 2, "cells": [None] * 12 + [{"value": "备注列"}]},  # 12 个目标字段全空
        {"row": 3, "cells": [{"value": "咨询"}, {"value": "138x"}, {"value": "面议"}, {"value": "信息咨询"},
                             {"value": "问题"}, {"value": ""}, {"value": ""}, {"value": ""},
                             {"value": "上周三"}, {"value": ""}, {"value": ""}, {"value": ""}]},
    ]}
    records2, stats2 = cs_xft_source.parse_sheet(sheet2, 2026)
    assert stats2["rows"] == 1 and stats2["skipped"] == 1 and stats2["unparsed_time"] == 1
    rec2 = records2[0]
    assert rec2["order_amount"] is None and rec2["complaint_count"] == 0
    assert rec2["created_on"] is None and rec2["created_raw"] == "上周三"

    # 缺少必须有列（创建时间、问题描述）时报错
    bad_rows = [
        {"row": 1, "cells": [{"value": h} for h in XFT_HEADERS[:4] + XFT_HEADERS[9:]]},
        {"row": 2, "cells": [{"value": "投诉"}, {"value": "138"}, {"value": "59.5"}, {"value": "信息咨询"},
                             {"value": "10-01"}, {"value": "电话"}, {"value": "已解决"}, {"value": ""}]},
    ]
    with pytest.raises(BizError, match="缺少列"):
        cs_xft_source.parse_sheet({"id": "s", "name": "2026年", "range": "A1:L2", "merges": [], "rows": bad_rows}, 2026)
