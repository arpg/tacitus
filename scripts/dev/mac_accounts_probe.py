#!/usr/bin/env python3
"""mac_accounts_probe: what a Mac's own accounts let Tacitus read (issue #520).

READS ONLY. It sends, moves, flags, deletes, marks read and creates nothing,
in Mail or in Calendar, and it writes no file but its own report (stdout,
and --out FILE when given). By construction:

  * Every call to macOS goes through run_tool, which runs only osascript,
    sdef, sw_vers and open, by their full paths. osascript runs only the
    two fixed scripts beside this file (mac_accounts_probe_jxa/mail.js and
    calendar.js), with a JSON argument that holds no script text. open
    runs with one fixed argument list (open Mail, in the background), and
    only after the person said yes: --open-mail, or a typed "y". Where
    sdef does not run (it needs Xcode), the probe reads Mail's dictionary
    file from the app bundle, and the standard dictionary that file
    includes from macOS's own folder; it reads no other file.
  * The two scripts call no command that changes Mail or a calendar and
    assign to no property of any object; tests/test_mac_accounts_probe.py
    checks their source for both. Message texts are read only with
    --read-bodies, and each message's read state is read again after the
    reads, so the report says that nothing changed it.
  * The report holds counts, yes/no answers, timings, the exact error
    texts from macOS, one row per message (the date and the hour it
    arrived in, sender as x@<domain type>, the subject's length, which
    threading headers it has, read state) and one row per event of today
    (its length, how long after the day's first timed event it starts,
    attendees, organizer, calendar by number). It holds no address, name,
    subject, title or message text, no minute a mail arrived and no clock
    time of an event. The scripts reduce what they read to those before it
    leaves osascript, and this file checks each value again.
  * --show-personal adds the real names, addresses, subjects and titles
    and the times to the minute, for the person's own screen. The report
    then says so in its second line, and it is not the one to paste.

    scripts/dev/mac_accounts_probe                     # the shell entry: finds Python, then runs this file
    python3 scripts/dev/mac_accounts_probe.py --out ~/Desktop/mac-accounts-probe.txt
    python3 scripts/dev/mac_accounts_probe.py --account 2      # mailboxes and messages of account 2 only
    python3 scripts/dev/mac_accounts_probe.py --only calendar  # or --only mail
    python3 scripts/dev/mac_accounts_probe.py --show-personal  # real content, on this screen only

It asks macOS for two permissions, each at most once: Calendars (full
access) for EventKit, and Automation of Mail for Mail's scripting. The
prompts name the app the probe runs in (Terminal, iTerm, ...), and the
grant goes to that app. In an SSH session it asks for neither (a prompt
would show on the Mac's screen, name the SSH server's helper and wait for a
click nobody sees): it reads only what was allowed before, unless
--allow-prompts is given. It does not ask for Contacts, Full Disk Access or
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
import os
import platform
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROBE_VERSION = 3
HERE = Path(__file__).resolve().parent
JXA_DIR = HERE / "mac_accounts_probe_jxa"
SCRIPTS = {"mail": JXA_DIR / "mail.js", "calendar": JXA_DIR / "calendar.js"}
# The only programs the probe runs, by their full paths.
TOOLS = {"osascript": "/usr/bin/osascript", "sdef": "/usr/bin/sdef", "sw_vers": "/usr/bin/sw_vers",
         "open": "/usr/bin/open"}
# The one thing open may do: start Mail in the background, on the person's word.
OPEN_MAIL_ARGS = ["-g", "-a", "Mail"]
MAIL_START_WAIT = 30
MAIL_APPS = ("/System/Applications/Mail.app", "/Applications/Mail.app")
# Mail's dictionary as a file in its bundle, for a Mac where sdef does not
# run (it needs Xcode), and the folder macOS keeps the standard
# dictionaries in, which Mail's file includes one of.
SDEF_IN_BUNDLE = "Contents/Resources/Mail.sdef"
SDEF_INCLUDES = "/System/Library/ScriptingDefinitions"
XINCLUDE = "{http://www.w3.org/2003/XInclude}include"
# How much of sdef's own error text [M12] repeats when the file is read.
SDEF_WHY_CHARS = 120
# The longest event length and offset a row prints, in minutes (400 days).
ROW_MINUTES = 400 * 24 * 60
# Seconds each step may take: the Calendars request waits for a click, and
# a large mailbox takes Mail a while to list.
TIMEOUTS = {"calendar-request": 180, "calendar-read": 300, "mail-status": 60, "mail-read": 1200,
            "sdef": 60, "sw_vers": 15, "open": 30}
PERSONAL_CHARS = 200
# Apps a terminal session runs in, by the bundle id macOS puts in the
# environment of what they start.
KNOWN_APPS = {"com.apple.Terminal": "Terminal", "com.googlecode.iterm2": "iTerm",
              "com.microsoft.VSCode": "Visual Studio Code", "dev.warp.Warp-Stable": "Warp",
              "com.mitchellh.ghostty": "Ghostty", "net.kovidgoyal.kitty": "kitty",
              "org.alacritty": "Alacritty", "com.github.wez.wezterm": "WezTerm"}
SSH_HELPER = "sshd-keygen-wrapper"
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
    if name == "open" and [str(a) for a in args] != OPEN_MAIL_ARGS:
        raise ValueError("the probe runs open only to start Mail in the background")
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


def clean_minute(text) -> str:
    """A row's time as the scripts write it for --show-personal
    (2026-01-31T09:30Z), else ?."""
    t = str(text or "")
    return t if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\dZ", t) else "?"


def clean_hour(text) -> str:
    """A message's date and hour as mail.js writes them (2026-01-31T09Z),
    else ?: a time with its minute is not in that form."""
    t = str(text or "")
    return t if re.fullmatch(r"\d{4}-\d\d-\d\dT\d\dZ", t) else "?"


def clean_minutes(v) -> str:
    """A count of minutes as calendar.js writes it (a whole number from 0
    to ROW_MINUTES), else ?."""
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= ROW_MINUTES:
        return "?"
    return str(v)


def clean_name(text) -> str:
    """A calendar account's name as calendar.js writes it: x@<type>, or
    only its length; anything else becomes <name>."""
    t = str(text or "")
    if re.fullmatch(r"x@(webmail|edu|gov|com|org|net|other|none)|<name, \d+ characters>", t):
        return t
    return "<name>"


def number(v) -> str:
    return str(int(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else "?"


def yes_no(v) -> str:
    return "yes" if v is True else "no" if v is False else "unreadable"


def personal(text) -> str:
    """Real content for --show-personal: one line, cut to PERSONAL_CHARS."""
    t = " ".join(str(text if text is not None else "").split())
    return '"' + (t if len(t) <= PERSONAL_CHARS else t[:PERSONAL_CHARS - 3] + "...") + '"'


# ── where the run started ─────────────────────────────────────────────

def console_owner(path: str = "/dev/console") -> str:
    """Who is logged in at the Mac's screen: "this user", "another user",
    "nobody" (the login window) or "unknown". The console device belongs to
    that person, and to root at the login window."""
    try:
        uid = os.stat(path).st_uid
    except OSError:
        return "unknown"
    if uid == 0:
        return "nobody"
    return "this user" if uid == os.getuid() else "another user"


def session_facts(env=None, console: str | None = None) -> dict:
    """Where the probe was started, from the environment: an SSH session or
    an app (the bundle id macOS gives what an app starts), and who is at the
    screen. macOS gives a permission to that app, never to the probe."""
    env = os.environ if env is None else env
    ssh = any(env.get(k) for k in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"))
    bundle = "" if ssh else str(env.get("__CFBundleIdentifier") or "")
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,100}", bundle):
        bundle = ""
    app = KNOWN_APPS.get(bundle) or bundle
    if not app and not ssh:
        term = str(env.get("TERM_PROGRAM") or "")
        app = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm"}.get(term, "")
    return {"ssh": ssh, "bundle": bundle, "app": app,
            "multiplexer": bool(env.get("TMUX") or env.get("STY")),
            "console": console_owner() if console is None else console}


def holder(session: dict) -> str:
    if session.get("ssh"):
        return f"the SSH server's helper ({SSH_HELPER})"
    app, bundle = session.get("app") or "", session.get("bundle") or ""
    if not app:
        return "the app this was started in (its name is not in the environment)"
    return app + (f" ({bundle})" if bundle and bundle != app else "")


def session_lines(session: dict, ask: bool) -> list:
    out = ["", "Where this run started, and who holds the permissions"]
    if session.get("ssh"):
        out.append(f"[P1] started from: an SSH session. macOS takes {holder(session)} as the asker; "
                   "a prompt shows on the Mac's screen, not in the SSH session.")
    else:
        out.append(f"[P1] started from: {holder(session)}. macOS gives each permission to that app, "
                   "not to the probe"
                   + ("; inside tmux or screen it may name the app that started them."
                      if session.get("multiplexer") else "."))
    out.append(f"[P2] logged in at this Mac's screen: {session.get('console', 'unknown')}")
    out.append("[P3] this run may raise a prompt: "
               + ("yes" if ask else "no (it reads only what was allowed before)"
                  + ("; an SSH session, and --allow-prompts changes that" if session.get("ssh") else "")))
    return out


def prompt_summary_lines(session: dict, req: dict | None, mail_read: dict | None, mail_before: str,
                         only: str | None) -> list:
    """Which prompts this run raised, as far as the timings tell."""
    parts = []
    if only in (None, "calendar"):
        if not isinstance(req, dict) or "before" not in req:
            parts.append("Calendars: not known")
        elif req.get("asked") is False:
            parts.append("Calendars: not asked")
        else:
            before = (req.get("before") or {}).get("state") or ""
            parts.append("Calendars: " + prompt_note(float(req.get("seconds") or 0), before))
    if only in (None, "mail"):
        first = (mail_read or {}).get("first_event") if isinstance(mail_read, dict) else None
        if not isinstance(first, dict):
            parts.append("Automation of Mail: not asked (no Apple event went to Mail)")
        else:
            parts.append("Automation of Mail: " + prompt_note(float(first.get("seconds") or 0), mail_before))
    bundle = session.get("bundle") or "<the app's bundle id>"
    nobody = (" Nobody is logged in at the screen, so no prompt could be seen or answered."
              if session.get("console") == "nobody" else "")
    return ["", f"[P4] prompts in this run: {'; '.join(parts)}. Asker: {holder(session)}.{nobody}",
            "[P5] to see or take back a permission: System Settings > Privacy & Security > Calendars, "
            f"and > Automation; or tccutil reset Calendar {bundle} and tccutil reset AppleEvents {bundle}"]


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


def calendar_lines(req: dict | None, req_err: str, read: dict | None, read_err: str,
                   show: bool = False) -> list:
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
        if req.get("asked") is False:
            out.append("[C2] request: not made (this run raises no prompt)")
            out.append(f"[C3] permission after: {after.get('state') or err(after.get('error'))} "
                       f"({after.get('code', '?')})")
            req = {}
        cb = req.get("callback") or {}
        how = (f"answered {'granted' if cb.get('granted') else 'not granted'}"
               + (f" ({mask_text(cb['error'])})" if cb.get("error") else "")
               if cb.get("called", True) is not False else "its answer never came back to the script")
        line = (f"[C2] request: {req.get('api', '?')}, {how}, in {secs(req.get('seconds'))}; "
                f"{prompt_note(float(req.get('seconds') or 0), b_state)}")
        if req.get("error"):
            line += f"; {err(req['error'])}"
        if req:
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
    for i, src in enumerate([x for x in read.get("sources") or [] if isinstance(x, dict)], 1):
        line = (f"  [C4 s{i}] account: {mask_text(src.get('kind', 'unknown'))}, {clean_name(src.get('name'))}, "
                f"{plural(src.get('calendars'), 'calendar')}")
        if show and isinstance(src.get("personal"), dict):
            names = ", ".join(personal(c) for c in src["personal"].get("calendars") or [])
            line += f"; {personal(src['personal'].get('name'))}: {names}"
        out.append(line)
    for key, label, part in (("C5", "one day", read.get("day")), ("C6", "30 days", read.get("month"))):
        part = part or {}
        if part.get("error"):
            out.append(f"[{key}] {label}: could not be read in {secs(part.get('seconds'))}: {err(part['error'])}")
        else:
            out.append(f"[{key}] {label}: {plural(part.get('count', 0), 'event')} in {secs(part.get('seconds'))}")
        if key == "C5":
            out += day_row_lines(read.get("day_rows"), show)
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


def day_row_lines(rows, show: bool) -> list:
    out = []
    for i, row in enumerate([x for x in rows or [] if isinstance(x, dict)], 1):
        people = row.get("attendees")
        seen = ("unreadable" if row.get("attendees_readable") is False
                else "none on it" if people is None else f"yes ({number(people)})")
        if show:
            when = f"{clean_minute(row.get('start'))} to {clean_minute(row.get('end'))}"
        else:
            # No clock time: an all-day event starts at midnight, so it has
            # no offset, and the others count from the first timed event.
            # The same holds for an event that starts at midnight or lasts
            # a day or longer without the all-day flag.
            when = f"lasts {clean_minutes(row.get('length_min'))} min, " + (
                "no offset (all-day)" if row.get("all_day") is True else
                "no offset (it starts with the day or lasts a day or longer)"
                if row.get("day_bound") is True else
                f"starts {clean_minutes(row.get('offset_min'))} min after the day's first timed event")
        line = (f"  [C5 #{i}] {when}, "
                f"all-day {yes_no(row.get('all_day'))}, attendees exposed: {seen}, organizer exposed: "
                f"{yes_no(row.get('organizer'))}, calendar {number(row.get('calendar'))} "
                f"({mask_text(row.get('calendar_kind', 'unknown'))})")
        if show and isinstance(row.get("personal"), dict):
            line += f"; {personal(row['personal'].get('title'))} in {personal(row['personal'].get('calendar'))}"
        out.append(line)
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
               samples: bool, show: bool = False, opened: str = "") -> list:
    out = ["", "Mail (Mail.app scripting)"]
    if status is None:
        out.append(f"[M1] status did not run: {status_err}")
    else:
        running = status.get("running") or {}
        out.append(f"[M1] Mail running: {'yes' if running.get('value') is True else 'no'}"
                   + (f" ({err(running.get('error'))})" if running.get("ok") is False else "")
                   + (f"; {opened}" if opened else ""))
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
    chosen = read.get("account_chosen")
    if chosen and not 1 <= int(chosen) <= len(accounts):
        out.append(f"[M5] --account {int(chosen)}: Mail has no account with that number, so no "
                   "mailbox was read")
    for i, a in enumerate(accounts, 1):
        out += account_lines(i, a, samples, show)
    return out


def account_lines(i: int, a: dict, samples: bool, show: bool = False) -> list:
    tag = f"a{i}"
    own = ", ".join(clean_sender(x) for x in a.get("addresses") or []) or "no address"
    head = (f"account {i} ({mask_text(a.get('kind', 'other'))}; {own}"
            + (", turned off in Mail" if a.get("enabled") is False else "") + ")")
    if show and isinstance(a.get("personal"), dict):
        head += (f" {personal(a['personal'].get('name'))}: "
                 + ", ".join(personal(x) for x in a["personal"].get("addresses") or []))
    if a.get("listed_only"):
        return [head + ": listed only (another account was chosen with --account)"]
    out = [head]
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
               f"has attachments {share(f.get('attachments'))}; "
               + (f"body readable {share(f.get('body'))} (bodies in {secs(box.get('body_seconds'))})"
                  if box.get("bodies_read") else "body and raw source not read (--read-bodies reads them)")
               + f"; mailbox {share(f.get('mailbox'))}; "
               f"size {share(f.get('size'))}; Mail's own id {share(f.get('mail_id'))}")
    headers = box.get("headers") or {}
    n = box.get("read", 0)
    shown = ", ".join(f"{h} {int(c)} of {n}" for h, c in headers.items())
    props = box.get("thread_properties") if isinstance(box.get("thread_properties"), dict) else {}
    exposed = [mask_text(k) for k, v in props.items() if v is True]
    asked = ", ".join(mask_text(k) for k in props) or "none"
    out.append(f"  [M9 {tag}] thread or conversation id on a message: "
               + (f"exposed as {', '.join(exposed)}" if exposed
                  else f"none exposed (asked for: {asked})")
               + f"; raw headers readable {share(f.get('all_headers'))}, raw source readable "
               f"{share(f.get('source'))}; headers present: {shown or 'none'}")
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
    for k, row in enumerate([x for x in box.get("rows") or [] if isinstance(x, dict)], 1):
        received = clean_minute(row.get("received")) if show else clean_hour(row.get("received"))
        line = (f"  [M15 {tag} #{k}] {received}, from {clean_sender(row.get('from'))}, "
                f"subject {plural(row.get('subject_chars'), 'character')}, Message-ID "
                f"{yes_no(row.get('message_id'))}, References {yes_no(row.get('references'))}, "
                f"In-Reply-To {yes_no(row.get('in_reply_to'))}, Thread-Index "
                f"{yes_no(row.get('thread_index'))}, read {yes_no(row.get('read'))}, mailbox "
                f"{mask_text(row.get('mailbox_role', '?'))}")
        if show and isinstance(row.get("personal"), dict):
            mine = row["personal"]
            line += (f"; from {personal(mine.get('from'))}, subject {personal(mine.get('subject'))}, "
                     f"mailbox {personal(mine.get('mailbox'))}, id {personal(mine.get('message_id'))}")
        out.append(line)
    if "read_state_unchanged" in box:
        out.append(f"  [M16 {tag}] read state after the probe's reads: unchanged on "
                   f"{number(box.get('read_state_unchanged'))} of {box.get('read', 0)}")
    if samples:
        rows = box.get("samples") or []
        shown = "; ".join(f"\"{clean_sample_text(s.get('subject'))}\" from {clean_sender(s.get('from'))}"
                          for s in rows if isinstance(s, dict))
        out.append(f"  [M11 {tag}] samples (subjects cut to 3 characters): {shown or 'none'}")
    return out


def dictionary_lines(run=run_tool, apps=MAIL_APPS, includes: str = SDEF_INCLUDES) -> list:
    """Mail's scripting dictionary: no Apple event, no prompt. Read with
    sdef from the app bundle; where sdef does not run (it needs Xcode),
    from the dictionary file inside the bundle, and [M12] then says so."""
    last = ""
    for app in apps:
        r = run("sdef", [app], TIMEOUTS["sdef"])
        if r.rc == 0 and r.out.strip():
            return parse_dictionary(r.out)
        last = r.err or f"sdef exited {r.rc}"
    for app in apps:
        try:
            text = (Path(app) / SDEF_IN_BUNDLE).read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        why = mask_text(last)
        return parse_dictionary(text, source="the file in Mail's bundle, since sdef did not run: "
                                + (why if len(why) <= SDEF_WHY_CHARS else why[:SDEF_WHY_CHARS - 3] + "..."),
                                includes=includes)
    return [f"[M12] Mail's dictionary could not be read: {mask_text(last)}"]


def included_commands(href: str, includes: str) -> set | None:
    """The command names of a dictionary file that Mail's own file
    includes (sdef puts them in; the file alone does not hold them): only
    a file in macOS's own folder of standard dictionaries is read. None
    when it is another file or it cannot be read."""
    m = re.fullmatch(r"file://(?:localhost)?/System/Library/ScriptingDefinitions/([A-Za-z0-9_-]+\.sdef)",
                     href or "")
    if not m:
        return None
    try:
        root = ET.fromstring((Path(includes) / m.group(1)).read_text(encoding="utf-8"))
    except (OSError, ValueError, ET.ParseError):
        return None
    return {c.get("name", "") for c in root.iter("command") if c.get("name")}


def parse_dictionary(xml_text: str, source: str = "", includes: str = SDEF_INCLUDES) -> list:
    """The [M12] to [M14] lines from a dictionary's XML. `source` names
    where the text came from when it was not sdef: the files it includes
    are then read here, from `includes`, and [M12] says that every
    command of an included file is listed (an include may name a part of
    its file, which sdef follows and this reader does not)."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        return [f"[M12] Mail's dictionary could not be parsed: {mask_text(e)}"]
    extra, missed = {}, 0
    if source:
        for suite in root.iter("suite"):
            for inc in suite.iter(XINCLUDE):
                got = included_commands(inc.get("href", ""), includes)
                if got is None:
                    missed += 1
                else:
                    extra.setdefault(suite.get("name", "?"), set()).update(got)
    suites = []
    for suite in root.iter("suite"):
        names = sorted({c.get("name", "") for c in suite.iter("command") if c.get("name")}
                       | extra.get(suite.get("name", "?"), set()))
        if names:
            marked = [n + ("*" if n.lower() in CHANGES_MAIL else "") for n in names]
            suites.append(f"{suite.get('name', '?')}: {', '.join(marked)}")
    props = {}
    for tag in ("class", "class-extension"):
        for cls in root.iter(tag):
            name = cls.get("name") or cls.get("extends") or ""
            if name in ("message", "outgoing message"):
                props.setdefault(name, set()).update(p.get("name", "") for p in cls.iter("property"))
    where = ""
    if source:
        where = f" (read from {source}" + (
            "; every command of a file it includes is listed, also where the include names only "
            "a part of that file" if extra else "") + (
            f"; {plural(missed, 'included file')} could not be read, so its commands are not listed"
            if missed else "") + ")"
    out = [f"[M12] Mail's dictionary{where}, its commands (none run; * changes something): "
           + ("; ".join(suites) or "none found")]
    for name in ("message", "outgoing message"):
        if name in props:
            article = "an" if name[0] in "aeiou" else "a"
            out.append(f"[M13] properties of {article} {name} in the dictionary: "
                       f"{', '.join(sorted(p for p in props[name] if p))}")
    out.append("[M14] draft creation: not tested (reads only); see [M12] for make, save, reply and send")
    return out


