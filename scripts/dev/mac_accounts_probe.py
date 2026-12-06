#!/usr/bin/env python3
"""mac_accounts_probe: what a Mac's own accounts let Tacitus read (issue #520).

READS ONLY. It sends, moves, flags, deletes, marks read and creates nothing,
in Mail or in Calendar, and it writes no file but its own report (stdout,
and --out FILE when given). By construction:

  * Every call to macOS goes through run_tool, which runs only osascript,
    sdef and sw_vers, by their full paths. osascript runs only the two
    fixed scripts beside this file (mac_accounts_probe_jxa/mail.js and
    calendar.js), with a JSON argument that holds no script text.
  * The two scripts call no command that changes Mail or a calendar and
    assign to no property of any object; tests/test_mac_accounts_probe.py
    checks their source for both.
  * The report holds counts, yes/no answers, timings and the exact error
    texts from macOS (with any address in them written as x@<domain type>),
    never an address, a name, a subject or a message's text. The scripts
    reduce what they read to those before it leaves osascript.

    python3 scripts/dev/mac_accounts_probe.py --out ~/Desktop/mac-accounts-probe.txt
    python3 scripts/dev/mac_accounts_probe.py --show-samples   # a few redacted samples, to check sanity
    python3 scripts/dev/mac_accounts_probe.py --only calendar  # or --only mail

It asks macOS for two permissions, each at most once: Calendars (full
access) for EventKit, and Automation of Mail for Mail's scripting. The
prompts name the app the probe runs in (Terminal, iTerm, ...), and the
grant goes to that app. It does not ask for Contacts, Full Disk Access or
Automation of Calendar. docs/dev/mac-accounts-probe.md says what each line
means and how to paste the report into the issue.

Runs with the Python 3.9 that Apple's Command Line Tools install as
/usr/bin/python3, or any newer one; standard library only. The macOS calls
are JavaScript for Automation run by osascript, which every Mac has: EventKit
through its Objective-C bridge, Mail through its scripting dictionary.
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROBE_VERSION = 1
HERE = Path(__file__).resolve().parent
JXA_DIR = HERE / "mac_accounts_probe_jxa"
SCRIPTS = {"mail": JXA_DIR / "mail.js", "calendar": JXA_DIR / "calendar.js"}
# The only programs the probe runs, by their full paths.
TOOLS = {"osascript": "/usr/bin/osascript", "sdef": "/usr/bin/sdef", "sw_vers": "/usr/bin/sw_vers"}
MAIL_APPS = ("/System/Applications/Mail.app", "/Applications/Mail.app")
# Seconds each step may take: the Calendars request waits for a click, and
# a large mailbox takes Mail a while to list.
TIMEOUTS = {"calendar-request": 180, "calendar-read": 300, "mail-status": 60, "mail-read": 1200,
            "sdef": 60, "sw_vers": 15}
ERROR_CHARS = 400
# Commands in Mail's dictionary that change something; the probe calls none.
CHANGES_MAIL = {"send", "reply", "forward", "redirect", "bounce", "delete", "move", "duplicate",
                "make", "save", "close", "synchronize", "import mail mailbox", "set",
                "perform mail action with messages", "check for new mail", "quit", "open",
                "print", "mailto", "geturl"}
WEBMAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
           "icloud.com", "me.com", "mac.com", "yahoo.com", "aol.com", "proton.me",
           "protonmail.com", "fastmail.com"}


@dataclass
class Ran:
    """One program's run: its exit code (None when it did not start or ran
    out of time), its output, its error text, and how long it took."""
    rc: int | None
    out: str
    err: str
    seconds: float


def run_tool(name: str, args: list, timeout: float) -> Ran:
    """The one function that calls macOS. Runs TOOLS[name] with `args`;
    refuses any other program. Never raises: a failure comes back as rc
    None with its error text."""
    if name not in TOOLS:
        raise ValueError(f"the probe runs only {', '.join(sorted(TOOLS))}, not {name}")
    t0 = time.monotonic()
    try:
        p = subprocess.run([TOOLS[name], *[str(a) for a in args]], capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Ran(None, "", f"timed out after {timeout:.0f} s", time.monotonic() - t0)
    except OSError as e:
        return Ran(None, "", f"{type(e).__name__}: {e}", time.monotonic() - t0)
    return Ran(p.returncode, p.stdout, p.stderr, time.monotonic() - t0)


# ── keeping personal content out ──────────────────────────────────────

def domain_type(domain: str) -> str:
    """The kind of a mail domain, as mail.js writes it: webmail, edu, gov,
    com, org, net, other or none."""
    d = (domain or "").strip().lower().rstrip(".")
    if not d:
        return "none"
    if d in WEBMAIL:
        return "webmail"
    if re.search(r"(^|\.)edu$|\.edu\.[a-z]{2}$|\.ac\.[a-z]{2}$", d):
        return "edu"
    if re.search(r"(^|\.)(gov|mil)$|\.gov\.[a-z]{2}$", d):
        return "gov"
    tld = d.rsplit(".", 1)[-1]
    return tld if tld in ("com", "org", "net") else "other"


_ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*)")
_UUID = re.compile(r"\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b")
_HEX = re.compile(r"\b[0-9A-Fa-f]{16,}\b")
_HOME = re.compile(r"/Users/[^/\s\"']+")


def mask_text(text) -> str:
    """Text from macOS (an error) made safe to paste: each address as
    x@<domain type>, each id as <id>, a home folder as /Users/<user>, one
    line, at most ERROR_CHARS characters."""
    t = " ".join(str(text if text is not None else "").split())
    t = _ADDRESS.sub(lambda m: "x@" + domain_type(m.group(1)), t)
    t = _UUID.sub("<id>", t)
    t = _HEX.sub("<id>", t)
    t = _HOME.sub("/Users/<user>", t)
    return t if len(t) <= ERROR_CHARS else t[:ERROR_CHARS - 3] + "..."


def clean_sample_text(text, keep: int = 3) -> str:
    return mask_text(str(text or ""))[:keep]


def clean_sender(text) -> str:
    """A sample's sender as mail.js writes it (x@<type>); anything else
    becomes x@?."""
    t = str(text or "")
    return t if re.fullmatch(r"x@(webmail|edu|gov|com|org|net|other|none)", t) else "x@?"


# ── running the scripts ───────────────────────────────────────────────

def jxa(script: str, opts: dict, timeout: float, run=run_tool) -> tuple[dict | None, str]:
    """Run one of the two scripts with `opts`: (its JSON answer, "") or
    (None, what went wrong, in macOS's words)."""
    r = run("osascript", ["-l", "JavaScript", SCRIPTS[script], json.dumps(opts)], timeout)
    if r.rc is None:
        return None, mask_text(r.err)
    if r.rc != 0:
        return None, mask_text(f"osascript exited {r.rc}: {r.err.strip() or r.out.strip()}")
    text = r.out.strip()
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        return None, mask_text(f"the answer is not JSON: {text[:200]}")
    if not isinstance(data, dict):
        return None, "the answer is not a JSON object"
    return data, ""


def err(e) -> str:
    """A script's error object as one masked line: 'error N: text'."""
    if not isinstance(e, dict):
        return mask_text(e)
    num = e.get("number")
    return mask_text((f"error {num}: " if num not in (None, "") else "error: ") + str(e.get("text", "")))


def share(t: dict) -> str:
    """A field's tally ({readable, yes, of, error}) as a phrase."""
    if not isinstance(t, dict) or not t.get("of"):
        return "not read"
    of, readable, yes = int(t.get("of", 0)), int(t.get("readable", 0)), int(t.get("yes", 0))
    if readable == 0:
        return f"no, unreadable ({err(t.get('error'))})"
    word = "yes" if yes == of else "no" if yes == 0 else "partly"
    text = f"{word} ({yes} of {of})"
    if readable < of:
        text += f"; unreadable on {of - readable}: {err(t.get('error'))}"
    return text


def counts(d: dict) -> str:
    if not isinstance(d, dict) or not d:
        return "none"
    return ", ".join(f"{mask_text(k)} {int(v)}" for k, v in sorted(d.items(), key=lambda kv: (-int(kv[1]), str(kv[0]))))


def plural(n, word: str) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return f"? {word}s"
    return f"{n} {word}" + ("" if n == 1 else "s")


def secs(v) -> str:
    try:
        return f"{float(v):.2f} s"
    except (TypeError, ValueError):
        return "? s"


def prompt_note(seconds: float, before: str) -> str:
    """Whether a prompt was shown, from the state before and the time the
    call took: macOS says nothing of the prompt itself, and a prompt holds
    the call until it is clicked."""
    timed = ("a prompt waited for a click" if seconds >= 1.5
             else "it answered at once, so no prompt waited for a click")
    if before in ("not determined", "not asked yet"):
        return timed
    if not before:
        return "the state before is not known; " + timed
    return "no prompt: it was answered before"


# ── the report ────────────────────────────────────────────────────────

def system_lines(run=run_tool) -> list:
    r = run("sw_vers", [], TIMEOUTS["sw_vers"])
    fields = dict(re.findall(r"^(\w+):\s*(.+)$", r.out or "", re.M))
    version = fields.get("ProductVersion") or platform.mac_ver()[0] or "?"
    build = fields.get("BuildVersion", "?")
    line = f"[S1] macOS {mask_text(version)} ({mask_text(build)}), {platform.machine() or '?'}; " \
           f"python {platform.python_version()}"
    if r.rc != 0:
        line += f"; sw_vers: {mask_text(r.err or f'exited {r.rc}')}"
    return [line]


def calendar_lines(req: dict | None, req_err: str, read: dict | None, read_err: str) -> list:
    out = ["", "Calendars (EventKit)"]
    if req is None:
        out.append(f"[C1] permission request did not run: {req_err}")
    elif "error" in req and "before" not in req:
        out.append(f"[C1] permission request failed: {err(req['error'])}")
    else:
        before = req.get("before") or {}
        after = req.get("after") or {}
        b_state = before.get("state") or ""
        out.append(f"[C1] permission before: {b_state or err(before.get('error'))} "
                   f"(authorizationStatusForEntityType: {before.get('code', '?')}; read without a prompt)")
        cb = req.get("callback") or {}
        how = (f"answered {'granted' if cb.get('granted') else 'not granted'}"
               + (f" ({mask_text(cb['error'])})" if cb.get("error") else "")
               if cb.get("called", True) is not False else "its answer never came back to the script")
        line = (f"[C2] request: {req.get('api', '?')}, {how}, in {secs(req.get('seconds'))}; "
                f"{prompt_note(float(req.get('seconds') or 0), b_state)}")
        if req.get("error"):
            line += f"; {err(req['error'])}"
        out.append(line)
        out.append(f"[C3] permission after: {after.get('state') or err(after.get('error'))} "
                   f"({after.get('code', '?')})")
    if read is None:
        out.append(f"[C4] calendars could not be read: {read_err}")
        return out
    if read.get("skipped"):
        out.append(f"[C4] calendars not read: {mask_text(read['skipped'])}")
        return out
    if read.get("error") or read.get("calendars_error"):
        out.append(f"[C4] calendars could not be read: {err(read.get('error') or read.get('calendars_error'))}")
        return out
    cals = read.get("calendars") or {}
    out.append(f"[C4] calendars: {cals.get('total', 0)}; by source: {counts(cals.get('by_source'))}; "
               f"read-only {cals.get('read_only', 0)}, subscriptions {cals.get('subscription', 0)}")
    for key, label, part in (("C5", "one day", read.get("day")), ("C6", "30 days", read.get("month"))):
        part = part or {}
        if part.get("error"):
            out.append(f"[{key}] {label}: could not be read in {secs(part.get('seconds'))}: {err(part['error'])}")
        else:
            out.append(f"[{key}] {label}: {plural(part.get('count', 0), 'event')} in {secs(part.get('seconds'))}")
    ev = read.get("events") or {}
    f = ev.get("fields") or {}
    n = ev.get("counted", 0)
    out.append(f"[C7] attendees, over {plural(n, 'event')} of the 30 days: {share(f.get('attendees'))}; "
               f"{ev.get('attendees_seen', 0)} attendee rows, response status: "
               f"{counts(ev.get('responses'))}; rows marked as you: {ev.get('own_response_rows', 0)}")
    out.append(f"[C8] organizer: {share(f.get('organizer'))}")
    links = ev.get("meeting_links") or {}
    out.append(f"[C9] online meeting link: in the URL field {counts(links.get('url'))}; "
               f"in the location {counts(links.get('location'))}; in the notes "
               f"{counts(links.get('notes'))} (URL field set: {share(f.get('url'))})")
    out.append(f"[C10] free/busy of the event (availability): {share(f.get('availability'))}; "
               f"{counts(ev.get('availability'))}")
    out.append(f"[C11] recurrence: {share(f.get('recurring'))}; occurrences moved from their "
               f"series: {share(f.get('detached'))}")
    out.append(f"[C12] ids: external id (calendarItemExternalIdentifier) {share(f.get('external_id'))}; "
               f"event id (eventIdentifier) {share(f.get('event_id'))}")
    out.append(f"[C13] other fields: all-day {share(f.get('all_day'))}; time zone "
               f"{share(f.get('time_zone'))}; status set {share(f.get('status'))}; notes "
               f"{share(f.get('notes'))}; location {share(f.get('location'))}")
    return out


def calendar_sample_lines(read: dict | None) -> list:
    rows = ((read or {}).get("events") or {}).get("samples") or []
    shown = "; ".join(f"\"{clean_sample_text(s.get('title'))}\" all-day {'yes' if s.get('all_day') else 'no'}, "
                      f"{plural(s.get('attendees') or 0, 'attendee')}" for s in rows if isinstance(s, dict))
    return [f"[C16] samples (titles cut to 3 characters): {shown or 'none'}"]


def calendar_static_lines() -> list:
    return [
        "[C14] another person's free/busy: not available through EventKit. EKEventStore has no "
        "call for it; it reads only the calendars this Mac shows (a colleague's shared or "
        "delegate calendar among them counts in [C4] as read-only).",
        "[C15] writes, not tested (reads only): EventKit has saveEvent:span:commit:error: and "
        "removeEvent:span:commit:error:; an event's attendees are read-only in EventKit, so it "
        "cannot send an invitation.",
    ]


def mail_lines(status: dict | None, status_err: str, read: dict | None, read_err: str,
               samples: bool) -> list:
    out = ["", "Mail (Mail.app scripting)"]
    if status is None:
        out.append(f"[M1] status did not run: {status_err}")
    else:
        running = status.get("running") or {}
        out.append(f"[M1] Mail running: {'yes' if running.get('value') is True else 'no'}"
                   + (f" ({err(running.get('error'))})" if running.get("ok") is False else ""))
        auto = status.get("automation") or {}
        out.append("[M2] Automation permission for Mail, before (asked without a prompt): "
                   + (f"{auto.get('state')} ({auto.get('code')})" if "state" in auto
                      else f"could not be asked: {err(auto.get('error'))}"))
    if read is None:
        out.append(f"[M3] Mail could not be read: {read_err}")
        return out
    if read.get("error"):
        out.append(f"[M3] Mail could not be read: {err(read['error'])}")
        return out
    if read.get("skipped"):
        out.append(f"[M3] Mail not read: {mask_text(read['skipped'])}")
        return out
    first = read.get("first_event") or {}
    before = ((read.get("automation_before") or {}).get("state")
              or ((status or {}).get("automation") or {}).get("state") or "")
    if first.get("allowed"):
        out.append(f"[M3] first Apple event to Mail: allowed, in {secs(first.get('seconds'))}; "
                   f"{prompt_note(float(first.get('seconds') or 0), before)}")
    else:
        out.append(f"[M3] first Apple event to Mail: refused or failed, in "
                   f"{secs(first.get('seconds'))}: {err(first.get('error'))}")
    after = read.get("automation_after") or {}
    out.append("[M4] Automation permission for Mail, after: "
               + (f"{after.get('state')} ({after.get('code')})" if "state" in after
                  else f"could not be asked: {err(after.get('error'))}"))
    accounts = read.get("accounts")
    if not isinstance(accounts, list):
        return out
    kinds, types = {}, {}
    for a in accounts:
        kinds[a.get("kind", "other")] = kinds.get(a.get("kind", "other"), 0) + 1
        types[str(a.get("type"))] = types.get(str(a.get("type")), 0) + 1
    out.append(f"[M5] accounts: {len(accounts)} ({counts(kinds)}); Mail's account types: "
               f"{counts(types)}; Mail {mask_text(read.get('mail_version') or '?')}")
    for i, a in enumerate(accounts, 1):
        out += account_lines(i, a, samples)
    return out


def account_lines(i: int, a: dict, samples: bool) -> list:
    tag = f"a{i}"
    out = [f"account {i} ({mask_text(a.get('kind', 'other'))}"
           + (", turned off in Mail" if a.get("enabled") is False else "") + ")"]
    roles = a.get("roles") or {}
    found = ", ".join(f"{role} (\"{mask_text(name)}\")" for role, name in roles.items() if name) or "none"
    missing = ", ".join(role for role, name in roles.items() if not name) or "none"
    line = (f"  [M6 {tag}] mailboxes: {a.get('mailboxes', 0)} (to 4 levels, in "
            f"{secs(a.get('mailboxes_seconds'))}); role mailboxes found: {found}; not found: {missing}")
    if a.get("mailboxes_error"):
        line += f"; {err(a['mailboxes_error'])}"
    out.append(line)
    box = a.get("inbox") or {}
    if not box.get("readable"):
        out.append(f"  [M7 {tag}] inbox readable: no ({err(box.get('error'))})")
        return out
    if "all_dates_seconds" in box:
        dates = (f"every date received in {secs(box['all_dates_seconds'])}"
                 + (f" ({err(box['all_dates_error'])})" if box.get("all_dates_error") else
                    f"; newest first in Mail's order: {'yes' if box.get('newest_first_in_mail_order') else 'no'}"))
    else:
        dates = f"dates not read at once ({mask_text(box.get('all_dates_skipped', '?'))})"
    out.append(f"  [M7 {tag}] inbox readable: yes, {plural(box.get('count', 0), 'message')}; {dates}")
    if not box.get("read"):
        out.append(f"  [M8 {tag}] no message to read in the inbox")
        return out
    f = box.get("fields") or {}
    angle = box.get("message_id_angle_brackets")
    out.append(f"  [M8 {tag}] the {box.get('read', 0)} newest (picked by {mask_text(box.get('picked_by', '?'))}), "
               f"read in {secs(box.get('newest_seconds'))}: message id header {share(f.get('message_id'))}"
               + ("" if angle is None else f" ({'with' if angle else 'without'} angle brackets)")
               + f"; date received {share(f.get('date_received'))}; date sent {share(f.get('date_sent'))}; "
               f"sender {share(f.get('sender'))}; to {share(f.get('to'))}; cc {share(f.get('cc'))}; "
               f"read flag readable {share(f.get('read_flag'))}; flag readable {share(f.get('flagged'))}; "
               f"has attachments {share(f.get('attachments'))}; body readable {share(f.get('body'))} "
               f"(bodies in {secs(box.get('body_seconds'))}); mailbox {share(f.get('mailbox'))}; "
               f"size {share(f.get('size'))}; Mail's own id {share(f.get('mail_id'))}")
    headers = box.get("headers") or {}
    n = box.get("read", 0)
    shown = ", ".join(f"{h} {int(c)} of {n}" for h, c in headers.items())
    out.append(f"  [M9 {tag}] thread or conversation id: no such property in Mail; raw headers "
               f"readable {share(f.get('all_headers'))}, raw source readable {share(f.get('source'))}; "
               f"headers present: {shown or 'none'}")
    look = box.get("lookup")
    if isinstance(look, dict):
        if "error" in look:
            out.append(f"  [M10 {tag}] look up again by message id: failed in {secs(look.get('seconds'))}: "
                       f"{err(look['error'])}")
        else:
            out.append(f"  [M10 {tag}] look up again by message id (a whose clause on the inbox): "
                       f"{'found' if look.get('found') else 'not found'}, in {secs(look.get('seconds'))}")
    else:
        out.append(f"  [M10 {tag}] look up again by message id: not tried (no message id was read)")
    if samples:
        rows = box.get("samples") or []
        shown = "; ".join(f"\"{clean_sample_text(s.get('subject'))}\" from {clean_sender(s.get('from'))}"
                          for s in rows if isinstance(s, dict))
        out.append(f"  [M11 {tag}] samples (subjects cut to 3 characters): {shown or 'none'}")
    return out


def dictionary_lines(run=run_tool) -> list:
    """Mail's scripting dictionary, read with sdef from the app bundle: no
    Apple event, no prompt."""
    last = ""
    for app in MAIL_APPS:
        r = run("sdef", [app], TIMEOUTS["sdef"])
        if r.rc == 0 and r.out.strip():
            return parse_dictionary(r.out)
        last = r.err or f"sdef exited {r.rc}"
    return [f"[M12] Mail's dictionary could not be read: {mask_text(last)}"]


def parse_dictionary(xml_text: str) -> list:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        return [f"[M12] Mail's dictionary could not be parsed: {mask_text(e)}"]
    suites = []
    for suite in root.iter("suite"):
        names = sorted({c.get("name", "") for c in suite.iter("command") if c.get("name")})
        if names:
            marked = [n + ("*" if n.lower() in CHANGES_MAIL else "") for n in names]
            suites.append(f"{suite.get('name', '?')}: {', '.join(marked)}")
    props = {}
    for tag in ("class", "class-extension"):
        for cls in root.iter(tag):
            name = cls.get("name") or cls.get("extends") or ""
            if name in ("message", "outgoing message"):
                props.setdefault(name, set()).update(p.get("name", "") for p in cls.iter("property"))
    out = [f"[M12] Mail's dictionary, its commands (none run; * changes something): "
           + ("; ".join(suites) or "none found")]
    for name in ("message", "outgoing message"):
        if name in props:
            article = "an" if name[0] in "aeiou" else "a"
            out.append(f"[M13] properties of {article} {name} in the dictionary: "
                       f"{', '.join(sorted(p for p in props[name] if p))}")
    out.append("[M14] draft creation: not tested (reads only); see [M12] for make, save, reply and send")
    return out


def build_report(run=run_tool, samples: bool = False, only: str | None = None,
                 today: str | None = None) -> str:
    when = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"Tacitus Mac accounts probe v{PROBE_VERSION}, {when} (reads only)",
             "Counts, yes/no answers, timings and macOS's error texts; no address, name, subject "
             "or message text" + (". Samples on: titles and subjects cut to 3 characters, "
                                  "senders as x@<domain type>." if samples else ".")]
    lines += system_lines(run)
    opts = {"step": "read", "samples": bool(samples)}
    if only in (None, "calendar"):
        req, req_err = jxa("calendar", {"step": "request"}, TIMEOUTS["calendar-request"], run)
        read, read_err = jxa("calendar", opts, TIMEOUTS["calendar-read"], run)
        lines += calendar_lines(req, req_err, read, read_err)
        lines += calendar_static_lines()
        if samples:
            lines += calendar_sample_lines(read)
    if only in (None, "mail"):
        status, status_err = jxa("mail", {"step": "status"}, TIMEOUTS["mail-status"], run)
        read, read_err = jxa("mail", opts, TIMEOUTS["mail-read"], run)
        lines += mail_lines(status, status_err, read, read_err, samples)
        lines += dictionary_lines(run)
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only probe of what this Mac's own mail and "
                                             "calendar accounts let Tacitus read (issue #520).")
    ap.add_argument("--out", help="also write the report to this file")
    ap.add_argument("--show-samples", action="store_true",
                    help="add a few samples: subjects and titles cut to 3 characters, senders as x@<type>")
    ap.add_argument("--only", choices=("mail", "calendar"), help="probe only mail or only calendars")
    a = ap.parse_args(argv)
    if platform.system() != "Darwin":
        print("The probe runs on macOS only: it asks Mail and EventKit on this machine.",
              file=sys.stderr)
        return 2
    report = build_report(samples=a.show_samples, only=a.only)
    sys.stdout.write(report)
    if a.out:
        path = Path(a.out).expanduser()
        path.write_text(report)
        print(f"\n(written to {path})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
