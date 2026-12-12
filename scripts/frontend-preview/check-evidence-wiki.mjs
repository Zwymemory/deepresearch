// Node 24, a local Vite server and playwright-core. All API requests are intercepted.
// [CHROME_PATH=...] PLAYWRIGHT_CORE=/path/to/playwright-core node scripts/frontend-preview/check-evidence-wiki.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { exampleWiki, WIKI_ROUNDS } from "../../frontend/src/demo/wikiPreview.ts";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright-core");
const APP = new URL("/app/", process.env.REACT_PREVIEW_BASE || "http://127.0.0.1:5173");
assert(["localhost", "127.0.0.1", "[::1]"].includes(APP.hostname), "Use a local Vite server");
const expected = WIKI_ROUNDS.map((r) => r.runId);
const token = "wiki-local-" + Date.now().toString(36);
const button = (page, name) => page.getByRole("button", { name });
const archive = (id, project = "sample-export") => ({
  schema_version: "research-progress/1", project_id: project, source_run_id: id, run_status: "SUCCEEDED",
  original_goal: "合成研究 " + id, context_kind: "prior_progress", trusted_as_evidence: false,
});
async function fit(page) {
  const gap = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert(gap <= 0, "Horizontal overflow: " + gap);
}

async function session(browser, mode, width) {
  const mobile = width < 768;
  const context = await browser.newContext({ viewport: { width, height: mobile ? 844 : 1080 }, isMobile: mobile, hasTouch: mobile,
    reducedMotion: "reduce", serviceWorkers: "block", colorScheme: mobile ? "dark" : "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(6500);
  const failures = [], reads = [];
  const mock = { mode };
  page.on("pageerror", (e) => failures.push(e.message));
  await context.route("**/*", async (route) => {
    const request = route.request();
    const { origin, pathname, searchParams } = new URL(request.url());
    const reject = (why) => { failures.push(why); return route.abort(); };
    if (origin !== APP.origin) return reject("Non-local request");
    if (!pathname.startsWith("/api/")) return route.continue();
    if (mode === "demo" || request.method() !== "GET") return reject("Unexpected API call " + pathname);
    if (pathname === "/api/ping") return route.fulfill({ json: { preview: true } });
    const credentials = request.headers().authorization;
    const otherUser = credentials === "Bearer " + token + "-other";
    if (!otherUser && credentials !== "Bearer " + token) return reject("Wrong identity");
    if (pathname === "/api/research/tools/capabilities") return route.fulfill({ json: { webSearch: { configured: false } } });
    if (pathname === "/api/research/progress") {
      const items = [...expected.map((id) => archive(id)), archive("unrelated", "other-project"),
        { ...archive("failed"), run_status: "FAILED" }, ...Array.from({ length: 6 }, (_, i) => archive("extra-" + i))];
      return route.fulfill({ json: { schema_version: "research-progress-list/1", candidate_limit: 20, items: otherUser ? [] : items } });
    }
    if (otherUser || pathname !== "/api/research/projects/sample-export/wiki") return reject("Unexpected endpoint " + pathname);
    reads.push(searchParams.getAll("runId"));
    if (mock.mode === "denied") return route.fulfill({ status: 404, json: { errorCode: "WIKI_NOT_FOUND", message: "PRIVATE_BODY" } });
    const wiki = exampleWiki();
    wiki.pages[0].text = "仅模拟接口可见的结论";
    if (mock.mode === "wrong-order") wiki.runIds.reverse();
    if (mock.mode === "missing") wiki.sources.pop();
    return route.fulfill({ json: wiki });
  });
  const finish = async () => {
    assert.deepEqual(failures, []);
    if (mode !== "demo") assert(reads.length > 0);
    for (const runIds of reads) assert.deepEqual(runIds, expected);
    await context.close();
    console.log("PASS", mode, width);
  };
  return { page, mock, reads, finish };
}

async function demo(browser, width) {
  const { page, finish } = await session(browser, "demo", width);
  await page.goto(APP.href + "?state=wiki");
  const article = page.locator(".wiki-article");
  await article.waitFor();
  await page.getByText(/历史判定不代表当前事实/).waitFor();
  assert.deepEqual(await article.locator(".status-tag").allTextContents(), ["有证据支持", "被证据反驳", "存在记录的分歧"]);
  assert.match(await article.innerText(), /反驳 · 未解决/);
  assert.equal(await page.locator("html").getAttribute("data-theme"), width < 768 ? "smoked" : "ivory");
  await fit(page);
  if (width === 1440 && process.env.WIKI_SCREENSHOT) {
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: process.env.WIKI_SCREENSHOT, fullPage: true });
  }
  await article.locator("summary").first().click();
  assert.match(await article.locator("details[open]").innerText(), /快照 SHA-256\s+[a-f0-9]{64}/);
  await fit(page);
  const search = page.getByRole("searchbox", { name: "搜索 Wiki" });
  await search.fill("注入超时");
  assert.equal(await page.locator(".wiki-index nav button").count(), 1);
  await search.fill("归档规则");
  assert.equal(await page.locator(".wiki-index nav button").count(), 2);
  await button(article, /归档规则/).first().click();
  await article.getByText(/共关联 2 条结论/).waitFor();
  assert.equal(await article.locator(".wiki-links button").count(), 2);
  await fit(page);
  await button(article, /至少保留/).click();
  await article.getByRole("heading", { name: "导出记录至少保留 7 天。" }).waitFor();
  await button(page, "返回研究档案").click();
  await button(page, "项目证据 Wiki 示例").click();
  await article.waitFor();
  await finish();
}

async function connect(page, value) {
  await button(page, /连接与身份/).click();
  await page.getByLabel("Bearer Token").fill(value);
  await button(page, "保存并连接").click();
}

async function live(browser, mode) {
  const { page, mock, reads, finish } = await session(browser, mode, mode === "success" ? 390 : 1280);
  await page.goto(APP.href);
  await connect(page, token);
  await button(page, "研究档案（保存的研究进度）").click();
  await page.locator(".archive-item").first().waitFor();
  await button(page, "项目证据 Wiki").click();
  const boxes = page.locator(".wiki-picker").getByRole("checkbox");
  await boxes.first().waitFor();
  assert.equal(await boxes.count(), 9);
  if (mode === "success") {
    for (let i = 2; i < 8; i++) await boxes.nth(i).check();
    assert(await boxes.nth(8).isDisabled());
    await button(page, "清空选择").click();
    assert(await button(page, "查看证据 Wiki").isDisabled());
    await boxes.nth(0).check();
    await boxes.nth(1).check();
  }
  await boxes.nth(2).check();
  await fit(page);
  assert.equal(reads.length, 0);
  await button(page, "查看证据 Wiki").click();
  if (mode !== "success") {
    const alert = page.locator(".evidence-wiki [role=alert]");
    await alert.waitFor();
    assert.doesNotMatch(await alert.innerText(), /PRIVATE_BODY/);
    assert.equal(await page.locator(".wiki-article, .wiki-index").count(), 0);
    if (mode !== "denied") return finish();
    mock.mode = "success";
    await button(alert, "重试").click();
  }
  await page.getByRole("heading", { name: "仅模拟接口可见的结论" }).waitFor();
  await fit(page);
  await connect(page, token + "-other");
  await page.locator(".wiki-article").waitFor({ state: "detached" });
  assert.equal(await page.getByText("仅模拟接口可见的结论").count(), 0);
  await finish();
}

const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
try {
  for (const width of [1440, 390, 320]) await demo(browser, width);
  for (const mode of ["success", "denied", "wrong-order", "missing"]) await live(browser, mode);
} finally {
  await browser.close();
}
