"""deploy/apply-host.sh: one root command that runs only the root scripts the
boundary audit names for a failing check, in a fixed order, and audits again."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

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


SERVE_FIXTURES = ROOT / "tests" / "fixtures" / "tailscale_serve"
SERVE_HOST = "host.tail0000.ts.net"


def fake_tailscale(state, log) -> str:
    """The body of a tailscale for the root step. `serve status --json`
    prints {state}/serve.json (an empty config without one) and exits 1
    with {state}/status-fails. `serve ... <target>` logs the call and makes
    the route to that target. A Unix socket target is refused as a release
    from before them does with {state}/no-unix, and fails with the text of
    {state}/unix-error when that file is there."""
    route = ('{"TCP":{"8444":{"HTTPS":true}},"Web":{"%s:8444":{"Handlers":{"/chat":{"Proxy":"%%s"}}}}}'
             % SERVE_HOST)
    return ('if [ "$1" = version ]; then echo 1.98.1; exit 0; fi\n'
            'if [ "$2" = status ]; then\n'
            f'  [ -e {state}/status-fails ] && {{ echo "failed to connect to local tailscaled" >&2; exit 1; }}\n'
            f'  if [ -e {state}/serve.json ]; then cat {state}/serve.json; else echo "{{}}"; fi\n'
            '  exit 0\n'
            'fi\n'
            f'echo "tailscale $*" >> {log}\n'
            'target="${@: -1}"\n'
            'case "$target" in unix:*)\n'
            f'  [ -e {state}/no-unix ] && {{ echo "invalid argument format" >&2; exit 1; }}\n'
            f'  [ -e {state}/unix-error ] && {{ cat {state}/unix-error >&2; exit 1; }} ;;\n'
            'esac\n'
            f"printf '{route}\\n' \"$target\" > {state}/serve.json\n")


def serve_config(target: str, port: int = 8444, path: str = "/chat", funnel: bool = False) -> str:
    """A serve config, as `tailscale serve status --json` prints it, with
    one handler."""
    cfg = {"TCP": {str(port): {"HTTPS": True}},
           "Web": {f"{SERVE_HOST}:{port}": {"Handlers": {path: {"Proxy": target}}}}}
    if funnel:
        cfg["AllowFunnel"] = {f"{SERVE_HOST}:{port}": True}
    return json.dumps(cfg, indent=2) + "\n"


def serve_fixture(name: str, socket_path="") -> str:
    """A file of tests/fixtures/tailscale_serve: serve configs in the form
    `tailscale serve status --json` prints (ipn.ServeConfig), with more
    than one listener, host names made up, and the socket path filled in."""
    return (SERVE_FIXTURES / name).read_text().replace("@SOCKET@", str(socket_path))


def served(state) -> str:
    """The target of the chat's handler in the fake's serve config."""
    return json.loads((state / "serve.json").read_text())["Web"][f"{SERVE_HOST}:8444"]["Handlers"]["/chat"]["Proxy"]


def socket_at(path: Path) -> Path:
    """A real Unix socket at `path` (bound by its name: a test's path is
    longer than a socket address may be)."""
    import os
    import socket
    path.parent.mkdir(parents=True, exist_ok=True)
    here = os.getcwd()
    s = socket.socket(socket.AF_UNIX)
    try:
        os.chdir(path.parent)
        s.bind(path.name)
    finally:
        os.chdir(here)
        s.close()
    return path


def _host(tmp_path, chat=None, web=None):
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
    (code / "deploy" / "audit-refresh.sh").write_bytes((ROOT / "deploy" / "audit-refresh.sh").read_bytes())
    (code / "scripts").mkdir()
    (code / "scripts" / "boundary-audit.py").write_text("")  # the fake sudo answers for it
    (code / "preprocessor").mkdir()
    for name in ("owner_trust.py", "ea_config.py"):
        (code / "preprocessor" / name).write_bytes((ROOT / "preprocessor" / name).read_bytes())
    block = chat if chat is not None else {
        "frontend": "web", "web": {"port": 8470, "base_path": "/chat", "public_url": WEB_URL,
                                   "tailscale_login": WEB_LOGIN, **(web or {})}}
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
        f'echo "${{EA_AUDIT_REFRESH:-unset}}" >> {state}/harden-audit-env\n'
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
    # Each audit call is kept in {state}/audit-calls; only a dry run prints the JSON, as the real audit does.
    _sh(fake / "sudo", f'case "$*" in *boundary-audit.py*) echo "$*" >> {state}/audit-calls\n'
                       '  case "$*" in *--dry-run*) echo \'{"results": []}\' ;; esac ;;\n'
                       '  *getmtime*) ;;\n'
                       f'  "-n -u ea-bot true") [ -e {state}/ea-bot ] ;;\n'
                       f'  *) echo "sudo $*" >> {log}; exit 1 ;; esac\n')
    _sh(fake / "tailscale", fake_tailscale(state, log))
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
    rc, out = _on_a_terminal(script, env, TYPED)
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
    assert served(state) == sock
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
    assert "tailscale serve reaches it on the chat's private Unix socket, the strong way" in section
    assert len(_logged(log)) == 7, "--plan ran nothing"


def _serve_section(script, env) -> str:
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split("The install's root steps", 1)[1].split("Checking this machine", 1)[0]


TYPED = f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n"
DONE = r"^  done   the web chat on your tailnet$"
TO_DO = "to do  the web chat on your tailnet"


def _chat_socket(owner) -> Path:
    return owner / ".ea-private" / "webchat-serve.sock"


def test_a_route_to_the_chats_socket_is_done_and_is_never_moved_back_to_tcp(tmp_path):
    """A host that moved tailscale serve to the chat's Unix socket: the web
    chat step is done, --plan says which route it found, and a full run
    never calls tailscale serve, so the route stays on the socket. The
    status is a config with a second listener, as a real host prints."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    route = serve_fixture("socket.json", sock)
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert "on a private Unix socket, the strong way" in section
    assert TO_DO not in section and "http://127.0.0.1" not in section
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert "Step 5 of 5: the cron lines" in out and "the web chat on your tailnet" not in out.split("Step 1 of 5")[1]
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.json").read_text() == route
    # the same route while the chat is down: still done, and the line says the socket is not there
    sock.unlink()
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M) and "the socket is not there now" in section


