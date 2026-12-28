"""sched_thread_state: the thread's scheduling state from its times alone.
The user offers clock times; the next inbound that names one of them is
an acceptance, other times are a counter, none is nothing. Both message
shapes read; the Sent-folder offers index; the CLI."""
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import sched_thread_state as st  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)

TZ = ZoneInfo("America/Denver")
TODAY = date(2026, 10, 22)
ME = "kit.calloway@example.edu"
THEM = "morgan.vasquez41@example.org"

OFFER = ("Hi Morgan, The week of Nov 2 works. Here are three 30-minute slots: - Mon Nov 2, 2:30-3:00 PM MT "
         "- Tue Nov 3, 10:45-11:15 AM MT - Wed Nov 4, 2:45-3:15 PM MT By phone or Zoom. Kit")
ACCEPT = "Hi Kit, Wed Nov 4, 2:45-3:15 PM MT is best; I probably just need 15 min. Phone is easier; can I call you?"


def _conv(*msgs):
    return [{"from": {"address": a}, "sent": t, "text": x} for a, t, x in msgs]


def test_an_offer_then_a_pick_is_an_acceptance():
    msgs = _conv((THEM, "2026-10-20T21:05:00Z", "I'm out of town on 10/30. Is the next week doable?"),
                 (ME, "2026-10-21T22:32:00Z", OFFER),
                 (THEM, "2026-10-22T22:53:00Z", ACCEPT))
    a = st.analyze(msgs, {ME}, today=TODAY, tz=TZ)
    assert a["state"] == "accepted"
    assert [o["start"] for o in a["offered"]] == ["2026-11-02T14:30:00-07:00", "2026-11-03T10:45:00-07:00",
                                                   "2026-11-04T14:45:00-07:00"]
    assert a["accepted"] == {"start": "2026-11-04T14:45:00-07:00", "end": "2026-11-04T15:15:00-07:00",
                             "named_end": True,
                             "window": {"start": "2026-11-04T14:45:00-07:00", "end": "2026-11-04T15:15:00-07:00"}}
    assert a["offered_at"] == "2026-10-21T22:32:00Z" and a["inbound_at"] == "2026-10-22T22:53:00Z"


def test_an_offer_with_no_reply_waits_and_a_counter_is_a_counter():
    waiting = st.analyze(_conv((ME, "2026-10-21T22:32:00Z", OFFER)), {ME}, today=TODAY, tz=TZ)
    assert waiting["state"] == "awaiting-pick" and waiting["accepted"] is None
    counter = st.analyze(_conv((ME, "2026-10-21T22:32:00Z", OFFER),
                               (THEM, "2026-10-22T10:00:00Z", "None of those work. Could you do Thu Nov 5 at 9:00 AM MT?")),
                         {ME}, today=TODAY, tz=TZ)
    assert counter["state"] == "counter" and counter["counter"][0]["start"] == "2026-11-05T09:00:00-07:00"
    none = st.analyze(_conv((ME, "2026-10-21T22:32:00Z", OFFER), (THEM, "2026-10-22T10:00:00Z", "Thanks, let me check.")),
                      {ME}, today=TODAY, tz=TZ)
    assert none["state"] == "awaiting-pick", "no clock in the reply: the offer stands"
    assert st.analyze(_conv((THEM, "2026-10-22T10:00:00Z", "Can we meet Thursday at 9?")), {ME}, today=TODAY, tz=TZ)["state"] == "none"


def test_a_pick_of_two_offered_times_is_several_and_the_latest_offer_counts():
    two = st.analyze(_conv((ME, "2026-10-21T22:32:00Z", OFFER),
                           (THEM, "2026-10-22T10:00:00Z", "Either Mon Nov 2 2:30 PM MT or Wed Nov 4 2:45 PM MT works.")),
                     {ME}, today=TODAY, tz=TZ)
    assert two["state"] == "several" and len(two["counter"]) == 2
    re_offer = st.analyze(_conv((ME, "2026-10-20T20:59:00Z", "Friday Oct 30 is a possibility: 10:30 or 11:00 AM MT (30 minutes)."),
                                (THEM, "2026-10-20T21:05:00Z", "I'm out on 10/30, is next week doable?"),
                                (ME, "2026-10-21T22:32:00Z", OFFER),
                                (THEM, "2026-10-22T22:53:00Z", "Fri Oct 30 at 10:30 AM MT works after all.")),
                          {ME}, today=TODAY, tz=TZ)
    assert re_offer["state"] == "counter", "a pick of a withdrawn offer is a counter against the latest offer"


def test_graph_shapes_and_the_sent_offers_index():
    sent = [{"conversationId": "c1", "sentDateTime": "2026-10-21T22:32:00Z",
             "from": {"emailAddress": {"address": ME}}, "body": {"content": OFFER}, "bodyPreview": OFFER[:40]},
            {"conversationId": "c2", "sentDateTime": "2026-10-21T10:00:00Z",
             "from": {"emailAddress": {"address": ME}}, "bodyPreview": "Thanks, will do."}]
    offers = st.offers_from_sent(sent, today=TODAY, tz=TZ)
    assert set(offers) == {"c1"} and len(offers["c1"]["times"]) == 3 and offers["c1"]["at"] == "2026-10-21T22:32:00Z"
    kind, picks, others = st.classify_reply(ACCEPT, offers["c1"]["times"], today=TODAY, tz=TZ)
    assert kind == "accepted" and picks[0]["start"] == "2026-11-04T14:45:00-07:00" and others == []
    inbound = {"from": {"emailAddress": {"address": THEM}}, "receivedDateTime": "2026-10-22T22:53:00Z", "bodyPreview": ACCEPT}
    a = st.analyze(sent[:1] + [inbound], {ME}, today=TODAY, tz=TZ)
    assert a["state"] == "accepted"


def test_each_message_reads_its_times_against_the_day_it_was_written():
    """An offer read long after it was sent keeps its year: "Tue Mar 5" in
    a message from 2024 is that March, whatever day it is read, and so is
    the reply that takes it."""
    offer = "Could we meet Tue Mar 5, 2:00-2:30 PM MT? Kit"
    sent = [{"conversationId": "c1", "sentDateTime": "2024-03-01T16:00:00Z",
             "from": {"emailAddress": {"address": ME}}, "body": {"content": offer}}]
    offers = st.offers_from_sent(sent, tz=TZ)
    assert [t["start"] for t in offers["c1"]["times"]] == ["2024-03-05T14:00:00-07:00"]
    reply = {"from": {"emailAddress": {"address": THEM}}, "receivedDateTime": "2024-03-02T15:00:00Z",
             "bodyPreview": "Tue Mar 5 at 2:00 works for me."}
    a = st.analyze(sent + [reply], {ME}, tz=TZ)
    assert a["state"] == "accepted" and a["accepted"]["start"] == "2024-03-05T14:00:00-07:00"
    assert st.day_of(reply, TZ) == date(2024, 3, 2) and st.day_of({}, TZ) is None


def test_only_the_replys_own_words_count():
    """A reply quotes the offer below an attribution line; a preview cuts
    that line short. The quoted times and the attribution's clock are not
    picks."""
    offer = ("Hi Morgan, any of these for a 30-minute Zoom? - Tue Nov 3, 3:30-4:00 PM MT (5:30-6:00 PM ET) "
             "- Wed Nov 4, 3:15-3:45 PM MT (5:15-5:45 PM ET) Kit")
    times = st.offers_from_sent([{"conversationId": "c1", "sentDateTime": "2026-11-02T19:14:28Z",
                                  "from": {"emailAddress": {"address": ME}}, "body": {"content": offer}}],
                                today=TODAY, tz=TZ)["c1"]["times"]
    assert len(times) == 2, "the other side's clock is the same slot"
    full = ("Hi Kit,\r\nTue Nov 3, 3:30-4:00 PM MT (5:30-6:00 PM ET)\r\nSee you tomorrow.\r\n-- Morgan\r\n\r\n"
            "On Mon, Nov 2, 2026 at 10:14 AM Kit Calloway <kit.calloway@example.edu> wrote:\r\n" + offer)
    assert st.classify_reply(full, times, today=TODAY, tz=TZ)[0] == "accepted"
    assert st.classify_reply(full[:150], times, today=TODAY, tz=TZ)[0] == "accepted", "a preview cut mid-attribution"
    assert st.new_text("Works.\n> Tue Nov 3, 3:30 PM") == "Works.\n"
    assert st.new_text("Works.\n________________________________\nFrom: Kit\nSent: Monday") == "Works.\n"
    assert st.new_text("On Tuesday 3:30 works for me.") == "On Tuesday 3:30 works for me.", "not an attribution"
    html = ('<html><body><div>Tue Nov 3 at 3:30 PM works.</div><div id="divRplyFwdMsg">From: Kit<br>'
            'Wed Nov 4, 3:15 PM</div></body></html>')
    assert "Wed Nov 4" not in st.new_text(html) and "3:30 PM works." in st.new_text(html)
    assert "Wed" not in st.new_text('<p>Yes, Tuesday.</p><blockquote>Wed Nov 4, 3:15 PM</blockquote>')


def test_a_time_inside_an_offered_window_takes_that_window():
    offered = [{"start": "2026-11-03T15:45:00-07:00", "end": "2026-11-03T16:45:00-07:00"},
               {"start": "2026-11-04T11:00:00-07:00", "end": "2026-11-04T12:00:00-07:00"}]
    kind, picks, others = st.classify_reply("Tue Nov 3, 4:00-4:30 PM works for me.", offered, today=TODAY, tz=TZ)
    assert kind == "accepted" and others == []
    assert picks[0] == {"start": "2026-11-03T16:00:00-07:00", "end": "2026-11-03T16:30:00-07:00", "named_end": True,
                        "window": offered[0]}
    # past the window's end is a counter, not a pick
    assert st.classify_reply("Tue Nov 3, 4:30-5:30 PM works.", offered, today=TODAY, tz=TZ)[0] == "counter"
    # the record's time inside a window grounds it too
    slot = st.match_offered(["2026-11-04T11:30:00"], offered, tz=TZ)
    assert slot["start"] == "2026-11-04T11:30:00-07:00" and slot["window"] == offered[1] and not slot["named_end"]
    assert st.match_offered(["2026-11-04T12:30:00"], offered, tz=TZ) is None


