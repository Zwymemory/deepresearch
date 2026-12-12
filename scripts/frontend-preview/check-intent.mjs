// Node 24 + playwright-core. Run a local Vite server first. The browser only reads
// static assets and mocked HTTP responses. No backend, classifier or model is used.
// [CHROME_PATH=...] PLAYWRIGHT_CORE=/path/to/playwright-core node scripts/frontend-preview/check-intent.mjs
// Optional INTENT_SCREENSHOT=docs/images/intent-replay.png saves the first offline viewport.
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || "playwright-core");
const APP = new URL("/app/", process.env.REACT_PREVIEW_BASE || "http://127.0.0.1:5173");
assert(["localhost", "127.0.0.1", "[::1]"].includes(APP.hostname), "Use a local Vite server");
const token = "intent-local-" + Date.now().toString(36);
const sessionId = "conv-A";
const samples = [
  { provider: "rules", message: "帮我解释一下什么是任务幂等。", status: "completed", route: "chat",
    action: "CONVERSE", reason: "conversation_rule", answer: "模拟答复：同一请求重复执行，结果保持一致。" },
  { provider: "mlx", message: "上次讨论过这个问题，能再核实现在的情况吗？", reviewedRule: "history", status: "clarification_required", route: "followup",
    action: "CLARIFY", reason: "uncertain", answer: "模拟澄清：你想比较的是任务重试还是事件重放？" },
  { provider: "jev", message: "不用查公开网页，请查知识库里新版本的重试规则，列出修改日期与依据。", reviewedRule: "protected_text", status: "research_required", route: "research",
    action: "HANDOFF", reason: "additional_evidence", answer: "模拟交接：需要查阅新版资料，尚未创建研究任务。" },
];
const button = (page, name) => page.getByRole("button", { name });
async function fit(page) {
  await page.evaluate(() => document.fonts.ready);
  const gap = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  assert(gap <= 0, "Page overflows horizontally by " + gap);
  for (const control of await page.locator("select:visible, textarea:visible").all()) {
    const box = await control.boundingBox();
    assert(box && box.width > 0 && box.x >= -1 && box.x + box.width <= page.viewportSize().width + 1,
      "A form control is outside the viewport");
  }
}

async function session(browser, mode, width) {
  const mobile = width < 768;
  const context = await browser.newContext({ viewport: { width, height: mobile ? 844 : 960 }, isMobile: mobile, hasTouch: mobile,
    reducedMotion: "reduce", colorScheme: mobile ? "dark" : "light", serviceWorkers: "block" });
  const page = await context.newPage();
  page.setDefaultTimeout(7500);
  const failures = [], posts = [];
  let credential = token;
  async function connect(nextToken, user = "sample-user") {
    await button(page, /连接与身份/).click();
    await page.getByLabel("User", { exact: true }).fill(user);
    await page.getByLabel("Bearer Token").fill(nextToken);
    credential = nextToken;
    await button(page, "保存并连接").click();
    await page.getByRole("dialog").waitFor({ state: "hidden" });
  }
  page.on("pageerror", (e) => failures.push(e.message));
  await context.route("**/*", async (route) => {
    const request = route.request();
    const { origin, pathname } = new URL(request.url());
    const reject = (reason) => { failures.push(reason); return route.abort(); };
    if (origin !== APP.origin) return reject("Non-local request");
    if (pathname.startsWith("/app/") && request.method() === "GET") return route.continue();
    if (mode === "demo") return reject("Unexpected demo request: " + pathname);
    if (pathname === "/api/ping" && request.method() === "GET") return route.fulfill({ json: { preview: true } });
    const headers = request.headers();
    if (headers.authorization !== "Bearer " + credential) return reject("Wrong identity at " + pathname);
    if (pathname === "/api/research/tools/capabilities" && request.method() === "GET")
      return route.fulfill({ json: { webSearch: { configured: false } } });
    if (pathname !== "/api/conversation/turns" || request.method() !== "POST")
      return reject("Unexpected endpoint: " + request.method() + " " + pathname);
    const raw = request.postData(), key = headers["idempotency-key"];
    if (!raw || !key?.trim()) return reject("Missing conversation body or idempotency key");
    posts.push({ raw, key });
    const body = JSON.parse(raw);
    const sample = samples.find((s) => s.message === body.message);
    if (!sample || body.intentProvider !== sample.provider || body.mode !== "auto") return reject("Unexpected conversation body");
    // Simulate losing the first handoff response, so only an explicit, identical retry is safe.
    if (sample.action === "HANDOFF" && posts.length === 3) return route.abort("connectionreset");
    const { provider, message, route: destination, status, action, reason, answer } = sample;
    const score = provider === "rules" ? null : { probability: provider === "jev" ? 0.99 : 0.5, state: "ok",
      model: provider === "jev" ? "jev-latest" : "mlx-local", inputTokens: 55, outputTokens: 1, elapsedMs: 140 };
    return route.fulfill({ json: { sessionId, message, status, route: destination, answer,
      context: { routing: { schemaVersion: "conversation-routing/1", action, reason, provider, score, reviewedRule: sample.reviewedRule } },
      usage: { modelCalls: action === "CONVERSE" ? 1 : 0 } } });
  });
  const finish = async () => {
    assert.deepEqual(failures, []);
    assert.equal(posts.length, mode === "demo" ? 0 : 4);
    await context.close();
    console.log("PASS", mode, width);
  };
  return { page, posts, finish, connect };
}

