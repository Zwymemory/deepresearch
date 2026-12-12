import { describe, expect, it } from "vitest";
import { sendTurn, type Submission } from "./conversation";

const request: Submission = {
  key: "repeat-key", body: { mode: "auto", message: "补查当前公告", sessionId: "conv-1", intentProvider: "mlx" },
};
const turn = {
  sessionId: "conv-1", message: request.body.message, status: "research_required", route: "research",
  context: {}, answer: "请确认", usage: { modelCalls: 0 },
};

describe("light conversation", () => {
  it("posts only to conversation turns and preserves the exact idempotency key", async () => {
    const ctx = { origin: "https://example.test", token: "demo", fetch: async (url: RequestInfo | URL, init?: RequestInit) => {
      expect(url).toEqual("https://example.test/api/conversation/turns");
      expect(init?.redirect).toBe("error");
      expect(new Headers(init?.headers).get("Idempotency-Key")).toBe(request.key);
      expect(init?.body).toBe(JSON.stringify(request.body));
      return Response.json(turn);
    }};
    expect(await sendTurn(ctx, request, new AbortController().signal)).toEqual(turn);
  });
  it("rejects unauthenticated calls before fetching", async () => {
    let calls = 0;
    const ctx = { origin: "", token: "", fetch: async () => { calls++; return Response.json(turn); } };
    await expect(sendTurn(ctx, request, new AbortController().signal)).rejects.toMatchObject({status: 401});
    expect(calls).toBe(0);
  });
  it.each([{sessionId:"conv-2"},{message:"another question"},{status:"unknown"},
    {route:"chat"},{usage:{modelCalls:2}},{context:null}])("rejects inconsistent responses %j", async (change) => {
    const ctx = { origin: "", token: "demo", fetch: async () => Response.json({...turn, ...change}) };
    await expect(sendTurn(ctx, request, new AbortController().signal)).rejects.toThrow();
  });
});
