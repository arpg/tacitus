"""A fake host: apply-host.sh copied into a tree of its own whose root scripts
are stubs that log and leave the marks the real ones leave, and fakes on
PATH for id, getent, runuser (runs the command as this user), sudo,
tailscale, crontab and uname. The real preprocessor/owner_trust.py plans
and confirms. Nothing runs as root and nothing outside tmp_path changes."""
import json
import re
import subprocess
import sys
from pathlib import Path

import host_tools

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "apply-host.sh"

WEB_URL = "https://host.tail0000.ts.net:8444/chat"
WEB_LOGIN = "owner@example.test"
TYPED = f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n"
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
    (code / "deploy" / "models.sh").write_bytes((ROOT / "deploy" / "models.sh").read_bytes())
    (code / "scripts").mkdir()
    (code / "scripts" / "boundary-audit.py").write_text("")  # the fake sudo answers for it
    (code / "preprocessor").mkdir()
    for name in ("owner_trust.py", "ea_config.py"):
        (code / "preprocessor" / name).write_bytes((ROOT / "preprocessor" / name).read_bytes())
    # The hosted models' record: the commands that change it, in the log.
    (code / "preprocessor" / "model_routing.py").write_text(
        f'import sys\nopen("{log}", "a").write("model_routing " + " ".join(sys.argv[1:]) + "\\n")\n')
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
        f'echo "ea-bot-token $*" >> {log}\nmkdir -p {bot}/.claude && echo "{{}}" > {bot}/.claude/.credentials.json\n')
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
    # Every path is one of the made-up home's own.
    for name in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME", "EA_HARNESS_FILE", "EA_MODELS_FILE"):
        env.pop(name, None)
    return code / "deploy" / "apply-host.sh", env, log, state, owner


def picked(owner: Path, models: str) -> None:
    """The answer install.sh writes down: claude, codex or "claude codex"."""
    (owner / ".local/share/ea-system/models").write_text(models + "\n")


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
