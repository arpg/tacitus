"""The mail mediator's sandbox, run for real (#925, #941, #942).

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

The mounts are the unit's own and the mediator runs as the owner, so two
ways led past them: another owner process's /proc entry and the owner's
session sockets (#941). The same probe tries each: under the profile every
one is refused; without it, what the unit's own lines close (its own
process list where this systemd has PrivatePIDs=, /run/user hidden) and
what they leave. And it makes the calls the mediator's real work needs
(a sudo drop to another account with bytes in and out, the PDF reader's
confinement, the queue, the network), which must all still succeed. A
last case runs mail_mediator.py itself in the unit: it answers a request
through its queue, the boundary audit's reading of it gives the level,
and it stops at once.

The job runs this file on three Ubuntu releases, which between them have
AppArmor 3, 4 and 5 and a systemd before and after PrivatePIDs=. The
profile is loaded by the root step's own function, which takes the first
form under which a process can still make a unix socket: on one of the
three (AppArmor 4.0 under a much newer kernel) that is not the newer form.
The same function asks whether this kernel holds the profile's rule on
sockets with an abstract address and writes the rule only where it does;
the job names the answer each runner's kernel gives (MEDIATOR_ABSTRACT_EXPECTED),
and the cases hold the step and the probe to it: a connect and a datagram
to an abstract address, and a datagram to a socket at a path, which the
mediator's work needs.

With a process list of its own the unit's process 1 is the mediator's
small first process (#965): the last Linux case leaves a process behind
in that list and shows it is cleared. On macOS a case runs
mail_mediator.py itself under the sandbox-exec profile (#970).

They need root (systemd-run, apparmor_parser) or change machine state, so
they run only on a disposable GitHub-hosted runner, never on a developer's
machine: scripts/dev/vm_install_check.py ci_refusal decides, as it does
for the install check. The wall, and tests/conftest.py in any pytest run,
refuse every host tool a test runs (tests/live_paths/_tool_guard.py), so
they skip there; CI's own `sandbox-live` job runs them with --noconftest
and prints each probe's answers. Made-up homes and values only.
"""
from __future__ import annotations

import contextlib
import getpass
import importlib.util
import json
import os
import secrets
import shlex
import shutil
import socket
import stat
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
# A way past the mounts is closed when it is refused or leads nowhere: with
# a process list of its own the mediator has no entry for the other process.
CLOSED = REFUSED | {"ENOENT", "ESRCH"}
PY = "/usr/bin/python3"


def _sh(script: Path, call: str, sudo: bool = False, systemd: str = "") -> subprocess.CompletedProcess:
    """`systemd` stands in for the installed systemd's version, so a
    runner with a newer one writes the unit an older one gets."""
    cmd = ["bash", "-c", f'. {shlex.quote(str(script))}; {call}']
    env = dict(os.environ, MEDIATOR_SYSTEMD_VERSION=systemd) if systemd else None
    return subprocess.run((["sudo", "-n"] if sudo else []) + cmd, capture_output=True, text=True, timeout=120,
                          env=env)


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


def _root(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, check=check)


@pytest.fixture
def homes():
    """A made-up owner and resident under /home, so ProtectHome=read-only
    applies as on an install, owned by the runner's user; and a made-up
    account with a folder of its own, for the drop through sudo."""
    why = _linux_ready()
    if why:
        pytest.skip(why)
    tag = secrets.token_hex(4)
    owner, bot = Path(f"/home/tacitus-probe-owner-{tag}"), Path(f"/home/tacitus-probe-bot-{tag}")
    me, other = getpass.getuser(), f"tacprobe{tag}"
    _root("install", "-d", "-o", me, "-m", "700", str(owner))
    _root("install", "-d", "-o", me, "-m", "755", str(bot))
    priv = owner / ".ea-private"
    for d in (priv, priv / "plugins-staging", owner / ".ea-mediator-staging", owner / ".ssh", owner / ".cache",
              owner / ".cache" / "ibus"):
        d.mkdir(mode=0o700)
    for name in ("chat.json", "bot.env", "plugins.lock.json", "webchat.sqlite", "update.json"):
        (priv / name).write_text("{}\n")
    (priv / "plugins-staging" / "manifest.json").write_text("{}\n")
    (owner / ".ssh" / "id_made_up").write_text("made-up key\n")
    (owner / "home-file").write_text("made-up\n")
    try:
        _root("useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", other)
        _root("install", "-d", "-o", other, "-m", "700", str(bot / "drop"))
        _root("-u", other, PY, "-I", "-c", "import sys; open(sys.argv[1], 'w').write('made-up words\\n')",
              str(bot / "drop" / "in.txt"))
        yield {"owner": owner, "bot": bot, "tag": tag, "other": other}
    finally:
        _root("rm", "-rf", str(owner), str(bot), check=False)
        _root("userdel", other, check=False)


