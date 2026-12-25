"""Regression checks for real and unavailable finance operations."""
import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.integration.lemoncloud import connection_status
from app.integration.lemoncloud.live import LemonCloudApiError, LiveLemonCloud
from app.models import FinVoucher, SyncLemonBatch
from app.services import lemoncloud_service
from tests.conftest import data

FINANCE = "/api/v1/finance-data"
LEMON = FINANCE + "/lemon"


def test_finance_denies_simulated_production_sync(monkeypatch):
    monkeypatch.setattr("app.core.integration_config.refresh", lambda: None)
    monkeypatch.setattr(settings, "environment", "prod")
    monkeypatch.setattr(settings, "data_source_mode", "mock")
    monkeypatch.setattr(settings, "data_source_overrides", "")
    from app.integration.lemoncloud import get_lemoncloud
    from app.core.response import BizError

    assert connection_status()["available"] is False
    with pytest.raises(BizError) as error:
        get_lemoncloud(None)
    assert error.value.code == 50301


def test_failed_sync_reports_failure_and_retains_vouchers(client, login, db, monkeypatch):
    period = "2026-10"
    headers = login("chenjing")

    def fail(_db):
        raise RuntimeError("PRIVATE_UPSTREAM_DETAILS")

    monkeypatch.setattr(lemoncloud_service, "get_lemoncloud", fail)
    before = db.scalar(select(func.count()).select_from(FinVoucher))
    response = client.post(LEMON + "/sync", headers=headers, json={"period": period})
    payload = response.json()
    assert response.status_code == 502 and "同步失败" in payload["message"]
    assert "PRIVATE_UPSTREAM_DETAILS" not in response.text
    batch = db.get(SyncLemonBatch, payload["data"]["batch_id"])
    assert batch.reconcile_status == "error" and batch.errors
    assert db.scalar(select(func.count()).select_from(FinVoucher)) == before
    retry = client.post(f"{LEMON}/batches/{batch.id}/reconcile", headers=headers)
    assert retry.status_code == 409
    db.refresh(batch)
    assert batch.reconcile_status == "error"


def test_wrong_period_file_is_retained_without_changing_ledger(client, login, db):
    from scripts.make_samples_finance import build_lemon_sample

    before = db.scalar(select(func.count()).select_from(FinVoucher))
    response = client.post(LEMON + "/upload", headers=login("chenjing"),
                           files={"file": ("wrong-period.xlsx", build_lemon_sample(db, "2026-09"))},
                           data={"period": "2026-10"})
    batch = data(response)
    assert batch["reconcile_status"] == "error"
    assert any("文件期间 2026-09 与所选期间 2026-10 不一致" in error["message"] for error in batch["errors"])
    assert db.scalar(select(func.count()).select_from(FinVoucher)) == before


def test_empty_history_never_appears_reconciled(db):
    batch = SyncLemonBatch(batch_no="TEST-AUDIT-EMPTY", channel="api", period="2026-12",
                           reconcile_status="pass", voucher_count=0)
    db.add(batch)
    db.flush()
    assert lemoncloud_service.batch_row(db, batch)["reconcile_status"] == "empty"


@pytest.mark.parametrize(("status", "body"), [
    (403, {"code": 0, "data": {"list": []}}),
    (200, {"code": 0, "data": {"unexpected": []}}),
    (200, {"code": 0, "data": {"total": 5, "list": []}}),
    (200, {"code": 1, "message": "PRIVATE_UPSTREAM_DETAILS"}),
])
def test_live_gateway_errors_do_not_become_empty_success(monkeypatch, status, body):
    monkeypatch.setattr(settings, "lemoncloud_app_id", "test")
    monkeypatch.setattr(settings, "lemoncloud_app_secret", "test")
    monkeypatch.setattr(settings, "lemoncloud_api_base", "https://lemoncloud.invalid")
    monkeypatch.setattr(LiveLemonCloud, "_get_token", lambda self: "test")
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body))) as http:
        provider = LiveLemonCloud(client=http)
        with pytest.raises(LemonCloudApiError) as error:
            provider.fetch_subject_balances("2026-12")
        assert "PRIVATE_UPSTREAM_DETAILS" not in str(error.value)


def test_live_gateway_multi_page_when_total_absent(monkeypatch):
    monkeypatch.setattr("app.integration.lemoncloud.live.PAGE_SIZE", 2)
    monkeypatch.setattr(settings, "lemoncloud_app_id", "test")
    monkeypatch.setattr(settings, "lemoncloud_app_secret", "test")
    monkeypatch.setattr(settings, "lemoncloud_api_base", "https://lemoncloud.invalid")
    monkeypatch.setattr(LiveLemonCloud, "_get_token", lambda self: "test")
    import json

    def respond(request):
        rows = {"1": ["1001", "1002"], "2": ["1003"]}
        page = str(json.loads(request.content)["page"])
        return httpx.Response(200, json={"code": 0, "data": {"list": [{"subject_code": code} for code in rows[page]]}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        rows = LiveLemonCloud(client=http).fetch_subject_balances("2026-12")
    assert [row.subject_code for row in rows] == ["1001", "1002", "1003"]


def test_job_logs_skip_when_prod_finance_connector_unavailable(db, monkeypatch):
    from app.jobs.registry import run_job

    monkeypatch.setattr("app.core.integration_config.refresh", lambda: None)
    monkeypatch.setattr(settings, "environment", "prod")
    monkeypatch.setattr(settings, "data_source_mode", "mock")
    monkeypatch.setattr(settings, "data_source_overrides", "")
    before = db.scalar(select(func.count()).select_from(SyncLemonBatch))
    entry = run_job("lemoncloud_sync", trigger="manual", force=True, db=db)
    assert entry.status == "skipped" and entry.rows_affected == 0
    assert db.scalar(select(func.count()).select_from(SyncLemonBatch)) == before


def test_unanswered_hr_question_does_not_promise_a_ticket(client, login):
    result = data(client.post("/api/v1/hr/qa", headers=login("chenjing"), json={"question": "左右旋转职级积分从哪里找"}))
    assert "联系公司人事同事" in result["answer"]
    assert "已为你记录" not in result["answer"]
