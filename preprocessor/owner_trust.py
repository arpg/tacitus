#!/usr/bin/env python3
"""What an owner process may take from a path, and where owner secrets live.

The owner's services and crons (the bot, the mail mediator, the scheduled-send
check, owner plugins' token harvests) run as the owner and hold the tokens.
The resident runs as `ea-bot` and is treated as untrusted. Everything under
the resident's home, `~/.ea` included, is resident space: the resident owns
the directories above every path there, so it can rename an entry away and
put its own in its place.
Ownership of a file alone does not make such a path trustworthy. What does is
an object that this process's user owns, in a directory that no other user
can write, checked on the object that is then read or replaced.

The checks:

  check_owner_dir / check_owner_file
      lstat the object: not a symlink, the expected type, owned by this
      process's euid, not writable by group or others, and a file with one
      link (macOS has no fs.protected_hardlinks, so there the resident can
      give any file it can reach a second name).
  read_owner_file / write_owner_file / set_owner_file_mode / update_owner_file
  / append_owner_file
      the same checks on open descriptors (the directory opened with
      O_NOFOLLOW, the file opened relative to it with O_NOFOLLOW), so the
      object checked is the object read or replaced, and a rename in the
      resident's directories between the check and the use changes nothing.
      update_owner_file is a read-modify-write under a lock file beside it.

The limit: the checks see who owns an object now, not who wrote it. A file
the resident wrote and root later chowned to the owner passes them. So no
root step adopts an entry in the auth directory (deploy/tree-custody.sh
quarantines what the owner does not own), and no fix line says to chown a
trust anchor. A ctime fingerprint would not close the gap: the owner's own
token writers replace the token files many times a day, and a mode change
moves the ctime too, so every writer would have to keep the fingerprint.

`allow_private_group=True` also accepts group write when the group holds no
user but the owner (no other member, and no other user with it as the primary
group). A token file from before token_file_mode() may be mode 0660 in the
owner's own group, which only the owner can use; a group the resident is in
never passes. The owner's processes write token files with token_file_mode().

The secrets rule (`owner_secret`): the environment, then
`<private_dir>/secrets.env` (owner processes only), then the legacy
`~/.ea/.env.secrets` if it is a regular file, not a symlink, owned by this
euid and not writable by group or others. `~/.ea/.env` is never a source of
secrets. Env files are parsed as data (KEY=VALUE lines), never executed, and
only the keys in SECRET_KEYS are returned.

`is_owner_process()` decides which processes run the owner checks, with no
user name in the code: this process does not host the EA tree in its own
home (the resident's `~/.ea` is the tree; the owner's is a link into the
resident's home), this euid owns the private dir, and the EA tree in use is
the one the owner's own `~/.ea` names. A resident process fails the first
test whatever it keeps at its own `.ea-private`; a test that points EA_DIR
at a scratch tree fails the last, so it never reads the live private files.
The trees are compared by the part of their paths that root and this euid
hold (held_path), so nothing another account changes in its own folders
moves the answer.

CLI (run as the owner):
    owner_trust.py secret NAME          print one secret for capture, exit 1 if none
    owner_trust.py seed [--secrets] [--chat] [--calendar] [--profile] [--ea-dir DIR]
                        [--chat-frontend F --chat-owner-id ID]
                        [--chat-public-url URL --chat-port N
                         --chat-tailscale-login L --chat-pair-token-file PATH]
                        [--calendar-id ID] [--calendar-account ADDR]
                        [--profile-name NAME]
                                        create secrets.env, chat.json,
                                        calendars.json and profile.json in the
                                        private dir when missing (the root step
                                        deploy/harden-permissions.sh runs this).
                                        They are copied from ea-bot space, so
                                        every value is shown and each trusted
                                        one (the chat front end, the Slack
                                        owner id, the web chat's address, port,
                                        login and token file, the calendar, the
                                        name) is typed back at the terminal or
                                        passed with its flag; otherwise nothing
                                        is written. Only a web or slack chat
                                        block is copied. A web chat store or
                                        token file in the resident's tree is
                                        refused
    owner_trust.py token-modes [--ea-dir DIR]
                                        set every harvested token file in the
                                        auth directory to token_file_mode()
"""
from __future__ import annotations

import argparse
import errno
import functools
import grp
import json
import os
import pwd
import re
import secrets as _secrets
import stat
import sys
import urllib.parse
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path

SECRETS_FILE = "secrets.env"
LEGACY_SECRETS_FILE = ".env.secrets"
CHAT_FILE = "chat.json"
ROUTING_FILE = "routing.json"
CALENDARS_FILE = "calendars.json"
PROFILE_FILE = "profile.json"

# The only keys an env file may hand to the code that asks for secrets. An
# entry outside this list (EA_DIR, EA_PRIVATE_DIR, PATH, ...) is ignored, so
# no secrets file can steer where an owner process looks next. Each secret
# has one name; scripts/set-secret.sh offers exactly these.
SECRET_KEYS = frozenset({
    "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "GRAPH_CLIENT_SECRET", "EA_DASH_TOKEN", "TWOCAPTCHA_API_KEY",
    "REMOTE_LLM_API_KEY", "NTFY_TOKEN",
})

_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_WARNED: set[str] = set()


class OwnerTrustError(RuntimeError):
    """An owner process refused a path it would otherwise trust."""


def _warn_once(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"owner_trust: {msg}", file=sys.stderr)


# ── where things are ──────────────────────────────────────────────────

def owner_home() -> Path:
    """This euid's passwd home (not $HOME, which a caller can repoint).
    For an owner process that is the owner's home."""
    return Path(pwd.getpwuid(os.geteuid()).pw_dir)


# Where the private dir, the EA tree and the resident's home are for a test
# file run by hand: paths that can never exist, so nothing is read from them
# and nothing is written to them.
NO_PRIVATE_DIR = os.path.join(os.devnull, "ea-private")
NO_EA_DIR = os.path.join(os.devnull, "ea")
NO_RESIDENT_HOME = os.path.join(os.devnull, "resident-home")


def hand_run_test() -> bool:
    """True when this process runs one of this checkout's test files outside
    pytest and the wall: as a script (`python3 tests/test_x.py`), or
    imported by its bare name in another program. Those two give each test
    folders of its own (tests/_own_folders.py, tests/run_wall.py); a file
    run by hand as the owner would be an owner process against the live
    folders. Each default below asks it when the environment does not name
    that folder. A file loaded from its path under another module name is
    not known as a test."""
    named = "tests" in sys.modules      # tests/__init__.py ran: what is unset now, a test unset
    if named and (os.environ.get("EA_DIR") or os.environ.get("EA_PRIVATE_DIR")):
        return False
    files = [getattr(sys.modules.get("__main__"), "__file__", None)]
    if not named:
        files += [getattr(m, "__file__", None) for n, m in list(sys.modules.items()) if n.startswith("test_")]
    try:
        tests = Path(os.path.realpath(__file__)).parent.parent / "tests"
        found = [Path(os.path.realpath(f)) for f in files if f]
    except (OSError, ValueError):
        return False
    return any(f.parent == tests and f.name.startswith("test_") for f in found)


def default_private_dir() -> str:
    """`.ea-private` in the euid's passwd home: the default for
    EA_PRIVATE_DIR, shared by every module that spells the default. For a
    test file run by hand with no tree named (hand_run_test) it is
    NO_PRIVATE_DIR: such a process is never the owner's, and reaches none
    of the owner's files."""
    if hand_run_test():
        return NO_PRIVATE_DIR
    return str(owner_home() / ".ea-private")


def private_dir() -> Path:
    """The owner-only directory for state the resident must not reach
    (EA_PRIVATE_DIR, default `.ea-private` in the euid's passwd home).
    Not created here."""
    return Path(os.environ.get("EA_PRIVATE_DIR") or default_private_dir())


def default_ea_dir() -> Path:
    """`~/.ea`: the default for EA_DIR, shared by every module that needs
    the EA tree. For a test file run by hand with no tree named
    (hand_run_test) it is NO_EA_DIR."""
    return Path(NO_EA_DIR) if hand_run_test() else Path.home() / ".ea"


def ea_dir() -> Path:
    """The EA tree this process uses (EA_DIR, default ~/.ea), read at call
    time so it follows the environment. An empty EA_DIR is a value: the
    current folder. A module that asks this needs preprocessor/ or the
    checkout on sys.path; one that must load alone from its path keeps a
    default of its own (ALLOWED in tests/test_ea_dir_default.py)."""
    return Path(os.environ["EA_DIR"]) if "EA_DIR" in os.environ else default_ea_dir()


def install_ea_dir() -> Path:
    """The EA tree the owner installed: `.ea` in this euid's passwd home
    (not $HOME), which the resident cannot repoint."""
    return Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".ea"


RESIDENT_USER = "ea-bot"


def resident_user() -> str:
    """The resident's account name: EA_RESIDENT_USER, else ea-bot."""
    return os.environ.get("EA_RESIDENT_USER") or RESIDENT_USER


def resident_home(user: str | None = None) -> Path:
    """The resident's home, read at call time: EA_BOT_HOME (the name the
    install scripts and the lanes give it), else the passwd home of `user`
    (default resident_user()), else where the install makes it
    (/home/<user>, /Users/<user> on macOS) on a host without the account.
    Not checked or created here."""
    if os.environ.get("EA_BOT_HOME"):
        return Path(os.environ["EA_BOT_HOME"])
    if hand_run_test():
        return Path(NO_RESIDENT_HOME)
    user = user or resident_user()
    try:
        return Path(pwd.getpwnam(user).pw_dir)
    except KeyError:
        return Path("/Users" if sys.platform == "darwin" else "/home") / user


