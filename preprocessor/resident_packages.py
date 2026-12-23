"""The owner's side of a release's packages for the assistant account
(docs/updates.md, "New packages": "The assistant's copy").

The assistant account's tool calls run from that account's own copy of
the code on its own Python environment (`<its home>/ea-system/.venv`).
The folder the updater fills for the owner's interpreter, `.packages`,
is for another environment, so the hook there does not take it. The
updater (scripts/update.py, install_resident) fills a second folder of
the same release, `.packages.resident`, from the same signed pinned list
with the same checks (scripts/pinned_packages.py), for what the
assistant's environment lacks, and writes `.packages.resident.json`.
Both stay in the release, which the owner holds and the assistant's
account reads and cannot write; preprocessor/release_packages.py takes
the folder in the assistant's processes.

The owner never runs the assistant's interpreter or its pip: that
environment is in the assistant's home, where its account writes. This
module reads what the environment holds as data, and only this much:

  - the names in the venv, `lib/pythonX.Y` and its `site-packages`,
    opened one name at a time with no link followed;
  - the `<name>-<version>.dist-info` folder names there;
  - the first field of each line of their RECORD files (which top-level
    name a distribution provides), regular files only, bounded.

A false answer there changes what the updater puts in the assistant's
folder, or that it puts nothing: verified files of the signed list
either way, which only the assistant's processes take. It never changes
what an owner process imports and never holds an update.

Standard library only.
"""
from __future__ import annotations

import importlib.metadata
import io
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import NamedTuple

TARGET = ".packages.resident"
MANIFEST = ".packages.resident.json"
MAX_NAMES = 20_000
MAX_RECORD = 4_000_000
MAX_RECORDS_TOTAL = 16_000_000
# The top-level names kept from every RECORD together; past it the
# environment reads as none (a real one holds a few thousand).
MAX_TOPS = 50_000
# A version longer than this is no version: the folder is passed by, so
# no long word from the assistant's space reaches the owner's reports.
MAX_VERSION = 40

_LIB = re.compile(r"^python(3)\.([0-9]{1,3})$")
_DIST = re.compile(r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._]*[A-Za-z0-9])?)-"
                   r"(?P<version>[0-9][A-Za-z0-9_.!+]{0,%d})\.dist-info$" % (MAX_VERSION - 1))
_DIR = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_FILE = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class Venv(NamedTuple):
    """What the assistant's environment says it is and holds."""
    prefix: str                     # the venv's folder, links resolved
    python: str                     # the cache tag its lib folder names (cpython-312)
    versions: dict                  # {normalized name: version}
    owners: dict                    # {top-level name: [distribution names]}
    base: str = ""                  # the folder of the interpreter its pyvenv.cfg names ("" when none)

    def version(self, name: str) -> str:
        """importlib.metadata.version's answer for this environment."""
        try:
            return self.versions[normalize(name)]
        except KeyError:
            raise importlib.metadata.PackageNotFoundError(name) from None


def _vkey(version: str) -> tuple:
    out = []
    for piece in version.split("."):
        m = re.match(r"\d+", piece)
        if not m:
            break
        out.append(int(m.group()))
    return tuple(out)


class _TooMany(Exception):
    """The RECORD files name more top-level names than MAX_TOPS."""


def _record_tops(site_fd: int, info: str, budget: list) -> list[str]:
    """The top-level names the RECORD of `info` lists; [] when it has no
    regular RECORD within the bounds. `budget` is [bytes left, names
    left] for the whole environment: a RECORD past the bytes is passed
    by, and names past the count raise _TooMany. The lines are walked
    one at a time, so the memory held is the file's text and the names
    kept, never a list of every line."""
    try:
        d = os.open(info, _DIR, dir_fd=site_fd)
    except OSError:
        return []
    try:
        try:
            fd = os.open("RECORD", _FILE, dir_fd=d)
        except OSError:
            return []
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > min(MAX_RECORD, budget[0]):
                return []
            budget[0] -= st.st_size
            with os.fdopen(fd, "rb", closefd=False) as fh:
                data = fh.read(MAX_RECORD + 1)
            if len(data) > MAX_RECORD:
                return []
        finally:
            os.close(fd)
    except OSError:
        return []
    finally:
        os.close(d)
    tops = set()
    for raw in io.BytesIO(data):
        first = raw.split(b",", 1)[0][:1024].decode("utf-8", errors="replace").strip().strip('"')
        parts = first.split("/")
        top = parts[0]
        if not top or top in ("..", ".", "__pycache__", "bin") or top.endswith((".dist-info", ".data")):
            continue
        tops.add(top if len(parts) > 1 else top.split(".")[0])
        if len(tops) > budget[1]:
            raise _TooMany(info)
    budget[1] -= len(tops)
    return sorted(tops)


