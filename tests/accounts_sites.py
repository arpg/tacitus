"""Where the code takes its Graph client: every `import graph_client` (and
calendar_people's `_mod("graph_client")`) and every `accounts.mail()` or
`accounts.calendar()` call in the repository's running code, each with the
function it sits in and the exception handlers around it.

tests/test_accounts.py compares the sites of today's tree with
tests/fixtures/accounts_call_sites.json, the `import graph_client` sites of
the tree before the accounts seam. `python3 tests/accounts_sites.py` prints
the current tree's sites as that file holds them.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"tests", ".git", ".venv", "node_modules", "__pycache__", "docs"}
# The seam's own import of graph_client is the one every routed site reaches.
SEAM = Path("preprocessor") / "accounts.py"


def _tracked(root: Path) -> list[Path] | None:
    """The repository's tracked .py files, or None outside a checkout. An
    untracked tree inside the checkout (an agent's worktree under .claude,
    a local note) is not running code."""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--", "*.py"],
                           capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return [root / f for f in r.stdout.decode().split("\0") if f]


def source_files(root: Path = REPO) -> list[Path]:
    tracked = _tracked(root)
    import repo_files
    candidates = sorted(tracked) if tracked is not None else repo_files.files("*.py", root=root)
    out = []
    for p in candidates:
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS or part.startswith(".") for part in rel.parts[:-1]) or rel == SEAM:
            continue
        out.append(p)
    return out


def _handler_names(handler: ast.ExceptHandler) -> str:
    if handler.type is None:
        return "<bare>"
    return ast.unparse(handler.type)


def _graph_import(node) -> bool:
    if isinstance(node, ast.Import):
        return any(a.name == "graph_client" for a in node.names)
    if isinstance(node, ast.ImportFrom):
        return (node.module == "graph_client"
                or (node.module == "preprocessor" and any(a.name == "graph_client" for a in node.names)))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_mod", "__import__"):
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "graph_client"
    return False


def _accounts_call(node) -> str:
    """"mail" or "calendar" for an accounts.mail()/calendar() call, else ""."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("mail", "calendar")):
        return ""
    base = node.func.value
    if isinstance(base, ast.Name) and base.id == "accounts":
        return node.func.attr
    if (isinstance(base, ast.Call) and isinstance(base.func, ast.Name) and base.func.id == "_mod"
            and base.args and isinstance(base.args[0], ast.Constant) and base.args[0].value == "accounts"):
        return node.func.attr
    return ""


def sites(root: Path = REPO) -> dict:
    """{"graph_client": [...], "accounts": [...]}: each site as
    {"file", "scope", "handlers"} (and "kind" for an accounts call).
    `scope` is the enclosing function's dotted name or "<module>";
    `handlers` are the handlers of each try whose body holds the site,
    innermost first."""
    out = {"graph_client": [], "accounts": []}
    for path in source_files(root):
        try:
            tree = ast.parse(path.read_text(), filename=str(path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = str(path.relative_to(root))

        def walk(node, scope, handlers):
            if _graph_import(node):
                out["graph_client"].append({"file": rel, "scope": ".".join(scope) or "<module>",
                                            "handlers": list(handlers)})
            kind = _accounts_call(node)
            if kind:
                out["accounts"].append({"file": rel, "scope": ".".join(scope) or "<module>",
                                        "handlers": list(handlers), "kind": kind})
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope = scope + [node.name]
            if isinstance(node, ast.Try):
                inner = [[_handler_names(h) for h in node.handlers]] + handlers
                for child in node.body:
                    walk(child, scope, inner)
                for child in node.handlers + node.orelse + node.finalbody:
                    walk(child, scope, handlers)
                return
            for child in ast.iter_child_nodes(node):
                walk(child, scope, handlers)

        walk(tree, [], [])
    for key in out:
        out[key].sort(key=lambda s: (s["file"], s["scope"], json.dumps(s["handlers"])))
    return out


if __name__ == "__main__":
    json.dump(sites()["graph_client"], sys.stdout, indent=1)
    print()