def hosts_ea_tree() -> bool:
    """True when the EA tree the install names lives in this euid's own
    passwd home: the process is the resident, whose `~/.ea` is the tree
    itself. The owner's `~/.ea` is a link into the resident's home, so for
    the owner the tree sits in another home. The way there is read with
    held_path: a home that another account can change hosts the tree only
    for the resident's own account, since for any other that way proves
    nothing. False when the tree cannot be read."""
    try:
        tree, held = held_path(install_ea_dir())
        if os.path.dirname(tree) != held_path(owner_home())[0]:
            return False
        return held or _is_resident_account()
    except (OSError, RuntimeError, ValueError, KeyError):
        return False


def _is_resident_account() -> bool:
    """Whether this euid is the resident account's."""
    try:
        return os.geteuid() == pwd.getpwnam(RESIDENT_USER).pw_uid
    except KeyError:
        return False


def before_root_step() -> bool:
    """True when the EA tree is still in this account's own home and this is
    not the resident's account: the root step of setup
    (deploy/apply-host.sh), which moves the tree to the resident's home, has
    not run here, so no process of this account counts as the owner's."""
    return hosts_ea_tree() and not _is_resident_account()


def resident_roots(*trees) -> tuple[Path, ...]:
    """The trees an owner-private file must lie outside: the EA tree in
    use, the one the install names, each tree passed, and the home of a
    tree's owner (the resident) when that is another user whose home holds
    the tree. Resolved; never `/`."""
    roots: list[Path] = []
    for tree in (ea_dir(), install_ea_dir(), *trees):
        try:
            real = Path(os.path.realpath(tree))
        except (OSError, ValueError):
            continue
        roots.append(real)
        try:
            uid = os.stat(real).st_uid
            home = Path(os.path.realpath(pwd.getpwuid(uid).pw_dir))
        except (OSError, ValueError, KeyError):
            continue
        if uid != os.geteuid() and home == real.parent:
            roots.append(home)
    return tuple(dict.fromkeys(r for r in roots if str(r) not in ("/", "")))


def inside_roots(path, roots) -> Path | None:
    """The first of `roots` that `path` resolves into, else None."""
    try:
        real = Path(os.path.realpath(path))
    except (OSError, ValueError):
        return None
    for root in roots:
        root = Path(root)
        if real == root or real.is_relative_to(root):
            return root
    return None


def is_owner_process() -> bool:
    """True when this process is the owner of the install: it does not host
    the EA tree in its own home (that process is the resident, whatever it
    keeps at its own `.ea-private`), its euid owns the private dir (lstat,
    a directory, not a symlink) and its EA tree is the one the owner's
    `~/.ea` names (on_install_tree). Unknown answers on the last test count
    as owner, so the checks stay on."""
    if hosts_ea_tree():
        return False
    try:
        st = os.lstat(private_dir())
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        return False
    return on_install_tree()


def on_install_tree() -> bool:
    """Whether the EA tree in use is the one the install names, or cannot
    be told apart from it. Both are read with held_path, as far as root and
    this euid hold the way. A tree of another name is a scratch tree (a
    test's) only when the whole way to it is held. An answer that cannot be
    had counts as the install's tree."""
    try:
        mine, held = held_path(ea_dir())
        return mine == held_path(install_ea_dir())[0] or not held
    except (OSError, RuntimeError, ValueError, KeyError):
        return True


def owner_checks_apply() -> bool:
    """Whether this process takes the owner checks on the owner's files in
    the EA tree (the token files, the scheduled-send key): every process
    but the resident account's and one on a scratch tree. It does not ask
    is_owner_process(), so a missing private directory cannot switch the
    checks off. An answer that cannot be had counts as checked."""
    try:
        return not _is_resident_account() and on_install_tree()
    except Exception:
        return True


def _others_cannot_move(st: os.stat_result) -> bool:
    """Whether only root and this euid can move an entry of theirs out of
    the directory `st` describes, or put another in its place."""
    if st.st_uid not in (0, os.geteuid()):
        return False
    return bool(st.st_mode & stat.S_ISVTX) or _others_cannot_add(st)


def _others_cannot_add(st: os.stat_result) -> bool:
    """Whether only root and this euid can write the directory `st`
    describes."""
    if st.st_uid not in (0, os.geteuid()) or st.st_mode & stat.S_IWOTH:
        return False
    return not st.st_mode & stat.S_IWGRP or not _group_has_others(st.st_gid, os.geteuid())


def held_path(path) -> tuple[str, bool]:
    """`path` with the links followed that root or this euid holds, and
    whether that is the whole way: True when no other account can lead any
    part of it elsewhere. A directory that another account can change ends
    the walk; the rest is added as it is spelled and not looked at, so what
    that account does there changes no answer."""
    spelled = os.fspath(path)
    if not os.path.isabs(spelled):
        spelled = os.path.join(os.getcwd(), spelled)  # raises in a folder that is gone
    todo = [p for p in spelled.split(os.sep) if p]
    at, links = os.sep, 0
    while todo:
        where = os.lstat(at)
        if not _others_cannot_move(where):
            return os.path.normpath(os.path.join(at, *todo)), False
        name = todo.pop(0)
        if name in (".", ".."):
            at = os.path.dirname(at) if name == ".." else at
            continue
        here = os.path.join(at, name)
        try:
            st = os.lstat(here)
        except FileNotFoundError:
            return os.path.normpath(os.path.join(here, *todo)), _others_cannot_add(where)
        if st.st_uid not in (0, os.geteuid()):
            return os.path.normpath(os.path.join(here, *todo)), False
        if not stat.S_ISLNK(st.st_mode):
            at = here
            continue
        links += 1
        if links > 40:
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        target = os.readlink(here)
        if os.path.isabs(target):
            at = os.sep
        todo = [p for p in target.split(os.sep) if p] + todo
    return at, True


def known_resident_side() -> bool:
    """True only when this process is known not to act for the owner on
    the install: it hosts the EA tree in its own home, its euid is the
    resident account's, or it is no owner process and runs on a scratch EA
    tree (a test). False for an owner process, and for a process that is
    neither: one that cannot prove it is the owner's, on the install's own
    tree. Both trees are read with held_path and not by where they resolve
    at this moment: a way that another account can change proves nothing,
    whatever it leads to when it is looked at. A tree that is not there is
    hosted by no one. A check that asks this gives such a process nothing
    the owner did not grant, since it may be the owner's with a private
    directory it cannot use. An answer that cannot be had counts as False."""
    try:
        if is_owner_process():
            return False
        if _is_resident_account():
            return True
        tree, held = held_path(install_ea_dir())
        if held and os.path.isdir(tree) and os.path.dirname(tree) == os.path.realpath(owner_home()):
            return True
        mine, held = held_path(ea_dir())
        return held and mine != tree
    except Exception:
        return False


# ── the checks ────────────────────────────────────────────────────────

@functools.lru_cache(maxsize=64)
def _group_has_others(gid: int, uid: int) -> bool:
    """True unless the group is known to hold no user but `uid`: no other
    listed member and no other passwd entry with it as the primary group.
    Any lookup failure counts as 'has others'."""
    try:
        me = pwd.getpwuid(uid).pw_name
        if set(grp.getgrgid(gid).gr_mem) - {me}:
            return True
        return any(p.pw_gid == gid and p.pw_uid != uid for p in pwd.getpwall())
    except Exception:
        return True


def _check_stat(st: os.stat_result, path, kind: str, allow_private_group: bool) -> None:
    """Raise OwnerTrustError unless `st` is a `kind` ("dir" or "file") this
    euid owns and no other user can write; a file must have one link."""
    euid = os.geteuid()
    want = stat.S_ISDIR if kind == "dir" else stat.S_ISREG
    if stat.S_ISLNK(st.st_mode):
        raise OwnerTrustError(f"{path} is a symlink; an owner process does not follow it")
    if not want(st.st_mode):
        raise OwnerTrustError(
            f"{path} is not a {'directory' if kind == 'dir' else 'regular file'}")
    if st.st_uid != euid:
        try:
            who = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            who = str(st.st_uid)
        raise OwnerTrustError(
            f"{path} is owned by {who} (uid {st.st_uid}), not by this process's "
            f"user (uid {euid}); fix: recreate it as the owner from a source you trust "
            f"(sign in again; a new key). Never chown it: its contents are that user's")
    if kind == "file" and st.st_nlink != 1:
        raise OwnerTrustError(
            f"{path} has {st.st_nlink} links, so another name may be a file elsewhere "
            f"(macOS has no protected_hardlinks); fix: recreate it as the owner")
    mode = st.st_mode & 0o7777
    if mode & stat.S_IWOTH:
        raise OwnerTrustError(f"{path} is writable by others (mode {oct(mode)}); fix: chmod o-w {path}")
    if mode & stat.S_IWGRP and not (allow_private_group and not _group_has_others(st.st_gid, euid)):
        try:
            gname = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            gname = str(st.st_gid)
        raise OwnerTrustError(
            f"{path} is writable by group {gname} (mode {oct(mode)}); fix: chmod g-w {path}")


def check_owner_dir(path, *, allow_private_group: bool = False) -> os.stat_result:
    """lstat `path`: a directory, not a symlink, owned by this euid, not
    writable by group or others. Returns the stat; raises OwnerTrustError
    (or OSError when it cannot be looked at)."""
    st = os.lstat(path)
    _check_stat(st, path, "dir", allow_private_group)
    return st


def check_owner_file(path, *, allow_private_group: bool = False) -> os.stat_result:
    """lstat `path`: a regular file, not a symlink, owned by this euid, not
    writable by group or others. Returns the stat; raises OwnerTrustError
    (or OSError when it cannot be looked at)."""
    st = os.lstat(path)
    _check_stat(st, path, "file", allow_private_group)
    return st


def _nofollow_error(path, e: OSError, kind: str) -> Exception:
    """A clear error for an O_NOFOLLOW open that failed."""
    if e.errno in (errno.ELOOP, errno.EMLINK, errno.ENOTDIR):
        try:
            st = os.lstat(path)
        except OSError:
            return e
        try:
            _check_stat(st, path, kind, True)
        except OwnerTrustError as err:
            return err
    return e


