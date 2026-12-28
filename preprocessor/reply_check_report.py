#!/usr/bin/env python3
"""reply_check_report: what the project-room reply check did, and what it cost.

The bot appends one JSONL record per turn the check examined to the
owner-private reply-check.jsonl (reply_check.record, ea-chat-bot.py
_reply_check_log; a `pre-move/` copy beside it is read as well). A bounce
carries its reasons, the patterns that fired, the flagged sentences, the
reads before and after the second pass, whether the pass changed the reply,
how much of the flagged sentences the posted reply kept, and the pass's
time and own cost. A turn that held carries its time and cost only. Older
records are bounces only (no `bounce` field).

What the numbers mean:

  check          a bounce: the reply went back once (or a code read held it)
  catch          the second pass changed the reply and made a read: the
                 first reply would have posted something a read changed
  rewritten      a catch whose flagged sentence the posted reply rewrote or
                 dropped (closest match under reply_check.REWRITTEN_BELOW);
                 newer records only
  no read        the pass changed the reply without any read: a rewrite,
                 not evidence either way
  unchanged      the pass returned the reply as it was
  held in code   a code read settled every flagged claim (reply_verify)

Room turns and the chat's cost come from the turn records where they
exist, else from the bot's log (`--bot-log`, rotated copies included):
each `[mono]`/`[mono-check]` run's `done` line, its room from the post
that follows or the check line, its own cost as the session's running
total minus that session's previous total (a session first seen with no
NEW line has no known cost and is left out of the cost share).

A record names the harness that answered its turn (`harness`; an older
record is Claude's). A Codex turn and its pass report tokens, not
dollars: their cost is a token figure (`turn_units`, `second_pass_units`,
reply_check.token_units). The check's cost share is taken per harness, in
that harness's unit, and the shares are weighed by their turns for the
summary and the weekly line.

    python3 reply_check_report.py [summary] [--since 2026-10-24] [--until ...] [--json]
    python3 reply_check_report.py weeks [--weeks 6] [--json]
    python3 reply_check_report.py backtest [--since ...] [--until ...] [--json]
    python3 reply_check_report.py line [--json]
    (--log PATH and --bot-log PATH read copies instead of the live files)
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

EA_DIR = _owner_trust.ea_dir()
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from log_paths import owner_log as _owner_log, bot_log_path as _bot_log_path  # noqa: E402

try:
    import reply_check as _rc
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import reply_check as _rc

# The bot writes these to the owner-private dir (docs/security-model.md).
LOG = _owner_log("reply-check.jsonl")
BOT_LOG = _bot_log_path()
OUTCOMES = ("catch", "no read", "unchanged", "held in code", "failed")


def _day(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def _ts(r: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(r["ts"]))
    except Exception:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# ── reading ──────────────────────────────────────────────────────────

def load(log: Path, since: datetime | None, until: datetime | None) -> list[dict]:
    """Every record in the window, oldest first: bounces and examined turns.
    A `pre-move/` copy of the log beside it (the lines written before the
    logs moved to the owner-private dir) is read too; a record present in
    both counts once."""
    seen: dict[tuple, dict] = {}
    for path in (log.parent / "pre-move" / log.name, log):
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
                ts = datetime.fromisoformat(r["ts"])
            except Exception:
                continue
            if since and ts < since:
                continue
            if until and ts >= until:
                continue
            seen[(r["ts"], r.get("thread_ts"))] = r
    return [seen[k] for k in sorted(seen)]


def bounces(rows: list[dict]) -> list[dict]:
    """The records of turns that bounced (a record with no `bounce` field
    is an older bounce record)."""
    return [r for r in rows if r.get("bounce", True)]


def _lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    if path.suffix == ".gz":
        with gzip.open(path, "rt", errors="replace") as f:
            return f.read().splitlines()
    return path.read_text(errors="replace").splitlines()


def bot_logs(bot_log: Path) -> list[Path]:
    """The bot log and its rotated copies, oldest first (log.3.gz, log.2.gz,
    log.1.gz, log.1, log)."""
    rotated = []
    for p in bot_log.parent.glob(bot_log.name + ".*"):
        m = re.fullmatch(re.escape(bot_log.name) + r"\.(\d+)(\.gz)?", p.name)
        if m:
            rotated.append((int(m.group(1)), 0 if m.group(2) else 1, p))
    return [p for _, _, p in sorted(rotated, key=lambda t: (-t[0], t[1]))] + [bot_log]


_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3}) ")
_DONE_LINE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3}) INFO \[(mono|mono-check)\] done in ([\d.]+)s"
    r" \| turns=\d+ \| tokens=[^|]* \| cost=\$([\d.]+)")
_SESSION = re.compile(r"Session: (RESUME|NEW) ([0-9a-f]{8})… for thread (\S+)")
_POSTED = re.compile(r"Posted chunk \d+/\d+ to \w+ thread (\S+)")
_CHECKED = re.compile(r"reply check \[[^\]]*\].*second pass on ([0-9a-f]{8})")
_ROOM_MARK = re.compile(r"channel (stream:\d+) is a scoped room|thread (stream:\d+):\S* bound to room "
                        r"session ([0-9a-f]{8})")
_STREAM = re.compile(r"^(stream:\d+)")


def _local(stamp: str, ms: str) -> datetime:
    """A bot-log stamp (the machine's local time, with the daylight-saving
    offset of its own date) in UTC."""
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(
        microsecond=int(ms) * 1000).astimezone().astimezone(timezone.utc)


def bot_log_runs(paths: list[Path], room_streams: set[str] | None = None) -> list[dict]:
    """Each Claude chat run in the bot logs: {"ts" (UTC), "label" (mono |
    mono-check), "secs", "room" (bool), "cost" (its own, or None when
    unknown)}. A run is a room's when the check line follows it or its post
    goes to a room's stream (a scoped-room or room-session line, or
    `room_streams`). Its cost is the session's running total minus the
    session's previous total; a new session's first run costs its total."""
    lines = [ln for p in paths for ln in _lines(p)]
    rooms = set(room_streams or ())
    room_sid: dict[str, str] = {}
    thread_sid: dict[str, str] = {}
    new: set[str] = set()
    runs: list[dict] = []
    check_sid = ""
    for i, line in enumerate(lines):
        m = _ROOM_MARK.search(line)
        if m:
            stream = m.group(1) or m.group(2)
            rooms.add(stream)
            if m.group(3):
                room_sid[stream] = m.group(3)
            continue
        m = _SESSION.search(line)
        if m:
            thread_sid[m.group(3)] = m.group(2)
            if m.group(1) == "NEW":
                new.add(m.group(2))
            continue
        m = _CHECKED.search(line)
        if m:
            check_sid = m.group(1)
            if runs and runs[-1]["label"] == "mono":
                runs[-1].update(sid=check_sid, room=True)
                if runs[-1]["stream"]:
                    room_sid[runs[-1]["stream"]] = check_sid
                    rooms.add(runs[-1]["stream"])
            continue
        m = _DONE_LINE.match(line)
        if not m:
            continue
        thread = ""
        for later in lines[i + 1:i + 40]:
            if _DONE_LINE.match(later):
                break
            p = _POSTED.search(later)
            if p:
                thread = p.group(1)
                break
        s = _STREAM.match(thread)
        stream = s.group(1) if s else ""
        label = m.group(3)
        if label == "mono-check":
            sid = check_sid
        elif stream in rooms and stream in room_sid:
            sid = room_sid[stream]
        else:
            sid = thread_sid.get(thread, "")
        runs.append({"ts": _local(m.group(1), m.group(2)), "label": label, "secs": float(m.group(4)),
                     "total": float(m.group(5)), "sid": sid, "stream": stream,
                     "room": label == "mono-check" or stream in rooms})
    last: dict[str, float] = {}
    for r in runs:
        sid, total = r.pop("sid"), r.pop("total")
        r.pop("stream")
        if sid and sid in last:
            r["cost"] = total - last[sid] if total >= last[sid] - 1e-9 else total
        elif sid and sid in new:
            r["cost"] = total
        else:
            r["cost"] = None
        if sid:
            last[sid] = total
    return runs


def marginal_costs(bot_log: Path) -> list[tuple[datetime, float]]:
    """Second-pass costs by time, for records written while the bot logged
    the session's running total instead of the pass's own cost: a
    mono-check line minus the line before it. Times are UTC; the bot log is
    in local time."""
    prev_cost = None
    out: list[tuple[datetime, float]] = []
    for line in _lines(bot_log):
        m = _DONE_LINE.match(line)
        if not m:
            continue
        cost = float(m.group(5))
        if m.group(3) == "mono-check" and prev_cost is not None:
            out.append((_local(m.group(1), m.group(2)), max(cost - prev_cost, 0.0)))
        prev_cost = cost
    return out


def harness(r: dict) -> str:
    """What answered the turn: the record's `harness`; a record from
    before the field is Claude's (the check ran on no other harness)."""
    return str(r.get("harness") or "claude")


