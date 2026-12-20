// Source excerpt: assistant_v2/worker/src/kernel/agents.ts (lines 133-155, commit 4cea1120e)
// Shows dynamic 3-layer prompt assembly for litigation vs untouched standard prompts.

export type AgentModels = Partial<Record<AgentId, ModelChoice>> & {
	readonly default: ModelChoice;
	readonly templateAdaptation?: ModelChoice;
};

export function instructionsForRun(agent: AgentDefinition, scope?: LitigationMandateView | string | null): string {
	const prompt = litigationPrompt(agent.id, scope);
	if (!prompt) return agent.instructions;
	const layers = [prompt, litigationCraftRules()];
	if (agent.id === "drafting") layers.push(PLEADING_METHOD);
	layers.push(ASKING_RULES, COMMON_RULES);
	return layers.join("\n\n");
}

export function modelForTask(definition: AgentDefinition, taskType: string | undefined): ModelChoice {
	return (taskType === "template_adaptation" ? definition.templateAdaptationModel : undefined) ?? definition.model;
}

export class AgentRegistry {
	private readonly definitions: Map<AgentId, AgentDefinition>;

	/** `workerTools`: extra tools (tests' scripted tools) given to the workers; the Router never gets them. */
	constructor(models: AgentModels, workerTools: readonly string[] = []) {
