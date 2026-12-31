from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select

from app.models import BizProject, BizProjectCost, FinOperatingReview, FinProfitPosition, LogOperation
from app.services import profit_service
from tests.conftest import data, deletion_body
from tests.test_operating import project

PROFIT = "/api/v1/reports/profit"
OPERATING = PROFIT + "/operating"


def test_profit_archive_remove_and_restore_are_scoped(client, db, login):
    code, week = "TEST-ARCHIVE", "2026-W41"
    project(db, code)
    cost = BizProjectCost(project_code=code, amount=17, cost_date=date(2026, 10, 5), cost_type="采购")
    db.add(cost)
    db.commit()
    finance = login("chenjing")
    path = f"{PROFIT}/{code}/position"

    def fetch():
        return data(client.get(PROFIT, params={"week": week}, headers=finance))

    def move(action, revision, auth=finance, **kwargs):
        body = {**deletion_body(), "week": week, "action": action, "revision": revision, **kwargs}
        return client.post(path, json=body, headers=auth)

    before = fetch()
    assert next(r for r in before["rows"] if r["project_code"] == code)["can_manage"]
    assert move("archive", 0, login("wujun")).status_code == 403
    for verb in ("archive", "remove"):
        assert move(verb, 0, password="wrong-password").status_code == 400
    assert db.get(FinProfitPosition, code) is None
    data(move("archive", 0))
    archived = fetch()
    assert code not in {r["project_code"] for r in archived["rows"]}
    assert Decimal(archived["kpi"]["cost"]) == Decimal(before["kpi"]["cost"]) - 17
    entry = next(r for r in archived["archived"] if r["project_code"] == code)
    assert entry["archive_week"] == week and Decimal(entry["cost"]) == 17
    assert data(client.get(OPERATING, params={"project": "biz:" + code, "year": 2026},
                           headers=finance))["project"]["group"] == "已归档项目"
    assert data(client.get(PROFIT + "/" + code, headers=finance, params={"week": week}))["detail"]["costs"]
    assert move("restore", 1, password="wrong").status_code == 400
    assert move("archive", 0).status_code == 409
    data(move("restore", 1))
    assert fetch()["kpi"] == before["kpi"]
    data(move("remove", 2))
    assert any(r["project_code"] == code for r in fetch()["removed"])
    assert client.get(OPERATING, params={"project": "biz:" + code, "year": 2026}, headers=finance).status_code == 403
    assert not any(r["project_code"] == code for r in fetch()["archived"])
    assert db.get(BizProjectCost, cost.id).amount == 17
    assert not db.scalar(select(BizProject).where(BizProject.project_code == code)).is_deleted
    data(move("restore", 3))
    assert fetch()["kpi"] == before["kpi"]
    assert db.scalar(select(LogOperation).where(LogOperation.action == "profit.archived",
                                                LogOperation.target_id == code))
    db.execute(delete(FinProfitPosition).where(FinProfitPosition.project_code == code))
    db.commit()


def test_no_implicit_project_when_scope_is_empty(client, db, login):
    from app.services import profit_positions
    code = "TEST-EMPTY-SCOPE"
    project(db, code)
    profit_positions.capture(db, {"project_code": code}, "2026-W40", "archived", None)
    db.flush()
    limited = profit_positions.active_scope(db, [code])
    assert limited and not profit_service.project_profit(db, date(2026, 1, 1), date(2026, 12, 31), limited)["rows"]
    db.rollback()


def test_monthly_adjustments_retain_sources_and_explain_profit(client, db, login):
    code = "TEST-FIN-CHECK"
    params = project(db, code)
    cost = BizProjectCost(project_code=code, amount=100, cost_date=date(2026, 1, 5), cost_type="采购")
    db.add(cost)
    db.commit()
    finance = login("chenjing")

    def read(year=2026):
        return data(client.get(OPERATING, params={**params, "year": year, "details": True}, headers=finance))

    def submit(state, values, auth=finance, note="凭证核对"):
        month = state["reconciliation"][0]
        return client.post(OPERATING + "/reconcile", params=params, headers=auth,
                           json={"month": 1, "revision": month["revision"], "source_hash": month["source_hash"],
                                 "amounts": values, "note": note})

    initial = read()
    assert initial["rows"][0]["profit"] == "-100.00"
    assert submit(initial, {"equipment": "3.111"}).status_code == 400
    assert submit(initial, {"unknown": "1"}).status_code == 403
    assert submit(initial, {"equipment": "3"}, note=" ").status_code == 400
    assert submit(initial, {"equipment": "3"}, auth=login("wujun")).status_code == 403
    changes = {"received": "355.25", "invoiced": "470.00", "equipment": "105", "tax": "0",
               "bonus": "15", "tea_wine": "10", "entertainment": "7.10", "payroll": "80.05"}
    data(submit(initial, changes))
    assert submit(initial, changes).status_code == 409
    first = read()
    assert first["total"]["profit"] == "138.10"
    assert first["total"]["entertainment"] == "32.10"
    assert first["total"]["tax"] == "0.00" and first["rows"][1]["tax"] is None
    assert first["total"]["unreceived"] == read(2027)["opening"] == "114.75"
    assert first["reconciliation"][0]["source"]["equipment"] == "100.00"
    data(submit(first, {"profit": "-12.91", "equipment": "112.00"}))
    second = read()
    assert second["total"]["profit"] == "-12.91"
    assert second["total"]["profit_adjustment"] == "-144.01"
    assert len(second["reconciliation"][0]["history"]) == 2
    assert db.get(BizProjectCost, cost.id).amount == 100
    db.add(BizProjectCost(project_code=code, amount=4, cost_date=date(2026, 1, 8), cost_type="采购"))
    db.commit()
    assert submit(second, {"equipment": "120"}).status_code == 409
    updated = read()
    assert updated["total"]["profit"] == "-16.91" and updated["reconciliation"][0]["stale"]
    data(submit(updated, {key: None for key in (*changes, "profit")}))
    restored = read()
    assert restored["total"]["profit"] == "-104.00" and restored["total"]["tax"] is None
    assert restored["reconciliation"][0]["adjustments"] == {}
    assert db.scalar(select(FinOperatingReview.id).where(FinOperatingReview.project_key == params["project"]))
    assert db.scalar(select(LogOperation).where(LogOperation.action == "operating.reconcile",
                                                LogOperation.target_id == params["project"]))
