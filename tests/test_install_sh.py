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


def _run(args, cwd=None, path=None, env=None):
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if path is None:
        full["PATH"] = _sudo_ok_dir() + ":" + full.get("PATH", "/usr/bin:/bin")
    full.pop("EA_SRC", None)
    full.pop("EA_REPO", None)
    full.pop("EA_PYTHON", None)
    full.pop("EA_BRAND_FILE", None)
    full.pop("NO_COLOR", None)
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
    assert "run install.sh again" in r.stdout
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
    env.update({"PATH": path, "EA_SRC": str(copy)})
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
    env.update({"PATH": path, "EA_SRC": str(taken)})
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
    for good in ("A", "O'Brien Desk", "Desk-2.0", "A" * 24):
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
    for name in ("install.sh", "scripts/install/setup.sh", "requirements.txt"):
        (copy / name).write_bytes((REPO / name).read_bytes())
    (copy / "config" / "brand.json").write_text(json.dumps({"product": "Lab Desk"}))
    r = _run(["--check"], cwd=copy)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Setting up Lab Desk on this computer." in r.stdout
    assert re.search(r"^Powered by Tacitus\.$", r.stdout, re.M), "no tags here: no version"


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
    probe = body[body.index(" -c '") + len(" -c '"):body.index("' \"$SRC/requirements.txt\"")]
    assert '"$PY" -c' in body[:body.index(" -c '") + 4], "no -I: the user site-packages count"
    req = tmp_path / "requirements.txt"
    req.write_text("# a comment\npip>=1.0\n\n")
    assert subprocess.run([_sys.executable, "-I", "-c", probe, str(req)]).returncode == 0
    req.write_text("pip>=1.0\nno-such-package-for-the-probe>=1.0  # new\n")
    assert subprocess.run([_sys.executable, "-I", "-c", probe, str(req)],
                          capture_output=True).returncode != 0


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
        assert f"{len(steps)} more steps need you: {password} ask for your password" \
            in " ".join(r.stdout.split()), mode
    # A copy without the source (and a python3 that prints nothing) skips it.
    copy, path, _log = copy_with_stubs
    r = _run(["--check"], cwd=copy, path=path)
    assert r.returncode == 0 and "Yours to do" not in r.stdout


def test_each_step_says_what_it_does_and_whether_it_asks_for_a_password():
    for step in ("Step 1 of 3", "Step 2 of 3", "Step 3 of 3"):
        assert step in SCRIPT, step
    assert SCRIPT.count("needs no password") >= 3
    assert "What happens next" in SCRIPT and "on your phone" in SCRIPT
