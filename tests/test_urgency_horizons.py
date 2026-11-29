"""When an item is overdue, soon or calm, on every surface that says so.

Each surface keeps the horizon it has today (Home, work cases, Action
requests, the local briefing), and these pins hold each one at its edges:
the second before and the second at the line. The values come from one
table (botcore.chat.urgency.HORIZONS); a surface names its row.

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
from botcore.chat import action_requests as AR  # noqa: E402
from botcore.chat import thread_state as TS  # noqa: E402

ZONE = ZoneInfo("America/Denver")
DAY = 86400
# A Monday afternoon in the install's zone.
NOW = datetime(2026, 11, 23, 13, 10, tzinfo=ZONE).timestamp()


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


# ── Home: soon is under two days of clock time, fire under one ────────

def test_home_soon_is_under_forty_eight_hours_and_overdue_is_past():
    assert H._urgency(NOW + 2 * DAY - 1, NOW) == "soon"
    assert H._urgency(NOW + 2 * DAY, NOW) == "calm"
    assert H._urgency(NOW - 1, NOW) == "overdue"
    assert H._urgency(NOW, NOW) == "soon"
    assert H._urgency(None, NOW) == "calm"
    assert H._urgency(0.0, NOW) == "calm"          # no date at all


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
    tomorrow = (datetime.fromtimestamp(NOW, ZONE).date() + timedelta(days=1)).isoformat()
    later = (datetime.fromtimestamp(NOW, ZONE).date() + timedelta(days=2)).isoformat()
    src = H.Sources(now=NOW, zone=ZONE, rows={}, briefing={"today_top": [
        {"ref": "", "title": f"Due {tomorrow}: Send the poster"},
        {"ref": "", "title": f"Due {later}: Book the room"}]})
    src.cases = []
    got = {x["title"]: (x["urgency"], x["fire"]) for x in H.left(src)}
    # Tuesday 23:59 is under two days away, Wednesday's is not; neither
    # is under one day.
    assert got == {"Send the poster": ("soon", False), "Book the room": ("calm", False)}


# ── work cases: the same clock as Home, overdue by the case's dates ───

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


def test_a_case_is_soon_under_forty_eight_hours_and_on_fire_under_one_day():
    wed = date(2026, 11, 25)
    end = end_of(wed)
    soon = _case_item(wed.isoformat(), end - 2 * DAY + 1)
    calm = _case_item(wed.isoformat(), end - 2 * DAY)
    assert (soon["urgency"], soon["fire"]) == ("soon", False)
    assert (calm["urgency"], calm["fire"]) == ("calm", False)
    fire = _case_item(wed.isoformat(), end - DAY + 1)
    cool = _case_item(wed.isoformat(), end - DAY)
    assert (fire["urgency"], fire["fire"]) == ("soon", True)
    assert (cool["urgency"], cool["fire"]) == ("soon", False)
    past = _case_item("2026-11-22", NOW)
    assert (past["urgency"], past["fire"]) == ("overdue", True)
    assert past["mins"] == C.HOME_MINUTES == 30


# ── Action requests: two working days, a wait of three days ───────────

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


# ── the local briefing: three calendar days by date ───────────────────

def test_the_local_briefing_names_a_date_three_days_out_or_past():
    today = date(2026, 11, 23)
    cands = {f"r{n}": {"due": (today + timedelta(days=n)).isoformat()} for n in (-2, 0, 3, 4)}
    cands["waits"] = {"due": today.isoformat(), "waiting": True}
    cands["none"] = {"due": ""}
    assert RB._soon_refs(cands, today, set()) == ["r-2", "r0", "r3"]
    assert RB._soon_refs(cands, today, {"r0"}) == ["r-2", "r3"]
    many = {f"x{n}": {"due": today.isoformat()} for n in range(9)}
    assert len(RB._soon_refs(many, today, set())) == 6
