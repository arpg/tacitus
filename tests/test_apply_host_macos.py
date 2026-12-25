"""deploy/apply-host.sh on macOS: the same one root step, with the install's
own steps in the macOS order (deploy/apply-host-macos.sh).

The fake Mac is in tests/apply_host_macos_fakes.py. The audit after the
steps is in tests/test_apply_host_macos_audit.py and the web chat's route in
tests/test_apply_host_macos_serve.py. The tests pass on Linux and on the
macOS runner alike.
"""
import json
import os
import re
import subprocess

import pytest

import host_tools
from apply_host_fakes import _commands_a_check_runs, _logged, _on_a_terminal, _sh
from apply_host_macos_fakes import _host, _installed_mac, MACOS, ROOT, TITLES, WEB_LOGIN, WEB_URL

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")


def test_plan_on_a_new_mac_lists_each_step_and_changes_nothing(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    for title in TITLES:
        assert re.search(rf"to do\s+{re.escape(title)}: ", section), title
    for script_name in ("setup-ea-user-macos.sh", "ea-bot-token.sh", "deploy/macos/install-services.sh",
                        "deploy/enable-mail-mediation.sh", "setup.sh --install-cron"):
        assert script_name in section, script_name
    assert "tailscale serve --bg --https=8444 --set-path /chat http://127.0.0.1:8470/chat" in section
    assert _logged(log) == [] and (owner / ".ea").is_dir() and not (owner / ".ea").is_symlink()
    assert not (owner / ".ea-private" / "apply-host-confirmed.json").exists()


def test_a_new_mac_is_one_command_with_one_screen(tmp_path):
    """The screen comes before any change; the values that would hand ea-bot
    a send path are typed back, the rest take one yes; each step then says
    what and why and runs once, in order; a second run asks nothing."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert out.index("Every value this run uses, on one screen") < out.index("Step 1 of 7: the service account")
    for shown in ("mode = assistant", f"web.public_url = {WEB_URL}", "name = Robin Vale",
                  "steps to run = service-account, overlay, bot-login, web-serve, services, mediation, cron"):
        assert shown in out, shown
    asked = re.findall(r"type the value of (\S+) back", out)
    assert asked == ["web.public_url", "web.port", "web.tailscale_login"], asked
    for i, title in enumerate(TITLES, 1):
        assert f"Step {i} of 7: {title}" in out, title
    assert out.count("  What: ") == 7 and out.count("  Why:  ") == 7
    steps = [ln.split()[0] for ln in _logged(log)]
    assert steps == ["setup-ea-user-macos", "overlay", "overlay", "ea-bot-token", "tailscale",
                     "install-services", "enable-mail-mediation", "setup.sh"], _logged(log)
    assert "setup-ea-user-macos  apply=1" in _logged(log)
    assert "overlay render" in _logged(log) and any(ln.startswith("overlay install --tree") for ln in _logged(log))
    assert any(ln.startswith("install-services --confirmed ") for ln in _logged(log))
    assert "setup.sh --install-cron --non-interactive" in _logged(log)
    seen = json.loads((state / "confirmed-seen.json").read_text())
    assert seen["given"] == {"frontend": "web", "web.public_url": WEB_URL, "web.port": "8470",
                             "web.tailscale_login": WEB_LOGIN, "name": "Robin Vale"}
    assert not (owner / ".ea-private" / "apply-host-confirmed.json").exists(), "removed at the end"
    # A second run, as after an update: every step is done and nothing is asked.
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The install's root steps: all done." in r.stdout
    assert "Every value this run uses" not in r.stdout and len(_logged(log)) == 8


def test_a_mac_crontab_without_the_path_line_is_a_step_again(tmp_path):
    """On the test Mac every python3 cron line failed: cron's PATH found
    Apple's 3.9. setup.sh's block now starts with a PATH line, and the root
    step counts a block without it as not done, so an existing Mac gets the
    lines again from this one command."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    live = tmp_path / "live"
    (state / "crontab").write_text("# >>> EA System setup.sh (begin)\n"
                                   f"8 * * * 1-5 {live}/run-agent.sh morning-briefing\n"
                                   "# <<< EA System setup.sh (end)\n")
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    assert re.findall(r"^  to do  (the cron lines):", section, re.M) == ["the cron lines"], section
    assert "  done   the hardened services" in section


def test_a_mediator_with_no_sandbox_makes_the_services_a_step_again(tmp_path):
    """#846: the mediator's LaunchDaemon names its sandbox profile. One
    written before the sandbox existed runs it unconfined, so the root step
    counts the services as not done and writes them again."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    (tmp_path / "LaunchDaemons" / "org.ea-system.ea-mail-mediator.plist").write_text("<plist/>\n")
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    assert re.findall(r"^  to do  (the hardened services):", section, re.M) == ["the hardened services"], section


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


def test_a_sandbox_profile_from_an_older_list_makes_the_services_a_step_again(tmp_path):
    """The mediator's sandbox profile is the root step's to write, so a name
    an update adds to its list reaches the Mac when the step runs again."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    prof = state / "mediator.sb"
    prof.write_text("".join(ln for ln in prof.read_text().splitlines(True) if '/update.json")' not in ln))
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    assert re.findall(r"^  to do  (the hardened services):", section, re.M) == ["the hardened services"], section


def test_a_value_not_typed_back_changes_nothing_on_a_mac(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\nsomeone.else@example.test\nyes\n")
    assert rc == 1, out
    assert "NOT confirmed: web.tailscale_login was not typed back as shown" in out
    assert "Nothing was changed." in out and _logged(log) == []
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nno\n")
    assert rc == 1 and _logged(log) == [], out
    # Without a terminal the screen cannot ask, so nothing runs.
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 1 and "this needs a terminal" in r.stdout + r.stderr
    assert _logged(log) == [] and not (owner / ".ea").is_symlink()


def test_a_reviewer_mac_has_no_chat_step_and_no_chat_to_confirm(tmp_path):
    script, env, log, state, owner = _host(tmp_path, chat={"frontend": "slack"})
    rc, out = _on_a_terminal(script, env, "yes\n")
    assert rc == 0, out
    assert "the web chat on your tailnet" not in out and "Step 6 of 6: the cron lines" in out
    assert "Step 5 of 6: mail mediation" in out
    assert re.findall(r"type the value of (\S+) back", out) == []
    seen = json.loads((state / "confirmed-seen.json").read_text())
    assert seen["given"] == {"name": "Robin Vale"}
    assert not any(ln.startswith("tailscale") for ln in _logged(log))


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


def test_a_failed_step_is_named_and_the_run_exits_1(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    _sh(script.parent / "enable-mail-mediation.sh", f'echo "enable-mail-mediation" >> {log}\nexit 1\n')
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 1, out
    assert "mail mediation: failed (see above); the steps after it still run" in out
    assert "failed: mediation" in out and _logged(log)[-1] == "setup.sh --install-cron --non-interactive"


def test_the_macos_order_uses_macos_tools_and_bash_3_2(tmp_path):
    src = MACOS.read_text()
    code = "\n".join(ln.split("#", 1)[0] for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    for linux_only in ("getent", "systemctl", "runuser", "stat -c", "readlink -f", "sed -i", "useradd"):
        assert linux_only not in code, linux_only
    assert not re.findall(r"mapfile|readarray|declare -A|local -n|\[\[ -v|\$\{[a-zA-Z_]+,,\}|"
                          r"\$\{[a-zA-Z_]+\^\^?\}|\|&|;;&|coproc|&>>", code)
    assert "dscl . -read" in code and "launchctl print" in code
    assert chr(0x2014) not in src
    r = subprocess.run(["bash", "-n", str(MACOS)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    # Run alone, it says which command it belongs to and does nothing.
    env = dict(os.environ, PATH=host_tools.no_resident_path(tmp_path))
    r = subprocess.run(["bash", str(MACOS)], capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "sudo bash deploy/apply-host.sh" in r.stderr


def test_every_step_the_macos_order_names_runs_a_script_that_exists():
    src = MACOS.read_text()
    units = re.search(r'^MAC_UNITS="([^"]+)"', src, re.M).group(1).split()
    for fn in ("mac_title", "mac_what", "mac_why", "mac_done"):
        body = src[src.index(f"{fn}(){{"):]
        body = body[:body.index("\n}\n")]
        for u in units:
            assert re.search(rf"^\s+{re.escape(u)}\)", body, re.M), (fn, u)
    for path in re.findall(r'\$CODE/((?:scripts|deploy|preprocessor)/[\w./-]+\.(?:sh|py))', src):
        assert (ROOT / path).is_file(), path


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


def test_every_host_command_a_mac_check_runs_has_a_stub(tmp_path):
    """#912: a check that runs a host tool no stub covers reads the Mac the
    test runs on (its ea-bot account, its crontab, its services)."""
    _host(tmp_path)
    stubbed = {p.name for p in (tmp_path / "bin").iterdir()}
    used = _commands_a_check_runs(
        MACOS.read_text(), ("mac_done", "mac_home_of", "mac_bot_exists", "mac_bot_home", "mac_as",
                            "as_bot", "mac_label", "mac_loaded", "mac_tailscale"))
    assert {"dscl", "sudo", "launchctl", "tailscale", "crontab"} <= used and used <= stubbed, sorted(used - stubbed)
