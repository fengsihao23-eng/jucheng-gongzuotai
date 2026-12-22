"""运营项目查询与产品清单。按任务和分区权限核实，当前执行情况不限于本月新建任务。"""
import re
from decimal import Decimal

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.response import BizError, bad_request
from app.models import OpsProject
from app.services import operations_deadlines as deadlines, operations_scope, operations_service as ops
from app.services import xiaoju_business as business, xiaoju_office


_PROJECT = re.compile(
    r'(?:请|麻烦|帮我|请帮我)?(?:查询|查一下|查看|总结|汇报|汇总|看看)?运营项目'
    r'[「“"](?P<name>[^」”"\n]{1,128})[」”"]'
    r'(?:[（(](?:运营)?(?:项目)?\s*(?:ID|编号)\s*[：:]?\s*(?P<id>[1-9]\d{0,17})[）)])?'
    r'的?(?P<request>.+)', re.I)
_PRODUCTS = re.compile(
    r'(?:请|麻烦|帮我|请帮我)?(?:把|将)?(?:导出)?(?:运营项目)?[「“"]?'
    r'(?P<name>[^「」“”，。；！？"\n]{1,128}?)[」”"]?的(?:产品清单|产品库|产品列表)'
    r'(?:导出(?:来)?|打包|生成)?(?:为|成)?(?:Excel|xlsx|表格)?[。！!]?', re.I)
_ALL = re.compile(
    r'(?:请|帮我|请帮我)?(?:现在|当前)?(?:汇报|查询|查看|汇总|总结)?(?:所有|全部|各个|各)'
    r'(?P<explicit>运营)?项目(?:的)?(?:当前)?(?:任务)?(?:执行情况|执行进度|进展|进度)(?:怎样|如何|怎么样)?'
    r'(?:[，,]?请?对每个项目(?:执行)?(?:情况|进度|进展)(?:进行)?(?:汇报|汇总|总结))?[。？?]?')
_FOLLOW = re.compile(r'(?:请|帮我|请帮我)?(?:对|汇总|总结|查看|汇报)?(?:当前|这个|该)(?:项目的?)?任务(?:执行情况|进展|进度)(?:进行)?(?:汇总|汇报|总结|如何|怎么样)?[。？?]?')
_STATUS = {"active": "进行中", "completed": "已完成", "paused": "已暂停"}


def _project(text):
    match = _PROJECT.fullmatch(text)
    if not match:
        return None
    request = match["request"]
    # 只处理不带额外限定的项目总览，专门的月报、指定人员或办理指令交还原流程。
    if not re.search("进展|进度|执行情况|任务汇总|任务和反馈", request):
        return None
    if re.search(r"修改|派单|新增|写入|导出|生成|填写|提醒|通知|安排给|今天|今日|本周|本月|上周|上月|"
                 r"近\d|\d+[年月日]|只看|仅看|删除|发布|安排一|提交|同步|不要|发送|发给|发到|导入|word|excel|pdf", request, re.I):
        return None
    # 明示过编号但格式不合法，不能退回纯名称检索。
    if re.search(r"编号|ID\s*[：:]|^[（(]", request, re.I):
        return match["name"].strip(), -1
    return match["name"].strip(), int(match["id"]) if match["id"] else None


def _intent(message, history):
    text = message.strip()
    if len(text) > 500:
        return None
    project = _project(text)
    if project:
        return "project", project
    products = _PRODUCTS.fullmatch(text)
    if products and re.search("导出|打包|生成|Excel|xlsx", text, re.I):
        return "products", (products["name"].strip(), None)
    overview = _ALL.fullmatch(text)
    if overview and overview["explicit"]:
        return "all", None
    if not (overview or _FOLLOW.fullmatch(text)):
        return None
    previous = next((m["content"].strip() for m in reversed(history or []) if m["role"] == "user"), "")
    context = _project(previous)
    if context:
        return ("all", None) if overview else ("project", context)
    if _ALL.fullmatch(previous) and "运营项目" in previous:
        return "all", None
    return None


def _read(p, tools, operation, **path):
    receipt = tools.business.execute(operation, {"path": path})
    # 任务超过 12 条或反馈文本较长时不能拿回执卡片摘要计数。
    if receipt.get("data_truncated"):
        receipt = business.read_result(receipt["result_id"], p.id, full=True)
    if not receipt.get("ok") or not isinstance(receipt.get("data"), dict):
        raise bad_request("业务回执不完整")
    return receipt["data"]


def _label(value, limit=150):
    text = " ".join(str(value or "").split()).translate(str.maketrans("|<>", "｜＜＞"))
    return text if len(text) <= limit else text[:limit] + "…"


def _risks(stats):
    return "、".join(f"{label} {stats[field]}" for field, label in (
        ("overdue", "逾期"), ("blocked", "受阻"), ("needs_update", "待反馈"), ("delay_pending", "延期待复核"),
        ("awaiting_approval", "待审核"), ("rejected", "退回")) if stats[field]) or "—"


