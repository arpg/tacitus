#!/usr/bin/env python3
"""The pinned list: the Python packages an update may install
(docs/updates.md, "New packages").

`requirements-pinned.txt` in a release names each package the updater may
install for it: one exact version, and the sha256 of every file that
version may come as, in the form pip's --require-hashes mode reads, one
entry a line (a backslash continues it):

    made-up-client==1.2.3 \\
        --hash=sha256:<64 hex digits> \\
        --hash=sha256:<64 hex digits>
    made-up-helper==0.4.0 ; sys_platform == "darwin" --hash=sha256:<64 hex digits>

`parse` takes nothing else: a URL, a path, a VCS reference, an extra, a
range, an option, an include or a comment on an entry's line refuses the
whole list. A marker after `;` may compare sys_platform, platform_machine,
platform_system, os_name, implementation_name, python_version or
python_full_version with a quoted value, the terms joined by `and` or `or`
(no parentheses).

scripts/update.py reads the list from the verified commit, after the tag's
signature checks. When the release needs a package the interpreter lacks
or holds below its floor (its requirement lists' check), each such package
must have an entry at or above that floor, or nothing is installed (`plan`).
Then, as the owner and into the new release's own folder
`<release>/.packages`, `install` installs what this machine needs and
nothing else:

  1. pip download of those entries only, `--no-deps --require-hashes
     --only-binary=:all:`, from the index on the command line, pip's own
     configuration and environment ignored, into an owner-private folder;
  2. its own check of each file (`check_wheels`): a wheel of one entry, at
     its version, with a sha256 the entry names and the tags its WHEEL file
     gives; one file per entry and nothing else;
  3. the dependencies each wheel declares (Requires-Dist, with the markers
     of this machine, no extras): one this interpreter lacks, or holds
     outside the wheel's range, needs an entry in the range, and rounds 1
     and 2 fetch it; an entry nothing needs here is never fetched, so an
     entry with no wheel for this machine stops only an install that needs
     it;
  4. pip install of the checked files offline (`--no-index --no-deps`) into
     the target;
  5. its own check of the target (`verify_target`): exactly those
     distributions at their versions, every file their RECORD names there
     with its hash, no other file; and none of their top-level packages
     would hide one another installed distribution also provides
     (`hidden`, the `google/__init__.py` case).

There is no dependency resolution against the index, and a wheel runs no
code as it installs. `import_check` then imports, in a child of the same
interpreter with the stage's folder taken, every top-level name installed
and every import the release's code makes of them.
preprocessor/release_packages.py puts the target on the path of the
release's own processes on the interpreter the record names.

    python3 scripts/pinned_packages.py check [FILE]        the list parses (default: this tree's)
    python3 scripts/pinned_packages.py line NAME==VERSION  the maintainer's entry: the sha256 of
                                                           every wheel PyPI holds for that version

Standard library only.
"""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
LIST_FILE = "requirements-pinned.txt"
# The requirement floors the list does not need to cover (what existed when
# the lint began); `lint` asks an entry only for a name or floor beyond it.
BASELINE_FILE = "requirements-pinned-baseline.txt"
REQUIREMENT_FILES = ("requirements.txt", "requirements-slack.txt")
DEFAULT_INDEX = "https://pypi.org/simple/"
# The release's own package directory and the record of what went in it,
# the names preprocessor/release_packages.py reads.
TARGET = ".packages"
MANIFEST = ".packages.json"
MAX_TEXT = 512_000
MAX_ENTRIES = 200
MAX_HASHES = 256
MAX_ROUNDS = 20
PIP_TIMEOUT_S = 900
IMPORT_TIMEOUT_S = 180
# One deadline for a whole pinned install (every download round, the install
# and the import check): well inside the timer unit's TimeoutStartSec
# (45 min, with the idle wait and the health gate), so a slow index ends as
# an InstallError and its backoff, never as a killed unit.
TOTAL_BUDGET_S = 1200

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
# A normalized public version (PEP 440): no local part, no wildcard.
_VERSION = r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
_ENTRY = re.compile(rf"^(?P<name>{_NAME})==(?P<version>{_VERSION})"
                    rf"(?: ?; ?(?P<marker>[^;]*?))?"
                    rf"(?P<hashes>(?: --hash=sha256:[0-9a-f]{{64}})+)$")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
MARKER_VARS = ("sys_platform", "platform_machine", "platform_system", "os_name",
               "implementation_name", "python_version", "python_full_version")
_ORDERED_VARS = ("python_version", "python_full_version", "implementation_version")
_TERM = re.compile(r"^(?P<var>[a-z_]+) ?(?P<op>==|!=|<=|>=|<|>) ?"
                   r"(?P<q>[\"'])(?P<val>[A-Za-z0-9._+-]*)(?P=q)$")
_WHEEL = re.compile(r"^(?P<dist>[A-Za-z0-9_.]+)-(?P<version>[A-Za-z0-9_.!+]+)"
                    r"(?:-(?P<build>[0-9][A-Za-z0-9_.]*))?"
                    r"-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl$")
# What the pip child keeps of this environment: where it is and who, the
# locale, and the proxy and certificate settings a network may need. No
# PYTHON* or PIP_* variable reaches it.
_KEEP_ENV = ("HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "USER", "LOGNAME",
             "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE")