def test_the_cli_reads_a_thread_file(tmp_path):
    f = tmp_path / "thread.json"
    f.write_text(json.dumps({"messages": _conv((ME, "2026-10-21T22:32:00Z", OFFER), (THEM, "2026-10-22T22:53:00Z", ACCEPT))}))
    r = subprocess.run([sys.executable, str(ROOT / "preprocessor" / "sched_thread_state.py"), "analyze",
                        "--thread-file", str(f), "--user", ME, "--tz", "America/Denver"],
                       capture_output=True, text=True,
                       # folders of its own: without them the CLI has the account's real ones
                       env={"PATH": host_tools.stub_path(base="/usr/bin:/bin"), "HOME": str(Path.home()),
                            "EA_DIR": str(tmp_path / "ea"), "EA_PRIVATE_DIR": str(tmp_path / "private"),
                            "EA_BOT_HOME": str(tmp_path / "bot-home")})
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["state"] == "accepted"


# ── a weekday and a clock, for an offer weeks ahead ───────────────────

FAR = "Hi Morgan, would Tue Nov 10 at 2:15 PM or Wed Nov 11 at 10:15 AM MT work? Kit"
FAR_WINDOW = ("Hi Morgan, a 30-minute call? I have Tue Nov 10, 2026, 1:00-4:00 PM MT or "
              "Wed Nov 11, 2026, 9:00-11:00 AM MT. Kit")
FAR_TUE = "2026-11-10T14:15:00-07:00"


def _answer(reply, offer=FAR, today=TODAY):
    kind, picks, _ = st.classify_reply(reply, st.times_in(offer, today=TODAY, tz=TZ), today=today, tz=TZ)
    return kind, picks[0]["start"] if picks else None


@pytest.mark.parametrize("reply", [
    "Tuesday at 2:15 PM works.", "Tuesday at 2:15 works.", "2:15 PM on Tuesday is great, thanks!",
    "Tuesday at 4:15 PM ET works.", "Tuesday 2:15-2:45 PM works.", "Tuesday the 10th at 2:15 PM works.",
    "Tuesday 10 November at 2:15 PM works.", "Tuesday at 2:15 PM works better than Wednesday.",
    "Tuesday at 2:15 PM works, let me know if you need anything.",
    "Tuesday at 2:15 PM works. I have to leave by 3 PM.", "Tuesday at 2:15 p.m. works.",
    "Tuesday 2026-11-10 at 2:15 PM works.", "Tuesday 10 at 2:15 PM works.", "Tuesday in November at 2:15 PM works.",
    "Tuesday at 2:15 PM works for me and Sam and 3 students.", "Not a problem, Tuesday at 2:15 PM works.",
    "Tuesday at 2:15 PM your time works.", "Tuesday at 2:15 PM Mountain Time works.",
    "Tuesday at 2:15 PM works, could you send the invite.", "Tuesday at 2:15 PM works. Just to confirm, on Zoom.",
    "Thanks for the times you provided in your note. Tuesday at 2:15 PM works.",
    "It was great to meet you, Tuesday at 2:15 PM works.", "Tuesday at 2:15 PM would be great! Thanks.",
    "Tuesday at 2:15 PM works.\n\nBest,\nSam",
    # a no to the other day, and two days in one sentence
    "Tuesday at 2:15 PM works. Wednesday at 10:15 AM is not possible, I would rather sleep."])
def test_a_weekday_and_a_clock_take_the_offered_time_weeks_ahead(reply):
    """19 days pass between the offer and its Tuesday; the next Tuesday is
    not the one they mean."""
    assert _answer(reply) == ("accepted", FAR_TUE)


@pytest.mark.parametrize("reply, start", [
    ("Tuesday at 1:00 PM works.", "13:00"), ("Tuesday at 2 PM works.", "14:00"), ("Tuesday at 2 works.", "14:00"),
    ("Tuesday 2-2:30 PM works.", "14:00"),
    # a limit on the start takes the window and leaves the start open
    ("Tuesday works, preferably after 3 pm.", "13:00"), ("Tuesday between 2 and 3 PM works.", "13:00"),
    ("Tuesday at 2 PM or later works.", "13:00"),
    # a start they like inside the window they took is no counter-offer
    ("Tuesday works. After 2 PM would be ideal.", "13:00")])
def test_a_weekday_and_a_clock_inside_a_window_weeks_ahead(reply, start):
    assert _answer(reply, FAR_WINDOW) == ("accepted", f"2026-11-10T{start}:00-07:00")


@pytest.mark.parametrize("reply", [
    # a clock that no offered time on that day has
    "Tuesday at 3 PM works.", "Tuesday at 2:15 AM works.", "Tuesday at 2:15 ET works.", "Wednesday at 2:15 PM works.",
    "Tuesday at 2 or 2:15 PM works.", "Tuesday after 2 PM works.", "Tuesday at 2:15 PM or 3:30 PM works.", "Tuesday at 2:15, 3 works.",
    # a clock on a zone that nobody named to Tacitus
    "Tuesday at 2:15 PM my time works.", "Tuesday at 2:15 PM (our local time) works.",
    "Tuesday at 2:15 PM Boston time works.", "Tuesday at 3:15 PM Central European Time works.",
    # another date, or a word that can mean one
    "Next Tuesday at 2:15 PM works.", "Next Tuesday works.", "This Tuesday at 2:15 PM works.", "This Tuesday works.",
    "Tuesday the 17th at 2:15 PM works.", "Tue Nov 17 works.", "Tuesday next week at 2:15 PM works.",
    "The following Tuesday at 2:15 PM works.", "Any Tuesday at 2:15 PM works.", "Tuesdays at 2:15 PM work.",
    "Tuesday 2026-11-17 at 2:15 PM works.", "Tuesday 17 at 2:15 PM works.", "Tuesday 17 works.", "Tuesday 8 works.",
    "Tuesday, the seventeenth, at 2:15 PM works.", "Tuesday at 2:15 PM in January works.",
    "The first Tuesday in November at 2:15 PM works.", "Tuesday week at 2:15 PM works.",
    "A week on Tuesday at 2:15 PM works.", "Tuesday fortnight at 2:15 PM works.", "Tuesday next at 2:15 PM works.",
    "Tuesday at 2:15 PM next month works.", "Tomorrow, Tuesday, at 2:15 PM works.",
    # a time or a day they like better
    "Tuesday at 3 PM works better.", "Tuesday at 3 works better than 2:15.",
    "Tuesday at 2:15 PM works. 3 PM would be better.", "Tuesday at 2:15 PM works but Wednesday would be better.",
    "Tuesday at 2:15 PM works, though I would prefer Friday.", "Thursday works better than Tuesday.",
    "Tuesday at 2:15 PM works. A bit later would be better.", "Tuesday at 2:15 PM works. Friday is best.",
    "Tuesday at 2:15 PM works. Wednesday at 10:15 AM is better.", "Tuesday at 2:15 PM works. 3 PM is also fine.",
    "Tuesday is better than Wednesday at 10:15.",
    "Tuesday at 2:15 PM works. At 3 works too.", "Tuesday at 3 PM works. Wednesday works.", "Tuesday works, Thursday works better.",
    # a condition or a maybe
    "Tuesday at 2:15 PM works if we can use Zoom.", "Tuesday at 2:15 PM works, but only if it is on Zoom.",
    "If my flight lands, Tuesday at 2:15 PM works.", "Tuesday at 2:15 PM works unless my flight moves.",
    "Tuesday at 2:15 PM works, provided the room is free.", "Tuesday at 2:15 PM works, on condition that we use Zoom.",
    "Tuesday at 2:15 PM works once my travel is confirmed.", "Tuesday at 2:15 PM works, contingent on my flight.",
    "Tuesday at 2:15 PM could work.", "Tuesday at 2:15 PM may work.", "Tuesday at 2:15 PM works as a backup.",
    "Tuesday at 2:15 PM works in principle.", "Tuesday at 2:15 PM looks good, but give me a day to confirm.",
    "Tuesday at 2:15 PM works for me. Need to double-check with Lee though.",
    "Tuesday at 2:15 PM works. I will confirm on Friday.",
    "Tuesday at 2:15 PM would be great, but I am away.", "Tuesday at 2:15 PM would be great. Sadly I am away.",
    "Tuesday at 2:15 PM would have been perfect.", "Tuesday at 2:15 PM used to be good.",
    "Tuesday at 2:15 PM was fine until today.",
    "Tuesday at 2:15 PM might work.", "Tuesday at 2:15 PM would work, let me check with Lee.",
    # a no or a question
    "Tuesday at 2:15 PM won't work.", "Tuesday at 2:15 PM won\u2019t work.", "Tuesday at 2:15 PM never works for me.",
    "Any day except Tuesday at 2:15 PM works.", "Does Tuesday at 2:15 PM work?"])
def test_a_weekday_and_a_clock_that_leave_a_doubt_take_nothing(reply):
    assert _answer(reply)[0] != "accepted"


@pytest.mark.parametrize("offer, today", [
    ("Would Tue Nov 10 at 2:15 PM or Tue Nov 17 at 2:15 PM MT work?", TODAY),
    ("Would Tue Nov 10 at 2:15 PM or Tue Nov 17 at 2:15 PM MT work?", date(2026, 11, 9)),
    ("I have Tue Nov 10, 2026, 1:00-4:00 PM MT or Tue Nov 17, 2026, 1:00-4:00 PM MT.", TODAY),
    # one of the two starts at the clock they name
    ("I have Tue Nov 10, 2026, 1:00-4:00 PM MT or Tue Nov 17, 2026, 2:15-5:00 PM MT.", TODAY),
    ("I have Tue Nov 10, 2026, 2:15-5:00 PM MT or Tue Nov 17, 2026, 1:00-4:00 PM MT.", TODAY)])
def test_two_offered_dates_on_one_weekday_and_clock_take_nothing(offer, today):
    assert _answer("Tuesday at 2:15 PM works.", offer, today)[0] != "accepted"
    assert _answer("Tuesday the 17th at 2:15 PM works.", offer, today) == ("accepted", "2026-11-17T14:15:00-07:00")


