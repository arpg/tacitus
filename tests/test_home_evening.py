"""Home by the time of day (preprocessor/home_screen.py, docs/webchat.md,
Home, After work): the owner's work day from his working hours, the short
list after it (what takes a tap, a look or a short answer, and what cannot
wait, smallest first), the rest held for the morning in the one fold, the
way to the whole list for one evening, and the words that change with the
clock: the greeting, the headings, the next gap, the day of the last
check-in, the calendar's finished events and when a view goes out of date.
Every clock is pinned; made-up data only (tests/home_fixtures.py)."""
from __future__ import annotations

import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import item_registry as R  # noqa: E402
import preferences as P  # noqa: E402
from plain_words import JARGON  # noqa: E402

WED = date(2026, 12, 2)      # a working day
FRI = date(2026, 12, 4)
SAT = date(2026, 12, 5)
EVE = date(2026, 11, 25)     # the last working day before a two-day holiday


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    """Every setting at its code default, whatever a store holds."""
    monkeypatch.setattr(H, "_setting", lambda key, default: default)


def plain(text: str) -> None:
    assert not JARGON.search(text), text
    assert "—" not in text and "–" not in text, text


def at(day: date, hour: int, minute: int = 0) -> float:
    return datetime.combine(day, dtime(hour, minute), F.ZONE).timestamp()


def src_at(day: date, hour: int, minute: int = 0, *, hours: bool = True, evening: bool = True,
           holiday: bool = False, state: str = "normal") -> H.Sources:
    """The fixture's day pinned to `day`, its clock at hour:minute (a time
    before 4 is the next day's night), the briefing with the owner's
    working hours (Monday to Friday, 8:00 to 17:30) and the short list on."""
    with F.on(day):
        src = F.sources(state)
        src.cases = []                                  # no case store is read
        if hours:
            F.work_hours(src)
        if holiday:
            src.briefing = {**src.briefing, "tomorrows_events": list(src.briefing["tomorrows_events"]) + [
                F.all_day("Holiday", day + timedelta(days=1), 2)]}
    src.now = at(day + timedelta(days=1 if hour < 4 else 0), hour, minute)
    src.evening = evening
    return src


def build(day, hour, minute=0, **kw) -> dict:
    with F.on(day):
        return H.build(src_at(day, hour, minute, **kw))


def titles(items) -> list[str]:
    return [x["title"] for x in items]


# ── the work day ─────────────────────────────────────────────────────

def test_the_work_day_comes_from_the_working_hours_on_the_calendar():
    for hour, inside in ((6, False), (8, True), (12, True), (17, False), (18, False), (22, False), (0, False)):
        src = src_at(WED, hour, 30 if hour == 17 else 0)
        wd = H.workday(src, H.events(src))
        assert wd["in"] is inside and wd["how"] == "calendar", hour
    wd = H.workday(src_at(WED, 18), [])
    assert wd["ends"] == at(WED, 17, 30) and wd["next"] == at(WED + timedelta(days=1), 8)
    wd = H.workday(src_at(WED, 6), [])
    assert wd["next"] == at(WED, 8)                    # before the day begins, today's start is next
    # a weekend and a holiday on the calendar are days off: the next work day is Monday
    assert H.workday(src_at(SAT, 12), [])["next"] == at(SAT + timedelta(days=2), 8)
    src = src_at(EVE, 18, holiday=True)
    assert H.workday(src, H.events(src))["next"] == at(EVE + timedelta(days=5), 8)


def test_outlooks_working_hours_and_the_owners_own_times_and_nothing_known(monkeypatch):
    src = src_at(WED, 18, hours=False)
    assert H.workday(src, []) is None                   # no hours known: Home keeps its one shape
    assert H.build(src)["evening"] is None
    src.briefing = {**src.briefing, "working_hours": {"daysOfWeek": ["monday", "tuesday", "wednesday", "thursday"],
                                                       "startTime": "09:00:00.0000000", "endTime": "18:30:00.0000000"}}
    wd = H.workday(src, [])
    assert wd["how"] == "outlook" and wd["in"] is True
    # Thursday is the last working day in Outlook's list: Friday is off
    thu = src_at(WED + timedelta(days=1), 19, hours=False)
    thu.briefing = src.briefing
    assert H.workday(thu, [])["next"] == at(WED + timedelta(days=5), 9)
    # the owner's own times win over the working hours
    said = {"home.day_ends": "17:00", "home.day_starts": "07:15"}
    monkeypatch.setattr(H, "_setting", lambda key, default: said.get(key, default))
    wd = H.workday(src, [])
    assert wd["in"] is False and wd["next"] == at(WED + timedelta(days=1), 7, 15)
    # with no working hours at all, his two times make every day a work day
    sat = src_at(SAT, 12, hours=False)
    assert H.workday(sat, [])["in"] is True and H.workday(sat, [])["how"] == "settings"


