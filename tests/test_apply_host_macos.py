"""deploy/apply-host.sh on macOS: the same one root step, with the install's
own steps in the macOS order (deploy/apply-host-macos.sh).

The fake Mac is in tests/apply_host_macos_fakes.py. The audit after the
steps is in tests/test_apply_host_macos_audit.py, the web chat's route in
tests/test_apply_host_macos_serve.py and which Python a Mac runs in
tests/test_apply_host_macos_python.py. The tests pass on Linux and on the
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


def test_every_host_command_a_mac_check_runs_has_a_stub(tmp_path):
    """#912: a check that runs a host tool no stub covers reads the Mac the
    test runs on (its ea-bot account, its crontab, its services)."""
    _host(tmp_path)
    stubbed = {p.name for p in (tmp_path / "bin").iterdir()}
    used = _commands_a_check_runs(
        MACOS.read_text(), ("mac_done", "mac_home_of", "mac_bot_exists", "mac_bot_home", "mac_as",
                            "as_bot", "mac_label", "mac_loaded", "mac_tailscale"))
    assert {"dscl", "sudo", "launchctl", "tailscale", "crontab"} <= used and used <= stubbed, sorted(used - stubbed)
