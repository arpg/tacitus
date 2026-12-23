"""One function says where the owner-private directory is.

owner_trust.default_private_dir() gives the default for EA_PRIVATE_DIR,
and answers a path that cannot exist for a test file run by hand with no
tree named, so such a run reaches none of the owner's files. A module
that builds `.ea-private` itself does not get that answer, and a later
change to the default would miss it. So no Python file under
preprocessor/, scripts/, deploy/ or botcore/, nor ea-chat-bot.py, may hold
the directory's name as a path piece, but the ones in ALLOWED, each with
its reason. Shell files (run-plugin.sh, the deploy scripts) and tests/
are outside this check.
"""
import ast
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))

import boundary_lint as bl  # noqa: E402

# {file: (how many times it holds the name, why it may)}. A count, so a
# new use in a listed file fails too.
ALLOWED = {
    "preprocessor/owner_trust.py": (1, "default_private_dir, the one place that says it"),
    "preprocessor/update_status.py": (2, "the updater's own module: it asks owner_trust and spells the "
                                         "default only when the rest of the tree does not load"),
    "preprocessor/mediator_guard.py": (1, "the directory under the home of the mediator's unit, as "
                                          "deploy/mediator-sandbox.sh names it, not this process's own"),
    "scripts/update.py": (1, "the directory of another account (the owner, in root's step), and the "
                             "updater imports nothing of a tree it has not checked"),
    "scripts/install/user_init.py": (1, "setup runs before the install exists and stands alone"),
    "scripts/install/setup_questions.py": (1, "a word shown to the person in a setup text when no "
                                              "directory is known yet, never opened"),
    "deploy/docker/crontab.py": (1, "the container's scheduler, at its start, with the image's own search "
                                    "path; its move to the one reader is issue #1033"),
    "scripts/ea-doctor.py": (4, "words shown to the person (the usual place of a log and of the secrets "
                                "file, with ~), never opened"),
    "scripts/install/owner_steps.py": (1, "a word of a command shown to the owner, which the owner's "
                                          "shell expands"),
    "scripts/dev/vm_install_check.py": (1, "a shell line for the test machine's own account, run there"),
    "scripts/env_table.py": (1, "the default in words for the table of settings, never opened"),
    "scripts/boundary_lint.py": (1, "matches the name in the code it reads; builds no path"),
    "scripts/owner_facts_lint.py": (1, "matches the name in the code it reads; builds no path"),
}


def _is_path_piece(value: str) -> bool:
    """`.ea-private` as a whole path component of a string with no
    whitespace: ".ea-private", "~/.ea-private", "/home/x/.ea-private",
    "~/.ea-private/logs", "/.ea-private/" between the parts of an
    f-string. A sentence that names the directory or a file in it ("put it
    in ~/.ea-private/secrets.env") has whitespace and is not."""
    return ".ea-private" in value.split("/") and not any(c.isspace() for c in value)


