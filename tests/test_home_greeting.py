"""The greeting at the top of Home (preprocessor/home_screen.py, docs/webchat.md,
Home, the greeting): one thing worth saying now, chosen in code by a ranked
rule (leads, choose), said by the template or by the owner's model from
the lead's facts alone, never the size of the list, which the tally under
it shows; a second look says something new where it can. Every clock is
pinned; made-up data only (tests/home_fixtures.py)."""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
from plain_words import JARGON  # noqa: E402

WED = date(2026, 12, 2)      # a working day
SAT = date(2026, 12, 5)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """Every setting at its code default, whatever a store holds."""
    monkeypatch.setattr(H, "_setting", lambda key, default: default)


def at(day: date, hour: int, minute: int = 0) -> float:
    return datetime.combine(day, dtime(hour, minute), F.ZONE).timestamp()


def src_at(hour: int, minute: int = 0, *, state: str = "normal", day: date = WED, prev: float | None = None,
           evening: bool = True, tone: str = "breezy") -> H.Sources:
    """The fixture's day pinned to `day` at hour:minute, the owner's working
    hours on, and the visit before this one at `prev` (none: a first look)."""
    with F.on(day):
        src = F.sources(state)
        src.cases = []
        F.work_hours(src)
    src.now = at(day, hour, minute)
    src.evening, src.tone = evening, tone
    src.checkin = {"prev": prev, "last": src.now} if prev else {"last": src.now}
    return src


def quiet_since(src: H.Sources) -> H.Sources:
    """Nothing Tacitus did since the last look: its closures and drafts are older."""
    src.closed = [c for c in src.closed if c["id"] == "row-c4"]
    for r in src.requests.get("waiting") or []:
        r["posted_at"] = at(WED, 6)
    return src


def build(src: H.Sources, day: date = WED) -> dict:
    with F.on(day):
        return H.build(src)


def lead(src: H.Sources, day: date = WED) -> dict:
    return build(src, day)["facts"]["lead"]


def cands(src: H.Sources, day: date = WED) -> list[str]:
    """The kinds of every lead build() may choose, in order: those that hold
    and that the template can say without nearly repeating a card (usable)."""
    with F.on(day):
        p = H.build(src)
        evs = H.events(src)
        md = H.mode(src, evs)
        wd = H.workday(src, evs)
        eve = H.evening(src, md, wd)
        listed = src.listed
    gone = H.done(src, H._ts(src.checkin.get("prev")) or src.now)
    got = H.leads(src, shown=listed["shown"], morning=listed["morning"], md=md, eve=eve,
                  after=listed["shape"] == "evening", evs=evs, gone=gone)
    return [c["lead"] for c in H.usable(got, p["facts"], src.tone, f"{p['date']}:{p['facts']['part_of_day']}")]


# ── the lead rule, case by case ──────────────────────────────────────

def test_a_red_light_leads_and_a_second_look_does_not_move_it():
    src = src_at(13, 10, state="red", prev=at(WED, 8, 12))
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "problem"}
    assert p["greeting"]["text"] == "Tacitus needs a look. This page may be out of date."
    src.seen = [H.lead_key({"lead": "problem"})]
    assert lead(src) == {"lead": "problem"}


def test_a_red_light_names_its_problem_and_says_out_of_date_only_when_home_is():
    """The light's own words lead (status_light's title for the one
    problem); "This page may be out of date." only for a problem that stales
    Home, such as Tacitus not running; a failing self-test is no red light."""
    src = src_at(13, 10, state="red", prev=at(WED, 8, 12))
    src.light_what = "Claude sign-in needs you"
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "problem", "what": "Claude sign-in needs you"}
    assert p["greeting"]["text"] == "Claude sign-in needs you."
    src.light_what, src.light_stale = "Tacitus stopped", True
    p = build(src)
    assert p["greeting"]["text"] == "Tacitus stopped. This page may be out of date."
    assert p["greeting"]["plain"] is True


def test_something_overdue_is_named_by_its_kind_and_never_gives_way():
    src = quiet_since(src_at(13, 10, state="overdue", prev=at(WED, 8, 12)))
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "overdue", "overdue": 1, "what": "a task"}
    assert p["greeting"] == {"text": "A task is overdue. Start there.", "by": "code", "tone": "breezy",
                             "plain": True}
    src.seen = [H.lead_key(p["facts"]["lead"])]
    assert lead(src)["lead"] == "overdue"
    # after work it does not push: it says when the rest comes back
    late = quiet_since(src_at(18, 30, state="overdue", prev=at(WED, 13, 10)))
    assert build(late)["greeting"]["text"] == "A task is overdue. The rest waits for the morning."


