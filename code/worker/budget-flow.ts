// What a Ticket's budget makes its Runs do:
//
//   * Credit milestones guide the next model call at 300, 500, 1,000, 1,500 and 2,000 credits spent.
//     They preserve the selected model and allow the work required for delivery.
//   * Hard budget: enforced at safe cut points, never by truncating an in-flight model answer. The last
//     V2_BUDGET_WRAPUP_SHARE (8%) is kept for wrapping up, of the money and of the wall time. When the spent and
//     already-held amount reaches it, the wall time reaches it (110 of 120 minutes), or a guard — model calls, tool
//     calls — is used up, the Ticket wraps up (budget_hard_reached). Each Run can use at most two calls to save work
//     and deliver a final answer; the pictures of a draft exported then are still translated, for the share of the
//     wall time kept and while money is left (toolModelBlock). The request then settles with the work completed so far
//     (budget_exhausted).
//   * Credit: nothing is deducted before a request settles, so the user's balance is read now and then
//     (V2_CREDIT_CHECK_MS, 30 s) at the safe cut points — before a model call, before a tool's model call. When the
//     balance is used up (at or below what this request has already spent) the request pauses: a public
//     credit_paused notice, a card "积分余额不足，任务已暂停", every Run held at its cut point. A top-up resumes it — the
//     user's "继续" (accepted only with a balance above zero), or the balance read above the spend again —; "停止",
//     or no top-up within V2_CREDIT_PAUSE_MS (30 minutes), ends it partial with a fixed message, without another
//     model call. An unreadable balance never pauses a request (credit-pause.ts).
//   * Events: budget_hard_reached (public), budget_wrapup_call (internal);
//     credit_paused, credit_resumed and credit_stopped (public).
//
// A Ticket's state lives in its Run Record (events, the root Run's budget and continuations): a worker that takes the
// session over picks it up where it was.

import type { Model } from "@earendil-works/pi-ai";
import {
	type BudgetDimension,
	checkBudget,
	costOf,
	effectiveBudget,
	estimateCallCost,
	type RunUsage,
} from "../domain/budget.ts";
import type { CostPool } from "../domain/cost-pool.ts";
import type { Budget, RunCreditStatus } from "../domain/mandate.ts";
import { countsAsModelCall } from "../domain/picture-calls.ts";
import { isTerminal, type TerminationReason, type WaitingKind } from "../domain/run-state.ts";
import type { RunRecord } from "../domain/runs.ts";
import type { AgentRegistry, ModelChoice } from "../kernel/agents.ts";
import { modelForTask } from "../kernel/agents.ts";
import { childReserveLimits, hasChildOwnCap, litigationChildBudget, parentReserveBreach } from "../kernel/litigation/budget-policy.ts";
import { isLitigationMandate } from "../kernel/litigation-profile.ts";
import { estimateTokens } from "../kernel/model-limits.ts";
import { loadPromptSection, renderPromptSection } from "../kernel/prompt-loader.ts";
import type { EventLog } from "../store/events.ts";
import type { InteractionStore } from "../store/interactions.ts";
import type { RunStore } from "../store/runs.ts";
import { CreditPause } from "./credit-pause.ts";
import { publishReadyDraftingFiles } from "./projection/delivery.ts";

/** Tools a Ticket at its hard limit may not start during its bounded wrap-up. */
export const BUDGET_BLOCKED_TOOLS: ReadonlySet<string> = new Set([
	"delegate",
	"delegate_batch",
	"delegate_research_batch",
	"dispatch_task",
	"web_search",
	"legal_search",
	"case_search",
	"search_us_case_law",
	"legal_search_plan",
	"legal_search_verify_sources",
	"research_pro",
	"knowledge_search",
	"search_knowledge_base",
	"search_knowledge_file_catalog",
	"translation_run",
]);

/** Tools blocked for a non-drafting specialist child during its bounded child wrap-up calls. */
const CHILD_BUDGET_BLOCKED_TOOLS: ReadonlySet<string> = new Set([
	...BUDGET_BLOCKED_TOOLS,
	"update_plan",
	"web_read",
	"skill_read",
	"lit_workflow",
	"research_facts_read",
	"research_facts_update",
	"sandbox_compute",
	"file_read",
	"file_find",
	"docx_read",
]);

const CHILD_WRAPUP_CALLS = 2;

const childBudgetWrapPrefix = (runId: string): string => `child_budget_wrap:${runId}:`;

const isSpecialistChild = (run: BudgetRun): boolean => run.parentRunId !== null && run.agentId !== "main";