class ListError(ValueError):
    """The pinned list is refused, whole."""


class InstallError(RuntimeError):
    """An install from the pinned list did not finish verified. `code` is a
    fixed reason (what the status file keeps); `final` says that trying the
    same release again on the same interpreter gives the same answer."""

    def __init__(self, code: str, detail: str, final: bool = False):
        super().__init__(detail)
        self.code = code
        self.final = final


class Entry(NamedTuple):
    name: str
    version: str
    hashes: tuple[str, ...]
    marker: str = ""

    @property
    def key(self) -> str:
        return normalize(self.name)

    @property
    def label(self) -> str:
        return f"{self.name}=={self.version}"


def normalize(name: str) -> str:
    """A project name as an index and pip compare it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _vkey(version: str) -> tuple[int, ...]:
    """The leading release numbers of a version: '2.34.2' -> (2, 34, 2)."""
    parts = []
    for piece in version.split("!")[-1].split("."):
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group()))
        if m.end() != len(piece):
            break
    return tuple(parts)


def _pad(a: tuple, b: tuple) -> tuple[tuple, tuple]:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def below(have: str, floor: str) -> bool:
    a, b = _pad(_vkey(have), _vkey(floor))
    return a < b


# ── the list ─────────────────────────────────────────────────────────

def _logical_lines(text: str):
    """(line number, text) of each entry, a backslash continuing it; whole
    comment lines and blank lines dropped."""
    held, start = [], 0
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if held and (not line or line.startswith("#")):
            raise ListError(f"line {start}: the entry continues into a blank or comment line")
        if not held and (not line or line.startswith("#")):
            continue
        if not held:
            start = n
        if line.endswith("\\"):
            held.append(line[:-1])
            continue
        held.append(line)
        yield start, " ".join(" ".join(held).split())
        held = []
    if held:
        raise ListError(f"line {start}: the entry continues past the end of the file")


def _marker_terms(marker: str) -> list[list[tuple[str, str, str]]]:
    text = " ".join(marker.split())
    if not text:
        raise ListError("an empty marker")
    out = []
    for alt in re.split(r" or ", text):
        terms = []
        for t in re.split(r" and ", alt):
            m = _TERM.match(t)
            if not m or m.group("var") not in MARKER_VARS:
                raise ListError(f"a marker term this list does not take: {t[:60]!r}")
            if m.group("op") not in ("==", "!=") and m.group("var") not in _ORDERED_VARS:
                raise ListError(f"{m.group('var')} compares only with == or !=")
            terms.append((m.group("var"), m.group("op"), m.group("val")))
        out.append(terms)
    return out


def parse(text: str) -> list[Entry]:
    """The entries of a pinned list's text, or ListError for the whole list."""
    if len(text) > MAX_TEXT:
        raise ListError(f"the list is over {MAX_TEXT} characters")
    entries, seen = [], set()
    for n, line in _logical_lines(text):
        m = _ENTRY.match(line)
        if not m:
            raise ListError(f"line {n}: not `name==version [; marker] --hash=sha256:...`: {line[:80]!r}")
        hashes = tuple(dict.fromkeys(_HASH.findall(m.group("hashes"))))
        if len(hashes) > MAX_HASHES:
            raise ListError(f"line {n}: more than {MAX_HASHES} hashes")
        marker = (m.group("marker") or "").strip()
        if marker:
            try:
                _marker_terms(marker)
            except ListError as e:
                raise ListError(f"line {n}: {e}") from None
        e = Entry(m.group("name"), m.group("version"), hashes, marker)
        if e.key in seen:
            raise ListError(f"line {n}: {e.name} is named twice")
        seen.add(e.key)
        entries.append(e)
        if len(entries) > MAX_ENTRIES:
            raise ListError(f"more than {MAX_ENTRIES} entries")
    return entries


def environment() -> dict:
    """The marker values of this interpreter (PEP 508), `extra` empty."""
    import platform
    impl = sys.implementation.version
    return {"sys_platform": sys.platform, "platform_machine": platform.machine(),
            "platform_system": platform.system(), "platform_release": platform.release(),
            "platform_version": platform.version(),
            "platform_python_implementation": platform.python_implementation(),
            "os_name": os.name, "implementation_name": sys.implementation.name,
            "implementation_version": f"{impl.major}.{impl.minor}.{impl.micro}",
            "python_version": "%d.%d" % sys.version_info[:2],
            "python_full_version": "%d.%d.%d" % sys.version_info[:3], "extra": ""}


