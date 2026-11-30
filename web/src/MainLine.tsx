import { useMemo, useState } from "react";
import type { LeanRef, MainLine as MainLineData, MainLineNode, SummaryFigures } from "./api";
import { MathProse } from "./MathProse";
import { WrittenLine } from "./HumanProof";
import CeilingFigure from "./figures/CeilingFigure";
import PolarZeta from "./figures/PolarZeta";
import { StatusMark } from "./StatusMark";
import { COLORS, TIER_FILL, hexAlpha } from "./theme";
import { Verdict } from "./SummaryView";

/**
 * The book's main line, above the 20 steps: the chain of results that carries the proof, from a chain of theta
 * lifts about √X long and the ceiling it proves, through Landau's step, to the Riemann hypothesis.
 *
 * The diagram is $0: exact paths of references in the cone between hand-named anchors (`make mainline`); a chip
 * opens its declaration. The text beside it is the decompiled main line (R4, checked by R3) when it has been
 * written. The remark's line on the chain length is our paraphrase; its page is read from the sha-pinned PDF.
 */

interface Props {
  data: MainLineData;
  figures: SummaryFigures | null;
  refs: Record<string, LeanRef>;
  onSelectDecl: (id: number) => void;
  onChapter: (slug: string, tab: "proof" | "human") => void;
  compact: boolean;
}

const CHIP_W = 168;
const CHIP_H = 30;
const ROW = 50;
const BRANCH_ORDER = { ceiling: 0, junction: 1, lifts: 2, summit: 1 } as const;

interface Placed extends MainLineNode {
  x: number;
  y: number;
  depth: number;
}

/** A layered layout: each anchor sits one row above the highest anchor it uses; the summit is on top. */
function layout(nodes: MainLineNode[], edges: MainLineData["graph"] extends infer G ? G extends { edges: infer E } ? E : never : never) {
  const anchors = nodes.filter((n) => n.anchor);
  const ids = new Set(anchors.map((n) => n.id));
  const uses = new Map<number, number[]>();
  for (const e of edges) if (ids.has(e.from) && ids.has(e.to)) uses.set(e.from, [...(uses.get(e.from) ?? []), e.to]);
  const depth = new Map<number, number>();
  const visit = (id: number): number => {
    if (depth.has(id)) return depth.get(id) as number;
    depth.set(id, 0);
    const d = Math.max(-1, ...(uses.get(id) ?? []).map(visit)) + 1;
    depth.set(id, d);
    return d;
  };
  anchors.forEach((n) => visit(n.id));
  const rows = new Map<number, MainLineNode[]>();
  for (const n of anchors) rows.set(depth.get(n.id) as number, [...(rows.get(depth.get(n.id) as number) ?? []), n]);
  const top = Math.max(...rows.keys());
  const widest = Math.max(...[...rows.values()].map((r) => r.length));
  const width = Math.max(widest * (CHIP_W + 14) + 14, 4 * (CHIP_W + 14));
  const placed: Placed[] = [];
  for (const [d, row] of rows) {
    row.sort((a, b) => (BRANCH_ORDER[a.branch ?? "summit"] - BRANCH_ORDER[b.branch ?? "summit"]) || ((a.chapter ?? 0) - (b.chapter ?? 0)));
    const span = row.length * (CHIP_W + 14) - 14;
    row.forEach((n, i) => placed.push({ ...n, depth: d, x: (width - span) / 2 + i * (CHIP_W + 14), y: 10 + (top - d) * ROW }));
  }
  return { placed, width, height: 10 + (top + 1) * ROW };
}

