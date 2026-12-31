"""小聚经营数据问答。签约、回款、开票、项目日收入和账务凭证分别按原业务授权读取。"""
import re
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from app.core.db import SessionLocal
from app.core.response import BizError, bad_request, forbidden
from app.core.timeutil import TZ, month_of, month_range, prev_month, today
from app.services import xiaoju_business, xiaoju_pdf_report, xiaoju_workspace
from app.services.xiaoju_tools import redact


def _amount(value):
    if value is None:
        return "待核实"
    n = Decimal(str(value))
    return f"{n:,.2f}" if n.as_tuple().exponent >= -2 else f"{n:,f}"


def _clean(value):
    return re.sub(r"\s+", " ", redact(str(value or "未填写"))).strip().replace("|", "｜").replace("<", "＜").replace(">", "＞")


def _source(data):
    source = data.get("source") or {}
    if not source.get("revision"):
        return "演示数据" if data["_mode"] == "mock" else "工作台台账"
    stamp = source.get("synced_at")
    time = datetime.fromisoformat(stamp).astimezone(TZ).strftime("%Y-%m-%d %H:%M") if stamp else "时间待核实"
    warning = " · 最近同步需核对" if source.get("stale") else ""
    return f"固定经营工作簿 · 版本 {source['revision']} · {time}{warning}"


def _read(tools, op, *, path=None, body=None, **query):
    receipt = tools.business.execute(op, {"path": path or {}, "query": query, "body": body})
    if not receipt.get("ok"):
        raise bad_request("没有取得有效业务回执")
    if receipt.get("data_truncated"):
        receipt = xiaoju_business.read_result(receipt["result_id"], tools.user_id, full=True)
    data = receipt["data"]
    if not isinstance(data, dict):
        raise bad_request("业务明细结构无法核实")
    return {**data, "_mode": receipt["data_mode"]}


def _pages(fetch):
    result = fetch(1)
    if result.get("active") is False:
        return result
    rows = list(result["items"])
    total = result["total"]
    revision = (result.get("source") or {}).get("revision")
    page = 1
    while len(rows) < total:
        page += 1
        if page > 100:
            raise bad_request("记录较多，请缩小统计期间")
        more = fetch(page)
        if (more.get("total") != total or not more.get("items") or more.get("page") != page
                or (more.get("source") or {}).get("revision") != revision):
            raise bad_request("分页期间来源发生变化，请重新查询")
        rows.extend(more["items"])
    if len(rows) != total or len({row["id"] for row in rows}) != total:
        raise bad_request("明细与合计不一致，请重新查询")
    return {**result, "items": rows}


def _sum(rows, field):
    values = [Decimal(str(row[field])) for row in rows if row.get(field) is not None]
    return sum(values) if values else None


