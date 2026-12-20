"""Permanent architecture boundary & runtime guardrails for shared-layer de-intrusion (Wave 4)."""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _parse_ast(rel: str) -> ast.Module:
    return ast.parse(_read(rel), filename=rel)


def _has_cjk(value: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in value)


# ---------------------------------------------------------------------------
# Static AST & file-boundary guardrails
# ---------------------------------------------------------------------------


def test_research_prompts_has_no_corporate_prompt_slicing():
    rel = "biz/legal_research/research_prompts.py"
    source = _read(rel)
    tree = _parse_ast(rel)

    index_calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "index"
    ]
    assert not index_calls, f"{rel} must not use .index() to slice corporate prompts (lines: {index_calls})"

    for marker in (
        'partition("5. **Dynamic Date Anchor**")',
        'partition("* **Mandatory Disclaimer:**")',
        'SERP_QUERIES_PROMPT.index(',
        'template.index(',
    ):
        assert marker not in source, f"{rel} still slices corporate copy via {marker}"


def test_legal_search_utils_and_kimi_client_have_no_chinese_prefix_prompt_rewrites():
    for rel in ("biz/legal_search/prompts/utils.py", "biz/legal_research/kimi_client.py"):
        source = _read(rel)
        tree = _parse_ast(rel)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "startswith"
            ):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and _has_cjk(arg.value):
                        pytest.fail(f"{rel}:{node.lineno} matches Chinese literal prefix via startswith()")
            if (
                isinstance(node, ast.Dict)
                and any(
                    isinstance(k, ast.Constant) and isinstance(k.value, str) and _has_cjk(k.value)
                    and len(k.value) >= 6
                    for k in node.keys
                )
            ):
                pytest.fail(f"{rel}:{node.lineno} contains a Chinese literal prompt-rewrite map")

        for forbidden in (
            "实际检索到的现行版本",
            "等官方域名搜索现行有效版本",
            "判例类取完整裁判段落",
            "对每条法规/规范性文件来源，fetch 后必须检查是否现行有效",
            "def _litigation_prompt(",
        ):
            assert forbidden not in source, f"{rel} must not contain fragile prompt mutation {forbidden!r}"

    from biz.legal_search.prompts import utils as search_prompt_utils

    for fn in (
        search_prompt_utils.load_prompt,
        search_prompt_utils.load_base_prompt,
        search_prompt_utils.load_engine_prompt,
        search_prompt_utils.load_task_prompt,
        search_prompt_utils.load_general_prompt,
        search_prompt_utils.render_prompt,
    ):
        assert "extra_instructions" in inspect.signature(fn).parameters, f"{fn.__name__} missing extra_instructions"

    research_dir = str(ROOT / "biz" / "legal_research")
    if research_dir not in sys.path:
        sys.path.insert(0, research_dir)
    import kimi_client
    import research_prompts

    assert "extra_instructions" in inspect.signature(kimi_client.KimiClient._call_with_fetch_and_search).parameters
    assert "extra_instructions" in inspect.signature(kimi_client.KimiClient.enhance_sources).parameters
    assert "extra_instructions" in inspect.signature(research_prompts.get_kimi_source_enhancement_system_prompt).parameters
    assert "extra_instructions" in inspect.signature(research_prompts.get_serp_queries_prompt).parameters
    assert "extra_instructions" in inspect.signature(research_prompts.get_search_task_prompt).parameters
    assert "extra_instructions" in inspect.signature(research_prompts.litigation_report_system).parameters


def test_sessions_repository_has_no_hardcoded_litigation_table():
    rel = "assistant_v2/backend/infrastructure/db/repositories/sessions.py"
    source = _read(rel)
    assert "assistant_v2_litigation_" not in source, f"{rel} must not hardcode litigation table names"
    assert "from .litigation import" not in source, f"{rel} must delegate via litigation_ext hooks"
    assert "litigation_hooks" in source


