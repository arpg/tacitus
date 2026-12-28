"""Which test files a change can affect (tests/wall_select.py): the rule
on made-up modules, and its safety on real past commits."""
import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

import pytest  # noqa: E402
import wall_select as W  # noqa: E402


def _tree(tmp_path: Path) -> Path:
    files = {
        "preprocessor/core.py": "VALUE = 1\n",
        "preprocessor/mid.py": "import core\n",
        "preprocessor/top.py": "from mid import thing\n",
        "preprocessor/lazy_user.py": "def f():\n    import core\n    return core\n",
        "preprocessor/lazy_top.py": "import lazy_user\n",
        "preprocessor/deep_lazy.py": "def g():\n    import lazy_top\n",
        "preprocessor/loner.py": "X = 1\n",
        "preprocessor/reads_conf.py": "from pathlib import Path\nTEXT = Path('config/x.json').read_text()\n",
        "config/x.json": "{}\n",
        "docs/notes.md": "words\n",
        "tests/test_core_direct.py": "import core\n",
        "tests/test_top.py": "import top\n",
        "tests/test_lazy.py": "import lazy_top\n",
        "tests/test_loner.py": "import loner\n",
        "tests/test_conf.py": "import reads_conf\n",
        "tests/test_by_path.py": "import subprocess\nsubprocess.run(['python3', 'preprocessor/loner.py'])\n",
        "tests/test_scan.py": "from pathlib import Path\nHERE = Path(__file__).resolve().parent\n"
                              "FILES = list((HERE.parent / 'docs').glob('*.md'))\n",
        "tests/test_tree.py": "import repo_files\n",
        "tests/a_world.py": "from b_world import REPO\n",
        "tests/b_world.py": "import a_world\nfrom pathlib import Path\nHERE = Path(__file__).resolve().parent\nREPO = HERE.parent\n",
        "tests/test_walks.py": "from a_world import REPO as R\nHERE = '/elsewhere'\n\n\ndef test_x():\n"
                               "    for d in ('preprocessor', 'docs'):\n        assert list((R / d).rglob('*'))\n",
        "tests/test_webui_page.py": "import loner\n",
        "tests/test_dynamic.py": "import importlib\nm = importlib.import_module('loner')\n",
        "tests/conftest.py": "",
    }
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


def _names(sel):
    return {Path(t).name for t in sel.tests}


@pytest.fixture()
def graph(tmp_path):
    return W.Graph(_tree(tmp_path))


def test_a_module_selects_the_files_that_import_it_directly_and_through_others(graph):
    got = _names(W.select(["preprocessor/core.py"], graph))
    assert {"test_core_direct.py", "test_top.py"} <= got
    assert "test_loner.py" not in got and "test_conf.py" not in got


def test_a_function_level_import_is_followed_one_hop(graph):
    # lazy_user imports core inside a function: tests that load lazy_user are chosen
    got = _names(W.select(["preprocessor/core.py"], graph))
    assert "test_lazy.py" in got
    # a second function-level hop is not followed
    assert "deep_lazy.py" not in got
    assert graph.reaches({"preprocessor/lazy_top.py"}) >= {"tests/test_lazy.py"}


def test_a_changed_test_selects_itself_and_a_new_one_too(graph):
    assert "test_loner.py" in _names(W.select(["tests/test_loner.py"], graph))
    # a test deleted from the tree is no file to run, and chooses nothing extra
    assert "test_gone.py" not in _names(W.select(["tests/test_gone.py"], graph))


def test_a_file_that_is_not_python_selects_what_names_it_or_reads_its_folder(graph):
    assert "test_by_path.py" in _names(W.select(["preprocessor/loner.py"], graph))
    # a module that names the config file: the tests that import that module
    assert "test_conf.py" in _names(W.select(["config/x.json"], graph))
    # a test that globs the docs folder
    got = _names(W.select(["docs/notes.md"], graph))
    assert "test_scan.py" in got and "test_core_direct.py" not in got


def test_a_string_that_names_a_module_in_an_import_call_places_it(graph):
    assert "test_dynamic.py" in _names(W.select(["preprocessor/loner.py"], graph))


def test_a_shared_root_or_an_unplaced_file_selects_everything(graph):
    for f in ("tests/conftest.py", "tests/run_wall.py", "requirements.txt", "CLAUDE.md", "skills/x.md",
              "prompts/x.txt", "mystery/blob.bin"):
        sel = W.select([f], graph)
        assert sel.everything and len(sel.tests) == sel.total, f
    assert not W.select(["docs/notes.md"], graph).everything