def _pass_cost(r: dict, legacy: list[tuple[datetime, float]]) -> float | None:
    """The pass's own cost in dollars: the record's when it was logged as a
    delta, else the bot-log pass logged within two seconds of the record,
    else unknown. A pass costed in tokens (`second_pass_units`, Codex) has
    no dollar cost."""
    if "second_pass_units" in r or "turn_units" in r:
        return None
    if r.get("cost_is_delta"):
        return float(r.get("second_pass_cost_usd") or 0)
    ts = _ts(r)
    if ts is None:
        return None
    best = None
    for when, cost in legacy:
        gap = abs((when - ts).total_seconds())
        if gap <= 2.0 and (best is None or gap < best[0]):
            best = (gap, cost)
    return best[1] if best else None


def _read_made(r: dict) -> bool:
    if "read_made" in r:
        return bool(r["read_made"])
    return sum(int(v or 0) for v in (r.get("reads_after") or {}).values()) > 0


def outcome(r: dict) -> str:
    """One of OUTCOMES for a bounce record."""
    if r.get("verified_by") == "code":
        return "held in code"
    if not r.get("second_pass_ok"):
        return "failed"
    if r.get("changed") and _read_made(r):
        return "catch"
    if r.get("changed"):
        return "no read"
    return "unchanged"


