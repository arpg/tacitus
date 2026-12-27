"""How the meetings lookup reads the calendars (calendar_people.window):
a read slower than a turn waits is said as slow and fills the cache for
the next turn; the last good read serves a slow or failed one with its
age, within a bound; slow and failed are logged apart, by kind and the
error's type, never an address; a calendar not read twice in a row goes to
the status light, an Outlook one only where the calendar is Outlook; the
rule tells the model to say nothing of the calendars unless the turn is
about a date or a meeting; the bot's warm-up reads them before a turn; the
days back are read less often than the days ahead. Made-up calendars,
made-up example.org people; every wait is on the state, never a sleep."""
from __future__ import annotations

import threading
import time
import types
from datetime import timedelta
from pathlib import Path

import pytest

from test_calendar_people import (CP, KIT, LAST, MEET, NOISE, NOW, Cal, _Pinned, block, ic,  # noqa: F401
                                  ledger, lodge_row, owner_trust, world)

HEAD = "Meetings with the item's people (his calendars, times on his clock, America/Denver; data)"
NEXT = (f'- Next: Wed 2026-12-16 10:00-10:30, with Kit Moreau (asker), certain: "Budget check-in" '
        f'(event id {MEET["id"]})')
G1 = "g1@example.com"
AHEAD = (NOW, NOW + timedelta(days=CP.HORIZON_DAYS))
BACK = (NOW - timedelta(days=CP.PAST_DAYS), NOW)


class Gated(Cal):
    """Made-up calendars whose reads wait until the test opens the gate,
    each span asked kept; `fail` names calendars not read (with the
    exception each gives), `down` makes every read raise."""

    def __init__(self, events, fail=None):
        super().__init__(events)
        self.go = threading.Event()
        self.go.set()
        self.spans: list = []
        self.fail = dict(fail or {})
        self.down = False

    def read(self, start, end):
        self.spans.append((start, end))
        assert self.go.wait(30)
        self.reads += 1
        if self.down:
            raise RuntimeError("the calendar service is down for g1@example.com")
        got = [e for e in self.events if start <= CP._start(e) <= end and e["calendar"] not in self.fail]
        ok = [c for c in ("outlook", G1) if c not in self.fail]
        return got, ok, list(self.fail), dict(self.fail)


def gated(monkeypatch, events, fail=None) -> Gated:
    cal = Gated(events, fail)
    monkeypatch.setattr(CP, "SOURCE", cal)
    CP.clear_cache()
    return cal


def settle():
    """Every read started is over (the reads run in the background)."""
    for job in list(CP._READS.values()):
        assert job.done.wait(30)


@pytest.fixture
def clock(monkeypatch):
    """The lookup's clock, moved on by hand: shift[0] seconds later."""
    shift = [0.0]
    monkeypatch.setattr(CP, "_mono", lambda: time.monotonic() + shift[0])
    return shift


def calendar_record() -> list[dict]:
    import calendar_reads
    return calendar_reads.failing(calendar_reads.load())


# ── a slow read ──────────────────────────────────────────────────────

def test_a_cold_read_slower_than_a_turn_waits_is_said_as_slow_and_fills_the_cache(world, monkeypatch, caplog):
    cal = gated(monkeypatch, [MEET, LAST])
    cal.go.clear()
    monkeypatch.setattr(CP, "READ_TIMEOUT_S", 0.3)
    rid = lodge_row()
    text, ctx = block(rid)
    lines = text.splitlines()
    assert f"{HEAD}: his calendars gave no answer in time (a slow read, not a failure)." in lines
    assert ic.CAL_UNREAD in lines and "could not be read" not in text.replace(ic.CAL_UNREAD, "")
    data = ctx.parts["calendar"].data
    assert (data["status"], data["why"], data["unread"]) == ("unread", "slow", 0)
    assert "age_min" not in data and "unread_kinds" not in data
    assert "(slow); it has no read to give" in caplog.text
    # a second turn while the read is still going waits on the same read
    block(rid)
    assert sorted(cal.spans) == sorted([BACK, AHEAD])
    cal.go.set()
    settle()
    assert "the days ahead took" in caplog.text and "(a turn waits 0s)" in caplog.text
    text, ctx = block(rid)
    assert NEXT in text.splitlines() and ctx.parts["calendar"].data["status"] == "found"
    assert "why" not in ctx.parts["calendar"].data and cal.reads == 2       # the slow read filled the cache


