"""Which model the decompiler talks to, and the locks that keep Ember out unless asked for by name.

* `--provider mock|local|ember`, or `EDDIE_PROVIDER` for mock/local. **Ember is accepted only
  from the command line**: an environment variable can never select the paid model.
* A non-Ember provider refuses to run while any live Ember material is present: a key handed
  over on a pipe (`scripts/ember-live.sh`), `META_API_KEY`, `EDDIE_ALLOW_LIVE_EMBER=true` or
  `EDDIE_BACKEND=ember`. So a local run can never quietly become a paid one.
* `local` is the `dgx` backend (the shared llm-gateway's chat model, through its OpenAI-compatible
  `/v1`); the Ember adapter is never even constructed for it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from eddie.config import ConfigError, Settings

BACKEND_FOR = {"mock": "mock", "local": "dgx", "ember": "ember"}
PROVIDER_ENV = "EDDIE_PROVIDER"
DEFAULT_PROVIDER = "local"


def resolve_provider(cli_value: str | None, env: Mapping[str, str]) -> str:
    if cli_value:
        value = cli_value.strip().lower()
        if value not in BACKEND_FOR:
            raise ConfigError(f"--provider must be one of {tuple(BACKEND_FOR)}, got {cli_value!r}")
        return value
    value = (env.get(PROVIDER_ENV) or DEFAULT_PROVIDER).strip().lower()
    if value == "ember":
        raise ConfigError(f"{PROVIDER_ENV}=ember is refused: Ember is used only with --provider ember on the command line")
    if value not in BACKEND_FOR:
        raise ConfigError(f"{PROVIDER_ENV} must be mock or local, got {value!r}")
    return value


def check_lock(provider: str, env: Mapping[str, str], *, key_held: bool) -> None:
    if provider == "ember":
        return
    reasons = []
    if key_held:
        reasons.append("an Ember key arrived on a pipe (scripts/ember-live.sh)")
    if env.get("META_API_KEY"):
        reasons.append("META_API_KEY is set")
    if env.get("EDDIE_ALLOW_LIVE_EMBER", "").strip().lower() == "true":
        reasons.append("EDDIE_ALLOW_LIVE_EMBER=true")
    if env.get("EDDIE_BACKEND", "").strip().lower() == "ember":
        reasons.append("EDDIE_BACKEND=ember")
    if reasons:
        raise ConfigError(f"provider {provider} refuses to run while live Ember material is present ("
                          + "; ".join(reasons) + "); run it outside scripts/ember-live.sh")


def settings_for(settings: Settings, provider: str) -> Settings:
    out = replace(settings, backend=BACKEND_FOR[provider])
    if provider != "ember":
        out = replace(out, allow_live_ember=False)
    if provider == "local" and not out.dgx_text_base_url:
        raise ConfigError("provider local needs DGX_TEXT_BASE_URL (the llm-gateway's /v1): run it through "
                          "scripts/decompile-local.sh")
    return out


def ledger_snapshot(settings: Settings) -> dict[str, Any] | None:
    """The canonical Ember ledger's totals, opened read-only (None if it was never initialized).
    Taken before and after a run to show that a $0 provider spent nothing."""
    import sqlite3

    path = settings.ledger_path
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        committed = con.execute("SELECT COALESCE(SUM(actual_nano), 0) FROM calls WHERE billable = 1 AND state IN "
                                "('settled', 'orphan_charged')").fetchone()[0]
        adjustments = con.execute("SELECT COALESCE(SUM(nano), 0) FROM adjustments").fetchone()[0]
        states = dict(con.execute("SELECT state, COUNT(*) FROM calls GROUP BY state").fetchall())
        last = con.execute("SELECT MAX(created_at) FROM calls").fetchone()[0]
    finally:
        con.close()
    return {"committed_nano": int(committed) + int(adjustments), "calls": int(sum(states.values())),
            "settled": int(states.get("settled", 0)), "last_call_at": last}
