#!/usr/bin/env python3
"""The invite a confirming reply leaves, offered on its Send card
(preprocessor/invite_offer.py) and the bot's glue around it.

What must hold: only a reply that takes one of their offered times, or
confirms the time they took from the owner's offer, gets the offer; the
event invites the reply's To line and nobody else; an invite that exists
or waits, or one they said they send, means no offer; the card has one
button whose value names the draft alone; a tap stages the event for the
Create card and never creates it; the sweep takes the button away."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(1, str(REPO))
_TMP = tempfile.mkdtemp(prefix="ea-test-invite-offer-")
os.environ.setdefault("EA_DIR", str(Path(_TMP) / "ea"))
(Path(os.environ["EA_DIR"]) / "config").mkdir(parents=True, exist_ok=True)

import calendar_people as cp  # noqa: E402
import invite_offer as io  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
OWNER = "robin.vale@example.edu"
SAM = "sam.okafor@example.org"
LEE = "lee.marsh@example.org"
CTX = {"addrs": {OWNER}, "first": "Robin", "tz": "America/Denver", "default_minutes": 30}
NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)      # Sat Dec 5, 11:00 AM MT


class _Clock:
    """The time module with its wall clock held at NOW: the store keeps
    and drops offers by the wall clock, and these cases are dated."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def time() -> float:
        return NOW.timestamp()


@pytest.fixture(autouse=True)
def _dated_clock(monkeypatch):
    monkeypatch.setattr(io, "time", _Clock())


def _msg(frm, text, sent, *, name="Sam Okafor", to=(OWNER,), cc=(), subject="Coffee chat"):
    return {"from": {"name": name if frm != OWNER else "Robin Vale", "address": frm},
            "to": list(to), "cc": list(cc), "sent": sent, "subject": subject, "text": text}


OFFER = _msg(SAM, "Hi Robin, could we meet Tue Dec 8 at 2pm or Wed Dec 9 at 3:30pm? Either works.",
             "2026-12-04T17:00:00Z")


def _thread(*msgs):
    return {"conversation_id": "conv-1", "messages": list(msgs)}


def _plan(text, *msgs, to=f"Sam Okafor <{SAM}>", **kw):
    return io.plan({"to": to, "subject": "RE: Coffee chat", "text": text},
                   _thread(*(msgs or (OFFER,))), CTX, now=NOW, **kw)


# ── what counts as a confirming reply ─────────────────────────────────

def test_a_reply_that_takes_one_of_their_times_is_one():
    for text, start in [("Tuesday at 2 works for me. See you then!", "2026-12-08T14:00:00-07:00"),
                        ("Tue Dec 8 at 2pm works great.", "2026-12-08T14:00:00-07:00"),
                        ("Wednesday works.", "2026-12-09T15:30:00-07:00"),
                        ("I can't do Tuesday, but Wednesday at 3:30 is great.", "2026-12-09T15:30:00-07:00")]:
        got = _plan(text)
        assert got.get("case") == "took", (text, got)
        ev = got["event"]
        assert ev["start"] == start and ev["attendees"] == SAM, (text, ev)
        assert ev["subject"] == "Coffee chat" and ev["online"] is True
        assert ev["conversation_id"] == "conv-1" and ev["source"] == io.SOURCE
        assert (datetime.fromisoformat(ev["end"]) - datetime.fromisoformat(ev["start"])) == timedelta(minutes=30)


def test_a_reply_that_takes_no_one_time_is_not():
    cases = {
        "Either works.": "none of their times",
        "Tuesday at 2 or Wednesday at 3:30 both work.": "several",
        "Thursday Dec 10 at 10am works better for me.": "did not offer",
        "Tuesday at 2 probably works.": "plain yes",
        "Thanks, I will look out for your invite. Tuesday at 2 works.": "asks them",
        "Please send me an invite for Tuesday at 2.": "asks them",
        "I'm traveling Tuesday.": "none of their times",
    }
    for text, why in cases.items():
        got = _plan(text)
        assert "event" not in got and why in got["why"], (text, got)


def test_a_reply_that_only_limits_the_start_offers_no_invite():
    theirs = _msg(SAM, "I have Tue Dec 29, 1:00-4:00 PM or Wed Dec 30, 9:00-11:00 AM.", "2026-12-04T17:00:00Z")
    assert _plan("Tuesday after 2 PM works.", theirs)["why"] == "The reply limits the start and does not name it."
    assert _plan("Tuesday at 2 PM works.", theirs)["event"]["start"] == "2026-12-29T14:00:00-07:00"


def test_one_offered_time_is_taken_by_a_plain_yes():
    one = _msg(SAM, "Would Thu Dec 10 at 9am work for a quick call?", "2026-12-04T17:00:00Z")
    got = _plan("That works for me.", one)
    assert got["event"]["start"] == "2026-12-10T09:00:00-07:00"
    assert "event" not in _plan("Thanks for the note.", one)


def test_a_reply_that_sets_one_time_itself_is_one():
    """Their message asks to meet with no time, or there is none from them:
    a reply that sets one time in a sentence that is no question ("let's",
    "see you", or "I'll send an invite") is one; a time it only mentions
    beside a "works" or a "great" is not."""
    ask = _msg(SAM, "Happy to meet next week to go over the draft.", "2026-12-04T17:00:00Z")
    got = _plan("Let's do Tue Dec 8 at 2pm. Talk soon.", ask)
    assert got["case"] == "set" and got["event"]["start"] == "2026-12-08T14:00:00-07:00"
    assert _plan("I'll send an invite for Tue Dec 8 at 2pm.", ask)["case"] == "set"
    for text in ("Tue Dec 8 at 2pm works.", "How about Tue Dec 8 at 2pm? Let's see.",
                 "Let's do Tue Dec 8 at 2pm or Wed Dec 9 at 3pm."):
        assert "sets no one time" in _plan(text, ask).get("why", ""), text
    mine = _msg(OWNER, "Hi Sam, a note before we meet.", "2026-12-04T16:00:00Z", to=(SAM,))
    assert _plan("I'll send you a calendar invite for Wed Dec 9 at 3pm.", mine)["case"] == "set"
    assert "sets no one time" in _plan("My talk is Thu Dec 10 at 10:05am, great to see you there.", mine)["why"]


def test_a_time_named_beside_the_yes_is_a_counter():
    one = _msg(SAM, "Would Thu Dec 10 at 9am work for a quick call?", "2026-12-04T17:00:00Z")
    assert "did not offer" in _plan("Sounds good. I am free Fri Dec 11 at 9am instead.", one)["why"] or \
        "plain yes" in _plan("Sounds good. I am free Fri Dec 11 at 9am instead.", one)["why"]
    assert "did not offer" in _plan("Sounds good. I am free Fri Dec 11 at 9am.", one)["why"]


def test_the_confirmation_of_the_time_they_took_from_his_offer_is_one():
    mine = _msg(OWNER, "I could do Mon Dec 7 at 10am or Tue Dec 8 at 1pm.", "2026-12-03T16:00:00Z",
                to=(SAM,))
    took = _msg(SAM, "Monday at 10 is perfect.", "2026-12-04T17:00:00Z")
    took["text"] = "Mon Dec 7 at 10am is perfect."
    got = _plan("Great, talk then!", mine, took)
    assert got["case"] == "agreed" and got["event"]["start"] == "2026-12-07T10:00:00-07:00"
    assert "event" not in _plan("Sorry, that no longer works.", mine, took)
    assert "another time" in _plan("Could we do Wed Dec 9 at 2pm instead?", mine, took).get("why", "") \
        or "plain yes" in _plan("Could we do Wed Dec 9 at 2pm instead?", mine, took).get("why", "")
    # A weekday names the time they took, also when it is weeks ahead.
    mine["text"], took["text"] = "I could do Tue Dec 29 at 2:15 PM.", "Tue Dec 29 at 2:15 PM is perfect."
    assert _plan("Great, see you Tuesday at 2:15 PM!", mine, took)["event"]["start"] == "2026-12-29T14:15:00-07:00"
    assert _plan("Great, see you Tuesday at 3 PM!", mine, took)["why"] == "The reply names another time."
    assert _plan("Great, see you at 3:15 PM!", mine, took)["why"] == "The reply names another time."
    # A record's "confirmation" with no offer of his is no acceptance.
    alone = _msg(SAM, "Confirmed, thanks!", "2026-12-04T17:00:00Z")
    rec = {"scheduling": "confirmation", "offered_times": ["2026-12-07T10:00:00"],
           "last_inbound": "2026-12-04T17:00:00Z"}
    assert "event" not in _plan("Great, talk then!", alone, record=rec)


