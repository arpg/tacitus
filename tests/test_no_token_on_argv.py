#!/usr/bin/env python3
"""No hosted call puts a Claude token in an argument list. An argument
shows in the process list (`ps -axww` on a Mac, /proc/<pid>/cmdline on
Linux without hidepid) to every local account for as long as the run
lasts, and the sudo parent keeps it too. ea-bot's claude reads its login
from its own settings file, so the bot forwards none (#816): a copy of
CLAUDE_CODE_OAUTH_TOKEN in the bot's environment (a line in the owner's
bot.env or secrets.env, which the service loads whole) never reaches a
command line.

Each builder of a hosted call runs here with a made-up token in the
environment, and every argument list it builds is scanned for the value,
the variable's name and any token-shaped string. The values are made up;
no test reads a real token."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

NAME = "CLAUDE_CODE_OAUTH_TOKEN"
# Built here, so no token-shaped literal sits in the source.
TOKEN = "sk-" + "ant-oat01-" + "Made_Up-" * 8 + "AA"
# The shape of an Anthropic key or OAuth token.
TOKEN_SHAPED = re.compile(r"sk-ant-[A-Za-z0-9]+-[A-Za-z0-9_-]{16,}")


class _Done:
    returncode = 0
    stdout = '{"result": "ok", "total_cost_usd": 0.0}'
    stderr = ""


@pytest.fixture()
def built(monkeypatch):
    """Every argument list a subprocess call gets, with the token in this
    process's environment as the service would give it."""
    monkeypatch.setenv(NAME, TOKEN)
    monkeypatch.setenv("EA_CLAUDE_PROBE", "off")
    calls: list[list[str]] = []

    def fake_run(cmd, *a, **kw):
        calls.append([str(c) for c in cmd])
        return _Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _bad(cmd: list[str]) -> list[str]:
    return [a for a in cmd if TOKEN in a or NAME in a or TOKEN_SHAPED.search(a)]


def _assert_clean(cmds: list[list[str]], what: str) -> None:
    assert cmds, f"{what}: no command was built"
    for cmd in cmds:
        assert not _bad(cmd), f"{what}: a token on the command line"


def test_the_scan_finds_a_token_on_a_command_line():
    """The check itself: the old form (a sudo env with the token) fails."""
    old = ["sudo", "-n", "-u", "ea-bot", "env", "HOME=/home/ea-bot", f"{NAME}={TOKEN}", "/x/claude", "-p"]
    assert _bad(old)
    assert _bad(["env", "X=" + "sk-" + "ant-api03-" + "q" * 30])
    assert not _bad(["sudo", "-n", "-u", "ea-bot", "env", "HOME=/home/ea-bot", "/x/claude", "-p"])


@pytest.mark.parametrize("tools", ["", "Read"])
def test_the_judge_and_sample_calls(built, monkeypatch, tools):
    import mail_privacy
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    mail_privacy._run_claude("prompt", "haiku", tools)
    _assert_clean(built, f"mail_privacy._run_claude tools={tools!r}")


def test_the_tuning_reference_call(built, monkeypatch):
    import item_work
    import mail_privacy
    import mail_tuning
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    mail_tuning.run_claude("prompt", "haiku")
    _assert_clean(built, "mail_tuning.run_claude")


def test_the_hosted_text_calls_on_claude_and_on_codex(built, monkeypatch):
    import hosted_text
    import item_work
    import mail_privacy
    import mail_tagger
    monkeypatch.setattr(mail_privacy, "_claude_bin", lambda: "/x/claude")
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: "claude")
    monkeypatch.setattr(hosted_text, "is_base", lambda model: True)
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    mail_tagger.ask_model("prompt", "haiku")
    _assert_clean(built, "the tagger on Claude, as the owner")
    built.clear()
    hosted_text.run("briefing", "prompt", "haiku")
    _assert_clean(built, "hosted text on Claude, as the resident")
    built.clear()
    hosted_text.codex("prompt")
    _assert_clean(built, "hosted text on Codex, as the resident")


def test_a_chat_turn(built, monkeypatch):
    import bot_source
    bot_source.bind_private_state()
    from preprocessor.chatbot import claude_run
    for k, v in {"CLAUDE_BIN": "/x/claude", "EA_BOT_HOME": Path("/home/bot"),
                 "EA_DIR": Path("/home/bot/.ea"), "EA_BOT_SCRIPT_DIR": Path("/home/bot/ea-system"),
                 "EA_BOT_USER": "ea-bot", "SCRIPT_DIR": ROOT}.items():
        monkeypatch.setattr(claude_run, k, v)
    cmd = claude_run._sudo_claude_cmd(["-p", "--model", "haiku", "--strict-mcp-config"], run_id="r-1")
    _assert_clean([cmd], "a chat turn")


