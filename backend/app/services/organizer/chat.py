"""Only direct first-turn requests can trigger the deterministic organizer."""
import re

from app.core.db import SessionLocal
from app.core.response import forbidden
from . import engine

_PREFIX = r"(?:小聚[，,]?)?(?:请|麻烦)?(?:帮我|帮忙)?"
_RUN = re.compile(_PREFIX + r"(?:把|将)?(?:全系统|整个系统|所有模块|全部模块|各模块)?(?:的)?"
                  r"(?:自动|智能)?(?:整理|关联|整理关联|整理并关联)(?:一下)?"
                  r"(?:全系统|整个系统|所有模块|全部模块|各模块|工作台)?(?:的)?历史(?:业务)?(?:数据|记录|资料)(?:并关联)?[。！!]?")
_VIEW = re.compile(_PREFIX + r"(?:查看|查询|看看|列出|查一下)(?:我|本人)?(?:的)?(?:小聚整理|跨模块关联|待核对事项|历史关联|整理结果)[？?。]?")


def answer(tools, p, message):
    from app.services import xiaoju_business, xiaoju_service

    query = re.sub(r"[ \t]", "", message)
    run = _RUN.fullmatch(query)
    if not run and not _VIEW.fullmatch(query):
        return None
    if tools.user_id != p.id or tools.intent != message or not tools.task_id or tools.independent or tools.combined:
        raise forbidden("请在公司业务模式单独发起整理")
    op = "organizer.summary"
    xiaoju_business.current_operation(op, p.id)
    lead = ""
    if run:
        if not tools.allow_writes:
            raise forbidden("本次为只读，未建立新关联")
        with SessionLocal() as db:
            result = engine.organize(db, p)
            task = xiaoju_service._load(xiaoju_service.task_root(), tools.task_id)
            if (task.get("user_id") != p.id or task.get("cancel_requested") or task.get("source_mode") != "business"
                    or task.get("state") != "running" or task.get("action") != "prompt" or task.get("continued_from")
                    or task.get("attachment_ids")):
                raise forbidden("本轮整理已停止")
            xiaoju_business.current_operation(op, p.id)
            db.commit()
            lead = f"本次新增 {result['linked']} 项关联。"
    counts = tools.business.execute(op, {})["data"]
    tools.links.append({"label": "打开我的核对清单", "path": "/account?organize=1"})
    return "succeeded", (f"{lead}按你当前的权限，已关联 {counts['linked']} 项，待核对 {counts['pending']} 项，"
                         f"保留独立 {counts['ignored']} 项。")
