"""本地资料、明确的聊天自动入账及人工补正。只用合成表格与离线模型替身。"""
from itertools import count
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.integration import llm
from app.models import BizOpportunity, BizPayment, BizProject, ImportBatch, SysUser
from app.services import xiaoju_departments as chat, xiaoju_service
from tests.conftest import data, deletion_body
from tests.test_department_tasks import _submit
from tests.test_intake_agent import _book
from tests.test_wecom_auto_import import _HEADERS, _KEYS, _record, contract, grant, model, prepare, run
from tests.test_wecom_import import remote


ROOT = "/api/v1/imports"
NUMBERS = count(7400)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")


def _line():
    row = _record()
    row[0] = f"HT-2026-{next(NUMBERS)}"
    return row


def _send(client, headers, rows, name="合同台账", **form):
    return client.post(ROOT, headers=headers, data={"intelligent": "true", "auto_import": "true", **form},
                       files={"file": (name + ".xlsx", _book({name: rows}))})


def _get(client, h, result):
    ident = data(result)["id"]
    path = f"{ROOT}/{ident}"
    return path, data(client.get(path, headers=h))


def _approve(client, path, h, plan):
    return client.post(path + "/decision", headers=h, json={"version": plan["version"], "approve": True})


def test_direct_local_import_is_explicit_owned_and_reversible(db, client, login, model):
    h = login("songjia")
    row = _line()
    rows = [_HEADERS, row]
    for body in [{"auto_import": "1"}, {"intelligent": "false"}]:
        assert _send(client, h, rows, **body).status_code in (400, 422)
    assert _send(client, {**h, "X-Xiaoju-Business": "imports.upload"}, rows).status_code == 403
    assert not contract(db, row)
    content = _book({"合同台账": rows})

    def send():
        return client.post(ROOT, headers=h, data={"intelligent": "true", "auto_import": "true"},
                           files={"file": ("同一原件.xlsx", content)})

    path, view = _get(client, h, send())
    assert view["status"] == "done", view["note"]
    assert view["agent_plan"]["auto_import"]["automatic"] and view["agent_plan"]["totals"]["imported"] == 1
    assert contract(db, row).amount == 12500
    assert client.get(path, headers=login("admin")).status_code == 404
    assert client.get(view["file"]["url"], headers=login("admin")).status_code == 404
    assert send().status_code == 409
    data(client.post(path + "/withdraw", headers=h, json=deletion_body()))
    db.expire_all()
    assert not contract(db, row)


def test_no_opt_in_keeps_existing_draft_only(client, login, db, model, monkeypatch):
    from app.services import import_service
    monkeypatch.setattr(import_service, "process_many", lambda *_: None)
    row = _line()
    value = data(_send(client, login("songjia"), [_HEADERS, row], auto_import="false"))
    assert not value["suggestion"].get("auto_import") and not contract(db, row)


def test_corrections_use_yuan_require_new_confirmation_and_preserve_the_file(db, client, login, model):
    h = login("songjia")
    row = _line()
    row[4] = "02/07/2026"
    path, item = _get(client, h, _send(client, h, [_HEADERS[:-1], row[:-1]]))
    old = item["agent_plan"]
    assert old["auto_import"]["can_revise"] and not old["auto_import"]["can_confirm"]
    assert any(f["key"] == "owner" for f in old["steps"][0]["editable_fields"])
    body = {"version": old["version"], "changes": [
        {"row": 2, "field": "owner", "value": "songjia"},
        {"row": 2, "field": "amount", "value": "12880.05"},
        {"row": 2, "field": "sign_date", "value": "2026-07-02"}]}
    wrong = {**body, "changes": [{"row": 2, "field": "owner_id", "value": "1"}]}
    assert client.post(path + "/revise", headers=h, json=wrong).status_code == 400
    assert client.post(path + "/revise", headers=login("admin"), json=body).status_code == 404
    fixed = data(client.post(path + "/revise", headers=h, json=body))
    assert fixed["file"]["sha256"] == item["file"]["sha256"]
    plan = fixed["agent_plan"]
    assert plan["version"] != old["version"] and plan["auto_import"]["can_confirm"], plan["summary"]
    assert str(plan["steps"][0]["preview"][0]["amount"]) == "12880.05"
    assert not contract(db, row)
    assert _approve(client, path, h, old).status_code == 409
    assert client.post(path + "/revise", headers=h, json=body).status_code == 409
    data(_approve(client, path, h, plan))
    done = data(client.get(path, headers=h))
    assert done["status"] == "done" and not done["agent_plan"]["auto_import"]["automatic"], done["note"]
    assert str(contract(db, row).amount) == "12880.05"


