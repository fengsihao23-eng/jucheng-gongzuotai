"""按工作台权限做跨模块经营检查。全部查询留回执，报告与跟进建议不触发业务写入。"""
import re
from datetime import datetime
from decimal import Decimal

from app.core.response import BizError, bad_request
from app.core.timeutil import TZ, today
from app.services import xiaoju_business as business
from app.services.xiaoju_tools import redact


def _requested(message):
    # 仅接管明确的当日综合检查，不覆盖指定期间、单项业务和具体办理指令。
    text = re.sub(r"\s+", "", message)
    if re.search(r"昨天|昨日|上周|上月|去年|明天|20\d{2}[-年/]\d|\d+月\d+日|提示词|模板|不要查询|不要读取", text):
        return False
    if not re.search(r"(?:全面|综合|跨模块|全盘|全方位)(?:经营|管理|业务|工作){1,3}(?:检查|体检|盘点|巡检|核查)", text):
        return False
    return sum(word in text for word in ("审批", "待办", "重点项目", "运营任务", "回款", "商机", "利润")) >= 3


def _text(value):
    return re.sub(r"\s+", " ", redact(str(value or ""))).strip().replace("|", "｜") or "未提供"


def _stamp(value):
    return datetime.fromisoformat(value).astimezone(TZ).strftime("%m-%d %H:%M") if value else "时间待核实"


def _money(amount):
    if amount is None:
        return "待核实"
    value = Decimal(str(amount))
    return f"{value:,.2f} 元" if value.as_tuple().exponent >= -2 else f"{value:,f} 元"


def _source(row):
    wb = row.get("source") or {}
    if isinstance(wb, dict) and wb:
        note = "固定工作簿 · " + _stamp(wb.get("synced_at"))
        return note + (" · 可能已过期" if wb.get("stale") else "")
    return {"live": "业务系统", "local": "工作台记录", "mock": "演示数据"}.get(row["_mode"], "来源待核实")


def _columns(**fields):
    return [{"key": key, "title": title} for key, title in fields.items()]


_SUMMARY = _columns(area="检查项", outcome="当前可见结果", source="来源与范围")
_ACTIONS = _columns(priority="顺序", area="模块", name="事项", owner="负责人", due="相关日期",
                    reason="核对依据", amount="涉及金额", action="建议下一步")


