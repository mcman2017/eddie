"""Chokepoint theorems: what the dependency wheel's rings count ($0).

A chokepoint theorem is a live theorem or lemma that at least `CHOKEPOINT_MASS - 1` other declarations can be
reached only through: its dominated mass in the proof cone (`decl_metrics.dom_mass`, itself included) is at least
`CHOKEPOINT_MASS`. It is the same dominator measure the chapters' "chokepoints" use, with a fixed floor.

A ring is the share of a circle's chokepoint theorems that Ember has read: glossed by R1, explained by R3, or
drawn and verified. The share of *all* live declarations stays in the tooltip, because a circle holds tens of
thousands of short generated lemmas no reader needs one by one.
"""

from __future__ import annotations

import sqlite3
from typing import Any

CHOKEPOINT_MASS = 100
WHERE = ("m.live = 1 AND m.is_root = 0 AND m.dom_mass >= ? AND d.kind IN ('theorem', 'lemma') "
         "AND d.full_name IS NOT NULL")
SELECT = ("SELECT d.id, d.full_name, d.kind, m.pillar_id, m.dom_mass, m.score, m.is_root, d.module_id "
          "FROM decl_metrics m JOIN idx.decls d ON d.id = m.decl_id WHERE " + WHERE)
# what "Ember has read" means: any of its three kinds of reading, never a seed or a rehearsal row
READ_SQL = ("SELECT decl_full_name FROM {s}triage WHERE source = 'ember' UNION "
            "SELECT decl_full_name FROM {s}intuitions WHERE source = 'ember' UNION "
            "SELECT decl_full_name FROM {s}witnesses WHERE source = 'ember' AND status = 'verified'")


def rows(con: sqlite3.Connection, mass: int | None = None) -> list[sqlite3.Row]:
    """Every chokepoint theorem; `con` is the cone with the index attached as `idx`."""
    return con.execute(SELECT + " ORDER BY m.dom_mass DESC, d.id", (CHOKEPOINT_MASS if mass is None else mass,)).fetchall()


def ember_read(con: sqlite3.Connection, schema: str = "art") -> set[str]:
    """Names Ember has read, from the artifacts database (attached as `schema`, or the connection itself for '')."""
    prefix = f"{schema}." if schema else ""
    return {r[0] for r in con.execute(READ_SQL.format(s=prefix))}


def tree_counts(con: sqlite3.Connection, read: set[str], mass: int | None = None) -> dict[int, dict[str, int]]:
    """tree node id -> {'choke': chokepoint theorems in its subtree, 'choke_read': those Ember has read}."""
    parent = {r[0]: r[1] for r in con.execute("SELECT id, parent_id FROM tree_nodes")}
    module_node = {r[0]: r[1] for r in con.execute("SELECT module_id, id FROM tree_nodes WHERE kind = 'module'")}
    counts: dict[int, dict[str, int]] = {}
    for r in rows(con, mass):
        node = module_node.get(r["module_id"])
        got = 1 if r["full_name"] in read else 0
        while node is not None:
            bucket = counts.setdefault(node, {"choke": 0, "choke_read": 0})
            bucket["choke"] += 1
            bucket["choke_read"] += got
            node = parent.get(node)
    return counts


def by_pillar(con: sqlite3.Connection, read: set[str], mass: int | None = None) -> dict[int, dict[str, Any]]:
    """pillar id -> its chokepoint theorems, how many are read, and the unread ones (highest mass first)."""
    out: dict[int, dict[str, Any]] = {}
    for r in rows(con, mass):
        p = out.setdefault(int(r["pillar_id"]), {"choke": 0, "choke_read": 0, "unread": []})
        p["choke"] += 1
        if r["full_name"] in read:
            p["choke_read"] += 1
        else:
            p["unread"].append(r)
    return out
