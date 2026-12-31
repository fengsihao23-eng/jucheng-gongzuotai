"""Routed workbook rows and the legacy ledger are mutually exclusive sales sources."""
from collections import Counter, defaultdict
from decimal import Decimal
from urllib.parse import quote

from sqlalchemy import select

from app import models as m
from app.core.response import BizError
from app.core.timeutil import month_range, today
from app.services import (business_record_access as access, business_workbook as source,
                          collection_receipt_review as review, collection_service, workbook_metrics)
from .base import Edge, Target
from .finance import contract_target, digest, group, project_target, text


def _position(row):
    return row["sheet_id"], row["row"]


def _path(wb, row, view):
    sheet, number = _position(row)
    if view == "opportunities":
        return f"/opportunities?row={number}&revision={wb.revision}&sheet={quote(sheet, safe='')}"
    return f"/{view}/items/{quote(sheet, safe='')}/{number}?revision={wb.revision}"


def _evidence(row):
    return digest(*(row.get(f) for f in ("name", "customer", "owner", "amount", "date_value",
                                         "sequence", "received", "outstanding", "issues")))


def _contract_version(row):
    return digest(row.id, row.contract_no, row.name, row.customer_name, row.amount, row.sign_date,
                  row.status, row.owner_id, row.project_code)


def _identities(wb):
    """Position is only a fallback for duplicates/merged cells; never a cross-revision match."""
    result = {}
    for sheet in source.projected_sheets(wb):
        ids = {row["row"]: source.workbook_identity(sheet.rows[row["row"]]) for row in sheet.items}
        counts = Counter(ids.values())
        for n, identity in ids.items():
            token = identity if identity and counts[identity] == 1 else (wb.revision, n)
            result[sheet.id, n] = f"workbook:{wb.id}:{digest(sheet.id, token)}"
    return result


def _workbook_contracts(ctx, sales, ids):
    wb = ctx.workbook
    sheets = {s.id: s for s in source.performance_sources(wb).values()}
    links = group(ctx.db.scalars(select(m.ContractWorkbookLink).where(
        m.ContractWorkbookLink.workbook_id == wb.id, m.ContractWorkbookLink.kind == "contract",
        m.ContractWorkbookLink.present.is_(True))), lambda l: (l.sheet_id, l.row_number))
    contracts = {c.contract_no: c for c in ctx.contracts.values()}
    by_name = group(ctx.contracts.values(), lambda c: (text(c.name), text(c.customer_name)))
    by_project = group(ctx.projects.values(), lambda p: (text(p.name), text(p.customer_name)))
    records = {_position(r): sheets[r["sheet_id"]].rows[r["row"]].get("record") or {} for r in sales}
    external_count = Counter(text(rec.get("external")) for rec in records.values())
    can = ctx.can("contracts:write")
    for row in sales:
        if not ctx.owner_visible(row.get("owner")) or row["row"] != row["group_row"]:
            continue
        pos = _position(row)
        rec = records[pos]
        name, customer = text(row.get("name")), text(row.get("customer"))
        if not name:
            continue
        code = text(rec.get("external"))
        linked = links.get(pos, [])
        saved = None
        if len(linked) == 1:
            old = linked[0]
            # The same row number after a sort is insufficient evidence.
            if set(map(tuple, old.keys or ())).intersection(map(tuple, rec.get("keys", ()))):
                saved = ctx.contracts.get(old.target_id)
        exact = contracts.get(code) if code else None
        if (linked and not saved) or (saved and code and saved.contract_no != code):
            continue
        one = saved or exact
        path = _path(wb, row, "contracts")
        if one:
            same = (name == text(one.name) and customer == text(one.customer_name) and
                    row.get("date_value") == str(one.sign_date) and row.get("amount") is not None and
                    Decimal(row["amount"]) == one.amount and not row.get("issues") and
                    (not code or external_count[code] == 1))
            reason = ("来源行绑定或合同编号明确，名称、客户、签约日期和金额一致。" if same else
                      "已定位到对应合同，但来源明细不齐、有冲突或编号重复。请核对原表，仅确认对应关系。")
            yield Edge("contracts", ids[pos], name, path, reason, [contract_target(one)],
                       digest(_evidence(row), _contract_version(one), code, same), auto=same, reviewer=can)
        elif customer:
            candidates = by_name.get((name, customer), [])
            projects = by_project.get((name, customer), [])
            targets = [contract_target(c) for c in candidates] + [project_target(p) for p in projects]
            if targets:
                yield Edge("contracts", ids[pos], name, path, "名称和客户相同，缺少可靠的合同编号或来源绑定。",
                           targets, _evidence(row), reviewer=can)


