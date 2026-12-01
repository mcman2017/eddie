"""The `decompile` phase: chapters, then R3's audit and its fix round, worked examples and the summary.

Every model call goes through `RunContext.call_slot`, so a resumed run reuses a settled answer
instead of paying again; strikes, `--max-minutes` and `--max-calls` apply, and an Ember run is held
to the one phase budget (`--max-spend-usd`). Products run in this order, each on the chapter version
that is shown at that moment and was written by the same source as the run:

    mainline → chapters → audit (→ up to --r3-fix fix rounds, each re-audited) → examples → summary → summary-audit

The main line (chapter 0, slug `main-line`) is the chain of results from the theta lifts to the Riemann
hypothesis, built from `data/index/landscape/mainline.json`; in phase `book-v2` every chapter is revised
with the audited main line in its input, and the summary is written around it.

Each pass stores a new version whatever happens: `passing` when every check passed, `failed` (with
its problems) otherwise; a failed version is never shown. Step keys carry the product, who answers
(the provider, and for gemma4 the model and its reasoning setting), the product's own prompt
fingerprint and the content hash of its input, never a row id: a mock step can never stand in for an
Ember one, and a changed input starts a fresh step.

On a paid run two breakers stop spending on something that is not working: three chapters in a row
with no passing version stop the run, and two replies in a row that fail a product's checks stop
that product (its first chapter is the canary).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from typing import Any

from eddie.decompile import audit as audit_mod
from eddie.decompile import example as example_mod
from eddie.decompile import prompts
from eddie.decompile import summary as summary_mod
from eddie.decompile import summary_audit as summary_audit_mod
from eddie.decompile.bundle import (
    MAINLINE_SLUG,
    Bundle,
    build_bundle,
    build_mainline_bundle,
    key_consumers,
    with_joints,
    with_remark,
)
from eddie.decompile.checks import (
    CheckReport,
    KatexChecker,
    KatexUnavailable,
    beats_problems,
    check_doc,
)
from eddie.decompile.facts import compute as compute_facts
from eddie.decompile.latex import escape_text_underscores
from eddie.decompile.mathlib import MathlibIndex
from eddie.decompile.parse import SECTIONS as CHAPTER_SECTIONS
from eddie.decompile.parse import ProofDoc, parse_reply
from eddie.decompile.phases import is_book, uses_beats, uses_remark
from eddie.decompile.provider import canonical, provider_of, slot_tag, source_of
from eddie.decompile.store import (
    EFFORT_RANK,
    ProofStore,
    Version,
    audit_effort,
    audit_for,
    latest_passing,
    newest_passing,
    passes_today,
    recheck,
    row_sha,
    summary_audit_for,
    summary_sha,
    version_row,
)
from eddie.decompile.tags import normalize, resolver, untag_unquoted
from eddie.pipeline.calls import TEXT, text_part
from eddie.planner.chapters import chapter_facts

REGION = "R4.consolidator"
AUDIT_REGION = "R3.arbiter"
MAX_OUTPUT = {"gemma4": 8_192, "ember": 16_384, "mock": 8_192}
REMARK_MAX_OUTPUT = {"gemma4": 8_192, "ember": 20_480, "mock": 8_192}  # book v3: a revision for readers runs longer
BEATS_MAX_OUTPUT = {"gemma4": 8_192, "ember": 28_672, "mock": 8_192}  # book v4: the summary's 20 steps in four beats
AUDIT_MAX_OUTPUT = {"gemma4": 8_192, "ember": 32_768, "mock": 8_192}
EFFORT = {"gemma4": "medium", "ember": "high", "mock": "high"}
AUDIT_EFFORT = "high"  # the default; R3 allows high|xhigh|max (--r3-effort); an xhigh reply cut off is retried at high
AUDIT_EFFORTS = ("high", "xhigh")
MAX_FIX_ROUNDS = 3  # --r3-fix: fix rounds behind a version at most (its lineage's, counted across runs)
EARLIER_FINDINGS = 25  # earlier R3 findings a fix is reminded of, at most
CAP_MARGIN = 300  # an answer this close to the output cap is treated as cut off
LOCAL_CONTEXT = 32_768  # the gateway's num_ctx for its chat model: prompt and answer share it
PRODUCTS = ("mainline", "chapters", "audit", "examples", "summary", "summary-audit")
DEFAULT_PRODUCTS = ("chapters", "audit", "examples", "summary")
CHAPTER_BREAKER = 3  # paid runs: chapters in a row with no passing version stop the run
PRODUCT_BREAKER = 2  # paid runs: replies in a row that fail a product's checks stop that product
STORE_PROVIDER = {"gemma4": "local", "ember": "ember", "mock": "mock"}
RETRY_NOTE = "\n\nYOUR PREVIOUS REPLY FAILED THESE CHECKS; write it again, fixing every one:\n"


def choose_chapters(facts: list[dict[str, Any]], chapters: tuple[int, ...] | None, only: str | None) -> list[dict[str, Any]]:
    if only:
        picked = [f for f in facts if f["slug"] == only]
    elif chapters:
        wanted = set(chapters)
        picked = [f for f in facts if f["chapter"] in wanted]
        missing = wanted - {f["chapter"] for f in picked}
        if missing:
            raise ValueError(f"no chapter {sorted(missing)} (there are {len(facts)})")
    else:
        picked = list(facts)
    order = {c: i for i, c in enumerate(chapters or ())}
    return sorted(picked, key=lambda f: order.get(f["chapter"], f["chapter"] + 1000))


def bundles_for(ctx: Any, *, profile: str, mathlib: MathlibIndex | None) -> tuple[list[Bundle], list[dict[str, Any]]]:
    con = ctx.cone()
    try:
        facts = chapter_facts(con)
        picked = choose_chapters(facts, ctx.opts.chapters, ctx.opts.only)
        consumers = None
        out = []
        for f in picked:
            if consumers is None and f["live"] > 40:
                main = next(x for x in facts if x["chapter"] == x["chapters"])
                consumers = key_consumers(con, main["pillar_id"])
            out.append(build_bundle(con, f["slug"], profile=profile, mathlib=mathlib, facts=facts, consumers=consumers))
        return out, facts
    finally:
        con.close()


def products_for(opts: Any) -> tuple[str, ...]:
    """`--products` as given; by default every product, but the summary only on a run over all chapters
    (a summary written from a few chapters would be paid for again by the next full run)."""
    if opts.products:
        return tuple(opts.products)
    if opts.chapters or opts.only:
        return tuple(p for p in DEFAULT_PRODUCTS if p != "summary")
    return DEFAULT_PRODUCTS


def _cut_off(res: Any, max_out: int) -> bool:
    if res.status == "incomplete":
        return True
    usage = res.response.usage if res.response is not None else None
    return bool(usage and usage.output_tokens >= max_out - CAP_MARGIN)


def _sha(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _model(ctx: Any, res: Any) -> str | None:
    if ctx.gateway.backend == "mock":
        return "mock"
    if res.response is not None and res.response.model:
        return res.response.model
    if ctx.gateway.backend == "dgx":
        return ctx.settings.dgx_text_model
    return None


def _usage(res: Any) -> dict[str, Any]:
    resp = res.response
    usage = resp.usage if resp is not None else None
    return {"input_tokens": usage.input_tokens if usage else None, "output_tokens": usage.output_tokens if usage else None,
            "reasoning_tokens": usage.reasoning_tokens if usage else None, "cost_nano": res.cost_nano,
            "shadow_nano": resp.shadow_nano if resp else 0, "latency_ms": resp.latency_ms if resp else None}


def fix_round(row: dict[str, Any]) -> int:
    """How many R3 fix rounds stand behind a chapter version: 0 for a draft or a refine pass. A fix records its
    round in its stats; a fix written before rounds were recorded is round 1."""
    stats = row.get("stats")
    if isinstance(stats, str):
        try:
            stats = json.loads(stats or "{}")
        except ValueError:
            stats = {}
    k = (stats or {}).get("fix_round")
    if isinstance(k, int):
        return k
    return 1 if ":fix:" in (row.get("step_key") or "") else 0


def effort_tag(effort: str) -> str:
    """The part of an audit's step key naming its effort (none for high, so older keys stay valid)."""
    return "" if effort == AUDIT_EFFORT else f":e={effort}"


