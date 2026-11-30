"""The remark crosswalk ($0): each of the 20 milestones of the author's remark, and the live declarations
of the archive that state, name or relate to it, by chapter.

Input: the hand-curated `remark_notes` (our paraphrase of each milestone, and its anchors with a status).
Everything else is checked against the index and the cone, as for the main line: an anchor that is not a
declaration, is not live (the final theorems do not use it), or sits in another chapter stops the build.
Each anchor's statement is its signature from the index (statements only, never a proof body).

Output: `data/index/landscape/remark_crosswalk.json` (shipped with every release, like the main line). The
decompiler hands each chapter its own entries (`chapter_entry`), the summary gets them all, and the summary page
shows the 20 milestones with their status. No count or other graph statistic goes in: a model reads this file.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from eddie.planner.chapters import chapter_rows, short_title
from eddie.planner.remark_notes import (
    ANCHORS,
    CAUTIONS,
    CHAIN_LINE,
    EXAMPLES,
    IDEA,
    MILESTONES,
    SOURCE,
    STATUS_WORDS,
    Milestone,
    RemarkAnchor,
)

SCHEMA = "eddie-crosswalk/1"
FILENAME = "remark_crosswalk.json"
STATEMENT_CHARS = 600
RANK = {"exact": 0, "named": 1, "related": 2}
MAX_PER_CHAPTER = 10  # anchors handed to one chapter's writer, strongest first


class CrosswalkError(RuntimeError):
    pass


def build_crosswalk(con: sqlite3.Connection, *, milestones: tuple[Milestone, ...] = MILESTONES,
                    anchors: tuple[RemarkAnchor, ...] = ANCHORS,
                    cautions: dict[int, tuple[str, ...]] = CAUTIONS) -> dict[str, Any]:
    """`con` is the cone database with the index attached as `idx` (see `pipeline.select.open_cone`)."""
    chapters = {r["pillar_id"]: r for r in chapter_rows(con)}
    by_number = {c["chapter"]: c for c in chapters.values()}
    numbers = {m.n for m in milestones}
    if len(numbers) != len(milestones):
        raise CrosswalkError("two milestones share a number")
    out_anchors: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for a in anchors:
        if a.n not in numbers:
            raise CrosswalkError(f"anchor {a.name} names milestone {a.n}, which does not exist")
        if a.status not in RANK:
            raise CrosswalkError(f"anchor {a.name}: unknown status {a.status!r}")
        if (a.n, a.name) in seen:
            raise CrosswalkError(f"anchor {a.name} is listed twice for milestone {a.n}")
        seen.add((a.n, a.name))
        r = con.execute("SELECT d.id, d.kind, d.signature, d.full_name, COALESCE(m.live, 0) AS live, m.pillar_id "
                        "FROM idx.decls d LEFT JOIN decl_metrics m ON m.decl_id = d.id WHERE d.full_name = ? "
                        "ORDER BY m.live DESC LIMIT 1", (a.name,)).fetchone()
        if r is None:
            raise CrosswalkError(f"anchor {a.name} is not a declaration of the archive")
        if not r["live"]:
            raise CrosswalkError(f"anchor {a.name} is not live: the proof does not use it")
        ch = chapters.get(r["pillar_id"])
        if ch is None or ch["chapter"] != a.chapter:
            where = ch["chapter"] if ch else None
            raise CrosswalkError(f"anchor {a.name} sits in chapter {where}, not chapter {a.chapter}")
        statement = " ".join((r["signature"] or a.name).split())
        if len(statement) > STATEMENT_CHARS:
            statement = statement[:STATEMENT_CHARS].rstrip() + " …"
        out_anchors.append({"n": a.n, "name": a.name, "id": int(r["id"]), "kind": r["kind"], "chapter": a.chapter,
                            "slug": ch["slug"], "status": a.status, "gloss": a.gloss, "statement": statement})
    for c in cautions:
        if c not in by_number:
            raise CrosswalkError(f"a caution names chapter {c}, which does not exist")
    ms = []
    for m in sorted(milestones, key=lambda x: x.n):
        own = sorted((x for x in out_anchors if x["n"] == m.n), key=lambda x: (RANK[x["status"]], x["chapter"]))
        if own and m.absent:
            raise CrosswalkError(f"milestone {m.n} has anchors but also says why it has none")
        if not own and not m.absent:
            raise CrosswalkError(f"milestone {m.n} has no anchor: say why (not named, or outside the cone)")
        status = own[0]["status"] if own else ("outside the cone" if "outside the proof cone" in m.absent
                                               else "not named")
        chs = sorted({x["chapter"] for x in own})
        ms.append({"n": m.n, "date": m.date, "title": m.title, "gist": m.gist, "tex": m.tex, "status": status,
                   "status_words": STATUS_WORDS[status], "absent": m.absent or None, "chapters": chs,
                   "anchors": own})
    per_chapter: dict[str, Any] = {}
    inverse = {v: k for k, v in RANK.items()}
    for n in sorted(by_number):
        own = _pick(sorted((x for x in out_anchors if x["chapter"] == n), key=lambda x: (RANK[x["status"]], x["n"])))
        listed = sorted({x["n"] for x in own})
        best = {k: min(RANK[x["status"]] for x in own if x["n"] == k) for k in listed}
        per_chapter[str(n)] = {
            "chapter": n, "slug": by_number[n]["slug"], "title": short_title(by_number[n]["title"]),
            "milestones": [{"n": k, "status": inverse[best[k]], "title": _title(milestones, k)} for k in listed],
            "anchors": sorted(own, key=lambda x: (x["n"], RANK[x["status"]])),
            "cautions": list(cautions.get(n, ())),
            "example": n in EXAMPLES,
        }
    data = {
        "schema": SCHEMA,
        "source": dict(SOURCE),
        "idea": IDEA,
        "chain_line": CHAIN_LINE,
        "status_words": dict(STATUS_WORDS),
        "milestones": ms,
        "chapters": per_chapter,
    }
    data["sha"] = hashlib.sha256(json.dumps({k: v for k, v in data.items() if k != "sha"}, sort_keys=True,
                                            ensure_ascii=False).encode()).hexdigest()
    return data


def _title(milestones: tuple[Milestone, ...], n: int) -> str:
    return next(m.title for m in milestones if m.n == n)


def _pick(ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """At most MAX_PER_CHAPTER anchors: the strongest of each milestone first, then the rest by strength, so a
    chapter never lists a milestone without an anchor for it."""
    first: list[dict[str, Any]] = []
    seen: set[int] = set()
    for a in ranked:
        if a["n"] not in seen:
            seen.add(a["n"])
            first.append(a)
    rest = [a for a in ranked if a not in first]
    return (first + rest)[:MAX_PER_CHAPTER]


def write_crosswalk(data: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / FILENAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)
    return path


def load_crosswalk(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if data.get("schema") == SCHEMA else None


def chapter_entry(data: dict[str, Any] | None, chapter: int) -> dict[str, Any] | None:
    """One chapter's milestones, anchors and cautions; None when there is no crosswalk or nothing to say."""
    if not data:
        return None
    entry = data.get("chapters", {}).get(str(chapter))
    if not entry or not (entry.get("anchors") or entry.get("cautions")):
        return None
    gists = {m["n"]: m for m in data.get("milestones", [])}
    return {**entry, "milestones": [{**m, "gist": gists[m["n"]]["gist"], "tex": gists[m["n"]]["tex"]}
                                    for m in entry.get("milestones", []) if m["n"] in gists]}


