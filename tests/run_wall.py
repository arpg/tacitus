#!/usr/bin/env python3
"""Discovery-based test wall: run EVERY tests/test_*.py (and botcore's
botcore/tests/test_*.py), however styled.

Discovery finds every test file, and the structural dead-zone checks
find tests that never run: defined below a file's __main__ guard, or
above it in a file whose runner never calls them.

Per file:
  - has `if __name__` -> run `python3 <file>`; else -> pytest -q.
  - FAIL on: nonzero exit, "N failed" with N>0, pytest failures, any
    top-level `def test_` BELOW the __main__ guard (dead zone), or one
    above it that the runner neither names nor reaches (it hands the
    file to pytest or walks its globals for test_ names).
Exit 0 only when every file passes. The post-commit hook calls this
once instead of maintaining a per-file block list.

Two lanes run at once: the browser files (test_webui*.py, each with its
own Chromium; they wait on a page far more than they compute) a few at a
time, and every other file several at a time (WALL_JOBS), each with a
temporary directory of its own and an EA tree and owner-private dir in
it (file_env), so two files' sandboxes never meet and none reaches the
owner's live trees. Every Python process a file starts carries an audit
hook (tests/live_paths/sitecustomize.py) that records each path it opens,
lists or writes under the real `~/.ea`, the real owner-private dir or the
resident's home; a file with any record is a failing file, whatever its
tests say (live_findings), save the one listed exception (LIVE_EXCEPTION).
WALL_LIVE_CHECK=off runs the wall without the hook. The
files in SERIAL share something a directory cannot separate (a fixed
port, the real home) and run one at a time after the rest. Each file's line
carries its time; a failing file's line is followed by its failing tests,
and its whole output is kept in LOG_DIR. A file slower than SOFT_LIMIT is
named at the end: split it by area before it nears TIMEOUT.

  python3 tests/run_wall.py            every file
  python3 tests/run_wall.py --changed [<base>]  only the files the change can
                                       affect: what differs from <base>
                                       (default origin/main), chosen from the
                                       import graph (tests/wall_select.py),
                                       with what it chose and why printed
  python3 tests/run_wall.py --record-map  run every file but the browser files
                                       under coverage and write tests/wall_map.json
                                       (what each test file executes, which
                                       --changed uses to choose fewer files;
                                       needs the `coverage` package)
  python3 tests/run_wall.py --browser  the browser files alone
  python3 tests/run_wall.py --no-browser  every file but the browser files
  python3 tests/run_wall.py --shift 7d    every file with the clock 7 days on
  python3 tests/run_wall.py --no-wait  fail at once when every browser slot is
                                       taken (default: wait)
  python3 tests/run_wall.py --max-wait S  give up waiting for a slot after S
                                       seconds (default 1200; exit 75)
  python3 tests/run_wall.py --help     this text; nothing runs
  WALL_JOBS=1 python3 tests/run_wall.py  every other file one at a time

The browser lane (and the stress run) takes one slot of a small pool per
machine (tests/heavy_lock.py); the other files take no lock. The deploy
hook's wall has a slot reserved for it. A run that waits for a slot
prints who holds them, and gives up after --max-wait seconds (default
1200) with exit 75. The full wall stays what a bare `run_wall.py` means;
CI runs it on every pull request, on main and in the deploy hook.

--shift (or WALL_CLOCK_SHIFT) moves the wall clock of every Python process
a file starts (tests/live_paths/_wall_clock.py): 7d, -1d, 36h, 600s. A
test that passes only near the day it was written fails under it. Every
file runs in the suite's zone (SUITE_ZONE) whatever TZ the shell sets;
WALL_TZ=<zone> runs them in another on purpose, where a file that states
its clocks in the suite's zone fails by design.
"""
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
TIMEOUT = 240
# While a map is recorded (--record-map): the folder that takes one data
# folder per test file, and the slower limit coverage needs.
COVER_DIR = ""
COVER_TIMEOUT_FACTOR = 4
# The zone the suite states its clocks in (tests/conftest.py SUITE_TZ).
SUITE_ZONE = "America/Denver"
# A file past this many seconds is named at the end of the run, long before
# it nears TIMEOUT (CONTRIBUTING.md, Tests).
SOFT_LIMIT = 90
# The browser files: the app's tests (tests/webui_browser.py has their fixtures).
BROWSER = "test_webui*.py"
# WALL_VERBOSE=1 prints the tail of a failing file's output, so a run on a
# machine no one is sitting at (a CI runner) still shows the traceback.
VERBOSE = bool(os.environ.get("WALL_VERBOSE"))
TAIL_LINES = 60
# A failing file's whole output, named by the file and this run's process
# (walls in several checkouts can run at once); a day later the next run
# removes it.
LOG_DIR = Path(os.environ.get("WALL_LOG_DIR") or Path(tempfile.gettempdir()) / f"tacitus-wall-{os.getuid()}")
LOG_KEEP_S = 86400
# Files that must not run beside another one, each with its reason.
SERIAL: dict = {}
# The audit hook's folder (its sitecustomize.py), first on every file's PYTHONPATH.
LIVE_HOOK = TESTS / "live_paths"
# The guard for the host tools no test may run (crontab, systemctl, pip,
# sudo but the resident child's, ...): tests/live_paths/guard/_guard.sh.
TOOL_GUARD = LIVE_HOOK / "guard"
_GUARD_DIR: list = []