def _compare(have: str, op: str, want: str, ordered: bool) -> bool:
    if op in ("in", "not in"):
        return (have in want) == (op == "in")
    if not ordered or op == "===":
        if op in ("==", "==="):
            return have == want
        if op == "!=":
            return have != want
        raise ValueError(f"{op} on a value that is no version")
    if op == "~=":
        return spec_ok(have, f"~={want}")
    a, b = _pad(_vkey(have), _vkey(want))
    return {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def marker_true(marker: str, env: dict | None = None) -> bool:
    """A marker of the list (its own narrow form)."""
    if not marker:
        return True
    env = env or environment()
    return any(all(_compare(str(env.get(var, "")), op, val, var in _ORDERED_VARS)
                   for var, op, val in alt) for alt in _marker_terms(marker))


def applicable(entries: list[Entry], env: dict | None = None) -> list[Entry]:
    env = env or environment()
    return [e for e in entries if marker_true(e.marker, env)]


def plan(entries: list[Entry], unmet, version=None, env=None) -> tuple[list[Entry], list[str]]:
    """(the entries for the requirement check's `unmet` rows (name, floor,
    installed version or ''), what the list does not cover). Each unmet
    package needs an entry that applies here at or above its floor; when
    one has none, the first is empty and the second names each. The
    dependencies they need on this machine come in `install`, from the
    wheels themselves."""
    here = {e.key: e for e in applicable(entries, env)}
    out, uncovered = [], []
    for name, floor, _have in unmet:
        e = here.get(normalize(name))
        if e is None:
            uncovered.append(f"{name} (not in the pinned list)")
        elif floor and below(e.version, floor):
            uncovered.append(f"{name} (the pinned list has {e.version}, below {floor})")
        elif e not in out:
            out.append(e)
    return ([], uncovered) if uncovered else (out, [])


# ── what a wheel declares ────────────────────────────────────────────

_CLAUSE = re.compile(r"^\s*(===|~=|==|!=|<=|>=|<|>)\s*([A-Za-z0-9_.*!+-]+)\s*$")


def spec_ok(have: str, spec: str) -> bool:
    """`have` is in the version range `spec` ('>=2,<4', '~=1.4', '==2.*').
    A clause this does not read counts as met: the import check decides."""
    spec = spec.strip()
    if spec.startswith("(") and spec.endswith(")"):
        spec = spec[1:-1]
    for clause in (c for c in spec.split(",") if c.strip()):
        m = _CLAUSE.match(clause)
        if not m:
            continue
        op, v = m.groups()
        if op == "===":
            if have != v:
                return False
            continue
        if v.endswith(".*"):
            pre = _vkey(v[:-2])
            got = (_vkey(have) + (0,) * len(pre))[:len(pre)]
            if (got == pre) != (op == "=="):
                return False
            continue
        if op == "~=":
            pre = _vkey(v)[:-1]
            if below(have, v) or (_vkey(have) + (0,) * len(pre))[:len(pre)] != pre:
                return False
            continue
        a, b = _pad(_vkey(have), _vkey(v))
        if not {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]:
            return False
    return True


_REQ = re.compile(r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?P<spec>[^;]*?)\s*"
                  r"(?:;\s*(?P<marker>.*?))?\s*$")
_MTOK = re.compile(r"\s*(?:(?P<str>'[^']*'|\"[^\"]*\")|(?P<op>===|==|!=|<=|>=|~=|<|>|not\s+in\b|in\b)"
                   r"|(?P<paren>[()])|(?P<word>[A-Za-z_][A-Za-z0-9_.]*))")


def requirement(text: str) -> tuple[str, str, str] | None:
    """(name, range, marker) of a Requires-Dist value; a direct reference
    (`name @ url`) has no range."""
    m = _REQ.match(text or "")
    if not m:
        return None
    spec = m.group("spec")
    return m.group("name"), ("" if spec.startswith("@") else spec), (m.group("marker") or "")


def dist_marker_true(marker: str, env: dict) -> bool:
    """A Requires-Dist marker (PEP 508: and, or, parentheses, the version
    and string comparisons, in), with `extra` empty. A marker this cannot
    read counts as true, so a dependency is never left out on its say."""
    toks, pos = [], 0
    text = marker.strip()
    while pos < len(text):
        m = _MTOK.match(text, pos)
        if not m or m.end() == pos:
            return True
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        toks.append((kind, " ".join(val.split()) if kind == "op" else val))
    i = 0

    def value():
        nonlocal i
        kind, v = toks[i]
        i += 1
        if kind == "str":
            return v[1:-1], False
        if kind == "word" and v in env:
            return str(env[v]), v in _ORDERED_VARS
        raise ValueError(v)

    def atom():
        nonlocal i
        if toks[i] == ("paren", "("):
            i += 1
            r = expr()
            if toks[i] != ("paren", ")"):
                raise ValueError("(")
            i += 1
            return r
        left, lv = value()
        kind, op = toks[i]
        if kind != "op":
            raise ValueError(op)
        i += 1
        right, rv = value()
        return _compare(left, op, right, lv or rv)

    def conj():
        nonlocal i
        r = atom()
        while i < len(toks) and toks[i] == ("word", "and"):
            i += 1
            r = atom() and r
        return r

    def expr():
        nonlocal i
        r = conj()
        while i < len(toks) and toks[i] == ("word", "or"):
            i += 1
            r = conj() or r
        return r

    try:
        result = expr()
        return result if i == len(toks) else True
    except (ValueError, IndexError, KeyError):
        return True


def _headers(text: str, name: str) -> list[str]:
    out = []
    for line in text.splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(":")
        if key.strip().lower() == name:
            out.append(value.strip())
    return out


def _header(text: str, name: str) -> str:
    got = _headers(text, name)
    return got[0] if got else ""


