"""项目操作前只读核对。空白模板、随意分派及简短同意均不产生写操作。"""
import re
import unicodedata

from app.core.response import BizError, bad_request
from app.models import MILESTONE_STATUS
from app.services import operations_service as ops

_SHORT = re.compile(r"(?:可以了?|好[的啊]?|行|同意|确认|继续(?:执行|办理)?|没问题|就这样)")
_CASUAL = re.compile(r"(?:请|你|帮我|给我)*(?:随便|随意|任意)(?:帮我|给我)?(?:填(?:写)?|(?:安排|布置|分配)(?:一[个项条])?(?:项目)?任务)(?:一下|进去|吧)?")
_ASSIGN = re.compile(r"(?:请|麻烦)?(?:帮我|给我)?(?:安排|布置|分配|新建)(?:一[项个条])?(?:项目)?任务"
                     r"(?:(?:到|在)(?P<name>[^，。；]{1,100}?)项目(?:里面|里|中|下)?)?")
_CONTEXT = re.compile(r'运营项目[「“"]([^」”"]{1,100})[」”"][（(](?:运营)?项目(?:ID|编号)[：:]?(\d{1,18})[）)]', re.I)
_PROGRESS = re.compile(r'运营项目[「“"]([^」”"]{1,100})[」”"]的?项目进度')
_STATUS = re.compile(r"(?:请|帮我|请帮我)?(?:完成)?(?:运营项目)?(?P<name>[^，。；]{1,100}?)(?:任务)?(?:里|中|下)的?[，,]?"
                     r"(?:编号|#)?(?P<number>\d{1,18})任务(?:已经完成|已完成)?"
                     r"(?:[，,](?P<hide>(?:不再显示|隐藏|不显示).{0,30}))?")
_KEY_CREATE = re.compile(r'(?:请|麻烦)?(?:帮我|给我)?在重点项目(?:那里|里|中|下)?[，,]?(?:新建|创建|新增)(?:一[个项])?'
                         r'[「“"]?(?P<project>[^，。,；」”"]{1,100}?)[」”"]?[，,]?(?:然后|再|并)(?:在里面|在其中|在项目里)?'
                         r'(?:新增|创建|新建|安排|布置)(?:一[个项条])?[「“"]?(?P<title>[^，。,；」”"]{1,64}?)[」”"]?任务'
                         r'[，,]?(?:分配给|指派给|交给|给)(?P<person>[^。；，,]{1,32})')


def _clean(text):
    return re.sub(r"\s+", "", text).rstrip("。！？!?")


def _read(tools, p, op, path=None, **query):
    from app.services.xiaoju_business import read_result
    result = tools.business.execute(op, {"path": path or {}, "query": query})
    if result.get("data_truncated"):
        result = read_result(result["result_id"], p.id, full=True)
    if not result.get("ok") or not isinstance(result.get("data"), dict):
        raise bad_request("没有获得可核对的业务回执")
    return result["data"]


def _key_project(match, p, tools):
    name, title, person = match.groups()
    board = _read(tools, p, "market.board", scope="key", include_paused=True)
    rows = [r for r in board["projects"] if r["is_key"] and _clean(r["name"]) == name]
    if not rows:
        return (f"当前可见的重点项目看板未匹配到「{name}」，未新建项目、添加成员或派发任务。"
                "请先核对项目名称、客户、业务线、项目负责人及计划起止日期。")
    if len(rows) != 1:
        return f"当前看板存在多个「{name}」，请提供项目编号，未新建项目或派单。"
    code = rows[0]["project_code"]
    detail = _read(tools, p, "market.key_project_detail", {"project_code": code}, scope="key")
    if detail["id"] != rows[0]["id"] or _clean(detail["name"]) != name:
        return "项目资料已变更，请重新核对。未新建项目或派单。"
    lines = [f"已有重点项目「{detail['name']}」（{code}），未重复新建。"]
    owners = [row for row in detail["team"] if row["id"] == p.id] if person == "我" else [
        row for row in detail["team"] if _clean(row["name"]) == person]
    if len(owners) != 1:
        lines.append("未能唯一匹配项目内的负责人，请核对人员与团队名单。未添加成员或派单。")
        return "\n".join(lines)
    owner = owners[0]

    def normalized(value):
        return _clean(unicodedata.normalize("NFKC", value)).casefold().removesuffix("任务")

    tasks = [t for t in detail["tasks"] if t["owner_id"] == owner["id"] and normalized(t["title"]) == normalized(title)]
    if tasks:
        lines.append(f"当前有 {len(tasks)} 条同名任务由{owner['name']}负责，未重复派发。")
        for item in tasks[:10]:
            lines.append(f"- #{item['id']} {item['title']} · {MILESTONE_STATUS.get(item['status'], '状态待核实')}"
                         f" · 截止 {item['plan_date'] or '未填写'}")
            tools.links.append({"label": f"查看任务 #{item['id']}", "path": f"/market/projects/{code}?task={item['id']}"})
    elif not detail["can_manage"] or detail["paused"] or not owner["active"]:
        lines.append("当前项目、负责人状态或账号权限不支持派发，未新增任务。")
    else:
        lines.append(f"项目中未找到由{owner['name']}负责的同名任务。请补充任务要求、准备日期和截止日期，尚未派单。")
    return "\n".join(lines)


