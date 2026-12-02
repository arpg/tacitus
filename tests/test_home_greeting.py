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
    """The kinds of every lead that holds, in order (as build() finds them)."""
    with F.on(day):
        H.build(src)
        evs = H.events(src)
        md = H.mode(src, evs)
        wd = H.workday(src, evs)
        eve = H.evening(src, md, wd)
        listed = src.listed
    gone = H.done(src, H._ts(src.checkin.get("prev")) or src.now)
    return [c["lead"] for c in H.leads(src, shown=listed["shown"], morning=listed["morning"], md=md, eve=eve,
                                       after=listed["shape"] == "evening", evs=evs, gone=gone)]


# ── the lead rule, case by case ──────────────────────────────────────

def test_a_red_light_leads_and_a_second_look_does_not_move_it():
    src = src_at(13, 10, state="red", prev=at(WED, 8, 12))
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "problem"}
    assert p["greeting"]["text"] == "Tacitus needs a look. This page may be out of date."
    src.seen = [H.lead_key({"lead": "problem"})]
    assert lead(src) == {"lead": "problem"}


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


def test_nothing_left_and_one_thing_left_are_news_on_a_normal_day():
    done = build(quiet_since(src_at(13, 10, state="done", prev=at(WED, 8, 12))))
    assert done["facts"]["lead"] == {"lead": "left", "left": 0}
    assert done["greeting"]["text"] in ("All clear. Go do something fun.", "You are done for today. Really.",
                                        "Nothing left for you. Enjoy the quiet.")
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


def test_the_order_of_leads_and_rain_or_snow_only_when_little_else_holds():
    src = src_at(13, 10)                      # no visit before: no news
    assert cands(src) == ["due_tomorrow", "calendar", "first"]
    with F.on(WED):
        H.build(src)
        evs = H.events(src)
        md = H.mode(src, evs)
        got = H.leads(src, shown=src.listed["shown"], morning=[], md=md, eve={"on": False}, after=False, evs=evs,
                      gone=[], sky={"fall": "snow", "line": "Snow from 5:00"})
    assert [c["lead"] for c in got] == ["due_tomorrow", "calendar", "sky", "first"]
    assert got[2] == {"lead": "sky", "weather": "Snow from 5:00"}
    assert H.template({"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 6, "lead": got[2]},
                      "breezy", "k") == "Snow from 5:00. Dress for it."
    assert list(H.LEADS) == ["problem", "overdue", "due", "away", "evening", "news", "left", "due_tomorrow",
                             "calendar", "sky", "first"]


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
        assert again["facts"]["lead"] == {"lead": "calendar", "busy_until": "3:00", "open": True}
        assert again["greeting"]["text"] == "You are in meetings until 3:00. Then your day is open."
        now[0] += H.VISIT_GAP_S + 60                      # a third visit: the last new thing it can say
        third = home.payload(F.ZONE_NAME, checkin=True)
        assert third["facts"]["lead"] == {"lead": "first", "what": "a draft to send"}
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
                  r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|" + "|".join(H.LEADS) + r")$")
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
