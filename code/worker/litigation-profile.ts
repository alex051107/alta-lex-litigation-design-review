import type { Mandate } from "../domain/mandate.ts";
import type { RunItemEvent } from "../domain/run-items.ts";
import type { ActiveRun, HostContext } from "./host-context.ts";
import { loadPrompt } from "./prompt-loader.ts";
import { operationOf } from "./router-tools.ts";
import { canAuthorizeLitigationResearchPro } from "./tools/litigation-delegation.ts";

export type RunProfile =
	| "router"
	| "standard_main"
	| "standard_drafting"
	| "standard_review"
	| "standard_research"
	| "litigation_controller"
	| "litigation_drafting"
	| "litigation_review"
	| "litigation_research";

export type LitigationMandateView = Partial<
	Pick<Mandate, "litigation" | "litigationEntry" | "litigationMatterActive" | "selectedSkills" | "access">
>;

export function isLitigationMandate(mandate?: LitigationMandateView | null): boolean {
	if (!mandate) return false;
	if (mandate.litigation !== undefined || mandate.litigationEntry === "active") return true;
	return (mandate.selectedSkills ?? []).some(
		(skill) => skill.source === "builtin" && skill.id === "litigation",
	);
}

export function isLitigationProfile(profile: RunProfile): boolean {
	return (
		profile === "litigation_controller" ||
		profile === "litigation_drafting" ||
		profile === "litigation_review" ||
		profile === "litigation_research"
	);
}

export function hasFileRestrictions(mandate?: LitigationMandateView | null): boolean {
	if (!mandate) return false;
	if (isLitigationMandate(mandate)) return true;
	if (mandate.litigationMatterActive === true) return true;
	if ((mandate.litigation?.privilegedObjects?.length ?? 0) > 0) return true;
	return (mandate.access ?? []).some((rule) => rule.mode === "deny" && rule.object.kind === "file");
}

export function resolveRunProfile(agentId: string, mandate?: LitigationMandateView | null): RunProfile {
	if (agentId === "router") return "router";
	const packetKind = mandate?.litigation?.packet?.kind;
	if (agentId === "main") return isLitigationMandate(mandate) ? "litigation_controller" : "standard_main";
	if (agentId === "drafting") return packetKind ? "litigation_drafting" : "standard_drafting";
	if (agentId === "review") return packetKind ? "litigation_review" : "standard_review";
	return packetKind === "research" ? "litigation_research" : "standard_research";
}

const PROMPTS: Partial<Record<RunProfile, string>> = {
	litigation_controller: "agents/litigation-main.md",
	litigation_drafting: "agents/litigation-drafting.md",
	litigation_review: "agents/litigation-review.md",
	litigation_research: "agents/litigation-research.md",
};

const CRAFT_RULES_FILE = "litigation/craft-rules.md";

export function litigationCraftRules(): string {
	return loadPrompt(CRAFT_RULES_FILE);
}

export function litigationPrompt(agentId: string, scope?: LitigationMandateView | string | null): string | undefined {
	if (typeof scope === "string") {
		const kind = scope.trim();
		if (!kind) return undefined;
		if (agentId === "drafting") return loadPrompt(PROMPTS.litigation_drafting!);
		if (agentId === "review") return loadPrompt(PROMPTS.litigation_review!);
		if (agentId === "legal_research" && kind === "research") return loadPrompt(PROMPTS.litigation_research!);
		return undefined;
	}
	const file = PROMPTS[resolveRunProfile(agentId, scope)];
	return file ? loadPrompt(file) : undefined;
}

/**
 * Litigation-specific planning hook extracted from delivery-check.ts.
 * Returns `{ handled: true, repair }` when a sealed litigation research ticket controls
 * whether `research_pro` or `legal_search_plan` is required.
 */
export async function litigationResearchPlanningHook(
	host: Pick<HostContext, "events" | "runs" | "inputs">,
	run: ActiveRun,
	calls: readonly RunItemEvent[],
): Promise<{ readonly handled: boolean; readonly repair?: string }> {
	if (run.mandate?.litigation?.packet?.kind !== "research") return { handled: false };
	const root = await host.runs.get(run.rootRunId);
	if (root && (await operationOf(host, root)) === "research") {
		// A refused job must remain a failure. Never route it back through the standard planner.
		if (
			calls.some((event) => event.item?.tool === "research_pro") ||
			(await host.events.eventsOfType(run.runId, "run.notice")).some((e) => e.data?.notice === "ticket_research_call")
		) {
			return { handled: true, repair: undefined };
		}
		return {
			handled: true,
			repair: "Authorized operation=research. Load legal_research/litigation-gates with skill_read to start research_pro. Omit files and background. If unavailable, report the failure without alternative searches.",
		};
	}
	if (
		run.mandate.litigation.packet.research_pro &&
		canAuthorizeLitigationResearchPro(run.mandate) &&
		calls.some((event) => event.item?.tool === "research_pro")
	) {
		return { handled: true, repair: undefined };
	}
	return { handled: false };
}

type ResearchJobLookup = {
	readonly runId: string;
	readonly rootRunId: string;
	readonly sessionId: string;
	readonly jobId: string;
	readonly tool: string;
	readonly status: string;
	readonly cancelRequested?: boolean;
	readonly result?: { readonly isError?: boolean; readonly text?: string; readonly data?: Record<string, unknown> } | null;
};

/**
 * Litigation-specific verbatim Research Pro report adoption hook extracted from settlement.ts.
 */
export async function adoptLitigationResearchReport(
	deps: {
		readonly events: Pick<HostContext["events"], "byDedupePrefix">;
		readonly researchJob?: (jobId: string) => Promise<ResearchJobLookup | undefined>;
	},
	run: {
		readonly runId: string;
		readonly rootRunId: string;
		readonly sessionId: string;
		readonly agentId: string;
		readonly mandate?: Mandate | null;
	},
	state: string,
	options: { readonly stopping: boolean; readonly handedBack: boolean; readonly submissionStatus: string },
): Promise<{ readonly researchReportJobId: string; readonly answer: string } | undefined> {
	const packet = run.mandate?.litigation?.packet;
	if (
		run.agentId !== "legal_research" ||
		packet?.kind !== "research" ||
		options.stopping ||
		options.handedBack ||
		options.submissionStatus !== "done" ||
		(state !== "settled_success" && state !== "settled_warning")
	) {
		return undefined;
	}
	const receipt = (await deps.events.byDedupePrefix(run.runId, `ticket-report:${run.runId}`))
		.find((e) => e.data?.notice === "ticket_report")?.data;
	const job = typeof receipt?.jobId === "string" ? await deps.researchJob?.(receipt.jobId) : undefined;
	const data = job?.result?.data;
	const research = data?.receipt as { ticketId?: string; version_unverified?: boolean } | undefined;
	if (
		job?.runId === run.runId &&
		job.rootRunId === run.rootRunId &&
		job.sessionId === run.sessionId &&
		job.tool === "research_pro" &&
		job.status === "succeeded" &&
		!job.cancelRequested &&
		!job.result?.isError &&
		data?.delivery === "verbatim" &&
		research?.ticketId === packet.id &&
		job.result?.text?.trim()
	) {
		const warning = research.version_unverified ? "研究服务尚未核实全部法源的适用版本，请核对后再引用。\n\n" : "";
		return { researchReportJobId: job.jobId, answer: warning + job.result.text };
	}
	return undefined;
}