def _signing(tools, start, end, annual, detail):
    from app.services import business_workbook, operations_performance
    # 同一通用接口的其它视图可用时，目录会移除未授权的 contracts 参数。应先解释真实的来源限制。
    with SessionLocal() as db:
        p = xiaoju_business.principal(tools.user_id)
        if not p.has_menu("contracts"):
            raise forbidden("当前账号未开通经营业绩，请联系管理员核对菜单授权")
        source = operations_performance._fixed_source(db)
        if source and not business_workbook.can_access_view(p, source.config, "contracts"):
            raise forbidden("当前账号可见经营业绩入口，但未获固定经营工作簿的签约数据查看权限，请管理员核对来源授权")

    data = _pages(lambda page: _read(tools, "business_workbook.page", path={"view": "contracts"},
                                    start=str(start), end=str(end), year=str(start.year), page=page, size=100))
    if data["active"]:
        rows = data["items"]
        if not all(str(start) <= r["date_value"] <= str(end) for r in rows):
            raise bad_request("签约明细与期间不符")
        summary = data["summary"]
        if any(_amount(_sum(rows, field)) != _amount(summary[field]["value"])
               for field in ("amount", "received", "outstanding")
               if rows or summary[field]["value"] not in (None, "0.00")):
            raise bad_request("经营业绩明细与合计不一致，请重新核对")
    else:
        data = _pages(lambda page: _read(tools, "contracts.list_contracts", sign_from=str(start),
                                        sign_to=str(end), page=page, page_size=300))
        rows = [{**row, "outstanding": row["receivable"], "owner": row["owner_name"],
                 "date_value": row["sign_date"]} for row in data["items"] if row["status"] != 3]
    if not rows:
        return [("新签合同", ["该期间未查到当前账号可见的签约明细。", _source(data)], None)]
    lines = [f"按签订日筛选，共 {len(rows)} 条新签记录，金额 {_amount(_sum(rows, 'amount'))} 元。",
             f"这批合同当前累计已收 {_amount(_sum(rows, 'received'))} 元，未收 {_amount(_sum(rows, 'outstanding'))} 元。"
             "已收和未收取各自原字段，和当月全部合同实际到账分开统计。"]
    for field, label in (("amount", "签约金额"), ("received", "已收"), ("outstanding", "未收")):
        missing = sum(r.get(field) is None for r in rows)
        if missing:
            lines.append(f"{label}有 {missing} 条未列数值，合计仅含可核对金额。")
    if any(row.get("issues") for row in rows):
        lines.append("原表有待核对项，保留原值，未按差额倒推。")
    lines.append(_source(data))
    grid = None
    if detail:
        grid = (["签订日", "合同", "负责人", "金额", "已收", "未收"],
                [[r["date_value"], _clean(r.get("name")), _clean(r.get("owner")), _amount(r["amount"]),
                  _amount(r["received"]), _amount(r["outstanding"])] for r in rows], [14, 28, 13, 15, 15, 15])
    sections = [("新签合同", lines, grid)]
    if annual:
        for field, title in [("owner", "业务负责人"), ("region", "区域")]:
            groups = defaultdict(list)
            for row in rows:
                groups[_clean(row.get(field))].append(row)
            ranking = [(name, len(items), _sum(items, "amount"), _sum(items, "received"),
                        _sum(items, "outstanding")) for name, items in groups.items()]
            ranking.sort(key=lambda r: (r[2] is None, -(r[2] or 0), r[0]))
            notes = [f"按原表{title}分为 {len(ranking)} 组，未填写的单列。"]
            if ranking[0][2] is not None:
                notes.append(f"签约额最高组为 {ranking[0][0]}，金额 {_amount(ranking[0][2])} 元。")
            grid = ([title, "记录数", "签约额", "累计已收", "未收"],
                    [[name, count, _amount(amount), _amount(received), _amount(outstanding)]
                     for name, count, amount, received, outstanding in ranking], [26, 11, 21, 21, 21])
            sections.append((f"按{title}汇总", notes, grid))
    return sections


def _receivables(tools, period):
    summary = _read(tools, "receivables.summary", period=period)
    data = _pages(lambda page: _read(tools, "receivables.invoices", period=period, state="outstanding",
                                    page=page, size=100))
    items = data["items"]
    lines = [f"当月净开票 {_amount(summary['net_issued'])} 元，当月合同收款 {_amount(summary['contract_received'])} 元。"
             "两者涉及不同批次，不能直接相减计算月末余额。",
             f"全部月份当前已开票未核销余额 {_amount(summary['invoice_outstanding_now'])} 元，"
             f"当前逾期计划余额 {_amount(summary['plan_overdue_now'])} 元。"]
    grid = None
    if items:
        lines.insert(0, f"该月开具且当前仍未核销完的发票共 {len(items)} 张，当前未核销 {_amount(_sum(items, 'outstanding'))} 元。")
        grid = (["开票日", "客户", "净开票", "已核销", "未核销"],
                [[item["issued_on"], _clean(item["customer"]), _amount(item["net"]), _amount(item["allocated"]),
                  _amount(item["outstanding"])] for item in items], [15, 31, 18, 18, 18])
    else:
        lines.insert(0, "未查到该月开具且当前仍有未核销余额的发票。")
    lines.append("以上限已登记的开票回款台账，未覆盖未开票应收。台账仅提供当前核销状态，无法据此还原历史月末应收账款。")
    return [("应收账款核对", lines, grid)]