def test_a_day_past_the_carried_span_takes_its_weekdays_windows():
    src = src_at(WED, 18)
    how, windows = H.work_hours(src)
    later = WED + timedelta(days=70)
    assert how == "calendar" and windows(later) == ([(480, 1050)] if later.weekday() < 5 else [])
    assert windows(SAT + timedelta(days=70)) == []


# ── what the short list keeps ────────────────────────────────────────

def _x(kind, mins, *, card="", fire=False, urgency="calm", due=None):
    return {"id": f"{kind}:x", "kind": kind, "mins": mins, "_card": card, "fire": fire, "urgency": urgency,
            "due": due}


def test_what_the_short_list_keeps_comes_from_the_kind_its_step_its_minutes_and_its_date():
    nxt = at(WED + timedelta(days=1), 8)
    keep = [_x("request", 2, card="send"),             # a ready draft: a glance and Send
            _x("proposal", 2),                        # Looks done: Done or Not done
            _x("question", 3),                        # a one-line answer
            _x("item", 20, fire=True),                # on fire, whatever its size
            _x("reply", 10, urgency="overdue"),       # overdue
            _x("item", 20, due=at(WED, 23, 59))]      # due before the next work day begins
    wait = [_x("reply", 10),                          # a reply to write from nothing
            _x("item", 20, due=at(WED + timedelta(days=1), 23, 59)),
            _x("request", 2, card="bulk"),            # several drafts to read
            _x("letter", 20), _x("case", 20),
            _x("question", 8)]                        # an answer that takes longer than the ceiling
    assert [H.for_now(x, nxt, H.EVENING_MINUTES) for x in keep] == [True] * len(keep)
    assert [H.for_now(x, nxt, H.EVENING_MINUTES) for x in wait] == [False] * len(wait)
    assert set(H.KIND_STEP.values()) | set(H.CARD_STEP.values()) | set(H.EVENING_STEPS) <= set(R.STEPS)
    # the ceiling is a setting: lowered, a three-minute answer waits too
    assert H.for_now(_x("question", 3), nxt, 2) is False


def test_after_work_the_list_is_short_smallest_first_and_the_rest_waits_in_the_one_fold():
    day = build(WED, 13, 10, evening=False)
    p = build(WED, 18, 30)
    assert p["heads"] == {"left": "For tonight"}
    assert titles(p["left"]) == ["Re: Lab budget", "Planning call"]   # the two taps; a draft to glance at and send
    assert [x["kind"] for x in p["held"]] == ["reply", "item", "reply", "item"]
    # nothing is hidden: every item of the day is on the short list or in the fold
    assert sorted(titles(p["left"] + p["held"])) == sorted(titles(day["left"] + day["held"]))
    assert p["fold"] == {"summary": "For the morning (4)", "label": "For the morning",
                         "line": "These wait for the morning."}
    assert p["tally"] == {"done": 5, "left": 2, "say": "things for tonight", "label": "5 done today, 2 for tonight"}
    assert p["next"] is None and p["tomorrow"] == {
        "head": "Tomorrow", "line": "First on the calendar: Planning call at 9:30. First on your list: Data access form."}
    assert p["evening"] == {"key": f"{(WED + timedelta(days=1)).isoformat()}T08:00", "full": False,
                            "button": "Show the whole list"}
    assert p["greeting"]["text"].endswith("The rest waits for the morning.")
    assert p["clear"] is None and p["facts"]["shape"] == "evening" and p["facts"]["held"] == 4
    # smallest first: a fire item of twenty minutes comes after the taps
    src = src_at(WED, 18, 30)
    src.rows["deadline-w1"]["deadline"] = WED.isoformat()
    src.briefing["today_top"][0]["title"] = f"Due {WED.isoformat()}: Send the workshop review"
    with F.on(WED):
        late = H.build(src)
    assert titles(late["left"]) == ["Re: Lab budget", "Planning call", "Send the workshop review"]


