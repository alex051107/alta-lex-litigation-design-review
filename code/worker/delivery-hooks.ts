// Litigation-focused delivery hooks extracted from shared delivery-check.ts and settlement.ts:
//   1. Shell-answer pointer guard: blocks short replies that defer the deliverable to an earlier turn
//      ("全文见上一条回复", "详见上文") without delivering a substantive body or artifact.
//   2. Delta-patch rewrite guard: intercepts an advisory delivery_check repair that collapses a
//      complete preceding draft into a short incremental patch ("前答继续适用，仅更新…").
//   3. Advisory draft recovery: restores the complete preceding draft at settlement if an advisory
//      repair times out or still collapses into a short delta patch.

import type { SubmissionRecord } from "@earendil-works/pi-durable";
import type { RunItem } from "../../domain/run-items.ts";
import type { TerminationReason } from "../../domain/run-state.ts";
import type { DeliveryDiagnostic, RunRecord } from "../../domain/runs.ts";
import type { ActiveRun, EventsPort, HostContext } from "../host-context.ts";
import { languageReminder, type OtherLanguage, writtenLanguage } from "../language.ts";
import { isLitigationMandate } from "../litigation-profile.ts";
import { renderPromptSection } from "../prompt-loader.ts";

const DELTA_REWRITE_PREFIX = "delivery_check:delta_rewrite:";
const PRIOR_TURN_SHELL_MAX_CHARS = 2_500;
const UPWARD_POINTER_SHELL_MAX_CHARS = 1_500;

export const DELTA_PATCH_MIN_PRIOR_CHARS = 2_000;
export const DELTA_PATCH_MAX_LENGTH_RATIO = 0.6;
export const DELTA_PATCH_MIN_DROPPED_CHARS = 1_000;

const PRIOR_TURN_POINTER_PATTERNS: readonly RegExp[] = [
	/(?:全文|完整(?:正文|稿|版|内容|文本|起诉状|诉状|文书|答复|报告|意见|备忘录)|正文|成稿|草稿|详文).{0,14}(?:见|请见|详见|参阅|参见|参看|已(?:在|于)).{0,14}(?:上一(?:条|轮|次)|前(?:一)?(?:条|轮|次)|前面|刚才)(?:回复|回答|消息|对话|轮次)?/gu,
	/(?:全文|正文|完整(?:稿|版|内容)|成稿|草稿|起诉状|诉状|文书)(?:请)?(?:详)?见上一(?:条|轮|次)(?:回复|回答|消息|对话)?/gu,
	/已(?:在|于)(?:会话内|上一(?:条|轮|次)(?:回复|回答|消息)?中?)(?:完整)?(?:起草完毕|起草完成|给出|输出|提供|写完)[^。！？\n]{0,16}(?:见|详见|参阅|参见|不再重复|不再赘述)/gu,
	/已(?:在|于)上一(?:条|轮|次)(?:回复|回答|消息)中?(?:完整)?(?:起草完毕|起草完成|完整给出|完整输出|完整提供|给出全文|输出全文|提供全文|写完全文)/gu,
	/\b(?:full\s+text|complete\s+(?:draft|text|pleading|complaint|memo|brief|response|document)|entire\s+(?:draft|text|document))\b[^.!?\n]{0,40}\b(?:in\s+(?:my|the)\s+)?(?:previous|prior|earlier)\s+(?:reply|response|message|turn)\b/giu,
	/\b(?:see|refer\s+to)\s+(?:my\s+|the\s+)?(?:previous|prior|earlier)\s+(?:reply|response|message|turn)\s+for\s+(?:the\s+)?(?:full|complete|entire)\s+(?:text|draft|pleading|complaint|memo|brief|response|document|deliverable)\b/giu,
	/\b(?:already\s+(?:drafted|provided|written|delivered|set\s+forth))\s+(?:in\s+full\s+)?in\s+(?:my|the)\s+(?:previous|prior|earlier)\s+(?:reply|response|message|turn)\b/giu,
];

const UPWARD_POINTER_PATTERNS: readonly RegExp[] = [
	/(?:全文|完整(?:正文|稿|版|内容|起诉状|诉状|文书)|正文|成稿|草稿|已(?:起草|写完|完成|拟好)[^。！？\n]{0,10})(?:[，,\s]*)(?:详见上文|见上文|详见前文|见前文)(?!第[一二三四五六七八九十\d]+[段节条页项部]|中?的?(?:表格|损失表|附表|明细|清单|段落|条款))/gu,
	/(?:全文|正文|完整(?:稿|版|内容|文本|起诉状|诉状|文书)|成稿|草稿)[，,\s]*(?:如前所述[，,\s]*不再(?:重复|赘述|列出)|此处不再(?:重复|列出|展开|赘述))/gu,
	/\b(?:see|refer\s+to)\s+above\s+for\s+(?:the\s+)?(?:full|complete|entire)\b/giu,
];