def test_a_deadline_today_leads_by_its_kind_not_its_title():
    src = quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    src.rows["deadline-w1"]["deadline"] = WED.isoformat()
    src.briefing["today_top"][0]["title"] = f"Due {WED.isoformat()}: Send the workshop review"
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "due", "due": 1, "what": "a task"}
    assert p["greeting"]["text"] == "A task is due today. Start with it if you can."


def test_a_trip_and_a_vacation_lead_with_what_cannot_wait():
    trip = build(src_at(13, 10, state="travel", prev=at(WED, 8, 12)))   # evening in Lisbon
    assert trip["facts"]["lead"] == {"lead": "away", "mode": "travel", "what": "a draft to send", "when": "tonight"}
    assert trip["greeting"]["text"] == "Safe travels. A draft to send is on the list for tonight."
    off = build(src_at(13, 10, state="vacation", prev=at(WED, 8, 12)))
    assert off["facts"]["lead"] == {"lead": "away", "mode": "vacation", "what": ""}
    assert off["greeting"]["text"] in ("Nothing is on fire. Go enjoy your time off.",
                                       "Nothing is on fire. Close the app and go.")


def test_after_work_the_short_list_leads_in_kind_with_when_the_rest_comes_back():
    p = build(src_at(18, 30, prev=at(WED, 13, 10)))
    assert p["facts"]["lead"] == {"lead": "evening", "when": "tonight", "quick": True, "back": "for the morning"}
    assert p["greeting"]["text"] == "Only quick things are on the list for tonight. The rest waits for the morning."
    one = src_at(18, 30, prev=at(WED, 13, 10))
    one.requests["waiting"] = one.requests["waiting"][:1]
    assert build(one)["greeting"]["text"] == \
        "Just one quick thing for tonight: a draft to send. The rest waits for the morning."
    # a weekend morning: what cannot wait, and the rest on Monday
    sat = build(quiet_since(src_at(11, day=SAT, prev=at(SAT, 9))), SAT)
    assert sat["greeting"]["text"] == \
        "Only what cannot wait is on the list for now. The rest waits for Monday morning."


def test_news_is_what_tacitus_did_since_the_last_look_and_its_count_is_the_news():
    p = build(src_at(13, 10, prev=at(WED, 8, 12)))
    assert p["facts"]["lead"] == {"lead": "news", "since": "Since this morning", "closed": 1, "drafted": 1}
    assert p["greeting"]["text"] == \
        "Since this morning, Tacitus closed an item and wrote a draft. It waits for your Send."
    # a first look in the morning after an evening look
    first = build(src_at(7, 30, prev=at(WED - timedelta(days=1), 21, 40), evening=False))
    assert first["greeting"]["text"].startswith("Morning. Overnight, Tacitus closed an item")
    words = {at(WED, 12, 40): "Since 12:40", at(WED, 2): "Since last night", at(WED, 8): "Since this morning",
             at(WED - timedelta(days=1), 15): "Since yesterday", at(WED - timedelta(days=3), 15): "Since Sunday",
             at(WED - timedelta(days=9), 15): "Since November 23"}
    for prev, said in words.items():
        assert H._since_words(prev, src_at(13, 10)) == said
    assert H._since_words(at(WED - timedelta(days=1), 22), src_at(7, 30)) == "Overnight"
    assert H._since_words(at(WED - timedelta(days=1), 9), src_at(7, 30)) == "Since yesterday"
    # no visit before this one: no news
    assert "news" not in cands(src_at(13, 10))


def test_one_thing_left_is_news_and_nothing_left_is_the_clear_cards_to_say():
    done = build(quiet_since(src_at(13, 10, state="done", prev=at(WED, 8, 12))))
    # the clear card says the list is empty; the line says the next thing that holds, never a cheer
    assert done["clear"]["head"] == "You are clear for today."
    assert done["facts"]["lead"] == {"lead": "calendar", "next_at": "2:00", "long": False, "last": True}
    assert done["greeting"]["text"] == "Your next meeting is at 2:00. It is the last one today."
    # late, with nothing left and nothing on the calendar: no lead holds, the line says nothing,
    # and no model is asked for one
    empty = quiet_since(src_at(22, 30, state="done", prev=at(WED, 13, 10), evening=False))
    empty.briefing = {**empty.briefing, "todays_events": [], "tomorrows_events": []}
    p = build(empty)
    assert p["facts"]["lead"] == {"lead": "hello"}
    assert p["greeting"] == {"text": "", "by": "code", "tone": "breezy", "plain": True}
    one = quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    one.requests = {"waiting": [], "done": one.requests["done"]}
    one.replies, one.briefing["today_top"] = one.replies[:1], []
    p = build(one)
    assert p["facts"]["lead"] == {"lead": "left", "left": 1, "what": "a reply"}
    assert p["greeting"]["text"] == "Just one thing left: a reply."