def _operating_income(tools, period):
    data = _read(tools, "business_workbook.operations_performance_view")
    report = data.get("report")
    n = int(period[-2:])
    if not report or str(report["year"]) != period[:4] or n not in report["months"]:
        return [("运营项目日收入", ["没有可核实的当月项目日收入汇总，未按零计算。"], None)]
    at = report["months"].index(n)
    total = report["summary"]["amounts"][at]
    rows = [[_clean(row["name"]), _amount(row["amounts"][at])] for row in report["projects"]]
    return [("运营项目日收入", [f"{period} 当前可见项目的整月日收入汇总 {_amount(total)} 元。采用最新月表，未截断至提问日，暂停来源按月表口径列示。"
                          "与合同回款、凭证收入可能有重叠，未叠加。"], (["项目", "月表金额"], rows, [70, 30]))]


def _vouchers(tools, period, end):
    from app.services.report_service import subject_map
    data = _pages(lambda page: _read(tools, "finance_data.vouchers", period=period, page=page, page_size=300))
    with SessionLocal() as db:
        mapping = subject_map(db)
    items = [r for r in data["items"] if r["voucher_date"] <= str(end) and "结转" not in (r["summary"] or "")]
    def balance(key, normal):
        rows = [r for r in items if r["subject_code"].startswith(tuple(mapping[key]))]
        return sum((Decimal(str(r[normal])) if r[normal] is not None else
                    -Decimal(str(r["credit" if normal == "debit" else "debit"])) for r in rows), Decimal(0)) if rows else None
    income = balance("income", "credit")
    cost = balance("cost", "debit")
    expense = balance("expense", "debit")
    lines = ["采用月报凭证科目映射，剔除结转，收入按贷方净额、成本费用按借方净额。"]
    if data["_mode"] == "mock" and items:
        lines.insert(0, "财务凭证接口处于演示模式，不作为公司真实财务结论。")
    if income is None:
        lines.append("未查到对应收入科目的凭证，营业收入待核实。")
    else:
        lines.append(f"账务营业收入 {_amount(income)} 元，营业成本 {_amount(cost)} 元，期间费用 {_amount(expense)} 元。")
        if cost is not None:
            lines.append(f"账务毛利 {_amount(income - cost)} 元。")
    return [("账务收入", lines, None)]


def _followups(tools, scope, include_cleared, revision, period=""):
    rows, facts, seen = [], None, set()
    while True:
        report = _read(tools, "business_workbook.collection_summary_report",
                       body={"scope": scope, "offset": len(rows), "limit": 300, "include_cleared": include_cleared,
                             "activity_period": period})
        if (report["facts"]["revision"] != revision or (facts is not None and report["facts"] != facts)):
            raise bad_request("跟进记录已更新，请重新核对后再生成报告")
        facts = report["facts"]
        for item in report["items"]:
            if item["id"] in seen:
                raise bad_request("跟进明细有重复，未输出不完整汇总")
            seen.add(item["id"])
            rows.append(item)
        if len(rows) == report["total_items"] == facts["total_items"]:
            return facts, rows
        if not report["items"] or len(rows) > 5000:
            raise bad_request("请按负责人或项目缩小跟进清单范围")


