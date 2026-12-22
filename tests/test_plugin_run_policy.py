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


# ── a timed-out run ───────────────────────────────────────────────────

def _model_run_block() -> str:
    """From the `set +e` before the model run to the end of its failure
    branch, as run-plugin.sh has them."""
    m = re.search(r'\nset \+e\n# The work record \(preprocessor/item_work\.py.*?\n'
                  r'    log "Claude invocation failed \(rc=\$rc\)\."\n    exit "\$rc"\nfi\n',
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
    bin_dir.mkdir(parents=True)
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
           "SUDO_ARGS": str(tmp_path / "sudo-args.txt")}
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
    assert code.count("EA_PLUGIN_LEDGER_MODE=warn") == 1


@pytest.fixture
def helper(monkeypatch):
    from ea_plugins import ledger as h
    calls = []

    def fake(args):
        calls.append(list(args))
        return {"ok": True, "entries": []}
    monkeypatch.setattr(h, "_run_ledger", fake)
    monkeypatch.setenv("EA_PLUGIN_NAME", "demo-notes")
    for k in (h.SCOPE_ENV, h.MODE_ENV):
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


def test_the_collector_is_warned_not_refused(helper, monkeypatch, capsys):
    h = helper
    monkeypatch.setenv(h.SCOPE_ENV, "read=own,write=none")
    monkeypatch.setenv(h.MODE_ENV, "warn")
    h.add(id="demo-notes-5", type="task")
    h.list_(include_main_ea=True)
    assert len(h.calls) == 2
    err = capsys.readouterr().err
    assert "a ledger write is outside" in err and "include_main_ea" in err and "next" in err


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
           "EA_DIR": str(tmp_path / "ea")}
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


def test_an_unadopted_v1_plugin_is_listed_and_warned_about(registry, tmp_path, capsys):
    R = registry
    pdir = _plugins(tmp_path)
    rows = R.unadopted_v1_plugins(pdir, lock=LOCK)
    assert [(r["name"], r["enabled"], r["chat"], r["schedule"]) for r in rows] == [
        ("loose-notes", True, True, True), ("quiet-notes", False, False, True)]
    # This release it keeps its chat skill and grants, with one warning.
    assert [p.name for p in R.discover_interactive_plugins(pdir, lock=LOCK)] == ["loose-notes"]
    R._CACHE["sig"] = None
    R.discover_interactive_plugins(pdir, lock=LOCK)
    err = capsys.readouterr().err
    assert err.count("plugin loose-notes is a v1 plugin the owner never adopted") == 1
    assert "next release" in err and "ea-plugin.py adopt loose-notes --accept-capabilities" in err
    assert R.plugin_tool_grants(pdir, lock=LOCK) == [f"Bash(python3 {pdir}/loose-notes/tool.py *)"]
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes", lock=LOCK)


def test_the_next_release_gives_an_unadopted_v1_plugin_nothing(registry, tmp_path, monkeypatch):
    R = registry
    pdir = _plugins(tmp_path)
    monkeypatch.setattr(R, "UNADOPTED_V1_GRANTS", False)
    assert R.discover_interactive_plugins(pdir, lock=LOCK) == []
    assert R.plugin_tool_grants(pdir, lock=LOCK) == []
    assert R.run_tool_grants("loose-notes", pdir / "loose-notes", lock=LOCK) == []
    assert "no chat trigger and no schedule until it is adopted" in R.unadopted_v1_note("loose-notes")
    # A process that cannot read the lock cannot tell, and changes nothing.
    R._CACHE["sig"] = None
    assert [p.name for p in R.discover_interactive_plugins(pdir)] == ["kept-notes", "loose-notes"]
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    assert R.unadopted_v1_plugins(pdir) == []


def _registry_cli(monkeypatch, tmp_path, argv, owner=True):
    """plugin_registry.py's own CLI, run in this process against a lock in
    a scratch private dir."""
    import runpy
    import owner_trust
    import plugin_registry as R
    private = tmp_path / "private"
    private.mkdir(mode=0o700, exist_ok=True)
    R.write_lock(LOCK, private / R.LOCK_FILE)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: owner)
    monkeypatch.setattr(sys, "argv", ["plugin_registry.py", *argv])
    with pytest.raises(SystemExit) as e:
        runpy.run_path(str(ROOT / "preprocessor" / "plugin_registry.py"), run_name="__main__")
    return e.value.code


def test_the_runner_asks_the_registry_about_an_unadopted_plugin(monkeypatch, tmp_path, capsys):
    _plugins(tmp_path)
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes"]) == 0
    assert "never adopted" in capsys.readouterr().out
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "kept-notes"]) == 1
    assert _registry_cli(monkeypatch, tmp_path, ["unadopted-v1", "--plugin", "loose-notes"],
                         owner=False) == 1
    # The runner warns on 0, runs on as before on any other answer, and
    # skips the run on 3 (the next release's answer).
    block = _src()[_src().index('if [[ "$LOCKED" == "0" && "$(read_manifest_field'):]
    block = block[:block.index("\nfi\n") + 4]
    for rc, ran in ((0, True), (1, True), (3, False)):
        script = ("set -euo pipefail\nLOCKED=0\nEA_DIR=/x\nSCRIPT_DIR=/x\nPLUGIN_NAME=loose-notes\n"
                  'log() { echo "LOG $*"; }\nread_manifest_field() { echo ""; }\n'
                  f"PYTHON3={json.dumps(str(tmp_path / 'py'))}\n" + block + "echo RAN\n")
        (tmp_path / "py").write_text(f"#!/bin/sh\necho 'the note'\nexit {rc}\n")
        (tmp_path / "py").chmod(0o755)
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0 and ("RAN" in r.stdout) == ran, (rc, r.stdout, r.stderr)
        assert "LOG WARNING: the note" in r.stdout


def test_the_doctor_warns_about_each_unadopted_plugin_that_is_on(monkeypatch, tmp_path):
    import importlib.util
    import plugin_registry as R
    spec = importlib.util.spec_from_file_location("ea_doctor_plugins", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    _plugins(tmp_path)
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    monkeypatch.setattr(R, "read_lock", lambda path=None: LOCK)
    doctor.RESULTS.clear()
    doctor.check_plugins(tmp_path)
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("WARN", "plugin loose-notes: not adopted")]
    r = doctor.RESULTS[0]
    assert "a chat trigger and a schedule" in r["detail"] and "next release" in r["detail"]
    assert r["fix"].endswith("ea-plugin.py adopt loose-notes --accept-capabilities")
    doctor.RESULTS.clear()
    monkeypatch.setattr(R, "read_lock", lambda path=None: {"plugins": {
        n: {"manifest": {}} for n in ("loose-notes", "quiet-notes", "kept-notes")}})
    doctor.check_plugins(tmp_path)
    assert [r["status"] for r in doctor.RESULTS] == ["PASS"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
