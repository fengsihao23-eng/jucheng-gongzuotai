"""企微车辆审批使用本地合成明细。任何分发、通知或外部请求都是测试错误。"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.response import BizError
from app.core.timeutil import TZ, utcnow
from app.integration.wecom.base import ApprovalDto
from app.integration.wecom.live import LiveWeCom, WeComApiError, normalize_contents
from app.models import SyncJobLog, SyncWecomApproval as Approval
from app.services import dispatch_service as dispatch, vehicle_approvals as vehicle

DAY = datetime(2026, 10, 5, 9, tzinfo=TZ)
USE = {"申请用车/添加燃油": "申请用车", "使用人": "测试人员", "目的地": "测试学校", "使用部门": "工程部",
       "用车事由": "安装设备", "用车开始时间": "2026-11-01", "用车结束时间": "2026-11-03",
       "用车所需里程": "180.50 km", "车辆当前里程": "21,350公里", "备注（用车备注车牌号）": "0123"}
FUEL = {"申请用车／添加燃油": "添加燃油", "加油车牌": "Ｘ０１２３", "车辆当前里程数": "21540"}
COST = {"费用类型": "车辆费用", "费用金额": "￥1,280.90元", "支付日期": "2026/11/2", "申请事由": "粤Q·X0123 更换轮胎",
        "收款账号": "1234000000000", "备注": "不应输出的付款说明"}
OTHER = {"费用类型": "其他", "申请事由": "学校监控设备维修更换", "费用金额": "200"}
IDS = {vehicle.USE: "car", vehicle.ADMIN: "admin-cost", vehicle.PAYMENT: "payment"}


def approval(number="REQ", title=vehicle.USE, fields=None, status=2, day=DAY):
    return ApprovalDto(number, IDS.get(title, title), title, status, day, "test-1",
                       dict(USE if fields is None else fields))


def store(db, dto, **kwargs):
    r = Approval(sp_no=dto.sp_no, template_id=dto.template_id, sp_name=dto.sp_name, status=dto.sp_status,
                 applicant_userid=dto.applicant_userid, template_key="unknown", dispatch_status=3,
                 apply_time=dto.apply_time, detail={"fields": dto.fields}, **kwargs)
    db.add(r)
    db.flush()
    return r


@pytest.fixture
def local(db, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("审批复核不能触发业务写入、通知或真实请求")

    monkeypatch.setattr(dispatch.notify_service, "send", forbid)
    monkeypatch.setattr(dispatch, "HANDLERS", {key: forbid for key in dispatch.HANDLERS})
    monkeypatch.setattr(LiveWeCom, "_call", forbid)
    # 将有内部 commit 的定时任务包在独立事务内，退出后完整恢复测试种子。
    with db.get_bind().connect() as connection:
        transaction = connection.begin()
        with Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as session:
            session.execute(delete(Approval))
            session.execute(delete(SyncJobLog).where(SyncJobLog.job_name == "approval_reconcile"))
            yield session
        transaction.rollback()


@pytest.mark.parametrize("raw,expected", [
    ("粤 ｑ·１2345", "粤Q12345"), ("粤Q-D12345", "粤QD12345"), ("沪A 1234警", "沪A1234警"),
    ("0123", "0123"), ("660.000", "660"), ("F1234", "F1234"), ("520", "520"),
    ("20", ""), ("ETC", ""), ("粤Q12", ""), ("200-330", ""), ("", ""), (None, ""),
])
def test_plate(raw, expected):
    assert vehicle.normalize_plate(raw) == expected
    assert vehicle.full_plate(raw) == bool(expected and len(expected) > 5)


def test_use_and_fuel_do_not_invent_actual_costs_or_odometer():
    use = vehicle.parse(approval())
    assert use["kind"] == "use" and use["plate"] == "0123" and use["occurred_on"] == date(2026, 11, 1)
    assert use["end_on"] == date(2026, 11, 3) and use["operator"] == "测试人员"
    assert use["odometer"] == 21350 and use["distance_km"] == Decimal("180.50")
    assert use["amount"] is None and use["department"] == "工程部"
    fuel = vehicle.parse(approval(fields=FUEL, day=datetime(2026, 10, 5, 18, tzinfo=timezone.utc)))
    assert fuel["kind"] == "fuel" and fuel["plate"] == "X0123"
    assert fuel["odometer"] == 21540 and fuel["amount"] is None and fuel["distance_km"] is None
    assert fuel["occurred_on"] == date(2026, 10, 6)
    empty = vehicle.parse(approval(fields={"申请用车/添加燃油": "申请用车", "用车所需里程": "1~20"}))
    assert empty["distance_km"] is None and empty["plate"] == "" and empty["odometer"] is None


@pytest.mark.parametrize("status,label", [(1, "审批中"), (2, "已通过"), (3, "已驳回"), (4, "已撤销"),
                                           (6, "通过后撤销"), (7, "已删除"), (10, "已支付"), (99, "未知状态")])
def test_approval_amount_and_privacy(status, label):
    out = vehicle.parse(approval(title=vehicle.ADMIN, fields=COST, status=status))
    assert out["status_name"] == label and out["status"] == status
    assert out["plate"] == "粤QX0123" and out["category"] == "轮胎"
    assert out["occurred_on"] == date(2026, 11, 2) and out["amount"] == Decimal("1280.90")
    assert out["approved_amount"] == (out["amount"] if status == 2 else None)
    assert "1234000000000" not in str(out) and "不应输出" not in str(out)


@pytest.mark.parametrize("title,fields", [
    ("设备维修", COST), (vehicle.ADMIN, OTHER), (vehicle.ADMIN, {"费用类型": "保险费用", "申请事由": "员工团体险"}),
    (vehicle.ADMIN, {"费用类型": "房租水电", "备注": "账号尾号 0123"}), (vehicle.USE, {}),
    (vehicle.PAYMENT, {**COST, "费用支付类型": "项目费用支付"}),
    (vehicle.PAYMENT, {**OTHER, "费用支付类型": "行政费用支付"}),
])
def test_non_vehicle_is_excluded(title, fields):
    assert vehicle.parse(approval(title=title, fields=fields)) is None


def test_expense_detail_is_not_counted_twice_or_assigned_to_one_of_two_vehicles():
    fields = {"费用支付类型": "行政费用支付", "付款明细": [COST, OTHER], "支付金额": "1480.90"}
    out = vehicle.parse(approval(title=vehicle.PAYMENT, fields=fields))
    assert out["amount"] == Decimal("1280.90") and "设备" not in out["note"]
    mixed = {**COST, "申请事由": "粤Q88888、粤QX0123ETC充值，收款人：某某", "费用金额": "未知"}
    out = vehicle.parse(approval(title=vehicle.ADMIN, fields=mixed))
    assert out["plate_ambiguous"] and not out["plate"] and out["category"] == "通行费"
    assert out["amount"] is None and "某某" not in out["note"]


def test_live_normalization_preserves_contacts_and_localized_controls():
    def control(kind, key, **values):
        return {"title": [{"text": key}], "control": kind, "value": values}

    data = normalize_contents([
        control("Selector", "申请用车/添加燃油", selector={"options": [{"value": [
            {"lang": "en", "text": "use"}, {"lang": "zh_CN", "text": "申请用车"}]}]}),
        control("Contact", "使用部门", departments=[{"name": "工程部", "openapi_id": 5}]),
        control("Contact", "使用人", members=[{"name": "张三", "userid": "user-a"}]),
        control("Contact", "申请人", members=[{"name": "张三", "userid": "user-a"}]),
        control("Location", "目的地", location={"title": "测试学校"}),
        control("Date", "用车开始时间", date={"s_timestamp": str(int(DAY.timestamp()))}),
    ], vehicle=True)
    assert data["申请人"] == "user-a"
    row = vehicle.parse(approval(fields=data))
    assert row["operator"] == "张三" and row["department"] == "工程部"
    assert row["occurred_on"] == DAY.date() and row["destination"] == "测试学校"


def test_rows_use_business_date_and_read_current_status(local):
    store(local, approval())
    expense = store(local, approval("EXP", vehicle.ADMIN, COST))
    store(local, approval("UNK", vehicle.ADMIN, OTHER))
    assert not vehicle.rows(local, date(2026, 10, 1), date(2026, 10, 31))
    result = vehicle.rows(local, date(2026, 11, 1), date(2026, 11, 2))
    assert [x["sp_no"] for x in result] == ["EXP", "REQ"]
    expense.status = 6
    local.flush()
    assert not vehicle.rows(local)[0]["approved"]


def test_manual_reconcile_is_scoped_idempotent_and_never_dispatches(local, monkeypatch):
    use = store(local, approval(status=1))
    store(local, approval("UNT", vehicle.ADMIN, OTHER))
    paid = store(local, approval("PAID", vehicle.ADMIN, COST), dispatch_target="registered", dispatched_at=DAY)
    paid.dispatch_status = 1
    local.flush()
    records = {"REQ": approval(), "PAID": approval("PAID", vehicle.ADMIN, {}, status=6),
               "NEW": approval("NEW", fields=FUEL), "OTHER": approval("OTHER", vehicle.ADMIN, OTHER)}
    calls, windows = [], []

    def numbers(start, end, *, template_id):
        windows.append((start, end, template_id))
        return ["REQ", "NEW"] if template_id == "car" else ["PAID", "UNT", "OTHER"]

    def detail(sp):
        calls.append(sp)
        return records[sp]

    provider = SimpleNamespace(get_approval_list=numbers, get_approval_detail=detail)
    result = dispatch.reconcile_vehicles(local, DAY.date(), date(2026, 12, 5), provider=provider)
    assert result == {"added": 1, "updated": 2, "skipped": 1, "missing_templates": []}
    assert set(calls) == set(records) and len(calls) == 4
    assert len(windows) == 6 and all(0 < (end-start).days <= 29 for start, end, _ in windows)
    assert {tpl for _, _, tpl in windows} == {"car", "admin-cost"}
    assert paid.dispatch_target == "registered" and paid.dispatch_status == 1
    assert use.status == 2 and paid.status == 6 and vehicle.parse(paid)["approved_amount"] is None
    result = dispatch.reconcile_vehicles(local, DAY.date(), date(2026, 12, 5), provider=provider)
    assert result["added"] == 0 and local.scalar(select(func.count(Approval.id))) == 4
    assert not local.scalar(select(Approval).where(Approval.sp_no == "OTHER"))


def test_no_template_no_broad_scan_and_permission_failure_rolls_back(local):
    no_call = SimpleNamespace(get_approval_list=lambda *a, **k: pytest.fail("禁止回退全量拉取"))
    r = dispatch.reconcile_vehicles(local, DAY.date(), DAY.date(), provider=no_call)
    assert set(r["missing_templates"]) == {vehicle.USE, vehicle.ADMIN}
    store(local, approval(status=1))

    def detail(sp):
        if sp == "DENIED":
            raise WeComApiError(301055, "provider-debug-string")
        return approval(sp)

    provider = SimpleNamespace(get_approval_list=lambda *a, **kw: ["REQ", "NEW", "DENIED"],
                               get_approval_detail=detail)
    with pytest.raises(BizError) as error:
        dispatch.reconcile_vehicles(local, DAY.date(), DAY.date(), provider=provider)
    assert "301055" in error.value.message and "provider-debug-string" not in error.value.message
    assert not local.scalar(select(Approval).where(Approval.sp_no == "NEW"))
    assert local.scalar(select(Approval.status).where(Approval.sp_no == "REQ")) == 1


def test_schedule_refreshes_old_inflight_and_late_revocation_and_fills_gap(local, monkeypatch):
    pending = store(local, approval(status=1))
    paid = store(local, approval("PAID", vehicle.ADMIN, COST))
    store(local, approval("HOUSE", vehicle.ADMIN, OTHER))
    provider = LiveWeCom.__new__(LiveWeCom)
    calls, time = [], DAY + timedelta(days=21)
    local.add(SyncJobLog(job_name="approval_reconcile", trigger="schedule", run_at=DAY, status="success"))
    local.commit()
    replies = {"REQ": approval(), "PAID": approval("PAID", vehicle.ADMIN, COST, status=4),
               "MISSED": approval("MISSED", fields=FUEL), "NEW": approval("NEW", day=time)}

    def numbers(start, end, *, template_id=None):
        if template_id is None:
            return ["NEW"]
        return ["MISSED"] if template_id == "car" else ["HOUSE"]

    def detail(sp):
        calls.append(sp)
        return replies[sp]

    provider.get_approval_list = numbers
    provider.get_approval_detail = detail
    monkeypatch.setattr(dispatch, "get_wecom", lambda: provider)
    monkeypatch.setattr(dispatch, "now", lambda: time)
    dispatch.reconcile(local)
    assert len(calls) == 4 and set(calls) == set(replies)
    assert pending.status == 2 and paid.status == 4 and len(vehicle.rows(local)) == 4
    assert all(a.dispatch_status == 3 for a in local.scalars(select(Approval)))
    assert not dispatch._vehicle_queue(local)


def test_slow_recheck_cannot_overwrite_newer_callback(local):
    rec = store(local, approval(status=1))
    checked = utcnow()
    dispatch._store_vehicle(local, approval(status=6), checked)
    _, outcome = dispatch._store_vehicle(local, approval(status=2), checked - timedelta(seconds=1))
    assert outcome == "skipped" and rec.status == 6


def test_minimal_deleted_response_keeps_original_date_and_cancels_amount(local):
    row = store(local, approval("DELETED", vehicle.ADMIN, COST))
    dto = ApprovalDto("DELETED", "", "", 7, datetime(1970, 1, 1, tzinfo=TZ), "")
    provider = SimpleNamespace(get_approval_list=lambda *a, **kw: [], get_approval_detail=lambda n: dto)
    result = dispatch.reconcile_vehicles(local, DAY.date(), DAY.date(), provider=provider,
                                         templates=(vehicle.ADMIN,))
    assert result["updated"] == 1 and not result["missing_templates"]
    parsed = vehicle.parse(row)
    assert parsed["status_name"] == "已删除" and parsed["approved_amount"] is None
    assert parsed["occurred_on"] == date(2026, 11, 2) and parsed["plate"] == "粤QX0123"
    assert parsed["applicant_userid"] == "test-1"


def test_repeated_cursor_stops_with_explicit_error(local, monkeypatch):
    store(local, approval())
    adapter = LiveWeCom.__new__(LiveWeCom)
    monkeypatch.setattr(adapter, "_call", lambda *args, **kwargs: {"sp_no_list": [], "new_next_cursor": "repeat"})
    with pytest.raises(BizError, match="复核未完成"):
        dispatch.reconcile_vehicles(local, DAY.date(), DAY.date(), provider=adapter)


def test_generic_administrative_payment_can_be_rechecked_explicitly(local):
    row = store(local, approval("GENERAL", vehicle.PAYMENT, {**COST, "费用支付类型": "行政费用支付"}, status=1))
    replies = [approval("GENERAL", vehicle.PAYMENT, {**COST, "费用支付类型": "行政费用支付"})]
    provider = SimpleNamespace(get_approval_list=lambda *a, **kw: [], get_approval_detail=lambda n: replies.pop())
    ignored = dispatch.reconcile_vehicles(local, DAY.date(), DAY.date(), provider=provider)
    assert ignored["updated"] == 0 and row.status == 1
    changed = dispatch.reconcile_vehicles(local, DAY, DAY + timedelta(seconds=1), provider=provider,
                                          templates=(vehicle.PAYMENT,))
    assert changed["updated"] == 1 and row.status == 2
    assert vehicle.parse(row)["approved_amount"] == Decimal("1280.90")


def test_one_unavailable_old_vehicle_does_not_block_next_record(local, monkeypatch):
    blocked = store(local, approval("A", status=1))
    ready = store(local, approval("B", status=1))
    local.commit()

    def detail(sp):
        if sp == "A":
            raise WeComApiError(301055, "private response")
        return approval(sp)

    mock = SimpleNamespace(get_approval_list=lambda *a: [], get_approval_detail=detail)
    monkeypatch.setattr(dispatch, "get_wecom", lambda: mock)
    with pytest.raises(BizError, match="301055"):
        dispatch.reconcile(local)
    assert blocked.status == 1 and ready.status == 2
