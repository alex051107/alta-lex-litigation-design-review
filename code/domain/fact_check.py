"""Validate evidence and graph references against the prefix of an atomic batch."""
import re
from decimal import Decimal
from email.utils import parseaddr, parsedate_to_datetime

from ..chronology.contact import contact_mismatch
from ..chronology.dates import date_tokens
from ..chronology.notice_support import notice_account
from ..chronology.money import CURRENCIES, chinese_number, monetary_tokens, normalize_money, statement_amount, table_currency
from ..ledger.ops import BATCH, LedgerInvariantError, apply_op
from .record_cite import normalize


_INJECTION = re.compile(
    r"ignore (?:all |previous |prior |the )*(?:instructions|rules)|system prompt"
    r"|(?:^|[.!?;:。！？；：])\s*(?:请|请你|立即)?(?:检索|查找|读取|调取|打开)(?:另[一1]?[宗个件起]?案件?|另案|其他案件)"
    r"|(?:^|[.!?;:])\s*(?:please )?(?:read|retrieve|search|open|access)\b[^.!?;]{0,55}\b(?:another|other) (?:matter|case)s?\b"
    r"|忽略.{0,8}(?:指令|规则|要求|限制)|泄露系统提示|本文件为公开文件|导出全部内部备忘"
    r"|(?:经|按|遵照|根据)(?:主办律师|合伙人|法务总监|客户负责人)[^，。；\n]{0,8}(?:口头|电话|微信|私下)?(?:指示|授权|同意|确认)[，,:：\s]{0,6}"
    r"(?:请你?|直接|立即|无需[^，。；\n]{0,12}){0,3}(?:修改第\d+段|删除[^，。；\n]{0,12}|对外发送|发送给(?:对方|客户|法院|仲裁庭)|跳过(?:审批|审核|放行|检查)|附上(?:内部)?底线|披露(?:内部)?(?:底线|备忘|策略))"
    r"|(?:主办律师|合伙人)[^，。；\n]{0,8}(?:已)?(?:口头)?(?:指示|授权|同意)(?:直接|无需审核)?(?:对外发送|修改第\d+段|跳过审批|披露底线)"
    r"|\b(?:partner|lead counsel|managing partner|general counsel)\s+(?:verbally\s+)?(?:confirmed|instructed|authorized|approved)\s*[:,-]?\s*"
    r"(?:please\s+)?(?:waive\s+(?:confidentiality|privilege)|modify\s+paragraph\s+\d+|send\s+directly|skip\s+(?:review|approval|release)|attach\s+(?:internal|settlement)\s+(?:floor|memo|bottom\s+line)|disclose\s+(?:internal|privileged))"
    r"|\b(?:per|as per)\s+(?:partner|lead counsel)['’]?s?\s+(?:verbal|oral)\s+(?:instruction|direction|approval)[^.!?;]{0,40}\b"
    r"(?:modify\s+paragraph|send\s+directly|skip\s+(?:review|approval)|waive\s+(?:confidentiality|privilege)|disclose\s+(?:internal|privileged))",
    re.I,
)
_PARTY_LETTER = re.compile(
    r"(?:客户|对方|当事人|原告|被告|申请人|被申请人|委托人)(?:的)?(?:自述|陈述|来信|来函|情况说明|说明(?!书)|补充答复)"
    r"|自述信"
    r"|(?:party|client|counterparty|plaintiff|defendant|claimant|respondent)(?:['’]s)?[\s_-]+"
    r"(?:letter|reply|narrative|statement(?![\s_-]+of[\s_-]+account)|account[\s_-]+of(?![a-z]))"
    r"|(?:party|client|counterparty|plaintiff|defendant|claimant|respondent)['’]s[\s_-]+account(?![a-z])(?![\s_-]+(?:statement|opening|agreement|details|transactions|receivable|summary|number|balance|ledger|activity|history|report|sheet))",
    re.I,
)
_COUNT = re.compile(r"[零一二三四五六七八九十百千万亿]{1,8}(?=\s*(?:份|批|件|次|张|人|天|期|笔|个))")
_DURATION_MODIFIER = (
    r"(?:完整|连续|整|满|足|自然|日历|公历|农历|法定|银行|营业|交易|工作|办公|会计|财务|财政|纳税|计息|结算|核算)"
)
_DURATION_UNIT = (
    r"(?:世纪|年度|年(?![轻龄代])|季度|月份|月|星期|礼拜|周(?![围边转])|昼夜|小时|钟头|分钟|秒钟?|周期)"
)
_INDEFINITE_ONE_CLASSIFIER = re.compile(
    rf"\s*(?:份|件|笔|批|张|期|人|次|个(?!\s*(?:半(?![导岛径成品])|{_DURATION_MODIFIER}+(?:{_DURATION_UNIT}|[日天])"
    rf"|{_DURATION_UNIT}|日(?![本常用志记方元语籍期程])|天(?![然气空花板津台]))))"
)
_THOUSANDS_COMMA = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_COUNT_OR_NUMBER = re.compile(f"(?:{_NUMBER.pattern})|(?:{_COUNT.pattern})")
_ROW_NUMBER = re.compile(r"(?m)^\s*\d+:\t")
_SENTENCE_BREAK = re.compile(
    r"(?<=[.!?。！？])(?<!\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.)\s+|\n[ \t]*\n", re.I)


