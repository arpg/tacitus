#!/usr/bin/env python3
"""The one-time cleanup of the thread states of conversations imported
from the retired Zulip front end (chat.thread_state, rule 1b).

A thread imported from Zulip keeps Zulip's key (`stream:<id>:topic:...`).
Its work ended with the old front end, so the rules now give it no state
(`none`) until the owner writes in it again. The rules run on each
thread a new message changes, on every thread active in the last
ACTIVE_DAYS and on every thread in Needs you; a state a rule or the model
set before, on an imported thread outside those, stays as it was (a
`working` from the week of the move, say). This command lists those
states and, with --apply, sets each to `none` by rule with the rule's
reason, judged on the thread's newest message, so it stays until a new
message lands. A state the owner set himself (Done, Not done) is never
changed; the list counts it.

Run as the owner. The store is the web chat's (<private_dir>/webchat.sqlite,
or --store); nothing is read from the resident's space.

    imported_threads.py [--apply] [--json] [--store PATH]

A dry run by default: it changes nothing and prints what --apply would do.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The states a cleanup ends: each one says the thread wants something.
OPEN_STATES = ("needs_you", "working", "waiting")


def _ts():
    from chat import thread_state
    return thread_state


def store_path() -> Path:
    import owner_trust
    from chat import WEB_STORE_FILE
    return owner_trust.private_dir() / WEB_STORE_FILE


def _open(path: Path):
    from chat import web_frontend
    if not path.is_file():
        raise FileNotFoundError(f"no web chat store at {path}")
    return web_frontend.WebStore(path)


def plan(store, now: float | None = None) -> dict:
    """What the cleanup would do, read-only: {"change": [{"channel",
    "thread_key", "state", "by"}], "owner": n, "spoken": n, "imported": n}.
    `change` holds each imported thread whose state a rule or the model
    set to one of OPEN_STATES and whose owner has not written in it within
    ACTIVE_DAYS (thread_state.imported_quiet); `owner` counts the ones the
    owner set himself, `spoken` the ones he wrote in lately, `imported`
    every imported thread with a state row."""
    ts = _ts()
    now = time.time() if now is None else float(now)
    out = {"change": [], "owner": 0, "spoken": 0, "imported": 0}
    rows = store._all("SELECT channel, thread_key, state, by FROM thread_state ORDER BY channel, thread_key")
    for r in rows:
        ch, key = str(r["channel"]), str(r["thread_key"])
        if not ts.imported_key(key):
            continue
        out["imported"] += 1
        if r["state"] not in OPEN_STATES:
            continue
        if r["by"] == "owner":
            out["owner"] += 1
            continue
        msgs = store.thread(ch, key, history=True)
        if not ts.imported_quiet(key, msgs, now):
            out["spoken"] += 1
            continue
        out["change"].append({"channel": ch, "thread_key": key, "state": r["state"], "by": r["by"]})
    return out


def apply(store, got: dict) -> int:
    """Set each thread in `got["change"]` to `none` by rule (rule 1b's
    reason), judged on its newest message. The number written."""
    ts = _ts()
    n = 0
    for c in got["change"]:
        seq = store.newest_seq(c["channel"], c["thread_key"])
        if seq is None:
            continue
        store.set_thread_state(c["channel"], c["thread_key"], "none", "rule", ts.IMPORTED_REASON,
                               judged_seq=seq)
        n += 1
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the states (a dry run without it)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--store", default="", help="the web chat store (default: the owner's)")
    a = ap.parse_args(argv)
    try:
        store = _open(Path(a.store) if a.store else store_path())
    except (OSError, ImportError) as e:
        print(f"imported_threads: {e}", file=sys.stderr)
        return 1
    got = plan(store)
    done = apply(store, got) if a.apply else 0
    if a.json:
        print(json.dumps({**got, "applied": a.apply, "written": done}, indent=2))
        return 0
    by_state: dict = {}
    for c in got["change"]:
        by_state[c["state"]] = by_state.get(c["state"], 0) + 1
    words = ", ".join(f"{n} {s}" for s, n in sorted(by_state.items())) or "none"
    print(f"Imported threads with a state: {got['imported']}.")
    print(f"States to end: {len(got['change'])} ({words}).")
    print(f"Left as they are: {got['owner']} set by the owner, {got['spoken']} the owner wrote in lately.")
    if a.apply:
        print(f"Written: {done}.")
    else:
        print("A dry run: nothing changed. Run again with --apply to write them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