def test_the_calendar_says_busy_until_the_next_meeting_a_clear_run_or_an_open_day():
    def cal(hour, minute=0):
        src = src_at(hour, minute)
        with F.on(WED):
            return H.calendar_lead(src, H.events(src))
    assert cal(9, 30) == {"lead": "calendar", "busy_until": "10:00", "open": False}
    assert cal(10, 30) == {"lead": "calendar", "next_at": "2:00", "long": True, "last": True}
    assert cal(13, 10) == {"lead": "calendar", "next_at": "2:00", "long": False, "last": True}
    assert cal(14, 30) == {"lead": "calendar", "busy_until": "3:00", "open": True}
    assert cal(15, 30) == {"lead": "calendar", "open": True, "had": True}
    assert cal(22, 30) == {"lead": "calendar", "starts": "9:30", "tomorrow": True}
    lines = {(9, 30): "You are in meetings until 10:00.",
             (10, 30): "Nothing is on your calendar until 2:00. That is a good stretch for the list.",
             (13, 10): "Your next meeting is at 2:00. It is the last one today.",
             (14, 30): "You are in meetings until 3:00. Then your day is open.",
             (15, 30): "Your calendar is clear for the rest of the day."}
    for (h, m), line in lines.items():
        f = {"part_of_day": "morning" if h < 12 else "afternoon", "light": "ok", "overdue": 0, "left": 6,
             "lead": cal(h, m)}
        assert H.template(f, "breezy", "k") == line


def test_the_order_of_leads_and_the_weather_is_the_sky_tiles_to_say():
    src = src_at(13, 10)                      # no visit before: no news
    assert cands(src) == ["due_tomorrow", "calendar", "first"]
    with F.on(WED):
        H.build(src)
        evs = H.events(src)
        md = H.mode(src, evs)
        got = H.leads(src, shown=src.listed["shown"], morning=[], md=md, eve={"on": False}, after=False, evs=evs,
                      gone=[])
    # the calendar's shapes in the order it would say them; build lets the first it can say lead
    assert [c["lead"] for c in got] == ["due_tomorrow", "calendar", "calendar", "first"]
    assert got[1:3] == [{"lead": "calendar", "next_at": "2:00", "long": False, "last": True},
                        {"lead": "calendar", "last_starts_at": "2:00"}]
    # rain or snow is the sky tile's: the line never gives weather advice
    src.sky = {"show": True}
    with F.on(WED):
        p = H.build(src)
    assert "coat" not in p["greeting"]["text"].lower() and "dress" not in p["greeting"]["text"].lower()
    assert "sky" not in H.LEADS and "sky" not in H._LINES
    assert list(H.LEADS) == ["problem", "overdue", "due", "away", "evening", "insight", "news", "left",
                             "due_tomorrow", "calendar", "first"]


def test_what_tacitus_closed_with_no_draft_is_a_bare_count_and_comes_last():
    """The news with a draft leads where it did (the draft waits for his
    Send); a bare count of what Tacitus closed only when nothing else holds."""
    src = src_at(13, 10, prev=at(WED, 8, 12))
    for r in src.requests["waiting"]:
        r["posted_at"] = at(WED, 6)             # no new draft since the last look
    order = cands(src)
    assert order[-1] == "news" and order[0] != "news", order
    assert build(src)["facts"]["lead"]["lead"] != "news"


def test_the_same_counts_on_two_afternoons_give_two_lines():
    one, two = quiet_since(src_at(13, 10, prev=at(WED, 8, 12))), quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    two.briefing["todays_events"][1] = F.event("Seminar", at(WED, 15, 30), at(WED, 16, 30))
    for s in (one, two):
        s.seen = [H.lead_key(c) for c in [{"lead": "due_tomorrow", "due": 2, "what": "a draft to send"}]]
    a, b = build(one), build(two)
    assert a["tally"] == b["tally"]
    assert a["greeting"]["text"] == "Your next meeting is at 2:00. It is the last one today."
    assert b["greeting"]["text"] == "Your next meeting is at 3:30. It is the last one today."