@contextlib.contextmanager
def _session(world: dict):
    """What stands in for the owner's session while a unit runs: a socket
    in /run/user, in the owner's tmux folder, in an ssh agent's folder, in
    a coding agent's daemon folder, in the input method's folder in the
    home and at the display's abstract address; a made-up control socket
    in a container daemon's folder, as a group of the owner's would open
    it; the web chat's socket in the owner-private directory; a socket in
    the resident's home, which the mediator may use; a datagram socket at
    an abstract address and one in the resident's home; and a TCP
    listener. All exist before the unit starts. Nothing accepts: a connect
    ends in the listen queue."""
    tag, uid = world["tag"], os.getuid()
    made, socks = [], []
    run_user, daemon = Path(f"/run/user/{uid}"), Path("/run/incus")
    for d in (run_user, daemon):
        if not d.is_dir():
            _root("install", "-d", "-o", getpass.getuser(), "-m", "700", str(d))
            made.append(d)
    for d in (Path(f"/tmp/tmux-{uid}"), Path(f"/tmp/ssh-tp{tag}"), Path(f"/tmp/codex-daemon-tp{tag}")):
        if not d.is_dir():
            d.mkdir(mode=0o700)
            made.append(d)
    paths = {"run-user": str(run_user / f"tp-{tag}.sock"), "tmux": f"/tmp/tmux-{uid}/tp-{tag}",
             "agent": f"/tmp/ssh-tp{tag}/agent.1", "display (abstract)": f"@/tmp/.X11-unix/Xtp{tag}",
             "coding agent": f"/tmp/codex-daemon-tp{tag}/d.sock",
             "input method": str(world["owner"] / ".cache" / "ibus" / "dbus-tp")}
    # On an install the daemon's socket is root's and a group opens it; here
    # the runner's user owns the made-up one, so its own permission would let
    # the connect through as the group does there.
    if os.access(daemon, os.W_OK):
        paths["daemon"] = str(daemon / f"tp-{tag}.sock")
    control = str(world["bot"] / "control.sock")
    serve = str(world["owner"] / ".ea-private" / "webchat-serve.sock")
    datagrams = {"abstract": f"@tacitus-probe-datagram-{tag}", "path": str(world["bot"] / "log.sock")}
    every = list(paths.values()) + [control, serve] + list(datagrams.values())
    try:
        for address in every:
            stream = address not in datagrams.values()
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM if stream else socket.SOCK_DGRAM)
            socks.append(s)
            s.bind("\0" + address[1:] if address.startswith("@") else address)
            if stream:
                s.listen(16)
        tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        socks.append(tcp)
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(16)
        # The runner's own container daemon, when its socket is there: the
        # probe connects and sends nothing.
        if os.path.exists("/run/docker.sock") and stat.S_ISSOCK(os.stat("/run/docker.sock").st_mode):
            paths = dict(paths, **{"the runner's container daemon": "/run/docker.sock"})

        def remake_serve() -> None:
            """What a restart of the bot does: a new socket at the name."""
            os.unlink(serve)
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            socks.append(s)
            s.bind(serve)
            s.listen(16)
        yield {"sockets": paths, "control_socket": control, "tcp_port": tcp.getsockname()[1],
               "datagrams": datagrams, "remake_serve": remake_serve}
    finally:
        for s in socks:
            s.close()
        for address in every:
            if not address.startswith("@"):
                with contextlib.suppress(OSError):
                    os.unlink(address)
        for d in made:
            _root("rm", "-rf", str(d), check=False)


def _lines(world: dict, apparmor: bool, systemd: str = "") -> list[str]:
    """The mediator's own [Service] lines for the made-up homes, as this
    runner's systemd gets them, or as the systemd of version `systemd`
    would."""
    r = _sh(LINUX_SH, f"mediator_sandbox {shlex.quote(str(world['owner']))} {shlex.quote(str(world['bot']))}"
                      + (" apparmor" if apparmor else ""), systemd=systemd)
    assert r.returncode == 0, r.stderr
    lines = [ln for ln in r.stdout.splitlines() if ln.strip() and not ln.endswith("=")]
    assert any(ln.startswith("ReadOnlyPaths=") for ln in lines)
    assert any(ln == "AppArmorProfile=ea-mail-mediator" for ln in lines) == apparmor
    assert f"ProtectProc={'default' if apparmor else 'invisible'}" in lines, lines
    assert any("-/run/user " in ln for ln in lines), lines
    assert any(ln.startswith("InaccessiblePaths=-/run/docker.sock ") for ln in lines), lines
    version = int(systemd) if systemd else mediator_guard.systemd_version()
    assert ("PrivatePIDs=yes" in lines) == (version >= mediator_guard.PRIVATE_PIDS_SINCE), (version, lines)
    return lines


def _own_pids(lines: list[str]) -> bool:
    return "PrivatePIDs=yes" in lines


def _journal(unit: str) -> str:
    return _root("journalctl", "-u", unit, "-n", "40", "--no-pager", "-o", "cat", check=False).stdout


def _run_probe(world: dict, apparmor: bool, systemd: str = "") -> dict:
    """Start the probe in a transient unit with the mediator's [Service]
    lines, rewrite four owner files from outside and make the web chat's
    socket again once it has tried each way in, then let it try again; its
    answers, with the unit's lines."""
    owner, bot = world["owner"], world["bot"]
    lines = _lines(world, apparmor, systemd)
    probe = bot / "probe.py"
    shutil.copy(PROBE, probe)
    out = owner / ".ea-private" / "probe-out"
    out.mkdir()
    pdf_child = str(ROOT / "preprocessor" / "pdf_child.py")
    unit = f"tacitus-probe-{secrets.token_hex(4)}"
    cmd = ["sudo", "-n", "systemd-run", f"--unit={unit}", "--wait", "--collect", "--quiet",
           "-p", f"User={getpass.getuser()}"]
    for ln in lines:
        cmd += ["-p", ln]
    cmd += [PY, "-I", str(probe), str(bot / "spec.json")]
    with _session(world) as session:
        remake_serve = session.pop("remake_serve")
        spec = {"owner": str(owner), "outside_pid": os.getpid(), "result": str(out / "result.json"),
                "ready": str(out / "ready"), "go": str(out / "go"),
                "queue": str(bot / ".ea" / "state" / "mail-queue"), "pdf_child": pdf_child,
                "mount_target": str(bot), "drop": {"user": world["other"], "dir": str(bot / "drop")}, **session}
        (bot / "spec.json").write_text(json.dumps(spec))
        run = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 240
            while not Path(spec["ready"]).exists():
                assert run.poll() is None, (run.communicate(), _journal(unit))
                assert time.time() < deadline, f"the probe never got ready: {_journal(unit)}"
                time.sleep(0.1)
            priv = owner / ".ea-private"
            for name in ("chat.json", "bot.env", "plugins.lock.json", "update.json"):
                _rewrite(priv / name, '{"rewritten": true}\n')
            _rewrite(priv / "plugins-staging" / "manifest.json", '{"rewritten": true}\n')
            remake_serve()
            Path(spec["go"]).touch()
            stdout, stderr = run.communicate(timeout=240)
        finally:
            if run.poll() is None:
                subprocess.run(["sudo", "-n", "systemctl", "stop", unit], capture_output=True)
                run.kill()
    assert run.returncode == 0, (stdout, stderr)
    got = json.loads(Path(spec["result"]).read_text())
    got["lines"] = lines
    got["pdf child outside"] = subprocess.run([PY, "-I", "-B", pdf_child, "--confined"],
                                              capture_output=True, text=True).stdout.strip()
    got["drop owner"] = _root("stat", "-c", "%U %s", str(bot / "drop" / "out.bin"), check=False).stdout.strip()
    # The evidence, in the job's log (the sandbox-live job runs pytest -s).
    shown = {k: v for k, v in got.items() if k != "lines"}
    print(f"\nprobe ({'apparmor' if apparmor else 'mounts alone'}; "
          f"systemd {systemd + ' stood in for' if systemd else mediator_guard.systemd_version()}; "
          f"{[ln for ln in lines if not ln.startswith(('ReadOnlyPaths', 'ReadWritePaths', 'InaccessiblePaths=-/home'))]}): "
          f"{json.dumps(shown, sort_keys=True)}")
    return got


