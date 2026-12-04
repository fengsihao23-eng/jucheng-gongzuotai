"""欠费概况数据源（微盘目录 Excel「全量」sheet）测试。

独立库 TEST_DB=jucheng_test_arrears_ledger_source；断言均为相对增量，不依赖执行顺序。
重点覆盖：I 列只保留「已安装」、BA 列统计、改动前 17 列映射、目录期次发现、每天 08:30 定时注册。
"""
import io
from decimal import Decimal

import pytest
from conftest import data
from openpyxl import Workbook
from sqlalchemy import func, select

from app.core.response import BizError
from app.models import ArrearsLedger, ArrearsLedgerSource
from app.services import arrears_ledger as ledger_svc
from app.services import arrears_ledger_source as source_svc

from tests.test_arrears import arrears_context  # noqa: F401

BASE = "/api/v1/arrears"


def _workbook_bytes():
    """构造最小「全量」sheet：69 列（A~BQ），关键列 A/C/D/E/F/I/AD..AM/BA。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "全量"
    header = [""] * 69
    header[0] = "(返回顶部)"
    header[1] = "序"
    header[2] = "区域"
    header[3] = "学校名称(全市全量)"
    header[4] = "计费个数"
    header[5] = "学校名称(中心校)(隐藏"
    header[8] = "结果判定"
    for letter, label in (("AD", "计费月份(移动合同次月)"), ("AE", "销账月份"),
                          ("AF", "每月应交额"), ("AG", "应缴月份"), ("AH", "销账金额"),
                          ("AI", "减免金额"), ("AJ", "累计金额"), ("AK", "已缴月份"),
                          ("AL", "应补缴月份"), ("AM", "补缴未销账"), ("BA", "应补缴金额")):
        from openpyxl.utils.cell import column_index_from_string
        header[column_index_from_string(letter) - 1] = label
    ws.append(header)
    from openpyxl.utils.cell import column_index_from_string
    ba = column_index_from_string("BA") - 1
    al = column_index_from_string("AL") - 1
    e = column_index_from_string("E") - 1
    b = column_index_from_string("B") - 1

    def row(group, school, area, status, amount, months, seq):
        cells = [""] * 69
        cells[0] = group
        cells[1] = seq
        cells[2] = area
        cells[3] = school
        cells[4] = 3
        cells[5] = school
        cells[8] = status
        cells[al] = months
        cells[e] = 15
        cells[ba] = amount
        return cells

    # 已安装：电信 2 行（100 + 250）、移动 1 行（400）
    ws.append(row("电信总体", "第一中学", "城关区", "已安装", 100, 2, 1))
    ws.append(row("电信总体", "第二中学", "高新区", "已安装", 250, 5, 2))
    ws.append(row("移动总体", "第三中学", "阳春", "已安装", 400, 8, 3))
    # 非「已安装」：撤校 / 空 / 其它状态一律不读入
    ws.append(row("电信总体", "撤校中学", "城关区", "撤校", 99999, 30, 4))
    ws.append(row("移动总体", "待装中学", "阳东", "未安装", 88888, 20, 5))
    ws.append(row("电信总体", "空状态中学", "新区", "", 77777, 10, 6))
    # A 列无运营商前缀的行也跳过
    ws.append(row("未知分组", "其它中学", "其它", "已安装", 66666, 1, 7))
    other = wb.create_sheet("总体情况")
    other.append(["摘要"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module", autouse=True)
def clean_ledger(client):
    """模块级清空欠费明细，避免与种子数据互相干扰；测试自行构造数据。"""
    from app.core.db import SessionLocal
    session = SessionLocal()
    try:
        session.execute(ArrearsLedger.__table__.delete())
        session.commit()
    finally:
        session.close()
    yield


# ------------------------------------------------------------------ 解析规则

def test_parse_workbook_filters_i_column_and_sums_ba():
    rows, summary = source_svc.parse_workbook(_workbook_bytes())
    assert len(rows) == 3, "I 列只保留「已安装」，其余状态与非运营商行都不读入"
    assert summary["skipped"] == 4
    assert Decimal(summary["telecom"]) == Decimal("350")   # 100 + 250，按 BA 列
    assert Decimal(summary["mobile"]) == Decimal("400")
    assert Decimal(summary["total"]) == Decimal("750")
    assert all(r["status"] == "已安装" for r in rows)
    assert {r["operator"] for r in rows} == {"telecom", "mobile"}


def test_parse_workbook_keeps_17_legacy_columns():
    rows, _ = source_svc.parse_workbook(_workbook_bytes())
    keys = {c["key"] for c in source_svc.LEDGER_COLUMNS}
    assert len(keys) == 17
    for row in rows:
        assert set(row["values"]) == keys
    telecom = [r for r in rows if r["operator"] == "telecom"]
    assert telecom[0]["values"]["school_name"] == "第一中学"
    assert telecom[0]["values"]["amount"] == "100"
    assert telecom[1]["values"]["arrears_months"] == 5
    assert all(c["letter"] == "BA" for c in source_svc.LEDGER_COLUMNS if c["key"] == "amount")


def test_parse_workbook_rejects_missing_sheet_or_wrong_header():
    wb = Workbook()
    wb.active.title = "其它"
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(BizError):
        source_svc.parse_workbook(buf.getvalue())

    wb2 = Workbook()
    ws = wb2.active
    ws.title = "全量"
    ws.append(["占位"] * 69)
    ws.append(["已安装"] * 69)
    buf2 = io.BytesIO()
    wb2.save(buf2)
    with pytest.raises(BizError):
        source_svc.parse_workbook(buf2.getvalue())


# ------------------------------------------------------------------ 目录发现

def test_discover_files_picks_latest_period_and_ignores_non_xlsx():
    def fake_fetch(method, payload):
        assert method == "disk.files.search"
        return {"files": [
            {"id": "f-old", "file_name": "一键报警项目情况261027.xlsx", "update_time": "2026-10-27"},
            {"id": "f-new", "file_name": "一键报警项目情况261127.xlsx", "update_time": "2026-11-27"},
            {"id": "f-doc", "file_name": "说明.docx", "update_time": "2026-12-01"},
            {"id": "f-latest", "file_name": "一键报警项目情况261201.xlsx", "update_time": "2026-12-01"},
        ], "has_more": False}
    files = source_svc.discover_files(fake_fetch, {"keywords": "一键报警项目情况", "space_keywords": "欠款台账"})
    assert [f["file_id"] for f in files] == ["f-latest", "f-new", "f-old"], "按期次倒序，最新一期在前"
    assert all(f["period"] for f in files)
    assert "f-doc" not in {f["file_id"] for f in files}, "非 Excel 文件不进入期次清单"


def test_discover_files_requires_directory_config():
    with pytest.raises(BizError):
        source_svc.discover_files(lambda m, p: {"files": []}, {})


# ------------------------------------------------------------------ 目录配置 / 快照覆盖

def test_configure_and_status_roundtrip(client, login, db, arrears_context):
    h = login("admin")
    body = data(client.put(f"{BASE}/ledger/source", json={
        "space_keywords": "欠款台账目录", "keywords": "一键报警项目情况",
        "sheet_name": "全量", "enabled": True}, headers=h))
    assert body["configured"] is True
    assert body["directory"] == "欠款台账目录"
    assert body["keywords"] == "一键报警项目情况"
    again = data(client.get(f"{BASE}/ledger/source", headers=h))
    assert again["directory"] == "欠款台账目录"
    assert isinstance(again["files"], list)


def test_refresh_without_directory_is_explicit_skip(client, login, db, arrears_context):
    """未配置目录时不报错也不假刷新，给出明确原因。"""
    db.execute(ArrearsLedgerSource.__table__.delete())
    db.commit()
    h = login("admin")
    body = data(client.post(f"{BASE}/ledger/refresh", json={"file_id": ""}, headers=h))
    assert body["changed"] is False and body["skipped"] is True
    assert "尚未配置" in body["reason"]


def test_replace_rows_overwrites_snapshot_and_overview_uses_ba(client, login, db):
    """整份覆盖只读快照；三卡金额按 BA 列求和且总欠费 = 电信 + 移动。"""
    from app.core.db import SessionLocal
    rows, summary = source_svc.parse_workbook(_workbook_bytes())
    session = SessionLocal()
    try:
        source_svc._replace_rows(session, rows, "20261127", summary)
        session.commit()
    finally:
        session.close()

    h = login("admin")
    overview = data(client.get(f"{BASE}/overview", headers=h))
    assert Decimal(overview["telecom"]) == Decimal("350")
    assert Decimal(overview["mobile"]) == Decimal("400")
    assert Decimal(overview["total"]) == Decimal("750")
    assert Decimal(overview["total"]) == Decimal(overview["telecom"]) + Decimal(overview["mobile"])

    ledger = data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))
    assert ledger["total"] == 3
    assert len(ledger["columns"]) == 17
    assert {c["key"] for c in ledger["columns"]} == {c["key"] for c in source_svc.LEDGER_COLUMNS}
    assert ledger["amount_total"] == "750" or Decimal(str(ledger["amount_total"])) == Decimal("750")
    assert all(set(item["values"]) == {c["key"] for c in source_svc.LEDGER_COLUMNS}
               for item in ledger["items"])

    # C/D 运营商锁定，金额与三卡一致
    telecom = data(client.get(f"{BASE}/ledger", params={"op": "telecom", "size": 100}, headers=h))
    mobile = data(client.get(f"{BASE}/ledger", params={"op": "mobile", "size": 100}, headers=h))
    assert telecom["total"] == 2 and mobile["total"] == 1
    assert all(item["operator"] == "telecom" for item in telecom["items"])
    assert all(item["operator"] == "mobile" for item in mobile["items"])


def test_numeric_column_full_sort_before_paging(client, login):
    """数值列三态排序：先过滤 → 全量排序 → 再分页，不是当前页内排序。"""
    h = login("admin")
    asc = data(client.get(f"{BASE}/ledger", params={
        "op": "all", "size": 2, "page": 1, "sort_key": "amount", "sort_dir": "asc"}, headers=h))
    page2 = data(client.get(f"{BASE}/ledger", params={
        "op": "all", "size": 2, "page": 2, "sort_key": "amount", "sort_dir": "asc"}, headers=h))
    values = [Decimal(str(item["values"]["amount"])) for item in asc["items"] + page2["items"]]
    assert values == sorted(values)
    desc = data(client.get(f"{BASE}/ledger", params={
        "op": "all", "size": 100, "sort_key": "amount", "sort_dir": "desc"}, headers=h))
    assert [Decimal(str(i["values"]["amount"])) for i in desc["items"]] == [Decimal("400"), Decimal("250"), Decimal("100")]


def test_both_arrears_sources_follow_two_hour_schedule():
    from app.jobs import load_all
    from app.jobs.registry import JOBS
    load_all()
    for name, minute in (("arrears_ledger_sync", 55), ("arrears_workbook_sync", 58)):
        assert JOBS[name].automatic_sync
        assert JOBS[name].cron == {"hour": "*/2", "minute": minute}


# ------------------------------------------------------------ 全局企微授权统一

def _global_state(reader_id=880002, binding_id="e" * 32):
    return {"configured": True, "source_key": "qa-ledger-global", "reader_id": reader_id,
            "binding_id": binding_id, "connection_available": True,
            "authorization_required": False, "authorization_label": None,
            "last_error": None, "stale": False}


def test_refresh_uses_global_binding_and_overwrites_ledger(client, login, db, monkeypatch):
    """config 不带 reader_id 时取全局绑定；成功读目录 Excel 并整份覆盖只读快照。"""
    import app.services.wecom_authorization as wecom_auth
    import app.services.wecom_cli_service as cli

    g = _global_state()
    monkeypatch.setattr(wecom_auth, "global_binding", lambda _db: dict(g))
    seen = []
    monkeypatch.setattr(cli, "_owned", lambda uid, bid=None: (
        seen.append((uid, bid)) or {"binding_id": bid}))
    monkeypatch.setattr(cli, "import_read", lambda uid, method, payload, bid, rid: (
        seen.append((uid, bid, method)) or {"files": [], "has_more": False}))

    def fake_discover(fetch, cfg):
        fetch("disk.files.search", {"keywords": []})
        return [{"file_id": "f-qa", "file_name": "一键报警项目情况261201.xlsx",
                 "update_time": "2026-12-01", "period": "20261201"}]

    monkeypatch.setattr(source_svc, "discover_files", fake_discover)
    monkeypatch.setattr(source_svc, "_download", lambda *a: _workbook_bytes())
    source_svc.configure(db, {"space_keywords": "QA目录", "keywords": "一键报警项目情况",
                              "enabled": True, "sheet_name": "全量"})

    result = source_svc.refresh(db, force=True)
    assert result["changed"] is True
    assert int(db.scalar(select(func.count(ArrearsLedger.id))) or 0) == 3, "整份覆盖为本测试构造的 3 行"
    assert (g["reader_id"], g["binding_id"]) in seen
    assert any(s[2] == "disk.files.search" for s in seen if len(s) == 3)

    db.expire_all()
    src = db.scalar(select(ArrearsLedgerSource))
    assert "reader_id" not in (src.config or {}), "目录配置不保存第二份读取账号"


def test_refresh_without_binding_uses_official_forbidden_message(client, login, db, monkeypatch):
    """无全局绑定时沿用 wecom_cli_service 的官方文案，不再自造授权提示。"""
    import app.services.wecom_authorization as wecom_auth

    monkeypatch.setattr(wecom_auth, "global_binding", lambda _db: {
        "configured": False, "source_key": None, "reader_id": None, "binding_id": None,
        "connection_available": False, "authorization_required": False,
        "authorization_label": None, "last_error": None, "stale": True})
    source_svc.configure(db, {"space_keywords": "QA目录", "keywords": "一键报警项目情况",
                              "enabled": True, "sheet_name": "全量"})
    with pytest.raises(BizError) as info:
        source_svc.refresh(db, force=True)
    assert "当前账号没有可用的企业微信 CLI 个人连接" in str(info.value)
    db.expire_all()
    src = db.scalar(select(ArrearsLedgerSource))
    assert "企微读取账号未授权" not in (src.last_error or "")


def test_refresh_passthrough_official_40301_message(client, login, db, monkeypatch):
    """850003/851008 的 40301 官方文案原样透传，不改写。"""
    import app.services.wecom_authorization as wecom_auth
    import app.services.wecom_cli_service as cli

    monkeypatch.setattr(wecom_auth, "global_binding", lambda _db: _global_state())
    monkeypatch.setattr(cli, "_owned", lambda uid, bid=None: {"binding_id": bid})

    def raising_fetch(method, payload):
        raise BizError(40301, "企微机器人文档授权已过期")

    monkeypatch.setattr(source_svc, "_cli_fetch", lambda *a: raising_fetch)
    monkeypatch.setattr(source_svc, "discover_files",
                        lambda fetch, cfg: fetch("disk.files.search", {}))
    source_svc.configure(db, {"space_keywords": "QA目录", "keywords": "一键报警项目情况",
                              "enabled": True, "sheet_name": "全量"})
    with pytest.raises(BizError) as info:
        source_svc.refresh(db, force=True)
    assert str(info.value) == "企微机器人文档授权已过期"
    db.expire_all()
    src = db.scalar(select(ArrearsLedgerSource))
    assert src.last_error == "企微机器人文档授权已过期"


def test_configure_does_not_touch_global_row(client, login, db):
    """保存目录配置后全局来源行（唯一授权来源）内容不变。"""
    from app.models import ContractWorkbook

    def snap():
        return sorted((r.id, r.source_key, str(r.config), str(r.sheets), r.revision)
                      for r in db.scalars(select(ContractWorkbook)).all())

    before = snap()
    source_svc.configure(db, {"space_keywords": "QA目录2", "keywords": "一键报警项目情况",
                              "enabled": True, "sheet_name": "全量"})
    db.expire_all()
    assert snap() == before
