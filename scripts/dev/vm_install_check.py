#!/usr/bin/env python3
"""vm_install_check: the clean install and setup, step by step, on a test machine.

Runs the path a new person takes (docs/INSTALL.md, the /setup skill) on a
disposable virtual machine over SSH, and writes one report per run: the
machine's facts, then one row per step with its id, the exact command, its
time limit, how long it took and its result. Every operating system gets
the same step ids, so the reports of several machines are a table of the
same rows (docs/dev/vm-install-check.md).

    python3 scripts/dev/vm_install_check.py --host admin@<address> --disposable
    python3 scripts/dev/vm_install_check.py --host admin@<address> --local . --wall
    python3 scripts/dev/vm_install_check.py --host admin@<address> --reset
    python3 scripts/dev/vm_install_check.py --list-steps --target ubuntu-24.04
    python3 scripts/dev/vm_install_check.py --host admin@<address> --models codex
    python3 scripts/dev/vm_install_check.py --ci          # on a GitHub-hosted runner only (CI)

`--models codex` is the person who has Codex and no Claude. A made-up Codex
(tests/install/fake-codex.sh) stands in for theirs, install.sh finds it and
asks nothing, and no step may ask for a Claude sign-in.

A step ends in one of four results:

    pass     it did what it should
    person   it stopped where a person must act (a browser sign-in, a click,
             a paste); the row says what, and only a step that declares it
             may end so
    fail     anything else; the row keeps the last lines of output
    skip     it does not apply to this machine or mode, or a step it needs
             did not pass

The run exits 0 only when every step passed, stopped at a declared person
step, or was skipped.

What differs between systems lives in TARGETS and FAMILIES (data, not
branches in the steps): the prerequisites and how to install them, the
service account's home, how to read a service, the files the root step
owns, and what --reset removes.

Safety, by construction:
  * it refuses localhost and the machine it runs on (by address, by host
    name and by machine id once connected);
  * it refuses a machine that already has a Tacitus install or its data,
    and prints what it found, unless --disposable says the machine may be
    changed and wiped;
  * the only files it sends are the made-up answers file (every address in
    it must be at an example domain), two small scripts of its own and,
    with --local, a git bundle of committed work; nothing from this
    machine's ~/.ea, ~/.ea-private or any credential;
  * it takes no password: the SSH sign-in is a key, and sudo on the target
    must not ask.

The runner is a parameter (SshRunner here, a fake in
tests/test_vm_install_check.py), so the whole sequence is tested without a
machine.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import getpass
import ipaddress
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
DEFAULT_ANSWERS = REPO / "tests" / "install" / "answers-assistant.json"
FAKE_CODEX = REPO / "tests" / "install" / "fake-codex.sh"
DEFAULT_REPO_URL = "https://github.com/arpg/tacitus.git"
WORK = "vmcheck"          # the harness's own folder in the target user's home
CHECKOUT = "ea-system"    # the checkout, where docs/INSTALL.md puts it
TAIL_LINES = 25
MIN_FREE_GB = 4

RESULTS = ("pass", "person", "fail", "skip")

# The made-up Codex of a --models codex run, and its made-up sign-in; a
# real one is not a link into the harness's own folder.
RESET_FAKE_CODEX = (f"case \"$(readlink ~/.local/bin/codex 2>/dev/null)\" in */{WORK}/*) "
                    "rm -f ~/.local/bin/codex; grep -qs made_up ~/.codex/auth.json && rm -f ~/.codex/auth.json;; "
                    "esac; true")

# ── What differs between systems: data ──────────────────────────────

# A family is what every version of one system shares.
FAMILIES = {
    "macos": {
        "bot_home": "/Users/ea-bot",
        "user_script": "scripts/install/setup-ea-user-macos.sh",
        # The services the root step loads, by role; a role absent from the
        # mode is skipped (the bot runs only with a chat).
        "service_state": "sudo -n launchctl print system/org.ea-system.{name} >/dev/null 2>&1",
        "services": {"bot": "ea-chat-bot", "mediator": "ea-mail-mediator"},
        "stat": "stat -f '%N %Sp %Su:%Sg %m %z'",
        "service_pid": "sudo -n launchctl list | awk '$3 == \"org.ea-system.{name}\" {{print \"{name} pid=\" $1}}'",
        "owned_files": [
            "/Library/LaunchDaemons/org.ea-system.ea-chat-bot.plist",
            "/Library/LaunchDaemons/org.ea-system.ea-mail-mediator.plist",
            "/Library/LaunchDaemons/org.ea-system.tacitus-update.plist",
            "/Library/LaunchDaemons/org.ea-system.ea-tool-gateway.plist",
            "/etc/sudoers.d/ea-bot", "/etc/sudoers.d/ea-services",
            "/usr/local/libexec/ea-service-run.sh",
            # The root step's audit fixes on a Mac: ssh's drop-in, the
            # cron and at deny lines for ea-bot, and its network policy.
            "/etc/ssh/sshd_config.d/01-ea-deny-resident.conf",
            "/usr/lib/cron/cron.deny", "/usr/lib/cron/at.deny",
            "/Library/LaunchDaemons/org.ea-system.ea-resident-netpolicy.plist",
            "/etc/ea/resident-netpolicy.pf", "/usr/local/libexec/ea-resident-netpolicy-load.sh",
        ],
        "account": "dscl . -read /Users/ea-bot UniqueID PrimaryGroupID NFSHomeDirectory 2>/dev/null | tr '\\n' ' '",
        "has_expect": "test -x /usr/bin/expect",
        "reset": [
            "crontab -l 2>/dev/null | sed '/^# >>> EA System setup.sh/,/^# <<< EA System setup.sh/d' | crontab - 2>/dev/null || true",
            "sudo -n bash ~/ea-system/deploy/macos/install-services.sh --remove 2>/dev/null || true",
            "for t in /Applications/Tailscale.app/Contents/MacOS/Tailscale /opt/homebrew/bin/tailscale /usr/local/bin/tailscale; do [ -x \"$t\" ] && { sudo -n \"$t\" serve --https=8444 off 2>/dev/null; break; }; done; true",
            "sudo -n rm -f /etc/sudoers.d/ea-bot /etc/sudoers.d/ea-services",
            "sudo -n rm -f /etc/ssh/sshd_config.d/01-ea-deny-resident.conf",
            "for f in /usr/lib/cron/cron.deny /usr/lib/cron/at.deny; do [ -f \"$f\" ] && sudo -n sed -i '' '/^ea-bot$/d' \"$f\"; done; true",
            "sudo -n launchctl bootout system/org.ea-system.ea-resident-netpolicy 2>/dev/null; "
            "sudo -n pfctl -a com.apple/250.ea-resident -F all >/dev/null 2>&1; "
            "t=/var/run/ea-resident-netpolicy.token; tok=\"$(sudo -n cat \"$t\" 2>/dev/null)\"; [ -n \"$tok\" ] && sudo -n pfctl -X \"$tok\" >/dev/null 2>&1; "
            "sudo -n rm -f /Library/LaunchDaemons/org.ea-system.ea-resident-netpolicy.plist \"$t\" "
            "/etc/ea/resident-netpolicy.pf /usr/local/libexec/ea-resident-netpolicy-load.sh; "
            "sudo -n rmdir /etc/ea 2>/dev/null; true",
            "sudo -n rm -rf /opt/ea-system /opt/ea-system.releases",
            "u=$(id -u ea-bot 2>/dev/null); [ -n \"$u\" ] && sudo -n rm -rf \"/tmp/cc-socks-$u\"; sudo -n rm -rf /tmp/cc-socks; true",
            "sudo -n dscl . -delete /Users/ea-bot 2>/dev/null; sudo -n dscl . -delete /Groups/ea 2>/dev/null; sudo -n rm -rf /Users/ea-bot; true",
            "rm -rf ~/.ea ~/.ea-private ~/.ea-mediator-staging ~/ea-system ~/.local/share/ea-system ~/crontab.master",
            "rm -rf ~/.local/bin/claude ~/.local/share/claude",
            RESET_FAKE_CODEX,
            "chmod o+x ~ 2>/dev/null; true",
        ],
        "reset_keeps": [
            "the Python interpreter the prereqs step installed (Homebrew python@3.12) and the "
            "packages pip put into it",
            "Homebrew itself and the Command Line Tools",
            "privacy permissions macOS recorded (System Settings > Privacy & Security)",
            "the update job's log lines in the system log",
            "Claude Code's own settings (~/.claude, ~/.claude.json), which may predate the run",
        ],
    },
    "linux": {
        "bot_home": "/home/ea-bot",
        "user_script": "scripts/install/setup-ea-user.sh",
        "service_state": "systemctl is-active --quiet {name}",
        "services": {"bot": "ea-chat-bot", "mediator": "ea-mail-mediator"},
        "stat": "stat -c '%n %A %U:%G %Y %s'",
        "service_pid": "systemctl show -p MainPID --value {name} | sed 's/^/{name} pid=/'",
        "owned_files": [
            "/etc/systemd/system/ea-chat-bot.service",
            "/etc/systemd/system/ea-mail-mediator.service",
            "/etc/sudoers.d/ea-bot", "/etc/sudoers.d/ea-chat-bot",
        ],
        "account": "getent passwd ea-bot",
        "has_expect": "command -v expect >/dev/null",
        "reset": [
            "crontab -l 2>/dev/null | sed '/^# >>> EA System setup.sh/,/^# <<< EA System setup.sh/d' | crontab - 2>/dev/null || true",
            "sudo -n systemctl disable --now ea-chat-bot ea-mail-mediator tacitus-update.timer 2>/dev/null; true",
            "sudo -n rm -rf /etc/systemd/system/ea-chat-bot.service* /etc/systemd/system/ea-mail-mediator.service* "
            "/etc/systemd/system/tacitus-update.*; sudo -n systemctl daemon-reload; true",
            "[ -e /etc/apparmor.d/ea-mail-mediator ] && sudo -n apparmor_parser -R /etc/apparmor.d/ea-mail-mediator "
            "2>/dev/null; sudo -n rm -f /etc/apparmor.d/ea-mail-mediator; true",
            "command -v tailscale >/dev/null && sudo -n tailscale serve --https=8444 off 2>/dev/null; true",
            "sudo -n rm -f /etc/sudoers.d/ea-bot /etc/sudoers.d/ea-chat-bot",
            "sudo -n rm -rf /opt/ea-system /opt/ea-system.releases",
            "u=$(id -u ea-bot 2>/dev/null); [ -n \"$u\" ] && sudo -n rm -rf \"/tmp/cc-socks-$u\"; sudo -n rm -rf /tmp/cc-socks; true",
            "sudo -n userdel -r ea-bot 2>/dev/null; sudo -n groupdel ea 2>/dev/null; true",
            "rm -rf ~/.ea ~/.ea-private ~/.ea-mediator-staging ~/ea-system ~/.local/share/ea-system ~/crontab.master",
            "rm -rf ~/.local/bin/claude ~/.local/share/claude",
            RESET_FAKE_CODEX,
            "chmod o+x ~ 2>/dev/null; true",
        ],
        "reset_keeps": [
            "the packages the prereqs step installed with apt and what pip put into the system Python",
            "the network policy, ssh and /proc settings a later root step may add (none on a first run)",
            "Claude Code's own settings (~/.claude, ~/.claude.json), which may predate the run",
        ],
    },
}

# A target is one system and version. `match` picks it from the facts;
# `prereqs` are (name, check, install, hint): install is what install.sh's
# own hint has a person type, run by the harness; None means a person must
# act, and the hint says how.
_MAC_PREREQS = [
    ("git", "command -v git >/dev/null", None, "xcode-select --install, then click Install"),
    ("curl", "command -v curl >/dev/null", None, "ships with macOS"),
    ("brew", "test -x /opt/homebrew/bin/brew || test -x /usr/local/bin/brew", None,
     "Homebrew from https://brew.sh (one command; it asks for the password)"),
    ("python 3.10-3.14",
     "for p in /opt/homebrew/opt/python@3.1[0-4]/libexec/bin/python3 /usr/local/opt/python@3.1[0-4]/libexec/bin/python3; "
     "do [ -x \"$p\" ] && exit 0; done; exit 1",
     "B=/opt/homebrew/bin/brew; [ -x $B ] || B=/usr/local/bin/brew; HOMEBREW_NO_AUTO_UPDATE=1 $B install python@3.12",
     "brew install python@3.12"),
    ("sudo without a password", "sudo -n true", None, "a test account with passwordless sudo"),
    ("expect (the harness's root-step driver)", "test -x /usr/bin/expect", None, "ships with macOS"),
]
_UBUNTU_PREREQS = [
    ("git", "command -v git >/dev/null", "sudo -n apt-get update -qq && sudo -n apt-get install -y -qq git", ""),
    ("curl", "command -v curl >/dev/null", "sudo -n apt-get install -y -qq curl", ""),
    ("python 3.10-3.14", "/usr/bin/python3 -c 'import sys; sys.exit(0 if (3,10) <= sys.version_info[:2] <= (3,14) else 1)'",
     None, "a release whose python3 is 3.10 to 3.14"),
    ("pip", "/usr/bin/python3 -m pip --version >/dev/null 2>&1", "sudo -n apt-get install -y -qq python3-pip", ""),
    ("sudo without a password", "sudo -n true", None, "a test account with passwordless sudo"),
    ("expect (the harness's root-step driver)", "command -v expect >/dev/null", "sudo -n apt-get install -y -qq expect", ""),
]
TARGETS = {
    "macos-26": {"family": "macos", "match": {"os": "Darwin", "major": "26"}, "prereqs": _MAC_PREREQS},
    "macos-15": {"family": "macos", "match": {"os": "Darwin", "major": "15"}, "prereqs": _MAC_PREREQS},
    # The Linux versions CI runs on (.github/workflows/ci.yml): the wall on
    # ubuntu-22.04, the Python floor; this check on ubuntu-24.04 and on
    # ubuntu-latest, which is 26.04.
    "ubuntu-22.04": {"family": "linux", "match": {"os": "Linux", "id": "ubuntu", "version": "22.04"},
                     "prereqs": _UBUNTU_PREREQS},
    "ubuntu-24.04": {"family": "linux", "match": {"os": "Linux", "id": "ubuntu", "version": "24.04"},
                     "prereqs": _UBUNTU_PREREQS},
    "ubuntu-26.04": {"family": "linux", "match": {"os": "Linux", "id": "ubuntu", "version": "26.04"},
                     "prereqs": _UBUNTU_PREREQS},
}

# The doctor's FAILs no account can fill (docs/install-testing.md,
# "Expected misses"), after the root step and before it.
EXPECTED_MISSING = "ea-bot: Claude login,auth: msal_token_cache.json,EA-Managed calendar"
EXPECTED_MISSING_BEFORE_ROOT = (EXPECTED_MISSING + ",owner trust: chat settings,service:,ea-bot user,"
                                "owner in group ea,ea-bot:,dir: ~/.ea,crontab")
# With Codex alone the made-up Codex is signed in, so no model's login is missing.
CLAUDE_MISS = "ea-bot: Claude login,"
# What asks a person for Claude. With Codex alone no step may print it.
ASKS_FOR_CLAUDE = re.compile(
    r"claude setup-token|claude auth login|claude\.ai/install\.sh|ea-bot-token\.sh|\bbot-login\b"
    r"|Claude (?:login|sign-in)|(?:sign|log)(?:s|ed)?(?:[ -][\w'-]+){0,2} in to Claude"
    r"|Claude(?: Code)? in \(/login|env HOME=\S+ claude\b|\binstall(?:s|ing)? Claude Code", re.I)
# The offer install.sh and the setup page end their list with. It asks for nothing.
OFFERS_CLAUDE = re.compile(r"^\W*To add Claude later, run(?: one command)?: .*$", re.M)
# The root steps only a person can finish (deploy/apply-host*.sh unit names).
PERSON_UNITS = {"bot-login": "ea-bot's Claude login: open the link the root step prints, approve with "
                             "a Claude account, paste the code back, then paste the token "
                             "(scripts/install/ea-bot-token.sh)",
                # A machine with no Tailscale (a CI runner, a fresh VM) stops here; one on a tailnet passes.
                "web-serve": "Tailscale installed and signed in on this machine, for the web chat on the tailnet "
                             "(docs/SETUP.md, Web chat)"}
ROOT_PERSON = "; ".join(PERSON_UNITS.values())
OUTLOOK_SIGN_IN = ("the Outlook sign-in: python3 preprocessor/graph_client.py (a link and a code for a "
                   "browser; needs the app registration from docs/it-request.md)")

# ── The runner ──────────────────────────────────────────────────────


@dataclass
class Result:
    rc: int
    out: str
    seconds: float = 0.0
    timed_out: bool = False


class SshRunner:
    """Commands on the target over ssh, always under bash (a Mac's login
    shell is zsh). Key sign-in only: BatchMode makes a password prompt an
    error, never a question."""

    def __init__(self, host: str):
        self.host = host
        self.base = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                     "-o", "ServerAliveInterval=30", host]

    def argv(self, cmd: str) -> list:
        return self.base + ["bash -c " + shlex.quote(cmd)]

    def run(self, cmd: str, timeout: int, stdin: bytes | None = None) -> Result:
        t0 = time.monotonic()
        try:
            p = subprocess.run(self.argv(cmd), input=stdin,
                               capture_output=True, timeout=timeout)
            out = (p.stdout + p.stderr).decode("utf-8", "replace")
            return Result(p.returncode, out, time.monotonic() - t0)
        except subprocess.TimeoutExpired as e:
            out = ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace")
            return Result(124, out, time.monotonic() - t0, timed_out=True)

    def put(self, data: bytes, remote_path: str, mode: str = "600") -> Result:
        return self.run(f"umask 077 && mkdir -p \"$(dirname {remote_path})\" && cat > {remote_path} "
                        f"&& chmod {mode} {remote_path}", 120, stdin=data)


class LocalRunner(SshRunner):
    """The same commands on this machine, for CI: a GitHub-hosted runner is
    a disposable machine, so the harness may install into it. `main` builds
    it only after `ci_refusal` says the machine is one."""

    def __init__(self, host: str = ""):
        self.host = host
        self.base = []

    def argv(self, cmd: str) -> list:
        # A new login each time, as ssh gives a person: this process's group
        # list predates the `ea` group the root step adds the owner to, so
        # each command runs through sudo as the same user to read the new
        # list. The two GitHub variables the clone step reads go along.
        keep = [f"{k}={os.environ[k]}" for k in ("GITHUB_WORKSPACE", "HOMEBREW_NO_AUTO_UPDATE") if k in os.environ]
        return ["sudo", "-n", "-u", getpass.getuser(), "-H", "env", *keep, "bash", "-c", cmd]


def ci_refusal(env=None) -> str:
    """Why --ci must not run here, or ''. Only a GitHub-hosted runner is
    disposable; a self-hosted runner or any other machine is refused."""
    env = os.environ if env is None else env
    if env.get("GITHUB_ACTIONS") != "true" or env.get("RUNNER_ENVIRONMENT") != "github-hosted":
        return "--ci runs only on a GitHub-hosted runner (GITHUB_ACTIONS=true, RUNNER_ENVIRONMENT=github-hosted)"
    if not env.get("GITHUB_WORKSPACE"):
        return "GITHUB_WORKSPACE is not set"
    return ""


# ── Steps ───────────────────────────────────────────────────────────


@dataclass
class Step:
    id: str
    title: str
    timeout: int
    person: str = ""          # the act a person must do, when the step may stop there
    needs: tuple = ()         # step ids that must pass (or stop at a person) first
    optional: bool = False    # runs only when asked (the wall)
    chat_only: bool = False   # runs only in a mode with a chat
    codex_only: bool = False  # runs only with --models codex


STEPS = [
    Step("facts", "Machine facts: OS, version, CPU, memory, free disk, Python, git", 60),
    Step("safety", "The target is not this machine and holds no Tacitus install or data", 60, needs=("facts",)),
    Step("prereqs", "Prerequisites install.sh asks for, installed the way it says", 900,
         person="install what install.sh names that this harness cannot (Homebrew, sudo rights)",
         needs=("safety",)),
    Step("fetch", "The code: a clone of the ref, or the local work as a git bundle", 600, needs=("prereqs",)),
    Step("codex-program", "A made-up Codex as the person's own, and no Claude", 60, needs=("fetch",),
         codex_only=True),
    Step("install-check", "./install.sh --check", 120, needs=("fetch",)),
    Step("install", "./install.sh --no-launch (the AI program, the Python packages)", 1200,
         needs=("install-check",)),
    Step("setup-mode", "setup.sh --profile <mode> --acknowledged (the /setup skill, section 1)", 900,
         needs=("install",)),
    Step("setup-questions", "The setup questions from the made-up answers file (user_init.py, by phase)", 300,
         needs=("setup-mode",)),
    Step("doctor-setup", "The doctor after setup: only the misses the root step and the accounts fill", 180,
         needs=("setup-questions",)),
    Step("root-plan", "sudo bash deploy/apply-host.sh --plan", 300, needs=("setup-questions",)),
    Step("root", "sudo bash deploy/apply-host.sh (the one root step, values typed back)", 1800,
         person=ROOT_PERSON, needs=("root-plan",)),
    Step("codex", "The person's own Codex sign-in, then bash deploy/enable-codex.sh", 600, needs=("root",),
         codex_only=True),
    Step("root-again", "The root step again: it runs only what is missing and changes nothing else", 900,
         person=ROOT_PERSON, needs=("root",)),
    Step("doctor", "The doctor: only the misses no account can fill", 300, needs=("root",)),
    Step("first-run-services", "The services the root step loaded are running", 120, needs=("root",)),
    Step("first-run-webchat", "The web chat answers on loopback", 60, needs=("first-run-services",),
         chat_only=True),
    Step("first-run-briefing", "One briefing by hand: completes, or stops at the first account it needs", 600,
         person=OUTLOOK_SIGN_IN, needs=("root",)),
    Step("owner-steps", "The list of the person's own steps names both Codex sign-ins", 60, needs=("install",),
         codex_only=True),
    Step("codex-alone", "Codex is the one model set up, and no Claude was installed", 60, needs=("codex",),
         codex_only=True),
    Step("wall", "python3 tests/run_wall.py with the install's Python", 5400, needs=("install",), optional=True),
]
STEP_IDS = [s.id for s in STEPS]

ENV = 'export PATH="$HOME/.local/share/ea-system/bin:$HOME/.local/bin:$PATH"; cd ~/' + CHECKOUT

# The driver for the one root step. It types back each value the confirm
# screen shows (the made-up values setup wrote), answers yes, and stops a
# step only a person can finish (ea-bot's Claude sign-in) so the steps
# after it run. Words a full-screen program draws are split by cursor
# moves, hence \S between them.
ROOT_DRIVER = r"""#!/usr/bin/expect -f
set timeout 300
log_user 1
array set shown {}
spawn -noecho bash -c [lindex $argv 0]
expect {
  -re {\n    ([A-Za-z0-9_.]+) = ([^\r\n]*)\r} { set shown($expect_out(1,string)) $expect_out(2,string); exp_continue }
  -re {type the value of ([A-Za-z0-9_.]+) back[^:]*: } {
    set k $expect_out(1,string)
    if {[info exists shown($k)]} { send -- "$shown($k)\r" } else { send "\r" }
    exp_continue
  }
  -re {Type yes to go on: } { send "yes\r"; exp_continue }
  -re {Paste\S{0,10}code\S{0,10}here} {
    puts "\n\[vm_install_check: a person signs ea-bot in to Claude here; stopping claude setup-token\]"
    catch {exec sudo -n pkill -INT -f {[c]laude setup-token}}
    exp_continue
  }
  -re {Paste the token[^:]*: } { send "\r"; exp_continue }
  timeout { puts "\n\[vm_install_check: no output for 300 s\]"; exit 124 }
  eof
}
catch wait result
exit [lindex $result 3]
"""

FACTS = r"""
os=$(uname -s); echo "os=$os"; echo "arch=$(uname -m)"; echo "hostname=$(uname -n)"
if [ "$os" = Darwin ]; then
  echo "name=macOS"; echo "version=$(sw_vers -productVersion)"; echo "build=$(sw_vers -buildVersion)"
  echo "cpu=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)"; echo "memory_bytes=$(sysctl -n hw.memsize)"
  echo "machine_id=$(ioreg -rd1 -c IOPlatformExpertDevice | awk -F'"' '/IOPlatformUUID/{print $4}')"
