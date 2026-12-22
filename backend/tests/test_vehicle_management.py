"""车辆管理 API 联合回归。仅使用模拟账号、合成审批和可回滚测试事务。"""
from decimal import Decimal as D
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import select

from app.models import HrVehicle, HrVehicleEvent, SysUser, SysUserPermission
from app.services import notify_service
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_vehicle_approvals import COST, FUEL, USE, approval, store, vehicle

BASE = "/api/v1/hr/vehicles"
DATES = {"start": "2026-10-01", "end": "2026-12-22"}
PLATE = "粤QX0123"


@pytest.fixture
def fleet(client, isolated_db, login, monkeypatch):
    db = isolated_db
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")
    monkeypatch.setattr(notify_service, "send", lambda *a, **kw: pytest.fail("车辆 API 不应直接发消息"))
    people = {}

    def grant(name, scope, *, writable=True, section=True):
        headers = login(name)
        user = db.scalar(select(SysUser).where(SysUser.wecom_userid == name))
        item = db.get(SysUserPermission, user.id) or SysUserPermission(user_id=user.id)
        item.menus = ["portal", "hr"]
        item.buttons = ["hr:write"] if writable else []
        item.sections = {"hr": ["vehicles" if section else "employees"]}
        item.data_scope = scope
        db.add(item)
        db.commit()
        people[name] = SimpleNamespace(headers=headers, user_id=user.id, userid=name)

    grant("caofang", "all")
    grant("dengxin", "dept")
    grant("zhuyi", "self", writable=False)
    grant("chenjing", "self")
    grant("xiekai", "all", section=False)
    db.expire_all()
    return SimpleNamespace(db=db, client=client, manager=people["caofang"], dept=people["dengxin"],
                           reader=people["zhuyi"], external=people["chenjing"], blocked=people["xiekai"])


def create(f, plate=PLATE, *, keeper=None, **fields):
    return data(f.client.post(BASE, headers=f.manager.headers,
                               json={"plate": plate, "keeper_id": (keeper or f.reader).user_id, **fields}))


def event(f, ident, kind, date="2026-11-02", **fields):
    return f.client.post(f"{BASE}/{ident}/events", headers=f.manager.headers,
                         json={"kind": kind, "occurred_on": date, **fields})


def report(f, user=None, **params):
    return data(f.client.get(BASE, headers=(user or f.manager).headers, params={**DATES, **params}))


def source(f, number, *, fields, title=vehicle.USE, status=2, applicant=None):
    row = store(f.db, approval(number, title=title, fields=fields, status=status))
    row.applicant_userid = (applicant or f.reader).userid
    f.db.commit()
    return row


def test_menu_button_and_self_department_company_access(fleet):
    f = fleet
    own = create(f)
    colleague = create(f, "粤QW8888", keeper=f.dept)
    hidden = create(f, "粤QF9999", keeper=f.external)
    hidden_event = data(event(f, hidden["id"], "repair", amount=128))
    for actor, visible in ((f.reader, [own]), (f.dept, [own, colleague]),
                           (f.manager, [own, colleague, hidden]), (f.external, [hidden])):
        overview = report(f, actor)
        assert {r["id"] for r in overview["vehicles"]} >= {row["id"] for row in visible}
        for row in (own, colleague, hidden):
            if row not in visible:
                assert row["plate"] not in str(overview)
                assert f.client.get(f"{BASE}/{row['id']}", headers=actor.headers).status_code == 404
                assert f.client.get(BASE + "/export", params={"vehicle_id": row["id"]}, headers=actor.headers).status_code == 404
    assert f.client.get(f"{BASE}/events/{hidden_event['id']}", headers=f.dept.headers).status_code == 404
    assert not report(f, f.reader)["can_write"] and not report(f, f.reader)["keepers"]
    for actor in [f.reader, f.blocked]:
        assert f.client.post(BASE, headers=actor.headers, json={"plate": "粤Q77777", "keeper_id": actor.user_id}).status_code == 403
        assert f.client.post(f"{BASE}/{own['id']}/events", headers=actor.headers,
                             json={"occurred_on": "2026-11-04", "kind": "mileage", "odometer": 80}).status_code == 403
    assert f.client.get(BASE, headers=f.blocked.headers).status_code == 403
    assert f.client.get(BASE + "/export", headers=f.blocked.headers).status_code == 403
    assert f.client.post(BASE, headers=f.dept.headers,
                         json={"plate": "粤Q55555", "keeper_id": f.external.user_id}).status_code == 403


