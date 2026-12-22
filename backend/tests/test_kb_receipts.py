"""跨业务历史回执中只有知识原文、资料批次对应的字段参加二次权限核对。"""
import pytest

from app.services.kb_receipts import batch_ids, reference_ids, relevant


def test_document_receipts_and_mcp_wrappers():
    data = {"data": {"items": [{"id": 11, "source_doc_id": "up-xxx", "versions": [{"id": 90}]},
                               {"id": 12, "file": {"id": 91}, "chunks": [{"id": 101}]}]}}
    assert reference_ids("kb.docs", data) == {11, 12}
    assert reference_ids("kb.review", {"id": 16, "access_limited": True, "status": "published"}) == {16}
    assert reference_ids("kb.organize", {"doc_id": 13, "title": "测试", "id": 111}) == {13}
    assert reference_ids("kb.doc_chunks", {"doc_id": 14, "chunks": [{"id": 103}]}) == {14}
    assert reference_ids("kb.search", {"items": [{"doc_id": 14, "chunk_id": 100}, {"doc_id": 15}]}) == {14, 15}
    assert reference_ids("mcp.kb.search", {"data": [{"doc_id": 14}, {"doc_id": 14}]}) == {14}
    assert not reference_ids("kb.tree", [{"id": 11, "children": [{"id": 15}]}])
    assert not reference_ids("kb.create_category", {"id": 11})


def test_kb_and_import_batch_ids_are_separate():
    batch = {"id": 10, "clean_job": {"id": 900}, "source_snapshot": {"id": 800},
             "kb_doc": {"id": 24}, "file": {"id": 700}, "agent_plan": {"steps": [
                 {"kind": "knowledge", "doc_id": 25, "duplicate_doc_id": 26},
                 {"kind": "ledger", "doc_id": 901, "preview": [{"doc_id": 10, "batch_id": 11}]},
                 {"kind": "business", "doc_id": 15}]}}
    old = {"id": 20, "kb_doc_id": 29, "suggestion": {"agent_plan": {"steps": [
        {"kind": "knowledge", "duplicate_doc_id": 27}]}}}
    for op, data in [("imports.upload", {**batch, "batches": [batch, old], "skipped": [{"id": 999}]}),
                     ("imports.batches", {"items": [batch, old]}), ("imports.batch", {"data": [batch, old]})]:
        assert relevant(op)
        assert reference_ids(op, data) == {24, 25, 26, 27, 29}
        assert batch_ids(op, data) == {10, 20}
    assert batch_ids("imports.batch_text", {"id": 44, "text": "资料正文"}) == {44}
    assert batch_ids("imports.wecom_confirm", batch) == {10}
    assert batch_ids("imports.wecom_sources", [{"id": 18, "batch_id": 31}, {"id": 19}]) == {31}
    assert batch_ids("imports.wecom_search", {"items": [{"id": 900, "doc_id": 12}]}) == set()
    assert reference_ids("imports.wecom_search", {"items": [{"id": 900, "doc_id": 12}]}) == set()
    assert batch_ids("clean.job", {"id": 880, "batch_id": 87, "rows": [{"batch_id": 20}]}) == {87}
    assert batch_ids("clean.jobs", {"items": [{"id": 890, "batch_id": 87}, {"id": 891}]}) == {87}


@pytest.mark.parametrize("op", ["service.register", "service.ticket", "service.refresh_suggestion", "mcp.cs.ticket_register"])
def test_ticket_evidence_only(op):
    suggestion = {"kb": [{"doc_id": 32, "chunk_id": 66}, {"doc_id": 33}],
                  "steps_source": {"doc_id": 34}, "history": [{"id": 18, "doc_id": 44}]}
    data = suggestion if op.endswith("refresh_suggestion") else {"id": 9, "ticket": {"id": 24}, "suggestion": suggestion}
    assert reference_ids(op, {"data": data}) == {32, 33, 34}
    assert batch_ids(op, data) == set()


def test_mixed_hr_and_campus_sources():
    sources = [{"from": "kb", "url": "https://example.org/kb?doc=36"},
               {"from": "kb", "doc_id": 38, "url": "/kb?doc=37"},
               {"from": "kb", "url": "https://example.org/kb?q=值班"},
               {"from": "faq", "doc_id": 7, "url": "/kb?doc=7"}]
    assert reference_ids("hr.qa", {"sources": sources}) == {36, 38}
    assert reference_ids("operations.draft_proposal", {"id": 8, "sources": [{"id": 39}, {"id": 41}]}) == {39, 41}
    assert reference_ids("market.intel_brief", {"kb": {"ok": True, "result": 42}}) == {42}
    assert not reference_ids("market.intel_brief", {"kb": {"ok": False, "result": 42}})


@pytest.mark.parametrize("op", ["tender.start_check", "tender.reply", "tender.bid_check", "mcp.kb.bid_check"])
def test_bid_document_numbers_do_not_identify_knowledge(op):
    result = {"id": 99, "tender": {"id": 41, "doc_id": 2}, "bid": {"id": 44, "doc_id": 3}, "findings": [
        {"doc_id": 40, "evidence": [{"type": "bid", "doc_id": 4}, {"type": "tender", "doc_id": 5},
                                    {"type": "lexiang", "doc_id": 12}, {"type": "local", "url": "/kb?doc=14"}]}]}
    assert reference_ids(op, {"data": result, "files": [{"id": 60}]}) == {12, 14}


