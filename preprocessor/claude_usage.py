#!/usr/bin/env python3
"""Claude plan usage (session window + weekly) for the reply footer and
the `usage` chat command.

Where the numbers come from
---------------------------
Every Claude run the EA starts prints a `rate_limit_event` with the plan's
windows, and the owner processes that read the run save the latest one
(rate_limits.py). The footer and the report are built from that saved
reading alone. Nothing here asks Anthropic for the numbers, and nothing
here reads a login, so every kind of Claude sign-in gives the same answer:

  footer_usage()   the saved reading, with its age when it is old; else
                   an error, and the footer shows the time alone.
  report_usage()   the saved reading when it is under STALE_AFTER_S old;
                   else a one-word Claude run (the `refresh` the bot
                   passes, at most once per REFRESH_RETRY_S), whose stream
                   saves a new reading; else the older reading, with its
                   age; else the error NO_READING.

Whose usage
-----------
The chat bot runs as the owner; the EA's Claude runs as the resident user
(ea-bot), on its own Claude account. The quota the EA consumes is the
resident's, and so are the saved readings: every run the EA starts runs as
the resident. The report names that account: `resident_account()` runs
this same script as the resident (`sudo -n -u ea-bot … --self --account`,
the bot's existing privilege) when the caller is not the resident.

  from claude_usage import footer_usage, report_usage, format_usage_footer

  python3 claude_usage.py                 # report_usage (no refresh run): JSON + footer + report
  python3 claude_usage.py --account       # the login's name and plan only
  python3 claude_usage.py --self --account   # the same, for the user that runs this
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import brand as _brand
    import rate_limits
except ModuleNotFoundError:  # imported as preprocessor.claude_usage
    from preprocessor import brand as _brand
    from preprocessor import rate_limits

RESIDENT_USER = os.environ.get("EA_USAGE_USER", "ea-bot")
DELEGATE_TIMEOUT_S = 25

# The report uses a saved reading younger than this as it is.
STALE_AFTER_S = 30 * 60
# The footer names a reading's age once it is older than this.
SHOW_AGE_AFTER_S = 10 * 60
# The `usage` command starts a refresh run at most this often.
REFRESH_RETRY_S = 5 * 60
# The "error" of an install with no saved reading.
NO_READING = "no usage reading yet"


def _home() -> Path:
    """The invoking user's home from passwd, not $HOME: under sudo -u the
    environment can still carry the caller's HOME."""
    try:
        return Path(pwd.getpwuid(os.geteuid()).pw_dir)
    except KeyError:
        return Path.home()


ACCOUNT_FILE = _home() / ".claude.json"


def _current_user() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return ""


def _resident_home() -> Path | None:
    try:
        return Path(pwd.getpwnam(RESIDENT_USER).pw_dir)
    except KeyError:
        return None


def _plan() -> str:
    """The plan of this user's Claude login, by the program's own word."""
    near = _home() / ".local" / "bin" / "claude"
    r = subprocess.run([shutil.which("claude") or str(near), "auth", "status"], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=10, cwd="/")
    return str(json.loads(r.stdout).get("subscriptionType") or "")


def account_info() -> dict:
    """{"account": email, "plan": subscription type} for this user's Claude
    login, each "" when unknown. Best-effort; never raises."""
    email = plan = ""
    try:
        acct = json.loads(ACCOUNT_FILE.read_text()).get("oauthAccount") or {}
        email = acct.get("emailAddress") or ""
    except Exception:
        pass
    try:
        plan = _plan()
    except Exception:
        pass
    return {"account": email, "plan": plan}


def should_delegate(current_user: str, resident_home) -> bool:
    """Run as the resident when this is not the resident's process (and
    the resident exists on this host)."""
    return current_user != RESIDENT_USER and resident_home is not None


