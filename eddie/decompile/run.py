"""The `decompile` phase: chapters, then R3's audit and its fix round, worked examples and the summary.

Every model call goes through `RunContext.call_slot`, so a resumed run reuses a settled answer
instead of paying again; strikes, `--max-minutes` and `--max-calls` apply, and an Ember run is held
to the one phase budget (`--max-spend-usd`). Products run in this order, each on the chapter version
that is shown at that moment and was written by the same source as the run:

    chapters → audit (→ one fix round → one re-audit) → examples → summary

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
from eddie.decompile.bundle import Bundle, build_bundle, key_consumers
from eddie.decompile.checks import CheckReport, KatexChecker, KatexUnavailable, check_doc
from eddie.decompile.facts import compute as compute_facts
from eddie.decompile.latex import escape_text_underscores
from eddie.decompile.mathlib import MathlibIndex
from eddie.decompile.parse import ProofDoc, parse_reply
from eddie.decompile.provider import canonical, provider_of, slot_tag, source_of
from eddie.decompile.store import (
    ProofStore,
    Version,
    latest_passing,
    passes_today,
    recheck,
    row_sha,
)
from eddie.decompile.tags import normalize, resolver, untag_unquoted
from eddie.pipeline.calls import TEXT, text_part
from eddie.planner.chapters import chapter_facts

REGION = "R4.consolidator"
AUDIT_REGION = "R3.arbiter"
MAX_OUTPUT = {"gemma4": 8_192, "ember": 16_384, "mock": 8_192}
AUDIT_MAX_OUTPUT = {"gemma4": 8_192, "ember": 32_768, "mock": 8_192}
EFFORT = {"gemma4": "medium", "ember": "high", "mock": "high"}
AUDIT_EFFORT = "high"  # R3 allows high|xhigh|max; Day 3's 21 settled R3 calls were all high (xhigh was never sent)
CAP_MARGIN = 300  # an answer this close to the output cap is treated as cut off
LOCAL_CONTEXT = 32_768  # the gateway's num_ctx for its chat model: prompt and answer share it
PRODUCTS = ("chapters", "audit", "examples", "summary")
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
        return tuple(p for p in PRODUCTS if p != "summary")
    return PRODUCTS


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
        if not self.paid:
            return
        self.fails[product] = 0 if ok else self.fails.get(product, 0) + 1
        if self.fails[product] >= PRODUCT_BREAKER and product not in self.stopped:
            self.stopped.add(product)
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
                            extra: list[str] | None = None) -> Version:
        """One pass of a chapter (a draft, or a refine of `prev` told its problems), with one tighter retry
        when the reply is cut off at the output cap. Raises StepFailed when the call fails."""
        ctx = self.ctx
        max_out, effort = MAX_OUTPUT[self.provider], EFFORT[self.provider]
        refine = prev is not None
        version: Version | None = None
        for attempt in range(2):
            instructions = prompts.refine_instructions() if refine else prompts.draft_instructions()
            if refine:
                assert prev is not None
                # today's problems too: a resumed version was checked by the rules of its own day
                problems = list(dict.fromkeys((extra or []) + prev.problems + recheck(prev.headline, prev.proof_md, bundle)))
                text = prompts.refine_input(bundle, headline=prev.headline, markdown=prev.proof_md, problems=problems,
                                            warnings=prev.warnings, version=prev.version)
            else:
                text = prompts.draft_input(bundle)
            if attempt:
                text += prompts.TIGHT
            await ctx.activity(REGION, None, f"decompiling chapter {bundle.chapter}, pass {pass_}")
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
            if cut:
                report.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, report.problems)
            version = await ctx.write(lambda doc=doc, report=report, res=res, cut=cut, source=source, model=model:
                                      self._store_version(bundle, doc, report, res, key=key, pass_=pass_, source=source,
                                                          model=model, cut=cut))
            # no product breaker here: a failing draft that a refine fixes is how chapters are written; chapters
            # stop on their own rule (CHAPTER_BREAKER chapters in a row with nothing passing)
            usage = res.response.usage if res.response is not None else None
            ctx.log(f"chapter {bundle.chapter} pass {pass_}{' (tight retry)' if attempt else ''}: version {version.version} "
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

    async def chapter(self, bundle: Bundle) -> Version | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx, opts = self.ctx, self.ctx.opts
        slug, bkey, fp = bundle.slug, bundle.sha256[:12], prompts.fingerprint()
        who = self.tag(EFFORT[self.provider])
        prev: Version | None = None
        best: Version | None = None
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
                version = await self.write_version(bundle, key=key, pass_=k, prev=prev)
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
            ctx.log(f"chapter {bundle.chapter}: version {best.version} is the one shown")
        return best

    # --- R3 audit and its fix round ------------------------------------------------------------------

    async def audit(self, bundle: Bundle, row: dict[str, Any], *, round_: int) -> dict[str, Any] | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        sha = row_sha(row)
        key = f"au:{bundle.slug}:{sha[:16]}:{audit_mod.fingerprint()}:r{round_}:{self.tag(AUDIT_EFFORT)}"
        step = await self.step(key, "audit", bundle.slug)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="proof_audits"))
            if done is not None and done["status"] == "failed":
                again = audit_mod.reread(done, bundle)  # today's parser may read the same notes cleanly ($0)
                if again is not None:
                    done = await ctx.write(lambda d=done, a=again: self.store.reread_audit(
                        d["id"], items=a.items, note="read again with today's parser: it now passes ($0, notes unchanged)"))
                    ctx.log(f"chapter {bundle.chapter} audit (round {round_}): the stored reply passes today's parser "
                            f"({done['verdict']}, {len(again.items)} items); nothing was sent")
            if done is not None:
                return done
        max_out = AUDIT_MAX_OUTPUT[self.provider]
        base = audit_mod.audit_input(bundle, version=row["version"], headline=row["headline"], proof_md=row["proof_md"])
        stored = None
        problems: list[str] = []
        for attempt in range(2):
            if "audit" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(AUDIT_REGION, None, f"auditing chapter {bundle.chapter}")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=AUDIT_REGION, effort=AUDIT_EFFORT, max_output=max_out,
                                          instructions=audit_mod.instructions(), parts=[text_part(text)], schema=TEXT,
                                          summary="concise")
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"chapter {bundle.chapter} audit: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            doc = audit_mod.check_audit(audit_mod.parse_audit(normalize(res.text or "", resolver(bundle))[0]), bundle)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            rec = {"pillar_slug": bundle.slug, "chapter": bundle.chapter, "chapter_version": row["version"], "chapter_sha": sha,
                   "round": round_, "status": "failed" if doc.problems else "passing", "verdict": doc.verdict,
                   "notes_md": doc.notes_md, "items": doc.items, "problems": doc.problems, "warnings": doc.warnings,
                   **self._call_row(res, key=key, source=source, model=model, cut=cut, prompt_version=audit_mod.AUDIT_VERSION)}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("proof_audits", rec))
            self.note_reply("audit", not doc.problems)
            ctx.log(f"chapter {bundle.chapter} audit (round {round_}) of version {row['version']}: {doc.verdict or 'no verdict'}, "
                    f"{len(doc.items)} items, {len(doc.problems)} problems")
            for p in doc.problems[:4]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
        await self.mark(key, "done", {"verdict": stored["verdict"] if stored else None,
                                      "status": stored["status"] if stored else None})
        return stored

    async def fix(self, bundle: Bundle, row: dict[str, Any], audit_row: dict[str, Any]) -> Version | None:
        """One more R4 refine of the audited version, told R3's findings. Never repeated: a re-audit's
        findings are shown, not fixed again."""
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        findings = audit_mod.fix_problems(json.loads(audit_row["items"]) if isinstance(audit_row["items"], str)
                                          else audit_row["items"])
        if not findings:
            return None
        asha = _sha(audit_row["verdict"] or "", audit_row["notes_md"])
        key = (f"dc:{bundle.slug}:{bundle.sha256[:12]}:{prompts.fingerprint()}:fix:{row_sha(row)[:12]}:{asha[:12]}:"
               f"{self.tag(EFFORT[self.provider])}")
        step = await self.step(key, "decompile", bundle.slug)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source))
            if done is not None:
                return done
        prev = Version(row["id"], row["pillar_slug"], row["version"], row["pass"], row["status"], row["headline"],
                       row["proof_md"], json.loads(row["problems"]), json.loads(row["warnings"]), row["source"],
                       row["bundle_sha256"])
        try:
            version = await self.write_version(bundle, key=key, pass_=ctx.opts.passes + 1, prev=prev, extra=findings)
        except StepFailed as exc:
            await self.mark(key, "failed", error=str(exc))
            ctx.log(f"chapter {bundle.chapter} fix round: the call failed ({exc})")
            return None
        await self.mark(key, "done", {"version": version.version, "status": version.status})
        ctx.log(f"chapter {bundle.chapter} fix round after R3: version {version.version} {version.status}")
        return version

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

    # --- the summary --------------------------------------------------------------------------------

    async def summary(self, facts: list[dict[str, Any]]) -> dict[str, Any] | None:
        from eddie.pipeline.orchestrator import StepFailed

        ctx = self.ctx
        shown = {}
        for f in facts:
            row = await self.shown(f["slug"])
            if row is not None:
                shown[f["slug"]] = row
        atlas = await asyncio.to_thread(atlas_headlines, ctx.settings.data_dir / "state" / "eddie_artifacts.sqlite")
        inputs = summary_mod.gather(facts, shown, atlas)
        n = len(inputs)
        isha = summary_mod.inputs_sha(inputs)
        effort = EFFORT[self.provider]
        key = f"su:{isha[:16]}:{summary_mod.fingerprint(n)}:{self.tag(effort)}"
        step = await self.step(key, "summary", None)
        if step["status"] == "done":
            done = await ctx.write(lambda: self.store.by_step(key, source=self.source, table="proof_summaries"))
            if done is not None:
                return done
        missing = [i.chapter for i in inputs if i.origin.get("kind") != "proof"]
        if missing:
            ctx.log(f"summary: chapters {missing} have no shown {self.source} version; their atlas headlines stand in "
                    "(recorded with the summary)")
        max_out = MAX_OUTPUT[self.provider]
        base = summary_mod.summary_input(inputs)
        stored = None
        problems: list[str] = []
        for attempt in range(2):
            if "summary" in self.stopped:
                break
            text = base + (RETRY_NOTE + "\n".join(f"- {p}" for p in problems) if attempt else "")
            await ctx.activity(REGION, None, "writing the summary")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=REGION, effort=effort, max_output=max_out,
                                          instructions=summary_mod.instructions(n), parts=[text_part(text)], schema=TEXT)
            except StepFailed as exc:
                await self.mark(key, "failed", error=str(exc))
                ctx.log(f"summary: the call failed ({exc})")
                return None
            source, model = self.answered_by(res)
            cut = _cut_off(res, max_out)
            doc = summary_mod.check_summary(summary_mod.parse_summary(escape_text_underscores(res.text or "")[0]), inputs,
                                            katex=self.katex, require_katex=ctx.opts.katex)
            if cut:
                doc.problems.insert(0, "the reply was cut off at the output limit")
            self.local_context(res, max_out, doc.problems)
            problems = doc.problems
            rec = {"status": "failed" if doc.problems else "passing", "title": doc.title, "arc_md": doc.arc_md,
                   "steps": doc.steps, "outlook_md": doc.outlook_md,
                   "inputs": [{"chapter": i.chapter, "slug": i.slug, **i.origin} for i in inputs], "inputs_sha": isha,
                   "problems": doc.problems, "warnings": doc.warnings, "stats": doc.stats,
                   **self._call_row(res, key=key, source=source, model=model, cut=cut,
                                    prompt_version=summary_mod.SUMMARY_VERSION)}
            stored = await ctx.write(lambda rec=rec: self.store.add_product("proof_summaries", rec))
            self.note_reply("summary", not doc.problems)
            ctx.log(f"summary: version {stored['version']} {'passing' if not doc.problems else 'failed'}, "
                    f"{len(doc.steps)} steps, {doc.stats.get('words', 0)} words, {len(doc.problems)} problems")
            for p in doc.problems[:6]:
                ctx.log(f"    problem: {p}")
            if not doc.problems:
                break
        await self.mark(key, "done", {"status": stored["status"] if stored else None,
                                      "version": stored["version"] if stored else None})
        return stored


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


async def run_decompile(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StepFailed, StopRun

    opts = ctx.opts
    served_by = provider_of(ctx.gateway.backend)
    provider = canonical(opts.provider) if opts.provider else served_by
    if provider != served_by:
        raise StopRun(f"--provider {provider} on a {ctx.gateway.backend} gateway: refusing to label its rows", hard=True)
    products = products_for(opts)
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
    bundles, facts = await asyncio.to_thread(bundles_for, ctx, profile=profile, mathlib=mathlib)
    store = await ctx.write(lambda: ProofStore(ctx.paths.db))
    for b in bundles:
        await ctx.write(lambda b=b: store.put_bundle(b.sha256, b.slug, b.profile, b.to_json()))
        ctx.log(f"chapter {b.chapter} ({b.slug}): source {len(b.own)} declarations + {len(b.imported)} imported + "
                f"{len(b.mathlib)} Mathlib, {b.bytes:,} bytes, bundle {b.sha256[:12]}"
                + ("; " + "; ".join(b.notes) if b.notes else ""))
    dc = Decompiler(ctx, store, provider=provider, katex=katex)
    ctx.log(f"decompile on {provider}: products {', '.join(products)}")
    try:
        if "chapters" in products:
            streak = 0
            for b in bundles:
                if ctx.stopping or "chapters" in dc.stopped:
                    break
                best = await dc.chapter(b)
                streak = 0 if best is not None else streak + 1
                if dc.paid and streak >= CHAPTER_BREAKER:
                    ctx.stop(f"{streak} chapters in a row ended with no passing version: stopping before more is spent",
                             hard=False)
        if "audit" in products:
            for b in bundles:
                if ctx.stopping or "audit" in dc.stopped:
                    break
                row = await dc.shown(b.slug)
                if row is None:
                    ctx.log(f"chapter {b.chapter}: no shown {provider} version to audit")
                    continue
                first = await dc.audit(b, row, round_=1)
                if not first or first["status"] != "passing" or first["verdict"] == "faithful" or opts.r3_fix < 1:
                    continue
                if ctx.stopping:
                    break
                fixed = await dc.fix(b, row, first)
                if fixed is None or fixed.status != "passing" or ctx.stopping:
                    continue
                now = await dc.shown(b.slug)
                if now is not None and row_sha(now) == fixed.sha:
                    await dc.audit(b, now, round_=2)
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
    except StopRun:
        raise
    except StepFailed as exc:  # a product step that could not even be tried (a slot out of attempts)
        ctx.log(f"stopped a product: {exc}")
