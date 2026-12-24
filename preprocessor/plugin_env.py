#!/usr/bin/env python3
"""A scheduled plugin's secrets, from its own file into its commands.

    python3 -I -S plugin_env.py run FILE --names A,B -- COMMAND [ARG...]
    python3 -I -S plugin_env.py run FILE --undeclared -- COMMAND [ARG...]
    python3 plugin_env.py declared < manifest.json
    python3 plugin_env.py mode LOCKED < manifest.json

`run` is what run-plugin.sh starts as the resident (ea-bot), in front of a
plugin's collect.py and of its Claude run. It reads FILE, the plugin's
`.env.secrets` in the resident's own space, sets the names it may set in
its own environment and execs COMMAND, which inherits them. The sudo
command line carries the file's path and the names the plugin declared,
never a value: an argument list shows in the process list to every local
account for as long as the run lasts (`ps -axww` on a Mac,
/proc/<pid>/cmdline on Linux without hidepid), and no owner process reads
the file at all.

Which names. The resident can write the plugin's `.env.secrets` and its
`plugin.json` (an agent-zone plugin lives in the resident's space), so
neither decides what reaches the commands. The owner's lock does: run-
plugin.sh passes `--names`, the `capabilities.secrets` of the manifest the
owner accepted, and a name the file sets that is not among them is
skipped and named in the run log. An adopted v1 plugin that declares none
(its format had no declaration) passes `--undeclared`, every name that
passes the checks below, each named in the log as undeclared
(docs/plugins.md). A v1 plugin the owner never adopted gets no run where
the lock can be told. The one run of a plugin the lock does not hold is
in a process owner_trust does not read as the owner's (no owner-private
directory that it holds, or another EA tree than its home's), which
cannot tell what the lock holds: it passes `--undeclared` too. That
process is not always another account's: the owner's own account reads
that way until its owner-private directory exists and is its own.
Whatever the mode, a name must match NAME and must not match DENIED: the
variables that steer the loader, the C library, the shell, the proxies
and certificates, an interpreter, the Claude CLI, git, sudo, and every
`EA_*` name, which the runner sets itself (no plugin needs its secrets to
set one: the runner gives it EA_DIR, EA_RUN_ID, EA_PLUGIN_* and
EA_GRAPH_LANE). `declared` and `mode` are the owner's side of the same
rule, over the manifest on stdin: the declared names the helper would
take, and what run-plugin.sh passes (`names A,B`, or `undeclared`).

The file is data. A line is `KEY=VALUE`, optionally with `export ` in
front and quotes around the value (an unquoted value may end in a
` # comment`); nothing in it is run. A value is one token of printable
characters with no whitespace. Every skip costs one stderr line that
names keys, never a value. A missing file sets nothing; a file that is not
a regular file, or cannot be read, is skipped with a line; a file larger
than MAX_BYTES is refused, and the command does not run (exit 2).

Run with `-I -S` and standard library only: from a file in the services'
tree, or with its text on stdin (`python3 -I -S - run ...`, for a tree that
lacks it), when the command then gets /dev/null as its input. Exit 127
when COMMAND does not exist, 126 when it cannot run, 2 for a bad call or a
refused file.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys

MAX_BYTES = 1 << 20

NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
LINE = re.compile(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)")
# A value becomes one environment entry, so any printable character but
# whitespace is taken.
VALUE = re.compile(r"[!-~]*")
# What a plugin's secrets may never set, declared or not.
DENIED = re.compile(r"""(?x)
    EA_\w*
  # the process and the shell
  | PATH|HOME|USER|LOGNAME|SHELL|SHLVL|PWD|OLDPWD|IFS|ENV|TERMINFO\w*|INPUTRC
  | BASH\w*|SHELLOPTS|PS[0-9]|PROMPT_COMMAND\w*|CDPATH|GLOBIGNORE|FIGNORE
  | HIST\w*|ZDOTDIR|FPATH|KSH_\w*|MAIL\w*|POSIXLY_CORRECT|TMPDIR|TMP|TEMP|XDG_\w*
  | EDITOR|VISUAL|PAGER|BROWSER|SSH_\w*|DISPLAY|SUDO_\w*|GIT_\w*|GNUPGHOME
  # the loader and the C library
  | LD_\w*|DYLD_\w*|GCONV_PATH|GLIBC_TUNABLES|MALLOC_\w*|LOCPATH|NLSPATH
  | RES_OPTIONS|HOSTALIASES|LOCALDOMAIN|TZDIR
  # proxies and certificates
  | \w*_PROXY|PROXY|SSL_\w*|\w*_CA_BUNDLE|\w*_CA_CERTS?|OPENSSL_\w*|SSLKEYLOGFILE
  | CURL_\w*|WGETRC|NETRC
  # interpreters and their package managers
  | PYTHON\w*|PIP_\w*|VIRTUAL_ENV|CONDA_\w*|UV_\w*
  | NODE_\w*|NPM_\w*|YARN_\w*|BUN_\w*|DENO_\w*
  | PERL\w*|RUBY\w*|GEM_\w*|BUNDLE_\w*|LUA_\w*
  | JAVA_TOOL_OPTIONS|JDK_JAVA_OPTIONS|CLASSPATH|DOTNET_\w*
  # the Claude CLI and the agent harnesses
  | CLAUDE\w*|ANTHROPIC_\w*|MCP_\w*|ENABLE_CLAUDEAI_MCP_SERVERS|DISABLE_\w*|OTEL_\w*
  | CODEX_\w*
