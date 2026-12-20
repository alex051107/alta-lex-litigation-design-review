"""Work plans with a lawyer view and a client view (R038), hypotheses that go stale with their inputs (R041), and
budget and loop guards (R044, R085)."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import Field, PrivateAttr, model_validator

from ...base import AUDIENCE_CEILING, AreaSpec, Audience, Authority, ExposureZone, Id, LedgerInvariantError, OpSpec, Pins, Record, digest
from ..damages import Amount, Currency


class WorkPlan(Record):
    id: Id
    objective: str = Field(min_length=1)
    client_summary: str = ""
    strategy: str = ""
    fallback_options: list[str] = Field(default_factory=list)
    bottom_line: str = ""
    milestone_ids: list[Id] = Field(default_factory=list)


class PlanMilestone(Record):
    id: Id
    title: str = Field(min_length=1)
    due: date | None = None
    owner: str = ""
    effort_hours: Amount | None = None
    effort_max_hours: Amount | None = Field(default=None, exclude_if=lambda v: v is None)
    completed: bool = Field(default=False, exclude_if=lambda v: not v)
    hypothesis_ids: list[Id] = Field(default_factory=list)
    # Optional links are omitted on replay to preserve hashes of earlier revisions.
    depends_on: list[Id] = Field(default_factory=list, exclude_if=lambda v: not v)
    priority_after: list[Id] = Field(default_factory=list, exclude_if=lambda v: not v)
    wait_days: int = Field(default=0, ge=0, exclude_if=lambda v: not v)
    client_visible: bool = False
    zone: ExposureZone = ExposureZone.WORK_PRODUCT

    @model_validator(mode="after")
    def check_range(self):
        if self.effort_max_hours is not None and (self.effort_hours is None or self.effort_hours > self.effort_max_hours):
            raise ValueError("Provide the lower and upper effort estimates in order")
        return self


class Availability(Record):
    """Remaining free hours for this matter after other commitments. No outside case details."""
    id: Id
    owner: Id
    day: date
    available_hours: Amount = Field(le=24)


class UpsertAvailability(Record):
    op: Literal["upsert_availability"]
    item: Availability


class HypothesisTerms(Record):
    id: Id
    statement: str = Field(min_length=1)
    basis_ids: list[Id] = Field(min_length=1)


class PlanHypothesis(HypothesisTerms):
    pins: Pins


class BudgetGuard(Record):
    id: Id
    stage: Id
    cap: Amount
    spent: Amount = Decimal(0)
    currency: Currency


class LoopCounter(Record):
    id: Id
    count: int = Field(default=0, ge=0)
    max_loops: int = Field(ge=1)


class PlanningSlice(Record):
    availability: dict[Id, Availability] = Field(default_factory=dict, exclude_if=lambda v: not v)
    plans: dict[Id, WorkPlan] = Field(default_factory=dict, exclude_if=lambda v: not v)
    milestones: dict[Id, PlanMilestone] = Field(default_factory=dict, exclude_if=lambda v: not v)
    hypotheses: dict[Id, PlanHypothesis] = Field(default_factory=dict, exclude_if=lambda v: not v)
    budgets: dict[Id, BudgetGuard] = Field(default_factory=dict, exclude_if=lambda v: not v)
    loops: dict[Id, LoopCounter] = Field(default_factory=dict, exclude_if=lambda v: not v)


class UpsertPlan(Record):
    op: Literal["upsert_work_plan"]
    item: WorkPlan


class UpsertMilestone(Record):
    op: Literal["upsert_milestone"]
    item: PlanMilestone


class UpsertHypothesis(Record):
    op: Literal["upsert_hypothesis"]
    item: HypothesisTerms
    _changed_basis: bool = PrivateAttr(default=False)


class UpsertBudget(Record):
    op: Literal["upsert_budget_guard"]
    item: BudgetGuard


class CountLoop(Record):
    op: Literal["count_loop"]
    id: Id
    max_loops: int = Field(ge=1)


def _put(field):
    def reduce(state, op, ctx):
        getattr(state.planning, field)[op.item.id] = op.item.model_copy(deep=True)
    return reduce


def upsert_hypothesis(state, op, ctx):
    from ...ledger.registry import record_digests
    values = record_digests(state)
    if missing := [k for k in op.item.basis_ids if k not in values]:
        raise LedgerInvariantError("LIT_HYPOTHESIS_BASIS_REQUIRED: " + missing[0])
    records = {k: values[k] for k in op.item.basis_ids}
    prior = state.planning.hypotheses.get(op.item.id)
    op._changed_basis = prior is not None and (
        prior.statement != op.item.statement or prior.pins.records != records)
    state.planning.hypotheses[op.item.id] = PlanHypothesis(
        **op.item.model_dump(), pins=Pins(ledger_rev=state.rev, records=records))


def count_loop(state, op, ctx):
    """R085. One more pass of a task. The pass past the limit is refused, not recorded."""
    counter = state.planning.loops.get(op.id) or LoopCounter(id=op.id, max_loops=op.max_loops)
    if counter.count >= counter.max_loops:
        raise LedgerInvariantError("LIT_LOOP_LIMIT_REACHED")
    state.planning.loops[op.id] = counter.model_copy(update={"count": counter.count + 1})


def stale_hypotheses(state):
    from ...ledger.registry import authority_digest, evidence_digest, record_digests
    if not state.planning.hypotheses:
        return {}
    values = record_digests(state)
    changed = {}
    for h in state.planning.hypotheses.values():
        refs = [key for key, saved in h.pins.records.items() if values.get(key) != saved]
        if h.pins.evidence_set and h.pins.evidence_set != evidence_digest(state):
            refs.append("evidence_set")
        if h.pins.authority and h.pins.authority != authority_digest(state):
            refs.append("authority")
        if refs:
            changed[h.id] = refs
    return changed


def guards(planning):
    return ([{"code": "LIT_BUDGET_EXCEEDED", "ref": b.id, "cap": str(b.cap), "spent": str(b.spent), "currency": b.currency}
             for b in planning.budgets.values() if b.spent > b.cap]
            + [{"code": "LIT_LOOP_LIMIT_REACHED", "ref": c.id, "count": c.count, "max_loops": c.max_loops}
               for c in planning.loops.values() if c.count >= c.max_loops])


def set_availability(state, op, ctx):
    rows = state.planning.availability
    if any(r.id != op.item.id and r.owner == op.item.owner and r.day == op.item.day for r in rows.values()):
        raise LedgerInvariantError("LIT_DUPLICATE_AVAILABILITY")
    rows[op.item.id] = op.item.model_copy(deep=True)


def validate_plan_links(planning, batch):
    """A plan may name a milestone written later in the same atomic request."""
    edits = [op.item for op in batch if isinstance(op, (UpsertPlan, UpsertMilestone))]
    revised = {op.item.id for op in batch if isinstance(op, UpsertHypothesis) and op._changed_basis}
    if not edits and not revised:
        return
    for edit in edits:
        if isinstance(edit, WorkPlan):
            refs = edit.milestone_ids
        else:
            if set(edit.hypothesis_ids).difference(planning.hypotheses):
                raise LedgerInvariantError("LIT_PLAN_HYPOTHESIS_MISSING")
            refs = edit.depends_on + edit.priority_after
        if set(refs).difference(planning.milestones):
            raise LedgerInvariantError("LIT_PLAN_MILESTONE_MISSING")
    # Soft ordering expresses a preference, never a prerequisite for starting work.
    graph = {m.id: m.depends_on for m in planning.milestones.values()}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise LedgerInvariantError("LIT_PLAN_CYCLE") from exc
    # Check the final state: a single edit may also reopen a prerequisite of
    # an already completed filing. Unrelated historical gaps stay readable.
    changed = {edit.id for edit in edits if isinstance(edit, PlanMilestone)}
    for task in planning.milestones.values():
        if task.completed and revised.intersection(task.hypothesis_ids):
            raise LedgerInvariantError("LIT_PLAN_PREDECESSOR_OPEN")
        if task.completed and (task.id in changed or changed.intersection(task.depends_on)):
            if any(key not in planning.milestones or not planning.milestones[key].completed
                   for key in task.depends_on):
                raise LedgerInvariantError("LIT_PLAN_PREDECESSOR_OPEN")


@dataclass(frozen=True)
class PlanState:
    planning: PlanningSlice
    stale: dict[str, list[str]]
    invalid: dict[str, set[str]]
    waiting: dict[str, list[str]]
    ready: list[str]
    reopen: list[str]
    order: tuple[str, ...]


def _derive_plan_state(planning: PlanningSlice, stale: dict[str, list[str]]) -> PlanState:
    tasks = planning.milestones
    order = tuple(TopologicalSorter({key: sorted(tasks[key].depends_on) for key in sorted(tasks)}).static_order())
    invalid: dict[str, set[str]] = {}
    waiting: dict[str, list[str]] = {}
    ready: list[str] = []
    for key in order:
        m = tasks.get(key)
        if m is None:
            invalid[key] = set()
            continue
        causes = {h for h in m.hypothesis_ids if h not in planning.hypotheses or h in stale}
        blocked = [invalid[k] for k in m.depends_on if k in invalid]
        if causes or blocked:
            invalid[key] = causes.union(*blocked)
        elif not m.completed:
            needed = [k for k in m.depends_on if not tasks[k].completed]
            if needed:
                waiting[key] = needed
            else:
                ready.append(key)
    reopen = sorted(m.id for m in planning.milestones.values() if m.completed and m.id in invalid)
    if reopen:
        milestones = planning.milestones.copy()
        for key in reopen:
            milestones[key] = milestones[key].model_copy(update={"completed": False})
        planning = planning.model_copy(update={"milestones": milestones})
    return PlanState(planning, stale, invalid, waiting, sorted(ready), reopen, order)


def plan_state(state):
    """Flag missing historical links and propagate only along actual prerequisites."""
    if isinstance(state, PlanningSlice):
        return _derive_plan_state(state, {})
    return _derive_plan_state(state.planning, stale_hypotheses(state))


def latest_dates(planning, as_of, order):
    """Back-propagate cutoffs in one feasible order. No within-day sequencing is inferred."""
    tasks = planning.milestones
    due = {k:m.due for k,m in tasks.items() if not m.completed and m.due}
    # Reserve the downstream work before placing its predecessors. Do not
    # spend the same person's daily availability twice within a chain.
    free = {(r.owner, r.day):r.available_hours for r in planning.availability.values()}
    linked = {k for m in tasks.values() if not m.completed for k in m.depends_on}
    uncertain = set()
    for key in reversed(order):
        m = tasks.get(key)
        if not m or key not in due or (not m.depends_on and key not in linked):
            continue
        day = due[key]
        hours = m.effort_max_hours if m.effort_max_hours is not None else m.effort_hours
        if hours is None or not m.owner.strip():
            uncertain.add(key)
        else:
            while day >= as_of and hours > 0:
                slot = (m.owner, day)
                if slot not in free:
                    uncertain.add(key)
                    break
                used = min(free[slot], hours)
                free[slot] -= used
                hours -= used
                if hours:
                    if day == as_of:
                        break
                    day -= timedelta(days=1)
        cutoff = date.fromordinal(max(1, day.toordinal() - m.wait_days))
        for prev in m.depends_on:
            if prev in tasks and not tasks[prev].completed:
                due[prev] = min(cutoff, due.get(prev, date.max))
                if key in uncertain:
                    uncertain.add(prev)
    return due, uncertain


def _schedule_with_dates(current: PlanState, as_of: date):
    planning = current.planning
    dates, uncertain = latest_dates(planning, as_of, current.order)
    blocked = current.invalid.keys() | uncertain | current.waiting.keys()
    pending = [m for m in planning.milestones.values() if not m.completed]
    free = list(planning.availability.values())
    checks = []
    for owner, due in sorted({(m.owner, dates[m.id]) for m in pending if m.owner.strip() and m.id in dates}):
        tasks = [m for m in pending if m.owner == owner and m.id in dates and dates[m.id] <= due]
        days = [r for r in free if r.owner == owner and as_of <= r.day <= due]
        available = sum((r.available_hours for r in days), Decimal(0))
        missing = max(0, (due - as_of).days + 1) - len(days)
        low = sum((m.effort_hours for m in tasks if m.effort_hours is not None), Decimal(0))
        high = sum((m.effort_max_hours if m.effort_max_hours is not None else m.effort_hours
                    for m in tasks if m.effort_hours is not None), Decimal(0))
        if due < as_of:
            status = "OVERDUE"
        elif missing:
            status = "UNKNOWN"
        elif low > available:
            status = "INSUFFICIENT"
        elif any(m.effort_hours is None or m.id in blocked for m in tasks):
            status = "UNKNOWN"
        elif high > available:
            status = "AT_RISK"
        else:
            status = "WITHIN_CAPACITY"
        checks.append(dict(owner=owner, due=due.isoformat(), tasks=[m.id for m in tasks], status=status,
                           missing_days=missing, available_hours=None if missing else str(available),
                           shortfall_hours=None if missing else str(max(Decimal(0), low - available)),
                           options=[] if status in ("WITHIN_CAPACITY", "UNKNOWN") else
                           ["REASSIGN", "NARROW_SCOPE", "SEEK_EXTENSION", "PROTECTIVE_ACTION"]))
    return dates, checks


def schedule(current, as_of):
    """Compare demand due by each cutoff to the same owner's cumulative free time once."""
    if isinstance(current, PlanState):
        return _schedule_with_dates(current, as_of)
    state_view = _derive_plan_state(current, {}) if isinstance(current, PlanningSlice) else plan_state(current)
    return _schedule_with_dates(state_view, as_of)[1]


