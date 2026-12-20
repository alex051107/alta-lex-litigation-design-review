"""Values that do not supply an answer to a required litigation field."""

import re
import unicodedata


_PLACEHOLDERS = {
    "未说明", "无", "暂无", "待填", "待填写", "待补充", "待定", "略", "同上", "见上", "不详", "未知",
    "空", "未定", "未确定", "同前", "如上", "待补", "暂缺", "未填", "空白", "缺", "待议", "不适用", "待确认",
    "待查", "待核实", "未提供", "暂未确定", "详见上文", "未提供修订", "修订未提供", "待补充正文", "待补写",
    "待修订", "暂未提供", "待起草", "此处略", "正文待补",
    "none", "null", "nil", "na", "tbd", "tba", "todo", "fixme", "pending", "unknown", "ditto", "sameasabove",
    "seeabove", "notapplicable", "placeholder", "placeholdertext", "notspecified", "unresolved", "unassigned",
    "notassessed", "notprovided", "notsupplied", "notyetsupplied", "notyetprovided", "revisionnotsupplied",
    "revisionnotprovided", "tobesupplied", "tobedrafted", "tobeprovided", "tobeinserted", "tobeconfirmed",
    "tobedetermined", "tobecompleted", "tobeadded", "tobefilled", "tobewritten", "tobeupdated", "tobefinalized",
    "toberevised", "tobeexpanded", "omitted", "draftnotprovided", "textnotsupplied", "textnotprovided",
    "nodraftsupplied", "norevisionsupplied", "x", "xx", "xxx", "~", "0",
}

_BARE_PARA_LABEL_RE = re.compile(
    r"^\s*(?:(?:\[\s*\d+\s*\]|\(\s*\d+\s*\)|第\s*\d+\s*段|(?:paragraph|para\.?)\s*\d+|\d+[.)])[\s:：.-]*)+",
    re.I,
)
_SECTION_PREFIX_RE = re.compile(
    r"^\s*(?:(?:section|sec\.?|§)\s*\d+[\s:：.-]+)+",
    re.I,
)

# Explicit inline drafting markers that never appear in real legal prose (never exempt even in quotes).
_EXPLICIT_INLINE_PLACEHOLDER_RE = re.compile(
    r"\b(?:revision\s+not\s+(?:supplied|provided)|no\s+(?:revision|draft)\s+(?:supplied|provided)|placeholder\s+text)\b"
    r"|\[\s*(?:tbd|tba|todo|fixme|n/a|placeholder|omitted|revision\s+not\s+(?:supplied|provided)|"
    r"to\s+be\s+(?:supplied|drafted|added|provided|inserted|completed|determined)|"
    r"(?:insert|add|enter|draft|write|complete|replace|fill|provide)\b[^\]]{0,120}|"
    r"待补充|待填|待定|待起草|未提供|此处[^\]]{0,40}|请[^\]]{0,40})\s*\]"
    r"|(?:未提供修订|修订未提供|待补充正文|待补写正文|此处待补|正文待补充)",
    re.I,
)

# Parenthetical inline markers (exempt ONLY when inside a quoted evidentiary excerpt like 'stated "Delivery: (TBD)"').
_PAREN_INLINE_PLACEHOLDER_RE = re.compile(
    r"\(\s*(?:tbd|tba|todo|fixme|n/a|placeholder|omitted|revision\s+not\s+(?:supplied|provided)|"
    r"待补充|待填|待定|待起草|未提供)\s*\)",
    re.I,
)

_DRAFT_META_SUBJECT = (
    r"(?:(?:revised|draft|new|updated|amended|proposed|remaining|further|additional|full|substantive)\s+){0,3}"
    r"(?:text|paragraph|para\.?|section|clause|argument|response|answer|analysis|draft|revision|language|"
    r"content|wording|passage|submission|body|entry|details?|statement|discussion|outline|summary)"
)

_PLACEHOLDER_STATUS = (
    r"(?:(?:is\s+)?(?:tbd|tba|todo|fixme|omitted|placeholder(?:\s+text)?|"
    r"not\s+(?:yet\s+)?(?:supplied|provided|drafted|completed|finalized|ready)|"
    r"to\s+be\s+(?:supplied|drafted|provided|inserted|completed|determined|added|filled(?:\s+in)?|written|updated|finalized|revised|expanded|confirmed)|"
    r"pending\s+(?:(?:partner|counsel|lawyer|client|internal|further|additional)\s+)?"
    r"(?:partner|counsel|lawyer|client|review|approval|input|confirmation|revision|draft|text|details|instructions?)|"
    r"n/a(?:\s*[-–—:/]\s*(?:omitted|none|empty|skipped|not\s+(?:supplied|provided)))?)"
    r"|\(\s*(?:tbd|tba|todo|fixme|n/a|placeholder|omitted|待补充|待填|待定|待起草|未提供)\s*\)"
    r"|\[\s*(?:tbd|tba|todo|fixme|n/a|placeholder|omitted|待补充|待填|待定|待起草|未提供)\s*\])"
)

