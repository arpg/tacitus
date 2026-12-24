"""No program the mail mediator runs tests a lock by its holder's pid.

On a host with systemd 257 or later the mediator's unit has a process list
of its own (`PrivatePIDs=yes`). A program it runs, as the owner or as the
assistant's account, sees no process from outside the unit, so a check of
`os.kill(pid, 0)` or a look for `/proc/<pid>` takes a live holder outside
the unit for a dead one and breaks its lock. A lock there is an `flock`.

The test reads every module the mediator can run (its tool tables and what
they import from `preprocessor/`) and fails on a pid-based check that is not
on the short list below, each with the reason it is safe.

The scan is by shape and is not complete: it knows the shapes listed in
`pid_checks` and cannot follow a pid through a variable (`os.kill(pid, sig)`
with a name for the signal), a shell string such as `kill -0 %d`, a `/proc` prefix held in a variable or a default parameter, an
importlib load, a program a tool starts by path, relative imports, or the
files of `botcore/`. A new shape of the same class gets a line in
`pid_checks` and one in the self-test.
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
SAFE: dict[tuple[str, str], str] = {
    ("codex_harness", "['pgrep', '-f', f'run-job {path}']"):
        "run_queued, its only caller, runs from the bot and cron, never in the mediator's unit",
    ("pdf_child", "['/bin/ps', '-o', 'rss=', '-p', str(int(pid))]"):
        "reads the memory of a process group the program started itself, on macOS; it holds no lock",
}

LIVENESS_PROGRAMS = {"pgrep", "pidof", "ps"}
PID_EXISTS_NAMES = {"pid_exists", "getpgid", "pidfd_open"}
PATH_BUILDERS = {"join", "Path", "PurePath", "PosixPath", "PurePosixPath"}

PID_PATH = re.compile(r"/proc/(\{\}|\d|%)")


def _template(node: ast.AST) -> str | None:
    """A string with `{}` for each formatted part, or None for other nodes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(p.value if isinstance(p, ast.Constant) else "{}" for p in node.values)
    return None


def _callee(call: ast.Call) -> str | None:
    """The name a call goes by: `kill` for `kill(...)` and `os.kill(...)`."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return None


def _signal_is_zero(call: ast.Call) -> bool:
    """A `kill`-style call whose signal is the constant 0, given by position
    or as the `sig` or `signal` keyword."""
    sig = call.args[1] if len(call.args) == 2 else None
    for kw in call.keywords:
        if kw.arg in ("sig", "signal"):
            sig = kw.value
    return isinstance(sig, ast.Constant) and sig.value == 0 and not isinstance(sig.value, bool)


def _is_liveness_argv(elts: list[ast.expr]) -> bool:
    """An argv list that asks the process table: `pgrep ...`, `pidof ...`,
    `ps ...` or `kill -0 ...`."""
    head = elts[0]
    if not (isinstance(head, ast.Constant) and isinstance(head.value, str)):
        return False
    prog = head.value.rsplit("/", 1)[-1]
    if prog in LIVENESS_PROGRAMS:
        return True
    return prog == "kill" and any(isinstance(e, ast.Constant) and e.value == "-0" for e in elts[1:])


def pid_checks(source: str) -> list[tuple[int, str]]:
    """(line, source text) of each liveness test by pid in `source`: a
    signal 0 sent to a pid, a `/proc/<pid>` path built from a variable."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fname = _callee(node)
            if fname in ("kill", "killpg") and _signal_is_zero(node):
                found.append((node.lineno, ast.unparse(node)))
                continue
            if (fname == "Process" and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "psutil"):
                found.append((node.lineno, ast.unparse(node)))
                continue
            if fname in PID_EXISTS_NAMES:
                found.append((node.lineno, ast.unparse(node)))
                continue
            if (fname in PATH_BUILDERS and len(node.args) >= 2
                    and _template(node.args[0]) == "/proc"
                    and not all(isinstance(a, ast.Constant) for a in node.args[1:])):
                found.append((node.lineno, ast.unparse(node)))
                continue
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts and _is_liveness_argv(node.elts):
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


