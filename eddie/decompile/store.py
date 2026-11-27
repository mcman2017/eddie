"""Proof chapters in a preview database: every version kept, nothing overwritten, nothing shipped.

The table lives in the run's own `--db` (default `data/state/proof_preview.sqlite`), never in
the canonical `eddie_artifacts.sqlite`: `release.py` ships only the canonical file, so a preview
cannot reach the cluster by accident. Versions are append-only; the API shows the newest
`passing` one that still passes today's checks, when `EDDIE_PROOF_DB` points at this file.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVIDERS = ("mock", "local", "ember")

SCHEMA = """
CREATE TABLE IF NOT EXISTS proof_bundles (
    sha256 TEXT PRIMARY KEY,
    pillar_slug TEXT NOT NULL,
    profile TEXT NOT NULL,
    bundle_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proof_chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pillar_slug TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    title TEXT NOT NULL,
    version INTEGER NOT NULL,
    pass INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('passing', 'failed')),
    provider TEXT NOT NULL CHECK (provider IN ('mock', 'local', 'ember')),
    backend TEXT NOT NULL,
    model TEXT,
    headline TEXT,
    proof_md TEXT NOT NULL,
    review_md TEXT,
    problems TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',
    stats TEXT NOT NULL DEFAULT '{}',
    bundle_sha256 TEXT NOT NULL REFERENCES proof_bundles(sha256),
    step_key TEXT,
    call_id TEXT,
    response_id TEXT,
    finish TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    reasoning_tokens INTEGER,
    cost_nano INTEGER NOT NULL DEFAULT 0,
    shadow_nano INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    prompt_version TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (pillar_slug, version)
);
CREATE INDEX IF NOT EXISTS proof_chapters_slug ON proof_chapters(pillar_slug, status, version);
"""


class ProofStoreError(ValueError):
    pass


@dataclass
class Version:
    id: int
    pillar_slug: str
    version: int
    pass_: int
    status: str
    headline: str | None
    proof_md: str
    problems: list[str]
    warnings: list[str]


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)


class ProofStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=30)
        try:
            con.execute("PRAGMA journal_mode=DELETE")
            ensure_schema(con)
            con.commit()
        finally:
            con.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            con.row_factory = sqlite3.Row
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")
        finally:
            con.close()

    def put_bundle(self, sha256: str, slug: str, profile: str, bundle: dict[str, Any]) -> None:
        with self._tx() as con:
            con.execute("INSERT OR IGNORE INTO proof_bundles (sha256, pillar_slug, profile, bundle_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?)", (sha256, slug, profile, json.dumps(bundle, ensure_ascii=False), time.time()))

    def add_version(self, *, slug: str, chapter: int, title: str, pass_: int, status: str, provider: str, backend: str,
                    model: str | None, headline: str | None, proof_md: str, review_md: str | None, problems: list[str],
                    warnings: list[str], stats: dict[str, Any], bundle_sha256: str, step_key: str | None,
                    call_id: str | None, response_id: str | None, finish: str | None, input_tokens: int | None,
                    output_tokens: int | None, reasoning_tokens: int | None, cost_nano: int, shadow_nano: int,
                    latency_ms: int | None, prompt_version: str) -> Version:
        if provider not in PROVIDERS:
            raise ProofStoreError(f"unknown provider {provider!r}")
        if provider == "ember" and (not call_id or not response_id):
            raise ProofStoreError("an Ember proof chapter needs the ledger call_id and the response_id")
        with self._tx() as con:
            row = con.execute("SELECT COALESCE(MAX(version), 0) FROM proof_chapters WHERE pillar_slug = ?", (slug,)).fetchone()
            version = int(row[0]) + 1
            cur = con.execute(
                "INSERT INTO proof_chapters (pillar_slug, chapter, title, version, pass, status, provider, backend, model, "
                "headline, proof_md, review_md, problems, warnings, stats, bundle_sha256, step_key, call_id, response_id, "
                "finish, input_tokens, output_tokens, reasoning_tokens, cost_nano, shadow_nano, latency_ms, prompt_version, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, chapter, title, version, pass_, status, provider, backend, model, headline, proof_md, review_md,
                 json.dumps(problems), json.dumps(warnings), json.dumps(stats), bundle_sha256, step_key, call_id,
                 response_id, finish, input_tokens, output_tokens, reasoning_tokens, cost_nano, shadow_nano, latency_ms,
                 prompt_version, time.time()))
            vid = int(cur.lastrowid or 0)
        return Version(vid, slug, version, pass_, status, headline, proof_md, problems, warnings)

    def by_step(self, step_key: str) -> Version | None:
        with self._tx() as con:
            r = con.execute("SELECT * FROM proof_chapters WHERE step_key = ? ORDER BY version DESC LIMIT 1",
                            (step_key,)).fetchone()
        return _version(r) if r else None

    def versions(self, slug: str | None = None) -> list[sqlite3.Row]:
        con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            if slug is None:
                return con.execute("SELECT * FROM proof_chapters ORDER BY pillar_slug, version").fetchall()
            return con.execute("SELECT * FROM proof_chapters WHERE pillar_slug = ? ORDER BY version", (slug,)).fetchall()
        finally:
            con.close()


def _version(r: sqlite3.Row) -> Version:
    return Version(r["id"], r["pillar_slug"], r["version"], r["pass"], r["status"], r["headline"], r["proof_md"],
                   json.loads(r["problems"]), json.loads(r["warnings"]))


def recheck(headline: str | None, proof_md: str, bundle: Any) -> list[str]:
    """Today's problems with a stored version: every check but KaTeX, which it passed when it was stored.

    Checks only get stricter, so a version stored as passing may fail them now; it is then never shown.
    `bundle` is a Bundle or its JSON form.
    """
    from eddie.decompile.bundle import Bundle
    from eddie.decompile.checks import check_doc
    from eddie.decompile.parse import parse_reply

    doc = parse_reply(f"HEADLINE: {headline}\n\n{proof_md}" if headline else proof_md)
    b = bundle if isinstance(bundle, Bundle) else Bundle.from_json(bundle)
    return check_doc(doc, b, katex=None, require_katex=False).problems


def latest_passing(con: sqlite3.Connection, slug: str, schema: str = "main") -> dict[str, Any] | None:
    """The newest version of a chapter that passed its checks and still passes today's, with its bundle."""
    try:
        rows = con.execute(
            f"SELECT c.*, b.bundle_json FROM {schema}.proof_chapters c JOIN {schema}.proof_bundles b ON b.sha256 = c.bundle_sha256 "
            "WHERE c.pillar_slug = ? AND c.status = 'passing' ORDER BY c.version DESC", (slug,)).fetchall()
    except sqlite3.OperationalError:
        return None
    for r in rows:
        if not recheck(r["headline"], r["proof_md"], json.loads(r["bundle_json"])):
            return dict(r)
    return None


def passing_slugs(con: sqlite3.Connection, schema: str = "main") -> set[str]:
    try:
        slugs = [r[0] for r in con.execute(f"SELECT DISTINCT pillar_slug FROM {schema}.proof_chapters WHERE status = 'passing'")]
    except sqlite3.OperationalError:
        return set()
    return {s for s in slugs if latest_passing(con, s, schema) is not None}
