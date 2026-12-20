#!/usr/bin/env python3
"""The city pack: named city sceneries for Home's sky (docs/webchat.md, The
sky), each a pixel-art skyline in the style of scripts/sky_sprites.py with
the two or three landmarks that make it that city at phone size, drawn as
plain shapes (no signs, no text, no marks on buildings). sky_sprites.files()
writes each one as botcore/botcore/chat/webui/scenery/<id>.svg.

Each city's file carries its own facts on its root, so the server needs no
list of them (preprocessor/sky.py, sceneries):
  data-look   the palette family sky.css colours it with ("city")
  data-group  the Settings group it is listed under ("Cities")
  data-at     where Match my place matches it: latitude,longitude
  data-km     how far from there it matches (wide for a sprawling region,
              tight for a small city)
  data-snow   "no" where it practically never snows: the sky then draws a
              snow or sleet report as rain (the words stay the report's)

The land's rows are sky_sprites' (0 just under the greeting, the first card
from row 28); on a 390 px phone the columns shown are about 222 to 418, the
vote buttons over the first 55 of them, so each city's landmarks stand
between columns 280 and 415, and its skyline runs across the whole width.
On a wide window the art repeats, each nearer copy mirrored, so the outer
columns (below about 200 and above about 440) hold only what reads the
same mirrored: a range, low buildings, trees, water. The copies show the
landmark roles (house, gold, door) only outside columns 200 to 440, and
none of the windows on them there (app.js, LANDMARK), so a named shape in
a land layer (a volcano, a slanted tower) goes in that layer's landmark role
(far-mark, mid-mark, cap-mark: the layer's colours, in the middle copy alone). Home shows the land
down to about row 21 and fades it from about row 12, so what makes a city
stands in rows 1 to 16. A white landmark (a dome, an obelisk, a shell) is
white stone (house) with its shaded side and its dark details in the door
role's two tones, since white alone barely shows on a pale sky; a sprite
draws one cell by cell.

Mountains close behind a city are one continuous range (crest, range_wall),
never single peaks: its crest through a few named points, the faces that
rise to the right lit, the rest in shade, snow under the crest. A lone
volcano far off (Tokyo's, Seattle's) is one cone with a flat top, clear of
the roofs, its snow under its outline. ORDER draws the mountains in the mid layer and
the city in front of them in the far layer's pale tones, so they stand out
against a pale sky; Los Angeles draws its hills in the near layer's green.
"""
from __future__ import annotations

import math

import sky_sprites as S
from sky_sprites import LH, LW, Cells, rnd

# Back to front. The windows lie over the landmarks (house, gold, door), so a window drawn on one shows; a
# landmark drawn over a window takes it away (put), as a building in front hides one behind it.
MARKED = ("far", "cap", "mid")


def with_marks(roles):
    """The roles with a landmark role (<layer>-mark) right after each marked layer."""
    return tuple(x for r in roles for x in ((r, f"{r}-mark") if r in MARKED else (r,)))


ROLES = with_marks(("far", "cap", "sea", "mid", "house", "gold", "door", "window", "near", "tree"))
COVER = ("house", "gold", "door")


def new() -> dict[str, Cells]:
    return {r: {} for r in ROLES}


def put(L, role, x, y, tone="#"):
    if 0 <= x < LW and 1 <= y < LH:
        L[role][(x, y)] = tone
        if role in COVER:
            L["window"].pop((x, y), None)


def box(L, role, x, y, w, h, tone="#"):
    for i in range(x, x + w):
        for j in range(y, y + h):
            put(L, role, i, j, tone)


