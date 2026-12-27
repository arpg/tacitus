#!/usr/bin/env python3
"""Whether the assistant's Antigravity is signed in, from what its last run
said. The program has no question for it, so nothing is asked: every run of
it that ends (a chat turn, the test turn and the network check of
antigravity_turn.py) is handed to `note`, and an owner process keeps which
of two things it said and when, in `antigravity-runs.json` (the owner's own
log folder). A spent limit, a busy service and a time-out say nothing about
a sign-in (hosted_failure.kind) and change nothing.
"""
from __future__ import annotations

import json
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_login import SIGNED_IN, SIGNED_OUT, UNKNOWN  # noqa: E402

RECORD = "antigravity-runs.json"


def _path() -> Path:
    import log_paths
    return log_paths.owner_log(RECORD)


def note(answered: bool, error: str) -> None:
    """Keep what one run says of the sign-in. In an owner process alone;
    never raises, since a record is no reason to lose an answer."""
    try:
        import hosted_failure as hf
        import owner_trust
        says = SIGNED_IN if answered else SIGNED_OUT if hf.kind(error) == hf.SIGN_IN else ""
        if says and owner_trust.is_owner_process():
            at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            owner_trust.update_owner_file(_path(), lambda _old: json.dumps({"sign_in": says, "at": at}) + "\n")
    except Exception as e:
        print(f"[antigravity_login] the run's result was not kept: {type(e).__name__}", file=sys.stderr)


def state() -> str:
    """SIGNED_IN, SIGNED_OUT, or UNKNOWN while no run has said it."""
    import owner_trust
    try:
        says = json.loads(owner_trust.read_owner_file(_path())).get("sign_in")
    except (OSError, ValueError, AttributeError, owner_trust.OwnerTrustError):
        return UNKNOWN
    return says if says in (SIGNED_IN, SIGNED_OUT) else UNKNOWN


def sign_in_command() -> str:
    """The step at the computer: the program asks for the sign-in when it
    starts. Without sudo's -n: the person is there to give the password."""
    import codex_harness
    return "cd / && " + shlex.join([a for a in codex_harness._bot_env() if a != "-n"] + ["agy"])
