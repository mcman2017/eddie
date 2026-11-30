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

    def render(self) -> str:
        return f"{self.render_source()}\n\n{self.render_context()}"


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
