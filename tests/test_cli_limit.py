"""The Claude CLI's usage and rate limits, by their reason
(preprocessor/cli_limit.py): the fields first, the CLI's own limit line
second and only at the start of the answer, the five-hour and the weekly
forms, the reset time when the answer gives one. Made-up answers only."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import cli_limit as C  # noqa: E402


def _envelope(result: str, **extra) -> dict:
    return {"type": "result", "subtype": "success", "is_error": True, "result": result, **extra}


def test_the_weekly_and_the_five_hour_lines_name_their_window_and_reset():
    week = C.classify(parsed=_envelope("You've hit your weekly limit · resets 2am (America/Denver)"))
    assert (week["kind"], week["window"], week["resets"]) == ("usage", "seven_day", "2am (America/Denver)")
    assert C.words(week) == "the weekly usage limit was reached, resets 2am (America/Denver)"
    session = C.classify(parsed=_envelope("You’ve hit your session limit · resets 11am"))
    assert (session["window"], session["resets"]) == ("five_hour", "11am")
    assert C.words(session) == "the five-hour usage limit was reached, resets 11am"
    plain = C.classify(parsed=_envelope("You've hit your usage limit"))
    assert C.words(plain) == "the usage limit was reached"


def test_the_older_line_carries_its_reset_as_epoch_seconds():
    old = C.classify(stdout="Claude AI usage limit reached|1800003600")
    assert old["kind"] == "usage" and old["resets_at"] == 1800003600.0
    assert C.words(old) == "the usage limit was reached, resets 2027-01-15 09:00 UTC"


def test_a_rejected_rate_limit_event_names_the_window_by_its_fields():
    stream = "\n".join(json.dumps(x) for x in (
        {"type": "system", "subtype": "init"},
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour",
                                                         "resetsAt": 1800003600000}},
        _envelope("anything")))
    got = C.classify(stdout=stream)
    assert (got["how"], got["window"], got["resets_at"]) == ("event", "five_hour", 1800003600.0)
    # an event that allows is no limit
    ok = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning",
                                                                     "rateLimitType": "seven_day"}})
    assert C.classify(stdout=ok) is None


def test_an_error_field_is_a_rate_limit_and_a_limit_line_beside_it_names_the_window():
    assert C.classify(parsed={"type": "result", "is_error": True, "api_error_status": 429,
                              "result": "API Error"})["kind"] == "rate"
    assert C.words(C.classify(parsed={"type": "result", "is_error": True, "api_error_type": "rate_limit_error",
                                      "result": "API Error"})) == "the service's rate limit was reached"
    verbose = [{"type": "assistant", "error": "rate_limit", "message": {"content": []}},
               _envelope("You've hit your weekly limit · resets Dec 27, 9am")]
    got = C.classify(parsed=verbose)
    assert (got["kind"], got["window"], got["resets"]) == ("usage", "seven_day", "Dec 27, 9am")


def test_a_reply_that_mentions_a_limit_is_not_one():
    for text in ("Graph hit a rate limit overnight, so two mails wait. You've hit your weekly limit is "
                 "what the CLI says.", ":sunny: *Morning Briefing*\nMicrosoft is rate limiting the mail reads."):
        reply = {"type": "result", "subtype": "success", "is_error": False, "result": text}
        assert C.classify(parsed=reply) is None, text
    assert C.classify(stdout="", stderr="") is None
    assert C.classify(stdout="not json at all") is None
    assert C.classify(parsed={"type": "result", "is_error": True, "result": "Invalid API key"}) is None


def test_the_line_on_stderr_counts_and_what_a_record_keeps_is_checked():
    got = C.classify(stdout="", stderr="You've hit your session limit · resets 4pm\n")
    assert got["window"] == "five_hour"
    kept = C.stored({"kind": "odd", "window": "../x", "resets_at": "nan", "resets": "a\x00b" * 40, "how": "line"})
    assert kept == {"kind": "usage", "window": "", "resets_at": None, "resets": ("a b" * 20)[:60].strip(),
                    "how": "line"}