def taper(L, role, cx, top, bottom, w_top, w_bottom, tone="#"):
    """A shape symmetric about cx, w_top wide at row top to w_bottom at row bottom."""
    for y in range(top, bottom + 1):
        t = (y - top) / max(1, bottom - top)
        w = max(1, round(w_top + (w_bottom - w_top) * t))
        box(L, role, cx - w // 2, y, w, 1, tone)


def dome(L, role, cx, base, r, tone="#"):
    for y in range(base - r, base + 1):
        half = int(math.sqrt(max(0, r * r - (base - y) ** 2)) + .35)
        box(L, role, cx - half, y, 2 * half + 1, 1, tone)


def ring(L, role, cx, cy, r, tone="#"):
    for a in range(0, 360, 4):
        put(L, role, round(cx + r * math.cos(math.radians(a))), round(cy + r * math.sin(math.radians(a))), tone)


def line(L, role, x0, y0, x1, y1, tone="#"):
    n = max(abs(x1 - x0), abs(y1 - y0), 1)
    for k in range(n + 1):
        put(L, role, round(x0 + (x1 - x0) * k / n), round(y0 + (y1 - y0) * k / n), tone)


def water(L, top, x0=0, x1=LW, salt=0):
    for y in range(top, LH):
        for x in range(x0, x1):
            L["sea"][(x, y)] = "#"
    for y in range(top + 2, LH, 3):
        for gx in range(x0, x1, 17):
            x = gx + int(rnd(gx + y * 3, 201 + salt) * 10)
            for k in range(2 + int(rnd(gx, y + salt) * 3)):
                if x + k < x1:
                    L["sea"][(x + k, y)] = "+"


def ground(L, top, x0=0, x1=LW):
    for x in range(x0, x1):
        for y in range(top, LH):
            L["near"][(x, y)] = "+" if y == top else "#"


def skyline(L, x0, x1, low, high, salt, gap=1, roof=1, windows=True, role="mid", bottom=LH):
    """Blocks from row `high` (tallest) to `low` (lowest) tops down to row `bottom` (a shore), a lighter roof
    edge `roof` rows deep, windows in rows that light at night."""
    x, i = x0, 0
    while x < x1:
        w = 5 + int(rnd(i, salt) * 9)
        top = high + int(rnd(i, salt + 1) * (low - high))
        for c in range(x, min(x1, x + w)):
            for y in range(top, bottom):
                put(L, role, c, y, "+" if y < top + roof else "#")
        if windows:
            for wy in range(top + roof + 1, min(27, bottom), 3):
                for wx in range(x + 1, min(x1, x + w) - 1, 2):
                    r = rnd(wx * 31 + wy, salt + 2)
                    if r > .3:
                        put(L, "window", wx, wy, "#" if r > .64 else "+")
        x += w + (gap if rnd(i, salt + 3) > .5 else 0)
        i += 1


def towers(L, x0, x1, low, high, salt, role="far", bottom=LH):
    """Narrow towers wall to wall, tops from row `high` to row `low`, some stepping in near the top, the rows of
    their windows lighting at night: a dense downtown seen from afar."""
    x, i = x0, 0
    while x < x1:
        w, top = 3 + int(rnd(i, salt) * 4), high + int(rnd(i, salt + 1) * (low - high))
        step = 2 if w >= 5 and rnd(i, salt + 2) > .55 else 0
        for c in range(x, min(x1, x + w)):
            inner = x < c < x + w - 1
            for y in range(top if inner or not step else top + step, bottom):
                put(L, role, c, y, "+" if y == top or (y == top + step and not inner) else "#")
        for wy in range(top + step + 2, min(27, bottom), 2):
            for wx in range(x + 1, min(x1, x + w) - 1, 2):
                r = rnd(wx * 13 + wy, salt + 3)
                if r > .45:
                    put(L, "window", wx, wy, "#" if r > .72 else "+")
        x, i = x + w, i + 1


def hills(L, role, base, amp, period, phase, x0=0, x1=LW, rim=0):
    tops = [LH] * LW
    for x in range(x0, x1):
        tops[x] = round(base + amp * math.sin(x / period + phase) + amp * .4 * math.sin(x / (period / 2.7) + 1))
    S.land(tops, rim, L[role])


def crest(points, salt, smooth=()):
    """A range's crest, a row for each column: straight runs between the points (x, row) and out to both
    edges, a cell up or down here and there, except over the (x0, x1) runs in `smooth` (a flat top)."""
    pts = sorted(points)
    tops = []
    for x in range(LW):
        if x <= pts[0][0]:
            t = pts[0][1]
        elif x >= pts[-1][0]:
            t = pts[-1][1]
        else:
            (xa, ya), (xb, yb) = next((a, b) for a, b in zip(pts, pts[1:]) if a[0] <= x <= b[0])
            t = ya + (yb - ya) * (x - xa) / max(1, xb - xa)
        if not any(a <= x <= b for a, b in smooth):
            t += (1 if rnd(x, salt) > .85 else 0) - (1 if rnd(x, salt + 1) > .95 else 0)
        tops.append(max(1, round(t)))
    return tops


def range_wall(L, tops, snow_from, salt, bottom=26, role="far", lit_tone="#", shade_tone="+"):
    """One continuous range of mountains in the layer `role`: the faces that rise to the right lit, the rest
    in shade, the line between them leaning down from each summit as a spur does; and snow where the crest
    is above row snow_from, under the crest's own row, which draws the outline against a pale sky, deeper
    the higher the crest, and down a gully here and there."""
    near = [sum(tops[max(0, x - 7):x + 8]) / len(tops[max(0, x - 7):x + 8]) for x in range(LW)]
    lit = [near[min(LW - 1, x + 2)] < near[max(0, x - 2)] - .7 for x in range(LW)]
    for x, t in enumerate(tops):
        for y in range(t, bottom):
            put(L, role, x, y, lit_tone if lit[max(0, x - (y - t) // 2)] else shade_tone)
    for x, t in enumerate(tops):
        if t >= snow_from:
            continue
        deep = 1 + (snow_from - t) * 2 // 3 + (2 if rnd(x // 2, salt + 3) > .75 else 0) - (1 if rnd(x, salt + 2) > .7 else 0)
        for y in range(t + 1, min(t + 1 + deep, bottom)):
            put(L, "cap", x, y)


def canopy(L, x0, x1, top, salt, bottom=26):
    """Round crowns of trees side by side, from about row top down to bottom, the way a park's trees stand
    in front of a city."""
    x, i = x0, 0
    while x < x1:
        r = 2 + int(rnd(i, salt) * 3)
        t = top + int(rnd(i, salt + 1) * 2)
        for dx in range(-r, r + 1):
            if x0 <= x + dx < x1:
                box(L, "tree", x + dx, t + (1 if abs(dx) == r else 0), 1, bottom - t)
        x += r + 1 + int(rnd(i, salt + 2) * 3)
        i += 1


def palm(L, x, base, h):
    for y in range(base - h, base):
        put(L, "tree", x, y, "+")
    top = base - h
    for dx, dy in ((-3, 1), (-2, 0), (-1, -1), (0, -1), (1, -1), (2, 0), (3, 1), (-2, 1), (2, 1), (-4, 2), (4, 2)):
        put(L, "tree", x + dx, top + dy)


def umbrella_pine(L, x, base, h):
    for y in range(base - h, base):
        put(L, "tree", x, y, "+")
    box(L, "tree", x - 4, base - h - 2, 9, 2)
    box(L, "tree", x - 3, base - h - 3, 7, 1)


def sprite(L, art, x0, y0, key):
    """A drawing with its top left at (x0, y0), one character a cell: key[ch] is its (role, tone); any other
    character is empty."""
    for y, row in enumerate(art.strip("\n").split("\n")):
        for x, ch in enumerate(row):
            if ch in key:
                put(L, key[ch][0], x0 + x, y0 + y, key[ch][1])


def boat(L, x, y):
    box(L, "house", x, y, 6, 1, "+")
    box(L, "house", x + 1, y + 1, 4, 1, "+")
    box(L, "house", x + 2, y - 2, 2, 2)


# -- the cities -----------------------------------------------------------

def san_francisco():
    L = new()
    hills(L, "far", 15, 3, 23, 1.0, 0, 300)
    water(L, 20, salt=1)
    skyline(L, 352, LW, 21, 12, 11, roof=1)
    hills(L, "near", 23, 2, 13, .3, 356, LW, rim=1)
    t1, t2, deck = 290, 336, 19  # the bridge: two towers, the cables between and to the shores
    for tx in (t1, t2):
        box(L, "house", tx - 1, 4, 3, 22, "+")
        box(L, "house", tx - 1, 8, 3, 1)
        box(L, "house", tx - 1, 13, 3, 1)
    box(L, "house", 256, deck, 112, 1, "+")
    for x in range(256, 368):
        if x <= t1:
            y = deck - 1 - round((deck - 5) * ((x - 256) / (t1 - 256)) ** 1.6)
        elif x >= t2:
            y = deck - 1 - round((deck - 5) * ((368 - x) / (368 - t2)) ** 1.6)
        else:
            m = (x - (t1 + t2) / 2) / ((t2 - t1) / 2)
            y = round(15 - 10 * m * m)
        put(L, "house", x, y, "+")
        if x % 4 == 0 and y < deck - 1:
            for yy in range(y + 1, deck):
                put(L, "door", x, yy)
    taper(L, "house", 386, 2, 25, 1, 9)  # the pyramid tower
    box(L, "house", 381, 13, 2, 2)
    box(L, "house", 390, 13, 2, 2)
    boat(L, 268, 26)
    return L


# The needle: its spire, the cap, the halo's ring, the deck, the restaurant's glass, the saucer's underside,
# the legs drawing in to the waist and spreading to the ground on each side of the core. W white, s its shade,
# d dark.
NEEDLE = """
.......d.......
.......d.......
......sWs......
sWWWWWWWWWWWWWs
.sWWWWWWWWWWWs.
..ddddddddddd..
....sWWWWWs....
.....sWWWs.....
......sWs......
......sWs......
.....s.W.s.....
.....s.W.s.....
....s..W..s....
....s..W..s....
...s...W...s...
...s...W...s...
..s....W....s..
"""


def seattle():
    """The city from the hill to its north: the volcano's broad cone behind it in the mid layer, snow under its
    outline; downtown's towers in front in the far layer's pale tones (ORDER), the tallest dark; the needle at
    the left, standing on its legs; the bay at the right."""
    L = new()
    fx, peak = 380, 2  # the volcano: a broad top, its slopes steepest under it and easing out, its left flank lit
    top = {}
    for y in range(peak, 18):
        d = y - peak
        half = 6 + 1.9 * d + .1 * d * d
        for x in range(round(fx - half), round(fx + half) + 1):
            top.setdefault(x, y)
            put(L, "mid-mark", x, y, "+" if x < fx - 4 - d * 1.1 else "#")
    for x, t in top.items():  # the snow, under the outline, deep on the top and down the glaciers
        if t > peak + 7:
            continue
        low = peak + 4 + (3 if rnd(x // 2, 22) > .55 else 0) + (2 if rnd(x // 3, 23) > .7 else 0) - (t - peak) // 3
        for y in range(t + 1, low + 1):
            put(L, "cap-mark", x, y)
    for x in range(LW):  # the low hills round the city, over the cone's foot
        t = round(14.5 + .8 * math.sin(x / 19 + 1.0) + .5 * math.sin(x / 7.3))
        box(L, "mid", x, t, 1, 18 - t)
        for y in range(t, 18):
            L["mid-mark"].pop((x, y), None)
    towers(L, 304, 368, 12, 7, 31, bottom=18)  # downtown, close together; lower blocks on to both sides
    skyline(L, 0, 304, 16, 12, 33, gap=0, role="far", bottom=18)
    skyline(L, 368, LW, 16, 13, 32, gap=0, role="far", bottom=18)
    box(L, "door", 340, 5, 3, 13)  # the tallest tower, dark, stepping out
    box(L, "door", 338, 7, 7, 11)
    box(L, "door", 343, 5, 1, 13, "+")
    box(L, "door", 345, 7, 1, 11, "+")
    water(L, 18, 400, LW, salt=2)
    sprite(L, NEEDLE, 285, 1, STONE)
    return L


# The great dome from the Mall: the statue on the lantern, the dome lit at the left and shaded at the right,
# the attic's small windows, the colonnade's columns against the dark behind them, the drum. W white stone, s its
# shade, d dark.
DOME = """
.........s.........
........WWs........
........WdW........
.......WWWss.......
.....WWWWWWWss.....
....WWWWWWWWWss....
...WWWWWWWWWWWss...
..sWWWWWWWWWWWWss..
..sWWWWWWWWWWWWss..
..dWdWdWdWdWdWdWd..
.WWWWWWWWWWWWWWWss.
.WdWdWdWdWdWdWdWdW.
.WdWdWdWdWdWdWdWdW.
sWWWWWWWWWWWWWWWWss
"""
# The memorial at the Mall's west end: its attic, the frieze in shade, the colonnade, the steps.
MEMORIAL = """
..sWWWWWWWWWWWWWWWs..
.sssssssssssssssssss.
.WdWdWdWdWdWdWdWdWdW.
.WdWdWdWdWdWdWdWdWdW.
.WdWdWdWdWdWdWdWdWdW.
sWWWWWWWWWWWWWWWWWWWs
"""
STONE = {"W": ("house", "#"), "s": ("door", "+"), "d": ("door", "#")}


def washington():
    """The Mall: the obelisk, far the tallest, its shaded side to the right; the great dome on its colonnade
    over the long wings at the right; the memorial's colonnade at the left; the low, even city behind the
    trees, nothing in it near the obelisk's height."""
    L = new()
    skyline(L, 0, LW, 15, 13, 41, windows=False, role="far")
    box(L, "door", 290, 1, 1, 1, "+")  # the obelisk: its point, the shaft
    box(L, "house", 289, 2, 1, 20)
    box(L, "door", 290, 2, 1, 20, "+")
    box(L, "door", 291, 2, 1, 20, "+")
    cx = 356
    sprite(L, DOME, cx - 9, 2, STONE)
    box(L, "house", cx - 34, 16, 69, 6)  # the wings and the portico's pediment
    box(L, "door", cx + 28, 16, 7, 6, "+")
    taper(L, "house", cx, 15, 15, 13, 13)
    for x in range(cx - 33, cx + 34, 2):
        put(L, "door", x, 17)
        put(L, "door", x, 18)
    sprite(L, MEMORIAL, 228, 11, STONE)
    canopy(L, 0, 226, 15, 168)  # the trees along the Mall, the monuments above them
    canopy(L, 250, 286, 16, 169)
    canopy(L, 294, cx - 35, 16, 170)
    canopy(L, cx + 35, LW, 15, 171)
    return L


def new_york():
    """New York from the harbour, the river in front: Lower Manhattan's tapered glass tower with its spire, Midtown
    behind it with the stepped tower (its mast and antenna) and the crown of arches with its needle, and at the
    right the bridge to Brooklyn: two stone towers, each with two tall arches the deck runs through, the cables
    hung between them and down to the shores, stays fanned from their tops."""
    L = new()
    shore = 17
    # Manhattan's towers far off, close together: lower round the tapered tower, tallest in midtown
    towers(L, 0, 272, 14, 10, 51, bottom=shore)
    towers(L, 272, 298, 15, 11, 57, bottom=shore)
    towers(L, 298, 352, 12, 8, 56, bottom=shore)
    skyline(L, 352, LW, 15, 12, 55, gap=0, role="far", bottom=shore)  # Brooklyn's lower roofs behind the bridge
    skyline(L, 0, 344, 16, 13, 53, role="mid", bottom=shore)  # nearer, lower blocks on Manhattan's shore
    water(L, shore, salt=3)
    cx = 284  # the glass tower: tapered, its lit face a tall triangle, the spire
    for y in range(5, shore):
        half = 1 + (y - 5) * 4 // 11
        box(L, "mid-mark", cx - half, y, 2 * half + 1, 1)
        face = (y - 5) * (half + 1) // 12
        box(L, "mid-mark", cx - face, y, 2 * face + 1, 1, "+")
    box(L, "mid-mark", cx, 1, 1, 4)
    cx = 308  # the stepped tower: the antenna, the mast, the crown stepping out, the shaft with its piers
    box(L, "door", cx, 1, 1, 3)
    box(L, "door", cx - 1, 4, 3, 3)
    box(L, "door", cx - 2, 7, 5, 2)
    box(L, "door", cx - 3, 9, 7, shore - 9)
    for x, y in ((cx - 1, 4), (cx + 1, 4), (cx - 2, 7), (cx + 2, 7), (cx - 3, 9), (cx + 3, 9)):
        put(L, "door", x, y, "+")  # the light on each setback's edge and down its sunny side
    for y in range(4, shore):
        put(L, "door", cx + (1 if y < 7 else 2 if y < 9 else 3), y, "+")
    for wy in range(5, shore):
        for wx in range(cx - 2, cx + 3, 2):
            if wy >= 9 or wx == cx:  # the crown lit, a window here and there down the shaft
                put(L, "window", wx, wy, "#" if wy < 9 or rnd(wx * 7 + wy, 52) > .75 else "+")
    cx = 330  # the crown of arches: the needle, the tiers stepping out with their windows, the shaft
    box(L, "house", cx, 1, 1, 4)
    for y, half in ((5, 0), (6, 1), (7, 1), (8, 2), (9, 2), (10, 3), (11, 3)):
        box(L, "house", cx - half, y, 2 * half + 1, 1)
    for x, y in ((cx, 7), (cx - 1, 9), (cx + 1, 9), (cx - 2, 11), (cx, 11), (cx + 2, 11)):
        put(L, "window", x, y)
    box(L, "house", cx - 3, 12, 7, shore - 12)
    for wy in (13, 15):
        for wx in (cx - 2, cx, cx + 2):
            put(L, "window", wx, wy, "#" if rnd(wx + wy * 5, 54) > .5 else "+")
    t1, t2, side, top, deck = 366, 404, 22, 3, 12
    for tx in (t1, t2):  # the bridge's stone towers: three piers and two tall arches the deck runs through
        box(L, "house", tx - 3, top, 7, shore - top)
        for ax in (tx - 2, tx - 1, tx + 1, tx + 2):
            for y in range(top + 3, deck + 1):
                L["house"].pop((ax, y), None)
    for x in range(t1 - side, t2 + side + 1):  # the main cable, hung between the towers and down to each shore
        if t1 - 3 <= x <= t1 + 3 or t2 - 3 <= x <= t2 + 3:
            continue
        if x < t1 or x > t2:
            s = (t1 - x if x < t1 else x - t2) / side
            y = round(top + (deck - top) * s + 2 * s * (1 - s))
        else:
            m = (x - (t1 + t2) / 2) / ((t2 - t1) / 2)
            y = round(deck - 1 - (deck - 1 - top) * m * m)
        put(L, "door", x, y)
        if x % 3 == 0:
            for yy in range(y + 1, deck):
                put(L, "door", x, yy, "+")
    for tx in (t1, t2):  # the stays, fanned from each tower's top to the deck
        for d in (6, 12):
            line(L, "door", tx - 4, top + 1, tx - 3 - d, deck - 1, "+")
            line(L, "door", tx + 4, top + 1, tx + 3 + d, deck - 1, "+")
    box(L, "door", t1 - side, deck, t2 - t1 + 2 * side + 1, 1, "+")  # the deck
    return L


# The hills behind Los Angeles as the city sees them from the south, rounded: (x, the row of its top, how wide)
# for each, over a low ridge. The peak with the mast and the sign's letters on its face, the peak whose spur
# carries the domed observatory, lower hills on to both ends.
LA_HILLS = [(140, 8.5, 40), (214, 7.5, 26), (262, 6, 14), (286, 4, 13), (318, 4.5, 14), (348, 7, 18), (410, 8, 30),
            (480, 7.5, 34), (560, 9, 40)]


def los_angeles():
    """The hills at the back in the near layer's green (ORDER), the sign's letters a pale strip on them (cap), the
    observatory on its spur; the low city in front of them in the far layer's pale tones; downtown's short
    cluster: the dark twin towers, the glass tower whose sail-shaped crown rises to a spire, the round tower with
    its crown of setbacks and its glass top, the dark slab; palms in front."""
    L = new()
    tops = []
    for x in range(LW):
        rises = [t + (11.5 - t) * (1 - math.exp(-((x - px) / w) ** 2)) for px, t, w in LA_HILLS]
        tops.append(round(min([11.5 + .6 * math.sin(x / 37)] + rises)))
    range_wall(L, tops, 0, 62, bottom=18, role="near", lit_tone="+", shade_tone="#")
    box(L, "door", 286, 1, 1, 3, "+")  # the mast on the peak
    x = 279  # the sign: nine white letters in a row on the peak's face
    for w in (1, 1, 1, 1, 1, 2, 1, 1, 1):
        box(L, "cap-mark", x, 7, w, 2)
        x += w + 1
    cx = 322  # the observatory: a long white front, the big dome in the middle, a small dome at each end
    box(L, "house", cx - 7, 8, 15, 2)
    box(L, "house", cx - 2, 7, 5, 1)
    box(L, "door", cx - 1, 5, 3, 1)
    box(L, "door", cx - 2, 6, 5, 1)
    for ex in (cx - 6, cx + 6):
        box(L, "house", ex - 1, 7, 3, 1)
        put(L, "door", ex, 6)
    for x in range(cx - 5, cx + 6, 2):  # its windows, lit in the evening
        put(L, "window", x, 9, "#")
    skyline(L, 0, LW, 17, 14, 63, gap=0, role="far")  # the low city spread out on the plain
    for x0, top, w in ((342, 10, 5), (348, 11, 4)):  # the dark twin towers
        box(L, "door", x0, top, w, LH - top)
        for wy in range(top + 2, 18, 2):
            for wx in range(x0 + 1, x0 + w - 1, 2):
                put(L, "window", wx, wy, "#" if rnd(wx * 3 + wy, 64) > .6 else "+")
    cx = 358  # the glass tower: its crown a sail rising to the left, the spire
    for x in range(cx - 3, cx + 4):
        top = 4 + round(((x - (cx - 3)) / 6) ** 1.6 * 3)
        box(L, "door", x, top, 1, LH - top, "+")
    box(L, "door", cx - 3, 1, 1, 3, "+")
    for wy in range(9, 18, 2):
        for wx in (cx - 2, cx, cx + 2):
            put(L, "window", wx, wy, "#" if rnd(wx * 5 + wy, 65) > .55 else "+")
    cx = 373  # the round tower: its setbacks stepping in to the glass crown
    box(L, "house", cx - 3, 7, 7, LH - 7)
    box(L, "house", cx - 2, 5, 5, 2)
    box(L, "house", cx - 1, 4, 3, 1)
    box(L, "window", cx - 1, 4, 3, 1, "#")
    put(L, "window", cx, 5, "#")
    for wy in range(8, 18, 2):
        for wx in range(cx - 2, cx + 3, 2):
            put(L, "window", wx, wy, "#" if rnd(wx * 7 + wy, 66) > .6 else "+")
    box(L, "door", 381, 7, 5, LH - 7)  # the dark slab
    box(L, "door", 387, 11, 6, LH - 11, "+")
    box(L, "house", 394, 12, 5, LH - 12)
    for x0, w, top in ((381, 5, 7), (387, 6, 11), (394, 5, 12)):
        for wy in range(top + 2, 18, 2):
            for wx in range(x0 + 1, x0 + w - 1, 2):
                put(L, "window", wx, wy, "#" if rnd(wx * 11 + wy, 67) > .6 else "+")
    for x, h in ((120, 10), (150, 14), (190, 11), (226, 15), (244, 10), (268, 14), (304, 8), (337, 14), (409, 15),
                 (417, 11), (446, 13), (480, 10), (520, 15), (560, 11)):  # palms, the tallest heads against the sky
        palm(L, x, 19, h)
    return L


def paris():
    L = new()
    hills(L, "far", 15, 2, 31, 2.0, 0, LW)
    for x in range(0, LW, 9):  # the long rows of houses, their grey roofs and chimneys
        top = 18 + (1 if rnd(x, 71) > .5 else 0)
        box(L, "mid", x, top, 8, LH - top)
        box(L, "mid", x, top, 8, 2, "+")
        put(L, "door", x + 2, top - 1)
        for wx in range(x + 1, x + 7, 2):
            for wy in (top + 3, top + 6):
                put(L, "window", wx, wy, "#" if rnd(wx + wy, 72) > .6 else "+")
    cx = 312  # the lattice tower
    for y in range(4, 26):
        spread = 1 if y < 9 else 2 if y < 14 else round(2 + (y - 14) * .8) if y < 20 else round(7 + (y - 20) * 1.1)
        for side in (-1, 1):
            put(L, "door", cx + side * spread, y)
            put(L, "door", cx + side * (spread - 1), y)
        if y % 2 == 0 and spread > 2:
            for x in range(cx - spread + 1, cx + spread):
                if (x + y) % 3 == 0:
                    put(L, "door", x, y)
    box(L, "door", cx, 1, 1, 3)
    box(L, "door", cx - 1, 3, 3, 1)
    box(L, "door", cx - 4, 13, 9, 1)
    box(L, "door", cx - 8, 19, 17, 1)
    for x in range(cx - 4, cx + 5):  # the arch between the legs
        for y in range(22, 26):
            if abs(x - cx) < 4 - (25 - y) // 2:
                L["door"].pop((x, y), None)
    hills(L, "far", 13, 2, 9, .4, 372, 420)  # the hill and the white church of domes on it
    dome(L, "house", 396, 12, 5)
    box(L, "house", 391, 13, 11, 4)
    dome(L, "house", 388, 13, 2)
    dome(L, "house", 404, 13, 2)
    box(L, "house", 396, 4, 1, 3)
    box(L, "house", 408, 8, 2, 5)
    return L


def london():
    L = new()
    skyline(L, 0, LW, 21, 13, 81)
    water(L, 26, salt=4)
    box(L, "house", 280, 18, 40, 8)  # the long gothic building on the river and its clock tower
    for x in range(281, 320, 3):
        put(L, "house", x, 17, "+")
    box(L, "house", 291, 6, 5, 20)
    box(L, "window", 292, 8, 3, 2)
    taper(L, "house", 293, 1, 5, 1, 5, "+")
    box(L, "house", 314, 10, 4, 8)
    taper(L, "house", 315, 6, 9, 1, 4, "+")
    ring(L, "door", 352, 13, 11)  # the wheel, its spokes and cars
    for a in range(0, 360, 30):
        line(L, "door", 352, 13, round(352 + 11 * math.cos(math.radians(a))), round(13 + 11 * math.sin(math.radians(a))), "+")
        put(L, "house", round(352 + 12 * math.cos(math.radians(a))), round(13 + 12 * math.sin(math.radians(a))))
    line(L, "door", 352, 13, 344, 26)
    line(L, "door", 352, 13, 360, 26)
    taper(L, "mid-mark", 402, 2, 25, 1, 11, "+")  # the glass spike
    return L


def rome():
    L = new()
    hills(L, "far", 15, 2, 19, 1.3, 0, LW)
    for x in range(0, LW, 7):  # low old houses with tiled roofs
        top = 19 + int(rnd(x, 91) * 3)
        box(L, "mid", x, top, 6, LH - top)
        box(L, "mid", x, top, 6, 1, "+")
    ground(L, 25)
    # the great oval arena: three tiers of arches under a high wall with small windows, its ends curving
    # away; at the right its outer ring is broken off in steps down to the lower inner ring. The arches are
    # windows, so the arena glows at night.
    x0, x1, brk = 283, 342, 318
    for x in range(x0, x1):
        top = 8 + (1 if x in (x0, x1 - 1) else 0)
        if x >= brk:
            top = min(16, 8 + (x - brk) * 3 // 4 + (2 if rnd(x // 2, 92) > .6 else 0))
        box(L, "house", x, top, 1, 25 - top)
    for x in range(x0 + 1, x1 - 3, 4):
        for y in (21, 17, 13):  # the ground arcade, the second and third tiers: round-topped arches
            if all((x + k, y - 1) in L["house"] for k in range(3)):
                put(L, "window", x + 1, y, "+" if y < 21 else "#")
                box(L, "window", x, y + 1, 3, 2, "+" if y < 21 else "#")
        if all((x + k, 9) in L["house"] for k in range(3)) and (x - x0) % 8 == 1:
            put(L, "window", x + 1, 10, "+")  # the wall's small windows, every other bay
    box(L, "house", 378, 15, 22, 10)  # the great dome over its church
    box(L, "house", 382, 11, 14, 4)
    dome(L, "house", 389, 10, 7)
    box(L, "house", 388, 1, 3, 3)
    for x in range(379, 400, 2):
        put(L, "door", x, 19)
    for x, h in ((362, 12), (412, 11), (274, 11), (248, 12)):
        umbrella_pine(L, x, 25, h)
    return L


# The Alps across the lake from the old town, one long white chain on the horizon: jagged teeth at the
# left, a sharp peak, the broad massif with the snowfield on its top right of the churches, the highest
# snow dome farther right.
ZURICH_ALPS = [(0, 11), (30, 9), (40, 10), (52, 8), (62, 9.5), (74, 8), (86, 9.5), (110, 8.5), (130, 10), (160, 9),
               (190, 10.5), (215, 9), (240, 7), (248, 5.5), (256, 7.5), (268, 9), (285, 8), (300, 9), (320, 8.5),
               (345, 9.5), (362, 7), (372, 5), (384, 4.5), (396, 4), (404, 4.5), (412, 6), (420, 8), (440, 6),
               (452, 4), (460, 3.5), (470, 4), (484, 6.5), (495, 5.5), (510, 7), (540, 6), (548, 5), (560, 7.5),
               (585, 9), (610, 8.5), (640, 10)]


def zurich():
    L = new()
    """The Alps in the mid layer, the old town in front of them in the far layer's pale tones (ORDER)."""
    range_wall(L, crest(ZURICH_ALPS, 101, smooth=[(388, 404)]), 10, 104, bottom=21, role="mid", lit_tone="+",
               shade_tone="#")
    for x in range(LW):  # the wooded hills on both shores, in front of the mountains
        t = round(17.5 + 1.3 * math.sin(x / 41 + 2.2) + .5 * math.sin(x / 9.3))
        box(L, "mid", x, t, 1, 21 - t)
    water(L, 21, 0, LW, salt=5)
    for x in range(260, 430, 6):  # the old town on the shore
        top = 15 + int(rnd(x, 102) * 4)
        box(L, "far", x, top, 5, 21 - top)
        box(L, "far", x, top, 5, 1, "+")
        put(L, "window", x + 2, top + 2, "#" if rnd(x, 103) > .5 else "+")
    for tx in (330, 340):  # the church with two towers and domed tops
        box(L, "house", tx - 2, 5, 5, 16)
        dome(L, "house", tx, 4, 2, "+")
        put(L, "house", tx, 1, "+")
        box(L, "door", tx, 7, 1, 2)
        box(L, "door", tx, 11, 1, 2)
    box(L, "house", 326, 15, 19, 6)
    box(L, "house", 300, 5, 3, 16)  # the slim spire of the other church
    taper(L, "house", 301, 1, 4, 1, 3, "+")
    box(L, "house", 372, 19, 9, 2)  # a tram on the shore
    box(L, "window", 373, 19, 7, 1, "+")
    boat(L, 400, 24)
    return L


def tokyo():
    """Mount Fuji's cone far off and clear of the roofs: its flat top, its snow running down in streaks, the low
    blue ranges at its feet; in front, the red-and-white lattice tower at the left and the tall slim broadcast
    tower at the right with its two decks. Fuji and the ranges are in the mid layer, the city in front of them in
    the far layer's pale tones (ORDER)."""
    L = new()
    fx, peak = 318, 3  # Fuji: a flat top, slopes steep near it and easing out below, its left flank lit
    top = {}
    for y in range(peak, 18):
        d = y - peak
        half = 3 + 1.55 * d + .08 * d * d
        for x in range(round(fx - half), round(fx + half) + 1):
            top.setdefault(x, y)
            put(L, "mid-mark", x, y, "+" if x < fx - 2 - d * .6 else "#")
    for x, t in top.items():  # the snow, under the outline, deep near the top and down the gullies
        if t > peak + 6:
            continue
        low = peak + 5 + (2 if rnd(x // 2, 113) > .5 else 0) + (2 if rnd(x // 3, 114) > .65 else 0) - (t - peak) // 2
        for y in range(t + 1, low + 1):
            put(L, "cap-mark", x, y)
    tops = crest([(0, 14), (60, 13), (120, 14), (180, 12.5), (240, 13.5), (270, 14), (360, 14), (400, 12.5),
                  (460, 13.5), (520, 12.5), (580, 14), (640, 13)], 115)
    for x, t in enumerate(tops):  # the low ranges at its feet
        for y in range(t, 18):
            if (x, y) not in L["mid-mark"]:
                put(L, "mid", x, y, "#")
    skyline(L, 0, 290, 16, 11, 112, gap=0, role="far")  # the city in front, low under the mountain
    skyline(L, 290, 352, 17, 15, 116, gap=0, role="far")
    skyline(L, 352, LW, 16, 11, 117, gap=0, role="far")
    towers(L, 214, 252, 13, 8, 118)  # and a cluster of towers on each side
    towers(L, 418, 462, 13, 8, 119)
    cx = 281  # the lattice tower: its antenna in bands, the top deck, the main deck, the legs and the arch
    rows = [(4, 0, "#"), (5, 0, "+"), (6, 0, "#"), (7, 1, "#"), (8, 1, "+"), (9, 1, "+"), (10, 1, "#"), (11, 2, "+"),
            (12, 3, "#"), (13, 3, "#"), (14, 3, "+"), (15, 4, "+"), (16, 5, "#"), (17, 6, "+"), (18, 7, "+"),
            (19, 8, "+")]
    for y, half, tone in rows:
        box(L, "house", cx - half, y, 2 * half + 1, 1, tone)
    for y, half in ((16, 1), (17, 3), (18, 4), (19, 5)):  # the arch between the legs
        for x in range(cx - half, cx + half + 1):
            L["house"].pop((x, y), None)
    for x in (cx - 2, cx, cx + 2):
        put(L, "window", x, 13, "#")
    cx = 388  # the broadcast tower: the antenna, the upper ring, the main deck, the slim shaft widening to its foot
    box(L, "door", cx, 1, 1, 5, "+")
    box(L, "door", cx - 1, 6, 3, 1)
    box(L, "door", cx, 7, 1, 2, "+")
    box(L, "door", cx - 2, 9, 5, 2)
    for y in range(11, 20):
        half = 1 if y < 16 else 2
        box(L, "door", cx - half, y, 2 * half + 1, 1, "+")
    for x in (cx - 1, cx + 1):
        put(L, "window", x, 9, "#")
        put(L, "window", x, 10, "#")
    put(L, "window", cx, 6, "#")
    return L


def shell(L, tx, ty, base, w):
    """One of the opera house's shells, its point at (tx, ty) facing right: the back a round curve down to the
    left, edged in shade where it meets the sky, the mouth's edge falling steeply under the point, in shade."""
    for y in range(ty, base):
        t = (y - ty) / max(1, base - 1 - ty)
        left, right = tx - round(w * (1 - (1 - t) ** 2.2)), tx - round(w * .2 * t * t)
        for x in range(left, right + 1):
            shade = x == left or x >= right - (1 if t > .25 else 0)
            put(L, "door" if shade else "house", x, y, "+" if shade else "#")


def sydney():
    """The harbour from the east: the city's towers behind, the slim tower with its gold turret the tallest;
    the opera house's white shells in front of them in two rows rising to the right, on their podium; at the
    right the arch bridge: its two chords and the truss between them, the deck hung from the arch, a granite
    pylon at each end."""
    L = new()
    towers(L, 200, 282, 10, 4, 121, bottom=17)  # the city's towers, close together, lower behind the shells
    skyline(L, 276, 336, 14, 12, 125, windows=False, role="far", bottom=17)
    skyline(L, 0, 200, 14, 10, 122, gap=0, role="far", bottom=17)
    skyline(L, 336, LW, 14, 10, 123, gap=0, role="far", bottom=17)
    skyline(L, 200, 276, 14, 9, 124, role="mid", bottom=17)
    water(L, 17, salt=6)
    cx = 252  # the slim tower: its spire, the gold turret, the shaft
    box(L, "door", cx, 1, 1, 3)
    box(L, "gold", cx - 2, 4, 5, 3)
    box(L, "gold", cx - 2, 5, 5, 1, "+")
    box(L, "door", cx - 1, 7, 3, 1)
    box(L, "door", cx, 8, 1, 9, "+")
    for args in ((310, 3, 15, 11), (302, 6, 15, 9), (295, 9, 15, 7), (316, 6, 15, 8), (309, 8, 15, 7),
                 (302, 10, 15, 5), (287, 12, 15, 4)):
        shell(L, *args)
    box(L, "door", 280, 15, 40, 1, "+")  # the podium
    box(L, "door", 276, 16, 48, 1, "+")
    t1, t2, crown, top, deck = 340, 408, 3, 5, 12  # the bridge
    mid = (t1 + t2) / 2
    for x in range(t1 + 3, t2 - 2):
        m = (x - mid) / ((t2 - t1 - 6) / 2)
        hi, lo = round(crown + (deck - 1 - crown) * m * m), round(top + (16 - top) * m * m)
        put(L, "door", x, hi)
        put(L, "door", x, lo)
        for y in range(hi + 1, lo):
            if (x + y) % 3 == 0 or x % 6 == 0:
                put(L, "door", x, y, "+")
        if lo < deck and x % 3 == 0:
            for y in range(lo + 1, deck):
                put(L, "door", x, y, "+")
    box(L, "door", 330, deck, 92, 1)
    for px in (t1 - 2, t2 - 2):  # the pylons
        box(L, "house", px, 7, 5, 10)
        box(L, "door", px + 4, 7, 1, 10, "+")
        box(L, "house", px + 1, 6, 3, 1)
        box(L, "door", px + 1, 9, 3, 1)
    return L


def brisbane():
    """The river from the east: the steel bridge in front, its top chord high over its two piers and low over
    the middle of the span, the deck through its trusses; the city's towers behind it at the right; palms."""
    L = new()
    towers(L, 352, 440, 10, 4, 131, bottom=18)  # the city's towers, close together, lower blocks on to both sides
    skyline(L, 360, 430, 14, 9, 134, role="mid", bottom=18)
    skyline(L, 440, LW, 16, 11, 132, bottom=18)
    skyline(L, 0, 352, 16, 12, 133, bottom=18)
    water(L, 18, salt=7)
    deck, piers = 13, (288, 336)  # the steel bridge: its top chord high over two piers and low between them
    top, low = {}, {}
    for x in range(258, 367):
        d = min(abs(x - piers[0]), abs(x - piers[1]))
        inside = piers[0] < x < piers[1]
        top[x] = min(deck - 1, 3 + round(d * (.3 if inside else .38)))
        low[x] = max(deck, 17 - round(d * .4))
        put(L, "door", x, top[x])
        put(L, "door", x, deck)
        put(L, "door", x, low[x])
    mid = sum(piers) / 2
    for x in range(258, 363, 4):  # the trusses: a post at each panel, its diagonal leaning down toward each span's middle
        line(L, "door", x, top[x], x, low[x])
        if x < piers[0] or piers[0] <= x < mid:
            line(L, "door", x, top[x], x + 4, low[x + 4], "+")
        else:
            line(L, "door", x, low[x], x + 4, top[x + 4], "+")
    for px in piers:
        box(L, "door", px - 1, 17, 3, LH - 17)
    for x, h in ((250, 12), (420, 14), (452, 12)):
        palm(L, x, 18, h)
    return L


# The black tower of bundled tubes from the south-east: its two antennas, the two tubes that rise to the top,
# the five that stop below them, all nine at the foot, each setback's sunny edge lit. d its dark, s the light.
TUBES = """
.d..d.......
.d..d.......
.d..d.......
dddddds.....
dddddds.....
dddddddds...
dddddddds...
dddddddds...
dddddddddds
dddddddddds
dddddddddds
dddddddddds
dddddddddds
dddddddddds
dddddddddds
dddddddddds
dddddddddds
"""
# The black tower that tapers, from its two masts down: each face crossed by its braces, one X over the top
# floors and a wider one below. d its dark, s a brace.
BRACED = """
.....d.d.....
.....d.d.....
.....d.d.....
.....d.d.....
....sddds....
....dsdsd....
....ddsdd....
....dsdsd....
...ssdddss...
...dsdddsd...
...ddsdsdd...
...dddsddd...
...ddsdsdd...
...dsdddsd...
..dsdddddsd..
..ddddddddd..
"""


def chicago():
    """The skyline from the lake shore's south end: a wall of towers down to the lake; at the left the black tower
    of bundled tubes stepping in to its top and its two antennas, the silver tower stepping in to its spire, the
    white slab in stripes, at the right the black tower that tapers, its crossed braces and two masts."""
    L = new()
    shore = 20
    towers(L, 200, 440, 11, 7, 141, bottom=shore)  # the dense wall: far towers, nearer and darker ones in front
    skyline(L, 0, 200, 15, 10, 142, gap=0, role="far", bottom=shore)
    skyline(L, 440, LW, 15, 10, 143, gap=0, role="far", bottom=shore)
    towers(L, 210, 430, 14, 10, 144, role="mid", bottom=shore)
    water(L, shore, salt=8)
    tones = {"d": ("door", "#"), "s": ("door", "+")}
    sprite(L, TUBES, 294, 1, tones)
    box(L, "door", 294, 18, 10, shore - 18)
    box(L, "door", 304, 18, 1, shore - 18, "+")
    for wy in range(11, shore, 2):
        for wx in range(295, 304, 2):
            if rnd(wx * 5 + wy, 145) > .7:
                put(L, "window", wx, wy, "+")
    cx = 340  # the silver tower: its spire, three setbacks, its shaded side
    box(L, "door", cx, 2, 1, 4, "+")
    for top, half in ((6, 1), (8, 2), (11, 3)):
        box(L, "house", cx - half, top, 2 * half, shore - top)
        box(L, "door", cx + half, top, 1, shore - top, "+")
    for wy in range(7, shore, 2):
        put(L, "window", cx - 1, wy, "#" if rnd(wy, 146) > .5 else "+")
    cx = 364  # the white slab, its stripes
    box(L, "house", cx - 3, 5, 6, shore - 5)
    for x in (cx - 2, cx, cx + 2):
        box(L, "door", x, 6, 1, shore - 6, "+")
    sprite(L, BRACED, 392, 2, tones)
    box(L, "door", 394, 18, 9, shore - 18)
    return L


def boston():
    """Brick row houses at the left; the cable bridge's two white forked towers with their spires, the deck
    passing between the legs, the cables fanned to it; the clock tower with its pointed roof, the slim glass
    slab, the boxy tower with its mast."""
    L = new()
    skyline(L, 330, 430, 15, 8, 151, bottom=18)
    skyline(L, 430, LW, 17, 12, 152, bottom=18)
    x, i = 0, 0
    while x < 280:  # brick row houses wall to wall, their heights uneven, a dark cornice, windows in rows
        w, top = 4 + int(rnd(i, 153) * 3), 11 + int(rnd(i, 154) * 4)
        box(L, "house", x, top, w, LH - top, "+")
        box(L, "door", x, top, w, 1)
        for wy in range(top + 2, 22, 2):
            for wx in range(x + 1, x + w - 1, 2):
                put(L, "window", wx, wy, "#" if rnd(wx * 7 + wy, 155) > .5 else "+")
        x, i = x + w, i + 1
    water(L, 18, 280, LW, salt=9)
    deck = 13
    for tx in (290, 318):  # the cable bridge: two white forked towers, a few cables fanned to the deck
        line(L, "house", tx - 1, 9, tx - 4, 17)
        line(L, "house", tx + 1, 9, tx + 4, 17)
        line(L, "door", tx + 2, 10, tx + 5, 17, "+")
        box(L, "house", tx - 1, 3, 2, 6)
        box(L, "door", tx + 1, 3, 1, 6, "+")
        put(L, "house", tx, 2)
        put(L, "house", tx, 1)
        for k in (4, 6, 8):
            line(L, "door", tx, k, tx - 15 + k, deck - 1, "+")
            line(L, "door", tx, k, tx + 15 - k, deck - 1, "+")
    box(L, "house", 266, deck, 76, 1)
    box(L, "door", 266, deck + 1, 76, 1, "+")
    box(L, "door", 372, 2, 7, 16, "+")  # the slim glass slab, its notch, the clock tower, the boxy tower with the mast
    box(L, "door", 377, 2, 1, 16)
    box(L, "house", 350, 9, 5, 9)
    taper(L, "house", 352, 4, 8, 1, 5, "+")
    box(L, "window", 351, 10, 3, 2)
    box(L, "door", 398, 5, 8, 13)
    box(L, "door", 399, 4, 6, 1)
    box(L, "door", 401, 1, 1, 3)
    return L


# The Front Range as Denver sees it from the east, south at the left: low ridges, the broad lone massif far
# off at the left, the highest massif behind the domed capitol, the divide running on behind downtown, and at
# the right the pointed peak beside the flat-topped one. One wall from edge to edge, never single peaks.
DENVER_RANGE = [(0, 11), (40, 10.5), (80, 11), (112, 9.5), (134, 8), (150, 6.5), (160, 5.5), (168, 5), (176, 5.5),
                (190, 7), (206, 9), (228, 10), (244, 9), (254, 7), (262, 5), (267, 4.5), (271, 6), (276, 4), (283, 2),
                (287, 2.5), (294, 4), (302, 4.5), (312, 6.5), (326, 7.5), (342, 8), (352, 6.5), (358, 7.5), (368, 9),
                (378, 7.5), (384, 6.5), (388, 7.5), (392, 6), (397, 4), (400, 5), (403, 3), (411, 3), (415, 5), (419, 7),
                (428, 8.5), (446, 8), (462, 7.5), (480, 8.5), (510, 9.5), (560, 10), (600, 10.5), (640, 11)]


def denver():
    """The range in the mid layer (its lit faces the lighter tone), the city in front of it in the far
    layer's pale tones (ORDER)."""
    L = new()
    tops = crest(DENVER_RANGE, 161, smooth=[(403, 411)])
    range_wall(L, tops, 9, 162, role="mid", lit_tone="+", shade_tone="#")
    for x in range(LW):  # the foothills in front, in shade, rolling
        t = round(15 + 1.1 * math.sin(x / 23 + .7) + .7 * math.sin(x / 9.1 + 2.0))
        box(L, "mid", x, t, 1, LH - t)
    skyline(L, 0, 284, 21, 17, 163, role="far")  # the low city spread out on the plain
    skyline(L, 384, LW, 21, 17, 164, role="far")
    # downtown: the towers behind, then the three tallest, the old clock tower in front
    for x, top, w in ((313, 12, 5), (329, 9, 4), (341, 8, 5), (355, 10, 4), (360, 7, 6), (367, 11, 6), (374, 13, 6)):
        box(L, "far", x, top, w, LH - top)
        box(L, "far", x + w - 1, top, 1, LH - top, "+")
    box(L, "door", 318, 10, 10, 16)  # the tower whose top curves over like an old till
    for y in range(5, 10):
        half = round(5 * math.sqrt(max(0.0, 1 - ((10 - y) / 5.4) ** 2)))
        box(L, "door", 323 - half, y, 2 * half, 1)
    box(L, "door", 316, 18, 2, 8)
    for wy in range(8, 25, 2):
        for wx in range(319, 327, 2):
            if wy >= 10 or 320 <= wx <= 325:
                put(L, "window", wx, wy, "#" if rnd(wx * 3 + wy, 166) > .62 else "+")
    box(L, "house", 333, 4, 9, 22)  # the tallest: a plain slab, its corners notched
    for y in (4, 5):
        L["house"].pop((333, y), None)
        L["house"].pop((341, y), None)
    for wy in range(7, 25, 2):
        for wx in range(334, 341, 2):
            put(L, "window", wx, wy, "#" if rnd(wx * 5 + wy, 167) > .6 else "+")
    for x in range(346, 354):  # the glass tower with the slanted top
        top = 7 - (x - 346) * 3 // 8
        box(L, "far-mark", x, top, 1, LH - top, "+" if x % 2 else "#")
    box(L, "house", 371, 12, 3, 13)  # the slim clock tower and its point
    taper(L, "house", 372, 9, 11, 1, 3)
    put(L, "door", 372, 13)
    # the capitol: wings, the steps and portico, the drum with its columns, the gold dome and its lantern
    box(L, "house", 280, 21, 27, 5)
    box(L, "house", 288, 19, 11, 2)
    for x in range(281, 306, 2):
        put(L, "door", x, 22)
    box(L, "house", 287, 15, 13, 4)
    for x in range(288, 299, 2):
        box(L, "door", x, 16, 1, 2)
    for y in range(9, 15):
        half = round(5.6 * math.sqrt(max(0.0, 1 - ((15 - y) / 6.4) ** 2)))
        box(L, "gold", 293 - half, y, 2 * half + 1, 1)
        for x in (293 - half // 2 - 1, 293 + half // 2 + 1):
            if half > 2:
                put(L, "gold", x, y, "+")
    box(L, "gold", 292, 6, 3, 3)
    put(L, "gold", 293, 5)
    put(L, "gold", 293, 7, "+")
    ground(L, 25)
    canopy(L, 0, 280, 21, 168)  # the park's trees, the city's towers and dome above them
    canopy(L, 306, LW, 21, 169)
    return L


def singapore():
    """The bay from the east: the garden's tree-like towers at the left, the walkway between two of them; the
    three towers with the long pale deck across their tops, its far end reaching out past the last tower; the
    wheel at the right; the city's towers behind."""
    L = new()
    skyline(L, 380, LW, 18, 8, 171)
    skyline(L, 0, 270, 20, 12, 172)
    water(L, 22, salt=10)
    for tx in (332, 346, 360):  # three towers, each two slabs leaning together, and the deck across their tops
        box(L, "door", tx, 7, 6, 16, "+")
        box(L, "house", tx, 7, 1, 16)
        for wy in range(9, 22, 2):
            put(L, "window", tx + 3, wy, "+")
    box(L, "house", 329, 4, 53, 1)  # the deck, pale, its shaded underside
    box(L, "house", 328, 5, 55, 1)
    box(L, "door", 330, 6, 51, 1)
    ring(L, "door", 404, 12, 9)  # the wheel
    for a in range(0, 360, 45):
        line(L, "door", 404, 12, round(404 + 9 * math.cos(math.radians(a))), round(12 + 9 * math.sin(math.radians(a))), "+")
    line(L, "door", 404, 12, 398, 22)
    line(L, "door", 404, 12, 410, 22)
    for sx, top in ((280, 11), (290, 8), (300, 10), (310, 7), (320, 12)):  # the tree-like towers: a slim trunk, a
        box(L, "tree", sx, top + 3, 1, 22 - top)                           # crown flaring out like a funnel
        box(L, "tree", sx - 1, top + 2, 3, 1)
        box(L, "tree", sx - 2, top + 1, 5, 1)
        box(L, "tree", sx - 3, top, 7, 1, "+")
    box(L, "door", 290, 14, 21, 1, "+")  # the walkway
    return L


# id: (name, draw, latitude, longitude, km, snow)
CITIES = {
    "san-francisco": ("San Francisco", san_francisco, 37.65, -122.25, 70, False),
    "seattle": ("Seattle", seattle, 47.61, -122.33, 40, True),
    "washington-dc": ("Washington DC", washington, 38.9, -77.04, 35, True),
    "new-york": ("New York", new_york, 40.71, -74.0, 45, True),
    "los-angeles": ("Los Angeles", los_angeles, 34.05, -118.24, 70, False),
    "paris": ("Paris", paris, 48.86, 2.35, 30, True),
    "london": ("London", london, 51.51, -0.13, 35, True),
    "rome": ("Rome", rome, 41.9, 12.5, 25, False),
    "zurich": ("Zurich", zurich, 47.37, 8.54, 12, True),
    "tokyo": ("Tokyo", tokyo, 35.68, 139.75, 60, True),
    "sydney": ("Sydney", sydney, -33.87, 151.21, 45, False),
    "brisbane": ("Brisbane", brisbane, -27.47, 153.03, 35, False),
    "chicago": ("Chicago", chicago, 41.88, -87.63, 40, True),
    "boston": ("Boston", boston, 42.36, -71.06, 30, True),
    "denver": ("Denver", denver, 39.74, -104.99, 30, True),
    "singapore": ("Singapore", singapore, 1.35, 103.82, 30, False),
}


# A city with mountains behind it draws them in the mid layer, darker than the far layer's pale tones,
# which then take the city in front of them: its layers back to front, the snow over the mountains. Los
# Angeles draws its hills in the near layer (green, as its hills are in the rainy months) at the very back,
# the sign's letters on them in the snow's white.
ORDER = {c: with_marks(("mid", "cap", "far", "sea", "house", "gold", "door", "window", "near", "tree"))
         for c in ("denver", "zurich", "tokyo", "seattle")}
ORDER["los-angeles"] = with_marks(("near", "cap", "mid", "far", "sea", "house", "gold", "door", "window", "tree"))


def layers(cid: str) -> tuple[dict[str, Cells], tuple[str, ...]]:
    """A city's drawn layers and its roles back to front (the empty left out)."""
    drawn = CITIES[cid][1]()
    order = ORDER.get(cid, ROLES)
    assert set(order) == set(ROLES), cid
    return drawn, tuple(r for r in order if drawn[r])


def city_svg(cid: str) -> str:
    name, _fn, lat, lon, km, snow = CITIES[cid]
    drawn, roles = layers(cid)
    sheet = {r: (drawn[r], f"0 0 {LW} {LH}") for r in roles}
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" data-look="city" data-group="Cities" data-at="{lat},{lon}" '
             f'data-km="{km}" data-snow="{"yes" if snow else "no"}">', f"<title>{name}</title>",
             f"<!-- {name}: a skyline drawn by scripts/sky_cities.py. The app loads this file only while it is the "
             "scenery shown. -->"]
    lines += S.symbols(sheet, roles)
    lines.append("</svg>")
    return "\n".join(lines) + "\n"
