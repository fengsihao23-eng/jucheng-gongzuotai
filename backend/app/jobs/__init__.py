"""导入各领域任务模块以完成注册。新增领域任务：新建 app/jobs/<domain>.py 并加入 DOMAIN_MODULES。"""
import importlib

DOMAIN_MODULES = ["organizer", "core", "finance_ops", "reports", "exec", "market", "hr", "knowledge", "marketing", "receivables",
                  "contracts", "operations", "submissions", "workbench", "wecom_sync", "arrears", "cs_workbench", "hikvision",
                  "xiaoju_proactive", "gpcg"]


def load_all() -> None:
    for m in DOMAIN_MODULES:
        importlib.import_module(f"app.jobs.{m}")
