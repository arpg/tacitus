"""The greeting at the top of Home (preprocessor/home_screen.py, docs/webchat.md,
Home, the greeting): one thing worth saying now, chosen in code by a ranked
rule (leads, choose) among the facts no other part of Home states on the
same payload (card_says, lead_says), said by the template or by the
owner's model from the lead's facts alone, never the size of the list; a
second look says something new where it can. Every clock is pinned;
made-up data only (tests/home_fixtures.py)."""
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
    """Nothing new since the last look: Tacitus's closures and drafts and the
    conversations' answers are older, so Since you last checked in is not on Home."""
    src.closed = [c for c in src.closed if c["id"] == "row-c4"]
    for r in src.requests.get("waiting") or []:
        r["posted_at"] = at(WED, 6)
    src.recent = []
    return src


def build(src: H.Sources, day: date = WED) -> dict:
    with F.on(day):
        return H.build(src)


def lead(src: H.Sources, day: date = WED) -> dict:
    return build(src, day)["facts"]["lead"]


def cards_of(p: dict) -> set:
    """What the parts of Home state on payload `p`, typed: build's own record
    (facts.cards) and the next gap's and Since you last checked in's `says`."""
    out = {tuple(c) for c in p["facts"]["cards"]}
    for part in ("next", "since"):
        out |= {tuple(c) for c in (p.get(part) or {}).get("says") or []}
    return out


def cands(src: H.Sources, day: date = WED) -> list[str]:
    """The kinds of every lead that holds, in order, as build() finds them."""
    with F.on(day):
        p = H.build(src)
        evs = H.events(src)
        md = H.mode(src, evs)
        eve = H.evening(src, md, H.workday(src, evs))
    return [c["lead"] for c in H.leads(src, shown=src.listed["shown"], morning=src.listed["morning"], md=md,
                                       eve=eve, after=src.listed["shape"] == "evening", evs=evs,
                                       since_=p["since"], cards=cards_of(p))]


# ── no card's fact ───────────────────────────────────────────────────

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


def table() -> list[dict]:
    out = []
    for name, make, saw in TABLE:
        src = make()
        src.seen = [H.lead_key(out[i]["facts"]["lead"]) for i in saw]
        out.append(build(src, SAT if name.startswith("Sat") else WED))
    return out


def test_the_greeting_never_states_a_fact_another_part_of_home_states():
    """Over the table: the lead's facts (lead_says) are none of the facts the
    tally, the clear card, the next gap, the trip or vacation line, the red
    light's alert, the sky, Since you last checked in, the evening's heading
    and fold and tomorrow's card state on the same payload."""
    for (name, _make, _saw), p in zip(TABLE, table()):
        said, cards = H.lead_says(p["facts"]["lead"]), cards_of(p)
        assert not said & cards, (name, said & cards, p["greeting"]["text"])
        assert ("left", p["tally"]["left"]) in cards and ("done", p["tally"]["done"]) in cards
        if p["next"]:
            assert {tuple(c) for c in p["next"]["says"]} <= cards
        if p["light"] == "problem":
            assert ("problem", True) in cards
        if p["mode"]["kind"] != "normal":
            assert ("mode", p["mode"]["kind"]) in cards
        if p["shape"] == "evening" and p["fold"]:
            assert ("back", p["facts"]["back"]) in cards
            assert "rest waits" not in p["greeting"]["text"], name


