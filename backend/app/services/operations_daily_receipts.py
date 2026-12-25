"""Read bank and QR receipt details without inferring money or project splits."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import unicodedata

from openpyxl.utils.cell import range_boundaries

from app.core.response import bad_request
from app.core.timeutil import today
from app.services import contract_workbook_source as workbook, finance_ledger_fields as finance

TITLES = {"bank": "收款记录明细表", "qr": "二维码收款记录明细表"}
TAB_NAMES = {
    "bank": re.compile(r"(20\d{2})年?"),
    "qr": re.compile(r"(20\d{2})年?\s*(?:中信(?:银行)?|中行|中国银行)?"),
}
HEADERS = {
    "bank": {"收款日期": "date", "收入金额": "amount", "收款银行": "account",
             "汇款公司": "payer", "摘要": "memo", "项目": "project"},
    "qr": {"收款日期": "date", "实收金额": "amount", "交易金额": "gross",
           "手续费": "fee", "备注": "memo", "项目": "project"},
}
PROJECT_ALIASES = {
    "智慧校园": ("智慧校园",),
    "一键报警": ("一键报警",),
    "OA无纸化办公": ("oa无纸化", "无纸化办公", "oa办公系统"),
    "阳光饭堂": ("阳光饭堂", "阳光智慧饭堂"),
    "英语听说": ("英语听说", "英语听力口语", "英语口语听说"),
    "体育综合": ("体育综合", "体育中考", "体育模拟测", "体育设备", "体育器材", "体育健康",
               "跳绳", "体测", "体质健康", "抽测服务", "模拟测服务"),
    "学科运营": ("学科运营", "学科项目"),
}
TOTAL = re.compile(r"(?:本[日月年]|年[度终]|总|累计|收款|金额|收入|实收(?:金额)?)?(?:小计|合计|汇总|总计)(?:[：:])?")
OTHER_RECEIPT = re.compile(r"往来款|内部划转|内部转账|售电.*不入公司账|转错.*已退回|样机押金退款")
CHANNEL_SETTLEMENT = re.compile(r"(?:全付通|晖腾|二维码|微信支付|财付通|易生支付).*(?:提现|清算)|"
                                r"(?:提现|清算).*(?:全付通|晖腾|二维码|微信支付|财付通|易生支付)")


@dataclass
class Receipt:
    source: str
    sheet_id: str
    sheet_name: str
    row: int
    received_on: date
    amount: Decimal
    project: str
    memo: str
    fingerprint: str
    project_id: int | None = None
    account: str = ""
    payer: str = ""

    def location(self):
        return {"source": self.source, "sheet": self.sheet_name, "row": self.row,
                "month": self.received_on.strftime("%Y-%m"), "project_ids": [self.project_id]}


def _receipt_key(on, amount, account, payer, memo, project):
    return json.dumps((on.isoformat(), str(amount), account, payer, memo, project),
                      ensure_ascii=False, separators=(",", ":"))


def _fingerprint(key, occurrence):
    return hashlib.sha256(f"{occurrence}:{key}".encode()).hexdigest()


def normalized(value):
    return unicodedata.normalize("NFKC", str(value if value is not None else "")).strip()


def tab_year(source, name):
    match = TAB_NAMES[source].fullmatch(normalized(name))
    return int(match[1]) if match else None


def selected_tabs(source, tabs):
    return [tab for tab in tabs if tab.get("type", "sheet") == "sheet" and
            (tab_year(source, tab.get("name")) or 0) >= 2024]


def english_c_end(project, memo):
    labels = (finance.header(project), finance.header(memo))
    english = PROJECT_ALIASES["英语听说"]
    if any(f"{alias}b端" in label for label in labels for alias in english):
        return False
    return any(label.startswith(f"{alias}c端") for label in labels for alias in english)


def project_candidates(projects, explicit, memo):
    label = finance.header(explicit)
    if label:
        exact = [key for key, name in projects if finance.header(name) == label]
        if exact:
            return exact
    text = finance.header(f"{explicit} {memo}")
    sports_label = "体育" in (label, finance.header(memo)) or any(
        re.match(r"体育\s*[-:：/]", normalized(value)) for value in (explicit, memo)
    )
    return [key for key, name in projects
            if any(alias in text for alias in PROJECT_ALIASES.get(name, ())) or
            (name == "体育综合" and sports_label) or
            (len(name) >= 4 and finance.header(name) in text)]


def headers(source, tab):
    required = {"date", "amount", "memo"} | ({"account", "payer"} if source == "bank" else {"project"})
    labels = {finance.header(label): field for label, field in HEADERS[source].items()}
    for row in tab["rows"][:10]:
        fields = [(labels[caption], index) for index, cell in enumerate(row["cells"])
                  if (caption := finance.header(workbook.cell_value(cell))) in labels]
        result = dict(fields)
        if required <= result.keys():
            if len(fields) != len(result):
                break
            return row["row"], result
    raise bad_request(f"「{TITLES[source]}」{tab['name']} 子表的日期、金额或明细表头有变化")


def raw_at(cells, col):
    if col is not None and col < len(cells):
        return cells[col]
    return None


def merged_fields(tab, header, positions):
    # Only a documented vertical merge carries a date or label into another row.
    lookup = {row["row"]: row["cells"] for row in tab["rows"]}
    inherited = {}
    for merge in tab.get("merges", []):
        left, top, right, bottom = range_boundaries(merge)
        if left == right and top > header and bottom > top and left - 1 in positions:
            anchor = raw_at(lookup.get(top, []), left - 1)
            for number in range(top + 1, bottom + 1):
                inherited[number, left - 1] = anchor
    return inherited


def report_rows(source, tabs, projects):
    counts, parsed, issues, occurrences = Counter(), [], [], Counter()
    project_names = dict(projects)
    for tab in tabs:
        tab_id, sheet_name = tab["id"], tab["name"]
        year = tab_year(source, sheet_name)
        header, columns = headers(source, tab)
        merge_columns = {columns[key] for key in ("date", "project") if key in columns}
        inherited = merged_fields(tab, header, merge_columns)
        for record in tab["rows"]:
            number, cells = record["row"], record["cells"]
            if number <= header:
                continue
            raw = {key: raw_at(cells, index) for key, index in columns.items()}
            if not any(workbook.occupied(value) for key, value in raw.items() if key != "date"):
                continue
            if all(label == finance.header(workbook.cell_value(raw.get(field)))
                   for label, field in (("收款日期", "date"), (finance.header("收入金额" if source == "bank" else "实收金额"), "amount"))):
                continue
            for key in ("date", "project"):
                if not workbook.occupied(raw.get(key)):
                    raw[key] = inherited.get((number, columns.get(key)))
            plain = {key: normalized(workbook.cell_value(value)) for key, value in raw.items()}
            if any(TOTAL.fullmatch(value) for value in plain.values()):
                counts["summary"] += 1
                continue
            counts["rows"] += 1
            memo, project = plain["memo"], plain.get("project", "")
            ids = project_candidates(projects, project, memo)
            location = {"source": source, "sheet": sheet_name, "row": number, "project_ids": ids}
            try:
                on = receipt_date(plain["date"], year)
                location["month"] = on.strftime("%Y-%m")
                amount = Decimal(finance.parse_money(plain["amount"]))
            except (ValueError, InvalidOperation):
                counts["invalid"] += 1
                issues.append({**location, "message": "收款日期或实收金额待核对"})
                continue
            text = f"{project} {memo}".strip()
            if (not amount or text == "测试" or OTHER_RECEIPT.search(text) or
                    CHANNEL_SETTLEMENT.search(f"{plain.get('payer', '')} {text}")):
                counts["excluded"] += 1
                continue
            if len(ids) == 1 and not (amount > 0 and re.search(r"退款|退回|退还", text)):
                project_id = ids[0]
                if source == "bank" and project_names[project_id] == "英语听说" and not english_c_end(project, memo):
                    # Retain the source fingerprint for reconciliation of historical rows.
                    project_id = None
                    counts["excluded"] += 1
            else:
                project_id = None
                counts["unassigned"] += 1
                reason = "项目归属待核对" if len(ids) != 1 else "退款说明与正向实收金额待核对"
                issues.append({**location, "message": reason})
            account, payer = plain.get("account", ""), plain.get("payer", "")
            key = _receipt_key(on, amount, account, payer, memo, project)
            occurrences[tab_id, key] += 1
            fingerprint = _fingerprint(key, occurrences[tab_id, key])
            parsed.append(Receipt(source, tab_id, sheet_name, number, on, amount, project[:500], memo[:1000],
                                  fingerprint, project_id, account, payer))
    return parsed, counts, issues


def receipt_date(raw, year):
    # WeCom can return either an ISO date or an Excel date serial with time.
    if re.fullmatch(r"[3-7]\d{4}\.\d+", raw):
        raw = raw.split(".")[0]
    value = finance.parse_date(raw)
    if value.year != year or value > today():
        raise ValueError("日期与所属年份不一致或晚于今天")
    return value


def _label_changes(missing, candidates):
    """Match a label edit only if restoring the old text reproduces the posted fingerprint."""
    def group(row):
        return row.source, row.sheet_id, row.received_on, row.amount, row.project_id, row.memo

    previous = defaultdict(list)
    current = defaultdict(list)
    for row in missing:
        previous[group(row)].append(row)
    for row in candidates:
        if row.project_id is not None:
            current[group(row)].append(row)
    for key, old_rows in previous.items():
        if len(old_rows) != 1 or len(current[key]) != 1:
            continue
        old, new = old_rows[0], current[key][0]
        if old.project_label == new.project:
            continue
        original = _receipt_key(new.received_on, new.amount, new.account, new.payer, new.memo, old.project_label)
        if old.fingerprint == _fingerprint(original, 1):
            yield old, new


def reconcile(receipts, posted, *, refreshed=None, label_updates=None):
    """Append verified rows; retain posted amounts, locations and project IDs."""
    key = lambda row: (row.source, row.sheet_id, row.fingerprint)
    prior = {key(row): row for row in posted}
    present = {key(row) for row in receipts}
    missing = [row for old_key, row in prior.items() if old_key not in present
               and (refreshed is None or row.source in refreshed)]
    relabeled = {}
    for old, new in _label_changes(missing, (row for row in receipts if key(row) not in prior)):
        relabeled[key(old)] = new
        if label_updates is not None:
            label_updates[str(old.id)] = {"source": new.source, "row": new.row, "sheet": new.sheet_name,
                                          "project_label": new.project}
    known = {key(row) for row in relabeled.values()}
    cutoff, issues = {}, []
    for row in missing:
        if key(row) in relabeled:
            continue
        tab = (row.source, row.sheet_id)
        cutoff[tab] = max(row.received_on, cutoff.get(tab, date.min))
        issues.append({"source": row.source, "sheet": row.sheet_name, "row": row.source_row,
                       "project_ids": [row.project_id], "month": row.received_on.strftime("%Y-%m"),
                       "message": "已归属明细在原表有变动，保留原收入"})
    for row in prior.values():
        tab = (row.source, row.sheet_id)
        if tab in cutoff:
            cutoff[tab] = max(cutoff[tab], row.received_on)

    published_sources = defaultdict(set)
    for row in prior.values():
        published_sources[row.received_on, row.amount, row.project_id].add(row.source)
    overlaps = defaultdict(list)
    for row in receipts:
        old = prior.get(key(row))
        project = old.project_id if old else row.project_id
        if project is not None:
            overlaps[row.received_on, row.amount, project].append(row)
    blocked = set()
    for match, group in overlaps.items():
        published = published_sources[match]
        current = {row.source for row in group}
        if published:
            blocked.update(key(row) for row in group if published - {row.source})
        elif len(current) == 2:
            blocked.update(key(row) for row in group if row.source == "bank")

    additions = []
    for row in receipts:
        identity = key(row)
        if identity in prior or identity in known or row.project_id is None:
            continue
        if row.received_on <= cutoff.get((row.source, row.sheet_id), date.min):
            issues.append({**row.location(), "message": "原表同一期间存在变动，此笔待核对"})
        elif identity in blocked:
            issues.append({**row.location(), "message": "同日同项目同金额已由另一原表记录，待核对"})
        else:
            additions.append(row)
    return additions, issues