@contextmanager
def open_owner_dir(path, *, allow_private_group: bool = False):
    """Yield a descriptor for directory `path`, opened without following a
    final symlink and checked on the descriptor itself."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC)
    except OSError as e:
        raise _nofollow_error(path, e, "dir") from None
    try:
        _check_stat(os.fstat(fd), path, "dir", allow_private_group)
        yield fd
    finally:
        os.close(fd)


def _open_checked_file(name, shown, dir_fd, allow_private_group: bool) -> int:
    """Open `name` read-only without following a symlink, check it on the
    descriptor, and return the descriptor."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _O_CLOEXEC,
                     dir_fd=dir_fd)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.EMLINK):
            raise OwnerTrustError(f"{shown} is a symlink; an owner process does not follow it") from None
        raise
    try:
        _check_stat(os.fstat(fd), shown, "file", allow_private_group)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_fd(fd: int) -> bytes:
    chunks = []
    while True:
        b = os.read(fd, 65536)
        if not b:
            return b"".join(chunks)
        chunks.append(b)


def read_owner_file(path, *, allow_private_group: bool = False,
                    check_dir: bool = True) -> bytes:
    """The bytes of `path` after the owner checks on its directory (unless
    check_dir is False) and on the file, both made on the open descriptors.
    Raises OwnerTrustError, FileNotFoundError or another OSError."""
    p = Path(path)
    if not check_dir:
        fd = _open_checked_file(str(p), p, None, allow_private_group)
        try:
            return _read_fd(fd)
        finally:
            os.close(fd)
    with open_owner_dir(p.parent, allow_private_group=allow_private_group) as dfd:
        fd = _open_checked_file(p.name, p, dfd, allow_private_group)
        try:
            return _read_fd(fd)
        finally:
            os.close(fd)


def _check_existing(dfd: int, name: str, shown, allow_private_group: bool) -> None:
    """Refuse to replace an entry that fails the owner checks."""
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except FileNotFoundError:
        return
    _check_stat(st, shown, "file", allow_private_group)


def write_owner_file(path, data, *, mode: int = 0o600, allow_private_group: bool = False,
                     gid: int | None = None) -> None:
    """Atomically replace `path` with `data` after the owner checks on its
    directory (on the open descriptor) and on any file already there. The
    new file is created O_EXCL|O_NOFOLLOW with a random name in the checked
    directory, set to `mode` (and group `gid` when given) before any byte is
    written, then renamed onto `path` relative to the same descriptor."""
    p = Path(path)
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    with open_owner_dir(p.parent, allow_private_group=allow_private_group) as dfd:
        _check_existing(dfd, p.name, p, allow_private_group)
        tmp = f".{p.name}.{_secrets.token_hex(8)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _O_CLOEXEC,
                     0o600, dir_fd=dfd)
        try:
            try:
                if gid is not None:
                    os.fchown(fd, -1, gid)
                os.fchmod(fd, mode)
                view = memoryview(raw)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, p.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except BaseException:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
            raise


def append_owner_file(path, data, *, mode: int = 0o600, create_only: bool = False) -> bool:
    """Append `data` to `path` in one write, after the owner checks on its
    directory and on the file, both on the open descriptors. The file is
    made (mode `mode`) when it is missing. With `create_only` nothing is
    written to a file that is already there, and the answer is False: the
    first line of a record, written once whoever asks first. Such a file
    is written whole and synced, or removed again when the write fails, so
    a full disk leaves no empty file behind. One write of a line under the
    pipe buffer size lands whole beside another process's."""
    p = Path(path)
    raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC
    with open_owner_dir(p.parent) as dfd:
        if create_only:
            try:
                fd = os.open(p.name, flags | os.O_EXCL, mode, dir_fd=dfd)
            except FileExistsError:
                return False
        else:
            try:
                fd = os.open(p.name, flags, mode, dir_fd=dfd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.EMLINK):
                    raise OwnerTrustError(
                        f"{p} is a symlink; an owner process does not follow it") from None
                raise
        try:
            _check_stat(os.fstat(fd), p, "file", False)
            if not create_only:
                os.write(fd, raw)
                return True
            try:
                view = memoryview(raw)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            except BaseException:
                # O_EXCL made this file here, so no one else's is removed.
                try:
                    os.unlink(p.name, dir_fd=dfd)
                except OSError:
                    pass
                raise
        finally:
            os.close(fd)
    return True


def update_owner_file(path, fn, *, mode: int = 0o600) -> bool:
    """Read-modify-write `path` under an exclusive lock on `.<name>.lock`
    beside it, so two owner processes never lose each other's change. The
    lock file is opened through the checked directory without following a
    symlink. fn(old text, "" when the file is absent) returns the new text,
    or None to keep the file as it is. True when the file was written.
    Raises OwnerTrustError or OSError as read_owner_file and
    write_owner_file do; an exception from fn leaves the file as it was."""
    import fcntl
    p = Path(path)
    with open_owner_dir(p.parent) as dfd:
        lock = os.open(f".{p.name}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC,
                       0o600, dir_fd=dfd)
        try:
            _check_stat(os.fstat(lock), p.parent / f".{p.name}.lock", "file", False)
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                fd = _open_checked_file(p.name, p, dfd, False)
            except FileNotFoundError:
                old = ""
            else:
                try:
                    old = _read_fd(fd).decode("utf-8", errors="replace")
                finally:
                    os.close(fd)
            new = fn(old)
            if new is None:
                return False
            write_owner_file(p, new, mode=mode)
            return True
        finally:
            os.close(lock)


def set_owner_file_mode(path, mode: int, *, gid: int | None = None,
                        allow_private_group: bool = False) -> None:
    """Set the mode (and group) of an existing `path` through a checked
    descriptor, so the change lands on the checked file and never on a
    symlink's target."""
    p = Path(path)
    with open_owner_dir(p.parent, allow_private_group=allow_private_group) as dfd:
        fd = _open_checked_file(p.name, p, dfd, allow_private_group)
        try:
            if gid is not None:
                os.fchown(fd, -1, gid)
            os.fchmod(fd, mode)
        finally:
            os.close(fd)


# ── token file modes ──────────────────────────────────────────────────

# Plain-text tokens an owner process harvests into the auth directory (an
# owner plugin's browser harvest, a pasted token). JSON token stores keep
# the modes their own writers set.
HARVESTED_TOKEN_GLOB = "*token*.txt"


def _resident_reads_tokens() -> bool:
    """True only on an install without mail mediation, where the resident
    reads the tokens itself and needs group read. Under mediation the
    owner's mediator reads them, so no group bit is set. An unknown answer
    counts as mediated."""
    try:
        try:
            import mail_mediation
        except ModuleNotFoundError:  # imported as preprocessor.owner_trust
            from preprocessor import mail_mediation
        return not mail_mediation.mediation_active_for_resident()
    except Exception:
        return False


def _ea_gid() -> int | None:
    try:
        return grp.getgrnam("ea").gr_gid
    except KeyError:
        return None


def token_file_mode() -> tuple[int, int | None]:
    """(mode, group) for a token file an owner process writes: 0600 and no
    group change under mail mediation, 0640 group ea without it. Never
    group write: the owner checks refuse it when the group holds another
    user."""
    if _resident_reads_tokens():
        return 0o640, _ea_gid()
    return 0o600, None


def fix_token_modes(auth_dir) -> tuple[list[Path], list[str]]:
    """Apply token_file_mode() to every harvested token file in `auth_dir`
    (HARVESTED_TOKEN_GLOB). Only the mode and group change; no token is
    read. Returns (files changed, problems)."""
    mode, gid = token_file_mode()
    done, problems = [], []
    for path in sorted(Path(auth_dir).glob(HARVESTED_TOKEN_GLOB)):
        try:
            set_owner_file_mode(path, mode, gid=gid, allow_private_group=True)
            done.append(path)
        except (OSError, OwnerTrustError) as e:
            problems.append(f"{path}: {e}")
    return done, problems


# ── env files as data ─────────────────────────────────────────────────

