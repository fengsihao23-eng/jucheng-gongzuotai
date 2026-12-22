"""按业务月表核实运营任务和重点项目任务，完整统计不依赖模型对摘要的推断。"""
from collections import Counter, defaultdict
import re

from app.core.response import BizError, bad_request
from app.core.timeutil import today
from app.services import operations_service as ops
from app.services.technical_orders import can_view_team


_MONTH = (r"(?:(?P<year>20\d\d)(?:年|[-/])(?P<month>1[0-2]|0?[1-9])月份?"
          r"|(?P<iso>20\d\d-(?:0[1-9]|1[0-2]))"
          r"|(?P<short>1[0-2]|0?[1-9])月份?)")
_PREFIX = re.compile(r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|统计|汇总|查看)?")
_BY_OWNER = re.compile(
    r"(?:负责人)?(?P<name>我|[\u4e00-\u9fff·]{2,12}?)的?" + _MONTH +
    r"在?(?:运营项目(?:和|、|与|及)重点项目|重点项目(?:和|、|与|及)运营项目)(?:里|中|下)?"
    r"(?:的|共|一共|合计|总共|有|多少|几|个|项|条|负责|了)*任务"
    r"(?:数|量|总数|完成|情况|进度|如何|怎么样|多少|有|和|的|各|分别|是|及|率|统计|未|已|个|项)*")
_MONTHLY = re.compile(
    _MONTH + r"的?运营(?:项目)?月度任务表?"
    r"(?:按|负责人|汇总|统计|任务数|总数|项数|按时|完成|逾期|未|和|与|及|、|指出|列出|跨月|需要|处理|的|事项|使用|实际|"
    r"延期|认可|不改变|准时|结果|情况|进度|含|包括|及其|待办|分组|到期|待审|退回)*")


def _read(executor, p, operation, **query):
    from app.services.xiaoju_business import read_result
    receipt = executor.execute(operation, {"query": query})
    # 预览只包含前 12 行，后面的负责人及任务必须从本轮完整回执核对。
    if receipt.get("data_truncated"):
        receipt = read_result(receipt["result_id"], p.id, full=True)
    data = receipt.get("data")
    if not receipt.get("ok") or not isinstance(data, dict) or (
            "month" in query and data.get("month") != query["month"]):
        raise bad_request("任务月份或回执尚未核实")
    return data


def _table_cell(value):
    return " ".join(str(value).split()).replace("|", "｜").replace("<", "＜").replace(">", "＞")


def _attention(row):
    if row["approval_status"] != "approved":
        return {"rejected": "已退回", "department_pending": "待部门审核", "company_pending": "待公司审核"}[row["approval_status"]]
    flags = []
    if row["status"] == "blocked":
        flags.append("受阻")
    if row["deadline_status"] == "overdue":
        flags.append("原定期限已过")
    elif row["deadline_status"] == "unknown_done":
        flags.append("完成日期待核实")
    if row["delay_status"] == "pending":
        flags.append("延期原因待复核")
    elif row["delay_status"] in {"needs_reason", "rejected"}:
        flags.append("延期原因待补充")
    if row["status"] != "done" and row["needs_update"]:
        flags.append("待反馈")
    if row.get("pending_replies"):
        flags.append("待回复")
    if row["status"] != "done" and not flags:
        flags.append("未完成")
    if row["carryover"]:
        flags.append(f"从 {row['plan_month']} 延续")
    return "、".join(flags)


