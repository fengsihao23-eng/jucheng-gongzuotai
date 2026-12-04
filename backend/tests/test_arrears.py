"""欠款维护 A–G 后端测试（独立库 TEST_DB=jucheng_test_arrears）。

断言全部写成相对增量 / 针对本测试新建的数据，不依赖执行顺序；
**不使用本地 Excel 模板做断言**（P2：按企微共享盘源文件动态实现，零硬编码）。
"""
from decimal import Decimal

import pytest
from conftest import data
from sqlalchemy import delete, func, select

from app.models import ArrearsLedger, ArrearsTask, ContractWorkbook, LogOperation, OpsMember, OpsProject, SysDict, SysUser
from app.services import arrears_workbook as workbook_svc
from app.services import arrears_tasks as tasks_svc

BASE = "/api/v1/arrears"
DEMO_URL = "wedrive:arrears_shared_demo_2026"


def _demo_sheets():
    """构造一份「企微源文件解析结果」占位快照：严格前缀 + 原始 index + 空 sheet + 公式缓存值。

    注意 index 2「需上访及进度情况跟进」不带电信前缀、index 4 名称同时含「电信」「移动」，
    用于验证严格 startswith 而非 contains；两者都不应出现在任何 op 的卡片里（P2）。
    """
    return [
        {"id": "s0", "name": "电信一次电话沟通情况总汇", "range": "A1:C3", "merges": [], "rows": [
            {"row": 1, "cells": [{"value": "县区"}, {"value": "欠费总金额(元)"}, {"value": "欠费月数"}]},
            {"row": 2, "cells": [{"value": "广州"}, {"value": 1234.5, "formula": "=SUM(A:B)"}, {"value": 6}]},
            {"row": 3, "cells": [{"value": "深圳"}, {"value": "¥ 2,000", "formula": "=1+1"}, {"value": "12"}]},
        ]},
        {"id": "s1", "name": "移动", "range": "A1:C2", "merges": [], "rows": [
            {"row": 1, "cells": [{"value": "县区"}, {"value": "欠费月数"}, {"value": "追回欠款情况"}]},
            {"row": 2, "cells": [{"rich_string": [{"value": "东"}, {"text": "莞"}]}, {"value": 3}, {"link_text": "已跟进"}]},
        ]},
        {"id": "s2", "name": "需上访及进度情况跟进", "range": "A1:B2", "merges": [], "rows": [
            {"row": 1, "cells": [{"value": "县区"}, {"value": "进度"}]},
            {"row": 2, "cells": [{"value": "广州"}, {"value": "待上访"}]},
        ]},
        {"id": "s3", "name": "电信仅有表头", "range": "A1:B1", "merges": [], "rows": [
            {"row": 1, "cells": [{"value": "县区"}, {"value": "账户名称"}]},
        ]},
        {"id": "s4", "name": "跨业务电信移动混排", "range": "A1:B2", "merges": [], "rows": [
            {"row": 1, "cells": [{"value": "县区"}, {"value": "进度"}]},
            {"row": 2, "cells": [{"value": "佛山"}, {"value": "观察"}]},
        ]},
    ]


@pytest.fixture(scope="module")
def arrears_context(client):
    from app.core.db import SessionLocal
    from app.services import business_workbook, dict_service

    with SessionLocal.begin() as db:
        admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
        existing = {row.id: row.name for row in db.scalars(select(OpsProject).where(
            func.trim(OpsProject.name) == "一键报警", OpsProject.status != "deleted"))}
        for ident in existing:
            db.get(OpsProject, ident).name = "其他测试中的同名项目"
        project = OpsProject(name="一键报警", category="一键报警", owner_id=admin.id)
        db.add(project)
        db.flush()
        created_project = project.id
        previous = dict_service.get(db, business_workbook.CONFIG, "primary")
        key = "qa-arrears-primary"
        db.add(ContractWorkbook(source_key=key, sheets=[], summary={},
                                config={"reader_id": admin.id, "binding_id": "f" * 32, "enabled": False}))
        dict_service.put(db, business_workbook.CONFIG, "primary", {"source_key": key})
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(ContractWorkbook).where(ContractWorkbook.source_key == key))
        if previous is not None:
            dict_service.put(db, business_workbook.CONFIG, "primary", previous)
        else:
            db.execute(delete(SysDict).where(SysDict.dict_type == business_workbook.CONFIG, SysDict.dict_key == "primary"))
        db.execute(delete(OpsMember).where(OpsMember.project_id == created_project))
        db.execute(delete(OpsProject).where(OpsProject.id == created_project))
        for ident, name in existing.items():
            db.get(OpsProject, ident).name = name


