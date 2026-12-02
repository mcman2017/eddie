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

import hashlib
import json
import sqlite3
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eddie.config import DEFAULT_LIFETIME_CAP_USD, NANO_PER_USD, Settings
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
        lines.append(f"  ledger after all six: about {usd(after)} of the ${DEFAULT_LIFETIME_CAP_USD} cap (the contest "
                     "line is $10.00)")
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


# --- the per-product forecast behind `decompile run --dry-run` and the live pre-check ---------------------

FLAG_RATE = (0.4, 0.7, 1.0)  # share of chapters R3 flags for a fix round: expected, high, worst (Day 3: 9 of 21)
AUDIT_VISIBLE = 900  # visible tokens of one audit
EXAMPLE_VISIBLE = 1_200
SUMMARY_VISIBLE = 3_500
SUMMARY_V3_EXTRA = 3_200  # book v3: the overview, 20 intuitions and key formulas, the horizon
AUDIT_V3_EXTRA = 900  # book v3: R3 also reads the overview, each key formula and the horizon
SUMMARY_V4_EXTRA = 3_800  # book v4: 20 steps of four beats each, and a longer overview
AUDIT_V4_EXTRA = 500  # book v4: R3 also reads each step's beats
AUDIT_REASONING = (1_640, 3_515)  # Day 3's R3 reasoning (median, max) when the ledger has none


@dataclass
class ProductRow:
    product: str
    calls: int = 0
    reusable: int = 0
    expected_nano: int = 0
    high_nano: int = 0
    worst_nano: int = 0
    note: str = ""
    holds: list[tuple[int, int]] = field(default_factory=list)  # (high, hold) of every call that may be sent, unweighted

    def add(self, c: CallCost, share: tuple[float, float, float] = (1.0, 1.0, 1.0)) -> None:
        self.calls += 1
        self.expected_nano += int(c.expected_nano * share[0])
        self.high_nano += int(c.high_nano * share[1])
        self.worst_nano += int(c.worst_nano * share[2])
        self.holds.append((c.high_nano, c.worst_nano))


@dataclass
class ProductForecast:
    provider: str
    rows: list[ProductRow]
    phase_spent_nano: int
    cap_nano: int
    committed_nano: int | None
    lifetime_headroom_nano: int | None
    daily_headroom_nano: int | None
    phase: str = "decompile"

    @property
    def expected_nano(self) -> int:
        return sum(r.expected_nano for r in self.rows)

    @property
    def expected_with_retries_nano(self) -> int:
        return int(self.expected_nano * (1 + RETRY_ALLOWANCE))

    @property
    def high_nano(self) -> int:
        return sum(r.high_nano for r in self.rows)

    @property
    def worst_nano(self) -> int:
        return sum(r.worst_nano for r in self.rows)

    @property
    def remaining_nano(self) -> int:
        return self.cap_nano - self.phase_spent_nano

    @property
    def largest_hold(self) -> tuple[int, str]:
        """The biggest reservation one call takes before it is sent (its input upper bound at max_output), and its
        product (the first in run order on a tie). The governor refuses a call whose hold, with the run's earlier
        spend, exceeds what the phase has left."""
        return max(((hold, r.product) for r in self.rows for _, hold in r.holds), key=lambda t: t[0], default=(0, ""))

    @property
    def admit_all_nano(self) -> int:
        """What the phase must have left for the governor to admit every call that may be sent, one at a time in any
        order, each earlier call settling at its high estimate and every fix round and retry taken."""
        calls = [c for r in self.rows for c in r.holds]
        return sum(h for h, _ in calls) + max(w - h for h, w in calls) if calls else 0

    @property
    def refusal(self) -> str | None:
        if self.expected_with_retries_nano > self.remaining_nano:
            return (f"the expected cost {usd(self.expected_with_retries_nano)} (with the retry allowance) exceeds what "
                    f"the {self.phase} phase has left ({usd(self.remaining_nano)})")
        hold, product = self.largest_hold
        if hold > self.remaining_nano:
            return (f"the largest call ({product}) holds {usd(hold)} while it runs (its input upper bound at max_output), "
                    f"more than the {usd(self.remaining_nano)} the {self.phase} phase has left, so the governor would "
                    "refuse it")
        return None

    @property
    def fits(self) -> bool:
        return self.refusal is None

    def batch_refusal(self, batch_nano: int) -> str | None:
        """For a run in micro-batches (it may stop at its cap; the next batch resumes it): the only thing no batch
        can do is send a call whose hold is larger than a whole batch, or than what the phase has left."""
        left = min(self.remaining_nano, batch_nano)
        hold, product = self.largest_hold
        if hold > left:
            return (f"the largest call ({product}) holds {usd(hold)} while it runs (its input upper bound at max_output), "
                    f"more than the {usd(max(left, 0))} one batch of the {self.phase} phase may hold")
        return None


