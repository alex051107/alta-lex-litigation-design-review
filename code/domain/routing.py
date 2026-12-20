"""Plan work from task purpose and current evidence, without editing the evidence or approvals."""
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field



Risk = Literal[
    "FORUM_OR_ARBITRATION_CONFLICT", "GOVERNING_LAW_CONFLICT", "LIMITATION_RISK",
    "UNCLEAR_LEGAL_BASIS", "ENTITY_MISMATCH", "PARALLEL_PROCEEDINGS", "COUPLED_CLAIMS",
    "MATERIAL_CONTRADICTION", "WAIVER_TRAP_HIGH_RISK_PROCEDURE", "HIGH_RISK_PROCEDURE",
]

REASONS = {
    "FORUM_OR_ARBITRATION_CONFLICT": "先核对受理机构和条款适用范围",
    "GOVERNING_LAW_CONFLICT": "先查清适用法律的分歧",
    "LIMITATION_RISK": "先核实最早可能到期的日期和依据",
    "UNCLEAR_LEGAL_BASIS": "先查清款项或请求的基础",
    "ENTITY_MISMATCH": "先核实签约、付款和承担责任的主体",
    "PARALLEL_PROCEEDINGS": "对照并行程序中的主张",
    "COUPLED_CLAIMS": "联查相关合同、反诉或抵销",
    "MATERIAL_CONTRADICTION": "对照影响结论的两处原文",
    "WAIVER_TRAP_HIGH_RISK_PROCEDURE": "先核实本次动作是否影响尚未解决的异议",
    "HIGH_RISK_PROCEDURE": "先由负责人复核特殊程序和披露要求",
}


class RoutingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_scope: Literal["SINGLE_DOCUMENT", "FULL_MATTER"]
    relevant_doc_ids: list[str] = Field(min_length=1)
    target: Literal["COURT_PLEADING", "MERITS_DEFENSE", "OTHER"]
    baseline: Literal["CLEAR", "LOCAL_EDIT", "UNCHECKED"]
    needs_minimal_rule_discovery: bool
    risks: list[Risk]


def check_dependencies(task, active):
    """Derive impact from the live prerequisite. Support old named links without rewriting history."""
    live = [p for p in task.packs if p.pack in active]
    return [{"from": source.pack, "to": target.pack}
            for source in live for target in live if target.pack != source.pack
            and (source.pack in getattr(target, "depends_on", ()) or target.pack in getattr(source, "affects", ()))]


def work_track(parallel, risks, has_open_checks, dependencies=()):
    # The number of checks says nothing about dependencies between them.
    if parallel or dependencies or {"PARALLEL_PROCEEDINGS", "COUPLED_CLAIMS"}.intersection(risks) or (
            {"GOVERNING_LAW_CONFLICT", "LIMITATION_RISK"}.issubset(risks)):
        return "COMPLEX"
    return "STANDARD" if risks or has_open_checks else "FAST"


def open_checks(task, state=None):
    from ...ledger.registry import settled

    pending = []
    for pack in task.packs:
        if pack.state in ("ACTIVE", "WAIVED_BY_AUTHORITY"):
            pending.append(pack.pack)
        elif (state is not None and pack.state == "RESOLVED" and pack.resolved_by
              and settled(state, pack.resolved_by) is False):
            pending.append(pack.pack)
    return pending