else
  . /etc/os-release 2>/dev/null; echo "name=${NAME:-Linux}"; echo "id=${ID:-}"; echo "version=${VERSION_ID:-}"
  echo "cpu=$(awk -F': ' '/model name/{print $2; exit}' /proc/cpuinfo)"
  echo "memory_bytes=$(awk '/MemTotal/{print $2*1024}' /proc/meminfo)"
  echo "machine_id=$(cat /etc/machine-id 2>/dev/null)"
fi
echo "free_kb=$(df -Pk / | awk 'NR==2{print $4}')"
echo "system_python=$(/usr/bin/python3 --version 2>&1 | head -1)"
echo "git=$(git --version 2>/dev/null)"
echo "bash=$BASH_VERSION"
echo "user=$(id -un)"
"""


def parse_facts(text: str) -> dict:
    facts = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            facts[k.strip()] = v.strip()
    return facts


def pick_target(facts: dict, wanted: str = "") -> str:
    if wanted:
        if wanted not in TARGETS:
            raise SystemExit(f"unknown --target {wanted}: one of {', '.join(TARGETS)}")
        return wanted
    major = facts.get("version", "").split(".")[0]
    for name, t in TARGETS.items():
        m = t["match"]
        if m["os"] != facts.get("os"):
            continue
        if m["os"] == "Darwin" and m["major"] == major:
            return name
        if m["os"] == "Linux" and m["id"] == facts.get("id") and m["version"] == facts.get("version"):
            return name
    return ""


# ── Safety ──────────────────────────────────────────────────────────


def _local_names() -> set:
    names = {"localhost", "127.0.0.1", "::1", socket.gethostname().lower()}
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            names.add(info[4][0])
    except OSError:
        pass
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout
        names.update(out.split())
    except (OSError, subprocess.SubprocessError):
        pass
    return names


def _local_machine_id() -> str:
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            return Path(p).read_text().strip()
        except OSError:
            pass
    return ""


def refuse_local(host: str, local_names: set | None = None) -> str:
    """The reason to refuse `host` before connecting, or ''."""
    addr = host.rsplit("@", 1)[-1].strip("[]").lower()
    names = {n.lower() for n in (_local_names() if local_names is None else local_names)}
    if addr in names:
        return f"{addr} is this machine"
    try:
        if ipaddress.ip_address(addr).is_loopback:
            return f"{addr} is a loopback address"
    except ValueError:
        pass
    return ""


def refuse_same_machine(facts: dict, local_id: str, local_host: str) -> str:
    if local_id and facts.get("machine_id") == local_id:
        return "the target's machine id is this machine's"
    if local_host and facts.get("hostname", "").lower() == local_host.lower():
        return "the target's host name is this machine's"
    return ""


PRESENCE = r"""
for p in ~/.ea ~/.ea-private ~/.ea-mediator-staging /opt/ea-system /Users/ea-bot /home/ea-bot; do [ -e "$p" ] && echo "found: $p"; done
id ea-bot >/dev/null 2>&1 && echo "found: the ea-bot account"
crontab -l 2>/dev/null | grep -q 'EA System' && echo "found: Tacitus cron lines"
for f in /Library/LaunchDaemons/org.ea-system.*.plist /etc/systemd/system/ea-chat-bot.service /etc/ssh/sshd_config.d/01-ea-deny-resident.conf /etc/ea/resident-netpolicy.pf; do [ -e "$f" ] && echo "found: $f"; done
for d in /tmp/cc-socks-*; do [ -e "$d" ] || continue; u=$(ls -nd "$d" | awk "{print \$3}"); [ -n "$u" ] && ! id "$u" >/dev/null 2>&1 && echo "found: $d (its owner has no account)"; done
grep -qx ea-bot /usr/lib/cron/cron.deny /usr/lib/cron/at.deny 2>/dev/null && echo "found: ea-bot in a cron or at deny file"
true
"""

_EXAMPLE_DOMAIN = re.compile(r"(^|\.)(example\.(org|com|net|edu)|example|test|invalid|ts\.net)$")


def check_answers(path: Path) -> dict:
    """The answers file, read, after checking every address in it is made
    up: at an example domain (RFC 2606) or a made-up tailnet name."""
    data = json.loads(path.read_text())
    text = json.dumps(data)
    for addr in re.findall(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+)", text):
        if not _EXAMPLE_DOMAIN.search(addr.lower()):
            raise SystemExit(f"{path}: the address domain {addr} is not an example domain; "
                             "the harness sends made-up values only")
    host = str(data.get("web-chat-host") or "")
    if host and not (host.endswith(".example") or "example" in host):
        raise SystemExit(f"{path}: web-chat-host {host} must be a made-up name")
    return data


# ── The run ─────────────────────────────────────────────────────────


@dataclass
class Row:
    id: str
    title: str
    command: str
    timeout: int
    result: str = "skip"
    seconds: float = 0.0
    note: str = ""
    tail: str = ""


@dataclass
class Run:
    runner: object
    opts: argparse.Namespace
    facts: dict = field(default_factory=dict)
    target: str = ""
    rows: list = field(default_factory=list)
    data: dict = field(default_factory=dict)   # what one step tells a later one

    @property
    def family(self) -> dict:
        return FAMILIES[TARGETS[self.target]["family"]] if self.target else FAMILIES["linux"]

    def done(self, sid: str) -> bool:
        return any(r.id == sid and r.result in ("pass", "person") for r in self.rows)

    def sh(self, cmd: str, timeout: int, stdin: bytes | None = None) -> Result:
        return self.runner.run(cmd, timeout, stdin)


def _clean(text: str) -> str:
    """The text without terminal escapes (colors, cursor moves, links)."""
    return re.sub(r"\x1b\[[0-9;?<>]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][0-9A-Za-z]|\x1b[78=>]", "", text)


def _tail(text: str, n: int = TAIL_LINES) -> str:
    """The last lines worth reading: no escapes, no spinner frames, and a
    sign-in link (one-time, of no use to a reader) shown as <sign-in link>."""
    text = re.sub(r"https://\S*oauth\S*", "<sign-in link>", _clean(text))
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip() and len(ln.strip()) > 1]
    return "\n".join(lines[-n:])


def _head(text: str, n: int = 200) -> str:
    """The first lines worth reading, as _tail masks and cleans them: the
    earliest failed unit is the one a report is about, so a long run keeps
    its start."""
    return "\n".join(_tail(text, 10 ** 6).splitlines()[:n])


def failed_sections(out: str, head: int = 4, tail: int = 12) -> str:
    """The output of each step a root run reports as failed: the `Step i of
    n: <title>` line, or the `Running <script>: <what>` line of a script the
    boundary audit names, its first `head` lines and its last `tail` lines. The
    end of a whole run holds the audit scripts' lines, long after an early
    step ran; this keeps what the failing step itself printed."""
    out = _clean(out)
    sections: list = []
    for ln in out.splitlines():
        if re.match(r"^(Step \d+ of \d+|Running [a-z-]+): |^Checking again$", ln):
            sections.append([ln.rstrip()])
        elif sections:
            sections[-1].append(ln.rstrip())
    kept = []
    for sec in sections:
        start, _, rest = sec[0].partition(": ")
        title = start[len("Running "):] if start.startswith("Running ") else rest.strip()
        if not title:
            continue
        if not any(re.match(rf"^\s*{re.escape(title)}: failed", ln) for ln in sec[1:]):
            continue
        body = [ln for ln in sec[1:] if ln.strip() and len(ln.strip()) > 1]
        if len(body) > head + tail:
            body = body[:head] + [f"  ... {len(body) - head - tail} lines left out ..."] + body[-tail:]
        kept.append("\n".join([sec[0]] + body))
    return "\n".join(kept)


def _codex_alone(run: Run) -> bool:
    return run.opts.models == "codex"


def _person_units(run: Run) -> dict:
    """The root steps that may wait for a person: with Codex alone, never
    the Claude sign-in."""
    return {k: v for k, v in PERSON_UNITS.items() if k != "bot-login" or not _codex_alone(run)}


def _has_chat(mode: str) -> bool:
    return mode in ("assistant", "collaborator")


def step_facts(run: Run, step: Step):
    r = run.sh(FACTS, step.timeout)
    run.facts = parse_facts(r.out)
    if r.rc != 0 or "os" not in run.facts:
        return "fail", "could not read the machine's facts", r, FACTS.strip()
    run.target = pick_target(run.facts, run.opts.target)
    if not run.target:
        return "fail", (f"no target in TARGETS matches {run.facts.get('name')} {run.facts.get('version')}: "
                        "add one (docs/dev/vm-install-check.md)"), r, "uname; sw_vers or /etc/os-release"
    free_gb = int(run.facts.get("free_kb") or 0) / 1048576
    note = f"target {run.target}, {free_gb:.1f} GB free"
    if free_gb < MIN_FREE_GB:
        return "fail", note + f": below {MIN_FREE_GB} GB", r, "df -Pk /"
    return "pass", note, r, "uname; sw_vers or /etc/os-release; df -Pk /"


def step_safety(run: Run, step: Step):
    # In CI the machine is the runner itself, by design; ci_refusal has
    # already checked that it is a disposable hosted one.
    why = "" if run.opts.ci else refuse_same_machine(run.facts, _local_machine_id(), socket.gethostname())
    if why:
        return "fail", f"refused: {why}", Result(1, ""), "machine id and host name"
    r = run.sh(PRESENCE, step.timeout)
    found = [ln[len("found: "):] for ln in r.out.splitlines() if ln.startswith("found: ")]
    if found and not run.opts.disposable:
        return "fail", ("refused: the target already has " + "; ".join(found)
                        + ". Pass --disposable if it may be changed and wiped, or --reset first."), r, PRESENCE.strip()
    note = "nothing of Tacitus found" if not found else "found (--disposable): " + "; ".join(found)
    return "pass", note, r, "ls ~/.ea ~/.ea-private /opt/ea-system; id ea-bot; crontab -l"


def step_prereqs(run: Run, step: Step):
    lines, missing_person, cmds = [], [], []
    total = Result(0, "")
    for name, check, install, hint in TARGETS[run.target]["prereqs"]:
        r = run.sh(check, 60)
        if r.rc == 0:
            lines.append(f"{name}: present")
            continue
        if install is None:
            lines.append(f"{name}: MISSING ({hint})")
            missing_person.append(name)
            continue
        cmds.append(install)
        r2 = run.sh(install, step.timeout)
        total.out += r2.out
        again = run.sh(check, 60)
        lines.append(f"{name}: installed ({install})" if again.rc == 0 else f"{name}: install FAILED")
        if again.rc != 0:
            return "fail", "; ".join(lines), total, " && ".join(cmds) or "checks only"
    total.out += "\n".join(lines)
    if missing_person:
        return "person", "a person installs: " + ", ".join(missing_person), total, "checks only"
    return "pass", "; ".join(lines), total, " && ".join(cmds) or "checks only"


def step_fetch(run: Run, step: Step):
    o = run.opts
    pre = f"cd ~ && rm -rf ~/{CHECKOUT} && " if o.disposable else "cd ~ && "
    if o.ci:
        # The runner's own checkout, cloned as a new person's checkout, so
        # the run reads the commit under test (a pull request's merge commit).
        cmd = (pre + f"git clone -q \"$GITHUB_WORKSPACE\" {CHECKOUT} && cd {CHECKOUT} && "
               f"git remote set-url origin {shlex.quote(o.repo_url)} && git log --oneline -1")
        r = run.sh(cmd, step.timeout)
        if r.rc != 0:
            return "fail", "the runner's checkout", r, cmd
        last = r.out.strip().splitlines()[-1] if r.out.strip() else ""
        run.data["commit"] = last if len(last) <= 72 else last[:72].rsplit(" ", 1)[0] + " ..."
        return "pass", "the runner's checkout of the commit under test", r, cmd
    if o.local:
        bundle, base, head = make_bundle(Path(o.local))
        if bundle:
            r = run.runner.put(bundle, f"~/{WORK}/work.bundle")
            if r.rc != 0:
                return "fail", "could not send the bundle", r, "ssh cat > ~/vmcheck/work.bundle"
            get = f"git fetch -q ~/{WORK}/work.bundle HEAD:refs/heads/vm-check && git checkout -q vm-check"
        else:
            get = f"git checkout -q {head}"
        cmd = (pre + f"git clone -q {shlex.quote(o.repo_url)} {CHECKOUT} && cd {CHECKOUT} && {get} && "
               "git log --oneline -1")
        note = f"local work, {head[:10]} on {base[:10]}"
    else:
        cmd = (pre + f"git clone -q --branch {shlex.quote(o.ref)} {shlex.quote(o.repo_url)} {CHECKOUT} && "
               f"cd {CHECKOUT} && git log --oneline -1")
        note = f"ref {o.ref}"
    r = run.sh(cmd, step.timeout)
    if r.rc != 0:
        return "fail", note, r, cmd
    last = r.out.strip().splitlines()[-1] if r.out.strip() else ""
    run.data["commit"] = last if len(last) <= 72 else last[:72].rsplit(" ", 1)[0] + " ..."
    return "pass", note, r, cmd


def make_bundle(worktree: Path) -> tuple[bytes, str, str]:
    """(a git bundle of the worktree's commits since origin/main, that base,
    HEAD). The target clones origin, which holds the base, and fetches the
    bundle on top. No bundle when HEAD is on origin/main already.
    Uncommitted changes are refused: the report names a commit."""
    def git(*a):
        return subprocess.run(["git", "-C", str(worktree), *a], capture_output=True, text=True,
                              check=True).stdout.strip()
    if git("status", "--porcelain"):
        raise SystemExit(f"{worktree} has uncommitted changes; commit them first so the report names a commit")
    head = git("rev-parse", "HEAD")
    base = git("merge-base", "HEAD", "origin/main")
    if base == head:
        return b"", base, head
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "work.bundle"
        subprocess.run(["git", "-C", str(worktree), "bundle", "create", str(out), f"{base}..HEAD"],
                       capture_output=True, check=True)
        return out.read_bytes(), base, head


def _simple(cmd_fn, ok_rcs=(0,)):
    def fn(run: Run, step: Step):
        cmd = cmd_fn(run)
        r = run.sh(cmd, step.timeout)
        res = "pass" if r.rc in ok_rcs and not r.timed_out else "fail"
        note = "timed out" if r.timed_out else f"exit {r.rc}"
        return res, note, r, cmd
    return fn


def step_install_check(run, step):
    return _simple(lambda run: f"cd ~/{CHECKOUT} && ./install.sh --check </dev/null")(run, step)


def step_codex_program(run, step):
    """The made-up Codex, laid out as Codex's own installer leaves the real
    one: a package folder, and a link to its program in ~/.local/bin."""
    folder = f"~/{WORK}/codex"
    look = ('export PATH="$HOME/.local/bin:$PATH"; for p in claude codex; do f="$(command -v $p)" || continue; '
            f'case "$(readlink "$f")" in */{WORK}/codex/bin/codex) ;; *) echo "found: $f";; esac; done')
    there = run.sh(look, 30)
    found = [ln[len("found: "):] for ln in there.out.splitlines() if ln.startswith("found: ")]
    if found:
        return "fail", "the machine has an AI program of its own: " + ", ".join(found), there, look
    r = run.runner.put(FAKE_CODEX.read_bytes(), f"{folder}/bin/codex", mode="755")
    if r.rc != 0:
        return "fail", "could not send the made-up Codex", r, f"ssh cat > {folder}/bin/codex"
    cmd = (f"mkdir -p {folder}/codex-resources ~/.local/bin && echo made up > {folder}/codex-resources/README && "
           f"ln -sfn {folder}/bin/codex ~/.local/bin/codex && ~/.local/bin/codex --version")
    r = run.sh(cmd, step.timeout)
    return ("pass" if r.rc == 0 else "fail"), r.out.strip()[-60:], r, cmd


def step_codex(run, step):
    """The two sign-ins of a person who uses Codex alone: their own, then
    ea-bot's, which the Codex step makes."""
    return _simple(lambda run: f"{ENV} && codex login --device-auth </dev/null && "
                               "bash deploy/enable-codex.sh </dev/null")(run, step)