def _r3_reasoning(settings: Settings) -> tuple[int, int]:
    path = settings.ledger_path
    if not path.exists():
        return AUDIT_REASONING
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = [r[0] for r in con.execute("SELECT reasoning_tokens FROM calls WHERE state = 'settled' AND billable = 1 "
                                          "AND region = 'R3.arbiter' AND max_output > 128 AND reasoning_tokens IS NOT NULL")]
    except sqlite3.OperationalError:
        rows = []
    finally:
        con.close()
    return (int(statistics.median(rows)), int(max(rows))) if rows else AUDIT_REASONING


def _done_steps(db: Path | None, source: str) -> tuple[set[str], set[str]]:
    """(chapter pass keys done by this source, chapter shas with a passing audit/example of this source)."""
    if db is None or not db.exists():
        return set(), set()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(proof_chapters)")}
        if "source" not in cols:
            return set(), set()
        done = {r[0] for r in con.execute(
            "SELECT s.step_key FROM pipeline_steps s JOIN proof_chapters c ON c.step_key = s.step_key AND c.source = ? "
            "WHERE s.status = 'done'", (source,))}
        products = set()
        for table in ("proof_audits", "proof_examples"):
            try:
                products |= {f"{table}:{r[0]}" for r in con.execute(
                    f"SELECT chapter_sha FROM {table} WHERE source = ? AND status = 'passing'", (source,))}
            except sqlite3.OperationalError:
                pass
        return done, products
    except sqlite3.OperationalError:
        return set(), set()
    finally:
        con.close()


XHIGH = (1.6, 2.2)  # R3 reasoning at xhigh against high: expected and high factors (until the ledger has measured it)
SECOND_OPINION = (0.3, 0.6, 1.0)  # book v2: the version shown is still the old one and gets its own second opinion


def _round_shares(first: tuple[float, float, float], rounds: int) -> list[tuple[float, float, float]]:
    """The weight of fix round 1..rounds when the first is taken with weight `first`: each later round is taken
    only after the round before it did not end faithful (half as likely expected, 0.7 as likely high, always worst)."""
    out, w = [], first
    for _ in range(rounds):
        out.append(w)
        w = (w[0] * 0.5, w[1] * 0.7, 1.0)
    return out


