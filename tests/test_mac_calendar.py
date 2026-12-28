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
    "calendar": {"calendars": [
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


def test_a_meeting_the_owner_declined_leaves_its_time_free(mac, fake):
    _working_hours(fake)
    day = _weekday(3)
    ev = fake.add_event("CAL-WORK", "Panel", _z(_at(day, 9)), _z(_at(day, 17)), attendees=[
        {"name": "Me", "email": ME, "status": "accepted", "is_current_user": True}])

    def free():
        got = se.compute_free_slots(outlook_events=mac.get_calendar_view(days_ahead=14),
                                    google_events=[], days_ahead=14)
        return [s for s in got["slots"] if s["start"].startswith(str(day))]
    assert free() == []
    ev["attendees"][0]["status"] = "declined"
    assert free()


def test_a_meeting_marked_free_costs_time_only_as_an_accepted_invite(mac, fake):
    _working_hours(fake)
    day = _weekday(3)
    ev = fake.add_event("CAL-WORK", "Panel", _z(_at(day, 9)), _z(_at(day, 17)), availability="free",
                        organizer={"name": "Robin", "email": "robin@example.com"}, attendees=[
                            {"name": "Me", "email": ME, "status": "accepted", "is_current_user": True}])

    def taken():
        got = se.compute_free_slots(outlook_events=mac.get_calendar_view(days_ahead=14),
                                    google_events=[], days_ahead=14)
        return not [s for s in got["slots"] if s["start"].startswith(str(day))]
    assert taken()
    ev["attendees"][0]["status"] = "pending"
    assert not taken()
    ev["attendees"][0]["status"] = "accepted"
    ev["organizer"] = {"name": "Me", "email": ME, "is_current_user": True}
    assert not taken()
    [view] = [e for e in mac.get_calendar_view(days_ahead=14) if e["subject"] == "Panel"]
    assert view["responseStatus"] == {"response": "organizer"}, "what calendar-view gives the mirrors"


def test_the_scope_file_the_docs_show_is_enough(fake, monkeypatch, mac, capsys):
    """Read out of docs/macos-native-accounts.md: the calendars alone."""
    doc = (ROOT / "docs" / "macos-native-accounts.md").read_text()
    part = doc[doc.index("## Read the calendars on this Mac"):]
    text = part[part.index("```json") + 7:]
    text = text[:text.index("```")]
    assert text.count('"<id>"') == 2
    scope = json.loads(text.replace("<id>", "CAL-WORK", 1).replace("<id>", "CAL-FAM", 1))
    client = na.NativeCalendarClient(na.NativeHelper(fake), na.scope_from_dict(scope))
    monkeypatch.setattr(se, "graph", client)
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Seminar", _z(_at(day, 9)), _z(_at(day, 10)))
    fake.add_event("CAL-FAM", "School play", _z(_at(day, 13)), _z(_at(day, 14)))
    fake.add_event("CAL-EA", "wh Working Hours", _z(_at(day, 9)), _z(_at(day, 17)))
    got = client.get_calendar_view(days_ahead=14)
    assert [(e["subject"], e["blocks_availability"]) for e in got] == [("Seminar", True), ("School play", False)]
    code, out, _err = _run(["validate-draft", "--times", json.dumps([_at(day, 9).isoformat()])], capsys)
    assert code == 0 and "Seminar" in out


RESCHEDULE = ["reschedule-brief", "--sender", "robin@example.com"]


@pytest.mark.parametrize("how", UNREAD)
def test_a_reschedule_brief_never_says_no_meeting_when_it_could_not_read(mac, fake, capsys, monkeypatch, how):
    monkeypatch.setattr(se, "_run_self", lambda *a: pytest.fail("went on without the calendar"))
    _unread(fake, how)
    code, out, err = _run(RESCHEDULE, capsys)
    assert code == se.GRAPH_TEMPFAIL_EXIT and out == ""
    assert err.splitlines()[-1].endswith("Your calendar was not read, so no time can be called free.")
    assert "Traceback" not in err


def test_a_reschedule_brief_finds_the_meeting_and_stages_nothing(only_read, mac, fake, capsys, monkeypatch):
    monkeypatch.setattr(se, "_run_self", lambda *a: {"options": [], "status": "ok"})
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Coffee", _z(_at(day, 9)), _z(_at(day, 10)), attendees=[
        {"name": "Robin", "email": "robin@example.com", "status": "accepted"}])
    code, out, _err = _run(RESCHEDULE, capsys)
    got = json.loads(out)
    assert code == 0 and [m["subject"] for m in got["meetings"]] == ["Coffee"]
    assert "cannot add, move or delete events" in got["how_to_stage"]
    assert "pending-event-update" not in out
    monkeypatch.setattr(only_read, "configured", lambda kind, **kw: "graph")
    _code, out, _err = _run(RESCHEDULE, capsys)
    assert "pending-event-update.json" in json.loads(out)["how_to_stage"]