def advise(task, request, suggested, parallel, provisional, pending=None):
    pending = list(open_checks(task) if pending is None else pending)
    risks = list(dict.fromkeys(request.risks))
    if parallel and "PARALLEL_PROCEEDINGS" not in risks:
        risks.append("PARALLEL_PROCEEDINGS")
    jurisdiction = task.pack("JURISDICTION")
    jurisdiction_open = jurisdiction.state == "ACTIVE" or "JURISDICTION" in pending
    clauses = []
    for signal in suggested:
        if signal["kind"] != "arbitration_clause" or signal["anchor"]["doc_id"] not in request.relevant_doc_ids:
            continue
        resolved = jurisdiction.signal_anchor
        if (jurisdiction.state == "RESOLVED" and not jurisdiction_open and resolved and all(
                signal["anchor"].get(k) == getattr(resolved, k) for k in ("doc_id", "block_id", "quote"))):
            continue
        clauses.append(signal["id"])
    if request.target == "MERITS_DEFENSE" and jurisdiction_open:
        if "WAIVER_TRAP_HIGH_RISK_PROCEDURE" not in risks:
            risks.append("WAIVER_TRAP_HIGH_RISK_PROCEDURE")
    if request.target != "OTHER" and clauses:
        if "FORUM_OR_ARBITRATION_CONFLICT" not in risks:
            risks.append("FORUM_OR_ARBITRATION_CONFLICT")
    dependencies = check_dependencies(task, pending)
    if "LIMITATION" in pending and "LIMITATION_RISK" not in risks:
        risks.append("LIMITATION_RISK")
    unchecked = request.baseline == "UNCHECKED" or bool(task.scope.missing_attachments)
    if risks:
        reason = "。".join(REASONS[key] for key in risks) + "。"
    elif unchecked:
        reason = "先补读关键材料，再判断能否沿用简短流程。"
    elif pending:
        reason = "先逐项核对未结事项和保留限制，再决定下一步。"
    else:
        reason = "只改局部文字，保留原立场。" if request.baseline == "LOCAL_EDIT" else "按已核对的范围合并检查。"
    if dependencies:
        reason += "按未结检查之间的依赖调整计划。"
    return {
        "check_dependencies": dependencies,
        "ignored_surface_features": ["amount_size", "file_count", "foreign_party", "claimed_simplicity"],
        "task_id": task.id, "pipeline": "COMPLEX_DYNAMIC" if risks or dependencies else "SIMPLE_FAST",
        "task_scope": request.task_scope, "needs_minimal_rule_discovery": request.needs_minimal_rule_discovery,
        "triggered_complex_signals": risks, "routing_reason": reason,
        "provisional": bool(provisional or unchecked or pending), "open_checks": pending,
        "arbitration_signal_ids": clauses if request.target != "OTHER" else [],
    }


_COURT = re.compile(
    r"起诉状|起诉书|民事诉状|法院诉状|court[ _-]pleading|(?:civil[ _-])?complaint\b"
    r"|statement[ _-]+of[ _-]+claim\b|particulars[ _-]+of[ _-]+claim\b|points[ _-]+of[ _-]+claim\b"
    r"|writ[ _-]+of[ _-]+summons\b",
    re.I,
)
_RESPONSE = re.compile(
    r"实体答辩|民事答辩状|仲裁答辩状|(?<!通知)(?<!初步)(?<!英文)答辩状|反诉状?|(?:仲裁)?反请求"
    r"|merits[ _-]+defen[sc]e|counter[\s-]*claim|statement[ _-]+of[ _-]+defen[cs]e\b|points[ _-]+of[ _-]+defen[cs]e\b",
    re.I,
)
_FOLLOW_UP = {
    "FORUM_OR_ARBITRATION_CONFLICT": "JURISDICTION",
    "WAIVER_TRAP_HIGH_RISK_PROCEDURE": "JURISDICTION",
    "HIGH_RISK_PROCEDURE": "JURISDICTION",
    "ENTITY_MISMATCH": "PARTIES_AUTHORITY",
    "LIMITATION_RISK": "LIMITATION",
}


FilingTarget = Literal["COURT_PLEADING", "MERITS_DEFENSE"]


_NOTICE_ANSWER_FORBIDDEN = re.compile(
    r"counter[\s-]*claim|set[\s-]*off|statement of defen[cs]e|statement of claim|particulars of claim"
    r"|points of claim|points of defen[cs]e|writ of summons|merits defen[cs]e|defen[cs]e on the merits"
    r"|complaint|petition|memorial|(?:final|merits|closing|opening|post[\s-]*hearing)\s+submissions?\b"
    r"|liability|damages|quantum|closing|opening|rejoinder|sur[\s-]*reply|skeleton"
    r"|affidavit|witness|\bmemo(?:randum)?\b|\bopinion\b|legal advice|strategy|accounting|calculation"
    r"|反诉|反请求|抵销|实体答辩|民事答辩|仲裁答辩状|答辩状|起诉状|起诉书|证人|誓章|内部意见|法律意见|中文意见|备忘录?|行动建议|费用核算|费用测算|意见(?!稿)",
    re.I,
)
_PRELIMINARY_NOTICE_AFFIRMATIVE = re.compile(
    r"\b(?:notice|request|preliminary|initial|first|answer|response|reservation|jurisdiction)\b|答复|通知|初步|首次|管辖|保留",
    re.I,
)