def test_shared_tools_dir_free_of_single_jurisdiction_hardcoding():
    tools_dir = ROOT / "assistant_v2/backend/application/tools"
    assert not (tools_dir / "hk_legislation.py").exists(), "hk_legislation.py must not live in shared tools/"
    assert not (tools_dir / "mainland_legislation.py").exists(), "mainland_legislation.py must not live in shared tools/"
    assert not (tools_dir / "cited_pdf_amounts.py").exists(), "cited_pdf_amounts.py must not live in shared tools/"

    ext_dir = ROOT / "assistant_v2/backend/application/litigation_ext"
    for expected in (
        "hooks.py",
        "skill_sections.py",
        "official_search.py",
        "hk_legislation.py",
        "mainland_legislation.py",
        "cited_pdf_amounts.py",
    ):
        assert (ext_dir / expected).exists(), f"Missing extracted extension module {expected}"

    search_src = _read("assistant_v2/backend/application/tools/search.py")
    assert "def official_opinion" not in search_src, "official_opinion must not live in shared tools/search.py"
    for forbidden in (
        "Sixth Circuit",
        "6th Cir.",
        "Cap. 4A",
        "boe.es",
        "govinfo",
        "hk_legislation",
        "mainland_legislation",
        "Hong Kong",
        "Mainland China",
        "litigation_api",
    ):
        assert forbidden not in search_src, f"shared tools/search.py must not hardcode {forbidden!r}"


def test_skills_and_shared_guards_delegate_to_litigation_ext():
    skills_src = _read("assistant_v2/backend/application/skills.py")
    for forbidden in (
        "_LITIGATION_SECTION_ALIASES",
        "_LITIGATION_SKILL_ALIASES",
        "def _litigation_guide(",
        "def _match_litigation_section(",
        "def _litigation_sections(",
    ):
        assert forbidden not in skills_src, f"skills.py must not embed {forbidden!r}"
    assert "litigation_skill_sections" in skills_src

    for rel, forbidden_tokens in (
        (
            "assistant_v2/backend/application/sharing.py",
            ("SqlRevisionRepository", "def _mandate_restricted_ids(", "privilegedObjects"),
        ),
        (
            "assistant_v2/backend/application/project_detach.py",
            ("SqlRevisionRepository", "privilegedObjects", "project_restricted_file_ids"),
        ),
        (
            "assistant_v2/backend/application/tools/knowledge.py",
            ("_RESTRICTED_MEMORY_ZONE_LABELS", "def _memory_zone_is_restricted(", "def _mandate_denied_file_ids("),
        ),
        (
            "assistant_v2/backend/application/tools/memory.py",
            ("_RESTRICTED_MEMORY_CLASSES", "def _filter_restricted_memory_items(", "def _filter_memory_container("),
        ),
    ):
        src = _read(rel)
        for token in forbidden_tokens:
            assert token not in src, f"{rel} still duplicates {token!r} instead of calling litigation_ext.hooks"
        assert "litigation_hooks" in src


# ---------------------------------------------------------------------------
# Runtime product entry-point proofs
# ---------------------------------------------------------------------------


def test_runtime_research_prompts_survive_corporate_copy_rewrite(monkeypatch):
    research_dir = str(ROOT / "biz" / "legal_research")
    if research_dir not in sys.path:
        sys.path.insert(0, research_dir)
    import research_prompts

    monkeypatch.setattr(research_prompts, "SERP_QUERIES_PROMPT", "COMPLETELY REWRITTEN CORPORATE SERP {query} {plan}")
    monkeypatch.setattr(research_prompts, "SEARCH_TASK_PROMPT", "COMPLETELY REWRITTEN CORPORATE TASK {query} {researchGoal}")

    serp = research_prompts.get_serp_queries_prompt(
        "Check limitation", "Claim query", ticket_limit=2, extra_instructions="CUSTOM_SERP_EXTRA"
    )
    assert "at most 2 search tasks" in serp
    assert "case_keyword_query" in serp and "case_search_size" in serp
    assert "CUSTOM_SERP_EXTRA" in serp
    assert "COMPLETELY REWRITTEN" not in serp

    task = research_prompts.get_search_task_prompt(
        "limitation statute", "verify 2021 edition", ticket=True, extra_instructions="CUSTOM_TASK_EXTRA"
    )
    assert "TIER_1" in task and "NEVER guess article numbers" in task and "1500" in task
    assert "CUSTOM_TASK_EXTRA" in task
    assert "COMPLETELY REWRITTEN" not in task

    report_sys = research_prompts.litigation_report_system(
        "REWRITTEN CORPORATE INSTRUCTION WITHOUT ANCHORS 5. **Dynamic Date Anchor**",
        extra_instructions="CUSTOM_REPORT_EXTRA",
    )
    assert "Input Sandboxing" in report_sys and "Mandatory Disclaimer" in report_sys and "Instruction Lock" in report_sys
    assert "Dynamic Date Anchor" not in report_sys
    assert "CUSTOM_REPORT_EXTRA" in report_sys

    corp_serp = research_prompts.get_serp_queries_prompt("plan-A", "query-A", ticket_limit=None)
    assert corp_serp == "COMPLETELY REWRITTEN CORPORATE SERP query-A plan-A"
    corp_task = research_prompts.get_search_task_prompt("query-A", "goal-A", ticket=False)
    assert corp_task == "COMPLETELY REWRITTEN CORPORATE TASK query-A goal-A"


