import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, type AuditVerdict, type ProofSummary, type SummaryFigures, type SummaryStep, type Tier } from "./api";
import { InlineMath, MathProse } from "./MathProse";
import { RemarkPanel } from "./Remark";
import { RemarkBadge } from "./RemarkBadge";
import { StatusMark } from "./StatusMark";
import { COLORS, TIER_FILL, actName, hexAlpha } from "./theme";
import { money } from "./TopBar";

const TIERS: Tier[] = ["foundations", "machinery", "bottleneck", "main"];

/** How a guide tab is asked for from a step: the proof itself, or the human proof with R3's notes. */
export type GuideTab = "proof" | "human";

interface Props {
  active: boolean;
  chapter: string | null;
  onChapter: (slug: string, tab: GuideTab) => void;
  onSelectDecl: (id: number) => void;
  compact: boolean;
}

/** Who wrote the summary, said plainly: a $0 draft or a structural outline is never presented as Ember. */
function provenance(s: ProofSummary): string {
  if (s.source === "structure") return s.badge ?? "Outline from the proof's structure ($0)";
  if (s.source === "mock") return "Mock rehearsal text, not written by a model";
  const p = s.provenance;
  if (s.source === "gemma4") return `Drafted by ${p?.model ?? "gemma4"} from the 20 proof chapters · $0 local draft, not Ember`;
  const r = p?.receipt;
  return `Written by the R4 consolidator (Ember) from the ${s.chapters} proof chapters` +
    (r ? ` · ${money(r.cost_usd)} · ${(r.input_tokens ?? 0).toLocaleString()} in / ${(r.output_tokens ?? 0).toLocaleString()} out` : "");
}

const MainLine = lazy(() => import("./MainLine"));

/** Below this width (the sidebar as it first opens, say) the page is one column, as on the compact page. */
const NARROW_PX = 900;

const VERDICT_WORD: Record<AuditVerdict, string> = { faithful: "R3 faithful", needs_fix: "R3 needs fix", unfaithful: "R3 unfaithful" };

export function Verdict({ verdict }: { verdict: AuditVerdict }) {
  // a status is a shape with a word: a check badge, an open ring, a dashed ring
  return (
    <>
      <StatusMark status={verdict === "faithful" ? "verified" : verdict === "needs_fix" ? "live" : "dead"} />
      {VERDICT_WORD[verdict]}
    </>
  );
}

/**
 * The step rail: one dot per chapter, in order, coloured by its act, with an arc from every chapter a
 * step uses to the step (arcs on the left for earlier chapters, dashed on the right for the few later
 * ones the proof's order cannot avoid). Arcs are mixed toward ink and cased in white, never additive.
 */
function StepRail({ steps, current, hover, onJump, onHover, line }: {
  steps: SummaryStep[];
  current: number | null;
  hover: number | null;
  onJump: (step: number) => void;
  onHover: (step: number | null) => void;
  line: Set<number>;
}) {
  const gap = 26;
  const x = 74;
  const top = 18;
  const h = top * 2 + gap * (steps.length - 1);
  const y = (n: number) => top + gap * (n - 1);
  const focus = hover ?? current;
  const arcs = steps.flatMap((s) => s.uses.map((u) => ({ from: u.chapter, to: s.chapter, tier: s.tier })));
  return (
    <svg className="step-rail" width={148} height={h} viewBox={`0 0 148 ${h}`} role="img" data-testid="step-rail"
      aria-label="How the steps build on one another: an arc joins each step to the chapters it uses">
      {arcs.map((a, i) => {
        const back = a.from > a.to;
        const bulge = 14 + 3.2 * Math.abs(a.to - a.from);
        const sx = back ? x + 8 : x - 8;
        const cx = back ? sx + bulge : sx - bulge;
        const d = `M ${sx} ${y(a.from)} C ${cx} ${y(a.from)}, ${cx} ${y(a.to)}, ${sx} ${y(a.to)}`;
        const on = focus != null && (a.to === focus || a.from === focus);
        const ink = on ? TIER_FILL[a.tier] : hexAlpha(COLORS.ink3, 0.42);
        return (
          <g key={i}>
            <path d={d} fill="none" stroke={COLORS.raised} strokeWidth={on ? 5 : 3.5} />
            <path d={d} fill="none" stroke={ink} strokeWidth={on ? 2.2 : 1.2} strokeDasharray={back ? "3 3" : undefined} />
          </g>
        );
      })}
      {steps.map((s) => (
        <g key={s.step} className="rail-dot" onClick={() => onJump(s.step)} onMouseEnter={() => onHover(s.step)}
          onMouseLeave={() => onHover(null)} role="button" aria-label={`Step ${s.step}: ${s.title}`} tabIndex={-1}>
          {line.has(s.chapter) && (
            <circle cx={x} cy={y(s.step)} r={focus === s.step ? 12.5 : 11} fill="none" stroke={COLORS.ink} strokeWidth={1.5}
              data-testid="rail-mainline" />
          )}
          <circle cx={x} cy={y(s.step)} r={focus === s.step ? 9 : 7.5} fill={TIER_FILL[s.tier]} stroke={COLORS.raised} strokeWidth={2} />
          <text x={x} y={y(s.step) + 3.6} textAnchor="middle" fontSize={9.5} fontWeight={700} fill={COLORS.raised}>
            {s.step}
          </text>
        </g>
      ))}
    </svg>
  );
}