def step_owner_steps(run, step):
    res, note, r, cmd = _simple(lambda run: f"{ENV} && python3 scripts/install/owner_steps.py list "
                                            f"--mode {run.opts.mode}")(run, step)
    if res == "pass" and not all(line in r.out for line in ("codex login", "bash deploy/enable-codex.sh")):
        return "fail", "the list does not name both Codex sign-ins", r, cmd
    return res, note, r, cmd


def step_codex_alone(run, step):
    cmd = (f"{ENV} && python3 preprocessor/model_routing.py set-up --json && "
           "python3 preprocessor/model_routing.py show | grep 'Hosted model' && "
           f"for p in ~/.local/bin/claude {run.family['bot_home']}/.local/bin/claude; do "
           "sudo -n test -e \"$p\" && echo \"found: $p\"; done; true")
    r = run.sh(cmd, step.timeout)
    found = [ln[len("found: "):] for ln in r.out.splitlines() if ln.startswith("found: ")]
    if found:
        return "fail", "a Claude was installed: " + ", ".join(found), r, cmd
    up = re.search(r"\[[^\]]*\]", r.out)
    hosted = re.search(r"Hosted model:\W*\w+", r.out)
    good = r.rc == 0 and up is not None and up[0] == '["codex"]' and hosted is not None and hosted[0].endswith(" Codex")
    return ("pass" if good else "fail"), f"set up: {up[0] if up else '?'}; {hosted[0] if hosted else 'no model'}", r, cmd


