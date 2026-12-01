#!/usr/bin/env python3
"""Draws the sky tile's sprite sheet, botcore/botcore/chat/webui/sky.svg
(docs/webchat.md, The sky).

Each sprite is one layer on a 24 by 24 pixel grid, and the tile draws a few
of them on top of each other (preprocessor/sky.py, _layers): a body (the sun,
the moon in 8 phases, each also small for a sky with clouds), a cover (clouds
in five places, fog) and what falls (drizzle, rain, heavy rain, sleet, snow,
heavy snow, a bolt), with stars and wind. The drawings are below: a dot is
empty; `#` is the layer's colour (its fill, from app.css); `+` its second
colour (currentColor); `o` a white light, `x` a shade and `s` a faint shade (the moon's seas) over
the colour.
Discs, moon phases and what falls are drawn by rule; the clouds, the bolt,
the fog and the wind by hand.

Each tone of a sprite is one path of whole grid cells, so the sheet stays
sharp at any size. What falls repeats every FALL rows from row 8 down, so
the app moves it down a row at a time and wraps (app.css, sky-fall): its top
rows are behind the cloud.

    python3 scripts/sky_sprites.py           write sky.svg
    python3 scripts/sky_sprites.py --check   exit 1 when sky.svg is not what this draws
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

GRID = 24
FALL = 6
OUT = Path(__file__).resolve().parents[1] / "botcore" / "botcore" / "chat" / "webui" / "sky.svg"
TONES = {"#": "", "+": ' fill="currentColor"', "o": ' fill="#fff" fill-opacity=".55"',
         "x": ' fill="#000" fill-opacity=".16"', "s": ' fill="#000" fill-opacity=".08"'}

Cells = dict  # (x, y) -> tone


def draw(art: str, x0: int, y0: int, into: Cells | None = None) -> Cells:
    out = {} if into is None else into
    for y, row in enumerate(art.strip("\n").split("\n")):
        for x, ch in enumerate(row):
            if ch in TONES and 0 <= x0 + x < GRID and 0 <= y0 + y < GRID:
                out[(x0 + x, y0 + y)] = ch
    return out


def disc(cx: float, cy: float, r: float) -> set:
    return {(x, y) for y in range(GRID) for x in range(GRID) if (x + .5 - cx) ** 2 + (y + .5 - cy) ** 2 <= r * r}


# -- the sun ------------------------------------------------------------

SUN_RAYS = """
........................
........................
........................
...........++...........
...........++...........
.....+.....++.....+.....
......+..........+......
........................
........................
........................
........................
...+++............+++...
...+++............+++...
........................
........................
........................
........................
......+..........+......
.....+.....++.....+.....
...........++...........
...........++...........
"""
SUN_SM_RAYS = """
........................
........................
........+...............
........+...............
....+.......+...........
........................
........................
........................
..++.........++.........
........................
........................
........................
....+.......+...........
........+...............
........+...............
"""


def sun(rays: str, cx: float, cy: float, r: float) -> Cells:
    """The rays as drawn, and a disc with a light on its upper left and a
    warm rim on its lower right."""
    out = draw(rays, 0, 0)
    body = disc(cx, cy, r)
    for (x, y) in body:
        out[(x, y)] = "+" if (x + 1, y + 1) not in body else "#"
    lx, ly = min(x for x, _ in body) + 2, min(y for _, y in body) + 2
    for c in ((lx, ly), (lx + 1, ly), (lx, ly + 1)):
        if c in body:
            out[c] = "o"
    return out


# -- the moon -----------------------------------------------------------

# The seas, faint, as the full moon shows them: a band from the upper left
# to the middle, and a patch below it (cells from the centre of a disc of
# radius 7; a smaller disc takes them scaled).
SEAS = ((-3, -3), (-2, -3), (-3, -2), (-2, -2), (-1, -2), (0, -1), (1, -1), (1, 0), (2, 0), (2, -1),
        (-3, 2), (-2, 2), (-3, 3))
# The age each of the 8 phases is drawn at: inside its eighth of the month,
# where a crescent is thick enough to read and a gibbous moon still shows
# its dark edge.
AGES = (0, 62, 90, 122, 180, 238, 270, 298)


def moon(cx: float, cy: float, r: float, phase: int) -> Cells:
    """Phase 0 new to 4 full and back, as the northern sky shows it: the
    lit side on the right while it grows. The dark side is the second
    colour, faint against the night."""
    age = math.radians(AGES[phase])
    out: Cells = {}
    for (x, y) in disc(cx, cy, r):
        u, v = (x + .5 - cx) / r, (y + .5 - cy) / r
        edge = math.cos(age) * math.sqrt(max(0.0, 1 - v * v))
        lit = u > edge - .1 if phase < 4 else (u < .1 - edge if phase > 4 else True)
        out[(x, y)] = "#" if lit and phase else "+"
    k = r / 7
    for (a, b) in SEAS:
        c = (int(math.floor(cx + (a + .5) * k)), int(math.floor(cy + (b + .5) * k)))
        if out.get(c) == "#":
            out[c] = "s"
    return out


# -- clouds, drawn ------------------------------------------------------

CLOUD = """
.......oooo........
.....oo####oo......
....o########o.....
....##########.oo..
.oo.##############.
o##################
###################
+#################+
.+++++++++++++++++.
"""
CLOUD_UP = """
........oooo........
......oo####oo......
.....o########o.....
.....##########.oo..
.oo..##########o##o.
o##o################
####################
####################
+##################+
.++++++++++++++++++.
"""
WISP = """
....oooo...
..oo####oo.
.o########.
o##########
+#########+
.+++++++++.
"""
BACK = """
......oooo.....
....oo####oo...
...o########o..
.oo##########..
o#############.
###############
+#############+
.+++++++++++++.
"""
BACK_UP = """
.....oooo....
...oo####oo..
..o########o.
.oo#########.
o############
+###########+
.+++++++++++.
"""
FOG = """
.....oooooooooooo.....
....##############....
.....++++++++++++.....
......................
.ooooooooooooo...ooo..
###############.####..
.+++++++++++++...+++..
......................
...ooo...oooooooooooo.
..####..############..
...+++...++++++++++...
"""
BOLT = """
....##+
...##+.
..##+..
.######
....#+.
...#+..
..#+...
.#+....
.+.....
"""
WIND = """
...............###......
..............#...#.....
..................#.....
..###############+......
...+++++++++++++........
......................
.....###############....
......+++++++++++++.....
......................
..#############.........
...++++++++++++#........
...........#...#........
............###.........
"""
STARS = """
..#.................#...
.#o#...............#o#..
..#.................#...
"""


def stars() -> Cells:
    out = draw(STARS, 0, 2)
    draw("..#..\n.#o#.\n..#..", 17, 18, out)
    draw("..#..\n.#o#.\n..#..", 0, 17, out)
    return out


def stars_2() -> Cells:
    return {c: "#" for c in ((8, 1), (15, 3), (22, 9), (1, 11), (11, 22), (22, 14), (6, 20), (19, 1))}


# -- what falls ---------------------------------------------------------

def fall(columns, offsets, shape) -> Cells:
    """`shape` at each column, every FALL rows from row 8 (plus its offset)
    to the bottom: the app moves it down FALL rows and wraps."""
    out: Cells = {}
    for x, off in zip(columns, offsets):
        y = 8 + off
        while y < GRID:
            for (dx, dy), tone in shape.items():
                if 0 <= y + dy < GRID:
                    out[(x + dx, y + dy)] = tone
            y += FALL
    return out


DROP = {(0, 0): "#", (0, 1): "#"}
LONG = {(0, 0): "#", (0, 1): "#", (0, 2): "#"}
DOT = {(0, 0): "#"}
FLAKE = {(0, 0): "#", (-1, 1): "#", (1, 1): "#", (0, 2): "#", (0, 1): "o"}
PELLET = {(0, 0): "+"}


def sheet() -> dict[str, Cells]:
    s: dict[str, Cells] = {
        "sun": sun(SUN_RAYS, 12, 12, 5),
        "sun-sm": sun(SUN_SM_RAYS, 8.5, 8.5, 3.6),
        "stars": stars(),
        "stars-2": stars_2(),
        "cloud": draw(CLOUD, 4, 11),
        "cloud-wisp": draw(WISP, 12, 14),
        "cloud-back": draw(BACK, 1, 5),
        "cloud-up": draw(CLOUD_UP, 2, 3),
        "cloud-dark-up": draw(CLOUD_UP, 2, 3),
        "cloud-back-up": draw(BACK_UP, 10, 1),
        "fog": draw(FOG, 1, 8),
        "drizzle": fall((6, 10, 14, 18), (0, 3, 1, 4), DOT),
        "rain": fall((5, 8, 11, 14, 17), (0, 3, 1, 4, 2), DROP),
        "rain-heavy": fall((4, 6, 8, 10, 12, 14, 16, 18), (0, 3, 1, 4, 2, 5, 3, 0), LONG),
        "sleet": {**fall((5, 11, 17), (0, 1, 2), DROP), **fall((8, 14), (3, 4), PELLET)},
        "snow": fall((6, 12, 17), (0, 3, 1), FLAKE),
        "snow-heavy": {**fall((5, 10, 15), (0, 2, 4), FLAKE), **fall((8, 13, 18), (3, 5, 1), DOT)},
        "bolt": draw(BOLT, 8, 12),
        "wind": draw(WIND, 0, 10),
    }
    for p in range(8):
        s[f"moon-{p}"] = moon(12, 12, 7, p)
        s[f"moon-{p}-sm"] = moon(8.5, 8.5, 4.6, p)
    return s


def path(cells) -> str:
    """One path of whole cells: a rectangle for each run along a row."""
    rows: dict[int, list[int]] = {}
    for x, y in cells:
        rows.setdefault(y, []).append(x)
    out = []
    for y in sorted(rows):
        xs = sorted(rows[y])
        start = prev = xs[0]
        for x in xs[1:] + [None]:
            if x is not None and x == prev + 1:
                prev = x
                continue
            out.append(f"M{start} {y}h{prev - start + 1}v1H{start}z")
            if x is not None:
                start = prev = x
    return "".join(out)


ORDER = ["sun", "sun-sm"] + [f"moon-{p}" for p in range(8)] + [f"moon-{p}-sm" for p in range(8)] + \
    ["stars", "stars-2", "cloud", "cloud-wisp", "cloud-back", "cloud-up", "cloud-dark-up", "cloud-back-up",
     "fog", "drizzle", "rain", "rain-heavy", "sleet", "snow", "snow-heavy", "bolt", "wind"]


def svg() -> str:
    s = sheet()
    lines = ['<svg xmlns="http://www.w3.org/2000/svg">',
             "<!-- The sky tile's sprites, drawn by scripts/sky_sprites.py (edit the drawings there). Each symbol "
             "is one layer on a 24 by 24 grid: an unset fill takes the layer's colour, currentColor its second "
             "(app.css, The sky tile). -->"]
    for name in ORDER:
        cells = s[name]
        parts = []
        for tone in "#+sxo":
            # a light or a shade lies over the layer's colour
            got = [c for c, t in cells.items() if t == tone or (tone == "#" and t in "sxo")]
            if got:
                parts.append(f'<path{TONES[tone]} d="{path(got)}"/>')
        lines.append(f'<symbol id="{name}" viewBox="0 0 {GRID} {GRID}" shape-rendering="crispEdges">'
                     + "".join(parts) + "</symbol>")
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    text = svg()
    if "--check" in argv:
        same = OUT.is_file() and OUT.read_text(encoding="utf-8") == text
        print("sky.svg is what scripts/sky_sprites.py draws" if same else
              "sky.svg differs: run python3 scripts/sky_sprites.py")
        return 0 if same else 1
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT} ({len(text)} bytes, {len(ORDER)} sprites)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
