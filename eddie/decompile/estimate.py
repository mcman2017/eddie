"""What a decompile run would cost on Ember, computed before any call ($0, nothing is sent).

For every chapter it builds the exact requests an Ember run would send (the `ember` source
profile, the real instructions) and sizes them with the governor's own estimator. Then:

* input tokens: the governor's upper bound (UTF-8 bytes, what a reservation holds), and an
  expected value from a measured tokens-per-bound ratio: Ember's own R4 calls in the ledger, or
  this content type's ratio from the local runs' shadow ledger, whichever is larger;
* output tokens: the chapter text the local runs actually wrote, plus Ember's measured R4
  reasoning (median for "expected", maximum for "high"), and max_output for "worst";
* prices from `eddie.llm.pricing` (output includes reasoning).

It reports 1, 2, ... N passes, plus two optional extras: a high-effort final pass, and per-lemma
deep dives (one call per key lemma with its full Lean body), so richer lemma walkthroughs can be
budgeted before anyone spends a cent.
"""

from __future__ import annotations

import sqlite3
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eddie.config import NANO_PER_USD, Settings
from eddie.decompile import prompts
from eddie.decompile.bundle import (
    DEF_KINDS,
    Bundle,
    SourceReader,
    _deps,
    build_bundle,
    key_consumers,
)
from eddie.decompile.mathlib import MathlibIndex
from eddie.decompile.run import REGION
from eddie.llm import pricing
from eddie.pipeline.calls import TEXT, build_request, text_part
from eddie.pipeline.forecast import bound_tokens, headroom
from eddie.pipeline.select import open_cone
from eddie.planner.chapters import chapter_facts

MAX_OUT = 16_384
HIGH_EFFORT_MAX_OUT = 32_768
RETRY_ALLOWANCE = 0.15
DEFAULT_RATIO = 0.33
DEFAULT_VISIBLE_TOKENS = 3_000
DEFAULT_REASONING = (3_043, 6_500)  # Ember R4 median / max reasoning measured on Day 3, used without a ledger
DEEP_DIVE_LEMMAS = 3
DEEP_DIVE_OUT = 4_000
# the spend menu (`decompile estimate --menu`): sizes of the optional products, priced with the same model
CARDS_PER_CHAPTER = 16
CARD_OUT = 1_200  # visible tokens of one proof card
MENU_DEEP_DIVES = 6
SPINE_LINKS = 40
ARBITER = "R3.arbiter"
ARBITER_MAX_OUT = 32_768


@dataclass
class CallCost:
    chapter: int
    kind: str
    bound: int
    max_out: int
    expected_nano: int = 0
    high_nano: int = 0
    worst_nano: int = 0


@dataclass
class Estimate:
    chapters: list[dict[str, Any]] = field(default_factory=list)
    calls: list[CallCost] = field(default_factory=list)
    ratio: float = DEFAULT_RATIO
    ratio_source: str = "default"
    visible_tokens: int = DEFAULT_VISIBLE_TOKENS
    visible_source: str = "default"
    reasoning: tuple[int, int] = DEFAULT_REASONING
    reasoning_source: str = "default"
    committed_nano: int | None = None
    lifetime_headroom_nano: int | None = None


def _cost(bound: int, ratio: float, out: int) -> int:
    return pricing.cost_nano(max(1, round(bound * ratio)), 0, out)


def ember_ratio(settings: Settings) -> tuple[float, str] | None:
    path = settings.ledger_path
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute("SELECT AVG(1.0 * input_tokens / est_input), COUNT(*) FROM calls WHERE state = 'settled' "
                          "AND billable = 1 AND region = ? AND est_input > 0 AND max_output > 128", (REGION,)).fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    return (float(row[0]), f"Ember R4 calls in the ledger ({row[1]})") if row and row[1] else None


def ember_reasoning(settings: Settings) -> tuple[tuple[int, int], str] | None:
    path = settings.ledger_path
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = [r[0] for r in con.execute("SELECT reasoning_tokens FROM calls WHERE state = 'settled' AND billable = 1 "
                                          "AND region = ? AND max_output > 128 AND reasoning_tokens IS NOT NULL", (REGION,))]
    except sqlite3.OperationalError:
        return None
    finally:
        con.close()
    if not rows:
        return None
    return (int(statistics.median(rows)), int(max(rows))), f"Ember R4 reasoning in the ledger ({len(rows)} calls)"


