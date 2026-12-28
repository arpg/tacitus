#!/usr/bin/env python3
"""A scheduled plugin run inherits core policy (docs/plugins.md, run-plugin.sh).

  * its run id makes it a scheduled lane: the draft gate's refusals, the
    mediator's keep rules and the close policy read it as one;
  * it gets no preferences.py grant;
  * the plugin ledger helper's reads and writes follow the ledger access the
    run's accepted manifest grants, passed by run-plugin.sh;
  * a timed-out model run says it timed out.

The shell parts run run-plugin.sh's own lines through bash with fakes on
PATH, the way tests/test_run_agent_stale_age.py runs run-agent.sh.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from unittest.mock import patch

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT))

RUN_PLUGIN = ROOT / "run-plugin.sh"


def _src() -> str:
    return RUN_PLUGIN.read_text()


def _code() -> str:
    return "\n".join(ln for ln in _src().splitlines() if not ln.lstrip().startswith("#"))


# ── the assistant's Python ─────────────────────────────────────────────

def _python_and_paths(tmp_path, system: str, venv: str = "") -> list[str]:
    """[the collector's python3, its PATH, the model's PATH] as the script's
    own lines make them, with a helper that names a folder."""
    base = tmp_path / f"{system}{len(venv)}"
    home, tree, fake = base / "home", base / "tree", base / "bin"
    for d in (home, tree / "preprocessor", fake):
        d.mkdir(parents=True)
    (tree / "preprocessor" / "resident_python.py").write_text(
        "import sys\nassert sys.argv[1:] == ['--installed'] and sys.flags.isolated\nprint('/made/up/bin')\n")
    (fake / "uname").write_text(f"#!/bin/sh\necho {system}\n")
    (fake / "uname").chmod(0o755)
    if venv:
        (home / venv).parent.mkdir(parents=True)
        (home / venv).symlink_to(sys.executable)
    src = _src()
    start = src.index('PY_DIR=""\n')
    choose = src[start:src.index("\nfi\n", src.index('EA_BOT_PYTHON3="/usr/bin/python3"')) + 4]
    paths = re.findall(r'^    PATH=(".*") \\$', src, re.M)
    assert len(paths) == 2
    script = "set -euo pipefail\n" + choose + 'echo "$EA_BOT_PYTHON3"\n' + "".join(f"echo {p}\n" for p in paths)
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                       env={"PATH": host_tools.stub_path(fake, base="/usr/bin:/bin"), "PYTHON3": sys.executable,
                            "SCRIPT_DIR": str(tree), "EA_BOT_HOME": str(home), "EA_BOT_SCRIPT_DIR": str(tree),
                            "EA_DIR": str(home / ".ea"), "EA_PRIVATE_DIR": str(base / "private")})
    assert r.returncode == 0, r.stderr
    return r.stdout.replace(str(home), "~").splitlines()


def test_on_a_mac_a_plugin_runs_on_the_python_setup_filled(tmp_path):
    """Apple's /usr/bin/python3 is 3.9, which runs none of the tools."""
    system = "/usr/local/bin:/usr/bin:/bin"
    paths = [f"/made/up/bin:{system}", f"~/.local/bin:/made/up/bin:{system}"]
    assert _python_and_paths(tmp_path, "Darwin") == ["/made/up/bin/python3", *paths]
    # an environment of the assistant's own still comes first
    own = ".local/venv/bin/python3"
    assert _python_and_paths(tmp_path, "Darwin", own) == [f"~/{own}", *paths]
    assert _python_and_paths(tmp_path, "Linux") == ["/usr/bin/python3", system, f"~/.local/bin:{system}"]


# ── a timed-out run ───────────────────────────────────────────────────

def _model_run_block() -> str:
    """From the `set +e` before the model run to the end of its failure
    branch, as run-plugin.sh has them."""
    m = re.search(r'\nset \+e\n# The work record \(preprocessor/item_work\.py.*?\n'
                  r'    log "Claude invocation failed \(rc=\$rc\)\."\n    exit "\$rc"\nfi\n'
                  r'rm -f "\$LOG_DIR/\.model-failed-said"\n',
                  _src(), re.S)
    assert m, "the model run block is gone from run-plugin.sh"
    return m.group(0)


FAKE_PYTHON = r"""#!/bin/sh
case "$1" in
  -c)
    case "$2" in
      *item_work*) exit 1 ;;
      *chat_alerts*) printf '%s\n' "$POST_TEXT" >> "$POSTS"; exit 0 ;;
    esac
    exit 0 ;;
  *hosted_failure.py) cat > /dev/null; printf '%s' "$ENDED"; exit 0 ;;
  *log_claude_cost.py)
    out=$(cat)
    case "$out" in
      *'"type": "result"'*) printf '%s\n' ":sparkles: the digest"; exit 0 ;;
    esac
    exit 1 ;;
esac
exit 0
"""


def _run_model_block(tmp_path, *, timeout_sh: str, sudo_sh: str, seconds: int = 600,
                     python_sh: str = FAKE_PYTHON, base: str = "/usr/bin:/bin"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, body in (("python3", python_sh), ("timeout", timeout_sh), ("sudo", sudo_sh)):
        if body is None:
            continue
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    posts = tmp_path / "posts.txt"
    prelude = textwrap.dedent(f"""\
        set -euo pipefail
        log() {{ echo "LOG $*"; }}
        PYTHON3="{bin_dir}/python3"
        SCRIPT_DIR="{tmp_path}/tree"
        LOG_DIR="{tmp_path}"
        LOG_FILE="{tmp_path}/run.log"
        PROMPT="Begin now."
        TIMEOUT={seconds}
        EA_BOT_HOME="{tmp_path}"
        EA_DIR="{tmp_path}/ea"
        PLUGIN_NAME=demo-notes
        EA_BOT_PLUGIN_DIR="{tmp_path}/plugin"
        PLUGIN_RUN_ID=cron-plugin-demo-notes-20261120-090000
        LEDGER_SCOPE=read=own,write=own
        ENV_FILE_EXEC=(python3 -I -S plugin_env.py run "{tmp_path}/plugin/.env.secrets" --names "" --)
        ENV_FILE_STDIN=/dev/null
        MCP_ENV=()
        CLAUDE_FLAGS=()
        MCP_FLAGS=()
        MODEL=sonnet
        ALLOWED_TOOLS=Read
        DISALLOWED_TOOLS=WebFetch
        CHANNEL_KEY=ea
        """)
    script = prelude + _model_run_block() + '\nprintf "OUT<%s>" "$CLAUDE_OUTPUT"\n'
    env = {"PATH": host_tools.stub_path(bin_dir, base=base), "POSTS": str(posts),
           "SUDO_ARGS": str(tmp_path / "sudo-args.txt"), "ENDED": ":warning: Claude is at its limit. Wait."}
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)
    return r, (posts.read_text() if posts.exists() else "")


RESULT_LINE = '{"type": "result", "result": ":sparkles: the digest"}'


