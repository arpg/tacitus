"""No program the mail mediator runs tests a lock by its holder's pid.

On a host with systemd 257 or later the mediator's unit has a process list
of its own (`PrivatePIDs=yes`). A program it runs, as the owner or as the
assistant's account, sees no process from outside the unit, so a check of
`os.kill(pid, 0)` or a look for `/proc/<pid>` takes a live holder outside
the unit for a dead one and breaks its lock. A lock there is an `flock`.

The test reads every module the mediator can run (its tool tables and what
they import from `preprocessor/`) and fails on a pid-based check that is not
on the short list below, each with the reason it is safe.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PRE = REPO / "preprocessor"
sys.path.insert(0, str(PRE))

# (module, source of the check) -> why a process list of its own does not matter.
SAFE: dict[tuple[str, str], str] = {}

PID_PATH = re.compile(r"/proc/(\{\}|\d|%)")


def _template(node: ast.AST) -> str | None:
    """A string with `{}` for each formatted part, or None for other nodes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(p.value if isinstance(p, ast.Constant) else "{}" for p in node.values)
    return None


def pid_checks(source: str) -> list[tuple[int, str]]:
    """(line, source text) of each liveness test by pid in `source`: a
    signal 0 sent to a pid, a `/proc/<pid>` path built from a variable."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "kill" and len(node.args) == 2
                and isinstance(node.args[1], ast.Constant) and node.args[1].value == 0):
            found.append((node.lineno, ast.unparse(node)))
            continue
        text = _template(node)
        if text is not None and PID_PATH.search(text):
            found.append((node.lineno, ast.unparse(node)))
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div, ast.Mod)):
            left = _template(node.left)
            if left is None and isinstance(node.left, ast.Call) and node.left.args:
                left = _template(node.left.args[0])  # Path("/proc") / pid
            if left is not None and left.rstrip("/").endswith("/proc") and not isinstance(node.right, ast.Constant):
                found.append((node.lineno, ast.unparse(node)))
    return found


def mediator_modules() -> set[str]:
    """The `preprocessor/` modules the mediator can run: itself, each tool
    of its tables and each module they import, followed to the end."""
    import mail_mediator as MM
    todo = {Path(p).stem for table in (MM.TOOLS, MM.RESIDENT_NET_TOOLS) for p in table.values()}
    todo.add("mail_mediator")
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        path = PRE / f"{name}.py"
        if name in seen or not path.exists():
            continue
        seen.add(name)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                todo.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                todo.add(node.module.split(".")[0])
    return seen


def test_the_scanner_finds_each_form_of_a_pid_test():
    assert pid_checks("import os\nos.kill(pid, 0)\n")
    assert pid_checks("import os\nos.kill(int(p), 0)\n")
    assert pid_checks("x = open(f'/proc/{pid}/status')\n")
    assert pid_checks("x = '/proc/%d/status' % pid\n")
    assert pid_checks("from pathlib import Path\nx = Path('/proc') / str(pid)\n")
    assert pid_checks("x = '/proc/' + str(pid)\n")
    # a signal that ends a process, and a read of the process's own entries, are not tests
    assert not pid_checks("import os, signal\nos.kill(pid, signal.SIGTERM)\n")
    assert not pid_checks("x = open('/proc/self/status')\ny = open('/proc/net/tcp')\n")


def test_the_walk_reaches_the_modules_the_mediator_runs():
    mods = mediator_modules()
    assert {"mail_mediator", "graph_actions", "draft_lock", "mail_mediation"} <= mods
    assert len(mods) > 50, "the walk follows imports, not only the tables"


def test_no_program_the_mediator_runs_tests_a_lock_by_a_pid():
    bad = []
    for name in sorted(mediator_modules()):
        for line, src in pid_checks((PRE / f"{name}.py").read_text()):
            if (name, src) not in SAFE:
                bad.append(f"preprocessor/{name}.py:{line}: {src}")
    assert not bad, (
        "a pid test runs in a process list of its own (PrivatePIDs=yes) and sees no process "
        "outside the unit; use an flock, or list the place in SAFE with the reason:\n" + "\n".join(bad))


def test_every_safe_entry_still_matches_a_check():
    mods = mediator_modules()
    stale = []
    for (name, src), why in SAFE.items():
        assert why.strip(), f"{name}: an entry needs its reason"
        if name not in mods or src not in {s for _l, s in pid_checks((PRE / f"{name}.py").read_text())}:
            stale.append(f"{name}: {src}")
    assert not stale, "entries of SAFE that match nothing:\n" + "\n".join(stale)