def local_measurements(settings: Settings, db: Path | None) -> dict[str, Any]:
    """From the local runs: their tokens-per-bound ratio (shadow ledger) and the chapters they wrote."""
    out: dict[str, Any] = {}
    shadow = settings.shadow_ledger_path
    if shadow.exists():
        con = sqlite3.connect(f"file:{shadow}?mode=ro", uri=True)
        try:
            row = con.execute("SELECT AVG(1.0 * input_tokens / est_input), COUNT(*) FROM calls WHERE state = 'settled' "
                              "AND tag LIKE 'd3:decompile:%' AND est_input > 0 AND backend = 'dgx'").fetchone()
            if row and row[1]:
                out["ratio"] = (float(row[0]), f"local decompile calls ({row[1]})")
        except sqlite3.OperationalError:
            pass
        finally:
            con.close()
    if db is not None and db.exists():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            # finished chapters: the passing versions, or failing ones with text (a cut-off reply is not a chapter)
            size = "length(proof_md) + length(COALESCE(headline, ''))"
            rows = [r[0] for r in con.execute(f"SELECT {size} FROM proof_chapters WHERE provider = 'local' "
                                              "AND status = 'passing'")]
            rows = rows or [r[0] for r in con.execute(f"SELECT {size} FROM proof_chapters WHERE provider = 'local' "
                                                      "AND length(proof_md) > 0")]
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
        if rows:
            out["chapter_chars"] = int(statistics.mean(rows))
            out["visible"] = (round(statistics.mean(rows) / 3.2), f"finished chapters the local runs wrote ({len(rows)})")
    return out


def _bound(instructions: str, text: str, *, max_out: int, effort: str = "high", region: str = REGION) -> int:
    req = build_request(phase="decompile", structured=False, step_key="estimate", attempt=0, region=region, effort=effort,
                        max_output=max_out, instructions=instructions, parts=[text_part(text)], schema=TEXT,
                        summary="concise" if region == ARBITER else None)
    return bound_tokens(req)


def _card_bytes(con: Any, reader: SourceReader, decl_id: int) -> int:
    """What one proof card would read: the declaration in full and what it uses, as statements."""
    row = reader.row(decl_id)
    if row is None:
        return 0
    text, _ = reader.text(row, cap=6_000)
    total = len(text.encode("utf-8"))
    for d in _deps(con, decl_id)[:6]:
        dep = reader.row(d["id"])
        if dep is not None:
            t, _ = reader.text(dep, cap=1_600, statement_only=dep["kind"] not in DEF_KINDS)
            total += len(t.encode("utf-8")) + 120
    return total


