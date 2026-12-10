"""客服部工作模块定时同步：每 2 小时运行一次，任务分钟数与现有任务错开。

- 第 52 分钟：客服咨询记录同步（在线表格，8 列）；
- 第 57 分钟：校付通咨询同步（共享 Excel，一年一个工作表，12 列）。

系统管理员可以在系统管理页面对任务点「手动运行」，效果与定时运行相同；
因此本期不需要在页面上另做「手动刷新」按钮（技术方案 5.5）。
"""
from sqlalchemy.orm import Session

from app.jobs.registry import data_sync_job
from app.services import cs_consult_source, cs_xft_source


@data_sync_job("cs_consult_sync", "客服咨询记录同步", 52)
def sync_consult(db: Session, params: dict) -> dict:
    result = cs_consult_source.refresh(db)
    return {"rows": int(result.get("rows") or 0), "message": result.get("message") or "客服咨询记录已更新"}


@data_sync_job("cs_xft_sync", "校付通咨询同步", 57)
def sync_xft(db: Session, params: dict) -> dict:
    result = cs_xft_source.refresh(db)
    return {"rows": int(result.get("rows") or 0), "message": result.get("message") or "校付通咨询已更新"}
