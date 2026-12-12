import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { EXAMPLE_ROUNDS, exampleEvidence, type RoundOption } from "../../demo/diffPreview";
import { getEvidenceView, type ApiContext } from "../../api/endpoints";
import { DECISION_STATUS, DISPOSITION, RELATION, evidenceSource, taggedDate, type EvidenceView } from "../../domain/evidenceView";
import type { ProgressSnapshot } from "../../domain/progressMemory";
import { compareResearch, sourceChange, type Change, type Difference, type Finding } from "../../domain/researchDiff";
import { Icon } from "../../ui/Icon";
import { shortId } from "../archive/recordText";
import "./diff.css";

type Live = { ctx: ApiContext; scope: string };
const LABELS: Record<Change, string> = {
  verdict: "判定改变", evidence: "依据变化", review: "待对读", onlyA: "仅 A 轮", onlyB: "仅 B 轮", stable: "未变化",
};
const number = (index: number) => String(index + 1).padStart(2, "0");

async function read(runId: string, live: Live, signal: AbortSignal): Promise<EvidenceView> {
  const result = await getEvidenceView(live.ctx, runId, signal);
  if (result.state === "ok" && result.view.runId === runId) return result.view;
  if (result.state === "integrity") throw new Error("证据记录未通过完整性检查。");
  if (result.state === "disabled") throw new Error("服务端尚未启用证据记录。");
  throw new Error("证据视图与选择的研究不匹配。");
}

function useRound(id: string, live?: Live) {
  return useQuery({
    queryKey: ["research-diff", live?.scope ?? "demo", id], enabled: !!id, retry: false,
    gcTime: 0, staleTime: Infinity, refetchOnWindowFocus: false,
    queryFn: ({ signal }) => live ? read(id, live, signal) : exampleEvidence(id),
  });
}

function EvidenceColumn({ side, finding, other }: { side: string; finding: Finding | null; other: Finding | null }) {
  if (!finding) return <section className="diff-column"><h3>{side} 轮</h3><p className="note">没有唯一匹配的结论。</p></section>;
  const { claim, observations } = finding;
  const status = DECISION_STATUS[claim.decisionStatus];
  return <section className="diff-column">
    <header><h3>{side} 轮</h3><span className="status-tag" data-tone={status.tone}>{status.label}</span></header>
    {observations.length === 0 && <p className="note">本轮未绑定引文。</p>}
    {observations.map(({ link, evidence }) => {
      const source = evidenceSource(evidence);
      const delta = sourceChange({ link, evidence }, other, side);
      const name = evidence.title || source.url?.hostname || "未记录标题";
      return <div key={link.evidenceId} className="diff-source">
        <div className="diff-source-meta"><span>{source.label}{delta && <b> · {delta}</b>}</span>
          <span>{RELATION[link.relation]} · {DISPOSITION[link.disposition]}</span>
        </div>
        <strong>{source.url ? <a href={source.url.href} target="_blank" rel="noopener noreferrer">{name}</a> : name}</strong>
        {link.quote?.text ? <blockquote>{link.quote.text}</blockquote> : <p className="note">未展示引文正文，请核对快照与引文位置。</p>}
        <details>
          <summary>核对出处</summary>
          <dl className="facts">
            <dt>来源快照 SHA-256</dt><dd>{evidence.snapshotSha256}</dd>
            <dt>引文 SHA-256</dt><dd>{link.quote?.sha256}</dd>
            <dt>原文位置</dt><dd>[{link.quote?.start}, {link.quote?.end})</dd>
            <dt>证据版本</dt><dd>{evidence.identity.version}</dd>
            <dt>核验策略</dt><dd>{finding.policy}</dd>
          </dl>
        </details>
      </div>;
    })}
  </section>;
}

function Detail({ row }: { row: Difference }) {
  const { before, after } = row;
  const claim = (before ?? after)!.claim;
  const scope = claim.applicability;
  return <article className="diff-detail" id="diff-detail" aria-live="polite">
    <p className="eyebrow">{LABELS[row.change]}　/　结论对照</p>
    <h2>{row.change === "review" ? <>A · {claim.text}<br />B · {after?.claim.text}</> : claim.text}</h2>
    <p className="diff-scope">适用版本 {taggedDate(scope?.version)}　·　有效时间 {taggedDate(scope?.validAt)}
      {scope?.conditions?.length ? "　·　" + scope.conditions.join("、") : ""}</p>
    <p className="diff-why"><Icon name="compare" size={16} />
      {row.notes.length ? row.notes.join(" · ") : "两轮判定、核验策略和已记录的证据关系一致。"}</p>
    <div className="diff-columns">
      <EvidenceColumn side="A" finding={before} other={after} />
      <EvidenceColumn side="B" finding={after} other={before} />
    </div>
  </article>;
}

