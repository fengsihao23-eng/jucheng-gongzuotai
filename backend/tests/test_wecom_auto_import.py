"""个人企微智能导入。模拟模型和授权来源，写入、回执及撤回使用隔离测试库。"""
import json
from contextlib import contextmanager
from itertools import count
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.core.deps import build_principal
from app.core.response import BizError
from app.integration import llm
from app.models import BizContract, CleanJob, ImportBatch, SysUser, SysUserPermission
from app.services import (import_service, intake_access, intake_agent as agent, kb_service, notify_service,
                          wecom_auto_import as auto, wecom_import_service as source)
from tests.test_wecom_import import remote

_HEADERS = ["协议编码", "协议标的名称", "签约甲方全称", "本次签约含税总额（万元）",
            "实际合同签署日期", "归属业务板块", "商务负责人"]
_KEYS = ["contract_no", "name", "customer_name", "amount", "sign_date", "business_line", "owner"]
_NUMBERS = count(9900)


def _record():
    tag = uuid4().hex[:9]
    return [f"HT-2026-{next(_NUMBERS)}", "合成协议" + tag, "测试学校" + tag, "1.25", "2026/07/02", "XY", "songjia"]


@pytest.fixture
def model(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("不能转交、发消息或写入知识库")

    monkeypatch.setattr(notify_service, "send", forbidden)
    monkeypatch.setattr(kb_service, "upload_document", forbidden)
    spec = {"target": "contract", "mapping": {str(i): key for i, key in enumerate(_KEYS)},
            "confidence": .99, "warnings": []}

    def fake(system, message, **options):
        assert "测试学校" not in message and "songjia" not in message
        return json.dumps(spec)

    monkeypatch.setattr(llm, "complete", fake)
    return spec


def prepare(db, remote, rows, *, formula=False):
    uid, _, _, responses = remote
    p = agent._actor(db, uid)
    responses["sheet.workbook.get"] = {"sheets": [{"sheet_id": "s1", "name": "台账", "range": f"A1:G{len(rows)}"}]}
    cells = [[{"value": v} for v in values] for values in rows]
    if formula:
        cells[1][3]["formula"] = "=SUM(A2:C2)"
    responses["sheet.cells.get"] = {"actual_range": f"A1:G{len(rows)}", "cells": cells}
    staged = source.start(p, url="https://doc.weixin.qq.com/sheet/" + uuid4().hex, table_id="s1")
    source.prepare(uid, staged["id"])
    batch, reused = source.confirm(db, p, staged["id"])
    assert not reused
    batch.status, batch.route = "processing", "agent"
    batch.suggestion = {**batch.suggestion, "agent_mode": True}
    agent.request_auto_import(db, p, batch, staged["id"])
    db.commit()
    source.completed(p, staged["id"], batch.id)
    return batch


def run(db, batch):
    agent.analyze(batch.id, batch.uploader_id)
    db.expire_all()
    return import_service.view(db, batch, agent._actor(db, batch.uploader_id))


def contract(db, row):
    return db.scalar(select(BizContract).where(BizContract.contract_no == row[0], BizContract.is_deleted.is_(False)))


@contextmanager
def grant(db, uid, menus, buttons):
    assert not db.get(SysUserPermission, uid)
    db.add(SysUserPermission(user_id=uid, menus=menus, buttons=buttons, data_scope="self"))
    db.commit()
    db.expire_all()
    try:
        yield
    finally:
        db.rollback()
        db.execute(delete(SysUserPermission).where(SysUserPermission.user_id == uid))
        db.commit()
        db.expire_all()


def test_semantic_match_without_imports_menu_inserts_once_and_can_withdraw(db, remote, model):
    uid = remote[0]
    row = _record()
    with grant(db, uid, ["contracts"], ["contracts:write"]):
        batch = prepare(db, remote, [_HEADERS, row])
        result = run(db, batch)
        assert result["status"] == "done", result["note"]
        plan = result["agent_plan"]
        assert plan["auto_import"]["automatic"] and plan["totals"]["imported"] == 1
        assert "actor_signature" not in plan and "_auto_request" not in result["suggestion"]
        item = contract(db, row)
        assert item and item.amount == 12500 and item.owner_id == uid and not item.archive_file_id
        assert str(item.sign_date) == "2026-07-02"
        assert not intake_access.can_view_batch(agent._actor(db, db.scalar(
            select(SysUser.id).where(SysUser.wecom_userid == "admin"))), batch)
        job = db.get(CleanJob, plan["steps"][0]["job_id"])
        assert job.rows[0]["_ref"] == row[0]
        assert run(db, batch)["status"] == "done"
        p = agent._actor(db, uid)
        assert agent.decide(db, p, batch.id, plan["version"], True)[1] is False
        import_service.withdraw(db, p, batch.id)
        db.commit()
        assert not contract(db, row)


@pytest.mark.parametrize("change", ["duplicate_header", "unknown_unit", "conflicting_unit", "ambiguous_date",
                                     "unknown_owner", "duplicate_row", "formula", "model_guess", "model_warning"])
def test_any_uncertainty_stays_private_and_never_auto_writes(db, remote, model, change):
    header, row = list(_HEADERS), _record()
    if change == "duplicate_header":
        header[5] = "甲方全称"
    if change == "unknown_unit":
        header[3] = "合同金额"
    if change == "conflicting_unit":
        row[3] = "900元"
    if change == "ambiguous_date":
        row[4] = "07/02/2026"
    if change == "unknown_owner":
        row[6] = "人员待定"
    if change == "model_guess":
        model["mapping"]["3"] = "budget_amount"
    if change == "model_warning":
        model["warnings"] = ["需复核"]
    rows = [header, row, row] if change == "duplicate_row" else [header, row]
    batch = prepare(db, remote, rows, formula=change == "formula")
    result = run(db, batch)
    assert result["status"] == "pending" and not contract(db, row)
    assert result["agent_plan"]["auto_import"]["state"] == "review"
    assert not result["kb_doc"] and batch.handler_id is None
    with pytest.raises(BizError):
        import_service.to_pool(db, agent._actor(db, batch.uploader_id), batch.id)


def test_model_unavailable_prepares_a_rule_card_then_owner_can_confirm(db, remote, model, monkeypatch):
    row = _record()
    monkeypatch.setattr(llm, "complete", lambda *a, **k: None)
    batch = prepare(db, remote, [_HEADERS, row])
    result = run(db, batch)
    plan = result["agent_plan"]
    assert result["status"] == "pending" and not contract(db, row)
    assert plan["auto_import"]["can_confirm"] and plan["totals"]["new"] == 1
    uid = batch.uploader_id
    assert agent.decide(db, agent._actor(db, uid), batch.id, plan["version"], True)[1]
    db.commit()
    agent.execute_plan(batch.id, uid, plan["version"])
    db.expire_all()
    assert contract(db, row) and batch.status == "done"
    assert not batch.suggestion["agent_plan"]["auto_import"]["automatic"]


def test_clean_right_does_not_grant_business_write(db, remote, model):
    row = _record()
    with grant(db, remote[0], ["clean"], ["clean:import"]):
        batch = prepare(db, remote, [_HEADERS, row])
        result = run(db, batch)
        assert result["status"] == "pending" and not contract(db, row)
        assert not result["agent_plan"]["auto_import"]["can_confirm"]


def test_revoked_grant_and_rotated_binding_do_not_fall_back_to_other_accounts(db, remote, model):
    row = _record()
    batch = prepare(db, remote, [_HEADERS, row])
    with grant(db, remote[0], ["contracts"], []):
        result = run(db, batch)
        assert result["status"] == "pending" and not contract(db, row)
    other = _record()
    second = prepare(db, remote, [_HEADERS, other])
    remote[1]["binding_id"] = uuid4().hex
    result = run(db, second)
    assert result["status"] == "pending" and not contract(db, other)


def test_source_changed_or_partial_insert_rolls_back_the_whole_batch(db, remote, model, monkeypatch):
    row = _record()
    batch = prepare(db, remote, [_HEADERS, row])
    remote[3]["sheet.cells.get"]["cells"][1][3]["value"] = "22.00"
    assert run(db, batch)["status"] == "pending" and not contract(db, row)
    rows = [_record(), _record()]
    second = prepare(db, remote, [_HEADERS, *rows])
    original = auto.clean._insert

    def fail(db, job, r, uid, reserved):
        if r["_row"] == 3:
            raise ValueError("fixture")
        return original(db, job, r, uid, reserved)

    monkeypatch.setattr(auto.clean, "_insert", fail)
    assert run(db, second)["status"] == "pending"
    assert not any(contract(db, item) for item in rows)


def _submit_api(db, client, login, remote, *, doc="", auto_import=True):
    uid, _, _, responses = remote
    p = agent._actor(db, uid)
    if doc:
        responses["doc.contents.get"] = {"name": "例行流程规范", "content": doc, "version": "2"}
        staged = source.start(p, url="https://doc.weixin.qq.com/doc/" + uuid4().hex)
    else:
        rows = [_HEADERS, _record()]
        responses["sheet.workbook.get"] = {"sheets": [{"sheet_id": "s1", "name": "台账", "range": "A1:G2"}]}
        responses["sheet.cells.get"] = {"actual_range": "A1:G2", "cells": [[{"value": v} for v in r] for r in rows]}
        staged = source.start(p, url="https://doc.weixin.qq.com/sheet/" + uuid4().hex, table_id="s1")
    source.prepare(uid, staged["id"])
    body = {"source_id": staged["id"], "intelligent": auto_import, "auto_import": auto_import}
    headers = login("songjia")
    url = "/api/v1/imports/wecom/confirm"
    if auto_import:
        assert client.post(url, json={**body, "auto_import": "true"}, headers=headers).status_code in (400, 422)
        assert client.post(url, json=body, headers={**headers, "X-Xiaoju-Business": "imports.wecom_confirm"}).status_code == 403
    from tests.conftest import data
    response = data(client.post(url, json=body, headers=headers))
    db.expire_all()
    return response, body


def test_real_route_without_imports_menu_reuses_only_one_approved_batch(db, remote, client, login, model):
    from tests.conftest import data
    with grant(db, remote[0], ["contracts"], ["contracts:write"]):
        post, body = _submit_api(db, client, login, remote)
        path = "/api/v1/imports/wecom/batches/" + str(post["id"])
        assert post["status"] == "processing" and not post["reused"]
        h = login("songjia")
        live = data(client.get(path, headers=h))
        assert live["status"] == "done", live["note"]
        assert live["agent_plan"]["auto_import"]["imported"] == 1
        assert client.get(path, headers=login("admin")).status_code == 404
        again = data(client.post("/api/v1/imports/wecom/confirm", json=body, headers=h))
        assert again["id"] == post["id"] and again["reused"]
        assert client.get(f"/api/v1/imports/{post['id']}", headers=login("admin")).status_code == 404


def test_documents_require_employee_confirmation_before_category_review(kb_review_enabled, db, remote, client, login, monkeypatch):
    from app.models import KbDocument
    from tests.conftest import data
    notices = []
    monkeypatch.setattr(notify_service, "send", lambda *args, **kwargs: notices.append(args[2]))
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("文档只本地预整理"))
    doc = "管理制度流程规范，请按规定验收资料。" + uuid4().hex
    post, _ = _submit_api(db, client, login, remote, doc=doc)
    path = "/api/v1/imports/wecom/batches/" + str(post["id"])
    h = login("songjia")
    live = data(client.get(path, headers=h))
    plan = live["agent_plan"]
    assert not notices and live["status"] == "pending", live["note"]
    assert plan["auto_import"]["destination"] == "knowledge" and plan["auto_import"]["can_confirm"]
    assert not plan["steps"][0]["will_publish"] and "审核" in plan["summary"]
    assert not db.scalar(select(KbDocument.id).where(KbDocument.content_text.contains(doc)))
    data(client.post(path + "/decision", headers=h, json={"version": plan["version"], "approve": True}))
    done = data(client.get(path, headers=h))
    assert done["status"] == "done" and done["stage"] == "review", done["note"]
    saved = db.get(KbDocument, done["kb_doc"]["id"])
    assert saved.visibility == "private" and saved.status == "pending" and saved.uploader_id == remote[0]
    assert notices == ["kb_review"]


