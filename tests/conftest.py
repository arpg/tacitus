"""Shared pytest fixtures.

Script-style test files (they run under `python3 tests/<file>.py`, which is
how the test wall runs any file with a __main__ block) hand every test a
fresh temporary directory as `d`. Under pytest the same tests get it here.

Many test files set os.environ["EA_DIR"] when they are imported. The wall
gives each file its own process; one pytest process imports every file
before it runs any test, so the last file's EA_DIR would be the one every
test sees. The value each file set is recorded as it is collected and put
back while that file's tests run.
"""
import os
import tempfile

import pytest

# Temp paths with no symlinked ancestor: the tree checks open each component
# without following a link, and macOS keeps /var behind one.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())

# A hook exports git's repository variables (GIT_DIR, GIT_INDEX_FILE,
# GIT_WORK_TREE, ...). Fixtures build their own repos with plain git, which
# would act on the real repository under them, so no test inherits any.
for _name in [n for n in os.environ if n.startswith("GIT_")]:
    del os.environ[_name]

# A machine with the Graph gate installed (docs/security-model.md, The Graph gate)
# sends graph_client's requests to the gate, which holds the real sign-in.
# A test's stub of `requests` is never reached there, so a test would ask
# the live gate. No test sees the machine's gate: the marker it reads is a
# path that does not exist. A test of the gate itself names its own.
os.environ["EA_GRAPH_GATE_MARKER"] = os.path.join(tempfile.tempdir, "ea-test-no-graph-gate")
# The owner's own Outlook sign-in also reads root's marker at its fixed
# path, which no environment variable moves (graph_gate_client.installed,
# outlook_signin.gate_installed). As graph_gate_client loads, under either
# name, its module attribute is pointed at the same missing path, so no
# test sees that marker either. The hook imports nothing itself: a lane
# without `requests` (which the module needs) collects as before.
import importlib.abc as _importlib_abc
import sys as _sys

_NO_GATE = os.environ["EA_GRAPH_GATE_MARKER"]


class _NoRootGateLoader(_importlib_abc.Loader):
    """graph_gate_client's own loader, then ROOT_MARKER at _NO_GATE."""

    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        module.ROOT_MARKER = _NO_GATE


class _NoRootGate(_importlib_abc.MetaPathFinder):
    # A test file that imports conftest itself loads a second copy of this
    # file: each copy skips every finder of this kind, or two would call
    # each other without end.
    KIND = "_NoRootGate"
    NAMES = ("graph_gate_client", "preprocessor.graph_gate_client")

    def find_spec(self, name, path=None, target=None):
        if name not in self.NAMES:
            return None
        for finder in _sys.meta_path:
            if getattr(finder, "KIND", None) == self.KIND or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(name, path, target)
            if spec is not None and spec.loader is not None:
                spec.loader = _NoRootGateLoader(spec.loader)
                return spec
        return None


if not any(getattr(f, "KIND", None) == "_NoRootGate" for f in _sys.meta_path):
    _sys.meta_path.insert(0, _NoRootGate())

# The web chat asks the host's Tailscale daemon and systemd about the
# daemon (botcore.chat.tailnet_source: `tailscale status`, `systemctl show`).
# No test may: as the module loads, under any test file and at any point,
# those readers become stand-ins that answer "no daemon, no unit". The
# real ones stay as the module's _REAL, for a test of the readers that
# passes its own runner. The per-test fixture below puts the stand-ins
# back after a test that changes them.
_DAEMON_READERS = {
    "read_facts": lambda run=None: (None, "no daemon in tests"),
    "daemon_main_pids": lambda refresh=False, run=None: frozenset(),
    "unit_show": lambda unit, props, run=None: None,
}


class _NoDaemonLoader(_importlib_abc.Loader):
    """tailnet_source's own loader, then the stand-in readers."""

    def __init__(self, inner):
        self.inner = inner

    def create_module(self, spec):
        return self.inner.create_module(spec)

    def exec_module(self, module):
        self.inner.exec_module(module)
        module._REAL = {name: getattr(module, name) for name in _DAEMON_READERS}
        for name, stub in _DAEMON_READERS.items():
            setattr(module, name, stub)