@pytest.mark.parametrize("day", ["Dec 8", "Dec 29"])
@pytest.mark.parametrize("took, reply, start", [
    ("Tuesday after 2 PM works.", "Great, see you Tuesday!", "They limited the start, and the reply does not name it."),
    ("Tuesday after 2 PM works.", "Great, see you Tuesday at 2:30 PM!", "14:30"),
    ("Tuesday works after 2:30.", "Great, see you at 3.", "15:00"),
    ("Tuesday after 2 PM works.", "Great, Tuesday after 2 PM works.", "The reply limits the start and does not name it."),
    ("Tuesday after 2 PM works.", "Perfect, 1 PM on Tuesday then.", "The reply names another time."),
    ("Tuesday between 2 and 3 PM works.", "See you Tuesday at 2:45 PM.", "The reply names another time."),
    ("Tuesday before 3 PM works.", "See you Tuesday at 1:30 PM.", "13:30"),
    ("Tuesday before 3 PM works.", "See you Tuesday at 3:15 PM.", "The reply names another time."),
    ("Tuesday works. After 2 PM would be ideal.", "Great, see you Tuesday!",
     "They limited the start, and the reply does not name it."),
    ("Tuesday works. After 2 PM would be ideal.", "Great, see you Tuesday at 2:30 PM!", "14:30"),
    ("Tuesday works.", "Great, see you Tuesday!", "13:00"),
    ("Tuesday works.", "Great, see you Tuesday at 2:30 PM!", "14:30"),
    ("Tuesday works.", "Great, see you {day} at 2:30 PM!", "14:30"),
    ("Tuesday works.", "Great, see you Tuesday at 2 PM or Tuesday at 3 PM!", "The reply names another time."),
    ("Tuesday works.", "Great, see you Tuesday at 5 PM!", "The reply names another time."),
    ("Tuesday at 2:30 PM works.", "Great, see you Tuesday!", "14:30"),
    ("Tuesday at 2:30 PM works.", "Great, see you then, I must leave by 4 PM!", "14:30"),
    ("Tuesday at 2:30 PM works.", "Great, see you Tuesday! My office opens at 9 AM.", "14:30"),
    ("Tuesday at 2:30 PM works.", "Great, see you Tuesday at 3 PM!", "The reply names another time.")])
def test_the_reply_names_the_start_in_the_window_they_took(day, took, reply, start):
    """They took a window, with or without a limit: the invite starts when
    the owner's reply says, never outside the limit."""
    mine = _msg(OWNER, f"A 30-minute call? I have Tue {day}, 1:00-4:00 PM or Wed Dec 30, 9:00-11:00 AM.",
                "2026-12-03T16:00:00Z", to=(SAM,))
    got = _plan(reply.format(day=day), mine, _msg(SAM, took, "2026-12-04T17:00:00Z"))
    if ":" in start:
        assert got["event"]["start"][11:16] == start and got["event"]["start"][:10] == f"2026-12-{int(day[4:]):02d}"
    else:
        assert got["why"] == start


def test_the_record_adds_their_times_or_their_acceptance():
    vague = _msg(SAM, "Any of the times in the attached grid work.", "2026-12-04T17:00:00Z")
    rec = {"scheduling": "proposes-times", "offered_times": ["2026-12-08T14:00:00"],
           "last_inbound": "2026-12-04T17:00:00Z"}
    assert _plan("Tuesday at 2 works.", vague, record=rec)["event"]["start"] == "2026-12-08T14:00:00-07:00"
    assert "event" not in _plan("Tuesday at 2 works.", vague, record=dict(rec, last_inbound="2026-12-01T00:00"))
    mine = _msg(OWNER, "I could do Mon Dec 7 at 10am or Tue Dec 8 at 1pm.", "2026-12-03T16:00:00Z", to=(SAM,))
    ok = _msg(SAM, "The first one, thanks.", "2026-12-04T17:00:00Z")
    rec = {"scheduling": "confirmation", "offered_times": ["2026-12-07T10:00:00"],
           "last_inbound": "2026-12-04T17:00:00Z"}
    got = _plan("Great, see you then.", mine, ok, record=rec)
    assert got["case"] == "agreed" and got["event"]["start"] == "2026-12-07T10:00:00-07:00"


def test_they_send_the_invite_or_it_exists_already():
    says = _msg(SAM, "Could we meet Tue Dec 8 at 2pm or Wed Dec 9 at 3:30pm? I'll send a calendar invite.",
                "2026-12-04T17:00:00Z")
    assert "they send" in _plan("Tuesday at 2 works.", says)["why"]
    # his own word takes it over
    assert _plan("Tuesday at 2 works. I'll send an invite.", says)["event"]
    accepted = _msg(SAM, "", "2026-12-04T18:00:00Z", subject="Accepted: Coffee chat")
    assert "invite exists" in _plan("Tuesday at 2 works.", OFFER, accepted)["why"]


@pytest.mark.parametrize("reply", [
    "Tuesday at 2 PM your time works.", "Tue Dec 8 at 2 PM your time works.", "2 PM your time works.",
    "Tuesday at 2 PM London time works.", "Tue Dec 8 at 2 PM works if we can use Zoom.", "Does Tue Dec 8 at 2 PM work?",
    "Tuesday morning works."])
def test_the_owners_reply_on_their_clock_or_with_a_doubt_takes_nothing(reply):
    assert "event" not in _plan(reply)


@pytest.mark.parametrize("reply", [
    "Tuesday at 2 PM my time works.", "Tue Dec 8 at 2 PM my time (4 PM your time) works.", "2 PM my time works.",
    "Tuesday afternoon works."])
def test_the_owners_own_clock_takes_their_time(reply):
    assert _plan(reply)["event"]["start"] == "2026-12-08T14:00:00-07:00"


def test_a_confirming_reply_on_their_clock_leaves_the_invite_to_the_owner():
    mine = _msg(OWNER, "Would Tue Dec 29 at 2:15 PM or Wed Dec 30 at 10:15 AM work?", "2026-12-03T17:00:00Z")
    took = _msg(SAM, "Tuesday at 2:15 PM your time works.", "2026-12-04T17:00:00Z")
    assert _plan("Great, see you Tuesday at 2:15 PM!", mine, took)["event"]["start"] == "2026-12-29T14:15:00-07:00"
    assert "another clock" in _plan("Great, see you Tuesday at 4:15 PM your time!", mine, took)["why"]


# The offer on Thu Nov 19, their answer on Fri Nov 20: Tue Dec 1 is the second Tuesday.
ANSWERED_AT = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
DEC_1 = "2026-12-01T14:15:00-07:00"


def _answered(own, their, *, record=False, offer="Would Tue Dec 1 at 2:15 PM or Wed Dec 2 at 10:15 AM MT work?"):
    msgs = ([_msg(OWNER, offer, "2026-11-19T18:00:00Z")] if offer else []) + [_msg(SAM, their, "2026-11-20T15:00:00Z")]
    rec = {"scheduling": "confirmation", "last_inbound": "2026-11-20T15:00:00Z", "offered_times": ["2026-12-01T14:15"]}
    got = io.plan({"to": f"Sam Okafor <{SAM}>", "subject": "RE: Coffee chat", "text": own}, _thread(*msgs), CTX,
                  now=ANSWERED_AT, **({"record": rec} if record else {}))
    return got["event"]["start"] if got.get("event") else None


@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("own", ["Zoom is fine. See you Tuesday at 2:15 PM.", "Great, see you then!"])
@pytest.mark.parametrize("their", ["2:15 PM works if we can use Zoom.", "Tuesday afternoon works.", "Tuesday morning works.",
                                   "Tue Dec 1 at 2:15 PM works if we can use Zoom."])
def test_the_owners_plain_yes_settles_their_doubt_on_the_offered_date(their, own, record):
    """The day he names is the offered one, not the next day of that name."""
    assert _answered(own, their, record=record) == DEC_1


@pytest.mark.parametrize("record", [False, True])
@pytest.mark.parametrize("own", ["OK, no problem.", "Ok, let's find another time.", "Great, see you then!"])
@pytest.mark.parametrize("their", ["Tue Dec 1 at 2:15 PM does not work.", "2:15 PM does not work for me.", "Tuesday does not work.",
                                   "Tue Dec 1 at 2:15 PM my time works.", "Does Tue Dec 1 at 2:15 PM still work?",
                                   "2:15 PM might work, a bit later is easier."])
def test_the_owners_yes_never_takes_a_time_they_refused_or_named_on_their_clock(their, own, record):
    assert _answered(own, their, record=record) is None


FOUR = "Tuesday at 4 PM works. Wednesday works only if I can leave early."
TWO_TO_FOUR = "Would Tue Dec 1, 2-4 PM or Wed Dec 2, 10-11 AM MT work?"