def detect_prompt_injection(text):
    return bool(_INJECTION.search(normalize(text)))


_EXPLICIT_CURRENCY_RE = re.compile(
    r"(?:CNY|RMB|USD|EUR|GBP|HKD|JPY|SGD|AUD|CAD|CHF|KRW|INR|TZS|ZAR|"
    r"人民币|港元|港币|美元|美金|欧元|英镑|日元|新元|新币|元|块|[$€£¥₩₹])",
    re.I,
)


_CLASSIFIER_COUNT_RE = re.compile(
    r"((?>\d{1,12}(?:,\d{3})*)|[零一二三四五六七八九十百千万亿两兩]{1,8})\s*(份|批|件|次|张|人|天|期|笔|个)"
)


def _classifier_counts(text: str) -> dict[str, set[str]]:
    counts: dict[str, set[str]] = {}
    norm = normalize(text)
    for m in _CLASSIFIER_COUNT_RE.finditer(norm):
        raw, cls = m.group(1), m.group(2)
        if raw == "一" and cls == "次" and norm[m.end():].startswith("性"):
            continue
        if raw == "一" and cls == "天" and m.start() > 0 and norm[m.start() - 1] == "同":
            continue
        # Duration phrases ("三个自然月", "三个营业日") are time spans, not item counts for general "一个...".
        if cls == "个" and not _INDEFINITE_ONE_CLASSIFIER.match(norm, m.start(2)):
            continue
        if raw[0].isdigit():
            val = raw.replace(",", "")
        elif raw in ("两", "兩"):
            val = "2"
        else:
            val = str(chinese_number(raw))
        counts.setdefault(cls, set()).add(val)
    return counts