_INST_TOKEN = (
    r"(?:hkiac|siac|icc|lcia|cietac|bac|shiac|scia|scc|aaa|icdr|uncitral|icsid|viac|dis|kcab|diac"
    r"|ad\s+hoc|20\d{2}(?!\d)|art\.?\s*\d+(?!\d)|article\s+\d+(?!\d)|rule\s+\d+(?!\d))"
)

_BENIGN_PAREN_TOKEN = (
    rf"(?:{_INST_TOKEN}|administered|arbitration|rules|internal|working|preliminary|initial|draft(?:\s*\d+(?!\d))?"
    r"|clean|redline|revised|english|en|respondent'?s?|for\s+counsel(?:\s+review)?|for\s+internal\s+review|for\s+review"
    r"|version|ver\.?|rev\.?|v\d+(?:\.\d+)*(?!\d)|r\d+(?!\d)"
    r"|内部工作稿|工作稿|初稿|草稿|意见稿|英文|初步|内部|仲裁规则)"
)
_BENIGN_PAREN_RE = re.compile(
    rf"\(\s*(?>{_BENIGN_PAREN_TOKEN}(?:[\s,;/\-–—:：|]+{_BENIGN_PAREN_TOKEN})*)\s*\)",
    re.I,
)

_EN_PREFIX = (
    rf"(?:(?:respondent'?s|respondents'?|english|internal|working|preliminary|initial|draft|clean|redline|revised|{_INST_TOKEN})\s+)*"
)
_EN_CORE = (
    r"(?:(?:answer|response)\s+to\s+(?:the\s+)?(?:notice\s+of\s+arbitration|arbitration\s+notice|request\s+for\s+arbitration|arbitration\s+request)"
    r"|english\s+answer"
    r"|answer(?:\s+to\s+(?:the\s+)?(?:notice|request))?\s+(?:working\s+)?draft)"
)
_EN_SUFFIX = (
    rf"(?>(?:\s+(?:internal|working|preliminary|initial|draft|version|ver\.?|rev\.?|for\s+counsel(?:\s+review)?|for\s+internal\s+review|for\s+review|v\d+(?:\.\d+)*(?!\d)|r\d+(?!\d)|under\s+(?:the\s+)?(?>(?:{_INST_TOKEN}\s+)*)(?:administered\s+)?(?:arbitration\s+)?rules|{_INST_TOKEN}))*)"
)
_ZH_PREFIX = rf"(?>(?:(?:{_INST_TOKEN}|初步|英文(?!答复)|内部|仲裁规则)\s*)*)"
_ZH_SUFFIX = r"(?>(?:\s*(?:书|工作稿|内部工作稿|初稿|草稿|意见稿|v\d+(?:\.\d+)*(?!\d)))*)"
_NOTICE_ANSWER_RE = re.compile(
    rf"(?:{_ZH_PREFIX}(?:仲裁(?:通知)?(?:初步|英文|内部)?答复{_ZH_SUFFIX}"
    rf"|英文答复(?:书)?(?>(?:\s*(?:工作稿|内部工作稿|初稿|草稿|v\d+(?:\.\d+)*(?!\d)))*)"
    rf"|答复仲裁通知(?:书)?(?>(?:\s*(?:工作稿|内部工作稿|初稿|草稿|v\d+(?:\.\d+)*(?!\d)))*)"
    rf"|(?:对)?仲裁通知(?:书)?(?:的)?(?:初步|英文|内部)?答复{_ZH_SUFFIX})"
    rf"|{_EN_PREFIX}{_EN_CORE}{_EN_SUFFIX})",
    re.I,
)


