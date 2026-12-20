"""Source excerpts from commit 4cea1120e showing pre-retrieval Zone 4/5 exclusion & whitelist verification."""

# --- Part 1: assistant_v2/backend/application/tools/knowledge.py (lines 231-305) ---
def knowledge_search(db: Session, run: dict, args: dict) -> dict:
    mandate = run.get("mandate") or {}
    query = str(args.get("query") or "").strip()
    if not query:
        return result("缺少检索词。", is_error=True)
    project_kbs = [str(kb) for kb in mandate.get("knowledgeBases") or []]
    temporary_kbs = [str(kb) for kb in mandate.get("temporaryKnowledgeBases") or []]
    wanted = args.get("knowledgeBaseIds") or [*project_kbs, *temporary_kbs]
    allowed = [
        str(kb)
        for kb in wanted
        if str(kb) in [*project_kbs, *temporary_kbs] and not denies(mandate, "knowledge_base", str(kb))
    ]
    try:
        top_k = max(1, min(20, int(args.get("topK") or 8)))
    except (TypeError, ValueError):
        return result("topK 必须是数字。", is_error=True)

    project_id = str(mandate.get("projectId") or "")
    # The general knowledge tool always searches both sources available to the
    # Run.  Callers distinguish them through ``sourceScope``; focused Library
    # work uses the dedicated Library tools.
    currently_authorized = set(_authorized_ids(db, run))
    library_ids = [kb for kb in allowed if kb in project_kbs and kb in currently_authorized]
    temporary_ids = [kb for kb in allowed if kb in temporary_kbs and kb not in project_kbs]
    restrictions = litigation_hooks.build_knowledge_search_restrictions(db, run, project_id, library_ids)
    library_ids = restrictions.library_ids
    materials = permissions.materials()
    try:
        if restrictions.has_exclusions:
            project_hits = (
                []
                if restrictions.project_all_denied or not project_id
                else materials.recall(
                    project_id,
                    [],
                    query,
                    top_k,
                    **({"exclude_file_ids": restrictions.project_excluded_ids} if restrictions.project_excluded_ids else {}),
                )
            )
            library_hits = (
                materials.recall(
                    None,
                    library_ids,
                    query,
                    top_k,
                    **({"exclude_file_ids": restrictions.kb_excluded_ids} if restrictions.kb_excluded_ids else {}),
                )
                if library_ids
                else []
            )
            hits = list(project_hits) + list(library_hits)
            temporary_hits = materials.recall(None, temporary_ids, query, top_k) if temporary_ids else []
        else:
            hits = materials.recall(project_id or None, library_ids, query, top_k)
            temporary_hits = materials.recall(None, temporary_ids, query, top_k) if temporary_ids else []
    except TypeError:
        if not (restrictions.project_excluded_ids or restrictions.kb_excluded_ids):
            raise
        logger.warning(
            "[AssistantV2 knowledge_search] Retrieval adapter does not support pre-retrieval exclude_file_ids; failing closed",
            exc_info=True,
        )
        return result(
            "当前检索服务不支持在检索前排除受限材料，为防止越权泄露已中止本次检索。请改用 file_read 或 file_find 查阅已获授权的材料。",
            data={
                "code": "LIT_PREFILTER_UNSUPPORTED",
                "excludedCount": len(restrictions.project_excluded_ids | restrictions.kb_excluded_ids),
            },
            is_error=True,
        )
    delegated_by_knowledge_file = {
        str(ref.get("knowledgeFileId")): ref
        for ref in mandate.get("files") or []

# --- Part 2: assistant_v2/backend/infrastructure/v1/bridge.py (lines 1156-1296) ---
def _verify_whitelist_items(items: Any, excluded: set[str], allowed_file_ids: list[str]) -> list[dict]:
    if not isinstance(items, list):
        raise PermissionError("Retrieval facade returned a non-list payload under exclusion")
    allowed_keys = {key for fid in allowed_file_ids for key in _file_id_keys(fid) if key}
    verified: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            raise PermissionError("Retrieval facade returned an invalid item under exclusion")
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        fid = str(
            item.get("file_id")
            or item.get("fileId")
            or metadata.get("file_id")
            or metadata.get("fileId")
            or ""
        ).strip()
        full_key, base_key = _file_id_keys(fid)
        if (
            not fid
            or is_excluded_file_id(fid, excluded)
            or (full_key not in allowed_keys and base_key not in allowed_keys)
        ):
            raise PermissionError("Retrieval facade violated pre-retrieval file exclusion")
        verified.append(item)
    return verified


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def retrieve_project(
    project_id: str,
    query: str,
    *,
    max_results: int,
    db: Any,
    exclude_file_ids: set[str] | None = None,
) -> list[dict]:
    excluded = normalize_excluded_file_ids(exclude_file_ids)
    from biz.knowledge.facade import get_project_facade

    if excluded:
        folder_type, allowed_file_ids = _allowed_folder_file_ids(db, project_id, excluded)
        if not folder_type or not allowed_file_ids:
            return []
        try:
            facade = get_project_facade()
            retrieve_fn = getattr(facade, "retrieve", None)
            if callable(retrieve_fn) and _accepts_kwarg(retrieve_fn, "file_ids"):
                kwargs: dict[str, Any] = {
                    "max_results": max_results,
                    "db": db,
                    "file_ids": allowed_file_ids,
                }
                if _accepts_kwarg(retrieve_fn, "mode"):
                    kwargs["mode"] = "base"
                items = list(retrieve_fn(project_id, query, **kwargs) or [])
                if items:
                    return _verify_whitelist_items(items, excluded, allowed_file_ids)
        except PermissionError:
            raise
        except Exception:
            logger.warning(
                "[AssistantV2] Project whitelist semantic retrieval unavailable; using pre-filtered lexical fallback",
                exc_info=True,
            )
        return retrieve_knowledge_blocks_fallback(
            project_id,
            query,
            max_results=max_results,
            db=db,
            exclude_file_ids=excluded,
        )

    return list(get_project_facade().retrieve(project_id, query, max_results=max_results, db=db) or [])


def retrieve_knowledge_base(
    kb_id: str,
    query: str,
    *,
    max_results: int,
    db: Any,
    exclude_file_ids: set[str] | None = None,
) -> list[dict]:
    excluded = normalize_excluded_file_ids(exclude_file_ids)
    from biz.knowledge.facade import get_knowledge_facade

    if excluded:
        folder_type, allowed_file_ids = _allowed_folder_file_ids(db, kb_id, excluded)
        if not folder_type or not allowed_file_ids:
            return []
        try:
            facade = get_knowledge_facade()
            if folder_type == "tempKb":
                aretrieve_fn = getattr(facade, "aretrieve", None)
                if callable(aretrieve_fn) and _accepts_kwarg(aretrieve_fn, "file_ids"):
                    kwargs: dict[str, Any] = {
                        "max_results": max_results,
                        "db": db,
                        "type": "tempKb",
                        "file_ids": allowed_file_ids,
                        "timeout": 120,
                    }
                    if _accepts_kwarg(aretrieve_fn, "mode"):
                        kwargs["mode"] = "base"
                    items = list(run_coroutine(aretrieve_fn, kb_id, query, **kwargs) or [])
                    if items:
                        return _verify_whitelist_items(items, excluded, allowed_file_ids)
            else:
                retrieve_fn = getattr(facade, "retrieve", None)
                if callable(retrieve_fn) and _accepts_kwarg(retrieve_fn, "file_ids"):
                    kwargs = {
                        "max_results": max_results,
                        "db": db,
                        "file_ids": allowed_file_ids,
                    }
                    if _accepts_kwarg(retrieve_fn, "mode"):
                        kwargs["mode"] = "base"
                    items = list(retrieve_fn(kb_id, query, **kwargs) or [])
                    if items:
                        return _verify_whitelist_items(items, excluded, allowed_file_ids)
        except PermissionError:
            raise
        except Exception:
            logger.warning(
                "[AssistantV2] Knowledge-base whitelist semantic retrieval unavailable; using pre-filtered lexical fallback",
                exc_info=True,
            )
        return retrieve_knowledge_blocks_fallback(
            kb_id,
            query,
            max_results=max_results,
            db=db,
