#!/usr/bin/env python3
"""Daily digest of changes to the ea-bot stores that steer later runs,
posted to the health channel only on a change (preprocessor/persistence_digest.py
has the watch list and the rules).

The same daily tick then rotates the owner's logs (preprocessor/log_rotate.py):
an append log past its size is copied and truncated, and per-run logs a week
old go into their month's archive. Then it tidies the old scratch files in
the assistant's state and log folders (preprocessor/state_tidy.py): the sweep
runs as the resident, and until the owner turns it on it only reports what
would go. A failure in either never changes the digest's exit.

Cron (owner, daily):  40 6 * * *  python3 /opt/ea-system/scripts/persistence-digest.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "preprocessor"))


def rotate_logs() -> None:
    try:
        import log_rotate
        print("log rotation: " + json.dumps(log_rotate.run(), sort_keys=True))
    except Exception as e:
        print(f"log rotation failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)


def tidy_state() -> None:
    try:
        import state_tidy
        state_tidy.run()
    except Exception as e:
        print(f"state tidy failed: {type(e).__name__}: {str(e)[:200]}", file=sys.stderr)


if __name__ == "__main__":
    import persistence_digest
    rc = persistence_digest.main(sys.argv[1:])
    if not sys.argv[1:]:
        rotate_logs()
        tidy_state()
    sys.exit(rc)