# ── a second look ────────────────────────────────────────────────────

class FakeStore:
    def __init__(self):
        self.meta: dict = {}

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


def test_a_second_look_says_something_new_and_one_look_holds_still():
    now = [at(WED, 13, 10)]
    fe = FakeFE()

    def sources(tz):
        src = src_at(13, 10)
        src.now = now[0]
        src.checkin = fe.store.home_get("checkin")
        return src
    home = H.Home(fe, clock=lambda: now[0], sources=sources, background=False)
    with F.on(WED):
        first = home.payload(F.ZONE_NAME, checkin=True)
        assert first["facts"]["lead"]["lead"] == "due_tomorrow"
        assert first["greeting"]["text"].startswith("Afternoon. 2 things are due tomorrow")   # the day's first look
        now[0] += 600                                     # ten minutes on, the same visit: the same lead
        assert home.payload(F.ZONE_NAME)["facts"]["lead"]["lead"] == "due_tomorrow"
        now[0] += 3000                                    # an hour after the first look, nothing new
        again = home.payload(F.ZONE_NAME, checkin=True)
        # in the seminar: the gap card says "busy until 3:00, then open", so the calendar's
        # "in meetings until 3:00, then open" would repeat it; the next lead says something else
        assert again["next"]["line"] == "You are busy until 3:00. After that your day is open."
        assert again["facts"]["lead"] == {"lead": "first", "what": "a draft to send"}
        now[0] += H.VISIT_GAP_S + 60                      # a third visit: all said, back to the top
        third = home.payload(F.ZONE_NAME, checkin=True)
        assert third["facts"]["lead"]["lead"] == "due_tomorrow"
        now[0] += H.VISIT_GAP_S + 60                      # the seminar is over: the calendar has news
        fourth = home.payload(F.ZONE_NAME, checkin=True)
        assert fourth["greeting"]["text"] == "Your calendar is clear for the rest of the day."
        now[0] += H.VISIT_GAP_S + 60                      # all said: back to the top
        assert home.payload(F.ZONE_NAME, checkin=True)["facts"]["lead"]["lead"] == "due_tomorrow"
    kept = fe.store.meta["seen"]
    assert kept["day"] == WED.isoformat() and len(kept["leads"]) == 5
    # the tick's own look (no device) records nothing
    before = list(kept["leads"])
    with F.on(WED):
        home.payload()
    assert fe.store.meta["seen"]["leads"] == before


def test_what_the_owner_saw_yesterday_is_not_seen_today():
    fe = FakeFE()
    fe.store.meta["seen"] = {"day": (WED - timedelta(days=1)).isoformat(),
                             "leads": [[H.lead_key({"lead": "first", "what": "a reply"}), at(WED, 9) - 86400]]}
    home = H.Home(fe, clock=lambda: at(WED, 13, 10), sources=lambda tz: src_at(13, 10), background=False)
    with F.on(WED):
        assert home._seen(src_at(13, 10)) == []


# ── the model's line ─────────────────────────────────────────────────

def test_the_prompt_carries_the_lead_and_tells_the_writer_not_to_say_the_list_size():
    p = build(src_at(13, 10, prev=at(WED, 8, 12)))
    prompt = H.greeting_prompt(p["facts"], "breezy", [], [])
    say = H.writer_facts(p["facts"])
    assert "The point, in plain words: Since this morning, Tacitus closed an item and wrote a draft." in prompt
    assert json.dumps(say, sort_keys=True) in prompt
    assert "Never say how many things are left or done today, and do not list them." in prompt
    assert "water cooler" in prompt
    for k in ("left", "done_today", "done_by_tacitus", "replies", "taps", "todos", "questions", "held",
              "minutes_free"):
        assert k not in say, k


def test_a_model_line_that_counts_what_is_left_is_dropped_and_one_true_to_its_lead_is_kept():
    f = build(src_at(13, 10, prev=at(WED, 8, 12)))["facts"]       # news: closed 1, drafted 1; 6 left
    for bad in ("Afternoon. 6 things left, one at a time.", "Tacitus closed an item. 6 to go.",
                "Tacitus closed 3 items since this morning.", "Tacitus wrote 2 drafts for you.",
                "Six things wait, and Tacitus closed an item.", "Two replies and a tap left."):
        assert H.checked_line(bad, f) == "", bad
    for ok in ("Tacitus closed an item and wrote a draft since this morning.",
               "Afternoon. A draft waits for your Send, and Tacitus closed an item.",
               "Since this morning, Tacitus closed an item and wrote a draft. Nice and quiet."):
        assert H.checked_line(ok, f) == ok, ok


