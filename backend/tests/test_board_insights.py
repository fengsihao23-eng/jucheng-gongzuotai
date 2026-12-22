"""经营看板分组只从签约同一批明细聚合，空值和期间可下钻核对。"""
from decimal import Decimal

from tests.conftest import data
from tests.test_business_workbook import source_only, sales, sales_row  # noqa: F401


def test_signing_breakdown_keeps_authoritative_groups_and_missing_amounts(db, source_only, client, login, monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")
    wb, _ = source_only
    sheet = sales(sales_row(3, "合同甲", "客户甲", 100), sales_row(4, "合同乙", "客户乙", 300),
                  sales_row(5, "合同丙", "客户丙", 400), sales_row(6, "期外", "其他", 888))
    sheet["rows"][0]["cells"].append("业务线")
    for i, row in enumerate(sheet["rows"][2:]):
        cells = row["cells"]
        cells.extend([None] * (21 - len(cells)))
        cells[7] = "2026-12-30" if i == 3 else "2026-01-11"
        cells[18] = ["江城", "江城", "阳东", "市直"][i]
        cells[20] = ["网络", "网络", None, "工程"][i]
        if i == 2:
            cells[5] = None
    wb.sheets = [sheet]
    db.commit()
    headers = login("admin")
    result = data(client.get("/api/v1/board/overview", headers=headers))
    year = result["sign"]["year"]
    groups = {b["field"]: b["items"] for b in year["breakdowns"]}
    assert year["missing_amount"] == 1 and Decimal(year["amount"]) == 400
    assert {r["name"] for r in groups["business_line"]} == {"网络", "未注明"}
    assert groups["business_line"][1]["amount"] is None
    for group in groups.values():
        assert sum(r["count"] for r in group) == year["count"]
        assert sum(Decimal(r["amount"] or 0) for r in group) == Decimal(year["amount"])
    region = groups["region"][0]
    assert region["name"] == "江城" and region["count"] == 2
    detail = data(client.get("/api/v1/business-workbook/contracts", params=region["drill"]["query"], headers=headers))
    assert detail["total"] == region["count"] and detail["summary"]["amount"]["value"] == region["amount"]
    assert result["payment"]["amount"] is None and result["payment"]["count"] is None
    assert client.get("/api/v1/board/overview", headers=login("zengli")).status_code == 403


def test_missing_source_never_invents_business_lines(client, login, source_only):
    overview = data(client.get("/api/v1/board/overview?period=2025-09", headers=login("admin")))
    assert overview["sign"]["year"]["breakdowns"] == []
    assert overview["sign"]["year"]["amount"] is None


def test_ledger_groups_match_period_to_date(client, login):
    headers = login("admin")
    result = data(client.get("/api/v1/board/overview?period=2026-10&refresh=1", headers=headers))
    year = result["sign"]["year"]
    lines = next(g["items"] for g in year["breakdowns"] if g["field"] == "business_line")
    assert len(lines) > 1
    assert sum(Decimal(r["amount"]) for r in lines) == Decimal(year["amount"])
    assert sum(r["count"] for r in lines) == year["count"]
    for item in lines:
        assert item["drill"]["query"]["sign_to"] == result["date"]
        assert item["drill"]["query"]["business_line"]
