"""Proof chapters and their companions in a preview database: every version kept, nothing overwritten.

The tables live in the run's own `--db` (default `data/state/proof_preview.sqlite`), never in the
canonical `eddie_artifacts.sqlite`. Nothing here is shipped: `decompile promote` copies the Ember
rows a release may carry into a separate `proof_public.sqlite` (statements only, see promote.py).

Four kinds of row, each append-only and each labelled with the `source` that wrote it (mock,
gemma4 or ember, derived from the backend that answered):

* `proof_chapters`: the chapter versions (the API shows one per chapter: the newest passing Ember
  version that still passes today's checks, else in a preview the newest gemma4 one);
* `proof_audits`: R3's rigor audit of one exact chapter version (joined by the version's content sha);
* `proof_examples`: a worked example written for one exact chapter version;
* `proof_summaries`: the 20-step summary, with the chapter versions it read;
* `summary_audits`: R3's audit of one exact summary version (joined by the summary's content sha).

The book's main line (the chain from the theta lifts to the Riemann hypothesis, across chapters) is
stored as chapter 0 under the slug `main-line`: it is written, checked, audited and promoted exactly
like a chapter, and the API shows it with the summary instead of in the chapter list.

Which version is shown: Ember first, then gemma4, then mock; within a source the version whose newest
R3 audit says the most (faithful, then needs_fix, then not yet audited, then unfaithful), and among
those the newest that passes today's checks. A rewrite therefore never replaces a better-audited version.

Triggers refuse a row whose source does not match its backend, ids and cost: an Ember row needs a
real (non-mock) response id, a call id and a cost; a gemma4 row comes from the dgx lane at $0.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVIDERS = ("mock", "local", "ember")  # the lane column (local = the gateway's gemma4)
SOURCES = ("mock", "gemma4", "ember")
SOURCE_RANK = {"ember": 0, "gemma4": 1, "mock": 2}
PRODUCT_TABLES = ("proof_chapters", "proof_audits", "proof_examples", "proof_summaries", "summary_audits")
VERDICTS = ("faithful", "needs_fix", "unfaithful")
VERDICT_RANK = {"faithful": 3, "needs_fix": 2, None: 1, "unfaithful": 0}  # None: no passing audit yet
MAINLINE_SLUG = "main-line"  # the book's main line, stored as chapter 0

_CALL_COLUMNS = """
    source TEXT NOT NULL CHECK (source IN ('mock', 'gemma4', 'ember')),
    provider TEXT NOT NULL CHECK (provider IN ('mock', 'local', 'ember')),
    backend TEXT NOT NULL,
    model TEXT,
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
    created_at REAL NOT NULL"""

SCHEMA = f"""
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
    stats TEXT NOT NULL DEFAULT '{{}}',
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
CREATE TABLE IF NOT EXISTS proof_audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pillar_slug TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    chapter_version INTEGER NOT NULL,
    chapter_sha TEXT NOT NULL,
    round INTEGER NOT NULL CHECK (round IN (1, 2)),
    status TEXT NOT NULL CHECK (status IN ('passing', 'failed')),
    verdict TEXT CHECK (verdict IS NULL OR verdict IN ('faithful', 'needs_fix', 'unfaithful')),
    notes_md TEXT NOT NULL,
    items TEXT NOT NULL DEFAULT '[]',
    problems TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',{_CALL_COLUMNS}
);
CREATE INDEX IF NOT EXISTS proof_audits_sha ON proof_audits(chapter_sha, round, status);
CREATE TABLE IF NOT EXISTS proof_examples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pillar_slug TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    chapter_version INTEGER NOT NULL,
    chapter_sha TEXT NOT NULL,
    facts_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('passing', 'failed')),
    title TEXT,
    example_md TEXT NOT NULL,
    problems TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',
    stats TEXT NOT NULL DEFAULT '{{}}',{_CALL_COLUMNS}
);
CREATE INDEX IF NOT EXISTS proof_examples_sha ON proof_examples(chapter_sha, status);
CREATE TABLE IF NOT EXISTS proof_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('passing', 'failed')),
    title TEXT,
    arc_md TEXT NOT NULL,
    steps TEXT NOT NULL DEFAULT '[]',
    outlook_md TEXT NOT NULL DEFAULT '',
    inputs TEXT NOT NULL DEFAULT '[]',
    inputs_sha TEXT NOT NULL,
    problems TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',
    stats TEXT NOT NULL DEFAULT '{{}}',{_CALL_COLUMNS}
);
CREATE TABLE IF NOT EXISTS summary_audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    summary_version INTEGER NOT NULL,
    summary_sha TEXT NOT NULL,
    round INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('passing', 'failed')),
    verdict TEXT CHECK (verdict IS NULL OR verdict IN ('faithful', 'needs_fix', 'unfaithful')),
    notes_md TEXT NOT NULL,
    items TEXT NOT NULL DEFAULT '[]',
    problems TEXT NOT NULL DEFAULT '[]',
    warnings TEXT NOT NULL DEFAULT '[]',{_CALL_COLUMNS}
);
CREATE INDEX IF NOT EXISTS summary_audits_sha ON summary_audits(summary_sha, status);
"""

# Provenance, enforced by the database itself for every product table (new rows and updates).
_RULE = ("(NEW.source = 'ember' AND NEW.backend = 'ember' AND NEW.provider = 'ember' AND NEW.call_id IS NOT NULL "
         "AND NEW.response_id IS NOT NULL AND NEW.response_id NOT LIKE 'resp_mock_%' AND NEW.cost_nano > 0) "
         "OR (NEW.source = 'gemma4' AND NEW.backend = 'dgx' AND NEW.provider = 'local' AND NEW.cost_nano = 0 "
         "AND lower(COALESCE(NEW.model, '')) LIKE 'gemma4%') "
         "OR (NEW.source = 'mock' AND NEW.backend = 'mock' AND NEW.provider = 'mock' AND NEW.cost_nano = 0)")


def _triggers(table: str) -> list[str]:
    msg = f"{table}: the source does not match the backend, ids and cost that wrote the row"
    return [f"CREATE TRIGGER IF NOT EXISTS {table}_provenance_{when.lower()} BEFORE {when} ON {table} "
            f"WHEN NOT ({_RULE}) BEGIN SELECT RAISE(ABORT, '{msg}'); END" for when in ("INSERT", "UPDATE")]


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
    source: str = "mock"
    bundle_sha256: str = ""

    @property
    def sha(self) -> str:
        return version_sha(self.headline, self.proof_md, self.bundle_sha256)


def version_sha(headline: str | None, proof_md: str, bundle_sha256: str) -> str:
    """A chapter version's identity by content: what its audit, example and the summary are keyed on."""
    h = hashlib.sha256()
    for part in (headline or "", proof_md, bundle_sha256):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def migrate(con: sqlite3.Connection) -> None:
    """Bring an open write transaction's database to the current schema (idempotent): schema dc1 had no
    `source`, no one-row-per-call rule, no frozen verdict and no provenance triggers. The migration
    backfills `source` from the backend and the model, and refuses rows it cannot label."""
    cols = _columns(con, "proof_chapters")
    if "source" not in cols:
        con.execute("ALTER TABLE proof_chapters ADD COLUMN source TEXT")
        con.execute("UPDATE proof_chapters SET source = CASE WHEN backend = 'ember' THEN 'ember' "
                    "WHEN backend = 'dgx' AND lower(COALESCE(model, '')) LIKE 'gemma4%' THEN 'gemma4' "
                    "WHEN backend = 'mock' THEN 'mock' END")
        bad = con.execute("SELECT COUNT(*) FROM proof_chapters WHERE source IS NULL").fetchone()[0]
        if bad:
            raise ProofStoreError(f"{bad} proof chapter rows come from a backend or model this store cannot label")
    if "checked_verdict" not in cols:  # set only by promote: a verdict frozen on the host, trusted as is
        con.execute("ALTER TABLE proof_chapters ADD COLUMN checked_verdict TEXT")
        con.execute("ALTER TABLE proof_chapters ADD COLUMN checks_fingerprint TEXT")
    if "statements_only" not in _columns(con, "proof_bundles"):
        con.execute("ALTER TABLE proof_bundles ADD COLUMN statements_only INTEGER NOT NULL DEFAULT 0")
    if "horizon_md" not in _columns(con, "proof_summaries"):  # book v3: what the archive formalizes along the way
        con.execute("ALTER TABLE proof_summaries ADD COLUMN horizon_md TEXT NOT NULL DEFAULT ''")
    for table in PRODUCT_TABLES:
        con.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_call ON {table}(call_id) WHERE call_id IS NOT NULL")
        for statement in _triggers(table):
            con.execute(statement)


