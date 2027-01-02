"""The web chat's Today at the bot (preprocessor/home_screen.py, docs/webchat.md,
Today): the one list in the ranking's order, each row's reason, the count
line, what he put off himself, what got done and by whom, the calendar, the
forecast line's reading of travel and vacation, This week's measured facts, the `home`
event, the routes, the Settings page, and the briefing handed to Home
instead of a post. Made-up data only (tests/home_fixtures.py)."""
from __future__ import annotations

import json
import re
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
    Send card is a request item, never a Drafted line under Done today as
    well."""
    p = F.payload()
    waiting = [x for x in p["left"] if x["kind"] == "request" and x["title"] == "Re: Lab budget"]
    assert len(waiting) == 1
    assert not [d for d in p["done"] if d["title"] == "Re: Lab budget" or d["kind"] == "drafted"]


def test_yesterdays_closures_are_not_today():
    src = F.sources()
    src.closed = [F.closed("row-old", "Yesterday's work", F.at(16, 0, -1), "user_confirmed")]
    src.requests = {"waiting": [], "done": [F.answered("w30", "Sent to Lee Example.", F.at(17, 0, -1))]}
    assert H.done(src) == []


# ── the one list ─────────────────────────────────────────────────────

def test_the_one_list_is_the_ranking_with_what_is_still_open_at_its_tail():
    """Today lists everything that waits, in _left_all's order; what is
    still open with no change since he saw it is the tail of the same list,
    in the same order, never a fold that hides it."""
    src = F.sources()
    ranked = [x["id"] for x in H._left_all(src)]
    p = H.build(src)
    assert [x["ref"] for x in p["left"]] == ranked
    # a quiet item moves to the tail, the rest keep the ranking's order
    src = F.sources()
    import item_change
    src.showings, src.events = {}, {}
    quiet = {"reply:response-r1"}
    orig = H.seen_as
    try:
        H.seen_as = lambda s, x: "quiet" if x["id"] in quiet else "new"
        p = H.build(src)
    finally:
        H.seen_as = orig
    refs = [x["ref"] for x in p["left"]]
    assert refs[-1] == "reply:response-r1" and refs[:-1] == [r for r in ranked if r not in quiet]
    assert p["left"][-1]["why"] == "No change since you saw it" and p["left"][-1]["why_kind"] == "quiet"
    assert item_change  # the record Still open reads


def test_his_own_later_stays_off_the_list_until_its_hold_ends():
    import ledger
    src = F.sources()
    row = src.rows["response-r2"]
    row["metadata"] = json.dumps({"hold": {"at": "2026-01-01T00:00:00Z", "until": "2099-01-01"}})
    orig = ledger.is_held
    try:
        ledger.is_held = lambda r, today: r.get("id") == "response-r2"
        p = H.build(src)
    finally:
        ledger.is_held = orig
    assert "Data access form" not in [x["title"] for x in p["left"]]
    assert [x["title"] for x in p["held"]] == ["Needs response: Data access form"]  # made from its row alone


def test_a_row_snoozed_with_later_stays_off_today_until_its_date():
    """Later writes status snoozed and a snooze date to the ledger; the
    briefing's ranking was made before, so Today reads the live row. A
    snoozed "Looks done" proposal waits too. On its date it is back."""
    src = F.sources()
    titles = [x["title"] for x in H.build(src)["left"]]
    assert "Send the slides to the committee" in titles
    later = (F.fixture_day() + timedelta(days=3)).isoformat()
    src.rows["task-s2"] = dict(src.rows.get("task-s2") or {"id": "task-s2", "type": "task"},
                               status="snoozed", snooze_until=later)
    titles = [x["title"] for x in H.build(src)["left"]]
    assert "Send the slides to the committee" not in titles
    src.rows["deadline-w1"] = dict(src.rows.get("deadline-w1") or {"id": "deadline-w1", "type": "deadline"},
                                   status="snoozed", snooze_until=later,
                                   close_proposal={"at": "2026-01-01T00:00:00Z", "why": "sent"})
    refs = [x["ref"] for x in H.build(src)["left"]]
    assert "proposal:deadline-w1" not in refs and "item:deadline-w1" not in refs
    # the date comes: the row is back
    src.rows["task-s2"]["snooze_until"] = F.fixture_day().isoformat()
    titles = [x["title"] for x in H.build(src)["left"]]
    assert "Send the slides to the committee" in titles


@pytest.mark.parametrize("state", ["evening", "travel", "vacation"])
def test_nothing_is_held_back_by_the_hour_a_trip_or_a_vacation(state):
    """After work, on a trip and on a vacation the list is the day's one
    list: the code holds nothing back for later."""
    day = [x["ref"] for x in F.payload("normal")["left"]]
    p = F.payload(state)
    assert [x["ref"] for x in p["left"]] == day
    assert p["held"] == []


GONE = ("greeting", "facts", "mode", "tally", "heads", "fold", "next", "tomorrow", "evening", "since",
        "question", "clear", "unchecked", "light", "shape")


def test_the_parts_that_decided_for_him_are_gone_and_nothing_reads_them():
    p = F.payload()
    assert set(p) == {"as_of", "stale_after", "date", "heading", "left", "held", "chats", "done", "calendar",
                      "calendar_not_read",
                      "reports", "forecast", "commute"}
    assert not set(GONE) & set(p)
    src = (REPO / "preprocessor" / "home_screen.py").read_text()
    for name in ("def leads(", "def next_gap(", "def evening(", "def for_now(", "def since(", "def greeting_prompt(",
                 "def fold(", "def clear(", "def tomorrow(", "def question(", "def vote(", "def _greet("):
        assert name not in src, name
    app = (REPO / "botcore" / "botcore" / "chat" / "webui" / "app.js").read_text()
    for field in GONE + ("voted",):
        assert not re.search(rf"\bx\.{field}\b|S\.home\.{field}\b", app), field
    assert "/home/vote" not in app and "Open the first one" not in app and "done so far" not in app


def test_the_heading_is_one_count_line_built_in_code():
    src = F.sources()
    assert H.build(src)["heading"] == "6 things."
    src.briefing["today_top"][0]["title"] = f"Due {(TODAY - timedelta(days=2)).isoformat()}: Send the workshop review"
    src.briefing["today_top"][1]["title"] = f"Due {TODAY.isoformat()}: Send the slides to the committee"
    assert H.build(src)["heading"] == "6 things. 1 due today, 1 overdue."
    assert H.heading(src, []) == "Nothing waits for you."
    assert H.heading(src, [{"urgency": "calm", "due": None}]) == "1 thing."


def _chat(tk, state="needs_you", age=60.0, **x):
    return {"channel": "main", "thread_key": tk, "text": f"Talk {tk}\nmore", "state": state, "state_by": "model",
            "state_reason": "A question waits.", "last_at": F.at(13) - age, "stale": False, **x}


def test_conversations_not_done_stand_apart_from_the_list_and_its_count():
    """Each once: his move first, then someone else's, then the ones quiet
    for a week. The heading counts the list alone. One that is a row of the
    list is not said twice; one only about a listed item stays."""
    src = F.sources()
    plain = H.build(src)
    src.chats = [_chat("old", stale=True), _chat("theirs", "waiting", 1), _chat("b", age=90), _chat("a", age=30, _room="Field paper")]
    p = H.build(src)
    assert [c["title"] for c in p["chats"]] == ["Talk a", "Talk b", "Talk theirs", "Talk old"]
    assert p["chats"][0]["href"] == "#/main/a" and p["chats"][0]["project"] == "Field paper"
    assert (p["heading"], p["left"]) == (plain["heading"], plain["left"]) and plain["chats"] == []
    assert [c["title"] for c in H.chats(src, [{"href": "#/main/a"}, {"href": None}])] == ["Talk b", "Talk theirs", "Talk old"]


def test_the_store_says_which_conversations_are_not_done(tmp_path):
    """Read beside Slack too (no one list): needs_you and waiting, stale or
    not; never done, no state, or what he put aside."""
    import types
    from botcore.chat.web_frontend import WebStore
    s = WebStore(tmp_path / "webchat.sqlite")
    s.upsert_channel("main", "Ask", "main")
    for i, state in enumerate(("needs_you", "waiting", "done", "none")):
        m = s.add_message("main", mid=None, thread_key=None, author="owner", kind="message", text=state, posted_at=F.at(9, i))
        s.set_thread_state("main", m["thread_key"], state, "model", "why", judged_seq=m["seq"])
    fe = types.SimpleNamespace(store=s)
    assert sorted(r["text"] for r in H._unfinished(fe)) == ["needs_you", "waiting"]
    s.needs = lambda: [_chat("x", aside=True), _chat("y")]
    assert [r["thread_key"] for r in H._unfinished(fe)] == ["y"]


def _why(**x) -> tuple[str, str]:
    return H.reason(F.sources(), {"kind": "item", "urgency": "calm", "due": None, "label": "To do", **x})


def test_each_row_says_the_plain_reason_it_sits_where_it_does():
    src = F.sources()
    today = datetime.fromtimestamp(src.now, F.ZONE).date()
    end = lambda d: datetime.combine(d, datetime.max.time(), F.ZONE).timestamp()  # noqa: E731
    assert _why(urgency="overdue", due=end(today - timedelta(days=2))) == ("Overdue 2 days", "overdue")
    assert _why(urgency="overdue", due=end(today - timedelta(days=1))) == ("Overdue 1 day", "overdue")
    assert _why(urgency="soon", due=end(today)) == ("Due today", "due")
    assert _why(urgency="soon", due=end(today + timedelta(days=1))) == ("Due tomorrow", "due")
    assert _why(kind="request", urgency="soon", due=end(today), _why="starts") == ("Starts today", "due")
    assert _why(kind="request", urgency="soon", due=end(today), _why="expires") == ("Expires today", "due")
    assert _why(kind="request") == ("A card waits for your tap", "tap")
    assert _why(kind="proposal") == ("Looks done? Yes or no", "check")
    assert _why(kind="question") == ("Waits on your answer", "answer")
    assert _why(kind="conversation") == ("Waits on your answer in chat", "answer")
    assert _why(kind="room") == ("A new project with no room", "room")
    assert _why(kind="reply", _age=6) == ("Waiting 6 days", "waiting")
    assert _why(kind="reply", _age=6, _vip=True) == ("From someone on your list, waiting 6 days", "waiting")
    assert _why() == ("On today's briefing", "listed")
    assert _why(label="Can wait") == ("Can wait", "listed")
    assert _why(_seen="quiet", urgency="overdue") == ("No change since you saw it", "quiet")
    assert _why(kind="conversation", _stale=True) == ("Quiet for a week", "stale")
    # on the made-up day, each row's reason in the list's order
    assert [x["why"] for x in F.payload()["left"]] == [
        "Due tomorrow", "Waiting 4 days", "Due tomorrow", "A card waits for your tap", "Waiting 2 days",
        "On today's briefing"]
    for x in F.payload()["left"]:
        plain(x["why"])


def test_a_reply_from_someone_on_the_vip_list_says_so():
    src = F.sources()
    src.replies[0]["from"] = "sam.rivera@example.org"
    src.vips = frozenset({"sam.rivera@example.org"})
    got = {x["ref"]: x["why"] for x in H.build(src)["left"]}
    assert got["reply:response-r1"] == "From someone on your list, waiting 2 days"


def test_the_briefing_text_is_on_today_only_where_it_goes_to_home_alone():
    src = F.sources()
    assert H.build(src)["reports"] == []  # it is in chat
    src.briefing_place = "home"
    assert [r["title"] for r in H.build(src)["reports"]] == ["This morning's briefing"]


# ── the calendar ─────────────────────────────────────────────────────

def test_an_evening_event_is_on_its_own_day_whatever_the_briefing_said():
    src = F.sources()
    late = F.event("Dinner", F.at(19, 30), F.at(21, 0))
    src.briefing["tomorrows_events"] = [late]  # yesterday's briefing filed it under tomorrow
    assert "Dinner" in [e["title"] for e in H.build(src)["calendar"]]


def test_today_goes_out_of_date_at_midnight_or_an_events_edge():
    src = F.sources()
    p = H.build(src)
    assert p["stale_after"] == F.at(14, 0)  # the Seminar starts
    src.briefing["todays_events"] = []
    src.briefing["tomorrows_events"] = []
    assert H.build(src)["stale_after"] == F.at(0, 0, 1)


# ── the forecast line's own reading of the day (mode) ──────────────────────────

def test_out_of_office_with_no_word_is_a_vacation_and_a_conference_is_travel():
    src = F.sources()
    src.briefing["todays_events"] = [F.all_day("Busy", TODAY, 1, show="oof")]
    assert H.mode(src, H.events(src))["kind"] == "vacation"
    src.briefing["todays_events"] = [F.all_day("Robotics conference", TODAY, 2, show="free")]
    assert H.mode(src, H.events(src)) == {"kind": "travel", "until": (TODAY + timedelta(days=1)).isoformat(),
                                          "why": "calendar"}
    src.briefing["todays_events"] = [F.all_day("Office hours", TODAY, 1, show="free")]
    assert H.mode(src, H.events(src))["kind"] == "normal"


def test_a_phone_in_another_time_zone_is_travel_and_an_old_trip_is_over():
    src = F.sources()
    src.device_zone = "Asia/Tokyo"
    assert H.mode(src, H.events(src)) == {"kind": "travel", "until": "", "why": "time zone"}
    src.device_zone = F.ZONE_NAME
    assert H.mode(src, H.events(src))["kind"] == "normal"
    src.travel = {"enabled": True, "timezone": "Europe/Lisbon", "until": (TODAY - timedelta(days=1)).isoformat()}
    assert H.mode(src, H.events(src))["kind"] == "normal"


# ── This week (Settings): the measured facts Today no longer says ─────

WEEK_LINE = "Last week 3 of 4 finished items closed without you having to tell Tacitus, and 1 came back."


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


def _no_patterns(monkeypatch):
    import home_insight
    monkeypatch.setattr(home_insight, "load", lambda now, owner_signals=frozenset(): None)


def test_this_week_builds_last_weeks_line_once_a_week_from_the_scorecard(monkeypatch):
    import closure_scorecard
    import reply_check_report
    from datetime import timezone
    _no_patterns(monkeypatch)
    week_began = datetime.combine(TODAY - timedelta(days=TODAY.weekday()), datetime.min.time(), F.ZONE).timestamp()
    ts = datetime.fromtimestamp(week_began - 6 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    monkeypatch.setattr(reply_check_report, "week_line", lambda **kw: {"line": "", "checks": 0})
    import user_tz
    monkeypatch.setattr(user_tz, "zone", lambda: F.ZONE)
    fe, home = _home(clock=lambda: datetime.now(F.ZONE).timestamp())
    got = home.week()
    assert got["lines"] == ["Last week 1 of 2 finished items closed without you having to tell Tacitus."]
    assert opened == [1] and fe.store.meta[H.WEEK_STATE]["line"] == got["lines"][0]
    assert home.week() == got and opened == [1]  # kept in Home's store: read once a week
    plain(got["lines"][0])


SYNC_LINE = ("Last week the check that closes items you archive tried a lighter way to read your inbox "
             "on 670 runs. It disagreed with the full way 2 times, on 1 item. It used 1,344 mailbox "
             "requests where the full way used 20,832.")
CHECK_LINE = ("Last week Tacitus double-checked 3 of 20 replies in your project rooms and changed 2 of "
              "them after a fresh look. The checks were 4% of what the chat cost.")
DRAFTS_LINE = "Last week Tacitus made 5 drafts you did not ask for. You sent 3 and dropped 2."


def test_this_week_shows_each_weekly_line_in_its_order(monkeypatch):
    import closure_scorecard
    import reply_check_report
    import user_tz
    _no_patterns(monkeypatch)
    monkeypatch.setattr(user_tz, "zone", lambda: F.ZONE)
    monkeypatch.setattr(closure_scorecard, "week_line", lambda **kw: {
        "week": closure_scorecard.week_of(TODAY - timedelta(days=7)), "line": WEEK_LINE, "finished": 4,
        "drafts_line": DRAFTS_LINE, "sync": {"line": SYNC_LINE, "disagreed": 2}})
    monkeypatch.setattr(reply_check_report, "week_line", lambda **kw: {"line": CHECK_LINE, "checks": 3})
    _fe, home = _home(clock=lambda: datetime.now(F.ZONE).timestamp())
    assert home.week()["lines"] == [WEEK_LINE, CHECK_LINE, DRAFTS_LINE, SYNC_LINE]
    for line in (WEEK_LINE, CHECK_LINE, DRAFTS_LINE, SYNC_LINE):
        plain(line)
    # a reply check log that cannot be read leaves the closing line standing
    monkeypatch.setattr(reply_check_report, "week_line", lambda **kw: (_ for _ in ()).throw(OSError("x")))
    _fe, home = _home(clock=lambda: datetime.now(F.ZONE).timestamp())
    assert home.week()["lines"] == [WEEK_LINE, DRAFTS_LINE, SYNC_LINE]


def test_a_failed_read_of_last_week_shows_no_line(monkeypatch):
    import closure_scorecard

    def broken():
        raise OSError("no ledger here")
    _no_patterns(monkeypatch)
    monkeypatch.setattr(closure_scorecard, "_open_ledger", broken)
    fe, home = _home()
    assert home.week() == {"lines": [], "patterns": []} and H.WEEK_STATE not in fe.store.meta


def test_the_week_page_only_reads(monkeypatch):
    fe = FakeFE()
    fe.home = types.SimpleNamespace(week=lambda: {"lines": ["A line."], "patterns": []})
    page = H.WeekPage(fe)
    assert page.get() == {"lines": ["A line."], "patterns": []}
    with pytest.raises(ValueError) as e:
        page.save({"anything": 1})
    plain(str(e.value))
    pages = {}
    fe.settings_pages = pages
    H.HomeSettings(fe)
    assert isinstance(pages["week"], H.WeekPage)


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


def _home(state="normal", clock=None, sources=None):
    fe = FakeFE()
    src = sources or (lambda tz: F.sources(state))
    return fe, H.Home(fe, clock=clock or (lambda: F.at(13, 10)), sources=src, background=False)


def test_the_home_event_goes_out_only_when_home_changed():
    state = ["normal"]
    now = [F.at(13, 10)]
    fe, home = _home(sources=lambda tz: F.sources(state[0]), clock=lambda: now[0])
    home.tick()
    assert fe.changed == 1
    now[0] += 60  # a minute on: nothing on Today moved
    home.tick()
    assert fe.changed == 1
    state[0] = "done"
    home.tick()
    assert fe.changed == 2


def test_an_app_told_of_a_change_never_reads_the_copy_from_before_it():
    state = ["normal"]
    fe, home = _home(sources=lambda tz: F.sources(state[0]))
    home.tick()
    before = home.payload("America/Denver")
    state[0] = "done"  # the ledger moved right after this device read it
    home.tick()
    assert fe.changed == 2 and home.payload("America/Denver")["left"] != before["left"]


def test_home_moves_when_the_ledger_is_written_and_not_when_it_is_read(tmp_path, monkeypatch):
    import ledger
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    ledger._get_db().close()
    _fe, home = _home()
    assert not home.moved()  # the first look has nothing to compare
    ledger.get_open_entries()
    assert not home.moved()
    conn = ledger._get_db()
    conn.execute("INSERT INTO ledger (id, type, description, created_at, updated_at) VALUES ('a', 'task', 'x', 'd', 'd')")
    conn.commit()
    assert home.moved()  # written, still in the log
    conn.close()
    home.moved()
    assert not home.moved()


def test_each_payload_word_is_plain():
    for state in F.STATES:
        p = F.payload(state)
        words = [p["heading"]] + [x["why"] for x in p["left"]]
        words += [x["label"] for x in p["left"] + p["held"]] + [x.get("detail", "") for x in p["left"]]
        for w in words:
            plain(w)


# ── the routes ───────────────────────────────────────────────────────

from test_web_frontend import call, make, owner  # noqa: E402


class StaticHome:
    def __init__(self):
        self.asked = []

    def payload(self, tz=""):
        self.asked.append(tz)
        return {"heading": "2 things.", "left": [{"ref": "a"}, {"ref": "b"}]}

    def tick(self):
        return {}


@pytest.fixture
def served(tmp_path):
    f = make(tmp_path)
    f.home = StaticHome()
    f.start()
    yield f
    f.stop()


def test_the_routes_serve_today_to_any_device_that_reads(served):
    status, _h, raw = owner(served, "GET", "/api/me")
    assert json.loads(raw)["home"] is True
    status, _h, raw = owner(served, "GET", "/api/home?tz=Europe%2FLisbon&checkin=1&full=later")
    assert status == 200 and json.loads(raw)["heading"] == "2 things."
    relay = {"X-Tacitus-Relay": "0123456789abcdef"}
    assert owner(served, "GET", "/api/home", headers=relay)[0] == 200
    assert served.home.asked == ["Europe/Lisbon", ""]  # an older copy's checkin and full change nothing
    assert owner(served, "POST", "/api/home/vote", {"vote": "up", "text": "Hello."}, relay)[0] == 404  # no greeting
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
    """Where the briefing goes and where he answers; the retired settings
    (the greeting's tone and push level, the short list after work) are no
    rows: a block that holds them keeps them as they are, and an older copy
    of the app that sends one changes nothing."""
    import web_notify_settings as wns
    block = {"web": {"port": 1, "home": {"tone": "dry", "push": "push", "evening": False}}}
    monkeypatch.setattr(wns, "_rewrite", lambda change, what: change(block))
    fe = FakeFE()
    fe.cfg = dict(block["web"])
    fe.home = H.Home(fe, sources=lambda tz: F.sources(), background=False)
    page = H.HomeSettings(fe)
    # a block that never stored where the owner answers: the cards come in the conversation
    assert page.get() == {"briefing": "both", "answers": "thread"}
    assert page.save({"briefing": "post"}) == {"briefing": "post", "answers": "thread", "saved": True}
    assert block["web"] == {"port": 1, "home": {"tone": "dry", "push": "push", "evening": False, "briefing": "post",
                                                "one_list": True, "cards": "thread"}}
    assert fe.home.settings == {"briefing": "post", "one_list": True, "cards": "thread"}
    assert fe.changed == 1
    # an older copy of the app's tone, push level or after-work shape: no change, no error
    assert page.save({"tone": "facts", "push": "gentle", "evening": "whole"}) == \
        {"briefing": "post", "answers": "thread", "saved": True}
    assert block["web"]["home"]["tone"] == "dry"
    for bad in ({}, {"briefing": "slack"}, {"colour": "red"}, {"answers": "both"}, {"one_list": False}, "tone"):
        with pytest.raises(ValueError) as e:
            page.save(bad)
        plain(str(e.value))
    assert H.home_settings({"home": {"tone": "nope", "briefing": "nope", "push": "nope"}}) == \
        {"briefing": "both", "one_list": True, "cards": "thread"}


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
    assert block["web"]["home"] == {"tone": "facts", "briefing": "post", "one_list": True, "cards": "dm"}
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
    assert args[2].endswith("#/home/morning-briefing") and args[3] == "home" and kw.get("at") is None  # the report itself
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
    assert "alerts.post_to_chat('ea-assistant', msg, home=sys.argv[1], notice=sys.argv[2])" in src
    # the run's notice kind when it posts a status line; no run id: Home keeps the text alone
    assert '" "$HOME_KIND" "$RUN_NOTICE" <<<' in src and "home_run" not in src
    assert set(chat_notify.HOME_KINDS) == set(H.REPORTS) == {"morning-briefing", "afternoon-catchup"}


def test_home_shows_todays_reports_the_newest_first_and_none_from_yesterday():
    src = F.sources()
    src.briefing_place = "home"  # where it goes to Home alone; else it is in chat
    src.reports.append({"kind": "afternoon-catchup", "text": "The update.", "at": F.at(15, 2)})
    assert [r["title"] for r in H.build(src)["reports"]] == ["This afternoon's update", "This morning's briefing"]
    src.reports = [{**src.reports[0], "at": F.at(16, 0, -1)}]
    assert H.build(src)["reports"] == []


# ── Today and the post's own list (the pre-send review, the rules upstream) ──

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


def _home_after(text, view=None):
    """Home on the morning the post came from: the staged reply's Send card
    waits in Action requests, and the reply queue still names all three
    threads, as it does until the owner acts. `view`: the list the run kept,
    stored beside the text as an older run stored it."""
    src = F.sources()
    src.reports = [{"kind": "morning-briefing", "text": text, "at": F.at(5, 0),
                    **({"view": view} if view is not None else {})}]
    send = F.request("w51", "send", "Send email", "Re: Slides", "To Lee")
    send["card"]["actions"][0]["value"] = json.dumps({"conversation_id": "c-b"})
    src.requests = {"waiting": [send], "done": []}
    src.replies = [{"id": "", "subject": m["subject"], "from_name": m["from_name"], "age_days": 2,
                    "conversation_id": m["conversation_id"]} for m in MAIL]
    return H.build(src)


def _listed(p: dict) -> list[tuple]:
    return [(x["id"], x["kind"], x["title"], x.get("detail", ""), x["why"]) for x in p["left"] + p["held"]]


def test_the_reviews_drops_and_holds_stay_in_the_post_and_today_lists_the_same_items(remote, monkeypatch):
    """The review drops one item and holds one draft: the post says so.
    Today never reads the run's list: with it stored beside the text, Today
    lists the same items in the same order as without it, so the review
    hides nothing there; the dropped item is a reply owed as before, and
    the briefing's own ranking stays."""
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
    assert _listed(p) == _listed(_home_after(text)) and _listed(p)
    every = p["left"] + p["held"]
    assert [x["kind"] for x in every if x["title"] == "Paper section"] == ["reply"]
    assert [x["kind"] for x in every if "Slides" in x["title"]] == ["request"]  # the staged reply is its Send card
    assert "Send the workshop review" in [x["title"] for x in every]
    assert "I held the reply" not in json.dumps(p)
    # the run keeps the list beside it for the hosted pass, and only for its own run
    remote.write_home("morning-briefing", "cron-morning-briefing-t1", view)
    assert remote.home_handoff("morning-briefing", "cron-morning-briefing-t1") == view
    assert remote.home_handoff("morning-briefing", "cron-morning-briefing-t0") is None
    assert remote.home_handoff("afternoon-catchup", "cron-morning-briefing-t1") is None


def test_a_review_that_did_not_run_says_so_in_the_post_and_nothing_on_today(remote, monkeypatch):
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
    assert "unchecked" not in p and note not in json.dumps(p)  # about Tacitus itself: the post says it, Today does not
    plain(note)
    assert _listed(p) == _listed(_home_after(text))


def test_the_store_keeps_the_briefing_text_alone_and_home_reads_no_older_list(tmp_path):
    """The briefing lane hands Home its text alone; a record an older run
    stored with its list (`view`) reads as its kind, text and time."""
    s = wf.WebStore(tmp_path / "web" / "webchat.sqlite")
    try:
        s.home_report("afternoon-catchup", "The update.", at=6.0)
        assert s.home_get("report:afternoon-catchup") == {"text": "The update.", "at": 6.0}
        s.home_set("report:morning-briefing", {"text": "The text.", "at": 5.0,
                                               "view": {"items": [{"section": "top", "ledger_id": "x"}]}})
        home = H.Home(types.SimpleNamespace(cfg={}, store=s), sources=lambda tz: F.sources(), background=False)
        assert home.reports() == [{"kind": "morning-briefing", "text": "The text.", "at": 5.0},
                                  {"kind": "afternoon-catchup", "text": "The update.", "at": 6.0}]
    finally:
        s.close()


def test_today_keeps_the_upstream_rules():
    """The briefing's ranking, less a row others owe before their date, a
    row merged into another and a thread the owner said gets no reply."""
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
    src = F.sources()
    src.rows = {"deadline-w1": {"id": "deadline-w1", "conversation_id": "c-w"}}
    src.replies = [{k: v for k, v in _kept_reply("full").items() if k != "keep_level"}]
    asked = []

    def levels(items, key):
        asked.extend(items)
        return {key(i): ("facts" if i.get("conversation_id") == "c-k" else "full") for i in items}
    H.mark_keep(src, levels=levels)
    assert src.replies[0]["keep_level"] == "facts"
    assert src.requests["waiting"][0]["keep_level"] == "full"           # its card names its thread
    assert src.rows["deadline-w1"]["keep_level"] == "full"              # the row behind the ranking
    assert all(c.get("conversation_id") or c.get("id") for c in asked)

    def broken(items, key):
        raise RuntimeError("the records cannot be read")
    src = F.sources()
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


def test_a_kept_item_in_the_runs_list_is_its_fixed_line_only(remote, monkeypatch):
    """The remote run hides a kept item in the post (keep_gate.kept_line);
    its entry in the list kept beside the run has no title and no sender,
    and Today, which never reads that list, shows nothing of it."""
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
    assert "item:c-c" not in [x["id"] for x in H.left(src)]
    assert "outlook.example.com/c-c" not in json.dumps(H.build(src)["left"])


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