def test_vehicle_master_defaults_revision_transfer_and_inactive(fleet):
    f = fleet
    car = create(f, "粤 q · x0123", model="车型一", odometer=160, service_due="2026-12-18")
    assert car["plate"] == PLATE and (car["remind_days"], car["remind_km"]) == (30, 500)
    path = f"{BASE}/{car['id']}"
    headers = f.manager.headers
    assert f.client.post(BASE, headers=headers, json={"plate": PLATE, "keeper_id": f.reader.user_id}).status_code == 409
    assert f.client.post(BASE, headers=headers, json={"plate": "0123", "keeper_id": f.reader.user_id}).status_code == 400
    body = {"plate": PLATE, "keeper_id": f.external.user_id, "expected_revision": car["revision"], "active": False}
    updated = data(f.client.put(path, headers=headers, json=body))
    assert updated["model"] == "车型一" and updated["service_due"] == "2026-12-18" and updated["odometer"] == 160
    assert updated["revision"] > car["revision"] and not updated["active"]
    assert f.client.put(path, headers=headers, json=body).status_code == 409
    assert f.client.get(path, headers=f.reader.headers).status_code == 404
    assert event(f, car["id"], "fuel", liters=30, amount=210).status_code == 409
    assert not report(f, vehicle_id=car["id"])["alerts"]


def test_event_idempotency_edit_and_date_reading_order(fleet):
    f = fleet
    ident = create(f)["id"]
    fields = {"request_id": uuid4().hex, "odometer": 500, "amount": "223.73", "liters": "29.855"}
    first = data(event(f, ident, "fuel", **fields))
    repeat = data(event(f, ident, "fuel", **fields))
    assert first["id"] == repeat["id"]
    assert event(f, ident, "fuel", **{**fields, "amount": 200}).status_code == 409
    assert len(report(f, vehicle_id=ident)["events"]) == 1
    data(event(f, ident, "mileage", date="2026-11-05", odometer=600))
    assert event(f, ident, "mileage", date="2026-11-01", odometer=510).status_code == 400
    assert event(f, ident, "mileage", date="2026-11-06", odometer=550).status_code == 400
    data(event(f, ident, "service", date="2026-11-08", odometer=680, amount=109,
               service_due="2027-04-01", next_service_km=8500))
    car = data(f.client.get(f"{BASE}/{ident}", headers=f.manager.headers))
    assert (car["odometer"], car["service_due"], car["next_service_km"]) == (680, "2027-04-01", 8500)
    body = {"plate": PLATE, "keeper_id": car["keeper_id"], "expected_revision": car["revision"]}
    assert f.client.put(f"{BASE}/{ident}", headers=f.manager.headers, json={**body, "odometer": 650}).status_code == 400
    assert f.client.put(f"{BASE}/{ident}", headers=f.manager.headers, json={**body, "plate": "粤QA1234"}).status_code == 409
    event_path = f"{BASE}/events/{first['id']}"
    correction = {"kind": "fuel", "occurred_on": "2026-11-02", "odometer": 505, "amount": "225.50",
                  "liters": "29.855", "expected_revision": first["revision"]}
    corrected = data(f.client.put(event_path, headers=f.manager.headers, json=correction))
    assert D(corrected["amount"]) == D("225.50") and corrected["revision"] > first["revision"]
    assert f.client.put(event_path, headers=f.manager.headers, json=correction).status_code == 409
    assert f.db.get(HrVehicle, ident).odometer == 680


