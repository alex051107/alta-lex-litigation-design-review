---
name: Litigation ledger
description: Use for dispute intake triage and the matter ledger (only its tools reach the ledger). Load once when litigation tools are inactive or version changed, including retries or later material.
agents: main
kind: capability
tools: lit_ingest_sources,lit_extract_facts,lit_apply_ops,lit_ledger_read,lit_run_gates,lit_check_deadlines,lit_elements_matrix,lit_analyze_gaps,lit_prepare_research_query,lit_tabular_bridge,lit_workflow,lit_human_act,lit_recognize_pending,lit_memory_sync,lit_research_sync,lit_export_redline,lit_review_sync,docx_read,docx_apply,docx_export,file_read
---

# Litigation ledger and workflow cards

Main writes the ledger; specialists use sealed packets without session history, Project Memory, or Libraries. Load once when tools are inactive or version changed. Reuse `rev` as `expectedRev`; read `actingMatterRoles`, `roleRegistrationPending`, `tasks`, `taskRoutes`, `openCards`, `briefState`, `draftHandoff`, and release data from write receipts instead of polling views.

## Independent review of anonymous arguments
Only for an assigned judge packet. Read `lit_workflow` view `packet` with its exact ID. Use only the supplied Party A and Party B labels, facts, anchors, arguments, and replies. Never seek party names, identify the client, open case files, or draft for either side. Return each point's ID, verdict (`SUSTAINED`, `REJECTED`, or `UNDECIDED`), concise reasoning, and basis. No verdict authorizes a filing.

## Core workflow

### 1. Intake, receipt-driven routing, and modules
Never promise off-record work; flag disclosure risk before written weakness analysis for in-house users lacking external counsel.
1. Admit files once via `lit_ingest_sources({"fileIds":["order"]})` (no Word templates). Inspect `restrictedSourceIds` (never open), `pendingOcrPages` (OCR relevant pages via `lit_recognize_pending`), `includedTextIds`, `readSeparately`, `priorSources`, `actingMatterRoles`, `roleRegistrationPending`, `actingUserId`, and `tasks` on the receipt. Read key originals via `file_read` (omit version by default; pinned `version` + `range="image:pN"` for scans/stamps/signatures). If `roleRegistrationPending`, confirm role before `grant_role` (`basis:"self_declared"`).
2. When `tasks` is empty, admit sources then call `open_task` before cards, briefs, drafts, checks, or exports. Open all source-supported packs (`AMOUNTS`, `DEFENSES`, `REMEDIES`, `JURISDICTION`, `LIMITATION`) with verbatim `signal_anchor` and `depends_on`. Follow `taskRoutes` (`pipeline`: `SIMPLE_FAST` / `COMPLEX_DYNAMIC`; `track`: `FAST` / `STANDARD` / `COMPLEX`) returned by write receipts instead of re-deriving routing rules manually:
   - On `SIMPLE_FAST` / `FAST` work without holds, verify originals once, compute figures deterministically, and deliver directly or auto-lock one Instruction-as-Brief `draft_brief` (follow `draftHandoff` once `LOCKED`), skipping plans, `plan_check`, adversarial rounds, duplicate `drafting`, and redundant polls.
   - On `STANDARD` work, contain a bounded issue to its pack and de-escalate once settled.
   - On multi-file `COMPLEX` work, run `lit_ingest_sources` -> `lit_recognize_pending` -> `lit_tabular_bridge` (`summarize_status` / `sync_import`) -> `lit_extract_facts` -> `lit_analyze_gaps` (switching to `file_read` + `lit_apply_ops` if tabular returns empty or `accepted == 0`), and load `complex_plan_and_adversarial`.
3. Modules: use `lit_tabular_bridge` for multi-file questions or requested tables (`allowPartial=true` on `sync_import` for clean independent files; if cells come back empty or `accepted == 0`, immediately fall back to `file_read` and record anchored events/rules via `lit_apply_ops` rather than polling); `knowledge_search`/`file_find` for large records; `lit_memory_sync` (`mode=pull` leads; `mode=propose`, never `memory_raise_hand`). Verify amounts via `sandbox_compute` or `lit_workflow(view="amount_scenarios", scenarios={currency,components:[{name,choices:[{condition,amount}]}]})`.