def test_the_status_of_a_real_tailscale_reads_as_the_hand_written_one_does(tmp_path):
    """The files named `captured-<version>-*` are the output of `tailscale
    serve status --json` from a real client (host name and socket path made
    up, every other byte kept). The root step reads them as it reads the
    hand-written configs; the 1.106.4 socket capture is the same bytes
    as the hand-written one."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    captured = sorted(p.name for p in SERVE_FIXTURES.glob("captured-*.json"))
    assert {n.rsplit("-", 1)[1] for n in captured} >= {"socket.json", "tcp.json"}, captured
    for name in captured:
        kind = name.rsplit("-", 1)[1]
        if name == "captured-1.106.4-socket.json":
            assert serve_fixture(name, sock) == serve_fixture(kind, sock), name
        (state / "serve.json").write_text(serve_fixture(name, sock))
        section = _serve_section(script, env)
        assert re.search(DONE, section, re.M), (name, section)
        if kind == "socket.json":
            assert "on a private Unix socket, the strong way" in section, name
        else:
            assert "over loopback TCP, the weaker way" in section, name


def test_only_the_handler_on_the_chats_own_port_and_path_counts(tmp_path):
    """The check read the status as text and took any line with `unix:` on
    the chat's path, or the chat's TCP target anywhere, for the chat's
    route. It reads the config: the handler on exactly the chat's HTTPS
    port and path, and its target exactly."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    # the chat's socket on another port, and on another path: not the chat's route
    (state / "serve.json").write_text(serve_fixture("elsewhere.json", sock))
    assert TO_DO in _serve_section(script, env)
    (state / "serve.json").write_text(serve_config(f"unix:{sock}", path="/other"))
    assert TO_DO in _serve_section(script, env)
    # the chat's TCP target as the start of another one, on another port
    (state / "serve.json").write_text(serve_config("http://127.0.0.1:8470/chatty", port=443, path="/chatty"))
    assert TO_DO in _serve_section(script, env)
    # the chat's socket path as the start of another path
    (state / "serve.json").write_text(serve_config(f"unix:{sock}.evil"))
    section = _serve_section(script, env)
    assert TO_DO in section and f"no socket is at unix:{sock}.evil" in section
    assert "the strong way" not in section
    # another program on the chat's own address
    (state / "serve.json").write_text(serve_config("http://127.0.0.1:9999/chat"))
    section = _serve_section(script, env)
    assert TO_DO in section and "it proxies to http://127.0.0.1:9999/chat, which is not the chat" in section
    # the right socket, open to the public internet
    (state / "serve.json").write_text(serve_fixture("funnel.json", sock))
    section = _serve_section(script, env)
    assert TO_DO in section and "Funnel is on for it" in section
    assert "sudo tailscale funnel --https=8444 off" in section and "the strong way" not in section
    # the TCP route among other listeners
    (state / "serve.json").write_text(serve_fixture("tcp.json"))
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M) and "over loopback TCP, the weaker way" in section


