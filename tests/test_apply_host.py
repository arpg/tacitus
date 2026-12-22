"""deploy/apply-host.sh: one root command that runs only the root scripts the
boundary audit names for a failing check, in a fixed order, and audits again."""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "apply-host.sh"


def _order():
    return re.search(r'^ORDER="([^"]+)"', SCRIPT.read_text(), re.M).group(1).split()


def _findings(results):
    src = SCRIPT.read_text()
    py = src[src.index("python3 -c '") + len("python3 -c '"):]
    py = py[:py.index("\n' \"$ORDER\"")]
    r = subprocess.run(["python3", "-c", py, " ".join(_order())], input=json.dumps({"results": results}),
                       capture_output=True, text=True)
    return [ln.split("\t") for ln in r.stdout.splitlines()]


def test_every_root_script_it_runs_exists_and_is_explained():
    src = SCRIPT.read_text()
    for name in _order():
        assert (ROOT / "deploy" / f"{name}.sh").is_file(), name
        assert re.search(rf"^\s+{re.escape(name)}\)\s+echo \"", src, re.M), name


def test_a_check_maps_to_its_root_script_and_anything_else_is_manual():
    got = _findings([
        {"status": "PASS", "name": "fine", "fix": "sudo bash deploy/harden-permissions.sh"},
        {"status": "WARN", "name": "auth: pinned", "fix": "sudo bash /opt/ea-system/deploy/pin-auth-dir.sh"},
        {"status": "FAIL", "name": "ssh", "fix": "sudo bash deploy/ssh-deny-resident.sh"},
        {"status": "WARN", "name": "other", "fix": "sudo bash deploy/rename-chat-bot.sh"},
        {"status": "FAIL", "name": "by hand", "fix": "edit the file"},
    ])
    assert [(s, n) for s, n, *_ in got] == [("WARN", "pin-auth-dir"), ("FAIL", "ssh-deny-resident"),
                                            ("WARN", "-"), ("FAIL", "-")]


def test_every_root_script_the_audit_names_is_in_the_order_or_known_manual():
    audit = (ROOT / "scripts" / "boundary-audit.py").read_text()
    # tree-custody.sh is the library the setup scripts source, not a fix
    named = set(re.findall(r"deploy/([a-z-]+)\.sh", audit)) - {"tree-custody"}
    assert named <= set(_order()), named - set(_order())


def test_it_refuses_without_root_and_from_the_residents_tree(tmp_path):
    import os
    env = dict(os.environ, PATH=host_tools.no_resident_path(tmp_path))
    r = subprocess.run(["bash", str(SCRIPT), "--plan"], capture_output=True, text=True, env=env)
    assert r.returncode != 0 and "run as root" in r.stdout
    src = SCRIPT.read_text()
    assert "/home/ea-bot/*) red" in src


def _run_plan(tmp_path, system, audit_results):
    """Run the script's --plan as if root on `system`: fake id, uname and
    sudo on PATH (sudo prints the audit), the real python3 and awk after."""
    fake = tmp_path / "bin"
    fake.mkdir(parents=True)
    (fake / "id").write_text("#!/bin/sh\necho 0\n")
    (fake / "uname").write_text(f"#!/bin/sh\necho {system}\n")
    # The real audit exits 1 when a check fails (scripts/boundary-audit.py main).
    (fake / "sudo").write_text("#!/bin/sh\ncat \"$AUDIT_JSON\"\n"
                               "grep -q '\"status\": \"FAIL\"' \"$AUDIT_JSON\" && exit 1\nexit 0\n")
    for f in fake.iterdir():
        f.chmod(0o755)
    audit = tmp_path / "audit.json"
    audit.write_text(json.dumps({"results": audit_results}))
    import os
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", SUDO_USER="owner", AUDIT_JSON=str(audit))
    return subprocess.run(["bash", str(SCRIPT), "--plan"], capture_output=True, text=True, env=env)


