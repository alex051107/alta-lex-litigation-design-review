"""Source excerpt: biz/tabular_review/task_executor.py (lines 1060-1150, commit 4cea1120e)
Shows compiled-block fallback and TABULAR_NO_SOURCE_BLOCKS failure instead of fake completed empty cells."""

                block_count=context["block_count"],
                char_count=context["char_count"],
                query=query,
                folder_type=root_folder_type,
                source_evidence=source_evidence,
                diagnostics=diagnostics,
                max_results=0,
            )
            strategy = "knowledge_react_batch" if len(column_payloads) > 1 else "knowledge_react"
            if diagnostics.get("retrieval_error"):
                raise RuntimeError(
                    f"Knowledge ReAct retrieval failed: {diagnostics['retrieval_error']}"
                )
            if not evidence and usable_source_blocks:
                fallback_max_chars = max(int(getattr(settings, "TABULAR_FULL_TEXT_MAX_CHARS", 50000) or 50000), 120000)
                evidence = self._select_compiled_fallback_blocks(usable_source_blocks, max_chars=fallback_max_chars)
                fallback_count = len(evidence)
                strategy = "source_blocks_batch_fallback" if len(column_payloads) > 1 else "source_blocks_fallback"
                diagnostics["fallback_from_no_recall"] = True

        raw_count = int(diagnostics.get("rag_raw_count", 0) or 0)
        filtered_count = int(diagnostics.get("file_id_filtered_count", 0) or 0)
        context_candidate_count = int(diagnostics.get("context_candidate_count", 0) or 0)
        unique_block_count = int(diagnostics.get("unique_block_count", 0) or 0)
        unique_char_count = int(diagnostics.get("unique_char_count", 0) or 0)
        if use_all_blocks or fallback_count:
            context_candidate_count = len(evidence)
            unique_block_count = len(evidence)
            unique_char_count = sum(len(item.get("content") or "") for item in evidence)
        no_recall_reason = "none"
        if not evidence:
            if not usable_source_blocks:
                no_recall_reason = "no_source_blocks"
            else:
                no_recall_reason = (
                    "file_id_filtered_empty"
                    if raw_count > 0 and filtered_count == 0
                    else "knowledge_react_empty"
                )
        logger.info(
            "[TabularReview] event=batch_retrieval_finished session_id=%s task_id=%s review_file_id=%s file_id=%s "
            "cell_ids=%s column_ids=%s column_count=%s strategy=%s query_length=%s rag_raw_count=%s "
            "file_id_filtered_count=%s fallback_count=%s final_evidence_count=%s duration_ms=%s "
            "context_candidate_count=%s unique_block_count=%s unique_char_count=%s "
            "no_recall_reason=%s retrieval_error=%s",
            session_id,
            task_id,
            row_id,
            file_id,
            list(cell_ids_by_column.values()),
            list(cell_ids_by_column),
            len(column_payloads),
            strategy,
            0 if use_all_blocks else len(query),
            raw_count,
            filtered_count,
            fallback_count,
            len(evidence),
            _elapsed_ms(started_at),
            context_candidate_count,
            unique_block_count,
            unique_char_count,
            no_recall_reason,
            diagnostics.get("retrieval_error") or "none",
        )
        if not evidence:
            logger.info(
                "[TabularReview] event=batch_no_recall session_id=%s task_id=%s review_file_id=%s "
                "file_id=%s cell_ids=%s column_ids=%s reason=%s",
                session_id,
                task_id,
                row_id,
                file_id,
                list(cell_ids_by_column.values()),
                list(cell_ids_by_column),
                no_recall_reason,
            )
            self._write_empty_results(
                task_id,
                cell_ids_by_column,
                column_payloads,
                error_code=ERROR_NO_SOURCE_BLOCKS,
                error_message="未找到可用于提取的已编译文本块",
            )
            return None

        evidence_by_column = {column["column_id"]: evidence for column in column_payloads}
        evidence_coverage = _build_evidence_coverage(
            use_all_blocks=use_all_blocks or (fallback_count > 0 and len(evidence) >= len(usable_source_blocks)),
            total_block_count=context["block_count"],
            provided_block_count=len(evidence),
