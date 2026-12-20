"""Matter release decisions bind one reviewed document to one recipient and audience."""
from datetime import datetime, timezone
import re
from typing import Literal

from pydantic import AwareDatetime, Field

from ... import authority
from . import cross_border
from ...base import AreaSpec, Audience, Authority, Blocker, Id, LedgerInvariantError, OpSpec, Pins, Record, SourceAnchor, digest


class RestrictedFinding(Record):
    id: Id
    check_id: Id
    category: Literal["PRIVILEGE", "SETTLEMENT", "RESTRICTED_TEXT", "RESTRICTED_REFERENCE", "COLLATERAL_USE", "DISCLOSURE_REVIEW", "POSITION_REVIEW", "NOTICE_EVIDENCE"]
    paragraph: int | None = None
    detail: str


class ReleaseCheck(Record):
    transfer_declared: bool = Field(default=False, exclude_if=lambda v: not v)
    id: Id
    deliverable_id: Id
    brief_id: Id | None = Field(default=None, exclude_if=lambda v: v is None)
    target_id: Id
    audience: Audience
    file_hash: Id
    visible: list[str] = []
    finding_ids: list[Id] = []
    evidence_versions: dict[Id, str] = {}
    pins: Pins


class MaterialReview(Record):
    id: Id
    evidence_id: Id
    affects: list[Id] = []
    reason: Id
    by: Id
    version_digest: Id


class DisclosureReview(Record):
    """Lead counsel's assessment. The program checks locators, not legal sufficiency."""
    rule: SourceAnchor
    record: SourceAnchor
    facts_reviewed: Literal[True]
    authorities_reviewed: Literal[True]
    required_disclosure_complete: Literal[True]


_WITHOUT_NOTICE = re.compile(
    r"单方(?:临时措施|保全|临时禁令|禁令)?申请|单方临时措施|不通知对方(?:的)?申请|"
    r"\b(?:ex[ _-]+parte|without[ _-]+notice)[ _-]+(?:motion|application|injunction|order)\b|"
    r"\b(?:motion|application)[ _-]+(?:made[ _-]+)?(?:ex[ _-]+parte|without[ _-]+notice)\b", re.I)


def requires_disclosure(state, draft, brief_id, headings=()):
    if draft.audience not in (Audience.TRIBUNAL, Audience.PUBLIC_RECORD):
        return False
    tasks = state.intake.tasks
    linked = [t for t in tasks.values() if t.created_from == draft.deliverable_id]
    brief = state.intake.briefs.get(brief_id)
    if brief and brief.task_id in tasks:
        linked.append(tasks[brief.task_id])
    kinds = [draft.doc_type, *(t.deliverable_kind for t in (linked or tasks.values()))]
    return any(_WITHOUT_NOTICE.search(s) or re.fullmatch(
        r"(?:ex[ _-]+parte|without[ _-]+notice)", s.strip(), re.I) for s in kinds) or any(
        _WITHOUT_NOTICE.match(s.strip()) for s in headings)


def disclosure_cleared(state, check, review):
    from ..intake import grounded
    if not (requires_disclosure(state, state.deliverables[check.deliverable_id], check.brief_id)
            or any(state.release.findings[k].category == "DISCLOSURE_REVIEW" for k in check.finding_ids)):
        return True
    return bool(review and grounded(state, review.rule) and grounded(state, review.record))


class Terms(Record):
    disclosure_review: DisclosureReview | None = Field(default=None, exclude_if=lambda v: v is None)
    id: Id
    check_id: Id
    audience: Audience
    recipient: Id
    purpose: Id
    approved_statements: list[SourceAnchor] = []
    open_assumptions: list[str] = []
    exceptions: list[str] = []
    acknowledged_findings: list[Id] = []
    at: AwareDatetime


class ReleaseDecision(Terms):
    decided_by: Id
    role: authority.Role
    file_hash: Id
    pins: Pins


class ExportRecord(Record):
    id: Id
    decision_id: Id
    file_hash: Id
    ledger_rev: int
    at: AwareDatetime


