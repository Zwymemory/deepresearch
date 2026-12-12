import { parseWiki, validateSelection, WikiContractError } from "../domain/projectWiki";
import type { ApiContext } from "./endpoints";
import { ApiError } from "./http";
import { call } from "./progress";

export async function getProjectWiki(ctx: ApiContext, projectId: string, runIds: string[], signal?: AbortSignal) {
  validateSelection(projectId, runIds);
  if (!ctx.token) throw new ApiError("身份缺失", 401);
  const query = new URLSearchParams();
  for (const id of runIds) query.append("runId", id);
  const path = `/api/research/projects/${encodeURIComponent(projectId)}/wiki?${query}`;
  return parseWiki(await call(ctx, "GET", path, signal), projectId, runIds);
}

export function wikiError(error: unknown) {
  if (error instanceof WikiContractError) return error.message;
  if (error instanceof ApiError) {
    if (error.status === 401 || error.status === 403) return "当前身份无法读取这些记录，请重新连接。";
    if (error.status === 400) return "请选择同一项目的 2 至 8 个不同轮次。";
    if (error.status === 404) return "项目或轮次已不可访问，请返回档案并刷新。";
    if (error.status === 503) return "服务端尚未启用证据视图。";
    if (error.status === 409) return error.code === "EVIDENCE_VIEW_INTEGRITY_INVALID"
      ? "证据记录没有通过完整性检查。" : "所选报告可能尚未封存、记录不完整或超出容量。请调整研究轮次。";
  }
  return "证据 Wiki 读取失败，请检查连接后重试。";
}