GATEWAY_TOKEN = "gw-made-up-" + "Tok3n-" * 6
GRAPH_SECRET = "graph-made-up-" + "S3cret-" * 5


def _clean_of(cmds: list[list[str]], values: list[str], what: str) -> None:
    assert cmds, f"{what}: no command was built"
    for cmd in cmds:
        for a in cmd:
            for v in values:
                assert v not in a, f"{what}: a secret value on the command line"


def _chat_module(monkeypatch):
    import bot_source
    bot_source.bind_private_state()
    from preprocessor.chatbot import claude_run
    for k, v in {"CLAUDE_BIN": "/x/claude", "EA_BOT_HOME": Path("/home/bot"),
                 "EA_DIR": Path("/home/bot/.ea"), "EA_BOT_SCRIPT_DIR": Path("/home/bot/ea-system"),
                 "EA_BOT_USER": "ea-bot", "SCRIPT_DIR": ROOT}.items():
        monkeypatch.setattr(claude_run, k, v)
    return claude_run


@pytest.fixture()
def gateway(monkeypatch):
    """The tool gateway with a made-up token and no write to a resident's
    tree; `copies` lists what would have been written there."""
    import tool_gateway
    copies: list[tuple[str, str]] = []
    monkeypatch.setattr(tool_gateway, "token", lambda create=True: GATEWAY_TOKEN)

    class _Rio:
        @staticmethod
        def read_text(path):
            return None

        @staticmethod
        def replace_text(path, text, mode=0o664):
            copies.append((str(path), text, mode))
            return True
    import resident_io
    from preprocessor import resident_io as resident_io_pkg
    for mod in (resident_io, resident_io_pkg):
        monkeypatch.setattr(mod, "read_text", _Rio.read_text)
        monkeypatch.setattr(mod, "replace_text", _Rio.replace_text)
    return copies


def test_an_arm_turn_signs_in_through_a_key_file_not_a_value(monkeypatch, gateway):
    import tool_gateway
    claude_run = _chat_module(monkeypatch)
    env = tool_gateway.lane_env(variant_name="slim")
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "ANTHROPIC_API_KEY" not in env
    assert gateway and gateway[0][1].strip() == GATEWAY_TOKEN and gateway[0][2] == 0o600
    cmd = claude_run._sudo_claude_cmd(["-p", "--model", "qwen+slim", "--bare"], run_id="r-1", extra_env=env)
    _clean_of([cmd], [GATEWAY_TOKEN], "an arm turn")
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings["apiKeyHelper"].startswith("cat ") and "tool-gateway.key" in settings["apiKeyHelper"]
    assert "ANTHROPIC_BASE_URL=http://127.0.0.1:3070" in cmd


def test_an_arm_backtest_turn_signs_in_through_a_key_file_not_a_value(monkeypatch, gateway):
    import arm_backtest as ab
    seen = []

    def runner(cmd, prompt):
        seen.append([str(c) for c in cmd])
        return 0, "", ""
    ab.run_arm("prompt", 1, runner=runner)
    _clean_of(seen, [GATEWAY_TOKEN], "an arm backtest turn")
    assert "--settings" in seen[0] and gateway


def test_a_legacy_posture_chat_turn_names_the_graph_secret_file_not_the_value(monkeypatch, gateway):
    claude_run = _chat_module(monkeypatch)
    monkeypatch.setenv("GRAPH_CLIENT_SECRET", GRAPH_SECRET)
    monkeypatch.setattr(claude_run, "_mediation_enabled", lambda: False)
    cmd = claude_run._sudo_claude_cmd(["-p", "--model", "haiku"], run_id="r-1")
    _clean_of([cmd], [GRAPH_SECRET, "GRAPH_CLIENT_SECRET="], "a legacy-posture chat turn")
    assert any(a.startswith("GRAPH_CLIENT_SECRET_FILE=") for a in cmd)
    assert gateway and gateway[0][1].strip() == GRAPH_SECRET and gateway[0][2] == 0o600