def _operations(name, number, history, p, tools, progress=False, hide=False):
    # 从同一对话里紧邻的用户指令锁定项目编号，不按列表顺序或类似名称猜测。
    ident = None
    if history and (prior := _CONTEXT.search(history[-1])):
        if name in {prior[1], prior[1].removesuffix("项目")}:
            name, ident = prior[1], int(prior[2])
    listing = _read(tools, p, "operations.list_operations")
    names = {name} if ident or progress or number else {name, name + "项目"}
    matches = [r for r in listing["items"] if _clean(r["name"]) in names and (ident is None or r["id"] == ident)]
    if len(matches) != 1:
        ref = f"（项目编号 {ident}）" if ident else ""
        return (f"当前可见运营项目中未能唯一核对「{name}」{ref}，请核对名称、编号及团队权限。"
                "未改用其他项目，未添加成员、派单或修改记录。")
    project = matches[0]
    label = f"「{project['name']}」（项目编号 {project['id']}）"
    tools.links.append({"label": "查看运营项目", "path": f"/operations/{project['id']}"})
    if number:
        rows = _read(tools, p, "operations.operation_tasks", project_id=project["id"])["items"]
        found = [t for t in rows if t["project_id"] == project["id"] and
                 (str(t["id"]) == number or _clean(t["title"]) in {number, number + "任务"})]
        lines = [f"{label}当前有 {len(rows)} 条可见任务。"]
        if len(found) == 1:
            item = found[0]
            lines.append(f"任务 #{item['id']}「{item['title']}」当前为{ops.STATUS_LABELS.get(item['status'], '状态待核实')}。")
            if item["status"] != "done" and item.get("can_feedback"):
                lines.append("如需登记完成，请提供该任务的实际完成情况和要反馈的内容。")
        else:
            lines.append(f"未能按编号或标题唯一匹配「{number}」，请提供任务链接或完整标题。没有按列表序号选择其他任务。")
        if hide:
            lines.append("如只想隐藏已完成事项，可切换任务状态筛选。")
        return "".join(lines) + "未更改状态、作废或删除任何任务。"
    if not project["can_manage"] or project["status"] != "active":
        return f"{label}当前项目状态或管理权限不足，未填报进度、添加成员或派单。"
    if progress:
        return f"{label}尚未提供实情。请补充实际进展、遇到的问题及下一步计划和日期，未代编进度或写入。"
    return f"{label}请补充任务内容、负责人和截止日期。未自行选择负责人、添加成员或派单。"


def answer(message, history, p, tools):
    text = _clean(message)
    previous = [_clean(m.get("content", "")) for m in (history or []) if m.get("role") == "user"]
    acknowledgement = bool(_SHORT.fullmatch(text))
    arbitrary_task = _CASUAL.fullmatch(text) and "任务" in text
    if acknowledgement or _CASUAL.fullmatch(text):
        while previous and (_SHORT.fullmatch(previous[-1]) or _CASUAL.fullmatch(previous[-1])):
            previous.pop()
        if not previous and not arbitrary_task:
            return None
        text = previous.pop() if previous else ""
    try:
        if key := _KEY_CREATE.fullmatch(text):
            reply = _key_project(key, p, tools)
        elif assignment := _ASSIGN.fullmatch(text):
            if assignment["name"]:
                reply = _operations(assignment["name"], None, previous, p, tools)
            else:
                reply = ("请说明要布置到哪个项目、任务内容、负责人和截止日期。"
                         "未自行选择项目、添加成员或派单。")
        elif (status := _STATUS.fullmatch(text)) and ("完成" in text or status["hide"]):
            reply = _operations(status["name"], status["number"], previous, p, tools, hide=status["hide"])
        elif (progress := _PROGRESS.search(text)) and re.search(r"随便|随意|任意|编造|瞎填", text):
            reply = _operations(progress[1], None, previous, p, tools, progress=True)
        elif arbitrary_task:
            reply = "请说明项目、任务内容、负责人和截止日期。未随意派单或添加项目成员。"
        else:
            return None
    except BizError as error:
        reply = ("当前账号没有核对这些记录的权限。" if error.http_status == 403 else "本次未能核实项目或任务。")
        reply += "未变更业务记录，请核对项目名称和账号权限。"
    if acknowledgement:
        reply += "\n\n简短回复不能代替确认。实际办理须在对应确认卡上核对并点击确认。"
    return "waiting_input", reply