def table_modules() -> set[str]:
    """The modules named by the mediator's three tool tables."""
    import mail_mediator as MM
    return ({Path(p).stem for table in (MM.TOOLS, MM.RESIDENT_NET_TOOLS) for p in table.values()}
            | set(MM.RESIDENT_BROWSER_TOOLS))


def imported_modules(source: str) -> set[str]:
    """The top-level module names `source` imports, with the names of a
    `from preprocessor import a, b` line as modules."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module.split(".")[0])
            if node.module == "preprocessor":
                found.update(a.name for a in node.names)
    return found


def mediator_modules() -> set[str]:
    """The `preprocessor/` modules the mediator can run: itself, each tool
    of its tables and each module they import, followed to the end."""
    todo = set(table_modules())
    todo.add("mail_mediator")
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        path = PRE / f"{name}.py"
        if name in seen or not path.exists():
            continue
        seen.add(name)
        todo.update(imported_modules(path.read_text()))
    return seen


def test_the_scanner_finds_each_form_of_a_pid_test():
    assert pid_checks("import os\nos.kill(pid, 0)\n")
    assert pid_checks("import os\nos.kill(int(p), 0)\n")
    assert pid_checks("x = open(f'/proc/{pid}/status')\n")
    assert pid_checks("x = '/proc/%d/status' % pid\n")
    assert pid_checks("from pathlib import Path\nx = Path('/proc') / str(pid)\n")
    assert pid_checks("x = '/proc/' + str(pid)\n")
    assert pid_checks("import subprocess\nsubprocess.run(['pgrep', '-f', name])\n")
    assert pid_checks("import subprocess\nsubprocess.run(['/usr/bin/pidof', name])\n")
    assert pid_checks("import subprocess\nsubprocess.run(['ps', '-p', str(pid)])\n")
    assert pid_checks("import subprocess\nsubprocess.run(['kill', '-0', str(pid)])\n")
    assert pid_checks("import os\nx = os.path.join('/proc', str(pid))\n")
    assert pid_checks("from pathlib import Path\nx = Path('/proc', str(pid))\n")
    assert pid_checks("from os import kill\nkill(pid, 0)\n")
    assert pid_checks("import psutil\npsutil.pid_exists(pid)\n")
    assert pid_checks("import os\nos.killpg(pgid, 0)\n")
    assert pid_checks("import os\nos.kill(pid=p, sig=0)\n")
    assert pid_checks("import os\nos.kill(p, sig=0)\n")
    assert pid_checks("import psutil\npsutil.Process(pid).is_running()\n")
    assert pid_checks("import os\nos.getpgid(pid)\n")
    assert pid_checks("import os\nos.pidfd_open(pid)\n")
    # a signal that ends a process, and a read of the process's own entries, are not tests
    assert not pid_checks("import os, signal\nos.kill(pid, signal.SIGTERM)\n")
    assert not pid_checks("x = open('/proc/self/status')\ny = open('/proc/net/tcp')\n")
    assert not pid_checks("import os\nx = os.path.join('/proc', 'net', 'tcp')\n")
    assert not pid_checks("import os, signal\nos.killpg(pgid, signal.SIGKILL)\n")
    assert not pid_checks("import multiprocessing\nmultiprocessing.Process(target=f)\n")
    assert not pid_checks("import subprocess\nsubprocess.run(['ls', '-l'])\n")
    assert not pid_checks("import subprocess\nsubprocess.run(['kill', str(pid)])\n")


def test_the_walk_reaches_the_modules_the_mediator_runs():
    mods = mediator_modules()
    assert {"mail_mediator", "graph_actions", "draft_lock", "mail_mediation"} <= mods
    assert len(mods) > 50, "the walk follows imports, not only the tables"
    assert table_modules() <= mods, "every module a tool table names is in the walk"
    assert {"web_browser", "poll_filler"} <= table_modules(), "the resident browser tools are read as a table"


def test_the_walk_follows_a_package_import():
    assert imported_modules("from preprocessor import alpha, beta\nimport gamma.sub\nfrom delta import x\n") == {
        "preprocessor", "alpha", "beta", "gamma", "delta"}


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