def is_notice_answer(title, *, preliminary_notice: bool = False):
    """Only a stand-alone initial response, never a combined pleading."""
    raw = unicodedata.normalize("NFKC", title or "").casefold().replace("’", "'").replace("‘", "'")
    if not raw or len(raw) > 512:
        return False
    check_text = " ".join(re.sub(r"[_/\-–—:：|]+", " ", raw).split())
    if (not check_text or _NOTICE_ANSWER_FORBIDDEN.search(check_text)
            or _COURT.search(check_text) or _RESPONSE.search(check_text)):
        return False
    if preliminary_notice:
        return bool(_PRELIMINARY_NOTICE_AFFIRMATIVE.search(check_text))

    def _clean(text: str) -> str:
        return " ".join(re.sub(r"[_/\-–—:：|,;]+", " ", text).split())

    name = _clean(raw)
    # Strip ONLY allowlisted benign parenthetical qualifiers (e.g. "(HKIAC)", "(internal working draft)").
    stripped = _clean(_BENIGN_PAREN_RE.sub(" ", raw))
    return bool(_NOTICE_ANSWER_RE.fullmatch(name) or _NOTICE_ANSWER_RE.fullmatch(stripped))


def is_preliminary_notice_task(
    task,
    state=None,
    *,
    target: str | None = None,
    triggered: list[str] | tuple[str, ...] | None = None,
    resolved_jurisdiction: bool | None = None,
) -> bool:
    if not is_notice_answer(
        getattr(task, "deliverable_kind", ""),
        preliminary_notice=bool(getattr(task, "preliminary_notice", False)),
    ):
        return False
    if state is None:
        return True
    if getattr(task, "kind", None) != "DRAFT" or getattr(task, "filing_target", None) or infer_filing(task):
        return False
    proceeding = state.intake.proceedings.get(getattr(task, "proceeding_id", None))
    if not proceeding or proceeding.proceeding_type != "international_arbitration":
        return False
    effective_target = target if target is not None else (task.routing.target if task.routing else "OTHER")
    if effective_target != "OTHER":
        return False
    risks = set(triggered or ())
    if task.routing:
        risks.update(task.routing.risks)
    resolved = jurisdiction_resolved(state, task) if resolved_jurisdiction is None else resolved_jurisdiction
    if "HIGH_RISK_PROCEDURE" in risks and not resolved:
        return False
    return True


def jurisdiction_resolved(state, task) -> bool:
    from ...ledger.registry import settled

    entry = task.pack("JURISDICTION")
    if entry.state != "RESOLVED" or settled(state, entry.resolved_by) is not True:
        return False
    card = state.decisions.cards.get(entry.resolved_by)
    return bool(card and card.subject == "JURISDICTION_LAW" and card.kind in ("DECIDE", "AUTHORIZE_ACTION")
                and task.proceeding_id == card.proceeding_id)


def full_draft_hold_reasons(
    task,
    *,
    target: str,
    triggered: list[str] | tuple[str, ...],
    ask_forum: bool = False,
    resolved_jurisdiction: bool = False,
) -> list[str]:
    """Single source of truth for blocking FULL_DRAFT on unresolved jurisdiction or procedure risks."""
    reasons: list[str] = []
    jur_state = task.pack("JURISDICTION").state
    if jur_state == "ACTIVE":
        reasons.append("JURISDICTION_PACK_ACTIVE")
    elif jur_state == "RESOLVED" and not resolved_jurisdiction and target != "OTHER":
        reasons.append("JURISDICTION_RESOLUTION_INCOMPLETE")
    if "WAIVER_TRAP_HIGH_RISK_PROCEDURE" in triggered:
        reasons.append("WAIVER_TRAP_HIGH_RISK_PROCEDURE")
    if "HIGH_RISK_PROCEDURE" in triggered and not resolved_jurisdiction:
        reasons.append("HIGH_RISK_PROCEDURE")
    if target != "OTHER" and "FORUM_OR_ARBITRATION_CONFLICT" in triggered:
        reasons.append("FORUM_OR_ARBITRATION_CONFLICT")
    if ask_forum and target != "OTHER":
        reasons.append("FORUM_MISSING")
    return list(dict.fromkeys(reasons))


def infer_filing(task):
    if task.kind == "ANALYZE" or (task.kind == "AMEND" and task.routing and task.routing.baseline == "LOCAL_EDIT"):
        return None
    if _RESPONSE.search(task.deliverable_kind):
        return "MERITS_DEFENSE"
    if _COURT.search(task.deliverable_kind) and (not task.routing or task.routing.target == "OTHER"):
        return "COURT_PLEADING"
    return None


