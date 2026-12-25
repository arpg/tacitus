#!/usr/bin/env python3
"""The folder of the Python setup filled, for the assistant's PATH on a Mac.

install.sh installs requirements.txt into one Python and records it in a
shim in the owner's home, which ea-bot cannot enter. A bare `python3` in a
tool call finds the first one in the folders of the chat service's PATH,
and a Mac can hold several. So deploy/macos/install-services.sh asks this
program for the folder of the filled one and puts it first; everything
that builds a PATH for the assistant later reads it back from the service's
LaunchDaemon, which only root writes: the chat and mail code, the crontab
block setup.sh writes, run-plugin.sh, scripts/ea-bot-shell.sh and the
plugin and publish steps the bot runs as ea-bot.

A folder qualifies only when ea-bot can enter it but change nothing in it,
above it or on the way its links take (the services run as the owner on the
same PATH), when it lies outside the owner's home, and when its python3,
started as ea-bot, is one the packages install on and holds them. With no
such folder the answer is empty and the PATH stays as it is.

    resident_python.py               asks, and prints the folder, or nothing
    resident_python.py --installed   prints the folder the service file names

Standard library only: root's step runs it with `-I`, as the owner.
"""

from __future__ import annotations

import os
import plistlib
import pwd
import re
import stat
import subprocess
import sys
from pathlib import Path

RESIDENT = "ea-bot"
SHIM = ".local/share/ea-system/bin/python3"   # install.sh, prefer_python
BREW_PREFIXES = ("/opt/homebrew", "/usr/local")
# The end of the PATH install-services.sh writes, the same on every Mac.
STANDARD_DIRS = ("/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
_CELLAR = re.compile(r"(/.+)/Cellar/([^/]+)/[^/]+/")
_PLAIN = re.compile(r"/[A-Za-z0-9@+._/-]+")   # it goes into a plist and a PATH
# The range install.sh takes, and one of the packages, as install-services.sh asks.
_PROBE = "import sys, requests; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 14) else 1)"
_WAIT_S = 30


def _under(path: str, home: str) -> bool:
    return any(os.path.commonpath([p, h]) == h
               for p in (os.path.abspath(path), os.path.realpath(path))
               for h in (os.path.abspath(home), os.path.realpath(home)))


def candidates(python: str) -> list[str]:
    """The folders that may stand for `python`, best first. Homebrew removes
    a formula's versioned folder at its next upgrade, so its lasting link
    (opt/<formula>) is named instead, never a folder in the Cellar."""
    real = os.path.realpath(python)
    if m := _CELLAR.match(real):
        dirs = [f"{m[1]}/opt/{m[2]}/libexec/bin"]
    else:
        dirs = [os.path.dirname(real)]
    if os.path.islink(python):
        dirs.append(os.path.dirname(os.path.join(os.path.dirname(python), os.readlink(python))))
    dirs.append(os.path.dirname(python))
    return [d for d in dict.fromkeys(dirs) if "/Cellar/" not in d]


def _can_change(st: os.stat_result, uid: int, gids: set[int], above: bool) -> bool:
    """Whether the account may change what `st` describes. In a folder
    `above`, the sticky bit keeps it from replacing an entry of another's."""
    if st.st_uid == uid:
        return True
    if above and st.st_mode & stat.S_ISVTX:
        return False
    return bool(st.st_mode & stat.S_IWOTH or (st.st_mode & stat.S_IWGRP and st.st_gid in gids))


def closed_to(folder: str, uid: int, gids: set[int]) -> bool:
    """Whether the account can change neither the folder's python3 nor
    anything on the way to it. The way is walked as the system walks it,
    one name at a time: every link, and every folder a link is in."""
    python = os.path.join(folder, "python3")
    real = os.path.realpath(python)
    ends = {os.path.realpath(folder), os.path.dirname(real)}
    here, left = "/", python.split("/")[::-1]
    try:
        if _can_change(os.stat(real), uid, gids, False):   # a loop of links ends here
            return False
        while left:
            name = left.pop()
            if name in ("", "."):
                continue
            if name == "..":
                here = os.path.dirname(here)
                continue
            entry = os.path.join(here, name)
            st = os.lstat(entry)
            if st.st_uid == uid or _can_change(os.stat(here), uid, gids, here not in ends):
                return False
            if stat.S_ISLNK(st.st_mode):
                to = os.readlink(entry)
                here = "/" if to.startswith("/") else here
                left += to.split("/")[::-1]
            else:
                here = entry
    except OSError:
        return False
    return True


def _runs_as_resident(folder: str, home: str) -> bool:
    """Whether the folder's python3, started as ea-bot, holds the packages.
    The child is another account's, so on a timeout it is left as it is."""
    try:
        p = subprocess.Popen(["sudo", "-n", "-u", RESIDENT, "env", "-i", f"HOME={home}", "PATH=/usr/bin:/bin",
                              f"{folder}/python3", "-I", "-c", _PROBE],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             cwd="/")
        return p.wait(timeout=_WAIT_S) == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def bin_dir() -> str:
    """The folder of the Python setup filled, or "" (never on Linux)."""
    if sys.platform != "darwin":
        return ""
    try:
        bot = pwd.getpwnam(RESIDENT)
        gids = set(os.getgrouplist(RESIDENT, bot.pw_gid))
    except (KeyError, OSError):
        return ""
    owner = str(Path.home())
    seen = set()
    for python in (f"{owner}/{SHIM}", *(f"{p}/bin/python3" for p in BREW_PREFIXES)):
        if not os.path.exists(python):
            continue
        for d in candidates(python):
            if d in seen:
                continue
            seen.add(d)
            if (_PLAIN.fullmatch(d) and os.access(f"{d}/python3", os.X_OK) and not _under(d, owner)
                    and closed_to(d, bot.pw_uid, gids) and _runs_as_resident(d, bot.pw_dir)):
                return d
    return ""


def service_path() -> list[str]:
    """The PATH in the installed chat service's LaunchDaemon (the
    mediator's on an install with no chat) without the owner's own folders,
    which ea-bot cannot enter; [] when there is none."""
    if sys.platform != "darwin":
        return []
    try:
        import launchd_labels
    except ModuleNotFoundError:   # imported as preprocessor.resident_python
        from preprocessor import launchd_labels
    for name in ("ea-chat-bot", "ea-mail-mediator"):
        try:
            raw = plistlib.loads(launchd_labels.plist_path(launchd_labels.label(name)).read_bytes())
            dirs = raw["EnvironmentVariables"]["PATH"].split(":")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException):
            continue
        owner = str(Path.home())
        return [d for d in dirs if d.startswith("/") and not d.endswith("/.venv/bin") and not _under(d, owner)]
    return []


def service_dir() -> str:
    """The folder install-services.sh put before the standard ones, or ""."""
    path = service_path()
    return path[0] if path and path != list(STANDARD_DIRS) else ""


def installed_dir() -> str:
    """service_dir() while a python3 is in it, or "" (never on Linux)."""
    d = service_dir()
    return d if d and os.access(f"{d}/python3", os.X_OK) else ""


def with_installed(path: str) -> str:
    """`path`, led by installed_dir() when there is one."""
    return ":".join(d for d in (installed_dir(), path) if d)


if __name__ == "__main__":
    # `-I` leaves this file's folder off the import path.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    print(installed_dir() if sys.argv[1:] == ["--installed"] else bin_dir())
