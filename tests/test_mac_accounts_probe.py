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
    they need, valid JavaScript.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = ROOT / "scripts" / "dev" / "mac_accounts_probe.py"
JXA = ROOT / "scripts" / "dev" / "mac_accounts_probe_jxa"
FAKE = ROOT / "tests" / "mac_accounts_probe_fake.js"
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
            "received": f"2026-11-{day:02d}T10:00:00Z", "mailId": 100 + i}


# The fake's clock: an hour before the first event, so that event falls in
# "today" in every time zone and the others two and three days on.
NOW = "2099-01-01T12:00:00Z"


def _event(title: str, day: int, **kw) -> dict:
    ev = {"title": title, "start": f"2099-01-{day:02d}T13:00:00Z", "eventId": f"ev-{day}",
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
    text = probe.build_report(run=_fake_runner(state_path, calls, **kw), samples=samples,
                              today="2099-01-01")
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
    assert "account 1 (Exchange)" in text and "account 2 (Google)" in text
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
                 "flag readable yes (10 of 10)", "body readable yes (10 of 10)"):
        assert part in m8, part
    assert "cc partly" in m8 and "has attachments partly (1 of 10)" in m8
    m9 = next(ln for ln in text.splitlines() if "[M9 a1]" in ln)
    assert "no such property in Mail" in m9 and "list-id 1 of 10" in m9 and "thread-index 10 of 10" in m9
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
    assert "x@" not in text, "no address, not even masked, without --show-samples"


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
        "account": {"accountType", "serverName", "enabled", "mailboxes"},
        "mailbox": {"name", "mailboxes", "messages"},
        "message": {"messageId", "dateReceived", "dateSent", "sender", "subject", "toRecipients",
                    "ccRecipients", "readStatus", "flaggedStatus", "mailAttachments", "content",
                    "allHeaders", "source", "mailbox", "messageSize", "id"},
        "store": {"respondsToSelector", "requestFullAccessToEventsWithCompletion",
                  "calendarsForEntityType", "predicateForEventsWithStartDateEndDateCalendars",
                  "eventsMatchingPredicate"},
        "calendar": {"source", "allowsContentModifications", "type"},
        "source": {"sourceType", "title"},
        "event": {"attendees", "organizer", "URL", "availability", "hasRecurrenceRules",
                  "calendarItemExternalIdentifier", "eventIdentifier", "allDay", "isAllDay",
                  "timeZone", "status", "detached", "isDetached", "notes", "location", "title"},
        "participant": {"participantStatus", "currentUser", "isCurrentUser"},
    }
    allowed = {f"{k}.{p}" for k, props in reads.items() for p in props}
    assert touched <= allowed, sorted(touched - allowed)
    # The account's name and addresses are never read.
    assert "account.name" not in touched and "account.emailAddresses" not in touched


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
    calls = []

    def run(name, args, timeout):
        calls.append((name, args))
        return probe.Ran(1, "", f"sdef: could not open {args[0]}", 0.1)
    lines = probe.dictionary_lines(run)
    assert [a[0] for _n, a in calls] == list(probe.MAIL_APPS)
    assert lines == ["[M12] Mail's dictionary could not be read: sdef: could not open /Applications/Mail.app"]


def test_run_tool_runs_only_the_three_programs():
    with pytest.raises(ValueError):
        probe.run_tool("bash", ["-c", "true"], 1)
    assert set(probe.TOOLS) == {"osascript", "sdef", "sw_vers"}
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
                             "rmdir", "chmod", "touch")]
    assert [w.attr for w in writes] == ["write_text"], "only --out is written"
    assert not re.search(r"\bopen\(", src)
    imports = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in (n.names if isinstance(n, ast.Import) else [ast.alias(n.module or "")])}
    assert imports <= {"__future__", "argparse", "json", "platform", "re", "subprocess", "sys", "time",
                       "xml", "dataclasses", "datetime", "pathlib"}, imports
    assert chr(0x2014) not in src


def test_no_em_dash_in_the_scripts_or_the_doc():
    for path in (JXA / "mail.js", JXA / "calendar.js", FAKE, ROOT / "docs" / "dev" / "mac-accounts-probe.md"):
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