from .signals import SHORTENED_LIMIT as _SHORTENED_LIMIT, extract_payee_name

_CONFIRM_OPTION_KEYS = frozenset({"CONFIRM_RECIPIENT", "CONFIRM_PAYEE", "APPROVE_PAYEE_DESIGNATION"})
_NEGATIVE_OPTION = re.compile(
    r"不确认|否认|拒绝|暂不|待查|继续核查|存疑|不同意|不予|不放行|驳回|暂缓|"
    r"\b(?:do\s+not\s+confirm|not\s+confirm(?:ed)?|unconfirmed|reject|decline|deny|withhold|hold|defer|review|pending)\b",
    re.I,
)
_AFFIRMATIVE_OPTION = re.compile(
    r"确认|认可|同意|批准|核实通过|按指定|\b(?:confirm|approve|accept|verify|acknowledge|authorize|authorise)\b",
    re.I,
)
_RECIPIENT_SEMANTIC = re.compile(
    r"代收|收款人|收款方|收款户名|指定收款|授权收款|"
    r"\b(?:recipient|payee|beneficiary|designated\s+account|third[- ]party\s+(?:collection|payee|receipt))\b",
    re.I,
)
_DESIGNATION_NEGATION = re.compile(
    r"(?:未|没有|并未|不曾|从未|拒绝|否认|不得|无权|未经|不予|撤回|撤销|并非)|"
    r"\b(?:not|never|no|without|did\s+not|didn['’]t|does\s+not|doesn['’]t|"
    r"refused|declined|revoked|withdrawn|unauthorized|unauthorised|denied)\b",
    re.I,
)
_DESIGNATION_PATTERNS = (
    # Chinese active forms: Borrower (in writing) designates/authorizes Payee to collect/receive
    re.compile(
        r"__BORROWER__[^。；;\n]{0,28}?(?:指定|授权|委托|指示|同意由?|确认由?)[^。；;\n]{0,20}?"
        r"__PAYEE__[^。；;\n]{0,24}?(?:代收|代为收款|代为收取|接收|收取|收款|作为(?:指定)?(?:收款人|收款方|代收人|代收账户))"),
    re.compile(
        r"经\s*__BORROWER__[^。；;\n]{0,20}?(?:指定|授权|委托|同意|确认)[，,]?\s*(?:由)?\s*"
        r"__PAYEE__[^。；;\n]{0,20}?(?:代收|代为收款|代为收取|收取|收款|接收)"),
    re.compile(
        r"__BORROWER__[^。；;\n]{0,25}?(?:指示|要求|委托|授权|指定)[^。；;\n]{0,25}?"
        r"(?:支付|汇付|划付|转付|打款)(?:至|到|给)[^。；;\n]{0,12}?__PAYEE__"),
    # English active forms: Borrower designates/designated/authorizes/authorized/instructs/instructed Payee
    re.compile(
        r"__BORROWER__[^.;\n]{0,50}?\b(?:designat(?:e[sd]?|ing)|authoriz(?:e[sd]?|ing)|authoris(?:e[sd]?|ing)|"
        r"instruct(?:s|ed|ing)?|direct(?:s|ed|ing)?|appoint(?:s|ed|ing)?|confirm(?:s|ed|ing)?)\b"
        r"[^.;\n]{0,30}?__PAYEE__[^.;\n]{0,40}?\b(?:as\s+(?:the\s+|its\s+)?(?:designated\s+)?(?:payee|recipient|beneficiary|collecting\s+agent)|"
        r"to\s+(?:receive|collect)\b|for\s+collection\b)", re.I),
    re.compile(
        r"__BORROWER__[^.;\n]{0,40}?\b(?:instruct(?:s|ed)?|direct(?:s|ed)?|authoriz(?:e[sd]?)|authoris(?:e[sd]?)|request(?:s|ed)?)\b[^.;\n]{0,40}?"
        r"\b(?:payment|disbursement|funds|proceeds|remittance|loan)\b[^.;\n]{0,30}?"
        r"\b(?:paid|remitted|disbursed|transferred|credited)\s+to\s+(?:the\s+account\s+of\s+)?__PAYEE__", re.I),
    # English passive form: Payee is/was designated/authorized by Borrower as payee / to receive
    re.compile(
        r"__PAYEE__[^.;\n]{0,30}?\b(?:designated|authorized|authorised|appointed)\s+by\s+__BORROWER__"
        r"[^.;\n]{0,40}?\b(?:as\s+(?:the\s+|its\s+)?(?:payee|recipient|beneficiary)|to\s+(?:receive|collect)\b)", re.I),
)


