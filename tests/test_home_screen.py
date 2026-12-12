"""The web chat's Home at the bot (preprocessor/home_screen.py, docs/webchat.md,
Home): what is left and in what order, what got done and by whom, the
calendar's next gap, travel and vacation, what changed since the last
visit, the greeting (the templates, the owner's model and its checks, the
quiet line), the vote on it, the check-ins, the `home` event, the routes,
the Settings page, and the briefing handed to Home instead of a post.
Made-up data only (tests/home_fixtures.py)."""
from __future__ import annotations

import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import chat_notify  # noqa: E402
import ea_config  # noqa: E402
import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import owner_trust  # noqa: E402
from chat import web_frontend as wf  # noqa: E402
from plain_words import JARGON  # noqa: E402

TODAY = datetime.now(F.ZONE).date()


def plain(text: str) -> None:
    assert not JARGON.search(text), text
    assert "\u2014" not in text and "\u2013" not in text, text


# ── what is left ─────────────────────────────────────────────────────

def test_left_puts_the_urgent_first_and_each_item_opens_its_place():
    got = H.left(F.sources())
    assert [(x["kind"], x["urgency"]) for x in got] == [
        ("request", "soon"), ("reply", "soon"), ("item", "soon"),
        ("request", "calm"), ("reply", "calm"), ("item", "calm")]
    req = got[0]
    assert req["href"] == "#/dm/tw41/w41" and "ask" not in req and req["project"] == "Lab"
    reply = got[1]
    assert reply["detail"] == "From Alex Kim · Waiting 4 days" and "ask" not in reply  # its Ask is a choice
    item = got[2]
    assert item["title"] == "Send the workshop review" and "ask" not in item


def test_a_row_a_card_names_is_listed_once_and_a_closed_item_not_at_all():
    src = F.sources()
    card = src.requests["waiting"][0]["card"]
    card["actions"][0]["value"] = json.dumps({"rows": ["response-r2", "deadline-w1"]})
    src.open_ids.discard("task-s2")
    titles = [x["title"] for x in H.left(src)]
    assert "Data access form" not in titles and "Send the workshop review" not in titles
    assert "Send the slides to the committee" not in titles
    assert titles.count("Re: Lab budget") == 1


def test_a_reply_counts_once_it_has_waited_a_day():
    import ledger
    assert H._reply_min_days() == ledger.reply_ladder()["draft"] == 1  # the Replies ladder's first rung
    src = F.sources()
    src.replies.append({"id": "response-r3", "subject": "Came in this morning", "from_name": "Lee",
                        "age_days": 0, "conversation_id": "conv-r3"})
    titles = [x["title"] for x in H.left(src)]
    assert "Came in this morning" not in titles and "Seminar date" in titles
    src_text = (Path(H.__file__)).read_text()
    assert 'min_days=ledger.reply_ladder()["draft"]' in src_text and "REPLY_MIN_DAYS" not in src_text


def test_a_request_names_the_conversation_its_card_came_from_or_lives_in():
    src = F.sources()
    w41, w42 = src.requests["waiting"][:2]
    w41["origin"] = {"channel": "main", "thread_key": "t 7", "kind": "main", "name": "main"}
    got = {x["id"]: x for x in H.left(src)}
    assert got["request:w41"]["conversation"] == "#/main/t%207"
    assert got["request:w42"]["conversation"] == ""  # a card that only waits in the DM
    w42.update(elsewhere=True, channel="r1", thread_key="t3")
    assert {x["id"]: x for x in H.left(src)}["request:w42"]["conversation"] == "#/r1/t3/w42"


def test_a_request_at_work_is_not_left_for_the_owner():
    src = F.sources()
    src.requests["waiting"][1]["working"] = True
    assert "Planning call" not in [x["title"] for x in H.left(src)]


# ── what got done ────────────────────────────────────────────────────

def test_done_says_whose_doing_each_was_and_counts_a_conversation_once():
    src = F.sources()
    src.closed.append(F.closed("row-c5", "A sibling row of the visit", F.at(10, 41), "detector_sibling", "conv-w40"))
    got = H.done(src)
    by = {d["title"]: (d["kind"], d["by"]) for d in got}
    assert by["Parking permit renewal"] == ("closed", "tacitus")
    assert by["Reply to the visit request"] == ("closed", "you")
    assert by["Room booking for Friday"] == ("closed", "you")
    assert "A sibling row of the visit" not in by
    assert ("answered", "you") in by.values()
    assert [d["at"] for d in got] == sorted((d["at"] for d in got), reverse=True)


def test_a_sent_draft_is_the_owners_answer_not_another_draft():
    src = F.sources()
    assert not [d for d in H.done(src) if d["kind"] == "drafted" and d["title"] == "A reply"]


def test_a_draft_that_waits_for_send_counts_once_left_for_you():
    """A draft Tacitus made is left for the owner until he sends it: its
    Send card is a request item, never a Drafted line under So far today
    as well, and the ring counts it once."""
    p = F.payload()
    waiting = [x for x in p["left"] if x["kind"] == "request" and x["title"] == "Re: Lab budget"]
    assert len(waiting) == 1
    assert not [d for d in p["done"] if d["title"] == "Re: Lab budget" or d["kind"] == "drafted"]
    assert (p["tally"]["done"], p["tally"]["left"]) == (len(p["done"]), len(p["left"]))
    assert not [x for x in p["since"]["lines"] if "drafted" in x["text"]]


def test_yesterdays_closures_are_not_today():
    src = F.sources()
    src.closed = [F.closed("row-old", "Yesterday's work", F.at(16, 0, -1), "user_confirmed")]
    src.requests = {"waiting": [], "done": [F.answered("w30", "Sent to Lee Example.", F.at(17, 0, -1))]}
    assert H.done(src) == []


# ── the calendar ─────────────────────────────────────────────────────

def test_the_next_gap_and_what_fits_in_it():
    p = F.payload()
    assert p["next"]["line"] == ("You have 50 minutes before your 2:00. "
                                 "That is enough for the first 5 things on your list.")
    assert p["next"]["event"]["title"] == "Seminar" and p["next"]["fits"] == 5


def test_in_a_meeting_the_gap_after_it_and_with_nothing_left_the_first_event_tomorrow():
    src = F.sources()
    src.now = F.at(14, 20)
    gap = H.next_gap(src, H.events(src), H.left(src))
    assert gap["line"] == "You are busy until 3:00. After that your day is open."
    src.now = F.at(15, 30)
    gap = H.next_gap(src, H.events(src), H.left(src))
    assert gap["line"] == "Nothing else is on your calendar today. Tomorrow starts at 9:30."
    src.briefing["tomorrows_events"] = []
    assert H.next_gap(src, H.events(src), [])["line"] == "Nothing else is on your calendar today."


def test_back_to_back_meetings_are_one_busy_stretch_and_the_gap_is_the_one_after_it():
    src = F.sources()
    src.now = F.at(11, 40)
    src.briefing["todays_events"] = [F.event("Review", F.at(11, 30), F.at(12, 0)),
                                     F.event("Lunch talk", F.at(12, 0), F.at(13, 0)),
                                     F.event("Office hours", F.at(13, 5), F.at(13, 30)),
                                     F.event("Seminar", F.at(14, 20), F.at(15, 0))]
    gap = H.next_gap(src, H.events(src), H.left(src))
    assert gap["line"].startswith("You are busy until 1:30. Then you have 50 minutes before your 2:20.")
    assert gap["minutes"] == 50 and "have 0 minutes" not in gap["line"]


def test_a_long_gap_is_nothing_until_and_after_midnight_it_is_late():
    src = F.sources()
    src.now = F.at(8, 0)
    src.briefing["todays_events"] = src.briefing["todays_events"][1:]  # the 2:00 alone
    gap = H.next_gap(src, H.events(src), H.left(src))
    assert gap["line"] == "Nothing is on your calendar until your 2:00. That is enough for everything on your list."
    src.now = F.at(0, 14)
    assert H.part_of_day(src) == "night"
    assert H.next_gap(src, H.events(src), H.left(src))["line"] == "It is late. Your calendar starts at 2:00."
    assert [H.part_of_day(H.Sources(now=F.at(h), zone=F.ZONE)) for h in (3, 4, 11, 12, 16, 17, 21, 22)] == [
        "night", "morning", "morning", "afternoon", "afternoon", "evening", "evening", "night"]


def test_a_declined_or_free_event_leaves_the_gap_open():
    src = F.sources()
    src.briefing["todays_events"][1]["responseStatus"] = {"response": "declined"}
    gap = H.next_gap(src, H.events(src), H.left(src))
    assert "2:00" not in gap["line"]


