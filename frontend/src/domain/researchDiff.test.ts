import { describe, expect, it } from "vitest";
import { exampleEvidence, EXAMPLE_ROUNDS } from "../demo/diffPreview";
import { compareResearch } from "./researchDiff";
import type { EvidenceView } from "./evidenceView";

const pair = () => EXAMPLE_ROUNDS.map(({ runId }) => exampleEvidence(runId));
function compare(a: EvidenceView, b: EvidenceView) {
  const result = compareResearch(a, b);
  if (!result.ok) throw new Error(result.reason);
  return result.rows;
}
function copy(a: EvidenceView): EvidenceView { return { ...structuredClone(a), runId: "another" }; }

describe("research comparison", () => {
  it("distinguishes different verdicts, changed evidence, rewording, unmatched and stable rows", () => {
    const [a, b] = pair();
    const original = structuredClone([a, b]);
    const rows = compare(a, b);
    expect(rows.map((r) => r.change)).toEqual(["verdict", "evidence", "review", "onlyB", "onlyA", "stable"]);
    expect(rows[0].notes).toEqual(["B 新增 1 个来源", "同一来源的快照变化", "引文变化", "证据关系变化"]);
    expect(rows[1].notes).toEqual(["B 新增 1 个来源"]);
    expect(rows[2].notes[0]).toContain("人工确认");
    expect([a, b]).toEqual(original);
    expect(compare(b, a)[0].notes).toContain("B 未再引用 1 个来源");
  });

  it("ignores run-local IDs, titles, arrival order, read times and recorded-only claims", () => {
    const [a] = pair(), b = copy(a);
    b.claims.reverse(); b.decisions.reverse(); b.evidence.reverse();
    b.claims.push({ ...a.claims[0], publicationState: "RECORDED_ONLY" });
    b.evidence.forEach((e) => { e.title = null; e.observedAt = null; });
    expect(compare(a, b).map((r) => r.change)).toEqual(Array(5).fill("stable"));
  });

  it("does not align homonyms in different scopes or guess among duplicate propositions", () => {
    const [a, b] = pair();
    b.claims[0].comparisonKey = "0".repeat(64);
    expect(compare(a, b).filter((r) => r.change === "verdict")).toHaveLength(0);
    const duplicate = { ...a.claims[1], identity: { ...a.claims[1].identity, recordId: "duplicate" } };
    a.claims.push(duplicate); a.decisions.push({ ...a.decisions[1], claimId: "duplicate" });
    const rows = compare(a, b).filter((r) => (r.before ?? r.after)?.claim.text === duplicate.text);
    expect(rows.map((r) => r.change)).toEqual(["onlyB", "onlyA", "onlyA"]);
  });

  it("exposes a change of policy and does not count a repeated original twice", () => {
    const [a] = pair(), b = copy(a);
    b.decisions[0].policyVersion = "sample/2";
    const duplicate = structuredClone(b.evidence[1]);
    duplicate.identity.recordId = "new-receipt";
    b.evidence.push(duplicate);
    b.claims[1].evidenceLinks.push({ ...b.claims[1].evidenceLinks[0], evidenceId: "new-receipt" });
    b.decisions[1].adoptedEvidenceIds.push("new-receipt");
    const rows = compare(a, b);
    expect(rows[0].notes).toEqual(["核验策略版本变化"]);
    expect(rows.filter((r) => r.change !== "stable")).toHaveLength(1);
  });

  it("flags changed disposition on the same quote even when the visible text is omitted", () => {
    const [, a] = pair(), b = copy(a);
    const link = b.claims[0].evidenceLinks[0];
    link.disposition = "dismissed";
    b.decisions[0].adoptedEvidenceIds.shift();
    b.decisions[0].dismissedEvidence.push({ evidenceId: link.evidenceId });
    link.quote!.text = null;
    link.quote!.textAvailability = "OMITTED_SIZE_LIMIT";
    expect(compare(a, b)[0].notes).toEqual(["采纳状态变化"]);
    b.evidence[1].sourceId = "fresh-test-artifact";
    expect(compare(a, b)[0].notes.join(" ")).toContain("受控回执已更换");
  });

  it("treats insufficient as a decision, with no promotion of unresolved links", () => {
    const [a] = pair(), b = copy(a);
    const claim = b.claims[0], decision = b.decisions[0];
    decision.decisionStatus = claim.decisionStatus = "insufficient";
    decision.unresolvedEvidenceIds = decision.adoptedEvidenceIds;
    decision.adoptedEvidenceIds = [];
    claim.evidenceLinks[0].disposition = "unresolved";
    b.runStatus = "INSUFFICIENT_EVIDENCE";
    const row = compare(a, b)[0];
    expect(row.change).toBe("verdict");
    expect(row.after?.claim.decisionStatus).toBe("insufficient");
  });

  it.each(["BOUNDED_OUT", "RECORDED_INCOMPLETE", "NO_RECORDS_YET", "UNSUPPORTED_MODE"])("rejects %s rather than reporting deletions", (availability) => {
    const [a, b] = pair(); b.availability = availability;
    expect(compareResearch(a, b).ok).toBe(false);
  });

  it("rejects same-run, unsealed, inconsistent, legacy and unresolvable inputs as a whole", () => {
    const [a] = pair();
    expect(compareResearch(a, a).ok).toBe(false);
    const corruptions: ((b: EvidenceView) => void)[] = [
      (b) => { b.limits.completeProjection = false; }, (b) => { b.publicationState = "RECORDED_ONLY"; },
      (b) => { b.claims[0].comparisonKey = null; }, (b) => { b.decisions.pop(); },
      (b) => { b.evidence[0].identity.version++; }, (b) => { b.evidence.push(b.evidence[0]); },
      (b) => { b.claims[0].evidenceLinks[0].disposition = "unresolved"; },
      (b) => { b.claims[0].evidenceLinks[0].relation = "refutes"; },
      (b) => { b.claims[0].evidenceLinks[0].quote = null; }, (b) => { b.runStatus = "CANCELLED"; },
    ];
    for (const corrupt of corruptions) {
      const b = copy(a); corrupt(b);
      expect(compareResearch(a, b).ok).toBe(false);
    }
  });
});
