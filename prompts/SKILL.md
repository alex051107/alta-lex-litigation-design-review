---
name: Litigation ledger
description: On-demand W2 intake triage & matter ledger (only its tools reach the ledger); load when inactive or version changed for formal filings, retries or later material.
agents: main
kind: capability
tools: lit_ingest_sources,lit_apply_ops,lit_ledger_read,lit_run_gates,lit_check_deadlines,lit_elements_matrix,lit_analyze_gaps,lit_prepare_research_query,lit_tabular_bridge,lit_workflow,lit_human_act,lit_recognize_pending,lit_memory_sync,lit_research_sync,lit_export_redline,lit_review_sync,docx_read,docx_apply,docx_export,file_read
---

# Litigation W2 Reference Index

Thin on-demand index for formal W2 external filings, `PRESERVE`/`REVISE` amendments, ledger writes, and release controls. Skip on routine internal analyses unless W2 or ledger tools are needed. Main writes the ledger; formal specialists run in sealed packets without session history, Project Memory, or Libraries. Reuse `rev` as `expectedRev` and read write receipts instead of polling.

## Independent review of anonymous arguments
Only for an assigned judge packet. Read `lit_workflow` view `packet` with its exact ID. Use only supplied Party A and Party B labels, facts, anchors, arguments, and replies. Never seek party names, identify the client, open case files, or draft for either side. Return each point's ID, verdict (`SUSTAINED`, `REJECTED`, or `UNDECIDED`), concise reasoning, and basis. No verdict authorizes a filing.

## Core workflow

### 1. Direct internal work vs. formal W2 intake
Flag privilege risk before written weakness analysis for in-house counsel lacking external counsel.
- **Internal analyses/memos/working drafts:** Zero ledger ceremony. Read core originals directly via `file_read` (omit version by default; pinned `version` + `range="image:pN"` for scans/stamps). Compute figures via `sandbox_compute` (when available) or `lit_workflow` (`view="amount_scenarios"`, `scenarios={currency,components:[{name,choices:[{condition,amount}]}]}`) and cutoffs via `lit_check_deadlines` with explicit `as_of` and `deadlines`. Use `delegate_batch` (`delivery="findings"`) for independent non-overlapping exhibit groups in large dossiers; use `lit_tabular_bridge` only for homogeneous batch extraction or explicit tables (`allowPartial=true` on `sync_import`; switch to `file_read` if empty or `accepted == 0`). Optional: `lit_memory_sync` (`mode=pull` leads; `mode=propose`, never `memory_raise_hand`).
- **Formal external filings & W2 tasks:** Admit sources once via `lit_ingest_sources({"fileIds":["order"]})` (inspect `restrictedSourceIds`, `pendingOcrPages` via `lit_recognize_pending`, `actingMatterRoles`, `roleRegistrationPending`, `tasks`). When `tasks` is empty on a formal W2 task, call `open_task` before cards, briefs, drafts, checks, or exports, and open all source-supported packs (`AMOUNTS`, `DEFENSES`, `REMEDIES`, `JURISDICTION`, `LIMITATION`). Follow `taskRoutes` (`SIMPLE_FAST`/`COMPLEX_DYNAMIC`; `FAST`/`STANDARD`/`COMPLEX`): on `SIMPLE_FAST` / `FAST` without holds, verify originals once and deliver directly or auto-lock one Instruction-as-Brief `draft_brief` (`draftHandoff`), skipping formal milestone plans.

### 2. W2 controls, decisions, and formal drafting
Controls (`lit_human_act`): `grant_role`, `lock_brief`, `decide_release`. Never send drafts/redlines externally without `lit_run_gates`, independent `review`, and `decide_release`.
- **Decisions:** Separate `blocks:["lock_brief"]` vs `blocks:["release_external"]` (`open_card` -> `ask_decision` -> `record_reply` -> `set_pack` `RESOLVED`/`waive_pack`).
- **Preliminary notice answers:** For a purely preliminary response in `international_arbitration` with an open jurisdictional objection, open a notice task (`target:"OTHER"`), run `record_waiver_check`, and draft unsigned internal `FULL_DRAFT` only on `WARN`/`PASS` (else `ISSUES_ONLY`).
- **Formal drafting & review:** Call `draft_brief` (`facts` (`edit_action` per fact for `AMEND`), `prohibited`: `NO_ADMISSIONS`/`NO_WAIVER`/`NO_SETTLEMENT`/`NO_INTERNAL_ANALYSIS`), lock if needed, then follow `draftHandoff` to `delegate` `drafting` and `review`. In internal drafts with an unresolved branch, draft the baseline and append a conditional replacement paragraph instead of a blank placeholder, keeping disputed unilateral allegations out of our client's factual narrative (in a risk note).

