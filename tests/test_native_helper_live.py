"""Tacitus.app, the macOS helper, built and run on a Mac
(deploy/macos/tacitus-native/app/).

build-app.sh makes the app for both processors, and the app answers. Its
sandbox profile is tried from the inside by a probe built with the app's own
Sandbox.swift (tests/native_helper_probe.swift): each way out works without
the profile and is refused under it. Then the app serves a real queue: what
it says about itself while it runs, each kind of file it must not read, each
start it must refuse, and the exit that lets an update take over.

Not here, because it needs a person at the screen: the permission prompts
and what they say, and any read of a calendar, a contact or a message.

`serve` takes its folder from the account's own record, so these cases make
~/Library/Application Support/Tacitus/helper in the real home and take it
away again. They run on a disposable GitHub-hosted runner
(scripts/dev/vm_install_check.py ci_refusal), or on a test Mac with
TACITUS_HELPER_LIVE=1, and never where that folder already is: a Mac with
the helper installed. CI's `sandbox-live` job runs them with --noconftest.
Made-up values only.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import platform
import secrets
import shutil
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

_spec = importlib.util.spec_from_file_location("vm_install_check", ROOT / "scripts" / "dev" / "vm_install_check.py")
vic = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vic   # dataclasses look their module up
_spec.loader.exec_module(vic)


def _why_not() -> str:
    if sys.platform != "darwin":
        return "the app is built and run on macOS only"
    if os.environ.get("WALL_TOOL_GUARD"):
        return "the wall refuses host tools; CI's sandbox-live job runs this file"
    if vic.ci_refusal() and os.environ.get("TACITUS_HELPER_LIVE") != "1":
        return "runs on a GitHub-hosted runner, or on a test Mac with TACITUS_HELPER_LIVE=1"
    if os.path.lexists(HELPER):
        return f"{HELPER} is there: this Mac has the helper"
    return ""


_skip = _why_not()
pytestmark = pytest.mark.skipif(bool(_skip), reason=_skip)


def _run(*cmd, timeout=600, **kw):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("built")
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
    r = _run("swiftc", "-swift-version", "5", "-o", src / "probe", src / "main.swift", APP_SRC / "Sandbox.swift")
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
                "list keychains"):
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
    for way in ("keychain service", "download service"):
        assert free[way] == "0" and held[way] == "1100", way
    for way in ("open apps", "make launchd jobs"):
        assert free[way] == "allowed" and held[way] == "denied", way
    assert not held["ask Finder"].startswith("exit 0")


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


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "-s", "-rs", "--noconftest"]))
