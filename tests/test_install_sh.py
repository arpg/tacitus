"""install.sh, the one-command front door.

Each test runs the real script: the prerequisite table on this host and
on a bare PATH, and the whole pre-launch path from a temporary copy of
the checkout with a stub claude and a stub python3 on PATH, so nothing
is installed and no session starts. Nothing here touches ~/.ea, sudo's
configuration or the network.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
SCRIPT = INSTALL.read_text()
BASH = "/bin/bash"
PREREQS = ["git", "curl", "python3", "pip", "sudo", "Claude Code"]
# How install.sh says to get Codex on this system.
GET_CODEX = "brew install --cask codex" if sys.platform == "darwin" else "npm install -g @openai/codex"


# A sudo that answers yes, first on PATH for the runs that use this host's
# tools: the sudo-rights check depends on the account, and a host whose
# test user has sudo only to ea-bot (the Docker image) would read as
# missing. The rights logic has its own test below.
_SUDO_OK = None


def _sudo_ok_dir() -> str:
    global _SUDO_OK
    if _SUDO_OK is None:
        import tempfile
        d = Path(tempfile.mkdtemp(prefix="install-sh-sudo-"))
        _stub(d, "sudo", "exit 0\n")
        _SUDO_OK = str(d)
    return _SUDO_OK


_HOME = None


def _home() -> str:
    """A home of the tests' own: install.sh records its pick under HOME and
    looks for ~/.local/bin/claude there."""
    global _HOME
    if _HOME is None:
        import tempfile
        _HOME = tempfile.mkdtemp(prefix="install-sh-home-")
    return _HOME


def _run(args, cwd=None, path=None, env=None):
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if path is None:
        full["PATH"] = _sudo_ok_dir() + ":" + full.get("PATH", "/usr/bin:/bin")
    full["HOME"] = _home()
    for name in ("EA_SRC", "EA_REPO", "EA_PYTHON", "EA_BRAND_FILE", "NO_COLOR", "EA_HARNESS",
                 "EA_HARNESS_FILE", "EA_MODELS_FILE", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        full.pop(name, None)
    if path is not None:
        full["PATH"] = path
    if env:
        full.update(env)
    return subprocess.run([BASH, "install.sh", *args], cwd=str(cwd or REPO), env=full,
                          capture_output=True, text=True, timeout=120)


def _stub(dir_: Path, name: str, body: str) -> None:
    p = dir_ / name
    p.write_text("#!/bin/bash\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def copy_with_stubs(tmp_path):
    """A temporary copy of the checkout's shape (install.sh, scripts/install/setup.sh,
    preprocessor/, requirements.txt), a stub claude that logs every call,
    a stub python3 that is new enough and already has every package."""
    copy = tmp_path / "ea-system"
    (copy / "preprocessor").mkdir(parents=True)
    (copy / "scripts" / "install").mkdir(parents=True)
    for name in ("install.sh", "scripts/install/setup.sh", "requirements.txt"):
        (copy / name).write_bytes((REPO / name).read_bytes())
    (copy / "install.sh").chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "claude.log"
    _stub(stubs, "claude",
          f'echo "$@" >> {log}\n[ "$1" = --version ] && echo "9.9.9 (Claude Code)"\nexit 0\n')
    _stub(stubs, "python3", '[ "$1" = --version ] && echo "Python 3.12.0"\nexit 0\n')
    _stub(stubs, "sudo", "exit 0\n")
    return copy, host_tools.stub_path(stubs, base="/usr/bin:/bin"), log


def test_bash_syntax():
    r = subprocess.run([BASH, "-n", str(INSTALL)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert INSTALL.stat().st_mode & stat.S_IXUSR, "install.sh is executable"


def test_check_on_this_host_names_every_prerequisite_and_passes():
    r = _run(["--check"])
    assert r.returncode == 0, r.stdout + r.stderr
    for name in PREREQS:
        assert name in r.stdout, name
    assert "MISSING" not in r.stdout
    assert re.search(r"python3\s+3\.\d+", r.stdout), "names the python version it found"


def test_check_on_a_bare_path_reports_git_and_python_missing(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = _run(["--check"], path=str(empty))
    assert r.returncode == 1, r.stdout + r.stderr
    assert re.search(r"MISSING\s+git\s", r.stdout)
    # python3 is also looked for at fixed paths (Homebrew, python3.1x), so a
    # bare PATH may still find one; git and curl are PATH-only.
    assert re.search(r"\bpython3\b", r.stdout)
    assert "Then start this again:\n" in r.stdout
    # the one install command sits on the line under the row
    assert re.search(r"MISSING\s+git\s+downloads the code\. To install it, type:\n\s+"
                     r"\S*.*(apt-get|dnf|pacman|package manager|brew|xcode-select)", r.stdout)


def test_check_changes_nothing_and_does_not_call_claude(copy_with_stubs):
    copy, path, log = copy_with_stubs
    before = sorted(p.relative_to(copy) for p in copy.rglob("*"))
    r = _run(["--check"], cwd=copy, path=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert sorted(p.relative_to(copy) for p in copy.rglob("*")) == before
    calls = log.read_text() if log.exists() else ""
    assert calls.strip() in ("", "--version"), calls


def test_no_launch_prints_the_hand_off_and_never_starts_claude(copy_with_stubs):
    copy, path, log = copy_with_stubs
    r = _run(["--no-launch"], cwd=copy, path=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"Checkout: already here at {copy} (this folder)" in r.stdout
    assert "Claude Code: already installed" in r.stdout
    assert "Python packages: already installed" in r.stdout
    assert "Setup opens a page with its questions" in r.stdout, "says what happens next"
    assert f"cd {copy}" in r.stdout
    assert 'claude "/setup"' in r.stdout
    calls = log.read_text() if log.exists() else ""
    assert "/setup" not in calls, calls
    assert "Starting Claude Code" not in r.stdout


def test_a_second_run_says_what_is_done_and_moves_on(copy_with_stubs):
    copy, path, log = copy_with_stubs
    first = _run(["--no-launch"], cwd=copy, path=path)
    second = _run(["--no-launch"], cwd=copy, path=path)
    assert first.returncode == 0 and second.returncode == 0
    assert second.stdout == first.stdout
    assert second.stdout.count("already") >= 2


def test_piped_run_finds_the_checkout_at_ea_src(copy_with_stubs, tmp_path):
    """`curl ... | bash` has no BASH_SOURCE and runs from any directory."""
    copy, path, log = copy_with_stubs
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"PATH": path, "EA_SRC": str(copy), "HOME": _home()})
    r = subprocess.run([BASH, "-s", "--", "--no-launch"], input=SCRIPT, cwd=str(elsewhere),
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"Checkout: already here at {copy} (downloaded before)" in r.stdout
    assert 'claude "/setup"' in r.stdout
    assert "/setup" not in (log.read_text() if log.exists() else "")


def test_piped_run_refuses_a_path_that_is_not_a_checkout(copy_with_stubs, tmp_path):
    copy, path, log = copy_with_stubs
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "notes.txt").write_text("mine\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"PATH": path, "EA_SRC": str(taken), "HOME": _home()})
    r = subprocess.run([BASH, "-s", "--", "--no-launch"], input=SCRIPT, cwd=str(tmp_path),
                       env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 1
    assert "is not a checkout of the code" in r.stderr and "EA_SRC" in r.stderr
    assert (taken / "notes.txt").read_text() == "mine\n"


def test_unknown_option_is_refused():
    r = _run(["--bogus"])
    assert r.returncode == 2
    assert "usage" in r.stderr


def test_profile_hands_the_mode_to_the_setup_skill(copy_with_stubs):
    """--profile names the mode the setup skill starts with; an old name
    maps to its mode with a note, and anything else is refused."""
    copy, path, log = copy_with_stubs
    r = _run(["--no-launch", "--profile", "collaborator"], cwd=copy, path=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'claude "/setup --profile collaborator"' in r.stdout
    r = _run(["--profile=email", "--no-launch"], cwd=copy, path=path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "is an old name: it is reviewer now" in r.stdout
    assert 'claude "/setup --profile reviewer"' in r.stdout
    for bad in (["--profile", "everything"], ["--profile"]):
        r = _run(bad, cwd=copy, path=path)
        assert r.returncode == 2 and "usage" in r.stderr, bad
    assert "/setup" not in (log.read_text() if log.exists() else "")


def test_no_bash_4_only_constructs():
    """macOS ships bash 3.2."""
    bad = re.findall(r"mapfile|readarray|declare -A|\$\{[a-zA-Z_]+,,\}|\$\{[a-zA-Z_]+\^\^?\}|\|&|;;&", SCRIPT)
    assert not bad, bad
    assert "set -eu" in SCRIPT, "the script runs under set -e and set -u"


def test_script_has_no_em_dash():
    assert chr(0x2014) not in SCRIPT


def test_readme_names_the_one_command():
    readme = (REPO / "README.md").read_text()
    assert "./install.sh" in readme
    assert "install.sh | bash" in readme
    assert "--check" in readme


def test_an_interpreter_newer_than_the_wheels_is_passed_over(tmp_path):
    """python3 on PATH is 3.15, which ortools publishes no wheel for: the
    bootstrap takes the python3.12 beside it, and names 3.15 as too new
    when nothing in range exists."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for tool in ("git", "curl", "id", "dirname", "uname", "sed", "mktemp", "ln", "mkdir"):
        real = host_tools.host_tool(tool)
        if real:
            os.symlink(real, bin_ / tool)
    _stub(bin_, "sudo", "exit 0\n")   # the host's sudo is never run: a stub that says yes
    _stub(bin_, "python3", 'case "$1" in --version) echo "Python 3.15.0";; *) exit 0;; esac')
    _stub(bin_, "python3.12", 'case "$1" in --version) echo "Python 3.12.9";; *) exit 0;; esac')
    r = _run(["--check"], path=str(bin_))
    # The search tries Homebrew's python@3.1x before PATH's versioned names,
    # so on a host that has one it is found first.
    brew = [f"{p}/opt/python@{v}/libexec/bin/python3" for p in ("/opt/homebrew", "/usr/local")
            for v in ("3.13", "3.12")]
    if any(os.path.exists(f) for f in brew):
        assert any(re.search(rf"ok\s+python3\s+\S+ \({re.escape(f)}\)", r.stdout)
                   for f in brew), r.stdout
        return
    assert re.search(r"ok\s+python3\s+3\.12\.9 \(.*python3\.12\)", r.stdout), r.stdout
    os.remove(bin_ / "python3.12")
    fixed = [f for f in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3") if os.path.exists(f)]
    if fixed:  # the search also tries these fixed paths, which this host has
        return
    r = _run(["--check"], path=str(bin_))
    assert r.returncode == 1
    assert re.search(r"MISSING\s+python3\s+runs setup; it must be 3\.10 to 3\.14, and .*3\.15\.0.* newer "
                     r"than the requirements support", r.stdout), r.stdout


def test_sudo_without_rights_is_missing(tmp_path):
    """A sudo binary that asks for a password, on an account outside the
    admin groups, is no sudo at all for the service-account step."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for tool in ("git", "curl", "python3", "dirname", "uname", "sed", "mktemp", "ln", "mkdir"):
        real = subprocess.run(["sh", "-c", f"command -v {tool}"], capture_output=True, text=True).stdout.strip()
        if real:
            os.symlink(real, bin_ / tool)
    _stub(bin_, "sudo", "exit 1\n")
    _stub(bin_, "id", '[ "$1" = -nG ] && echo "alice users"\nexit 0\n')
    r = _run(["--check"], path=str(bin_))
    assert re.search(r"MISSING\s+sudo\s+your account cannot use sudo", r.stdout), r.stdout
    assert "add you to the sudo (or wheel) group" in r.stdout
    _stub(bin_, "id", '[ "$1" = -nG ] && echo "alice sudo"\nexit 0\n')
    r = _run(["--check"], path=str(bin_))
    assert re.search(r"ok\s+sudo\s+asks for your password later", r.stdout), r.stdout


# -- the banner, the name and the plain words -------------------------------

def _banner(out: str) -> list[str]:
    """The banner's lines: from the first rule to the second."""
    lines = out.splitlines()
    rules = [i for i, ln in enumerate(lines) if ln.strip() and set(ln.strip()) == {"="}]
    assert len(rules) >= 2, out
    return lines[rules[0]:rules[1] + 1]


def test_the_banner_prints_once_and_fits_sixty_columns(copy_with_stubs):
    copy, path, _log = copy_with_stubs
    for args in (["--check"], ["--no-launch"]):
        r = _run(args, cwd=copy, path=path)
        assert r.returncode == 0, r.stdout + r.stderr
        assert r.stdout.count("T A C I T V S") == 1, args
        assert r.stdout.count("sine ira et studio") == 1, args
        banner = _banner(r.stdout)
        assert [ln.strip() for ln in banner[1:-1]] == ["T A C I T V S", "sine ira et studio"]
        for line in banner:
            assert len(line) <= 60 and line.isascii(), line
        assert r.stdout.index("T A C I T V S") < r.stdout.index("What this computer already has")
        assert "Setting up Tacitus on this computer." in r.stdout
        assert "Powered by" not in r.stdout, "Tacitus itself names no engine"
    r = _run(["--help"], cwd=copy, path=path)
    assert "T A C I T V S" not in r.stdout, "usage prints no banner"


def test_no_escape_codes_off_a_terminal_or_with_no_color(tmp_path):
    """Color only on a terminal, and never with NO_COLOR."""
    import pty
    r = _run(["--check"])
    assert "\x1b" not in r.stdout + r.stderr

    def on_a_terminal(extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.pop("NO_COLOR", None)
        env.update({"PATH": _sudo_ok_dir() + ":" + env.get("PATH", "/usr/bin:/bin"),
                    "TERM": "xterm", **extra})
        master, slave = pty.openpty()
        p = subprocess.Popen([BASH, "install.sh", "--check"], cwd=str(REPO), env=env,
                             stdin=subprocess.DEVNULL, stdout=slave, stderr=slave)
        os.close(slave)
        out = b""
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        os.close(master)
        assert p.wait(timeout=120) == 0, out
        return out.decode()

    assert "\x1b[" in on_a_terminal({}), "a terminal gets color"
    plain = on_a_terminal({"NO_COLOR": "1"})
    assert "\x1b" not in plain and "T A C I T V S" in plain


def test_the_brand_file_names_the_product_and_a_bad_value_falls_back(tmp_path):
    brand = tmp_path / "brand.json"
    brand.write_text(json.dumps({"product": "Acme Desk"}))
    r = _run(["--check"], env={"EA_BRAND_FILE": str(brand)})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Setting up Acme Desk on this computer." in r.stdout
    assert re.search(r"^Powered by Tacitus( v\S+)?\.$", r.stdout, re.M), r.stdout
    assert r.stdout.count("T A C I T V S") == 1, "the inscription stays"
    for bad in ('{"product": "9 Lives"}', '{"product": "' + "A" * 25 + '"}',
                '{"product": "Acme; rm -rf"}', '{"product": "Acme\\u001b[31m"}',
                '{"product": ""}', '{"product": 7}', '["Acme"]', "not json", '{"name": "Acme"}'):
        brand.write_text(bad)
        r = _run(["--check"], env={"EA_BRAND_FILE": str(brand)})
        assert r.returncode == 0, (bad, r.stdout + r.stderr)
        assert "Setting up Tacitus on this computer." in r.stdout, bad
        assert "Powered by" not in r.stdout, bad
    r = _run(["--check"], env={"EA_BRAND_FILE": str(tmp_path / "missing.json")})
    assert "Setting up Tacitus on this computer." in r.stdout
    for good in ("A", "O'Brien Desk", "Desk-2.0", "A" * 24, "Ácme"):
        brand.write_text(json.dumps({"product": good}))
        r = _run(["--check"], env={"EA_BRAND_FILE": str(brand)})
        assert f"Setting up {good} on this computer." in r.stdout, good


def test_the_checkout_brand_file_is_read_when_no_file_is_named(tmp_path):
    """config/brand.json in the checkout names the product; the python3 is
    the one the check found (the host's)."""
    copy = tmp_path / "ea-system"
    (copy / "preprocessor").mkdir(parents=True)
    (copy / "scripts" / "install").mkdir(parents=True)
    (copy / "config").mkdir()
    for name in ("install.sh", "scripts/install/setup.sh", "requirements.txt",
                 "scripts/install/product_name.py", "preprocessor/brand.py",
                 "preprocessor/owner_trust.py"):
        (copy / name).write_bytes((REPO / name).read_bytes())
    (copy / "config" / "brand.json").write_text(json.dumps({"product": "Lab Desk"}))
    r = _run(["--check"], cwd=copy)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Setting up Lab Desk on this computer." in r.stdout
    assert re.search(r"^Powered by Tacitus\.$", r.stdout, re.M), "no tags here: no version"


def test_the_name_has_one_check_on_the_install_path():
    """install.sh names the product through scripts/install/product_name.py,
    whose check is preprocessor/brand.py's; no second rule lives here."""
    assert "re.fullmatch" not in SCRIPT and "product_name.py" in SCRIPT
    src = (REPO / "scripts" / "install" / "product_name.py").read_text()
    assert "brand.check_name" in src and "re.compile" not in src


def test_the_stale_lines_are_gone():
    """The repository is public, the product has a name, and the package
    probe follows requirements.txt instead of a list that falls behind."""
    for stale in ("repository is private", "the EA runs on Linux", "WSL2 included",
                  "import msal, requests, bs4", "EA system"):
        assert stale not in SCRIPT, stale
    assert 'requirements.txt' in SCRIPT and "md.version(" in SCRIPT
    assert "T A C I T V S" in SCRIPT and "sine ira et studio" in SCRIPT


def test_the_package_probe_asks_for_every_requirement(tmp_path):
    """A new line in requirements.txt makes the second run install again."""
    import sys as _sys
    body = SCRIPT[SCRIPT.index("install_python_packages() {"):]
    probe = body[body.index(" -c '") + len(" -c '"):body.index("' \"${req_files[@]}\"")]
    assert '"$PY" -c' in body[:body.index(" -c '") + 4], "no -I: the user site-packages count"
    req = tmp_path / "requirements.txt"
    req.write_text("# a comment\npip>=1.0\n\n")
    assert subprocess.run([_sys.executable, "-I", "-c", probe, str(req)]).returncode == 0
    req.write_text("pip>=1.0\nno-such-package-for-the-probe>=1.0  # new\n")
    assert subprocess.run([_sys.executable, "-I", "-c", probe, str(req)],
                          capture_output=True).returncode != 0
    # a second file counts too: a Slack install's requirements-slack.txt
    req.write_text("pip>=1.0\n")
    extra = tmp_path / "requirements-slack.txt"
    extra.write_text("no-such-package-for-the-probe>=1.0\n")
    assert subprocess.run([_sys.executable, "-I", "-c", probe, str(req), str(extra)],
                          capture_output=True).returncode != 0


def _packages_box(tmp_path):
    """A copy of the checkout's shape with the package lists and the code
    that picks them, and a python3 that runs this interpreter but answers
    the package probe "missing" and `-m pip` itself, writing each pip
    call's arguments to pip.log."""
    import sys as _sys
    copy = tmp_path / "ea-system"
    for sub in ("preprocessor", "scripts/install", "config"):
        (copy / sub).mkdir(parents=True)
    for name in ("install.sh", "scripts/install/setup.sh", "scripts/install/install_plan.py",
                 "requirements.txt", "requirements-slack.txt", "preprocessor/ea_config.py",
                 "config/ea-config.json"):
        (copy / name).write_bytes((REPO / name).read_bytes())
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "pip.log"
    _stub(stubs, "claude", '[ "$1" = --version ] && echo "9.9.9 (Claude Code)"\nexit 0\n')
    _stub(stubs, "sudo", "exit 0\n")
    _stub(stubs, "python3",
          '[ "$1" = --version ] && echo "Python 3.12.0" && exit 0\n'
          f'if [ "$1" = -m ] && [ "$2" = pip ]; then echo "$*" >> {log}; exit 0; fi\n'
          'case "$2" in *md.version*) exit 1 ;; esac\n'
          f'exec {_sys.executable} "$@"\n')
    return copy, host_tools.stub_path(stubs, base="/usr/bin:/bin"), log


def test_install_sh_adds_slacks_packages_only_for_a_slack_chat(tmp_path):
    """A new install (no config yet: the web chat) and a web chat install
    get requirements.txt alone; a run on an install whose chat runs on
    Slack (the owner's chat.json, else ea-config.json) adds
    requirements-slack.txt, and the probe asks for its packages too."""
    for case, config, chat_json, slack in (
            ("new", None, None, False),
            ("web", {"chat": {"frontend": "web"}}, None, False),
            ("slack", {"chat": {"frontend": "slack"}}, None, True),
            ("seeded", {"chat": {"frontend": "web"}}, {"frontend": "slack"}, True)):
        base = tmp_path / case
        copy, path, log = _packages_box(base)
        ea, priv = base / "ea", base / "private"
        priv.mkdir(mode=0o700)
        if config is not None:
            (ea / "config").mkdir(parents=True)
            (ea / "config" / "ea-config.json").write_text(json.dumps(config))
        if chat_json is not None:
            (priv / "chat.json").write_text(json.dumps(chat_json))
            (priv / "chat.json").chmod(0o600)
        r = _run(["--no-launch"], cwd=copy, path=path,
                 env={"EA_DIR": str(ea), "EA_PRIVATE_DIR": str(priv), "EA_BOT_HOME": str(base / "bot-home")})
        assert r.returncode == 0, case + r.stdout + r.stderr
        [call] = [ln for ln in log.read_text().splitlines() if ln.startswith("-m pip install")]
        assert f"-r {copy}/requirements.txt" in call, (case, call)
        assert ("requirements-slack.txt" in call) is slack, (case, call)
        assert ("Slack's packages too" in r.stdout) is slack, case


def test_the_summary_is_the_owner_steps_source(copy_with_stubs):
    """install.sh prints owner_steps.py's summary for the chosen mode, after
    the table; the default mode says it is the default."""
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import owner_steps
    plat = "macos" if sys.platform == "darwin" else "linux"
    r = _run(["--check"])
    assert r.returncode == 0, r.stdout + r.stderr
    assert owner_steps.summary(None, plat) in r.stdout
    assert "(the default; setup asks first)" in " ".join(r.stdout.split())
    assert r.stdout.index("Everything setup needs is here.") < r.stdout.index("Yours to do")
    for mode in ("reviewer", "assistant", "collaborator"):
        r = _run(["--check", "--profile", mode])
        assert owner_steps.summary(mode, plat) in r.stdout, mode
        steps = [s for s in owner_steps.owner_steps(mode, plat) if s["id"] != "installer"]
        password = sum(1 for s in steps if s["password"])
        said = " ".join(r.stdout.split())
        assert f"{len(steps)} more steps need you." in said, mode
        assert f"do not add up to {len(steps)}: {password} " \
               f"{'asks' if password == 1 else 'ask'} for your password" in said, mode
    # A copy without the source (and a python3 that prints nothing) skips it.
    copy, path, _log = copy_with_stubs
    r = _run(["--check"], cwd=copy, path=path)
    assert r.returncode == 0 and "Yours to do" not in r.stdout


# -- Claude Code or Codex ----------------------------------------------------

def _harness_box(tmp_path, *, claude=False, codex=False, tailnet=""):
    """A copy of the checkout's shape and a PATH of the test's own tools
    only (no host directory, so no host claude, codex or tailscale): the
    programs asked for, a curl whose "installer" puts a claude in
    ~/.local/bin, a python3 that is new enough with every package, and a
    tailscale that answers `ip -4` with `tailnet` (nothing when empty)."""
    copy = tmp_path / "ea-system"
    (copy / "preprocessor").mkdir(parents=True)
    (copy / "scripts" / "install").mkdir(parents=True)
    for name in ("install.sh", "scripts/install/setup.sh", "requirements.txt"):
        (copy / name).write_bytes((REPO / name).read_bytes())
    log = tmp_path / "calls.log"
    home = tmp_path / "home"
    home.mkdir()
    sh = "#!/bin/bash\n"
    # The Claude Code installer curl saves: run, it puts a claude in
    # ~/.local/bin, as the real one does.
    installer = tmp_path / "claude-installer.sh"
    installer.write_text('mkdir -p "$HOME/.local/bin"\n'
                         f"printf '#!/bin/bash\\necho \"claude $*\" >> {log}\\n' "
                         '> "$HOME/.local/bin/claude"\n'
                         'chmod +x "$HOME/.local/bin/claude"\n')
    stubs = {
        "python3": sh + '[ "$1" = --version ] && echo "Python 3.12.0"\nexit 0\n',
        "sudo": sh + "exit 0\n",
        "tailscale": sh + (f'[ "$1" = ip ] && echo "{tailnet}" && exit 0\nexit 1\n' if tailnet
                           else "exit 1\n"),
        "curl": sh + f'echo "curl $*" >> {log}\n'
                     'while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
                     f'cat {installer} > "$out"\n',
    }
    if claude:
        stubs["claude"] = sh + f'echo "claude $*" >> {log}\n[ "$1" = --version ] && echo "2.1.0 (Claude Code)"\nexit 0\n'
    if codex:
        stubs["codex"] = sh + f'echo "codex $*" >> {log}\n[ "$1" = --version ] && echo "codex-cli 0.166.0"\nexit 0\n'
    path = host_tools.toolbox(tmp_path, stubs, ("git", "dirname", "mkdir", "mktemp", "rm", "ln", "id",
                                                "sed", "cat", "chmod", "bash"))
    harness = home / ".local" / "share" / "ea-system" / "harness"
    return copy, path, {"HOME": str(home)}, log, harness


def _calls(log):
    return log.read_text() if log.exists() else ""


def test_codex_alone_runs_setup_on_the_page_and_installs_no_claude_code(tmp_path):
    copy, path, env, log, harness = _harness_box(tmp_path, codex=True)
    r = _run(["--check"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"skip\s+Claude Code\s+not installed, and Tacitus does not need it", r.stdout)
    assert re.search(r"ok\s+Codex\s+0\.166\.0 \(.*codex\), does the work", r.stdout)
    assert "Tacitus works with Codex\n" in r.stdout and "the one that is on this computer" in r.stdout
    assert "MISSING" not in r.stdout and not harness.exists(), "a check records nothing"
    assert not _models(harness).exists()
    # Before anything is installed: what is missing, and the two sign-ins with the reason.
    text = " ".join(r.stdout.split())
    for line in _codex_alone():
        assert line in text, line
    assert "You sign in to Codex twice" in r.stdout and "so it cannot open your files" in r.stdout
    assert "To do it, type: codex login" in r.stdout
    r = _run(["--no-launch"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Step 1 of 3: Codex, in place of Claude Code" in r.stdout
    assert "scripts/install/setup_web.py" in r.stdout and 'claude "/setup"' not in r.stdout
    assert "--bind" not in r.stdout and "ssh -L 8480:127.0.0.1:8480" in r.stdout
    assert "claude.ai/install.sh" not in _calls(log) and "claude " not in _calls(log), \
        "Claude Code is not installed"
    assert not (tmp_path / "home" / ".local" / "bin" / "claude").exists()
    assert harness.read_text().strip() == "codex" == _models(harness).read_text().strip()


def test_claude_code_present_runs_setup_in_claude_code_as_before(tmp_path):
    copy, path, env, log, harness = _harness_box(tmp_path, claude=True)
    r = _run(["--check"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"ok\s+Claude Code\s+2\.1\.0 \(.*claude\), runs setup\n", r.stdout)
    assert "Codex" not in r.stdout
    r = _run(["--no-launch"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Claude Code: already installed" in r.stdout and 'claude "/setup"' in r.stdout
    assert "setup_web.py" not in r.stdout and "claude.ai/install.sh" not in _calls(log)
    assert harness.read_text().strip() == "claude" == _models(harness).read_text().strip()


def test_with_neither_it_installs_claude_code_and_says_codex_would_do(tmp_path):
    copy, path, env, log, harness = _harness_box(tmp_path)
    r = _run(["--check"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert re.search(r"to do\s+Claude Code\s+not installed yet; this script installs it\. "
                     r"An installed Codex would also do\.", r.stdout)
    r = _run(["--no-launch"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "curl -fsSL https://claude.ai/install.sh" in _calls(log)
    assert "Claude Code: installed" in r.stdout and 'claude "/setup"' in r.stdout
    assert harness.read_text().strip() == "claude"


def _models(harness):
    return harness.with_name("models")


def _codex_alone():
    """The "what you do not get" list as install.sh prints it."""
    return re.search(r"cat <<'LIST'\n(.*?)\nLIST\n", SCRIPT, re.S).group(1).splitlines()


def test_the_codex_alone_list_is_one_list():
    """install.sh, the setup page's source and docs/SETUP.md hold the same lines."""
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import owner_steps
    assert _codex_alone() == list(owner_steps.CODEX_ALONE) and len(_codex_alone()) >= 4
    doc = " ".join((REPO / "docs" / "SETUP.md").read_text().split())
    for line in _codex_alone():
        assert line in doc, line


def _signed_in(tmp_path, *who):
    home = tmp_path / "home"
    for name, content in (("codex", "{}"), ("claude", '{"oauthAccount": {}}')):
        file = home / ".codex" / "auth.json" if name == "codex" else home / ".claude.json"
        file.parent.mkdir(exist_ok=True)
        if name in who:
            file.write_text(content)
        elif file.exists():
            file.unlink()


def test_with_both_here_the_one_with_a_sign_in_is_the_pick(tmp_path):
    copy, path, env, _log, harness = _harness_box(tmp_path, claude=True, codex=True)
    for who, other in (("codex", "claude"), ("claude", "codex")):
        _signed_in(tmp_path, who)
        r = _run(["--check"], cwd=copy, path=path, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert f"Tacitus works with {who.capitalize()}\n" in r.stdout
        assert "you are signed in to this one only" in r.stdout
        assert f"./install.sh --models {other}" in r.stdout and "asks which one" not in r.stdout
        assert re.search(r"; not used, since the pick is " + who.capitalize(), r.stdout)
    # A program that was started once and never signed in leaves a file with no account.
    _signed_in(tmp_path, "codex")
    (tmp_path / "home" / ".claude.json").write_text('{"numStartups": 1}')
    r = _run(["--check"], cwd=copy, path=path, env=env)
    assert "Tacitus works with Codex\n" in r.stdout
    assert "The first one is done." in r.stdout


def test_two_alike_and_no_terminal_takes_claude_and_says_how_to_change_it(tmp_path):
    for i, who in enumerate(((), ("claude", "codex"))):
        copy, path, env, _log, harness = _harness_box(tmp_path / str(i), claude=True, codex=True)
        _signed_in(tmp_path / str(i), *who)
        r = _run(["--check"], cwd=copy, path=path, env=env)
        assert "install.sh asks which one does the work" in r.stdout
        r = _run(["--no-launch"], cwd=copy, path=path, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "will work with Claude. To use Codex, or both" in r.stdout
        assert "\n  ./install.sh --models codex\n" in r.stdout
        assert _models(harness).read_text().strip() == "claude"


def _run_pty(args, cwd, path, env, answers):
    """install.sh with a terminal: `answers` is typed, then end of input."""
    import pty
    import select
    full = {"PATH": path, "TERM": "dumb", "LANG": "C.UTF-8", **env}
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execve(BASH, [BASH, "install.sh", *args], full)
    out, typed = b"", False
    while True:
        ready, _, _ = select.select([fd], [], [], 60)
        assert ready, out.decode(errors="replace")
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        if not typed and b"Type a number" in out:
            os.write(fd, answers.encode() + b"\x04")
            typed = True
    code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return code, out.decode(errors="replace").replace("\r\n", "\n")


@pytest.mark.parametrize("typed,models,worker", [
    ("1\n", "claude", "claude"), ("\n", "claude", "claude"), ("", "claude", "claude"),
    ("2\n", "codex", "codex"), ("3\n", "claude codex", "claude"),
    ("4\n", "claude codex", "codex"), ("9\nyes\n2\n", "codex", "codex")])
def test_the_one_question_when_both_are_here(tmp_path, typed, models, worker):
    copy, path, env, log, harness = _harness_box(tmp_path, claude=True, codex=True)
    code, out = _run_pty(["--no-launch"], copy, path, env, typed)
    assert code == 0, out
    assert out.count("Which AI does the work?") == 1
    assert (_models(harness).read_text().strip(), harness.read_text().strip()) == (models, worker)
    assert out.count("Please type one of the numbers above") == (2 if typed.startswith("9") else 0)
    assert ("What you do not get with Codex alone" in out) == (models == "codex")
    assert ("You sign in to Codex twice" in out) == ("codex" in models)
    # Run again: the answer stands, with no question.
    code, out = _run_pty(["--no-launch"], copy, path, env, "")
    assert code == 0 and "Which AI does the work?" not in out, out
    assert "This is what you picked before." in out
    assert (_models(harness).read_text().strip(), harness.read_text().strip()) == (models, worker)


def test_with_neither_the_person_can_pick_codex_and_gets_the_three_commands(tmp_path):
    copy, path, env, log, harness = _harness_box(tmp_path)
    code, out = _run_pty(["--no-launch"], copy, path, env, "3\n2\n")
    assert code == 1, out
    assert "Please type one of the numbers above" in out, "3 is no choice without Codex"
    for line in (GET_CODEX, "codex login", "./install.sh --models codex",
                 "Nothing was installed."):
        assert line in out, line
    assert "curl -fsSL" not in _calls(log) and not harness.exists()
    code, out = _run_pty(["--no-launch"], copy, path, env, "1\n")
    assert code == 0 and "curl -fsSL https://claude.ai/install.sh" in _calls(log), out


def _piped(args, cwd, path, env):
    """install.sh the way `curl ... | bash -s -- <args>` runs it."""
    return subprocess.run([BASH, "-s", "--", *args], input=SCRIPT, cwd=str(cwd), capture_output=True, text=True,
                          env={"PATH": path, "TERM": "dumb", "LANG": "C.UTF-8", **env}, timeout=120)


def test_each_next_command_works_in_the_way_the_person_started(tmp_path):
    """A run from the web has no ./install.sh to start, so it says the web
    command; a checkout in another folder is named by its path."""
    copy, path, env, _log, _h = _harness_box(tmp_path, claude=True, codex=True)
    _signed_in(tmp_path, "claude")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    web = "curl -fsSL https://raw.githubusercontent.com/arpg/tacitus/main/install.sh | bash"
    r = _piped(["--check", "--profile", "reviewer"], elsewhere, path, env)
    assert f"{web} -s -- --models codex --profile reviewer\n" in r.stdout, r.stdout + r.stderr
    assert "./install.sh" not in r.stdout
    r = _piped(["--check"], elsewhere, path, {**env, "EA_SRC": str(copy)})
    assert f"bash {copy}/install.sh --models both\n" in r.stdout and "./install.sh" not in r.stdout
    # The list with Codex alone ends with a command that has to work later.
    r = _piped(["--check", "--models", "codex"], elsewhere, path, env)
    assert f"bash {tmp_path}/home/ea-system/scripts/install/ea-bot-token.sh\n" in r.stdout


def test_a_missing_program_ends_with_the_command_that_starts_again(tmp_path):
    copy, path, env, _log, _h = _harness_box(tmp_path, claude=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    r = _piped(["--models", "both", "--harness", "codex"], elsewhere, path, env)
    assert r.returncode == 1 and r.stdout.rstrip().endswith("bash -s -- --models both --harness codex"), r.stdout
    r = _run(["--models", "codex"], cwd=copy, path=path, env=env)
    assert r.returncode == 1 and r.stdout.rstrip().endswith("\n  ./install.sh --models codex"), r.stdout


@pytest.mark.skipif(sys.platform == "darwin", reason="a Mac installs Codex with Homebrew")
@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everywhere")
def test_npm_gets_sudo_only_where_the_person_cannot_write(tmp_path):
    copy, path, env, _log, _h = _harness_box(tmp_path, claude=True)
    folder = tmp_path / "npm"
    folder.mkdir()
    (folder / "npm").write_text("#!/bin/bash\n")
    (folder / "npm").chmod(0o755)
    for mode, says in ((0o755, "npm install -g @openai/codex"), (0o555, "sudo npm install -g @openai/codex")):
        folder.chmod(mode)
        try:
            r = _run(["--models", "codex"], cwd=copy, path=f"{folder}:{path}", env=env)
        finally:
            folder.chmod(0o755)
        assert r.returncode == 1 and re.search(rf"^\s+{says}$", r.stdout, re.M), r.stdout


def test_a_codex_sign_in_is_named_for_a_computer_without_a_screen(tmp_path):
    copy, path, env, _log, _h = _harness_box(tmp_path, codex=True)
    r = _run(["--check"], cwd=copy, path=path, env=env)
    assert "On a computer without a screen, type: codex login --device-auth" in r.stdout


def test_adding_claude_to_codex_alone_keeps_the_work_with_codex(tmp_path):
    copy, path, env, _log, harness = _harness_box(tmp_path, claude=True, codex=True)
    for first, worker in (("codex", "codex"), ("claude", "claude")):
        assert _run(["--no-launch", "--models", first], cwd=copy, path=path, env=env).returncode == 0
        r = _run(["--no-launch", "--models", "both"], cwd=copy, path=path, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert f"{worker.capitalize()} does the work." in r.stdout
        assert (_models(harness).read_text().strip(), harness.read_text().strip()) == ("claude codex", worker)
    # The older record, with no answer beside it, says only what ran setup.
    _models(harness).unlink()
    harness.write_text("codex\n")
    assert _run(["--no-launch", "--models", "both"], cwd=copy, path=path, env=env).returncode == 0
    assert harness.read_text().strip() == "claude"


def test_one_program_here_asks_nothing(tmp_path):
    for name in ("claude", "codex"):
        copy, path, env, _log, harness = _harness_box(tmp_path / name, **{name: True})
        code, out = _run_pty(["--no-launch"], copy, path, env, "")
        assert code == 0 and "Which AI does the work?" not in out, out
        assert _models(harness).read_text().strip() == name


def test_the_recorded_answer_is_dropped_when_its_codex_is_gone_or_it_is_no_answer(tmp_path):
    copy, path, env, _log, harness = _harness_box(tmp_path, claude=True)
    harness.parent.mkdir(parents=True)
    for word in ("codex", "claude codex", "gpt", "", "codex claude"):
        _models(harness).write_text(word + "\n")
        harness.write_text("codex\n")
        r = _run(["--check"], cwd=copy, path=path, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        assert re.search(r"ok\s+Claude Code\s+.*, runs setup\n", r.stdout), word


def test_the_models_flag_and_the_harness_flag(tmp_path):
    copy, path, env, log, harness = _harness_box(tmp_path, claude=True, codex=True)

    def go(*args, **extra):
        r = _run(["--no-launch", *args], cwd=copy, path=path, env={**env, **extra})
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout, _models(harness).read_text().strip(), harness.read_text().strip()

    for how in (["--harness", "codex"], ["--harness=codex"], ["--models", "codex"], ["--models=codex"]):
        out, models, worker = go(*how)
        assert (models, worker) == ("codex", "codex"), how
        assert "scripts/install/setup_web.py" in out and "What you do not get" in out
    assert go(EA_HARNESS="codex")[1:] == ("codex", "codex")
    out, models, worker = go("--harness", "claude", EA_HARNESS="codex")
    assert 'claude "/setup"' in out, "the flag wins over the variable"
    assert (models, worker) == ("claude", "claude")
    out, models, worker = go("--models", "both")
    assert (models, worker) == ("claude codex", "claude") and 'claude "/setup"' in out
    assert "Claude does the work. Settings has the choice" in out and "What you do not get" not in out
    out, models, worker = go("--models", "both", "--harness", "codex")
    assert (models, worker) == ("claude codex", "codex") and "scripts/install/setup_web.py" in out
    assert "Codex does the work. Settings has the choice" in out
    assert go("--models", "claude", EA_HARNESS="codex")[1:] == ("claude", "claude")
    for bad in (["--harness", "gpt"], ["--harness"], ["--models"], ["--models", "gpt"],
                ["--models", "claude", "--harness", "codex"], ["--harness=claude", "--models=codex"]):
        r = _run(bad, cwd=copy, path=path, env=env)
        assert r.returncode == 2 and "usage" in r.stderr, bad
    r = _run(["--check"], cwd=copy, path=path, env={**env, "EA_HARNESS": "gpt"})
    assert r.returncode == 2 and "usage" in r.stderr


def test_a_named_pick_is_followed_or_the_run_stops(tmp_path):
    """--harness claude with only Codex installs Claude Code. Codex asked for
    and not here is a missing program with its command, never another AI."""
    copy, path, env, log, harness = _harness_box(tmp_path, codex=True)
    r = _run(["--no-launch", "--harness", "claude"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "curl -fsSL https://claude.ai/install.sh" in _calls(log) and 'claude "/setup"' in r.stdout
    assert _models(harness).read_text().strip() == "claude"
    copy2, path2, env2, log2, harness2 = _harness_box(tmp_path / "two", claude=True)
    for how in (["--harness", "codex"], ["--models", "both"]):
        r = _run(["--no-launch", *how], cwd=copy2, path=path2, env=env2)
        assert r.returncode == 1, r.stdout + r.stderr
        assert re.search(r"MISSING\s+Codex\s+you asked for Codex, and it is not installed", r.stdout)
        assert GET_CODEX in r.stdout and not harness2.exists()


def test_a_pick_that_cannot_be_recorded_stops_unless_it_is_claude(tmp_path):
    """The later steps take Claude when they find no record, so a Codex pick
    that left none would ask for a Claude login."""
    copy, path, env, _log, harness = _harness_box(tmp_path, claude=True, codex=True)
    (tmp_path / "file").write_text("")
    env = {**env, "EA_MODELS_FILE": str(tmp_path / "file" / "models")}
    r = _run(["--no-launch", "--models", "codex"], cwd=copy, path=path, env=env)
    assert r.returncode == 1 and "could not write" in r.stdout + r.stderr
    r = _run(["--no-launch", "--models", "claude"], cwd=copy, path=path, env=env)
    assert r.returncode == 0 and "Could not record the pick" in r.stdout


def test_the_page_listens_on_the_tailnet_when_this_machine_has_one(tmp_path):
    copy, path, env, _log, _h = _harness_box(tmp_path, codex=True, tailnet="100.101.102.103")
    r = _run(["--no-launch", "--profile", "reviewer"], cwd=copy, path=path, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "scripts/install/setup_web.py --bind 100.101.102.103" in r.stdout
    assert "on the tailnet can open it too" in r.stdout
    assert "Pick reviewer on its first screen" in r.stdout


def test_the_recorded_pick_starts_the_owner_steps(tmp_path, monkeypatch):
    """owner_steps.py reads the pick: on Codex the Codex sign-in is a step and a
    step typed in Claude Code is typed in a terminal."""
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import owner_steps
    rec = tmp_path / "harness"
    monkeypatch.setenv("EA_HARNESS_FILE", str(rec))
    monkeypatch.setenv("EA_MODELS_FILE", str(tmp_path / "models"))
    assert owner_steps.recorded_harness() == ""
    rec.write_text("codex\n")
    assert owner_steps.recorded_harness() == "codex"
    rec.write_text("gpt\n")
    assert owner_steps.recorded_harness() == ""
    claude = {s["id"]: s for s in owner_steps.owner_steps("assistant", "linux")}
    codex = {s["id"]: s for s in owner_steps.owner_steps("assistant", "linux", harness="codex")}
    assert "codex" not in claude and "codex" in codex
    assert claude["outlook"]["where"] == owner_steps.HERE_PROMPT
    assert codex["outlook"]["where"] == codex["codex"]["where"] == owner_steps.TERMINAL
    assert "codex" in {s["id"] for s in owner_steps.owner_steps("assistant", "macos", harness="codex")}
    rec.write_text("codex\n")
    page = [s["id"] for s in owner_steps.page_steps({"profile": "assistant", "chat": "web"}, "linux")]
    assert "codex" in page
    page = [s["id"] for s in owner_steps.page_steps({"profile": "assistant", "chat": "web",
                                                     "harness": "claude"}, "linux")]
    assert "codex" not in page


def test_each_step_says_what_it_does_and_whether_it_asks_for_a_password():
    for step in ("Step 1 of 3", "Step 2 of 3", "Step 3 of 3"):
        assert step in SCRIPT, step
    assert SCRIPT.count("needs no password") >= 3
    assert "What happens next" in SCRIPT and "on your phone" in SCRIPT