def _monthly_plan(data):
    rows = data["items"]
    stats = data["stats"]
    if ops.task_stats(rows) != stats or sum(row["carryover"] for row in rows) != data["carryover_count"]:
        return "运营月表的明细与汇总不一致，暂时无法核实，请重新查询。"
    lines = [f"**{data['month']} 运营月度任务** · 截至 {data['today']} 的可见记录"]
    if not rows:
        return lines[0] + "\n\n当前账号在该月没有可见任务记录。"
    lines.append(f"共 {len(rows)} 条记录，生效 **{stats['total']} 项**，其中跨月 {data['carryover_count']} 项。"
                 f"已完成 {stats['done']} 项，未完成 {stats['pending']} 项。"
                 f"待审核 {stats['awaiting_approval']} 项、已退回 {stats['rejected']} 项，均未计入生效任务。")

    groups = defaultdict(list)
    for row in rows:
        if row["approval_status"] == "approved":
            groups[row["owner_id"], row["owner_name"]].append(row)
    if groups:
        table = ["| 负责人 | 生效 | 按时完成 | 逾期完成 | 完成日待核 | 未完成 | 跨月 |",
                 "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        duplicates = Counter(name for _, name in groups)
        for (uid, name), tasks in sorted(groups.items(), key=lambda pair: pair[0][1]):
            label = f"{name}（{uid}）" if duplicates[name] > 1 else name
            counts = ops.task_stats(tasks)
            table.append(f"| {_table_cell(label)} | {counts['total']} | {counts['on_time']} | {counts['late_done']} | "
                         f"{counts['unknown_done']} | {counts['pending']} | {sum(t['carryover'] for t in tasks)} |")
        table.append(f"| 合计 | {stats['total']} | {stats['on_time']} | {stats['late_done']} | "
                     f"{stats['unknown_done']} | {stats['pending']} | {data['carryover_count']} |")
        lines.append("\n".join(table))
        lines.append(f"**需要关注**　未完成且超过原定期限 {stats['baseline_overdue']} 项，受阻 {stats['blocked']} 项，"
                     f"延期原因待复核 {stats['delay_pending']} 项。各项可能重叠。")
    attention = [(row, _attention(row)) for row in rows]
    details = [f"- {_table_cell(row['owner_name'])} · {_table_cell(row['project_name'])} / {_table_cell(row['title'])}"
               f"（{'原定' if row['deadline_basis'] else '计划'}截止 {row['deadline_basis'] or row['due_date']}）　{flags}"
               for row, flags in attention if flags]
    if details:
        lines.append("**待跟进与跨月事项**\n" + "\n".join(details[:20]))
        if len(details) > 20:
            lines.append(f"共 {len(details)} 项，以上列出前 20 项，完整明细见月度任务表。")
    lines.append("准时结果按首次生效的截止日与实际完成日比较，均按北京时间计算。认可延期不改变准时结果。")
    return "\n\n".join(lines)


def _match_people(executor, p, name, month, owner_ids):
    """仅从账号已获准查看的名单核名，返回匹配人员以及工程师月表计数。"""
    if p.has_menu("technical_orders") and (can_view_team(p) or p.can("technical_orders:department")):
        people = _read(executor, p, "technical_orders.engineer_monthly_orders", month=month)["people"]
        engineers = [item for item in people if item["name"] == name]
        owner_ids.update(item["user_id"] for item in engineers)
        if engineers:
            return engineers[0]
    # 仅当授权任务中未找到负责人时才补查可用的业务人员选项。
    if not owner_ids:
        if ops.can_create(p):
            people = _read(executor, p, "operations.options")["users"]
        elif p.has_menu("market") or p.has_menu("projects"):
            people = _read(executor, p, "market.key_project_options", scope="key")["users"]
        else:
            people = []
        owner_ids.update(person["id"] for person in people if person["name"] == name)
    return None


def _by_owner(month, name, p, executor):
    mine = name == "我"
    if mine:
        name = p.user.name
    errors = []
    results = {}
    owner_ids = {p.id} if mine else set()
    for label, op, query in (("运营项目", "operations.monthly_plan", {}),
                             ("重点项目", "market.key_monthly_tasks", {"owner_name": name})):
        try:
            data = _read(executor, p, op, month=month, **query)
            items = data["items"]
            if label == "运营项目":
                if ops.task_stats(items) != data["stats"]:
                    raise bad_request("运营任务明细与汇总不一致")
                items = [row for row in items if row["owner_name"] == name]
                if mine:
                    items = [row for row in items if row["owner_id"] == p.id]
                stats = ops.task_stats(items)
                total, done = stats["total"], stats["done"]
            else:
                if len(items) != data["total"]:
                    raise bad_request("重点任务明细与汇总不一致")
                if mine:
                    items = [row for row in items if row["owner_id"] == p.id]
                total, done = len(items), sum(row["status"] == 3 for row in items)
            owner_ids.update(row["owner_id"] for row in items)
            results[label] = (total, done, sum(t["carryover"] for t in items), len(items) - total)
        except BizError as exc:
            errors.append(f"{label}未计入，" + ("当前账号未获此范围的任务查看权限。" if exc.http_status == 403 else "本次查询未核实。"))

    engineer = None
    if not mine and results:
        try:
            engineer = _match_people(executor, p, name, month, owner_ids)
        except BizError:
            errors.append("未能核实人员名单。")
    if len(owner_ids) > 1:
        return f"当前可见记录中有多位负责人同名为“{_table_cell(name)}”。请补充项目名称或人员编号，未合并统计。"
    if not results:
        return "\n\n".join(errors)
    if not owner_ids:
        return "\n\n".join([*errors, f"在 {month} 的可见任务及可查名单中未能匹配“{_table_cell(name)}”，"
                                      "不能据此判断其是否在职或任务为零。请核对姓名或补充项目名称。"])
    total = sum(row[0] for row in results.values())
    done = sum(row[1] for row in results.values())
    header = f"**{_table_cell(name)} · {month}**"
    title = "可见任务合计" if len(results) == 2 else "已核实部分"
    lines = [f"{header}　{title} **{total} 项**，已完成 {done} 项，未完成 {total - done} 项。",
             "| 来源 | 任务 | 已完成 | 未完成 | 其中跨月 |\n| --- | ---: | ---: | ---: | ---: |\n" +
             "\n".join(f"| {label} | {n} | {d} | {n-d} | {carry} |" for label, (n, d, carry, _) in results.items())]
    if total:
        lines.append(f"完成率 {done / total:.1%}，按已完成数除以已核实任务数计算。")
    else:
        lines.append("没有可计入的任务，完成率不适用。")
    if engineer:
        counts = (engineer["operations_count"], engineer["key_count"])
        if len(results) == 2 and counts == tuple(item[0] for item in results.values()):
            lines.append("已在技术部工程师月表中核对到该负责人，两类任务数与项目明细一致。")
        else:
            lines.append(f"技术部工程师月表另列运营项目 {counts[0]} 项、重点项目 {counts[1]} 项，"
                         "与当前可核实明细的范围或数量有差异，未推算不可见任务的完成情况。")
    if results.get("运营项目", (0, 0, 0, 0))[3]:
        lines.append(f"另有 {results['运营项目'][3]} 条未生效运营记录，未计入任务数。")
    lines.extend(errors)
    lines.append(f"按 {today()} 的状态统计。运营按计划月份，重点项目按计划完成日期，均含上月及更早延续的任务。"
                 "不含一般项目、已结项的重点项目和任务下的阶段节点。")
    return "\n\n".join(lines)


_ENGINEER_MONTH = re.compile(r"(?<![\d年/-])" + _MONTH + r"(?![\d/-])")
_ENGINEER_NAMES = re.compile(
    r"(?:技术(?:服务)?部?)?工程师(?:名单)?(?:分别是|包括|名单为|有|为|是|如下)?[：:(（]?"
    r"(?P<names>[\u4e00-\u9fff·、,，]+?)(?=[。；;）)]|在(?:运营|重点|一般)项目|(?:的)?\d+月|$)")
_ENGINEER_FIELDS = ("operations_count", "key_count", "general_count", "completed_count")


def _engineer_query(text):
    if len(text) > 500 or not all(word in text for word in ("工程师", "运营项目", "重点项目", "一般项目", "任务")):
        return None
    if not re.search("多少|几项|几件|总数|合计|汇总|统计|完成情况", text):
        return None
    # 明细、指定项目、状态过滤或后续操作交给支持这些条件的正常业务工具。
    if re.search(r"单独|只看|仅看|仅限|不含|排除|不要|逾期|未审核|截止|截至|明细|清单|新建|"
                 r"创建|删除|修改|变更|标记|提醒|通知|催办|导出|下载|生成|发给|发送|"
                 r"工单|帮我布置|帮我安排|项目ID|Word|Excel|PDF|上月|今年|去年", text, re.I):
        return None
    periods = list(_ENGINEER_MONTH.finditer(text))
    if len(periods) != 1:
        return None
    match = periods[0]
    month = match["iso"] or f"{match['year'] or today().year}-{int(match['month'] or match['short']):02d}"
    match = _ENGINEER_NAMES.search(text)
    if not match:
        return None
    names = list(dict.fromkeys(re.split(r"[、,，]", match["names"])))
    if len(names) > 30 or not all(re.fullmatch(r"[\u4e00-\u9fff·]{2,12}", name) for name in names):
        return None
    return month, names


def _engineer_sources(month, matched, p, executor):
    """仅在个人可见的运营明细与工程师月表人数及数量吻合时再拆分任务来源。"""
    limited = "运营项目的来源明细未完整核实，未推算公司安排和自行安排各自的数量。"
    if not p.has_menu("operations"):
        return limited
    try:
        data = _read(executor, p, "operations.monthly_plan", month=month)
    except BizError:
        return limited
    stats = ops.task_stats(data["items"])
    if stats != data["stats"]:
        return limited
    groups = defaultdict(list)
    for row in data["items"]:
        if row["approval_status"] == "approved":
            groups[row["owner_id"]].append(row)
    sources = []
    for person in matched:
        tasks = groups[person["user_id"]]
        if len(tasks) != person["operations_count"] or any(t["source"] not in ops.SOURCE_LABELS for t in tasks):
            return limited
        sources.extend(tasks)
    counts = []
    for source in ("company", "self", "project_plan"):
        tasks = [t for t in sources if t["source"] == source]
        done = sum(t["status"] == "done" for t in tasks)
        counts.append(f"{ops.SOURCE_LABELS[source]} {len(tasks)} 项（已完成 {done} 项）")
    return "上述运营任务中，" + "、".join(counts) + "。重点和一般项目按负责人统计，月表未区分派单来源。"


def _engineers(month, names, p, executor, by_source):
    if not p.has_menu("technical_orders") or not (can_view_team(p) or p.can("technical_orders:department")):
        return "当前账号没有技术工程师月表的汇总权限，无法核实指定人员三类项目的全部任务和完成情况。"
    try:
        data = _read(executor, p, "technical_orders.engineer_monthly_orders", month=month)
    except BizError:
        return "当前未能读取技术工程师月表，请核对账号授权和统计月份。"
    roster = defaultdict(list)
    for row in data["people"]:
        roster[row["name"]].append(row)

    table = ["| 负责人 | 运营 | 重点 | 一般 | 合计 | 已完成 | 未完成 | 完成率 |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    matched, notes = [], []

    def append(name, operations, key, general, done):
        total = operations + key + general
        rate = f"{done / total:.1%}" if total else "不适用"
        table.append(f"| {_table_cell(name)} | {operations} | {key} | {general} | {total} | {done} | {total - done} | {rate} |")

    for name in names:
        rows = roster[name]
        if len(rows) != 1:
            notes.append(f"“{_table_cell(name)}”" + ("存在同名人员，请补充人员编号。" if rows else "未匹配工程师名单。"))
            continue
        person = rows[0]
        counts = [person.get(k) for k in _ENGINEER_FIELDS]
        if not all(type(n) is int and n >= 0 for n in counts) or counts[-1] > sum(counts[:3]):
            notes.append(f"“{_table_cell(name)}”的月表数量未核实。")
            continue
        append(name, *counts)
        matched.append(person)
    title = f"**{month} 技术工程师项目任务** · 当前账号获授权的工程师月表"
    if not matched:
        return title + "\n\n" + "".join(notes) + "无法核实任务数，未按零计算。"
    counts = [sum(row[k] for row in matched) for k in _ENGINEER_FIELDS]
    total, done = sum(counts[:3]), counts[-1]
    if len(matched) > 1:
        append("已核实合计" if notes else "合计", *counts)
    result = [title, f"已核实 {len(matched)} 人，共 **{total} 项**，已完成 {done} 项，未完成 {total - done} 项。",
              "\n".join(table)]
    if notes:
        result.append("".join(notes) + "以上人员未计入合计。")
    if by_source:
        result.append(_engineer_sources(month, matched, p, executor))
    result.append(f"截至 {today()} 的完成状态。运营项目按审核生效的计划月份，重点和一般项目按计划完成日，"
                  "均含跨月延续任务。未计入已作废的运营任务、已结项的重点和一般项目、阶段子节点或企微工单。")
    return "\n\n".join(result)


def answer(message, history, p, executor):
    """只处理范围明确的月度读取，额外操作和复合需求仍走原工具流程。"""
    compact = re.sub(r"\s+", "", message)
    if engineer_query := _engineer_query(compact):
        return _engineers(*engineer_query, p, executor, by_source=bool(re.search("自己|公司安排|自行", compact)))
    text = re.sub(r"[，,。？！!?]", "", compact)
    if len(text) > 145:
        return None
    text = _PREFIX.sub("", text, count=1)
    match = _MONTHLY.fullmatch(text) or _BY_OWNER.fullmatch(text)
    if not match:
        return None
    month = match["iso"] or f"{match['year'] or today().year}-{int(match['month'] or match['short']):02d}"
    if match.re is _BY_OWNER:
        if re.search("提醒|通知|发送|催办|安排|创建|发布|提交|填写|修改|删除|同事|所有人|全公司|上月|去年|今年", match["name"]):
            return None
        return _by_owner(month, match["name"], p, executor)
    try:
        return _monthly_plan(_read(executor, p, "operations.monthly_plan", month=month))
    except BizError as exc:
        if exc.http_status == 403:
            return "当前账号没有可查看的运营月度任务表，请核对项目团队和任务分区权限。"
        return "本次未能核实运营月度任务表，请稍后重新查询。"
