"""scripts/dev/mac_accounts_probe.py: the read-only probe of a Mac's own
mail and calendar accounts (issue #520).

It cannot run here: it asks Mail and EventKit on a Mac. These tests pin
what can be checked on Linux:

  * the driver, with run_tool (its one door to macOS) replaced: the report's
    lines, each failure printed as a finding in macOS's words, and the
    masking of anything personal in an error text;
  * the two JXA scripts run under node against a made-up Mac
    (tests/mac_accounts_probe_fake.js), end to end through the driver:
    what they report, that nothing personal from the made-up mail and
    calendars reaches the report (and only cut samples with
    --show-samples), and that they only read the objects they touch;
  * the scripts' source, statically: no command that changes Mail or a
    calendar, no assignment to any property, only the Objective-C names
    they need, valid JavaScript;
  * the masking, value by value, and the shell entry
    (scripts/dev/mac_accounts_probe) with a stand-in uname and Python.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "scripts" / "dev" / "mac_accounts_probe.py"
JXA = ROOT / "scripts" / "dev" / "mac_accounts_probe_jxa"
ENTRY = ROOT / "scripts" / "dev" / "mac_accounts_probe"
FAKE = ROOT / "tests" / "mac_accounts_probe_fake.js"
# A run started in Terminal on the Mac, with its owner at the screen.
TERMINAL = {"ssh": False, "bundle": "com.apple.Terminal", "app": "Terminal", "multiplexer": False,
            "console": "this user"}
SSH = {"ssh": True, "bundle": "", "app": "", "multiplexer": False, "console": "nobody"}
NODE = shutil.which("node")

_spec = importlib.util.spec_from_file_location("mac_accounts_probe", DRIVER)
probe = importlib.util.module_from_spec(_spec)
sys.modules["mac_accounts_probe"] = probe
_spec.loader.exec_module(probe)

needs_node = pytest.mark.skipif(not NODE, reason="node is not installed")

# Made-up personal content: none of it may reach the report.
CANARIES = ("Jordan", "jordan.example", "example.edu", "Riverside", "4417", "Alpha Secret",
            "casey", "example.org", "Quarterly", "office365", "gmail.com", "Hiking club",
            "Room 12", "teams.microsoft.com/l/")


def _message(i: int, list_mail: bool = False) -> dict:
    day = 28 - (i * 7) % 12          # dates out of Mail's order on purpose
    headers = (f"Message-ID: <m{i}@example.edu>\nReferences: <root{i}@example.edu>\n"
               f"In-Reply-To: <root{i}@example.edu>\nThread-Index: AQHZ{i}")
    if list_mail:
        headers += "\nList-Id: <riverside-news.example.org>"
    return {"id": f"m{i}@example.edu", "subject": f"Quarterly budget for Riverside {i}",
            "from": "Jordan Example <jordan.example@example.edu>",
            "to": ["casey.sample@example.org"], "cc": ["pat@example.org"] if i % 3 == 0 else [],
            "read": i % 2 == 0, "flagged": i == 1, "attachments": 1 if i == 2 else 0,
            "body": f"The secret code is 4417-{i}.", "headers": headers,
            "received": f"2026-11-{day:02d}T10:37:00Z", "mailId": 100 + i}


# The fake's clock: an hour before the first event, so that event falls in
# "today" in every time zone and the others two and three days on.
NOW = "2099-01-01T12:00:00Z"


def _event(title: str, day: int, **kw) -> dict:
    ev = {"title": title, "start": f"2099-01-{day:02d}T13:25:00Z", "eventId": f"ev-{day}",
          "externalId": f"AAMkRiverside{day}", "availability": 0}
    ev.update(kw)
    return ev


def _mac(tmp_path, **mail_over) -> Path:
    """A made-up Mac: an Exchange, a Google and an iCloud account in Mail,
    and calendars of four kinds with a few events."""
    state = {
        "now": NOW,
        "mail": {"running": True, "accounts": [
            {"type": "ews", "server": "outlook.office365.com", "name": "Jordan Work",
             "addresses": ["jordan.example@example.edu"],
             "mailboxes": ["Inbox", "Sent Items", "Archive", "Drafts", "Deleted Items",
                           "Projects", "Projects/Alpha Secret"],
             "inbox": "Inbox", "messages": [_message(i, list_mail=i == 4) for i in range(12)]},
            {"type": "imap", "server": "imap.gmail.com", "name": "Jordan Gmail",
             "mailboxes": ["INBOX", "[Gmail]", "[Gmail]/Sent Mail", "[Gmail]/All Mail",
                           "Hiking club"],
             "inbox": "INBOX", "messages": [_message(i) for i in range(3)]},
            {"type": "iCloud", "server": "p01-imap.mail.me.com", "name": "Jordan iCloud",
             "mailboxes": ["INBOX", "Sent Messages"], "inbox": "INBOX", "messages": []},
        ]},
        "calendar": {"status": 0, "grant": True, "full": True,
                     "calendars": [
                         {"sourceType": 1, "sourceTitle": "jordan.example@example.edu",
                          "title": "Calendar"},
                         {"sourceType": 2, "sourceTitle": "Google", "title": "Hiking club"},
                         {"sourceType": 2, "sourceTitle": "iCloud", "title": "Home"},
                         {"sourceType": 4, "sourceTitle": "Subscribed", "title": "Holidays",
                          "write": False, "type": 3}],
                     "events": []},
    }
    state["mail"].update(mail_over)
    return _write(tmp_path, state)


def _write(tmp_path, state) -> Path:
    path = tmp_path / "mac.json"
    path.write_text(json.dumps(state))
    return path


def _with_events(path: Path, events: list, **cal) -> Path:
    state = json.loads(path.read_text())
    state["calendar"]["events"] = events
    state["calendar"].update(cal)
    path.write_text(json.dumps(state))
    return path


SDEF = """<?xml version="1.0" encoding="UTF-8"?>
<dictionary title="Mail Terminology">
 <suite name="Standard Suite" code="core">
  <command name="close" code="coreclos"/><command name="count" code="corecnte"/>
  <command name="delete" code="coredelo"/><command name="make" code="corecrel"/>
  <command name="save" code="coresave"/><command name="move" code="coremove"/>
 </suite>
 <suite name="Mail" code="emal">
  <command name="send" code="emalsend"/><command name="reply" code="emalrply"/>
  <command name="forward" code="emalfwd "/><command name="extract name from" code="emalenme"/>
  <class name="message" code="mssg">
   <property name="message id" code="meid"/><property name="all headers" code="allh"/>
   <property name="read status" code="isrd"/><property name="content" code="ctnt"/>
  </class>
  <class name="outgoing message" code="bcke"><property name="subject" code="subj"/></class>
 </suite>
