"""The `decompile` phase: draft, then refine, each chapter through the pipeline's call slots.

Every model call goes through `RunContext.call_slot`, so a resumed run reuses a settled answer
instead of paying again, strikes and `--max-minutes` / `--max-calls` apply, and an Ember run is
held to the phase budget (`--max-spend-usd`) like any other phase. Each pass stores a new version
in the preview database whatever happens: `passing` when every check passed, `failed` (with its
problems) otherwise. A failed version is never shown; the next refine pass is told what failed.
"""

from __future__ import annotations

import asyncio
from typing import Any

from eddie.decompile import prompts
from eddie.decompile.bundle import Bundle, build_bundle, key_consumers
from eddie.decompile.checks import CheckReport, KatexChecker, KatexUnavailable, check_doc
from eddie.decompile.mathlib import MathlibIndex
from eddie.decompile.parse import ProofDoc, parse_reply
from eddie.decompile.store import ProofStore, Version, recheck
from eddie.decompile.tags import normalize, resolver
from eddie.pipeline.calls import TEXT, text_part
from eddie.planner.chapters import chapter_facts

REGION = "R4.consolidator"
MAX_OUTPUT = {"local": 8_192, "ember": 16_384, "mock": 8_192}
EFFORT = {"local": "medium", "ember": "high", "mock": "high"}
CAP_MARGIN = 300  # an answer this close to the output cap is treated as cut off
LOCAL_CONTEXT = 32_768  # the gateway's num_ctx for its chat model: prompt and answer share it


def provider_of(backend: str) -> str:
    return {"ember": "ember", "dgx": "local"}.get(backend, "mock")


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


def bundles_for(ctx: Any, *, profile: str, mathlib: MathlibIndex | None) -> list[Bundle]:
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
        return out
    finally:
        con.close()


async def run_decompile(ctx: Any) -> None:
    from eddie.pipeline.orchestrator import StopRun

    opts = ctx.opts
    provider = opts.provider or provider_of(ctx.gateway.backend)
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
    bundles = await asyncio.to_thread(bundles_for, ctx, profile=profile, mathlib=mathlib)
    store = await ctx.write(lambda: ProofStore(ctx.paths.db))
    for b in bundles:
        await ctx.write(lambda b=b: store.put_bundle(b.sha256, b.slug, b.profile, b.to_json()))
        ctx.log(f"chapter {b.chapter} ({b.slug}): source {len(b.own)} declarations + {len(b.imported)} imported + "
                f"{len(b.mathlib)} Mathlib, {b.bytes:,} bytes, bundle {b.sha256[:12]}"
                + ("; " + "; ".join(b.notes) if b.notes else ""))
    for b in bundles:
        if ctx.stopping:
            break
        try:
            await decompile_chapter(ctx, store, b, provider=provider, katex=katex)
        except StopRun:
            break


def _cut_off(res: Any, max_out: int) -> bool:
    if res.status == "incomplete":
        return True
    usage = res.response.usage if res.response is not None else None
    return bool(usage and usage.output_tokens >= max_out - CAP_MARGIN)