def _overview(p, tools):
    data = _read(p, tools, "operations.list_operations")
    with SessionLocal() as db:
        visible = {ident: view for ident, view, _ in operations_scope.visible_views(db, p)}
    if set(visible) != {row["id"] for row in data["items"]}:
        raise bad_request("项目可见范围已变化")
    if not visible:
        return "当前账号没有可见的运营项目，无法核对执行情况。请联系项目负责人核对团队权限。"
    lines = [f"**运营项目执行情况** · 截至 {data['today']}，当前可见 {len(visible)} 个项目。"]
    active = [row for row in data["items"] if row["status"] == "active" and "tasks" in visible[row["id"]]["sections"]]
    stats = data["stats"]
    if active and all(sum(row["stats"][field] for row in active) == val for field, val in stats.items()):
        lines.append(f"进行中且可查任务的 {len(active)} 个项目合计生效 {stats['total']} 项，"
                     f"完成 {stats['done']} 项，未完成 {stats['pending']} 项，逾期 {stats['overdue']} 项，受阻 {stats['blocked']} 项。")
    table = ["| 项目 | 负责人 | 项目状态 | 已完成 / 生效 | 未完成 | 需关注 |", "| --- | --- | --- | ---: | ---: | --- |"]
    follow = []
    for item in data["items"]:
        name = _label(item["name"])
        prefix = f"| {name} | {_label(item['owner_name'])} | {_STATUS[item['status']]} |"
        if "tasks" not in visible[item["id"]]["sections"]:
            table.append(prefix + " — | — | 任务分区未开放 |")
            continue
        counts = item["stats"]
        table.append(prefix + f" {counts['done']} / {counts['total']} | {counts['pending']} | {_risks(counts)} |")
        urgent = next((r for r in data["todos"] if r["project_id"] == item["id"] and r["status"] != "done"), None)
        if urgent:
            next_step = _label(urgent["next_step"]) or "建议请负责人补充下一步计划"
            follow.append(f"- **{name}**　{_label(urgent['title'])}（{_label(urgent['owner_name'])}，"
                          f"{urgent['due_date']} 到期）。{next_step}")
    lines.extend(["\n".join(table), "合计只含进行中项目，待审、退回不计入生效。逾期与受阻可能重叠。"])
    if follow:
        lines.append("**各项目优先跟进**\n" + "\n".join(follow))
    tools.links.append({"label": "查看运营项目", "path": "/operations"})
    return "\n\n".join(lines)


def _task_line(item):
    if item["status"] == "done":
        status = deadlines.DEADLINE_LABELS[item["deadline_status"]]
    else:
        status = f"{ops.STATUS_LABELS[item['status']]} {item['progress']}%"
    tags = [label for key, label in (("overdue", "逾期"), ("needs_update", "待反馈")) if item[key]]
    if item["delay_status"] == "pending":
        tags.append("延期待复核")
    note = _label(item["latest_feedback"]) or "尚无文字反馈"
    plan = item.get("plan_context") or {}
    if not item["latest_feedback"] and plan.get("progress"):
        note += "。原计划记录为「" + _label(plan["progress"]) + "」"
    step = _label(item["next_step"]) or ("—" if item["status"] == "done" else "待补充")
    return (f"| {_label(item['title'])} | {_label(item['owner_name'])} | {item['due_date']} | "
            f"{'、'.join([status, *tags])} | {note} | {step} |")