def test_runtime_legal_search_prompts_and_kimi_client_extra_instructions():
    from biz.legal_search.prompts import utils

    base_before = utils.load_base_prompt("legal")
    with_extra = utils.load_base_prompt("legal", extra_instructions="EXPLICIT_EXTRA_RULE")
    assert with_extra.endswith("EXPLICIT_EXTRA_RULE")
    assert with_extra.startswith(base_before)

    scope_proc = {"as_of_date": "2022-05-01", "case_check_date": "2025-02-01", "procedural_case_mode": True}
    with utils.litigation_prompt_scope(scope_proc):
        lit_legal = utils.load_base_prompt("legal", extra_instructions="LIT_EXTRA")
        lit_cases = utils.load_engine_prompt("case_search_gpt56")
        lit_verify = utils.load_task_prompt("verify_sources_kimi")
        assert "2022-05-01" in lit_legal and "2025-02-01" in lit_legal and "LIT_EXTRA" in lit_legal
        assert "国际案例增强搜索" in lit_cases and "仅涉及程序" in lit_cases and "仅为程序性" not in lit_cases
        assert "1500 个字符" in lit_verify and "连续短引" in lit_verify
    assert utils.load_base_prompt("legal") == base_before

    research_dir = str(ROOT / "biz" / "legal_research")
    if research_dir not in sys.path:
        sys.path.insert(0, research_dir)
    import kimi_client

    captured: list[str] = []

    class _FakeBaseKimi:
        model = "kimi-k3.1-pro"

        async def chat_with_tools(self, *, messages, **kwargs):
            captured.append(messages[0]["content"])
            return "[]", {}

    worker = object.__new__(kimi_client.KimiClient)
    worker._base = _FakeBaseKimi()
    worker._build_pdf_custom_tools = lambda: []

    asyncio.run(
        worker._call_with_fetch_and_search(
            "Q", version_instruction="\nVER_2022", fetched_pages={}, extra_instructions="EXPLICIT_KIMI_LIT"
        )
    )
    asyncio.run(
        worker._call_with_fetch_and_search(
            "Q", version_instruction="", fetched_pages=None, extra_instructions="EXPLICIT_KIMI_CORP"
        )
    )
    lit_sys, corp_sys = captured
    assert "EXPLICIT_KIMI_LIT" in lit_sys and "VER_2022" in lit_sys
    assert "必须重新搜索并返回现行替代版本" not in lit_sys
    assert "非官方域名转载禁止 tier_1" in lit_sys
    assert "EXPLICIT_KIMI_CORP" in corp_sys and "必须重新搜索并返回现行替代版本" in corp_sys