def test_a_timed_out_run_says_it_timed_out(tmp_path):
    """The model is cut off before its result event, so the cost logger at
    the end of the pipe exits 1; the run's status is still the timeout's."""
    r, posts = _run_model_block(tmp_path, timeout_sh="#!/bin/sh\nexit 124\n", sudo_sh=None)
    assert r.returncode == 124, r.stdout + r.stderr
    assert "TIMED OUT after 600s" in r.stdout
    assert "timed out" in posts and "demo-notes" in posts


def test_on_a_host_with_no_timeout_the_stand_in_bounds_the_run(tmp_path):
    """macOS ships no `timeout`, so every plugin's model run ended 127 there
    (command not found). With none on PATH the block takes
    scripts/run-bounded.py, whose 124 says the same as timeout's."""
    tree = tmp_path / "tree" / "scripts"
    tree.mkdir(parents=True)
    (tree / "run-bounded.py").write_bytes((ROOT / "scripts" / "run-bounded.py").read_bytes())
    tools = tmp_path / "tools"   # the host's sleep and shells, and no timeout
    tools.mkdir()
    for name in ("sh", "bash", "sleep", "cat", "tee"):
        tools.joinpath(name).symlink_to(shutil.which(name, path="/usr/bin:/bin"))
    real = sys.executable
    fake_python = FAKE_PYTHON.replace('case "$1" in\n', f'case "$1" in\n  *run-bounded.py) exec {real} "$@" ;;\n', 1)
    r, posts = _run_model_block(tmp_path, timeout_sh=None, seconds=1, python_sh=fake_python,
                                sudo_sh="#!/bin/sh\nexec sleep 20\n", base=str(tools))
    assert r.returncode == 124, r.stdout + r.stderr
    assert "TIMED OUT after 1s" in r.stdout and "timed out" in posts
    assert "command not found" not in r.stderr


def test_a_run_cut_off_by_the_real_timeout_says_so(tmp_path):
    if not shutil.which("timeout"):
        pytest.skip("no coreutils timeout on this host")
    r, posts = _run_model_block(tmp_path, timeout_sh=None, seconds=1,
                                sudo_sh="#!/bin/sh\nexec sleep 20\n")
    assert r.returncode == 124, r.stdout + r.stderr
    assert "TIMED OUT after 1s" in r.stdout and "timed out" in posts


def test_a_finished_run_keeps_its_post_and_a_failed_one_its_own_status(tmp_path):
    passthrough = '#!/bin/sh\nshift\nexec "$@"\n'
    r, posts = _run_model_block(tmp_path / "ok", timeout_sh=passthrough,
                                sudo_sh='#!/bin/sh\nprintf "%s\\n" "$@" > "$SUDO_ARGS"\n'
                                        f"echo '{RESULT_LINE}'\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OUT<:sparkles: the digest>" in r.stdout and posts == ""
    # The model run is a scheduled lane held to the run's ledger access.
    args = (tmp_path / "ok" / "sudo-args.txt").read_text().splitlines()
    assert "EA_RUN_ID=cron-plugin-demo-notes-20261120-090000" in args
    assert "EA_PLUGIN_LEDGER=read=own,write=own" in args
    assert not [a for a in args if a.startswith("EA_PLUGIN_LEDGER_MODE=")]
    # The model failed (no result event): its own status, not the logger's.
    r, posts = _run_model_block(tmp_path / "fail", timeout_sh=passthrough,
                                sudo_sh="#!/bin/sh\necho 'not json'\nexit 3\n")
    assert r.returncode == 3 and "Claude invocation failed (rc=3)" in r.stdout
    # The model exited 0 with no result event: the logger's failure stands.
    r, posts = _run_model_block(tmp_path / "noresult", timeout_sh=passthrough,
                                sudo_sh="#!/bin/sh\necho '{}'\n")
    assert r.returncode == 1 and "Claude invocation failed (rc=1)" in r.stdout


def test_a_run_that_did_not_finish_says_why_once_a_day(tmp_path):
    passthrough = '#!/bin/sh\nshift\nexec "$@"\n'
    bad, good = "#!/bin/sh\necho 'not json'\nexit 3\n", f"#!/bin/sh\necho '{RESULT_LINE}'\n"
    line = ":warning: *plugin:demo-notes did not finish.* Claude is at its limit. Wait.\n"
    r, posts = _run_model_block(tmp_path, timeout_sh=passthrough, sudo_sh=bad)
    assert r.returncode == 3 and posts == line, r.stdout + r.stderr
    r, posts = _run_model_block(tmp_path, timeout_sh=passthrough, sudo_sh=bad)
    assert r.returncode == 3 and posts == line, "one line a day"
    r, posts = _run_model_block(tmp_path, timeout_sh=passthrough, sudo_sh=good)
    assert r.returncode == 0 and posts == line
    r, posts = _run_model_block(tmp_path, timeout_sh=passthrough, sudo_sh=bad)
    assert r.returncode == 3 and posts == line * 2, "a good run ended the first trouble"


# ── a post Claude writes, on a computer without Claude ─────────────────

def _needs_block() -> str:
    src = _src()
    start = src.index('CLAUDE_MISSING_MARK="$LOG_DIR')
    return src[start:src.index("\nesac\n", start) + 6]


def _needs(tmp_path, mode: str, rc: int, says: str = "") -> tuple[bool, str, str]:
    """(the run goes on, every post so far, the questions asked)."""
    py, posts, asked = tmp_path / "py", tmp_path / "posts", tmp_path / "asked"
    py.write_text('#!/bin/sh\ncase "$1" in\n'
                  '  -c) printf "%s | %s\\n" "$POST_KEY" "$POST_TEXT" >> "$POSTS" ;;\n'
                  f"  *) echo \"$@\" >> \"$ASKED\"; printf '%s' '{says}'; exit {rc} ;;\nesac\n")
    py.chmod(0o755)
    asked.write_text("")
    script = ("set -euo pipefail\n"
              f'PLUGIN_NAME=demo-notes; CHANNEL_KEY=ea; EA_DIR=/x; SCRIPT_DIR=/x; LLM_MODE={mode}\n'
              f'LOG_DIR="{tmp_path}"; LOG_FILE="{tmp_path}/run.log"; PYTHON3="{py}"\n'
              'log() { echo "LOG $*"; }\n' + _needs_block() + "echo GOES-ON\n")
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                       env={"PATH": os.environ["PATH"], "POSTS": str(posts), "ASKED": str(asked)})
    assert r.returncode == 0, r.stderr
    return "GOES-ON" in r.stdout, posts.read_text() if posts.exists() else "", asked.read_text()


def test_a_plugin_claude_writes_does_not_start_without_claude_and_says_so_once_a_week(tmp_path):
    why = "Claude is not set up on this computer."
    goes, posts, asked = _needs(tmp_path, "claude", 3, why)
    assert not goes and asked == "/x/preprocessor/model_routing.py needs claude\n"
    assert posts == (f"ea | :warning: *plugin:demo-notes did not run.* Claude writes its post. {why} "
                     "Set up Claude to use this plugin, or turn the plugin off.\n")
    assert _needs(tmp_path, "claude", 3, why)[:2] == (False, posts), "said already this week"
    mark = tmp_path / ".needs-claude-said"
    week_ago = mark.stat().st_mtime - 8 * 86400
    os.utime(mark, (week_ago, week_ago))
    assert _needs(tmp_path, "claude", 3, why)[1] == posts * 2
    # Claude is there again: the run goes on and the next trouble is told at once.
    assert _needs(tmp_path, "claude", 0)[0] and not mark.exists()