class _Review:
    def __init__(self, principal, tools):
        self.p = principal
        self.tools = tools
        self.day = today()
        self.month = self.day.strftime("%Y-%m")
        self.facts = []
        self.actions = []
        self.unavailable = []
        self.demos = []
        self.notes = []
        self.counts = {}
        self.projects = {}
        self.missing = []
        self.personal = not principal.can_view_all_business
        self.owner_scope = "仅本人负责" if self.personal else "全部负责人"

    def read(self, key, path=None, **query):
        receipt = self.tools.business.execute(key, {"path": path or {}, "query": query})
        if not receipt.get("ok"):
            raise bad_request("未获得有效业务回执")
        # 回执卡只展示前 12 行，据此统计会漏掉负责人、预警和跨月任务。
        if receipt.get("data_truncated"):
            receipt = business.read_result(receipt["result_id"], self.p.id, full=True)
        return {**receipt["data"], "_mode": receipt["data_mode"]}

    def add(self, area, outcome, data, scope=""):
        if data["_mode"] == "mock":
            self.demos.append(area)
        source = _source(data) + (" · " + scope if scope else "")
        self.facts.append(dict(area=area, outcome=outcome, source=source))

    def follow(self, priority, area, name, owner, due, reason, action, amount=None):
        self.actions.append(dict(rank=priority, area=area, name=_text(name), owner=_text(owner),
                                 due=str(due or "未提供"), reason=reason, action=action, value=amount))

    def notices(self):
        data = self.read("notify.my_notifications", unread=True, page_size=1)
        self.add("站内通知", f"本人未读 {data['unread']} 条", data, "站内信箱")

    def todos(self):
        data = self.read("wecom_personal.sync_status")
        if not data.get("bound"):
            self.notes.append("企业微信个人连接未绑定，个人待办未核实")
            self.add("企业微信待办", "个人连接未绑定，无法核对待办", data, "本人")
            return
        if any(c.get("service") == "todo" and c.get("last_result") == "failed" for c in data.get("counts", [])):
            self.notes.append("个人待办最近同步失败，数量未核实")
            self.add("企业微信待办", "个人待办最近同步失败，无法判断是否有待办", data, "本人")
            return
        if not data.get("last_sync_at"):
            self.notes.append("企业微信个人待办未同步")
            self.add("企业微信待办", "尚无同步时间，未核实待办", data, "本人")
            return
        items = self.read("wecom_personal.sync_items", service="todo", limit=100)
        self.add("企业微信待办", f"读到 {len(items['items'])} 条待办记录，包含不同状态",
                 items, f"本人最近 100 条 · 同步于 {_stamp(data['last_sync_at'])}")

    def approvals(self):
        data = self.read("notify.my_approvals")
        rows = data["items"]
        pending = sum(t["status"] == "审批中" for t in rows)
        failed = [t for t in rows if t.get("register") == "登记失败待人工"]
        channels = {"callback": "企微回调", "reconcile": "企微补查", "mock": "演示录入"}
        sources = {channels.get(t.get("received_via"), "来源待核实") for t in rows}
        scope = "个人中心最近 30 单" + (" · " + "、".join(sorted(sources)) if sources else "")
        self.add("本人提交的审批", f"本次返回 {len(rows)} 单，其中 {pending} 单审批中，{len(failed)} 单登记失败",
                 data, scope)
        for item in failed:
            source = channels.get(item.get("received_via"), "来源待核实")
            self.follow(1, "审批", item.get("subject") or item["type"], self.p.user.name, None,
                        f"{source}，登记失败待人工", "核对审批状态与登记回执，避免重复登记")

    def key_projects(self):
        data = self.read("market.board", scope="key")
        stats = data["summary"]
        self.add("重点项目", f"{stats['count']} 项，预警 {stats['alert_count']} 项，本周未反馈 {stats['unreported']} 项",
                 data, "当前跟进中的项目")
        for row in data["projects"]:
            self.projects[row["project_code"]] = row
            if not (row["alert"] or row["needs_feedback"] or not row["reported_this_week"]):
                continue
            flags = []
            if row["alert"]:
                flags.append("看板预警")
            if row["delayed_nodes"]:
                flags.append(f"{row['delayed_nodes']} 个节点延期")
            if row["needs_feedback"]:
                flags.append(f"{row['needs_feedback']} 项任务待反馈")
            if not row["reported_this_week"]:
                flags.append("本周未反馈")
            self.follow(1 if row["alert"] else 2, "重点项目", row["name"],
                        row["market_owner_name"] or row["owner_name"], row.get("current_node_plan"),
                        "，".join(flags), "核对当前节点和推进计划" if row["alert"] else "更新本周进展")

    def operations(self):
        data = self.read("operations.monthly_plan", month=self.month)
        stats = data["stats"]
        own = sum(r["owner_id"] == self.p.id and r["approval_status"] == "approved" and r["status"] != "done"
                  for r in data["items"])
        self.notes.append(f"本月运营任务中，你负责的未完成事项有 {own} 项，待你审核 {len(data['review_inbox'])} 项")
        self.add("运营任务", f"生效 {stats['total']} 项，完成 {stats['done']} 项，未完成 {stats['pending']} 项"
                 f"（本人 {own} 项），当前逾期 {stats['overdue']} 项，待本人审核 {len(data['review_inbox'])} 项",
                 data, f"{self.month} 月度计划 · 含跨月")
        self.counts = {"按时完成": stats["on_time"], "逾期完成": stats["late_done"],
                       "完成日期待核": stats["unknown_done"], "未完成": stats["pending"]}
        for row in data["items"]:
            name = f"{row['project_name']} / {row['title']}"
            if row.get("can_review"):
                self.follow(1, "运营审核", name, self.p.user.name, row["due_date"], "待本人审核", "核对任务要求后给出审核意见")
            if row["approval_status"] != "approved" or row["status"] == "done":
                continue
            flags = [label for label, flag in (("任务或节点逾期", row["overdue"]), ("受阻", row["status"] == "blocked"),
                    ("待反馈", row["needs_update"]), ("跨月", row["carryover"])) if flag]
            priority = 0 if row["overdue"] else 1 if row["status"] == "blocked" or row["needs_update"] else 2
            self.follow(priority, "运营任务", name, row["owner_name"], row["due_date"],
                        "，".join(flags) or "尚未完成", "核对阻塞原因和下次跟进日期" if priority < 2 else "按计划检查节点进展")

    def collections(self):
        data = self.read("collections.collection_board", state="open", size=100)
        scope = self.owner_scope
        if data.get("source_mode") != "workbook":
            scope += " · 固定来源未启用，读取回款台账"
        if self.personal and (data.get("overall_summary") or {}).get("count") == 0:
            self.missing.append("回款")
            self.add("合同回款", "本人名下无匹配记录，无法推断公司回款金额", data, scope)
            return
        actual = data.get("month_received")
        if actual is None:
            actual = self.read("collections.monthly_receipts", size=1)
        result = [f"本月已回款 {_money(actual.get('amount') if actual.get('available', True) else None)}"]
        if self.personal and actual.get("count") == 0:
            result = ["本人本月暂无可见实收记录，无法推断公司实收"]
        for card in data.get("collection_cards", []):
            result.append(f"{card['period']} 预估 {_money(card.get('amount') if card.get('available') else None)}")
        rows = data["items"]
        if self.personal and not data["total"]:
            result.append("本人名下暂无可见未收记录")
        else:
            result.append(f"未收清单 {data['total']} 条" + (f"，核对前 {len(rows)} 条" if data["total"] > len(rows) else ""))
        self.add("合同回款", "，".join(result), data, scope)
        for row in rows:
            follow = row.get("followup") or {}
            due = follow.get("expected_on") or row.get("due_on")
            reasons = []
            if row.get("overdue"):
                reasons.append("逾期未收")
            if follow.get("has_problem"):
                reasons.append("跟进记录标记困难")
            if follow.get("state") == "pending" or row.get("pending_reply"):
                reasons.append("回款跟进待回复")
            if reasons:
                self.follow(0 if row.get("overdue") else 1, "合同回款", row.get("name") or row.get("contract_name"),
                            row.get("owner") or row.get("owner_name"), due, "，".join(reasons), "复核未收余额与预计回款日期",
                            row.get("outstanding"))

    def opportunities(self):
        data = self.read("business_workbook.page", path={"view": "opportunities"}, size=100)
        scope = self.owner_scope
        if not data["active"]:
            scope += " · 固定来源未启用，读取商机台账"
            data = self.read("opportunities.list_", page_size=100)
        if data.get("warning"):
            self.add("商机", "来源子表不可用，数量待核实", data, self.owner_scope)
            return
        if self.personal and not data["total"]:
            self.missing.append("商机")
        outcome = ("本人名下无匹配记录，无法推断公司商机数量" if self.personal and not data["total"]
                   else f"可见 {data['total']} 条")
        if len(data["items"]) < data["total"]:
            outcome += f"，核对前 {len(data['items'])} 条"
        self.add("商机", outcome, data, scope)
        for item in data["items"]:
            due = item.get("expected_sign_date")
            if due and due < str(self.day) and item.get("status") == "open":
                self.follow(1, "商机", item.get("name"), item.get("owner_name"), due,
                            "预计签约日已过，商机仍开放", "核对签约进展和预计签约日期")

    def profit(self):
        data = self.read("reports.profit", start=f"{self.month}-01", end=str(self.day))
        kpi = data["kpi"]
        self.add("项目利润", f"可见 {len(data['rows'])} 项，低毛利预警 {kpi['low_margin_count']} 项",
                 data, "本月截至今天 · 毛利率按项目累计口径")
        for row in data["rows"]:
            if not row["low_margin"]:
                continue
            project = self.projects.get(row["project_code"])
            name = row["name"]
            reason = "项目累计毛利率低于预警线"
            if project:
                reason += "，重点项目看板" + ("也有预警" if project["alert"] else "未预警")
            self.follow(1, "项目利润", name, project.get("owner_name") if project else None, None,
                        reason, "核对项目收入、成本与归集口径")

    def run(self):
        for area, fetch in [("站内通知", self.notices), ("企业微信待办", self.todos), ("本人提交的审批", self.approvals),
                            ("重点项目", self.key_projects), ("运营任务", self.operations), ("合同回款", self.collections),
                            ("商机", self.opportunities), ("项目利润", self.profit)]:
            try:
                fetch()
            except BizError as error:
                denied = error.http_status == 403
                if denied:
                    self.unavailable.append(area)
                else:
                    self.notes.append(f"{area}读取失败，未纳入判断")
                self.facts.append(dict(area=area, outcome="未获授权，未计入" if denied else "未能核实，请稍后重查",
                                       source="账号或项目范围限制" if denied else "接口未返回可用数据"))

    def report(self, message):
        # 只按原业务信号排序，无金额字段时保留空缺，不以预算或预估代替损失。
        self.actions.sort(key=lambda t: (t["rank"], -Decimal(str(t["value"] or 0)), t["due"], t["name"]))
        ordered = [{**row, "priority": i, "amount": _money(row["value"]) if row["value"] is not None else "—"}
                   for i, row in enumerate(self.actions, 1)]
        subtitle = "按逾期、异常、日常跟进排序，同级优先核对较大未收金额。相关日期取任务截止日、项目节点计划日或业务预计日期。"
        title = f"{self.day} 经营检查"
        text = [f"**{title}** · 当前账号可见范围"]
        if self.demos:
            text.append(f"**演示数据**包括{'、'.join(self.demos)}，这些模块的建议仅供演练。")
        if ordered:
            focus = ordered[0]
            text.append(f"优先核对 **{focus['name']}**。{focus['reason']}，建议{focus['action']}。")
        if self.unavailable:
            self.notes.append(f"{'、'.join(self.unavailable)}未获授权，未纳入判断")
        if self.missing:
            self.notes.append(f"{'、'.join(self.missing)}仅限本人负责，当前无匹配记录，不能据此推断全公司数据")
        if self.notes:
            text.append("\n".join(f"- {note}。" for note in self.notes))
        self.tools.render_table_artifact("经营检查结果", _SUMMARY, self.facts, "各模块独立授权，预估回款不计入实收。")
        if self.counts and sum(self.counts.values()):
            self.tools.render_chart_artifact("运营任务完成情况", "bar", list(self.counts),
                [{"name": "已生效任务", "data": list(self.counts.values())}], self.month + " · 含跨月任务", "项")
        elif self.projects:
            alerts = sum(bool(r["alert"]) for r in self.projects.values())
            self.tools.render_chart_artifact("重点项目预警情况", "bar", ["有预警", "无预警"],
                [{"name": "当前跟进", "data": [alerts, len(self.projects) - alerts]}], "按重点项目看板标记", "项")
        if ordered:
            caption = f"共 {len(ordered)} 项，展示前 {min(10, len(ordered))} 项。" + subtitle
            self.tools.render_table_artifact("风险与跟进建议", _ACTIONS, ordered[:10], caption)
        else:
            text.append("本次检查未提取到需要跟进的具体事项。")
        text.append("以上均为只读核对。未同步来源、派单、代填反馈、更正数据或发送通知。"
                    "如需办理，请指定事项与实际进展或处理决定，再核对执行单。")
        if re.search(r"(?:确认|同意|批准)(?:了)?(?:之后|后|前)[，, ]{0,2}(?:才能|才|再|不要|不得|不可|禁止)?(?:生成|出具|导出|制作)", message):
            text.append("按你的要求，待你确认后再生成文件。")
            return "\n\n".join(text)
        if re.search(r"(?:不用|无需|不要|别|禁止)(?:生成|制作|导出|提供)?(?:附件|文件|报告|Word|Excel)", message, re.I):
            return "\n\n".join(text)
        if not re.search(r"Excel|Word|xlsx|docx", message, re.I):
            return "\n\n".join(text)
        text.append("本次仅制作核对稿。确认办理后，需再次核对回执再出正式报告。")
        try:
            if re.search(r"Excel|xlsx", message, re.I):
                from app.services import xiaoju_office
                artifacts = [a for a in self.tools.artifacts if a["title"] != "风险与跟进建议"]
                if ordered:
                    artifacts.append({"type": "table", "title": "按负责人核对的待办明细", "columns": _ACTIONS,
                                      "rows": sorted(ordered, key=lambda t: (t["owner"], t["priority"])), "subtitle": subtitle})
                filename = xiaoju_office.publish(self.p.id, self.tools.session_id, title + "明细（核对稿）", "xlsx", "", artifacts)
                self.tools.documents.append(filename)
            if re.search(r"Word|docx", message, re.I):
                result = self.tools.create_office_document(title + "管理层汇报（核对稿）", "docx", "\n\n".join(text[1:]))
                if not result.get("ok"):
                    text.append("Word 核对稿生成失败。")
        except (BizError, OSError):
            text.append("文件未能全部生成，请核对下方文件列表。")
        return "\n\n".join(text)


def answer(message, history, p, tools):
    if not _requested(message):
        return None
    review = _Review(p, tools)
    review.run()
    return review.report(message)