def rewritten(r: dict) -> bool | None:
    """Whether a catch rewrote or dropped a flagged sentence; None for a
    record that predates the field."""
    sim = r.get("claim_similarity")
    if sim is None:
        return None
    return float(sim) < _rc.REWRITTEN_BELOW


def patterns(r: dict) -> list[str]:
    """The patterns that fired, as "kind:name": the record's own, or for an
    older record the patterns its flagged sentences match today, retired
    ones included; a sentence no pattern matches is "kind:(none today)"."""
    if r.get("patterns"):
        return list(r["patterns"])
    out: set[str] = set()
    for kind in _rc.KINDS:
        for s in (r.get("claims") or {}).get(kind) or []:
            names = _rc.patterns_in(s, kind, retired=True)
            out |= {f"{kind}:{n}" for n in names} if names else {f"{kind}:(none today)"}
    return sorted(out)


def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 1)


# ── turns and the chat's cost ────────────────────────────────────────

def turn_costs(rows: list[dict]) -> list[dict]:
    """The examined turns of the newer records with their own cost: for a
    Claude turn, per session, the turn's running total minus the session's
    total after the record before it (None at a session's first record);
    for a Codex turn, its own token figure (`turn_units`, reply_check.
    token_units) and its pass's. Each item is {"ts", "harness", "bounce",
    "turn_s", "turn_cost", "pass_cost"}, each cost in its harness's unit."""
    last: dict[str, float] = {}
    out = []
    for r in rows:
        if "turn_units" in r:
            out.append({"ts": _ts(r), "harness": harness(r), "unit": "tokens",
                        "bounce": bool(r.get("bounce", True)),
                        "turn_s": float(r.get("turn_s") or 0), "turn_cost": float(r["turn_units"]),
                        "pass_cost": float(r.get("second_pass_units") or 0) if r.get("bounce") else 0.0})
            continue
        if "turn_total_usd" not in r:
            continue
        sid = r.get("session") or ""
        total = float(r.get("turn_total_usd") or 0)
        cost = total - last[sid] if sid in last and total >= last[sid] - 1e-9 else None
        if sid:
            last[sid] = float(r.get("session_total_usd") or total)
        out.append({"ts": _ts(r), "harness": harness(r), "unit": "usd", "bounce": bool(r.get("bounce", True)),
                    "turn_s": float(r.get("turn_s") or 0), "turn_cost": cost,
                    "pass_cost": float(r.get("second_pass_cost_usd") or 0) if r.get("bounce") else 0.0})
    return out


def share(check_cost: float, turn_cost: float) -> float | None:
    """The check's share of the cost of the turns it rode on plus its own."""
    total = check_cost + turn_cost
    return round(check_cost / total, 4) if total > 0 else None


