"""从合成的企业审批原件到档案、待补充卡片与车辆统计。"""
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.jobs.hr import hr_vehicle_intake
from app.models import HrVehicle, HrVehicleApprovalLink, HrVehicleEvent
from app.services import vehicle_intake
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_vehicle_management import BASE, create, event, fleet, report, source  # noqa: F401
from tests.test_vehicle_approvals import vehicle

PATH = BASE + "/intake"
PLATE = "粤QW0012"


def car(f, number, plate=PLATE, status=2, **extra):
    return source(f, number, fields={"申请用车/添加燃油": "申请用车", "车牌号": plate,
                  "用车开始时间": "2026-11-01", "用车所需里程": "100", **extra}, status=status)


def expense(f, number, note, **extra):
    return source(f, number, title=vehicle.ADMIN, fields={"费用类型": "车辆费用", "费用金额": "88.90",
                  "支付日期": "2026-11-10", "申请事由": note, **extra})


def read(f):
    return data(f.client.get(PATH, headers=f.manager.headers))


def run(f):
    return data(f.client.post(PATH + "/run", headers=f.manager.headers))


def submit(f, group, *, actor=None, **values):
    return f.client.post(PATH + "/confirm", headers=(actor or f.manager).headers,
                         json={"key": group["key"], "version": group["version"], **values})


def test_confirmed_sources_create_once_and_preserve_real_amounts(fleet):
    f = fleet
    car(f, "CAR", "粤 q · W0012", 车辆当前里程="11234", 车辆型号="商务车",
        保险到期日="2027-01-02", 车辆责任人="未确认", 下次保养里程=12000)
    expense(f, "REPAIR", f"{PLATE}更换轮胎")
    source(f, "GAS", fields={"申请用车/添加燃油": "添加燃油", "加油车牌": "0012",
                              "加油日期": "2026-12-02", "车辆当前里程": "13,999公里"})
    car(f, "OLD", "", 备注="0012")
    assert not f.db.scalar(select(HrVehicle.id)) and read(f)["linked"] == 0
    assert vehicle_intake.organize(f.db, dry_run=True)["eligible"] == 1
    assert not f.db.scalar(select(HrVehicle.id))
    plan = run(f)
    assert plan["created"] == plan["auto_total"] == 1 and plan["linked"] == 4
    assert plan["unresolved"] == 0 and len(plan["groups"]) == 1
    assert "_fields" not in str(plan) and "applicant_userid" not in str(plan)
    card = plan["groups"][0]
    assert card["kind"] == "profile" and "责任人" in card["missing"] and card["source_count"] == 4
    assert not card["suggestions"].get("keeper_id")
    v = report(f)["vehicles"][0]
    assert v["plate"] == PLATE and v["auto_created"] and v["model"] == "商务车"
    assert v["keeper_id"] is None and v["keeper_name"] == "待确认"
    assert v["odometer"] == 13999 and v["insurance_due"] == "2027-01-02"
    assert not report(f, f.reader)["vehicles"]
    assert report(f)["totals"]["expense_total"] == "88.90"
    assert not f.db.scalar(select(HrVehicleEvent.id))
    assert run(f)["created"] == 0
    assert hr_vehicle_intake(f.db, {})["rows"] == 0
    assert read(f)["groups"][0]["version"] == card["version"]
    values = {"vehicle_id": v["id"], "fields": {"keeper_id": f.reader.user_id, "inspection_due": "2027-04-23"}}
    data(submit(f, card, **values))
    assert submit(f, card, **values).status_code == 409
    assert report(f, f.reader)["vehicles"][0]["keeper_id"] == f.reader.user_id
    assert run(f)["created"] == 0 and report(f)["vehicles"][0]["inspection_due"] == "2027-04-23"


def test_no_defaults_for_missing_facts_or_override_of_human_changes(fleet):
    f = fleet
    expense(f,"INS", "长安货车（粤 Q W0012）保险将于10月27日到期，申请续保")
    assert run(f)["created"] == 1
    v = report(f)["vehicles"][0]
    assert v["odometer"] is None and v["insurance_due"] is None and v["keeper_id"] is None
    assert v["model"] == "长安货车"
    path = f"{BASE}/{v['id']}"
    data(f.client.put(path, headers=f.manager.headers, json={"plate": PLATE, "keeper_id": None, "odometer": None,
                                                             "expected_revision": 1, "model": "人工已核对"}))
    data(event(f, v["id"], "mileage", odometer=16700))
    car(f,"NEW", 车辆当前里程=21000, 车型="来源新车型")
    assert run(f)["created"] == 0
    after = data(f.client.get(path,headers=f.manager.headers))
    assert after["model"] == "人工已核对" and after["odometer"] == 16700
    assert submit(f,read(f)["groups"][0],vehicle_id=v["id"],fields={"model":"变更"}).status_code == 409


