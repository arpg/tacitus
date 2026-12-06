"""repeat_report: the read-only report of repeat showings, on a scratch
work record and a scratch ledger with a pinned clock and made-up rows: the
per-day and per-kind counts, an item shown the day before with no change,
no act within 48 hours, a line beside a card, the dry run of the new rules
and the stored posts' own repeat rates."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import item_work as iw  # noqa: E402
import ledger  # noqa: E402
import repeat_report as rr  # noqa: E402

ZONE = ZoneInfo("America/Denver")
MON = datetime(2026, 3, 9, 15, 0, tzinfo=timezone.utc)   # 08:00 local
TUE, WED = MON + timedelta(days=1), MON + timedelta(days=2)


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def world(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    clock = Clock(MON)
    monkeypatch.setattr(iw, "_now", clock)
    monkeypatch.setattr(iw, "_zone", lambda: ZONE)
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: True)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    conn = sqlite3.connect(str(tmp_path / "ledger.db"))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    conn.execute("CREATE TABLE IF NOT EXISTS ledger_events (seq INTEGER PRIMARY KEY, ts TEXT, entry_id TEXT, "
                 "kind TEXT, tier TEXT, signal TEXT, actor TEXT, evidence TEXT, note TEXT)")
    for rid, typ, meta in [("task-q1", "task", {}),
                           ("response-q2", "response_needed",
                            {"thread_brief": {"last_inbound": "2026-03-09T20:00:00Z"}}),
                           ("task-q3", "task", {})]:
        conn.execute("INSERT INTO ledger (id, type, status, description, date_identified, metadata, created_at, "
                     "updated_at, conversation_id) VALUES (?, ?, 'open', 'made up', ?, ?, ?, ?, ?)",
                     (rid, typ, "2026-03-01T00:00:00Z", json.dumps(meta), "2026-03-01T00:00:00Z",
                      "2026-03-01T00:00:00Z", f"conv-{rid}"))
    conn.commit()
    return {"clock": clock, "conn": conn, "base": priv / iw.DIRNAME}


def _show(clock, at, surface, section, lid, change="new", ref=""):
    clock.at = at
    d = iw.item(rows=[lid], conv=f"conv-{lid}")
    extra = {"change": change, "ref": ref or f"item:{lid}"} if surface == "home" else {}
    iw.shown(surface, [(d, section, 1, extra)] if extra else [(d, section, 1)])


def _report(world, after=False, acts=()):
    return rr.build(since=date(2026, 3, 9), until=date(2026, 3, 11), after=after, base=world["base"],
                    conn=world["conn"], now=WED + timedelta(days=5), zone=ZONE, runs=[], acts=list(acts))


def test_an_item_shown_two_days_running_with_nothing_new_counts_as_again_unchanged(world):
    c = world["clock"]
    _show(c, MON, "home", "left", "task-q1")
    _show(c, TUE, "home", "left", "task-q1", change="day")
    _show(c, MON, "home", "left", "response-q2")
    _show(c, TUE, "home", "left", "response-q2", change="day")       # new mail came Monday afternoon
    rep = _report(world)
    days = {d["day"]: d for d in rep["before"]["days"]}
    assert days["2026-03-09"]["shown"] == 2 and days["2026-03-09"]["again"] == 0
    assert days["2026-03-10"]["items"] == 2 and days["2026-03-10"]["again"] == 1
    kinds = {k["kind"]: k for k in rep["before"]["kinds"]}
    assert kinds["task"]["again"] == 1 and kinds["response_needed"]["again"] == 0


def test_a_showing_with_no_act_in_48_hours_is_counted_and_an_act_is_not(world):
    c = world["clock"]
    _show(c, MON, "home", "left", "task-q1")
    _show(c, MON, "home", "left", "task-q3")
    acts = [{"ts": MON + timedelta(hours=5), "act": "done", "rows": ["task-q3"], "conv": "", "seq": 1,
             "signal": ""}]
    t = _report(world, acts=acts)["before"]["total"]
    assert t["shown"] == 2 and t["closed"] == 2 and t["nothing"] == 1


def test_a_window_still_open_is_left_out_of_the_no_act_count(world):
    c = world["clock"]
    _show(c, MON, "home", "left", "task-q1")
    rep = rr.build(since=date(2026, 3, 9), until=date(2026, 3, 9), base=world["base"], conn=world["conn"],
                   now=MON + timedelta(hours=1), zone=ZONE, runs=[], acts=[])
    assert rep["before"]["total"]["shown"] == 1 and rep["before"]["total"].get("closed", 0) == 0


def test_so_far_today_is_counted_in_all_but_not_as_open_work(world):
    c = world["clock"]
    _show(c, MON, "home", "done", "task-q1", ref="closed:task-q1")
    t = _report(world)["before"]["total"]
    assert t["all"] == 1 and t.get("shown", 0) == 0


def test_a_briefing_line_for_an_item_with_a_card_that_day_is_also_a_card(world):
    c = world["clock"]
    _show(c, MON, "home", "left", "response-q2", ref="request:w1")
    _show(c, MON + timedelta(hours=1), "briefing:morning-briefing", "needs", "response-q2")
    rep = _report(world, after=True)
    assert rep["before"]["total"]["card"] == 1
    assert rep["after"]["total"].get("card", 0) == 0
    assert rep["after"]["moved"]["2026-03-09"]["card"] == 1


def test_the_dry_run_folds_an_unchanged_repeat_and_keeps_a_changed_one(world):
    c = world["clock"]
    _show(c, MON, "briefing:morning-briefing", "top", "task-q1")
    _show(c, MON + timedelta(hours=7), "briefing:afternoon-catchup", "since", "task-q1")
    _show(c, TUE, "home", "left", "task-q1", change="day")
    _show(c, MON, "home", "left", "response-q2")
    _show(c, TUE, "home", "left", "response-q2", change="day")
    rep = _report(world, after=True)
    assert rep["after"]["moved"]["2026-03-09"]["quiet"] == 1     # the afternoon repeat of the morning
    assert rep["after"]["moved"]["2026-03-10"]["quiet"] == 1     # Tuesday's look at the task
    after = {d["day"]: d for d in rep["after"]["days"]}
    assert after["2026-03-10"]["shown"] == 1 and after["2026-03-10"]["again"] == 0
    assert "| Day |" in rr.render(rep) and "Still open" in rr.render(rep)


def test_the_stored_posts_repeat_rates_by_bold_title():
    def post(*titles):
        return "\n".join(f"- *Item {t}* (someone): a line" for t in titles)
    runs = [{"ts": "2026-03-09T11:00:00+00:00", "agent": "morning-briefing", "post": post("A", "B")},
            {"ts": "2026-03-09T22:00:00+00:00", "agent": "afternoon-catchup", "post": post("B", "C")},
            {"ts": "2026-03-10T11:00:00+00:00", "agent": "morning-briefing", "post": post("A", "C", "D")},
            {"ts": "2026-03-10T12:00:00+00:00", "agent": "morning-briefing", "post": post("Z"), "dry_run": True}]
    got = rr.post_table(runs, ZONE)
    assert got["morning_items"] == 3 and got["in_previous_morning"] == 1 and got["in_previous_day"] == 2
    assert got["afternoon_items"] == 2 and got["in_same_morning"] == 1
    assert rr.post_items("1. *Same title* here\nplain line\n- *Same title*") == rr.post_items("- *same TITLE*")