def _workbook_opportunities(ctx, sales, ids):
    wb = ctx.workbook
    sheet = source.opportunity_sheet(wb)
    if not sheet:
        return
    # The opportunity sheet's contact is NOT the contracting customer.
    eligible = [s for s in sales if s["row"] == s["group_row"] and ctx.owner_visible(s.get("owner"))]
    by_name = group(eligible, lambda s: text(s.get("name")))
    records = {r["row"]: sheet.rows[r["row"]].get("record") or {} for r in sheet.items}
    counts = Counter(text(rec.get("external")) for rec in records.values())
    by_code = {o.opp_no: o for o in ctx.opportunities.values()}
    for row in access.workbook_rows(ctx.db, ctx.p, sheet.items):
        name = text(row.get("name"))
        code = text(records[row["row"]].get("external"))
        opp = by_code.get(code)
        if code and counts[code] == 1 and name:
            yield Edge("opportunities", "ticket:" + ids[_position(row)], name,
                       _path(wb, row, "opportunities"), "按市场商机原表中的唯一工单号定位，沿用原始状态和日期。",
                       [Target("ticket:" + digest(wb.id, sheet.id, code), f"市场商机 · 工单 {code}",
                               _path(wb, row, "opportunities"))],
                       digest(_evidence(row), code, row.get("progress")), auto=True, native=True, kind="商机工单")
        targets = []
        if opp:
            targets.append(Target(f"opp:{opp.id}", f"{opp.name} · {opp.opp_no}", "/opportunities"))
        elif ctx.view("contracts"):
            for r in by_name.get(name, ()):
                targets.append(Target(ids[_position(r)], f"{r['sheet_name']} · 第 {r['row']} 行 · {name}",
                                      _path(wb, r, "contracts")))
        if targets:
            exact = bool(opp and code and counts[code] == 1 and name == text(opp.name) and
                         opp.owner_id in access.owner_ids(ctx.db, row.get("owner")))
            yield Edge("opportunities", ids[_position(row)], name, _path(wb, row, "opportunities"),
                       "商机编号、名称与负责人一致。" if exact else "存在同名签约项目或相近商机，请核对所属业务。",
                       targets, digest(_evidence(row), code), auto=exact, reviewer=ctx.can("opp:write"))


def _workbook_collections(ctx, sales, ids, selected):
    wb = ctx.workbook
    if not source.collection_sheets(wb):
        return
    try:
        rows = access.workbook_rows(ctx.db, ctx.p, source.module_rows(wb, "collections"))
    except BizError:
        # A changed amount-selection rule invalidates this view only.
        return
    if ctx.view("contracts"):
        contracts = {_position(r): r for r in sales if ctx.owner_visible(r.get("owner"))}
        for row in rows:
            pos = _position(row)
            if pos not in contracts or row["row"] != row["group_row"]:
                continue
            name = text(row.get("name")) or f"合同第 {row['row']} 行"
            for menu, other, kind in (("collections", "contracts", "合同来源"),
                                      ("contracts", "collections", "回款来源")):
                if menu in selected:
                    yield Edge(menu, f"shared:{ids[pos]}", name, _path(wb, row, menu),
                               "回款和签约明细来自同一份固定工作簿、同一条项目记录。此关联不代表已到账。",
                               [Target(ids[pos], name, _path(wb, row, other))],
                               digest(_evidence(row), _evidence(contracts[pos])), auto=True, kind=kind)
    drill = selected.intersection(("board", "performance")) if ctx.all and access.unrestricted(ctx.p) else set()
    manage = "collections" in selected and ctx.p and review.can_manage(ctx.p)
    if manage or drill:
        allowed = None if access.unrestricted(ctx.p) else {_position(row) for row in rows}
        for month, bucket in workbook_metrics.collection_periods(wb).items():
            pending = [i for i in review.visible(bucket["review_items"], allowed) if not review.resolved(i)]
            if drill and not pending and bucket["available"]:
                metrics = workbook_metrics.collection_metrics(wb, month, end=today(), data=bucket)
                if metrics["available"] and metrics["rows"]:
                    for menu in sorted(drill):
                        yield Edge(menu, f"receipts:{wb.id}:{month}", f"{month} · 实际回款",
                                   f"/{menu}?period={month}", "追溯到已通过月度口径核验的逐笔回款。",
                                   [Target(f"receipts:{month}", f"{month} · 回款明细",
                                           f"/collections?basis=monthly&period={month}&end={today()}")],
                                   digest(metrics["rows"]), auto=True, kind="回款来源")
            if pending and manage:
                yield Edge("collections", f"review:{wb.id}:{month}", f"{month} · {len(pending)} 项回款待核对",
                           f"/collections?basis=monthly&period={month}", "逐笔明细、银行凭据或月度合计仍待原流程核验。",
                           [], digest(pending), reviewer=True, native=True, kind="回款核对")


