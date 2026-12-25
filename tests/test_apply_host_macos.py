"""deploy/apply-host.sh on macOS: the same one root step, with the install's
own steps in the macOS order (deploy/apply-host-macos.sh).

A fake Mac: apply-host.sh and its macOS order copied into a tree of their
own whose root scripts are stubs that log and leave the marks the real ones
leave, and fakes on PATH for uname (Darwin), id, dscl, sudo, launchctl,
tailscale and crontab. The real preprocessor/owner_trust.py plans and
confirms. The owner is the user running the test, so the privilege drop to
the owner only execs. Nothing runs as root and nothing outside tmp_path
changes; the tests pass on Linux and on the macOS runner alike.
"""
import json
import os
import pwd
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402
from apply_host_fakes import (_commands_a_check_runs, _logged, _on_a_terminal, _sh,  # noqa: E402
                              fake_tailscale, serve_config, serve_fixture)
from test_apply_host import mac_audit  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "apply-host.sh"
MACOS = ROOT / "deploy" / "apply-host-macos.sh"
WEB_URL = "https://mac.tail0000.ts.net:8444/chat"
WEB_LOGIN = "owner@example.test"
TITLES = ["the service account", "the install overlay", "ea-bot's Claude login",
          "the web chat on your tailnet", "the hardened services", "mail mediation",
          "the cron lines"]

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")


