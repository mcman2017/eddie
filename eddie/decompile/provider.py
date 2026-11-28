"""Which model the decompiler talks to, and the locks that keep Ember out unless asked for by name.

* `--provider gemma4|ember|mock`, or `EDDIE_PROVIDER` for gemma4/mock. **Ember is accepted only
  from the command line**: an environment variable can never select the paid model. `local` is
  the older name of `gemma4` and still works.
* A non-Ember provider refuses to run while any live Ember material is present: a key handed
  over on a pipe (`scripts/ember-live.sh`), `META_API_KEY`, `EDDIE_ALLOW_LIVE_EMBER=true` or
  `EDDIE_BACKEND=ember`. So a $0 run can never quietly become a paid one.
* `gemma4` is the `dgx` backend (the shared llm-gateway's chat model, through its OpenAI-compatible
  `/v1`); the Ember adapter is never even constructed for it, and it refuses to start unless the
  configured model is a gemma4 model, so the label on its rows is a fact.

Three names, three layers: the provider is what the operator types, the backend is the gateway's
lane (`mock`, `dgx`, `ember`), and the source is what a stored row says wrote it (`mock`, `gemma4`,
`ember`). A row's source is always derived from the backend that answered, never from options.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from eddie.config import ConfigError, Settings

BACKEND_FOR = {"mock": "mock", "gemma4": "dgx", "ember": "ember"}
ALIASES = {"local": "gemma4"}
PROVIDER_ENV = "EDDIE_PROVIDER"
DEFAULT_PROVIDER = "gemma4"
SOURCES = ("mock", "gemma4", "ember")
LOCAL_MODEL_PREFIX = "gemma4"


def canonical(value: str) -> str:
    v = value.strip().lower()
    return ALIASES.get(v, v)


def resolve_provider(cli_value: str | None, env: Mapping[str, str]) -> str:
    if cli_value:
        value = canonical(cli_value)
        if value not in BACKEND_FOR:
            raise ConfigError(f"--provider must be one of {tuple(BACKEND_FOR)}, got {cli_value!r}")
        return value
    value = canonical(env.get(PROVIDER_ENV) or DEFAULT_PROVIDER)
    if value == "ember":
        raise ConfigError(f"{PROVIDER_ENV}=ember is refused: Ember is used only with --provider ember on the command line")
    if value not in BACKEND_FOR:
        raise ConfigError(f"{PROVIDER_ENV} must be gemma4 or mock, got {value!r}")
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
    provider = canonical(provider)
    out = replace(settings, backend=BACKEND_FOR[provider])
    if provider != "ember":
        out = replace(out, allow_live_ember=False)
    if provider == "gemma4":
        if not out.dgx_text_base_url:
            raise ConfigError("provider gemma4 needs DGX_TEXT_BASE_URL (the llm-gateway's /v1): run it through "
                              "scripts/decompile-local.sh")
        if not out.dgx_text_model.lower().startswith(LOCAL_MODEL_PREFIX):
            raise ConfigError(f"provider gemma4 needs a gemma4 model, but DGX_TEXT_MODEL is {out.dgx_text_model!r}: its "
                              "rows would be labelled gemma4 without being written by it")
    return out


def provider_of(backend: str) -> str:
    """The provider a gateway backend serves (the inverse of BACKEND_FOR)."""
    return {"ember": "ember", "dgx": "gemma4"}.get(backend, "mock")


def source_of(backend: str | None, model: str | None) -> str:
    """What a stored row says wrote it, from the backend that answered (never from options)."""
    if backend == "ember":
        return "ember"
    if backend == "dgx":
        if not (model or "").lower().startswith(LOCAL_MODEL_PREFIX):
            raise ConfigError(f"a local reply from {model!r} is not a gemma4 reply")
        return "gemma4"
    if backend == "mock":
        return "mock"
    raise ConfigError(f"unknown backend {backend!r}")


def slot_tag(provider: str, settings: Settings, effort: str) -> str:
    """The provider part of every decompile step key: who answers, and how.

    Ember and mock answers never share a key (a mock rehearsal with the Ember source profile must
    not let an Ember run skip a paid pass), and a local key names the model and its reasoning
    setting, which change an answer as much as the prompt does.
    """
    provider = canonical(provider)
    if provider == "gemma4":
        return f"gemma4={settings.dgx_text_model}:r={settings.dgx_reasoning_effort or effort}"
    return provider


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
