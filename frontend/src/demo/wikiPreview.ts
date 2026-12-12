// Fixture only. Authenticated reads always use the server's complete Wiki projection.
import { EXAMPLE_ROUNDS, exampleEvidence } from "./diffPreview.ts";
import type { Wiki, WikiPage, WikiSource, WikiRound, WikiReference } from "../domain/projectWiki";

export const WIKI_ROUNDS: WikiRound[] = [
  ...EXAMPLE_ROUNDS,
  { projectId: "sample-export", runId: "demo-export-03", question: "复查开启自动补偿后的测试记录" },
];
const key = (n: number) => n.toString(16).padStart(2, "0").repeat(32);

export function exampleWiki(): Wiki {
  const pages = new Map<string, WikiPage>(), sources = new Map<string, WikiSource>();
  const runIds = WIKI_ROUNDS.map((r) => r.runId);
  for (const { runId } of EXAMPLE_ROUNDS) {
    const view = exampleEvidence(runId);
    for (const claim of view.claims) {
      const group = JSON.stringify([claim.comparisonKey, claim.text, claim.kind]);
      const page: WikiPage = pages.get(group) ?? {
        pageId: key(pages.size + 1), text: claim.text, kind: claim.kind, ambiguous: false,
        applicability: structuredClone(claim.applicability!), occurrences: [],
      };
      pages.set(group, page);
      const references = claim.evidenceLinks.map((link) => {
        const ref = view.evidence.find((e) => e.identity.recordId === link.evidenceId && e.identity.version === link.evidenceVersion)!;
        const source: WikiSource = sources.get(ref.sourceId) ?? {
          sourceKey: key(32 + sources.size), kind: ref.kind, title: ref.title, url: null, pageIds: [],
        };
        if (source.title !== ref.title) source.title = null;
        if (!source.pageIds.includes(page.pageId)) source.pageIds.push(page.pageId);
        sources.set(ref.sourceId, source);
        return { ...link, sourceKey: source.sourceKey, title: ref.title, url: ref.url, snapshotSha256: ref.snapshotSha256, quote: link.quote! };
      });
      page.occurrences.push({ runId, claimId: claim.identity.recordId, decisionStatus: claim.decisionStatus,
        policyVersion: "sample/1", references });
    }
  }
  // The third round retains two conflicting observations, with neither adopted.
  const page = [...pages.values()][0];
  const note = "启用自动补偿后，同一超时任务记录到一次自动重试。";
  const source: WikiSource = { sourceKey: key(64), kind: "controlled_test", title: "补偿开关实验", url: null, pageIds: [page.pageId] };
  const test: WikiReference = { sourceKey: source.sourceKey, evidenceId: "retry-test", evidenceVersion: 1,
    snapshotSha256: key(65), relation: "supports", disposition: "unresolved", title: source.title, url: null,
    quote: { start: 0, end: [...note].length, text: note, textAvailability: "AVAILABLE", sha256: key(66) } };
  const manual = page.occurrences[1].references[0];
  page.occurrences.push({ runId: runIds[2], claimId: "retry-review", decisionStatus: "contested", policyVersion: "sample/1",
    references: [test, { ...manual, evidenceId: "retry-manual", disposition: "unresolved" }] });
  return { schemaVersion: "project-evidence-wiki/1", projectId: WIKI_ROUNDS[0].projectId, runIds, trustedAsEvidence: false,
    limitations: ["HISTORICAL_RECORDS_ONLY", "NOT_CURRENT_FACTS", "NO_SOURCE_REFRESH", "SELECTED_RUNS_ONLY", "NO_INFERRED_MATCHES"],
    pages: [...pages.values()], sources: [...sources.values(), source] };
}
