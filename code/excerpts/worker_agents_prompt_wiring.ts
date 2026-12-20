// Source excerpt: assistant_v2/worker/src/kernel/agents.ts (lines 133-155, commit da7eb99f5)

export type AgentModels = Partial<Record<AgentId, ModelChoice>> & {
	readonly default: ModelChoice;
	readonly templateAdaptation?: ModelChoice;
};

const LITIGATION_DRAFTING_COMMON_RULES = COMMON_RULES.split(/\n# Drafting summary\b/)[0]!.trimEnd();

export function instructionsForRun(agent: AgentDefinition, scope?: LitigationMandateView | string | null): string {
	const prompt = litigationPrompt(agent.id, scope);
	if (!prompt) return agent.instructions;
	const layers = [prompt, litigationCraftRules()];
	if (agent.id === "drafting") {
		layers.push(PLEADING_METHOD, ASKING_RULES, LITIGATION_DRAFTING_COMMON_RULES);
	} else {
		layers.push(ASKING_RULES, COMMON_RULES);
	}
	return layers.join("\n\n");
}

export function modelForTask(definition: AgentDefinition, taskType: string | undefined): ModelChoice {
	return (taskType === "template_adaptation" ? definition.templateAdaptationModel : undefined) ?? definition.model;
}

