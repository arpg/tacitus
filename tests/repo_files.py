"""The repository's own files, as a check that reads the tree sees them.

A developer's checkout holds more than the repository: other git worktrees
under .claude/worktrees, ignored folders (docs/_local), caches. A check
that walks the tree with rglob counts their copies too, and fails there
while CI, on a clean tree, passes. files() asks git for the files it
tracks and the new ones it would add: never an ignored one, never one in
a nested repository or worktree. With no git (the Docker image, a tarball
install) it walks the tree and leaves out dot-directories, nested
repositories, caches and the folders the top .gitignore names.
"""
from __future__ import annotations

import fnmatch
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHES = {"__pycache__", "node_modules"}


def files(pattern: str = "*", under: str = "", root: Path = ROOT) -> list[Path]:
    """Every file of the repository at `root` (in `under`, a folder of it)
    whose name matches `pattern`, sorted."""
    root = Path(root)
    try:
        got = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                              "--exclude-standard", "--", under or "."],
                             capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        got = None
    if got is not None and got.returncode == 0:
        names = (n for n in got.stdout.decode("utf-8", "surrogateescape").split("\0") if n)
        return sorted(p for p in (root / n for n in names) if fnmatch.fnmatch(p.name, pattern) and p.is_file())
    return sorted(_walk(root, under, pattern))


def _ignored_dirs(root: Path) -> set[str]:
    """The folders the top .gitignore names outright (`docs/_local/`)."""
    try:
        lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {ln.strip().strip("/") for ln in lines
            if ln.strip().endswith("/") and not ln.startswith(("#", "!")) and not set(ln) & set("*?[")}


def _walk(root: Path, under: str, pattern: str):
    skip = _ignored_dirs(root)
    top = root / under if under else root
    for here, dirs, names in os.walk(top):
        rel = Path(here).relative_to(root)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in CACHES
                   and (rel / d).as_posix() not in skip and d not in skip
                   and not os.path.exists(os.path.join(here, d, ".git"))]
        for n in names:
            if fnmatch.fnmatch(n, pattern):
                yield Path(here) / n
