import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { sendTurn, type Provider, type Submission, type Turn } from "../../api/conversation";
import type { ApiContext } from "../../api/endpoints";
import { ApiError } from "../../api/http";
import audit from "../../demo/routeReplay.json";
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

export function IntentReplay({ back }: { back: () => void }) {
  const [onlyErrors, filter] = useState(false);
  const [id, select] = useState("audit-004");
  const rows = onlyErrors ? audit.rows.filter((x) => x.route !== x.gold) : audit.rows;
  const item = rows.find((x) => x.id === id) ?? rows[0];
  const correct = item.route === item.gold;
  return <section className="intent-lab" aria-label="意图分流回放">
    <button type="button" className="link-btn" onClick={back}>← 返回研究表单</button>
    <p className="eyebrow">意图分流　/　独立合成样本 · 离线回放</p>
    <h1>这句话需要查新资料吗？</h1>
    <p>复看 Java 规则与 Qwen3.5 4B LoRA 在 {audit.rows.length} 条请求上的实际决策。选择样本查看经过哪一步，或专看错例。</p>
    <div className="intent-totals">
      <span>仅用规则答对<strong>{audit.rules.correct} / {audit.rows.length}</strong></span>
      <span>每条都问模型答对<strong>{audit.modelOnly.correct} / {audit.rows.length}</strong></span>
      <span>规则与模型答对<strong>{audit.hybrid.correct} / {audit.rows.length}</strong></span>
      <span>混合策略调用模型<strong>{audit.scoresRequested} 次</strong></span>
    </div>
    <div className="intent-chooser">
      <label>选择样本<select aria-label="选择样本" value={item.id} onChange={(e) => select(e.target.value)}>
        {rows.map((x) => <option key={x.id} value={x.id}>{x.id.slice(-3)}　{x.text}</option>)}
      </select></label>
      <label><input type="checkbox" checked={onlyErrors} onChange={(e) => filter(e.target.checked)} /> 只看错例</label>
    </div>
    <article aria-live="polite" className="intent-result">
      <p className="eyebrow">样本 {item.id.slice(-3)}　·　{correct ? "与标注一致" : "与标注不符"}</p>
      <h2>{item.text}</h2>
      <div className="intent-path">
        <span>仅用规则<b>{labels[item.rules]}</b></span>
        <span>补查资料分数<b>{item.score === null ? "跳过模型" : item.score.toFixed(4)}</b></span>
        <span>最终建议<b>{labels[item.route]}</b></span>
        <span>预期分类<b>{labels[item.gold]}</b></span>
      </div>
      <p>{reasons[item.reason]}。{!correct && (item.score === null ? "规则提前结束了判断，需要核对整句意图。" : "模型分数也可能误导，应对照原始请求。")}</p>
      {item.score === null && <p className="note">另一次独立实验直接用 LoRA 分类，得到「{labels[item.modelOnly]}」。{item.modelOnly !== item.route ? "这条请求被前置规则改变了去向。" : "两种方案给出相同建议。"}</p>}
    </article>
    <p className="note">这里只评估是否需要新增检索。{audit.hybrid.missed} 次漏判，{audit.hybrid.unnecessary} 次误报，{audit.hybrid.clarified} 次请求澄清。分数未经校准。页面不发起请求，任何建议都不会自动执行。</p>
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
  return <p className="note">{providers[info.provider]} · {reasons[info.reason] || "按当前配置判断"}
    {score && <> · {score.state === "ok" && typeof score.probability === "number"
      ? <>补查资料分数 {score.probability.toFixed(4)}（未经校准）</>
      : <>服务状态 {score.state}</>} · {score.elapsedMs} ms
      {score.inputTokens != null && <> · 分类输入 {score.inputTokens} tokens</>}</>}
    {" "}· 回答模型 {turn.usage.modelCalls} 次</p>;
}