def test_a_count_is_kept_where_it_is_the_news():
    base = {"part_of_day": "afternoon", "light": "ok", "left": 6, "overdue": 0}
    for ld, line in (({"lead": "overdue", "overdue": 3, "what": "a letter"}, "3 things are overdue, a letter first."),
                     ({"lead": "due", "due": 2, "what": "a task"}, "2 things are due today, a task first."),
                     ({"lead": "news", "since": "Since 9:40", "closed": 4, "drafted": 2},
                      "Since 9:40, Tacitus closed 4 items and wrote 2 drafts."),
                     ({"lead": "left", "left": 1, "what": "a question"}, "One thing left: a question.")):
        f = {**base, "lead": ld, "overdue": ld.get("overdue", 0)}
        got = H.template(f, "facts", "k")
        assert got.startswith(line), got
        assert H.checked_line(got, f) == got


def test_the_model_line_outlives_a_change_in_the_count_and_a_new_lead_asks_again():
    p = build(src_at(13, 10, prev=at(WED, 8, 12)))
    q = json.loads(json.dumps(p))
    q["facts"]["left"] += 3
    q["tally"]["left"] += 3
    assert H.Home._greeting_key(p) == H.Home._greeting_key(q)
    q["facts"]["lead"] = {"lead": "calendar", "next_at": "2:00", "long": False, "last": True}
    assert H.Home._greeting_key(p) != H.Home._greeting_key(q)


# ── never a card again ───────────────────────────────────────────────

# Pinned states of one made-up Wednesday (and a Saturday): (name, sources,
# the rows before it whose leads the owner saw that day).
TABLE = [
    ("7:30 first look", lambda: src_at(7, 30, prev=at(WED - timedelta(days=1), 21, 40), evening=False), []),
    ("9:30 in a meeting", lambda: quiet_since(src_at(9, 30, prev=at(WED, 7, 30), evening=False)), [0]),
    ("10:30 nothing new", lambda: quiet_since(src_at(10, 30, prev=at(WED, 9, 30), evening=False)), [0, 1]),
    ("13:10 after a morning", lambda: src_at(13, 10, prev=at(WED, 8, 12)), []),
    ("13:10 red light", lambda: src_at(13, 10, state="red", prev=at(WED, 8, 12)), []),
    ("13:10 overdue", lambda: quiet_since(src_at(13, 10, state="overdue", prev=at(WED, 8, 12))), []),
    ("13:10 nothing left", lambda: quiet_since(src_at(13, 10, state="done", prev=at(WED, 8, 12))), []),
    ("13:10 one left", lambda: _one_left(quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))), []),
    ("14:10 in the seminar", lambda: quiet_since(src_at(14, 10, prev=at(WED, 13, 10))), [3]),
    ("14:30 in a meeting, nothing left", lambda: quiet_since(src_at(14, 30, state="done", prev=at(WED, 13, 10))),
     [6]),
    ("15:30 calendar done", lambda: quiet_since(src_at(15, 30, prev=at(WED, 13, 10))), [3]),
    ("18:30 after work", lambda: src_at(18, 30, prev=at(WED, 13, 10)), []),
    ("19:00 nothing small", lambda: _nothing_small(src_at(19, prev=at(WED, 13, 10))), []),
    ("21:30 whole list", lambda: quiet_since(src_at(21, 30, prev=at(WED, 13, 10), evening=False)), []),
    ("13:10 trip", lambda: src_at(13, 10, state="travel", prev=at(WED, 8, 12)), []),
    ("13:10 vacation", lambda: src_at(13, 10, state="vacation", prev=at(WED, 8, 12)), []),
    ("Sat 11:00", lambda: quiet_since(src_at(11, day=SAT, prev=at(SAT, 9))), []),
]


def _nothing_small(src: H.Sources) -> H.Sources:
    src.requests = {"waiting": [], "done": src.requests["done"]}
    return src


def _one_left(src: H.Sources) -> H.Sources:
    src.requests = {"waiting": [], "done": src.requests["done"]}
    src.replies, src.briefing["today_top"] = src.replies[:1], []
    return src


def table() -> list[dict]:
    out = []
    for name, make, saw in TABLE:
        src = make()
        src.seen = [H.lead_key(out[i]["facts"]["lead"]) for i in saw]
        out.append(build(src, SAT if name.startswith("Sat") else WED))
    return out