def _mark(sandbox: str) -> None:
    """The sandbox is this wall's while it runs: no sweep removes it
    (tests/_tmp_retention.py)."""
    sys.path.insert(0, str(TESTS))
    import _tmp_retention
    _tmp_retention.mark_in_use(sandbox)


def tool_guard_dir() -> str:
    """This run's guard directory, first on every file's PATH: an entry
    for each guarded tool the host has (none for one it lacks, so a test
    sees the host's set of tools), each refusing a change to the host,
    logged as a live path, and answering a read as a clean host would. A
    test's stub goes before it; a stub that goes missing lands here, never
    on the host's tool (tests/live_paths/_tool_guard.py). Made once per
    process, removed when it exits."""
    if _GUARD_DIR and os.path.isdir(_GUARD_DIR[0]):
        return _GUARD_DIR[0]
    import atexit
    sys.path.insert(0, str(LIVE_HOOK))
    import _tool_guard
    d = tempfile.mkdtemp(prefix="wall-guard-")
    _mark(d)
    host = os.pathsep.join(p for p in os.environ.get("PATH", os.defpath).split(os.pathsep)
                           if p and os.path.realpath(p) not in (os.path.realpath(TOOL_GUARD), d))
    script = TOOL_GUARD / "_guard.sh"
    for name in _tool_guard.TOOLS:
        if shutil.which(name, path=host):
            entry = os.path.join(d, name)
            with open(entry, "w") as f:
                f.write(f'#!/bin/sh\nWALL_GUARD_READS=1 exec /bin/sh "{script}" "$0" "$@"\n')
            os.chmod(entry, 0o755)
    atexit.register(shutil.rmtree, d, True)
    _GUARD_DIR[:] = [d]
    return d
_PY_DIR: list = []