</dictionary>
"""
SW_VERS = "ProductName:\tmacOS\nProductVersion:\t15.1\nBuildVersion:\t24B83\n"


def _fake_runner(state_path: Path, calls: list, sdef: str = SDEF, osascript=None):
    """run_tool for the made-up Mac: osascript runs the real script under
    node against state_path; sdef and sw_vers answer from text."""
    def run(name, args, timeout):
        calls.append((name, [str(a) for a in args]))
        if name == "sw_vers":
            return probe.Ran(0, SW_VERS, "", 0.01)
        if name == "sdef":
            return probe.Ran(0, sdef, "", 0.2)
        if name == "open":
            state = json.loads(state_path.read_text())
            state["mail"]["running"] = True
            state_path.write_text(json.dumps(state))
            return probe.Ran(0, "", "", 0.3)
        assert name == "osascript" and args[:2] == ["-l", "JavaScript"], args
        if osascript is not None:
            return osascript(args)
        r = subprocess.run([NODE, str(FAKE), str(args[2]), args[3], str(state_path)],
                           capture_output=True, text=True, timeout=60)
        return probe.Ran(r.returncode, r.stdout, r.stderr, 0.1)
    return run


def _report(tmp_path, state_path=None, samples=False, **kw):
    calls = []
    state_path = state_path or _with_events(_mac(tmp_path), _events())
    build = {k: kw.pop(k) for k in ("show", "account", "bodies", "ask", "session", "may_open_mail")
             if k in kw}
    build.setdefault("session", TERMINAL)
    text = probe.build_report(run=_fake_runner(state_path, calls, **kw), samples=samples,
                              today="2099-01-01", **build)
    return text, calls, json.loads(state_path.read_text())


def _events() -> list:
    return [
        _event("Budget review with Riverside", 1, organizer="Jordan Example",
               attendees=[{"address": "jordan.example@example.edu", "name": "Jordan Example",
                           "status": 2, "me": True},
                          {"address": "casey@example.org", "name": "Casey", "status": 4}],
               notes="Join https://teams.microsoft.com/l/meetup-join/4417", location="Room 12"),
        _event("Hiking club", 3, allDay=True, availability=1, recurring=True),
        _event("Dentist", 4, url="https://zoom.us/j/4417", availability=-1),
    ]


# ── the report, end to end on the made-up Mac ─────────────────────────

@needs_node
def test_the_report_answers_each_question_on_a_made_up_mac(tmp_path):
    text, calls, state = _report(tmp_path)
    assert "[S1] macOS 15.1 (24B83)" in text
    # Calendars: the request, before and after, and every field question.
    assert "[C1] permission before: not determined (authorizationStatusForEntityType: 0" in text
    assert "[C2] request: requestFullAccessToEventsWithCompletion:, answered granted" in text
    assert "[C3] permission after: full access" in text
    assert re.search(r"\[C4\] calendars: 4; by source: .*Exchange 1.*", text)
    for kind in ("CalDAV (Google) 1", "CalDAV (iCloud) 1", "subscribed 1"):
        assert kind in text, kind
    assert "read-only 1, subscriptions 1" in text
    assert re.search(r"\[C5\] one day: 1 event in", text)
    assert re.search(r"\[C6\] 30 days: 3 events in", text)
    assert "[C7] attendees, over 3 events of the 30 days: partly (1 of 3); 2 attendee rows, " \
           "response status: accepted 1, tentative 1; rows marked as you: 1" in text
    assert "[C8] organizer: partly (1 of 3)" in text
    assert "in the URL field Zoom 1" in text and "in the notes Teams 1" in text
    assert "[C10] free/busy of the event (availability): partly (2 of 3); busy 1, free 1, not supported 1" in text
    assert "[C11] recurrence: partly (1 of 3)" in text
    assert "external id (calendarItemExternalIdentifier) yes (3 of 3)" in text
    assert "all-day partly (1 of 3)" in text
    assert "[C14] another person's free/busy: not available through EventKit" in text
    # Mail: permission, accounts by kind, per account the inbox and its fields.
    assert "[M1] Mail running: yes" in text
    assert "[M2] Automation permission for Mail, before (asked without a prompt): not asked yet (-1744)" in text
    assert "[M3] first Apple event to Mail: allowed" in text
    assert "[M4] Automation permission for Mail, after: allowed (0)" in text
    assert re.search(r"\[M5\] accounts: 3 \(Exchange 1, Google 1, iCloud 1\); Mail's account types: "
                     r"(ews 1|iCloud 1|imap 1)", text)
    assert "account 1 (Exchange; x@edu)" in text and "account 2 (Google; no address)" in text
    assert "[M6 a1] mailboxes: 7" in text
    assert 'inbox ("INBOX"), sent ("Sent Items"), drafts ("Drafts"), archive ("Archive"), ' \
           'trash ("Deleted Items"); not found: none' in text
    assert 'sent ("Sent Mail"), drafts' not in text   # Gmail's account has no Drafts here
    assert 'inbox ("INBOX"), sent ("Sent Mail"), archive ("All Mail"); not found: drafts, trash' in text
    assert "[M7 a1] inbox readable: yes, 12 messages; every date received in" in text
    assert "newest first in Mail's order: no" in text
    m8 = next(ln for ln in text.splitlines() if "[M8 a1]" in ln)
    assert "the 10 newest (picked by date received)" in m8
    for part in ("message id header yes (10 of 10) (without angle brackets)", "sender yes (10 of 10)",
                 "to yes (10 of 10)", "read flag readable yes (10 of 10)",
                 "flag readable yes (10 of 10)", "body and raw source not read (--read-bodies reads them)"):
        assert part in m8, part
    assert "cc partly" in m8 and "has attachments partly (1 of 10)" in m8
    m9 = next(ln for ln in text.splitlines() if "[M9 a1]" in ln)
    assert "none exposed (asked for: conversationId, conversation, threadId, thread)" in m9
    assert "raw source readable not read" in m9
    assert "list-id 1 of 10" in m9 and "thread-index 10 of 10" in m9
    assert "[M10 a1] look up again by message id (a whose clause on the inbox): found" in text
    assert "[M7 a3] inbox readable: yes, 0 messages" in text
    assert "[M7 a2] inbox readable: yes, 3 messages" in text
    assert "[M8 a3] no message to read in the inbox" in text and "[M10 a3]" not in text
    assert "[M12] Mail's dictionary, its commands (none run; * changes something): " \
           "Standard Suite: close*, count, delete*, make*, move*, save*; " \
           "Mail: extract name from, forward*, reply*, send*" in text
    assert "[M13] properties of a message in the dictionary: all headers, content, message id, read status" in text
    assert "[M13] properties of an outgoing message in the dictionary: subject" in text
    assert "[M14] draft creation: not tested" in text
    # Each script ran for its own steps, by its fixed path, and nothing else ran.
    assert [c[0] for c in calls] == ["sw_vers", "osascript", "osascript", "osascript", "osascript", "sdef"]
    steps = [(Path(a[2]).name, json.loads(a[3])["step"]) for n, a in calls if n == "osascript"]
    assert steps == [("calendar.js", "request"), ("calendar.js", "read"),
                     ("mail.js", "status"), ("mail.js", "read")]


@needs_node
def test_nothing_personal_reaches_the_report(tmp_path):
    text, _calls, _state = _report(tmp_path)
    for canary in CANARIES:
        assert canary.lower() not in text.lower(), canary
    text = "\n".join(text.splitlines()[2:])        # the second line names the form itself
    kinds = set(re.findall(r"x@([A-Za-z<>?]+)", text))
    assert kinds and kinds <= {"edu", "org", "webmail", "com", "net", "gov", "other", "none"}, kinds
    assert "@" not in re.sub(r"x@(edu|org|webmail|com|net|gov|other|none)\b", "", text)


@needs_node
def test_samples_are_cut_to_three_characters(tmp_path):
    text, _calls, _state = _report(tmp_path, samples=True)
    m11 = next(ln for ln in text.splitlines() if "[M11 a1]" in ln)
    assert m11.count('"Qua" from x@edu') == 3, m11
    c16 = next(ln for ln in text.splitlines() if ln.startswith("[C16]"))
    assert c16 == '[C16] samples (titles cut to 3 characters): "Bud" all-day no, 2 attendees; ' \
                  '"Hik" all-day yes, 0 attendees; "Den" all-day no, 0 attendees'
    lines = text.splitlines()
    assert lines.index(c16) == next(i for i, ln in enumerate(lines) if ln.startswith("[C15]")) + 1
    assert "Samples on" in text.splitlines()[1]
    for canary in CANARIES:
        assert canary.lower() not in text.lower(), canary


@needs_node
def test_the_scripts_only_read_what_they_touch(tmp_path):
    """Every property the scripts touched on a Mail or EventKit object is a
    read from this list; no property was set."""
    _text, _calls, state = _report(tmp_path, samples=True)
    touched = {t for t in state["touched"] if not t.split(".", 1)[1].startswith("__")}
    assert not [t for t in touched if t.startswith("SET ")]
    reads = {
        "Mail": {"running", "accounts", "version"},
        "account": {"accountType", "serverName", "enabled", "mailboxes", "emailAddresses"},
        "mailbox": {"name", "mailboxes", "messages"},
        "message": {"messageId", "dateReceived", "dateSent", "sender", "subject", "toRecipients",
                    "ccRecipients", "readStatus", "flaggedStatus", "mailAttachments", "content",
                    "allHeaders", "mailbox", "messageSize", "id",
                    "conversationId", "conversation", "threadId", "thread"},
        "store": {"respondsToSelector", "requestFullAccessToEventsWithCompletion",
                  "calendarsForEntityType", "predicateForEventsWithStartDateEndDateCalendars",
                  "eventsMatchingPredicate"},
        "calendar": {"source", "allowsContentModifications", "type", "calendarIdentifier"},
        "source": {"sourceType", "title"},
        "event": {"attendees", "organizer", "URL", "availability", "hasRecurrenceRules",
                  "calendarItemExternalIdentifier", "eventIdentifier", "allDay", "isAllDay",
                  "timeZone", "status", "detached", "isDetached", "notes", "location", "title",
                  "startDate", "endDate", "calendar"},
        "participant": {"participantStatus", "currentUser", "isCurrentUser"},
    }
    allowed = {f"{k}.{p}" for k, props in reads.items() for p in props}
    assert touched <= allowed, sorted(touched - allowed)
    # The account's name, a message's text and its raw source are not read
    # unless asked for.
    assert not touched & {"account.name", "message.content", "message.source"}


@needs_node
def test_a_refused_mail_permission_is_a_finding_in_macos_words(tmp_path):
    text, _calls, _state = _report(tmp_path, state_path=_mac(tmp_path, automation="refuse"))
    assert "[M3] first Apple event to Mail: refused or failed, in" in text
    assert "error -1743: Error: Not authorized to send Apple events to Mail." in text
    assert "[M4] Automation permission for Mail, after: refused (-1743)" in text
    assert "[M5]" not in text


@needs_node
def test_mail_not_running_is_said_and_mail_is_not_launched(tmp_path):
    text, _calls, state = _report(tmp_path, state_path=_mac(tmp_path, running=False))
    assert "[M1] Mail running: no" in text
    assert "[M2] Automation permission for Mail, before (asked without a prompt): Mail is not running (-600)" in text
    assert "[M3] Mail not read: Mail is not running: open Mail, then run the probe again" in text
    assert "accounts" not in state["calls"], "no Apple event went to Mail"


@needs_node
def test_a_denied_calendar_is_a_finding_and_nothing_is_read(tmp_path):
    path = _with_events(_mac(tmp_path), _events(), grant=False)
    text, _calls, state = _report(tmp_path, state_path=path)
    assert "[C2] request: requestFullAccessToEventsWithCompletion:, answered not granted" in text
    assert "[C3] permission after: denied (2)" in text
    assert "[C4] calendars not read: no full access to calendars" in text
    assert not any(t.startswith("store.calendarsForEntityType") for t in state["touched"])


@needs_node
def test_before_macos_14_the_older_request_is_used(tmp_path):
    path = _with_events(_mac(tmp_path), _events(), full=False)
    text, _calls, state = _report(tmp_path, state_path=path)
    assert "[C2] request: requestAccessToEntityType:completion:, answered granted" in text
    assert "requestAccess" in state["calls"] and "requestFullAccess" not in state["calls"]


@needs_node
def test_a_request_whose_answer_never_comes_back_still_reads_the_state(tmp_path):
    path = _with_events(_mac(tmp_path), _events(), silentCallback=True)
    text, _calls, _state = _report(tmp_path, state_path=path)
    assert "its answer never came back to the script" in text
    assert "[C3] permission after: full access" in text and "[C4] calendars: 4" in text


@needs_node
def test_an_answered_permission_is_not_asked_again(tmp_path):
    path = _with_events(_mac(tmp_path), _events(), status=3)
    text, _calls, _state = _report(tmp_path, state_path=path)
    assert "[C1] permission before: full access" in text
    assert "no prompt: it was answered before" in text


# ── the rows, the chosen account, prompts and personal content ────────

@needs_node
def test_each_message_and_each_event_of_today_has_a_masked_row(tmp_path):
    text, _calls, _state = _report(tmp_path)
    assert "account 1 (Exchange; x@edu)" in text and "account 2 (Google; no address)" in text
    rows = [ln for ln in text.splitlines() if "[M15 a1 #" in ln]
    assert len(rows) == 10
    assert rows[0] == ("  [M15 a1 #1] 2026-11-28T10Z, from x@edu, subject 32 characters, "
                       "Message-ID yes, References yes, In-Reply-To yes, Thread-Index yes, read yes, "
                       "mailbox inbox")
    assert sum("read no" in r for r in rows) > 0
    assert "  [M16 a1] read state after the probe's reads: unchanged on 10 of 10" in text
    assert "  [C4 s1] account: Exchange, x@edu, 1 calendar" in text
    assert "  [C4 s2] account: CalDAV (Google), <name, 6 characters>, 1 calendar" in text
    assert ("  [C5 #1] lasts 60 min, starts 0 min after the day's first timed event, all-day no, "
            "attendees exposed: yes (2), organizer exposed: yes, calendar 1 (Exchange)") in text
    assert len([ln for ln in text.splitlines() if "[C5 #" in ln]) == 1


@needs_node
def test_the_default_report_holds_no_minute_of_a_mail_and_no_clock_time_of_an_event(tmp_path):
    """A message row has its date and hour; an event row has its length and
    how long after the day's first timed event it starts. An all-day event
    starts at midnight, so it gives no offset and the others never count
    from it. --show-personal keeps the times to the minute."""
    events = [_event("Hiking club", 1, start="2099-01-01T11:00:00Z", minutes=1440, allDay=True),
              _event("Dentist", 1, start="2099-01-01T12:25:00Z", minutes=45),
              _event("Budget review with Riverside", 1, start="2099-01-01T11:40:00Z", minutes=30)]
    text, _calls, _state = _report(tmp_path, state_path=_with_events(_mac(tmp_path), events))
    assert not re.search(r"T\d\d:\d\d", text), "no time to the minute in a default report"
    assert not re.search(r"\b\d\d:\d\d\b", text)
    rows = [ln.split("]", 1)[1].split(", all-day")[0].strip() for ln in text.splitlines() if "[C5 #" in ln]
    assert sorted(rows) == ["lasts 1440 min, no offset (all-day)",
                            "lasts 30 min, starts 0 min after the day's first timed event",
                            "lasts 45 min, starts 45 min after the day's first timed event"]
    assert len([ln for ln in text.splitlines() if re.search(r"\[M15 a1 #\d+\] 2026-11-\d\dT10Z, ", ln)]) == 10
    shown, _calls, _state = _report(tmp_path, state_path=_with_events(_mac(tmp_path), events), show=True)
    assert "2099-01-01T11:40Z to 2099-01-01T12:10Z" in shown and "T10:37Z, from x@edu" in shown
    assert "times to the minute" in shown.splitlines()[1]


@needs_node
def test_an_event_from_midnight_or_a_day_long_is_never_what_the_others_count_from(tmp_path, monkeypatch):
    """A calendar may hold a midnight to midnight block without the all-day
    flag. An offset counted from it, or from any event that starts at local
    midnight, would be the clock time: such an event has no offset and the
    others count from the first event that starts later in the day."""
    monkeypatch.setenv("TZ", "Etc/GMT+7")           # local midnight is 07:00Z
    events = [_event("Hiking club", 1, start="2099-01-01T07:00:00Z", minutes=1440),
              _event("Room 12", 1, start="2099-01-01T07:00:00Z", minutes=30),
              _event("Quarterly", 1, start="2099-01-01T09:00:00Z", minutes=2880),
              _event("Dentist", 1, start="2099-01-01T16:25:00Z", minutes=45),
              _event("Budget review with Riverside", 1, start="2099-01-01T15:40:00Z", minutes=30)]
    text, _calls, _state = _report(tmp_path, state_path=_with_events(_mac(tmp_path), events))
    rows = [ln.split("]", 1)[1].split(", all-day")[0].strip() for ln in text.splitlines() if "[C5 #" in ln]
    bound = "no offset (it starts with the day or lasts a day or longer)"
    assert sorted(rows) == [f"lasts 1440 min, {bound}", f"lasts 2880 min, {bound}",
                            f"lasts 30 min, {bound}",
                            "lasts 30 min, starts 0 min after the day's first timed event",
                            "lasts 45 min, starts 45 min after the day's first timed event"]
    assert all(", all-day no, " in ln for ln in text.splitlines() if "[C5 #" in ln)
    assert not re.search(r"\b\d\d:\d\d\b", text)
    # A row that says so is believed over its offset.
    assert probe.day_row_lines([{"length_min": 60, "offset_min": 520, "all_day": False,
                                 "day_bound": True}], False)[0].startswith(
        f"  [C5 #1] lasts 60 min, {bound}, all-day no")


@needs_node
def test_account_reads_one_account_and_only_lists_the_others(tmp_path):
    text, _calls, state = _report(tmp_path, account=2)
    assert "account 1 (Exchange; x@edu): listed only (another account was chosen with --account)" in text
    assert "[M6 a1]" not in text and "[M15 a1" not in text
    assert "[M7 a2] inbox readable: yes, 3 messages" in text and "[M15 a2 #3]" in text
    assert "account 3 (iCloud; no address): listed only" in text
    text, _calls, _state = _report(tmp_path, account=9)
    assert "[M5] --account 9: Mail has no account with that number" in text and "[M6" not in text


@needs_node
def test_bodies_are_read_only_when_asked(tmp_path):
    text, _calls, state = _report(tmp_path, bodies=True)
    m8 = next(ln for ln in text.splitlines() if "[M8 a1]" in ln)
    assert "body readable yes (10 of 10)" in m8
    assert {"message.content", "message.source"} <= set(state["touched"])
    for canary in CANARIES:
        assert canary.lower() not in text.lower(), canary


@needs_node
def test_show_personal_shows_real_content_and_says_not_to_paste(tmp_path):
    text, _calls, _state = _report(tmp_path, show=True)
    assert "DO NOT PASTE THIS REPORT" in text.splitlines()[1]
    assert 'account 1 (Exchange; x@edu) "Jordan Work": "jordan.example@example.edu"' in text
    assert 'subject "Quarterly budget for Riverside 0", mailbox "Inbox", id "m0@example.edu"' in text
    assert '"jordan.example@example.edu": "Calendar"' in text
    assert '"Budget review with Riverside" in "Calendar"' in text
    plain, _calls, _state = _report(tmp_path)
    assert "DO NOT PASTE" not in plain and "Jordan" not in plain


@needs_node
def test_with_no_prompts_allowed_nothing_is_asked(tmp_path):
    text, _calls, state = _report(tmp_path, ask=False)
    assert "[P3] this run may raise a prompt: no (it reads only what was allowed before)" in text
    assert "[C2] request: not made (this run raises no prompt)" in text
    assert "[C3] permission after: not determined (0)" in text
    assert "[C4] calendars not read: no full access to calendars" in text
    assert "[M3] Mail not read: the Automation permission for Mail was never answered" in text
    assert "[P4] prompts in this run: Calendars: not asked; Automation of Mail: not asked" in text
    assert not {"requestFullAccess", "requestAccess", "accounts"} & set(state["calls"])


@needs_node
@pytest.mark.parametrize("ae, why", [
    (-9999, 'is not "allowed" (unknown, -9999)'),
    (-1743, 'is not "allowed" (refused, -1743)'),
    ("not a number", "could not be checked"),
    ("throw", "could not be checked (Ref has incompatible type)"),
])
def test_with_no_prompts_allowed_mail_is_asked_only_when_macos_says_allowed(tmp_path, ae, why):
    """No prompt allowed: an Apple event goes to Mail only on the answer
    "allowed". Any other code, and a check that fails, read no mail."""
    text, _calls, state = _report(tmp_path, state_path=_with_events(_mac(tmp_path, ae=ae), _events()),
                                  ask=False)
    assert "accounts" not in state["calls"]
    assert f"[M3] Mail not read: the Automation permission for Mail {why}, and this run raises no prompt" in text
    assert "Automation of Mail: not asked (no Apple event went to Mail)" in text
    assert "[M5]" not in text
    # The same Mac with prompts allowed still makes the request.
    text, _calls, state = _report(tmp_path, state_path=_with_events(_mac(tmp_path, ae=ae), _events()),
                                  ask=True)
    assert "accounts" in state["calls"]


@needs_node
def test_with_no_prompts_allowed_what_was_allowed_before_is_read(tmp_path):
    path = _with_events(_mac(tmp_path, ae=0), _events(), status=3)
    text, _calls, state = _report(tmp_path, state_path=path, ask=False)
    assert "[C4] calendars: 4" in text and "[M5] accounts: 3" in text
    assert "requestFullAccess" not in state["calls"]


@needs_node
def test_an_ssh_session_asks_nothing_unless_told(tmp_path):
    text, _calls, state = _report(tmp_path, session=SSH)
    assert ("[P1] started from: an SSH session. macOS takes the SSH server's helper "
            "(sshd-keygen-wrapper) as the asker") in text
    assert "[P2] logged in at this Mac's screen: nobody" in text
    assert "an SSH session, and --allow-prompts changes that" in text
    assert "Nobody is logged in at the screen" in text
    assert not {"requestFullAccess", "accounts"} & set(state["calls"])
    text, _calls, state = _report(tmp_path, session=SSH, ask=True)
    assert "[P3] this run may raise a prompt: yes" in text and "requestFullAccess" in state["calls"]


@needs_node
def test_the_report_names_the_app_that_holds_the_permissions(tmp_path):
    text, _calls, _state = _report(tmp_path)
    assert "[P1] started from: Terminal (com.apple.Terminal). macOS gives each permission to that app" in text
    assert "[P2] logged in at this Mac's screen: this user" in text
    assert re.search(r"\[P4\] prompts in this run: Calendars: .*; Automation of Mail: .*\. "
                     r"Asker: Terminal \(com\.apple\.Terminal\)\.", text)
    assert "tccutil reset Calendar com.apple.Terminal and tccutil reset AppleEvents com.apple.Terminal" in text


@needs_node
def test_mail_is_opened_only_on_the_persons_word(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    # No word: never opened.
    text, calls, _state = _report(tmp_path, state_path=_mac(tmp_path, running=False))
    assert "open" not in [c[0] for c in calls] and "[M3] Mail not read: Mail is not running" in text
    # Asked, and the answer is no.
    asked = []
    text, calls, _state = _report(tmp_path, state_path=_mac(tmp_path, running=False),
                                  may_open_mail=lambda: asked.append(1) or False)
    assert asked == [1] and "open" not in [c[0] for c in calls]
    assert "[M1] Mail running: no; you said no, so the probe did not open it" in text
    # Yes: one open, with the fixed arguments, then Mail is read.
    text, calls, _state = _report(tmp_path, state_path=_mac(tmp_path, running=False), may_open_mail=True)
    assert [c[1] for c in calls if c[0] == "open"] == [["-g", "-a", "Mail"]]
    assert re.search(r"\[M1\] Mail running: yes; opened by the probe on your word, running after "
                     r"[\d.]+ s; it stays open", text)
    assert "[M5] accounts: 3" in text
    # Mail already runs: the question is never put.
    text, calls, _state = _report(tmp_path, may_open_mail=lambda: pytest.fail("asked"))
    assert "open" not in [c[0] for c in calls]


def test_where_the_run_started_is_read_from_the_environment():
    facts = probe.session_facts({"SSH_CONNECTION": "192.0.2.1 5 192.0.2.2 22",
                                 "__CFBundleIdentifier": "com.apple.Terminal"}, console="nobody")
    assert facts["ssh"] and facts["app"] == "" and "sshd-keygen-wrapper" in probe.holder(facts)
    facts = probe.session_facts({"__CFBundleIdentifier": "com.googlecode.iterm2", "TMUX": "/x"},
                                console="this user")
    assert not facts["ssh"] and facts["app"] == "iTerm" and facts["multiplexer"]
    assert "inside tmux or screen" in "\n".join(probe.session_lines(facts, True))
    facts = probe.session_facts({"__CFBundleIdentifier": "jordan@example.edu; rm"}, console="unknown")
    assert facts["bundle"] == "" and "its name is not in the environment" in probe.holder(facts)
    assert probe.session_facts({"TERM_PROGRAM": "Apple_Terminal"}, console="unknown")["app"] == "Terminal"
    assert probe.console_owner("/nonexistent/console") == "unknown"


def test_a_row_value_that_is_not_in_its_form_is_not_printed():
    """The driver checks each row value again: a script that let an address,
    a name or a date in another form through still prints none of it."""
    box = {"readable": True, "count": 1, "read": 1, "fields": {}, "headers": {},
           "rows": [{"received": "Tue 3 Nov, Jordan", "from": "Jordan <jordan@example.edu>",
                     "subject_chars": "Quarterly", "message_id": "m1@example.edu", "references": True,
                     "in_reply_to": None, "thread_index": False, "read": "yes",
                     "mailbox_role": "jordan@example.edu"}]}
    lines = probe.account_lines(1, {"kind": "Exchange", "addresses": ["jordan@example.edu"],
                                    "roles": {}, "inbox": box}, samples=False)
    text = "\n".join(lines)
    assert "account 1 (Exchange; x@?)" in text
    assert ("[M15 a1 #1] ?, from x@?, subject ? characters, Message-ID unreadable, References yes, "
            "In-Reply-To unreadable, Thread-Index no, read unreadable, mailbox x@edu") in text
    assert "jordan" not in text.lower() and "quarterly" not in text.lower()
    day = probe.day_row_lines([{"start": "noon", "end": "2099-01-01T14:00Z", "all_day": False,
                                "length_min": "an hour", "offset_min": -30,
                                "attendees": "Casey", "attendees_readable": True, "organizer": True,
                                "calendar": "Home", "calendar_kind": "casey@example.org"}], False)
    assert day == ["  [C5 #1] lasts ? min, starts ? min after the day's first timed event, all-day no, "
                   "attendees exposed: yes (?), organizer exposed: yes, calendar ? (x@org)"]
    shown = probe.day_row_lines([{"start": "noon", "end": "2099-01-01T14:00Z", "all_day": False}], True)
    assert shown[0].startswith("  [C5 #1] ? to 2099-01-01T14:00Z, all-day no")
    # A time to the minute is not a message's form in a default report, and
    # a count of minutes is a whole number in range.
    assert probe.clean_hour("2099-01-01T13Z") == "2099-01-01T13Z"
    assert probe.clean_hour("2099-01-01T13:25Z") == "?" and probe.clean_hour("13Z") == "?"
    assert [probe.clean_minutes(v) for v in (0, 90, -5, 10 ** 9, 12.5, "90", True, None)] == \
        ["0", "90", "?", "?", "?", "?", "?", "?"]
    timed = dict(box["rows"][0], received="2099-01-01T13:25Z")
    line = probe.account_lines(1, {"kind": "Exchange", "roles": {}, "inbox": dict(box, rows=[timed])},
                               samples=False)
    assert "[M15 a1 #1] ?, from" in "\n".join(line)
    assert probe.clean_name("x@edu") == "x@edu"
    assert probe.clean_name("<name, 6 characters>") == "<name, 6 characters>"
    assert probe.clean_name("Jordan's calendars") == "<name>"
    assert probe.clean_minute("2099-01-01T13:00Z") == "2099-01-01T13:00Z"
    assert probe.personal("a\n b" + "x" * 500) == '"a b' + "x" * (probe.PERSONAL_CHARS - 6) + '..."'


# ── the shell entry ───────────────────────────────────────────────────

def _entry(tmp_path, *args, system="Darwin"):
    """Run the shell entry with a stand-in uname and a stand-in Python that
    prints its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "uname").write_text(f"#!/bin/sh\necho {system}\n")
    py = tmp_path / "python3"
    py.write_text('#!/bin/sh\necho "python: $*"\n')
    for f in (bin_dir / "uname", py):
        f.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "PROBE_PYTHON": str(py), "TMPDIR": str(tmp_path)}
    return subprocess.run(["sh", str(ENTRY), *args], capture_output=True, text=True, timeout=60, env=env)


