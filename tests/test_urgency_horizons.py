"""When an item is overdue, soon or calm, on every surface that says so.

Every surface (Home, work cases, Action requests, the local briefing)
counts soon by one horizon: due by the end of the second working day
after today, a weekend not counted (botcore.chat.urgency.SHARED). These
pins hold each surface at its edges, the second inside and the second
past the line, on a weekday and across a weekend. The other edges stay
their own: fire at one day, a request's expiry a day before its buttons
stop, and the three-day waits.

Made-up data, a pinned clock, the install's zone.
"""
from __future__ import annotations

import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import case_surface as C  # noqa: E402
import home_screen as H  # noqa: E402
import remote_briefing as RB  # noqa: E402
import urgency as U  # noqa: E402
from botcore.chat import action_requests as AR  # noqa: E402
from botcore.chat import thread_state as TS  # noqa: E402

ZONE = ZoneInfo("America/Denver")
DAY = 86400
# A Monday afternoon in the install's zone.
NOW = datetime(2026, 11, 23, 13, 10, tzinfo=ZONE).timestamp()
# A Friday afternoon of the same week.
FRI = datetime(2026, 11, 27, 13, 10, tzinfo=ZONE).timestamp()


@pytest.fixture(autouse=True)
def mountain(monkeypatch):
    """Action requests count working days on the process's local clock."""
    monkeypatch.setenv("TZ", "America/Denver")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def end_of(day: date) -> float:
    return datetime.combine(day, datetime.max.time().replace(microsecond=0), ZONE).timestamp()


def test_one_horizon_for_every_surface_is_two_working_days():
    assert U.SHARED == (2, "workdays")
    for surface in U.HORIZONS:
        assert U.horizon(surface) == U.SHARED, surface


# ── Home: soon through the second working day, fire under one day ─────

def test_home_soon_runs_through_the_second_working_day_and_overdue_is_past():
    wed = end_of(date(2026, 11, 25))
    assert H._urgency(wed, NOW) == "soon"
    assert H._urgency(wed + 1, NOW) == "calm"
    assert H._urgency(NOW - 1, NOW) == "overdue"
    assert H._urgency(NOW, NOW) == "soon"
    assert H._urgency(None, NOW) == "calm"
    assert H._urgency(0.0, NOW) == "calm"          # no date at all


def test_on_a_friday_home_counts_soon_over_the_weekend_to_tuesday():
    tue = end_of(date(2026, 12, 1))
    assert H._urgency(end_of(date(2026, 11, 29)), FRI) == "soon"     # Sunday
    assert H._urgency(tue, FRI) == "soon"
    assert H._urgency(tue + 1, FRI) == "calm"


def test_home_fire_is_overdue_or_under_one_day():
    assert H._fire("calm", NOW + DAY - 1, NOW) is True
    assert H._fire("soon", NOW + DAY, NOW) is False
    assert H._fire("overdue", None, NOW) is True
    assert H._fire("calm", None, NOW) is False


def _reply(lid: str, age: int) -> dict:
    return {"id": lid, "subject": f"Subject {lid}", "from_name": "Lee Example", "age_days": age,
            "conversation_id": f"conv-{lid}"}


def test_a_home_reply_turns_soon_on_its_third_day_and_counts_from_its_first():
    src = H.Sources(now=NOW, zone=ZONE, rows={}, replies=[_reply("r0", 0), _reply("r1", 1),
                                                         _reply("r2", 2), _reply("r3", 3)])
    src.cases = []
    got = {x["_lid"]: x["urgency"] for x in H.left(src) if x["kind"] == "reply"}
    assert got == {"r1": "calm", "r2": "calm", "r3": "soon"}


def test_a_home_briefing_item_is_soon_from_its_date():
    monday = datetime.fromtimestamp(NOW, ZONE).date()
    days = {n: (monday + timedelta(days=n)).isoformat() for n in (1, 2, 3)}
    src = H.Sources(now=NOW, zone=ZONE, rows={}, briefing={"today_top": [
        {"ref": "", "title": f"Due {days[1]}: Send the poster"},
        {"ref": "", "title": f"Due {days[2]}: Book the room"},
        {"ref": "", "title": f"Due {days[3]}: Order the frames"}]})
    src.cases = []
    got = {x["title"]: (x["urgency"], x["fire"]) for x in H.left(src)}
    # Tuesday and Wednesday are the two working days after Monday;
    # Thursday is past them. None is under one day away.
    assert got == {"Send the poster": ("soon", False), "Book the room": ("soon", False),
                   "Order the frames": ("calm", False)}


# ── work cases: the same horizon, overdue by the case's dates ─────────