def capacity_checks(state, as_of):
    if not state.planning.milestones:
        return []
    return _schedule_with_dates(plan_state(state), as_of)[1]


def plan_check_packet(state, ctx, params):
    """The reviewer checks one plan for omissions without the planner's reasoning."""
    packet = ctx.packet
    if not packet or packet.get("kind") != "plan_check":
        return None
    plan = state.planning.plans.get(packet.get("id"))
    if (ctx.agent_id != "review" or ctx.audience != Audience.INTERNAL_TEAM or not plan
            or params.get("id") not in (None, plan.id) or not plan.milestone_ids
            or packet.get("draft_run_id") or packet.get("deliverable_id")):
        raise LedgerInvariantError("LIT_PACKET_SCOPE")
    steps = []
    assigned = set(plan.milestone_ids)
    invalid = plan_state(state).invalid
    for key in plan.milestone_ids:
        step = state.planning.milestones.get(key)
        if not step or step.zone >= ExposureZone.PRIVILEGED:
            raise LedgerInvariantError("LIT_PACKET_SCOPE")
        steps.append({
            "id": key, "title": step.title, "due": step.due.isoformat() if step.due else None,
            "assigned": bool(step.owner.strip()), "completed": step.completed and key not in invalid,
            "status": "STALE" if key in invalid else "CURRENT",
            "estimated": step.effort_hours is not None, "wait_days": step.wait_days,
            "depends_on": [k for k in step.depends_on if k in assigned],
            "external_dependencies": len(set(step.depends_on) - assigned),
        })
    return {"packet": {"kind": "plan_check", "id": plan.id, "objective": plan.objective, "milestones": steps}}


