#!/usr/bin/env python3
"""coreutils `timeout` for a host that has none (macOS ships no `timeout`).

    python3 scripts/run-bounded.py SECONDS COMMAND [ARG...]

Runs COMMAND with this process's standard input, output and error. When it
ends first, exits with its status (128+N when signal N ended it). When
SECONDS pass first, it sends the command SIGTERM, then SIGKILL if it is
still running 10 seconds later, and exits 124, as `timeout` does. A TERM,
INT or HUP sent to this process is passed on to the command. SECONDS is a
number with an optional s, m, h or d suffix. Exit 125 for a bad duration,
126 for a command that cannot run, 127 for one that does not exist.

run-plugin.sh uses it where `timeout` is missing; its 124 check is the
same either way. Standard library only.
"""
from __future__ import annotations

import signal
import subprocess
import sys

TIMED_OUT = 124
KILL_AFTER_S = 10.0
UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def seconds(text: str) -> float:
    """The duration `timeout` takes: a number and an optional unit."""
    unit = text[-1:] if text[-1:] in UNITS else ""
    value = float(text[:-1] if unit else text)
    if value < 0:
        raise ValueError(text)
    return value * UNITS.get(unit, 1)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: run-bounded.py SECONDS COMMAND [ARG...]", file=sys.stderr)
        return 125
    try:
        limit = seconds(argv[0])
    except ValueError:
        print(f"run-bounded.py: not a duration: {argv[0]!r}", file=sys.stderr)
        return 125
    try:
        proc = subprocess.Popen(argv[1:])
    except FileNotFoundError:
        print(f"run-bounded.py: {argv[1]}: command not found", file=sys.stderr)
        return 127
    except OSError as e:
        print(f"run-bounded.py: {argv[1]}: {e.strerror or e}", file=sys.stderr)
        return 126

    def forward(signum, _frame):
        try:
            proc.send_signal(signum)
        except OSError:
            pass

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward)
    try:
        rc = proc.wait(timeout=limit or None)
    except subprocess.TimeoutExpired:
        forward(signal.SIGTERM, None)
        try:
            proc.wait(timeout=KILL_AFTER_S)
        except subprocess.TimeoutExpired:
            forward(signal.SIGKILL, None)
            proc.wait()
        return TIMED_OUT
    return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