@pytest.fixture(scope="module", autouse=True)
def arrears_seed(arrears_context):
    from app.core.db import SessionLocal
    from scripts.seed_arrears import seed

    with SessionLocal() as db:
        seed(db, None)
        workbook = db.scalar(select(ContractWorkbook).where(
            ContractWorkbook.source_key == tasks_svc.source_key_for(DEMO_URL)))
        workbook.sheets = _demo_sheets()
        workbook.revision = "demo-revision-1"
        db.commit()


@pytest.fixture(scope="module")
def password():
    from app.core.config import settings

    return settings.operations_delete_password


def _headers(login):
    return login("admin")


def _task_id(client, h, op="telecom"):
    body = data(client.get(f"{BASE}/tasks", params={"op": op}, headers=h))
    assert body["items"], "种子应至少有一个催收任务"
    return body["items"][0]["id"]


def _task_workbook(db, task_id):
    return workbook_svc.load_workbook(db, db.get(ArrearsTask, task_id))


def _reload_task(db, task_id):
    """API 使用独立 session 提交，读之前先过期 identity map，避免读到缓存旧值。"""
    db.expire_all()
    return db.get(ArrearsTask, task_id)


# ------------------------------------------------------------------ A / B / C / D

def test_overview_three_cards_are_self_consistent(client, login):
    h = _headers(login)
    body = data(client.get(f"{BASE}/overview", headers=h))
    assert Decimal(body["total"]) == Decimal(body["telecom"]) + Decimal(body["mobile"])
    ledger = data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))
    assert Decimal(body["total"]) <= Decimal(
        data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))["amount_total"])
    assert ledger["total"] == body["counts"]["total"]
    assert body["counts"]["total"] == body["counts"]["telecom"] + body["counts"]["mobile"]
    assert isinstance(body["categories"], list)


def test_options_are_distinct_sorted_and_real(client, login, db):
    h = _headers(login)
    body = data(client.get(f"{BASE}/ledger/options", headers=h))
    for key in ("regions", "groups", "statuses"):
        values = body[key]
        assert values == sorted(values)
        assert all(isinstance(v, str) and v.strip() for v in values)
        assert len(values) == len(set(values))
    actual_regions = set(db.scalars(select(ArrearsLedger.region).distinct()).all())
    assert set(body["regions"]).issubset(actual_regions) or actual_regions.issubset(set(body["regions"]))


def test_ledger_explicit_submit_and_combination_filters(client, login):
    h = _headers(login)
    unfiltered = data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))
    # 「显式提交」：不带条件的请求不会因为其它请求而改变结果（相对增量，不依赖顺序）。
    again = data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))
    assert again["total"] == unfiltered["total"]

    options = data(client.get(f"{BASE}/ledger/options", headers=h))
    region, group, status = options["regions"][0], options["groups"][0], options["statuses"][0]
    combined = data(client.get(f"{BASE}/ledger", params={
        "op": "all", "status": status, "region": region, "group": group, "size": 100}, headers=h))
    assert combined["total"] <= unfiltered["total"]
    for row in combined["items"]:
        assert row["status"] == status and row["region"] == region and row["group_name"] == group

    hit = data(client.get(f"{BASE}/ledger", params={"op": "all", "keyword": region, "size": 100}, headers=h))
    assert hit["total"] >= combined["total"]
    assert hit["total"] > 0


