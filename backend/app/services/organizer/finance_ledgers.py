"""Reconcile posted references without dispatching an approval or mutating any source."""
from collections import Counter, defaultdict
from functools import cached_property
from urllib.parse import urlencode

from sqlalchemy import select

from app import models as m
from app.core.deps import owner_scope
from app.core.timeutil import today
from app.services import expense_service, finance_ledger_fields as fields, invoice_register
from .base import Edge, Target
from .finance import contract_target, digest, group, project_target, text


# Explicit allowlist of business templates. An exact source name may classify
# an unmapped record for browsing, never for posting or marking dispatch success.
_TEMPLATES = {"contract": "合同审批", "expense": "费用报销", "opportunity": "商机申请",
              "procurement": "采购审批", "invoice": "开票申请", "receipt": "收款申请"}
_SOURCE_NAMES = {"个人报销": "expense", "费用报销": "expense", "行政费用支付申请": "expense",
                 "费用支付申请": "expense", "项目工单": "project_order", "开票申请": "invoice"}
_STATUS = {1: "审批中", 2: "已通过", 3: "已驳回", 4: "已撤销", 6: "通过后撤销", 7: "已删除"}


def _business_kind(a):
    return _SOURCE_NAMES.get(a.sp_name) if a.template_key == "unknown" else a.template_key


def _approval_path(no):
    return "/approvals?" + urlencode({"keyword": no})


