import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ApiContext } from "../../api/endpoints";
import { getProjectWiki, wikiError } from "../../api/wiki";
import { exampleWiki, WIKI_ROUNDS } from "../../demo/wikiPreview";
import { DECISION_STATUS, DISPOSITION, RELATION, evidenceSource, taggedDate } from "../../domain/evidenceView";
import type { ProgressSnapshot } from "../../domain/progressMemory";
import { parseWiki, wikiCandidates, type Occurrence, type Wiki, type WikiPage, type WikiRound, type WikiSource } from "../../domain/projectWiki";
import { Icon } from "../../ui/Icon";
import "./wiki.css";

type Live = { ctx: ApiContext; scope: string };
type Selection = { type: "page" | "source"; id: string };
const ordinal = (index: number) => String(index + 1).padStart(2, "0");

function RoundPicker({ groups, preferred, onRead }: {
  groups: WikiRound[][]; preferred: string[]; onRead: (rounds: WikiRound[]) => void;
}) {
  const [project, setProject] = useState(groups.find((g) => g.some((r) => r.runId === preferred[0]))?.[0].projectId);
  const rounds = groups.find((g) => g[0].projectId === project) ?? groups[0];
  const [ids, setIds] = useState(() => {
    if (!rounds) return [];
    if (preferred.length > 1) return preferred;
    const current = rounds.find((r) => r.runId === preferred[0]);
    return (current ? [current, ...rounds.filter((r) => r !== current)] : rounds).slice(0, 2).map((r) => r.runId);
  });
  if (!rounds) return <p className="limits">当前可见档案中缺少同一项目的两轮研究。请载入项目继续研究，并保存进度。</p>;
  const chosen = ids.flatMap((id) => rounds.filter((r) => r.runId === id));
  return <section className="wiki-picker">
    <label>选择项目
      <select value={rounds[0].projectId} onChange={(e) => { setProject(e.target.value); setIds([]); }}>
        {groups.map(([r]) => <option key={r.projectId} value={r.projectId}>{r.projectId} · {r.question}</option>)}
      </select>
    </label>
    <fieldset><legend>勾选 2 至 8 轮，按勾选顺序展示。仅可选已完成或证据不足的研究。</legend>
      {rounds.map((r) => {
        const i = ids.indexOf(r.runId);
        return <label key={r.runId}>
          <input type="checkbox" checked={i >= 0} disabled={i < 0 && ids.length === 8}
            onChange={() => setIds(i < 0 ? [...ids, r.runId] : ids.filter((id) => id !== r.runId))} />
          <span className="wiki-no">{i < 0 ? "—" : ordinal(i)}</span>
          <span>{r.question} <small>{r.runId}</small></span>
        </label>;
      })}
    </fieldset>
    <div className="wiki-actions">
      <button type="button" className="btn btn-primary" disabled={chosen.length < 2} onClick={() => onRead(chosen)}>查看证据 Wiki</button>
      <span role="status">已选 {chosen.length} / 8 轮</span>
      <button type="button" className="link-btn" onClick={() => setIds([])}>清空选择</button>
    </div>
  </section>;
}

function indexWiki(wiki: Wiki) {
  const names = new Map(wiki.sources.map((source) => [source.sourceKey, new Set<string>()]));
  const pages = wiki.pages.map((page, i) => {
    const fields = [page.text];
    for (const occ of page.occurrences) for (const ref of occ.references) {
      fields.push(ref.title ?? "", ref.quote.text ?? "");
      if (ref.title) names.get(ref.sourceKey)!.add(ref.title);
    }
    return { page, id: page.pageId, order: ordinal(i), label: page.text, search: fields.join("\n").toLowerCase() };
  });
  const sources = wiki.sources.map((source, i) => {
    const titles = [...names.get(source.sourceKey)!];
    const label = source.title || (titles.length ? titles.join(" / ") : "来源 " + ordinal(i));
    return { source, id: source.sourceKey, order: ordinal(i), label, search: [label, source.url, ...titles].join("\n").toLowerCase() };
  });
  return { pages, sources, byKey: new Map(sources.map((row) => [row.id, row])) };
}
type Index = ReturnType<typeof indexWiki>;
type Jump = (selection: Selection) => void;
const changed = (page: WikiPage) => new Set(page.occurrences.map((o) => o.decisionStatus)).size > 1;