def test_the_calendar_says_the_part_the_gap_card_does_not():
    """The 10:30 look: the next gap says nothing is on the calendar until the
    2:00, so the greeting says the 2:00 is the last meeting, never the gap."""
    def cal(src, with_card=True):
        with F.on(WED):
            evs = H.events(src)
            gap = H.next_gap(src, evs, H.left(src)) if with_card else None
            cards = {tuple(c) for c in (gap or {}).get("says") or []}
            return H.calendar_lead(src, evs, cards), gap
    got, gap = cal(src_at(10, 30))
    assert gap["line"].startswith("Nothing is on your calendar until your 2:00.")
    assert ["next_at", "2:00"] in gap["says"]
    assert got == {"lead": "calendar", "last_starts_at": "2:00"}
    f = {"part_of_day": "morning", "light": "ok", "overdue": 0, "left": 6, "lead": got}
    assert H.template(f, "breezy", "k") == "Your 2:00 is the last meeting today."
    # with no gap card (nothing left), the next meeting is the greeting's to say
    assert cal(src_at(10, 30), with_card=False)[0] == {"lead": "calendar", "next_at": "2:00", "long": True}
    # in a meeting, more after it: when the day's meetings end
    two = src_at(9, 30)
    two.briefing["todays_events"].append(F.event("Review", at(WED, 16), at(WED, 16, 45)))
    assert cal(two)[0] == {"lead": "calendar", "meetings_end_at": "4:45"}
    # every shape a card's: no calendar lead
    assert cal(src_at(14, 30))[0] is None       # busy until 3:00, then open: the card's line
    assert cal(src_at(15, 30))[0] is None       # nothing else today: the card's line
    assert cal(src_at(14, 30), with_card=False)[0] == {"lead": "calendar", "busy_until": "3:00", "day_open": True}
    assert cal(src_at(15, 30), with_card=False)[0] == {"lead": "calendar", "day_open": True, "had": True}
    assert cal(src_at(22, 30), with_card=False)[0] == {"lead": "calendar", "tomorrow_at": "9:30"}
    lines = {"busy_until": "You are in meetings until 3:00. Then your day is open.",
             "day_open": "Your calendar is clear for the rest of the day.",
             "tomorrow_at": "Your calendar starts at 9:30 tomorrow.",
             "meetings_end_at": "Your last meeting today ends at 4:45."}
    for src, key in ((src_at(14, 30), "busy_until"), (src_at(15, 30), "day_open"), (src_at(22, 30), "tomorrow_at")):
        f = {"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 0, "lead": cal(src, False)[0]}
        assert H.template(f, "dry", "k") == lines[key]
    f = {"part_of_day": "morning", "light": "ok", "overdue": 0, "left": 6, "lead": cal(two)[0]}
    assert H.template(f, "dry", "k") == lines["meetings_end_at"]


def test_a_red_light_has_no_lead_of_its_own_the_alert_row_says_it():
    p = build(src_at(13, 10, state="red", prev=at(WED, 8, 12)))
    assert ("problem", True) in cards_of(p)
    assert p["facts"]["lead"]["lead"] == "due_tomorrow"
    assert p["greeting"] == {"text": "2 things are due tomorrow, a draft to send first.", "by": "code",
                             "tone": "breezy", "plain": True}


def test_after_work_the_line_says_how_big_the_short_list_is_and_the_fold_says_when_the_rest_comes_back():
    p = build(src_at(18, 30, prev=at(WED, 13, 10)))
    assert p["facts"]["lead"] == {"lead": "evening", "when": "tonight", "quick": True}
    assert p["greeting"]["text"] == "What is on the list for tonight is quick."
    assert p["fold"]["line"] == "These wait for the morning." and ("back", "for the morning") in cards_of(p)
    # nothing for tonight: the clear card says so, and the line says something else
    p = build(_nothing_small(src_at(19, prev=at(WED, 13, 10))))
    assert p["clear"]["head"] == "Nothing needs you tonight." and "evening" not in cands(
        _nothing_small(src_at(19, prev=at(WED, 13, 10))))
    assert p["greeting"]["text"] == "Nothing new from Tacitus since this afternoon."
    # a weekend morning: what is there cannot wait
    sat = build(quiet_since(src_at(11, day=SAT, prev=at(SAT, 9))), SAT)
    assert sat["greeting"]["text"] == "What is on the list for now cannot wait."
    # on a trip the mode line says only what cannot wait shows: the line does not say it again
    with F.on(WED):
        src = src_at(13, 10, state="travel")
        H.build(src)
        evs = H.events(src)
        big = [{**x, "mins": 30, "kind": "item", "_card": ""} for x in src.listed["shown"]]
        got = H.leads(src, shown=big, morning=[], md=H.mode(src, evs), eve={"when": "tonight"}, after=True,
                      evs=evs, cards={("cannot_wait", True), ("mode", "travel")})
    assert "evening" not in [c["lead"] for c in got]


def test_something_overdue_is_named_by_its_kind_and_never_gives_way():
    src = quiet_since(src_at(13, 10, state="overdue", prev=at(WED, 8, 12)))
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "overdue", "overdue": 1, "what": "a task"}
    assert p["greeting"] == {"text": "A task is overdue. Start there.", "by": "code", "tone": "breezy",
                             "plain": True}
    src.seen = [H.lead_key(p["facts"]["lead"])]
    assert lead(src)["lead"] == "overdue"
    # after work no nudge, and nothing the fold says
    late = quiet_since(src_at(18, 30, state="overdue", prev=at(WED, 13, 10)))
    assert build(late)["greeting"]["text"] == "A task is overdue."