def test_another_socket_of_yours_warns_and_one_in_the_assistants_home_fails(tmp_path):
    """A socket route that is not the chat's own counted as done and
    "strong" whatever the socket. One of yours, in a folder only you can
    write, is left and named with the line that moves it. One in the
    assistant's home is not taken: the step fails and changes nothing."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    calls = len(_logged(log))
    mine = socket_at(tmp_path / "srv" / "chat.sock")
    mine.parent.chmod(0o700)
    (state / "serve.json").write_text(serve_config(f"unix:{mine}"))
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert f"on unix:{mine}, a socket of yours that is not the chat's own" in section
    fix = f"sudo tailscale serve --bg --https=8444 --set-path /chat unix:{_chat_socket(owner)}"
    assert fix in section and "the strong way" not in section
    # and on a run without --plan, in one line
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The install's root steps: all done." in r.stdout
    assert f"a socket of yours that is not the chat's own" in r.stdout and fix in r.stdout
    # the same folder, open to another account
    mine.parent.chmod(0o777)
    section = _serve_section(script, env)
    assert TO_DO in section and "another account can write the folder" in section
    mine.parent.chmod(0o700)
    # a socket in the assistant's home
    theirs = socket_at(tmp_path / "bot" / "run" / "chat.sock")
    route = serve_config(f"unix:{theirs}")
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert TO_DO in section and f"is inside {tmp_path / 'bot'}, which the assistant controls" in section
    assert "the strong way" not in section
    rc, out = _on_a_terminal(script, env, "yes\n")
    assert rc == 1, out
    assert "nothing was published or changed" in out and "the web chat on your tailnet: failed" in out
    assert len(_logged(log)) == calls and (state / "serve.json").read_text() == route


def test_a_route_over_tcp_is_left_as_it_is_and_every_run_prints_the_line_that_moves_it(tmp_path):
    """An install from before the socket: the step counts as done, so an
    update changes nothing by itself; --plan and a plain run both say the
    route is the weaker one and print the line that moves it."""
    script, env, log, state, owner = _host(tmp_path)
    route = serve_config("http://127.0.0.1:8470/chat")
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert "over loopback TCP, the weaker way, and this step leaves it so" in section
    fix = f"sudo tailscale serve --bg --https=8444 --set-path /chat unix:{_chat_socket(owner)}"
    assert fix in section
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.json").read_text() == route
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "The install's root steps: all done." in r.stdout, r.stdout + r.stderr
    assert "the web chat: tailscale serve reaches it over loopback TCP, the weaker way" in r.stdout
    assert fix in r.stdout


def test_a_tailscale_that_takes_no_socket_target_gets_tcp_with_the_reason(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    (state / "no-unix").touch()
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert "did not take the chat's private socket as a target" in out
    assert "Publishing over loopback TCP instead, the weaker way" in out
    # the step's own line says which way it went
    assert "the web chat on your tailnet: done over loopback TCP, the weaker way" in out
    calls = [ln for ln in _logged(log) if ln.startswith("tailscale")]
    assert [c.rsplit(" ", 1)[1].split(":", 1)[0] for c in calls] == ["unix", "http"], calls
    assert served(state) == "http://127.0.0.1:8470/chat"


def _seeded(owner, **web) -> None:
    """Your private chat.json, as the hardening writes it."""
    f = owner / ".ea-private" / "chat.json"
    f.write_text(json.dumps({"frontend": "web", "web": {"port": 8470, "public_url": WEB_URL,
                                                        "tailscale_login": WEB_LOGIN, **web}}))
    f.chmod(0o600)


def _drive(script, env, call: str):
    """Run `call` with the script's own functions, as root on the fake
    host: the script up to where it starts its steps, then the call."""
    src = Path(script).read_text()
    head = src[:src.index('INSTALL_FAILED=""\ninstall_steps || exit 1')]
    return subprocess.run(["bash", "-c", head + "\n" + call, str(script)], capture_output=True, text=True,
                          env=env, stdin=subprocess.DEVNULL)


RUN_SERVE = 'read_plan; unit_run web-serve; echo "rc=$? note=$UNIT_NOTE"'


def _serve_calls(log) -> list[str]:
    return [ln.rsplit(" ", 1)[1] for ln in _logged(log) if ln.startswith("tailscale serve")]


def test_the_step_itself_never_replaces_a_route_that_appeared_after_the_listing(tmp_path):
    """unit_run's own guard, reached with a route that was not there when
    the steps were listed: either kind is left, and no `tailscale serve`
    call is made."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    for route, said in ((serve_fixture("socket.json", _chat_socket(owner)), "the chat's private Unix socket"),
                        (serve_fixture("tcp.json"), "over loopback TCP, the weaker way")):
        (state / "serve.json").write_text(route)
        r = _drive(script, env, RUN_SERVE)
        assert "rc=0 note=\n" in r.stdout and "left as it is: " in r.stdout and said in r.stdout, r.stdout + r.stderr
        assert _serve_calls(log) == [] and (state / "serve.json").read_text() == route
    # a route it does not take is not replaced either
    route = serve_config("http://127.0.0.1:9999/chat")
    (state / "serve.json").write_text(route)
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "nothing was published or changed" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == [] and (state / "serve.json").read_text() == route
    # with no route it publishes on the socket
    (state / "serve.json").unlink()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0 note=\n" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == [f"unix:{_chat_socket(owner)}"]


