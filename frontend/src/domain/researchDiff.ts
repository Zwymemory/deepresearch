// Compare only the public, finalized observations. Run-local IDs, dates and display titles
// are not cross-run evidence identities. No prose similarity or causal inference.
import { evidenceIndex, evidenceKey, type Claim, type EvidenceRef, type EvidenceView, type Link } from "./evidenceView";

export interface Observation { link: Link; evidence: EvidenceRef }
export interface Finding { claim: Claim; policy: string; observations: Observation[] }
export type Change = "verdict" | "evidence" | "stable" | "review" | "onlyA" | "onlyB";
export interface Difference {
  change: Change;
  before: Finding | null;
  after: Finding | null;
  notes: string[];
}
export type ResearchDiff = { ok: true; rows: Difference[] } | { ok: false; reason: string };
const hash = /^[0-9a-f]{64}$/;
const text = (v: unknown): v is string => typeof v === "string" && !!v.trim();

function findings(view: EvidenceView): Finding[] | string {
  if (view.schemaVersion !== "evidence-view/1" || !text(view.runId)) return "证据视图版本或运行标识异常。";
  if (view.availability !== "AVAILABLE" || view.limits?.completeProjection !== true)
    return "证据记录未完整返回，可能尚未完成、超出容量或不支持此执行模式。";
  if (view.publicationState !== "FINALIZED_REPORT" || !["SUCCEEDED", "INSUFFICIENT_EVIDENCE"].includes(view.runStatus))
    return "本轮没有已封存的最终报告。草稿和过程记录不参与比较。";
  const index = evidenceIndex(view);
  if (index.size !== view.evidence.length) return "证据身份重复。";
  const result: Finding[] = [];
  const seen = new Set<string>();
  for (const claim of view.claims) {
    if (claim.publicationState === "RECORDED_ONLY") continue;
    if (claim.publicationState !== "IN_FINALIZED_REPORT" || !text(claim.text) || !text(claim.identity.recordId)
        || seen.has(claim.identity.recordId)) return "结论身份或发布状态异常。";
    seen.add(claim.identity.recordId);
    if (!claim.comparisonKey || !hash.test(claim.comparisonKey)) return "缺少可用的范围标识，请确认后端已升级。";
    const decisions = view.decisions.filter((d) => d.claimId === claim.identity.recordId);
    const decision = decisions[0];
    if (decisions.length !== 1 || !text(decision.policyVersion) || decision.decisionStatus !== claim.decisionStatus
        || !["supported", "refuted", "contested", "insufficient"].includes(claim.decisionStatus))
      return "结论与判定记录不一致。";
    const decisive = ["supported", "refuted"].includes(claim.decisionStatus);
    if (decisive !== (decision.adoptedEvidenceIds.length > 0) || (decisive && decision.unresolvedEvidenceIds.length))
      return "判定与采纳状态不一致。";
    const observed = new Set<string>();
    const observations: Observation[] = [];
    const expected = [
      ...decision.adoptedEvidenceIds.map((id) => [id, "adopted"]),
      ...decision.unresolvedEvidenceIds.map((id) => [id, "unresolved"]),
      ...decision.dismissedEvidence.map(({ evidenceId }) => [evidenceId, "dismissed"]),
    ];
    const dispositions = new Map(expected.map(([id, status]) => [id, status]));
    if (expected.length !== dispositions.size || expected.length !== claim.evidenceLinks.length) return "证据处置记录不完整。";
    for (const link of claim.evidenceLinks) {
      const evidence = index.get(evidenceKey(link.evidenceId, link.evidenceVersion));
      if (!evidence || !text(evidence.sourceId) || !hash.test(evidence.snapshotSha256) || observed.has(link.evidenceId)
        || dispositions.get(link.evidenceId) !== link.disposition || !["supports", "refutes", "insufficient"].includes(link.relation)
        || !link.quote || !hash.test(link.quote.sha256)) return "引文、证据版本或处置记录无法核对。";
      if (link.disposition === "adopted" && link.relation !== (claim.decisionStatus === "supported" ? "supports" : "refutes"))
        return "判定与已采纳证据的方向不一致。";
      observed.add(link.evidenceId);
      observations.push({ link, evidence });
    }
    if (claim.decisionStatus === "contested" && !["supports", "refutes"].every((direction) =>
      observations.some(({ link }) => link.disposition === "unresolved" && link.relation === direction)))
      return "未能找到分歧双方的证据。";
    result.push({ claim, policy: decision.policyVersion, observations });
  }
  return result.length ? result : "本轮没有进入最终报告的结论。";
}

// A repeated receipt is not another source. Never match by title or by
// run-specific record ID. Controlled observations may get fresh artifact IDs.
function sourceKey(o: Observation) {
  return JSON.stringify([o.evidence.kind, o.evidence.sourceId]);
}

