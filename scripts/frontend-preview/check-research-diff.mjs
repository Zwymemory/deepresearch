// Node 24 + playwright-core. Start Vite first. All API responses are synthetic,
// including on the authenticated route. No Java service or provider is contacted.
// [CHROME_PATH=...] PLAYWRIGHT_CORE=/path/to/playwright-core node scripts/frontend-preview/check-research-diff.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { EXAMPLE_ROUNDS, exampleEvidence } from "../../frontend/src/demo/diffPreview.ts";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_CORE || "playwright-core");
const APP = new URL("/app/", process.env.REACT_PREVIEW_BASE || "http://127.0.0.1:5173");
assert(["localhost", "127.0.0.1", "[::1]"].includes(APP.hostname), "Use a local Vite server");
const ids = ["archive-round-a", "archive-round-b"];
const pathFor = (id) => `/api/research/workflows/${id}/evidence`;
const token = `preview-diff-${Date.now().toString(36)}`;
const archive = (run, project = "project-export") => ({
  schema_version: "research-progress/1", context_kind: "prior_progress", trusted_as_evidence: false,
  project_id: project, source_run_id: run, original_goal: `合成研究 · ${run}`, run_status: "SUCCEEDED",
  completed_work: [], unresolved_questions: [], next_steps: [], source_claims: [], source_evidence: [],
});

async function session(browser, scenario, width = 1280) {
  const mobile = width < 768;
  const context = await browser.newContext({
    viewport: { width, height: 840 }, reducedMotion: "reduce", serviceWorkers: "block",
    isMobile: mobile, hasTouch: mobile, colorScheme: mobile ? "dark" : "light",
  });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const failures = [], api = [], reads = new Set();
  page.on("pageerror", (error) => failures.push(error.message));
  const mock = { scenario };
  await context.route("**/*", async (route) => {
    const request = route.request();
    const { origin, pathname } = new URL(request.url());
    const reject = (why) => { failures.push(why); return route.abort(); };
    if (origin !== APP.origin) return reject("Non-local request");
    if (!pathname.startsWith("/api/")) return route.continue();
    api.push(pathname);
    if (scenario === "demo" || request.method() !== "GET") return reject("Unexpected API request: " + pathname);
    if (pathname === "/api/ping") return route.fulfill({ json: { preview: true } });
    if (request.headers().authorization !== "Bearer " + token) return reject("Wrong identity: " + pathname);
    if (pathname === "/api/research/tools/capabilities") return route.fulfill({ json: { webSearch: { configured: false } } });
    if (pathname === "/api/research/progress") {
      const items = [archive(ids[0]), archive("unrelated", "other-project"), { ...archive("failed"), run_status: "FAILED" }];
      if (scenario !== "single") items.push(archive(ids[1]));
      return route.fulfill({ json: { schema_version: "research-progress-list/1", candidate_limit: 20, items } });
    }
    const index = ids.findIndex((id) => pathname === pathFor(id));
    if (index < 0) return reject("Unknown API request: " + pathname);
    reads.add(pathname);
    const view = exampleEvidence(EXAMPLE_ROUNDS[index].runId);
    view.runId = ids[index];
    // A live-only title catches accidental fallback to the example on a successful request.
    view.evidence[0].title = "模拟接口返回的材料 · " + ids[index];
    if (index === 1) {
      if (mock.scenario === "denied") return route.fulfill({ status: 403, json: { message: "denied" } });
      if (mock.scenario === "wrong-run") view.runId = ids[0];
      if (mock.scenario === "incomplete") view.limits.completeProjection = false;
    }
    return route.fulfill({ json: view });
  });
  const finish = async () => {
    assert.deepEqual(failures, [], scenario);
    if (scenario === "demo") assert.deepEqual(api, []);
    else {
      assert(api.includes("/api/research/progress"));
      assert.deepEqual(reads, new Set(scenario === "single" ? [] : ids.map(pathFor)));
    }
    await context.close();
    console.log("PASS", scenario, width);
  };
  return { page, mock, finish };
}