function RoundEntry({ entry, round, number, index, jump }: {
  entry: Occurrence; round: WikiRound; number: string; index: Index; jump: Jump;
}) {
  const status = DECISION_STATUS[entry.decisionStatus];
  return <li className="wiki-event">
    <div className="wiki-marker">{number}</div>
    <div className="wiki-round">
      <header><span className="status-tag" data-tone={status.tone}>{status.label}</span>
        <h3>{round.question}</h3></header>
      {!entry.references.length && <p className="note">本轮没有记录引文。</p>}
      {entry.references.map((ref) => {
        const { source, order } = index.byKey.get(ref.sourceKey)!;
        const meta = evidenceSource({ kind: source.kind, url: ref.url });
        return <div className="wiki-quote" key={ref.evidenceId}>
          <div className="wiki-meta">
            <button type="button" className="wiki-reverse" onClick={() => jump({ type: "source", id: ref.sourceKey })}>
              <Icon name={source.kind === "web" ? "globe" : "book"} />{ref.title || "来源 " + order}
              <span>关联 {source.pageIds.length} 条</span>
            </button>
            <span>{RELATION[ref.relation]} · {DISPOSITION[ref.disposition]}</span>
          </div>
          {ref.quote.text ? <blockquote>{ref.quote.text}</blockquote> : <p className="note">长引文正文已省略，可核对位置和指纹。</p>}
          <details>
            <summary>核对出处</summary>
            <dl>
              <dt>来源</dt><dd>{meta.label} {meta.url && <a href={meta.url.href} target="_blank" rel="noopener noreferrer">打开网页原文</a>}</dd>
              <dt>研究轮次</dt><dd>{entry.runId}</dd>
              <dt>结论标识</dt><dd>{entry.claimId}</dd>
              <dt>核验策略</dt><dd>{entry.policyVersion}</dd>
              <dt>证据与版本</dt><dd>{ref.evidenceId} · v{ref.evidenceVersion}</dd>
              <dt>原文位置</dt><dd>[{ref.quote.start}, {ref.quote.end})</dd>
              <dt>快照 SHA-256</dt><dd>{ref.snapshotSha256}</dd>
              <dt>引文 SHA-256</dt><dd>{ref.quote.sha256}</dd>
            </dl>
          </details>
        </div>;
      })}
    </div>
  </li>;
}

function PageHistory({ page, index, rounds, jump }: { page: WikiPage; index: Index; rounds: WikiRound[]; jump: Jump }) {
  const scope = page.applicability;
  const missing = rounds.flatMap((r, i) => page.occurrences.some((o) => o.runId === r.runId) ? [] : [ordinal(i)]);
  return <>
    <p className="eyebrow">判定记录　/　按所选轮次排列</p>
    <h2>{page.text}</h2>
    <p className="wiki-scope">适用版本 {taggedDate(scope.version)}　·　有效时间 {taggedDate(scope.validAt)}
      {!!scope.conditions?.length && "　·　" + scope.conditions.join("、")}</p>
    {page.ambiguous ? <p className="limits">同一轮有重复记录，无法唯一配对。此处逐条展示，不推断判定变化。</p>
      : !!missing.length && <p className="wiki-note">第 {missing.join("、")} 轮未匹配到本条结论，不能据此推断结论被推翻。</p>}
    <ol className="wiki-history">{page.occurrences.map((entry) => {
      const i = rounds.findIndex((r) => r.runId === entry.runId);
      return <RoundEntry key={entry.runId} entry={entry} round={rounds[i]} number={ordinal(i)} index={index} jump={jump} />;
    })}</ol>
  </>;
}

function Backlinks({ source, index, rounds, jump }: { source: WikiSource; index: Index; rounds: WikiRound[]; jump: Jump }) {
  const pageIds = new Set(source.pageIds);
  return <>
    <p className="eyebrow">来源反查　/　{evidenceSource(source).label}</p>
    <h2>{index.byKey.get(source.sourceKey)!.label}</h2>
    <p className="wiki-scope">共关联 {source.pageIds.length} 条结论，包含未解决和已排除的引用。关联只说明引用关系。</p>
    <div className="wiki-links">{index.pages.filter((p) => pageIds.has(p.id)).map(({ page, id }) =>
      <section key={id}>
        <button type="button" onClick={() => jump({ type: "page", id })}>{page.text}<Icon name="arrowUpRight" /></button>
        {page.occurrences.map((o) => o.references.filter((ref) => ref.sourceKey === source.sourceKey).map((ref) =>
          <p key={JSON.stringify([o.runId, ref.evidenceId])}>
            第 {ordinal(rounds.findIndex((r) => r.runId === o.runId))} 轮　{RELATION[ref.relation]} · {DISPOSITION[ref.disposition]}
            <span>快照 {ref.snapshotSha256.slice(0, 12)}…</span>
          </p>))}
      </section>)}</div>
  </>;
}

