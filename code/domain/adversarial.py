"""Isolated adversarial review of a draft: an attacker, a defender and a blind judge, at most two rounds per document.
Every record here is privileged work product; only the main agent reads it, and each side reads only its own packet."""

import re
from hashlib import sha256
from typing import Literal

from pydantic import AwareDatetime, Field, PrivateAttr

from .support import proof_gaps, unsubstantiated
from ...authority import holds
from ...base import AreaSpec, Audience, Authority, Id, LedgerInvariantError, OpSpec, Record, SourceAnchor, digest


MAX_ROUNDS = 2
# Words that say whose side the writer is on (PRD 4.5). The judge reads party labels instead.
OWN_SIDE = ("我方客户", "我方", "本方", "our client", "my client")
OTHER_SIDE = ("对方", "opposing party", "their client")
# Procedural role words read as the label of the party holding that role, so the text names no role term.
ROLE_WORDS = {"claimant": ("仲裁申请人", "申请人", "原告"), "respondent": ("仲裁被申请人", "被申请人", "被告")}
ROLES = {"claimant": {"claimant", "applicant", "plaintiff", "申请人", "仲裁申请人", "原告"},
         "respondent": {"respondent", "defendant", "被申请人", "仲裁被申请人", "被告"}}
# "被告知" means "was told"; its synonym keeps the verb whole instead of reading 被告 as the defendant.
VERBS = {"被告知": "获告知"}
OPAQUE = {"doc_id", "block_id", "exhibit_label", "bates"}


class Packet(Record):
    id: Id
    kind: Literal["brief", "review", "research", "attack", "defense", "judge"]
    content_digest: str
    relabel: dict[str, str] = Field(default_factory=dict, exclude_if=lambda v: not v)


class AttackPoint(Record):
    id: Id
    round_id: Id
    issue: str = Field(min_length=1)
    attack: str = Field(min_length=1)
    basis_anchor: SourceAnchor | None = Field(default=None, exclude_if=lambda v: v is None)
    response: str | None = Field(default=None, exclude_if=lambda v: v is None)
    verdict: Literal["SUSTAINED", "REJECTED", "UNDECIDED"] | None = Field(default=None, exclude_if=lambda v: v is None)
    adopted_by: Id | None = Field(default=None, exclude_if=lambda v: v is None)
    adopted_at: AwareDatetime | None = Field(default=None, exclude_if=lambda v: v is None)


EvidencePerspective = Literal["currently_available", "potentially_obtainable"]


class AdversarialRound(Record):
    id: Id
    deliverable_id: Id
    level: Literal["LIGHT", "STANDARD"]
    number: Literal[1, 2]
    evidence_perspective: EvidencePerspective = Field(
        default="currently_available", exclude_if=lambda v: v == "currently_available"
    )
    issue_key: Id | None = Field(default=None, exclude_if=lambda v: v is None)
    status: Literal["OPEN", "ATTACKED", "DEFENDED", "JUDGED", "ADOPTED", "DISCARDED"] = "OPEN"
    packets: dict[str, Packet] = Field(default_factory=dict, exclude_if=lambda v: not v)


class AdversarialSlice(Record):
    rounds: dict[Id, AdversarialRound] = Field(default_factory=dict, exclude_if=lambda v: not v)
    points: dict[Id, AttackPoint] = Field(default_factory=dict, exclude_if=lambda v: not v)


class OpenRound(Record):
    op: Literal["open_round"] = "open_round"
    id: Id
    deliverable_id: Id
    level: Literal["LIGHT", "STANDARD"]
    evidence_perspective: EvidencePerspective = Field(
        default="currently_available", exclude_if=lambda v: v == "currently_available"
    )
    issue_key: Id | None = Field(default=None, exclude_if=lambda v: v is None)


class RecordAttack(Record):
    op: Literal["record_attack"] = "record_attack"
    id: Id
    round_id: Id
    issue: str = Field(min_length=1)
    attack: str = Field(min_length=1)
    basis_anchor: SourceAnchor | None = None
    _replaying: bool = PrivateAttr(default=False)

    def model_post_init(self, context):
        self._replaying = bool(context and context.get("ledger_replay"))


class RecordResponse(Record):
    op: Literal["record_response"] = "record_response"
    point_id: Id
    response: str = Field(min_length=1)


class RecordVerdict(Record):
    op: Literal["record_verdict"] = "record_verdict"
    point_id: Id
    verdict: Literal["SUSTAINED", "REJECTED", "UNDECIDED"]


class AdoptAttackPoint(Record):
    op: Literal["adopt_attack_point"] = "adopt_attack_point"
    point_id: Id
    proceeding_id: Id | None = None
    at: AwareDatetime


