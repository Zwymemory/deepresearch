import type { Applicability, Link, Quote } from "./evidenceView";
import type { ProgressSnapshot } from "./progressMemory";

export interface WikiRound { runId: string; projectId: string; question: string }
export interface WikiReference extends Link {
  sourceKey: string; snapshotSha256: string; title: string | null; url: string | null; quote: Quote;
}
export interface Occurrence {
  runId: string; claimId: string; decisionStatus: string; policyVersion: string; references: WikiReference[];
}
export interface WikiPage {
  pageId: string; text: string; kind: string; applicability: Applicability; ambiguous: boolean; occurrences: Occurrence[];
}
export interface WikiSource {
  sourceKey: string; kind: string; title: string | null; url: string | null; pageIds: string[];
}
export interface Wiki {
  schemaVersion: "project-evidence-wiki/1"; projectId: string; runIds: string[]; trustedAsEvidence: false;
  limitations: string[]; pages: WikiPage[]; sources: WikiSource[];
}

export function wikiCandidates(items: ProgressSnapshot[]): WikiRound[][] {
  const projects = new Map<string, WikiRound[]>();
  for (const item of items) {
    if (!["SUCCEEDED", "INSUFFICIENT_EVIDENCE"].includes(item.runStatus)) continue;
    const { projectId, sourceRunId: runId } = item;
    const rounds = projects.get(projectId) ?? [];
    if (!rounds.some((r) => r.runId === runId)) {
      rounds.push({ projectId, runId, question: item.currentQuestion || item.originalGoal });
      projects.set(projectId, rounds);
    }
  }
  return [...projects.values()].filter((rounds) => rounds.length > 1);
}

export class WikiContractError extends Error {}
function requireWiki(condition: unknown): asserts condition {
  if (!condition) throw new WikiContractError("Wiki 数据与所选研究不一致或引用不完整。");
}
const text = (v: unknown) => typeof v === "string" && !!v.trim();
const hash = (v: unknown) => typeof v === "string" && /^[0-9a-f]{64}$/.test(v);
const nullable = (v: unknown) => v === null || typeof v === "string";

export function validateSelection(projectId: string, runIds: string[]) {
  requireWiki(text(projectId) && runIds.length >= 2 && runIds.length <= 8
    && runIds.every((r) => /^[A-Za-z0-9_.:-]{1,64}$/.test(r)) && new Set(runIds).size === runIds.length);
}

// Validate the whole read before presenting it. The server groups by scope and text.
// Never join on a title, URL, position, or claim ID from another run.
export function parseWiki(raw: unknown, projectId: string, runIds: string[]): Wiki {
  validateSelection(projectId, runIds);
  const wiki = raw as Wiki;
  requireWiki(wiki?.schemaVersion === "project-evidence-wiki/1" && wiki.trustedAsEvidence === false
    && wiki.projectId === projectId && Array.isArray(wiki.runIds) && wiki.runIds.length === runIds.length
    && wiki.runIds.every((id, i) => id === runIds[i]) && Array.isArray(wiki.limitations) && wiki.limitations.every(text)
    && Array.isArray(wiki.pages) && Array.isArray(wiki.sources));
  const backlinks = new Map<string, Set<string>>();
  for (const source of wiki.sources) {
    requireWiki(hash(source?.sourceKey) && !backlinks.has(source.sourceKey)
      && ["knowledge", "controlled_test", "web"].includes(source.kind) && nullable(source.title) && nullable(source.url)
      && Array.isArray(source.pageIds) && source.pageIds.length && new Set(source.pageIds).size === source.pageIds.length);
    backlinks.set(source.sourceKey, new Set());
  }
  const claims = new Set<string>(), pages = new Set<string>(), covered = new Set<string>();
  for (const page of wiki.pages) {
    requireWiki(hash(page?.pageId) && !pages.has(page.pageId) && text(page.text) && text(page.kind)
      && typeof page.ambiguous === "boolean" && Array.isArray(page.occurrences) && page.occurrences.length
      && (!page.ambiguous || page.occurrences.length === 1));
    pages.add(page.pageId);
    const scope = page.applicability;
    requireWiki(Array.isArray(scope?.conditions) && scope.conditions.every(text));
    for (const field of [scope.version, scope.validAt]) {
      requireWiki(field?.status === "known" ? text(field.value) : field?.status === "unknown" && field.value === null);
    }
    let last = -1;
    for (const occurrence of page.occurrences) {
      const index = runIds.indexOf(occurrence?.runId);
      requireWiki(index > last && text(occurrence.claimId) && text(occurrence.policyVersion)
        && ["supported", "refuted", "contested", "insufficient"].includes(occurrence.decisionStatus)
        && Array.isArray(occurrence.references));
      last = index;
      covered.add(occurrence.runId);
      const key = JSON.stringify([occurrence.runId, occurrence.claimId]);
      requireWiki(!claims.has(key));
      claims.add(key);
      const seen = new Set<string>();
      for (const ref of occurrence.references) {
        const links = backlinks.get(ref?.sourceKey);
        requireWiki(links && text(ref.evidenceId) && !seen.has(ref.evidenceId)
          && Number.isSafeInteger(ref.evidenceVersion) && ref.evidenceVersion > 0 && hash(ref.snapshotSha256)
          && ["supports", "refutes", "insufficient"].includes(ref.relation)
          && ["adopted", "unresolved", "dismissed"].includes(ref.disposition)
          && nullable(ref.title) && nullable(ref.url));
        links.add(page.pageId);
        seen.add(ref.evidenceId);
        const q = ref.quote;
        requireWiki(hash(q?.sha256) && Number.isSafeInteger(q.start) && Number.isSafeInteger(q.end)
          && q.start >= 0 && q.end > q.start && ((q.textAvailability === "AVAILABLE" && text(q.text))
            || (q.textAvailability === "OMITTED_SIZE_LIMIT" && q.text === null)));
      }
    }
  }
  requireWiki(covered.size === runIds.length);
  for (const source of wiki.sources) {
    const expected = backlinks.get(source.sourceKey)!;
    requireWiki(expected.size === source.pageIds.length && source.pageIds.every((id) => expected.has(id)));
  }
  return wiki;
}
