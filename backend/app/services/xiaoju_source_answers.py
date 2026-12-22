"""核对当前工作台中实际可见的经营来源。只读附件和页面，不接管导入或绑定事务。"""
from datetime import datetime
from pathlib import Path
import re

from app.core.response import BizError, bad_request
from app.core.timeutil import TZ
from app.services import business_workbook, collection_receipt_review, xiaoju_business_state
from app.services.xiaoju_tools import redact


_COLLECTION = re.compile(
    r"(?:你好|请问|帮我看一下|小聚)?(?:本月|当月|这个月)?回款(?:情况|金额)?的?(?:数据源|数据来源|来源表|原表)"
    r"(?:在[哪那]里|在[哪那]儿|在哪|怎么|如何|从哪里)(?:修改|更改|变更|更换|调整|维护)?")
_LEDGER = re.compile(r"(?:\d+[、.．])?(?:已签|销售)?合同台[帐账](?:[（(][^()（）]{1,100}[）)])?")
_CHECK = re.compile(r"(?:核对|核查|校验|检查).{0,12}(?:导入|入库)")
_STAGE = re.compile(r"(?:就|请)?按(?:此|这个|上述|原样)(?:导入|接入)(?:[+＋]?阶段(?:选|选择|用|为)?[^。；]{1,12})?")
_MENU = {"collections": "回款情况", "opportunities": "商机信息", "contracts": "经营业绩"}


def _plain(message):
    return re.sub(r"[\s，,。?!？！]", "", message)


def _market(message):
    return bool(re.search("商机(?:信息|工单)?", message) and re.search("接进来|接入|导入|绑定|同步", message)
                and not re.search("生成|统计|修改|编辑|通知|审批|发送|汇报|导出|新建|删除", message))


def _request(message, history):
    if len(message) > 240:
        return None
    text = _plain(message)
    if _COLLECTION.fullmatch(text):
        return "collections"
    if _market(text):
        return "market"
    previous = [_plain(m["content"]) for m in (history or []) if m["role"] == "user"][-2:]
    if _LEDGER.fullmatch(text) and previous and _CHECK.search(previous[-1]):
        return "ledger"
    if _STAGE.fullmatch(text) and previous and _market(previous[-1]):
        return "stage"
    if text in {"留空", "阶段留空", "不填阶段", "先留空"} and len(previous) == 2:
        if _STAGE.fullmatch(previous[-1]) and _market(previous[-2]):
            return "blank"
    return None


def _image(message, p, tools, attachment_ids):
    if len(attachment_ids) != 1 or not _CHECK.search(message):
        return None
    file_id = attachment_ids[0]
    meta, _ = xiaoju_business_state.attachment(file_id, p.id)
    ext = Path(meta["filename"]).suffix.lower()
    if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
        return None
    result = tools.business.execute("attachments.preview", {"body": {"file_id": file_id}})
    info = result.get("data") or {}
    if not (result.get("ok") and info.get("kind") == "image" and info.get("width") and info.get("height")):
        return "waiting_input", "附件的图片格式或尺寸未能核实，未导入。请提供可读取的原始文件。"
    return "waiting_input", (f"已核对到一张 {ext[1:].upper()} 图片（{info['width']} × {info['height']} 像素）。"
                             "目前只读到图片尺寸，未识别表头和单元格，未导入任何记录。"
                             "请提供原始 Excel、CSV 或已授权的企微表格链接，以便先核对来源、字段和重复记录。")


def _page(tools, view):
    query = {"size": 1}
    if view == "collections":
        query["basis"] = "current"
    receipt = tools.business.execute("business_workbook.page", {"path": {"view": view}, "query": query})
    data = receipt.get("data")
    if not receipt.get("ok") or not isinstance(data, dict) or "active" not in data:
        raise bad_request("无法核对当前经营数据源")
    tools.links.append({"label": f"查看{_MENU[view]}", "path": "/" + view})
    return data