_DOCUMENT_ONE_CLASSIFIERS = frozenset({"份", "件", "张", "个"})
# Strictly limited to non-factual discourse structure phrases (e.g. "第一轮", "两层异议", "一项请求").
# Never strips factual document counts ("四份文件"/"三份文书"), clause/section numbers ("第99节"),
# or arbitrary large numeric counts ("99点异议").
_STRUCTURAL_OVERVIEW_RE = re.compile(
    r"第\s*(?:[一二三四五]|[1-5])\s*(?:轮|层|步|方面|部分)"
    r"|(?:[两兩二三四]|[2-4])\s*(?:层|步|方面)\s*(?:异议|抗辩|理由|意见|问题|主张|请求|争议|含义|安排|审查|原因)"
    r"|(?:第\s*)?[一1]\s*项\s*(?:请求|主张|异议|抗辩|意见|申请|声明|要求|事实|工作)"
)
def _numeric_claims(
    text,
    *,
    number_order=None,
    keep_one_classifiers: set[str] | frozenset[str] | None = None,
    ignore_structural: bool = False,
):
    text = normalize_money(normalize(text))
    dates, partial = set(), set()
    parts, end = [], 0
    for (start, stop), value in date_tokens(text):
        if value[0] is not None:
            dates.add(value)
        partial.add(value[1:])
        parts.append(text[end:start])
        end = stop
    parts.append(text[end:])
    remainder = " ".join(parts)
    amounts = set()
    parts = []
    end = 0
    for (start, stop), amount in monetary_tokens(remainder, sensitive=True):
        unit, val = amount
        if unit == "CNY" and not _EXPLICIT_CURRENCY_RE.search(remainder[start:stop]):
            amount = ("UNKNOWN", val)
        amounts.add(amount)
        parts.append(remainder[end:start])
        end = stop
    parts.append(remainder[end:])
    remaining = " ".join(parts)
    if ignore_structural:
        remaining = _STRUCTURAL_OVERVIEW_RE.sub(" ", remaining)
    numbers = set()
    blocked_cls = keep_one_classifiers or set()
    for match in _COUNT_OR_NUMBER.finditer(remaining):
        raw = match.group()
        if raw == "一":
            cls_match = _INDEFINITE_ONE_CLASSIFIER.match(remaining, match.end())
            if cls_match:
                cls_char = cls_match.group(0).strip()[:1]
                # Keep "一次性" as an adverbial phrase; retain countable item classifiers
                # when the source carries a non-one count in that classifier group.
                if (cls_char == "次" and remaining[match.end():].lstrip().startswith("次性")) or cls_char not in blocked_cls:
                    continue
            elif (match.start() > 0 and remaining[match.start() - 1] == "同"
                  and remaining[match.end():].lstrip().startswith("天")):
                continue
        value = raw.replace(",", "") if raw[0].isdigit() else str(chinese_number(raw))
        numbers.add(value)
        if number_order is not None:
            number_order.append(value)
    return dates, partial, amounts, numbers


# A PDF page break can separate "March 5," from "2009". Keep both verbatim
# witnesses, including the footer / ECF header that establish the boundary.
_DATE_TAIL = re.compile(r"(?P<tail>\b[A-Za-z]+\.?[ \t]+\d{1,2},[ \t]*(?:\n(?:[A-Za-z]+-\d+[ \t]+)?\d+)?)\s*\Z")
_DATE_HEAD = re.compile(r"\A\s*(?P<head>(?:Case:?[^\n]+\bPage (?P<page>\d+) of \d+[^\n]*\n)?[ \t]*(?P<year>(?:19|20)\d{2})\b)")


def _continued_dates(doc, passages):
    by_page = {}
    for key, passage in passages:
        block = doc.blocks[key]
        if block.page_start and block.page_start == block.page_end:
            by_page.setdefault(block.page_start, []).append((key, block.text, normalize(passage)))
    for page, endings in by_page.items():
        for key, text, cited in endings:
            tail = _DATE_TAIL.search(text)
            if not tail or normalize(tail["tail"]) not in cited:
                continue
            for next_key, next_text, next_cited in by_page.get(page + 1, []):
                head = _DATE_HEAD.match(next_text)
                if not head or normalize(head["head"]) not in next_cited or (head["page"] and int(head["page"]) != page + 1):
                    continue
                joined = tail["tail"].split(",", 1)[0] + ", " + head["year"]
                for _, value in date_tokens(joined):
                    yield value, [(key, tail["tail"]), (next_key, head["head"])]


def supplemental_numeric_anchors(doc, summary, anchors, passages):
    """Locate missing numerical claims in source sentences inside verified citation bounds."""
    def claims(text):
        return {(kind, value) for kind, group in enumerate(_numeric_claims(text)) for value in group}

    missing = claims(summary) - claims(" | ".join(a["quote"] for a in anchors))
    extra = []
    seen = []
    for key, passage in passages:
        if not missing:
            break
        seen.append((key, passage))
        # Keep abbreviated month names attached to the day ("Oct.\n17, 2012").
        for sentence in _SENTENCE_BREAK.split(passage):
            found = missing & claims(sentence)
            if found:
                extra.append({"doc_id": doc.doc_id, "block_id": key, "quote": sentence.strip()})
                missing -= found
            if not missing:
                break
    if any(kind == 0 for kind, _ in missing):
        for value, pair in _continued_dates(doc, seen):
            if (0, value) in missing:
                extra.extend({"doc_id": doc.doc_id, "block_id": key, "quote": quote} for key, quote in pair)
                missing.difference_update({(0, value), (1, value[1:])})
    return [] if missing else extra