def _case(due: str) -> dict:
    return {"id": "case-x", "person_name": "Avery Quinn", "person_email": "aq@example.org",
            "kind": "recommendation", "opened": "2026-11-10", "materials": [],
            "destinations": [{"id": "d1", "name": "Program A", "due": due, "method": "portal",
                              "link": "", "state": "accepted", "ledger_id": "task-d1",
                              "submitted_at": "", "evidence": ""}]}


def _case_item(due: str, now: float) -> dict:
    items, _ = C.home_items(H.Sources(now=now, zone=ZONE), cases=[_case(due)], rows={})
    assert len(items) == 1
    return items[0]


def test_a_case_is_soon_through_the_second_working_day_and_on_fire_under_one_day():
    wed = date(2026, 11, 25)
    end = end_of(wed)
    monday = datetime(2026, 11, 23, tzinfo=ZONE).timestamp()
    soon = _case_item(wed.isoformat(), monday)
    calm = _case_item(wed.isoformat(), monday - 1)          # Sunday's last second
    assert (soon["urgency"], soon["fire"]) == ("soon", False)
    assert (calm["urgency"], calm["fire"]) == ("calm", False)
    # Due on a Tuesday: soon from the Friday before, not the Thursday.
    friday = datetime(2026, 11, 27, tzinfo=ZONE).timestamp()
    assert _case_item("2026-12-01", friday)["urgency"] == "soon"
    assert _case_item("2026-12-01", friday - 1)["urgency"] == "calm"
    fire = _case_item(wed.isoformat(), end - DAY + 1)
    cool = _case_item(wed.isoformat(), end - DAY)
    assert (fire["urgency"], fire["fire"]) == ("soon", True)
    assert (cool["urgency"], cool["fire"]) == ("soon", False)
    past = _case_item("2026-11-22", NOW)
    assert (past["urgency"], past["fire"]) == ("overdue", True)
    assert past["mins"] == C.HOME_MINUTES == 30


# ── Action requests: the same horizon, a wait of three days ───────────

def _msg(at: float) -> dict:
    return {"kind": "card", "card": {"kind": "send"}, "posted_at": at, "text": "", "author": "bot"}


def test_a_request_is_soon_through_the_end_of_the_second_working_day():
    friday = datetime(2026, 11, 20, 10, 0).timestamp()
    edge = AR.soon_until(friday)
    assert datetime.fromtimestamp(edge) == datetime(2026, 11, 24, 23, 59, 59)
    fresh = _msg(friday - 600)
    assert AR.urgency(fresh, True, {"starts": edge}, friday)["urgency"] == "soon"
    assert AR.urgency(fresh, True, {"starts": edge + 1}, friday)["urgency"] == "calm"
    assert AR.urgency(fresh, True, {"starts": friday - 1}, friday)["urgency"] == "overdue"
    assert AR.urgency(fresh, True, {"due": "2026-11-24"}, friday)["urgency"] == "soon"


def test_a_request_waits_three_days_before_it_is_soon_and_expires_a_day_early():
    assert AR.urgency(_msg(NOW - 3 * DAY), True, {}, NOW) == {"urgency": "soon", "why": "waited",
                                                              "at": NOW - 3 * DAY}
    assert AR.urgency(_msg(NOW - 3 * DAY + 1), True, {}, NOW)["urgency"] == "calm"
    last = NOW - (TS.CARD_LIVE_S - DAY)          # its buttons stop in exactly one day
    assert AR.urgency(_msg(last), True, {}, NOW)["why"] == "waited"
    got = AR.urgency(_msg(last - 1), True, {}, NOW)
    assert (got["urgency"], got["why"]) == ("overdue", "expires")
    # a status line has no buttons that stop
    assert AR.urgency({**_msg(last - 1), "kind": "status"}, True, {}, NOW)["why"] == "waited"


# ── the local briefing: the same horizon, by date ─────────────────────

def test_the_local_briefing_names_a_date_two_working_days_out_or_past():
    today = date(2026, 11, 23)                     # a Monday
    cands = {f"r{n}": {"due": (today + timedelta(days=n)).isoformat()} for n in (-2, 0, 2, 3, 4)}
    cands["waits"] = {"due": today.isoformat(), "waiting": True}
    cands["none"] = {"due": ""}
    assert RB._soon_refs(cands, today, set()) == ["r-2", "r0", "r2"]
    assert RB._soon_refs(cands, today, {"r0"}) == ["r-2", "r2"]
    friday = date(2026, 11, 27)
    weekend = {f"f{n}": {"due": (friday + timedelta(days=n)).isoformat()} for n in (3, 4, 5)}
    assert RB._soon_refs(weekend, friday, set()) == ["f3", "f4"]      # Monday, Tuesday
    many = {f"x{n}": {"due": today.isoformat()} for n in range(9)}
    assert len(RB._soon_refs(many, today, set())) == 6