""")


def warn(msg: str) -> None:
    sys.stderr.write(f"plugin-env: {msg}\n")


def allowed(name: str) -> bool:
    """Whether a plugin's secrets may ever set `name`."""
    return bool(NAME.fullmatch(name)) and not DENIED.fullmatch(name)


class Refused(Exception):
    """A file the helper will not read, said in one line."""


def read_file(path: str) -> str | None:
    """The text of the regular file at `path`; None when it is absent
    (silently) or is not a regular file or cannot be read (with a line).
    Opened without blocking, so a FIFO planted at the name never hangs the
    run, and checked on the open descriptor. Refused when it is larger
    than MAX_BYTES: a part of it would be a wrong answer."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as e:
        warn(f"{path}: skipped ({e.strerror or errno.errorcode.get(e.errno, 'unreadable')})")
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            warn(f"{path}: skipped (not a regular file)")
            return None
        if st.st_size > MAX_BYTES:
            raise Refused(f"{path} is larger than {MAX_BYTES // (1 << 20)} MiB")
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
            if len(data) > MAX_BYTES:
                raise Refused(f"{path} is larger than {MAX_BYTES // (1 << 20)} MiB")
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


def parse(text: str, label: str, names: frozenset | None) -> list[tuple[str, str]]:
    """The (name, value) pairs of `text` the plugin may set, in file order:
    each name in `names` (None: any, a v1 plugin that declares none) that
    passes allowed(). One stderr line per kind of skip, naming keys only."""
    pairs, refused, undeclared, unsafe = [], set(), set(), set()
    found, odd = entries(text)
    for key, value in found:
        if not allowed(key):
            refused.add(key)
        elif names is not None and key not in names:
            undeclared.add(key)
        elif value is None or not VALUE.fullmatch(value):
            unsafe.add(key)
        else:
            pairs.append((key, value))
    if refused:
        warn(f"{label}: never loaded from a plugin's secrets: {', '.join(sorted(refused))}")
    if undeclared:
        warn(f"{label}: skipped, the plugin's accepted manifest does not declare them as secrets: "
             f"{', '.join(sorted(undeclared))}")
    if unsafe:
        warn(f"{label}: skipped, the value is not plain data: {', '.join(sorted(unsafe))}")
    if odd:
        warn(f"{label}: skipped {odd} line(s) that are not KEY=VALUE")
    if names is None and pairs:
        warn(f"{label}: loaded with no declaration (a v1 plugin): "
             f"{', '.join(sorted({k for k, _v in pairs}))}; declare them as the plugin's secrets "
             "and accept its manifest again (docs/plugins.md)")
    return pairs


def declared(manifest: dict) -> list[str]:
    """The secret names a manifest declares that the helper may set, in
    order, without repeats: `capabilities.secrets`, or a v1 manifest's
    top-level `secrets`."""
    caps = manifest.get("capabilities") if isinstance(manifest.get("capabilities"), dict) else {}
    raw = caps.get("secrets") or manifest.get("secrets") or []
    out: list[str] = []
    for name in raw if isinstance(raw, list) else []:
        if isinstance(name, str) and allowed(name) and name not in out:
            out.append(name)
    return out


def mode(manifest: dict, locked: bool) -> list[str] | None:
    """The names a run may load, or None for any name that passes
    allowed(). A plugin in the owner's lock loads only what its accepted
    manifest declares; a v2 manifest always declares (none is an empty
    list). An adopted v1 plugin that declares nothing loads every allowed
    name: its format had no declaration. `locked` false with a v1 manifest
    is a run in a process owner_trust does not read as the owner's, which
    cannot tell what the lock holds (run-plugin.sh refuses a v1 plugin the
    owner never adopted, where it can tell, before it asks this). No
    owner-held declaration is read there, so it loads every allowed name
    as well, whichever account the process is."""
    names = declared(manifest)
    if manifest.get("manifest_version") == 2:
        return names
    if locked and names:
        return names
    return None


def _run(argv: list[str], from_stdin: bool) -> int:
    if len(argv) < 4 or "--" not in argv:
        warn("usage: plugin_env.py run FILE (--names A,B | --undeclared) -- COMMAND [ARG...]")
        return 2
    cut = argv.index("--")
    head, command = argv[:cut], argv[cut + 1:]
    if not command or len(head) not in (2, 3):
        warn("usage: plugin_env.py run FILE (--names A,B | --undeclared) -- COMMAND [ARG...]")
        return 2
    path, mode = head[0], head[1]
    if mode == "--names" and len(head) == 3:
        names: frozenset | None = frozenset(n for n in head[2].split(",") if n)
    elif mode == "--undeclared" and len(head) == 2:
        names = None
    else:
        warn("usage: plugin_env.py run FILE (--names A,B | --undeclared) -- COMMAND [ARG...]")
        return 2
    try:
        text = read_file(path)
    except Refused as e:
        warn(f"Error: {e}; the plugin's secrets were not loaded and its command did not run")
        return 2
    if text is not None:
        for key, value in parse(text, path, names):
            os.environ[key] = value
    if from_stdin:
        # The program came on stdin; the command reads nothing from it.
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)
        os.close(devnull)
    try:
        os.execvp(command[0], command)
    except FileNotFoundError:
        warn(f"{command[0]}: command not found")
        return 127
    except OSError as e:
        warn(f"{command[0]}: cannot run ({e.strerror or 'error'})")
        return 126
    return 0  # not reached: exec replaced this process


def main(argv: list[str], from_stdin: bool = False) -> int:
    verb = argv[0] if argv else ""
    if verb == "run":
        return _run(argv[1:], from_stdin)
    if verb in ("declared", "mode") and len(argv) == (1 if verb == "declared" else 2):
        try:
            manifest = json.load(sys.stdin)
        except ValueError:
            manifest = {}
        manifest = manifest if isinstance(manifest, dict) else {}
        if verb == "declared":
            print(",".join(declared(manifest)))
            return 0
        names = mode(manifest, argv[1] == "1")
        print("undeclared" if names is None else "names " + ",".join(names))
        return 0
    warn("usage: plugin_env.py run FILE (--names A,B | --undeclared) -- COMMAND [ARG...] | "
         "declared | mode LOCKED")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], from_stdin=sys.argv[0] == "-"))
