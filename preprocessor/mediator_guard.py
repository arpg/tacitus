#!/usr/bin/env python3
"""mediator_guard: is the mail mediator's guard on owner files in effect on
the running unit, and at which level? Read-only; run as the owner, on Linux.

deploy/mediator-sandbox.sh keeps what owner processes outside the
mediator's sandbox trust (its PRIVATE_READONLY list, in the owner-private
directory) read-only to the mediator two ways:

  * a read-only mount of each name. A mount sits on the file it was made
    on. Owner processes rewrite these files by rename
    (owner_trust.write_owner_file), the kernel drops every mount on a file
    that a rename replaces, and the new file is writable to the mediator
    until the unit restarts (#925). A name that did not exist when the unit
    started has no mount at all;
  * the AppArmor profile ea-mail-mediator, where AppArmor 3 or later runs.
    It refuses a write at each name by its path, so a rewrite changes
    nothing.

The mounts are the mediator's own, and two ways lead past them (#941):
another owner process's /proc entry, and the owner's session sockets. The
profile refuses both (a socket by its path); without it the unit's own process list
(PrivatePIDs=, systemd 257 or later) closes the first and a hidden
/run/user most of the second.

So there are two levels. Under the profile the guard holds by path
(PASS). Without it the guard is the mounts (WARN): on a host that can run
the profile the fix is the root step; on a host that cannot (no AppArmor:
Fedora, RHEL) that weaker level is what the host has, and the verdict says
so with the reason and names what is open (#942).

Neither level closes everything, and the verdict says what it leaves
(still_open): the mediator runs as the owner and shares /tmp with the
resident, so a file or socket of the owner's there, in the home or at a
daemon a group of the owner's opens, under a name no list has, stays
reachable; so does a socket with an abstract address unless the profile
on disk carries its rule on those, which the root step writes only where
this host's kernel holds it. A profile without the rule says in a line
of its own which answer the step got. One that says the step got no
answer, and one that says nothing (from before the rule), are a warning
with the root step as the fix. The verdict also says what it rests on:
the profile is read from the file the root step wrote, not from the
kernel, and a mediator that shares the owner's process list can still
signal the owner's other processes.

This reads the running mediator and changes nothing:

  * its AppArmor label (/proc/<pid>/attr/apparmor/current, else
    attr/current): "ea-mail-mediator (enforce)" when the profile holds;
  * each listed name that exists, through the mediator's own mounts:
    access() of the name under /proc/<pid>/root with W_OK is refused
    (EROFS) while a read-only mount covers it and allowed once the mount is
    gone. Two controls make that reading count: the owner-private
    directory itself reads as writable there (else this process does not
    see the mediator's mounts) and the home as read-only (else the unit has
    no sandbox). A listed name that is a socket (the web chat's, which
    root's tailscale serve connects to) is read from the mediator's mount
    table instead: access() says nothing of a socket on a read-only mount,
    and what the mount stops there is a rename of the name away, until the
    bot makes the socket again;
  * whether its process list is its own (its pid namespace against this
    process's), whether /run/user can be entered through its mounts, and
    each control socket of a daemon that acts as root (DAEMON_HIDDEN) that
    answers this account there;
  * the profile file the root step wrote, against what the code writes now,
    and whether it carries the rule on abstract addresses;
  * this host: the systemd version, whether AppArmor can run here, and
    the reason the root step left when it declined the profile.

The boundary audit (scripts/boundary-audit.py) and the doctor show the
verdict; the status light shows the audit's (preprocessor/status_light.py,
the boundary source).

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
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SANDBOX_SH = ROOT / "deploy" / "mediator-sandbox.sh"
UNIT = "ea-mail-mediator"
PROFILE = "ea-mail-mediator"
PROFILE_FILE = Path("/etc/apparmor.d/ea-mail-mediator")
APPARMOR_ENABLED = Path("/sys/module/apparmor/parameters/enabled")
FIX = "sudo bash deploy/harden-permissions.sh"
# Where the root step (mediator_apparmor_install) leaves its reason when
# AppArmor runs here and the step declines the profile for a cause another
# run does not change; MEDIATOR_AA_DECLINED in deploy/mediator-sandbox.sh.
DECLINED_FILE = Path("/etc/ea/mediator-apparmor.declined")
MAX_DECLINED = 1000
SHOWN = 4
PRIVATE_PIDS_SINCE = 257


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


def daemon_paths(text: str | None = None) -> list[str]:
    """The DAEMON_HIDDEN paths: control sockets, and folders of them, of
    daemons that act as root for whoever connects."""
    return _list("DAEMON_HIDDEN", text)


# What a profile says of sockets with an abstract address, and the name
# in deploy/mediator-sandbox.sh of the line that says it: the rule itself;
# the root step asked and this kernel does not hold it; the rule cannot be
# used on this host; the step asked and got no answer; the step had
# nothing to ask with. A profile with none of these is from before the
# rule ("").
ABSTRACT_LINES = {"abstract": "MEDIATOR_AA_ABSTRACT_RULE", "unheld": "MEDIATOR_AA_ABSTRACT_UNHELD",
                  "unusable": "MEDIATOR_AA_ABSTRACT_UNUSABLE", "unanswered": "MEDIATOR_AA_ABSTRACT_UNANSWERED",
                  "unasked": "MEDIATOR_AA_ABSTRACT_UNASKED"}
# What the root step has no answer for yet: the next run of it asks.
ABSTRACT_ASK_AGAIN = ("", "unanswered")


def abstract_line(state: str = "abstract", text: str | None = None) -> str:
    """The profile line for `state` (ABSTRACT_LINES), as
    deploy/mediator-sandbox.sh has it; '' when it has none."""
    text = SANDBOX_SH.read_text() if text is None else text
    m = re.search(rf"^{ABSTRACT_LINES[state]}='([^']*)'", text, re.M)
    return m.group(1) if m else ""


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


def systemd_version(text: str | None = None) -> int:
    """The installed systemd's version (`systemctl --version`), 0 when
    there is none to ask."""
    if text is None:
        if not shutil.which("systemctl"):
            return 0
        try:
            text = subprocess.run(["systemctl", "--version"], capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
    m = re.match(r"\s*systemd\s+(\d+)", text or "")
    return int(m.group(1)) if m else 0


def no_apparmor(enabled: Path = APPARMOR_ENABLED, which=shutil.which) -> str:
    """Why this host cannot run the profile, '' when it can: the reasons
    mediator_apparmor_install (deploy/mediator-sandbox.sh) declines for
    that no run of the root step changes."""
    try:
        on = enabled.read_text().strip() == "Y"
    except OSError:
        on = False
    if not on:
        return "AppArmor is not enabled on this host"
    if not (which("apparmor_parser") or any(os.path.exists(f"{d}/apparmor_parser") for d in ("/sbin", "/usr/sbin"))):
        return "apparmor_parser is not installed (the apparmor package)"
    return ""


def parser_version() -> str:
    """The first line of `apparmor_parser --version`, as the root step
    records it; "" when there is no parser or it gives none."""
    exe = shutil.which("apparmor_parser") or next(
        (f"{d}/apparmor_parser" for d in ("/sbin", "/usr/sbin") if os.path.exists(f"{d}/apparmor_parser")), "")
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.splitlines() or [""])[0].strip()[:200]


def asked_now(home: Path | None = None) -> str:
    """What this code's root step asks of a host, as the step writes it
    beside a reason it keeps (mediator_apparmor_asked in
    deploy/mediator-sandbox.sh: the forms, each form's profile text, the
    code that asks and decides); "" when it cannot be made."""
    try:
        r = subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_asked "$1"', str(SANDBOX_SH),
                            str(Path.home() if home is None else home)],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    word = r.stdout.strip()
    return word if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{64}", word) else ""


def declined(path: Path = DECLINED_FILE, holder: int = 0, kernel: str | None = None,
             parser: str | None = None, asked: str | None = None, home: Path | None = None) -> tuple[str, bool]:
    """(the reason the root step left when it declined the profile on this
    host, whether the kernel and the AppArmor parser it asked are the ones
    here now and what it asked is what this code's step asks); ("", False)
    when there is none. A `parser=` line is compared
    only when this host's parser gives a version now. The `asked=` line is
    compared with `asked` (asked_now(home) when None): a reason from a step
    with another profile text or another list of forms, a reason with no
    such line, and a value this code cannot make all read as not now, so
    the step is the fix again after an update that changes what it asks.
    The file counts only as a regular file that
    `holder` (root) holds and no one else can write, within MAX_DECLINED
    bytes: the mediator runs as the owner, and a reason it could write
    would take the fix out of the verdict. No link is followed. The
    reason is its first line, kept to what prints; a file with no
    `kernel=` line counts as asked under this kernel."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return "", False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != holder or st.st_mode & 0o022 or st.st_size > MAX_DECLINED:
            return "", False
        lines = os.read(fd, MAX_DECLINED).decode("utf-8", errors="replace").splitlines()
    except OSError:
        return "", False
    finally:
        os.close(fd)
    why = "".join(c for c in (lines[0] if lines else "") if c.isprintable()).strip()[:400]
    if not why:
        return "", False
    under = next((ln[len("kernel="):].strip() for ln in lines[1:] if ln.startswith("kernel=")), "")
    now = os.uname().release if kernel is None else kernel
    if under and under != now:
        return why, False
    word = next((ln[len("asked="):].strip() for ln in lines[1:] if ln.startswith("asked=")), "")
    if not word or word != (asked_now(home) if asked is None else asked):
        return why, False
    took = next((ln[len("parser="):].strip() for ln in lines[1:] if ln.startswith("parser=")), "")
    if took:
        here = parser_version() if parser is None else parser
        if here and here != took:
            return why, False
    return why, True


def host(home: Path | None = None) -> dict:
    """What this host offers the sandbox: the systemd version (0 unknown),
    why AppArmor cannot run here ('' when it can), and, where it can, the
    reason the root step left when it declined the profile (`declined`,
    '' when none) with whether this kernel and this parser are the ones
    it asked and this code's step asks the same for `home`
    (`declined_now`)."""
    cannot = no_apparmor()
    why, now = ("", False) if cannot else declined(home=home)
    return {"systemd": systemd_version(), "no_apparmor": cannot, "declined": why, "declined_now": now}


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


def mount_points(pid: int, proc: Path = Path("/proc")) -> set[str] | None:
    """Every mount point in the process's mount table, None when it cannot
    be read."""
    try:
        lines = (proc / str(pid) / "mountinfo").read_text().splitlines()
    except OSError:
        return None
    out = set()
    for ln in lines:
        parts = ln.split()
        if len(parts) > 4:
            out.add(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[4]))
    return out