def cost_shares(tc: list[dict]) -> dict:
    """The check's cost share per harness (each in its own unit: dollars
    for Claude, token figures for Codex) over the turns with a known cost,
    and `all`: the harnesses' shares weighed by their turns."""
    out: dict = {}
    weighed, turns = 0.0, 0
    for h, unit in sorted({(t["harness"], t["unit"]) for t in tc}):
        known = [t for t in tc if (t["harness"], t["unit"]) == (h, unit) and t["turn_cost"] is not None]
        sh = share(sum(t["pass_cost"] for t in known), sum(t["turn_cost"] for t in known))
        out[h] = sh
        if sh is not None:
            weighed += sh * len(known)
            turns += len(known)
    out["all"] = round(weighed / turns, 4) if turns else None
    return out


def _room_streams(rows: list[dict]) -> set[str]:
    out = set()
    for r in rows:
        m = _STREAM.match(str(r.get("thread_ts") or ""))
        if m:
            out.add(m.group(1))
    return out


def chat_cost(runs: list[dict], since: datetime | None, until: datetime | None) -> dict:
    """Room turns, time and cost of the Claude chat runs in the window, from
    bot_log_runs: the check's passes apart from the turns."""
    sel = [r for r in runs if (not since or r["ts"] >= since) and (not until or r["ts"] < until)]
    turns = [r for r in sel if r["label"] == "mono"]
    room = [r for r in turns if r["room"]]
    passes = [r for r in sel if r["label"] == "mono-check"]

    def cost(rs):
        known = [r["cost"] for r in rs if r["cost"] is not None]
        return round(sum(known), 2), len(known)
    pc, _ = cost(passes)
    rc, rn = cost(room)
    ac, an = cost(turns)
    # A turn with no known cost counts at the mean of the known ones.
    room_est = rc / rn * len(room) if rn else 0.0
    all_est = ac / an * len(turns) if an else 0.0
    return {"turns": len(turns), "room_turns": len(room), "passes": len(passes),
            "turn_s": round(sum(r["secs"] for r in turns)), "room_turn_s": round(sum(r["secs"] for r in room)),
            "pass_s": round(sum(r["secs"] for r in passes)),
            "pass_cost": pc, "room_cost": round(room_est, 2), "chat_cost": round(all_est, 2),
            "room_costed": rn, "turns_costed": an,
            "share_of_room_cost": share(pc, room_est), "share_of_chat_cost": share(pc, all_est),
            "share_of_room_time": share(sum(r["secs"] for r in passes), sum(r["secs"] for r in room)),
            "share_of_chat_time": share(sum(r["secs"] for r in passes), sum(r["secs"] for r in turns))}


# ── the summary ──────────────────────────────────────────────────────

