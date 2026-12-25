#!/usr/bin/env python3
"""Why a hosted model's program gave no answer, in plain words.

A run on a hosted model's own program (Codex, Antigravity) that fails
leaves the program's error: a usage limit, a sign-in that ended, a run
that timed out. Nobody should read that text as it is, in a chat or in
place of a briefing. `kind` names what happened; the chat bot
(chatbot/arms.py) and the scheduled lanes (run-agent.sh) say it in their
own sentence.

A spent limit, a missing sign-in and a missing program are the kinds
that a second run a moment later would meet again: run-agent.sh makes
none. A busy service (too many requests or tokens in one minute) is
another kind: it passes, so it gets the second run.

    hosted_failure.py    the error on stdin; prints `<kind>|<words>`, the
                         words for "... was unavailable (<words>)"
"""
from __future__ import annotations

import re
import sys

LIMIT, BUSY, SIGN_IN, MISSING, PERMISSION, TIMEOUT, OTHER = (
    "limit", "busy", "sign-in", "missing", "permission", "timeout", "error")

# In this order: the first kind with a hint in the error is the answer.
_HINTS = (
    (LIMIT, re.compile(r"usage[ _]limit|weekly limit|session limit|(?<!disk )quota|out of credits"
                       r"|resource_exhausted")),
    (BUSY, re.compile(r"rate[ _]limit|too many requests|\b429\b")),
    (SIGN_IN, re.compile(r"\b401\b|unauthorized|not logged in|\bsign in\b|\blog in again\b|codex login"
                         r"|refresh token|token (?:has|is) expired|authentication required"
                         r"|authentication failed|unauthenticated")),
    (MISSING, re.compile(r"codex not found|command not found|exit 127\b")),
    (PERMISSION, re.compile(r"permission denied")),
    (TIMEOUT, re.compile(r"timed out|print_timeout")),
)
_WORDS = {
    LIMIT: "its usage limit was reached",
    BUSY: "it was too busy",
    SIGN_IN: "its account needs to sign in",
    MISSING: "its program is not installed for the assistant",
    PERMISSION: "it could not open a file it needed",
    TIMEOUT: "it did not finish in time",
    OTHER: "it stopped with an error that the run log has",
}
# "... or try again at 5:05 PM.", "Please try again in 3 days 2 hours.",
# "try again in 2.5 hours". A match ends where a word or a number ends, so
# a form that it does not know gives no time.
_AGAIN = re.compile(r"try again (at|in) ([A-Za-z0-9](?:[A-Za-z0-9:, ]|(?<=\d)\.(?=\d)){1,40})(?!\w|[^\s\w]\w)", re.I)
TAIL = 600      # the error is the last thing a run writes


def kind(error: str) -> str:
    text = str(error or "").lower()
    return next((k for k, hint in _HINTS if hint.search(text)), OTHER)


def words(error: str) -> str:
    """The reason in plain words; for a spent limit, with the time the program
    named. Never the error's own text."""
    k = kind(error)
    again = _AGAIN.search(str(error or "")) if k == LIMIT else None
    return _WORDS[k] + (f", try again {again.group(1).lower()} {again.group(2).strip(' ,')}" if again else "")


def main() -> int:
    text = sys.stdin.read()[-TAIL:]
    print(f"{kind(text)}|{words(text)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