def step_install(run, step):
    if _codex_alone(run):
        res, note, r, cmd = _simple(lambda run: (
            f"cd ~/{CHECKOUT} && ./install.sh --no-launch </dev/null && "
            'echo "recorded: $(cat ~/.local/share/ea-system/models)"'))(run, step)
        if res == "pass" and "recorded: codex\n" not in r.out + "\n":
            return "fail", "install.sh did not take Codex, the only one here, as the answer", r, cmd
        return res, note + "; it found Codex and asked nothing", r, cmd
    res, note, r, cmd = _simple(lambda run: f"cd ~/{CHECKOUT} && ./install.sh --no-launch </dev/null")(run, step)
    if res == "pass":
        note += "; setup itself starts with `claude \"/setup\"`, which needs a Claude sign-in"
    return res, note, r, cmd


def step_setup_mode(run, step):
    return _simple(lambda run: f"{ENV} && ./scripts/install/setup.sh --profile {run.opts.mode} "
                               "--acknowledged </dev/null")(run, step)


SETUP_PHASES = ["identity", "scheduling", "inbox", "autonomy", "groups", "deadlines", "style", "chat",
                "auth", "sorting", "drive", "reimbursement", "vip", "state"]


def step_setup_questions(run, step):
    data = check_answers(Path(run.opts.answers))
    r = run.runner.put(json.dumps(data, indent=1).encode(), f"~/{WORK}/answers.json")
    if r.rc != 0:
        return "fail", "could not send the answers file", r, "ssh cat > ~/vmcheck/answers.json"
    phases = [p for p in SETUP_PHASES if p != "chat" or _has_chat(run.opts.mode)]
    cmd = (f"{ENV} && set -e && for p in {' '.join(phases)}; do echo \"=== phase $p\"; "
           f"python3 scripts/install/user_init.py --answers ~/{WORK}/answers.json --phase $p </dev/null; done")
    r = run.sh(cmd, step.timeout)
    m = re.findall(r"=== phase (\S+)", r.out)
    if r.rc != 0:
        return "fail", f"stopped in phase {m[-1] if m else '?'}", r, cmd
    return "pass", f"{len(m)} phases from the made-up answers", r, cmd


