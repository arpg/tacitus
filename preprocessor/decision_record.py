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
    {"k": "closed", "at", "ids": [...]}      the rows that were closed when
                                             the record began (written with
                                             the start line)
    {"k": "close", "row", "at", "signal", "tier", "actor", "said", "credit"}
                                             an owner process closed the row:
                                             the signal, tier and actor of the
                                             close, a hash of the words it
                                             rests on (`said`) and the signals
                                             of the proposal it answered
                                             (`credit`)
    {"k": "keep", "row", "at", "signals"}    the owner kept the row open
                                             (Not done, Still open, a reject)
    {"k": "reopen", "row", "at", "signal"}   a closed row was opened again
                                             (`seen`: an owner process found
                                             it open; it did not open it)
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

  close_line(row, at)     the record's line for the close of `row` at `at`
                          when nothing opened the row since, else False. A
                          row that says the owner closed it, with no such
                          line, was not closed by him. The signal, the tier
                          and the actor of a close are read from this line,
                          never from the row or its event.
  close_stands(row, at)   the same question as a yes or no.
  close_near(row, ts)     the record's line for a close of `row` near `ts`
                          (under one of `signals` when given), else False:
                          what the hill climb credits, once per line and
                          only for the line's `credit` signals.
  has_close(row, ts)      the same question as a yes or no.
  vetoes(row)             the refusals the owner's processes wrote for the
                          row ({signal: at}); a refusal taken off the row
                          still stands.
  apart(row, other)       True when the owner's last answer on the pair was
                          Not the same.

Before `from` the record decides nothing about a row that was closed
when it began (`closed`): such a row keeps its state. A closed row that is
not in that set, with a close time from before the record, was not closed
by an owner process: the time is not a fact the record can check, the set
is.

Limits. A line is appended inside the ledger's transaction; a rollback
after it leaves a line for a close that did not happen. A record that
cannot be read (a full disk, a wrong mode) answers None to every question;
the doctor reports it (`check`).

Cost. A process parses the file once and then only the lines added
since (append-only: the size and the inode say when to read on); a
question is one stat and a dict lookup.

    decision_record.py show [--json]     the counts, and when it began
    decision_record.py row <id>          the lines for one row
    decision_record.py check             whether the file can be used
                                         (present, owner-only, parses, has
                                         its start line); exit 1 when not
    decision_record.py restart           begin again from now (after a
                                         restore of the ledger from a backup:
                                         decisions before now are read from
                                         the rows again)
