"""`[[lean:…]]` tags as a model writes them, turned into the full names the checks and the UI expect.

Models cite the source's labels (`[[lean:L12]]`, `[[lean:M8]]`) as readily as its names, and often the
last part of a long name (`[[lean:critLine]]`). Both are unambiguous within one bundle, so they are
rewritten to the full name before anything is checked or stored. A tag that matches nothing, or more
than one declaration, is left alone for the checks to refuse.
"""

from __future__ import annotations

import re

from eddie.decompile.bundle import Bundle

TAG = re.compile(r"\[\[lean:([^\]\s]+)\]\]")


def resolver(bundle: Bundle) -> dict[str, str]:
    """label or unique dotted suffix -> full name (full names map to themselves)."""
    names = sorted(bundle.names)
    out: dict[str, str] = {n: n for n in names}
    for d in bundle.decls:
        out[d.label] = d.name
    for m in bundle.mathlib:
        out[m.label] = m.name
    suffixes: dict[str, set[str]] = {}
    for n in names:
        parts = n.split(".")
        for i in range(1, len(parts)):
            suffixes.setdefault(".".join(parts[i:]), set()).add(n)
    for suffix, owners in suffixes.items():
        if suffix not in out and len(owners) == 1:
            out[suffix] = next(iter(owners))
    return out


def normalize(md: str, table: dict[str, str]) -> tuple[str, int]:
    """Rewrite every resolvable tag to its full name; returns the text and how many tags changed."""
    changed = 0

    def fix(m: re.Match[str]) -> str:
        nonlocal changed
        name = m.group(1)
        target = table.get(name)
        if target is None:  # a projection such as claimAll.2.1 cites claimAll
            stem = re.sub(r"(?:\.\d+)+$", "", name)
            target = table.get(stem) if stem != name else None
        if target is None or target == name:
            return m.group(0)
        changed += 1
        return f"[[lean:{target}]]"

    return TAG.sub(fix, md), changed
