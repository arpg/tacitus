#!/usr/bin/env python3
"""Tests for calendar fetch-failure surfacing.

A Google account whose token expired returns [] from get_events, which
the availability solver would otherwise read as "completely free". The
failure is carried instead:
  - google_calendar_client.LAST_FETCH_ERRORS records per-account errors
  - scheduling_engine.compute_free_slots returns them alongside the slots
  - preprocess.compute_merged_availability snapshots them into
    preprocess.LAST_CALENDAR_FETCH_ERRORS
  - briefing dicts carry them as `calendar_fetch_errors` for the skills
    to surface as a :warning: line.

The solver half of the same channel (`propose-meeting` /
`validate-draft`) is pinned in test_availability_model.py.
"""

import os
import sys
import tempfile
import traceback
from pathlib import Path

# No test may touch production state. google_calendar_client does
# AUTH_DIR.mkdir() and preprocess does STATE_DIR.mkdir() at import, so EA_DIR
# must be a sandbox BEFORE the imports below; unset, it resolves to the live
# ~/.ea.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-calfetch-")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

import google_calendar_client as gcal  # noqa: E402
import scheduling_engine as sched_engine  # noqa: E402
import preprocess  # noqa: E402


def test_token_color_polarity_mapping():
    """Tokened events are colored by polarity so the calendar reads at a glance:
    green wh, red nm/p0, amber p1/p2, graphite wr; plain events get no color."""
    assert gcal._token_color("wh Working Hours") == "10"     # green
    assert gcal._token_color("nm Lunch") == "11"             # red
    assert gcal._token_color("p0 Board meeting") == "11"     # red
    assert gcal._token_color("p1 Avoid if possible") == "6"  # amber
    assert gcal._token_color("p2 Prefer mornings") == "6"    # amber
    assert gcal._token_color("wr Remote day") == "8"         # graphite
    assert gcal._token_color("HOLD: prep time") is None      # plain -> no color
    assert gcal._token_color("") is None


def test_get_all_events_resets_error_journal():
    gcal.LAST_FETCH_ERRORS.append({"account": "stale@x", "error": "old"})
    orig_accounts = gcal._get_google_accounts
    orig_ea = gcal._ea_managed_source
    gcal._get_google_accounts = lambda: []
    gcal._ea_managed_source = lambda: None  # isolate from the EA-Managed source
    try:
        gcal.get_all_events(days_ahead=1)
        assert gcal.LAST_FETCH_ERRORS == [], "journal must reset per fetch"
    finally:
        gcal._get_google_accounts = orig_accounts
        gcal._ea_managed_source = orig_ea


def test_failed_account_lands_in_journal():
    orig_accounts = gcal._get_google_accounts
    orig_build = gcal._build_service
    orig_ea = gcal._ea_managed_source
    gcal._get_google_accounts = lambda: [{"email": "gray.isenberg27@example.com"}]
    gcal._build_service = lambda email: None  # simulate auth failure
    gcal._ea_managed_source = lambda: None  # isolate from the EA-Managed source
    try:
        events = gcal.get_all_events(days_ahead=1)
        assert events == []
        assert len(gcal.LAST_FETCH_ERRORS) == 1
        assert gcal.LAST_FETCH_ERRORS[0]["account"] == "gray.isenberg27@example.com"
        assert "auth" in gcal.LAST_FETCH_ERRORS[0]["error"]
    finally:
        gcal._get_google_accounts = orig_accounts
        gcal._build_service = orig_build
        gcal._ea_managed_source = orig_ea


def test_ea_managed_fetch_failure_lands_in_journal():
    """The EA-Managed hold calendar is a first-class busy source: if it fails to
    load, that must surface too (else the EA could double-book its own holds)."""
    orig_accounts = gcal._get_google_accounts
    orig_build = gcal._build_service
    orig_ea = gcal._ea_managed_source
    gcal._get_google_accounts = lambda: []
    gcal._build_service = lambda email: None  # EA-Managed fetch also fails
    gcal._ea_managed_source = lambda: {"email": "jo.ambrose4@example.com",
                                       "calendar_id": "tam.merriweather48@example.com"}
    try:
        gcal.get_all_events(days_ahead=1)
        accounts = [e["account"] for e in gcal.LAST_FETCH_ERRORS]
        assert "jo.ambrose4@example.com" in accounts or "ea-managed" in accounts
    finally:
        gcal._get_google_accounts = orig_accounts
        gcal._build_service = orig_build
        gcal._ea_managed_source = orig_ea


