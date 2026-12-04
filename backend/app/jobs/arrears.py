"""欠款维护·欠费概况数据源定时任务：每天 08:30 检查微盘目录最新一期并整份覆盖只读快照。

与催收任务的 1 分钟快照刷新链路完全独立；手动刷新走 POST /arrears/ledger/refresh。
"""
from app.core.timeutil import today
from app.jobs.registry import job
from app.services import arrears_ledger_source as source_svc


@job("arrears_ledger_daily_sync", "欠费概况目录每日同步", {"hour": 8, "minute": 30},
     "每天 08:30 检查企业微盘目录的最新一期 Excel 并刷新欠费台账",
     idempotency=lambda params: f"arrears_ledger_daily_sync:{today()}")
def arrears_ledger_daily_sync(db, params):
    current = source_svc.status(db)
    if not current["configured"] or not current["enabled"]:
        return {"rows": 0, "message": "欠费概况目录未配置或已停用，跳过"}
    result = source_svc.refresh(db, force=False)
    if result.get("skipped"):
        return {"rows": 0, "message": result.get("reason") or "已是最新一期，跳过"}
    return {"rows": int(result.get("rows") or 0),
            "message": f"已刷新期次 {result.get('period') or ''}（{result.get('file_name') or ''}）"}
