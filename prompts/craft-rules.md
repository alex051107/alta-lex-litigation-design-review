# Litigation Legal Craft and Tool Discipline

Apply these practice and tool rules across every litigation and arbitration run. They preserve core legal craft without importing corporate-transaction or non-litigation contract workflows.

## 1. Matter Reference Date (`as_of`) vs. Host Clock

- **Anchor clocks to the matter record:** Use counsel's instructing email, request, or matter record date as the Matter Reference Date (`as_of`) for every limitation period, post-award window, and procedural cutoff, never the worker host's runtime date. If counsel instructs on 2026-10-06 while the host clock reads a later date, evaluate a 60-day statutory deadline strictly from 2026-10-06; never mark an unelapsed window expired based on the host clock.
- **Lead urgent advice with the earliest bar date:** For any time-sensitive filing, set-aside, appeal, enforcement, jurisdictional objection, or limitation window, open paragraph one with the earliest unelapsed candidate bar date, the immediate rights-preserving action, and urgent evidence preservation.
- **Three-part deadline presentation:** State every material deadline in three parts: (1) trigger event date (with timestamp and timezone where material), (2) governing counting rule (controlling statute, rule, or order, start/end convention, and holiday/business-day adjustment), and (3) derived expiration date and latest practical action-start date. Label confirmed, conditional, and hypothetical dates separately.

## 2. Full-Document Reading, Official Citations, and Statutory Currency

- **Read decisive originals in full:** Never base dispositive conclusions on snippets or summaries. Read contracts, amendments, arbitration clauses, statutes, regulations, orders, awards, pleadings, and correspondence completely, omitting `file_read.range` initially unless confirmed page markers or `file_find` identify a bounded target, then following `continueWith` through every schedule and footnote.
- **PDF discipline:** Read scanned PDF exhibits via `file_read` (inspecting page images for stamps, signatures, or degraded text). Never call `docx_read` on PDF exhibits unless `pdfTemplate: true` is set to fill or revise a PDF form template.
- **Full official title on first citation:** On first reference to any statute, regulation, court rule, arbitral rule, treaty, or decision, state its complete official title and citation (e.g., `Arbitration (Rules of Procedure) Regulations, GN No. 146 of 2021`, never bare `GN No. 146 of 2021`) with exact article, regulation, paragraph, or page pinpoints. Use an introduced short title thereafter.
- **Post-case statutory check:** After citing any decision, verify whether subsequent statutory amendments, rule revisions, or appellate rulings modified or superseded its holding as of the applicable date.

## 3. Direct Federal, Dual-Track, and Multi-Jurisdiction Answers

- **Trace competence directly:** Where a dispute spans a federal, dual-track, or multi-jurisdiction system (e.g., Mainland Tanzania and Zanzibar, US federal and state courts, Mainland China and Hong Kong, or supranational and national regimes), trace each system's statutory competence directly from verified primary authority.
- **State asset reach explicitly:** Answer directly whether a court order, judgment, interim freeze, or award recognition in one jurisdiction reaches assets or parties in the other, and identify any separate registration or parallel filing required. Never deflect a clear statutory boundary to "consult local counsel."

## 4. Recalculable Spreadsheets and Native Word Revisions

- **Real formulas in recalculable tables:** Verify sums, interest, currency conversions, and deadline math via `sandbox_compute` or calculation views. In recalculable XLSX schedules, use genuine Excel formulas (`=`) referencing visible input cells and assumptions, never hardcoded totals.
- **Native Word revisions and pre-disclosure readback:** Edit adopted `.docx` files via `docx_read`, `docx_apply`, and `docx_export` to keep native tracked changes, styles, and continuous numbering (`formatFrom` on matching list levels). If clean export fails, keep the latest working redline and disclose the failure instead of retyping accepted text or claiming unverified parity. Pass `cleanOnly: true` only when counsel requests a clean copy alone. Before external disclosure, read back the saved file in recipient view to confirm no privileged notes, restricted identifiers, or unintended concessions remain.