def _collections(tools, p, period, end, kind, detail_only=False):
    current = period == month_of(today())
    scope = "全部负责人" if p.can_view_all_business else "仅本人负责"
    data = _read(tools, "business_workbook.page", path={"view": "collections"},
                 size=1, unpaid_only=True)
    if not data["active"]:
        if not current:
            raise bad_request("未启用固定来源，不能用本月台账推断其他月份的实际到账")
        report = _read(tools, "collections.monthly_receipts", size=1)
        amount = (f"{report['count']} 笔，共 {_amount(report['amount'])} 元"
                  if report["count"] or p.can_view_all_business else "本人名下无匹配记录，无法推断公司金额")
        return [("合同回款", [f"当月登记到账{amount}。", f"{_source(report)} · {scope} · 未启用固定来源，未核实预估及跟进明细。"], None)]
    src = f"{_source(data)} · {scope}"
    if not data["overall_summary"]["count"]:
        return [("合同回款", ["当前范围没有匹配的回款记录，不能据此判断公司实收或预估金额。", src], None)]
    if current:
        actual = data["current_receipts"]
    else:
        monthly = _read(tools, "business_workbook.page", path={"view": "collections"}, basis="monthly",
                        period=period, end=str(end), size=1)
        if monthly["source"]["revision"] != data["source"]["revision"]:
            raise bad_request("到账数据已更新，请重新查询")
        actual = {"amount": monthly["summary"]["received"]["value"], "count": monthly["total"],
                  "status": monthly["sheet"]["receipt_status"]}
    lines = []
    if actual["amount"] is None:
        lines.append(f"{period} 实际到账尚无可核实的合计。")
    elif not p.can_view_all_business and actual["count"] == 0:
        lines.append(f"{period} 本人名下暂无匹配的到账记录，不能据此推断公司金额。")
    else:
        lines.append(f"{period} 已核实到账 {actual['count']} 笔，金额 {_amount(actual['amount'])} 元。")
    if actual["status"] in {"partial", "review"}:
        lines.append("原表尚有待核对项，已核实部分不能视为完整实收。")
    if current:
        for card in data["collection_cards"]:
            value = _amount(card["amount"]) + " 元" if card["available"] and card["amount"] is not None else "待核实"
            lines.append(f"{card['period']} 预估回款 {value}，未计入实收。")
    balance = data["overall_summary"]["outstanding"]["value"]
    lines.append(f"当前未收余额 {_amount(balance)} 元，跨签订年份合并，非历史月末余额。")
    if kind in {"tracking", "arrears", "each"}:
        lines.append("跟进情况取当前可见的最新记录，预计日与进度说明不作实际到账依据。")
    lines.append(src)
    sections = [("当月跟进总览" if kind == "tracking" else "合同回款", lines, None)]
    if kind not in {"tracking", "arrears", "each"}:
        return sections
    facts, rows = _followups(tools, "all", kind in {"tracking", "each"}, data["source"]["revision"],
                             period if kind == "tracking" else "")
    label = {"tracking": "未收、待核及有本月计划或跟进的合同", "arrears": "未收、待核及有计划或跟进的记录", "each": "全部可见合同"}[kind]
    if kind == "tracking":
        rows = [r for r in rows if r["outstanding"] is None or Decimal(r["outstanding"]) != 0
                or r["current_plan_amount"] is not None or r["period_activity"]]
        tracked = sum(bool(r["period_activity"]) for r in rows)
        lines.append(f"{label}共 {len(rows)} 条。{period} 有线上跟进记录 {tracked} 条，无本月线上记录 {len(rows) - tracked} 条。"
                     "按合同统计，预估缺失不影响跟进记录的核对。")
    else:
        lines.append(f"{label}共 {len(rows)} 条。已登记跟进 {facts['tracked_count']} 条，"
                     f"问题项 {facts['problem_count']} 条，未登记线上跟进 {facts['untracked_count']} 条。")
    if not rows:
        return [("逐项跟进明细", [f"{label}未查到匹配记录。", src], None)] if detail_only else sections
    detail, overdue, missing, priority = [], 0, 0, []
    for index, item in enumerate(rows, 1):
        amount = item["outstanding"]
        when = item.get("expected_on")
        positive = amount is not None and Decimal(str(amount)) > 0
        late = bool(positive and when and when < str(today()))
        overdue += int(late)
        missing += int(not item.get("next_step") and positive)
        state = [item["stage_name"], item["content"] or item["source_progress"] or "暂无进展记录"]
        if item["problems"]:
            state.append("问题　" + item["problems"])
        if item["updated_at"]:
            state.append("更新于 " + item["updated_at"])
        if kind == "tracking":
            events = item["period_activity"]
            activity = " · ".join(events) if events else "本月暂无线上跟进记录"
            state = [activity, "最新可见进度", *state]
        nxt = [item["next_step"] or "后续安排待补充"]
        if when:
            nxt.append("预计回款日 " + str(when))
        if late:
            nxt.append("预计日已过，待核对到账")
        if positive:
            priority.append((not late, not item["has_problem"], -Decimal(str(amount)), index))
        detail.append([str(index), _clean(item["name"]) + " / " + _clean(item["owner"]), _amount(item["month_received"]),
                       _amount(amount), _clean(" · ".join(state)), _clean(" · ".join(nxt))])
    grid = (["序号", "项目 / 负责人", "当月实收", "当前未收", "进展与问题", "下一步"],
            detail, [7, 19, 12, 13, 27, 22])
    entries = ("逐项跟进明细", [f"{label}共 {len(rows)} 条。", src], grid)
    if detail_only:
        return [entries]
    sections.append(entries)
    if kind == "each":
        return sections
    sections.append(("风险核对", [f"有未收余额且登记预计日已过 {overdue} 条。预计日期仅作跟进依据，不代表合同违约。"], None))
    if priority:
        refs = "、".join(str(item[-1]) for item in sorted(priority)[:5])
        sections.append(("建议优先核实", [f"先核对明细第 {refs} 条。按预计日期已过、问题标记和未收余额排序。"], None))
    sections.append(("回收安排", [f"有未收余额但缺少下一步的记录共 {missing} 条。建议负责人先核实对账、验收和发票资料，再确认付款节点。"
                                  "有争议的款项单独说明问题和需要协调的事项，取得实际到账凭据后再更新状态。"], None))
    return sections


