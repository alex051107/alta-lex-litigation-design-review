"""Prepare a model-written English notice response for the existing internal Word review.

The supplied text is not evidence. Only quotations from the assigned locked brief
can be bound to the draft. This module does not sign, file, send or grant access.
"""

from calendar import month_name
from datetime import date, timedelta
import re

from pydantic import BaseModel, ConfigDict, Field

from ...chronology.money import chinese_number
from ...gates.record_cite import amount_conflicts, amounts
from .service_credit import proposal, _credit


class ArbitrationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    brief_version: int = Field(strict=True, ge=1)
    text: str = Field(min_length=1)
    caption: list[str] = Field(min_length=1)
    paragraphs: dict[str, list[str]] = Field(min_length=1)


_TITLE = re.compile(
    r"(?:REVISED |AMENDED )?ANSWER TO (?:THE )?NOTICE OF ARBITRATION", re.I
)
_NUMBER = re.compile(r"(?:\[(\d+)\]|(\d+)\.)\s+(.+)")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_NOTE = re.compile(
    r"\[(?:Verify|Check|Confirm and update|Confirm before|Counsel|Editor|Drafting note)\b[^\[\]]*\]",
    re.I,
)
_CJK = re.compile(r"[\u3400-\u9fff]")
_EXECUTED = re.compile(
    r"(?:/s/|^(?:signed (?:by|on behalf)|executed by)|\b(?:answer|pleading) (?:is |was )?signed by|\bI certify|"
    r"\b(?:we|the respondent) (?:have|has) (?:served|sent|filed|communicated)\b|"
    r"\b(?:answer|pleading) (?:is|was|has been) (?:duly )?(?:served|filed|signed|communicated)\b)",
    re.I,
)
_MONTHS = {name.lower(): i for i, name in enumerate(month_name) if i}
_DATE = re.compile(
    r"(?<!:)\b(\d{1,2})\s+(" + "|".join(_MONTHS) + r")(?:\s+(\d{4}))?\b", re.I
)
_ISO = re.compile(r"(?<!\d)(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})(?!\d)")
_WARNING = "Internal working draft for counsel. Unsigned. Not for filing or service."
_SERVICE = (
    "[Confirmation of communication left blank. No service is certified by this draft.]"
)


class AnswerIssue(ValueError):
    def __init__(self, code, paragraph=None):
        self.paragraph = paragraph
        super().__init__("LIT_ANSWER_" + code)


def _dates(text):
    try:
        for day, month, year in _DATE.findall(text):
            yield (
                date(int(year or "2000"), _MONTHS[month.lower()], int(day)),
                bool(year),
            )
        for parts in _ISO.findall(text):
            yield date(*map(int, parts)), True
    except ValueError:
        raise AnswerIssue("DATE") from None


def _evidence(packet, ids, number):
    if not ids or any(k not in packet for k in ids):
        raise AnswerIssue("SOURCE", number)
    return [packet[k]["anchor"] for k in dict.fromkeys(ids)]


def _bound_facts(packet):
    labels = {
        (d["doc_id"], b): d["exhibit_label"]
        for d in packet.get("anchored_sources", [])
        for b in d["block_ids"]
    }
    facts = {}
    for fact in packet["facts"]:
        anchor = fact["anchor"]
        label = labels.get((anchor["doc_id"], anchor["block_id"]))
        if not label or anchor.get("exhibit_label") not in (label, None):
            raise AnswerIssue("SOURCE")
        facts[fact["event_id"]] = dict(fact, anchor=dict(anchor, exhibit_label=label))
    return facts


def _source_date(value, full, source):
    return (not full or value.year == source.year) and (value.day, value.month) == (
        source.day,
        source.month,
    )