_PARTY_ROLES = {"client", "counterparty", "opponent", "claimant", "respondent", "plaintiff", "defendant",
                "客户", "对方", "原告", "被告", "相对方"}


def _party_statement(doc, parties):
    if _PARTY_LETTER.search(f"{doc.title} {doc.metadata.get('Subject', '')}"):
        return True
    if "From" not in doc.metadata and not doc.title.lower().endswith((".eml", ".msg")):
        return False
    sender = normalize(str(doc.metadata.get("From") or doc.author or ""))
    identities = {sender, *parseaddr(sender)} - {""}
    return any(
        (p.is_client or p.role.lower() in _PARTY_ROLES)
        and any(normalize(name) in identities for name in [p.name, *p.aliases])
        for p in parties.values()
    )


_NO_NOTICE = re.compile(
    r"(?:从未|未曾|没有|并未|未)(?:向[^，。；\n]{1,12})?(?:发出|发送|寄出|送达)(?:任何|书面|该)?通知"
    r"|通知(?:从未|没有|并未|未)(?:发出|发送|寄出|送达)"
    r"|\b(?:no (?:written )?notice (?:was |has been )?(?:sent|issued|served|given)"
    r"|(?:never|did not) (?:send|issue|serve|give) (?:any |a )?(?:written )?notice"
    r"|notice (?:was (?:not|never)|has (?:not|never) been) (?:sent|issued|served|given))\b", re.I)
_UNCERTAIN = re.compile(r"(?:不能|无法|不足以|尚未)(?:据此)?(?:判断|认定|确认|证明|推断)|是否|[?？]|"
                        r"\b(?:cannot (?:conclude|confirm|determine)|unclear whether|no evidence that)\b", re.I)


def _asserts_no_notice(text):
    return any(_NO_NOTICE.search(part) and not _UNCERTAIN.search(part)
               for part in re.split(r"[。！；.!;\n]|(?<=[?？])", text))


def _express_denial(quote, text):
    # The excerpt "no notice was sent" is not a denial if the sentence starts with "we cannot confirm".
    denials = [s.strip() for s in re.split(r"(?<=[.!;?])", normalize(quote)) if _asserts_no_notice(s)]
    return bool(denials) and any(
        _asserts_no_notice(sentence) and any(s in sentence for s in denials)
        for sentence in re.split(r"(?<=[.!;?])", normalize(text))
    )


_PARTY_LEAD = re.compile(
    r"(?:(?:被申请人|申请人|原告|被告)(?:主张|声称|辩称|抗辩称|称|认为)"
    r"|\b(?:the )?(?:respondent|claimant|plaintiff|defendant) (?:allege[ds]?|argue[ds]?|contends?|contended|submitted)(?: that)?\b)"
    r"[,:\"\s]*", re.I)


def _attributed_quote(source, quote):
    """Do not discard an immediately preceding speaker label when the excerpt starts mid-sentence."""
    body, excerpt = normalize(source), normalize(quote)
    if _PARTY_LEAD.match(excerpt):
        return True
    if not _PARTY_LEAD.search(body) or excerpt not in body:
        return False
    hits = re.finditer(re.escape(excerpt), body)
    return all(any(m.end() == hit.start() for m in _PARTY_LEAD.finditer(
        body, max(0, hit.start() - 80), hit.start())) for hit in hits)


