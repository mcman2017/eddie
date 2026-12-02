"""The README's facts ($0, offline): the archive's numbers in the exact form the demo's facts check reads, a spend
figure that is the telemetry export's, and links that lead somewhere in the repository."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
EXPORT = ROOT / "exports" / "eddie_ember_telemetry.json"
# the demo film's facts check reads these substrings in ~/eddie/README.md: keep each one exactly
REQUIRED = ("17.4M", "175,187 `.lean` files", "1,065,486 declarations", "20-chapter", "$10", "2026-11-20")


@pytest.mark.parametrize("fact", REQUIRED)
def test_the_readme_keeps_every_archive_number_in_its_exact_form(fact):
    assert fact in README


def test_the_readme_gives_no_other_line_count():
    # the archive has 17,374,215 lines: "17.4M" is right, and no other figure for it may appear
    assert "17,406,399" not in README and not re.search(r"\b17\.[0-35-9]M\b", README)


def test_the_first_screen_says_what_it_is_where_it_lives_and_what_it_cost():
    top = "\n".join(README.splitlines()[:16])
    assert "muse-ember-1.0" in top and "https://eddie." in top and "$10" in top
    assert "exports/eddie_ember_telemetry.json" in top
    assert re.search(r"\$\d\.\d\d\b", top), "the settled spend, in dollars and cents"


def test_the_spend_figure_is_the_telemetry_exports():
    if not EXPORT.exists():
        pytest.skip("no telemetry export in this checkout (budget export-trace writes it)")
    totals = json.loads(EXPORT.read_text(encoding="utf-8"))["totals"]
    assert f"${totals['total_spend_usd']:.6f}" in README, "the README states the export's exact total"
    assert f"${totals['total_spend_usd']:.2f}" in README and f"{totals['calls']:,} calls" in README
    regions = dict(re.findall(r"^\| \*\*(R\d)[^|]*\|[^|]*\|[^|]*\| ([\d,]+) \|", README, re.M))
    assert set(regions) == {"R1", "R2", "R3", "R4"}
    assert sum(int(n.replace(",", "")) for n in regions.values()) == totals["calls"], "the regions' calls add up"


def test_the_readme_calls_the_export_what_it_is():
    # one row per billed call: ids, region, effort, tokens, cost. It holds no prompt text.
    assert "prompt trace" not in README.lower() and "prompt log" not in README.lower()


def test_the_readme_stays_short_and_links_only_what_the_repository_has():
    # the statement of the problem and of what Eddie did comes first, the details after it
    assert len(README.splitlines()) <= 120
    for target in re.findall(r"\]\((?!https?://|#)([^)\s]+)\)", README):
        assert (ROOT / target).exists(), f"README links {target}, which is not in the repository"