function childBudgetWrapupText(agentId: string, finalCall: boolean): string {
	const finalSuffix = finalCall
		? " This is your FINAL call: do NOT invoke any tools; output your complete findings directly in text now."
		: " Do not start new searches, reads, or external lookups; synthesize and return your structured findings directly in text now.";
	if (agentId === "legal_research") {
		return (
			"[SYSTEM NOTICE] This legal research sub-task has reached its bounded allocation so the main counsel run retains reserve for synthesis." +
			finalSuffix +
			" Return a structured partial report covering: (1) all verified authorities, official statutory text, case citations, dates, and URLs already confirmed; and (2) explicit unverified gaps marked NOT_VERIFIED or SOURCE_UNAVAILABLE. Never fabricate citations or claim unverified points are confirmed."
		);
	}
	if (agentId === "drafting") {
		return (
			"[SYSTEM NOTICE] This drafting sub-task has reached its bounded allocation so the main counsel run retains reserve for synthesis." +
			(finalCall
				? " This is your FINAL call: return your completed draft text and verification note directly now without starting new tool calls."
				: " Finalize or save your current work cleanly without starting new research or delegations, then return the draft and any unverified gaps.")
		);
	}
	return (
		"[SYSTEM NOTICE] This specialist verification sub-task has reached its bounded allocation so the main counsel run retains reserve for synthesis." +
		finalSuffix +
		" Return your structured findings already confirmed from the record plus explicit PARTIAL_REVIEW / unverified gaps for anything not yet inspected."
	);
}

const CHILD_BUDGET_TOOL_BLOCK_TEXT =
	"This specialist sub-task has reached its bounded allocation and is wrapping up so the main run retains reserve for synthesis. Do not call additional search, read, or compute tools. Immediately output your structured findings in text covering what is verified and any explicit unverified gaps (NOT_VERIFIED / SOURCE_UNAVAILABLE / PARTIAL_REVIEW).";

const MAIN_RESERVE_SEARCH_TOOLS: ReadonlySet<string> = new Set([
	"web_search",
	"legal_search",
	"case_search",
	"search_us_case_law",
	"legal_search_plan",
	"legal_search_verify_sources",
	"research_pro",
]);

const MAIN_RESERVE_SEARCH_BLOCK_TEXT =
	"Main has entered its final synthesis reserve window. Do not start additional external searches; synthesize and deliver your complete final response and required files now from the record and research findings already gathered, explicitly noting any unverified gaps.";

export type BudgetOptions = {
	/** The share of the hard budget kept for wrapping up (V2_BUDGET_WRAPUP_SHARE, 0.08). */
	readonly wrapupShare: number;
	/** Calls one Run may make wrapping up (save, then answer). */
	readonly wrapupCalls: number;
	/** How often the balance pause checks for a response. */
	readonly pollMs: number;
	/** How often a running request's credit balance is read (V2_CREDIT_CHECK_MS, 30 seconds). */
	readonly creditCheckMs: number;
	/** How long a request paused for its balance waits for a top-up before it ends (V2_CREDIT_PAUSE_MS, 30 minutes). */
	readonly creditPauseMs: number;
};

export const DEFAULT_BUDGET_OPTIONS: BudgetOptions = {
	wrapupShare: 0.08,
	wrapupCalls: 2,
	pollMs: 150,
	creditCheckMs: 30_000,
	creditPauseMs: 30 * 60_000,
};

export function budgetOptionsFromEnv(env: NodeJS.ProcessEnv): BudgetOptions {
	const num = (name: string, fallback: number, ok: (v: number) => boolean = (v) => v > 0) => {
		const value = Number(env[name]);
		return env[name] !== undefined && env[name] !== "" && Number.isFinite(value) && ok(value) ? value : fallback;
	};
	return {
		...DEFAULT_BUDGET_OPTIONS,
		wrapupShare: num("V2_BUDGET_WRAPUP_SHARE", DEFAULT_BUDGET_OPTIONS.wrapupShare, (v) => v >= 0 && v < 0.5),
		creditCheckMs: num("V2_CREDIT_CHECK_MS", DEFAULT_BUDGET_OPTIONS.creditCheckMs, (v) => v >= 0),
		creditPauseMs: num("V2_CREDIT_PAUSE_MS", DEFAULT_BUDGET_OPTIONS.creditPauseMs, (v) => v >= 0),
	};
}

export type CallOutcome =
	| {
			readonly kind: "call";
			readonly wrappingUp?: true;
			/** In-flight estimate using the selected Agent's expected output; never an output limit. */
			readonly estimateUsd: number;
			/** Amount held from the Ticket until actual usage is recorded. It never changes the request. */
			readonly reserveUsd: number;
			readonly appendText?: string;
	  }
	/** The balance pause ended: look again. */
	| { readonly kind: "retry" }
	/** The Run ended with its fixed answer: it never calls the model again. */
	| { readonly kind: "stopped" };