def test_a_plugin_that_needs_no_claude_is_never_asked_for_it(tmp_path):
    for mode in ("none", "remote", "remote-first"):
        assert _needs(tmp_path, mode, 3, "no") == (True, "", "")
    src = _src()
    first = src.index("The remote model could not write the post; Claude writes it.")
    assert src.rindex("claude_is_set_up || exit 0", 0, first) > src.index("esac", src.index("CLAUDE_MISSING_MARK="))


def test_an_unreadable_record_stops_the_run_with_words_not_code(tmp_path):
    goes, posts, _asked = _needs(tmp_path, "claude", 1, "Traceback")
    assert not goes and "Traceback" not in posts and "could not be read" in posts


# ── the run id ────────────────────────────────────────────────────────

def _run_id(name: str) -> str:
    line = next(ln for ln in _src().splitlines() if ln.startswith("PLUGIN_RUN_ID="))
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\nPLUGIN_NAME={json.dumps(name)}\n{line}\n"
                        'printf "%s" "$PLUGIN_RUN_ID"'],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_plugin_run_is_a_scheduled_lane(monkeypatch):
    import draft_gate
    import ledger
    import mail_privacy
    rid = _run_id("demo-notes")
    assert re.fullmatch(r"cron-plugin-demo-notes-\d{8}-\d{6}", rid), rid
    # Only the characters the mediator keeps in a run id.
    odd = _run_id("odd name/x")
    assert re.fullmatch(r"cron-plugin-odd_name_x-\d{8}-\d{6}", odd), odd
    assert draft_gate.autonomous_run(rid) and mail_privacy._cron_lane(rid)
    monkeypatch.setenv("EA_RUN_ID", rid)
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    # A close on the owner's words from the run is a proposal: no chat turn
    # holds a message of his to check them against.
    assert ledger._lane() == "plugin-demo-notes" and ledger._claim_run() == ""
    monkeypatch.delenv("EA_PLUGIN_NAME")
    assert ledger._claim_run() == ""
    # Both the collector and the model run carry it.
    code = _code()
    assert code.count('EA_RUN_ID="$PLUGIN_RUN_ID"') == 2
    assert code.index("PLUGIN_RUN_ID=") < code.index('EA_RUN_ID="$PLUGIN_RUN_ID"')


# ── the allow list ────────────────────────────────────────────────────

def _allowed(tmp_path, manifest: dict) -> list[str]:
    import plugin_registry as R
    src = _src()
    start = src.index("\nALLOWED_TOOLS=$(")
    end = src.index('"$LEDGER_SCOPE")\n', start) + len('"$LEDGER_SCOPE")\n')
    env = {"PATH": host_tools.stub_path(base="/usr/bin:/bin"), "MANIFEST_JSON": json.dumps(manifest),
           "LEDGER_SCOPE": R.ledger_scope(manifest)}
    script = ("set -euo pipefail\n"
              f"PYTHON3={json.dumps(sys.executable)}\nEA_BOT_SCRIPT_DIR=/srv/tree\n"
              f"EA_BOT_PLUGIN_DIR={json.dumps(str(tmp_path))}\nPLUGIN_RUN_GRANTS=\n"
              + src[start:end] + 'printf "%s" "$ALLOWED_TOOLS"\n')
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.split(",")


def test_a_plugin_run_has_no_preferences_grant_and_the_helper_only_with_ledger_access(tmp_path):
    shim = "Bash(python3 -m ea_plugins.ledger *)"
    both = _allowed(tmp_path, {"name": "demo-notes",
                               "context": {"ledger_read": "own", "ledger_write": "own"}})
    assert shim in both and not [g for g in both if "preferences" in g]
    assert shim in _allowed(tmp_path, {"name": "demo-notes", "context": {"ledger_read": "own"}})
    assert shim not in _allowed(tmp_path, {"name": "demo-notes", "context": {"fetch_url": True}})
    assert shim not in _allowed(tmp_path, {"name": "demo-notes",
                                           "context": {"ledger_read": False, "ledger_write": "no"}})


# ── the ledger access a run is granted ────────────────────────────────

