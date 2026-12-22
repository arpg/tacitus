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

Otherwise it changes nothing. A checkout, the resident's copy and a tree
the post-commit hook deploys have no `.packages`. Each process takes the
folder of the release it started from (this file's real path), so the
packages move with the code when `current` switches, at the next start.

Every module that imports a package from outside the standard library
imports this one first (tests/test_release_packages.py). Standard library
only; with nothing to add it costs one lstat.
"""
from __future__ import annotations

import json
import os
import stat
import sys

TARGET = ".packages"
MANIFEST = ".packages.json"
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


def _owned(st: os.stat_result) -> bool:
    return st.st_uid in (0, os.geteuid()) and not st.st_mode & 0o022


def _record(path: str) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _owned(st) or st.st_size > 1_000_000:
            return None
        with os.fdopen(fd, "rb", closefd=False) as fh:
            doc = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    finally:
        os.close(fd)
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


def _site_index() -> int:
    """Where the interpreter's own packages start on sys.path: the first
    site-packages or dist-packages entry, else the end."""
    for i, p in enumerate(sys.path):
        if os.path.basename(os.path.normpath(p or ".")) in ("site-packages", "dist-packages"):
            return i
    return len(sys.path)


def activate(tree: str = TREE) -> str:
    """Put `<tree>/.packages` on sys.path when packages_dir takes it; the
    folder, or ""."""
    global ACTIVE
    target = packages_dir(tree)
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