def test_a_slow_read_gives_the_last_good_read_with_its_age_within_a_bound(world, monkeypatch, caplog, clock):
    cal = gated(monkeypatch, [MEET, LAST])
    rid = lodge_row()
    fresh, ctx = block(rid)
    assert ctx.parts["calendar"].as_of == "2026-12-01T01:35:00Z"
    settle()
    cal.go.clear()
    monkeypatch.setattr(CP, "READ_TIMEOUT_S", 0.3)
    clock[0] += 20 * 60
    text, ctx = block(rid)
    lines = text.splitlines()
    stale = ic.CAL_STALE.format(ago="20 minutes")
    assert f"{HEAD}, as read 20 minutes ago (a fresh read was slow):" in lines
    assert NEXT in lines and f"{ic.CAL_TIE} {stale}" in lines
    assert '- Last: Mon 2026-11-02 14:00-15:00, with Kit Moreau (asker): "Kickoff"' in lines
    part = ctx.parts["calendar"]
    assert (part.data["status"], part.data["why"], part.data["age_min"]) == ("found", "slow", 20)
    assert "2026-12-01T01:14:" <= part.as_of <= "2026-12-01T01:15:00Z"   # as of the read it gives
    assert "it has the read from 20 minutes ago" in caplog.text
    # with the read fresh the same block has none of these words
    assert [x for x in fresh.splitlines() if "ago" in x or "was slow" in x] == []
    # past the bound, no read is given: the slow read is said as slow
    clock[0] += CP.STALE_S
    text, ctx = block(rid)
    assert f"{HEAD}: his calendars gave no answer in time (a slow read, not a failure)." in text.splitlines()
    assert "Budget check-in" not in text and ctx.parts["calendar"].data["status"] == "unread"
    cal.go.set()
    settle()


# ── a failed read ────────────────────────────────────────────────────

def test_a_failed_read_is_logged_by_its_type_and_said_as_failed(world, monkeypatch, caplog, clock):
    cal = gated(monkeypatch, [MEET, LAST])
    rid = lodge_row()
    block(rid)
    settle()
    cal.down = True
    clock[0] += 10 * 60
    text, ctx = block(rid)
    assert f"{HEAD}, as read 10 minutes ago (a fresh read failed):" in text.splitlines()
    assert ctx.parts["calendar"].data["why"] == "failed"
    assert "the read of the days ahead failed as a whole (RuntimeError)" in caplog.text
    assert "(failed); it has the read from 10 minutes ago" in caplog.text
    assert G1 not in caplog.text and "service is down" not in caplog.text
    CP.clear_cache()
    text, ctx = block(rid)
    assert f"{HEAD}: the read of his calendars failed." in text.splitlines() and ic.CAL_UNREAD in text
    # a caller with no timeout (a verb) gets the exception
    CP.clear_cache()
    with pytest.raises(RuntimeError):
        CP.window(now=NOW)


def test_a_calendar_not_read_twice_in_a_row_goes_to_the_status_light_by_kind(world, monkeypatch, caplog, clock):
    import status_light
    cal = gated(monkeypatch, NOISE + [MEET], fail={G1: RuntimeError(f"invalid_grant for {G1}")})
    rid = lodge_row()
    text, ctx = block(rid)
    assert NEXT in text                                         # found on the calendar read
    cal.events = list(NOISE)
    CP.clear_cache()
    text, ctx = block(rid)
    assert f"{HEAD}: one of his Google calendars could not be read now." in text.splitlines()
    assert ctx.parts["calendar"].data["unread_kinds"] == {"google": 1}
    assert "a Google calendar was not read (RuntimeError)" in caplog.text
    assert G1 not in caplog.text and "invalid_grant" not in caplog.text
    assert calendar_record() == []                              # once is not yet a condition
    clock[0] += CP.CACHE_S + 1
    block(rid)                                                  # the days ahead again: twice in a row
    [row] = calendar_record()
    assert (row["kind"], row["reason"]) == ("google", "sign-in")
    assert "on 2 reads in a row (RuntimeError): on the status light" in caplog.text
    light = status_light.src_calendars(status_light.Ctx(
        now=0, private=world / "private", logs=world, sentinel_dir=world, boundary_file=world / "x",
        ea=world, live=world))
    assert [c.title for c in light] == ["A calendar cannot be read"] and "Google" in light[0].line
    # read again: logged; a Google entry stays for the preprocess's own read to clear
    cal.fail = {}
    clock[0] += CP.CACHE_S + 1
    block(rid)
    assert "a Google calendar was read again after 2 reads" in caplog.text
    assert [r["kind"] for r in calendar_record()] == ["google"]