/** A Ticket wrapping up, since `startedAt`. */
type WrapState = { readonly continuation: number; readonly startedAt: number };

export type BudgetRun = {
	readonly runId: string;
	readonly rootRunId: string;
	readonly parentRunId: string | null;
	readonly agentId: string;
	readonly conversationId: number;
	readonly budget?: Budget;
};

export type BudgetFlowDeps = {
	readonly sessionId: string;
	readonly runs: RunStore;
	readonly events: EventLog;
	readonly interactions: InteractionStore;
	readonly agents: AgentRegistry;
	readonly pool: CostPool;
	getModel(choice: ModelChoice): Model<never> | undefined;
	/** A Run's spend with its descendants', measured from the Run Record. */
	treeUsage(runId: string): Promise<RunUsage>;
	/** A specific Run's own subtree spend and wall time (for opt-in per-child caps). */
	runUsage?(runId: string, rootRunId: string): Promise<RunUsage>;
	/** The Runs of a tree, its root first. */
	subtree(rootRunId: string): Promise<readonly RunRecord[]>;
	stopRun(runId: string, reason: TerminationReason, detail?: string): Promise<void>;
	setWaiting(runId: string, kind: WaitingKind | undefined): Promise<void>;
	/** The balance of the request's user (absent: credit is not watched while a request runs). */
	creditStatus?(rootRunId: string): Promise<RunCreditStatus | undefined>;
	log(level: "info" | "warn" | "error", message: string, data?: Record<string, unknown>): void;
};

export class BudgetFlow {
	private readonly wraps = new Map<string, WrapState>();
	private readonly credit: CreditPause;

	private readonly deps: BudgetFlowDeps;
	readonly options: BudgetOptions;

	constructor(deps: BudgetFlowDeps, options: BudgetOptions = DEFAULT_BUDGET_OPTIONS) {
		this.deps = deps;
		this.options = options;
		this.credit = new CreditPause(deps, options);
	}

	// ---------------------------------------------------------------------------------------------------------------
	// Before a model call