def _wh_tokens(earliest, latest):
    """A plain 09:00-17:00 wh window on every day of the horizon, so
    compute_free_slots has a preference model and does not report the
    'no wh' pseudo-error."""
    from datetime import timedelta
    instances, d = [], earliest
    while d <= latest:
        instances.append({"token": "wh", "label": "wh Working Hours",
                          "date": d, "start_min": 540, "end_min": 1020,
                          "all_day": False})
        d += timedelta(days=1)
    return {"instances": instances, "has_wh": True}


def test_compute_merged_availability_snapshots_errors():
    """The briefing's availability now comes from the solver's model, so
    the fetch-error channel runs through it too."""
    orig_all = gcal.get_all_events
    orig_tokens = sched_engine._load_token_constraints
    orig_accounts = gcal._get_google_accounts

    def fake_all_events(**kw):
        gcal.LAST_FETCH_ERRORS.clear()
        gcal.LAST_FETCH_ERRORS.append(
            {"account": "gray.isenberg27@example.com", "error": "401 token expired"})
        return []

    gcal.get_all_events = fake_all_events
    gcal._get_google_accounts = lambda: []
    sched_engine._load_token_constraints = _wh_tokens
    try:
        preprocess.compute_merged_availability([])
        errs = preprocess.LAST_CALENDAR_FETCH_ERRORS
        assert len(errs) == 1
        assert errs[0]["account"] == "gray.isenberg27@example.com"
        # Snapshot is a copy, not an alias of the live journal
        gcal.LAST_FETCH_ERRORS.clear()
        assert len(preprocess.LAST_CALENDAR_FETCH_ERRORS) == 1
    finally:
        gcal.get_all_events = orig_all
        gcal._get_google_accounts = orig_accounts
        sched_engine._load_token_constraints = orig_tokens


def test_healthy_fetch_clears_stale_errors():
    orig_all = gcal.get_all_events
    orig_tokens = sched_engine._load_token_constraints
    orig_accounts = gcal._get_google_accounts
    preprocess.LAST_CALENDAR_FETCH_ERRORS = [{"account": "x", "error": "old"}]

    def fake_all_events(**kw):
        gcal.LAST_FETCH_ERRORS.clear()
        return []

    gcal.get_all_events = fake_all_events
    gcal._get_google_accounts = lambda: []
    sched_engine._load_token_constraints = _wh_tokens
    try:
        preprocess.compute_merged_availability([])
        assert preprocess.LAST_CALENDAR_FETCH_ERRORS == []
    finally:
        gcal.get_all_events = orig_all
        gcal._get_google_accounts = orig_accounts
        sched_engine._load_token_constraints = orig_tokens


def test_unreadable_ea_managed_calendar_is_itself_a_fetch_error():
    """No wh events readable means no availability model at all. The
    briefing must publish nothing and SAY so in the field the skills
    already treat as 'availability is not authoritative', rather than
    publish a day of invented free time."""
    orig_all = gcal.get_all_events
    orig_tokens = sched_engine._load_token_constraints
    orig_accounts = gcal._get_google_accounts

    gcal.get_all_events = lambda **kw: (gcal.LAST_FETCH_ERRORS.clear() or [])
    gcal._get_google_accounts = lambda: []
    sched_engine._load_token_constraints = lambda a, b: {"instances": [],
                                                         "has_wh": False}
    try:
        slots = preprocess.compute_merged_availability([])
        assert slots == []
        errs = preprocess.LAST_CALENDAR_FETCH_ERRORS
        assert [e["account"] for e in errs] == ["ea-managed"]
        assert "working-hours" in errs[0]["error"]
    finally:
        gcal.get_all_events = orig_all
        gcal._get_google_accounts = orig_accounts
        sched_engine._load_token_constraints = orig_tokens


