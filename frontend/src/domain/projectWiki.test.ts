import { describe, expect, it } from "vitest";
import { exampleWiki } from "../demo/wikiPreview";
import { parseWiki, wikiCandidates, WikiContractError, type Wiki } from "./projectWiki";
import { parseSnapshot } from "./progressMemory";
import { getProjectWiki, wikiError } from "../api/wiki";
import { ApiError } from "../api/http";

function snapshot(run: string, project = "project", status = "SUCCEEDED") {
  return parseSnapshot({ schema_version: "research-progress/1", context_kind: "prior_progress", trusted_as_evidence: false,
    project_id: project, source_run_id: run, run_status: status });
}

describe("read-only project evidence wiki", () => {
  it("only offers projects with multiple distinct eligible rounds", () => {
    const groups = wikiCandidates([snapshot("a"), snapshot("b", "other"), snapshot("c", "project", "FAILED"),
      snapshot("a"), snapshot("d", "project", "INSUFFICIENT_EVIDENCE")]);
    expect(groups.map((rows) => rows.map((r) => r.runId))).toEqual([["a", "d"]]);
  });

  it("keeps a complete ordered history, different wordings and reverse links", () => {
    const w = exampleWiki();
    const wiki = parseWiki(w, w.projectId, w.runIds);
    expect(wiki.pages[0].occurrences.map((o) => o.decisionStatus)).toEqual(["supported", "refuted", "contested"]);
    const history = wiki.sources.find((s) => s.title === "归档规则")!;
    expect(wiki.pages.filter((p) => history.pageIds.includes(p.pageId)).map((p) => p.text))
      .toEqual(["导出记录保留 7 天。", "导出记录至少保留 7 天。"]);
  });

  it("accepts omitted excerpts, renamed sources and single ambiguous records", () => {
    const w = exampleWiki();
    const ref = w.pages[0].occurrences[0].references[0];
    expect(w.sources.find((s) => s.sourceKey === ref.sourceKey)?.title).toBeNull();
    ref.quote.text = null;
    ref.quote.textAvailability = "OMITTED_SIZE_LIMIT";
    w.pages[2].ambiguous = true;
    expect(parseWiki(w, w.projectId, w.runIds)).toBe(w);
  });

  const invalid: [string, (data: Wiki) => void][] = [
    ["unrecognized schema", (w) => Object.assign(w, { schemaVersion: "project-evidence-wiki/2" })],
    ["trusted history", (w) => Object.assign(w, { trustedAsEvidence: true })],
    ["wrong project", (w) => { w.projectId = "other"; }],
    ["reordered run IDs", (w) => w.runIds.reverse()],
    ["missing round", (w) => w.pages[0].occurrences.pop()],
    ["repeated occurrence", (w) => w.pages[0].occurrences.push(w.pages[0].occurrences[0])],
    ["invalid applicability", (w) => { w.pages[0].applicability.validAt = null; }],
    ["unknown verdict", (w) => { w.pages[0].occurrences[0].decisionStatus = "__proto__"; }],
    ["mixed ambiguous page", (w) => { w.pages[0].ambiguous = true; }],
    ["duplicate page", (w) => w.pages.push(w.pages[0])],
    ["duplicate source", (w) => w.sources.push(w.sources[0])],
    ["orphan source", (w) => w.sources.pop()],
    ["missing backlink", (w) => w.sources.find((s) => s.pageIds.length === 2)!.pageIds.pop()],
    ["forged backlink", (w) => { w.sources[0].pageIds = [w.pages[1].pageId]; }],
    ["unknown disposition", (w) => { w.pages[0].occurrences[0].references[0].disposition = "unknown"; }],
    ["bad fingerprint", (w) => { w.pages[0].occurrences[0].references[0].snapshotSha256 = "bad"; }],
    ["quote text mismatch", (w) => { w.pages[0].occurrences[0].references[0].quote.text = null; }],
    ["quote range", (w) => { w.pages[0].occurrences[0].references[0].quote.end = -1; }],
  ];
  it.each(invalid)("rejects the whole response on %s", (_, change) => {
    const wiki = exampleWiki(), ids = [...wiki.runIds], project = wiki.projectId;
    change(wiki);
    expect(() => parseWiki(wiki, project, ids)).toThrow(WikiContractError);
  });

  it("uses an authenticated, uncacheable GET with repeated parameters in selection order", async () => {
    const wiki = exampleWiki();
    const signal = new AbortController().signal;
    const result = await getProjectWiki({ origin: "http://localhost", token: "fixture", fetch: async (url, init) => {
      expect(String(url)).toBe("http://localhost/api/research/projects/sample-export/wiki?runId=demo-export-01&runId=demo-export-02&runId=demo-export-03");
      expect(init).toMatchObject({ method: "GET", cache: "no-store", headers: { Authorization: "Bearer fixture" }, signal });
      return Response.json(wiki);
    } }, wiki.projectId, wiki.runIds, signal);
    expect(result).toEqual(wiki);
  });

  it("does not fetch an invalid selection or send a request without an identity", async () => {
    let requests = 0;
    const ctx = { origin: "", token: "fixture", fetch: async () => { requests++; return new Response(); } };
    for (const ids of [["a"], ["a", "a"], ["a,b", "c"], Array.from({ length: 9 }, (_, i) => String(i))])
      await expect(getProjectWiki(ctx, "project", ids)).rejects.toThrow(WikiContractError);
    await expect(getProjectWiki({ ...ctx, token: "" }, "project", ["a", "b"])).rejects.toThrow(ApiError);
    expect(requests).toBe(0);
  });

  it("never renders an untrusted HTTP response body in the failure notice", () => {
    for (const status of [400, 401, 403, 404, 409, 500, 503])
      expect(wikiError(new ApiError("PRIVATE_BODY", status))).not.toContain("PRIVATE_BODY");
    expect(wikiError(new ApiError("", 409, "EVIDENCE_VIEW_INTEGRITY_INVALID"))).toContain("完整性");
  });
});