def test_two_offered_dates_on_one_weekday_are_told_apart_by_their_clocks():
    offer = "Would Tue Nov 10 at 2:15 PM or Tue Nov 17 at 3:15 PM MT work?"
    assert _answer("Tuesday at 3:15 PM works.", offer) == ("accepted", "2026-11-17T15:15:00-07:00")
    assert _answer("Tuesday works.", offer)[0] != "accepted"


def test_an_offered_date_that_has_passed_gives_way_to_the_one_ahead():
    offer = "Would Tue Nov 10 at 2:15 PM or Tue Nov 17 at 2:15 PM MT work?"
    thursday = date(2026, 11, 12)
    assert _answer("Tuesday at 2:15 PM works.", offer, thursday) == ("accepted", "2026-11-17T14:15:00-07:00")
    assert _answer("Tuesday works.", offer, thursday) == ("accepted", "2026-11-17T14:15:00-07:00")


def test_a_short_clock_can_mean_the_evening_that_was_offered():
    offer = "Would Tue Nov 10 at 7 PM or Wed Nov 11 at 7 PM MT work?"
    assert _answer("Tuesday at 7 works.", offer) == ("accepted", "2026-11-10T19:00:00-07:00")
    assert _answer("Tuesday 7 works.", offer) == ("accepted", "2026-11-10T19:00:00-07:00")
    assert _answer("Tuesday at 7 AM works.", offer)[0] != "accepted"


def test_this_tuesday_is_at_most_six_days_ahead():
    for day, kind in ((date(2026, 11, 4), True), (date(2026, 11, 3), False)):
        assert (_answer("This Tuesday at 2:15 PM works.", FAR, day)[0] == "accepted") is kind, day


def test_a_limit_with_a_range_must_lie_inside_the_window():
    assert _answer("Tuesday between 3 and 5 PM works.", FAR_WINDOW)[0] != "accepted"
    assert _answer("Tuesday after 5 PM works.", FAR_WINDOW)[0] != "accepted"


def test_this_week_and_next_week_mean_their_own_days():
    offer = "Would Thu Nov 5 at 2:15 PM or Thu Nov 12 at 2:15 PM MT work?"
    monday = date(2026, 11, 2)
    assert _answer("This Thursday at 2:15 PM works.", offer, monday) == ("accepted", "2026-11-05T14:15:00-07:00")
    assert _answer("Next week on Thursday at 2:15 PM works.", offer, monday) == ("accepted", "2026-11-12T14:15:00-07:00")
    assert _answer("Thursday next week works.", offer, monday) == ("accepted", "2026-11-12T14:15:00-07:00")
    assert _answer("Next Thursday at 2:15 PM works.", offer, monday)[0] != "accepted"


# ── a date or a clock alone: the same rule ────────────────────────────

NEAR = "Hi Morgan, would Tue Dec 1 at 2:15 PM or Wed Dec 2 at 10:15 AM MT work? Kit"
NEAR_DAY = date(2026, 11, 20)
NEAR_TUE, NEAR_WED = "2026-12-01T14:15:00-07:00", "2026-12-02T10:15:00-07:00"