def test_the_owners_read_notes_each_calendar_it_could_not_read_for_the_status_light():
    """The read notes each failing account in the owner's record the
    status light shows (calendar_reads.py); a good read clears it, and the
    solver's own "no working hours" line is no calendar that failed."""
    import calendar_reads
    import status_light
    orig_all = gcal.get_all_events
    orig_tokens = sched_engine._load_token_constraints
    orig_accounts = gcal._get_google_accounts
    orig_private = os.environ.get("EA_PRIVATE_DIR")
    private = Path(tempfile.mkdtemp(prefix="ea-test-calreads-"))
    os.environ["EA_PRIVATE_DIR"] = str(private)
    journal: list = []

    def fake_all_events(**kw):
        gcal.LAST_FETCH_ERRORS.clear()
        gcal.LAST_FETCH_ERRORS.extend(journal)
        return []

    def light():
        return status_light.src_calendars(status_light.Ctx(
            now=0, private=private, logs=private, sentinel_dir=private, boundary_file=private / "x",
            ea=private, live=private))

    gcal.get_all_events = fake_all_events
    gcal._get_google_accounts = lambda: []
    sched_engine._load_token_constraints = _wh_tokens
    try:
        preprocess.compute_merged_availability([])
        assert not (private / calendar_reads.FILE_NAME).exists()  # all read, nothing failed: no file
        journal[:] = [{"account": "gray.isenberg27@example.com",
                       "error": "could not build service (auth/token failure)"}]
        preprocess.compute_merged_availability([])
        [c] = light()
        assert c.title == "A calendar cannot be read" and "Google" in c.line
        journal[:] = []
        preprocess.compute_merged_availability([])
        assert light() == []
        sched_engine._load_token_constraints = lambda a, b: {"instances": [], "has_wh": False}
        preprocess.compute_merged_availability([])
        assert [e["account"] for e in preprocess.LAST_CALENDAR_FETCH_ERRORS] == ["ea-managed"]
        # The calendar was read and holds no working hours: its own
        # condition, never "A calendar cannot be read".
        assert [c.id for c in light()] == ["working-hours"]
    finally:
        gcal.get_all_events = orig_all
        gcal._get_google_accounts = orig_accounts
        sched_engine._load_token_constraints = orig_tokens
        if orig_private is None:
            os.environ.pop("EA_PRIVATE_DIR", None)
        else:
            os.environ["EA_PRIVATE_DIR"] = orig_private


def test_the_owners_read_notes_working_hours_only_from_a_calendar_it_read():
    """The record says "no working hours" while the EA-Managed calendar was
    read and holds no wh event; a read of it that failed keeps what the
    record said; an install with no EA-Managed calendar, or a read that
    finds working hours, clears it."""
    import calendar_reads
    orig_all = gcal.get_all_events
    orig_fetch = sched_engine._fetch_ea_managed_events
    orig_accounts = gcal._get_google_accounts
    orig_private = os.environ.get("EA_PRIVATE_DIR")
    private = Path(tempfile.mkdtemp(prefix="ea-test-calwh-"))
    os.environ["EA_PRIVATE_DIR"] = str(private)
    ea = {"events": [], "fails": False}

    def fake_fetch(first, last):
        if ea["events"] is None:
            return None  # no EA-Managed calendar set up
        if ea["fails"]:
            gcal.LAST_FETCH_ERRORS.append({"account": "jo.ambrose4@example.com",
                                           "error": "could not build service (auth/token failure)"})
            return []
        return list(ea["events"])

    def record():
        return calendar_reads.load().get("no_working_hours")

    def no_calendar():
        return calendar_reads.load().get("no_ea_calendar")

    gcal.get_all_events = lambda **kw: (gcal.LAST_FETCH_ERRORS.clear() or [])
    gcal._get_google_accounts = lambda: []
    sched_engine._fetch_ea_managed_events = fake_fetch
    try:
        preprocess.compute_merged_availability([])
        first = record()
        assert first and first["since"] == first["last"]
        ea["fails"] = True
        preprocess.compute_merged_availability([])
        assert record() == first  # nothing known of the hours: kept as it was
        assert "working-hours" in preprocess.LAST_CALENDAR_FETCH_ERRORS[-1]["error"]
        assert no_calendar() is None  # the calendar exists, its read failed
        ea["fails"] = False
        ea["events"] = None
        preprocess.compute_merged_availability([])
        assert record() is None
        noted = no_calendar()  # no EA-Managed calendar set up: noted for the light
        assert noted and noted["since"] == noted["last"]
        preprocess.compute_merged_availability([])
        assert no_calendar()["since"] == noted["since"]
        ea["events"] = []
        preprocess.compute_merged_availability([])
        assert no_calendar() is None  # set up: dropped
        ea["events"] = []
        preprocess.compute_merged_availability([])
        assert record()
        from datetime import datetime, timedelta, timezone
        day = datetime.now(timezone.utc) + timedelta(days=1)
        ea["events"] = [{"subject": "wh Working Hours",
                         "start": {"dateTime": day.replace(hour=15, minute=0).isoformat()},
                         "end": {"dateTime": day.replace(hour=23, minute=0).isoformat()}}]
        preprocess.compute_merged_availability([])
        assert record() is None
    finally:
        gcal.get_all_events = orig_all
        gcal._get_google_accounts = orig_accounts
        sched_engine._fetch_ea_managed_events = orig_fetch
        if orig_private is None:
            os.environ.pop("EA_PRIVATE_DIR", None)
        else:
            os.environ["EA_PRIVATE_DIR"] = orig_private


