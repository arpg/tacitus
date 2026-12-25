#!/usr/bin/env python3
"""Instruction files that appear in a Codex run's writable folders.

Claude Code and Codex load some files by their name alone: a CLAUDE.md or an
AGENTS.md in the folder a session starts in or in one above it, an MCP
server file, the settings, skills and hooks in a `.claude`, `.codex` or
`.agents` folder. A Claude run's file tools are kept off those names by the
deny list (scripts/disallowed-tools.txt). A Codex run writes through its
shell, where the sandbox limits the folder and not the name, so the owner's
process looks before and after the run and reports each such file that is
new or that changed.

    watch = instruction_files.Watch(folders, prefix)
    ...the run...
    watch.report()

Each look is one short child of this file, run as the resident (`prefix`),
that lists the names and hashes the files: the folders are the resident's,
so the owner's process opens nothing in them, and what the child prints is
data. A look that fails is a line in the log and never holds up a turn.
The report goes where the persistence digest's reports go; the digest
(persistence_digest.py) watches the places a session loads by default, and
this watches the folders a run writes in.

    python3 preprocessor/instruction_files.py FOLDER...   # {path: hash} as JSON
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

# The names a session loads by themselves, compared without case: the file
# system of a Mac finds AGENTS.md under any spelling.
FILES = frozenset({"claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md", ".mcp.json"})
# Folders whose whole content configures a session.
FOLDERS = frozenset({".claude", ".codex", ".agents"})
# Never entered: no session starts in one, and they are large.
SKIP = frozenset({".git", "node_modules", "__pycache__"})
MAX_ENTRIES = 200_000          # looked at in one listing
MAX_FOUND = 5_000              # files listed
MAX_READ = 1024 * 1024         # bytes of a file hashed
TIME_LIMIT_S = 10              # one listing
CHILD_TIMEOUT_S = 15
SHOWN = 12                     # files named in a report

log = logging.getLogger("instruction-files")


# ── the listing (runs as the resident) ───────────────────────────────

def _fingerprint(path: str) -> str:
    """What `path` holds: the hash of a file's first MAX_READ bytes and its
    size, a link's target, else its type. '' when it is gone."""
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()[:32]
        if not stat.S_ISREG(st.st_mode):
            return f"type:{stat.S_IFMT(st.st_mode)}"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as f:
            return f"{st.st_size}:{hashlib.sha256(f.read(MAX_READ)).hexdigest()[:32]}"
    except FileNotFoundError:
        return ""
    except OSError as e:
        return f"unreadable:{e.errno}"


def tops(folders) -> list[str]:
    """The folders, real paths, without one that is inside another."""
    real = sorted({os.path.realpath(str(f)) for f in folders})
    return [p for p in real if not any(p != q and p.startswith(q.rstrip("/") + "/") for q in real)]


def scan(folders, *, clock=time.monotonic) -> dict:
    """{"files": {path: fingerprint}, "whole": bool}. `whole` is False when
    a limit ended the listing."""
    files: dict[str, str] = {}
    seen, until = 0, clock() + TIME_LIMIT_S
    for top in tops(folders):
        stack = [(top, os.path.basename(top).casefold() in FOLDERS)]
        while stack:
            folder, steering = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                seen += 1
                if seen > MAX_ENTRIES or len(files) >= MAX_FOUND or clock() > until:
                    return {"files": files, "whole": False}
                name = e.name.casefold()
                if e.is_dir(follow_symlinks=False):
                    if name not in SKIP:
                        stack.append((e.path, steering or name in FOLDERS))
                elif steering or name in FILES or name in FOLDERS:
                    if mark := _fingerprint(e.path):
                        files[e.path] = mark
    return {"files": files, "whole": True}


# ── the two looks (owner side) ───────────────────────────────────────

def _run(cmd: list[str]):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          timeout=CHILD_TIMEOUT_S)


def listing(folders, prefix=(), runner=None) -> dict[str, str] | None:
    """What `scan` finds, listed by a child behind `prefix`. None when the
    child gave no whole answer."""
    program = Path(__file__).resolve()
    if prefix:
        import codex_harness
        program = codex_harness.BOT_TREE / "preprocessor" / program.name
    try:
        res = (runner or _run)([*prefix, "python3", "-I", str(program), *(str(f) for f in folders)])
        doc = json.loads(res.stdout)
        if not doc["whole"]:
            raise ValueError("the listing stopped at a limit")
        return {str(p): str(v) for p, v in doc["files"].items()}
    except Exception as e:      # noqa: BLE001 - a look never stops a turn
        log.warning("instruction files: the folders could not be listed: %s", e)
        return None


def shown(path: str) -> str:
    """A path for a chat line: a file's name is the run's own text."""
    text = "".join(c if c.isprintable() and c not in "`<>" else "?" for c in path)
    return text if len(text) <= 200 else "…" + text[-199:]


def render(new: list[str], changed: list[str]) -> str:
    import brand
    name = brand.assistant()
    n = len(new) + len(changed)
    lines = [f":mag: *{name}: instruction files*. A Codex run ended, and {n} file(s) that a later session of "
             f"{name} can load as instructions or settings are new or changed in the folders it writes. "
             "Look at each one you did not ask for, and remove it when it is not yours."]
    rows = [f"• new `{shown(p)}`" for p in new] + [f"• changed `{shown(p)}`" for p in changed]
    if len(rows) > SHOWN:
        rows = rows[:SHOWN] + [f"• and {len(rows) - SHOWN} more"]
    return "\n".join(lines + rows)


def _post(text: str) -> bool:
    import chat_notify
    return bool(chat_notify.post(chat_notify.health_channel_key(), text, light="persistence"))


class Watch:
    """The look before a run, made when the object is, and the look after
    it (`report`). `runner(cmd)` and `post(text)` stand in for the child
    and the chat in a test."""

    def __init__(self, folders, prefix=(), *, runner=None, post=None):
        self.folders, self.prefix = [str(f) for f in folders], list(prefix)
        self.runner, self.post = runner, post
        self.before = listing(self.folders, self.prefix, runner)

    def report(self) -> list[str]:
        """The new and changed files, after posting them. [] when there are
        none or a look failed. Never raises."""
        after = None if self.before is None else listing(self.folders, self.prefix, self.runner)
        if after is None:
            return []
        new = sorted(p for p in after if p not in self.before)
        changed = sorted(p for p in after if p in self.before and after[p] != self.before[p])
        if not new and not changed:
            return []
        log.warning("instruction files: %d new, %d changed after a Codex run", len(new), len(changed))
        try:
            if not (self.post or _post)(render(new, changed)):
                log.warning("instruction files: the report was not posted")
        except Exception as e:      # noqa: BLE001
            log.warning("instruction files: the report was not posted: %s", e)
        return new + changed


if __name__ == "__main__":
    print(json.dumps(scan(sys.argv[1:])))
