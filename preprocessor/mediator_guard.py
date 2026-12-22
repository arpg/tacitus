#!/usr/bin/env python3
"""mediator_guard: is the mail mediator's guard on owner files in effect on
the running unit? Read-only; run as the owner, on Linux.

deploy/mediator-sandbox.sh keeps what owner processes outside the
mediator's sandbox trust (its PRIVATE_READONLY list, in the owner-private
directory) read-only to the mediator two ways:

  * a read-only mount of each name. A mount sits on the file it was made
    on. Owner processes rewrite these files by rename
    (owner_trust.write_owner_file), the kernel drops every mount on a file
    that a rename replaces, and the new file is writable to the mediator
    until the unit restarts (#925). A name that did not exist when the unit
    started has no mount at all;
  * the AppArmor profile ea-mail-mediator, where AppArmor 4 or later runs.
    It refuses a write at each name by its path, so a rewrite changes
    nothing.

This reads both on the running mediator and changes nothing:

  * its AppArmor label (/proc/<pid>/attr/apparmor/current, else
    attr/current): "ea-mail-mediator (enforce)" when the profile holds;
  * each listed name that exists, through the mediator's own mounts:
    access() of the name under /proc/<pid>/root with W_OK is refused
    (EROFS) while a read-only mount covers it and allowed once the mount is
    gone. Two controls make that reading count: the owner-private
    directory itself reads as writable there (else this process does not
    see the mediator's mounts) and the home as read-only (else the unit has
    no sandbox);
  * the profile file the root step wrote, against what the code writes now.

The boundary audit (scripts/boundary-audit.py) and the doctor show the
verdict.

    python3 preprocessor/mediator_guard.py          # the verdict
    python3 preprocessor/mediator_guard.py --json   # what was read
"""
from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX_SH = ROOT / "deploy" / "mediator-sandbox.sh"
UNIT = "ea-mail-mediator"
PROFILE = "ea-mail-mediator"
PROFILE_FILE = Path("/etc/apparmor.d/ea-mail-mediator")
FIX = "sudo bash deploy/harden-permissions.sh"
SHOWN = 4


def _list(key: str, text: str | None) -> list[str]:
    text = SANDBOX_SH.read_text() if text is None else text
    m = re.search(rf'^{key}="([^"]*)"', text, re.M)
    return m.group(1).split() if m else []


def guarded_names(text: str | None = None) -> list[str]:
    """The PRIVATE_READONLY names of deploy/mediator-sandbox.sh."""
    return _list("PRIVATE_READONLY", text)


def hidden_names(text: str | None = None) -> list[str]:
    """The HIDDEN names (credential stores under the home) of the same file."""
    return _list("HIDDEN", text)


def unit_prop(prop: str, unit: str = UNIT) -> str:
    """One property of the unit, '' when there is no systemd or no answer."""
    if not shutil.which("systemctl"):
        return ""
    try:
        return subprocess.run(["systemctl", "show", f"--property={prop}", "--value", unit],
                              capture_output=True, text=True, timeout=15).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def main_pid(unit: str = UNIT) -> int:
    """The unit's main process, 0 when it is not running or no systemd."""
    out = unit_prop("MainPID", unit)
    return int(out) if out.isdigit() else 0


def declared(priv: Path, value: str) -> set[str]:
    """The names under `priv` that the unit's ReadOnlyPaths= value lists."""
    out = set()
    for p in value.split():
        p = p.lstrip("-+")
        if p.startswith(f"{priv}/"):
            out.add(p[len(str(priv)) + 1:])
    return out


def enforced(text: str) -> bool:
    """The AppArmor label `text` confines in enforce mode by the mediator's
    profile: "ea-mail-mediator (enforce)", or a stack of labels with it
    ("ea-mail-mediator//&unconfined (enforce)", as systemd on a GitHub
    runner shows)."""
    name, sep, mode = text.strip().rpartition(" (")
    return bool(sep) and mode == "enforce)" and PROFILE in name.split("//&")


def label(pid: int, proc: Path = Path("/proc")) -> str:
    """The process's AppArmor label with its mode, '' when none is readable."""
    for rel in ("attr/apparmor/current", "attr/current"):
        try:
            return (proc / str(pid) / rel).read_text().strip().rstrip("\x00")
        except OSError:
            continue
    return ""


def _writable_in(proc: Path, pid: int, path: Path) -> bool:
    return os.access(f"{proc}/{pid}/root{path}", os.W_OK)