def test_the_ledger_scope_follows_the_manifest():
    import plugin_registry as R

    def scope(ctx):
        return R.ledger_scope({"name": "demo-notes", "context": ctx})
    assert scope({"ledger_read": "own", "ledger_write": "own"}) == "read=own,write=own"
    assert scope({"ledger_read": True}) == "read=all,write=none"
    assert scope({"ledger_read": "all", "ledger_write": True}) == "read=all,write=own"
    assert scope({"ledger_write": "own"}) == "read=none,write=own"
    assert scope({"ledger_read": "false", "ledger_write": 0}) == "read=none,write=none"
    assert R.ledger_scope({"name": "demo-notes"}) == "read=none,write=none"
    assert R.ledger_scope(None) == "read=none,write=none"
    r = subprocess.run([sys.executable, str(ROOT / "preprocessor" / "plugin_registry.py"), "ledger-scope"],
                       input=json.dumps({"context": {"ledger_read": "own"}}),
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stdout.strip() == "read=own,write=none"
    # The runner takes it from the manifest the run acts on: the lock's for
    # a locked plugin (MANIFEST_JSON is replaced by it above).
    code = _code()
    assert code.index('MANIFEST_JSON="$LOCK_MANIFEST"') < code.index("ledger-scope")
    assert code.count('EA_PLUGIN_LEDGER="$LEDGER_SCOPE"') == 2
    # No mode softens it: the collector is held to the scope as the model run is.
    assert "EA_PLUGIN_LEDGER_MODE" not in _src()


@pytest.fixture
def helper(monkeypatch):
    from ea_plugins import ledger as h
    calls = []

    def fake(args):
        calls.append(list(args))
        return {"ok": True, "entries": []}
    monkeypatch.setattr(h, "_run_ledger", fake)
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    for k in (h.SCOPE_ENV, "EA_PLUGIN_LEDGER_MODE"):
        monkeypatch.delenv(k, raising=False)
    h.calls = calls
    return h


def test_the_helper_refuses_what_the_run_is_not_granted(helper, monkeypatch):
    h = helper
    # No scope passed (a card executor, a shell): nothing is checked here.
    h.add(id="demo-notes-1", type="task", description="Water the plants")
    h.list_(include_main_ea=True)
    assert len(h.calls) == 2
    monkeypatch.setenv(h.SCOPE_ENV, "read=own,write=none")
    for write in (lambda: h.add(id="demo-notes-2", type="task"),
                  lambda: h.update("demo-notes-1", status="completed"),
                  lambda: h.close("demo-notes-1", note="done")):
        with pytest.raises(PermissionError, match="ledger write"):
            write()
    with pytest.raises(PermissionError, match="include_main_ea"):
        h.list_(include_main_ea=True)
    with pytest.raises(PermissionError):
        h.search("plants", include_main_ea=True)
    with pytest.raises(PermissionError):
        h.stats(include_main_ea=True)
    h.list_()
    h.search("plants")
    assert len(h.calls) == 4
    monkeypatch.setenv(h.SCOPE_ENV, "read=none,write=own")
    with pytest.raises(PermissionError, match="ledger read"):
        h.list_()
    with pytest.raises(PermissionError):
        h.get("demo-notes-1")
    h.add(id="demo-notes-3", type="task")
    monkeypatch.setenv(h.SCOPE_ENV, "read=all,write=own")
    h.list_(include_main_ea=True)
    assert h.calls[-1][-1] == "--include-plugins"
    # A value the helper does not know grants nothing.
    monkeypatch.setenv(h.SCOPE_ENV, "read=everything,write=yes")
    with pytest.raises(PermissionError):
        h.list_()
    with pytest.raises(PermissionError):
        h.add(id="demo-notes-4", type="task")


def test_the_collector_is_refused_as_the_model_run_is(helper, monkeypatch, capsys):
    """The collector's old warn mode grants nothing: a call outside the
    accepted access is refused there too, with the line run-plugin.sh reads
    and the command that grants the access."""
    h = helper
    monkeypatch.setenv(h.SCOPE_ENV, "read=own,write=none")
    monkeypatch.setenv("EA_PLUGIN_LEDGER_MODE", "warn")
    with pytest.raises(PermissionError, match="ledger write"):
        h.add(id="demo-notes-5", type="task")
    with pytest.raises(PermissionError, match="include_main_ea"):
        h.list_(include_main_ea=True)
    assert h.calls == []
    err = capsys.readouterr().err.splitlines()
    assert len(err) == 2 and all(ln.startswith(h.REFUSED_MARK) for ln in err)
    assert "context.ledger_write" in err[0]
    assert "ea-plugin.py adopt demo-notes --accept-capabilities" in err[0]
    assert "ea-plugin.py update demo-notes" in err[0]
    # A granted call says nothing.
    monkeypatch.setenv(h.SCOPE_ENV, "read=own,write=own")
    h.add(id="demo-notes-5", type="task")
    assert capsys.readouterr().err == ""


def _refusal_block() -> str:
    src = _src()
    block = src[src.index("REFUSALS_FILE="):]
    return block[:block.index("\n}\n") + 3]


def test_the_runner_reports_a_ledger_refusal_in_its_own_words(tmp_path):
    """run-plugin.sh takes one fact from the collector's output, that the
    helper's refusal line is in this run's part of the log, and asks the
    registry for the words. A clean run forgets a recorded refusal; a run
    with an older refusal above it in the day's log reports nothing."""
    from ea_plugins import ledger as h
    assert f'"{h.REFUSED_MARK}"' in _refusal_block()
    py = tmp_path / "py"
    py.write_text('#!/bin/sh\necho "$@" >> "$CALLS"\necho "the registry words"\n')
    py.chmod(0o755)
    private = tmp_path / "private"
    private.mkdir()

    def run(before: str, during: str, arg: str, record: str = "") -> tuple[str, str]:
        log, calls = tmp_path / "run.log", tmp_path / "calls"
        log.write_text(before)
        calls.write_text("")
        (private / "plugin-refusals.json").write_text(record)
        script = ("set -euo pipefail\nPLUGIN_NAME=demo-notes\nEA_DIR=/x\nSCRIPT_DIR=/x\n"
                  f"LOG_FILE={json.dumps(str(log))}\nPYTHON3={json.dumps(str(py))}\n"
                  'log() { echo "LOG $*"; }\n' + _refusal_block()
                  + f"printf '%s' {json.dumps(during)} >> \"$LOG_FILE\"\nledger_refusal_check {arg}\n")
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                           env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CALLS": str(calls),
                                "EA_PRIVATE_DIR": str(private), "EA_DIR": str(tmp_path / "ea"),
                                "EA_BOT_HOME": str(tmp_path / "bot")})
        assert r.returncode == 0, r.stderr
        return r.stdout, calls.read_text()
    line = f"{h.REFUSED_MARK} a ledger write is outside the access\n"
    for arg in ("", "ok"):  # a collector that failed, and one that caught the error and went on
        out, calls = run("earlier lines\n", "Traceback\n" + line, arg)
        assert out == "LOG REFUSED: the registry words\n"
        assert calls.split() == ["/x/preprocessor/plugin_registry.py", "refusal", "--plugin", "demo-notes",
                                 "--kind", "ledger"]
    # The same line from an earlier run of the day is not this run's.
    assert run(line, "all good\n", "ok") == ("", "")
    # A clean run forgets what is on record for this plugin, and only then.
    out, calls = run("", "all good\n", "ok", record='{"demo-notes": {"ledger": "2026-01-02T03:04:05Z"}}')
    assert out == "" and calls.count("--clear") == 2 and "--kind ledger --clear" in calls
    assert run("", "all good\n", "ok", record='{"other-notes": {"ledger": "x"}}') == ("", "")
    assert run("", "collect failed\n", "", record='{"demo-notes": {"ledger": "x"}}') == ("", "")


def test_the_helpers_source_tag_comes_last_and_cannot_be_given(helper):
    h = helper
    h.add(id="demo-notes-6", type="task", description="x", project="garden")
    cmd = h.calls[-1]
    assert cmd[-1] == "source=plugin:demo-notes" and "project=garden" in cmd
    # A blank source would have made it a core row; any source is refused.
    for bad in ("", "plugin:other"):
        with pytest.raises(ValueError):
            h.add(id="demo-notes-7", type="task", source=bad)
    with pytest.raises(ValueError):
        h.update("demo-notes-6", source="")
    assert len(h.calls) == 1


def test_the_helper_cli_says_why_it_refused(tmp_path):
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("EA_")},
           "EA_PLUGIN_NAME": "demo-notes", "EA_PLUGIN_LEDGER": "read=own,write=none",
           "EA_DIR": str(tmp_path / "ea"), "EA_PRIVATE_DIR": str(tmp_path / "private"),
           "EA_BOT_HOME": str(tmp_path / "bot-home")}
    for argv in (["list", "--include-main-ea"], ["add", "--id", "demo-notes-1", "--type", "task"],
                 ["update", "--id", "demo-notes-1", "--set", "source="]):
        r = subprocess.run([sys.executable, "-m", "ea_plugins.ledger", *argv], cwd=str(ROOT),
                           env=env, capture_output=True, text=True, timeout=30)
        assert r.returncode == 1, (argv, r.stdout, r.stderr)
        assert "error" in json.loads(r.stdout), argv
    assert not (tmp_path / "ea").exists()


# ── v1 plugins the owner never adopted ───────────────────────────────

def _plugins(tmp_path) -> Path:
    pdir = tmp_path / "plugins"
    for name, m in (("loose-notes", {"name": "loose-notes", "enabled": True, "schedule": "0 1 * * *",
                                     "chat": {"skill": "skill.md", "keywords": ["loose note"]}}),
                    ("quiet-notes", {"name": "quiet-notes", "enabled": False, "schedule": "0 2 * * *"}),
                    ("kept-notes", {"name": "kept-notes", "enabled": True,
                                    "chat": {"skill": "skill.md", "keywords": ["kept note"]}})):
        (pdir / name).mkdir(parents=True)
        (pdir / name / "plugin.json").write_text(json.dumps(m))
        (pdir / name / "skill.md").write_text("Answer.\n")
        (pdir / name / "tool.py").write_text("print(1)\n")
    return pdir


