"""Tacitus.app, the macOS helper, built and run on a Mac
(deploy/macos/tacitus-native/app/).

build-app.sh makes the app for both processors, and the app answers. Its
sandbox profile is tried from the inside by a probe built with the app's own
Sandbox.swift (tests/native_helper_probe.swift): each way out works without
the profile and is refused under it. Then the app serves a real queue: what
it says about itself while it runs, each kind of file it must not read, each
start it must refuse, and the exit that lets an update take over. The same
app with a script that sleeps in the place of mail.js shows what a slow Mail
does to the other requests, to its own queue and to a stop. Last,
scripts/native_app.py puts apps in each other's place under a real launch
agent, and the app this tree's helper.json names is fetched and answers.

Not here, because it needs a person at the screen: the permission prompts
and what they say, and any read of a calendar, a contact or a message. Mail
does not run on these Macs, so a Mail whose permission is not decided is not
here either.

`serve` takes its folder from the account's own record, so these cases make
~/Library/Application Support/Tacitus/helper in the real home and take it
away again. They run on a disposable GitHub-hosted runner
(scripts/dev/vm_install_check.py ci_refusal), or on a test Mac with
TACITUS_HELPER_LIVE=1, and never where that folder already is: a Mac with
the helper installed. The cases with a launch agent use the login session,
or the account's background session where nobody is logged in. CI's
`sandbox-live` job runs this file with --noconftest, and mac-helper.yml runs
it on the app it is about to release (TACITUS_HELPER_BUILT, its folder).
Made-up values only.
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib.util
import json
import os
import platform
import plistlib
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = ROOT / "deploy" / "macos" / "tacitus-native" / "app"
PROBE = ROOT / "tests" / "native_helper_probe.swift"
SUPPORT = Path.home() / "Library" / "Application Support" / "Tacitus"
HELPER = SUPPORT / "helper"
sys.path.insert(0, str(ROOT / "preprocessor"))
import native_accounts as na  # noqa: E402


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module   # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


vic = _load(ROOT / "scripts" / "dev" / "vm_install_check.py")
native_app = _load(ROOT / "scripts" / "native_app.py")


def _why_not() -> str:
    if sys.platform != "darwin":
        return "the app is built and run on macOS only"
    if os.environ.get("WALL_TOOL_GUARD"):
        return "the wall refuses host tools; CI's sandbox-live job runs this file"
    if vic.ci_refusal() and os.environ.get("TACITUS_HELPER_LIVE") != "1":
        return "runs on a GitHub-hosted runner, or on a test Mac with TACITUS_HELPER_LIVE=1"
    for path in (HELPER, SUPPORT / "app", Path.home() / "Applications" / "Tacitus.app",
                 Path.home() / "Library" / "LaunchAgents" / f"{native_app.LABEL}.plist"):
        if os.path.lexists(path):
            return f"{path} is there: this Mac has the helper"
    return ""


_skip = _why_not()
pytestmark = pytest.mark.skipif(bool(_skip), reason=_skip)


def _run(*cmd, timeout=600, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("built")
    ready = os.environ.get("TACITUS_HELPER_BUILT")
    if ready:
        for name in ("app.json", native_app.ASSET):
            shutil.copy(Path(ready) / name, out / name)
        r = _run("ditto", "-x", "-k", out / native_app.ASSET, out)
    else:
        r = _run("bash", APP_SRC / "build-app.sh", out)
    assert r.returncode == 0, r.stdout + r.stderr
    print(f"\n{(out / 'app.json').read_text()}")
    return out


@pytest.fixture(scope="module")
def program(built):
    return built / "Tacitus.app" / "Contents" / "MacOS" / "Tacitus"


@pytest.fixture
def queue(tmp_path):
    d = tmp_path / "native-queue"
    d.mkdir(mode=0o700)
    return d


@pytest.fixture
def helper_folder():
    made = [d for d in (HELPER, SUPPORT) if not d.exists()]
    HELPER.mkdir(mode=0o700, parents=True)
    try:
        yield HELPER
    finally:
        if HELPER.is_symlink():
            HELPER.unlink()
        for d in made:
            shutil.rmtree(d, ignore_errors=True)


class Serving:
    """`Tacitus serve` on a queue, stopped at the end."""

    def __init__(self, program, queue, log):
        self.queue, self.log = queue, log
        with open(log, "ab") as err:
            self.proc = subprocess.Popen([str(program), "serve", "--queue", str(queue)], stderr=err)

    def __enter__(self):
        deadline = time.time() + 30
        while time.time() < deadline and "serving" not in self.log.read_text() and self.proc.poll() is None:
            time.sleep(0.1)
        assert self.proc.poll() is None, self.log.read_text()
        return self

    def __exit__(self, *exc):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)
        print("\n" + self.log.read_text())

    def ask(self, verb, args=None):
        return na.NativeHelper(na.QueueTransport(self.queue, timeout=30)).call(verb, args)

    def answer_to(self, request_id, wait=15):
        resp = self.queue / f"resp-{request_id}.json"
        deadline = time.time() + wait
        while not resp.exists():
            assert time.time() < deadline, f"no answer: {self.log.read_text()}"
            time.sleep(0.05)
        doc = json.loads(resp.read_text())
        assert stat.S_IMODE(resp.lstat().st_mode) == 0o600
        resp.unlink()
        return doc


# ── the app ──────────────────────────────────────────────────────────

def test_the_app_is_one_for_both_processors_and_signed(built, program, tmp_path):
    app = built / "Tacitus.app"
    assert set(_run("lipo", "-archs", program).stdout.split()) == {"arm64", "x86_64"}
    record = json.loads((built / "app.json").read_text())
    packed = (built / record["file"]).read_bytes()
    assert record["sha256"] == hashlib.sha256(packed).hexdigest() and record["size"] == len(packed)
    # The app out of the zip is the same app to macOS.
    assert _run("ditto", "-x", "-k", built / record["file"], tmp_path).returncode == 0
    for copy in (app, tmp_path / "Tacitus.app"):
        r = _run("codesign", "--verify", "--strict", "--all-architectures", copy)
        assert r.returncode == 0, r.stderr
        for arch, code_hash in record["code_hashes"].items():
            said = _run("codesign", "-d", "-vvv", "--arch", arch, copy).stderr
            assert f"CDHash={code_hash}" in said.splitlines(), said
            assert "adhoc,runtime" in said, said


def test_a_second_build_is_the_same_app_to_macos(built, tmp_path):
    """macOS ties a permission to the code hash. The same files under the
    same compiler give the same hash; the zip may differ in its times."""
    r = _run("bash", APP_SRC / "build-app.sh", tmp_path / "again")
    assert r.returncode == 0, r.stdout + r.stderr
    first, second = (json.loads((d / "app.json").read_text()) for d in (built, tmp_path / "again"))
    assert first["code_hashes"] == second["code_hashes"]


def test_the_app_answers_a_call(program):
    r = _run(program, "version")
    said = json.loads(r.stdout)
    assert said["protocol"] == na.PROTOCOL_VERSION
    helper = na.NativeHelper(na.SubprocessTransport(program))
    status = helper.call("status")
    print(f"\n{status}")
    assert status["version"] == said["version"]
    assert set(status["permissions"]) == {"calendar", "contacts", "mail"}
    # mail.js from inside the program, under osascript, under the profile.
    if not status["mail_running"]:
        assert helper.call("mail-status") == {"running": False, "accounts": []}
    for verb, kind in na.HELPER_VERBS.items():
        if kind in na.SERVED_CLASSES:
            continue
        with pytest.raises(na.NativeError) as e:
            helper.call(verb, {}, approval=na._Approval(verb))
        assert e.value.code == "permission-denied" and "only reads" in str(e.value), verb
    r = _run(program, "call", input=json.dumps({"v": 1, "id": "x", "verb": "run-anything"}))
    assert json.loads(r.stdout)["error"]["code"] == "unknown-verb"
    r = _run(program, "call", input="x" * (1024 * 1024 + 1))
    assert "too large" in json.loads(r.stdout)["error"]["message"]


# ── the profile ──────────────────────────────────────────────────────

@pytest.fixture
def probe(tmp_path, queue):
    src = tmp_path / "probe-src"
    src.mkdir()
    shutil.copy(PROBE, src / "main.swift")   # the one file name Swift lets start a program
    r = _run("swiftc", "-swift-version", "5", "-o", src / "probe", src / "main.swift",
             APP_SRC / "Sandbox.swift", APP_SRC / "Prompt.swift")
    assert r.returncode == 0, r.stderr
    folder, keychain = tmp_path / "helper", tmp_path / "probe.keychain-db"
    folder.mkdir(mode=0o700)
    assert _run("security", "create-keychain", "-p", "made-up", keychain).returncode == 0
    try:
        assert _run("security", "add-generic-password", "-A", "-a", "made-up", "-s", "org.ea-system.probe",
                    "-w", "made-up", keychain).returncode == 0

        def run(mode):
            r = _run(src / "probe", mode, queue, folder, keychain)
            print(f"\n{mode}: {r.stdout}{r.stderr}")
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)
        yield run
    finally:
        _run("security", "delete-keychain", keychain)


def test_each_way_out_is_open_without_the_profile_and_refused_under_it(probe):
    free, held = probe("open"), probe("confined")
    assert free["connect tcp"] in ("ECONNREFUSED", "ok") and held["connect tcp"] == "EPERM"
    for way in ("connect unix", "write home", "write tmp", "write temp folder", "move out of the queue",
                "list keychains", "mount"):
        assert free[way] == "ok" and held[way] == "EPERM", way
    for way in ("write queue", "write helper folder", "write null", "list home"):
        assert free[way] == held[way] == "ok", way
    # osascript starts and nothing else does, from the app or from a script.
    for way in ("run echo", "run shell"):
        assert free[way] == "exit 0: x" and held[way] == "not started", way
    assert free["run osascript"] == held["run osascript"] == "exit 0: 2"
    assert free["osascript runs a shell"] == "exit 0: x"
    assert held["osascript runs a shell"].startswith("exit 1:")
    assert free["osascript writes home"] == "exit 0: true" and held["osascript writes home"] == "exit 0: false"
    # The keychain, downloads in the background, other apps, launchd.
    assert free["keychain secret"] == "made-up" and held["keychain secret"].startswith("error ")
    for way in ("keychain service", "download service", "disk service"):
        assert free[way] == "0" and held[way] == "1100", way
    for way in ("open apps", "make launchd jobs"):
        assert free[way] == "allowed" and held[way] == "denied", way
    assert held["save a preference"] == "refused"


def _kernel_allows(pid, operation, app=None):
    """What the kernel answers for a process: sandbox_check(3). Filter 4 is
    the app an Apple event goes to."""
    check = ctypes.CDLL(None).sandbox_check
    # The fixed arguments only: the app is a variable one, passed another way.
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    answer = check(pid, operation.encode(), 4, ctypes.c_char_p(app.encode())) if app else check(
        pid, operation.encode(), 0)
    assert answer in (0, 1), (operation, app, answer)
    return answer == 0


def test_the_running_app_may_ask_mail_and_no_other_app(program, queue, helper_folder, tmp_path):
    """Asked of the kernel: with nobody logged in, an Apple event fails for
    other reasons too. This process, with no profile, is the comparison."""
    apps = {"com.apple.mail": True, "com.apple.finder": False, "com.apple.systemevents": False,
            "com.apple.Terminal": False}
    with Serving(program, queue, tmp_path / "log") as s:
        for app, may in apps.items():
            assert _kernel_allows(os.getpid(), "appleevent-send", app), app
            assert _kernel_allows(s.proc.pid, "appleevent-send", app) is may, app
        for operation in ("user-preference-write", "lsopen", "job-creation", "network-outbound"):
            assert _kernel_allows(os.getpid(), operation) and not _kernel_allows(s.proc.pid, operation), operation


def test_a_prompt_nobody_answers_does_not_hold_the_helper(probe):
    """The first two calls give up, the third gets the late answer, and one
    prompt was shown."""
    assert probe("open")["prompt waits"] == "true false false true 1"


# ── serving ──────────────────────────────────────────────────────────

def test_the_running_app_says_which_app_it_is(built, program, queue, helper_folder, tmp_path):
    before = int(time.time())
    with Serving(program, queue, tmp_path / "log") as s:
        assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION
        path = helper_folder / "running.json"
        record = json.loads(path.read_text())
        assert stat.S_IMODE(path.lstat().st_mode) == 0o600
        assert record["pid"] == s.proc.pid
        arch = "arm64" if platform.machine() == "arm64" else "x86_64"
        assert record["code_hash"] == json.loads((built / "app.json").read_text())["code_hashes"][arch]
        started = datetime.fromisoformat(record["started"].replace("Z", "+00:00"))
        assert before - 1 <= started.timestamp() <= time.time()
        assert sorted(p.name for p in helper_folder.iterdir()) == ["running.json"]
        assert list(queue.iterdir()) == []


def test_the_queue_reads_only_a_plain_file_of_this_user(program, queue, helper_folder, tmp_path):
    """Each file that is not one: refused, taken away, nothing it points at
    touched, and the next good request answered at once."""
    good = {"v": 1, "verb": "status", "args": {}}
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(good))
    outside.chmod(0o600)

    def link(path):
        path.symlink_to(outside)

    def second_name(path):
        os.link(outside, path)

    def pipe(path):
        os.mkfifo(path, 0o600)

    def folder(path):
        path.mkdir()

    def group_writable(path):
        _place(path, json.dumps(good).encode(), 0o620)

    def oversized(path):
        _place(path, json.dumps(dict(good, args={"x": "y" * (1024 * 1024)})).encode(), 0o600)

    def _place(path, data, mode):
        draft = path.with_name(f".{path.name}.tmp")
        draft.write_bytes(data)
        draft.chmod(mode)
        draft.rename(path)

    with Serving(program, queue, tmp_path / "log") as s:
        for make in (link, second_name, pipe, folder, group_writable, oversized):
            rid = secrets.token_hex(16)
            make(queue / f"req-{rid}.json")
            answer = s.answer_to(rid)
            print(f"{make.__name__}: {answer['error']['message']}")
            assert answer["id"] == rid and answer["error"]["code"] == "bad-request", (make.__name__, answer)
            t0 = time.time()
            assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION, make.__name__
            assert time.time() - t0 < 10, make.__name__
            assert list(queue.iterdir()) == [], make.__name__
            assert outside.read_text() == json.dumps(good) and outside.stat().st_nlink == 1
        # An answer never goes through a link that waits at its name.
        rid = secrets.token_hex(16)
        (queue / f"resp-{rid}.json").symlink_to(outside)
        _place(queue / f"req-{rid}.json", json.dumps(dict(good, id=rid)).encode(), 0o600)
        deadline = time.time() + 15
        while (queue / f"resp-{rid}.json").is_symlink() and time.time() < deadline:
            time.sleep(0.05)
        assert s.answer_to(rid)["ok"] is True and outside.read_text() == json.dumps(good)
        # A name that is not a request's stays where it is.
        (queue / "notes.txt").write_text("made-up")
        s.ask("status")
        assert (queue / "notes.txt").read_text() == "made-up"
    assert (tmp_path / "log").read_text().count("refused the request") == 6


def test_what_cannot_be_taken_away_is_refused_once_and_not_served(program, queue, helper_folder, tmp_path):
    """A locked file keeps its name, and a folder with something in it is
    put aside: one answer and one log line each."""
    good = {"v": 1, "verb": "status", "args": {}}
    ids = {name: secrets.token_hex(16) for name in ("locked", "full")}
    locked, full = (queue / f"req-{ids[name]}.json" for name in ("locked", "full"))
    locked.write_text(json.dumps(good))
    locked.chmod(0o600)
    full.mkdir()
    (full / "made-up").write_text("made-up")
    log = tmp_path / "log"
    os.chflags(locked, stat.UF_IMMUTABLE)
    try:
        with Serving(program, queue, log) as s:
            for name, rid in ids.items():
                answer = s.answer_to(rid)
                assert answer["id"] == rid and answer["error"]["code"] == "bad-request", (name, answer)
            time.sleep(1)    # five more polls
            assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION
            assert log.read_text().count("refused the request") == 2
            left = sorted(p.name for p in queue.iterdir())
            assert len(left) == 2 and left[0].endswith(".work") and left[1] == locked.name, left
            # Unlocked, it is taken away; its sender has its answer.
            os.chflags(locked, 0)
            deadline = time.time() + 15
            while locked.exists() and time.time() < deadline:
                time.sleep(0.05)
            assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION
            assert [p.name for p in queue.iterdir()] == left[:1]
    finally:
        if locked.exists():
            os.chflags(locked, 0)


def _start(program, queue, *before):
    r = _run(*before, program, "serve", "--queue", queue, timeout=60)
    print(f"\n{r.stderr}")
    # One line of its own; macOS's sandbox library may print another.
    said = [line for line in r.stderr.splitlines() if " Tacitus: " in line]
    assert r.returncode == 78 and len(said) == 1 and "not started" in said[0], (r.returncode, r.stderr)
    assert not (HELPER / "running.json").exists()
    return said[0]


def test_it_does_not_start_unconfined(program, queue, helper_folder):
    """A process that already has a sandbox may not put on another, so this
    is a start on which the profile is not applied."""
    said = _start(program, queue, "/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)")
    assert "profile was not applied" in said


def test_it_does_not_start_on_a_folder_that_is_not_the_owners_alone(program, queue, helper_folder, tmp_path):
    link = tmp_path / "queue-link"
    link.symlink_to(queue)
    assert "not a link" in _start(program, link)
    assert "not a link" in _start(program, tmp_path / "no-queue")
    queue.chmod(0o755)
    assert "mode 0700" in _start(program, queue)
    queue.chmod(0o700)
    helper_folder.chmod(0o755)
    assert "mode 0700" in _start(program, queue)
    helper_folder.rmdir()
    assert "not a link" in _start(program, queue)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    helper_folder.symlink_to(elsewhere)
    assert "not a link" in _start(program, queue)
    assert list(elsewhere.iterdir()) == []


def test_it_stops_when_the_app_on_disk_is_another(built, queue, helper_folder, tmp_path):
    here, new = tmp_path / "Tacitus.app", tmp_path / "new.app"
    for d in (here, new):
        assert _run("ditto", built / "Tacitus.app", d).returncode == 0
    with Serving(here / "Contents" / "MacOS" / "Tacitus", queue, tmp_path / "log") as s:
        here.rename(tmp_path / "old.app")
        time.sleep(2.5)
        assert s.proc.poll() is None    # the moment inside a swap
        assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION
        new.rename(here)
        assert s.proc.wait(15) == 0
    assert "was replaced" in (tmp_path / "log").read_text()


def test_it_leaves_the_rest_of_the_queue_to_the_new_app(built, queue, helper_folder, tmp_path):
    here, new = tmp_path / "Tacitus.app", tmp_path / "new.app"
    for d in (here, new):
        assert _run("ditto", built / "Tacitus.app", d).returncode == 0
    with Serving(here / "Contents" / "MacOS" / "Tacitus", queue, tmp_path / "log") as s:
        s.proc.send_signal(signal.SIGSTOP)
        for n in range(50):
            request = queue / f"req-{n:032x}.json"
            request.write_text(json.dumps({"id": f"{n:032x}", "verb": "status", "args": {}}))
            request.chmod(0o600)
        here.rename(tmp_path / "old.app")
        new.rename(here)
        s.proc.send_signal(signal.SIGCONT)
        assert s.proc.wait(15) == 0
    assert len(list(queue.glob("req-*.json"))) >= 49


# ── a slow Mail ──────────────────────────────────────────────────────

# In the place of mail.js: sleeps as long as it is told and leaves a file for
# its start and one for its end.
_SLOW_MAIL = """
ObjC.import('Foundation');
function run(argv) {
  const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  const args = JSON.parse($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding).js).args;
  const mark = what => $(String(Date.now() / 1000)).writeToFileAtomicallyEncodingError(
    args.marks + '/' + args.name + '.' + what, false, $.NSUTF8StringEncoding, null);
  mark('begin');
  $.NSThread.sleepForTimeInterval(args.sleep);
  mark('end');
  return JSON.stringify({ok: true, result: {name: args.name}});
}
"""


@pytest.fixture(scope="module")
def slow_app(tmp_path_factory):
    if _run("pgrep", "-x", "Mail").returncode == 0:
        pytest.skip("Mail runs here, and the helper asks for its permission first")
    src, out = tmp_path_factory.mktemp("slow") / "app", tmp_path_factory.mktemp("slow-built")
    shutil.copytree(APP_SRC, src)
    (src / "mail.js").write_text(_SLOW_MAIL)
    r = _run("bash", src / "build-app.sh", out)
    assert r.returncode == 0, r.stdout + r.stderr
    return out / "Tacitus.app"


@pytest.fixture
def slow(slow_app):
    return slow_app / "Contents" / "MacOS" / "Tacitus"


class MailQueue:
    """Requests for the slow Mail, and what became of each."""

    def __init__(self, queue, marks):
        self.queue, self.marks, self.ids = queue, marks, {}

    def place(self, name, sleep=0.0, *, verb="search-messages", wait=None, age=0.0, pad=0):
        rid = self.ids[name] = secrets.token_hex(16)
        request = {"v": 1, "id": rid, "verb": verb,
                   "args": {"name": name, "sleep": sleep, "marks": str(self.marks), "pad": "x" * pad}}
        if wait is not None:
            request["wait"] = wait
        draft = self.queue / f".{rid}.draft"
        draft.write_text(json.dumps(request))
        draft.chmod(0o600)
        os.utime(draft, (time.time() - age,) * 2)
        draft.rename(self.request(name))
        return rid

    def request(self, name):
        return self.queue / f"req-{self.ids[name]}.json"

    def at(self, name, what, wait=15):
        """When the script for a request began or ended."""
        path, deadline = self.marks / f"{name}.{what}", time.time() + wait
        while not (path.exists() and path.read_text()):
            assert time.time() < deadline, (name, what, sorted(p.name for p in self.marks.iterdir()))
            time.sleep(0.05)
        return float(path.read_text())

    def ran(self, name):
        return (self.marks / f"{name}.begin").exists()


@pytest.fixture
def mails(queue, helper_folder):
    marks = helper_folder / "marks"    # a folder the profile lets the script write in
    marks.mkdir()
    return MailQueue(queue, marks)


def _scripts(pid):
    """The osascripts a process started, with their process groups."""
    out = _run("ps", "-axo", "pid=,ppid=,pgid=,comm=").stdout
    rows = [line.split(None, 3) for line in out.splitlines()]
    return [(int(r[0]), int(r[2])) for r in rows if int(r[1]) == pid and "osascript" in r[3]]


def test_a_hung_mail_read_holds_no_other_request(slow, queue, mails, tmp_path):
    with Serving(slow, queue, tmp_path / "log") as s:
        # As large as a request may be: more than a pipe holds.
        rid = mails.place("hung", 20, pad=900_000)
        mails.at("hung", "begin")
        mails.place("next")
        for verb in ("status", "list-calendars", "status"):
            t0 = time.time()
            try:
                s.ask(verb)
            except na.NativeError as e:
                assert e.code in ("not-determined", "permission-denied"), e
            took = time.time() - t0
            print(f"{verb}: {took:.2f} s")
            assert took < 3, verb
        assert not (mails.marks / "hung.end").exists() and not mails.ran("next")
        assert s.answer_to(rid, 30)["result"] == {"name": "hung"}
        assert s.answer_to(mails.ids["next"])["result"] == {"name": "next"}


def test_mail_requests_run_one_at_a_time_the_oldest_first(slow, queue, mails, tmp_path):
    names = [f"m{n}" for n in range(6)]
    for n, name in enumerate(names):
        mails.place(name, 0.4, age=30 - n)
    with Serving(slow, queue, tmp_path / "log") as s:
        for name in names:
            assert s.answer_to(mails.ids[name], 30)["result"] == {"name": name}
    times = [mails.at(name, what) for name in names for what in ("begin", "end")]
    assert times == sorted(times)
    assert [p for p in queue.iterdir()] == []


def test_a_mail_request_is_not_overtaken_when_mail_becomes_free(slow, queue, mails, tmp_path):
    """Other requests between the Mail requests make one pass over the queue
    so long that Mail becomes free in the middle of it."""
    names = [f"m{n}" for n in range(4)]
    with Serving(slow, queue, tmp_path / "log") as s:
        s.proc.send_signal(signal.SIGSTOP)
        for n, name in enumerate(names):
            mails.place(name, age=30 - n)
            for k in range(400 if n else 0):
                mails.place(f"{name} status {k}", verb="status", age=30 - n - 0.5)
        s.proc.send_signal(signal.SIGCONT)
        begun = [mails.at(name, "begin", 60) for name in names]
        assert begun == sorted(begun)


def test_a_finished_mail_request_leaves_nothing_open(slow, queue, mails, tmp_path):
    def descriptors():
        return len(_run("lsof", "-a", "-d", "0-9999", "-p", s.proc.pid).stdout.splitlines())
    with Serving(slow, queue, tmp_path / "log") as s:
        assert s.answer_to(mails.place("first"))["ok"] is True
        before = descriptors()
        assert before > 3
        for n in range(20):
            assert s.answer_to(mails.place(f"m{n}"))["ok"] is True
        after = descriptors()
        print(f"{before} descriptors, then {after}")
        assert after < before + 5


def test_a_request_whose_sender_gave_up_is_not_run(slow, queue, mails, tmp_path):
    with Serving(slow, queue, tmp_path / "log") as s:
        mails.place("first", 8)
        mails.at("first", "begin")
        mails.place("withdrawn")
        mails.place("short", wait=6)
        time.sleep(1)
        assert mails.request("withdrawn").exists()      # its sender can still take it away
        mails.request("withdrawn").unlink()
        # It hears so before its own wait is over, not after the first's end.
        assert s.answer_to(mails.ids["short"], 6)["error"]["code"] == "timeout"
        assert not (mails.marks / "first.end").exists()
        assert s.answer_to(mails.ids["first"])["ok"] is True
        # Placed before the helper ran, by senders that are gone.
        mails.place("old", age=na.MAIL_TIMEOUT_S + 1)
        rid = mails.place("old status", verb="status", age=na.DEFAULT_TIMEOUT_S + 1)
        for name in ("old", "old status"):
            assert s.answer_to(mails.ids[name])["error"]["code"] == "timeout", name
        assert rid not in (tmp_path / "log").read_text()
        time.sleep(1)
        assert not any(mails.ran(name) for name in ("withdrawn", "short", "old"))
        assert list(queue.iterdir()) == []


def test_mail_stops_before_its_sender_does(slow, queue, mails, tmp_path):
    with Serving(slow, queue, tmp_path / "log") as s:
        t0 = time.time()
        rid = mails.place("long", 60, wait=9)
        answer = s.answer_to(rid, 9)
        print(f"{time.time() - t0:.1f} s: {answer['error']['message']}")
        assert answer["error"]["code"] == "timeout" and "did not finish" in answer["error"]["message"]
        assert time.time() - t0 > 4 and _scripts(s.proc.pid) == []
        # The thread is free again.
        assert s.answer_to(mails.place("after"))["result"] == {"name": "after"}


def test_old_answers_are_taken_away(slow, queue, mails, tmp_path):
    ids = [secrets.token_hex(16) for _ in range(2)]
    old, new = (queue / f"resp-{rid}.json" for rid in ids)
    left, folder = queue / ".00000000-0000-0000-0000-000000000000.work", queue / ".made-up.work"
    folder.mkdir()
    for path in (old, new, left):
        path.write_text("{}")
    for path in (old, left, folder):
        os.utime(path, (time.time() - 700,) * 2)
    with Serving(slow, queue, tmp_path / "log") as s:
        assert s.ask("status")["protocol"] == na.PROTOCOL_VERSION
        assert sorted(queue.iterdir()) == sorted([new, folder])
        # One that macOS does not let it remove: one line, not one at every poll.
        old.write_text("{}")
        os.utime(old, (time.time() - 700,) * 2)
        os.chflags(old, stat.UF_IMMUTABLE)
        try:
            time.sleep(2)
            assert old.exists() and s.log.read_text().count("was not removed") == 1
        finally:
            os.chflags(old, 0)
        time.sleep(1)
        assert not old.exists()


def test_a_stop_answers_the_mail_request_and_leaves_the_others(slow, queue, mails, tmp_path):
    with Serving(slow, queue, tmp_path / "log") as s:
        rid = mails.place("running", 60)
        mails.at("running", "begin")
        mails.place("waiting")
        scripts = _scripts(s.proc.pid)
        assert len(scripts) == 1
        t0 = time.time()
        s.proc.terminate()
        assert s.proc.wait(10) == 0
        assert time.time() - t0 < 3
        assert "ask again" in s.answer_to(rid, 0.1)["error"]["message"]
        assert _run("ps", "-p", scripts[0][0]).returncode != 0
        assert mails.request("waiting").exists() and not mails.ran("waiting")
    with Serving(slow, queue, tmp_path / "log2") as s:
        assert s.answer_to(mails.ids["waiting"])["result"] == {"name": "waiting"}


def test_an_update_waits_for_the_mail_request_that_runs(slow_app, queue, mails, tmp_path):
    here, new = tmp_path / "Tacitus.app", tmp_path / "new.app"
    for d in (here, new):
        assert _run("ditto", slow_app, d).returncode == 0
    program = here / "Contents" / "MacOS" / "Tacitus"
    with Serving(program, queue, tmp_path / "log") as s:
        rid = mails.place("running", 5)
        mails.at("running", "begin")
        mails.place("waiting")
        mails.place("status", verb="status", age=-1)
        s.answer_to(mails.ids["status"])
        here.rename(tmp_path / "old.app")
        new.rename(here)
        mails.place("status", verb="status")
        assert s.proc.wait(15) == 0
        assert s.answer_to(rid, 0.1)["result"] == {"name": "running"}
        assert mails.request("waiting").exists() and mails.request("status").exists()
        assert not mails.ran("waiting")
    with Serving(program, queue, tmp_path / "log2") as s:
        for name in ("status", "waiting"):
            assert s.answer_to(mails.ids[name])["ok"] is True, name


# Becomes the program named, stopped before its first instruction.
_STOPPED = """
import ctypes, sys
libc, how = ctypes.CDLL(None), ctypes.c_void_p()
assert libc.posix_spawnattr_init(ctypes.byref(how)) == 0
SETEXEC, START_SUSPENDED = 0x40, 0x80
assert libc.posix_spawnattr_setflags(ctypes.byref(how), ctypes.c_short(SETEXEC | START_SUSPENDED)) == 0
args = [a.encode() for a in sys.argv[1:]]
argv = (ctypes.c_char_p * (len(args) + 1))(*args, None)
sys.exit(libc.posix_spawn(None, args[0], None, ctypes.byref(how), argv, (ctypes.c_char_p * 1)(None)))
"""


@pytest.mark.parametrize("old_app_is", ["kept", "deleted"])
def test_it_stops_when_the_app_was_replaced_as_it_started(built, queue, helper_folder, tmp_path, old_app_is):
    """The swap comes before the helper's first look at the app on disk, so
    the file it finds there is already the new app's."""
    here, new = tmp_path / "Tacitus.app", tmp_path / "new.app"
    for d in (here, new):
        assert _run("ditto", built / "Tacitus.app", d).returncode == 0
    r = _run("codesign", "--force", "--sign", "-", "--identifier", "org.ea-system.another", new)
    assert r.returncode == 0, r.stderr
    program = here / "Contents" / "MacOS" / "Tacitus"
    with open(tmp_path / "log", "ab") as err:
        proc = subprocess.Popen([sys.executable, "-c", _STOPPED, str(program), "serve", "--queue", str(queue)],
                                stderr=err)
    try:
        deadline = time.time() + 15
        while _run("ps", "-o", "comm=", "-p", proc.pid).stdout.strip() != str(program):
            assert proc.poll() is None and time.time() < deadline, (tmp_path / "log").read_text()
            time.sleep(0.05)
        here.rename(tmp_path / "old.app")
        new.rename(here)
        if old_app_is == "deleted":
            shutil.rmtree(tmp_path / "old.app")
        proc.send_signal(signal.SIGCONT)
        assert proc.wait(15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)
    assert "was replaced" in (tmp_path / "log").read_text()
    assert not (helper_folder / "running.json").exists()