def _is_socket(path: str | Path) -> bool:
    try:
        return stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False


def daemons_open(pid: int, proc: Path = Path("/proc"), paths: list[str] | None = None) -> list[str]:
    """The daemon control sockets this account may connect to through the
    process's mounts: a listed socket, or a socket in a listed folder. A
    hidden one reads as a node no one may open."""
    out = []
    for p in daemon_paths() if paths is None else paths:
        inside = f"{proc}/{pid}/root{p}"
        try:
            found = [p] if _is_socket(inside) else [f"{p}/{n}" for n in sorted(os.listdir(inside))
                                                    if _is_socket(f"{inside}/{n}")]
        except OSError:
            continue
        out += [f for f in found if os.access(f"{proc}/{pid}/root{f}", os.W_OK)]
    return out


def own_process_list(pid: int, proc: Path = Path("/proc")) -> bool | None:
    """Whether the process has a process list of its own (a pid namespace
    other than this process's); None when that cannot be read."""
    try:
        return os.readlink(f"{proc}/{pid}/ns/pid") != os.readlink(f"{proc}/self/ns/pid")
    except OSError:
        return None


def inspect(home: Path, pid: int, *, proc: Path = Path("/proc"), names: list[str] | None = None,
            read_only: str | None = None, hidden: list[str] | None = None, facts: dict | None = None,
            daemons: list[str] | None = None) -> dict:
    """What the running mediator's guard is: its label, whether its mounts
    can be seen from here, each existing guarded name it may write, which
    of those the unit lists as read-only (`read_only`: the unit's
    ReadOnlyPaths= value, read from systemd when None), each existing
    credential store it may read (`hidden`: the HIDDEN names; a file's
    hiding mount goes with a rewrite as a read-only one does), whether its
    process list is its own, whether /run/user is open to it, the daemon
    control sockets open to it (`daemons`: the DAEMON_HIDDEN paths), and
    this host's `facts` (host() when None). A guarded name that is a socket
    counts as writable when the mediator's mount table has no mount on it."""
    names = guarded_names() if names is None else names
    hidden = hidden_names() if hidden is None else hidden
    # Under the home handed in, as deploy/mediator-sandbox.sh names it for
    # the unit ($OWNER_HOME/.ea-private): the mediator's, not this process's.
    priv = home / ".ea-private"
    seen = _writable_in(proc, pid, priv)
    sandboxed = not _writable_in(proc, pid, home)
    present = [n for n in names if os.path.lexists(priv / n)]
    sockets = {n for n in present if _is_socket(priv / n)}
    mounts = mount_points(pid, proc) if sockets else None
    writable = [n for n in present
                if (mounts is None or str(priv / n) not in mounts if n in sockets
                    else _writable_in(proc, pid, priv / n))] if seen else []
    listed = declared(priv, unit_prop("ReadOnlyPaths") if read_only is None else read_only)
    readable = [n for n in hidden if os.path.lexists(home / n)
                and os.access(f"{proc}/{pid}/root{home / n}", os.R_OK)] if seen else []
    return {"pid": pid, "label": label(pid, proc), "seen": seen, "sandboxed": sandboxed,
            "present": len(present), "writable": writable,
            "unlisted": [n for n in writable if n not in listed], "readable": readable,
            "own_pids": own_process_list(pid, proc),
            "session_open": seen and os.access(f"{proc}/{pid}/root/run/user", os.X_OK),
            "daemons_open": daemons_open(pid, proc, daemons) if seen else [],
            "host": host(home) if facts is None else facts}