class Ledger:
    def __init__(self, ctx):
        self.ctx = ctx

    @cached_property
    def expenses(self):
        item = m.BizExpenseReport
        if not self.ctx.menu("expenses"):
            return []
        return self.ctx.db.scalars(expense_service.build_query(status="approved").where(
            owner_scope(item.applicant_id, self.ctx.p))).all()

    @cached_property
    def approvals(self):
        a = m.SyncWecomApproval
        if not self.ctx.menu("approvals"):
            return {}
        q = select(a.id, a.sp_no, a.template_id, a.template_key, a.sp_name, a.status, a.dispatch_status, a.dispatch_target)
        if not self.ctx.all:
            user = m.SysUser
            q = q.where(a.applicant_userid.in_(select(user.wecom_userid).where(
                ~user.is_deleted, owner_scope(user.id, self.ctx.p), user.wecom_userid != "")))
        return {r.sp_no: r for r in self.ctx.db.execute(q.where(a.template_key.in_((*_TEMPLATES, "unknown"))))
                if _business_kind(r) and r.sp_no}

    @cached_property
    def invoices(self):
        if not self.ctx.all or not self.ctx.menu("receivables"):
            return []
        return self.ctx.db.scalars(select(m.FinSalesInvoice).where(
            m.FinSalesInvoice.state.in_(("issued", "pending")))).all()

    @cached_property
    def receipts(self):
        if not self.ctx.all or not self.ctx.menu("receivables"):
            return []
        return self.ctx.db.scalars(select(m.FinReceipt).where(
            m.FinReceipt.state == "confirmed", m.FinReceipt.received_on <= today())).all()

    def approval_edges(self):
        destinations = defaultdict(list)

        def add(kind, no, dispatched, target):
            if no:
                destinations[kind, no].append((str(dispatched), target))

        for c in self.ctx.contracts.values():
            add("contract", c.source_approval_no, c.contract_no, contract_target(c))
        for o in self.ctx.opportunities.values():
            add("opportunity", o.source_approval_no, o.opp_no, Target(f"opp:{o.id}", o.name, "/opportunities"))
        for e in self.expenses:
            kind = "procurement" if e.category == "采购" else "expense"
            add(kind, e.approval_no, e.approval_no, Target(f"expense:{e.id}", f"归集单 #{e.id}", "/expenses"))
        for inv in self.invoices:
            add("invoice", inv.approval_no, inv.id, _voucher("invoice", inv.id))
        for rec in self.receipts:
            add("receipt", rec.approval_no, rec.id, _voucher("receipt", rec.id))
        for a in self.approvals.values():
            label = f"企微审批 · {a.sp_no}"
            evidence = digest(a.id, a.template_key, a.template_id, a.sp_name, a.status, a.dispatch_status, a.dispatch_target)
            path = _approval_path(a.sp_no)
            name = _TEMPLATES.get(a.template_key) or a.sp_name
            template = a.template_id or _TEMPLATES.get(a.template_key)
            if template and a.status in _STATUS and a.status != 7:
                yield Edge("approvals", f"template:{a.id}", f"{name} · {a.sp_no} · {_STATUS[a.status]}", path,
                           "按来源模板归档，保留原审批状态。此分类不表示已登记或付款。",
                           [Target("template:" + digest(template), name, "/approvals")], evidence,
                           auto=True, native=True, kind="审批模板")
            if a.status == 2 and a.dispatch_status == 1 and a.dispatch_target:
                # Require BOTH the reverse approval reference and immutable dispatch target.
                matched = [t for no, t in destinations[a.template_key, a.sp_no] if no == a.dispatch_target]
                if len(matched) == 1:
                    yield Edge("approvals", f"approval:{a.id}", label, path,
                               "已通过，审批编号与分发回执双向一致。", matched, evidence, auto=True, kind="登记回执")
            elif (a.dispatch_status == 2 or (a.status != 2 and a.dispatch_status == 1)) and (
                    self.ctx.p and self.ctx.p.is_admin):
                yield Edge("approvals", f"approval:{a.id}", label, path,
                           "登记失败或审批状态已发生变化，请核对原单和回执。不会重新分发。",
                           [], evidence, native=True, reviewer=True, kind="状态核对")

    def expense_edges(self):
        for e in self.expenses:
            version = digest(e.status, e.approval_no, e.project_code, e.amount, e.applicant_id)
            label = f"{e.expense_date} · 报销 #{e.id}"
            approval = self.approvals.get(e.approval_no)
            if approval and _business_kind(approval) in ("expense", "procurement") and approval.status == 2:
                yield Edge("expenses", f"expense-source:{e.id}", label, "/expenses",
                           "报销登记的审批单号与已通过的费用审批一致，仅追溯来源。",
                           [Target(f"approval:{approval.id}", f"审批单 · {e.approval_no}", _approval_path(e.approval_no))],
                           digest(version, approval.id, approval.template_key, approval.status),
                           auto=True, native=True, kind="报销审批")
            if e.status == 2:
                yield Edge("expenses", f"expense:{e.id}", label, "/expenses?status=pending",
                           "归属项目未确认，请在报销归集页核对费用归属。", [], version,
                           reviewer=self.ctx.can("expense:allocate"), native=True, kind="待归集")
            elif e.status == 4 and e.project_code in self.ctx.projects:
                yield Edge("expenses", f"expense:{e.id}", label, "/expenses", "已归集项目编号与项目台账一致。",
                           [project_target(self.ctx.projects[e.project_code])], version, auto=True)

    def receivable_edges(self):
        for kind, rows in (("invoice", self.invoices), ("receipt", self.receipts)):
            for row in rows:
                if row.state == "pending":
                    continue
                contract = self.ctx.contracts.get(row.contract_id)
                if contract:
                    item = _voucher(kind, row.id)
                    yield Edge("receivables", item.key, item.label, item.path, "财务登记记录已明确指定合同。",
                               [contract_target(contract)], digest(row.contract_id, row.state), auto=True)
        invoices = {r.id: r for r in self.invoices if r.state == "issued"}
        receipts = {r.id: r for r in self.receipts}
        allocations = self.ctx.db.scalars(select(m.FinReceiptAllocation)).all()
        by_inv, by_rec = Counter(), Counter()
        for a in allocations:
            if a.receipt_id in receipts:
                by_inv[a.invoice_id] += a.amount
                by_rec[a.receipt_id] += a.amount
        for a in allocations:
            inv, rec = invoices.get(a.invoice_id), receipts.get(a.receipt_id)
            if not inv or not rec or inv.issued_amount is None:
                continue
            matched = bool(inv.contract_id and inv.contract_id == rec.contract_id and
                           by_inv[inv.id] <= inv.issued_amount - inv.reduced_amount and by_rec[rec.id] <= rec.amount)
            yield Edge("receivables", f"allocation:{a.id}", f"到账 #{rec.id} · 核销 #{a.id}",
                       "/receivables?tab=receipts", "核销记录与发票、到账及合同一致。" if matched else
                       "核销金额或合同存在冲突，需回到原始核销记录复核。",
                       [_voucher("invoice", inv.id)], digest(rec.id, inv.id, a.amount, by_rec[rec.id],
                       by_inv[inv.id], inv.issued_amount, inv.reduced_amount, rec.amount, rec.contract_id, inv.contract_id),
                       auto=matched, native=not matched, reviewer=self.ctx.can("receivables:correct"), kind="核销")
        if self.ctx.can("receivables:source"):
            row = m.FinReceivablesSourceRow
            for r in self.ctx.db.execute(select(row.id, row.version, row.state).where(
                    row.state.in_(("pending", "error", "changed", "missing")))):
                yield Edge("receivables", f"staged:{r.id}", f"开票回款来源 #{r.id}", "/receivables?tab=sources",
                           "外部来源尚未通过原入账流程。", [], [r.version, r.state],
                           reviewer=True, native=True, kind="来源核对")

    def entries(self, selected):
        ctx = self.ctx
        kinds = {k for k in fields.ACTIVE_KINDS if ctx.menu(fields.LEDGERS[k].menu)}
        entry = m.FinLedgerEntry
        sources, bank_projects, disputed_imports = {}, {}, set()
        for s in ctx.db.scalars(select(m.FinLedgerOnlineSource).where(m.FinLedgerOnlineSource.kind.in_(kinds))):
            summary = s.summary or {}
            issues = {(i.get("sheet"), i.get("row")) for i in summary.get("issues", [])}
            count = sum(summary.get("counts", {}).get(k, 0) for k in ("corrections", "missing", "conflicts", "invalid"))
            # Old rows can move between revisions. A disputed cell position is
            # not enough to rule out a correction to a different historical row.
            if s.enabled and s.source_version and not s.last_error and not count and not issues:
                sources[s.id] = s.kind
                if s.kind == "bank_receipt" and "bank_projects" in summary:
                    bank_projects[s.id] = summary["bank_projects"]
            elif s.enabled:
                disputed_imports.add((s.kind, s.legacy_filename))
            menu = fields.LEDGERS[s.kind].menu
            if s.enabled and menu in selected and (count or s.last_error or issues):
                yield Edge(menu, f"online:{s.id}", f"{fields.LEDGERS[s.kind].label} · 在线来源", _page(s.kind),
                           "来源有变动或同步异常，待原表复核。保留的历史行不作新凭据。",
                           [], digest(s.source_version, summary, s.last_error), native=True,
                           reviewer=bool(ctx.p and fields.can_import(ctx.p, s.kind)), kind="来源校验")
        rows = []
        if ("invoice" in kinds and (bound := invoice_register.sources(ctx.db))
                and all(invoice_register.VIEW in (s.summary or {}) for s in bound)):
            kinds.discard("invoice")
            verified = [s for s in bound if s.enabled and not s.last_error]
            rows.extend(r for r in invoice_register.current_entries(verified) if r.ledger_date <= today())
        batches = defaultdict(list)
        imported = m.FinLedgerImport
        q = select(entry, imported.filename, imported.result["selection"]).join(
            imported, entry.import_id == imported.id).where(entry.deleted_at.is_(None), entry.kind.in_(kinds))
        for r, filename, selection in ctx.db.execute(q):
            # Trace the original batch even when a later online change blocks
            # fresh cross-ledger matching. Never expose another uploader's draft.
            if fields.LEDGERS[r.kind].menu in selected and (selection or {}).get(r.kind):
                batches[r.kind, r.import_id].append((r.id, r.signature))
            if r.online_source_id and sources.get(r.online_source_id) != r.kind:
                continue
            if (r.kind, filename) in disputed_imports:
                continue
            if r.ledger_date and r.ledger_date <= today():
                rows.append(r)
        for (kind, batch), records in batches.items():
            menu = fields.LEDGERS[kind].menu
            yield Edge(menu, f"import:{kind}:{batch}", f"{fields.LEDGERS[kind].label} · 批次 #{batch}",
                       _page(kind), "按原始导入批次追溯当前有效明细，已删除的行不参与关联。",
                       [Target(f"import:{batch}", f"导入记录 · {len(records)} 条明细", f"/{menu}?ledger=history")],
                       digest(sorted(records)), auto=True, kind="来源批次")
        # The receipt and journal are two independent sources. No amount-only matching.
        by_party = group((r for r in rows if r.kind == fields.COLLECTION), _receipt_key)
        by_ref = group((r for r in rows if r.kind == fields.COLLECTION), _ref)
        counts = Counter(_ref(r) for r in rows if r.kind == "bank_receipt")
        invoice_codes = Counter(text(r.values.get("invoice_no")) for r in rows if r.kind == "invoice")
        issued = {r.invoice_no: r for r in self.invoices if r.invoice_no and r.state == "issued"}
        billing = group((r for r in rows if r.kind == "invoice"), _invoice_key)
        projects = group(ctx.projects.values(), lambda p: text(p.name))
        contracts = {r.contract_no: r for r in ctx.contracts.values()}
        for r in rows:
            kind = r.kind
            menu = fields.LEDGERS[kind].menu
            if menu not in selected:
                continue
            v = r.values
            title = _entry_label(r)
            key = f"entry:{r.id}"
            path = _page(kind)
            reviewer = bool(ctx.p and fields.can_import(ctx.p, kind))
            version = digest(r.identity, r.signature, r.ledger_date, r.project, r.inflow, r.outflow)
            if kind == "bank_receipt" and _receipt_key(r):
                ref = _ref(r)
                candidates = by_ref.get(ref) or by_party.get(_receipt_key(r), [])
                if candidates:
                    exact = bool(ref and counts[ref] == 1 and len(candidates) == 1 and
                                 _ref(candidates[0]) == ref and _receipt_key(candidates[0]) == _receipt_key(r))
                    yield Edge(menu, key + ":receipt", title, path, "银行流水编号、日期、金额及付款方完全一致。" if exact
                               else "编号未能唯一印证或明细有差异，请核对收款记录。仅关联凭据，不记账。",
                               [Target(f"entry:{c.id}", _entry_label(c), _page(c.kind)) for c in candidates],
                               digest(version, sorted((c.id, c.signature) for c in candidates)), auto=exact,
                               reviewer=reviewer, kind="收款核对")
            if kind == fields.COLLECTION:
                candidates = billing.get(_invoice_key(r), [])
                if candidates:
                    yield Edge(menu, key + ":bill", title, path, "开票日、开票单位及名称一致，请核对收款对应的发票。不会自动核销。",
                               [Target(f"entry:{c.id}", _entry_label(c), _page(c.kind)) for c in candidates],
                               digest(version, sorted((c.id, c.signature) for c in candidates)),
                               reviewer=reviewer, kind="票款关联")
            if kind == "invoice":
                number = text(v.get("invoice_no"))
                inv = issued.get(number)
                if inv:
                    ok = (invoice_codes[number] == 1 and inv.issued_on == r.ledger_date and
                          inv.issued_amount == r.inflow and inv.customer == text(v.get("customer")) and
                          inv.reduced_amount == 0)
                    yield Edge(menu, key + ":invoice", title, path, "发票号码、客户、开票日期与金额一致。" if ok else
                               "发票号码已登记，但存在重复、冲减或明细差异，请复核。",
                               [_voucher("invoice", inv.id)], digest(version, inv.id, inv.issued_amount,
                               inv.reduced_amount, inv.customer, inv.issued_on, invoice_codes[number]),
                               auto=ok, reviewer=reviewer, kind="开票核对")
                c = contracts.get(text(v.get("contract_no")))
                if c:
                    ok = c.customer_name == text(v.get("customer")) and (not inv or inv.contract_id in (None, c.id))
                    yield Edge(menu, key + ":contract", title, path, "合同号和客户一致。" if ok else
                               "合同号已找到，但客户或已登记的合同归属不同。", [contract_target(c)],
                               digest(version, c.id, c.customer_name, ok), auto=ok, reviewer=reviewer)
            approval = self.approvals.get(text(v.get("approval_no")))
            allowed = {"invoice": ("invoice",), "bank_expense": ("expense", "procurement"),
                       "cash_journal": ("expense", "procurement")}.get(kind, ())
            if approval and _business_kind(approval) in allowed and approval.status == 2:
                yield Edge(menu, key + ":approval", title, path, "审批编号与已通过的同类审批一致，仅追溯审批来源。",
                           [Target(f"approval:{approval.id}", f"企微审批 · {approval.sp_no}", _approval_path(approval.sp_no))],
                           digest(version, approval.id, approval.template_key, approval.status), auto=True)
            code = text(r.project or v.get("project"))
            if r.online_source_id in bank_projects:
                verified = (bank_projects[r.online_source_id] or {}).get(r.identity)
                code = text(verified[2]) if verified and len(verified) == 3 else ""
                version = digest(version, code)
            if code:
                project = ctx.projects.get(code)
                targets = [project] if project else projects.get(code, [])
                if targets:
                    yield Edge(menu, key + ":project", title, path, "财务登记的项目编号完全一致。" if project else
                               "项目名称相同，原表未提供明确项目编号，请选择对应项目。",
                               [project_target(p) for p in targets], version, auto=bool(project), reviewer=reviewer)