def mainline_file() -> Any:
    """The $0 main line (`make mainline`), beside the rest of the landscape."""
    from eddie import paths

    return paths.landscape_dir() / "mainline.json"


class Decompiler:
    """One run's products, sharing the store, the provider and the paid-run breakers."""

    def __init__(self, ctx: Any, store: ProofStore, *, provider: str, katex: KatexChecker | None) -> None:
        self.ctx = ctx
        self.store = store
        self.provider = provider
        self.source = provider  # what this run's rows must say: gemma4 | ember | mock
        self.katex = katex
        self.paid = provider == "ember"
        self.fails: dict[str, int] = {}
        self.stopped: set[str] = set()
        self._known: dict[str, bool] = {}
        self.r3_effort = getattr(ctx.opts, "r3_effort", AUDIT_EFFORT) or AUDIT_EFFORT
        self.ml_data: dict[str, Any] | None = None  # data/index/landscape/mainline.json, when the run uses the main line
        self.ml_row: dict[str, Any] | None = None  # the shown main-line version (chapter 0) this run builds on
        self.block_for: dict[str, str] = {}  # slug -> the block a book chapter is given (v2: main line; v3: the task)
        self.ml_tag: dict[str, str] = {}  # slug -> ":m<hash>" (v2) or ":x<hash>" (v3) of that block (in its step keys)
        self.block_kind = "mainline"  # book v2; "remark" in book v3 and book v4
        self.rx_data: dict[str, Any] | None = None  # book v3: data/index/landscape/remark_crosswalk.json
        self.beats = False  # book v4: the block is the four-beat task with the chapter's weak links

    def known(self, name: str) -> bool:
        """Whether the archive declares `name` (the index, read-only; answers are kept for the run)."""
        if name not in self._known:
            index = self.ctx.paths.index
            con = sqlite3.connect(f"file:{index}?mode=ro", uri=True)
            try:
                self._known[name] = con.execute("SELECT 1 FROM decls WHERE full_name = ? LIMIT 1", (name,)).fetchone() is not None
            finally:
                con.close()
        return self._known[name]

    # --- plumbing ---------------------------------------------------------------------------------

    def tag(self, effort: str) -> str:
        return slot_tag(self.provider, self.ctx.settings, effort)

    def answered_by(self, res: Any) -> tuple[str, str | None]:
        """The source a reply really came from (its backend), which must be this run's."""
        from eddie.pipeline.orchestrator import StepFailed, StopRun

        if res.response is None:
            raise StepFailed("a reply without a response cannot be stored")
        model = _model(self.ctx, res)
        source = source_of(res.response.backend, model)
        if source != self.source:
            raise StopRun(f"a {source} reply in a {self.source} run: refusing to store it under the wrong label", hard=True)
        return source, model

    def note_reply(self, product: str, ok: bool) -> None:
        # every reply's outcome goes into the run's summary: a run made of micro-batches (each one a new process)
        # counts its breakers across them, which this object's own counters cannot do
        outcomes = getattr(self.ctx, "outcomes", None)
        if outcomes is not None:
            outcomes.append({"product": product, "ok": bool(ok)})
        if not self.paid:
            return
        self.fails[product] = 0 if ok else self.fails.get(product, 0) + 1
        if self.fails[product] >= PRODUCT_BREAKER and product not in self.stopped:
            self.stopped.add(product)
            if outcomes is not None:
                outcomes.append({"product": product, "breaker": True})
            self.ctx.log(f"{product}: {self.fails[product]} replies in a row failed their checks; this product stops for "
                         "the run (nothing more is spent on it)")

    async def shown(self, slug: str) -> dict[str, Any] | None:
        """The chapter version shown right now, among this run's own source."""
        def read() -> dict[str, Any] | None:
            con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                return latest_passing(con, slug, source=self.source)
            finally:
                con.close()

        return await self.ctx.write(read)

    async def step(self, key: str, kind: str, slug: str | None) -> Any:
        ctx = self.ctx
        return await ctx.write(lambda: ctx.store.ensure_step(phase=ctx.opts.phase, step_key=key, tag=key, kind=kind,
                                                             pillar_slug=slug, source=ctx.source))

    async def mark(self, key: str, status: str, result: dict | None = None, error: str | None = None) -> None:
        ctx = self.ctx
        await ctx.write(lambda: ctx.store.mark_step(key, status, result=result, error=error))

    def local_context(self, res: Any, max_out: int, problems: list[str]) -> None:
        used = res.response.usage.input_tokens if res.response is not None else 0
        if self.provider == "gemma4" and used + max_out > LOCAL_CONTEXT:
            problems.insert(0, f"the prompt ({used:,} tokens) and the answer cap no longer fit the local model's "
                               f"{LOCAL_CONTEXT:,}-token context: the server may have cut the prompt")

    def _call_row(self, res: Any, *, key: str, source: str, model: str | None, cut: bool, prompt_version: str) -> dict[str, Any]:
        resp = res.response
        return {"source": source, "provider": STORE_PROVIDER[self.provider], "backend": resp.backend if resp else self.provider,
                "model": model, "step_key": key, "call_id": res.call_id, "response_id": res.response_id,
                "finish": "length" if cut else (resp.status if resp else None), **_usage(res), "prompt_version": prompt_version}

    # --- chapters ---------------------------------------------------------------------------------

    async def write_version(self, bundle: Bundle, *, key: str, pass_: int, prev: Version | None,
                            extra: list[str] | None = None, earlier: list[str] | None = None,
                            stats_extra: dict[str, Any] | None = None) -> Version:
        """One pass of a chapter (a draft, or a refine of `prev` told its problems), with one tighter retry
        when the reply is cut off at the output cap. Raises StepFailed when the call fails."""
        ctx = self.ctx
        block = self.block_for.get(bundle.slug)
        remark = bool(block) and self.block_kind == "remark"
        max_out = (REMARK_MAX_OUTPUT if remark else MAX_OUTPUT)[self.provider]
        effort = EFFORT[self.provider]
        refine = prev is not None
        version: Version | None = None
        for attempt in range(2):
            instructions = prompts.refine_instructions() if refine else prompts.draft_instructions()
            if refine:
                assert prev is not None
                # today's problems too: a resumed version was checked by the rules of its own day
                problems = list(dict.fromkeys((extra or []) + prev.problems + recheck(prev.headline, prev.proof_md, bundle)))
                text = prompts.refine_input(bundle, headline=prev.headline, markdown=prev.proof_md, problems=problems,
                                            warnings=prev.warnings, version=prev.version, block=block, earlier=earlier)
            else:
                text = prompts.draft_input(bundle, block=block)
            if attempt:
                text += prompts.TIGHT
            what = "the main line" if bundle.slug == MAINLINE_SLUG else f"chapter {bundle.chapter}"
            await ctx.activity(REGION, None, f"decompiling {what}, pass {pass_}")
            res = await ctx.call_slot(f"{key}:call{attempt}", region=REGION, effort=effort, max_output=max_out,
                                      instructions=instructions, parts=[text_part(text)], schema=TEXT)
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            doc = parse_reply(res.text or "", refine=refine)
            if refine and prev is not None and prev.headline and doc.headline is None and doc.sections and \
                    "no HEADLINE: line" in doc.problems:
                doc.headline = prev.headline  # the refine was told to keep what is right
                doc.problems.remove("no HEADLINE: line")
                doc.warnings.append(f"the reply had no headline; version {prev.version}'s was kept")
            table = resolver(bundle)
            fixed = escaped = untagged = 0
            for i, (title, body) in enumerate(doc.sections):
                body, n = normalize(body, table)
                body, u = untag_unquoted(body, bundle.names, self.known)
                body, e = escape_text_underscores(body)
                doc.sections[i] = (title, body)
                fixed += n
                escaped += e
                untagged += u
            if fixed:
                doc.warnings.append(f"{fixed} [[lean:…]] tags written as labels or short names were rewritten to full names")
            if untagged:
                doc.warnings.append(f"{untagged} tags named archive declarations this chapter's source does not quote; they "
                                    "are plain names now (cite only declarations of the source)")
            if escaped:
                doc.warnings.append(f"{escaped} underscores inside \\text{{…}} were escaped (keep Lean names in tags)")
            report = check_doc(doc, bundle, katex=self.katex, require_katex=ctx.opts.katex)
            if self.beats and block:  # book v4's own check: it runs here only, so no stored version is ever rechecked by it
                goal = next((body for title, body in doc.sections if title == CHAPTER_SECTIONS[0]), "")
                report.problems += beats_problems(goal)
            if cut:
                report.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, report.problems)
            if stats_extra:
                report.stats.update(stats_extra)
            if block:
                report.stats["remark" if remark else "mainline"] = self.ml_tag.get(bundle.slug, "")[2:]
                if self.beats:
                    report.stats["v4"] = self.ml_tag.get(bundle.slug, "")[2:]
            version = await ctx.write(lambda doc=doc, report=report, res=res, cut=cut, source=source, model=model:
                                      self._store_version(bundle, doc, report, res, key=key, pass_=pass_, source=source,
                                                          model=model, cut=cut))
            # no product breaker here: a failing draft that a refine fixes is how chapters are written; chapters
            # stop on their own rule (CHAPTER_BREAKER chapters in a row with nothing passing)
            usage = res.response.usage if res.response is not None else None
            ctx.log(f"{what} pass {pass_}{' (tight retry)' if attempt else ''}: version {version.version} "
                    f"{version.status}, {report.stats.get('words', 0)} words, {report.stats.get('formulas', 0)} formulas, "
                    f"{report.stats.get('tags', 0)} tags, {len(report.problems)} problems, {len(report.warnings)} warnings, "
                    f"in {usage.input_tokens if usage else '?'} / out {usage.output_tokens if usage else '?'} tokens")
            for p in report.problems[:6]:
                ctx.log(f"    problem: {p}")
            if cut and attempt == 0:
                continue
            break
        assert version is not None
        return version

    def _store_version(self, bundle: Bundle, doc: ProofDoc, report: CheckReport, res: Any, *, key: str, pass_: int,
                       source: str, model: str | None, cut: bool) -> Version:
        row = self._call_row(res, key=key, source=source, model=model, cut=cut, prompt_version=prompts.DECOMPILE_VERSION)
        return self.store.add_version(
            slug=bundle.slug, chapter=bundle.chapter, title=bundle.title, pass_=pass_,
            status="passing" if report.ok else "failed", headline=doc.headline, proof_md=doc.markdown, review_md=doc.review,
            problems=report.problems, warnings=report.warnings, stats=report.stats, bundle_sha256=bundle.sha256, **row)

    def fingerprint(self, bundle: Bundle) -> str:
        """The prompt part of a chapter's step keys: the instructions' fingerprint, plus what this bundle's input
        adds (the main line's task for chapter 0; the main-line block, by hash, for a book-v2 chapter)."""
        fp = prompts.fingerprint()
        if bundle.slug == MAINLINE_SLUG:
            fp += ":ml" + hashlib.sha256(prompts.MAINLINE_TASK.encode()).hexdigest()[:6]
        return fp + self.ml_tag.get(bundle.slug, "")

    async def chapter(self, bundle: Bundle) -> Version | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx, opts = self.ctx, self.ctx.opts
        slug, bkey, fp = bundle.slug, bundle.sha256[:12], self.fingerprint(bundle)
        who = self.tag(EFFORT[self.provider])
        prev: Version | None = None
        best: Version | None = None
        earlier: list[str] | None = None
        if slug in self.block_for:
            # book v2: the first pass revises the version shown now (what R3 has read) rather than starting again
            shown = await self.shown(slug)
            if shown is not None:
                prev = self.as_version(shown)
                earlier = await self.earlier_findings(slug, exclude=None)
        for k in range(1, opts.passes + 1):
            key = f"dc:{slug}:{bkey}:{fp}:p{k}:{who}"
            step = await self.step(key, "decompile", slug)
            if step["status"] == "done":
                done = await ctx.write(lambda key=key: self.store.by_step(key, source=self.source))
                if done is not None:
                    prev = done if done.proof_md.strip() else prev
                    if passes_today(done.status, done.problems, done.headline, done.proof_md, bundle):
                        best = done  # resumed: it passes today's checks
                    continue
            try:
                version = await self.write_version(bundle, key=key, pass_=k, prev=prev, earlier=earlier if k == 1 else None)
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"chapter {bundle.chapter} pass {k}: the call failed ({exc})")
                return best
            await self.mark(key, "done", {"version": version.version, "status": version.status, "problems": len(version.problems)})
            if version.proof_md.strip():  # a reply cut off before any chapter text is no draft to refine
                prev = version
            if version.status == "passing":
                best = version
        if best is None:
            ctx.log(f"chapter {bundle.chapter}: no version passed every check; nothing will be shown for it")
        else:
            ctx.log(f"chapter {bundle.chapter}: version {best.version} is the newest that passes (R3 decides what is shown)")
        return best

    @staticmethod
    def as_version(row: dict[str, Any]) -> Version:
        return Version(row["id"], row["pillar_slug"], row["version"], row["pass"], row["status"], row["headline"],
                       row["proof_md"], json.loads(row["problems"]), json.loads(row["warnings"]), row["source"],
                       row["bundle_sha256"])

    # --- R3 audit and its fix rounds -----------------------------------------------------------------

    async def audit(self, bundle: Bundle, row: dict[str, Any], *, round_: int, effort: str | None = None) -> dict[str, Any] | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        effort = effort or AUDIT_EFFORT
        sha = row_sha(row)
        key = (f"au:{bundle.slug}:{sha[:16]}:{audit_mod.fingerprint(remark=self.v3, beats=self.beats)}:r{round_}:"
               f"{self.tag(AUDIT_EFFORT)}{effort_tag(effort)}")
        step = await self.step(key, "audit", bundle.slug)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="proof_audits"))
            if done is not None and done["status"] == "failed":
                again = audit_mod.reread(done, bundle, self.known)  # today's parser may read the same notes cleanly ($0)
                if again is not None:
                    done = await ctx.write(lambda d=done, a=again: self.store.reread_audit(
                        d["id"], items=a.items, note="read again with today's parser: it now passes ($0, notes unchanged)"
                        + ("; " + "; ".join(a.warnings) if a.warnings else "")))
                    ctx.log(f"chapter {bundle.chapter} audit (round {round_}): the stored reply passes today's parser "
                            f"({done['verdict']}, {len(again.items)} items); nothing was sent")
            if done is not None:
                return done
        max_out = AUDIT_MAX_OUTPUT[self.provider]
        bar = f"{prompts.EXEMPLARS_HEAD}\n\n{prompts.exemplars()}" if self.beats else None
        base = audit_mod.audit_input(bundle, version=row["version"], headline=row["headline"], proof_md=row["proof_md"],
                                     bar=bar)
        stored = None
        problems: list[str] = []
        sent = effort
        for attempt in range(2):
            if "audit" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(AUDIT_REGION, None, f"auditing chapter {bundle.chapter}")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=AUDIT_REGION, effort=sent, max_output=max_out,
                                          instructions=audit_mod.instructions(remark=self.v3, beats=self.beats),
                                          parts=[text_part(text)], schema=TEXT, summary="concise")
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"chapter {bundle.chapter} audit: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            notes, untagged = audit_mod.untag_outside(normalize(res.text or "", resolver(bundle))[0], bundle, self.known)
            doc = audit_mod.parse_audit(notes)
            doc.warnings += untagged
            doc = audit_mod.check_audit(doc, bundle)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            rec = {"pillar_slug": bundle.slug, "chapter": bundle.chapter, "chapter_version": row["version"], "chapter_sha": sha,
                   "round": round_, "status": "failed" if doc.problems else "passing", "verdict": doc.verdict,
                   "notes_md": doc.notes_md, "items": doc.items, "problems": doc.problems, "warnings": doc.warnings,
                   **self._call_row(res, key=key, source=source, model=model, cut=cut,
                                    prompt_version=audit_mod.prompt_version(remark=self.v3, beats=self.beats))}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("proof_audits", rec))
            self.note_reply("audit", not doc.problems)
            ctx.log(f"chapter {bundle.chapter} audit (round {round_}, {sent}) of version {row['version']}: "
                    f"{doc.verdict or 'no verdict'}, {len(doc.items)} items, {len(doc.problems)} problems")
            for p in doc.problems[:4]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
            if cut and sent != AUDIT_EFFORT:
                sent = AUDIT_EFFORT  # an xhigh reply that ran out of room: once more at high, which thinks less
        await self.mark(key, "done", {"verdict": stored["verdict"] if stored else None,
                                      "status": stored["status"] if stored else None})
        return stored

    async def newest_audit(self, row: dict[str, Any]) -> dict[str, Any] | None:
        def read() -> dict[str, Any] | None:
            con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                return audit_for(con, "main", row_sha(row), source=self.source)
            finally:
                con.close()

        return await self.ctx.write(read)

    async def earlier_findings(self, slug: str, *, exclude: dict[str, Any] | None) -> list[str]:
        """Every R3 finding on any version of this chapter (oldest first, without repeats), except those of
        `exclude` (the audit a fix is answering, whose findings it gets as problems)."""
        def read() -> list[str]:
            con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                rows = con.execute("SELECT id, items FROM proof_audits WHERE pillar_slug = ? AND status = 'passing' AND "
                                   "source = ? ORDER BY id", (slug, self.source)).fetchall()
            finally:
                con.close()
            out: list[str] = []
            for r in rows:
                if exclude is not None and r["id"] == exclude["id"]:
                    continue
                out += audit_mod.fix_problems(json.loads(r["items"] or "[]"))
            return list(dict.fromkeys(out))[-EARLIER_FINDINGS:]

        return await self.ctx.write(read)

    async def fix(self, bundle: Bundle, row: dict[str, Any], audit_row: dict[str, Any], *, round_: int = 1,
                  earlier: list[str] | None = None) -> Version | None:
        """One more R4 refine of the audited version, told R3's findings (and reminded of every earlier one).
        Its version records the fix round; the next round, if any, answers the re-audit of this one."""
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        findings = audit_mod.fix_problems(json.loads(audit_row["items"]) if isinstance(audit_row["items"], str)
                                          else audit_row["items"])
        if not findings:
            return None
        asha = _sha(audit_row["verdict"] or "", audit_row["notes_md"])
        key = (f"dc:{bundle.slug}:{bundle.sha256[:12]}:{self.fingerprint(bundle)}:fix:{row_sha(row)[:12]}:{asha[:12]}:"
               f"{self.tag(EFFORT[self.provider])}")
        step = await self.step(key, "decompile", bundle.slug)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source))
            if done is not None:
                return done
        prev = self.as_version(row)
        kept = [e for e in (earlier or []) if e not in findings] or None
        try:
            version = await self.write_version(bundle, key=key, pass_=ctx.opts.passes + round_, prev=prev, extra=findings,
                                               earlier=kept, stats_extra={"fix_round": round_})
        except StepFailed as exc:
            await self.mark(key, "failed", error=str(exc))
            ctx.log(f"chapter {bundle.chapter} fix round {round_}: the call failed ({exc})")
            return None
        await self.mark(key, "done", {"version": version.version, "status": version.status})
        ctx.log(f"chapter {bundle.chapter} fix round {round_} after R3: version {version.version} {version.status}")
        return version

    async def review(self, bundle: Bundle, row: dict[str, Any]) -> dict[str, Any]:
        """R3 on one version, then fix rounds while it is not faithful, up to --r3-fix rounds in the version's
        lineage (counted across runs, so a re-run never fixes more). An audit already stored for the version is
        used as is, unless it is faithful at a lower effort than this run asks for (a second opinion). Returns the
        last version reviewed."""
        ctx, effort = self.ctx, self.r3_effort
        current = await self.newest_audit(row)
        if current is None or (current["verdict"] == "faithful" and
                               EFFORT_RANK.get(audit_effort(current), 0) < EFFORT_RANK.get(effort, 0)):
            current = await self.audit(bundle, row, round_=2 if fix_round(row) else 1, effort=effort)
        k = fix_round(row)
        while (current is not None and current["status"] == "passing" and current["verdict"] != "faithful"
               and k < ctx.opts.r3_fix and not ctx.stopping and "audit" not in self.stopped):
            earlier = await self.earlier_findings(bundle.slug, exclude=current)
            fixed = await self.fix(bundle, row, current, round_=k + 1, earlier=earlier)
            if fixed is None or fixed.status != "passing" or ctx.stopping:
                break
            got = await ctx.write(lambda fid=fixed.id: self._row(fid))
            if got is None or row_sha(got) == row_sha(row) or fix_round(got) <= k:
                # the fix wrote the same chapter again (or nothing new): its audit would be the same answer, so stop
                ctx.log(f"chapter {bundle.chapter}: fix round {k + 1} changed nothing; R3's notes stand as they are")
                break
            row = got
            k = fix_round(row)
            current = await self.audit(bundle, row, round_=2, effort=effort)
        return row

    def _row(self, row_id: int) -> dict[str, Any] | None:
        con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            return version_row(con, row_id)
        finally:
            con.close()

    async def candidate(self, slug: str) -> dict[str, Any] | None:
        def read() -> dict[str, Any] | None:
            con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                return newest_passing(con, slug, source=self.source)
            finally:
                con.close()

        return await self.ctx.write(read)

    async def audit_loop(self, bundle: Bundle) -> None:
        """R3 on the newest passing version (a revision waits for its audit before it can be shown), then on the
        version shown, if that is another one (a second opinion, or the fix rounds it is still owed). Book v3 and
        book v4 audit only their own revisions: an older version keeps the audit it has (no second opinion is paid for)."""
        cand = await self.candidate(bundle.slug)
        if cand is None:
            self.ctx.log(f"chapter {bundle.chapter}: no {self.provider} version to audit")
            return
        if self.block_kind == "remark":
            stats = cand.get("stats")
            stats = json.loads(stats or "{}") if isinstance(stats, str) else (stats or {})
            mark, book = ("v4", "book-v4") if self.beats else ("remark", "book-v3")
            if not stats.get(mark):
                self.ctx.log(f"chapter {bundle.chapter}: no {book} version passed its checks; version "
                             f"{cand['version']} keeps the audit it has")
                return
            await self.review(bundle, cand)
            return
        await self.review(bundle, cand)
        if self.ctx.stopping or "audit" in self.stopped:
            return
        shown = await self.shown(bundle.slug)
        if shown is not None and row_sha(shown) != row_sha(cand):
            await self.review(bundle, shown)

    # --- the main line (chapter 0) and the book-v2 blocks -----------------------------------------------

    async def use_mainline(self, facts: list[dict[str, Any]], bundles: list[Bundle]) -> bool:
        """Give every chapter bundle of this run the shown main line as its block (book v2). False when there is
        no main line to give (none written, or none passing)."""
        if self.ml_data is None:
            return False
        row = await self.shown(MAINLINE_SLUG)
        if row is None:
            return False
        self.ml_row = row
        secs = summary_mod._sections(row["proof_md"])
        goal = secs.get(CHAPTER_SECTIONS[0], "")
        roles = self.ml_data.get("roles", {})
        for b in bundles:
            if b.slug == MAINLINE_SLUG:
                continue
            block = prompts.mainline_block(row["headline"], goal, roles.get(str(b.chapter)))
            self.block_for[b.slug] = block
            self.ml_tag[b.slug] = ":m" + hashlib.sha256(block.encode()).hexdigest()[:8]
        return True

    def use_remark(self, bundles: list[Bundle]) -> None:
        """Book v3: give every bundle of this run (chapters and the main line) the reader-first task as its block;
        each first pass revises the version shown now. Book v4 gives the four-beat task with the bundle's weak
        links instead (its step keys carry ":y")."""
        self.block_kind = "remark"
        for b in bundles:
            block = prompts.beats_task(b) if self.beats else prompts.remark_task(b)
            self.block_for[b.slug] = block
            self.ml_tag[b.slug] = (":y" if self.beats else ":x") + hashlib.sha256(block.encode()).hexdigest()[:8]

    # --- worked examples ----------------------------------------------------------------------------
    async def example(self, bundle: Bundle, row: dict[str, Any]) -> dict[str, Any] | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        facts = compute_facts()
        sha = row_sha(row)
        effort = EFFORT[self.provider]
        key = f"ex:{bundle.slug}:{sha[:16]}:{facts.sha[:12]}:{example_mod.fingerprint()}:{self.tag(effort)}"
        step = await self.step(key, "example", bundle.slug)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="proof_examples"))
            if done is not None:
                return done
        max_out = MAX_OUTPUT[self.provider]
        base = example_mod.example_input(bundle, version=row["version"], headline=row["headline"], proof_md=row["proof_md"],
                                         facts=facts)
        stored = None
        problems: list[str] = []
        for attempt in range(2):
            if "examples" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(REGION, None, f"working an example for chapter {bundle.chapter}")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=REGION, effort=effort, max_output=max_out,
                                          instructions=example_mod.instructions(), parts=[text_part(text)], schema=TEXT)
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"chapter {bundle.chapter} example: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            raw = escape_text_underscores(normalize(res.text or "", resolver(bundle))[0])[0]
            doc = example_mod.check_example(example_mod.parse_example(raw), bundle, facts, katex=self.katex,
                                            require_katex=ctx.opts.katex)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            rec = {"pillar_slug": bundle.slug, "chapter": bundle.chapter, "chapter_version": row["version"], "chapter_sha": sha,
                   "facts_sha": facts.sha, "status": "failed" if doc.problems else "passing", "title": doc.title,
                   "example_md": doc.markdown, "problems": doc.problems, "warnings": doc.warnings, "stats": doc.stats,
                   **self._call_row(res, key=key, source=source, model=model, cut=cut,
                                    prompt_version=example_mod.EXAMPLE_VERSION)}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("proof_examples", rec))
            self.note_reply("examples", not doc.problems)
            ctx.log(f"chapter {bundle.chapter} worked example for version {row['version']}: "
                    f"{'passing' if not doc.problems else 'failed'}, {doc.stats.get('words', 0)} words, "
                    f"{len(doc.problems)} problems")
            for p in doc.problems[:4]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
        await self.mark(key, "done", {"status": stored["status"] if stored else None})
        return stored

    # --- the summary and its R3 audit ---------------------------------------------------------------

    @property
    def v3(self) -> bool:
        return self.block_kind == "remark"

    def remark_view(self) -> dict[str, Any] | None:
        return summary_mod.remark_view(self.rx_data) if self.v3 else None

    async def summary_inputs(self, facts: list[dict[str, Any]]) -> tuple[list[Any], dict[str, Any] | None]:
        shown = {}
        for f in facts:
            row = await self.shown(f["slug"])
            if row is not None:
                shown[f["slug"]] = row
        atlas = await asyncio.to_thread(atlas_headlines, self.ctx.settings.data_dir / "state" / "eddie_artifacts.sqlite")
        inputs = summary_mod.gather(facts, shown, atlas, beats=self.beats, line=self.ml_data if self.beats else None)
        ml = None
        if self.ml_data is not None:
            row = await self.shown(MAINLINE_SLUG)
            if row is not None:  # book v4: the main line's Goal carries its four beats, so read twice as much of it
                chars = summary_mod.GOAL_CHARS * (4 if self.beats else 2)
                ml = summary_mod.mainline_input(row, self.ml_data.get("roles", {}), chars=chars, names=self.beats)
        return inputs, ml

    def weak_sha(self) -> str | None:
        """Book v4: the identity of the weak-link list and the four classical proofs the summary is told."""
        if not self.beats:
            return None
        from eddie.decompile.weak_links import sha

        return sha() + ":" + hashlib.sha256(prompts.exemplars().encode()).hexdigest()[:8]

    async def summary(self, facts: list[dict[str, Any]], *, fix_of: dict[str, Any] | None = None,
                      audit_row: dict[str, Any] | None = None, round_: int = 0) -> dict[str, Any] | None:
        """The summary, written from every chapter's shown version (and the main line, when the run has one); or,
        with `fix_of`, that summary revised to answer R3's findings in `audit_row`."""
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        inputs, ml = await self.summary_inputs(facts)
        rx = self.remark_view()
        n = len(inputs)
        v4 = self.beats and rx is not None
        isha = summary_mod.inputs_sha(inputs, ml, rx, self.weak_sha() if v4 else None)
        effort = EFFORT[self.provider]
        key = (f"su:{isha[:16]}:{summary_mod.fingerprint(n, mainline=ml is not None, remark=rx is not None, beats=v4)}:"
               f"{self.tag(effort)}")
        findings: list[str] = []
        if fix_of is not None:
            assert audit_row is not None
            findings = summary_audit_mod.fix_problems(json.loads(audit_row["items"]) if isinstance(audit_row["items"], str)
                                                      else audit_row["items"])
            if not findings:
                return None
            key += f":fix:{summary_sha(fix_of)[:12]}:{_sha(audit_row['verdict'] or '', audit_row['notes_md'])[:12]}"
        step = await self.step(key, "summary", None)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="proof_summaries"))
            if done is not None:
                return done
        missing = [i.chapter for i in inputs if i.origin.get("kind") != "proof"]
        if missing:
            ctx.log(f"summary: chapters {missing} have no shown {self.source} version; their atlas headlines stand in "
                    "(recorded with the summary)")
        max_out = (BEATS_MAX_OUTPUT if v4 else REMARK_MAX_OUTPUT if rx is not None else MAX_OUTPUT)[self.provider]
        base = summary_mod.summary_input(inputs, ml, rx, beats=v4)
        if fix_of is not None:
            base = summary_mod.fix_input(base, fix_of, findings)
        stored = None
        problems: list[str] = []
        for attempt in range(2):
            if "summary" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(REGION, None, "writing the summary" if fix_of is None else "revising the summary after R3")
            try:
                instructions = (summary_mod.instructions_v4(n) if v4 else summary_mod.instructions_v3(n) if rx is not None
                                else summary_mod.instructions(n, mainline=ml is not None))
                res = await ctx.call_slot(f"{key}:call{attempt}", region=REGION, effort=effort, max_output=max_out,
                                          instructions=instructions, parts=[text_part(text)], schema=TEXT)
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"summary: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            doc = summary_mod.check_summary(summary_mod.parse_summary(escape_text_underscores(res.text or "")[0],
                                                                      v3=rx is not None, v4=v4), inputs,
                                            katex=self.katex, require_katex=ctx.opts.katex, remark=rx, mainline=ml)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            if round_:
                doc.stats["fix_round"] = round_
            origins = [{"chapter": i.chapter, "slug": i.slug, **i.origin} for i in inputs]
            if ml is not None:
                origins.append({"chapter": 0, "slug": MAINLINE_SLUG, **ml["origin"]})
            if rx is not None:
                origins.append({"chapter": -1, "slug": "remark-crosswalk", "kind": "remark", "sha": rx["sha"]})
            rec = {"status": "failed" if doc.problems else "passing", "title": doc.title, "arc_md": doc.arc_md,
                   "steps": doc.steps, "outlook_md": doc.outlook_md, "inputs": origins, "inputs_sha": isha,
                   "problems": doc.problems, "warnings": doc.warnings, "stats": doc.stats,
                   **({"horizon_md": doc.horizon_md} if rx is not None else {}),
                   **self._call_row(res, key=key, source=source, model=model, cut=cut,
                                    prompt_version=summary_mod.SUMMARY_V4 if v4 else summary_mod.SUMMARY_V3
                                    if rx is not None else summary_mod.SUMMARY_VERSION)}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("proof_summaries", rec))
            self.note_reply("summary", not doc.problems)
            ctx.log(f"summary{' fix round ' + str(round_) if round_ else ''}: version {stored['version']} "
                    f"{'passing' if not doc.problems else 'failed'}, {len(doc.steps)} steps, "
                    f"{doc.stats.get('words', 0)} words, {len(doc.problems)} problems")
            for p in doc.problems[:6]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
        await self.mark(key, "done", {"status": stored["status"] if stored else None,
                                      "version": stored["version"] if stored else None})
        return stored

    async def summary_audit(self, facts: list[dict[str, Any]], summ: dict[str, Any], *, round_: int) -> dict[str, Any] | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx, effort = self.ctx, self.r3_effort
        inputs, ml = await self.summary_inputs(facts)
        rx = self.remark_view() if summary_mod.is_v3(summ) else None
        v4 = rx is not None and summary_mod.is_v4(summ)
        n = len(inputs)
        sha = summary_sha(summ)
        key = (f"sa:{sha[:16]}:{summary_audit_mod.fingerprint(n, v3=rx is not None, v4=v4)}:r{round_}:"
               f"{self.tag(AUDIT_EFFORT)}{effort_tag(effort)}")
        step = await self.step(key, "summary-audit", None)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="summary_audits"))
            if done is not None:
                return done
        material = summary_mod.summary_input(inputs, ml, rx, beats=v4).rsplit("Write the summary now.", 1)[0].rstrip()
        base = summary_audit_mod.audit_input(material, summary_mod.as_markdown(summ), version=summ["version"])
        max_out = AUDIT_MAX_OUTPUT[self.provider]
        stored = None
        problems: list[str] = []
        sent = effort
        for attempt in range(2):
            if "summary-audit" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(AUDIT_REGION, None, "auditing the summary")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=AUDIT_REGION, effort=sent, max_output=max_out,
                                          instructions=(summary_audit_mod.instructions_v4(n) if v4
                                                        else summary_audit_mod.instructions_v3(n) if rx is not None
                                                        else summary_audit_mod.instructions(n)),
                                          parts=[text_part(text)], schema=TEXT, summary="concise")
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"summary audit: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            doc = summary_audit_mod.check(summary_audit_mod.parse(res.text or ""), n, v3=rx is not None)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            rec = {"summary_version": summ["version"], "summary_sha": sha, "round": round_,
                   "status": "failed" if doc.problems else "passing", "verdict": doc.verdict, "notes_md": doc.notes_md,
                   "items": doc.items, "problems": doc.problems, "warnings": doc.warnings,
                   **self._call_row(res, key=key, source=source, model=model, cut=cut,
                                    prompt_version=summary_audit_mod.prompt_version(v3=rx is not None, v4=v4))}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("summary_audits", rec))
            self.note_reply("summary-audit", not doc.problems)
            ctx.log(f"summary audit (round {round_}, {sent}) of version {summ['version']}: {doc.verdict or 'no verdict'}, "
                    f"{len(doc.items)} items, {len(doc.findings)} findings, {len(doc.problems)} problems")
            for p in doc.problems[:4]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
            if cut and sent != AUDIT_EFFORT:
                sent = AUDIT_EFFORT
        await self.mark(key, "done", {"verdict": stored["verdict"] if stored else None,
                                      "status": stored["status"] if stored else None})
        return stored

    async def summary_review(self, facts: list[dict[str, Any]]) -> None:
        """R3 on the newest passing summary written from today's inputs (the chapters shown now, the main line and,
        in book v3, the crosswalk), then fix rounds while it is not faithful (up to --r3-fix, counted across runs).
        The summary shown may be an older one with a better verdict: it is never audited again here, and a new
        summary that has not been audited cannot take its place, so audit what this run's inputs produced."""
        ctx, effort = self.ctx, self.r3_effort
        inputs, ml = await self.summary_inputs(facts)
        isha = summary_mod.inputs_sha(inputs, ml, self.remark_view(), self.weak_sha())

        def read() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
            con = sqlite3.connect(f"file:{self.store.path}?mode=ro", uri=True)
            con.row_factory = sqlite3.Row
            try:
                r = con.execute("SELECT * FROM proof_summaries WHERE status = 'passing' AND source = ? AND inputs_sha = ? "
                                "ORDER BY version DESC LIMIT 1", (self.source, isha)).fetchone()
                s = dict(r) if r else None
                return s, (summary_audit_for(con, "main", summary_sha(s), source=self.source) if s else None)
            finally:
                con.close()

        summ, current = await ctx.write(read)
        if summ is None:
            ctx.log(f"summary audit: no passing {self.source} summary was written from today's chapters; run the summary "
                    "product first")
            return
        if current is None or (current["verdict"] == "faithful" and
                               EFFORT_RANK.get(audit_effort(current), 0) < EFFORT_RANK.get(effort, 0)):
            current = await self.summary_audit(facts, summ, round_=2 if fix_round(summ) else 1)
        k = fix_round(summ)
        while (current is not None and current["status"] == "passing" and current["verdict"] != "faithful"
               and k < ctx.opts.r3_fix and not ctx.stopping and "summary-audit" not in self.stopped):
            fixed = await self.summary(facts, fix_of=summ, audit_row=current, round_=k + 1)
            if fixed is None or fixed["status"] != "passing" or ctx.stopping or summary_sha(fixed) == summary_sha(summ):
                break
            summ, k = fixed, k + 1
            current = await self.summary_audit(facts, summ, round_=2)