const select = (page, side) => page.getByRole("combobox", { name: "研究 " + side });
const body = (page) => page.locator("#diff-detail");
const button = (page, name) => page.getByRole("button", { name });
const fit = async (page) => {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert(overflow <= 0, `Horizontal overflow: ${overflow}px`);
};

async function demo(browser, width) {
  const { page, finish } = await session(browser, "demo", width);
  await page.goto(APP.href + "?state=diff");
  await page.getByText(/合成示例/).first().waitFor();
  await body(page).waitFor();
  const choices = page.getByRole("navigation", { name: "选择结论" });
  const counts = await page.locator(".diff-summary b").allTextContents();
  assert.deepEqual(counts, ["1", "1", "1", "2", "1"]);
  await fit(page);
  const columns = body(page).locator(".diff-column");
  assert.match(await columns.first().innerText(), /30 秒内自动重试/);
  assert.match(await columns.last().innerText(), /自动重试 0 次/);
  await columns.first().locator("summary").first().click();
  const details = columns.first().locator("details[open]");
  assert.match(await details.innerText(), /[0-9a-f]{64}/);
  assert.match(await details.innerText(), /原文位置/);
  await fit(page);
  await page.getByRole("checkbox", { name: "隐藏未变化" }).check();
  assert.equal(await choices.getByRole("button").count(), 5);
  assert.equal(await choices.getByText("未变化").count(), 0);
  await choices.getByRole("button", { name: /待对读/ }).click();
  assert.match(await body(page).locator("h2").innerText(), /A .*保留 7 天。\s*B .*至少保留 7 天。/);
  await button(page, "交换两轮").click();
  await body(page).waitFor();
  assert.equal(await select(page, "A").inputValue(), EXAMPLE_ROUNDS[1].runId);
  assert.equal(await select(page, "B").inputValue(), EXAMPLE_ROUNDS[0].runId);
  assert.match(await columns.first().innerText(), /自动重试 0 次/);
  assert.match(await columns.last().innerText(), /30 秒内自动重试/);
  await fit(page);
  await finish();
}

async function live(browser, scenario) {
  const { page, mock, finish } = await session(browser, scenario);
  await page.goto(APP.href);
  await button(page, /连接与身份/).click();
  await page.getByLabel("Bearer Token").fill(token);
  await button(page, "保存并连接").click();
  await button(page, "研究档案（保存的研究进度）").click();
  await page.locator(".archive-item").first().waitFor();
  await button(page, "对比两轮研究").click();
  const view = page.locator(".research-diff");
  await view.getByText(/已发布报告/).waitFor();
  if (scenario !== "single") {
    assert.equal(await select(page, "A").inputValue(), ids[0]);
    assert.equal(await select(page, "B").inputValue(), ids[1]);
    assert.equal(await select(page, "B").locator("option").count(), 1);
  }
  if (scenario !== "success") {
    const reason = {
      single: /缺少同一项目的两轮/, denied: /B 轮.*访问权限/,
      "wrong-run": /B 轮.*不匹配/, incomplete: /B 轮.*未完整返回/,
    }[scenario];
    await view.getByText(reason).first().waitFor();
    assert.equal(await view.locator(".diff-body, .diff-summary, #diff-detail").count(), 0);
    if (scenario !== "denied") return finish();
    mock.scenario = "success";
    await view.getByRole("button", { name: "重试" }).click();
  }
  await body(page).waitFor();
  assert.equal(await view.locator('[data-change="verdict"]').count(), 1);
  for (const id of ids) await body(page).getByText("模拟接口返回的材料 · " + id).waitFor();
  await button(page, "返回研究档案").click();
  await page.locator(".archive-item").first().waitFor();
  await finish();
}

const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
try {
  for (const width of [1440, 390, 320]) await demo(browser, width);
  for (const scenario of ["success", "denied", "wrong-run", "incomplete", "single"]) await live(browser, scenario);
} finally {
  await browser.close();
}