class ReleaseSlice(Record):
    checks: dict[Id, ReleaseCheck] = {}
    findings: dict[Id, RestrictedFinding] = {}
    reviews: dict[Id, MaterialReview] = {}
    decisions: dict[Id, ReleaseDecision] = {}
    exports: dict[Id, ExportRecord] = {}
    transfer_reviews: dict[Id, cross_border.TransferRecord] = Field(default_factory=dict, exclude_if=lambda v: not v)

    permits_download = staticmethod(cross_border.permits_download)

    def affected_exports(self, state):
        from ...ledger.registry import stale
        out = []
        for e in self.exports.values():
            decision = self.decisions[e.decision_id]
            check = self.checks.get(decision.check_id)
            task_id, proc_id = _check_scope(state, check.deliverable_id, check.brief_id) if check else (None, None)
            if stale(decision.pins, state, task_id=task_id, proceeding_id=proc_id):
                out.append(e.id)
        return out

    @staticmethod
    def is_w2(state):
        from ...ledger.registry import workflow_generation
        return workflow_generation(state) == "W2"

    def ordinary_for(self, state, key, audience):
        candidates = [c for c in self.checks.values() if audience == Audience.INTERNAL_TEAM or c.audience == audience]
        if key is None:
            if len({c.deliverable_id for c in candidates}) != 1:
                return ordinary(state, None)
            check = candidates[-1]
        else:
            check = next((c for c in reversed(candidates) if key in (c.id, c.deliverable_id, c.target_id)), None)
        response = ordinary(state, check)
        if audience == Audience.INTERNAL_TEAM and check and state.intake.instructions:
            from ...chronology.notice_support import notice_reviews, notice_tasks

            ids = notice_tasks(state, check.deliverable_id, check.brief_id)
            notices = {row["instruction_id"]: row for key in ids
                       for row in notice_reviews(state, key)}
            if notices:
                response["notice_reviews"] = list(notices.values())
        return response

    @staticmethod
    def restricted_blockers(state, draft, brief_id=None):
        blockers = cross_area_blockers(state, draft.deliverable_id, brief_id, draft.audience)
        return [dict(category="COLLATERAL_USE", paragraph=None, detail=b.code) for b in blockers if not b.visible]

    @staticmethod
    def projection(state, check):
        return ordinary(state, check)

    @staticmethod
    def export_problem(state, decision, fingerprint, at):
        return export_problem(state, decision, fingerprint, at)


class Open(Record):
    transfer_declared: bool = Field(default=False, exclude_if=lambda v: not v)
    op: Literal["open_release_check"]
    id: Id
    deliverable_id: Id
    brief_id: Id | None = Field(default=None, exclude_if=lambda v: v is None)
    file_hash: Id
    findings: list[RestrictedFinding]
    visible: list[str]
    at: AwareDatetime


class Review(Record):
    op: Literal["review_material"]
    id: Id
    evidence_id: Id
    affects: list[Id] = []
    reason: Id


class Decide(Terms):
    op: Literal["decide_release"]
    proceeding_id: Id | None = None
    jurisdiction: str | None = None


class Export(ExportRecord):
    op: Literal["record_export"]


def digests(state):
    return {k: digest(v.model_dump(mode="json")) for field in ReleaseSlice.model_fields
            for k, v in getattr(state.release, field).items()}


def _checked_id(state, key):
    if key in digests(state):
        raise LedgerInvariantError("Release record already exists")


def blockers(state, deliverable_id, audience):
    from ...ledger.registry import record_digests
    briefs = getattr(state.intake, "briefs", {})
    facts = {f.event_id for b in briefs.values() if b.status == "LOCKED" for f in b.facts}
    docs = {a.doc_id for d in state.disputes.values() if d.status != "resolved" and facts.intersection(d.event_ids)
            for pos in d.positions for a in pos.anchors}
    for edge in state.fact_edges.values():
        if edge.kind == "contradicts" and facts.intersection([edge.from_event_id, edge.to_event_id]):
            docs.update(a.doc_id for a in edge.anchors)
            for key in {edge.from_event_id, edge.to_event_id} - facts:
                if key in state.chronology:
                    docs.update(a.doc_id for a in state.chronology[key].anchors)
    prior = next((c for c in state.release.checks.values() if c.deliverable_id == deliverable_id), None)
    new = {key for key,e in state.evidence.items() if prior and prior.evidence_versions.get(key) != evidence_version(e)}
    if not docs and not new:
        return []
    values = record_digests(state)
    reviewed = {r.evidence_id for r in state.release.reviews.values() if values.get(r.evidence_id) == r.version_digest}
    return [Blocker("UNREVIEWED_REBUTTAL" if e.doc_id in docs else "UNREVIEWED_MATERIAL", True, k)
            for k, e in state.evidence.items() if (k in new or e.doc_id in docs) and k not in reviewed]


