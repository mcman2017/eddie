"""The site's favicon, E for Ember: `make favicon`.

    uv run python scripts/build_favicon.py

A white capital E on a solid red disc. One outline on a 32-unit grid draws every file, so all the
sizes agree: the disc fills the grid, and the E is a stem with three bars, drawn as a polygon (no
font), whose edges land on whole pixels at 16, 32 and 48 px. The red is the palette's critical red
and the white its card white (eddie/sandbox/style.py mirrors web/src/palette.json).

Writes, into web/public/ (Vite copies it to the root of the built site):
  favicon.svg           the icon browsers prefer (Chrome, Edge, Firefox)
  favicon.ico           16, 32 and 48 px, for browsers and tools that ask for /favicon.ico
  apple-touch-icon.png  180 px and opaque, since iOS fills transparency with black: the disc on
                        the page colour
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from eddie.sandbox.style import STATUS, SURFACE

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "public"
GRID = 32
DISC = STATUS["critical"]
LETTER = SURFACE["card"]
PAGE = SURFACE["page"]
# The E as one outline on the grid, clockwise from the top left: the top bar, the middle bar (two
# units shorter), the bottom bar, and the stem down the left. Every coordinate is even.
E_OUTLINE = ((10, 8), (22, 8), (22, 12), (14, 12), (14, 14), (20, 14), (20, 18), (14, 18),
             (14, 20), (22, 20), (22, 24), (10, 24))
SUPERSAMPLE = 16
ICO_SIZES = (16, 32, 48)
TOUCH = 180
TOUCH_MARGIN = 14


def svg() -> str:
    path = "M" + "L".join(f"{x} {y}" for x, y in E_OUTLINE) + "Z"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">\n'
        f'  <circle cx="16" cy="16" r="16" fill="{DISC}"/>\n'
        f'  <path d="{path}" fill="{LETTER}"/>\n'
        "</svg>\n"
    )


def render(size: int) -> Image.Image:
    """The icon at `size` px, transparent around the disc: drawn 16 times larger, then averaged down."""
    big = size * SUPERSAMPLE
    unit = big / GRID
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, big - 1, big - 1), fill=DISC)
    draw.polygon([(x * unit, y * unit) for x, y in E_OUTLINE], fill=LETTER)
    return img.resize((size, size), Image.Resampling.BOX)


def touch_icon() -> Image.Image:
    icon = render(TOUCH - 2 * TOUCH_MARGIN)
    page = Image.new("RGB", (TOUCH, TOUCH), PAGE)
    page.paste(icon, (TOUCH_MARGIN, TOUCH_MARGIN), icon)
    return page


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "favicon.svg").write_text(svg(), encoding="utf-8")
    largest, *smaller = [render(s) for s in reversed(ICO_SIZES)]
    largest.save(OUT / "favicon.ico", format="ICO", sizes=[(s, s) for s in ICO_SIZES], append_images=smaller)
    touch_icon().save(OUT / "apple-touch-icon.png", format="PNG", optimize=True)
    for name in ("favicon.svg", "favicon.ico", "apple-touch-icon.png"):
        print(f"wrote web/public/{name} ({(OUT / name).stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