def test_the_evening_changes_nothing_it_holds():
    """Pure: the evening only places items; no choice runs, nothing is
    written, and an item in the fold opens in place as on any day."""
    import home_items
    src = src_at(WED, 18, 30)
    with F.on(WED):
        p = H.build(src)
        f = home_items.find(src, p["held"][0]["ref"])
    assert f is not None and f.item["id"] == p["held"][0]["ref"]
    assert src.listed["shape"] == "evening" and src.listed["left"] and len(src.listed["morning"]) == 4


def test_nothing_small_left_says_so_and_when_the_rest_comes_back():
    src = src_at(WED, 19)
    src.requests = {"waiting": [], "done": src.requests["done"]}
    with F.on(WED):
        p = H.build(src)
    assert p["left"] == [] and p["clear"] == {"head": "Nothing needs you tonight.",
                                              "line": "The rest waits for the morning."}
    assert p["fold"]["summary"] == "For the morning (4)"
    # "Nothing needs you tonight." is the card's own head: the greeting says it its own way
    assert p["greeting"]["text"] == "All clear for tonight. Enjoy your evening."


def test_a_weekend_and_the_day_before_a_holiday_hold_until_the_next_work_day():
    for day, kw in ((FRI, {}), (SAT, {}), (EVE, {"holiday": True})):
        p = build(day, 18, 30, **kw)
        assert p["fold"]["line"].startswith("These wait for Monday morning."), day
        assert p["tomorrow"]["head"] == "Monday" and p["tomorrow"]["line"].startswith("Your day starts at 8:00."), day
    # a Saturday's daytime is not "tonight"
    p = build(SAT, 12)
    assert p["heads"]["left"] == "For now" and p["tally"]["say"].endswith("for now")
    # before the work day begins, the rest waits until it does
    p = build(WED, 6)
    assert p["fold"]["summary"] == "Until 8:00 (4)" and p["tomorrow"]["head"] == "This morning"
    assert p["tomorrow"]["line"].startswith("First on the calendar: Group meeting at 9:00.")


def test_the_whole_list_this_evening_only_and_the_way_back():
    src = src_at(WED, 18, 30)
    key = f"{(WED + timedelta(days=1)).isoformat()}T08:00"
    src.full = key
    with F.on(WED):
        p = H.build(src)
    assert p["heads"]["left"] == "Left for you" and len(p["left"]) == 6 and p["fold"] is None
    assert p["evening"] == {"key": key, "full": True, "button": "Show the short list"}
    assert p["next"]["head"] == "The rest of today" and p["tomorrow"] is None
    # another evening's key is not this one: the short list again
    src = src_at(WED + timedelta(days=1), 18, 30)
    src.full = key
    with F.on(WED + timedelta(days=1)):
        assert H.build(src)["evening"]["full"] is False


def test_with_the_setting_off_or_in_working_hours_home_keeps_its_day_shape():
    for p in (build(WED, 18, 30, evening=False), build(WED, 13, 10)):
        assert p["evening"] is None and p["heads"]["left"] == "Left for you" and len(p["left"]) == 6
        assert p["tomorrow"] is None
    assert build(WED, 13, 10)["fold"] is None


def test_a_vacation_keeps_its_shape_and_a_trip_evening_shares_the_fold():
    day = WED
    with F.on(day):
        vac = F.sources("vacation")
        vac.cases = []
        F.work_hours(vac)
        vac.now, vac.evening = at(day, 19), True
        p = H.build(vac)
    assert p["mode"]["kind"] == "vacation" and p["evening"] is None
    assert p["fold"] == {"summary": "Peek anyway", "label": "Held for later", "line": ""}
    with F.on(day):
        trip = F.sources("travel")
        trip.cases = []
        F.work_hours(trip)
        trip.device_zone = ""
        trip.now, trip.evening = at(day, 19), True
        p = H.build(trip)
    assert p["mode"]["kind"] == "travel" and p["mode"]["line"].startswith("You are away until")
    assert p["fold"]["summary"].startswith("Show the rest (") and p["fold"]["label"] == "Held for later"
    assert p["fold"]["line"] == "These wait for the morning, or for when you are back."


