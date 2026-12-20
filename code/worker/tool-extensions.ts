import type { Tool } from "@earendil-works/pi-ai";
import { defineExtension, type AgentChange, type Extension, type ToolRegistration } from "@earendil-works/pi-durable";
import { map, unknown } from "@earendil-works/pi-schema";
import { isLitigationProfile, resolveRunProfile, type LitigationMandateView } from "../kernel/litigation-profile.ts";

export const LITIGATION_TOOLS_EXTENSION_NAME = "altalex.litigation-tools";

/** General delivery/write tools that receive optional `litigationGate` ONLY on active litigation profiles. */
export const LITIGATION_GATED_TOOL_NAMES = [
	"html_write",
	"pptx_write",
	"sandbox_compute",
	"review_recover",
	"review_decide",
	"docx_apply",
	"docx_export",
	"pdf_to_docx",
	"artifact_write_version",
	"artifact_edit",
	"artifact_publish",
	"review_plan",
	"translation_export",
] as const;

export const LITIGATION_GATED_TOOLS: ReadonlySet<string> = new Set(LITIGATION_GATED_TOOL_NAMES);

export const LITIGATION_RESEARCH_PRO_DESCRIPTION =
	"启动 Research Pro 六阶段深度法律研究。仅在以下平台授权场景下可用：(1) 本次 V2 用户根请求来自现有 Legal Research Pro 按钮（operation=research）；或 (2) 本次运行携带已开启 research_pro 的诉讼研究票据（litigation research packet）且平台签发的 Mandate.allowedActions 同时明确包含 web_search、web_read 与 high_cost_capability。Planner 的 high、普通任务复杂度或模型自行声明（缺少平台授予的 high_cost_capability）都不授权此工具。结果是可直接交付的完整报告，默认原样返回，不要再次总结或改写。";

export const LITIGATION_ARTIFACT_PUBLISH_DESCRIPTION =
	"Publish one exact, latest internal document_draft version as a user-visible artifact. The body is copied deterministically without model rewriting. artifactId must include the version. For an internal litigation workbook, register the formula-table draft as doc_type=internal_workbook and audience=internal_team, then after approval publish artifactType=table with litigationGate containing audience=internal_team and decisionId. Publication is refused if the source is not a document_draft, is stale, empty, or still contains <!-- DRAFT:... --> anchors.";

export const LITIGATION_SKILL_READ_SECTION_DESCRIPTION =
	"For litigation only, the exact heading from its index.";

const LITIGATION_GATE_PROPERTY_SCHEMA = map(unknown());

/**
 * Pure, idempotent litigation schema enrichment for one general tool.
 * Base tool definitions stay 100% free of litigation fields/wording; this
 * wrapper attaches optional `litigationGate` and litigation-specific tool
 * descriptions dynamically only on active litigation profiles.
 */
export function attachLitigationToolSchema<T extends Tool<object>>(tool: T): T {
	let description = tool.description;
	if (tool.name === "research_pro") description = LITIGATION_RESEARCH_PRO_DESCRIPTION;
	else if (tool.name === "artifact_publish") description = LITIGATION_ARTIFACT_PUBLISH_DESCRIPTION;

	const rawParams = tool.parameters as { properties?: Record<string, unknown>; required?: readonly string[] } | undefined;
	let parameters = tool.parameters;
	if (rawParams && typeof rawParams === "object" && rawParams.properties && typeof rawParams.properties === "object") {
		let paramsChanged = false;
		const properties: Record<string, unknown> = { ...rawParams.properties };
		if (LITIGATION_GATED_TOOLS.has(tool.name) && !("litigationGate" in properties)) {
			properties.litigationGate = LITIGATION_GATE_PROPERTY_SCHEMA;
			paramsChanged = true;
		}
		if (tool.name === "skill_read" && properties.section && typeof properties.section === "object") {
			const currentDesc = (properties.section as { description?: unknown }).description;
			if (currentDesc !== LITIGATION_SKILL_READ_SECTION_DESCRIPTION) {
				properties.section = {
					...(properties.section as Record<string, unknown>),
					description: LITIGATION_SKILL_READ_SECTION_DESCRIPTION,
				};
				paramsChanged = true;
			}
		}
		if (paramsChanged) {
			parameters = {
				...rawParams,
				properties,
			} as T["parameters"];
		}
	}

	if (description === tool.description && parameters === tool.parameters) return tool;
	return { ...tool, description, parameters };
}

const LITIGATION_WRAPPED_TOOL_NAMES = [...new Set([...LITIGATION_GATED_TOOL_NAMES, "research_pro", "skill_read"])];

/** Lightweight reference object accepted by pi-durable `configure({ extensions })`. */
export const LITIGATION_TOOLS_EXTENSION_REF: Extension = { name: LITIGATION_TOOLS_EXTENSION_NAME };

/**
 * Installed in the Harness registry, excluded from default `settings.extensions`,
 * and dynamically added per conversation only when `isLitigationProfile(profile)` is true.
 * This ensures pi-durable's runtime argument validator accepts `litigationGate` on
 * litigation runs while rejecting it cleanly on non-litigation runs.
 */
export function createLitigationToolsExtension(): Extension {
	return defineExtension({
		name: LITIGATION_TOOLS_EXTENSION_NAME,
		wraps: LITIGATION_WRAPPED_TOOL_NAMES.map((tool) => ({
			tool,
			wrap: (registered: ToolRegistration) => attachLitigationToolSchema(registered),
		})),
	});
}

/** Per-conversation extension selection for `configure()`. `null` restores clean default extensions. */
export function profileExtensionChange(
	agentId: string,
	mandate?: LitigationMandateView | null,
): AgentChange["extensions"] {
	return isLitigationProfile(resolveRunProfile(agentId, mandate))
		? { add: [LITIGATION_TOOLS_EXTENSION_REF] }
		: null;
}
