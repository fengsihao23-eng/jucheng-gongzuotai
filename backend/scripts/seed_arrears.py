"""欠款维护演示种子：``seed(db, ctx=None)``。

- 120 条欠费明细（电信 78 / 移动 42），覆盖 6 区域 / 5 分组 / 5 状态 /
  账期 2025-01~2026-09 / 欠费天数 15~720，含少量 ``amount=0`` 零值态。
- 若干催收任务：两个 op 共用同一份企微文件（演示多任务共用同一 ``source_key``）。
- 不迁移 / 不关联 / 不改写既有 ``arrears`` 维护记录；不改 ``scripts/seed.py`` 的 DOMAINS。
"""
from __future__ import annotations

from decimal import Decimal
import random

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ArrearsLedger, ArrearsTask
from app.services import arrears_tasks as tasks_svc

REGIONS: tuple[str, ...] = ("广州", "深圳", "东莞", "佛山", "惠州", "中山")
GROUPS: tuple[str, ...] = ("一组", "二组", "三组", "四组", "五组")
STATUSES: tuple[str, ...] = ("逾期", "催收中", "已承诺", "已补缴", "已撤校")
SCHOOL_KINDS: tuple[str, ...] = ("第一中学", "实验中学", "职业技术学院", "附属小学", "外国语学校")
TELECOM_ROWS = 78
MOBILE_ROWS = 42
# 合法格式占位（wedrive:<file_id>），不代表任何本地模板路径，也不写进前端。
DEMO_SOURCE_URL = "wedrive:arrears_shared_demo_2026"

DEMO_TASKS: dict[str, tuple[tuple[str, str], ...]] = {
    "telecom": (
        ("电信催收一组", "自定义备注：重点跟进"),
        ("电信催收二组", "自定义备注：本周复核"),
        ("电信电话沟通", "自定义备注：随时更新"),
    ),
    "mobile": (
        ("移动催收一组", "自定义备注：区域联动"),
        ("移动催收二组", "自定义备注：按需填写"),
    ),
}


def _periods() -> list[str]:
    """账期 2025-01 ~ 2026-09，按自然月顺序生成（不使用当前系统日期）。"""
    result: list[str] = []
    for year, start, end in ((2025, 1, 12), (2026, 1, 9)):
        for month in range(start, end + 1):
            result.append(f"{year}-{month:02d}")
    return result


def seed(db: Session, ctx=None) -> None:
    """写入演示数据并提交；重复调用幂等（已有明细则直接返回）。"""
    if int(db.scalar(select(func.count(ArrearsLedger.id))) or 0) > 0:
        return
    rnd = random.Random(20261202)
    periods = _periods()

    rows: list[ArrearsLedger] = []
    demo_period = "20261127"
    for operator, count in (("telecom", TELECOM_ROWS), ("mobile", MOBILE_ROWS)):
        group_label = "电信总体" if operator == "telecom" else "移动总体"
        for index in range(count):
            region = REGIONS[index % len(REGIONS)]
            group = GROUPS[(index // len(REGIONS)) % len(GROUPS)]
            period = periods[index % len(periods)]
            school = f"{region}第{(index % 9) + 1}{SCHOOL_KINDS[index % len(SCHOOL_KINDS)]}"
            amount = Decimal("0") if index % 17 == 0 else Decimal(rnd.randint(1200, 986000))
            # 改动前「欠费维护」列表 17 列的原始值（演示占位；正式数据由微盘目录刷新整份覆盖）
            values = {
                "school_name": school,
                "area": region,
                "group": group_label,
                "amount": str(amount),
                "arrears_months": rnd.randint(0, 39),
                "billing_count": rnd.randint(0, 30),
                "billing_start": period,
                "writeoff_month": period,
                "monthly_due": rnd.randint(0, 4200),
                "due_months": rnd.randint(0, 52),
                "writeoff_amount": rnd.randint(0, 200000),
                "waived_amount": 0,
                "cumulative_amount": rnd.randint(0, 200000),
                "paid_months": rnd.randint(0, 77),
                "unwritten_paid": 0,
                "central_school": school,
                "sequence": index + 1,
            }
            rows.append(ArrearsLedger(
                operator=operator,
                school=school,
                region=region,
                group_name=group_label,
                project_or_contract="",
                amount=amount,
                bill_period=period,
                overdue_days=int(values["sequence"]),
                status="已安装",
                values=values,
                source_period=demo_period,
            ))
    db.add_all(rows)
    db.flush()

    # 多个任务共用同一文件 → 同一 source_key → 复用同一 ContractWorkbook 行。
    tasks_svc.ensure_source(db, DEMO_SOURCE_URL, "欠款催收共享表")
    key = tasks_svc.source_key_for(DEMO_SOURCE_URL)
    for operator, entries in DEMO_TASKS.items():
        for order, (title, subtitle) in enumerate(entries, start=1):
            db.add(ArrearsTask(title=title, subtitle=subtitle, operator=operator,
                               source_url=DEMO_SOURCE_URL, source_key=key, sort_order=order))
    db.commit()