def summarize(rows: list[dict], turns: dict[str, int] | None = None,
              legacy_costs: list[tuple[datetime, float]] | None = None) -> dict:
    """A catch is a second pass that read something and changed the reply.
    A change with no read behind it is a rewrite, counted apart: the check
    exists to put a read behind a claim, and a reply rewritten without one
    is not evidence either way. `turns` is the room turns by room, when
    known; the newer records' examined turns count where it is not."""
    legacy_costs = legacy_costs or []
    turns = turns or {}
    examined = [r for r in rows if "bounce" in r]
    rows = bounces(rows)
    by_room: dict[str, dict] = defaultdict(lambda: {"bounces": 0, "catches": 0, "failed": 0,
                                                    "unverified": 0,
                                                    "reasons": Counter(), "model": ""})
    by_kind: dict[str, Counter] = defaultdict(Counter)
    by_pattern: dict[str, Counter] = defaultdict(Counter)
    by_model: dict[str, dict] = defaultdict(lambda: {"bounces": 0, "catches": 0})
    by_harness: dict[str, dict] = defaultdict(lambda: {"examined": 0, "bounces": 0, "catches": 0,
                                                       "failed": 0, "secs": []})
    units, token_passes = 0.0, 0
    reasons: Counter = Counter()
    gained: Counter = Counter()
    outcomes: Counter = Counter()
    secs: list[float] = []
    cost, costed, strict = 0.0, 0, 0
    for r in rows:
        o = outcome(r)
        outcomes[o] += 1
        room = r.get("room") or "?"
        b = by_room[room]
        b["bounces"] += 1
        b["model"] = r.get("model") or b["model"]
        for reason in r.get("reasons") or []:
            b["reasons"][reason] += 1
            reasons[reason] += 1
            by_kind[reason][o] += 1
            by_kind[reason]["checks"] += 1
        pats = patterns(r)
        for p in pats:
            by_pattern[p]["checks"] += 1
            by_pattern[p][o] += 1
            if len(pats) == 1:
                by_pattern[p]["alone"] += 1
                by_pattern[p]["alone " + o] += 1
        m = by_model[r.get("model") or "?"]
        m["bounces"] += 1
        hb = by_harness[harness(r)]
        hb["bounces"] += 1
        if o != "held in code" and r.get("second_pass_s") is not None:
            hb["secs"].append(float(r["second_pass_s"]))
        if "second_pass_units" in r and o != "held in code":
            units += float(r.get("second_pass_units") or 0)
            token_passes += 1
        if o == "failed":
            b["failed"] += 1
            hb["failed"] += 1
        elif o == "catch":
            b["catches"] += 1
            m["catches"] += 1
            hb["catches"] += 1
            if rewritten(r):
                strict += 1
        elif o == "no read":
            b["unverified"] += 1
        for k, v in (r.get("reads_after") or {}).items():
            gained[k] += int(v or 0)
        if o != "held in code" and r.get("second_pass_s") is not None:
            secs.append(float(r["second_pass_s"]))
        if o != "held in code":
            c = _pass_cost(r, legacy_costs)
            if c is not None:
                cost += c
                costed += 1
    total = len(rows)
    tc = turn_costs(examined)
    shares = cost_shares(tc)
    for r in examined:
        by_harness[harness(r)]["examined"] += 1
    room_turns = sum(turns.values()) if turns else (len(examined) or None)
    return {
        "bounces": total, "catches": outcomes["catch"], "unverified_changes": outcomes["no read"],
        "false_alarms": outcomes["unchanged"] + outcomes["held in code"],
        "unchanged": outcomes["unchanged"], "second_pass_failed": outcomes["failed"],
        "held_on_code_reads": outcomes["held in code"],
        "catches_rewritten": strict if any(rewritten(r) is not None for r in rows) else None,
        "catches_measured": sum(1 for r in rows if outcome(r) == "catch" and rewritten(r) is not None),
        "reasons": dict(reasons),
        "by_kind": {k: dict(v) for k, v in sorted(by_kind.items())},
        "by_pattern": {k: dict(v) for k, v in sorted(by_pattern.items())},
        "reads_gained": dict(gained),
        "second_pass_mean_s": round(sum(secs) / len(secs), 1) if secs else None,
        "second_pass_median_s": round(statistics.median(secs), 1) if secs else None,
        "second_pass_p90_s": _pct(secs, 0.9),
        "second_pass_cost_usd": round(cost, 2), "passes_costed": costed,
        "passes_uncosted": total - outcomes["held in code"] - costed - token_passes,
        "token_passes": token_passes, "token_pass_units": round(units, 1),
        "room_turns": room_turns,
        "cost_share": shares["all"],
        "by_harness": {h: {"examined": v["examined"], "bounces": v["bounces"], "catches": v["catches"],
                           "failed": v["failed"],
                           "second_pass_median_s": round(statistics.median(v["secs"]), 1) if v["secs"] else None,
                           "cost_share": shares.get(h)}
                       for h, v in sorted(by_harness.items())},
        "by_room": {k: {**v, "reasons": dict(v["reasons"]), "turns": turns.get(k)}
                    for k, v in sorted(by_room.items())},
        "by_model": dict(by_model),
    }


