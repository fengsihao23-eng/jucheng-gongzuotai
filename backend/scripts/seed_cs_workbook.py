"""客服部工作模块演示种子：``seed(db, ctx=None)``。

- 写入咨询记录在线表格的固定链接配置（``cs_consult_source``）；
- 按年份生成日常咨询记录演示数据（当年分布到各月，另含少量往年记录），
  覆盖渠道构成、所属项目、负责人、进度情况的各种取值；
- 生成几条校付通咨询演示数据（正式数据由共享 Excel 同步写入，演示数据仅用于空库展示）；
- 不修改任何既有数据，不写在线表格；正式环境不运行（与 ``seed_arrears`` 相同，
  不加入 ``scripts/seed.py`` 的 DOMAINS）。

运行方式（在 backend 目录）：
    .venv/Scripts/python.exe -c "from app.core.db import SessionLocal; from scripts.seed_cs_workbook import seed; \
db = SessionLocal(); seed(db); db.close()"
"""
from __future__ import annotations

import random
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.timeutil import TZ, today
from app.models import CsConsultRecord, CsConsultSource, CsXftConsult
from app.services.cs_consult_source import SOURCE_KEY, channel_prefix, default_config

OWNERS = ("王婷", "翁金燕", "李敏")
SOURCES = ("企业微信-智威清阳校园电话卡", "企业微信-智慧校园技术群", "微信群聊-家长群", "电话-回访", "渠道商-某某公司")
PROJECTS = ("智慧校园", "综合安防", "素质教育考评", "")
PROBLEMS = ("信息咨询", "信息绑定", "故障报修", "投诉建议")
PROGRESS = ("已解决", "已解决", "已解决", "处理中", "")


def seed(db: Session, ctx=None) -> None:
    now = today()
    year = now.year
    rnd = random.Random(20261207)
    # 数据来源配置（与 PRD 5.2 的固定链接一致）
    if db.scalar(select(CsConsultSource).where(CsConsultSource.source_key == SOURCE_KEY)) is None:
        db.add(CsConsultSource(source_key=SOURCE_KEY, config=default_config(), summary={}))
    db.execute(delete(CsConsultRecord).where(CsConsultRecord.year.in_((year, year - 1))))
    db.execute(delete(CsXftConsult))
    # 日常咨询记录：当年 1 月至当月，每月若干条；另含少量往年记录
    row_no = 2
    for month in range(1, now.month + 1):
        for _ in range(rnd.randint(8, 14)):
            source = rnd.choice(SOURCES)
            progress = rnd.choice(PROGRESS)
            db.add(CsConsultRecord(
                year=year, customer_name=f"客户{row_no:03d}", source_text=source,
                source_prefix=channel_prefix(source), project_name=rnd.choice(PROJECTS),
                problem_type=rnd.choice(PROBLEMS),
                filled_at=datetime(year, month, rnd.randint(1, 28), rnd.randint(8, 18), tzinfo=TZ),
                description="演示数据：删除亲情电话 / 修改套餐 / 绑定失败等咨询内容。",
                owner_name=rnd.choice(OWNERS), progress=progress, resolved=progress == "已解决",
                sheet_name=f"{year}年", source_row=row_no))
            row_no += 1
    for month in (3, 6, 9):  # 往年少量记录，验证「累计咨询数量」包含往年数据
        db.add(CsConsultRecord(
            year=year - 1, customer_name=f"往年客户{month:02d}", source_text=SOURCES[month % len(SOURCES)],
            source_prefix=channel_prefix(SOURCES[month % len(SOURCES)]), project_name="智慧校园",
            problem_type="信息咨询", filled_at=datetime(year - 1, month, 15, 10, tzinfo=TZ),
            description="演示数据：往年咨询记录（同步只读当年工作表，此数据为跨年保留）。"[:200],
            owner_name=OWNERS[month % len(OWNERS)], progress="已解决", resolved=True,
            sheet_name=f"{year - 1}年", source_row=month))
    db.add(CsConsultRecord(  # 一条填写时间无法识别的记录：只计入累计，不计入按时间的统计
        year=year, customer_name="客户000", source_text=SOURCES[0], source_prefix=channel_prefix(SOURCES[0]),
        problem_type="信息咨询", filled_at=None, filled_raw="上周三",
        description="演示数据：填写时间无法识别（原文「上周三」）。", owner_name=OWNERS[0],
        progress="处理中", resolved=False, sheet_name=f"{year}年", source_row=1))
    # 校付通演示数据（正式数据以共享 Excel 同步为准，首次同步会整体替换当年演示数据）
    for i in range(1, 7):
        resolved = i % 3 != 0
        db.add(CsXftConsult(
            year=now.year,
            complaint_type=rnd.choice(("投诉", "咨询", "申诉")), customer_account=f"138{i:08d}",
            order_amount=rnd.choice((29.9, 59.0, 118.5, 200)), problem_type=rnd.choice(PROBLEMS),
            description="演示数据：校付通订单咨询/投诉内容。", contact=f"13{i:09d}"[:11].ljust(11, "8"),
            complaint_count=rnd.randint(1, 3), escalated="否" if resolved else "是",
            created_on=datetime(now.year, max(1, now.month - (i % 2)), rnd.randint(1, 28), tzinfo=TZ),
            handled_on=datetime(now.year, max(1, now.month - (i % 2)), rnd.randint(1, 28), tzinfo=TZ),
            channel=rnd.choice(("企业微信", "电话", "公众号")), status="已解决" if resolved else "处理中",
            resolved=resolved, sheet_name=f"{now.year}年", source_row=i))
    db.commit()