def test_a_status_that_cannot_be_read_is_not_no_route(tmp_path):
    """A failed `tailscale serve status` read as "no route", so a host with
    the socket route could reach the publish, and its TCP fallback. It is
    unknown: the step is not done, publishes nothing and fails."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    (state / "serve.json").write_text(serve_fixture("socket.json", _chat_socket(owner)))
    (state / "status-fails").touch()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "the route could not be read" in r.stdout, r.stdout + r.stderr
    assert "nothing was published or changed" in r.stdout and _serve_calls(log) == []
    section = _serve_section(script, env)
    assert TO_DO in section and "the route could not be read" in section
    # an answer that is not the serve config is unknown too
    (state / "status-fails").unlink()
    (state / "serve.json").write_text("Warning: client version != tailscaled server version\n")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and _serve_calls(log) == [], r.stdout + r.stderr


def test_only_the_refusal_of_a_socket_target_falls_back_to_tcp(tmp_path):
    """Any failure of the socket call was read as "an older release" and
    answered with a TCP publish. Only that release's refusal is; another
    error (a busy port, a daemon that restarts) stops the step with
    nothing published."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    (state / "unix-error").write_text("error: listener already exists for port 8444\n")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "listener already exists for port 8444" in r.stdout, r.stdout + r.stderr
    assert "nothing was published over TCP" in r.stdout
    assert _serve_calls(log) == [f"unix:{_chat_socket(owner)}"] and not (state / "serve.json").exists()
    # the release's own refusal: TCP, and the result says so
    (state / "unix-error").unlink()
    (state / "no-unix").touch()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0 note= over loopback TCP, the weaker way" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log)[1:] == [f"unix:{_chat_socket(owner)}", "http://127.0.0.1:8470/chat"]


def test_the_route_is_built_from_your_private_chat_settings_only(tmp_path):
    """Root gave tailscale serve values read from the assistant's copy of
    the config. The step runs only once your private chat.json exists, and
    takes its values from that file."""
    script, env, log, state, owner = _host(tmp_path, web={"port": 8471})
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "waits for your private chat settings" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == []
    # chat.json names another port and turns the socket off: those are the values used
    _seeded(owner, port=8472, unix_socket="")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0" in r.stdout and _serve_calls(log) == ["http://127.0.0.1:8472/chat"], r.stdout + r.stderr