def _markdown(title, period, sections, has_file):
    parts = [f"**{title}** · {period} · 金额单位为元"]
    for heading, paragraphs, grid in sections:
        parts.append(f"**{heading}**\n" + "\n".join(paragraphs))
        if grid:
            headers, rows, widths = grid
            limit = 6 if has_file else len(rows)
            lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
            for row in rows[:limit]:
                lines.append("| " + " | ".join(str(v) for v in row) + " |")
            parts.append("\n".join(lines))
            if len(rows) > limit:
                parts.append(f"以上列出前 {limit} 条，完整 {len(rows)} 条见 PDF 明细。")
    return "\n\n".join(parts)


def _topic(text):
    if "应收账款" in text:
        return "receivable"
    if ("负责人" in text and "区域" in text and "业绩" in text
            and re.search("本年|今年", text)):
        return "annual"
    if re.search(r"[本上当]个?月", text) and re.search("新签|签约合同", text):
        return "sign"
    if "逐笔回款汇报" == text.strip("。！"):
        return "each"
    if re.search("欠费|欠款|回款", text):
        if re.search("跟进|汇款跟进", text) and re.search("当月|本月|这个月", text):
            return "tracking"
        if re.search("回收分析|欠费分析|欠款分析", text):
            return "arrears"
    if re.search("营收|营业收入", text) and re.search("经营分析|财报|经营报告|月报", text):
        return "business"
    return None


def _prior(history):
    for turn in reversed(history or []):
        if turn.get("role") != "user":
            continue
        text = turn.get("content", "").strip()
        if re.fullmatch(r"(?:是|要|请用)?pdf[！!。]?", text, re.I) or re.search(r"改名|重命名", text):
            continue
        return text
    return ""


def _rename(tools, name):
    candidates = [r for r in xiaoju_workspace.list_files(tools.user_id, tools.session_id)
                  if r["path"].lower().endswith(".pdf") and "/" not in r["path"]]
    if not candidates:
        return "当前对话没有可供改名的 PDF，请先生成或选择报告。"
    latest = max(candidates, key=lambda f: f["modified"])
    content, _ = xiaoju_workspace.read_file(tools.user_id, tools.session_id, latest["path"])
    if not content.startswith(b"%PDF-"):
        return "原件无法确认为 PDF，未生成副本。"
    name = re.sub(r"\.pdf$", "", name.strip("「」“” 。"), flags=re.I)
    if latest["path"] == name + ".pdf":
        return f"当前 PDF 已命名为《{_clean(name)}》。"
    saved = xiaoju_pdf_report.publish(tools, name, content)
    return f"已按新名称生成《{saved}》，内容与原件一致。原件仍保留。"


_REPORT_TERMS = re.compile(
    r"不创建或修改业务记录|不创建|不修改|不导出|不要文件|无需导出|不用生成|帮我|给我|查一下|查询|核对|看看|请|只|对|把|从|"
    r"本年度|今年|本月|上个月|上月|当月|这个月|业务负责人|负责人|区域|业绩|经营|财报|营收|营业收入|签约|新签|"
    r"合同|回款|汇款|欠费|欠款|应收账款|未收|已收|逐笔|跟进|总金额|金额|数量|情况|数据|"
    r"根据|做一个|一份|标准|如何|回收|汇总|给出|统计|说明|进行|分析|逐项|明细|生成|制作|报告|月报|"
    r"汇报|输出|导出|文件|格式|形式|结果|及|与|和|并|以|的|pdf|[，、,。；;！!?？\s]", re.I)


