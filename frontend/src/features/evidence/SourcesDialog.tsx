import { useState } from "react";
import { kindChip, kindLabel, type NormalizedCitation } from "../../domain/citations";
import { Sheet } from "../shell/Dialogs";

const filterLabels = { all: "全部", knowledge: "知识库", web: "网页", controlled: "受控观察" };
type Filter = keyof typeof filterLabels;

/** Filtering never renumbers: each row keeps its original citation number and kind. */
export function SourcesDialog({ open, onOpenChange, citations, onInspect, demo = false }: {
  open: boolean; onOpenChange: (open: boolean) => void; citations: NormalizedCitation[]; onInspect: (n: number) => void;
  /** Only the explicit demo mode is labelled as sample data. */
  demo?: boolean;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const shown = citations.filter((c) => filter === "all" || (filter === "web" ? c.kind === "web-snapshot" || c.kind === "web-original" : c.kind === filter));
  return (
    <Sheet open={open} onOpenChange={onOpenChange} title="全部来源" description={"按引用编号排列；顺序不代表可信度。" + (demo ? "示例数据。" : "")}>
      <div className="filter segmented" role="radiogroup" aria-label="来源类型" style={{ flexWrap: "wrap" }}>
        {(Object.keys(filterLabels) as Filter[]).map((f) => (
          <button key={f} type="button" role="radio" className="seg-btn" aria-checked={filter === f} onClick={() => setFilter(f)}>
            {f === "all" ? `全部 ${citations.length}` : filterLabels[f]}
          </button>
        ))}
      </div>
      <div>
        {shown.map((c) => (
          <div key={c.sourceId} className="source-row">
            <span className="num">来源{c.number}</span>
            <div style={{ minWidth: 0 }}>
              <span className={"chip " + kindChip(c.kind)}>{kindLabel(c.kind)}</span>
              <div className="title" style={{ marginTop: 4 }}>{c.displayTitle}</div>
              {c.address ? <div className="insp-address">{c.address}</div> : null}
              <button type="button" className="link-btn" style={{ marginTop: 6 }} onClick={() => onInspect(c.number)}>在报告旁检查</button>
            </div>
          </div>
        ))}
      </div>
    </Sheet>
  );
}