def cross_area_blockers(state, deliverable_id, brief_id, audience, at=None, purpose=None):
    from ...ledger.registry import AREAS
    for key in dict.fromkeys((brief_id or deliverable_id, deliverable_id)):
        for area in AREAS:
            if area.name == "intake" and purpose is not None:
                yield from area.blockers(state, key, audience, purpose=purpose)
            elif at and area.name == "decisions":
                yield from area.blockers(state, key, audience, at=at)
            elif at and area.name == "rules":
                yield from area.blockers(state, key, audience, as_of=at.date())
            else:
                yield from area.blockers(state, key, audience)


def representation_unchecked(state, check, at):
    from ..rules import rule_issue, signoff

    if check.audience not in {Audience.TRIBUNAL, Audience.PUBLIC_RECORD, Audience.OPPOSING}:
        return False
    requirements = [r for r in state.rules.items.values()
                    if "REQ-REPRESENTATION" in (r.issue_id, r.id)
                    and (r.scope_all_drafts or not r.affected_deliverables or check.deliverable_id in r.affected_deliverables)]
    if not requirements:
        return False
    at = at or datetime.now(timezone.utc)
    pending = {(r.jurisdiction, r.proceeding_id) for r in requirements}
    for rule in requirements:
        if rule.rule_layer not in {2, 3} or rule_issue(state, rule.id, at.date()):
            continue
        signed = signoff(state, rule.id)
        if signed and any(g.id in signed.pins.records and g.user_id == signed.by_user and g.active_at(at)
                          and rule.jurisdiction in g.jurisdictions for g in state.authority.grants):
            pending.discard((rule.jurisdiction, rule.proceeding_id))
    return bool(pending)


def visible(state, check, at=None, purpose=None, recipient=None):
    issues = {b.code for b in cross_area_blockers(state, check.deliverable_id, check.brief_id, check.audience, at, purpose)
              if b.visible}
    # The review can be cleared later. Never freeze it into the original list of file findings.
    if representation_unchecked(state, check, at):
        issues.add("REPRESENTATION_REVIEW_REQUIRED")
    if check.id in state.release.checks and cross_border.pending(state, check, at, purpose, recipient):
        issues.add(cross_border.review_issue(state, check, purpose, recipient) or cross_border.ISSUE)
    return sorted(set(check.visible) | issues)


def evidence_version(evidence):
    return evidence.version or digest({key: block.text for key, block in evidence.blocks.items()})