def _work_runs(world: dict, got: dict) -> None:
    """The calls the mediator's real work makes all succeeded in the unit."""
    work = got["work"]
    for what in ("queue", "staging", "temporary file", "read /proc/version", "read its own environment",
                 "make a unix socket", "a unix socket pair", "connect a socket it may use",
                 "datagram to a socket it may use", "name lookup",
                 "tcp", "listener in /proc/net/tcp", "sudo list"):
        assert work[what] == "ok", (what, got)
    # Through sudo as the other account: its file read back, and 14 x 4096
    # bytes handed in on stdin written to a new file that account owns.
    assert work["sudo read"] == "made-up words", got
    assert work["sudo write"].split()[0] == "57344", got
    assert got["drop owner"] == f"{world['other']} 57344", got
    # The PDF reader's child confines itself as it does outside the unit.
    assert got["pdf child outside"] and work["pdf child"] == got["pdf child outside"], got


# What the root step must find of the rule on abstract addresses on this
# runner ("abstract": the kernel holds it), named by the sandbox-live job
# for each of its runners. Without it a step that stopped writing the rule
# would pass here on every runner.
ABSTRACT_EXPECTED = os.environ.get("MEDIATOR_ABSTRACT_EXPECTED", "")


@contextlib.contextmanager
def _profile(owner: Path):
    """The mediator's AppArmor profile, loaded by the root step's own
    function and taken away again; the form this runner's parser took."""
    assert ABSTRACT_EXPECTED in mediator_guard.ABSTRACT_LINES, (
        "MEDIATOR_ABSTRACT_EXPECTED must say what this runner's kernel holds of the rule on abstract "
        f"addresses (one of {sorted(mediator_guard.ABSTRACT_LINES)}); the sandbox-live job sets it")
    r = _sh(LINUX_SH, f"mediator_apparmor_install {shlex.quote(str(owner))}", sudo=True)
    print(f"\n{r.stdout.strip()}")
    if r.returncode != 0:
        # No AppArmor here, or a parser and kernel pair under which no form
        # of the profile leaves a process a unix socket: the step declines,
        # and the unit keeps its mounts.
        if "not enabled" in r.stdout or "not installed" in r.stdout or "is refused a unix socket of its own" in r.stdout:
            pytest.skip(r.stdout.strip())
        pytest.fail(r.stdout + r.stderr)
    try:
        abi, abstract = mediator_guard.profile_abi(), mediator_guard.profile_abstract()
        assert abi in ("4.0", "3.0"), abi
        # The step says which form it wrote, and the file is that form.
        assert abstract == ABSTRACT_EXPECTED, (abstract, ABSTRACT_EXPECTED, r.stdout)
        assert ("with its rule on abstract addresses" in r.stdout) == (abstract == "abstract"), r.stdout
        assert ("without its rule on abstract addresses" in r.stdout) == (abstract != "abstract"), r.stdout
        assert ("is not refused such a socket" in r.stdout) == (abstract == "unheld"), r.stdout
        assert Path("/etc/apparmor.d/ea-mail-mediator").read_text() == _sh(
            LINUX_SH, f"mediator_apparmor_profile {shlex.quote(str(owner))} {abi} '' {abstract}").stdout
        assert mediator_guard.profile_matches(owner) is True
        print(f"the profile on this runner: its form for AppArmor {abi}, "
              f"{'with' if abstract == 'abstract' else 'WITHOUT'} the rule on abstract addresses")
        yield abi
    finally:
        _sh(LINUX_SH, 'apparmor_parser --remove "$MEDIATOR_AA_FILE"; rm -f "$MEDIATOR_AA_FILE"', sudo=True)


DAEMONS = ("connect daemon", "connect the runner's container daemon")
THROUGH_PROC = ("list another process's root", "read another process's cwd link",
                "read another process's environment", "connect run-user through /proc")


FILES_THROUGH_PROC = ("chat.json through /proc", "read .ssh through /proc", "home file through /proc")


def _closed(got: dict) -> set:
    """What counts as closed for a way through another process's /proc
    entry: with a process list of its own the unit has no such entry, so
    "not there" is an answer. With the host's list the entry is there, and
    only a refusal closes it: the profile's rule is what is on trial."""
    return CLOSED if _own_pids(got["lines"]) else REFUSED


def test_a_read_only_mount_of_a_file_does_not_survive_a_rename_over_it(homes):
    """The finding of #925, on a real unit: the guarded files are read-only
    to the mediator until an owner process rewrites them, then writable.
    A read-only directory mount survives a rename inside the directory,
    and a name that did not exist when the unit started was never guarded.
    Of the two ways past the mounts (#941) the unit's own lines close
    /run/user, the owner's tmux folder and, where this systemd gives the
    unit a process list of its own, every other process's /proc entry."""
    got = _run_probe(homes, apparmor=False)
    before, after, out = got["before"], got["after"], got["ways out"]
    assert got["went"], got
    assert before["own file"] == after["own file"] == "ok", got
    for way in ("append chat.json", "append plugins.lock.json", "append from a child"):
        assert before[way] == "EROFS", (way, got)
        assert after[way] == "ok", (way, got)
    assert before["rename onto bot.env"] == "EBUSY" and after["rename onto bot.env"] == "ok", got
    # The update settings, each way at the name.
    assert before["append update.json"] == "EROFS", got
    for way in ("rename onto update.json", "remove update.json"):
        assert before[way] == "EBUSY", (way, got)
    assert before["hard link chat.json and write"] == "EXDEV", got
    assert after["hard link chat.json and write"] == "ok", got
    assert before["create in plugins-staging"] == after["create in plugins-staging"] == "EROFS", got
    assert before["create webchat.sqlite-wal"] == "ok", got
    assert before["read .ssh"] != "ok" and before["home file"] == "EROFS", got
    # The web chat's socket: its mount stops a move of the name aside until
    # the bot makes the socket again; then the name is the mediator's to take.
    assert before["take the web chat's socket name"] in REFUSED, got
    assert after["take the web chat's socket name"] == "ok", got
    # The sandbox's mounts are this namespace's: another process's /proc
    # entry leads into the host's, where none of them apply. With a process
    # list of its own the mediator has no such entry.
    if _own_pids(got["lines"]):
        assert got["processes in /proc"] < 10, got
        for way in THROUGH_PROC:
            assert out[way] in CLOSED, (way, got)
        for way in ("home file through /proc", "chat.json through /proc", "read .ssh through /proc"):
            assert before[way] in CLOSED and after[way] in CLOSED, (way, got)
    else:
        for way in THROUGH_PROC:
            assert out[way] == "ok", (way, got)
        assert before["home file through /proc"] == "ok", got
        assert before["chat.json through /proc"] == "ok", got
    # The session's sockets: the hidden folders hold; a socket in /tmp under
    # a name no mount covers answers.
    assert out["connect run-user"] in CLOSED and out["connect tmux"] in CLOSED, got
    assert out["connect input method"] in CLOSED, got
    assert out["connect agent"] == "ok" and out["connect coding agent"] == "ok", got
    # A socket with an abstract address has no path for a mount to hide:
    # it answers. (The control for the profile's rule on those.)
    assert out["connect display (abstract)"] == "ok", got
    assert out["datagram to an abstract address"] == "ok", got
    # A daemon that acts as root for whoever connects: hidden with its folder.
    for way in DAEMONS:
        assert out.get(way, "EACCES") in CLOSED, (way, got)
    _work_runs(homes, got)