def test_the_resident_reads_the_graph_secret_from_its_file_and_an_owner_process_does_not(
        monkeypatch, tmp_path):
    import graph_client
    f = tmp_path / "secret"
    f.write_text(GRAPH_SECRET + "\n")
    monkeypatch.delenv("GRAPH_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("GRAPH_CLIENT_SECRET_FILE", str(f))
    monkeypatch.setattr(graph_client._owner_trust, "is_owner_process", lambda: False)
    assert graph_client._client_secret() == GRAPH_SECRET
    monkeypatch.setattr(graph_client._owner_trust, "is_owner_process", lambda: True)
    assert graph_client._client_secret() == ""


def test_an_antigravity_turn_and_the_clis_help_probe(built):
    import antigravity_turn
    import claude_cli
    _assert_clean([antigravity_turn._command(None, "r-1", "accept-edits", [], 60)], "an Antigravity turn")
    claude_cli._help_text("/x/claude", True)
    _assert_clean(built, "claude --help as ea-bot")


def test_no_owner_code_reads_the_token_to_pass_it_on():
    """Only claude_usage reads the name from its environment, for its own
    account's usage request (an HTTPS header in this process, never an
    argument)."""
    allowed = {"preprocessor/claude_usage.py"}
    read = re.compile(r"""(?:environ(?:\.get)?\s*[\[(]|getenv\s*\()\s*["']""" + NAME)
    files = [ROOT / "ea-chat-bot.py", *sorted((ROOT / "preprocessor").rglob("*.py")),
             *sorted((ROOT / "botcore").rglob("*.py")), *sorted((ROOT / "scripts").glob("*.py"))]
    bad = []
    for path in files:
        rel = str(path.relative_to(ROOT))
        if rel in allowed:
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if read.search(line):
                bad.append(f"{rel}:{n}")
    assert not bad, bad


# ── a plugin's own secrets (run-plugin.sh) ──────────────────────────────
#
# A plugin's .env.secrets lives in the resident's space. run-plugin.sh used
# to read it and put each KEY=VALUE on the `sudo -u ea-bot env ...` lines of
# the plugin's collector and its Claude run (#848). Now the resident's
# preprocessor/plugin_env.py reads the file and execs the command, and the
# command lines name the file and the names the owner's lock declares,
# never a value (#915). These tests run the two blocks of run-plugin.sh as
# they are, through bash, with a stub sudo that records each argument list
# and its environment and, as sudo does, waits for the command as its
# parent (so it stays in the process list), a stub claude that records its
# own and takes a snapshot of the process list while the whole chain runs,
# and made-up secrets.

PLUGIN_SECRET_NAME = "PLUGIN_PROBE_KEY_X9"
PLUGIN_SECRET = "plugin-made-up-" + "V4lue-" * 5
PLUGIN_QUOTED = "plugin-quoted-" + "Qv-" * 6
UNDECLARED_NAME = "UNDECLARED_PROBE_X9"
UNDECLARED = "undeclared-made-up-" + "Uv-" * 6
LEAK = "leak-made-up-" + "Lk-" * 6
RUN_PLUGIN = ROOT / "run-plugin.sh"
# Names a plugin's secrets never set: the shell's, the loader's and the C
# library's, the proxies' and certificates', an interpreter's, the Claude
# CLI's and Tacitus's own. The values are made up and inert.
DENIED_LINES = {
    "LD_PRELOAD": "/made/up/lib.so", "PYTHONPATH": "/made/up", "SHELLOPTS": "xtrace",
    "BASHOPTS": "extglob", "PS4": "made-up-prompt", "GCONV_PATH": "/made/up/gconv",
    "GLIBC_TUNABLES": "glibc.made.up=1", "HTTPS_PROXY": "http://127.0.0.1:9",
    "SSL_CERT_FILE": "/made/up/ca.pem", "REQUESTS_CA_BUNDLE": "/made/up/ca.pem",
    "NODE_EXTRA_CA_CERTS": "/made/up/ca.pem", "CLAUDE_CONFIG_DIR": "/made/up/claude",
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ENABLE_CLAUDEAI_MCP_SERVERS": "true",
    "EA_GRAPH_LANE": "foreground", "EA_PLUGIN_LEDGER": "read=all,write=own",
}
# The manifest the owner accepted, as the lock holds it. It declares two
# names a plugin's secrets never set; the runner passes neither.
LOCKED_V2 = {"manifest_version": 2, "name": "demo",
             "capabilities": {"secrets": [PLUGIN_SECRET_NAME, "PLUGIN_QUOTED_X9",
                                          "HTTPS_PROXY", "EA_GRAPH_LANE"]}}

PLUGIN_SUDO = """#!/bin/sh
# Records the call (each argument ended by a NUL, the call by a record
# separator), its environment and its folder, then runs the command as
# this user and waits for it, as sudo does: the call stays in the process
# list for the command's length.
for a in "$@"; do printf '%s\\000' "$a"; done >> "$SUDO_ARGV"
printf '\\036' >> "$SUDO_ARGV"
env >> "$SUDO_ENV"
pwd >> "$SUDO_CWD"
while [ $# -gt 0 ]; do
    case "$1" in
        -n) shift ;;
        -u) shift 2 ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
"$@"
exit $?
"""

PLUGIN_CLAUDE = """#!/bin/sh
# The model run's claude: records its arguments and environment, takes the
# process list while every process of the run is alive, and ends with a
# result event.
for a in "$@"; do printf '%s\\n' "$a"; done > "{out}/claude-argv"
env > "{out}/claude-env"
if command -v ps >/dev/null 2>&1; then
    ps -A -ww -o command= > "{out}/ps-model" 2>/dev/null || echo no-ps > "{out}/ps-model"
else
    echo no-ps > "{out}/ps-model"
fi
echo '{{"type": "result", "result": ":sparkles: the digest", "total_cost_usd": 0}}'
"""

PLUGIN_COLLECT = """import json, os, subprocess, sys
try:
    snap = subprocess.run(["ps", "-A", "-ww", "-o", "command="], capture_output=True,
                          text=True, timeout=30).stdout
except (OSError, subprocess.SubprocessError):
    snap = "no-ps"
open({ps!r}, "w").write(snap or "no-ps")
open({env!r}, "w").write(json.dumps(dict(os.environ, STDIN_READ=sys.stdin.read())))
print(json.dumps({{"should_post": True}}))
"""


def _plugin_owner_python(real: str) -> str:
    """The owner's python3 for the model block: the work record is off, the
    cost logger records its environment and passes the post on, and any
    other call (plugin_env.py mode, scripts/run-bounded.py where no
    `timeout` exists) runs the real interpreter."""
    return ("#!/bin/sh\n"
            'case "$*" in\n'
            "  *item_work*) exit 1 ;;\n"
            '  *log_claude_cost.py*) env > "$OWNER_LOGGER_ENV"; out=$(cat)\n'
            '    case "$out" in *\'"type": "result"\'*) printf \'%s\\n\' ":sparkles: the digest"; exit 0 ;; esac\n'
            "    exit 1 ;;\n"
            "esac\n"
            f'exec "{real}" "$@"\n')


def _plugin_block(start: str, end: str) -> str:
    src = RUN_PLUGIN.read_text()
    i = src.index(start)
    return src[i:src.index(end, i)]


def _plugin_model_block() -> str:
    m = re.search(r'\nset \+e\n# The work record \(preprocessor/item_work\.py.*?\n'
                  r'    log "Claude invocation failed \(rc=\$rc\)\."\n    exit "\$rc"\nfi\n',
                  RUN_PLUGIN.read_text(), re.S)
    assert m, "the model run block is gone from run-plugin.sh"
    return m.group(0)


def _run_a_plugin(tmp_path: Path, *, resident_tree: Path = ROOT, manifest: dict | None = None,
                  locked: str = "1", leak: bool = False, check: int | None = None) -> dict:
    """run-plugin.sh's collect step and its model run, through bash, with
    made-up secrets in the plugin's .env.secrets and `manifest` as the one
    the run acts on. `leak` puts a made-up value on the collector's sudo
    line, as the runner did before, to show the snapshot would see it.
    With `check`, the runner's own refusal of a plugin the lock does not
    hold runs first, and the check of the owner's lock answers with that
    exit code. Returns what each part recorded; for a run the refusal
    ended, its exit code, its log and whether any step ran."""
    import shlex
    import host_tools
    out = tmp_path / "out"
    out.mkdir()
    bot_home = tmp_path / "bot-home"
    plugin = bot_home / ".ea" / "plugins" / "demo"
    (plugin / "state").mkdir(parents=True)
    (bot_home / ".local" / "bin").mkdir(parents=True)
    claude = bot_home / ".local" / "bin" / "claude"
    claude.write_text(PLUGIN_CLAUDE.format(out=out))
    claude.chmod(0o755)
    (plugin / "collect.py").write_text(PLUGIN_COLLECT.format(ps=str(out / "ps-collect"),
                                                             env=str(out / "collect-env.json")))
    (plugin / ".env.secrets").write_text(
        f"{PLUGIN_SECRET_NAME}={PLUGIN_SECRET}\n"
        f'export PLUGIN_QUOTED_X9="{PLUGIN_QUOTED}"\n'
        f"{UNDECLARED_NAME}={UNDECLARED}\n"
        + "".join(f"{k}={v}\n" for k, v in DENIED_LINES.items()))
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, body in (("sudo", PLUGIN_SUDO), ("python3-owner", _plugin_owner_python(sys.executable))):
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    log_file = tmp_path / "plugin.log"
    q = shlex.quote
    prelude = (
        "set -euo pipefail\n"
        f"PYTHON3={q(str(tools / 'python3-owner'))}\nSCRIPT_DIR={q(str(ROOT))}\n"
        f"OWNER_IO={q(str(ROOT / 'scripts' / 'owner-io.sh'))}\nEA_DIR={q(str(bot_home / '.ea'))}\n"
        f"EA_BOT_HOME={q(str(bot_home))}\nEA_BOT_SCRIPT_DIR={q(str(resident_tree))}\n"
        f"EA_BOT_PLUGIN_DIR={q(str(plugin))}\nEA_BOT_PLUGIN_STATE={q(str(plugin / 'state'))}\n"
        f"EA_BOT_COLLECT_OUT={q(str(plugin / 'state' / 'last-collect.json'))}\n"
        f"EA_BOT_PYTHON3={q(sys.executable)}\nPLUGIN_NAME=demo\nCHANNEL_KEY=demo\n"
        "PLUGIN_RUN_ID=cron-plugin-demo-20261120-090000\nLEDGER_SCOPE=read=own,write=none\n"
        f"LOCKED={locked}\nMANIFEST_JSON={q(json.dumps(manifest if manifest is not None else LOCKED_V2))}\n"
        f"LOG_FILE={q(str(log_file))}\nLOG_DIR={q(str(tmp_path))}\nCOLLECT_EXTRA_ARGS=()\n"
        'log() { echo "[t] $*" >> "$LOG_FILE"; }\n'
        + next(ln for ln in RUN_PLUGIN.read_text().splitlines() if ln.startswith("sudo() {")) + "\n")
    model_prelude = (
        'PROMPT="Begin now."\nTIMEOUT=60\nMODEL=sonnet\nALLOWED_TOOLS=Read\n'
        "DISALLOWED_TOOLS=WebFetch\nCLAUDE_FLAGS=()\nMCP_ENV=(ENABLE_CLAUDEAI_MCP_SERVERS=false)\n"
        "MCP_FLAGS=(--strict-mcp-config)\n")
    refusal = ""
    if check is not None:
        answer = tools / "lock-check"
        answer.write_text(f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> {q(str(out / 'check-argv'))}\n"
                          f"echo 'a made-up note from the check'\nexit {int(check)}\n")
        answer.chmod(0o755)
        refusal = (
            'read_manifest_field() { "$EA_BOT_PYTHON3" -c \'import json, sys\n'
            'print(json.loads(sys.argv[1]).get(sys.argv[2], ""))\' "$MANIFEST_JSON" "$1"; }\n'
            f"OWNER_PYTHON3=$PYTHON3\nPYTHON3={q(str(answer))}\n"
            + _plugin_block("# A v1 plugin the owner never adopted under the lock", "# ------")
            + "PYTHON3=$OWNER_PYTHON3\n")
        assert 'unadopted-v1' in refusal and "exit 0" in refusal
    collect = _plugin_block('log "Running collect.py..."', "COLLECT_SIZE=")
    if leak:
        collect = collect.replace('    "${ENV_FILE_EXEC[@]}" \\\n',
                                  f'    PROBE_LEAK={LEAK} \\\n    "${{ENV_FILE_EXEC[@]}}" \\\n', 1)
        assert LEAK in collect
    script = (prelude + refusal + collect + model_prelude + _plugin_model_block()
              + 'printf "OUT<%s>" "$CLAUDE_OUTPUT"\n')
    env = {"PATH": host_tools.stub_path(tools), "HOME": str(tmp_path),
           "SUDO_ARGV": str(out / "sudo-argv"), "SUDO_ENV": str(out / "sudo-env"),
           "SUDO_CWD": str(out / "sudo-cwd"), "OWNER_LOGGER_ENV": str(out / "logger-env")}
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=180,
                       cwd=str(tmp_path))
    if check is not None and "OUT<" not in r.stdout:
        return {"returncode": r.returncode, "log": log_file.read_text() if log_file.exists() else "",
                "asked": (out / "check-argv").read_text() if (out / "check-argv").exists() else "",
                "ran": sorted(f.name for f in out.iterdir() if f.name != "check-argv")}
    assert r.returncode == 0 and "OUT<:sparkles: the digest>" in r.stdout, (
        r.stdout[-600:], r.stderr[-800:], log_file.read_text()[-800:] if log_file.exists() else "")
    calls = [c.split("\0")[:-1] for c in (out / "sudo-argv").read_text().split("\x1e") if c]
    return {"calls": calls, "sudo_env": (out / "sudo-env").read_text(),
            "sudo_cwd": (out / "sudo-cwd").read_text().split("\n")[:-1],
            "collect_env": json.loads((out / "collect-env.json").read_text()),
            "claude_env": dict(ln.split("=", 1) for ln in (out / "claude-env").read_text().splitlines()
                               if "=" in ln),
            "claude_argv": (out / "claude-argv").read_text(),
            "logger_env": (out / "logger-env").read_text(),
            "ps": {"collect": (out / "ps-collect").read_text(), "model": (out / "ps-model").read_text()},
            "log": log_file.read_text()}