def _norm_preserve(text: str) -> str:
    cleaned = re.sub(r"\r\n?", "\n", text or "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.splitlines()]
    return "\n".join(line for line in lines if line)


_BRACKET_NUM_RE = re.compile(r"^\s*\[(\d{1,3})\]")
_INLINE_BRACKET_SPLIT_RE = re.compile(r"(?<!^)\s+(?=\[\d{1,3}\]\s)")


def _extract_bracket_segments_with_leading(paragraphs: list[str]) -> tuple[list[str], dict[int, str]]:
    leading: list[str] = []
    segments: dict[int, list[str]] = {}
    current: int | None = None
    for para in paragraphs:
        for raw_line in (para or "").splitlines():
            for chunk in _INLINE_BRACKET_SPLIT_RE.split(raw_line.strip()):
                stripped = chunk.strip()
                if not stripped:
                    continue
                m = _BRACKET_NUM_RE.match(stripped)
                if m:
                    current = int(m.group(1))
                    segments.setdefault(current, []).append(stripped)
                elif current is not None:
                    segments[current].append(stripped)
                else:
                    leading.append(stripped)
    return leading, {k: "\n".join(v) for k, v in segments.items()}


def _extract_bracket_segments(paragraphs: list[str]) -> dict[int, str]:
    _, segments = _extract_bracket_segments_with_leading(paragraphs)
    return segments


def _base_leading_norm(state, brief) -> str:
    if not brief.base_file_id:
        return ""
    ev = state.evidence.get(brief.base_file_id) or next(
        (e for e in state.evidence.values() if e.doc_id == brief.base_file_id),
        None,
    )
    if ev is None:
        return ""
    raw_paras = [b.text for b in ev.blocks.values() if b.text and b.text.strip()]
    base_leading, base_segs = _extract_bracket_segments_with_leading(raw_paras)
    if not base_segs:
        return ""
    return _norm_preserve("\n".join(base_leading))


_BARE_LIST_MARKER_RE = re.compile(r"^\s*(?:\d+[.)]|[ivxlcdm]+[.)]|\([a-z0-9]{1,3}\))\s*$", re.I)


def _revise_segment_has_placeholder(seg: str) -> bool:
    from ...placeholders import contains_placeholder_text, has_substantive_text

    if not seg or not has_substantive_text(seg) or contains_placeholder_text(seg):
        return True
    for raw_line in seg.splitlines():
        line = raw_line.strip()
        if not line or _BARE_LIST_MARKER_RE.fullmatch(line):
            continue
        if contains_placeholder_text(line):
            return True
    return False


def _check_single_amendment_brief(state, brief, para_list, para_lines, para_norms, leading_lines, segments) -> list[dict]:
    from ...placeholders import contains_placeholder_text, has_substantive_text

    issues: list[dict] = []
    preserve_facts = [f for f in brief.facts if f.edit_action == "PRESERVE"]
    revise_facts = [f for f in brief.facts if f.edit_action == "REVISE"]

    bracket_facts = [
        int(m.group(1))
        for f in brief.facts
        if f.edit_action in ("PRESERVE", "REVISE") and (m := _BRACKET_NUM_RE.match((f.anchor.quote or "").strip()))
    ]
    if bracket_facts and segments and leading_lines:
        # Unnumbered text inserted before the first numbered paragraph ([1]) is only allowed if it
        # exactly matches the base document's preserved pre-numbered header or an explicit PRESERVE quote.
        leading_norm = _norm_preserve("\n".join(leading_lines))
        allowed_leading = _base_leading_norm(state, brief)
        unnumbered_preserve = {
            _norm_preserve(f.anchor.quote)
            for f in preserve_facts
            if (f.anchor.quote or "").strip() and not _BRACKET_NUM_RE.match((f.anchor.quote or "").strip())
        }
        if leading_norm != allowed_leading and leading_norm not in unnumbered_preserve:
            issues.append({
                "code": "LIT_PRESERVED_PARAGRAPH_MODIFIED",
                "event_id": preserve_facts[0].event_id if preserve_facts else None,
                "detail": "Unauthorized unnumbered text was inserted before the first numbered paragraph.",
            })

    para_cursor = 0
    preserved_line_indices: set[int] = set()
    for f in preserve_facts:
        raw_quote = (f.anchor.quote or "").strip()
        expected = _norm_preserve(raw_quote)
        if not expected:
            continue
        bracket_match = _BRACKET_NUM_RE.match(raw_quote)
        if bracket_match and segments:
            num = int(bracket_match.group(1))
            actual_seg = _norm_preserve(segments.get(num, ""))
            if actual_seg != expected:
                issues.append({
                    "code": "LIT_PRESERVED_PARAGRAPH_MODIFIED",
                    "event_id": f.event_id,
                    "detail": f"Protected PRESERVE passage [{num}] ({f.event_id}) was modified, appended to, or omitted.",
                })
            continue
        exp_lines = [_norm_preserve(line) for line in raw_quote.splitlines() if line.strip()]
        if not exp_lines:
            continue
        matched_at = None
        width = len(exp_lines)
        for idx in range(para_cursor, len(para_norms) - width + 1):
            if para_norms[idx:idx + width] == exp_lines:
                matched_at = idx
                break
        if matched_at is None:
            issues.append({
                "code": "LIT_PRESERVED_PARAGRAPH_MODIFIED",
                "event_id": f.event_id,
                "detail": f"Protected PRESERVE passage ({f.event_id}) was modified, appended to, or omitted.",
            })
        else:
            preserved_line_indices.update(range(matched_at, matched_at + width))
            para_cursor = matched_at + width

    # Only check REVISE scope for empty or placeholder text; PRESERVE passages are verified verbatim only.
    if revise_facts:
        expected_revise_nums = []
        for f in revise_facts:
            m = _BRACKET_NUM_RE.match((f.anchor.quote or "").strip())
            if m:
                expected_revise_nums.append((int(m.group(1)), f))
        if expected_revise_nums and len(expected_revise_nums) == len(revise_facts):
            for num, f in expected_revise_nums:
                seg = segments.get(num)
                if _revise_segment_has_placeholder(seg or ""):
                    issues.append({
                        "code": "LIT_REVISED_PARAGRAPH_EMPTY",
                        "event_id": f.event_id,
                        "detail": f"Revised paragraph [{num}] ({f.event_id}) is missing or contains placeholder text.",
                    })
        else:
            preserve_norms = {_norm_preserve(f.anchor.quote) for f in preserve_facts if (f.anchor.quote or "").strip()}
            non_preserved_lines = [
                line for idx, line in enumerate(para_lines)
                if idx not in preserved_line_indices and _norm_preserve(line) not in preserve_norms
            ]
            placeholder_in_revise = any(
                not _BARE_LIST_MARKER_RE.fullmatch(line) and contains_placeholder_text(line)
                for line in non_preserved_lines
            )
            substantive_non_preserved = [
                p for p in para_list
                if _norm_preserve(p) not in preserve_norms
                and not _BARE_LIST_MARKER_RE.fullmatch(p.strip())
                and has_substantive_text(p)
                and not contains_placeholder_text(p)
            ]
            if placeholder_in_revise or not substantive_non_preserved:
                issues.append({
                    "code": "LIT_REVISED_PARAGRAPH_EMPTY",
                    "event_id": revise_facts[0].event_id,
                    "detail": (
                        "Revised paragraph contains placeholder text (such as 'Revision not supplied' or 'TBD')."
                        if placeholder_in_revise
                        else "No substantive revised paragraph supplied for REVISE scope."
                    ),
                })
    return issues


_ATTRIB_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had",
    "was", "were", "are", "not", "but", "under", "into", "over", "its", "their",
    "shall", "will", "would", "could", "should", "may", "also", "been", "being",
})


