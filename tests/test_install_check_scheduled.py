"""scripts/dev/install_check_scheduled.py: the scheduled install check.

Runs the wrapper against the scripted machine of test_vm_install_check.py
(a fake runner: never a real machine). Made-up values only; the address in
the targets file must never reach the log, the reports or the status light.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import test_vm_install_check as base  # noqa: E402

spec = importlib.util.spec_from_file_location("install_check_scheduled",
                                              ROOT / "scripts" / "dev" / "install_check_scheduled.py")
W = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = W
spec.loader.exec_module(W)

import heavy_lock  # noqa: E402
import scheduled_runs as R  # noqa: E402
import status_light as L  # noqa: E402

vic = base.vic
ADDRESS = "tester@203.0.113.9"   # TEST-NET-3: never a real machine
NOW = 1_800_000_000.0


@pytest.fixture
def private(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setenv("HEAVY_LOCK_FILE", str(tmp_path / "heavy.lock"))
    monkeypatch.delenv("HEAVY_LOCK_HELD", raising=False)
    monkeypatch.setattr(vic, "_local_names", lambda: {"localhost", "127.0.0.1", "::1", "devbox"})
    return d


def _targets(private, **extra):
    f = private / W.TARGETS_FILE
    f.write_text(json.dumps({"targets": {"test-mac": {"host": ADDRESS, **extra}}}))
    f.chmod(0o600)


class Machine:
    """What the wrapper reaches: the scripted machine, and what it was asked."""

    def __init__(self, overrides=None):
        self.runners, self.overrides = [], overrides

    def __call__(self, host):
        assert host == ADDRESS
        r = base.FakeRunner(host, base.LINUX_FACTS, self.overrides)
        self.runners.append(r)
        return r


def _go(private, machine=None, probe=lambda h: True, keep=8, **kw):
    lines = []
    rc = W.run_once("test-mac", private=private, keep=keep, factory=machine or Machine(), probe=probe,
                    log=lines.append, now=NOW, **kw)
    return rc, lines


def test_a_green_run_keeps_its_report_and_records_a_pass(private):
    _targets(private)
    rc, lines = _go(private)
    assert rc == 0
    assert len(list((private / W.REPORTS).glob("*.json"))) == 1
    assert R.load()[W.JOB]["fails"] == 0
    assert len(lines) == 1 and lines[0].startswith("test-mac: PASS")


def test_the_address_is_in_no_log_line_no_report_and_no_light_entry(private, tmp_path):
    _targets(private)
    bad = [("root-step.exp", lambda: vic.Result(1, "failed: service-account\n"))]
    rc, lines = _go(private, Machine(bad))
    texts = lines + [p.read_text() for p in (private / W.REPORTS).iterdir()]
    ctx = L.Ctx(now=NOW, private=private, logs=tmp_path / "logs", sentinel_dir=tmp_path / "s",
                boundary_file=tmp_path / "a" / "s.json", ea=tmp_path / "ea", live=tmp_path / "live")
    for c in L.src_scheduled(ctx):
        texts += [c.title, c.line, c.todo, c.detail]
    assert rc == 1 and texts
    assert not any(ADDRESS in t or "203.0.113" in t for t in texts)


def test_a_failed_step_shows_as_one_yellow_entry_with_its_ids_and_a_green_run_clears_it(private, tmp_path):
    _targets(private)
    bad = [("root-step.exp", lambda: vic.Result(1, "failed: service-account\n"))]
    assert _go(private, Machine(bad))[0] == 1
    entry = R.load()[W.JOB]
    assert entry["fails"] == 1 and entry["error"] == "failed steps: root"
    ctx = L.Ctx(now=NOW, private=private, logs=tmp_path / "logs", sentinel_dir=tmp_path / "s",
                boundary_file=tmp_path / "a" / "s.json", ea=tmp_path / "ea", live=tmp_path / "live")
    (c,) = L.src_scheduled(ctx)
    assert (c.id, c.level, c.title) == ("scheduled:install-check", "warn", "Install check failed")
    assert "failed steps: root" in c.detail and "install-check/reports" in c.detail
    assert _go(private)[0] == 0
    assert L.src_scheduled(ctx) == [] and R.load()[W.JOB]["fails"] == 0


def test_an_unreachable_machine_is_skipped_with_one_line_and_nothing_recorded(private):
    _targets(private)
    machine = Machine()
    rc, lines = _go(private, machine, probe=lambda h: False)
    assert rc == 0 and lines == ["test-mac: not reachable, skipped"]
    assert not machine.runners and W.JOB not in R.load()


def test_a_held_heavy_run_lock_skips_the_run(private):
    _targets(private)
    fds = []
    for slot in heavy_lock.slot_paths():
        fd = heavy_lock.os.open(slot, heavy_lock.os.O_RDWR | heavy_lock.os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    try:
        machine = Machine()
        rc, lines = _go(private, machine)
    finally:
        for fd in fds:
            heavy_lock.os.close(fd)
    assert rc == 0 and lines == ["test-mac: every heavy-run slot is held, skipped"]
    assert not machine.runners and W.JOB not in R.load()


def test_only_the_newest_reports_are_kept(private):
    _targets(private)
    reports = private / W.REPORTS
    reports.mkdir(parents=True)
    for day in ("20260101", "20260102", "20260103"):
        for ext in (".json", ".md"):
            (reports / f"{day}T000000-macos-26-assistant{ext}").write_text("{}")
    assert _go(private, keep=2)[0] == 0
    names = sorted(p.stem for p in reports.glob("*.json"))
    assert len(names) == 2 and names[0].startswith("20260103") and not list(reports.glob("20260101*"))
    assert not list(reports.glob("20260102*"))


def test_a_restore_command_replaces_the_harness_reset(private):
    _targets(private, restore="made-up-restore-command")
    ran = []
    machine = Machine()
    rc, _ = _go(private, machine, restore=lambda cmd: ran.append(cmd) or 0)
    assert rc == 0 and ran == ["made-up-restore-command"]
    assert not any("rm -rf ~/.ea" in c for r in machine.runners for c in r.calls)
    _targets(private)
    machine = Machine()
    _go(private, machine)
    assert any("rm -rf ~/.ea" in c for r in machine.runners for c in r.calls)   # the harness's own reset


def test_a_restore_that_fails_records_nothing(private):
    _targets(private, restore="made-up-restore-command")
    rc, lines = _go(private, restore=lambda cmd: 1)
    assert rc == 2 and "restore command failed" in lines[0] and W.JOB not in R.load()


def test_an_unknown_target_is_not_run(private):
    _targets(private)
    lines = []
    rc = W.run_once("other", private=private, factory=Machine(), probe=lambda h: True, log=lines.append)
    assert rc == 2 and ADDRESS not in "".join(lines)


def test_a_targets_file_the_owner_does_not_hold_alone_is_refused(private):
    _targets(private)
    (private / W.TARGETS_FILE).chmod(0o666)
    rc, lines = _go(private)
    assert rc == 2 and "not usable" in lines[0] and W.JOB not in R.load()