LOCK = {"lock_version": 1, "plugins": {"kept-notes": {"name": "kept-notes", "enabled": False,
                                                      "manifest": {"manifest_version": 1}}}}


@pytest.fixture
def registry(monkeypatch):
    import plugin_registry as R
    monkeypatch.setattr(R, "_UNADOPTED_WARNED", set())
    R._CACHE["sig"] = None
    yield R
    R._CACHE["sig"] = None


def test_an_unadopted_v1_plugin_is_refused_and_says_how_to_adopt_it(registry, tmp_path, capsys):
    R = registry
    pdir = _plugins(tmp_path)
    rows = R.unadopted_v1_plugins(pdir, lock=LOCK)
    assert [(r["name"], r["enabled"], r["chat"], r["schedule"]) for r in rows] == [
        ("loose-notes", True, True, True), ("quiet-notes", False, False, True)]
    # No chat skill, no tool grant, no run grant; one line says why and how.
    assert R.discover_interactive_plugins(pdir, lock=LOCK) == []
    R._CACHE["sig"] = None
    assert R.discover_interactive_plugins(pdir, lock=LOCK) == []
    err = capsys.readouterr().err
    assert err.count("plugin loose-notes is switched off") == 1
    assert "never adopted" in err and "next release" not in err
    # The command given is the one that shows what the plugin may do; the
    # accepting form comes after reading, in words.
    assert f"python3 {ROOT}/scripts/ea-plugin.py adopt loose-notes (" in err
    assert "adopt loose-notes --accept-capabilities" not in err
    assert "records nothing" in err and "the same command with --accept-capabilities" in err
    assert R.plugin_tool_grants(pdir, lock=LOCK) == []
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes", lock=LOCK) == []
    assert not hasattr(R, "UNADOPTED_V1_GRANTS")
    # The command names the folder, which is what adopt takes.
    assert R.adopt_command("loose-notes") == f"python3 {ROOT}/scripts/ea-plugin.py adopt loose-notes"


def test_an_unadopted_v1_plugin_has_no_enabled_schedule_where_the_lock_reads(registry, tmp_path, monkeypatch):
    """schedule_config answers as the other readers do: a v1 manifest the
    lock does not hold is not enabled, whatever its own `enabled` says.
    Where the lock cannot be read, the manifest decides as before."""
    R = registry
    pdir = _plugins(tmp_path)
    live = json.loads((pdir / "loose-notes" / "plugin.json").read_text())
    assert live.get("enabled") is True
    got = R.schedule_config(live, (), name="loose-notes", lock=LOCK)
    assert got["enabled"] is False and got["skill"] == "skill.md" and got["llm"] == "claude"
    assert R.schedule_config(live, (), name="loose-notes", lock={"plugins": {}})["enabled"] is False
    # an owner's process with no lock handed in reads the lock itself
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    monkeypatch.setattr(R, "locked_names", lambda lock=None: set())
    assert R.schedule_config(live, (), name="loose-notes")["enabled"] is False
    # a process known to be on the resident's side: the manifest's own answer
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    monkeypatch.setattr(R, "_resident_side", lambda: True)
    assert R.schedule_config(live, (), name="loose-notes")["enabled"] is True
    assert R.schedule_config(dict(live, enabled=False), (), name="loose-notes")["enabled"] is False


HOSTILE = ("x;touch PWNED;echo", "$(touch PWNED)", "a b", "--zone=owner", "-x", "x\x1b[2Jy",
           "`id`", "x'y", "n" * 65)


def test_the_folder_decides_and_a_claimed_locked_name_is_refused(registry, tmp_path, monkeypatch, capsys):
    """A folder the lock does not name is not adopted, whatever name its
    manifest claims: a claim of a locked plugin's name is refused like any
    other old-style plugin, in every place that asks."""
    R = registry
    pdir = _plugins(tmp_path)
    m = json.loads((pdir / "loose-notes" / "plugin.json").read_text())
    m["name"] = "kept-notes"
    (pdir / "loose-notes" / "plugin.json").write_text(json.dumps(m))
    rows = R.unadopted_v1_plugins(pdir, lock=LOCK)
    assert [(r["name"], r["dir"], r["enabled"]) for r in rows] == [
        ("loose-notes", "loose-notes", True), ("quiet-notes", "quiet-notes", False)]
    assert R.discover_interactive_plugins(pdir, lock=LOCK) == []
    assert "plugin loose-notes is switched off" in capsys.readouterr().err
    assert R.plugin_tool_grants(pdir, lock=LOCK) == []
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes", lock=LOCK) == []
    assert [(r["name"], r["kind"]) for r in R.refused_plugins(pdir, lock=LOCK, private=tmp_path)] == [
        ("loose-notes", "unadopted")]
    # The runner's two questions, through the registry's own CLI.
    assert _registry_cli(monkeypatch, tmp_path, ["locked", "--plugin", "loose-notes"]) == 1
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes"]) == 3
    # The question is about a folder: a manifest's name is no answer to it.
    m["name"] = "other-notes"
    (pdir / "loose-notes" / "plugin.json").write_text(json.dumps(m))
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "other-notes"]) == 1


@pytest.mark.parametrize("folder", HOSTILE)
def test_a_folder_name_no_command_can_carry_reaches_no_notice(registry, tmp_path, monkeypatch, folder):
    """The folder's name is the resident's to choose. One that is not a
    plain plugin name is refused all the same, and no notice, log line or
    command carries it."""
    R = registry
    # The notices name the plugins folder. Its path always holds the hostile
    # name here, so a random temporary name can never decide the outcome.
    monkeypatch.setattr(R, "PLUGINS_DIR", tmp_path / f"home-{folder.replace('/', '_')}" / "plugins")
    pdir = tmp_path / "plugins"
    (pdir / folder).mkdir(parents=True)
    (pdir / folder / "plugin.json").write_text(json.dumps({
        "name": "plain-notes", "enabled": True, "schedule": "0 1 * * *",
        "chat": {"skill": "skill.md", "keywords": ["plain note"]}}))
    (pdir / folder / "skill.md").write_text("Answer.\n")
    assert R.adopt_command(folder) == "" and not R.command_name(folder)
    [row] = R.unadopted_v1_plugins(pdir, lock=LOCK)
    assert row["dir"] == folder and row["name"].startswith("unnamed-") and R.command_name(row["name"])
    assert R.discover_interactive_plugins(pdir, lock=LOCK) == []
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    posts = []
    assert R.note_unadopted([folder], private=private, post=lambda t: posts.append(t) or True) is True
    assert R.note_unadopted([folder], private=private, post=lambda t: posts.append(t) or True) is False
    [light] = R.refused_plugins(pdir, lock=LOCK, private=private)
    texts = [posts[0], light["note"], light["name"], R.unadopted_v1_note(folder),
             R.unadopted_notice([folder, "loose-notes"]), R.unadopted_notice([folder, folder + "2"]),
             json.dumps(R.refusals(private))]
    for text in texts:
        # the plugins folder's own path is this test's, with random letters
        # that can spell a short folder name; it is not the name refused
        text = text.replace(str(R.PLUGINS_DIR), "<the plugins folder>")
        assert folder not in text and "PWNED" not in text and "\x1b" not in text, text
    assert "ea-plugin.py adopt" not in posts[0] and "rename or remove the folder" in posts[0]
    assert "adopt loose-notes (" in R.unadopted_notice([folder, "loose-notes"])
    # The ledger notice and the registry's CLI take no such name either.
    assert R.note_refusal(folder, "ledger", private=private, post=lambda t: posts.append(t) or True) is False
    assert folder not in R.ledger_refusal_note(folder)
    assert _registry_cli(monkeypatch, tmp_path, ["refusal", "--plugin", folder, "--kind", "ledger"]) == 2


