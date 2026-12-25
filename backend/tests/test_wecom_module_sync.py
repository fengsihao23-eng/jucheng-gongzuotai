"""End-to-end module workflows using the official reader's response shapes."""
from base64 import b64encode
from datetime import timedelta
from uuid import uuid4

import pytest
from openpyxl.utils.cell import get_column_letter, range_boundaries
from sqlalchemy import func, select

from app.core.config import settings
from app.core.response import BizError, forbidden
from app.core.timeutil import utcnow
from app.integration import llm
from app.models import BizContract, BizProject, ContractWorkbook, FinLedgerEntry, SysUser, WecomSyncRecord, WecomSyncSource
from app.services import dict_service, pi_bridge, wecom_cli_service as cli, wecom_sync as sync
from tests.conftest import data

BASE = "/api/v1/wecom-sync/modules"


@pytest.fixture
def remote(db, monkeypatch, tmp_path):
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    manifest = {"binding_id": uuid4().hex, "user_id": admin.id}
    monkeypatch.setattr(settings, "wecom_sync_reader_userid", admin.wecom_userid)
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")

    def owned(user_id, binding_id=None):
        if user_id != admin.id or binding_id not in (None, manifest["binding_id"]):
            raise forbidden("同步绑定已变化")
        return manifest

    monkeypatch.setattr(cli, "_owned", owned)
    replies, calls = {}, []
    location = "module_" + uuid4().hex

    def request(uid, method, payload, binding_id, workspace_id):
        assert uid == admin.id and binding_id == manifest["binding_id"]
        calls.append((method, payload))
        response = replies[method]
        if isinstance(response, BizError):
            raise response
        return response(payload) if callable(response) else response

    monkeypatch.setattr(cli, "import_read", request)
    return replies, calls, location


def online(replies, values, *, versions=None):
    width = len(values[0])
    replies["sheet.version.get"] = (lambda _: {"version": next(versions)}) if versions else {"version": 3}
    replies["sheet.workbook.get"] = {"sheets": [
        {"sheet_id": "data", "name": "2026", "range": "A1:" + get_column_letter(width) + str(len(values))}]}

    def cells(payload):
        left, top, right, bottom = range_boundaries(payload["range"])
        return {"actual_range": payload["range"],
                "cells": [row[left - 1:right] for row in values[top - 1:bottom]]}

    replies["sheet.cells.get"] = cells


def bind(client, login, module, url="", file_id="", sheet="data", keys=None, links=None, fixed=None, title="同步测试"):
    headers = login("admin")
    entry = f"{BASE}/{module}"
    resource = {"url": url, "file_id": file_id, "sheet_id": sheet}
    inspection = data(client.post(entry + "/inspect", headers=headers, json=resource))
    source = data(client.post(entry + "/sources", headers=headers, json={**resource, "title": title, "mapping": {
        "structure": inspection["structure"], "columns": [column["id"] for column in inspection["columns"]],
        "keys": keys or [], "links": links or {}, "fixed": fixed or {},
    }}))
    return source, f"{entry}/sources/{source['id']}"


def run(client, path, headers, preview=None, *, status=None):
    queued = data(client.post(path + "/runs", headers=headers, json={"preview_id": preview}))
    result = data(client.get(f"{path}/runs/{queued['id']}", headers=headers))
    if status:
        assert result["status"] == status, result
    return result


def publish(client, path, headers):
    preview = run(client, path, headers, status="ready")
    return run(client, path, headers, preview["id"], status="published")


def published(client, path, headers, retained=False):
    return data(client.get(path + "/records", headers=headers, params={"retained": retained}))


