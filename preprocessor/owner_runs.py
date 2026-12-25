#!/usr/bin/env python3
"""The proof that a run of the assistant was started on the owner's side
when no chat turn is behind it.

The mail mediator gives a request the limits of a scheduled run unless the
run behind it is one it can prove (mail_mediator._standing). A chat turn is
proved by the bot's own registry (item_context.run_standing). A few runs
that the owner's side starts have no turn: the assistant's shell
(scripts/ea-bot-shell.sh), the resident pane (scripts/ea-resident-inner.sh)
and the tools and card steps an owner process runs as the assistant
(sched_agent.py, arm_backtest.py, plugin_cards.py). Each of those takes a
random token here before it starts, and the run carries it in its
environment (ENV). A request then names it, and the mediator checks it
against the owner-private file. The run's label proves nothing.

  start --kind shell      print a new token (the run's kind sets its life)
  end                     end the token read from standard input

A token shows only that the owner's side started the run. It is never a
proof that the owner typed a request, it opens no gated verb, and it does
not lift the limits of a run whose label is a scheduled one. Only an owner
process writes or reads the file. A run that gets no token still works,
with the limits of a scheduled run.

The folder CHECKED_DIR beside that file holds a second record: the runs
that checked a reply. The check runs under the id of the turn it checks,
after the turn's own work ended, so the bot marks that id before the check
starts (mark_checked) and never takes the mark back. The mediator reads it
when it handles a request, which can be after the check ended.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

try:
    import owner_trust as _ot
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _ot

# The run's variable; a request carries it under mail_mediation.OWNER_RUN_FIELD.
ENV = "EA_OWNER_RUN"
FILE = "owner-runs.json"
DAY_S = 24 * 3600
# How long a token of each kind holds. A shell ends its own when it closes.
# The pane has one at a time: a new start replaces it. `tool` is what an
# owner process hands to the tools it runs: it takes a new one when less
# than TOOL_MARGIN_S is left (process_token).
KINDS = {"shell": 7 * DAY_S, "resident": 30 * DAY_S, "tool": 3 * 3600}
ONE_AT_A_TIME = {"resident"}
TOOL_MARGIN_S = 3600
_TOKEN_RE = re.compile(r"[0-9a-f]{32}")
# One empty file a run, named by its id: no write can harm another's mark.
CHECKED_DIR = "checked-runs"
# A mark outlasts every request of its run by far; a later one goes by a
# label that the registry no longer names.
CHECKED_KEEP_S = 7 * DAY_S
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

_held: dict = {}
_held_lock = threading.Lock()


def path() -> Path:
    return _ot.private_dir() / FILE


def _live(data, now: float) -> dict:
    """The entries of the file that still hold."""
    if not isinstance(data, dict):
        return {}
    out = {}
    for token, rec in data.items():
        try:
            if _TOKEN_RE.fullmatch(token) and rec["kind"] in KINDS and now < float(rec["expires"]):
                out[token] = rec
        except (TypeError, KeyError, ValueError):
            continue
    return out


def _load(old):
    if isinstance(old, bytes):
        old = old.decode("utf-8", "replace")
    try:
        return json.loads(old) if (old or "").strip() else {}
    except ValueError:
        return {}   # an unusable file proves nothing; the next start writes a good one


def start(kind: str, *, now: float | None = None) -> str:
    """A new token for a run of `kind` that this owner process starts.
    Raises ValueError for an unknown kind, and OwnerTrustError or OSError
    when the token cannot be kept."""
    if kind not in KINDS:
        raise ValueError(f"{kind} is no kind of run ({', '.join(KINDS)})")
    if not _ot.is_owner_process():
        raise _ot.OwnerTrustError("only the part of Tacitus that runs as you may start such a run")
    now = time.time() if now is None else now
    token = secrets.token_hex(16)

    def fn(old):
        data = _live(_load(old), now)
        if kind in ONE_AT_A_TIME:
            data = {t: r for t, r in data.items() if r["kind"] != kind}
        data[token] = {"kind": kind, "started_at": now, "expires": now + KINDS[kind]}
        return json.dumps(data)
    _ot.update_owner_file(path(), fn)
    return token


def end(token: str) -> bool:
    """End a token. False when it was not a live one."""
    if not _TOKEN_RE.fullmatch(str(token or "")) or not _ot.is_owner_process():
        return False
    found = []

    def fn(old):
        data = _live(_load(old), time.time())
        found.append(data.pop(token, None))
        return json.dumps(data)
    _ot.update_owner_file(path(), fn)
    return bool(found and found[-1])


def kind_of(token, *, now: float | None = None) -> str:
    """The kind of run a token proves, '' when it proves none: not a live
    token, an unreadable file, or a process that is not the owner's."""
    try:
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token) or not _ot.is_owner_process():
            return ""
        data = _load(_ot.read_owner_file(path()))
        rec = _live(data, time.time() if now is None else now).get(token)
        return str(rec["kind"]) if rec else ""
    except Exception:
        return ""


def mark_checked(run_id: str) -> None:
    """Mark a run as one that checks a reply: from now on it reads and
    changes nothing (mail_mediator._standing). Raises ValueError,
    OwnerTrustError or OSError when the mark cannot be kept."""
    if not _RUN_ID_RE.fullmatch(str(run_id or "")):
        raise ValueError("this run has no id a mark can name")
    if not _ot.is_owner_process():
        raise _ot.OwnerTrustError("only the part of Tacitus that runs as you may mark a run")
    folder = _ot.private_dir() / CHECKED_DIR
    folder.mkdir(mode=0o700, exist_ok=True)
    for old in folder.iterdir():
        try:
            if time.time() - old.lstat().st_mtime > CHECKED_KEEP_S:
                old.unlink()
        except OSError:
            continue   # an old mark that stays holds one ended run to reads
    os.close(os.open(folder / run_id, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600))


def is_checked(run_id: str) -> bool:
    """Whether a run is marked as one that checks a reply. Raises OSError
    when the record gives no answer."""
    if not _RUN_ID_RE.fullmatch(str(run_id or "")):
        return False
    try:
        (_ot.private_dir() / CHECKED_DIR / run_id).lstat()
    except FileNotFoundError:
        return False
    return True


def process_token(kind: str = "tool") -> str:
    """The token this owner process gives to the tools it runs as the
    assistant: one per process, renewed before it runs out. '' when none
    can be kept (the tool then runs with a scheduled run's limits)."""
    now = time.time()
    with _held_lock:
        token, expires, where = _held.get(kind, ("", 0.0, ""))
        try:
            here = str(path())
            if token and where == here and expires - now > TOOL_MARGIN_S:
                return token
            token = start(kind, now=now)
        except Exception as e:
            print(f"owner_runs: no proof for a {kind} run ({str(e)[:120]}); it runs with the limits "
                  f"of a scheduled run", file=sys.stderr)
            return ""
        _held[kind] = (token, now + KINDS[kind], here)
        return token


def env_args(kind: str = "tool") -> list[str]:
    """The run's variable as `env` takes it, [] with no token."""
    token = process_token(kind)
    return [f"{ENV}={token}"] if token else []


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="The proof that the owner's side started a run.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start", help="print a new token for a run")
    s.add_argument("--kind", required=True, choices=sorted(KINDS))
    sub.add_parser("end", help="end the token read from standard input")
    a = p.parse_args(argv)
    try:
        if a.cmd == "start":
            print(start(a.kind))
            return 0
        return 0 if end(sys.stdin.read().strip()) else 1
    except (_ot.OwnerTrustError, OSError) as e:
        print(f"owner_runs: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