def _doctor(expect: str):
    def fn(run: Run, step: Step):
        misses = expect.replace(CLAUDE_MISS, "") if _codex_alone(run) else expect
        cmd = (f"{ENV} && python3 scripts/ea-doctor.py --profile {run.opts.mode} "
               f"--expect-missing {shlex.quote(misses)}")
        r = run.sh(cmd, step.timeout)
        fails = re.findall(r"\[ FAIL \] ([^(\n]+?)\s{2}", r.out)
        summary = re.findall(r"(\d+ ok, \d+ warn, \d+ FAIL)", r.out)
        note = (summary[-1] if summary else f"exit {r.rc}") + (f"; FAIL: {', '.join(fails)}" if fails else "")
        return ("pass" if r.rc == 0 else "fail"), note, r, cmd
    return fn


def step_root_plan(run, step):
    cmd = f"cd ~/{CHECKOUT} && sudo -n bash deploy/apply-host.sh --plan </dev/null"
    r = run.sh(cmd, step.timeout)
    todo = re.findall(r"to do\s+([^:\n]+):", r.out)
    note = f"exit {r.rc}; to do: {', '.join(t.strip() for t in todo) or 'nothing'}"
    if "the audit did not run" in r.out:
        note += "; the audit did not run"
    return ("pass" if r.rc == 0 else "fail"), note, r, cmd


