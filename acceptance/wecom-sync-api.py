"""Browser fixture for module synchronization. Never points at a live tenant."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from openpyxl.utils.cell import range_boundaries
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.response import forbidden
from app.integration import llm
from app.models import BizContract, SysUser
from app.services import pi_bridge, wecom_cli_service as cli

assert settings.environment == "test" and settings.database_url.rsplit("/", 1)[-1].startswith("jucheng_test_wecom_sync_ui_")
assert settings.source_mode("wecom") == "mock" and not settings.scheduler_enabled
settings.wecom_sync_reader_userid = "admin"
with SessionLocal() as db:
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "admin"))
    contract = db.scalar(select(BizContract).where(BizContract.project_code.is_not(None)))
    table = [
        ["回款同步编号", "关联合同编码", "收款日期", "收款金额", "业务说明"],
        ["PAY-001", contract.contract_no, "2026-11-20", 12600, "模拟项目一期结算"],
        ["PAY-002", contract.contract_no, "2026-11-25", 5400, "模拟项目尾款"],
        ["PAY-003", "HT-0000-0000", "2026-11-28", 2860, "模拟缺失合同编号"],
        ["PAY-004", contract.contract_no, "2026-11-29", 1200, "重复编号等待确认"],
        ["PAY-004", contract.contract_no, "2026-11-30", 1300, "重复编号等待确认"],
    ]

manifest = {"user_id": uid, "binding_id": "b" * 32}


def owned(user_id, binding_id=None):
    if user_id != uid or binding_id not in (None, manifest["binding_id"]):
        raise forbidden("当前测试账号未绑定模拟企微")
    return manifest


def import_read(user_id, method, payload, binding_id, workspace_id):
    owned(user_id, binding_id)
    if method == "doc.search":
        return {"docs": [{"doc_name": "项目回款跟踪表 · 验收样例", "url": "https://doc.weixin.qq.com/sheet/acceptance"}]}
    if method == "sheet.workbook.get":
        return {"sheets": [{"sheet_id": "acceptance", "name": "2026年11月回款", "range": "A1:E6"}]}
    if method == "sheet.version.get":
        return {"version": 1}
    if method == "sheet.cells.get":
        left, top, right, bottom = range_boundaries(payload["range"])
        return {"actual_range": payload["range"], "cells": [row[left - 1:right] for row in table[top - 1:bottom]]}
    raise AssertionError(f"Unexpected fixture method {method}")


cli._owned = owned
cli.import_read = import_read
cli.status = lambda uid_: {"configured": uid == uid_, "available": uid == uid_, "identity_verified": uid == uid_, "binding_state": "ready" if uid == uid_ else "unbound", "message": "模拟企微接入"}
llm.enabled = lambda: True
llm.complete = lambda *args, **kwargs: '{"key":"A","links":{"contract":"B"}}'
pi_bridge.available = lambda: True


def run_pi(*, execute, **kwargs):
    assert execute("check_session_scope", {})["ok"]
    assert execute("read_source", {})["ok"]
    assert execute("inspect_headers", {"sheet_id": "acceptance"})["ok"]
    assert execute("check_mapping", {"sheet_id": "acceptance", "header_row": 1,
        "columns": ["A", "B", "C", "D", "E"], "keys": ["A"], "links": {"contract": "B"}})["eligible"] == 2
    assert execute("finish", {"use_draft": True})["status"] == "ready"
    return {"engine": "pi-coding-agent"}


pi_bridge.run = run_pi

from app.main import app
from fastapi.routing import APIRoute

app.router.routes.insert(0, APIRoute("/module-sync-fixture", lambda: {"fixture": "module_sync_synthetic"}, methods=["GET"]))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=18112, log_level="warning", access_log=False)
