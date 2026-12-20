"""Litigation built-in skill section aliases and selective card reader."""

from __future__ import annotations

import re
from typing import Optional

from ...domain import skills as skill_rules
from ..tools.results import result

LITIGATION_REVIEW_HEADING = "Independent review of anonymous arguments"
LITIGATION_CORE_HEADING = "Core workflow"

LITIGATION_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "core": ("Core workflow", "The W2 sequence", "Operation cheat sheet", "Ledger reference"),
    "core workflow": ("Core workflow",),
    "workflow": ("Core workflow", "The W2 sequence", "Operation cheat sheet", "Ledger reference"),
    "triage": ("Core workflow", "Triage first; extract the whole file only for a fact check"),
    "intake": ("Core workflow", "Triage first; extract the whole file only for a fact check"),
    "fast": ("Core workflow",),
    "fast track": ("Core workflow",),
    "status": ("Core workflow", "When to refresh matter status", "Start every step with the status view"),
    "start every step with the status view": ("Core workflow", "When to refresh matter status"),
    "when to refresh matter status": ("Core workflow", "When to refresh matter status"),
    "human": ("Core workflow", "Three human control points"),
    "control": ("Core workflow", "Three human control points"),
    "control points": ("Core workflow", "Three human control points"),
    "w2": ("Core workflow", "The W2 sequence"),
    "w2 sequence": ("Core workflow", "The W2 sequence"),
    "the w2 sequence": ("Core workflow", "The W2 sequence"),
    "drafting": ("Core workflow", "The W2 sequence"),
    "draft": ("Core workflow", "The W2 sequence"),
    "ops": ("Core workflow", "Operation cheat sheet"),
    "operations": ("Core workflow", "Operation cheat sheet"),
    "cheat sheet": ("Core workflow", "Operation cheat sheet"),
    "operation cheat sheet": ("Core workflow", "Operation cheat sheet"),
    "handover": ("Core workflow", "Before handing over"),
    "handing over": ("Core workflow", "Before handing over"),
    "delivery": ("Core workflow", "Before handing over"),
    "before handing over": ("Core workflow", "Before handing over"),
    "refusal": ("Core workflow", "Handling refusals"),
    "refusals": ("Core workflow", "Handling refusals"),
    "errors": ("Core workflow", "Handling refusals"),
    "handling refusals": ("Core workflow", "Handling refusals"),
    "research and deadlines": ("research_and_deadlines",),
    "research": ("research_and_deadlines", "Specialists and research", "Research scope and sources"),
    "research scope and sources": ("research_and_deadlines", "Research scope and sources"),
    "specialists": ("research_and_deadlines", "Specialists and research"),
    "specialists and research": ("research_and_deadlines", "Specialists and research"),
    "deadline": ("research_and_deadlines", "Check feasibility before promising a date"),
    "deadlines": ("research_and_deadlines", "Check feasibility before promising a date"),
    "limitation": ("research_and_deadlines", "Check feasibility before promising a date"),
    "feasibility": ("research_and_deadlines", "Check feasibility before promising a date"),
    "check feasibility before promising a date": ("research_and_deadlines", "Check feasibility before promising a date"),
    "amend and word": ("amend_and_word",),
    "amend": ("amend_and_word", "Amendment instructions and protected passages"),
    "amendment": ("amend_and_word", "Amendment instructions and protected passages"),
    "amendments": ("amend_and_word", "Amendment instructions and protected passages"),
    "amendment instructions and protected passages": ("amend_and_word", "Amendment instructions and protected passages"),
    "chat text": ("amend_and_word",),
    "word": ("amend_and_word", "Word versions and release procedure"),
    "release": ("amend_and_word", "Word versions and release procedure"),
    "word versions and release procedure": ("amend_and_word", "Word versions and release procedure"),
    "receivable pleadings and account schedules": ("Core workflow", "Receivable pleadings and account schedules"),
    "complex plan and adversarial": ("complex_plan_and_adversarial",),
    "plan": ("complex_plan_and_adversarial", "Case plan and dependencies"),
    "planning": ("complex_plan_and_adversarial", "Case plan and dependencies"),
    "case plan and dependencies": ("complex_plan_and_adversarial", "Case plan and dependencies"),
    "adversarial": ("complex_plan_and_adversarial",),
    "complex": ("complex_plan_and_adversarial",),
    "tabular": ("complex_plan_and_adversarial", "Evidence tables and batch extraction"),
    "evidence tables and batch extraction": ("complex_plan_and_adversarial", "Evidence tables and batch extraction"),
    "ledger": ("complex_plan_and_adversarial", "Ledger reference"),
    "reference": ("complex_plan_and_adversarial", "Ledger reference"),
    "ledger reference": ("complex_plan_and_adversarial", "Ledger reference"),
}

LITIGATION_SKILL_ALIASES = frozenset({
    "litigation",
    "litigation-ledger",
    "litigation-guide",
    "litigation-gates",
    "诉讼",
    "诉讼台账",
})