def _content_tokens(text: str) -> set[str]:
    cleaned = _BRACKET_NUM_RE.sub("", text or "").casefold()
    words = {w for w in re.findall(r"[a-z0-9]{3,}", cleaned) if w not in _ATTRIB_STOPWORDS}
    cjk = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
    for chunk in cjk:
        for i in range(len(chunk) - 1):
            words.add(chunk[i:i + 2])
    return words


def _bracket_anchors_match_draft(cand_anchors: dict[int, str], segments: dict[int, list[str]]) -> bool:
    for num, anchor_text in cand_anchors.items():
        if num not in segments:
            continue
        anchor_toks = _content_tokens(anchor_text)
        if not anchor_toks:
            continue
        seg_text = segments[num] if isinstance(segments[num], str) else " ".join(segments[num])
        seg_toks = _content_tokens(seg_text)
        if not seg_toks:
            continue
        overlap = len(anchor_toks & seg_toks) / min(len(anchor_toks), len(seg_toks))
        if overlap >= 0.40:
            return True
    return False


def check_amendment_integrity(
    state, brief_id, paragraphs, *, deliverable_id=None, cited_doc_ids: set[str] | None = None
) -> list[dict]:
    """Deterministically verify PRESERVE verbatim fidelity and REVISE substantive non-placeholder text."""
    para_list = [p for p in paragraphs if isinstance(p, str) and p.strip()]
    para_lines = [line.strip() for p in para_list for line in p.splitlines() if line.strip()]
    para_norms = [_norm_preserve(line) for line in para_lines]
    leading_lines, segments = _extract_bracket_segments_with_leading(para_list)

    brief = state.intake.briefs.get(brief_id) if brief_id else None
    if brief is None and deliverable_id:
        tasks = {t.id for t in state.intake.tasks.values() if t.created_from == deliverable_id}
        if not tasks and len(state.intake.tasks) == 1:
            sole_task = next(iter(state.intake.tasks.values()))
            if sole_task.kind == "AMEND":
                tasks = {sole_task.id}
        brief = max(
            (b for b in state.intake.briefs.values()
             if b.task_id in tasks and b.status == "LOCKED" and any(f.edit_action for f in b.facts)),
            key=lambda b: b.version,
            default=None,
        )
    if brief is not None:
        if not any(f.edit_action for f in brief.facts):
            return []
        return _check_single_amendment_brief(
            state, brief, para_list, para_lines, para_norms, leading_lines, segments,
        )

    # Even when deliverable_id is already registered but brief_id was omitted on a multi-task
    # matter, still fall through to structural attribution so amendment drafts matching a locked
    # amendment brief (by cited doc, verbatim PRESERVE quote, or overlapping [n] anchor text)
    # cannot bypass integrity checks, while unrelated numbered pleadings return [] below.
    locked_amends = [
        b for b in state.intake.briefs.values()
        if b.status == "LOCKED" and any(f.edit_action for f in b.facts)
    ]
    if not locked_amends:
        return []

    cited = set(cited_doc_ids or ())
    para_norm_set = set(para_norms)

    from ...placeholders import contains_placeholder_text

    implicated = []
    for cand in locked_amends:
        cand_docs = ({cand.base_file_id} if cand.base_file_id else set()) | {
            f.anchor.doc_id for f in cand.facts if f.anchor and f.anchor.doc_id
        }
        cand_anchors: dict[int, str] = {}
        for f in cand.facts:
            if f.edit_action in ("PRESERVE", "REVISE"):
                q = (f.anchor.quote or "").strip()
                m = _BRACKET_NUM_RE.match(q)
                if m:
                    cand_anchors[int(m.group(1))] = q
        cand_preserve_norms = {
            _norm_preserve(f.anchor.quote)
            for f in cand.facts
            if f.edit_action == "PRESERVE" and (f.anchor.quote or "").strip()
        }
        shared_nums = set(cand_anchors.keys()) & set(segments.keys())
        has_placeholder_in_shared = any(
            contains_placeholder_text(segments[n] if isinstance(segments[n], str) else " ".join(segments[n]))
            for n in shared_nums
        )
        all_tasks_are_amend = bool(state.intake.tasks) and all(
            t.kind == "AMEND" for t in state.intake.tasks.values()
        )
        if (
            (cited and bool(cand_docs & cited))
            or bool(cand_preserve_norms & para_norm_set)
            or (cand_anchors and segments and _bracket_anchors_match_draft(cand_anchors, segments))
            or (shared_nums and (has_placeholder_in_shared or all_tasks_are_amend))
        ):
            implicated.append(cand)

    if not implicated:
        return []

    if len(implicated) == 1:
        errs = _check_single_amendment_brief(
            state, implicated[0], para_list, para_lines, para_norms, leading_lines, segments,
        )
        if errs:
            errs[0] = {
                **errs[0],
                "detail": (
                    f"{errs[0]['detail']} (brief_id omitted; matched locked amendment brief "
                    f"'{implicated[0].id}' — pass explicit brief_id if releasing a separate document)"
                ),
            }
        return errs

    # Multiple candidate locked amendments matched structurally (e.g., 2 AMEND briefs both using [1]/[2]):
    # pass if the draft cleanly satisfies any implicated brief; otherwise surface the closest brief's defects.
    results = [
        (cand, _check_single_amendment_brief(state, cand, para_list, para_lines, para_norms, leading_lines, segments))
        for cand in implicated
    ]
    if any(not errs for _, errs in results):
        return []
    results.sort(key=lambda pair: (len(pair[1]), -pair[0].version))
    best_cand, best_errs = results[0]
    if best_errs:
        best_errs[0] = {
            **best_errs[0],
            "detail": (
                f"{best_errs[0]['detail']} (brief_id omitted; matched locked amendment brief "
                f"'{best_cand.id}' — pass explicit brief_id if releasing a separate document)"
            ),
        }
    return best_errs