def render(s: dict, since: str, until: str, chat: dict | None = None) -> str:
    out = [f"Reply check, {since} to {until} (project rooms, Claude and Codex turns; no other room kind runs it)"]
    denom = f" of {s['room_turns']} room turns" if s["room_turns"] is not None else ""
    out.append(f"  bounces: {s['bounces']}{denom}   catches (changed after a read): {s['catches']}   "
               f"unverified changes (changed, no read): {s['unverified_changes']}   "
               f"false alarms (unchanged): {s['unchanged']}   second pass failed: {s['second_pass_failed']}")
    if s.get("catches_rewritten") is not None:
        out.append(f"  catches that rewrote or dropped a flagged sentence: {s['catches_rewritten']} "
                   f"of {s['catches_measured']} measured")
    if s.get("held_on_code_reads"):
        out.append(f"  held on code reads, no second pass: {s['held_on_code_reads']}")
    if s["by_kind"]:
        out.append("  by trigger kind:")
        for k, v in s["by_kind"].items():
            out.append(f"    {k}: {v.get('checks', 0)} checks, " + ", ".join(
                f"{o} {v[o]}" for o in OUTCOMES if v.get(o)))
    if s["reads_gained"]:
        out.append("  reads the second pass made: " + ", ".join(f"{k} {v}" for k, v in sorted(s["reads_gained"].items())))
    if s["second_pass_mean_s"] is not None:
        unc = f", {s['passes_uncosted']} passes without a cost" if s.get("passes_uncosted") else ""
        per = (f", ${s['second_pass_cost_usd'] / s['passes_costed']:.2f} per pass"
               if s.get("passes_costed") else "")
        out.append(f"  second pass: median {s['second_pass_median_s']} s, p90 {s['second_pass_p90_s']} s, "
                   f"mean {s['second_pass_mean_s']} s; marginal cost "
                   f"${s['second_pass_cost_usd']} over {s['passes_costed']} passes{per}{unc}")
    if s.get("token_passes"):
        out.append(f"  passes costed in tokens (Codex): {s['token_passes']}, {s['token_pass_units']:,.0f} "
                   "token units (fresh input 1, cached input and output at reply_check's weights)")
    if s.get("cost_share") is not None:
        out.append(f"  share of the checked turns' cost: {s['cost_share'] * 100:.1f}%")
    if len(s.get("by_harness") or {}) > 1 or s.get("token_passes"):
        out.append("  by harness: " + "; ".join(
            f"{h}: {v['bounces']} checks of {v['examined']} turns, {v['catches']} catches, "
            f"median {v['second_pass_median_s'] if v['second_pass_median_s'] is not None else '-'} s, "
            f"cost share {_share(v['cost_share'])}"
            for h, v in s["by_harness"].items()))
    if chat:
        out.append(f"  bot log: {chat['room_turns']} room turns of {chat['turns']} Claude chat turns; the "
                   f"passes took {chat['pass_s']} s ({_share(chat['share_of_room_time'])} of room time, "
                   f"{_share(chat['share_of_chat_time'])} of chat time) and ${chat['pass_cost']} "
                   f"({_share(chat['share_of_room_cost'])} of room cost ${chat['room_cost']}, "
                   f"{_share(chat['share_of_chat_cost'])} of chat cost ${chat['chat_cost']})")
    if s["by_model"]:
        out.append("  by model: " + "; ".join(f"{k}: {v['catches']} catches / {v['bounces']} bounces"
                                             for k, v in sorted(s["by_model"].items())))
    if s["by_pattern"]:
        out.append("  by pattern (checks, catches, unchanged; alone: checks it fired by itself, catches):")
        for k, v in s["by_pattern"].items():
            mark = "  <- under the keep bar" if v.get("catch", 0) < _rc.RETIRE_BELOW_CATCHES else ""
            out.append(f"    {k}: {v['checks']}, {v.get('catch', 0)}, {v.get('unchanged', 0)}; "
                       f"alone {v.get('alone', 0)}, {v.get('alone catch', 0)}{mark}")
    if s["by_room"]:
        out.append("  by room:")
        for k, v in s["by_room"].items():
            t = f" of {v['turns']} turns" if v.get("turns") is not None else ""
            rs = ", ".join(f"{a} {b}" for a, b in sorted(v["reasons"].items()))
            unv = f", {v['unverified']} unverified" if v.get("unverified") else ""
            out.append(f"    {k}: {v['bounces']} bounces{t}, {v['catches']} catches{unv} ({rs}) [{v['model']}]")
    if not s["bounces"]:
        out.append("  (no bounces logged in the window)")
    return "\n".join(out)


def _share(x) -> str:
    return "-" if x is None else f"{x * 100:.1f}%"


# ── the backtest ─────────────────────────────────────────────────────

def fires(r: dict, *, retired: bool) -> bool:
    """Whether the trigger set (today's, with `retired` the set before the
    retirements) fires on a logged bounce: a flagged sentence still matches
    a trigger of its kind, and the turn made no read of that kind (the
    record's reads before the pass). Every logged bounce is a turn the
    check applied to (reply_check.applies), so the turn's harness never
    decides it here."""
    reads = r.get("reads_before") or {}
    for kind in _rc.KINDS:
        if kind in ("ledger", "mail") and int(reads.get(kind) or 0) > 0:
            continue
        if any(_rc.patterns_in(s, kind, retired=retired) for s in (r.get("claims") or {}).get(kind) or []):
            return True
    return False


