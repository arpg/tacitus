#!/usr/bin/env python3
"""The size of a chat turn's prompt by part, and a report over many turns.

The chat bot assembles a turn's prompt in one place
(ea-chat-bot.py handle_message_async) from named parts: the operating file
and the install overlay, each topic guide, each skill, the user's rules,
the indexes, the thread so far, the briefing extract, the tools text, and
the wrapper text the bot writes around them. `measure` takes the prompt and
the parts it carries and gives each part's bytes. Text that no part claims
is the wrapper, so the parts always sum to the prompt; a part the prompt
does not carry verbatim is named in `unplaced` and its bytes count as
wrapper. A memory file the harness loads by itself from the run's working
directory (CLAUDE.md, CLAUDE.local.md: `loaded`) is not in the prompt text
and adds to the total beside it.

A record keeps names and sizes only, never text:

    {"v": 1, "lane": "main", "fresh": true, "total": 52340, "prompt": 27347,
     "parts": {"operating_file": 24993, "guide:scheduling.md": 11794,
               "wrapper": 4393, ...},
     "loaded": ["operating_file"], "unplaced": []}

`total` is the sum of `parts`; `prompt` is the sum of the parts not in
`loaded`, the byte length of the text the turn sends.

The bot puts the record on the turn's dispatch-log row (dispatch_log.py,
`prompt_parts`) and on its work-record turn (item_work.py, meta
`prompt_size`).

CLI:
    prompt_size.py report [--days N] [--top K] [--json]
        per lane (main, scheduling, reply; fresh or resumed; the harness
        that answered): the turns, the median and 90th percentile total
        bytes, and the parts that weigh most
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

VERSION = 1
WRAPPER = "wrapper"
# The memory files a run loads from its working directory, by part name.
LOADED_NAMES = {"CLAUDE.md": "operating_file", "CLAUDE.local.md": "install_overlay"}


def _nbytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _free_at(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return all(end <= a or start >= b for a, b in spans)


def _place(text: str, needle: str, cursor: int, spans: list[tuple[int, int]]) -> int:
    """Where `needle` occurs in `text` without overlapping a claimed span:
    the first such place at or after `cursor`, else the first before it.
    -1 when there is none."""
    i = text.find(needle, cursor)
    while i >= 0:
        if _free_at(spans, i, i + len(needle)):
            return i
        i = text.find(needle, i + 1)
    i = text.find(needle)
    while 0 <= i < cursor:
        if _free_at(spans, i, i + len(needle)):
            return i
        i = text.find(needle, i + 1)
    return -1


def measure(prompt: str, parts, *, loaded: dict | None = None, **facts) -> dict:
    """The size record of one prompt. `parts` is [(name, text), ...] in the
    order the prompt carries them; a name may repeat (its sizes add). Each
    text is found in the prompt with its surrounding whitespace trimmed, so
    a separator the assembly trims or adds is wrapper. `loaded` maps a part
    name to the bytes of a file the harness loads beside the prompt.
    `facts` (lane, fresh, ...) ride on the record as given."""
    text = prompt or ""
    sizes: dict[str, int] = {}
    spans: list[tuple[int, int]] = []
    unplaced: list[str] = []
    cursor = 0
    for name, part in parts or ():
        needle = (part or "").strip() if isinstance(part, str) else ""
        if not needle:
            continue
        i = _place(text, needle, cursor, spans)
        if i < 0:
            unplaced.append(str(name))
            continue
        spans.append((i, i + len(needle)))
        cursor = i + len(needle)
        sizes[str(name)] = sizes.get(str(name), 0) + _nbytes(needle)
    prompt_bytes = _nbytes(text)
    sizes[WRAPPER] = sizes.get(WRAPPER, 0) + prompt_bytes - sum(sizes.values())
    loaded_names = []
    for name, n in (loaded or {}).items():
        if isinstance(n, int) and n > 0:
            sizes[str(name)] = sizes.get(str(name), 0) + n
            loaded_names.append(str(name))
    return {"v": VERSION, **facts, "total": sum(sizes.values()), "prompt": prompt_bytes,
            "parts": dict(sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0]))),
            "loaded": sorted(loaded_names), "unplaced": unplaced}


def loaded_sizes(names, base) -> dict[str, int]:
    """The bytes of each memory file a run in `base` loads by itself
    (`names`, as claude_cli.discovered_memory gives them), by part name. A
    file that cannot be read counts 0. Reads sizes only."""
    out: dict[str, int] = {}
    for n in names or ():
        try:
            out[LOADED_NAMES.get(n, n)] = os.stat(Path(base) / n).st_size
        except (OSError, TypeError, ValueError):
            continue
    return out


def summary(rec: dict, top: int = 4) -> str:
    """One log line: the total, the prompt, and the heaviest parts."""
    if not isinstance(rec, dict):
        return ""
    parts = rec.get("parts") or {}
    heavy = sorted(parts.items(), key=lambda kv: -kv[1])[:top]
    lane = f"{rec.get('lane') or '?'}/{'fresh' if rec.get('fresh') else 'resumed'}"
    line = (f"{lane} {rec.get('total', 0)} bytes (prompt {rec.get('prompt', 0)}): "
            + ", ".join(f"{k} {v}" for k, v in heavy))
    if rec.get("unplaced"):
        line += f"; not found in the prompt: {', '.join(rec['unplaced'])}"
    return line


# ── the report ─────────────────────────────────────────────────────────

def _percentile(values: list[int], q: float) -> int:
    """The q-th percentile (0..100) by the nearest-rank method; 0 for none."""
    vals = sorted(values)
    if not vals:
        return 0
    k = min(max(1, math.ceil(len(vals) * q / 100)), len(vals))
    return int(vals[k - 1])


def group_of(rec: dict) -> str:
    """A record's report group: its lane, fresh or resumed, and the
    harness that answered when the record names one."""
    g = f"{rec.get('lane') or '?'}/{'fresh' if rec.get('fresh') else 'resumed'}"
    harness = rec.get("harness") or ""
    return f"{g} ({harness})" if harness else g


def report(records, top: int = 6) -> list[dict]:
    """Per group: the turns, the median and 90th percentile total bytes,
    and the `top` parts by bytes over the group's turns (each with its
    median per turn that carries it, and its share of the group's bytes)."""
    groups: dict[str, list[dict]] = {}
    for rec in records or ():
        if isinstance(rec, dict) and isinstance(rec.get("parts"), dict):
            groups.setdefault(group_of(rec), []).append(rec)
    out = []
    for g, recs in groups.items():
        totals = [int(r.get("total") or 0) for r in recs]
        by_part: dict[str, list[int]] = {}
        for r in recs:
            for name, n in r["parts"].items():
                by_part.setdefault(name, []).append(int(n))
        whole = sum(totals) or 1
        heavy = sorted(by_part.items(), key=lambda kv: -sum(kv[1]))[:top]
        out.append({"group": g, "turns": len(recs), "median": _percentile(totals, 50),
                    "p90": _percentile(totals, 90),
                    "top": [{"part": name, "median": _percentile(ns, 50), "turns": len(ns),
                             "share": round(sum(ns) / whole, 3)} for name, ns in heavy]})
    return sorted(out, key=lambda r: -r["turns"])


def format_report(rows: list[dict], days: int) -> str:
    if not rows:
        return f"No turn in the last {days} days has a prompt size record."
    lines = [f"Prompt bytes per turn, last {days} days (median and 90th percentile of the total):"]
    for r in rows:
        lines.append(f"\n{r['group']}: {r['turns']} turns, median {r['median']}, p90 {r['p90']}")
        for p in r["top"]:
            lines.append(f"  {p['part']:<32} median {p['median']:>7}  in {p['turns']:>4} turns  "
                         f"{p['share'] * 100:5.1f}% of the bytes")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Prompt bytes per chat turn, by lane and part.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report", help="per lane: median and p90 total, the heaviest parts")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--top", type=int, default=6)
    rp.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        import dispatch_log
    except ModuleNotFoundError:  # imported as preprocessor.prompt_size
        from preprocessor import dispatch_log
    rows = report(dispatch_log.prompt_records(days=a.days), top=a.top)
    print(json.dumps(rows, indent=2) if a.json else format_report(rows, a.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