def test_a_socket_the_assistant_could_open_is_refused_before_anything_runs(tmp_path):
    """With no private chat.json yet the plan reads the assistant's copy of
    the config. A socket path there, or a store the socket lies beside, in
    the assistant's tree or home or in a folder anyone can write, gave root
    that path for `tailscale serve`. It is a refusal: nothing runs."""
    wide = tmp_path / "wide"
    wide.mkdir()
    wide.chmod(0o777)
    for n, (web, word) in enumerate((
            ({"unix_socket": str(tmp_path / "h0" / "owner" / ".ea" / "run" / "c.sock")}, "which the resident controls"),
            ({"unix_socket": "/home/ea-bot/run/c.sock"}, "which the resident controls"),
            ({"store_path": str(wide / "webchat.sqlite")}, "mode 0o777"))):
        script, env, log, state, owner = _host(tmp_path / f"h{n}", web=web)
        r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "setup's config cannot be taken as it is" in r.stdout and word in r.stdout, r.stdout
        assert "unix:" not in r.stdout and "the web chat on your tailnet" not in r.stdout
        rc, out = _on_a_terminal(script, env, TYPED)
        assert rc == 1 and "Nothing was changed." in out and word in out, out
        assert _logged(log) == [] and not (state / "serve.json").exists()


def test_a_config_that_changes_while_the_screen_is_up_stops_the_run(tmp_path):
    """The values for tailscale serve were read before the screen, and the
    screen read the config again. A copy changed between the two reads
    showed a clean screen while root used the first values."""
    script, env, log, state, owner = _host(tmp_path)
    conf = owner / ".ea" / "config" / "ea-config.json"
    doc = json.loads(conf.read_text())
    doc["chat"]["web"]["unix_socket"] = ""
    (state / "flipped.json").write_text(json.dumps(doc))
    _sh(tmp_path / "bin" / "runuser",
        'while [ $# -gt 0 ] && [ "$1" != -- ]; do shift; done; shift\n'
        f'case " $* " in *" confirm "*) cp {state}/flipped.json {conf} ;; esac\n'
        'exec "$@"\n')
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 1, out
    assert "Setup's config changed while this ran" in out and "Nothing was changed." in out
    assert _logged(log) == []
    assert not (owner / ".ea-private" / "apply-host-confirmed.json").exists()


def test_the_macos_order_keeps_tcp_and_leaves_a_route_it_finds():
    """macOS has no socket of the chat's: its order publishes over TCP
    only, behind the same read of the route (tests/test_apply_host_macos.py
    runs it)."""
    mac = (ROOT / "deploy" / "apply-host-macos.sh").read_text()
    step = mac.split("mac_run(){")[1].split("    web-serve)")[1].split("    services)")[0]
    assert "unix:" not in step and step.index('serve_read "$ts"') < step.index('"$ts" serve --bg')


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


# ── the Graph gate's script, which installs from a git commit ────────────

GATE_LINES = [("", "bash deploy/enable-graph-gate.sh"),
              (" --update", "bash /opt/ea-system/deploy/enable-graph-gate.sh --update")]