def test_ledger_sorts_full_result_before_paging(client, login):
    h = _headers(login)
    for direction, ascending in (("asc", True), ("desc", False)):
        first = data(client.get(f"{BASE}/ledger", params={
            "op": "all", "size": 5, "page": 1, "sort_key": "amount", "sort_dir": direction}, headers=h))
        second = data(client.get(f"{BASE}/ledger", params={
            "op": "all", "size": 5, "page": 2, "sort_key": "amount", "sort_dir": direction}, headers=h))
        values = [Decimal(row["amount"]) for row in first["items"] + second["items"]]
        assert values == (sorted(values) if ascending else sorted(values, reverse=True)), \
            "必须是全量结果集排序后再分页，不能只排当前页"
        assert first["page"] == 1 and first["size"] == 5
    # 三态中的默认态：sort_dir="" 与不排序一致
    neutral = data(client.get(f"{BASE}/ledger", params={
        "op": "all", "size": 5, "sort_key": "amount", "sort_dir": ""}, headers=h))
    assert neutral["total"] == data(client.get(f"{BASE}/ledger", params={"op": "all"}, headers=h))["total"]
    # size 上限 100
    assert data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 500}, headers=h))["size"] == 100


def test_c_and_d_operator_locked(client, login):
    h = _headers(login)
    telecom = data(client.get(f"{BASE}/ledger", params={"op": "telecom", "size": 100}, headers=h))
    mobile = data(client.get(f"{BASE}/ledger", params={"op": "mobile", "size": 100}, headers=h))
    assert telecom["total"] > 0 and mobile["total"] > 0
    assert all(row["operator"] == "telecom" for row in telecom["items"])
    assert all(row["operator"] == "mobile" for row in mobile["items"])
    assert Decimal(data(client.get(f"{BASE}/overview", headers=h))["telecom"]) == Decimal(telecom["amount_total"])
    assert Decimal(data(client.get(f"{BASE}/overview", headers=h))["mobile"]) == Decimal(mobile["amount_total"])


# ------------------------------------------------------------------------ E 任务

def test_tasks_are_one_shared_collection_filtered_by_op(client, login):
    h = _headers(login)
    telecom = data(client.get(f"{BASE}/tasks", params={"op": "telecom"}, headers=h))["items"]
    mobile = data(client.get(f"{BASE}/tasks", params={"op": "mobile"}, headers=h))["items"]
    assert telecom and mobile
    assert {t["operator"] for t in telecom} == {"telecom"}
    assert {t["operator"] for t in mobile} == {"mobile"}
    assert not ({t["id"] for t in telecom} & {t["id"] for t in mobile})
    assert len({t["source_key"] for t in telecom + mobile}) == 1, "多任务共用同一份文件"
    for task in telecom + mobile:
        assert set(("id", "title", "subtitle", "operator", "source_url", "source_key", "sort_order")) <= set(task)
    assert [t["sort_order"] for t in telecom] == sorted(t["sort_order"] for t in telecom)


def test_create_edit_delete_password_verification_and_audit(client, login, db, password):
    h = _headers(login)

    def arrears_log_count():
        return int(db.scalar(select(func.count(LogOperation.id))
                             .where(LogOperation.action.like("arrears.task.%"))) or 0)

    before_logs = arrears_log_count()
    created = data(client.post(f"{BASE}/tasks", json={
        "title": "测试催收任务", "subtitle": "自定义文本", "operator": "telecom",
        "source_url": "wedrive:arrears_test_source_001"}, headers=h))["task"]
    tid = created["id"]
    assert created["operator"] == "telecom" and created["source_key"].startswith("ar-")

    # verify-edit 错误密码：不改数据库、不写审计
    wrong = {"password": "definitely-wrong-password"}
    assert data(client.post(f"{BASE}/tasks/{tid}/verify-edit", json=wrong, headers=h), 40001) is None
    assert _reload_task(db, tid).title == "测试催收任务"
    assert arrears_log_count() == before_logs + 1

    # verify-edit 正确密码：只返回预填，不改数据库
    verified = data(client.post(f"{BASE}/tasks/{tid}/verify-edit", json={"password": password}, headers=h))
    assert verified["verified"] is True and verified["task"]["id"] == tid
    assert arrears_log_count() == before_logs + 1

    # PUT 错误密码：不变更
    assert data(client.put(f"{BASE}/tasks/{tid}", json={
        "title": "不应生效", "subtitle": "", "operator": "telecom",
        "source_url": "wedrive:arrears_test_source_001", "password": "definitely-wrong-password"},
        headers=h), 40001) is None
    assert _reload_task(db, tid).title == "测试催收任务"

    # PUT 正确密码：二次验证后生效；运营商标记属于业务归属，编辑不可切换
    edited = data(client.put(f"{BASE}/tasks/{tid}", json={
        "title": "已编辑催收任务", "subtitle": "新的自定义文本", "operator": "mobile",
        "source_url": "wedrive:arrears_test_source_002", "password": password},
        params={"op": "telecom"}, headers=h))["task"]
    assert edited["title"] == "已编辑催收任务" and edited["operator"] == "telecom"
    assert edited["source_key"] == tasks_svc.source_key_for("wedrive:arrears_test_source_002")

    # DELETE 错误密码：任务仍在
    assert data(client.request("DELETE", f"{BASE}/tasks/{tid}", json=wrong, headers=h), 40001) is None
    assert _reload_task(db, tid).is_deleted is False

    # DELETE 正确密码：软删，不级联删除 ContractWorkbook
    workbook_before = int(db.scalar(select(func.count(ContractWorkbook.id))) or 0)
    data(client.request("DELETE", f"{BASE}/tasks/{tid}", json={"password": password}, headers=h))
    assert _reload_task(db, tid).is_deleted is True
    assert int(db.scalar(select(func.count(ContractWorkbook.id))) or 0) == workbook_before
    remaining = data(client.get(f"{BASE}/tasks", params={"op": "telecom"}, headers=h))["items"]
    assert tid not in [t["id"] for t in remaining]

    # 审计：三个 action、target_type、before/after
    logs = db.scalars(select(LogOperation).where(LogOperation.action.like("arrears.task.%"))
                      .order_by(LogOperation.id)).all()
    actions = {row.action for row in logs}
    assert {"arrears.task.create", "arrears.task.edit", "arrears.task.delete"} <= actions
    assert all(row.target_type == "arrears_task" for row in logs)
    assert arrears_log_count() == before_logs + 3