def _plugin_runs(calls: list[list[str]]) -> list[list[str]]:
    """The two sudo calls that start the plugin's own commands (the rest
    are owner-io.sh's reads and writes as the resident)."""
    return [c for c in calls if "run" in c and any(a == "env" for a in c)
            and any(a.endswith("plugin_env.py") or a == "-" for a in c)]


def _no_denied_name_from_the_file(env: dict, runner: dict) -> None:
    for name, value in DENIED_LINES.items():
        assert env.get(name) != value, f"{name} came from the plugin's secrets"
        if name in runner:
            assert env.get(name) == runner[name], f"{name}: the runner's value did not hold"


def test_a_plugins_declared_secrets_reach_its_commands_and_no_argument_list(tmp_path):
    got = _run_a_plugin(tmp_path)
    # The names the owner's lock declares reach the collector and the model
    # run; a name it does not declare, and every name on the deny list, do
    # not, and the runner's own settings hold.
    for env in (got["collect_env"], got["claude_env"]):
        assert env[PLUGIN_SECRET_NAME] == PLUGIN_SECRET and env["PLUGIN_QUOTED_X9"] == PLUGIN_QUOTED
        assert UNDECLARED_NAME not in env
    _no_denied_name_from_the_file(got["collect_env"], {
        "EA_GRAPH_LANE": "background", "EA_PLUGIN_LEDGER": "read=own,write=none",
        "PYTHONPATH": f"{ROOT}/preprocessor:{ROOT}"})
    _no_denied_name_from_the_file(got["claude_env"], {
        "EA_GRAPH_LANE": "background", "EA_PLUGIN_LEDGER": "read=own,write=none",
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false"})
    assert got["collect_env"]["EA_PLUGIN_NAME"] == "demo" and got["collect_env"]["STDIN_READ"] == ""
    # The run log names each skipped name, never a value.
    assert UNDECLARED_NAME in got["log"] and "does not declare" in got["log"]
    assert "SHELLOPTS" in got["log"] and "CLAUDE_CONFIG_DIR" in got["log"]
    for value in (PLUGIN_SECRET, PLUGIN_QUOTED, UNDECLARED, *DENIED_LINES.values()):
        assert value not in got["log"]
    # The two plugin commands went through the helper with the file's path
    # and the declared names, the denied ones left out.
    runs = _plugin_runs(got["calls"])
    assert len(runs) == 2, got["calls"]
    for cmd in runs:
        assert str(tmp_path / "bot-home" / ".ea" / "plugins" / "demo" / ".env.secrets") in cmd
        assert cmd[cmd.index("--names") + 1] == f"{PLUGIN_SECRET_NAME},PLUGIN_QUOTED_X9"
        assert "-I" in cmd and "-S" in cmd
    # Every hop starts from /, which the assistant's account can read (on a
    # Mac a Python started in the owner's directory stops at its first
    # import), never from the directory the runner was started in.
    assert got["sudo_cwd"] and set(got["sudo_cwd"]) == {"/"}, got["sudo_cwd"]
    # No argument list holds a value, or a name the plugin did not declare.
    for cmd in got["calls"] + [got["claude_argv"].splitlines()]:
        for a in cmd:
            for bad in (PLUGIN_SECRET, PLUGIN_QUOTED, UNDECLARED, UNDECLARED_NAME):
                assert bad not in a, "a plugin's secret on a command line"
    # No owner process holds a value: not sudo's environment, not the cost
    # logger's (an owner process reads nothing of the file).
    for owner_env in (got["sudo_env"], got["logger_env"]):
        assert PLUGIN_SECRET not in owner_env and UNDECLARED not in owner_env


def test_the_process_list_never_shows_a_plugins_secret(tmp_path):
    """The live check, on Linux and on a Mac: while the collector runs and
    while the model runs, every process's arguments (what any local
    account reads) hold no value."""
    got = _run_a_plugin(tmp_path)
    running = {"collect": str(tmp_path / "bot-home" / ".ea" / "plugins" / "demo" / "collect.py"),
               "model": str(tmp_path / "bot-home" / ".local" / "bin" / "claude")}
    seen = 0
    for when, snap in got["ps"].items():
        if snap.strip() == "no-ps":
            continue
        seen += 1
        assert running[when] in snap, f"{when}: the snapshot missed the run"
        assert "--names" in snap, f"{when}: the snapshot missed the sudo line"
        for bad in (PLUGIN_SECRET, PLUGIN_QUOTED, UNDECLARED, UNDECLARED_NAME):
            assert bad not in snap, f"{when}: a plugin's secret in the process list"
    if not seen:
        pytest.skip("no ps on this host")


def test_the_collectors_snapshot_would_see_a_value_on_its_sudo_line(tmp_path):
    """The check itself: with a value put on the collector's sudo line, as
    the runner did before, the snapshot taken while the collector runs
    holds it, since sudo (and the stub) waits for the command as its
    parent."""
    got = _run_a_plugin(tmp_path, leak=True)
    if got["ps"]["collect"].strip() == "no-ps":
        pytest.skip("no ps on this host")
    assert LEAK in got["ps"]["collect"]


def test_an_adopted_v1_plugin_that_declares_none_loads_what_passes_the_deny_list_and_says_so(tmp_path):
    """A v1 plugin adopted before its format could declare secrets has no
    declaration in the lock. It loads every name that passes the checks,
    never a denied one, and the log names them."""
    got = _run_a_plugin(tmp_path, locked="1", manifest={"manifest_version": 1, "name": "demo",
                                                         "enabled": True})
    for env in (got["collect_env"], got["claude_env"]):
        assert env[PLUGIN_SECRET_NAME] == PLUGIN_SECRET and env[UNDECLARED_NAME] == UNDECLARED
    _no_denied_name_from_the_file(got["collect_env"], {"EA_GRAPH_LANE": "background"})
    _no_denied_name_from_the_file(got["claude_env"], {"ENABLE_CLAUDEAI_MCP_SERVERS": "false"})
    assert "loaded with no declaration" in got["log"] and UNDECLARED_NAME in got["log"]
    for cmd in _plugin_runs(got["calls"]):
        assert "--undeclared" in cmd and "--names" not in cmd


V1_UNLOCKED = {"name": "demo", "enabled": True, "secrets": [PLUGIN_SECRET_NAME]}


def test_a_run_that_cannot_read_the_owners_lock_loads_what_passes_the_deny_list(tmp_path):
    """LOCKED=0 and the check answers "cannot tell" (exit 4): the one way
    a plugin the lock does not name runs. No owner-held declaration can
    exist, so every name that passes the checks loads, never a denied
    one, and the log names them."""
    got = _run_a_plugin(tmp_path, locked="0", manifest=V1_UNLOCKED, check=4)
    assert "ran" not in got, got
    for env in (got["collect_env"], got["claude_env"]):
        assert env[PLUGIN_SECRET_NAME] == PLUGIN_SECRET and env[UNDECLARED_NAME] == UNDECLARED
    _no_denied_name_from_the_file(got["collect_env"], {"EA_GRAPH_LANE": "background"})
    assert "loaded with no declaration" in got["log"] and UNDECLARED_NAME in got["log"]
    assert "REFUSED" not in got["log"]
    for cmd in _plugin_runs(got["calls"]):
        assert "--undeclared" in cmd and "--names" not in cmd


@pytest.mark.parametrize("answer, code, said", [
    (3, 0, "REFUSED: a made-up note from the check"),
    (0, 1, "REFUSED: the check of the owner's plugin lock gave no answer (exit 0)"),
    (1, 1, "REFUSED: the check of the owner's plugin lock gave no answer (exit 1)"),
    (127, 1, "REFUSED: the check of the owner's plugin lock gave no answer (exit 127)"),
])
def test_a_plugin_the_lock_does_not_hold_runs_no_step_on_any_other_answer(tmp_path, answer, code, said):
    """The check says the owner never adopted it (exit 3), or gives no
    answer: the run ends there. No collector, no model run, and no secret
    of the plugin's file is read."""
    got = _run_a_plugin(tmp_path, locked="0", manifest=V1_UNLOCKED, check=answer)
    assert got["returncode"] == code and said in got["log"], got
    assert got["ran"] == [], got
    assert "unadopted-v1 --plugin demo --alert" in got["asked"]
    assert "Running collect.py" not in got["log"]


def test_a_locked_plugin_is_not_asked_about(tmp_path):
    got = _run_a_plugin(tmp_path, check=3)
    assert "ran" not in got and "REFUSED" not in got["log"]


def test_which_names_a_run_may_load_by_format_and_lock():
    """plugin_env.mode: the lock's declaration decides for an adopted
    plugin; None (any allowed name) only where no declaration can exist."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("plugin_env_mode", ROOT / "preprocessor" / "plugin_env.py")
    pe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pe)
    declares = {"manifest_version": 1, "name": "demo", "capabilities": {"secrets": ["MADE_UP_KEY"]}}
    assert pe.mode(declares, True) == ["MADE_UP_KEY"]
    assert pe.mode({"manifest_version": 1, "name": "demo"}, True) is None
    assert pe.mode({"manifest_version": 2, "name": "demo", "capabilities": {"secrets": []}}, True) == []
    assert pe.mode({"manifest_version": 2, "name": "demo", "capabilities": {"secrets": []}}, False) == []
    # a run that cannot read the owner's lock: no owner-held declaration
    assert pe.mode(declares, False) is None
    # run-plugin.sh refuses a v1 plugin the owner never adopted before it asks for the mode
    src = (ROOT / "run-plugin.sh").read_text()
    assert src.index("plugin_registry.py\" unadopted-v1") < src.index("plugin_env.py\" mode \"$LOCKED\"")


def test_an_adopted_v1_plugin_that_declares_its_secrets_loads_only_those(tmp_path):
    got = _run_a_plugin(tmp_path, manifest={"manifest_version": 1, "name": "demo",
                                            "capabilities": {"secrets": [PLUGIN_SECRET_NAME]}})
    for env in (got["collect_env"], got["claude_env"]):
        assert env[PLUGIN_SECRET_NAME] == PLUGIN_SECRET
        assert "PLUGIN_QUOTED_X9" not in env and UNDECLARED_NAME not in env


def test_a_v2_plugin_that_declares_none_loads_none(tmp_path):
    got = _run_a_plugin(tmp_path, manifest={"manifest_version": 2, "name": "demo",
                                            "capabilities": {"secrets": []}})
    for env in (got["collect_env"], got["claude_env"]):
        assert PLUGIN_SECRET_NAME not in env and UNDECLARED_NAME not in env
    for cmd in _plugin_runs(got["calls"]):
        assert cmd[cmd.index("--names") + 1] == ""


def test_a_resident_tree_without_the_helper_gets_its_text_on_stdin(tmp_path):
    """Where the resident's copy of the code lacks the helper (a tree the
    deploy has not reached yet), its program text from run-plugin.sh's own
    tree goes on its standard input, so the sudo line (which sudo logs)
    stays short; the command then reads nothing from it."""
    got = _run_a_plugin(tmp_path, resident_tree=tmp_path / "old-tree")
    assert got["collect_env"][PLUGIN_SECRET_NAME] == PLUGIN_SECRET
    assert got["claude_env"][PLUGIN_SECRET_NAME] == PLUGIN_SECRET
    assert got["collect_env"]["STDIN_READ"] == ""
    runs = _plugin_runs(got["calls"])
    assert len(runs) == 2
    for cmd in runs:
        assert cmd[cmd.index("-S") + 1] == "-"
        assert not [a for a in cmd if "def main(" in a or "DENIED = re.compile" in a], \
            "program text on the sudo line"
    for cmd in got["calls"]:
        assert not [a for a in cmd if PLUGIN_SECRET in a or UNDECLARED_NAME in a]


def test_the_runner_never_reads_the_plugins_secrets_itself():
    src = "\n".join(ln for ln in RUN_PLUGIN.read_text().splitlines() if not ln.lstrip().startswith("#"))
    assert ".env.secrets" in src and '"$OWNER_IO" kv' not in src and "PLUGIN_SECRETS_ENV" not in src
    assert src.count('"${ENV_FILE_EXEC[@]}"') == 2 and src.count('< "$ENV_FILE_STDIN"') == 2
    assert " -c " not in src[src.index("ENV_FILE_EXEC=("):src.index("ENV_FILE_STDIN=", src.index("ENV_FILE_EXEC=("))]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
