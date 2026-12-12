import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { sendTurn, type Provider, type Submission, type Turn } from "../../api/conversation";
import type { ApiContext } from "../../api/endpoints";
import { ApiError } from "../../api/http";
import audit from "../../demo/routeReplay.json";
import comparison from "../../demo/routeComparison.json";
import "./intent.css";

const providers = { rules: "本地规则", mlx: "本机 Qwen LoRA", jev: "TypeSafe Jev" };
const labels: Record<string, string> = { chat: "留在对话", research: "建议研究", clarify: "请先澄清" };
const reasons: Record<string, string> = {
  explicit_research: "已选择研究", research_rule: "命中检索指令", explicit_conversation: "已选择对话",
  history: "优先回查对话", protected_text: "含引述、否定或范围限制", concept: "讨论概念或方法",
  conversation_rule: "规则未命中检索指令", length_limit: "超过 512 字，跳过意图模型",
  provider_mismatch: "与服务端配置不符", scorer_unavailable: "意图服务不可用", additional_evidence: "模型建议补充证据",
  existing_context: "模型建议沿用已有内容", uncertain: "分数处于待确认区间",
};

function reviewText(rule: string) {
  return "发现可能独立的请求，已复核「" + (reasons[rule] ?? "前置判断") + "」规则。";
}

type ReplayRow = {
  id: string; text: string; gold: string; before: string; after: string; modelOnly: string;
  scoped: string; scoredScoped: boolean; beforeReason: string; reason: string; probability: number; scoredBefore: boolean; scoredAfter: boolean;
  reviewedRule: string | null; beforeScore?: number | null; rules?: string;
};

// Keep the original decisions, scores and sample order when adding the second pass.
const updates = new Map(comparison.audit.map((row) => [row.id, row]));
const firstRound = audit.rows.map((row): ReplayRow | null => {
  const update = updates.get(row.id);
  if (!update || update.text !== row.text || update.gold !== row.gold) return null;
  return {
    ...update, before: row.route, beforeReason: row.reason, scoredBefore: row.score !== null,
    modelOnly: row.modelOnly, beforeScore: row.score, rules: row.rules,
  };
});

function summary(rows: ReplayRow[], variant: "before" | "scoped" | "after") {
  return {
    correct: rows.filter((x) => x[variant] === x.gold).length,
    missed: rows.filter((x) => x[variant] === "chat" && x.gold === "research").length,
    unnecessary: rows.filter((x) => x[variant] === "research" && x.gold === "chat").length,
    clarified: rows.filter((x) => x[variant] === "clarify").length,
    scores: rows.filter((x) => variant === "before" ? x.scoredBefore : variant === "scoped" ? x.scoredScoped : x.scoredAfter).length,
  };
}

function ReplayResult({ item }: { item: ReplayRow }) {
  const correct = item.before === item.gold;
  return <article aria-live="polite" className="intent-result">
    <p className="eyebrow">样本 {item.id.slice(-3)}　·　原策略{correct ? "与标注一致" : "与标注不符"}</p>
    <h2>{item.text}</h2>
    <div className="intent-path" role="group" aria-label="分类对照">
      <span>预期分类<b>{labels[item.gold]}</b>{item.rules && <small>仅用规则 · {labels[item.rules]}</small>}</span>
      <span>原策略<b>{labels[item.before]}</b><small>{item.scoredBefore ? "调用模型" : "跳过模型"}
        {item.beforeScore != null && " · " + item.beforeScore.toFixed(4)}<br/>{reasons[item.beforeReason] ?? item.beforeReason}</small></span>
      <span>改进策略<b>{labels[item.after]}</b><small>{item.scoredAfter ? "调用模型" : "跳过模型"}<br/>{reasons[item.reason] ?? item.reason}</small></span>
      <span>LoRA 单独分类<b>{labels[item.modelOnly]}</b><small>补查资料分数 {item.probability.toFixed(4)}</small></span>
    </div>
    <p className="intent-review" data-reviewed={!!item.reviewedRule}>
      {item.reviewedRule ? reviewText(item.reviewedRule) : "本题未触发规则复核。"}
      {item.before !== item.after ? "两种策略的建议不同。" : "两种策略的建议一致。"}
    </p>
    <p className="note">严格复核时为「{labels[item.scoped]}」，{item.scoredScoped ? "使用本机分数" : "未调用模型"}。LoRA 单独分类使用 0.5，混合策略在 0.1 与 0.9 之间会要求澄清。</p>
    {!correct && <p className="note">{item.scoredBefore ? "原策略采用了模型分数，仍需对照原始请求。" : "原策略在规则判断后提前结束，需要核对整句意图。"}</p>}
  </article>;
}