def _grounded(state, point):
    from ..intake import grounded
    return point.basis_anchor is not None and grounded(state, point.basis_anchor)


def _locked_brief(state, deliverable_id):
    intake = state.intake
    tasks = {t.id for t in intake.tasks.values() if t.created_from == deliverable_id}
    return max((b for b in intake.briefs.values() if b.task_id in tasks and b.status == "LOCKED"), key=lambda b: b.version, default=None)


def _facts(state, deliverable_id):
    brief = _locked_brief(state, deliverable_id)
    if brief is None:
        return []
    return [{**state.chronology[f.event_id].model_dump(mode="json", include={"summary", "date", "amount", "currency"}),
             "event_id": f.event_id, "anchor": f.anchor.model_dump(mode="json", exclude_none=True)}
            for f in brief.facts if f.event_id in state.chronology]


def _deliverable(state, key):
    draft = state.deliverables.get(key)
    return None if draft is None else draft.model_dump(
        mode="json", include={"deliverable_id", "doc_type", "audience", "body_artifact_ref", "evidence_ids"})


def _head(round_, kind):
    info = round_.model_dump(mode="json", include={"id", "number", "level"})
    info["evidence_perspective"] = round_.evidence_perspective
    if round_.issue_key:
        info["issue_key"] = round_.issue_key
    head = {"kind": kind, "round": info}
    if round_.evidence_perspective == "potentially_obtainable":
        # PRD §4.5: potentially_obtainable perspective relies on non-public / restricted case strategy
        # and MUST NEVER automatically send queries to public external search engines.
        head["external_search_forbidden"] = True
    return head


def _points(state, round_):
    return [p for p in state.adversarial.points.values() if p.round_id == round_.id and _grounded(state, p)]


def attack_content(state, round_):
    """The attacker sees the locked brief's facts and the draft, nothing of any earlier argument."""
    return {**_head(round_, "attack"), "facts": _facts(state, round_.deliverable_id), "deliverable": _deliverable(state, round_.deliverable_id)}


def defense_content(state, round_):
    """The defender answers the grounded points, without the attacker's own notes on them."""
    return {**_head(round_, "defense"), "facts": _facts(state, round_.deliverable_id), "deliverable": _deliverable(state, round_.deliverable_id),
            "attack_points": [p.model_dump(mode="json", include={"id", "issue", "attack", "basis_anchor"}) for p in _points(state, round_)]}


def judge_content(state, round_):
    """What the judge decides on, before party names and sides are relabelled. No draft: its text names the client."""
    return {**_head(round_, "judge"), "facts": _facts(state, round_.deliverable_id),
            "points": [p.model_dump(mode="json", include={"id", "issue", "attack", "basis_anchor", "response"}) for p in _points(state, round_)]}


def labels(state):
    """Party X for every party, ordered by a hash of the matter and the party: who is Party A does not depend on who the
    client is. Names recorded twice for one party share one label."""
    from ..positions import aliases

    canonical = aliases.canonical_map(state)
    groups = {}
    for party in state.parties.values():
        groups.setdefault(canonical.get(party.party_id, party.party_id), []).append(party)
    order = sorted(groups, key=lambda g: sha256(f"{state.matter_id}:{g}".encode()).hexdigest())
    label = {g: f"Party {chr(65 + i)}" if i < 26 else f"Party {i + 1}" for i, g in enumerate(order)}
    own = {label[g] for g, members in groups.items() if any(p.is_client for p in members)}
    other = set(label.values()) - own
    table = {name: label[g] for g, members in groups.items() for p in members for name in (p.name, *p.aliases) if name.strip()}
    table.update(dict.fromkeys(OWN_SIDE, next(iter(own)) if len(own) == 1 else "a party"))
    table.update(dict.fromkeys(OTHER_SIDE, next(iter(other)) if len(other) == 1 else "another party"))
    for (side, words), fallback in zip(ROLE_WORDS.items(), ("a party", "another party")):
        held = {label[g] for g, members in groups.items() if any(p.role.strip().casefold() in ROLES[side] for p in members)}
        table.update(dict.fromkeys(words, next(iter(held)) if len(held) == 1 else fallback))
    table.update(VERBS)
    roles = sorted({(label[g], members[0].role) for g, members in groups.items()})
    return table, [{"label": name, "role": role} for name, role in roles]