def test_a_graph_failure_beside_the_mac_ends_the_verb_in_its_own_words(mac, monkeypatch, capsys):
    """The thread, or a colleague's free/busy, can still come from Graph."""
    import graph_client

    class Down(Exception):
        pass
    monkeypatch.setattr(graph_client, "failure_line", lambda e: "Outlook is down." if isinstance(e, Down) else None)

    def func(args):
        raise Down()
    with pytest.raises(SystemExit) as e:
        se.run_verb(type("A", (), {"func": staticmethod(func)}))
    assert e.value.code == se.GRAPH_TEMPFAIL_EXIT and capsys.readouterr().err == "Outlook is down.\n"


def test_the_mac_is_never_asked_for_a_colleagues_free_busy_as_graph_is(mac, monkeypatch):
    seen = []
    monkeypatch.setattr(se.availability, "schedule_detail", lambda *a, fetch, **k: seen.append(fetch) or {})
    start = datetime.now(timezone.utc)
    se._schedule_detail(["robin@example.com"], start, start + timedelta(hours=1))
    assert seen == [None]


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


def test_the_count_of_events_ahead_is_unknown_after_a_failed_read(pre, fake):
    fake.add_event("CAL-WORK", "Seminar", _z(_at(_weekday(3), 9)), _z(_at(_weekday(3), 10)))
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert pre._events_ahead(calendar, not_read) == 1
    fake.events.clear()
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert pre._events_ahead(calendar, not_read) == 0
    _unread(fake, "denied")
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    assert pre._events_ahead(calendar, not_read) is None


def test_a_plain_event_on_the_macs_ea_managed_calendar_takes_its_time(pre, fake):
    _working_hours(fake)
    day = _weekday(3)

    def free():
        (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
        return [s for s in pre.compute_merged_availability(calendar, not_read=not_read)
                if s["start"].startswith(str(day))]
    assert free()
    fake.add_event("CAL-EA", "Dentist", _z(_at(day, 9)), _z(_at(day, 17)))
    assert free() == []


def _brief_of(pre, **more):
    """The parts of a briefing Home, the plan and the review read, from the
    read as the fake helper gives it now."""
    (calendar,), not_read = pre._read_calendar({"days_ahead": 14})
    pre.compute_merged_availability(calendar, not_read=not_read)
    return {"todays_events": calendar, "calendar_fetch_errors": pre.LAST_CALENDAR_FETCH_ERRORS, **more}


def test_home_the_plan_and_the_review_tell_an_unread_calendar_from_an_empty_day(pre, fake):
    import briefing_review
    import home_fixtures
    import home_screen
    import remote_briefing
    now = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)

    def seen():
        b = _brief_of(pre)
        src = home_fixtures.sources("normal")
        src.briefing = b
        prompts = []
        remote_briefing.ask_plan("morning-briefing", b, {}, rules="", now=now,
                                 chat=lambda msgs, **kw: prompts.append(json.loads(msgs[1]["content"])) or ({}, {}))
        home = home_screen.build(src)
        return home["calendar"], home["calendar_not_read"], prompts[0]["today_calendar"], \
            briefing_review._calendar_lines(b, now.date())
    assert seen() == ([], "", [], [])
    _unread(fake, "denied")
    events, line, plan, review = seen()
    assert events == [] and line.endswith("Your calendar was not read, so no time can be called free.")
    assert plan == review and plan[0].startswith("NOT READ")


def test_home_says_that_the_record_of_the_calendar_cannot_be_read(tmp_path, monkeypatch):
    import accounts
    import home_fixtures
    import home_screen
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    src = home_fixtures.sources("normal")
    assert home_screen.build(src)["calendar_not_read"] == ""
    (tmp_path / accounts.OWNER_FILE).write_text("")
    assert home_screen.build(src)["calendar_not_read"] == str(accounts.AccountsUnreadable())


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


# ── the calendar commands (the mediator runs them as the owner) ───────