function StepFigure({ f, onOpen }: { f: NonNullable<SummaryStep["figure"]>; onOpen: () => void }) {
  return (
    <button type="button" className="step-figure" data-testid="step-figure" data-for-step={f.for_step ? "1" : "0"} onClick={onOpen}
      title={f.caption ?? f.title ?? "A verified figure"}>
      <img src={f.url} alt={f.title ?? "figure"} loading="lazy" decoding="async" />
      <span className="step-figure-cap">
        <StatusMark status="verified" /> {f.for_step ? "Drawn for this step" : "From this chapter"}
        {f.r3 ? ` · R3 ${f.r3.verdict.replace("_", " ")}` : ""}
      </span>
    </button>
  );
}

function Lightbox({ f, onClose }: { f: NonNullable<SummaryStep["figure"]>; onClose: () => void }) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);
  return (
    <div className="lightbox" role="dialog" aria-modal="true" aria-label={f.title ?? "figure"} data-testid="step-lightbox"
      onClick={onClose}>
      <figure onClick={(e) => e.stopPropagation()}>
        <img src={f.url} alt={f.title ?? "figure"} />
        <figcaption>
          <strong>{f.title}</strong>
          {f.caption ? <p>{f.caption}</p> : null}
          <p className="muted">
            Drawn by R1 (Ember) in the sandbox; verified by R2, which looked at it
            {f.r3 ? `; R3 checked the caption: ${f.r3.verdict.replace("_", " ")}${f.r3.reasons ? ` (${f.r3.reasons})` : ""}` : ""}.
          </p>
          <button type="button" className="chip" onClick={onClose}>Close</button>
        </figcaption>
      </figure>
    </div>
  );
}