function Diagram({ graph, onSelectDecl, hover, setHover }: {
  graph: NonNullable<MainLineData["graph"]>;
  onSelectDecl: (id: number) => void;
  hover: number | null;
  setHover: (id: number | null) => void;
}) {
  const { placed, width, height } = useMemo(() => layout(graph.nodes, graph.edges), [graph]);
  const at = new Map(placed.map((p) => [p.id, p]));
  return (
    <svg className="ml-diagram" data-testid="mainline-diagram" width={width} height={height} viewBox={`0 0 ${width} ${height}`}
      role="img" aria-label="The main line: each result above uses the ones joined to it below">
      {graph.edges.map((e, i) => {
        const a = at.get(e.from);
        const b = at.get(e.to);
        if (!a || !b) return null;
        const x1 = a.x + CHIP_W / 2;
        const y1 = a.y + CHIP_H;
        const x2 = b.x + CHIP_W / 2;
        const y2 = b.y;
        const d = `M ${x1} ${y1} C ${x1} ${(y1 + y2) / 2}, ${x2} ${(y1 + y2) / 2}, ${x2} ${y2}`;
        const on = hover != null && (hover === e.from || hover === e.to);
        const tier = b.tier ?? "main";
        return (
          <g key={i}>
            <path d={d} fill="none" stroke={COLORS.raised} strokeWidth={on ? 5 : 4} />
            <path d={d} fill="none" stroke={on ? TIER_FILL[tier] : hexAlpha(COLORS.ink3, 0.55)} strokeWidth={on ? 2 : 1.3}
              strokeDasharray={e.weak ? "3 3" : undefined} />
            {e.hops > 1 && (
              <text x={(x1 + x2) / 2 + 4} y={(y1 + y2) / 2 + 3} fontSize={9.5} fill={COLORS.ink3}>
                via {e.hops - 1}
              </text>
            )}
          </g>
        );
      })}
      {placed.map((n) => {
        const fill = n.tier ? TIER_FILL[n.tier] : COLORS.ink3;
        return (
          <g key={n.id} className="ml-chip" transform={`translate(${n.x} ${n.y})`} role="button" tabIndex={0}
            data-testid="mainline-node" data-name={n.name} onClick={() => onSelectDecl(n.id)}
            onKeyDown={(ev) => { if (ev.key === "Enter") onSelectDecl(n.id); }}
            onMouseEnter={() => setHover(n.id)} onMouseLeave={() => setHover(null)} onFocus={() => setHover(n.id)}>
            <title>{`${n.name} (chapter ${n.chapter}): ${n.label}`}</title>
            <rect width={CHIP_W} height={CHIP_H} rx={8} fill={COLORS.raised} stroke={hover === n.id ? fill : COLORS.lineStrong}
              strokeWidth={hover === n.id ? 2 : 1} />
            <circle cx={14} cy={CHIP_H / 2} r={9} fill={fill} />
            <text x={14} y={CHIP_H / 2 + 3.5} textAnchor="middle" fontSize={9.5} fontWeight={700} fill={COLORS.raised}>
              {n.chapter}
            </text>
            <text x={28} y={CHIP_H / 2 + 4} fontSize={11.5} fill={COLORS.ink}>
              {(n as MainLineNode & { short?: string }).short ?? n.label}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export default function MainLine({ data, figures, refs, onSelectDecl, onChapter, compact }: Props) {
  const [hover, setHover] = useState<number | null>(null);
  const [full, setFull] = useState(false);
  const text = data.text;
  const node = hover != null ? data.graph?.nodes.find((n) => n.id === hover) : null;
  const goal = text?.sections[0];
  return (
    <section className="mainline" data-testid="mainline" aria-label="The main line">
      <h2 className="mainline-title">The main line</h2>
      <p className="mainline-kicker">
        From a chain of theta lifts about √X long and the ceiling it proves, through Landau's step, to the Riemann
        hypothesis: the results that carry the proof, across chapters {data.graph?.chapters_on_line.join(", ")}.
      </p>
      {figures?.remark && (
        <div className="mainline-remark" data-testid="mainline-remark" data-kind={figures.remark.kind ?? "quote"}>
          <p>{figures.remark.text}</p>
          <footer>
            Levent Alpöge's remark, p. {figures.remark.page}, in our paraphrase (
            <a href={figures.remark.url} target="_blank" rel="noreferrer">remark.pdf</a>). The Lean states the chain's
            length in GlobalTheory.EX.RankVal: √(xδ₁) ≤ m ≤ 2√(xδ₁).
          </footer>
        </div>
      )}
      <div className="mainline-body">
        {data.graph && (
          <div className="mainline-graph">
            <div className="ml-scroll">
              <Diagram graph={data.graph} onSelectDecl={onSelectDecl} hover={hover} setHover={setHover} />
            </div>
            <p className="guide-note" data-testid="mainline-hover">
              {node
                ? `${node.name} · chapter ${node.chapter}: ${node.label}`
                : "Each result uses the ones joined to it below (exact paths of references in the Lean; “via k” counts the declarations between). Labels are Eddie's short descriptions of each Lean statement; open a chip for the statement itself."}
            </p>
          </div>
        )}
        <div className="mainline-text" data-testid="mainline-text">
          {text ? (
            <>
              <p className="mainline-headline">{text.headline}</p>
              <p className="mainline-meta">
                <span className="chip" data-testid="mainline-written">
                  {text.written_by?.source === "ember" ? (
                    <>
                      <StatusMark status="verified" /> Written by the R4 consolidator (Ember)
                    </>
                  ) : text.written_by?.source === "gemma4" ? (
                    "Drafted by gemma4 ($0 local draft, not Ember)"
                  ) : (
                    "Mock rehearsal text, not written by a model"
                  )}
                </span>
                {text.audit?.verdict && (
                  <span className="chip" data-testid="mainline-audit">
                    <Verdict verdict={text.audit.verdict} />
                    {text.fix_rounds ? ` · after ${text.fix_rounds} fix round${text.fix_rounds > 1 ? "s" : ""}` : ""}
                  </span>
                )}
              </p>
              {goal && <MathProse text={goal.md} refs={{ ...refs, ...text.refs }} onSelectDecl={onSelectDecl} />}
              {full && text.sections.slice(1).map((s) => (
                <div key={s.title} className="mainline-section">
                  <h3>{s.title}</h3>
                  <MathProse text={s.md} refs={{ ...refs, ...text.refs }} onSelectDecl={onSelectDecl} />
                </div>
              ))}
              <button type="button" className="chip" data-testid="mainline-more" onClick={() => setFull((f) => !f)}>
                {full ? "Show less" : "Read the whole main line"}
              </button>
              <WrittenLine by={text.written_by} what="this main line" />
            </>
          ) : (
            <p className="muted">The main line's text has not been written yet; the diagram is the proof's own structure.</p>
          )}
          {data.graph && (
            <ul className="mainline-chapters">
              {data.graph.chapters_on_line.map((c) => {
                const n = data.graph?.nodes.find((x) => x.chapter === c && x.slug);
                return (
                  <li key={c}>
                    <button type="button" className="chip chip-step" onClick={() => n?.slug && onChapter(n.slug, "proof")}>
                      {c}
                    </button>
                    <span>{data.graph?.roles[String(c)]?.replace(/^Chapter \d+ is on the main line: it holds /, "")}</span>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      </div>
      {figures?.available && (
        <div className={`mainline-figures${compact ? " stack" : ""}`}>
          <CeilingFigure data={figures.ceiling} compact={compact} />
          <PolarZeta data={figures.polar} compact={compact} />
        </div>
      )}
    </section>
  );
}
