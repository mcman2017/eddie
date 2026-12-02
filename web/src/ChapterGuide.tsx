import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { RemarkBadge } from "./RemarkBadge";
import { api, type ChapterDetail, type ChapterSummary, type ChapterTheorem, type ProofChapter, type Tier, type Witness } from "./api";
import { AudioWitness } from "./AudioWitness";
import { Prose } from "./Prose";
import { routeText, writeRoute } from "./route";
import { StatusMark } from "./StatusMark";
import { actName } from "./theme";
import { ReceiptLine, WitnessViewer } from "./WitnessViewer";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const TIERS: Tier[] = ["foundations", "machinery", "bottleneck", "main"];
const short = (title: string) => title.split(" · ").pop() ?? title;

export type GuideView = "proof" | "human" | "audit";

// KaTeX (about 270 kB with its fonts) loads only when a chapter with a proof is opened: production serves
// none, so it never downloads it, and the main chunk stays as it was.
const MathProse = lazy(() => import("./MathProse").then((m) => ({ default: m.MathProse })));
const InlineMath = lazy(() => import("./MathProse").then((m) => ({ default: m.InlineMath })));
const HumanProof = lazy(() => import("./HumanProof").then((m) => ({ default: m.HumanProof })));
const WrittenLine = lazy(() => import("./HumanProof").then((m) => ({ default: m.WrittenLine })));

/** Who wrote a proof chapter, said plainly: a gemma4 or mock text is never presented as Ember output. */
function proofBadge(p: ProofChapter): string {
  const source = p.written_by?.source ?? (p.provider === "local" ? "gemma4" : p.provider);
  if (source === "ember") return "Decompiled from the Lean source by the R4 consolidator (Ember)";
  if (source === "mock") return "Mock rehearsal text, not written by a model";
  return `Decompiled from the Lean source by ${p.model ?? "gemma4"} · $0 local draft, not Ember`;
}

function viewFromRoute(): GuideView {
  const v = routeText("guide");
  return v === "audit" || v === "human" ? v : "proof";
}

function day(iso: string | null): string {
  if (!iso) return "a later day";
  const [, m, d] = iso.split("-").map(Number);
  return `${MONTHS[(m ?? 1) - 1]} ${d}`;
}