def card_texts(p: dict) -> dict:
    """Every card's words on payload `p`, read from the payload itself: the
    tally, the clear card, the next gap, Since you last checked in, the trip
    or vacation line, the red light's row (the app's words), the sky, the
    fold and tomorrow's card."""
    out = {"tally": p["tally"]["label"]}
    if p["clear"]:
        out["clear"] = f"{p['clear']['head']} {p['clear']['line']}"
    if p["next"]:
        out["next"] = p["next"]["line"]
    if p["since"]:
        out["since"] = " ".join(x["text"] for x in p["since"]["lines"])
    if p["mode"].get("line"):
        out["mode"] = p["mode"]["line"]
    if p["light"] == "problem":
        out["alert"] = H.ALERT_LINE
    if p["sky"]:
        out["sky"] = p["sky"]["line"]
    if p["fold"] and p["fold"].get("line"):
        out["fold"] = p["fold"]["line"]
    if p["tomorrow"]:
        out["tomorrow"] = p["tomorrow"]["line"]
    return out


def test_no_greeting_nearly_repeats_a_card_or_counts_what_is_left_or_done():
    """Over the table: the greeting nearly repeats no card on the same
    payload, whatever fact they share, and every count it says is its
    lead's news (how many are overdue or due, what Tacitus did, nothing or
    one thing left), never the tally's."""
    for (name, _make, _saw), p in zip(TABLE, table()):
        g, ld = p["greeting"]["text"], p["facts"]["lead"]
        for card, text in card_texts(p).items():
            assert not H.near_repeat(g, text), (name, card, g, text)
        assert H.checked_line(g, p["facts"]) == g, (name, g)
        news = {ld.get(k) for k in ("overdue", "due", "closed", "drafted", "left") if k in ld}
        masked = re.sub(re.escape(ld["what"]), "it", g, flags=re.I) if ld.get("what") else g
        for m in H._COUNT_RE.finditer(masked):
            word = m.group(1).lower()
            n = int(word) if word.isdigit() else H._COUNT_WORDS[word]
            assert n in news, (name, g, m.group(0))


def test_the_calendar_says_the_part_the_gap_card_does_not():
    """The look the review flagged (10:30): the next gap says nothing is on
    the calendar until the 2:00, so the greeting does not say it again; it
    says the 2:00 is the last meeting today."""
    p = table()[2]
    assert p["next"]["line"] == ("Nothing is on your calendar until your 2:00. "
                                 "That is enough for everything on your list.")
    assert p["facts"]["lead"] == {"lead": "calendar", "last_starts_at": "2:00"}
    assert p["greeting"]["text"] == "Your 2:00 is the last meeting today."
    assert H.near_repeat("Nothing is on your calendar until 2:00. That is a good stretch for the list.",
                         p["next"]["line"])
    # where the first version's line was already its own, it stays: 13:10, the gap's minutes over its words
    q = build(quiet_since(src_at(13, 10, prev=at(WED, 8, 12))))
    src = quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    src.seen = [H.lead_key(q["facts"]["lead"])]
    q = build(src)
    assert q["next"]["line"].startswith("You have 50 minutes before your 2:00.")
    assert q["greeting"]["text"] == "Your next meeting is at 2:00. It is the last one today."
    # in the seminar the gap card says "busy until 3:00, after that open": no calendar line can lead
    r = table()[8]
    assert r["next"]["line"] == "You are busy until 3:00. After that your day is open."
    assert r["facts"]["lead"]["lead"] != "calendar"