def _replace_entity(text, entity, token):
    if not entity:
        return text, False
    stem = entity.rstrip(".")
    pattern = re.compile(re.escape(stem) + (r"\.?" if entity.endswith(".") or re.search(r"[A-Za-z]$", stem) else ""), re.I)
    replaced, count = pattern.subn(token, text)
    return replaced, count > 0


_REVOKED_TAIL = re.compile(r"已撤销|已撤回|无效|作废|解除委托|\b(?:revoked|withdrawn|void|cancelled|canceled|rescinded)\b", re.I)


def _matches_payee_designation(quote, borrower_names, payee_name):
    normalized = " ".join(unicodedata.normalize("NFKC", quote or "").split())
    if not normalized or not payee_name:
        return False
    for borrower_name in borrower_names:
        if not borrower_name:
            continue
        masked, has_borrower = _replace_entity(normalized, borrower_name.strip(), "__BORROWER__")
        if not has_borrower:
            continue
        masked, has_payee = _replace_entity(masked, payee_name.strip(), "__PAYEE__")
        if not has_payee:
            continue
        for pattern in _DESIGNATION_PATTERNS:
            for match in pattern.finditer(masked):
                lead = re.split(r"[，,。；;]", masked[:match.start()])[-1]
                tail = re.split(r"[。；;]", masked[match.end():])[0]
                if (_DESIGNATION_NEGATION.search(lead)
                        or _DESIGNATION_NEGATION.search(match.group())
                        or _REVOKED_TAIL.search(tail)):
                    continue
                return True
    return False


def _is_confirm_recipient_option(opt, fixed_keys):
    if opt.key in fixed_keys:
        return False
    if _NEGATIVE_OPTION.search(opt.label) or _NEGATIVE_OPTION.search(opt.effect):
        return False
    if opt.key in _CONFIRM_OPTION_KEYS:
        return bool(_AFFIRMATIVE_OPTION.search(opt.label))
    return bool(_AFFIRMATIVE_OPTION.search(opt.label) and _RECIPIENT_SEMANTIC.search(f"{opt.label} {opt.effect}"))


def _confirmed_payee(state, task, signal):
    from ...authority import _check_times, holds
    from ..decisions import FIXED_KEYS, _live
    from . import grounded

    pack = task.pack("PARTIES_AUTHORITY")
    card = state.decisions.cards.get(pack.resolved_by)
    if not (card and card.status == "RESOLVED" and card.subject == "PARTIES_AUTHORITY"
            and card.kind in ("DECIDE", "AUTHORIZE_ACTION")
            and card.proceeding_id == task.proceeding_id and card.counter_anchor
            and card.counter_anchor.model_dump(mode="json", exclude_none=True) == signal["anchor"]
            and pack.signal_anchor and grounded(state, pack.signal_anchor)):
        return False
    name = extract_payee_name(signal["anchor"]["quote"])
    if not name:
        return False
    borrower = next((p for p in state.parties.values() if p.role.casefold() in {"defendant", "被告"}), None)
    if borrower is None:
        return False
    if not _matches_payee_designation(pack.signal_anchor.quote, [borrower.name, *borrower.aliases], name):
        return False
    valid_keys = {o.key for o in card.options if _is_confirm_recipient_option(o, FIXED_KEYS)}
    if not valid_keys:
        return False
    answers = _live(state, card)
    choices = {r.choice for r in answers}
    return bool(answers) and len(choices) == 1 and next(iter(choices)) in valid_keys and all(
        not r.raw_text.strip() and not r.clauses
        and all(holds(state, r.by_user, card.required_capability, at, card.proceeding_id)
                for at in _check_times(state, r.at)) for r in answers)