def _invoice_key(r):
    invoice = r.kind == "invoice"
    day = str(r.ledger_date) if invoice else text(r.values.get("invoice_date"))
    issuer = text(r.values.get("issuer"))
    customer = text(r.values.get("customer" if invoice else "name"))
    if issuer and customer and day and day <= str(r.ledger_date) and r.inflow and r.inflow > 0:
        return day, issuer, customer


def _receipt_key(r):
    party = text(r.values.get("payer" if r.kind == "bank_receipt" else "name"))
    if party and r.inflow and r.inflow > 0:
        return r.ledger_date, r.inflow, party


def _ref(r):
    return text(r.values.get("reference"))


def _voucher(kind, ident):
    label, tab = ("开票登记", "invoices") if kind == "invoice" else ("确认到账", "receipts")
    return Target(f"{kind}:{ident}", f"{label} #{ident}", "/receivables?tab=" + tab)


def _entry_label(row):
    return f"{row.ledger_date} · {fields.LEDGERS[row.kind].label} #{row.id} · 来源第 {row.source_row} 行"


def _page(kind):
    return f"/{fields.LEDGERS[kind].menu}?ledger={kind}"


def _flows(ctx):
    j = m.FinCashJournal
    journals = {r.bank_flow_id: r for r in ctx.db.scalars(select(j).where(
        j.bank_flow_id.is_not(None)))} if ctx.menu("journal") else {}
    pending, imports = defaultdict(list), defaultdict(list)
    for f in ctx.db.scalars(select(m.FinBankFlow)):
        if f.import_id:
            imports[f.import_id].append((f.id, f.fingerprint))
        if not f.match_status:
            pending[f.import_id, str(f.trade_date)[:7]].append((f.id, f.fingerprint))
            continue
        row = journals.get(f.id)
        if row:
            valid = (f.trade_date, f.direction, f.amount, f.bank_account) == (
                row.journal_date, row.direction, row.amount, row.bank_account)
            yield Edge("flows", f"flow:{f.id}", f"{f.trade_date} · 流水 #{f.id}", "/flows",
                       "日记账引用该流水，账户、日期、方向和金额一致。" if valid else "流水和日记账有差异，请核对原始流水。",
                       [Target(f"journal:{row.id}", f"日记账 #{row.id}", "/journal?ledger=reconciliation")],
                       digest(f.fingerprint, f.match_status, row.id, row.journal_date, row.direction,
                              row.amount, row.bank_account), auto=valid, reviewer=ctx.can("flows:match"), native=not valid)
    for ident in ctx.db.scalars(select(m.FinBankImport.id).where(m.FinBankImport.id.in_(imports))):
        rows = imports[ident]
        yield Edge("flows", f"import:{ident}", f"流水导入批次 #{ident}", "/flows",
                   "流水明细保留了导入批次编号。来源归档不改变核对状态。",
                   [Target(f"flow-import:{ident}", f"原始批次 · {len(rows)} 条", "/flows")],
                   digest(sorted(rows)), auto=True, native=True, kind="流水来源")
    for (batch, month), rows in pending.items():
        yield Edge("flows", f"pending:{batch}:{month}", f"{month} · {len(rows)} 笔流水待核对", "/flows",
                   "尚未确认业务归属，请在流水核对页逐笔处理。", [], digest(sorted(rows)),
                   native=True, reviewer=ctx.can("flows:match"), kind="流水核对")