def _check_scope(state, deliverable_id: str | None, brief_id: str | None) -> tuple[str | None, str | None]:
    brief = state.intake.briefs.get(brief_id) if brief_id else None
    if brief is not None:
        task = state.intake.tasks.get(brief.task_id)
        if task is not None:
            return task.id, task.proceeding_id
    if deliverable_id:
        tasks = [t for t in state.intake.tasks.values() if t.created_from == deliverable_id]
        if len(tasks) == 1:
            return tasks[0].id, tasks[0].proceeding_id
    return None, None


def open_check(state, op, ctx):
    from ...ledger.registry import authority_digest, evidence_digest, evidence_in_scope, record_digests
    _checked_id(state, op.id)
    draft = state.deliverables.get(op.deliverable_id)
    if draft is None:
        raise LedgerInvariantError("LIT_RELEASE_REQUIRED")
    task_id, proc_id = _check_scope(state, op.deliverable_id, op.brief_id)
    scoped_ev = {k: e for k, e in state.evidence.items() if evidence_in_scope(e, task_id=task_id, proceeding_id=proc_id)}
    records = record_digests(state)
    pinned_keys = {op.deliverable_id, *scoped_ev}
    pins = Pins(
        ledger_rev=state.rev + 1,
        records={k: records[k] for k in pinned_keys if k in records},
        authority=authority_digest(state, op.at),
        evidence_set=evidence_digest(state, task_id=task_id, proceeding_id=proc_id),
    )
    for finding in op.findings:
        _checked_id(state, finding.id)
        state.release.findings[finding.id] = finding
    check = ReleaseCheck(id=op.id, deliverable_id=op.deliverable_id, brief_id=op.brief_id,
        transfer_declared=op.transfer_declared,
        target_id=draft.body_artifact_ref, file_hash=op.file_hash, audience=draft.audience, visible=op.visible,
        finding_ids=[f.id for f in op.findings], evidence_versions={k: evidence_version(e) for k, e in scoped_ev.items()},
        pins=pins)
    check.visible = visible(state, check, op.at)
    state.release.checks[op.id] = check