function StepCard({ s, current, refs, onChapter, onSelectDecl, onJump, onHover, line, note, onFigure }: {
  s: SummaryStep;
  current: boolean;
  refs: ProofSummary["refs"];
  onChapter: Props["onChapter"];
  onSelectDecl: Props["onSelectDecl"];
  onJump: (step: number) => void;
  onHover: (step: number | null) => void;
  line: boolean;
  note: { verdict: AuditVerdict; note: string } | null;
  onFigure: (f: NonNullable<SummaryStep["figure"]>) => void;
}) {
  const strong = (s.remark ?? []).filter((m) => m.status === "exact" || m.status === "named");
  // book v4: the step told in four beats; a step without them shows its text as before
  const beats = ([["Setup", s.setup_md], ["Key trick", s.trick_md], ["Why it closes", s.closes_md],
    ["Hands on", s.hands_md]] as [string, string | null | undefined][]).filter((b): b is [string, string] => !!b[1]);
  const related = (s.remark ?? []).filter((m) => m.status === "related");
  // "Hands to": a foundation chapter feeds most of the book, so the chips first show the chapters its "Hands on"
  // beat names (else the first three), and the rest on request
  const [allHands, setAllHands] = useState(false);
  const hands = s.hands ?? [];
  const named = new Set<number>();
  for (const m of (s.hands_md ?? "").matchAll(/\bChapters?\s+((?:\d+(?:\s*(?:,|and|&)\s*)?)+)/gi)) {
    for (const n of m[1].match(/\d+/g) ?? []) named.add(Number(n));
  }
  const lead = hands.filter((u) => named.has(u.chapter));
  const first = lead.length > 0 ? lead : hands.slice(0, 3);
  const handsShown = allHands || hands.length <= first.length + 1 ? hands : first;
  const handsHidden = hands.length - handsShown.length;
  return (
    <li className={`step-card tier-${s.tier}${current ? " step-current" : ""}`} data-testid="summary-step" data-step={s.step}
      data-step-slug={s.slug} id={`summary-step-${s.step}`} onMouseEnter={() => onHover(s.step)} onMouseLeave={() => onHover(null)}>
      <button type="button" className="step-open" data-testid="summary-step-open" onClick={() => onChapter(s.slug, "proof")}
        aria-label={`Step ${s.step}, chapter ${s.chapter}: ${s.title}. Open the chapter`}>
        <span className="step-num" style={{ background: TIER_FILL[s.tier] }}>{s.step}</span>
        <span className="step-title">{s.title}</span>
        <span className="step-go" aria-hidden="true">
          Open the chapter →
        </span>
      </button>
      <div className={`step-body${s.figure ? " has-figure" : ""}`}>
        <div className="step-text">
          {s.intuition_md && (
            <div className="step-intuition" data-testid="step-intuition">
              <span className="step-label">Why it matters</span>
              <MathProse text={s.intuition_md} refs={refs} onSelectDecl={onSelectDecl} />
            </div>
          )}
          {s.key_tex && (
            <div className="step-key" data-testid="step-key">
              <MathProse text={`$$\n${s.key_tex}\n$$` + (s.key_ref ? `\n\nStated in [[lean:${s.key_ref}]].` : "")} refs={refs}
                onSelectDecl={onSelectDecl} />
            </div>
          )}
          {beats.length > 0 ? (
            <dl className="step-beats" data-testid="step-beats">
              {beats.map(([label, md]) => (
                <div className="step-beat" key={label}>
                  <dt className="step-label">{label}</dt>
                  <dd>
                    <MathProse text={md} refs={refs} onSelectDecl={onSelectDecl} />
                  </dd>
                </div>
              ))}
            </dl>
          ) : s.text_md ? (
            <MathProse text={s.text_md} refs={refs} onSelectDecl={onSelectDecl} />
          ) : s.headline ? (
            <p className="step-headline">{s.headline.includes("$") ? <InlineMath text={s.headline} /> : s.headline}</p>
          ) : (
            <p className="muted">No headline yet.</p>
          )}
          {note && note.verdict !== "faithful" && (
            <p className="step-review" data-testid="step-review">
              <StatusMark status="live" /> R3 on this step: {note.note.includes("$") ? <InlineMath text={note.note} /> : note.note}
            </p>
          )}
        </div>
        {s.figure && <StepFigure f={s.figure} onOpen={() => s.figure && onFigure(s.figure)} />}
      </div>
      <div className="step-meta">
        <button type="button" className="chip chip-deep" data-testid="step-deep-dive" onClick={() => onChapter(s.slug, "human")}
          title="Open the chapter's human proof, its worked example and its verified plots">
          Deep dive →
        </button>
        {strong.map((m) => (
          <RemarkBadge key={m.n} n={m.n} status={m.status} title={`${m.title}: ${m.gist}`}
            onClick={() => document.getElementById(`remark-row-${m.n}`)?.scrollIntoView({ block: "center" })} />
        ))}
        {related.length > 0 && (
          <button type="button" className="chip chip-related" data-testid="step-remark-related"
            title={related.map((m) => `Note #${m.n} (related): ${m.title}`).join("; ")}
            onClick={() => document.getElementById(`remark-row-${related[0].n}`)?.scrollIntoView({ block: "center" })}>
            +{related.length} related {related.length === 1 ? "milestone" : "milestones"}
          </button>
        )}
        {s.uses.length > 0 && (
          <span className="step-uses">
            Uses
            {s.uses.map((u) => (
              <button key={u.chapter} type="button" className="chip chip-step" data-testid="summary-uses"
                onClick={() => onJump(u.chapter)} title={`Go to step ${u.chapter}`}>
                {u.chapter}
              </button>
            ))}
          </span>
        )}
        {handsShown.length > 0 && (
          <span className="step-uses">
            Hands to
            {handsShown.map((u) => (
              <button key={u.chapter} type="button" className="chip chip-step" data-testid="summary-hands"
                onClick={() => onJump(u.chapter)} title={`Go to step ${u.chapter}`}>
                {u.chapter}
              </button>
            ))}
            {handsHidden > 0 && (
              <button type="button" className="chip chip-step" data-testid="summary-hands-more" data-count={handsHidden}
                onClick={() => setAllHands(true)} title={`Show the other ${handsHidden} chapters that build on this one`}>
                +{handsHidden}
              </button>
            )}
          </span>
        )}
        {s.has_proof && (
          <button type="button" className="chip" data-testid="step-proof" onClick={() => onChapter(s.slug, "proof")}>
            <StatusMark status="verified" />
            Proof{s.proof_source && s.proof_source !== "ember" ? ` (${s.proof_source} draft)` : ""}
          </button>
        )}
        {line && (
          <span className="chip chip-line" data-testid="step-mainline" title="This chapter holds results on the main line">
            On the main line
          </span>
        )}
        {s.audit?.verdict && (
          <button type="button" className="chip" data-testid="step-audit" onClick={() => onChapter(s.slug, "human")}>
            <Verdict verdict={s.audit.verdict} />
            {s.fix_rounds ? ` · after ${s.fix_rounds} fix round${s.fix_rounds > 1 ? "s" : ""}` : ""}
          </button>
        )}
        {s.gate && (
          <button type="button" className="chip chip-gate" data-testid="step-gate" onClick={() => s.gate && onSelectDecl(s.gate.decl_id)}
            title={`The chapter's gate theorem: ${s.gate.full_name}` +
              (s.gate.r3_verdict ? ` (R3 on it, from the atlas run: ${s.gate.r3_verdict.replace("_", " ")})` : "")}>
            {s.gate.r3_verdict && <StatusMark status={s.gate.r3_verdict === "faithful" ? "verified" : "live"} />}
            <span className="chip-label">Gate: {s.gate.full_name.split(".").slice(-1)[0]}</span>
          </button>
        )}
        {s.verified_witnesses > 0 && (
          <button type="button" className="chip" data-testid="step-witnesses" onClick={() => onChapter(s.slug, "proof")}>
            {s.verified_witnesses} verified {s.verified_witnesses === 1 ? "witness" : "witnesses"}
          </button>
        )}
        {s.has_example && (
          <button type="button" className="chip" data-testid="step-example" onClick={() => onChapter(s.slug, "human")}>
            Worked example
          </button>
        )}
      </div>
    </li>
  );
}

