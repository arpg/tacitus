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
(its requirement lists' check), every package the check names must have an
entry at or above the list's floor, or nothing is installed. Then, as the
owner and into the new release's own directory `<release>/.packages`, it
installs each entry the interpreter lacks or holds older (`plan`):

  1. pip download of exactly those entries, `--no-deps --require-hashes
     --only-binary=:all:`, from the index on the command line, pip's own
     configuration and environment ignored, into an owner-private folder;
  2. its own check that each file is a wheel of one entry whose sha256 the
     entry names, one file per entry and nothing else (`check_wheels`);
  3. pip install of those files offline (`--no-index --no-deps`) into the
     target;
  4. its own check of the target: the distributions are exactly those
     entries at their versions, every file their RECORD names is there with
     its hash, and no other file is (`verify_target`).

There is no dependency resolution, and a wheel runs no code as it
installs. preprocessor/release_packages.py puts the target on the path of
the release's own processes.

    python3 scripts/pinned_packages.py check [FILE]        the list parses (default: this tree's)
    python3 scripts/pinned_packages.py line NAME==VERSION  the maintainer's entry: the sha256 of
                                                           every wheel PyPI holds for that version

Standard library only.
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
LIST_FILE = "requirements-pinned.txt"
DEFAULT_INDEX = "https://pypi.org/simple/"
# The release's own package directory and the record of what went in it,
# the names preprocessor/release_packages.py reads.
TARGET = ".packages"
MANIFEST = ".packages.json"
MAX_TEXT = 512_000
MAX_ENTRIES = 200
MAX_HASHES = 256
PIP_TIMEOUT_S = 900

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
# A normalized public version (PEP 440): no local part, no wildcard.
_VERSION = r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
_ENTRY = re.compile(rf"^(?P<name>{_NAME})==(?P<version>{_VERSION})"
                    rf"(?: ?; ?(?P<marker>[^;]*?))?"
                    rf"(?P<hashes>(?: --hash=sha256:[0-9a-f]{{64}})+)$")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
MARKER_VARS = ("sys_platform", "platform_machine", "platform_system", "os_name",
               "implementation_name", "python_version", "python_full_version")
_ORDERED_VARS = ("python_version", "python_full_version")
_TERM = re.compile(r"^(?P<var>[a-z_]+) ?(?P<op>==|!=|<=|>=|<|>) ?"
                   r"(?P<q>[\"'])(?P<val>[A-Za-z0-9._+-]*)(?P=q)$")
_WHEEL = re.compile(r"^(?P<dist>[A-Za-z0-9_.]+)-(?P<version>[A-Za-z0-9_.!+]+)"
                    r"(?:-(?P<build>[0-9][A-Za-z0-9_.]*))?-[^-]+-[^-]+-[^-]+\.whl$")
# What the pip child keeps of this environment: where it is and who, the
# locale, and the proxy and certificate settings a network may need. No
# PYTHON* or PIP_* variable reaches it.
_KEEP_ENV = ("HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "USER", "LOGNAME",
             "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE")


class ListError(ValueError):
    """The pinned list is refused, whole."""


class InstallError(RuntimeError):
    """An install from the pinned list did not finish verified."""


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


def below(have: str, floor: str) -> bool:
    a, b = _vkey(have), _vkey(floor)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) < b + (0,) * (n - len(b))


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
    """The marker values of this interpreter."""
    import platform
    return {"sys_platform": sys.platform, "platform_machine": platform.machine(),
            "platform_system": platform.system(), "os_name": os.name,
            "implementation_name": sys.implementation.name,
            "python_version": "%d.%d" % sys.version_info[:2],
            "python_full_version": "%d.%d.%d" % sys.version_info[:3]}


def _compare(have: str, op: str, want: str, ordered: bool) -> bool:
    if not ordered:
        return (have == want) == (op == "==")
    a, b = _vkey(have), _vkey(want)
    n = max(len(a), len(b))
    a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
    return {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def marker_true(marker: str, env: dict | None = None) -> bool:
    if not marker:
        return True
    env = env or environment()
    return any(all(_compare(str(env.get(var, "")), op, val, var in _ORDERED_VARS)
                   for var, op, val in alt) for alt in _marker_terms(marker))


def applicable(entries: list[Entry], env: dict | None = None) -> list[Entry]:
    env = env or environment()
    return [e for e in entries if marker_true(e.marker, env)]


def plan(entries: list[Entry], unmet, version=None, env=None) -> tuple[list[Entry], list[str]]:
    """(the entries to install, what the list does not cover) for the
    requirement check's `unmet` rows (name, floor, installed version or '').
    Each unmet package needs an entry at or above its floor; when one has
    none the install list is empty and the second names each. Else every
    entry of the list that applies here and that the interpreter lacks or
    holds below the entry's version is installed: the packages the release
    needs and the dependencies the list holds for them."""
    version = version or importlib.metadata.version
    here = {e.key: e for e in applicable(entries, env)}
    uncovered = []
    for name, floor, _have in unmet:
        e = here.get(normalize(name))
        if e is None:
            uncovered.append(f"{name} (not in the pinned list)")
        elif floor and below(e.version, floor):
            uncovered.append(f"{name} (the pinned list has {e.version}, below {floor})")
    if uncovered:
        return [], uncovered
    out = []
    for e in here.values():
        try:
            have = version(e.name)
        except importlib.metadata.PackageNotFoundError:
            out.append(e)
            continue
        if below(have, e.version):
            out.append(e)
    return out, []


def requirement_text(entries: list[Entry]) -> str:
    """The file pip reads, written from the parsed entries only."""
    return "".join(f"{e.name}=={e.version} " + " ".join(f"--hash=sha256:{h}" for h in e.hashes) + "\n"
                   for e in entries)


def _cache_words(cache) -> list[str]:
    return ["--cache-dir", str(cache)] if cache else ["--no-cache-dir"]


def pip_download_words(python: str, index: str, dest, requirements, cache=None) -> list[str]:
    """pip download of exactly the entries in `requirements`: no
    dependencies, every file checked against its hashes, wheels only, from
    `index` alone."""
    return [python, "-E", "-m", "pip", "download", "--isolated", "--disable-pip-version-check",
            "--no-input", "--progress-bar", "off", *_cache_words(cache), "--no-deps",
            "--require-hashes", "--only-binary=:all:", "--index-url", index, "--dest", str(dest),
            "-r", str(requirements)]


def pip_install_words(python: str, target, wheels) -> list[str]:
    """pip install of the checked wheel files into `target`: offline, no
    dependencies, no bytecode written with the stage's path in it."""
    return [python, "-E", "-m", "pip", "install", "--isolated", "--disable-pip-version-check",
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


def check_wheels(entries: list[Entry], folder: Path) -> list[tuple[Entry, Path, str]]:
    """Each file pip downloaded: a wheel of one entry, at its version, with
    a sha256 the entry names; one per entry and nothing else."""
    want = {e.key: e for e in entries}
    got: dict[str, tuple[Entry, Path, str]] = {}
    for f in sorted(Path(folder).iterdir()):
        if f.is_symlink() or not f.is_file():
            raise InstallError(f"pip left {f.name}, which is not a file")
        m = _WHEEL.match(f.name)
        if not m:
            raise InstallError(f"pip left {f.name}, which is not a wheel")
        e = want.get(normalize(m.group("dist")))
        if e is None:
            raise InstallError(f"{f.name} is not in the pinned list")
        if m.group("version").replace("_", "-") != e.version:
            raise InstallError(f"{f.name} is not version {e.version} of {e.name}")
        if e.key in got:
            raise InstallError(f"pip left two files of {e.name}")
        digest = sha256_file(f)
        if digest not in e.hashes:
            raise InstallError(f"{f.name}: its sha256 {digest[:16]}... is not one the pinned list names")
        got[e.key] = (e, f, digest)
    missing = [e.name for e in entries if e.key not in got]
    if missing:
        raise InstallError("pip downloaded no file of " + ", ".join(missing))
    return [got[e.key] for e in entries]


def _record_hash(path: Path) -> str:
    digest = hashlib.sha256(path.read_bytes()).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _header(text: str, name: str) -> str:
    for line in text.splitlines():
        if not line.strip():
            break
        key, _, value = line.partition(":")
        if key.strip().lower() == name:
            return value.strip()
    return ""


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


def verify_target(target: Path, entries: list[Entry]) -> None:
    """The target holds exactly `entries` at their versions: each one's
    RECORD names files that are there with the hash it gives, and no file
    outside the RECORDs is there (but the bytecode Python writes later)."""
    target = Path(target)
    want = {e.key: e for e in entries}
    listed: set[str] = set()
    found = set()
    for d in sorted(target.iterdir()):
        if not d.name.endswith(".dist-info"):
            continue
        if d.is_symlink() or not d.is_dir():
            raise InstallError(f"{d.name} is not a folder")
        meta = (d / "METADATA").read_text(encoding="utf-8", errors="replace")
        name, ver = _header(meta, "name"), _header(meta, "version")
        e = want.get(normalize(name))
        if e is None or ver != e.version:
            raise InstallError(f"{name} {ver} is in the target and not in the pinned list")
        if e.key in found:
            raise InstallError(f"{name} is in the target twice")
        found.add(e.key)
        rows = list(csv.reader((d / "RECORD").read_text(encoding="utf-8").splitlines()))
        for row in rows:
            if not row or not row[0]:
                continue
            rel = _in_target(row[0])
            if not rel:
                raise InstallError(f"the RECORD of {name} names a file outside the target: {row[0][:80]}")
            p = target / rel
            if p.is_symlink() or not p.is_file():
                raise InstallError(f"{rel} of {name} is missing")
            listed.add(rel)
            h = row[1] if len(row) > 1 else ""
            if h and h != _record_hash(p):
                raise InstallError(f"{rel} of {name} does not match its RECORD")
    missing = [e.name for e in entries if e.key not in found]
    if missing:
        raise InstallError("the target lacks " + ", ".join(missing))
    for dirpath, dirs, files in os.walk(target):
        rel_dir = Path(dirpath).relative_to(target)
        if "__pycache__" in rel_dir.parts:
            continue
        for n in files:
            rel = str(rel_dir / n) if rel_dir.parts else n
            if rel not in listed and not n.endswith(".pyc"):
                raise InstallError(f"{rel} is in the target and in no RECORD")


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


def install(entries: list[Entry], target: Path, work: Path, *, index: str = DEFAULT_INDEX,
            python: str | None = None, cache=None, run=None,
            timeout: float = PIP_TIMEOUT_S) -> list[dict]:
    """Install `entries` into `target` (which must not exist yet) as the
    four steps of the module's docstring, with `work` (an owner-private
    folder) for the files pip reads and downloads and `cache` (another, or
    None for none) for pip's download cache. [{"name", "version",
    "sha256"}] of what went in; InstallError when any step fails, and the
    caller removes the target."""
    if not entries:
        return []
    if not index_ok(index):
        raise InstallError(f"the package index {index!r} is neither https:// nor file:///")
    python = python or sys.executable
    run = run or subprocess.run
    work, target = Path(work), Path(target)
    req = work / "pinned.txt"
    req.write_text(requirement_text(entries))
    wheels = work / "wheels"
    wheels.mkdir(mode=0o700)
    common = dict(cwd=str(work), env=child_env(), capture_output=True, text=True, timeout=timeout,
                  stdin=subprocess.DEVNULL)
    try:
        r = run(pip_download_words(python, index, wheels, req, cache), **common)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(f"pip download did not run: {e}") from None
    if r.returncode != 0:
        raise InstallError(f"pip download failed: {_pip_said(r)}")
    got = check_wheels(entries, wheels)
    if target.exists() or target.is_symlink():
        raise InstallError(f"{target} is there already")
    try:
        r = run(pip_install_words(python, target, [f for _e, f, _h in got]), **common)
    except (OSError, subprocess.SubprocessError) as e:
        raise InstallError(f"pip install did not run: {e}") from None
    if r.returncode != 0:
        raise InstallError(f"pip install failed: {_pip_said(r)}")
    if not target.is_dir() or target.is_symlink():
        raise InstallError("pip install made no target folder")
    _tidy_modes(target)
    verify_target(target, entries)
    return [{"name": e.name, "version": e.version, "sha256": h} for e, _f, h in got]


def interpreter() -> dict:
    """What the installed files suit: preprocessor/release_packages.py
    takes the folder only for an interpreter with these values."""
    return {"python": sys.implementation.cache_tag, "platform": sys.platform,
            "machine": os.uname().machine}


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
    a = ap.parse_args(argv)
    try:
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