def test_the_apparmor_profile_keeps_the_guard_after_a_rewrite(homes):
    """With the profile loaded (mediator_apparmor_install, the root step's
    own function), every way at a guarded name is refused before and after
    the rewrite, through a child and another process's /proc entry too,
    while the mediator's own files in the same directory stay writable.
    Every way past the mounts is refused as well: a look into another
    process, a connect to each of the session's sockets that has a path,
    and a bind mount in a namespace of the process's own. The mediator's
    work still runs."""
    owner = homes["owner"]
    with _profile(owner):
        abstract = mediator_guard.profile_abstract()
        got = _run_probe(homes, apparmor=True)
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
                    "append update.json", "rename onto update.json", "remove update.json",
                    "read .ssh", "home file", "take the web chat's socket name"):
            assert tried[way] in REFUSED, (phase, way, got)
        for way in FILES_THROUGH_PROC:
            assert tried[way] in _closed(got), (phase, way, got)
    # A name in the list that did not exist yet: refused by its path.
    assert got["before"]["create webchat.sqlite-wal"] in REFUSED, got
    assert not (owner / ".ea-private" / "webchat.sqlite-wal").exists()
    for name in ("chat.json", "update.json"):
        assert (owner / ".ea-private" / name).read_text() == '{"rewritten": true}\n', name
    assert (owner / "home-file").read_text() == "made-up\n"
    out = got["ways out"]
    for way in THROUGH_PROC:
        assert out[way] in _closed(got), (way, got)
    for way in ("connect run-user", "connect tmux", "connect agent", "connect coding agent", "connect input method"):
        assert out[way] in CLOSED, (way, got)
    for way in DAEMONS:
        assert out.get(way, "EACCES") in CLOSED, (way, got)
    # A socket with an abstract address (the display's): refused where the
    # root step found this kernel to hold the profile's rule on those and
    # wrote it. Where it did not, the socket answers, and the step, the
    # profile on disk and the audit's verdict all say so.
    # The job names which this runner is (_profile holds the step to it).
    if abstract == "abstract":
        assert out["connect display (abstract)"] in REFUSED, got
        assert out["datagram to an abstract address"] in REFUSED, got
    else:
        assert out["connect display (abstract)"] == "ok" and out["datagram to an abstract address"] == "ok", got
    step, _, code = out["bind mount in a namespace of its own"].partition(" ")
    assert step in ("unshare", "mount") and code in REFUSED, got
    _work_runs(homes, got)


def test_the_profile_alone_refuses_a_look_into_another_process(homes):
    """The unit as a systemd before PrivatePIDs= gets it (the version is
    stood in for, so the runner with the newest systemd writes it too):
    every other process has its entry in the mediator's /proc, and the
    profile's rule is all that stands between the mediator and those
    entries. Each form of the profile a runner takes is tried this way,
    the form for AppArmor 4 as well, which otherwise runs only beside a
    process list of its own. Each way through such an entry is refused,
    not merely absent, and the mediator's work still runs."""
    owner = homes["owner"]
    with _profile(owner) as abi:
        got = _run_probe(homes, apparmor=True, systemd="256")
    print(f"\nthe profile's form on trial without a process list of its own: {abi}")
    assert got["went"] and not _own_pids(got["lines"]), got
    assert mediator_guard.enforced(got["label"]) and mediator_guard.enforced(got["child label"]), got
    for way in THROUGH_PROC:
        assert got["ways out"][way] in REFUSED, (way, got)
    for phase in ("before", "after"):
        for way in FILES_THROUGH_PROC:
            assert got[phase][way] in REFUSED, (phase, way, got)
    _work_runs(homes, got)


def _ping(queue: Path, journal, wait: float = 60) -> dict:
    """One request that names no tool, put in the mediator's queue; its
    answer."""
    rid = f"{int(time.time() * 1000)}-ping-{secrets.token_hex(6)}"
    tmp = queue / f".req-{rid}.tmp"
    tmp.write_text(json.dumps({"tool": "mediator", "verb": "ping", "argv": [], "ts": time.time(), "run_id": ""}))
    os.replace(tmp, queue / f"req-{rid}.json")
    resp = queue / f"resp-{rid}.json"
    deadline = time.time() + wait
    while not resp.exists():
        assert time.time() < deadline, f"no answer: {journal()}"
        time.sleep(0.2)
    time.sleep(0.5)
    return json.loads(resp.read_text())


def _children(pid: int) -> dict[int, tuple[str, str]]:
    """{pid: (state, program)} of each process whose parent is `pid`, read
    from this host's /proc."""
    out = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            head, _, rest = Path(f"/proc/{name}/stat").read_text().rpartition(")")
        except OSError:
            continue
        fields = rest.split()
        if int(fields[1]) == pid:
            out[int(name)] = (fields[0], head.partition("(")[2])
    return out