# ── one app in the place of another, under a launch agent ────────────

@pytest.fixture
def mac(tmp_path, queue, helper_folder, monkeypatch):
    """scripts/native_app.py on this Mac, with a release tree of its own."""
    tree, where = tmp_path / "tree", Path("deploy") / "macos" / "tacitus-native"
    (tree / where).mkdir(parents=True)
    template = f"{native_app.LABEL}.plist.in"
    agent = plistlib.loads((ROOT / where / template).read_bytes())
    domain = f"gui/{os.getuid()}"
    if _run("launchctl", "print", domain).returncode != 0:
        domain, agent["LimitLoadToSessionType"] = f"user/{os.getuid()}", "Background"
    print(f"\n{domain}")
    (tree / where / template).write_bytes(plistlib.dumps(agent))
    made = [d for d in (Path.home() / "Applications", Path.home() / "Library" / "LaunchAgents") if not d.exists()]
    it = native_app.Mac(tree=tree, home=Path.home(), queue=queue, domain=domain)
    try:
        yield it
    finally:
        log = HELPER / "helper.log"
        print(log.read_text() if log.exists() else "no log")
        it.remove()
        for d in made:
            if d.exists():
                d.rmdir()


def _release(mac, folder, app):
    """A record in the release's tree for the app at a path, and its zip."""
    folder.mkdir()
    packed, source = folder / native_app.ASSET, secrets.token_hex(20)
    assert _run("ditto", "-c", "-k", "--keepParent", app, packed).returncode == 0
    record = {"release": native_app.release_name(source), "source": source, "size": packed.stat().st_size,
              "sha256": hashlib.sha256(packed.read_bytes()).hexdigest(), "cdhash": native_app.code_hashes(app)}
    (mac.tree / native_app.RECORD_PATH).write_text(json.dumps(record))
    return packed, record["cdhash"]


