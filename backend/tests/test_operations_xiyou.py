from datetime import date, datetime
from decimal import Decimal
from io import BytesIO

from openpyxl import Workbook
from pytest import raises
from sqlalchemy import delete, select

from app.core.response import BizError
from app.models import LogOperation, OpsDailyReceipt, OpsMember, OpsProject, SysDict, SysUser
from app.services import operations_xiyou as xiyou
from tests.conftest import data


def order_file(rows):
    workbook = Workbook()
    workbook.active.title = "线上订单"
    workbook.active.append(["订单编号", "交易金额", "商品名称", "状态", "付款时间"])
    for row in rows:
        workbook.active.append(row)
    output = BytesIO()
    workbook.save(output)
    return {"file": ("线上订单.xlsx", output.getvalue())}


def receipt(project, source, day, amount):
    return OpsDailyReceipt(project_id=project.id, received_on=day, amount=Decimal(amount),
                           source=source, sheet_id="test-" + str(project.id), sheet_name="源表", source_row=2,
                           fingerprint=source + str(day), project_label=project.name, memo="")


def test_xiyou_import_updates_daily_totals_and_respects_project_scope(db, client, login):
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    member = db.scalar(select(SysUser).where(SysUser.wecom_userid == "xiekai"))
    english = OpsProject(name="英语听说", owner_id=admin.id)
    other = OpsProject(name="西柚测试的其他项目", owner_id=admin.id)
    db.add_all((english, other))
    db.flush()
    project_ids = (english.id, other.id)
    db.add_all((
        OpsMember(project_id=english.id, user_id=member.id, role="member"),
        receipt(english, "bank", date(2026, 9, 10), "200"),
        receipt(english, "qr", date(2026, 10, 1), "500"),
        receipt(other, "qr", date(2026, 9, 10), "300"),
    ))
    db.commit()
    path = f"/api/v1/operations/{english.id}/income"
    upload = path + "/xiyou-orders"
    daily = path + "/daily-receipts"
    other_income = f"/api/v1/operations/{other.id}/income"
    headers = login("admin")

    def preview(files):
        return client.post(upload + "/preview", headers=headers, files=files)

    def confirm(files, report):
        return client.post(upload + "/confirm", headers=headers, files=files,
                           data={"expected_preview": report["preview_token"]})

    def report():
        return data(client.get(daily + "?month=2026-09&day=2026-09-10", headers=headers))

    try:
        rows = [
            ("00123", 98.60, "听说训练", "已付款", datetime(2026, 9, 10, 13, 30)),
            ("other-456", "20.10", "学习卡", "已付款", "2026-09-08 18:22:00"),
            ("pending", "", "", "未付款", None),
        ]
        files = order_file([*rows, rows[0]])
        assert client.post(upload + "/preview", files=files).status_code == 401
        assert client.post(upload + "/preview", headers=login("xiekai"), files=files).status_code == 403
        assert client.post(other_income + "/xiyou-orders/preview", headers=headers, files=files).status_code == 403
        before = report()
        assert before["months"] == ["2026-09"]
        assert before["totals"] == {"bank": "200.00", "xiyou": "0.00", "total": "200.00"}

        initial = data(preview(files))
        assert initial["paid_count"] == 2 and initial["paid_amount"] == "118.70"
        assert initial["excluded_count"] == 1 and initial["added"] == 2
        assert report()["source"]["xiyou_import"]["uploaded_at"] is None
        assert data(confirm(files, initial))["added"] == 2
        assert data(confirm(files, initial))["added"] == 0

        result = report()
        assert result["secondary_source"] == "xiyou"
        assert result["totals"] == {"bank": "200.00", "xiyou": "118.70", "total": "318.70"}
        assert result["count"] == 3
        assert [doc["kind"] for doc in result["source"]["documents"]] == ["bank", "xiyou"]
        assert result["source"]["xiyou_import"]["filename"] == "线上订单.xlsx"
        assert {row["source"] for row in result["details"]["items"]} == {"bank", "xiyou"}
        detail = next(row for row in result["details"]["items"] if row["source"] == "xiyou")
        assert (detail["amount"], detail["row"], detail["sheet"]) == ("98.60", 2, "线上订单.xlsx / 线上订单")
        other_result = data(client.get(other_income + "/daily-receipts", headers=headers))
        assert other_result["totals"] == {"bank": "0.00", "qr": "300.00", "total": "300.00"}
        assert "xiyou_import" not in other_result["source"]

        newer = order_file([("00123", 105, "听说训练", "已付款", "2026-09-10"),
                            ("added", 25, "", "已付款", "2026-08-30")])
        review = data(preview(newer))
        assert (review["added"], review["updated"], review["net_amount"]) == (1, 1, "31.40")
        assert confirm(newer, initial).status_code == 409
        assert data(confirm(newer, review))["updated"] == 1
        assert report()["totals"]["xiyou"] == "125.10"
        assert report()["months"] == ["2026-09", "2026-08"]

        refunded = order_file([("00123", "", "", "已退款", None)])
        review = data(preview(refunded))
        assert (review["removed"], review["net_amount"]) == (1, "-105.00")
        assert data(confirm(refunded, review))["removed"] == 1
        assert report()["totals"]["xiyou"] == "20.10"
    finally:
        db.execute(delete(LogOperation).where(LogOperation.action == "operations.daily_income.xiyou_import",
                                              LogOperation.target_id == str(english.id)))
        db.execute(delete(SysDict).where(SysDict.dict_type == xiyou.IMPORTS, SysDict.dict_key == str(english.id)))
        db.execute(delete(OpsDailyReceipt).where(OpsDailyReceipt.project_id.in_(project_ids)))
        db.execute(delete(OpsMember).where(OpsMember.project_id.in_(project_ids)))
        db.execute(delete(OpsProject).where(OpsProject.id.in_(project_ids)))
        db.commit()


def test_xiyou_rejects_invalid_workbooks_without_hiding_the_row():
    paid = ("a", "28.00", "", "已付款", "2026-09-12 09:11:00")
    _, conflicting = order_file([paid, ("a", 30, "", "已付款", "2026-09-12")])["file"]
    with raises(BizError, match="第 2 行和第 3 行"):
        xiyou.parse(conflicting, "订单.xlsx")
    _, invalid = order_file([("a", 30, "", "已付款", "2026-02-30")])["file"]
    with raises(BizError, match="第 2 行"):
        xiyou.parse(invalid, "订单.xlsx")
    with raises(BizError, match="无法读取订单工作簿"):
        xiyou.parse(b"not an Excel workbook", "订单.xls")