def _finance(ctx):
    if ctx.menu("projects"):
        cost = m.BizProjectCost
        for r in ctx.db.execute(select(cost.id, cost.project_code, cost.cost_date, cost.amount)):
            project = ctx.projects.get(r.project_code)
            if project:
                yield Edge("finance_data", f"cost:{r.id}", f"{r.cost_date} · 项目成本 #{r.id}", "/finance-data",
                           "采购成本已指定项目编号。", [project_target(project)],
                           digest(r.project_code, r.cost_date, r.amount), auto=True, native=True, kind="成本归属")
    v = m.FinVoucher
    batches = group(ctx.db.execute(select(v.id, v.voucher_no, v.voucher_date, v.amount, v.direction, v.sync_batch)),
                    lambda r: r.sync_batch)
    balance = m.FinSubjectBalance
    balances = group(ctx.db.execute(select(balance.id, balance.sync_batch, balance.period,
                                            balance.debit_amount, balance.credit_amount)),
                     lambda r: r.sync_batch)
    for batch in ctx.db.scalars(select(m.SyncLemonBatch)):
        subjects = balances.get(batch.batch_no)
        if subjects and batch.reconcile_status == "pass" and all(r.period == batch.period for r in subjects):
            yield Edge("finance_data", f"subjects:{batch.id}", f"{batch.period} · 科目余额表", "/finance-data",
                       "科目余额表的期间及原同步批次一致，不重复汇总父子科目。",
                       [Target(f"batch:{batch.id}", f"同步批次 #{batch.id} · {len(subjects)} 项", "/finance-data")],
                       digest(sorted(tuple(r) for r in subjects)), auto=True, native=True, kind="科目来源")
        rows = batches.get(batch.batch_no, [])
        if not rows:
            continue
        dr = sum(r.amount for r in rows if r.direction == 1)
        cr = sum(r.amount for r in rows if r.direction == 2)
        count = len({r.voucher_no for r in rows})
        valid = (batch.reconcile_status == "pass" and not batch.errors and not batch.diffs
                 and all(str(r.voucher_date)[:7] == batch.period and r.direction in (1, 2) for r in rows)
                 and dr == cr == batch.debit_total == batch.credit_total and count == batch.voucher_count)
        yield Edge("finance_data", f"batch:{batch.id}", f"{batch.period} · 同步批次 #{batch.id}", "/finance-data",
                   "凭证批次、期间、凭证数及借贷合计与来源核对一致。" if valid else
                   "凭证批次尚未通过来源与借贷核验，请回原对账页复核。",
                   [Target(f"vouchers:{batch.id}", f"{count} 张凭证 · {len(rows)} 条分录", "/finance-data")],
                   digest(batch.period, batch.voucher_count, batch.debit_total, batch.credit_total,
                          batch.reconcile_status, sorted(tuple(r) for r in rows)), auto=valid, native=not valid,
                   reviewer=ctx.can("finance:sync"), kind="凭证对账")


def collect(ctx, selected):
    ledger = Ledger(ctx)
    if "approvals" in selected:
        yield from ledger.approval_edges()
    if "expenses" in selected:
        yield from ledger.expense_edges()
    if not ctx.all:
        return
    if "flows" in selected:
        yield from _flows(ctx)
    if "finance_data" in selected:
        yield from _finance(ctx)
    if "receivables" in selected:
        yield from ledger.receivable_edges()
    if selected.intersection(("receivables", "journal")):
        yield from ledger.entries(selected)
