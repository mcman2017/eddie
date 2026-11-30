"""The decompiler's budget phases, in one place (the orchestrator, the CLI and the decompiler all read them).

Each phase has its own budget: a phase's `--max-spend-usd` counts everything spent under its ledger tags
(`d3:<phase>:…`), across runs. A phase that is not listed here would never reach the decompiler: the
orchestrator would send it to the atlas pipeline, so every list that routes phases imports this one.
"""

from __future__ import annotations

DECOMPILE_PHASES = ("decompile", "book-v2", "book-v3")
# phases that revise the chapters shown now around a block of new input (book-v2: the main line; book-v3: the
# remark crosswalk, with the reader-first task), and whose summary is written around the main line
BOOK_PHASES = ("book-v2", "book-v3")
REMARK_PHASES = ("book-v3",)


def is_book(phase: str | None) -> bool:
    return phase in BOOK_PHASES


def uses_remark(phase: str | None) -> bool:
    return phase in REMARK_PHASES