_MAC_AUDIT = [
    {"status": "WARN", "name": "resident cron: no jobs", "detail": "cron would take one",
     "fix": "sudo bash deploy/harden-permissions.sh"},
    {"status": "WARN", "name": "net: policy", "detail": "not installed",
     "fix": "sudo bash deploy/enable-resident-netpolicy.sh"},
    {"status": "WARN", "name": "ssh: resident", "detail": "not staged", "fix": "sudo bash deploy/ssh-deny-resident.sh"},
    {"status": "WARN", "name": "mail: mediation", "detail": "off", "fix": "sudo bash deploy/enable-mail-mediation.sh"},
]


def _audit_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("boundary_audit_for_apply_host",
                                                  ROOT / "scripts" / "boundary-audit.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod   # dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


def mac_audit(tmp_path):
    """The audit's lines on a new Mac (#511, and the test Mac): ea-bot's cron,
    the network policy, ssh, /proc and the auth pin. Each comes from the
    audit's own check, told it runs on a Mac; the network policy reads this
    host's launchd, so that one is its text. Three have a Mac script that
    this command runs (cron, the network policy and ssh); the other two are
    not available there."""
    audit = _audit_module()
    who = audit.Who(2 ** 31 - 7, frozenset({2 ** 31 - 7}))
    none = tmp_path / "none"
    ctx = audit.Ctx(ea_dir=none / "ea", private=none / "private", owner_home=none, owner_logs=none / "logs",
                    live_tree=none / "live", lanes_tree=None, eabot_home=None, resident=who, repo=ROOT,
                    fstab=none / "fstab", mountinfo=none / "mountinfo")
    audit.SSH_DROPIN = none / "01-ea-deny-resident.conf"
    files = {"cron": (none / "cron.allow", none / "cron.deny"), "at": (none / "at.allow", none / "at.deny")}
    (tmp_path / "ea" / "auth").mkdir(parents=True, exist_ok=True)
    pinned = audit.Ctx(ea_dir=tmp_path / "ea", private=none / "private", owner_home=none,
                       owner_logs=none / "logs", live_tree=none / "live", lanes_tree=None, eabot_home=None,
                       resident=who, repo=ROOT, fstab=none / "fstab", mountinfo=none / "mountinfo")
    results = (audit.check_resident_cron(ctx, probe=lambda: ("none", []), files=files, kinds=["cron"],
                                         system="Darwin")
               + [audit.res("WARN", "netpolicy: the resident's network policy is installed",
                            "not installed: the resident can open connections to this Mac and to "
                            "local networks", audit.NETPOLICY_FIX)]
               + audit.check_ssh(ctx)
               + audit.check_proc(ctx, system="Darwin")
               + audit.check_auth_pinned(pinned, system="Darwin"))
    assert [r["status"] for r in results] == ["WARN"] * 5, results
    return results


def test_on_macos_the_linux_only_scripts_are_not_steps_and_mediation_still_is(tmp_path):
    """On a macOS install (2026-11-09) the audit named Linux-only scripts
    that call systemctl and stop part-way. They are printed as not
    available, each with what its audit line found. Mail mediation (which
    knows launchd), the network policy (pf rules on a Mac, #845) and ssh's
    drop-in (macOS includes sshd_config.d; proven on the test Mac) are
    steps. A resident cron line that names the Linux hardening, as an older
    audit's does, stays not available."""
    r = _run_plan(tmp_path, "Darwin", _MAC_AUDIT)
    assert r.returncode == 0, r.stdout + r.stderr
    steps = r.stdout.split("Steps to run", 1)[1].split("Not available", 1)[0]
    assert "enable-mail-mediation" in steps and "because: mail: off" in steps
    assert "ssh-deny-resident" in steps and "because: ssh: not staged" in steps
    assert "enable-resident-netpolicy" in steps and "because: net: not installed" in steps
    assert "harden-permissions" not in steps
    unavailable = r.stdout.split("Not available on macOS yet", 1)[1]
    assert "  resident cron: cron would take one\n" in unavailable
    assert "ssh:" not in unavailable and "net:" not in unavailable


def test_on_macos_only_unavailable_findings_is_a_clean_exit(tmp_path):
    r = _run_plan(tmp_path, "Darwin", _MAC_AUDIT[:1])
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Steps to run" not in r.stdout and "Not available on macOS yet" in r.stdout


def test_the_macos_proc_line_is_not_available_there_not_a_step_by_hand(tmp_path):
    """#511: off Linux the audit read no /proc and gave no fix, so this
    command listed the line by hand with no fix text, and a run without
    --plan ended 1 on a healthy Mac. Its fix now names the Linux step."""
    results = mac_audit(tmp_path)
    assert [(st, script) for st, script, *_ in _findings(results)] == [
        ("WARN", "deny-resident-cron"), ("WARN", "enable-resident-netpolicy"),
        ("WARN", "ssh-deny-resident"), ("WARN", "stage-proc-hidepid"), ("WARN", "pin-auth-dir")]
    r = _run_plan(tmp_path, "Darwin", results)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Not fixed by this command" not in r.stdout
    unavailable = r.stdout.split("Not available on macOS yet", 1)[1]
    assert "  proc: macOS has no setting that hides one user's processes" in unavailable


def test_each_macos_line_says_only_what_its_audit_line_found(tmp_path):
    """#511: the hardening line spoke of services in /opt when only the cron
    line named it, and the note pointed at an install step "above" that a
    run with every step done does not show. The cron, network policy and
    ssh lines are steps on a Mac now, each with what its line found."""
    r = _run_plan(tmp_path, "Darwin", mac_audit(tmp_path))
    steps = r.stdout.split("Steps to run", 1)[1].split("Not available", 1)[0]
    assert "  deny-resident-cron: denies cron and at to" in steps
    assert ("      because: resident cron: ea-bot has no crontab; cron would accept one from it "
            "(no deny line)") in steps
    assert "  ssh-deny-resident: stops anyone from logging in over ssh" in steps
    assert "  enable-resident-netpolicy: blocks" in steps
    assert "      because: netpolicy: not installed: the resident can open connections to this Mac" in steps
    unavailable = r.stdout.split("Not available on macOS yet", 1)[1].split("(--plan", 1)[0]
    lines = [ln for ln in unavailable.splitlines() if ln.startswith("  ") and ln.strip()]
    assert lines[0].startswith("  auth: macOS has no bind mount to pin them:")
    assert lines[1].startswith("  proc: macOS has no setting")
    for word in ("/opt", "services", "above", "Darwin", "resident cron", "ssh", "netpolicy"):
        assert word not in unavailable, word
    assert lines[2:] == ["  The scripts that fix these are written for Linux and do not run on a Mac.",
                         "  Every Mac shows these lines for now, and this command does not fail on them."]


def test_on_macos_a_hardening_line_about_the_services_is_by_hand_with_its_mac_fix(tmp_path):
    """The services and the settings they trust have a Mac form of the
    hardening (deploy/macos/install-services.sh): such a line is not one
    every Mac shows, so it is a step by hand, with that fix, and not a
    clean exit."""
    tree = {"status": "FAIL", "name": "code: the services' tree", "detail": "/opt above it is not root's alone",
            "fix": "sudo bash deploy/harden-permissions.sh"}
    r = _run_plan(tmp_path, "Darwin", [tree] + mac_audit(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    unavailable = r.stdout.split("Not available on macOS yet", 1)[1].split("Not fixed by this command", 1)[0]
    assert "code:" not in unavailable and "proc:" in unavailable and "netpolicy:" not in unavailable
    by_hand = r.stdout.split("Not fixed by this command (do these by hand)", 1)[1]
    assert "  FAIL: code: the services' tree" in by_hand
    assert "      found: /opt above it is not root's alone" in by_hand
    assert "      fix: sudo bash deploy/macos/install-services.sh, from your checkout" in by_hand
    # On Linux the same line is the hardening step.
    r = _run_plan(tmp_path / "linux", "Linux", [tree])
    assert "because: code: /opt above it is not root's alone" in r.stdout.split("Steps to run", 1)[1]


def test_a_failing_check_is_read_and_not_taken_for_an_audit_that_did_not_run(tmp_path):
    """The audit exits 1 when a check fails. Under pipefail that status read
    as "the audit did not run" and the plan stopped with exit 1, so a fresh
    Mac (mail mediation still off, a FAIL) never saw its steps."""
    med = {"status": "FAIL", "name": "mediation: the mail tokens stay with the owner's mediator",
           "detail": "the flag is off", "fix": "sudo bash deploy/enable-mail-mediation.sh"}
    for system in ("Darwin", "Linux"):
        r = _run_plan(tmp_path / system, system, [med])
        assert "the audit did not run" not in r.stdout, r.stdout
        assert r.returncode == 0, r.stdout + r.stderr
        assert "because: mediation: the flag is off" in r.stdout.split("Steps to run", 1)[1]


def test_an_audit_that_prints_nothing_is_still_said_to_have_not_run(tmp_path):
    r = _run_plan(tmp_path, "Darwin", [])
    (tmp_path / "audit.json").write_text("")
    r = subprocess.run(["bash", str(SCRIPT), "--plan"], capture_output=True, text=True,
                       env=dict(__import__("os").environ, PATH=f"{tmp_path / 'bin'}:{__import__('os').environ['PATH']}",
                                SUDO_USER="owner", AUDIT_JSON=str(tmp_path / "audit.json")))
    assert "the audit did not run" in r.stdout and r.returncode == 1


def test_on_linux_every_script_is_still_a_step(tmp_path):
    r = _run_plan(tmp_path, "Linux", _MAC_AUDIT)
    assert r.returncode == 0, r.stdout + r.stderr
    steps = r.stdout.split("Steps to run", 1)[1]
    for s in ("harden-permissions", "enable-resident-netpolicy", "ssh-deny-resident", "enable-mail-mediation"):
        assert s in steps, s
    assert "Not available" not in r.stdout


# ── the install's own root steps (Linux) ─────────────────────────────────
# A fake host: apply-host.sh copied into a tree of its own whose root scripts
# are stubs that log and leave the marks the real ones leave, and fakes on
# PATH for id, getent, runuser (runs the command as this user), sudo,
# tailscale, crontab and uname. The real preprocessor/owner_trust.py plans
# and confirms. Nothing runs as root and nothing outside tmp_path changes.

WEB_URL = "https://host.tail0000.ts.net:8444/chat"
WEB_LOGIN = "owner@example.test"
UNITS = ["service-account", "overlay", "bot-login", "harden", "web-serve", "cron"]


def _sh(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body)
    path.chmod(0o755)


def _host(tmp_path, chat=None):
    import os
    code, owner, bot, live, state, fake = (tmp_path / n for n in
                                           ("code", "owner", "bot", "live", "state", "bin"))
    for d in (owner / ".ea" / "config", bot, state, fake):
        d.mkdir(parents=True)
    (owner / ".ea-private").mkdir(mode=0o700)
    # The python3 install.sh chose and recorded: the root step runs the
    # owner's code with it, whatever the system's own python3 is.
    recorded = owner / ".local" / "share" / "ea-system" / "bin"
    recorded.mkdir(parents=True)
    (recorded / "python3").symlink_to(sys.executable)
    log = state / "log"
    (code / "deploy").mkdir(parents=True)
    (code / "deploy" / "apply-host.sh").write_bytes(SCRIPT.read_bytes())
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
    _sh(code / "scripts" / "install" / "setup-ea-user.sh",
        f'echo "setup-ea-user $*" >> {log}\ntouch {state}/ea-bot\n'
        f'mkdir -p {bot}/ea-system/preprocessor && touch {bot}/ea-system/CLAUDE.md\n'
        f'mv {owner}/.ea {bot}/.ea && ln -s {bot}/.ea {owner}/.ea\n'
        f'printf \'import sys\\nopen("{log}", "a").write("overlay " + " ".join(sys.argv[1:]) + "\\\\n")\\n\' '
        f'> {bot}/ea-system/preprocessor/install_overlay.py\n')
    _sh(code / "scripts" / "install" / "ea-bot-token.sh",
        f'echo "ea-bot-token $*" >> {log}\nmkdir -p {bot}/.claude && touch {bot}/.claude/.credentials.json\n')
    (code / "preprocessor" / "install_overlay.py").write_text(
        f'import sys, pathlib\nopen("{log}", "a").write("overlay " + " ".join(sys.argv[1:]) + "\\n")\n'
        'pathlib.Path(sys.argv[sys.argv.index("--tree") + 1], "CLAUDE.local.md").touch()\n')
    # The hardening stub runs the real seed on the confirmed values, as the
    # real script's step 3 does.
    _sh(code / "deploy" / "harden-permissions.sh",
        f'echo "harden $*" >> {log}\n'
        f'[ "$1" = --confirmed ] && cp "$2" {state}/confirmed-seen.json\n'
        f'EA_PRIVATE_DIR={owner}/.ea-private EA_BOT_HOME={bot} {sys.executable} {code}/preprocessor/owner_trust.py '
        f'seed --ea-dir {bot}/.ea "$@" || exit 1\n'
        f'mkdir -p {live} && touch {live}/.deployed-commit\n')
    _sh(code / "scripts" / "install" / "setup.sh",
        f'echo "setup.sh $*" >> {log}\necho "8 * * * 1-5 {live}/run-agent.sh morning-briefing" > {state}/crontab\n')
    # The fakes on PATH.
    _sh(fake / "id", f'case "$1" in -u) echo 0 ;; ea-bot) [ -e {state}/ea-bot ] ;; *) echo 0 ;; esac\n')
    _sh(fake / "getent", f'[ "$2" = owner ] && echo "owner:x:1000:1000::{owner}:/bin/bash"\n'
                         f'[ "$2" = ea-bot ] && [ -e {state}/ea-bot ] && echo "ea-bot:x:999:999::{bot}:/usr/sbin/nologin"\n'
                         'exit 0\n')
    _sh(fake / "runuser", 'while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done; shift; exec "$@"\n')
    _sh(fake / "sudo", 'case "$*" in *boundary-audit.py*) echo \'{"results": []}\' ;;\n'
                       f'  "-n -u ea-bot true") [ -e {state}/ea-bot ] ;;\n'
                       f'  *) echo "sudo $*" >> {log}; exit 1 ;; esac\n')
    # tailscale: `serve status` prints the routes; `serve ... <target>` logs
    # and makes the route to that target. With {state}/no-unix it refuses a
    # Unix socket target, as a release from before them does.
    _sh(fake / "tailscale", f'if [ "$2" = status ]; then cat {state}/serve.txt 2>/dev/null; exit 0; fi\n'
                            f'echo "tailscale $*" >> {log}\n'
                            'target="${@: -1}"\n'
                            f'case "$target" in unix:*) [ -e {state}/no-unix ] && '
                            '{ echo "invalid argument format" >&2; exit 1; } ;; esac\n'
                            f'echo "|-- /chat proxy $target" > {state}/serve.txt\n')
    _sh(fake / "crontab", f'cat {state}/crontab 2>/dev/null\n')
    _sh(fake / "uname", "echo Linux\n")
    env = dict(os.environ, PATH=host_tools.stub_path(fake), SUDO_USER="owner",
               EA_LIVE_DIR=str(live), TERM="dumb")
    for name in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME"):
        env.pop(name, None)
    return code / "deploy" / "apply-host.sh", env, log, state, owner


def _logged(log) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def _on_a_terminal(script, env, typed: str, *args):
    """Run the script with a terminal of its own as its controlling terminal
    (so the confirm screen may prompt), the lines in `typed` typed ahead."""
    import fcntl
    import os
    import pty
    import termios
    master, slave = pty.openpty()

    def ctty():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    p = subprocess.Popen(["bash", str(script), *args], env=env, stdin=slave, stdout=slave,
                         stderr=slave, preexec_fn=ctty, close_fds=True)
    os.close(slave)
    os.write(master, typed.encode())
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
    return p.wait(timeout=120), out.decode(errors="replace").replace("\r\n", "\n")


def test_plan_on_a_new_host_lists_each_install_step_and_changes_nothing(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    section = r.stdout.split("The install's root steps", 1)[1].split("Checking this machine", 1)[0]
    for title in ("the service account", "the install overlay", "ea-bot's Claude login",
                  "the web chat on your tailnet", "the hardened services", "the cron lines"):
        assert re.search(rf"to do\s+{re.escape(title)}: ", section), title
    # on Linux the route is to the chat's private socket, in the owner's private folder
    assert f"tailscale serve --bg --https=8444 --set-path /chat unix:{owner}/.ea-private/webchat-serve.sock" in section
    assert "http://127.0.0.1:8470" not in section
    assert _logged(log) == [] and (owner / ".ea").is_dir() and not (owner / ".ea").is_symlink()
    assert not (owner / ".ea-private" / "apply-host-confirmed.json").exists()


def test_a_new_install_is_one_command_with_one_screen(tmp_path):
    """The screen comes before any change; the values that would hand ea-bot
    a send path are typed back, the rest take one yes; each step then says
    what and why, runs in order, and the seed gets the confirmed values."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    screen = out.index("Every value this run uses, on one screen")
    assert screen < out.index("Step 1 of 6: the service account")
    for shown in ("your account = owner", "mode = assistant", f"web.public_url = {WEB_URL}",
                  "web.tailscale_login = " + WEB_LOGIN, "name = Robin Vale",
                  "tailscale serve = --bg --https=8444 --set-path /chat"):
        assert shown in out, shown
    asked = re.findall(r"type the value of (\S+) back", out)
    assert asked == ["web.public_url", "web.port", "web.tailscale_login"], asked
    assert "Are the other values above yours?" in out
    # the services start before the route: they make the socket it points at
    for i, unit in enumerate(("the service account", "the install overlay", "ea-bot's Claude login",
                              "the hardened services", "the web chat on your tailnet",
                              "the cron lines"), 1):
        assert f"Step {i} of 6: {unit}" in out, unit
    assert out.count("  What: ") == 6 and out.count("  Why:  ") == 6
    steps = [ln.split()[0] for ln in _logged(log)]
    assert steps == ["setup-ea-user", "overlay", "overlay", "ea-bot-token", "harden", "tailscale",
                     "setup.sh"], _logged(log)
    sock = f"unix:{owner}/.ea-private/webchat-serve.sock"
    assert f"tailscale serve --bg --https=8444 --set-path /chat {sock}" in _logged(log)
    assert (state / "serve.txt").read_text().strip() == f"|-- /chat proxy {sock}"
    # Non-interactive: the cron step installs the lines and starts no sign-in.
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
    assert "Every value this run uses" not in r.stdout and len(_logged(log)) == 7


def test_plan_on_a_done_install_lists_each_step_as_done(tmp_path):
    """A run without --plan says "all done" in one line; --plan names each
    step it checked, so a person sees what "done" covers (#511)."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "all done" not in r.stdout
    section = r.stdout.split("The install's root steps (each runs", 1)[1].split("Checking this machine", 1)[0]
    listed = re.findall(r"^  done   (.+)$", section, re.M)
    assert listed == ["the service account", "the install overlay", "ea-bot's Claude login",
                      "the hardened services", "the web chat on your tailnet", "the cron lines"], section
    assert "to do" not in section and "  Every step is done." in section
    # and which route it found for the web chat
    assert "tailscale serve reaches it on a private Unix socket, the strong way" in section
    assert len(_logged(log)) == 7, "--plan ran nothing"


def _serve_section(script, env) -> str:
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split("The install's root steps", 1)[1].split("Checking this machine", 1)[0]


def test_a_route_to_the_chats_socket_is_done_and_is_never_moved_back_to_tcp(tmp_path):
    """A host that moved tailscale serve to the chat's Unix socket: the web
    chat step is done, --plan says which route it found, and a full run
    never calls tailscale serve, so the route stays on the socket."""
    script, env, log, state, owner = _host(tmp_path)
    route = f"|-- /chat proxy unix:{owner}/.ea-private/webchat-serve.sock\n"
    (state / "serve.txt").write_text("https://host.tail0000.ts.net:8444 (tailnet only)\n" + route)
    section = _serve_section(script, env)
    assert re.search(r"^  done   the web chat on your tailnet$", section, re.M), section
    assert "on a private Unix socket, the strong way" in section
    assert "to do  the web chat" not in section and "http://127.0.0.1" not in section
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert "Step 5 of 5: the cron lines" in out and "the web chat on your tailnet" not in out.split("Step 1 of 5")[1]
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.txt").read_text().endswith(route)


def test_a_socket_route_you_chose_on_the_chats_path_counts_too(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    route = "|-- /chat proxy unix:/srv/made-up/chat.sock\n"
    (state / "serve.txt").write_text(route)
    section = _serve_section(script, env)
    assert re.search(r"^  done   the web chat on your tailnet$", section, re.M), section
    assert "on a private Unix socket" in section
    # a socket route on another path is another program's
    (state / "serve.txt").write_text("|-- /decks proxy unix:/srv/made-up/decks.sock\n")
    assert "to do  the web chat on your tailnet" in _serve_section(script, env)


def test_a_route_over_tcp_is_left_as_it_is_and_plan_prints_the_line_that_moves_it(tmp_path):
    """An install from before the socket: the step counts as done, so an
    update changes nothing by itself; --plan says the route is the weaker
    one and prints the line that moves it."""
    script, env, log, state, owner = _host(tmp_path)
    route = "|-- /chat proxy http://127.0.0.1:8470/chat\n"
    (state / "serve.txt").write_text(route)
    section = _serve_section(script, env)
    assert re.search(r"^  done   the web chat on your tailnet$", section, re.M), section
    assert "over loopback TCP, the weaker way, and this step leaves it so" in section
    assert (f"sudo tailscale serve --bg --https=8444 --set-path /chat "
            f"unix:{owner}/.ea-private/webchat-serve.sock") in section
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.txt").read_text() == route


def test_a_tailscale_that_takes_no_socket_target_gets_tcp_with_the_reason(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    (state / "no-unix").touch()
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert "did not take the chat's private socket as a target" in out
    assert "Publishing over loopback TCP instead, the weaker way" in out
    calls = [ln for ln in _logged(log) if ln.startswith("tailscale")]
    assert [c.rsplit(" ", 1)[1].split(":", 1)[0] for c in calls] == ["unix", "http"], calls
    assert (state / "serve.txt").read_text().strip() == "|-- /chat proxy http://127.0.0.1:8470/chat"


def test_the_step_never_replaces_a_route_it_finds():
    """unit_run's own guard, apart from the check that lists the step: a
    route found (either kind) returns before any `tailscale serve` that
    would write one, and the TCP form runs only where no socket route is."""
    src = SCRIPT.read_text()
    run = src[src.index("unit_run(){"):src.index("install_steps(){")]
    step = run[run.index("    web-serve)"):run.index("    harden)")]
    guard = step.index('if [ "$found" != none ]; then')
    assert guard < step.index('"unix:$sock"') < step.index('"$(serve_tcp)"')
    assert "return 0" in step[guard:step.index('"unix:$sock"')]
    assert step.count("tailscale serve --bg") == 2
    # macOS has no socket of the chat's: its order keeps TCP, and counts a socket route as done
    mac = (ROOT / "deploy" / "apply-host-macos.sh").read_text()
    assert '[ "$(serve_found "$ts")" != none ]' in mac and "unix:" not in mac.split("mac_run(){")[1].split("web-serve)")[1].split(";;")[0]


def test_a_value_not_typed_back_changes_nothing(tmp_path):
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
    assert _logged(log) == []


def test_a_reviewer_has_no_web_chat_step_and_no_chat_to_confirm(tmp_path):
    script, env, log, state, owner = _host(tmp_path, chat={"frontend": "slack"})
    rc, out = _on_a_terminal(script, env, "yes\n")
    assert rc == 0, out
    assert "the web chat on your tailnet" not in out and "Step 5 of 5: the cron lines" in out
    assert re.findall(r"type the value of (\S+) back", out) == []
    seen = json.loads((state / "confirmed-seen.json").read_text())
    assert seen["given"] == {"name": "Robin Vale"}
    assert not any(ln.startswith("tailscale") for ln in _logged(log))


def test_the_install_steps_are_linux_only():
    src = SCRIPT.read_text()
    body = src[src.index("install_steps(){"):]
    assert body.index('if [ "$OS" = Darwin ]; then') < body.index("read_plan")


def test_an_old_python_is_said_in_one_line_before_any_step(tmp_path):
    """Setup's code needs Python 3.10. With an older python3 recorded, the
    step says so and what to run, and changes nothing."""
    script, env, log, state, owner = _host(tmp_path)
    old = owner / ".local" / "share" / "ea-system" / "bin" / "python3"
    old.unlink()
    _sh(old, 'exit 1\n')
    r = subprocess.run(["bash", str(script)], env=env, input="", capture_output=True, text=True)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "need Python 3.10 or newer" in r.stdout and "./install.sh" in r.stdout
    assert "Traceback" not in r.stdout + r.stderr
    assert not log.exists() or not _logged(log), "a step ran"


HOST_TOOLS = ("id", "getent", "dscl", "sudo", "launchctl", "tailscale", "crontab", "runuser",
              "systemctl", "loginctl", "uname", "pgrep", "whoami", "hostname", "stat")


def _commands_a_check_runs(script_text: str, names: tuple) -> set:
    """The host tools the named shell functions run, read from the script's
    text with the comment lines left out."""
    found = set()
    for name in names:
        m = re.search(rf"^{name}\(\)\s*\{{.*?^\}}|^{name}\(\)\s*\{{[^\n]*\}}$", script_text, re.M | re.S)
        assert m, name
        code = "\n".join(ln for ln in m.group(0).splitlines() if not ln.lstrip().startswith("#"))
        found |= {t for t in HOST_TOOLS if re.search(rf"(?<![\w./-]){t}(?![\w-])", code)}
    return found


def test_every_host_command_a_step_check_runs_has_a_stub(tmp_path):
    """#912: a check that runs a host tool no stub covers reads the machine
    the test runs on (its ea-bot account, its crontab, its services)."""
    _host(tmp_path)
    stubbed = {p.name for p in (tmp_path / "bin").iterdir()}
    used = _commands_a_check_runs(SCRIPT.read_text(), ("unit_done", "bot_home", "as_bot"))
    assert used and used <= stubbed, sorted(used - stubbed)