async function demo(browser, width) {
  const { page, finish } = await session(browser, "demo", width);
  await page.goto(APP.href + "?state=intent");
  const picker = page.getByRole("combobox", { name: "选择样本" });
  const mistakes = page.getByRole("checkbox", { name: /只看错例/ });
  const reviewed = page.getByRole("checkbox", { name: /只看复核/ });
  const firstRound = button(page, "首轮 40 题");
  const blind = button(page, "新题盲测");
  const totals = page.getByRole("group", { name: "全组统计" });
  const result = page.getByRole("article");
  async function comparisonVisible() {
    await totals.getByText(/^原策略答对/).waitFor();
    await totals.getByText(/^改进策略答对/).waitFor();
    await result.locator("h2").waitFor();
    const fields = result.getByRole("group", { name: "分类对照" });
    await fields.getByText(/^预期分类/).waitFor();
    await fields.getByText(/^原策略/).waitFor();
    await fields.getByText(/^改进策略/).waitFor();
    await fields.getByText(/^LoRA 单独分类/).waitFor();
    await fields.getByText(/补查资料分数 \d+\.\d{4}/).waitFor();
    await result.getByText(/已复核「|未触发规则复核/).waitFor();
  }
  await picker.waitFor();
  assert.equal(await firstRound.getAttribute("aria-pressed"), "true");
  await comparisonVisible();
  const options = picker.locator("option");
  const all = await options.allTextContents();
  assert.equal(all.length, 40);
  await fit(page);
  if (width === 1440 && process.env.INTENT_SCREENSHOT)
    await page.screenshot({ path: process.env.INTENT_SCREENSHOT, animations: "disabled" });
  await mistakes.check();
  const wrong = await options.allTextContents();
  assert.equal(wrong.length, 8);
  assert.equal(new Set(wrong).size, 8);
  const before = await picker.inputValue();
  const index = await picker.evaluate((el) => el.selectedIndex === 7 ? 0 : 7);
  await picker.selectOption({ index });
  assert.notEqual(await picker.inputValue(), before);
  assert.equal(await result.locator("h2").textContent(), wrong[index].replace(/^\d+\s+/, ""));
  assert.match(await result.innerText(), /与标注不符/);
  await fit(page);
  await mistakes.uncheck();
  assert.deepEqual(await options.allTextContents(), all);
  await reviewed.check();
  await mistakes.check();
  assert.deepEqual((await options.allTextContents()).map(s => s.slice(0, 3)), ["003","005","026","029","036","040"]);
  await mistakes.uncheck();
  if (await options.count()) await result.getByText(/已复核「/).waitFor();
  else await page.getByText(/没有符合条件的样本/).waitFor();
  // The blind set is independent. Only check controls and structure, with no
  // assumptions about its examples, sample count, outcomes or model scores.
  await blind.click();
  assert.equal(await blind.getAttribute("aria-pressed"), "true");
  assert(!await mistakes.isChecked() && !await reviewed.isChecked());
  await comparisonVisible();
  await fit(page);
  const confirm = button(page, "独立确认");
  await confirm.click();
  assert.equal(await confirm.getAttribute("aria-pressed"), "true");
  assert.equal(await options.count(), 80);
  await comparisonVisible();
  await fit(page);
  await firstRound.click();
  assert.deepEqual(await options.allTextContents(), all);
  await finish();
}

