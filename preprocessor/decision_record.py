#!/usr/bin/env python3
"""The owner's record of what was decided on his items: the closes his own
processes made, the rows he kept open, the rows he reopened, and his answer
to "same matter?".

Why. The ledger is a database the assistant account can write. A row's
own fields say who closed it and whether the owner kept it open, and the
event log beside it says what he confirmed; all three are fields the
assistant account could write itself. So a decision that is the owner's
(his click, his words, his Not done) is also written here, where only the
owner's processes can write, and the code that honours such a decision
asks this record. The row and its events stay as they are: a cache that
every reader outside an owner process still uses.

Store: <private_dir>/owner-decisions.jsonl, owner-only (0600), one JSON
line per entry, appended and never rewritten. No mail text, no title, no
address: a row id, a time, a signal name.

    {"k": "start", "at": T, "from": T2}      the record began at T; it
                                             decides from T2 (GRACE later,
                                             so a process started before
                                             the update finishes first)
    {"k": "close", "row", "at", "signal", "tier", "actor"}
                                             an owner process closed the row
    {"k": "keep", "row", "at", "signals"}    the owner kept the row open
                                             (Not done, Still open, a reject)
    {"k": "reopen", "row", "at", "signal"}   a closed row was opened again
    {"k": "renew", "row", "at"}              new mail opened a closed row
    {"k": "same" | "apart", "row", "with", "at"}
                                             his answer to a Same matter offer
    {"k": "frozen", "at", "credit": {...}}   what the hill climb had earned
                                             before the record began
                                             (closure_policy.py)

Who writes. Only an owner process (owner_trust.is_owner_process), from
the code that makes the change: the ledger's close door
(ledger.write_close), closure.reject, closure.note_reopen and note_renew,
same_matter.answer. A process that is not the owner's writes nothing and
reads nothing: every question below answers None there, which means "the
row decides, as before".

What it decides, for an owner process, from `from` on:

  close_stands(row, at)   True when the record holds the close of `row` at
                          `at` and nothing opened the row since. A row that
                          says the owner closed it, with no such line, was
                          not closed by him.
  has_close(row, ts)      True when the record holds a close of `row` near
                          `ts`: what the hill climb credits.
  vetoes(row)             the refusals the owner's processes wrote for the
                          row ({signal: at}); a refusal taken off the row
                          still stands.
  apart(row, other)       True when the owner's last answer on the pair was
                          Not the same.

Before `from` the record decides nothing: rows closed or kept open before
it keep their state.

Cost. A process parses the file once and then only the lines added
since (append-only: the size and the inode say when to read on); a
question is one stat and a dict lookup.

    decision_record.py show [--json]     the counts, and when it began
    decision_record.py row <id>          the lines for one row
    decision_record.py restart           begin again from now (after a
                                         restore of the ledger from a backup:
                                         decisions before now are read from
                                         the rows again)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

FILE = "owner-decisions.jsonl"
VERSION = 1
KINDS = ("start", "close", "keep", "reopen", "renew", "same", "apart", "frozen")
# How long after the record begins it starts to decide: a scheduled run
# that began on the code before it finishes inside this time.
GRACE = timedelta(hours=1)
# A confirm's event and the close it leads carry clocks a moment apart, and
# an item's close follows its parts'.
NEAR_BEFORE = timedelta(seconds=5)
NEAR_AFTER = timedelta(seconds=180)
_FMT = "%Y-%m-%dT%H:%M:%SZ"

_LOCK = threading.Lock()
_WARNED: set[str] = set()


def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


# A seam for tests: whether this process is the install's owner.
_is_owner = _default_is_owner


def active() -> bool:
    """Whether this process writes and asks the record: an owner process."""
    try:
        return bool(_is_owner())
    except Exception:
        return False


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"decision_record: {msg}", file=sys.stderr)


def _now() -> str:
    return datetime.now(timezone.utc).strftime(_FMT)


def _parse(ts) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def path() -> Path:
    return _owner_trust.private_dir() / FILE


# ── the file as this process read it ──────────────────────────────────

class _State:
    def __init__(self):
        self.key = None          # (path, inode)
        self.offset = 0
        self.tail = b""
        self.by_row: dict[str, list[dict]] = {}
        self.start = ""          # when the record began
        self.since = ""          # from when it decides
        self.frozen: dict | None = None
        self.lines = 0


_STATE = _State()


def _take(state: _State, line: dict) -> None:
    kind = line.get("k")
    state.lines += 1
    if kind == "start":
        # A restart begins the record again: what came before decides nothing.
        state.start = str(line.get("at") or "")
        state.since = str(line.get("from") or state.start)
        state.by_row = {}
        state.frozen = None
    elif kind == "frozen":
        credit = line.get("credit")
        state.frozen = credit if isinstance(credit, dict) else {}
    elif kind in KINDS and line.get("row"):
        state.by_row.setdefault(str(line["row"]), []).append(line)


def _begin(p: Path) -> None:
    now = datetime.now(timezone.utc)
    line = {"k": "start", "v": VERSION, "at": now.strftime(_FMT),
            "from": (now + GRACE).strftime(_FMT)}
    _owner_trust.append_owner_file(p, json.dumps(line, sort_keys=True) + "\n", create_only=True)


def _load() -> _State | None:
    """The record as it is now, read on from where this process stopped;
    None in a process that is not the owner's, or when it cannot be read
    (said once on stderr: every question then answers None)."""
    if not active():
        return None
    p = path()
    with _LOCK:
        try:
            try:
                st = os.stat(p, follow_symlinks=False)
            except FileNotFoundError:
                _begin(p)
                st = os.stat(p, follow_symlinks=False)
            key = (str(p), st.st_ino)
            state = _STATE
            if state.key != key or st.st_size < state.offset:
                state.__init__()
                state.key = key
            if st.st_size == state.offset:
                return state
            data = _owner_trust.read_owner_file(p)
            fresh, state.offset = state.tail + data[state.offset:], len(data)
            *whole, state.tail = fresh.split(b"\n")
            for raw in whole:
                try:
                    line = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(line, dict):
                    _take(state, line)
            return state
        except (OSError, _owner_trust.OwnerTrustError) as e:
            _warn(f"{p} cannot be used ({type(e).__name__}: {str(e)[:160]}); "
                  "decisions are read from the rows alone")
            return None


def reset_cache() -> None:
    """Forget what this process read (tests, and after `restart`)."""
    with _LOCK:
        _STATE.__init__()


# ── writing ───────────────────────────────────────────────────────────

def note(kind: str, row_id: str, *, at: str = "", **fields) -> bool:
    """Append one line for `row_id`. Only an owner process writes; any
    other does nothing (False). Never raises: a line that cannot be written
    is said on stderr, and the change it stood for is then read as one the
    owner did not make."""
    if kind not in KINDS or not row_id or not active():
        return False
    line = {"k": kind, "row": str(row_id), "at": at or _now()}
    for k, v in fields.items():
        if v not in (None, "", [], ()):
            line[k] = list(v) if isinstance(v, (list, tuple, set, frozenset)) else str(v)[:120]
    try:
        p = path()
        if not os.path.lexists(p):
            _begin(p)
        _owner_trust.append_owner_file(p, json.dumps(line, sort_keys=True) + "\n")
        return True
    except Exception as e:
        print(f"NOTE: the owner's record of the {kind} of {row_id} was not written: "
              f"{type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
        return False


def freeze(credit: dict) -> bool:
    """Write what the hill climb had earned before the record began, once."""
    state = _load()
    if state is None or state.frozen is not None:
        return False
    line = {"k": "frozen", "at": _now(),
            "credit": {str(k)[:120]: int(v) for k, v in (credit or {}).items()}}
    try:
        _owner_trust.append_owner_file(path(), json.dumps(line, sort_keys=True) + "\n")
        return True
    except Exception as e:
        _warn(f"the frozen line was not written ({type(e).__name__}: {str(e)[:120]})")
        return False


# ── asking ────────────────────────────────────────────────────────────

def since() -> str:
    """From when the record decides, or "" where it does not."""
    state = _load()
    return state.since if state else ""


def decides(ts) -> bool:
    """Whether the record, not the row, answers for a change made at `ts`."""
    start = since()
    return bool(start) and str(ts or "") >= start


def frozen_credit() -> dict | None:
    """The hill climb's credit from before the record, or None when it is
    not written yet (or this is no owner process)."""
    state = _load()
    return dict(state.frozen) if state and state.frozen is not None else None


def lines(row_id: str) -> list[dict]:
    state = _load()
    return list(state.by_row.get(str(row_id), ())) if state else []


_ENDS_CLOSE = ("close", "reopen", "renew")


def close_stands(row_id: str, at: str) -> bool | None:
    """Whether an owner process closed `row_id` at `at` and nothing the
    record knows opened it since. None when the record does not decide (no
    owner process, a close from before it began)."""
    if not at or not decides(at):
        return None
    last = None
    for line in lines(row_id):
        if line.get("k") in _ENDS_CLOSE:
            last = line
    return bool(last and last.get("k") == "close" and str(last.get("at")) == str(at))


def has_close(row_id: str, ts: str, signals=None) -> bool | None:
    """Whether the record holds a close of `row_id` near `ts` (under one of
    `signals` when given). None when the record does not decide."""
    if not ts or not decides(ts):
        return None
    when = _parse(ts)
    if when is None:
        return False
    for line in lines(row_id):
        if line.get("k") != "close" or (signals and line.get("signal") not in signals):
            continue
        at = _parse(line.get("at"))
        if at is not None and when - NEAR_BEFORE <= at <= when + NEAR_AFTER:
            return True
    return False


def vetoes(row_id: str) -> dict[str, str]:
    """{signal: at} from the keeps and reopens of `row_id`: what the row's
    own `close_vetoes` would hold had nothing but the owner's processes
    written it. {} where the record does not answer."""
    out: dict[str, str] = {}
    for line in lines(row_id):
        kind, at = line.get("k"), str(line.get("at") or "")
        if kind == "keep":
            names = [s for s in line.get("signals") or [] if isinstance(s, str)]
        elif kind == "reopen":
            names = [str(line["signal"])] if line.get("signal") else []
        else:
            continue
        for name in [*names, "*"] + (["llm"] if any(n.startswith("llm:") for n in names) else []):
            if at > out.get(name, ""):
                out[name] = at
    return out


def apart(row_id: str, other: str) -> bool:
    """True when the owner's last answer on this pair was Not the same."""
    last = None
    for line in lines(row_id):
        if line.get("k") in ("same", "apart") and str(line.get("with") or "") == str(other):
            last = line.get("k")
    return last == "apart"