	/** Apply milestone guidance or wrap-up at the next safe model boundary. */
	async beforeCall(
		run: BudgetRun,
		root: RunRecord,
		request: { readonly messages: readonly unknown[] } | undefined,
		signal: AbortSignal,
	): Promise<CallOutcome> {
		// The balance first: a request whose user has no credit left pauses here, before anything is spent.
		const credit = await this.creditGate(run, signal);
		if (credit === "resumed") return { kind: "retry" };
		if (credit === "stopped") {
			await this.credit.answer(run);
			return { kind: "stopped" };
		}
		const ticket = effectiveBudget(root);
		const continuation = root.usageBaseline?.continuations ?? 0;
		const tree = await this.deps.treeUsage(root.runId);
		const held = this.deps.pool.heldFor(root.runId, run.runId);
		const hard = ticket.maxCostUsd;
		let wrap = await this.wrapState(root.runId, continuation);
		const spentUsd = costOf(tree);
		const definition = this.deps.agents.has(run.agentId) ? this.deps.agents.get(run.agentId) : undefined;
		const model = definition === undefined ? undefined : this.deps.getModel(modelForTask(definition, run.budget?.taskType));
		const price = { input: model?.cost?.input ?? 0, output: model?.cost?.output ?? 0 };
		const inputTokens =
			estimateTokens(request?.messages ?? []) + (definition === undefined ? 0 : estimateTokens(definition.instructions)) + TOOL_PROMPT_TOKENS;
		const largest = model !== undefined && model.maxTokens > 0 ? model.maxTokens : 32_000;
		// Hold realistic expected output, not the unchanged 65K/128K provider limit; actual usage replaces it on return.
		const expectedOutput = Math.min(largest, Math.max(1, definition?.expectedOutputTokens ?? Math.min(largest, 16_384)));
		const estimateUsd = estimateCallCost(price, inputTokens, expectedOutput);

		if (wrap === undefined) {
			const guards = checkBudget(guardsOf(ticket, this.options.wrapupShare), tree);
			let remainingUsd = Number.POSITIVE_INFINITY;
			if (hard !== undefined) {
				remainingUsd = hard * (1 - this.options.wrapupShare) - spentUsd - held;
			}
			if (!guards.exhausted && remainingUsd > 0) {
				if (isSpecialistChild(run)) {
					const childBudget = run.budget;
					const limits = childReserveLimits(ticket, childBudget);
					const hasOwnCap = hasChildOwnCap(childBudget);
					if (limits.parentReserveUsd !== undefined || limits.parentReserveWallMs !== undefined || hasOwnCap) {
						const reserveBreaches = parentReserveBreach(ticket, tree, held, this.options.wrapupShare, limits, estimateUsd);
						const childUsage = hasOwnCap && this.deps.runUsage ? await this.deps.runUsage(run.runId, root.runId) : undefined;
						const childCheck =
							hasOwnCap && childBudget !== undefined && childUsage !== undefined
								? checkBudget(
										{
											maxCostUsd: childBudget.maxCostUsd,
											maxWallMs: childBudget.maxWallMs,
											maxModelCalls: childBudget.maxModelCalls,
											maxToolCalls: childBudget.maxToolCalls,
										},
										childUsage,
									)
								: undefined;
						const wrapPrefix = childBudgetWrapPrefix(run.runId);
						const childWrapUsed = await this.deps.events.countByDedupePrefix(run.runId, wrapPrefix);
						const ownCapExhausted = childCheck?.exhausted === true;
						if (reserveBreaches.length > 0 || ownCapExhausted || childWrapUsed > 0) {
							const childBudgetAvailableUsd =
								limits.parentReserveUsd !== undefined && Number.isFinite(remainingUsd)
									? Math.max(0, remainingUsd - limits.parentReserveUsd)
									: remainingUsd;
							const canAffordChildWrap =
								limits.parentReserveUsd === undefined ||
								!Number.isFinite(remainingUsd) ||
								(childBudgetAvailableUsd > 0 && estimateUsd <= childBudgetAvailableUsd);
							if (childWrapUsed < CHILD_WRAPUP_CALLS && remainingUsd > 0 && canAffordChildWrap) {
								const nextWrapCall = childWrapUsed + 1;
								const reportedChildUsage =
									childUsage ?? (this.deps.runUsage ? await this.deps.runUsage(run.runId, root.runId) : undefined);
								const reasons = [
									...reserveBreaches.map((dim) => `parent_reserve:${dim}`),
									...(childCheck?.exhaustedDimensions.map((dim) => `child_cap:${dim}`) ?? []),
								];
								const reserveForCall = Math.min(estimateUsd, childBudgetAvailableUsd);
								await this.deps.events.append(
									run.runId,
									this.deps.sessionId,
									{
										v: 1,
										event: "run.notice",
										data: {
											notice: "child_budget_cap_reached",
											call: nextWrapCall,
											reason: reasons.join(",") || "child_budget_cap",
											childSpentUsd: reportedChildUsage === undefined ? null : round(costOf(reportedChildUsage)),
											childWallMs: reportedChildUsage?.wallMs ?? null,
											childModelCalls: reportedChildUsage?.modelCalls ?? null,
											childToolCalls: reportedChildUsage?.toolCalls ?? null,
											ticketSpentUsd: round(spentUsd),
											parentReserveUsd: limits.parentReserveUsd ?? null,
											parentReserveWallMs: limits.parentReserveWallMs ?? null,
											estimateUsd,
											reserveUsd: reserveForCall,
											remainingUsd: Number.isFinite(remainingUsd) ? round(remainingUsd) : null,
										},
										at: Date.now(),
									},
									`${wrapPrefix}${nextWrapCall}`,
									"internal",
								);
								return {
									kind: "call",
									wrappingUp: true,
									estimateUsd,
									reserveUsd: reserveForCall,
									appendText: childBudgetWrapupText(run.agentId, nextWrapCall >= CHILD_WRAPUP_CALLS),
								};
							}
							signal.throwIfAborted();
							await this.deps.stopRun(
								run.runId,
								"budget_exhausted",
								"Specialist sub-task cap reached; parent synthesis reserve preserved.",
							);
							return { kind: "stopped" };
						}
					}
				}
				return {
					kind: "call",
					appendText: joined(budgetStageText(spentUsd, ticket), timeStageText(tree.wallMs, ticket, this.options.wrapupShare)),
					estimateUsd,
					reserveUsd: Math.min(estimateUsd, remainingUsd),
				};
			}
			wrap = await this.startWrapUp(run, root, continuation, guards.exhausted ? guards.exhaustedDimensions : ["cost"], tree, ticket);
		}

		const used = await this.deps.events.countByDedupePrefix(run.runId, `wrapup_call:${run.runId}:${wrap.continuation}:`);
		const remainingUsd = hard === undefined ? Number.POSITIVE_INFINITY : hard - costOf(tree) - held;
		if (used < this.options.wrapupCalls && remainingUsd > 0) {
			const reserveUsd = Math.min(estimateUsd, remainingUsd);
			await this.deps.events.append(
				run.runId,
				this.deps.sessionId,
				{
					v: 1,
					event: "run.notice",
					data: { notice: "budget_wrapup_call", call: used + 1, continuation: wrap.continuation, estimateUsd, reserveUsd, remainingUsd },
					at: Date.now(),
				},
				`wrapup_call:${run.runId}:${wrap.continuation}:${used + 1}`,
				"internal",
			);
			return {
				kind: "call",
				wrappingUp: true,
				estimateUsd,
				reserveUsd,
				appendText: wrapupText(used + 1 >= this.options.wrapupCalls),
			};
		}
		// No wrap-up calls remain. Publish any saved files before settling the Run.
		signal.throwIfAborted();
		await this.publishReadyFiles(root.runId, run.runId);
		await this.deps.stopRun(run.runId, "budget_exhausted");
		return { kind: "stopped" };
	}