def view_planning(state, ctx, params):
    planning = state.planning
    if ctx.audience != Audience.INTERNAL_TEAM:
        return {"audience": ctx.audience.value,
                "plans": [p.model_dump(mode="json", include={"id", "objective", "client_summary", "milestone_ids"})
                          for p in planning.plans.values()],
                "milestones": [m.model_dump(mode="json", include={"id", "title", "due"}) for m in planning.milestones.values()]}
    current = plan_state(state)
    planning, stale, invalid = current.planning, current.stale, current.invalid
    dates, checks = _schedule_with_dates(current, ctx.as_of)
    affected = {h: [] for h in stale}
    for key in sorted(invalid):
        for cause in invalid[key]:
            if cause in stale:
                affected[cause].append(key)
    hours = sum((m.effort_hours for m in planning.milestones.values() if m.effort_hours is not None), Decimal(0))
    return {"audience": "internal_team", "plans": [p.model_dump(mode="json") for p in planning.plans.values()],
            "milestones": [{**m.model_dump(mode="json"),
                            "status": "STALE" if m.id in invalid else "CURRENT"}
                           for m in planning.milestones.values()],
            "hypotheses": [{**h.model_dump(mode="json", exclude={"pins"}), "status": "STALE" if h.id in stale else "CURRENT",
                            "changed": stale.get(h.id, []), "affected_milestones": affected.get(h.id, [])}
                           for h in planning.hypotheses.values()],
            "ready": current.ready, "waiting": current.waiting, "reopen": current.reopen,
            "missing_milestones": sorted({k for p in planning.plans.values() for k in p.milestone_ids
                                          if k not in planning.milestones}),
            "effective_due": {k: day.isoformat() for k, day in dates.items()},
            "schedule": checks,
            "unscheduled": [m.id for m in planning.milestones.values() if not m.completed and (not m.owner.strip() or m.id not in dates)],
            "missing_estimates": [m.id for m in planning.milestones.values() if not m.completed and m.effort_hours is None],
            "effort_hours": str(hours), "budgets": [b.model_dump(mode="json") for b in planning.budgets.values()],
            "loops": [c.model_dump(mode="json") for c in planning.loops.values()], "guards": guards(planning)}