def test_a_command_is_quoted_for_the_shell(registry, monkeypatch, tmp_path):
    R = registry
    monkeypatch.setattr(R, "CORE_DIR", tmp_path / "a checkout")
    import shlex
    assert shlex.split(R.adopt_command("loose-notes")) == [
        "python3", str(tmp_path / "a checkout" / "scripts" / "ea-plugin.py"), "adopt", "loose-notes"]


def test_one_scan_makes_one_notice_that_quiet_hours_hold(registry, tmp_path, monkeypatch):
    R = registry
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    folders = [f"old-notes-{i:02d}" for i in range(12)]
    monkeypatch.setattr(R, "_UNADOPTED_REFUSED", {f: f for f in folders})
    monkeypatch.setattr(R, "_UNADOPTED_TOLD", set())
    calls = []
    monkeypatch.setitem(sys.modules, "chat_notify", types.SimpleNamespace(
        post=lambda key, text, **kw: calls.append((key, text, kw)) or True,
        health_channel_key=lambda: "health"))
    assert R.alert_unadopted(private=private) == 1
    assert len(calls) == 1 and sorted(R.refusals(private)) == folders
    key, text, kw = calls[0]
    assert key == "health" and kw == {"light": "plugin-integrity"}  # no urgent priority, no bypass
    assert "12 old-style (v1) plugins are switched off" in text
    assert "old-notes-00, " in text and "old-notes-07 and 4 more" in text and "old-notes-08" not in text
    assert text.count("ea-plugin.py adopt") == 1 and "adopt old-notes-00 (" in text
    # A later scan with one more folder tells of that one alone.
    monkeypatch.setattr(R, "_UNADOPTED_REFUSED", {**{f: f for f in folders}, "late-notes": "late-notes"})
    monkeypatch.setattr(R, "_UNADOPTED_TOLD", set())
    assert R.alert_unadopted(private=private) == 1
    assert len(calls) == 2 and "Plugin late-notes is switched off" in calls[1][1]
    assert "old-notes" not in calls[1][1]


def test_a_process_that_cannot_read_the_lock_changes_nothing(registry, tmp_path, monkeypatch):
    R = registry
    pdir = _plugins(tmp_path)
    assert [p.name for p in R.discover_interactive_plugins(pdir)] == ["kept-notes", "loose-notes"]
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    assert R.unadopted_v1_plugins(pdir) == []
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes")


def test_every_other_plugin_kind_is_read_from_the_lock_alone(registry, tmp_path):
    """Mail triggers, owner verbs, cards, owner cron jobs and mail rules
    come from the owner's lock, so a plugin the lock does not hold has
    none, whatever its own plugin.json declares."""
    R = registry
    pdir = _plugins(tmp_path)
    m = json.loads((pdir / "loose-notes" / "plugin.json").read_text())
    m.update(capabilities={"mail_triggers": [{"id": "t", "from": ["a@example.org"]}],
                           "verbs": [{"name": "do-it", "command": ["python3", "tool.py"]}]})
    (pdir / "loose-notes" / "plugin.json").write_text(json.dumps(m))
    assert R.mail_triggers(lock=LOCK) == [] and R.cards(lock=LOCK) == []
    assert R.owner_cron_jobs(lock=LOCK) == [] and R.verb_aliases("graph_actions", lock=LOCK) == {}
    assert R.get_plugin("loose-notes", lock=LOCK) is None
    assert not any(R.mail_rules(lock=LOCK).values())


def test_a_refusal_is_told_once_and_stays_on_record_until_cleared(registry, tmp_path, monkeypatch):
    R = registry
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    posts = []

    def post(text):
        posts.append(text)
        return True
    assert R.note_refusal("loose-notes", "unadopted", "loose-notes", private=private, post=post) is True
    assert R.note_refusal("loose-notes", "unadopted", "loose-notes", private=private, post=post) is False
    assert len(posts) == 1 and posts[0].startswith(":no_entry: *Plugin refused*: Plugin loose-notes is switched off")
    assert "ea-plugin.py adopt loose-notes (" in posts[0]
    assert "adopt loose-notes --accept-capabilities" not in posts[0]
    assert R.note_refusal("loose-notes", "ledger", private=private, post=post) is True
    assert "asked the ledger for more than its accepted manifest grants" in posts[1]
    assert '"ledger_write": "own"' in posts[1] and "ea-plugin.py update loose-notes" in posts[1]
    assert sorted(R.refusals(private)["loose-notes"]) == ["ledger", "unadopted"]
    assert (private / R.REFUSALS_FILE).stat().st_mode & 0o777 == 0o600
    # A kind or a name the registry does not know records nothing.
    assert R.note_refusal("loose-notes", "other", private=private, post=post) is False
    assert R.note_refusal("../x", "ledger", private=private, post=post) is False
    # A post that fails leaves no record, so the next refusal tries again.
    assert R.note_refusal("quiet-notes", "ledger", private=private, post=lambda t: False) is False
    assert "quiet-notes" not in R.refusals(private)
    assert R.clear_refusal("loose-notes", "ledger", private=private) is True
    assert R.clear_refusal("loose-notes", "ledger", private=private) is False
    assert sorted(R.refusals(private)["loose-notes"]) == ["unadopted"]
    assert R.note_refusal("loose-notes", "ledger", private=private, post=post) is True
    # What the status light and the doctor read: the live state and the record.
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    rows = R.refused_plugins(_plugins(tmp_path), lock=LOCK, private=private)
    assert [(r["name"], r["kind"]) for r in rows] == [("loose-notes", "unadopted"), ("loose-notes", "ledger")]
    assert all("ea-plugin.py adopt loose-notes (" in r["note"] for r in rows)
    # Only an owner process reads or writes the record.
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    assert R.refusals() == {} and R.note_refusal("loose-notes", "ledger", post=post) is False


def test_the_bot_tells_the_owner_once_of_a_refused_chat_plugin(registry, tmp_path, monkeypatch):
    R = registry
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setattr(R, "_UNADOPTED_REFUSED", {"loose-notes": "loose-notes"})
    monkeypatch.setattr(R, "_UNADOPTED_TOLD", set())
    posts = []
    assert R.unadopted_pending() is True
    assert R.alert_unadopted(private=private, post=lambda t: posts.append(t) or True) == 1
    assert R.unadopted_pending() is False
    assert R.alert_unadopted(private=private, post=lambda t: posts.append(t) or True) == 0
    assert len(posts) == 1 and "adopt loose-notes" in posts[0]
    # A restart finds the record and stays quiet.
    monkeypatch.setattr(R, "_UNADOPTED_TOLD", set())
    assert R.alert_unadopted(private=private, post=lambda t: posts.append(t) or True) == 0