def python_shim_dir() -> str:
    """A directory whose `python3` runs this wall's own interpreter, put on
    every file's PATH: the shell scripts a test runs call a bare `python3`,
    which on a Mac is Apple's 3.9 unless something puts another first (CI's
    setup-python does; a contributor's shell may not). A wrapper script, not
    a link, so a virtual environment's interpreter keeps its packages. Made
    once per process, removed when it exits."""
    if _PY_DIR and os.path.isdir(_PY_DIR[0]):
        return _PY_DIR[0]
    import atexit
    d = tempfile.mkdtemp(prefix="wall-python-")
    _mark(d)
    entry = os.path.join(d, "python3")
    with open(entry, "w") as f:
        f.write(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    os.chmod(entry, 0o755)
    atexit.register(shutil.rmtree, d, True)
    _PY_DIR[:] = [d]
    return d


# The one test file that reads live data on purpose, and the one file it
# reads (its TERMS_FILE), in the real owner-private dir: the owner's own term
# list, which lives only on his machine, read to check that no tracked file
# spells a word from it. It opens the list for reading only where it exists,
# and no output carries a word of it. Any other open by that file, and any
# open of the list by another file, fails as any other live path does.
LIVE_EXCEPTION = ("test_no_owner_data.py", "owner-terms.txt")
# The resident user and its home where no account says otherwise
# (scripts/install/setup-ea-user.sh makes it there).
RESIDENT = "ea-bot"
RESIDENT_HOMES = ("/home/ea-bot", "/Users/ea-bot")
_PRINT = threading.Lock()


def _test_env() -> dict:
    """The environment for a test file: this one without git's repository
    variables (a hook exports GIT_DIR, GIT_INDEX_FILE and similar, and a
    fixture's git would otherwise act on the real repository), without the
    machine's Graph gate, in the zone
    the suite states its clocks in (conftest.SUITE_TZ) whatever TZ the
    shell names, or the one WALL_TZ names on purpose."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["TZ"] = env.get("WALL_TZ") or SUITE_ZONE
    # No test file asks the machine's own Graph gate (conftest.py says why);
    # set here too for a file that runs without pytest.
    env["EA_GRAPH_GATE_MARKER"] = "/nonexistent/ea-test-no-graph-gate"
    return env


def browser_jobs() -> int:
    """How many browser files run at once: WALL_BROWSER_JOBS, else half the
    CPUs the load average leaves free, at least one and at most four. On a
    busy machine the browser files run one at a time, beside the rest."""
    env = os.environ.get("WALL_BROWSER_JOBS", "")
    if env.isdigit() and int(env) > 0:
        return int(env)
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = 0.0
    # The CPUs this process may run on (a container's or a taskset's), where the system says.
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return max(1, min(4, round((cpus - load) / 2)))


def wall_jobs(browser_lane: bool = True) -> int:
    """How many non-browser files run at once: WALL_JOBS, else the CPUs
    less the browser lane's (all of them with no browser lane), at most
    eight. Not the load average: a wall run just before leaves its own
    load in it, and the next run then ran two at a time for no one's sake;
    too many at once only slows a file."""
    env = os.environ.get("WALL_JOBS", "")
    if env.isdigit() and int(env) > 0:
        return int(env)
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return max(1, min(8, cpus - (browser_jobs() if browser_lane else 0)))


def failing_tests(out: str) -> list:
    """The tests a file's output names as failed: pytest's FAILED and ERROR
    lines, and a script-style file's FAIL lines."""
    ids = re.findall(r"^(?:FAILED|ERROR) (\S+)", out, re.M)
    ids += re.findall(r"^\s*FAIL:?\s+([A-Za-z_][\w.\[\]-]*)", out, re.M)
    return list(dict.fromkeys(ids))


def _passwd_home() -> str:
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_dir


def owner_private_dir() -> str:
    """The real owner-private dir: `.ea-private` in this user's passwd
    home, as owner_trust.default_private_dir() puts it."""
    return os.path.join(_passwd_home(), ".ea-private")


def live_roots(env: dict | None = None) -> list:
    """The trees no test may open, list or write: the owner's `.ea` and
    `.ea-private` (in the passwd home and in the shell's HOME), the
    resident's home (its account's, else the default places), each also
    resolved (the owner's `.ea` is a link into the resident's home)."""
    import pwd
    env = os.environ if env is None else env
    homes = [_passwd_home()] + ([env["HOME"]] if env.get("HOME") else [])
    roots = [os.path.join(h, n) for h in homes for n in (".ea", ".ea-private")]
    try:
        roots.append(pwd.getpwnam(env.get("EA_RESIDENT_USER") or RESIDENT).pw_dir)
    except KeyError:
        pass
    roots += RESIDENT_HOMES
    out = []
    for r in roots:
        for p in (os.path.abspath(r), os.path.realpath(r)):
            if p not in out and p != os.sep:
                out.append(p)
    return out


def code_dirs() -> list:
    """What a test reads as code wherever it lives: the repository and the
    interpreter's own trees."""
    import site
    dirs = [str(TESTS.parent), sys.prefix, sys.base_prefix, sys.exec_prefix]
    try:
        dirs += site.getsitepackages() + [site.getusersitepackages()]
    except AttributeError:
        pass
    return list(dict.fromkeys(p for d in dirs if d for p in (os.path.abspath(d), os.path.realpath(d))))


def live_check_on(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("WALL_LIVE_CHECK") or "on").strip().lower() not in ("off", "0", "no")


def file_env(tmp: str, env: dict | None = None) -> dict:
    """The environment one test file runs in, set before its interpreter
    starts, as tests/conftest.py isolates a pytest run: a script-style
    file's imports bind their paths before any conftest runs, so the wall
    gives every file, whatever its style, its temporary directory, an EA
    tree, an owner-private dir (0700) and a resident home inside it, and no
    CLI probe; whatever the shell running the wall names (a developer's
    shell may name the live tree). With the live check on, the audit hook
    goes first on PYTHONPATH with the roots it watches and its log folder
    in the same directory. tests/test_run_wall_isolation.py is the
    tripwire."""
    env = dict(env or _test_env())
    # no symlinked ancestor (macOS keeps /var behind one), as conftest resolves its own
    tmp = os.path.realpath(tmp)
    ea, priv, bot = os.path.join(tmp, "ea"), os.path.join(tmp, "ea-private"), os.path.join(tmp, "resident-home")
    for d in (ea, bot):
        os.makedirs(d, exist_ok=True)
    os.makedirs(priv, mode=0o700, exist_ok=True)
    # the check's settings are this file's own, never a wall's above it
    paths = [p for p in (env.pop("PYTHONPATH", "") or "").split(os.pathsep) if p and p != str(LIVE_HOOK)]
    for key in ("WALL_LIVE_ROOTS", "WALL_LIVE_ALLOW", "WALL_LIVE_LOG", "WALL_LIVE_REPO"):
        env.pop(key, None)
    if live_check_on(env):
        env.update(WALL_LIVE_ROOTS=os.pathsep.join(live_roots(env)), WALL_LIVE_ALLOW=os.pathsep.join(code_dirs()),
                   WALL_LIVE_LOG=os.path.join(tmp, "live-paths"), WALL_LIVE_REPO=str(TESTS.parent))
    # the tool guard, the moved clock (--shift) and the live check ride one hook
    paths.insert(0, str(LIVE_HOOK))
    env["PYTHONPATH"] = os.pathsep.join(paths)
    guard = tool_guard_dir()
    shim = python_shim_dir()
    rest = [p for p in (env.get("PATH") or os.defpath).split(os.pathsep) if p and p not in (guard, shim)]
    env.update(PATH=os.pathsep.join([guard, shim] + rest), WALL_TOOL_GUARD=guard)
    env.setdefault("WALL_LIVE_LOG", os.path.join(tmp, "live-paths"))
    env.update(TMPDIR=tmp, TEMP=tmp, TMP=tmp, EA_DIR=ea, EA_PRIVATE_DIR=priv, EA_BOT_HOME=bot,
               EA_CLAUDE_PROBE="off")
    return env


def live_records(log_dir: str) -> list:
    """The audit hook's records in one file's log folder."""
    import json
    out = []
    for f in sorted(Path(log_dir).glob("*.jsonl")) if log_dir and os.path.isdir(log_dir) else ():
        for line in f.read_text(errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                out.append({"event": "?", "path": line[:200], "stack": []})
    return out


def _read_only(rec: dict) -> bool:
    mode, flags = rec.get("mode"), rec.get("flags")
    if isinstance(mode, str):
        return set(mode) <= set("rbt")
    return isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC
                                               | os.O_APPEND) == 0


def live_findings(path: Path, records: list) -> list:
    """The records that fail `path`: all of them, but the listed
    exception's one read (LIVE_EXCEPTION) by its own file."""
    name, allowed = LIVE_EXCEPTION
    terms = {os.path.join(d, allowed) for d in (owner_private_dir(), os.path.realpath(owner_private_dir()))}
    return [r for r in records
            if not (path.name == name and r.get("event") == "open" and r.get("path") in terms
                    and _read_only(r))]


def _via(rec: dict) -> str:
    """The product function nearest the open, else the nearest frame."""
    stack = rec.get("stack") or []
    code = [s for s in stack if not s.startswith(("tests/", "botcore/tests/"))]
    return (code or stack or ["?"])[0]


def live_report(findings: list) -> str:
    """One line per distinct path and function, for the file's output."""
    seen, lines = set(), ["", "LIVE PATHS opened (tests/live_paths/sitecustomize.py):"]
    for rec in findings:
        test = next((s for s in rec.get("stack") or [] if s.startswith(("tests/", "botcore/tests/"))), "")
        key = (rec.get("event"), rec.get("path"), _via(rec), test)
        if key in seen:
            continue
        seen.add(key)
        argv = " ".join(rec.get("argv") or [])
        lines.append(f"  {rec.get('event')} {rec.get('path')}  via {_via(rec)}  from {test or argv}")
    return "\n".join(lines) + "\n"


def check_file(path: Path, env: dict | None = None, keep: bool = True) -> tuple:
    """(ok, label, output) for one test file, run with a temporary
    directory of its own (file_env): removed when the file passes, kept
    for a look when it fails (unless not `keep`)."""
    # A literal prefix, so _tmp_retention removes a kept one after a day,
    # and never while this wall runs (mark_in_use).
    tmp = tempfile.mkdtemp(prefix="wall-file-")
    _mark(tmp)
    env = file_env(tmp, env)
    ok, label, out = _check_file(path, env)
    found = live_findings(path, live_records(env.get("WALL_LIVE_LOG", "")))
    if found:
        tools = [r for r in found if r.get("event") == "tool"]
        first = (tools or found)[0]
        what = (f"ran {len(tools)} host tool(s) a test must stub: {first.get('path')}" if tools else
                f"opened {len(found)} live path(s): {first.get('path')} via {_via(first)}")
        ok, label, out = False, what if ok else f"{label}; {what}", out + live_report(found)
    if ok or not keep:
        shutil.rmtree(tmp, ignore_errors=True)
    return ok, label, out


def unrun_tests(src: str) -> list:
    """The top-level tests a script-style file defines that its runner
    never runs: the runner (the __main__ block, and `main` when the block
    calls it) neither hands the file to pytest, nor walks the globals for
    test_ names, nor names the test."""
    import ast
    lines = src.splitlines()
    main_i = next((i for i, l in enumerate(lines) if l.startswith("if __name__")), None)
    if main_i is None:
        return []
    tree = ast.parse(src)
    tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    runner = "\n".join(lines[main_i:])
    if re.search(r"\bmain\(", runner):
        runner += "".join("\n" + (ast.get_source_segment(src, n) or "") for n in tree.body
                          if isinstance(n, ast.FunctionDef) and n.name == "main")
    if re.search(r"\bpytest\b|\bglobals\(\)", runner):
        return []
    return [t for t in tests if not re.search(rf"\b{t}\b", runner)]


def cover_command(path: Path, cmd: list) -> tuple:
    """(the command under coverage, its rcfile) for one file: a data
    folder of its own under COVER_DIR, children measured through the
    rcfile (COVERAGE_PROCESS_START), only files under the repo."""
    rel = str(path.relative_to(TESTS.parent)).replace("/", "@")
    d = Path(COVER_DIR) / rel
    d.mkdir(parents=True, exist_ok=True)
    rc = d / "rc"
    rc.write_text(f"[run]\nparallel = True\ndata_file = {d}/cov\npatch = subprocess\n"
                  f"include = {TESTS.parent}/*\nomit = */.venv/*, */site-packages/*\nplugins = wall_cover_opens\n")
    return [sys.executable, "-m", "coverage", "run", f"--rcfile={rc}"] + cmd[1:], str(rc)


def _check_file(path: Path, env: dict) -> tuple:
    src = path.read_text()
    lines = src.splitlines()
    main_i = next((i for i, l in enumerate(lines)
                   if l.startswith("if __name__")), None)
    if main_i is not None:
        dead = [l for i, l in enumerate(lines)
                if i > main_i and re.match(r"^def test_", l)]
        if dead:
            return False, f"{len(dead)} test(s) DEFINED BELOW the runner", ""
        unrun = unrun_tests(src)
        if unrun:
            return False, f"{len(unrun)} test(s) the runner never runs: {', '.join(unrun[:3])}", ""
        cmd = [sys.executable, str(path)]
    else:
        cmd = [sys.executable, "-m", "pytest", str(path), "-q"]
    run_env = dict(env or _test_env())
    limit = TIMEOUT
    if COVER_DIR:
        cmd, rc = cover_command(path, cmd)
        run_env["COVERAGE_PROCESS_START"] = rc
        run_env["PYTHONPATH"] = os.pathsep.join([run_env.get("PYTHONPATH", ""), str(TESTS / "cover_plugin")]).strip(os.pathsep)
        run_env["WALL_OPEN_LOG"] = os.path.join(os.path.dirname(rc), "opens")
        run_env["WALL_OPEN_ROOT"] = str(TESTS.parent) + os.sep
        limit = TIMEOUT * COVER_TIMEOUT_FACTOR
    priv = ""
    if not run_env.get("EA_PRIVATE_DIR"):
        # As tests/conftest.py does under pytest: no file reads or writes the
        # real owner-private dir, a script-style file (no conftest) included.
        priv = tempfile.mkdtemp(prefix="ea-private-test-")
        _mark(priv)
        run_env["EA_PRIVATE_DIR"] = priv
    try:
        # No terminal: code that would prompt (a Graph sign-in started from a
        # terminal waits for a browser) fails fast instead of hanging the wall.
        r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=limit, cwd=str(TESTS.parent), env=run_env)
    except subprocess.TimeoutExpired as e:
        out = e.stdout or b""  # bytes, whatever `text` says
        return False, f"TIMEOUT after {limit}s", out.decode(errors="replace") if isinstance(out, bytes) else out
    finally:
        if priv:
            shutil.rmtree(priv, ignore_errors=True)
    out = r.stdout + r.stderr
    m = re.search(r"(\d+) passed(?:, (\d+) failed)?", out)
    skipped = re.search(r"(\d+) skipped", out)
    if r.returncode != 0:
        tail = out.strip().splitlines()[-1][:80] if out.strip() else "no output"
        return False, f"exit {r.returncode}: {tail}", out
    if m and m.group(2) and int(m.group(2)) > 0:
        return False, f"{m.group(2)} failed", out
    if re.search(r"OVERALL:.*\[FAIL\]", out):
        return False, "OVERALL [FAIL]", out
    label = (f"{m.group(1)} passed" if m else
             "ok" if r.returncode == 0 else "?")
    om = re.search(r"OVERALL: (\d+)/(\d+)", out)
    if om:
        label = f"{om.group(1)}/{om.group(2)}"
    if skipped and m:
        label += f", {skipped.group(1)} skipped"
    return True, label, out