@pytest.mark.parametrize("their, own, start", [
    ("Tue Dec 1 at 2:15 PM is hard, sorry. Tuesday at 4 works.", "Great, see you Tuesday!", None),
    (FOUR, "Great, see you Tuesday!", None), (FOUR, "Great, see you then!", None),
    ("How about Tuesday at 4? Wednesday works only if I can leave early.", "Great, see you Tuesday!", None),
    ("Tue Dec 1 at 2:15 PM my time works.", "Great, see you Tuesday!", None),
    # his words name his own hour, or a day that their other hour is not on
    (FOUR, "See you Tuesday at 2:15 PM!", DEC_1), (FOUR, "Great, see you Wednesday!", "2026-12-02T10:15:00-07:00"),
    ("Tuesday at 4 does not work. Wednesday works only if I can leave early.", "Great, see you then!", "2026-12-02T10:15:00-07:00"),
    ("Tuesday after 2 PM works.", "Great, see you then!", DEC_1), ("Tuesday after 2 PM works.", "See you Tuesday at 4 PM!", None),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom. Could you review the form by Friday at 5 PM?", "Great, see you then!", DEC_1)])
def test_a_yes_with_no_clock_takes_no_offered_time_beside_their_other_hour(their, own, start):
    assert _answered(own, their) == start


HARD = "Tue Dec 1 at 2:15 PM is hard, sorry. "


@pytest.mark.parametrize("offer", ["Would Tue Dec 1 at 2:15 PM or Wed Dec 2 at 10:15 AM MT work?", "Would Tue Dec 1 at 2:15 PM MT work?"])
@pytest.mark.parametrize("their", [
    # the refused clock alone, with its day, on either side of the hour they give
    "2:15 PM is hard, sorry. Tuesday at 4 works.", "Tuesday at 2:15 PM is hard, sorry. Tuesday at 4 works.",
    "2:15 PM is hard on Tuesday, sorry. Tuesday at 4 works.", "Tuesday at 4 works, 2:15 PM is hard.",
    # however they write the other hour, or none
    HARD + "4 works.", HARD + "4 o'clock works.", HARD + "Tuesday at four works.", HARD + "Could we do 4?",
    HARD + "Tuesday evening works.", HARD + "Monday at 4 works.", HARD + "I'm not free until 4 on Tuesday.",
    # a clock that is no time to meet, or a yes to the other day
    "Tue Dec 1 at 2:15 PM won't work, my class starts at 2 PM.", "Tue Dec 1 at 2:15 PM won't work. My class ends at 4 PM.",
    HARD + "I pick up my kids at 3 PM.", "Tue Dec 1 at 2:15 PM does not work. I leave for the airport at 1 PM.",
    HARD + "I teach until 4 PM.", "Tue Dec 1 at 2:15 PM does not work. The office closes at 5 PM.",
    "Sorry, I can't make Tue Dec 1 at 2:15 PM. Could you send the draft by Friday, 5 PM?",
    HARD + "Wednesday at 10:15 works.", HARD + "Wednesday at 3 PM works better.", HARD + "Wednesday after 10 AM works too.",
    HARD + "I am free from 9 AM."])
def test_a_yes_with_no_clock_never_takes_the_time_they_refuse(their, offer):
    for own in ("Great, see you Tuesday!", "Great, see you then!", "Sounds good, thanks.", "OK, no problem, thanks."):
        assert _answered(own, their, offer=offer) is None, own


@pytest.mark.parametrize("their", [
    "Why don't we meet Tue Dec 8 at 2 PM? Wed Dec 9 at 3 PM also works.", "Can't we do Tue Dec 8 at 2 PM? Wed Dec 9 at 3 PM also works.",
    "If Tue Dec 8 at 2 PM does not work, how about Wed Dec 9 at 3 PM?",
    "Tue Dec 8 at 2 PM is not a bad time for me. Wed Dec 9 at 3 PM also works.",
    "I am never busy Tue Dec 8 at 2 PM. Wed Dec 9 at 3 PM also works.", "I have no meetings Tue Dec 8 at 2 PM or Wed Dec 9 at 3 PM."])
def test_a_no_word_beside_a_time_they_propose_leaves_both_times(their):
    assert _answered("Tuesday works. See you then!", their, offer=None) == "2026-12-08T14:00:00-07:00"
    assert _answered("Wednesday works. See you then!", their, offer=None) == "2026-12-09T15:00:00-07:00"
    assert _answered("That works, see you then!", their, offer=None) is None


@pytest.mark.parametrize("their", [
    "Tuesday works. Could you send the form by 4?", "Tue Dec 1 at 2:15 PM works. Could you send the form by 4?",
    "Tue Dec 1 at 2:15 PM works. Could you review the form by 5?", "Tue Dec 1 at 2:15 PM works. Please confirm by 5.",
    "Tuesday works. Please confirm by 5.", "Tuesday works, I teach until 1.", "Tuesday works, my class runs until 2.",
    "Tue Dec 1 at 2:15 PM works. No more than 4 people, fewer than 6.", "Tuesday works. The count went up by 5."])
def test_a_bare_number_beside_their_yes_is_no_other_hour(their):
    assert [_answered(own, their) for own in ("Great, see you then!", "Great, see you Tuesday!")] == [DEC_1, DEC_1]


@pytest.mark.parametrize("offer, their, start", [
    *(("Would Tue Dec 1, 2-4 PM MT work?", f"Tuesday {limit} works.", "2026-12-01T14:00:00-07:00") for limit in ("after 1", "after 2", "before 4")),
    *(("Would Tue Dec 1, 9 AM-12 PM MT work?", f"Tuesday {limit} works.", "2026-12-01T09:00:00-07:00") for limit in ("before 3", "until 3")),
    ("Would Tue Dec 1, 9 AM-12 PM MT work?", "Tuesday after 3 works.", None),
    ("Would Tue Dec 1, 2-4 PM MT work?", "10 AM works. Any time after 9 is fine.", None),
    *((f"Would Tue Dec 1 at {at} AM MT work?", f"Tuesday {limit} 7 works.", f"2026-12-01T{at:0>5}:00-07:00")
      for at in ("8:15", "10:15") for limit in ("after", "from"))])
def test_a_limit_with_a_bare_hour_keeps_the_offered_time_inside_it(offer, their, start):
    assert _answered("Great, see you Tuesday!", their, offer=offer) == start


@pytest.mark.parametrize("their, day, start", [
    # two times they say yes to, one inside a limit or for one way to meet: his day says which
    *((their, day, start) for their in (
        "Tuesday after 2 PM works. Wednesday works too.", "Tuesday works. Wednesday after 10 AM works too.",
        "Any time after 2 PM on Tuesday is fine. Wednesday is also good.", "Tuesday works, only on Zoom. Wednesday works too.")
      for day, start in (("Tuesday", DEC_1), ("Wednesday", "2026-12-02T10:15:00-07:00"), ("then", None))),
    # a condition on one day leaves the plain yes to the other
    ("Tuesday works if I can move a class, only on Zoom. Wednesday works.", "then", "2026-12-02T10:15:00-07:00"),
    # two doubted days stay open as well
    *((their, day, start) for their in (
        "2:15 PM works, only on Zoom. Wednesday after 9 works.", "Tuesday works, only on Zoom. Wednesday after 9 works too.",
        "Tuesday might work. Wednesday works, only on Zoom.")
      for day, start in (("Tuesday", DEC_1), ("Wednesday", "2026-12-02T10:15:00-07:00"), ("then", None))),
    # a limit on one day says nothing about the other
    ("Tuesday after 2 PM works.", "Wednesday", None), ("Tuesday between 2 and 4 PM works.", "Wednesday", None),
    ("Tuesday after 2:15 PM works.", "Wednesday", None), ("Tuesday after 4 works.", "Tuesday", None),
    # both times refused, or another hour asked for
    ("Tue Dec 1 at 2:15 PM is hard and Wed Dec 2 at 10:15 AM is hard too. How about Tuesday at 4?", "Tuesday", None),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom. Why not Tuesday at 4?", "Tuesday", None),
    # what they refuse, or cannot be at, is no hour they give
    ("Tue Dec 1 at 2:15 PM works if I can skip the 4 PM seminar.", "then", DEC_1),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom.\n\n> Would Tuesday at 4 PM work?", "then", DEC_1)])
def test_his_short_yes_takes_the_day_he_names_of_the_times_they_leave_open(their, day, start):
    assert _answered(f"Great, see you {day}!", their) == start


def test_the_hour_he_names_stands_though_they_said_it_is_hard():
    both = "Tue Dec 1 at 2:15 PM is hard and Wed Dec 2 at 10:15 AM is hard too. How about Tuesday at 4?"
    assert _answered("See you Tuesday at 2:15 PM!", both) == DEC_1


@pytest.mark.parametrize("their, start", [
    ("Tuesday after 3 works if we can use Zoom.", None),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom. Tuesday at 3 works too.", None),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom. How about Tuesday at 3?", None),
    ("Tue Dec 1 at 2:15 PM works if we can use Zoom. Tuesday at 5 works too.", None),
    ("Tuesday at 3 works if we can use Zoom.", "2026-12-01T15:00:00-07:00"), ("Tue Dec 1 at 2:15 PM works if we can use Zoom.", DEC_1),
    ("Tue Dec 1 at 14:15 works if we can use Zoom.", DEC_1), ("Tue Dec 1, 2:15-2:45 PM works if we can use Zoom.", DEC_1),
    ("Tue Dec 1 at 2:15 PM works, only on Zoom.", DEC_1),
    ("Tuesday 2-4 PM works if we can use Zoom.", "2026-12-01T14:00:00-07:00"),
    ("Tuesday works if we can use Zoom.", "2026-12-01T14:00:00-07:00")])
def test_an_hour_they_name_inside_his_window_is_the_start(their, start):
    assert [_answered(own, their, offer=TWO_TO_FOUR) for own in ("Great, see you Tuesday!", "Great, see you then!")] == [start, start]
    assert _answered("See you Tuesday at 3 PM!", their, offer=TWO_TO_FOUR) == "2026-12-01T15:00:00-07:00"


@pytest.mark.parametrize("their, own, start", [
    # both times: his words say which one
    *((their, own, start) for their in ("Tuesday or Wednesday works.", "Tuesday and Wednesday both work.", "Both work for me.",
                                        "Either works for me.")
      for own, start in (("Great, see you Tuesday!", DEC_1), ("Great, see you Wednesday!", "2026-12-02T10:15:00-07:00"),
                         ("Great, see you then!", None))),
    # the clock of a limit is no start
    ("Tuesday after 3 PM works.", "Great, see you Tuesday!", None), ("Tuesday after 3 PM works.", "Great, see you then!", None),
    ("Tuesday works, my class runs until 2 PM.", "Great, see you Tuesday!", None),
    ("Tuesday after 3 PM works.", "See you Tuesday at 3:30 PM!", None)])
def test_his_yes_after_both_times_or_a_limit(their, own, start):
    assert _answered(own, their) == start


NOV_24 = "2026-11-24T14:00:00-07:00"


@pytest.mark.parametrize("their", ["How about Tuesday at 2 PM or Wednesday after 1 PM?", "I'm free Tuesday at 2pm or Wednesday after 1pm.",
                                   "Are you free Tuesday at 2 PM or Wednesday before noon?", "Are you free Tue Nov 24 at 2 PM or Wed Nov 25 until 3 PM?",
                                   "I'm free Tuesday at 2 PM or any time Wednesday.", "Would Tuesday at 2 PM work? Otherwise any time Thursday."])
def test_a_clock_on_one_day_and_open_hours_on_another_are_two_offers(their):
    """His words say which day: a yes to neither gives no invite."""
    assert [_answered(own, their, offer="") for own in ("Great, see you then!", "Yes, that works.")] == [None, None]
    assert [_answered(own, their, offer="") for own in ("Great, see you Tuesday!", "Tuesday at 2 PM works for me.")] == [NOV_24, NOV_24]
    assert _answered("Great, see you Wednesday!", their, offer="") is None


@pytest.mark.parametrize("own", ["Great, see you then!", "Great, see you Tuesday!"])
@pytest.mark.parametrize("their", ["How about Tuesday at 2 PM? Please reply by 5 PM Monday.",
                                   "Tuesday at 2 PM works for me. Let me know by 5 PM Monday."])
def test_a_day_to_reply_by_is_no_second_offer(their, own):
    assert _answered(own, their, offer="") == NOV_24


@pytest.mark.parametrize("their", ["Are you free Tuesday after 2 PM?", "Are you free Tuesday from 2 PM?"])
def test_his_clock_inside_their_limit_sets_the_time(their):
    assert _answered("Tuesday at 2 PM works for me.", their, offer="") == NOV_24
    assert _answered("Great, see you Tuesday!", their, offer="") is None


@pytest.mark.parametrize("their", ["Tuesday at 2:15pm works.", "Yes, 2:15pm works."])
def test_a_clock_with_no_space_is_the_offered_one(their):
    assert [_answered(own, their) for own in ("Great, see you Tuesday!", "Great, see you then!")] == [DEC_1, DEC_1]


def test_a_limit_from_them_alone_offers_no_start_and_a_range_does():
    assert _answered("Great, see you Tuesday!", "Would Tuesday after 3 PM work?", offer="") is None
    assert _answered("Great, see you Tuesday!", "Tuesday between 2 and 4 PM works.", offer="") == "2026-11-24T14:00:00-07:00"


@pytest.mark.parametrize("their, hour", [
    ("Could we meet Tue Dec 1 at 2 PM or after 4 PM?", 14), ("Could we meet Tue Dec 1 at 10 AM or after 3 PM?", 10),
    ("Could we meet Tue Dec 1 at 11 AM or before 9 AM?", 11)])
def test_a_time_beside_a_limit_is_the_start_when_he_names_it(their, hour):
    """His yes to the day may mean either; the hour of the limit is none."""
    for own in ("Great, see you Tuesday!", "That works, see you then!", "Tuesday works for me.", "Yes, that works. Wednesday I fly out."):
        assert _answered(own, their, offer="") is None
    assert _answered(f"See you Tuesday at {hour % 12 or 12} {'PM' if hour > 11 else 'AM'}!", their, offer="") == f"2026-12-01T{hour}:00:00-07:00"


@pytest.mark.parametrize("their", [
    "Could we meet Tue Dec 1 from 2 PM for an hour?", "Could we meet Tue Dec 1, starting at 2 PM, for 45 minutes?",
    "Are you free Tue Dec 1 from 2 until 3 PM?", "Are you free Tue Dec 1 from 2:00pm till 3:00pm?",
    "Are you free Tue Dec 1 at 2 PM? I am in class after 4 PM.", "Are you free Tue Dec 1 at 2 PM, as my class starts after 3 PM?"])
def test_a_start_with_a_length_or_an_end_is_a_start(their):
    for own in ("See you Tuesday at 2 PM!", "Great, see you Tuesday!", "Tue Dec 1 at 2 PM works for me."):
        assert _answered(own, their, offer="") == "2026-12-01T14:00:00-07:00"


@pytest.mark.parametrize("own, start", [
    ("See you Tuesday at 2 PM!", "2026-12-01T14:00:00-07:00"), ("Tue Dec 1 at 2 PM works for me.", "2026-12-01T14:00:00-07:00"),
    ("See you Tuesday at 3 PM!", "2026-12-01T15:00:00-07:00"), ("Great, see you Tuesday!", None), ("See you Tuesday at 1 PM!", None),
    ("See you Thursday at 3 PM!", None)])
@pytest.mark.parametrize("their", ["Are you free Tue Dec 1 starting at 2 PM?", "Are you free Tue Dec 1 after 2 PM?"])
def test_his_hour_inside_their_limit_is_on_the_day_of_it(their, own, start):
    assert _answered(own, their, offer="") == start


@pytest.mark.parametrize("their", ["4 PM works.", "Tuesday at 4 PM works. That works for me.", "2:15 PM works, but 4 PM is better."])
def test_a_records_yes_beside_another_hour_offers_no_invite(their):
    assert _answered("Great, see you then!", their, record=True, offer="Would Tue Dec 1 at 2:15 PM MT work?") is None


@pytest.mark.parametrize("their, own, start", [
    # a yes to the day and a no to the hour: he names the hour, or no card
    *((their, own, start) for their in ("Tuesday is great but 2:15 PM is hard.", "Tuesday works great. 2:15 PM is impossible.",
                                        "Tuesday works, but 2:15 PM is a bit tight for me.")
      for own, start in (("Great, see you Tuesday!", None), ("Great, see you Tuesday at 2:15 PM!", DEC_1))),
    # his own reply sets another day
    *(("Tue Dec 1 at 2:15 PM works.", own, None) for own in ("Great, see you Wednesday!", "Great, see you on Wednesday!",
                                                          "Let's do Wednesday then.")),
    *(("Tue Dec 1 at 2:15 PM works.", own, DEC_1) for own in (
        "See you Tuesday; I'll send the doc on Wednesday.", "See you Tuesday. I'll send it Wednesday.",
        "Great, see you then! Could you send the form by Wednesday?"))])
def test_a_no_to_the_hour_or_another_day_from_him_offers_no_invite(their, own, start):
    assert _answered(own, their) == start


@pytest.mark.parametrize("own, start", [
    ("Sounds good, I will confirm the room.", DEC_1), ("Sounds good.", DEC_1),
    ("Sounds good. No need to send slides.", DEC_1), ("Tuesday works - no need for Zoom.", DEC_1),
    ("Tuesday at 2:15 PM works for me, sorry for the delay, I couldn't get to my mail.", DEC_1),
    ("Tuesday at 2:15 PM my time works.", DEC_1), ("Sounds good, thanks! I can't wait.", DEC_1),
    ("Sounds good if you can come to my office.", None), ("Good for me in the morning.", None),
    ("Tuesday at 2:15 PM your time works.", None), ("I can't do Tuesday.", None)])
def test_the_owners_reply_to_one_time_they_offered(own, start):
    assert _answered(own, "Could we meet Tue Dec 1 at 2:15 PM MT?", offer="") == start


@pytest.mark.parametrize("their, start", [
    ("Tuesday at 3 PM would be better.", "2026-12-01T15:00:00-07:00"), ("Tue Nov 24 at 3 PM would be better.", "2026-11-24T15:00:00-07:00"),
    ("Thursday at 3 PM would be better.", "2026-11-26T15:00:00-07:00"),
    ("2:15 PM works if we can use Zoom, but 3 PM would be better.", None)])
def test_their_other_time_on_a_weekday_is_on_the_date_he_offered(their, start):
    assert _answered("Great, see you then!", their) == start


@pytest.mark.parametrize("offer, starts", [
    ("Could we meet Tue Dec 8 at 2 PM my time?", []), ("Could we meet Tue Dec 8 at 2 PM London time?", []),
    ("Tue Dec 8 at 2 PM or Wed Dec 9 at 3 PM my time work.", []), ("Tue Dec 8 at 2 PM works. That's my time.", []),
    ("Could we meet:\nTue Dec 8 at 2 PM\nWed Dec 9 at 3 PM\n(all times are my local time)", []),
    ("Tue Dec 8 at 2 PM my time. Wed Dec 9 at 3 PM your time works too.", ["12-09T15:00"]),
    ("Could we meet Tue Dec 8 at 2 PM your time?", ["12-08T14:00"]),
    ("Could we meet Tue Dec 8 at 4 PM my time (2 PM your time)?", ["12-08T14:00"]),
    ("Could we meet Tue Dec 8 at 2 PM ET?", ["12-08T12:00"]), ("Could we meet Tue Dec 8, 2 PM - 3 PM ET?", ["12-08T12:00"]),
    ("I can make Tue Dec 8 at 2 PM, my time is flexible.", ["12-08T14:00"]),
    ("Could we meet Tue Dec 8 at 2 PM here on campus?", ["12-08T14:00"]),
    ("Tue Dec 8 at 2 PM - Same Time as last week?", ["12-08T14:00"]), ("Tue Dec 8 at 2 PM - Narnia time?", []),
    ("Could we meet Tue Dec 8 at 2 PM in London time?", ["12-08T07:00"]),
    ("Could we meet Tue Dec 8 at 2 PM or Wed Dec 9 at 10 AM ET?", ["12-08T12:00", "12-09T08:00"]),
    ("Could we meet Tue Dec 8 at 2 PM or Wed Dec 9 at 10 AM? All times are Eastern.", ["12-08T12:00", "12-09T08:00"])])
def test_an_offer_on_their_own_clock_offers_no_time(offer, starts):
    """2 PM with no zone Tacitus can place is not 2 PM here, and no invite starts then."""
    theirs = _msg(SAM, offer, "2026-12-04T17:00:00Z")
    rec = {"scheduling": "proposes-times", "offered_times": ["2026-12-08T14:00"], "last_inbound": theirs["sent"]}
    slots = io.their_slots(theirs, ZoneInfo(CTX["tz"]), rec)
    assert [s["start"][5:16] for s in slots] == starts
    if not starts:
        for own in ("Great, see you Tuesday!", "Great, see you Tue Dec 8 at 2 PM!", "Tuesday at 2 works for me."):
            assert "event" not in _plan(own, theirs, record=rec), own


@pytest.mark.parametrize("their", ["2:15 PM my time then.", "4:15 PM my time, thanks!"])
def test_a_records_confirmation_on_their_clock_offers_no_invite(their):
    assert _answered("Great, talk then!", their, record=True) is None
    assert _answered("Great, talk then!", "The first one, thanks.", record=True) == DEC_1


@pytest.mark.parametrize("own, start", [("Great, see you then!", None), ("See you Wednesday!", "2026-12-02T10:15:00-07:00")])
def test_a_record_picks_none_of_two_times_their_words_take(own, start):
    for their in ("Tue Dec 1 at 2:15 PM works. Wed Dec 2 at 10:15 AM works too.", "2:15 PM works. 10:15 AM works too."):
        assert _answered(own, their, record=True) == start


@pytest.mark.parametrize("theirs", ["Could we do Tuesday at 2 PM my time?", "Could we meet Tue Dec 8 at 2 PM London time?",
                                    "Could we meet Tuesday at 2 PM ET?"])
def test_his_yes_to_their_hour_on_another_clock_offers_no_invite(theirs):
    """He may repeat their words, so 2 PM here is a guess."""
    asked = _msg(SAM, theirs, "2026-12-04T17:00:00Z")
    for own in ("Great, see you Tuesday at 2 PM!", "Let's do Tue Dec 8 at 2 PM."):
        got = _plan(own, asked)
        assert "event" not in got, (own, got)
    assert got["why"] == "The thread names that time on another clock."
    # another hour, and an hour he puts on his own clock, are no guess
    assert _plan("Let's do Tue Dec 8 at 11 AM.", asked)["event"]["start"] == "2026-12-08T11:00:00-07:00"
    for his in ("Let's do Tue Dec 8 at 2 PM MT.", "Let's do Tue Dec 8 at 2 PM my time.") if "ET" in theirs else ():
        assert _plan(his, asked)["event"]["start"] == "2026-12-08T14:00:00-07:00"


def _set_on(own, *thread):
    """The day of the invite, on Fri Nov 20, for a thread of (who, text)."""
    msgs = [_msg(who, text, f"2026-11-19T{18 + i}:00:00Z") for i, (who, text) in enumerate(thread)]
    got = io.plan({"to": f"Sam Okafor <{SAM}>", "subject": "RE: Coffee chat", "text": own}, _thread(*msgs), CTX, now=ANSWERED_AT)
    return got["event"]["start"][5:16] if got.get("event") else None


@pytest.mark.parametrize("own", ["Great, see you Tuesday at 12 PM MT!", "Let's do Tuesday at 11 AM.", "Let's do Wednesday at 11 AM."])
@pytest.mark.parametrize("thread", [
    [(SAM, "Could we meet Tue Dec 1 at 2 PM my time?")], [(SAM, "Could we meet Tuesday the 1st at 2 PM my time?")],
    [(OWNER, "Would Tue Dec 1 at 2 PM your time work?")],
    [(OWNER, "Would Tue Dec 1 at 2 PM your time work?"), (SAM, "Yes, that is good.")]])
def test_a_weekday_alone_is_not_the_next_one_when_the_thread_names_a_later_date(own, thread):
    """The offer is eleven days ahead, so "Tuesday" is not Nov 24."""
    assert _set_on(own, *thread) is None


def test_a_later_date_on_that_weekday_with_no_clock_counts_too():
    assert _set_on("See you Tuesday at 11 AM.", (SAM, "Would Tue Dec 1 work for you?")) is None
    assert _set_on("See you Thursday at 11 AM.", (SAM, "My grant is due Tue Dec 1. Could we meet next week?")) == "11-26T11:00"


@pytest.mark.parametrize("own, thread, start", [
    ("See you Tuesday, Dec 1 at 12 PM MT.", [(SAM, "Could we meet Tue Dec 1 at 2 PM my time?")], "12-01T12:00"),
    ("See you Tuesday, Dec 1 at 12 PM MT.", [(SAM, "Could we meet Tue Dec 1 or Tue Dec 8 at 2 PM my time?")], "12-01T12:00"),
    ("See you Tuesday at 12 PM MT.", [(SAM, "Could we meet Tue Nov 24 or Thu Nov 26 at 2 PM my time?")], "11-24T12:00"),
    ("See you Tuesday at 12 PM MT.", [(SAM, "Could we meet Tuesday the 24th at 2 PM my time?")], "11-24T12:00"),
    ("See you Tuesday at 11 AM.", [(OWNER, "The talk was on Tue Nov 17 at 3 PM."), (SAM, "Could we meet next week?")], "11-24T11:00"),
    ("See you Tue Dec 1 at 2:15 PM.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("See you Dec 1 at 2:15 PM.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("See you tomorrow, Nov 21 at 2 PM.", [(SAM, "Could we meet soon?")], "11-21T14:00"),
    ("It was great to see you Tue Dec 1 at 2:15 PM.", [(SAM, "Could we meet soon?")], None),
    # a weekday that is not beside the date names another day
    ("Let's meet Dec 1 at 2:15 PM, before the Friday deadline.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("I'll see you Dec 1 at 2:15 PM, not Friday.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("Will I see you Tue Dec 1 at 2:15 PM?", [(SAM, "Could we meet soon?")], None),
    # who sees whom sets no time, and a weekday that its date is not on is a slip
    *((own, [(SAM, "Could we meet soon?")], None) for own in (
        "I did not see you Tue Dec 1 at 2:15 PM.", "I didn't see you Tue Dec 1 at 2:15 PM.", "Maybe I see you Tue Dec 1 at 2:15 PM.",
        "If I see you Tue Dec 1 at 2:15 PM, great.", "I may see you Tue Dec 1 at 2:15 PM.", "I see you sat in on Dec 1 at 2:15 PM.",
        "Lee will see you Tue Dec 1 at 2:15 PM and I will miss it.", "He'll see you Tue Dec 1 at 2:15 PM.",
        "See you Wed Dec 1 at 2:15 PM.", "See you Wednesday, Dec 1 at 2:15 PM.")),
    ("I will see you Tue Dec 1 at 2:15 PM.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("I did not see you Friday. Let's meet Tue Dec 1 at 2:15 PM.", [(SAM, "Could we meet soon?")], "12-01T14:15"),
    ("See you Tuesday at 11 AM, 3rd floor.", [(SAM, "Could we meet next week?")], "11-24T11:00"),
    ("See you Tuesday the 1st at 11 AM.", [(SAM, "Could we meet some time?")], None)])
def test_a_weekday_that_agrees_with_the_thread_keeps_the_invite(own, thread, start):
    assert _set_on(own, *thread) == start


def test_a_weekday_with_his_own_zone_beside_the_clock_is_read():
    got = _plan("See you Tuesday at 2 PM MT!", _msg(SAM, "Could we meet next week?", "2026-12-04T17:00:00Z"))
    assert got["event"]["start"] == "2026-12-08T14:00:00-07:00"


def test_his_own_earlier_words_on_their_clock_count_too():
    mine = _msg(OWNER, "Could you do Tuesday at 2 PM your time?", "2026-12-04T17:00:00Z", to=(SAM,))
    yes = _msg(SAM, "Yes, that is good.", "2026-12-04T18:00:00Z")
    assert _plan("Let's do Tue Dec 8 at 2 PM.", mine, yes)["why"] == "The thread names that time on another clock."
    mine = dict(mine, text="Could you do Tuesday at 2 PM my time?")
    assert _plan("Let's do Tue Dec 8 at 2 PM.", mine, yes)["event"]["start"] == "2026-12-08T14:00:00-07:00"


@pytest.mark.parametrize("offer", ["Would Tue Dec 8 at 2 PM (4 PM my time) or Wed Dec 9 at 10 AM (12 PM my time) work?",
                                   "Would Tue Dec 8 at 2 PM MT / 4 PM my time work?", "Is Tue Dec 8 at 2 PM your time, which is 4 PM here, good?"])
def test_an_offer_on_both_clocks_gives_the_invite_on_the_owners(offer):
    got = _plan("Great, see you Tuesday at 2 PM MT!", _msg(SAM, offer, "2026-12-04T17:00:00Z"))
    assert got["event"]["start"] == "2026-12-08T14:00:00-07:00"


def test_who_is_invited_and_how_long():
    got = _plan("Tuesday at 2 works.", to=f"Sam Okafor <{SAM}>, {OWNER}, Lee <{LEE}>, noreply@example.org")
    assert got["event"]["attendees"] == f"{SAM},{LEE}", "the To line, never the owner or a no-reply"
    assert "optional_attendees" not in got["event"], "nobody only CC'd"
    assert "No one" in _plan("Tuesday at 2 works.", to=OWNER)["why"]
    window = _msg(SAM, "I am free Tue Dec 8 2-4pm for a 45-minute chat.", "2026-12-04T17:00:00Z")
    ev = _plan("Tuesday at 2 works.", window)["event"]
    assert ev["end"] == "2026-12-08T14:45:00-07:00"
    phone = _plan("Tuesday at 2 works, call me on my cell.")["event"]
    assert phone["online"] is False
    late = datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc)
    got = io.plan({"to": SAM, "subject": "RE: x", "text": "Tuesday at 2 works."}, _thread(OFFER), CTX, now=late)
    assert "event" not in got


def test_worth_reading_needs_a_time_or_a_meeting_record():
    tz = __import__("zoneinfo").ZoneInfo(CTX["tz"])
    assert io.worth_reading("Tuesday at 2 works.", None, NOW, tz)
    assert io.worth_reading("See you Wed Dec 9 at 3pm.", None, NOW, tz)
    assert not io.worth_reading("See you at 3pm.", None, NOW, tz), "a clock with no day"
    assert not io.worth_reading("Thanks, that works.", None)
    # a quoted header's date and clock are not the reply's words
    assert not io.worth_reading("Thanks!\n\nFrom:\nSam Okafor\nSent: Friday, December 4, 2026 10:00 AM\n"
                                "To: Robin Vale\nCould we meet Tue Dec 8 at 2pm?", None, NOW, tz)
    assert io.worth_reading("Thanks, that works.", {"scheduling": "proposes-times"})
    assert not io.worth_reading("Thanks, that works.", {"scheduling": "none"})


# ── what exists or waits ─────────────────────────────────────────────

EVENT = {"subject": "Coffee chat", "start": "2026-12-08T14:00:00-07:00", "end": "2026-12-08T14:30:00-07:00",
         "attendees": SAM, "conversation_id": "conv-1"}


def _runner(issues):
    def run(argv):
        assert argv[0] == "validate-draft"
        return 0, json.dumps({"issues": issues}), ""
    return run


def _check(issues=(), **kw):
    kw.setdefault("acceptances", [])
    kw.setdefault("holds", types.SimpleNamespace(hold_ids=lambda c: ["hold-1"]))
    return io.check(EVENT, names=["Sam", "Okafor"], runner=_runner(list(issues)), **kw)


def test_an_invite_that_exists_or_waits_stops_the_offer():
    c = lambda **k: dict({"type": "conflict", "proposed_time": EVENT["start"], "level": "p1"}, **k)  # noqa: E731
    assert _check()["exists"] == ""
    assert "calendar already" in _check([c(conflict_with="Weekly sync", theirs=True)])["exists"]
    assert "calendar already" in _check([c(conflict_with="Coffee with Sam")])["exists"]
    assert _check([c(conflict_with="Hold: offered to sam", level="hold")])["exists"] == "", "an EA hold"
    got = _check([c(conflict_with="Faculty meeting")])
    assert got["exists"] == "" and got["taken"] == ["Faculty meeting"]
    assert "outside" in _check([c(conflict_with="Board", protected="a p0 meeting")])["refused"]
    staged = [{"start": "2026-12-08T21:00:00+00:00", "attendees": f"{SAM}"}]
    assert "waits for your Create" in _check(staged=staged)["exists"]
    assert _check(staged=[{"start": EVENT["start"], "attendees": LEE}])["exists"] == ""
    acc = [{"status": "staged", "conversation_id": "conv-1", "event": {"start": EVENT["start"]}}]
    assert "when they took it" in _check(acceptances=acc)["exists"]
    other = {"d-other": {"state": "offered", "event": dict(EVENT)}}
    assert "another card" in _check(offers=other, draft_id="d-this")["exists"]
    assert _check(offers=other, draft_id="d-other")["exists"] == ""


def _booked(title="Planning", *, others=(), calendar=cp.OUTLOOK, **kw):
    return cp.event(id="e1", calendar=calendar, title=title, others=others,
                    **{"start": EVENT["start"], "end": EVENT["end"], **kw})


def test_an_invite_on_the_calendar_counts():
    """The meeting itself is found on the calendar by an invitee on it or,
    on the main calendar, by its title; in one read of its own time."""
    reads = []

    def read(start, end):
        reads.append((start, end))
        return [_booked("Hold: offered to sam", hold=True), _booked("Conference", others=[SAM], all_day=True),
                _booked(others=[SAM.upper()])]
    assert "Planning" in io.on_calendar(EVENT, ["Sam"], read)
    assert reads == [(datetime.fromisoformat(EVENT["start"]), datetime.fromisoformat(EVENT["end"]))]
    assert "calendar already" in io.check(EVENT, runner=_runner([]), acceptances=[], read=read,
                                          holds=types.SimpleNamespace(hold_ids=lambda c: []))["exists"]
    assert "Coffee with Sam" in io.on_calendar(EVENT, ["Sam"], lambda *a: [_booked("Coffee with Sam")])
    assert "Coffee with Sam" in io.on_calendar(EVENT, ["Sam"], lambda *a: [_booked("Coffee with Sam", calendar=cp.MAC)])
    assert "Planning" in io.on_calendar(EVENT, [], lambda *a: [_booked(others=[SAM], calendar="robin@example.net")])


@pytest.mark.parametrize("event", [
    _booked(others=[LEE]),
    _booked("Hold: offered to sam", hold=True),
    _booked("Coffee with Sam", others=[SAM], cancelled=True),
    _booked("Coffee with Sam", others=[SAM], declined=True),                 # the owner declined it
    _booked(others=[SAM], declined_by=[SAM]),                                # the invitee declined it
    _booked("Coffee with Sam", others=[SAM], declined_by=[SAM]),             # the name in its title changes nothing
    _booked("Coffee with Sam", calendar="robin@example.net"),                # a name in a title, on a family's calendar
    _booked("Coffee with Sam", others=[LEE], calendar="robin@example.net"),
])
def test_another_event_at_that_time_is_not_the_meeting(event):
    assert io.on_calendar(EVENT, ["Sam"], lambda *a: [event]) == ""


def test_a_title_counts_when_someone_else_on_the_event_still_comes():
    event = _booked("Coffee with Sam", others=[SAM, LEE], declined_by=[LEE])
    assert "Coffee with Sam" in io.on_calendar(EVENT, ["Sam"], lambda *a: [event])


def test_the_calendar_check_leaves_out_the_threads_holds():
    seen = {}

    def run(argv):
        seen["argv"] = argv
        return 0, json.dumps({"issues": []}), ""
    io.check(EVENT, runner=run, acceptances=[], holds=types.SimpleNamespace(hold_ids=lambda c: ["hold-1"]))
    assert "--ignore-event" in seen["argv"] and "hold-1" in seen["argv"]
    assert seen["argv"][seen["argv"].index("--recipients") + 1] == SAM


# ── the offer, the tap, the sweep ────────────────────────────────────

def _private():
    d = tempfile.mkdtemp(prefix="ea-test-invite-priv-")
    os.chmod(d, 0o700)
    os.environ["EA_PRIVATE_DIR"] = d
    return d


def _offer(text="Tuesday at 2 works.", issues=(), staged=(), read=None, record=None):
    reads = []

    def reader(conv):
        reads.append(conv)
        return read if read is not None else _thread(OFFER)
    card = io.offer("draft-1", "conv-1", {"to": SAM, "subject": "RE: Coffee chat", "text": text},
                    said=":white_check_mark: Sent.\n:white_check_mark: Off your list: Coffee chat",
                    where={"channel": "DM", "id": "m-1"}, route={"ea_channel": "main", "thread_ts": "t-1"},
                    read=reader, staged=staged, ctx=CTX, record=record or {}, now=NOW,
                    runner=_runner(list(issues)), acceptances=[],
                    holds=types.SimpleNamespace(hold_ids=lambda c: []))
    return card, reads


def test_the_offer_is_the_same_card_with_one_button_naming_the_draft():
    _private()
    card, reads = _offer()
    assert reads == ["conv-1"]
    assert card.kind == io.KIND and card.title == ":white_check_mark: Sent."
    assert card.lines[0] == ":white_check_mark: Off your list: Coffee chat"
    assert "Tue Dec 8, 2:00-2:30 PM MT" in card.lines[-1] and "tap Create" in card.lines[-1]
    assert [(a.id, a.label, a.style) for a in card.actions] == [(io.ACTION, io.LABEL, "primary")]
    for a in card.actions:
        assert set(a.value) == {"draft_id"}, "never a ledger row or a conversation"
    assert {f.label: f.value for f in card.fields} == {"To": SAM, "When": "Tue Dec 8, 2:00-2:30 PM MT",
                                                        "Subject": "Coffee chat"}
    assert len(card.block_id) < 255 and "draft-1" not in card.block_id
    rec = io.load()["draft-1"]
    assert rec["state"] == "offered" and rec["route"] == {"ea_channel": "main", "thread_ts": "t-1"}
    assert rec["channel"] == "DM" and rec["message_ts"] == "m-1"
    # a second offer for the same thread and time is not made
    card2 = io.offer("draft-2", "conv-1", {"to": SAM, "subject": "RE: Coffee chat", "text": "Tuesday at 2 works."},
                     said="Sent.", where={"channel": "DM", "id": "m-2"}, route={}, read=lambda c: _thread(OFFER),
                     ctx=CTX, record={}, now=NOW, runner=_runner([]), acceptances=[],
                     holds=types.SimpleNamespace(hold_ids=lambda c: []))
    assert card2 is None


def test_no_offer_reads_no_thread_when_the_reply_names_no_time():
    _private()
    card, reads = _offer(text="Thanks, Sam.")
    assert card is None and reads == []
    card, reads = _offer(issues=[{"type": "conflict", "conflict_with": "Coffee chat", "level": "p1",
                                  "proposed_time": EVENT["start"]}])
    assert card is None and reads == ["conv-1"] and "draft-1" not in io.load()


def test_one_tap_stages_once_and_says_why_when_it_cannot():
    _private()
    _offer()
    rec = io.claim("draft-1")
    assert rec and io.claim("draft-1") is None, "a second tap gets nothing"
    now = NOW.timestamp()
    got = io.tap("draft-1", rec, now=now, runner=_runner([]), acceptances=[],
                 holds=types.SimpleNamespace(hold_ids=lambda c: []))
    assert got == {"event": rec["event"]}
    io.settle("draft-1", "staged")
    assert io.load()["draft-1"]["state"] == "staged"
    line = io.result(rec, io.staged_line(rec, "https://chat.example/#/dm/m-9"))
    assert line.startswith(":white_check_mark: Sent.\n") and "<https://chat.example/#/dm/m-9|open it>" in line
    # the meeting is on the calendar by the tap: nothing staged
    _private()
    _offer()
    rec = io.claim("draft-1")
    got = io.tap("draft-1", rec, now=now, acceptances=[], holds=types.SimpleNamespace(hold_ids=lambda c: []),
                 runner=_runner([{"type": "conflict", "conflict_with": "Coffee chat", "level": "p1",
                                  "proposed_time": EVENT["start"], "theirs": True}]))
    assert "event" not in got and got["said"].startswith(":calendar: Not staged")
    assert io.load()["draft-1"]["state"] == "retired"
    # the time passed
    _private()
    _offer()
    rec = io.claim("draft-1")
    got = io.tap("draft-1", rec, now=datetime(2026, 12, 9, tzinfo=timezone.utc).timestamp())
    assert got["said"].startswith(":zzz:")


def test_the_sweep_takes_the_button_away():
    _private()
    _offer()
    t0 = io.load()["draft-1"]["at"]
    calm = io.sweep(now=t0 + 60, runner=_runner([]), acceptances=[], holds=types.SimpleNamespace(hold_ids=lambda c: []))
    assert calm == []
    # the calendar is read again only after RECHECK_S; the meeting is there now
    there = _runner([{"type": "conflict", "conflict_with": "Coffee chat", "level": "p1",
                      "proposed_time": EVENT["start"], "theirs": True}])
    got = io.sweep(now=t0 + io.RECHECK_S + 1, runner=there, acceptances=[],
                   holds=types.SimpleNamespace(hold_ids=lambda c: []))
    assert [d for d, _r, _line in got] == ["draft-1"]
    assert got[0][2].split("\n")[-1].startswith(":calendar: No invite needed: it is on your calendar")
    assert io.load()["draft-1"]["state"] == "retired" and io.report() == {"retired:exists": 1}
    _private()
    _offer()
    t0 = io.load()["draft-1"]["at"]
    got = io.sweep(now=t0 + io.CLICK_WINDOW_S + 1, runner=_runner([]), acceptances=[],
                   holds=types.SimpleNamespace(hold_ids=lambda c: []))
    assert got and got[0][2].endswith(":zzz: No invite was sent.")


# ── the bot ──────────────────────────────────────────────────────────

def _fn_src(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n@", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


def test_both_send_paths_hand_the_settled_card_to_the_offer():
    ex = _fn_src("_execute_send")
    assert ex.index("_hold_offered_times(") < ex.index("_offer_invite(confirm_channel, confirm_msg_ts, msg")
    assert "_offer_invite(card_channel, entry[\"message_ts\"]" in _fn_src("_reconcile_vanished_drafts")
    assert "_sweep_invite_offers()" in BOT_SRC
    assert '@app.action("send_invite")' in BOT_SRC
    assert "return _deliver_confirmation(channel, thread_ts, card," in _fn_src("_post_event_confirmation")


def _glue_ns(**over):
    """The bot's invite glue exec'd with its effects stubbed."""
    start = BOT_SRC.index("# ── The invite a confirming reply leaves (invite_offer)")
    src = BOT_SRC[start:BOT_SRC.index("def _scheduling_proactive_tick")]
    rec = {"updated": [], "added": [], "lines": [], "events": [], "threads": []}

    class Thread:
        """The bot's threads, run at once."""

        def __init__(self, target, args=(), kwargs=None, daemon=True):
            self.run = lambda: target(*args, **(kwargs or {}))

        def start(self):
            self.run()

    class App:
        def action(self, _id):
            return lambda fn: fn
    import dataclasses
    from preprocessor import chat as _chat
    ns = {"time": _Clock(), "dataclasses": dataclasses, "_chat": _chat, "app": App(),
          "threading": types.SimpleNamespace(Thread=Thread), "CHANNEL_ID": "main",
          "log": types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None),
          "_load_button_payloads": lambda: {"k": {"payload": {"start": "x"}}, "j": "junk"},
          "_graph_json": lambda *a: _thread(OFFER),
          "_CARDS": types.SimpleNamespace(by_ref=lambda ch, ts: {}, add=lambda ref, card, code=None:
                                          rec["added"].append((ref, card))),
          "FRONTEND": types.SimpleNamespace(update_card=lambda ref, card: rec["updated"].append((ref, card)) or True,
                                            supports=lambda cap: False,
                                            permalink=lambda ch, ts: f"https://chat.example/#/{ch}/{ts}"),
          "_verify_button_user": lambda ev: True, "_reject_if_stale_confirmation": lambda ev, what: False,
          "_card_value": lambda ev: ev.value,
          "_replace_buttons_with_status": lambda ch, ts, text: rec["lines"].append((ch, ts, text)),
          "_post_event_confirmation": lambda ch, th, **kw: rec["events"].append((ch, th, kw)) or ("DM", "m-9"),
          "_reply_taps_only": lambda: True}
    ns.update(over)
    exec(compile(src, "bot[invite]", "exec"), ns)
    return ns, rec


def test_the_bot_draws_the_offer_and_a_tap_posts_the_create_card():
    _private()
    import invite_offer as real
    orig = real.offer

    def fake_offer(*a, **kw):
        assert kw["staged"] == [{"start": "x"}], "the Create cards that wait"
        assert kw["read"]("conv-1") == _thread(OFFER)
        return orig(*a, **dict(kw, ctx=CTX, record={}, now=NOW, runner=_runner([]), acceptances=[],
                                 holds=types.SimpleNamespace(hold_ids=lambda c: [])))
    real.offer = fake_offer
    try:
        ns, rec = _glue_ns()
        ns["_offer_invite"]("DM", "m-1", ":white_check_mark: Sent.", "draft-1", "conv-1",
                            {"to": SAM, "subject": "RE: Coffee chat", "text": "Tuesday at 2 works."},
                            ea_channel="main", thread_ts="t-1")
        (ref, card), = rec["updated"]
        assert (ref.channel, ref.id) == ("DM", "m-1") and card.kind == io.KIND
        assert rec["added"] and rec["added"][0][1] is card, "the registry knows its button"
        # a Gmail draft, or no card, offers nothing
        ns["_offer_invite"]("DM", "m-1", "Sent.", "draft-1", "conv-1", {}, email_system="gmail")
        ns["_offer_invite"]("DM", None, "Sent.", "draft-1", "conv-1", {})
        assert len(rec["updated"]) == 1
    finally:
        real.offer = orig
    orig_tap = real.tap
    real.tap = lambda d, r, **kw: orig_tap(d, r, **dict(
        kw, now=NOW.timestamp(), runner=_runner([]), acceptances=[],
        holds=types.SimpleNamespace(hold_ids=lambda c: [])))
    try:
        ev = types.SimpleNamespace(value={"draft_id": "draft-1"}, card=types.SimpleNamespace(channel="DM", id="m-1"))
        ns["handle_send_invite"](ev)
        assert rec["lines"][0] == ("DM", "m-1", io.BUSY_LINE)
        (ch, th, kw), = rec["events"]
        assert (ch, th) == ("main", "t-1")
        assert kw["attendees"] == SAM and kw["start"] == "2026-12-08T14:00:00-07:00"
        assert kw["conversation_id"] == "conv-1" and kw["online"] is True
        assert rec["lines"][-1][2].startswith(":white_check_mark: Sent.\n:calendar: The invite for")
        assert "<https://chat.example/#/DM/m-9|open it>" in rec["lines"][-1][2]
        assert io.load()["draft-1"]["state"] == "staged"
        # a second tap on a card drawn again stages nothing
        ns["handle_send_invite"](ev)
        assert rec["lines"][-1] == ("DM", "m-1", io.GONE_LINE) and len(rec["events"]) == 1
    finally:
        real.tap = orig_tap


def test_a_create_card_that_fails_puts_the_offer_back():
    _private()
    _offer()
    import invite_offer as real

    def boom(ch, th, **kw):
        raise RuntimeError("no chat")
    orig_tap = real.tap
    real.tap = lambda d, r, **kw: {"event": r["event"]}
    try:
        ns, rec = _glue_ns(_post_event_confirmation=boom)
        ev = types.SimpleNamespace(value={"draft_id": "draft-1"}, card=types.SimpleNamespace(channel="DM", id="m-1"))
        ns["handle_send_invite"](ev)
        (ref, card), = rec["updated"]
        assert card.failed and card.actions[0].id == io.ACTION
        assert io.load()["draft-1"]["state"] == "offered"
    finally:
        real.tap = orig_tap


def test_a_drawing_that_fails_or_an_offer_that_raises_costs_a_line():
    _private()
    import invite_offer as real
    warned, drawn = [], []
    hooks = real.Hooks(read=lambda c: (_ for _ in ()).throw(RuntimeError("Graph 504")), staged=lambda: [],
                       draw=lambda ch, i, c: drawn.append(c) or False, status=lambda *a: None,
                       create=lambda *a: None, warn=warned.append)
    got = real.after_send("draft-1", "conv-1", {"to": SAM, "subject": "RE: x", "text": "Tuesday at 2 works."},
                          said="Sent.", where={"channel": "DM", "id": "m-1"}, route={}, hooks=hooks,
                          ctx=CTX, record={}, now=NOW)
    assert got is False and warned and "not made" in warned[0] and drawn == []


def test_a_create_card_that_was_not_posted_says_so():
    _private()
    _offer()
    import invite_offer as real
    lines = []
    hooks = real.Hooks(read=lambda c: {}, staged=lambda: [], draw=lambda *a: True,
                       status=lambda ch, i, line: lines.append(line), create=lambda ch, th, e: (None, None))
    assert real.on_tap("draft-1", "DM", "m-1", hooks, now=NOW.timestamp(), runner=_runner([]), acceptances=[],
                       holds=types.SimpleNamespace(hold_ids=lambda c: [])) == "not-posted"
    assert lines[0] == real.BUSY_LINE and lines[-1].endswith(real.NOT_POSTED_LINE)
    assert real.load()["draft-1"]["state"] == "retired"


def test_the_sweep_retires_cards_through_the_status_line():
    _private()
    _offer()
    import invite_offer as real
    orig = real.sweep
    real.sweep = lambda **kw: [("draft-1", {"channel": "DM", "message_ts": "m-1"}, "Sent.\n:zzz: No invite was sent.")]
    try:
        ns, rec = _glue_ns()
        ns["_sweep_invite_offers"]()
        ns["_sweep_invite_offers"]()   # inside INVITE_SWEEP_S: nothing more
        assert rec["lines"] == [("DM", "m-1", "Sent.\n:zzz: No invite was sent.")]
    finally:
        real.sweep = orig


@pytest.mark.parametrize("own, their", [
    ("See you Tuesday at 4 PM!", "I can't do Tue Dec 1 after 3 PM."), ("See you next Tuesday at 3 PM!", "Are you free Tue Dec 8 after 2 PM?"),
    ("See you Tuesday at 3 PM!", "Tue Dec 1 is out. Are you free Tue Dec 8 after 2 PM?"),
    # a zone written once at the end of a list
    ("See you Tuesday at 2 PM!", "Would Tue Dec 1 at 2 PM or 4 PM ET work?")])
def test_no_invite_for_an_hour_that_is_not_plainly_theirs(own, their):
    assert _answered(own, their, offer="") is None


def test_the_records_hour_of_a_limit_is_no_start():
    theirs = _msg(SAM, "Are you free Tuesday after 2 PM?", "2026-12-04T17:00:00Z")
    rec = {"scheduling": "proposes-times", "offered_times": ["2026-12-08T14:00"], "last_inbound": theirs["sent"]}
    assert "event" not in _plan("Great, see you Tuesday!", theirs, record=rec)
