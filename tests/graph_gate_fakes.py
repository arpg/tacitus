"""A fake computer for deploy/enable-graph-gate.sh, on Linux and on a Mac.

The real script runs from a small git checkout of its own. Each folder that
is root's on a computer lies under the test's directory, and each tool that
changes a computer (users, services, owners of files) is a stub that logs
its call and leaves the mark the real one leaves. Nothing runs as root and
nothing outside the test's directory changes. Made-up values only.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import host_tools

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ("bash", "sh", "env", "git", "tar", "awk", "sed", "grep", "cut", "cat", "ls", "mkdir", "rm", "mv", "cp",
         "find", "dirname", "basename", "mktemp", "date", "tr", "head", "tail", "wc", "seq", "touch", "ln",
         "readlink", "printf")
CODE = ("deploy/enable-graph-gate.sh", "deploy/tree-custody.sh", "deploy/audit-refresh.sh",
        "deploy/macos/graph-gate.sh", "deploy/macos/launchd-reload.sh", "deploy/macos/graph-gate-run.py",
        "deploy/macos/graph-gate.sb", "deploy/macos/graph-gate-packages.txt",
        "preprocessor/graph_gate.py", "preprocessor/graph_gate_client.py", "preprocessor/graph_gate_signin.py",
        "preprocessor/graph_gate_passkey.py", "preprocessor/http_answer.py", "preprocessor/release_packages.py",
        "botcore/botcore/__init__.py")
TOKEN = '{"made": "up"}'
SIGNED_IN = {"ok": True, "signed_in": True, "mode": "observe", "account": "robin@example.test",
             "passkeys": 0, "pass_hours": 12.0}


class Host:
    """One fake computer. `system` is Linux or Darwin."""

    def __init__(self, base: Path, system: str, *, script: str | None = None):
        self.base, self.system, self.me = base, system, getpass.getuser()
        self.root, self.state, self.code = base / "r", base / "state", base / "checkout"
        self.bot, self.owner = base / "bot", base / "owner"
        self.auth = self.bot / ".ea" / "auth"
        for d in (self.root, self.state, self.auth, self.owner / ".ea-private"):
            d.mkdir(parents=True)
        for d in ("opt", "var/log", "var/lib", "var/run", "run", "etc/systemd/system", "Library/LaunchDaemons"):
            (self.root / d).mkdir(parents=True)
        self.log = self.state / "log"
        self.log.write_text("")
        self.python = self.root / "python3"
        self.token = self.auth / "msal_token_cache.json"
        self.token.write_text(TOKEN)
        self.info(SIGNED_IN)
        self.python_version("3.9")
        self._code(script)
        self._python()
        self.path = host_tools.toolbox(base, self._stubs(), TOOLS)

    # -- what the test sets and reads
    def info(self, doc: dict) -> None:
        (self.state / "info").write_text(json.dumps(doc))

    def mark(self, name: str) -> None:
        """A mark a stub looks for: machine-intel, no-python, python-writable,
        no-start, no-packages, package-link, no-load, slow-stop (the job is
        there for a while after its stop), disk-full (a copy into the
        owner's folder ends half-way), mediator (that job is there too)."""
        (self.state / name).write_text("")

    def unmark(self, name: str) -> None:
        (self.state / name).unlink()

    def python_version(self, version: str) -> None:
        (self.state / "version").write_text(version)

    def persons(self, path: Path) -> None:
        """The file at `path` belongs to a person, not to root."""
        (self.state / "persons").write_text(f"{path}\n")

    def types(self, answer: str) -> None:
        """What the person at the terminal answers to a question."""
        (self.state / "typed").write_text(f"{answer}\n")

    def at(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def run(self, *args: str) -> subprocess.CompletedProcess:
        self.log.write_text("")
        return subprocess.run(
            ["bash", str(self.code / "deploy" / "enable-graph-gate.sh"), *args],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120, cwd="/",
            env={"PATH": self.path, "SUDO_USER": self.me, "HOME": str(self.owner), "EA_AUDIT_REFRESH": "later"})

    def calls(self) -> list[str]:
        """The calls that change the computer, the test's directory out of
        them and the parts that differ in each run made plain."""
        out = []
        for line in self.log.read_text().splitlines():
            line = line.replace(str(self.root), "").replace(str(self.base), "")
            line = re.sub(r"(ea-gate\.new|\.gate\.env)\.\w+", r"\1.X", line)
            out.append(re.sub(rf"\b{re.escape(self.me)}\b", "OWNER", line).strip())
        return out

    # -- how it is made
    def _code(self, script: str | None) -> None:
        real = {"/usr/bin/python3": self.python, "/Library/Developer/CommandLineTools/usr/bin/python3": self.python}
        for rel in CODE:
            text = (ROOT / rel).read_text()
            if rel == "deploy/enable-graph-gate.sh":
                text = script or text
                text = self._swap(text, 'REAL_HOME="$(eval echo ~"$REAL_USER")"', f'REAL_HOME="{self.owner}"')
                text = self._swap(text, "$(eval echo ~ea-bot 2>/dev/null || echo /home/ea-bot)", str(self.bot))
                text = self._swap(text, "PY=/usr/bin/python3\n", f"PY={real['/usr/bin/python3']}\n")
                for path in ("/var/lib/ea-keys", "/opt/ea-gate", "/etc/ea-gate", "/var/log/ea-gate",
                             "/etc/systemd/system/"):
                    text = text.replace(path, f"{self.root}{path}")
                text = self._swap(text, "LIVE=/opt/ea-system\n", f"LIVE={self.root}/opt/ea-system\n")
                text = self._swap(text, "SOCKET=/run/", f"SOCKET={self.root}/run/")
                text = text.replace("</dev/tty", f'<"{self.state}/typed"')
            elif rel == "deploy/macos/graph-gate.sh":
                text = self._swap(text, "PATH=/usr/bin:/bin:/usr/sbin:/sbin\nexport PATH\n", "")
                text = self._swap(text, "SOCKET=/var/run/", f"SOCKET={self.root}/var/run/")
                text = self._swap(text, "PY=/Library/Developer/CommandLineTools/usr/bin/python3\n",
                                  f"PY={self.python}\n")
                text = self._swap(text, 'UNIT="/Library/', f'UNIT="{self.root}/Library/')
                text = self._swap(text, "JOB_LOG=/var/log/", f"JOB_LOG={self.root}/var/log/")
                text = self._swap(text, "/bin/bash ", "bash ")
                text = text.replace('"/Library/LaunchDaemons/edu.', f'"{self.root}/Library/LaunchDaemons/edu.')
            dst = self.code / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text)
        self.commit("the gate")

    @staticmethod
    def _swap(text: str, old: str, new: str) -> str:
        assert text.count(old) == 1, f"the script no longer holds exactly one {old!r}"
        return text.replace(old, new)

    def commit(self, message: str) -> None:
        env = {"PATH": os.environ["PATH"], "HOME": str(self.owner), "GIT_CONFIG_GLOBAL": os.devnull}
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", message]):
            subprocess.run(["git", *args], cwd=self.code, env=env, check=True, capture_output=True)

    def head(self) -> str:
        return subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=self.code, check=True,
                              capture_output=True, text=True).stdout.strip()

    def release(self, commit: str) -> Path:
        """The live tree is the updater's link to a release of `commit`."""
        opt = self.at("/opt")
        tree = opt / "ea-system.releases" / "v1.2.3"
        tree.mkdir(parents=True)
        (tree / ".deployed-commit").write_text(commit + "\n")
        (tree.parent / "current").symlink_to("v1.2.3")
        (opt / "ea-system").symlink_to("ea-system.releases/current")
        for path, mode in ((opt, 0o755), (tree.parent, 0o755), (tree, 0o755), (tree / ".deployed-commit", 0o644)):
            path.chmod(mode)
        return tree

    def history(self) -> Path:
        """The updater's own copy of the history, as the checkout has it now."""
        cache = self.owner / ".ea-private" / "update" / "tacitus.git"
        cache.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", "--bare", str(self.code), str(cache)], check=True, capture_output=True)
        return cache

    def _python(self) -> None:
        # The gate's Python: it answers for the gate (its socket decides if
        # one runs) and for pip, and runs everything else.
        sockets = f'[ -S "{self.root}/run/ea-gate/gate.sock" ] || [ -S "{self.root}/var/run/ea-gate/gate.sock" ]'
        self.python.write_text(f"""#!/bin/bash
S="{self.state}"
[ ! -e "$S/no-python" ] || exit 1
case "$*" in
  *"c.info(fresh=True)"*)
    if {sockets}; then cat "$S/info"; else echo '{{"ok": false}}'; fi ;;
  *"sys.version_info"*) cat "$S/version" ;;
  *"-m pip install"*)
    echo "pip $*" >> "$S/log"
    [ ! -e "$S/no-packages" ] || exit 1
    while [ $# -gt 0 ]; do
      if [ "$1" = --target ]; then
        mkdir -p "$2"; [ ! -e "$S/package-link" ] || ln -s /elsewhere "$2/link"
      fi
      shift
    done ;;
  *"import graph_gate, graph_client, msal"*) echo "load-check" >> "$S/log"; [ ! -e "$S/no-load" ] ;;
  *"import release_packages, cryptography"*)
    for at; do :; done
    [ ! -e "$S/no-load" ] && [ -f "$at/release_packages.py" ] && [ -d "$at/../.packages" ] ;;
  *"import msal, requests"*|*"import cryptography"*) ;;
  *"graph_client.authenticate()"*) echo "sign-in BROWSER=${{BROWSER:-}}" >> "$S/log" ;;
  *) exec "{sys.executable}" "$@" ;;
esac
""")
        self.python.chmod(0o755)

    def _stubs(self) -> dict[str, str]:
        s, r, py = self.state, self.root, sys.executable
        head = f'#!/bin/bash\nS="{s}"\nlog(){{ echo "$*" >> "$S/log"; }}\n'
        listen = (f'listen(){{ [ -e "$S/no-start" ] && return 0; mkdir -p "$1"; rm -f "$1/gate.sock"\n'
                  f'  ( cd "$1" && "{py}" -c \'import socket; socket.socket(socket.AF_UNIX).bind("gate.sock")\' ); }}\n')
        return {
            "uname": head + f'[ "$1" = -m ] && {{ [ -e "$S/machine-intel" ] && echo x86_64 || echo arm64; exit; }}\n'
                            f'echo {self.system}\n',
            "id": head + f"""case "$*" in
  -u) echo 0 ;;
  -un) echo root ;;
  "-u ea-keys"|ea-keys)
    if [ -e "$S/ds/Users/ea-keys/UniqueID" ]; then cat "$S/ds/Users/ea-keys/UniqueID"
    elif [ -e "$S/user" ]; then echo 498; else exit 1; fi ;;
  "-u {self.me}") echo {os.getuid()} ;;
  "-gn {self.me}") echo ownergroup ;;
  *) echo "id $*: not made up" >&2; exit 1 ;;
esac
""",
            "sudo": head + '[ "$1" = -u ] && { u="$2"; shift 2; } || u=root\nlog "as $u: ${1##*/}"\nexec "$@"\n',
            "install": head + f"""log "install $*"
dir= mode=
while [ $# -gt 0 ]; do case "$1" in
  -d) dir=1; shift ;; -o|-g) shift 2 ;; -m) mode="$2"; shift 2 ;; --) shift; break ;; *) break ;; esac; done
[ ! -e "$S/stopping" ] || log "the job still runs"
case "$1" in "{r}"/var/lib/ea-keys/*) [ ! -e "$S/disk-full" ] || {{ echo part > "$2"; exit 1; }} ;; esac
if [ -n "$dir" ]; then mkdir -p "$@"; else cp "$1" "$2" && command chmod "$mode" "$2"; fi
""",
            "chown": head + 'log "chown $*"\n',
            "chmod": head + f'log "chmod $*"\ncase "$1" in -N|+a) exit 0 ;; esac\n'
                            f'exec "{host_tools.host_tool("chmod")}" "$@"\n',
            "sleep": "#!/bin/sh\nexit 0\n",
            "stat": head + '[ "$1" = -f ] || exit 1\n[ "$2" = %u ] && { grep -qxF "$3" "$S/persons" 2>/dev/null && echo 501 || echo 0; exit; }\n'
                           '[ -e "$S/python-writable" ] && echo 775 || echo 755\n',
            "useradd": head + 'log "useradd $*"; touch "$S/user"\n',
            "systemctl": head + listen + f"""log "systemctl $*"
case "$1" in
  restart) rm -f "{r}/run/ea-gate/gate.sock"; listen "{r}/run/ea-gate"; touch "$S/running" ;;
  stop) rm -f "$S/running" "{r}/run/ea-gate/gate.sock" ;;
  is-active) [ -e "$S/running" ] && echo active || echo inactive ;;
esac
exit 0
""",
            "journalctl": head + 'echo "the last words of the gate"\n',
            "launchctl": head + listen + f"""[ "$1" = print ] || log "launchctl $*"
old() {{ [ -e "{r}/Library/LaunchDaemons/edu.colorado.ea-chat-bot.plist" ]; }}
case "$1 $2" in
  "print system/org.ea-system.ea-graph-gate")
    if [ -s "$S/stopping" ]; then sed 1d "$S/stopping" > "$S/left"; mv "$S/left" "$S/stopping"
    elif [ -e "$S/stopping" ]; then rm -f "$S/stopping" "$S/loaded"; fi
    [ -e "$S/loaded" ] && printf '\\tpid = 4242\\n' || exit 113 ;;
  "print system/org.ea-system.ea-chat-bot") ! old || exit 113 ;;
  "print system/edu.colorado.ea-chat-bot") old || exit 113 ;;
  "print system/org.ea-system.ea-mail-mediator") [ -e "$S/mediator" ] || exit 113 ;;
  print*) exit 113 ;;
  "bootstrap system") touch "$S/loaded"; listen "{r}/var/run/ea-gate" ;;
  bootout*)
    if [ -e "$S/slow-stop" ] && [ -e "$S/loaded" ]; then printf 'a\\nb\\nc\\n' > "$S/stopping"
    else rm -f "$S/loaded"; fi ;;
esac
""",
            "plutil": head + f'exec "{py}" -c \'import plistlib,sys; plistlib.load(open(sys.argv[1], "rb"))\' "$2"\n',
            "dscacheutil": "#!/bin/sh\nexit 0\n",
            "dscl": head + """verb="$2" at="$S/ds$3"
case "$verb" in
  -create) log "dscl $*"; mkdir -p "$at"; [ $# -lt 5 ] || printf '%s\\n' "$5" > "$at/$4" ;;
  -read) [ -e "$at/$4" ] || exit 56; echo "$4: $(cat "$at/$4")" ;;
  -list) echo "root 0"; echo "_someone 498"; [ "$3" != /Groups ] || echo "_group 497"
         for f in "$at"/*/"$4"; do [ -e "$f" ] && echo "$(basename "$(dirname "$f")") $(cat "$f")"; done; true ;;
esac
""",
        }
