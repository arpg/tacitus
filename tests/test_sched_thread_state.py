"""sched_thread_state: the thread's scheduling state from its times alone.
The user offers clock times; the next inbound that names one of them is
an acceptance, other times are a counter, none is nothing. Both message
shapes read; the Sent-folder offers index; the CLI."""
import json
import subprocess
import sys
from datetime import date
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
                       # an EA tree of its own: without one the CLI reads the live ~/.ea
                       env={"PATH": host_tools.stub_path(base="/usr/bin:/bin"), "HOME": str(Path.home()),
                            "EA_DIR": str(tmp_path / "ea")})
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


def test_a_curly_apostrophe_says_no_as_a_straight_one_does():
    import offer_check
    for word in ("won't", "won’t", "doesn’t", "can’t"):
        assert offer_check.dated_slots(f"Tue Nov 10 at 2 PM {word} work.") == [], word
    assert offer_check.dated_slots("Tue Nov 10 at 2 PM works.") != []
