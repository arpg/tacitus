"""A test that builds a child's environment names all three folders in it.

A child whose environment is built from nothing inherits none of the test
run's folders (tests/_own_folders.py). One it does not name has its real
default there: owner_trust.private_dir() and resident_home() read the
account database, not HOME. So a dict that is an environment and names one
of EA_DIR, EA_PRIVATE_DIR and EA_BOT_HOME names all three, each in the
test's own temporary folder, or starts from an environment that has them.

This is a check of the source text, not a guard. It does not see an
environment that names none of the three (a child that needs only PATH), one
filled a key at a time, one that starts from a variable built from nothing,
a copy of os.environ that loses a folder later, or `env -i` in a shell line.
A dict with neither PATH nor HOME counts only as `env=` or in a name that
ends in `env`.
"""
import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
FOLDERS = ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME")

# A dict that must break the rule says why on its first line, after this
# mark, and its file is listed here.
MARK = "# child-env:"
MARKED = {"test_owner_boundary.py"}


def _parts(node, extras=frozenset(), joined=None):
    """(the keys, whether it starts from an environment) of a dict literal,
    a dict(...) call or two of them joined with `|`; None for any other
    node. A filtered copy may have dropped the three, and `x or {}` and the
    function's own **keywords (`extras`) may hold nothing: none of them
    counts as an environment it starts from. The dicts it is made of go in
    `joined`: they are judged with it."""
    joined = set() if joined is None else joined
    if isinstance(node, ast.Dict):
        keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
        starts = [v for k, v in zip(node.keys, node.values) if k is None]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        keys = {k.arg for k in node.keywords if k.arg}
        starts = node.args + [k.value for k in node.keywords if k.arg is None]
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        keys, starts = set(), [node.left, node.right]
        if not any(_parts(s) for s in starts):
            return None
    else:
        return None
    based = False
    for start in starts:
        inner = _parts(start, extras, joined)
        if inner:
            joined.add(start)
            keys, based = keys | inner[0], based or inner[1]
        elif not isinstance(start, (ast.DictComp, ast.BoolOp)):
            based = based or getattr(start, "id", None) not in extras
    return keys, based


def _is_environment(parent, keys) -> bool:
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
    names one of the three, starts from nothing and leaves another out."""
    lines, out, joined = source.splitlines(), [], set()

    def look(node, parent, extras):
        parts = None if node in joined else _parts(node, extras, joined)
        if parts:
            keys, based = parts
            missing = [f for f in FOLDERS if f not in keys]
            if missing and len(missing) < len(FOLDERS) and not based and _is_environment(parent, keys):
                out.append((node.lineno, missing, MARK in lines[node.lineno - 1]))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and node.args.kwarg:
            extras = extras | {node.args.kwarg.arg}
        # `{...} if x else None` and `e or {...}` are used where the whole is.
        parent = parent if isinstance(node, (ast.IfExp, ast.BoolOp)) else node
        for child in ast.iter_child_nodes(node):
            look(child, parent, extras)

    look(ast.parse(source), None, frozenset())
    return sorted(out)


def test_every_childs_environment_names_the_three_folders():
    wrong, marked = [], set()
    for path in sorted(TESTS.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if not any(f in source for f in FOLDERS) or path == Path(__file__).resolve():
            continue
        name = path.relative_to(TESTS).as_posix()
        for line, missing, mark in findings(source):
            if mark:
                marked.add(name)
            else:
                wrong.append(f"tests/{name}:{line}: add {' and '.join(missing)}")
    assert not wrong, ("a child's environment that names one of the three folders and starts from nothing also names "
                       "these, each in the test's temporary folder; without them the child uses the account's real "
                       "folders. To name all three is right in every case:\n"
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
    assert _missing('def r(**extra):\n    env = {"PATH": p, "EA_DIR": d, **extra}') == both
    assert _missing('run(cmd, env={"EA_DIR": d} if x else None)') == both
    assert _missing('run(cmd, env=e or {"EA_DIR": d})') == both
    assert _missing('env = {"PATH": p} | {"EA_DIR": d}') == both
    assert _missing('env = {**{"PATH": p}, "EA_DIR": d}') == both
    assert _missing('env = {"PATH": p, "EA_BOT_HOME": b}') == [["EA_DIR", "EA_PRIVATE_DIR"]]
    assert _missing('env = {**{k: v for k, v in os.environ.items() if keep(k)}, "EA_DIR": d}') == both


def test_what_the_lint_leaves_alone():
    for source in ('env = {"EA_DIR": d, "EA_PRIVATE_DIR": p, "EA_BOT_HOME": b, "PATH": x}',
                   'env = dict(os.environ, EA_DIR=d)', 'env = {**os.environ, "EA_DIR": d}', 'env = {**base, "EA_DIR": d}',
                   'env = {"PATH": p}',
                   'env = os.environ | {"PATH": p, "EA_DIR": d}',
                   'env = {**{"EA_PRIVATE_DIR": q, "EA_BOT_HOME": b}, "EA_DIR": d}',
                   'env = dict(os.environ, **{"PATH": p, "EA_DIR": d})',
                   'def r(**extra):\n    env = {**base, "EA_DIR": d, **extra}',
                   'ns = {"EA_DIR": d, "Path": Path}',                 # the globals of an exec
                   'assert env == {"HOME": h, "EA_DIR": d}',
                   'env.update({"EA_DIR": d})',
                   f'NAMES = {{"PATH": p, "EA_DIR": d}}  {MARK} names a file may not set'):
        assert _missing(source) == [], source