def _gate_host(tmp_path, fix, commit):
    """The fake host with its install steps done, a gate script that logs,
    and an audit whose one finding names that script. `commit` puts the
    code tree's gate code in a git commit; without it the tree has no git
    data, as /opt/ea-system has none."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    log.write_text("")
    code = tmp_path / "code"
    _sh(code / "deploy" / "enable-graph-gate.sh", f'echo "gate $*" >> {log}\ntouch {state}/gate-done\n')
    (code / "preprocessor" / "graph_gate.py").write_text("")
    if commit:
        git = ["git", "-C", str(code), "-c", "user.name=Robin Vale", "-c", "user.email=robin@example.test",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for args in (["init", "-q"], ["add", "preprocessor/graph_gate.py"], ["commit", "-qm", "gate"]):
            subprocess.run(git + args, check=True, capture_output=True)
    audit = state / "audit.json"
    audit.write_text(json.dumps({"results": [
        {"status": "WARN", "name": "graph gate: its list is the committed one", "detail": "the lists differ",
         "fix": f"sudo {fix}"}]}))
    fake = tmp_path / "bin" / "sudo"
    fake.write_text(fake.read_text().replace(
        "echo '{\"results\": []}'",
        f"if [ -e {state}/gate-done ]; then echo '{{\"results\": []}}'; else cat {audit}; fi"))
    # git looks for a repository in the folders above; none of the machine's counts here
    env = dict(env, GIT_CEILING_DIRECTORIES=str(tmp_path))

    def run(*args):
        return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL)
    return run, log


@pytest.mark.parametrize("option,fix", GATE_LINES)
def test_a_tree_with_no_git_data_leaves_the_gate_to_your_checkout(tmp_path, option, fix):
    run, log = _gate_host(tmp_path, fix, commit=False)
    command = f"fix: sudo bash <your git checkout>/deploy/enable-graph-gate.sh{option}\n"
    for args, rc in ((("--plan",), 0), ((), 1)):
        r = run(*args)
        assert r.returncode == rc, r.stdout + r.stderr
        by_hand = r.stdout.split("Not fixed by this command (do these by hand)", 1)[1]
        assert "graph gate: its list is the committed one" in by_hand and command in by_hand
        assert "Steps to run" not in r.stdout and "failed: enable-graph-gate" not in r.stdout
        assert not [ln for ln in _logged(log) if ln.startswith("gate")], "the script is not started"


@pytest.mark.parametrize("option,fix", GATE_LINES)
def test_a_git_checkout_still_runs_the_gate_script(tmp_path, option, fix):
    run, log = _gate_host(tmp_path, fix, commit=True)
    r = run("--plan")
    assert "enable-graph-gate: " in r.stdout.split("Steps to run", 1)[1]
    assert "<your git checkout>" not in r.stdout and not _logged(log)
    r = run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert [ln for ln in _logged(log) if ln.startswith("gate")] and "enable-graph-gate: done" in r.stdout


def test_the_gate_script_refuses_such_a_tree_first_and_names_the_same_command(tmp_path):
    """preflight, run alone: no package is installed before the check."""
    src = (ROOT / "deploy" / "enable-graph-gate.sh").read_text()
    body = re.search(r"^preflight\(\)\{\n.*?^\}", src, re.M | re.S).group(0)
    assert re.search(r'^ASKED="\$\*"$', src, re.M)
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("systemctl", "apt-get", "python"):
        _sh(fake / name, f'echo "{name} $*" >> {tmp_path}/log\nexit 1\n')
    _sh(fake / "uname", "echo Linux\n")
    _sh(fake / "sudo", "exit 128\n")
    for option in ("", "--update"):
        r = subprocess.run(["bash", "-c", 'die(){ echo "$*"; exit 1; }; say(){ :; }\n' + body + "\npreflight"],
                           capture_output=True, text=True,
                           env={"PATH": host_tools.stub_path(fake), "SRC": "/opt/ea-system", "REAL_USER": "owner",
                                "PY": str(fake / "python"), "ASKED": option})
        assert r.returncode == 1 and "Nothing was changed." in r.stdout, r.stdout + r.stderr
        assert r.stdout.strip().endswith(
            f"sudo bash <your git checkout>/deploy/enable-graph-gate.sh {option}".strip())
    assert not (tmp_path / "log").exists()


def test_the_owner_steps_page_says_what_the_root_step_does_with_the_gate():
    """docs/security-owner-steps.md: the gate's install command names your
    git checkout, and no sentence says that step 1 fails on the gate."""
    raw = (ROOT / "docs" / "security-owner-steps.md").read_text()
    assert not re.search(r"^(<{7}|={7}$|>{7})", raw, re.M), "a merge conflict is left in the page"
    page = " ".join(raw.split())
    assert page.count("sudo bash <your git checkout>/deploy/enable-graph-gate.sh --update") >= 2
    assert not re.search(r"/opt/ea-system/deploy/enable-graph-gate\.sh( --update|`)", page)
    for old in ("failed: enable-graph-gate", "cannot do step 4", "it stops with no change when step 1"):
        assert old not in page, old
    assert "it prints that step's command for you to run from your git checkout" in page
    assert "step 1 prints the command for you to run from your git checkout" in page
    assert "step 1 run from there prints the command for you" in page


# ── the audit after a step (deploy/audit-refresh.sh) ─────────────────────
# The status light follows the state file a run of the audit without --dry-run
# writes. A root step that changes what the audit checks ends by running it
# once, as the owner; apply-host.sh runs it once for all its steps.

REFRESH = ROOT / "deploy" / "audit-refresh.sh"


def _calls(state) -> list[str]:
    path = state / "audit-calls"
    return path.read_text().splitlines() if path.exists() else []


def test_apply_host_runs_the_audit_once_as_the_owner_after_its_last_step(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    calls = _calls(state)
    wet = [c for c in calls if "--dry-run" not in c]
    assert len(wet) == 1 and calls[-1] == wet[0], calls
    assert wet[0].startswith("-u owner -H sh -c ") and wet[0].endswith("/scripts/boundary-audit.py"), wet
    assert set((state / "harden-audit-env").read_text().split()) == {"later"}, \
        "a step run by apply-host leaves the audit to it"


def test_plan_runs_no_audit_that_writes_the_state_file(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = _calls(state)
    assert calls and all("--dry-run" in c for c in calls), calls


def _refresh(tmp_path, args: str, sudo_status: int = 0, env_extra=None, saved: int = 0):
    """audit_refresh with a sudo of the test's own that logs its arguments.
    `saved` is the status of the state-file check (0: the audit saved its state)."""
    import os
    fake = tmp_path / "fakebin"
    _sh(fake / "sudo", f'echo "$*" >> {tmp_path}/sudo-calls\n'
                       f'case "$*" in *getmtime*) exit {saved} ;; esac\nexit {sudo_status}\n')
    env = dict(os.environ, PATH=host_tools.stub_path(fake), **(env_extra or {}))
    r = subprocess.run(["bash", "-c", f'. "{REFRESH}"; audit_refresh {args}; echo "returned $?"'],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    seen = tmp_path / "sudo-calls"
    return r, (seen.read_text().splitlines() if seen.exists() else [])


def _code(tmp_path) -> Path:
    code = tmp_path / "code"
    (code / "scripts").mkdir(parents=True)
    (code / "scripts" / "boundary-audit.py").write_text("")
    return code


def test_the_audit_refresh_runs_the_real_audit_as_the_owner(tmp_path):
    code = _code(tmp_path)
    r, calls = _refresh(tmp_path, f"nobody {code}")
    assert r.returncode == 0 and "returned 0" in r.stdout, r.stdout + r.stderr
    assert len(calls) == 2 and calls[0].startswith("-u nobody -H sh -c ")
    assert calls[0].endswith(f"{code}/scripts/boundary-audit.py") and "--dry-run" not in calls[0]
    assert "getmtime" in calls[1] and "ea-boundary-audit/state.json" in calls[1]
    assert "[audit] done" in r.stdout


def test_an_audit_that_cannot_run_is_one_line_and_the_step_keeps_its_status(tmp_path):
    code = _code(tmp_path)
    r, _calls_made = _refresh(tmp_path, f"nobody {code}", sudo_status=127)
    assert "returned 0" in r.stdout and "the audit did not run (status 127)" in r.stderr, r.stdout + r.stderr
    # The audit's own exit 1 is a check that fails: a result, not a failed run.
    r, _calls_made = _refresh(tmp_path / "two", f"nobody {code}", sudo_status=1)
    assert "[audit] done" in r.stdout and "did not run" not in r.stderr


def test_an_audit_that_crashes_or_saves_no_state_is_not_reported_as_done(tmp_path):
    # A traceback exits 1, like a check that fails; the state file tells them apart.
    code = _code(tmp_path)
    r, _calls_made = _refresh(tmp_path, f"nobody {code}", sudo_status=1, saved=1)
    assert "returned 0" in r.stdout and "[audit] done" not in r.stdout, r.stdout + r.stderr
    assert "the audit did not save its result, so the light still shows the old one" in r.stderr
    assert "did not run" not in r.stderr and "status 3" not in r.stderr


def test_an_audit_that_ran_in_full_but_saved_nothing_is_not_said_to_have_not_run(tmp_path):
    # Its chat post failed: it exits 0 and keeps the old state, so the next run tries again.
    r, _calls_made = _refresh(tmp_path, f"nobody {_code(tmp_path)}", saved=1)
    assert "returned 0" in r.stdout and "[audit] done" not in r.stdout, r.stdout + r.stderr
    assert "did not save its result" in r.stderr and "did not run" not in r.stderr


@pytest.mark.parametrize("bounded", [True, False])
def test_the_audit_run_is_bounded_where_the_timeout_command_exists(tmp_path, bounded):
    """The sudo here runs the owner's shell for real, and a `timeout` or the
    bare python answers for the audit. PATH holds only the test's own tools."""
    code, bin_ = _code(tmp_path), tmp_path / "only"
    bin_.mkdir()
    for tool in ("bash", "sh", "date"):
        (bin_ / tool).symlink_to(shutil.which(tool))
    _sh(bin_ / "sudo", 'case "$*" in *getmtime*) exit 0 ;; esac\nshift 3\nexec "$@"\n')
    if bounded:
        _sh(bin_ / "timeout", f'echo "$*" > {tmp_path}/timeout-args\nexit 124\n')
    r = subprocess.run([shutil.which("bash"), "-c", f'set -euo pipefail; . "{REFRESH}"; audit_refresh nobody {code}; echo "returned $?"'],
                       capture_output=True, text=True, env={"PATH": str(bin_)}, stdin=subprocess.DEVNULL)
    assert "returned 0" in r.stdout and "it can take a few minutes" in r.stdout.splitlines()[0], r.stdout + r.stderr
    if bounded:
        args = (tmp_path / "timeout-args").read_text().split()
        assert args[:4] == ["--foreground", "-k", "10", "300"] and args[-1] == f"{code}/scripts/boundary-audit.py"
        assert "the audit did not finish" in r.stderr and "[audit] done" not in r.stdout
    else:
        assert "[audit] done" in r.stdout and not r.stderr, r.stdout + r.stderr