def project(value, audience):
    """The client sees the objective, its own summary and the milestones cleared for it. Strategy, fallbacks, the
    bottom line, hypotheses, effort and budgets stay with the lawyers."""
    if audience == Audience.INTERNAL_TEAM:
        return value.model_copy(deep=True)
    if audience != Audience.CLIENT:
        return PlanningSlice()
    ceiling = AUDIENCE_CEILING[audience]
    shown = {k: m.model_copy(update={"owner": "", "effort_hours": None, "effort_max_hours": None, "completed": False, "hypothesis_ids": [],
                                    "depends_on": [], "priority_after": [], "wait_days": 0})
             for k, m in value.milestones.items() if m.client_visible and m.zone <= ceiling}
    return PlanningSlice(
        plans={k: WorkPlan(id=p.id, objective=p.objective, client_summary=p.client_summary,
                           milestone_ids=[m for m in p.milestone_ids if m in shown]) for k, p in value.plans.items()},
        milestones=shown)


def digests(state):
    return {k: digest(v.model_dump(mode="json")) for field in PlanningSlice.model_fields
            for k, v in getattr(state.planning, field).items()}


AREA = AreaSpec("planning", PlanningSlice, (
    OpSpec(UpsertAvailability, set_availability, Authority.MODEL),
    OpSpec(UpsertPlan, _put("plans"), Authority.MODEL),
    OpSpec(UpsertMilestone, _put("milestones"), Authority.MODEL),
    OpSpec(UpsertHypothesis, upsert_hypothesis, Authority.MODEL),
    OpSpec(UpsertBudget, _put("budgets"), Authority.MODEL),
    OpSpec(CountLoop, count_loop, Authority.MODEL),
), views={"planning": view_planning, "packet": plan_check_packet}, project=project, digests=digests)