def review(state, op, ctx):
    from ...ledger.registry import record_digests
    _checked_id(state, op.id)
    if op.evidence_id not in state.evidence:
        raise LedgerInvariantError("Unknown evidence")
    state.release.reviews[op.id] = MaterialReview(**op.model_dump(exclude={"op"}), by=ctx.identity,
                                                 version_digest=record_digests(state)[op.evidence_id])


def decide(state, op, ctx):
    from ...ledger.registry import stale
    _checked_id(state, op.id)
    check = state.release.checks.get(op.check_id)
    if check is None or check.audience != op.audience:
        raise LedgerInvariantError("LIT_RELEASE_REQUIRED")
    # W1 Deliverable has no proceeding or jurisdiction. Only matter-wide releases are valid for it.
    if op.proceeding_id is not None or op.jurisdiction is not None:
        raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
    capability = "release_internal" if check.audience in (Audience.CLIENT, Audience.INTERNAL_TEAM) else "release_external"
    if not authority.authorized(state, op, ctx.identity, capability) or not authority.holds(state, ctx.identity, "restricted_review", op.at):
        raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
    task_id, proc_id = _check_scope(state, check.deliverable_id, check.brief_id)
    if state.rev != check.pins.ledger_rev or stale(check.pins, state, at=op.at, task_id=task_id, proceeding_id=proc_id):
        raise LedgerInvariantError("LIT_RELEASE_STALE")
    issues = visible(state, check, op.at, op.purpose, op.recipient)
    if issues:
        raise LedgerInvariantError("LIT_MATERIAL_UNREVIEWED" if {"UNREVIEWED_REBUTTAL", "UNREVIEWED_MATERIAL"}.intersection(issues) else "LIT_RELEASE_REQUIRED")
    if state.release.restricted_blockers(state, state.deliverables[check.deliverable_id], check.brief_id):
        raise LedgerInvariantError("LIT_RELEASE_REQUIRED")
    # Acknowledging the review is insufficient when the text conflicts with the record.
    if any(state.release.findings[k].category in {"POSITION_REVIEW", "NOTICE_EVIDENCE"} for k in check.finding_ids):
        raise LedgerInvariantError("LIT_RELEASE_REQUIRED")
    if not disclosure_cleared(state, check, op.disclosure_review):
        raise LedgerInvariantError("LIT_RELEASE_REQUIRED")
    if set(check.finding_ids) != set(op.acknowledged_findings):
        raise LedgerInvariantError("LIT_FINDINGS_UNACKNOWLEDGED")
    role = next(g.role for g in state.authority.grants if g.user_id == ctx.identity and g.role in
                authority.CAPABILITIES[capability] and g.active_at(op.at) and not g.scope)
    state.release.decisions[op.id] = ReleaseDecision(**op.model_dump(exclude={"op","proceeding_id","jurisdiction"}),
        role=role, decided_by=ctx.identity, file_hash=check.file_hash,
        pins=check.pins.model_copy(update={"ledger_rev": state.rev + 1}))