@pytest.mark.parametrize("status", [1, 3, 4, 6, 7, 10])
def test_nonapproved_never_seeds_or_infers_keeper(fleet,status):
    f = fleet
    car(f,"C",status=status)
    assert not run(f)["created"] and not read(f)["groups"]


def test_one_character_discrepancy_blocks_tail_even_if_only_one_car_is_registered(fleet):
    f = fleet
    expense(f, "PRIMARY", "粤QD12045车险续保")
    car(f, "SIMILAR", "粤QE12045")
    car(f, "TAIL", "2045")
    expense(f, "RISK", "私车粤Q88888保险续期")
    plan = run(f)
    assert plan["created"] == 1 and plan["linked"] == 1 and plan["unresolved"] == 3
    ident = report(f)["vehicles"][0]["id"]
    suffix = next(g for g in plan["groups"] if g["kind"] == "suffix")
    assert suffix["candidate_ids"] == [ident]
    assert "尾号" in suffix["reason"]
    assert not next(r for r in report(f)["approvals"] if r["sp_no"] == "TAIL")["vehicle_id"]
    assert submit(f,suffix,vehicle_id=ident,source_numbers=["SIMILAR"]).status_code == 400
    data(submit(f,suffix,vehicle_id=ident,source_numbers=["TAIL"]))
    assert run(f)["linked"] == 2
    assert next(r for r in report(f)["approvals"] if r["sp_no"] == "TAIL")["match"] == "manual"


def test_review_can_register_only_confirmed_subset_and_does_not_reassign_others(fleet):
    f = fleet
    for number in ("U1", "U2"):
        car(f,number,"012")
    card = run(f)["groups"][0]
    assert card["kind"] == "suffix" and card["source_count"] == 2
    created = data(submit(f,card,source_numbers=["U1"],fields={"plate":PLATE}))
    assert created["linked"] == 1
    assert submit(f,card,source_numbers=["U2"],vehicle_id=created["vehicle_id"]).status_code == 409
    second = next(x for x in read(f)["groups"] if x["kind"] == "suffix")
    assert second["source_count"] == 1 and second["candidate_ids"] == [created["vehicle_id"]]
    assert run(f)["unresolved"] == 1
    assert not f.db.scalar(select(HrVehicleApprovalLink.id).where(HrVehicleApprovalLink.sp_no=="U2"))


def test_review_handles_shared_and_changed_sources(fleet):
    f = fleet
    target=create(f)
    expense(f, "SHARED", "粤QX0123、粤QF3344两辆车保养")
    revoked = car(f, "NO_PLATE", "")
    plan=run(f)
    assert plan["created"] == 0
    group = next(g for g in plan["groups"] if g["kind"]=="conflict")
    assert data(submit(f,group,source_numbers=["SHARED"],keep_unassigned=True))["kept"] == 1
    assert run(f)["shared"] == 1
    assert Decimal(report(f)["totals"]["expense_total"]) == Decimal("88.90")
    assert Decimal(report(f,vehicle_id=target["id"])["totals"]["expense_total"]) == 0
    stale = next(g for g in plan["groups"] if g["kind"]=="unknown")
    revoked.status=6
    f.db.commit()
    assert submit(f,stale,source_numbers=["NO_PLATE"],vehicle_id=target["id"]).status_code == 409
    assert not read(f)["unresolved"]


def test_company_vehicle_authority_is_required_for_read_match_and_run(fleet):
    f = fleet
    car(f, "VEHICLE")
    for user in (f.reader, f.external, f.dept, f.blocked):
        assert f.client.get(PATH, headers=user.headers).status_code == 403
        assert f.client.post(PATH+"/run", headers=user.headers).status_code == 403
        assert f.client.post(PATH+"/confirm", headers=user.headers,
                             json={"key":"x","version":"0"*64,"fields":{}}).status_code == 403
    assert not f.db.scalar(select(HrVehicle.id))
    assert f.client.get(PATH).status_code==401