_ENV_LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env(text: str, keys=SECRET_KEYS) -> dict[str, str]:
    """KEY=VALUE lines as data: blank lines, comments and anything that is not
    an assignment are skipped, one pair of matching quotes around a value is
    removed, and only keys in `keys` are kept (None keeps every key). Nothing
    is expanded or executed. A later line wins over an earlier one."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE.fullmatch(line)
        if not m:
            continue
        key, val = m.group(1), m.group(2)
        if keys is not None and key not in keys:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        out[key] = val
    return out


def read_env_values(path, keys) -> dict[str, str]:
    """The allowlisted keys of a non-secret env file (such as ~/.ea/.env),
    read as data; {} when it is absent or unreadable. The caller decides
    which keys are safe to take from a file the resident can write."""
    try:
        return parse_env(Path(path).read_text(encoding="utf-8", errors="replace"), keys)
    except OSError:
        return {}


# Non-secret settings an owner process may take from the resident-owned
# ~/.ea/.env, read as data. None of them names a path or an interpreter
# variable; graph_client checks the authority and the redirect where it
# uses them.
DOTENV_SETTING_KEYS = frozenset({
    "EA_SLACK_CHANNEL_ID", "GRAPH_AUTH_METHOD", "GRAPH_CLIENT_ID",
    "GRAPH_SCOPES", "GRAPH_AUTHORITY", "GRAPH_REDIRECT_URI",
})


# Settings the published Graph app's sign-in takes in an owner process only
# from the owner-private secrets.env (graph_client): each one steers what
# the sign-in asks for or where its code goes, and ~/.ea/.env is the
# resident's. The legacy registered-app flows still read them as
# DOTENV_SETTING_KEYS.
PRIVATE_SETTING_KEYS = frozenset({"GRAPH_AUTH_METHOD", "GRAPH_REDIRECT_URI", "GRAPH_SCOPES"})


def private_settings(keys=PRIVATE_SETTING_KEYS) -> dict[str, str]:
    """The `keys` the owner-private secrets.env sets, read as data; {}
    when this is not an owner process or the file is absent or refused."""
    if not is_owner_process():
        return {}
    p = private_dir() / SECRETS_FILE
    try:
        data = read_owner_file(p)
    except FileNotFoundError:
        return {}
    except (OwnerTrustError, OSError) as e:
        _warn_once(f"owner secrets file refused: {e}")
        return {}
    return parse_env(data.decode("utf-8", errors="replace"), keys)


def load_owner_env(secret_names=SECRET_KEYS, setting_keys=DOTENV_SETTING_KEYS) -> None:
    """Fill os.environ, without overriding it, for an owner process: the
    secrets in `secret_names` by the owner_secret rule, then `setting_keys`
    from ~/.ea/.env as data."""
    for key, val in owner_secrets(secret_names).items():
        os.environ.setdefault(key, val)
    for key, val in read_env_values(ea_dir() / ".env", setting_keys).items():
        os.environ.setdefault(key, val)


def private_secrets() -> dict[str, str]:
    """The owner-private secrets file, checked and parsed; {} when this is
    not an owner process or the file is absent or refused."""
    if not is_owner_process():
        return {}
    p = private_dir() / SECRETS_FILE
    try:
        data = read_owner_file(p)
    except FileNotFoundError:
        return {}
    except (OwnerTrustError, OSError) as e:
        _warn_once(f"owner secrets file refused: {e}")
        return {}
    return parse_env(data.decode("utf-8", errors="replace"))


def legacy_secrets(path=None) -> dict[str, str]:
    """The legacy secrets file (default ~/.ea/.env.secrets), accepted only as
    a regular file, not a symlink, owned by this euid and not writable by
    group or others; {} otherwise."""
    p = Path(path) if path is not None else ea_dir() / LEGACY_SECRETS_FILE
    try:
        data = read_owner_file(p, check_dir=False)
    except FileNotFoundError:
        return {}
    except (OwnerTrustError, OSError) as e:
        if is_owner_process():
            _warn_once(f"legacy secrets file refused: {e}")
        return {}
    return parse_env(data.decode("utf-8", errors="replace"))


def owner_secret(name: str, *, env: Mapping[str, str] | None = None,
                 legacy=None) -> str:
    """One secret by the rule: `env` (default os.environ), then the private
    secrets.env, then the checked legacy file (`legacy`, default
    ~/.ea/.env.secrets). "" when none has it."""
    if name not in SECRET_KEYS:
        raise ValueError(f"{name} is not a known secret (owner_trust.SECRET_KEYS)")
    val = (os.environ if env is None else env).get(name, "")
    if val:
        return val
    val = private_secrets().get(name, "")
    if val:
        return val
    return legacy_secrets(legacy).get(name, "")


def owner_secrets(names=SECRET_KEYS, *, env: Mapping[str, str] | None = None,
                  legacy=None) -> dict[str, str]:
    """Every secret in `names` that the rule finds, as a dict."""
    env = os.environ if env is None else env
    found = {**legacy_secrets(legacy), **private_secrets()}
    out = {}
    for name in names:
        if name not in SECRET_KEYS:
            raise ValueError(f"{name} is not a known secret (owner_trust.SECRET_KEYS)")
        val = env.get(name, "") or found.get(name, "")
        if val:
            out[name] = val
    return out


# ── chat trust settings ───────────────────────────────────────────────

def owner_chat_block() -> dict | None:
    """The chat block from `<private_dir>/chat.json` for an owner process;
    None for any other process. Raises OwnerTrustError when the file is
    absent (naming the seed step), fails the checks or does not hold a JSON
    object: the owner never falls back to the resident's copy."""
    if not is_owner_process():
        return None
    p = private_dir() / CHAT_FILE
    try:
        data = read_owner_file(p)
    except FileNotFoundError:
        raise OwnerTrustError(
            f"{p} is missing. An owner process takes the chat settings (frontend, owner "
            f"id, web chat address) only from it, never from ea-config.json in ea-bot "
            f"space. Create "
            f"it as the owner: python3 preprocessor/owner_trust.py seed --chat (the root "
            f"step deploy/harden-permissions.sh runs the seed)") from None
    try:
        block = json.loads(data)
    except ValueError as e:
        raise OwnerTrustError(f"{p} is not valid JSON: {e}") from None
    if not isinstance(block, dict):
        raise OwnerTrustError(f"{p} must hold the chat block as a JSON object")
    return block


def owner_routing_block() -> dict | None:
    """The routing block from `<private_dir>/routing.json` for an owner
    process (model_routing.py writes it); None for any other process and
    when the file is absent. Raises OwnerTrustError when the file fails
    the checks or does not hold a JSON object."""
    if not is_owner_process():
        return None
    p = private_dir() / ROUTING_FILE
    try:
        data = read_owner_file(p)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise OwnerTrustError(f"{p} is unreadable: {e}") from None
    try:
        block = json.loads(data)
    except ValueError as e:
        raise OwnerTrustError(f"{p} is not valid JSON: {e}") from None
    if not isinstance(block, dict):
        raise OwnerTrustError(f"{p} must hold the routing block as a JSON object")
    return block


# ── the owner's own name ──────────────────────────────────────────────