### 2. W2 control points, decisions, and drafting handoff
Control points (`lit_human_act`): `grant_role`, `lock_brief` (skipped only on auto-locked Instruction-as-Brief), `decide_release`. Never send unreviewed drafts or redlines to a court or opposing counsel without completing W2 steps 10-12 (`lit_run_gates`, independent `review`, and `decide_release`).
- **Decisions:** Separate `blocks:["lock_brief"]` vs `blocks:["release_external"]` (allows unsigned internal drafts). Run `open_card` -> `ask_decision` (`allowOther:true`) -> `record_reply`; parse conditional replies via `propose_interpretation` + `confirm_interpretation`; then `set_pack` `RESOLVED` or `waive_pack`.
- **Preliminary notice answers:** For a purely preliminary response in `international_arbitration` with an open jurisdictional objection, open a notice task (`target:"OTHER"`), run `record_waiver_check` (`preliminary_task_id`+`draft_brief.preliminary_checks`), and draft unsigned internal `FULL_DRAFT` only on `WARN`/`PASS` (else `ISSUES_ONLY`).
- **Drafting & review:** Record instructions, events, rules, claims/gaps, then `draft_brief` (`facts` (`edit_action` per fact for `AMEND`), `prohibited`: `NO_ADMISSIONS`/`NO_WAIVER`/`NO_SETTLEMENT`/`NO_INTERNAL_ANALYSIS`). Lock if needed (`lock_brief` with `lockScope` `proceeding_id`, `acknowledge`), then follow `draftHandoff` to `delegate` `drafting` once and `review` (`taskType:"qa"`, `fileIds:[]`). In internal drafts with an unresolved branch, draft the baseline and append a conditional replacement paragraph instead of a blank placeholder, keeping disputed unilateral allegations out of our client's factual narrative (in a risk note). Opposing responses use `set_response_mode`/`split_allegations`/`assign_traverse`; post-release material uses `review_material`.

### 3. Ledger operations and refusals
Submit `set_privilege` alone; zones `0`-`5` (tribunal/opposing cap `2`). Core writes use `open_task`, `set_pack`, `upsert_proceeding`, `upsert_event` (verbatim numbers/dates), `upsert_rule` (`category`, `jurisdiction`, `language`, `source_status` with `FOUND` requiring original primary text), `open_card`/`record_reply`/`record_instruction`, `draft_brief`, `upsert_claim`/`upsert_gap`/`upsert_deliverable`, and `lit_human_act`. Do not guess schemas from memory: on `LIT_OP_INVALID` or grounding refusals, read the exact field paths returned in `errors`, fix all items together, and resubmit once with `expectedRev`.
- `LIT_BRIEF_STALE`/`LIT_BRIEF_REVIEW_REQUIRED`: refresh affected pins and relock (or `reuse_after_review` for an unaffected note).
- `LIT_BRIEF_OUTPUT_LEVEL`: inspect `missingPrerequisites`; resolve blockers, satisfy notice checks, or use `ISSUES_ONLY`.
- `LIT_OUTBOUND_QUERY_BLOCKED`/`LIT_RESEARCH_CONTEXT_BLOCKED`: strip names, IDs, amounts, and posture from tickets.
- `LIT_AUTHORITY_REQUIRED`: check `actingMatterRoles` and `proceeding_id`; never repeat unanswered cards.
- Handover: check deliverables, audience/language walls, math, Excel cites, and scans.

## research_and_deadlines
Load only for external legal research channels, neutral ticket mechanics, or advanced deadline-engine parameters (core limitation and Matter Reference Date `as_of` rules live permanently in the controller prompt).

### Second-round supplemental confirmation threshold
When a later turn adds a routine supplemental document (such as a supplemental agreement naming an arbitral institution or forum clause), pause any affected filing draft, open a confirmation card alerting counsel to the conflict and offering local-law verification, and launch heavy external research (`research_pro` or multi-round searches) only after counsel confirms or when an imminent statutory bar makes verification unavoidable. Never run `research_pro` on `SIMPLE_FAST` tasks or unconfirmed routine supplements.