def test_operator_is_fixed_by_business_context_not_user_choice(client, login, password):
    """运营商标记由进入的业务固定产生：电信入口必然电信，移动入口必然移动。

    - 请求体里伪造 operator 或省略 operator 都不影响结果；
    - 编辑也不能把任务从电信迁到移动；
    - 两个业务的任务集合互不串。
    """
    h = _headers(login)
    source = "wedrive:arrears_business_fixed_001"

    # 电信入口：即便请求体写成 mobile，也强制为 telecom
    telecom = data(client.post(f"{BASE}/tasks", json={
        "title": "电信入口任务", "subtitle": "", "operator": "mobile", "source_url": source},
        params={"op": "telecom"}, headers=h))["task"]
    assert telecom["operator"] == "telecom"

    # 移动入口：请求体完全省略 operator（前端真实形态），由 op 固定为 mobile
    mobile = data(client.post(f"{BASE}/tasks", json={
        "title": "移动入口任务", "subtitle": "", "source_url": source},
        params={"op": "mobile"}, headers=h))["task"]
    assert mobile["operator"] == "mobile"

    telecom_ids = {t["id"] for t in data(client.get(f"{BASE}/tasks", params={"op": "telecom"}, headers=h))["items"]}
    mobile_ids = {t["id"] for t in data(client.get(f"{BASE}/tasks", params={"op": "mobile"}, headers=h))["items"]}
    assert telecom["id"] in telecom_ids and telecom["id"] not in mobile_ids
    assert mobile["id"] in mobile_ids and mobile["id"] not in telecom_ids

    # 编辑时即便传 op=mobile / operator=mobile，电信任务仍留在电信
    edited = data(client.put(f"{BASE}/tasks/{telecom['id']}", json={
        "title": "电信入口任务已改名", "subtitle": "", "operator": "mobile",
        "source_url": source, "password": password},
        params={"op": "mobile"}, headers=h))["task"]
    assert edited["operator"] == "telecom"
    after = data(client.get(f"{BASE}/tasks", params={"op": "telecom"}, headers=h))["items"]
    assert edited["id"] in {t["id"] for t in after}

    # 非法业务上下文必须被拒绝
    assert data(client.post(f"{BASE}/tasks", json={
        "title": "非法业务", "subtitle": "", "source_url": source},
        params={"op": "unicom"}, headers=h), 40001) is None