def test_the_entry_runs_the_driver_with_its_arguments(tmp_path):
    r = _entry(tmp_path, "--only", "calendar")
    assert r.returncode == 0 and r.stdout.strip() == f"python: {DRIVER} --only calendar"
    r = _entry(tmp_path, system="Linux")
    assert r.returncode == 2 and "macOS only" in r.stderr and r.stdout == ""


def _handover(tmp_path, *args, console="tester", python_dir="py", report=True, status=0, open_ok=True):
    """Run the entry's hand-over with stand-ins for everything it asks the
    Mac: uname, id, stat (who owns the console), open (runs the command file
    at once, as Terminal would) and Python (writes a report to --out). The
    entry names stat and open by their /usr/bin paths, so the run uses a copy
    with those two paths pointed at the stand-ins; nothing of this machine's
    screen, on Linux or on a Mac, is asked or opened."""
    bin_dir, tmp, home = tmp_path / "bin", tmp_path / "tmp", tmp_path / "entry"
    for d in (bin_dir, tmp, home, tmp_path / python_dir):
        d.mkdir(exist_ok=True)
    py = tmp_path / python_dir / "python3"
    scripts = {
        bin_dir / "uname": "echo Darwin\n",
        bin_dir / "id": "echo tester\n",
        bin_dir / "stat": (f"echo {console}\n" if console else "exit 1\n"),
        bin_dir / "open": (f'echo "$*" >> "{tmp_path}/open.log"\n'
                           + (f'cp "$3" "{tmp_path}/seen.command"\nsh "$3" > /dev/null\n' if open_ok
                              else "exit 1\n")),
        py: (f'echo "$*" >> "{tmp_path}/python.log"\n'
             + ('while [ $# -gt 0 ]; do if [ "$1" = "--out" ]; then echo "the report" > "$2"; fi; shift; done\n'
                if report else "")
             + f"exit {status}\n"),
    }
    for path, body in scripts.items():
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    src = ENTRY.read_text()
    assert src.count("/usr/bin/stat ") == 1 and src.count("/usr/bin/open ") == 1
    entry = home / "mac_accounts_probe"
    entry.write_text(src.replace("/usr/bin/stat ", f"{bin_dir}/stat ")
                     .replace("/usr/bin/open ", f"{bin_dir}/open "))
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "PROBE_PYTHON": str(py), "TMPDIR": str(tmp)}
    r = subprocess.run(["sh", str(entry), "--via-terminal", *args], capture_output=True, text=True,
                       timeout=60, env=env)
    opened = (tmp_path / "open.log").read_text().splitlines() if (tmp_path / "open.log").exists() else []
    return r, opened, sorted(q.name for q in tmp.iterdir()), py, home / "mac_accounts_probe.py"