/**
 * The proof in 20 steps (#panel=steps; a view on the compact page): where the page comes from, the arc, then
 * one card per chapter in the order the proof is built, grouped by act. A card opens its chapter in the
 * guide; its chips go to the proof, to R3's audit and the worked example (the Human proof tab), and the rail
 * shows which steps each one uses. `#panel=steps&chapter=<slug>` scrolls to that step, so a take is repeatable.
 *
 * It lays itself out by its own width, because the panel that holds it can be dragged from a narrow column
 * to most of the screen: one column below NARROW_PX, the step rail beside the cards above it.
 */
export default function SummaryView({ active, chapter, onChapter, onSelectDecl, compact }: Props) {
  const [data, setData] = useState<ProofSummary | null>(null);
  const [figures, setFigures] = useState<SummaryFigures | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [hover, setHover] = useState<number | null>(null);
  const [shown, setShown] = useState<NonNullable<SummaryStep["figure"]> | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [narrow, setNarrow] = useState(false);
  // false until the panel's width has been read: the page is not in its layout before that
  const [fitted, setFitted] = useState(compact);
  const slim = compact || narrow;
  const slimRef = useRef(slim);
  slimRef.current = slim;

  useEffect(() => {
    api.summary().then(setData).catch((e: Error) => setError(e.message));
    api.summaryFigures().then(setFigures).catch(() => setFigures(null));
  }, []);

  // measured on the scroller itself, which exists only once the summary has loaded, and before the first
  // paint, so a narrow panel never shows the wide page for a frame
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || compact) return;
    const fit = () => {
      const width = el.getBoundingClientRect().width;
      if (width <= 0) return; // a hidden panel has no width: keep the last layout
      setNarrow(width < NARROW_PX);
      setFitted(true);
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(el);
    return () => observer.disconnect();
  }, [compact, data]);

  const line = useMemo(() => new Set(data?.mainline?.graph?.chapters_on_line ?? []), [data]);
  const notes = useMemo(() => {
    const out = new Map<number, { verdict: AuditVerdict; note: string }>();
    for (const it of data?.review?.items ?? []) {
      const m = /^step:(\d+)$/.exec(it.ref);
      if (m) out.set(Number(m[1]), { verdict: it.verdict, note: it.note });
    }
    return out;
  }, [data]);

  const current = useMemo(() => data?.steps.find((s) => s.slug === chapter)?.step ?? null, [data, chapter]);

  const jump = useCallback((step: number) => {
    const el = scroller.current?.querySelector<HTMLElement>(`#summary-step-${step}`);
    if (!el) return;
    el.scrollIntoView({ block: slimRef.current ? "start" : "center" });
    el.classList.remove("step-flash");
    void el.offsetWidth; // restart the flash
    el.classList.add("step-flash");
  }, []);

  // The page goes to the open chapter's step once for each chapter: a link that names one lands on it, and
  // coming back from a chapter finds its step. Coming back from anything else finds the page as it was left.
  // It waits for the layout: a step found in the wide page is somewhere else once the page is one column.
  const jumped = useRef<number | null>(null);
  useEffect(() => {
    if (!active || !fitted || current == null || jumped.current === current) return;
    jumped.current = current;
    jump(current);
  }, [active, fitted, current, jump]);

  if (error) return <section className="summary summary-empty"><p className="note-error">{error}</p></section>;
  if (!data) return <section className="summary summary-empty"><p className="muted">Opening the summary…</p></section>;

  const title = data.title ?? `The proof in ${data.chapters} steps`;
  const v3 = data.format === "v3";
  const slugOf = (c: number) => data.steps.find((x) => x.chapter === c)?.slug;
  const remark = data.crosswalk?.source ? data.crosswalk : null;
  const toMilestones = () => document.getElementById("remark-panel")?.scrollIntoView();
  return (
    <section className={`summary${narrow && !compact ? " summary-narrow" : ""}`} data-testid="summary-view" data-source={data.source}
      data-layout={slim ? "column" : "wide"} aria-label="The proof in 20 steps">
      <div className="summary-scroll" ref={scroller}>
        <header className="summary-head">
          <p className="summary-kicker">The Riemann hypothesis, as the Lean archive proves it · {data.chapters} steps</p>
          <h1 data-testid="summary-title">{title.includes("$") ? <InlineMath text={title} /> : title}</h1>
          <p className={`proof-badge proof-${data.source}`} data-testid="summary-badge">
            {provenance(data)}
            {data.provenance?.stale ? " · written before the newest chapter versions" : ""}
          </p>
          {data.review?.verdict && (
            <p className="summary-review" data-testid="summary-review">
              <Verdict verdict={data.review.verdict} /> : R3 read every step of this summary against its chapter and the
              main line{data.provenance?.fix_rounds ? `, after ${data.provenance.fix_rounds} fix round${data.provenance.fix_rounds > 1 ? "s" : ""}` : ""}.
            </p>
          )}
          {remark?.source && (
            // where the page comes from, said before anything else is read: the remark is the guide, the Lean the proof
            <aside className="summary-origin" data-testid="summary-origin" aria-label={`Where these ${data.chapters} steps come from`}>
              <h2>Where these {data.chapters} steps come from</h2>
              <p>
                This proof in {data.chapters} steps is based on {remark.source.author}'s {remark.source.pages}-page remark on the
                proof:{" "}
                <a href={remark.source.url} target="_blank" rel="noreferrer" data-testid="summary-origin-link">
                  read the remark (PDF, {remark.source.pages} pages)
                </a>
                . The remark gives {v3 ? "the proof's central idea, which the overview below tells, and " : ""}a list of{" "}
                {remark.milestones.length} milestones. Each milestone is given here in our paraphrase and checked against the
                declarations the proof uses (
                <a href="#remark-panel" data-testid="summary-origin-milestones" onClick={(e) => { e.preventDefault(); toMilestones(); }}>
                  see the milestones
                </a>
                ).
              </p>
              <p>
                The {data.chapters} steps do not follow the {remark.milestones.length} milestones one for one. Each step
                is one of the {data.chapters} chapters that Eddie divides the Lean archive into, in the order the proof
                is built, and it shows the milestones its chapter carries.
              </p>
            </aside>
          )}
          {data.arc_md && (
            <div className={`summary-arc${v3 ? " summary-overview" : ""}`} data-testid="summary-arc" data-format={data.format ?? "v1"}>
              {v3 && <h2 data-testid="summary-overview">How the proof works</h2>}
              <MathProse text={data.arc_md} refs={data.refs} onSelectDecl={onSelectDecl} />
            </div>
          )}
        </header>
        {data.mainline && (
          <Suspense fallback={<p className="muted">Drawing the main line…</p>}>
            <MainLine data={data.mainline} figures={figures} refs={data.refs} onSelectDecl={onSelectDecl} onChapter={onChapter}
              compact={slim} />
          </Suspense>
        )}
        <div className="summary-body">
          {!slim && (
            <aside className="summary-rail">
              <StepRail steps={data.steps} current={current} hover={hover} onJump={jump} onHover={setHover} line={line} />
              <p className="guide-note">An arc joins a step to each chapter it uses; dashed arcs reach a later chapter.
                {line.size ? " A ring marks a chapter on the main line." : ""}</p>
            </aside>
          )}
          <div className="summary-acts">
            {TIERS.map((tier) => {
              const rows = data.steps.filter((s) => s.tier === tier);
              if (!rows.length) return null;
              return (
                <section key={tier} className="summary-act">
                  <h2 className={`contents-act tier-${tier}`}>
                    <i className="act-chip" />
                    {actName(tier, true)}
                  </h2>
                  <ol className="step-list">
                    {rows.map((s) => (
                      <StepCard key={s.step} s={s} current={s.step === current} refs={data.refs} onChapter={onChapter}
                        onSelectDecl={onSelectDecl} onJump={jump} onHover={setHover} line={line.has(s.chapter)}
                        note={notes.get(s.step) ?? null} onFigure={setShown} />
                    ))}
                  </ol>
                </section>
              );
            })}
            {data.crosswalk && (
              <RemarkPanel cw={data.crosswalk} slugOf={slugOf} onChapter={onChapter} onSelectDecl={onSelectDecl} />
            )}
            {data.horizon_md && (
              <section className="summary-horizon" data-testid="summary-horizon">
                <h2>What the archive formalizes along the way</h2>
                <MathProse text={data.horizon_md} refs={data.refs} onSelectDecl={onSelectDecl} />
                <p className="guide-note">Each item is a result the Lean states, tagged to its declaration; nothing here claims
                  novelty or reception.</p>
              </section>
            )}
            {data.outlook_md && (
              <section className="summary-outlook" data-testid="summary-outlook">
                <h2>Where the reduction leads</h2>
                <MathProse text={data.outlook_md} refs={data.refs} onSelectDecl={onSelectDecl} />
                <p className="guide-note">An interpretation of what the formal proof states and joins, not part of the proof.</p>
              </section>
            )}
          </div>
        </div>
      </div>
      {shown && <Lightbox f={shown} onClose={() => setShown(null)} />}
    </section>
  );
}