def backtest(rows: list[dict], legacy_costs: list[tuple[datetime, float]] | None = None) -> dict:
    """The logged bounces under the trigger set before the retirements and
    under today's: checks, catches kept and lost (each lost one named by its
    time, reasons and patterns), and the time and cost the dropped passes
    took."""
    rows = [r for r in bounces(rows) if r.get("claims")]
    before = [r for r in rows if fires(r, retired=True)]
    after = [r for r in before if fires(r, retired=False)]
    dropped = [r for r in before if r not in after]
    lost = [r for r in dropped if outcome(r) == "catch"]
    cost = [_pass_cost(r, legacy_costs or []) for r in dropped]
    return {
        "logged": len(rows), "before": len(before), "after": len(after),
        "catches_before": sum(1 for r in before if outcome(r) == "catch"),
        "catches_after": sum(1 for r in after if outcome(r) == "catch"),
        "lost": [{"ts": r["ts"], "reasons": r.get("reasons") or [], "patterns": patterns(r)} for r in lost],
        "dropped": {o: sum(1 for r in dropped if outcome(r) == o) for o in OUTCOMES},
        "dropped_patterns": dict(Counter(p for r in dropped for p in patterns(r))),
        "saved_s": round(sum(float(r.get("second_pass_s") or 0) for r in dropped
                             if outcome(r) != "held in code"), 1),
        "saved_usd": round(sum(c for c in cost if c is not None), 2),
        "never_fires_today": len(rows) - len(before),
    }


def render_backtest(b: dict, since: str, until: str) -> str:
    out = [f"Backtest of the trigger set, {since} to {until} ({b['logged']} logged bounces with claims)",
           f"  before the retirements: {b['before']} checks, {b['catches_before']} catches",
           f"  today's triggers:       {b['after']} checks, {b['catches_after']} catches",
           f"  dropped: {b['before'] - b['after']} checks ("
           + ", ".join(f"{o} {n}" for o, n in b["dropped"].items() if n) + ")"
           + (f"; patterns {', '.join(f'{k} {v}' for k, v in sorted(b['dropped_patterns'].items()))}"
              if b["dropped_patterns"] else ""),
           f"  saved: {b['saved_s']} s of second passes, ${b['saved_usd']}",
           f"  catches lost: {len(b['lost'])}"]
    out += [f"    {x['ts']}  {', '.join(x['reasons'])}  [{', '.join(x['patterns'])}]" for x in b["lost"]]
    if b["never_fires_today"]:
        out.append(f"  ({b['never_fires_today']} logged bounces match no trigger before or after: "
                   "tuned out earlier)")
    return "\n".join(out)


# ── the weeks and the weekly line ────────────────────────────────────

def week_of(day: date) -> str:
    """The ISO week of a date, as "2026-W48"."""
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


def weeks(rows: list[dict], *, zone: ZoneInfo, today: date, n: int = _rc.WINDOW_WEEKS,
          runs: list[dict] | None = None,
          legacy_costs: list[tuple[datetime, float]] | None = None) -> list[dict]:
    """The last `n` ISO weeks on the owner's clock, oldest first: checks,
    catches, rewritten catches, room turns, the passes' time and cost, and
    the cost share. Room turns and the share come from the newer records,
    else from bot-log runs when given."""
    monday = today - timedelta(days=today.weekday())
    labels = [week_of(monday - timedelta(days=7 * k)) for k in range(n - 1, -1, -1)]
    buckets: dict[str, list[dict]] = {w: [] for w in labels}
    for r in rows:
        t = _ts(r)
        if t is not None:
            w = week_of(t.astimezone(zone).date())
            if w in buckets:
                buckets[w].append(r)
    out = []
    for w in labels:
        s = summarize(buckets[w], legacy_costs=legacy_costs)
        row = {"week": w, "checks": s["bounces"], "catches": s["catches"],
               "rewritten": s["catches_rewritten"], "no_read": s["unverified_changes"],
               "unchanged": s["unchanged"], "held_in_code": s["held_on_code_reads"],
               "room_turns": s["room_turns"] if any("bounce" in r for r in buckets[w]) else None,
               "pass_median_s": s["second_pass_median_s"], "pass_p90_s": s["second_pass_p90_s"],
               "pass_cost": s["second_pass_cost_usd"], "cost_share": s["cost_share"]}
        if runs is not None and row["room_turns"] is None:
            start = datetime.combine(date.fromisocalendar(*map(int, w.split("-W")), 1),
                                     datetime.min.time(), zone).astimezone(timezone.utc)
            c = chat_cost(runs, start, start + timedelta(days=7))
            if c["turns"]:
                row["room_turns"] = c["room_turns"]
                row["cost_share"] = c["share_of_room_cost"]
        out.append(row)
    return out


