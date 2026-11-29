import katex from "katex";
import "katex/dist/katex.min.css";
import { type ReactNode, useMemo } from "react";
import type { LeanRef } from "./api";

/**
 * A decompiled proof chapter's Markdown: paragraphs, "-" and "1." lists, "###" sub-headings,
 * **bold**, `code`, [[lean:Name]] tags, and LaTeX math rendered by KaTeX.
 *
 * The math rules are exactly those of eddie/decompile/latex.py, which checks every chapter
 * before it is stored (keep the two in step):
 *   - blocks are separated by blank lines; math never spans a blank line;
 *   - a `code` span (a run of backticks, closed by the same run) is opaque;
 *   - \$ outside math is a literal dollar sign;
 *   - $$ … $$ is display math, $ … $ inline math when the opening $ is followed by a non-space and
 *     the closing $ is preceded by a non-space and not followed by an ASCII digit;
 *   - any other $ is shown as text.
 * KaTeX runs with trust off, so a formula can never become a link, a class or a script; its HTML
 * is the only markup this component injects. Everything else is React children.
 */


type SegKind = "text" | "code" | "inline" | "display" | "stray";
interface Seg {
  kind: SegKind;
  text: string;
}

const DIGIT = /[0-9]/;
const SPACE = /\s/;

function displayClose(s: string, start: number): number {
  let j = start;
  for (;;) {
    const k = s.indexOf("$$", j);
    if (k === -1) return -1;
    if (s[k - 1] === "\\" && (k < 2 || s[k - 2] !== "\\")) {
      j = k + 1;
      continue;
    }
    return k;
  }
}

function inlineClose(s: string, start: number): number {
  const n = s.length;
  let j = start;
  while (j < n) {
    const ch = s[j];
    if (ch === "\\") {
      j += 2;
      continue;
    }
    if (ch === "$") {
      const nxt = j + 1 < n ? s[j + 1] : "";
      if (!SPACE.test(s[j - 1]) && !DIGIT.test(nxt)) return j;
    }
    j += 1;
  }
  return -1;
}

export function splitMath(block: string): Seg[] {
  const out: Seg[] = [];
  let buf = "";
  const n = block.length;
  let i = 0;
  const flush = () => {
    if (buf) out.push({ kind: "text", text: buf });
    buf = "";
  };
  while (i < n) {
    const ch = block[i];
    if (ch === "\\" && i + 1 < n && block[i + 1] === "$") {
      buf += "$";
      i += 2;
      continue;
    }
    if (ch === "`") {
      let j = i;
      while (j < n && block[j] === "`") j += 1;
      const run = block.slice(i, j);
      const k = block.indexOf(run, j);
      if (k === -1) {
        buf += run;
        i = j;
        continue;
      }
      flush();
      out.push({ kind: "code", text: block.slice(j, k) });
      i = k + run.length;
      continue;
    }
    if (ch === "$") {
      if (i + 1 < n && block[i + 1] === "$") {
        const close = displayClose(block, i + 2);
        flush();
        if (close === -1) {
          out.push({ kind: "stray", text: "$$" });
          i += 2;
        } else {
          out.push({ kind: "display", text: block.slice(i + 2, close) });
          i = close + 2;
        }
        continue;
      }
      if (i + 1 < n && !SPACE.test(block[i + 1])) {
        const close = inlineClose(block, i + 1);
        if (close !== -1) {
          flush();
          out.push({ kind: "inline", text: block.slice(i + 1, close) });
          i = close + 1;
          continue;
        }
      }
      flush();
      out.push({ kind: "stray", text: "$" });
      i += 1;
      continue;
    }
    buf += ch;
    i += 1;
  }
  flush();
  return out;
}

function tex(text: string, display: boolean): string {
  return katex.renderToString(text, { displayMode: display, throwOnError: false, strict: "ignore", trust: false, output: "htmlAndMathml" });
}

interface Ctx {
  refs: Record<string, LeanRef>;
  onSelectDecl: (id: number) => void;
}

/** Inline content of one block: text with **bold** and [[lean:…]] tags, code, and math. Bold may span math. */
function inline(block: string, ctx: Ctx, keyBase: string): ReactNode[] {
  const nodes: { bold: boolean; node: ReactNode }[] = [];
  let bold = false;
  let k = 0;
  const push = (node: ReactNode) => nodes.push({ bold, node });
  for (const seg of splitMath(block)) {
    if (seg.kind === "inline" || seg.kind === "display") {
      push(
        <span key={`${keyBase}-${k++}`} className={seg.kind === "display" ? "math-display" : "math-inline"}
          dangerouslySetInnerHTML={{ __html: tex(seg.text, seg.kind === "display") }} />,
      );
      continue;
    }
    if (seg.kind === "code") {
      push(<code key={`${keyBase}-${k++}`}>{seg.text}</code>);
      continue;
    }
    for (const part of seg.text.split(/(\*\*|\[\[lean:[^\]\s]+\]\])/)) {
      if (!part) continue;
      if (part === "**") {
        bold = !bold;
        continue;
      }
      const tag = /^\[\[lean:([^\]\s]+)\]\]$/.exec(part);
      if (tag) {
        push(<LeanChip key={`${keyBase}-${k++}`} name={tag[1]} ctx={ctx} />);
        continue;
      }
      push(part);
    }
  }
  const out: ReactNode[] = [];
  let group: ReactNode[] = [];
  let groupBold = false;
  const close = () => {
    if (group.length) out.push(groupBold ? <strong key={`${keyBase}-b${out.length}`}>{group}</strong> : <span key={`${keyBase}-s${out.length}`}>{group}</span>);
    group = [];
  };
  for (const n of nodes) {
    if (n.bold !== groupBold) {
      close();
      groupBold = n.bold;
    }
    group.push(n.node);
  }
  close();
  return out;
}