def test_a_chat_turn_starts_the_notice_of_a_refused_chat_plugin(monkeypatch):
    """The bot's own wire: building a turn's plugin grants starts the one
    notice while a refused chat plugin is untold, and not otherwise."""
    import threading
    from preprocessor import plugin_registry as PR
    from preprocessor.chatbot import turn_prompt
    told = threading.Event()
    pending = [True]
    monkeypatch.setattr(PR, "plugin_tool_grants", lambda *a, **k: [])
    monkeypatch.setattr(PR, "integrity_failures", lambda *a, **k: {})
    monkeypatch.setattr(PR, "unadopted_pending", lambda: pending[0])
    monkeypatch.setattr(PR, "alert_unadopted", lambda *a, **k: told.set())
    assert turn_prompt._plugin_tool_grants() == ""
    assert told.wait(5)
    told.clear()
    pending[0] = False
    assert turn_prompt._plugin_tool_grants() == ""
    assert not told.wait(0.3)


def _registry_cli(monkeypatch, tmp_path, argv, owner=True, resident_side=True):
    """plugin_registry.py's own CLI, run in this process against a lock in
    a scratch private dir. With `owner` false, `resident_side` says whether
    the process is known to be on the resident's side."""
    import runpy
    import owner_trust
    import plugin_registry as R
    private = tmp_path / "private"
    private.mkdir(mode=0o700, exist_ok=True)
    R.write_lock(LOCK, private / R.LOCK_FILE)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: owner)
    monkeypatch.setattr(owner_trust, "known_resident_side", lambda: resident_side and not owner)
    monkeypatch.setattr(sys, "argv", ["plugin_registry.py", *argv])
    try:
        runpy.run_path(str(ROOT / "preprocessor" / "plugin_registry.py"), run_name="__main__")
    except SystemExit as e:
        return e.code
    return 0


def test_the_runner_refuses_an_unadopted_plugin_and_says_so(monkeypatch, tmp_path, capsys):
    _plugins(tmp_path)
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes"]) == 3
    out = capsys.readouterr().out
    assert "never adopted" in out and "ea-plugin.py adopt loose-notes (" in out
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "kept-notes"]) == 1
    # A process known to be on the resident's side has a code of its own,
    # the one on which the plugin runs as its own file says.
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes"],
                         owner=False) == 4
    # An account that is neither the owner's nor known to be the resident's
    # cannot tell, for any folder, and says why.
    capsys.readouterr()
    for folder in ("loose-notes", "kept-notes"):
        assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", folder],
                             owner=False, resident_side=False) == 5
        assert "cannot prove it is the owner's" in capsys.readouterr().out
    # The runner skips the run on 3, with the refusal in its log, and asks
    # for the one notice (--alert). A plugin the lock does not name runs on
    # one answer alone, the code of a process that cannot read the lock;
    # every other answer refuses it, an error of the check among them.
    block = _src()[_src().index('if [[ "$LOCKED" == "0" && "$(read_manifest_field'):]
    block = block[:block.index("\nfi\n") + 4]
    assert '--plugin "$PLUGIN_NAME" --alert' in block
    for rc, ran in ((4, True), (3, False), (5, False), (1, False), (0, False), (2, False), (127, False)):
        script = ("set -euo pipefail\nLOCKED=0\nEA_DIR=/x\nSCRIPT_DIR=/x\nPLUGIN_NAME=loose-notes\n"
                  'log() { echo "LOG $*"; }\nread_manifest_field() { echo ""; }\n'
                  f"PYTHON3={json.dumps(str(tmp_path / 'py'))}\n" + block + "echo RAN\n")
        (tmp_path / "py").write_text(f"#!/bin/sh\necho 'the note'\nexit {rc}\n")
        (tmp_path / "py").chmod(0o755)
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        assert ("RAN" in r.stdout) == ran, (rc, r.stdout, r.stderr)
        assert r.returncode == (0 if rc in (3, 4) else 1), (rc, r.stdout, r.stderr)
        assert ("LOG REFUSED: " in r.stdout) == (not ran)
        assert ("LOG REFUSED: the note" in r.stdout) == (rc in (3, 5))


def test_an_account_that_cannot_prove_it_is_the_owners_gives_an_old_style_plugin_nothing(
        registry, tmp_path, monkeypatch, capsys):
    """Neither the owner's process nor known to be on the resident's side
    (the owner's account with a private directory it cannot use): the lock
    reads as empty and a manifest's own word counts for nothing. No chat
    skill, no tool grant, no schedule."""
    R = registry
    pdir = _plugins(tmp_path)
    live = json.loads((pdir / "loose-notes" / "plugin.json").read_text())
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    monkeypatch.setattr(R, "_resident_side", lambda: False)
    assert R._lock_known(None)
    # The lock reads as empty here, so a plugin the owner did adopt is not
    # known to be adopted either.
    assert [r["dir"] for r in R.unadopted_v1_plugins(pdir) if r["enabled"]] == [
        "kept-notes", "loose-notes"]
    assert R.schedule_config(live, (), name="loose-notes")["enabled"] is False
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes") == []
    # The normal path: a process known to be on the resident's side reads
    # the plugin from its own manifest, as before.
    monkeypatch.setattr(R, "_resident_side", lambda: True)
    assert not R._lock_known(None)
    assert R.unadopted_v1_plugins(pdir) == []
    assert R.schedule_config(live, (), name="loose-notes")["enabled"] is True
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes") != []
    # A check that raises is no proof of the resident's side.
    import owner_trust

    def boom():
        raise OSError("no passwd entry")
    monkeypatch.undo()
    monkeypatch.setattr(owner_trust, "known_resident_side", boom)
    assert R._resident_side() is False