def _legacy(ctx, selected):
    if "contracts" in selected and ctx.menu("projects"):
        projects = group(ctx.projects.values(), lambda r: (text(r.name), text(r.customer_name)))
        for c in ctx.contracts.values():
            exact = ctx.projects.get(c.project_code)
            choices = [exact] if exact else ([] if c.project_code or not c.name else
                                             projects.get((text(c.name), text(c.customer_name)), []))
            if choices:
                yield Edge("contracts", f"contract:{c.id}", c.name or c.contract_no, f"/contracts/{c.id}",
                           "合同指定的项目编号。" if exact else "项目名称和客户一致，请核对是否为同一项目。",
                           [project_target(r) for r in choices], _contract_version(c), auto=bool(exact),
                           reviewer=ctx.can("contracts:write"))
    if "opportunities" in selected and ctx.view("contracts"):
        contracts = {c.contract_no: c for c in ctx.contracts.values()}
        names = group(ctx.contracts.values(), lambda c: (text(c.name), text(c.customer_name)))
        for opp in ctx.opportunities.values():
            if opp.status != "won" and opp.stage != "won":
                continue
            exact = contracts.get(opp.contract_no)
            choices = [exact] if exact else ([] if opp.contract_no else
                                             names.get((text(opp.name), text(opp.customer_name)), []))
            if choices:
                ok = bool(exact and text(exact.customer_name) == text(opp.customer_name))
                yield Edge("opportunities", f"opp:{opp.id}", opp.name, "/opportunities",
                           "赢单合同编号及客户一致。" if ok else "赢单合同缺少明确编号或客户不一致，请确认。",
                           [contract_target(c) for c in choices],
                           digest(opp.status, opp.stage, opp.name, opp.customer_name, opp.contract_no),
                           auto=ok, reviewer=ctx.can("opp:write"))
    if "collections" in selected and ctx.view("contracts"):
        pay = m.BizPayment
        eligible = collection_service.scoped(ctx.p).with_only_columns(m.BizContract.id)
        for r in ctx.db.scalars(select(pay).where(pay.contract_id.in_(eligible), pay.payment_date <= today())):
            contract = ctx.contracts.get(r.contract_id)
            if contract:
                yield Edge("collections", f"payment:{r.id}", f"{r.payment_date} · 到账记录 #{r.id}", "/collections",
                           "实际到账记录已明确归属合同。", [contract_target(contract)],
                           digest(r.contract_id, r.payment_date, r.amount, _contract_version(contract)), auto=True)


def collect(ctx, selected):
    if not selected:
        return
    months = defaultdict(list)
    if ctx.workbook is not None:
        wb = ctx.workbook
        sales = source.visible_performance_rows(ctx.db, wb, ctx.p)
        ids = _identities(wb)
        if "contracts" in selected:
            yield from _workbook_contracts(ctx, sales, ids)
        if selected - {"opportunities"} and ctx.view("collections"):
            yield from _workbook_collections(ctx, sales, ids, selected)
        if "opportunities" in selected:
            yield from _workbook_opportunities(ctx, sales, ids)
        if ctx.all:
            for row in sales:
                if row.get("date_value") and row.get("amount") is not None:
                    months[row["date_value"][:7]].append((ids[_position(row)], _evidence(row)))
    else:
        yield from _legacy(ctx, selected)
        if ctx.all and selected.intersection(("performance", "board")):
            for c in ctx.contracts.values():
                months[str(c.sign_date)[:7]].append((c.id, _contract_version(c)))
    if not ctx.all or not ctx.view("contracts"):
        return
    for period, records in sorted(months.items()):
        key = f"signing:{period}"
        start, end = month_range(period)
        query = f"start={start}&end={end}&year={period[:4]}" if ctx.workbook else f"sign_month={period}"
        target = Target(key, f"{period} · 签约明细", f"/contracts?{query}")
        version = digest(sorted(records), ctx.workbook.id if ctx.workbook else None)
        for menu in ("performance", "board"):
            if menu in selected:
                yield Edge(menu, key, f"{period} · 签约业绩", f"/{menu}?period={period}",
                           "按签约日期追溯到本月有金额的合同明细。回款和预测使用独立口径。",
                           [target], version, auto=True, kind="签约来源")