def _status(source, manager):
    parts = []
    if manager and source.get("title"):
        parts.append(f"企微原表「{redact(str(source['title']))}」")
    if source.get("revision"):
        parts.append(f"版本 {source['revision']}")
    if source.get("synced_at"):
        parts.append(f"最近同步 {datetime.fromisoformat(source['synced_at']).astimezone(TZ):%Y-%m-%d %H:%M}")
    else:
        parts.append("同步时间待核实")
    if source.get("authorization_required"):
        parts.append("企微授权待更新")
    elif source.get("stale") or source.get("last_error") or not source.get("enabled"):
        parts.append("同步状态需核对，当前显示最近一次完整记录")
    return " · ".join(parts)


def _collection(p, manager, source):
    lines = ["从「回款情况 → 当月回款」查看逐笔到账，核对对应合同与到账日期。"
             "实际到账取自固定经营工作簿里对应月份的回款进度和到账依据。预估计划与催办反馈不计作实收。"]
    if manager:
        if source.get("url"):
            lines.append("如需改正原始记录，在回款页点击「打开企微原表」，由有编辑权限的人员修正，"
                         "再点击「检查表格更新」并复核到账明细。")
        else:
            lines.append("请由原表维护人更正源记录，再在回款页点击「检查表格更新」并核实明细。")
    else:
        lines.append("当前账号没有该页的来源管理入口。原始记录需由企微原表维护人更正，同步后点击「刷新页面」复核。")
    if collection_receipt_review.can_manage(p):
        lines.append("若只是到账识别有误，可在「回款核对」查看具体疑点和原始依据。")
    lines.append("如果要换成另一份工作簿，请联系系统管理员核对固定来源绑定。回款页不能直接切换来源。")
    return "\n\n".join(lines)


def _opportunities(mode, data, p):
    sheet = data.get("sheet") or {}
    if data.get("warning") or sheet.get("name") != business_workbook.OPPORTUNITY_SHEET:
        return "当前工作簿未能核实市场商机子表，请联系来源管理员核对，不能据此判断商机数为零。"
    total = data.get("total")
    if not isinstance(total, int) or total < 0 or bool(total) != bool(data.get("items")):
        raise bad_request("商机列表与汇总不一致")
    if not p.can_view_all_business and not total:
        scope = "当前范围仅限本人负责，暂无匹配记录。无法据此判断公司商机数量。"
    else:
        scope = f"当前列表可见 **{total} 条**记录" + ("。" if p.can_view_all_business else "，仅限本人负责。")
    lines = [f"「商机信息」已读取固定经营工作簿的「{sheet['name']}」子表。{scope}"]
    if mode in ("stage", "blank"):
        lines.append("页面展示原表的「工单状态」，不需要另选销售阶段。已保留原值，未填写阶段或清空字段。")
    lines.append("本次只核对了工作台中已同步的记录，未直接访问企微原表，未另行导入、同步或修改数据。")
    return "\n\n".join(lines)


def answer(message, history, p, tools, attachment_ids=None):
    if attachment_ids:
        try:
            return _image(message, p, tools, attachment_ids)
        except BizError:
            return "waiting_input", "当前无法核对这份附件，未导入。请重新上传可读取的原始文件。"
    mode = _request(message, history)
    if not mode:
        return None
    views = ("contracts", "collections", "opportunities") if mode == "ledger" else (
        ("collections",) if mode == "collections" else ("opportunities",))
    view = next((key for key in views if p.has_menu(key)), None)
    if not view:
        return "当前账号未开通对应经营页面，无法核对该来源。未导入或修改数据。"
    try:
        data = _page(tools, view)
        if not data["active"]:
            return "当前页面未启用固定经营工作簿。请联系管理员核对来源配置，未触发导入或同步。"
        source = data["source"]
        manager = bool(p.is_admin and source.get("can_sync"))
        if mode == "collections":
            body = _collection(p, manager, source)
        elif mode == "ledger":
            body = (f"已从「{_MENU[view]}」核实工作台当前使用固定经营工作簿。"
                    "仅凭提供的文档名无法验证是否为同一份企微文件，未重复导入。"
                    "如需比对，请提供有权限打开的原表链接及目标子表。")
        else:
            body = _opportunities(mode, data, p)
        return body + "\n\n" + _status(source, manager)
    except BizError as exc:
        if exc.http_status in (403, 404):
            return "当前账号无法读取该经营页面或来源。请核对页面和数据授权，未导入或更改记录。"
        return "当前经营来源未能完整核实，请联系管理员检查工作簿和同步状态。未导入或更改记录。"