# Full-value placeholder stubs only (always matched via fullmatch, never substring search).
_WHOLE_PLACEHOLDER_RE = re.compile(
    rf"(?:{_DRAFT_META_SUBJECT}(?:\s*[:：\-–—]\s*|\s+))?{_PLACEHOLDER_STATUS}"
    r"|(?:please\s+)?(?:insert|add|enter|draft|write|complete|replace|fill(?:\s+in)?|provide)\s+(?:[\w\s'-]{0,80}?)\s+here"
    r"|[\w\s,'-]{1,60}\s*(?:\(\s*(?:tbd|tba|todo|fixme|placeholder|omitted|待补充|待定)\s*\)|\[\s*(?:tbd|tba|todo|fixme|placeholder|omitted|待补充|待定)\s*\])"
    r"|\[\s*(?:tbd|tba|todo|fixme|n/a|placeholder|omitted|revision\s+not\s+(?:supplied|provided)|"
    r"to\s+be\s+(?:supplied|drafted|added|provided|inserted|completed|determined)|"
    r"(?:insert|add|enter|draft|write|complete|replace|fill|provide)\b[^\]]{0,120}|"
    r"待补充|待填|待定|待起草|未提供|此处[^\]]{0,40}|请[^\]]{0,40})\s*\]"
    r"|(?:本段|该段|此段|正文|修订(?:正文|文本|内容)?|草稿|此处)?\s*"
    r"(?:未提供(?:修订|正文)?|修订未提供|暂未提供|待补充(?:正文)?|待补写(?:正文)?|待修订|待起草|待填(?:写)?|待定|待确认|此处略|正文待补(?:充)?)",
    re.I,
)


def _strip_label(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").strip()
    stripped = _BARE_PARA_LABEL_RE.sub("", text).strip()
    if stripped != text:
        return stripped
    # Strip leading "Section 12 - " only when substantive or placeholder body follows it; keep bare "Section 12".
    sec_stripped = _SECTION_PREFIX_RE.sub("", text).strip()
    return sec_stripped if sec_stripped else text


def _is_whole_placeholder(cleaned: str) -> bool:
    normalized = cleaned.casefold()
    key = "".join(ch for ch in normalized if not ch.isspace() and ch not in "<>"
                  and not unicodedata.category(ch).startswith(("Z", "P", "Cf")))
    if not key or key in _PLACEHOLDERS:
        return True
    trimmed = cleaned.strip(' .。;；!！"“”\'‘’')
    if _WHOLE_PLACEHOLDER_RE.fullmatch(trimmed):
        return True
    # Also catch stub headers whose placeholder token itself is wrapped in quotes, e.g. 'Revised text: "TBD"'.
    dequoted = re.sub(r'[:：]\s*["“\']([^"”\']+)["”\']?\s*$', r": \1", trimmed)
    return dequoted != trimmed and bool(_WHOLE_PLACEHOLDER_RE.fullmatch(dequoted))


_QUOTED_EVIDENCE_RE = re.compile(r'"[^"\n]{1,300}"|“[^”\n]{1,300}”')


def contains_placeholder_text(value: str | None) -> bool:
    if not value or not value.strip():
        return True
    cleaned = _strip_label(value)
    if not cleaned:
        return True
    if _is_whole_placeholder(cleaned):
        return True
    if _EXPLICIT_INLINE_PLACEHOLDER_RE.search(cleaned):
        return True
    # Parenthetical "(TBD)" inside a literal evidentiary quotation (e.g., email stated "Delivery date: (TBD)")
    # is real evidence; unquoted "(TBD)" in drafted prose is still flagged.
    unquoted = _QUOTED_EVIDENCE_RE.sub(" ", cleaned)
    return bool(_PAREN_INLINE_PLACEHOLDER_RE.search(unquoted))


def has_substantive_text(value: str | None) -> bool:
    if not value or not value.strip():
        return False
    cleaned = _strip_label(value)
    if not cleaned:
        return False
    return not _is_whole_placeholder(cleaned)
