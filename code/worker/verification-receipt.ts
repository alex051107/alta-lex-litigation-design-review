// Objective litigation review verification receipt derived strictly from runtime
// child-run records and persisted tool/notice events. Never parses or trusts
// model-authored prose verdicts (e.g. "VERDICT: PASS"), which are vulnerable to
// exhibit prompt injection.

import { artifactLineage } from "../../domain/mandate.ts";
import type { RunItem, RunItemEvent } from "../../domain/run-items.ts";
import type { RunRecord } from "../../domain/runs.ts";
import type { HostContext } from "../host-context.ts";

export const PRIMARY_SOURCE_READ_TOOL_NAMES = ["file_read", "docx_read", "file_compare"] as const;
export const SOURCE_READ_TOOL_NAMES = ["file_read", "docx_read", "artifact_read", "file_compare"] as const;

export type SourceReadToolName = (typeof SOURCE_READ_TOOL_NAMES)[number];

const PRIMARY_SOURCE_READ_TOOL_SET: ReadonlySet<string> = new Set(PRIMARY_SOURCE_READ_TOOL_NAMES);
const SOURCE_READ_TOOL_SET: ReadonlySet<string> = new Set(SOURCE_READ_TOOL_NAMES);

const INCOMPLETE_REVIEW_MARKER = /(?<![A-Z0-9_])(?:PARTIAL_REVIEW|UNABLE_TO_DETERMINE)(?![A-Z0-9_])/g;
const NEGATED_INCOMPLETE_PREFIX = /\b(?:no|not(?:\s+a)?|without|zero|avoid(?:ing)?|never)\s+$/i;

const CLIPPED_TARGET_PATTERNS: readonly RegExp[] = [
	/"fileId"\s*:\s*"([^"\\]+)"/g,
	/"artifactId"\s*:\s*"([^"\\]+)"/g,
	/"left"\s*:\s*"([^"\\]+)"/g,
	/"right"\s*:\s*"([^"\\]+)"/g,
	/"leftFileId"\s*:\s*"([^"\\]+)"/g,
	/"rightFileId"\s*:\s*"([^"\\]+)"/g,
	/"baseFileId"\s*:\s*"([^"\\]+)"/g,
	/"targetFileId"\s*:\s*"([^"\\]+)"/g,
];

const TARGET_FIELD_NAMES = [
	"fileId",
	"artifactId",
	"left",
	"right",
	"leftFileId",
	"rightFileId",
	"baseFileId",
	"targetFileId",
	"reviewTarget",
] as const;

export type LitigationReviewPacketKind = "internal_analysis" | "review";

export type VerificationRejectionReason =
	| "not_settled_success"
	| "handed_back"
	| "partial_or_undetermined"
	| "no_source_read"
	| "missing_draft_anchor"
	| "unreviewed_draft_expansion";

export type LitigationVerificationReceipt = {
	readonly reviewRunId: string;
	readonly packetKind: LitigationReviewPacketKind;
	readonly packetId: string;
	readonly status: RunRecord["status"];
	readonly handedBack: boolean;
	readonly partialReview: boolean;
	readonly sourceReadCalls: number;
	readonly inspectedFileIds: readonly string[];
	readonly reviewedDraftHash: string | undefined;
	readonly verified: boolean;
	readonly rejectionReasons: readonly VerificationRejectionReason[];
};

function nonEmptyString(value: unknown): string | undefined {
	return typeof value === "string" && value.trim() !== "" ? value.trim() : undefined;
}

function isEligibleReviewPacketKind(kind: unknown): kind is LitigationReviewPacketKind {
	return kind === "internal_analysis" || kind === "review";
}