def forecast_products(settings: Settings, *, provider: str, chapters: tuple[int, ...] | None, passes: int,
                      products: tuple[str, ...], r3_fix: int, db: Path | None, cap_nano: int,
                      profile: str | None = None, phase: str = "decompile", r3_effort: str = "high") -> ProductForecast:
    """What a decompile run would send and cost, product by product, computed before any call ($0)."""
    from eddie.decompile import audit as audit_mod
    from eddie.decompile import example as example_mod
    from eddie.decompile import summary as summary_mod
    from eddie.decompile import summary_audit as summary_audit_mod
    from eddie.decompile.bundle import (
        MAINLINE_SLUG,
        build_mainline_bundle,
        with_joints,
        with_remark,
    )
    from eddie.decompile.phases import is_book, uses_beats, uses_remark
    from eddie.decompile.provider import slot_tag
    from eddie.decompile.run import (
        AUDIT_EFFORT,
        AUDIT_MAX_OUTPUT,
        AUDIT_REGION,
        BEATS_MAX_OUTPUT,
        EFFORT,
        MAINLINE_JOINT_BYTES,
        MAX_OUTPUT,
        REMARK_MAX_OUTPUT,
        fix_round,
        mainline_file,
        remark_file,
    )
    from eddie.decompile.store import (
        EFFORT_RANK,
        audit_effort,
        audit_for,
        latest_passing,
        newest_passing,
        row_sha,
    )
    from eddie.pipeline.orchestrator import phase_spend_nano
    from eddie.planner.mainline import load_mainline
    from eddie.planner.remark_crosswalk import chapter_entry, load_crosswalk, names_entry

    est = estimate(settings, chapters=chapters, max_passes=max(1, passes), local_db=db, deep_dive_lemmas=0)
    out_e, out_h = est.visible_tokens + est.reasoning[0], est.visible_tokens + est.reasoning[1]
    r3 = _r3_reasoning(settings)
    if r3_effort != AUDIT_EFFORT:
        r3 = (int(r3[0] * XHIGH[0]), int(r3[1] * XHIGH[1]))
    max_out = MAX_OUTPUT[provider]
    a_max = AUDIT_MAX_OUTPUT[provider]
    profile = profile or ("ember" if provider == "ember" else "local")
    who = slot_tag(provider, settings, EFFORT[provider])
    done, shas = _done_steps(db, provider)
    v2 = is_book(phase)
    v3 = uses_remark(phase)
    v4 = uses_beats(phase)
    rx = load_crosswalk(remark_file()) if v3 else None
    if v3 and rx is None:
        raise RuntimeError(f"book v3 needs the remark crosswalk at {remark_file()} (make crosswalk)")
    if v3:
        max_out = REMARK_MAX_OUTPUT[provider]  # a revision for readers, and the v3 summary, may run longer
    rows = {p: ProductRow(p) for p in ("main line", "chapters", "audit", "fix round", "examples", "summary",
                                        "summary audit")}
    data = settings.data_dir
    con = open_cone(data / "index" / "eddie_cone.sqlite", settings.index_path)
    shown_con = sqlite3.connect(f"file:{db}?mode=ro", uri=True) if db is not None and db.exists() else None
    if shown_con is not None:
        shown_con.row_factory = sqlite3.Row
    chapter_chars = est.visible_tokens * 3
    bar = f"{prompts.EXEMPLARS_HEAD}\n\n{prompts.exemplars()}" if v4 else None

    def task_of(b: Bundle) -> str | None:
        """The block a book-v3 or book-v4 revision is given, exactly as the run builds it."""
        return prompts.beats_task(b) if v4 else prompts.remark_task(b) if v3 else None

    def audit_rows(b: Bundle, *, new_version: bool, shown: dict[str, Any] | None, second: bool) -> None:
        """The R3 calls one chapter (or the main line) may cost: an audit of the version a run reviews, then up to
        r3_fix fix rounds (each a refine and a re-audit), weighted by how likely each is."""
        text = audit_mod.audit_input(b, version=1, headline="x" * 80, proof_md=_placeholder(chapter_chars), bar=bar)
        bound = _bound(audit_mod.instructions(remark=v3, beats=v4), text, max_out=a_max, effort=r3_effort,
                       region=AUDIT_REGION)
        audit_call = _call(b.chapter, "audit", bound, a_max, est.ratio, AUDIT_VISIBLE + r3[0], AUDIT_VISIBLE + r3[1])
        refine_text = prompts.refine_input(b, headline="x" * 80, markdown=_placeholder(chapter_chars),
                                           problems=["x" * 160] * 8, warnings=["x" * 80] * 5, version=1,
                                           earlier=["x" * 160] * 12, block=task_of(b))
        fix_call = _call(b.chapter, "fix", _bound(prompts.refine_instructions(), refine_text, max_out=max_out), max_out,
                         est.ratio, out_e, out_h)
        first, k0 = FLAG_RATE, 0
        if new_version:
            rows["audit"].add(audit_call)
        else:
            current = audit_for(shown_con, "main", row_sha(shown), source=provider) if shown and shown_con else None
            k0 = fix_round(shown) if shown else 0
            if current is None or (current["verdict"] == "faithful" and
                                   EFFORT_RANK.get(audit_effort(current), 0) < EFFORT_RANK.get(r3_effort, 0)):
                rows["audit"].add(audit_call)
            elif current["verdict"] == "faithful":
                rows["audit"].reusable += 1
                return
            else:
                rows["audit"].reusable += 1
                first = (1.0, 1.0, 1.0)  # its findings are known: the first fix round will be taken
        for share in _round_shares(first, max(0, r3_fix - k0)):
            rows["fix round"].add(fix_call, share)
            rows["fix round"].add(audit_call, share)
        if second:  # the version shown before this run may stay shown and get its own second opinion
            for share in [SECOND_OPINION] + _round_shares((SECOND_OPINION[0] * 0.4, SECOND_OPINION[1] * 0.7, 1.0),
                                                          r3_fix):
                rows["audit"].add(audit_call, share)
                if share is not SECOND_OPINION:
                    rows["fix round"].add(fix_call, share)

    try:
        facts = chapter_facts(con)
        wanted = set(chapters) if chapters else {f["chapter"] for f in facts}
        mathlib = MathlibIndex.load(data)
        main = next(x for x in facts if x["chapter"] == x["chapters"])
        consumers = key_consumers(con, main["pillar_id"])
        ml = load_mainline(mainline_file()) if (v2 or "mainline" in products) else None
        if "mainline" in products and ml is not None:
            mb = build_mainline_bundle(con, ml, profile=profile, mathlib=mathlib, facts=facts)
            if v3:
                mb = with_remark(con, mb, names_entry(rx, {d.name for d in mb.decls}), idea=rx.get("idea"))
            if v4:
                from eddie.decompile.weak_links import joints_for

                mb = with_joints(con, mb, joints_for(0), budget=MAINLINE_JOINT_BYTES)
            draft = _bound(prompts.draft_instructions(), prompts.draft_input(mb), max_out=max_out)
            refine = _bound(prompts.refine_instructions(), prompts.refine_input(
                mb, headline="x" * 80, markdown=_placeholder(chapter_chars), problems=["x" * 80] * 3,
                warnings=["x" * 80] * 5, version=1, block=task_of(mb)), max_out=max_out)
            for k in range(1, passes + 1):
                first = refine if v3 else draft  # book v3 revises the main line shown now
                rows["main line"].add(_call(0, "main line", first if k == 1 else refine, max_out, est.ratio, out_e, out_h))
            if "audit" in products:
                audit_rows(mb, new_version=True, shown=None, second=False)
        ml_row = latest_passing(shown_con, MAINLINE_SLUG, source=provider) if (v2 and shown_con is not None) else None
        for f in facts:
            if f["chapter"] not in wanted:
                continue
            b = build_bundle(con, f["slug"], profile=profile, mathlib=mathlib, facts=facts, consumers=consumers)
            bounds = dict(next(c for c in est.chapters if c["slug"] == f["slug"]))
            fp = prompts.fingerprint()
            block_known = False
            if v3:  # the bundle and the task exactly as the run builds them; the bound read from the real refine input
                b = with_remark(con, b, chapter_entry(rx, b.chapter))
                if v4:
                    from eddie.decompile.weak_links import joints_for

                    b = with_joints(con, b, joints_for(b.chapter))
                task = task_of(b)
                assert task is not None
                fp += (":y" if v4 else ":x") + hashlib.sha256(task.encode()).hexdigest()[:8]
                block_known = True
                bounds["refine_bound"] = _bound(prompts.refine_instructions(), prompts.refine_input(
                    b, headline="x" * 80, markdown=_placeholder(chapter_chars), problems=["x" * 80] * 3,
                    warnings=["x" * 80] * 5, version=1, block=task, earlier=["x" * 160] * 12), max_out=max_out)
            elif v2:
                if ml_row is not None and ml is not None:  # the block this run would give, exactly as the run builds it
                    block = prompts.mainline_block(ml_row["headline"], summary_mod._sections(ml_row["proof_md"]).get(
                        prompts.SECTIONS[0], ""), ml.get("roles", {}).get(str(b.chapter)))
                    fp += ":m" + hashlib.sha256(block.encode()).hexdigest()[:8]
                    block_known = "mainline" not in products  # a main line written by this run may change the block
            shown = latest_passing(shown_con, b.slug, source=provider) if shown_con is not None else None
            if "chapters" in products:
                for k in range(1, passes + 1):
                    key = f"dc:{b.slug}:{b.sha256[:12]}:{fp}:p{k}:{who}"
                    if (not v2 or block_known) and key in done:
                        rows["chapters"].reusable += 1
                        continue
                    bound = bounds["refine_bound"] if (k > 1 or v2) else bounds["draft_bound"]
                    rows["chapters"].add(_call(b.chapter, "chapter", bound, max_out, est.ratio, out_e, out_h))
            sha = row_sha(shown) if shown else None
            if "audit" in products and v3 and "chapters" not in products:
                # book v3 reviews only its own revisions: the newest passing one, as the run picks it (`candidate`);
                # an older version keeps the audit it has, and no second opinion is paid for
                cand = newest_passing(shown_con, b.slug, source=provider) if shown_con is not None else None
                cstats = (cand or {}).get("stats") or "{}"
                cstats = json.loads(cstats) if isinstance(cstats, str) else cstats
                if cand is not None and cstats.get("v4" if v4 else "remark"):
                    audit_rows(b, new_version=False, shown=cand, second=False)
                elif cand is not None:
                    rows["audit"].reusable += 1
            elif "audit" in products:
                new_version = "chapters" in products and not (shown is not None and f"proof_audits:{sha}" in shas
                                                              and not v2)
                audit_rows(b, new_version=new_version or (v3 and "chapters" in products), shown=shown,
                           second=v2 and not v3 and "chapters" in products)
            if "examples" in products and example_mod.applies(b):
                text = example_mod.example_input(b, version=1, headline="x" * 80, proof_md=_placeholder(chapter_chars),
                                                 facts=_facts_stub())
                bound = _bound(example_mod.instructions(), text, max_out=max_out)
                if sha and f"proof_examples:{sha}" in shas and "chapters" not in products and not v3:
                    rows["examples"].reusable += 1
                else:
                    call = _call(b.chapter, "example", bound, max_out, est.ratio, EXAMPLE_VISIBLE + est.reasoning[0],
                                 EXAMPLE_VISIBLE + est.reasoning[1])
                    rows["examples"].add(call)
                    rows["examples"].add(call, (0.0, 0.5, 1.0))  # its retry, when the first reply fails a check
        n = len(facts)
        view = summary_mod.remark_view(rx) if v3 else None
        extra = len(summary_mod.remark_text(view)) + n * 600 if view else 0  # the remark block and each chapter's lines
        if v4:  # each chapter's four beats and its HANDS TO line, a longer look at the main line, the weak links, the bar
            from eddie.decompile.weak_links import summary_block

            # only a chapter with a book-v4 revision can carry beats: the ones the database has, and the ones this
            # run revises (every chapter, when there is no database to ask)
            with_beats = n
            if shown_con is not None:
                try:
                    have = {r[0] for r in shown_con.execute(
                        "SELECT DISTINCT chapter FROM proof_chapters WHERE chapter > 0 AND stats LIKE '%\"v4\"%'")}
                    with_beats = len(have | (wanted if "chapters" in products else set()))
                except sqlite3.OperationalError:
                    with_beats = n
            extra += (with_beats * summary_mod.BEATS_CHARS + n * 200 + 2 * summary_mod.GOAL_CHARS + len(summary_block())
                      + len(bar or ""))
        text = "x" * (n * 2_900 + 2_000 + (4_000 if ml is not None else 0) + extra)
        sum_instr = (summary_mod.instructions_v4(n) if v4 else summary_mod.instructions_v3(n) if v3
                     else summary_mod.instructions(n, mainline=ml is not None))
        s_max = BEATS_MAX_OUTPUT[provider] if v4 else max_out
        sum_bound = _bound(sum_instr, text, max_out=s_max)
        sv = SUMMARY_VISIBLE + (SUMMARY_V3_EXTRA if v3 else 0) + (SUMMARY_V4_EXTRA if v4 else 0)
        sum_call = _call(0, "summary", sum_bound, s_max, est.ratio, sv + est.reasoning[0], sv + est.reasoning[1])
        if "summary" in products:
            rows["summary"].add(sum_call)
            rows["summary"].add(sum_call, (0.0, 0.5, 1.0))
        if "summary-audit" in products:
            a_text = "x" * (n * 2_900 + 2_000 + 4_000 + n * 700 + extra + (n * 400 if v3 else 0) + (n * 900 if v4 else 0))
            a_instr = (summary_audit_mod.instructions_v4(n) if v4 else summary_audit_mod.instructions_v3(n) if v3
                       else summary_audit_mod.instructions(n))
            a_bound = _bound(a_instr, a_text, max_out=a_max, effort=r3_effort, region=AUDIT_REGION)
            av = AUDIT_VISIBLE * 2 + (AUDIT_V3_EXTRA if v3 else 0) + (AUDIT_V4_EXTRA if v4 else 0)
            a_call = _call(0, "summary audit", a_bound, a_max, est.ratio, av + r3[0], av + r3[1])
            fix_call = _call(0, "summary fix", _bound(sum_instr, text + "x" * (n * 700 + 3_000 + (n * 400 if v3 else 0)
                                                                         + (n * 900 if v4 else 0)), max_out=s_max),
                             s_max, est.ratio, sv + est.reasoning[0], sv + est.reasoning[1])
            rows["summary audit"].add(a_call)
            for share in _round_shares(FLAG_RATE, r3_fix):
                rows["summary audit"].add(fix_call, share)
                rows["summary audit"].add(a_call, share)
    finally:
        con.close()
        if shown_con is not None:
            shown_con.close()
    if provider != "ember":  # a $0 provider: shadow prices only
        for r in rows.values():
            r.note = "$0 (shadow price shown)"
    spent = phase_spend_nano(settings.ledger_path, phase) if provider == "ember" else 0
    daily, lifetime = headroom(settings)
    return ProductForecast(provider=provider, rows=[r for r in rows.values() if r.calls or r.reusable],
                           phase_spent_nano=spent, cap_nano=cap_nano, committed_nano=est.committed_nano,
                           lifetime_headroom_nano=lifetime, daily_headroom_nano=daily, phase=phase)