class _NoDaemon(_importlib_abc.MetaPathFinder):
    # A test file that imports conftest itself loads a second copy of this
    # file: each copy skips every finder of this kind, or two would call
    # each other without end.
    KIND = "_NoDaemon"
    NAMES = ("botcore.chat.tailnet_source",)

    def find_spec(self, name, path=None, target=None):
        if name not in self.NAMES:
            return None
        for finder in _sys.meta_path:
            if getattr(finder, "KIND", None) == self.KIND or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(name, path, target)
            if spec is not None and spec.loader is not None:
                spec.loader = _NoDaemonLoader(spec.loader)
                return spec
        return None


if not any(getattr(f, "KIND", None) == "_NoDaemon" for f in _sys.meta_path):
    _sys.meta_path.insert(0, _NoDaemon())

# A script that loads tailnet_source from its file (the doctor does, under a
# name of its own) never meets the finder above. Loading that file by path
# gets the same stand-in readers, under any name.
import importlib.util as _importlib_util

_TAILNET_SOURCE_FILE = os.path.realpath(os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "botcore", "botcore", "chat", "tailnet_source.py"))
_real_spec_from_file_location = _importlib_util.spec_from_file_location


def _spec_from_file_location(name, location=None, *args, **kwargs):
    spec = _real_spec_from_file_location(name, location, *args, **kwargs)
    try:
        if (spec is not None and spec.loader is not None and location is not None
                and not isinstance(spec.loader, _NoDaemonLoader)
                and os.path.realpath(os.fspath(location)) == _TAILNET_SOURCE_FILE):
            spec.loader = _NoDaemonLoader(spec.loader)
    except (TypeError, OSError):
        pass
    return spec


_spec_from_file_location.KIND = "_NoDaemonByPath"
if getattr(_importlib_util.spec_from_file_location, "KIND", None) != "_NoDaemonByPath":
    _importlib_util.spec_from_file_location = _spec_from_file_location

# On macOS the temp dir is /var/folders/..., and /var is a symlink to
# /private/var. Code that resolves paths (or refuses a path with a link in
# it) then disagrees with a test holding the unresolved name. Every test,
# and every subprocess it starts, gets the resolved temp dir instead.
import tempfile as _tf
_tf.tempdir = os.path.realpath(_tf.gettempdir())
os.environ["TMPDIR"] = _tf.tempdir

# The owner-private dir defaults to ~/.ea-private in the real passwd home
# (owner_trust.private_dir), which no test may touch. What runs before a
# test file is collected gets a throwaway one; each file gets its own
# (pytest_collectstart).
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _tmp_retention as _retention  # noqa: E402  (a sandbox made here is marked in use)
if not os.environ.get("EA_PRIVATE_DIR"):
    import tempfile as _tempfile
    os.environ["EA_PRIVATE_DIR"] = _tempfile.mkdtemp(prefix="ea-private-test-")
    _retention.mark_in_use(os.environ["EA_PRIVATE_DIR"])
# The resident's home (owner_trust.resident_home) defaults to the ea-bot
# account's, which no test may touch: any test run that names none gets a
# throwaway one, as tests/run_wall.py gives each file.
if not os.environ.get("EA_BOT_HOME"):
    import tempfile as _tempfile
    os.environ["EA_BOT_HOME"] = _tempfile.mkdtemp(prefix="ea-bot-home-test-")
    _retention.mark_in_use(os.environ["EA_BOT_HOME"])
# The host tools no test may run for real (crontab, systemctl, pip, root
# through sudo, ...) are guarded in a pytest run outside the wall too: the
# wall's guard first on PATH and its hook in this process
# (tests/live_paths/_tool_guard.py; the wall sets both for every file).
if not os.environ.get("WALL_TOOL_GUARD"):
    import sys as _sys
    _here = os.path.dirname(os.path.abspath(__file__))
    _sys.path.insert(0, _here)
    _sys.path.insert(0, os.path.join(_here, "live_paths"))
    import run_wall as _run_wall
    _guard = _run_wall.tool_guard_dir()
    os.environ["PATH"] = os.pathsep.join([_guard] + [d for d in os.environ.get("PATH", os.defpath)
                                                     .split(os.pathsep) if d and d != _guard])
    os.environ["WALL_TOOL_GUARD"] = _guard
    os.environ.setdefault("WALL_LIVE_REPO", os.path.dirname(_here))
    import _tool_guard
    _tool_guard.install()

# A shell script a test runs reaches pip as `python3 -m pip`, which no guard
# on PATH sees. Its own settings close it: no install outside a virtual
# environment, and no package from the network (tests/run_wall.py sets the
# same two). A test's sandboxed pip runs --isolated, which reads neither.
os.environ["PIP_REQUIRE_VIRTUALENV"] = os.environ["PIP_NO_INDEX"] = "1"

