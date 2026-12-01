"""The decompiler's budget phases, in one place (the orchestrator, the CLI and the decompiler all read them).

Each phase has its own budget: a phase's `--max-spend-usd` counts everything spent under its ledger tags
(`d3:<phase>:…`), across runs. A phase that is not listed here would never reach the decompiler: the
orchestrator would send it to the atlas pipeline, so every list that routes phases imports this one.
"""

from __future__ import annotations

DECOMPILE_PHASES = ("decompile", "book-v2", "book-v3", "book-v4")
# phases that revise the chapters shown now around a block of new input (book-v2: the main line; book-v3: the
# remark crosswalk, with the reader-first task; book-v4: the weak links, told in four beats), and whose summary
# is written around the main line
BOOK_PHASES = ("book-v2", "book-v3", "book-v4")
REMARK_PHASES = ("book-v3", "book-v4")  # the bundles carry the remark's anchors, and the summary reads the crosswalk
BEATS_PHASES = ("book-v4",)  # four beats (setup, key trick, why it closes, hands on), joints and the weak-link list


def is_book(phase: str | None) -> bool:
    return phase in BOOK_PHASES


def uses_remark(phase: str | None) -> bool:
    return phase in REMARK_PHASES


def uses_beats(phase: str | None) -> bool:
    return phase in BEATS_PHASES