def remark_for_chapter(data: dict[str, Any] | None, chapter: int) -> list[dict[str, Any]]:
    """The milestones a chapter carries, for the API and the UI: [] when none (the UI then shows nothing)."""
    entry = chapter_entry(data, chapter)
    if not entry:
        return []
    by_n: dict[int, list[dict[str, Any]]] = {}
    for a in entry.get("anchors", []):
        by_n.setdefault(a["n"], []).append({"name": a["name"], "id": a["id"], "status": a["status"],
                                            "gloss": a["gloss"]})
    return [{"n": m["n"], "title": m["title"], "status": m["status"], "gist": m["gist"],
             "anchors": by_n.get(m["n"], [])} for m in entry.get("milestones", [])]


def names_entry(data: dict[str, Any] | None, names: set[str]) -> dict[str, Any] | None:
    """The milestones whose anchors are among `names` (for the main line: its own declarations), as a chapter entry
    for `bundle.with_remark`; None when none are."""
    if not data:
        return None
    anchors = [a for m in data.get("milestones", []) for a in m.get("anchors", []) if a["name"] in names]
    if not anchors:
        return None
    rank = {"exact": 0, "named": 1, "related": 2}
    best: dict[int, str] = {}
    for a in anchors:
        if a["n"] not in best or rank[a["status"]] < rank[best[a["n"]]]:
            best[a["n"]] = a["status"]
    gists = {m["n"]: m for m in data.get("milestones", [])}
    ms = [{"n": n, "status": best[n], "title": gists[n]["title"], "gist": gists[n]["gist"], "tex": gists[n]["tex"]}
          for n in sorted(best)]
    return {"milestones": ms, "anchors": sorted(anchors, key=lambda a: (a["n"], rank[a["status"]])), "cautions": []}
