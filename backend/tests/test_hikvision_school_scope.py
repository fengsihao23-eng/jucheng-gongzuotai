from datetime import timedelta
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook
from sqlalchemy import select

from app.core.response import BizError
from app.core.timeutil import utcnow
from app.models import HikvisionFeed, HikvisionIncident
from app.services import hikvision_monitor as monitor, hikvision_school_scope as scope
from app.services.hikvision_workbook import build_workbook


def ledger():
    book = Workbook()
    sheet = book.active
    sheet.title = "全量"
    sheet.append([None, None, None, "学校名称(全市全量）", None, "中心校", "其他名称", "撤校情况", "结果\n判定",
                  None, "摄像头IP", "录像机IP", "报警盒IP"])
    for i, (name, alias, result) in enumerate((
        ("江城区金龙学校", "", "撤校"),
        ("江城区金龙学校后门", "金龙学校后门", "已安装"),
        ("阳春市第一中学", "", "未安装"),
        ("阳春市第二中学", "", "欠费拆机"),
        ("阳春市第三中学", "", "重复"),
        ("阳春市第四中学", "", None),
    ), 1):
        sheet.append([None, None, None, name, None, "共用中心校", alias, "撤校", result, None,
                      f"192.0.2.{i}", f"192.0.2.{i + 20}", f"192.0.2.{i + 40}"])
    devices = book.create_sheet("摄像头数据")
    devices.append(["监控点名称", "所在区域", "IP地址", None, None, None, None, None, "资源编码"])
    devices.append(["金龙学校后门摄像机", "江城区", "192.0.2.2", None, None, None, None, None, "ok-bridge"])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def item(code, state, name="", ip="", region="", recording=""):
    return {"code": code, "name": name, "ip": ip,
            "region": region or "阳江市教育局一键报警平台/江城区", "online": state, "recording": recording}


def test_only_i_column_allows_school_and_exact_device_matches():
    count, identities = scope.parse_workbook(ledger())
    assert count == 1
    assert scope.allows(identities, "encoder", "unknown", "江城区金龙学校后门录像机", "江城区", "")
    assert scope.allows(identities, "unrecorded", "ok-bridge", "通道 1", "江城区", "--")
    assert scope.allows(identities, "camera", "unknown", "通道 2", "平台/江城区/金龙学校后门", "")
    assert not scope.allows(identities, "camera", "unknown", "江城区金龙学校录像机", "江城区", "")
    assert not scope.allows(identities, "encoder", "ok-bridge", "通道 1", "江城区", "")
    assert not scope.allows(identities, "camera", "unknown", "江城区金龙学校后门分校", "江城区", "")
    assert not scope.allows(identities, "camera", "unknown", "共用中心校", "", "")
    for address in ["", "192.0.2.1", "192.0.2.3", "192.0.2.4", "192.0.2.5", "192.0.2.6", "192.0.2.200"]:
        assert not scope.allows(identities, "camera", "random", "校门口", "江城区", address)
    assert not scope.allows(identities, "camera", "ok-bridge", "通道 1", "江城区", "192.0.2.1")


def test_scope_filters_existing_exports_and_new_uploads(db):
    now = utcnow() + timedelta(seconds=2)
    result = {
        "camera": {"records": [item("scoped-open", "0", ip="192.0.2.2"),
                                item("scoped-closed", "0", ip="192.0.2.1"), item("missing", "0")]},
        "encoder": {"records": [item("scoped-encoder", "0", ip="192.0.2.22"),
                                 item("scoped-not-installed", "0", ip="192.0.2.23")]},
        "unrecorded": {"records": [item("ok-bridge", "1", ip="192.0.2.2", recording="0"),
                                    item("other-unrecorded", "1", ip="192.0.2.3", recording="0")]},
    }
    with pytest.raises(BizError, match="学校台账"):
        monitor.apply_poll(db, result, seen_at=now)
    db.add(HikvisionIncident(kind="camera", asset_code="legacy-closed", name="江城区金龙学校",
                             region="阳江市教育局一键报警平台/江城区", ip="192.0.2.1",
                             found_at=now, last_offline_at=now, initial=True))
    db.flush()
    school_scope, updated = scope.publish(db, ledger(), "学校台账.xlsx", "school-test")
    assert updated and school_scope.installed == 1
    db.flush()
    assert monitor.apply_poll(db, result, seen_at=now, send_notifications=False) == []
    db.flush()
    feeds = monitor.feed_map(db)
    assert (feeds["camera"].total, feeds["camera"].offline, feeds["unrecorded"].total) == (1, 1, 1)
    assert {r.asset_code for r in db.scalars(monitor.visible_incidents()) if r.asset_code.startswith("scoped-")} == {
        "scoped-open", "scoped-encoder"}
    assert db.scalar(select(HikvisionIncident).where(HikvisionIncident.asset_code == "scoped-closed")) is None
    assert db.scalar(select(HikvisionFeed).where(HikvisionFeed.kind == "unrecorded")).records[0]["asset_code"] == "ok-bridge"
    book = load_workbook(BytesIO(build_workbook(db)), read_only=True)
    try:
        codes = {row[5] for row in book["当前离线"].iter_rows(min_row=2, values_only=True)}
        assert not list(book["离线历史"].iter_rows(min_row=2, values_only=True))
        assert {"scoped-open", "scoped-encoder"} <= codes
        assert not {"legacy-closed", "scoped-closed", "scoped-not-installed", "missing"} & codes
        assert [r[2] for r in book["未录制"].iter_rows(min_row=2, values_only=True)] == ["ok-bridge"]
    finally:
        book.close()
