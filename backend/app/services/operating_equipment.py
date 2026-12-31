"""设备成本先取项目原账。两类企微审批仅补空缺月份，候选行不回写台账。"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re

from app.services import operating_approvals as oa


@dataclass(frozen=True)
class Payment:
    template: str
    number: str
    index: int
    day: date
    amount: Decimal
    payee: str
    references: frozenset[str]
    assignment_id: int | None

    @property
    def identity(self):
        # 沿用经营报表原有明细键，已移除的审批不会因升级重新计入。
        return f"assigned:{self.assignment_id}" if self.assignment_id else f"approval:{self.number}:{self.index}"

    @property
    def note(self):
        return f"{self.number} · 第 {self.index + 1} 项"


def candidate(approval, index, day, amount, assignment_id=None):
    fields = {str(k).strip(): v for k, v in ((approval.detail or {}).get("fields") or {}).items()}
    related = " ".join(oa.pick(fields, key) for key in ("关联申请单", "关联申请", "关联审批单号", "关联审批编号"))
    return Payment(approval.sp_name, approval.sp_no, index, day, amount,
                   oa.clean(oa.pick(fields, "对方账户名称", "收款人全称", "收款单位", "收款人")),
                   frozenset(re.findall(r"[a-zA-Z0-9_-]+", related)), assignment_id)


def linked(left, right):
    return left.number in right.references or right.number in left.references


def resolve(payments, primary, versions, add):
    """在单个项目内逐月处理。跨模板一对一核对，不合并同模板的独立付款。"""
    candidates, booked = payments
    purchases = defaultdict(list)
    seen = set()
    result = {"count": 0, "amount": Decimal("0.00"), "skipped": 0}
    included = defaultdict(list)
    for item in sorted(candidates, key=lambda r: (r.template != oa.PURCHASE, r.day, r.number, r.index)):
        if (item.number, item.index) in seen:
            continue
        seen.add((item.number, item.index))
        month = item.day.month
        history = versions.get(item.day.strftime("%Y-%m"))
        latest = history[0][0] if history else None
        reason = ""
        if month in primary:
            reason = "当月已有项目设备成本或人工录入"
        elif any(linked(item, row) for row in booked.get(item.amount, [])):
            reason = "关联的同额付款已计入其他支出科目"
        elif latest and "equipment" in latest.adjustments and item.identity not in (latest.equipment_basis or []):
            reason = "当月设备金额已由财务调整"
        else:
            # 明确关联单优先。无单号关联时，仅相同付款日、金额、收款人形成重复候选。
            matches = purchases[item.amount]
            if item.template == oa.PURCHASE:
                matches.append(item)
            else:
                prior = next((r for r in matches if linked(item, r)), None)
                if not prior and item.payee:
                    prior = next((r for r in matches if r.day == item.day and r.payee == item.payee), None)
                if prior:
                    reason = "与采购付款申请 " + prior.number + " 重合"
                    matches.remove(prior)
        posted = add(item.day, "equipment", item.amount, item.template, item.identity, item.note,
                     "assignment" if item.assignment_id else "auto", item.assignment_id,
                     fallback=True, withheld=reason)
        if posted:
            result["count"] += 1
            result["amount"] += item.amount
            included[month].append(item.identity)
        elif reason:
            result["skipped"] += 1
    return result, included
