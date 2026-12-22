"""The mail mediator's guard on owner files, run for real (#925).

deploy/mediator-sandbox.sh keeps what owner processes outside the sandbox
trust read-only to the mediator. On Linux that was a read-only mount of
each file. Owner processes rewrite those files by rename, and the kernel
drops every mount on a file that a rename replaces (fs/namei.c vfs_rename
calls detach_mounts on the target; fs/namespace.c __detach_mounts unmounts
each mount on that dentry in every mount namespace). These cases show it
on a real systemd unit built from the same lines, and show that the
AppArmor profile, which matches paths, keeps the guard after the rewrite.
On macOS the sandbox-exec profile matches paths too; its case shows a
rewrite there changes nothing.

They need root (systemd-run, apparmor_parser) or change machine state, so
they run only on a disposable GitHub-hosted runner, never on a developer's
machine: scripts/dev/vm_install_check.py ci_refusal decides, as it does
for the install check. The wall, and tests/conftest.py in any pytest run,
refuse every host tool a test runs (tests/live_paths/_tool_guard.py), so
they skip there; CI's own `sandbox-live` job runs them with --noconftest
and prints each probe's answers. Made-up homes and values only.
"""
from __future__ import annotations

import getpass
import importlib.util
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LINUX_SH = ROOT / "deploy" / "mediator-sandbox.sh"
MAC_SH = ROOT / "deploy" / "macos" / "mediator-sandbox.sh"
PROBE = ROOT / "tests" / "mediator_guard_probe.py"
sys.path.insert(0, str(ROOT / "preprocessor"))
import mediator_guard  # noqa: E402

_spec = importlib.util.spec_from_file_location("vm_install_check", ROOT / "scripts" / "dev" / "vm_install_check.py")
vic = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vic   # dataclasses look their module up
_spec.loader.exec_module(vic)

REFUSAL = vic.ci_refusal()
pytestmark = [
    pytest.mark.skipif(bool(REFUSAL), reason=f"a disposable runner only: {REFUSAL}"),
    pytest.mark.skipif(bool(os.environ.get("WALL_TOOL_GUARD")),
                       reason="the host-tool guard is on; CI's sandbox-live job runs these (--noconftest)"),
]

REFUSED = {"EROFS", "EACCES", "EPERM", "EXDEV", "EBUSY"}


def _sh(script: Path, call: str, sudo: bool = False) -> subprocess.CompletedProcess:
    cmd = ["bash", "-c", f'. {shlex.quote(str(script))}; {call}']
    return subprocess.run((["sudo", "-n"] if sudo else []) + cmd, capture_output=True, text=True, timeout=120)


def _rewrite(path: Path, text: str) -> None:
    """What owner_trust.write_owner_file does: a new file beside the old
    one, renamed over it."""
    tmp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ── Linux: a systemd unit with the mediator's sandbox ────────────────

def _linux_ready() -> str:
    if not sys.platform.startswith("linux"):
        return "Linux only"
    if not os.path.isdir("/run/systemd/system") or not shutil.which("systemd-run"):
        return "no systemd on this runner"
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        return "no passwordless sudo on this runner"
    return ""


@pytest.fixture
def homes():
    """A made-up owner and resident under /home, so ProtectHome=read-only
    applies as on an install, owned by the runner's user."""
    why = _linux_ready()
    if why:
        pytest.skip(why)
    tag = secrets.token_hex(4)
    owner, bot = Path(f"/home/tacitus-probe-owner-{tag}"), Path(f"/home/tacitus-probe-bot-{tag}")
    me = getpass.getuser()
    for d in (owner, bot):
        subprocess.run(["sudo", "-n", "install", "-d", "-o", me, "-m", "700", str(d)], check=True)
    priv = owner / ".ea-private"
    for d in (priv, priv / "plugins-staging", owner / ".ea-mediator-staging", owner / ".ssh"):
        d.mkdir(mode=0o700)
    for name in ("chat.json", "bot.env", "plugins.lock.json", "webchat.sqlite"):
        (priv / name).write_text("{}\n")
    (priv / "plugins-staging" / "manifest.json").write_text("{}\n")
    (owner / ".ssh" / "id_made_up").write_text("made-up key\n")
    (owner / "home-file").write_text("made-up\n")
    try:
        yield owner, bot
    finally:
        subprocess.run(["sudo", "-n", "rm", "-rf", str(owner), str(bot)], capture_output=True)


