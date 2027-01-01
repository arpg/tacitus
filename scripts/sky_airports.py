#!/usr/bin/env python3
"""Builds the airports table shipped with Tacitus, offline:
preprocessor/sky_airports.tsv (docs/webchat.md, Weather). sky.airports reads
it to place the destination of a flight on the calendar.

One row for each large airport with scheduled flights and a three-letter
code: the code, the latitude and the longitude to two decimals, and the
town it serves, as OurAirports (ourairports.com/data) has them. OurAirports
releases its data to the public domain. Where the source's town is not the
city a flight names ("Frankfurt am Main", "Ferno (VA)"), ALSO adds that
city's name to the row, after a "/" as the source writes two towns.

The source is not in the repository; fetch it into an empty folder:

    https://davidmegginson.github.io/ourairports-data/airports.csv

then:

    python3 scripts/sky_airports.py <that folder>
"""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "preprocessor" / "sky_airports.tsv"
ALSO = {"FRA": "Frankfurt", "MXP": "Milan", "LIN": "Milan", "LYS": "Lyon", "VCE": "Venice", "DEL": "Delhi",
        "BLR": "Bangalore", "FLR": "Florence", "GOA": "Genoa", "NAP": "Naples", "TRN": "Turin", "VRN": "Verona",
        "MRS": "Marseille", "LIL": "Lille", "KRK": "Krakow", "TIA": "Tirana", "ISB": "Islamabad", "LEJ": "Leipzig"}
HEAD = ("# Large airports with scheduled flights: code, latitude, longitude, town.\n"
        "# From OurAirports (ourairports.com/data), public domain. Built by scripts/sky_airports.py.\n")


def rows(path: Path) -> list[str]:
    out = []
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            code = r["iata_code"].strip()
            if r["type"] != "large_airport" or r["scheduled_service"] != "yes" or not re.fullmatch(r"[A-Z]{3}", code):
                continue
            town = "/".join(filter(None, (" ".join(r["municipality"].split()), ALSO.get(code))))
            out.append(f"{code}\t{float(r['latitude_deg']):.2f}\t{float(r['longitude_deg']):.2f}\t{town}")
    return sorted(out)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    got = rows(Path(argv[1]) / "airports.csv")
    OUT.write_text(HEAD + "\n".join(got) + "\n", encoding="utf-8")
    print(f"{OUT.name}: {len(got)} airports, {OUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
