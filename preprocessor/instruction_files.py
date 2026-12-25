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
data. No look holds up a turn. A folder whose look stops at a limit is
reported once, until a look reads all of it again; what the look did list
there is compared as well, and a file that the look before the run did not
reach is new when it changed after the run began. A child that gives no
answer is a line in the log, and a report when FAILED_LOOKS looks in a row
gave none. What was reported is in STATE_FILE in the owner-private
directory. The report goes where the persistence digest's reports go; the digest
(persistence_digest.py) watches the places a session loads by default, and
this watches the folders a run writes in.

    python3 preprocessor/instruction_files.py FOLDER...   # what `scan` finds, as JSON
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
from collections import deque
from pathlib import Path

# The names a session loads by themselves, compared without case: the file
# system of a Mac finds AGENTS.md under any spelling.
FILES = frozenset({"claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md", ".mcp.json"})
# Folders whose whole content configures a session.
FOLDERS = frozenset({".claude", ".codex", ".agents"})
# Never entered: no session starts in one, and they are large.
SKIP = frozenset({".git", "node_modules", "__pycache__"})
MAX_ENTRIES = 200_000          # looked at in one top folder
MAX_FOUND = 5_000              # files listed in one top folder: by name, and again for a FOLDERS folder's content
MAX_READ = 1024 * 1024         # bytes of a file hashed
TIME_LIMIT_S = 10              # one listing
CHILD_TIMEOUT_S = 15
SHOWN = 12                     # files named in a report, and folders
FILE_CLOCK_S = 0.02            # how far a file's time can be behind the clock: the kernel stamps by its own tick
FAILED_LOOKS = 3               # looks in a row without an answer before a report
STATE_FILE = "instruction-looks.json"      # {"stopped": [folder], "failed": count}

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


def _scan_top(top: str, until: float, clock, files: dict, times: dict) -> bool:
    """List `top` into `files` and `times`. False when a limit left a part
    out. The nearest folders come first, and each kind of file has its own
    MAX_FOUND, so a folder with many files hides no AGENTS.md beside it."""
    whole, seen, found = True, 0, {True: 0, False: 0}
    queue = deque([(top, os.path.basename(top).casefold() in FOLDERS)])
    while queue:
        folder, steering = queue.popleft()
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    seen += 1
                    if seen > MAX_ENTRIES or clock() > until:
                        return False
                    name = e.name.casefold()
                    if e.is_dir(follow_symlinks=False):
                        if name not in SKIP:
                            queue.append((e.path, steering or name in FOLDERS))
                        continue
                    named = name in FILES or name in FOLDERS
                    if not (steering or named):
                        continue
                    if found[named] >= MAX_FOUND:
                        whole = False
                    elif mark := _fingerprint(e.path):
                        found[named] += 1
                        files[e.path] = mark
                        times[e.path] = os.lstat(e.path).st_ctime
        except OSError:
            continue
    return whole


def scan(folders, *, clock=time.monotonic) -> dict:
    """{"files": {path: fingerprint}, "times": {path: the time of its last
    change, which a program cannot set}, "looked": [top folder], "stopped":
    [those of them that a limit kept from a whole look]}. The folders share TIME_LIMIT_S: each gets an
    equal part of what is left."""
    out: dict = {"files": {}, "times": {}, "looked": tops(folders), "stopped": []}
    left, end = list(out["looked"]), clock() + TIME_LIMIT_S
    while left:
        now = clock()
        if not _scan_top(left[0], now + (end - now) / len(left), clock, out["files"], out["times"]):
            out["stopped"].append(left[0])
        del left[0]
    return out


# ── the two looks (owner side) ───────────────────────────────────────

def _run(cmd: list[str]):
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          timeout=CHILD_TIMEOUT_S)


def listing(folders, prefix=(), runner=None) -> dict | None:
    """What `scan` gives, from a child behind `prefix`. None when the child
    gave no answer."""
    program = Path(__file__).resolve()
    if prefix:
        import codex_harness
        program = codex_harness.BOT_TREE / "preprocessor" / program.name
    try:
        res = (runner or _run)([*prefix, "python3", "-I", str(program), *(str(f) for f in folders)])
        doc = json.loads(res.stdout)
        return {"files": {str(p): str(v) for p, v in doc["files"].items()},
                "times": {str(p): float(v) for p, v in doc["times"].items()},
                "looked": [str(p) for p in doc["looked"]], "stopped": [str(p) for p in doc["stopped"]]}
    except Exception as e:      # noqa: BLE001 - a look never stops a turn
        log.warning("instruction files: the folders could not be listed: %s", e)
        return None


def _inside(path: str, folders) -> bool:
    return any(path.startswith(f.rstrip("/") + "/") for f in folders)