def _root_cmd():
    return (f"cd ~/{CHECKOUT} && /usr/bin/env expect ~/{WORK}/root-step.exp "
            f"\"sudo -n bash $HOME/{CHECKOUT}/deploy/apply-host.sh\"")


def _snapshot_cmd(run: Run) -> str:
    fam = run.family
    files = " ".join(fam["owned_files"] + [f"$HOME/.ea-private/{n}" for n in ("chat.json", "profile.json", "bot.env")]
                     + [f"{fam['bot_home']}/ea-system/CLAUDE.local.md", f"{fam['bot_home']}/.ea/config/ea-config.json"])
    pids = "; ".join(fam["service_pid"].format(name=n) for n in fam["services"].values())
    return (f"for f in {files}; do sudo -n test -e \"$f\" && sudo -n {fam['stat']} \"$f\"; done; "
            f"readlink /opt/ea-system; {fam['account']}; echo; {pids}; "
            "crontab -l 2>/dev/null | grep -v '^#' | grep -c . ; true")


def _root_units(out: str) -> tuple[set, set]:
    """(the units the run had to do, the units that failed)."""
    out = _clean(out)
    todo = set()
    m = re.search(r"steps to run = ([^\r\n]*)", out)
    if m:
        todo = {u.strip() for u in m.group(1).split(",") if u.strip()}
    failed = set()
    for m in re.finditer(r"failed:([^\r\n]*)", out):
        failed |= set(m.group(1).split())
    return todo, failed


def _root_ran(out: str) -> list:
    """The titles of the units the run did for real: each `Step i of n: <title>`
    that a later `<title>: done` line closes."""
    out = _clean(out)
    titles = re.findall(r"^Step \d+ of \d+: (.+?)\s*$", out, re.M)
    return [t for t in titles if re.search(rf"^\s*{re.escape(t)}: done\s*$", out, re.M)]


def _tool_python(out: str) -> str:
    """What install-services.sh said about the Python of the tool calls (a Mac)."""
    m = re.search(r"\[services\] (the assistant's tool calls run \S+|found no Python)", _clean(out))
    return f"; {m[1]}" if m else ""


def _root(again: bool):
    def fn(run: Run, step: Step):
        r = run.runner.put(ROOT_DRIVER.encode(), f"~/{WORK}/root-step.exp", mode="700")
        if r.rc != 0:
            return "fail", "could not send the root-step driver", r, "ssh cat > ~/vmcheck/root-step.exp"
        before = run.sh(_snapshot_cmd(run), 120).out if again else ""
        cmd = _root_cmd()
        r = run.sh(cmd, step.timeout)
        todo, failed = _root_units(r.out)
        if "the audit did not run" in r.out:
            return "fail", "the boundary audit did not run", r, cmd
        if again:
            after = run.sh(_snapshot_cmd(run), 120).out
            if before != after:
                changed = [ln for ln in after.splitlines() if ln not in before.splitlines()]
                return ("fail", "the second run changed: " + "; ".join(changed[:4])
                        + "; it ran: " + (", ".join(sorted(todo)) or "nothing"), r, cmd)
            extra = todo - set(_person_units(run))
            if extra:
                return "fail", "the second run ran again: " + ", ".join(sorted(extra)), r, cmd
        ran = _root_ran(r.out)
        ran_note = "; ran for real: " + (", ".join(ran) or "nothing") + _tool_python(r.out)
        if r.rc == 0 and not failed:
            return "pass", "every root step done" + ("; nothing changed" if again else ran_note), r, cmd
        if failed and failed <= set(_person_units(run)):
            return "person", (f"stops only at {', '.join(sorted(failed))}"
                              + ("; nothing else ran or changed" if again else ran_note)), r, cmd
        run.data["root_tail"] = failed_sections(r.out)
        return "fail", f"exit {r.rc}; failed: {', '.join(sorted(failed)) or '?'}", r, cmd
    return fn


