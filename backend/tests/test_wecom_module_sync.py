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
from app.models import BizContract, BizProject, FinLedgerEntry, SysUser, WecomSyncRecord, WecomSyncSource
from app.services import wecom_cli_service as cli, wecom_sync as sync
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
    sync.scheduled(db)
    assert published(client, path, headers)["total"] == 1
    assert [row["present"] for row in published(client, path, headers, retained=True)["items"]] == [True, False]
    assert db.scalar(select(func.count()).select_from(WecomSyncRecord).where(WecomSyncRecord.source_id == source["id"])) == 2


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
    _, file_path = bind(client, login, "kb", file_id=loc, sheet="")
    publish(client, file_path, headers)
    assert "微盘" in published(client, file_path, headers)["items"][0]["values"]["$body"]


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