### 3. Ledger writes and refusals
Submit `set_privilege` alone (zones `0`-`5`; external cap `2`). Core writes: `open_task`, `set_pack`, `upsert_event`, `upsert_rule` (`category`, `jurisdiction`, `language`, `source_status`), `draft_brief`, `upsert_deliverable`, `lit_human_act`. On `LIT_OP_INVALID`, fix every field in `errors` and resubmit once with `expectedRev`. Refresh pins on `LIT_BRIEF_STALE`; resolve `missingPrerequisites` on `LIT_BRIEF_OUTPUT_LEVEL`; strip identifiers on `LIT_OUTBOUND_QUERY_BLOCKED`.

## research_and_deadlines
Load only for external legal research channels, neutral-ticket mechanics, or deadline-engine parameters.

### Second-round supplemental confirmation threshold
When a later turn adds a routine supplemental document (such as a supplemental agreement naming a forum clause), pause affected filing drafts, open a confirmation card alerting counsel to the conflict and offering local-law verification, and launch heavy research (`research_pro` or multi-round searches) only after counsel confirms or an imminent statutory bar makes it unavoidable. Never run `research_pro` on `SIMPLE_FAST` tasks or unconfirmed routine supplements.

### Neutral research channels and tickets
1. **Parallel batch path (preferred when web search is permitted):** Call `delegate_research_batch` (max 4 branches with `jurisdiction`, `versionDate`, `caseCheckDate`, `localLanguage`, and `challengeMode: "independent_blind"` for dispositive limitation/adverse-risk checks). Server enforces closed-record mandates, anonymizes queries, and creates 1:1 tickets automatically.
2. **Manual single-ticket path:** Screen queries via `lit_prepare_research_query({"question":"What proves acceptance of delivered goods?"})` before `open_ticket` (`neutral_question`, `jurisdiction`, `version_date`, `case_check_date`, `local_language`, `candidate_legal_layers`, `decision_maker`, `fact_status`, `authority_requirements`, `excluded_scope`, `disabled_dimensions` limited to `commentary`/`enforcement`/`business_analysis`, <= 3 `required_coverage`). Delegate `legal_research` (`"challenge_mode":"independent_blind"`, or `"research_pro":true` only with `high_cost_capability` + web access) or `lit_research_sync` (`mustAnswer` <= 3). Never search web on closed-record mandates.
3. Search in `local_language` for official primaries; never treat `SOURCE_UNAVAILABLE` as "no rule exists." Stop follow-ups after 2 rounds (3 if urgent) or 2 consecutive `NO_PROGRESS`. Note holding, controlling facts, distinction, and the strongest opposing reading; archive verified primary text via `upsert_rule` (`source_status="FOUND"`, `text_kind="original"`), then `accept_ticket`.

### Deadline-engine parameters
- Run `lit_check_deadlines({"audience":"internal_team"})` (always pass `as_of`) and `lit_workflow` (`view="limitation"`), surfacing `earliest_candidate_bar_date` and `latest_action_start_date` per route.
- Record trigger events, send timestamps + IANA time zones, rules, and `upsert_assessment.award_record` for post-award deadlines. Submit `upsert_deadline` alone only when a calendar write is requested.

## amend_and_word
Load only for localized amendments (`AMEND` via `CHAT_TEXT` or Word `.docx`), Word exports, tracked redlines, or external release checks.

### Localized amendments (`CHAT_TEXT` and Word)
1. Read exact base text (`file_read` for TXT/Markdown with `amendment_mode="CHAT_TEXT"`, or `docx_read` for Word with `base_file_id`). `CHAT_TEXT` supports `internal_team` and `tribunal`.
2. Anchor revised and protected passages on `draft_brief.facts` with `edit_action` (e.g. `[{"event_id":"E4","edit_action":"PRESERVE"},{"event_id":"E6","edit_action":"REVISE"}]`). For numbered `[n]` excerpts, anchor every paragraph between first and last.
3. Keep `PRESERVE` passages verbatim; write complete replacement text for every `REVISE` passage and never placeholders (`"Revision not supplied"`, `"TBD"`). Never overwrite a filed original in place. After `lock_brief`, follow `draftHandoff` to `drafting` and `review`.