const DELTA_PATCH_PATTERNS: readonly RegExp[] = [
	/(?:前答|上一(?:条|轮|次)(?:回复|回答|消息)|此前(?:答复|回复|回答|意见|文书|稿件)|原(?:答复|回复|稿|文书))[^。！？\n]{0,48}(?:继续适用|继续沿用|沿用|保持不变|维持不变|其余不变|依然有效|继续有效|不再重复|不再赘述)/gu,
	/(?:继续沿用|沿用前答|保留前答|维持前答|前答继续适用|前答不变)/gu,
	/其余(?:部分|内容|段落|结论|清单|文书|分析|意见)(?:均|全部|仍)?(?:保持|维持)?不变/gu,
	/(?:以下|本次|本条|此处|下面|下文)仅(?:更新|修正|修改|调整|补充|更正|修订)(?!\s*第\s*[一二三四五六七八九十\d]+\s*[条款节项])[^。！？\n]{0,36}/gu,
	/\b(?:the\s+)?(?:previous|prior|preceding|earlier)\s+(?:reply|response|answer|draft|memo|memorandum|analysis)\b[^.!?\n]{0,48}\b(?:continues?\s+to\s+apply|still\s+applies|remains?\s+(?:unchanged|valid|in\s+effect|the\s+same|applicable)|as\s+already\s+delivered)\b/giu,
	/\b(?:retain(?:ing)?|keep(?:ing)?)\s+(?:the\s+)?(?:previous|prior|preceding|earlier)\s+(?:reply|response|answer)\b/giu,
	/\b(?:updat(?:ing|e)\s+only\s+the\s+affected|only\s+(?:updat(?:ing|ed|e)|amend(?:ing|ed|s)?|revis(?:ing|ed|e)|correct(?:ing|ed|s)?|chang(?:ing|ed|e))\s+(?:the\s+)?(?:affected|following|above|below|specific))\b/giu,
	/\b(?:all\s+other|the\s+rest\s+of\s+the|remaining)\s+(?:sections?|parts?|items?|paragraphs?|conclusions?|analysis)\s+(?:remain|stay)\s+(?:unchanged|the\s+same|valid|applicable)\b/giu,
];

function collectMatches(text: string, patterns: readonly RegExp[]): string[] {
	const found: string[] = [];
	for (const pattern of patterns) {
		pattern.lastIndex = 0;
		for (const match of text.matchAll(pattern)) {
			const phrase = match[0].trim();
			if (phrase) found.push(phrase);
		}
	}
	return [...new Set(found)];
}

/** Matched shell-pointer phrases when an answer defers its substantive body without delivering an artifact. */
export function detectShellPointerAnswer(text: string, hasDeliveredOutput: boolean): string[] {
	if (hasDeliveredOutput) return [];
	const trimmed = text.trim();
	if (!trimmed || trimmed.length >= PRIOR_TURN_SHELL_MAX_CHARS) return [];
	const priorMatches = collectMatches(trimmed, PRIOR_TURN_POINTER_PATTERNS);
	if (priorMatches.length > 0) return priorMatches.slice(0, 5);
	if (trimmed.length < UPWARD_POINTER_SHELL_MAX_CHARS) {
		return collectMatches(trimmed, UPWARD_POINTER_PATTERNS).slice(0, 5);
	}
	return [];
}

function collectDeltaMatches(text: string): string[] {
	const found = collectMatches(text, DELTA_PATCH_PATTERNS);
	for (const phrase of detectShellPointerAnswer(text, false)) {
		found.push(phrase);
	}
	return [...new Set(found)].slice(0, 5);
}

/**
 * Detect a repair reply that collapsed a substantial preceding full draft into
 * a short incremental delta patch referring back to the discarded prior reply.
 */
export function detectDeltaPatchReply(priorLength: number, currentText: string): string[] {
	const trimmed = currentText.trim();
	if (!trimmed || priorLength < DELTA_PATCH_MIN_PRIOR_CHARS) return [];
	if (trimmed.length >= priorLength * DELTA_PATCH_MAX_LENGTH_RATIO) return [];
	if (priorLength - trimmed.length < DELTA_PATCH_MIN_DROPPED_CHARS) return [];
	return collectDeltaMatches(trimmed);
}

