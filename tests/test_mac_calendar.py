"""The calendars on a Mac, read through the accounts seam (calendar.backend
macos) by every reader of the owner's calendar, against FakeNativeHelper.

Two rules run through it. A calendar that was not read (no helper, no
permission, no answer in time, a calendar that is gone) never looks like an
empty one: no time is offered, and a person reads why. And the calendar is
only read: a command or a staged event that would change it says so in plain
words. The client's own behaviour is in test_native_accounts.py.
"""
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import native_accounts as na  # noqa: E402
import scheduling_engine as se  # noqa: E402

MT = ZoneInfo("America/Denver")
ME = "me@example.edu"
SCOPE = {
    "backend": {"calendar": "macos"},
    "calendar": {"addresses": [ME], "calendars": [
        {"id": "CAL-WORK", "title": "Calendar"},
        {"id": "CAL-FAM", "title": "Family", "blocking": False},
        {"id": "CAL-EA", "title": "EA-Managed"}],
        "default": "CAL-WORK", "ea_managed": "CAL-EA"},
}


def _z(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=MT)


def _weekday(ahead: int) -> date:
    d = datetime.now(MT).date() + timedelta(days=ahead)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d


@pytest.fixture
def fake():
    f = na.FakeNativeHelper(read_only=True)
    f.add_calendar("CAL-WORK", "Calendar")
    f.add_calendar("CAL-FAM", "Family", writable=False)
    f.add_calendar("CAL-EA", "EA-Managed")
    return f


@pytest.fixture
def mac(fake, monkeypatch):
    """The solver on this Mac's calendars, with no Google account."""
    client = na.NativeCalendarClient(na.NativeHelper(fake), na.scope_from_dict(SCOPE))
    monkeypatch.setattr(se, "graph", client)
    monkeypatch.setattr(se.gcal, "get_all_events", lambda *a, **k: se.gcal.LAST_FETCH_ERRORS.clear() or [])
    monkeypatch.setattr(se.gcal, "_get_google_accounts", lambda: [])
    monkeypatch.setattr(se.gcal, "_ea_managed_source", lambda: None)
    monkeypatch.setattr(se, "_load_prefs", lambda: {"timezone": "America/Denver"})
    monkeypatch.setattr(se, "USER_TZ", MT)
    return client


def _working_hours(fake, days=30):
    first = datetime.now(MT).date()
    for n in range(days):
        d = first + timedelta(days=n)
        fake.add_event("CAL-EA", "wh Working Hours", _z(_at(d, 9)), _z(_at(d, 17)),
                       id="WH", occurrence=_z(_at(d, 9)), recurring=True)


def _run(argv, capsys):
    """(exit status, stdout, stderr) of one solver verb."""
    args = se.build_parser().parse_args(argv)
    try:
        se.run_verb(args)
        code = 0
    except SystemExit as e:
        code = e.code or 0
    out = capsys.readouterr()
    return code, out.out, out.err


PROPOSE = ["propose-meeting", "--duration", "30", "--num-options", "5", "--attendees", "[]"]


def _unread(fake, how):
    if how == "denied":
        fake.permissions["calendar"] = "denied"
    elif how == "not asked":
        fake.permissions["calendar"] = "not-determined"
    elif how == "gone":
        del fake.calendars["CAL-WORK"]
    elif how == "no answer":
        def late(args):
            raise na.NativeError("timeout", "the helper agent did not answer in 60 s")
        fake._v_list_events = late


UNREAD = ["denied", "not asked", "gone", "no answer"]


# ── the solver ────────────────────────────────────────────────────────

def test_the_solver_offers_times_around_the_events_on_the_mac(mac, fake, capsys):
    _working_hours(fake)
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Seminar", _z(_at(day, 9)), _z(_at(day, 12)))
    code, out, _err = _run(PROPOSE + ["--earliest-date", str(day), "--latest-date", str(day)], capsys)
    assert code == 0
    starts = [datetime.fromisoformat(o["start"].replace("Z", "+00:00")).astimezone(MT)
              for o in json.loads(out)["options"]]
    assert starts and all(s >= _at(day, 12) for s in starts), starts