	/** A Ticket at its hard limit starts no new child or broad search during its bounded wrap-up. */
	async toolBlock(run: BudgetRun, tool: string): Promise<string | undefined> {
		if (
			isSpecialistChild(run) &&
			CHILD_BUDGET_BLOCKED_TOOLS.has(tool) &&
			(await this.deps.events.countByDedupePrefix(run.runId, childBudgetWrapPrefix(run.runId))) > 0
		) {
			return CHILD_BUDGET_TOOL_BLOCK_TEXT;
		}
		if (!BUDGET_BLOCKED_TOOLS.has(tool)) return undefined;
		const root = await this.deps.runs.get(run.rootRunId);
		const row = await this.deps.runs.get(run.runId);
		if (root === undefined || row === undefined) return undefined;
		if (
			run.agentId === "main" &&
			MAIN_RESERVE_SEARCH_TOOLS.has(tool) &&
			isLitigationMandate(row.mandate ?? root.mandate)
		) {
			const ticket = effectiveBudget(root);
			const reserve = litigationChildBudget(ticket, "legal_research");
			if (reserve.parentReserveWallMs !== undefined || reserve.parentReserveUsd !== undefined) {
				const tree = await this.deps.treeUsage(root.runId);
				const held = this.deps.pool.heldFor(root.runId, run.runId);
				const breaches = parentReserveBreach(
					ticket,
					tree,
					held,
					this.options.wrapupShare,
					{ parentReserveUsd: reserve.parentReserveUsd, parentReserveWallMs: reserve.parentReserveWallMs },
				);
				if (breaches.length > 0) return MAIN_RESERVE_SEARCH_BLOCK_TEXT;
			}
		}
		const continuation = root.usageBaseline?.continuations ?? 0;
		const wrap = await this.wrapState(root.runId, continuation);
		if (wrap !== undefined) {
			return renderPromptSection("runtime/budget.md", "tool-block", { budgetState: "at its limit" });
		}
		return undefined;
	}

	/**
	 * Whether a tool may make a model call for the Run now (translation_run, 11.3): not while the Ticket wraps up, not
	 * once a guard of its budget is exhausted, not past the share of the hard limit kept for the agent's own wrap-up.
	 * The text tells the agent what to do instead. A picture's call is not refused for the model calls used up, only
	 * for money (domain/picture-calls.ts); nor, in the share of the wall time kept for wrapping up, for the wrap-up: the
	 * pictures of a draft exported then are translated until the wall-time guard itself (2026-12-10 session c20043eb:
	 * the wrap-up exported two agreements with every picture refused, and the signature pages kept their English).
	 */
	async toolModelBlock(run: BudgetRun, purpose?: string): Promise<string | undefined> {
		const root = await this.deps.runs.get(run.rootRunId);
		if (root === undefined) return undefined;
		const continuation = root.usageBaseline?.continuations ?? 0;
		const wrap = await this.wrapState(root.runId, continuation);
		const ticket = effectiveBudget(root);
		if (wrap !== undefined && !this.picturesInWrapUp(wrap, ticket, purpose)) {
			return renderPromptSection("runtime/budget.md", "tool-model-block", { budgetState: "at its limit" });
		}
		const tree = await this.deps.treeUsage(root.runId);
		if (checkBudget(toolModelGuards(ticket, purpose, this.options.wrapupShare), tree).exhausted) {
			return renderPromptSection("runtime/budget.md", "tool-model-block", { budgetState: "exhausted" });
		}
		const hard = ticket.maxCostUsd;
		if (hard !== undefined && costOf(tree) + this.deps.pool.heldFor(root.runId, run.runId) >= hard * (1 - this.options.wrapupShare)) {
			return renderPromptSection("runtime/budget.md", "tool-model-block", { budgetState: "nearly exhausted" });
		}
		return undefined;
	}