def _names(fd: int, limit: int = MAX_NAMES) -> list[str] | None:
    """The names in an open folder; None past `limit`."""
    out = []
    with os.scandir(fd) as it:
        for e in it:
            out.append(e.name)
            if len(out) > limit:
                return None
    return out


MAX_CFG = 8192


def _cfg_home(top: int) -> str:
    """The `home` line of the venv's `pyvenv.cfg`: the folder of the
    interpreter the environment was made from. "" when the file is not a
    regular file, is too long or has no such line. Read as data, no link
    followed."""
    try:
        fd = os.open("pyvenv.cfg", _FILE, dir_fd=top)
    except OSError:
        return ""
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_CFG:
            return ""
        with os.fdopen(fd, "rb", closefd=False) as fh:
            text = fh.read(MAX_CFG + 1).decode("utf-8", errors="replace")
    except OSError:
        return ""
    finally:
        os.close(fd)
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "home":
            home = value.strip()
            return home if home.startswith("/") and len(home) <= 1024 and "\n" not in home else ""
    return ""


def read_venv(venv) -> Venv | None:
    """The assistant's environment at `venv`, read as data (the module's
    docstring); None when there is none to read: no folder, no
    `bin/python3`, not exactly one `lib/python3.N`, a link on the way, or
    more names than the bounds allow."""
    try:
        prefix = os.path.realpath(str(venv))
        top = os.open(prefix, _DIR)
    except OSError:
        return None
    fds = [top]
    try:
        try:
            os.lstat("bin/python3", dir_fd=top)
            lib = os.open("lib", _DIR, dir_fd=top)
            fds.append(lib)
            libs = [n for n in _names(lib, 1000) or [] if _LIB.match(n)]
            if len(libs) != 1:
                return None
            py = os.open(libs[0], _DIR, dir_fd=lib)
            fds.append(py)
            site = os.open("site-packages", _DIR, dir_fd=py)
            fds.append(site)
            names = _names(site)
        except OSError:
            return None
        if names is None:
            return None
        m = _LIB.match(libs[0])
        versions: dict[str, str] = {}
        owners: dict[str, list[str]] = {}
        claimed: set[str] = set()
        budget = [MAX_RECORDS_TOTAL, MAX_TOPS]
        for n in sorted(names):
            d = _DIST.match(n)
            if not d:
                continue
            key, ver = normalize(d["name"]), d["version"]
            # Two folders of one name (a broken install): the lower version
            # counts, so a floor is never met by the one Python may not load.
            if key not in versions or _vkey(ver) < _vkey(versions[key]):
                versions[key] = ver
            try:
                tops = _record_tops(site, n, budget)
            except _TooMany:
                return None
            for t in tops:
                claimed.add(t)
                if key not in owners.setdefault(t, []):
                    owners[t].append(key)
        # A package or module no RECORD names (an old or hand-made install)
        # still must not be hidden by a folder that goes before it.
        for n in names:
            t = n.split(".")[0] if n.endswith((".py", ".so", ".pyd")) else n
            if t and t not in claimed and not n.endswith((".dist-info", ".data", ".egg-info", ".pth")) \
                    and t != "__pycache__":
                owners.setdefault(t, []).append("an-unrecorded-package")
        return Venv(prefix, f"cpython-{m.group(1)}{m.group(2)}", versions, owners, _cfg_home(top))
    finally:
        for fd in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