def blind(state, content):
    table, parties = labels(state)
    lookup = {k.casefold(): v for k, v in table.items()}
    pattern = re.compile("|".join(map(re.escape, sorted(table, key=len, reverse=True))), re.IGNORECASE) if table else None
    # A role word right before the same party's name ("申请人华晟精密") would read "Party AParty A".
    doubled = re.compile(rf"({'|'.join(re.escape(p['label']) for p in parties)})(?:\s*\1)+") if parties else None

    def walk(value, key=None):
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, str) and pattern is not None and key not in OPAQUE:
            value = pattern.sub(lambda m: lookup[m[0].casefold()], value)
            return doubled.sub(r"\1", value) if doubled else value
        return value

    return {**walk(content), "parties": parties}, table


def build(state, round_, kind):
    if kind == "judge":
        return blind(state, judge_content(state, round_))
    return (attack_content if kind == "attack" else defense_content)(state, round_), {}


def _record(state, round_, kind):
    content, table = build(state, round_, kind)
    round_.packets[kind] = Packet(id=f"{round_.id}:{kind}", kind=kind, content_digest=digest(content), relabel=table)


def _round(state, key):
    if key not in state.adversarial.rounds:
        raise LedgerInvariantError("Unknown adversarial round")
    return state.adversarial.rounds[key]


def _point(state, key, grounded=True):
    point = state.adversarial.points.get(key)
    if point is None:
        raise LedgerInvariantError("Unknown attack point")
    if grounded and not _grounded(state, point):
        raise LedgerInvariantError("LIT_ATTACK_UNGROUNDED")
    return point


def _round_keys(state, deliverable_id: str, issue_key: str | None = None) -> set[tuple[str, ...]]:
    """Return every canonical identity key for an adversarial round so neither renaming deliverable_id
    nor swapping/omitting issue_key on the same lineage/task can reset MAX_ROUNDS."""
    keys: set[tuple[str, ...]] = {("deliverable", deliverable_id)}
    if issue_key and issue_key.strip():
        keys.add(("issue", issue_key.strip().casefold()))
    for task in state.intake.tasks.values():
        if task.created_from == deliverable_id:
            keys.add(("task", task.id))
            if task.proceeding_id and task.deliverable_kind:
                keys.add(("proceeding_kind", task.proceeding_id, task.deliverable_kind.strip().casefold()))
    draft = state.deliverables.get(deliverable_id)
    if draft and draft.body_artifact_ref:
        lineage = draft.body_artifact_ref.partition(":v")[0].strip()
        if lineage:
            keys.add(("lineage", lineage))
    return keys


def open_round(state, op, ctx):
    rounds = state.adversarial.rounds
    if op.deliverable_id not in state.deliverables:
        raise LedgerInvariantError("Unknown deliverable")
    if op.id in rounds or op.id in state.adversarial.points:
        raise LedgerInvariantError("Adversarial round ID already exists")
    target_keys = _round_keys(state, op.deliverable_id, op.issue_key)
    same_perspective = [
        _round_keys(state, r.deliverable_id, r.issue_key)
        for r in rounds.values()
        if r.evidence_perspective == op.evidence_perspective
    ]
    held = max((sum(1 for rk in same_perspective if k in rk) for k in target_keys), default=0)
    if held >= MAX_ROUNDS:
        raise LedgerInvariantError("LIT_ADVERSARIAL_ROUND_LIMIT")
    rounds[op.id] = AdversarialRound(
        id=op.id,
        deliverable_id=op.deliverable_id,
        level=op.level,
        number=held + 1,
        evidence_perspective=op.evidence_perspective,
        issue_key=op.issue_key,
    )


def record_attack(state, op, ctx):
    from ..intake import grounded

    round_ = _round(state, op.round_id)
    if op.id in state.adversarial.points or op.id in state.adversarial.rounds:
        raise LedgerInvariantError("Attack point ID already exists")
    # A point without a record basis is kept for the lawyer but never shown to the defender or the judge.
    if op.basis_anchor is not None and (not grounded(state, op.basis_anchor)
                                       or (not op._replaying and unsubstantiated(state, op))):
        raise LedgerInvariantError("LIT_ATTACK_UNGROUNDED")
    state.adversarial.points[op.id] = AttackPoint(**op.model_dump(exclude={"op"}))
    round_.status = "ATTACKED"
    _record(state, round_, "attack")


def record_response(state, op, ctx):
    point = _point(state, op.point_id)
    round_ = _round(state, point.round_id)
    _record(state, round_, "defense")
    point.response = op.response
    round_.status = "DEFENDED"


def record_verdict(state, op, ctx):
    point = _point(state, op.point_id)
    round_ = _round(state, point.round_id)
    _record(state, round_, "judge")
    point.verdict = op.verdict
    round_.status = "JUDGED"