def report(path: Path, ok: bool, label: str, out: str, took: float) -> None:
    """One file's line; for a failure, its failing tests, where its output
    is kept and, with WALL_VERBOSE, the output's tail."""
    lines = [f"  {'✅' if ok else '❌'} {path.name:38s} {label}  ({took:.0f} s)"]
    if not ok:
        lines += [f"      ❌ {t}" for t in failing_tests(out)[:20]]
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            log = LOG_DIR / f"{path.stem}.{os.getpid()}.log"
            log.write_text(out)
            lines.append(f"      output: {log}")
        except OSError:
            pass
        if VERBOSE:
            lines += [f"      | {line}" for line in out.splitlines()[-TAIL_LINES:]]
    with _PRINT:
        print("\n".join(lines), flush=True)


def shift_env(env: dict, shift: str) -> None:
    """Set `env` to run every file `shift` on (tests/live_paths/_wall_clock.py).
    ValueError for a shift that is none."""
    sys.path.insert(0, str(LIVE_HOOK))
    import _wall_clock
    _wall_clock.parse(shift)
    env["WALL_CLOCK_SHIFT"] = shift


def shift_arg(argv: list) -> str:
    """The value of --shift (`--shift 7d` or `--shift=7d`), else ""."""
    for i, a in enumerate(argv):
        if a.startswith("--shift="):
            return a.split("=", 1)[1]
        if a == "--shift" and i + 1 < len(argv):
            return argv[i + 1]
    return ""