def interpreter(venv: Venv) -> dict:
    """The record's interpreter values for the assistant's environment:
    what release_packages.resident_interpreter() gives in a process of
    it, on this machine. The platform and machine are this process's (the
    same computer); an interpreter that says another one, such as a
    translated build, takes no folder."""
    return {"python": venv.python, "platform": sys.platform, "machine": os.uname().machine,
            "prefix": venv.prefix}


def _owner_record(path: Path) -> dict | None:
    """The record, when it is a regular file this account or root holds
    and no one else can write."""
    try:
        fd = os.open(str(path), _FILE)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022 \
                or st.st_size > 1_000_000:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            doc = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
    return doc if isinstance(doc, dict) else None


def record(tree) -> dict | None:
    """The record of `<tree>/.packages.resident`, when the folder and the
    record are this account's or root's alone; else None."""
    tree = Path(tree)
    try:
        st = os.lstat(tree / TARGET)
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022:
        return None
    return _owner_record(tree / MANIFEST)


def supplied(tree, venv) -> dict[str, str]:
    """{normalized name: version} of what the release at `tree` holds for
    the assistant's environment at `venv` (a path): its record names that
    venv and the Python version the venv's lib folder names. {} when it
    holds none or the record is for another environment."""
    doc = record(tree)
    if not doc:
        return {}
    try:
        prefix = os.path.realpath(str(venv))
        libs = [n for n in os.listdir(os.path.join(prefix, "lib")) if _LIB.match(n)]
    except OSError:
        return {}
    if doc.get("prefix") != prefix or len(libs) != 1:
        return {}
    m = _LIB.match(libs[0])
    if doc.get("python") != f"cpython-{m.group(1)}{m.group(2)}":
        return {}
    out = {}
    for row in doc.get("installed") or []:
        if isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("version"), str):
            out[normalize(row["name"])] = row["version"]
    return out


def taken(tree, venv) -> dict[str, str]:
    """supplied(), when the assistant's processes take the folder as far
    as the owner can tell: the copy of the code the venv is in
    (`<venv>/..`) is at the record's commit, read from its `.git/HEAD`
    with no git run (release_packages.head_commit, the hook's own
    reading). {} for a copy at another commit, one with no `.git`, or
    one whose `.git` the owner or root does not hold: the hook takes
    nothing there, so a package of the folder is not held."""
    held = supplied(tree, venv)
    if not held:
        return {}
    try:
        import release_packages
    except ModuleNotFoundError:
        from preprocessor import release_packages
    commit = (record(tree) or {}).get("commit")
    if not isinstance(commit, str) or not commit:
        return {}
    if release_packages.head_commit(os.path.dirname(os.path.abspath(str(venv)))) != commit:
        return {}
    return held


def write_record(tree, venv: Venv, rows: list[dict], release: str, commit: str, list_sha256: str,
                 at: str) -> Path:
    """Write `<tree>/.packages.resident.json` (new, 0644): the interpreter
    the folder suits, the release and its commit, and what went in."""
    doc = dict(interpreter(venv), schema=1, release=release, commit=commit, installed=rows,
               list_sha256=list_sha256, at=at)
    path = Path(tree) / MANIFEST
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.chmod(path, 0o644)
    return path


def open_to_readers(target) -> None:
    """The assistant's account reads the folder through the release's
    group: every folder and file in it readable by all, writable by the
    owner alone, whatever the updater's umask was."""
    for dirpath, dirs, files in os.walk(str(target)):
        for n in dirs + files:
            p = os.path.join(dirpath, n)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                continue
            want = (st.st_mode | 0o044 | (0o011 if stat.S_ISDIR(st.st_mode) or st.st_mode & 0o100 else 0)) & ~0o022
            if want != st.st_mode:
                os.chmod(p, stat.S_IMODE(want))
    st = os.lstat(str(target))
    os.chmod(str(target), (stat.S_IMODE(st.st_mode) | 0o755) & ~0o022)