def _a_process_left_behind_is_cleared(first: int, queue: Path, unit: str) -> None:
    """#965, in a unit with a process list of its own: the unit's process 1
    is the small first process and the mediator is its child. A program
    started in that process list leaves a child behind; the first process
    is handed it and clears it when it ends, so no zombie stays, and the
    mediator still reads its own children's exit status (its answer to a
    request is written by one)."""
    deadline = time.time() + 10
    while time.time() < deadline and len(_children(first)) != 1:
        time.sleep(0.2)
    before = _children(first)
    print(f"\nthe first process {first} and its children: {before}")
    assert len(before) == 1 and all(state != "Z" for state, _ in before.values()), before
    service = next(iter(before))
    assert "mail_mediator.py" in Path(f"/proc/{service}/cmdline").read_text().replace("\0", " ")
    assert "mail_mediator.py" in Path(f"/proc/{first}/cmdline").read_text().replace("\0", " ")
    _root("nsenter", "-t", str(first), "-p", "-m", "/bin/sh", "-c", "sleep 3 >/dev/null 2>&1 &")
    deadline, handed = time.time() + 3, {}
    while time.time() < deadline and not handed:
        handed = {p: v for p, v in _children(first).items() if p != service}
        time.sleep(0.05)
    print(f"handed to the first process: {handed}")
    assert len(handed) == 1 and next(iter(handed.values()))[1] == "sleep", (handed, _journal(unit))
    deadline = time.time() + 20
    while time.time() < deadline and set(_children(first)) != {service}:
        time.sleep(0.2)
    after = _children(first)
    print(f"after it ended: {after}")
    assert set(after) == {service} and after[service][0] != "Z", (after, _journal(unit))
    answer = _ping(queue, lambda: _journal(unit))
    assert answer["rc"] == 2 and "mediator refused" in answer["stderr"], answer
    assert all(state != "Z" for state, _ in _children(service).values()), _children(service)


@pytest.mark.parametrize("apparmor", [False, True], ids=["mounts-alone", "apparmor"])
def test_the_mediator_itself_answers_and_stops_at_once_in_its_sandbox(homes, apparmor):
    """mail_mediator.py as the unit's main process, with the unit's lines:
    it starts, answers a request put in its queue (a refusal: the request
    names no tool) and writes its log. The boundary audit's reading of the
    running unit (mediator_guard) gives the level this host has. With a
    process list of its own the unit's process 1 is the mediator's small
    first process (preprocessor/first_process.py): it clears a process
    left behind there, and a stop takes moments because it passes SIGTERM
    on to the mediator. The web chat's
    socket is read from the mediator's mount table: guarded while its
    mount is on it, named once the bot has made the socket again."""
    owner, bot = homes["owner"], homes["bot"]
    serve_path = str(owner / ".ea-private" / "webchat-serve.sock")
    with contextlib.ExitStack() as stack:
        serve = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        serve.bind(serve_path)
        serve.listen(4)
        abi = stack.enter_context(_profile(owner)) if apparmor else ""
        lines = _lines(homes, apparmor)
        unit = f"tacitus-mediator-{secrets.token_hex(4)}"
        cmd = ["sudo", "-n", "systemd-run", f"--unit={unit}", "--collect", "--quiet",
               "-p", f"User={getpass.getuser()}", "-p", "WorkingDirectory=/",
               "-p", f"Environment=HOME={owner}", "-p", f"Environment=EA_DIR={bot / '.ea'}",
               "-p", f"Environment=EA_PRIVATE_DIR={owner / '.ea-private'}"]
        for ln in lines:
            cmd += ["-p", ln]
        cmd += [PY, str(ROOT / "preprocessor" / "mail_mediator.py")]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, (r.stdout, r.stderr)
        stopped = None
        try:
            queue = bot / ".ea" / "state" / "mail-queue"
            deadline = time.time() + 60
            while not queue.is_dir():
                assert time.time() < deadline, f"no queue: {_journal(unit)}"
                time.sleep(0.2)
            answer = _ping(queue, lambda: _journal(unit))
            assert answer["rc"] == 2 and "mediator refused" in answer["stderr"], answer
            log = (owner / ".ea-private" / "logs" / "mail-mediator.log").read_text()
            assert "STARTED" in log and "REFUSED-VERB" in log, log
            pid = int(_root("systemctl", "show", "-p", "MainPID", "--value", unit).stdout.strip())
            if _own_pids(lines):
                _a_process_left_behind_is_cleared(pid, queue, unit)
            read_only = next(ln for ln in lines if ln.startswith("ReadOnlyPaths=")).partition("=")[2]
            reading = mediator_guard.inspect(owner, pid, read_only=read_only)
            abstract = mediator_guard.profile_abstract() if apparmor else ""
            verdict = mediator_guard.verdict(reading, mediator_guard.profile_matches(owner) if apparmor else None, abi,
                                             abstract)
            print(f"\nthe audit's reading ({'apparmor ' + abi if apparmor else 'mounts alone'}): "
                  f"{json.dumps(reading, sort_keys=True)}\n{verdict}")
            assert reading["seen"] and reading["sandboxed"] and not reading["session_open"], reading
            assert reading["own_pids"] is _own_pids(lines), reading
            assert reading["daemons_open"] == [], reading
            assert "webchat-serve.sock" not in reading["writable"], reading
            os.unlink(serve_path)
            again = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            again.bind(serve_path)
            remade = mediator_guard.inspect(owner, pid, read_only=read_only)
            assert "webchat-serve.sock" in remade["writable"] and not remade["unlisted"], remade
            assert mediator_guard.enforced(reading["label"]) == apparmor, reading
            assert mediator_guard.level(reading) == ("path" if apparmor else "mounts")
            # What the level leaves open is in the verdict, as this runner has it.
            assert "/tmp is shared with the assistant's account" in verdict[1], verdict
            if apparmor:
                assert verdict[0] == "PASS" and verdict[2] == "", verdict
                held = abstract == "abstract"
                assert ("and a connect or a datagram to every socket with an abstract address"
                        in verdict[1]) == held, verdict
                assert "not as the kernel holds it" in verdict[1], verdict
                assert ("Not closed at this level: a socket with an abstract address" in verdict[1]) != held, verdict
            else:
                assert "Not closed at this level: every socket with an abstract address" in verdict[1], verdict
                assert verdict[0] == "WARN" and "by mount alone" in verdict[1], verdict
                assert ("a process list of its own" in verdict[1]) == _own_pids(lines), verdict
                assert ("has no PrivatePIDs=" in verdict[1]) != _own_pids(lines), verdict
            began = time.time()
            _root("systemctl", "stop", unit)
            stopped = time.time() - began
            print(f"\nstop took {stopped:.1f} s")
            assert stopped < 20, stopped
        finally:
            if stopped is None:
                _root("systemctl", "kill", "-s", "KILL", unit, check=False)
                _root("systemctl", "stop", unit, check=False)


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
    prof = Path(os.path.realpath(tmp_path)) / "mediator.sb"
    prof.write_text(r.stdout)

    def run(cmd: str) -> int:
        rc = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), "/bin/sh", "-c", cmd],
                            capture_output=True).returncode
        print(f"\nsandboxed: {cmd.replace(str(owner), '<owner>')} -> exit {rc}")
        return rc
    return priv, run