function Reader({ wiki, rounds }: { wiki: Wiki; rounds: WikiRound[] }) {
  const index = useMemo(() => indexWiki(wiki), [wiki]);
  const [query, setQuery] = useState("");
  const [selection, select] = useState<Selection>({ type: "page", id: "" });
  const pages = selection.type === "page";
  const entries = (pages ? index.pages : index.sources).filter((r) => r.search.includes(query.trim().toLowerCase()));
  const current = entries.find((entry) => entry.id === selection.id) ?? entries[0];
  const detail = useRef<HTMLElement>(null);
  function choose(next: Selection, reset = false) {
    select(next);
    if (reset) setQuery("");
    requestAnimationFrame(() => {
      detail.current?.focus({ preventScroll: true });
      if (detail.current && (window.matchMedia("(max-width: 820px)").matches || detail.current.getBoundingClientRect().top < 60))
        detail.current.scrollIntoView({ block: "start" });
    });
  }
  const jump: Jump = (next) => choose(next, true);
  return <div className="wiki-grid">
    <aside className="wiki-index">
      <div className="wiki-tabs">
        <button type="button" aria-pressed={pages} onClick={() => { setQuery(""); select({ type: "page", id: "" }); }}>结论 {wiki.pages.length}</button>
        <button type="button" aria-pressed={!pages} onClick={() => { setQuery(""); select({ type: "source", id: "" }); }}>来源 {wiki.sources.length}</button>
      </div>
      <label className="wiki-search"><Icon name="search" /><input type="search" aria-label="搜索 Wiki" placeholder={pages ? "搜索结论、引文或来源" : "搜索来源标题或网址"}
        value={query} onChange={(e) => setQuery(e.target.value)} /></label>
      <nav aria-label={pages ? "结论目录" : "来源目录"}>
        {entries.map((entry) => <button key={entry.id} type="button" aria-pressed={current.id === entry.id}
          onClick={() => choose({ type: selection.type, id: entry.id })}>
          <span className="wiki-no">{entry.order}</span>
          <span><span className="wiki-label">{entry.label}</span>
            {"page" in entry ? <small>{entry.page.occurrences.length} 轮
              {entry.page.ambiguous ? " · 分开展示" : changed(entry.page) && <b> · 判定改变</b>}</small>
              : <small>{evidenceSource(entry.source).label} · 关联 {entry.source.pageIds.length} 条</small>}</span>
        </button>)}
      </nav>
    </aside>
    <article key={current?.id} ref={detail} className="wiki-article" tabIndex={-1} aria-live="polite">
      {!current ? <p role="status">{query ? "没有匹配的条目，请更换关键词。" : "这些报告没有绑定来源。"}</p>
        : "page" in current ? <PageHistory page={current.page} index={index} rounds={rounds} jump={jump} />
        : <Backlinks source={current.source} index={index} rounds={rounds} jump={jump} />}
    </article>
  </div>;
}

function SelectedRounds({ live, rounds }: { live?: Live; rounds: WikiRound[] }) {
  const ids = rounds.map((r) => r.runId);
  const project = rounds[0].projectId;
  const result = useQuery({
    queryKey: ["project-wiki", live?.scope ?? "demo", project, ids], gcTime: 0, retry: false,
    queryFn: ({ signal }) => live ? getProjectWiki(live.ctx, project, ids, signal) : parseWiki(exampleWiki(), project, ids),
  });
  if (result.isFetching) return <p role="status">正在核对各轮证据…</p>;
  if (result.isError) return <p className="limits" role="alert">{wikiError(result.error)}　
    <button type="button" className="link-btn" onClick={() => void result.refetch()}>重试</button></p>;
  if (!result.data) return <p role="status">正在等待连接…</p>;
  return <Reader wiki={result.data} rounds={rounds} />;
}

export function EvidenceWiki({ items, live, preferred, onClose }: {
  items: ProgressSnapshot[]; live?: Live; preferred?: string; onClose: () => void;
}) {
  const groups = useMemo(() => wikiCandidates(items), [items]);
  const [selected, setSelected] = useState<WikiRound[] | null>(live ? null : WIKI_ROUNDS);
  const [previous, setPrevious] = useState(preferred ? [preferred] : []);
  const title = useRef<HTMLHeadingElement>(null);
  useEffect(() => { title.current?.focus({ preventScroll: true }); window.scrollTo({ top: 0 }); }, [selected]);
  const available = !live || selected?.every((r) => groups.some((g) => g[0].projectId === r.projectId && g.some((x) => x.runId === r.runId)));
  return <section className="evidence-wiki" aria-labelledby="wiki-title">
    <button type="button" className="link-btn archive-back" onClick={onClose}><Icon name="arrowLeft" />返回研究档案</button>
    <header className="wiki-head">
      <h1 id="wiki-title" tabIndex={-1} ref={title}>项目证据 Wiki</h1>
      <div className="wiki-actions">
        <span className="eyebrow">{live ? "已发布报告 · 只读" : "合成示例 · 离线演示"}</span>
        {selected && <span>{selected.length} 轮研究</span>}
        {selected && live && <button type="button" className="btn btn-outline btn-sm" onClick={() => {
          setPrevious(selected.map((r) => r.runId)); setSelected(null);
        }}>重选轮次</button>}
      </div>
    </header>
    <p className="wiki-intro">只索引所选报告。历史判定不代表当前事实。点击来源可反查引用它的全部条目。</p>
    {!selected ? <RoundPicker groups={groups} preferred={previous} onRead={setSelected} />
      : !available ? <p role="alert">档案已变化，请重新选择轮次。</p>
      : <SelectedRounds live={live} rounds={selected} />}
  </section>;
}