def _resident_cmd(*args: str) -> list[str]:
    """This script, run as the resident with `args`: the resident's own
    interpreter (the bare python3 on a macOS host can be an old one)."""
    home = _resident_home()
    script = (home / "ea-system" / "preprocessor" / "claude_usage.py") if home else None
    if script is None or not script.exists():
        script = Path(__file__).resolve()
    py = (home / "ea-system" / ".venv" / "bin" / "python3") if home else None
    py = str(py) if py is not None and py.exists() else "python3"
    return ["sudo", "-n", "-u", RESIDENT_USER, py, str(script), *args]


def resident_account() -> dict:
    """{"account", "plan"} of the Claude login the EA runs on, read as the
    resident when this process is not the resident. No API call. Empty
    values when unknown; never raises."""
    if not should_delegate(_current_user(), _resident_home()):
        return account_info()
    try:
        # From /, which the resident can always enter.
        r = subprocess.run(_resident_cmd("--self", "--account", "--json"), capture_output=True,
                           text=True, timeout=DELEGATE_TIMEOUT_S, cwd="/")
        data = json.loads(r.stdout) if r.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"account": str(data.get("account") or "")[:200], "plan": str(data.get("plan") or "")[:60]}


# ── the saved reading ───────────────────────────────────────────────

# The two windows the footer shows, and the keys they fill.
_MAIN_WINDOWS = {"five_hour": ("session_percent_used", "session_reset"),
                 "seven_day": ("daily_percent_used", "daily_reset")}
_REFRESH_MEMO: dict = {}
_MEMO_LOCK = threading.Lock()


def _parse_time(iso_str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(iso_str))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def usage_from_snapshot(entry: dict, now: datetime | None = None) -> dict:
    """The footer's and the report's shape, from a saved reading
    (rate_limits.load):
      session_percent_used, session_reset   the 5-hour window: 0-100, ISO time
      daily_percent_used, daily_reset       the 7-day window
      error        None
      age_s        the reading's age in seconds
      ended        names of the main windows that reset since the reading
                   (their percentage is unknown now, so it is None)
      other_windows [{"name", "percent_used", "resets_at", "status"}]
      limited      True when the reading said the plan's limit is reached
    """
    now = now or datetime.now(timezone.utc)
    out = {"session_percent_used": None, "session_reset": "",
           "daily_percent_used": None, "daily_reset": "",
           "error": None, "age_s": int(rate_limits.age_seconds(entry, now) or 0),
           "ended": [], "other_windows": [], "limited": False}
    for name, w in entry.get("windows", {}).items():
        reset = w.get("resets_at") or ""
        when = _parse_time(reset) if reset else None
        ended = when is not None and when <= now
        if w.get("status") == "rejected" and not ended:
            out["limited"] = True
        if name in _MAIN_WINDOWS:
            pct_key, reset_key = _MAIN_WINDOWS[name]
            out[reset_key] = reset
            if ended:
                out["ended"].append(name)
            else:
                out[pct_key] = w["percent_used"]
        elif not ended:
            out["other_windows"].append({"name": name, "percent_used": w["percent_used"],
                                         "resets_at": reset, "status": w.get("status") or ""})
    if not any(w.get("status") for w in entry.get("windows", {}).values()) \
            and entry.get("status") == "rejected" and not out["ended"]:
        out["limited"] = True
    return out


def _may_start(memo: dict, gap_s: float) -> bool:
    """True, and the time noted, when nothing was started from `memo` in
    the last `gap_s` seconds."""
    with _MEMO_LOCK:
        t = time.monotonic()
        last = memo.get("at")
        if last is not None and t - last < gap_s:
            return False
        memo["at"] = t
        return True


def footer_usage(*, path=None, now: datetime | None = None) -> dict:
    """The usage a reply footer shows, with no API call: the saved reading,
    with its age; else {"error"}. Never raises."""
    try:
        snap = rate_limits.load(path=path)
        return usage_from_snapshot(snap, now) if snap is not None else {"error": NO_READING}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e) or "usage failed"}