def test_module_sync_only_links_authorized_complete_plate(fleet):
    from types import SimpleNamespace
    from app.core.deps import build_principal
    from app.models import SysUser
    from app.services import wecom_sync_mapping as sync
    f = fleet
    vehicle = create(f)
    manager, external = [build_principal(f.db.get(SysUser,user.user_id)) for user in (f.manager,f.external)]
    snap = SimpleNamespace(mode="table", sheet_id="s", location={"kind":"sheet"},
                           columns=[{"id":"a","label":"同步 ID （必填）","type":"text"},
                                    {"id":"b","label":"车辆车牌号","type":"text"},
                                    {"id":"c","label":"主合同编号","type":"text"}],
                           rows=[{"position":i,"values":{"a":str(i),"b":value},"unsafe":[],"computed":[]}
                                 for i,value in enumerate(["粤 q · X0123", "0123"],2)])
    proposed = sync.suggest(snap, "expenses", False)
    assert proposed["keys"] == ["a"] and proposed["links"] == {"vehicle":"b","contract":"c"}
    spec = {"keys":["a"],"columns":["a","b"],"links":{"vehicle":"b"},"fixed":{}}
    good, weak = sync.prepare(f.db,snap,spec,principal=manager)
    assert not good["issues"] and good["links"]["vehicle"]["id"] == vehicle["id"]
    assert weak["issues"] and not weak["links"]
    assert not sync.visible_link(f.db,external,"vehicle",good["links"]["vehicle"])
    assert not sync.prepare(f.db,snap,spec,principal=external)[0]["links"]


def test_explicit_vehicle_chat_runs_verified_intake_and_returns_live_summary(db, client, login, monkeypatch, tmp_path):
    from app.core.config import settings
    from app.models import SyncWecomApproval
    from app.services import xiaoju_service
    from tests.test_department_tasks import _submit
    from tests.test_vehicle_approvals import approval, store

    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(xiaoju_service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(xiaoju_service._executor, "submit", lambda fn, *a: fn(*a))
    monkeypatch.setattr(xiaoju_service.subprocess, "Popen", lambda *a, **kw: pytest.fail("不应由通用模型处理"))
    h = login("admin")
    fields = {"申请用车/添加燃油":"添加燃油","加油车牌":"粤QP4782","车辆当前里程":"19880"}
    source_row = store(db, approval("AUTO-CHAT-FLEET", fields=fields))
    db.commit()
    try:
        first = _submit(client, h, "请根据历史用车申请、加油和行政费用审批记录自动整理车辆档案。")
        assert first["state"] == "succeeded" and "本次新建 1 辆" in first["message"], first["message"]
        assert first["business_results"][0]["operation_id"] == "vehicles.intake_summary"
        assert "粤QP4782" not in str(first["business_results"][0]["data"])
        assert any(r["path"] == "/hr?tab=vehicles" for r in first["links"])
        second = _submit(client, h, "小聚，整理车辆档案")
        assert "本次新建 0 辆" in second["message"]
        assert db.scalar(select(HrVehicle.odometer).where(HrVehicle.plate=="粤QP4782"))==19880
    finally:
        from sqlalchemy import delete
        db.rollback()
        db.execute(delete(HrVehicle).where(HrVehicle.plate=="粤QP4782"))
        db.execute(delete(SyncWecomApproval).where(SyncWecomApproval.id==source_row.id))
        db.commit()


@pytest.mark.parametrize("text", ["请不要整理车辆档案", "你能整理车辆档案吗", "整理车辆档案并删除旧档", "请整理车辆档案，先不要写入"])
def test_other_chat_intents_never_start_automatic_writes(text):
    from app.services import vehicle_chat
    assert vehicle_chat.organize_request(None,None,text) is None


def test_plate_and_brand_disagree_no_automatic_single_vehicle_charge(fleet):
    f = fleet
    expense(f,"INS", "日产汽车粤QW0012保险续保")
    expense(f,"TEST", "日产汽车粤QW0012年检")
    expense(f,"DISCREPANCY", "现代车粤QW0012进行保养")
    plan = run(f)
    assert plan["created"] == 1 and plan["linked"] == 2 and plan["unresolved"] == 1
    conflict = next(g for g in plan["groups"] if g["kind"] == "conflict")
    assert "品牌" in conflict["reason"]
    v = report(f)["vehicles"][0]
    assert v["model"] == "日产"
    assert report(f,vehicle_id=v["id"])["totals"]["expense_total"] == "177.80"
    assert report(f)["totals"]["expense_total"] == "266.70"
    data(submit(f,conflict,vehicle_id=v["id"],source_numbers=["DISCREPANCY"]))
    assert report(f,vehicle_id=v["id"])["totals"]["expense_total"] == "266.70"