def test_a_deadline_today_leads_by_its_kind_not_its_title():
    src = quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    src.rows["deadline-w1"]["deadline"] = WED.isoformat()
    src.briefing["today_top"][0]["title"] = f"Due {WED.isoformat()}: Send the workshop review"
    p = build(src)
    assert p["facts"]["lead"] == {"lead": "due", "due": 1, "what": "a task"}
    assert p["greeting"]["text"] == "A task is due today. Start with it if you can."


def test_a_trip_and_a_vacation_say_what_the_mode_line_does_not():
    trip = build(src_at(13, 10, state="travel", prev=at(WED, 8, 12)))   # evening in Lisbon
    assert trip["facts"]["lead"] == {"lead": "evening", "when": "tonight", "quick": True}
    assert trip["greeting"]["text"] == "What is on the list for tonight is quick."
    off = build(src_at(13, 10, state="vacation", prev=at(WED, 8, 12)))
    assert ("mode", "vacation") in cards_of(off) and off["facts"]["lead"] == {"lead": "hello"}
    assert off["greeting"]["text"] == "Go enjoy your time off."
    f = {"part_of_day": "afternoon", "light": "ok", "overdue": 0, "left": 1, "mode": "travel",
         "lead": {"lead": "hello"}}
    assert H.template(f, "breezy", "k") == "Safe travels."


def test_nothing_new_since_the_last_look_is_said_once_and_the_since_card_says_the_rest():
    # Tacitus did something since 8:12: Since you last checked in says it, the greeting does not
    busy = build(src_at(13, 10, prev=at(WED, 8, 12)))
    assert busy["since"] and {("closed", 1), ("new_requests", 2)} <= cards_of(busy)
    assert "no_news" not in cands(src_at(13, 10, prev=at(WED, 8, 12)))
    still = quiet_since(src_at(14, 10, prev=at(WED, 13, 10)))
    p = build(still)
    assert p["since"] is None and p["facts"]["lead"] == {"lead": "no_news", "since": "Since 1:10"}
    assert p["greeting"]["text"] == "Nothing new from Tacitus since 1:10."
    # the time of the last look is not news: a later look with nothing new says something else
    later = quiet_since(src_at(15, 30, prev=at(WED, 14, 10)))
    later.seen = [H.lead_key(p["facts"]["lead"])]
    assert lead(later)["lead"] != "no_news"
    words = {at(WED, 12, 40): "Since 12:40", at(WED, 2): "Since last night", at(WED, 8): "Since this morning",
             at(WED - timedelta(days=1), 15): "Since yesterday", at(WED - timedelta(days=3), 15): "Since Sunday",
             at(WED - timedelta(days=9), 15): "Since November 23"}
    for prev, said in words.items():
        assert H._since_words(prev, src_at(13, 10)) == said
    assert H._since_words(at(WED - timedelta(days=1), 22), src_at(7, 30)) == "Overnight"
    assert H._since_words(at(WED - timedelta(days=1), 9), src_at(7, 30)) == "Since yesterday"
    f = {"part_of_day": "morning", "light": "ok", "overdue": 0, "left": 0,
         "lead": {"lead": "no_news", "since": "Overnight"}}
    assert H.template(f, "breezy", "k") == "Nothing new from Tacitus overnight."


def test_the_order_of_leads():
    assert list(H.LEADS) == ["overdue", "due", "evening", "no_news", "due_tomorrow", "calendar", "hello"]
    assert cands(src_at(13, 10)) == ["due_tomorrow", "calendar", "hello"]   # a first look: no news to weigh
    assert cands(quiet_since(src_at(13, 10, prev=at(WED, 12, 40)))) == ["no_news", "due_tomorrow", "calendar",
                                                                         "hello"]
    assert cands(src_at(13, 10, state="overdue")) == ["overdue", "due_tomorrow", "calendar", "hello"]


def test_the_same_counts_on_two_afternoons_give_two_lines():
    one, two = quiet_since(src_at(13, 10, prev=at(WED, 8, 12))), quiet_since(src_at(13, 10, prev=at(WED, 8, 12)))
    two.briefing["todays_events"][1] = F.event("Seminar", at(WED, 15, 30), at(WED, 16, 30))
    for s in (one, two):
        s.seen = [H.lead_key(c) for c in [{"lead": "no_news", "since": ""},
                                          {"lead": "due_tomorrow", "due": 2, "what": "a draft to send"}]]
    a, b = build(one), build(two)
    assert a["tally"] == b["tally"]
    assert a["greeting"]["text"] == "Your 2:00 is the last meeting today."
    assert b["greeting"]["text"] == "Your 3:30 is the last meeting today."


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
        src = quiet_since(src_at(13, 10))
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
        assert again["greeting"]["text"] == "Nothing new from Tacitus since 1:10."
        now[0] += H.VISIT_GAP_S + 60                      # in the seminar: the gap card says until when
        third = home.payload(F.ZONE_NAME, checkin=True)
        assert ["busy_until", "3:00"] in third["next"]["says"]
        assert third["greeting"]["text"] == "Have a good rest of the day."
        now[0] += H.VISIT_GAP_S + 60                      # all said: back to the top
        assert home.payload(F.ZONE_NAME, checkin=True)["facts"]["lead"]["lead"] == "no_news"
    kept = fe.store.meta["seen"]
    assert kept["day"] == WED.isoformat() and [json.loads(k)["lead"] for k, _at in kept["leads"]] == \
        ["due_tomorrow", "no_news", "hello", "no_news"]
    # the tick's own look (no device) records nothing
    before = list(kept["leads"])
    with F.on(WED):
        home.payload()
    assert fe.store.meta["seen"]["leads"] == before