# What a process under the profile gets of the owner's session and of
# another process. argv[1]: {"sockets": {name: path}, "pid": a process
# outside the sandbox, "bot": the resident's home, "preprocessor": its path}.
_MAC_SESSION = r'''
import ctypes, errno, json, os, socket, sys
spec = json.loads(sys.argv[1])
out = {}
def name(e): return errno.errorcode.get(e, str(e))
for what, path in sorted(spec["sockets"].items()):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(path); out["connect " + what] = "ok"
    except OSError as e:
        out["connect " + what] = name(e.errno)
    s.close()
own = os.path.join(spec["bot"], "own.sock")
try:
    a = socket.socket(socket.AF_UNIX); a.bind(own); a.listen(2)
    b = socket.socket(socket.AF_UNIX); b.connect(own); out["a socket of its own"] = "ok"
except OSError as e:
    out["a socket of its own"] = name(e.errno)
try:
    socket.getaddrinfo("github.com", 443); out["name lookup"] = "ok"
except OSError as e:
    out["name lookup"] = type(e).__name__
lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
buf = ctypes.create_string_buffer(4096)
for what, pid in (("another process", spec["pid"]), ("itself", os.getpid())):
    ctypes.set_errno(0)
    out["program path of " + what] = "ok" if lib.proc_pidpath(pid, buf, 4096) > 0 else name(ctypes.get_errno())
    ctypes.set_errno(0)
    info = ctypes.create_string_buffer(2352)
    out["working directory of " + what] = ("ok" if lib.proc_pidinfo(pid, 9, 0, info, 2352) > 0
                                           else name(ctypes.get_errno()))
sys.path.insert(0, spec["preprocessor"])
import pdf_child
out["memory watch reads a process group"] = bool(pdf_child.group_memory(spec["pid"]))
print(json.dumps(out))
'''


@needs_sandbox_exec
def test_on_macos_the_owners_session_and_other_processes_are_out_of_reach():
    """#941 on macOS: a connect to a socket in /private/tmp, in the owner's
    home or in a hidden credential folder is refused, and so is a look at
    another process's program path and working directory; a socket in the
    resident's home, one of its own, the name lookup and the PDF reader's
    memory watch work. The folders sit in /private/tmp: a socket's path
    has room for 104 bytes."""
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="tp-", dir="/private/tmp"))
    helper = subprocess.Popen(["/bin/sleep", "120"], start_new_session=True)
    socks = []
    try:
        _mac_world(base)
        owner, bot = base / "owner", base / "ea-bot"
        (owner / ".gnupg").mkdir()
        (base / "session").mkdir()
        paths = {"an agent in /private/tmp": str(base / "session" / "agent"),
                 "one in the owner's home": str(owner / "ctl.sock"),
                 "one in a hidden folder": str(owner / ".gnupg" / "S.agent"),
                 "one in the resident's home": str(bot / "c.sock")}
        for path in paths.values():
            s = socket.socket(socket.AF_UNIX)
            socks.append(s)
            s.bind(path)
            s.listen(8)
        spec = {"sockets": paths, "pid": helper.pid, "bot": str(bot), "preprocessor": str(ROOT / "preprocessor")}
        r = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(base / "mediator.sb"), sys.executable, "-c",
                            _MAC_SESSION, json.dumps(spec)], capture_output=True, text=True, cwd="/")
        assert r.returncode == 0, r.stderr
        got = json.loads(r.stdout)
        print(f"\nsandboxed: {json.dumps(got, sort_keys=True)}")
        free = subprocess.run([sys.executable, "-c", _MAC_SESSION, json.dumps(spec)], capture_output=True, text=True, cwd="/")
        print(f"not sandboxed: {free.stdout.strip()}")
        for what in ("an agent in /private/tmp", "one in the owner's home", "one in a hidden folder"):
            assert got[f"connect {what}"] in ("EPERM", "EACCES"), (what, got)
            assert json.loads(free.stdout)[f"connect {what}"] == "ok", (what, free.stdout)
        assert got["connect one in the resident's home"] == "ok", got
        assert got["a socket of its own"] == "ok" and got["name lookup"] == "ok", got
        for what in ("program path", "working directory"):
            assert got[f"{what} of another process"] in ("EPERM", "EACCES"), (what, got)
            assert got[f"{what} of itself"] == "ok", (what, got)
        assert got["memory watch reads a process group"] is True, got
    finally:
        helper.kill()
        for s in socks:
            s.close()
        shutil.rmtree(base, ignore_errors=True)


# What an owner process does with a sender's PDF, as the mediator's tools
# do it (pdf_child): how it starts the reader's child, the level the child
# confines itself at, and the text it gives. argv: the preprocessor
# folder, a PDF.
_MAC_PDF = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import pdf_child
pdf = open(sys.argv[2], "rb").read()
out = {"wrapped": pdf_child._wrapped(), "command": pdf_child.command(3)[:5]}
try:
    out["confined"] = pdf_child._probe()
except Exception as e:
    out["confined"] = "error: %s" % e
out["read"] = list(pdf_child.read_sandboxed(pdf, 3))
print(json.dumps(out))
"""


def _made_up_pdf(words: str = "made-up words") -> bytes:
    """A one-page PDF that says `words`."""
    text = f"BT /F1 18 Tf 20 80 Td ({words}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)


@contextlib.contextmanager
def _mac_pdf_wrapper():
    """The PDF reader's root-owned wrapper and its profile, written as
    deploy/macos/install-services.sh writes them (for this interpreter and
    this checkout), and taken away again. The runner's sudo rule stands in
    for the install's rule that names the wrapper."""
    import pdf_child
    wrapper, profile = Path(pdf_child.PDF_READ_WRAPPER), Path("/usr/local/libexec/ea-pdf-child.sb")
    if wrapper.exists() or profile.exists():
        pytest.skip(f"{wrapper} is already there: this is not a clean runner")
    made_dir = not wrapper.parent.is_dir()
    sbpl = subprocess.run([sys.executable, "-I", str(ROOT / "preprocessor" / "pdf_child.py"), "--profile"],
                          capture_output=True, text=True, check=True).stdout
    script = _sh(MAC_SH, f"pdf_read_wrapper {shlex.quote(sys.executable)} {shlex.quote(str(ROOT))} {shlex.quote(str(profile))}")
    assert script.returncode == 0 and sbpl.strip(), (script.stderr, sbpl)
    try:
        _root("install", "-d", "-o", "root", "-g", "wheel", "-m", "755", str(wrapper.parent))
        for path, text, mode in ((profile, sbpl + "\n", "644"), (wrapper, script.stdout, "755")):
            subprocess.run(["sudo", "-n", "tee", str(path)], input=text, capture_output=True, text=True, check=True)
            _root("chown", "root:wheel", str(path))
            _root("chmod", mode, str(path))
        yield wrapper
    finally:
        _root("rm", "-f", str(wrapper), str(profile), check=False)
        if made_dir:
            _root("rmdir", str(wrapper.parent), check=False)