def atlas_headlines(path: Any) -> dict[str, str | None]:
    """The atlas chapters' headlines (Day 3, Ember), read-only: what a summary step without a shown
    proof chapter is written from."""
    from pathlib import Path

    p = Path(path)
    if not p.exists():
        return {}
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(chapters)")}
        if "headline" not in cols:
            return {}
        return {r[0]: r[1] for r in con.execute("SELECT pillar_slug, headline FROM chapters WHERE source = 'ember'")}
    finally:
        con.close()


def remark_file() -> Any:
    """The $0 remark crosswalk (`make crosswalk`), beside the rest of the landscape."""
    from eddie import paths

    return paths.landscape_dir() / "remark_crosswalk.json"


def remark_bundles(ctx: Any, rx: dict[str, Any], bundles: list[Bundle],
                   mbundle: Bundle | None) -> tuple[list[Bundle], Bundle | None]:
    """Book v3: each bundle with its chapter's remark anchors and milestones (the main line: the milestones its own
    declarations anchor, and the remark's idea)."""
    from eddie.planner.remark_crosswalk import chapter_entry, names_entry

    con = ctx.cone()
    try:
        out = [with_remark(con, b, chapter_entry(rx, b.chapter)) for b in bundles]
        m = (with_remark(con, mbundle, names_entry(rx, {d.name for d in mbundle.decls}), idea=rx.get("idea"))
             if mbundle is not None else None)
        return out, m
    finally:
        con.close()