def test_tender_sources_and_library():
    result = {"id": 53, "references": [{"type": "material", "doc_id": 18},
                                       {"type": "local", "doc_id": 77}],
              "sections": [{"citations": [{"type": "lexiang", "doc_id": 54}, {"type": "bid", "doc_id": 11}],
                            "other_sources": [{"doc_id": 55, "chunk_id": 85}]}],
              "knowledge_ids": [77, 78]}
    assert reference_ids("tender.generation", result) == {54, 55, 77, 78}
    assert reference_ids("tender.library", {"案例": [{"source_doc_id": "up-xxx", "id": 64}],
                                           "资质": [{"source_doc_id": "up-yyy", "id": 65}]}) == {64, 65}
    assert not reference_ids("tender.doc", {"doc_id": 1, "id": 2, "source_doc_id": "up-abcd", "file": {"id": 9}})


def test_notification_links_followup_targets_and_untrusted_fields():
    notice = {"items": [{"link": "/imports?batch=6", "id": 1}, {"link": "/kb?doc=8", "id": 2},
                        {"ref_type": "import_batch", "ref_id": "25"}, {"ref_type": "kb_document", "ref_id": "29"},
                        {"link": "https://external.invalid/kb?doc=88"}, {"content": "/kb?doc=91"}]}
    assert reference_ids("notify.my_notifications", notice) == {8, 29}
    assert batch_ids("notify.my_notifications", notice) == {6, 25}
    follow = [{"target": {"kind": "knowledge", "id": "31"}}, {"target": {"kind": "import", "id": "15"}},
              {"target": {"kind": "clean", "id": "17"}}]
    assert reference_ids("record_followups.history", follow) == {31}
    assert batch_ids("record_followups.linked_record", follow) == {15}
    for op in (None, "", "wecom_cli.doc.get", "finance_data.vouchers", "hr.employees", "operations.task_detail"):
        assert not relevant(op)
        data = {"doc_id": 5, "batch_id": 7, "id": 1, "kb_doc_id": 6}
        assert not reference_ids(op, data) and not batch_ids(op, data)
    invalid = [None, 0, -1, True, False, 1.2, "abc", [], {}, 2**63, "9" * 5000]
    assert not reference_ids("kb.doc_chunks", [{"doc_id": n} for n in invalid])
    assert not batch_ids("imports.batch", [{"id": n} for n in invalid])


def test_history_regains_all_references_from_full_receipt(monkeypatch):
    from app.services import xiaoju_business as business, xiaoju_business_state as state
    from app.services import xiaoju_service as service, xiaoju_sessions as sessions

    task = {"id": "task", "user_id": 90, "business_results": [
        {"operation_id": "service.ticket", "data": {"suggestion": {"steps_source": {"doc_id": 41}}}},
        {"operation_id": "imports.batches", "data": {"items": [{"id": 1}]},
         "data_truncated": True, "result_id": "receipt"},
        {"operation_id": "hr.qa", "data": {"sources": [{"from": "kb", "url": "/kb?doc=42"}]}},
    ]}
    history = {"user_id": 90, "messages": [{"role": "assistant", "task_id": "task"}]}

    def read(kind, key, actor):
        assert (kind, key, actor) == ("results", "receipt", 90)
        return {"data": {"items": [{"id": 1}, {"id": 2, "kb_doc": {"id": 43}}]}}

    checks = []
    monkeypatch.setattr(state, "read", read)
    monkeypatch.setattr(service, "_load", lambda root, ident: task)
    monkeypatch.setattr(business, "check_documents", lambda user, ids, batches: checks.append((user, ids, batches)))
    sessions._verify_references(history)
    assert checks == [(90, [41, 42, 43], [1, 2])]
    assert history["checked_references"]
    sessions._verify_references(history)
    assert len(checks) == 2 and checks[0] == checks[1]


def test_missing_full_receipt_does_not_authorize_session(monkeypatch):
    from app.core.response import BizError, not_found
    from app.services import xiaoju_business_state as state, xiaoju_sessions as sessions

    def missing(*args):
        raise not_found("测试回执")

    monkeypatch.setattr(state, "read", missing)
    history = {"user_id": 90}
    sessions.index_status(history, {"id": "task", "business_results": [
        {"operation_id": "imports.batches", "data_truncated": True, "result_id": "missing"},
    ]})
    with pytest.raises(BizError) as caught:
        sessions._verify_references(history)
    assert caught.value.http_status == 403


def test_history_tracks_pending_drafts_and_unresolvable_truncation():
    from app.services import xiaoju_sessions as sessions

    history = {"user_id": 90}
    sessions.index_status(history, {"id": "task", "business_actions": [
        {"task_id": "task", "operation_id": "imports.confirm_kb", "request": {"path": {"batch_id": "55"}}},
        {"task_id": "task", "operation_id": "kb.edit_entry", "request": {"path": {"doc_id": "50"}}},
        {"task_id": "task", "operation_id": "tender.doc", "request": {"path": {"doc_id": 80}}},
    ]})
    assert history["batch_ids"] == [55] and history["knowledge_ids"] == [50]
    sessions.index_status(history, {"id": "next", "business_results": [
        {"operation_id": "kb.docs", "data_truncated": True},
    ]})
    assert history["unverified_receipt"]
