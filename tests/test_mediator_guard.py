"""preprocessor/mediator_guard.py: is the mail mediator's guard on owner
files in effect on the running unit (#925)?

The reading itself needs a running unit (tests/test_mediator_guard_live.py
runs one on a disposable runner). These cases pin the parts that decide a
verdict on a made-up /proc: the label, access through the mediator's root
(mode bits stand in for its read-only mounts), the two controls, the
unit's list, the profile on disk against the code's, and the lines the
boundary audit and the doctor print. Made-up homes and values only.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

import mediator_guard as mg  # noqa: E402

NAMES = ["bot.env", "chat.json", "plugins.lock.json", "plugins-staging", "webchat.sqlite-wal"]
PID = 4242

root_only = pytest.mark.skipif(os.geteuid() == 0, reason="mode bits do not stop root")


def _world(tmp_path: Path, *, guarded=("bot.env", "chat.json", "plugins.lock.json", "plugins-staging"),
           sandboxed=True, label="unconfined"):
    """A made-up owner home, and a /proc whose entry for the mediator shows
    that home through its root as the mediator would see it: a guarded
    name read-only, any other one writable."""
    home = tmp_path / "home" / "owner-made-up"
    priv = home / ".ea-private"
    (priv / "plugins-staging").mkdir(parents=True)
    for n in ("bot.env", "chat.json", "plugins.lock.json"):
        (priv / n).write_text("{}\n")
    proc = tmp_path / "proc"
    seen = proc / str(PID) / "root" / str(home).lstrip("/")
    (seen / ".ea-private" / "plugins-staging").mkdir(parents=True)
    for n in ("bot.env", "chat.json", "plugins.lock.json"):
        (seen / ".ea-private" / n).write_text("{}\n")
    for n in guarded:
        os.chmod(seen / ".ea-private" / n, 0o555 if n == "plugins-staging" else 0o444)
    if sandboxed:
        os.chmod(seen, 0o555)
    (proc / str(PID) / "attr").mkdir()
    (proc / str(PID) / "attr" / "current").write_text(label + "\n")
    return home, proc


def _listed(home: Path, names=NAMES) -> str:
    return " ".join(f"-{home}/.ea-private/{n}" for n in names)


def test_the_names_are_the_sandbox_lists():
    names = mg.guarded_names()
    for n in ("bot.env", "secrets.env", "chat.json", "plugins.lock.json", "webchat.sqlite", "update"):
        assert n in names
    assert "plugin-card-tokens.json" not in names and "plugins" not in names


@root_only
def test_a_guarded_file_whose_mount_is_gone_reads_as_writable(tmp_path):
    home, proc = _world(tmp_path, guarded=("chat.json", "plugins.lock.json", "plugins-staging"))
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home))
    assert r["seen"] and r["sandboxed"] and r["label"] == "unconfined"
    assert r["present"] == 4            # webchat.sqlite-wal does not exist
    assert r["writable"] == ["bot.env"] and r["unlisted"] == []
    status, detail, fix = mg.verdict(r)
    assert status == "WARN" and "1 of 4 owner files are writable" in detail
    assert "bot.env" in detail and "read-only mount is gone" in detail
    assert fix == "sudo bash deploy/harden-permissions.sh"


@root_only
def test_a_unit_written_before_the_list_is_named_as_such(tmp_path):
    home, proc = _world(tmp_path, guarded=())
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only="")
    status, detail, _ = mg.verdict(r)
    assert status == "WARN" and r["unlisted"] == r["writable"] and len(r["writable"]) == 4
    assert "does not make read-only" in detail and "mount is gone" not in detail


@root_only
def test_every_mount_in_place_is_still_a_warning_without_the_profile(tmp_path):
    home, proc = _world(tmp_path)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home))
    assert r["writable"] == []
    status, detail, fix = mg.verdict(r)
    assert status == "WARN" and "by mount alone" in detail and "next rewrite" in detail and fix


@root_only
def test_under_the_profile_it_passes_and_names_the_mounts_it_covers(tmp_path):
    home, proc = _world(tmp_path, guarded=("plugins-staging",), label="ea-mail-mediator//&unconfined (enforce)")
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home))
    status, detail, fix = mg.verdict(r, matches=True)
    assert status == "PASS" and fix == ""
    assert "enforce mode" in detail and "3 of their read-only mounts went" in detail
    status, detail, fix = mg.verdict(r, matches=False)
    assert status == "WARN" and "differs" in detail and fix
    # complain mode is not the guard
    home2, proc2 = _world(tmp_path / "c", label="ea-mail-mediator (complain)")
    assert mg.verdict(mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only=""))[0] == "WARN"


@root_only
def test_the_controls_catch_a_blind_reading_and_a_unit_with_no_sandbox(tmp_path):
    home, proc = _world(tmp_path, sandboxed=False)
    status, detail, _ = mg.verdict(mg.inspect(home, PID, proc=proc, names=NAMES, read_only=""))
    assert status == "WARN" and "no sandbox" in detail
    # No entry for the pid (another user's process, or gone): nothing reads
    # as writable, and that is not a pass.
    r = mg.inspect(home, PID + 1, proc=proc, names=NAMES, read_only="")
    assert not r["seen"] and r["writable"] == []
    status, detail, _ = mg.verdict(r)
    assert status == "WARN"


@root_only
def test_a_credential_store_the_mediator_can_read_is_named(tmp_path):
    """A hiding mount of a file goes with a rewrite as a read-only one does
    (the Claude CLI rewrites its own settings file often)."""
    home, proc = _world(tmp_path)
    seen = proc / str(PID) / "root" / str(home).lstrip("/")
    os.chmod(seen, 0o755)
    for n in (".netrc", ".claude.json"):
        (home / n).write_text("made-up\n")
        (seen / n).write_text("made-up\n")
    os.chmod(seen / ".netrc", 0o000)                 # still hidden
    os.chmod(seen, 0o555)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), hidden=[".netrc", ".claude.json"])
    assert r["readable"] == [".claude.json"]
    status, detail, _ = mg.verdict(r)
    assert status == "WARN" and "Credential stores it can read: .claude.json." in detail
    r["label"] = "ea-mail-mediator (enforce)"
    assert mg.verdict(r, matches=True)[0] == "PASS"   # the profile hides them by path
    assert ".claude.json" in mg.hidden_names() and ".ssh" in mg.hidden_names()


def test_the_units_list_is_read_by_name_under_the_private_directory():
    priv = Path("/home/owner-made-up/.ea-private")
    value = f"-{priv}/bot.env -{priv}/plugins-staging {priv}x/chat.json /etc/x"
    assert mg.declared(priv, value) == {"bot.env", "plugins-staging"}


def test_the_profile_on_disk_is_compared_with_the_one_the_code_writes(tmp_path):
    home = Path("/home/owner-made-up")
    text = subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_profile "$1"', str(mg.SANDBOX_SH), str(home)],
                          capture_output=True, text=True, check=True).stdout
    f = tmp_path / "ea-mail-mediator"
    assert mg.profile_matches(home, f) is None
    f.write_text(text)
    assert mg.profile_matches(home, f) is True
    f.write_text(text.replace("chat.json", "chat-old.json"))
    assert mg.profile_matches(home, f) is False


def test_nothing_to_judge_when_no_mediator_runs():
    assert mg.check(Path("/home/owner-made-up"), pid=0) is None


# ── the lines the audit and the doctor print ─────────────────────────

def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_boundary_audit_reports_the_verdict_with_a_fix_apply_host_runs():
    audit = _load("boundary_audit_guard", "scripts/boundary-audit.py")
    ctx = audit.Ctx(ea_dir=Path("/nonexistent"), private=Path("/nonexistent"), owner_home=Path("/home/o"),
                    owner_logs=Path("/nonexistent"), live_tree=Path("/nonexistent"), lanes_tree=None,
                    eabot_home=None, resident=None, repo=ROOT)
    seen = []

    def check(home):
        seen.append(home)
        return ("WARN", "made-up detail", mg.FIX)
    (r,) = audit.check_mediator_guard(ctx, check=check)
    assert seen == [Path("/home/o")]
    assert r["status"] == "WARN" and r["detail"] == "made-up detail"
    # apply-host runs the root script a fix names (deploy/<name>.sh)
    assert "deploy/harden-permissions.sh" in r["fix"]
    assert audit.check_mediator_guard(ctx, check=lambda home: None) == []
    assert audit.check_mediator_guard in audit.CHECKS


def test_the_doctor_shows_the_verdict_on_its_hardening_line(monkeypatch):
    doctor = _load("ea_doctor_guard", "scripts/ea-doctor.py")
    doctor.RESULTS.clear()
    doctor.check_mediator_guard(check=lambda: ("PASS", "made-up pass", ""))
    doctor.check_mediator_guard(check=lambda: ("WARN", "made-up warn", mg.FIX))
    doctor.check_mediator_guard(check=lambda: None)
    got = [(r["status"], r["name"], r["detail"]) for r in doctor.RESULTS]
    assert got == [("PASS", "hardening: mediator guard", "made-up pass"),
                   ("WARN", "hardening: mediator guard", "made-up warn")]