@pytest.mark.parametrize("console", ["root", "someone-else", ""])
def test_the_entry_hands_over_to_terminal_only_with_its_owner_at_the_screen(tmp_path, console):
    """With the login window, another person or nobody known at the screen,
    the hand-over stops before it writes or opens anything."""
    r, opened, left, _py, _driver = _handover(tmp_path, console=console)
    assert r.returncode == 4 and "logged in at this Mac's screen" in r.stderr
    assert opened == [] and left == [] and r.stdout == ""
    assert not (tmp_path / "python.log").exists()


def test_the_hand_over_runs_one_command_file_and_removes_its_folder(tmp_path):
    r, opened, left, py, driver = _handover(tmp_path, "--only", "calendar", "--account=2")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "the report\n"
    assert len(opened) == 1
    m = re.fullmatch(r"-a Terminal (\S+/tmp/tacitus-probe\.\w+)/run\.command", opened[0])
    assert m, opened
    folder = m.group(1)
    command = (tmp_path / "seen.command").read_text().splitlines()
    assert command[0] == "#!/bin/sh"
    assert command[2] == f'"{py}" "{driver}" --out "{folder}/report.txt" --only calendar --account=2'
    assert command[3] == f'echo $? > "{folder}/done"'
    assert len(command) == 5 and all(ln.startswith("echo ") for ln in (command[1], command[4]))
    # The report was in that folder; nothing of it stays.
    assert left == [] and folder not in r.stdout + r.stderr