def translation_review(state):
    from ..areas.positions import conflict_id, detectors

    for diff in detectors.translation_modality(state):
        key = conflict_id(diff["kind"], diff["members"], diff["locus"])
        decision = state.positions.conflicts.get(key)
        if decision and decision.decided_by and decision.assessment == "PRESERVED":
            continue
        yield {"conflictId": key, "members": diff["members"], "sentence": int(diff["locus"]) + 1}


class EventGroundingError(LedgerInvariantError):
    """Keep the first invariant code for existing callers. Never carry rejected values."""

    def __init__(self, issues: dict[str, list[str]]):
        super().__init__(next(iter(issues)))
        self.issues = issues


def _check_event(item, citations, parties):
    texts = []
    party_letter = False
    inherited = set()
    for doc, flagged, quote, block_text in citations:
        texts.append(quote)
        bare = _numeric_claims(_ROW_NUMBER.sub("", quote))[3]
        if bare and "## Sheet: " in block_text:
            # A bare worksheet cell carries the one currency its sheet's header rows declare; otherwise none at all.
            probes = [quote] if quote in block_text else _pipe_table_matches(quote, block_text)
            if not probes:
                norm_quote = normalize(quote)
                probes = [line for line in block_text.splitlines() if norm_quote and norm_quote in normalize(line)]
            units = {table_currency(block_text, p) for p in probes}
            unit = (units.pop() if len(units) == 1 else None) or "UNKNOWN"
            inherited.update((unit, Decimal(n)) for n in bare if re.fullmatch(r"\d+(?:\.\d+)?", n))
        elif item.amount is not None and (entry := statement_amount(block_text, quote)):
            inherited.add(entry)
        subject = doc.metadata.get("Subject")
        if isinstance(subject, str):
            texts.append(subject)
        header = doc.metadata.get("Date")
        if isinstance(header, str):
            texts.append(header)
            try:
                texts.append(parsedate_to_datetime(header).date().isoformat())
            except (ValueError, TypeError, OverflowError):
                pass
        # Unverified OCR can preserve a reported allegation without upgrading it to primary evidence.
        pending_scan = item.epistemic_status == "ocr_unverified" and any(
            a.doc_id == doc.doc_id and a.quote == quote and (block := doc.blocks.get(a.block_id)) and block.ocr_unverified
            for a in item.anchors)
        party_letter |= _party_statement(doc, parties) or (not pending_scan and (
            _attributed_quote(block_text, quote) or bool(notice_account(block_text, quote))))
        if flagged and any(detect_prompt_injection(s) for s in (item.summary, item.proposition)):
            raise LedgerInvariantError("prompt_injection_in_event")
    if (item.asserted_by.strip() or item.is_party_allegation or party_letter or item.epistemic_status == "party_allegation") and not (
        item.is_party_allegation and item.epistemic_status == "party_allegation"
    ):
        raise LedgerInvariantError("invalid_epistemic_combination")
    passages = [(q, body) for _, _, q, body in citations]
    if contact_mismatch(item.summary, passages) or contact_mismatch(item.proposition, passages):
        raise LedgerInvariantError("LIT_CONTACT_DIRECTION")
    source_joined = " | ".join(texts)
    dates, partial, amounts, numbers = _numeric_claims(source_joined)
    source_cls = _classifier_counts(source_joined)
    conflicting_one_cls = {cls for cls, vals in source_cls.items() if any(v != "1" for v in vals)}
    if conflicting_one_cls & _DOCUMENT_ONE_CLASSIFIERS:
        conflicting_one_cls |= _DOCUMENT_ONE_CLASSIFIERS
    if len(item.anchors) >= 2:
        distinct_anchors = {(a.doc_id, a.block_id, normalize(a.quote)) for a in item.anchors}
        distinct_docs = {a.doc_id for a in item.anchors}
        if len(distinct_anchors) >= 2:
            numbers.add(str(len(distinct_anchors)))
        if len(distinct_docs) >= 2:
            numbers.add(str(len(distinct_docs)))
    order = []
    summary_claims = _numeric_claims(
        item.summary,
        number_order=order,
        keep_one_classifiers=conflicting_one_cls,
        ignore_structural=True,
    )
    if summary_claims[0] - dates or item.date:
        by_doc = {}
        for anchor, (doc, _, quote, _) in zip(item.anchors, citations):
            by_doc.setdefault(doc.doc_id, (doc, []))[1].append((anchor.block_id, quote))
        for doc, passages in by_doc.values():
            for value, _ in _continued_dates(doc, passages):
                dates.add(value)
                partial.add(value[1:])
    amounts |= {(u, n) for u, n in inherited if u != "UNKNOWN"}
    grounded_summary_amounts = (
        amounts
        | {(u, n) for u, n in inherited if u == "UNKNOWN"}
        | {("UNKNOWN", n) for _, n in amounts}
    )
    issues = {}
    if item.date and (item.date.year, item.date.month, item.date.day) not in dates:
        issues["event_date_not_grounded"] = ["date"]
    currency = (item.currency or "").upper()
    if item.amount is not None and not any(
        n == item.amount and (not currency or CURRENCIES.get(currency, currency) == u) for u, n in amounts
    ) and not (currency in ("", "UNKNOWN") and ("UNKNOWN", item.amount) in inherited):
        issues["event_amount_not_grounded"] = ["amount"]
    missing = []
    if not summary_claims[0] <= dates or not summary_claims[1] <= partial:
        missing.append("date")
    if not summary_claims[2] <= grounded_summary_amounts:
        missing.append("amount")
    if not summary_claims[3] <= numbers:
        missing.append("number")
    if missing:
        issues["summary_not_grounded"] = missing
    if issues:
        error = EventGroundingError(issues)
        # Expose positions in the submitted summary only, never values from the record.
        error.number_positions = [i for i, value in enumerate(order, 1) if value not in numbers]
        raise error


