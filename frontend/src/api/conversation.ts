import type { ApiContext } from "./endpoints";
import { authHeaders, responseData, ApiError } from "./http";

export type Provider = "rules" | "mlx" | "jev";
type Score = { state: string; probability: number | null; model: string | null;
  inputTokens: number | null; outputTokens: number | null; elapsedMs: number };
interface Routing {
  schemaVersion: "conversation-routing/1";
  provider: Provider;
  action: "HANDOFF" | "CONVERSE" | "CLARIFY";
  reason: string;
  reviewedRule?: "history" | "protected_text" | null;
  score: Score | null;
}
export interface Turn {
  sessionId: string;
  message: string;
  status: "research_required" | "completed" | "clarification_required" | "failed";
  answer: string;
  route: "research" | "chat" | "followup";
  context: { routing?: Routing; crossSessionMemory?: { status: string; candidates?: { title: string; sessionId: string }[] } };
  usage: { modelCalls: number };
}
export interface Submission {
  key: string;
  body: { mode: "auto"; message: string; intentProvider: Provider; sessionId?: string; recallSessionId?: string };
}

export async function sendTurn(ctx: ApiContext, request: Submission, signal: AbortSignal): Promise<Turn> {
  if (!ctx.token) throw new ApiError("请先连接身份。", 401);
  const response = await (ctx.fetch ?? globalThis.fetch.bind(globalThis))(ctx.origin + "/api/conversation/turns", {
    method: "POST", cache: "no-store", signal, redirect: "error",
    headers: authHeaders(ctx.token, { "Content-Type": "application/json", "Idempotency-Key": request.key }),
    body: JSON.stringify(request.body),
  });
  const turn = await responseData<Turn>(response);
  if (typeof turn?.sessionId !== "string" || !turn.sessionId.startsWith("conv-")
      || request.body.sessionId && turn.sessionId !== request.body.sessionId
      || turn.message !== request.body.message || typeof turn.answer !== "string"
      || !["research_required", "completed", "clarification_required", "failed"].includes(turn.status)
      || (turn.status === "research_required" && turn.route !== "research") || !turn.context
      || ![0, 1].includes(turn.usage?.modelCalls))
    throw new ApiError("对话响应不完整。", null);
  return turn;
}
