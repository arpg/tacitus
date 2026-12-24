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



def test_a_default_one_function_gives_is_stated_in_the_table():
    """A name whose default no one call shows, because one function gives
    it, still has its default in the table: env_table.STATED names the
    words and the function, and fills the row only when no call shows one."""
    import ast
    found = env_table.scan()
    doc = (REPO / "docs" / "settings-env.md").read_text()
    assert "EA_PRIVATE_DIR" in env_table.STATED
    for name, (words, where) in env_table.STATED.items():
        path, _, func = where.partition(":")
        tree = ast.parse((REPO / path).read_text())
        [fn] = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == func]
        assert words.rsplit("/", 1)[-1] in ast.unparse(fn), f"{where} does not give {words}"
        assert found[name]["default"] == words
        row = next(ln for ln in doc.splitlines() if ln.startswith(f"| `{name}` |"))
        assert row.endswith(f"| `{words}` |"), row
    # a default that a call shows is not replaced
    shown = next(n for n in sorted(found) if found[n]["default"] and n not in env_table.STATED)
    env_table.STATED[shown] = ("made-up", "preprocessor/owner_trust.py:default_private_dir")
    try:
        assert env_table.scan()[shown]["default"] == found[shown]["default"]
    finally:
        del env_table.STATED[shown]