def adopt_attack_point(state, op, ctx):
    point = _point(state, op.point_id, grounded=False)
    round_ = _round(state, point.round_id)
    proceedings = {t.proceeding_id for t in state.intake.tasks.values()
                   if t.created_from == round_.deliverable_id and t.proceeding_id} or {None}
    if op.proceeding_id not in proceedings or not all(holds(state, ctx.identity, "decide_position", op.at, p) for p in proceedings):
        raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
    point.adopted_by, point.adopted_at = ctx.identity, op.at
    round_.status = "ADOPTED"


def _next_role(view, round_):
    """Only dispatch a role on the same current brief that supplies the packet facts."""
    from ..intake import _brief_stale

    brief = _locked_brief(view, round_.deliverable_id)
    if not brief or _brief_stale(view, brief) or round_.status in {"ADOPTED", "DISCARDED"}:
        return None
    points = _points(view, round_)
    if not points:
        return "attack"
    if any(not p.response for p in points):
        return "defense"
    if round_.level == "STANDARD" and any(not p.verdict for p in points):
        return "judge"
    return None


def adversarial_view(view, ctx, params):
    if ctx.packet is not None or ctx.agent_id != "main" or ctx.audience != Audience.INTERNAL_TEAM:
        raise LedgerInvariantError("LIT_PACKET_SCOPE")
    key = params.get("id")
    rounds = [r for r in view.adversarial.rounds.values() if key in (None, r.id, r.deliverable_id)]
    ids = {r.id for r in rounds}
    gaps = list(proof_gaps(view, rounds))
    return {**({"proof_gaps": gaps} if gaps else {}),
            "rounds": [{**r.model_dump(mode="json", exclude={"packets"}), "next_role": _next_role(view, r)} for r in rounds],
            "points": [p.model_dump(mode="json") for p in view.adversarial.points.values() if p.round_id in ids]}


def packet_view(view, ctx, params):
    packet = getattr(ctx, "packet", None)
    kind = packet.get("kind") if packet is not None else params.get("kind")
    if kind not in ("attack", "defense", "judge"):
        return None
    key = params.get("id")
    if packet is not None:
        if key not in (None, packet.get("id")):
            raise LedgerInvariantError("LIT_AUTHORITY_REQUIRED")
        key = packet.get("id")
    round_ = view.adversarial.rounds.get(key) if key else None
    if round_ is None:
        raise LedgerInvariantError("LIT_PACKET_SCOPE")
    content, _ = build(view, round_, kind)
    return {"packet": {**content, "content_digest": digest(content)}}


def adversarial_digests(state):
    slice_ = state.adversarial
    return {k: digest(v.model_dump(mode="json")) for records in (slice_.rounds, slice_.points) for k, v in records.items()}


def adversarial_settled(state, key):
    point = state.adversarial.points.get(key)
    return None if point is None else point.adopted_by is not None


def dual_material_view(view, ctx, params):
    """R078. Each element's support counted twice: on material that can be filed or produced, and on everything held
    internally. An element carried only by internal material is flagged before anyone pleads it."""
    from ...base import ExposureZone
    by_doc = {e.doc_id: e for e in view.evidence.values()}
    rows = []
    for finding in view.element_matrix:
        if params.get("id") not in (None, finding.claim_id):
            continue
        events = [view.chronology[k] for k in dict.fromkeys([*finding.supporting, *finding.fact_ids]) if k in view.chronology]
        usable = [e.event_id for e in events if any(
            (doc := by_doc.get(a.doc_id)) is not None and doc.zone <= ExposureZone.PRODUCED for a in e.anchors)]
        rows.append({"claim_id": finding.claim_id, "element_id": finding.element_id, "status": finding.status,
                     "internal_support": [e.event_id for e in events], "submittable_support": usable,
                     "flag": "SUPPORTED_INTERNALLY_ONLY" if events and not usable else "UNSUPPORTED" if not events else "SUBMITTABLE"})
    return {"elements": rows}


AREA = AreaSpec("adversarial", AdversarialSlice, (
    OpSpec(OpenRound, open_round, Authority.MODEL),
    OpSpec(RecordAttack, record_attack, Authority.MODEL),
    OpSpec(RecordResponse, record_response, Authority.MODEL),
    OpSpec(RecordVerdict, record_verdict, Authority.MODEL),
    OpSpec(AdoptAttackPoint, adopt_attack_point, Authority.HUMAN_ACT, "decide_position"),
), views={"adversarial": adversarial_view, "packet": packet_view, "dual_material": dual_material_view},
    digests=adversarial_digests, settled=adversarial_settled)