def test_nothing_changed_chooses_nothing(graph):
    assert W.select([], graph).tests == []


def test_browser_files_come_only_with_a_web_change(tmp_path):
    root = _tree(tmp_path)
    (root / "botcore/botcore/chat").mkdir(parents=True)
    (root / "botcore/botcore/chat/web_frontend.py").write_text("import loner\n")
    (root / "botcore/botcore/chat/webui").mkdir()
    (root / "botcore/botcore/chat/webui/app.js").write_text("x\n")
    (root / "tests/webui_stub_server.py").write_text("")
    (root / "preprocessor/solo.py").write_text("Y = 1\n")
    (root / "tests/test_webui_page.py").write_text("import solo\n")
    g = W.Graph(root)
    # solo.py is imported by the browser file, yet it is no part of the web server
    got = _names(W.select(["preprocessor/solo.py"], g))
    assert "test_webui_page.py" not in got
    for f in ("botcore/botcore/chat/web_frontend.py", "botcore/botcore/chat/webui/app.js", "tests/webui_stub_server.py"):
        assert "test_webui_page.py" in _names(W.select([f], g)), f
    # a browser file that changed runs alone
    one = _names(W.select(["tests/test_webui_page.py"], g))
    assert "test_webui_page.py" in one and "test_core_direct.py" not in one


def test_the_core_and_the_whole_tree_scans_always_run(graph):
    sel = W.select(["preprocessor/loner.py"], graph)
    assert "test_tree.py" in _names(sel)  # reads every file through repo_files


def test_a_walk_from_a_path_a_helper_defines_is_a_walk_of_the_tree(graph):
    """`from a_world import REPO`, then `(REPO / d).rglob("*")`: any file can
    change the result, as when the test file makes REPO itself."""
    assert "test_walks.py" in _names(W.select(["preprocessor/loner.py"], graph))


def test_a_wall_that_finds_the_selection_in_the_lines_says_what_it_left_out(graph):
    sel = W.select(["preprocessor/loner.py"], graph)
    assert any(line.startswith("left out:") for line in sel.lines)
    assert any("imports or reads a changed file" in line for line in sel.lines)


_REAL = []


def _real() -> "W.Graph":
    if not _REAL:
        _REAL.append(W.Graph(W.ROOT))
    return _REAL[0]


def test_the_core_names_real_files():
    g = _real()
    missing = [t for t in W.CORE if f"tests/{t}" not in g.test_files]
    assert not missing, missing


def test_the_check_on_the_login_file_runs_on_every_change():
    """It reads each script in the tree, from a path claude_signin_world makes."""
    assert "tests/test_claude_signin.py" in _real().scanners


def test_the_selection_holds_every_test_file_a_real_commit_changed():
    """For 30 commits spread over the history, what `--changed` chooses
    includes every test file the commit changed or added that is still in
    the tree."""
    commits = W.sample_commits(30)
    if len(commits) < 2:
        pytest.skip("a shallow checkout has no history to sample")
    g = _real()
    checked = 0
    for c in commits:
        files = W.commit_files(c)
        chosen = set(W.select(files, g).tests)
        changed_tests = [f for f in files if f in g.test_files]
        missing = [f for f in changed_tests if f not in chosen]
        assert not missing, (c, missing)
        checked += len(changed_tests)
    assert checked or len(commits) < 5


def test_a_changed_runner_chooses_every_file_even_with_nothing_else(monkeypatch):
    g = _real()
    sel = W.select(["tests/run_wall.py"], g)
    assert sel.everything and len(sel.tests) == len(g.test_files)


def test_changed_files_ask_git_for_the_merge_base_and_name_new_files(tmp_path):
    import subprocess
    def git(*a):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=a@b.c", "-c", "user.name=t", *a],
                              capture_output=True, text=True, check=True)
    git("init", "-q", "-b", "main")
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "a.py")
    git("commit", "-qm", "one")
    git("checkout", "-qb", "work")
    (tmp_path / "a.py").write_text("x = 2\n")
    (tmp_path / "b.py").write_text("y = 1\n")
    assert W.changed_files("main", tmp_path) == ["a.py", "b.py"]
    assert W.changed_files("no-such-base", tmp_path) is None
