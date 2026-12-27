"""Which Python the root step runs on a Mac (deploy/apply-host-macos.sh): the
one it picks, what it says with none it supports, and the services and the
cron lines that do not name its folder, which are a step again. The fake Mac
is in tests/apply_host_macos_fakes.py; the tests pass on Linux and macOS.
"""
import os
import re
import subprocess

import pytest

from apply_host_fakes import _logged, _sh
from apply_host_macos_fakes import _host, _installed_mac, MACOS

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")


def test_a_service_path_without_the_filled_python_makes_the_services_a_step_again(tmp_path):
    """An installed Mac gets the new service file from this one command. With
    no answer about the Python there is nothing to compare."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    helper = tmp_path / "code" / "preprocessor" / "resident_python.py"
    plist = tmp_path / "LaunchDaemons" / "org.ea-system.ea-mail-mediator.plist"
    written = plist.read_text()

    def step():
        r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL)
        section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
        return re.findall(r"^  (to do|done)  +the hardened services", section, re.M)
    helper.write_text("print('')\n")
    assert step() == ["done"]
    helper.write_text("print('/made/up/bin')\n")
    plist.write_text(written + "<string>/x/.venv/bin:/usr/local/bin:/made/up/bin:/bin</string>\n")
    assert step() == ["to do"]
    plist.write_text(written + "<string>/x/.venv/bin:/made/up/bin:/usr/local/bin:/bin</string>\n")
    assert step() == ["done"]
    # the folder can be the first standard one, which an old file names too
    helper.write_text("print('/usr/local/bin')\n")
    plist.write_text(written + "<string>/x/.venv/bin:/usr/local/bin:/opt/homebrew/bin:/bin</string>\n")
    assert step() == ["to do"]
    plist.write_text(written + "<string>/x/.venv/bin:/usr/local/bin:/usr/local/bin:/opt/homebrew/bin:/bin</string>\n")
    assert step() == ["done"]


def test_a_mac_crontab_without_the_filled_python_is_a_step_again(tmp_path):
    """The block names the folder of the service files first or second: the
    first can be in the owner's home, closed to the assistant."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    helper = tmp_path / "code" / "preprocessor" / "resident_python.py"
    plist = tmp_path / "LaunchDaemons" / "org.ea-system.ea-mail-mediator.plist"
    written = plist.read_text()
    # what the service file names, and what the live question answers
    helper.write_text("import sys\nprint('/made/up/bin')\n")
    new = written + "<string>/x/.venv/bin:/made/up/bin:/usr/local/bin:/bin</string>\n"
    plist.write_text(new)
    crontab = (state / "crontab").read_text()
    record = f"PATH={owner}/.local/share/ea-system/bin:"
    assert record in crontab

    def steps():
        r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL)
        section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
        return re.findall(r"^  to do  ([^:]+):", section, re.M)
    assert steps() == ["the cron lines"]
    # named after a standard folder, it is not the one a bare python3 finds
    (state / "crontab").write_text(crontab.replace(record, record + "/usr/local/bin:/made/up/bin:"))
    assert steps() == ["the cron lines"]
    for good in (record + "/made/up/bin:", "PATH=/made/up/bin:"):
        (state / "crontab").write_text(crontab.replace(record, good))
        assert steps() == []
    # setup.sh reads the service file, so an old one makes both a step
    plist.write_text(written)
    assert steps() == ["the hardened services", "the cron lines"]


def test_an_old_python_on_a_mac_is_said_before_any_step(tmp_path):
    """Apple's python3 is 3.9. With only an older python3 recorded, the step
    says so and what to run, and changes nothing."""
    script, env, log, state, owner = _host(tmp_path)
    old = owner / ".local" / "share" / "ea-system" / "bin" / "python3"
    old.unlink()
    _sh(old, 'exit 1\n')
    r = subprocess.run(["bash", str(script)], env=env, input="", capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "need Python 3.10 to 3.14" in r.stdout and "./install.sh" in r.stdout
    assert "Traceback" not in r.stdout + r.stderr
    assert not _logged(log), "a step ran"


def _picked(tmp_path, installed, shim=None):
    """OWNER_PY and BOT_PY the script's own lines choose, for fake
    interpreters: `installed` maps a path under the fake Homebrew prefix to
    its minor version; the shim is the recorded one, when given."""
    prefix = tmp_path / "brew"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)

    def fake(path, minor):
        path.parent.mkdir(parents=True, exist_ok=True)
        _sh(path, f'case "$*" in *version_info*) [ {minor} -ge 10 ] && [ {minor} -le 14 ]; exit $? ;; esac\n'
                  f'echo "Python 3.{minor}"\n')

    for rel, minor in installed.items():
        fake(prefix / rel, minor)
    if shim is not None:
        fake(home / ".local" / "share" / "ea-system" / "bin" / "python3", shim)
    src = MACOS.read_text()
    block = src[src.index("BREW_PREFIXES="):src.index("# The privilege drop")]
    script = f'REAL_HOME="{home}"\nEA_BREW_PREFIXES="{prefix}"\n{block}\necho "$OWNER_PY|$BOT_PY"\n'
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    owner, bot = r.stdout.strip().split("|")
    return owner.replace(str(prefix), "BREW").replace(str(home), "HOME"), bot.replace(str(prefix), "BREW")


def test_homebrews_newest_python_is_skipped_for_a_supported_one(tmp_path):
    owner, bot = _picked(tmp_path, {"bin/python3": 15, "opt/python@3.12/libexec/bin/python3": 12})
    assert owner == bot == "BREW/opt/python@3.12/libexec/bin/python3"


def test_the_recorded_shim_is_first_for_you_but_never_for_ea_bot(tmp_path):
    owner, bot = _picked(tmp_path, {"opt/python@3.13/libexec/bin/python3": 13}, shim=12)
    assert owner == "HOME/.local/share/ea-system/bin/python3"
    assert bot == "BREW/opt/python@3.13/libexec/bin/python3"


def test_an_unversioned_python_in_range_is_the_last_resort_and_an_unsupported_one_is_refused(tmp_path):
    owner, bot = _picked(tmp_path, {"bin/python3": 14})
    assert owner == bot == "BREW/bin/python3"
    owner, bot = _picked(tmp_path, {"bin/python3": 15})
    assert owner == "BREW/bin/python3" and bot == "/usr/bin/python3"


def test_an_unsupported_python_names_the_brew_install(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    old = owner / ".local" / "share" / "ea-system" / "bin" / "python3"
    old.unlink()
    _sh(old, 'exit 1\n')
    r = subprocess.run(["bash", str(script)], env=env, input="", capture_output=True, text=True)
    assert r.returncode == 1 and "brew install python@3.12" in r.stdout