def _another(app, folder):
    """The same app to a reader and another one to macOS."""
    folder.mkdir()
    new = folder / "Tacitus.app"
    assert _run("ditto", app, new).returncode == 0
    r = _run("codesign", "--force", "--sign", "-", "--preserve-metadata=entitlements,flags,runtime",
             "--identifier", "org.ea-system.another", new)
    assert r.returncode == 0, r.stderr
    return new


def _runs(mac, cdhash, wait=30):
    deadline = time.time() + wait
    while True:
        now = mac.running()
        if now and now["alive"] and now["code_hash"] in cdhash.values():
            return now
        assert time.time() < deadline, now
        time.sleep(0.5)


def test_an_update_starts_the_new_app_and_a_dead_one_gives_way(built, mac, tmp_path, monkeypatch):
    files = {}

    def fetch(release, dest, *, name=native_app.ASSET, limit=0):
        shutil.copy(files["zip"], dest)
    monkeypatch.setattr(native_app, "fetch", fetch)

    files["zip"], first = _release(mac, tmp_path / "r1", built / "Tacitus.app")
    assert first == json.loads((built / "app.json").read_text())["code_hashes"]
    print(mac.bring_up(asked=True))
    pid = _runs(mac, first)["pid"]
    helper = na.NativeHelper(na.QueueTransport(mac.queue, timeout=30))
    assert helper.call("status")["protocol"] == na.PROTOCOL_VERSION
    assert mac.bring_up(asked=False) == "" and _runs(mac, first)["pid"] == pid

    files["zip"], second = _release(mac, tmp_path / "r2", _another(built / "Tacitus.app", tmp_path / "a2"))
    assert second != first
    # Stopped, the running app is one whose request takes long.
    os.kill(pid, signal.SIGSTOP)
    try:
        with monkeypatch.context() as m:
            m.setattr(native_app, "OLD_WAIT_S", 3)
            assert "when the old one has finished" in mac.bring_up(asked=False)
    finally:
        os.kill(pid, signal.SIGCONT)
    t0 = time.time()
    print(mac.bring_up(asked=False), f"({time.time() - t0:.1f} s)")
    assert _runs(mac, second)["pid"] != pid and native_app.code_hashes(mac.app) == second
    assert helper.call("status")["protocol"] == na.PROTOCOL_VERSION
    assert not mac.other.exists()

    dead = _another(built / "Tacitus.app", tmp_path / "a3")
    code = tmp_path / "dead.c"
    code.write_text("int main(void) { return 78; }\n")
    r = _run("cc", "-arch", "arm64", "-arch", "x86_64", "-o", dead / "Contents" / "MacOS" / "Tacitus", code)
    assert r.returncode == 0, r.stderr
    assert _run("codesign", "--force", "--sign", "-", dead).returncode == 0
    files["zip"], _ = _release(mac, tmp_path / "r3", dead)
    monkeypatch.setattr(native_app, "START_WAIT_S", 25)
    with pytest.raises(native_app.AppError, match="did not start.*; the old app is back") as e:
        mac.bring_up(asked=False)
    print(e.value)
    assert native_app.code_hashes(mac.app) == second
    _runs(mac, second)
    assert helper.call("status")["protocol"] == na.PROTOCOL_VERSION
    assert mac.bring_up(asked=False) == ""


def test_the_app_this_tree_names_is_on_github_and_answers(mac):
    record = native_app.read_record(ROOT)
    if record is None:
        pytest.skip("this tree has no helper.json")
    shutil.copy(ROOT / native_app.RECORD_PATH, mac.tree / native_app.RECORD_PATH)
    print(mac.bring_up(asked=True))
    assert native_app.code_hashes(mac.app) == record["cdhash"]
    _runs(mac, record["cdhash"])
    helper = na.NativeHelper(na.QueueTransport(mac.queue, timeout=30))
    assert helper.call("status")["protocol"] == na.PROTOCOL_VERSION


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "-s", "-rs", "--noconftest"]))