	/**
	 * Admit and hold one Tool-owned model call. The request stays intact; only the available remainder is held. A
	 * request paused for its balance holds the tool here too (with `signal`), until a top-up or its end. A picture's
	 * call (`purpose`, domain/picture-calls.ts) holds money but no model-call slot.
	 */
	async reserveToolModel(run: BudgetRun, callId: string, estimateUsd: number, signal?: AbortSignal, purpose?: string): Promise<string | undefined> {
		const credit = await this.creditGate(run, signal);
		if (credit === "stopped") return renderPromptSection("runtime/budget.md", "credit-stopped", {});
		const blocked = await this.toolModelBlock(run, purpose);
		if (blocked !== undefined) return blocked;
		const root = await this.deps.runs.get(run.rootRunId);
		if (root === undefined) return undefined;
		const hard = effectiveBudget(root).maxCostUsd;
		const tree = await this.deps.treeUsage(root.runId);
		// Check the fresh usage and in-flight calls in the same synchronous turn
		// as the reservation, so parallel tool calls cannot take the same slot.
		const reservedCalls = this.deps.pool.heldToolModelCalls(root.runId);
		const guards = toolModelGuards(effectiveBudget(root), purpose, this.options.wrapupShare);
		if (checkBudget(guards, { ...tree, modelCalls: tree.modelCalls + reservedCalls }).exhausted) {
			return renderPromptSection("runtime/budget.md", "tool-model-block", { budgetState: "exhausted" });
		}
		const held = this.deps.pool.heldFor(root.runId, run.runId);
		const remainingUsd = hard === undefined ? Number.POSITIVE_INFINITY : hard * (1 - this.options.wrapupShare) - costOf(tree) - held;
		if (remainingUsd <= 0) {
			return renderPromptSection("runtime/budget.md", "tool-model-block", { budgetState: "nearly exhausted" });
		}
		this.deps.pool.reserve(root.runId, callId, Math.min(Math.max(0, estimateUsd), remainingUsd), countsAsModelCall(purpose));
		return undefined;
	}

	// ---------------------------------------------------------------------------------------------------------------
	// A new child: the Ticket's shared pool

	/** What the Ticket's pool has left for a new child: the limit with nothing left, or whether it wraps up. */
	async ticketLeft(rootRunId: string): Promise<{ readonly exhausted?: LimitKey; readonly wrapping: boolean }> {
		const root = await this.deps.runs.get(rootRunId);
		if (root === undefined) return { wrapping: false };
		const continuation = root.usageBaseline?.continuations ?? 0;
		if ((await this.wrapState(rootRunId, continuation)) !== undefined) return { wrapping: true };
		const ticket = effectiveBudget(root);
		const tree = await this.deps.treeUsage(rootRunId);
		const guards = checkBudget(guardsOf(ticket, this.options.wrapupShare), tree);
		if (guards.exhausted) return { exhausted: LIMIT_OF[guards.exhaustedDimensions[0]!], wrapping: false };
		if (
			ticket.maxCostUsd !== undefined &&
			ticket.maxCostUsd * (1 - this.options.wrapupShare) - costOf(tree) - this.deps.pool.heldFor(rootRunId) <= 0
		) {
			return { exhausted: "maxCostUsd", wrapping: false };
		}
		return { wrapping: false };
	}

	/** True while specialist children still have room above the parent's opt-in synthesis reserve. */
	async childReserveLeft(rootRunId: string, reserveUsd?: number, reserveWallMs?: number): Promise<boolean> {
		const root = await this.deps.runs.get(rootRunId);
		if (root === undefined) return true;
		const continuation = root.usageBaseline?.continuations ?? 0;
		if ((await this.wrapState(rootRunId, continuation)) !== undefined) return false;
		const ticket = effectiveBudget(root);
		const limits = childReserveLimits(ticket, { parentReserveUsd: reserveUsd, parentReserveWallMs: reserveWallMs });
		if (limits.parentReserveUsd === undefined && limits.parentReserveWallMs === undefined) return true;
		const tree = await this.deps.treeUsage(rootRunId);
		const held = this.deps.pool.heldFor(rootRunId);
		return parentReserveBreach(ticket, tree, held, this.options.wrapupShare, limits).length === 0;
	}

	// ---------------------------------------------------------------------------------------------------------------
	// A Run's answer (onYield)