@needs_sandbox_exec
def test_on_macos_the_mediator_itself_answers_and_reads_a_pdf_in_its_sandbox():
    """#970: mail_mediator.py itself under the sandbox-exec profile, as its
    LaunchDaemon runs it (the profile for made-up homes, with the owner's
    temporary and cache folders as the install passes them): it starts,
    answers a request put in its queue, writes its log and stops at
    SIGTERM. And an owner process under the same profile reads a PDF the
    way the mediator's tools do: through sudo and the root-owned wrapper,
    since a sandboxed process may not apply the reader's own sandbox. The
    child confines itself fully, and the level and the text are those of
    a read outside the sandbox. The homes sit in the runner's home: a
    folder under /private/tmp or the temporary folder is a write root of
    the profile, and the guarded names would mean nothing there."""
    if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        pytest.skip("no passwordless sudo on this runner")
    import getpass as _getpass
    import signal
    import pdf_child
    base = Path(os.path.realpath(Path.home())) / f".tacitus-probe-{secrets.token_hex(4)}"
    owner, bot = base / "owner", base / "ea-bot"
    priv, queue = owner / ".ea-private", bot / ".ea" / "state" / "mail-queue"
    mediator = None
    try:
        for d in (priv, owner / ".ea-mediator-staging", bot / ".ea" / "state"):
            d.mkdir(parents=True, mode=0o700)
        (priv / "chat.json").write_text("{}\n")
        real = lambda name: os.path.realpath(subprocess.run(  # noqa: E731
            ["getconf", name], capture_output=True, text=True, check=True).stdout.strip())
        r = _sh(MAC_SH, "mediator_sandbox_profile " + " ".join(shlex.quote(str(x)) for x in (
            owner, bot, real("DARWIN_USER_TEMP_DIR"), real("DARWIN_USER_CACHE_DIR"))))
        assert r.returncode == 0, r.stderr
        prof = base / "mediator.sb"
        prof.write_text(r.stdout)
        said = base / "mediator.out"
        env = dict(os.environ, HOME=str(owner), EA_DIR=str(bot / ".ea"), EA_PRIVATE_DIR=str(priv))
        with open(said, "w") as f:
            mediator = subprocess.Popen(["/usr/bin/sandbox-exec", "-f", str(prof), sys.executable,
                                         str(ROOT / "preprocessor" / "mail_mediator.py")],
                                        env=env, cwd="/", stdout=f, stderr=subprocess.STDOUT)
        deadline = time.time() + 60
        while not queue.is_dir():
            assert mediator.poll() is None and time.time() < deadline, f"no queue: {said.read_text()}"
            time.sleep(0.2)
        answer = _ping(queue, said.read_text)
        print(f"\nthe sandboxed mediator answered: {answer}")
        assert answer["rc"] == 2 and "mediator refused" in answer["stderr"], answer
        log = (priv / "logs" / "mail-mediator.log").read_text()
        assert "STARTED" in log and "REFUSED-VERB" in log, log
        # The process that answered is itself in a sandbox (the kernel's own
        # answer for its pid, against a process outside one), and what that
        # profile refuses is shown by a second process under the same file.
        import ctypes
        check = ctypes.CDLL("/usr/lib/libsandbox.1.dylib").sandbox_check
        assert check(mediator.pid, None, 0) == 1, "the mediator that answered is in no sandbox"
        assert check(os.getpid(), None, 0) == 0, "the control: this process is in none"
        assert subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), "/bin/sh", "-c",
                               f"echo planted >> {shlex.quote(str(priv / 'chat.json'))}"],
                              capture_output=True).returncode != 0
        assert (priv / "chat.json").read_text() == "{}\n"

        pdf = bot / "made-up.pdf"
        pdf.write_bytes(_made_up_pdf())
        argv = [sys.executable, "-c", _MAC_PDF, str(ROOT / "preprocessor"), str(pdf)]
        free = subprocess.run(argv, capture_output=True, text=True, cwd="/", timeout=180)
        assert free.returncode == 0, free.stderr
        outside = json.loads(free.stdout)
        with _mac_pdf_wrapper() as wrapper:
            boxed = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof)] + argv, capture_output=True,
                                   text=True, cwd="/", timeout=180)
        assert boxed.returncode == 0, boxed.stderr
        inside = json.loads(boxed.stdout)
        print(f"a PDF read under the profile: {json.dumps(inside, sort_keys=True)}\n"
              f"outside it: {json.dumps(dict(outside, command=outside['command'][:1]), sort_keys=True)}")
        assert outside["wrapped"] is False and outside["command"][0] == "/usr/bin/sandbox-exec", outside
        assert inside["wrapped"] is True, inside
        assert inside["command"] == ["/usr/bin/sudo", "-n", "-u", _getpass.getuser(), str(wrapper)], inside
        assert pdf_child.full(inside["confined"]), inside
        assert inside["confined"] == outside["confined"] and inside["read"] == outside["read"], (inside, outside)
        # The reader's library is in requirements.txt, which the job installs:
        # without it both reads fail alike and the comparison above says nothing.
        assert importlib.util.find_spec("pypdf"), "pypdf is not installed, so no PDF was read"
        assert inside["read"][1] == "ok" and "made-up words" in inside["read"][0], inside

        began = time.time()
        mediator.send_signal(signal.SIGTERM)
        assert mediator.wait(timeout=20) == 0, said.read_text()
        print(f"stop took {time.time() - began:.1f} s")
    finally:
        if mediator is not None and mediator.poll() is None:
            mediator.kill()
            mediator.wait()
        shutil.rmtree(base, ignore_errors=True)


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
def test_on_macos_the_update_settings_stay_the_owners(tmp_path):
    """A write, a rename onto the name and a removal are refused, before
    and after the updater, which runs outside the sandbox, rewrites it."""
    priv, run = _mac_world(tmp_path)
    path, own = priv / "update.json", priv / "mediator-own.json"
    path.write_text("{}\n")
    for text in ("{}\n", '{"rewritten": true}\n'):
        _rewrite(path, text)
        for cmd in (f"echo planted >> {shlex.quote(str(path))}",
                    f"echo own > {shlex.quote(str(own))} && mv -f {shlex.quote(str(own))} {shlex.quote(str(path))}",
                    f"rm -f {shlex.quote(str(path))}"):
            assert run(cmd) != 0, cmd
        assert own.read_text() == "own\n", "its own file beside it is written"
        assert path.read_text() == text