function Results({ rows }: { rows: Difference[] }) {
  const [active, select] = useState(0);
  const [changesOnly, setChangesOnly] = useState(false);
  const shown = changesOnly ? rows.filter((row) => row.change !== "stable") : rows;
  const count = (kind: Change) => rows.filter((r) => r.change === kind).length;
  return <>
    <div className="diff-summary">
      <span><b>{count("verdict")}</b> 项判定改变　<b>{count("evidence")}</b> 项依据变化　<b>{count("review")}</b> 项待对读　<b>{count("onlyA") + count("onlyB")}</b> 项单侧记录　<b>{count("stable")}</b> 项未变化</span>
      <label><input type="checkbox" checked={changesOnly} onChange={(e) => { select(0); setChangesOnly(e.target.checked); }} /> 隐藏未变化</label>
    </div>
    {shown.length ? <div className="diff-body">
      <nav aria-label="选择结论" className="diff-index">
        {shown.map((row, index) =>
          <button key={index} type="button" aria-pressed={active === index} aria-controls="diff-detail"
            onClick={() => { select(index); if (window.matchMedia("(max-width: 800px)").matches)
              document.getElementById("diff-detail")?.scrollIntoView({ block: "start" }); }}>
            <span className="diff-ordinal">{number(index)}</span>
            <span><small data-change={row.change}>{LABELS[row.change]}</small>
              <span>{(row.before ?? row.after)!.claim.text}</span></span>
          </button>)}
      </nav>
      <Detail key={active} row={shown[active]} />
    </div> : <p role="status">两轮的可比记录均未变化。</p>}
  </>;
}

function Pair({ a, b, live }: { a: string; b: string; live?: Live }) {
  const first = useRound(a, live), second = useRound(b, live);
  const result = useMemo(() => first.data && second.data ? compareResearch(first.data, second.data) : null, [first.data, second.data]);
  if (first.error || second.error) {
    const failed = first.error ? first : second;
    const message = failed.error?.constructor === Error ? failed.error.message : "无法读取证据，请核对当前身份与访问权限。";
    return <p className="limits" role="alert">{first.error ? "A" : "B"} 轮 · {message}　
      <button type="button" className="link-btn" onClick={() => void failed.refetch()}>重试</button></p>;
  }
  if (!result) return <p role="status">正在读取两轮的证据记录…</p>;
  if (!result.ok) return <p role="status" className="limits">{result.reason}</p>;
  return <Results rows={result.rows} />;
}

export function ResearchDiff({ items, live, onClose, preferred }: {
  items: ProgressSnapshot[]; live?: Live; onClose: () => void; preferred?: string;
}) {
  const terminal = items.filter((r) => ["SUCCEEDED", "INSUFFICIENT_EVIDENCE"].includes(r.runStatus));
  const options: RoundOption[] = live ? terminal.filter((r) => terminal.some((x) =>
    x.projectId === r.projectId && x.sourceRunId !== r.sourceRunId)).map((r) => ({
      runId: r.sourceRunId, projectId: r.projectId, question: r.currentQuestion || r.originalGoal,
    })) : EXAMPLE_ROUNDS;
  const [selection, setSelection] = useState([preferred, undefined]);
  const first = options.find((r) => r.runId === selection[0]) ?? options[0];
  const others = options.filter((r) => r.projectId === first.projectId && r.runId !== first.runId);
  const second = others.find((r) => r.runId === selection[1]) ?? others[0];
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus({ preventScroll: true }); window.scrollTo({ top: 0 }); }, []);
  const option = (r: RoundOption) => <option key={r.runId} value={r.runId}>{r.question} · {shortId(r.runId)}</option>;
  return <section className="research-diff" aria-labelledby="diff-title">
    <button type="button" className="link-btn archive-back" onClick={onClose}><Icon name="arrowLeft" size={15} />返回研究档案</button>
    <div className="diff-header">
      <h1 id="diff-title" ref={heading} tabIndex={-1}>两轮研究对比</h1>
      <span className="eyebrow">{live ? "已发布报告 · 只读" : "合成示例 · 离线演示"}</span>
    </div>
    <p className="diff-intro">选择同一项目的两次研究，逐条核对判定和引文。A、B 按所选顺序展示。</p>
    {first && second ? <>
      <div className="diff-pickers">
        <label><span>A</span><select aria-label="研究 A" value={first.runId} onChange={(e) =>
          setSelection([e.target.value, e.target.value === second.runId ? first.runId : second.runId])}>{options.map(option)}</select></label>
        <button type="button" className="icon-btn" aria-label="交换两轮" title="交换两轮" onClick={() => setSelection([second.runId, first.runId])}><Icon name="mix" /></button>
        <label><span>B</span><select aria-label="研究 B" value={second.runId} onChange={(e) => setSelection([first.runId, e.target.value])}>{others.map(option)}</select></label>
      </div>
      <Pair key={JSON.stringify([first.runId, second.runId])} a={first.runId} b={second.runId} live={live} />
      <p className="diff-foot">仅比较最终报告中的结论。范围与原文均一致且唯一时才判断变化。未知的适用条件仍为未知。证据差异只能说明记录发生了什么变化，无法证明模型的推理原因。</p>
    </> : <p className="limits">当前可见档案中缺少同一项目的两轮已完成或证据不足的研究。请从档案载入项目，继续研究并保存进度后再来比较。</p>}
  </section>;
}