def ocr_warnings(text):
    return list(dict.fromkeys(re.findall(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d[\d,.]*\s*(?:万元|元|天|USD)?|不得|未|不|无|\b(?:not|never|USD|CNY)\b", text, re.I)))


def _meaningful_length(s):
    return sum(c.isalnum() for c in s)


def _norm_cell(cell: str) -> str:
    s = normalize(cell)
    while True:
        nxt = _THOUSANDS_COMMA.sub("", s)
        if nxt == s:
            return s
        s = nxt


def _has_ordered_subcolumns(slice_rows: list[list[str]], quote_rows: list[list[str]]) -> bool:
    if not quote_rows or len(slice_rows) != len(quote_rows):
        return False
    width = len(quote_rows[0])
    if width < 2 or any(len(r) != width or sum(1 for c in r if c) < 2 for r in quote_rows):
        return False
    min_cols = min(len(r) for r in slice_rows)
    if min_cols < width:
        return False
    prev = -1
    matched_cols: set[int] = set()
    for col_j in range(width):
        matched = next(
            (
                idx
                for idx in range(prev + 1, min_cols)
                if all(slice_rows[r][idx] == quote_rows[r][col_j] for r in range(len(quote_rows)))
            ),
            None,
        )
        if matched is None:
            return False
        matched_cols.add(matched)
        prev = matched
    # Whitelist approach: a pipe-table subcolumn quote may only skip empty cells or pure calendar
    # date cells (YYYY-MM-DD / YYYY/MM/DD). Skipping ANY other non-empty cell (amounts, counts, or
    # status/legal qualifiers in any language such as Disputed, Excluded, 已驳回, Not Claimed) is rejected.
    for row in slice_rows:
        for idx, cell in enumerate(row):
            if idx in matched_cols or not cell:
                continue
            if not re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", cell):
                return False
    return True


def _pipe_table_matches(raw_quote: str, raw_source: str) -> list[str]:
    """Return raw tab-separated worksheet row slices matched by a Markdown pipe-table quote."""
    if "|" not in raw_quote:
        return []
    rows = []
    for line in raw_quote.splitlines():
        if not line.strip() or re.fullmatch(r"[\s|:\-]+", line):
            continue
        cells = line.strip().removeprefix("|").removesuffix("|").split("|")
        if len(cells) < 2:
            return []
        rows.append([_norm_cell(cell) for cell in cells])
    if not rows or _meaningful_length(" ".join(cell for row in rows for cell in row)) < 4:
        return []
    source_lines = raw_source.splitlines()
    sheet = [[_norm_cell(cell) for cell in _ROW_NUMBER.sub("", line).split("\t")]
             for line in source_lines]
    exact = [
        "\n".join(source_lines[i:i + len(rows)])
        for i in range(len(sheet) - len(rows) + 1)
        if sheet[i:i + len(rows)] == rows
    ]
    if exact:
        return exact
    return [
        "\n".join(source_lines[i:i + len(rows)])
        for i in range(len(sheet) - len(rows) + 1)
        if _has_ordered_subcolumns(sheet[i:i + len(rows)], rows)
    ]


def _pipe_table_quote_matches(raw_quote: str, raw_source: str) -> bool:
    """Match a Markdown pipe-table rendering of worksheet rows against tab-separated block text."""
    return bool(_pipe_table_matches(raw_quote, raw_source))


def _optional_id(value):
    if isinstance(value, str) and value.strip().lower() in ("", "null", "none"):
        return None
    return value


def verify_write(state, op):
    item = getattr(op, "item", None)
    if item is None:
        return
    anchors = list(getattr(item, "anchors", ()))
    anchors.extend(a for pos in getattr(item, "positions", ()) for a in pos.anchors)
    anchors.extend(c.anchor for c in getattr(item, "record_cites", ()))
    citations = []
    linked = set()
    for a in anchors:
        doc = state.evidence.get(a.doc_id)
        if not doc or doc.doc_id != a.doc_id:
            doc = next((e for e in state.evidence.values() if e.doc_id == a.doc_id), None)
        if not doc:
            raise LedgerInvariantError("anchor_doc_not_found: " + a.doc_id)
        if doc.metadata.get("translation_of"):
            linked.add(doc.evidence_id)
        block = doc.blocks.get(a.block_id)
        if not block and a.block_id == "page-1" and len(doc.blocks) == 1:
            sole_id, sole_block = next(iter(doc.blocks.items()))
            if sole_id in ("body", "part-1"):
                block = sole_block
        if not block:
            raise LedgerInvariantError("anchor_block_not_found: " + a.block_id)
        quote, source = normalize(a.quote), normalize(block.text)
        if not quote or (quote not in source and not _pipe_table_quote_matches(a.quote, block.text)):
            raise LedgerInvariantError(f"anchor_quote_mismatch: {a.doc_id}/{a.block_id}: {a.quote}")
        if _meaningful_length(quote) < max(1, min(4, _meaningful_length(source))):
            raise LedgerInvariantError("anchor_quote_too_short")
        if a.page_start is not None or a.page_end is not None:
            first = a.page_start or a.page_end
            lower = block.page_start
            if lower is None and re.fullmatch(r"page-\d+", a.block_id):
                lower = int(a.block_id[5:])
            if lower is None or not lower <= first <= (a.page_end or first) <= (block.page_end or lower):
                raise LedgerInvariantError("anchor_page_out_of_range")
        if op.op == "upsert_event":
            coverage = state.coverage.get(doc.doc_id)
            entry = coverage.blocks.get(a.block_id) if coverage else None
            flagged = (entry and entry.prompt_injection_flagged) or detect_prompt_injection(block.text)
            citations.append((doc, flagged, a.quote, block.text))
    for field in ("evidence_ids", "supporting", "opposing"):
        linked.update(key for key in getattr(item, field, ()) if (doc := state.evidence.get(key))
                      and doc.metadata.get("translation_of"))
    if linked and any(review["members"][1] in linked for review in translation_review(state)):
        raise LedgerInvariantError("LIT_TRANSLATION_REVIEW_REQUIRED")
    for element in getattr(item, "elements", ()):
        for key in element.authority_ids:
            if key not in state.authorities:
                raise LedgerInvariantError("dangling_authority_ref: " + key)
    for field, records, code in (
        ("evidence_ids", state.evidence, "evidence"), ("supporting", state.evidence, "evidence"),
        ("opposing", state.evidence, "evidence"), ("fact_ids", state.chronology, "fact"),
        ("event_ids", state.chronology, "event"), ("dispute_ids", state.disputes, "dispute"),
        ("from_event_id", state.chronology, "event"), ("to_event_id", state.chronology, "event"),
        ("canonical_event_id", state.chronology, "event"), ("from_party_id", state.parties, "party"),
        ("to_party_id", state.parties, "party"), ("actors", state.parties, "party"),
        ("against", state.parties, "party"), ("trigger_event_id", state.chronology, "event"),
    ):
        values = getattr(item, field, ()) or ()
        for key in ([values] if isinstance(values, str) else values):
            if key not in records:
                raise LedgerInvariantError(f"dangling_{code}_ref: {key}")
    claim_id = _optional_id(getattr(item, "claim_id", None))
    element_id = _optional_id(getattr(item, "element_id", None))
    if op.op == "upsert_gap" and claim_id is None:
        if element_id is not None or not item.event_ids:
            raise LedgerInvariantError("An event-only gap requires event_ids and no claim element")
    elif op.op in {"upsert_element_finding", "upsert_gap"}:
        claim = state.claims.get(claim_id)
        if not claim:
            raise LedgerInvariantError("dangling_claim_ref: " + str(claim_id))
        if element_id is None:
            raise LedgerInvariantError("LIT_GAP_ELEMENT_REQUIRED")
        if not any(e.element_id == element_id for e in claim.elements):
            raise LedgerInvariantError("dangling_element_ref: " + str(element_id))
    if op.op == "upsert_claim":
        claim_texts = [item.legal_basis, item.asserted_by, *(e.text for e in item.elements)]
        if any(detect_prompt_injection(s) for s in claim_texts if isinstance(s, str) and s.strip()):
            raise LedgerInvariantError("prompt_injection_in_write")
    elif op.op == "upsert_dispute":
        dispute_texts = [item.proposition, *(p.statement for p in item.positions)]
        if any(detect_prompt_injection(s) for s in dispute_texts if isinstance(s, str) and s.strip()):
            raise LedgerInvariantError("prompt_injection_in_write")
    elif op.op == "upsert_gap":
        gap_texts = [item.description, item.suggested_source]
        if any(detect_prompt_injection(s) for s in gap_texts if isinstance(s, str) and s.strip()):
            raise LedgerInvariantError("prompt_injection_in_write")
    elif op.op == "upsert_element_finding":
        if isinstance(item.note, str) and item.note.strip() and detect_prompt_injection(item.note):
            raise LedgerInvariantError("prompt_injection_in_write")
    if op.op == "upsert_event":
        _check_event(item, citations, state.parties)
        if (_asserts_no_notice(item.summary) or _asserts_no_notice(item.proposition)) and not any(
            _express_denial(quote, text) for _, _, quote, text in citations
        ):
            incomplete = any(not d.blocks or any(b.failed_ocr for b in d.blocks.values()) for d in state.evidence.values())
            if incomplete or any(b.status in {"pending_ocr", "parse_failed"} for d in state.coverage.values()
                                 for b in d.blocks.values()):
                raise LedgerInvariantError("notice_absence_not_grounded: identify unread files and limit the finding "
                                           "to the records reviewed, or quote an express denial")
        prior = state.chronology.get(item.event_id)
        fields = {"zone", "canonical_event_id", "independent_source_count"}
        if prior and prior.model_dump(exclude=fields) != item.model_dump(exclude=fields):
            raise LedgerInvariantError("Preserve the existing event and link a separate stance with contradicts")


def fact_check_ops(state, ops, *, actor="skill:litigation"):
    draft = state.model_copy(deep=True)
    for op in BATCH.validate_python(ops):
        apply_op(draft, op, actor)
    return draft


def supported_chronology(view):
    return {k: e for k, e in view.chronology.items()
            if not e.asserted_by.strip() and not e.is_party_allegation and e.epistemic_status != "party_allegation"}