def test_the_hand_over_refuses_a_path_or_an_option_that_would_break_its_quotes(tmp_path):
    """The command file holds the Python, the driver and the folder inside
    double quotes, and the options as plain words."""
    r, opened, left, _py, _driver = _handover(tmp_path, python_dir="a$(touch x)b")
    assert r.returncode == 2 and "cannot run from a folder whose name has a quote" in r.stderr
    assert opened == [] and left == [] and not (tmp_path / "python.log").exists()
    for bad in ("x;touch y", "$(id)", "a b", "--out", "--out=/tmp/x", ""):
        r, opened, left, _py, _driver = _handover(tmp_path, bad)
        assert r.returncode == 2, bad
        assert opened == [] and left == []


def test_the_hand_over_fails_when_no_report_came_back(tmp_path):
    r, opened, left, _py, _driver = _handover(tmp_path, report=False)
    assert r.returncode == 6 and "wrote no report" in r.stderr and r.stdout == ""
    assert len(opened) == 1 and left == []


def test_the_hand_over_ends_with_the_probes_own_status_and_cleans_up_when_terminal_fails(tmp_path):
    r, _opened, left, _py, _driver = _handover(tmp_path, status=3)
    assert r.returncode == 3 and r.stdout == "the report\n" and left == []
    r, _opened, left, _py, _driver = _handover(tmp_path, open_ok=False)
    assert r.returncode == 4 and "Terminal could not be started" in r.stderr and left == []