type RepairBound = {
	readonly answerKey: string;
	exhausted(): Promise<boolean>;
	notice(data: Record<string, unknown> & { notice: string }, key: string): Promise<unknown>;
};

/** One bounded repair round when Main or Drafting returns a shell pointer instead of substantive deliverable content. */
export async function shellAnswerRepair(
	run: ActiveRun,
	answer: string,
	ownArtifacts: readonly string[],
	specialistOwnsResult: boolean,
	bound: RepairBound,
	emitPublicNotice?: (data: Record<string, unknown> & { notice: string }, key: string) => Promise<boolean>,
): Promise<string | undefined> {
	if (run.agentId !== "main" && run.agentId !== "drafting") return undefined;
	const hasDeliveredOutput = ownArtifacts.length > 0 || specialistOwnsResult;
	const matched = detectShellPointerAnswer(answer, hasDeliveredOutput);
	if (matched.length === 0) return undefined;
	const scopeKey = `shell_answer_check:${run.runId}`;
	const exhausted = await bound.exhausted();
	if (exhausted) {
		const payload = {
			notice: "shell_answer_check" as const,
			result: "left",
			scopeKey,
			answerLength: answer.trim().length,
			matched,
			message: `答复包含占位指向（${matched.map((m) => `“${m}”`).join("、")}），且本轮未产出交付文件或完整正文。`,
		};
		if (emitPublicNotice) await emitPublicNotice(payload, `shell_answer_check:left:${run.runId}:${bound.answerKey}`);
		else await bound.notice(payload, `shell_answer_check:left:${run.runId}:${bound.answerKey}`);
		return undefined;
	}
	await bound.notice(
		{
			notice: "shell_answer_check",
			result: "found",
			scopeKey,
			answerLength: answer.trim().length,
			matched,
		},
		`shell_answer_check:found:${run.runId}:${bound.answerKey}`,
	);
	return [
		`Your reply defers the deliverable to an earlier message (${matched.map((m) => `"${m}"`).join(", ")}) without saving a deliverable artifact or providing the complete substantive body in this reply.`,
		"Do not point back to a previous reply or leave a placeholder summary. Output the complete substantive deliverable directly in this reply (or save and deliver the complete artifact first) before finishing.",
	].join(" ");
}

export type RecoverableDraft = {
	readonly text: string;
	readonly entryId: number;
	readonly priorArtifactCount?: number;
};

type RepairMetadata = {
	readonly advisory: boolean;
	readonly priorAnswerChars?: number;
	readonly priorArtifactCount?: number;
};

const HARD_REPAIR_SOURCES = new Set(["shell_answer_check", "research_planning"]);

/**
 * Inspect persisted delivery_check notices to determine whether this run's
 * repair round was advisory (so a repair failure or delta-patch collapse must
 * fall back to the preceding complete draft rather than discarding it).
 */
export async function deliveryRepairMetadata(
	events: Pick<EventsPort, "eventsOfType">,
	runId: string,
): Promise<RepairMetadata | undefined> {
	const notices = await events.eventsOfType(runId, "run.notice");
	const repair = notices.findLast((event) => event.data?.notice === "delivery_repair");
	const mainCheckFound = notices.some(
		(event) => event.data?.notice === "main_answer_check" && event.data?.result === "found",
	);
	const shellFound = notices.some(
		(event) => event.data?.notice === "shell_answer_check" && event.data?.result === "found",
	);
	if (!repair && !mainCheckFound) return undefined;
	const sources = Array.isArray(repair?.data?.sources)
		? repair.data.sources.filter((item): item is string => typeof item === "string")
		: [];
	const hasHardSource = sources.some((source) => HARD_REPAIR_SOURCES.has(source)) || (sources.length === 0 && shellFound);
	const priorAnswerChars = typeof repair?.data?.priorAnswerChars === "number" ? repair.data.priorAnswerChars : undefined;
	const priorArtifactCount = typeof repair?.data?.priorArtifactCount === "number" ? repair.data.priorArtifactCount : undefined;
	const advisory = !hasHardSource && (sources.length > 0 || mainCheckFound || repair !== undefined);
	return {
		advisory,
		...(priorAnswerChars === undefined ? {} : { priorAnswerChars }),
		...(priorArtifactCount === undefined ? {} : { priorArtifactCount }),
	};
}

/**
 * Recover the complete pre-repair assistant draft that `delivery_check` superseded.
 * When a delta-rewrite ran after a short patch, skip the rejected short patch and
 * keep the original full draft.
 */