def test_a_lead_that_shares_a_fact_with_a_card_says_it_in_its_own_words_or_gives_way():
    def line(ld, cards, tone="breezy", **f):
        return H.template({"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 6, **f,
                           "lead": ld, "cards": cards}, tone, "k")

    def cards(name, text, says):
        out: dict = {}
        H.card_says(out, name, text, says)
        return out
    # what Tacitus did: "closed 3 items" is the Since card's own sentence; "cleared ... from your list" is not
    since = cards("since", "Tacitus closed 3 items.", {("closed", 3)})
    news = {"lead": "news", "since": "Since 9:40", "closed": 3, "drafted": 0}
    assert line(news, {}) == "Since 9:40, Tacitus closed 3 items."
    assert line(news, since) == "Since 9:40, Tacitus cleared 3 items from your list."
    # nothing for tonight: the clear card's head and line are not said again
    clear = cards("clear", "Nothing needs you tonight. The rest waits for the morning.",
                  {("left", 0), ("when", "tonight"), ("back", "for the morning")})
    eve = {"lead": "evening", "when": "tonight", "quick": True, "left": 0, "back": "for the morning"}
    evening = {"part_of_day": "evening", "shape": "evening", "when": "tonight", "back": "for the morning", "held": 4}
    assert line(eve, clear, **evening) == "All clear for tonight. Enjoy your evening."
    assert line(eve, clear, "facts", **evening) == "All clear for tonight."
    assert line(eve, clear, "dry", **evening) == "Nothing for tonight."
    # nothing left: never "Nothing waits for you." under the card that says it
    done = cards("clear", "You are clear for today. Nothing waits for you. Close the app and go do something else.",
                 {("left", 0)})
    assert line({"lead": "left", "left": 0}, done, "facts") == "All clear."
    for k in ("a", "b", "c", "d", "e", "f"):   # never a cheer, in any tone
        assert H.template({"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 0, "cards": done,
                           "lead": {"lead": "left", "left": 0}}, "breezy", k) == "All clear."
    # the same fact in other words is allowed: the first version's line stays
    tally = cards("tally", "2 done today, 1 left for you", {("left", 1), ("done", 2)})
    assert line({"lead": "left", "left": 1, "what": "a reply"}, tally) == "Just one thing left: a reply."
    trip = cards("mode", "You are away until Friday. Only what cannot wait shows here. Tacitus holds 4 other "
                 "things for when you are back.", {("mode", "travel"), ("cannot_wait", True), ("held", 4)})
    assert line({"lead": "away", "mode": "travel", "what": "a reply"}, trip) == \
        "Safe travels. A reply cannot wait. Tacitus holds the rest."
    fold = cards("fold", "These wait for the morning.", {("back", "for the morning")})
    assert line({"lead": "evening", "when": "tonight", "quick": True, "back": "for the morning"}, fold, **evening) \
        == "Only quick things are on the list for tonight. The rest waits for the morning."
    alert = cards("alert", H.ALERT_LINE, {("problem", True)})
    assert line({"lead": "problem"}, alert) == "Tacitus needs a look. This page may be out of date."
    # a card that states none of the lead's facts is not weighed against it
    assert H.repeats("You are busy until 3:00.", {"lead": "first", "what": "a reply"},
                     cards("next", "You are busy until 3:00.", {("busy_until", "3:00")})) == ""
    # a lead with no other way to say it gives way
    gap = cards("next", "You are busy until 3:00. After that your day is open.",
                {("busy_until", "3:00"), ("day_open", True)})
    busy = {"lead": "calendar", "busy_until": "3:00", "open": True}
    assert H.say({"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 6, "lead": busy, "cards": gap},
                 "breezy", "k") == ""
    assert H.usable([busy, {"lead": "first", "what": "a reply"}],
                    {"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 6, "cards": gap},
                    "breezy", "k") == [{"lead": "first", "what": "a reply"}]


def test_near_repeat_weighs_sentences_word_for_word():
    gap = "Nothing is on your calendar until your 2:00. That is enough for everything on your list."
    assert H.near_repeat("Nothing is on your calendar until 2:00. That is a good stretch for the list.", gap)
    assert not H.near_repeat("Your 2:00 is the last meeting today.", gap)
    assert not H.near_repeat("The rest waits for the morning.", "These wait for the morning.")
    assert H.near_repeat("The rest waits for the morning.",
                         "Nothing needs you tonight. The rest waits for the morning.")
    assert not H.near_repeat("All clear for tonight.", "For tonight")          # a two-word heading is a name
    assert not H.near_repeat("Start there.", "Start there.")    # a two-word sentence is too short to weigh
    assert H.near_repeat("Tacitus closed one item.", "Tacitus closed 1 item.")  # a number word is its digits
    assert 0 < H.NEAR_REPEAT < 1


def test_the_red_lights_row_is_the_apps_own_words():
    app = (REPO / "botcore" / "botcore" / "chat" / "webui" / "app.js").read_text()
    assert f"'{H.ALERT_LINE}'" in app


def test_a_model_line_that_repeats_a_card_is_dropped():
    """The model may word its line any way: checked against every card on
    the page, a line that repeats one almost word for word never shows."""
    fe = FakeFE()
    lead1 = {"lead": "due_tomorrow", "due": 2, "what": "a draft to send"}
    fe.store.meta["seen"] = {"day": WED.isoformat(), "leads": [[H.lead_key(lead1), at(WED, 9)]]}
    fe.store.meta["checkin"] = {"prev": at(WED, 9), "last": at(WED, 10, 30)}

    def sources(tz):
        src = quiet_since(src_at(10, 30, evening=False))
        src.checkin = fe.store.home_get("checkin")
        return src
    for text, shows in (("Nothing is on your calendar until your 2:00.", False),
                        ("Your 2:00 closes out the day. Pace yourself.", True)):
        fe.store.meta.pop("greeting", None)
        home = H.Home(fe, clock=lambda: at(WED, 10, 30), sources=sources, model=lambda prompt, t=text: t,
                      background=False)
        with F.on(WED):
            first = home.payload(F.ZONE_NAME)       # the template's line; the model is asked after it
            assert first["facts"]["lead"] == {"lead": "calendar", "last_starts_at": "2:00"}
            home._cache.clear()
            got = home.payload(F.ZONE_NAME)
        assert (got["greeting"]["by"] == "model") is shows, (text, got["greeting"])


# ── privacy: kinds and times only ────────────────────────────────────

# Every word a lead's facts may hold that is not a number, a time or a day:
# the kind words, the leads' own words, and the context's.
KIND_WORDS = set(H.CARD_WORDS.values()) | set(H.KIND_WORDS.values()) | set(H.ROW_WORDS.values()) \
    | set(H.CASE_WORDS.values()) | {"", "something"}
SAFE = re.compile(r"^(?:Since (?:\d{1,2}:\d{2}|this (?:morning|afternoon|evening)|last night|yesterday|"
                  r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|[A-Z][a-z]+ \d{1,2})|Overnight|"
                  r"\d{1,2}:\d{2}|tonight|now|for (?:the )?(?:morning|afternoon|later)|"
                  r"for [A-Z][a-z]+ (?:morning|afternoon)|until \d{1,2}:\d{2}|until [A-Z][a-z]+ \d{1,2}|"
                  r"morning|afternoon|evening|night|normal|travel|vacation|evening|"
                  r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|plain|gentle|push|"
                  + "|".join(H.LEADS + H._insight.KINDS) + r")$")
FIXTURE_WORDS = ("Sam", "Rivera", "Alex", "Kim", "Pat", "Jo ", "Lee", "Lab budget", "Planning call", "Seminar",
                 "Group meeting", "workshop", "Data access", "committee", "Parking", "Newsletter", "Room booking",
                 "visit request", "example", "conv-", "row-", "deadline-w1", "response-r", "task-")


@pytest.mark.parametrize("state", F.STATES)
@pytest.mark.parametrize("hour", (7, 13, 18, 22))
def test_the_facts_the_model_gets_hold_kinds_and_times_never_a_title_a_name_or_mail(state, hour):
    src = src_at(hour, state=state if state != "model" else "normal", prev=at(WED, 6, 40))
    p = build(src)
    say = H.writer_facts(p["facts"])
    text = json.dumps(say)
    for w in FIXTURE_WORDS:
        assert w not in text, (w, text)
    for k, v in say.items():
        if isinstance(v, (bool, int)):
            continue
        assert v in KIND_WORDS or SAFE.match(v), (k, v)


def test_a_kept_item_gives_its_kind_and_nothing_of_its_mail():
    """Mail kept from hosted models (every level): its item's kind, as any
    item's; the subject, the sender and the post's fixed line stay out."""
    src = src_at(13, 10, state="kept", prev=at(WED, 8, 12))
    with F.on(WED):
        H.build(src)
        evs = H.events(src)
        got = H.leads(src, shown=src.listed["shown"], morning=[], md=H.mode(src, evs), eve={"on": False},
                      after=False, evs=evs, gone=[])
    assert [c["what"] for c in got if "what" in c] and all(c["what"] in KIND_WORDS for c in got if "what" in c)
    text = json.dumps(got)
    for w in ("Seminar", "Data access", "Sam", "Alex", "kept message", "Outlook", "Lab budget"):
        assert w not in text, w


def test_every_new_word_is_plain():
    lines = []
    for hour in (6, 7, 9, 12, 13, 15, 18, 21, 22):
        for state in ("normal", "done", "overdue", "red", "travel", "vacation"):
            for tone in H.TONES:
                lines.append(build(src_at(hour, state=state, prev=at(WED, 6, 40), tone=tone))["greeting"]["text"])
    for line in lines:
        assert not JARGON.search(line) and "\u2014" not in line and "\u2013" not in line, line
        assert len(line) <= H.GREETING_MAX, line


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