def test_runtime_sessions_repository_case_predicate_and_missing_table_fallback():
    from assistant_v2.backend.infrastructure.db.repositories import sessions

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_mysql_compat(dbapi_conn, _record):
        dbapi_conn.create_function("JSON_UNQUOTE", 1, lambda v: v.strip('"') if isinstance(v, str) else v)

    SessionLocal = sessionmaker(bind=engine)
    now = datetime(2026, 12, 20, 1, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)

    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE assistant_v2_sessions ("
            "session_id TEXT PRIMARY KEY, uid TEXT, custom_user_id TEXT, project_id TEXT, "
            "title TEXT, created_at TIMESTAMP, updated_at TIMESTAMP, deleted_at TIMESTAMP)"
        ))
        conn.execute(text(
            "CREATE TABLE assistant_v2_run_inputs (session_id TEXT, seq INTEGER, context_json TEXT)"
        ))
        conn.execute(text(
            "CREATE TABLE assistant_v2_session_share_state (session_id TEXT PRIMARY KEY, copied INTEGER, starred INTEGER)"
        ))
        conn.execute(text(
            "CREATE TABLE assistant_v2_litigation_revisions (matter_id TEXT, rev INTEGER)"
        ))
        conn.execute(
            text(
                "INSERT INTO assistant_v2_sessions "
                "(session_id, uid, custom_user_id, project_id, title, created_at, updated_at, deleted_at) VALUES "
                "('s_case', 'u1', NULL, 'proj_case', 'Case Chat', :t, :t, NULL),"
                "('s_ord', 'u1', NULL, 'proj_ord', 'Ordinary Chat', :t, :t, NULL)"
            ),
            {"t": now},
        )
        conn.execute(text("INSERT INTO assistant_v2_litigation_revisions (matter_id, rev) VALUES ('proj_case', 1)"))

    try:
        with SessionLocal() as db:
            case_sess = sessions.get(db, "s_case")
            ord_sess = sessions.get(db, "s_ord")
            assert case_sess is not None and case_sess.litigation_project is True
            assert ord_sess is not None and ord_sess.litigation_project is False

            assert sessions.count_for_history(db, "admin", all_users=True) == 1
            admin_rows = sessions.list_for_history(db, "admin", offset=0, limit=20, all_users=True)
            assert [r.session_id for r in admin_rows] == ["s_ord"]
            u1_rows = sessions.list_for_history(db, "u1", offset=0, limit=20, all_users=False)
            assert {r.session_id: r.litigation_project for r in u1_rows} == {"s_case": True, "s_ord": False}

        with engine.begin() as conn:
            conn.execute(text("DROP TABLE assistant_v2_litigation_revisions"))

        with SessionLocal() as db:
            fallback_case = sessions.get(db, "s_case")
            assert fallback_case is not None and fallback_case.litigation_project is False
            assert sessions.count_for_history(db, "admin", all_users=True) == 2
            admin_rows_after = sessions.list_for_history(db, "admin", offset=0, limit=20, all_users=True)
            assert {r.session_id for r in admin_rows_after} == {"s_case", "s_ord"}
    finally:
        engine.dispose()


def test_runtime_search_delegation_and_moved_extension_imports(monkeypatch):
    from assistant_v2.backend.application.litigation_ext import (
        cited_pdf_amounts as ext_cited,
        hooks as litigation_hooks,
        mainland_legislation as ext_mainland,
        official_search,
    )
    from assistant_v2.backend.application.tools import litigation_modules, litigation_quick_filing, search

    assert litigation_modules.layout_passages is ext_cited.layout_passages
    assert not hasattr(search, "official_opinion")
    assert litigation_quick_filing._EDITIONS is ext_mainland._EDITIONS

    official_engines = litigation_hooks.resolve_search_engines(
        ["official"], "hk/cap4A/s15_s6\nCheck rule", {"research_request": {"as_of": "2026-01-01"}},
        cases=False, enabled=True,
    )
    assert isinstance(official_engines["official"], official_search.OfficialArticleEngine)

    discovery_engines = litigation_hooks.resolve_search_engines(
        ["SOURCE_DISCOVERY"], "ARBITRATION_RULES ICC", {}, cases=False, enabled=True,
    )
    assert isinstance(discovery_engines["SOURCE_DISCOVERY"], official_search.SourceDiscoveryEngine)

    assert litigation_hooks.resolve_search_engines(["gpt56"], "ordinary query", {}, cases=False, enabled=True) is None

    fake_page = SimpleNamespace(
        url="https://example.invalid/opinion.pdf",
        file="24a0001p.06",
        page=3,
        issued=date(2024, 1, 10),
        read=lambda raw: ("Held: affirmed.", "法院意见"),
    )
    disabled_res = litigation_hooks.official_opinion(fake_page, enabled=False)
    assert disabled_res["isError"] is True and disabled_res["data"]["code"] == "search_not_configured"

    import httpx
    from assistant_v2.backend.capabilities.search.engines.base import BaseSearchEngine
    from assistant_v2.backend.capabilities.search.models import SearchResultItem

    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, timeout=15.0, follow_redirects=False: SimpleNamespace(status_code=200, content=b"%PDF-1.4"),
    )
    enabled_res = litigation_hooks.official_opinion(fake_page, enabled=True)
    assert not enabled_res.get("isError")
    assert enabled_res["data"]["results"][0]["original_text"] == "Held: affirmed."

    class _FakeGeneralEngine(BaseSearchEngine):
        name = "gpt56"

        async def search(self, query, search_type="legal", jurisdiction="", max_results=None, **kwargs):
            return [
                SearchResultItem(
                    title="General Statute",
                    url="https://authority.example/statute",
                    snippet="Applicable general rule.",
                    source_engine="gpt56",
                    authority_tier="TIER_1",
                )
            ]

    general_out = search.legal_search(
        None,
        {"runId": "r_gen", "rootRunId": "r_gen"},
        {"query": "contract formation", "engines": ["gpt56"]},
        available=lambda: {"gpt56": _FakeGeneralEngine()},
    )
    assert not general_out.get("isError")
    assert general_out["data"]["results"][0]["url"] == "https://authority.example/statute"