### Global neutral research tickets and channels
1. Screen outbound questions via `lit_prepare_research_query({"question":"What proves acceptance of delivered goods?"})` before `open_ticket`. On closed-record mandates, never call search tools.
2. Open a neutral `open_ticket` (`id`, `decision_ref`, `neutral_question`, `jurisdiction`, `proceeding_id`, separate `version_date` and `case_check_date`, `local_language` ISO code, `candidate_legal_layers`, `decision_maker`, `fact_status`, `authority_requirements`, `excluded_scope` never excluding adverse authority and `disabled_dimensions` limited to `commentary`/`enforcement`/`business_analysis`, up to 3 `required_coverage` items, `major`, `urgent`).
3. Delegate to `legal_research` (`{"id":"<ticket_id>"}`; `"challenge_mode":"independent_blind"` for dispositive major propositions or limitation adverse-risk checks; `"research_pro":true` only when platform mandate grants `high_cost_capability` + web access) or call `lit_research_sync` (`mustAnswer` <= 3; `["SOURCE_DISCOVERY"]` outside the source registry).
4. Search in `local_language` for official statutes, gazettes, rules, treaties, and forms; never treat `SOURCE_UNAVAILABLE` or empty hits as "no rule exists." Track follow-ups via `set_ticket_status` (`RETURNED`, `propositions`, `finding`: `NO_PROGRESS`/`PROGRESS`/`AUTHORITY_CONFLICT`); stop after 2 follow-ups (3 if urgent), 2 consecutive `NO_PROGRESS`, unresolved splits, or budget exhaustion; check unknown job status before retrying.
5. Note holding, controlling facts, distinction, and the strongest opposing reading; archive verified primary text via `upsert_rule` (`source_status="FOUND"`, `text_kind="original"`), and record `accept_ticket` after verifying primary text, contrary authority, and version match.

### Deadline-engine and calendar parameters
- Compute verified cutoffs via `lit_check_deadlines({"audience":"internal_team"})` (passing the Matter Reference Date `as_of`) and `lit_workflow` (`view="limitation"`), surfacing `earliest_candidate_bar_date` and `latest_action_start_date` per protective route.
- Record trigger events, receipt timestamps + IANA time zones, rules, and award page/correction status (`upsert_assessment.award_record` for post-award deadlines). Submit `upsert_deadline` alone only when a calendar write is requested.

## amend_and_word
Load only for localized amendments (`AMEND` via `CHAT_TEXT` or native Word `.docx`), Word exports, tracked redlines, or external release checks.

### Localized amendments (`CHAT_TEXT` and Word)
1. Read the exact base document (`file_read` for TXT/Markdown with `amendment_mode="CHAT_TEXT"`, or `docx_read` for Word with `base_file_id`). `CHAT_TEXT` supports `internal_team` and `tribunal` audiences.
2. Anchor every revised and protected passage separately on `draft_brief.facts` with `edit_action` (e.g. `[{"event_id":"E4","edit_action":"PRESERVE"},{"event_id":"E6","edit_action":"REVISE"}]`). For numbered `[n]` excerpts, anchor every numbered paragraph between the first and last anchored paragraph without omitting middle paragraphs.
3. Keep every `PRESERVE` passage verbatim without silent edits or dropped qualifiers; write full substantive replacement text for every `REVISE` passage and never placeholders such as `"Revision not supplied"`, `"TBD"`, or commentary stubs. Never modify a filed original in place. After `lock_brief`, follow `draftHandoff` / `approvedAmendment` straight to `drafting` and `review`.

### Word versions, redlines, and release (W2 steps 10 to 17)
For court or opposing counsel revisions, follow W2 steps 10 to 17 (lock brief, delegate edits, independent review + `lit_review_sync`, release check + approval, export with change table):
- Save drafts via `artifact_write_version` (`artifactType:"document_draft"`) or edit Word templates via `docx_read` and `docx_apply` (`litigationGate:{"audience":"internal_team"}`).
- Read back saved Word with `docx_read` (1-based non-empty paragraphs) and register via `upsert_deliverable` (verbatim `record_cites` for external audiences; read `reviewTargets` from receipt).
- Call `open_release_check` alone with `id`, `deliverable_id`, `brief_id`. Its write receipt already returns the full release view (`PENDING_RELEASE_REVIEW`, `BLOCKED_VISIBLE_ISSUES`, or `CLEAR`); do not make a redundant `lit_workflow` `view="release"` call afterward. Report status without leaking restricted findings.
- Submit `lit_human_act` `decide_release` (`acknowledged_findings:[]`); if `LIT_FINDINGS_UNACKNOWLEDGED`, report held for restricted counsel review and stop.
- Export via `docx_export` (`artifactId` + `litigationGate:{"audience":<audience>,"decisionId":<release id>}`) or `lit_export_redline` (tracked revisions + change table).
- `lit_run_gates` previews only and never authorizes filing or export:

```json
{"audience": "tribunal", "draft": "Inspection on 3 May", "targetId": "art_brief:v1", "cites": [{"paragraph": 1, "anchor": {"doc_id": "order", "block_id": "page-1", "quote": "Inspection on 3 May", "exhibit_label": "Ex. 1"}}]}
```