def test_verify_edit_and_delete_reject_extra_fields(client, login, password):
    h = _headers(login)
    tid = _task_id(client, h)
    # 项目自定义 RequestValidationError handler 返回 HTTP 400 / code 40001（非 FastAPI 默认 422）。
    bad_verify = client.post(f"{BASE}/tasks/{tid}/verify-edit",
                             json={"password": password, "title": "越权字段"}, headers=h)
    assert bad_verify.status_code in (400, 422) and bad_verify.json().get("code") in (40001, 422)
    bad_delete = client.request("DELETE", f"{BASE}/tasks/{tid}",
                                json={"password": password, "title": "越权字段"}, headers=h)
    assert bad_delete.status_code in (400, 422) and bad_delete.json().get("code") in (40001, 422)
    assert data(client.get(f"{BASE}/tasks", params={"op": "telecom"}, headers=h))["items"]


def test_source_url_normalization_and_stable_key():
    bare = tasks_svc.source_key_for("arrears_file_001")
    prefixed = tasks_svc.source_key_for("wedrive:arrears_file_001")
    assert bare == prefixed and len(bare) <= 48
    normalized, fmt, ident = tasks_svc.normalize_source_url(
        "https://doc.weixin.qq.com/sheet/AbCd_12345?tab=1")
    assert normalized == "https://doc.weixin.qq.com/sheet/AbCd_12345"
    assert fmt == "workbook" and ident == "AbCd_12345"
    from app.core.response import BizError

    with pytest.raises(BizError) as exc:
        tasks_svc.normalize_source_url("C:\\本地\\模板.xlsx")
    assert exc.value.code == 40001


# -------------------------------------------------------------------- G / F 快照

def test_workbook_sheets_strict_prefix_raw_index_and_empty_sheet(client, login):
    h = _headers(login)
    tid = _task_id(client, h)
    telecom = data(client.get(f"{BASE}/workbook/sheets", params={"task_id": tid, "op": "telecom"}, headers=h))
    mobile = data(client.get(f"{BASE}/workbook/sheets", params={"task_id": tid, "op": "mobile"}, headers=h))
    assert [s["index"] for s in telecom["sheets"]] == [0, 3], "index 必须是原始下标且严格前缀"
    assert [s["index"] for s in mobile["sheets"]] == [1]
    assert all(s["name"].startswith("电信") for s in telecom["sheets"])
    assert all(s["name"].startswith("移动") for s in mobile["sheets"])
    assert "电信仅有表头" in [s["name"] for s in telecom["sheets"]], "空 sheet 也生成卡片"
    assert telecom["task_title"] and telecom["revision"] == "demo-revision-1"
    assert all(set(s) == {"index", "name"} for s in telecom["sheets"]), "卡片只含 index/name"


def test_workbook_sheet_dynamic_header_formula_and_full_rows(client, login):
    h = _headers(login)
    tid = _task_id(client, h)
    body = data(client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 0, "op": "telecom"}, headers=h))
    assert [c["label"] for c in body["columns"]] == ["县区", "欠费总金额(元)", "欠费月数"]
    assert all(set(c) >= {"key", "label", "numeric"} for c in body["columns"])
    assert [c["numeric"] for c in body["columns"]] == [False, True, True]
    assert len(body["rows"]) == 2, "全量不分页"
    assert body["rows"][0][1] == 1234.5, "公式只显示缓存计算最终值"
    assert "formula" not in str(body["rows"])
    assert body["rows"][1][1] == "¥ 2,000"
    assert len(body["rows"][0]) == len(body["columns"]), "按列序号一一对应"
    # 关键字对所有列做不区分大小写子串匹配
    filtered = data(client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 0, "op": "telecom", "keyword": "深圳"}, headers=h))
    assert len(filtered["rows"]) == 1 and filtered["rows"][0][0] == "深圳"
    # rich_string / link_text 投影
    mobile = data(client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 1, "op": "mobile"}, headers=h))
    assert mobile["rows"][0][0] == "东莞" and mobile["rows"][0][2] == "已跟进"
    # 空 sheet：有表头、无数据行
    empty = data(client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 3, "op": "telecom"}, headers=h))
    assert len(empty["columns"]) == 2 and empty["rows"] == []


def test_workbook_sheet_cross_op_forbidden_and_bounds(client, login):
    h = _headers(login)
    tid = _task_id(client, h)
    cross = client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 0, "op": "mobile"}, headers=h)
    assert data(cross, 40301) is None
    missing = client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 999, "op": "telecom"}, headers=h)
    assert data(missing, 40401) is None
    bad_task = client.get(f"{BASE}/workbook/sheets", params={
        "task_id": 99999999, "op": "telecom"}, headers=h)
    assert data(bad_task, 40401) is None