"""
from __future__ import annotations

import argparse
import hashlib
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
KINDS = ("start", "closed", "close", "keep", "reopen", "renew", "same", "apart", "frozen")
# How long after the record begins it starts to decide: a scheduled run
# that began on the code before it finishes inside this time.
GRACE = timedelta(hours=1)
# A confirm's event and the close it leads carry clocks a moment apart, and
# an item's close follows its parts'.
NEAR_BEFORE = timedelta(seconds=5)
NEAR_AFTER = timedelta(seconds=180)
_FMT = "%Y-%m-%dT%H:%M:%SZ"
# The most signal names one line holds.
MAX_SIGNALS = 24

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
        self.closed: frozenset | None = None   # the rows closed when it began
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
        state.closed = None
    elif kind == "closed":
        ids = line.get("ids")
        if state.closed is None and isinstance(ids, list):
            state.closed = frozenset(str(i) for i in ids)
    elif kind == "frozen":
        credit = line.get("credit")
        state.frozen = credit if isinstance(credit, dict) else {}
    elif kind in KINDS and line.get("row"):
        state.by_row.setdefault(str(line["row"]), []).append(line)


def _default_closed_ids() -> list[str] | None:
    """The ids of the rows that are closed now, read from the ledger; []
    when there is no ledger yet, None when it cannot be read."""
    import sqlite3
    try:
        import ledger
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ledger
    db = Path(ledger.DB_PATH)
    if not db.exists():
        return []
    try:
        conn = ledger.guarded_connect(db, read_only=True)
        try:
            return sorted(str(r[0]) for r in conn.execute(
                "SELECT id FROM ledger WHERE status NOT IN (%s)"
                % ",".join("?" * len(ledger.OPEN_STATUSES)), tuple(ledger.OPEN_STATUSES)))
        finally:
            conn.close()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []
        _warn(f"the rows closed when the record began could not be read ({str(e)[:120]})")
        return None
    except Exception as e:
        _warn(f"the rows closed when the record began could not be read "
              f"({type(e).__name__}: {str(e)[:120]})")
        return None


# A seam for tests: the rows that are closed as the record begins.
_closed_ids = _default_closed_ids


def _first_lines(now: datetime, decides_from: datetime) -> str:
    """The start line and, when the ledger can be read, the rows closed
    now: one write, so the set is the one that stood as the record began."""
    stamp = now.strftime(_FMT)
    out = json.dumps({"k": "start", "v": VERSION, "at": stamp,
                      "from": decides_from.strftime(_FMT)}, sort_keys=True) + "\n"
    try:
        ids = _closed_ids()
    except Exception:
        ids = None
    if ids is not None:
        out += json.dumps({"k": "closed", "at": stamp, "ids": list(ids)}, sort_keys=True) + "\n"
    return out


def _begin(p: Path) -> None:
    now = datetime.now(timezone.utc)
    _owner_trust.append_owner_file(p, _first_lines(now, now + GRACE), create_only=True)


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
            line[k] = ([str(x)[:120] for x in v][:MAX_SIGNALS]
                       if isinstance(v, (list, tuple, set, frozenset)) else str(v)[:120])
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


def word_hash(*parts) -> str:
    """A short hash of the words a close rests on (his quote or his rule,
    and the close's note), spaces folded: what the record keeps in place
    of the words, so that words written into the event later do not read
    as his."""
    text = "\n".join(" ".join(str(p or "").split()) for p in parts)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:24]


def _last_end(row_id: str) -> dict | None:
    last = None
    for line in lines(row_id):
        if line.get("k") in _ENDS_CLOSE:
            last = line
    return last


def close_line(row_id: str, at: str):
    """The record's line for the close of `row_id` at `at`, when nothing
    the record knows opened the row since; False when the record decides
    and holds no such close; None when it does not decide (no owner
    process, a row that was closed when the record began and has no line
    since). The caller reads the close's signal, tier and actor from the
    line."""
    state = _load()
    if not at or state is None or not state.since:
        return None
    last = _last_end(row_id)
    if str(at) >= state.since:
        return last if last and last.get("k") == "close" and str(last.get("at")) == str(at) else False
    if str(at) < state.start and state.closed is not None:
        # A close from before the record: the time is the row's own word.
        # The row must be one that was closed then, with nothing in the
        # record about it since.
        if str(row_id) not in state.closed or last is not None:
            return False
    return None


def close_stands(row_id: str, at: str) -> bool | None:
    """Whether an owner process closed `row_id` at `at` and nothing the
    record knows opened it since (close_line). None when the record does
    not decide."""
    line = close_line(row_id, at)
    return None if line is None else bool(line)


def close_near(row_id: str, ts: str, signals=None, skip=None):
    """The record's first line for a close of `row_id` near `ts` (under one
    of `signals` when given; not one of the lines in `skip`, compared by
    identity); False when it holds none; None when it does not decide."""
    if not ts or not decides(ts):
        return None
    when = _parse(ts)
    if when is None:
        return False
    for line in lines(row_id):
        if line.get("k") != "close" or (signals is not None
                                        and str(line.get("signal") or "") not in signals):
            continue
        if skip is not None and any(line is used for used in skip):
            continue
        at = _parse(line.get("at"))
        if at is not None and when - NEAR_BEFORE <= at <= when + NEAR_AFTER:
            return line
    return False


def has_close(row_id: str, ts: str, signals=None) -> bool | None:
    """Whether the record holds a close of `row_id` near `ts` (under one of
    `signals` when given). None when the record does not decide."""
    line = close_near(row_id, ts, signals)
    return None if line is None else bool(line)


def standing_close(row_id: str) -> dict | None:
    """The record's last close of `row_id` when nothing it knows opened
    the row since, else None."""
    last = _last_end(row_id)
    return last if last and last.get("k") == "close" else None


def rows() -> list[str]:
    """Every row the record holds a line for."""
    state = _load()
    return list(state.by_row) if state else []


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
            "frozen": state.frozen is not None,
            "closed_then": len(state.closed) if state.closed is not None else None}


def check() -> dict:
    """Whether the record can be used, for the doctor: {"ok", "why"}. Not
    ok when the file fails the owner checks, does not parse or has no start
    line. A file that is not there yet is ok: the first owner use makes
    it. Makes and changes nothing."""
    if not active():
        return {"ok": True, "active": False, "why": "not an owner process"}
    p = path()
    if not os.path.lexists(p):
        return {"ok": True, "active": True, "why": "not begun yet"}
    try:
        data = _owner_trust.read_owner_file(p)
    except (OSError, _owner_trust.OwnerTrustError) as e:
        return {"ok": False, "active": True, "why": f"{type(e).__name__}: {str(e)[:200]}"}
    bad = started = 0
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            bad += 1
            continue
        if isinstance(line, dict) and line.get("k") == "start":
            started += 1
    if not started:
        return {"ok": False, "active": True, "why": "the file has no start line"}
    if bad:
        return {"ok": False, "active": True, "why": f"{bad} lines do not parse"}
    return {"ok": True, "active": True, "why": ""}


def restart() -> dict:
    """Begin the record again from now: one new start line."""
    if not active():
        return {"ok": False, "error": "only the part of the system that runs as the owner may do this"}
    now = datetime.now(timezone.utc)
    _owner_trust.append_owner_file(path(), _first_lines(now, now))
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
    sub.add_parser("check")
    args = ap.parse_args(argv)
    if not active():
        print("decision_record: this is not the owner's process; the record is the owner's", file=sys.stderr)
        return 1
    if args.cmd == "check":
        out = check()
        print(json.dumps(out, indent=1, sort_keys=True))
        return 0 if out["ok"] else 1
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
