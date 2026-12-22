"""将可见合同的月内跟进事件附到回款汇报页，与月度预估计划独立。"""
from collections import defaultdict
from datetime import datetime, time, timedelta

from sqlalchemy import select

from app.core.response import conflict
from app.core.timeutil import TZ, month_range
from app.models import WorkbookCollectionProgress as Progress, WorkbookCollectionRequest as Request
from app.services import business_workbook as source, collection_followups as followups


def attach(db, p, report, period):
    rows = report["items"]
    if not rows:
        return
    wb = source.active_source(db, p, "collections")
    if wb is None or wb.revision != report["facts"]["revision"]:
        raise conflict("回款记录已更新，请重新读取明细")
    # 只使用本页已经按负责人过滤的合同，不按名称模糊匹配其它合同。
    sheets = {sheet.id: sheet for sheet in source.collection_sheets(wb)}
    targets = defaultdict(list)
    for item in rows:
        sheet = sheets[item["sheet_id"]]
        item["period_activity"] = []
        for key in followups._keys(sheet.rows[item["row"]].get("record")):
            targets[(sheet.id, key)].append(item)
    if not targets:
        return
    first, last = month_range(period)
    start = datetime.combine(first, time.min, TZ)
    stop = datetime.combine(last + timedelta(days=1), time.min, TZ)
    indexed = defaultdict(list)
    requests = list(db.scalars(select(Request).where(Request.workbook_id == wb.id, Request.cancelled_at.is_(None),
                    Request.row_key.in_({k for _, k in targets}))))
    by_id = {r.id: r for r in requests if (r.sheet_id, r.row_key) in targets}
    if not by_id:
        return
    progress_ids = set()
    for row in db.scalars(select(Progress).where(Progress.request_id.in_(by_id),
            Progress.created_at >= start, Progress.created_at < stop).order_by(Progress.created_at, Progress.id)):
        req = by_id[row.request_id]
        progress_ids.add(row.request_id)
        stage = followups.STAGES.get(row.stage, "进展")
        indexed[(req.sheet_id, req.row_key)].append((row.created_at, f"{stage} · {row.content}"))
    for req in by_id.values():
        key = (req.sheet_id, req.row_key)
        if start <= req.created_at < stop and req.content != followups.SELF_TRACK_MARKER:
            indexed[key].append((req.created_at, f"要求 · {req.content}"))
        if req.id not in progress_ids and req.reply and req.replied_at and start <= req.replied_at < stop:
            indexed[key].append((req.replied_at, f"回复 · {req.reply}"))
    for key, records in indexed.items():
        for item in targets[key]:
            item["period_activity"].extend(f"{at.astimezone(TZ):%m-%d} {value}" for at, value in sorted(records))
