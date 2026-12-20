"""Separate a scheduling shortfall, publication discovery and a decision to use a remedy."""
import re

from .research import _HK


_ACTION = re.compile(r"紧急|保全|保护性|緊急|保護性|\b(?:urgent|emergency|protective|injunction|interim measures?)\b", re.I)
_TASKS = {
    "negotiation": re.compile(r"^(?:talk|negotia(?:te|tion)s?|协商|協商)$", re.I),
    "certification": re.compile(r"^(?:certif(?:y|ication)|authentication|认证|認證|文件认证|文件認證)$", re.I),
}
_SOURCE_DAYS = {
    "negotiation": re.compile(r"(?:^|[。；;,，])(?:双方|雙方|争议|爭議|合同约定|合同要求)?(?:应|須|须|需|應)?先(?:协商|協商)\s*(\d{1,4})\s*(?:个?自然日|天)(?=[。；;,，]|$)"),
    "certification": re.compile(r"(?:^|[。；;,，])(?:文件)?(?:认证|認證)(?:另|还|還|预计|預計)?(?:需|要)\s*(\d{1,4})\s*(?:个?自然日|天)(?=[。；;,，]|$)"),
}


def _source_times(state, item):
    """Compare previously registered steps with explicit durations in their selected originals."""
    from ..areas.intake import grounded

    notes = {}
    for key in item.trigger_event_ids:
        event = state.chronology.get(key)
        if not event or event.zone >= 4 or event.epistemic_status != "documentary_primary":
            continue
        for anchor in event.anchors:
            source = next((s for s in state.evidence.values() if s.doc_id == anchor.doc_id), None)
            if (not source or source.zone >= 4 or source.pending_privilege
                    or (source.privilege and source.privilege.basis != "none") or not grounded(state, anchor)):
                continue
            block = source.blocks.get(anchor.block_id)
            if not block or block.ocr_unverified:
                continue
            for kind, pattern in _SOURCE_DAYS.items():
                for days in pattern.findall(block.text):
                    notes.setdefault(kind, []).append(dict(doc_id=anchor.doc_id, block_id=anchor.block_id,
                                                          version=source.version, days=int(days)))
    return notes


def checked_windows(state, item, result, as_of):
    """Keep the candidate reminder. Do not display a start date contradicted by its source."""
    from ..areas.limitation import route_window

    timing = _source_times(state, item)
    windows = []
    for path, route in zip(item.routes, result["routes"]):
        row = route_window(route, as_of)
        mismatch = [name for name, pattern in _TASKS.items() for step in path.steps
                    if pattern.fullmatch(step.name) and any(x["days"] != step.days for x in timing.get(name, []))]
        if mismatch:
            row.update(urgency="MANUAL_REVIEW", latest_action_start_date=None, days_to_start=None,
                       status="REQUIRES_MANUAL_CALCULATION", conflicts=mismatch)
        windows.append(row)
    return windows, timing


def preparation_review(item, assessment, timing):
    """Never shorten a step, change a bar date or assume simultaneous work is allowed."""
    bar = assessment["bar_check"]
    if "days_left" not in bar or not item.routes:
        return None
    left = bar["days_left"]
    report = []
    for path, window in zip(item.routes, assessment["routes"]):
        row = {"id": path.id, "eligibility": "UNDETERMINED", "days_short": None,
               "latest_start": window["latest_action_start_date"]}
        report.append(row)
        if mismatch := window.get("conflicts"):
            row.update(note="原件写明的天数和登记的步骤不符。立即核对原件，暂不采用这条安排。", conflicts=mismatch)
            continue
        if window["urgency"] == "MANUAL_REVIEW":
            row["note"] = "先核对所需天数及日历，暂时不能判断最迟何时开始。"
            continue
        steps = {kind: s.days for kind, pattern in _TASKS.items() for s in path.steps if pattern.fullmatch(s.name)}
        duration = sum(s.days for s in path.steps)
        short = max(0, duration - left)
        if len(steps) == 2 and len(path.steps) == 2:
            note = f"按登记的自然日计算，先协商 {steps['negotiation']} 天再认证 {steps['certification']} 天，共需 {duration} 天。"
        else:
            note = f"按登记的步骤估算需要 {duration} 天。"
        if short:
            note += f"相对原提醒少 {short} 天。"
        elif left == duration:
            note += "今天必须开始。"
        else:
            note += "时间上可能来得及，仍须核实这条路线能否采用。"
        row.update(total_days=duration, days_short=short)
        if len(steps) == 2 and len(path.steps) == 2:
            # Show an optimistic bound as a counterfactual rather than silently replacing the schedule.
            parallel = max(steps.values())
            diff = max(0, parallel - left)
            note += f"假如协商与认证可以同时开始，至少也需要 {parallel} 天。"
            if diff:
                note += f"即便如此仍少 {diff} 天。"
            else:
                note += "能否同时办理还要核实。"
            row.update(simultaneous_days=parallel, simultaneous_days_short=diff)
        row["note"] = note
    urgent = any(r["urgency"] != "OPEN" for r in assessment["routes"])
    return {"schedule": report, "source_durations": timing, "needs_immediate_review": urgent,
            "next_step": ("立即交负责人核对前置条件、例外、最迟启动时间和有效的保权手续。"
                          if urgent else "按原提醒备妥材料，留意条件变化。"),
            "warning": "不要因为正在协商、准备申请或已找到条文就推迟原提醒。"}


