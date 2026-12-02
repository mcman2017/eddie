"""Eddie command-line interface.

    python -m eddie.cli budget status|init|export-trace|adjust|trip|reset-breaker|set-lifetime-cap
    python -m eddie.cli llm ping --region R1.triage --effort minimal --max-output-tokens 16
    python -m eddie.cli index build|stats|search|show|validate-spine
    python -m eddie.cli sandbox run SCRIPT.py
    python -m eddie.cli cone build|stats, plan-budget, build-landscape, seed-demo
    python -m eddie.cli [--run-cap-usd X] run-ember --phase calibrate|full-atlas [--dry-run]
    python -m eddie.cli run-ember status|audit
    python -m eddie.cli decompile bundle|run|show|products|report|estimate|promote|mathlib-fetch
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from eddie import paths
from eddie.config import (
    CONTEST_HARD_CEILING_USD,
    DEFAULT_LIFETIME_CAP_USD,
    RUN_CAP_UNCONFIRMED_MAX_USD,
    ConfigError,
    Settings,
    check_dated_confirmation,
    format_usd,
    load_settings,
    nano_to_usd,
    parse_usd,
    usd_to_nano,
)
from eddie.llm.errors import EddieLLMError, GuardError, LedgerIntegrityError, UpstreamError

Handler = Callable[[argparse.Namespace], int]


def _out(text: str = "") -> None:
    print(text)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _ask(prompt: str) -> str:
    if not sys.stdin.isatty():
        raise ConfigError(f"needs interactive confirmation (no TTY): {prompt.strip()}")
    return input(prompt).strip()


def _settings(args: argparse.Namespace) -> Settings:
    cli_value = parse_usd(args.run_cap_usd, name="--run-cap-usd") if args.run_cap_usd else None
    confirmed = False
    if cli_value is not None and cli_value > RUN_CAP_UNCONFIRMED_MAX_USD:
        if args.confirm_run_cap:
            confirmed = check_dated_confirmation(cli_value, args.confirm_run_cap)
            if not confirmed:
                raise ConfigError("--confirm-run-cap must be <amount>:<today's date>, matching --run-cap-usd")
        else:
            typed = _ask(f"Raise this run's spend cap to ${cli_value}? Type {cli_value} to confirm: ")
            confirmed = typed == str(cli_value)
            if not confirmed:
                raise ConfigError("run cap not confirmed")
    return load_settings(run_cap_usd=cli_value, run_cap_confirmed=confirmed)


# --- budget ----------------------------------------------------------------------------------


def _open_real_ledger(settings: Settings):
    from eddie.llm.ledger import Ledger

    if not settings.ledger_path.exists():
        return None
    return Ledger(settings.ledger_path, billable=True)


def _open_shadow_ledger(settings: Settings):
    from eddie.llm.ledger import Ledger

    if not settings.shadow_ledger_path.exists():
        return None
    return Ledger(settings.shadow_ledger_path, billable=False)


def cmd_budget_status(args: argparse.Namespace) -> int:
    from eddie.llm.governor import build_status, caps_from_settings

    settings = _settings(args)
    caps = caps_from_settings(settings)
    real = _open_real_ledger(settings)
    shadow = _open_shadow_ledger(settings)
    report: dict = {"ledger_path": str(settings.ledger_path), "initialized": real is not None}
    if real is not None:
        report.update(build_status(real, caps, settings))
        try:
            real.verify_anchor(settings.anchor_path)
            report["anchor"] = "ok"
        except LedgerIntegrityError as exc:
            report["anchor"] = f"PROBLEM: {exc}"
    if shadow is not None:
        totals = shadow.totals()
        report["shadow"] = {
            "would_have_cost_usd": float(nano_to_usd(totals["shadow_nano"])),
            "calls": sum(totals["calls_by_state"].values()),
        }
    if args.json:
        _out(json.dumps(report, indent=2, default=str))
        return 0

    _out("Eddie Metabolic Spend Governor  (muse-ember-1.0)")
    _out(f"  ledger        {settings.ledger_path}")
    if real is None:
        _out("                NOT INITIALIZED: run `uv run python -m eddie.cli budget init` before any live call")
    else:
        _out(f"  anchor        {report['anchor']}")
        _out(
            f"  lifetime cap  ${report['lifetime_cap_usd']:.6f}   committed ${report['committed_usd']:.6f}"
            f"   (adjustments ${report['adjustments_usd']:.6f})"
        )
        _out(
            f"  in flight     reserved ${report['inflight_reserved_usd']:.6f}"
            f"   worst case ${report['inflight_worst_case_usd']:.6f}   headroom ${report['headroom_usd']:.6f}"
        )
        _out(f"  rolling 24 h  ${report['daily_committed_usd']:.6f} of ${report['daily_cap_usd']:.6f}")
        _out(f"  breaker       {report['breaker']['state']}" + (f"  ({report['breaker']['reason']})" if report["breaker"]["reason"] else ""))
        _out(f"  calls         {report['calls_by_state']}   anomalous: {report['anomalous_calls']}")
    _out(f"  run cap       {format_usd(caps.run_nano)} per process (batch cap {format_usd(settings.batch_cap_nano)}: "
         "one process is one micro-batch)")
    _out(f"  kill switch   {'PRESENT (all Ember calls refused)' if settings.kill_switch_path.exists() else 'absent'}")
    if "shadow" in report:
        _out(
            f"  shadow        {report['shadow']['calls']} mock/dgx calls would have cost "
            f"${report['shadow']['would_have_cost_usd']:.6f} on Ember"
        )
    if real is not None and report.get("recent"):
        _out("  recent calls:")
        for r in report["recent"][:10]:
            _out(
                f"    {r['created_at']}  {r['region']:<16} {r['effort']:<7} {r['state']:<14} "
                f"in={r['input_tokens']} out={r['output_tokens']} ${r['cost_usd']:.6f}"
            )
    return 0


def cmd_budget_init(args: argparse.Namespace) -> int:
    from eddie.llm.governor import caps_from_settings, write_status_snapshot
    from eddie.llm.ledger import initialize_canonical_ledger

    settings = _settings(args)
    _out("Creating THE canonical Ember spend ledger for this machine.")
    _out(f"  ledger: {settings.ledger_path}\n  anchor: {settings.anchor_path}")
    if args.dashboard_usd is not None:
        dashboard = parse_usd(args.dashboard_usd, name="--dashboard-usd")
    elif args.yes:
        raise ConfigError("--yes requires an explicit --dashboard-usd (the spend Meta already shows)")
    else:
        dashboard = parse_usd(
            _ask("Ember spend Meta's dashboard already shows since Nov 23 (USD, e.g. 0.00): ") or "0",
            name="dashboard spend",
        )
    lifetime = parse_usd(args.lifetime_cap_usd, name="--lifetime-cap-usd") if args.lifetime_cap_usd else nano_to_usd(settings.lifetime_cap_nano)
    if lifetime > CONTEST_HARD_CEILING_USD:
        raise ConfigError(f"lifetime cap may not exceed ${CONTEST_HARD_CEILING_USD}")
    if not args.yes and _ask('Type INIT to create the one canonical ledger: ') != "INIT":
        raise ConfigError("not confirmed")
    ledger = initialize_canonical_ledger(
        settings.ledger_path,
        settings.anchor_path,
        lifetime_cap_nano=usd_to_nano(lifetime),
        opening_balance_nano=usd_to_nano(dashboard),
        note=args.note or "dashboard spend at init",
        other_anchor_paths=(paths.canonical_anchor_path(),),
        recover=args.recover,
    )
    write_status_snapshot(ledger, caps_from_settings(settings), settings)
    _out(f"OK: ledger anchored. Lifetime cap ${lifetime:.2f}, opening balance ${dashboard:.2f}.")
    return 0


def cmd_budget_export(args: argparse.Namespace) -> int:
    from eddie.llm.governor import caps_from_settings, effective_lifetime_cap_nano
    from eddie.llm.telemetry import build_trace, write_json_atomic

    settings = _settings(args)
    real = _open_real_ledger(settings)
    if real is None:
        raise ConfigError("no canonical ledger yet (run `budget init`)")
    shadow = _open_shadow_ledger(settings) if args.include_shadow else None
    cap = effective_lifetime_cap_nano(caps_from_settings(settings), real.totals())
    trace = build_trace(real, lifetime_cap_nano=cap, shadow=shadow)
    out = Path(args.out) if args.out else paths.exports_dir() / "eddie_ember_telemetry.json"
    write_json_atomic(out, trace)
    write_json_atomic(settings.public_dir / "telemetry.json", trace)
    _out(f"wrote {out} ({trace['totals']['calls']} billable calls, total ${trace['totals']['total_spend_usd']:.6f})")
    return 0


def cmd_budget_adjust(args: argparse.Namespace) -> int:
    from eddie.llm.governor import caps_from_settings, write_status_snapshot

    settings = _settings(args)
    real = _open_real_ledger(settings)
    if real is None:
        raise ConfigError("no canonical ledger yet (run `budget init`)")
    nano = usd_to_nano(parse_usd(args.usd, name="--usd"))
    real.add_adjustment(nano, kind="manual", note=args.note)
    real.raise_high_water(settings.anchor_path)
    write_status_snapshot(real, caps_from_settings(settings), settings)
    _out(f"recorded {format_usd(nano)} of external spend ({args.note})")
    return 0


def cmd_budget_trip(args: argparse.Namespace) -> int:
    from eddie.llm.governor import caps_from_settings, write_status_snapshot

    settings = _settings(args)
    settings.kill_switch_path.parent.mkdir(parents=True, exist_ok=True)
    settings.kill_switch_path.write_text(args.reason + "\n")
    real = _open_real_ledger(settings)
    if real is not None:
        real.trip(f"manual: {args.reason}")
        write_status_snapshot(real, caps_from_settings(settings), settings)
    _out(f"TRIPPED: kill switch {settings.kill_switch_path} written; every Ember call is refused.")
    return 0


def cmd_budget_reset(args: argparse.Namespace) -> int:
    from eddie.llm.governor import caps_from_settings, write_status_snapshot

    settings = _settings(args)
    real = _open_real_ledger(settings)
    breaker = real.breaker() if real is not None else {"state": "n/a", "reason": None}
    _out(f"breaker: {breaker['state']}  reason: {breaker['reason']}")
    _out(f"kill switch: {'present' if settings.kill_switch_path.exists() else 'absent'}")
    if not args.yes and _ask("Reviewed the reason above? Type RESET to close the breaker: ") != "RESET":
        raise ConfigError("not confirmed")
    if real is not None:
        real.reset_breaker()
        write_status_snapshot(real, caps_from_settings(settings), settings)
    settings.kill_switch_path.unlink(missing_ok=True)
    _out("breaker closed, kill switch removed")
    return 0


def cmd_budget_set_cap(args: argparse.Namespace) -> int:
    settings = _settings(args)
    value = parse_usd(args.amount, name="amount")
    if value > CONTEST_HARD_CEILING_USD:
        raise ConfigError(f"lifetime cap may not exceed ${CONTEST_HARD_CEILING_USD}")
    if args.confirm is None or parse_usd(args.confirm, name="--confirm") != value:
        raise ConfigError("--confirm must repeat the exact amount")
    real = _open_real_ledger(settings)
    if real is None:
        raise ConfigError("no canonical ledger yet (run `budget init`)")
    real.set_lifetime_cap(usd_to_nano(value))
    _out(f"lifetime cap set to ${value} (env EDDIE_LIFETIME_CAP_USD can still only lower it)")
    return 0


# --- llm ------------------------------------------------------------------------------------


def cmd_llm_ping(args: argparse.Namespace) -> int:
    from eddie.llm.gateway import EddieLLMGateway
    from eddie.llm.types import EddieRequest

    settings = _settings(args)
    req = EddieRequest.simple(
        args.prompt,
        brain_region=args.region,
        effort=args.effort,
        max_output_tokens=args.max_output_tokens,
        reasoning_summary=args.summary,
        tag="ping",
    )

    async def run():
        async with EddieLLMGateway(settings) as gateway:
            return await gateway.respond(req)

    if settings.backend == "ember":  # a paid ping never runs beside a batch (or another ping)
        from eddie.pipeline.orchestrator import StopRun, run_lock

        try:
            with run_lock(settings.ledger_path.parent / "run-ember.lock"):
                resp = asyncio.run(run())
        except StopRun as exc:
            raise ConfigError(exc.reason) from exc
    else:
        resp = asyncio.run(run())
    _out(f"backend       {resp.backend}  (response_id {resp.response_id})")
    _out(f"text          {resp.text[:400]}")
    u = resp.usage
    _out(f"usage         input={u.input_tokens} cached={u.cached_tokens} output={u.output_tokens} reasoning={u.reasoning_tokens}")
    _out(f"cost          {format_usd(resp.cost_nano)}   (Ember-equivalent {format_usd(resp.shadow_nano)})")
    for warning in resp.warnings:
        _out(f"warning       {warning}")
    return 0


# --- index ----------------------------------------------------------------------------------


def _index_path(args: argparse.Namespace) -> Path:
    return Path(args.index) if getattr(args, "index", None) else load_settings().index_path


def _open_index(args: argparse.Namespace):
    from eddie.ingest.index_db import connect_ro

    path = _index_path(args)
    if not path.exists():
        raise ConfigError(f"no index at {path}: run `uv run python -m eddie.cli index build --src DIR`")
    return connect_ro(path)


def cmd_index_build(args: argparse.Namespace) -> int:
    from eddie.ingest.build import build_index

    archive_sha = None
    manifest = Path(args.src).parent / "FETCH_MANIFEST.json"
    if manifest.exists():
        archive_sha = json.loads(manifest.read_text()).get("joined_sha256")
    build_index(Path(args.src), _index_path(args), workers=args.workers, archive_sha256=archive_sha)
    return 0


def cmd_index_stats(args: argparse.Namespace) -> int:
    from eddie.ingest.index_db import stats

    with _open_index(args) as con:
        st = stats(con, output_tokens_per_decl=args.output_tokens)
    if args.json:
        _out(json.dumps(st, indent=2))
        return 0
    m = st["meta"]
    _out(f"index         {_index_path(args)}  (parser v{m['parser_version']}, built {m['built_at']}, {m['timing_total_s']} s)")
    _out(f"source        {st['modules']:,} modules, {st['source_lines']:,} lines, {st['source_bytes'] / 1e9:.3f} GB")
    _out(f"declarations  {st['decls']:,}  " + ", ".join(f"{k}={v:,}" for k, v in st["decls_by_kind"].items()))
    _out(f"sorry         {st['sorry_count']}   files with parser anomalies: {st['files_with_anomalies']}")
    _out(f"imports       {st['external_modules']:,} distinct external modules (" + ", ".join(f"{r}={c:,}" for r, c in st["external_roots"]) + ")")
    _out(f"graph         reachable from Main: {st['reachable_from_main']:,} / {st['modules']:,}   max depth {st['max_depth']}   max height {st['max_height']}   in cycles {st['modules_in_cycles']}")
    _out("top PageRank (foundations):")
    for name, pr, indeg in st["top_pagerank"]:
        _out(f"    {pr:.6f}  in={indeg:<6} {name}")
    f = st["forecast_r1_all_signatures"]
    _out("forecast: ONE Ember R1.triage pass over every signature")
    _out(f"    signatures      {f['signature_bytes'] / 1e6:,.1f} MB")
    _out(f"    input           ${f['input_usd_typical']:,.2f} typical (~3.5 B/token), ${f['input_usd_upper_bound']:,.2f} upper bound")
    _out(f"    output          ${f['output_usd_at_tokens_per_decl']:,.2f} at {f['output_tokens_per_decl']} tokens/decl")
    _out(f"    total           ${f['total_usd_typical']:,.2f} typical   vs lifetime cap ${DEFAULT_LIFETIME_CAP_USD}: the $0 index must choose what "
         "Ember sees")
    return 0


def cmd_index_search(args: argparse.Namespace) -> int:
    from eddie.ingest.index_db import search

    with _open_index(args) as con:
        rows = search(con, args.query, limit=args.limit, kind=args.kind)
    for r in rows:
        _out(f"{r['kind']:<9} {r['full_name'] or '(anonymous)'}   [{r['module']}]")
        _out(f"          {r['signature'][:160]}")
    if not rows:
        _out("no matches")
    return 0


def cmd_index_show(args: argparse.Namespace) -> int:
    from eddie.ingest.index_db import load_body, lookup

    with _open_index(args) as con:
        rows = lookup(con, args.name)
        if not rows:
            _out("not found")
            return 1
        for r in rows[: args.max]:
            _out(f"{r['kind']} {r['full_name']}   [{r['module']}  {r['path']}:{r['start_line']}-{r['end_line']}]")
            if r["context"]:
                _out(f"  context: {r['context'][:300]}")
            _out(load_body(con, r) if not args.signature_only else r["signature"])
            _out("")
    return 0


def cmd_index_validate(args: argparse.Namespace) -> int:
    from eddie.ingest.index_db import validate_against_spine

    roots = None
    stats_json = Path(args.spine).with_name("stats.json")
    if stats_json.exists():
        roots = [r[0] for r in json.loads(stats_json.read_text()).get("project_namespaces", [])]
    with _open_index(args) as con:
        report = validate_against_spine(con, Path(args.spine), roots)
    _out(json.dumps(report, indent=2))
    return 0


# --- cone (declaration-level proof cone, pillars) ---------------------------------------------


def _cone_path(args: argparse.Namespace) -> Path:
    return Path(args.cone) if getattr(args, "cone", None) else load_settings().data_dir / "index" / "eddie_cone.sqlite"


def cmd_cone_build(args: argparse.Namespace) -> int:
    from eddie.ingest.cone import build_cone

    settings = load_settings()
    raw = settings.data_dir / "raw"
    spine = Path(args.spine) if args.spine else raw / "p0" / "spine.tsv.gz"
    pdf = Path(args.pdf) if args.pdf else raw / "pdfs" / "remark.pdf"
    build_cone(
        Path(args.index) if args.index else settings.index_path,
        _cone_path(args),
        spine_path=spine if spine.exists() else None,
        pdf_path=pdf if pdf.exists() else None,
        workers=args.workers,
    )
    return cmd_cone_stats(args)


def cmd_cone_stats(args: argparse.Namespace) -> int:
    from eddie.ingest.cone import cone_stats

    path = _cone_path(args)
    if not path.exists():
        raise ConfigError(f"no cone at {path}: run `uv run python -m eddie.cli cone build`")
    try:
        st = cone_stats(path)
    except RuntimeError as exc:
        raise ConfigError(str(exc)) from exc
    m = st["meta"]
    if getattr(args, "json", False):
        _out(json.dumps(st, indent=2))
        return 0
    decls, live, dead = int(m["decls"]), int(m["live"]), int(m["dead"])
    _out(f"cone          {path}  (built {m['built_at']}, {m['timing_total_s']} s)")
    _out(f"liveness      {live:,} live / {decls:,} decls ({100 * live / max(decls, 1):.1f}%), {dead:,} dead pruned  [oracle: {m['liveness_source']}]")
    if m["agreement"]:
        a = m["agreement"]
        _out(f"graph check   our reference graph reaches {a['graph_live']:,}: precision {a['precision']:.3f}, recall {a['recall']:.3f} vs the spine")
    _out(f"edges         {int(m['edges']):,} reference edges ({int(m['weak_edges']):,} weak), {int(m['live_edges']):,} inside the live cone; max depth {m['max_depth']}")
    _out(f"roots         {', '.join(m['roots'])}")
    _out(f"pillars       {m['pillars']}  (PDF timeline: {m['timeline_matched']}/{m['timeline_steps']} steps placed with confidence)")
    _out(f"flow          {m['flow_forward_pct']}% of cross-pillar references point forward in chapter order ({m['flow_method']})")
    for p in st["pillars"]:
        both = p["ref_in"] + p["ref_out"]
        net = (p["ref_in"] - p["ref_out"]) / both if both else 0.0
        sub = f"  ~ {p['subtitle']}" if p["subtitle"] else ""
        _out(f"  ch {p['flow_ord'] + 1:>2}  {p['tier']:<11} {p['title'][:50]:<50} live {p['live']:>8,}  dead {p['dead']:>7,}  net {net:+.2f}{sub[:80]}")
    return 0


# --- plan-budget ------------------------------------------------------------------------------


def cmd_plan_budget(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from eddie.llm.telemetry import write_json_atomic
    from eddie.planner.budget import PlanParams, build_plan
    from eddie.state.artifacts import ArtifactStore

    settings = load_settings()
    base = PlanParams()
    params = replace(
        base,
        target_usd=args.target_usd,
        tier2_usd=args.tier2_usd,
        reserve_demo_usd=args.reserve_demo_usd,
        lifetime_cap_usd=float(nano_to_usd(settings.lifetime_cap_nano)),
        daily_cap_usd=float(nano_to_usd(settings.daily_cap_nano)),
        concurrency=args.concurrency,
        fit=args.fit,
        start_date=args.start_date or "",
        worker=replace(base.worker, max_output=args.worker_max_output),
        critic=replace(base.critic, max_output=args.critic_max_output),
        arbiter=replace(base.arbiter, max_output=args.arbiter_max_output, effort=args.arbiter_effort),
        consolidator=replace(base.consolidator, max_output=args.consolidator_max_output),
        triage=replace(base.triage, max_output=args.triage_max_output),
    )
    cone = Path(args.cone) if args.cone else settings.data_dir / "index" / "eddie_cone.sqlite"
    if not cone.exists():
        raise ConfigError(f"no cone at {cone}: run `uv run python -m eddie.cli cone build` first")
    plan = build_plan(settings.index_path, cone, params)
    out = Path(args.out) if args.out else settings.data_dir / "index" / "work_plan.json"
    write_json_atomic(out, plan)
    if not args.no_db:
        ArtifactStore(settings.data_dir / "state" / "eddie_artifacts.sqlite").replace_pending_plan(plan["plan_hash"], plan["work_items"])
    t, b = plan["totals"], plan["budget"]
    _out(f"plan {plan['plan_hash']}  fit={plan['fit']}  -> {out}")
    _out(f"  Tier 1  $0      {plan['tier1']['modules']:,} modules, {plan['tier1']['decls']:,} decls mapped; {plan['tier1']['dead']:,} dead pruned")
    _out(f"  Tier 2  R1.triage   {t['tier2']['decls']:,} live decls in {t['tier2']['batches']:,} batches      worst ${t['tier2']['worst_usd']:.4f}  expected ${t['tier2']['expected_usd']:.4f}  (budget ${b['tier2_usd']:.2f})")
    _out(f"  Tier 3  R1->R2->R3  {t['tier3']['milestones']:,} milestones ({t['tier3']['mandatory']} mandatory chain), {t['tier3']['calls']:,} calls  worst ${t['tier3']['worst_usd']:.4f}  expected ${t['tier3']['expected_usd']:.4f}  (budget ${b['tier3_usd']:.2f}, retry reserve ${t['tier3']['retry_reserve_usd']:.2f})")
    _out(f"  Tier 4  R4.consolidator  {t['tier4']['calls']} calls      worst ${t['tier4']['worst_usd']:.4f}  expected ${t['tier4']['expected_usd']:.4f}")
    _out(f"  planned ${plan['planned_usd']:.4f} (worst ${plan['planned_worst_usd']:.4f}, expected ${plan['planned_expected_usd']:.4f}) of target ${b['target_usd']:.2f}")
    c = plan["coverage"]
    _out(f"  coverage  pillars {c['pillars_with_milestones']}/{c['pillars_total']}, roots included: {c['roots_included']}, dominator chain closed: {c['dominator_chain_closed']}")
    _out(f"  lifetime  cap ${b['lifetime_cap_usd']:.2f}, W-tail ${b['w_tail_usd']:.3f} at concurrency {params.concurrency} -> usable ${b['usable_lifetime_usd']:.3f}; demo reserve ${b['reserve_demo_usd']:.2f}")
    _out("  schedule  " + ", ".join(f"{d['date']} ${d['reserve_usd']:.2f}" for d in plan["schedule"]))
    for w in plan["warnings"]:
        _out(f"  WARNING   {w}")
    return 0


# --- build-landscape ----------------------------------------------------------------------------


def cmd_build_landscape(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from eddie.planner.zeta_landscape import Params, build_landscape

    settings = load_settings()
    cone = Path(args.cone) if args.cone else settings.data_dir / "index" / "eddie_cone.sqlite"
    if not cone.exists():
        raise ConfigError(f"no cone at {cone}: run `uv run python -m eddie.cli cone build` first")
    params = Params.quick() if args.quick else Params()
    if args.t_max is not None:
        step = params.t_max / (params.t_steps - 1)
        params = replace(params, t_max=args.t_max, t_steps=round(args.t_max / step) + 1)
    if args.bands is not None:
        params = replace(params, bands=args.bands)
    if args.surrogates is not None:
        params = replace(params, surrogates=args.surrogates)
    out = Path(args.out) if args.out else paths.landscape_dir()
    try:
        report = build_landscape(Path(args.index) if args.index else settings.index_path, cone, out, params, log=_out)
    except RuntimeError as exc:
        raise ConfigError(str(exc)) from exc
    for f in report["findings"]:
        _out(f"finding   [{f['status']}] {f['headline']}")
    _out("landscape $0: zeta by mpmath, the proof wave from the index and cone; no model was called")
    return 0


# --- build-mainline and build-figures ----------------------------------------------------------


def cmd_build_mainline(args: argparse.Namespace) -> int:
    from eddie.pipeline.select import open_cone
    from eddie.planner.mainline import MainlineError, build_mainline, write_mainline

    settings = load_settings()
    cone = Path(args.cone) if args.cone else settings.data_dir / "index" / "eddie_cone.sqlite"
    index = Path(args.index) if args.index else settings.index_path
    for need in (cone, index):
        if not need.exists():
            raise ConfigError(f"missing {need}: build the index and the cone first (make cone)")
    con = open_cone(cone, index)
    try:
        data = build_mainline(con)
    except MainlineError as exc:
        raise ConfigError(str(exc)) from exc
    finally:
        con.close()
    out = write_mainline(data, Path(args.out) if args.out else paths.landscape_dir())
    names = {n["id"]: n["name"] for n in data["nodes"]}
    for e in data["edges"]:
        _out(f"  {names[e['from']]} -> {names[e['to']]}: {e['hops']} step(s)" + (" (weak)" if e["weak"] else ""))
    _out(f"main line $0: {len(data['anchors'])} anchors, {len(data['nodes'])} declarations, chapters "
         f"{', '.join(str(c) for c in data['chapters_on_line'])}; wrote {out} (sha {data['sha'][:12]})")
    return 0


def cmd_build_crosswalk(args: argparse.Namespace) -> int:
    from eddie.pipeline.select import open_cone
    from eddie.planner.remark_crosswalk import CrosswalkError, build_crosswalk, write_crosswalk

    settings = load_settings()
    cone = Path(args.cone) if args.cone else settings.data_dir / "index" / "eddie_cone.sqlite"
    index = Path(args.index) if args.index else settings.index_path
    for need in (cone, index):
        if not need.exists():
            raise ConfigError(f"missing {need}: build the index and the cone first (make cone)")
    con = open_cone(cone, index)
    try:
        data = build_crosswalk(con)
    except CrosswalkError as exc:
        raise ConfigError(str(exc)) from exc
    finally:
        con.close()
    out = write_crosswalk(data, Path(args.out) if args.out else paths.landscape_dir())
    for m in data["milestones"]:
        where = ", ".join(str(c) for c in m["chapters"]) or "-"
        _out(f"  {m['n']:>2} {m['status']:<16} chapters {where:<22} {m['title']}")
    _out(f"remark crosswalk $0: {len(data['milestones'])} milestones, "
         f"{sum(len(m['anchors']) for m in data['milestones'])} live anchors checked; wrote {out} "
         f"(sha {data['sha'][:12]})")
    return 0


def cmd_build_figures(args: argparse.Namespace) -> int:
    from eddie.planner.summary_figures import build_figures, write_figures

    settings = load_settings()
    data = build_figures(settings, quick=args.quick, log=_out)
    out = write_figures(data, Path(args.out) if args.out else paths.landscape_dir())
    _out(f"summary figures $0 (mpmath, numpy; no model): wrote {out} ({out.stat().st_size:,} bytes)")
    return 0


# --- seed-demo --------------------------------------------------------------------------------


def cmd_seed_demo(args: argparse.Namespace) -> int:
    from eddie.demo.seed import SeedParams, seed_demo

    settings = load_settings()
    cone = Path(args.cone) if args.cone else settings.data_dir / "index" / "eddie_cone.sqlite"
    if not cone.exists():
        raise ConfigError(f"no cone at {cone}: run `uv run python -m eddie.cli cone build` first")
    report = seed_demo(
        cone_path=cone,
        index_path=settings.index_path,
        db_path=settings.data_dir / "state" / "eddie_artifacts.sqlite",
        artifact_dir=settings.data_dir / "artifacts",
        params=SeedParams.quick() if args.quick else SeedParams(),
        activity=not args.no_activity,
        log=_out,
    )
    for w in report["witnesses"]:
        _out(f"witness  {w['decl']:<40} {w['kind']:<11} {w['status']:<9} {w['sha256'][:12]}.{w['ext']}")
    ch = report["chapters"]
    kept = f" ({ch['kept']} already written by another source were left alone)" if ch["kept"] else ""
    _out(f"chapters {ch['stubs']} of {ch['total']} structural stubs stored{kept}")
    _out("seeded   all rows are source='seed' and labeled as not Ember output; re-running replaces them ($0)")
    return 0


# --- sandbox --------------------------------------------------------------------------------


def cmd_sandbox_run(args: argparse.Namespace) -> int:
    from eddie.sandbox.runner import Limits, SandboxRunner

    script = Path(args.script).read_text(encoding="utf-8")
    runner = SandboxRunner(limits=Limits(wall_s=args.timeout, cpu_s=int(args.timeout)))
    res = asyncio.run(runner.run(script, postprocess=not args.no_postprocess))
    _out(f"status        {res.status}  (rc={res.returncode}, {res.duration_s}s)")
    if res.stdout.strip():
        _out("stdout        " + res.stdout.strip()[:2000].replace("\n", "\n              "))
    if res.stderr.strip():
        _out("stderr        " + res.stderr.strip()[-2000:].replace("\n", "\n              "))
    for v in res.violations:
        _out(f"VIOLATION     {v['event']}: {v['detail']}")
    for a in res.artifacts:
        defects = res.qc.get(a.name, {}).get("defects")
        _out(f"artifact      {a.name:<32} {a.kind:<6} {a.bytes:>9} B  {a.store_path}" + (f"  DEFECTS {defects}" if defects else ""))
    for r in res.rejected:
        _out(f"rejected      {r}")
    return 0 if res.status == "ok" else 5


# --- run-ember (the Day 3 pipeline) -------------------------------------------------------------------


def cmd_run_ember(args: argparse.Namespace) -> int:
    from eddie.pipeline.orchestrator import RunOptions, StopRun, audit, run, status_report

    settings = _settings(args)
    db = Path(args.db) if args.db else None
    if args.action == "status":
        report = status_report(settings, db=db)
        if args.json:
            _out(json.dumps(report, indent=2, default=str))
            return 0
        label = "live database" if report.get("kind") == "live" else "not the live database"
        _out(f"run-ember     {report['db']}  ({label}; spend from the ledger)")
        for phase, info in report.get("phases", {}).items():
            steps = ", ".join(f"{kind} " + "/".join(f"{n} {st}" for st, n in sorted(c.items()))
                              for kind, c in sorted(info["steps"].items()) if kind != "call")
            _out(f"  {phase:<11} spent ${info['spent_usd']:.6f}   {steps or 'not started'}")
        for table, by_source in (report.get("rows") or {}).items():
            _out(f"  {table:<17} " + (", ".join(f"{src} {n}" for src, n in sorted(by_source.items())) or "empty"))
        if report.get("structured") == "0":
            _out("  mode          prompt-JSON (the model refused structured output)")
        return 0
    if args.action == "audit":
        problems = audit(settings, db=db)
        for p_ in problems:
            _out(f"PROBLEM  {p_}")
        _out("audit: every Ember row matches a settled, billable, tagged ledger call" if not problems
             else f"audit: {len(problems)} problem(s)")
        return 0 if not problems else 1
    if not args.phase:
        raise ConfigError("run-ember needs --phase calibrate, full-atlas, repair, expand, mainline, links, wheel or "
                          "reach-1..3")
    from eddie.pipeline.links_phase import PRODUCTS as LINK_PRODUCTS

    link_products = None
    if args.links_products:
        link_products = tuple(x.strip() for x in args.links_products.split(",") if x.strip())
        bad = [x for x in link_products if x not in LINK_PRODUCTS]
        if bad:
            raise ConfigError(f"--links-products takes {', '.join(LINK_PRODUCTS)}, not {bad[0]!r}")
    if not 0 <= args.links_figures <= 200:
        raise ConfigError("--links-figures must be within 0..200")
    if args.wheel_limit is not None and args.wheel_limit < 0:
        raise ConfigError("--wheel-limit must be 0 or more")
    if args.reach_limit is not None and args.reach_limit < 0:
        raise ConfigError("--reach-limit must be 0 or more")
    if not 1 <= args.batch_size <= 25:
        raise ConfigError("--batch-size must be within 1..25")
    if args.max_minutes is not None and not 0 < args.max_minutes <= 240:
        raise ConfigError("--max-minutes must be within (0, 240]")
    if not 0 <= args.expand_triage <= 200 or not 0 <= args.expand_witnesses <= 3:
        raise ConfigError("--expand-triage must be within 0..200 and --expand-witnesses within 0..3")
    if not 1 <= args.concurrency <= 4:
        raise ConfigError("--concurrency must be within 1..4 (the ledger admits 4 calls in flight)")
    if not 0 <= args.mainline_triage <= 20_000 or not 1 <= args.mainline_hops <= 4:
        raise ConfigError("--mainline-triage must be within 0..20000 and --mainline-hops within 1..4")
    opts = RunOptions(
        phase=args.phase, dry_run=args.dry_run, concurrency=args.concurrency, only=args.only, max_calls=args.max_calls,
        calibration_pair=not args.no_calibration_pair, triage_effort=args.triage_effort,
        arbiter_effort=args.arbiter_effort, structured=False if args.no_structured else None, force=args.force,
        sandbox=args.sandbox, sandbox_image=args.sandbox_image, batch_size=args.batch_size, db=db,
        max_minutes=args.max_minutes, expand_triage=args.expand_triage, expand_witnesses=args.expand_witnesses,
        mainline_triage=args.mainline_triage, mainline_hops=args.mainline_hops, mainline_figures=not args.no_figures,
        links_products=link_products, links_figures=args.links_figures, wheel_limit=args.wheel_limit,
        reach_limit=args.reach_limit,
    )
    if args.dry_run:
        from eddie.pipeline.forecast import as_json, forecast, render_forecast

        fc = forecast(settings, opts)
        _out(json.dumps(as_json(fc), indent=2) if args.json else "\n".join(render_forecast(fc)))
        return 0
    from eddie.pipeline.orchestrator import write_run_result

    try:
        summary = run(settings, opts, log=_out)
    except StopRun as exc:
        _err(f"refused: {exc.reason}")
        write_run_result(None, refused=exc.reason, exit_code=2)
        return 2
    write_run_result(summary)
    cost = "$0 (mock rehearsal)" if settings.backend == "mock" else format_usd(summary.cost_nano)
    _out(f"run-ember {summary.phase}: {summary.calls} calls, {cost}")
    for kind, counts in sorted(summary.steps.items()):
        if kind != "call":
            _out(f"  {kind:<12} " + ", ".join(f"{n} {st}" for st, n in sorted(counts.items())))
    for note in summary.notes:
        _out(f"  {note}")
    if summary.stopped:
        _out(f"  stopped: {summary.stopped}" + ("" if summary.hard else "  (re-run the same command to resume)"))
    return summary.exit_code


# --- the summary page's links ($0) ------------------------------------------------------------------------


def cmd_links(args: argparse.Namespace) -> int:
    """`links inventory`: every declaration the "Proof in 20 steps" page makes clickable and what the Inspector has
    for it. Read-only; the preview proof database when there is one (what the next promote ships), else the public."""
    from eddie.pipeline.links_phase import load_page
    from eddie.planner.summary_links import coverage, page_links, table

    settings = load_settings()
    page = load_page(settings.data_dir)
    rows = coverage(page_links(page), index=settings.index_path, artifacts=settings.data_dir / "state" / "eddie_artifacts.sqlite")
    if args.json:
        _out(json.dumps([{"decl_id": c.link.decl_id, "full_name": c.link.full_name, "kind": c.kind,
                          "places": list(c.link.places), "gloss": c.gloss, "drawable": c.drawable, "explained": c.explained,
                          "plot": c.plot, "step_figure": c.step_figure, "bare": c.bare} for c in rows], indent=2))
        return 0
    _out(f"summary page: {page.get('source')} summary"
         + (f" v{page['provenance']['version']}" if page.get("provenance") else "") + f"; {len(rows)} clickable declarations")
    for line in table(rows):
        _out("  " + line)
    if args.bare:
        for c in rows:
            if c.bare:
                _out(f"  bare  {c.link.full_name}  ({', '.join(c.link.places)})")
    return 0


# --- the reach pass's queue ($0) ---------------------------------------------------------------------------


def cmd_reach(args: argparse.Namespace) -> int:
    """`reach plan` writes the frozen queue of the reach pass (R1 reads the live declarations nearest to Main);
    `reach status` says, ring by ring, what has been read. Neither calls a model."""
    from eddie.pipeline import reach_phase

    settings = load_settings()
    try:
        if args.action == "plan":
            if not 1 <= args.batch_size <= 25:
                raise ConfigError("--batch-size must be within 1..25")
            if not 1 <= args.max_steps <= 60:
                raise ConfigError("--max-steps must be within 1..60")
            info = reach_phase.plan(settings, size=args.batch_size, max_steps=args.max_steps, replace=args.replace)
            if args.json:
                _out(json.dumps(info, indent=2))
                return 0
            _out(f"reach queue: {info['declarations']:,} declarations in {info['batches']:,} batches of at most "
                 f"{info['batch_size']} -> {info['path']}")
            _out(f"  sha256 {info['sha256']}")
            total = 0
            for step, ring in sorted(info["rings"].items(), key=lambda kv: int(kv[0])):
                total += ring["declarations"]
                _out(f"  step {int(step):>2}  {ring['declarations']:>7,} declarations  {ring['batches']:>5,} batches  "
                     f"(through this step: {total:,})")
            return 0
        info = reach_phase.status(settings, rehearsal=args.rehearsal)
    except reach_phase.QueueError as exc:
        raise ConfigError(str(exc)) from exc
    if args.json:
        _out(json.dumps(info, indent=2))
        return 0
    _out(f"reach queue {info['queue_sha256'][:12]}…{' (rehearsal)' if args.rehearsal else ''}: {info['read']:,} of "
         f"{info['planned']:,} planned declarations read")
    for step, ring in sorted(info["rings"].items()):
        if ring["done"] or ring["parked"] or ring["retry"]:
            _out(f"  step {step:>2}  read {ring['read']:>7,} of {ring['planned']:>7,}   batches: {ring['done']:,} done "
                 f"({ring['left_out']:,} declarations left out by their replies), {ring['parked']:,} paid and not "
                 f"stored, {ring['retry']:,} sent and never billed, {ring['queued']:,} queued")
    for phase, nano in info["stages_nano"].items():
        _out(f"  {phase}  spent {format_usd(nano)}")
    return 0


# --- micro-batches (live work, one bounded process at a time) ---------------------------------------------


def cmd_microbatch(args: argparse.Namespace) -> int:
    import datetime as dt

    from eddie import paths
    from eddie.config import (
        DAILY_OVERRIDE_CEILING_USD,
        DEFAULT_DAILY_CAP_USD,
        RUN_CAP_HARD_CEILING_USD,
    )
    from eddie.decompile.phases import DECOMPILE_PHASES
    from eddie.pipeline import microbatch as mb
    from eddie.pipeline.orchestrator import PHASES

    settings = load_settings()  # the driver spends nothing itself: no cap is taken from its own command line
    if args.action == "report":
        for line in mb.report(settings):
            _out(line)
        return 0
    cap = parse_usd(args.session_cap_usd, name="--session-cap-usd")
    if cap <= 0 or cap > RUN_CAP_HARD_CEILING_USD:
        raise ConfigError(f"--session-cap-usd must be above 0 and at most ${RUN_CAP_HARD_CEILING_USD}")
    daily = stop_line = stop_at = None
    if args.daily_cap_usd is not None:
        daily = parse_usd(args.daily_cap_usd, name="--daily-cap-usd")
        if not DEFAULT_DAILY_CAP_USD < daily <= DAILY_OVERRIDE_CEILING_USD:
            raise ConfigError(f"--daily-cap-usd must be above ${DEFAULT_DAILY_CAP_USD} (the default needs no flag) and at "
                              f"most ${DAILY_OVERRIDE_CEILING_USD}")
        if not check_dated_confirmation(daily, args.confirm_daily):
            raise ConfigError(f"--daily-cap-usd {daily} needs --confirm-daily {daily}:<today's date>")
    elif args.confirm_daily:
        raise ConfigError("--confirm-daily confirms --daily-cap-usd: give both or neither")
    if args.ledger_stop_usd is not None:
        stop_line = parse_usd(args.ledger_stop_usd, name="--ledger-stop-usd")
        if stop_line <= 0 or stop_line > CONTEST_HARD_CEILING_USD:
            raise ConfigError(f"--ledger-stop-usd must be above 0 and at most ${CONTEST_HARD_CEILING_USD}")
    if args.stop_at is not None:
        try:
            stop_at = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(args.stop_at))
        except ValueError as exc:
            raise ConfigError("--stop-at takes a local time today, HH:MM") from exc
    decompile = args.kind == "decompile"
    allowed = DECOMPILE_PHASES if decompile else tuple(ph for ph in PHASES if ph not in DECOMPILE_PHASES)
    if args.phase not in allowed:
        raise ConfigError(f"--phase for --kind {args.kind} must be one of {', '.join(allowed)}")
    if decompile and not args.db:
        raise ConfigError("--kind decompile needs --db (the preview database)")
    extra = list(args.extra or [])
    if extra[:1] == ["--"]:
        extra = extra[1:]
    owned = {"--run-cap-usd", "--max-spend-usd", "--confirm-run-cap", "--phase", "--provider", "--db", "--dry-run",
             "--resume-at-cap"}
    clash = [x for x in extra if x.split("=", 1)[0] in owned]
    if clash:
        raise ConfigError(f"{clash[0]} is set by the driver for every batch: leave it out of the command")
    wrapper = Path(args.wrapper).expanduser() if args.wrapper else paths.repo_root() / "scripts" / "ember-live.sh"
    if not wrapper.exists():
        raise ConfigError(f"no live wrapper at {wrapper}")
    session = mb.Session(kind=args.kind, phase=args.phase, session_cap_nano=usd_to_nano(cap),
                         confirm=args.confirm_session or "", extra=extra, db=Path(args.db).expanduser() if args.db else None,
                         wrapper=wrapper, calibrate=args.calibrate, max_batches=args.max_batches,
                         daily_cap_nano=usd_to_nano(daily) if daily is not None else None,
                         confirm_daily=args.confirm_daily or "",
                         ledger_stop_nano=usd_to_nano(stop_line) if stop_line is not None else None, stop_at=stop_at)
    res = mb.run_session(session, settings, log=_out)
    if args.json:
        _out(json.dumps(res, indent=2, default=str))
    return {"finished": 0, "calibrated": 0, "cap-reached": 3, "stopped": 3, "refused": 2, "tripped": 4}[res["status"]]


# --- decompile (Lean-to-human proof chapters, eddie/decompile/) ------------------------------------------


def _chapter_list(raw: str | None) -> tuple[int, ...] | None:
    if not raw or raw.strip().lower() == "all":
        return None
    try:
        return tuple(int(x) for x in raw.split(",") if x.strip())
    except ValueError as exc:
        raise ConfigError("--chapters takes chapter numbers like 20,3 (or all)") from exc


def cmd_decompile_bundle(args: argparse.Namespace) -> int:
    from eddie.decompile.bundle import build_bundle
    from eddie.decompile.mathlib import MathlibIndex
    from eddie.pipeline.select import open_cone
    from eddie.planner.chapters import chapter_facts

    settings = load_settings()
    con = open_cone(settings.data_dir / "index" / "eddie_cone.sqlite", settings.index_path)
    try:
        facts = chapter_facts(con)
        f = next((x for x in facts if x["chapter"] == args.chapter), None)
        if f is None:
            raise ConfigError(f"no chapter {args.chapter} (there are {len(facts)})")
        b = build_bundle(con, f["slug"], profile=args.profile, mathlib=MathlibIndex.load(settings.data_dir), facts=facts)
    finally:
        con.close()
    if args.json:
        _out(json.dumps(b.to_json(), indent=2, ensure_ascii=False))
        return 0
    _out(b.render())
    _out("")
    _out(f"chapter {b.chapter} ({b.slug}): {len(b.own)} declarations + {len(b.imported)} imported + {len(b.mathlib)} "
         f"Mathlib, {b.bytes:,} of {b.budget_bytes:,} bytes ({b.profile} profile), bundle {b.sha256[:12]}"
         + ("; " + "; ".join(b.notes) if b.notes else ""))
    return 0


def _products(raw: str | None) -> tuple[str, ...] | None:
    from eddie.decompile.run import PRODUCTS

    if not raw or raw.strip().lower() == "all":
        return None
    picked = tuple(dict.fromkeys(x.strip().lower() for x in raw.split(",") if x.strip()))
    bad = [x for x in picked if x not in PRODUCTS]
    if bad:
        raise ConfigError(f"--products takes {', '.join(PRODUCTS)} (or all), not {bad[0]!r}")
    return tuple(x for x in PRODUCTS if x in picked)


def _decompile_dry_run(args: argparse.Namespace, provider: str, db: Path, opts: Any) -> int:
    """$0: the per-product forecast. No gateway, no governor (a billable one registers a run in the real
    ledger), no key, and the preview database is opened read-only."""
    from dataclasses import replace as _replace

    from eddie.config import DEFAULT_RUN_CAP_USD
    from eddie.decompile.estimate import forecast_products, render_products
    from eddie.decompile.provider import BACKEND_FOR
    from eddie.decompile.run import products_for

    settings = load_settings()
    settings = _replace(settings, backend=BACKEND_FOR[provider], allow_live_ember=False)
    cap = parse_usd(args.max_spend_usd, name="--max-spend-usd") if args.max_spend_usd else DEFAULT_RUN_CAP_USD
    fc = forecast_products(settings, provider=provider, chapters=opts.chapters, passes=opts.passes,
                           products=products_for(opts), r3_fix=opts.r3_fix, db=db, cap_nano=usd_to_nano(cap),
                           profile=opts.profile, phase=opts.phase, r3_effort=opts.r3_effort)
    for line in render_products(fc):
        _out(line)
    return 0 if (provider != "ember" or fc.fits) else 3


def cmd_decompile_run(args: argparse.Namespace) -> int:
    from eddie.decompile.provider import check_lock, ledger_snapshot, resolve_provider, settings_for
    from eddie.llm.transport import key_is_held
    from eddie.pipeline.orchestrator import RunOptions, StopRun, run

    provider = resolve_provider(args.provider, os.environ)
    if args.provider and args.provider.strip().lower() == "local":
        _out("note: --provider local is now called gemma4")
    db = Path(args.db).expanduser()
    if not 1 <= args.passes <= 6:
        raise ConfigError("--passes must be within 1..6")
    if args.max_minutes is not None and not 0 < args.max_minutes <= 240:
        raise ConfigError("--max-minutes must be within (0, 240]")
    from eddie.decompile.phases import DECOMPILE_PHASES
    from eddie.decompile.run import AUDIT_EFFORTS, MAX_FIX_ROUNDS

    if not 0 <= args.r3_fix <= MAX_FIX_ROUNDS:
        raise ConfigError(f"--r3-fix must be within 0..{MAX_FIX_ROUNDS} (fix rounds behind a version, counted across runs)")
    if args.r3_effort not in AUDIT_EFFORTS:
        raise ConfigError(f"--r3-effort must be one of {', '.join(AUDIT_EFFORTS)}")
    if args.phase not in DECOMPILE_PHASES:
        raise ConfigError(f"--phase must be one of {', '.join(DECOMPILE_PHASES)}")
    opts = RunOptions(phase=args.phase, concurrency=1, db=db, chapters=_chapter_list(args.chapters), passes=args.passes,
                      provider=provider, profile=args.profile, katex=not args.no_katex, max_calls=args.max_calls,
                      max_minutes=args.max_minutes, products=_products(args.products), r3_fix=args.r3_fix,
                      r3_effort=args.r3_effort)
    if args.dry_run:
        return _decompile_dry_run(args, provider, db, opts)
    check_lock(provider, os.environ, key_held=key_is_held())
    if provider == "ember":
        if args.max_spend_usd is None:
            raise ConfigError("--provider ember needs --max-spend-usd (this run's spend ceiling; above $0.10 it also "
                              "needs --confirm-run-cap <amount>:<today's date>)")
        args.run_cap_usd = args.max_spend_usd
    elif args.max_spend_usd is not None:
        _out("note: --max-spend-usd applies to --provider ember only; this run costs $0")
    settings = settings_for(_settings(args), provider)
    canonical = settings.data_dir / "state" / "eddie_artifacts.sqlite"
    if db.resolve() == canonical.resolve():
        raise ConfigError("refusing to write proof chapters into the canonical eddie_artifacts.sqlite: use a preview "
                          "database such as data/state/proof_preview.sqlite")
    if args.no_katex and provider != "mock":
        raise ConfigError("--no-katex is for mock rehearsals only: real chapters must pass the KaTeX check")
    if provider == "ember":
        from eddie.decompile.estimate import forecast_products, render_products
        from eddie.decompile.run import products_for

        fc = forecast_products(settings, provider=provider, chapters=opts.chapters, passes=opts.passes,
                               products=products_for(opts), r3_fix=opts.r3_fix, db=db, cap_nano=settings.run_cap_nano,
                               profile=opts.profile, phase=opts.phase, r3_effort=opts.r3_effort)
        for line in render_products(fc):
            _out(line)
        if args.resume_at_cap:
            # a micro-batch: the run may stop at its cap and the next batch resumes it, so the whole selection
            # need not fit; only a call whose hold could never fit one batch is refused
            why = fc.batch_refusal(settings.batch_cap_nano)
            if why:
                raise ConfigError(f"{why}; no micro-batch can send it")
            if not fc.fits:
                _out("  --resume-at-cap: the selection is larger than this batch; the run stops at its cap and the next "
                     "batch resumes it")
        elif not fc.fits:
            raise ConfigError(f"{fc.refusal}; raise --max-spend-usd (it counts the phase's earlier spend) or run fewer "
                              "chapters or products")
    from eddie.pipeline.orchestrator import write_run_result

    before = ledger_snapshot(settings)
    try:
        summary = run(settings, opts, log=_out)
    except StopRun as exc:
        _err(f"refused: {exc.reason}")
        write_run_result(None, refused=exc.reason, exit_code=2)
        return 2
    write_run_result(summary)
    after = ledger_snapshot(settings)
    cost = format_usd(summary.cost_nano) if provider == "ember" else "$0 (shadow-priced only)"
    _out(f"decompile ({provider}): {summary.calls} calls, {cost}; preview database {db}")
    for kind, counts in sorted(summary.steps.items()):
        if kind != "call":
            _out(f"  {kind:<10} " + ", ".join(f"{n} {st}" for st, n in sorted(counts.items())))
    for note in summary.notes:
        _out(f"  {note}")
    if summary.stopped:
        _out(f"  stopped: {summary.stopped}" + ("" if summary.hard else "  (re-run the same command to resume)"))
    if provider != "ember":
        if before is None:
            _out("  Ember ledger: not initialized on this machine, so nothing could be spent")
        else:
            _out(f"  Ember ledger before: {format_usd(before['committed_nano'])} committed, {before['settled']} settled calls")
            _out(f"  Ember ledger after:  {format_usd(after['committed_nano']) if after else '?'} committed, "
                 f"{after['settled'] if after else '?'} settled calls")
            if before != after:
                _err("WARNING: the Ember ledger changed during a $0 run")
                return 5
            _out("  Ember spend this run: $0.000000 (the ledger is unchanged)")
    return summary.exit_code


def cmd_decompile_show(args: argparse.Namespace) -> int:
    import sqlite3

    db = Path(args.db).expanduser()
    if not db.exists():
        raise ConfigError(f"no preview database at {db}")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        sql = "SELECT * FROM proof_chapters" + (" WHERE chapter = ?" if args.chapter else "") + " ORDER BY chapter, version"
        rows = con.execute(sql, (args.chapter,) if args.chapter else ()).fetchall()
    finally:
        con.close()
    if not rows:
        _out("no proof chapters yet")
        return 0
    if args.text:
        pick = [r for r in rows if (args.version is None or r["version"] == args.version)]
        r = pick[-1] if pick else rows[-1]
        _out(f"chapter {r['chapter']} version {r['version']} (pass {r['pass']}, {r['status']}, {r['provider']} "
             f"{r['model'] or ''})")
        _out(f"HEADLINE: {r['headline']}")
        _out("")
        _out(r["proof_md"])
        if r["review_md"]:
            _out("")
            _out("REVIEW NOTES:")
            _out(r["review_md"])
        for p_ in json.loads(r["problems"]):
            _out(f"PROBLEM  {p_}")
        if r["status"] == "passing":
            for p_ in _recheck_row(db, r):
                _out(f"NOW FAILS  {p_}")
        for w in json.loads(r["warnings"]):
            _out(f"warning  {w}")
        return 0
    _out(f"{'ch':>3} {'ver':>3} {'pass':>4} {'status':<8} {'provider':<8} {'words':>5} {'tags':>4} {'math':>4} "
         f"{'problems':>8} {'warn':>4} {'in':>6} {'out':>6}  model")
    stale = 0
    for r in rows:
        stats = json.loads(r["stats"] or "{}")
        status = r["status"]
        if status == "passing" and _recheck_row(db, r):
            status, stale = "passing*", stale + 1
        _out(f"{r['chapter']:>3} {r['version']:>3} {r['pass']:>4} {status:<8} {r['provider']:<8} "
             f"{stats.get('words', 0):>5} {stats.get('tags', 0):>4} {stats.get('formulas', 0):>4} "
             f"{len(json.loads(r['problems'])):>8} {len(json.loads(r['warnings'])):>4} {r['input_tokens'] or 0:>6} "
             f"{r['output_tokens'] or 0:>6}  {r['model'] or ''}")
    if stale:
        _out(f"* passed when stored, fails today's checks: never shown ({stale} version{'s' if stale > 1 else ''}; "
             "--text lists why)")
    return 0


def _recheck_row(db: Path, row: Mapping[str, Any]) -> list[str]:
    import sqlite3

    from eddie.decompile.store import recheck

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        b = con.execute("SELECT bundle_json FROM proof_bundles WHERE sha256 = ?", (row["bundle_sha256"],)).fetchone()
    finally:
        con.close()
    return recheck(row["headline"], row["proof_md"], json.loads(b[0])) if b else []


def cmd_decompile_estimate(args: argparse.Namespace) -> int:
    from eddie.decompile.estimate import as_json, estimate, render

    settings = load_settings()
    est = estimate(settings, chapters=_chapter_list(args.chapters), max_passes=args.passes,
                   local_db=Path(args.db).expanduser() if args.db else None, deep_dive_lemmas=args.deep_dive_lemmas,
                   menu=args.menu)
    if args.json:
        payload = as_json(est, args.passes)
        if args.menu:
            from eddie.decompile.estimate import menu_rows

            payload["menu"] = menu_rows(est)
        _out(json.dumps(payload, indent=2))
        return 0
    for line in render(est, args.passes):
        _out(line)
    if args.menu:
        from eddie.decompile.estimate import render_menu

        for line in render_menu(est):
            _out(line)
    return 0


def cmd_decompile_report(args: argparse.Namespace) -> int:
    from eddie.decompile.report import write_reports

    settings = load_settings()
    chapters = _chapter_list(args.chapters) or tuple(range(1, 21))
    db = Path(args.db).expanduser()
    if not db.exists():
        raise ConfigError(f"no preview database at {db}")
    for path in write_reports(db, list(chapters), Path(args.out).expanduser(),
                              artifacts_db=settings.data_dir / "state" / "eddie_artifacts.sqlite", ledger=settings.ledger_path,
                              phase=getattr(args, "phase", "decompile")):
        _out(f"wrote {path}")
    return 0


def cmd_decompile_promote(args: argparse.Namespace) -> int:
    from eddie.decompile.promote import PromoteError, promote

    settings = load_settings()
    preview = Path(args.src).expanduser()
    try:
        info = promote(settings, preview, out=Path(args.out).expanduser() if args.out else None, log=_out,
                       allow_stale_summary=args.allow_stale_summary)
    except PromoteError as exc:
        raise ConfigError(str(exc)) from exc
    _out(f"promoted {info['chapters']} Ember chapters, {info['audits']} R3 audits, {info['examples']} worked examples"
         + (f", the main line (version {info['mainline']})" if info["mainline"] else "")
         + (f" and summary version {info['summary']}" if info["summary"] else " (no summary)")
         + (f" with its R3 audit ({info['summary_audit']})" if info["summary_audit"] else "") + f" -> {info['path']}")
    _out("  statements only; receipts rebuilt from the ledger; the next `release build` ships it")
    return 0


def cmd_decompile_products(args: argparse.Namespace) -> int:
    """The audits, worked examples and summaries in a preview database."""
    import sqlite3

    db = Path(args.db).expanduser()
    if not db.exists():
        raise ConfigError(f"no preview database at {db}")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "proof_audits" in tables:
            _out("R3 audits")
            for r in con.execute("SELECT * FROM proof_audits ORDER BY chapter, id"):
                _out(f"  ch {r['chapter']:>2} v{r['chapter_version']:<3} round {r['round']} {r['status']:<8} {r['source']:<7} "
                     f"{r['verdict'] or '-':<11} {len(json.loads(r['items']))} items, {len(json.loads(r['problems']))} problems")
                if args.text and r["status"] == "passing":
                    for line in (r["notes_md"] or "").splitlines():
                        _out(f"      {line}")
        if "proof_examples" in tables:
            _out("worked examples")
            for r in con.execute("SELECT * FROM proof_examples ORDER BY chapter, id"):
                _out(f"  ch {r['chapter']:>2} v{r['chapter_version']:<3} {r['status']:<8} {r['source']:<7} {r['title'] or ''}")
                for p_ in json.loads(r["problems"])[:4]:
                    _out(f"      PROBLEM  {p_}")
                if args.text and r["status"] == "passing":
                    for line in (r["example_md"] or "").splitlines():
                        _out(f"      {line}")
        if "proof_summaries" in tables:
            _out("summaries")
            for r in con.execute("SELECT * FROM proof_summaries ORDER BY version"):
                _out(f"  v{r['version']:<3} {r['status']:<8} {r['source']:<7} {r['title'] or ''} "
                     f"({len(json.loads(r['steps']))} steps)")
                for p_ in json.loads(r["problems"])[:6]:
                    _out(f"      PROBLEM  {p_}")
        if "summary_audits" in tables:
            _out("R3 audits of the summary")
            for r in con.execute("SELECT * FROM summary_audits ORDER BY id"):
                findings = [i for i in json.loads(r["items"]) if i["verdict"] != "faithful"]
                _out(f"  v{r['summary_version']:<3} round {r['round']} {r['status']:<8} {r['source']:<7} "
                     f"{r['verdict'] or '-':<11} {len(json.loads(r['items']))} items, {len(findings)} findings")
                if args.text and r["status"] == "passing":
                    for line in (r["notes_md"] or "").splitlines():
                        _out(f"      {line}")
    finally:
        con.close()
    return 0


def cmd_decompile_mathlib_fetch(args: argparse.Namespace) -> int:
    from eddie.decompile.mathlib import PREFIXES, build_refs, pinned_rev, refs_root
    from eddie.ingest.fetch import fetch_mathlib_subset

    settings = load_settings()
    lean_root = settings.data_dir / "raw" / "extracted" / "lean"
    rev = args.rev or pinned_rev(lean_root)
    if not rev:
        raise ConfigError(f"no Mathlib revision: pass --rev (none pinned in {lean_root / 'lake-manifest.json'})")
    target = refs_root(settings.data_dir) / rev
    src = asyncio.run(fetch_mathlib_subset(rev, target, PREFIXES, force=args.force, log=_out))
    info = build_refs(src, target / "refs.json", rev=rev)
    _out(f"mathlib {rev[:12]}: {info['files']} files, {info['decls']:,} declarations -> {target / 'refs.json'}")
    return 0


# --- release (a read-only data release for the cluster) -------------------------------------------------


def cmd_release_build(args: argparse.Namespace) -> int:
    from eddie.release import ReleaseError, build_release

    settings = load_settings()
    try:
        info = build_release(settings, Path(args.out))
    except ReleaseError as exc:
        raise ConfigError(str(exc)) from exc
    _out(json.dumps(info) if args.json else
         f"release {info['id']}: {info['files']} files, {info['bytes'] / 1e9:.2f} GB, {info['artifacts']} artifacts, "
         f"media {info['media_mode'] or 'none'}" + (f" ({info['media_cut']} cut)" if info.get("media_cut") else "")
         + (f"; {len(info['missing_artifacts'])} referenced artifacts missing" if info["missing_artifacts"] else ""))
    return 0


# --- media (the demo film) ----------------------------------------------------------------------------


def cmd_media_sync(args: argparse.Namespace) -> int:
    from eddie import media
    from eddie.media_sync import SyncError, sync_local, sync_youtube

    target = Path(args.media_dir) if args.media_dir else media.media_dir()
    if args.youtube and (args.cut or args.expect_sha256):
        raise ConfigError("--cut and --expect-sha256 apply to a local sync; a YouTube upload is always the final cut")
    try:
        if args.youtube:
            sync_youtube(args.youtube, media_dir=target, log=_out, poster_at=args.poster_at)
        else:
            sync_local(media_dir=target, demo_dir=Path(args.demo_dir).expanduser(),
                       src=Path(args.src).expanduser() if args.src else None, poster_at=args.poster_at, log=_out,
                       cut=args.cut, expect_sha256=args.expect_sha256)
    except (SyncError, media.MediaError) as exc:
        raise ConfigError(str(exc)) from exc
    return 0


# --- parser ---------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m eddie.cli", description="Eddie: Lean 4 proof decompiler")
    parser.add_argument("--run-cap-usd", help="raise this process's spend cap (needs confirmation above $0.10)")
    parser.add_argument("--confirm-run-cap", help="non-interactive confirmation: <amount>:<YYYY-MM-DD>")
    sub = parser.add_subparsers(dest="cmd", required=True)

    budget = sub.add_parser("budget", help="spend governor").add_subparsers(dest="action", required=True)
    p = budget.add_parser("status", help="caps, spend, breaker, anchor")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_budget_status)
    p = budget.add_parser("init", help="create THE canonical ledger + anchor (once)")
    p.add_argument("--dashboard-usd", help="spend Meta's dashboard already shows since Nov 23")
    p.add_argument("--lifetime-cap-usd", help=f"default from env ({DEFAULT_LIFETIME_CAP_USD}), max {CONTEST_HARD_CEILING_USD}")
    p.add_argument("--recover", action="store_true", help="re-create a lost ledger (needs --dashboard-usd >= high-water)")
    p.add_argument("--note")
    p.add_argument("--yes", action="store_true", help="skip the typed confirmation (requires --dashboard-usd)")
    p.set_defaults(func=cmd_budget_init)
    p = budget.add_parser("export-trace", help="write eddie_ember_telemetry.json (proof of usage)")
    p.add_argument("--out")
    p.add_argument("--include-shadow", action="store_true")
    p.set_defaults(func=cmd_budget_export)
    p = budget.add_parser("adjust", help="record spend made outside Eddie (playground, curl)")
    p.add_argument("--usd", required=True)
    p.add_argument("--note", required=True)
    p.set_defaults(func=cmd_budget_adjust)
    p = budget.add_parser("trip", help="kill switch: refuse every Ember call")
    p.add_argument("--reason", default="manual trip")
    p.set_defaults(func=cmd_budget_trip)
    p = budget.add_parser("reset-breaker", help="close the breaker and remove the kill switch")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_budget_reset)
    p = budget.add_parser("set-lifetime-cap", help="change the persisted lifetime cap")
    p.add_argument("amount")
    p.add_argument("--confirm", required=True)
    p.set_defaults(func=cmd_budget_set_cap)

    llm = sub.add_parser("llm", help="gateway utilities").add_subparsers(dest="action", required=True)
    p = llm.add_parser("ping", help="one tiny call through the full governor pipeline")
    p.add_argument("--region", required=True)
    p.add_argument("--effort", required=True)
    p.add_argument("--max-output-tokens", type=int, required=True)
    p.add_argument("--summary", choices=["auto", "concise", "detailed"])
    p.add_argument("--prompt", default="Reply with the single word: ready")
    p.set_defaults(func=cmd_llm_ping)

    index = sub.add_parser("index", help="$0 structural index").add_subparsers(dest="action", required=True)
    p = index.add_parser("build", help="parse every .lean file into the SQLite FTS5 + graph index")
    p.add_argument("--src", required=True, help="extracted archive or sample tree")
    p.add_argument("--workers", type=int)
    p.add_argument("--index")
    p.set_defaults(func=cmd_index_build)
    p = index.add_parser("stats", help="counts, graph summary and the Ember cost forecast")
    p.add_argument("--index")
    p.add_argument("--json", action="store_true")
    p.add_argument("--output-tokens", type=int, default=16, help="assumed output tokens per decl in the forecast")
    p.set_defaults(func=cmd_index_stats)
    p = index.add_parser("search", help="full-text search over names, signatures and docstrings")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--kind")
    p.add_argument("--index")
    p.set_defaults(func=cmd_index_search)
    p = index.add_parser("show", help="print a declaration, loading its body by byte offsets")
    p.add_argument("name")
    p.add_argument("--max", type=int, default=3)
    p.add_argument("--signature-only", action="store_true")
    p.add_argument("--index")
    p.set_defaults(func=cmd_index_show)
    p = index.add_parser("validate-spine", help="recall of parsed names against p0/spine.tsv.gz")
    p.add_argument("spine")
    p.add_argument("--index")
    p.set_defaults(func=cmd_index_validate)

    cone = sub.add_parser("cone", help="declaration-level live proof cone + pillars").add_subparsers(dest="action", required=True)
    p = cone.add_parser("build", help="reference graph, liveness, dominators, scores, pillars, zoom tree")
    p.add_argument("--index")
    p.add_argument("--cone")
    p.add_argument("--spine", help="liveness oracle (default data/raw/p0/spine.tsv.gz when present)")
    p.add_argument("--pdf", help="companion PDF for pillar titles (default data/raw/pdfs/remark.pdf)")
    p.add_argument("--workers", type=int)
    p.set_defaults(func=cmd_cone_build)
    p = cone.add_parser("stats", help="liveness, graph agreement and the pillar list")
    p.add_argument("--cone")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_cone_stats)

    p = sub.add_parser("plan-budget", help="exact tiered Ember work plan fitted inside a target budget")
    p.add_argument("--target-usd", type=float, default=6.50)
    p.add_argument("--tier2-usd", type=float, default=2.00)
    p.add_argument("--reserve-demo-usd", type=float, default=1.50)
    p.add_argument("--fit", choices=["worst", "expected"], default="worst")
    p.add_argument("--concurrency", type=int, default=1)
    p.add_argument("--start-date", help="first day of the schedule (YYYY-MM-DD, default tomorrow)")
    p.add_argument("--triage-max-output", type=int, default=2048)
    p.add_argument("--worker-max-output", type=int, default=4096)
    p.add_argument("--critic-max-output", type=int, default=1024)
    p.add_argument("--arbiter-max-output", type=int, default=8192)
    p.add_argument("--arbiter-effort", default="xhigh", choices=["high", "xhigh", "max"])
    p.add_argument("--consolidator-max-output", type=int, default=16384)
    p.add_argument("--cone")
    p.add_argument("--out")
    p.add_argument("--no-db", action="store_true", help="do not load the queue into eddie_artifacts.sqlite")
    p.set_defaults(func=cmd_plan_budget)

    p = sub.add_parser("build-landscape", help="$0 zeta terrain + the proof's Dirichlet wave for the 3D critical strip")
    p.add_argument("--index")
    p.add_argument("--cone")
    p.add_argument("--out", help="output directory (default data/index/landscape)")
    p.add_argument("--quick", action="store_true", help="tiny grids (a second); for smoke tests")
    p.add_argument("--t-max", type=float, help="top of the box (default 60)")
    p.add_argument("--bands", type=int, help="harmonic bands (default 8)")
    p.add_argument("--surrogates", type=int, help="torus surrogates for the chance baseline (default 199, 0 skips)")
    p.set_defaults(func=cmd_build_landscape)

    p = sub.add_parser("build-mainline", help="$0 the main line: exact reference paths from the theta chain to RH")
    p.add_argument("--index")
    p.add_argument("--cone")
    p.add_argument("--out", help="output directory (default data/index/landscape)")
    p.set_defaults(func=cmd_build_mainline)

    p = sub.add_parser("build-crosswalk", help="$0 the remark's 20 milestones checked against live Lean declarations")
    p.add_argument("--index")
    p.add_argument("--cone")
    p.add_argument("--out", help="output directory (default data/index/landscape)")
    p.set_defaults(func=cmd_build_crosswalk)

    p = sub.add_parser("build-figures", help="$0 data for the summary's figures: ζ in polar form and the √x ceiling")
    p.add_argument("--out", help="output directory (default data/index/landscape)")
    p.add_argument("--quick", action="store_true", help="small grids (seconds); for smoke tests")
    p.set_defaults(func=cmd_build_figures)

    p = sub.add_parser("seed-demo", help="$0 sandbox witnesses for the explorer (labeled seed, never Ember)")
    p.add_argument("--cone")
    p.add_argument("--quick", action="store_true", help="small grids (seconds); for smoke tests")
    p.add_argument("--no-activity", action="store_true", help="do not mark a brain region as active")
    p.set_defaults(func=cmd_seed_demo)

    sandbox = sub.add_parser("sandbox", help="guarded script runner").add_subparsers(dest="action", required=True)
    p = sandbox.add_parser("run", help="run a generated script; collect plots/audio + spectrograms + QC")
    p.add_argument("script")
    p.add_argument("--timeout", type=float, default=30.0)
    p.add_argument("--no-postprocess", action="store_true")
    p.set_defaults(func=cmd_sandbox_run)

    p = sub.add_parser("run-ember", help="the 4-region Ember pipeline: --phase calibrate, then --phase full-atlas")
    p.add_argument("action", nargs="?", default="run", choices=["run", "status", "audit"])
    p.add_argument("--phase", choices=["calibrate", "full-atlas", "repair", "expand", "mainline", "links", "wheel",
                                       "reach-1", "reach-2", "reach-3"])
    p.add_argument("--dry-run", action="store_true", help="forecast the phase's worst case and expected cost; calls nothing")
    p.add_argument("--concurrency", type=int, default=3)
    p.add_argument("--only", help="one chapter slug")
    p.add_argument("--max-calls", type=int, help="stop scheduling after this many model calls")
    p.add_argument("--max-minutes", type=float, help="stop sending at this wall-clock deadline, then drain")
    p.add_argument("--expand-triage", type=int, default=30, help="expand: declarations per chapter beyond the first 40")
    p.add_argument("--expand-witnesses", type=int, default=2, help="expand: new flagships per chapter (0..3)")
    p.add_argument("--mainline-triage", type=int, default=2_000,
                   help="mainline: declarations R1 glosses on and near the main line, at most")
    p.add_argument("--mainline-hops", type=int, default=2, help="mainline: dependency steps out from the main line (1..4)")
    p.add_argument("--no-figures", action="store_true", help="mainline: gloss only (the summary's figures are not drawn)")
    p.add_argument("--links-products", help="links: gloss,figure,audit (default: all three)")
    p.add_argument("--links-figures", type=int, default=15,
                   help="links: figures the phase may start in all, for declarations R1 rated drawable (0..200)")
    p.add_argument("--wheel-limit", type=int, help="wheel: unread chokepoint theorems to plan, at most (default: all)")
    p.add_argument("--reach-limit", type=int, help="reach: only the first N batches of the frozen queue (default: all)")
    p.add_argument("--no-calibration-pair", action="store_true", help="skip calibrate's checklist-free first draft")
    p.add_argument("--triage-effort", choices=["low", "minimal"], default="low")
    p.add_argument("--arbiter-effort", choices=["high", "xhigh"], default="high")
    p.add_argument("--no-structured", action="store_true", help="prompt-JSON mode (no text.format)")
    p.add_argument("--force", action="store_true", help="full-atlas without a finished calibrate")
    p.add_argument("--sandbox", choices=["docker", "process"], help="default: docker for live Ember, process otherwise")
    p.add_argument("--sandbox-image", default="eddie-sandbox:local")
    p.add_argument("--batch-size", type=int, default=18, help="declarations per R1.triage call (1..25)")
    p.add_argument("--db", help="artifacts database (default: the canonical one live, rehearsal.sqlite otherwise)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_run_ember)

    lk = sub.add_parser("links", help="the summary page's clickable declarations").add_subparsers(dest="action", required=True)
    p = lk.add_parser("inventory", help="$0: every clickable declaration on the summary page and what it opens")
    p.add_argument("--bare", action="store_true", help="also list the links that open to a bare signature")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_links)

    rc = sub.add_parser("reach", help="the reach pass's frozen queue: R1 reads the live declarations nearest to Main"
                        ).add_subparsers(dest="action", required=True)
    p = rc.add_parser("plan", help="$0: write the queue once (data/state/reach_queue.json)")
    p.add_argument("--max-steps", type=int, default=13, help="plan the rings up to this many steps from Main")
    p.add_argument("--batch-size", type=int, default=25, help="declarations per R1 call (1..25)")
    p.add_argument("--replace", action="store_true", help="write it again (refused once any batch was sent)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reach)
    p = rc.add_parser("status", help="$0: per step what is planned, read, parked and queued; per stage what it spent")
    p.add_argument("--rehearsal", action="store_true", help="the mock rehearsal's database and shadow ledger")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reach)

    mbp = sub.add_parser("microbatch", help="live work in micro-batches: one process per batch, a health check between"
                         ).add_subparsers(dest="action", required=True)
    p = mbp.add_parser("run", help="run a live phase in batches of at most the batch cap ($0.10), each health-checked")
    p.add_argument("--kind", choices=["run-ember", "decompile"], required=True)
    p.add_argument("--phase", required=True)
    p.add_argument("--session-cap-usd", required=True, help="the most this session may add to the ledger")
    p.add_argument("--confirm-session", help="<session cap>:<YYYY-MM-DD>: the one confirmation; per-batch tokens are "
                                             "minted from it, for that date only")
    p.add_argument("--db", help="decompile: the preview database")
    p.add_argument("--calibrate", action="store_true", help="run exactly one batch, then stop for a look")
    p.add_argument("--max-batches", type=int, default=40)
    p.add_argument("--daily-cap-usd", help="a rolling 24 h cap above the default, for today's batches only (needs "
                                           "--confirm-daily; never above the code's override ceiling)")
    p.add_argument("--confirm-daily", help="<daily cap>:<YYYY-MM-DD>: valid on that date only")
    p.add_argument("--ledger-stop-usd", help="no batch starts if the ledger plus that batch would pass this total")
    p.add_argument("--stop-at", help="local time today, HH:MM: no batch starts after it, and a batch ends by it")
    p.add_argument("--wrapper", help="default: scripts/ember-live.sh")
    p.add_argument("--json", action="store_true")
    p.add_argument("extra", nargs=argparse.REMAINDER,
                   help="after --: the live command's own arguments (chapters, products, efforts); the driver adds the "
                        "phase, the caps and their confirmations")
    p.set_defaults(func=cmd_microbatch)
    p = mbp.add_parser("report", help="every session and batch on record ($0)")
    p.set_defaults(func=cmd_microbatch)

    dc = sub.add_parser("decompile", help="Lean-to-human proof chapters (preview database; Ember only with --provider ember)"
                        ).add_subparsers(dest="action", required=True)
    p = dc.add_parser("bundle", help="print one chapter's mathematical source and its size ($0, no model)")
    p.add_argument("--chapter", type=int, required=True)
    p.add_argument("--profile", choices=["local", "ember"], default="local")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_decompile_bundle)
    p = dc.add_parser("run", help="proof chapters, R3 audits, worked examples and the summary, into a preview database")
    p.add_argument("--provider", choices=["mock", "gemma4", "local", "ember"],
                   help="default: EDDIE_PROVIDER or gemma4 (local is its old name); ember only when named here")
    p.add_argument("--chapters", required=True, help="chapter numbers, e.g. 20,3 (or all)")
    p.add_argument("--passes", type=int, default=2, help="1 draft + (N-1) critique-and-refine passes (1..6)")
    p.add_argument("--db", required=True, help="the preview database (never the canonical eddie_artifacts.sqlite)")
    p.add_argument("--profile", choices=["local", "ember"], help="source budget (default: ember for Ember, local otherwise)")
    p.add_argument("--max-spend-usd", help="Ember only: this run's spend ceiling (the run cap)")
    p.add_argument("--confirm-run-cap", default=argparse.SUPPRESS, help="<amount>:<YYYY-MM-DD> for a ceiling above $0.10")
    p.add_argument("--max-calls", type=int)
    p.add_argument("--max-minutes", type=float)
    p.add_argument("--no-katex", action="store_true", help="mock rehearsals only: skip the KaTeX render check")
    p.add_argument("--products", help="mainline,chapters,audit,examples,summary,summary-audit (default chapters,audit,"
                                      "examples,summary; the summary only with --chapters all)")
    p.add_argument("--r3-fix", type=int, default=1,
                   help="fix rounds behind a version at most, after R3 audits that are not faithful (0..3)")
    p.add_argument("--r3-effort", default="high", help="R3's effort for new audits: high or xhigh (a second opinion "
                                                       "re-audits a version found faithful at a lower effort)")
    p.add_argument("--phase", default="decompile", help="the budget phase: decompile; book-v2 (the chapters revised "
                                                        "around the main line); book-v3 (revised for readers around "
                                                        "the remark crosswalk, with the summary's new fields); or "
                                                        "book-v4 (revised around the weak links, in four beats)")
    p.add_argument("--dry-run", action="store_true",
                   help="$0: what each product would send and cost; builds no gateway and reads no key")
    p.add_argument("--resume-at-cap", action="store_true",
                   help="micro-batches: run even when the selection is larger than this cap leaves (it stops at the cap "
                        "and the next batch resumes); refused only when one call's hold exceeds a whole batch")
    p.set_defaults(func=cmd_decompile_run)
    p = dc.add_parser("show", help="list proof-chapter versions, or print one with --text")
    p.add_argument("--db", required=True)
    p.add_argument("--chapter", type=int)
    p.add_argument("--version", type=int)
    p.add_argument("--text", action="store_true")
    p.set_defaults(func=cmd_decompile_show)
    p = dc.add_parser("estimate", help="what an Ember decompile run would cost (nothing is sent)")
    p.add_argument("--chapters", default="all")
    p.add_argument("--passes", type=int, default=3, help="price 1..N passes")
    p.add_argument("--deep-dive-lemmas", type=int, default=3, help="key lemmas per chapter for the deep-dive extra")
    p.add_argument("--db", help="a preview database whose local runs calibrate the chapter length")
    p.add_argument("--menu", action="store_true", help="also price the optional Ember products (cards, deep dives, spine, checks)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_decompile_estimate)
    p = dc.add_parser("report", help="before/after Markdown per chapter (reads the canonical database read-only)")
    p.add_argument("--db", required=True)
    p.add_argument("--chapters", required=True)
    p.add_argument("--out", default="data/verify/decompile")
    p.add_argument("--phase", default="decompile", help="the budget phase spend.md reports (decompile, book-v2, book-v3, book-v4)")
    p.set_defaults(func=cmd_decompile_report)
    p = dc.add_parser("products", help="list the R3 audits, worked examples and summaries in a preview database")
    p.add_argument("--db", required=True)
    p.add_argument("--text", action="store_true", help="also print the passing ones in full")
    p.set_defaults(func=cmd_decompile_products)

    p = dc.add_parser("promote", help="write data/state/proof_public.sqlite: audit-clean Ember rows only, statements only")
    p.add_argument("--from", dest="src", required=True, help="the preview database")
    p.add_argument("--out", help="default: data/state/proof_public.sqlite")
    p.add_argument("--allow-stale-summary", action="store_true",
                   help="promote even when the summary was written from other chapter versions (it is then left out)")
    p.set_defaults(func=cmd_decompile_promote)

    p = dc.add_parser("mathlib-fetch", help="download the pinned Mathlib folders the bundles quote (data/raw/mathlib-refs)")
    p.add_argument("--rev", help="default: the revision the archive's lake-manifest.json pins")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_decompile_mathlib_fetch)

    rel = sub.add_parser("release", help="read-only data releases for the cluster").add_subparsers(dest="action", required=True)
    p = rel.add_parser("build", help="stage index, cone, artifacts, landscape and film into a release directory")
    p.add_argument("--out", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_release_build)

    med = sub.add_parser("media", help="the demo film shown in the explorer").add_subparsers(dest="action", required=True)
    p = med.add_parser("sync", help="copy the latest cut into data/media/, or switch to the YouTube upload")
    p.add_argument("--src", help="a specific .mp4 (default: the film project's 720p web copy, else its final master)")
    p.add_argument("--demo-dir", default="~/eddie-demo", help="the film project (only ever read)")
    p.add_argument("--cut", choices=["final", "draft"],
                   help="the cut the film card shows (default: inferred; a 720p is final only when it was written "
                        "after eddie_demo.mp4, the newest master beside it)")
    p.add_argument("--expect-sha256", metavar="HEX", help="refuse the source unless its sha256 is exactly this")
    p.add_argument("--youtube", help="a YouTube URL or video ID: embed the public upload instead of serving the MP4")
    p.add_argument("--poster-at", type=float, default=4.0, help="seconds into the film for the poster frame")
    p.add_argument("--media-dir", help="default: EDDIE_MEDIA_DIR or data/media")
    p.set_defaults(func=cmd_media_sync)

    for register in _EXTRA_COMMANDS:
        register(sub)
    return parser


_EXTRA_COMMANDS: list[Callable[[argparse._SubParsersAction], None]] = []


def _live_process_hardening() -> None:
    """Take the key off its pipe for every command, and on the live path make this process
    non-dumpable, so other processes of the same user cannot read its /proc entries."""
    from eddie.llm.transport import take_key_fd

    try:
        take_key_fd()
    except GuardError as exc:
        _err(f"refused: {exc}")
        raise SystemExit(2) from exc
    if os.environ.get("EDDIE_BACKEND", "").strip().lower() == "ember" and sys.platform == "linux":
        try:
            import ctypes

            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(4, 0, 0, 0, 0) != 0:  # PR_SET_DUMPABLE = 4
                _err("warning: could not make this process non-dumpable")
        except OSError:
            _err("warning: could not make this process non-dumpable")


def main(argv: list[str] | None = None) -> int:
    _live_process_hardening()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, GuardError) as exc:
        _err(f"refused: {exc}")
        return 2
    except UpstreamError as exc:
        _err(f"upstream error: {exc}")
        return 3
    except EddieLLMError as exc:
        _err(f"error: {exc}")
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