def _tags(py: str, abi: str, plat: str) -> set[str]:
    return {f"{a}-{b}-{c}" for a in py.split(".") for b in abi.split(".") for c in plat.split(".")}


def wheel_info(path: Path) -> dict:
    """{"dist", "name", "version", "tags", "requires"} of a wheel, from its
    one .dist-info folder (its METADATA and WHEEL files)."""
    try:
        with zipfile.ZipFile(path) as z:
            infos = {n.split("/", 1)[0] for n in z.namelist() if "/" in n}
            infos = {d for d in infos if d.endswith(".dist-info")}
            if len(infos) != 1:
                raise InstallError("metadata", f"{path.name} holds {len(infos)} .dist-info folders", final=True)
            info = infos.pop()
            meta = z.read(f"{info}/METADATA").decode("utf-8", "replace")
            wheel = z.read(f"{info}/WHEEL").decode("utf-8", "replace")
    except (zipfile.BadZipFile, KeyError, OSError) as e:
        raise InstallError("metadata", f"{path.name} is no readable wheel: {type(e).__name__}", final=True) from None
    return {"dist": info[:-len(".dist-info")], "name": _header(meta, "name"),
            "version": _header(meta, "version"), "tags": set(_headers(wheel, "tag")),
            "requires": _headers(meta, "requires-dist")}


def check_wheels(entries: list[Entry], folder: Path) -> list[tuple[Entry, Path, str, dict]]:
    """Each file pip downloaded: a wheel of one entry, at its version, with
    a sha256 the entry names, its .dist-info folder, METADATA and the tags
    of its WHEEL file agreeing with its name; one per entry, nothing else."""
    want = {e.key: e for e in entries}
    got: dict[str, tuple[Entry, Path, str, dict]] = {}
    for f in sorted(Path(folder).iterdir()):
        if f.is_symlink() or not f.is_file():
            raise InstallError("not-a-wheel", f"pip left {f.name}, which is not a file", final=True)
        m = _WHEEL.match(f.name)
        if not m:
            raise InstallError("not-a-wheel", f"pip left {f.name}, which is not a wheel", final=True)
        e = want.get(normalize(m.group("dist")))
        if e is None:
            raise InstallError("not-listed", f"{f.name} is not in the pinned list", final=True)
        if m.group("version").replace("_", "-") != e.version:
            raise InstallError("version", f"{f.name} is not version {e.version} of {e.name}", final=True)
        if e.key in got:
            raise InstallError("not-listed", f"pip left two files of {e.name}", final=True)
        digest = sha256_file(f)
        if digest not in e.hashes:
            raise InstallError("hash", f"{f.name}: its sha256 {digest[:16]}... is not one the pinned list names",
                               final=True)
        info = wheel_info(f)
        dist, _, ver = info["dist"].rpartition("-")
        if normalize(dist) != e.key or ver != e.version or normalize(info["name"]) != e.key \
                or info["version"] != e.version:
            raise InstallError("metadata", f"{f.name}: its metadata names {info['name']} {info['version']}",
                               final=True)
        if info["tags"] != _tags(m.group("py"), m.group("abi"), m.group("plat")):
            raise InstallError("tags", f"{f.name}: its name and its WHEEL file give other tags", final=True)
        got[e.key] = (e, f, digest, info)
    missing = [e.name for e in entries if e.key not in got]
    if missing:
        raise InstallError("download", "pip downloaded no file of " + ", ".join(missing))
    return [got[e.key] for e in entries]


# ── the pip steps ────────────────────────────────────────────────────

def requirement_text(entries: list[Entry]) -> str:
    """The file pip reads, written from the parsed entries only."""
    return "".join(f"{e.name}=={e.version} " + " ".join(f"--hash=sha256:{h}" for h in e.hashes) + "\n"
                   for e in entries)


def _cache_words(cache) -> list[str]:
    return ["--cache-dir", str(cache)] if cache else ["--no-cache-dir"]


def pip_download_words(python: str, index: str, dest, requirements, cache=None) -> list[str]:
    """pip download of exactly the entries in `requirements`: no
    dependencies, every file checked against its hashes, wheels only, from
    `index` alone; `-I` keeps the interpreter's environment, the current
    folder and the user's site-packages out of pip's own start."""
    return [python, "-I", "-m", "pip", "download", "--isolated", "--disable-pip-version-check",
            "--no-input", "--progress-bar", "off", *_cache_words(cache), "--no-deps",
            "--require-hashes", "--only-binary=:all:", "--index-url", index, "--dest", str(dest),
            "-r", str(requirements)]


def pip_install_words(python: str, target, wheels) -> list[str]:
    """pip install of the checked wheel files into `target`: offline, no
    dependencies, no bytecode written with the stage's path in it."""
    return [python, "-I", "-m", "pip", "install", "--isolated", "--disable-pip-version-check",
            "--no-input", "--progress-bar", "off", "--no-cache-dir", "--no-deps", "--no-index",
            "--only-binary=:all:", "--no-compile", "--no-warn-script-location", "--target", str(target),
            *(str(w) for w in wheels)]