export function sourceChange(item: Observation, other: Finding | null, side: string) {
  if (!other) return null;
  const peers = other.observations.filter((o) => sourceKey(o) === sourceKey(item));
  if (!peers.length) return side === "A" ? "仅 A 轮引用" : "B 轮新增";
  if (!peers.some((o) => o.evidence.snapshotSha256 === item.evidence.snapshotSha256)) return "同源异版";
  return "两轮均引用";
}

function evidenceChanges(a: Finding, b: Finding): string[] {
  const notes = new Set<string>();
  const left = group(a.observations, sourceKey), right = group(b.observations, sourceKey);
  const added = [...right.keys()].filter((k) => !left.has(k));
  const removed = [...left.keys()].filter((k) => !right.has(k));
  if (added.length) notes.add("B 新增 " + added.length + " 个来源");
  if (removed.length) notes.add("B 未再引用 " + removed.length + " 个来源");
  if (added.some((k) => right.get(k)?.[0].evidence.kind === "controlled_test")
      && removed.some((k) => left.get(k)?.[0].evidence.kind === "controlled_test"))
    notes.add("受控回执已更换，代码或测试结果是否改变需另行核对");
  for (const [key, old] of left) {
    const next = right.get(key);
    if (!next) continue;
    const differs = (pick: (o: Observation) => unknown) => {
      const signature = (rows: Observation[]) => JSON.stringify([...new Set(rows.map((o) => JSON.stringify(pick(o))))].sort());
      return signature(old) !== signature(next);
    };
    const changes: string[] = [];
    if (differs((o) => o.evidence.snapshotSha256)) changes.push("同一来源的快照变化");
    if (differs((o) => o.link.quote?.sha256)) changes.push("引文变化");
    if (differs((o) => o.link.relation)) changes.push("证据关系变化");
    if (differs((o) => o.link.disposition)) changes.push("采纳状态变化");
    if (!changes.length && differs(({ evidence, link }) => [evidence.snapshotSha256, link.quote?.sha256,
      link.quote?.start, link.quote?.end, link.relation, link.disposition])) changes.push("引文位置或对应关系变化");
    for (const change of changes) notes.add(change);
  }
  if (a.policy !== b.policy) notes.add("核验策略版本变化");
  return [...notes];
}

function group<T>(rows: T[], key: (row: T) => string) {
  const map = new Map<string, T[]>();
  for (const row of rows) {
    const k = key(row);
    if (!map.has(k)) map.set(k, []);
    map.get(k)!.push(row);
  }
  return map;
}

function compare(a: EvidenceView, b: EvidenceView): ResearchDiff {
  if (a.runId === b.runId) return { ok: false, reason: "请选择两次不同的研究。" };
  const first = findings(a);
  if (typeof first === "string") return { ok: false, reason: "A 轮 · " + first };
  const second = findings(b);
  if (typeof second === "string") return { ok: false, reason: "B 轮 · " + second };
  const rows: Difference[] = [];
  const freeA = new Set(first), freeB = new Set(second);
  // Match identical propositions first. Only a single leftover per scope may be
  // presented for reading together. That suggestion never counts as a verdict flip.
  for (const exact of [true, false]) {
    const identity = ({ claim }: Finding) => JSON.stringify([claim.comparisonKey, claim.kind, exact ? claim.text : null]);
    const right = group([...freeB], identity);
    for (const [key, left] of group([...freeA], identity)) {
      const candidates = right.get(key);
      if (left.length !== 1 || candidates?.length !== 1) continue;
      const before = left[0], after = candidates[0];
      freeA.delete(before); freeB.delete(after);
      const notes = evidenceChanges(before, after);
      const flipped = before.claim.decisionStatus !== after.claim.decisionStatus;
      if (!exact) notes.unshift("同一记录范围，表述不同，需人工确认含义");
      else if (flipped && !notes.length) notes.push("可见证据和策略版本未变，无法从记录解释判定变化");
      rows.push({ before, after, notes, change: !exact ? "review" : flipped ? "verdict" : notes.length ? "evidence" : "stable" });
    }
  }
  for (const before of freeA) rows.push({ change: "onlyA", before, after: null, notes: ["B 轮未找到唯一匹配，不能据此推断结论被推翻"] });
  for (const after of freeB) rows.push({ change: "onlyB", before: null, after, notes: ["A 轮未找到唯一匹配，需核对原问题和适用范围"] });
  const order: Change[] = ["verdict", "evidence", "review", "onlyB", "onlyA", "stable"];
  return { ok: true, rows: rows.sort((x, y) => order.indexOf(x.change) - order.indexOf(y.change)) };
}

export function compareResearch(a: EvidenceView, b: EvidenceView): ResearchDiff {
  try { return compare(a, b); }
  catch { return { ok: false, reason: "记录格式不完整，未生成比较结果。" }; }
}