def _facts_stub() -> Any:
    from eddie.decompile.facts import compute

    return compute()


def render_products(fc: ProductForecast) -> list[str]:
    paid = fc.provider == "ember"
    lines = [f"decompile forecast ({fc.provider}; nothing is sent and no key is read)",
             f"  {'product':<12} {'calls':>5} {'reused':>6} {'expected':>10} {'+15%':>10} {'high':>10} {'worst':>10}"]
    for r in fc.rows:
        lines.append(f"  {r.product:<12} {r.calls:>5} {r.reusable:>6} {usd(r.expected_nano):>10} "
                     f"{usd(int(r.expected_nano * (1 + RETRY_ALLOWANCE))):>10} {usd(r.high_nano):>10} {usd(r.worst_nano):>10}")
    lines.append(f"  {'total':<12} {sum(r.calls for r in fc.rows):>5} {sum(r.reusable for r in fc.rows):>6} "
                 f"{usd(fc.expected_nano):>10} {usd(fc.expected_with_retries_nano):>10} {usd(fc.high_nano):>10} "
                 f"{usd(fc.worst_nano):>10}")
    lines.append("  fix rounds: the first is weighted 40% (expected), 70% (high) or taken (worst) unless R3's findings are "
                 "already known; each later round half as likely; worst = every call at max_output with the input upper bound")
    if not paid:
        lines.append("  this provider costs $0: the figures are what Ember would have charged")
        return lines
    lines.append(f"  phase {fc.phase}: spent {usd(fc.phase_spent_nano)} so far; cap {usd(fc.cap_nano)}; "
                 f"left {usd(fc.remaining_nano)}")
    if fc.committed_nano is not None:
        lines.append(f"  ledger {usd(fc.committed_nano)} committed; lifetime headroom {usd(fc.lifetime_headroom_nano or 0)}; "
                     f"rolling 24 h headroom {usd(fc.daily_headroom_nano or 0)}")
    hold, product = fc.largest_hold
    if fc.refusal:
        lines.append(f"  REFUSED: {fc.refusal}")
    else:
        held = f"; the largest call holds {usd(hold)} ({product}) while it runs" if hold else "; nothing to send"
        lines.append(f"  FITS: expected + 15% = {usd(fc.expected_with_retries_nano)} against {usd(fc.remaining_nano)} "
                     f"left (high {usd(fc.high_nano)}){held}")
    admit = fc.admit_all_nano
    if admit > fc.remaining_nano:
        cent = NANO_PER_USD // 100
        need = -(-(fc.phase_spent_nano + admit) // cent) * cent
        lines.append("  with every call sent at its high cost (every fix round and retry taken), the cap would stop the "
                     f"run partway; --max-spend-usd {need / NANO_PER_USD:.2f} admits them all")
    return lines
