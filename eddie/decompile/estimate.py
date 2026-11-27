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
from eddie.decompile.bundle import Bundle, build_bundle, key_consumers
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
            rows = [r[0] for r in con.execute("SELECT length(proof_md) + length(COALESCE(headline, '')) FROM proof_chapters "
                                              "WHERE provider = 'local'")]
        except sqlite3.OperationalError:
            rows = []
        finally:
            con.close()
        if rows:
            out["chapter_chars"] = int(statistics.mean(rows))
            out["visible"] = (round(statistics.mean(rows) / 3.2), f"chapters the local runs wrote ({len(rows)})")
    return out


def _bound(instructions: str, text: str, *, max_out: int, effort: str = "high", region: str = REGION) -> int:
    req = build_request(phase="decompile", structured=False, step_key="estimate", attempt=0, region=region, effort=effort,
                        max_output=max_out, instructions=instructions, parts=[text_part(text)], schema=TEXT)
    return bound_tokens(req)


def _placeholder(chars: int) -> str:
    words = " ".join(["word"] * max(1, chars // 5))
    return f"## {prompts.SECTIONS[0]}\n\n{words}"


def deep_dive_text(bundle: Bundle, lemma_name: str) -> str:
    """What a per-lemma deep dive would send: the lemma in full and the source around it."""
    return f"{prompts.chapter_line(bundle)}\n\nDEEP DIVE: {lemma_name}\n\n{bundle.render()}"


def estimate(settings: Settings, *, chapters: tuple[int, ...] | None = None, max_passes: int = 3,
             local_db: Path | None = None, deep_dive_lemmas: int = DEEP_DIVE_LEMMAS) -> Estimate:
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
        draft_ins, refine_ins = prompts.draft_instructions(), prompts.refine_instructions()
        for f in facts:
            if f["chapter"] not in wanted:
                continue
            b = build_bundle(con, f["slug"], profile="ember", mathlib=mathlib, facts=facts, consumers=consumers)
            draft_bound = _bound(draft_ins, prompts.draft_input(b), max_out=MAX_OUT)
            refine_text = prompts.refine_input(b, headline="x" * 80, markdown=_placeholder(chapter_chars),
                                               problems=["x" * 80] * 3, warnings=["x" * 80] * 5, version=1)
            refine_bound = _bound(refine_ins, refine_text, max_out=MAX_OUT)
            est.chapters.append({"chapter": b.chapter, "slug": b.slug, "title": b.title, "source_chars": b.chars,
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
    finally:
        con.close()
    return est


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