def test_after_work_home_is_short_no_question_and_the_side_parts_fold():
    p = build(WED, 18, 30)
    assert p["shape"] == "evening" and p["question"] is None   # it comes back with the work day
    for hour in (6, 22):
        assert build(WED, hour)["question"] is None
    day = build(WED, 13, 10)
    assert day["shape"] == "day" and day["question"]["text"] == "What counts as urgent for you?"
    assert build(WED, 18, 30, evening=False)["question"] is not None   # Everything: the day's Home


# ── one clock: where he is ───────────────────────────────────────────

PARIS = "Europe/Paris"                               # eight hours ahead of home in December


def test_on_a_trip_eight_hours_ahead_his_evening_is_the_evening_there():
    src = src_at(WED, 11)                            # 11 am at home is 7 pm in Paris
    src.device_zone = PARIS
    assert H.here(src).key == PARIS and H.part_of_day(src) == "evening"
    with F.on(WED):
        p = H.build(src)
    assert p["mode"]["kind"] == "travel" and p["mode"]["line"].startswith("You are in another time zone.")
    assert p["heads"]["left"] == "For tonight" and p["facts"]["when"] == "tonight"
    assert p["greeting"]["text"].startswith("Safe travels.") and "tonight" in p["greeting"]["text"]
    # his working hours are local hours there: the next work day begins at 8:00 in Paris tomorrow
    assert p["tomorrow"]["head"] == "Tomorrow" and "Your day starts at 8:00." not in p["tomorrow"]["line"]
    assert p["evening"]["key"] == f"{(WED + timedelta(days=1)).isoformat()}T08:00"
    assert H.workday(src, H.events(src))["next"] == datetime.combine(
        WED + timedelta(days=1), dtime(8), H.ZoneInfo(PARIS)).timestamp()
    # one in the morning in Paris (5 pm at home): his today is Thursday, and the day begins this morning
    src.now = at(WED, 17)
    with F.on(WED):
        p = H.build(src)
    assert p["day"] == "Thursday, December 3" and H.part_of_day(src) == "night"
    assert p["tomorrow"]["head"] == "This morning" and p["heads"]["left"] == "For tonight"
    assert p["stale_after"] == datetime.combine(WED + timedelta(days=1), dtime(4), H.ZoneInfo(PARIS)).timestamp()
    # at 9 am in Paris (1 am at home) he is at work there: the day's shape
    src.now = at(WED + timedelta(days=1), 1)
    with F.on(WED):
        assert H.build(src)["evening"] is None


def test_travel_modes_zone_is_his_clock_when_the_device_says_none():
    src = src_at(WED, 11)
    src.travel = {"enabled": True, "timezone": PARIS, "until": (WED + timedelta(days=3)).isoformat()}
    assert H.here(src).key == PARIS
    src.travel["until"] = (WED - timedelta(days=1)).isoformat()   # the trip is over: home again
    assert H.here(src) == F.ZONE
    src.device_zone = "Not/AZone"                                 # a name zoneinfo does not know
    assert H.here(src) == F.ZONE


def test_the_check_in_and_the_calendar_read_his_day_there():
    src = src_at(WED, 17)                            # 1 am Thursday in Paris
    src.device_zone = PARIS
    src.checkin = {"prev": at(WED, 9), "last": src.now}   # 5 pm Wednesday in Paris
    src.recent = [{"channel": "main", "thread_key": "t7", "unread": 1, "last_at": at(WED, 16)}]
    with F.on(WED):
        p = H.build(src)
    assert p["since"]["day"] == "yesterday"
    assert [e["title"] for e in p["calendar"]] == ["Planning call"]   # his Thursday's calendar
    assert p["done"] == []                            # nothing done since his midnight


# ── the words that change with the clock ─────────────────────────────