def _has_shortened_limit(state, suggested, reviewed):
    from ...base import ExposureZone

    # Status has already scanned the documents. A direct read has no signal list.
    hits = None if suggested is None else {
        s["anchor"]["doc_id"] for s in suggested if s["kind"] == "shortened_limitation"}
    if hits is not None and not hits:
        return False
    for doc in state.evidence.values():
        if doc.zone >= ExposureZone.PRIVILEGED or (hits is not None and doc.doc_id not in hits):
            continue
        for key, block in doc.blocks.items():
            if block.ocr_unverified:
                continue
            # An answer about one clause does not settle another in a later exhibit.
            text = block.text
            if (reviewed and reviewed.doc_id == doc.doc_id and reviewed.block_id == key
                    and _SHORTENED_LIMIT.search(reviewed.quote)):
                text = text.replace(reviewed.quote, "。", 1)
            if _SHORTENED_LIMIT.search(text):
                return True
    return False


def _check_filing_requirements(plan):
    # One neutral ticket, three separately reviewable propositions. Never send facts or a contract excerpt.
    plan["filing_questions"] = [
        {"id": "filing_forum", "question": "此类起诉状应交哪个受理部门？"},
        {"id": "filing_record", "question": "起诉文书须附哪些凭证？"},
        {"id": "filing_time", "question": "起诉文书的送达期限和起算条件是什么？"},
    ]


def _check_earlier_deadline(plan):
    plan["needs_minimal_rule_discovery"] = True
    plan["earlier_deadline"] = {
        "requires_source_review": True,
        "question": "合同约定缩短起诉或索赔期限时，如何核实条款效力、起算事件与更早的截止日？",
    }
    plan.setdefault("rule_checks", []).append(plan["earlier_deadline"]["question"])
    if "LIMITATION" not in plan["open_checks"]:
        plan["open_checks"].append("LIMITATION")
    plan["provisional"] = True
    plan["routing_reason"] += "核实缩期条款是否适用于本次请求，按更早日期提醒。"