def test_correct_ambiguous_column_without_overwriting_existing_ledger(db, client, login, model):
    h = login("songjia")
    row = _line()
    labels = [*_HEADERS[:-1], "待确认人员"]
    path, item = _get(client, h, _send(client, h, [labels, row]))
    plan = item["agent_plan"]
    mapping = {str(i): key for i, key in enumerate(_KEYS)}
    assert plan["auto_import"]["can_revise"]
    for wrong in ({**mapping, "6": "name"}, {**mapping, "6": None}, {**mapping, "7": "remark"}):
        r = client.post(path + "/revise", headers=h, json={"version": plan["version"], "mapping": wrong})
        assert r.status_code == 400
    checked = data(client.post(path + "/revise", headers=h, json={"version": plan["version"], "mapping": mapping}))
    assert checked["agent_plan"]["auto_import"]["can_confirm"]
    assert not contract(db, row)
    data(_approve(client, path, h, checked["agent_plan"]))
    assert contract(db, row).amount == 12500


def test_permission_revocation_hides_preview_and_blocks_pending_edits(db, client, login, model):
    h = login("songjia")
    row = _line()
    model["warnings"] = ["请复核"]
    path, item = _get(client, h, _send(client, h, [_HEADERS, row]))
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "songjia"))
    with grant(db, uid, ["imports", "clean"], ["clean:import"]):
        body = {"version": item["agent_plan"]["version"], "changes": [{"row": 2, "field": "name", "value": "新名称"}]}
        assert client.post(path + "/revise", headers=h, json=body).status_code in (403, 404)
        assert _approve(client, path, h, item["agent_plan"]).status_code in (403, 404)
        assert client.get(item["file"]["url"], headers=h).status_code == 404
        assert not contract(db, row)


def test_wecom_correction_rechecks_remote_before_commit(remote, db, login, client, model):
    row = _line()
    row[3] = "单位待定"
    batch = prepare(db, remote, [_HEADERS, row])
    plan = run(db, batch)["agent_plan"]
    h = login("songjia")
    path = f"{ROOT}/wecom/batches/{batch.id}"
    checked = data(client.post(path + "/revise", headers=h, json={"version": plan["version"],
        "changes": [{"row": 2, "field": "amount", "value": "6700"}]}))
    assert checked["agent_plan"]["auto_import"]["can_confirm"]
    remote[3]["sheet.cells.get"]["cells"][1][3]["value"] = "6500"
    data(_approve(client, path, h, checked["agent_plan"]))
    assert data(client.get(path, headers=h))["status"] == "pending"
    assert not contract(db, row)


def test_opportunity_insert_and_high_risk_payment_requires_human(db, client, login, model):
    h = login("songjia")
    contract_row = _line()
    _, contract_view = _get(client, h, _send(client, h, [_HEADERS, contract_row]))
    assert contract_view["status"] == "done"
    name = "商机测试" + uuid4().hex[:8]
    cols = ["销售机会名称", "签约甲方全称", "预估成交额（元）", "业务条线", "商机负责人", "当前销售阶段"]
    values = [name, "合成客户", "3000", "XY", "songjia", "初步接触"]
    model.update(target="opportunity", mapping=dict(zip(map(str, range(6)),
        ["name", "customer_name", "amount", "business_line", "owner", "stage"])))
    _, opportunity = _get(client, h, _send(client, h, [cols, values], "商机台账"))
    assert opportunity["status"] == "done", opportunity["note"]
    assert db.scalar(select(BizOpportunity).where(BizOpportunity.name == name)).amount == 3000
    model.update(target="payment", mapping=dict(zip(map(str, range(4)),
        ["contract_no", "amount", "payment_date", "customer_name"])))
    cols = ["合同编号", "本次到账金额（元）", "实际到账日期", "付款单位"]
    values = [contract_row[0], "155", "2026-07-09", contract_row[2]]
    _, payment = _get(client, h, _send(client, h, [cols, values], "回款台账"))
    assert payment["status"] == "pending" and payment["agent_plan"]["auto_import"]["can_confirm"], payment["note"]
    assert not db.scalar(select(BizPayment).where(BizPayment.contract_id == contract(db, contract_row).id))