def test_an_evening_event_is_on_its_own_day_whatever_the_briefing_said():
    src = F.sources()
    late = F.event("Dinner", F.at(19, 30), F.at(21, 0))
    src.briefing["tomorrows_events"] = [late]  # yesterday's briefing filed it under tomorrow
    assert "Dinner" in [e["title"] for e in H.build(src)["calendar"]]


# ── travel and vacation ──────────────────────────────────────────────

def test_a_vacation_block_shows_only_what_is_on_fire():
    p = F.payload("vacation")
    assert p["mode"]["kind"] == "vacation" and p["mode"]["until"] == (TODAY + timedelta(days=3)).isoformat()
    assert p["left"] == [] and len(p["held"]) == 6 and p["tally"]["left"] == 0
    assert p["mode"]["line"].startswith("You are off until ") and p["next"] is None
    assert p["greeting"]["text"] in ("Nothing is on fire. Go enjoy your time off.",
                                     "Nothing is on fire. Close the app and go.")
    src = F.sources("vacation")
    src.briefing["today_top"][0]["title"] = f"Due {(TODAY - timedelta(days=1)).isoformat()}: Send the workshop review"
    p = H.build(src)
    assert [x["title"] for x in p["left"]] == ["Send the workshop review"]
    assert p["mode"]["line"].startswith("You are off until ")
    assert p["greeting"]["plain"]  # something overdue: the plain line


def test_out_of_office_with_no_word_is_a_vacation_and_a_conference_is_travel():
    src = F.sources()
    src.briefing["todays_events"] = [F.all_day("Busy", TODAY, 1, show="oof")]
    assert H.mode(src, H.events(src))["kind"] == "vacation"
    src.briefing["todays_events"] = [F.all_day("Robotics conference", TODAY, 2, show="free")]
    assert H.mode(src, H.events(src)) == {"kind": "travel", "until": (TODAY + timedelta(days=1)).isoformat(),
                                          "why": "calendar"}
    src.briefing["todays_events"] = [F.all_day("Office hours", TODAY, 1, show="free")]
    assert H.mode(src, H.events(src))["kind"] == "normal"


def test_travel_shows_what_cannot_wait_until_the_owner_is_back():
    p = F.payload("travel")
    assert (p["mode"]["kind"], p["mode"]["why"]) == ("travel", "travel mode")
    assert [x["title"] for x in p["left"]] == ["Re: Lab budget", "Send the workshop review"]
    assert len(p["held"]) == 4
    assert "Only what cannot wait shows here." in p["mode"]["line"] and "4 other things" in p["mode"]["line"]


def test_a_phone_in_another_time_zone_is_travel_and_an_old_trip_is_over():
    src = F.sources()
    src.device_zone = "Asia/Tokyo"
    assert H.mode(src, H.events(src)) == {"kind": "travel", "until": "", "why": "time zone"}
    src.device_zone = F.ZONE_NAME
    assert H.mode(src, H.events(src))["kind"] == "normal"
    src.travel = {"enabled": True, "timezone": "Europe/Lisbon", "until": (TODAY - timedelta(days=1)).isoformat()}
    assert H.mode(src, H.events(src))["kind"] == "normal"


# ── since the last visit ─────────────────────────────────────────────

def test_since_counts_from_the_visit_before_and_links_where_it_can():
    p = F.payload()
    lines = [x["text"] for x in p["since"]["lines"]]
    assert lines == ["2 new cards to tap.", "Tacitus closed 1 item.",
                     "You finished 3 things.", "1 conversation has a new answer."]
    assert p["since"]["lines"][0]["href"] == "#/dm/tw41/w41"
    src = F.sources()
    src.checkin = {}
    assert H.build(src)["since"] is None
    src.checkin = {"prev": src.now - 3600}
    src.reports = [{"kind": "afternoon-catchup", "text": "x", "at": src.now - 600}]
    assert {"text": f"Your afternoon update came in at {H.clock(src.now - 600, F.ZONE)}.",
            "href": "#/home/afternoon-catchup"} in H.build(src)["since"]["lines"]


WEEK_LINE = "Last week 3 of 4 finished items closed without you having to tell Tacitus, and 1 came back."


def test_the_first_visit_of_a_week_leads_with_last_weeks_closing_line():
    src = F.sources()
    src.week = {"week": "2026-W01", "line": WEEK_LINE, "finished": 4}
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    got = H.build(src)["since"]
    assert got["lines"][0] == {"text": WEEK_LINE} and ["week_finished", 4] in got["says"]
    plain(WEEK_LINE)
    # a later visit the same week: the line has been seen
    src.checkin = {"prev": H.week_began(src) + 60, "last": src.now}
    assert WEEK_LINE not in [x["text"] for x in (H.build(src)["since"] or {}).get("lines", [])]
    # last week's drafts nobody asked for follow the closing line
    src = F.sources()
    drafts = "Last week Tacitus made 5 drafts you did not ask for. You sent 3 and dropped 2."
    src.week = {"week": "2026-W01", "line": WEEK_LINE, "finished": 4,
                "drafts": {"made": 5, "sent": 3, "dropped": 2, "open": 0}, "drafts_line": drafts}
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    got = H.build(src)["since"]
    assert got["lines"][:2] == [{"text": WEEK_LINE}, {"text": drafts}] and ["week_unasked", 5] in got["says"]
    plain(drafts)
    # nothing finished last week: no line, and with nothing else new, no card
    src = F.sources()
    src.requests, src.closed, src.recent, src.reports = {}, [], [], []
    src.week = {"week": "2026-W01", "line": "", "finished": 0}
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    assert H.build(src)["since"] is None


def _scratch_history(rows: list[tuple[str, str, str]]):
    """An in-memory ledger with one close event per (id, signal, UTC stamp)."""
    import sqlite3

    import closure
    import ledger
    conn = sqlite3.connect(":memory:")
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    for rid, sig, ts in rows:
        conn.execute("INSERT INTO ledger (id, type, status, created_at, updated_at) "
                     "VALUES (?, 'task', 'completed', ?, ?)", (rid, ts, ts))
        conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor) "
                     "VALUES (?, ?, 'close', 'decisive', ?, '')", (ts, rid, sig))
    return conn


