"""一次性导入：本地 Excel 咨询记录 + 校付通演示数据。

- 把「【客服部】客户咨询问题汇总表格.xlsx / 2026年」的 6186 行写入 cs_consult_record；
- 造 36 条校付通咨询演示数据写入 cs_xft_consult；
- 字段派生复用系统现成函数（parse_fill_time / channel_prefix），与页面统计口径一致；
- 仅写本地 dev 库，执行前校验两张目标表必须为空，避免重复导入覆盖。

运行（backend 目录）：
    .venv/Scripts/python.exe -m scripts.import_cs_data_20261209
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.core.timeutil import TZ
from app.models import CsConsultRecord, CsXftConsult
from app.services.cs_consult_source import channel_prefix, parse_fill_time

XLSX = Path(r"D:\工作区\Projects\聚成工作台\文件\【客服部】客户咨询问题汇总表格.xlsx")
YEAR = 2026
SHEET = "2026年"


def main() -> None:
    db = SessionLocal()
    try:
        n1 = int(db.scalar(select(func.count()).select_from(CsConsultRecord)) or 0)
        n2 = int(db.scalar(select(func.count()).select_from(CsXftConsult)) or 0)
        if n1 or n2:
            raise SystemExit(
                f"目标表非空，已中止以防覆盖：cs_consult_record={n1}, cs_xft_consult={n2}"
            )

        wb = load_workbook(XLSX, read_only=True, data_only=True)
        ws = wb[SHEET]
        count = 0
        skipped = 0
        unparsed_time = 0
        for row_no, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            values = list(row[:8]) + [None] * (8 - len(row[:8]))
            if all(v in (None, "") for v in values):
                skipped += 1
                continue
            customer_name, source_text, project_name, problem_type, filled_raw, description, owner_name, progress = values[:8]
            filled_at, filled_raw_out = parse_fill_time(filled_raw, YEAR)
            if filled_at is None and filled_raw not in (None, ""):
                unparsed_time += 1
            source = "" if source_text is None else str(source_text).strip()
            prog = "" if progress is None else str(progress).strip()
            db.add(CsConsultRecord(
                year=YEAR,
                customer_name=str(customer_name or "")[:100],
                source_text=source[:200],
                source_prefix=channel_prefix(source)[:60],
                project_name=str(project_name or "")[:100],
                problem_type=str(problem_type or "")[:60],
                filled_at=filled_at,
                filled_raw=filled_raw_out,
                description=str(description or ""),
                owner_name=str(owner_name or "")[:60],
                progress=prog[:30],
                resolved=(prog == "已解决"),
                sheet_name=SHEET,
                source_row=row_no,
            ))
            count += 1
        wb.close()
        db.commit()
        print(f"cs_consult_record 写入 {count} 行（跳过空行 {skipped}，时间未识别 {unparsed_time}）")

        rnd = random.Random(20261209)
        xft_count = 0
        for month in range(1, 13):
            for _ in range(3):
                resolved = rnd.random() < 0.7
                created = datetime(
                    YEAR, month, rnd.randint(1, 28), rnd.randint(8, 19), rnd.randint(0, 59), tzinfo=TZ
                )
                handled = created + timedelta(days=rnd.randint(0, 3)) if resolved else None
                db.add(CsXftConsult(
                    complaint_type=rnd.choice(("投诉", "咨询", "申诉")),
                    customer_account=f"138{rnd.randint(10000000, 99999999)}",
                    order_amount=Decimal(str(rnd.choice((9.9, 29.9, 59.0, 118.5, 200.0, 399.0)))),
                    problem_type=rnd.choice(("支付失败", "退款咨询", "订单查询", "账户问题", "发票问题")),
                    description="演示数据：校付通订单支付/退款/查询类咨询。",
                    contact=f"13{rnd.randint(100000000, 999999999)}"[:11],
                    complaint_count=rnd.randint(1, 3),
                    escalated="否" if resolved else "是",
                    created_on=created,
                    handled_on=handled,
                    channel=rnd.choice(("企业微信", "电话", "公众号", "微信群聊")),
                    status="已解决" if resolved else "处理中",
                    resolved=resolved,
                ))
                xft_count += 1
        db.commit()
        print(f"cs_xft_consult 写入 {xft_count} 行")
    finally:
        db.close()


if __name__ == "__main__":
    main()