# What the greeting says at each time on a working day, after work on and
# off: the template's line for the fixture's day (the last check-in at
# 8:12, so 6:00 and 0:30 are a first look). It leads with one thing and
# never says how many things are left: the tally under it does.
GREETINGS = {
    (0, False): "Late one. 2 things are due today, a draft to send first.",
    (6, False): "Morning. 2 things are due tomorrow, a draft to send first. Today is a good day for it.",
    (6, True): "Morning. Only quick things are on the list for now. The rest waits until 8:00.",
    (12, True): "Since this morning, Tacitus wrote a draft. It waits for your Send.",
    (18, False): "Since this morning, Tacitus closed an item and wrote a draft. The list can wait for the morning.",
    (18, True): "Only quick things are on the list for tonight. The rest waits for the morning.",
    (22, False): "Since this morning, Tacitus closed an item and wrote a draft. The list can wait for the morning.",
    (22, True): "Only quick things are on the list for tonight. The rest waits for the morning.",
}
# What nudges him toward the list: never after work, in the evening or at night.
NUDGES = ("Start there", "Start with it", "a good day for it", "waits for your Send", "wait for your Send",
          "stretch for the list")


@pytest.mark.parametrize("hour,after", sorted(GREETINGS))
def test_the_greeting_says_the_time_of_day(hour, after):
    p = build(WED, hour, 30 if hour == 0 else 0, evening=after)
    text = p["greeting"]["text"]
    assert text == GREETINGS[(hour, after)]
    assert str(len(p["left"])) not in text.replace("2 things are due", "")
    if hour >= 17 or hour < 4 or p["shape"] == "evening":
        assert not any(n in text for n in NUDGES), text


def test_the_day_before_a_holiday_says_when_the_list_comes_back_even_with_the_whole_list():
    p = build(EVE, 18, holiday=True, evening=False)
    assert p["greeting"]["text"].endswith("The list can wait for Monday morning.")
    assert "6" not in p["greeting"]["text"]


def test_since_names_the_day_of_the_last_check_in():
    src = src_at(WED, 7)
    src.checkin = {"prev": at(WED - timedelta(days=1), 21, 40), "last": src.now}
    src.recent = [{"channel": "main", "thread_key": "t7", "unread": 1, "last_at": at(WED, 6, 50)}]
    with F.on(WED):
        assert H.build(src)["since"]["day"] == "yesterday"
    src.checkin = {"prev": at(WED - timedelta(days=3), 15), "last": src.now}
    with F.on(WED):
        assert H.build(src)["since"]["day"] == "on Sunday"
    assert H._since_day(WED - timedelta(days=9), WED) == "on November 23" and H._since_day(WED, WED) == ""


def test_the_calendar_marks_what_ended_and_the_gap_says_what_it_is():
    p = build(WED, 15, 30, evening=False)
    assert [e["past"] for e in p["calendar"]] == [True, True]
    assert p["next"]["head"] == "The rest of today"
    assert build(WED, 13, 10)["next"]["head"] == "Your next gap"
    assert [e["past"] for e in build(WED, 13, 10)["calendar"]] == [True, False]
    late = src_at(WED, 0, 30, evening=False)
    with F.on(WED):
        gap = H.next_gap(late, H.events(late), H.left(late))
    assert gap["head"] == "Your calendar" and gap["line"] == "It is late. Your calendar starts at 9:30."


def test_a_view_says_when_it_goes_out_of_date():
    cases = [((WED, 13, 10), at(WED, 14)),            # the seminar starts: the gap is gone
             ((WED, 15, 30), at(WED, 17)),            # the evening begins
             ((WED, 17, 10), at(WED, 17, 30)),        # the work day ends
             ((WED, 22, 30), at(WED + timedelta(days=1), 0)),   # midnight: a new today
             ((WED, 0, 30), at(WED + timedelta(days=1), 4)),
             ((WED, 6, 0), at(WED, 8))]               # the work day begins
    for (day, h, m), want in cases:
        assert build(day, h, m)["stale_after"] == want, (h, m)


def test_every_new_word_is_plain():
    for day in (WED, SAT, EVE):
        for hour in (6, 12, 18, 22, 0):
            for after in (True, False):
                p = build(day, hour, 30 if hour == 0 else 0, evening=after, holiday=day == EVE)
                words = [p["greeting"]["text"], p["heads"]["left"], p["tally"]["say"], p["tally"]["label"]]
                words += [p[k][f] for k, f in (("next", "head"), ("next", "line"), ("tomorrow", "head"),
                                               ("tomorrow", "line"), ("clear", "head"), ("clear", "line"),
                                               ("evening", "button")) if p.get(k)]
                words += [v for v in (p["fold"] or {}).values()] + [(p["since"] or {}).get("day", "")]
                for w in words:
                    plain(w)