def test_the_runner_checks_the_collectors_ledger_refusals_on_both_ways_out(tmp_path):
    """A collector that fails and one that finishes both get the check of
    this run's output for a refused ledger call; only a clean finish
    forgets an earlier refusal."""
    src = _src()
    block = src[src.index('if ! sudo -u ea-bot env \\\n    HOME="$EA_BOT_HOME" \\\n    EA_DIR="$EA_DIR" \\\n'
                          '    EA_RUN_ID'):]
    block = block[:block.index("COLLECT_SIZE=")]
    failed, passed = block.split("\nfi\n", 1)
    assert "collect.py FAILED" in failed
    calls = [ln.strip() for ln in failed.splitlines() if ln.strip().startswith("ledger_refusal_check")]
    assert calls == ["ledger_refusal_check"]
    assert failed.index("\n    ledger_refusal_check\n") < failed.index("exit 3")
    calls = [ln.strip() for ln in passed.splitlines() if ln.strip().startswith("ledger_refusal_check")]
    assert calls == ["ledger_refusal_check ok"]
    # The function itself: a refused line in this run's output is recorded,
    # and a clean run clears the record only with `ok`.
    fn = src[src.index("ledger_refusal_check() {"):]
    fn = fn[:fn.index("\n}\n") + 3]
    d = tmp_path
    (d / "py").write_text('#!/bin/sh\necho "CALL $*" >> "$CALLS"\necho the-note\n')
    (d / "py").chmod(0o755)
    for line, arg, record, want in (
            ("REFUSED: ea_plugins.ledger: read", "", "", ["--kind ledger"]),
            ("REFUSED: ea_plugins.ledger: read", "ok", '{"demo-notes": {}}', ["--kind ledger"]),
            ("fine", "", '{"demo-notes": {}}', []),
            ("fine", "ok", "", []),
            ("fine", "ok", '{"demo-notes": {}}', ["--kind ledger --clear", "--kind unadopted --clear"])):
        (d / "calls").write_text("")
        (d / "log").write_text("old REFUSED: ea_plugins.ledger: from an earlier run\n")
        (d / "refusals.json").write_text(record)
        script = ("set -euo pipefail\n" f"LOG_FILE={d / 'log'}\nREFUSALS_FILE={d / 'refusals.json'}\n"
                  f"PYTHON3={d / 'py'}\nexport CALLS={d / 'calls'}\n"
                  "EA_DIR=/x\nSCRIPT_DIR=/x\nPLUGIN_NAME=demo-notes\n"
                  'log() { echo "LOG $*"; }\n'
                  'LOG_BYTES=$(wc -c < "$LOG_FILE")\n' + fn
                  + f'echo {json.dumps(line)} >> "$LOG_FILE"\nledger_refusal_check {arg}\n')
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, (line, arg, r.stderr)
        got = (d / "calls").read_text().splitlines()
        assert len(got) == len(want) and all(w in g for w, g in zip(want, got)), (line, arg, got)
        assert ("LOG REFUSED: the-note" in r.stdout) == (want == ["--kind ledger"])


def test_the_schedule_check_names_a_refused_folder_in_the_registrys_words(monkeypatch, tmp_path, capsys):
    """`run-plugin.sh --check-schedules` lists a refused folder by the
    folder, never by the name its manifest claims, and its line carries a
    folder name only when a command can take it."""
    import plugin_registry as R
    src = _src()
    code = src[src.index("<<'PYEOF'\n") + len("<<'PYEOF'\n"):src.index("\nPYEOF\n")]
    pdir = _plugins(tmp_path)
    hostile = "x;touch PWNED;echo"
    for folder, claimed in ((hostile, "plain-notes"), ("claim-notes", "kept-notes")):
        (pdir / folder).mkdir()
        (pdir / folder / "plugin.json").write_text(json.dumps(
            {"name": claimed, "enabled": True, "schedule": "0 3 * * *"}))
    cron = ("0 1 * * *  /opt/ea-system/run-plugin.sh loose-notes >> /dev/null 2>&1\n"
            "0 3 * * *  /opt/ea-system/run-plugin.sh claim-notes\n")
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    monkeypatch.setattr(R, "read_lock", lambda path=None: LOCK)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=cron))
    monkeypatch.setattr(sys, "argv", ["-", str(tmp_path), str(ROOT)])
    monkeypatch.setitem(sys.modules, "plugin_registry", R)
    with pytest.raises(SystemExit) as e:
        exec(compile(code, "check-schedules", "exec"), {"__name__": "__check__"})
    out = capsys.readouterr().out
    assert e.value.code == 1
    assert hostile not in out and "PWNED" not in out, out
    rows = [ln.split() for ln in out.splitlines() if " refused " in ln]
    assert sorted(r[0] for r in rows) == sorted(["claim-notes", "loose-notes", R.folder_key(hostile)])
    assert "1 cron line(s) run nothing: plugin claim-notes is switched off" in out
    assert "1 cron line(s) run nothing: plugin loose-notes is switched off" in out
    assert "adopt claim-notes (" in out and "--accept-capabilities accepts it" in out
    assert "adopt claim-notes --accept-capabilities" not in out
    assert "- a plugin folder is switched off" in out


def test_the_registry_cli_records_and_clears_a_refusal(monkeypatch, tmp_path, capsys):
    import plugin_registry as R
    _plugins(tmp_path)
    posts = []
    monkeypatch.setitem(sys.modules, "chat_notify", types.SimpleNamespace(
        post=lambda key, text, **kw: posts.append((key, text, kw)) or True,
        health_channel_key=lambda: "health"))
    private = tmp_path / "private"
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes", "--alert"]) == 3
    assert sorted(R.refusals(private)) == ["loose-notes"]
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes", "--alert"]) == 3
    assert len(posts) == 1 and posts[0][0] == "health" and posts[0][2] == {"light": "plugin-integrity"}
    capsys.readouterr()
    assert _registry_cli(monkeypatch, tmp_path, ["refusal", "--plugin", "kept-notes", "--kind", "ledger"]) == 0
    assert "asked the ledger for more" in capsys.readouterr().out
    assert "ledger" in R.refusals(private)["kept-notes"] and len(posts) == 2
    assert _registry_cli(monkeypatch, tmp_path, ["refusal", "--plugin", "kept-notes", "--kind", "ledger",
                                                 "--clear"]) == 0
    assert "kept-notes" not in R.refusals(private)


def test_the_doctor_warns_about_each_refused_plugin(monkeypatch, tmp_path):
    import importlib.util
    import plugin_registry as R
    spec = importlib.util.spec_from_file_location("ea_doctor_plugins", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    _plugins(tmp_path)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    monkeypatch.setattr(R, "read_lock", lambda path=None: LOCK)
    doctor.RESULTS.clear()
    doctor.check_plugins(tmp_path)
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("WARN", "plugin loose-notes: not adopted")]
    r = doctor.RESULTS[0]
    assert "a chat trigger and a schedule" in r["detail"] and "it is off until you adopt it" in r["detail"]
    assert "next release" not in r["detail"]
    assert "ea-plugin.py adopt loose-notes (" in r["fix"] and "records nothing" in r["fix"]
    assert "adopt loose-notes --accept-capabilities" not in r["fix"]
    doctor.RESULTS.clear()
    monkeypatch.setattr(R, "read_lock", lambda path=None: {"plugins": {
        n: {"manifest": {}} for n in ("loose-notes", "quiet-notes", "kept-notes")}})
    doctor.check_plugins(tmp_path)
    assert [r["status"] for r in doctor.RESULTS] == ["PASS"]
    # A recorded ledger refusal is a row of its own until a clean run clears it.
    assert R.note_refusal("kept-notes", "ledger", private=private, post=lambda t: True)
    doctor.RESULTS.clear()
    doctor.check_plugins(tmp_path)
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [
        ("PASS", "plugins: none left unadopted"), ("WARN", "plugin kept-notes: ledger access refused")]
    assert "ea-plugin.py adopt kept-notes (" in doctor.RESULTS[1]["fix"]
    R.clear_refusal("kept-notes", "ledger", private=private)
    doctor.RESULTS.clear()
    doctor.check_plugins(tmp_path)
    assert [r["status"] for r in doctor.RESULTS] == ["PASS"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