def index_ok(url: str) -> bool:
    """An index the updater may name: https, or a file:// folder."""
    return isinstance(url, str) and bool(re.match(r"^(https://[^\s/]+/\S*|file:///\S+)$", url))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def child_env(environ=None) -> dict:
    """The pip child's environment: what _KEEP_ENV names, and
    PIP_CONFIG_FILE set to the null device, which makes pip read no
    configuration file at all (--isolated alone still reads the global and
    the site files)."""
    environ = os.environ if environ is None else environ
    return dict({k: v for k, v in environ.items() if k in _KEEP_ENV}, PIP_CONFIG_FILE=os.devnull)


def _pip_said(r) -> str:
    lines = [ln.strip() for ln in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith("ERROR")]
    return " ".join((errors or lines)[-2:])[:300] or f"exit {r.returncode}"


def deadline_in(seconds: float = TOTAL_BUDGET_S) -> float:
    """A deadline `seconds` from now, on the monotonic clock."""
    return time.monotonic() + seconds


def _left(deadline, timeout: float, step: str) -> float:
    """The time a step may take: its own `timeout`, or what is left to
    `deadline` (None: no deadline) when that is less. InstallError(step)
    when none is left."""
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 1:
        raise InstallError(step, f"the pinned install ran past its time budget ({TOTAL_BUDGET_S} s)")
    return min(timeout, left)


def _run_pip(run, words, common, step: str, deadline=None):
    common = dict(common, timeout=_left(deadline, common["timeout"], step))
    try:
        r = run(words, **common)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(step, f"pip {step} did not run: {type(e).__name__}") from None
    if r.returncode != 0:
        said = _pip_said(r)
        if "No module named pip" in said:
            raise InstallError("no-pip", f"this interpreter has no pip: {said}")
        raise InstallError(step, f"pip {step} failed: {said}", final="DO NOT MATCH THE HASHES" in said)
    return r


# ── the target ───────────────────────────────────────────────────────

