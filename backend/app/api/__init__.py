"""v1 路由注册。每个领域一个模块，模块内定义 `router = APIRouter(...)`。"""
import importlib

from fastapi import APIRouter

api_router = APIRouter()

MODULES = [
    # 平台（认证/管理/文件/企微回调/通知/Mock）
    "auth", "admin", "files", "wecom", "notify", "dev", "operation_records", "record_followups", "record_deletions",
    # 企业微信个人连接与个人数据同步（按账号隔离）
    "wecom_personal", "wecom_sync",
    # 企业微信接口中心（官方全量接口目录、凭证与在线调用，仅管理员）
    "wecom_console",
    # 企业微信审批提交（按模板控件发起报销/合同审批）
    "wecom_approval",
    # 企业微信客户联系（只读，供市场部登记商机）
    "wecom_external",
    # 总办 / 台账
    "portal", "board", "contracts", "submissions", "business_workbook",
    # 财务
    "expenses", "flows", "journal", "finance_data", "operating", "reports", "receivables", "collections", "source_checks", "finance_ledgers",
    # 市场 / 项目
    "projects", "market", "operations", "competitor_projects",
    # 营销管控
    "opportunities", "performance", "clean",
    # 人事 / 客服 / 产品 / 知识库
    "hr", "hr_entries", "vehicles", "kb_sharing", "service", "technical_orders", "hikvision_monitor", "tender", "kb",
    # 客服部工作模块（日常咨询 / 校付通 / 客服绩效 / 一键报警欠费催收入口）
    "cs_workbench",
    # 统一资料导入（全员）
    "imports", "organizer", "meetings",
    # MCP 配置
    "mcp_config", "assistant",
    "arrears",
]

for _m in MODULES:
    _mod = importlib.import_module(f"app.api.{_m}")
    api_router.include_router(_mod.router)
    if hasattr(_mod, "account"):
        api_router.include_router(_mod.account)

from app.api.kb_wiki import memory_router as _xiaoju_memory_router, wiki_router as _kb_wiki_router  # noqa: E402
from app.api.xiaoju_personas import personas_router as _xiaoju_personas_router, proactive_router as _xiaoju_proactive_router  # noqa: E402
from app.api.xiaoju_governance import governance_router as _xiaoju_governance_router  # noqa: E402

api_router.include_router(_kb_wiki_router)
api_router.include_router(_xiaoju_memory_router)
api_router.include_router(_xiaoju_personas_router)
api_router.include_router(_xiaoju_proactive_router)
api_router.include_router(_xiaoju_governance_router)