def _near(reply):
    kind, picks, _ = st.classify_reply(reply, st.times_in(NEAR, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    return kind, picks[0]["start"] if picks else None


@pytest.mark.parametrize("reply", ["Tuesday at 4 PM works. Wednesday might work too.", "Tuesday at 4 PM works. Is Wednesday free too?"])
def test_a_yes_to_another_clock_stands_when_a_later_sentence_names_a_day(reply):
    assert _near(reply) == ("counter", None)


@pytest.mark.parametrize("reply", ["Tue Dec 1 at 2:15 PM is hard, sorry. Tuesday at 4 works.",
                                   "Tue Dec 1 at 2:15 PM? I have a class. Tuesday at 4 works."])
def test_a_yes_to_another_clock_keeps_the_doubt_about_the_offered_time(reply):
    """The thread is told which offered time the answer names."""
    assert _near(reply) == ("unsure", NEAR_TUE)


@pytest.mark.parametrize("reply", [
    "Tue Dec 1 at 2:15 PM works for me.", "Tue Dec 1 at 2:15 PM, thanks!", "Tue Dec 1 at 2:15 PM",
    "Tuesday, December 1 at 2:15 PM is great.", "Let's do Dec 1 at 2:15 PM.", "December 1st at 2:15 PM works.",
    "Let's go with Tuesday, 12/1 at 2:15 PM.", "2:15 PM works.", "2:15 works for me!",
    "Tuesday at 2:15 PM your time works.", "Tue Dec 1 at 2:15 PM your time works.", "Tue Dec 1 at 2:15 PM MT works.",
    "Tue Dec 1 at 2:15 PM Mountain Time works.", "Tue Dec 1 at 2:15 PM your time (4:15 PM my time) works.",
    "Yes, 2:15 PM on Tuesday", "Yes 2:15 PM Tuesday please", "Yes. Tuesday at 2:15 PM.", "Yep, Tuesday at 2:15",
    "Yes, thanks, Tuesday at 2:15 PM please.", "Yes: Tuesday at 2:15 PM", "Yes, Tuesday at 2:15 PM MT", "Tuesday at 2:15, yes",
    "Hi Kit,\nYes. Tuesday at 2:15 PM.\nBest,\nMorgan", "Yes, Tuesday 2:15 PM, thanks!", "Tue Dec 1 at 2:15 PM works here.",
    "Yes, Tuesday at 2:15 PM, great, thanks",
    "Dec 1 works.", "Tuesday the 1st works.", "Next Tuesday, Dec 1 at 2:15 PM works.",
    "Hi Kit, thank you for the options. Tue Dec 1 at 2:15 PM would be great.",
    "Tue Dec 1 at 2:15 PM works. Can we use Zoom?", "Tue Dec 1 at 2:15 PM works. If you prefer the phone, call me.",
    "Tue Dec 1 at 2:15 PM is best; I probably just need 15 min. Phone is easier; can I call you?",
    "Tue Dec 1 at 2:15 PM works, can you send an invite?",
    "Tue Dec 1 at 2:15 PM works, let me know if you need anything first.",
    "Tue Dec 1 at 2:15 PM works; what number should I call?", "No problem, Tue Dec 1 at 2:15 PM works.",
    "No worries at all. Tue Dec 1 at 2:15 PM is fine.", "I can't do Wednesday, but Tue Dec 1 at 2:15 PM works.",
    "I can't do Wednesday, so Tue Dec 1 at 2:15 PM works.", "Wed Dec 2 does not work. Tue Dec 1 at 2:15 PM does.",
    "Tue Dec 1 at 2:15 PM works better than Wednesday.",
    "Tue Dec 1 at 2:15 PM works better than Wed Dec 2 at 10:15 AM.", "I prefer Tue Dec 1 at 2:15 PM.",
    "Tue Dec 1 at 2:15 PM works, I have to leave by 3 PM.", "Tuesday afternoon works.",
    "Dec 1 in the afternoon works for me.", "Confirmed for Tue Dec 1 at 2:15 PM.", "See you Tue Dec 1 at 2:15 PM!",
    "I can do Tue Dec 1 at 2:15 PM.", "I can make 2:15 PM on Dec 1.",
    "Looking forward to it, Tue Dec 1 at 2:15 PM it is.", "Tue Dec 1, 2:15-2:45 PM works.",
    "Tue Dec 1 at 2:15 PM works for me. Is the lab hard to find?",
    "Good morning Kit,\nTue Dec 1 at 2:15 PM works well.\nBest,\nMorgan", "Wed Dec 2 at 10:15 AM works.",
    "10:15 AM on Wednesday works great.", "Wednesday morning works.", "2:15 PM is good for me. My office or yours?",
    "Can't wait! Tue Dec 1 at 2:15 PM works.", "Tue Dec 1 at 2:15 PM works for me and I have no conflicts.",
    "I am free Tue Dec 1 at 2:15 PM.", "Tue Dec 1 at 2:15 PM please.", "12/1 at 2:15 PM works.",
    "12/1/2026 at 2:15 PM works.", "2026-12-01 at 2:15 PM works.",
    "Thanks for the quick reply. Let's lock in Tue Dec 1 at 2:15 PM. I will not need slides.",
    "Tue Dec 1 at 2:15 PM works, happy to come to you if easier.", "Tuesday at 2:15 it is, sounds good.",
    "Tue Dec 1 at 2:15 PM works for me too.", "I'm in for Tue Dec 1 at 2:15 PM.",
    "I have a slight preference for Tue Dec 1 at 2:15 PM.", "I have a hard stop at 3 but Tue Dec 1 at 2:15 PM works.",
    "Tue Dec 1 at 2:15 PM works, I have a hard stop at 3.", "Yes to Tue Dec 1 at 2:15 PM.",
    "Yes! Tue Dec 1 at 2:15 PM. I'll be in my office if you need me.", "Perfect. Dec 1, 2:15 PM it is.",
    "Tue Dec 1 at 2:15 PM MT is good on my end. Do you need slides from me?",
    "Tue Dec 1 at 2:15 PM is good.  Not sure if I told you, but I moved to the new building.",
    "Tue Dec 1 at 2:15 PM works for us (Riley will join).", "Tue Dec 1 at 2:15 PM (MT) works.",
    "Sure, Tue Dec 1 at 2:15 PM works, sorry for the late reply.",
    "Sorry for not answering earlier. Tue Dec 1 at 2:15 PM works.",
    "Tue Dec 1 at 2:15 PM works for me. I won't be able to stay past 3.",
    "Unfortunately Wednesday is no good. Tue Dec 1 at 2:15 PM works.",
    "Tue Dec 1 at 2:15 PM works! How long do you need?", "The first one, Tue Dec 1 at 2:15 PM, works best.",
    "Tue Dec 1 at 2:15 PM works best for me.", "Tue Dec 1 at 2:15 PM is the best option.",
    "Out of those, Tue Dec 1 at 2:15 PM is easiest.", "Thanks for being flexible. Tue Dec 1 at 2:15 PM is ideal.",
    "Tue Dec 1 at 2:15pm works. Looking forward to it.", "Tues Dec 1 2:15pm works",
    "tuesday dec 1 at 2:15pm works, thanks", "Dec 1, 14:15 works.", "Tue Dec 1 at 2:15 PM. Should I bring anything?",
    "Tue Dec 1 at 2:15 PM works. Do you want me to book a room?", "Tue Dec 1 at 2:15 PM works for me, talk then.",
    "Tue Dec 1 at 2:15 PM works - thank you!",
    "Tuesday Dec 1 at 2:15 PM works. I have another call at 3:30 PM so we should finish by then.",
    "I'm open Tue Dec 1 at 2:15 PM, and I can call you.",
    "Happy to meet Tue Dec 1 at 2:15 PM. Would you like me to come to your office?",
    "That's great. I'll take Tue Dec 1 at 2:15 PM.", "Tue Dec 1 at 2:15 PM works for me and Riley, no issues.",
    "Tue Dec 1 at 2:15 PM (Mountain) works.", "2:15 PM MT works for me.", "2:15 PM your time is great.",
    "2:15 PM on Dec 1 your time works.",
])
def test_a_plain_yes_that_names_the_date_or_the_clock_takes_the_time(reply):
    wed = reply.startswith(("Wed Dec 2 at", "Wednesday", "10:15"))
    assert _near(reply) == ("accepted", NEAR_WED if wed else NEAR_TUE)


@pytest.mark.parametrize("reply", [
    f"{lead} {a}{dash}{b} works best for us!"
    for lead in ("Tuesday, Dec 1 from", "Tuesday, Dec 1,", "Tuesday from")
    for dash in (" - ", " – ", "–", " to ")
    for a, b in (("2:30 PM", "3 PM MT"), ("2:30 PM MT", "3 PM MT"), ("2:30", "3:00 PM"), ("2:30 p.m.", "3 p.m."))
])
def test_a_range_with_any_dash_starts_at_its_first_clock(reply):
    offer = st.times_in("Would Tuesday, Dec 1, 2:00 to 4:00 pm MT work, or Wednesday, Dec 2, 9:00 to 10:30 am?",
                         today=NEAR_DAY, tz=TZ)
    state, picks, others = st.classify_reply(reply, offer, today=NEAR_DAY, tz=TZ)
    assert (state, others) == ("accepted", [])
    assert (picks[0]["start"][:16], picks[0]["end"][:16]) == ("2026-12-01T14:30", "2026-12-01T15:00")


@pytest.mark.parametrize("reply", [
    "Tue Dec 1 at 2:15 PM does not work.", "Tue Dec 1 at 2:15 PM doesn't work for me, sorry.",
    "I can't make Tue Dec 1 at 2:15 PM.", "I am not free Tue Dec 1 at 2:15 PM.",
    "Unfortunately I have a class on Tue Dec 1 at 2:15 PM.", "I'm teaching Tue Dec 1 at 2:15 PM.",
    "Does Tue Dec 1 at 2:15 PM work?", "Is Tue Dec 1 at 2:15 PM still open?",
    "Would Tue Dec 1 at 2:15 PM work for you?", "Tue Dec 1 at 2:15 PM works, or would later be better?",
    "Tue Dec 1 at 2:15 PM works if we can use Zoom.", "If we can use Zoom, Tue Dec 1 at 2:15 PM works.",
    "Tue Dec 1 at 2:15 PM works unless my class moves.", "Tue Dec 1 at 2:15 PM works as long as it is short.",
    "Tue Dec 1 at 2:15 PM might work.", "Maybe Tue Dec 1 at 2:15 PM.",
    "Tue Dec 1 at 2:15 PM should work, will confirm tomorrow.",
    "Tue Dec 1 at 2:15 PM would work, but Wednesday is better.", "Tue Dec 1 after 2:15 PM works.",
    "Any time after 2:15 PM on Tue Dec 1 works.", "Tue Dec 1 before 2:15 PM works.",
    "Tue Dec 1 at 3:15 PM works better than Tue Dec 1 at 2:15 PM.", "Tue Dec 1 at 3:15 PM works.",
    "Tue Dec 1 at 2:15 PM or 3:15 PM works.", "Tue Dec 1 at 2:15 PM or Wed Dec 2 at 10:15 AM works.", "Either works.",
    "2:15 PM works if we can use Zoom.", "2:15 PM does not work.", "Does 2:15 PM work?", "Is 2:15 PM your time?",
    "2:15 PM might work.", "After 2:15 PM works.", "3:15 PM works better than 2:15 PM.",
    "I would rather meet at 3 PM than 2:15 PM.", "2:15 PM my time works.", "Tue Dec 1 at 2:15 PM my time works.",
    "Tue Dec 1 at 2:15 PM London time works.", "Tue Dec 1 at 2:15 PM Boston time works.",
    "Tue Dec 1 at 2:15 PM works (my time).", "Tue Dec 1 at 2:15 PM (our time) works.", "Tuesday morning works.",
    "Dec 1 in the morning works.", "Tuesday evening works.", "Wednesday afternoon works.",
    "Thanks for offering Tue Dec 1 at 2:15 PM. None of these work.",
    "Thanks for offering Tue Dec 1 at 2:15 PM. Neither works for me.", "Tue Dec 1 at 2:15 PM is not good, sorry.",
    "Dec 1 doesn't work.", "Tue Dec 1 at 2:15 PM is taken now.", "Is it OK to move Tue Dec 1 at 2:15 PM to later?",
    "Dec 1 works if it is after 3.", "Tue Dec 1 at 2:15 PM is hard for me.",
    "I could do Tue Dec 1 at 2:15 PM, though 3 PM would be better.", "Tue Dec 1 at 2:15 AM works.",
    "Let me check whether Tue Dec 1 at 2:15 PM works.", "Tue Dec 1 no longer works at 2:15 PM.",
    "Tue Dec 1 at 2:15 PM is too early for me.", "Tue Dec 1 at 2:15 PM isn't possible.",
    "I'm not sure about Tue Dec 1 at 2:15 PM.", "Not Tue Dec 1 at 2:15 PM please.",
    "Can we do Tue Dec 1 at 2:15 PM on Zoom?", "Could we move Tue Dec 1 at 2:15 PM by an hour?",
    "Tue Dec 1 at 2:15 PM works provided the room is free.", "Tue Dec 1 at 2:15 PM works assuming my flight lands.",
    "Tue Dec 1 at 2:15 PM works. Only if we can use Zoom though.", "Any time after Tue Dec 1 at 2:15 PM works.",
    "Tue Dec 1 from 2:15 PM works.", "Tue Dec 1 at 2:15 PM or later works.", "Not before 2:15 PM on Tue Dec 1.",
    "How about Tue Dec 1 at 2:45 PM?", "Tue Dec 1 at 2:15 PM won't work, Wednesday might.",
    "I am away Tue Dec 1 at 2:15 PM.", "I'm out Tue Dec 1 at 2:15 PM.", "Tue Dec 1 at 2:15 PM is a conflict for me.",
    "I have a conflict Tue Dec 1 at 2:15 PM.", "Tue Dec 1 at 2:15 PM, my time, works.",
    "Tue Dec 1 at 2:15 PM in London time works.", "Sorry, Tue Dec 1 at 2:15 PM clashes with my class.",
    "Let me check Tue Dec 1 at 2:15 PM.", "Someone took Tue Dec 1 at 2:15 PM already.",
    "Is there anything other than Tue Dec 1 at 2:15 PM?", "Tue Dec 1 at 2:15 PM was good, not now.",
    "Which one, Tue Dec 1 at 2:15 PM?", "I'm busy Tue Dec 1 at 2:15 PM.", "I'm booked Tue Dec 1 at 2:15 PM.",
    "I have to skip Tue Dec 1 at 2:15 PM.", "Please cancel Tue Dec 1 at 2:15 PM.",
    "Tue Dec 1 at 2:15 PM would have worked.", "Tue Dec 1 at 2:15 PM works at noon.", "Tuesday night works.",
])
def test_a_date_or_a_clock_that_leaves_a_doubt_takes_nothing(reply):
    assert _near(reply)[0] != "accepted"


def test_a_doubted_time_is_unsure_so_that_a_thread_reads_it():
    for reply in ("Tue Dec 1 at 2:15 PM does not work.", "Does Tue Dec 1 at 2:15 PM work?",
                  "2:15 PM works if we can use Zoom.", "Tuesday morning works.", "2:15 PM my time works."):
        assert _near(reply) == ("unsure", NEAR_TUE), reply
    assert _near("Tue Dec 1 at 3:15 PM works better than Tue Dec 1 at 2:15 PM.")[0] == "counter"
    # the next message can still take it
    msgs = _conv((ME, "2026-11-20T18:00:00Z", NEAR), (THEM, "2026-11-20T19:00:00Z", "Does Tue Dec 1 at 2:15 PM work?"))
    assert st.analyze(msgs, {ME}, tz=TZ)["state"] == "awaiting-pick"
    msgs += _conv((THEM, "2026-11-20T20:00:00Z", "Tue Dec 1 at 2:15 PM works."))
    assert st.analyze(msgs, {ME}, tz=TZ)["accepted"]["start"] == NEAR_TUE


# ── what stands beside the time ("T" is "Tue Dec 1 at 2:15 PM") ────────

def _t(reply):
    return _near(re.sub(r"(?<![A-Za-z])T(?![A-Za-z])", "Tue Dec 1 at 2:15 PM", reply))


@pytest.mark.parametrize("reply", [
    "T works for me. Sorry it took so long to get back to you!", "Sorry I didn't get back to you sooner. T works.",
    "T works. Let me check on the room and get back to you.", "T works for me! Let me see if Riley can come too.",
    "T works. I need to check with Riley about the slides.", "T is good for me. The sooner the better!",
    "T works for me. A different topic: my draft is better now.", "T works great, no need to send an agenda",
    "T is perfect, I don't have anything else that day", "T works, no rush on the draft",
    "T works, sorry for not replying sooner", "T works, don't need a parking pass",
    "T works for me - no Zoom needed, I'll come by", "T works for me, unfortunately Riley can't join",
    "T works for me, I'm busy after 3", "T works, can't do Wed", "T works for me, not Wed",
    "T please, Wed is not good", "Wed Dec 2 is booked so T works", "T works for me, is Zoom ok?",
    "T works - where should we meet?", "T works for me, do you want to do Zoom or in person?",
    "T works, how does your office sound?", "T works, right?", "T works for me if it still works for you.",
    "T works if that's still open", "If it's still available, T works.", "T works, let me know once you have a room",
    "T works, maybe we can grab coffee", "T works, though I may be a few minutes late.", "T could work great for us",
    "T Denver time works", "T Utah time works",
    "T.\n\nThanks,\nMorgan\n\nIf you are not the intended recipient, you cannot use this message.",
    "T.\n\nThanks,\nMorgan\nI work part time and I am not available on Fridays.",
    "T - thank you! I'm unable to open the attachment btw.", "Tue Dec 1 between 2:15 and 2:45 PM works",
    "T works, I land at 1 PM", "T works. Is the 4:15 PM seminar still on?", "T MT / 4:15 PM my time works.",
    "T MT, which is 4:15 PM my time, works.", "T MT is 4:15 PM my time, which works.",
    "T your time / 4:15 PM mine works.", "Let's do T. I will confirm the room.",
    "T works great. Let me check who else should join.", "T works, I can't do Wednesday.",
    "2:15 PM (4:15 PM London time) works.", "2:15 PM your time, 4:15 PM my time, works.",
    "T works, let me know if you need slides", "T works for me and Riley can't join", "T, can you send an invite?",
    "T works so well for me", "T is excellent.", "T is better for me.", "Yes, T is still free.",
    "We can do T. Neither of us needs parking.", "T works for me. My cell is 555-0100 in case you can't find me.",
    "T works. I will not be able to bring the printouts.", "Tuesday it is! See you then.",
    "T works. Let me know if you can.",
    "T works.\n\nBest,\nMorgan\n\nI can't answer mail on Tuesday.", "T works for my student and me.", "T works. Would it be possible to park nearby?",
    "T works. Unrelated: could you review the form by Friday?", "T works. Please send the draft by Friday.",
    "T works. Wednesday is out, sorry.", "T works. It's out of the way, but fine.", "T works. Zoom doesn't.",
    "T works for me; I only need 15 minutes.", "T is the only time that works.", "T works. Could you share the slides by Monday?",
    "T works. My Tuesday is full otherwise.", "T works. The rest of Tuesday is full.", "T works. Tuesday is off campus day so Zoom please.",
    # the day and the clock by which they ask for something else, and an "only" that is no condition
    "T works. Could you review the form by Friday at 5 PM?", "T works. Could you review the form by 5 PM on Friday?",
    "Tuesday works. Could you review the form by Friday 5pm?", "T works; I only need 15 minutes.",
    "T works, only 30 minutes though.", "T works, only for 30 minutes.", "T works, only on that day.",
    "I can meet only on T.", "T works. I check mail only on weekdays.", "T works, only at that hour.",
    "T works. Riley can join, only by phone though.", "T works. In fact I need 15 minutes only.",
    "T works. In total we need 30 minutes only.", "T works. Only in case of snow would I cancel.",
    "T works. We cut the budget by 5 percent.", "T works. Lee may join, but only by phone.", "T works. No more than 4 people, please.",
    "Tuesday works. Could you send the form by 4?", "T works. Could you send the form by 4?", "Tuesday works. Please confirm by 5.", "T works. I only met Riley at the workshop.",
])
def test_a_word_about_something_else_undoes_no_yes(reply):
    assert _t(reply) == ("accepted", NEAR_TUE)


@pytest.mark.parametrize("reply, kind, times", [
    ("T works. Could you review the form by Friday at 5 PM?", "accepted", ["2026-12-01T14:15"]),
    ("T is hard. Could you review the form by Friday at 5 PM?", "unsure", ["2026-12-01T14:15"]),
    ("T works. Would Friday at 3 PM be better?", "counter", ["2026-12-01T15:00"]),
    ("T works. Please send the draft by Friday. 5 PM works better for me.", "counter", ["2026-12-01T17:00"]),
    ("Please confirm Wed Dec 2 at 3 PM by Friday at 5 PM.", "counter", ["2026-12-02T15:00"]),
    # a time to come, to be there or to end the meeting is no deadline, and a new sentence is not part of the ask
    ("T works. Could you let me know if I can stop by Tuesday at 4 PM?", "counter", ["2026-12-01T16:00"]),
    ("Tuesday works. Please confirm I can come by Tuesday at 4 PM.", "none", []),
    ("T works. Could you please let me know if you can be there by Tuesday at 3 PM?", "counter", ["2026-12-01T15:00"]),
    ("T works. Could you let me know if it is fine to arrive by Tuesday at 4 PM?", "counter", ["2026-12-01T16:00"]),
    ("Tuesday works. Please confirm we can arrive by Tuesday at 4 PM.", "none", []),
    *((f"T works. Can you share the slides and {come} by Tuesday at 1 PM?", "counter", ["2026-12-01T13:00"])
      for come in ("come", "stop", "drop", "swing", "be here", "be there", "start")),
    ("T is hard. Please send an invite, I can be there by Tuesday at 4 PM.", "counter", ["2026-12-01T16:00"]),
    ("T works. Please send an invite, I finish my class by Tuesday at 1 PM.", "accepted", ["2026-12-01T14:15", "2026-12-01T13:00"]),
    ("T works. Can you finish by Tuesday at 2:30 PM?", "counter", ["2026-12-01T14:30"]),
    ("T works. Can you complete your class by Tuesday at 3 PM?", "counter", ["2026-12-01T15:00"]),
    ("T works. Can you get us there by Tuesday at 1 PM?", "counter", ["2026-12-01T13:00"])])
def test_the_clock_of_a_deadline_is_no_time_they_propose(reply, kind, times):
    reply = reply.replace("T ", "Tue Dec 1 at 2:15 PM ", 1) if reply.startswith("T ") else reply
    got = st.classify_reply(reply, st.times_in(NEAR, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert got[0] == kind and [t["start"][:16] for t in got[1] + got[2]] == times


@pytest.mark.parametrize("reply", [
    "T works - my time", "T works. That's my time.", "T boston time works", "T New York City time works",
    "T in Boston works", "T works. Actually no, sorry", "T works. Wait, I have class then.",
    "Thanks for T. Those don't work for me.", "T works for Riley but not me", "T is bad for me", "T is a bad time",
    "T is out for me", "I have class T", "I teach T", "I'm flying T", "I have office hours T", "T is during my class",
    "Something came up T, sorry", "T works, but 3 would be better", "Can we push T to 3", "Need to move T",
    "T or Wednesday both work", "T works. So does Wednesday.", "T works I think, will check with Riley",
    "T works when my flight is on time", "Hold T for now", "Got it, T. Checking with my team.", "T is out.",
    "Sadly T is bad for us.", "My flight leaves T.", "T overlaps with my class.", "T is a stretch.",
    "T works. Let me check my calendar.", "T works. I will confirm the time.", "Does T work, or is Wednesday better?",
    "T works, if we can use Zoom", "T works, can we do 3 instead?", "T works. Could we do 3 PM?",
    "T works. I can't make it after all, sorry.", "2:15 PM or 4:15 PM my time works.", "T is tentatively fine.",
    "Anything but T.", "T works for Riley.", "T is earlier than I can do.", "T: teaching.",
    "T is when our group meets.", "T works only if Riley can come.", "T works, pending approval from my chair.",
    "I'd need to double check T.", "No to T.", "Tuesday does not work, sorry about T.",
    # a second word about the same time
    "T works. Not T though.", "T works, but T is hard.", "T works, T may be tricky.", "Does T work? Could T work?",
    "T works. I am out Tuesday.", "T works, Tuesday is not good.", "T works, I think.", "T, maybe.", "T works. Probably.",
    # a question whose mark stands behind a comma, or that asks about the bare time
    "Does T, the first one, work?", "Will T, on Zoom, work?", "T. Does that work?", "T, right?",
    # words that fill the time, and a week or a month beside the day
    "I have T.", "Yes, I have T.", "Thanks for T.", "Tuesday works, next week.", "Tuesday works, in January.",
    "Tuesday works, the week after.",
    # the day is gone, the yes is broken off, or it holds in one form only
    "T works. Tuesday is out, sorry.", "T works. Tuesday's full.", "T works, no wait, it doesn't.", "T works. It won't.",
    "T works only on Zoom.", "T only works on Zoom.", "T works by phone only.",
    # a request that is about the meeting, not about something else
    "T works. Can we meet by Friday?", "T works. Could we do Friday?", "T works. Could you do Friday?",
    "T works. Could you squeeze it in by Monday? That would be better.", "T works. Would you prefer to be done by Friday?",
    "T works. Could you fit me in by Friday instead?", "T works. Would you be free by Wednesday instead?",
    "T works. Could you see me by Friday instead?", "T works. Could you confirm by Monday? Wednesday would be better.",
    # what the time after the colon stands for, and a zone in small letters
    "T works, no wait.", "Yes, I'd love to meet. Conflict: T", "Yes, T est", "T est works",
])
def test_a_word_about_the_time_takes_the_yes_back(reply):
    assert _t(reply)[0] != "accepted"


@pytest.mark.parametrize("reply", [
    "T works for me, only on Zoom.", "T works for me only on Zoom.", "T works, but only in person.", "T works for me, by phone only.",
    "Tuesday after 2 PM works.", "Tuesday before 3 PM works.", "Tuesday between 2 and 4 PM works.",
    "Tuesday 2 or later works.", "Tuesday 2 onwards works.", "Tuesday 3 or earlier works.", "Tuesday 2 PM or later works.",
    "Tuesday after 2 PM works, if we can use Zoom.", "Tuesday after 2 works.", "Tuesday after 2:15 PM works.",
    "T works for me, only at my office.", "T works for me, but only remotely.", "T works for me, though only by phone.",
    "Tuesday after 2 works, only on Zoom.", "Tuesday after 1 works, only by phone.", "Tuesday after 10 works, only on Zoom.",
    "Tuesday works, I teach until 1.", "Tuesday works, my class runs until 2.",
    # what they refuse, or put on their clock, is still the time a thread is about
    "If 2:15 PM does not work, 4 PM is fine.", "Tuesday at 2:15 is hard, 4 PM is fine.", "Tuesday at 2:15 PM my time works. Only in person.",
    "T works for me, on Zoom only please.", "I can do T only on Zoom.", "T works. Only on Zoom."])
def test_a_yes_with_a_limit_opens_a_thread_on_the_offered_time(reply):
    assert _t(reply) == ("unsure", NEAR_TUE)


@pytest.mark.parametrize("reply, kind", [
    # the offered time is not inside the limit; a bare hour is one of the afternoon
    ("Tuesday between 1 and 2 PM works.", "counter"), ("Tuesday after 4 works.", "counter"), ("Tuesday after 3 works.", "counter"),
    ("Tuesday after 5 works for me.", "counter"), ("Tuesday from 4 works.", "counter"), ("Tuesday until 2:15 PM works.", "counter"),
    ("Tuesday between 1 and 2:15 PM works.", "none"),
    # a yes to another hour is that, with a condition or without
    *((f"Tuesday at 4 PM works{how}", "counter") for how in (
        ", only on Zoom.", ", by phone only.", " for me only on Zoom.", ". Only on Zoom.", " if we can use Zoom.")),
    ("Tuesday at 4 PM works, only on Zoom. Wednesday works too.", "none")])
def test_an_answer_that_leaves_the_offered_time_out_names_none(reply, kind):
    assert _t(reply) == (kind, None)


@pytest.mark.parametrize("reply", [
    "Tuesday after 2 PM works. Wednesday works too.", "Tuesday works. Wednesday after 10 AM works too.",
    "Tuesday after 2 PM works. So does Wednesday.", "Any time after 2 PM on Tuesday is fine. Wednesday is also good.",
    "T works. Wednesday after 10 AM works too.", "Tuesday works, only on Zoom. Wednesday works too.",
    "T works, only on Zoom. Wednesday works too.", "Tuesday works. Wednesday works, by phone only.",
    "2:15 PM works, only on Zoom. Wednesday after 9 works.", "Tuesday works, only on Zoom. Wednesday after 9 works too.",
    "Tuesday might work. Wednesday works, only on Zoom.", "Tuesday works if I can leave early. Wednesday works, only on Zoom.",
    "2:15 PM works. 10:15 AM works too.", "Tuesday at 2:15 works if we can use Zoom. 10:15 works.", "Tuesday might work. Wednesday might work."])
def test_a_yes_to_both_offered_times_leaves_both_open(reply):
    kind, slots, _ = st.classify_reply(reply.replace("T ", "Tue Dec 1 at 2:15 PM ", 1) if reply.startswith("T ") else reply,
                                       st.times_in(NEAR, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert kind == "several" and {s["start"] for s in slots} == {NEAR_TUE, NEAR_WED}


@pytest.mark.parametrize("reply, kind, start", [
    ("2:15 PM works for me, only on Zoom.", "unsure", NEAR_TUE), ("Tuesday at 3 works, only on Zoom.", "unsure", "2026-12-01T15:00:00-07:00"),
    ("Tuesday at 3 works if we can use Zoom.", "unsure", "2026-12-01T15:00:00-07:00"),
    ("Tuesday works, only on Zoom.", "unsure", "2026-12-01T14:00:00-07:00"),
    ("Tuesday works, only on Zoom. 4 PM does not work.", "unsure", "2026-12-01T14:00:00-07:00"),
    ("Tuesday after 1 works.", "unsure", "2026-12-01T14:00:00-07:00"), ("Tuesday before 4 works.", "unsure", "2026-12-01T14:00:00-07:00"),
    ("Tuesday until 3 works for me.", "accepted", "2026-12-01T14:00:00-07:00"),
    ("2:15 PM works. Any time after 2 is fine.", "accepted", "2026-12-01T14:15:00-07:00"), ("Tuesday at 5 PM works, only on Zoom.", "counter", None),
    # a limit on the window of a start they name adds no time
    ("Tuesday at 2:30 PM works. Tuesday before 4 PM works too.", "accepted", "2026-12-01T14:30:00-07:00"),
    ("Tuesday at 2:15 might work. Tuesday after 2 works too.", "unsure", "2026-12-01T14:15:00-07:00"),
    ("Tuesday at 2:15 might work. Tuesday works, only on Zoom.", "unsure", "2026-12-01T14:15:00-07:00"),
    # a yes to the day stands beside a no to an hour of another day
    ("Wednesday works. 2:15 PM is hard, sorry.", "unsure", "2026-12-02T10:00:00-07:00")])
def test_a_yes_in_an_offered_window_carries_the_start_it_names_in_a_window(reply, kind, start):
    offer = "Hi Morgan, would Tue Dec 1, 2-4 PM or Wed Dec 2, 10-11 AM MT work? Kit"
    got, slots, _ = st.classify_reply(reply, st.times_in(offer, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert (got, slots[0]["start"] if slots else None) == (kind, start)


@pytest.mark.parametrize("reply", ["Tuesday works.", "4 PM or 5:30 PM works.", "4 PM might work. 5:30 PM might work."])
def test_two_times_of_one_day_are_one_day_in_the_owners_zone(reply):
    """5:30 PM in Denver is the next day in UTC."""
    local = ["2026-12-01T16:00:00-07:00", "2026-12-01T17:30:00-07:00"]
    utc = ["2026-12-01T23:00:00Z", "2026-12-02T00:30:00Z"]
    assert [st.classify_reply(reply, [{"start": s} for s in o], today=NEAR_DAY, tz=TZ)[0] for o in (local, utc)] == ["none", "none"]


@pytest.mark.parametrize("reply", ["Tuesday after 9 AM works.", "Tuesday works, only on Zoom.", "Either works for me."])
def test_a_yes_that_leaves_two_times_of_one_day_leaves_both_open(reply):
    offered = st.times_in("Hi Morgan, would Tue Dec 1 at 9:30 AM or Tue Dec 1 at 2:15 PM MT work? Kit", today=NEAR_DAY, tz=TZ)
    kind, slots, _ = st.classify_reply(reply, offered, today=NEAR_DAY, tz=TZ)
    assert (kind, [s["start"] for s in slots]) == ("several", ["2026-12-01T09:30:00-07:00", NEAR_TUE])


@pytest.mark.parametrize("reply", [
    "The Tuesday draft looks good, no changes needed.", "My Tuesday class went great, not sure about grades yet",
    "The Tuesday draft looks good.",
])
def test_mail_that_names_the_day_of_a_thing_answers_no_offer(reply):
    assert _near(reply) == ("none", None)


def test_a_yes_that_gives_both_clocks_names_no_other_time():
    offered = st.times_in(NEAR, today=NEAR_DAY, tz=TZ)
    for reply in ("Tue Dec 1 at 2:15 PM MT / 4:15 PM my time works.", "Tue Dec 1 at 2:15 PM works (4:15 PM my time).",
                  "Tue Dec 1 at 4:15 PM my time works."):
        kind, picks, others = st.classify_reply(reply, offered, today=NEAR_DAY, tz=TZ)
        assert others == [] and [p["start"] for p in picks] == [NEAR_TUE], reply
        assert kind == ("unsure" if reply.startswith("Tue Dec 1 at 4:15") else "accepted"), reply


@pytest.mark.parametrize("zone, ours, theirs", [
    ("America/Denver", ("Denver", "Boulder", "Mountain", "Utah", "Colorado"), ("Boston", "London", "New York City", "Texas")),
    ("America/New_York", ("Boston", "New York", "New York City", "Eastern", "Atlanta"), ("Denver", "Utah", "Colorado", "London", "Seattle"))])
def test_the_owners_own_place_is_his_clock(zone, ours, theirs):
    tz = ZoneInfo(zone)
    offered = st.times_in("Would Tue Dec 1 at 2:15 PM or Wed Dec 2 at 10:15 AM work?", today=NEAR_DAY, tz=tz)
    for place, want in [(p, "accepted") for p in ours] + [(p, "unsure") for p in theirs]:
        reply = f"Tue Dec 1 at 2:15 PM {place} time works."
        assert st.classify_reply(reply, offered, today=NEAR_DAY, tz=tz)[0] == want, place


@pytest.mark.parametrize("reply, kind, times", [
    ("Tue Dec 1 between 2:15 and 2:45 PM works", "accepted", ["2026-12-01T14:15"]),
    ("Tue Dec 1 between 2:15 and 5:15 PM works", "unsure", ["2026-12-01T14:15"]),
    ("Tue Dec 1 between 3 and 5 PM works", "counter", ["2026-12-01T15:00"])])
def test_a_range_is_read_from_its_start(reply, kind, times):
    """Its end is no time they propose."""
    got = st.classify_reply(reply, st.times_in(NEAR, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert got[0] == kind and [t["start"][:16] for t in got[1] + got[2]] == times


def test_a_time_named_twice_is_one_time():
    assert _near("Tue Dec 1 at 2:15 PM works. See you Tue Dec 1 at 2:15 PM.") == ("accepted", NEAR_TUE)
    offered = st.times_in(NEAR, today=NEAR_DAY, tz=TZ)
    for reply in ("Does Tue Dec 1 at 2:15 PM work? Could Tue Dec 1 at 2:15 PM work?",
                  "Tue Dec 1 at 4:15 PM my time or Tue Dec 1 at 4:20 PM my time?"):
        kind, picks, _ = st.classify_reply(reply, offered, today=NEAR_DAY, tz=TZ)
        assert kind == "unsure" and len(picks) == 1, reply


def test_several_days_with_a_limit_on_the_start_take_nothing():
    kind, picks, _ = st.classify_reply("Tuesday and Wednesday after 3 PM work.", st.times_in(NEAR, today=NEAR_DAY, tz=TZ),
                                       today=NEAR_DAY, tz=TZ)
    assert kind != "accepted" and picks == []


@pytest.mark.parametrize("reply", [
    "Tuesday and Wednesday after 3 PM work", "Tuesday after 3 PM works.", "Yes, 3 PM on Tuesday", "Tuesday at 3 works."])
def test_a_yes_to_a_time_he_did_not_offer_is_a_counter_with_no_pick(reply):
    offered = st.times_in(NEAR, today=NEAR_DAY, tz=TZ)
    assert st.classify_reply(reply, offered, today=NEAR_DAY, tz=TZ) == ("counter", [], [])


@pytest.mark.parametrize("reply", [
    "Tuesday or Wednesday before noon works", "Yes, 2:15 PM on Tuesday is my class", "2:15 PM on Tuesday", "Yes",
    "Yes, 2:15 PM on Tuesday or Wednesday", "Is 2:15 PM on Tuesday ok? Yes", "Yes, I'd love to meet. Conflict: Tuesday 2:15.",
    "Yes, I'd love to meet. Busy times: Tuesday 2:15 PM", "Yes, I sent the form. The seminar moved: Tuesday at 2:15 PM.",
    "Yes, Sam is coming. His talk: Tuesday, 2:15 PM.", "Yes, thanks for the files! Reminder: Tuesday 2:15 PM, faculty meeting.",
    "Yes, I got the form.\nTuesday 2:15 PM", "Did you send the form? Yes. Tuesday 2:15 PM.", "Yes.\nThe seminar: Tuesday 2:15 PM",
    "Yes, Tuesday 2:15 PM, faculty meeting.", "Did you send the form? Yes. When? Tuesday 2:15 PM."])
def test_a_yes_that_could_mean_something_else_takes_nothing(reply):
    assert _near(reply) == ("none", None)


@pytest.mark.parametrize("reply", [
    "Yes, I got the paper. The deadline: Tuesday.", "Yes, will do, Tuesday", "Did you send the form? Yes. When? Tuesday.",
    "Definitely. Tuesday is the day of my talk", "Yes, on Tuesday I do my first talk", "Yes, please take me off the list. Tuesday",
    "Sure, will send the form.\nTuesday"])
def test_a_yes_to_something_else_takes_no_day_of_one_offered_time(reply):
    one = st.times_in("Hi Morgan, would Tue Dec 1 at 2:15 PM work? Kit", today=NEAR_DAY, tz=TZ)
    assert st.classify_reply(reply, one, today=NEAR_DAY, tz=TZ)[0] != "accepted"
    assert st.classify_reply("Yes, Tuesday", one, today=NEAR_DAY, tz=TZ)[0] == "accepted"


@pytest.mark.parametrize("reply", [
    "Tuesday works great. Looking forward to your talk on Thursday at 3 PM.", "Tuesday at 2:15 works! Is the building open at 2 PM?",
    "Tuesday works. Can you send me the slides by Friday at 5 PM?", "Tuesday at 2:15 works for me! Could you send the slides on Monday?",
    "It was great to see you Tuesday at 9 AM. Thanks again!", "Thanks, the talk on Friday at 3 PM was excellent.",
    "Tuesday works, my flight lands at 9 AM.", "Looking forward to Tuesday at 9 AM."])
def test_a_time_that_is_no_answer_is_no_counter(reply):
    assert _near(reply)[0] != "counter"


def test_a_very_long_message_is_read_in_a_moment():
    """The pieces of one sentence are joined up to a length, not one by one to the end."""
    began = time.monotonic()
    for text in ("Tue Dec 1 at " + "2 PM ET, " * 3000, "Tue Dec 1 at 2 PM" + " " * 3000 + "works", "Tue Dec 1 at " + "2 PM my time, " * 2000):
        st.offer_times({"sent": "2026-11-20T10:00:00Z", "text": text}, tz=TZ)
        _near(text)
    assert time.monotonic() - began < 8
    assert st.new_text("one" + " " * 90_000 + "\n \n\n" * 900 + "two") == "one\n\ntwo" and len(st.new_text("word " * 9000)) == st.TEXT_CHARS


def test_a_yes_to_another_hour_leaves_the_thread_open_for_the_next_answer():
    first = _conv((ME, "2026-11-20T10:00:00Z", NEAR), (THEM, "2026-11-20T15:00:00Z", "Tuesday after 3 PM works."))
    assert st.analyze(first, [ME], tz=TZ)["state"] == "awaiting-pick"
    both = _conv((ME, "2026-11-20T10:00:00Z", NEAR), (THEM, "2026-11-20T15:00:00Z", "Tuesday after 3 PM works."),
                 (THEM, "2026-11-20T16:00:00Z", "Tue Dec 1 at 2:15 PM works too."))
    assert st.analyze(both, [ME], tz=TZ)["state"] == "accepted"


@pytest.mark.parametrize("offer, starts", [
    ("Could you do Tue Dec 1 at 2 PM your time?", []),
    ("Could you do Tue Dec 1 at 2 PM or Wed Dec 2 at 3 PM? (all times are your local time)", []),
    ("Could you do Tue Dec 1 at 2 PM London time?", []),
    ("Could you do Tue Dec 1 at 2 PM my time?", ["2026-12-01T14:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 PM my time (4 PM your time)?", ["2026-12-01T14:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 PM ET?", ["2026-12-01T12:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 pm est?", []), ("Could you do Tue Dec 1 at 2 PM Colorado time?", ["2026-12-01T14:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 PM Utah time (4 PM your time)?", ["2026-12-01T14:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 PM Colorado time (4 PM your time)?", ["2026-12-01T14:00:00-07:00"]),
    ("Could you do Tue Dec 1 at 2 PM, your time permitting?", ["2026-12-01T14:00:00-07:00"])])
def test_an_offer_on_their_clock_offers_no_time(offer, starts):
    msgs = _conv((ME, "2026-11-20T10:00:00Z", offer), (THEM, "2026-11-20T15:00:00Z", "Tuesday at 2 PM works for me."))
    got = st.analyze(msgs, [ME], tz=TZ)
    assert [t["start"] for t in got["offered"]] == starts and (starts or got["state"] == "none")
    sent = [{**m, "conversation_id": "c", "toRecipients": [{"emailAddress": {"address": THEM}}]} for m in msgs[:1]]
    assert [t["start"] for t in st.offers_from_sent(sent, tz=TZ).get("c", {"times": []})["times"]] == starts


def test_an_offer_on_their_clock_ends_the_older_one():
    """A yes to "2:15 PM your time" is no yes to the 2:15 PM offered before."""
    msgs = _conv((ME, "2026-11-20T10:00:00Z", NEAR), (ME, "2026-11-20T12:00:00Z", "I meant Tue Dec 1 at 2:15 PM your time."),
                 (THEM, "2026-11-20T15:00:00Z", "Tuesday at 2:15 PM works."))
    got = st.analyze(msgs, [ME], tz=TZ)
    assert got["state"] == "none" and got["offered"] == []
    sent = [{**m, "conversation_id": "c"} for m in msgs[:2]]
    assert st.offers_from_sent(sent, tz=TZ)["c"]["times"] == [], "a later yes finds an offer nobody can place, not the older one"


BOTH = ["2026-12-01T14:00:00-07:00", "2026-12-02T10:00:00-07:00"]


@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("text, starts", [
    ("Would Tue Dec 1 at 2 PM (4 PM X) or Wed Dec 2 at 10 AM (12 PM X) work?", BOTH),
    ("Would Tue Dec 1 at 2 PM MT (4 PM X) or Wed Dec 2 at 10 AM MT (12 PM X) work?", BOTH),
    ("Would Tue Dec 1 at 2 PM (4 PM London time) or Wed Dec 2 at 10 AM (12 PM London time) work?", BOTH),
    ("Would Tue Dec 1 at 2 PM or 3 PM (4 PM or 5 PM X) work?", [BOTH[0], "2026-12-01T15:00:00-07:00"]),
    ("Would Tue Dec 1 at 4 PM or 5 PM X (2 PM or 3 PM MT) work?", [BOTH[0], "2026-12-01T15:00:00-07:00"]),
    ("Would Tue Dec 1 at 2 PM NEAR / 3 PM work?", [BOTH[0], "2026-12-01T15:00:00-07:00"]),
    ("Would Tue Dec 1 at 2 PM, 3 PM, 5 PM X work?", []), ("Would Tue Dec 1 at 2 PM or 3 PM X work?", []), ("Would Tue Dec 1 at 4 PM Y (2 PM X) work?", []),
    *((f"Would Tue Dec 1 at {pair} work?", BOTH[:1]) for pair in (
        "2 PM (that's 4 PM X)", "2 PM (which is 4 PM X)", "2 PM (so 4 PM X)", "2 PM (i.e., 4 PM X)", "2 PM, which is 4 PM X,",
        "2 PM, 4 PM X,", "2 PM / 4 PM X", "2 PM = 4 PM X", "4 PM X (2 PM)", "2 PM NEAR, 4 PM X,", "4 PM (2 PM NEAR)",
        "2 PM MT / 4 PM X", "2 pm mt (4 pm X)")),
    ("To be clear, Tue Dec 1 at 2 PM NEAR is 4 PM X.", BOTH[:1])])
def test_a_time_on_two_clocks_is_the_owners_one(text, starts, own):
    """X is the other side's time in the words of who writes, NEAR the owner's."""
    import invite_offer
    far, near = ("your time", "my time") if own else ("my time", "your time")
    text = text.replace("X", far).replace("NEAR", near).replace("Y", "Paris time")
    at = datetime(2026, 11, 20, 12, tzinfo=TZ)
    assert [t["start"] for t in st.times_in(invite_offer.offer_words(text, own, TZ, at), today=at.date(), tz=TZ)] == starts


@pytest.mark.parametrize("place, zone", [
    ("Colorado time", "America/Denver"), ("Indian Standard Time", "Asia/Kolkata"), ("India time", "Asia/Kolkata"),
    ("Arizona time", "America/Phoenix"), ("German time", "Europe/Berlin"), ("Japan time", "Asia/Tokyo")])
def test_a_place_that_no_list_knows_is_the_owners_clock_in_his_own_words_only(place, zone):
    import invite_offer
    at, tz = datetime(2026, 11, 20, 12, tzinfo=timezone.utc), ZoneInfo(zone)
    text = f"Would Tue Dec 1 at 2 PM {place} work?"
    assert invite_offer.offer_words(text, True, tz, at) == text
    for more, hours in ((f"{place} (4 PM your time)", [14]), (f"{place} or 3 PM", [14, 15])):
        words = invite_offer.offer_words(f"Would Tue Dec 1 at 2 PM {more} work?", True, tz, at)
        assert [int(t["start"][11:13]) for t in st.times_in(words, today=at.date(), tz=tz)] == hours
    assert zone == "America/Denver" or invite_offer.off_our_clock(text, False, tz, at)


@pytest.mark.parametrize("aside", [
    "OFFER? Times are in X time zone.", "OFFER? Times in X timezone.", "OFFER? These are X local time.", "(times are X time)\nOFFER?",
    "Times below are in X time zone:\nOFFER", "OFFER? (Times are in X time zone.)", "OFFER? All times are X time.", "X time:\nOFFER"])
def test_a_clock_said_once_counts_for_every_time(aside):
    import invite_offer
    at = datetime(2026, 11, 20, 12, tzinfo=TZ)
    offer = "Could we meet Tue Dec 1 at 2 PM or Wed Dec 2 at 10 AM"
    for own, far, near in ((True, "your", "my"), (False, "my", "your")):
        read = {who: st.times_in(invite_offer.offer_words(aside.replace("X", who).replace("OFFER", offer), own, TZ, at),
                                 today=at.date(), tz=TZ) for who in (far, near)}
        assert read[far] == [] and [t["start"] for t in read[near]] == BOTH
    # a sentence that names the owner's clock, or a zone, keeps its own
    said = "Tue Dec 1 at 2 PM. Wed Dec 2 at 10 AM your time. Thu Dec 3 at 2 PM ET. All times are my time."
    assert [t["start"][5:16] for t in st.times_in(invite_offer.offer_words(said, False, TZ, at), today=at.date(), tz=TZ)] == [
        "12-02T10:00", "12-03T12:00"]


@pytest.mark.parametrize("text, sent, zone, hour", [
    ("Tue Nov 24 at 2 PM Phoenix time", "2026-07-20", "America/Denver", 14), ("Tue Mar 24 at 2 PM Phoenix time", "2026-02-20", "America/Denver", None),
    ("Tue Apr 14 at 2 PM Dakar time", "2026-02-20", "Europe/London", None), ("Tue Feb 24 at 2 PM Dakar time", "2026-02-20", "Europe/London", 14),
    ("Tue Mar 10 at 2 PM Phoenix time", "2026-02-20", "America/Denver", None),
    ("Tue Apr 14 at 2 PM UTC", "2026-02-20", "Europe/London", 15)])
def test_a_place_is_read_on_the_day_the_time_names(text, sent, zone, hour):
    """Written in July, "Phoenix time" on a day in November is Denver's hour."""
    got = st.offer_times({"sent": f"{sent}T17:00:00Z", "text": text}, tz=ZoneInfo(zone))
    assert [int(t["start"][11:13]) for t in got or []] == ([hour] if hour else [])


@pytest.mark.parametrize("reply, left", [
    ("Tue Nov 10 after 2 PM works.", ["14:00", "16:00"]), ("Tue Nov 10 works, I leave at 3 PM.", ["13:00", "15:00"]),
    ("Tuesday afternoon works.", None), ("Tue Nov 10 at 2 PM works, I must leave by 3 PM.", None)])
def test_a_limit_beside_a_date_leaves_a_part_of_the_window(reply, left):
    kind, picks, _ = st.classify_reply(reply, st.times_in(FAR_WINDOW, today=TODAY, tz=TZ), today=TODAY, tz=TZ)
    limited = picks[0]["window"].get("limited")
    assert kind == "accepted" and (limited and [t[11:16] for t in limited]) == left


def test_a_part_of_the_day_cuts_a_window_that_lies_in_two():
    offer = "I have Tue Nov 10, 2026, 10:00 AM-4:00 PM MT."
    kind, picks, _ = st.classify_reply("Tuesday morning works.", st.times_in(offer, today=TODAY, tz=TZ), today=TODAY, tz=TZ)
    assert kind == "accepted" and [t[11:16] for t in picks[0]["window"]["limited"]] == ["10:00", "12:00"]


def test_a_curly_apostrophe_says_no_as_a_straight_one_does():
    import offer_check
    for word in ("won't", "won’t", "doesn’t", "can’t"):
        assert offer_check.dated_slots(f"Tue Nov 10 at 2 PM {word} work.") == [], word
    assert offer_check.dated_slots("Tue Nov 10 at 2 PM works.") != []


# ── an answer to both times, and a clock that is no start ─────────────

@pytest.mark.parametrize("reply", [
    "Tuesday or Wednesday works.", "Tuesday and Wednesday both work.", "Both work for me.", "Either works for me.", "Either works.",
    "Tue Dec 1 or Wed Dec 2 works.", "Both of those times are fine.", "Both dates work for me.", "Both should work.",
    "Either should be fine.", "Any of those work.", "All of those work for me.", "I could do either one.", "I'm free for both.",
    "I'm available both times.", "Both look good.", "Both work, though I'd prefer Tuesday."])
def test_an_answer_that_takes_both_times_leaves_both_open(reply):
    kind, slots, others = st.classify_reply(reply, st.times_in(NEAR, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert (kind, [s["start"] for s in slots], others) == ("several", [NEAR_TUE, NEAR_WED], [])


@pytest.mark.parametrize("reply, start", [
    ("Both work. Let's do Tuesday.", NEAR_TUE), ("Both work. See you Tuesday!", NEAR_TUE), ("Either is fine. Let's go with Tuesday.", NEAR_TUE),
    ("Both work for me, so let's do Tuesday at 2:15 PM.", NEAR_TUE), ("Either works for me. Let's say Wednesday at 10:15.", NEAR_WED),
    # both ways to meet, and one time
    ("Tuesday works for me. Zoom or in person, either works.", NEAR_TUE), ("Tuesday works. For the format, either is fine.", NEAR_TUE),
    ("Tuesday works for me. My office or yours, both are fine.", NEAR_TUE),
    ("Wednesday works for me. Coffee or lunch, either is good.", NEAR_WED)])
def test_the_one_time_they_choose_counts_beside_a_yes_to_both(reply, start):
    assert _near(reply) == ("accepted", start)


@pytest.mark.parametrize("reply", [
    "I'm not free for either.", "Both times don't work.", "Both would be no good.", "Both work. Never mind, sorry.",
    "Both work, but let me check my calendar first.", "Both dates work for me if we can use Zoom.",
    "Tuesday or Wednesday morning works.",
    "Neither works for me.", "Either might work.", "Does either work for you?", "Both are hard, sorry.", "Both of us can come.",
    "Tuesday or Wednesday before noon works", "Tuesday or Thursday works.", "Either way works for me."])
def test_an_answer_that_does_not_take_both_times_names_none(reply):
    assert _near(reply) == ("none", None)


@pytest.mark.parametrize("reply, want", [
    ("Tue Dec 1 after 2 PM works.", ("unsure", NEAR_TUE)), ("Tue Dec 1 after 3 PM works.", ("counter", None)),
    ("Tue Dec 1 until 4 PM works.", ("unsure", NEAR_TUE)), ("Tue Dec 1 at 2:15 PM works, I must leave by 4 PM.", ("accepted", NEAR_TUE)),
    ("Tuesday at 4 PM works. That works for me.", ("counter", None)), ("4 PM works.", ("counter", None)),
    ("Tuesday works, but my flight on Thu Dec 3 boards after 1 PM.", ("counter", None)),
    ("Tuesday works. I can't do Thu Dec 3 after 1 PM.", ("accepted", NEAR_TUE)),
    ("Tue Dec 1 at 2:15 PM or Thu Dec 3 at 1 PM works.", ("counter", None)),
    # the offered meeting must end inside it
    ("Tue Dec 1 until 2:30 PM works.", ("counter", None)), ("Tue Dec 1 before 2:30 PM works.", ("counter", None)),
    ("Tue Dec 1 before 2:45 PM works.", ("unsure", NEAR_TUE)), ("Tuesday before 2:30 PM works.", ("counter", None))])
def test_the_clock_of_a_limit_is_no_time_they_propose(reply, want):
    assert _near(reply) == want


@pytest.mark.parametrize("reply, card", [
    # a word about the place says nothing of the hour
    ("Tuesday works. 2:15 PM in my office.", True), ("Tuesday works. 2:15 PM on Zoom.", True), ("Tuesday works. 2:15 PM MT in Room 230.", True),
    ("Tuesday works. 2:15 PM is noted.", True), ("Tuesday works. 2:15 PM please.", True), ("Tuesday works. 2:15 is on my calendar.", True),
    ("Tuesday works! 2:15 PM, Zoom link to follow.", True), ("Tuesday it is. 2:15 PM in the main lobby.", True),
    ("Tuesday works. 2:15 PM is a bit late.", False), ("Tuesday works. 2:15 PM's tight.", False), ("Tuesday works. 2:15 PM MT is hard.", False),
    # another clock beside a yes to the day may be their hour: a person reads it
    ("Tuesday works. I have class at 3:30 PM.", False), ("Tuesday works. My flight leaves at 6 PM.", False)])
@pytest.mark.parametrize("offer", [NEAR, "Would Tue Dec 1 at 2:15 PM work?"])
def test_what_they_say_of_the_hour_after_a_yes_to_the_day(offer, reply, card):
    kind, slots, _ = st.classify_reply(reply, st.times_in(offer, today=NEAR_DAY, tz=TZ), today=NEAR_DAY, tz=TZ)
    assert (kind, slots[0]["start"]) == ("accepted" if card else "unsure", NEAR_TUE)


@pytest.mark.parametrize("reply, want", [
    # no space before "pm" is the same clock
    ("Tuesday at 2:15pm works.", ("accepted", NEAR_TUE)), ("2:15pm works for me.", ("accepted", NEAR_TUE)),
    ("Wednesday at 10:15am works.", ("accepted", NEAR_WED)), ("2:15am works.", ("counter", None)),
    # a yes to the day, and another hour asked for
    ("Tuesday works. How about 3?", ("counter", None)), ("Tuesday is good. What about 4?", ("counter", None)),
    ("Tuesday works for me, but how about 4?", ("counter", None)),
    ("Tuesday at 2:15pm works, but 3pm is better.", ("counter", None)), ("2:15 PM works, but 3 PM is better.", ("counter", None)),
    ("Tuesday at 2:15pm ET works.", ("counter", None)),
    ("Tuesday works. What about room 3?", ("accepted", NEAR_TUE)), ("Tuesday at 2:15 works! Is the building open at 2 PM?", ("none", None))])
def test_the_clock_or_another_hour_beside_a_yes(reply, want):
    assert _near(reply) == want


def test_a_bare_hour_that_is_the_offered_one_is_no_other_hour():
    for reply in ("Tuesday works, I can make 2.", "Tuesday works, how about 2."):
        assert st.classify_reply(reply, st.times_in("Would Tue Dec 1 at 2 PM work?", today=NEAR_DAY, tz=TZ),
                                 today=NEAR_DAY, tz=TZ)[0] == "accepted", reply