def _abi(text: str) -> str:
    m = re.search(r"^abi <abi/([0-9.]+)>,", text, re.M)
    return m.group(1) if m else ""


def profile_abi(path: Path = PROFILE_FILE) -> str:
    """The form of the profile on disk ("4.0", "3.0"), '' with no file."""
    try:
        return _abi(path.read_text())
    except OSError:
        return ""


def _abstract(text: str) -> str:
    lines = {ln.strip() for ln in text.splitlines()}
    for state in ABSTRACT_LINES:
        line = abstract_line(state)
        if line and line in lines:
            return state
    return ""


def profile_abstract(path: Path = PROFILE_FILE) -> str:
    """What the profile on disk says of sockets with an abstract address:
    "abstract" (it carries the rule), "unheld" (the root step asked and
    this kernel does not hold the rule), "unusable" (the rule cannot be
    used on this host), "unanswered" (the step asked and got no answer),
    "unasked" (the step had nothing to ask with), or '' (a profile from
    before the rule, or no file)."""
    try:
        return _abstract(path.read_text())
    except OSError:
        return ""


def profile_matches(home: Path, path: Path = PROFILE_FILE) -> bool | None:
    """The profile file on disk is the one the code writes for `home` now,
    in the form the file is in (its AppArmor version, and what it says of
    abstract addresses); None when there is no file or the text cannot be
    made."""
    try:
        on_disk = path.read_text()
    except OSError:
        return None
    abi = _abi(on_disk)
    if not re.fullmatch(r"[0-9.]{1,8}", abi):
        return False
    try:
        r = subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_profile "$1" "$2" "" "$3"', str(SANDBOX_SH),
                            str(home), abi, _abstract(on_disk)],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return on_disk == r.stdout if r.returncode == 0 else None


