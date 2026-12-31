"""业绩统计（FR-05-07）与项目整体运营看板。菜单 performance。"""
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip, require_menu
from app.core.response import bad_request, forbidden, ok
from app.core.storage import file_brief
from app.core.timeutil import today, week_no
from app.models import RptReport, SysFile
from app.services import performance_service as svc
from app.services.business_record_access import PERFORMANCE_SNAPSHOTS

router = APIRouter(prefix="/performance", tags=["performance"])
Menu = Depends(require_menu("performance"))
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _period(period: str | None) -> str | None:
    if period and not re.fullmatch(r"20[0-9]{2}-(?:0[1-9]|1[0-2])", period):
        raise bad_request("period 格式应为 yyyy-MM")
    return period or None


@router.get("/overview")
def overview(period: str | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    return ok(svc.overview(db, _period(period), principal=p))


@router.get("/owners")
def owners(period: str | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    return ok(svc.by_owner(db, _period(period), principal=p))


@router.get("/trend")
def trend(period: str | None = None, months: int = 12, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    return ok(svc.trend(db, _period(period), max(1, min(months, 36)), principal=p))


@router.get("/board")
def board(business_line: str = "", p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    return ok(svc.board(db, business_line, principal=p))


def _xlsx(data: bytes, name: str) -> Response:
    return Response(data, media_type=XLSX, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@router.get("/export")
def export(request: Request, period: str | None = None, p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    data, m = svc.performance_xlsx(db, _period(period), principal=p)
    log_op(db, p.id, "performance.export", "report", m["period"], ip=client_ip(request))
    db.commit()
    return _xlsx(data, f"业绩统计_{m['period']}.xlsx")


@router.get("/board/export")
def board_export(request: Request, business_line: str = "", p: Principal = Menu, db: Session = Depends(get_db)):
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    data, _ = svc.board_xlsx(db, business_line=business_line, principal=p)
    log_op(db, p.id, "operation_board.export", "report", str(today()), ip=client_ip(request))
    db.commit()
    return _xlsx(data, f"项目运营看板_{today():%Y%m%d}.xlsx")


@router.get("/reports")
def reports(p: Principal = Menu, db: Session = Depends(get_db)):
    """业绩/运营看板历史快照（定时任务生成）。"""
    if not p.can_view_all_business:
        return ok([])
    rows = db.scalars(select(RptReport).where(RptReport.report_type.in_(PERFORMANCE_SNAPSHOTS))
                      .order_by(RptReport.created_at.desc()).limit(30)).all()
    files = {f.id: f for f in db.scalars(select(SysFile).where(SysFile.id.in_([i for r in rows for i in r.file_ids])))}
    return ok([{"id": r.id, "report_type": r.report_type, "period": r.period, "title": r.title, "version": r.version,
                "trigger": r.trigger, "metrics": r.metrics, "created_at": r.created_at,
                "files": [file_brief(files.get(i)) for i in r.file_ids if files.get(i)]} for r in rows])


@router.post("/reports/generate")
def generate(kind: str = "performance_monthly", period: str | None = None, p: Principal = Menu,
             db: Session = Depends(get_db)):
    if not p.can_view_all_business:
        raise forbidden("公司业绩快照需要全部负责人权限，可直接导出本人范围内的业绩")
    if kind not in PERFORMANCE_SNAPSHOTS:
        raise bad_request("kind 仅支持 performance_monthly / operation_board")
    from app.services import business_workbook
    business_workbook.active_source(db, p, "performance")
    period = _period(period) or (f"{today():%Y-%m}" if kind == "performance_monthly" else week_no(today()))
    rpt, f = svc.generate_report(db, kind, period, trigger="manual", user_id=p.id, notify=False)
    db.commit()
    return ok({"id": rpt.id, "title": rpt.title, "version": rpt.version, "file": file_brief(f)})
