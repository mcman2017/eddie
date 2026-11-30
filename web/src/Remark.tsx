import type { Crosswalk } from "./api";
import { MathProse } from "./MathProse";
import { REMARK_SHAPE, shortLeanName as shortName } from "./RemarkBadge";
import { StatusMark } from "./StatusMark";

/** All 20 milestones of the remark, in its own order, each with its status and the chapters that carry it. */
export function RemarkPanel({ cw, slugOf, onChapter, onSelectDecl }: {
  cw: Crosswalk;
  slugOf: (chapter: number) => string | undefined;
  onChapter: (slug: string, tab: "proof" | "human") => void;
  onSelectDecl: (id: number) => void;
}) {
  const src = cw.source;
  return (
    <section className="remark-panel" id="remark-panel" data-testid="remark-panel" aria-label="The remark's milestones">
      <h2>The remark's {cw.milestones.length} milestones, checked against the Lean</h2>
      <p className="guide-note">
        {src ? `${src.author}'s ${src.pages}-page remark (${src.date}) lists ${cw.milestones.length} milestones in the order they were found, not the order of the proof. ` : ""}
        Each one below is our paraphrase. Its status says whether a Lean statement says it, declarations are named for
        it, related machinery carries it, no declaration names it, or it lies outside the proof cone.
        {src ? (
          <>
            {" "}Source:{" "}
            <a href={src.url} target="_blank" rel="noreferrer">remark.pdf</a>.
          </>
        ) : null}
      </p>
      <ol className="remark-list">
        {cw.milestones.map((m) => (
          <li key={m.n} id={`remark-row-${m.n}`} className="remark-row" data-testid="remark-row" data-n={m.n} data-status={m.status}>
            <span className="remark-n" aria-hidden="true">{m.n}</span>
            <div className="remark-main">
              <p className="remark-row-head">
                <strong>{m.title}</strong>
                <span className="remark-status">
                  <StatusMark status={REMARK_SHAPE[m.status]} /> {m.status}
                </span>
              </p>
              <p className="remark-gist">{m.gist}</p>
              {m.tex && (
                <div className="remark-tex">
                  <MathProse text={`$$\n${m.tex}\n$$`} refs={{}} onSelectDecl={onSelectDecl} />
                </div>
              )}
              {m.absent ? (
                <p className="remark-absent">{m.absent}</p>
              ) : (
                <p className="remark-where">
                  {m.chapters.map((c) => {
                    const slug = slugOf(c);
                    return slug ? (
                      <button key={c} type="button" className="chip chip-step" data-testid="remark-chapter" data-chapter={c}
                        onClick={() => onChapter(slug, "human")} title={`Open chapter ${c}`}>
                        Chapter {c}
                      </button>
                    ) : null;
                  })}
                  {m.anchors.slice(0, 3).map((a) => (
                    <button key={a.name} type="button" className="lean-ref" data-testid="remark-anchor" data-decl={a.id}
                      title={`${a.name}: ${a.gloss}`} onClick={() => onSelectDecl(a.id)}>
                      {shortName(a.name)}
                    </button>
                  ))}
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}