def _summary(project):
    header = f"**{_label(project['name'])}** · {_STATUS[project['status']]} · 负责人 {_label(project['owner_name'])} · 截至 {project['today']}"
    lines = [header]
    if "progress" in project["visible_sections"]:
        progress = project["latest_progress"]
        if progress:
            lines.append("最新登记进度　" + _label(progress["progress"]) +
                         ("。问题　" + _label(progress["problems"]) if progress["problems"] else "") +
                         (f"。下一步　{_label(progress['next_plan'])}（{progress['next_due_date']}）" if progress["next_plan"] else ""))
        else:
            lines.append("暂无单独登记的项目进度。")
    if "tasks" not in project["visible_sections"]:
        return "\n\n".join(lines + ["当前项目未向你开放任务分区，无法核实任务数量和反馈。"])
    tasks = project["tasks"]
    stats = ops.task_stats(tasks)
    if project["stats"] != stats or any(t["project_id"] != project["id"] for t in tasks):
        raise bad_request("任务明细与汇总不一致")
    if not tasks:
        return "\n\n".join(lines + ["在当前账号可见范围内，暂无未归档的任务与反馈记录。"])
    active = [t for t in tasks if t["approval_status"] == "approved"]
    unfinished = [t for t in active if t["status"] != "done"]
    carry = sum(t["plan_month"] < project["today"][:7] for t in unfinished)
    lines.append(f"可见 {len(tasks)} 条，生效 **{stats['total']} 项**。已完成 {stats['done']} 项，未完成 {stats['pending']} 项，"
                 f"其中 {carry} 项从以前月份延续。当前逾期 {stats['overdue']} 项、受阻 {stats['blocked']} 项，两项可能重叠。")
    lines.append(f"按时完成 {stats['on_time']} 项，逾期完成 {stats['late_done']} 项，完成日待核 {stats['unknown_done']} 项。"
                 f"延期待复核 {stats['delay_pending']} 项，延期认可不改变准时结果。"
                 f"另有待审核 {stats['awaiting_approval']} 项，已退回 {stats['rejected']} 项，均未计入生效。")
    if project["task_scope"] == "self":
        lines.append("任务仅包括与你相关且获准查看的记录。")
    if unfinished:
        missing = sum(not t["latest_feedback"] for t in unfinished)
        no_plan = sum(not t["next_step"] for t in unfinished)
        lines.append(f"未完成任务中，{missing} 项尚无文字反馈，{no_plan} 项未填写下一步。"
                     "建议先核对逾期和受阻的任务，再请相关负责人补齐缺项。")
    for source, label in ops.SOURCE_LABELS.items():
        rows = [t for t in active if t["source"] == source]
        lines.append(f"**{label}**　生效 {len(rows)} 项，已完成 {sum(t['status'] == 'done' for t in rows)} 项。")
        if rows:
            table = ["| 任务 | 负责人 | 截止日 | 状态 | 最新反馈 | 下一步 |",
                     "| --- | --- | --- | --- | --- | --- |"]
            table.extend(_task_line(t) for t in rows[:30])
            if len(rows) > 30:
                table.append(f"\n已列前 30 项，完整 {len(rows)} 项可在项目任务中查看。")
            lines.append("\n".join(table))
    return "\n\n".join(lines)


def _price(value):
    if value is None:
        return None
    amount = Decimal(value)
    number = float(amount)
    # 超出 Excel 的有效数字或转成浮点会有变化时按原文保存。
    return number if Decimal(format(number, ".15g")) == amount else str(value)


def _export(project, tools):
    if "products" not in project["visible_sections"]:
        return "当前项目未向你开放产品库，未生成清单。"
    products = project["products"]
    if not products:
        return "当前项目产品库没有可导出的产品记录，未生成空文件。"
    if any(row["project_id"] != project["id"] for row in products):
        raise bad_request("产品清单与项目不一致")
    columns = {"id": "产品编号", "name": "产品名称", "brand": "品牌", "model": "型号", "unit": "单位",
               "reference_price": "参考单价（元）", "note": "备注"}
    rows = [{**r, "reference_price": _price(r.get("reference_price"))} for r in products]
    title = f"{project['name']}产品清单"
    table = {"type": "table", "title": title, "columns": [{"key": k, "title": v} for k, v in columns.items()],
             "rows": rows, "subtitle": f"项目编号 {project['id']} · 截至 {project['today']} · 空单价表示未登记"}
    tools.documents.append(xiaoju_office.publish(tools.user_id, tools.session_id, title, "xlsx", "", [table]))
    unknown = sum(row["reference_price"] is None for row in rows)
    return (f"已导出「{_label(project['name'])}」产品清单，共 **{len(rows)} 条**，其中 {unknown} 条未登记参考单价。"
            "Excel 包含产品编号、名称、品牌、型号、单位、参考单价和备注。")


def answer(message, history, p, tools):
    request = _intent(message, history)
    if not request:
        return None
    mode, target = request
    if not p.has_menu("operations"):
        return "当前账号未开通运营项目，无法核对该项业务。"
    try:
        if mode == "all":
            return _overview(p, tools)
        name, ident = target
        if ident == -1:
            return "项目编号未能识别，请核对项目名称和编号后再查。"
        # 只在授权项目中核对名称，编号与名称矛盾时不读取任何候选项目明细。
        with SessionLocal() as db:
            query = ops.visible_projects(p).with_only_columns(OpsProject.id).where(OpsProject.name == name)
            if ident is not None:
                query = query.where(OpsProject.id == ident)
            matches = list(db.scalars(query.limit(2)))
        if not matches:
            return "当前账号未找到与名称及编号匹配的可见运营项目。请核对项目名称、编号及项目团队授权。"
        if len(matches) != 1:
            return "有多个同名可见运营项目，请补充项目编号。"
        project = _read(p, tools, "operations.operation_detail", project_id=matches[0])
        if project.get("name") != name or project.get("id") != matches[0]:
            raise bad_request("项目名称或编号已变化")
        tools.links.append({"label": "查看运营项目", "path": f"/operations/{project['id']}"})
        return _export(project, tools) if mode == "products" else _summary(project)
    except BizError as error:
        if error.http_status in (403, 404):
            return "当前账号无法读取该运营项目，请核对项目名称、编号和授权范围。"
        return "运营项目数据暂时无法完整核对，请稍后重新查询。"