@pytest.fixture
def ga(mac, monkeypatch):
    """graph_actions on an install whose calendar is the Mac's; any request
    to Graph fails the test."""
    import accounts
    import graph_actions
    monkeypatch.setattr(accounts, "configured",
                        lambda kind, **kw: "macos" if kind == "calendar" else "graph")
    monkeypatch.setattr(accounts, "calendar", lambda: mac)

    def no_graph(*a, **k):
        raise AssertionError("a request went to Graph")
    monkeypatch.setattr(graph_actions.graph, "_request", no_graph, raising=False)
    for name in ("get_calendar_view", "get_event", "create_event", "update_event", "delete_event",
                 "clear_hold", "graph_get_all"):
        monkeypatch.setattr(graph_actions.graph, name, no_graph)
    return graph_actions


def _cli(ga, capsys, fn, **kw):
    args = type("A", (), kw)()
    try:
        getattr(ga, fn)(args)
        code = 0
    except SystemExit as e:
        code = e.code
    return code, json.loads(capsys.readouterr().out)


def test_the_calendar_commands_read_the_mac(ga, fake, capsys):
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Seminar", _z(_at(day, 9)), _z(_at(day, 12)), recurring=True,
                   occurrence=_z(_at(day, 9)))
    fake.add_event("CAL-FAM", "School play", _z(_at(day, 13)), _z(_at(day, 14)))
    fake.add_event("CAL-EA", "wh Working Hours", _z(_at(day, 9)), _z(_at(day, 17)))
    code, got = _cli(ga, capsys, "cmd_calendar_view", start=f"{day}T00:00:00", end=f"{day}T23:59:59", days=7)
    assert code == 0 and [e["subject"] for e in got["events"]] == ["Seminar", "School play"]
    seminar, play = got["events"]
    assert seminar["start_local"].startswith(f"{day}T09:00:00")
    # No rule can be read for a series, so each occurrence stands alone.
    assert seminar["series_master_id"] == "" and "blocks_availability" not in seminar
    assert play["blocks_availability"] is False
    code, one = _cli(ga, capsys, "cmd_get_event", event_id=seminar["id"])
    assert one["subject"] == "Seminar" and one["id"] == seminar["id"]


@pytest.mark.parametrize("how", UNREAD)
def test_a_calendar_command_that_could_not_read_says_so_and_fails(ga, fake, capsys, how):
    _unread(fake, how)
    code, got = _cli(ga, capsys, "cmd_calendar_view", start=None, end=None, days=7)
    assert code == 1 and set(got) == {"error"}
    assert got["error"].endswith("Your calendar was not read, so no time can be called free.")


@pytest.mark.parametrize("fn, kw", [
    ("cmd_create_event", {"subject": "Lunch", "start": "2027-01-05T12:00:00", "end": "2027-01-05T13:00:00"}),
    ("cmd_update_event", {"event_id": "ne_x"}),
    ("cmd_delete_event", {"event_id": "ne_x"}),
    ("cmd_clear_hold", {"event_id": "ne_x"}),
])
def test_a_change_to_the_mac_calendar_is_refused_before_the_approval_is_spent(
        ga, fake, capsys, monkeypatch, fn, kw):
    spent = []
    monkeypatch.setattr(ga, "_validate_and_consume_token", lambda *a: spent.append(a) or {"ok": True})
    before = list(fake.calls)
    _code, got = _cli(ga, capsys, fn, confirm_token="tok", **kw)
    assert got["status"] == "unsupported" and "cannot add, move or delete events" in got["error"]
    assert spent == [] and fake.calls == before


# ── the mirrors on the EA-Managed calendar ────────────────────────────

def test_the_reconciler_mirrors_each_event_that_takes_time(ga, fake, capsys):
    import calendar_reconciler as cr
    day = _weekday(3)
    for n in (0, 7):
        d = day + timedelta(days=n)
        fake.add_event("CAL-WORK", "Group", _z(_at(d, 9)), _z(_at(d, 10)), id="S", recurring=True,
                       occurrence=_z(_at(d, 9)))
    fake.add_event("CAL-FAM", "School play", _z(_at(day, 13)), _z(_at(day, 14)))
    _code, view = _cli(ga, capsys, "cmd_calendar_view", start=None, end=None, days=20)

    def no_master(_id):
        raise AssertionError("asked for a series the Mac cannot describe")
    got = cr.scan_outlook(view["events"], no_master)
    assert [i["summary"] for i in got.values()] == ["Group", "Group"]
    assert sorted(i["start_local"] for i in got.values()) == [
        f"{day}T09:00:00", f"{day + timedelta(days=7)}T09:00:00"]


# ── meetings with someone ─────────────────────────────────────────────