def test_the_entry_opens_only_its_own_command_file():
    src = ENTRY.read_text()
    assert subprocess.run(["sh", "-n", str(ENTRY)], capture_output=True).returncode == 0
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert re.findall(r"/usr/bin/open[^\n]*", code) == ['/usr/bin/open -a Terminal "$dir/run.command"; then']
    for word in ("osascript", "sudo", "curl", "defaults", "tccutil", "launchctl", "eval"):
        assert word not in code, word
    # One removal: its own temporary folder, made by mktemp and checked.
    assert re.findall(r"\brm\b[^\n]*", code) == ["rm -rf \"$dir\"' EXIT"]
    made = code.index('dir=$(mktemp -d "${TMPDIR:-/tmp}/tacitus-probe.XXXXXX") || exit 1')
    assert made < code.index('[ -d "$dir" ] || exit 1') < code.index("trap 'rm -rf")
    # Only plain option words reach the command file.
    assert '*[!A-Za-z0-9=_.-]*|"")' in code
    assert chr(0x2014) not in src


# ── the driver alone, with canned answers ─────────────────────────────

def test_each_failure_is_a_finding_with_macos_text_and_no_address(tmp_path):
    def osascript(args):
        script = Path(args[2]).name
        if script == "calendar.js":
            return probe.Ran(1, "", "calendar.js: execution error: Error: Can't get object "
                             "jordan.example@example.edu in /Users/jordan/Library (-1728)", 0.3)
        return probe.Ran(None, "", "timed out after 1200 s", 1200.0)
    text, calls, _state = _report(tmp_path, state_path=_mac(tmp_path), osascript=osascript,
                                  sdef="not xml")
    assert "[C1] permission request did not run: osascript exited 1: calendar.js: execution " \
           "error: Error: Can't get object x@edu in /Users/<user>/Library (-1728)" in text
    assert "[C4] calendars could not be read: osascript exited 1:" in text
    assert "[M1] status did not run: timed out after 1200 s" in text
    assert "[M3] Mail could not be read: timed out after 1200 s" in text
    assert "[M12] Mail's dictionary could not be parsed:" in text
    assert "jordan" not in text.lower()


def test_a_missing_sdef_tries_the_other_mail_path_and_says_why(tmp_path):
    """sdef fails for both paths and neither bundle holds a dictionary
    file: the line stays, in sdef's words."""
    calls = []
    apps = (str(tmp_path / "System" / "Mail.app"), str(tmp_path / "Applications" / "Mail.app"))

    def run(name, args, timeout):
        calls.append((name, args))
        return probe.Ran(1, "", f"sdef: could not open {Path(args[0]).parent.name}/Mail.app", 0.1)
    lines = probe.dictionary_lines(run, apps=apps, includes=str(tmp_path / "none"))
    assert [a[0] for _n, a in calls] == list(apps)
    assert lines == ["[M12] Mail's dictionary could not be read: sdef: could not open Applications/Mail.app"]


NO_XCODE = ("xcode-select: error: tool 'sdef' requires Xcode, but active developer directory "
            "'/Library/Developer/CommandLineTools' is a command line tools instance")
BUNDLE_SDEF = """<?xml version="1.0" encoding="UTF-8"?>
<dictionary title="Mail Terminology" xmlns:xi="http://www.w3.org/2003/XInclude">
 <suite name="Standard Suite" code="????">
  <xi:include href="file://localhost/System/Library/ScriptingDefinitions/CocoaStandard.sdef"
              xpointer="xpointer(/dictionary/suite/node())"/>
  <command name="delete" code="coredelo"/>
 </suite>
 <suite name="Mail" code="emal">
  <command name="send" code="emalsend"/><command name="extract name from" code="emalenme"/>
  <class name="message" code="mssg"><property name="message id" code="meid"/></class>
 </suite>
</dictionary>
"""
STANDARD_SDEF = """<?xml version="1.0" encoding="UTF-8"?>
<dictionary title="Standard Terminology">
 <suite name="Standard Suite" code="????">
  <command name="make" code="corecrel"/><command name="count" code="corecnte"/>
 </suite>
</dictionary>
"""


def _bundle(tmp_path, text: str = BUNDLE_SDEF) -> tuple:
    app = tmp_path / "Applications" / "Mail.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    (app / "Contents" / "Resources" / "Mail.sdef").write_text(text)
    return (str(tmp_path / "System" / "Mail.app"), str(app))


def _no_sdef(name, args, timeout):
    assert name == "sdef"
    return probe.Ran(1, "", NO_XCODE, 0.1)


def test_without_xcode_the_dictionary_is_read_from_the_file_in_mails_bundle(tmp_path):
    """sdef needs Xcode. Where it does not run, the dictionary file in the
    app bundle gives the same lines, the commands of the standard
    dictionary it includes among them, and [M12] names the source."""
    includes = tmp_path / "ScriptingDefinitions"
    includes.mkdir()
    (includes / "CocoaStandard.sdef").write_text(STANDARD_SDEF)
    lines = probe.dictionary_lines(_no_sdef, apps=_bundle(tmp_path), includes=str(includes))
    assert lines[0].startswith("[M12] Mail's dictionary (read from the file in Mail's bundle, since sdef "
                               "did not run: xcode-select: error: tool 'sdef' requires Xcode, but ")
    assert ("; every command of a file it includes is listed, also where the include names only a "
            "part of that file)") in lines[0]
    assert lines[0].endswith("), its commands (none run; * changes something): "
                             "Standard Suite: count, delete*, make*; Mail: extract name from, send*")
    assert lines[1] == "[M13] properties of a message in the dictionary: message id"
    assert lines[2].startswith("[M14] draft creation: not tested")


def test_an_include_that_cannot_be_read_is_said_and_another_file_is_never_read(tmp_path):
    lines = probe.dictionary_lines(_no_sdef, apps=_bundle(tmp_path), includes=str(tmp_path / "none"))
    assert "; 1 included file could not be read, so its commands are not listed)" in lines[0]
    assert "every command of a file it includes" not in lines[0]
    assert "Standard Suite: delete*; Mail:" in lines[0]
    # Only a file of macOS's own folder of standard dictionaries is an include.
    secret = tmp_path / "secret.sdef"
    secret.write_text(STANDARD_SDEF)
    for href in (f"file://{secret}", "file://localhost/System/Library/ScriptingDefinitions/../../x.sdef",
                 "https://example.test/CocoaStandard.sdef", ""):
        assert probe.included_commands(href, str(tmp_path)) is None, href
    # A bundle file that is not XML is a finding, not a traceback.
    lines = probe.dictionary_lines(_no_sdef, apps=_bundle(tmp_path / "b", "not xml"),
                                   includes=str(tmp_path / "none"))
    assert lines[0].startswith("[M12] Mail's dictionary could not be parsed:")