def test_strict_prefix_and_numeric_helpers():
    assert workbook_svc.strict_prefix("电信需上访及进度情况跟进", "telecom") is True
    assert workbook_svc.strict_prefix("需上访及进度情况跟进", "telecom") is False, "P2：不补前缀"
    assert workbook_svc.strict_prefix("跨业务电信移动混排", "telecom") is False, "禁止 contains 判定"
    assert workbook_svc.strict_prefix("移动", "mobile") is True
    assert workbook_svc.strict_prefix("电信移动混合", "mobile") is False
    assert workbook_svc.is_numeric_column(["1", "2,000", "¥ 3.5万", None]) is True
    assert workbook_svc.is_numeric_column(["广州", "深圳", "1"]) is False
    assert workbook_svc.cell_text({"value": 7, "formula": "=1+1"}) == 7
    assert workbook_svc.cell_text({"rich_string": [{"value": "A"}, {"text": "B"}]}) == "AB"
    assert workbook_svc.cell_text({"link_text": "链接"}) == "链接"


def test_all_get_endpoints_are_read_only(client, login, db, password):
    h = _headers(login)
    tid = _task_id(client, h)
    before = {
        "ledger": int(db.scalar(select(func.count(ArrearsLedger.id))) or 0),
        "tasks": int(db.scalar(select(func.count(ArrearsTask.id))) or 0),
        "logs": int(db.scalar(select(func.count(LogOperation.id))
                              .where(LogOperation.action.like("arrears.task.%"))) or 0),
        "workbooks": int(db.scalar(select(func.count(ContractWorkbook.id))) or 0),
    }
    wb = db.scalar(select(ContractWorkbook).where(
        ContractWorkbook.source_key == tasks_svc.source_key_for(DEMO_URL)))
    snapshot = (wb.revision, str(wb.sheets), wb.checked_at, wb.synced_at, wb.last_error)
    requests = [
        (f"{BASE}/overview", {}),
        (f"{BASE}/ledger/options", {}),
        (f"{BASE}/ledger", {"op": "all", "sort_key": "amount", "sort_dir": "desc"}),
        (f"{BASE}/tasks", {"op": "telecom"}),
        (f"{BASE}/workbook/sheets", {"task_id": tid, "op": "telecom"}),
        (f"{BASE}/workbook/sheet", {"task_id": tid, "sheet_index": 0, "op": "telecom"}),
        (f"{BASE}/workbook/status", {"task_id": tid}),
    ]
    for url, params in requests:
        resp = client.get(url, params=params, headers=h)
        assert data(resp) is not None
        assert resp.headers.get("cache-control") == "no-store"
    db.expire_all()
    after = {
        "ledger": int(db.scalar(select(func.count(ArrearsLedger.id))) or 0),
        "tasks": int(db.scalar(select(func.count(ArrearsTask.id))) or 0),
        "logs": int(db.scalar(select(func.count(LogOperation.id))
                              .where(LogOperation.action.like("arrears.task.%"))) or 0),
        "workbooks": int(db.scalar(select(func.count(ContractWorkbook.id))) or 0),
    }
    assert after == before
    wb = db.scalar(select(ContractWorkbook).where(
        ContractWorkbook.source_key == tasks_svc.source_key_for(DEMO_URL)))
    assert (wb.revision, str(wb.sheets), wb.checked_at, wb.synced_at, wb.last_error) == snapshot