# claude_cli probes the installed CLI's --help (as ea-bot, through sudo)
# for its bare-mode opt-out. No test command line should start a real CLI.
os.environ.setdefault("EA_CLAUDE_PROBE", "off")
# Setup's accounts list asks the resolver for a work domain's MX records
# (setup_accounts.work_kind); no test asks a real resolver.
os.environ.setdefault("EA_SETUP_MX", "off")

# Constructing MSAL performs remote discovery even when every API verb is mocked.
import msal
from unittest.mock import MagicMock
msal.PublicClientApplication = MagicMock()
msal.ConfidentialClientApplication = MagicMock()
if not os.environ.get("EA_DIR"):
    os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-session-")
    _retention.mark_in_use(os.environ["EA_DIR"])

# The calendar and scheduling tests state their clocks in one zone, the
# first install's, and a sandbox with no profile takes the user's zone from
# the system's (user_tz): every run is in it, whatever zone the host or the
# shell names (TZ), set here for pytest and by run_wall.py for the
# script-style files. WALL_TZ runs the suite in another zone on purpose.
SUITE_TZ = "America/Denver"
_SUITE_ZONE = os.environ.get("WALL_TZ") or SUITE_TZ
if os.environ.get("TZ") != _SUITE_ZONE:
    import time as _time
    os.environ["TZ"] = _SUITE_ZONE
    _time.tzset()


