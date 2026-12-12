// Synthetic example of evidence-view/1. IDs, dates and hashes are illustrative.
// Use the same comparison logic and rendering as authenticated archive reads.
import type { Claim, EvidenceView, Identity, Link } from "../domain/evidenceView";

export interface RoundOption { runId: string; projectId: string; question: string }
export const EXAMPLE_ROUNDS: RoundOption[] = [
  { projectId: "sample-export", runId: "demo-export-01", question: "导出超时后会自动重试吗？" },
  { projectId: "sample-export", runId: "demo-export-02", question: "结合修订说明与测试记录，再核对重试行为" },
];

const unknown = { status: "unknown", value: null };
const scope = { version: { status: "known", value: "2.4" }, validAt: unknown, conditions: ["批量导出"] };
const digest = (n: number) => n.toString(16).padStart(2, "0").repeat(32);

export function exampleEvidence(runId: string): EvidenceView {
  const round = EXAMPLE_ROUNDS.findIndex((r) => r.runId === runId);
  if (round < 0) throw new Error("未知的示例轮次");
  const second = round === 1;
  const recordedAt = second ? "2026-10-12T07:12:00Z" : "2026-10-08T01:15:00Z";
  const id = (recordType: string, recordId: string): Identity =>
    ({ recordType, recordId: runId + "-" + recordId, version: 1, payloadSha256: digest(round), recordedAt });
  const view: EvidenceView = {
    schemaVersion: "evidence-view/1", runId, runStatus: "SUCCEEDED", availability: "AVAILABLE",
    publicationState: "FINALIZED_REPORT", limits: { records: 256, checks: 128, sourceReads: 128, blockedAttempts: 128,
      responseBytes: 262144, completeProjection: true }, limitations: ["RECORDED_OBSERVATIONS_ONLY", "MODEL_RELATIONS_ARE_NOT_TRUTH_GUARANTEES"],
    claims: [], evidence: [], decisions: [], checks: [], disagreements: [], blockedAttempts: [],
  };
  function quote(sourceId: string, title: string, text: string, snapshot: number, relation: Link["relation"] = "supports"): Link {
    const identity = id("Evidence", "source-" + snapshot);
    view.evidence.push({ identity, sourceId, kind: sourceId.startsWith("test-") ? "controlled_test" : "knowledge",
      title, url: null, publishedAt: unknown, observedAt: recordedAt, snapshotSha256: digest(snapshot), applicability: scope });
    return { evidenceId: identity.recordId, evidenceVersion: 1, relation, disposition: "adopted",
      quote: { start: 0, end: [...text].length, sha256: digest(snapshot + 100), text, textAvailability: "AVAILABLE" } };
  }
  function claim(subject: number, text: string, links: Link[]) {
    const claimId = "claim-" + subject;
    const identity = id("Claim", claimId);
    const decisionStatus = links[0].relation === "refutes" ? "refuted" : "supported";
    const row: Claim = { identity, comparisonKey: digest(subject), text, kind: "factual", applicability: scope,
      decisionStatus, checkId: "check-" + subject, latestRecordedRound: true, publicationState: "IN_FINALIZED_REPORT", evidenceLinks: links };
    view.claims.push(row);
    view.decisions.push({ identity: id("DecisionRecord", "decision-" + subject), claimId: identity.recordId, decisionStatus,
      policyVersion: "sample/1", adoptedEvidenceIds: links.map((l) => l.evidenceId), unresolvedEvidenceIds: [], dismissedEvidence: [], gapCodes: [] });
    view.checks.push({ checkId: row.checkId, investigationId: claimId, disputeRound: 0, parentCheckId: null,
      requestSha256: digest(subject), recordedAt, completedAt: recordedAt, latestRecordedRound: true, status: "COMPLETED",
      claimIds: [identity.recordId], evidenceIds: links.map((l) => l.evidenceId) });
  }
  claim(1, "导出超时后，系统会自动重试一次。", second ? [
    quote("manual", "批量导出手册 · 修订版", "超时任务进入待处理列表。用户须手动重试，系统不会再次发起导出。", 12, "refutes"),
    quote("test-timeout", "超时复现实验 · 运行记录", "注入超时后观察 60 秒，导出请求共 1 次，自动重试 0 次。", 13, "refutes"),
  ] : [quote("manual", "批量导出手册 · 初版", "导出任务超时后，系统会在 30 秒内自动重试一次。", 11)]);
  claim(2, "重复提交同一请求只会生成一个任务。", [
    quote("keys", "请求去重规则", "相同请求标识返回同一任务编号。", 14),
    ...(second ? [quote("test-replay", "重放实验 · 运行记录", "同一请求重放 3 次，任务表新增 1 行。", 15)] : []),
  ]);
  claim(3, second ? "导出记录至少保留 7 天。" : "导出记录保留 7 天。",
    [quote("history", "归档规则", second ? "导出历史的最短保留期为 7 天。" : "导出历史保留 7 天。", second ? 16 : 17)]);
  if (second) claim(4, "手动重试会沿用原任务编号。", [quote("retry", "人工重试说明", "重新执行时沿用原任务编号。", 18)]);
  else claim(5, "管理员可以取消排队中的任务。", [quote("queue", "队列管理", "管理员可在排队期间取消任务。", 19)]);
  claim(6, "导出结果采用 CSV 格式。", [quote("format", "导出格式", "批量导出的文件格式为 CSV。", 20)]);
  return view;
}