def test_exact_identity_and_relationships_keep_existing_business_records(remote, client, login, db):
    replies, _, loc = remote
    contract = db.scalar(select(BizContract).where(BizContract.project_code.is_not(None), BizContract.is_deleted.is_(False)))
    project = db.scalar(select(BizProject).where(BizProject.project_code == contract.project_code))
    original = (contract.amount, contract.project_code, project.name)
    rows = [["同步编号", "合同编号", "摘要"], ["R1", contract.contract_no, "项目回款说明"], ["R2", "不匹配", "需要核对"],
            ["R3", contract.contract_no, "重复原行"], ["R3", contract.contract_no, "重复不同值"]]
    online(replies, rows)
    headers = login("admin")
    _, path = bind(client, login, "collections", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"], links={"contract": "B"})
    result = publish(client, path, headers)
    assert result["report"]["review"] == 3 and result["report"]["new"] == 1
    record, = published(client, path, headers)["items"]
    assert {link["role"] for link in record["links"]} == {"contract", "project"}
    replies["doc.contents.get"] = {"name": "补充文档", "content": f"项目编码：{project.project_code}\n项目资料。", "version": 2}
    _, other = bind(client, login, "projects", f"https://doc.weixin.qq.com/doc/{loc}", sheet="")
    publish(client, other, headers)
    related = data(client.get(f"{path}/records/{record['id']}/related?role=project", headers=headers))
    assert [row["module"] for row in related["items"]] == ["projects"]
    db.expire_all()
    assert (contract.amount, contract.project_code, project.name) == original


def test_preview_guards_change_retry_and_removed_rows(remote, client, login, db):
    replies, _, loc = remote
    rows = [["同步编号", "内容"], ["ID1", "原始内容"], ["ID2", "待移除内容"]]
    online(replies, rows)
    headers = login("admin")
    source, path = bind(client, login, "operations", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"])
    first = run(client, path, headers, status="ready")
    rows[1][1] = "预览之后更新"
    newer = run(client, path, headers, first["id"], status="ready")
    assert "发生变化" in newer["report"]["message"]
    assert published(client, path, headers)["total"] == 0
    done = run(client, path, headers, newer["id"], status="published")
    retry = run(client, path, headers, newer["id"], status="published")
    assert retry["id"] == done["id"]
    assert published(client, path, headers)["total"] == 2
    data(client.patch(path + "/settings", headers=headers,
                      json={"revision": source["revision"], "automatic": True, "interval_minutes": 120}))
    rows.pop()
    online(replies, rows)
    config = db.get(WecomSyncSource, source["id"])
    config.due_at = utcnow() - timedelta(seconds=1)
    db.commit()
    outcome = sync.scheduled(db)
    assert outcome["status"] == "success" and outcome["rows"] == 1
    assert published(client, path, headers)["total"] == 1
    assert [row["present"] for row in published(client, path, headers, retained=True)["items"]] == [True, False]
    assert db.scalar(select(func.count()).select_from(WecomSyncRecord).where(WecomSyncRecord.source_id == source["id"])) == 2


def test_automatic_sync_does_not_report_success_for_a_failed_reader(remote, client, login, db):
    replies, _, loc = remote
    online(replies, [["编号", "内容"], ["01", "原始记录"]])
    headers = login("admin")
    source, path = bind(client, login, "operations", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"])
    publish(client, path, headers)
    data(client.patch(path + "/settings", headers=headers,
                      json={"revision": source["revision"], "automatic": True, "interval_minutes": 120}))
    config = db.get(WecomSyncSource, source["id"])
    config.due_at = utcnow() - timedelta(seconds=1)
    db.commit()
    replies["sheet.workbook.get"] = forbidden("需重新确认来源")
    result = sync.scheduled(db)
    assert result["status"] == "failed" and "失败 1 项" in result["message"]
    assert published(client, path, headers)["items"][0]["values"]["B"] == "原始记录"
    online(replies, [["编号", "内容"], ["01", "原始记录"], ["", "缺少编号"]])
    config.due_at = utcnow() - timedelta(seconds=1)
    db.commit()
    result = sync.scheduled(db)
    assert result["status"] == "partial" and "待核对 1 项" in result["message"]
    assert published(client, path, headers)["total"] == 1


def test_source_failure_and_column_drift_leave_prior_data(remote, client, login):
    replies, _, loc = remote
    rows = [["同步编号", "阶段"], ["01", "正常"]]
    online(replies, rows)
    headers = login("admin")
    _, path = bind(client, login, "market", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"])
    publish(client, path, headers)
    rows[0][1] = "其他概念"
    drift = run(client, path, headers, status="error")
    assert "结构" in drift["report"]["message"]
    replies["sheet.workbook.get"] = BizError(40301, "授权过期", data={"authorization_url": "https://work.weixin.qq.com/"})
    expired = run(client, path, headers, status="error")
    assert expired["report"]["authorization_url"] == "https://work.weixin.qq.com/"
    assert published(client, path, headers)["items"][0]["values"]["B"] == "正常"


def test_smart_ids_and_wecom_disk_document(remote, client, login):
    replies, _, loc = remote
    replies.update({
        "smartsheet.sheets.list": {"sheets": [{"sheet_id": "data", "title": "记录", "type": "smartsheet"}]},
        "smartsheet.fields.list": {"fields": [{"field_id": "f1", "field_title": "工单问题", "field_type": "text"}]},
        "smartsheet.records.list": {"records": [{"record_id": "r01", "values": {"工单问题": "检修网络"}}], "total": 1},
        "disk.files.get": {"file": {"id": loc, "type": "file", "file_name": "业务手册.txt", "update_time": 1}},
        "disk.files.download": {"file_content": b64encode("企业微信微盘提供的业务文档正文。".encode()).decode()},
    })
    headers = login("admin")
    _, smart_path = bind(client, login, "service", f"https://doc.weixin.qq.com/smartsheet/{loc}", keys=["$record"])
    publish(client, smart_path, headers)
    assert published(client, smart_path, headers)["items"][0]["position"] == "r01"
    source, file_path = bind(client, login, "kb", file_id=loc, sheet="")
    publish(client, file_path, headers)
    assert "微盘" in published(client, file_path, headers)["items"][0]["values"]["$body"]
    assert source["can_download_original"]
    original = client.get(file_path + "/original", headers=headers)
    assert original.content == "企业微信微盘提供的业务文档正文。".encode()
    assert original.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
    assert client.get(file_path + "/original", headers=login("songjia")).status_code in {403, 404}


def test_search_permission_and_ai_suggestion_cannot_inject_mapping(remote, client, login, monkeypatch):
    replies, calls, loc = remote
    online(replies, [["记录编号", "某系统项目码", "备注"], ["X1", "具体项目01", "保密正文内容"]])
    prompt = {}

    def complete(system, user, **kwargs):
        prompt["user"] = user
        return '{"key":"Z","links":{"project":"B","contract":"Z","spoof":"C"}}'

    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "complete", complete)
    url = f"https://doc.weixin.qq.com/sheet/{loc}"
    route = f"{BASE}/portal"
    assert client.get(route + "/search", headers=login("songjia"), params={"keyword": "文档"}).status_code == 403
    assert not calls
    resp = data(client.post(route + "/inspect", headers=login("admin"),
                            json={"url": url, "sheet_id": "data", "use_ai": True}))
    assert resp["suggestion"] == {"keys": ["A"], "links": {"project": "B"}, "method": "规则及 AI 建议"}
    assert "保密正文" not in prompt["user"] and "具体项目01" not in prompt["user"]
    invalid = client.post(route + "/inspect", headers=login("admin"), json={"url": "https://example.com/doc/a"})
    assert invalid.status_code == 400


def test_published_finance_source_only_makes_a_native_review_draft(remote, client, login, db):
    replies, _, loc = remote
    online(replies, [["同步编号", "收款日期", "收款银行", "汇款公司", "收入金额", "流水号"],
                     ["sync1", "2026-10-20", "测试银行", "测试付款单位", 123.4, loc]])
    source, path = bind(client, login, "journal", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"], title="银行收入")
    headers = login("admin")
    publish(client, path, headers)
    before = db.scalar(select(func.count()).select_from(FinLedgerEntry))
    draft = data(client.post(path + "/finance-draft", headers=headers, json={"kind": "bank_receipt"}))
    assert draft["counts"]["ready"] == 1 and draft["kind"] == "bank_receipt"
    assert db.scalar(select(func.count()).select_from(FinLedgerEntry)) == before
    assert client.get(path + "/records", headers=login("songjia")).status_code in {403, 404}
    assert source["can_manage"]


def test_search_flags_existing_workbook_and_exposes_verified_original_link(remote, client, login, db):
    replies, calls, loc = remote
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    url = f"https://doc.weixin.qq.com/sheet/{loc}"
    workbook = ContractWorkbook(source_key=loc, config={"title": "固定合同台账", "url": url + "?scode=private",
        "docid": loc, "enabled": True, "reader_id": admin.id})
    db.add(workbook)
    previous = dict_service.get(db, "business_workbook", "primary")
    setting = dict_service.put(db, "business_workbook", "primary", {"enabled": True, "source_key": loc})
    db.commit()
    try:
        replies["doc.search"] = {"docs": [{"doc_name": "固定合同台账", "docid": loc, "doc_type": "sheet"},
                                        {"doc_name": "无效地址", "url": "https://example.test/"}]}
        headers = login("admin")
        route = BASE + "/contracts"
        item = data(client.get(route, headers=headers))["existing_workbook"]
        assert item["original_url"] == url
        info = data(client.get(route + "/search?keyword=合同台账&kind=doc", headers=headers))
        assert info["searched_at"] and info["skipped"] == 1
        assert info["items"][0]["existing"] and info["items"][0]["url"] == url
        assert calls == [("doc.search", {"keywords": ["合同台账"], "limit": 20})]
    finally:
        if previous is None:
            db.delete(setting)
        else:
            setting.dict_value = previous
        db.delete(workbook)
        db.commit()


def test_pi_task_reads_headers_checks_all_rows_and_prepares_only_a_draft(remote, client, login, db, monkeypatch):
    replies, calls, loc = remote
    contract = db.scalar(select(BizContract).where(BizContract.is_deleted.is_(False)))
    online(replies, [["2026 汇总", None, None], ["外部凭证号", "关联合同编码", "摘要"],
        ["A-01", contract.contract_no, "私有备注测试样例"], ["A-02", "不存在的编号", "需核对"],
        ["A-03", contract.contract_no, "重复数据"], ["A-03", contract.contract_no, "重复数据"]])
    monkeypatch.setattr(pi_bridge, "available", lambda: True)
    before = db.scalar(select(func.count()).select_from(WecomSyncSource))

    def fake_pi(*, execute, specs, **_):
        assert {tool["name"] for tool in specs} == {"read_source", "inspect_headers", "check_mapping", "finish"}
        assert execute("check_session_scope", {}) == {"ok": True}
        assert not execute("finish", {"use_draft": True})["ok"]
        found = execute("read_source", {})
        assert found["tables"][0]["id"] == "data"
        headers = execute("inspect_headers", {"sheet_id": "data"})
        assert headers["candidates"][0]["row"] == 2
        assert "私有备注测试样例" not in str(headers)
        result = execute("check_mapping", {"sheet_id": "data", "header_row": 2, "columns": ["A", "B", "C"],
                                          "keys": ["A"], "links": {"contract": "B"}})
        assert result["total"] == 4 and result["eligible"] == 1 and result["review"] == 3
        assert "私有备注测试样例" not in str(result)
        assert execute("finish", {"use_draft": True})["status"] == "ready"
        assert execute("check_session_scope", {}) == {"ok": True}
        return {"engine": "pi-coding-agent"}

    monkeypatch.setattr(pi_bridge, "run", fake_pi)
    endpoint = BASE + "/collections/analysis"
    headers = login("admin")
    body = {"url": f"https://doc.weixin.qq.com/sheet/{loc}", "instruction": "以凭证号匹配"}
    queued = data(client.post(endpoint, json=body, headers=headers))
    assert queued["status"] == "queued"
    done = data(client.get(endpoint, headers=headers))
    assert done["status"] == "ready" and done["engine"] == "pi-coding-agent"
    assert done["id"] == queued["id"]
    assert done["result"]["mapping"]["keys"] == ["A"]
    assert done["result"]["inspection"]["header_row"] == 2
    assert done["result"]["report"]["links"]["合同编号"] == 1
    assert any(m == "sheet.cells.get" and p["range"] == "A2:C6" for m, p in calls)
    assert db.scalar(select(func.count()).select_from(WecomSyncSource)) == before
    assert client.get(endpoint, headers=login("songjia")).status_code == 403


def test_pi_task_rejects_changed_headers_and_unverified_plan(remote, client, login, monkeypatch):
    replies, _, loc = remote
    rows = [["同步编号", "项目名称"], ["K-1", "原业务"], ["K-2", "其他业务"]]
    online(replies, rows)
    monkeypatch.setattr(pi_bridge, "available", lambda: True)

    def fake_pi(*, execute, **_):
        execute("read_source", {})
        execute("inspect_headers", {"sheet_id": "data"})
        rows[0][0] = "另一编号"
        rejected = execute("check_mapping", {"sheet_id": "data", "header_row": 1, "columns": ["A", "B"], "keys": ["A"]})
        assert not rejected["ok"] and "变化" in rejected["message"]
        assert not execute("finish", {"use_draft": True})["ok"]
        execute("finish", {"use_draft": False})
        return {"engine": "pi-coding-agent"}

    monkeypatch.setattr(pi_bridge, "run", fake_pi)
    endpoint = BASE + "/projects/analysis"
    headers = login("admin")
    data(client.post(endpoint, json={"url": f"https://doc.weixin.qq.com/sheet/{loc}"}, headers=headers))
    task = data(client.get(endpoint, headers=headers))
    assert task["status"] == "review" and not task.get("result")


def test_unpublished_run_and_original_require_the_bound_reader(remote, client, login, monkeypatch):
    replies, _, loc = remote
    online(replies, [["编号", "测试列"], ["1", "仅当前授权可见的内容"]])
    h = login("admin")
    source, path = bind(client, login, "operations", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"])
    snapshot = run(client, path, h, status="ready")

    def changed(*_):
        raise forbidden("当前授权已变化")

    monkeypatch.setattr(cli, "_owned", changed)
    for tail in ("/runs", "/runs/" + str(snapshot["id"]), "/original"):
        assert client.get(path + tail, headers=h).status_code == 403
    detail = data(client.get(BASE + "/operations", headers=h))
    current = next(x for x in detail["sources"] if x["id"] == source["id"])
    assert not current.get("current_run") and not current.get("original_url")
    assert not current.get("url") and not current.get("file_id")


def test_reader_can_reinspect_same_source_after_permission_change(remote, client, login, db, monkeypatch):
    from app.services import wecom_import_service

    replies, calls, loc = remote
    online(replies, [["编号", "内容"], ["01", "核对记录"]])
    headers = login("admin")
    source, path = bind(client, login, "operations", f"https://doc.weixin.qq.com/sheet/{loc}", keys=["A"])
    publish(client, path, headers)
    monkeypatch.setattr(wecom_import_service, "_scope", lambda p: "e" * 64)
    module = data(client.get(f"{BASE}/operations", headers=headers))
    blocked = next(item for item in module["sources"] if item["id"] == source["id"])
    assert blocked["sync_block"] and not blocked["url"] and blocked["current_run"] is None
    assert client.post(path + "/runs", headers=headers, json={}).status_code == 403
    endpoint = f"{BASE}/operations/inspect"
    read_count = len(calls)
    assert client.post(endpoint, headers=login("songjia"), json={"source_id": source["id"]}).status_code in (403, 404)
    assert len(calls) == read_count
    inspection = data(client.post(endpoint, headers=headers, json={"source_id": source["id"]}))
    assert inspection["sample"] and inspection["structure"] == blocked["mapping"]["structure"]
    saved = data(client.patch(path + "/mapping", headers=headers,
        json={"revision": blocked["revision"], "header_row": 1, "mapping": {
            key: blocked["mapping"][key] for key in ("structure", "columns", "keys", "links", "fixed")
        }}))
    assert not saved["sync_block"] and not saved["automatic"]
    publish(client, path, headers)
    assert published(client, path, headers)["total"] == 1