	/** Preserve the wrap-up answer and skip delivery checks that could start more work. */
	async onYield(run: BudgetRun, signal: AbortSignal): Promise<{ readonly skipChecks: boolean } | undefined> {
		if (
			isSpecialistChild(run) &&
			(await this.deps.events.countByDedupePrefix(run.runId, childBudgetWrapPrefix(run.runId))) > 0
		) {
			return { skipChecks: true };
		}
		const root = await this.deps.runs.get(run.rootRunId);
		if (root === undefined) return undefined;
		const continuation = root.usageBaseline?.continuations ?? 0;
		const wrap = await this.wrapState(root.runId, continuation);
		if (wrap === undefined) return undefined;
		const wrapped = await this.deps.events.countByDedupePrefix(run.runId, `wrapup_call:${run.runId}:${wrap.continuation}:`);
		// A child that finished normally can hand back its result.
		if (run.parentRunId !== null && wrapped === 0) return { skipChecks: true };
		signal.throwIfAborted();
		await this.publishReadyFiles(root.runId, run.runId);
		if (run.parentRunId !== null) return { skipChecks: true }; // Its wrap-up call already records the budget cut.
		// The projector reads this mark when settling the request with partial results.
		await this.deps.events.append(
			root.runId,
			this.deps.sessionId,
			{ v: 1, event: "run.notice", data: { notice: "budget_ended", reason: "budget_exhausted", continuation: wrap.continuation }, at: Date.now() },
			`budget_ended:${root.runId}:${wrap.continuation}`,
		);
		return { skipChecks: true };
	}

	// ---------------------------------------------------------------------------------------------------------------
	// Credit: a request whose user has no balance left pauses until a top-up (credit-pause.ts)

	/** At a safe cut point: "go", "resumed" after a top-up ended a pause (look again), or "stopped" for the balance. */
	creditGate(run: BudgetRun, signal: AbortSignal | undefined): Promise<"go" | "resumed" | "stopped"> {
		return this.credit.gate(run, signal);
	}

	// ---------------------------------------------------------------------------------------------------------------
	// The Ticket's wrap-up

	/** The Ticket's wrap-up of `continuation`, if it started (from the Run Record after a restart). */
	async wrapState(rootRunId: string, continuation: number): Promise<WrapState | undefined> {
		const cached = this.wraps.get(rootRunId);
		if (cached !== undefined && cached.continuation === continuation) return cached;
		const [event] = await this.deps.events.byDedupePrefix(rootRunId, `budget_hard:${rootRunId}:${continuation}`);
		if (event === undefined) return undefined;
		const recorded = event as { readonly at?: unknown; readonly data?: { readonly startedAt?: unknown } };
		const startedAt = [recorded.data?.startedAt, recorded.at].find((value): value is number => typeof value === "number") ?? Date.now();
		const state = { continuation, startedAt };
		this.wraps.set(rootRunId, state);
		return state;
	}

	/**
	 * Whether a picture's model call goes on in the Ticket's wrap-up: for the share of the wall time kept for wrapping up,
	 * counted from the wrap-up's start (10 of 120 minutes), never past the wall-time guard (toolModelGuards) and while
	 * money is left before the share of it kept for the wrap-up's own calls (toolModelBlock).
	 */
	private picturesInWrapUp(wrap: WrapState, ticket: Budget, purpose: string | undefined): boolean {
		if (countsAsModelCall(purpose) || ticket.maxWallMs === undefined) return false;
		return Date.now() < wrap.startedAt + ticket.maxWallMs * this.options.wrapupShare;
	}

	private async startWrapUp(
		run: BudgetRun,
		root: RunRecord,
		continuation: number,
		exhausted: readonly BudgetDimension[],
		tree: RunUsage,
		ticket: Budget,
	): Promise<WrapState> {
		const existing = await this.wrapState(root.runId, continuation);
		if (existing !== undefined) return existing;
		const startedAt = Date.now();
		const state: WrapState = { continuation, startedAt };
		await this.deps.events.append(
			root.runId,
			this.deps.sessionId,
			{
				v: 1,
				event: "run.notice",
				data: {
					notice: "budget_hard_reached",
					exhausted: [...exhausted],
					spentUsd: round(costOf(tree)),
					hardUsd: ticket.maxCostUsd ?? null,
					startedAt,
					agent: run.agentId,
				},
				at: startedAt,
			},
			`budget_hard:${root.runId}:${continuation}`,
		);
		// Another Run of the Ticket may have started it a moment before: what the Run Record holds is the state.
		this.wraps.delete(root.runId);
		const recorded = (await this.wrapState(root.runId, continuation)) ?? state;
		await this.publishReadyFiles(root.runId);
		this.deps.log("info", "ticket wraps up at its hard budget", { rootRunId: root.runId, exhausted: [...exhausted], spentUsd: round(costOf(tree)) });
		return recorded;
	}

