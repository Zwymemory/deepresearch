import { motion, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { kindChip, kindLabel, readModeLabel, type NormalizedCitation, type SourceKind } from "../../domain/citations";
import { Icon } from "../../ui/Icon";

function useNarrow(query = "(max-width: 760px)") {
  const [narrow, setNarrow] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mq = window.matchMedia(query);
    const on = () => setNarrow(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, [query]);
  return narrow;
}

const excerptLabels: Record<SourceKind, string> = {
  "web-snapshot": "搜索摘要（非全文核验引文）", "web-original": "原文片段",
  knowledge: "知识库摘录", controlled: "受控观察摘录", unknown: "摘录",
};

export function Inspector({ citation, all, statements, onClose, onNavigate, onCompare, demo, anchorTop = null }: {
  citation: NormalizedCitation; all: NormalizedCitation[]; statements: string[]; demo: boolean;
  /** Viewport y of the triggering citation; the panel grows from that height. */
  anchorTop?: number | null;
  onClose: () => void; onNavigate: (number: number) => void; onCompare: (other: number) => void;
}) {
  const narrow = useNarrow();
  const reduce = useReducedMotion();
  const panel = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  // The source picker belongs to one citation; switching sources closes it without an extra render.
  const [pickingFor, setPickingFor] = useState<number | null>(null);
  const picking = pickingFor === citation.number;
  const setPicking = (update: (open: boolean) => boolean) => setPickingFor(update(picking) ? citation.number : null);

  useEffect(() => { heading.current?.focus({ preventScroll: true }); }, [citation.number]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); return; }
      // On narrow screens the sheet is modal: keep keyboard focus inside it.
      if (event.key === "Tab" && narrow && panel.current) {
        const focusables = Array.from(panel.current.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), [tabindex="0"], summary'));
        if (!focusables.length) return;
        const first = focusables[0], last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [narrow, onClose]);

  const web = citation.kind === "web-snapshot" || citation.kind === "web-original";
  const others = all.filter((c) => c.number !== citation.number);
  const offset = reduce ? 0 : narrow ? 40 : 24;
  // Desktop: originate at the citation's height on the panel's inner edge (report text never moves).
  const panelTop = 76; // topbar + gap, matches .inspector top
  const originY = anchorTop == null ? 120 : Math.max(24, Math.min(window.innerHeight - 140, anchorTop - panelTop));
  const enterFrom = reduce ? { opacity: 0 } : narrow ? { opacity: 0, y: offset } : { opacity: 0, x: offset, scale: 0.97 };

  return (
    <>
      {narrow ? <div className="scrim" onClick={onClose} aria-hidden="true" /> : null}
      <motion.aside ref={panel} id="inspector" className="inspector" role="dialog" aria-modal={narrow} aria-labelledby="inspector-title"
        style={narrow ? undefined : { transformOrigin: `0px ${originY}px` }}
        initial={enterFrom} animate={{ opacity: 1, x: 0, y: 0, scale: 1 }}
        exit={reduce ? { opacity: 0 } : narrow ? { opacity: 0, y: offset } : { opacity: 0, x: offset * 0.6, scale: 0.98 }}
        transition={{ duration: 0.26, ease: [0.2, 0.8, 0.2, 1] }}>
        <div className="inspector-head">
          <div style={{ minWidth: 0 }}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="num">来源{citation.number}</span>
              <span className={"chip " + kindChip(citation.kind)}>{kindLabel(citation.kind)}</span>
              {demo ? <span className="chip chip-warn">示例数据</span> : null}
            </div>
            <h2 id="inspector-title" ref={heading} tabIndex={-1} className="insp-title">
              {citation.url ? (
                <a href={citation.url.href} target="_blank" rel="noopener noreferrer">{citation.displayTitle}</a>
              ) : citation.displayTitle}
            </h2>
            {citation.address ? <p className="insp-address">{citation.address}</p>
              : citation.kind === "knowledge" || citation.kind === "controlled" ? <p className="insp-address">{kindLabel(citation.kind)} · 无公网地址</p> : null}
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭来源检查，回到正文"><Icon name="x" /></button>
        </div>

        <div className="inspector-body">
          {statements.length ? (
            <section>
              <h3 className="insp-label">本报告中引用它的语句</h3>
              {statements.map((s, i) => <p key={i} className="statement">{s}</p>)}
            </section>
          ) : null}

          <section>
            <h3 className="insp-label">{excerptLabels[citation.kind]}</h3>
            {citation.excerpt.trim() ? <p className="excerpt">{citation.excerpt}</p> : null}
            {citation.excerptTruncated ? <p className="note">摘录已截断，请核对原始证据。</p> : null}
            {citation.missingReason ? <p className="missing" style={{ marginTop: 8 }}>{citation.missingReason}</p> : null}
          </section>

          <section>
            <h3 className="insp-label">记录与检查</h3>
            <dl className="facts">
              <dt>引用映射</dt>
              <dd>{citation.indexed ? "INDEXED_V1：编号与来源 ID 一一对应（结构检查，不代表语句被证明为真）" : "未建立可验证映射"}</dd>
              <dt>读取方式</dt><dd>{readModeLabel(citation.kind)}</dd>
              <dt>来源元数据</dt>
              <dd>{citation.metadataStatus === "available" ? "来自可信的检索记录（只说明出处，不代表内容正确）"
                : citation.metadataStatus === "unavailable" ? "不可用" + (citation.unavailableReason ? `（${citation.unavailableReason}）` : "")
                : "按该执行引擎的既有格式提供，未标注可用性"}</dd>
              <dt>语句支持检查</dt><dd>报告引用未公开逐条结果{demo ? "" : "；自主研究运行可在报告末尾的“证据记录”中查看论断检查"}</dd>
              <dt>发布日期</dt><dd>未知</dd>
              <dt>更新日期</dt><dd>未知</dd>
              <dt>检索时间</dt><dd>{citation.retrievedAt ? <time dateTime={citation.retrievedAt}>{new Date(citation.retrievedAt).toLocaleString()}</time> : "未记录"}</dd>
              <dt>适用时间</dt><dd>未知</dd>
            </dl>
            {citation.retrievedAt ? <p className="note" style={{ marginTop: 6 }}>检索时间是取得该快照的时间，不是发布日期或结论的适用时间。</p> : null}
          </section>

          {picking ? (
            <section aria-label="选择另一来源进行比较">
              <h3 className="insp-label">与哪一个来源比较？</h3>
              <div className="picker">
                {others.map((c) => (
                  <button key={c.number} type="button" onClick={() => onCompare(c.number)}>
                    <span className="num">来源{c.number}</span>
                    <span><span className={"chip " + kindChip(c.kind)}>{kindLabel(c.kind)}</span><br />{c.displayTitle}</span>
                  </button>
                ))}
              </div>
            </section>
          ) : null}

          <details>
            <summary className="note" style={{ cursor: "pointer", width: "fit-content" }}>来源 ID</summary>
            <p className="source-id" style={{ marginTop: 6 }}>{citation.sourceId}</p>
          </details>
        </div>

        <div className="inspector-actions">
          {web && citation.url ? (
            <a className="btn btn-quiet btn-sm" href={citation.url.href} target="_blank" rel="noopener noreferrer" aria-label="在新标签页打开原网页"><Icon name="external" size={15} /><span className="label-long">打开原网页</span><span className="label-short">原网页</span></a>
          ) : null}
          {others.length ? (
            <button type="button" className="btn btn-quiet btn-sm" aria-expanded={picking} aria-label="与另一来源比较" onClick={() => setPicking((v) => !v)}><Icon name="compare" size={15} /><span className="label-long">与另一来源比较</span><span className="label-short">比较</span></button>
          ) : null}
          <span className="pager">
            <button type="button" className="btn btn-quiet btn-sm" disabled={citation.number <= 1} onClick={() => onNavigate(citation.number - 1)} aria-label="上一个来源">‹</button>
            <button type="button" className="btn btn-quiet btn-sm" disabled={citation.number >= all.length} onClick={() => onNavigate(citation.number + 1)} aria-label="下一个来源">›</button>
          </span>
        </div>
      </motion.aside>
    </>
  );
}
