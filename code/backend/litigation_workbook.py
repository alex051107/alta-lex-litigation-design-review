"""Only an internal financial schedule can take this path. Approve and serve the same XLSX bytes."""
from datetime import datetime, timezone
from hashlib import sha256
import re

from ..domain.artifacts import DOCUMENT_DRAFT, INTERNAL_AUDIENCE, ArtifactUnavailable, ExportFormatUnavailable
from ..domain.tables import markdown_tables
from ..infrastructure.db.repositories import artifacts


def requested(args):
    gate = args.get("litigationGate")
    return (isinstance(gate, dict) and gate.get("audience") == "internal_team" and bool(gate.get("decisionId"))
            and args.get("artifactType") == "table" and args.get("deliverFormats") == ["xlsx"]
            and args.get("_reviewRecipient") in (None, "internal", "internal_team"))


_SAFE_WORKBOOK_FUNCTIONS = frozenset({
    "IF(", "SUM(", "ROUND(", "MAX(", "MIN(", "SUMPRODUCT(", "AVERAGE(",
    "DATE(", "DATEDIF(", "DAYS(", "EDATE(", "EOMONTH(", "YEAR(", "MONTH(", "DAY(",
    "IFERROR(", "ISBLANK(", "ISNUMBER(", "AND(", "OR(", "NOT(",
    "ABS(", "INT(", "FLOOR(", "CEILING(", "POWER(", "PRODUCT(",
    "SUMIFS(", "COUNTIFS(", "INDEX(", "MATCH(", "VLOOKUP(",
    "TEXT(", "LEFT(", "RIGHT(", "MID(", "CONCAT(", "LEN(",
})


def _check_formula(formula):
    """Only local arithmetic, comparisons and selected deterministic functions; no URLs, links or names."""
    from openpyxl.formula.tokenizer import Tokenizer, TokenizerError

    try:
        items = Tokenizer(formula).items
    except (TokenizerError, IndexError, ValueError) as exc:
        raise ValueError("LIT_WORKBOOK_FORMULA_INVALID") from exc
    for token in items:
        if token.type == "FUNC" and token.subtype == "OPEN":
            fn_name = token.value.upper()
            if fn_name.startswith("_XLFN."):
                fn_name = fn_name[6:]
            if fn_name not in _SAFE_WORKBOOK_FUNCTIONS:
                raise ValueError("LIT_WORKBOOK_FORMULA_INVALID")
        if token.type == "OPERAND" and token.subtype == "RANGE" and not re.fullmatch(
                r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?", token.value):
            raise ValueError("LIT_WORKBOOK_FORMULA_INVALID")
        if token.type == "OPERAND" and token.subtype == "ERROR":
            raise ValueError("LIT_WORKBOOK_FORMULA_INVALID")


def inspect(storage, version, draft):
    from .artifacts import export_document, read_markdown
    from ..infrastructure.adapters.file_text import workbook_formula_health
    from .tools.review_disclosure import exported_passages

    if (draft.audience != "internal_team" or version.native is not None or version.artifact_type != DOCUMENT_DRAFT
            or version.audience != INTERNAL_AUDIENCE):
        raise ValueError("LIT_RELEASE_REQUIRED")
    body = read_markdown(storage, version)
    if sha256(body.encode()).hexdigest() != version.content_hash:
        raise ValueError("LIT_RELEASE_FILE_CHANGED")
    formulas = []
    for name, rows in markdown_tables(body):
        if name.startswith("="):
            raise ValueError("LIT_WORKBOOK_FORMULA_INVALID")
        formulas.extend(cell for row in rows for cell in row if cell.startswith("="))
    if not formulas:
        raise ValueError("LIT_WORKBOOK_FORMULA_REQUIRED")
    for formula in formulas:
        _check_formula(formula)
    try:
        raw = export_document(storage, version, "xlsx", markdown=body).content
        cells = list(exported_passages(raw, "xlsx"))
    except (ExportFormatUnavailable, ArtifactUnavailable, OSError) as exc:
        raise ValueError("LIT_RELEASE_FILE_CHANGED") from exc
    health = workbook_formula_health(raw)
    if not health["total"] or health["errors"]:
        raise ValueError("LIT_WORKBOOK_FORMULA_INVALID")
    if [v for loc, v in cells if loc != "sheet name" and v.startswith("=")] != formulas:
        raise ValueError("LIT_RELEASE_FILE_CHANGED")
    return raw, cells + [("source", body)]


def available(db, uid, version, matter):
    """Revalidate the review, original draft and identity even for an old direct download URL."""
    from . import permissions

    meta = version.native["litigationWorkbook"]
    if not matter or matter != meta["matter"] or uid != meta["uid"]:
        return False
    if permissions.current().project_mode(db, matter, uid) not in ("read", "write"):
        return False
    source = artifacts.in_session(db, version.session_id, meta["source"])
    if not source or source.version_no != artifacts.latest_version_no(db, source.lineage_id, version.session_id):
        return False
    if version.version_no != artifacts.latest_version_no(db, version.lineage_id, version.session_id):
        return False
    state = permissions.litigation(db).read_view(matter, "internal_team")
    release = state.release
    export = release.exports.get(meta["export"])
    decision = release.decisions.get(meta["decision"])
    if not export or not decision or export.decision_id != decision.id or export.file_hash != version.native["sha256"]:
        return False
    check = release.checks.get(decision.check_id)
    return bool(check and check.target_id == source.artifact_id and check.audience == "internal_team"
                and not release.export_problem(state, decision, export.file_hash, datetime.now(timezone.utc)))