def test_an_outlook_calendar_goes_on_the_light_only_where_the_calendar_is_outlook(world, monkeypatch, clock):
    import accounts
    import calendar_reads
    cal = gated(monkeypatch, NOISE, fail={"outlook": RuntimeError("HTTP 503 from the service")})
    rid = lodge_row()
    for _ in range(2):
        text, _ = block(rid)
        clock[0] += CP.CACHE_S + 1
    assert f"{HEAD}: his Outlook calendar could not be read now." in text.splitlines()
    assert [(r["kind"], r["reason"]) for r in calendar_record()] == [("outlook", "service")]
    calendar_reads.mark("google", G1, "the preprocess's own note")
    cal.fail = {}
    block(rid)                                                  # read well: the Outlook entry drops
    assert [r["kind"] for r in calendar_record()] == ["google"]
    calendar_reads.mark("google", G1, None)
    # on an install whose calendar is Google, an Outlook calendar is never a condition
    monkeypatch.setattr(accounts, "configured", lambda kind, **kw: "google")
    cal.fail = {"outlook": RuntimeError("HTTP 401")}
    for _ in range(3):
        clock[0] += CP.CACHE_S + 1
        block(rid)
    assert calendar_record() == []
    settle()


def _live_reads(monkeypatch, backend):
    """LiveCalendars.read on made-up modules: the install's calendar backend
    is `backend`, Graph raises, one Google account reads empty."""
    calls = []

    def graph_get_all(path, params):
        calls.append(path)
        raise RuntimeError("HTTP 503")

    class _List:
        def execute(self):
            return {"items": []}

    class _Events:
        def list(self, **kw):
            return _List()

    svc = types.SimpleNamespace(events=lambda: _Events())
    mods = {
        "accounts": types.SimpleNamespace(configured=lambda kind, **kw: backend),
        "graph_client": types.SimpleNamespace(graph_get_all=graph_get_all),
        "institution": types.SimpleNamespace(owner_addresses=lambda: set()),
        "google_calendar_client": types.SimpleNamespace(
            _get_google_accounts=lambda: [{"email": G1}], _build_service=lambda a: svc),
    }
    monkeypatch.setattr(CP, "_mod", lambda name: mods[name])
    got = CP.LiveCalendars().read(*AHEAD)
    return got, calls


def test_the_lookup_reads_outlook_only_where_the_calendar_is_outlook(monkeypatch):
    (events, read, unread, errors), calls = _live_reads(monkeypatch, "google")
    assert (read, unread, errors, calls) == ([G1], [], {}, [])
    (events, read, unread, errors), calls = _live_reads(monkeypatch, "graph")
    assert (read, unread, calls) == ([G1], ["outlook"], ["/me/calendarView"])
    # The Mac's calendars are read through the seam, and no answer of theirs
    # sends the lookup to Outlook.
    (events, read, unread, errors), calls = _live_reads(monkeypatch, "macos")
    assert (read, unread, calls) == ([G1], ["macos"], [])


def test_a_damaged_record_of_the_choice_reads_no_main_calendar(monkeypatch, tmp_path):
    """Which calendar is the main one is not known: Outlook does not answer
    in its place, and a Google calendar beside it is still read."""
    import accounts
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    (tmp_path / accounts.OWNER_FILE).write_text('{"calendar": {"back')
    real = CP._mod
    calls = []
    svc = types.SimpleNamespace(events=lambda: types.SimpleNamespace(
        list=lambda **kw: types.SimpleNamespace(execute=lambda: {"items": []})))
    mods = {"accounts": accounts,
            "graph_client": types.SimpleNamespace(graph_get_all=lambda *a, **kw: calls.append(a) or []),
            "institution": types.SimpleNamespace(owner_addresses=lambda: set()),
            "google_calendar_client": types.SimpleNamespace(
                _get_google_accounts=lambda: [{"email": G1}], _build_service=lambda a: svc)}
    monkeypatch.setattr(CP, "_mod", lambda name: mods.get(name) or real(name))
    events, read, unread, errors = CP.LiveCalendars().read(*AHEAD)
    assert (events, read, unread, calls) == ([], [G1], [CP.MAIN], [])
    assert isinstance(errors[CP.MAIN], accounts.AccountsUnreadable)
    # The status light has a condition of its own for that file.
    monkeypatch.setattr(CP, "_owner", lambda: True)
    assert not any(CP._to_light(c, errors[CP.MAIN]) for c in (CP.MAIN, CP.OUTLOOK, CP.MAC))