def step_services(run, step):
    fam = run.family
    roles = ["mediator"] + (["bot"] if _has_chat(run.opts.mode) else [])
    checks = [fam["service_state"].format(name=fam["services"][role]) for role in roles]
    cmd = " && ".join(checks)
    r = run.sh(cmd, step.timeout)
    names = ", ".join(fam["services"][role] for role in roles)
    return ("pass" if r.rc == 0 else "fail"), (f"running: {names}" if r.rc == 0 else f"not all running: {names}"), r, cmd


def step_webchat(run, step):
    cmd = ("for i in 1 2 3 4 5 6 7 8 9 10; do c=$(curl -s -o /dev/null -w '%{http_code}' "
           "http://127.0.0.1:8470/chat/); [ \"$c\" = 200 ] && { echo \"HTTP $c\"; exit 0; }; sleep 3; done; "
           "echo \"HTTP $c\"; exit 1")
    r = run.sh(cmd, step.timeout)
    return ("pass" if r.rc == 0 else "fail"), r.out.strip().splitlines()[-1] if r.out.strip() else "", r, cmd


# Where a briefing on an install with no accounts stops, by what it prints.
BRIEFING_STOPS = [
    (re.compile(r"no refresh token available|No Outlook sign-in yet|No Graph sign-in|msal_token_cache"), OUTLOOK_SIGN_IN),
    (re.compile(r"Not logged in|not logged in", re.I), PERSON_UNITS["bot-login"]),
]


def step_briefing(run, step):
    cmd = f"{ENV} && ./run-agent.sh morning-briefing --now </dev/null"
    r = run.sh(cmd, step.timeout)
    if r.rc == 0 and not r.timed_out:
        return "pass", "the briefing completed", r, cmd
    for pat, who in BRIEFING_STOPS:
        if pat.search(r.out) and not (_codex_alone(run) and who == PERSON_UNITS["bot-login"]):
            return "person", "stops at " + who.split(":")[0], r, cmd
    return "fail", f"exit {r.rc}: stopped before any account was needed", r, cmd


# The wall as CI runs it (.github/workflows/ci.yml, the wall job): its test
# tools, then HOME and EA_DIR pointed at empty folders so no test reads the
# install this run made. pip takes --break-system-packages only where the
# interpreter refuses without it (Homebrew's Python).
WALL_TOOLS = "-r requirements-slack.txt pytest pyyaml"


def step_wall(run, step):
    def cmd(run):
        return (f"{ENV} && (python3 -m pip install -q {WALL_TOOLS} 2>/dev/null || "
                f"python3 -m pip install -q --break-system-packages {WALL_TOOLS}) && "
                f"rm -rf ~/{WORK}/wallhome && mkdir -p ~/{WORK}/wallhome/ea && "
                f"HOME=~/{WORK}/wallhome EA_DIR=~/{WORK}/wallhome/ea python3 tests/run_wall.py </dev/null")
    res, note, r, c = _simple(cmd)(run, step)
    m = re.findall(r"wall: (\d+/\d+ files clean in \d+ s)", r.out)
    if m:
        note = m[-1]
    if res == "fail":
        bad = re.findall(r"^\s*\S+ (test_\S+\.py)\s+(?:exit|TIMEOUT|\d+ test)", _clean(r.out), re.M)
        if bad:
            note += "; failed: " + ", ".join(dict.fromkeys(bad))
            # The report's tail: each failed file's line and the lines under
            # it, not the passing files that came last.
            keep, lines = [], _clean(r.out).splitlines()
            for i, ln in enumerate(lines):
                if "\u274c" in ln:
                    keep.append(ln)
                    keep += [x for x in lines[i + 1:i + 12] if x.startswith("      ")]
            r = Result(r.rc, "\n".join(keep), r.seconds, r.timed_out)
    return res, note, r, c


RUNNERS = {
    "facts": step_facts, "safety": step_safety, "prereqs": step_prereqs, "fetch": step_fetch,
    "codex-program": step_codex_program, "codex": step_codex, "codex-alone": step_codex_alone,
    "owner-steps": step_owner_steps,
    "install-check": step_install_check, "install": step_install, "setup-mode": step_setup_mode,
    "setup-questions": step_setup_questions, "doctor-setup": _doctor(EXPECTED_MISSING_BEFORE_ROOT),
    "root-plan": step_root_plan, "root": _root(False), "root-again": _root(True),
    "doctor": _doctor(EXPECTED_MISSING), "first-run-services": step_services,
    "first-run-webchat": step_webchat, "first-run-briefing": step_briefing, "wall": step_wall,
}


def run_steps(runner, opts) -> Run:
    run = Run(runner, opts)
    for step in STEPS:
        row = Row(step.id, step.title, "", step.timeout)
        run.rows.append(row)
        why_skip = ""
        if step.optional and not getattr(opts, step.id, False):
            why_skip = f"not asked (--{step.id})"
        elif step.chat_only and not _has_chat(opts.mode):
            why_skip = f"the {opts.mode} mode has no chat"
        elif step.codex_only and not _codex_alone(run):
            why_skip = "only with --models codex"
        elif opts.only and step.id not in opts.only and step.id not in ("facts", "safety"):
            why_skip = "not in --only"
        else:
            missing = [n for n in step.needs if not run.done(n) and not (opts.only and n not in opts.only
                                                                          and n not in ("facts", "safety"))]
            if missing:
                why_skip = "needs " + ", ".join(missing)
        if why_skip:
            row.note = why_skip
            continue
        t0 = time.monotonic()
        try:
            result, note, r, cmd = RUNNERS[step.id](run, step)
        except SystemExit as e:
            result, note, r, cmd = "fail", str(e), Result(1, ""), ""
        row.seconds = round(time.monotonic() - t0, 1)
        row.result, row.note, row.command = result, note, cmd
        if result == "person" and not step.person:
            row.result, row.note = "fail", note + " (a stop this step does not declare)"
        if r is not None and r.timed_out:
            row.result, row.note = "fail", f"timed out after {step.timeout} s"
        # The wall names what its tests are about, and fetch prints the title of a commit.
        said = OFFERS_CLAUDE.sub("", _clean(r.out)) if r is not None else ""
        asked = _codex_alone(run) and step.id not in ("wall", "fetch") and ASKS_FOR_CLAUDE.search(said)
        if asked:
            said = next(ln for ln in said.splitlines() if asked[0] in ln).strip()
            row.result, row.note = "fail", f"with Codex alone, it asks for Claude: {said[:160]}"
        if row.result in ("fail", "person"):
            row.tail = _tail(r.out if r is not None else "")
            early = _head(run.data.pop("root_tail", "")) if row.id in ("root", "root-again") else ""
            if early:
                row.tail = early + "\n--- the end of the run ---\n" + row.tail
        print(f"  {row.result:6} {row.id:20} {row.seconds:7.1f}s  {row.note}", flush=True)
    return run