def test_check_uses_readonly_fetch_and_status_shape(client, login, db, monkeypatch):
    """check() 只读拉取源表，不再触发经营业绩 sync；30s 节流与返回形状不变。"""
    import app.services.contract_workbook_source as cw_source

    h = _headers(login)
    tid = _task_id(client, h)
    wb = _task_workbook(db, tid)
    wb.checked_at = None
    db.commit()
    calls = []

    def fake_fetch(config, previous):
        calls.append((dict(config), previous))
        return "v-42", _demo_sheets()

    monkeypatch.setattr(cw_source, "fetch_workbook", fake_fetch)
    result = data(client.post(f"{BASE}/workbook/check", json={"task_id": tid}, headers=h))
    assert result["changed"] is True and result["revision"] == "v-42"
    assert len(calls) == 1, "只读拉取一次，未触发经营业绩同步"
    assert set(("changed", "revision", "summary", "throttled")) <= set(result)
    throttled = data(client.post(f"{BASE}/workbook/check", json={"task_id": tid}, headers=h))
    assert throttled["throttled"] is True and len(calls) == 1, "同 key 30 秒节流"

    status = data(client.get(f"{BASE}/workbook/status", params={"task_id": tid}, headers=h))
    assert set(("revision", "checked_at", "synced_at", "last_error", "stale")) <= set(status)
    assert isinstance(status["stale"], bool)
    assert "authorization_url" not in status


def test_five_state_shapes_are_representable(client, login, db):
    """零值 / 空态 / 异常 / 无权限 / 加载 五状态的数据契约均可用。"""
    h = _headers(login)
    tid = _task_id(client, h)
    zero = data(client.get(f"{BASE}/ledger", params={"op": "all", "size": 100}, headers=h))
    assert any(Decimal(row["amount"]) == 0 for row in zero["items"]), "零值态：金额 0.00 不显示 --"
    empty = data(client.get(f"{BASE}/workbook/sheet", params={
        "task_id": tid, "sheet_index": 3, "op": "telecom"}, headers=h))
    assert empty["rows"] == [] and empty["columns"], "空态：仅有表头"
    status = data(client.get(f"{BASE}/workbook/status", params={"task_id": tid}, headers=h))
    assert "last_error" in status and "stale" in status, "异常态：last_error"
    unauthorized = client.get(f"{BASE}/overview")
    assert unauthorized.status_code in (401, 403), "无权限态由鉴权层拦截"


# ------------------------------------------------------------ 全局企微授权统一

def test_single_global_authorization_feeds_check_and_refresh(client, login, db, monkeypatch):
    """只授权一次全局生效：check 与目录刷新都取同一组 reader_id / binding_id。"""
    import app.services.contract_workbook_source as cw_source
    import app.services.wecom_authorization as wecom_auth
    import app.services.wecom_cli_service as cli
    import app.services.arrears_ledger_source as ledger_source
    from app.models import SysUser

    # log_op 有 sys_user 外键，用库里真实账号作为全局 reader_id。
    real_uid = int(db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "admin")))
    g = {"configured": True, "source_key": "qa-global", "reader_id": real_uid,
         "binding_id": "d" * 32, "connection_available": True,
         "authorization_required": False, "authorization_label": None,
         "last_error": None, "stale": False}
    monkeypatch.setattr(wecom_auth, "global_binding", lambda _db: dict(g))

    seen = []
    monkeypatch.setattr(cli, "_owned", lambda uid, bid=None: (
        seen.append(("_owned", uid, bid)) or {"binding_id": bid}))
    monkeypatch.setattr(cli, "import_read", lambda uid, method, payload, bid, rid: (
        seen.append(("import_read", uid, bid)) or {"files": [], "has_more": False}))

    captured = {}

    def fake_fetch(config, previous):
        captured.update(config)
        cli.import_read(config["reader_id"], "sheet.version.get", {}, config["binding_id"], "check-rid")
        return "v-global", _demo_sheets()

    monkeypatch.setattr(cw_source, "fetch_workbook", fake_fetch)

    h = _headers(login)
    tid = _task_id(client, h)
    wb = _task_workbook(db, tid)
    wb.checked_at = None
    db.commit()
    result = data(client.post(f"{BASE}/workbook/check", json={"task_id": tid}, headers=h))
    assert result["changed"] is True and result["revision"] == "v-global"
    assert captured["reader_id"] == g["reader_id"]
    assert captured["binding_id"] == g["binding_id"]

    ledger_source.configure(db, {"space_keywords": "QA目录", "keywords": "一键报警",
                                 "enabled": True, "sheet_name": "全量"})

    def fake_discover(fetch, cfg):
        fetch("disk.files.search", {"keywords": []})
        return [{"file_id": "f-qa", "file_name": "一键报警261201.xlsx",
                 "update_time": "2026-12-01", "period": "20261201"}]

    monkeypatch.setattr(ledger_source, "discover_files", fake_discover)
    monkeypatch.setattr(ledger_source, "_download", lambda *a: b"dummy")
    monkeypatch.setattr(ledger_source, "parse_workbook",
                        lambda content: ([], {"total": "0", "telecom": "0", "mobile": "0", "skipped": 0}))
    monkeypatch.setattr(ledger_source, "_replace_rows", lambda *a, **k: None)
    ledger_source.refresh(db, force=True)

    assert ("_owned", g["reader_id"], g["binding_id"]) in seen
    assert ("import_read", g["reader_id"], g["binding_id"]) in seen