MAINLINE_JOINT_BYTES = 22_000  # the main line's bundle has room for every joint its weak links name


def joint_bundles(ctx: Any, bundles: list[Bundle], mbundle: Bundle | None) -> tuple[list[Bundle], Bundle | None]:
    """Book v4: each bundle with the Lean of the declarations its weak links turn on."""
    from eddie.decompile.weak_links import joints_for

    con = ctx.cone()
    try:
        out = [with_joints(con, b, joints_for(b.chapter)) for b in bundles]
        m = with_joints(con, mbundle, joints_for(0), budget=MAINLINE_JOINT_BYTES) if mbundle is not None else None
        return out, m
    finally:
        con.close()


def mainline_bundle_for(ctx: Any, ml: dict[str, Any], *, profile: str, mathlib: MathlibIndex | None) -> Bundle:
    con = ctx.cone()
    try:
        return build_mainline_bundle(con, ml, profile=profile, mathlib=mathlib, facts=chapter_facts(con))
    finally:
        con.close()


async def run_decompile(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StepFailed, StopRun
    from eddie.planner.mainline import load_mainline

    opts = ctx.opts
    served_by = provider_of(ctx.gateway.backend)
    provider = canonical(opts.provider) if opts.provider else served_by
    if provider != served_by:
        raise StopRun(f"--provider {provider} on a {ctx.gateway.backend} gateway: refusing to label its rows", hard=True)
    products = products_for(opts)
    v2 = is_book(opts.phase)
    v3 = uses_remark(opts.phase)
    v4 = uses_beats(opts.phase)
    profile = opts.profile or ("ember" if provider == "ember" else "local")
    katex = None
    if opts.katex:
        try:
            katex = KatexChecker.find()
        except KatexUnavailable as exc:
            raise StopRun(f"the KaTeX check is required and unavailable: {exc}", hard=True) from exc
    mathlib = MathlibIndex.load(ctx.settings.data_dir)
    if mathlib is None:
        ctx.log("note: no pinned Mathlib copy (decompile mathlib-fetch); Mathlib names are listed without their text")
    ml_data = None
    if v2 or "mainline" in products:
        ml_data = await asyncio.to_thread(load_mainline, mainline_file())
        if ml_data is None:
            raise StopRun(f"no main line at {mainline_file()}: build it first (make mainline)", hard=True)
    rx_data = None
    if v3:
        from eddie.planner.remark_crosswalk import load_crosswalk

        rx_data = await asyncio.to_thread(load_crosswalk, remark_file())
        if rx_data is None:
            raise StopRun(f"no remark crosswalk at {remark_file()}: build it first (make crosswalk)", hard=True)
    bundles, facts = await asyncio.to_thread(bundles_for, ctx, profile=profile, mathlib=mathlib)
    mbundle = None
    if "mainline" in products:
        assert ml_data is not None
        mbundle = await asyncio.to_thread(mainline_bundle_for, ctx, ml_data, profile=profile, mathlib=mathlib)
    if rx_data is not None:
        bundles, mbundle = await asyncio.to_thread(remark_bundles, ctx, rx_data, bundles, mbundle)
    if v4:
        bundles, mbundle = await asyncio.to_thread(joint_bundles, ctx, bundles, mbundle)
    store = await ctx.write(lambda: ProofStore(ctx.paths.db))
    for b in ([mbundle] if mbundle is not None else []) + bundles:
        await ctx.write(lambda b=b: store.put_bundle(b.sha256, b.slug, b.profile, b.to_json()))
        what = "the main line" if b.slug == MAINLINE_SLUG else f"chapter {b.chapter} ({b.slug})"
        ctx.log(f"{what}: source {len(b.own)} declarations + {len(b.imported)} imported + "
                f"{len(b.mathlib)} Mathlib, {b.bytes:,} bytes, bundle {b.sha256[:12]}"
                + ("; " + "; ".join(b.notes) if b.notes else ""))
    dc = Decompiler(ctx, store, provider=provider, katex=katex)
    dc.ml_data = ml_data
    dc.rx_data = rx_data
    dc.beats = v4
    if v3:  # before the main line: in book v3 (and v4) it is revised too
        dc.use_remark(([mbundle] if mbundle is not None else []) + bundles)
    ctx.log(f"decompile on {provider} (phase {opts.phase}): products {', '.join(products)}; R3 at {dc.r3_effort}, up to "
            f"{opts.r3_fix} fix round(s)")
    try:
        if mbundle is not None and not ctx.stopping:
            await dc.chapter(mbundle)
            if "audit" in products and not ctx.stopping:
                await dc.audit_loop(mbundle)
        if v2 and not v3 and not ctx.stopping and not await dc.use_mainline(facts, bundles):
            ctx.stop("book v2 needs a passing main line to revise the chapters around: run the mainline product first",
                     hard=False, kind="needs-mainline")
        if "chapters" in products:
            streak = 0
            for b in bundles:
                if ctx.stopping or "chapters" in dc.stopped:
                    break
                best = await dc.chapter(b)
                streak = 0 if best is not None else streak + 1
                if not ctx.stopping:  # a chapter cut short by a stop is not a result
                    ctx.outcomes.append({"product": "chapter-result", "chapter": b.chapter, "ok": best is not None})
                if dc.paid and streak >= CHAPTER_BREAKER:
                    ctx.stop(f"{streak} chapters in a row ended with no passing version: stopping before more is spent",
                             hard=False, kind="chapter-breaker")
        if "audit" in products:
            for b in bundles:
                if ctx.stopping or "audit" in dc.stopped:
                    break
                await dc.audit_loop(b)
        if "examples" in products:
            for b in bundles:
                if ctx.stopping or "examples" in dc.stopped:
                    break
                if not example_mod.applies(b):
                    continue
                row = await dc.shown(b.slug)
                if row is None:
                    ctx.log(f"chapter {b.chapter}: no shown {provider} version to work an example for")
                    continue
                await dc.example(b, row)
        if "summary" in products and not ctx.stopping:
            await dc.summary(facts)
        if "summary-audit" in products and not ctx.stopping:
            await dc.summary_review(facts)
    except StopRun:
        raise
    except StepFailed as exc:  # a product step that could not even be tried (a slot out of attempts)
        ctx.log(f"stopped a product: {exc}")