	private async publishReadyFiles(rootRunId: string, waitingRunId?: string): Promise<void> {
		await publishReadyDraftingFiles(this.deps, rootRunId, waitingRunId).catch(error =>
			this.deps.log("warn", "could not publish saved Drafting files before budget settlement", { rootRunId, error: String(error) }));
	}


}

type LimitKey = "maxModelCalls" | "maxToolCalls" | "maxTokens" | "maxCostUsd" | "maxWallMs";
const LIMIT_OF: Readonly<Record<BudgetDimension, LimitKey>> = {
	wall: "maxWallMs",
	model_calls: "maxModelCalls",
	tool_calls: "maxToolCalls",
	tokens: "maxTokens",
	cost: "maxCostUsd",
};

/**
 * The guards of a budget: every limit but its cost, which the call plan keeps. The wall time is the guard less the
 * share kept for wrapping up (`share`): the Ticket wraps up then, and the time left translates the pictures of the
 * drafts the wrap-up exports.
 */
function guardsOf(budget: Budget, share: number): Budget {
	return {
		maxModelCalls: budget.maxModelCalls,
		maxToolCalls: budget.maxToolCalls,
		maxWallMs: wrapWallMs(budget, share),
		maxTokens: budget.maxTokens,
	};
}

/** The wall time at which a Ticket wraps up: its guard less the share kept for wrapping up (110 of 120 minutes). */
function wrapWallMs(budget: Budget, share: number): number | undefined {
	return budget.maxWallMs === undefined ? undefined : budget.maxWallMs * (1 - share);
}

/**
 * The guards a tool's model call answers to: all of them, but a picture's call not the model calls, and the wall-time
 * guard itself rather than the wrap-up's start.
 */
function toolModelGuards(budget: Budget, purpose: string | undefined, share: number): Budget {
	const guards = guardsOf(budget, share);
	return countsAsModelCall(purpose) ? guards : { ...guards, maxModelCalls: undefined, maxWallMs: budget.maxWallMs };
}

const CREDIT_MILESTONES = [
	{ credits: 2_000, section: "prioritize-delivery" },
	{ credits: 1_500, section: "save-work" },
	{ credits: 1_000, section: "replan" },
	{ credits: 500, section: "check-progress" },
	{ credits: 300, section: "focus" },
] as const;

function budgetStageText(spentUsd: number, budget: Budget): string | undefined {
	const spentCredits = round(spentUsd * (budget.creditsPerUsd ?? 100));
	const stage = CREDIT_MILESTONES.find(({ credits }) => spentCredits >= credits);
	if (stage === undefined) return undefined;
	return renderPromptSection("runtime/budget.md", "credit-milestone", {
		credits: String(stage.credits),
		instruction: loadPromptSection("runtime/budget.md", stage.section),
	});
}

/**
 * The time left before the request wraps up, from two thirds of the wall-time guard on (2026-12-10 session c20043eb: two
 * agreements, 1,457 paragraphs, translated and repaired for 90 minutes; the guard then wrapped the request up, the wrap-up
 * exported both files with every picture call refused, and the executed agreement's two signature pages kept their
 * English, the signatories' titles among it). The wrap-up now keeps a share of the time for the pictures of the drafts
 * it exports, a few minutes, too few for a document with many pictures: told the time left, the agent exports a
 * finished draft before more checks and repairs, and a later export of the revised draft reuses those pictures.
 */
function timeStageText(wallMs: number, budget: Budget, share: number): string | undefined {
	const limit = budget.maxWallMs;
	const wrapAt = wrapWallMs(budget, share);
	if (limit === undefined || wrapAt === undefined || limit <= 0 || wallMs < TIME_NOTICE_SHARE * limit) return undefined;
	return renderPromptSection("runtime/budget.md", "time-milestone", {
		minutes: String(Math.max(1, Math.round((wrapAt - wallMs) / 60_000))),
		total: String(Math.round(limit / 60_000)),
	});
}

/** The share of the wall-time guard after which each model call is told the time left. */
const TIME_NOTICE_SHARE = 2 / 3;

const joined = (...parts: readonly (string | undefined)[]): string | undefined => {
	const present = parts.filter((part): part is string => part !== undefined && part !== "");
	return present.length ? present.join("\n\n") : undefined;
};

export function wrapupText(last: boolean): string {
	return renderPromptSection("runtime/budget.md", "wrapup", {
		instruction: last
			? loadPromptSection("runtime/budget.md", "wrapup-final-call")
			: loadPromptSection("runtime/budget.md", "wrapup-save-work"),
	});
}

/** The tool definitions' share of a request, roughly, for the cost estimate. */
export const TOOL_PROMPT_TOKENS = 3_000;

const round = (usd: number) => Math.round(usd * 1e6) / 1e6;
