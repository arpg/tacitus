"""This release's own Python packages, first on the path (docs/updates.md,
"New packages").

When a release needs a package the install's interpreter lacks, the
updater (scripts/update.py) installs it from the release's signed pinned
list into the release's own folder, `<release>/.packages`, and records in
`<release>/.packages.json` the interpreter it installed for
(scripts/pinned_packages.py). Importing this module puts that folder on
sys.path, before the interpreter's own site-packages, when this file runs
from such a release and:

  - the release folder, `.packages` and `.packages.json` belong to this
    user or to root, no one else can write them, and neither of the last
    two is a link;
  - the record names this interpreter: its cache tag (cpython-312), its
    platform, its machine and its environment (sys.prefix).

Otherwise it changes nothing. A checkout and a tree the post-commit hook
deploys have no `.packages`. Each process takes the folder of the release
it started from (this file's real path), so the packages move with the
code when `current` switches, at the next start.

The assistant account's copy of the code is another tree, in that
account's home, on that account's own interpreter. It has no `.packages`
either. For it the updater makes a second folder in the release,
`.packages.resident`, from the same pinned list and with the same checks,
for the interpreter of the assistant's own environment, with the record
`.packages.resident.json` (preprocessor/resident_packages.py). This
module puts that folder on sys.path when it runs from a tree that another
account (the owner) holds and this account cannot write, and:

  - the installed release (EA_LIVE_DIR, else /opt/ea-system, its links
    resolved), each folder above it, `.packages.resident` and its record
    belong to that owner or to root and no one else can write them (above
    the release a sticky folder such as /tmp passes), and neither of the
    last two is a link: this account can change none of it;
  - the record names this interpreter: its cache tag, its platform, its
    machine, and its environment with the links resolved (the venv's
    folder);
  - the record names the commit this tree is at (`.git/HEAD`, held by the
    same owner), so the code and the packages are of one release.

A process that holds its own tree, and root, never look there: an owner
or root process takes only its own release's `.packages`. `explain()`
says which folder this process takes or why it takes none, and running
this file prints that as JSON (the doctor's `ea-bot: packages` row names
the command).

Every module that imports a package from outside the standard library
imports this one first (tests/test_release_packages.py). Standard library
only; with nothing to add it costs two lstats in an owner's process.
"""
from __future__ import annotations

import json
import os
import stat
import sys

TARGET = ".packages"
MANIFEST = ".packages.json"
# The folder the updater makes for the assistant account's interpreter,
# and its record (preprocessor/resident_packages.py writes both).
RESIDENT_TARGET = ".packages.resident"
RESIDENT_MANIFEST = ".packages.resident.json"
DEFAULT_LIVE = "/opt/ea-system"
TREE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))

# The folder this module put on sys.path; "" when it put none.
ACTIVE = ""


def interpreter() -> dict:
    """The values the record must hold (scripts/pinned_packages.py
    interpreter()): the Python version, platform and machine the files
    suit, and the environment (sys.prefix) the updater checked the
    requirements against. A process on another environment, such as a
    cron job on the system Python while the services run on a venv, does
    not take the folder: what it lacks is not what the updater installed.
    sys.prefix as Python spells it, not resolved: Homebrew's names its
    `opt` link, which a patch upgrade (3.12.16 to 3.12.17) keeps."""
    return {"python": sys.implementation.cache_tag, "platform": sys.platform,
            "machine": os.uname().machine, "prefix": os.path.normpath(sys.prefix)}


def resident_interpreter() -> dict:
    """The values the assistant's record must hold: interpreter()'s, with
    the environment's links resolved. The updater never runs that
    interpreter; it writes the resolved folder of the assistant's venv,
    which this spelling equals however the venv was reached."""
    return dict(interpreter(), prefix=os.path.realpath(sys.prefix))


def _owned(st: os.stat_result, uids: tuple | None = None) -> bool:
    """Held by one of `uids` (default: root or this account), and no one
    else can write it."""
    return st.st_uid in (uids or (0, os.geteuid())) and not st.st_mode & 0o022