def test_project_milestones_require_human(db, client, login, model):
    cols = ["项目编号", "工程项目名称", "甲方名称", "业务线", "项目经理", "开工日期", "计划完工日期"]
    values = ["JC-XY-2026-974", "测试项目", "合成客户", "XY", "admin", "2026-07-01", "2026-08-01"]
    model.update(target="project", mapping=dict(zip(map(str, range(7)),
        ["project_code", "name", "customer_name", "business_line", "owner", "start_date", "plan_end_date"])))
    _, project = _get(client, login("admin"), _send(client, login("admin"), [cols, values], "项目台账"))
    assert project["status"] == "pending" and project["agent_plan"]["auto_import"]["can_confirm"], project["note"]
    assert not db.scalar(select(BizProject).where(BizProject.project_code == values[0]))


@pytest.mark.parametrize("text", ["如何自动导入合同？", "帮我预览资料，暂时别入库", "请勿自动导入附件到合同台账",
                                  "举例：自动导入附件到合同台账", "请自动导入附件，等我确认",
                                  "请自动导入合同台账并发消息", "把项目清单导入台账", "请帮我分析附件"])
def test_never_auto_from_guarded_or_ambiguous_chat_prompts(text):
    assert not chat.auto_intent(text)


def test_current_chat_request_processes_only_explicitly_attached_table(db, client, login, monkeypatch, model):
    monkeypatch.setattr(xiaoju_service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(xiaoju_service._executor, "submit", lambda fn, *a: fn(*a))
    monkeypatch.setattr(xiaoju_service.subprocess, "Popen", lambda *a, **k: pytest.fail("不应启动普通聊天代理"))
    h = login("songjia")
    row = _line()
    upload = data(client.post("/api/v1/assistant/business/files", headers=h,
                              files={"file": ("台账.xlsx", _book({"合同": [_HEADERS, row]}))}))
    message = "请智能导入附件到业务台账，需核对时让我补充。"
    assert chat.auto_intent(message)
    task = _submit(client, h, message, [upload["id"]])
    assert task["state"] == "succeeded", task["message"]
    assert task["business_results"][0]["operation_id"] == "imports.batch"
    ident = task["business_results"][0]["data"]["id"]
    batch = db.get(ImportBatch, ident)
    assert batch.channel == "xiaoju" and batch.status == "done"
    assert contract(db, row).amount == 12500


def test_late_issue_preserves_original_value_and_all_rows_stay_pending(db, client, login, model):
    h = login("songjia")
    rows = [_line() for _ in range(22)]
    rows[-1][3] = "500元"  # 与表头万元冲突
    rows[-1][4] = "04/05/2026"
    path, item = _get(client, h, _send(client, h, [_HEADERS, *rows]))
    plan = item["agent_plan"]
    step = plan["steps"][0]
    assert len(step["preview"]) == 20 and step["preview_truncated"]
    issue = next(r for r in step["review_rows"] if r["_row"] == 23)
    assert issue["amount"] is None and issue["sign_date"] is None
    assert issue["_raw"]["amount"] == "500元"
    body = {"version": plan["version"], "changes": [{"row": 23, "field": "amount", "value": "500"},
            {"row": 23, "field": "sign_date", "value": "2026-04-05"}]}
    checked = data(client.post(path + "/revise", headers=h, json=body))["agent_plan"]
    assert checked["auto_import"]["can_confirm"]
    last = next(r for r in checked["steps"][0]["review_rows"] if r["_row"] == 23)
    assert str(last["amount"]) == "500.00" and last["_raw"]["sign_date"] == "04/05/2026"
    assert not contract(db, rows[0]) and not contract(db, rows[-1])


def test_archive_members_are_independent_and_sensitive_material_is_not_sent(db, client, login, model):
    import io
    import zipfile
    output = io.BytesIO()
    row = _line()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("明细.xlsx", _book({"台账": [_HEADERS, row]}))
        archive.writestr("人事信息登记表.xlsx", _book({"员工": [["姓名", "工号", "联系电话"]]}))
    h = login("songjia")
    receipt = data(client.post(ROOT, headers=h, data={"intelligent": "true", "auto_import": "true"},
                               files={"file": ("合成资料.zip", output.getvalue())}))
    rows = [data(client.get(f"{ROOT}/{b['id']}", headers=h)) for b in receipt["batches"]]
    assert sorted(b["status"] for b in rows) == ["done", "private"]
    assert contract(db, row).amount == 12500