def _host(tmp_path, chat=None):
    user = pwd.getpwuid(os.getuid()).pw_name
    code, owner, bot, live, state, fake, launchd = (
        tmp_path / n for n in ("code", "owner", "bot", "live", "state", "bin", "LaunchDaemons"))
    for d in (owner / ".ea" / "config", bot, state, fake, launchd):
        d.mkdir(parents=True)
    (owner / ".ea-private").mkdir(mode=0o700)
    # The python3 install.sh chose and recorded: setup's code runs on it,
    # whatever the system's own python3 is (3.9 on a Mac).
    recorded = owner / ".local" / "share" / "ea-system" / "bin"
    recorded.mkdir(parents=True)
    (recorded / "python3").symlink_to(sys.executable)
    log = state / "log"
    (code / "deploy" / "macos").mkdir(parents=True)
    (code / "deploy" / "apply-host.sh").write_bytes(SCRIPT.read_bytes())
    (code / "deploy" / "apply-host-macos.sh").write_bytes(MACOS.read_bytes())
    sandbox_sh = code / "deploy" / "macos" / "mediator-sandbox.sh"
    sandbox_sh.write_bytes((ROOT / "deploy" / "macos" / "mediator-sandbox.sh").read_bytes())
    (code / "preprocessor").mkdir()
    for name in ("owner_trust.py", "ea_config.py"):
        (code / "preprocessor" / name).write_bytes((ROOT / "preprocessor" / name).read_bytes())
    block = chat if chat is not None else {
        "frontend": "web", "web": {"port": 8470, "base_path": "/chat", "public_url": WEB_URL,
                                   "tailscale_login": WEB_LOGIN}}
    (owner / ".ea" / "config" / "ea-config.json").write_text(json.dumps(
        {"profile": "assistant" if chat is None else "reviewer", "profile_version": 2,
         "chat": block}))
    (owner / ".ea" / "config" / "user-profile.json").write_text(json.dumps({"name": "Robin Vale"}))
    # The root scripts: each logs and leaves the mark its check looks for.
    _sh(code / "scripts" / "install" / "setup-ea-user-macos.sh",
        f'echo "setup-ea-user-macos $* apply=$EA_APPLY_HOST" >> {log}\ntouch {state}/ea-bot\n'
        f'mkdir -p {bot}/ea-system/preprocessor {bot}/.local/bin && touch {bot}/ea-system/CLAUDE.md\n'
        f'printf "#!/bin/sh\\n" > {bot}/.local/bin/claude && chmod 755 {bot}/.local/bin/claude\n'
        f'mv {owner}/.ea {bot}/.ea && ln -s {bot}/.ea {owner}/.ea\n'
        f'printf \'import sys\\nopen("{log}", "a").write("overlay " + " ".join(sys.argv[1:]) + "\\\\n")\\n\' '
        f'> {bot}/ea-system/preprocessor/install_overlay.py\n')
    _sh(code / "scripts" / "install" / "ea-bot-token.sh",
        f'echo "ea-bot-token $*" >> {log}\nmkdir -p {bot}/.claude\n'
        f'echo \'{{"env": {{"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-made-up"}}}}\' > {bot}/.claude/settings.json\n')
    (code / "preprocessor" / "install_overlay.py").write_text(
        f'import sys, pathlib\nopen("{log}", "a").write("overlay " + " ".join(sys.argv[1:]) + "\\n")\n'
        'pathlib.Path(sys.argv[sys.argv.index("--tree") + 1], "CLAUDE.local.md").touch()\n')
    # The services stub runs the real seed on the confirmed values, as the
    # real script's step 3 does, then leaves the tree and the LaunchDaemons.
    _sh(code / "deploy" / "macos" / "install-services.sh",
        f'echo "install-services $*" >> {log}\n'
        f'[ "$1" = --confirmed ] && cp "$2" {state}/confirmed-seen.json\n'
        f'EA_PRIVATE_DIR={owner}/.ea-private EA_BOT_HOME={bot} {sys.executable} {code}/preprocessor/owner_trust.py '
        f'seed --ea-dir {bot}/.ea "$@" || exit 1\n'
        f'mkdir -p {live} && touch {live}/.deployed-commit\n'
        f'echo "<string>--sandbox</string><string>{state}/mediator.sb</string>" '
        f'> {launchd}/org.ea-system.ea-mail-mediator.plist\n'
        f'. {sandbox_sh}; mediator_sandbox_profile {owner} "$(cd {bot} && pwd -P)" /made/up/T /made/up/C '
        f'> {state}/mediator.sb\n'
        f'touch {launchd}/org.ea-system.ea-chat-bot.plist\n')
    _sh(code / "deploy" / "enable-mail-mediation.sh",
        f'echo "enable-mail-mediation $*" >> {log}\n'
        f'python3 -c \'import json, sys; p = sys.argv[1]; d = json.load(open(p)); '
        f'd["mail_mediation"] = {{"enabled": True}}; open(p, "w").write(json.dumps(d))\' '
        f'{bot}/.ea/config/ea-config.json\n')
    # The block as setup.sh writes it on a Mac: its PATH line first.
    _sh(code / "scripts" / "install" / "setup.sh",
        f'echo "setup.sh $*" >> {log}\n'
        f'printf "%s\\n" "# >>> EA System setup.sh (begin)" "PATH={owner}/.local/share/ea-system/bin:/usr/bin:/bin" '
        f'"8 * * * 1-5 {live}/run-agent.sh morning-briefing" "# <<< EA System setup.sh (end)" > {state}/crontab\n')
    # The fakes on PATH: macOS's tools, answering for this fake Mac.
    _sh(fake / "uname", "echo Darwin\n")
    _sh(fake / "id", 'case "$1" in -u) echo 0 ;; *) echo 0 ;; esac\n')
    _sh(fake / "dscl", f'case "$3" in /Users/{user}) echo "NFSHomeDirectory: {owner}" ;;\n'
                       f'  /Users/ea-bot) [ -e {state}/ea-bot ] || exit 56; echo "NFSHomeDirectory: {bot}" ;;\n'
                       '  *) exit 56 ;; esac\n')
    # The audit's answer: state/audit.json when a test writes one, else a
    # clean audit.
    _sh(fake / "sudo", f'case "$*" in *boundary-audit.py*) cat {state}/audit.json 2>/dev/null '
                       '|| echo \'{"results": []}\'; exit 0 ;; esac\n'
                       'user=""\n'
                       'while [ $# -gt 0 ]; do case "$1" in -n|-H) shift ;; -u) user="$2"; shift 2 ;; *) break ;; esac; done\n'
                       f'[ "$user" = ea-bot ] && [ ! -e {state}/ea-bot ] && exit 1\n'
                       'exec "$@"\n')
    _sh(fake / "launchctl", f'[ "$1" = print ] && [ -f "{launchd}/${{2#system/}}.plist" ]\n')
    _sh(fake / "tailscale", fake_tailscale(state, log))
    _sh(fake / "crontab", f'[ "$1 $2 $3" = "-l -u {user}" ] && cat {state}/crontab 2>/dev/null\n')
    env = dict(os.environ, PATH=host_tools.stub_path(fake), SUDO_USER=user,
               EA_LIVE_DIR=str(live), EA_LAUNCHD_DIR=str(launchd), TERM="dumb",
               EA_BREW_PREFIXES=str(tmp_path / "no-brew"))
    for name in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME"):
        env.pop(name, None)
    return code / "deploy" / "apply-host.sh", env, log, state, owner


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