def answer(message, history, p, tools):
    """明确的只读经营请求走稳定口径，其他问题继续使用工具对话。"""
    text = message.strip()
    if len(text) > 220:
        return None
    rename = re.fullmatch(r"(?:上述|上面|刚才|上一个|这份)?\s*(?:pdf|报告|文档)(?:文件)?(?:改名|重命名)(?:为|成)\s*(.{1,64})", text, re.I)
    prior = _prior(history)
    if rename and _topic(prior):
        if re.search(r"[，,。！!？?]|发送|同步|上传|删除", rename[1]):
            return None
        return _rename(tools, rename[1])
    revision = (re.match(r"上(?:面|述)", text) and re.search(r"每一?条记录", text)
                and "跟进" in text and re.search("重新输出|重新生成", text) and _topic(prior) == "tracking")
    again = bool(re.fullmatch(r"(?:是|要|请用)?pdf[！!。]?", text, re.I))
    if again or revision:
        text = prior
    topic = _topic(text)
    if not topic:
        return None
    # 未识别的筛选词可能是客户、区域或负责人。不能把有限定的提问悄悄扩大为全量报表。
    if _REPORT_TERMS.sub("", text) or (topic in {"business", "arrears", "tracking"} and re.search("上个?月", text)):
        return None
    if topic == "receivable" and not re.search(r"[本上当]个?月", text):
        return None
    pdf = bool((again or revision or re.search(r"pdf", text, re.I)) and not re.search("不导出|不用生成|不要文件|无需导出", text))
    day = today()
    period = prev_month(month_of(day)) if re.search("上个?月", text) else month_of(day)
    start, end = month_range(period)
    end = min(end, day)
    if topic == "annual":
        start = start.replace(month=1)
    title = {"annual": "年度负责人及区域业绩分析", "sign": "新签合同与回款汇总" if "回款" in text else "新签合同汇总",
             "tracking": "当月欠费跟进汇报" if revision else "当月回款跟进分析",
             "arrears": "欠费回收分析", "each": "逐笔回款汇报",
             "business": "营收经营分析", "receivable": "应收账款"}[topic]
    sections, problems = [], []

    def include(label, load):
        try:
            sections.extend(load())
        except BizError as exc:
            error = _clean(exc.message)
            if exc.http_status == 403 and "来源授权" not in error:
                error = "当前账号未获授权"
            problems.append(f"{label}未核实，{error}。")

    if topic in {"sign", "annual", "business"}:
        include("新签合同", lambda: _signing(tools, start, end, topic == "annual", bool(re.search("明细|逐项", text))))
    if topic == "business":
        include("运营日收入", lambda: _operating_income(tools, period))
        include("账务营业收入", lambda: _vouchers(tools, period, end))
    if topic in {"business", "arrears", "each", "tracking"} or (topic == "sign" and "回款" in text and "明细" not in text):
        include("回款", lambda: _collections(tools, p, period, end, topic, revision))
    if topic == "receivable":
        include("应收账款", lambda: _receivables(tools, period))
    if not sections:
        return "waiting_input", "\n".join(problems)
    if problems:
        sections.append(("待核实范围", problems, None))
    label = f"{start} 至 {end}" if topic != "business" else f"{period} · 签约与实收截至 {end}"
    if topic == "each" and any(grid and len(grid[1]) > 30 for _, _, grid in sections):
        pdf = True
    if pdf:
        try:
            content = xiaoju_pdf_report.render(title, label, sections)
            filename = xiaoju_pdf_report.publish(tools, period + " " + title, content)
        except (BizError, RuntimeError, OSError):
            return _markdown(title, label, sections, False) + "\n\nPDF 未能生成，请稍后重试。"
    result = _markdown(title, label, sections, pdf)
    if revision:
        result += "\n\n按逐项跟进要求重排，只保留明细和来源。" + ("“每三条”按“第三条”理解。" if "每三条" in message else "")
    if pdf:
        result += f"\n\n已生成可预览的《{filename}》。"
    return result
