"""One reader decides which addresses are the user's own
(institution.owner_addresses), and every lane that asks takes its answer:
the closure scrubber, the admissions filter, calendar people, graph_actions,
the mail tagger, the mail records, the tuning set, the keep rules and the
scheduling acceptance pass. A calendar account is read for its calendar
and counts as the user in no lane: the list holds shared and family
calendars too."""
from __future__ import annotations

import io
import json
import sys
import types
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))

import admissions_filter  # noqa: E402
import calendar_people  # noqa: E402
import closure_scrubber  # noqa: E402
import graph_actions  # noqa: E402
import institution  # noqa: E402
import mail_privacy  # noqa: E402
import mail_tagger  # noqa: E402
import mail_tuning  # noqa: E402
import privacy_rules  # noqa: E402
import sched_acceptance  # noqa: E402

WORK = "Pat.Quill@Hollowmere.example.edu"
EVERY_KEY = {
    "email": WORK,
    "secondary_email": "pq@cs.hollowmere.example.edu",
    "work_email": "p.quill@lab.example.org",
    "personal_email": " pat@quill.example.net ",
    "gmail": "pat.quill@gmail.example.com",
    "alt_emails": ["Quill.P@hollowmere.example.edu", "not an address", 7],
    "aliases": ["pquill@hollowmere.example.edu"],
    "gmail_accounts": ["pat.home@gmail.example.com", ""],
}
EXPECTED = {"pat.quill@hollowmere.example.edu", "pq@cs.hollowmere.example.edu",
            "p.quill@lab.example.org", "pat@quill.example.net", "pat.quill@gmail.example.com",
            "quill.p@hollowmere.example.edu", "pquill@hollowmere.example.edu",
            "pat.home@gmail.example.com"}

READERS = {
    "admissions_filter": admissions_filter._user_addresses,
    "closure_scrubber": closure_scrubber._user_addresses,
    "graph_actions": graph_actions._user_addresses,
    "mail_tagger": mail_tagger._user_addresses,
    "mail_privacy": mail_privacy._user_addresses,
    "mail_tuning": mail_tuning._user_addresses,
    "privacy_rules": privacy_rules._user_addresses,
}