def run_reset(runner, opts) -> Run:
    run = Run(runner, opts)
    r = runner.run(FACTS, 60)
    run.facts = parse_facts(r.out)
    run.target = pick_target(run.facts, opts.target)
    if not run.target:
        raise SystemExit("no target matches this machine; pass --target")
    why = refuse_same_machine(run.facts, _local_machine_id(), socket.gethostname())
    if why:
        raise SystemExit(f"refused: {why}")
    for i, cmd in enumerate(run.family["reset"] + [f"rm -rf ~/{WORK}"], 1):
        row = Row(f"reset-{i}", "remove what the run installed", cmd, 300)
        t0 = time.monotonic()
        res = runner.run(cmd, 300)
        row.seconds = round(time.monotonic() - t0, 1)
        row.result = "pass" if res.rc == 0 else "fail"
        row.note = f"exit {res.rc}"
        if res.rc:
            row.tail = _tail(res.out)
        run.rows.append(row)
    left = runner.run(PRESENCE, 60)
    found = [ln[7:] for ln in left.out.splitlines() if ln.startswith("found: ")]
    run.rows.append(Row("reset-check", "nothing of Tacitus is left", PRESENCE.strip(), 60,
                        "pass" if not found else "fail", 0, "; ".join(found) or "clean"))
    return run


# ── Reports ─────────────────────────────────────────────────────────


def verdict(run: Run) -> tuple[int, str]:
    counts = {k: sum(1 for r in run.rows if r.result == k) for k in RESULTS}
    bad = [r.id for r in run.rows if r.result == "fail"]
    line = (f"{'PASS' if not bad else 'FAIL'}: {counts['pass']} passed, {counts['person']} stop at a person, "
            f"{counts['fail']} failed, {counts['skip']} skipped"
            + (f" (failed: {', '.join(bad)})" if bad else ""))
    return (0 if not bad else 1), line


def report_json(run: Run, started: str) -> dict:
    code, line = verdict(run)
    return {
        "tool": "vm_install_check", "version": 1, "started": started,
        "target": run.target, "mode": run.opts.mode, "models": run.opts.models, "ref": run.opts.ref if not run.opts.local else "local",
        "commit": run.data.get("commit", ""),
        "facts": {k: v for k, v in run.facts.items() if k not in ("machine_id", "hostname")},
        "steps": [vars(r) for r in run.rows], "verdict": line, "exit": code,
    }


def report_markdown(rep: dict) -> str:
    f = rep["facts"]
    mem = int(f.get("memory_bytes") or 0) / 2 ** 30
    free = int(f.get("free_kb") or 0) / 2 ** 20
    alone = ", Codex alone" if rep["models"] == "codex" else ""
    out = [f"# Install check: {rep['target'] or 'unknown target'}, {rep['mode']} mode{alone}", "",
           f"- Machine: {f.get('name', '?')} {f.get('version', '')} {f.get('build', '')}, {f.get('arch', '')}, "
           f"{f.get('cpu', '')}".rstrip(", "),
           f"- Memory {mem:.0f} GB, free disk at the start {free:.1f} GB",
           f"- System Python: {f.get('system_python', '?')}; {f.get('git', '')}; bash {f.get('bash', '')}",
           f"- Code: {rep['ref']} {rep['commit']}".rstrip(),
           f"- Started {rep['started']}", "",
           f"**{rep['verdict']}**", "",
           "| Step | Result | Time | What it checks | Note |", "|---|---|---|---|---|"]
    for s in rep["steps"]:
        note = s["note"].replace("|", "\\|").replace("\n", " ")
        out.append(f"| `{s['id']}` | {s['result']} | {s['seconds']:.0f} s | {s['title']} | {note} |")
    tails = [s for s in rep["steps"] if s["tail"]]
    if tails:
        out += ["", "## Where a step stopped", ""]
        for s in tails:
            out += [f"### `{s['id']}` ({s['result']})", "", "Command:", "", "```", s["command"], "```", "",
                    "Last lines:", "", "```", s["tail"], "```", ""]
    return "\n".join(out) + "\n"


def write_reports(rep: dict, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = rep["started"].replace(":", "").replace("-", "")[:15]
    alone = "-codex" if rep["models"] == "codex" else ""
    base = out_dir / f"{stamp}-{rep['target'] or 'unknown'}-{rep['mode']}{alone}"
    jp, mp = Path(f"{base}.json"), Path(f"{base}.md")  # a version has a dot, so no with_suffix
    jp.write_text(json.dumps(rep, indent=1) + "\n")
    mp.write_text(report_markdown(rep))
    return jp, mp


def list_steps(target: str) -> str:
    fam = TARGETS[target]["family"] if target else "any"
    lines = [f"Steps ({target or 'every target'}, family {fam}):"]
    for s in STEPS:
        flags = []
        if s.person:
            flags.append("may stop at a person: " + s.person)
        if s.optional:
            flags.append(f"only with --{s.id}")
        if s.chat_only:
            flags.append("chat modes only")
        if s.codex_only:
            flags.append("only with --models codex")
        lines.append(f"  {s.id:20} {s.timeout:5} s  {s.title}" + (f"  [{'; '.join(flags)}]" if flags else ""))
    if target:
        lines.append("Prerequisites:")
        for name, _check, install, hint in TARGETS[target]["prereqs"]:
            lines.append(f"  {name}: " + (f"the harness runs: {install}" if install else f"a person: {hint}"))
    return "\n".join(lines)


def main(argv=None, runner_factory=SshRunner) -> int:
    ap = argparse.ArgumentParser(description="The clean install and setup, step by step, on a test machine")
    ap.add_argument("--host", help="user@address of the test machine (key sign-in; no password is ever asked)")
    ap.add_argument("--ref", default="main", help="the branch or tag to clone (default main)")
    ap.add_argument("--local", help="a worktree whose committed work is sent as a git bundle in place of --ref")
    ap.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    ap.add_argument("--mode", default="assistant", choices=["reviewer", "assistant", "collaborator"])
    ap.add_argument("--models", default="claude", choices=["claude", "codex"],
                    help="the AI the person has: claude (default), or codex alone, with a made-up Codex")
    ap.add_argument("--answers", default=str(DEFAULT_ANSWERS), help="made-up answers (example domains only)")
    ap.add_argument("--target", default="", help=f"one of {', '.join(TARGETS)}; default: from the facts")
    ap.add_argument("--wall", action="store_true", help="also run the test wall on the target")
    ap.add_argument("--only", default="", help="comma-separated step ids (facts and safety always run)")
    ap.add_argument("--disposable", action="store_true",
                    help="the target may be changed and wiped even if it holds a Tacitus install")
    ap.add_argument("--reset", action="store_true", help="remove what a run installed, then stop")
    ap.add_argument("--out", default="vm-reports", help="where the reports go, on this machine")
    ap.add_argument("--list-steps", action="store_true")
    ap.add_argument("--ci", action="store_true",
                    help="run on this machine, which must be a GitHub-hosted runner (the CI lane)")
    opts = ap.parse_args(argv)
    opts.only = [s for s in opts.only.split(",") if s]
    unknown = [s for s in opts.only if s not in STEP_IDS]
    if unknown:
        ap.error(f"unknown step ids: {', '.join(unknown)}")
    if opts.list_steps:
        print(list_steps(opts.target))
        return 0
    if opts.ci:
        why = ci_refusal()
        if why:
            print(f"vm_install_check: refused: {why}", file=sys.stderr)
            return 2
        if opts.host or opts.local or opts.reset:
            ap.error("--ci takes no --host, --local or --reset")
        opts.disposable = True
        opts.host = "this runner"
        runner_factory = LocalRunner if runner_factory is SshRunner else runner_factory
    elif not opts.host:
        ap.error("--host is required")
    why = "" if opts.ci else refuse_local(opts.host)
    if why:
        print(f"vm_install_check: refused: {why}. It runs only against another machine.", file=sys.stderr)
        return 2
    if opts.reset and not opts.disposable:
        print("vm_install_check: --reset removes the install and its data; pass --disposable with it.",
              file=sys.stderr)
        return 2
    runner = runner_factory(opts.host)
    started = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if opts.reset:
        run = run_reset(runner, opts)
    else:
        print(f"vm_install_check: {'this runner' if opts.ci else opts.host.rsplit('@', 1)[-1]}, "
              f"mode {opts.mode}", flush=True)
        run = run_steps(runner, opts)
    rep = report_json(run, started)
    jp, mp = write_reports(rep, Path(opts.out))
    print(rep["verdict"])
    print(f"reports: {jp} and {mp}")
    return rep["exit"]


if __name__ == "__main__":
    sys.exit(main())