def test_runtime_skills_delegates_litigation_sections_cleanly(monkeypatch):
    from assistant_v2.backend.application import skills

    lit_skill = next(s for s in skills.builtin() if s.id == "litigation")
    monkeypatch.setattr(skills.skills_repo, "version_body", lambda _db, _sid, _ver: {"body": lit_skill.body})
    run = {"agentId": "main", "mandate": {"skills": [lit_skill.entry()]}}

    alias_res = skills.skill_read_tool(None, run, {"skillId": "诉讼台账", "section": "w2, deadlines"}, None)
    assert not alias_res.get("isError")
    assert "## Core workflow" in alias_res["text"] and "## research_and_deadlines" in alias_res["text"]

    bad_res = skills.skill_read_tool(None, run, {"skillId": "litigation", "section": "missing_card"}, None)
    assert bad_res["isError"] is True
    assert "Core workflow" in bad_res["data"]["availableSections"]

    judge_run = {
        "agentId": "main",
        "mandate": {"skills": [lit_skill.entry()], "litigation": {"packet": {"kind": "judge"}}},
    }
    judge_res = skills.skill_read_tool(None, judge_run, {"skillId": "litigation", "section": "Core workflow"}, None)
    assert not judge_res.get("isError")
    assert "Independent review of anonymous arguments" in judge_res["text"]
    assert "## Core workflow" not in judge_res["text"]


