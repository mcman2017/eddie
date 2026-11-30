"""The favicon, E for Ember: index.html links every icon, each one ships in web/public, and each
draws a white E on the palette's red disc. scripts/build_favicon.py writes them (`make favicon`)."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

from eddie.sandbox.style import STATUS, SURFACE

ROOT = Path(__file__).resolve().parent.parent
PUBLIC = ROOT / "web" / "public"
INDEX = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
LINK = re.compile(r'<link rel="(icon|apple-touch-icon)" href="/([^"]+)"([^>]*)/>')


def _rgb(hex_colour: str) -> tuple[int, int, int]:
    return tuple(int(hex_colour[i : i + 2], 16) for i in (1, 3, 5))


def test_index_links_every_icon_and_each_one_ships():
    links = {href: (rel, rest) for rel, href, rest in LINK.findall(INDEX)}
    assert set(links) == {"favicon.ico", "favicon.svg", "apple-touch-icon.png"}
    for href in links:
        assert (PUBLIC / href).is_file(), f"index.html links /{href}, but web/public has no such file"
    assert 'type="image/svg+xml"' in links["favicon.svg"][1]
    assert links["apple-touch-icon.png"][0] == "apple-touch-icon"


def test_svg_is_a_white_e_on_the_palette_red():
    svg = (PUBLIC / "favicon.svg").read_text(encoding="utf-8")
    assert f'<circle cx="16" cy="16" r="16" fill="{STATUS["critical"]}"/>' in svg
    assert f'fill="{SURFACE["card"]}"' in svg
    assert "<text" not in svg  # the E is an outline: no font to fall back from


def test_ico_holds_16_32_and_48():
    with Image.open(PUBLIC / "favicon.ico") as ico:
        assert sorted(ico.info["sizes"]) == [(16, 16), (32, 32), (48, 48)]


def test_touch_icon_is_opaque_and_draws_the_same_mark():
    with Image.open(PUBLIC / "apple-touch-icon.png") as png:
        assert png.size == (180, 180)
        assert png.mode == "RGB"  # iOS fills a transparent corner with black
        def at(x: float, y: float) -> tuple[int, int, int]:
            """Grid point (x, y) of the 32-unit design, on the 152 px disc inset by 14 px."""
            return png.getpixel((round(14 + 4.75 * x), round(14 + 4.75 * y)))

        assert png.getpixel((2, 2)) == _rgb(SURFACE["page"])
        assert at(26, 16) == _rgb(STATUS["critical"])  # the disc, right of the E
        assert at(12, 16) == _rgb(SURFACE["card"])  # the E's stem