## complex_plan_and_adversarial
Load only for `COMPLEX` multi-dependency plans, independent `plan_check`, dual-perspective adversarial rounds, cross-proceeding conflicts, or multi-file batch extraction.

### Three-direction planning and `plan_check`
- Read the plan via `lit_workflow` (`view="planning"`). Combine `upsert_work_plan` and `upsert_milestone` in one batch; use `depends_on` (hard predecessors), `priority_after` (ordering), and `hypothesis_ids` (`upsert_hypothesis`).
- Check `reopen` in `lit_workflow` (`view="planning"`) to see milestones invalidated by changed inputs (`planning.reopen` is read-only), then refresh only affected items via `upsert_milestone` / `upsert_hypothesis` while preserving valid completed work. Track owners, due dates, `effort_hours`, `wait_days`, and `upsert_availability`; enter protective-action mode if capacity cannot meet a deadline.
- On `COMPLEX` matters, run one read-only `plan_check` before drafting (`delegate` to `review`, `taskType:"qa"`, `fileIds:[]`, `confirmedParams.litigationPacket:{"kind":"plan_check","id":"<plan id>"}`). Verify omissions against originals; skip for `FAST`.

### Dual-perspective adversarial review and cross-proceeding conflicts
- Open rounds via `open_round` (`level`: `LIGHT` or `STANDARD`; isolate `evidence_perspective` `"currently_available"` vs. `"potentially_obtainable"`, never sending `"potentially_obtainable"` material to public search; set `issue_key` so renaming deliverables never resets the 2-round cap).
- Follow `next_role` (`attack`, `defense`, `judge`) via `review` sealed packets; record `record_attack`, `record_response`, and `record_verdict`.
- Check cross-proceeding consistency via `lit_workflow` (`view="positions"` / `view="impact"`); block conflicting external submissions until counsel decides.

### Multi-file extraction and ledger schemas
- When the user requests Tabular Review (even for one file), run `lit_tabular_bridge` on authorized non-restricted (`zone < 4`) files.
- At any depth, run `lit_ingest_sources` and any required `lit_recognize_pending`, then use `lit_tabular_bridge` (`summarize`, `summarize_status`, `sync_import` with `allowPartial=true` only for clean independent files, following `nextCall`; fall back to `file_read` + `lit_apply_ops` immediately if cells are empty or `accepted == 0`), `lit_extract_facts` for missing facts, and `lit_analyze_gaps` for confirmed gaps (event-only gaps set `claim_id` and `element_id` to JSON `null` with `event_ids`). Verify leads and `contextReview` rows against originals.
- Tool schemas: `lit_ledger_read({"audience":"internal_team"})`, `lit_extract_facts({"doc_ids":["order"],"max_blocks":8})`, `lit_elements_matrix({"audience":"internal_team","targetAudience":"tribunal"})`, `lit_analyze_gaps({"audience":"internal_team","targetAudience":"tribunal"})`, `lit_tabular_bridge({"mode":"import","audience":"internal_team","rows":[{"doc_id":"order","block_id":"page-1","preview":"Inspection on 3 May"}]})`. Other views: `decisions`, `brief`, `rules`, `limitation`, `positions`, `impact`, `traverse`, `damages`, `knowledge_chain`, `planning`, `governance` (never `packet` from Main).

```jsonl
{"op":"set_privilege","evidence_id":"order","zone":1,"basis":"none","asserted_by":"model_suggested"}
{"op":"upsert_event","item":{"event_id":"F","summary":"Inspection scheduled","anchors":[{"doc_id":"order","block_id":"page-1","quote":"Inspection on 3 May","exhibit_label":"Ex. 1"}]}}
{"op":"upsert_claim","item":{"claim_id":"C","legal_basis":"Breach","elements":[{"element_id":"E","text":"Performance"}]}}
{"op":"upsert_element_finding","item":{"claim_id":"C","element_id":"E","supporting":["order"],"opposing":[],"fact_ids":["F"],"dispute_ids":[]}}
{"op":"upsert_gap","item":{"gap_id":"G","claim_id":"C","element_id":"E","description":"Signed inspection record missing"}}
{"op":"upsert_deadline","item":{"deadline_id":"due","kind":"response","trigger_event_id":"F","trigger_date":"2026-05-03","limitation_days":14,"buffer_days":3}}
{"op":"upsert_deliverable","item":{"deliverable_id":"brief","doc_type":"brief","audience":"tribunal","ledger_rev":2,"body_artifact_ref":"art_brief:v1"}}
```
