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
same mirrored: a range, low buildings, trees, water.

Mountains close behind a city are one continuous range (crest, range_wall),
never single peaks: its crest through a few named points, the faces that
rise to the right lit, the rest in shade, snow under the crest. ORDER draws
that range in the mid layer and the city in front of it in the far layer's
pale tones, so the range stands out against a pale sky.
"""
from __future__ import annotations

import math

import sky_sprites as S
from sky_sprites import LH, LW, Cells, rnd

# Back to front. The windows lie over the landmarks (house, gold, door), so a window drawn on one shows; a
# landmark drawn over a window takes it away (put), as a building in front hides one behind it.
ROLES = ("far", "cap", "sea", "mid", "house", "gold", "door", "window", "near", "tree")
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


def skyline(L, x0, x1, low, high, salt, gap=1, roof=1, windows=True, role="mid"):
    """Blocks from row `high` (tallest) to `low` (lowest) tops, a lighter roof
    edge `roof` rows deep, windows in rows that light at night."""
    x, i = x0, 0
    while x < x1:
        w = 5 + int(rnd(i, salt) * 9)
        top = high + int(rnd(i, salt + 1) * (low - high))
        for c in range(x, min(x1, x + w)):
            for y in range(top, LH):
                put(L, role, c, y, "+" if y < top + roof else "#")
        if windows:
            for wy in range(top + roof + 1, 27, 3):
                for wx in range(x + 1, min(x1, x + w) - 1, 2):
                    r = rnd(wx * 31 + wy, salt + 2)
                    if r > .3:
                        put(L, "window", wx, wy, "#" if r > .64 else "+")
        x += w + (gap if rnd(i, salt + 3) > .5 else 0)
        i += 1


def hills(L, role, base, amp, period, phase, x0=0, x1=LW, rim=0):
    tops = [LH] * LW
    for x in range(x0, x1):
        tops[x] = round(base + amp * math.sin(x / period + phase) + amp * .4 * math.sin(x / (period / 2.7) + 1))
    S.land(tops, rim, L[role])


def peaks(L, spec, snow_from, salt):
    """Far mountains with snow on what is above row snow_from."""
    tops = [LH] * LW
    for x in range(LW):
        t = float(LH)
        for px, py, s in spec:
            t = min(t, py + abs(x - px) * s)
        t += 1 if rnd(x, salt) > .8 else 0
        tops[x] = max(2, round(t))
    S.land(tops, 0, L["far"], 30)
    for x, t in enumerate(tops):
        for y in range(t, min(snow_from + (1 if rnd(x, salt + 1) > .5 else 0), t + 4)):
            put(L, "cap", x, y)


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


def round_tree(L, x, base, h=5):
    box(L, "tree", x - 2, base - h, 5, h - 2)
    box(L, "tree", x - 1, base - h - 1, 3, 1)
    box(L, "tree", x, base - 2, 1, 2, "+")


def umbrella_pine(L, x, base, h):
    for y in range(base - h, base):
        put(L, "tree", x, y, "+")
    box(L, "tree", x - 4, base - h - 2, 9, 2)
    box(L, "tree", x - 3, base - h - 3, 7, 1)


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


def seattle():
    L = new()
    peaks(L, [(372, 2, .5)], 10, 21)  # the volcano far behind, white on top
    skyline(L, 318, 345, 21, 11, 31)
    skyline(L, 400, LW, 22, 12, 32)
    skyline(L, 0, 268, 24, 18, 33)
    water(L, 24, 0, 300, salt=2)
    ground(L, 25, 300, LW)
    box(L, "house", 298, 1, 1, 4)  # the needle: its spire, the wide saucer, the slim waist, the legs spread
    box(L, "house", 290, 5, 17, 2)
    box(L, "door", 291, 7, 15, 1)
    taper(L, "house", 298, 8, 15, 5, 1)
    taper(L, "house", 298, 16, 25, 1, 9)
    for y in range(17, 25, 2):
        L["house"].pop((298, y), None)
    boat(L, 272, 27)
    return L


def washington():
    L = new()
    skyline(L, 0, LW, 22, 17, 41, windows=False)
    ground(L, 25)
    taper(L, "house", 297, 1, 2, 1, 3)  # the obelisk
    box(L, "house", 296, 3, 3, 23)
    box(L, "house", 322, 20, 56, 6)  # the domed building: wings, a colonnade, the drum, the dome, a lantern
    box(L, "house", 330, 17, 40, 3)
    for x in range(323, 377, 2):
        put(L, "door", x, 22)
    box(L, "house", 340, 12, 20, 5)
    for x in range(341, 359, 2):
        put(L, "door", x, 14)
        put(L, "door", x, 15)
    dome(L, "house", 350, 11, 8)
    box(L, "house", 349, 2, 3, 2)
    put(L, "house", 350, 1)
    for x in (282, 288, 312, 388, 396, 404, 414, 430, 250, 262, 440, 452):
        round_tree(L, x, 26)
    return L


def new_york():
    L = new()
    skyline(L, 0, LW, 20, 9, 51, gap=0)
    water(L, 26, salt=3)
    box(L, "door", 293, 14, 15, 12)  # the stepped tower with its mast
    box(L, "door", 296, 9, 9, 5)
    box(L, "door", 298, 5, 5, 4)
    box(L, "door", 299, 1, 3, 4)
    for wy in range(11, 26, 2):
        for wx in range(294, 307, 2):
            if wy >= 15 or 297 <= wx <= 303:
                put(L, "window", wx, wy, "#" if rnd(wx + wy * 7, 52) > .55 else "+")
    box(L, "house", 323, 11, 9, 15)  # the tower with the crown of arches
    for k in range(4):
        box(L, "house", 324 + k, 10 - 2 * k, 7 - 2 * k, 2)
        put(L, "door", 325 + k, 10 - 2 * k)
        put(L, "door", 329 - k, 10 - 2 * k)
    box(L, "house", 327, 1, 1, 3)
    taper(L, "mid", 396, 4, 25, 3, 11, "+")  # the tall tapered tower and its spire
    box(L, "mid", 396, 1, 1, 3, "+")
    return L


def los_angeles():
    L = new()
    hills(L, "far", 12, 3, 29, .6, 0, LW)  # the hills behind, the white observatory with its domes on them
    box(L, "house", 392, 8, 17, 3)
    dome(L, "house", 400, 7, 3)
    dome(L, "house", 393, 8, 1)
    dome(L, "house", 407, 8, 1)
    box(L, "door", 398, 9, 5, 1)
    skyline(L, 0, 330, 23, 19, 61, windows=False)
    skyline(L, 412, LW, 23, 19, 62, windows=False)
    skyline(L, 336, 410, 18, 8, 63)
    box(L, "door", 354, 4, 9, 22)  # the round tower with its crown, and the tall one with the sail
    box(L, "door", 355, 2, 7, 2)
    taper(L, "house", 378, 3, 6, 1, 7)
    box(L, "house", 375, 7, 7, 19)
    ground(L, 25)
    for x, h in ((284, 18), (292, 21), (300, 16), (318, 19), (420, 20), (430, 17), (250, 19), (460, 21), (500, 18)):
        palm(L, x, 25, h)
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
    taper(L, "mid", 402, 2, 25, 1, 11, "+")  # the glass spike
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
    L = new()
    peaks(L, [(300, 5, .75)], 10, 111)  # the snow-topped volcano far off
    skyline(L, 0, LW, 21, 12, 112, gap=0)
    for y in range(6, 26):  # the red lattice tower with white bands
        spread = 1 if y < 10 else round(1 + (y - 10) * .45)
        tone = "#" if y in (12, 13, 18, 19) else "+"
        for side in (-1, 1):
            put(L, "house", 350 + side * spread, y, tone)
        if y in (12, 18):
            box(L, "house", 350 - spread, y, 2 * spread + 1, 1)
    box(L, "house", 350, 1, 1, 5, "+")
    box(L, "house", 349, 9, 3, 1)
    box(L, "house", 401, 3, 3, 23)  # the tall thin tower with its two rings
    box(L, "house", 399, 11, 7, 2)
    box(L, "house", 400, 6, 5, 2)
    box(L, "house", 402, 1, 1, 2)
    return L


def sydney():
    L = new()
    skyline(L, 330, 430, 16, 7, 121)
    skyline(L, 430, LW, 20, 12, 122)
    water(L, 19, salt=6)
    box(L, "house", 280, 23, 44, 2, "+")  # the white shells on their podium
    for sx, h, w in ((284, 7, 8), (292, 10, 9), (302, 8, 8), (311, 6, 7), (318, 4, 5)):
        for y in range(23 - h, 23):
            t = (y - (23 - h)) / h
            box(L, "house", sx + round(w * (1 - t) * .6), y, max(1, round(w * (.4 + .6 * t))), 1)
    for x in range(338, 424):  # the arch bridge, its deck and its stone towers
        m = (x - 381) / 43
        put(L, "door", x, round(8 + 13 * m * m))
        put(L, "door", x, round(9 + 13 * m * m))
        if x % 4 == 0:
            for y in range(round(10 + 13 * m * m), 18):
                put(L, "door", x, y, "+")
    box(L, "door", 330, 18, 100, 1)
    box(L, "house", 334, 13, 4, 6)
    box(L, "house", 424, 13, 4, 6)
    boat(L, 270, 26)
    return L


def brisbane():
    L = new()
    skyline(L, 340, 440, 12, 3, 131, gap=0)
    skyline(L, 440, LW, 20, 11, 132)
    skyline(L, 0, 270, 21, 15, 133)
    water(L, 21, salt=7)
    deck, piers = 18, (300, 340)  # the steel bridge: its top chord high over two piers and low between them
    chord = {}
    for x in range(272, 369):
        d = min(abs(x - piers[0]), abs(x - piers[1]))
        chord[x] = min(deck - 1, 6 + round(d * .45)) if x < piers[0] or x > piers[1] else min(deck - 1, 6 + round(d * .3))
        put(L, "door", x, chord[x])
        put(L, "door", x, deck)
    for x in range(272, 369, 4):
        line(L, "door", x, chord[x], x + 2, deck - 1, "+")
        line(L, "door", x + 4 if x + 4 in chord else x, chord.get(x + 4, chord[x]), x + 2, deck - 1, "+")
        line(L, "door", x, chord[x], x, deck)
    for px in piers:
        box(L, "door", px - 1, deck, 3, LH - deck)
    for x, h in ((278, 14), (420, 16), (450, 14)):
        palm(L, x, 21, h)
    return L


def chicago():
    L = new()
    skyline(L, 0, LW, 21, 11, 141)
    water(L, 25, salt=8)
    box(L, "door", 299, 12, 13, 14)  # the black tower of stepped tubes and its two masts
    box(L, "door", 301, 7, 9, 5)
    box(L, "door", 303, 4, 5, 3)
    box(L, "door", 303, 1, 1, 3)
    box(L, "door", 307, 1, 1, 3)
    taper(L, "door", 386, 6, 25, 5, 11)  # the tapered black tower with crossed braces and two masts
    for k in range(6, 25, 6):
        line(L, "door", 382, k, 390, k + 5, "+")
        line(L, "door", 390, k, 382, k + 5, "+")
    box(L, "door", 384, 2, 1, 4)
    box(L, "door", 388, 2, 1, 4)
    return L


def boston():
    L = new()
    skyline(L, 330, 430, 18, 8, 151)
    skyline(L, 430, LW, 22, 14, 152)
    x, i = 0, 0
    while x < 280:  # brick row houses wall to wall, their heights uneven, a dark cornice, windows in rows
        w, top = 4 + int(rnd(i, 153) * 3), 17 + int(rnd(i, 154) * 4)
        box(L, "house", x, top, w, LH - top, "+")
        box(L, "door", x, top, w, 1)
        for wy in range(top + 2, 25, 3):
            for wx in range(x + 1, x + w - 1, 2):
                put(L, "window", wx, wy, "#" if rnd(wx * 7 + wy, 155) > .5 else "+")
        x, i = x + w, i + 1
    water(L, 25, salt=9)
    for tx in (290, 318):  # the cable bridge: two white forked towers, a few cables fanned to the deck
        line(L, "house", tx - 3, 20, tx - 1, 9)
        line(L, "house", tx + 3, 20, tx + 1, 9)
        box(L, "house", tx - 1, 3, 3, 7)
        put(L, "house", tx, 2)
        for k in (4, 6, 8):
            line(L, "door", tx, k, tx - 16 + k, 19, "+")
            line(L, "door", tx, k, tx + 16 - k, 19, "+")
    box(L, "house", 268, 20, 72, 1)
    box(L, "mid", 372, 2, 7, 24, "+")  # the slim glass slab, the clock tower, the tower with the mast
    box(L, "house", 350, 9, 5, 16)
    taper(L, "house", 352, 4, 8, 1, 5, "+")
    box(L, "window", 351, 10, 3, 2)
    box(L, "door", 398, 5, 8, 21)
    box(L, "door", 401, 1, 1, 4)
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
        box(L, "far", x, top, 1, LH - top, "+" if x % 2 else "#")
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
    L = new()
    skyline(L, 380, LW, 18, 8, 171)
    skyline(L, 0, 270, 20, 12, 172)
    water(L, 22, salt=10)
    for tx in (332, 346, 360):  # three towers and the long deck across their tops
        box(L, "house", tx, 7, 6, 16)
        for wy in range(9, 22, 2):
            put(L, "window", tx + 2, wy, "+")
    box(L, "house", 328, 5, 50, 2, "+")
    box(L, "house", 378, 5, 5, 1, "+")
    ring(L, "door", 404, 12, 9)  # the wheel
    for a in range(0, 360, 45):
        line(L, "door", 404, 12, round(404 + 9 * math.cos(math.radians(a))), round(12 + 9 * math.sin(math.radians(a))), "+")
    line(L, "door", 404, 12, 398, 22)
    line(L, "door", 404, 12, 410, 22)
    for sx in (284, 296, 306, 316):  # the tree-like towers in the garden
        taper(L, "tree", sx, 10, 21, 7, 1)
        box(L, "tree", sx - 4, 9, 9, 1, "+")
        box(L, "tree", sx, 21, 1, 3, "+")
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


# A city with mountains close behind it draws them in the mid layer, darker than the far layer's pale
# tones, which then take the city in front of them: its layers back to front, the snow over the mountains.
ORDER = {c: ("mid", "cap", "far", "sea", "house", "gold", "door", "window", "near", "tree") for c in ("denver", "zurich")}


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
