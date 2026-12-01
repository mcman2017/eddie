"""Every Lean declaration the "Proof in 20 steps" page makes clickable, and what each one opens ($0).

`page_links` reads the `GET /api/summary` answer the way the web client does, so the inventory, the `links`
phase and the page cannot drift apart:

* prose chips (`web/src/MathProse.tsx`): a `[[lean:Name]]` tag is a button only when `refs[Name].decl_id` is set;
  the overview, every step's intuition, key formula and text, the horizon and the outlook use the page's refs,
  the main line's sections the page's refs overlaid with its own;
* the main-line diagram (`web/src/MainLine.tsx`): anchor nodes only;
* each step's gate chip (`web/src/SummaryView.tsx`);
* the crosswalk panel (`web/src/Remark.tsx`): the first `ANCHORS_SHOWN` anchors of a milestone.

Change those components and this module together.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eddie.decompile.tags import TAG

ANCHORS_SHOWN = 3  # Remark.tsx: m.anchors.slice(0, 3)
PLACES = ("overview", "key formula", "step text", "gate chip", "main-line diagram", "main line, opening",
          "main line, expanded", "crosswalk anchor", "horizon and outlook")
DRAWABLE = 2  # R1's visualizability (0..3) from which a declaration gets a figure


@dataclass(frozen=True)
class Link:
    decl_id: int
    full_name: str
    places: tuple[str, ...]


def page_links(page: Mapping[str, Any]) -> list[Link]:
    """The page's clickable declarations, by declaration id, each with the places it is linked from."""
    refs: Mapping[str, Any] = page.get("refs") or {}
    found: dict[int, tuple[str, set[str]]] = {}

    def add(decl_id: int | None, name: str, place: str) -> None:
        if decl_id is None:
            return
        found.setdefault(int(decl_id), (name, set()))[1].add(place)

    def prose(md: str | None, place: str, extra: Mapping[str, Any] | None = None) -> None:
        for name in TAG.findall(md or ""):
            ref = (extra or {}).get(name) or refs.get(name)
            if ref:  # an unknown name, or a Mathlib one (no decl_id), is drawn as plain text
                add(ref.get("decl_id"), name, place)

    prose(page.get("arc_md"), "overview")
    prose(page.get("horizon_md"), "horizon and outlook")
    prose(page.get("outlook_md"), "horizon and outlook")
    for s in page.get("steps") or []:
        prose(s.get("intuition_md"), "step text")
        prose(s.get("text_md"), "step text")
        for beat in ("setup_md", "trick_md", "closes_md", "hands_md"):  # the four beats of a book-v4 step
            prose(s.get(beat), "step text")
        if s.get("key_ref"):
            prose(f"[[lean:{s['key_ref']}]]", "key formula")
        gate = s.get("gate")
        if gate:
            add(gate.get("decl_id"), gate.get("full_name") or "", "gate chip")
    line = page.get("mainline") or {}
    text = line.get("text") or {}
    for i, sec in enumerate(text.get("sections") or []):
        prose(sec.get("md"), "main line, opening" if i == 0 else "main line, expanded", text.get("refs") or {})
    for node in (line.get("graph") or {}).get("nodes") or []:
        if node.get("anchor"):
            add(node.get("id"), node.get("name") or "", "main-line diagram")
    for m in (page.get("crosswalk") or {}).get("milestones") or []:
        for a in (m.get("anchors") or [])[:ANCHORS_SHOWN]:
            add(a.get("id"), a.get("name") or "", "crosswalk anchor")
    return [Link(i, name, tuple(p for p in PLACES if p in places)) for i, (name, places) in sorted(found.items())]


@dataclass(frozen=True)
class Coverage:
    link: Link
    kind: str | None
    gloss: bool  # an Ember R1 gloss
    drawable: int | None  # R1's visualizability, when glossed
    explained: bool  # an Ember R3 audited intuition
    plot: bool  # a verified Ember plot of its own
    step_figure: bool  # a verified Ember figure drawn for a summary step

    @property
    def bare(self) -> bool:
        return not self.gloss and not self.explained


def coverage(links: list[Link], *, index: Path, artifacts: Path) -> list[Coverage]:
    """What the Inspector has for each link, from the artifacts database (read-only)."""
    kinds: dict[int, tuple[str, str]] = {}
    con = sqlite3.connect(f"file:{index}?mode=ro", uri=True)
    try:
        ids = [x.decl_id for x in links]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for r in con.execute(f"SELECT id, kind, full_name FROM decls WHERE id IN ({marks})", chunk):
                kinds[int(r[0])] = (r[1], r[2])
    finally:
        con.close()
    gloss: dict[str, int | None] = {}
    explained: set[str] = set()
    plot: set[str] = set()
    step: set[str] = set()
    if artifacts.exists():
        art = sqlite3.connect(f"file:{artifacts}?mode=ro", uri=True)
        try:
            gloss = {r[0]: r[1] for r in art.execute("SELECT decl_full_name, visualizability FROM triage WHERE source = 'ember'")}
            explained = {r[0] for r in art.execute("SELECT decl_full_name FROM intuitions WHERE source = 'ember'")}
            for name, origin in art.execute("SELECT DISTINCT decl_full_name, COALESCE(origin, '') FROM witnesses WHERE "
                                            "status = 'verified' AND source = 'ember' AND kind IN ('plot', 'animation')"):
                (step if origin.startswith("summary:") else plot).add(name)
        finally:
            art.close()
    out = []
    for x in links:
        kind, name = kinds.get(x.decl_id, (None, x.full_name))
        name = name or x.full_name
        out.append(Coverage(link=Link(x.decl_id, name, x.places), kind=kind, gloss=name in gloss, drawable=gloss.get(name),
                            explained=name in explained, plot=name in plot, step_figure=name in step and name not in plot))
    return out


def table(rows: list[Coverage]) -> list[str]:
    """The inventory by place on the page, then the totals."""
    lines = [f"{'where on the page':<24} {'links':>5} {'gloss':>5} {'R3':>4} {'plot':>4} {'step fig':>8} {'bare':>4}"]

    def line(label: str, sub: list[Coverage]) -> str:
        return (f"{label:<24} {len(sub):>5} {sum(c.gloss for c in sub):>5} {sum(c.explained for c in sub):>4} "
                f"{sum(c.plot for c in sub):>4} {sum(c.step_figure for c in sub):>8} {sum(c.bare for c in sub):>4}")

    for place in PLACES:
        sub = [c for c in rows if place in c.link.places]
        if sub:
            lines.append(line(place, sub))
    lines.append(line("all, distinct", rows))
    return lines
