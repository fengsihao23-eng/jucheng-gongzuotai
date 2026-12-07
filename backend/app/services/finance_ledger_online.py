"""Read the exact WeCom workbook and interpret it with the finance import schema."""
import re
from time import sleep

from openpyxl.utils.cell import range_boundaries

from app.core.deps import build_principal
from app.core.response import BizError, bad_request, forbidden
from app.models import FinLedgerImport, SysUser
from app.services import contract_workbook_source as workbook, finance_ledger_fields as fields
from app.services import finance_ledger_source as intake, finance_ledgers as ledger
from app.services import wecom_sync_catalog as catalog, wecom_sync_reader as reader

MAX_SHEETS = 120
MONTH_TAB = re.compile(r"(20\d{2})(?:[-年])?(0[1-9]|1[0-2])月?")
YEAR_TAB = re.compile(r"(20\d{2})年?")
COLLECTION_TAB = re.compile(r"(20\d{2})年?已收")
TAB_PATTERNS = {
    "cash_journal": MONTH_TAB,
    "bank_receipt": YEAR_TAB,
    "bank_expense": YEAR_TAB,
    "collection_receipt": COLLECTION_TAB,
}


def authorized_reader(db, source):
    user = db.get(SysUser, source.reader_id)
    if not user or user.is_deleted or user.status != 1:
        raise forbidden("企微同步读取账号已停用")
    principal = build_principal(user)
    catalog.require_manager(principal)
    ledger.require_access(principal, source.kind, write=True)
    return principal


def period_for_tab(kind, title):
    pattern = TAB_PATTERNS.get(kind)
    match = pattern.fullmatch(title.strip()) if pattern else None
    if not match:
        return ""
    return f"{match[1]}-{match[2]}" if kind == "cash_journal" else f"{match[1]}-01"


def source_tabs(source, tabs):
    names = set(source.config.get("tabs", []))
    selected = []
    for tab in tabs:
        name = tab.get("name")
        if not isinstance(name, str) or tab.get("type", "sheet") != "sheet":
            continue
        period = period_for_tab(source.kind, name)
        if name in names or (not names and period and period >= source.config["first_period"]):
            selected.append(tab)
    if names - {tab["name"] for tab in selected}:
        raise bad_request("找不到已经绑定的子表，请核对企微原表")
    if len({tab["name"] for tab in selected}) != len(selected):
        raise bad_request("源工作簿有重名子表，请核对原表")
    return selected


def read(db, source, *, force=False):
    principal = authorized_reader(db, source)
    previous = None if force else source.source_version
    with reader._request(principal, source.binding_id) as (_, fetch):
        # Large cash workbooks require a call per monthly tab on a changed revision.
        def request(method, params):
            try:
                return fetch(method, params)
            except BizError as exc:
                if exc.code != 42901:
                    raise
                sleep(12)
                return fetch(method, params)

        return workbook.read_online(request, source.docid, previous, include_merges=source.kind == fields.COLLECTION,
                                    select_sheets=lambda tabs: source_tabs(source, tabs), max_sheets=MAX_SHEETS)


def _apply_merged_receipt_dates(cells, plan, merges):
    date_index = next(int(col) for col, field in plan["mapping"].items() if field == "date")
    by_row = dict(cells)
    for area in merges:
        left, top, right, bottom = range_boundaries(area)
        if left != right or left != date_index + 1 or top <= plan["header"] or top == bottom:
            continue
        # WeCom returns the displayed date only in the first cell of the merge.
        anchor = by_row.get(top)
        if not anchor or not anchor[date_index]:
            continue
        for row in range(top + 1, bottom + 1):
            target = by_row.get(row)
            if target and not target[date_index]:
                target[date_index] = anchor[date_index]


def prepared_rows(source, tabs):
    groups, sheets = {}, {}
    kind = source.kind
    for index, tab in enumerate(tabs, 1):
        key = str(index)
        name = tab["name"]
        # Use the stored value of a formula exactly as XLSX import does.
        cells = [[row["row"], [intake.cell_text(workbook.cell_value(cell)) for cell in row["cells"]]]
                 for row in tab["rows"]]
        group = {"name": name, "source": cells}
        plan, strong = intake.rule_plan(group, (kind,), kind, source.legacy_filename)
        if not strong:
            raise bad_request(f"子表「{name}」表头与原来的财务台账不匹配")
        headings = dict(cells)[plan["header"]]
        mapped_fields = set(plan["mapping"].values())
        known = intake.LEDGER_HEADERS[kind]
        candidate_keys = [known.get(fields.header(value)) for value in headings]
        if any(candidate_keys.count(field) != 1 for field in mapped_fields):
            raise bad_request(f"子表「{name}」存在含义重复的台账列，请核对表头")
        if kind == fields.COLLECTION and tab.get("merges"):
            _apply_merged_receipt_dates(cells, plan, tab["merges"])
        group.update(plan)
        if kind == "cash_journal":
            group["period"] = period_for_tab(kind, name) or group["period"]
        groups[key] = group
        sheets[key] = {"id": tab["id"], "name": name, "header": plan["header"],
                       "columns": {field: headings[int(col)] for col, field in plan["mapping"].items()}}
    batch = FinLedgerImport(draft={"groups": groups, "edits": {}})
    rows, placeholders = ledger.proposed_rows(batch)
    for row in rows:
        if kind not in TAB_PATTERNS:
            continue
        tab_period = period_for_tab(kind, row["sheet"])
        day = row["values"]["date"]
        if tab_period and day and not row["errors"].get("date"):
            prefix = tab_period if kind == "cash_journal" else tab_period[:4]
            if not day.startswith(prefix):
                row["errors"]["date"] = "日期与子表所属期间不一致"
    ledger.identify(rows)
    return rows, sheets, placeholders
