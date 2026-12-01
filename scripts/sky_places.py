#!/usr/bin/env python3
"""Builds the table Home's sky matches its scenery from, offline:
preprocessor/sky_places.bin (docs/webchat.md, The sky; sky.scenery_for).

Three layers, from open data, kept small (the standard library reads them):

- the large cities: latitude, longitude and population of every populated
  place with at least MIN_POP people, from Natural Earth's populated places
  (public domain); no names;
- the land: a bit for each LAND_STEP-degree cell whose centre is on land,
  from Natural Earth's land polygons at 1:50m (public domain);
- the dry climates: for each DRY_STEP-degree cell, 1 for a desert (Koppen-
  Geiger BWh, BWk), 2 for a steppe (BSh, BSk), else 0, from Beck et al.
  2018, Present and future Koppen-Geiger climate classification maps at
  1-km resolution, Scientific Data 5, 180214 (CC BY 4.0; the 0.5 degree
  present-day map).

The sources are not in the repository; fetch them into an empty folder:

    https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_populated_places_simple.geojson
    https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_land.geojson
    https://figshare.com/articles/dataset/6396959 (Beck_KG_V1.zip: Beck_KG_V1_present_0p5.tif)

then:

    python3 scripts/sky_places.py <that folder>

The file (little-endian): b"SKYP", a version byte, then three blocks, each
a u32 length and zlib data: the cities (u16 count, then lat and lon in
hundredths of a degree as i16 and the population in thousands as u16, each
city), the land bits (LAND_COLS by LAND_ROWS, row by row from 90 N and 180
W, the high bit first) and the dry classes (DRY_COLS by DRY_ROWS bytes,
the same order).
"""
from __future__ import annotations

import json
import math
import struct
import sys
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "preprocessor" / "sky_places.bin"
MIN_POP = 250_000
LAND_STEP, DRY_STEP = 0.25, 0.5
LAND_COLS, LAND_ROWS = int(360 / LAND_STEP), int(180 / LAND_STEP)
DRY_COLS, DRY_ROWS = int(360 / DRY_STEP), int(180 / DRY_STEP)
DESERT, STEPPE = (4, 5), (6, 7)  # Beck et al.'s legend: BWh, BWk; BSh, BSk


def cities(path: Path) -> list[tuple[int, int, int]]:
    out = []
    for f in json.loads(path.read_text(encoding="utf-8"))["features"]:
        p = f["properties"]
        pop = max(int(p.get("pop_max") or 0), int(p.get("pop_min") or 0))
        if pop >= MIN_POP:
            lon, lat = f["geometry"]["coordinates"][:2]
            out.append((round(lat * 100), round(lon * 100), min(65535, round(pop / 1000))))
    return sorted(set(out))


def rings(geom: dict):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    for poly in polys:
        yield poly  # the outer ring and its holes: filled even-odd together


def land(path: Path) -> bytearray:
    """The land cells by their centres: each polygon filled even-odd along
    each row of cell centres."""
    bits = bytearray(LAND_COLS * LAND_ROWS // 8)
    for f in json.loads(path.read_text(encoding="utf-8"))["features"]:
        for poly in rings(f["geometry"]):
            rows: dict[int, list[float]] = {}
            for ring in poly:
                for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
                    if y1 == y2:
                        continue
                    lo, hi = min(y1, y2), max(y1, y2)
                    r0 = max(0, math.ceil((90 - hi) / LAND_STEP - .5))
                    r1 = min(LAND_ROWS - 1, math.floor((90 - lo) / LAND_STEP - .5))
                    for r in range(r0, r1 + 1):
                        y = 90 - (r + .5) * LAND_STEP
                        if lo <= y < hi:
                            rows.setdefault(r, []).append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            for r, xs in rows.items():
                xs.sort()
                for a, b in zip(xs[::2], xs[1::2]):
                    c0 = max(0, math.ceil((a + 180) / LAND_STEP - .5))
                    c1 = min(LAND_COLS - 1, math.floor((b + 180) / LAND_STEP - .5))
                    for c in range(c0, c1 + 1):
                        i = r * LAND_COLS + c
                        bits[i >> 3] |= 0x80 >> (i & 7)
    return bits


def packbits(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        n = data[i] if data[i] < 128 else data[i] - 256
        i += 1
        if n >= 0:
            out += data[i:i + n + 1]
            i += n + 1
        elif n != -128:
            out += bytes([data[i]]) * (1 - n)
            i += 1
    return bytes(out)


def dry(path: Path) -> bytearray:
    """The 0.5 degree map, an 8-bit tiled TIFF compressed with PackBits:
    each cell 1 for a desert, 2 for a steppe."""
    data = path.read_bytes()
    bo = "<" if data[:2] == b"II" else ">"
    off = struct.unpack(bo + "I", data[4:8])[0]
    tags = {}
    for i in range(struct.unpack(bo + "H", data[off:off + 2])[0]):
        tag, typ, cnt, val = struct.unpack(bo + "HHII", data[off + 2 + 12 * i:off + 14 + 12 * i])
        fmt = {3: "H", 4: "I"}.get(typ)
        if fmt is None:
            continue
        size = struct.calcsize(fmt) * cnt
        raw = data[val:val + size] if size > 4 else data[off + 10 + 12 * i:off + 10 + 12 * i + size]
        tags[tag] = struct.unpack(bo + fmt * cnt, raw)
    w, h, tw, th = tags[256][0], tags[257][0], tags[322][0], tags[323][0]
    assert (w, h, tags[258][0], tags[259][0]) == (DRY_COLS, DRY_ROWS, 8, 32773), "the 0.5 degree map, 8-bit, PackBits"
    grid = bytearray(w * h)
    across = -(-w // tw)
    for t, (o, n) in enumerate(zip(tags[324], tags[325])):
        tile = packbits(data[o:o + n])
        ty, tx = divmod(t, across)
        for y in range(th):
            for x in range(tw):
                gy, gx = ty * th + y, tx * tw + x
                if gy < h and gx < w:
                    v = tile[y * tw + x]
                    grid[gy * w + gx] = 1 if v in DESERT else 2 if v in STEPPE else 0
    return grid


def build(src: Path) -> bytes:
    cs = cities(src / "ne_10m_populated_places_simple.geojson")
    blocks = [struct.pack("<H", len(cs)) + b"".join(struct.pack("<hhH", *c) for c in cs),
              bytes(land(src / "ne_50m_land.geojson")), bytes(dry(src / "Beck_KG_V1_present_0p5.tif"))]
    out = bytearray(b"SKYP\x01")
    for b in blocks:
        z = zlib.compress(b, 9)
        out += struct.pack("<I", len(z)) + z
    return bytes(out)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    data = build(Path(argv[0]))
    OUT.write_bytes(data)
    print(f"wrote {OUT} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