def open_mail(run=run_tool, wait: float = MAIL_START_WAIT, sleep=time.sleep) -> tuple[dict | None, str]:
    """Start Mail in the background (the person said yes) and wait until it
    runs: (the new status answer or None, what happened, for [M1])."""
    t0 = time.monotonic()
    r = run("open", OPEN_MAIL_ARGS, TIMEOUTS["open"])
    if r.rc != 0:
        return None, "the probe could not open it: " + mask_text(r.err or f"open exited {r.rc}")
    waited = 0.0
    while True:
        status, _ = jxa("mail", {"step": "status"}, TIMEOUTS["mail-status"], run)
        if status and (status.get("running") or {}).get("value") is True:
            return status, (f"opened by the probe on your word, running after "
                            f"{secs(time.monotonic() - t0)}; it stays open")
        if waited >= wait:
            return status, f"opened by the probe on your word, but not running after {wait:.0f} s"
        sleep(1.0)
        waited += 1.0


def build_report(run=run_tool, samples: bool = False, only: str | None = None,
                 today: str | None = None, show: bool = False, account: int | None = None,
                 bodies: bool = False, ask: bool | None = None, session: dict | None = None,
                 may_open_mail=None) -> str:
    """The report. `ask` None means: prompts are allowed unless this is an
    SSH session. `may_open_mail` is None (never open Mail), True, or a
    function called only when Mail is not running, which returns the
    person's answer."""
    when = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    session = session_facts() if session is None else session
    if ask is None:
        ask = not session.get("ssh")
    if show:
        second = ("PERSONAL CONTENT ON (--show-personal): real names, addresses, subjects and titles "
                  "below, and times to the minute, for your own screen. DO NOT PASTE THIS REPORT.")
    else:
        second = ("Counts, yes/no answers, timings and macOS's error texts; one row per message and "
                  "per event of today; a message's time as its date and hour, an event's as its "
                  "length and its offset from the day's first timed event; addresses as "
                  "x@<domain type>; no name, subject, title, clock time of an event or "
                  "message text" + (". Samples on: titles and subjects cut to 3 characters."
                                    if samples else "."))
    lines = [f"Tacitus Mac accounts probe v{PROBE_VERSION}, {when} (reads only)", second]
    lines += system_lines(run)
    lines += session_lines(session, ask)
    opts = {"step": "read", "samples": bool(samples), "personal": bool(show), "bodies": bool(bodies),
            "ask": bool(ask)}
    if account:
        opts["account"] = int(account)
    req = mail_read = None
    mail_before = ""
    if only in (None, "calendar"):
        req, req_err = jxa("calendar", {"step": "request", "ask": bool(ask)},
                           TIMEOUTS["calendar-request"], run)
        read, read_err = jxa("calendar", opts, TIMEOUTS["calendar-read"], run)
        lines += calendar_lines(req, req_err, read, read_err, show)
        lines += calendar_static_lines()
        if samples:
            lines += calendar_sample_lines(read)
    if only in (None, "mail"):
        status, status_err = jxa("mail", {"step": "status"}, TIMEOUTS["mail-status"], run)
        opened = ""
        if status and (status.get("running") or {}).get("value") is not True and may_open_mail:
            if may_open_mail is True or may_open_mail():
                again, opened = open_mail(run)
                status = again or status
            else:
                opened = "you said no, so the probe did not open it"
        mail_read, read_err = jxa("mail", opts, TIMEOUTS["mail-read"], run)
        mail_before = (((mail_read or {}).get("automation_before") or {}).get("state")
                       or ((status or {}).get("automation") or {}).get("state") or "")
        lines += mail_lines(status, status_err, mail_read, read_err, samples, show, opened)
        lines += dictionary_lines(run)
    lines += prompt_summary_lines(session, req, mail_read, mail_before, only)
    return "\n".join(lines) + "\n"