def _people(ga, monkeypatch):
    import calendar_people as cp
    import institution
    monkeypatch.setattr(institution, "owner_addresses", lambda: {ME})
    monkeypatch.setattr(cp.LiveCalendars, "accounts", lambda self: [])
    return cp


def test_the_lookup_of_meetings_reads_the_mac(ga, fake, monkeypatch):
    cp = _people(ga, monkeypatch)
    now = datetime.now(timezone.utc)
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Coffee", _z(_at(day, 9)), _z(_at(day, 10)), attendees=[
        {"name": "Me", "email": ME, "status": "accepted", "is_current_user": True},
        {"name": "Robin", "email": "robin@example.com", "status": "accepted"}])
    events, read, unread, errors = cp.LiveCalendars().read(now, now + timedelta(days=30))
    assert (read, unread, errors) == (["macos"], [], {})
    assert [(e["calendar"], e["title"], e["others"]) for e in events] == [
        ("macos", "Coffee", ["robin@example.com"])]
    assert cp.LiveCalendars().get("macos", events[0]["id"])["start"] == events[0]["start"]
    fake.events.clear()
    assert cp.LiveCalendars().get("macos", events[0]["id"]) is None


@pytest.mark.parametrize("how", ["denied", "no answer"])
def test_a_meeting_is_never_gone_because_the_mac_was_not_read(ga, fake, monkeypatch, how):
    cp = _people(ga, monkeypatch)
    now = datetime.now(timezone.utc)
    day = _weekday(3)
    fake.add_event("CAL-WORK", "Coffee", _z(_at(day, 9)), _z(_at(day, 10)))
    [ev], *_ = cp.LiveCalendars().read(now, now + timedelta(days=30))
    _unread(fake, how)
    if how == "no answer":
        fake._v_get_event = fake._v_list_events
    _events, read, unread, errors = cp.LiveCalendars().read(now, now + timedelta(days=30))
    assert (read, unread) == ([], ["macos"])
    assert cp._light_error(errors["macos"]) == {"denied": "permission-denied", "no answer": "timeout"}[how]
    with pytest.raises(na.NativeError):
        cp.LiveCalendars().get("macos", ev["id"])


def test_the_lookup_and_the_briefing_keep_one_warning(ga, fake, monkeypatch, tmp_path):
    cp = _people(ga, monkeypatch)
    import calendar_reads
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(cp, "_owner", lambda: True)
    calendar_reads.note("macos", [{"account": calendar_reads.MAC_ACCOUNT, "error": "permission-denied"}])
    assert cp._to_light("macos", na.NativeError("permission-denied", "calendar"))
    assert [c.id for c in _light(tmp_path)] == ["mac-calendar"]
    cp._off_light("macos")
    assert _light(tmp_path) == []


# ── what stages a change ──────────────────────────────────────────────

@pytest.fixture
def only_read(monkeypatch):
    """An install whose calendar the owner chose to read on his Mac."""
    import accounts
    monkeypatch.setattr(accounts, "configured",
                        lambda kind, **kw: "macos" if kind == "calendar" else "graph")
    return accounts


def test_no_hold_is_tried_for_the_times_a_reply_offers(only_read, monkeypatch):
    import offer_holds
    monkeypatch.setattr(offer_holds, "no_hold", lambda d: False)

    def nothing(*a, **k):
        raise AssertionError("a hold was tried")
    assert offer_holds.place("conv", "Tue Jan 5 2027 at 10:00 am works.", ["robin@example.com"],
                             runner=nothing, creator=nothing, clearer=nothing) == []


def test_no_invite_is_offered_after_a_send_or_on_a_waiting_offer(only_read, monkeypatch, tmp_path):
    import invite_offer

    def nothing(*a, **k):
        raise AssertionError("the thread was read for an offer that cannot be made")
    assert invite_offer.offer("d1", "conv", {"text": "Tue at 10 works"}, said="", where={}, route={},
                              read=nothing) is None
    settled = []
    monkeypatch.setattr(invite_offer, "settle", lambda *a, **k: settled.append(a))
    start = datetime.now(timezone.utc) + timedelta(days=2)
    got = invite_offer.tap("d1", {"event": {"start": start.isoformat(),
                                            "end": (start + timedelta(hours=1)).isoformat()}})
    assert "event" not in got and "cannot add, move or delete events" in got["said"] and settled


