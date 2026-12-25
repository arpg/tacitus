"""A fake Mac: apply-host.sh and its macOS order copied into a tree of their
own whose root scripts are stubs that log and leave the marks the real ones
leave, and fakes on PATH for uname (Darwin), id, dscl, sudo, launchctl,
tailscale and crontab. The real preprocessor/owner_trust.py plans and
confirms. The owner is the user running the test, so the privilege drop to
the owner only execs. Nothing runs as root and nothing outside tmp_path
changes.
"""
import json
import os
import pwd
import sys
from pathlib import Path

import host_tools
from apply_host_fakes import _logged, _on_a_terminal, _sh, fake_tailscale

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "apply-host.sh"
MACOS = ROOT / "deploy" / "apply-host-macos.sh"
WEB_URL = "https://mac.tail0000.ts.net:8444/chat"
WEB_LOGIN = "owner@example.test"
TITLES = ["the service account", "the install overlay", "ea-bot's Claude login",
          "the web chat on your tailnet", "the hardened services", "mail mediation",
          "the cron lines"]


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
    (code / "deploy" / "models.sh").write_bytes((ROOT / "deploy" / "models.sh").read_bytes())
    sandbox_sh = code / "deploy" / "macos" / "mediator-sandbox.sh"
    sandbox_sh.write_bytes((ROOT / "deploy" / "macos" / "mediator-sandbox.sh").read_bytes())
    (code / "preprocessor").mkdir()
    for name in ("owner_trust.py", "ea_config.py"):
        (code / "preprocessor" / name).write_bytes((ROOT / "preprocessor" / name).read_bytes())
    # The hosted models' record: the commands that change it, in the log.
    (code / "preprocessor" / "model_routing.py").write_text(
        f'import sys\nopen("{log}", "a").write("model_routing " + " ".join(sys.argv[1:]) + "\\n")\n')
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
    # Every path is one of the made-up home's own.
    for name in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME", "EA_HARNESS_FILE", "EA_MODELS_FILE"):
        env.pop(name, None)
    return code / "deploy" / "apply-host.sh", env, log, state, owner


def _installed_mac(tmp_path):
    """A fake Mac with every root step done, as after a first install."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, f"{WEB_URL}\n8470\n{WEB_LOGIN}\nyes\n")
    assert rc == 0, out
    assert len(_logged(log)) == 8
    return script, env, log, state, owner