def export_problem(state, decision, file_hash, at):
    from ...ledger.registry import stale
    if not decision:
        return "LIT_RELEASE_REQUIRED"
    check = state.release.checks[decision.check_id]
    if not disclosure_cleared(state, check, decision.disclosure_review):
        return "LIT_RELEASE_REQUIRED"
    issues = visible(state, check, at, decision.purpose, decision.recipient)
    if {"UNREVIEWED_REBUTTAL", "UNREVIEWED_MATERIAL"}.intersection(issues):
        return "LIT_MATERIAL_UNREVIEWED"
    if file_hash != decision.file_hash:
        return "LIT_RELEASE_FILE_CHANGED"
    task_id, proc_id = _check_scope(state, check.deliverable_id, check.brief_id)
    export_revs = {e.ledger_rev for e in state.release.exports.values() if e.decision_id == decision.id}
    if (issues or any(rev not in export_revs for rev in range(decision.pins.ledger_rev, state.rev))
            or stale(decision.pins, state, at=at, task_id=task_id, proceeding_id=proc_id)):
        return "LIT_RELEASE_STALE"
    return None


def ordinary(state, check, at=None):
    at = at or datetime.now(timezone.utc)
    if check:
        issues = visible(state, check, at)
        if issues:
            out = {"state": "BLOCKED_VISIBLE_ISSUES", "issues": issues}
            if cross_border.GENERIC_ISSUE in issues or cross_border.ISSUE in issues:
                report = cross_border.evaluate_transfer(state, check)
                if report:
                    out["transfer_jurisdictions"] = report["origin_jurisdictions"]
            return out
        for d in state.release.decisions.values():
            if d.check_id == check.id and not export_problem(state, d, check.file_hash, at):
                return {"state": "CLEAR", "decisionId": d.id}
    return {"state": "PENDING_RELEASE_REVIEW"}


def restricted(state, check_id, uid, at=None):
    if not authority.holds(state, uid, "restricted_review", at or datetime.now(timezone.utc)):
        raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
    return [state.release.findings[k].model_dump(mode="json") for k in state.release.checks[check_id].finding_ids]


def record_export(state, op, ctx):
    if ctx.identity != "export" or op.ledger_rev != state.rev:
        raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
    problem = export_problem(state, state.release.decisions.get(op.decision_id), op.file_hash, op.at)
    if problem:
        raise LedgerInvariantError(problem)
    _checked_id(state, op.id)
    state.release.exports[op.id] = ExportRecord(**op.model_dump(exclude={"op"}))


def settled(state, key):
    if key in state.release.decisions:
        return not export_problem(state, state.release.decisions[key], state.release.decisions[key].file_hash, None)
    if review := state.release.reviews.get(key):
        from ...ledger.registry import record_digests
        return review.version_digest == record_digests(state).get(review.evidence_id)
    if key in state.release.checks:
        return ordinary(state, state.release.checks[key])["state"] == "CLEAR"
    return True if key in state.release.exports else None


def release_view(state, ctx, params):
    return state.release.ordinary_for(state, params.get("id"), ctx.audience)


AREA = AreaSpec("release", ReleaseSlice, (
    OpSpec(Open, open_check, Authority.MODEL, enrich="release.check"), OpSpec(Review, review, Authority.MODEL),
    OpSpec(cross_border.ReviewTransfer, cross_border.review_transfer, Authority.HUMAN_ACT, "sign_rule"),
    OpSpec(Decide, decide, Authority.HUMAN_ACT, "release_internal"), OpSpec(Export, record_export, Authority.RULE),
), views={"release": release_view}, digests=digests, blockers=blockers, settled=settled)