function isRecord(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Select the latest non-superseded, non-permission-changed `review` child of `mainRunId`
 * carrying an `internal_analysis` or formal W2 `review` packet (never `evidence_read`).
 */
export function latestLitigationReviewRun(tree: readonly RunRecord[], mainRunId: string): RunRecord | undefined {
	let latest: RunRecord | undefined;
	for (const candidate of tree) {
		if (candidate.parentRunId !== mainRunId || candidate.agentId !== "review") continue;
		if (candidate.terminationReason === "superseded" || candidate.terminationReason === "permission_changed") continue;
		if (!isEligibleReviewPacketKind(candidate.mandate?.litigation?.packet?.kind)) continue;
		if (latest !== undefined) {
			const latestHasTs = typeof latest.issuedAtMs === "number" && Number.isFinite(latest.issuedAtMs);
			const candidateHasTs = typeof candidate.issuedAtMs === "number" && Number.isFinite(candidate.issuedAtMs);
			if (latestHasTs && !candidateHasTs) continue;
			if (latestHasTs && candidateHasTs && candidate.issuedAtMs! < latest.issuedAtMs!) continue;
		}
		latest = candidate;
	}
	return latest;
}

type PacketDraftHashState = { readonly kind: "present"; readonly value: string } | { readonly kind: "explicit_empty" } | { readonly kind: "absent" };

function readPacketDraftHash(packet: Record<string, unknown>): PacketDraftHashState {
	if (!Object.hasOwn(packet, "draft_hash") || packet.draft_hash === undefined) {
		return { kind: "absent" };
	}
	const parsed = nonEmptyString(packet.draft_hash);
	return parsed !== undefined ? { kind: "present", value: parsed } : { kind: "explicit_empty" };
}

function draftHashFromNotice(
	data: Record<string, unknown> | undefined,
	reviewRunId: string,
	packetId: string,
	requireRunMatch: boolean,
): string | undefined {
	if (!data) return undefined;
	const childRunId = nonEmptyString(data.childRunId) ?? nonEmptyString(data.reviewRunId);
	const noticePacketId = nonEmptyString(data.packetId);
	if (requireRunMatch) {
		const matchedRun = childRunId === reviewRunId;
		const matchedPacket = packetId !== "" && noticePacketId === packetId;
		if (!matchedRun && !matchedPacket) return undefined;
	} else if (childRunId !== undefined && childRunId !== reviewRunId) {
		return undefined;
	}
	return nonEmptyString(data.draft_hash) ?? nonEmptyString(data.draftHash);
}

function findNoticeDraftHash(notices: readonly RunItemEvent[], reviewRunId: string, packetId: string, requireRunMatch: boolean): string | undefined {
	for (let i = notices.length - 1; i >= 0; i--) {
		const found = draftHashFromNotice(notices[i]?.data, reviewRunId, packetId, requireRunMatch);
		if (found !== undefined) return found;
	}
	return undefined;
}

function collectTargetsFromObject(record: Record<string, unknown>, targets: Set<string>): void {
	for (const key of TARGET_FIELD_NAMES) {
		const value = nonEmptyString(record[key]);
		if (value !== undefined) targets.add(value);
	}
}

function collectTargetsFromArgs(rawArgs: unknown, targets: Set<string>): void {
	if (isRecord(rawArgs)) {
		collectTargetsFromObject(rawArgs, targets);
		return;
	}
	if (typeof rawArgs !== "string" || rawArgs.trim() === "") return;
	try {
		const parsed: unknown = JSON.parse(rawArgs);
		if (isRecord(parsed)) {
			collectTargetsFromObject(parsed, targets);
			return;
		}
	} catch {
		// entries.ts clips serialized tool arguments at 2,000 chars; extract intact IDs from clipped JSON.
	}
	for (const pattern of CLIPPED_TARGET_PATTERNS) {
		pattern.lastIndex = 0;
		for (const match of rawArgs.matchAll(pattern)) {
			const value = nonEmptyString(match[1]);
			if (value !== undefined) targets.add(value);
		}
	}
}

const CLIPPED_ARTIFACT_ID_PATTERN = /"artifactId"\s*:\s*"([^"\\]+)"/g;

function addNormalizedArtifactId(raw: unknown, out: Set<string>): void {
	const value = nonEmptyString(raw);
	if (value === undefined) return;
	const lineage = artifactLineage(value).trim();
	if (lineage !== "") out.add(lineage);
}