def test_the_models_evening_line_is_checked_against_what_it_was_given():
    p = build(WED, 18, 30)
    f = p["facts"]
    assert H.checked_line("Evening. Only quick ones tonight, the rest waits for the morning.", f)
    # the size of the short list is the tally's: a count of it is not the model's to say
    assert not H.checked_line("Evening. 2 things for tonight, 4 can wait for the morning.", f)
    assert not H.checked_line("Evening. 6 things for tonight.", f)
    prompt = H.greeting_prompt(f, "breezy", [], [])
    assert "work day is over" in prompt and "waits for the morning" in prompt


# ── the work record ──────────────────────────────────────────────────

def test_the_work_record_names_the_evening_sections_and_the_look():
    src = src_at(WED, 18, 30)
    with F.on(WED):
        H.build(src)
        got = R.shown_changes(src, {}, extras=lambda s: {"cases": [], "merges": {}, "drafts": {}, "threads": {}})
    sections = {}
    for _parts, section, _rank, extra in got:
        sections.setdefault(section, 0)
        sections[section] += 1
        assert (extra["mode"], extra["shape"]) == ("normal", "evening")
    assert sections["evening"] == 2 and sections["morning"] == 4 and "left" not in sections
    day = src_at(WED, 13, 10)
    with F.on(WED):
        H.build(day)
        got = R.shown_changes(day, {}, extras=lambda s: {"cases": [], "merges": {}, "drafts": {}, "threads": {}})
    assert {s for _p, s, _r, _e in got} == {"left", "done"} and {e["shape"] for *_, e in got} == {"day"}


# ── Home as the bot serves it ────────────────────────────────────────

def test_home_serves_the_whole_list_to_the_device_that_asked_and_records_the_tick_alone():
    from test_home_screen import FakeFE
    src = src_at(WED, 18, 30)
    key = f"{(WED + timedelta(days=1)).isoformat()}T08:00"
    home = H.Home(FakeFE(), clock=lambda: src.now, sources=lambda tz: src_at(WED, 18, 30), background=False)
    with F.on(WED):
        short = home.payload()
        whole = home.payload("America/Denver", full=key)
        again = home.payload()
        odd = home.payload("", full="<script>")      # not a key: the short list
    assert short["heads"]["left"] == "For tonight" and whole["heads"]["left"] == "Left for you"
    assert again is short and odd is short             # each look kept apart from the whole list
    assert home._listed_src.listed["shape"] == "evening"   # what the work record keeps is the tick's own look
    # Settings, Home, After work: Everything keeps the day's shape
    home.settings["evening"] = False
    home._cache.clear()
    with F.on(WED):
        assert home.payload()["evening"] is None


# ── the settings ─────────────────────────────────────────────────────

def test_the_day_and_the_ceiling_are_typed_settings_and_none_names_a_policy():
    assert P.check_value("home.day_ends", "17:30") == "17:30"
    assert P.check_value("home.day_starts", "7:05") == "07:05"
    assert P.check_value("home.day_ends", "none") is None and P.check_value("home.day_ends", None) is None
    for bad in ("25:00", "5pm", "17.30", 17):
        with pytest.raises(ValueError):
            P.check_value("home.day_ends", bad)
    assert P.check_value("home.evening_minutes", "4") == 4
    for key in ("home.day_ends", "home.day_starts", "home.evening_minutes"):
        assert not P.is_policy_key(key), key
        assert P.code_default(key) == {"home.day_ends": H.DAY_ENDS, "home.day_starts": H.DAY_STARTS,
                                       "home.evening_minutes": H.EVENING_MINUTES}[key]


def test_home_reads_the_owners_ceiling_and_hours(monkeypatch):
    said = {"home.evening_minutes": 1}
    monkeypatch.setattr(H, "_setting", lambda key, default: said.get(key, default))
    # no tap fits in one minute; the draft due by tomorrow's end of day cannot wait, so it stays
    assert titles(build(WED, 18, 30)["left"]) == ["Re: Lab budget"]
    said = {"home.day_ends": "19:00"}
    monkeypatch.setattr(H, "_setting", lambda key, default: said.get(key, default))
    assert build(WED, 18, 30)["evening"] is None       # his day runs to 7 PM