def _text(path: str, uids: tuple | None = None, limit: int = 1_000_000) -> str | None:
    """The text of a regular file that `uids` hold, opened with no link at
    its last name and checked on the descriptor it is read from; else
    None."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                     | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _owned(st, uids) or st.st_size > limit:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read(limit + 1).decode("utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)


def _record(path: str, uids: tuple | None = None) -> dict | None:
    text = _text(path, uids)
    try:
        doc = json.loads(text) if text is not None else None
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def packages_dir(tree: str = TREE) -> str:
    """`<tree>/.packages` when this process may take it, else ""."""
    target = os.path.join(tree, TARGET)
    try:
        t = os.lstat(target)
    except OSError:
        return ""
    try:
        top = os.lstat(tree)
    except OSError:
        return ""
    if not (stat.S_ISDIR(t.st_mode) and _owned(t) and stat.S_ISDIR(top.st_mode) and _owned(top)):
        return ""
    doc = _record(os.path.join(tree, MANIFEST))
    if doc is None or any(doc.get(k) != v for k, v in interpreter().items()):
        return ""
    return target


def _is_commit(word: str) -> bool:
    return len(word) in (40, 64) and all(c in "0123456789abcdef" for c in word)


_REF_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")


def head_commit(tree: str, uids: tuple | None = None) -> str:
    """The commit a git tree is at, read from `.git/HEAD` and the ref it
    names (the loose file, else packed-refs), with no git run. "" when
    `.git` or a file read is not held by `uids`, or says anything else."""
    git = os.path.join(tree, ".git")
    try:
        g = os.lstat(git)
    except OSError:
        return ""
    if not (stat.S_ISDIR(g.st_mode) and _owned(g, uids)):
        return ""
    head = (_text(os.path.join(git, "HEAD"), uids, 4096) or "").strip()
    if _is_commit(head):
        return head
    ref = head[5:] if head.startswith("ref: refs/") else ""
    if not ref or len(ref) > 200 or ".." in ref or "//" in ref or not set(ref) <= _REF_CHARS:
        return ""
    loose = (_text(os.path.join(git, *ref.split("/")), uids, 4096) or "").strip()
    if _is_commit(loose):
        return loose
    for line in (_text(os.path.join(git, "packed-refs"), uids, 8_000_000) or "").splitlines():
        if line.endswith(" " + ref) and _is_commit(line[:-len(ref) - 1]):
            return line[:-len(ref) - 1]
    return ""


def _chain_held(path: str, uids: tuple) -> bool:
    """`path` and each folder above it is a real folder that `uids` hold
    and no one else can write; above `path` a sticky folder (/tmp) passes
    too, since a name in it moves only by its holder's hand and each name
    on the way is held by `uids`."""
    here, first = path, True
    while True:
        try:
            st = os.lstat(here)
        except OSError:
            return False
        if not stat.S_ISDIR(st.st_mode) or st.st_uid not in uids:
            return False
        if st.st_mode & 0o022 and (first or not st.st_mode & stat.S_ISVTX):
            return False
        up = os.path.dirname(here)
        if up == here:
            return True
        here, first = up, False


# Why resident_dir took no folder: a fixed word and its sentence.
WHY = {
    "own-tree": "this process holds its own copy of the code (the owner, root or a checkout)",
    "tree": "this copy of the code is not a folder that its owner alone can write",
    "no-release": "there is no installed release to read",
    "none": "the installed release holds no packages for the assistant's environment",
    "not-owners": "the release's folder for the assistant, or a folder above it, is not the owner's alone",
    "record": "the folder's record is missing, is not the owner's alone or does not read",
    "python": "the folder is for another Python version",
    "platform": "the folder is for another platform",
    "machine": "the folder is for another processor",
    "prefix": "the folder is for another Python environment",
    "commit": "this copy of the code is not at the release the folder belongs to",
}


def resident_dir(tree: str = TREE, live: str | None = None) -> tuple[str, str]:
    """(the installed release's `.packages.resident`, "") when this process
    may take it, else ("", a key of WHY). Only for a process whose tree
    another account holds: the assistant account on its own copy."""
    me = os.geteuid()
    try:
        top = os.lstat(tree)
    except OSError:
        return "", "tree"
    if me == 0 or top.st_uid in (0, me):
        return "", "own-tree"
    uids = (0, top.st_uid)
    if not stat.S_ISDIR(top.st_mode) or top.st_mode & 0o022:
        return "", "tree"
    release = os.path.realpath(live or os.environ.get("EA_LIVE_DIR") or DEFAULT_LIVE)
    try:
        os.lstat(release)
    except OSError:
        return "", "no-release"
    target = os.path.join(release, RESIDENT_TARGET)
    try:
        t = os.lstat(target)
    except OSError:
        return "", "none"
    if not (stat.S_ISDIR(t.st_mode) and _owned(t, uids) and _chain_held(release, uids)):
        return "", "not-owners"
    doc = _record(os.path.join(release, RESIDENT_MANIFEST), uids)
    if doc is None:
        return "", "record"
    for key, value in resident_interpreter().items():
        if doc.get(key) != value:
            return "", key
    commit = head_commit(tree, uids)
    if not commit or doc.get("commit") != commit:
        return "", "commit"
    return target, ""


def explain(tree: str = TREE, live: str | None = None) -> dict:
    """Which folder this process takes and of which kind ("release": its
    own tree's; "resident": the installed release's folder for the
    assistant), or why it takes none."""
    own = packages_dir(tree)
    if own:
        return {"folder": own, "kind": "release", "why": "", "detail": ""}
    folder, why = resident_dir(tree, live)
    return {"folder": folder, "kind": "resident" if folder else "", "why": why,
            "detail": WHY.get(why, ""),
            "interpreter": dict(resident_interpreter(), executable=sys.executable)}


def _site_index() -> int:
    """Where the interpreter's own packages start on sys.path: the first
    site-packages or dist-packages entry, else the end."""
    for i, p in enumerate(sys.path):
        if os.path.basename(os.path.normpath(p or ".")) in ("site-packages", "dist-packages"):
            return i
    return len(sys.path)


def activate(tree: str = TREE) -> str:
    """Put `<tree>/.packages` on sys.path when packages_dir takes it, else
    the installed release's folder for the assistant when resident_dir
    does; the folder, or ""."""
    global ACTIVE
    target = packages_dir(tree) or resident_dir(tree)[0]
    if target:
        if target not in sys.path:
            sys.path.insert(_site_index(), target)
            import importlib
            importlib.invalidate_caches()
        ACTIVE = target
    return target


try:
    activate()
except Exception:   # an import of this module never fails the importer
    pass

if __name__ == "__main__":
    print(json.dumps(explain(), indent=1, sort_keys=True))