def kept_apart() -> set[tuple[str, str]]:
    """Every (row, other) pair whose last answer was Not the same."""
    state = _load()
    if state is None:
        return set()
    last: dict[tuple[str, str], str] = {}
    for rid, found in state.by_row.items():
        for line in found:
            if line.get("k") in ("same", "apart") and line.get("with"):
                last[(rid, str(line["with"]))] = line["k"]
    return {pair for pair, kind in last.items() if kind == "apart"}


# ── CLI ───────────────────────────────────────────────────────────────

def summary() -> dict:
    state = _load()
    if state is None:
        return {"active": False}
    counts: dict[str, int] = {}
    for found in state.by_row.values():
        for line in found:
            counts[line["k"]] = counts.get(line["k"], 0) + 1
    return {"active": True, "file": str(path()), "began": state.start, "decides_from": state.since,
            "rows": len(state.by_row), "lines": state.lines, "counts": counts,
            "frozen": state.frozen is not None}


def restart() -> dict:
    """Begin the record again from now: one new start line."""
    if not active():
        return {"ok": False, "error": "only the part of the system that runs as the owner may do this"}
    now = datetime.now(timezone.utc)
    line = {"k": "start", "v": VERSION, "at": now.strftime(_FMT), "from": now.strftime(_FMT)}
    _owner_trust.append_owner_file(path(), json.dumps(line, sort_keys=True) + "\n")
    reset_cache()
    return {"ok": True, **summary()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("row")
    p.add_argument("id")
    sub.add_parser("restart")
    args = ap.parse_args(argv)
    if not active():
        print("decision_record: this is not the owner's process; the record is the owner's", file=sys.stderr)
        return 1
    if args.cmd == "row":
        print(json.dumps(lines(args.id), indent=1, sort_keys=True))
        return 0
    out = restart() if args.cmd == "restart" else summary()
    if args.cmd == "show" and not args.json:
        print(f"The record began {out.get('began') or 'never'} and decides from "
              f"{out.get('decides_from') or 'never'}.")
        print(f"{out.get('lines', 0)} lines on {out.get('rows', 0)} rows: "
              + (", ".join(f"{n} {k}" for k, n in sorted((out.get('counts') or {}).items())) or "none"))
        return 0
    print(json.dumps(out, indent=1, sort_keys=True))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
