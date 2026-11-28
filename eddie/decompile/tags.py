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


NAME_THEN_CHIP = re.compile(r"`([^`\n]+)`([ \t]*)\[\[lean:([^\]\s]+)\]\]")  # mirrored in web/src/MathProse.tsx
ALT_TAG = re.compile(r"\[\[(?:L|M|Lean|LEAN|lean4|Lean4)\s*:\s*([^\]\s]+)\]\]")  # [[M:RiemannHypothesis]]
BARE_LABEL = re.compile(r"\[\[([LM]\d+)\]\]")  # [[L20]]: a source label without the lean: prefix


def _resolve(name: str, table: dict[str, str]) -> str | None:
    target = table.get(name)
    if target is None:  # a projection such as claimAll.2.1 cites claimAll
        stem = re.sub(r"(?:\.\d+)+$", "", name)
        target = table.get(stem) if stem != name else None
    return target


def normalize(md: str, table: dict[str, str]) -> tuple[str, int]:
    """Rewrite every resolvable tag to its full name; returns the text and how many tags changed."""
    changed = 0

    def fix(m: re.Match[str]) -> str:
        nonlocal changed
        target = _resolve(m.group(1), table)
        if target is None or target == m.group(1):
            return m.group(0)
        changed += 1
        return f"[[lean:{target}]]"

    def alt(m: re.Match[str]) -> str:
        nonlocal changed
        target = _resolve(m.group(1), table)
        if target is None:
            return m.group(0)
        changed += 1
        return f"[[lean:{target}]]"

    out = TAG.sub(fix, BARE_LABEL.sub(alt, ALT_TAG.sub(alt, md)))

    def dedupe(m: re.Match[str]) -> str:  # "`allChi` [[lean:allChi]]" shows the name twice; the chip alone says it
        nonlocal changed
        code, name = m.group(1), m.group(3)
        if code not in (name, name.rsplit(".", 1)[-1]):
            return m.group(0)
        changed += 1
        return f"[[lean:{name}]]"

    return NAME_THEN_CHIP.sub(dedupe, out), changed


def untag_unquoted(md: str, names: set[str], exists) -> tuple[str, int]:
    """A tag naming a real archive declaration that this chapter's source does not quote cannot be opened
    by the reader, and the chapter never saw its statement: it becomes a plain `code` name (a warning).
    A tag naming nothing in the archive stays, for the checks to refuse; so does a labelled Theorem or
    Lemma block, which is then left without a tag and is refused as such."""
    count = 0

    def fix(m: re.Match[str]) -> str:
        nonlocal count
        name = m.group(1)
        if name in names or name.startswith("Example.") or not exists(name):
            return m.group(0)
        count += 1
        return f"`{name}`"

    return TAG.sub(fix, md), count