def test_run_tool_runs_only_the_three_programs():
    with pytest.raises(ValueError):
        probe.run_tool("bash", ["-c", "true"], 1)
    # open starts Mail in the background and nothing else.
    for args in (["-a", "Calculator"], ["-a", "Mail"], ["-g", "-a", "Mail", "x.command"], []):
        with pytest.raises(ValueError):
            probe.run_tool("open", args, 1)
    assert set(probe.TOOLS) == {"osascript", "sdef", "sw_vers", "open"}
    assert all(p.startswith("/usr/bin/") for p in probe.TOOLS.values())
    # A program that is not there comes back as a finding, never a traceback.
    r = probe.Ran(None, "", "", 0)
    assert r.rc is None


def test_mask_text_hides_addresses_ids_and_home_folders():
    t = probe.mask_text("Error from jordan.example@cs.example.edu and casey@gmail.com at "
                        "/Users/jordan/Mail id 1F2E3D4C-5B6A-4798-8A9B-0C1D2E3F4A5B and deadbeefdeadbeef00")
    assert t == ("Error from x@edu and x@webmail at /Users/<user>/Mail id <id> and <id>")
    assert len(probe.mask_text("x" * 2000)) == probe.ERROR_CHARS


def test_domain_types():
    cases = {"example.edu": "edu", "cs.example.edu": "edu", "uni.example.ac.uk": "edu",
             "example.gov": "gov", "army.mil": "gov", "gmail.com": "webmail", "ICLOUD.COM": "webmail",
             "example.com": "com", "example.org": "org", "example.net": "net", "example.de": "other",
             "": "none"}
    assert {d: probe.domain_type(d) for d in cases} == cases


@needs_node
def test_the_scripts_and_the_driver_agree_on_domain_types():
    domains = ["example.edu", "cs.example.edu", "uni.example.ac.uk", "example.gov", "army.mil",
               "gmail.com", "ICLOUD.COM", "example.com", "example.org", "example.net",
               "example.de", "", "example.edu.au"]
    js = ("const fs = require('fs'), vm = require('vm'); const c = vm.createContext({});"
          f"vm.runInContext(fs.readFileSync({json.dumps(str(JXA / 'mail.js'))}, 'utf8'), c);"
          f"process.stdout.write(JSON.stringify({json.dumps(domains)}.map(d => c.domainType(d))));")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [probe.domain_type(d) for d in domains]


def test_samples_are_cleaned_again_on_the_python_side():
    assert probe.clean_sample_text("Quarterly") == "Qua"
    assert probe.clean_sample_text("jordan@example.edu") == "x@e"
    assert probe.clean_sender("x@edu") == "x@edu"
    assert probe.clean_sender("Jordan <jordan@example.edu>") == "x@?"


def test_off_macos_it_says_so_and_does_nothing(capsys, monkeypatch):
    monkeypatch.setattr(probe.platform, "system", lambda: "Linux")
    monkeypatch.setattr(probe, "run_tool", lambda *a: pytest.fail("ran a tool off macOS"))
    assert probe.main([]) == 2
    assert "macOS only" in capsys.readouterr().err