def _placeholder(chars: int) -> str:
    words = " ".join(["word"] * max(1, chars // 5))
    return f"## {prompts.SECTIONS[0]}\n\n{words}"


def deep_dive_text(bundle: Bundle, lemma_name: str) -> str:
    """What a per-lemma deep dive would send: the lemma in full and the source around it."""
    return f"{prompts.chapter_line(bundle)}\n\nDEEP DIVE: {lemma_name}\n\n{bundle.render()}"


def estimate(settings: Settings, *, chapters: tuple[int, ...] | None = None, max_passes: int = 3,
             local_db: Path | None = None, deep_dive_lemmas: int = DEEP_DIVE_LEMMAS, menu: bool = False) -> Estimate:
    est = Estimate()
    measured = local_measurements(settings, local_db)
    candidates = [x for x in (ember_ratio(settings), measured.get("ratio")) if x is not None]
    if candidates:
        est.ratio, est.ratio_source = max(candidates, key=lambda x: x[0])
    if "visible" in measured:
        est.visible_tokens, est.visible_source = measured["visible"]
    reasoning = ember_reasoning(settings)
    if reasoning is not None:
        est.reasoning, est.reasoning_source = reasoning
    daily, lifetime = headroom(settings)
    est.lifetime_headroom_nano = lifetime
    if lifetime is not None:
        est.committed_nano = settings.lifetime_cap_nano - lifetime
    out_expected = est.visible_tokens + est.reasoning[0]
    out_high = est.visible_tokens + est.reasoning[1]
    chapter_chars = measured.get("chapter_chars", est.visible_tokens * 3)
    data = settings.data_dir
    con = open_cone(data / "index" / "eddie_cone.sqlite", settings.index_path)
    try:
        facts = chapter_facts(con)
        wanted = set(chapters) if chapters else {f["chapter"] for f in facts}
        mathlib = MathlibIndex.load(data)
        main = next(x for x in facts if x["chapter"] == x["chapters"])
        consumers = key_consumers(con, main["pillar_id"])
        reader = SourceReader(con)
        draft_ins, refine_ins = prompts.draft_instructions(), prompts.refine_instructions()
        for f in facts:
            if f["chapter"] not in wanted:
                continue
            b = build_bundle(con, f["slug"], profile="ember", mathlib=mathlib, facts=facts, consumers=consumers)
            draft_bound = _bound(draft_ins, prompts.draft_input(b), max_out=MAX_OUT)
            refine_text = prompts.refine_input(b, headline="x" * 80, markdown=_placeholder(chapter_chars),
                                               problems=["x" * 80] * 3, warnings=["x" * 80] * 5, version=1)
            refine_bound = _bound(refine_ins, refine_text, max_out=MAX_OUT)
            est.chapters.append({"chapter": b.chapter, "slug": b.slug, "title": b.title, "source_bytes": b.bytes,
                                 "draft_bound": draft_bound, "refine_bound": refine_bound})
            est.calls.append(_call(b.chapter, "draft", draft_bound, MAX_OUT, est.ratio, out_expected, out_high))
            for k in range(2, max_passes + 1):
                est.calls.append(_call(b.chapter, f"refine{k}", refine_bound, MAX_OUT, est.ratio, out_expected, out_high))
            est.calls.append(_call(b.chapter, "high-effort pass", refine_bound, HIGH_EFFORT_MAX_OUT, est.ratio,
                                   est.visible_tokens + 2 * est.reasoning[0], est.visible_tokens + 2 * est.reasoning[1]))
            lemmas = [d for d in b.own if d.kind in ("theorem", "lemma")]
            lemmas.sort(key=lambda d: -len(d.text))
            for d in lemmas[:deep_dive_lemmas]:
                bound = _bound(draft_ins, deep_dive_text(b, d.name), max_out=MAX_OUT)
                est.calls.append(_call(b.chapter, "lemma deep dive", bound, MAX_OUT, est.ratio,
                                       DEEP_DIVE_OUT + est.reasoning[0], DEEP_DIVE_OUT + est.reasoning[1]))
            if menu:
                _menu_chapter(est, con, reader, b, f, draft_ins, refine_ins, lemmas, chapter_chars)
        if menu:
            _menu_book(est, con, reader, facts, wanted, draft_ins, refine_ins, chapter_chars)
    finally:
        con.close()
    return est


def _card_calls(est: Estimate, chapter: int, kind: str, nbytes: int, draft_ins: str, refine_ins: str) -> None:
    """A draft and a refine call for one card-sized product (a proof card, a spine link)."""
    out_e, out_h = CARD_OUT + est.reasoning[0], CARD_OUT + est.reasoning[1]
    est.calls.append(_call(chapter, kind, _bound(draft_ins, "x" * nbytes, max_out=MAX_OUT), MAX_OUT, est.ratio, out_e, out_h))
    est.calls.append(_call(chapter, kind, _bound(refine_ins, "x" * (nbytes + 4 * CARD_OUT), max_out=MAX_OUT), MAX_OUT,
                           est.ratio, out_e, out_h))


def _menu_chapter(est: Estimate, con: Any, reader: SourceReader, b: Bundle, f: dict[str, Any], draft_ins: str,
                  refine_ins: str, lemmas: list[Any], chapter_chars: int) -> None:
    for (decl_id,) in con.execute(
            "SELECT m.decl_id FROM decl_metrics m JOIN idx.decls d ON d.id = m.decl_id WHERE m.pillar_id = ? AND m.live = 1 "
            "AND d.full_name IS NOT NULL AND d.kind IN ('theorem', 'lemma', 'def', 'structure', 'abbrev') "
            "ORDER BY m.dom_mass DESC, m.decl_id LIMIT ?", (f["pillar_id"], CARDS_PER_CHAPTER)).fetchall():
        _card_calls(est, b.chapter, "proof card", _card_bytes(con, reader, decl_id), draft_ins, refine_ins)
    for d in lemmas[:MENU_DEEP_DIVES]:
        bound = _bound(draft_ins, deep_dive_text(b, d.name), max_out=MAX_OUT)
        est.calls.append(_call(b.chapter, "menu deep dive", bound, MAX_OUT, est.ratio,
                               DEEP_DIVE_OUT + est.reasoning[0], DEEP_DIVE_OUT + est.reasoning[1]))
    # cross-chapter verification: this chapter's proof against the statements and proofs it imports
    providers = max(1, len(b.builds_on))
    nbytes = chapter_chars * (1 + min(providers, 3)) + sum(len(d.text.encode()) for d in b.imported)
    bound = _bound(refine_ins, "x" * nbytes, max_out=ARBITER_MAX_OUT, effort="xhigh", region=ARBITER)
    est.calls.append(_call(b.chapter, "cross-chapter check", bound, ARBITER_MAX_OUT, est.ratio,
                           800 + 2 * est.reasoning[0], 800 + 2 * est.reasoning[1]))


def _menu_book(est: Estimate, con: Any, reader: SourceReader, facts: list[dict[str, Any]], wanted: set[int],
               draft_ins: str, refine_ins: str, chapter_chars: int) -> None:
    # the spine: the heaviest links of the dominator tree, as one argument from the final theorem down
    for (decl_id,) in con.execute(
            "SELECT m.decl_id FROM decl_metrics m JOIN idx.decls d ON d.id = m.decl_id WHERE m.live = 1 "
            "AND d.full_name IS NOT NULL AND d.kind IN ('theorem', 'lemma') ORDER BY m.dom_mass DESC, m.decl_id LIMIT ?",
            (SPINE_LINKS,)).fetchall():
        _card_calls(est, 0, "spine link", _card_bytes(con, reader, decl_id), draft_ins, refine_ins)
    # one consistency pass per act over all of its chapters: notation, glossary, cross-references
    acts: dict[str, int] = {}
    for f in facts:
        if f["chapter"] in wanted:
            acts[f["tier"]] = acts.get(f["tier"], 0) + 1
    for _tier, n in acts.items():
        bound = _bound(refine_ins, "x" * (n * chapter_chars + 4_000), max_out=ARBITER_MAX_OUT)
        est.calls.append(_call(0, "book consistency", bound, ARBITER_MAX_OUT, est.ratio,
                               6_000 + est.reasoning[0], 6_000 + est.reasoning[1]))


MENU = (
    ("The 20 chapters: 3 passes and a high-effort pass", ("draft", "refine2", "refine3", "high-effort pass")),
    (f"Proof cards in the Inspector: top {CARDS_PER_CHAPTER} declarations per chapter", ("proof card",)),
    (f"Worked deep dives: {MENU_DEEP_DIVES} lemmas per chapter, full bodies", ("menu deep dive",)),
    (f"The spine walkthrough: the {SPINE_LINKS} heaviest dominator links", ("spine link",)),
    ("Cross-chapter verification (R3, xhigh)", ("cross-chapter check",)),
    ("Book consistency: notation and cross-references, one per act", ("book consistency",)),
)


def menu_rows(est: Estimate) -> list[dict[str, Any]]:
    rows = [_scenario(name, [c for c in est.calls if c.kind in kinds]) for name, kinds in MENU]
    total = _scenario("All six", [c for _, kinds in MENU for c in est.calls if c.kind in kinds])
    return [*rows, total]


def render_menu(est: Estimate) -> list[str]:
    lines = ["", "  Spend menu (each item its own approved run with --max-spend-usd; nothing is sent here)",
             f"  {'item':<58} {'calls':>5} {'expected':>10} {'+15% retry':>11} {'high':>9} {'worst':>9}"]
    rows = menu_rows(est)
    for r in rows:
        lines.append(f"  {r['name']:<58} {r['calls']:>5} {usd(r['expected_nano']):>10} {usd(r['expected_with_retries_nano']):>11} "
                     f"{usd(r['high_nano']):>9} {usd(r['worst_nano']):>9}")
    if est.committed_nano is not None:
        after = est.committed_nano + rows[-1]["expected_with_retries_nano"]
        lines.append(f"  ledger after all six: about {usd(after)} of the $8.00 cap (the contest line is $10.00)")
    return lines


def _call(chapter: int, kind: str, bound: int, max_out: int, ratio: float, out_expected: int, out_high: int) -> CallCost:
    return CallCost(chapter=chapter, kind=kind, bound=bound, max_out=max_out,
                    expected_nano=_cost(bound, ratio, min(max_out, out_expected)),
                    high_nano=_cost(bound, min(1.0, ratio * 1.25), min(max_out, out_high)),
                    worst_nano=pricing.reserve_nano(bound, max_out))


def scenarios(est: Estimate, max_passes: int = 3) -> list[dict[str, Any]]:
    out = []
    for n in range(1, max_passes + 1):
        kinds = {"draft"} | {f"refine{k}" for k in range(2, n + 1)}
        rows = [c for c in est.calls if c.kind in kinds]
        out.append(_scenario(f"{n} pass" + ("" if n == 1 else "es"), rows))
    for extra in ("high-effort pass", "lemma deep dive"):
        out.append(_scenario(f"+ {extra}" + ("es" if extra.endswith("pass") else "s"), [c for c in est.calls if c.kind == extra]))
    return out


def _scenario(name: str, rows: list[CallCost]) -> dict[str, Any]:
    expected = sum(c.expected_nano for c in rows)
    return {"name": name, "calls": len(rows), "expected_nano": expected,
            "expected_with_retries_nano": int(expected * (1 + RETRY_ALLOWANCE)),
            "high_nano": sum(c.high_nano for c in rows), "worst_nano": sum(c.worst_nano for c in rows)}


def usd(nano: int) -> str:
    return f"${nano / NANO_PER_USD:.4f}"


def render(est: Estimate, max_passes: int = 3) -> list[str]:
    lines = [f"Ember projection for {len(est.chapters)} chapter(s), nothing sent",
             f"  input ratio   {est.ratio:.3f} tokens per bound token ({est.ratio_source})",
             f"  chapter text  {est.visible_tokens:,} tokens ({est.visible_source}); reasoning {est.reasoning[0]:,} median, "
             f"{est.reasoning[1]:,} max ({est.reasoning_source})"]
    if est.committed_nano is not None and est.lifetime_headroom_nano is not None:
        lines.append(f"  ledger        {usd(est.committed_nano)} committed; {usd(est.lifetime_headroom_nano)} left under the "
                     "lifetime cap")
    lines.append("")
    lines.append(f"  {'scenario':<26} {'calls':>5} {'expected':>10} {'+15% retry':>11} {'high':>9} {'worst':>9}")
    for s in scenarios(est, max_passes):
        lines.append(f"  {s['name']:<26} {s['calls']:>5} {usd(s['expected_nano']):>10} {usd(s['expected_with_retries_nano']):>11} "
                     f"{usd(s['high_nano']):>9} {usd(s['worst_nano']):>9}")
    lines.append("")
    lines.append("  worst = every call at max_output with the input upper bound (what reservations hold); the governor's")
    lines.append("  run cap (--max-spend-usd) stops scheduling long before that.")
    return lines


def as_json(est: Estimate, max_passes: int = 3) -> dict[str, Any]:
    return {"chapters": est.chapters, "ratio": est.ratio, "ratio_source": est.ratio_source,
            "visible_tokens": est.visible_tokens, "reasoning": list(est.reasoning), "committed_nano": est.committed_nano,
            "lifetime_headroom_nano": est.lifetime_headroom_nano, "scenarios": scenarios(est, max_passes)}