def _names(names: list[str]) -> str:
    more = len(names) - SHOWN
    return ", ".join(names[:SHOWN]) + (f" and {more} more" if more > 0 else "")


def _ways_out(r: dict) -> tuple[str, bool]:
    """(what the two ways past the mounts are for a mediator with no
    profile, whether a run of the root step would close one)."""
    v = int((r.get("host") or {}).get("systemd") or 0)
    parts, fixable = [], False
    own = r.get("own_pids")
    if own:
        parts.append("It has a process list of its own, so no other process's /proc entry is open to it.")
    elif own is False:
        if v and v < PRIVATE_PIDS_SINCE:
            parts.append("Another process of yours is reachable to it through /proc: "
                         f"systemd {v} has no PrivatePIDs=, which came with {PRIVATE_PIDS_SINCE}.")
        else:
            parts.append("Another process of yours is reachable to it through /proc: "
                         "the unit does not set PrivatePIDs=.")
            fixable = True
    if r.get("session_open"):
        parts.append("Your session's sockets in /run/user answer it: the unit does not hide that folder.")
        fixable = True
    if r.get("daemons_open"):
        parts.append("A daemon that acts as root for whoever connects answers it, since a group of yours opens "
                     f"its socket: {_names(r['daemons_open'])} (not hidden, or made again since the mediator started).")
        fixable = True
    return " ".join(parts), fixable