def compare(before: dict | None, after: dict, started: float) -> tuple[list[str], list[str]]:
    """The new and the changed files. Where the look before the run did not
    list everything, a file it did not list is new when its last change is
    from after `started`."""
    old = before["files"] if before else {}
    new, changed = [], []
    for path, mark in sorted(after["files"].items()):
        if path in old:
            if old[path] != mark:
                changed.append(path)
        elif (before and not _inside(path, before["stopped"])) or after["times"].get(path, 0.0) >= started - FILE_CLOCK_S:
            new.append(path)
    return new, changed


# ── what was reported ────────────────────────────────────────────────

def _state_path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / STATE_FILE


def _read_state() -> dict:
    """{"stopped": folders reported, "failed": looks in a row without an
    answer}. A file that does not read is nothing reported yet."""
    import owner_trust
    try:
        doc = json.loads(owner_trust.read_owner_file(_state_path()))
        return {"stopped": sorted(str(p) for p in doc["stopped"]), "failed": int(doc["failed"])}
    except FileNotFoundError:
        pass
    except Exception as e:      # noqa: BLE001
        log.warning("instruction files: what was reported could not be read: %s", e)
    return {"stopped": [], "failed": 0}


def _write_state(state: dict) -> None:
    import owner_trust
    try:
        owner_trust.write_owner_file(_state_path(), json.dumps(state), mode=0o600)
    except Exception as e:      # noqa: BLE001
        log.warning("instruction files: what was reported could not be kept: %s", e)


def shown(path: str) -> str:
    """A path for a chat line: a file's name is the run's own text."""
    text = "".join(c if c.isprintable() and c not in "`<>" else "?" for c in path)
    return text if len(text) <= 200 else "…" + text[-199:]


def _rows(rows: list[str]) -> list[str]:
    return rows if len(rows) <= SHOWN else rows[:SHOWN] + [f"• and {len(rows) - SHOWN} more"]


def render(new: list[str], changed: list[str], stopped: list[str] = (), failed: int = 0) -> str:
    import brand
    name = brand.assistant()
    lines = [f":mag: *{name}: instruction files*. A Codex run ended."]
    if n := len(new) + len(changed):
        lines[0] += (f" {n} file(s) that a later session of {name} can load as instructions or settings are new "
                     "or changed in the folders it writes. Look at each one you did not ask for, and remove it "
                     "when it is not yours.")
        lines += _rows([f"• new `{shown(p)}`" for p in new] + [f"• changed `{shown(p)}`" for p in changed])
    if stopped:
        lines.append(f"{len(stopped)} of the folders it writes could not be looked through to the end: too many "
                     "files, or too slow. A new instruction file there can go without a report. Look at what fills "
                     "the folder, and remove what is not yours. This notice comes once, until a look reads the "
                     "whole folder again.")
        lines += _rows([f"• not read to the end `{shown(p)}`" for p in stopped])
    if failed:
        lines.append(f"The last {failed} looks through the folders it writes gave no answer, so a new instruction "
                     "file there goes without a report. The log of the chat bot or of the scheduled run says why. "
                     "This notice comes once, until a look works again.")
    return "\n".join(lines)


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
        self.started = time.time()
        self.before = listing(self.folders, self.prefix, runner)

    def report(self) -> list[str]:
        """The new and changed files, after a post that names them and what
        the look could not do. [] when there are none. Never raises."""
        try:
            return self._report()
        except Exception as e:      # noqa: BLE001 - a look never stops a turn
            log.warning("instruction files: the look after the run failed: %s", e)
            return []

    def _report(self) -> list[str]:
        after = listing(self.folders, self.prefix, self.runner)
        told = _read_state()
        if after is None:
            failed = told["failed"] + 1
            state, new, changed, stopped = {**told, "failed": failed}, [], [], []
            say = failed == FAILED_LOOKS
        else:
            failed = 0
            new, changed = compare(self.before, after, self.started)
            stopped = [p for p in after["stopped"] if p not in told["stopped"]]
            kept = [p for p in told["stopped"] if p not in after["looked"]]
            state = {"stopped": sorted({*kept, *after["stopped"]}), "failed": 0}
            say = bool(new or changed or stopped)
        if say:
            log.warning("instruction files: after a Codex run %d new, %d changed, %d folder(s) not read to the end, "
                        "%d look(s) without an answer", len(new), len(changed), len(stopped), failed)
            if not self._send(render(new, changed, stopped, failed)):
                # Said again after the next run.
                state = {"stopped": [p for p in state["stopped"] if p not in stopped],
                         "failed": min(state["failed"], FAILED_LOOKS - 1)}
        if state != told:
            _write_state(state)
        return new + changed

    def _send(self, text: str) -> bool:
        try:
            if (self.post or _post)(text):
                return True
            log.warning("instruction files: the report was not posted")
        except Exception as e:      # noqa: BLE001
            log.warning("instruction files: the report was not posted: %s", e)
        return False


if __name__ == "__main__":
    print(json.dumps(scan(sys.argv[1:])))
