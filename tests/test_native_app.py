"""scripts/native_app.py on any OS: the record it reads, what it accepts, and
each way an app gets into another one's place or does not. The programs of
macOS it starts are made up here (FakeMac); the real ones, with a real app
under a real launch agent, are in tests/test_native_helper_live.py."""
import hashlib
import importlib.util
import io
import json
import plistlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("native_app", ROOT / "scripts" / "native_app.py")
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)

TEMPLATE = "deploy/macos/tacitus-native/org.ea-system.tacitus-native.plist.in"


def hashes(n):
    return {"arm64": f"{n:040x}", "x86_64": f"{n + 0xf0:040x}"}


def zipped(n):
    """A zip with app number n: its program is its two code hashes."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(zipfile.ZipInfo("Tacitus.app/Contents/MacOS/Tacitus"), json.dumps(hashes(n)))
    return out.getvalue()


def record(n, **changes):
    data, source = zipped(n), f"{n:x}".rjust(12, "a").ljust(40, "b")
    return {"release": f"mac-helper-{source[:12]}", "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data), "cdhash": hashes(n), "source": source, **changes}


# ── the record ───────────────────────────────────────────────────────

def test_a_good_record_is_read(tmp_path):
    assert app.read_record(tmp_path) is None
    path = tmp_path / app.RECORD_PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(record(1)))
    assert app.read_record(tmp_path) == record(1)
    path.write_text("{")
    with pytest.raises(app.AppError, match="is not a record"):
        app.read_record(tmp_path)


@pytest.mark.parametrize("bad", [
    [], None, 1, {},
    record(1, more=1),
    {k: v for k, v in record(1).items() if k != "size"},
    record(1, sha256="A" * 64), record(1, sha256="a" * 63), record(1, sha256="a" * 64 + "\n"),
    record(1, sha256=None),
    record(1, size=0), record(1, size=True), record(1, size=1.5), record(1, size="9"),
    record(1, size=app.MAX_ZIP_BYTES + 1),
    record(1, cdhash={"arm64": "a" * 40}), record(1, cdhash=dict(hashes(1), arm="a" * 40)),
    record(1, cdhash=dict(hashes(1), arm64="a" * 39 + '"')), record(1, cdhash="a" * 40),
    record(1, source="a" * 12), record(1, release="mac-helper-other"), record(1, release="v1.2.3"),
    record(1, release="../../evil/evil/releases/download/x"),
])
def test_a_record_in_another_form_is_refused(bad):
    with pytest.raises(ValueError):
        app.parse_record(json.dumps(bad))


def test_a_field_that_is_there_twice_is_refused():
    text = json.dumps(record(1))
    with pytest.raises(ValueError):
        app.parse_record('{"size": 7, ' + text[1:])


def test_a_record_in_this_tree_is_a_good_one():
    app.read_record(ROOT)


# ── a made-up Mac ────────────────────────────────────────────────────

class Clock:
    def __init__(self, on_sleep):
        self.now, self.on_sleep = 1_000_000.0, on_sleep

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, s):
        self.now += s
        self.on_sleep()


class Crash(BaseException):
    """The power goes out."""


class FakeMac:
    """curl, ditto, codesign, launchctl, ps and launchd itself."""

    def __init__(self, tmp_path, monkeypatch):
        self.tree, self.home = tmp_path / "tree", tmp_path / "home"
        (self.tree / TEMPLATE).parent.mkdir(parents=True)
        shutil.copy(ROOT / TEMPLATE, self.tree / TEMPLATE)
        self.home.mkdir()
        self.mac = app.Mac(tree=self.tree, home=self.home, queue=tmp_path / "queue", domain="gui/7")
        self.logged_in, self.loaded = True, False
        self.published, self.broken = {}, set()     # what GitHub has; the apps that do not start
        self.net_down, self.fetches, self.commands = False, 0, []
        self.pid, self.live = 100, None              # (pid, code hash)
        self.busy_until = self.born = 0             # the running app's request ends; it started
        self.restless = set()                        # the apps that run two seconds
        self.bootstrap_fails = 0
        self.crash_at = None
        monkeypatch.setattr(app, "run", self.run)
        monkeypatch.setattr(app, "swap", self.swap)
        self.clock = Clock(self.launchd)
        monkeypatch.setattr(app, "time", self.clock)

    def release(self, n, **changes):
        """A signed release that names app number n."""
        doc = record(n)
        self.published[doc["release"]] = zipped(n)
        doc.update(changes)
        (self.tree / app.RECORD_PATH).write_text(json.dumps(doc))
        return doc

    def installed(self):
        """The number of the app in ~/Applications."""
        try:
            return int(json.loads(self.mac.program.read_text())["arm64"], 16)
        except FileNotFoundError:
            return None

    def launchd(self):
        """The running app stops when another is on disk; launchd starts what is there."""
        n = self.installed()
        want = None if n is None or not self.loaded or n in self.broken else hashes(n)["arm64"]
        if self.live and (self.live[1] == want and (n not in self.restless or self.clock.now < self.born + 2) or
                          self.loaded and self.clock.now < self.busy_until):
            return
        self.live = None
        if want:
            self.pid += 1
            self.live, self.born = (self.pid, want), self.clock.now
            (self.mac.helper / "running.json").write_text(json.dumps(
                {"code_hash": want, "pid": self.pid, "started": "2026-01-01T00:00:00Z", "version": "1"}))
        elif n in self.broken:
            (self.mac.helper / "helper.log").write_text("Tacitus: not started: made-up reason\n")

    def swap(self, one, other):
        self.crash("before the swap")
        aside = one.with_name("aside")
        one.rename(aside)
        other.rename(one)
        aside.rename(other)
        self.crash("after the swap")

    def crash(self, where):
        if self.crash_at == where:
            self.crash_at = None
            raise Crash

    def run(self, *cmd, timeout=60):
        cmd = [str(c) for c in cmd]
        self.commands.append(cmd)
        rc, out, err = getattr(self, "_" + Path(cmd[0]).name)(cmd)
        return subprocess.CompletedProcess(cmd, rc, out, err)

    def _curl(self, cmd):
        self.fetches += 1
        self.crash("in the download")
        dest, url = Path(cmd[cmd.index("--output") + 1]), cmd[-1]
        assert "=https" == cmd[cmd.index("--proto") + 1] == cmd[cmd.index("--proto-redir") + 1]
        base = f"https://github.com/{app.REPO}/releases/download/"
        assert url.startswith(base) and url.endswith("/Tacitus.app.zip")
        if self.net_down:
            return 6, "", "curl: (6) Could not resolve host: github.com"
        dest.write_bytes(self.published[url[len(base):].split("/")[0]])
        return 0, "", ""

    def _ditto(self, cmd):
        with zipfile.ZipFile(cmd[-2]) as z:
            z.extractall(cmd[-1])
        return 0, "", ""

    def _codesign(self, cmd):
        program = Path(cmd[-1]) / "Contents" / "MacOS" / "Tacitus"
        have = json.loads(program.read_text())
        if "--verify" not in cmd:
            return 0, "", f"Executable=x\nCDHash={have[cmd[cmd.index('--arch') + 1]]}\n"
        rule = cmd[cmd.index("-R") + 1]
        assert "--strict" in cmd and "--all-architectures" in cmd and rule.startswith("=cdhash H")
        return (0 if all(f'H"{h}"' in rule for h in have.values()) else 3), "", ""

    def _launchctl(self, cmd):
        verb, target = cmd[1], cmd[2]
        if verb == "print":
            return (0 if (self.logged_in and (self.loaded or target == "gui/7")) else 113), "", ""
        if verb == "bootout":
            self.loaded = False
            self.crash("after the unload")
        if verb == "bootstrap" and self.bootstrap_fails:
            self.bootstrap_fails -= 1
            return 5, "", "Bootstrap failed: 5: Input/output error"
        if verb == "bootstrap":
            assert self.logged_in and cmd[3] == str(self.mac.agent)
            self.loaded = True
        self.launchd()
        return 0, "", ""

    def _ps(self, cmd):
        up = self.live and str(self.live[0]) == cmd[-1]
        return (0, f"{self.mac.program}\n", "") if up else (1, "", "")

    # what a person or the updater does

    def install(self):
        return self.mac.bring_up(asked=True)

    def ensure(self):
        return self.mac.bring_up(asked=False)

    def settled(self):
        """One whole app and nothing left over from putting it there."""
        assert "swap" not in self.mac.state()
        assert sorted(p.name for p in self.mac.work.iterdir()) in (["lock", "state.json"], ["lock"])


@pytest.fixture
def fake(tmp_path, monkeypatch):
    return FakeMac(tmp_path, monkeypatch)


# ── install ──────────────────────────────────────────────────────────

def test_install_fetches_checks_places_and_starts_the_app(fake):
    fake.release(1)
    assert "runs" in fake.install()
    assert fake.installed() == 1 and fake.live and fake.loaded
    fake.settled()
    agent = plistlib.loads(fake.mac.agent.read_bytes())
    assert agent["ProgramArguments"] == [str(fake.mac.program), "serve", "--queue", str(fake.mac.queue)]
    assert "@" not in fake.mac.agent.read_text()
    assert oct(fake.mac.agent.stat().st_mode)[-3:] == "644"
    for folder in (fake.mac.work, fake.mac.helper, fake.mac.queue):
        assert oct(folder.stat().st_mode)[-3:] == "700"
    status = fake.mac.status()
    assert status["asked"] and status["installed"] == status["recorded"]["cdhash"] == hashes(1)
    assert status["running"]["alive"] and not status["waiting"] and status["error"] is None
    app._print_status(status)


def test_a_second_install_leaves_the_app_alone(fake):
    fake.release(1)
    fake.install()
    was = fake.mac.program.stat().st_ino
    assert "runs" in fake.install()
    assert fake.fetches == 1 and fake.mac.program.stat().st_ino == was


def test_a_release_without_a_record_says_so(fake):
    with pytest.raises(app.AppError, match="no ready-built Mac app yet"):
        fake.install()
    assert fake.ensure() == ""
    assert not fake.mac.app.exists() and not fake.mac.agent.exists() and fake.fetches == 0


@pytest.mark.parametrize("changes,why", [
    ({"sha256": "0" * 64}, "sha256"), ({"size": 5}, "size"), ({"cdhash": hashes(2)}, "code hashes")])
def test_what_is_not_the_recorded_app_is_never_placed(fake, changes, why):
    fake.release(1, **changes)
    with pytest.raises(app.AppError, match=why):
        fake.install()
    assert fake.installed() is None and not fake.loaded
    assert why in fake.mac.status()["error"]["why"]
    fake.settled()


def test_a_first_app_that_does_not_start_stays_and_is_reported(fake):
    fake.release(1)
    fake.broken.add(1)
    with pytest.raises(app.AppError) as e:
        fake.install()
    assert "did not start" in str(e.value) and "made-up reason" in str(e.value)
    assert "old app" not in str(e.value)
    assert fake.installed() == 1
    fake.settled()
    assert fake.ensure() == "" and fake.fetches == 1


def test_with_nobody_logged_in_the_app_waits_for_the_login(fake):
    fake.release(1)
    fake.logged_in = False
    assert "next login" in fake.install()
    assert fake.installed() == 1 and fake.mac.agent.exists() and not fake.loaded
    assert "next login" in fake.ensure()
    fake.logged_in = fake.loaded = True
    fake.launchd()
    assert "runs" in fake.ensure()
    fake.settled()
    assert fake.ensure() == ""


# ── the hourly run ───────────────────────────────────────────────────

@pytest.fixture
def on_one(fake):
    fake.release(1)
    fake.install()
    fake.commands.clear()
    return fake


def test_the_same_record_touches_nothing(on_one):
    seen = {p: p.stat().st_mtime_ns for p in on_one.home.rglob("*") if p.name != "lock"}
    live = on_one.live
    assert on_one.ensure() == ""
    assert {p: p.stat().st_mtime_ns for p in on_one.home.rglob("*") if p.name != "lock"} == seen
    assert on_one.live == live and on_one.fetches == 1
    assert {Path(c[0]).name for c in on_one.commands} == {"codesign", "launchctl"}


def test_a_new_record_brings_the_new_app(on_one):
    on_one.release(2)
    line = on_one.ensure()
    assert "runs" in line and "request-access" in line
    assert on_one.installed() == 2 and on_one.live[1] == hashes(2)["arm64"]
    on_one.settled()


def test_a_new_app_that_does_not_start_gives_way_to_the_old_one(on_one):
    on_one.release(2)
    on_one.broken.add(2)
    with pytest.raises(app.AppError, match="made-up reason; the old app is back"):
        on_one.ensure()
    assert on_one.installed() == 1
    on_one.settled()
    # The hourly run leaves that app alone; a person may try it again.
    assert on_one.ensure() == "" and on_one.fetches == 2
    assert "did not start" in on_one.mac.status()["error"]["why"]
    on_one.broken.clear()
    assert "runs" in on_one.install()
    assert on_one.installed() == 2 and on_one.mac.status()["error"] is None


def test_a_new_app_that_stops_again_and_again_gives_way_too(on_one):
    on_one.release(2)
    on_one.restless.add(2)
    with pytest.raises(app.AppError, match="the old app is back"):
        on_one.ensure()
    assert on_one.installed() == 1
    on_one.settled()


def test_an_old_app_at_work_finishes_its_request_first(on_one):
    """The new one then has its whole time to start."""
    on_one.release(2)
    on_one.busy_until = on_one.clock.now + 170
    assert "runs" in on_one.ensure()
    assert on_one.live[1] == hashes(2)["arm64"]
    on_one.settled()


@pytest.mark.parametrize("starts", [True, False])
def test_an_old_app_at_work_for_long_keeps_the_exchange_open(on_one, starts):
    on_one.release(2)
    pid = on_one.live[0]
    on_one.busy_until = on_one.clock.now + 3600
    for _ in range(2):
        assert "when the old one has finished" in on_one.ensure()
        assert on_one.live[0] == pid and on_one.installed() == 2 and on_one.mac.other.is_dir()
        assert "refused" not in on_one.mac.state() and on_one.mac.status()["error"] is None
    on_one.clock.now = on_one.busy_until
    if starts:
        assert "runs" in on_one.ensure()
    else:
        on_one.broken.add(2)
        with pytest.raises(app.AppError, match="made-up reason; the old app is back"):
            on_one.ensure()
    assert on_one.installed() == (2 if starts else 1) and on_one.fetches == 2
    on_one.settled()


def test_a_person_ends_an_old_app_that_never_finishes(on_one):
    on_one.release(2)
    on_one.busy_until = float("inf")
    on_one.ensure()
    assert "runs" in on_one.install()
    assert on_one.live[1] == hashes(2)["arm64"] and on_one.fetches == 2
    on_one.settled()


def test_the_next_record_is_tried_after_a_refused_one(on_one):
    on_one.release(2)
    on_one.broken.add(2)
    with pytest.raises(app.AppError):
        on_one.ensure()
    on_one.release(3)
    on_one.ensure()
    assert on_one.installed() == 3


def test_a_failed_download_leaves_the_old_app_and_waits_longer_each_time(on_one):
    on_one.release(2)
    on_one.net_down = True
    tried = []
    for hour in range(60):
        before = on_one.fetches
        try:
            assert on_one.ensure() == ""
        except app.AppError as e:
            assert "Could not resolve host" in str(e)
        if on_one.fetches > before:
            tried.append(hour)
        assert on_one.installed() == 1 and on_one.live
        on_one.clock.now += 3600
    assert tried == [0, 1, 3, 7, 15, 31, 55]
    # A person need not wait, and the next record starts from the first hour.
    on_one.net_down = False
    assert "runs" in on_one.install()
    on_one.settled()


def test_the_record_of_an_older_release_brings_its_app_back(on_one):
    on_one.release(2)
    on_one.ensure()
    on_one.release(1)
    on_one.ensure()
    assert on_one.installed() == 1 and on_one.live[1] == hashes(1)["arm64"]


def test_nobody_logged_in_keeps_both_apps_until_the_new_one_is_proven(on_one):
    on_one.logged_in = on_one.loaded = False
    on_one.launchd()
    on_one.release(2)
    assert "next login" in on_one.ensure()
    assert on_one.installed() == 2 and on_one.mac.other.is_dir() and on_one.mac.status()["waiting"]
    on_one.release(3)
    on_one.ensure()
    assert on_one.installed() == 2 and on_one.fetches == 2    # the open one first
    on_one.broken.update({2, 3})
    on_one.logged_in = on_one.loaded = True
    with pytest.raises(app.AppError):
        on_one.ensure()
    assert on_one.installed() == 1
    on_one.settled()


@pytest.mark.parametrize("where,after", [("in the download", 1), ("before the swap", 1), ("after the swap", 2)])
def test_a_run_that_ends_in_the_middle_is_finished_by_the_next(on_one, where, after):
    on_one.release(2)
    on_one.crash_at = where
    with pytest.raises(Crash):
        on_one.ensure()
    assert on_one.installed() == after
    if after == 1:
        (on_one.mac.work / "fetch-made-up").mkdir()    # what a power cut leaves
    assert "runs" in on_one.ensure()
    assert on_one.installed() == 2
    on_one.settled()


@pytest.mark.parametrize("where,after", [("before the swap", 2), ("after the swap", 1)])
def test_a_swap_back_that_ends_in_the_middle_is_finished_too(on_one, where, after):
    on_one.release(2)
    on_one.broken.add(2)
    swap = app.swap

    def second_swap(one, other):
        app.swap = armed
        swap(one, other)

    def armed(one, other):
        app.swap = swap
        on_one.crash_at = where
        swap(one, other)
    app.swap = second_swap
    with pytest.raises(Crash):
        on_one.ensure()
    assert on_one.installed() == after
    with pytest.raises(app.AppError, match="did not start"):
        on_one.ensure()
    assert on_one.installed() == 1 and on_one.fetches == 2
    on_one.settled()


def change_agent(fake):
    template = fake.tree / TEMPLATE
    template.write_text(template.read_text().replace("<integer>10</integer>", "<integer>20</integer>"))


@pytest.mark.parametrize("new_app", [False, True])
@pytest.mark.parametrize("ends", ["the load fails", "power loss"])
def test_a_launch_agent_that_was_not_loaded_again_is_loaded_by_the_next_run(on_one, new_app, ends):
    change_agent(on_one)
    if new_app:
        on_one.release(2)
    if ends == "power loss":
        on_one.crash_at = "after the unload"
    else:
        on_one.bootstrap_fails = 5
    with pytest.raises((app.AppError, Crash)):
        on_one.ensure()
    assert not on_one.loaded
    on_one.ensure()
    assert on_one.loaded and on_one.live[1] == hashes(2 if new_app else 1)["arm64"]
    on_one.settled()
    # One the owner turns off after that stays off.
    on_one.loaded = False
    on_one.launchd()
    assert on_one.ensure() == "" and not on_one.loaded


def test_a_changed_launch_agent_stays_off_when_the_owner_turned_it_off(on_one):
    on_one.loaded = False
    on_one.launchd()
    change_agent(on_one)
    for _ in range(2):
        assert on_one.ensure() == "" and not on_one.loaded


def test_a_changed_launch_agent_is_loaded_again(on_one):
    pid = on_one.live[0]
    change_agent(on_one)
    assert on_one.ensure() == ""
    assert plistlib.loads(on_one.mac.agent.read_bytes())["ThrottleInterval"] == 20
    assert on_one.loaded and on_one.live[0] != pid and on_one.fetches == 1


def test_a_run_at_work_is_not_joined(on_one):
    with on_one.mac.locked():
        with pytest.raises(app.AppError, match="another run"):
            on_one.ensure()


def test_remove_takes_the_app_away_and_leaves_the_owners_files(on_one):
    (on_one.mac.helper / "helper.log").write_text("made-up")
    on_one.mac.remove()
    assert not on_one.loaded
    for gone in (on_one.mac.app, on_one.mac.agent, on_one.mac.work, on_one.mac.helper / "running.json"):
        assert not gone.exists(), gone
    assert on_one.mac.queue.is_dir() and (on_one.mac.helper / "helper.log").exists()


# ── the doctor ───────────────────────────────────────────────────────

def test_the_doctor_says_whether_the_app_runs_and_is_the_recorded_one(fake):
    def row():
        return app.doctor_row(fake.mac.status())
    fake.release(1)
    assert row() is None
    fake.install()
    assert row()["status"] == "PASS" and "names" in row()["detail"]
    fake.release(2)
    fake.broken.add(2)
    assert row()["status"] == "WARN" and "hourly update" in row()["fix"]
    with pytest.raises(app.AppError):
        fake.ensure()
    fake.launchd()
    assert row()["status"] == "WARN" and "made-up reason" in row()["detail"]
    (fake.tree / app.RECORD_PATH).unlink()
    assert row()["status"] == "PASS"
    fake.loaded = False
    fake.launchd()
    assert row()["status"] == "FAIL" and "native_app.py install" in row()["fix"]
    fake.logged_in = False
    assert row()["status"] == "FAIL" and "nobody is logged in" in row()["detail"]


def test_the_doctor_starts_no_program_on_a_mac_whose_owner_did_not_ask_for_the_app(fake, monkeypatch):
    spec = importlib.util.spec_from_file_location("ea_doctor_for_native_app", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    rows = []
    monkeypatch.setattr(doctor, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(doctor, "_native_app", lambda: SimpleNamespace(
        Mac=lambda home: fake.mac, doctor_row=app.doctor_row))
    monkeypatch.setattr(doctor, "rec", lambda status, name, detail="", fix="": rows.append(name))
    fake.release(1)
    doctor.check_native_accounts(fake.mac.home / ".ea")
    assert fake.commands == [] and "the Tacitus app" not in rows
    fake.install()
    doctor.check_native_accounts(fake.mac.home / ".ea")
    assert "the Tacitus app" in rows


# ── a helper built by hand from an older release ─────────────────────

@pytest.fixture
def by_hand(fake, monkeypatch):
    """Its launch agent has the app's label and starts another program."""
    fake.release(1)
    fake.mac.agent.parent.mkdir(parents=True)
    fake.mac.agent.write_bytes(plistlib.dumps({"Label": app.LABEL, "ProgramArguments": [
        "/usr/local/libexec/tacitus-native/tacitus-native", "serve", "--queue", str(fake.mac.queue)]}))
    fake.loaded = True
    monkeypatch.setattr(app, "Mac", lambda: fake.mac)
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setattr(app.os, "geteuid", lambda: 501)
    return fake