def test_status_has_no_authorization_url_and_arrears_row_is_clean(client, login, db):
    """status 不返回链接；arrears 来源行不保存第二份授权信息。"""
    h = _headers(login)
    tid = _task_id(client, h)
    status = data(client.get(f"{BASE}/workbook/status", params={"task_id": tid}, headers=h))
    assert "authorization_url" not in status
    assert isinstance(status["authorization_required"], bool)
    db.expire_all()
    wb = db.scalar(select(ContractWorkbook).where(
        ContractWorkbook.source_key == tasks_svc.source_key_for(DEMO_URL)))
    assert wb.authorization_url is None
    assert wb.authorization_label is None
    assert bool(wb.authorization_required) is False


def test_task_crud_does_not_write_arrears_primary(client, login, db):
    """新建 / 删除任务不再写 arrears/primary 字典（无第二份读取账号）。"""
    from conftest import deletion_body
    from app.models import SysDict

    h = _headers(login)

    def count_primary():
        db.expire_all()
        return int(db.scalar(select(func.count(SysDict.id)).where(
            SysDict.dict_type == "arrears", SysDict.dict_key == "primary")) or 0)

    before = count_primary()
    created = data(client.post(f"{BASE}/tasks", params={"op": "telecom"}, json={
        "title": "QA 只读校验临时任务", "source_url": "wedrive:qa_global_auth_2026"}, headers=h))
    task_id = created["task"]["id"]
    data(client.request("DELETE", f"{BASE}/tasks/{task_id}",
                        json=deletion_body(), headers=h))
    assert count_primary() == before == 0



def test_restricted_project_member_cannot_view_or_refresh_arrears(client, login, db):
    from app.core.config import settings
    from app.core.security import hash_password
    from app.models import OpsMember, SysUserPermission

    project = db.scalar(select(OpsProject).where(OpsProject.name == "一键报警", OpsProject.status == "active"))
    user = SysUser(wecom_userid="qa_arrears_read_only", name="欠费权限验收",
                   password_hash=hash_password(settings.demo_password), workbench_enabled=True)
    db.add(user)
    db.flush()
    db.add(OpsMember(project_id=project.id, user_id=user.id, role="viewer"))
    grant = SysUserPermission(user_id=user.id, menus=["operations"], buttons=[], data_scope="self",
                              sections={"operations": ["tasks"]})
    db.add(grant)
    db.commit()
    headers = login(user.wecom_userid)
    assert client.get(f"{BASE}/overview", headers=headers).status_code == 403

    grant.sections = {"operations": ["tasks", "arrears"]}
    db.commit()
    assert client.get(f"{BASE}/overview", headers=headers).status_code == 200
    assert data(client.get(f"{BASE}/ledger/source", headers=headers))["can_manage"] is False
    assert client.post(f"{BASE}/ledger/refresh", json={}, headers=headers).status_code == 403
    assert client.post(f"{BASE}/tasks", params={"op": "telecom"}, headers=headers,
                       json={"title": "临时任务", "source_url": "wedrive:dummy"}).status_code == 403



def test_contract_sync_skips_existing_arrears_sources(db, monkeypatch):
    from app.jobs.contracts import sync_workbooks
    from app.services import contract_workbook_sync

    workbook = db.scalar(select(ContractWorkbook).where(
        ContractWorkbook.source_key == tasks_svc.source_key_for(DEMO_URL)))
    original = workbook.config.copy()
    workbook.config = {**original, "enabled": True}
    db.commit()
    calls = []
    monkeypatch.setattr(contract_workbook_sync, "sync",
                        lambda db, key: calls.append(key) or {"changed": False})
    try:
        assert sync_workbooks(db, {})["status"] == "success"
        assert workbook.source_key not in calls
    finally:
        workbook.config = original
        db.commit()