def test_runtime_unified_zone_and_restriction_hooks_across_memory_knowledge_sharing_detach(monkeypatch):
    from assistant_v2.backend.application import project_detach, sharing
    from assistant_v2.backend.application.errors import Conflict
    from assistant_v2.backend.application.litigation_ext import hooks as litigation_hooks
    from assistant_v2.backend.application.tools import knowledge, memory

    run_non_lit_restricted = {
        "runId": "r_mem_1",
        "sessionId": "s_mem_1",
        "uid": "u1",
        "agentId": "main",
        "mandate": {
            "projectId": "P_MIXED",
            "litigationMatterActive": True,
            "access": [
                {"object": {"kind": "memory", "id": "u1"}, "mode": "read"},
                {"object": {"kind": "file", "id": "f_z5"}, "mode": "deny"},
            ],
        },
    }

    sample_memories = [
        {"id": "m_z5", "zone": 5, "proposition": "Zone 5 privileged note"},
        {"id": "m_z4", "scope": {"exposure_zone": "privileged"}, "proposition": "Zone 4 strategy"},
        {"id": "m_strat", "memory_class": "settlement_floor", "proposition": "Floor 500k"},
        {"id": "m_file", "file_id": "f_z5@v2", "proposition": "Derived from secret file"},
        {"id": "m_ok", "file_id": "f_open", "proposition": "Governing law is Singapore"},
    ]

    class _FakeMemoryPort:
        def recall(self, *args, **kwargs):
            return list(sample_memories)

        def list_memories(self, *args, **kwargs):
            return {"items": list(sample_memories), "count": len(sample_memories), "total": len(sample_memories)}

        def list_candidates(self, *args, **kwargs):
            return {"candidates": list(sample_memories), "total": len(sample_memories)}

    recalled = memory.memory_recall(None, run_non_lit_restricted, {"query": "law"}, port=_FakeMemoryPort())
    assert not recalled.get("isError")
    assert [item["id"] for item in recalled["data"]["items"]] == ["m_ok"]

    listed = memory.memory_list(None, run_non_lit_restricted, {}, port=_FakeMemoryPort())
    assert not listed.get("isError")
    assert [item["id"] for item in listed["data"]["items"]] == ["m_ok"]
    assert listed["data"]["count"] == 1 and listed["data"]["total"] == 1

    cands = memory.memory_list_candidates(None, run_non_lit_restricted, {}, port=_FakeMemoryPort())
    assert not cands.get("isError")
    assert [item["id"] for item in cands["data"]["candidates"]] == ["m_ok"]
    assert cands["data"]["total"] == 1

    kept_knowledge_mem = knowledge._filter_restricted_memories(
        None, run_non_lit_restricted, "P_MIXED", list(sample_memories)
    )
    assert [item["id"] for item in kept_knowledge_mem] == ["m_ok"]

    # Unified sharing + project_detach session restriction guard via SQLite stub
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _register_mysql_compat(dbapi_conn, _record):
        dbapi_conn.create_function("JSON_UNQUOTE", 1, lambda v: v.strip('"') if isinstance(v, str) else v)

    SessionLocal = sessionmaker(bind=engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE assistant_v2_litigation_revisions (matter_id TEXT, rev INTEGER)"))
        conn.execute(text("INSERT INTO assistant_v2_litigation_revisions (matter_id, rev) VALUES ('P_CASE', 1)"))

    try:
        from assistant_v2.backend.application.tools import litigation_outbound

        monkeypatch.setattr(
            litigation_outbound,
            "project_restricted_file_ids",
            lambda _db, _pid, include_all_protective_orders=True: {"f_secret"},
        )
        monkeypatch.setattr(
            "assistant_v2.backend.application.litigation_entry.session_is_litigation",
            lambda _db, sid, _pid: sid == "s_lit",
        )

        class _FakeStore:
            def __init__(self, db, sid, project_id, mandates_rows, material_rows):
                self.db = db
                self._sid = sid
                self._project_id = project_id
                self._runs = mandates_rows
                self._mats = material_rows

            def execute(self, stmt, params=None):
                return self.db.execute(stmt, params or {})

            def lock_source(self, sid):
                return SimpleNamespace(session_id=sid, project_id=self._project_id)

            def rows(self, table, _sid):
                return self._mats if table == "session_materials" else self._runs

        with SessionLocal() as db:
            # 1. Sharing blocks session referencing a restricted file via unified hook
            store_blocked = _FakeStore(
                db,
                "s_ordinary_with_secret",
                "P_CASE",
                [{"mandate_json": json.dumps({"files": [{"fileId": "f_secret@v1"}]})}],
                [],
            )
            with pytest.raises(Conflict) as exc_share:
                sharing.assert_stable(store_blocked, "s_ordinary_with_secret")
            assert exc_share.value.reason == "litigation_private"

            # 2. Sharing blocks wildcard privilegedObjects via unified hook
            store_wildcard = _FakeStore(
                db,
                "s_ordinary_wildcard",
                "P_CASE",
                [{"mandate_json": json.dumps({"litigation": {"privilegedObjects": [{"kind": "project", "id": "*"}]}})}],
                [],
            )
            with pytest.raises(Conflict) as exc_wc:
                sharing.assert_stable(store_wildcard, "s_ordinary_wildcard")
            assert exc_wc.value.reason == "litigation_private"

            # 3. Direct detach hook blocks restricted file ref and allows clean ref
            with pytest.raises(Conflict) as exc_detach:
                litigation_hooks.assert_session_refs_not_restricted(
                    db,
                    project_id="P_CASE",
                    mandates=[{"files": [{"fileId": "f_secret"}]}],
                    refs=[{"fileId": "f_secret"}],
                    message="blocked",
                )
            assert exc_detach.value.reason == "litigation_private"

            litigation_hooks.assert_session_refs_not_restricted(
                db,
                project_id="P_CASE",
                mandates=[{"files": [{"fileId": "f_open"}]}],
                refs=[{"fileId": "f_open"}],
                message="blocked",
            )

            # 4. project_detach.detach itself blocks litigation session immediately via unified hook
            monkeypatch.setattr(
                project_detach.sessions,
                "lock_owned",
                lambda _db, _uid, sid: SimpleNamespace(session_id=sid, project_id="P_CASE"),
            )
            with pytest.raises(Conflict) as exc_pd:
                project_detach.detach(db, "u1", "s_lit", "P_CASE")
            assert exc_pd.value.reason == "litigation_private"
    finally:
        engine.dispose()