async def decompile_chapter(ctx: Any, store: ProofStore, bundle: Bundle, *, provider: str,
                            katex: KatexChecker | None) -> Version | None:
    from eddie.pipeline.orchestrator import StepFailed

    opts = ctx.opts
    max_out = MAX_OUTPUT[provider]
    effort = EFFORT[provider]
    slug, bkey, fp = bundle.slug, bundle.sha256[:12], prompts.fingerprint()
    if provider == "local":  # the reasoning setting changes a local answer as much as the prompt does
        fp += f":r={getattr(ctx.settings, 'dgx_reasoning_effort', None) or effort}"
    prev: Version | None = None
    best: Version | None = None
    for k in range(1, opts.passes + 1):
        key = f"dc:{slug}:{bkey}:{fp}:p{k}"
        step = await ctx.write(lambda key=key: ctx.store.ensure_step(
            phase=opts.phase, step_key=key, tag=key, kind="decompile", pillar_slug=slug, source=ctx.source))
        if step["status"] == "done":
            done = store.by_step(key)
            if done is not None:
                prev = done if done.proof_md.strip() else prev
                if done.status == "passing" and not recheck(done.headline, done.proof_md, bundle):
                    best = done  # resumed: it still passes today's checks
                continue
        refine = prev is not None
        version: Version | None = None
        for attempt in range(2):
            instructions = prompts.refine_instructions() if refine else prompts.draft_instructions()
            if refine:
                assert prev is not None
                # today's problems too: a resumed version was checked by the rules of its own day
                problems = list(dict.fromkeys(prev.problems + recheck(prev.headline, prev.proof_md, bundle)))
                text = prompts.refine_input(bundle, headline=prev.headline, markdown=prev.proof_md, problems=problems,
                                            warnings=prev.warnings, version=prev.version)
            else:
                text = prompts.draft_input(bundle)
            if attempt:
                text += prompts.TIGHT
            await ctx.activity(REGION, None, f"decompiling chapter {bundle.chapter}, pass {k}")
            try:
                res = await ctx.call_slot(f"{key}:call{attempt}", region=REGION, effort=effort, max_output=max_out,
                                          instructions=instructions, parts=[text_part(text)], schema=TEXT)
            except StepFailed as exc:
                error = str(exc)
                await ctx.write(lambda e=error, key=key: ctx.store.mark_step(key, "failed", error=e))
                ctx.log(f"chapter {bundle.chapter} pass {k}: the call failed ({error})")
                return best
            cut = _cut_off(res, max_out)
            doc = parse_reply(res.text or "", refine=refine)
            if refine and prev is not None and prev.headline and doc.headline is None and doc.sections and \
                    "no HEADLINE: line" in doc.problems:
                doc.headline = prev.headline  # the refine was told to keep what is right
                doc.problems.remove("no HEADLINE: line")
                doc.warnings.append(f"the reply had no headline; version {prev.version}'s was kept")
            table = resolver(bundle)
            fixed = 0
            for i, (title, body) in enumerate(doc.sections):
                body, n = normalize(body, table)
                doc.sections[i] = (title, body)
                fixed += n
            if fixed:
                doc.warnings.append(f"{fixed} [[lean:…]] tags written as labels or short names were rewritten to full names")
            report = check_doc(doc, bundle, katex=katex, require_katex=opts.katex)
            if cut:
                report.problems.insert(0, "the reply was cut off at the output limit")
            used = res.response.usage.input_tokens if res.response is not None else 0
            if provider == "local" and used + max_out > LOCAL_CONTEXT:
                report.problems.insert(0, f"the prompt ({used:,} tokens) and the answer cap no longer fit the local "
                                          f"model's {LOCAL_CONTEXT:,}-token context: the server may have cut the prompt")
            model = _model(ctx, res)
            version = await ctx.write(lambda doc=doc, report=report, res=res, cut=cut, key=key, k=k, model=model: _store(
                store, bundle, doc, report, res, key=key, pass_=k, provider=provider, cut=cut, model=model))
            usage = res.response.usage if res.response is not None else None
            ctx.log(f"chapter {bundle.chapter} pass {k}{' (tight retry)' if attempt else ''}: version {version.version} "
                    f"{version.status}, {report.stats.get('words', 0)} words, {report.stats.get('formulas', 0)} formulas, "
                    f"{report.stats.get('tags', 0)} tags, {len(report.problems)} problems, {len(report.warnings)} warnings, "
                    f"in {usage.input_tokens if usage else '?'} / out {usage.output_tokens if usage else '?'} tokens")
            for p in report.problems[:6]:
                ctx.log(f"    problem: {p}")
            if cut and attempt == 0:
                continue
            break
        assert version is not None
        await ctx.write(lambda key=key, v=version: ctx.store.mark_step(
            key, "done", result={"version": v.version, "status": v.status, "problems": len(v.problems)}))
        if version.proof_md.strip():  # a reply cut off before any chapter text is no draft to refine
            prev = version
        if version.status == "passing":
            best = version
    if best is None:
        ctx.log(f"chapter {bundle.chapter}: no version passed every check; nothing will be shown for it")
    else:
        ctx.log(f"chapter {bundle.chapter}: version {best.version} is the one shown")
    return best


def _model(ctx: Any, res: Any) -> str | None:
    if ctx.gateway.backend == "mock":
        return "mock"
    if res.response is not None and res.response.model:
        return res.response.model
    if ctx.gateway.backend == "dgx":
        return ctx.settings.dgx_text_model
    return None


def _store(store: ProofStore, bundle: Bundle, doc: ProofDoc, report: CheckReport, res: Any, *, key: str, pass_: int,
           provider: str, cut: bool, model: str | None) -> Version:
    resp = res.response
    usage = resp.usage if resp is not None else None
    return store.add_version(
        slug=bundle.slug, chapter=bundle.chapter, title=bundle.title, pass_=pass_,
        status="passing" if report.ok else "failed", provider=provider, backend=resp.backend if resp else provider,
        model=model, headline=doc.headline, proof_md=doc.markdown, review_md=doc.review, problems=report.problems,
        warnings=report.warnings, stats=report.stats, bundle_sha256=bundle.sha256, step_key=key,
        call_id=res.call_id, response_id=res.response_id, finish="length" if cut else (resp.status if resp else None),
        input_tokens=usage.input_tokens if usage else None, output_tokens=usage.output_tokens if usage else None,
        reasoning_tokens=usage.reasoning_tokens if usage else None, cost_nano=res.cost_nano,
        shadow_nano=resp.shadow_nano if resp else 0, latency_ms=resp.latency_ms if resp else None,
        prompt_version=prompts.DECOMPILE_VERSION)