export async function recoverableDeliveryCheckDraft(
	events: Pick<EventsPort, "byDedupePrefix" | "eventsOfType">,
	runId: string,
	options: { readonly requireAdvisory?: boolean } = {},
): Promise<RecoverableDraft | undefined> {
	const meta = await deliveryRepairMetadata(events, runId);
	if (options.requireAdvisory && !meta?.advisory) return undefined;

	const messages = new Map<string, RunItem>();
	for (const event of await events.byDedupePrefix(runId, "msg:")) {
		if (event.item?.type === "agent_message") {
			messages.set(event.item.id, { ...messages.get(event.item.id), ...event.item });
		}
	}
	const superseded = [...messages.values()]
		.filter(
			(it): it is RunItem & { readonly text: string; readonly entryId: number } =>
				it.superseded === "delivery_check" &&
				it.stopReason === "stop" &&
				typeof it.entryId === "number" &&
				typeof it.text === "string" &&
				it.text.trim() !== "",
		)
		.sort((a, b) => a.entryId - b.entryId);

	if (superseded.length === 0) return undefined;

	let best = superseded[0]!;
	for (const candidate of superseded.slice(1)) {
		if (detectDeltaPatchReply(best.text.trim().length, candidate.text).length > 0) continue;
		best = candidate;
	}
	return {
		text: best.text,
		entryId: best.entryId,
		...(meta?.priorArtifactCount === undefined ? {} : { priorArtifactCount: meta.priorArtifactCount }),
	};
}

/** Thin hook called from shared `delivery-check.ts` for shell-answer checking. */
export async function litigationShellAnswerHook(
	host: Pick<HostContext, "agents">,
	run: ActiveRun,
	text: string,
	answerKey: string,
	ownArtifacts: () => Promise<readonly string[]>,
	specialistOwnsResult: boolean,
	callbacks: {
		readonly exhausted: () => Promise<boolean>;
		readonly emitInternal: (data: Record<string, unknown> & { notice: string }, key: string) => Promise<boolean>;
		readonly emitPublic: (data: Record<string, unknown> & { notice: string }, key: string) => Promise<boolean>;
	},
): Promise<string | undefined> {
	if (host.agents.isRouter(run.agentId) || (run.agentId !== "main" && run.agentId !== "drafting")) return undefined;
	return shellAnswerRepair(
		run,
		text,
		await ownArtifacts(),
		specialistOwnsResult,
		{ answerKey, exhausted: callbacks.exhausted, notice: callbacks.emitInternal },
		callbacks.emitPublic,
	);
}

/** Thin hook called from shared `delivery-check.ts` when no findings remain, to catch delta-patch collapse. */
export async function litigationDeltaRewriteHook(
	events: Pick<EventsPort, "has" | "countByDedupePrefix" | "byDedupePrefix" | "eventsOfType">,
	run: ActiveRun,
	text: string,
	answerKey: string,
	mainOwnArtifacts: readonly string[] | undefined,
	language: OtherLanguage | undefined,
	emitInternal: (data: Record<string, unknown> & { notice: string }, key: string) => Promise<boolean>,
): Promise<string | undefined> {
	if (run.agentId !== "main") return undefined;
	const sameDeltaReplay = await events.has(run.runId, `${DELTA_REWRITE_PREFIX}${answerKey}`);
	const deltaSpent = !sameDeltaReplay && (await events.countByDedupePrefix(run.runId, DELTA_REWRITE_PREFIX)) >= 1;
	if (deltaSpent) return undefined;
	const meta = await deliveryRepairMetadata(events, run.runId);
	if (!meta?.advisory) return undefined;
	const priorChars =
		meta.priorAnswerChars ??
		(await recoverableDeliveryCheckDraft(events, run.runId, { requireAdvisory: true }))?.text.trim().length ??
		0;
	const currentArtifactCount = Math.max(
		mainOwnArtifacts?.length ?? 0,
		await events.countByDedupePrefix(run.runId, "artifact:"),
	);
	if (currentArtifactCount > (meta.priorArtifactCount ?? 0)) return undefined;
	const matched = detectDeltaPatchReply(priorChars, text);
	if (matched.length === 0) return undefined;
	await emitInternal(
		{
			notice: "delivery_delta_rewrite",
			priorChars,
			currentChars: text.trim().length,
			matched,
		},
		`${DELTA_REWRITE_PREFIX}${answerKey}`,
	);
	return [
		renderPromptSection("runtime/delivery.md", "delta-patch-rewrite", {
			currentChars: String(text.trim().length),
			priorChars: String(priorChars),
			matched: matched.map((m) => `"${m}"`).join(", "),
		}),
		...(language === undefined ? [] : [languageReminder(language)]),
	].join("\n\n");
}