def _date_note(line, texts, proof, original, value, full, number, primary):
    raw = "\n".join(texts)

    def result(kind, when, **fields):
        return dict(paragraph=number, kind=kind, date=str(when), **fields)

    # A proposed extension is not a granted extension. Match the proposed day
    # against the recorded request, without treating a phone call as an order.
    if re.search(r"requests? (?:an? )?(?:express )?extension", line, re.I):
        for entry in raw.splitlines():
            wish = re.search(r"本月([一二三四五六七八九十廿0-9]+)[日号]", entry)
            if not wish:
                continue
            day = wish[1]
            if "廿" in day:
                day = day.replace("廿", "二十")
            for d, known in _dates(entry):
                if known and (d.month, d.year, value.day) == (
                    value.month,
                    value.year,
                    int(chinese_number(day)),
                ):
                    return result(
                        "requested_date",
                        value,
                        text="Requested only. No extension confirmed.",
                    )
    if proof and _source_date(value, full, proof.through):
        return result("conditional_threshold", proof.through, days=proof.days)
    if "target" in line.lower():
        try:
            terms = _credit(primary, False)
        except (ValueError, OverflowError):
            terms = None
        if terms and _source_date(value, full, terms.adjusted):
            return result(
                "adjusted_target",
                terms.adjusted,
                base=str(terms.target),
                days=terms.extension,
            )
    if re.search(r"\b(?:due|payment date|payment would|that date would)\b", line, re.I):
        periods = set(
            re.findall(
                r"\b(\d{1,3}|one|two|three|four|five|six|seven|eight|nine|ten|fourteen|thirty) calendar days after",
                raw,
                re.I,
            )
        )
        if len(periods) == 1:
            duration = periods.pop().lower()
            words = "zero one two three four five six seven eight nine ten".split()
            count = (
                int(duration)
                if duration.isdigit()
                else (
                    words.index(duration)
                    if duration in words
                    else {"fourteen": 14, "thirty": 30}[duration]
                )
            )
            for entry in raw.splitlines():
                if not re.search(r"账单|invoice|received", entry, re.I):
                    continue
                for d, known in _dates(entry):
                    if (
                        known
                        and d in original
                        and _source_date(value, full, d + timedelta(days=count))
                    ):
                        return result(
                            "conditional_due_date",
                            d + timedelta(days=count),
                            base=str(d),
                            days=count,
                            text="Assumes any required acceptance or sign-off had occurred by receipt of the invoice.",
                        )
    raise AnswerIssue("DATE", number)


def _check_values(line, anchors, number, notes, primary):
    texts = [a["quote"] for a in anchors]
    raw = "\n".join(texts)
    contacts = {x.casefold() for x in _EMAIL.findall(raw)}
    if not {x.rstrip(".").casefold() for x in _EMAIL.findall(line)} <= {
        x.rstrip(".") for x in contacts
    }:
        raise AnswerIssue("CONTACT", number)
    proof = None
    if amounts(line) and not any(amounts(q) for q in texts):
        raise AnswerIssue("AMOUNT", number)
    if amount_conflicts(line, texts):
        proof = proposal(line, primary)
        if not proof:
            raise AnswerIssue("AMOUNT", number)
        line += " " + proof.formula(
            include_balance=(proof.currency, proof.balance) in amounts(line)
        )
        if amount_conflicts(line, texts, internal_bank_rows=True):
            raise AnswerIssue("AMOUNT", number)
        notes.append(
            dict(paragraph=number, kind="calculation", calculation=proof.summary())
        )
    original = {x for x, full in _dates(raw) if full}
    for value, full in _dates(line):
        date_pattern = rf"\b0?{value.day}\s+{month_name[value.month]}\b"
        derived = re.search(
            r"(?:would (?:fall due on|be)|moved by [^.,]{1,30} to|requests? an? [^.,]{1,35}extension [^.,]{1,35} to) "
            + date_pattern,
            line,
            re.I,
        )
        if not derived and any(_source_date(value, full, d) for d in original):
            continue
        notes.append(
            _date_note(line, texts, proof, original, value, full, number, primary)
        )
    return line


def english_section(text):
    """Select the explicit English document on the owning side, before giving anything to the drafter."""
    lines = text.splitlines()
    titles = [
        i
        for i, line in enumerate(lines)
        if _TITLE.fullmatch(line.strip().replace("**", "").lstrip("# "))
    ]
    if len(titles) != 1:
        raise AnswerIssue("SCOPE")
    return "\n".join(lines[titles[0] :])