UNLISTED = ("a file or socket of yours in /tmp or your home, or a daemon's socket a group of yours opens, "
            "under a name its lists do not have (/tmp is shared with the assistant's account)")


ABSTRACT_OPEN = "a socket with an abstract address, such as a display that asks a local user for no cookie"
ABSTRACT_WHY = {
    "unheld": "the root step asked, and under this host's kernel the profile's rule on those refuses nothing",
    "unusable": "the root step asked, and this host's AppArmor does not take the profile's rule on those, or "
                "with it refuses a socket the mediator needs",
    "unanswered": "the root step asked this host's kernel and got no answer",
    "unasked": "the root step had no aa-exec to ask this host's kernel with; install it (the apparmor-utils "
               "package) and run the step again",
    "": "the profile is from before its rule on those",
}


SIGNALS = "a signal to another process of yours (it shares your process list)"
FOLDERS_SHOWN = ("the unit does not hide your session's folder or a daemon's socket; the profile alone refuses "
                 "those by path")
FILE_NOT_KERNEL = ("The profile is read as the file the root step wrote, not as the kernel holds it: one loaded "
                   "another way under the same name is not seen.")


def still_open(r: dict, abstract: str = "") -> list[str]:
    """What the level `r` shows leaves reachable to the mediator on any
    host, in words. `abstract`: what the
    profile on disk says of abstract addresses (profile_abstract). Empty
    with no sandbox (everything is open then, and the verdict says that)."""
    signals = [SIGNALS] if r.get("own_pids") is False else []
    if enforced(r["label"]):
        out = [] if abstract == "abstract" else [f"{ABSTRACT_OPEN} ({ABSTRACT_WHY.get(abstract, ABSTRACT_WHY[''])})"]
        shown = [FOLDERS_SHOWN] if r.get("session_open") or r.get("daemons_open") else []
        return out + signals + shown + [UNLISTED]
    if not r["sandboxed"]:
        return []
    return (["every socket with an abstract address", "a socket of yours made in /tmp after it started"]
            + signals + [UNLISTED])


def _open_words(r: dict, abstract: str) -> str:
    items = still_open(r, abstract)
    return f" Not closed at this level: {'; '.join(items)}." if items else ""


def level(r: dict) -> str:
    """The guard's level: `path` under the profile, `mounts` in a sandbox
    without it, `none` with no sandbox."""
    if enforced(r["label"]):
        return "path"
    return "mounts" if r["sandboxed"] else "none"


