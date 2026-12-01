"""No test picks a port by binding port 0 and letting the socket go.

A port read from a socket the test then closes is free for any process
until the test uses it: another test file running beside it (the wall
runs several at once), or an outgoing connection given it as its own
port, takes it first, and the test fails or talks to a stranger. A test
binds port 0 where its server listens and reads the port back, or keeps
the socket bound (not listening) for as long as it needs a port nobody
answers on.

The check reads every test file's syntax for the three shapes of a
released port:
  A. a return or yield of `s.getsockname()` inside `with ... as s`;
  B. a name set from `s.getsockname()` inside `with ... as s`, used after
     the block;
  C. a name set from `s.getsockname()`, then `s.close()`, then the name
     used, in one block.
ALLOWED names each file and function that may, with its reason.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED = {
    # A port that refuses: macOS answers a connection to a bound port that
    # does not listen with silence, so the probe's "refused" case needs the
    # port let go.
    ("tests/test_resident_netpolicy.py", "loopback_services"):
        "the refused port must be unbound: macOS stays silent on a bound one",
    # The browser lane's relay fixture: its web front end takes its public
    # address, port included, before it starts and binds. That lane's own
    # files, changed with it.
    ("tests/webui_browser.py", "_free_port"):
        "the browser lane's web front end needs its public address before it binds",
}


def _files() -> list[Path]:
    """The repository's own test files (tests/repo_files.py): never a copy
    in another worktree or an ignored folder of a developer's checkout."""
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    import repo_files
    return repo_files.files("*.py", "tests", ROOT) + repo_files.files("*.py", "botcore/tests", ROOT)


def _is_sockname(node, name: str) -> bool:
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "getsockname" and isinstance(n.func.value, ast.Name)
               and n.func.value.id == name for n in ast.walk(node))


def _bound_to_zero(body, name: str) -> bool:
    for n in ast.walk(ast.Module(body=body, type_ignores=[])):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "bind"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == name and n.args
                and isinstance(n.args[0], ast.Tuple) and n.args[0].elts
                and isinstance(n.args[0].elts[-1], ast.Constant) and n.args[0].elts[-1].value == 0):
            return True
    return False


def _names_used(stmts) -> set:
    return {n.id for s in stmts for n in ast.walk(s) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}


def _set_from_sockname(stmt, sock: str) -> set:
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _is_sockname(stmt.value, sock):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    return set()


def _closes(stmt, sock: str) -> bool:
    return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Attribute) and stmt.value.func.attr == "close"
            and isinstance(stmt.value.func.value, ast.Name) and stmt.value.func.value.id == sock)


def _sub_blocks(stmt) -> list:
    """The statement lists nested in a statement (not in a nested def)."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return []
    out = [getattr(stmt, f) for f in ("body", "orelse", "finalbody") if getattr(stmt, f, None)]
    return out + [h.body for h in getattr(stmt, "handlers", None) or []]


def released_ports(tree: ast.AST) -> list[tuple[str, int, str]]:
    """(function, line, shape) for each released port in a module."""
    found = []

    def block(fn: str, stmts: list) -> None:
        for i, stmt in enumerate(stmts):
            rest = stmts[i + 1:]
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                inner = ast.Module(body=stmt.body, type_ignores=[])
                for item in stmt.items:
                    var = item.optional_vars
                    if not isinstance(var, ast.Name) or not _bound_to_zero(stmt.body, var.id):
                        continue
                    for n in ast.walk(inner):
                        if isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and n.value is not None \
                                and _is_sockname(n.value, var.id):
                            found.append((fn, n.lineno, "A"))
                    names = set().union(*(_set_from_sockname(n, var.id) for n in ast.walk(inner)))
                    if names & _names_used(rest):
                        found.append((fn, stmt.lineno, "B"))
            socks = {n.func.value.id for n in ast.walk(stmt) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Attribute) and n.func.attr == "getsockname"
                     and isinstance(n.func.value, ast.Name)}
            for sock in socks:
                names = _set_from_sockname(stmt, sock)
                if not names or not _bound_to_zero(stmts[:i + 1], sock):
                    continue
                k = next((k for k, r in enumerate(rest) if _closes(r, sock)), None)
                if k is not None and names & _names_used(rest[k + 1:]):
                    found.append((fn, rest[k].lineno, "C"))
            for sub in _sub_blocks(stmt):
                block(fn, sub)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            block(node.name, node.body)
    return found


def test_no_test_takes_a_port_from_a_socket_it_let_go():
    hits, seen = [], set()
    for path in _files():
        rel = str(path.relative_to(ROOT))
        try:
            tree = ast.parse(path.read_text(errors="replace"))
        except SyntaxError:
            continue
        for fn, line, shape in released_ports(tree):
            seen.add((rel, fn))
            if (rel, fn) not in ALLOWED:
                hits.append(f"{rel}:{line} {fn} (shape {shape})")
    assert not hits, ("a port read from a socket the test let go (bind port 0 where the server "
                      "listens, or keep the socket bound):\n" + "\n".join(hits))
    assert set(ALLOWED) <= seen, f"an allowed entry no longer matches: {set(ALLOWED) - seen}"


def test_the_check_finds_each_shape_and_passes_a_held_port():
    def shapes(src):
        return sorted(s for _f, _l, s in released_ports(ast.parse(src)))
    assert shapes("def f():\n    with socket.socket() as s:\n        s.bind(('127.0.0.1', 0))\n"
                  "        return s.getsockname()[1]\n") == ["A"]
    assert shapes("def f():\n    with socket.socket() as s:\n        s.bind(('127.0.0.1', 0))\n"
                  "        port = s.getsockname()[1]\n    serve(port)\n") == ["B"]
    assert shapes("def f():\n    s = socket.socket()\n    s.bind(('127.0.0.1', 0))\n"
                  "    port = s.getsockname()[1]\n    s.close()\n    yield port\n") == ["C"]
    held = ("def f():\n    s = socket.socket()\n    s.bind(('127.0.0.1', 0))\n"
            "    port = s.getsockname()[1]\n    yield port\n    s.close()\n")
    listening = ("def f():\n    with socket.socket() as s:\n        s.bind(('127.0.0.1', 0))\n"
                 "        s.listen()\n        port = s.getsockname()[1]\n        serve(s, port)\n")
    fixed = "def f():\n    with socket.socket() as s:\n        s.bind(('127.0.0.1', 8470))\n        return 1\n"
    assert shapes(held) == shapes(listening) == shapes(fixed) == []