FLAGS = {"--browser", "--no-browser", "--no-wait", "--record-map", "-h", "--help"}


def parse_args(argv: list) -> dict:
    """The command line: {"browser", "no_browser", "no_wait", "help",
    "shift", "changed"} (`changed` is None, or the base), or ValueError
    naming the argument that is none. `--shift`'s value may start with a
    dash (`--shift -1d`); `--changed`'s base is optional."""
    out = {"browser": False, "no_browser": False, "no_wait": False, "help": False, "shift": "", "changed": None,
           "record_map": False, "max_wait": 1200.0}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--shift":
            if i + 1 >= len(argv):
                raise ValueError("--shift needs a value: 7d, -1d, 36h, 600s")
            out["shift"], i = argv[i + 1], i + 1
        elif a.startswith("--shift="):
            out["shift"] = a.split("=", 1)[1]
        elif a == "--max-wait" or a.startswith("--max-wait="):
            v = a.split("=", 1)[1] if "=" in a else (argv[i + 1] if i + 1 < len(argv) else "")
            try:
                out["max_wait"] = float(v)
            except ValueError:
                raise ValueError("--max-wait needs a number of seconds")
            i += 0 if "=" in a else 1
        elif a == "--changed":
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                out["changed"], i = argv[i + 1], i + 1
            else:
                out["changed"] = "origin/main"
        elif a.startswith("--changed="):
            out["changed"] = a.split("=", 1)[1] or "origin/main"
        elif a in FLAGS:
            out[{"--browser": "browser", "--no-browser": "no_browser", "--no-wait": "no_wait",
                 "--record-map": "record_map", "-h": "help", "--help": "help"}[a]] = True
        else:
            raise ValueError(f"unknown argument {a!r} (python3 tests/run_wall.py --help)")
        i += 1
    return out


