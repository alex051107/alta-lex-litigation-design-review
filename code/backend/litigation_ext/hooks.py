"""Thin litigation hooks consumed by shared Assistant V2 backend modules.

Centralizes:
- Session repository case-project SQL predicate & optional-table fallback.
- Search tool delegation to litigation-only official/discovery engines.
- Shared Zone 4/5 memory filtering & mandate/ledger restricted file traversal
  used by ``tools/knowledge.py``, ``tools/memory.py``, ``sharing.py``, and
  ``project_detach.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Optional

from sqlalchemy import DateTime, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from ...infrastructure.db.repositories.litigation import SqlRevisionRepository, _missing_table
from ..errors import Conflict

# Version suffix regex kept aligned with tools/litigation_outbound._VER_SUFFIX
# so hooks.py stays dependency-light at import time and never creates cycles
# with application/tools/ or application/artifacts.py.
import re

_VER_SUFFIX = re.compile(r"(?:@[^@\s/]+|:(?:v\d+|h[0-9a-f]{4,}))$", re.I)


def _bare_id(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    return (_VER_SUFFIX.sub("", raw).strip() or raw).lower()

# ---------------------------------------------------------------------------
# 1. Session repository case-marker SQL hook
# ---------------------------------------------------------------------------

_SESSION_CASE_PREDICATE = (
    "EXISTS (SELECT 1 FROM assistant_v2_litigation_revisions l "
    "WHERE l.matter_id = assistant_v2_sessions.project_id)"
)


def session_case_predicate() -> str:
    """SQL predicate identifying sessions belonging to a project with litigation revisions."""
    return _SESSION_CASE_PREDICATE


def execute_session_query(db: Any, query: str, params: dict[str, Any], *, dates: bool = False):
    """Execute a session query with graceful fallback when the optional litigation table is absent."""
    def _run(sql: str):
        stmt = text(sql)
        if dates:
            stmt = stmt.columns(created_at=DateTime(), updated_at=DateTime())
        return db.execute(stmt, params)

    try:
        return _run(query)
    except (OperationalError, ProgrammingError) as exc:
        if (
            _SESSION_CASE_PREDICATE not in query
            or not _missing_table(exc)
            or "assistant_v2_litigation_revisions" not in str(exc.orig)
        ):
            raise
        return _run(query.replace(_SESSION_CASE_PREDICATE, "0"))


# ---------------------------------------------------------------------------
# 2. Search extension hook (official & discovery engines)
# ---------------------------------------------------------------------------


def resolve_search_engines(
    requested: Any,
    query: str,
    args: dict[str, Any],
    *,
    cases: bool,
    enabled: bool,
):
    from .official_search import resolve_extension_engines

    return resolve_extension_engines(requested, query, args, cases=cases, enabled=enabled)


def official_opinion(page: Any, *, enabled: bool) -> dict:
    from .official_search import official_opinion as _official_opinion

    return _official_opinion(page, enabled=enabled)


# ---------------------------------------------------------------------------
# 3. Unified file-ID normalization & mandate restriction helpers
# ---------------------------------------------------------------------------


def normalized_file_id_keys(value: object) -> tuple[str, str]:
    raw = str(value or "").strip()
    if not raw:
        return "", ""
    base = _VER_SUFFIX.sub("", raw).strip() or raw
    return raw.casefold(), base.casefold()


def normalize_id_set(values: Iterable[str]) -> set[str]:
    normalized: set[str] = set()
    for raw in values:
        full_key, base_key = normalized_file_id_keys(raw)
        if full_key:
            normalized.add(full_key)
        if base_key:
            normalized.add(base_key)
    return normalized


def matches_excluded_id(file_id: object, normalized_excluded: set[str]) -> bool:
    if not normalized_excluded:
        return False
    full_key, base_key = normalized_file_id_keys(file_id)
    if not full_key or not base_key:
        return True
    return full_key in normalized_excluded or base_key in normalized_excluded


def mandate_denied_file_ids(mandate: dict, project_id: str) -> tuple[set[str], set[str], bool, set[str]]:
    project_denied: set[str] = set()
    kb_denied: set[str] = set()
    project_all_denied = False
    kb_all_denied: set[str] = set()
    for rule in mandate.get("access") or []:
        if not isinstance(rule, dict) or rule.get("mode") != "deny":
            continue
        target = rule.get("object") or {}
        if not isinstance(target, dict):
            continue
        kind = target.get("kind")
        tid = str(target.get("id") or "").strip()
        if kind == "project":
            if tid == "*" or (project_id and tid == project_id):
                project_all_denied = True
            continue
        if kind == "knowledge_base":
            if tid:
                kb_all_denied.add(tid)
            continue
        if kind != "file" or not tid:
            continue
        kb_id = str(target.get("knowledgeBaseId") or "").strip()
        target_project = str(target.get("projectId") or "").strip()
        if tid == "*":
            if kb_id:
                kb_all_denied.add(kb_id)
            elif not target_project or not project_id or target_project == project_id:
                project_all_denied = True
            continue
        if kb_id:
            kb_denied.add(tid)
        elif not target_project or not project_id or target_project == project_id:
            project_denied.add(tid)
    return project_denied, kb_denied, project_all_denied, kb_all_denied


def extract_mandate_restricted_ids(mandate: dict, project_id: str) -> set[str]:
    """Collect restricted project/file IDs (or ``{'*'}``) from a single run Mandate."""
    blocked: set[str] = set()
    scope = mandate.get("litigation") or {}
    if isinstance(scope, dict):
        for obj in scope.get("privilegedObjects") or ():
            if not isinstance(obj, dict):
                continue
            kind = obj.get("kind")
            raw_id = str(obj.get("id") or "").strip()
            if not raw_id:
                continue
            if kind == "project" and (raw_id == "*" or raw_id.lower() == project_id.lower()):
                return {"*"}
            if kind == "file":
                if raw_id == "*":
                    return {"*"}
                blocked.add(raw_id.lower())
                blocked.add(_bare_id(raw_id))
    for rule in mandate.get("access") or ():
        if (
            isinstance(rule, dict)
            and rule.get("mode") == "deny"
            and isinstance(rule.get("object"), dict)
            and rule["object"].get("kind") == "file"
        ):
            raw_id = str(rule["object"].get("id") or "").strip()
            if raw_id == "*":
                return {"*"}
            if raw_id:
                blocked.add(raw_id.lower())
                blocked.add(_bare_id(raw_id))
    return blocked


# ---------------------------------------------------------------------------
# 4. Unified sharing / project-detach restriction guards
# ---------------------------------------------------------------------------


def assert_session_not_litigation(
    db: Any,
    session_id: str,
    project_id: Optional[str],
    *,
    message: str,
) -> None:
    from .. import litigation_entry

    if project_id and litigation_entry.session_is_litigation(db, session_id, project_id):
        raise Conflict("litigation_private", message)


def assert_session_refs_not_restricted(
    db: Any,
    *,
    project_id: Optional[str],
    mandates: Iterable[dict],
    refs: Iterable[dict],
    message: str,
) -> None:
    if not project_id or not SqlRevisionRepository(db).exists(project_id):
        return
    from ..tools.litigation_outbound import mandate_ref_is_restricted, project_restricted_file_ids

    try:
        restricted = project_restricted_file_ids(db, project_id, include_all_protective_orders=True)
    except Exception as exc:
        raise Conflict("litigation_private", message) from exc
    for mandate in mandates:
        if not isinstance(mandate, dict):
            continue
        extra = extract_mandate_restricted_ids(mandate, project_id)
        if "*" in extra:
            raise Conflict("litigation_private", message)
        restricted.update(extra)
    if restricted and any(mandate_ref_is_restricted(restricted, ref) for ref in refs if isinstance(ref, dict)):
        raise Conflict("litigation_private", message)


# ---------------------------------------------------------------------------
# 5. Unified knowledge-search & Zone 4/5 memory filtering
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeSearchRestrictions:
    litigation_restricted: bool
    project_excluded_ids: set[str]
    kb_excluded_ids: set[str]
    normalized_project_excluded: set[str]
    normalized_kb_excluded: set[str]
    project_all_denied: bool
    kb_all_denied: set[str]
    library_ids: list[str]

    @property
    def has_exclusions(self) -> bool:
        return self.project_all_denied or bool(self.project_excluded_ids) or bool(self.kb_excluded_ids)

    @property
    def project_restriction_active(self) -> bool:
        return self.litigation_restricted or self.project_all_denied or bool(self.normalized_project_excluded)

    def hit_allowed_by_restrictions(self, hit: Any, *, later: set[str]) -> bool:
        if hit.scope_kind == "project":
            if self.project_all_denied:
                return False
            if hit.file_id in later:
                return False
            if self.project_restriction_active:
                if not hit.file_id or not str(hit.file_id).strip():
                    return False
                if matches_excluded_id(hit.file_id, self.normalized_project_excluded):
                    return False
        elif hit.scope_kind == "knowledge_base":
            if "*" in self.kb_all_denied or hit.scope_id in self.kb_all_denied:
                return False
            if self.normalized_kb_excluded:
                if not hit.file_id or not str(hit.file_id).strip():
                    return False
                if matches_excluded_id(hit.file_id, self.normalized_kb_excluded):
                    return False
        return True


def build_knowledge_search_restrictions(
    db: Any,
    run: dict,
    project_id: str,
    library_ids: list[str],
) -> KnowledgeSearchRestrictions:
    from .. import litigation_entry
    from ..tools.litigation import project_retrieval_blocked, restricted_project_file_ids

    mandate = run.get("mandate") or {}
    litigation_restricted = litigation_entry.needs_file_restrictions(mandate)
    project_excluded_ids, kb_excluded_ids, project_all_denied, kb_all_denied = mandate_denied_file_ids(
        mandate, project_id
    )
    if project_retrieval_blocked(run):
        project_all_denied = True
    if litigation_restricted and not project_all_denied:
        restricted = set(restricted_project_file_ids(db, run) or ())
        if "*" in restricted:
            project_all_denied = True
            restricted.discard("*")
        project_excluded_ids |= restricted
    if "*" in kb_all_denied:
        filtered_libraries: list[str] = []
    elif kb_all_denied:
        filtered_libraries = [kb for kb in library_ids if kb not in kb_all_denied]
    else:
        filtered_libraries = list(library_ids)
    return KnowledgeSearchRestrictions(
        litigation_restricted=litigation_restricted,
        project_excluded_ids=project_excluded_ids,
        kb_excluded_ids=kb_excluded_ids,
        normalized_project_excluded=normalize_id_set(project_excluded_ids),
        normalized_kb_excluded=normalize_id_set(kb_excluded_ids),
        project_all_denied=project_all_denied,
        kb_all_denied=kb_all_denied,
        library_ids=filtered_libraries,
    )


_RESTRICTED_MEMORY_ZONE_LABELS = frozenset({
    "zone4",
    "zone_4",
    "zone-4",
    "zone5",
    "zone_5",
    "zone-5",
    "work_product",
    "privileged",
    "attorney_work_product",
})

_RESTRICTED_MEMORY_CLASSES = frozenset({
    "matter_strategy",
    "litigation_strategy",
    "settlement_floor",
    "case_strategy",
    "privilege",
    "work_product",
})


def _memory_zone_is_restricted(item: object) -> bool:
    scope = getattr(item, "scope", None) if not isinstance(item, dict) else item.get("scope")
    scope_dict = scope if isinstance(scope, dict) else {}
    raw_zones = [
        getattr(item, "zone", None) if not isinstance(item, dict) else item.get("zone"),
        getattr(item, "exposure_zone", None) if not isinstance(item, dict) else item.get("exposure_zone"),
        scope_dict.get("zone"),
        scope_dict.get("exposure_zone"),
        scope_dict.get("sensitivity"),
        scope_dict.get("memory_class"),
    ]
    for value in raw_zones:
        if value is None or value == "" or isinstance(value, bool):
            continue
        if isinstance(value, int) and value >= 4:
            return True
        text_val = str(value).strip().casefold()
        if text_val.isdigit() and int(text_val) >= 4:
            return True
        if text_val in _RESTRICTED_MEMORY_ZONE_LABELS:
            return True
    return False


def _memory_source_ids(item: object) -> list[str]:
    scope = getattr(item, "scope", None) if not isinstance(item, dict) else item.get("scope")
    scope_dict = scope if isinstance(scope, dict) else {}
    raw_sources = [
        getattr(item, "source", None) if not isinstance(item, dict) else item.get("source"),
        None if not isinstance(item, dict) else item.get("source_ref"),
        None if not isinstance(item, dict) else item.get("file_id"),
        None if not isinstance(item, dict) else item.get("fileId"),
        None if not isinstance(item, dict) else item.get("source_file_id"),
        None if not isinstance(item, dict) else item.get("sourceFileId"),
        scope_dict.get("source"),
        scope_dict.get("file_id"),
        scope_dict.get("fileId"),
        scope_dict.get("doc_id"),
        scope_dict.get("evidence_id"),
        scope_dict.get("source_file_id"),
    ]
    ids: list[str] = []
    for raw in raw_sources:
        if isinstance(raw, dict):
            for key in ("source_id", "file_id", "fileId", "doc_id", "evidence_id", "id"):
                val = str(raw.get(key) or "").strip()
                if val:
                    ids.append(val)
        elif isinstance(raw, str) and raw.strip():
            text_val = raw.strip()
            ids.append(text_val)
            if ":" in text_val:
                prefix, rest = text_val.split(":", 1)
                if prefix.strip().casefold() in {"file", "doc", "evidence", "source", "project_file"} and rest.strip():
                    ids.append(rest.strip())
    return ids


def _memory_scan_text(item: object) -> str:
    if isinstance(item, dict):
        parts = [
            str(item.get(key) or "").strip()
            for key in (
                "proposition",
                "evidence_quote",
                "evidenceQuote",
                "source_excerpt",
                "sourceExcerpt",
                "summary",
                "content",
            )
        ]
        return "\n".join(p for p in parts if p)
    return str(getattr(item, "content", "") or "").strip()


def filter_restricted_memories(
    db: Any,
    run: dict,
    items: list,
    *,
    project_id: Optional[str] = None,
    dicts_only: bool = False,
) -> list:
    """Filter Zone 4/5, restricted strategy classes, restricted source files, and privilege leaks."""
    from .. import litigation_entry, permissions
    from ..tools.litigation import project_retrieval_blocked, restricted_project_file_ids
    from ..tools.litigation_outbound import is_file_id_restricted, restricted_file_ids_for_run

    mandate = run.get("mandate") or {}
    pid = str(project_id if project_id is not None else (mandate.get("projectId") or ""))
    project_denied, _, project_all_denied, _ = mandate_denied_file_ids(mandate, pid)
    if project_retrieval_blocked(run):
        project_all_denied = True
    if project_all_denied or not items:
        return []
    needs_restrictions = litigation_entry.needs_file_restrictions(mandate)
    if not needs_restrictions and not project_denied:
        return items

    is_lit = litigation_entry.is_litigation_run(mandate)
    is_main = run.get("agentId") == "main"
    has_packet = bool((mandate.get("litigation") or {}).get("packet"))
    strict_isolation = (not is_lit) or (not is_main) or has_packet

    restricted_run_ids: set[str] = set()
    if needs_restrictions:
        restricted_run_ids.update(restricted_project_file_ids(db, run) or ())
        restricted_run_ids.update(restricted_file_ids_for_run(db, run) or ())
    if "*" in restricted_run_ids:
        return []
    excluded_ids = normalize_id_set(project_denied | restricted_run_ids)

    service = None
    view = None
    if pid and db is not None and hasattr(db, "execute"):
        scope = mandate.get("litigation") or {}
        protected = scope.get("privilegedObjects", []) if isinstance(scope, dict) else []
        try:
            service = permissions.litigation(db, protected)
            if service.active(pid):
                view = service.read_view(pid, "internal_team")
        except Exception:
            service, view = None, None

    filtered: list = []
    for item in items:
        if dicts_only and not isinstance(item, dict):
            continue
        if _memory_zone_is_restricted(item):
            continue
        if strict_isolation and isinstance(item, dict):
            cls = str(item.get("memory_class") or item.get("memoryClass") or "").strip().lower()
            if cls in _RESTRICTED_MEMORY_CLASSES:
                continue
        if excluded_ids and any(
            matches_excluded_id(sid, excluded_ids) or is_file_id_restricted(restricted_run_ids, sid)
            for sid in _memory_source_ids(item)
        ):
            continue
        body = _memory_scan_text(item)
        if body and service is not None and view is not None:
            try:
                if service.scan(view, "client", [body]).status == "BLOCK":
                    continue
            except Exception:
                if strict_isolation:
                    continue
        filtered.append(item)
    return filtered


def filter_memory_container(db: Any, run: dict, found: Any) -> Any:
    if not isinstance(found, dict):
        return found
    updated = dict(found)
    for key in ("items", "memories", "candidates"):
        if isinstance(updated.get(key), list):
            filtered = filter_restricted_memories(db, run, updated[key], dicts_only=True)
            updated[key] = filtered
            if "count" in updated and key == "items":
                updated["count"] = len(filtered)
            if "total" in updated and len(filtered) != len(found[key]):
                updated["total"] = max(0, int(updated.get("total") or 0) - (len(found[key]) - len(filtered)))
    return updated