def test_the_token_loader_says_what_its_working_hours_rest_on():
    """read: True when the EA-Managed calendar was read, False when its read
    left a line in the fetch journal, None when there is no such calendar."""
    from datetime import date
    orig_ea = gcal._ea_managed_source
    orig_build = gcal._build_service
    orig_canned = sched_engine._canned
    sched_engine._canned = lambda: None
    day = date(2030, 3, 4)
    try:
        gcal.LAST_FETCH_ERRORS.clear()
        gcal._ea_managed_source = lambda: None
        assert sched_engine._load_token_constraints(day, day)["read"] is None
        gcal._ea_managed_source = lambda: {"email": "jo.ambrose4@example.com",
                                           "calendar_id": "ea-managed-id@example.com"}
        gcal._build_service = lambda email: None
        got = sched_engine._load_token_constraints(day, day)
        assert (got["read"], got["has_wh"]) == (False, False)
    finally:
        gcal._ea_managed_source = orig_ea
        gcal._build_service = orig_build
        sched_engine._canned = orig_canned
        gcal.LAST_FETCH_ERRORS.clear()


def _raising_service(exc):
    class _Req:
        def execute(self):
            raise exc

    class _Events:
        def list(self, **kw):
            return _Req()

    class _Svc:
        def events(self):
            return _Events()

    return _Svc()


def test_a_network_error_reading_a_google_calendar_marks_it_unread():
    """A failure below HTTP leaves one journal line and the run goes on."""
    orig_accounts = gcal._get_google_accounts
    orig_build = gcal._build_service
    orig_ea = gcal._ea_managed_source
    gcal._get_google_accounts = lambda: [{"email": "pat@example.com"}]
    gcal._build_service = lambda email: _raising_service(TimeoutError("timed out"))
    gcal._ea_managed_source = lambda: None
    try:
        assert gcal.get_all_events(days_ahead=1) == []
        assert gcal.LAST_FETCH_ERRORS == [
            {"account": "pat@example.com", "error": "TimeoutError: timed out"}]
    finally:
        gcal._get_google_accounts = orig_accounts
        gcal._build_service = orig_build
        gcal._ea_managed_source = orig_ea
        gcal.LAST_FETCH_ERRORS.clear()


def test_a_network_error_reading_the_ea_managed_calendar_says_it_was_not_read():
    from datetime import date
    orig_ea = gcal._ea_managed_source
    orig_build = gcal._build_service
    orig_canned = sched_engine._canned
    sched_engine._canned = lambda: None
    day = date(2030, 3, 4)
    try:
        gcal.LAST_FETCH_ERRORS.clear()
        gcal._ea_managed_source = lambda: {"email": "jo@example.com",
                                           "calendar_id": "ea-id@example.com"}
        gcal._build_service = lambda email: _raising_service(OSError("connection reset"))
        got = sched_engine._load_token_constraints(day, day)
        assert (got["read"], got["has_wh"]) == (False, False)
    finally:
        gcal._ea_managed_source = orig_ea
        gcal._build_service = orig_build
        sched_engine._canned = orig_canned
        gcal.LAST_FETCH_ERRORS.clear()