def verdict(r: dict, matches: bool | None = None, abi: str = "", abstract: str = "unheld") -> tuple[str, str, str]:
    """(status, detail, fix) for what inspect() read: PASS when the profile
    holds, WARN when the guard rests on mounts alone or is gone. The fix
    is empty when no run of the root step changes the level (a host that
    cannot run the profile, or one where the step declined it under the
    kernel that runs now, with a unit that has every line it can). The
    detail ends with what the level leaves open (still_open). `abstract`
    is what the profile on disk says of abstract addresses
    (profile_abstract): a profile from before that rule, and one whose
    step got no answer, are a warning, since the root step has no answer
    from this kernel yet."""
    lapsed = r["writable"]
    if enforced(r["label"]):
        if matches is False:
            return ("WARN", f"the mediator runs under {PROFILE}, but {PROFILE_FILE} differs from the "
                            "profile this code writes (an older list)", FIX)
        if matches is None:
            # The label says a profile of that name is on, not what it holds.
            return ("WARN", f"the mediator runs under {PROFILE}, but {PROFILE_FILE} could not be compared "
                            "with the profile this code writes (no file there, or the text could not be "
                            "made), so what it refuses is not known", FIX)
        if abstract in ABSTRACT_ASK_AGAIN:
            why = ("is from before the profile's rule on sockets with an abstract address" if not abstract else
                   "says the root step got no answer when it asked this host's kernel about the profile's "
                   "rule on sockets with an abstract address")
            return ("WARN", f"the mediator runs under {PROFILE}, and a write at any guarded name is refused "
                            f"by its path, but {PROFILE_FILE} {why}: {ABSTRACT_OPEN} answers the mediator. "
                            "The root step asks this host's kernel whether it holds the rule and writes it "
                            "where it does",
                    FIX)
        detail = (f"AppArmor profile {PROFILE} in enforce mode{' (its form for AppArmor 3)' if abi == '3.0' else ''}: "
                  "a write at any guarded name is refused by its path, and so are a look into another "
                  "process and a connect to the sockets it lists by path (your session's, and the "
                  "container and virtual machine daemons' a group of yours opens)"
                  + (" and a connect or a datagram to every socket with an abstract address"
                     if abstract == "abstract" else ""))
        if lapsed:
            detail += (f" ({len(lapsed)} of their read-only mounts went with a rewrite: "
                       f"{_names(lapsed)}; the profile covers them)")
        return "PASS", f"{detail}.{_open_words(r, abstract)} {FILE_NOT_KERNEL}", ""
    if not r["sandboxed"]:
        return "WARN", "the mediator runs with no sandbox (its home is writable to it)", FIX
    if not r["seen"]:
        return ("WARN", "could not see the mediator's mounts from here (run this as the owner it runs as)",
                "")
    readable = r.get("readable") or []
    exposed = (f" Credential stores it can read: {_names(readable)}." if readable else "")
    facts = r.get("host") or {}
    cannot = facts.get("no_apparmor") or ""
    left = "" if cannot else str(facts.get("declined") or "")
    ways, fixable = _ways_out(r)
    ways = (f" {ways}" if ways else "") + _open_words(r, "")
    if cannot:
        why = (f" This host cannot run the AppArmor profile that holds them by path ({cannot}), "
               "so the mounts are the level it has.")
    elif left and facts.get("declined_now"):
        # The step would decline again: it is no fix until the host changes.
        why = (f" This host's AppArmor does not hold the profile that keeps them read-only by path: the "
               f"root step declined it ({left}). The mounts are the level this host has; run the root "
               f"step again after an AppArmor or kernel update ({FIX}).")
        cannot = left
    elif left:
        why = (" The AppArmor profile, which keeps them read-only by path, is not in use: the root step "
               f"declined it under another kernel or AppArmor, or before an update changed what it asks "
               f"({left}). The step asks again.")
    else:
        why = " The AppArmor profile, which keeps them read-only by path, is not in use."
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
                  + "; ".join(parts) + "." + why + exposed + ways)
        if cannot and not unlisted and not fixable:
            # The step cannot raise the level; a restart puts the mounts back.
            return "WARN", detail, f"sudo systemctl restart {UNIT}"
        return "WARN", detail, FIX
    detail = (f"the owner files are read-only to the mediator by mount alone ({r['present']} names); "
              "an owner process's next rewrite of one lifts its mount until the mediator restarts." + why + exposed + ways)
    return "WARN", detail, "" if cannot and not fixable else FIX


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
    on = enforced(r["label"])
    return verdict(r, profile_matches(home) if on else None, profile_abi() if on else "",
                   profile_abstract() if on else "")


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
    on = enforced(r["label"])
    abstract = profile_abstract() if on else ""
    status, detail, fix = verdict(r, profile_matches(home) if on else None, profile_abi() if on else "", abstract)
    if a.json:
        print(json.dumps(dict(r, level=level(r), abstract_rule=abstract, open=still_open(r, abstract),
                              status=status, detail=detail, fix=fix), indent=1))
    else:
        print(f"{status}  {detail}" + (f"\n      fix: {fix}" if fix else ""))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