def test_a_time_they_took_is_told_and_not_staged(only_read, monkeypatch):
    import sched_acceptance as sa
    monkeypatch.setattr(sa, "existing", lambda *a, **k: "")
    monkeypatch.setattr(sa, "validate", lambda *a, **k: {"conflicts": [], "fetch_errors": [], "checked": True})

    class Holds:
        def release(self, *a, **k):
            raise AssertionError("the holds go only with an invite")

        def hold_ids(self, *a):
            return []
    event = {"subject": "Coffee", "start": "2027-01-05T10:00:00-07:00", "end": "2027-01-05T10:30:00-07:00"}
    accept = {"message_id": "m", "conversation_id": "c", "row_id": "r1", "kept": False}
    rows = []
    for kept in (False, True):
        out = sa.stage([{"message_id": f"m{kept}", "conversation_id": "c", "row_id": "r1", "kept": kept,
                         "acceptance": {"event": dict(event), "when": "Tue Jan 5 at 10:00"}}],
                       record=False, holds=Holds(), set_last_action=lambda *a: rows.append(a))
        if kept:
            assert out == []
        else:
            [it] = out
            assert "staged_event" not in it
            assert it["handoff"].startswith("They took Tue Jan 5 at 10:00. It is free. ")
            assert it["handoff"].endswith("Make the change in the Calendar app.") and rows == []
    for check in ({"fetch_errors": ["Mac Calendar"], "checked": True}, {"fetch_errors": [], "checked": False}):
        monkeypatch.setattr(sa, "validate", lambda *a, **k: {"conflicts": [], **check})
        [it] = sa.stage([dict(accept, acceptance={"event": dict(event), "when": "Tue Jan 5 at 10:00"})],
                        record=False, holds=Holds(), set_last_action=lambda *a: None)
        assert "I could not check that it is free." in it["handoff"] and "It is free" not in it["handoff"]
    [(row, said)] = rows
    assert row == "r1" and "They took Tue Jan 5 at 10:00." in said


def test_a_lane_stages_nothing_on_it_but_can_on_a_google_calendar(only_read):
    import mcp_tools
    import sched_agent
    wrote = []

    def writer(path, text):
        wrote.append(json.loads(text))
        return 0, "", ""
    ev = {"subject": "Lunch", "start": "2027-01-05T12:00:00", "end": "2027-01-05T13:00:00"}
    for action, event in (("stage-event", ev), ("stage-event", [dict(ev, calendar="a@example.com"), ev]),
                          ("stage-event-delete", dict(ev, event_id="ne_x"))):
        got, _ = sched_agent.live_write(action, {"event": event}, {}, writer=writer)
        assert got["status"] == "refused" and "Calendar app" in got["note"]
    assert wrote == []
    got, _ = sched_agent.live_write("stage-event", {"event": dict(ev, calendar="a@example.com")}, {},
                                    writer=writer)
    assert got["status"] == "staged" and len(wrote) == 1
    with pytest.raises(mcp_tools.Refusal) as e:
        mcp_tools.stage_event(dict(ev, attendees=["robin@example.com"]), "client")
    assert e.value.code == "unsupported"


def test_every_chat_turn_is_told_that_the_calendar_is_only_read(only_read, monkeypatch, tmp_path):
    import resident_context
    note = only_read.calendar_write_note(owner=True)
    assert "ONLY READ" in note and "Google" in note
    assert resident_context._calendar_note() == note
    monkeypatch.setattr(resident_context, "STATE_FILE", tmp_path / "resident-context.json")
    import bot_source
    bot_source.bind_private_state()
    from preprocessor.chatbot import turn_prompt
    monkeypatch.setattr(turn_prompt._accounts, "configured", only_read.configured)

    def built():
        text, _debug = resident_context.build_dispatch(
            user_msg="move my lunch", thread_ts="t1", msg_ts="m1", session_id="s-1", briefing_blurb="",
            skill_blurb="", detected_skills=[], scheduling_ctx="", needed_modules=set())
        return note in text, note in turn_prompt._tools_block("/x/body.txt")
    assert built() == (True, True)
    monkeypatch.setattr(only_read, "configured", lambda kind, **kw: "graph")
    assert only_read.calendar_write_note(owner=True) == "" == resident_context._calendar_note()
    monkeypatch.setattr(turn_prompt._accounts, "configured", only_read.configured)
    assert built() == (False, False)


def test_an_item_names_the_macs_calendars_it_could_not_read():
    import item_context
    data = item_context._calendar_data({"status": "unread", "horizon_days": 30, "people": [], "read": [],
                                        "unread": ["macos"]}, [])
    assert data["unread_kinds"] == {"macos": 1}
    assert item_context._unread_words(data["unread_kinds"]) == "the calendars on his Mac"