def test_out_writes_the_report_and_nothing_else(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probe.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(probe, "build_report", lambda **kw: "the report\n")
    out = tmp_path / "probe.txt"
    assert probe.main(["--out", str(out)]) == 0
    assert out.read_text() == "the report\n" and capsys.readouterr().out == "the report\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["probe.txt"]


def test_out_is_for_its_owner_only_and_never_through_a_link(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probe.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(probe, "build_report", lambda **kw: "the report\n")
    old = os.umask(0o022)
    try:
        out = tmp_path / "probe.txt"
        assert probe.main(["--out", str(out)]) == 0
        assert out.stat().st_mode & 0o777 == 0o600
        # A file that was there and open to others is closed to them.
        out.chmod(0o644)
        assert probe.main(["--out", str(out)]) == 0
        assert out.stat().st_mode & 0o777 == 0o600 and out.read_text() == "the report\n"
        # A link at the name: nothing is written through it.
        target, link = tmp_path / "elsewhere.txt", tmp_path / "link.txt"
        target.write_text("kept\n")
        link.symlink_to(target)
        capsys.readouterr()
        assert probe.main(["--out", str(link)]) == 1
        assert target.read_text() == "kept\n" and link.is_symlink()
        assert "the report was not written" in capsys.readouterr().err
    finally:
        os.umask(old)


@needs_node
def test_the_report_and_the_doc_say_what_the_rows_hold_of_a_time(tmp_path):
    text, _calls, _state = _report(tmp_path)
    second = text.splitlines()[1]
    assert "a message's time as its date and hour" in second
    assert "an event's as its length and its offset from the day's first timed event" in second
    doc = (ROOT / "docs" / "dev" / "mac-accounts-probe.md").read_text()
    assert "**The report holds no clock time finer than the hour.**" in doc
    assert "to the minute" not in doc.split("--show-personal", 1)[0]


# ── the source, statically ────────────────────────────────────────────

def _js(name: str) -> str:
    """The script's code: its comments say what it does not do, so they are
    left out (a whole-line comment, or one after a space; a regex literal
    holds no " // ")."""
    lines = (JXA / name).read_text().splitlines()
    return "\n".join(re.sub(r"\s//\s.*$", "", ln) for ln in lines if not ln.lstrip().startswith("//"))


# Mail's commands that change something, and EventKit's writes.
MAIL_WRITES = ("send", "reply", "forward", "redirect", "bounce", "delete", "move", "duplicate",
               "make", "save", "close", "open", "print", "quit", "activate", "launch", "reopen",
               "synchronize", "checkForNewMail", "importMailMailbox", "performMailActionWithMessages",
               "GetURL", "mailto", "set", "setValue")
DOLLAR_NAMES = {"mail.js": {"NSAppleEventDescriptor", "AEDeterminePermissionToAutomateTarget"},
                "calendar.js": {"EKEventStore", "NSRunLoop", "NSDate"}}


# The scripts' own result objects: the only things a bracket may assign to.
# The check confirms how each is declared; a function's parameter of one of
# these names is given one of them by its callers.
OWN_OBJECTS = {"mail.js": {"r", "out", "f", "headers", "roles", "row", "report", "t"},
               "calendar.js": {"out", "f", "row", "answer", "counts", "calendarAt", "sourceAt", "t", "src",
                               "sources"}}
# Bracket calls: mail.js reads each of its four thread property names.
BRACKET_CALLS = {"mail.js": ["m[name]("], "calendar.js": []}
_ASSIGN = r"(?:[-+*/%&|^]|\*\*|<<|>>>?|&&|\|\||\?\?)?=(?![=>])"


def _bracket_faults(src: str, name: str) -> list:
    """Every bracket form in `src` that could set a property of, or call a
    command on, an object the script did not make itself."""
    faults = []
    own_functions = set(re.findall(r"^function\s+([A-Za-z_$][\w$]*)", src, re.M))
    for m in re.finditer(r"\]\s*" + _ASSIGN, src):
        head = src[:m.start() + 1]
        base = re.search(r"(?<![\w$.\])])([A-Za-z_$][\w$]*)\[[^\[\]\n]*\]$", head)
        line = head[head.rfind("\n") + 1:] + src[m.start() + 1:m.end()]
        if not base or base.group(1) not in OWN_OBJECTS[name]:
            faults.append("assigns through a bracket: " + line.strip())
            continue
        # Each declaration of that name: an object literal, a value the
        # script's own function returns, a string, a number of
        # milliseconds, or an entry of another of its own objects.
        made = re.findall(r"\b(?:const|let|var)\s+" + re.escape(base.group(1))
                          + r"\s*=\s*(\{|\[\]|new Date\(|[A-Za-z_$][\w$]*[(\[])?", src)
        own = OWN_OBJECTS[name]
        if not all(x in ("{", "[]", "new Date(") or (x[-1:] == "(" and x[:-1] in own_functions | {"String"})
                   or (x[-1:] == "[" and x[:-1] in own) for x in made):
            faults.append("assigns to an object the script did not make: " + line.strip())
    for m in re.finditer(r"([A-Za-z_$][\w$.]*\[[^\[\]\n]*\])\s*\(", src):
        if m.group(1) + "(" not in BRACKET_CALLS[name]:
            faults.append("calls through a bracket: " + m.group(0))
    for m in re.finditer(r"[\])]\s*\[[^\[\]\n]*\]\s*\(", src):
        faults.append("calls through a bracket: " + m.group(0))
    for key in re.findall(r"\[\s*['\"]([^'\"]+)['\"]\s*\]", src):
        if key in MAIL_WRITES or re.match(r"(save|remove)[A-Z]|commit$|reset$", key):
            faults.append("names a command that changes something: " + key)
    if re.search(r"(\+\+|--)\s*[\w$.]+\s*\[|\]\s*(\+\+|--)", src):
        faults.append("counts through a bracket")
    return faults


@needs_node
def test_the_one_bracket_call_reads_thread_properties_only():
    js = ("const fs = require('fs'), vm = require('vm'); const c = vm.createContext({});"
          f"vm.runInContext(fs.readFileSync({json.dumps(str(JXA / 'mail.js'))}, 'utf8') + "
          "'; var __t = THREAD_PROPERTIES;', c);"
          "process.stdout.write(JSON.stringify(c.__t));")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    names = json.loads(r.stdout)
    assert names == ["conversationId", "conversation", "threadId", "thread"]
    assert not set(names) & set(MAIL_WRITES)
    src = _js("mail.js")
    assert src.count("m[name](") == 1 and "THREAD_PROPERTIES.forEach(name =>" in src


def test_the_bracket_check_catches_a_write():
    clean = "const out = {};\nout['a'] = 1;\nconst t = attempt(x);\nt['error'] = 2;\nif (a[0] === b[1]) {}\n"
    src = "function attempt(f) {}\n" + clean
    assert _bracket_faults(src, "calendar.js") == []
    for bad in ("m['readStatus'] = true;", "box.messages[0]['flaggedStatus'] = false;",
                "m['delete']();", "m[cmd]();", "box.messages[i]['move'](x);", "f()['x'] = 1;",
                "out['a'].b['c'] = 1;", "msgs[0][key] += 1;", "m[k]++;", "x = out['send'];",
                "function g() { const out = Application('Mail'); out['x'] = 1; }"):
        assert _bracket_faults(src + bad + "\n", "calendar.js"), bad


@pytest.mark.parametrize("name", ["mail.js", "calendar.js"])
def test_the_scripts_can_change_nothing(name):
    src = _js(name)
    # No assignment to a dotted name: no property of any object is set.
    dotted = re.findall(r"[\w$\])]\s*\.\s*[A-Za-z_$][\w$]*\s*(?:[-+*/%&|^]|\*\*|<<|>>>?|&&|\|\||\?\?)?=(?!=)",
                        src)
    assert not dotted, dotted
    assert not re.search(r"(\+\+|--)\s*[\w$]+\s*\.|\.\s*[A-Za-z_$][\w$]*\s*(\+\+|--)", src)
    calls = set(re.findall(r"\.\s*([A-Za-z_$][\w$]*)\s*\(", src))
    assert not calls & set(MAIL_WRITES), calls & set(MAIL_WRITES)
    assert _bracket_faults(src, name) == []
    assert not [c for c in calls if re.match(r"(save|remove)[A-Z]|commit$|reset$|refreshSources", c)]
    for forbidden in ("doShellScript", "includeStandardAdditions", "eval(", "Object.assign",
                      "Reflect.", "defineProperty", "registerSubclass", "NSFileManager",
                      "writeToFile", "NSTask", "Library(", "Application.currentApplication"):
        assert forbidden not in src, forbidden
    assert not re.search(r"(?<![\w.])Function\s*\(|new\s+Function", src), "no code built from text"
    assert set(re.findall(r"\$\.([A-Za-z_]\w*)", src)) <= DOLLAR_NAMES[name]
    binds = re.findall(r"ObjC\.bindFunction\(\s*'([^']+)'", src)
    assert set(binds) <= {"AEDeterminePermissionToAutomateTarget"}
    apps = re.findall(r"Application\(\s*'([^']+)'\s*\)", src)
    assert set(apps) <= ({"Mail"} if name == "mail.js" else set())
    assert "function run(argv)" in src


def test_the_write_check_catches_a_write():
    """The checks above find a property set and a command that changes
    mail, so a clean pass means something."""
    bad = "m.readStatus = true;\nmsg.flaggedStatus=false;\nbox.messages[0].delete();\nx.n += 1;\n"
    dotted = re.findall(r"[\w$\])]\s*\.\s*[A-Za-z_$][\w$]*\s*(?:[-+*/%&|^]|\*\*|<<|>>>?|&&|\|\||\?\?)?=(?!=)",
                        bad)
    assert len(dotted) == 3
    assert "delete" in set(re.findall(r"\.\s*([A-Za-z_$][\w$]*)\s*\(", bad)) & set(MAIL_WRITES)


@needs_node
@pytest.mark.parametrize("name", ["mail.js", "calendar.js"])
def test_the_scripts_are_valid_javascript(name):
    r = subprocess.run([NODE, "--check", str(JXA / name)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_the_driver_runs_only_osascript_sdef_and_sw_vers_and_writes_only_out():
    src = DRIVER.read_text()
    tree = ast.parse(src, feature_version=(3, 9))    # Apple's /usr/bin/python3 is 3.9
    runs = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in
            ("run", "Popen", "call", "check_output", "check_call", "system", "popen")
            and isinstance(n.value, ast.Name) and n.value.id in ("subprocess", "os")]
    assert len(runs) == 1, "one subprocess call, in run_tool"
    writes = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)
              and n.attr in ("write_text", "write_bytes", "unlink", "rename", "replace", "mkdir",
                             "rmdir", "chmod", "touch", "open", "fdopen", "write", "fchmod", "remove",
                             "symlink", "link", "truncate", "makedirs")
              and not (isinstance(n.value, ast.Attribute) and n.value.attr in ("stdout", "stderr"))]
    assert sorted(w.attr for w in writes) == ["fchmod", "open", "write"], "only --out is written"
    assert all(isinstance(w.value, ast.Name) and w.value.id == "os" for w in writes)
    body = src[src.index("def write_private("):src.index("def ask_to_open_mail(")]
    assert all(f"os.{w.attr}(" in body for w in writes), "and only in write_private"
    assert "os.O_NOFOLLOW" in body and body.count("0o600") == 2
    assert not re.search(r"(?<![\w.])open\(", src)
    imports = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in (n.names if isinstance(n, ast.Import) else [ast.alias(n.module or "")])}
    assert imports <= {"__future__", "argparse", "json", "os", "platform", "re", "subprocess", "sys", "time",
                       "xml", "dataclasses", "datetime", "pathlib"}, imports
    assert chr(0x2014) not in src


def test_no_em_dash_in_the_scripts_or_the_doc():
    for path in (JXA / "mail.js", JXA / "calendar.js", FAKE, ENTRY,
                 ROOT / "docs" / "dev" / "mac-accounts-probe.md"):
        assert chr(0x2014) not in path.read_text(), path


def test_the_automation_check_binds_its_own_signature():
    """On the test Mac (macOS 26) CoreServices's own binding of
    AEDeterminePermissionToAutomateTarget refused the descriptor ("Ref has
    incompatible type"), so [M2] could never answer. The script binds the
    function with a pointer argument every time, which returned -600 there
    (Mail not running), the answer the design table expects."""
    src = (Path(__file__).resolve().parent.parent / "scripts" / "dev" / "mac_accounts_probe_jxa"
           / "mail.js").read_text()
    body = src[src.index("function automationState()"):src.index("function statusStep()")]
    assert "typeof $.AEDeterminePermissionToAutomateTarget" not in body
    assert "ObjC.bindFunction('AEDeterminePermissionToAutomateTarget'" in body
