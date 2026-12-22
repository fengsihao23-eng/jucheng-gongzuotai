"""Periodically refresh confirmed source links after ordinary module synchronizations."""
from app.jobs.registry import job
from app.services.organizer import engine


@job("organize_history", "小聚整理历史业务关联", {"minute": "12,42"}, "每小时第 12、42 分钟")
def organize_history(db, params):
    result = engine.organize(db, dry_run=bool(params.get("dry_run")))
    return {"rows": result["linked"],
            "message": f"检查 {len(result['by_module'])} 个模块，本次匹配 {result['linked']} 项，已保留 {result['unchanged']} 项"}