def test_a_main_calendar_nobody_knows_is_never_called_outlook(world, monkeypatch):
    """The lookup, a tie and an item say the sentence or "main calendar", and
    a row tied to an Outlook event stays as it is."""
    import accounts
    sentence = str(accounts.AccountsUnreadable())
    rid = lodge_row()
    ledger.patch(rid, None, before_event={"id": MEET["id"], "calendar": "outlook", "start": MEET["start"],
                                          "all_day": False, "lead_days": 1, "why": "with_people"},
                 actor=CP.FOLLOW_ACTOR)
    cal = gated(monkeypatch, [], {CP.MAIN: accounts.AccountsUnreadable()})
    cal.get = lambda *a: pytest.fail("the event was asked for on Outlook")
    got = CP.events_with([KIT], now=NOW)
    assert (got["status"], got["calendars_unread"], got["why"]) == ("unread", [CP.MAIN], sentence)
    assert CP.check_tie(MEET["id"], people=[KIT], now=NOW)["error"] == f"{sentence} Nothing is tied."
    assert CP.follow(apply=True, now=NOW)["unread"] == [rid]
    text, ctx = block(rid)
    assert "his main calendar could not be read now." in text and "Outlook" not in text
    assert ctx.parts["calendar"].data["unread_kinds"] == {CP.MAIN: 1}
    # Another calendar that is not read keeps the words it has.
    gated(monkeypatch, [], {G1: RuntimeError("x")})
    assert "why" not in CP.events_with([KIT], now=NOW)


# ── the days back and the days ahead ─────────────────────────────────

def test_the_days_back_are_read_less_often_than_the_days_ahead(world, monkeypatch, clock):
    cal = gated(monkeypatch, [MEET, LAST])
    rid = lodge_row()
    block(rid)
    settle()
    assert sorted(cal.spans) == sorted([BACK, AHEAD])
    clock[0] += CP.CACHE_S + 1
    text, _ = block(rid)                                        # the days ahead alone, from where the days back end
    assert cal.spans[2:] == [AHEAD] and '- Last: Mon 2026-11-02' in text
    clock[0] += CP.BACK_S
    text, _ = block(rid)
    settle()
    assert sorted(cal.spans[3:]) == sorted([BACK, AHEAD]) and NEXT in text


def test_an_event_in_both_reads_is_one_event(world, monkeypatch):
    at_split = CP.event(id="AAMkAtSplit", calendar="outlook", start="2026-12-01T01:35:00Z",
                        end="2026-12-01T02:05:00Z", title="Call", others=[KIT])
    cal = gated(monkeypatch, [at_split, MEET])
    w = CP.window(now=NOW)
    assert cal.reads == 2 and [e["id"] for e in w.events].count("AAMkAtSplit") == 1
    assert (w.start, w.end) == (BACK[0], AHEAD[1]) and w.read == ["outlook", G1] and w.unread == []


# ── the warm-up ──────────────────────────────────────────────────────

def test_the_warm_up_reads_the_calendars_before_a_turn_needs_them(world, monkeypatch):
    cal = gated(monkeypatch, [MEET, LAST])
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert CP.start_warm() is False                             # a test's calendars, or no owner: never alone
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(CP, "datetime", _Pinned)                # the warm-up reads at the turn's clock
    try:
        assert CP.start_warm(every=3600, source=cal) is True
        assert CP.start_warm(every=3600, source=cal) is False   # once per process
        deadline = time.monotonic() + 30
        while (cal.reads < 2 or not all(j.done.is_set() for j in list(CP._READS.values()))) \
                and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        assert cal.reads == 2
        monkeypatch.setattr(CP, "READ_TIMEOUT_S", 0.0)          # the turn does not wait at all
        rid = lodge_row()
        text, _ = block(rid)
        assert NEXT in text.splitlines() and cal.reads == 2
    finally:
        CP.stop_warm()


def test_the_bot_starts_the_warm_up():
    src = (Path(__file__).resolve().parent.parent / "ea-chat-bot.py").read_text(encoding="utf-8")
    at = src.index("_calendar_people.start_warm()")
    assert src.index("FRONTEND.run_forever()") > at > src.index("def _restart_catchup")