def sentence(w: dict, assistant: str = "Tacitus") -> str:
    """One plain line for a week, or "" when the check ran on nothing:
    "Last week Tacitus double-checked 12 of 40 replies in your project
    rooms and changed 8 of them after a fresh look. The checks were 4% of
    what the chat cost." The count of replies and the share appear only
    when the log has them."""
    n = int(w.get("checks") or 0)
    if not n:
        return ""
    turns = w.get("room_turns")
    of = f"{n} of {turns} replies" if turns and turns >= n else f"{n} {'reply' if n == 1 else 'replies'}"
    caught = int(w.get("catches") or 0)
    if not caught:
        changed = "kept it as it was" if n == 1 else "kept each one as it was"
    else:
        changed = ("changed it" if n == 1 else f"changed {caught} of them") + " after a fresh look"
    text = f"Last week {assistant} double-checked {of} in your project rooms and {changed}."
    if w.get("cost_share") is not None:
        pct = w["cost_share"] * 100
        text += f" The checks were {pct:.0f}% of what the chat cost." if pct >= 1 else \
            " The checks were under 1% of what the chat cost."
    return text


def week_line(*, today: date | None = None, zone: ZoneInfo | None = None, log: Path | None = None,
              assistant: str | None = None) -> dict:
    """The line for the ISO week before today's: {"week", "line", "checks",
    "catches", "cost_share"}, the line "" when the check ran on nothing.
    Reads the reply-check log only (never the bot's log)."""
    zone = zone or _zone()
    today = today or datetime.now(zone).date()
    if assistant is None:
        try:
            import brand
            assistant = brand.assistant()
        except Exception:
            assistant = "Tacitus"
    w = weeks(load(log or LOG, None, None), zone=zone, today=today, n=2)[0]
    return {"week": w["week"], "line": sentence(w, assistant), "checks": w["checks"],
            "catches": w["catches"], "cost_share": w["cost_share"]}


def _zone() -> ZoneInfo:
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    return user_tz.zone()


def render_weeks(rows: list[dict]) -> str:
    cols = ("week", "checks", "catches", "rewritten", "no_read", "unchanged", "held_in_code",
            "room_turns", "pass_median_s", "pass_p90_s", "pass_cost", "cost_share")
    cells = [list(cols)] + [["-" if r.get(c) is None else (f"{r[c] * 100:.1f}%" if c == "cost_share" else str(r[c]))
                             for c in cols] for r in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(cols))]
    return "\n".join("  ".join(c.rjust(widths[i]) if i else c.ljust(widths[i]) for i, c in enumerate(row))
                     for row in cells)


# ── CLI ──────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="summary", choices=("summary", "weeks", "backtest", "line"))
    ap.add_argument("--since", help="YYYY-MM-DD (inclusive, UTC)")
    ap.add_argument("--until", help="YYYY-MM-DD (exclusive, UTC)")
    ap.add_argument("--weeks", type=int, default=_rc.WINDOW_WEEKS)
    ap.add_argument("--log", type=Path, default=LOG)
    ap.add_argument("--bot-log", type=Path, default=BOT_LOG)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    since = _day(a.since) if a.since else None
    until = _day(a.until) if a.until else None
    if a.cmd == "line":
        got = week_line(log=a.log)
        print(json.dumps(got, indent=1) if a.json else (got["line"] or "The check ran on nothing last week."))
        return 0
    everything = load(a.log, None, None)
    rows = load(a.log, since, until)
    paths = bot_logs(a.bot_log)
    legacy = [c for p in paths for c in marginal_costs(p)]
    runs = bot_log_runs(paths, _room_streams(everything)) if any(p.exists() for p in paths) else []
    if a.cmd == "backtest":
        b = backtest(rows, legacy)
        print(json.dumps(b, indent=1) if a.json else render_backtest(b, a.since or "start", a.until or "now"))
        return 0
    if a.cmd == "weeks":
        zone = _zone()
        got = weeks(everything, zone=zone, today=datetime.now(zone).date(), n=max(1, a.weeks),
                    runs=runs or None, legacy_costs=legacy)
        print(json.dumps(got, indent=1) if a.json else render_weeks(got))
        return 0
    chat = chat_cost(runs, since, until) if runs else None
    turns = {"(rooms)": chat["room_turns"]} if chat and not any("bounce" in r for r in rows) else {}
    s = summarize(rows, turns, legacy)
    if a.json:
        print(json.dumps({**s, "chat": chat}, indent=1, default=str))
    else:
        print(render(s, a.since or "start", a.until or "now", chat))
    return 0


if __name__ == "__main__":
    sys.exit(main())