def _installed_mac(tmp_path):
    """A fake Mac with every root step done, as after a first install."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert len(_logged(log)) == 8
    return script, env, log, state, owner


def _every_mac(tmp_path):
    """The audit's lines every Mac shows once its scripts ran: those whose
    fix has no macOS form (/proc, the auth pin)."""
    return [r for r in mac_audit(tmp_path) if not r["name"].startswith(("resident cron", "ssh", "netpolicy"))]


def test_a_healthy_mac_full_run_exits_0(tmp_path):
    """#511: on a Mac with every step done, the audit's lines are the ones
    every Mac shows (/proc, the auth pin). The /proc
    line had no fix and landed by hand, so a run without --plan ended 1;
    now each one is not available on macOS and the run exits 0."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    (state / "audit.json").write_text(json.dumps({"results": _every_mac(tmp_path)}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The install's root steps: all done." in r.stdout
    assert "Not available on macOS yet" in r.stdout and "Not fixed by this command" not in r.stdout
    assert "proc: macOS has no setting" in r.stdout
    assert len(_logged(log)) == 8, "nothing ran"
    # A line this command cannot fix and the person can still ends 1.
    by_hand = {"status": "WARN", "name": "private: out of the resident's reach",
               "detail": "the owner's home is searchable by the resident", "fix": "chmod o-x ~"}
    (state / "audit.json").write_text(json.dumps({"results": _every_mac(tmp_path) + [by_hand]}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "      found: the owner's home is searchable by the resident" in r.stdout


def test_a_new_mac_runs_its_cron_netpolicy_and_ssh_scripts_then_audits_again(tmp_path):
    """On a Mac, ea-bot's cron and at lines (deploy/deny-resident-cron.sh),
    its network policy (deploy/enable-resident-netpolicy.sh, pf rules there)
    and ssh's DenyUsers drop-in (deploy/ssh-deny-resident.sh) have a Mac
    form: on the test Mac ea-bot installed a crontab before it, reached the
    web chat's loopback port, and logged in with a key it planted once its
    shell and group allowed. All three run here; the stubs clear their own
    line from the audit, so the second audit shows only what every Mac
    shows, and the run exits 0."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    code = script.parent.parent
    drop = ("import json, sys; p = sys.argv[1]; d = json.load(open(p)); "
            "d['results'] = [r for r in d['results'] if not r['name'].startswith(sys.argv[2])]; "
            "json.dump(d, open(p, 'w'))")
    for name, line in (("deny-resident-cron", "resident cron"), ("enable-resident-netpolicy", "netpolicy"),
                       ("ssh-deny-resident", "ssh")):
        _sh(code / "deploy" / f"{name}.sh",
            f'echo "{name} $*" >> {log}\npython3 -c "{drop}" {state}/audit.json "{line}"\n')
    (state / "audit.json").write_text(json.dumps({"results": mac_audit(tmp_path)}))
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    ran = _logged(log)[8:]
    assert ran == ["deny-resident-cron ", "enable-resident-netpolicy ", "ssh-deny-resident "], ran
    steps = r.stdout.split("Steps to run", 1)[1].split("Not available", 1)[0]
    assert "deny-resident-cron" in steps and "ssh-deny-resident" in steps
    assert "enable-resident-netpolicy" in steps
    again = r.stdout.split("Checking again", 1)[1]
    assert "resident cron" not in again and "ssh:" not in again and "netpolicy:" not in again
    assert "proc:" in again


def test_plan_on_a_done_mac_lists_each_step_as_done(tmp_path):
    """#511: with every step done --plan named none of them ("all done");
    it now lists each step it checked."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    (state / "audit.json").write_text(json.dumps({"results": mac_audit(tmp_path)}))
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all done" not in r.stdout
    section = r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]
    assert re.findall(r"^  done   (.+)$", section, re.M) == TITLES, section
    assert "to do" not in section and "  Every step is done." in section
    assert "(--plan: nothing changed)" in r.stdout and len(_logged(log)) == 8


def _mac_plan_section(script, env) -> str:
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]


def test_on_a_mac_a_route_that_is_there_is_read_from_the_config_and_left(tmp_path):
    """A Mac publishes over loopback TCP. A route you moved to a socket of
    your own counts as done and is named; a route on the chat's address
    that is not the chat, or a status that cannot be read, is not "no
    route": the step publishes nothing over it."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    assert "tailscale serve reaches it over loopback TCP" in _mac_plan_section(script, env)
    (state / "serve.json").write_text(serve_fixture("tcp.json"))
    section = _mac_plan_section(script, env)
    assert "  done   the web chat on your tailnet" in section and "over loopback TCP" in section
    # the chat's own path on a socket target
    (state / "serve.json").write_text(serve_fixture("socket.json", owner / ".ea-private" / "webchat-serve.sock"))
    section = _mac_plan_section(script, env)
    assert "  done   the web chat on your tailnet" in section and "private Unix socket" in section
    calls = len(_logged(log))
    for route, said in ((serve_config("http://127.0.0.1:9999/chat"), "which is not the chat"), (None, "could not be read")):
        if route is None:
            (state / "status-fails").touch()
        else:
            (state / "serve.json").write_text(route)
        assert "to do  the web chat on your tailnet" in _mac_plan_section(script, env)
        rc, out = _on_a_terminal(script, env, "yes\n")
        assert rc == 1, out
        assert said in out and "nothing was published or changed" in out
        assert "the web chat on your tailnet: failed" in out and len(_logged(log)) == calls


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

