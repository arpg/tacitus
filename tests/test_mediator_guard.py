"""preprocessor/mediator_guard.py: is the mail mediator's guard on owner
files in effect on the running unit (#925), at which level (#942), and
are the two ways past its mounts closed (#941)?

The reading itself needs a running unit (tests/test_mediator_guard_live.py
runs one on a disposable runner). These cases pin the parts that decide a
verdict on a made-up /proc: the label, access through the mediator's root
(mode bits stand in for its read-only mounts), the two controls, the
unit's list, the profile on disk against the code's, what the host can
run, and the lines the boundary audit, the doctor and the status light
show. Made-up homes and values only.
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
# A host that can run the profile, with a systemd before PrivatePIDs=; one
# with it; and one with no AppArmor at all.
CAN = {"systemd": 255, "no_apparmor": ""}
NEW = {"systemd": 259, "no_apparmor": ""}
CANNOT = {"systemd": 257, "no_apparmor": "AppArmor is not enabled on this host"}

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
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CAN)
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
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only="", facts=CAN)
    status, detail, _ = mg.verdict(r)
    assert status == "WARN" and r["unlisted"] == r["writable"] and len(r["writable"]) == 4
    assert "does not make read-only" in detail and "mount is gone" not in detail


@root_only
def test_every_mount_in_place_is_still_a_warning_without_the_profile(tmp_path):
    home, proc = _world(tmp_path)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CAN)
    assert r["writable"] == []
    status, detail, fix = mg.verdict(r)
    assert status == "WARN" and "by mount alone" in detail and "next rewrite" in detail
    assert "is not in use" in detail and fix == mg.FIX


@root_only
def test_under_the_profile_it_passes_and_names_the_mounts_it_covers(tmp_path):
    home, proc = _world(tmp_path, guarded=("plugins-staging",), label="ea-mail-mediator//&unconfined (enforce)")
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CAN)
    status, detail, fix = mg.verdict(r, matches=True)
    assert status == "PASS" and fix == ""
    assert "enforce mode" in detail and "3 of their read-only mounts went" in detail
    assert "a look into another process and a connect to the sockets it lists by path" in detail
    assert "AppArmor 3" not in detail
    assert "(its form for AppArmor 3)" in mg.verdict(r, matches=True, abi="3.0")[1]
    assert mg.level(r) == "path"
    status, detail, fix = mg.verdict(r, matches=False)
    assert status == "WARN" and "differs" in detail and fix
    # The label names a profile, not what it holds: with no file to compare
    # (or a text that could not be made) the claims are not made.
    status, detail, fix = mg.verdict(r, matches=None)
    assert status == "WARN" and "could not be compared" in detail and fix == mg.FIX
    assert "is refused by its path" not in detail
    # complain mode is not the guard
    home2, proc2 = _world(tmp_path / "c", label="ea-mail-mediator (complain)")
    assert mg.verdict(mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only="", facts=CAN))[0] == "WARN"


@root_only
def test_the_controls_catch_a_blind_reading_and_a_unit_with_no_sandbox(tmp_path):
    home, proc = _world(tmp_path, sandboxed=False)
    status, detail, _ = mg.verdict(mg.inspect(home, PID, proc=proc, names=NAMES, read_only="", facts=CAN))
    assert status == "WARN" and "no sandbox" in detail
    # No entry for the pid (another user's process, or gone): nothing reads
    # as writable, and that is not a pass.
    r = mg.inspect(home, PID + 1, proc=proc, names=NAMES, read_only="", facts=CAN)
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
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), hidden=[".netrc", ".claude.json"], facts=CAN)
    assert r["readable"] == [".claude.json"]
    status, detail, _ = mg.verdict(r)
    assert status == "WARN" and "Credential stores it can read: .claude.json." in detail
    r["label"] = "ea-mail-mediator (enforce)"
    assert mg.verdict(r, matches=True)[0] == "PASS"   # the profile hides them by path
    assert ".claude.json" in mg.hidden_names() and ".ssh" in mg.hidden_names()


@root_only
def test_the_web_chats_socket_is_read_from_the_mount_table(tmp_path):
    """webchat-serve.sock is the name root's tailscale serve connects to.
    access() says nothing of a socket on a read-only mount, so the reading
    is whether the mediator's mount table has a mount on the name: none
    after the bot made the socket again, or when the mediator started
    first."""
    import socket
    home, proc = _world(tmp_path)
    assert "webchat-serve.sock" in mg.guarded_names()
    names = NAMES + ["webchat-serve.sock"]
    path = home / ".ea-private" / "webchat-serve.sock"
    s = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    os.chdir(path.parent)       # a socket's path has room for 107 bytes
    try:
        s.bind(path.name)
    finally:
        os.chdir(here)
    try:
        table = proc / str(PID) / "mountinfo"
        line = "{n} 500 8:2 {src} {at} ro,relatime shared:1 - ext4 /dev/made-up rw\n"
        table.write_text(line.format(n=601, src="/x", at=home / ".ea-private" / "chat.json")
                         + line.format(n=602, src="/y", at=path))
        r = mg.inspect(home, PID, proc=proc, names=names, read_only=_listed(home, names), facts=CAN)
        assert r["present"] == 5 and r["writable"] == [], r
        # the bot made the socket again: the mount went with the old one
        table.write_text(line.format(n=601, src="/x", at=home / ".ea-private" / "chat.json"))
        r = mg.inspect(home, PID, proc=proc, names=names, read_only=_listed(home, names), facts=CAN)
        assert r["writable"] == ["webchat-serve.sock"] and r["unlisted"] == [], r
        status, detail, fix = mg.verdict(r)
        assert status == "WARN" and "1 whose read-only mount is gone" in detail and "webchat-serve.sock" in detail
        # a unit written before the name was listed
        r = mg.inspect(home, PID, proc=proc, names=names, read_only=_listed(home), facts=CAN)
        assert r["unlisted"] == ["webchat-serve.sock"]
        # no table to read: not taken as guarded
        table.unlink()
        r = mg.inspect(home, PID, proc=proc, names=names, read_only=_listed(home, names), facts=CAN)
        assert r["writable"] == ["webchat-serve.sock"]
        # under the profile the name is held by its path
        r["label"] = "ea-mail-mediator (enforce)"
        status, detail, _ = mg.verdict(r, matches=True)
        assert status == "PASS" and "the profile covers them" in detail
    finally:
        s.close()
    assert mg.mount_points(PID + 1, proc) is None
    (proc / str(PID) / "mountinfo").write_text("7 1 0:1 / /home/a\\040b rw - tmpfs none rw\n")
    assert mg.mount_points(PID, proc) == {"/home/a b"}


@root_only
def test_a_daemon_socket_a_group_opens_is_named_without_the_profile(tmp_path):
    """A container or virtual machine daemon acts as root for whoever
    connects, and a group of the owner's may open its socket. The unit
    hides the listed ones; a socket that answers through the mediator's
    mounts (a unit from before the line, or a daemon that made its socket
    again) is named, and the root step is the fix. Made-up names."""
    import socket
    home, proc = _world(tmp_path)
    assert "/run/docker.sock" in mg.daemon_paths() and "/run/libvirt" in mg.daemon_paths()
    root = proc / str(PID) / "root"
    (root / "run" / "made-up-d").mkdir(parents=True)
    socks = []
    here = os.getcwd()
    try:
        for rel in ("made-up.sock", "made-up-d/ctl"):
            s = socket.socket(socket.AF_UNIX)
            socks.append(s)
            os.chdir(root / "run" / Path(rel).parent)
            s.bind(Path(rel).name)
        os.chdir(here)
        (root / "run" / "made-up-d" / "a-file").write_text("not a socket\n")
        listed = ["/run/made-up.sock", "/run/made-up-d", "/run/not-there"]
        assert mg.daemons_open(PID, proc, listed) == ["/run/made-up.sock", "/run/made-up-d/ctl"]
        r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CANNOT, daemons=listed)
        status, detail, fix = mg.verdict(r)
        assert status == "WARN" and fix == mg.FIX
        assert "acts as root for whoever connects" in detail and "/run/made-up.sock, /run/made-up-d/ctl" in detail
        # hidden as the unit hides them: a node and a folder no one may open
        os.chmod(root / "run" / "made-up.sock", 0o000)
        os.chmod(root / "run" / "made-up-d", 0o000)
        try:
            assert mg.daemons_open(PID, proc, listed) == []
            r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CANNOT, daemons=listed)
            assert r["daemons_open"] == [] and "acts as root" not in mg.verdict(r)[1]
        finally:
            os.chmod(root / "run" / "made-up-d", 0o755)
    finally:
        os.chdir(here)
        for s in socks:
            s.close()


def _pid_ns(proc: Path, own: bool) -> None:
    """Give the made-up /proc a pid namespace link for the mediator and one
    for this process, alike or not."""
    for who, target in ((str(PID), "pid:[4026532000]" if own else "pid:[4026531836]"), ("self", "pid:[4026531836]")):
        (proc / who / "ns").mkdir(parents=True, exist_ok=True)
        os.symlink(target, proc / who / "ns" / "pid")


@root_only
def test_a_host_that_cannot_run_the_profile_gets_the_weaker_level_named_with_its_reason(tmp_path):
    """#942: with no AppArmor the mounts are the level the host has. The
    verdict stays a warning, says why, and names no fix that changes
    nothing; a lapsed mount still gets the restart that puts it back."""
    home, proc = _world(tmp_path)
    _pid_ns(proc, own=True)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CANNOT)
    assert r["own_pids"] is True and r["session_open"] is False and mg.level(r) == "mounts"
    status, detail, fix = mg.verdict(r)
    assert status == "WARN" and fix == ""
    assert "by mount alone" in detail and "next rewrite" in detail
    assert "This host cannot run the AppArmor profile that holds them by path (AppArmor is not enabled on this host)" in detail
    assert "the mounts are the level it has" in detail and "is not in use" not in detail
    assert "a process list of its own" in detail
    # a file whose mount went: the restart is the fix that helps
    home2, proc2 = _world(tmp_path / "b", guarded=("chat.json", "plugins.lock.json", "plugins-staging"))
    _pid_ns(proc2, own=True)
    r2 = mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only=_listed(home2), facts=CANNOT)
    status, detail, fix = mg.verdict(r2)
    assert status == "WARN" and "1 of 4 owner files are writable" in detail
    assert fix == "sudo systemctl restart ea-mail-mediator"
    # a unit written before the list: the root step is the fix
    r3 = mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only="", facts=CANNOT)
    assert mg.verdict(r3)[2] == mg.FIX


WHY = "under this host's AppArmor (made-up parser 4, kernel 6.0-made-up) a process in the profile " \
      "is refused a unix socket of its own, in the form for 4.0 3.0"


@root_only
def test_a_host_whose_step_declined_the_profile_gets_the_reason_and_no_fix_that_changes_nothing(tmp_path):
    """AppArmor runs, and the root step declined the profile under the
    kernel that runs now: the verdict gives the step's reason and names
    the step only as one to run again after an update."""
    home, proc = _world(tmp_path)
    _pid_ns(proc, own=True)
    left = dict(NEW, declined=WHY, declined_now=True)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=left)
    status, detail, fix = mg.verdict(r)
    assert status == "WARN" and fix == ""
    assert f"the root step declined it ({WHY})" in detail and "is not in use" not in detail
    assert f"run the root step again after an AppArmor or kernel update ({mg.FIX})" in detail
    # no reason recorded: as before
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=NEW)
    status, detail, fix = mg.verdict(r)
    assert "is not in use." in detail and "declined" not in detail and fix == mg.FIX
    # a reason from under another kernel: the step has something new to ask
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home),
                   facts=dict(left, declined_now=False))
    status, detail, fix = mg.verdict(r)
    assert "declined it under another kernel or AppArmor, or before an update changed what it asks" in detail
    assert WHY in detail and fix == mg.FIX
    # what the unit can still get is a fix all the same
    _pid_ns_other = tmp_path / "c"
    home3, proc3 = _world(_pid_ns_other)
    _pid_ns(proc3, own=False)
    r = mg.inspect(home3, PID, proc=proc3, names=NAMES, read_only=_listed(home3), facts=left)
    assert mg.verdict(r)[2] == mg.FIX
    # a lapsed mount: the restart puts it back
    home2, proc2 = _world(tmp_path / "b", guarded=("chat.json", "plugins.lock.json", "plugins-staging"))
    _pid_ns(proc2, own=True)
    r = mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only=_listed(home2), facts=left)
    assert mg.verdict(r)[2] == "sudo systemctl restart ea-mail-mediator"


ASKED = "0a" * 32


def test_the_steps_reason_counts_only_from_a_file_no_one_but_its_holder_writes(tmp_path, monkeypatch):
    """The mediator runs as the owner. A reason it could write would take
    the fix out of the verdict, so the file counts only as a regular file
    that root holds and no one else can write."""
    me = os.geteuid()
    monkeypatch.setattr(mg, "asked_now", lambda home=None: ASKED)
    f = tmp_path / "declined"
    f.write_text(f"{WHY}\nkernel=6.0-made-up\nasked={ASKED}\n")
    os.chmod(f, 0o644)
    assert mg.declined(f, holder=me, kernel="6.0-made-up") == (WHY, True)
    assert mg.declined(f, holder=me, kernel="6.1-made-up") == (WHY, False)
    # another account's file (here: this account's, where root's is asked for)
    if me != 0:
        assert mg.declined(f, kernel="6.0-made-up") == ("", False)
    assert mg.declined(f, holder=me + 4242, kernel="6.0-made-up") == ("", False)
    # writable by a group or by all
    for mode in (0o664, 0o646):
        os.chmod(f, mode)
        assert mg.declined(f, holder=me, kernel="6.0-made-up") == ("", False)
    os.chmod(f, 0o644)
    # a link to such a file, a folder, no file, too long, no first line
    link = tmp_path / "link"
    link.symlink_to(f)
    assert mg.declined(link, holder=me) == ("", False)
    assert mg.declined(tmp_path, holder=me) == ("", False)
    assert mg.declined(tmp_path / "none", holder=me) == ("", False)
    f.write_text("x" * (mg.MAX_DECLINED + 1))
    assert mg.declined(f, holder=me) == ("", False)
    f.write_text("\nkernel=6.0-made-up\n")
    assert mg.declined(f, holder=me) == ("", False)
    # what does not print is dropped, and no kernel line counts as this kernel
    f.write_text(f"made-up \x1b[31mreason\x07\nasked={ASKED}\n")
    assert mg.declined(f, holder=me, kernel="any") == ("made-up [31mreason", True)


def test_the_steps_reason_is_for_the_kernel_and_the_parser_it_asked(tmp_path, monkeypatch):
    """After an AppArmor update under the same kernel the step can get
    another answer, so it is the fix again. A host whose parser gives no
    version now, and a file with no parser line, count as the same."""
    me = os.geteuid()
    monkeypatch.setattr(mg, "asked_now", lambda home=None: ASKED)
    f = tmp_path / "declined"
    f.write_text(f"{WHY}\nkernel=6.0-made-up\nparser=made-up parser 4.0\nasked={ASKED}\n")
    os.chmod(f, 0o644)
    same = dict(holder=me, kernel="6.0-made-up")
    assert mg.declined(f, parser="made-up parser 4.0", **same) == (WHY, True)
    assert mg.declined(f, parser="made-up parser 4.1", **same) == (WHY, False)
    assert mg.declined(f, parser="", **same) == (WHY, True)
    assert mg.declined(f, holder=me, kernel="6.1-made-up", parser="made-up parser 4.0") == (WHY, False)
    # the version comes from this host's parser when none is given
    monkeypatch.setattr(mg, "parser_version", lambda: "made-up parser 5")
    assert mg.declined(f, **same) == (WHY, False)
    monkeypatch.setattr(mg, "parser_version", lambda: "made-up parser 4.0")
    assert mg.declined(f, **same) == (WHY, True)
    f.write_text(f"{WHY}\nkernel=6.0-made-up\nasked={ASKED}\n")
    monkeypatch.setattr(mg, "parser_version", lambda: 1 / 0)      # no parser line: not asked
    assert mg.declined(f, **same) == (WHY, True)


@root_only
def test_a_reason_from_a_step_that_asked_something_else_leaves_the_step_as_the_fix(tmp_path, monkeypatch):
    """The reason is tied to what the step asked: its forms and its profile
    text. After an update of the code that changes either, the kernel and
    the parser are the same and the step could still get another answer,
    so a reason kept by the older step does not take the fix away."""
    me = os.geteuid()
    same = dict(holder=me, kernel="6.0-made-up", parser="made-up parser 4.0")
    f = tmp_path / "declined"

    def kept(asked_line: str) -> None:
        f.write_text(f"{WHY}\nkernel=6.0-made-up\nparser=made-up parser 4.0\n{asked_line}")
        os.chmod(f, 0o644)
    kept(f"asked={ASKED}\n")
    assert mg.declined(f, asked=ASKED, **same) == (WHY, True)
    assert mg.declined(f, asked="0b" * 32, **same) == (WHY, False)
    # the code's value cannot be made: not the same
    assert mg.declined(f, asked="", **same) == (WHY, False)
    # a reason with no such line, or an empty one, is tied to nothing
    kept("")
    assert mg.declined(f, asked=ASKED, **same) == (WHY, False)
    assert mg.declined(f, asked="", **same) == (WHY, False)
    kept("asked=\n")
    assert mg.declined(f, asked="", **same) == (WHY, False)
    # the verdict: the step is the fix again
    kept(f"asked={ASKED}\n")
    home, proc = _world(tmp_path / "w")
    _pid_ns(proc, own=True)
    for asked, fix in ((ASKED, ""), ("0b" * 32, mg.FIX)):
        why, now = mg.declined(f, asked=asked, **same)
        r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home),
                       facts=dict(NEW, declined=why, declined_now=now))
        assert mg.verdict(r)[2] == fix, asked

    # The value comes from the code that runs: the same for the same home,
    # another one for another home, another list of forms or another
    # profile text, and the value the step itself writes.
    here = mg.asked_now(Path("/home/owner-made-up"))
    assert len(here) == 64 and here == mg.asked_now(Path("/home/owner-made-up"))
    assert mg.asked_now(Path("/home/other-made-up")) not in ("", here)
    r = subprocess.run(["bash", "-c", f'. "{mg.SANDBOX_SH}"; _aa_asked_lines "$0"', "/home/owner-made-up"],
                       capture_output=True, text=True)
    assert f"asked={here}\n" in r.stdout
    text = mg.SANDBOX_SH.read_text()
    changed = tmp_path / "mediator-sandbox.sh"
    for old, new in (('MEDIATOR_AA_ABIS="4.0 3.0"', 'MEDIATOR_AA_ABIS="5.0 4.0 3.0"'),
                     ("  deny userns,", "  deny userns,\n  deny made_up_rule,")):
        assert text.count(old) == 1
        changed.write_text(text.replace(old, new))
        monkeypatch.setattr(mg, "SANDBOX_SH", changed)
        other = mg.asked_now(Path("/home/owner-made-up"))
        assert len(other) == 64 and other != here, old
        kept(f"asked={here}\n")
        assert mg.declined(f, home=Path("/home/owner-made-up"), **same) == (WHY, False)
        monkeypatch.undo()
    assert mg.declined(f, home=Path("/home/owner-made-up"), **same) == (WHY, True)
    # a script that does not load gives no value
    changed.write_text("exit 3\n")
    monkeypatch.setattr(mg, "SANDBOX_SH", changed)
    assert mg.asked_now(Path("/home/owner-made-up")) == ""


def test_the_parser_version_is_its_first_line_or_nothing(tmp_path, monkeypatch):
    exe = tmp_path / "apparmor_parser"
    exe.write_text("#!/bin/sh\necho 'made-up parser version 4.0'\necho 'more'\n")
    exe.chmod(0o755)
    monkeypatch.setattr(mg.shutil, "which", lambda name: str(exe) if name == "apparmor_parser" else None)
    assert mg.parser_version() == "made-up parser version 4.0"
    exe.write_text("#!/bin/sh\nexit 1\n")
    assert mg.parser_version() == ""
    exe.unlink()
    assert mg.parser_version() == ""     # a parser that is gone never raises


def test_the_reason_is_read_only_where_apparmor_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(mg, "systemd_version", lambda: 259)
    monkeypatch.setattr(mg, "declined", lambda home=None: (WHY, True))
    monkeypatch.setattr(mg, "no_apparmor", lambda: "AppArmor is not enabled on this host")
    assert mg.host() == {"systemd": 259, "no_apparmor": "AppArmor is not enabled on this host",
                         "declined": "", "declined_now": False}
    monkeypatch.setattr(mg, "no_apparmor", lambda: "")
    assert mg.host() == {"systemd": 259, "no_apparmor": "", "declined": WHY, "declined_now": True}
    # the path is the one the root step writes
    assert f"MEDIATOR_AA_DECLINED={mg.DECLINED_FILE}\n" in mg.SANDBOX_SH.read_text()


@root_only
def test_without_the_profile_the_ways_past_the_mounts_are_named(tmp_path):
    """#941: what another process's /proc entry and the session's sockets
    are for a mediator with no profile, and whether the root step would
    close one."""
    home, proc = _world(tmp_path)
    _pid_ns(proc, own=False)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CAN)
    assert r["own_pids"] is False
    _, detail, fix = mg.verdict(r)
    assert "reachable to it through /proc: systemd 255 has no PrivatePIDs=, which came with 257" in detail
    assert fix == mg.FIX
    # the same on a host with no AppArmor and an old systemd: nothing to run
    old = dict(CANNOT, systemd=252)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=old)
    _, detail, fix = mg.verdict(r)
    assert "systemd 252 has no PrivatePIDs=" in detail and fix == ""
    # a systemd that has it, and a unit written before the line: the step closes it
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CANNOT)
    _, detail, fix = mg.verdict(r)
    assert "the unit does not set PrivatePIDs=" in detail and fix == mg.FIX
    # /run/user open through the mediator's mounts: a unit from before the line
    seen = proc / str(PID) / "root"
    os.chmod(seen / str(home).lstrip("/"), 0o755)
    (seen / "run" / "user").mkdir(parents=True)
    os.chmod(seen / str(home).lstrip("/"), 0o555)
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=dict(CANNOT, systemd=252))
    assert r["session_open"] is True
    _, detail, fix = mg.verdict(r)
    assert "Your session's sockets in /run/user answer it" in detail and fix == mg.FIX
    # hidden as the unit hides it (no way in): not open
    os.chmod(seen / "run" / "user", 0o000)
    try:
        r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=CAN)
        assert r["session_open"] is False
    finally:
        os.chmod(seen / "run" / "user", 0o755)
    # no link to read (another user's process): said of neither
    home4, proc4 = _world(tmp_path / "d")
    r = mg.inspect(home4, PID, proc=proc4, names=NAMES, read_only=_listed(home4), facts=NEW)
    assert r["own_pids"] is None and "/proc" not in mg.verdict(r)[1]


def test_what_the_host_can_run_is_read_from_the_host(tmp_path):
    assert mg.systemd_version("systemd 259 (259.9-0made-up)\n+PAM +AUDIT\n") == 259
    assert mg.systemd_version("systemd 249 (249.11)") == 249
    assert mg.systemd_version("not systemd") == 0 and mg.systemd_version("") == 0
    flag = tmp_path / "enabled"
    assert mg.no_apparmor(flag, which=lambda n: "/x/" + n) == "AppArmor is not enabled on this host"
    flag.write_text("N\n")
    assert mg.no_apparmor(flag, which=lambda n: "/x/" + n) == "AppArmor is not enabled on this host"
    flag.write_text("Y\n")
    assert mg.no_apparmor(flag, which=lambda n: "/x/" + n) == ""
    # the number the shell reads and the one this reads are the same rule
    assert mg.PRIVATE_PIDS_SINCE == 257 and "PRIVATE_PIDS_SINCE=257\n" in mg.SANDBOX_SH.read_text()


def test_the_mediator_handles_sigterm_itself(tmp_path):
    """A stop of the unit takes moments: the mediator leaves at SIGTERM at
    once, with exit 0. With a process list of its own (PrivatePIDs=) the
    signal comes from its small first process, which stays as process 1
    there (tests/test_first_process.py). The loop, started for real
    against made-up folders with no resident account, ends at SIGTERM with
    exit 0 (a handler ran; a process with none dies of the signal)."""
    import signal
    import time
    queue = tmp_path / "ea" / "state" / "mail-queue"
    queue.mkdir(parents=True)
    (tmp_path / "private").mkdir(mode=0o700)
    prog = ("import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'preprocessor')!r})\n"
            "import resident_io, mail_mediation, owner_trust\n"
            "for m in (resident_io, mail_mediation, owner_trust):\n"
            "    m.RESIDENT_USER = 'no-such-account-made-up'\n"
            "import mail_mediator\n"
            "mail_mediator.main()\n")
    env = dict(os.environ, EA_DIR=str(tmp_path / "ea"), EA_PRIVATE_DIR=str(tmp_path / "private"))
    p = subprocess.Popen([sys.executable, "-c", prog], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        log = tmp_path / "private" / "logs" / "mail-mediator.log"
        deadline = time.time() + 30
        while not (log.exists() and "STARTED" in log.read_text()):
            assert p.poll() is None, p.communicate()
            assert time.time() < deadline
            time.sleep(0.05)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=15) == 0
    finally:
        if p.poll() is None:
            p.kill()
    text = (ROOT / "preprocessor" / "mail_mediator.py").read_text()
    assert "signal.signal(signal.SIGTERM" in text
    main = text[text.index("\ndef main():"):]
    loop = main.index("    while True:\n        try:\n")
    assert main.index("    _stop_on_sigterm()\n") < loop < main.index("for req in sorted(glob.glob(str(M.QUEUE")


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
    # The form for AppArmor 3 is compared with that form, not the newer one.
    older = subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_profile "$1" 3.0', str(mg.SANDBOX_SH), str(home)],
                           capture_output=True, text=True, check=True).stdout
    assert older != text
    f.write_text(older)
    assert mg.profile_matches(home, f) is True and mg.profile_abi(f) == "3.0"
    f.write_text(older.replace("deny ptrace (read, trace),", ""))
    assert mg.profile_matches(home, f) is False
    f.write_text("profile ea-mail-mediator {}\n")
    assert mg.profile_matches(home, f) is False and mg.profile_abi(f) == ""
    assert mg.profile_abi(tmp_path / "none") == ""


def test_a_profile_with_the_rule_on_abstract_addresses_is_read_as_such(tmp_path):
    """The root step writes the rule only where this host's kernel holds
    it, and a line that says why not elsewhere, so the form on disk says
    which this host got. It is compared with the same form of what the
    code writes. A profile that says nothing of it is from before the
    rule."""
    home = Path("/home/owner-made-up")
    rule = mg.abstract_line()
    assert rule == 'audit deny unix (connect, send) peer=(addr="@**"),'
    assert mg.abstract_line("abstract", "no such line\n") == ""
    assert mg.abstract_line("unheld").startswith("# No rule on sockets with an abstract address: the root step asked")
    assert mg.abstract_line("unanswered").startswith(
        "# No rule on sockets with an abstract address: the root step asked this kernel and got no answer")
    assert mg.abstract_line("unusable").startswith(
        "# No rule on sockets with an abstract address: the root step asked, and the AppArmor of this host")
    assert mg.abstract_line("unasked").startswith("# No rule on sockets with an abstract address: the root step had no")

    def text(abi: str, abstract: str) -> str:
        return subprocess.run(["bash", "-c", '. "$0"; mediator_apparmor_profile "$1" "$2" "" "$3"', str(mg.SANDBOX_SH),
                               str(home), abi, abstract], capture_output=True, text=True, check=True).stdout
    f = tmp_path / "ea-mail-mediator"
    assert mg.profile_abstract(f) == ""
    for abi in ("4.0", "3.0"):
        for state in ("", "abstract", "unheld", "unusable", "unanswered", "unasked"):
            f.write_text(text(abi, state))
            assert mg.profile_abstract(f) == state and mg.profile_matches(home, f) is True, (abi, state)
            assert mg.profile_abi(f) == abi
        for state in ("unheld", "unusable", "unanswered", "unasked"):
            assert rule not in text(abi, state), state
        # a rule on other addresses only is not that rule
        f.write_text(text(abi, "abstract").replace('addr="@**"', 'addr="@/tmp/.X11-unix/**"'))
        assert mg.profile_abstract(f) == "" and mg.profile_matches(home, f) is False
        # in a comment it is not a rule
        f.write_text(text(abi, "").replace("  deny dbus bus=session,", f"  deny dbus bus=session,\n  # {rule}"))
        assert mg.profile_abstract(f) == ""


@root_only
def test_the_verdict_names_what_each_level_leaves_open(tmp_path):
    """Neither level closes everything. Under the profile: /tmp is shared
    with the resident, and names no list has stay reachable; a socket with
    an abstract address too, unless the profile on disk carries the rule.
    Without the profile: every abstract address and a socket made in /tmp
    later as well. With no sandbox nothing is listed: all of it is open."""
    home, proc = _world(tmp_path, label="ea-mail-mediator (enforce)")
    r = mg.inspect(home, PID, proc=proc, names=NAMES, read_only=_listed(home), facts=NEW)
    for state, why in (("unheld", "the root step asked, and under this host's kernel"),
                       ("unusable", "does not take the profile's rule on those, or with it refuses a socket"),
                       ("unanswered", "asked this host's kernel and got no answer"),
                       ("unasked", "no aa-exec to ask this host's kernel with"),
                       ("", "the profile is from before its rule on those")):
        left = mg.still_open(r, state)
        assert len(left) == 2 and left[0].startswith("a socket with an abstract address") and why in left[0], left
        assert left[1] == mg.UNLISTED
    assert mg.still_open(dict(r, own_pids=True), "abstract") == [mg.UNLISTED]
    assert "/tmp is shared with the assistant's account" in mg.UNLISTED
    # The step asked and the kernel holds no such rule: the level this
    # host has, said and passed, with no fix that changes nothing.
    for state in ("unheld", "unusable", "unasked"):
        status, detail, fix = mg.verdict(r, matches=True, abstract=state)
        assert status == "PASS" and fix == "", (state, detail)
        assert "Not closed at this level: a socket with an abstract address" in detail and mg.UNLISTED in detail
        assert "to every socket with an abstract address" not in detail
    assert "install it (the apparmor-utils package)" in mg.verdict(r, matches=True, abstract="unasked")[1]
    status, detail, fix = mg.verdict(r, matches=True, abstract="abstract")
    assert status == "PASS" and "and a connect or a datagram to every socket with an abstract address." in detail
    # What the reading rests on closes every passing verdict.
    assert detail.endswith(f"Not closed at this level: {mg.UNLISTED}. {mg.FILE_NOT_KERNEL}")
    assert "not as the kernel holds it" in mg.FILE_NOT_KERNEL
    assert "a socket with an abstract address, such as" not in detail
    # A step that asked and got no answer (its listener never started, the
    # try ended some other way) knows nothing of this kernel: a warning,
    # and the step is the fix, so it is asked again.
    status, detail, fix = mg.verdict(r, matches=True, abstract="unanswered")
    assert status == "WARN" and fix == mg.FIX, detail
    assert "says the root step got no answer when it asked this host's kernel" in detail
    assert "a write at any guarded name is refused by its path" in detail
    # What a unit with lines left out leaves, under the profile: named.
    shared = dict(r, own_pids=False, session_open=True)
    assert mg.still_open(shared, "abstract") == [mg.SIGNALS, mg.FOLDERS_SHOWN, mg.UNLISTED]
    status, detail, fix = mg.verdict(shared, matches=True, abstract="abstract")
    assert status == "PASS" and "a signal to another process of yours" in detail, detail
    assert "the unit does not hide your session's folder or a daemon's socket" in detail
    assert mg.still_open(dict(r, own_pids=True, daemons_open=["/run/incus/unix.socket"]), "abstract") == [
        mg.FOLDERS_SHOWN, mg.UNLISTED]
    # A profile from before the rule: the root step has not asked this
    # kernel yet, so it is a warning and the step is the fix.
    status, detail, fix = mg.verdict(r, matches=True, abstract="")
    assert status == "WARN" and fix == mg.FIX, detail
    assert "is from before the profile's rule on sockets with an abstract address" in detail
    assert "a write at any guarded name is refused by its path" in detail
    # a profile that does not match makes no claim, so lists nothing
    assert "Not closed" not in mg.verdict(r, matches=False, abstract="abstract")[1]
    home2, proc2 = _world(tmp_path / "m")
    r2 = mg.inspect(home2, PID, proc=proc2, names=NAMES, read_only=_listed(home2), facts=CANNOT)
    assert mg.still_open(dict(r2, own_pids=True), "abstract") == [
        "every socket with an abstract address", "a socket of yours made in /tmp after it started", mg.UNLISTED]
    assert mg.still_open(dict(r2, own_pids=False), "abstract") == [
        "every socket with an abstract address", "a socket of yours made in /tmp after it started", mg.SIGNALS,
        mg.UNLISTED]
    detail = mg.verdict(r2)[1]
    assert "by mount alone" in detail and "Not closed at this level: every socket with an abstract address;" in detail
    home3, proc3 = _world(tmp_path / "n", sandboxed=False)
    r3 = mg.inspect(home3, PID, proc=proc3, names=NAMES, read_only="", facts=CAN)
    assert mg.still_open(r3) == [] and "Not closed" not in mg.verdict(r3)[1]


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


def test_the_status_light_shows_the_audits_warning(tmp_path, monkeypatch):
    """The weaker level reaches the owner where he looks (#942): the
    audit's row for the guard is a line in its state, and the light's
    boundary source turns a row that does not pass into a condition."""
    import json
    import status_light
    audit = _load("boundary_audit_guard_light", "scripts/boundary-audit.py")
    ctx = audit.Ctx(ea_dir=Path("/nonexistent"), private=Path("/nonexistent"), owner_home=Path("/home/o"),
                    owner_logs=Path("/nonexistent"), live_tree=Path("/nonexistent"), lanes_tree=None,
                    eabot_home=None, resident=None, repo=ROOT)
    weaker = ("WARN", "the owner files are read-only to the mediator by mount alone (made-up detail)", "")
    rows = audit.check_mediator_guard(ctx, check=lambda home: weaker)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    state = private / "boundary-state.json"
    state.write_text(json.dumps({"fingerprint": audit.fingerprint(rows), "checked": "2030-01-01T00:00:00+00:00"}))
    os.chmod(state, 0o600)
    light = status_light.Ctx(now=0, private=private, logs=tmp_path, sentinel_dir=tmp_path, boundary_file=state,
                             ea=tmp_path, live=tmp_path)
    (cond,) = status_light.src_boundary(light)
    assert cond.level == "warn" and "WARN mediator guard: owner files stay read-only to the mediator" in cond.detail
    # a pass is no row, so no condition
    state.write_text(json.dumps({"fingerprint": audit.fingerprint(
        audit.check_mediator_guard(ctx, check=lambda home: ("PASS", "made-up", ""))), "checked": "2030-01-01T00:00:00+00:00"}))
    assert status_light.src_boundary(light) == []


def test_the_doctor_shows_the_verdict_on_its_hardening_line(monkeypatch):
    doctor = _load("ea_doctor_guard", "scripts/ea-doctor.py")
    doctor.RESULTS.clear()
    doctor.check_mediator_guard(check=lambda: ("PASS", "made-up pass", ""))
    doctor.check_mediator_guard(check=lambda: ("WARN", "made-up warn", mg.FIX))
    doctor.check_mediator_guard(check=lambda: None)
    got = [(r["status"], r["name"], r["detail"]) for r in doctor.RESULTS]
    assert got == [("PASS", "hardening: mediator guard", "made-up pass"),
                   ("WARN", "hardening: mediator guard", "made-up warn")]