export type RecoveredDeliveryDraftResult = {
	readonly answer: string;
	readonly answerEntryId: number;
	readonly usable?: boolean;
	readonly complete?: boolean;
	readonly termination?: TerminationReason;
	readonly warning: string;
	readonly diagnostic: DeliveryDiagnostic;
};

/**
 * Thin hook called from shared `settlement.ts`:
 * Restores a complete pre-repair Main draft if an advisory repair timed out or
 * collapsed into a short incremental delta patch.
 */
export async function recoverLitigationDeliveryDraft(
	deps: { readonly events: Pick<EventsPort, "append" | "byDedupePrefix" | "eventsOfType">; readonly sessionId: string },
	input: {
		readonly run: RunRecord;
		readonly submission: Pick<SubmissionRecord, "id" | "status" | "reason">;
		readonly reason: string | undefined;
		readonly stopping: boolean;
		readonly handedBack: boolean;
		readonly delivered: RunRecord | undefined;
		readonly usedVerifiedReview: boolean;
		readonly hasModelAnswer: boolean;
		readonly artifacts: number;
		readonly answer: string | undefined;
		readonly answerStopReason?: string;
	},
): Promise<RecoveredDeliveryDraftResult | undefined> {
	const {
		run, submission, reason, stopping, handedBack, delivered,
		usedVerifiedReview, hasModelAnswer, artifacts, answer, answerStopReason,
	} = input;
	if (run.agentId !== "main" || usedVerifiedReview || handedBack) return undefined;

	if (
		submission.status === "unanswered" &&
		!hasModelAnswer &&
		!run.cancelRequested &&
		!stopping &&
		reason !== "aborted" &&
		reason !== "withdrawn" &&
		run.terminationReason !== "permission_changed" &&
		run.terminationReason !== "superseded"
	) {
		const recovered = await recoverableDeliveryCheckDraft(deps.events, run.runId, { requireAdvisory: true });
		if (!recovered) return undefined;
		await deps.events.append(
			run.runId,
			deps.sessionId,
			{
				v: 1,
				event: "run.notice",
				data: { notice: "delivery_repair_fallback", reason: submission.reason, entryId: recovered.entryId },
				at: Date.now(),
			},
			`delivery_repair_fallback:${run.runId}:${Number(submission.id)}`,
			"internal",
		);
		return {
			answer: recovered.text,
			answerEntryId: recovered.entryId,
			usable: true,
			complete: true,
			termination: "completed",
			warning:
				writtenLanguage(recovered.text) === "zh"
					? "交付前复核返修未完成，已保留并交付复核前的完整初稿。"
					: "The pre-delivery consistency repair did not complete; the complete prior draft has been preserved and delivered.",
			diagnostic: { code: "unresolved_check", check: "main_answer_check" },
		};
	}

	if (submission.status === "done" && !delivered && answer?.trim()) {
		const prior = await recoverableDeliveryCheckDraft(deps.events, run.runId, { requireAdvisory: true });
		if (!prior || artifacts > (prior.priorArtifactCount ?? 0)) return undefined;
		const truncated = isLitigationMandate(run.mandate) && answerStopReason === "length";
		const matched = truncated ? ["stop_reason:length"] : detectDeltaPatchReply(prior.text.trim().length, answer);
		if (matched.length === 0) return undefined;
		await deps.events.append(
			run.runId,
			deps.sessionId,
			{
				v: 1,
				event: "run.notice",
				data: {
					notice: truncated ? "delivery_length_fallback" : "delivery_delta_fallback",
					entryId: prior.entryId,
					priorChars: prior.text.trim().length,
					shortAnswerChars: answer.trim().length,
					matched,
				},
				at: Date.now(),
			},
			`${truncated ? "delivery_length_fallback" : "delivery_delta_fallback"}:${run.runId}:${Number(submission.id)}`,
			"internal",
		);
		return {
			answer: prior.text,
			answerEntryId: prior.entryId,
			warning: truncated
				? (writtenLanguage(prior.text) === "zh"
					? "交付前复核返修输出达到长度上限被截断，已保留并交付复核前的完整全文。"
					: "The pre-delivery repair hit the output length limit and was truncated; the complete prior draft has been preserved and delivered.")
				: (writtenLanguage(prior.text) === "zh"
					? "交付前复核返修仅返回局部增量补丁，已保留并交付复核前的完整全文。"
					: "The pre-delivery repair returned only a partial delta patch; the complete prior draft has been preserved and delivered."),
			diagnostic: { code: "unresolved_check", check: truncated ? "delivery_repair_truncated" : "delivery_repair_delta" },
		};
	}

	return undefined;
}