def ensure_schema(con: sqlite3.Connection) -> None:
    """Create and migrate through `con` (autocommit): the tables first, then the migration in one write
    transaction, so two processes opening an old file at once cannot race."""
    con.executescript(SCHEMA)
    con.execute("BEGIN IMMEDIATE")
    try:
        migrate(con)
    except BaseException:
        con.execute("ROLLBACK")
        raise
    con.execute("COMMIT")


class ProofStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            con.execute("PRAGMA journal_mode=DELETE")
            ensure_schema(con)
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

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            con.row_factory = sqlite3.Row
            yield con
        finally:
            con.close()

    def put_bundle(self, sha256: str, slug: str, profile: str, bundle: dict[str, Any]) -> None:
        with self._tx() as con:
            con.execute("INSERT OR IGNORE INTO proof_bundles (sha256, pillar_slug, profile, bundle_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?)", (sha256, slug, profile, json.dumps(bundle, ensure_ascii=False), time.time()))

    def bundle(self, sha256: str) -> dict[str, Any] | None:
        with self.read() as con:
            r = con.execute("SELECT bundle_json FROM proof_bundles WHERE sha256 = ?", (sha256,)).fetchone()
        return json.loads(r[0]) if r else None

    @staticmethod
    def _check_call(source: str, provider: str, call_id: str | None, response_id: str | None) -> None:
        if source not in SOURCES:
            raise ProofStoreError(f"unknown source {source!r}")
        if provider not in PROVIDERS:
            raise ProofStoreError(f"unknown provider {provider!r}")
        if source == "ember" and (not call_id or not response_id):
            raise ProofStoreError("an Ember row needs the ledger call_id and the response_id")

    def _existing(self, con: sqlite3.Connection, table: str, call_id: str | None) -> sqlite3.Row | None:
        if not call_id:
            return None
        return con.execute(f"SELECT * FROM {table} WHERE call_id = ?", (call_id,)).fetchone()

    def add_version(self, *, slug: str, chapter: int, title: str, pass_: int, status: str, source: str, provider: str,
                    backend: str, model: str | None, headline: str | None, proof_md: str, review_md: str | None,
                    problems: list[str], warnings: list[str], stats: dict[str, Any], bundle_sha256: str,
                    step_key: str | None, call_id: str | None, response_id: str | None, finish: str | None,
                    input_tokens: int | None, output_tokens: int | None, reasoning_tokens: int | None, cost_nano: int,
                    shadow_nano: int, latency_ms: int | None, prompt_version: str) -> Version:
        self._check_call(source, provider, call_id, response_id)
        with self._tx() as con:
            old = self._existing(con, "proof_chapters", call_id)
            if old is not None:  # the same answer stored again (a resume after a crash): one version per call
                return _version(old)
            row = con.execute("SELECT COALESCE(MAX(version), 0) FROM proof_chapters WHERE pillar_slug = ?", (slug,)).fetchone()
            version = int(row[0]) + 1
            cur = con.execute(
                "INSERT INTO proof_chapters (pillar_slug, chapter, title, version, pass, status, provider, backend, model, "
                "headline, proof_md, review_md, problems, warnings, stats, bundle_sha256, step_key, call_id, response_id, "
                "finish, input_tokens, output_tokens, reasoning_tokens, cost_nano, shadow_nano, latency_ms, prompt_version, "
                "created_at, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, chapter, title, version, pass_, status, provider, backend, model, headline, proof_md, review_md,
                 json.dumps(problems), json.dumps(warnings), json.dumps(stats), bundle_sha256, step_key, call_id,
                 response_id, finish, input_tokens, output_tokens, reasoning_tokens, cost_nano, shadow_nano, latency_ms,
                 prompt_version, time.time(), source))
            vid = int(cur.lastrowid or 0)
        return Version(vid, slug, version, pass_, status, headline, proof_md, problems, warnings, source, bundle_sha256)

    def add_product(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        """Insert one audit, example or summary row (idempotent on call_id); returns the stored row."""
        if table not in PRODUCT_TABLES[1:]:
            raise ProofStoreError(f"unknown product table {table!r}")
        self._check_call(row["source"], row["provider"], row.get("call_id"), row.get("response_id"))
        row = {**row, "created_at": row.get("created_at") or time.time()}
        for k in ("items", "problems", "warnings", "stats", "steps", "inputs"):
            if k in row and not isinstance(row[k], str):
                row[k] = json.dumps(row[k], ensure_ascii=False)
        with self._tx() as con:
            old = self._existing(con, table, row.get("call_id"))
            if old is not None:
                return dict(old)
            if table == "proof_summaries" and "version" not in row:
                row["version"] = int(con.execute("SELECT COALESCE(MAX(version), 0) FROM proof_summaries").fetchone()[0]) + 1
            cols = ", ".join(row)
            marks = ", ".join("?" for _ in row)
            cur = con.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(row.values()))
            out = con.execute(f"SELECT * FROM {table} WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(out)

    def reread_audit(self, row_id: int, *, items: list[dict[str, Any]], note: str) -> dict[str, Any]:
        """Mark a stored audit passing after today's parser read its unchanged notes cleanly ($0; the model's
        words are untouched, only Eddie's reading of them changes, and a warning says so)."""
        with self._tx() as con:
            row = con.execute("SELECT warnings FROM proof_audits WHERE id = ?", (row_id,)).fetchone()
            warnings = json.loads(row["warnings"] or "[]") + [note]
            con.execute("UPDATE proof_audits SET status = 'passing', items = ?, problems = '[]', warnings = ? WHERE id = ?",
                        (json.dumps(items, ensure_ascii=False), json.dumps(warnings), row_id))
            return dict(con.execute("SELECT * FROM proof_audits WHERE id = ?", (row_id,)).fetchone())

    def by_step(self, step_key: str, *, source: str | None = None, table: str = "proof_chapters") -> Any:
        """What a finished step stored, but only if the same source wrote it (a mock step never stands in
        for an Ember one, whatever their keys)."""
        sql = f"SELECT * FROM {table} WHERE step_key = ?" + (" AND source = ?" if source else "") + " ORDER BY id DESC LIMIT 1"
        with self._tx() as con:
            r = con.execute(sql, (step_key, source) if source else (step_key,)).fetchone()
        if r is None:
            return None
        return _version(r) if table == "proof_chapters" else dict(r)

    def versions(self, slug: str | None = None) -> list[sqlite3.Row]:
        with self.read() as con:
            if slug is None:
                return con.execute("SELECT * FROM proof_chapters ORDER BY pillar_slug, version").fetchall()
            return con.execute("SELECT * FROM proof_chapters WHERE pillar_slug = ? ORDER BY version", (slug,)).fetchall()

    def rows(self, table: str, where: str = "1", args: tuple = ()) -> list[dict[str, Any]]:
        if table not in PRODUCT_TABLES:
            raise ProofStoreError(f"unknown table {table!r}")
        with self.read() as con:
            return [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY id", args)]


def _version(r: sqlite3.Row) -> Version:
    keys = r.keys()
    return Version(r["id"], r["pillar_slug"], r["version"], r["pass"], r["status"], r["headline"], r["proof_md"],
                   json.loads(r["problems"]), json.loads(r["warnings"]), r["source"] if "source" in keys else "mock",
                   r["bundle_sha256"])


# what a stored reply failed that no later check can revisit (recheck skips KaTeX, and cannot see a cut-off reply or
# an overflowing prompt): a version with one of these problems is never shown, whatever today's checks say
# problems of the reply itself, never of a check rule since corrected: a version stored with one is never shown
# (a book-v4 problem is one: its check runs only when a book-v4 revision is written, so no recheck can clear it)
REPLY_PROBLEMS = re.compile(r"^(?:KaTeX cannot render|the KaTeX check did not run|the reply was cut off|the prompt \(|"
                            r"book v4: )")


def passes_today(status: str, problems: list[str], headline: str | None, proof_md: str, bundle: Any) -> bool:
    """Whether a stored version may be shown under today's checks. A passing version must still pass; a failed
    one may, when every problem it was stored with came from a check rule (since corrected) and nothing about the
    reply itself, and it passes every check today."""
    if status == "failed" and (not problems or any(REPLY_PROBLEMS.match(p) for p in problems)):
        return False
    return not recheck(headline, proof_md, bundle)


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


def has_table(con: sqlite3.Connection, schema: str, table: str) -> bool:
    try:
        return con.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type = 'table' AND name = ?",
                           (table,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def verdicts_for(con: sqlite3.Connection, schema: str, shas: set[str], table: str = "proof_audits",
                 column: str = "chapter_sha") -> dict[str, str | None]:
    """sha -> the verdict of its newest passing audit (absent when it has none)."""
    if not shas or not has_table(con, schema, table):
        return {}
    out: dict[str, str | None] = {}
    marks = ",".join("?" for _ in shas)
    for sha, verdict in con.execute(f"SELECT {column}, verdict FROM {schema}.{table} WHERE status = 'passing' AND "
                                    f"{column} IN ({marks}) ORDER BY id", tuple(sorted(shas))):
        out[sha] = verdict  # ordered by id: the newest audit of a version has the last word
    return out


def _shown(con: sqlite3.Connection, schema: str, where: str, args: tuple, source: str | None, *,
           by_verdict: bool = True) -> dict[str, dict[str, Any]]:
    """slug -> the version shown: Ember first, then gemma4, then mock; within a source the version whose
    newest R3 audit says the most (faithful, needs_fix, not audited, unfaithful), then the newest, the first
    of these that passes today's checks (`passes_today`). `by_verdict=False` skips the audits: the newest
    passing version, which is what a run audits next. A promoted row (statements-only bundle) carries the
    verdict frozen on the host and is trusted as is: rechecking it against a reduced bundle would decide nothing."""
    if not has_table(con, schema, "proof_chapters"):
        return {}
    cols = _columns_in(con, schema, "proof_chapters")
    # a preview the API opens read-only may predate the migration: label its rows as the migration would
    derived = "CASE c.backend WHEN 'ember' THEN 'ember' WHEN 'dgx' THEN 'gemma4' ELSE 'mock' END"
    src = "c.source" if "source" in cols else derived
    more = "" if "source" in cols else f", {derived} AS source"
    more += "" if "checked_verdict" in cols else ", NULL AS checked_verdict"
    extra = f" AND {src} = ?" if source else ""
    rows = con.execute(
        f"SELECT c.*{more}, b.bundle_json FROM {schema}.proof_chapters c "
        f"JOIN {schema}.proof_bundles b ON b.sha256 = c.bundle_sha256 WHERE c.status IN ('passing', 'failed') AND "
        f"length(c.proof_md) > 0 AND {where}{extra}",
        args + ((source,) if extra else ())).fetchall()
    shas = {r["id"]: version_sha(r["headline"], r["proof_md"], r["bundle_sha256"]) for r in rows}
    verdicts = verdicts_for(con, schema, set(shas.values())) if by_verdict else {}

    def rank(r: sqlite3.Row) -> tuple:
        v = VERDICT_RANK.get(verdicts.get(shas[r["id"]]), 1)
        return (r["pillar_slug"], SOURCE_RANK.get(r["source"], 9), -v, -r["version"])

    best: dict[str, dict[str, Any]] = {}
    for r in sorted(rows, key=rank):
        slug = r["pillar_slug"]
        if slug in best:
            continue
        if r["checked_verdict"] == "passing" or passes_today(r["status"], json.loads(r["problems"] or "[]"), r["headline"],
                                                            r["proof_md"], json.loads(r["bundle_json"])):
            best[slug] = dict(r)
    return best


def _columns_in(con: sqlite3.Connection, schema: str, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA {schema}.table_info({table})")}


def latest_passing(con: sqlite3.Connection, slug: str, schema: str = "main", *, source: str | None = None) -> dict[str, Any] | None:
    """The version of a chapter that is shown (see `_shown`), with its bundle; `source` restricts it to one
    writer (a product of an Ember run reads only Ember versions)."""
    try:
        return _shown(con, schema, "c.pillar_slug = ?", (slug,), source).get(slug)
    except sqlite3.OperationalError:
        return None


def newest_passing(con: sqlite3.Connection, slug: str, schema: str = "main", *, source: str | None = None) -> dict[str, Any] | None:
    """The newest version that passes today's checks, whatever its audits say: the candidate a run audits
    next (it is shown only once an audit ranks it at least as high as the version shown now)."""
    try:
        return _shown(con, schema, "c.pillar_slug = ?", (slug,), source, by_verdict=False).get(slug)
    except sqlite3.OperationalError:
        return None


def version_row(con: sqlite3.Connection, row_id: int, schema: str = "main") -> dict[str, Any] | None:
    """One chapter version with its bundle, shaped like `latest_passing`'s rows."""
    r = con.execute(f"SELECT c.*, b.bundle_json FROM {schema}.proof_chapters c JOIN {schema}.proof_bundles b "
                    "ON b.sha256 = c.bundle_sha256 WHERE c.id = ?", (row_id,)).fetchone()
    return dict(r) if r else None


def shown_versions(con: sqlite3.Connection, schema: str = "main", *, source: str | None = None) -> dict[str, dict[str, Any]]:
    try:
        return _shown(con, schema, "1", (), source)
    except sqlite3.OperationalError:
        return {}


def passing_slugs(con: sqlite3.Connection, schema: str = "main") -> set[str]:
    return set(shown_versions(con, schema))


def row_sha(row: dict[str, Any]) -> str:
    return version_sha(row.get("headline"), row["proof_md"], row["bundle_sha256"])


def audit_for(con: sqlite3.Connection, schema: str, sha: str, source: str | None = None) -> dict[str, Any] | None:
    """The newest passing audit of exactly this chapter version: a later review (a second opinion at a higher
    effort, say) has the last word, whatever its round."""
    if not has_table(con, schema, "proof_audits"):
        return None
    sql = f"SELECT * FROM {schema}.proof_audits WHERE chapter_sha = ? AND status = 'passing'"
    args: tuple = (sha,)
    if source:
        sql += " AND source = ?"
        args += (source,)
    r = con.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    return dict(r) if r else None


def audit_effort(row: dict[str, Any]) -> str:
    """The reasoning effort an audit ran at, from its step key (keys before xhigh existed name none: high)."""
    m = re.search(r":e=(\w+)", row.get("step_key") or "")
    return m.group(1) if m else "high"


EFFORT_RANK = {"high": 0, "xhigh": 1, "max": 2}


def summary_sha(row: dict[str, Any]) -> str:
    """A summary version's identity by content: what its R3 audit is keyed on. The book-v3 horizon counts only
    when there is one, so every earlier summary keeps the sha its audits were stored under."""
    steps = row.get("steps")
    steps = steps if isinstance(steps, str) else json.dumps(steps, ensure_ascii=False)
    h = hashlib.sha256()
    parts = [row.get("title") or "", row.get("arc_md") or "", steps or "[]", row.get("outlook_md") or ""]
    if row.get("horizon_md"):
        parts.append(row["horizon_md"])
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()


def summary_audit_for(con: sqlite3.Connection, schema: str, sha: str, source: str | None = None) -> dict[str, Any] | None:
    """The newest passing R3 audit of exactly this summary version."""
    if not has_table(con, schema, "summary_audits"):
        return None
    sql = f"SELECT * FROM {schema}.summary_audits WHERE summary_sha = ? AND status = 'passing'"
    args: tuple = (sha,)
    if source:
        sql += " AND source = ?"
        args += (source,)
    r = con.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    return dict(r) if r else None


def example_for(con: sqlite3.Connection, schema: str, sha: str, source: str | None = None) -> dict[str, Any] | None:
    if not has_table(con, schema, "proof_examples"):
        return None
    sql = f"SELECT * FROM {schema}.proof_examples WHERE chapter_sha = ? AND status = 'passing'"
    args: tuple = (sha,)
    if source:
        sql += " AND source = ?"
        args += (source,)
    r = con.execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    return dict(r) if r else None


def latest_summary(con: sqlite3.Connection, schema: str = "main", *, source: str | None = None) -> dict[str, Any] | None:
    """The summary shown: Ember first; then the one whose newest R3 audit says the most (as for chapters);
    then the newest passing one."""
    if not has_table(con, schema, "proof_summaries"):
        return None
    sql = f"SELECT * FROM {schema}.proof_summaries WHERE status = 'passing'"
    args: tuple = ()
    if source:
        sql += " AND source = ?"
        args = (source,)
    rows = [dict(r) for r in con.execute(sql, args).fetchall()]
    if not rows:
        return None
    shas = {r["id"]: summary_sha(r) for r in rows}
    verdicts = verdicts_for(con, schema, set(shas.values()), table="summary_audits", column="summary_sha")
    return sorted(rows, key=lambda r: (SOURCE_RANK.get(r["source"], 9), -VERDICT_RANK.get(verdicts.get(shas[r["id"]]), 1),
                                       -r["version"]))[0]