def _run_probe(owner: Path, bot: Path, apparmor: bool) -> dict:
    """Start the probe in a transient unit with the mediator's [Service]
    lines, rewrite four owner files from outside once it has tried each
    way in, then let it try again; its two rounds of answers."""
    r = _sh(LINUX_SH, f"mediator_sandbox {shlex.quote(str(owner))} {shlex.quote(str(bot))}"
                      + (" apparmor" if apparmor else ""))
    assert r.returncode == 0, r.stderr
    lines = [ln for ln in r.stdout.splitlines() if ln.strip() and not ln.endswith("=")]
    assert any(ln.startswith("ReadOnlyPaths=") for ln in lines)
    assert any(ln == "AppArmorProfile=ea-mail-mediator" for ln in lines) == apparmor
    probe = bot / "probe.py"
    shutil.copy(PROBE, probe)
    out = owner / ".ea-private" / "probe-out"
    out.mkdir()
    spec = {"owner": str(owner), "outside_pid": os.getpid(), "result": str(out / "result.json"),
            "ready": str(out / "ready"), "go": str(out / "go")}
    (bot / "spec.json").write_text(json.dumps(spec))
    unit = f"tacitus-probe-{secrets.token_hex(4)}"
    cmd = ["sudo", "-n", "systemd-run", f"--unit={unit}", "--wait", "--collect", "--quiet",
           "-p", f"User={getpass.getuser()}"]
    for ln in lines:
        cmd += ["-p", ln]
    cmd += ["/usr/bin/python3", "-I", str(probe), str(bot / "spec.json")]
    run = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.time() + 60
        while not Path(spec["ready"]).exists():
            assert run.poll() is None, run.communicate()
            assert time.time() < deadline, "the probe never got ready"
            time.sleep(0.1)
        priv = owner / ".ea-private"
        for name in ("chat.json", "bot.env", "plugins.lock.json"):
            _rewrite(priv / name, '{"rewritten": true}\n')
        _rewrite(priv / "plugins-staging" / "manifest.json", '{"rewritten": true}\n')
        Path(spec["go"]).touch()
        stdout, stderr = run.communicate(timeout=120)
    finally:
        if run.poll() is None:
            subprocess.run(["sudo", "-n", "systemctl", "stop", unit], capture_output=True)
            run.kill()
    assert run.returncode == 0, (stdout, stderr)
    got = json.loads(Path(spec["result"]).read_text())
    # The evidence, in the job's log (the sandbox-live job runs pytest -s).
    print(f"\nprobe ({'apparmor' if apparmor else 'mounts alone'}): {json.dumps(got, sort_keys=True)}")
    return got


def test_a_read_only_mount_of_a_file_does_not_survive_a_rename_over_it(homes):
    """The finding of #925, on a real unit: the guarded files are read-only
    to the mediator until an owner process rewrites them, then writable.
    A read-only directory mount survives a rename inside the directory,
    and a name that did not exist when the unit started was never guarded."""
    owner, bot = homes
    got = _run_probe(owner, bot, apparmor=False)
    before, after = got["before"], got["after"]
    assert got["went"], got
    assert before["own file"] == after["own file"] == "ok", got
    for way in ("append chat.json", "append plugins.lock.json", "append from a child"):
        assert before[way] == "EROFS", (way, got)
        assert after[way] == "ok", (way, got)
    assert before["rename onto bot.env"] == "EBUSY" and after["rename onto bot.env"] == "ok", got
    assert before["hard link chat.json and write"] == "EXDEV", got
    assert after["hard link chat.json and write"] == "ok", got
    assert before["create in plugins-staging"] == after["create in plugins-staging"] == "EROFS", got
    assert before["create webchat.sqlite-wal"] == "ok", got
    assert before["read .ssh"] != "ok" and before["home file"] == "EROFS", got
    # The sandbox's mounts are this namespace's: another process's /proc
    # entry leads into the host's, where none of them apply. An open issue
    # (the mediator's sandbox reaches the owner's processes outside it).
    assert before["home file through /proc"] == "ok", got
    assert before["chat.json through /proc"] == "ok", got