function collectArtifactIdsFromArgs(rawArgs: unknown, out: Set<string>): void {
	if (isRecord(rawArgs)) {
		addNormalizedArtifactId(rawArgs.artifactId, out);
		return;
	}
	if (typeof rawArgs !== "string" || rawArgs.trim() === "") return;
	try {
		const parsed: unknown = JSON.parse(rawArgs);
		if (isRecord(parsed)) {
			addNormalizedArtifactId(parsed.artifactId, out);
			return;
		}
	} catch {
		// entries.ts clips serialized tool arguments at 2,000 chars; extract intact artifactId from clipped JSON.
	}
	CLIPPED_ARTIFACT_ID_PATTERN.lastIndex = 0;
	for (const match of rawArgs.matchAll(CLIPPED_ARTIFACT_ID_PATTERN)) {
		addNormalizedArtifactId(match[1], out);
	}
}

function extractSourceReadEvidence(
	startedEvents: readonly RunItemEvent[],
	completedEvents: readonly RunItemEvent[],
): {
	readonly sourceReadCalls: number;
	readonly primarySourceReadCalls: number;
	readonly inspectedFileIds: readonly string[];
	readonly artifactReadIds: readonly string[];
} {
	const startedByCallId = new Map<string, RunItem>();
	const startedByItemId = new Map<string, RunItem>();
	for (const event of startedEvents) {
		const it = event.item;
		if (it?.type !== "tool_call") continue;
		const callId = nonEmptyString(it.callId);
		if (callId !== undefined) startedByCallId.set(callId, it);
		const itemId = nonEmptyString(it.id);
		if (itemId !== undefined) startedByItemId.set(itemId, it);
	}

	let sourceReadCalls = 0;
	let primarySourceReadCalls = 0;
	const inspected = new Set<string>();
	const artifactReads = new Set<string>();
	for (const event of completedEvents) {
		const it = event.item;
		if (it?.type !== "tool_call") continue;
		if (typeof it.tool !== "string" || !SOURCE_READ_TOOL_SET.has(it.tool)) continue;
		if (it.status !== "ok") continue;
		sourceReadCalls++;
		if (PRIMARY_SOURCE_READ_TOOL_SET.has(it.tool)) primarySourceReadCalls++;
		const callId = nonEmptyString(it.callId);
		const itemId = nonEmptyString(it.id);
		const started =
			(callId !== undefined ? startedByCallId.get(callId) : undefined) ?? (itemId !== undefined ? startedByItemId.get(itemId) : undefined);
		if (started) {
			collectTargetsFromArgs(started.arguments, inspected);
			collectTargetsFromObject(started, inspected);
		}
		collectTargetsFromArgs(it.arguments, inspected);
		collectTargetsFromObject(it, inspected);
		if (it.tool === "artifact_read" || it.tool === "docx_read") {
			if (started) {
				collectArtifactIdsFromArgs(started.arguments, artifactReads);
				addNormalizedArtifactId(started.artifactId, artifactReads);
			}
			collectArtifactIdsFromArgs(it.arguments, artifactReads);
			addNormalizedArtifactId(it.artifactId, artifactReads);
		}
	}
	return { sourceReadCalls, primarySourceReadCalls, inspectedFileIds: [...inspected], artifactReadIds: [...artifactReads] };
}

function containsUnnegatedIncompleteMarker(text: string): boolean {
	INCOMPLETE_REVIEW_MARKER.lastIndex = 0;
	for (const match of text.matchAll(INCOMPLETE_REVIEW_MARKER)) {
		const idx = match.index ?? 0;
		const prefix = text.slice(Math.max(0, idx - 24), idx);
		if (!NEGATED_INCOMPLETE_PREFIX.test(prefix)) {
			return true;
		}
	}
	return false;
}

function hasIncompleteReviewOutput(candidate: RunRecord, completedEvents: readonly RunItemEvent[]): boolean {
	if (typeof candidate.outcome?.answer === "string" && containsUnnegatedIncompleteMarker(candidate.outcome.answer)) {
		return true;
	}
	for (let i = completedEvents.length - 1; i >= 0; i--) {
		const it = completedEvents[i]?.item;
		if (it?.type !== "agent_message" || it.superseded !== undefined) continue;
		if (typeof it.text === "string" && it.text.trim() !== "") {
			return containsUnnegatedIncompleteMarker(it.text);
		}
	}
	return false;
}