def resident_child_available() -> bool:
    """True on a host with the two-user install: the ea-bot user exists
    and this user may run commands as it through sudo without a password,
    which is what an owner process's resident child needs. A bare CI
    runner has neither; the tests of that boundary skip there and run in
    the Docker image and on an installed host."""
    import pwd
    import shutil
    import subprocess
    try:
        pwd.getpwnam("ea-bot")
    except KeyError:
        return False
    if not shutil.which("sudo"):
        return False
    try:
        r = subprocess.run(["sudo", "-n", "-u", "ea-bot", "true"], capture_output=True,
                           timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


# For a file or a test that needs the resident child:
#   pytestmark = pytest.mark.skipif(not resident_child_available(), reason=NEEDS_RESIDENT)
NEEDS_RESIDENT = "needs the ea-bot user and passwordless sudo to it (the two-user install)"



def pytest_sessionstart(session):
    """Old sandboxes of earlier runs leave /tmp (_tmp_retention.py)."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _tmp_retention
    _tmp_retention.prune()


# One pytest process imports every test file before it runs a test, and the
# files share sys.modules. A module of this repository that reads its words,
# paths or settings once, on import, would then keep what the first file
# gave it, and a stand-in one file leaves under a module's name would answer
# for that module in the next. So each test file has its own copies of the
# repository's modules, as it has in a process of its own (the wall runs
# each file so): it is collected with none loaded but its own copies of the
# few this file guards (_load_guarded), and the ones it imported are put back
# while its tests run. The same holds for the environment, which many files
# set as they are imported, and for the EA tree and the owner-private dir it
# names (pytest_collectstart). All files share the run's own modules in tests/
# (_RUNS_OWN: the retention, the wall's runner, the tool guard, the hooks the
# wall puts on the path, and a test file that runs as a script): they hold the
# state of the whole run, so what a file sets on one stays there. A stand-in
# under such a name goes. Any other module loaded before this file goes too: a
# test file run as a script has imported its siblings by then, and one kept
# would patch other copies than the file it lends a fixture to.
_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_NOT_OURS = tuple(os.path.join(_REPO, n) + os.sep for n in (".venv", "venv", "node_modules"))
_OUR_FOLDERS = ("", "preprocessor", "tests", "scripts", "botcore")


def _names_ours() -> frozenset:
    """The names a module of the repository is imported by at its top level."""
    names = {"botcore", "preprocessor"}
    for folder in _OUR_FOLDERS:
        path = os.path.join(_REPO, folder)
        names |= {n[:-3] for n in os.listdir(path) if n.endswith(".py")}
    return frozenset(names - {"conftest", "__init__"})


def _is_ours(name: str, mod) -> bool:
    if name.partition(".")[0] in _OURS:
        return True  # by its name: a stand-in has no file
    path = getattr(mod, "__file__", None) or ""
    return path.startswith(_REPO + os.sep) and not path.startswith(_NOT_OURS) and not name.endswith("conftest")


def _our_modules() -> dict:
    return {n: m for n, m in list(_sys.modules.items())
            if _is_ours(n, m) and _SHARED.get(n) is not m}


def _swap_our_modules(to: dict) -> None:
    for name in _our_modules():
        del _sys.modules[name]
    _sys.modules.update({**_SHARED, **to})


def _swap_environ(to: dict) -> None:
    for name in set(os.environ) - set(to) - {"PYTEST_CURRENT_TEST"}:
        del os.environ[name]
    os.environ.update(to)


_BY_FILE: dict[str, tuple[dict, dict]] = {}  # a file's modules and environment, as its import left them


def pytest_collectstart(collector):
    if not isinstance(collector, pytest.Module):
        return
    _swap_our_modules({})
    _swap_environ(_ENVIRON)
    os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-file-")
    os.makedirs(os.path.join(os.environ["EA_DIR"], "config"), exist_ok=True)
    _retention.mark_in_use(os.environ["EA_DIR"])
    # Its own owner-private dir too: what one file's tests record there (the
    # mail sync's run counts) is no record of the next file's.
    os.environ["EA_PRIVATE_DIR"] = tempfile.mkdtemp(prefix="ea-private-test-")
    _retention.mark_in_use(os.environ["EA_PRIVATE_DIR"])
    _load_guarded()  # last: draft_events fixes its journal's path as it loads


def pytest_collectreport(report):
    if report.nodeid.endswith(".py"):
        _BY_FILE[report.nodeid] = _our_modules(), dict(os.environ)


@pytest.fixture(autouse=True, scope="module")
def _file_ea_dir(request):
    modules, environ = _BY_FILE.get(request.node.nodeid, (_GUARDED, dict(os.environ)))
    before = dict(os.environ)
    _swap_environ(environ)
    # A lazy `import` inside the code under test finds the file's own modules.
    _swap_our_modules(modules)
    yield
    _swap_our_modules(_GUARDED)
    _swap_environ(before)


@pytest.fixture
def d(tmp_path):
    return tmp_path


# The draft-events journal path is fixed when draft_events is first
# imported, so a test file that sets EA_DIR after another file imported it
# still writes to the REAL journal. The bot reads that journal and posts a
# Send card per entry: on 2026-10-08 a fixture draft id "d1" reached Slack
# that way. Every test whose journal resolves to the real one gets a
# throwaway journal instead. Both import names are loaded for each file
# (_load_guarded) so a later first import cannot slip past this.
import sys as _sys
from pathlib import Path as _Path

_PREPROCESSOR = str(_Path(__file__).resolve().parent.parent / "preprocessor")
if _PREPROCESSOR not in _sys.path:
    _sys.path.append(_PREPROCESSOR)
# run_wall.py imports this file outside pytest, without the repo root on
# the path that `from preprocessor import ...` below needs.
_ROOT = str(_Path(__file__).resolve().parent.parent)
if _ROOT not in _sys.path:
    _sys.path.append(_ROOT)

_REAL_EA = (_Path.home() / ".ea").resolve()

# No test reads the owner's calendars: the meetings lookup
# (calendar_people) reads a calendar set with no events unless a test puts
# its own made-up calendars in place (monkeypatch.setattr on SOURCE).
class _NoCalendars:
    def read(self, start, end):
        return [], ["test-calendar"], []

    def parts(self, start, end):
        return [("test-calendar", lambda: [])]

    def get(self, calendar, event_id):
        return None


def _load_guarded():
    """This file's copies of the modules no test may use as they are."""
    import calendar_people
    import draft_events  # noqa: F401
    from preprocessor import draft_events as _packaged  # noqa: F401
    calendar_people.SOURCE = _NoCalendars()


_load_guarded()


@pytest.fixture(autouse=True)
def _no_real_draft_journal(tmp_path, monkeypatch):
    for mod in {id(m): m for m in (_sys.modules.get("draft_events"),
                                   _sys.modules.get("preprocessor.draft_events"))
                if m is not None}.values():
        try:
            real = _REAL_EA in _Path(mod.JOURNAL).resolve().parents
        except OSError:
            real = True
        if real:
            monkeypatch.setattr(mod, "JOURNAL", tmp_path / "draft-events.jsonl")
    yield


@pytest.fixture(autouse=True)
def _missed_closure_log_per_test(tmp_path, monkeypatch):
    """log_missed_closure fixes LOG_PATH on its first import, which can fall
    in any test file: a later file's tests then append to that file's log.
    Every test writes the log under its own tmp_path."""
    import log_missed_closure  # noqa: F401  (loaded, so the path below is set)
    for name in ("log_missed_closure", "preprocessor.log_missed_closure"):
        mod = _sys.modules.get(name)
        if mod is not None:
            monkeypatch.setattr(mod, "LOG_PATH", tmp_path / "missed-closures.log")
    yield


@pytest.fixture
def walks_stop_at_tmp_path(tmp_path, monkeypatch):
    """The eval guard's walks up a path (provider._work_tree_of and
    claude_cli.memory_on_path) report, for a path inside tmp_path, only what
    is inside tmp_path. tmp_path sits in the system temp dir, where any user
    can make a `.git` entry or a memory file (Codex's sandbox leaves empty
    `.git` folders in the folders a run may write), so what is above it is
    the host's, not the test's. For any other path (the checkout) the walks
    are the real ones, and every refusal the guard makes is unchanged."""
    _evals = str(_Path(__file__).resolve().parent / "evals")
    if _evals not in _sys.path:
        _sys.path.insert(0, _evals)
    import claude_cli
    import provider
    base = _Path(os.path.realpath(tmp_path))

    def inside(p) -> bool:
        p = _Path(os.path.abspath(p))
        return p == base or base in p.parents

    real_tree, real_memory = provider._work_tree_of, claude_cli.memory_on_path

    def work_tree_of(path):
        found = real_tree(path)
        return None if found is not None and inside(path) and not inside(found) else found

    def memory_on_path(cwd):
        found = real_memory(cwd)
        return [p for p in found if inside(p)] if inside(cwd) else found

    monkeypatch.setattr(provider, "_work_tree_of", work_tree_of)
    monkeypatch.setattr(claude_cli, "memory_on_path", memory_on_path)
    return base


def _no_app_server(timeout: int = 30, runner=None) -> dict:
    return runner() if runner is not None else {"error": "no codex app-server in tests"}


@pytest.fixture(autouse=True)
def _no_resident_codex_dirs(monkeypatch):
    """codex_harness.ensure_codex_tmp and ensure_lane_cwd make folders in the
    resident's real state through sudo, and read_limits starts `codex
    app-server` as the resident; no test may. Every test gets stand-ins
    that make nothing and name the same folders, and a quota read that
    answers only through a runner the test passes; a test of the real ones
    keeps references taken when its file is imported."""
    for name in ("codex_harness", "preprocessor.codex_harness"):
        mod = _sys.modules.get(name)
        if mod is None:
            continue
        for fn, const in (("ensure_codex_tmp", "CODEX_TMP"), ("ensure_lane_cwd", "LANE_CWD")):
            if hasattr(mod, fn):
                monkeypatch.setattr(mod, fn, lambda runner=None, _m=mod, _c=const: getattr(_m, _c))
        if hasattr(mod, "read_limits"):
            monkeypatch.setattr(mod, "read_limits", _no_app_server)
    yield


class _NothingListed:
    stdout = '{"files": {}, "times": {}, "looked": [], "stopped": []}'


@pytest.fixture(autouse=True)
def _no_resident_instruction_look(monkeypatch):
    """instruction_files lists the resident's real folders through sudo
    around each live Codex run; no test may. Every test gets a look that
    finds nothing, and a test of the real one passes its own runner."""
    for name in ("instruction_files", "preprocessor.instruction_files"):
        mod = _sys.modules.get(name)
        if mod is not None and hasattr(mod, "_run"):
            monkeypatch.setattr(mod, "_run", lambda cmd: _NothingListed())
    yield


@pytest.fixture(autouse=True)
def _no_real_codex_sign_in_look(monkeypatch):
    """codex_login asks the owner's own Codex, and the resident's through
    sudo, whether each is signed in; no test may. Every test gets a look
    that did not end, and a test of the answers gives its own `_run`. The
    same for the owner's own Claude (claude_cli._auth_status)."""
    for name in ("codex_login", "preprocessor.codex_login"):
        mod = _sys.modules.get(name)
        if mod is not None and hasattr(mod, "_run"):
            monkeypatch.setattr(mod, "_run", lambda cmd, env=None: None)
    for name in ("claude_cli", "preprocessor.claude_cli"):
        mod = _sys.modules.get(name)
        if mod is not None and hasattr(mod, "_auth_status"):
            monkeypatch.setattr(mod, "_auth_status", lambda exe: None)
    yield


@pytest.fixture(autouse=True)
def _no_live_tailscale_daemon(monkeypatch):
    """The web chat reads the Tailscale daemon's status and systemd's record
    of it before it takes the login header (botcore.chat.tailnet_source).
    No test asks the host's: every test starts with the stand-in readers
    (the import hook above), an empty cache and no published posture; a
    test of a reader takes the real one from the module's _REAL and passes
    its own runner."""
    mod = _sys.modules.get("botcore.chat.tailnet_source")
    if mod is not None:
        for name, stub in _DAEMON_READERS.items():
            monkeypatch.setattr(mod, name, stub)
        monkeypatch.setattr(mod, "_cache", {"facts": None, "at": 0.0, "why": "", "reading": None})
        monkeypatch.setattr(mod, "_pids", {"pids": frozenset(), "at": 0.0})
        monkeypatch.setattr(mod, "_POSTURE", [])
    yield


@pytest.fixture(autouse=True)
def _no_host_mediator_in_prompts(monkeypatch):
    """The Codex prompt text and the chat row's limit note ask whether this
    host runs the mediator (codex_harness._mediated, model_routing._mediated).
    Every test gets "no", whatever the host it runs on; a test of the
    mediated text says so itself."""
    for name in ("codex_harness", "preprocessor.codex_harness", "model_routing", "preprocessor.model_routing"):
        mod = _sys.modules.get(name)
        if mod is not None and hasattr(mod, "_mediated"):
            monkeypatch.setattr(mod, "_mediated", lambda: False)
    yield


@pytest.fixture(autouse=True)
def _sentinel_constants_stay_with_their_test():
    """A test file may point sentinel's path constants at its own temporary
    tree by plain assignment (STATE_FILE, EA_DIR, the log paths). Every
    upper-case name the module holds is put back after each test, so the
    next file reads the module as it was imported."""
    mods = [m for m in (_sys.modules.get("sentinel"), _sys.modules.get("preprocessor.sentinel"))
            if m is not None]
    before = [(m, {k: v for k, v in vars(m).items() if k.isupper()}) for m in mods]
    yield
    for m, saved in before:
        for k in [k for k in vars(m) if k.isupper() and k not in saved]:
            delattr(m, k)
        for k, v in saved.items():
            if vars(m).get(k, v) is not v or k not in vars(m):
                setattr(m, k, v)


@pytest.fixture(autouse=True)
def _fresh_keep_rules():
    """privacy_rules caches its decision context per process; each test
    starts and ends without it, so one test's rules never reach another."""
    def reset():
        for name in ("privacy_rules", "preprocessor.privacy_rules"):
            mod = _sys.modules.get(name)
            if mod is not None and hasattr(mod, "reset"):
                mod.reset()
    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _setups_answers_are_the_tests_own(monkeypatch, tmp_path_factory):
    """install.sh records which AI the person picked in two files under
    their home, and every later step of a real install reads them. A test
    that runs it, or writes the answer, gets files of its own."""
    folder = tmp_path_factory.mktemp("setup-answers")
    monkeypatch.setenv("EA_HARNESS_FILE", str(folder / "harness"))
    monkeypatch.setenv("EA_MODELS_FILE", str(folder / "models"))


@pytest.fixture(autouse=True)
def _run_id_stays_with_its_test():
    """A lane's entry stamps its run id on its own process (remote_briefing
    .run sets EA_RUN_ID for the drafts it starts). In one pytest process the
    next test would inherit it, and a draft journal record it writes would
    carry another run's id, so the run id each test starts with is put back
    after it."""
    before = os.environ.get("EA_RUN_ID")
    yield
    if before is None:
        os.environ.pop("EA_RUN_ID", None)
    else:
        os.environ["EA_RUN_ID"] = before


_OURS = _names_ours()
_RUNS_OWN = ("__main__", "tests", "_tmp_retention", "_tool_guard", "_wall_clock", "run_wall", "sitecustomize")
_SHARED: dict = {}
_SHARED = {n: m for n, m in _our_modules().items() if n in _RUNS_OWN}
_GUARDED = _our_modules()  # what _load_guarded brought (and a script's siblings, until the first file is collected)
_ENVIRON = dict(os.environ)