function LeanChip({ name, ctx }: { name: string; ctx: Ctx }) {
  const ref = ctx.refs[name];
  const shortName = name.split(".").pop() ?? name;
  if (!ref) {
    return (
      <span className="lean-ref lean-ref-unknown" data-testid="lean-ref" title={`${name} (not in this chapter's source)`}>
        {shortName}
      </span>
    );
  }
  if (ref.decl_id == null) {
    return (
      <span className="lean-ref lean-ref-mathlib" data-testid="lean-ref" title={`Mathlib: ${name} [${ref.label}]`}>
        {shortName}
      </span>
    );
  }
  const where = ref.chapter ? `, chapter ${ref.chapter}` : "";
  return (
    <button type="button" className="lean-ref" data-testid="lean-ref" data-decl={ref.decl_id}
      title={`Lean: ${name} [${ref.label}]${where}. Open the declaration`} onClick={() => ctx.onSelectDecl(ref.decl_id as number)}>
      {shortName}
    </button>
  );
}

// "`allChi` [[lean:allChi]]" would show the name twice: the chip alone says it (eddie/decompile/tags.py does the same)
const NAME_THEN_CHIP = /`([^`\n]+)`([ \t]*)\[\[lean:([^\]\s]+)\]\]/g;

function dedupeNames(text: string): string {
  return text.replace(NAME_THEN_CHIP, (whole, code: string, _ws: string, name: string) =>
    code === name || code === name.split(".").pop() ? `[[lean:${name}]]` : whole,
  );
}

const ITEM = /^(?:[-*]|\d+\.)\s+/;
// an indented step inside an item: "    a.  Since …", "  (b) …", "   2. …", "  - …"
const SUB_ITEM = /^[ \t]{2,}([-*]|\d+\.|[a-z]\.|\([a-z]\))[ \t]+/;

/** One list item: its own text, then its indented sub-steps as a nested list (a proof's Case 2, steps a–h). */
function renderItem(item: string, ctx: Ctx, key: string): ReactNode {
  const lines = item.split("\n");
  const first = lines.findIndex((l) => SUB_ITEM.test(l));
  if (first < 0) return inline(item, ctx, key);
  const subs: string[] = [];
  for (const line of lines.slice(first)) {
    if (SUB_ITEM.test(line)) subs.push(line.replace(SUB_ITEM, ""));
    else subs[subs.length - 1] += `\n${line.trim()}`;
  }
  const marker = SUB_ITEM.exec(lines[first])?.[1] ?? "-";
  const kids = subs.map((s, j) => <li key={j}>{inline(s, ctx, `${key}-${j}`)}</li>);
  return (
    <>
      {inline(lines.slice(0, first).join("\n"), ctx, `${key}-h`)}
      {/^[-*]$/.test(marker) ? <ul>{kids}</ul> : <ol type={/^\d/.test(marker) ? "1" : "a"}>{kids}</ol>}
    </>
  );
}

function renderBlock(block: string, i: number | string, ctx: Ctx): ReactNode {
  const lines = block.split("\n");
  const heading = /^#{2,4}\s+(.+)$/.exec(block);
  if (heading && lines.length === 1) return <h3 key={i}>{inline(heading[1], ctx, `h${i}`)}</h3>;
  // a lead line ("**Theorem 2.** … consisting of:") followed by list items, with no blank line between
  const firstItem = lines.findIndex((l) => ITEM.test(l));
  if (firstItem > 0) {
    return (
      <div key={i} className="mp-group">
        {renderBlock(lines.slice(0, firstItem).join("\n"), `${i}a`, ctx)}
        {renderBlock(lines.slice(firstItem).join("\n"), `${i}b`, ctx)}
      </div>
    );
  }
  if (ITEM.test(lines[0])) {
    const ordered = /^\d+\./.test(lines[0]);
    const items: string[] = [];
    for (const line of lines) {
      if (ITEM.test(line)) items.push(line.replace(ITEM, ""));
      else if (items.length) items[items.length - 1] += `\n${line}`;
    }
    const children = items.map((item, j) => <li key={j}>{renderItem(item, ctx, `l${i}-${j}`)}</li>);
    // a list split by blank lines arrives one block per item: "2." must still read 2
    const start = Number(/^(\d+)\./.exec(lines[0])?.[1] ?? "1");
    return ordered ? <ol key={i} start={start === 1 ? undefined : start}>{children}</ol> : <ul key={i}>{children}</ul>;
  }
  const joined = lines.join("\n");
  const hasDisplay = splitMath(joined).some((s) => s.kind === "display");
  return hasDisplay ? (
    <div key={i} className="mp-block">
      {inline(joined, ctx, `p${i}`)}
    </div>
  ) : (
    <p key={i}>{inline(joined, ctx, `p${i}`)}</p>
  );
}

const NO_REFS: Ctx = { refs: {}, onSelectDecl: () => {} };

/** One line with inline math and nothing else (a proof's headline, "… Dirichlet $L$-functions …"). */
export function InlineMath({ text }: { text: string }) {
  return <>{inline(text, NO_REFS, "line")}</>;
}

export function MathProse({ text, refs, onSelectDecl }: { text: string; refs: Record<string, LeanRef>; onSelectDecl: (id: number) => void }) {
  const ctx = useMemo(() => ({ refs, onSelectDecl }), [refs, onSelectDecl]);
  const blocks = useMemo(
    () => dedupeNames(text.replace(/\r\n/g, "\n")).split(/\n(?:[ \t]*\n)+/).map((b) => b.replace(/^\n+|\n+$/g, "")).filter((b) => b.trim()),
    [text],
  );
  return <div className="math-prose">{blocks.map((b, i) => renderBlock(b, i, ctx))}</div>;
}
