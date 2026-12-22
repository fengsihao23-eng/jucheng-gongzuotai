"""本人勾选企微资料到后台导入结果回读，使用授权适配器的合成返回值。"""
import base64
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.integration import llm
from app.models import ImportBatch
from app.services import wecom_cli_service as cli
from tests.conftest import data
from tests.test_wecom_auto_import import _HEADERS, _record, contract, grant, model
from tests.test_wecom_import import preview, remote

ROOT = "/api/v1/imports/wecom"


def test_discover_is_metadata_only_and_selection_is_private(remote, client, login):
    _, binding, calls, replies = remote
    assert "disk.files.list" in cli.IMPORT_READ_METHODS
    document = {"id": "d-one", "file_name": "报价.xlsx", "type": "offline_excel"}
    replies["disk.files.list"] = {"files": [document, document, {"id": "p", "type": "folder"},
        {"id": "d-two", "file_name": "台账", "type": "sheet", "docid": "s1"}, {"type": "file"}],
        "has_more": True, "next_cursor": "part-two"}
    assert client.get(ROOT + "/discover").status_code == 401
    me = login("songjia")
    response = client.get(ROOT + "/discover?cursor=part-one", headers=me)
    assert "no-store" in response.headers["Cache-Control"]
    result = data(response)
    assert result["has_more"] and result["next_cursor"] == "part-two"
    assert result["skipped"] == 2
    assert [(x["title"], x["kind"]) for x in result["items"]] == [("报价.xlsx", "file"), ("台账", "sheet")]
    assert calls == [("disk.files.list", {"scope": "recent_files", "limit": 20, "cursor": "part-one"})]
    ident = result["items"][0]["id"]
    assert binding["binding_id"] not in response.text and "d-one" not in response.text
    assert client.post(ROOT + "/preview", headers=login("admin"), json={"source_id": ident}).json()["code"] != 0
    assert len(calls) == 1
    replies["disk.files.get"] = {"file": document}
    replies["disk.files.download"] = {"file_content": base64.b64encode(b"sample").decode()}
    ready = preview(client, me, "", source_id=ident)
    assert ready["state"] == "ready" and calls[-1] == ("disk.files.download", {"file_id": "d-one"})
    binding["binding_id"] = uuid4().hex
    assert client.post(ROOT + "/preview", headers=me, json={"source_id": ident}).json()["code"] != 0
    assert len(calls) == 3


@pytest.mark.parametrize("reply", [None, {"files": None}, {"files": [None]}, {"errcode": 101, "files": []}])
def test_bad_list_is_not_an_empty_success(remote, client, login, reply):
    remote[3]["disk.files.list"] = reply
    assert client.get(ROOT + "/discover", headers=login("songjia")).json()["code"] != 0


@pytest.mark.parametrize("automatic", [True, False])
def test_picker_receipt_and_owner_decision_without_imports_menu(db, remote, client, login, model, monkeypatch, automatic):
    uid, binding, calls, replies = remote
    row = _record()
    row[0] = "HT-2026-7820" if automatic else "HT-2026-7821"
    if not automatic:
        monkeypatch.setattr(llm, "complete", lambda *a, **kw: None)
    with grant(db, uid, ["contracts"], ["contracts:write"]):
        me, other = login("songjia"), login("admin")
        item = {"id": uuid4().hex, "type": "sheet", "docid": uuid4().hex, "file_name": "签约台账"}
        replies["disk.files.list"] = {"files": [item]}
        replies["disk.files.get"] = {"file": item}
        replies["sheet.workbook.get"] = {"sheets": [{"sheet_id": "s1", "name": "台账", "range": "A1:G2"}]}
        replies["sheet.cells.get"] = {"actual_range": "A1:G2", "cells": [
            [{"value": val} for val in values] for values in [_HEADERS, row]]}
        choice = data(client.get(ROOT + "/discover", headers=me))["items"][0]
        source = preview(client, me, "", source_id=choice["id"], table_id="s1")
        assert source["state"] == "ready"
        opt = {"source_id": source["id"], "intelligent": True, "auto_import": True}
        for fields in [{"intelligent": False}, {"auto_import": "true"}, {"auto_import": False}]:
            assert client.post(ROOT + "/confirm", headers=me, json={**opt, **fields}).json()["code"] != 0
        assert client.post(ROOT + "/confirm", headers={**me, "X-Xiaoju-Business": "imports.wecom_confirm"},
                           json=opt).json()["code"] != 0
        assert not contract(db, row)
        receipt = data(client.post(ROOT + "/confirm", headers=me, json=opt))
        url = ROOT + "/batches/" + str(receipt["id"])
        batch = data(client.get(url, headers=me))
        assert batch["uploader_id"] == uid and "_auto_request" not in batch["suggestion"]
        assert data(client.get(ROOT + "/batches", headers=me))["items"][0]["id"] == batch["id"]
        assert client.get(url, headers=other).json()["code"] != 0
        assert client.post(url + "/retry", headers=other).json()["code"] != 0
        plan = batch["agent_plan"]
        if not automatic:
            assert not contract(db, row) and plan["auto_import"]["can_confirm"], batch["note"]
            decision = {"version": plan["version"], "approve": True}
            assert client.post(url + "/decision", headers=other, json=decision).json()["code"] != 0
            data(client.post(url + "/retry", headers=me))
            assert client.post(url + "/decision", headers=me, json=decision).json()["code"] != 0
            decision["version"] = data(client.get(url, headers=me))["agent_plan"]["version"]
            data(client.post(url + "/decision", headers=me, json=decision))
            batch = data(client.get(url, headers=me))
        assert batch["status"] == "done", batch["note"]
        assert batch["agent_plan"]["auto_import"]["automatic"] == automatic
        assert contract(db, row).amount == 12500
        assert data(client.post(ROOT + "/confirm", headers=me, json=opt))["reused"]
        binding["binding_id"] = uuid4().hex
        assert not data(client.get(ROOT + "/batches", headers=me))["items"]
        assert client.get(url, headers=me).json()["code"] != 0
        assert db.scalar(select(ImportBatch.status).where(ImportBatch.id == batch["id"])) == "done"