def _is_statutory_locator_question(question: str, jurisdiction: str) -> bool:
    q = (question or "").strip().casefold()
    jur_slug = re.sub(r"[^a-z0-9]+", "_", (jurisdiction or "").strip().casefold()).strip("_")
    if q.startswith("hk/cap"):
        return True
    if jur_slug and q.startswith(f"{jur_slug}/"):
        return True
    return q.startswith(("arbitration/", "procedure/"))


def protective_request(ticket, request, assessment):
    """An explicitly authorized official research ticket, scoped to one live assessment."""
    jurisdiction = (ticket.jurisdiction or "").strip()
    if (request.cases or request.mustAnswer or ticket.required_coverage
            or not jurisdiction or _is_statutory_locator_question(ticket.neutral_question, jurisdiction)
            or not _ACTION.search(ticket.neutral_question)):
        return None
    if (not ticket.version_date or not ticket.case_check_date or not assessment or assessment.get("status") == "STALE"
            or not ticket.proceeding_id or assessment.get("proceeding_id") != ticket.proceeding_id):
        return {}
    return next((q for q in assessment.get("publication_checks", []) if q["issue"] == "protect"), {})


# Configurable provision verification rules, decoupled from any single jurisdiction.
_PROVISIONS = {
    "hk/cap609/s14": ("https://www.elegislation.gov.hk/", "en", _HK,
        ("limitation enactments", "commencing the arbitral proceedings"),
        "第 14 条把时效问题和仲裁程序何时开始联系起来。核对本项请求受哪项期限约束，以及哪一步才算启动仲裁。"),
    "hk/cap609/s45": ("https://www.elegislation.gov.hk/", "en", _HK,
        ("court may", "are to be commenced", "interim measure", "may decline"),
        "第 45 条涉及法院就已开始或拟开始的仲裁给予临时措施。核对拟保护的具体权益、裁判权限和证据，法院也可能拒绝。"),
    "hk/cap609/s49": ("https://www.elegislation.gov.hk/", "en", _HK,
        ("unless otherwise agreed", "received by the respondent", "written communication"),
        "第 49 条涉及对方收到书面仲裁请求的时间。先查双方另有无约定，再核对仲裁请求、收件人及收件凭证。"),
    "hk/cap4A/s29/s1": ("https://www.elegislation.gov.hk/", "en", _HK,
        ("urgency", "ex parte on affidavit", "issue of the writ or originating summons"),
        "第 29 号命令第 1 条涉及紧急禁制令。核对原告的紧急事由、宣誓证据、能否在起诉前申请和随后须完成的起诉手续。"),
}


def register_protective_provision(
    locator: str,
    *,
    prefix: str = "",
    language: str | None = None,
    jurisdictions: set[str] | frozenset[str] | None = None,
    phrases: tuple[str, ...] = (),
    note: str,
) -> None:
    """Register a configurable official-source verification rule for protective deadline research."""
    _PROVISIONS[locator] = (
        prefix,
        language,
        frozenset(j.strip().casefold() for j in jurisdictions) if jurisdictions else None,
        tuple(p.casefold() for p in phrases),
        note,
    )


