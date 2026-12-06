"""The old names keep working after the renames (scripts/dev/rename_names.py).

A plugin, a cron line, an owner's note or a process started before the
deploy may still import or run a module, or run a script, under its old
name; each old path is a shim. This file is left out of the renames, so
it can name the old names.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PRE = REPO / "preprocessor"
SCRIPT = REPO / "scripts" / "dev" / "rename_names.py"

MODULES = [("slack_sessions", "session_registry"), ("slack_outbox", "chat_outbox"),
           ("slack_notifier", "chat_alerts"), ("codex_ghost", "codex_harness")]


def _renames():
    spec = importlib.util.spec_from_file_location("rename_names", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rename_names"] = mod  # dataclasses look the module up by name
    spec.loader.exec_module(mod)
    return mod


def _run(argv, tmp_path, **kw):
    env = dict(os.environ, EA_DIR=str(tmp_path / "ea"))
    (tmp_path / "ea" / "state").mkdir(parents=True, exist_ok=True)
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, **kw)


@pytest.mark.parametrize("old,new", MODULES)
def test_the_old_module_name_is_the_new_module(old, new, tmp_path):
    code = (f"import sys; sys.path.insert(0, {str(PRE)!r})\n"
            f"import {old}, {new}\n"
            f"assert {old} is {new}, ({old}, {new})\n"
            f"sys.path.insert(0, {str(REPO)!r})\n"
            f"from preprocessor import {old} as a\n"
            f"import preprocessor.{new} as b\n"
            f"assert a is b, (a, b)\n")
    r = _run([sys.executable, "-c", code], tmp_path, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-1500:]


def test_the_old_registry_path_runs_the_registry_cli(tmp_path):
    r = _run([sys.executable, str(PRE / "slack_sessions.py"), "list"], tmp_path)
    assert r.returncode == 0, r.stderr[-1500:]
    assert r.stdout.strip() == "[]"


def test_the_old_outbox_path_runs_under_isolated_mode(tmp_path):
    """The bot runs the outbox reader as the resident with python3 -I, which
    leaves the script's own folder off sys.path; a bot started before the
    deploy still names the old path."""
    r = _run([sys.executable, "-I", str(PRE / "slack_outbox.py")], tmp_path, cwd=str(tmp_path))
    assert r.returncode == 2
    assert "chat_outbox is a library" in r.stderr


def test_the_old_codex_path_runs_the_harness_cli(tmp_path):
    r = _run([sys.executable, str(PRE / "codex_ghost.py"), "--help"], tmp_path)
    assert r.returncode == 0, r.stderr[-1500:]
    assert "usage: codex_harness.py" in r.stdout and "run-lane" in r.stdout


def test_post_to_slack_is_post_to_chat():
    sys.path.insert(0, str(PRE))
    import chat_alerts
    assert chat_alerts.post_to_slack is chat_alerts.post_to_chat


def test_the_old_enable_script_runs_the_new_one_with_its_arguments(tmp_path):
    """Run on a copy beside a stand-in: the real script installs Codex."""
    shim = REPO / "deploy" / "enable-codex-ghost.sh"
    assert os.access(shim, os.X_OK)
    (tmp_path / "enable-codex-ghost.sh").write_text(shim.read_text())
    (tmp_path / "enable-codex.sh").write_text('echo "ran with: $*"\n')
    r = subprocess.run(["bash", str(tmp_path / "enable-codex-ghost.sh"), "a b", "c"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and r.stdout == "ran with: a b c\n"


def test_every_shim_points_at_a_module_in_the_tree():
    rn = _renames()
    shims = [m for f in rn.FAMILIES for m in f.moves if m.shim]
    assert {m.old for m in shims} == {"preprocessor/slack_sessions.py",
                                      "preprocessor/slack_outbox.py",
                                      "preprocessor/slack_notifier.py",
                                      "preprocessor/codex_ghost.py",
                                      "deploy/enable-codex-ghost.sh"}
    for m in shims:
        assert rn.is_shim(m.old), m.old
        assert (REPO / m.new).is_file(), m.new
        assert Path(m.new).name in (REPO / m.old).read_text(), m.old


def test_the_script_never_changes_a_line_that_names_an_old_name_on_purpose():
    rn = _renames()
    words = [rn.Word(r"\bslack_notifier\b", "chat_alerts")]
    text = ("import slack_notifier\n"
            "post_to_slack = post_to_chat  # old name\n"
            "slack_notifier, the old name of this module, is a shim\n")
    out, n = rn.rewrite(text, words, "x.py")
    assert n == 1
    assert out.splitlines() == ["import chat_alerts", "post_to_slack = post_to_chat  # old name",
                                "slack_notifier, the old name of this module, is a shim"]


def test_the_script_renames_a_name_right_after_an_escape():
    rn = _renames()
    out, n = rn.rewrite('f"A=1\\nHAS_SLACK=0\\n"\nUNHAS_SLACK=1\n',
                        [rn.Word(r"\bHAS_SLACK\b", "HAS_CHAT")], "t.py")
    assert n == 1 and out == 'f"A=1\\nHAS_CHAT=0\\n"\nUNHAS_SLACK=1\n'


def test_the_script_leaves_history_and_shims_alone():
    rn = _renames()
    for path in ("CHANGELOG.md", "changelog.d/anything.md", "tests/test_old_names.py",
                 "tests/test_chat_notify.py", "preprocessor/slack_notifier.py",
                 "deploy/enable-codex-ghost.sh"):
        assert not rn.in_scope(path), path
    assert rn.in_scope("preprocessor/chat_alerts.py")
