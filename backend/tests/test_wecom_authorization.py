"""全局企微授权来源只读服务测试（独立库 TEST_DB=jucheng_test_wecom_authorization）。

断言均为相对增量 / 针对本测试新建数据，不依赖执行顺序。
"""
import pytest
from sqlalchemy import delete, select

from app.models import ContractWorkbook, SysDict
from app.services import business_workbook, dict_service
from app.services import wecom_authorization as svc

READER_ID = 880001
BINDING_ID = "a" * 32


@pytest.fixture(autouse=True)
def restore_primary(db):
    previous = dict_service.get(db, business_workbook.CONFIG, "primary")
    yield
    db.rollback()
    db.execute(delete(ContractWorkbook).where(ContractWorkbook.source_key.like("qa-global-binding-%")))
    if previous is not None:
        dict_service.put(db, business_workbook.CONFIG, "primary", previous)
    else:
        db.execute(delete(SysDict).where(SysDict.dict_type == business_workbook.CONFIG, SysDict.dict_key == "primary"))
    db.commit()


def _install_global(db, source_key, *, required=False, sheets=None):
    """建/复用一条全局来源行并把 primary 指向它（每个测试自带唯一 key）。"""
    wb = db.scalar(select(ContractWorkbook).where(ContractWorkbook.source_key == source_key))
    if wb is None:
        wb = ContractWorkbook(source_key=source_key, config={}, sheets=[], summary={})
        db.add(wb)
    wb.config = {"title": "全局来源", "enabled": True,
                 "reader_id": READER_ID, "binding_id": BINDING_ID}
    wb.sheets = [] if sheets is None else sheets
    wb.summary = {}
    wb.revision = None
    wb.checked_at = None
    wb.synced_at = None
    wb.last_error = None
    wb.authorization_required = required
    wb.authorization_label = "重新授权文档" if required else None
    wb.authorization_url = None
    dict_service.put(db, business_workbook.CONFIG, "primary",
                     {"enabled": True, "source_key": source_key})
    db.commit()
    return wb


def test_global_binding_returns_reader_and_binding(db):
    key = "qa-global-binding-01"
    _install_global(db, key)
    g = svc.global_binding(db)
    assert g["configured"] is True
    assert g["source_key"] == key
    assert g["reader_id"] == READER_ID
    assert g["binding_id"] == BINDING_ID


def test_global_binding_without_primary_is_explicit_empty(db, monkeypatch):
    monkeypatch.setattr(dict_service, "get", lambda *a, **k: None)
    g = svc.global_binding(db)
    assert g["configured"] is False
    assert g["reader_id"] is None and g["binding_id"] is None
    assert g["connection_available"] is False
    assert set(g) == {"configured", "source_key", "reader_id", "binding_id",
                      "connection_available", "authorization_required",
                      "authorization_label", "last_error", "stale"}


def test_global_binding_reads_binding_even_with_empty_sheets(db):
    """sheets=[] 仍能读到 binding，证明没有走 configured_source() 的抛错路径。"""
    key = "qa-global-binding-02"
    _install_global(db, key, sheets=[])
    g = svc.global_binding(db)
    assert g["configured"] is True and g["source_key"] == key
    assert g["reader_id"] == READER_ID and g["binding_id"] == BINDING_ID


def test_global_binding_never_returns_authorization_url(db):
    key = "qa-global-binding-03"
    wb = _install_global(db, key, required=True)
    wb.authorization_url = "https://work.weixin.qq.com/ai/aiHelper/authorizationList?a=1"
    db.commit()
    g = svc.global_binding(db)
    assert "authorization_url" not in g
    assert g["authorization_required"] is True
    assert g["authorization_label"] == "重新授权文档"


def test_global_binding_is_read_only(db):
    key = "qa-global-binding-04"
    _install_global(db, key)

    def snap():
        return (
            sorted((r.id, r.source_key, str(r.config), bool(r.authorization_required))
                   for r in db.scalars(select(ContractWorkbook)).all()),
            sorted((r.id, r.dict_type, r.dict_key, str(r.dict_value))
                   for r in db.scalars(select(SysDict)).all()),
        )

    before = snap()
    result = svc.global_binding(db)
    db.expire_all()
    assert snap() == before
    assert result["configured"] is True


def test_global_binding_mirrors_authorization_required_and_stale(db):
    key = "qa-global-binding-05"
    _install_global(db, key, required=True)
    g = svc.global_binding(db)
    assert g["authorization_required"] is True
    assert g["stale"] is True  # checked_at 为空时只读快照判为过期


def test_global_source_requires_the_configured_binding_version(db, monkeypatch):
    from app.core.response import forbidden
    from app.core.timeutil import utcnow
    from app.services import wecom_cli_service as cli

    row = _install_global(db, "qa-global-binding-verified")
    row.checked_at = utcnow()
    attempts = []

    def owned(uid, version):
        attempts.append((uid, version))
        if version != BINDING_ID:
            raise forbidden("换绑")
        return {"binding_id": version}

    monkeypatch.setattr(cli, "_owned", owned)
    status = svc.global_binding(db)
    assert status["connection_available"] and not status["stale"]
    row.config = {**row.config, "binding_id": "b" * 32}
    stale = svc.global_binding(db)
    assert stale["configured"] and stale["stale"] and not stale["connection_available"]
    assert attempts == [(READER_ID, BINDING_ID), (READER_ID, "b" * 32)]