def test_the_hourly_run_and_the_doctor_leave_a_helper_built_by_hand_alone(by_hand):
    was = by_hand.mac.agent.read_bytes()
    assert app.main(["ensure"]) == 0
    assert by_hand.commands == [] and by_hand.mac.agent.read_bytes() == was
    assert not by_hand.mac.work.exists() and not by_hand.mac.app.exists()
    assert app.doctor_row(by_hand.mac.status()) is None


def test_install_puts_the_app_in_the_place_of_a_helper_built_by_hand(by_hand):
    assert app.main(["install"]) == 0
    assert plistlib.loads(by_hand.mac.agent.read_bytes())["ProgramArguments"][0] == str(by_hand.mac.program)
    assert ["bootout", "bootstrap"] == [c[1] for c in by_hand.commands if c[1].startswith("boot")]
    assert by_hand.live and by_hand.mac.asked() and app.doctor_row(by_hand.mac.status())["status"] == "PASS"
    by_hand.release(2)
    assert app.main(["ensure"]) == 0 and by_hand.installed() == 2


@pytest.mark.parametrize("damaged", [b"", b"<plist><dict>", b"<plist", plistlib.dumps({}), plistlib.dumps([]),
                                     plistlib.dumps({"ProgramArguments": []})])
def test_a_damaged_launch_agent_is_reported_and_written_again(on_one, damaged):
    on_one.mac.agent.write_bytes(damaged)
    on_one.loaded = False
    on_one.launchd()
    assert app.doctor_row(on_one.mac.status())["status"] == "FAIL"
    on_one.install()
    assert app.doctor_row(on_one.mac.status())["status"] == "PASS"


# ── the command ──────────────────────────────────────────────────────

def test_ensure_does_nothing_on_a_mac_without_the_launch_agent(fake, monkeypatch, capsys):
    fake.release(1)
    monkeypatch.setattr(app, "Mac", lambda: fake.mac)
    monkeypatch.setattr(app, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setattr(app.os, "geteuid", lambda: 501)
    assert app.main(["ensure"]) == 0
    assert fake.commands == [] and not fake.mac.work.exists() and capsys.readouterr() == ("", "")
    assert app.main(["install"]) == 0
    assert app.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out.split("\n", 1)[1])["running"]["alive"]
    monkeypatch.setattr(app.os, "geteuid", lambda: 0)
    assert app.main(["install"]) == 1 and "without sudo" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "darwin", reason="the answer on another OS")
def test_another_os_is_told_so():
    for verb, rc in (("ensure", 0), ("install", 1)):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "native_app.py"), verb],
                           capture_output=True, text=True)
        assert r.returncode == rc and "macOS only" in r.stderr