/** The opening paragraphs of a stub: the structured sections below repeat the rest with links. */
function synopsis(markdown: string, badge: string | null): string {
  const blocks = markdown.split(/\n{2,}/).map((b) => b.trim()).filter(Boolean);
  const kept = [];
  for (const b of blocks) {
    if (badge && b === badge) continue;
    if (/^\*\*(Builds on|Feeds|Final theorems|Chokepoints|Bottleneck theorems|Authors' summary PDF|Companion remark)/.test(b) || b.startsWith("The R4 consolidator")) break;
    kept.push(b);
  }
  return kept.join("\n\n");
}

interface Props {
  slug: string | null;
  chapters: ChapterSummary[];
  onChapter: (slug: string | null) => void;
  onSelectDecl: (id: number) => void;
  /** The capture layout: the guide reads exactly as it did before proof chapters existed. */
  cinema?: boolean;
  /** A tab asked for from outside (the summary's chips); the nonce makes the same ask count twice. */
  ask?: { view: GuideView; nonce: number } | null;
  onReadSummary?: () => void;
}

export function ChapterGuide({ slug, chapters, onChapter, onSelectDecl, cinema = false, ask = null, onReadSummary }: Props) {
  const [detail, setDetail] = useState<ChapterDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [view, setView] = useState<GuideView>(viewFromRoute);
  const changeView = (next: GuideView) => {
    setView(next);
    writeRoute({ guide: next === "proof" ? null : next });
  };
  useEffect(() => {
    if (ask) setView(ask.view);
  }, [ask]);

  useEffect(() => {
    if (!slug) return;
    let live = true;
    setError(null);
    api
      .chapter(slug)
      .then((d) => live && setDetail(d))
      .catch((e: Error) => live && setError(e.message));
    return () => {
      live = false;
    };
  }, [slug]);

  if (!slug) return <Contents chapters={chapters} onChapter={onChapter} onReadSummary={cinema ? undefined : onReadSummary} />;
  if (error) return <p className="note-error">{error}</p>;
  if (!detail) return <p className="muted">Opening the chapter…</p>;

  const d = detail;
  const stale = d.slug !== slug;
  const visuals = d.witnesses.filter((w) => w.kind === "plot" || w.kind === "animation");
  const audio = d.witnesses.filter((w) => w.kind === "audio");
  const spectrograms = d.witnesses.filter((w) => w.kind === "spectrogram");
  // A chapter shows what was verified. Every render the critic rejected is kept, at the foot of the page, and
  // the two halves of a redrawn figure point at each other. (#cinema keeps the pairs side by side, as recorded.)
  const rejected = (w: Witness) => w.status === "rejected";
  const shownVisuals = cinema ? visuals : visuals.filter((w) => !rejected(w));
  const shownAudio = cinema ? audio : audio.filter((w) => !rejected(w));
  const rejectedVisuals = cinema ? [] : visuals.filter(rejected);
  const rejectedAudio = cinema ? [] : audio.filter(rejected);
  const rejectedCount = rejectedVisuals.length + rejectedAudio.length;
  const toWitness = (id: number) => document.getElementById(`witness-${id}`)?.scrollIntoView({ block: "center" });
  const notes: Record<number, ReactNode> = {};
  let redrawn = 0;
  for (const w of shownVisuals) {
    const before = w.supersedes_id != null ? rejectedVisuals.find((r) => r.id === w.supersedes_id) : undefined;
    if (w.status !== "verified" || !before) continue;
    redrawn += 1;
    notes[w.id] = (
      <>
        Redrawn after a rejection:{" "}
        <button type="button" className="link" data-testid="witness-before" onClick={() => toWitness(before.id)}>
          the rejected render is at the foot of this page
        </button>
        .
      </>
    );
    notes[before.id] = (
      <>
        Redrawn and verified:{" "}
        <button type="button" className="link" data-testid="witness-after" onClick={() => toWitness(w.id)}>
          see the verified figure above
        </button>
        .
      </>
    );
  }
  const text = d.synthesis_md ? (d.source === "seed" ? synopsis(d.synthesis_md, d.badge) : d.synthesis_md) : "";
  // #cinema keeps the guide as it was before proofs existed: no proof, no tabs, nothing new in the frame
  const proof = cinema ? null : (d.proof ?? null);
  const showProof = proof !== null && view === "proof";
  const showHuman = proof !== null && view === "human";
  const reading = showProof || showHuman;

  return (
    <article className="guide" data-testid="chapter-guide" data-slug={d.slug} aria-busy={stale}>
      <header className="guide-head">
        <div className="guide-nav">
          <button type="button" className="link" onClick={() => onChapter(null)}>
            All chapters
          </button>
          <span className="guide-count">
            Chapter {d.chapter} of {d.chapters}
          </span>
          <span className="guide-steps">
            <button type="button" disabled={!d.prev} onClick={() => d.prev && onChapter(d.prev)} data-testid="tour-prev" title="Left arrow">
              Previous
            </button>
            <button type="button" disabled={!d.next} onClick={() => d.next && onChapter(d.next)} data-testid="tour-next" title="Right arrow">
              Next
            </button>
          </span>
        </div>
        <p className={`guide-tier tier-${d.tier}`}>{actName(d.tier, true)}</p>
        <h1>{short(d.title)}</h1>
        {d.title !== short(d.title) && <p className="guide-path">{d.title}</p>}
        {d.badge ? (
          <p className="stub-badge" data-testid="stub-badge">
            {d.badge}
          </p>
        ) : proof && reading ? (
          <>
            {proof.headline && (
              <p className="guide-headline" data-testid="proof-headline">
                {proof.headline.includes("$") ? (
                  <Suspense fallback={proof.headline.replace(/\$/g, "")}>
                    <InlineMath text={proof.headline} />
                  </Suspense>
                ) : (
                  proof.headline
                )}
              </p>
            )}
            <p className={`proof-badge proof-${proof.written_by?.source ?? proof.provider}`} data-testid="proof-badge">
              {proofBadge(proof)}
            </p>
            {proof.written_by?.source === "ember" && (
              <Suspense fallback={null}>
                <WrittenLine by={proof.written_by} what="Written" />
              </Suspense>
            )}
          </>
        ) : d.source ? (
          <>
            {d.headline && <p className="guide-headline">{d.headline}</p>}
            <p className="source-badge" data-testid="source-badge">
              {d.source === "ember"
                ? "Written by the R4 consolidator"
                : d.source === "mock"
                  ? "Mock rehearsal text, not written by a model"
                  : `Written by the R4 consolidator (${d.source})`}
            </p>
            <ReceiptLine receipt={d.receipt} />
          </>
        ) : (
          <p className="stub-badge">No text yet: run make seed for the $0 structural stub</p>
        )}
        {proof && (
          <div className="guide-views" role="tablist" aria-label="How to read this chapter" data-testid="guide-view-switch">
            <button type="button" role="tab" aria-selected={view === "proof"} data-testid="guide-view-proof" onClick={() => changeView("proof")}>
              Proof
            </button>
            <button type="button" role="tab" aria-selected={view === "human"} data-testid="guide-view-human" onClick={() => changeView("human")}>
              Human proof
            </button>
            <button type="button" role="tab" aria-selected={view === "audit"} data-testid="guide-view-audit" onClick={() => changeView("audit")}>
              Lean audit
            </button>
          </div>
        )}
      </header>

      {proof && showProof && (
        <div className="proof" data-testid="proof-view">
          <Suspense fallback={<p className="muted">Typesetting the proof…</p>}>
            {proof.sections.map((sec) => (
              <section key={sec.title} className="proof-section">
                <h2>{sec.title}</h2>
                <MathProse text={sec.md} refs={proof.refs} onSelectDecl={onSelectDecl} />
              </section>
            ))}
          </Suspense>
        </div>
      )}

      {proof && showHuman && (
        <Suspense fallback={<p className="muted">Typesetting the proof…</p>}>
          <HumanProof proof={proof} onSelectDecl={onSelectDecl} remark={cinema ? undefined : d.remark} />
        </Suspense>
      )}

      {!reading && text && (
        <div className="prose">
          <Prose text={text} />
        </div>
      )}

      {!reading && (d.builds_on.length > 0 || d.feeds.length > 0) && (
        <section className="insp-section">
          <h2>Where it sits in the proof</h2>
          <div className="guide-flow">
            <FlowList title="Builds on" items={d.builds_on} onChapter={onChapter} empty="nothing upstream" />
            <span className="guide-arrow" aria-hidden="true">
              →
            </span>
            <span className="guide-here">Chapter {d.chapter}</span>
            <span className="guide-arrow" aria-hidden="true">
              →
            </span>
            <FlowList title="Feeds" items={d.feeds} onChapter={onChapter} empty={d.tier === "main" ? "the proof ends here" : "nothing downstream"} />
          </div>
          <p className="guide-note">A → B means B builds on A. Counts are net references between the two chapters.</p>
        </section>
      )}

      {!reading && d.final_theorems.length > 0 && (
        <section className="insp-section">
          <h2>Final theorems</h2>
          <TheoremList items={d.final_theorems} onSelectDecl={onSelectDecl} total={d.live_total} gates={false} />
        </section>
      )}

      {!reading && d.bottlenecks.length > 0 && (
        <section className="insp-section">
          <h2>Chokepoints</h2>
          <p className="guide-note">Every route from the final theorem to the stated share of the live proof runs through each of these.</p>
          <TheoremList items={d.bottlenecks} onSelectDecl={onSelectDecl} total={d.live_total} gates />
        </section>
      )}

      {proof && !reading && <LeanSource proof={proof} onSelectDecl={onSelectDecl} />}

      <section className="insp-section" data-testid="guide-witnesses">
        <h2>See it and hear it</h2>
        {shownVisuals.length > 0 && <WitnessViewer witnesses={shownVisuals} reviews={d.reviews} receipts={d.receipts} notes={notes} />}
        {shownAudio.map((a) => (
          <AudioWitness key={a.id} audio={a}
            spectrogram={spectrograms.find((s) => s.pair_id === a.id) ?? spectrograms.find((s) => s.id === a.pair_id) ?? null} />
        ))}
        {!cinema && d.witnesses.length > 0 && shownVisuals.length + shownAudio.length === 0 && (
          <p className="muted">Nothing drawn or sounded for this chapter has been verified yet. What was rejected is at the foot of this page.</p>
        )}
        {d.witnesses.length === 0 && (
          <p className="muted">
            Nothing has been drawn or sounded for this chapter yet.{" "}
            {d.pipeline?.steps.witness
              ? d.pipeline.steps.witness.failed
                ? `The witness pipeline ran but nothing was verified${d.pipeline.errors[0] ? ` (${d.pipeline.errors[0]})` : ""}.`
                : "The witness pipeline has not finished for this chapter yet."
              : d.planned
                ? `The budget plan schedules ${d.planned.milestones} of its milestones from ${day(d.planned.first_day)} (R1 translation, R2 critique, R3 arbitration), then one R4 consolidation on ${day(d.planned.consolidation_day)}.`
                : "It is outside the current Ember budget plan."}
          </p>
        )}
      </section>

      {cinema ? (
        // the capture layout keeps the line the film was recorded with
        !reading && d.remark_steps.length > 0 && (
          <p className="guide-note">
            Matches the authors' summary PDF by keyword: {d.remark_steps.map((s) => `step ${s.number}, ${s.phrase}`).join("; ")}.
          </p>
        )
      ) : (
        !reading && (d.remark ?? []).length > 0 && (
          <p className="guide-note guide-remark" data-testid="guide-remark">
            In Alpöge's remark:{" "}
            {(d.remark ?? []).map((m) => (
              <RemarkBadge key={m.n} n={m.n} status={m.status} title={`${m.title}: ${m.gist}`} />
            ))}
          </p>
        )
      )}

      {rejectedCount > 0 && (
        // The last thing on the page: what was turned down, kept as the record of what was caught. Each render
        // says who rejected it (the R2 critic, the automatic image checks, a seed demo): this line names no one.
        <section className="insp-section guide-rejected" data-testid="guide-rejected">
          <h2>Rejected renders</h2>
          <p className="guide-note">
            {rejectedCount === 1
              ? "One render of this chapter was rejected. It is kept here with what was caught"
              : `${rejectedCount} renders of this chapter were rejected. They are kept here, each with what was caught`}
            {redrawn > 0 ? `; ${redrawn === rejectedCount ? (redrawn === 1 ? "it was" : "all were") : `${redrawn} ${redrawn === 1 ? "was" : "were"}`} redrawn into a verified figure above` : ""}.
          </p>
          {rejectedVisuals.length > 0 && <WitnessViewer witnesses={rejectedVisuals} reviews={d.reviews} receipts={d.receipts} notes={notes} />}
          {rejectedAudio.map((a) => (
            <AudioWitness key={a.id} audio={a}
              spectrogram={spectrograms.find((s) => s.pair_id === a.id) ?? spectrograms.find((s) => s.id === a.pair_id) ?? null} />
          ))}
        </section>
      )}
    </article>
  );
}

/** The audit view's record of exactly what the proof chapter was written from. */
function LeanSource({ proof, onSelectDecl }: { proof: ProofChapter; onSelectDecl: (id: number) => void }) {
  return (
    <section className="insp-section" data-testid="lean-source">
      <h2>Lean source of the proof chapter</h2>
      <p className="guide-note">
        The proof view was written from exactly these declarations; the labels match its tags. Results from other chapters
        appear as statements only.
      </p>
      <ul className="theorems lean-source">
        {proof.source.map((src) => (
          <li key={src.label}>
            <button type="button" className="theorem-name" onClick={() => onSelectDecl(src.id)}>
              <span className="lean-label">{src.label}</span>
              <span className="code">{src.name}</span>
            </button>
            <span className="theorem-gate">
              {src.kind} · {src.role} · Chapter {src.chapter} · {src.path}:{src.lines[0]}
              {src.truncated ? (src.imported ? " · statement only" : " · proof shortened") : ""}
            </span>
            <pre className="lean">
              <code>{src.text}</code>
            </pre>
          </li>
        ))}
        {proof.mathlib.map((m) => (
          <li key={m.label}>
            <span className="theorem-name">
              <span className="lean-label">{m.label}</span>
              <span className="code">{m.name}</span>
            </span>
            <span className="theorem-gate">
              {m.kind} · Mathlib · {m.path}:{m.line}
            </span>
            <pre className="lean">
              <code>{m.text}</code>
            </pre>
          </li>
        ))}
      </ul>
    </section>
  );
}

function FlowList({ title, items, onChapter, empty }: { title: string; items: ChapterDetail["builds_on"]; onChapter: (slug: string) => void; empty: string }) {
  return (
    <div className="guide-flowlist">
      <h3>{title}</h3>
      {items.length === 0 ? (
        <p className="muted">{empty}</p>
      ) : (
        <ul>
          {items.map((n) => (
            <li key={n.slug}>
              <button type="button" onClick={() => onChapter(n.slug)}>
                <b>{n.chapter}</b> {short(n.title)}
                <span className="guide-net">{n.net.toLocaleString()}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TheoremList({ items, onSelectDecl, total, gates }: { items: ChapterTheorem[]; onSelectDecl: (id: number) => void; total: number; gates: boolean }) {
  return (
    <ul className="theorems">
      {items.map((t) => (
        <li key={t.id}>
          <button type="button" className="theorem-name" onClick={() => onSelectDecl(t.id)}>
            <StatusMark status={t.status} />
            <span className="code">{t.full_name}</span>
          </button>
          {gates && (
            <span className="theorem-gate">
              gates {Math.max(t.dom_mass - 1, 0).toLocaleString()} declarations ({(100 * (t.dom_mass / Math.max(total, 1))).toFixed(1)}% of the live proof)
            </span>
          )}
          <pre className="lean">
            <code>{t.signature}</code>
          </pre>
        </li>
      ))}
    </ul>
  );
}

function Contents({ chapters, onChapter, onReadSummary }: { chapters: ChapterSummary[]; onChapter: (slug: string) => void; onReadSummary?: () => void }) {
  if (!chapters.length) return <p className="muted">The atlas needs the proof cone: run make cone, then make seed.</p>;
  const stubs = chapters.filter((c) => c.source === "seed").length;
  return (
    <div className="guide guide-contents" data-testid="atlas-contents">
      <header className="guide-head">
        <h1>Proof Atlas</h1>
        <p className="guide-path">
          {chapters.length} chapters in the order the proof is built, from the foundations to Main. Select a chapter here or a
          beacon on the strip.
        </p>
        <p className="guide-note">
          The Lean archive is its authors' work. Eddie shows the statements of its declarations and what it measured about them,
          never the proofs themselves.
        </p>
        {onReadSummary && (
          <p>
            <button type="button" className="link" data-testid="read-summary" onClick={onReadSummary}>
              Read the proof in {chapters.length} steps →
            </button>
          </p>
        )}
        {stubs > 0 && (
          <p className="stub-badge">
            {stubs === chapters.length ? `All ${stubs}` : `${stubs} of ${chapters.length}`} chapters are drafts built from structure alone ($0). No
            model has written them yet.
          </p>
        )}
      </header>
      {TIERS.map((tier) => {
        const rows = chapters.filter((c) => c.tier === tier);
        if (!rows.length) return null;
        return (
          <section key={tier} className="insp-section">
            <h2 className={`contents-act tier-${tier}`}>
              <i className="act-chip" />
              {actName(tier, true)}
            </h2>
            <ol className="contents">
              {rows.map((c) => (
                <li key={c.slug}>
                  <button type="button" onClick={() => onChapter(c.slug)}>
                    <b>{c.chapter}</b>
                    <span className="contents-title">{short(c.title)}</span>
                    <span className="contents-count">{c.live.toLocaleString()} live</span>
                    {c.verified_witnesses > 0 && <StatusMark status="verified" />}
                  </button>
                </li>
              ))}
            </ol>
          </section>
        );
      })}
    </div>
  );
}