def _runs(node) -> list[str]:
    """The texts a node spells: a string constant, and for a chain of `+`
    each run of constants that stand side by side in it (".ea" +
    "-private", home + "/.ea" + "-private")."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)):
        return []
    parts, todo = [], [node]
    while todo:
        n = todo.pop()
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            todo += [n.right, n.left]
        else:
            parts.append(n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None)
    runs, run = [], ""
    for p in parts + [None]:
        if p is None:
            if run:
                runs.append(run)
            run = ""
        else:
            run += p
    return runs


def spelled(source: str) -> list[int]:
    """The lines of `source` that hold the directory's name as a path
    piece, once per line."""
    lines = set()
    for n in ast.walk(ast.parse(source)):
        if any(_is_path_piece(text) for text in _runs(n)):
            lines.add(n.lineno)
    return sorted(lines)


# What is scanned: the code an install runs. tests/ and shell files are
# outside it.
SCANNED = ("preprocessor/", "scripts/", "deploy/", "botcore/")
SCANNED_FILES = ("ea-chat-bot.py",)


def _scan() -> dict:
    found = {}
    for rel in bl.repo_files(REPO):
        if not rel.endswith(".py") or not (rel.startswith(SCANNED) or rel in SCANNED_FILES):
            continue
        text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
        if ".ea-private" not in text:
            continue
        lines = spelled(text)
        if lines:
            found[rel] = lines
    return found


def test_only_the_listed_files_spell_the_default():
    found = _scan()
    new = {rel: lines for rel, lines in found.items()
           if rel not in ALLOWED or len(lines) > ALLOWED[rel][0]}
    assert not new, ("these build the owner-private directory's default themselves; call "
                     f"owner_trust.private_dir() (or default_private_dir() for the string): {new}")


def test_the_list_only_shrinks():
    found = _scan()
    for rel, (count, why) in ALLOWED.items():
        assert why.strip() and len(found.get(rel, [])) == count, \
            f"{rel}: listed for {count}, holds {len(found.get(rel, []))}; lower the count or drop the entry"


def test_what_counts_as_spelling_it():
    assert spelled('p = Path.home() / ".ea-private"\n') == [1]
    assert spelled('import os\np = os.path.expanduser("~/.ea-private")\n') == [2]
    assert spelled('p = f"{home}/.ea-private"\n') == [1]
    assert spelled('p = Path(os.environ.get("EA_PRIVATE_DIR") or\n         home / ".ea-private") / "x.json"\n') == [2]
    # a file or a folder after it, an f-string with more after it, and the
    # name put together from two constants
    assert spelled('p = os.path.expanduser("~/.ea-private/logs")\n') == [1]
    assert spelled('p = f"{home}/.ea-private/logs/{name}.log"\n') == [1]
    assert spelled('p = Path.home() / (".ea" + "-private")\n') == [1]
    assert spelled('p = home + "/.ea" + "-private" + "/x.json"\n') == [1]
    assert spelled('p = home / ".ea-private-old"\nq = "x.ea-private"\n') == []
    # the bot and its core are scanned too
    assert "botcore/" in SCANNED and "ea-chat-bot.py" in SCANNED_FILES
    assert (REPO / "ea-chat-bot.py").is_file() and (REPO / "botcore").is_dir()
    # prose that names a file there, a comment, and the reader are not
    assert spelled('print("put the key in ~/.ea-private/secrets.env")\n') == []
    assert spelled('print("it writes your ~/.ea and ~/.ea-private")\n') == []
    assert spelled('# ~/.ea-private\nimport owner_trust\np = owner_trust.private_dir() / "x.json"\n') == []


@pytest.mark.parametrize("module, get", [
    ("chat_outbox", lambda m: m._private_dir()),
    ("closure_harness", lambda m: m.default_real_corpus_path().parent),
    ("update_status", lambda m: m.private_dir()),
])
def test_the_modules_follow_owner_trust(module, get, monkeypatch, tmp_path):
    """Each asks owner_trust at call time: the setting when it is set, and
    without it the one default, whatever that is."""
    import importlib

    import owner_trust
    mod = importlib.import_module(module)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "set"))
    assert get(mod) == tmp_path / "set"
    monkeypatch.delenv("EA_PRIVATE_DIR")
    monkeypatch.setattr(owner_trust, "default_private_dir", lambda: str(tmp_path / "made-up-default"))
    assert get(mod) == tmp_path / "made-up-default"


def test_a_test_file_run_by_hand_reaches_no_private_directory(monkeypatch, tmp_path):
    """The answer the issue is about: with no tree named, a hand-run test
    file gets a path that cannot exist, in each module that asked before
    with a spelling of its own."""
    import chat_outbox
    import closure_harness
    import owner_trust
    import update_status
    monkeypatch.delenv("EA_PRIVATE_DIR", raising=False)
    monkeypatch.setattr(owner_trust, "hand_run_test", lambda: True)
    none = Path(owner_trust.NO_PRIVATE_DIR)
    assert chat_outbox._private_dir() == none
    assert closure_harness.default_real_corpus_path().parent == none
    assert update_status.private_dir() == none


def test_the_updaters_module_still_answers_when_owner_trust_does_not_load(monkeypatch, tmp_path):
    import update_status
    monkeypatch.setitem(sys.modules, "owner_trust", None)      # import owner_trust raises ImportError
    monkeypatch.setitem(sys.modules, "preprocessor.owner_trust", None)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "set"))
    assert update_status.private_dir() == tmp_path / "set"
    monkeypatch.delenv("EA_PRIVATE_DIR")
    assert update_status.private_dir().name == ".ea-private"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