async function live(browser, width) {
  const { page, posts, finish, connect } = await session(browser, "live", width);
  await page.goto(APP.href);
  await connect(token);
  const researchSession = page.getByPlaceholder("延续既有会话时填写");
  await page.getByText("会话选项", { exact: true }).click();
  await researchSession.fill("prior-research-session");
  await button(page, /先聊一轮/).click();
  const question = page.getByRole("textbox", { name: "对话问题" });
  const provider = page.getByRole("combobox", { name: "意图判断" });
  const send = button(page, "发送问题");
  const handoff = button(page, "带入研究表单");
  await provider.waitFor();
  await page.getByText(/本地判断意图.*回答或摘要.*外部模型/).waitFor();
  assert.deepEqual((await provider.locator("option").evaluateAll((options) => options.map((o) => o.value))).sort(),
    ["jev", "mlx", "rules"]);
  for (const sample of samples) {
    await question.fill(sample.message);
    await provider.selectOption(sample.provider);
    if (sample.provider === "jev") {
      const consent = page.getByRole("checkbox", { name: /同意发送本条问题给 TypeSafe/ });
      assert(!await consent.isChecked());
      assert(await send.isDisabled(), "An external classifier needs explicit consent");
      assert.equal(posts.length, 2);
      await consent.check();
      await question.fill(sample.message + "修改");
      assert(!await consent.isChecked() && await send.isDisabled(), "Consent only applies to the current message");
      await question.fill(sample.message);
      await consent.check();
    }
    await fit(page);
    await send.click();
    if (sample.action === "HANDOFF") {
      const retry = button(page, "按原请求重试");
      await retry.waitFor();
      assert.equal(posts.length, 3);
      assert(!await handoff.isVisible());
      assert(await question.isDisabled() && await provider.isDisabled(), "A pending retry must keep its request frozen");
      assert(await button(page, /返回研究表单/).isDisabled());
      for (const name of [/返回新研究/, /研究档案/, /最近的研究/, /连接与身份/]) {
        await button(page, name).click();
        assert(!await page.getByRole("dialog").isVisible() && await retry.isVisible());
      }
      await page.getByText(/对话结果尚未确认/).first().waitFor();
      const [dialog] = await Promise.all([page.waitForEvent("dialog"), page.close({ runBeforeUnload: true })]);
      assert.equal(dialog.type(), "beforeunload");
      await dialog.dismiss();
      assert(await retry.isVisible());
      assert(await page.evaluate(([message, key]) =>
        [localStorage, sessionStorage].every((storage) =>
          Object.values(storage).every((value) => !value.includes(message) && !value.includes(key))),
        [sample.message, posts[2].key]), "Never persist the unresolved message or its key");
      await fit(page);
      await retry.click();
    }
    await page.getByText(sample.answer, { exact: true }).waitFor();
    if (sample.action !== "HANDOFF") assert(!await handoff.isVisible());
    if (sample.status === "clarification_required") {
      assert.equal(await question.inputValue(), sample.message, "Retain the original question for clarification");
      assert(await question.isEditable());
      await page.getByRole("article").getByText(/发现可能独立的请求，已复核「优先回查对话」/).waitFor();
    }
    if (sample.provider === "jev") {
      assert.match(await page.getByRole("article").innerText(), /TypeSafe Jev.*0\.9900.*140 ms.*55 tokens/);
      await page.getByRole("article").getByText(/发现可能独立的请求，已复核「含引述、否定或范围限制」/).waitFor();
      assert(!await page.getByRole("checkbox", { name: /同意发送本条问题给 TypeSafe/ }).isChecked());
    }
    await fit(page);
  }
  assert.equal(new Set(posts.map((p) => p.key)).size, 3);
  assert.deepEqual(posts[2], posts[3], "A retry must preserve the original key and exact request bytes");
  assert(!JSON.parse(posts[0].raw).sessionId);
  for (const post of posts.slice(1)) assert.equal(JSON.parse(post.raw).sessionId, sessionId);
  await handoff.click();
  await page.locator("#question").waitFor();
  assert.equal(await page.locator("#question").inputValue(), samples[2].message);
  assert.equal(await researchSession.inputValue(), "", "Neither prior research nor chat session should be reused");
  await fit(page);
  // A credential change with the same displayed user still has to reset the whole composer.
  await connect(token + "-B");
  assert.equal(await page.locator("#question").inputValue(), "");
  assert(!await page.getByText(samples[2].message, { exact: true }).count());
  await page.locator("#question").fill("身份 B 独有的未提交草稿");
  await button(page, /先聊一轮/).click();
  assert.equal(await question.inputValue(), "身份 B 独有的未提交草稿");
  await provider.selectOption("jev");
  await page.getByRole("checkbox", { name: /同意发送本条问题给 TypeSafe/ }).check();
  await connect(token + "-B", "another-user");
  assert.equal(await page.locator("#question").inputValue(), "");
  await button(page, /先聊一轮/).click();
  assert.equal(await question.inputValue(), "");
  assert.equal(await provider.inputValue(), "rules");
  await provider.selectOption("jev");
  assert(!await page.getByRole("checkbox", { name: /同意发送本条问题给 TypeSafe/ }).isChecked());
  await connect(token);
  assert.equal(await page.locator("#question").inputValue(), "");
  assert(await page.evaluate(() => window.dispatchEvent(new Event("beforeunload", { cancelable: true }))),
    "Remove the leave warning after the result is settled");
  await finish();
}

const browser = await chromium.launch(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {});
try {
  for (const width of [1440, 390, 320]) {
    await demo(browser, width);
    await live(browser, width);
  }
} finally {
  await browser.close();
}