def test_document_without_kb_and_protected_document_never_published(db, remote, client, login, model):
    with grant(db, remote[0], ["contracts"], ["contracts:write"]):
        receipt, _ = _submit_api(db, client, login, remote, doc="项目验收说明文档，需保留真实原件。" + uuid4().hex)
        row = db.get(ImportBatch, receipt["id"])
        assert row.status == "pending" and "知识库" in row.note and not row.kb_doc_id
    receipt, _ = _submit_api(db, client, login, remote, doc="姓名、员工编号、出生日期、家庭住址、联系电话。" + uuid4().hex)
    row = db.get(ImportBatch, receipt["id"])
    assert row.status == "private" and not row.kb_doc_id


def test_old_confirmation_api_rechecks_personal_binding(db, remote, client, login, monkeypatch):
    monkeypatch.setattr(llm, "enabled", lambda: False)
    post, _ = _submit_api(db, client, login, remote, doc="运维资料巡检情况，需先核实。" + uuid4().hex, auto_import=False)
    remote[1]["binding_id"] = uuid4().hex
    result = client.post(f"/api/v1/imports/{post['id']}/confirm-kb", headers=login("songjia"),
                         json={"category": "客服"})
    assert result.status_code == 403
    assert not db.get(ImportBatch, post["id"]).kb_doc_id


def test_update_request_and_duplicates_are_never_automatic(db, remote, model):
    changed = _record()
    changed[1] += "变更"
    batch = prepare(db, remote, [_HEADERS, changed])
    assert run(db, batch)["status"] == "pending" and not contract(db, changed)
    original = _record()
    normal = prepare(db, remote, [_HEADERS, original])
    assert run(db, normal)["status"] == "done"
    retry = list(original)
    retry[3] = "5.00"
    duplicate = prepare(db, remote, [_HEADERS, retry])
    assert run(db, duplicate)["status"] == "pending"
    assert contract(db, original).amount == 12500