@pytest.mark.parametrize("kind,params", [
    ("fuel", {"amount": 100}), ("mileage", {"odometer": 5, "amount": 20}),
    ("repair", {"amount": 30, "liters": 5}), ("other", {"amount": 5, "service_due": "2027-01-01"}),
    ("service", {"service_due": "2026-09-01"}), ("service", {"next_service_km": 2, "odometer": 5}),
    ("mileage", {"date": "2027-11-01", "odometer": 7}),
])
def test_invalid_events_never_create_detail(fleet, kind, params):
    f = fleet
    ident = create(f)["id"]
    assert event(f, ident, kind, **params).status_code == 400
    assert not f.db.scalar(select(HrVehicleEvent.id).where(HrVehicleEvent.vehicle_id == ident))


def test_scoped_approval_reconciliation_reversal_and_cross_month_accounting(fleet):
    f = fleet
    ident = create(f, odometer=1000)["id"]
    cost = source(f, "FLEET-COST", fields=COST, title=vehicle.ADMIN)
    source(f, "FLEET-USE", fields=USE)
    source(f, "FLEET-PENDING", fields={**COST, "费用金额": "99.00"}, title=vehicle.ADMIN, status=1)
    source(f, "FLEET-REJECT", fields={**COST, "费用金额": "300.00"}, title=vehicle.ADMIN, status=3)
    source(f, "FLEET-FUEL", fields=FUEL)
    initial = report(f, vehicle_id=ident)
    assert initial["vehicles"][0]["odometer"] == 1000 and not initial["events"]
    assert D(initial["totals"]["approved_km"]) == D("180.50")
    assert D(initial["totals"]["approved_amount"]) == D("1280.90")
    assert D(initial["totals"]["pending_amount"]) == D("99.00")
    assert event(f, ident, "other", amount=99, source_sp_no="FLEET-PENDING").status_code == 409
    assert event(f, ident, "repair", amount=25, source_sp_no="FLEET-COST").status_code == 409
    recorded = data(event(f, ident, "other", date="2026-12-01", amount="1280.90", source_sp_no="FLEET-COST"))
    assert recorded["counted"] is False
    assert event(f, ident, "other", amount="1280.90", source_sp_no="FLEET-COST").status_code == 409
    fuel = data(event(f, ident, "fuel", date="2026-12-02", amount="90.25", liters="12.5", source_sp_no="FLEET-FUEL"))
    assert fuel["counted"] is True
    data(event(f, ident, "repair", date="2026-11-04", amount=200))
    data(event(f, ident, "service", date="2026-11-05", amount="50.75"))
    dashboard = report(f, vehicle_id=ident)
    t = dashboard["totals"]
    assert D(t["expense_total"]) == D("1621.90") and D(t["manual_amount"]) == D("341.00")
    assert D(t["fuel_liters"]) == D("12.5") and t["fuel_count"] == 1
    assert D(t["repair_amount"]) == D("1480.90") and D(t["service_amount"]) == D("50.75")
    assert sum(D(row["expense_total"]) for row in dashboard["monthly"]) == D(t["expense_total"])
    assert sum(D(row["expense_total"]) for row in dashboard["by_vehicle"]) == D(t["expense_total"])
    december = report(f, vehicle_id=ident, start="2026-12-01")
    assert D(december["totals"]["expense_total"]) == D("90.25")
    cost.status = 6
    f.db.commit()
    revised = report(f, vehicle_id=ident)
    assert D(revised["totals"]["expense_total"]) == D("341.00")
    assert D(revised["totals"]["repair_amount"]) == 200
    assert not data(f.client.get(f"{BASE}/events/{recorded['id']}", headers=f.manager.headers))["counted"]
    assert f.client.get(f"{BASE}/approvals/FLEET-COST", headers=f.external.headers).status_code == 404


