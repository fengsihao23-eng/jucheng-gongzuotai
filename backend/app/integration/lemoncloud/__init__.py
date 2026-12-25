from urllib.parse import urlsplit

from app.core.config import settings
from app.core.response import BizError
from app.integration.lemoncloud.base import LemonCloudProvider


DEFAULT_API_BASE = "https://openapi.ningmengyun.com"


def connection_status() -> dict:
    from app.core.integration_config import refresh

    refresh()
    mode = settings.source_mode("lemoncloud")
    if mode != "live":
        demo = settings.environment != "prod"
        return {"mode": mode, "available": demo, "label": "演示环境" if demo else "API 未接通",
                "message": "演示数据仅写入当前测试环境。" if demo else "生产环境请上传柠檬云导出的凭证文件。"}
    try:
        url = urlsplit(settings.lemoncloud_api_base.strip())
    except ValueError:
        url = urlsplit("")
    if (not settings.lemoncloud_app_id.strip() or not settings.lemoncloud_app_secret.strip()
            or not url.hostname or url.username or url.password or url.query or url.fragment
            or (settings.environment == "prod" and url.scheme != "https")
            or url.hostname.casefold() == urlsplit(DEFAULT_API_BASE).hostname):
        return {"mode": mode, "available": False, "label": "待配置账套接口",
                "message": "需配置已核验的账套读取接口和应用凭证。凭证文件导入可继续使用。"}
    return {"mode": mode, "available": True, "label": "已配置接口",
            "message": "提交同步后校验实际连接与账套数据。"}


def get_lemoncloud(db) -> LemonCloudProvider:
    connection = connection_status()
    if not connection["available"]:
        raise BizError(50301, connection["message"])
    if connection["mode"] == "live":
        from app.integration.lemoncloud.live import LiveLemonCloud
        return LiveLemonCloud(db)
    from app.integration.lemoncloud.mock import MockLemonCloud
    return MockLemonCloud(db)