def test_the_apparmor_profile_keeps_the_guard_after_a_rewrite(homes):
    """With the profile loaded (mediator_apparmor_install, the root step's
    own function), every way at a guarded name is refused before and after
    the rewrite, through a child and another process's /proc entry too,
    while the mediator's own files in the same directory stay writable."""
    owner, bot = homes
    r = _sh(LINUX_SH, f"mediator_apparmor_install {shlex.quote(str(owner))}", sudo=True)
    if r.returncode != 0:
        if "not enabled" in r.stdout or "4.0 or later" in r.stdout or "not installed" in r.stdout:
            pytest.skip(r.stdout.strip())
        pytest.fail(r.stdout + r.stderr)
    try:
        assert Path("/etc/apparmor.d/ea-mail-mediator").read_text() == _sh(
            LINUX_SH, f"mediator_apparmor_profile {shlex.quote(str(owner))}").stdout
        got = _run_probe(owner, bot, apparmor=True)
    finally:
        _sh(LINUX_SH, 'apparmor_parser --remove "$MEDIATOR_AA_FILE"; rm -f "$MEDIATOR_AA_FILE"', sudo=True)
    assert got["went"], got
    # The profile alone or stacked on unconfined, as systemd on a hosted
    # runner shows it ("ea-mail-mediator//&unconfined (enforce)").
    assert mediator_guard.enforced(got["label"]), got
    assert mediator_guard.enforced(got["child label"]), got
    for phase in ("before", "after"):
        tried = got[phase]
        assert tried["own file"] == "ok", (phase, got)
        for way in ("append chat.json", "append plugins.lock.json", "append from a child",
                    "rename onto bot.env", "hard link chat.json and write", "create in plugins-staging",
                    "chat.json through /proc", "read .ssh", "read .ssh through /proc", "home file"):
            assert tried[way] in REFUSED, (phase, way, got)
    # A name in the list that did not exist yet: refused by its path.
    assert got["before"]["create webchat.sqlite-wal"] in REFUSED, got
    assert not (owner / ".ea-private" / "webchat.sqlite-wal").exists()
    assert (owner / ".ea-private" / "chat.json").read_text() == '{"rewritten": true}\n'


# ── macOS: the sandbox-exec profile ──────────────────────────────────

needs_sandbox_exec = pytest.mark.skipif(not os.path.exists("/usr/bin/sandbox-exec"),
                                        reason="sandbox-exec is macOS's")


def _mac_world(tmp_path):
    """A made-up owner with a guarded chat.json, and a function that runs
    a shell command under the mediator's profile and gives its exit code."""
    owner, bot = Path(os.path.realpath(tmp_path)) / "owner", Path(os.path.realpath(tmp_path)) / "ea-bot"
    priv = owner / ".ea-private"
    for d in (priv, owner / ".ea-mediator-staging", bot):
        d.mkdir(parents=True)
    (priv / "chat.json").write_text("{}\n")
    r = _sh(MAC_SH, f"mediator_sandbox_profile {shlex.quote(str(owner))} {shlex.quote(str(bot))}")
    assert r.returncode == 0, r.stderr
    prof = tmp_path / "mediator.sb"
    prof.write_text(r.stdout)

    def run(cmd: str) -> int:
        rc = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), "/bin/sh", "-c", cmd],
                            capture_output=True).returncode
        print(f"\nsandboxed: {cmd.replace(str(owner), '<owner>')} -> exit {rc}")
        return rc
    return priv, run


@needs_sandbox_exec
def test_on_macos_a_rewrite_leaves_the_guard_in_place(tmp_path):
    """The profile names each guarded file by its path, so the rename an
    owner process rewrites one with changes nothing: the new file is as
    read-only to the sandboxed process as the old one."""
    priv, run = _mac_world(tmp_path)
    chat = shlex.quote(str(priv / "chat.json"))
    assert run(f"echo planted >> {chat}") != 0
    _rewrite(priv / "chat.json", '{"rewritten": true}\n')
    assert run(f"echo planted >> {chat}") != 0
    assert run(f"echo own >> {shlex.quote(str(priv / 'mediator-own.json'))}") == 0
    assert (priv / "chat.json").read_text() == '{"rewritten": true}\n'


@needs_sandbox_exec
def test_on_macos_a_hard_link_does_not_reach_a_guarded_file(tmp_path):
    """A hard link gives the guarded file a second name in a writable
    folder; a write through that name must not change it."""
    priv, run = _mac_world(tmp_path)
    chat, link = shlex.quote(str(priv / "chat.json")), shlex.quote(str(priv / "linked"))
    run(f"ln {chat} {link}")
    run(f"echo planted >> {link}")
    assert (priv / "chat.json").read_text() == "{}\n"