def execution_plan(task, state, parallel, provisional=False, suggested=None):
    """Recheck late admissions on every read, brief and release. A preview cannot override this."""
    from ...ledger.registry import settled
    from ..rules.applicability import FORUM_QUESTION, forum_missing, scope_checks
    from .signals import arbitration_clause, payment_questions

    request = task.routing
    target = task.filing_target or (request.target if request else "OTHER")
    ask_forum = (target != "OTHER" or task.kind == "ANALYZE") and forum_missing(state, task)
    pending = open_checks(task, state)
    reopened_resolved = len(pending) > len(open_checks(task))
    active_jurisdiction = task.pack("JURISDICTION").state == "ACTIVE"
    if (not request and target == "OTHER" and not ask_forum and not active_jurisdiction
            and not check_dependencies(task, pending) and not reopened_resolved):
        return None

    docs = [e.doc_id for e in state.evidence.values()]
    if not request:
        request = RoutingInput.model_construct(
            task_scope="SINGLE_DOCUMENT", relevant_doc_ids=docs, target=target, baseline="UNCHECKED",
            needs_minimal_rule_discovery=False, risks=[])

    def resolved(pack):
        entry = task.pack(pack)
        if entry.state != "RESOLVED" or settled(state, entry.resolved_by) is not True:
            return False
        if pack != "JURISDICTION":
            return True
        return jurisdiction_resolved(state, task)

    # An incomplete list must not hide a clause from the checks on a proposed court filing.
    risks = [r for r in request.risks if r not in _FOLLOW_UP or not resolved(_FOLLOW_UP[r])]
    waiver = "WAIVER_TRAP_HIGH_RISK_PROCEDURE"
    if target == "MERITS_DEFENSE" and not resolved("JURISDICTION") and waiver not in risks:
        risks.append(waiver)
    relevant_docs = docs if target != "OTHER" else request.relevant_doc_ids
    # A new time bar affects the filing even where the ordinary court rules are known.
    shortened = False
    if target == "COURT_PLEADING" and request.baseline != "LOCAL_EDIT":
        reviewed = task.pack("LIMITATION").signal_anchor if resolved("LIMITATION") else None
        shortened = _has_shortened_limit(state, suggested, reviewed)
        if shortened:
            risks.append("LIMITATION_RISK")
    if suggested is None:
        suggested = arbitration_clause(state) if target != "OTHER" else []
        suggested += payment_questions(state)
    payment_hold = False
    if task.kind != "AMEND" or request.baseline != "LOCAL_EDIT":
        for signal in suggested:
            if signal["kind"] not in ("payment_basis_unclear", "loan_payee_mismatch"):
                continue
            if signal["anchor"]["doc_id"] not in relevant_docs:
                continue
            if signal["kind"] == "payment_basis_unclear":
                risks.append("UNCLEAR_LEGAL_BASIS")
            elif not (resolved("PARTIES_AUTHORITY") and _confirmed_payee(state, task, signal)):
                risks.append("ENTITY_MISMATCH")
                payment_hold = True
    request = request.model_copy(update={"target": target, "risks": risks, "relevant_doc_ids": relevant_docs})
    plan = advise(task, request, suggested, parallel, provisional, pending)
    plan["hold_for_payee"] = payment_hold
    if payment_hold and "PARTIES_AUTHORITY" not in plan["open_checks"]:
        plan["open_checks"].append("PARTIES_AUTHORITY")
        plan["provisional"] = True
    triggered = plan["triggered_complex_signals"]
    resolved_jur = resolved("JURISDICTION")
    if (target != "OTHER" and task.pack("JURISDICTION").state == "RESOLVED"
            and not resolved_jur):
        if "FORUM_OR_ARBITRATION_CONFLICT" not in triggered:
            triggered.append("FORUM_OR_ARBITRATION_CONFLICT")
            plan.update(pipeline="COMPLEX_DYNAMIC", routing_reason="缺少本程序有效的管辖决定，请重新核对。")
    if ask_forum:
        plan.update(forum_question=FORUM_QUESTION, provisional=True, pipeline="COMPLEX_DYNAMIC",
                    routing_reason=FORUM_QUESTION + (plan["routing_reason"] if triggered else ""))
    hold_reasons = full_draft_hold_reasons(
        task,
        target=target,
        triggered=triggered,
        ask_forum=ask_forum,
        resolved_jurisdiction=resolved_jur,
    )
    hold = bool(hold_reasons)
    law_and_period = {"GOVERNING_LAW_CONFLICT", "LIMITATION_RISK"}.issubset(triggered)
    if law_and_period:
        plan["routing_reason"] += "先按各候选法律分别核对期限和起算点，适用法未定前保留最早可能到期的日期。"
    if hold and "JURISDICTION" not in plan["open_checks"]:
        plan["open_checks"].append("JURISDICTION")
    if request.needs_minimal_rule_discovery:
        plan["rule_checks"] = ["定位法院及适用法域", "核实必要程序及期限", "查验现行原文和版本"]
        if target == "COURT_PLEADING" and request.baseline == "CLEAR":
            _check_filing_requirements(plan)
    if shortened:
        _check_earlier_deadline(plan)
    if request.baseline != "LOCAL_EDIT":
        questions = scope_checks(state, task.routing.relevant_doc_ids if task.routing else docs)
        if "law_question" in questions:
            plan.setdefault("rule_checks", []).append(questions["law_question"])
        if "cisg" in questions:
            plan.setdefault("rule_checks", []).extend(questions["cisg"]["checks"].values())
        if questions:
            plan["needs_minimal_rule_discovery"] = True
    plan["check_dependencies"] = check_dependencies(task, plan["open_checks"])
    plan["execution_track"] = work_track(parallel, triggered, ask_forum or plan["open_checks"], plan["check_dependencies"])
    notice_eligible = is_preliminary_notice_task(
        task,
        state,
        target=target,
        triggered=triggered,
        resolved_jurisdiction=resolved_jur,
    )
    plan["preliminary_notice"] = bool(getattr(task, "preliminary_notice", False))
    plan["preliminary_notice_eligible"] = notice_eligible
    plan["hold_for_jurisdiction"] = hold
    plan["hold_reasons"] = hold_reasons
    plan["full_draft_blocked"] = hold and not notice_eligible
    plan["full_draft_block_reasons"] = [] if notice_eligible else list(hold_reasons)
    if hold:
        plan["jurisdiction_checks"] = ["适用程序", "受影响的当事人", "异议理由和当前进度", "本次行动对权利的影响"]
    return plan