def test_the_audit_refresh_skips_what_it_must_not_run(tmp_path):
    code = _code(tmp_path)
    for n, who in enumerate(("root", "''", "'a;b'")):
        r, calls = _refresh(tmp_path / f"who{n}", f"{who} {code}")
        assert calls == [] and "returned 0" in r.stdout, (who, r.stdout, r.stderr)
    r, calls = _refresh(tmp_path / "later", f"nobody {code}", env_extra={"EA_AUDIT_REFRESH": "later"})
    assert calls == [] and r.stdout.strip() == "returned 0"
    r, calls = _refresh(tmp_path / "missing", f"nobody {tmp_path / 'nowhere'}")
    assert calls == [] and "is missing" in r.stderr


# The arms of each step's dispatch that change what the audit checks (a rollback
# does too: it opens what the step closed) and the ones that must not run it.
DISPATCH = {
    "enable-graph-gate.sh": ('"")', "--enforce)", "--observe)", "--update)", "--rollback)"),
    "enable-resident-netpolicy.sh": ('""|--enable)', "--rollback)"),
    "pin-auth-dir.sh": ('""|--enable)', "--rollback)"),
    "macos/resident-netpolicy.sh": ('""|--enable)', "--rollback)"),
}


def test_each_step_runs_the_audit_on_its_success_paths_and_not_on_status_or_print():
    for name, arms in DISPATCH.items():
        text = (ROOT / "deploy" / name).read_text()
        case = text[text.rindex('AUDIT_AFTER=""\ncase'):]
        lines = case.splitlines()
        for arm in arms:
            line = next(ln for ln in lines if ln.strip().startswith(arm))
            at = lines.index(line)
            assert "AUDIT_AFTER=1" in "\n".join(lines[at:at + 2]), (name, arm)
        for arm in ("--status)", "--print)"):
            for line in lines:
                if line.strip().startswith(arm):
                    assert "AUDIT_AFTER" not in line, (name, arm)
        assert re.search(r'\[ "\$rc" (!= 0 \] \|\||= 0 \] &&)', case), name  # only after a step that ended well
    # One call per success path: harden ends two ways, mediation has enable and rollback.
    for name, calls in (("harden-permissions.sh", 2), ("enable-mail-mediation.sh", 2),
                        ("macos/install-services.sh", 1)):
        text = (ROOT / "deploy" / name).read_text()
        assert "audit-refresh.sh" in text, name
        assert len(re.findall(r'^\s+audit_refresh "\$', text, re.M)) == calls, name
    for name in ("ssh-deny-resident.sh", "deny-resident-cron.sh"):
        text = (ROOT / "deploy" / name).read_text()
        assert text.count("AUDIT_AFTER=1") >= 1 and 'audit_after_step "$CODE"' in text, name
        assert not re.search(r"--status\)[^\n]*AUDIT_AFTER", text), name
    gate = (ROOT / "deploy" / "enable-graph-gate.sh").read_text()
    assert "--sign-in)   AUDIT_AFTER=1; sign_in" in gate
    hide = (ROOT / "deploy" / "stage-proc-hidepid.sh").read_text()
    assert "--stage)    after=1; stage" in hide and "--rollback) after=1; rollback" in hide
    assert "--status)   status ;;" in hide
    # A helper root runs does not come from a checkout the resident could write.
    for name in ("enable-resident-netpolicy.sh", "macos/resident-netpolicy.sh"):
        assert "( trusted_repo )" in (ROOT / "deploy" / name).read_text(), name
    for name in ("pin-auth-dir.sh", "stage-proc-hidepid.sh", "ssh-deny-resident.sh", "deny-resident-cron.sh"):
        assert "audit_after_step(){" in (ROOT / "deploy" / name).read_text(), name