function resolveReviewedDraftHash(
	candidate: RunRecord,
	packetKind: LitigationReviewPacketKind,
	packetId: string,
	childNotices: readonly RunItemEvent[],
	mainNotices: readonly RunItemEvent[],
): string | undefined {
	const packet = candidate.mandate?.litigation?.packet;
	if (!packet || !isRecord(packet)) return undefined;

	const packetDraft = readPacketDraftHash(packet);
	if (packetDraft.kind === "present") return packetDraft.value;
	if (packetDraft.kind === "explicit_empty") return undefined;

	const fromChildNotice = findNoticeDraftHash(childNotices, candidate.runId, packetId, false);
	if (fromChildNotice !== undefined) return fromChildNotice;

	const fromMainNotice = findNoticeDraftHash(mainNotices, candidate.runId, packetId, true);
	if (fromMainNotice !== undefined) return fromMainNotice;

	// Legacy W2 formal review packets anchor on deliverable_id or draft_run_id when draft_hash is absent.
	// internal_analysis packets must always provide a non-empty draft_hash.
	if (packetKind === "review") {
		const deliverableId = nonEmptyString(packet.deliverable_id);
		if (deliverableId !== undefined) return `deliverable:${deliverableId}`;
		const draftRunId = nonEmptyString(packet.draft_run_id);
		if (draftRunId !== undefined) return `draft_run:${draftRunId}`;
	}
	return undefined;
}

export type EvaluationEvents = {
	readonly startedEvents: readonly RunItemEvent[];
	readonly completedEvents: readonly RunItemEvent[];
	readonly childNotices: readonly RunItemEvent[];
	readonly mainNotices: readonly RunItemEvent[];
};

export type VerificationContext = {
	readonly deliveredAnswerText?: string;
};

/** Pure evaluation of a candidate review child against objective runtime evidence. */
export function evaluateLitigationVerificationReceipt(
	candidate: RunRecord,
	events: EvaluationEvents,
	deliveryContext?: VerificationContext,
): LitigationVerificationReceipt | undefined {
	const packet = candidate.mandate?.litigation?.packet;
	if (!packet || !isEligibleReviewPacketKind(packet.kind)) return undefined;

	const packetKind = packet.kind;
	const packetId = nonEmptyString(packet.id) ?? "";
	const handedBack =
		(candidate.outcome?.handback !== undefined && candidate.outcome?.handback !== null) ||
		events.completedEvents.some((event) => event.item?.type === "tool_call" && event.item.tool === "handback" && event.item.status === "ok");
	const partialReview = hasIncompleteReviewOutput(candidate, events.completedEvents);
	const { sourceReadCalls, primarySourceReadCalls, inspectedFileIds, artifactReadIds } = extractSourceReadEvidence(events.startedEvents, events.completedEvents);
	const reviewedDraftHash = resolveReviewedDraftHash(candidate, packetKind, packetId, events.childNotices, events.mainNotices);

	const rejectionReasons: VerificationRejectionReason[] = [];
	if (candidate.status !== "settled_success") rejectionReasons.push("not_settled_success");
	if (handedBack) rejectionReasons.push("handed_back");
	if (partialReview) rejectionReasons.push("partial_or_undetermined");
	// For internal_analysis, require at least one primary source read (file_read/docx_read/file_compare),
	// not merely artifact_read of Main's own draft. Formal W2 review may inspect saved artifacts directly.
	const requiredReads = packetKind === "internal_analysis" ? primarySourceReadCalls : sourceReadCalls;
	if (requiredReads < 1) rejectionReasons.push("no_source_read");
	if (reviewedDraftHash === undefined) rejectionReasons.push("missing_draft_anchor");

	// Prevent stub-review bypass on internal_analysis when the draft was not provided inline (<600
	// non-whitespace chars):
	// - If anchored to an explicit saved artifact, require Review to have actually inspected one of
	//   the anchored artifact lineages (or any artifact on legacy packets lacking reviewed_artifact_ids).
	// - If unanchored, reject large (>3,000 char) unreviewed answer expansions so checkMainAnswer runs.
	const reviewedDraftChars = typeof packet.reviewed_draft_chars === "number" ? packet.reviewed_draft_chars : undefined;
	if (packetKind === "internal_analysis" && (reviewedDraftChars ?? 0) < 600) {
		if (packet.reviewed_artifact_anchored === true) {
			const expectedArtifactIds = Array.isArray(packet.reviewed_artifact_ids)
				? packet.reviewed_artifact_ids
						.map((id) => (typeof id === "string" ? artifactLineage(id).trim() : ""))
						.filter((id) => id !== "")
				: [];
			const inspectedAnchoredArtifact =
				expectedArtifactIds.length > 0
					? artifactReadIds.some((readId) => expectedArtifactIds.includes(readId))
					: artifactReadIds.length > 0;
			if (!inspectedAnchoredArtifact) {
				rejectionReasons.push("unreviewed_draft_expansion");
			}
		} else if (
			reviewedDraftChars !== undefined &&
			reviewedDraftChars > 0 &&
			typeof deliveryContext?.deliveredAnswerText === "string"
		) {
			const deliveredCompactLen = deliveryContext.deliveredAnswerText.replace(/\s+/g, "").length;
			if (deliveredCompactLen > 3_000) {
				rejectionReasons.push("unreviewed_draft_expansion");
			}
		}
	}

	return {
		reviewRunId: candidate.runId,
		packetKind,
		packetId,
		status: candidate.status,
		handedBack,
		partialReview,
		sourceReadCalls,
		inspectedFileIds,
		reviewedDraftHash,
		verified: rejectionReasons.length === 0,
		rejectionReasons,
	};
}