def _match_configured_provision(rule: dict, wanted: set[str]) -> tuple[str, str] | None:
    url = str(rule.get("source_ref") or "")
    rule_jur = str(rule.get("jurisdiction") or "").strip().casefold()
    rule_lang = str(rule.get("language") or "").strip().casefold()
    text_cf = str(rule.get("text") or "").casefold()
    if rule.get("text_kind") != "original" or rule.get("source_status") != "NOT_VERIFIED":
        return None
    for loc in wanted:
        entry = _PROVISIONS.get(loc)
        if not entry:
            continue
        prefix, lang, jurisdictions, phrases, note = entry
        matched_loc = url.removeprefix(prefix) if prefix else url
        if prefix and matched_loc == url:
            continue
        if matched_loc != loc:
            continue
        if lang and rule_lang != lang:
            continue
        if jurisdictions and rule_jur not in jurisdictions:
            continue
        if phrases and not all(phrase in text_cf for phrase in phrases):
            continue
        return loc, note
    return None


def _expand_publication_locators(publication: str) -> tuple[set[str], bool]:
    if "/" not in publication:
        return {publication}, publication in _PROVISIONS
    chapter, refs = publication.rsplit("/", 1)
    if "," in refs or any(f"{chapter}/{r.replace('_', '/')}" in _PROVISIONS for r in refs.split(",")):
        candidates = {f"{chapter}/{r.replace('_', '/')}" for r in refs.split(",")}
        return candidates, all(c in _PROVISIONS for c in candidates)
    return {publication}, publication in _PROVISIONS


def review_results(assessment, query, receipt):
    reminder = assessment["bar_check"].get("confirmed_bar_date") or assessment["earliest_candidate_bar_date"]
    warning = (f"保留原提醒 {reminder}。协商是否暂停计时、能否免除前置条件、申请能否保住这项请求，都待核实。"
               "请立即交有权律师核对合同、程序规则、送达要求和例外。")
    report = dict(stage="RESEARCH_INCOMPLETE", eligibility="UNDETERMINED", reminder=reminder,
                  warning=warning, questions=[])
    if (receipt["outcome"] != "passed" or not receipt["received_request_echo"]["parity_ok"]
            or receipt.get("resultStatus")):
        return report
    wanted, all_configured = _expand_publication_locators(query["publication"])
    if all_configured:
        for rule in receipt["ruleCandidates"]:
            matched = _match_configured_provision(rule, wanted)
            if not matched:
                continue
            loc, note = matched
            report["questions"].append(dict(source=rule.get("source_ref", ""), check=note))
            wanted.discard(loc)
        if not wanted:
            report["stage"] = "ORIGINALS_LOCATED"
        return report

    # Jurisdiction-agnostic review when no static provision template is registered for the forum.
    expected_jur = (query.get("jurisdiction") or (receipt.get("request") or {}).get("jurisdiction") or "").strip().casefold()
    pub_tokens = [tok for tok in re.split(r"[/_,:\-\s]+", str(query.get("publication") or "").casefold()) if len(tok) >= 3]
    located = False
    for rule in receipt["ruleCandidates"]:
        url = str(rule.get("source_ref") or "").strip()
        text = str(rule.get("text") or "").strip()
        rule_jur = str(rule.get("jurisdiction") or "").strip().casefold()
        if (rule.get("text_kind") != "original" or rule.get("source_status") != "NOT_VERIFIED"
                or not (url.startswith("http://") or url.startswith("https://")) or not text):
            continue
        if expected_jur and (not rule_jur or (rule_jur != expected_jur and expected_jur not in rule_jur and rule_jur not in expected_jur)):
            continue
        haystack = f"{url} {text}".casefold()
        if pub_tokens and not any(tok in haystack for tok in pub_tokens):
            continue
        report["questions"].append(dict(
            source=url,
            check="已取得该法域官方原文候选，请核对生效版本、受案程序启动条件、紧急保全要求以及对时效期间的中断/中止效力。",
        ))
        located = True
    if located:
        report["stage"] = "ORIGINALS_LOCATED"
    return report
