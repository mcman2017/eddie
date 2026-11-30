import type { RemarkHere, RemarkStatus } from "./api";
import { StatusMark } from "./StatusMark";
import type { Status } from "./theme";

/**
 * The author's 4-page remark (alpo.ge/remark.pdf), crossed with the Lean: its 20 numbered milestones, each in our
 * paraphrase, with how closely the archive carries it. The status is a shape with a word, never a hue: a check badge
 * (a Lean statement says it), a solid dot (declarations are named for it), an open ring (related machinery) and a
 * dashed ring (no declaration names it, or it lies outside the proof cone).
 */
export const REMARK_SHAPE: Record<RemarkStatus, Status> = {
  exact: "verified",
  named: "triaged",
  related: "live",
  "not named": "dead",
  "outside the cone": "dead",
};

export function RemarkBadge({ n, status, title, onClick }: { n: number; status: RemarkStatus; title?: string; onClick?: () => void }) {
  const body = (
    <>
      <StatusMark status={REMARK_SHAPE[status]} />
      Note #{n} · {status}
    </>
  );
  return onClick ? (
    <button type="button" className="chip remark-badge" data-testid="remark-badge" data-n={n} data-status={status}
      title={title} onClick={onClick}>
      {body}
    </button>
  ) : (
    <span className="chip remark-badge" data-testid="remark-badge" data-n={n} data-status={status} title={title}>
      {body}
    </span>
  );
}

function shortName(name: string): string {
  return name.split(".").slice(-1)[0];
}

/** The milestones a chapter's Lean carries, with their anchors; nothing at all (no box, no heading) when none. */
export function RemarkStrip({ remark, onSelectDecl }: { remark?: RemarkHere[]; onSelectDecl: (id: number) => void }) {
  if (!remark || remark.length === 0) return null;
  return (
    <section className="remark-strip" data-testid="remark-strip" aria-label="Where this sits in Alpöge's remark">
      <h3>Where this sits in Alpöge's remark</h3>
      <ul>
        {remark.map((m) => (
          <li key={m.n} data-testid="remark-strip-item" data-n={m.n}>
            <div className="remark-strip-head">
              <RemarkBadge n={m.n} status={m.status} title={m.gist} />
              <strong>{m.title}</strong>
            </div>
            <p className="remark-gist">{m.gist}</p>
            {m.anchors.length > 0 && (
              <p className="remark-anchors">
                In this chapter's Lean:{" "}
                {m.anchors.map((a, i) => (
                  <span key={a.name}>
                    {i > 0 ? ", " : ""}
                    <button type="button" className="lean-ref" data-testid="remark-anchor" data-decl={a.id} title={`${a.name}: ${a.gloss}`}
                      onClick={() => onSelectDecl(a.id)}>
                      {shortName(a.name)}
                    </button>
                    <span className="muted"> ({a.status})</span>
                  </span>
                ))}
              </p>
            )}
          </li>
        ))}
      </ul>
      <p className="guide-note">
        The milestones are our paraphrase of the author's remark. Each status says how closely this chapter's Lean
        matches it, checked against declarations the final theorems use.
      </p>
    </section>
  );
}

export function shortLeanName(name: string): string {
  return shortName(name);
}
