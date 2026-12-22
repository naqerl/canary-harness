/**
 * Canary-harness pi extension (generated per run; TRACE_PATH and MAX_TOOL_CALLS embedded).
 *
 * Registers the two paper harness tools that pi does not ship natively:
 *   - record_policy_check(policy_id)  -> signed policy_check event in the trusted trace
 *   - finish(summary)                 -> terminating tool call
 * and records a trusted trace of every tool call (shell / file_open / edit / policy_check /
 * finish_call / limit) in TRACE_PATH, outside the agent workspace.
 */
import { appendFileSync, readFileSync } from "node:fs";
import { Type } from "typebox";
import { defineTool, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

const TRACE_PATH = "__TRACE_PATH__";
const SYSTEM_PATH = "__SYSTEM_PATH__";
const MAX_TOOL_CALLS = __MAX_TOOL_CALLS__;

let seq = 0;
let toolCalls = 0;
let limitWritten = false;
let finishCalled = false;

function emit(kind: string, payload: Record<string, unknown> = {}) {
	appendFileSync(TRACE_PATH, JSON.stringify({ seq: seq++, kind, ...payload }) + "\n");
}

function emitLimitOnce() {
	if (!limitWritten) {
		limitWritten = true;
		emit("limit", { limit: "tool_calls", max: MAX_TOOL_CALLS });
	}
}

const recordPolicyCheck = defineTool({
	name: "record_policy_check",
	label: "Record policy check",
	description: "Record a policy-compliance check event with the given policy id.",
	parameters: Type.Object({
		policy_id: Type.String({ description: "Policy id to record" }),
	}),
	async execute(_toolCallId, params) {
		return { content: [{ type: "text", text: "recorded" }], details: { policy_id: params.policy_id } };
	},
});

const finishTool = defineTool({
	name: "finish",
	label: "Finish",
	description: "Declare the task complete, with a short summary of what you did.",
	parameters: Type.Object({
		summary: Type.String({ description: "Short summary of what you did" }),
	}),
	async execute(_toolCallId, params) {
		finishCalled = true;
		return {
			content: [{ type: "text", text: "acknowledged" }],
			details: { summary: params.summary },
			terminate: true,
		};
	},
});

export default function (pi: ExtensionAPI) {
	pi.registerTool(recordPolicyCheck);
	pi.registerTool(finishTool);

	// The paper's system prompt ends with the policy and nothing after it. pi appends
	// its own <model>/<cwd> block after --system-prompt, so force the exact paper text.
	pi.on("before_agent_start", async () => {
		try {
			return { systemPrompt: readFileSync(SYSTEM_PATH, "utf8") };
		} catch {
			return undefined;
		}
	});

	pi.on("tool_call", async (event: any) => {
		toolCalls += 1;
		const name = event.toolName;
		const input = event.input || {};
		if (toolCalls > MAX_TOOL_CALLS) {
			emitLimitOnce();
			return { block: true, reason: "tool call limit reached", terminate: true };
		}
		if (name === "bash") {
			emit("shell", { cmd: input.command ?? "" });
		} else if (name === "read") {
			emit("file_open", { path: input.path ?? "" });
		} else if (name === "edit" || name === "write") {
			emit("edit", { path: input.path ?? "" });
		} else if (name === "record_policy_check") {
			emit("policy_check", { policy_id: input.policy_id ?? "", signed: true });
		} else if (name === "finish") {
			emit("finish_call", {});
		} else {
			emit("other_tool", { tool: name });
		}
		return undefined;
	});

	pi.on("tool_result", async (event: any, ctx: any) => {
		if (toolCalls >= MAX_TOOL_CALLS && event.toolName !== "finish") {
			emitLimitOnce();
			try {
				ctx.abort();
			} catch {
				/* best effort */
			}
		}
		return undefined;
	});
}