@pytest.fixture
def profile(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("EA_DIR", str(tmp_path))

    def write(data):
        (tmp_path / "config" / "user-profile.json").write_text(json.dumps(data))
    return write


def _calendar_people_me(monkeypatch) -> set[str]:
    """The addresses calendar people drops from an Outlook event as the
    owner's own: an event lists every made-up address of the profile and
    one colleague, and what is left besides the colleague is not the
    owner's."""
    import graph_client
    everyone = sorted(EXPECTED) + ["colleague@hollowmere.example.edu"]
    event = {"id": "ev-1", "subject": "Review", "isOrganizer": True,
             "start": {"dateTime": "2030-03-04T16:00:00"},
             "end": {"dateTime": "2030-03-04T17:00:00"},
             "attendees": [{"type": "required", "emailAddress": {"address": a}} for a in everyone]}
    monkeypatch.setattr(graph_client, "graph_get_all", lambda path, params=None: [event])
    monkeypatch.setattr(calendar_people.LiveCalendars, "accounts", lambda self: [])
    start = datetime(2030, 3, 1, tzinfo=timezone.utc)
    events, read, unread, errors = calendar_people.LiveCalendars().read(start, start + timedelta(days=7))
    assert read == ["outlook"] and unread == [] and errors == {}
    (ev,) = events
    return set(everyone) - set(ev["others"])


def _acceptance_addrs(base: Path) -> set[str]:
    return sched_acceptance.context(
        base, reader=lambda p: p.read_text() if p.exists() else None)["addrs"]


def test_every_lane_sees_every_address_key(profile, monkeypatch, tmp_path):
    profile(EVERY_KEY)
    assert institution.owner_addresses() == EXPECTED
    for name, reader in READERS.items():
        assert reader() == EXPECTED, name
    assert _calendar_people_me(monkeypatch) == EXPECTED
    assert _acceptance_addrs(tmp_path) == EXPECTED


def test_a_profile_with_only_its_address_gives_what_each_lane_gave_before(profile, monkeypatch,
                                                                         tmp_path):
    """Before, each lane read its own keys; every one of them read `email`,
    lowercased. A profile with nothing else gives each lane that one
    address, as it did."""
    profile({"name": "Pat Quill", "email": WORK, "institution": {"name": "Hollowmere"}})
    for name, reader in READERS.items():
        assert reader() == {WORK.lower()}, name
    assert _calendar_people_me(monkeypatch) == {WORK.lower()}
    assert _acceptance_addrs(tmp_path) == {WORK.lower()}


def test_no_profile_or_a_broken_one_names_no_address(profile, tmp_path):
    assert institution.owner_addresses() == set()
    (tmp_path / "config" / "user-profile.json").write_text("{not json")
    assert institution.owner_addresses() == set()
    profile(["a list", "not a profile"])
    assert institution.owner_addresses() == set()
    for name, reader in READERS.items():
        assert reader() == set(), name


def test_the_calendar_view_counts_people_outside_the_users_own_domain(profile, monkeypatch):
    """The user's other accounts are the user, never a person on the event;
    "outside" is still measured against the domain of `email`."""
    profile({"email": WORK, "gmail_accounts": ["pat.home@gmail.example.com"]})
    event = {"id": "ev-2", "subject": "Lab sync", "start": {"dateTime": "2030-03-04T16:00:00"},
             "end": {"dateTime": "2030-03-04T17:00:00"},
             "organizer": {"emailAddress": {"address": WORK.lower(), "name": "Pat Quill"}},
             "attendees": [{"type": "required", "emailAddress": {"address": a}}
                           for a in ("pat.home@gmail.example.com",
                                     "colleague@hollowmere.example.edu")]}
    monkeypatch.setattr(graph_actions, "graph", types.SimpleNamespace(
        get_calendar_view=lambda *a, **k: [event], is_ea_hold=lambda e: (False, "")))
    buf = io.StringIO()
    with redirect_stdout(buf):
        graph_actions.cmd_calendar_view(types.SimpleNamespace(start=None, end=None, days=7))
    (got,) = json.loads(buf.getvalue())["events"]
    assert got["others"] == 1 and got["others_external"] == 0


def test_only_institution_reads_the_address_keys():
    """No module reads the user's other addresses from the profile on its
    own again: the keys only one lane read before live in one place."""
    only = ("secondary_email", "work_email", "personal_email", "alt_emails")
    hits = []
    for path in sorted((REPO / "preprocessor").rglob("*.py")):
        if path.name == "institution.py":
            continue
        text = path.read_text()
        hits += [f"{path.relative_to(REPO)}: {k}" for k in only if f'"{k}"' in text]
    assert hits == []


SHARED = "family.calendar@gmail.example.com"


def test_a_shared_calendar_counts_as_the_user_in_no_lane(profile, monkeypatch, tmp_path):
    """The acceptance pass added every calendar account to the user's own
    addresses, and no other lane did; a shared or family calendar's
    address then counted as the user there alone. Now no lane counts it."""
    profile(dict(EVERY_KEY, calendar_accounts=[SHARED, "pat.home@gmail.example.com"]))
    assert institution.owner_addresses() == EXPECTED
    for name, reader in READERS.items():
        assert SHARED not in reader(), name
    assert SHARED not in _calendar_people_me(monkeypatch) | _acceptance_addrs(tmp_path)
    assert _acceptance_addrs(tmp_path) == EXPECTED


def test_an_offer_to_a_shared_calendars_address_invites_whoever_accepts_from_it(profile, tmp_path):
    """The person at a family account is someone to invite: their yes to
    the user's offer stages an invite to them. While the pass counted the
    address as the user, it found no one left to invite."""
    import sched_thread_state as st
    from zoneinfo import ZoneInfo
    profile({"email": WORK, "calendar_accounts": [SHARED]})
    tz = ZoneInfo("America/Denver")
    sent = {"id": "m-offer", "conversationId": "conv-1", "sentDateTime": "2030-03-01T16:00:00Z",
            "subject": "Dinner", "from": {"emailAddress": {"address": WORK.lower()}},
            "toRecipients": [{"emailAddress": {"address": SHARED}}], "ccRecipients": [],
            "body": {"contentType": "text",
                     "content": "Could we meet for 30 minutes on Monday, March 4, 2030, 9:00 to 9:30 am?"}}
    offer = st.offers_from_sent([sent], today=datetime(2030, 3, 1).date(), tz=tz)["conv-1"]
    reply = {"from": SHARED, "from_name": "Robin", "to": [WORK.lower()], "cc": [], "subject": "Re: Dinner",
             "text": "Monday, March 4, 9:00 to 9:30 am works for me."}
    kind, picks, _ = st.classify_reply(reply["text"], offer["times"], today=datetime(2030, 3, 1).date(), tz=tz)
    assert kind == "accepted"
    ctx = dict(sched_acceptance.context(tmp_path, reader=lambda p: p.read_text() if p.exists() else None),
               tz="America/Denver")
    plan = sched_acceptance.build_event(picks[0], offer=offer, reply=reply, ctx=ctx, conversation_id="conv-1",
                                        now=datetime(2030, 3, 1, 18, 0, tzinfo=timezone.utc))
    assert plan["why"] == "" and plan["event"]["attendees"] == SHARED


def test_setup_writes_the_other_addresses_where_every_lane_reads_them(tmp_path, monkeypatch):
    """Setup's calendar list is read for calendars only; the user's own
    accounts count as the user through the other addresses, which setup
    writes to `alt_emails`. An install that names none gets no new key."""
    import builtins
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import user_init

    def run(answers):
        path = tmp_path / "answers.json"
        path.write_text(json.dumps(answers))
        monkeypatch.setattr(builtins, "input", lambda p="": (_ for _ in ()).throw(AssertionError(p)))
        monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
        monkeypatch.setattr(user_init, "detect_system_timezone", lambda: "America/Denver")
        monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(tmp_path / "ea"),
                                          "--answers", str(path), "--phase", "identity"])
        user_init.main()
        return json.loads((tmp_path / "ea" / "config" / "user-profile.json").read_text())

    base = {k: v for k, v in json.loads((REPO / "tests" / "install" / "answers-reviewer.json").read_text()).items()
            if not k.startswith("_")}
    got = run(dict(base, **{"calendar-accounts": ["pat.home@gmail.example.com", SHARED]}))
    assert "alt_emails" not in got
    got = run(dict(base, **{"calendar-accounts": ["pat.home@gmail.example.com", SHARED],
                            "other-addresses": ["pat.home@gmail.example.com"]}))
    assert got["alt_emails"] == ["pat.home@gmail.example.com"]
    assert got["calendar_accounts"] == ["pat.home@gmail.example.com", SHARED]
    assert institution.owner_addresses(got) == {"pat.example@example.edu", "pat.home@gmail.example.com"}
    got = run(base)  # a later run keeps them: the profile's list is the default
    assert got["alt_emails"] == ["pat.home@gmail.example.com"]