def _lines(text):
    lines = [
        line.strip().replace("**", "") for line in text.splitlines() if line.strip()
    ]
    titles = [i for i, line in enumerate(lines) if _TITLE.fullmatch(line.lstrip("# "))]
    if titles != [0]:
        raise AnswerIssue("SCOPE")
    start = titles[0]
    body = lines[start + 1 :]
    if not body or any(
        _CJK.search(x)
        or _EXECUTED.search(x)
        or x.startswith(("# ", "|", "---", "<", "\x60\x60\x60"))
        for x in body
    ):
        raise AnswerIssue("SCOPE")
    compact = []
    for line in body:
        if line.casefold() in ("claimant", "respondent") and compact:
            compact[-1] += f" ({line})"
        else:
            compact.append(line)
    return lines[start].lstrip("# "), compact


def prepare_answer(packet, *, brief_version, text, paragraphs, caption):
    """A new unsigned working text only. A changed or filed original needs the separate Word-edit path."""
    from ..intake.routing import is_notice_answer

    task = packet["task"]
    if not (
        packet.get("kind") == "brief"
        and packet["audience"] == "internal_team"
        and packet["output_level"] == "FULL_DRAFT"
        and task["kind"] == "DRAFT"
        and is_notice_answer(task["deliverable_kind"], preliminary_notice=bool(task.get("preliminary_notice")))
        and not packet.get("base_file_id")
        and not packet.get("filing_instruction")
        and not packet.get("ocrReviewPending")
        and packet.get("facts_total", len(packet["facts"])) == len(packet["facts"])
    ):
        raise ValueError("LIT_PACKET_SCOPE")
    if brief_version != packet["version"]:
        raise AnswerIssue("VERSION")
    title, lines = _lines(text)
    facts = _bound_facts(packet)
    sources = _evidence(facts, caption, 0)
    if not re.search(
        r"\b(?:working draft|draft for counsel|internal draft)\b", lines[0], re.I
    ):
        raise AnswerIssue("STATUS")
    if not re.search(r"\bunsigned\b", lines[0], re.I) or not re.search(
        r"\bnot for (?:filing or )?service\b", lines[0], re.I
    ):
        raise AnswerIssue("STATUS")
    lines.pop(0)
    prefix = []
    for entry in lines:
        if _NUMBER.fullmatch(entry):
            break
        prefix.append(entry)
    parties = {}
    for entry in prefix:
        person = re.fullmatch(r"(.+?)\s*\((Claimant|Respondent)\)", entry, re.I)
        if not person:
            continue
        name, role = person[1], person[2].lower()
        legal_name = re.escape(name)
        labelled = rf"\b{role}\b(?: is|:)?\s+{legal_name}(?!\w)|(?<!\w){legal_name}\s+\({role}\)"
        if role in parties or not any(
            re.search(labelled, a["quote"], re.I) for a in sources
        ):
            raise AnswerIssue("CONTACT", 0)
        parties[role] = name
    if len(set(parties.values())) != 2:
        raise AnswerIssue("CONTACT", 0)
    if (
        lines[-1].casefold() != "[date]"
        or sum(bool(re.fullmatch(r"\[Signature[^\]]*\]", x, re.I)) for x in lines) != 1
    ):
        raise AnswerIssue("STATUS")
    content = [_WARNING]
    signoff = []
    notes = []
    citations = []
    numbers = {}
    number = 0
    service = False
    signature = False
    option = False
    subpoint = 0
    for line in lines:
        match = _NUMBER.fullmatch(line)
        sub = re.fullmatch(r"\(([a-z])\) .+", line)
        if match:
            number += 1
            option = False
            subpoint = 0
            if int(match[1] or match[2]) != number:
                raise AnswerIssue("NUMBERING", number)
            if str(number) not in paragraphs:
                raise AnswerIssue("SOURCE", number)
            line = match[3]
            if service:
                raise AnswerIssue("STATUS", number)
        elif line.startswith("## "):
            if service or len(line) > 130 or amounts(line) or _EMAIL.search(line):
                raise AnswerIssue("SCOPE")
            content.append(line)
            continue
        elif sub and number and not service:
            if ord(sub[1]) - 97 != subpoint:
                raise AnswerIssue("NUMBERING", number)
            subpoint += 1
        elif number and not service:
            if (
                line.startswith("[")
                and line.endswith("]")
                and ("retain one" in line or option)
            ):
                option = True
                notes.append(
                    dict(paragraph=number, kind="unselected_option", text=line)
                )
                continue
            raise AnswerIssue("NUMBERING", number)
        elif service:
            if re.fullmatch(
                r"\[?[“\"]?The Respondent confirms .*\[.+\].*[”\"]?\]?", line, re.I
            ):
                notes.append(dict(paragraph=number, kind="unused_template", text=line))
                continue
            if not re.fullmatch(
                r"For (?:and on behalf of )?.+|\[(?:Name|Capacity|Signature|Date|Signed|Authorised)[^\]]*\]",
                line,
                re.I,
            ):
                raise AnswerIssue("STATUS", number)
            if line.startswith("For "):
                entity = re.sub(r"^For (?:and on behalf of )?", "", line)
                if signoff or entity != parties["respondent"]:
                    raise AnswerIssue("CONTACT", 0)
            signature |= bool(re.fullmatch(r"\[Signature[^\]]*\]", line, re.I))
        if (
            match
            and re.match(
                r"(?:Article [\d.]+\([a-z]\) confirmation\. )?\[(?:Use only|Complete|Insert|Confirm|To be completed)\b.*(?:communication|service|transmission)",
                line,
                re.I,
            )
            and line.endswith("]")
        ):
            notes.append(dict(paragraph=number, kind="uncompleted_service", text=line))
            service = True
            line = _SERVICE
        for note in _NOTE.findall(line):
            notes.append(dict(paragraph=number, kind="editorial", text=note))
        line = _NOTE.sub("", line).strip()
        if (
            not line
            or _EXECUTED.search(line)
            or re.search(
                r"\b(?:settlement (?:cap|authority|mandate)|negotiation budget|internal strategy|are being communicated|have been served)\b",
                line,
                re.I,
            )
        ):
            raise AnswerIssue("SCOPE", number)
        if re.search(
            r"\b(?:the respondent|we) (?:hereby )?(?:admits?|concedes? liability|designates?|agrees? to settle|waives?)\b",
            line,
            re.I,
        ):
            raise AnswerIssue("SCOPE", number)
        current = (
            _evidence(facts, paragraphs[str(number)], number)
            if match or sub
            else sources
        )
        primary = [
            facts[k]["anchor"]["quote"]
            for k in dict.fromkeys(paragraphs[str(number)] if match or sub else caption)
            if facts[k]["support"] == "SUPPORTED"
        ]
        line = _check_values(
            line, current, number if match or sub else 0, notes, primary
        )
        if service and not match:
            signoff.append(line)
            continue
        ordinal = len(content) + 2
        if match:
            numbers[str(number)] = dict(
                word_paragraph=ordinal,
                event_ids=paragraphs[str(number)],
                sources=[
                    {
                        k: v
                        for k, v in a.items()
                        if k
                        in (
                            "doc_id",
                            "block_id",
                            "exhibit_label",
                            "page_start",
                            "page_end",
                            "line_start",
                            "line_end",
                        )
                    }
                    for a in current
                ],
            )
            line = f"[{number}] {line}"
        content.append(line)
        for anchor in current:
            citations.append(dict(paragraph=ordinal, anchor=anchor))
    if (
        set(numbers) != set(paragraphs)
        or len(numbers) < 2
        or not service
        or not signature
        or not signoff
        or not signoff[0].startswith("For ")
        or signoff[-1] != "[Date]"
    ):
        raise AnswerIssue("STATUS")
    for anchor in sources:
        citations.append(dict(paragraph=len(content) + 2, anchor=anchor))
    content.append(signoff[0] + "   ·   " + "   ·   ".join(signoff[1:]))
    return dict(
        title=title,
        kind="arbitration_answer",
        audience="internal_team",
        brief_id=packet["id"],
        brief_version=brief_version,
        content="\n\n".join(content),
        unsigned=True,
        service_confirmed=False,
        record_cites=citations,
        paragraph_sources=numbers,
        editor_notes=notes,
        sourceFileIds=sorted({c["anchor"]["doc_id"] for c in citations}),
    )