def test_what_the_owner_saw_yesterday_is_not_seen_today():
    fe = FakeFE()
    fe.store.meta["seen"] = {"day": (WED - timedelta(days=1)).isoformat(),
                             "leads": [[H.lead_key({"lead": "hello"}), at(WED, 9) - 86400]]}
    home = H.Home(fe, clock=lambda: at(WED, 13, 10), sources=lambda tz: src_at(13, 10), background=False)
    with F.on(WED):
        assert home._seen(src_at(13, 10)) == []


# ── the model's line ─────────────────────────────────────────────────

def test_the_prompt_carries_the_lead_and_tells_the_writer_not_to_say_the_list_size():
    p = build(src_at(13, 10, prev=at(WED, 8, 12)))
    prompt = H.greeting_prompt(p["facts"], "breezy", [], [])
    say = H.writer_facts(p["facts"])
    assert "The point, in plain words: 2 things are due tomorrow, a draft to send first." in prompt
    assert json.dumps(say, sort_keys=True) in prompt
    assert "Never say how many things are left or done today, and do not list them." in prompt
    assert "water cooler" in prompt
    for k in ("left", "done_today", "done_by_tacitus", "replies", "taps", "todos", "questions", "held",
              "minutes_free", "cards"):
        assert k not in say, k


def test_a_model_line_that_counts_what_is_left_is_dropped_and_one_true_to_its_lead_is_kept():
    f = build(src_at(13, 10, prev=at(WED, 8, 12)))["facts"]       # 2 due tomorrow; 6 left
    for bad in ("Afternoon. 6 things left, one at a time.", "Two things are due tomorrow. 6 to go.",
                "3 things are due tomorrow.", "Tacitus closed an item.", "Six things wait, two due tomorrow.",
                "Two replies and a tap left."):
        assert H.checked_line(bad, f) == "", bad
    for ok in ("Two things are due tomorrow, a draft to send first.",
               "Afternoon. A draft to send leads the 2 things due tomorrow.",
               "Heads up: 2 things are due tomorrow. Easy does it."):
        assert H.checked_line(ok, f) == ok, ok


def test_a_count_is_kept_where_it_is_the_news():
    base = {"part_of_day": "afternoon", "light": "ok", "left": 6, "overdue": 0}
    for ld, line in (({"lead": "overdue", "overdue": 3, "what": "a letter"}, "3 things are overdue, a letter first."),
                     ({"lead": "due", "due": 2, "what": "a task"}, "2 things are due today, a task first."),
                     ({"lead": "due_tomorrow", "due": 1, "what": "a reply"}, "A reply is due tomorrow.")):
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
    q["facts"]["lead"] = {"lead": "calendar", "last_starts_at": "2:00"}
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
        got = H.leads(src, shown=src.listed["shown"], morning=src.listed["shown"], md=H.mode(src, evs),
                      eve={"on": False}, after=False, evs=evs)
    whats = [c["what"] for c in got if "what" in c]
    assert whats and all(w in KIND_WORDS for w in whats)
    text = json.dumps(got)
    for w in ("Seminar", "Data access", "Sam", "Alex", "kept message", "Outlook", "Lab budget"):
        assert w not in text, w


def test_every_new_word_is_plain():
    lines = [p["greeting"]["text"] for p in table()]
    for hour in (6, 7, 9, 12, 13, 15, 18, 21, 22):
        for state in ("normal", "done", "overdue", "red", "travel", "vacation"):
            for tone in H.TONES:
                lines.append(build(src_at(hour, state=state, prev=at(WED, 6, 40), tone=tone))["greeting"]["text"])
    for line in lines:
        assert not JARGON.search(line) and "\u2014" not in line and "\u2013" not in line, line
        assert len(line) <= H.GREETING_MAX, line


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
