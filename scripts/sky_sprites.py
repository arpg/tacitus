#!/usr/bin/env python3
"""Draws the sky scene's sprite sheets (docs/webchat.md, The sky):
botcore/botcore/chat/webui/sky.svg (the bodies, the sky, the weather over
any land) and scenery/<id>.svg, one file for each scenery's land, which
the app loads only while it is the one shown.

The scene behind the top of Home is pixel art in four kinds of layer, each
one symbol of whole cells (2 CSS px a cell):

- the bodies (BW by BW cells): the sun, and the moon in 8 phases;
- the sky (SW by SH cells, its row 27 at the top of the header): stars,
  the first star, birds, clouds in three covers, rain, drizzle, sleet,
  snow, a bolt;
- the land (LW by LH cells, its top row just under the greeting): for each
  scenery (mountain, city, desert, coast) its layers back to front, in a
  file of its own named for it, with its name as the file's title; and in
  sky.svg, fog and the low clouds that drift over any land;
- what falls low (LW by LH + FALL cells, a period above the land too): it
  repeats every FALL rows, so the app moves it down a period and wraps.

A layer has two colours: `#` is its fill, `+` its second colour
(currentColor), painted after the fill; sky.css gives both by the layer's role (a scenery's symbol
ids: far, cap, sea, mid, tree-far, near, tree, house, gold, door, window, smoke) and
by the hour and the weather. `s` is a faint shade over the fill (the
moon's seas). preprocessor/sky.py names the layers a sky draws; the app
only stacks them.

The land's rows: 0 is just under the greeting; the vote buttons sit on
rows 0 to 21 at the left; the first card starts at row 28. The sun and the
moon rise over rows 0 to 15, so no land is higher than row 8, and what
stands on the land (a house, a crane, a lighthouse) stays right of column
300, which is right of the vote buttons on a phone (the canvas's middle
column is under the middle of the page).

    python3 scripts/sky_sprites.py           write sky.svg and scenery/
    python3 scripts/sky_sprites.py --check   exit 1 when they are not what this draws
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

BW = 16                 # a body's box
SW, SH = 640, 72        # the sky
LW, LH = 640, 40        # the land
FALL = 16               # what falls low repeats every FALL rows
SCENERIES = ("mountain", "city", "desert", "coast")
OUT = Path(__file__).resolve().parents[1] / "botcore" / "botcore" / "chat" / "webui" / "sky.svg"
SCENERY_DIR = OUT.with_name("scenery")
TONES = {"#": "", "+": ' fill="currentColor"', "s": ' fill="#000" fill-opacity=".08"'}

Cells = dict  # (x, y) -> tone


def rnd(i: int, salt: int = 0) -> float:
    """A fixed pseudo-random number in [0, 1) for i: the art is the same on every run."""
    x = math.sin(i * 12.9898 + salt * 78.233) * 43758.5453
    return x - math.floor(x)


def draw(art: str, x0: int, y0: int, into: Cells | None = None, w: int = LW, h: int = LH, top: int = 0) -> Cells:
    """A drawing at (x0, y0): a dot is empty, `#`, `+` and `s` its tones."""
    out = {} if into is None else into
    for y, row in enumerate(art.strip("\n").split("\n")):
        for x, ch in enumerate(row):
            if ch in "#+s" and 0 <= x0 + x < w and top <= y0 + y < h:
                out[(x0 + x, y0 + y)] = ch
    return out


def disc(cx: float, cy: float, r: float, size: int = BW) -> set:
    return {(x, y) for y in range(size) for x in range(size) if (x + .5 - cx) ** 2 + (y + .5 - cy) ** 2 <= r * r}


def land(tops: list[int], rim: int = 0, into: Cells | None = None, bottom: int = LH) -> Cells:
    """Everything from each column's top down: its top `rim` rows the second colour."""
    out = {} if into is None else into
    for x, t in enumerate(tops):
        for y in range(max(0, t), bottom):
            out[(x, y)] = "+" if y < t + rim else "#"
    return out