def _record_hash(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _in_target(rel: str) -> str:
    """Where a RECORD path lands in a --target folder: as written, or, for
    a script or data file (`../../bin/x`), with its leading `..` parts
    taken off, since pip moves bin/ and the like into the target. "" for
    a path that is absolute or climbs anywhere else."""
    parts = list(Path(rel).parts)
    if not parts or Path(rel).is_absolute():
        return ""
    while parts and parts[0] == "..":
        parts.pop(0)
    if not parts or ".." in parts:
        return ""
    return str(Path(*parts))


def _record_rows(d: Path) -> list[list[str]]:
    return [r for r in csv.reader((d / "RECORD").read_text(encoding="utf-8").splitlines()) if r and r[0]]


def verify_target(target: Path, entries: list[Entry]) -> None:
    """The target holds exactly `entries` at their versions: each one's
    RECORD names files that are there with the hash it gives, and no other
    file is there, bytecode included (pip writes none with --no-compile)."""
    target = Path(target)
    want = {e.key: e for e in entries}
    listed: set[str] = set()
    found = set()
    for d in sorted(target.iterdir()):
        if not d.name.endswith(".dist-info"):
            continue
        if d.is_symlink() or not d.is_dir():
            raise InstallError("record", f"{d.name} is not a folder", final=True)
        meta = (d / "METADATA").read_text(encoding="utf-8", errors="replace")
        name, ver = _header(meta, "name"), _header(meta, "version")
        e = want.get(normalize(name))
        if e is None or ver != e.version:
            raise InstallError("record", f"{name} {ver} is in the target and not in the pinned list", final=True)
        if e.key in found:
            raise InstallError("record", f"{name} is in the target twice", final=True)
        found.add(e.key)
        for row in _record_rows(d):
            rel = _in_target(row[0])
            if not rel:
                raise InstallError("record", f"the RECORD of {name} names a file outside the target: "
                                             f"{row[0][:80]}", final=True)
            p = target / rel
            if p.is_symlink() or not p.is_file():
                raise InstallError("record", f"{rel} of {name} is missing")
            listed.add(rel)
            h = row[1] if len(row) > 1 else ""
            if h and h != _record_hash(p):
                raise InstallError("record", f"{rel} of {name} does not match its RECORD")
    missing = [e.name for e in entries if e.key not in found]
    if missing:
        raise InstallError("record", "the target lacks " + ", ".join(missing))
    for dirpath, dirs, files in os.walk(target):
        rel_dir = Path(dirpath).relative_to(target)
        for n in files:
            rel = str(rel_dir / n) if rel_dir.parts else n
            if rel not in listed:
                raise InstallError("record", f"{rel} is in the target and in no RECORD")


def _top_level(target: Path) -> list[tuple[str, bool]]:
    """(name, regular) of each top-level package or module the target
    holds: a folder with an __init__.py is regular, one without is a
    namespace portion (which merges with the others of its name)."""
    out = []
    for p in sorted(Path(target).iterdir()):
        if p.name.endswith((".dist-info", ".data")) or p.name in ("bin", "__pycache__"):
            continue
        if p.is_dir():
            out.append((p.name, (p / "__init__.py").is_file()))
        elif p.suffix == ".py" or p.suffix in (".so", ".pyd"):
            out.append((p.name.split(".")[0], True))
    return out


def hidden(target: Path, installed: set[str], owners: dict | None = None) -> list[str]:
    """Top-level names in the target that would hide a package another
    distribution of the interpreter provides: a regular package or module
    goes first on the path and ends the search for its name, so a wheel
    with `google/__init__.py` would hide every `google.*` portion the
    interpreter holds. `owners` maps a top-level name to the distributions
    that provide it (importlib.metadata.packages_distributions())."""
    owners = importlib.metadata.packages_distributions() if owners is None else owners
    out = []
    for name, regular in _top_level(target):
        others = {normalize(d) for d in owners.get(name, [])} - set(installed)
        if regular and others:
            out.append(f"{name} (which {', '.join(sorted(others))} provide)")
    return out


def _tidy_modes(top: Path) -> None:
    """No one but the owner may write what was installed."""
    for dirpath, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(dirpath, n)
            st = os.lstat(p)
            if not os.path.islink(p) and st.st_mode & 0o022:
                os.chmod(p, st.st_mode & ~0o022)
    st = os.lstat(top)
    os.chmod(top, (st.st_mode & ~0o022) | 0o755)


# ── one install ──────────────────────────────────────────────────────

def install(entries: list[Entry], needed: list[Entry], target: Path, work: Path, *,
            index: str = DEFAULT_INDEX, python: str | None = None, cache=None, run=None,
            timeout: float = PIP_TIMEOUT_S, version=None, env: dict | None = None,
            owners: dict | None = None, deadline: float | None = None) -> list[dict]:
    """Install `needed` (plan's answer) and the dependencies they need on
    this machine, from `entries` (the whole list), into `target` (which
    must not exist yet), as the module's docstring says, with `work` (an
    owner-private folder) for what pip reads and downloads and `cache`
    (another, or None) for pip's download cache. [{"name", "version",
    "sha256"}] of what went in; InstallError when any step fails, and the
    caller removes the target. `deadline` (monotonic; default
    TOTAL_BUDGET_S from now) bounds every step together."""
    if not needed:
        return []
    if deadline is None:
        deadline = deadline_in()
    if not index_ok(index):
        raise InstallError("index", "the package index is neither https:// nor file:///", final=True)
    python = python or sys.executable
    run = run or subprocess.run
    version = version or importlib.metadata.version
    denv = dict(environment(), **(env or {}))
    here = {e.key: e for e in applicable(entries, env)}
    work, target = Path(work), Path(target)
    common = dict(cwd=str(work), env=child_env(), capture_output=True, text=True, timeout=timeout,
                  stdin=subprocess.DEVNULL)
    got: dict[str, tuple[Entry, Path, str, dict]] = {}
    todo, rounds = list(needed), 0
    while todo:
        rounds += 1
        if rounds > MAX_ROUNDS:
            raise InstallError("closure", f"the dependencies go more than {MAX_ROUNDS} levels deep", final=True)
        step = work / f"round-{rounds}"
        (step / "wheels").mkdir(parents=True, mode=0o700)
        (step / "pinned.txt").write_text(requirement_text(todo))
        _run_pip(run, pip_download_words(python, index, step / "wheels", step / "pinned.txt", cache),
                 common, "download", deadline)
        files = check_wheels(todo, step / "wheels")
        for row in files:
            got[row[0].key] = row
        nxt: dict[str, Entry] = {}
        for e, _f, _h, info in files:
            for line in info["requires"]:
                req = requirement(line)
                if req is None:
                    continue
                dname, spec, marker = req
                if marker and not dist_marker_true(marker, denv):
                    continue
                k = normalize(dname)
                chosen = got.get(k, (nxt.get(k),))[0]
                if chosen is not None:
                    if not spec_ok(chosen.version, spec):
                        raise InstallError("conflict", f"{e.name} needs {dname}{spec}, and the pinned list "
                                                       f"has {chosen.version}", final=True)
                    continue
                try:
                    have = version(dname)
                except importlib.metadata.PackageNotFoundError:
                    have = ""
                if have and spec_ok(have, spec):
                    continue
                d = here.get(k)
                if d is None or not spec_ok(d.version, spec):
                    raise InstallError("not-listed", f"{dname}{spec}, which {e.name} needs here, is not in the "
                                                     "pinned list" + (f" (installed {have})" if have else ""),
                                       final=True)
                nxt[k] = d
        todo = list(nxt.values())
    if target.exists() or target.is_symlink():
        raise InstallError("install", f"{target} is there already")
    rows = list(got.values())
    _run_pip(run, pip_install_words(python, target, [f for _e, f, _h, _i in rows]), common, "install",
             deadline)
    if not target.is_dir() or target.is_symlink():
        raise InstallError("install", "pip install made no target folder")
    _tidy_modes(target)
    chosen = [e for e, _f, _h, _i in rows]
    verify_target(target, chosen)
    hides = hidden(target, {e.key for e in chosen}, owners)
    if hides:
        raise InstallError("hidden", "it would hide what the interpreter holds: " + ", ".join(hides), final=True)
    return [{"name": e.name, "version": e.version, "sha256": h} for e, _f, h, _i in rows]


# ── the import check ─────────────────────────────────────────────────

def import_names(target: Path) -> list[str]:
    """What to import to load each installed distribution: each top-level
    regular package or module, and for a namespace portion (google/) each
    package or module under it; private names (a leading _) left out."""
    target = Path(target)
    names = set()
    for d in target.glob("*.dist-info"):
        for row in _record_rows(d):
            parts = Path(_in_target(row[0]) or "..").parts
            if not parts or parts[0].endswith((".dist-info", ".data")) or parts[0] in ("bin", "..", "__pycache__"):
                continue
            top = parts[0]
            if len(parts) == 1:
                if top.endswith(".py") or top.endswith((".so", ".pyd")):
                    names.add(top.split(".")[0])
            elif (target / top / "__init__.py").is_file():
                names.add(top)
            elif len(parts) == 2 and parts[1].endswith(".py") and parts[1] != "__init__.py":
                names.add(f"{top}.{parts[1][:-3]}")
            elif len(parts) >= 3 and (target / top / parts[1] / "__init__.py").is_file():
                names.add(f"{top}.{parts[1]}")
    return sorted(n for n in names if all(p.isidentifier() and not p.startswith("_") for p in n.split(".")))


def _guarded(tree: ast.AST) -> set[int]:
    """The ids of import nodes inside a try that catches ImportError (or
    wider): code that runs without them."""
    out = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        names = set()
        for h in node.handlers:
            t = h.type
            for x in (t.elts if isinstance(t, ast.Tuple) else [t]):
                names.add(getattr(x, "id", None) or getattr(x, "attr", None) if x is not None else "*")
        if names & {"ImportError", "ModuleNotFoundError", "Exception", "BaseException", "*"}:
            for stmt in node.body:
                out.update(id(n) for n in ast.walk(stmt))
    return out


def release_imports(tree: Path, names: list[str], limit: int = 300) -> list[list]:
    """[module, [names]] of each import the release's code (ea-chat-bot.py,
    preprocessor/, botcore/, scripts/; not tests) makes of an installed
    name, outside a try that runs without it."""
    tree = Path(tree)
    tops = set(names)

    def ours(mod: str) -> bool:
        return any(mod == n or mod.startswith(n + ".") or n.startswith(mod + ".") for n in tops)

    files = [tree / "ea-chat-bot.py"]
    for sub in ("preprocessor", "botcore", "scripts"):
        files += sorted((tree / sub).rglob("*.py")) if (tree / sub).is_dir() else []
    out: dict[str, set[str]] = {}
    for f in files:
        if not f.is_file() or "tests" in f.relative_to(tree).parts:
            continue
        try:
            t = ast.parse(f.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, ValueError):
            continue
        skip = _guarded(t)
        for node in ast.walk(t):
            if id(node) in skip:
                continue
            if isinstance(node, ast.Import):
                for a in node.names:
                    if ours(a.name):
                        out.setdefault(a.name, set())
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and ours(node.module):
                out.setdefault(node.module, set()).update(a.name for a in node.names)
    return [[m, sorted(a)] for m, a in sorted(out.items())][:limit]


_IMPORT_CHILD = r"""
import importlib, importlib.util, json, os, sys
hook, tree, names, froms = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), json.loads(sys.argv[4])
spec = importlib.util.spec_from_file_location("release_packages_check", hook)
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
want = os.path.join(tree, rp.TARGET)
if rp.activate(tree) != want:
    print(json.dumps(["the hook did not take the folder"]))
    sys.exit(1)
bad = []
for n in names:
    try:
        importlib.import_module(n)
    except BaseException as e:
        bad.append(f"{n}: {type(e).__name__}")
for mod, attrs in froms:
    try:
        m = importlib.import_module(mod)
    except BaseException as e:
        bad.append(f"{mod}: {type(e).__name__}")
        continue
    for a in attrs:
        if a != "*" and not hasattr(m, a):
            try:
                importlib.import_module(mod + "." + a)
            except BaseException as e:
                bad.append(f"{mod}.{a}: {type(e).__name__}")
print(json.dumps(bad[:20]))
sys.exit(1 if bad else 0)
"""


def import_check(tree: Path, hook: Path, work: Path, *, python: str | None = None, run=None,
                 timeout: float = IMPORT_TIMEOUT_S, deadline: float | None = None) -> list[str]:
    """Import, in a child of `python` (the services' interpreter: its own
    site-packages and the user's, PYTHON* variables ignored, no bytecode
    written) with `hook` taking `<tree>/.packages`, each installed name and
    each import the release's code makes of them. The names it imported;
    InstallError("import") naming what did not."""
    tree = Path(os.path.realpath(tree))
    names = import_names(tree / TARGET)
    froms = release_imports(tree, names)
    run = run or subprocess.run
    timeout = _left(deadline, timeout, "import")
    try:
        r = run([python or sys.executable, "-E", "-B", "-c", _IMPORT_CHILD, str(hook), str(tree),
                 json.dumps(names), json.dumps(froms)], cwd=str(work), env=child_env(), capture_output=True,
                text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError("import", f"the import check did not run: {type(e).__name__}") from None
    if r.returncode != 0:
        try:
            bad = json.loads((r.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            bad = [((r.stderr or "").strip().splitlines() or [f"exit {r.returncode}"])[-1][:120]]
        raise InstallError("import", "these do not import with the release's packages: " + "; ".join(bad))
    return names


# ── the record ───────────────────────────────────────────────────────

def interpreter() -> dict:
    """What the installed files suit, and what the updater checked the
    requirements against: preprocessor/release_packages.py takes the
    folder only in a process with these values (the same environment,
    sys.prefix, not only the same Python version)."""
    return {"python": sys.implementation.cache_tag, "platform": sys.platform,
            "machine": os.uname().machine, "prefix": os.path.normpath(sys.prefix)}


def manifest(rows: list[dict], release: str, list_text: str) -> dict:
    return dict(interpreter(), schema=1, release=release, interpreter=sys.executable,
                installed=rows, list_sha256=hashlib.sha256(list_text.encode()).hexdigest(),
                at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


def write_manifest(tree: Path, doc: dict) -> Path:
    path = Path(tree) / MANIFEST
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.chmod(path, 0o644)
    return path


# ── the maintainer's side ────────────────────────────────────────────

def requirement_floors(text: str) -> dict[str, tuple[str, str]]:
    """{normalized name: (name, `>=` floor or '')} for the lines of a
    requirements file the updater checks: a comment, a blank line and a
    line that ends in `# optional` are not read."""
    out: dict[str, tuple[str, str]] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        body, _, comment = line.partition("#")
        if comment.strip().startswith("optional"):
            continue
        req = requirement(body)
        if req is None:
            continue
        name, spec, _marker = req
        m = re.search(r">=\s*([0-9][A-Za-z0-9.!+]*)", spec)
        out[normalize(name)] = (name, m.group(1) if m else "")
    return out


def lint(requirements_text: str, baseline_text: str, pinned_text: str) -> list[str]:
    """What a pull request must add to the pinned list: one message for
    each requirement whose name is not in the baseline or whose floor is
    above the baseline's, and that has no entry in `pinned_text` at or
    above its floor. Each message names the command that makes the entry."""
    have = {e.key: e for e in parse(pinned_text)}
    base = requirement_floors(baseline_text)
    out = []
    for key, (name, floor) in sorted(requirement_floors(requirements_text).items()):
        old = base.get(key)
        if old is not None and not (floor and (not old[1] or below(old[1], floor))):
            continue
        entry = have.get(key)
        if entry is not None and not (floor and below(entry.version, floor)):
            continue
        why = "is new" if old is None else f"is raised to {floor}"
        want = f"{name}=={floor}" if floor else f"{name}==<version>"
        out.append(f"{name} {why} and has no entry in {LIST_FILE} at or above "
                   f"{floor or 'any version'}: run `python3 scripts/pinned_packages.py line {want}` "
                   f"and add its output, and one entry for each dependency an install may lack")
    return out


def _fetch_json(url: str) -> dict:
    import urllib.request
    with urllib.request.urlopen(url, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def entry_line(spec: str, fetch=None) -> tuple[str, list[str]]:
    """(the entry for NAME==VERSION, with the sha256 of every wheel PyPI
    holds for that version; the dependencies that version declares)."""
    m = re.match(rf"^({_NAME})==({_VERSION})$", spec.strip())
    if not m:
        raise ListError(f"not NAME==VERSION: {spec!r}")
    name, version = m.groups()
    doc = (fetch or _fetch_json)(f"https://pypi.org/pypi/{name}/{version}/json")
    hashes = sorted({u["digests"]["sha256"] for u in doc.get("urls") or []
                     if u.get("packagetype") == "bdist_wheel" and u.get("digests", {}).get("sha256")})
    if not hashes:
        raise ListError(f"PyPI holds no wheel of {name} {version}")
    line = f"{name}=={version} \\\n" + " \\\n".join(f"    --hash=sha256:{h}" for h in hashes)
    parse(line + "\n")
    return line, list((doc.get("info") or {}).get("requires_dist") or [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="the list parses")
    c.add_argument("file", nargs="?", default=str(HERE.parent / LIST_FILE))
    ln = sub.add_parser("line", help="the entry for NAME==VERSION, from PyPI")
    ln.add_argument("spec")
    lt = sub.add_parser("lint", help="every new or raised requirement has an entry")
    lt.add_argument("--root", default=str(HERE.parent))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "lint":
            root = Path(a.root)
            reqs = "".join((root / f).read_text(encoding="utf-8") + "\n"
                           for f in REQUIREMENT_FILES if (root / f).exists())
            problems = lint(reqs, (root / BASELINE_FILE).read_text(encoding="utf-8"),
                            (root / LIST_FILE).read_text(encoding="utf-8"))
            for p in problems:
                print(f"pinned_packages: {p}", file=sys.stderr)
            return 1 if problems else 0
        if a.cmd == "check":
            entries = parse(Path(a.file).read_text(encoding="utf-8"))
            print(f"{a.file}: {len(entries)} entr{'y' if len(entries) == 1 else 'ies'}")
            for e in entries:
                print(f"  {e.label}" + (f" ; {e.marker}" if e.marker else "") + f" ({len(e.hashes)} hash(es))")
            return 0
        line, requires = entry_line(a.spec)
        print(line)
        for r in requires:
            print(f"# it declares: {r}", file=sys.stderr)
        return 0
    except (ListError, OSError, ValueError) as e:
        print(f"pinned_packages: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