def write_private(path: Path, text: str) -> None:
    """Write the report for its owner only (mode 600), and never through a
    symbolic link at the name: a report can hold personal content."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def ask_to_open_mail() -> bool:
    """The typed answer to "open Mail?"; no answer is no."""
    sys.stderr.write("Mail is not running, so the probe can read no mail. Open Mail now? It will check "
                     "for new mail as it always does. [y/N] ")
    sys.stderr.flush()
    try:
        return input().strip().lower() in ("y", "yes")
    except EOFError:
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only probe of what this Mac's own mail and "
                                             "calendar accounts let Tacitus read (issue #520).")
    ap.add_argument("--out", help="also write the report to this file")
    ap.add_argument("--only", choices=("mail", "calendar"), help="probe only mail or only calendars")
    ap.add_argument("--account", type=int, metavar="N",
                    help="read the mailboxes and messages of Mail's account N only (the numbers are "
                         "in the report); the other accounts are only listed")
    ap.add_argument("--read-bodies", action="store_true",
                    help="also read the text and raw source of the ten messages (slow on large mail)")
    ap.add_argument("--open-mail", action="store_true",
                    help="open Mail when it is not running (without this the probe asks in a "
                         "terminal, and never opens it otherwise)")
    ap.add_argument("--allow-prompts", action="store_true",
                    help="in an SSH session, let macOS raise its prompts (they show on the Mac's screen)")
    ap.add_argument("--no-prompts", action="store_true",
                    help="raise no prompt: read only what was allowed before")
    ap.add_argument("--show-samples", action="store_true",
                    help="add a few samples: subjects and titles cut to 3 characters, senders as x@<type>")
    ap.add_argument("--show-personal", action="store_true",
                    help="show the real names, addresses, subjects and titles and the times to the "
                         "minute, for your own screen; do not paste that report")
    a = ap.parse_args(argv)
    if platform.system() != "Darwin":
        print("The probe runs on macOS only: it asks Mail and EventKit on this machine.",
              file=sys.stderr)
        return 2
    ask = False if a.no_prompts else True if a.allow_prompts else None
    may_open = True if a.open_mail else ask_to_open_mail if sys.stdin.isatty() else None
    report = build_report(samples=a.show_samples, only=a.only, show=a.show_personal,
                          account=a.account, bodies=a.read_bodies, ask=ask, may_open_mail=may_open)
    sys.stdout.write(report)
    if a.out:
        path = Path(a.out).expanduser()
        try:
            write_private(path, report)
        except OSError as e:
            print(f"\n--out: the report was not written to {path}: {e.strerror or e}", file=sys.stderr)
            return 1
        print(f"\n(written to {path})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