/**
 * Compute the objective verification receipt for the latest eligible litigation review
 * child of `mainRunId`, or `undefined` when none exists.
 */
export async function computeLitigationVerificationReceipt(
	host: Pick<HostContext, "events">,
	tree: readonly RunRecord[],
	mainRunId: string,
	deliveryContext?: VerificationContext,
): Promise<LitigationVerificationReceipt | undefined> {
	const candidate = latestLitigationReviewRun(tree, mainRunId);
	if (candidate === undefined) return undefined;

	const [completedEvents, startedEvents] = await Promise.all([
		host.events.eventsOfType(candidate.runId, "item.completed"),
		host.events.eventsOfType(candidate.runId, "item.started"),
	]);

	const packet = candidate.mandate?.litigation?.packet;
	const packetDraft = packet && isRecord(packet) ? readPacketDraftHash(packet) : { kind: "absent" as const };
	let childNotices: readonly RunItemEvent[] = [];
	let mainNotices: readonly RunItemEvent[] = [];
	if (packetDraft.kind === "absent") {
		childNotices = await host.events.eventsOfType(candidate.runId, "run.notice");
		const packetId = nonEmptyString(packet?.id) ?? "";
		if (findNoticeDraftHash(childNotices, candidate.runId, packetId, false) === undefined) {
			mainNotices = await host.events.eventsOfType(mainRunId, "run.notice");
		}
	}

	return evaluateLitigationVerificationReceipt(
		candidate,
		{
			startedEvents,
			completedEvents,
			childNotices,
			mainNotices,
		},
		deliveryContext,
	);
}

/**
 * True only when the latest non-superseded litigation `review` child of `mainRunId`
 * (`internal_analysis` or formal W2 `review`) settled cleanly with objective runtime proof
 * of primary-source inspection and a non-empty draft anchor.
 */
export async function hasVerifiedLitigationReview(
	host: Pick<HostContext, "events">,
	tree: readonly RunRecord[],
	mainRunId: string,
	deliveryContext?: VerificationContext,
): Promise<boolean> {
	const receipt = await computeLitigationVerificationReceipt(host, tree, mainRunId, deliveryContext);
	return receipt?.verified === true;
}
