"""Regressions and end-to-end tool-path verification for Wave 4 Round 3 runtime root causes."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timezone
import io
import json
from types import SimpleNamespace

from openpyxl import Workbook
import pytest
from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, create_engine
from sqlalchemy.orm import Session, sessionmaker

from assistant_v2.backend.application import litigation_workbook, permissions
from assistant_v2.backend.application.tools import litigation as lit_tool
from assistant_v2.backend.application.tools import litigation_modules
from assistant_v2.backend.application.tools.litigation_w2 import decisions as w2_decisions
from biz.litigation.areas.pleading.arbitration_answer import prepare_answer
from biz.litigation.deadlines import urgent as urgent_deadlines
from biz.litigation.gates.fact_check import EventGroundingError
from biz.litigation.ledger.ops import LedgerInvariantError
from biz.litigation.ledger.store import LedgerStore
from biz.litigation.models import Audience, SourceAnchor
from biz.litigation.service import LitigationService
from biz.tabular_review import constants as tab_constants
from biz.tabular_review import task_executor as tab_executor
from database.models import Session as DbSession, TabularReviewCell, TabularReviewColumn, TabularReviewFile, TabularReviewTask


T0 = datetime(2026, 8, 10, 9, 0, tzinfo=timezone.utc)


def _boot_lit_service(matter_id: str, docs: dict[str, str], *, lead_user: str = "u_lead"):
    svc = LitigationService()
    svc.ingest_sources(
        matter_id,
        [
            {"doc_id": doc_id, "title": f"{doc_id}.txt", "blocks": {"b1": {"text": text}}}
            for doc_id, text in docs.items()
        ],
    )
    svc.apply_ops(
        matter_id,
        [{"op": "grant_role", "id": "G_LEAD", "user_id": lead_user, "role": "lead_counsel", "basis": "self_declared", "at": T0}],
        actor=f"lawyer:{lead_user}",
    )
    return svc


def _tool_run(*, uid: str = "u_lead", matter_id: str = "m1", agent_id: str = "main", allowed: list[str] | None = None, packet: dict | None = None):
    lit_scope = {"audience": "internal_team"}
    if packet is not None:
        lit_scope["packet"] = packet
    return {
        "runId": "run_1",
        "sessionId": "sess_1",
        "uid": uid,
        "agentId": agent_id,
        "mandate": {
            "id": "mand_1",
            "projectId": matter_id,
            "access": [{"object": {"kind": "project", "id": matter_id}, "mode": "write"}],
            "allowedActions": allowed or [
                "read_project_file",
                "write_version",
                "litigation_write",
                "litigation_decision",
                "write_deadline",
                "set_privilege",
                "read_source",
            ],
            "litigation": lit_scope,
        },
        "projectId": matter_id,
    }


def _patch_tool_runtime(monkeypatch, svc: LitigationService):
    monkeypatch.setattr(permissions, "current", lambda: SimpleNamespace(project_mode=lambda db, mid, uid: "write"))
    monkeypatch.setattr(permissions, "litigation", lambda db, priv=(): svc)
    monkeypatch.setattr(lit_tool, "source_readable", lambda db, run, ev: True)
    monkeypatch.setattr(lit_tool, "require_fence", lambda db, caller: None)
    monkeypatch.setattr(lit_tool, "require_human_act", lambda db, caller, act, args: None, raising=False)
    monkeypatch.setattr(lit_tool, "_verify_human_act", lambda db, run, args, caller, tool: None)
    monkeypatch.setattr(litigation_modules, "require_fence", lambda db, caller: None)
    monkeypatch.setattr(litigation_modules, "authorized_ref", lambda db, run, fid: {"origin": "project", "fileId": fid, "version": "v1"})
    monkeypatch.setattr(litigation_modules, "record_call", lambda db, service, matter_id, run, caller, tool, summary, **kw: {
        "tool": tool, "summary": summary, "status": kw.get("status", "returned"),
    })


def test_task1_tabular_empty_retrieval_falls_back_to_compiled_blocks_and_never_fakes_completed(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    for model in (DbSession, TabularReviewTask, TabularReviewFile, TabularReviewColumn, TabularReviewCell):
        model.__table__.create(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)

    @contextmanager
    def _db_ctx():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(tab_executor, "get_db_context", _db_ctx)
    monkeypatch.setattr(
        tab_executor,
        "mutate_cell_ext_with_cas",
        lambda db, *, session_id, cell_id, task_id, mutation, required=True: _apply_cas_sqlite(
            db, session_id=session_id, cell_id=cell_id, task_id=task_id, mutation=mutation
        ),
    )

    with SessionLocal() as db:
        db.add(DbSession(sessionId="sess_fb", uid="u1", status="active", type=tab_constants.SESSION_TYPE))
        db.add(TabularReviewTask(
            task_id="task_fb", session_id="sess_fb", uid="u1", chat_id="c1",
            idempotency_key="ik_fb", run_mode="force", scope="all", status="running", total_count=2,
        ))
        db.add(TabularReviewFile(
            review_file_id="row_1", session_id="sess_fb", file_id="f_large",
            folder_id="folder_1", filename_snapshot="notice.pdf", status="active",
        ))
        db.add(TabularReviewFile(
            review_file_id="row_2", session_id="sess_fb", file_id="f_empty",
            folder_id="folder_1", filename_snapshot="blank.pdf", status="active",
        ))
        db.add(TabularReviewColumn(
            column_id="col_1", session_id="sess_fb", name="Notice Date",
            type="text", instruction="Extract notice date", version=1, status="active",
        ))
        db.add(TabularReviewCell(
            cell_id="cell_with_blocks", session_id="sess_fb", review_file_id="row_1",
            column_id="col_1", task_id="task_fb", column_version=1, status="pending",
            ext=json.dumps({"comments": [{"id": "c1", "text": "keep"}], "verification": True, "verification_uid": "u1"}),
        ))
        db.add(TabularReviewCell(
            cell_id="cell_empty_blocks", session_id="sess_fb", review_file_id="row_2",
            column_id="col_1", task_id="task_fb", column_version=1, status="pending",
            ext=json.dumps({"comments": [{"id": "c2", "text": "keep-empty"}], "verification": True, "verification_uid": "u1"}),
        ))
        db.commit()

    executor = tab_executor.TabularTaskExecutor()

    async def _empty_retrieve(**kwargs):
        return []

    seen_evidence: list[list[dict]] = []

    async def _fake_extract(**kwargs):
        seen_evidence.append(list(kwargs["evidence_by_column"]["col_1"]))
        resp = SimpleNamespace(
            data={
                "results": [{
                    "column_id": "col_1",
                    "content": "Termination notice dated 14 August 2026.",
                    "reason": "Direct notice text",
                    "citation_block_ids": ["blk_1"],
                }]
            },
            tool_trace=[],
            usage={"request_prompt_chars": 100, "prompt_tokens": 20, "completion_tokens": 10},
            model="test-model",
        )
        return resp, []

    large_blocks = [{"block_id": f"blk_{i}", "content": f"Clause {i}: Termination notice dated 14 August 2026." if i == 1 else f"Clause {i} filler.", "page": 1}
                    for i in range(1, 45)]
    contexts = {
        "f_large": {
            "file_id": "f_large",
            "folder_id": "folder_1",
            "filename": "notice.pdf",
            "root_folder_type": "project",
            "block_count": len(large_blocks),
            "char_count": sum(len(b["content"]) for b in large_blocks),
            "source_evidence": large_blocks,
        },
        "f_empty": {
            "file_id": "f_empty",
            "folder_id": "folder_1",
            "filename": "blank.pdf",
            "root_folder_type": "project",
            "block_count": 45,
            "char_count": 60000,
            "source_evidence": [{"block_id": "blk_blank", "content": "   "}],
        },
    }

    async def _fake_get_context(*, file_id, folder_id, filename):
        return contexts[file_id]

    monkeypatch.setattr(executor, "_get_file_context", _fake_get_context)
    monkeypatch.setattr(executor, "_retrieve_knowledge_evidence", _empty_retrieve)
    monkeypatch.setattr(executor, "_extract_with_output_retries", _fake_extract)

    # 1. File exceeds short-doc threshold (>40 blocks) and retrieval returns []: must fall back to compiled blocks.
    usage = asyncio.run(executor._process_cell_batch("task_fb", ["cell_with_blocks"], "project"))
    assert usage is not None and len(seen_evidence) == 1 and len(seen_evidence[0]) == 44

    # 2. Retrieval returns [] and there are NO usable source blocks: must NEVER mark completed/content=""; mark failed + TABULAR_NO_SOURCE_BLOCKS.
    empty_usage = asyncio.run(executor._process_cell_batch("task_fb", ["cell_empty_blocks"], "project"))
    assert empty_usage is None

    with SessionLocal() as db:
        ok_cell = db.query(TabularReviewCell).filter(TabularReviewCell.cell_id == "cell_with_blocks").one()
        bad_cell = db.query(TabularReviewCell).filter(TabularReviewCell.cell_id == "cell_empty_blocks").one()
        task = db.query(TabularReviewTask).filter(TabularReviewTask.task_id == "task_fb").one()
        executor._finish_from_counts(db, task)
        assert ok_cell.status == "completed" and "14 August 2026" in ok_cell.content
        assert bad_cell.status == "failed"
        assert bad_cell.error_code == tab_constants.ERROR_NO_SOURCE_BLOCKS == "TABULAR_NO_SOURCE_BLOCKS"
        bad_ext = json.loads(bad_cell.ext)
        assert bad_ext["result_state"] == "failed"
        assert bad_ext["comments"] == [{"id": "c2", "text": "keep-empty"}]
        assert bad_ext["verification"] is True and bad_ext["verification_uid"] == "u1"
        assert task.status == "partial_failed" and task.failed_count == 1


def _apply_cas_sqlite(db, *, session_id, cell_id, task_id, mutation):
    cell = db.query(TabularReviewCell).filter(
        TabularReviewCell.session_id == session_id,
        TabularReviewCell.cell_id == cell_id,
        TabularReviewCell.task_id == task_id,
    ).one()
    ext = json.loads(cell.ext) if cell.ext else {}
    updates = mutation(cell, ext)
    for col_attr, val in updates.items():
        setattr(cell, col_attr.key, val)
    cell.ext = json.dumps(ext, ensure_ascii=False)
    db.commit()
    return cell


def test_task1_sync_import_gives_file_read_guidance_when_zero_accepted(monkeypatch):
    svc = _boot_lit_service("M-TAB-ZERO", {"f_contract": "Party A signed on 2026-08-01."})
    _patch_tool_runtime(monkeypatch, svc)
    monkeypatch.setattr(litigation_modules, "_admitted_hash", lambda db, run, doc: "hash_1")
    run = _tool_run(matter_id="M-TAB-ZERO")

    class _TabularStub:
        def __init__(self, payload):
            self.payload = payload

        def status(self, *, uid, session_id, wait_seconds=0):
            return dict(self.payload)

    expected_msg = (
        "表格审阅未产出带原文引文的记录，请直接用 `file_read` 阅读原件并用 `lit_apply_ops` 写入事件与规则，不要继续轮询表格。"
    )

    fake_db = SimpleNamespace(rollback=lambda: None, commit=lambda: None)

    # All cells completed without citations
    no_cite_port = _TabularStub({
        "sessionId": "tab_1", "taskId": "tt_1", "status": "completed", "taskStatus": "completed",
        "completed": 1, "total": 1,
        "cells": [{"cellId": "c1", "fileId": "f_contract", "fileHash": "hash_1", "status": "completed", "content": "Summary", "citations": []}],
    })
    res_nc = litigation_modules.lit_tabular_sync(
        fake_db, run,
        {"matterId": "M-TAB-ZERO", "mode": "sync_import", "audience": "internal_team", "tabularSessionId": "tab_1"},
        {"idempotencyKey": "k_tab_nc"}, storage=None, tabular=no_cite_port,
    )
    assert not res_nc.get("isError"), res_nc
    assert res_nc["data"]["accepted"] == 0
    assert res_nc["data"]["rejected"][0]["reason"] == "no_citation"
    assert res_nc["text"] == expected_msg

    # All cells failed (TABULAR_NO_SOURCE_BLOCKS)
    failed_port = _TabularStub({
        "sessionId": "tab_2", "taskId": "tt_2", "status": "failed", "taskStatus": "failed",
        "completed": 0, "total": 1,
        "cells": [{"cellId": "c2", "fileId": "f_contract", "fileHash": "hash_1", "status": "failed", "errorCode": "TABULAR_NO_SOURCE_BLOCKS", "content": "", "citations": []}],
    })
    res_fail = litigation_modules.lit_tabular_sync(
        fake_db, run,
        {"matterId": "M-TAB-ZERO", "mode": "sync_import", "audience": "internal_team", "tabularSessionId": "tab_2"},
        {"idempotencyKey": "k_tab_fail"}, storage=None, tabular=failed_port,
    )
    assert not res_fail.get("isError"), res_fail
    assert res_fail["data"]["accepted"] == 0
    assert res_fail["data"]["notCompleted"] == 0
    assert res_fail["data"]["rejected"][0]["reason"] == "TABULAR_NO_SOURCE_BLOCKS"
    assert res_fail["text"] == expected_msg

    st_fail = litigation_modules.lit_tabular_sync(
        fake_db, run,
        {"matterId": "M-TAB-ZERO", "mode": "summarize_status", "audience": "internal_team", "tabularSessionId": "tab_2"},
        {"idempotencyKey": "k_tab_st_fail"}, storage=None, tabular=failed_port,
    )
    assert "file_read" in st_fail["text"] and "lit_apply_ops" in st_fail["text"] and "nextCall" not in st_fail["data"]


def test_task2_unifies_hold_for_jurisdiction_and_supports_preliminary_notice(monkeypatch):
    svc = LitigationService()
    svc.ingest_sources(
        "M-HOLD-SYNC",
        [
            {"doc_id": "notice", "title": "notice.pdf", "exhibit_label": "Ex. R-1",
             "blocks": {"b1": {"text": "On 7 August 2026, Claimant: Alpha Corp served Notice on Respondent: Beta Ltd."}}},
            {"doc_id": "rule_doc", "title": "rule_doc.txt",
             "blocks": {"b1": {"text": "HKIAC Rules Article 5.1: Respondent shall submit an Answer within 30 days."}}},
        ],
    )
    svc.apply_ops(
        "M-HOLD-SYNC",
        [{"op": "grant_role", "id": "G_LEAD", "user_id": "u_lead", "role": "lead_counsel", "basis": "self_declared", "at": T0}],
        actor="lawyer:u_lead",
    )
    _patch_tool_runtime(monkeypatch, svc)
    run = _tool_run(matter_id="M-HOLD-SYNC")

    r1 = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-HOLD-SYNC",
            "ops": [
                {"op": "upsert_proceeding", "item": {"id": "proc_arb", "forum": "HKIAC", "stage": "notice", "proceeding_type": "international_arbitration"}},
                {"op": "upsert_event", "item": {
                    "event_id": "E_NOTICE",
                    "summary": "2026年8月7日被申请人收到仲裁通知",
                    "anchors": [{"doc_id": "notice", "block_id": "b1", "quote": "On 7 August 2026, Claimant: Alpha Corp served Notice on Respondent: Beta Ltd."}],
                }},
                {"op": "open_task", "id": "task_high_risk", "kind": "DRAFT", "proceeding_id": "proc_arb",
                 "deliverable_kind": "Jurisdiction Objection Application",
                 "routing": {"task_scope": "SINGLE_DOCUMENT", "relevant_doc_ids": ["notice"], "target": "COURT_PLEADING",
                             "baseline": "CLEAR", "needs_minimal_rule_discovery": False, "risks": ["HIGH_RISK_PROCEDURE"]}},
                {"op": "open_task", "id": "task_prelim", "kind": "DRAFT", "proceeding_id": "proc_arb",
                 "deliverable_kind": "Respondent First Submission", "preliminary_notice": True,
                 "routing": {"task_scope": "SINGLE_DOCUMENT", "relevant_doc_ids": ["notice"], "target": "OTHER",
                             "baseline": "CLEAR", "needs_minimal_rule_discovery": False, "risks": []}},
                {"op": "open_task", "id": "task_counter", "kind": "DRAFT", "proceeding_id": "proc_arb",
                 "deliverable_kind": "Answer and Counterclaim", "preliminary_notice": True,
                 "routing": {"task_scope": "SINGLE_DOCUMENT", "relevant_doc_ids": ["notice"], "target": "OTHER",
                             "baseline": "CLEAR", "needs_minimal_rule_discovery": False, "risks": ["HIGH_RISK_PROCEDURE"]}},
            ],
        },
        {"idempotencyKey": "k_t2_open"},
    )
    assert not r1.get("isError"), r1
    routes = r1["data"]["taskRoutes"]
    assert routes["task_high_risk"]["hold_for_jurisdiction"] is True
    assert "HIGH_RISK_PROCEDURE" in routes["task_high_risk"]["hold_reasons"]
    assert routes["task_high_risk"]["full_draft_blocked"] is True
    assert routes["task_prelim"]["preliminary_notice"] is True
    assert routes["task_prelim"]["preliminary_notice_eligible"] is True
    assert routes["task_prelim"]["full_draft_blocked"] is False
    # Counterclaim / merits defense remains strictly blocked even if preliminary_notice=True is passed.
    assert routes["task_counter"]["preliminary_notice_eligible"] is False
    assert routes["task_counter"]["hold_for_jurisdiction"] is True

    # Backward-compatible MatterTask serialization keeps preliminary_notice omitted when False.
    state_now = svc.store.read("M-HOLD-SYNC")
    assert "preliminary_notice" not in state_now.intake.tasks["task_high_risk"].model_dump()
    assert state_now.intake.tasks["task_prelim"].model_dump()["preliminary_notice"] is True

    status_res = lit_tool.lit_workflow(None, run, {"matterId": "M-HOLD-SYNC", "view": "status"})
    assert not status_res.get("isError"), status_res
    by_id = {t["id"]: t for t in status_res["data"]["tasks"]}
    assert by_id["task_high_risk"]["routing"]["hold_for_jurisdiction"] is True
    assert by_id["task_high_risk"]["routing"]["hold_reasons"] == routes["task_high_risk"]["hold_reasons"]

    # Attempting FULL_DRAFT on task_high_risk fails with matching holdReasons (no false/blocked contradiction).
    draft_hr = lit_tool.lit_apply_ops(
        None, run,
        {"matterId": "M-HOLD-SYNC", "ops": [{"op": "draft_brief", "id": "brief_hr", "task_id": "task_high_risk",
                                             "audience": "internal_team", "output_level": "FULL_DRAFT",
                                             "facts": [{"event_id": "E_NOTICE"}]}]},
        {"idempotencyKey": "k_t2_draft_hr"},
    )
    assert not draft_hr.get("isError"), draft_hr
    monkeypatch.setattr(lit_tool, "_verify_human_act", lambda db, run, args, caller, tool: T0)
    lock_hr = lit_tool.lit_human_act(
        None, run,
        {"matterId": "M-HOLD-SYNC", "act": {"op": "lock_brief", "brief_id": "brief_hr", "proceeding_id": "proc_arb"}},
        {"idempotencyKey": "k_t2_lock_hr", "interactionId": "int_hr"},
    )
    assert lock_hr["isError"] is True and lock_hr["data"]["code"] == "LIT_BRIEF_OUTPUT_LEVEL"
    assert "HIGH_RISK_PROCEDURE" in lock_hr["data"]["holdReasons"]
    assert "HIGH_RISK_PROCEDURE" in lock_hr["text"]

    # Activating JURISDICTION pack and then resolving it with a settled JURISDICTION_LAW card clears hold_for_jurisdiction.
    r_act_j = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-HOLD-SYNC",
            "ops": [
                {"op": "set_pack", "task_id": "task_high_risk", "pack": "JURISDICTION", "state": "ACTIVE",
                 "signal": "High risk procedure", "signal_anchor": {"doc_id": "notice", "block_id": "b1", "quote": "On 7 August 2026, Claimant: Alpha Corp served Notice on Respondent: Beta Ltd."}},
                {"op": "open_card", "id": "card_j", "kind": "DECIDE", "subject": "JURISDICTION_LAW",
                 "proceeding_id": "proc_arb",
                 "question": "确认管辖与程序策略？", "strongest_counter": "程序风险",
                 "if_silent": "暂停", "root_cause": "高风险程序", "blocks": ["lock_brief"],
                 "options": [
                     {"key": "GO", "label": "继续", "effect": "解除阻断", "reversible": True},
                     {"key": "HOLD", "label": "暂缓", "effect": "维持阻断", "reversible": True},
                 ]},
            ],
        },
        {"idempotencyKey": "k_t2_act_jur"},
    )
    assert not r_act_j.get("isError"), r_act_j
    assert "JURISDICTION_PACK_ACTIVE" in r_act_j["data"]["taskRoutes"]["task_high_risk"]["hold_reasons"]
    svc.apply_ops(
        "M-HOLD-SYNC",
        [
            {"op": "record_reply", "card_id": "card_j", "interaction_id": "int_j", "raw_text": "", "choice": "GO", "by_user": "u_lead",
             "at": T0.isoformat()},
            {"op": "set_pack", "task_id": "task_high_risk", "pack": "JURISDICTION", "state": "RESOLVED", "resolved_by": "card_j"},
        ],
        actor="lawyer:u_lead",
    )
    st_cleared = lit_tool.lit_workflow(None, run, {"matterId": "M-HOLD-SYNC", "view": "status"})
    by_id_cleared = {t["id"]: t for t in st_cleared["data"]["tasks"]}
    assert by_id_cleared["task_high_risk"]["routing"]["hold_for_jurisdiction"] is False
    assert by_id_cleared["task_high_risk"]["routing"]["hold_reasons"] == []

    # Preliminary notice task with custom title succeeds via preliminary_notice=True + waiver check.
    res_prelim = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-HOLD-SYNC",
            "ops": [
                {"op": "upsert_rule", "item": {
                    "id": "R_HKIAC_5", "category": "管辖和适用法", "jurisdiction": "HK", "proceeding_id": "proc_arb",
                    "rule_layer": 2, "source_ref": "https://www.hkiac.org/rules/art5", "version": "2024",
                    "language": "en", "text_kind": "original", "source_status": "FOUND",
                    "applicability": "Applies to HKIAC administered arbitrations.",
                    "search_scope": "HKIAC Rules Article 5 (Answer to Notice of Arbitration)",
                    "effective_from": "2024-06-01",
                    "scope_all_drafts": True,
                    "text": "HKIAC Rules Article 5.1: Respondent shall submit an Answer within 30 days.",
                }},
                {"op": "record_waiver_check", "id": "wc_1", "proceeding_id": "proc_arb",
                 "objection": "jurisdiction_objection", "basis_rule_id": "R_HKIAC_5", "loss_of_right": False},
                {"op": "draft_brief", "id": "brief_prelim", "task_id": "task_prelim",
                 "audience": "internal_team", "output_level": "FULL_DRAFT",
                 "authorities": ["R_HKIAC_5"],
                 "prohibited": ["NO_ADMISSIONS", "NO_WAIVER", "NO_SETTLEMENT", "NO_INTERNAL_ANALYSIS"],
                 "facts": [{"event_id": "E_NOTICE"}]},
            ],
        },
        {"idempotencyKey": "k_t2_prelim"},
    )
    assert not res_prelim.get("isError"), res_prelim
    lock_prelim = lit_tool.lit_human_act(
        None, run,
        {"matterId": "M-HOLD-SYNC", "act": {"op": "lock_brief", "brief_id": "brief_prelim", "proceeding_id": "proc_arb"}},
        {"idempotencyKey": "k_t2_lock_prelim", "interactionId": "int_p"},
    )
    assert not lock_prelim.get("isError"), lock_prelim

    pkt_res = lit_tool.lit_workflow(
        None, _tool_run(matter_id="M-HOLD-SYNC", agent_id="drafting", packet={"kind": "brief", "id": "brief_prelim"}),
        {"matterId": "M-HOLD-SYNC", "view": "packet", "id": "brief_prelim"},
    )
    assert not pkt_res.get("isError"), pkt_res
    pkt = pkt_res["data"]["packet"]
    assert pkt["task"]["preliminary_notice"] is True
    checked_ans = prepare_answer(
        pkt, brief_version=pkt["version"],
        text=(
            "ANSWER TO NOTICE OF ARBITRATION\n"
            "Working Draft - Unsigned - Not for Service\n"
            "Alpha Corp (Claimant)\n"
            "Beta Ltd (Respondent)\n"
            "1. On 7 August 2026 Beta Ltd received the Notice from Alpha Corp.\n"
            "2. [Complete communication and transmission details]\n"
            "For Beta Ltd\n"
            "[Signature block]\n"
            "[Date]"
        ),
        paragraphs={"1": ["E_NOTICE"], "2": ["E_NOTICE"]},
        caption=["E_NOTICE"],
    )
    assert checked_ans["title"] == "ANSWER TO NOTICE OF ARBITRATION" and checked_ans["unsigned"] is True and checked_ans["service_confirmed"] is False


def test_task3_workbook_safe_formula_allowlist_and_dangerous_blocks():
    safe_formulas = [
        "=DATE(2026, 8, 15)",
        '=DATEDIF(A1, B1, "D")',
        "=DAYS(B1, A1)",
        "=EDATE(A1, 6)",
        "=EOMONTH(A1, 0)",
        "=YEAR(A1) + MONTH(A1) + DAY(A1)",
        "=IFERROR(VLOOKUP(A1, B1:C10, 2, FALSE), 0)",
        "=IF(ISBLANK(A1), 0, IF(ISNUMBER(A1), ABS(A1), 0))",
        "=AND(A1>0, OR(B1>0, NOT(C1=0)))",
        "=INT(A1) + FLOOR(B1, 1) + CEILING(C1, 5) + POWER(2, 3) + PRODUCT(D1:D3)",
        '=SUMIFS(A1:A5, B1:B5, ">0") + COUNTIFS(B1:B5, ">0")',
        '=INDEX(A1:A10, MATCH("x", B1:B10, 0))',
        '=CONCAT(LEFT(A1, 2), MID(B1, 2, 3), RIGHT(C1, 1), TEXT(D1, "0.00"), LEN(E1))',
        "=_xlfn.CONCAT(A1, B1)",
    ]
    for formula in safe_formulas:
        litigation_workbook._check_formula(formula)

    # Also verify a real saved .xlsx package containing =DATE() passes workbook_formula_health.
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "2026-08-01"
    ws["B1"] = "=DATE(2026, 8, 15)"
    buf = io.BytesIO()
    wb.save(buf)
    from assistant_v2.backend.infrastructure.adapters.file_text import workbook_formula_health
    from openpyxl import load_workbook
    health = workbook_formula_health(buf.getvalue())
    assert health["total"] == 1 and health["errors"] == 0
    buf.seek(0)
    saved_wb = load_workbook(buf, data_only=False)
    litigation_workbook._check_formula(saved_wb.active["B1"].value)
    saved_wb.close()

    dangerous_formulas = [
        '=HYPERLINK("https://evil.invalid", "click")',
        '=WEBSERVICE("https://evil.invalid")',
        '=IMPORTXML("https://evil.invalid", "//a")',
        '=INDIRECT("A1")',
        '=EVALUATE("1+1")',
        '=CALL("kernel32", "Beep", "JJJ")',
        '=_xlfn.WEBSERVICE("https://evil.invalid")',
    ]
    for bad_formula in dangerous_formulas:
        with pytest.raises(ValueError, match="LIT_WORKBOOK_FORMULA_INVALID"):
            litigation_workbook._check_formula(bad_formula)


def test_task4_decisions_match_by_card_id_and_client_reply_preserves_batch_errors(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    meta = MetaData()
    runs_tbl = Table(
        "assistant_v2_runs", meta,
        Column("run_id", String(64), primary_key=True),
        Column("session_id", String(64)), Column("status", String(32)),
        Column("parent_run_id", String(64)), Column("root_run_id", String(64)),
        Column("cancel_requested", String(16)), Column("pause_requested", String(16)),
        Column("agent_id", String(32)), Column("input_id", String(64)),
        Column("waiting_kind", String(32)), Column("termination_reason", String(64)),
        Column("current_step_text", Text), Column("created_at", DateTime),
        Column("viewed_at", DateTime), Column("outcome_json", Text),
        Column("project_id", String(64)), Column("uid", String(64)),
        Column("conversation_id", String(64)), Column("budget_json", Text),
        Column("usage_json", Text), Column("updated_at", DateTime),
        Column("settled_at", DateTime), Column("mandate_json", Text),
    )
    inter_tbl = Table(
        "assistant_v2_interactions", meta,
        Column("interaction_id", String(64), primary_key=True),
        Column("run_id", String(64)), Column("session_id", String(64)),
        Column("type", String(32)), Column("form_json", Text),
        Column("status", String(32)), Column("surface_run_id", String(64)),
        Column("source_agent", String(32)), Column("answer_json", Text),
        Column("answered_by", String(64)), Column("answer_source", String(32)),
        Column("answer_request_id", String(64)), Column("close_reason", Text),
        Column("resolved_at", DateTime),
    )
    meta.create_all(engine)

    svc = _boot_lit_service(
        "M-T4-BATCH",
        {"email_doc": "Client wrote: We confirm the settlement floor stays strictly at 700,000."},
    )
    _patch_tool_runtime(monkeypatch, svc)
    run = _tool_run(matter_id="M-T4-BATCH")

    open_card_res = lit_tool.lit_apply_ops(
        None, run,
        {"matterId": "M-T4-BATCH", "ops": [{
            "op": "open_card", "id": "card_jur", "kind": "DECIDE", "subject": "JURISDICTION_LAW",
            "question": "是否就香港仲裁庭管辖权保留异议？",
            "strongest_counter": "实体答辩可能构成放弃管辖异议",
            "if_silent": "暂不提交实体答辩", "root_cause": "管辖权异议口径",
            "blocks": ["lock_brief", "release_external"],
            "options": [
                {"key": "RESERVE", "label": "保留异议", "effect": "仅作初步答复", "reversible": True},
                {"key": "WAIVE", "label": "放弃异议", "effect": "进入实体答辩", "reversible": False},
            ],
        }]},
        {"idempotencyKey": "k_t4_card"},
    )
    assert not open_card_res.get("isError"), open_card_res

    fixed_keys = ["RESERVE", "WAIVE", "NONE_FIT", "NEED_MORE_INFO", "DEFER"]
    opts = [{"id": k, "label": k} for k in fixed_keys]
    with Session(engine) as db:
        db.execute(runs_tbl.insert().values(run_id="r_ask", session_id="s_ask", project_id="M-T4-BATCH", uid="u_lead", agent_id="main"))
        db.execute(inter_tbl.insert().values(
            interaction_id="int_scoped", run_id="r_ask", session_id="s_ask",
            type="decision_request", status="answered", answer_source="user", answered_by="u_lead",
            resolved_at=T0.replace(tzinfo=None),
            form_json=json.dumps({
                "type": "decision_request",
                "question": "是否就香港仲裁庭管辖权保留异议?（请点击确认）",
                "scope": {"subjectId": "card_jur", "subject": "管辖权口径"},
                "options": opts,
            }, ensure_ascii=False),
            answer_json=json.dumps({"choice": "RESERVE"}),
        ))
        db.execute(inter_tbl.insert().values(
            interaction_id="int_punct", run_id="r_ask", session_id="s_ask",
            type="decision_request", status="answered", answer_source="user", answered_by="u_lead",
            resolved_at=T0.replace(tzinfo=None),
            form_json=json.dumps({
                "type": "decision_request",
                "question": " 是否就香港仲裁庭管辖权保留异议 ? ",
                "options": opts,
            }, ensure_ascii=False),
            answer_json=json.dumps({"choice": "RESERVE"}),
        ))
        db.execute(inter_tbl.insert().values(
            interaction_id="int_unrelated", run_id="r_ask", session_id="s_ask",
            type="decision_request", status="answered", answer_source="user", answered_by="u_lead",
            resolved_at=T0.replace(tzinfo=None),
            form_json=json.dumps({
                "type": "decision_request",
                "question": "完全不相关的另一个问题？",
                "options": opts,
            }, ensure_ascii=False),
            answer_json=json.dumps({"choice": "RESERVE"}),
        ))
        db.commit()

        monkeypatch.setattr(w2_decisions.interactions, "answered_at", lambda _db, _iid: T0)
        state = svc.store.read("M-T4-BATCH")
        enriched_scoped = w2_decisions.reply(db, run, state, {"op": "record_reply", "card_id": "card_jur", "interaction_id": "int_scoped"})
        assert enriched_scoped["choice"] == "RESERVE"
        enriched_punct = w2_decisions.reply(db, run, state, {"op": "record_reply", "card_id": "card_jur", "interaction_id": "int_punct"})
        assert enriched_punct["choice"] == "RESERVE"
        with pytest.raises(ValueError, match="LIT_REPLY_NOT_ANSWERED"):
            w2_decisions.reply(db, run, state, {"op": "record_reply", "card_id": "card_jur", "interaction_id": "int_unrelated"})

    # record_client_reply mixed with sibling errors must preserve ALL batch indices & errors.
    bad_batch = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-T4-BATCH",
            "ops": [
                {
                    "op": "upsert_rule",
                    "item": {
                        "id": "R_OK", "category": "管辖和适用法", "jurisdiction": "HK",
                        "source_ref": "https://example.invalid/r", "version": "1",
                        "language": "en", "text_kind": "original", "source_status": "FOUND", "text": "Rule text.",
                    },
                },
                {
                    "op": "record_client_reply",
                    "item_id": "GAP_1", "asserted_by": "Client", "text": "Client reply text",
                    "anchor": {"doc_id": "email_doc", "block_id": "b1", "quote": "Different mismatched quote"},
                },
                {
                    "op": "upsert_event",
                    "item": {
                        "event_id": "E_BAD_EVENT",
                        "summary": "2026-09-28支付USD 99999",
                        "anchors": [{"doc_id": "email_doc", "block_id": "b1", "quote": "We confirm the settlement floor stays strictly at 700,000."}],
                    },
                },
            ],
        },
        {"idempotencyKey": "k_t4_batch_1"},
    )
    assert bad_batch["isError"] is True
    err_fields = [e["field"] for e in bad_batch["data"]["errors"]]
    assert any(f[:2] == ["ops", 1] for f in err_fields), bad_batch
    assert any(f[:2] == ["ops", 2] for f in err_fields), bad_batch
    assert not any(f[:2] == ["ops", 0] for f in err_fields), bad_batch

    # Missing required field (ValidationError) on record_client_reply at index 0 must still check index 1!
    bad_schema_batch = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-T4-BATCH",
            "ops": [
                {"op": "record_client_reply", "item_id": "GAP_1", "asserted_by": "Client", "anchor": {}},
                {
                    "op": "upsert_event",
                    "item": {
                        "event_id": "E_BAD_EVENT_2",
                        "summary": "涉及五批货物",
                        "anchors": [{"doc_id": "email_doc", "block_id": "b1", "quote": "We confirm the settlement floor stays strictly at 700,000."}],
                    },
                },
            ],
        },
        {"idempotencyKey": "k_t4_batch_2"},
    )
    assert bad_schema_batch["isError"] is True
    err_fields_2 = [e["field"] for e in bad_schema_batch["data"]["errors"]]
    assert any(f[:2] == ["ops", 0] for f in err_fields_2), bad_schema_batch
    assert any(f[:2] == ["ops", 1] for f in err_fields_2), bad_schema_batch


def test_task5_fact_check_allows_chinese_structural_overview_without_relaxing_fabrication():
    svc = _boot_lit_service(
        "M-FC-ZH",
        {
            "eml_en": (
                "Within 28 days, Respondent attached the notice, response, and exhibit schedule "
                "and raised two objections in the correspondence."
            ),
            "cn_days": "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。",
            "cn_contracts": "双方共签订两份合同。",
        },
    )

    valid_summaries = [
        ("E_ZH_1", "eml_en", "Within 28 days, Respondent attached the notice, response, and exhibit schedule and raised two objections in the correspondence.",
         "双方在第一轮程序中提交附件并提出两层异议及一项请求"),
        ("E_ZH_2", "eml_en", "Within 28 days, Respondent attached the notice, response, and exhibit schedule and raised two objections in the correspondence.",
         "第1轮往来中，被申请人提出2层异议并附1项请求，28天内回复一份通知"),
        ("E_ZH_3", "cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。",
         "买方确认收到一份通知，并须于30天内支付总价50万元"),
    ]
    for event_id, doc_id, quote, summary in valid_summaries:
        svc.apply_ops(
            "M-FC-ZH",
            [{"op": "upsert_event", "item": {"event_id": event_id, "summary": summary,
                                             "anchors": [{"doc_id": doc_id, "block_id": "b1", "quote": quote}]}}],
            actor="skill:litigation",
        )

    fabricated = [
        ("eml_en", "Within 28 days, Respondent attached the notice, response, and exhibit schedule and raised two objections in the correspondence.", "涉及三批材料"),
        ("eml_en", "Within 28 days, Respondent attached the notice, response, and exhibit schedule and raised two objections in the correspondence.", "涉及三批材料，共99份"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "买方逾期一天付款80万元"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "2026年9月28日依第8条及INV-9999付款"),
        ("cn_contracts", "双方共签订两份合同。", "签订一张协议"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "收到四份文件"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "签署三份文书"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "详见合同第99节"),
        ("cn_days", "买方须于30天内付款，逾期按每日万分之五计息，总价50万元。", "提出99点异议"),
    ]
    for idx, (doc_id, quote, bad_summary) in enumerate(fabricated):
        with pytest.raises(EventGroundingError):
            svc.apply_ops(
                "M-FC-ZH",
                [{"op": "upsert_event", "item": {"event_id": f"E_BAD_{idx}", "summary": bad_summary,
                                                 "anchors": [{"doc_id": doc_id, "block_id": "b1", "quote": quote}]}}],
                actor="skill:litigation",
            )

    # Linear-time regex guard (no quadratic backtracking on long Chinese numeral runs).
    import time
    from biz.litigation.gates import fact_check
    t0 = time.perf_counter()
    fact_check._numeric_claims("一" * 10000 + "份", ignore_structural=True)
    assert (time.perf_counter() - t0) < 0.15


def test_task6_urgent_global_rules_and_limitation_risk_pending_guard(monkeypatch):
    # 1. urgent.py works globally and via configurable provision rules while keeping HK checks intact.
    ticket_sg = SimpleNamespace(
        jurisdiction="Singapore",
        neutral_question="What urgent interim protective measure preserves the arbitration claim?",
        required_coverage=[],
        version_date="2026-08-10",
        case_check_date="2026-08-10",
        proceeding_id="proc_sg",
    )
    req = SimpleNamespace(cases=[], mustAnswer=[])
    assessment_sg = {
        "status": "OK",
        "proceeding_id": "proc_sg",
        "bar_check": {"confirmed_bar_date": "2026-08-20"},
        "earliest_candidate_bar_date": "2026-08-20",
        "publication_checks": [{
            "issue": "protect",
            "publication": "singapore/arbitration/commencement_and_interim_measures",
            "question": "What commences arbitration and preserves interim relief?",
        }],
    }
    prot = urgent_deadlines.protective_request(ticket_sg, req, assessment_sg)
    assert prot["publication"] == "singapore/arbitration/commencement_and_interim_measures"

    review_sg = urgent_deadlines.review_results(
        assessment_sg,
        {**prot, "jurisdiction": "Singapore"},
        {
            "outcome": "passed",
            "received_request_echo": {"parity_ok": True},
            "ruleCandidates": [{
                "source_ref": "https://sso.agc.gov.sg/Act/IAA1994?ProvIds=P112A-",
                "text_kind": "original",
                "source_status": "NOT_VERIFIED",
                "jurisdiction": "Singapore",
                "language": "en",
                "text": "The High Court may make orders for interim injunctions in support of arbitration.",
            }],
        },
    )
    assert review_sg["stage"] == "ORIGINALS_LOCATED" and len(review_sg["questions"]) == 1

    # Existing HK eLegislation verification remains strict.
    hk_assess = {
        "status": "OK",
        "proceeding_id": "proc_hk",
        "bar_check": {"confirmed_bar_date": "2026-08-20"},
        "earliest_candidate_bar_date": "2026-08-20",
    }
    hk_review_ok = urgent_deadlines.review_results(
        hk_assess,
        {"publication": "hk/cap4A/s29_s1", "jurisdiction": "HK"},
        {
            "outcome": "passed",
            "received_request_echo": {"parity_ok": True},
            "ruleCandidates": [{
                "source_ref": "https://www.elegislation.gov.hk/hk/cap4A/s29/s1",
                "text_kind": "original",
                "source_status": "NOT_VERIFIED",
                "jurisdiction": "HK",
                "language": "en",
                "text": "In a case of urgency the Court may grant an injunction ex parte on affidavit before issue of the writ or originating summons.",
            }],
        },
    )
    assert hk_review_ok["stage"] == "ORIGINALS_LOCATED"
    hk_review_bad = urgent_deadlines.review_results(
        hk_assess,
        {"publication": "hk/cap4A/s29_s1", "jurisdiction": "HK"},
        {
            "outcome": "passed",
            "received_request_echo": {"parity_ok": True},
            "ruleCandidates": [{
                "source_ref": "https://www.elegislation.gov.hk/hk/cap4A/s29/s1",
                "text_kind": "original",
                "source_status": "NOT_VERIFIED",
                "jurisdiction": "HK",
                "language": "en",
                "text": "Unrelated text missing statutory wording.",
            }],
        },
    )
    assert hk_review_bad["stage"] == "RESEARCH_INCOMPLETE"
    urgent_deadlines.register_protective_provision(
        "de/zpo/916",
        prefix="https://www.gesetze-im-internet.de/",
        language="de",
        jurisdictions={"germany", "de"},
        phrases=("arrest",),
        note="核对德国民事诉讼法第 916 条假扣押要件及管辖法院。",
    )
    try:
        de_review = urgent_deadlines.review_results(
            hk_assess,
            {"publication": "de/zpo/916", "jurisdiction": "Germany"},
            {
                "outcome": "passed",
                "received_request_echo": {"parity_ok": True},
                "ruleCandidates": [{
                    "source_ref": "https://www.gesetze-im-internet.de/de/zpo/916",
                    "text_kind": "original",
                    "source_status": "NOT_VERIFIED",
                    "jurisdiction": "Germany",
                    "language": "de",
                    "text": "Der dingliche Arrest findet statt...",
                }],
            },
        )
        assert de_review["stage"] == "ORIGINALS_LOCATED"
        assert "916" in de_review["questions"][0]["check"]
    finally:
        urgent_deadlines._PROVISIONS.pop("de/zpo/916", None)

    # 2. LIMITATION_RISK / ACTIVE LIMITATION pack triggers limitationCheckPending until ledger records deadlines/assessments.
    monkeypatch.setenv("LIT_AS_OF_DATE", "2026-08-10")
    svc = _boot_lit_service("M-LIM-GUARD", {"claim_doc": "Breach occurred on 2020-08-15 under supply contract."})
    _patch_tool_runtime(monkeypatch, svc)
    run = _tool_run(matter_id="M-LIM-GUARD")

    r_lim = lit_tool.lit_apply_ops(
        None, run,
        {
            "matterId": "M-LIM-GUARD",
            "ops": [
                {"op": "upsert_event", "item": {
                    "event_id": "E1", "summary": "2020-08-15 breach occurred",
                    "anchors": [{"doc_id": "claim_doc", "block_id": "b1", "quote": "Breach occurred on 2020-08-15 under supply contract."}],
                }},
                {"op": "open_task", "id": "task_lim", "kind": "DRAFT", "deliverable_kind": "Demand Letter",
                 "routing": {"task_scope": "SINGLE_DOCUMENT", "relevant_doc_ids": ["claim_doc"], "target": "OTHER",
                             "baseline": "CLEAR", "needs_minimal_rule_discovery": False, "risks": ["LIMITATION_RISK"]}},
            ],
        },
        {"idempotencyKey": "k_lim_open"},
    )
    assert not r_lim.get("isError"), r_lim

    st_pending = lit_tool.lit_workflow(None, run, {"matterId": "M-LIM-GUARD", "view": "status"})
    assert st_pending["data"]["asOfDate"] == "2026-08-10"
    assert st_pending["data"]["limitationCheckPending"] is True
    assert st_pending["data"]["limitationCheckTasks"] == ["task_lim"]
    assert "upsert_deadline" in st_pending["data"]["limitationCheckReminder"]

    gates_pending = lit_tool.lit_run_gates(
        None, run,
        {"matterId": "M-LIM-GUARD", "audience": "internal_team", "draft": "We refer to the 2020-08-15 breach.",
         "cites": [{"paragraph": 1, "anchor": {"doc_id": "claim_doc", "block_id": "b1", "quote": "Breach occurred on 2020-08-15 under supply contract."}}]},
    )
    assert gates_pending["data"]["limitationCheckPending"] is True
    assert gates_pending["data"]["asOfDate"] == "2026-08-10"

    dl_pending = lit_tool.lit_check_deadlines(None, run, {"matterId": "M-LIM-GUARD", "audience": "internal_team"})
    assert dl_pending["data"]["limitationCheckPending"] is True and dl_pending["data"]["asOfDate"] == "2026-08-10"

    # Unrelated procedural deadline must NOT clear limitationCheckPending!
    r_proc_dl = lit_tool.lit_apply_ops(
        None, run,
        {"matterId": "M-LIM-GUARD", "ops": [{"op": "upsert_deadline", "item": {"deadline_id": "DL_PROC_ANSWER", "kind": "procedural_answer_due", "computed_due": "2026-08-25"}}]},
        {"idempotencyKey": "k_lim_add_proc_dl"},
    )
    assert not r_proc_dl.get("isError"), r_proc_dl
    st_still_pending = lit_tool.lit_workflow(None, run, {"matterId": "M-LIM-GUARD", "view": "status"})
    assert st_still_pending["data"]["limitationCheckPending"] is True

    r_dl = lit_tool.lit_apply_ops(
        None, run,
        {"matterId": "M-LIM-GUARD", "ops": [{"op": "upsert_deadline", "item": {"deadline_id": "DL1", "kind": "Limitation", "computed_due": "2026-08-15"}}]},
        {"idempotencyKey": "k_lim_add_dl"},
    )
    assert not r_dl.get("isError"), r_dl
    st_done = lit_tool.lit_workflow(None, run, {"matterId": "M-LIM-GUARD", "view": "status"})
    assert st_done["data"]["limitationCheckPending"] is False
    gates_done = lit_tool.lit_run_gates(
        None, run,
        {"matterId": "M-LIM-GUARD", "audience": "internal_team", "draft": "We refer to the 2020-08-15 breach.",
         "cites": [{"paragraph": 1, "anchor": {"doc_id": "claim_doc", "block_id": "b1", "quote": "Breach occurred on 2020-08-15 under supply contract."}}]},
    )
    assert not gates_done["data"].get("limitationCheckPending")


def test_w4_critic_security_and_boundary_regressions(monkeypatch):
    from biz.litigation.areas.intake.routing import is_notice_answer
    from biz.tabular_review.task_executor import TabularTaskExecutor
    from assistant_v2.backend.application.tools.litigation_w2 import decisions as w2_decisions
    from assistant_v2.backend.application.tools import search as shared_search

    # 1. P0-2: preliminary_notice=True must NEVER allow arbitration counterclaims, merits defenses, or common-law pleadings.
    for forbidden_title in (
        "答辩及仲裁反请求申请书",
        "仲裁答辩状",
        "Statement of Claim",
        "Particulars of Claim",
        "Points of Defence",
        "Writ of Summons",
    ):
        assert is_notice_answer(forbidden_title, preliminary_notice=True) is False

    # 2. P0-3: decisions._question_matches must never cross-match different amounts, recipients, or negations.
    assert w2_decisions._question_matches("是否同意以50万元和解结案？", "是否同意以500万元和解结案？") is False
    assert w2_decisions._question_matches("是否批准向客户发送本函件初稿？", "是否批准向对方发送本函件初稿？") is False
    assert w2_decisions._question_matches("是否保留管辖权异议？", "是否不保留管辖权异议？") is False
    assert w2_decisions._question_matches("是否保留管辖权异议？", "是否保留管辖权异议") is True

    # 3. P1-3: oversized single block is strictly truncated to max_chars.
    oversized = TabularTaskExecutor._select_compiled_fallback_blocks(
        [{"block_id": "b_huge", "content": "X" * 350_000}], max_chars=120_000
    )
    assert len(oversized) == 1 and len(oversized[0]["content"]) == 120_000

    # 4. P2-1: non-litigation run cannot invoke litigation-only search engines ("official" / "SOURCE_DISCOVERY").
    out_std = shared_search.legal_search(
        None,
        {"mandate": {}},
        {"query": "hk/cap4A/s15_s6", "engines": ["official"]},
        available=lambda: {"gpt56": object()},
    )
    assert out_std.get("isError") is True
