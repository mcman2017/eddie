"""The mathematical source of one chapter: exact Lean text, picked from the cone ($0).

What goes in, in priority order (each with its full text, bodies capped per profile):

1. a small chapter (the summit) whole: its final theorems, the statements they prove, the kernel;
2. the chapter's interface: declarations that the proof's key theorems in *other* chapters use
   directly (every live declaration of the summit, plus each chapter's top chokepoints);
3. its chokepoints (dominator mass, never `score`, which favours opaque names);
4. one level of what those use: definitions in full (they explain synthetic names), lemmas from
   the same chapter, and results imported from other chapters (statements only, cited by chapter);
5. the Mathlib declarations the text names, from a pinned local copy (see `mathlib.py`).

Graph statistics never enter the writer's text: the context section carries chapter numbers,
titles and an order of importance, no counts, shares or dominator sizes. The numbers stay in the
UI's audit view, which reads them from the cone as before.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from eddie.planner.chapters import ACT, bottlenecks, chapter_facts, short_title

DEF_KINDS = frozenset({"def", "abbrev", "structure", "class", "inductive", "instance", "opaque", "axiom"})
LEMMA_KINDS = frozenset({"theorem", "lemma"})
SMALL_CHAPTER = 40  # live declarations: below this a chapter goes in whole
SOURCE_HEADERS = 640  # render_source's fixed headers and per-section lines, counted against the budget
MATHLIB_PER_GROUP = 10  # so the first theorem's library names cannot crowd out the next theorem's
KEY_CHOKEPOINTS = 10  # per chapter, as consumers when finding another chapter's interface
MAINLINE_SLUG = "main-line"  # the book's main line, built from data/index/landscape/mainline.json (chapter 0)
MAINLINE_BRANCH_ORDER = ("ceiling", "lifts", "junction", "summit")  # the reading order: inputs first, the summit last
REMARK_HEADER = ("THE AUTHOR'S REMARK (orientation only. A 4-page note by the archive's author, paraphrased; it is not part "
                 "of the source. Each milestone below is one of the note's 20 numbered steps, with how closely this Lean "
                 "matches it: exact = a statement here says it; named = declarations here are named for it; related = "
                 "related machinery, not the note's own device. Cite only names of this source, and add nothing to a "
                 "statement because of the note)")
REMARK_ROLE = "the remark's milestone"  # the role of an anchor `with_remark` adds (never the chapter's own choice)
REMARK_ANCHORS_MAX = 10  # anchors added to one bundle, at most (the crosswalk already keeps the strongest)
REMARK_BYTES_MAX = 12_000  # their rendered size, at most; they may go past the profile's budget by this much
JOINT_ROLE = "a joint of the argument"  # the role of a declaration `with_joints` adds (book v4)
JOINT_BYTES_MAX = 14_000  # their rendered size in one bundle, at most
JOINT_FULL_CHARS = 700  # a joint this short is given whole (its proof shows how it is applied); longer: its statement
MAINLINE_DEFS = ("UpperTheory.EveryCharacter", "Formalism.Sz", "Formalism.HC.Level.Gm", "Formalism.HC.Level.FormB",
                 "Formalism.HC.Level.FormBAt", "Formalism.HC.HasWindows", "Formalism.HC.PChar.ZeroFreeAbove",
                 "Formalism.HC.ZeroFreeAll", "GlobalTheory.EX.HostExW")  # what a reader of the line must have in full


@dataclass(frozen=True)
class Profile:
    name: str
    budget_bytes: int  # UTF-8 bytes of the rendered source: what the governor's upper-bound estimate counts
    body_cap: int
    interface: int
    chokepoints: int
    defs_per_decl: int
    lemmas_per_decl: int
    imported_cap: int
    mathlib_max: int


PROFILES = {
    # gemma4-prod on the gateway: 32,768 tokens of context, 8,192 of them for the answer, and about
    # 6k for the instructions and the style bank: the source gets what is left (Lean is ~3 bytes a token)
    "local": Profile("local", budget_bytes=42_000, body_cap=2_400, interface=6, chokepoints=4, defs_per_decl=6,
                     lemmas_per_decl=3, imported_cap=900, mathlib_max=20),
    # Ember: room for longer bodies and more lemmas. Instructions, the style bank and a refine pass's
    # chapter add about 40 KB, so every request stays well under the governor's 190,000-token refusal.
    "ember": Profile("ember", budget_bytes=120_000, body_cap=6_000, interface=10, chokepoints=8, defs_per_decl=8,
                     lemmas_per_decl=5, imported_cap=1_600, mathlib_max=32),
}


@dataclass
class SourceDecl:
    label: str
    id: int
    name: str
    kind: str
    module: str
    path: str
    lines: tuple[int, int]
    chapter: int
    chapter_title: str
    role: str
    imported: bool
    text: str
    truncated: bool
    context: str | None


@dataclass
class MathlibDecl:
    label: str
    name: str
    kind: str
    path: str
    line: int
    doc: str | None
    text: str


@dataclass
class Bundle:
    slug: str
    chapter: int
    chapters: int
    title: str
    tier_label: str
    act: str
    profile: str
    budget_bytes: int
    decls: list[SourceDecl]
    mathlib: list[MathlibDecl]
    mathlib_rev: str | None
    mathlib_missing: list[str]
    builds_on: list[dict[str, Any]]
    feeds: list[dict[str, Any]]
    key_order: list[str]
    notes: list[str] = field(default_factory=list)
    # book v3: the milestones of the author's remark this chapter's Lean carries (remark_crosswalk.chapter_entry,
    # without statements: the anchors themselves are in `decls`). None everywhere else, and then left out of the
    # JSON, so every earlier bundle keeps its sha.
    remark: dict[str, Any] | None = None

    @property
    def own(self) -> list[SourceDecl]:
        return [d for d in self.decls if not d.imported]

    @property
    def imported(self) -> list[SourceDecl]:
        return [d for d in self.decls if d.imported]

    @property
    def names(self) -> set[str]:
        """Every name a chapter may cite with [[lean:…]]."""
        return {d.name for d in self.decls} | {m.name for m in self.mathlib}

    def by_name(self) -> dict[str, SourceDecl | MathlibDecl]:
        return {**{m.name: m for m in self.mathlib}, **{d.name: d for d in self.decls}}

    @property
    def chars(self) -> int:
        return sum(len(d.text) for d in self.decls) + sum(len(m.text) + len(m.doc or "") for m in self.mathlib)

    @property
    def bytes(self) -> int:
        """UTF-8 size of the rendered source, the part the budget governs."""
        return len(self.render_source().encode("utf-8"))

    def to_json(self) -> dict[str, Any]:
        out = asdict(self)
        for d in out["decls"]:
            d["lines"] = list(d["lines"])
        if out.get("remark") is None:
            out.pop("remark", None)
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Bundle:
        return cls(**{**data, "decls": [SourceDecl(**{**d, "lines": tuple(d["lines"])}) for d in data["decls"]],
                      "mathlib": [MathlibDecl(**m) for m in data["mathlib"]]})

    @property
    def sha256(self) -> str:
        data = json.dumps(self.to_json(), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        return hashlib.sha256(data).hexdigest()

    # --- the text the model reads ---------------------------------------------------------------

    def render_source(self) -> str:
        if self.slug == MAINLINE_SLUG:
            lines = ["MATHEMATICAL SOURCE (Lean 4). This is the only ground truth for the main line."]
            if self.own:
                lines += ["", "The results on the main line, in reading order (each names the chapter that proves it):"]
                lines += [_render_decl(d) for d in self.own]
            if self.imported:
                lines += ["", "On the paths between them, and the definitions they use (cite each by its chapter):"]
                lines += [_render_decl(d) for d in self.imported]
        else:
            lines = ["MATHEMATICAL SOURCE (Lean 4). This is the only ground truth for the chapter."]
            if self.own:
                lines += ["", f"Declarations of this chapter (Chapter {self.chapter}):"]
                lines += [_render_decl(d) for d in self.own]
            if self.imported:
                lines += ["", "Results imported from other chapters (cite them by chapter; their proofs are not part of "
                              "this chapter):"]
                lines += [_render_decl(d) for d in self.imported]
        if self.mathlib:
            rev = f" at revision {self.mathlib_rev[:12]}" if self.mathlib_rev else ""
            lines += ["", f"Mathlib declarations named above (the standard library{rev}; statements, not proofs):"]
            lines += [_render_mathlib(m) for m in self.mathlib]
        if self.mathlib_missing:
            lines += ["", "Mathlib names whose text is not included (say they come from Mathlib; state no more about "
                          "them than the code above shows): " + ", ".join(self.mathlib_missing)]
        return "\n".join(lines)

    def render_context(self) -> str:
        if self.slug == MAINLINE_SLUG:
            on = ", ".join(str(n["chapter"]) for n in self.builds_on)
            return "\n".join([
                "MAIN LINE CONTEXT (orientation only: never quote counts, percentages or other graph statistics)",
                f"- This is not one chapter: it is the book's main line, the chain of results that carries the proof to the "
                f"Riemann hypothesis. It runs through Chapters {on} of {self.chapters}.",
                "- Two branches meet in Chapter 2. The ceiling: a one-sided bound on a smoothed von Mangoldt sum, proved "
                "from the data of a chain of theta lifts whose length is about the square root of the sum's length, and "
                "Landau's step from such a bound on windows to the absence of zeros. The theta lifts: each step of the "
                "chain is positive. From where they meet, the line runs to EveryCharacter and the Riemann hypothesis.",
                "- The results in reading order: " + ", ".join(self.key_order) + ".",
                "- You may cite exactly these names with [[lean:…]]: " + ", ".join(sorted(self.names)) + "."])
        lines = ["CHAPTER CONTEXT (orientation only: never quote counts, percentages or other graph statistics)",
                 f"- This is Chapter {self.chapter} of {self.chapters}: {short_title(self.title)} "
                 f"({self.act}, {self.tier_label}). Full title: {self.title}."]
        if self.builds_on:
            lines.append("- It builds on: " + "; ".join(f"Chapter {n['chapter']} ({short_title(n['title'])})"
                                                      for n in self.builds_on) + ".")
        if self.feeds:
            lines.append("- It feeds: " + "; ".join(f"Chapter {n['chapter']} ({short_title(n['title'])})"
                                                   for n in self.feeds) + ".")
        else:
            lines.append("- Nothing builds on it: it is where the proof ends." if self.chapter == self.chapters
                         else "- No later chapter builds on it directly.")
        if self.key_order:
            lines.append("- Its declarations in order of structural importance (most important first): "
                         + ", ".join(self.key_order) + ".")
        lines.append("- You may cite exactly these names with [[lean:…]]: " + ", ".join(sorted(self.names)) + ".")
        return "\n".join(lines)

    def render_remark(self) -> str:
        """Book v3: the remark's milestones this Lean carries, with how closely it matches each, and the cautions."""
        if self.remark is None:
            return ""
        lines = [REMARK_HEADER]
        ms = self.remark.get("milestones") or []
        if ms:
            by_n: dict[int, list[dict[str, Any]]] = {}
            for a in self.remark.get("anchors") or []:
                by_n.setdefault(a["n"], []).append(a)
            for m in ms:
                lines.append(f"- Milestone {m['n']} ({m['status']}): {m['title']}. The remark says: {m['gist']}")
                for a in by_n.get(m["n"], []):
                    lines.append(f"  - {a['status']}: [[lean:{a['name']}]] ({a['gloss']})")
        else:
            lines.append("- This part of the book carries none of the remark's milestones: do not mention the remark.")
        for c in self.remark.get("cautions") or []:
            lines.append(f"- Caution: {c}")
        if self.remark.get("idea"):
            lines.append(f"- The remark's central idea, paraphrased (motivation only, never a claim about the Lean): "
                         f"{self.remark['idea']}")
        return "\n".join(lines)

    def render(self) -> str:
        remark = self.render_remark()
        return f"{self.render_source()}\n\n{self.render_context()}" + (f"\n\n{remark}" if remark else "")