def wave(base: float, *terms: tuple[float, float, float]) -> list[int]:
    """A rolling line: base plus sines (amplitude, period, phase) per column."""
    return [round(base + sum(a * math.sin(x / p + ph) for a, p, ph in terms)) for x in range(LW)]


def peaks(spec: list[tuple[int, int, float]], floor: int, salt: int) -> list[int]:
    """A ragged ridge: each peak (x, top row, slope), a cell up or down here and there."""
    tops = []
    for x in range(LW):
        t = float(floor)
        for px, py, s in spec:
            t = min(t, py + abs(x - px) * s * (.85 + .3 * rnd(px, salt)))
        t += (1 if rnd(x, salt + 1) > .82 else 0) - (1 if rnd(x, salt + 2) > .9 else 0)
        tops.append(max(8, round(t)))
    return tops


def flatten(tops: list[int], x0: int, x1: int, row: int, shoulder: int = 10) -> None:
    """A flat place on a line for something to stand on, with soft shoulders."""
    for x in range(max(0, x0 - shoulder), min(LW, x1 + shoulder)):
        d = max(0, x0 - x, x - x1 + 1)
        tops[x] = min(tops[x], row + (d * d) // (shoulder * 2)) if d else row


def merge(*layers: Cells) -> Cells:
    out: Cells = {}
    for layer in layers:
        out.update(layer)
    return out


def parts(art: str, x0: int, y0: int, key: dict[str, tuple[str, str]], layers: dict[str, Cells]) -> None:
    """A drawing whose characters name a layer and a tone: key[ch] = (layer, tone)."""
    for y, row in enumerate(art.strip("\n").split("\n")):
        for x, ch in enumerate(row):
            if ch in key and 0 <= x0 + x < LW and 0 <= y0 + y < LH:
                name, tone = key[ch]
                layers[name][(x0 + x, y0 + y)] = tone


def empty(*names: str) -> dict[str, Cells]:
    return {n: {} for n in names}


# -- the bodies -----------------------------------------------------------

def sun() -> Cells:
    """A disc with a warm rim on its lower right and eight short rays."""
    out: Cells = {}
    body = disc(8, 8, 4.3)
    for (x, y) in body:
        out[(x, y)] = "+" if (x + 1, y + 1) not in body else "#"
    for c in ((7, 1), (8, 1), (7, 14), (8, 14), (1, 7), (1, 8), (14, 7), (14, 8), (3, 3), (12, 3), (3, 12), (12, 12)):
        out[c] = "+"
    return out


# The seas, faint, as the full moon shows them (cells from the centre of a
# disc of radius 7; a smaller disc takes them scaled).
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


# -- the sky (its rows 27 to 55 behind the day and the words) -------------

CLOUD = """
.......####.........
.....########.......
...###########.###..
..#################.
.###################
####################
.++++++++++++++++++.
"""
CLOUD_WIDE = """
.........#####...........
......###########........
...###############.####..
..######################.
.########################
#########################
.+++++++++++++++++++++++.
"""
CLOUD_SMALL = """
....####......
..#########...
.############.
##############
.++++++++++++.
"""
BIRD = """
#.....#
.##.##.
...#...
"""
BOLT = """
....###
...###.
..###..
.#####.
...##..
..##...
..#....
.#.....
"""


def stars() -> Cells:
    out: Cells = {(x, y): "#" for x in range(SW) for y in range(2, SH - 2) if rnd(x * 131 + y * 7, 21) > .9968}
    for cx, cy in ((232, 14), (286, 52), (371, 22), (402, 60), (452, 16), (160, 20), (520, 34), (96, 44), (590, 14)):
        for c in ((cx, cy), (cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            out[c] = "+"
    return out


def sky_fall(shape: dict, step: tuple[int, int], salt: int) -> Cells:
    """Sparse streaks or flakes over the sky, one in each cell of a loose grid."""
    out: Cells = {}
    sx, sy = step
    for gy in range(0, SH, sy):
        for gx in range(0, SW, sx):
            x = gx + int(rnd(gx * 7 + gy, salt) * (sx - 3))
            y = gy + int(rnd(gx + gy * 5, salt + 1) * (sy - 4))
            for (dx, dy), tone in shape.items():
                if 0 <= x + dx < SW and 0 <= y + dy < SH:
                    out[(x + dx, y + dy)] = tone
    return out


DROP = {(0, 0): "#", (0, 1): "#", (0, 2): "#"}
DOT = {(0, 0): "#"}
FLAKE = {(0, 0): "#", (-1, 1): "#", (1, 1): "#", (0, 2): "#", (0, 1): "#"}
PELLET = {(0, 0): "+"}


def sky_layers() -> dict[str, Cells]:
    def spots(*s):
        out: Cells = {}
        for art, x, y in s:
            draw(art, x, y, out, SW, SH)
        return out
    return {
        "stars": stars(),
        # in the gap between the day and the words, over the middle of the page
        "star-first": {(320, 36): "#", (319, 36): "#", (321, 36): "#", (320, 35): "#", (320, 37): "#"},
        "birds": spots((BIRD, 304, 30), (BIRD, 317, 35)),
        "clouds-few": spots((CLOUD_SMALL, 288, 24), (CLOUD, 120, 14), (CLOUD_SMALL, 520, 18)),
        "clouds-part": spots((CLOUD_WIDE, 200, 12), (CLOUD, 400, 16), (CLOUD_SMALL, 60, 22), (CLOUD_WIDE, 560, 10)),
        "clouds-deck": spots(*[(CLOUD_WIDE, x, y) for x, y in ((-10, 12), (40, 8), (96, 14), (150, 6), (204, 12),
                                                              (258, 7), (310, 13), (364, 8), (418, 14), (470, 6),
                                                              (524, 11), (578, 8), (624, 13))]),
        "rain": sky_fall(DROP, (26, 18), 31),
        "drizzle": sky_fall(DOT, (24, 16), 33),
        "sleet": merge(sky_fall(DROP, (40, 22), 35), sky_fall(PELLET, (36, 18), 36)),
        "snow": sky_fall(FLAKE, (34, 20), 37),
        "bolt": draw(BOLT, 317, 28, None, SW, SH),
    }


# -- what lies low over any land ------------------------------------------

def low_fall(shape: dict, step: int, salt: int) -> Cells:
    """Streaks or flakes over the land, the same every FALL rows from a
    period above it, so the app can move them down a period and wrap."""
    out: Cells = {}
    for gx in range(0, LW, step):
        x = gx + int(rnd(gx, salt) * (step - 2))
        y0 = int(rnd(gx, salt + 1) * FALL)
        for y in range(y0 - 2 * FALL, LH + FALL, FALL):
            for (dx, dy), tone in shape.items():
                if 0 <= x + dx < LW and -FALL <= y + dy < LH:
                    out[(x + dx, y + dy)] = tone
    return out


def low_layers() -> dict[str, Cells]:
    lc: Cells = {}
    for k, (art, x, y) in enumerate(((CLOUD_SMALL, 40, 12), (CLOUD, 150, 9), (CLOUD_SMALL, 262, 14),
                                     (CLOUD, 372, 10), (CLOUD_SMALL, 470, 13), (CLOUD, 560, 9))):
        draw(art, x, y, lc)
    fog: Cells = {}
    for y, salt in ((11, 41), (15, 43), (19, 45)):
        for x in range(LW):
            if rnd(x // 9, salt) > .3:
                fog[(x, y)] = "#"
                if rnd(x // 7, salt + 1) > .5:
                    fog[(x, y + 1)] = "+"
    return {"fog": fog, "low-clouds": lc,
            "rain-low": low_fall(DROP, 22, 51), "drizzle-low": low_fall(DOT, 18, 53),
            "sleet-low": merge(low_fall(DROP, 36, 55), low_fall(PELLET, 32, 56)), "snow-low": low_fall(FLAKE, 28, 57)}


# -- the sceneries ---------------------------------------------------------

PINE_S = """
..#..
.###.
..#..
.###.
#####
..+..
"""
PINE_L = """
...#...
..###..
...#...
..###..
.#####.
..###..
.#####.
#######
...+...
"""
SMOKE = ((10, -2), (11, -2), (11, -4), (12, -4), (12, -5), (13, -7), (14, -7))


def mountain() -> dict[str, Cells]:
    """Snow on the high peaks, rolling hills with pines, a cabin with a chimney."""
    L = empty("far", "cap", "mid", "tree-far", "near", "tree", "house", "door", "window", "smoke")
    far = peaks([(28, 12, .9), (70, 9, 1.0), (118, 13, .8), (165, 10, .95), (214, 12, .85), (258, 10, 1.0),
                 (300, 12, .9), (336, 9, 1.05), (378, 8, .95), (420, 11, .85), (456, 9, 1.0), (500, 12, .9),
                 (546, 9, .95), (590, 11, .85), (636, 10, .9)], 22, 1)
    land(far, 0, L["far"], 24)
    for x in range(1, LW):  # the falling flank in the second colour, two cells wide
        if far[x] > far[x - 1] and far[x] < 17:
            for k in range(2):
                for y in range(far[x], min(far[x] + 5, 24)):
                    if x + k < LW and far[x + k] <= y:
                        L["far"][(x + k, y)] = "+"
    for x, t in enumerate(far):
        if t <= 11:
            for y in range(t, min(t + 2 + int(rnd(x, 3) * 2), 13)):
                L["cap"][(x, y)] = "#"
    mid = wave(18, (1.6, 31, 0), (1.1, 13, 1.3), (.6, 7.1, .4))
    near = wave(24, (1.4, 23, 2.1), (.9, 9.3, .7))
    flatten(near, 350, 367, 21)
    land(mid, 1, L["mid"], 28)
    land(near, 1, L["near"])
    for x in range(4, LW - 8):
        if rnd(x, 9) > .955 and not 336 < x < 382:
            draw(PINE_S, x, mid[x + 2] - 5, L["tree-far"])
    for x in range(2, LW - 8):
        if (rnd(x, 11) > .968 and not 334 < x < 384) or x in (338, 343, 371):
            draw(PINE_L, x, near[x + 3] - 8, L["tree"])
    parts("""
.........dd..
.........dd..
....rrrrrrr..
...rrrrrrrrr.
..rrrrrrrrrrr
.rrrrrrrrrrrrr
..wwwwwwwwww.
..wwwwwwwwww.
..wddwwwwgg..
..wddwwwwgg..
..wddwwwwww..
""", 352, 10, {"r": ("house", "+"), "w": ("house", "#"), "d": ("door", "#"), "g": ("window", "#")}, L)
    for dx, dy in SMOKE:
        L["smoke"][(352 + dx, 10 + dy)] = "#"
    return L


def city() -> dict[str, Cells]:
    """Pale towers far off, a crane, nearer blocks with windows that light
    at night, a water tower on a roof, and trees along the street."""
    L = empty("far", "cap", "mid", "window", "house", "door", "near", "tree")
    x, i = 0, 0
    while x < LW:
        w = 6 + int(rnd(i, 61) * 11)
        top = 10 + int(rnd(i, 62) * 8)
        for c in range(x, min(LW, x + w)):
            for y in range(top, 24):
                L["far"][(c, y)] = "+" if c >= x + w - 2 else "#"
        if rnd(i, 63) > .7:  # an antenna
            for y in range(top - 2, top):
                L["cap"][(x + w // 2, y)] = "#"
        x += w + (1 if rnd(i, 64) > .6 else 0)
        i += 1
    for y in range(8, 24):  # a tower crane over the far towers, right of the middle
        L["far"][(392, y)] = "#"
        if y % 2:
            L["far"][(393, y)] = "#"
    for c in range(380, 414):
        L["far"][(c, 8)] = "#"
    for c in range(382, 392, 2):
        L["far"][(c, 9)] = "#"
    for y in range(9, 15):
        L["cap"][(408, y)] = "#"
    for c in range(406, 411):
        L["far"][(c, 15)] = "#"
    x, i = 0, 0
    while x < LW:  # the nearer blocks: a lighter roof edge, windows in rows
        w = 10 + int(rnd(i, 71) * 15)
        top = 14 + int(rnd(i, 72) * 6)
        if x <= 356 < x + w:
            top = 17  # the block that carries the water tower
        for c in range(x, min(LW, x + w)):
            for y in range(top, 30):
                L["mid"][(c, y)] = "+" if y == top else "#"
        for wy in (top + 2, top + 5):
            for wx in range(x + 2, x + w - 2, 3):
                r = rnd(wx * 31 + wy, 73)
                if wx < LW and wy < 28 and r > .25:
                    L["window"][(wx, wy)] = "#" if r > .62 else "+"
        x += w + 2
        i += 1
    parts("""
...rrr...
..rrrrr..
.rrrrrrr.
.wwwwwww.
.wrwwwrw.
.wwwwwww.
.d.....d.
.d.d.d.d.
.d.....d.
""", 352, 8, {"r": ("house", "+"), "w": ("house", "#"), "d": ("door", "#")}, L)
    near = wave(27, (.6, 17, .2))
    land(near, 1, L["near"])
    for x in range(0, LW, 23):
        tx = x + int(rnd(x, 81) * 8)
        if not 330 < tx < 380:
            draw("""
.###.
#####
#####
.###.
..+..
..+..
""", tx, near[min(LW - 1, tx + 2)] - 6, L["tree"])
    return L


def desert() -> dict[str, Cells]:
    """Mesas in bands of rock, dunes, cactuses, an adobe house with beams
    showing under its roof and a small chimney."""
    L = empty("far", "cap", "mid", "tree-far", "near", "tree", "house", "door", "window", "smoke")
    far = [24] * LW
    for x0, x1, top in ((-10, 40, 12), (70, 150, 10), (176, 196, 14), (232, 300, 11), (392, 470, 9),
                        (500, 520, 13), (560, 640, 11)):
        for x in range(max(0, x0 - 6), min(LW, x1 + 6)):
            d = max(0, x0 - x, x - x1)
            far[x] = min(far[x], top + d * 2 + (1 if d and rnd(x, 91) > .5 else 0))
    land(far, 0, L["far"], 24)
    for x, t in enumerate(far):
        for y in range(t, 24):
            if (y - t) % 4 == 3 or (x < LW - 1 and far[x + 1] > y and rnd(x + y, 92) > .4):
                L["far"][(x, y)] = "+"
        if t <= 14 and (x == 0 or far[x - 1] <= t + 1) and (x == LW - 1 or far[x + 1] <= t + 1):
            L["cap"][(x, t)] = "#"
    mid = wave(19, (1.2, 41, .6), (.7, 15, 2.0))
    near = wave(24, (1.0, 29, 1.7), (.6, 11, .3))
    flatten(near, 350, 368, 21)
    land(mid, 1, L["mid"], 28)
    land(near, 1, L["near"])
    saguaro = """
...#...
..###..
#.###..
#.###.#
#.###.#
#####.#
..#####
..###..
..###..
..###..
..+++..
"""
    small = """
.#.
###
#+#
"""
    for x in range(10, LW - 10, 37):
        sx = x + int(rnd(x, 93) * 12)
        if 334 < sx < 384:
            continue
        if rnd(x, 94) > .45:
            draw(saguaro, sx, near[sx + 3] - 10, L["tree"])
        else:
            draw(small, sx, near[sx + 1] - 2, L["tree"])
    for x in range(6, LW - 6, 53):
        tx = x + int(rnd(x, 95) * 20)
        if not 334 < tx < 384:
            draw(small, tx, mid[tx + 1] - 2, L["tree-far"])
    parts("""
............cc.
.wwwwwwwwwwwcc.
.wrwwwwwwwwwww.
dwwwdwwwwdwwwwd
.wwwwwwwwwwwww.
.wwwwwwwwwwwww.
.wkkwwwwwwggww.
.wkkwwwwwwggww.
.wkkwwwwwwwwww.
.wkkwwwwwwwwww.
""", 352, 11, {"w": ("house", "#"), "r": ("house", "+"), "c": ("house", "+"), "d": ("door", "#"),
               "k": ("door", "#"), "g": ("window", "#")}, L)
    for dx, dy in SMOKE:
        L["smoke"][(353 + dx, 11 + dy)] = "#"
    return L


def coast() -> dict[str, Cells]:
    """The sea to the horizon, an island far off, a headland with a
    lighthouse whose lamp lights at night, a small sailing boat, a beach
    with grass at the left."""
    L = empty("far", "sea", "mid", "house", "door", "window", "near", "tree")
    isle = [LH] * LW
    for x in range(150, 250):
        isle[x] = 12 - round(3 * math.exp(-((x - 196) / 30) ** 2)) - (1 if 186 < x < 200 else 0)
    land(isle, 0, L["far"], 13)
    for x in range(201, 250):
        L["far"][(x, isle[x])] = "+"
    for y in range(12, LH):  # the sea from the horizon down, glints in short runs
        for x in range(LW):
            L["sea"][(x, y)] = "#"
    for y in range(14, LH, 3):
        for gx in range(0, LW, 19):
            x = gx + int(rnd(gx + y * 3, 101) * 12)
            for k in range(2 + int(rnd(gx, y) * 4)):
                if x + k < LW:
                    L["sea"][(x + k, y)] = "+"
    head = [LH] * LW
    for x in range(352, LW):  # the headland with grass on top, the lighthouse on it
        head[x] = max(13, 30 - round((x - 352) * .9)) if x < 372 else 13 + (1 if rnd(x, 102) > .7 else 0)
    land(head, 2, L["mid"])
    parts("""
..kk..
.kggk.
.kggk.
kkkkkk
.wwww.
.rrrr.
.wwww.
.wwww.
.rrrr.
wwwwww
wwwwww
rrrrrr
""", 380, 1, {"w": ("house", "#"), "r": ("house", "+"), "k": ("door", "#"), "g": ("window", "#")}, L)
    parts("""
...k....
...kw...
...kww..
...kwww.
...kwwww
..rrrrrr
...rrrr.
""", 300, 10, {"w": ("house", "#"), "r": ("house", "+"), "k": ("door", "#")}, L)
    beach = [LH] * LW
    for x in range(0, 300):
        beach[x] = 25 + round(3 * x / 300) + (1 if rnd(x, 103) > .8 else 0)
    land(beach, 1, L["near"])
    for x in range(4, 296, 19):
        gx = x + int(rnd(x, 104) * 9)
        draw("""
#.#.#
.###.
.+#+.
""", gx, beach[gx] - 3, L["tree"])
    return L


SCENE = {"mountain": mountain, "city": city, "desert": desert, "coast": coast}
# Each scenery's layers, back to front: sky.py sends these ids, in this order.
LAYERS = {"mountain": ("far", "cap", "mid", "tree-far", "near", "tree", "house", "door", "window", "smoke"),
          "city": ("far", "cap", "mid", "window", "house", "door", "near", "tree"),
          "desert": ("far", "cap", "mid", "tree-far", "near", "tree", "house", "door", "window", "smoke"),
          "coast": ("far", "sea", "mid", "house", "door", "window", "near", "tree")}


NAMES = {"mountain": "Mountains", "city": "City", "desert": "Desert", "coast": "Coast"}


def sheet() -> dict[str, tuple[Cells, str]]:
    """Every symbol of sky.svg: (cells, viewBox)."""
    s: dict[str, tuple[Cells, str]] = {"sun": (sun(), f"0 0 {BW} {BW}")}
    for p in range(8):
        s[f"moon-{p}"] = (moon(8, 8, 5.2, p), f"0 0 {BW} {BW}")
    for name, cells in sky_layers().items():
        s[name] = (cells, f"0 0 {SW} {SH}")
    for name, cells in low_layers().items():
        s[name] = (cells, f"0 -{FALL} {LW} {LH + FALL}" if name.endswith("-low") else f"0 0 {LW} {LH}")
    return s


def land_sheet(scenery: str) -> dict[str, tuple[Cells, str]]:
    """Every symbol of a scenery's file, its layers back to front."""
    layers = SCENE[scenery]()
    return {role: (layers[role], f"0 0 {LW} {LH}") for role in LAYERS[scenery]}


ORDER = ["sun"] + [f"moon-{p}" for p in range(8)] + list(sky_layers()) + list(low_layers())


def rects(cells) -> list[tuple[int, int, int, int]]:
    """The cells as rectangles (x, y, w, h): each run along a row, grown
    down while the rows below have the same run."""
    rows: dict[int, list[tuple[int, int]]] = {}
    for x, y in cells:
        rows.setdefault(y, []).append(x)
    runs: dict[int, set[tuple[int, int]]] = {}
    for y, xs in rows.items():
        xs.sort()
        got, start = set(), xs[0]
        for a, b in zip(xs, xs[1:] + [None]):
            if b != a + 1:
                got.add((start, a - start + 1))
                start = b
        runs[y] = got
    out = []
    for y in sorted(runs):
        for run in sorted(runs[y]):
            h = 1
            while run in runs.get(y + h, ()):
                runs[y + h].discard(run)
                h += 1
            out.append((run[0], y, run[1], h))
    return out


def path(cells) -> str:
    """One path of whole cells, a rectangle each (rects())."""
    return "".join(f"M{x} {y}h{w}v{h}h-{w}z" for x, y, w, h in rects(cells))


def symbols(sheet_: dict[str, tuple[Cells, str]], order) -> list[str]:
    out = []
    for name in order:
        cells, box = sheet_[name]
        # the second colour and the shade lie over the fill: the fill takes every cell (fewer, longer runs)
        # or only its own (fewer cells), whichever writes shorter
        under = [c for c, t in cells.items() if t == "#"]
        over = {tone: [c for c, t in cells.items() if t == tone] for tone in "+s"}
        fill = min(path(under + over["+"] + over["s"]), path(under + over["s"]), key=len) if over["+"] else \
            path(under + over["s"])
        drawn = [f'<path d="{fill}"/>'] if fill else []
        drawn += [f'<path{TONES[t]} d="{path(over[t])}"/>' for t in "+s" if over[t]]
        out.append(f'<symbol id="{name}" viewBox="{box}" shape-rendering="crispEdges">' + "".join(drawn) + "</symbol>")
    return out


def svg() -> str:
    """sky.svg: the bodies, the sky and the weather over any land."""
    lines = ['<svg xmlns="http://www.w3.org/2000/svg">',
             "<!-- The sky scene's sprites, drawn by scripts/sky_sprites.py (edit the drawings there). Each symbol "
             "is one layer of whole cells: an unset fill takes the layer's colour, currentColor its second "
             "(sky.css). Each scenery's land is a file of its own in scenery/. -->"]
    lines += symbols(sheet(), ORDER)
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def scenery_svg(scenery: str) -> str:
    """scenery/<id>.svg: one scenery's land, its name as its title (the
    Settings page shows it), its layers back to front by role."""
    lines = ['<svg xmlns="http://www.w3.org/2000/svg">', f"<title>{NAMES[scenery]}</title>",
             f"<!-- The {NAMES[scenery].lower()} scenery's land, drawn by scripts/sky_sprites.py. The app loads "
             "this file only while it is the scenery shown. -->"]
    lines += symbols(land_sheet(scenery), LAYERS[scenery])
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def files() -> dict[Path, str]:
    """Every file this draws: sky.svg, the four sceneries' files and the
    city pack's (scripts/sky_cities.py)."""
    import sky_cities
    out = {OUT: svg(), **{SCENERY_DIR / f"{s}.svg": scenery_svg(s) for s in SCENERIES}}
    out.update({SCENERY_DIR / f"{c}.svg": sky_cities.city_svg(c) for c in sky_cities.CITIES})
    return out


def main(argv: list[str]) -> int:
    drawn = files()
    if "--check" in argv:
        same = all(p.is_file() and p.read_text(encoding="utf-8") == t for p, t in drawn.items())
        print("sky.svg and scenery/ are what scripts/sky_sprites.py draws" if same else
              "sky.svg or scenery/ differs: run python3 scripts/sky_sprites.py")
        return 0 if same else 1
    SCENERY_DIR.mkdir(exist_ok=True)
    for p, t in drawn.items():
        p.write_text(t, encoding="utf-8")
        print(f"wrote {p} ({len(t)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
