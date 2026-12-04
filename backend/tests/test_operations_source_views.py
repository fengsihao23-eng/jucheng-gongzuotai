from io import BytesIO
from types import SimpleNamespace

from openpyxl import Workbook
import pytest

from app.core.response import BizError
from app.services import operations_performance, operations_warehouse_reports as warehouse
from app.services.warehouse_report_layout import parse_report


def source(bucket="其他", month=10, size=1):
    name = f"{bucket}项目2026年{month}月商品库存余额表.xls"
    return {"id": f"file-{month}-{bucket == '其他'}", "type": "file", "file_name": name, "space_id": "approved-space",
            "file_size": size, "update_time": "2026-11-05 10:00:00",
            "path": f"综合部月度报表共享库/仓库报表/{month}月份/2026.{month}月库存/8、{bucket}项目/{name}"}


def inventory(headers=None):
    book = Workbook()
    sheet = book.active
    sheet.title = "商品库存余额表"
    sheet.append(["商品库存余额表"])
    sheet.append(["库存日期:2026-10-31"])
    sheet.append(["序号", "商品名称", "规格型号", "单位", "其他", None, None, None, "学科项目"])
    measures = list(headers or ("期初库存数量", "入库数量", "出库数量", "月末库存数量"))
    sheet.append([None] * 4 + measures + measures)
    sheet.append([1, "物料甲", "M-A", "盒", 3, 0, 0, 3, 0, 4, 4, 0])
    sheet.append([2, "物料乙", "M-B", "台", 2, 0, 1, 1])
    sheet.append(["合计", None, None, None, 5, 0, 1, 4, 0, 4, 4, 0])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_inventory_source_folder_and_month_are_checked():
    old = source(month=9)
    latest = source()
    other = dict(source("智慧校园"), path=source("智慧校园")["path"].replace("仓库报表", "测试目录"))
    wrong_month = dict(source(month=11), path=source(month=11)["path"].replace("11月份", "10月份"))
    candidates = tuple(warehouse.catalog(lambda *_: {"files": [old, latest, other, wrong_month]}))
    assert len(candidates) == 2 and warehouse._newest(candidates, "其他")["period"] == "2026-10"


def test_inventory_keeps_units_and_zero_values_and_scopes_shared_group():
    [sheet] = parse_report(inventory(), ".xlsx", "2026-10")
    assert sheet["fields"] == ["序号", "商品名称", "规格型号", "单位"]
    assert sheet["groups"][0]["totals"] == ["5", "0", "1", "4"]
    expected = warehouse._sheet_view(sheet, "学科项目")
    [group] = expected["groups"]
    assert group["rows"] == [["1", "物料甲", "M-A", "盒", "0", "4", "4", "0"]]
    assert group["columns"][-1] == "月末库存数量"
    assert not warehouse._sheet_view(sheet, "某个无关仓库")["groups"]
    with pytest.raises(BizError, match="日期"):
        parse_report(inventory(), ".xlsx", "2026-11")
    with pytest.raises(BizError, match="表头"):
        parse_report(inventory(("期初库存数量", "出库数量", "入库数量", "月末库存数量")), ".xlsx", "2026-10")


def test_project_income_has_only_the_matched_performance_row(monkeypatch):
    report = {"year": 2026, "months": [1, 2], "summary": {"total": "24"},
              "projects": [{"name": "一键报警", "total": "24", "amounts": ["13", "11"]},
                           {"name": "学科项目", "total": "0", "amounts": ["0", "0"]}]}
    monkeypatch.setattr(operations_performance, "_fixed_source", lambda db: None)
    monkeypatch.setattr(operations_performance, "_view", lambda *args: {"source": {}, "report": report})
    mapped = operations_performance.project_income(None, None, SimpleNamespace(name="学科运营"))
    assert mapped["report"] == {"year": 2026, "months": [1, 2], "summary": report["projects"][1]}
    assert operations_performance.project_income(None, None, SimpleNamespace(name="无对应项目"))["report"] is None


def test_arrears_read_only_needs_cells_without_relaxing_contracts():
    from app.services.contract_workbook_source import read_online

    calls = []
    def fetch(method, params):
        calls.append(method)
        if method == "sheet.version.get":
            return {"version": 1}
        if method == "sheet.workbook.get":
            return {"sheets": [{"sheet_id": "one", "name": "电信催收", "range": "A1:A1"}]}
        if method == "sheet.merge.get":
            return {"errcode": 0, "errmsg": "ok"}
        return {"actual_range": "A1:A1", "cells": [["学校名称"]]}

    with pytest.raises(BizError, match="合并单元格"):
        read_online(fetch, "example")
    calls.clear()
    version, [sheet] = read_online(fetch, "example", include_merges=False)
    assert "sheet.merge.get" not in calls
    assert version == "1" and sheet["merges"] == [] and sheet["rows"][0]["cells"] == ["学校名称"]