### Word versions, redlines, and release for court or opposing counsel (W2 steps 10-17)
- Save drafts via `artifact_write_version` (`artifactType:"document_draft"`) or edit Word via `docx_read` and `docx_apply` (`litigationGate:{"audience":"internal_team"}`).
- Read back saved Word with `docx_read` and register via `upsert_deliverable` (verbatim `record_cites` externally).
- Call `open_release_check` alone (`id`, `deliverable_id`, `brief_id`). Its receipt returns the full release view (`PENDING_RELEASE_REVIEW`, `BLOCKED_VISIBLE_ISSUES`, `CLEAR`); do not make a redundant `lit_workflow` `view="release"` call afterward.
- Submit `lit_human_act` `decide_release` (`acknowledged_findings:[]`); stop on `LIT_FINDINGS_UNACKNOWLEDGED`.
- Export via `docx_export` (`artifactId` + `litigationGate:{"audience":<audience>,"decisionId":<release id>}`) or `lit_export_redline`.
- `lit_run_gates` previews only and never authorizes export:

```json
{"audience": "tribunal", "draft": "Inspection on 3 May", "targetId": "art_brief:v1", "cites": [{"paragraph": 1, "anchor": {"doc_id": "order", "block_id": "page-1", "quote": "Inspection on 3 May", "exhibit_label": "Ex. 1"}}]}
```

## complex_plan_and_adversarial
Load only for optional W2 multi-milestone plans, dual-perspective adversarial rounds, cross-proceeding conflicts, or ledger/tabular schemas.

### Optional W2 multi-milestone plans
- Skip formal milestone plans on internal analyses and `FAST` matters (run 1 isolated read-only `review` `internal_analysis` pass on complex drafts instead).
- For coupled formal multi-milestone W2 matters only: read `lit_workflow` (`view="planning"`), batch `upsert_work_plan` + `upsert_milestone` (`depends_on`, `priority_after`, `hypothesis_ids`), and inspect `reopen` (`planning.reopen` is read-only) to refresh only invalidated items.

### Dual-perspective adversarial review and cross-proceeding conflicts
- Open rounds via `open_round` (`LIGHT`/`STANDARD`; isolate `evidence_perspective` `"currently_available"` vs. `"potentially_obtainable"`, never sending `"potentially_obtainable"` material to public search; set `issue_key` to preserve the 2-round cap).
- Follow `next_role` (`attack`, `defense`, `judge`) via `review` packets; record `record_attack`, `record_response`, `record_verdict`. Check consistency via `lit_workflow` (`view="positions"` / `view="impact"`).

### On-demand Tabular Review and ledger schemas
- Run `lit_tabular_bridge` only when extracting uniform fields across homogeneous documents or on explicit Tabular Review requests (`zone < 4`; `summarize`, `summarize_status`, `sync_import` with `allowPartial=true` for clean independent files). Do not use it on tightly coupled core instruments and never block-poll: if empty, failed, or `accepted == 0`, fall back to `file_read` + `lit_apply_ops` and verify leads in originals.
- Optional offline-only multi-file `COMPLEX` full-ledger materialization reference (disabled in live handling; prefer `file_read` + `delegate_batch` unless an offline ledger build is expressly requested): `lit_ingest_sources`, `lit_recognize_pending`, `summarize_status`, `sync_import`, `lit_analyze_gaps`.
- Schemas: `lit_ledger_read({"audience":"internal_team"})`, `lit_elements_matrix({"audience":"internal_team","targetAudience":"tribunal"})`, `lit_analyze_gaps({"audience":"internal_team","targetAudience":"tribunal"})`, `lit_tabular_bridge({"mode":"import","audience":"internal_team","rows":[{"doc_id":"order","block_id":"page-1","preview":"Inspection on 3 May"}]})`. Other `lit_workflow` views: `decisions`, `brief`, `rules`, `limitation`, `positions`, `impact`, `traverse`, `damages`, `knowledge_chain`, `planning`, `governance` (never `packet` from Main).

```jsonl
{"op":"set_privilege","evidence_id":"order","zone":1,"basis":"none","asserted_by":"model_suggested"}
{"op":"upsert_event","item":{"event_id":"F","summary":"Inspection scheduled","anchors":[{"doc_id":"order","block_id":"page-1","quote":"Inspection on 3 May","exhibit_label":"Ex. 1"}]}}
{"op":"upsert_claim","item":{"claim_id":"C","legal_basis":"Breach","elements":[{"element_id":"E","text":"Performance"}]}}
{"op":"upsert_element_finding","item":{"claim_id":"C","element_id":"E","supporting":["order"],"opposing":[],"fact_ids":["F"],"dispute_ids":[]}}
{"op":"upsert_gap","item":{"gap_id":"G","claim_id":"C","element_id":"E","description":"Signed inspection record missing"}}
{"op":"upsert_deadline","item":{"deadline_id":"due","kind":"response","trigger_event_id":"F","trigger_date":"2026-05-03","limitation_days":14,"buffer_days":3}}
{"op":"upsert_deliverable","item":{"deliverable_id":"brief","doc_type":"brief","audience":"tribunal","ledger_rev":2,"body_artifact_ref":"art_brief:v1"}}
```