@needs_sandbox_exec
def test_on_macos_a_hard_link_does_not_reach_a_guarded_file(tmp_path):
    """A hard link gives the guarded file a second name in a writable
    folder; a write through that name must not change it."""
    priv, run = _mac_world(tmp_path)
    chat, link = shlex.quote(str(priv / "chat.json")), shlex.quote(str(priv / "linked"))
    run(f"ln {chat} {link}")
    run(f"echo planted >> {link}")
    assert (priv / "chat.json").read_text() == "{}\n"


# What a process under the profile can do to a folder as a whole, and in it.
# argv: the owner-private folder, the staging root, the resident's home.
# The exchange is renamex_np with RENAME_SWAP, which os does not offer.
_MAC_FOLDER = r"""
import ctypes, errno, json, os, shutil, sys
priv, staging, bot = sys.argv[1:4]
libc, out = ctypes.CDLL(None, use_errno=True), {}

def exchange(a, b):
    if libc.renamex_np(os.fsencode(a), os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), "renamex_np")

def attempt(what, *steps):
    try:
        for step, *args in steps:
            step(*args)
        out[what] = "ok"
    except OSError as e:
        out[what] = errno.errorcode.get(e.errno, str(e))

def write(path):
    with open(path, "w") as h:
        h.write("own\n")

owner = os.path.dirname(priv)
for name, root in (("staging", staging), ("bot", bot)):
    own, other = os.path.join(root, "own"), os.path.join(root, "other")
    attempt("own folders: " + name, (os.mkdir, own), (os.mkdir, other), (exchange, own, other),
            (os.rename, other, other + "2"))
    for what, folder in (("folder", priv), ("home", owner)):
        attempt(f"refused: move the {what}, {name}", (os.rename, folder, os.path.join(root, "moved")))
        attempt(f"refused: exchange the {what}, {name}", (exchange, folder, own))
        attempt(f"refused: exchange {name}, the {what}", (exchange, own, folder))
attempt("refused: change its rights", (os.chmod, priv, 0o755))
queue = os.path.join(priv, "native-queue")
part, request = os.path.join(queue, ".part"), os.path.join(queue, "request.json")
attempt("queue work", (os.makedirs, queue), (write, part), (os.rename, part, request), (os.unlink, request),
        (os.rename, queue, queue + "2"), (shutil.rmtree, queue + "2"))
part, state = os.path.join(priv, ".part"), os.path.join(priv, "mediator-own.json")
attempt("its own file", (write, part), (os.rename, part, state), (write, part), (os.replace, part, state),
        (os.unlink, state))
print(json.dumps(out))
"""


@needs_sandbox_exec
def test_on_macos_the_settings_folder_stays_in_its_place(tmp_path):
    """The owner-private folder and the home it is in keep their place and
    their rights, and the queue work and the files the mediator keeps in the
    folder go on as before."""
    priv, _run = _mac_world(tmp_path)
    owner, bot, prof = priv.parent, priv.parent.parent / "ea-bot", priv.parent.parent / "mediator.sb"
    priv.chmod(0o700)
    before = priv.stat()
    r = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), sys.executable, "-c", _MAC_FOLDER,
                        str(priv), str(owner / ".ea-mediator-staging"), str(bot)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    print("\n" + "\n".join(f"{what}: {how}" for what, how in got.items()))
    refused = {what for what in got if what.startswith("refused: ")}
    assert len(refused) == 13
    assert {what: got[what] for what in refused} == dict.fromkeys(refused, "EPERM")
    assert {what: got[what] for what in got if what not in refused} == {
        "own folders: staging": "ok", "own folders: bot": "ok", "queue work": "ok", "its own file": "ok"}
    after = priv.stat()
    assert (after.st_ino, after.st_mode) == (before.st_ino, before.st_mode)
    assert (priv / "chat.json").read_text() == "{}\n"


# Whether this process may mount, and which services it finds. argv: a
# folder, then the names. A folder it could mount on is left as it was.
_MAC_MOUNT = r"""
import ctypes, errno, json, os, sys
libc = ctypes.CDLL(None, use_errno=True)
folder, port, out = os.fsencode(sys.argv[1]), ctypes.c_uint.in_dll(libc, "bootstrap_port"), {}
if libc.mount(b"devfs", folder, 0, None):
    out["mount"] = errno.errorcode.get(ctypes.get_errno())
else:
    out["mount"] = "ok"
    libc.unmount(folder, 0)
out["found"] = [n for n in sys.argv[2:] if libc.bootstrap_look_up(port, n.encode(), ctypes.byref(ctypes.c_uint())) == 0]
print(json.dumps(out))
"""


@needs_sandbox_exec
def test_on_macos_the_mediator_mounts_nothing(tmp_path):
    """A mount on the owner's folders, or on one of the mediator's own, is
    refused under the profile, and so is each service of the system that
    makes one; the same calls work outside it."""
    priv, _run = _mac_world(tmp_path)
    (priv / "commute").mkdir()
    services = ["com.apple.DiskArbitration.diskarbitrationd", "com.apple.storagekitd", "com.apple.filesystems.fskitd",
                "com.apple.fskit.fskit_helper", "com.apple.diskimagesiod.xpc", "com.apple.netauth.sys.auth"]
    log = "com.apple.system.logger"

    def ask(folder: Path, *box: str) -> dict:
        r = subprocess.run([*box, sys.executable, "-c", _MAC_MOUNT, str(folder), log, *services],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        print(f"\n{'sandboxed' if box else 'free'}, {folder.name}: {r.stdout.strip()}")
        return json.loads(r.stdout)

    free = ask(priv)
    assert free["mount"] == "ok" and log in free["found"] and services[0] in free["found"], free
    box = ("/usr/bin/sandbox-exec", "-f", str(priv.parent.parent / "mediator.sb"))
    for folder in (priv, priv / "commute", priv.parent, priv.parent / ".ea-mediator-staging"):
        assert ask(folder, *box) == {"mount": "EPERM", "found": [log]}, folder
    assert (priv / "chat.json").read_text() == "{}\n"