def report_usage(*, refresh=None, account_lookup=None, path=None,
                 now: datetime | None = None, memo: dict | None = None) -> dict:
    """The usage the `usage` command reports. In order: the saved reading
    when it is fresh; a refresh run (`refresh`, a callable that starts a
    one-word Claude run whose stream saves a new reading; at most once per
    REFRESH_RETRY_S, and only here, since it spends quota); the older
    reading, with its age; else {"error"}. A reading gets the login's name
    and plan from `account_lookup` (resident_account by default). Never
    raises."""
    try:
        memo = _REFRESH_MEMO if memo is None else memo
        snap = rate_limits.load(path=path)
        age = rate_limits.age_seconds(snap, now)
        if refresh is not None and (age is None or age > STALE_AFTER_S) \
                and _may_start(memo, REFRESH_RETRY_S):
            try:
                refresh()
            except Exception:  # noqa: BLE001
                pass
            snap = rate_limits.load(path=path) or snap
        if snap is None:
            return {"error": NO_READING}
        out = usage_from_snapshot(snap, now)
        try:
            out.update((account_lookup or resident_account)() or {})
        except Exception:  # noqa: BLE001
            pass
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": str(e) or "usage failed"}


def format_age(seconds) -> str:
    """'just now', '12m ago', '3h ago', '3h 20m ago' or '2d ago'."""
    try:
        s = max(0, int(seconds))
    except (TypeError, ValueError):
        return "a while ago"
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60}m ago"
    if s < 86400:
        h, m = divmod(s // 60, 60)
        return f"{h}h {m}m ago" if m and h < 6 else f"{h}h ago"
    return f"{s // 86400}d ago"


def _relative_time(iso_str: str, now: datetime | None = None) -> str:
    """Convert ISO timestamp to relative string like '3h 12m' or '2d 4h'."""
    try:
        reset = datetime.fromisoformat(iso_str)
        now = now or datetime.now(timezone.utc)
        delta = reset - now
        total_sec = int(delta.total_seconds())

        if total_sec <= 0:
            return "now"

        hours, remainder = divmod(total_sec, 3600)
        minutes = remainder // 60

        days, rem_hours = divmod(hours, 24)
        if days > 0:
            if rem_hours > 0:
                return f"{days}d {rem_hours}h"
            return f"{days}d"

        if hours > 0:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"
    except Exception:
        return "unknown"


def _absolute_time(iso_str: str, now: datetime | None = None) -> str:
    """Convert ISO timestamp to local time like '6:30 PM' (with the weekday
    when it is not today)."""
    try:
        reset = datetime.fromisoformat(iso_str).astimezone()
        today = (now.astimezone(reset.tzinfo) if now else datetime.now(reset.tzinfo)).date()
        clock = reset.strftime("%-I:%M %p")
        if reset.date() == today:
            return clock
        return f"{reset.strftime('%a')} {clock}"
    except Exception:
        return ""


def _window_label(name: str) -> str:
    """A plain label for a window name the report does not know by heart."""
    known = {"five_hour": "Session (5h rolling)", "seven_day": "Weekly (7d rolling)",
             "seven_day_opus": "Weekly, Opus models", "seven_day_sonnet": "Weekly, Sonnet models"}
    return known.get(name) or name.replace("_", " ").capitalize()


def format_usage_footer(usage: dict, elapsed_sec: float, label: str = "EA",
                        now: datetime | None = None) -> str:
    """Format usage into a chat footer line; `label` names the lane
    ("EA resident" for the resident pane). `usage` is this module's shape
    for any provider (turn_usage.py gives Codex's in it); `now` pins the
    clock the reset times count from.

    Returns e.g.:
      '\n\n---\n_EA: 45s · 10% session (resets in 3h 12m) · 12% weekly (resets in 2d 4h)_'
    A saved reading older than SHOW_AGE_AFTER_S adds its age
    ('· checked 2h ago'). On error, or with no window to show, just the
    elapsed time.
    """
    base = f"{label}: {elapsed_sec:.0f}s"

    if usage.get("error"):
        return f"\n\n---\n_{base}_"

    parts = [base]

    sess = usage.get("session_percent_used")
    if sess is not None:
        reset = usage.get("session_reset") or ""
        parts.append(f"{sess:.0f}% session" + (f" (resets in {_relative_time(reset, now)})" if reset else ""))

    weekly = usage.get("daily_percent_used")
    if weekly is not None:
        reset = usage.get("daily_reset") or ""
        parts.append(f"{weekly:.0f}% weekly" + (f" (resets in {_relative_time(reset, now)})" if reset else ""))

    age = usage.get("age_s")
    if len(parts) > 1 and isinstance(age, (int, float)) and age > SHOW_AGE_AFTER_S:
        parts.append(f"checked {format_age(age)}")

    return f"\n\n---\n_{' · '.join(parts)}_"


def _report_window(name: str, pct, reset: str, now: datetime | None = None) -> str:
    line = f"*{_window_label(name)}:* {pct:.0f}% used"
    if reset:
        line += f" · resets {_absolute_time(reset, now)} (in {_relative_time(reset, now)})"
    return line


def format_usage_report(usage: dict) -> str:
    """Format a detailed usage report for the 'usage' chat command. Names
    the account, so a number that looks wrong can be checked against the
    right Claude login, and says how old a saved reading is."""
    if usage.get("error") == NO_READING:
        return ("There is no Claude usage to show yet. The numbers come with Claude's "
                "answers, so ask again after its next one.")
    if usage.get("error"):
        return f":warning: I could not read the Claude usage: {usage['error']}"

    lines = [":bar_chart: *Claude Usage*", ""]

    who = usage.get("account") or ""
    plan = usage.get("plan") or ""
    if who or plan:
        label = who + (f" ({plan})" if plan else "")
        lines.append(f"*Account:* {label} · the login {_brand.assistant()} runs on")
    else:
        lines.append(f"*Account:* the Claude login {_brand.assistant()} runs on")

    ended = usage.get("ended") or []
    for name, (pct_key, reset_key) in _MAIN_WINDOWS.items():
        pct = usage.get(pct_key)
        reset = usage.get(reset_key) or ""
        if pct is not None:
            lines.append(_report_window(name, pct, reset))
        elif name in ended:
            lines.append(f"*{_window_label(name)}:* it reset at {_absolute_time(reset)}. "
                         "No newer reading yet.")

    for w in usage.get("other_windows") or []:
        lines.append(_report_window(w["name"], w["percent_used"], w.get("resets_at") or ""))

    if usage.get("limited"):
        lines.append(":warning: The plan's limit is reached. Claude cannot answer until it resets.")

    lines += ["", f"_From {_brand.assistant()}'s last Claude run, {format_age(usage.get('age_s'))}_"]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Claude plan usage")
    ap.add_argument("--self", dest="self_only", action="store_true",
                    help="name the login of the user that runs this, not the resident's")
    ap.add_argument("--account", action="store_true",
                    help="only the login's name and plan (no API call)")
    ap.add_argument("--json", action="store_true", help="JSON only")
    a = ap.parse_args()
    lookup = account_info if a.self_only else resident_account
    if a.account:
        print(json.dumps(lookup()))
        return 0
    # The report's own order, with no refresh run (a refresh spends quota;
    # only the chat command starts one).
    usage = report_usage(account_lookup=lookup)
    if a.json:
        print(json.dumps(usage))
        return 0 if not usage.get("error") else 1
    print(json.dumps(usage, indent=2))
    print()
    print("Footer:", format_usage_footer(usage, 12.3))
    print()
    print("Report:")
    print(format_usage_report(usage))
    return 0


if __name__ == "__main__":
    sys.exit(main())
