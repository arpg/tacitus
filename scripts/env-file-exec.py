#!/usr/bin/env python3
"""Run a command with a plugin's own secrets in its environment.

    python3 -I scripts/env-file-exec.py FILE -- COMMAND [ARG...]

run-plugin.sh runs this as the resident (ea-bot), in front of a plugin's
collect.py and its Claude run. It reads FILE, the plugin's `.env.secrets`
in the resident's own space, sets each `KEY=VALUE` line in its own
environment and execs COMMAND, which inherits them. So the sudo command
line names the file's path only, never a value or a name: an argument
list shows in the process list to every local account for as long as the
run lasts (`ps -axww` on a Mac, /proc/<pid>/cmdline on Linux without
hidepid), and no owner process reads the file at all.

The file is data. A line is `KEY=VALUE`, optionally with `export ` in
front and quotes around the value (an unquoted value may end in a
` # comment`); nothing in it is run. RESERVED names are refused: the
variables that steer the loader, the interpreter, the shell or the process
identity, and the ones run-plugin.sh sets itself. A value is one token of
printable characters with no whitespace. Every skip costs one stderr line
that names keys, never a value. A missing file sets nothing; a file that
is not a regular file, or cannot be read, is skipped with a line.

Exit 127 when COMMAND does not exist, 126 when it cannot run, 2 for a bad
call. Standard library only, for any python3 the resident can run.
"""
from __future__ import annotations

import errno
import os
import re
import stat
import sys

MAX_BYTES = 1 << 20

LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)")
# A value becomes one environment entry, so any printable character but
# whitespace is taken.
VALUE = re.compile(r"[!-~]*")
# What a plugin's secrets may never set: the variables that steer the
# loader, the interpreter, the shell or the process identity, and the ones
# the plugin runner sets itself.
RESERVED = re.compile(r"""(?x)
    PATH|HOME|USER|LOGNAME|SHELL|IFS|ENV|BASH_ENV|TMPDIR
  | EA_DIR|EA_PRIVATE_DIR|EA_RUN_ID|EA_PLUGIN_\w*
  | LD_\w*|DYLD_\w*|PYTHON\w*|PERL5?LIB|PERL5OPT|RUBYLIB|RUBYOPT
  | NODE_OPTIONS|NODE_PATH|BASH_\w*|GIT_\w*|SUDO_\w*
""")


def warn(msg: str) -> None:
    sys.stderr.write(f"plugin-env: {msg}\n")


def read_file(path: str) -> str | None:
    """The text of the regular file at `path`; None when it is absent
    (silently) or is not a regular file or cannot be read (with a line).
    Opened without blocking, so a FIFO planted at the name never hangs the
    run, and checked on the open descriptor."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as e:
        warn(f"{path}: skipped ({e.strerror or errno.errorcode.get(e.errno, 'unreadable')})")
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            warn(f"{path}: skipped (not a regular file)")
            return None
        data = b""
        while len(data) < MAX_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        return data.decode("utf-8", "replace")
    except OSError as e:
        warn(f"{path}: skipped ({e.strerror or 'unreadable'})")
        return None
    finally:
        os.close(fd)


def unquote(raw: str) -> str | None:
    """The value of a KEY=VALUE line: surrounding quotes removed, or for an
    unquoted value a trailing ' # comment' removed. None when a quote does
    not close or text other than a comment follows the closing quote."""
    v = raw.strip()
    if v[:1] in ("'", '"'):
        end = v.find(v[0], 1)
        if end < 0:
            return None
        tail = v[end + 1:].strip()
        if tail and not tail.startswith("#"):
            return None
        return v[1:end]
    cut = re.search(r"\s#", v)
    return v[:cut.start()].rstrip() if cut else v


def entries(text: str) -> tuple[list[tuple[str, str | None]], int]:
    """(key, value-or-None) per KEY=VALUE line, and the count of other
    lines that are neither blank nor comments."""
    out, odd = [], 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = LINE.fullmatch(line)
        if not m:
            odd += 1
            continue
        out.append((m.group(1), unquote(m.group(2))))
    return out, odd


def parse(text: str, label: str) -> list[tuple[str, str]]:
    """The (name, value) pairs of `text` a plugin may set, in file order;
    one stderr line per kind of skip, naming keys only."""
    pairs, refused, unsafe = [], set(), set()
    found, odd = entries(text)
    for key, value in found:
        if RESERVED.fullmatch(key):
            refused.add(key)
        elif value is None or not VALUE.fullmatch(value):
            unsafe.add(key)
        else:
            pairs.append((key, value))
    if refused:
        warn(f"{label}: not loaded from this file: {', '.join(sorted(refused))}")
    if unsafe:
        warn(f"{label}: skipped, the value is not plain data: {', '.join(sorted(unsafe))}")
    if odd:
        warn(f"{label}: skipped {odd} line(s) that are not KEY=VALUE")
    return pairs


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        warn("usage: env-file-exec.py FILE -- COMMAND [ARG...]")
        return 2
    path, command = argv[0], argv[2:]
    text = read_file(path)
    if text is not None:
        for key, value in parse(text, path):
            os.environ[key] = value
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        warn(f"{command[0]}: command not found")
        return 127
    except OSError as e:
        warn(f"{command[0]}: cannot run ({e.strerror or 'error'})")
        return 126
    return 0  # not reached: exec replaced this process


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