def _render_decl(d: SourceDecl) -> str:
    where = f"{d.path}:{d.lines[0]}" + (f"-{d.lines[1]}" if d.lines[1] != d.lines[0] else "")
    origin = f"Chapter {d.chapter} ({short_title(d.chapter_title)})"
    head = f"[{d.label}] {d.kind} {d.name}  ({d.role}; {origin}; {where})"
    ctx = f"-- in scope: {d.context}\n" if d.context else ""
    return f"{head}\n```lean\n{ctx}{d.text}\n```"


def _render_mathlib(m: MathlibDecl) -> str:
    doc = f"/-- {m.doc.strip()} -/\n" if m.doc else ""
    return f"[{m.label}] {m.kind} {m.name}  (Mathlib; {m.path}:{m.line})\n```lean\n{doc}{m.text}\n```"


# --- reading the source ---------------------------------------------------------------------------


class SourceReader:
    """Exact declaration text from the extracted archive, by byte offsets recorded in the index."""

    def __init__(self, con: sqlite3.Connection) -> None:
        self.con = con
        row = con.execute("SELECT value FROM idx.index_meta WHERE key = 'source_root'").fetchone()
        self.root = Path(row[0]) if row else None

    def row(self, decl_id: int) -> sqlite3.Row | None:
        return self.con.execute(
            "SELECT d.id, d.full_name, d.kind, d.signature, d.context, d.start_byte, d.sig_end_byte, d.end_byte, "
            "d.start_line, d.end_line, m.name AS module, m.path FROM idx.decls d JOIN idx.modules m ON m.id = d.module_id "
            "WHERE d.id = ?", (decl_id,)).fetchone()

    def text(self, row: sqlite3.Row, *, cap: int, statement_only: bool = False) -> tuple[str, bool]:
        """The declaration as written; past `cap` characters of proof it is cut with a marker."""
        raw = None
        if self.root is not None:
            try:
                with open(self.root / row["path"], "rb") as fh:
                    fh.seek(row["start_byte"])
                    raw = fh.read(row["end_byte"] - row["start_byte"]).decode("utf-8", "replace")
            except OSError:
                raw = None
        if raw is None:  # no extracted archive here (a test, or the pod): the normalized signature
            return (row["signature"] or row["full_name"]), True
        sig_len = len(raw.encode("utf-8")[: row["sig_end_byte"] - row["start_byte"]].decode("utf-8", "ignore"))
        head, body = raw[:sig_len], raw[sig_len:]
        if statement_only:
            return head.rstrip() + (" := …" if body.strip() else ""), bool(body.strip())
        if len(body) <= cap:
            return raw.rstrip(), False
        cut = body[:cap]
        nl = cut.rfind("\n")
        if nl > cap // 2:
            cut = cut[:nl]
        return f"{head}{cut.rstrip()}\n  -- … (proof cut here: {len(body) - len(cut):,} more characters)", True


