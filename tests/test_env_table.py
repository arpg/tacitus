"""docs/settings-env.md lists every EA_* name the code reads
(scripts/env_table.py makes it)."""
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("env_table", REPO / "scripts" / "env_table.py")
env_table = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(env_table)


def test_every_name_in_the_code_is_in_the_table():
    found = set(env_table.scan())
    have = env_table.documented_names((REPO / "docs" / "settings-env.md").read_text())
    assert not found - have, ("add with: python3 scripts/env_table.py --write; missing: "
                              + ", ".join(sorted(found - have)))
    assert not have - found, "names no code reads: " + ", ".join(sorted(have - found))


def test_a_default_is_read_from_a_python_and_a_shell_call(tmp_path):
    py = tmp_path / "a.py"
    py.write_text('import os\nX = os.environ.get("EA_DEMO_ONE", "/tmp/x")\n')
    sh = tmp_path / "a.sh"
    sh.write_text('Y="${EA_DEMO_TWO:-${HOME}/.ea}"\n')
    assert env_table.default_in(py, py.read_text(), "EA_DEMO_ONE") == "'/tmp/x'"
    assert env_table.default_in(sh, sh.read_text(), "EA_DEMO_TWO") == "${HOME}/.ea"
    assert env_table.default_in(py, py.read_text(), "EA_DEMO_NONE") == ""


def test_a_hidden_folder_in_the_checkout_is_not_scanned(tmp_path, monkeypatch):
    """A worktree or tool folder under a dot name holds other branches' code."""
    stray = tmp_path / ".tool" / "worktrees" / "x" / "preprocessor"
    stray.mkdir(parents=True)
    (stray / "thing.py").write_text('import os\nos.environ.get("EA_MADE_UP_NAME")\n')
    kept = tmp_path / "preprocessor"
    kept.mkdir()
    (kept / "real.py").write_text('import os\nos.environ.get("EA_REAL_NAME")\n')
    monkeypatch.setattr(env_table, "REPO", tmp_path)
    assert [p.name for p in env_table.source_files()] == ["real.py"]