def test_a_network_error_reaches_the_status_light_record():
    import calendar_reads
    import status_light
    orig_accounts = gcal._get_google_accounts
    orig_build = gcal._build_service
    orig_ea = gcal._ea_managed_source
    orig_tokens = sched_engine._load_token_constraints
    orig_private = os.environ.get("EA_PRIVATE_DIR")
    private = Path(tempfile.mkdtemp(prefix="ea-test-calreads-"))
    os.environ["EA_PRIVATE_DIR"] = str(private)
    gcal._get_google_accounts = lambda: [{"email": "pat@example.com"}]
    gcal._build_service = lambda email: _raising_service(TimeoutError("timed out"))
    gcal._ea_managed_source = lambda: None
    sched_engine._load_token_constraints = _wh_tokens
    try:
        preprocess.compute_merged_availability([])
        [c] = status_light.src_calendars(status_light.Ctx(
            now=0, private=private, logs=private, sentinel_dir=private,
            boundary_file=private / "x", ea=private, live=private))
        assert c.title == "A calendar cannot be read"
    finally:
        gcal._get_google_accounts = orig_accounts
        gcal._build_service = orig_build
        gcal._ea_managed_source = orig_ea
        sched_engine._load_token_constraints = orig_tokens
        gcal.LAST_FETCH_ERRORS.clear()
        if orig_private is None:
            os.environ.pop("EA_PRIVATE_DIR", None)
        else:
            os.environ["EA_PRIVATE_DIR"] = orig_private


def test_a_background_sign_in_failure_prints_no_address():
    """Every non-interactive failure path names no address on stderr; the
    interactive sign-in keeps it."""
    addr = "pat@example.com"
    orig = {k: getattr(gcal, k) for k in ("_load_token", "_save_token", "_build_service",
                                          "_token_path", "_checked_token_io")}

    class _Creds:
        valid = False
        expired = True
        refresh_token = "r"

        def refresh(self, request):
            raise RuntimeError(f"refresh failed for {addr}")

    import contextlib
    import io
    buf = io.StringIO()
    tokfile = Path(tempfile.mkdtemp(prefix="ea-test-tok-")) / "token.json"
    gcal._token_path = lambda email: tokfile
    gcal._checked_token_io = lambda: False
    try:
      with contextlib.redirect_stderr(buf):
        # no token file
        tokfile.unlink(missing_ok=True)
        assert gcal.authenticate_account(addr, interactive=False) is None
        # a token the owner checks refuse
        tokfile.write_text("{}")
        def refused(path):
            raise gcal._owner_trust.OwnerTrustError(f"{addr} {path}")
        gcal._load_token = refused
        assert gcal.authenticate_account(addr, interactive=False) is None
        # a refresh that fails
        gcal._load_token = lambda path: _Creds()
        assert gcal.authenticate_account(addr, interactive=False) is None
        # a refreshed token that cannot be saved
        class _Good(_Creds):
            def refresh(self, request):
                self.valid = True
        gcal._load_token = lambda path: _Good()
        def cannot_save(path, creds):
            raise OSError(f"{addr} {path}")
        gcal._save_token = cannot_save
        assert gcal.authenticate_account(addr, interactive=False) is not None
        # no service, then an API error
        gcal._build_service = lambda email: None
        assert gcal.get_events(addr, days_ahead=1) == []
        gcal._build_service = lambda email: _raising_service(
            gcal.HttpError(type("R", (), {"status": 500, "reason": "boom"})(),
                           f"calendarId={addr}".encode()))
        assert gcal.get_events(addr, days_ahead=1) == []
      err = buf.getvalue()
      assert err.strip() and "@" not in err, err
      # the sign-in a person runs keeps the address
      assert gcal._who(addr, True) == addr
      assert gcal._who(addr, False) == "a Google account"
    finally:
        for k, v in orig.items():
            setattr(gcal, k, v)
        gcal.LAST_FETCH_ERRORS.clear()


def test_an_error_outside_the_ea_managed_read_journals_no_address_or_url():
    def boom(*a, **kw):
        raise RuntimeError("x@example.com at https://example.com/cal?id=y@example.com " + "z" * 300)
    saved = (gcal._get_google_accounts, gcal.ea_managed_target, gcal.get_events)
    gcal._get_google_accounts = lambda: []
    gcal.ea_managed_target = lambda: {"email": "a@example.com", "calendar_id": "b@example.com"}
    gcal.get_events = boom
    try:
        gcal.get_all_events(days_ahead=1)
        errs = [e for e in gcal.LAST_FETCH_ERRORS if e["account"] == "ea-managed"]
    finally:
        gcal._get_google_accounts, gcal.ea_managed_target, gcal.get_events = saved
    assert errs and errs[0]["error"].startswith("RuntimeError")
    assert "@" not in errs[0]["error"] and "example.com" not in errs[0]["error"]
    assert len(errs[0]["error"]) <= 120


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  ❌ {t.__name__}: {e}")
            traceback.print_exc()
            failed += 1
    print(f"\n  {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
