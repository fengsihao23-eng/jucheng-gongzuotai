"""从企微「项目工单」的流程节点提取统计所需的字段。"""
from datetime import datetime
import re
import unicodedata

from app.integration.wecom.base import ApprovalDto

TEMPLATE_NAME = "项目工单"
DETAIL_KEY = "technical_order"
ACTIVE_STATUSES = (1, 2)
HANDLING, APPROVAL = 3, 1
HANDLED, AGREED = 14, 2
TRANSFER_ACTIONS = (15, 4)
TYPE_FIELDS = ("工单类型", "工单类别", "工单分类", "服务类型")
PROJECT_CATEGORIES = ("智慧校园", "一键报警", "体育综合", "英语听说", "无人机", "阳光饭堂", "学科运营", "安全管理中心", "其他")
SERVICE_CONTENTS = (
    "售前现场勘查",
    "设备/线路安装、调试、升级",
    "设备/线路拆除、迁移",
    "设备配送、清点",
    "软件安装、升级",
    "日常运维、设备保养",
    "设备故障（售后报修、检修）",
    "技术支撑（技术、培训等支撑）",
    "高级中学售后",
    "一中售后",
    "其他",
)
SUBJECT_TYPES = {
    "故障维修": re.compile(r"故障|维修|报修|修复|排障|掉线|离线|异常|黑屏|无法|损坏"),
    "安装调试": re.compile(r"安装|部署|调试|布线|开通|更换|升级|拆机|迁移"),
    "巡检维护": re.compile(r"巡检|巡查|保养|维护|维保"),
    "培训指导": re.compile(r"培训|教学指导|操作指导"),
    "方案设计": re.compile(r"方案设计|方案编制|现场勘察|现场勘测"),
    "验收交付": re.compile(r"验收|交付"),
    "技术支持": re.compile(r"技术支持|技术协助|现场支持"),
}


def _label_key(value):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value or "")))


PROJECT_LABELS = {_label_key(label): label for label in PROJECT_CATEGORIES}
CONTENT_LABELS = {_label_key(label): label for label in SERVICE_CONTENTS}


def service_dimensions(fields) -> tuple[str, str]:
    project = PROJECT_LABELS.get(_label_key(fields.get("所属项目")), "其他")
    for key in ("售后内容", "工单主题"):
        if label := CONTENT_LABELS.get(_label_key(fields.get(key))):
            return project, label
    return project, "其他"


def order_type(fields):
    for key in TYPE_FIELDS:
        if label := str(fields.get(key) or "").strip():
            return label[:128], "form"
    subject = unicodedata.normalize("NFKC", str(fields.get("工单主题") or ""))
    matches = [label for label, pattern in SUBJECT_TYPES.items() if pattern.search(subject)]
    if len(matches) == 1:
        return matches[0], "subject"
    return "未分类", "unclassified"


def _actions(node: dict, action: int, since: int) -> list[tuple[int, str]]:
    timestamps = []
    for step in node.get("sub_node_list") or []:
        if step.get("sp_yj") != action:
            continue
        try:
            stamp = int(step.get("sptime") or 0)
        except (TypeError, ValueError):
            continue
        if stamp >= since and stamp > 0:
            timestamps.append((stamp, step.get("userid") or ""))
    return timestamps


def _performed(node: dict, action: int, since: int) -> tuple[int | None, str]:
    if node.get("sp_status") != action:
        return None, ""
    actions = _actions(node, action, since)
    # 或签取最早的有效操作，会签取最后一个完成的分支。
    choose = min if node.get("apv_rel") == 1 else max
    return choose(actions, default=(None, ""))


def _work_steps(nodes: list[dict]) -> tuple[list[dict], dict]:
    handlers = []
    for node in nodes:
        if node.get("node_type") == HANDLING:
            handlers.append(node)
        elif handlers and node.get("node_type") == APPROVAL:
            return handlers, node
    return handlers, {}


def snapshot(approval: ApprovalDto, checked_at: datetime) -> dict:
    raw = approval.raw or {}
    contents = (raw.get("apply_data") or {}).get("contents") or []
    owner_id = (approval.fields.get("工单负责人") or "").partition(",")[0].strip()
    # Contact 控件携带的姓名可用于通讯录尚未同步的历史负责人。
    owner_name = next((member.get("name") for field in contents
                       if field.get("control") == "Contact"
                       for title in (field.get("title") or []) if title.get("text") == "工单负责人"
                       for member in (field.get("value") or {}).get("members", [])
                       if member.get("userid") == owner_id), None)
    nodes = (raw.get("process_list") or {}).get("node_list") or []
    handlers, closing = _work_steps(nodes)
    submitted = int(approval.apply_time.timestamp())
    handled = (_performed(node, HANDLED, submitted) for node in handlers)
    accepted, handler = min((step for step in handled if step[0] is not None), default=(None, ""))
    completed, closer = _performed(closing, AGREED, accepted or submitted)
    # 办理节点转交后，企微返回新的办理节点。转交用于响应判断，实际办理用于完成计时。
    transferred = min((stamp for node in handlers for action in TRANSFER_ACTIONS
                       for stamp, userid in _actions(node, action, submitted)
                       if userid and userid == owner_id), default=None)
    return {
        "checked_at": checked_at.isoformat(),
        "owner_id": owner_id or handler,
        "owner_name": owner_name,
        "accepted_at": accepted,
        "completed_at": completed,
        "transferred_at": transferred,
        "handler_id": handler,
        "closer_id": closer,
        "has_handling": bool(handlers) and (accepted is not None or all(node.get("sp_status") != HANDLED for node in handlers)),
        "has_closing": bool(closing) and (closing.get("sp_status") != AGREED or completed is not None),
    }