def test_ambiguous_plate_link_revision_and_company_only(fleet):
    f = fleet
    first = create(f)
    create(f, "粤AX0123")
    source(f, "FLEET-AMB", fields=USE)
    link = BASE + "/approvals/FLEET-AMB"
    original = data(f.client.get(link, headers=f.manager.headers))
    assert original["match"] == "unmatched" and original["vehicle_id"] is None
    body = {"expected_revision": original["revision"], "vehicle_id": first["id"]}
    assert f.client.put(link, headers=f.dept.headers, json=body).status_code == 403
    assigned = data(f.client.put(link, headers=f.manager.headers, json=body))
    assert assigned["match"] == "manual" and assigned["vehicle_id"] == first["id"]
    assert f.client.put(link, headers=f.manager.headers, json=body).status_code == 409
    assert report(f, vehicle_id=first["id"])["totals"]["approved_uses"] == 1


def test_export_is_filtered_numeric_and_does_not_interpret_notes_as_formulas(fleet):
    f = fleet
    selected = create(f, note="=1+2", insurance_due="2026-12-25")
    other = create(f, "粤R88888")
    foreign = create(f, "粤R99999", keeper=f.external)
    source(f, "FLEET-EXP", fields=COST, title=vehicle.ADMIN)
    data(event(f, selected["id"], "fuel", amount="50.40", liters="8.50", note="加油凭单"))
    data(event(f, other["id"], "repair", amount=111))
    result = f.client.get(BASE + "/export", headers=f.reader.headers, params={**DATES, "vehicle_id": selected["id"]})
    assert result.status_code == 200 and "attachment" in result.headers["content-disposition"]
    book = load_workbook(BytesIO(result.content))
    assert {"统计汇总", "分月统计", "分车统计", "车辆档案", "当前提醒", "加油与费用明细", "车辆审批"} <= set(book.sheetnames)
    assert book["车辆档案"].max_row == 2 and book["车辆档案"]["A2"].value == selected["plate"]
    assert book["车辆档案"]["K2"].value == "=1+2" and book["车辆档案"]["K2"].data_type == "s"
    assert D(str(book["统计汇总"]["C2"].value)) == D("1331.30")
    assert book["加油与费用明细"]["F2"].value == 8.5 and book["加油与费用明细"]["I2"].value == 50.4
    cells = str([cell.value for ws in book for cells in ws.iter_rows() for cell in cells])
    for unexpected in (other["plate"], foreign["plate"], COST["收款账号"], COST["备注"]):
        assert unexpected not in cells
    for bad in ({"start": "2026-12-05", "end": "2026-09-03"}, {"start": "2020-01-01", "end": "2026-01-01"}):
        assert f.client.get(BASE + "/export", headers=f.manager.headers, params=bad).status_code == 400


def test_service_plan_changed_on_retry_is_a_conflict_and_exact_retry_preserves_new_plan(fleet):
    f = fleet
    ident = create(f)["id"]
    submitted = {"request_id": uuid4().hex, "odometer": 12500, "amount": "720.55",
                 "service_due": "2027-04-10", "next_service_km": 17500}
    saved = data(event(f, ident, "service", **submitted))
    path = f"{BASE}/{ident}"
    current = data(f.client.get(path, headers=f.manager.headers))
    updated = data(f.client.put(path, headers=f.manager.headers, json={
        "plate": PLATE, "keeper_id": current["keeper_id"], "expected_revision": current["revision"],
        "service_due": "2027-04-20", "next_service_km": 18000,
    }))
    assert data(event(f, ident, "service", **submitted))["id"] == saved["id"]
    for changed in [{"service_due": "2027-04-20"}, {"next_service_km": 18000}, {"service_due": None}]:
        assert event(f, ident, "service", **{**submitted, **changed}).status_code == 409
    latest = data(f.client.get(path, headers=f.manager.headers))
    assert latest["revision"] == updated["revision"]
    assert latest["service_due"] == "2027-04-20" and latest["next_service_km"] == 18000
    dashboard = report(f, vehicle_id=ident)
    assert len(dashboard["events"]) == 1 and D(dashboard["totals"]["expense_total"]) == D("720.55")