def main(argv: list | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(argv)
    except ValueError as e:
        print(f"  {e}", file=sys.stderr)
        return 2
    if opts["help"]:
        print(__doc__)
        return 0
    sys.path.insert(0, str(TESTS))
    import heavy_lock
    try:
        return _run(argv, opts)
    except heavy_lock.Busy as e:
        print(f"  not run: {e}", file=sys.stderr)
        return 75


def _run(argv: list, opts: dict) -> int:
    sys.path.insert(0, str(TESTS))
    import _tmp_retention
    _tmp_retention.prune()
    import heavy_lock
    for old in LOG_DIR.glob("*.log") if LOG_DIR.is_dir() else ():
        try:
            if time.time() - old.stat().st_mtime > LOG_KEEP_S:
                old.unlink()
        except OSError:
            pass
    global COVER_DIR
    if opts["record_map"]:
        if opts["changed"] is not None or opts["browser"] or opts["shift"]:
            print("  --record-map runs the whole wall alone: no --changed, --browser or --shift", file=sys.stderr)
            return 2
        try:
            import coverage  # noqa: F401
        except ImportError:
            print("  --record-map needs the coverage package (pip install coverage)", file=sys.stderr)
            return 2
        opts["no_browser"] = True
        COVER_DIR = tempfile.mkdtemp(prefix="wall-cover-")
        _mark(COVER_DIR)
    env = _test_env()
    print(f"  python3 on every file's PATH is this interpreter: {sys.executable}", flush=True)
    shift = opts["shift"] or (env.get("WALL_CLOCK_SHIFT") or "").strip()
    if shift:
        try:
            shift_env(env, shift)
        except ValueError:
            print(f"  --shift {shift!r} is not a shift: 7d, -1d, 36h, 600s", file=sys.stderr)
            return 2
        print(f"  every Python process's clock runs {shift} on", flush=True)
    files = sorted(p for p in TESTS.glob("test_*.py")) + \
        sorted((TESTS.parent / "botcore" / "tests").glob("test_*.py"))
    if opts["changed"] is not None:
        import wall_select
        sel, _ = wall_select.choose(["--changed", opts["changed"]], TESTS.parent)
        keep = {str(p) for p in sel.tests}
        files = [p for p in files if str(p.relative_to(TESTS.parent)) in keep]
        for line in sel.lines:
            print(f"  {line}", flush=True)
    browser = [] if opts["no_browser"] else [p for p in files if p.match(BROWSER)]
    rest = [] if opts["browser"] else [p for p in files if not p.match(BROWSER)]
    jobs, rest_jobs = browser_jobs(), wall_jobs(browser_lane=bool(browser))
    alone = [p for p in rest if p.name in SERIAL]
    rest = [p for p in rest if p.name not in SERIAL]
    print(f"  {len(browser)} browser files, {jobs} at a time, beside {len(rest)} other files "
          f"{rest_jobs} at a time, then {len(alone)} alone", flush=True)
    took: dict = {}
    failures = []

    def run(path: Path) -> None:
        t = time.monotonic()
        ok, label, out = check_file(path, env)
        took[path] = time.monotonic() - t
        report(path, ok, label, out, took[path])
        if not ok:
            failures.append(path)

    t0 = time.monotonic()
    # The largest files first (a rough guide to the slowest), so one long
    # file does not finish last alone.
    rest.sort(key=lambda p: -p.stat().st_size)
    with ThreadPoolExecutor(max_workers=jobs) as pool, \
            ThreadPoolExecutor(max_workers=rest_jobs) as rest_pool:
        rest_futures = [rest_pool.submit(run, p) for p in rest]
        # Only the browser lane takes a slot; the other files run meanwhile.
        try:
            with heavy_lock.hold("the browser lane", wait=not opts["no_wait"], max_wait=opts["max_wait"]) \
                    if browser else contextlib.nullcontext():
                for f in [pool.submit(run, p) for p in browser]:
                    f.result()
        finally:
            for f in rest_futures:
                f.result()
    for path in alone:
        run(path)
    n = len(browser) + len(rest) + len(alone)
    for path in sorted(took, key=took.get, reverse=True):
        if took[path] > SOFT_LIMIT:
            print(f"  ⚠  {path.name} took {took[path]:.0f} s, past the soft limit of {SOFT_LIMIT} s: "
                  "split it by area (CONTRIBUTING.md, Tests)")
    print(f"\n  wall: {n - len(failures)}/{n} files clean in {time.monotonic() - t0:.0f} s")
    if COVER_DIR:
        import wall_map
        data = wall_map.build(Path(COVER_DIR), TESTS.parent)
        out = wall_map.write(data, TESTS.parent)
        shutil.rmtree(COVER_DIR, ignore_errors=True)
        print(f"  map: {len(data['tests'])} test files, {len(data['files'])} source files -> {out}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