def test_a_calendar_that_does_not_block_costs_no_time(mac, fake):
    _working_hours(fake)
    day = _weekday(3)
    fake.add_event("CAL-FAM", "School play", _z(_at(day, 9)), _z(_at(day, 17)))
    fake.add_event("CAL-FAM", "Visit", f"{day}T00:00:00-06:00", f"{day}T23:59:59-06:00", all_day=True)
    got = se.compute_free_slots(outlook_events=mac.get_calendar_view(days_ahead=14),
                                google_events=[], days_ahead=14)
    free = [s for s in got["slots"] if s["start"].startswith(str(day))]
    assert free, "an event on a calendar marked blocking: false took the day"
    fake.add_event("CAL-WORK", "Retreat", _z(_at(day, 9)), _z(_at(day, 17)))
    got = se.compute_free_slots(outlook_events=mac.get_calendar_view(days_ahead=14),
                                google_events=[], days_ahead=14)
    assert not [s for s in got["slots"] if s["start"].startswith(str(day))]


@pytest.mark.parametrize("how", UNREAD)
@pytest.mark.parametrize("argv", [
    PROPOSE,
    ["validate-draft", "--times", json.dumps([_at(_weekday(3), 10).isoformat()])],
], ids=["propose-meeting", "validate-draft"])
def test_the_solver_offers_no_time_from_a_calendar_it_could_not_read(mac, fake, capsys, argv, how):
    _working_hours(fake)
    _unread(fake, how)
    code, out, err = _run(argv, capsys)
    assert code == se.GRAPH_TEMPFAIL_EXIT and out == ""
    assert "Your calendar was not read, so no time can be called free." in err
    assert "Traceback" not in err and "native" not in err.lower()


# ── the briefing ──────────────────────────────────────────────────────

@pytest.fixture
def pre(mac, monkeypatch, tmp_path):
    import preprocess
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(preprocess, "calendar_client", mac)
    return preprocess


def _light(tmp_path):
    import status_light
    private = tmp_path / "private"
    return status_light.src_calendars(status_light.Ctx(
        now=0, private=private, logs=private, sentinel_dir=private, boundary_file=private / "x",
        ea=private, live=private))


@pytest.mark.parametrize("how", UNREAD)
def test_the_briefing_goes_on_without_the_calendar_and_offers_no_free_time(pre, fake, how, tmp_path):
    _working_hours(fake)
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert calendar == [] or all(e["source_calendar"] for e in calendar)
    assert not_read is None and pre.compute_merged_availability(calendar)
    assert pre.LAST_CALENDAR_FETCH_ERRORS == [] and _light(tmp_path) == []

    _unread(fake, how)
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert calendar == [] and not_read["account"] == "Mac Calendar"
    assert pre.compute_merged_availability(calendar, not_read=not_read) == []
    assert "no time can be called free" in pre.LAST_CALENDAR_FETCH_ERRORS[0]["error"]
    [c] = _light(tmp_path)
    assert c.id == "mac-calendar" and "it offers no meeting times" in c.line
    assert ("awake" in c.todo) is (how == "no answer")

    import remote_briefing
    [line] = remote_briefing._calendar_lines({"calendar_fetch_errors": pre.LAST_CALENDAR_FETCH_ERRORS[:1]})
    assert "no time can be called free" in line


def test_a_good_read_clears_the_warning(pre, fake, tmp_path):
    _working_hours(fake)
    fake.permissions["calendar"] = "denied"
    _views, not_read = pre._read_calendar({"days_ahead": 14})
    pre.compute_merged_availability([], not_read=not_read)
    assert [c.id for c in _light(tmp_path)] == ["mac-calendar"]
    fake.permissions["calendar"] = "authorized"
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert pre.compute_merged_availability(calendar, not_read=not_read)
    assert _light(tmp_path) == []


def test_another_backends_failure_still_ends_the_run(pre, monkeypatch):
    class Down:
        def get_calendar_view(self, **kw):
            raise RuntimeError("503")
    monkeypatch.setattr(pre, "calendar_client", Down())
    with pytest.raises(RuntimeError):
        pre._read_calendar({"days_ahead": 14})
