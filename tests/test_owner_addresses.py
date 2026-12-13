"""One reader decides which addresses are the user's own
(institution.owner_addresses), and every lane that asks takes its answer:
the closure scrubber, the admissions filter, calendar people, graph_actions,
the mail tagger, the mail records, the tuning set, the keep rules and the
scheduling acceptance pass."""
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
    events, read, unread = calendar_people.LiveCalendars().read(start, start + timedelta(days=7))
    assert read == ["outlook"] and unread == []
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
    # The acceptance pass also counts the accounts his calendars are read
    # from as him, as it did.
    profile(dict(EVERY_KEY, calendar_accounts=["Pat.Cal@calendar.example.com"]))
    assert _acceptance_addrs(tmp_path) == EXPECTED | {"pat.cal@calendar.example.com"}
    assert institution.owner_addresses() == EXPECTED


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
