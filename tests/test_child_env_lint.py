"""A test that builds a child's environment names all three folders in it.

A child whose environment is built from nothing inherits none of the test
run's folders (tests/_own_folders.py). One it does not name has its real
default there: owner_trust.private_dir() and resident_home() read the
account database, not HOME. So a dict that is an environment and names
EA_DIR also names EA_PRIVATE_DIR and EA_BOT_HOME, each in the test's own
temporary folder, or starts from an environment that has them.
"""
import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
FOLDERS = ("EA_PRIVATE_DIR", "EA_BOT_HOME")

# A dict that must break the rule says why on its first line, after this
# mark, and its file is listed here.
MARK = "# child-env:"
MARKED = {"test_owner_boundary.py"}


def _parts(node):
    """(the keys, the environments it starts from) of a dict literal or a
    dict(...) call; None for any other node. A filtered copy may have
    dropped the three, and `extra or {}` may hold nothing: neither counts
    as an environment it starts from."""
    if isinstance(node, ast.Dict):
        keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
        starts = [v for k, v in zip(node.keys, node.values) if k is None]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        keys = {k.arg for k in node.keywords if k.arg}
        starts = node.args + [k.value for k in node.keywords if k.arg is None]
    else:
        return None
    return keys, [s for s in starts if not isinstance(s, (ast.DictComp, ast.BoolOp, ast.Dict))]


def _is_environment(node, parent, keys) -> bool:
    """It holds PATH or HOME, is passed as `env=`, or is assigned to a name
    that ends in `env`. One in a comparison is what a test expects."""
    if isinstance(parent, ast.Compare):
        return False
    if keys & {"PATH", "HOME"} or isinstance(parent, ast.keyword) and parent.arg == "env":
        return True
    targets = parent.targets if isinstance(parent, ast.Assign) else [getattr(parent, "target", None)]
    names = [getattr(t, "id", None) or getattr(t, "attr", None) or "" for t in targets]
    return any(n.lower().endswith("env") for n in names)


def findings(source: str) -> list[tuple[int, list[str], bool]]:
    """(line, the folders it leaves out, marked) for each environment that
    names EA_DIR, starts from nothing and leaves one out."""
    lines, out = source.splitlines(), []
    for parent in ast.walk(ast.parse(source)):
        for node in ast.iter_child_nodes(parent):
            keys, starts = _parts(node) or (set(), [])
            missing = [f for f in FOLDERS if f not in keys]
            if "EA_DIR" in keys and missing and not starts and _is_environment(node, parent, keys):
                out.append((node.lineno, missing, MARK in lines[node.lineno - 1]))
    return sorted(out)


def test_every_childs_environment_names_the_three_folders():
    wrong, marked = [], set()
    for path in sorted(TESTS.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "EA_DIR" not in source or path == Path(__file__).resolve():
            continue
        name = path.relative_to(TESTS).as_posix()
        for line, missing, mark in findings(source):
            if mark:
                marked.add(name)
            else:
                wrong.append(f"tests/{name}:{line}: add {' and '.join(missing)}")
    assert not wrong, ("a child's environment that names EA_DIR and starts from nothing also names these, each in the "
                       "test's temporary folder; without them the child uses the account's real folders:\n"
                       + "\n".join(wrong))
    assert marked == MARKED, "the files with a marked line are the ones MARKED lists"


def _missing(source: str) -> list[list[str]]:
    return [m for _, m, mark in findings(source) if not mark]


def test_what_the_lint_finds():
    both = [["EA_PRIVATE_DIR", "EA_BOT_HOME"]]
    assert findings('x = 1\nrun(cmd,\n    env={"EA_DIR": d})') == [(3, both[0], False)]
    assert _missing('env = {"EA_DIR": d, "PATH": p}') == both
    assert _missing('child_env: dict = {"EA_DIR": d}') == both
    assert _missing('self.env = dict(EA_DIR=d)') == both
    assert _missing('check({"HOME": h, "EA_DIR": d})') == both
    assert _missing('env = {"EA_DIR": d, "EA_PRIVATE_DIR": p}') == [["EA_BOT_HOME"]]
    assert _missing('env = {"EA_DIR": d, **(extra or {})}') == both
    assert _missing('env = {**{k: v for k, v in os.environ.items() if keep(k)}, "EA_DIR": d}') == both


def test_what_the_lint_leaves_alone():
    for source in ('env = {"EA_DIR": d, "EA_PRIVATE_DIR": p, "EA_BOT_HOME": b, "PATH": x}',
                   'env = dict(os.environ, EA_DIR=d)', 'env = {**os.environ, "EA_DIR": d}', 'env = {**base, "EA_DIR": d}',
                   'env = {"PATH": p}',
                   'ns = {"EA_DIR": d, "Path": Path}',                 # the globals of an exec
                   'assert env == {"HOME": h, "EA_DIR": d}',
                   'env.update({"EA_DIR": d})',
                   f'NAMES = {{"PATH": p, "EA_DIR": d}}  {MARK} names a file may not set'):
        assert _missing(source) == [], source