def inspect(home: Path, pid: int, *, proc: Path = Path("/proc"), names: list[str] | None = None,
            read_only: str | None = None, hidden: list[str] | None = None) -> dict:
    """What the running mediator's guard is: its label, whether its mounts
    can be seen from here, each existing guarded name it may write, which
    of those the unit lists as read-only (`read_only`: the unit's
    ReadOnlyPaths= value, read from systemd when None), and each existing
    credential store it may read (`hidden`: the HIDDEN names; a file's
    hiding mount goes with a rewrite as a read-only one does)."""
    names = guarded_names() if names is None else names
    hidden = hidden_names() if hidden is None else hidden
    priv = home / ".ea-private"
    seen = _writable_in(proc, pid, priv)
    sandboxed = not _writable_in(proc, pid, home)
    present = [n for n in names if os.path.lexists(priv / n)]
    writable = [n for n in present if _writable_in(proc, pid, priv / n)] if seen else []
    listed = declared(priv, unit_prop("ReadOnlyPaths") if read_only is None else read_only)
    readable = [n for n in hidden if os.path.lexists(home / n)
                and os.access(f"{proc}/{pid}/root{home / n}", os.R_OK)] if seen else []
    return {"pid": pid, "label": label(pid, proc), "seen": seen, "sandboxed": sandboxed,
            "present": len(present), "writable": writable,
            "unlisted": [n for n in writable if n not in listed], "readable": readable}


def profile_matches(home: Path, path: Path = PROFILE_FILE) -> bool | None:
    """The profile file on disk is the one the code writes for `home` now;
    None when there is no file or the text cannot be made."""
    try:
        on_disk = path.read_text()
    except OSError:
        return None
    try:
        r = subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_profile "$1"', str(SANDBOX_SH), str(home)],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return on_disk == r.stdout if r.returncode == 0 else None


def _names(names: list[str]) -> str:
    more = len(names) - SHOWN
    return ", ".join(names[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def verdict(r: dict, matches: bool | None = None) -> tuple[str, str, str]:
    """(status, detail, fix) for what inspect() read: PASS when the profile
    holds, WARN when the guard rests on mounts alone or is gone."""
    lapsed = r["writable"]
    if enforced(r["label"]):
        if matches is False:
            return ("WARN", f"the mediator runs under {PROFILE}, but {PROFILE_FILE} differs from the "
                            "profile this code writes (an older list)", FIX)
        detail = f"AppArmor profile {PROFILE} in enforce mode: a write at any guarded name is refused by its path"
        if lapsed:
            detail += (f" ({len(lapsed)} of their read-only mounts went with a rewrite: "
                       f"{_names(lapsed)}; the profile covers them)")
        return "PASS", detail, ""
    if not r["sandboxed"]:
        return "WARN", "the mediator runs with no sandbox (its home is writable to it)", FIX
    if not r["seen"]:
        return ("WARN", "could not see the mediator's mounts from here (run this as the owner it runs as)",
                "")
    readable = r.get("readable") or []
    exposed = (f" Credential stores it can read: {_names(readable)}." if readable else "")
    if lapsed:
        unlisted = [n for n in lapsed if n in r.get("unlisted", [])]
        lost = [n for n in lapsed if n not in unlisted]
        parts = []
        if unlisted:
            parts.append(f"{len(unlisted)} the unit does not make read-only (it was written before "
                         f"the list): {_names(unlisted)}")
        if lost:
            parts.append(f"{len(lost)} whose read-only mount is gone (an owner process rewrote the "
                         f"file since the mediator started, or made it after): {_names(lost)}")
        detail = (f"{len(lapsed)} of {r['present']} owner files are writable to the mediator: "
                  + "; ".join(parts) + ". The AppArmor profile, which keeps them read-only by path, "
                  "is not in use." + exposed)
        return "WARN", detail, FIX
    return ("WARN", f"the owner files are read-only to the mediator by mount alone ({r['present']} names); "
                    "an owner process's next rewrite of one lifts its mount until the mediator restarts, "
                    "and the AppArmor profile that would hold them by path is not in use." + exposed, FIX)


def check(home: Path | None = None, pid: int | None = None, *, proc: Path = Path("/proc")) -> tuple[str, str, str] | None:
    """The verdict for the running mediator, or None when there is none
    to judge (not Linux, no unit running)."""
    if not sys.platform.startswith("linux"):
        return None
    pid = main_pid() if pid is None else pid
    if not pid:
        return None
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir) if home is None else home
    r = inspect(home, pid, proc=proc)
    return verdict(r, profile_matches(home) if enforced(r["label"]) else None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Is the mail mediator's guard on owner files in effect?")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    pid = main_pid()
    if not sys.platform.startswith("linux") or not pid:
        print("no running ea-mail-mediator unit to check")
        return 0
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    r = inspect(home, pid)
    status, detail, fix = verdict(r, profile_matches(home) if enforced(r["label"]) else None)
    if a.json:
        print(json.dumps(dict(r, status=status, detail=detail, fix=fix), indent=1))
    else:
        print(f"{status}  {detail}" + (f"\n      fix: {fix}" if fix else ""))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
