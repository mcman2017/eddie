import type { ProofAudit, ProofChapter, RemarkHere, WrittenBy } from "./api";
import { InlineMath, MathProse } from "./MathProse";
import { RemarkStrip } from "./RemarkBadge";
import { Verdict } from "./SummaryView";
import { money } from "./TopBar";

const TAG = /\[\[lean:([^\]\s]+)\]\]/g;

/** An R3 note: its inline math rendered (about one note in six writes some), plain text otherwise. */
export function NoteText({ text }: { text: string }) {
  return text.includes("$") ? <InlineMath text={text} /> : <>{text}</>;
}
const ITEM = /^(\d+)\.\s/;

interface Row {
  kind: "step" | "block";
  n: number | null;
  md: string;
  names: string[];
}

/** The step-by-step section, cut into rows: each numbered step (with its sub-steps), and each other block. */
export function proofRows(md: string): Row[] {
  const rows: Row[] = [];
  for (const block of md.split(/\n{2,}/).map((b) => b.trim()).filter(Boolean)) {
    const lines = block.split("\n");
    if (!ITEM.test(lines[0])) {
      rows.push({ kind: "block", n: null, md: block, names: names(block) });
      continue;
    }
    let cur: string[] = [];
    let n: number | null = null;
    const flush = () => {
      if (cur.length) {
        const text = cur.join("\n");
        rows.push({ kind: "step", n, md: text, names: names(text) });
      }
    };
    for (const line of lines) {
      const m = ITEM.exec(line);
      if (m) {
        flush();
        cur = [line];
        n = Number(m[1]);
      } else cur.push(line);
    }
    flush();
  }
  return rows;
}

function names(md: string): string[] {
  return [...new Set([...md.matchAll(TAG)].map((m) => m[1]))];
}

export function WrittenLine({ by, what }: { by: WrittenBy | null; what: string }) {
  if (!by) return null;
  const r = by.receipt;
  const who =
    by.source === "ember" ? `${what} by Ember` : by.source === "gemma4" ? `${what} by ${by.model ?? "gemma4"} · $0 local draft, not Ember` : `${what}: mock rehearsal text`;
  return (
    <p className="receipt-line" data-testid="written-by">
      {who}
      {by.source === "ember" && r ? ` · ${money(r.cost_usd)} · ${(r.input_tokens ?? 0).toLocaleString()} in / ${(r.output_tokens ?? 0).toLocaleString()} out` : ""}
      {by.source === "ember" && by.response_id ? <span className="receipt-id"> · {by.response_id}</span> : null}
    </p>
  );
}

function notesFor(audit: ProofAudit | null, name: string): ProofAudit["items"] {
  return audit ? audit.items.filter((i) => i.ref === `lean:${name}`) : [];
}

/**
 * The human proof (#guide=human): the chapter's step-by-step proof, one row per step, each beside the
 * Lean statements its tags cite (statements only), with R3's note on each; then R3's verdict on this
 * exact version and, where the chapter's Lean is about zeta or L-functions, a worked example whose
 * numbers were checked against values Eddie computed.
 */
export function HumanProof({ proof, onSelectDecl, remark }: {
  proof: ProofChapter;
  onSelectDecl: (id: number) => void;
  /** the remark's milestones this chapter's Lean carries; the strip is left out entirely when there are none */
  remark?: RemarkHere[];
}) {
  const main = proof.sections.find((s) => /step-by-step/i.test(s.title)) ?? proof.sections[proof.sections.length - 1];
  const rows = main ? proofRows(main.md) : [];
  const audit = proof.audit;
  const stepNotes = (n: number | null) => (audit && n != null ? audit.items.filter((i) => i.ref === `step:${n}`) : []);
  return (
    <div className="human" data-testid="human-proof">
      <RemarkStrip remark={remark} onSelectDecl={onSelectDecl} />
      <p className="guide-note">
        The proof as a human reads it, step by step. Beside each step: the Lean statements it cites, and what R3 found when it
        checked them against the Lean.
      </p>
      <ol className="human-rows">
        {rows.map((row, i) => (
          <li key={i} className={`human-row human-${row.kind}`} data-testid="human-row">
            <div className="human-step">
              <MathProse text={row.md} refs={proof.refs} onSelectDecl={onSelectDecl} />
              {stepNotes(row.n).map((note, k) => (
                <p key={k} className={`human-note verdict-${note.verdict}`}>
                  <Verdict verdict={note.verdict} /> <NoteText text={note.note} />
                </p>
              ))}
            </div>
            <div className="human-lean">
              {row.names.map((name) => {
                const ref = proof.refs[name];
                return (
                  <div key={name} className="human-cite" data-testid="human-cite">
                    {ref?.decl_id != null ? (
                      <button type="button" className="theorem-name" onClick={() => ref.decl_id != null && onSelectDecl(ref.decl_id)}>
                        <span className="lean-label">{ref.label}</span>
                        <span className="code">{name}</span>
                      </button>
                    ) : (
                      <span className="theorem-name">
                        <span className="lean-label">{ref?.label ?? "Mathlib"}</span>
                        <span className="code">{name}</span>
                      </span>
                    )}
                    {proof.statements[name] && (
                      <pre className="lean">
                        <code>{proof.statements[name]}</code>
                      </pre>
                    )}
                    {notesFor(audit, name).map((note, k) => (
                      <p key={k} className={`human-note verdict-${note.verdict}`}>
                        <Verdict verdict={note.verdict} /> <NoteText text={note.note} />
                      </p>
                    ))}
                  </div>
                );
              })}
            </div>
          </li>
        ))}
      </ol>

      <section className="insp-section human-audit" data-testid="human-audit">
        <h2>R3's rigor audit</h2>
        {audit && audit.verdict ? (
          <>
            <p className={`audit-verdict verdict-${audit.verdict}`}>
              <Verdict verdict={audit.verdict} />
              <span className="muted"> · version {audit.chapter_version}{audit.round === 2 ? ", after one fix round" : ""}</span>
            </p>
            <WrittenLine by={audit.written_by} what="Audited" />
            <ul className="audit-items">
              {audit.items.map((item, k) => (
                <li key={k}>
                  <Verdict verdict={item.verdict} />{" "}
                  <span className="code">{item.ref.startsWith("lean:") ? item.ref.slice(5) : `step ${item.ref.slice(5)}`}</span>: <NoteText text={item.note} />
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="muted">R3 has not audited this version of the chapter yet.</p>
        )}
      </section>

      {proof.example && (
        <section className="insp-section human-example" data-testid="worked-example">
          <h2>Worked example{proof.example.title ? `: ${proof.example.title}` : ""}</h2>
          <p className="guide-note">An illustration, not part of the formal proof. Every number in it was checked against values Eddie computed with mpmath.</p>
          <MathProse text={proof.example.md} refs={proof.refs} onSelectDecl={onSelectDecl} />
          <WrittenLine by={proof.example.written_by} what="Written" />
        </section>
      )}
    </div>
  );
}