# --- choosing what goes in -------------------------------------------------------------------------


def key_consumers(con: sqlite3.Connection, main_pillar: int) -> dict[int, tuple[int, int]]:
    """decl id -> (pillar, dom_mass) for the proof's key theorems: the summit and each chapter's
    top chokepoints. Another chapter's interface is what these use directly."""
    out: dict[int, tuple[int, int]] = {}
    for r in con.execute("SELECT decl_id, pillar_id, dom_mass FROM decl_metrics WHERE pillar_id = ? AND live = 1",
                         (main_pillar,)):
        out[r[0]] = (r[1], r[2])
    for (pid,) in con.execute("SELECT id FROM pillars").fetchall():
        for r in con.execute(
            "SELECT m.decl_id, m.pillar_id, m.dom_mass FROM decl_metrics m JOIN idx.decls d ON d.id = m.decl_id "
            "WHERE m.pillar_id = ? AND m.live = 1 AND m.is_root = 0 AND m.dom_mass > 1 AND d.kind IN ('theorem', 'lemma') "
            "ORDER BY m.dom_mass DESC LIMIT ?", (pid, KEY_CHOKEPOINTS)):
            out[r[0]] = (r[1], r[2])
    return out


def interface(con: sqlite3.Connection, pillar: int, consumers: dict[int, tuple[int, int]], main_pillar: int,
              limit: int) -> list[tuple[int, str]]:
    """This chapter's declarations that key theorems elsewhere use directly, most important first."""
    srcs = [d for d, (p, _) in consumers.items() if p != pillar]
    if not srcs:
        return []
    best: dict[int, tuple[int, int, str]] = {}
    for i in range(0, len(srcs), 500):
        chunk = srcs[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for dst, src in con.execute(
            f"SELECT e.dst, e.src FROM edges e JOIN decl_metrics m ON m.decl_id = e.dst "
            f"WHERE e.src IN ({marks}) AND e.weak = 0 AND m.pillar_id = ? AND m.live = 1", (*chunk, pillar)):
            p, mass = consumers[src]
            rank = (1 if p == main_pillar else 0, mass)
            name = con.execute("SELECT full_name FROM idx.decls WHERE id = ?", (src,)).fetchone()[0]
            if dst not in best or rank > best[dst][:2]:
                best[dst] = (*rank, name)
    order = sorted(best.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
    return [(dst, name) for dst, (_, _, name) in order[:limit]]


def _deps(con: sqlite3.Connection, decl_id: int) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT e.dst AS id, d.kind, d.full_name, m.pillar_id, COALESCE(m.dom_mass, 0) AS dom_mass, COALESCE(m.live, 0) AS live "
        "FROM edges e JOIN idx.decls d ON d.id = e.dst LEFT JOIN decl_metrics m ON m.decl_id = e.dst "
        "WHERE e.src = ? AND e.weak = 0 AND d.full_name IS NOT NULL ORDER BY m.dom_mass DESC, e.dst", (decl_id,)).fetchall()


IDENT = re.compile(r"(?<![\w.'])([A-Za-zα-ωΑ-Ωℝℂℕℤℚ_][\w'ℝℂℕℤℚ₀-₉]*(?:\.[A-Za-zα-ωΑ-Ω_][\w'₀-₉]*)*)")


def identifiers(text: str) -> list[str]:
    return list(dict.fromkeys(IDENT.findall(text)))


def build_bundle(con: sqlite3.Connection, slug: str, *, profile: str = "local", mathlib: Any = None,
                 facts: list[dict[str, Any]] | None = None,
                 consumers: dict[int, tuple[int, int]] | None = None) -> Bundle:
    """`con` is the cone database with the index attached as `idx` (see `pipeline.select.open_cone`)."""
    prof = PROFILES[profile]
    facts = facts if facts is not None else chapter_facts(con)
    by_slug = {f["slug"]: f for f in facts}
    if slug not in by_slug:
        raise KeyError(f"no chapter {slug!r}")
    f = by_slug[slug]
    by_pillar = {x["pillar_id"]: x for x in facts}
    main = next(x for x in facts if x["chapter"] == x["chapters"])
    pid = f["pillar_id"]
    live_total = f["live_total"]
    reader = SourceReader(con)
    picks: dict[int, str] = {}  # decl id -> role, in priority order
    notes: list[str] = []

    def pick(decl_id: int | None, role: str) -> None:
        if decl_id is not None and decl_id not in picks:
            picks[decl_id] = role

    own_live = con.execute("SELECT COUNT(*) FROM decl_metrics WHERE pillar_id = ? AND live = 1", (pid,)).fetchone()[0]
    if own_live <= SMALL_CHAPTER:
        rows = con.execute(
            "SELECT m.decl_id, m.is_root, d.kind, m.dom_mass FROM decl_metrics m JOIN idx.decls d ON d.id = m.decl_id "
            "WHERE m.pillar_id = ? AND m.live = 1 AND d.full_name IS NOT NULL ORDER BY d.id", (pid,)).fetchall()
        for r in rows:
            if r["is_root"]:
                pick(r["decl_id"], "final theorem")
        for r in rows:
            if r["kind"] in DEF_KINDS:
                pick(r["decl_id"], "statement" if pid == main["pillar_id"] else "definition")
        for r in sorted(rows, key=lambda r: -r["dom_mass"]):
            pick(r["decl_id"], "kernel" if pid == main["pillar_id"] else "lemma")
    else:
        consumers = consumers if consumers is not None else key_consumers(con, main["pillar_id"])
        for decl_id, user in interface(con, pid, consumers, main["pillar_id"], prof.interface):
            pick(decl_id, f"used by {user}")
        for b in bottlenecks(con, pid, live_total, prof.chokepoints):
            pick(b["id"], "chokepoint")
        if not picks:
            pick(f["head"]["id"], "chapter head")

    # Each pick is followed by what it uses: definitions (in full; they explain synthetic names), lemmas of
    # the same chapter, results imported from other chapters (statements only), and the Mathlib entries its
    # text names. Groups are added in the picks' order, so the budget cuts the least important group, never
    # the definitions an important theorem needs.
    primary = list(picks.items())
    primary_ids = {p for p, _ in primary}
    seen: set[int] = set()
    groups: list[list[tuple[int, str, bool]]] = []  # (decl id, role, imported)
    for decl_id, role in primary:
        if decl_id in seen:
            continue
        seen.add(decl_id)
        group = [(decl_id, role, False)]
        defs = lemmas = results = 0
        for d in _deps(con, decl_id):
            if d["id"] in seen or d["id"] in primary_ids:
                continue
            same = d["pillar_id"] == pid
            if d["kind"] in DEF_KINDS and defs < prof.defs_per_decl:
                defs += 1
                group.append((d["id"], "definition", not same))
                seen.add(d["id"])
            elif d["kind"] in LEMMA_KINDS and d["live"]:
                if same and lemmas < prof.lemmas_per_decl:
                    lemmas += 1
                    group.append((d["id"], "lemma", False))
                    seen.add(d["id"])
                elif not same and results < prof.lemmas_per_decl:
                    results += 1
                    group.append((d["id"], "result", True))
                    seen.add(d["id"])
        groups.append(group)

    decls: list[SourceDecl] = []
    mathlib_decls: list[MathlibDecl] = []
    used = SOURCE_HEADERS  # UTF-8 bytes rendered so far, starting with the section headers render_source adds
    skipped = 0

    def add(decl_id: int, role: str, *, is_imported: bool) -> SourceDecl | None:
        nonlocal used, skipped
        row = reader.row(decl_id)
        if row is None or not row["full_name"]:
            return None
        m = con.execute("SELECT pillar_id FROM decl_metrics WHERE decl_id = ?", (decl_id,)).fetchone()
        owner = by_pillar.get(m[0]) if m else None
        statement_only = is_imported and row["kind"] not in DEF_KINDS
        cap = prof.imported_cap if is_imported else prof.body_cap
        text, cut = reader.text(row, cap=cap, statement_only=statement_only)
        if is_imported and row["kind"] in DEF_KINDS and len(text) > prof.imported_cap:
            text, cut = reader.text(row, cap=0, statement_only=True)
        entry = SourceDecl(
            label=f"L{len(decls) + 1}", id=decl_id, name=row["full_name"], kind=row["kind"], module=row["module"],
            path=row["path"], lines=(row["start_line"], row["end_line"]),
            chapter=owner["chapter"] if owner else 0, chapter_title=owner["title"] if owner else "outside the proof cone",
            role=role if not is_imported else ("definition, imported" if role == "definition" else "imported result"),
            imported=is_imported, text=text, truncated=cut, context=row["context"])
        cost = len(_render_decl(entry).encode("utf-8")) + 1
        if used + cost > prof.budget_bytes:
            skipped += 1
            return None
        used += cost
        decls.append(entry)
        return entry

    def add_mathlib(added: list[SourceDecl]) -> None:
        nonlocal used
        own_names = {d.name for d in decls}
        have = {m.name for m in mathlib_decls}
        wanted: list[str] = []
        for d in added:  # statements first: they are what a reader must understand
            for ident in identifiers(d.text.split(":=")[0]) + identifiers(d.text):
                if ident not in own_names and ident not in wanted:
                    wanted.append(ident)
        opens = _opens(decls)
        taken = 0
        for ident in wanted:
            if len(mathlib_decls) >= prof.mathlib_max or taken >= MATHLIB_PER_GROUP:
                return
            hit = mathlib.lookup(ident, opens=opens)
            if hit is None or hit["name"] in have:
                continue
            entry = MathlibDecl(label=f"M{len(mathlib_decls) + 1}", name=hit["name"], kind=hit["kind"], path=hit["path"],
                                line=hit["line"], doc=hit.get("doc"), text=hit["text"])
            cost = len(_render_mathlib(entry).encode("utf-8")) + 1
            if used + cost > prof.budget_bytes:
                continue
            used += cost
            taken += 1
            have.add(entry.name)
            mathlib_decls.append(entry)

    for group in groups:
        added = [e for e in (add(i, role, is_imported=imp) for i, role, imp in group) if e is not None]
        if mathlib is not None and added:
            add_mathlib(added)
    if skipped:
        notes.append(f"{skipped} declarations left out to stay within {prof.budget_bytes:,} bytes")
    # the rendered source lists this chapter's declarations, then the imported ones: keep labels in that order
    decls.sort(key=lambda d: d.imported)
    for i, d in enumerate(decls, start=1):
        d.label = f"L{i}"
    rev = mathlib.rev if mathlib is not None else None
    missing = [] if mathlib is not None else sorted(_likely_mathlib(decls))
    own_order = [d.name for d in sorted((d for d in decls if not d.imported),
                                        key=lambda d: -_mass(con, d.id))][:12]
    return Bundle(
        slug=slug, chapter=f["chapter"], chapters=f["chapters"], title=f["title"], tier_label=f["tier_label"],
        act=ACT.get(f["tier"], ""), profile=profile, budget_bytes=prof.budget_bytes, decls=decls, mathlib=mathlib_decls,
        mathlib_rev=rev, mathlib_missing=missing,
        builds_on=[{"chapter": n["chapter"], "title": n["title"], "slug": n["slug"]} for n in f["builds_on"]],
        feeds=[{"chapter": n["chapter"], "title": n["title"], "slug": n["slug"]} for n in f["feeds"]],
        key_order=own_order, notes=notes)


def _mass(con: sqlite3.Connection, decl_id: int) -> int:
    row = con.execute("SELECT dom_mass FROM decl_metrics WHERE decl_id = ?", (decl_id,)).fetchone()
    return int(row[0]) if row else 0


def _opens(decls: list[SourceDecl]) -> list[str]:
    out: list[str] = []
    for d in decls:
        for m in re.finditer(r"\bopen\s+([^;]+)", d.context or ""):
            for ns in m.group(1).split():
                if ns not in out and not ns.startswith("("):
                    out.append(ns)
    return out


_KNOWN_MATHLIB_HINTS = ("riemannZeta", "RiemannHypothesis", "DirichletCharacter", "LFunction", "LSeries", "Gamma",
                        "completedLFunction", "gammaFactor", "IsPrimitive", "conductor", "MulChar")


def _likely_mathlib(decls: list[SourceDecl]) -> set[str]:
    """Without the pinned Mathlib copy, name the Mathlib identifiers a reader will meet."""
    names = {d.name for d in decls}
    out = set()
    for d in decls:
        for ident in identifiers(d.text):
            if ident not in names and any(h in ident for h in _KNOWN_MATHLIB_HINTS):
                out.add(ident)
    return out


def build_mainline_bundle(con: sqlite3.Connection, ml: dict[str, Any], *, profile: str = "ember", mathlib: Any = None,
                          facts: list[dict[str, Any]] | None = None) -> Bundle:
    """The source of the book's main line (chapter 0): its anchors in reading order with their full text, the
    declarations on the exact paths between them (statements only) and the definitions a reader needs in full.
    `ml` is the $0 main line (`planner.mainline.build_mainline`); `con` is the cone with the index as `idx`."""
    prof = PROFILES[profile]
    facts = facts if facts is not None else chapter_facts(con)
    by_pillar = {x["pillar_id"]: x for x in facts}
    by_chapter = {x["chapter"]: x for x in facts}
    reader = SourceReader(con)
    order = [a for branch in MAINLINE_BRANCH_ORDER for a in reversed(ml["anchors"]) if a["branch"] == branch]
    anchor_ids = [a["id"] for a in order]
    via = [v for e in ml["edges"] for v in e["via"] if v not in anchor_ids]
    defs = [r[0] for r in (con.execute("SELECT id FROM idx.decls WHERE full_name = ?", (n,)).fetchone()
                           for n in MAINLINE_DEFS) if r is not None]
    decls: list[SourceDecl] = []
    mathlib_decls: list[MathlibDecl] = []
    used = SOURCE_HEADERS
    skipped = 0
    seen: set[int] = set()

    def add(decl_id: int, role: str, *, own: bool, statement_only: bool) -> SourceDecl | None:
        nonlocal used, skipped
        if decl_id in seen:
            return None
        row = reader.row(decl_id)
        if row is None or not row["full_name"]:
            return None
        m = con.execute("SELECT pillar_id FROM decl_metrics WHERE decl_id = ?", (decl_id,)).fetchone()
        owner = by_pillar.get(m[0]) if m else None
        text, cut = reader.text(row, cap=prof.body_cap, statement_only=statement_only)
        entry = SourceDecl(
            label="L0", id=decl_id, name=row["full_name"], kind=row["kind"], module=row["module"], path=row["path"],
            lines=(row["start_line"], row["end_line"]), chapter=owner["chapter"] if owner else 0,
            chapter_title=owner["title"] if owner else "outside the proof cone", role=role, imported=not own, text=text,
            truncated=cut, context=row["context"])
        cost = len(_render_decl(entry).encode("utf-8")) + 1
        if used + cost > prof.budget_bytes:
            skipped += 1
            return None
        used += cost
        seen.add(decl_id)
        decls.append(entry)
        return entry

    labels = {a["id"]: a for a in order}
    added = []
    for decl_id in anchor_ids:  # the line itself, in full
        a = labels[decl_id]
        e = add(decl_id, f"main line, {a['branch']}", own=True, statement_only=False)
        if e is not None:
            added.append(e)
    for decl_id in defs:  # the definitions it is read with, in full
        e = add(decl_id, "definition", own=False, statement_only=False)
        if e is not None:
            added.append(e)
    for decl_id in via:  # the steps between anchors, statements only
        add(decl_id, "on the path", own=False, statement_only=True)
    for decl_id in anchor_ids:  # then each anchor's own definitions, while the budget lasts
        for d in _deps(con, decl_id)[: prof.defs_per_decl * 2]:
            if d["kind"] in DEF_KINDS and len([x for x in decls if x.role == "definition, used"]) < 40:
                add(d["id"], "definition, used", own=False, statement_only=False)
    if mathlib is not None and added:
        names = {d.name for d in decls}
        opens = _opens(decls)
        for d in added:
            for ident in identifiers(d.text.split(":=")[0]):
                if len(mathlib_decls) >= prof.mathlib_max or ident in names:
                    continue
                hit = mathlib.lookup(ident, opens=opens)
                if hit is None or hit["name"] in {m.name for m in mathlib_decls}:
                    continue
                entry = MathlibDecl(label=f"M{len(mathlib_decls) + 1}", name=hit["name"], kind=hit["kind"],
                                    path=hit["path"], line=hit["line"], doc=hit.get("doc"), text=hit["text"])
                cost = len(_render_mathlib(entry).encode("utf-8")) + 1
                if used + cost <= prof.budget_bytes:
                    used += cost
                    mathlib_decls.append(entry)
    decls.sort(key=lambda d: d.imported)
    for i, d in enumerate(decls, start=1):
        d.label = f"L{i}"
    notes = [f"{skipped} declarations left out to stay within {prof.budget_bytes:,} bytes"] if skipped else []
    on_line = [c for c in ml["chapters_on_line"] if c in by_chapter]
    return Bundle(
        slug=MAINLINE_SLUG, chapter=0, chapters=len(facts), title="The main line", tier_label="Main line", act="",
        profile=profile, budget_bytes=prof.budget_bytes, decls=decls, mathlib=mathlib_decls,
        mathlib_rev=mathlib.rev if mathlib is not None else None,
        mathlib_missing=[] if mathlib is not None else sorted(_likely_mathlib(decls)),
        builds_on=[{"chapter": c, "title": by_chapter[c]["title"], "slug": by_chapter[c]["slug"]} for c in on_line],
        feeds=[], key_order=[labels[i]["name"] for i in anchor_ids], notes=notes)


def with_remark(con: sqlite3.Connection, bundle: Bundle, entry: dict[str, Any] | None, *,
                idea: str | None = None) -> Bundle:
    """Book v3: the bundle plus the remark's anchors for this chapter (statements only, or a short definition in
    full), so the writer and R3 read them and may cite them, and the chapter's milestones and cautions.
    `entry` is `remark_crosswalk.chapter_entry` (None or empty: no milestones; the bundle still says so).
    `con` is the cone with the index as `idx`."""
    from dataclasses import replace

    reader = SourceReader(con)
    prof = PROFILES[bundle.profile]
    have = {d.name for d in bundle.decls}
    decls = list(bundle.decls)
    added_bytes = 0
    anchors = list((entry or {}).get("anchors") or [])[:REMARK_ANCHORS_MAX]
    kept: list[dict[str, Any]] = []
    for a in anchors:
        if a["name"] in have:
            kept.append(a)
            continue
        row = reader.row(int(a["id"]))
        if row is None or row["full_name"] != a["name"]:
            continue
        text, cut = reader.text(row, cap=0, statement_only=True)
        if row["kind"] in DEF_KINDS:
            full, fcut = reader.text(row, cap=prof.imported_cap, statement_only=False)
            if not fcut and len(full) <= prof.imported_cap:
                text, cut = full, False
        d = SourceDecl(label="L0", id=int(a["id"]), name=a["name"], kind=row["kind"], module=row["module"],
                       path=row["path"], lines=(row["start_line"], row["end_line"]), chapter=bundle.chapter,
                       chapter_title=bundle.title, role=f"{REMARK_ROLE} {a['n']} ({a['status']})",
                       imported=False, text=text, truncated=cut, context=row["context"])
        cost = len(_render_decl(d).encode("utf-8")) + 1
        if added_bytes + cost > REMARK_BYTES_MAX:
            continue
        added_bytes += cost
        decls.append(d)
        have.add(d.name)
        kept.append(a)
    decls.sort(key=lambda d: d.imported)
    out = []
    for i, d in enumerate(decls, start=1):
        out.append(replace(d, label=f"L{i}"))
    ms = [m for m in (entry or {}).get("milestones") or [] if any(a["n"] == m["n"] for a in kept)]
    remark = {"milestones": [{k: m[k] for k in ("n", "title", "status", "gist")} for m in ms],
              "anchors": [{k: a[k] for k in ("n", "name", "status", "gloss")} for a in kept],
              "cautions": list((entry or {}).get("cautions") or [])}
    if idea:
        remark["idea"] = idea
    if (entry or {}).get("example"):
        remark["example"] = True
    notes = list(bundle.notes)
    if kept:
        notes.append(f"{len(kept)} anchors of the remark's milestones added ({added_bytes:,} bytes)")
    return replace(bundle, decls=out, remark=remark, notes=notes)


def with_joints(con: sqlite3.Connection, bundle: Bundle, names: list[str], *, budget: int = JOINT_BYTES_MAX) -> Bundle:
    """Book v4: the bundle plus the Lean of the declarations its weak links turn on (`weak_links.joints_for`), so
    the writer and R3 can read, cite and narrate them. A short declaration is given whole, a long one as its
    statement. A declaration of another chapter is imported (cited by its chapter). Names already in the bundle,
    names the index does not have and joints past the byte budget are left out and noted.
    `con` is the cone with the index as `idx`."""
    from dataclasses import replace

    if not names:
        return bundle
    reader = SourceReader(con)
    prof = PROFILES[bundle.profile]
    have = {d.name for d in bundle.decls}
    decls = list(bundle.decls)
    added: list[str] = []
    missing: list[str] = []
    dropped: list[str] = []
    used = 0
    for name in names:
        if name in have:
            continue
        found = con.execute(
            "SELECT d.id, p.flow_ord, p.title FROM idx.decls d LEFT JOIN decl_metrics m ON m.decl_id = d.id "
            "LEFT JOIN pillars p ON p.id = m.pillar_id WHERE d.full_name = ? ORDER BY d.id LIMIT 1", (name,)).fetchone()
        row = reader.row(int(found[0])) if found is not None else None
        if found is None or row is None:
            missing.append(name)
            continue
        text, cut = reader.text(row, cap=0, statement_only=True)
        limit = prof.imported_cap if row["kind"] in DEF_KINDS else JOINT_FULL_CHARS
        full, fcut = reader.text(row, cap=limit, statement_only=False)
        if not fcut and len(full) <= limit:
            text, cut = full, False
        chapter = int(found[1]) + 1 if found[1] is not None else bundle.chapter
        d = SourceDecl(label="L0", id=int(found[0]), name=name, kind=row["kind"], module=row["module"], path=row["path"],
                       lines=(row["start_line"], row["end_line"]), chapter=chapter,
                       chapter_title=found[2] if found[2] is not None else bundle.title, role=JOINT_ROLE,
                       imported=chapter != bundle.chapter, text=text, truncated=cut, context=row["context"])
        cost = len(_render_decl(d).encode("utf-8")) + 1
        if used + cost > budget:
            dropped.append(name)
            continue
        used += cost
        decls.append(d)
        have.add(name)
        added.append(name)
    decls.sort(key=lambda d: d.imported)  # stable: this chapter's own declarations first, as `render_source` reads them
    out = [replace(d, label=f"L{i}") for i, d in enumerate(decls, start=1)]
    notes = list(bundle.notes)
    if added:
        notes.append(f"{len(added)} joints added ({used:,} bytes)")
    if missing:
        notes.append("joints not in the index: " + ", ".join(missing))
    if dropped:
        notes.append("joints left out by the byte budget: " + ", ".join(dropped))
    return replace(bundle, decls=out, notes=notes)