def resolve_litigation_skill_alias(allowed: list[dict], norm: str, low: str) -> Optional[dict]:
    if norm in LITIGATION_SKILL_ALIASES or low in LITIGATION_SKILL_ALIASES:
        return skill_rules.find_entry(allowed, "litigation")
    return None


def litigation_sections(body: str) -> tuple[str, dict[str, str]]:
    intro, *parts = body.split("\n## ")
    return intro, {part.partition("\n")[0].strip(): "## " + part for part in parts}


def match_litigation_section(sections: dict[str, str], token: str) -> list[str]:
    cleaned = token.strip().lstrip("#").strip()
    if not cleaned:
        return []
    folded = " ".join(cleaned.casefold().split())
    review_fold = " ".join(LITIGATION_REVIEW_HEADING.casefold().split())
    if cleaned == LITIGATION_REVIEW_HEADING or folded == review_fold:
        return []
    if cleaned in sections:
        return [cleaned]
    by_fold = {" ".join(name.casefold().split()): name for name in sections if name != LITIGATION_REVIEW_HEADING}
    if folded in by_fold:
        return [by_fold[folded]]
    alias_key = folded.replace("_", " ").replace("-", " ")
    if alias_key in LITIGATION_SECTION_ALIASES:
        return [h for h in LITIGATION_SECTION_ALIASES[alias_key] if h in sections and h != LITIGATION_REVIEW_HEADING]
    if len(folded) >= 4:
        matches = [
            name for name in sections
            if name != LITIGATION_REVIEW_HEADING and folded in " ".join(name.casefold().split())
        ]
        if len(matches) == 1:
            return matches
    return []


def litigation_guide(body: str, section: str, judge: bool) -> str:
    """Read only the requested part of the version pinned on this Run."""
    intro, sections = litigation_sections(body)
    review = LITIGATION_REVIEW_HEADING
    if judge:
        return sections.get(review, body)
    if not sections:
        return body
    if section:
        norm = section.strip().lstrip("#").strip()
        if norm.casefold() in ("all", "*", "full"):
            return "\n\n".join([intro, *(sections[name] for name in sections if name != review)])
        direct = match_litigation_section(sections, norm)
        if direct:
            return "\n\n".join(sections[name] for name in direct)
        if "," in norm or "\n" in norm:
            chosen: list[str] = []
            for piece in re.split(r"[,\n]+", norm):
                piece = piece.strip()
                if not piece:
                    continue
                matched = match_litigation_section(sections, piece)
                if not matched:
                    return ""
                for name in matched:
                    if name not in chosen:
                        chosen.append(name)
            return "\n\n".join(sections[name] for name in chosen)
        return ""
    if LITIGATION_CORE_HEADING in sections:
        optional = [name for name in sections if name not in (LITIGATION_CORE_HEADING, review)]
        if not optional:
            return "\n\n".join([intro, sections[LITIGATION_CORE_HEADING]])
        index = "\n".join("- " + name for name in optional)
        return "\n".join([
            intro,
            'Core workflow card below. Load an optional card via skill_read({"skillId":"litigation","section":"<card>"}) only when needed (or commas / section="all"):',
            index,
            sections[LITIGATION_CORE_HEADING],
        ])
    core_opening = (
        "Triage first; extract the whole file only for a fact check",
        "When to refresh matter status" if "When to refresh matter status" in sections else "Start every step with the status view",
        "Three human control points",
    )
    if not all(name in sections for name in core_opening):
        return body
    opening = [*core_opening]
    for extra in ("Operation cheat sheet", "Handling refusals"):
        if extra in sections:
            opening.append(extra)
    index = "\n".join("- " + name for name in sections if name not in (*opening, review))
    return "\n".join([
        intro,
        'Read additional sections with skill_read({"skillId":"litigation","section":"<heading>"}), '
        'combine multiple headings with commas (e.g. "The W2 sequence,Ledger reference"), '
        'or pass section="all" for the full manual. For drafting or publication read The W2 sequence. '
        'For a deadline read Check feasibility before promising a date. Available headings:',
        index,
        *(sections[name] for name in opening),
    ])


def select_litigation_skill_body(
    body: str,
    run: dict,
    args: dict,
    *,
    for_tool: bool,
) -> tuple[Optional[str], Optional[dict]]:
    """Select the requested litigation skill card(s), or return a tool error dict."""
    packet = ((run.get("mandate") or {}).get("litigation") or {}).get("packet") or {}
    requested_section = str(args.get("section") or "").strip()
    if for_tool or packet.get("kind") == "judge":
        _, all_sections = litigation_sections(body)
        selected = litigation_guide(body, requested_section, packet.get("kind") == "judge")
        if not selected:
            available_sections = [h for h in all_sections if h != LITIGATION_REVIEW_HEADING]
            return None, result(
                f"未找到指定章节「{requested_section}」。可用章节：{', '.join(available_sections)}；"
                '可用英文逗号一次读取多个章节，或传 section="all" 读取全文。',
                data={"availableSections": available_sections},
                is_error=True,
            )
        return selected, None
    if not body:
        return None, result("未找到指定章节。请先读取本次可用的 Litigation 目录。", is_error=True)
    return body, None