def test_home_builds_last_weeks_line_once_a_week_from_the_scorecard(monkeypatch):
    import closure_scorecard
    from datetime import timezone
    begun = H.week_began(F.sources())
    ts = datetime.fromtimestamp(begun - 6 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = _scratch_history([("a", "user_archived", ts), ("b", "user_stated", ts)])
    opened = []

    class Kept:
        """The scratch connection, which week_line's close leaves open."""
        def close(self):
            pass

        def __getattr__(self, name):
            return getattr(conn, name)

    monkeypatch.setattr(closure_scorecard, "_open_ledger", lambda: opened.append(1) or Kept())
    monkeypatch.setattr(closure_scorecard, "read_missed", lambda path=None: [])
    monkeypatch.setattr(closure_scorecard, "unasked_week", lambda today, zone: {})

    def first_of_week(tz):
        src = F.sources()
        src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
        return src
    fe, home = _home(sources=first_of_week)
    src = home.sources("")
    home.week_line(src)
    assert src.week["line"] == "Last week 1 of 2 finished items closed without you having to tell Tacitus."
    assert fe.store.meta[H.WEEK_STATE]["week"] == src.week["week"] and opened == [1]
    again = home.sources("")
    home.week_line(again)
    assert again.week == src.week and opened == [1]       # kept in Home's store: read once a week
    later = F.sources()
    later.checkin = {"prev": H.week_began(later) + 60, "last": later.now}
    home.week_line(later)
    assert later.week == {} and opened == [1]


SYNC_LINE = ("Last week the check that closes items you archive tried a lighter way to read your inbox "
             "on 670 runs. It disagreed with the full way 2 times, on 1 item. It used 1,344 mailbox "
             "requests where the full way used 20,832.")


def test_the_archive_check_line_comes_once_a_week_with_its_disagreements():
    src = F.sources()
    src.week = {"week": "2026-W01", "line": WEEK_LINE, "finished": 4,
                "sync": {"line": SYNC_LINE, "runs": 672, "compared": 670, "disagreed": 2, "rows": 1}}
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    got = H.build(src)["since"]
    assert got["lines"][:2] == [{"text": WEEK_LINE}, {"text": SYNC_LINE}]
    assert ["week_sync", 2] in got["says"]
    plain(SYNC_LINE)
    # the check compared nothing (its per-row way): no line
    src.week["sync"] = {"line": "", "runs": 0, "compared": 0, "disagreed": 0, "rows": 0}
    assert SYNC_LINE not in [x["text"] for x in H.build(src)["since"]["lines"]]
    # a later visit the same week: seen
    src.week["sync"] = {"line": SYNC_LINE, "disagreed": 2}
    src.checkin = {"prev": H.week_began(src) + 60, "last": src.now}
    assert SYNC_LINE not in [x["text"] for x in (H.build(src)["since"] or {}).get("lines", [])]


CHECK_LINE = ("Last week Tacitus double-checked 3 of 20 replies in your project rooms and changed 2 of "
              "them after a fresh look. The checks were 4% of what the chat cost.")


def test_the_reply_check_line_follows_the_closing_line_once_a_week(monkeypatch):
    src = F.sources()
    src.week = {"week": "2026-W01", "line": WEEK_LINE, "finished": 4,
                "checks": {"week": "2026-W01", "line": CHECK_LINE, "checks": 3, "catches": 2, "cost_share": 0.04}}
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    got = H.build(src)["since"]
    assert got["lines"][:2] == [{"text": WEEK_LINE}, {"text": CHECK_LINE}]
    assert ["week_checks", 3] in got["says"]
    plain(CHECK_LINE)
    # nothing finished but the check ran: its line alone
    src.week = {"week": "2026-W01", "line": "", "finished": 0, "checks": {"line": CHECK_LINE, "checks": 3}}
    assert H.build(src)["since"]["lines"][0] == {"text": CHECK_LINE}
    # the check ran on nothing: no line
    src.week = {"week": "2026-W01", "line": WEEK_LINE, "finished": 4, "checks": {"line": "", "checks": 0}}
    assert CHECK_LINE not in [x["text"] for x in H.build(src)["since"]["lines"]]
    # a later visit the same week: seen
    src.week["checks"] = {"line": CHECK_LINE, "checks": 3}
    src.checkin = {"prev": H.week_began(src) + 60, "last": src.now}
    assert CHECK_LINE not in [x["text"] for x in (H.build(src)["since"] or {}).get("lines", [])]

    # Home builds it with the closing line and keeps both in its store
    import closure_scorecard
    import reply_check_report
    monkeypatch.setattr(closure_scorecard, "week_line",
                        lambda **kw: {"week": "2026-W01", "line": WEEK_LINE, "finished": 4})
    asked = []
    monkeypatch.setattr(reply_check_report, "week_line",
                        lambda **kw: asked.append(kw) or {"week": "2026-W01", "line": CHECK_LINE, "checks": 3})
    fe, home = _home()
    fresh = F.sources()
    fresh.checkin = {"prev": H.week_began(fresh) - 3600, "last": fresh.now}
    home.week_line(fresh)
    assert fresh.week["checks"]["line"] == CHECK_LINE and len(asked) == 1
    assert fe.store.meta[H.WEEK_STATE]["checks"]["checks"] == 3
    # a reply check log that cannot be read leaves the closing line standing
    monkeypatch.setattr(reply_check_report, "week_line", lambda **kw: (_ for _ in ()).throw(OSError("x")))
    fe, home = _home()
    broken = F.sources()
    broken.checkin = {"prev": H.week_began(broken) - 3600, "last": broken.now}
    home.week_line(broken)
    assert broken.week["line"] == WEEK_LINE and "checks" not in broken.week


def test_a_failed_read_of_last_week_shows_no_line(monkeypatch):
    import closure_scorecard

    def broken():
        raise OSError("no ledger here")
    monkeypatch.setattr(closure_scorecard, "_open_ledger", broken)
    fe, home = _home()
    src = F.sources()
    src.checkin = {"prev": H.week_began(src) - 3600, "last": src.now}
    home.week_line(src)
    assert src.week == {} and H.WEEK_STATE not in fe.store.meta


# ── the greeting ─────────────────────────────────────────────────────

FACTS = {"part_of_day": "afternoon", "weekday": "Thursday", "done_today": 7, "done_by_tacitus": 3, "left": 6,
         "overdue": 0, "replies": 2, "taps": 2, "todos": 2, "mode": "normal", "held": 0, "light": "ok",
         "minutes_free": 50, "next_at": "2:00"}


# One lead of each kind, as leads() writes them (made-up kinds and times).
LEADS = [
    {"lead": "problem"},
    {"lead": "overdue", "overdue": 1, "what": "a reply"},
    {"lead": "overdue", "overdue": 3, "what": "a letter"},
    {"lead": "due", "due": 1, "what": "a draft to send"},
    {"lead": "due", "due": 2, "what": "a task"},
    {"lead": "away", "mode": "vacation", "what": ""},
    {"lead": "away", "mode": "vacation", "what": "a reply"},
    {"lead": "away", "mode": "travel", "what": "a meeting to set up"},
    {"lead": "away", "mode": "travel", "what": "", "when": "tonight"},
    {"lead": "evening", "when": "tonight", "quick": True, "back": "for the morning"},
    {"lead": "evening", "when": "now", "quick": False, "back": "until 8:00"},
    {"lead": "evening", "when": "tonight", "quick": True, "left": 1, "what": "a draft to send"},
    {"lead": "evening", "when": "tonight", "quick": True, "left": 0, "back": "for Monday morning"},
    {"lead": "news", "since": "Since 9:40", "closed": 3, "drafted": 0},
    {"lead": "news", "since": "Overnight", "closed": 1, "drafted": 2},
    {"lead": "news", "since": "Since this morning", "closed": 0, "drafted": 1},
    {"lead": "left", "left": 0},
    {"lead": "left", "left": 1, "what": "a question"},
    {"lead": "due_tomorrow", "due": 1, "what": "a letter"},
    {"lead": "calendar", "busy_until": "3:00", "open": True},
    {"lead": "calendar", "next_at": "2:00", "long": False, "last": True},
    {"lead": "calendar", "next_at": "4:00", "long": True, "last": False},
    {"lead": "calendar", "open": True, "had": True},
    {"lead": "calendar", "starts": "9:30", "tomorrow": True},
    {"lead": "first", "what": "a reply"},
    {"lead": "insight", "kind": "split_today", "closed": 14, "important_left": 2},
    {"lead": "insight", "kind": "split_today", "closed": 9, "important_left": 1},
    {"lead": "insight", "kind": "important_done", "important_closed": 2},
    {"lead": "insight", "kind": "important_done", "important_closed": 1},
    {"lead": "insight", "kind": "passed_over", "what": "a review", "days": 12, "closed_since": 31},
    {"lead": "insight", "kind": "streak", "days": 4, "each_day": 1},
    {"lead": "insight", "kind": "faster_week", "days": 2, "usual_days": 5},
    {"lead": "insight", "kind": "faster_week", "days": 1, "usual_days": 4},
    {"lead": "insight", "kind": "admin_fast", "small_days": 1, "important_days": 9},
    {"lead": "insight", "kind": "admin_fast", "small_days": 2, "important_days": 8},
]


@pytest.mark.parametrize("tone", H.TONES)
@pytest.mark.parametrize("ld", LEADS, ids=lambda ld: "-".join(str(v) for v in ld.values())[:40])
@pytest.mark.parametrize("change", [{}, {"part_of_day": "morning", "first_look": True}, {"part_of_day": "evening"},
                                    {"part_of_day": "night", "back": "for the morning"},
                                    {"part_of_day": "evening", "shape": "evening", "when": "tonight",
                                     "back": "for the morning", "held": 4}])
@pytest.mark.parametrize("level", H.LEVELS)
def test_every_template_line_is_plain_true_to_its_lead_and_never_counts_what_is_left(tone, ld, change, level):
    """Six things are left (FACTS): no template line says six, in digits or
    words; a count it says is its lead's news, and checked_line, which
    checks a line against what the model is given, keeps it; at every push
    level."""
    f = {**FACTS, **change, "lead": ld, "overdue": ld.get("overdue", 0), "level": level}
    for day in ("2026-01-01:a", "2026-01-02:b", "2026-01-03:c"):
        line = H.template(f, tone, day)
        plain(line)
        assert H.checked_line(line, f) == line, line
        assert "6" not in line and "six" not in line.lower(), line
        assert len(line) <= H.GREETING_MAX, line


def test_the_old_facts_with_no_lead_still_give_a_line_true_to_their_counts():
    for change in ({}, {"left": 0}, {"left": 1}, {"overdue": 2}, {"light": "problem"}):
        f = {**FACTS, **change}
        for tone in H.TONES:
            line = H.template(f, tone, "k")
            assert H.checked_line(line, f) == line and "6" not in line, line


def test_quiet_means_no_jokes_and_facts_only_never_asks_the_model():
    f = {**FACTS, "first_look": True, "part_of_day": "morning"}
    assert H.template({**f, "overdue": 2, "lead": {"lead": "overdue", "overdue": 2, "what": "a reply"}},
                      "breezy", "k") == "2 things are overdue, a reply first. Start there."
    assert H.template({**f, "light": "problem", "lead": {"lead": "problem"}}, "dry", "k") == \
        "Tacitus needs a look. This page may be out of date."
    cal = {**f, "lead": {"lead": "calendar", "next_at": "2:00", "long": False, "last": True}}
    assert H.template(cal, "facts", "k") == "Your next meeting is at 2:00. It is the last one today."
    assert H.template(cal, "breezy", "k") == "Morning. Your next meeting is at 2:00. It is the last one today."
    for state in ("red", "overdue"):
        assert F.payload(state)["greeting"]["plain"] is True


def test_the_models_line_is_kept_only_when_it_is_one_short_line_of_the_facts():
    ok = "Afternoon. 6 left and 50 minutes before your 2:00."
    assert H.checked_line(f' "{ok}" ', FACTS) == ok
    for bad in ("You have 9 things left.", "Line one.\nLine two.", "x" * 200, "Six left \u2014 go.",
                "Mail Pat at pat@example.org.", "**Bold** move.", "Read https://example.org now."):
        assert H.checked_line(bad, FACTS) == "", bad


@pytest.mark.parametrize("line", [
    "Afternoon. Two replies and a tap stand between you and a quiet evening.",  # 3 of 6
    "Two replies wait for you.", "Just a tap or two left.", "A few replies and you are done.",
    "Some quick taps left.", "Three things left.", "Tacitus handled 4 things. 6 left.",
    "6 things left, among them 3 replies.", "Seven left. Go.", "One reply, then coffee."])
def test_a_line_that_misstates_the_list_is_dropped(line):
    """The owner's model may speak of what is left only as the whole, or with
    parts that are each true and add up to it."""
    assert H.checked_line(line, FACTS) == "", line


@pytest.mark.parametrize("line", [
    "Afternoon. 6 things left and 50 minutes before your 2:00.",
    "Six things to go. None of them bite.", "Two replies, two taps and two to-dos. That is the lot.",
    "Tacitus handled 7 things. 6 are yours.", "Tacitus took care of 3 items, and six things wait.",
    "6 things left, 2 of them replies.", "Afternoon. Plenty of room before your 2:00.", "Halfway there."])
def test_a_line_true_to_the_list_is_kept(line):
    assert H.checked_line(line, FACTS) == line, line


def test_the_overdue_and_held_counts_are_checked_where_a_line_says_them():
    f = {**FACTS, "overdue": 1, "held": 4}
    assert H.checked_line("1 thing is overdue. 6 things in all.", f)
    assert H.checked_line("2 things are overdue.", f) == ""
    assert H.checked_line("Tacitus holds 4 things for when you are back.", f)
    assert H.checked_line("Tacitus holds 3 things for later.", f) == ""


def test_the_prompt_holds_the_lead_and_the_votes_never_a_name_or_the_list_size():
    p = F.payload()
    prompt = H.greeting_prompt(p["facts"], "breezy", ["Liked line."], ["Disliked line."])
    assert json.dumps(H.writer_facts(p["facts"]), sort_keys=True) in prompt
    for name in ("Pat", "Alex", "Sam", "Lab budget", "Seminar", "workshop"):
        assert name not in prompt
    assert "Liked line." in prompt and "Disliked line." in prompt
    assert "Never say how many things are left or done today" in prompt
    assert f"The point, in plain words: {H.template(p['facts'], 'facts', '')}" in prompt


class FakeStore:
    def __init__(self):
        self.meta: dict = {}
        self.events: list = []

    def home_get(self, name):
        return dict(self.meta.get(name) or {})

    def home_set(self, name, value):
        self.meta[name] = dict(value)


class FakeFE:
    def __init__(self):
        self.store = FakeStore()
        self.cfg = {}
        self.changed = 0

    def home_changed(self):
        self.changed += 1


def _home(state="normal", model=None, calibrate=None, clock=None, sources=None):
    fe = FakeFE()
    src = sources or (lambda tz: F.sources(state))
    return fe, H.Home(fe, clock=clock or (lambda: F.at(13, 10)), sources=src, model=model,
                      calibrate=calibrate, background=False)


def test_the_models_line_replaces_the_template_once_it_answers_and_a_bad_one_never_does():
    asked = []
    line = "Tacitus closed an item and wrote a draft this morning. Quiet one."
    fe, home = _home(model=lambda prompt: asked.append(prompt) or line)
    first = home.payload()
    assert first["greeting"]["by"] == "code"  # Home never waits: the model's line lands after it
    assert len(asked) == 1 and fe.changed == 1
    again = home.payload("", checkin=True)
    assert again["greeting"] == {"text": line, "by": "model", "tone": "breezy", "plain": False}
    # a line that counts what is left, or says a number it was not given, never shows
    for bad in ("You have 12 meetings today!", "Afternoon. 6 left, then a quiet evening.",
                "Six things to go. Tacitus closed an item."):
        fe, home = _home(model=lambda prompt: bad)
        home.payload()
        assert home.payload("", checkin=True)["greeting"]["by"] == "code" and fe.changed == 0, bad


def test_no_model_is_asked_for_the_plain_line_or_more_than_once_in_a_while():
    asked = []
    _fe, home = _home("red", model=lambda p: asked.append(p) or "x")
    home.payload()
    assert asked == []
    _fe, home = _home(model=lambda p: asked.append(p) or None)
    home.payload()
    home.payload("Asia/Tokyo")
    assert len(asked) == 1


def test_a_vote_is_a_calibration_line_under_home_and_a_down_vote_drops_the_models_line():
    got = []
    fe, home = _home(calibrate=lambda scope, note: got.append((scope, note)))
    fe.store.meta["greeting"] = {"key": "k", "text": "A line."}
    assert home.vote(True, "Afternoon. 6 left.") == {"ok": True, "vote": "up"}
    assert home.vote(False, "Six   left.") == {"ok": True, "vote": "down"}
    assert got == [("home", 'Liked the Home greeting (breezy, push plain): "Afternoon. 6 left."'),
                   ("home", 'Did not like the Home greeting (breezy, push plain): "Six left."')]
    # the vote is recorded with the push level it was written at
    home.settings["push"] = "gentle"
    home.vote(True, "A line.")
    assert got[-1] == ("home", 'Liked the Home greeting (breezy, push gentle): "A line."')
    assert fe.store.meta["greeting"] == {}


def test_the_votes_feed_the_next_prompt(monkeypatch):
    import preferences
    monkeypatch.setattr(preferences, "select", lambda scopes: {"calibration": [
        {"scope": "home", "note": 'Liked the Home greeting (breezy): "Up line."'},
        {"scope": "home", "note": 'Did not like the Home greeting (dry): "Down line."'}]})
    assert H._votes() == (["Up line."], ["Down line."])
    assert "home" in preferences.SCOPES


# ── check-ins and the event ──────────────────────────────────────────

def test_a_visit_moves_the_check_in_and_a_quick_return_does_not():
    now = [F.at(8, 0)]
    fe, home = _home(clock=lambda: now[0])
    assert home.checkin() == {"prev": None, "last": now[0]}
    now[0] += 600
    assert home.checkin()["prev"] is None  # ten minutes later: the same visit
    now[0] += H.VISIT_GAP_S + 1
    got = home.checkin()
    assert got["prev"] == F.at(8, 0) + 600 and got["last"] == now[0]


def test_the_home_event_goes_out_only_when_home_changed():
    state = ["normal"]
    now = [F.at(13, 10)]
    fe, home = _home(sources=lambda tz: F.sources(state[0]), clock=lambda: now[0])
    home.tick()
    assert fe.changed == 1
    now[0] += 60  # a minute on: the gap says 49 minutes, but nothing else moved
    home.tick()
    assert fe.changed == 1
    state[0] = "done"
    home.tick()
    assert fe.changed == 2


def test_each_payload_word_is_plain():
    for state in F.STATES:
        p = F.payload(state)
        words = [p["greeting"]["text"], p["mode"].get("line", ""), (p["next"] or {}).get("line", ""), p["day"]]
        words += [x["label"] for x in p["left"] + p["held"]] + [x.get("detail", "") for x in p["left"]]
        words += [x["text"] for x in (p["since"] or {}).get("lines", [])]
        for w in words:
            plain(w)


# ── the routes ───────────────────────────────────────────────────────

from test_web_frontend import call, make, owner  # noqa: E402


class StaticHome:
    def __init__(self):
        self.asked = []
        self.votes = []

    def payload(self, tz="", checkin=False, full=""):
        self.asked.append((tz, checkin))
        return {"greeting": {"text": "Hello."}, "tally": {"done": 1, "left": 2}}

    def vote(self, up, text):
        self.votes.append((up, text))
        return {"ok": True, "vote": "up" if up else "down"}

    def tick(self):
        return {}


@pytest.fixture
def served(tmp_path):
    f = make(tmp_path)
    f.home = StaticHome()
    f.start()
    yield f
    f.stop()


def test_the_routes_serve_home_to_any_device_that_reads_and_take_a_vote(served):
    status, _h, raw = owner(served, "GET", "/api/me")
    assert json.loads(raw)["home"] is True
    status, _h, raw = owner(served, "GET", "/api/home?tz=Europe%2FLisbon&checkin=1")
    assert status == 200 and (json.loads(raw)["tally"]["done"], json.loads(raw)["tally"]["left"]) == (1, 2)
    relay = {"X-Tacitus-Relay": "0123456789abcdef"}
    assert owner(served, "GET", "/api/home", headers=relay)[0] == 200
    assert served.home.asked == [("Europe/Lisbon", True), ("", False)]
    assert owner(served, "POST", "/api/home/vote", {"vote": "up", "text": "Hello."}, relay)[0] == 200
    assert served.home.votes == [(True, "Hello.")]
    for bad in ({"vote": "maybe", "text": "x"}, {"vote": "up"}, {"vote": "down", "text": " "}):
        assert owner(served, "POST", "/api/home/vote", bad)[0] == 400
    assert call(served, "GET", "/api/home")[0] == 401  # not the owner
    assert owner(served, "GET", "/api/home/other")[0] == 404


def test_no_home_answers_404_and_the_event_reaches_the_stream(tmp_path):
    f = make(tmp_path)
    f.start()
    try:
        assert owner(f, "GET", "/api/home")[0] == 404
        assert json.loads(owner(f, "GET", "/api/me")[2])["home"] is False
        before = f.store.max_event_seq()
        f.home_changed()
        got = f.store.events_since(before)
        assert [e[1] for e in got] == ["home"]
        assert "home" in wf.EVENT_TYPES
    finally:
        f.stop()


def test_the_store_keeps_homes_records_and_its_tick(tmp_path):
    s = wf.WebStore(tmp_path / "web" / "webchat.sqlite")
    try:
        assert s.home_get("checkin") == {} and s.home_alive(300) is False
        s.home_set("checkin", {"prev": 1.0, "last": 2.0})
        assert s.home_get("checkin") == {"prev": 1.0, "last": 2.0}
        s.home_mark()
        assert s.home_alive(300) is True
        s.home_report("morning-briefing", "The text.", at=5.0)
        assert s.home_get("report:morning-briefing") == {"text": "The text.", "at": 5.0}
    finally:
        s.close()


# ── Settings: Home ───────────────────────────────────────────────────

def test_the_settings_page_checks_and_saves_the_web_blocks_home(monkeypatch):
    import web_notify_settings as wns
    block = {"web": {"port": 1, "home": {"tone": "dry"}}}
    monkeypatch.setattr(wns, "_rewrite", lambda change, what: change(block))
    fe = FakeFE()
    fe.cfg = dict(block["web"])
    fe.home = H.Home(fe, sources=lambda tz: F.sources(), background=False)
    page = H.HomeSettings(fe)
    # a block that never stored where the owner answers: the cards come in the conversation
    assert page.get() == {"tone": "dry", "push": "plain", "briefing": "both", "answers": "thread",
                          "evening": "short"}
    assert page.save({"briefing": "post"}) == {"tone": "dry", "push": "plain", "briefing": "post",
                                               "answers": "thread", "evening": "short", "saved": True}
    assert block["web"] == {"port": 1, "home": {"tone": "dry", "push": "plain", "briefing": "post",
                                                "one_list": True, "cards": "thread", "evening": True}}
    assert fe.home.settings == {"tone": "dry", "push": "plain", "briefing": "post", "one_list": True,
                                "cards": "thread", "evening": True}
    assert fe.changed == 1
    # the push level, beside the tone
    assert page.save({"push": "push"})["push"] == "push"
    assert block["web"]["home"]["push"] == "push" and fe.home.settings["push"] == "push"
    assert page.get()["push"] == "push"
    for bad in ({}, {"tone": "loud"}, {"briefing": "slack"}, {"colour": "red"}, {"answers": "both"},
                {"one_list": False}, {"evening": True}, {"evening": "off"}, "tone", {"push": "hard"},
                {"push": "facts"}):
        with pytest.raises(ValueError) as e:
            page.save(bad)
        plain(str(e.value))
    assert H.home_settings({"home": {"tone": "nope", "briefing": "nope", "push": "nope"}}) == \
        {"tone": "breezy", "push": "plain", "briefing": "both", "one_list": True, "cards": "thread",
         "evening": True}


def test_every_stored_place_keeps_its_behaviour_and_shows_picked(tmp_path):
    """Where you answer: a stored `cards` wins; with none, the front end's
    default does, which the web chat's store records when it first opens:
    "thread" for a store made now (a new install), "dm" for one from before
    the choice (its cards gathered in the DM: On Home). The old In Action
    requests (`"one_list": false`, which stored "dm") keeps its cards
    gathered too and shows On Home picked; one list is on for all, and
    nothing is written. The front end reads the same rule
    (WebFrontend.cards_in_thread)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "botcore"))
    from botcore.chat.web_frontend import CARDS_DEFAULT_KEY, WebFrontend, WebStore
    for home, default, cards, answers in (
            ({}, "thread", "thread", "thread"), ({"tone": "dry"}, "dm", "dm", "home"),
            ({"one_list": True}, "dm", "dm", "home"), ({"one_list": True}, "thread", "thread", "thread"),
            ({"one_list": False, "cards": "dm"}, "thread", "dm", "home"), ({"one_list": False}, "dm", "dm", "home"),
            ({"one_list": False}, "thread", "dm", "home"),
            ({"one_list": True, "cards": "thread"}, "dm", "thread", "thread"),
            ({"cards": "dm"}, "thread", "dm", "home"), ({"cards": "elsewhere"}, "dm", "dm", "home")):
        settings = H.home_settings({"home": home}, default)
        assert settings["cards"] == cards and settings["one_list"] is True, home
        assert H._page(settings)["answers"] == answers, home
        fe = WebFrontend.__new__(WebFrontend)
        fe.cfg, fe.home, fe.inbound = {"home": home}, object(), None
        fe.cards_default = lambda d=default: d
        assert fe.one_list is True, home
        assert fe.cards_in_thread is (answers == "thread"), home
        assert H.cards_default(fe) == default
        fe.inbound = object()  # shadow mode: never
        assert fe.cards_in_thread is False and fe.one_list is False
    # the store's own record: made now, "thread"; one from before the record, "dm"
    new = WebStore(tmp_path / "new" / "webchat.sqlite")
    assert new.cards_default() == "thread"
    new.close()
    old_path = tmp_path / "old" / "webchat.sqlite"
    old = WebStore(old_path)
    with old._lock:
        old._conn.execute("DELETE FROM meta WHERE key=?", (CARDS_DEFAULT_KEY,))
        old._conn.commit()
    old.close()
    again = WebStore(old_path)
    assert again.cards_default() == "dm"
    again.close()


def test_where_you_answer_saves_one_of_two_places(monkeypatch):
    """Settings, Home, Where you answer: On Home and In the conversation
    each write their place with one list on; the tone and the briefing stay
    as they were. A stored `"one_list": false` (In Action requests) shows On
    Home picked, with nothing written by a read, and In Action requests
    from an older copy of the app saves as On Home."""
    import web_notify_settings as wns
    block = {"web": {"home": {"tone": "facts", "briefing": "post", "one_list": False, "cards": "dm"}}}
    monkeypatch.setattr(wns, "_rewrite", lambda change, what: change(block))
    fe = FakeFE()
    fe.cfg = dict(block["web"])
    fe.home = H.Home(fe, sources=lambda tz: F.sources(), background=False)
    page = H.HomeSettings(fe)
    assert page.get()["answers"] == "home"
    assert block["web"]["home"]["one_list"] is False  # nothing written by a read
    assert page.save({"answers": "thread"})["answers"] == "thread"
    assert block["web"]["home"]["one_list"] is True and block["web"]["home"]["cards"] == "thread"
    assert page.save({"answers": "home"})["answers"] == "home"
    assert block["web"]["home"] == {"tone": "facts", "push": "plain", "briefing": "post", "one_list": True,
                                    "cards": "dm", "evening": True}
    assert page.save({"answers": "thread"})["answers"] == "thread"
    assert fe.cfg["home"]["cards"] == "thread" and page.get()["answers"] == "thread"
    assert page.save({"answers": "requests"})["answers"] == "home"
    assert block["web"]["home"]["one_list"] is True and block["web"]["home"]["cards"] == "dm"
    with pytest.raises(ValueError, match="in the conversation or on Home"):
        page.save({"answers": "elsewhere"})


# ── the briefing on Home ─────────────────────────────────────────────

def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    path.chmod(0o600)


@pytest.fixture
def web(tmp_path, monkeypatch):
    """An owner process on the web chat alone; each push recorded."""
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(ea_config, "CONFIG_FILE", tmp_path / "ea-config.json")
    import chat
    monkeypatch.setattr(chat.owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(chat_notify, "_ROOM_FE", [])
    pushes = []
    monkeypatch.setattr(wf.WebFrontend, "notify", lambda self, *a, **kw: pushes.append((a, kw)) or {"sent": 1})
    store = wf.WebStore(private / "webchat.sqlite")

    def block(frontend="web", home=None, briefings=True):
        chat_notify._ROOM_FE.clear()
        web_block = {"port": 0, "notify_push": {"briefings": briefings, "quiet": "send"}}
        if home is not None:
            web_block["home"] = home
        _write(private / "chat.json", {"frontend": frontend, "web": web_block})
    block()
    yield types.SimpleNamespace(store=store, block=block, pushes=pushes)
    store.close()


def _main(store):
    return [m["text"] for m in store.threads("main")]


def test_the_briefing_posts_in_chat_and_home_keeps_a_copy_by_default(web, capsys):
    web.store.home_mark()
    assert chat_notify.home_place("morning-briefing") == "both" and chat_notify.home_carries("morning-briefing") is False
    assert chat_notify.post("ea-assistant", "Morning Briefing, today", home="morning-briefing", _bypass_quiet=True)
    assert _main(web.store) == ["Morning Briefing, today"]
    assert web.store.home_get("report:morning-briefing")["text"] == "Morning Briefing, today"
    assert [a for a, _kw in web.pushes if a[3] == "home"] == []  # the post's own push, never a second one from Home
    assert "is on Home and posts" in capsys.readouterr().out


def test_the_briefing_goes_to_home_with_one_push_and_no_post(web, capsys):
    web.block(home={"briefing": "home"})
    web.store.home_mark()
    text = ":sunny: *Morning Briefing, today*\n1. A thing." + chat_notify.SPLIT_MARKER + "Part two."
    assert chat_notify.post("ea-assistant", text, home="morning-briefing") is True
    assert _main(web.store) == []
    kept = web.store.home_get("report:morning-briefing")
    assert kept["text"] == ":sunny: **Morning Briefing, today**\n1. A thing.\n\nPart two."  # as a post shows it
    (args, kw), = web.pushes
    assert args[0] == "Your morning is ready" and args[1] == "Tap to see your day."
    assert args[2].endswith("#/home") and args[3] == "home" and kw.get("at") is None
    assert "[home]" in capsys.readouterr().out
    assert web.store.events_since(0)[-1]


def test_the_briefing_posts_as_before_when_home_is_off_not_running_or_on_slack(web, monkeypatch):
    web.block(home={"briefing": "home"})
    assert chat_notify.post("ea-assistant", "Morning Briefing one", home="morning-briefing", _bypass_quiet=True)
    assert _main(web.store) == ["Morning Briefing one"]  # Home has not ticked
    web.store.home_mark()
    web.block(home={"briefing": "post"})
    assert chat_notify.home_carries("morning-briefing") is False
    assert chat_notify.post("ea-assistant", "Morning Briefing two", home="morning-briefing", _bypass_quiet=True)
    assert "Morning Briefing two" in _main(web.store)
    assert chat_notify.post("ea-assistant", "Weekly audit", home="weekly-audit", _bypass_quiet=True)
    assert "Weekly audit" in _main(web.store)
    web.block(frontend="slack")
    sent = []
    monkeypatch.setattr(chat_notify, "_send_slack", lambda key, parts, blocks: sent.append(parts) or True)
    assert chat_notify.home_carries("morning-briefing") is False
    assert chat_notify.post("ea-assistant", "Morning Briefing three", home="morning-briefing", _bypass_quiet=True)
    assert sent == [["Morning Briefing three"]]
    assert [a for a, _kw in web.pushes if a[3] == "home"] == []  # the posts' own pushes, never Home's


def test_the_briefings_switch_off_keeps_home_quiet(web):
    web.block(home={"briefing": "home"}, briefings=False)
    web.store.home_mark()
    assert chat_notify.post("ea-assistant", "Afternoon Update", home="afternoon-catchup") is True
    assert web.store.home_get("report:afternoon-catchup")["text"] == "Afternoon Update"
    assert web.pushes == []


def test_run_agent_names_the_two_reports_home_carries():
    src = (REPO / "run-agent.sh").read_text()
    assert 'case "$AGENT" in morning-briefing|afternoon-catchup) HOME_KIND="$AGENT" ;; esac' in src
    assert "alerts.post_to_chat('ea-assistant', msg, home=sys.argv[1], home_run=sys.argv[2]," in src
    # the remote run's own id, then the run's notice kind when it posts a status line
    assert '" "$HOME_KIND" "cron-${AGENT}-${TIMESTAMP}" "$RUN_NOTICE" <<<' in src
    assert set(chat_notify.HOME_KINDS) == set(H.REPORTS) == {"morning-briefing", "afternoon-catchup"}


def test_home_shows_todays_reports_the_newest_first_and_none_from_yesterday():
    src = F.sources()
    src.reports.append({"kind": "afternoon-catchup", "text": "The update.", "at": F.at(15, 2)})
    assert [r["title"] for r in H.build(src)["reports"]] == ["This afternoon's update", "This morning's briefing"]
    src.reports = [{**src.reports[0], "at": F.at(16, 0, -1)}]
    assert H.build(src)["reports"] == []


# ── Home lists what the post lists (the pre-send review, the rules upstream) ──

@pytest.fixture
def remote(tmp_path, monkeypatch):
    """The remote briefing on made-up data, as tests/test_briefing_review.py
    runs it: an owner-private store, no network, no model, no Graph."""
    import remote_briefing as rb
    import remote_llm as rl
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "kit@example.edu"}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(rb, "_rules", lambda: "")
    monkeypatch.setattr(rb, "_profile", lambda: "The user: a professor.")
    monkeypatch.setattr(rb, "rail", lambda c, says, **k: "")
    monkeypatch.setattr(rb, "write_reply", lambda c, says, write=None: {"ok": True, "body": says})
    monkeypatch.setattr(rb, "stage_reply", lambda c, body, run_id, **k: {"ok": True, "draft_id": "d-" + c["message_id"]})
    # The senders share the owner's domain; draft_gate's rule 7, which holds
    # such replies for his Draft it, has its own tests.
    import draft_gate
    monkeypatch.setattr(draft_gate, "UNASKED_HELD", frozenset())
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
           "drafting": "remote", "briefings": "remote", "shadow_until": "2099-01-01"}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    return rb


MAIL = [{"message_id": f"m-{k}", "conversation_id": f"c-{k}", "subject": subj, "from": f"{who.lower()}@example.edu",
         "from_name": who, "body_preview": ask, "remote_record": {"ask": ask}}
        for k, subj, who, ask in (("a", "Talk on Friday", "Pat", "Can you give the talk?"),
                                  ("b", "Slides", "Lee", "Send the slides."),
                                  ("c", "Paper section", "Ana", "Write the section."))]


def _morning(rb, review, monkeypatch):
    """One morning: a do-today item (R3) and two replies written (R1, R2);
    the review stand-in decides; the post and the run record come back."""
    b = {"new_needs_response": [dict(m) for m in MAIL], "open_obligations": [], "delta_summary": {},
         "recently_closed": []}
    plan = {"get_done_today": [{"ref": "R3", "why": "the section is due"}], "flexes": [], "needs_you": [],
            "drafts": [{"ref": "R1", "reply_must_say": "Yes."}, {"ref": "R2", "reply_must_say": "Here they are."}],
            "escalate": []}
    chat = lambda messages, **kw: (json.loads(json.dumps(plan)), {})  # noqa: E731
    return rb.run("morning-briefing", b, run_id="cron-morning-briefing-t1", now=datetime.now(F.ZONE), chat=chat,
                  review=review, queue=lambda items, agent, now: len(items), rooms=lambda *a, **k: [],
                  mark=lambda *a, **k: True)


def _home_after(text, view):
    """Home on the morning the post came from: the staged reply's Send card
    waits in Action requests, and the reply queue still names all three
    threads, as it does until the owner acts."""
    src = F.sources()
    src.reports = [{"kind": "morning-briefing", "text": text, "at": F.at(5, 0), "view": view}]
    send = F.request("w51", "send", "Send email", "Re: Slides", "To Lee")
    send["card"]["actions"][0]["value"] = json.dumps({"conversation_id": "c-b"})
    src.requests = {"waiting": [send], "done": []}
    src.replies = [{"id": "", "subject": m["subject"], "from_name": m["from_name"], "age_days": 2,
                    "conversation_id": m["conversation_id"]} for m in MAIL]
    return H.build(src)


def test_the_review_drops_one_item_and_holds_one_draft_and_home_shows_neither_as_work_or_a_draft(remote, monkeypatch):
    def review(agent, text, b, **kw):
        return {"closed": [], "closed_rows": [], "unsure_rows": [], "parked": [],
                "review": {"status": "ok", "model": "codex", "hold": {"R1": "the choice is his"},
                           "drop": {"R3": {"kind": "not-owners", "why": "Ana writes it"}},
                           "footer": ["", ":mag: *Checked before sending* by Codex."]}}
    text, rec = _morning(remote, review, monkeypatch)
    view = rec["home"]
    assert {g["conversation_id"]: g["kind"] for g in view["gone"]} == {"c-c": "not-owners", "c-a": "held"}
    assert "Paper section" not in text and "I held the reply I wrote: the choice is his." in text
    p = _home_after(text, view)
    every = p["left"] + p["held"]
    # the dropped item is nowhere: not as work, not as its reply
    assert not [x for x in every if "Paper section" in x["title"] + x.get("detail", "")]
    # the held draft is its question, never a draft ready, never a Send card
    talk = [x for x in every if "Talk on Friday" in x["title"] + x.get("detail", "")]
    assert [(x["kind"], x["label"]) for x in talk] == [("question", "Answer needed")]
    assert talk[0]["title"].startswith("I held the reply I wrote: the choice is his.")
    assert not [d for d in p["done"] if d["kind"] == "drafted" and "Talk" in d["title"]]
    # the staged reply is its Send card, once
    slides = [x for x in every if "Slides" in x["title"]]
    assert [x["kind"] for x in slides] == ["request"]
    # the briefing's own ranking is not Home's list once the post's is there
    assert "Send the workshop review" not in [x["title"] for x in every]
    assert p["unchecked"] == ""
    # the run kept the list for Home; the handoff takes it only for its own run
    remote.write_home("morning-briefing", "cron-morning-briefing-t1", view)
    assert remote.home_handoff("morning-briefing", "cron-morning-briefing-t1") == view
    assert remote.home_handoff("morning-briefing", "cron-morning-briefing-t0") is None
    assert remote.home_handoff("afternoon-catchup", "cron-morning-briefing-t1") is None


def test_a_review_that_did_not_run_gives_home_the_posts_own_words(remote, monkeypatch):
    import briefing_review as br

    def review(agent, text, b, **kw):
        return {"closed": [], "closed_rows": [], "unsure_rows": [], "parked": [],
                "review": {"status": "failed", "reason": "timeout", "model": "codex",
                           "footer": br.footer({"status": "failed", "reason": "timeout", "model": "codex"}, [])}}
    text, rec = _morning(remote, review, monkeypatch)
    note = rec["home"]["review"]["note"]
    assert note == "Not checked before sending: Codex did not answer in time. Tacitus's own checks ran."
    assert f":warning: *Not checked before sending*: {note.split(': ', 1)[1]}" in text
    p = _home_after(text, rec["home"])
    assert p["unchecked"] == note
    plain(note)
    # unchecked, the post's items are Home's: the do-today item shows as the post shows it
    assert [x["label"] for x in p["left"] if "Paper section" in x["title"]] == ["To do"]


def test_without_a_view_home_keeps_the_upstream_rules():
    """No run kept a list (the Claude lane, the review off): the briefing's
    ranking, less a row others owe before their date, a row merged into
    another and a thread the owner said gets no reply."""
    src = F.sources()
    src.reports = []
    src.briefing["open_obligations"] = [{"id": "task-s2", "merged_into": "deadline-w1"}]
    src.rows = {"deadline-w1": {"id": "deadline-w1", "type": "deadline", "status": "open",
                                "description": "Send the workshop review",
                                "owner_said": [{"said": "Not doing it. No response.", "no_reply": True}]}}
    titles = [x["title"] for x in H.left(src)]
    assert "Send the workshop review" not in titles and "Send the slides to the committee" not in titles
    src.rows = {"deadline-w1": {"id": "deadline-w1", "type": "waiting", "status": "open",
                                "description": "The panel sends its review", "deadline": "2099-01-01"}}
    src.briefing["open_obligations"] = []
    titles = [x["title"] for x in H.left(src)]
    assert "Send the workshop review" not in titles and "Send the slides to the committee" in titles


def test_a_reply_an_earlier_run_turned_into_a_question_is_that_question():
    src = F.sources()
    src.replies = [
        {"id": "r-q", "subject": "Committee seat", "from_name": "Sam", "age_days": 2, "conversation_id": "c-q",
         "queued": {"outcome": "decision", "note": "Join the committee? Yes or no."}},
        {"id": "r-l", "subject": "Thanks note", "from_name": "Lee", "age_days": 2, "conversation_id": "c-l",
         "queued": {"outcome": "left", "note": "No reply needed."}},
        {"id": "r-n", "subject": "Survey", "from_name": "Jo", "age_days": 2, "conversation_id": "c-n",
         "owner_said": [{"said": "No reply.", "no_reply": True}]}]
    got = {x["id"]: x for x in H.left(src)}
    assert (got["reply:r-q"]["kind"], got["reply:r-q"]["label"], got["reply:r-q"]["title"]) == \
        ("question", "Answer needed", "Join the committee? Yes or no.")
    assert "reply:r-l" not in got and "reply:r-n" not in got


# ── mail kept from hosted models: keep_gate's fixed words, nothing more ──

SECRET_SUBJECT, SECRET_WHO = "Applicant question about funding", "Kim Example"
SINCE = "2026-11-17T15:00:00+00:00"


def _kept_reply(level):
    return {"id": "r-k", "subject": SECRET_SUBJECT, "from_name": SECRET_WHO, "from": "kim@example.org",
            "age_days": 4, "conversation_id": "c-k", "message_id": "m-k", "since": SINCE,
            "ask": "words from the kept mail", "keep_level": level}


def _only(p: dict, *gone: str) -> None:
    """None of `gone` is anywhere in what goes to the browser."""
    sent = json.dumps(p)
    for g in gone:
        assert g not in sent, g


def test_a_local_reply_shows_its_date_alone_and_the_payload_carries_nothing_more():
    src = F.sources()
    src.replies = [_kept_reply("local")]
    p = H.build(src)
    k = next(x for x in p["left"] if x["id"] == "reply:r-k")
    assert k["title"] == "A kept message from Nov 17 needs you. Open it in Outlook."
    assert (k["label"], k["detail"], k["kept"]) == ("Reply owed", "Waiting 4 days", "local")
    assert "ask" not in k and "project" not in k
    _only(p, SECRET_SUBJECT, SECRET_WHO, "kim@example.org", "words from the kept mail")


def test_a_facts_reply_shows_its_sender_and_subject_from_the_headers_and_no_more():
    src = F.sources()
    src.replies = [_kept_reply("facts")]
    p = H.build(src)
    k = next(x for x in p["left"] if x["id"] == "reply:r-k")
    assert k["title"] == f"A kept message from {SECRET_WHO} on Nov 17 needs you: {SECRET_SUBJECT}. Open it in Outlook."
    assert "ask" not in k
    _only(p, "kim@example.org", "words from the kept mail")


@pytest.mark.parametrize("level", ["summary", "full", None])
def test_a_reply_at_summary_or_full_is_an_ordinary_reply(level):
    src = F.sources()
    src.replies = [{**_kept_reply(level), "keep_level": level} if level else
                   {k: v for k, v in _kept_reply("full").items() if k != "keep_level"}]
    k = next(x for x in H.left(src) if x["id"] == "reply:r-k")
    assert (k["title"], k["detail"]) == (SECRET_SUBJECT, f"From {SECRET_WHO} · Waiting 4 days")
    assert "ask" not in k and "kept" not in k


@pytest.mark.parametrize("level,title", [
    ("local", "A reply to the kept message is ready."),
    ("facts", "A reply to the kept message is ready: Re: Lab budget.")])
def test_a_kept_request_names_no_one_and_keeps_its_block(level, title):
    src = F.sources()
    src.requests["waiting"][0]["keep_level"] = level
    p = H.build(src)
    k = next(x for x in p["left"] if x["id"] == "request:w41")
    assert (k["title"], k["detail"], k["href"]) == (title, "", "#/dm/tw41/w41")
    assert "project" not in k
    _only(p, "Pat Example")


def test_a_kept_item_of_the_posts_list_is_its_fixed_line_with_its_link():
    src = F.sources("unchecked")
    view = src.reports[0]["view"]
    view["items"].append({"section": "needs", "ledger_id": "row-k", "conversation_id": "c-k", "head": "",
                          "kept": "local", "due": "",
                          "line": "A kept message from Nov 17 needs you. <https://outlook.example.com/k1|Open it in Outlook>."})
    k = next(x for x in H.left(src) if x["id"] == "item:row-k")
    assert (k["title"], k["link"], k["label"], k["detail"]) == (
        "A kept message from Nov 17 needs you. Open it in Outlook.", "https://outlook.example.com/k1",
        "Answer needed", "")
    assert "ask" not in k
    # a level the live check found stricter than the post's own hides the item too
    view["items"][0]["keep_level"] = "local"
    k = next(x for x in H.left(src) if x["id"] == "item:deadline-w1")
    assert k["title"] == "A kept message needs you. Open it in Outlook." and "workshop" not in json.dumps(k)


def test_a_kept_row_of_the_ranking_and_kept_rows_done_today_show_the_fixed_words():
    src = F.sources()
    src.rows = {"deadline-w1": {"id": "deadline-w1", "type": "deadline", "status": "open", "keep_level": "local",
                                "description": "Send the workshop review", "conversation_id": "c-w",
                                "from_name": SECRET_WHO, "date_identified": SINCE}}
    src.closed[0]["keep_level"] = "local"
    src.requests["done"][0]["keep_level"] = "facts"
    p = H.build(src)
    k = next(x for x in p["left"] if x["id"] == "item:deadline-w1")
    assert k["title"] == "A kept message from Nov 17 needs you. Open it in Outlook." and "ask" not in k
    titles = {d["id"]: d["title"] for d in p["done"]}
    assert titles["closed:row-c1"] == "A kept message" and titles["answered:w40"] == "A kept message"
    _only(p, "Parking permit renewal", "Sent to Lee Example", SECRET_WHO)


def test_the_keep_check_stamps_every_item_and_fails_closed():
    src = F.sources("unchecked")
    src.rows = {"deadline-w1": {"id": "deadline-w1", "conversation_id": "c-w"}}
    src.replies = [{k: v for k, v in _kept_reply("full").items() if k != "keep_level"}]
    asked = []

    def levels(items, key):
        asked.extend(items)
        return {key(i): ("facts" if i.get("conversation_id") == "c-k" else "full") for i in items}
    H.mark_keep(src, levels=levels)
    assert src.replies[0]["keep_level"] == "facts"
    assert src.requests["waiting"][0]["keep_level"] == "full"           # its card names its thread
    assert src.reports[0]["view"]["items"][0]["keep_level"] == "full"    # by its row
    assert all(c.get("conversation_id") or c.get("id") for c in asked)

    def broken(items, key):
        raise RuntimeError("the records cannot be read")
    src = F.sources("unchecked")
    src.rows = {"deadline-w1": {"id": "deadline-w1", "conversation_id": "c-w"}}
    src.replies = [{k: v for k, v in _kept_reply("full").items() if k != "keep_level"}]
    H.mark_keep(src, levels=broken)
    assert src.replies[0]["keep_level"] == "local"
    assert src.requests["waiting"][0]["keep_level"] == "local"
    assert src.rows["deadline-w1"]["keep_level"] == "local"
    p = H.build(src)
    # every part Home builds; the folded briefing is the post's own text, kept lines already fixed
    _only({k: v for k, v in p.items() if k != "reports"}, SECRET_SUBJECT, SECRET_WHO, "Re: Lab budget",
          "Pat Example", "Send the workshop review")


def test_the_real_keep_check_fails_closed_when_its_records_cannot_be_read(monkeypatch):
    import keep_gate
    monkeypatch.setattr(keep_gate, "_records", lambda: (_ for _ in ()).throw(OSError("no store")))
    src = F.sources()
    src.replies = [{k: v for k, v in _kept_reply("full").items() if k != "keep_level"}]
    H.mark_keep(src)
    assert src.replies[0]["keep_level"] == "local"


def test_a_kept_item_reaches_home_from_the_post_as_its_fixed_line_only(remote, monkeypatch):
    """The remote run hides a kept item in the post (keep_gate.kept_line);
    its entry in the list kept for Home has no title and no sender."""
    monkeypatch.setattr(remote, "outlook_links", lambda convs, **k: {c: "https://outlook.example.com/" + c for c in convs})

    def review(agent, text, b, **kw):
        return {"closed": [], "closed_rows": [], "unsure_rows": [], "parked": [],
                "review": {"status": "ok", "model": "codex", "footer": []}}
    b_mail = [dict(m) for m in MAIL]
    b_mail[2]["kept_level"] = "Facts only"
    b_mail[2]["received"] = SINCE
    b = {"new_needs_response": b_mail, "open_obligations": [], "delta_summary": {}, "recently_closed": []}
    plan = {"get_done_today": [{"ref": "R3", "why": "the section is due"}], "flexes": [], "needs_you": [],
            "drafts": [], "escalate": []}
    chat = lambda messages, **kw: (json.loads(json.dumps(plan)), {})  # noqa: E731
    text, rec = remote.run("morning-briefing", b, run_id="cron-morning-briefing-k", now=datetime.now(F.ZONE),
                           chat=chat, review=review, queue=lambda *a, **k: 0, rooms=lambda *a, **k: [],
                           mark=lambda *a, **k: True)
    item = next(i for i in rec["home"]["items"] if i["conversation_id"] == "c-c")
    assert item["kept"] in ("local", "facts") and item["head"] == ""
    assert item["line"].startswith("A kept message") and "Write the section" not in json.dumps(item)
    src = F.sources()
    src.reports = [{"kind": "morning-briefing", "text": text, "at": F.at(5, 0), "view": rec["home"]}]
    k = next(x for x in H.left(src) if x["id"] == "item:c-c")
    assert k["title"].startswith("A kept message") and k["link"] == "https://outlook.example.com/c-c"
    assert "ask" not in k


def test_find_or_ask_names_each_row_by_home_s_own_words():
    """Home.findables (docs/webchat.md, Find or ask): an item Home lists
    under its own ref and words, another open row from the row alone, a
    closed row once per mail thread with who closed it, and the people on
    the open rows; a kept row keeps its fixed words and names no person;
    one reading serves the words typed for FIND_FRESH_S."""
    src = F.sources()
    old = [F.closed("old-1", "Parking permit renewal", F.at(9, days=-9), "reply_sent", conv="c-old"),
           F.closed("old-2", "The same thread", F.at(9, days=-10), "reply_sent", conv="c-old"),
           {**F.closed("old-3", "Secret words", F.at(9, days=-11), "user_said"), "keep_level": "local"}]
    got = H.findables(src, old)
    items = {r["ref"]: r for r in got if r["kind"] == "item"}
    listed = {x["id"]: x for x in H.left(src) + H.on_hold(src)}
    assert listed and all(items[ref]["on_home"] and items[ref]["title"] == x["title"] for ref, x in listed.items())
    assert items["item:task-q1"] == {"kind": "item", "ref": "item:task-q1", "title": "Committee seat",
                                     "detail": "To do", "state": "open", "on_home": False, "rank": 2}
    assert items["closed:old-1"]["state"] == "closed" and items["closed:old-1"]["by"] == "tacitus"
    assert items["closed:old-1"]["at"] == F.at(9, days=-9) and not items["closed:old-1"]["on_home"]
    assert "closed:old-2" not in items
    assert items["closed:old-3"]["title"] == H.kept_name() and items["closed:old-3"]["by"] == "you"
    people = {r["title"]: r["detail"] for r in got if r["kind"] == "person"}
    assert people["Sam Rivera"] == "2 open to-dos" and people["Alex Kim"] == "1 open to-do"
    lid = next(k for k, row in src.rows.items() if row.get("from_name") == "Alex Kim")
    src.rows[lid]["keep_level"] = "local"
    assert "Alex Kim" not in {r["title"] for r in H.findables(src, []) if r["kind"] == "person"}
    clock = {"now": src.now}
    reads = []
    home = H.Home(types.SimpleNamespace(cfg={}), clock=lambda: clock["now"],
                  sources=lambda zone="": reads.append(zone) or F.sources(), background=False)
    first = home.findables("America/Denver")
    assert home.findables("America/Denver") is first and len(reads) == 1
    clock["now"] += H.FIND_FRESH_S + 1
    assert home.findables("America/Denver") is not first and len(reads) == 2