def owner_profile_name() -> str | None:
    """The display name in `<private_dir>/profile.json` for an owner
    process: the name poll_filler may put on an outside poll, which the
    outbound review checks each poll submission against. None for any
    other process, when the file is absent, or when it fails the checks or
    names no one."""
    if not is_owner_process():
        return None
    try:
        doc = json.loads(read_owner_file(private_dir() / PROFILE_FILE))
    except (OSError, OwnerTrustError, ValueError):
        return None
    name = doc.get("name") if isinstance(doc, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else None


# ── CLI ───────────────────────────────────────────────────────────────

def _seed_secrets(priv: Path, tree: Path) -> int:
    target = priv / SECRETS_FILE
    if target.exists():
        check_owner_file(target)
        print(f"  secrets: {target} exists, kept")
        return 0
    legacy = tree / LEGACY_SECRETS_FILE
    try:
        data = read_owner_file(legacy, check_dir=False)
    except FileNotFoundError:
        print(f"  secrets: no {legacy}; create {target} (mode 600) by hand if a secret is needed")
        return 0
    except OwnerTrustError as e:
        print(f"  secrets: REFUSED to copy {legacy}: {e}", file=sys.stderr)
        return 1
    write_owner_file(target, data, mode=0o600)
    names = sorted(parse_env(data.decode("utf-8", errors="replace"), keys=None))
    print(f"  secrets: {target} created from {legacy} (keys: {', '.join(names) or 'none'})")
    return 0


def _read_tree_json(path: Path) -> dict:
    """A JSON file in resident space, read as data and never through a
    symlink. Raises OSError or ValueError."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        doc = json.loads(_read_fd(fd))
    finally:
        os.close(fd)
    return doc if isinstance(doc, dict) else {}


# The seed copies trust settings out of ea-bot space once. Every value is
# shown, and each one the owner side trusts is typed back by the operator
# (or passed on the command line) before the file is written. Tests replace
# these two.
_prompt = input


def _interactive() -> bool:
    """True when a prompt on stdin can be answered: stdin is a terminal and
    this process is that terminal's foreground job. Under two sudo hops
    (the macOS installer's `sudo bash`, then its `sudo -u <owner>`), each
    sudo allocates a pseudo-terminal, stdin is a terminal, and the typed
    keys never reach a reader that is not the foreground job of its own
    terminal: a prompt there waits forever (2026-11-09). Such a process
    takes the non-interactive path and names the flags instead."""
    try:
        if not sys.stdin.isatty():
            return False
        return os.tcgetpgrp(sys.stdin.fileno()) == os.getpgrp()
    except (AttributeError, ValueError, OSError):
        return False


def _flat(block, prefix: str = "") -> list[tuple[str, str]]:
    """Every leaf of a JSON object as (dotted key, value), sorted."""
    out = []
    if isinstance(block, dict):
        for k in sorted(block, key=str):
            out += _flat(block[k], f"{prefix}{k}.")
    else:
        out.append((prefix[:-1], block if isinstance(block, str) else json.dumps(block)))
    return out


# What each trusted value is and what a wrong one would do, shown before the
# operator is asked to type it back; _help puts the assistant's name in
# place of {assistant}.
CONFIRM_HELP = {
    "frontend": ("the chat platform the bot uses (web or slack)",
                 "a wrong one points the bot at another platform"),
    "owner_user_id": ("your own Slack member id",
                      "only this id can approve a Send, Create or Publish card; a wrong one "
                      "lets that account approve"),
    "web.public_url": ("the address you open the web chat at: your tailnet host and the "
                       "chat's own HTTPS port",
                       "the bot answers only requests made to this address, so a wrong one "
                       "lets a page at that address reach your chat"),
    "web.port": ("the loopback port the bot serves the web chat on",
                 "your `tailscale serve` line forwards to it; a wrong one serves the chat "
                 "where another program expects its own port"),
    "web.tailscale_login": ("your Tailscale login, as `tailscale whois` shows it",
                            "a request from this login is you: it reads every draft and "
                            "presses Send, so a wrong one gives that to another login"),
    "web.pair_token_file": ("the file that holds the web chat's pairing token",
                            "whoever reads it can pair a browser as you, so it must stay in "
                            "your private directory"),
    "web.store_path": ("the file the web chat keeps its messages in",
                       "the chat's private socket lies beside it, and root points "
                       "`tailscale serve` there, so it must be in a folder only you can open"),
    "web.unix_socket": ("the private socket `tailscale serve` reaches the web chat on",
                        "root points your tailnet address at this path, so a wrong one "
                        "hands your browser's requests to whatever program opens it"),
    "ea_managed_calendar_id": ("the EA-Managed calendar: the one calendar {assistant} may write "
                               "without asking you",
                               "your own cron copies your schedule there every 30 minutes, so a "
                               "wrong one sends your schedule to another calendar"),
    "ea_managed_account": ("the Google account that holds the EA-Managed calendar",
                           "that account's sign-in is used for those writes"),
    "name": ("the only name {assistant} may put on a Doodle or When2Meet poll",
             "a wrong one lets polls be filled in under another name"),
}


def _assistant() -> str:
    """The assistant's name (brand.py, which reads through this module, so
    it is imported here and not at the top)."""
    try:
        try:
            import brand
        except ModuleNotFoundError:  # imported as preprocessor.owner_trust
            from preprocessor import brand
        return brand.assistant()
    except Exception:  # noqa: BLE001 - a prompt always gets a name
        return "Tacitus"


def _help(key: str) -> tuple[str, str] | None:
    """CONFIRM_HELP's entry for `key`, with the assistant's name in it."""
    h = CONFIRM_HELP.get(key)
    return None if h is None else tuple(t.replace("{assistant}", _assistant()) for t in h)


def _confirm(what: str, shown: list[tuple[str, str]],
             must: list[tuple[str, str, str]], given: dict) -> dict | None:
    """Show every value in `shown`; for each (key, value, flag) in `must`,
    take the value passed on the command line (`given[key]`), or explain the
    value and have the operator type the shown value back. Returns {key:
    confirmed value}, or None (with the reason on stderr) when a value is
    not confirmed."""
    name = _assistant()
    print(f"  {what}: these values were copied from the config of {name}, which {name}")
    if all(given.get(key) is not None for key, _, _ in must):
        print("  can edit. Each one below was confirmed before this step.")
    else:
        print("  can edit. Your processes will trust them from now on, so check that each")
        print("  is yours. Type a value back exactly to confirm it; press Enter to stop")
        print("  without writing anything.")
    for key, val in shown:
        print(f"    {key} = {val}")
    out: dict = {}
    for key, val, flag in must:
        if given.get(key) is not None:
            out[key] = str(given[key]).strip()
            note = "" if out[key] == val else " (not the value shown above)"
            print(f"    {key}: {out[key]!r} from {flag}{note}")
            continue
        h = _help(key)
        if h and _interactive():
            print(f"\n  {key}: {h[0]}.")
            print(f"    Why it matters: {h[1]}.")
        if not _interactive():
            print(f"  {what}: NOT written. Confirm each trusted value: run the seed at a "
                  f"terminal and type it back, or pass "
                  f"{' '.join(f for _, _, f in must)}", file=sys.stderr)
            return None
        try:
            typed = _prompt(f"  type the value of {key} back to confirm it is yours: ").strip()
        except EOFError:
            typed = ""
        if not typed or typed != val:
            print(f"  {what}: NOT written: {key} was not confirmed. Pass {flag} with the "
                  f"right value, or fix ea-bot's copy and seed again", file=sys.stderr)
            return None
        out[key] = typed
    return out


def _seed_calendar(priv: Path, tree: Path, *, required: bool = True,
                   given: dict | None = None) -> int:
    """calendars.json: the EA-Managed calendar id the mediator lets the
    resident write without a button, and the Google account that holds it.
    Copied once, by the owner, from what the installer put in
    scheduling-preferences.json; after that only this file is read on the
    owner side (mail_mediation.owner_ea_managed_calendar_id,
    google_calendar_client.ea_managed_target). A file from before the
    account key gets the account added; its calendar id is kept."""
    target = priv / CALENDARS_FILE
    if target.exists():
        doc = json.loads(read_owner_file(target))
        print(f"  calendar: {target} exists, kept")
        if isinstance(doc, dict) and doc.get("ea_managed_calendar_id") \
                and not doc.get("ea_managed_account"):
            # A file seeded before the account key: add the account only.
            # The calendar id stays the owner's.
            try:
                ea = _read_tree_json(tree / "config" / "scheduling-preferences.json").get(
                    "ea_managed_calendar") or {}
            except (OSError, ValueError):
                ea = {}
            acct = str((ea or {}).get("email") or "").strip() if isinstance(ea, dict) else ""
            given_acct = (given or {}).get("ea_managed_account")
            ok = None
            if acct or given_acct is not None:
                ok = _confirm("calendar account", [("ea_managed_account", acct)],
                              [("ea_managed_account", acct, "--calendar-account")],
                              {"ea_managed_account": given_acct})
            if ok and ok.get("ea_managed_account"):
                doc["ea_managed_account"] = ok["ea_managed_account"]
                write_owner_file(target, json.dumps(doc, indent=2) + "\n", mode=0o600)
                print(f"  calendar: added ea_managed_account to {target}")
    else:
        given = dict(given or {})
        flag_id = given.get("ea_managed_calendar_id")
        conf = tree / "config" / "scheduling-preferences.json"
        cal, ea = "", {}
        try:
            ea = _read_tree_json(conf).get("ea_managed_calendar") or {}
            cal = str((ea or {}).get("calendar_id") or "").strip() if isinstance(ea, dict) else ""
        except (OSError, ValueError) as e:
            if flag_id is None:
                print(f"  calendar: cannot read {conf}: {e}",
                      file=sys.stderr if required else sys.stdout)
                return 1 if required else 0
        if not cal and flag_id is None:
            print(f"  calendar: no ea_managed_calendar.calendar_id in {conf}; "
                  f"docs/SETUP.md 'The EA-Managed calendar', then `owner_trust.py seed --calendar`",
                  file=sys.stderr if required else sys.stdout)
            return 1 if required else 0
        acct = str((ea or {}).get("email") or "").strip() if isinstance(ea, dict) else ""
        must = [("ea_managed_calendar_id", cal, "--calendar-id")]
        if acct or given.get("ea_managed_account") is not None:
            must.append(("ea_managed_account", acct, "--calendar-account"))
        ok = _confirm("calendar", [("ea_managed_calendar_id", cal), ("ea_managed_account", acct)],
                      must, given)
        if ok is None or not ok["ea_managed_calendar_id"]:
            return 1 if required else 0
        doc = {"ea_managed_calendar_id": ok["ea_managed_calendar_id"]}
        if ok.get("ea_managed_account"):
            doc["ea_managed_account"] = ok["ea_managed_account"]
        write_owner_file(target, json.dumps(doc, indent=2) + "\n", mode=0o600)
        print(f"  calendar: {target} created")
    print("  CONFIRM this is the EA-Managed calendar you created (the mediator lets the")
    print("  resident write this calendar, and only this one, without a button):")
    print(f"    ea_managed_calendar_id = {doc.get('ea_managed_calendar_id', '')}")
    print(f"    ea_managed_account     = {doc.get('ea_managed_account', '')}")
    print(f"  If it is not, fix {target}.")
    return 0


# The chat front ends the seed copies: the bot's own web chat (self-hosted)
# and Slack. A block that names another one is refused.
SEED_FRONTENDS = ("web", "slack")

# The chat keys the owner side trusts: (key in the confirm step, path in the
# block, command-line flag). The owner id applies only to a slack frontend;
# its value comes from EA_SLACK_OWNER_ID in ~/.ea/.env.
CHAT_TRUSTED = (("frontend", ("frontend",), "--chat-frontend"),
                ("owner_user_id", ("slack", "owner_user_id"), "--chat-owner-id"))


# The web chat keys (docs/webchat.md, Config): (key in the confirm step,
# key in the `web` block, flag). They decide which address the bot answers
# to, who signs in, where the pairing token lives and which socket root
# gives to `tailscale serve`, so each one set in ea-bot's copy or passed
# with its flag is confirmed like the frontend; the store, the socket and
# the token file must lie outside the resident's tree.
CHAT_WEB = (("web.public_url", "public_url", "--chat-public-url"),
            ("web.port", "port", "--chat-port"),
            ("web.tailscale_login", "tailscale_login", "--chat-tailscale-login"),
            ("web.pair_token_file", "pair_token_file", "--chat-pair-token-file"),
            ("web.store_path", "store_path", "--chat-store-path"),
            ("web.unix_socket", "unix_socket", "--chat-unix-socket"))
WEB_DEFAULT_PORT = 8470


def runs_web(block: dict, frontend: str | None = None) -> bool:
    """True when the chat block runs the web chat, alone or as the shadow."""
    return (frontend or block.get("frontend")) == "web" or block.get("shadow") == "web"


def _web_must(web: dict, given: dict) -> list[tuple[str, str, str]]:
    """The web values to confirm: each one set in ea-bot's copy or passed
    on the command line."""
    must = []
    for key, wkey, flag in CHAT_WEB:
        val = web.get(wkey)
        val = "" if val is None else str(val)
        if val or given.get(key) is not None:
            must.append((key, val, flag))
    return must


def socket_dir_problem(directory, tree=None, *, private: bool = True) -> str | None:
    """Why root may not point `tailscale serve` at a socket in `directory`,
    or None. The test the web chat applies before it opens its socket
    (web_frontend._start_unix), and the way to the folder: it lies outside
    every tree the resident controls and outside the resident's home; when
    it exists it is a real directory of this euid's, with no permission for
    group or others (`private`; otherwise only no write for them); and each
    folder above it belongs to root or this euid and takes no write from
    others or from a group with another member, so no other account can
    put a folder of its own at this path. A sticky folder above (/tmp)
    counts only when the entry in it exists and is root's or this euid's."""
    d = str(directory)
    if not os.path.isabs(d):
        return f"{d!r} is not an absolute path"
    roots = list(resident_roots(*((tree,) if tree else ())))
    try:
        roots.append(Path(os.path.realpath(resident_home())))
    except (OSError, ValueError):
        pass
    root = inside_roots(d, [r for r in roots if str(r) not in ("/", "")])
    if root is not None:
        return f"{d} is inside {root}, which the resident controls"
    euid = os.geteuid()
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        st = None
    except OSError as e:
        return f"{d}: {e.strerror or e}"
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return f"{d} is not a real directory"
        if st.st_uid != euid:
            return f"{d} is owned by uid {st.st_uid}, not by you (uid {euid})"
        if st.st_mode & (0o077 if private else 0o022):
            return (f"{d} has mode {oct(st.st_mode & 0o777)}; it must be "
                    f"{'0700' if private else 'writable by you alone'}")
    try:
        child = Path(os.path.realpath(d))
    except (OSError, ValueError) as e:
        return f"{d}: {e}"
    for above in child.parents:
        try:
            a = os.stat(above)
        except FileNotFoundError:
            child = above
            continue
        except OSError as e:
            return f"{above}, above {d}: {e.strerror or e}"
        if a.st_uid not in (0, euid):
            return f"{above}, above {d}, is owned by uid {a.st_uid}, not by you or root"
        shared = a.st_mode & stat.S_IWOTH or (
            a.st_mode & stat.S_IWGRP and _group_has_others(a.st_gid, euid))
        if shared:
            try:
                held = bool(a.st_mode & stat.S_ISVTX) and os.lstat(child).st_uid in (0, euid)
            except OSError:
                held = False
            if not held:
                return (f"{above}, above {d}, is writable by group or others "
                        f"(mode {oct(a.st_mode & 0o7777)})")
        child = above
    return None


def web_block_refusal(web: dict, tree=None) -> str | None:
    """Why the owner side may not take this `web` block, or None: a port
    that is not one; a store or pairing token file that is relative or lies
    in the resident's tree (`resident_roots`), where the bot refuses to
    serve the web chat; or a socket, or a store the socket lies beside, in
    a folder that fails `socket_dir_problem`, where root would point
    `tailscale serve` at a path another account can open."""
    port = web.get("port")
    if port not in (None, "") and not (str(port).isdigit() and 0 < int(port) < 65536):
        return f"web.port {port!r} is not a port number"
    roots = resident_roots(*((tree,) if tree else ()))
    for wkey in ("store_path", "pair_token_file"):
        val = str(web.get(wkey) or "").strip()
        if not val:
            continue
        if not os.path.isabs(val):
            return f"web.{wkey} {val!r} is not an absolute path"
        root = inside_roots(val, roots)
        if root is not None:
            return (f"web.{wkey} {val} is inside {root}, which the resident controls; the "
                    f"bot does not serve the web chat from there. Leave it empty (the "
                    f"owner-private directory) or name a path outside that tree")
    sock = web.get("unix_socket")
    named = str(sock or "").strip()
    if sock is not None and named:
        if not _SOCKET_PATH.fullmatch(named):
            return f"web.unix_socket {named!r} is not a plain absolute path"
        why = socket_dir_problem(os.path.dirname(named), tree)
        if why:
            return (f"web.unix_socket {named}: {why}. Root gives this path to `tailscale "
                    f"serve`, so leave it out (the owner-private directory) or name a "
                    f"socket in a folder only you can open")
    store = str(web.get("store_path") or "").strip()
    if store:
        why = socket_dir_problem(os.path.dirname(store), tree)
        if why:
            return (f"web.store_path {store}: {why}. The chat's private socket lies beside "
                    f"the store, and root gives that path to `tailscale serve`, so leave "
                    f"it out (the owner-private directory) or name a file in a folder "
                    f"only you can open")
    return None


def frontend_refusal(frontend: str) -> str | None:
    """Why the owner side does not take a chat block for this frontend, or
    None."""
    if frontend in SEED_FRONTENDS:
        return None
    return (f"chat.frontend {frontend!r} is not web or slack. Set it to web (the "
            f"self-hosted web chat) or slack")


def _profile(tree: Path) -> str:
    """The mode ea-bot's ea-config.json names, an old name read as its mode
    (ea_config.resolve_profile); "" when it names none."""
    try:
        doc = _read_tree_json(tree / "config" / "ea-config.json")
    except (OSError, ValueError):
        return ""
    if not doc.get("profile"):
        return ""
    ea_config = _ea_config()
    return ea_config.resolve_profile(doc)[0] if ea_config else str(doc["profile"])


def _ea_config():
    """preprocessor/ea_config.py (the modes), or None where it is absent."""
    try:
        import ea_config
    except ModuleNotFoundError:  # imported as preprocessor.owner_trust
        try:
            from preprocessor import ea_config
        except ImportError:
            return None
    return ea_config


def _no_chat(profile: str) -> bool:
    """True for a mode with no chat (ea_config.PROFILE_FEATURES): the seed
    writes no chat.json for it. A config that names such a mode only keeps
    the file from being written, and the bot runs no frontend without it."""
    if not profile:
        return False
    ea_config = _ea_config()
    if ea_config is None:
        return profile == "reviewer"
    return not ea_config.PROFILE_FEATURES.get(profile, {}).get("chat", True)


def _chat_plan(tree: Path, given: dict,
               shown: dict | None = None) -> tuple[dict, list[tuple[str, str, str]], str | None]:
    """For a new chat.json: the block it starts from (ea-bot's copy, any
    section for another platform dropped), the values to confirm (key,
    value, flag), and why the seed refuses it (None when it takes it).
    `shown` is the block the root step's one screen showed: the seed then
    starts from it and does not read ea-bot's copy again, so a value changed
    after the screen is not taken."""
    conf = tree / "config" / "ea-config.json"
    if shown is not None:
        doc = {"chat": shown}
    else:
        try:
            doc = _read_tree_json(conf)
        except (OSError, ValueError) as e:
            return {}, [], f"cannot read the chat block from {conf}: {e}"
    block = doc.get("chat") if isinstance(doc, dict) else None
    if not isinstance(block, dict):
        block = {}
    # Of the sections, only web and slack are copied: a section for any
    # other platform is dropped, never trusted.
    block = {k: v for k, v in block.items()
             if not isinstance(v, dict) or k in SEED_FRONTENDS}
    frontend = str(given.get("frontend") or block.get("frontend") or "slack")
    why = frontend_refusal(frontend)
    if why:
        return block, [], (f"NOT written: {why} in {conf}, or pass --chat-frontend web or "
                           f"--chat-frontend slack")
    slack_owner = read_env_values(tree / ".env", ("EA_SLACK_OWNER_ID",)).get(
        "EA_SLACK_OWNER_ID", "")
    must = [("frontend", str(block.get("frontend", "slack")), "--chat-frontend")]
    if frontend == "slack":
        must.append(("owner_user_id", slack_owner, "--chat-owner-id"))
    web = block.get("web") if isinstance(block.get("web"), dict) else {}
    if runs_web(block, frontend):
        # The values that would be written: ea-bot's copy, or the flag.
        planned = {**web, **{wkey: given[key] for key, wkey, _ in CHAT_WEB
                             if given.get(key) is not None}}
        why = web_block_refusal(planned, tree)
        if why:
            return block, [], f"NOT written: {why}"
        must += _web_must(web, given)
    return block, must, None


def _seed_chat(priv: Path, tree: Path, given: dict | None = None,
               shown: dict | None = None) -> int:
    target = priv / CHAT_FILE
    slack_owner = read_env_values(tree / ".env", ("EA_SLACK_OWNER_ID",)).get(
        "EA_SLACK_OWNER_ID", "")
    if target.exists():
        block = json.loads(read_owner_file(target))
        print(f"  chat: {target} exists, kept")
        s = block.get("slack") if isinstance(block.get("slack"), dict) else {}
        if block.get("frontend", "slack") == "slack" and not s.get("owner_user_id"):
            # A chat.json from before the Slack owner id moved here.
            ok = _confirm("chat", [("EA_SLACK_OWNER_ID", slack_owner)],
                          [("owner_user_id", slack_owner, "--chat-owner-id")], given or {})
            if ok is None:
                return 1
            block["slack"] = {**s, "owner_user_id": ok["owner_user_id"]}
            write_owner_file(target, json.dumps(block, indent=2) + "\n", mode=0o600)
            print(f"  chat: slack.owner_user_id added to {target}")
    else:
        given = dict(given or {})
        profile = _profile(tree)
        if _no_chat(profile) and not any(v is not None for v in given.values()):
            print(f"  chat: the {profile} mode has no chat; {target} not written")
            return 0
        block, must, why = _chat_plan(tree, given, shown)
        if why:
            print(f"  chat: {why}", file=sys.stderr)
            return 1
        ok = _confirm("chat", _flat(block) or [("frontend", "slack")], must, given)
        if ok is None:
            return 1
        block = json.loads(json.dumps(block))
        for key, path, _ in CHAT_TRUSTED:
            if key not in ok:
                continue
            if len(path) == 1:
                block[path[0]] = ok[key]
            else:
                if not isinstance(block.get(path[0]), dict):
                    block[path[0]] = {}
                block[path[0]][path[1]] = ok[key]
        for key, wkey, _ in CHAT_WEB:
            if key in ok:
                if not isinstance(block.get("web"), dict):
                    block["web"] = {}
                val = ok[key]
                block["web"][wkey] = int(val) if wkey == "port" and val.isdigit() else val
        write_owner_file(target, json.dumps(block, indent=2) + "\n", mode=0o600)
        print(f"  chat: {target} created from the confirmed values")
    frontend = str(block.get("frontend", "slack"))
    print("  CONFIRM these are yours (the owner bot now trusts only this file):")
    print(f"    frontend      = {frontend}")
    if frontend == "slack":
        s = block.get("slack") if isinstance(block.get("slack"), dict) else {}
        print(f"    slack.owner_user_id = {s.get('owner_user_id', '')}")
    if runs_web(block):
        w = block.get("web") if isinstance(block.get("web"), dict) else {}
        print(f"    shadow        = {block.get('shadow', '')}")
        print(f"    web.public_url = {w.get('public_url', '')}")
        print(f"    web.port      = {w.get('port') or WEB_DEFAULT_PORT}")
        print(f"    web.tailscale_login = {w.get('tailscale_login', '')}")
        print(f"    web.pair_token_file = "
              f"{w.get('pair_token_file') or '(the default, beside the store)'}")
        print(f"    web.store_path = "
              f"{w.get('store_path') or '(the default, in your private directory)'}")
        if w.get("unix_socket") is not None:
            print(f"    web.unix_socket = {w.get('unix_socket') or '(off)'}")
        why = web_block_refusal(w, tree)
        if why:
            print(f"  WARNING: {why}")
    why = frontend_refusal(frontend)
    if why:
        print(f"  WARNING: the bot does not start: {why} in {target}")
    print(f"  If any value is not yours, fix {target} and restart the bot.")
    return 0


def _seed_profile(priv: Path, tree: Path, given_name: str | None = None, *,
                  required: bool = False) -> int:
    """profile.json: the user's display name, copied once by the owner from
    user-profile.json. The outbound review checks each poll submission's
    name against it; ea-bot can rewrite its own copy, not this one, so the
    name is typed back by the operator or passed with --profile-name. An
    unconfirmed name writes nothing; it fails only `seed --profile`, so the
    bare seed of the root step notes it and goes on."""
    target = priv / PROFILE_FILE
    if target.exists():
        doc = json.loads(read_owner_file(target))
        print(f"  profile: {target} exists, kept")
    else:
        conf = tree / "config" / "user-profile.json"
        name = ""
        try:
            name = str(_read_tree_json(conf).get("name") or "").strip()
        except (OSError, ValueError) as e:
            if given_name is None:
                print(f"  profile: cannot read {conf}: {e}")
                return 0
        if not name and given_name is None:
            print(f"  profile: no name in {conf}; poll submissions are not checked owner-side")
            return 0
        ok = _confirm("profile", [("name", name)], [("name", name, "--profile-name")],
                      {"name": given_name})
        if ok is None or not ok.get("name"):
            print("  profile: profile.json not written; poll submissions are not checked "
                  "owner-side until `owner_trust.py seed --profile` is confirmed")
            return 1 if required else 0
        doc = {"name": ok["name"]}
        write_owner_file(target, json.dumps(doc, indent=2) + "\n", mode=0o600)
        print(f"  profile: {target} created from {conf}")
    print(f"  CONFIRM this is your name (the only name {_assistant()} may put on an outside poll):")
    print(f"    name = {doc.get('name', '') if isinstance(doc, dict) else ''}")
    print(f"  If it is not, fix {target}.")
    return 0


# ── The root step's one screen ─────────────────────────────────────────
# deploy/apply-host.sh shows, before its first change, every value the run
# uses, and passes the confirmed ones to the seed (`seed --confirmed`), which
# then asks nothing. Of the values the seed copies from ea-bot's config,
# these are the ones a wrong copy would turn into a credential or a send path
# for ea-bot: the operator types each of them back. The others take one yes.
# The seed run on its own still has every value it trusts typed back.
TYPE_BACK = frozenset({"owner_user_id", "web.public_url", "web.port", "web.tailscale_login",
                       "web.pair_token_file", "web.store_path", "web.unix_socket",
                       "ea_managed_calendar_id"})
# The seed's flag for each value a confirmed file may carry.
CONFIRMED_FLAGS = {**{key: f"chat_{key}" for key, _, _ in CHAT_TRUSTED},
                   **{key: f"chat_web_{wkey}" for key, wkey, _ in CHAT_WEB},
                   "name": "profile_name", "ea_managed_calendar_id": "calendar_id",
                   "ea_managed_account": "calendar_account"}
_SERVE_PATH = re.compile(r"/[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*")


# The Unix socket the web chat opens for tailscale serve on Linux, beside
# its store (web_frontend.UNIX_SOCKET_FILE).
WEB_UNIX_SOCKET = "webchat-serve.sock"
_SOCKET_PATH = re.compile(r"/[A-Za-z0-9._/+@-]+")


def serve_values(block: dict, priv: Path | None = None, tree=None) -> dict | None:
    """The `tailscale serve` values of a chat block that runs the web chat:
    the HTTPS port and the path of its public_url, its loopback port, and
    `unix`, the socket the chat opens for tailscale serve on Linux (the
    block's `web.unix_socket`, else beside the store, which is in the
    owner-private directory `priv` unless the block moves it); "" when the
    block turns the socket off, its path is not a plain one, or its folder
    fails `socket_dir_problem`, and then `unix_why` says why: root never
    gets a socket path another account can open.
    None without a web chat, or with a public_url or port that is not one."""
    if not isinstance(block, dict) or not runs_web(block):
        return None
    web = block.get("web") if isinstance(block.get("web"), dict) else {}
    try:
        parts = urllib.parse.urlsplit(str(web.get("public_url") or ""))
        https = parts.port or 443
    except ValueError:
        return None
    path = parts.path.rstrip("/") or "/chat"
    port = str(web.get("port") or WEB_DEFAULT_PORT)
    if parts.scheme != "https" or not parts.hostname or not _SERVE_PATH.fullmatch(path) \
            or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    sock = web.get("unix_socket")
    own = False
    if sock is None:
        store = str(web.get("store_path") or "").strip()
        own = not store
        sock = str((Path(store).parent if store else Path(priv or private_dir())) / WEB_UNIX_SOCKET)
    sock = str(sock or "").strip()
    out = {"https_port": https, "path": path, "port": int(port), "unix": ""}
    if not sock:
        return out
    if not _SOCKET_PATH.fullmatch(sock):
        return {**out, "unix_why": f"the socket path {sock!r} is not a plain absolute path"}
    # The owner-private directory itself is made 0700 by the hardening
    # before the services start; a folder the block names must be so now.
    why = socket_dir_problem(os.path.dirname(sock), tree, private=not own)
    if why:
        return {**out, "unix_why": f"the chat's socket {sock}: {why}"}
    return {**out, "unix": sock}


def serve_args(serve: dict, unix: bool | None = None) -> str:
    """The arguments of `tailscale serve` for serve_values(). With `unix`
    (by default on Linux, where the chat opens the socket) the target is
    the chat's Unix socket, where the kernel names the process that
    connected; otherwise, and when the block has no socket, loopback TCP."""
    if unix is None:
        unix = sys.platform.startswith("linux")
    target = (f"unix:{serve['unix']}" if unix and serve.get("unix")
              else f"http://127.0.0.1:{serve['port']}{serve['path']}")
    return f"--bg --https={serve['https_port']} --set-path {serve['path']} {target}"


def seed_plan(priv: Path, tree: Path) -> dict:
    """What the bare seed would have the operator confirm, and the web
    chat's serve values: {"profile", "web" (the chat runs the web chat),
    "groups": [[title, [[key, value]]]], "must": [[key, value, flag]],
    "serve": {...} or None, "refusals": [why], "notes": [text],
    "seeded" (the owner's own chat.json gave the serve values), "chat" (the
    block of ea-bot's copy the screen shows, which the seed then starts
    from)}.
    A file already in the private dir is kept by the seed and adds nothing to
    confirm; chat.json then gives the serve values."""
    groups: list = []
    must: list = []
    refusals: list = []
    notes: list = []
    serve = None
    web = False
    seeded = False
    shown = None
    profile = _profile(tree)
    chat = priv / CHAT_FILE
    if chat.exists():
        try:
            block = json.loads(read_owner_file(chat))
            web = isinstance(block, dict) and runs_web(block)
            serve = serve_values(block, priv, tree)
            seeded = True
            if serve and serve.get("unix_why"):
                # The owner's own file: the chat opens no socket there, so
                # the route is the loopback one, and the screen says why.
                notes.append(f"{serve['unix_why']}; the chat opens no private socket there")
        except (OSError, ValueError, OwnerTrustError) as e:
            refusals.append(f"chat: {chat}: {e}")
    elif not _no_chat(profile):
        block, chat_must, why = _chat_plan(tree, {})
        if not why:
            serve = serve_values(block, priv, tree)
            if serve and serve.get("unix_why"):
                why, serve = f"NOT written: {serve['unix_why']}", None
        if why:
            refusals.append(f"chat: {why}")
        else:
            web = runs_web(block)
            shown = block
            rows = _flat(block) or [("frontend", "slack")]
            if serve:
                rows.append(("tailscale serve", serve_args(serve)))
            groups.append(("Chat", rows))
            must += chat_must
    if not (priv / CALENDARS_FILE).exists():
        try:
            ea = _read_tree_json(tree / "config" / "scheduling-preferences.json").get(
                "ea_managed_calendar") or {}
        except (OSError, ValueError):
            ea = {}
        cal = str(ea.get("calendar_id") or "").strip() if isinstance(ea, dict) else ""
        if cal:
            acct = str(ea.get("email") or "").strip()
            groups.append(("Calendar", [("ea_managed_calendar_id", cal),
                                        ("ea_managed_account", acct)]))
            must.append(("ea_managed_calendar_id", cal, "--calendar-id"))
            if acct:
                must.append(("ea_managed_account", acct, "--calendar-account"))
    if not (priv / PROFILE_FILE).exists():
        try:
            name = str(_read_tree_json(tree / "config" / "user-profile.json").get("name") or "")
        except (OSError, ValueError):
            name = ""
        if name.strip():
            groups.append(("Profile", [("name", name.strip())]))
            must.append(("name", name.strip(), "--profile-name"))
    return {"profile": profile, "web": web,
            "groups": [[t, [list(r) for r in rows]] for t, rows in groups],
            "must": [list(m) for m in must], "serve": serve, "refusals": refusals,
            "notes": notes, "seeded": seeded, "chat": shown}


def confirm_screen(plan: dict, machine: list[tuple[str, str]], ask: bool = False) -> dict | None:
    """The root step's one screen: every value at once (`machine` first),
    then each TYPE_BACK value typed back and one yes for the rest. Asks the
    yes alone when `ask` and nothing else is to confirm. Returns {key:
    confirmed value} ({} when nothing is asked), or None when a value is not
    confirmed (the reason on stderr)."""
    name = _assistant()
    must = [tuple(m) for m in plan.get("must") or []]
    print("\nEvery value this run uses, on one screen")
    if machine:
        print("  This machine")
        for key, val in machine:
            print(f"    {key} = {val}")
    if plan.get("groups"):
        print(f"  Copied from the config setup wrote, which {name} can edit. Your own processes")
        print("  trust these from now on, so check that each one is yours.")
        for title, rows in plan["groups"]:
            print(f"  {title}")
            for key, val in rows:
                print(f"    {key} = {val}")
    if not must and not ask:
        return {}
    if not _interactive():
        print("  NOT confirmed: this needs a terminal. Run the command in a terminal of your "
              "own; nothing was changed.", file=sys.stderr)
        return None
    out: dict = {}
    typed = [m for m in must if m[0] in TYPE_BACK]
    if typed:
        print(f"\n  Type each value below back. A wrong one would hand {name}'s account your Send")
        print("  button or a credential. Press Enter on an empty line to stop; nothing changes.")
    for key, val, _flag in typed:
        h = _help(key)
        if h:
            print(f"\n  {key}: {h[0]}.")
            print(f"    Why it matters: {h[1]}.")
        try:
            got = _prompt(f"  type the value of {key} back: ").strip()
        except EOFError:
            got = ""
        if not got or got != val:
            print(f"  NOT confirmed: {key} was not typed back as shown. Nothing was changed. "
                  f"Correct it in setup and run this again.", file=sys.stderr)
            return None
        out[key] = got
    try:
        yes = _prompt("\n  Are the other values above yours? Type yes to go on: ").strip().lower()
    except EOFError:
        yes = ""
    if yes != "yes":
        print("  NOT confirmed: nothing was changed.", file=sys.stderr)
        return None
    for key, val, _flag in must:
        out.setdefault(key, val)
    return out


def _confirmed_values(path: str, priv: Path) -> dict:
    """The {key: value} a confirm run wrote to `path`. The file must lie in
    the owner-private directory `priv` itself, and it is read through that
    directory, never through the directory the path names: the directory
    and the file are then checked on their open descriptors (owned by this
    euid, writable by no one else, no symlink, one link). A file anywhere
    else is refused whatever its owner, its mode or the umask that made its
    directory."""
    p = Path(path)
    try:
        inside = p.parent.resolve() == priv.resolve()
    except (OSError, RuntimeError):
        inside = False
    if not inside or p.name in ("", ".", ".."):
        raise OwnerTrustError(f"{path} is not in the owner-private directory {priv}; "
                              f"only a file `confirm --out` wrote there is taken")
    doc = json.loads(read_owner_file(priv / p.name))
    given = doc.get("given") if isinstance(doc, dict) else None
    if not isinstance(given, dict):
        raise ValueError(f"{path} has no confirmed values")
    return {k: str(v) for k, v in given.items() if k in CONFIRMED_FLAGS and v is not None}


def _confirmed_chat(path: str, priv: Path) -> dict | None:
    """The chat block the confirm run's screen showed, from the same file
    (read as _confirmed_values reads it); None when it showed none."""
    doc = json.loads(read_owner_file(priv / Path(path).name))
    block = doc.get("chat") if isinstance(doc, dict) else None
    return block if isinstance(block, dict) else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="owner trust checks and the private-dir seed")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("secret", help="print one secret for capture (exit 1 if none)")
    p.add_argument("name", choices=sorted(SECRET_KEYS))
    p = sub.add_parser("seed", help="create secrets.env, chat.json, calendars.json and "
                                    "profile.json in the private dir when missing")
    p.add_argument("--ea-dir", default=None, help="the EA tree (default: EA_DIR or ~/.ea)")
    p.add_argument("--secrets", action="store_true", help="only secrets.env")
    p.add_argument("--chat", action="store_true", help="only chat.json")
    p.add_argument("--calendar", action="store_true", help="only calendars.json")
    p.add_argument("--profile", action="store_true", help="only profile.json")
    for key, _, flag in CHAT_TRUSTED:
        p.add_argument(flag, dest=f"chat_{key}", default=None,
                       help=f"the chat {key} to write, confirmed without a prompt")
    for key, wkey, flag in CHAT_WEB:
        p.add_argument(flag, dest=f"chat_web_{wkey}", default=None,
                       help=f"the web chat's {wkey} to write, confirmed without a prompt")
    p.add_argument("--profile-name", dest="profile_name", default=None,
                   help="the display name for profile.json, confirmed without a prompt")
    p.add_argument("--calendar-id", dest="calendar_id", default=None,
                   help="the EA-Managed calendar id to write, confirmed without a prompt")
    p.add_argument("--calendar-account", dest="calendar_account", default=None,
                   help="the Google account that holds it, confirmed without a prompt")
    p.add_argument("--confirmed", default=None, metavar="FILE",
                   help="the values a `confirm` run wrote, a file in the owner-private "
                        "directory: each one is confirmed without a prompt; a flag above "
                        "wins over it")
    p = sub.add_parser("plan", help="print, as JSON, what the bare seed would have the "
                                    "operator confirm and the web chat's serve values")
    p.add_argument("--ea-dir", default=None, help="the EA tree (default: EA_DIR or ~/.ea)")
    p = sub.add_parser("confirm", help="the root step's one screen: show every value, have "
                                       "the ones that matter typed back, write them to FILE")
    p.add_argument("--ea-dir", default=None, help="the EA tree (default: EA_DIR or ~/.ea)")
    p.add_argument("--out", required=True, metavar="FILE",
                   help="where the confirmed values go (in the private dir, mode 600)")
    p.add_argument("--show", action="append", default=[], metavar="LABEL=VALUE",
                   help="a value of the run to show first (repeatable)")
    p.add_argument("--ask", action="store_true",
                   help="ask for a yes even when no value needs confirming")
    p = sub.add_parser("token-modes", help="set every harvested token file in the auth "
                                           "directory to the mail mediation rule")
    p.add_argument("--ea-dir", default=None, help="the EA tree (default: EA_DIR or ~/.ea)")
    a = ap.parse_args(argv)
    if a.cmd == "secret":
        val = owner_secret(a.name)
        if not val:
            return 1
        sys.stdout.write(val + "\n")
        return 0
    if a.cmd == "token-modes":
        auth = (Path(a.ea_dir) if a.ea_dir else ea_dir()) / "auth"
        done, problems = fix_token_modes(auth)
        mode, gid = token_file_mode()
        for path in done:
            print(f"  {path}: mode {oct(mode)}"
                  f"{' group ea (no mail mediation)' if gid is not None else ''}")
        for line in problems:
            print(f"  REFUSED {line}", file=sys.stderr)
        if not done and not problems:
            print(f"  no harvested token file in {auth}")
        return 1 if problems else 0
    priv, tree = private_dir(), Path(a.ea_dir) if a.ea_dir else ea_dir()
    if a.cmd == "plan":
        # A read: the private dir is not made here (apply-host.sh --plan
        # changes nothing).
        print(json.dumps(seed_plan(priv, tree)))
        return 0
    try:
        priv.mkdir(mode=0o700, exist_ok=True)
        check_owner_dir(priv)
    except (OSError, OwnerTrustError) as e:
        print(f"  private dir {priv}: {e}", file=sys.stderr)
        return 1
    if a.cmd == "confirm":
        plan = seed_plan(priv, tree)
        for why in plan["refusals"]:
            print(f"  {why}", file=sys.stderr)
        if plan["refusals"]:
            print("  NOT confirmed: nothing was changed.", file=sys.stderr)
            return 1
        machine = [tuple(s.split("=", 1)) for s in a.show if "=" in s]
        given = confirm_screen(plan, machine, ask=a.ask)
        if given is None:
            return 1
        out = Path(a.out)
        if out.parent.resolve() != priv.resolve():
            print(f"  --out must name a file in {priv}", file=sys.stderr)
            return 1
        write_owner_file(out, json.dumps({"given": given, "serve": plan["serve"],
                                          "chat": plan.get("chat")}, indent=1)
                         + "\n", mode=0o600)
        return 0
    shown_chat = None
    if a.confirmed:
        try:
            confirmed = _confirmed_values(a.confirmed, priv)
            shown_chat = _confirmed_chat(a.confirmed, priv)
        except (OSError, ValueError, OwnerTrustError) as e:
            print(f"  --confirmed {a.confirmed}: {e}", file=sys.stderr)
            return 1
        for key, value in confirmed.items():
            if getattr(a, CONFIRMED_FLAGS[key], None) is None:
                setattr(a, CONFIRMED_FLAGS[key], value)
    every = not (a.secrets or a.chat or a.calendar or a.profile)
    rc = 0
    try:
        if a.secrets or every:
            rc |= _seed_secrets(priv, tree)
        if a.chat or every:
            given = {key: getattr(a, f"chat_{key}") for key, _, _ in CHAT_TRUSTED}
            given.update({key: getattr(a, f"chat_web_{wkey}") for key, wkey, _ in CHAT_WEB})
            rc |= _seed_chat(priv, tree, given, shown_chat)
        if a.calendar or every:
            # The root step runs the bare seed before step 4d may be done;
            # a missing id is then a note, not a failure.
            rc |= _seed_calendar(priv, tree, required=bool(a.calendar),
                                 given={"ea_managed_calendar_id": a.calendar_id,
                                        "ea_managed_account": a.calendar_account})
        if a.profile or every:
            rc |= _seed_profile(priv, tree, a.profile_name, required=bool(a.profile))
    except (OSError, OwnerTrustError, ValueError) as e:
        print(f"  seed failed: {e}", file=sys.stderr)
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