export function IntentReplay({ back }: { back: () => void }) {
  const [dataset, setDataset] = useState<"audit" | "blind" | "confirm">("audit");
  const blind = dataset !== "audit";
  const [onlyErrors, filter] = useState(false);
  const [onlyReviewed, review] = useState(false);
  const [id, select] = useState("audit-003");
  const all: ReplayRow[] = dataset === "audit" ? firstRound.filter((x) => x !== null) : comparison[dataset];
  const complete = blind || all.length === audit.rows.length;
  const before = summary(all, "before");
  const after = summary(all, "after");
  const scoped = summary(all, "scoped");
  const reviewed = all.filter((x) => x.reviewedRule).length;
  const rows = all.filter((x) => (!onlyErrors || x.before !== x.gold) && (!onlyReviewed || x.reviewedRule));
  const item = rows.find((x) => x.id === id) ?? rows[0];
  function switchSet(next: typeof dataset) {
    if (next === dataset) return;
    setDataset(next); select(next === "audit" ? "audit-003" : ""); filter(false); review(false);
  }
  return <section className="intent-lab intent-replay" aria-label="意图分流回放">
    <div className="intent-toolbar">
      <button type="button" className="link-btn" onClick={back}>← 返回研究表单</button>
      <div className="intent-switch" role="group" aria-label="样本集">
        <button type="button" aria-pressed={!blind} onClick={() => switchSet("audit")}>首轮 {audit.rows.length} 题</button>
        <button type="button" aria-pressed={dataset === "blind"} onClick={() => switchSet("blind")}>新题盲测</button>
        <button type="button" aria-pressed={dataset === "confirm"} onClick={() => switchSet("confirm")}>独立确认</button>
      </div>
    </div>
    <p className="eyebrow">意图分流　/　合成样本 · 离线回放</p>
    <h1>这句话需要查新资料吗？</h1>
    {!complete || all.length === 0 ? <p role="alert">当前样本集缺少完整的对照记录，无法比较。</p> : <>
      <p>{dataset === "audit" ? "首轮用于定位漏判。勾选错例与复核，查看规则提前结束的请求。" :
          dataset === "blind" ? "这 72 题用于检验严格复核。看到本组结果后才设计了扩展复核，改进策略在这组的分数仅供回顾。" :
          "扩展复核方案锁定后，用这 80 条独立合成问题检验效果。该组只使用本机 Qwen。"}</p>
      <div className="intent-totals" aria-label="全组统计" role="group">
        {!blind && <span>仅用规则答对<strong>{audit.rules.correct} / {all.length}</strong>不调用模型</span>}
        <span>LoRA 单独答对<strong>{all.filter((x) => x.modelOnly === x.gold).length} / {all.length}</strong>每题调用模型</span>
        <span>原策略答对<strong>{before.correct} / {all.length}</strong>调用模型 {before.scores} 次</span>
        <span>改进策略答对<strong>{after.correct} / {all.length}</strong>调用模型 {after.scores} 次</span>
        {blind && <span>触发规则复核<strong>{reviewed} / {all.length}</strong>分流变化 {all.filter((x) => x.before !== x.after).length} 条</span>}
      </div>
      <p className="note">严格复核要求同一分句包含动作和资料线索，答对 {scoped.correct} / {all.length}，调用 {scoped.scores} 次。改进策略允许本机 Qwen 复核更多多分句请求。</p>
      <div className="intent-chooser">
        <label>选择样本 · {rows.length} 条<select aria-label="选择样本" disabled={!item} value={item?.id ?? ""} onChange={(e) => select(e.target.value)}>
          {rows.map((x) => <option key={x.id} value={x.id}>{x.id.slice(-3)}　{x.text}</option>)}
        </select></label>
        <div className="intent-filters">
          <label><input type="checkbox" checked={onlyErrors} onChange={(e) => filter(e.target.checked)} /> 只看错例（原策略）</label>
          <label><input type="checkbox" checked={onlyReviewed} onChange={(e) => review(e.target.checked)} /> 只看复核（{reviewed}）</label>
        </div>
      </div>
      {item ? <ReplayResult item={item} />
        : <p role="status">没有符合条件的样本，请取消筛选。</p>}
      <p className="note">全组共 {all.length} 条。原策略漏判 {before.missed} 次、误报 {before.unnecessary} 次、请求澄清 {before.clarified} 次。
        改进策略漏判 {after.missed} 次、误报 {after.unnecessary} 次、请求澄清 {after.clarified} 次。
        仅评估是否新增检索，澄清计入错例。分数未经校准。调用数按策略重放统计，每题共享同一次本机预测。回放不发送请求或执行建议。</p>
    </>}
  </section>;
}

export function ConversationPanel({ ctx, initial, back, connect, onPendingChange }: {
  ctx: ApiContext; initial: string; back: (message?: string) => void; connect: () => void;
  onPendingChange: (pending: boolean) => void;
}) {
  const [draft, setDraft] = useState(initial);
  const [provider, choose] = useState<Provider>("rules");
  const [consent, agree] = useState(false);
  const [history, setHistory] = useState<Turn[]>([]);
  const [retry, setRetry] = useState<Submission | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const current = history.at(-1);
  const locked = busy || !!retry;
  useEffect(() => () => controller.current?.abort(), []);
  // The request and its idempotency key live only in this panel. Guard both app
  // navigation and browser navigation until a definite response or explicit discard.
  useLayoutEffect(() => {
    if (!locked) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    onPendingChange(true);
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
      onPendingChange(false);
    };
  }, [locked, onPendingChange]);

  function discardRetry() {
    if (!window.confirm("服务端可能已经处理了这条问题。放弃后将丢失原请求的幂等键，再次发送可能重复计费。确定放弃重试吗？")) return;
    setRetry(null); setError(""); agree(false);
  }

  async function submit(replay?: Submission, recallSessionId?: string) {
    if (controller.current || (!replay && retry)) return;
    if (!ctx.token) { connect(); return; }
    if (!replay && provider === "jev" && !consent && !recallSessionId) return;
    const message = recallSessionId ? current?.message : draft.trim();
    if (!message && !replay) return;
    const request: Submission = replay ?? { key: "turn-" + crypto.randomUUID(), body: {
      message: message!, mode: "auto", intentProvider: recallSessionId ? "rules" : provider,
      ...(current ? { sessionId: current.sessionId } : {}), ...(recallSessionId ? { recallSessionId } : {}),
    }};
    const call = new AbortController();
    controller.current = call;
    setBusy(true); setError("");
    const timer = window.setTimeout(() => call.abort(), 90000);
    try {
      const turn = await sendTurn(ctx, request, call.signal);
      setHistory((old) => [...old.slice(-9), turn]);
      setDraft(turn.status === "clarification_required" ? turn.message : "");
      setRetry(null); agree(false);
    } catch (e) {
      if (e instanceof ApiError && [400, 401, 403, 404].includes(e.status ?? 0)) {
        setRetry(null); agree(false);
        setError(e.status === 400 ? "请检查输入和会话选项。" : "请核对连接身份和会话权限。");
      } else {
        setError("结果尚未确认。重试会复用原问题和幂等键。刷新或关闭页面将丢失重试信息。");
        setRetry(request);
      }
    } finally {
      window.clearTimeout(timer); setBusy(false); controller.current = null;
    }
  }
  const previous = current?.context.crossSessionMemory;
  return <section className="intent-lab" aria-label="轻量对话">
    <button type="button" className="link-btn" disabled={locked} onClick={() => back()}>← 返回研究表单</button>
    <p className="eyebrow">轻量对话　/　先判断是否需要新证据</p>
    <h1>先聊一轮</h1>
    <p>即使在本地判断意图，服务端生成回答或摘要时仍可能将问题和相关对话发送给外部模型，并产生费用。只有在研究表单中确认后才会创建研究任务。</p>
    {history.length > 1 && <details><summary>本页此前 {history.length-1} 条</summary>
      {history.slice(0,-1).map((t,i) => <p key={i}><strong>{t.message}</strong><br/>{t.answer}</p>)}</details>}
    {current && <article className="intent-result" aria-live="polite">
      <p className="eyebrow">{{ research_required:"建议研究", completed:"对话回答", clarification_required:"需要确认", failed:"回答未完成" }[current.status]}</p>
      <h2>{current.message}</h2>
      <p style={{whiteSpace:"pre-wrap"}}>{current.answer}</p>
      {current.context.routing && <Trace turn={current} />}
      {current.status === "research_required" && <button className="btn btn-primary" type="button" disabled={locked}
        onClick={() => back(current.message)}>带入研究表单</button>}
      {previous?.status === "SELECTION_REQUIRED" && previous.candidates?.map((entry) =>
        <button className="btn btn-quiet" key={entry.sessionId} disabled={locked} type="button"
          onClick={() => void submit(undefined,entry.sessionId)}>参考旧对话再回答 · {entry.title}</button>)}
    </article>}
    {!ctx.token && <p className="note">请先连接身份再填写问题。连接或切换身份时会清空当前草稿。</p>}
    <form className="intent-form" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      {current?.status === "clarification_required" && <p className="note">已保留原问题，请补充细节后重新发送。</p>}
      <textarea aria-label="对话问题" rows={3} required maxLength={4000} disabled={locked} value={draft} autoComplete="off"
        onChange={(e) => { setDraft(e.target.value); agree(false); }} placeholder="例如，帮我核实这项功能目前是否可用，给出原始公告。" />
      <div className="intent-chooser">
        <label>意图判断<select aria-label="意图判断" value={provider} disabled={locked}
          onChange={(e) => { choose(e.target.value as Provider); agree(false); }}>
          {Object.entries(providers).map(([p, name]) => <option value={p} key={p}>{name}</option>)}
        </select></label>
        {ctx.token ? <button type="submit" className="btn btn-primary" disabled={locked || !draft.trim() || (provider === "jev" && !consent)}>
          {busy ? "等待回答…" : "发送问题"}</button>
          : <button type="button" className="btn btn-primary" onClick={connect}>连接身份</button>}
      </div>
      {provider === "jev" && <label><input type="checkbox" aria-label="同意发送本条问题给 TypeSafe" disabled={locked} checked={consent}
        onChange={(e) => agree(e.target.checked)} /> 同意发送本条问题给 TypeSafe，用于意图判断，可能额外计费。</label>}
      <p className="note">意图判断与生成回答分开。规则先行，模型需服务端启用。分类只看本条，超过 512 字跳过。对话会保存记录并可能参考历史。</p>
    </form>
    {error && <p role="alert" className="limits">{error}</p>}
    {retry && <div className="flex flex-wrap gap-2">
      <button type="button" className="btn btn-quiet" disabled={busy} onClick={() => void submit(retry)}>按原请求重试</button>
      <button type="button" className="link-btn" disabled={busy} onClick={discardRetry}>放弃重试</button>
    </div>}
  </section>;
}

function Trace({ turn }: { turn: Turn }) {
  const info = turn.context.routing!;
  const score = info.score;
  return <>{info.reviewedRule && <p className="intent-review" data-reviewed="true">{reviewText(info.reviewedRule)}</p>}
    <p className="note">{providers[info.provider]} · {reasons[info.reason] || "按当前配置判断"}
    {score && <> · {score.state === "ok" && typeof score.probability === "number"
      ? <>补查资料分数 {score.probability.toFixed(4)}（未经校准）</>
      : <>服务状态 {score.state}</>} · {score.elapsedMs} ms
      {score.inputTokens != null && <> · 分类输入 {score.inputTokens} tokens</>}</>}
    {" "}· 回答模型 {turn.usage.modelCalls} 次</p></>;
}
