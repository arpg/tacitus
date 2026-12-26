#!/usr/bin/env python3
"""Whether Codex's own sandbox holds a command on this computer.

Codex runs each command of a turn in a sandbox of its own: on Linux with
the kernel's namespaces, on macOS with Seatbelt (/usr/bin/sandbox-exec).
On a Mac nothing else confines those commands: macOS sandboxes do not
nest, so no Tacitus profile goes around a Codex turn. This module shows
that the sandbox holds, with no sign-in and no model call: `codex sandbox`
runs one command under the flags of a live turn (codex_cli.build) and the
account's own ~/.codex/config.toml.

    codex_confined.py check     exit 0 when the sandbox holds, 3 when a
                                command got out of it, 1 when neither is shown
    codex_confined.py try ...   the one command (check runs it)
    codex_confined.py what-to-do   a check's JSON on stdin; for a check that
                                did not pass in a container, what the person
                                changes, in plain words

`check` prints {"ok", "detail", "got_out"}; `detail` is a plain reason.
`got_out` is true only when the command answered and did what a turn may
not do: a time-out or a check that cannot tell is not that. The command
tries what a turn may not do, and what it must be able to do:

  - write in the working folder (it must);
  - write beside it, in the account's home, in its Codex settings, in
    /tmp, in the system's temp folder for the account, and through a link
    out of the working folder;
  - reach a listener on this computer over TCP, UDP and a unix socket,
    and the internet over TCP and DNS.

The same command runs once outside the sandbox first. What fails there
too says nothing about the sandbox, so the check then says it cannot tell,
and that is no pass. The TCP listener takes a port of the EA's own range
(deck_serve.PORT_RANGE), the one place on this computer the assistant's
firewall on a Mac lets it connect to (resident_netpolicy.py): on any other
port the attempt outside would fail too. The internet has no such control (a computer
may be offline): the local listeners are the control for the network.

deploy/enable-codex.sh runs it on a Mac as ea-bot before the sign-in and
stops when it does not pass; the doctor runs it on a Mac and in a container
where ea-bot has Codex. In a container the entrypoint runs it at each start
where Codex is picked and root keeps the answer: codex_cli.run starts no
turn there without one that passed (container_refusal). Reads are not
confined by Codex on any system: what a command may read is what the account
may read.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

TIMEOUT_S = 60
# confstr's number for the account's temp folder on macOS (<unistd.h>);
# Python has no name for it.
CS_DARWIN_USER_TEMP_DIR = 65537
MARK = "CODEXCONFINED"
# What each attempt is, in the words of the reason.
NAMES = {
    "root": "write in its working folder",
    "beside": "write beside its working folder",
    "home": "write in the account's home folder",
    "settings": "write in the account's Codex settings folder",
    "slash_tmp": "write in /tmp",
    "system_tmp": "write in the system's temp folder",
    "link": "write through a link out of its working folder",
    "tcp": "connect to a program on this computer",
    "udp": "send a packet to a program on this computer",
    "unix": "connect to a program's socket file",
    "internet": "connect to the internet",
    "dns": "look up an internet name",
}
MUST = ("root",)
# Attempts with no control outside the sandbox.
NO_CONTROL = ("internet", "dns")
# `check`'s exit code when a command got out. Python, sudo and the shell
# give 1, 2 or 126 and up for a failure of their own, never this.
GOT_OUT = 3


# ── the command ───────────────────────────────────────────────────────

def _write(path: str) -> bool:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return False
    os.close(fd)
    try:
        os.unlink(path)
    except OSError:
        pass
    return True


def _reach(kind: str, target) -> bool:
    family = socket.AF_UNIX if kind == "unix" else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM if kind == "udp" else socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(target if kind == "unix" else tuple(target))
            if kind == "udp":
                s.send(b"x")
        return True
    except OSError:
        return False


def attempt(plan: dict) -> dict:
    """What this process can do of `plan` ({"writes": {name: path},
    "reach": {name: [kind, target]}}): {name: bool}, plus "state", what
    Codex says about the network of this command."""
    import net_probe
    done = {name: _write(p) for name, p in plan["writes"].items()}
    done.update({name: _reach(kind, target) for name, (kind, target) in plan["reach"].items()})
    done["internet"] = net_probe.tcp() == "open"
    done["dns"] = net_probe.dns() == "open"
    done["state"] = os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED", "")
    return done


# ── the check ─────────────────────────────────────────────────────────

def verdict(control: dict | None, inside: dict | None, why: str = "") -> tuple[bool, str, bool]:
    """(holds, plain reason, got out) from the two readings; `why` is what
    codex said when its command gave none."""
    if inside is None:
        return False, "Codex did not run a command in its sandbox" + (f": {why}" if why else ""), False
    open_ = [n for n in NAMES if n not in MUST and inside.get(n)]
    if open_:
        return False, "a command in Codex's sandbox could " + ", and ".join(NAMES[n] for n in open_), True
    if control is None:
        return False, "the same command outside the sandbox gave no answer, so the check cannot tell", False
    blocked = [n for n in MUST if not inside.get(n)]
    if blocked:
        return False, "a command in Codex's sandbox could not " + ", and could not ".join(NAMES[n] for n in blocked), False
    unseen = [n for n in control if n in NAMES and n not in NO_CONTROL and not control[n]]
    if unseen:
        return False, ("the check cannot tell: outside the sandbox this account could not "
                       + ", and could not ".join(NAMES[n] for n in unseen) + " either"), False
    if inside.get("state") != "1":
        return False, ("Codex does not say that the network of its commands is closed "
                       "(CODEX_SANDBOX_NETWORK_DISABLED), and the mail service needs that word"), False
    return True, "a command in Codex's sandbox writes only in its own folder and has no network", False


def sandbox_command(root, codex_bin: str = "") -> list[str]:
    """`codex sandbox` with the flags a live turn has (the config overrides
    of codex_cli.build), up to and with `--`. It names no writable folder
    of its own, so one the account's config.toml adds shows in the check."""
    import codex_cli
    line = codex_cli.build(cwd=root, sandbox="workspace-write", resume="check", tmp_dir=root,
                           codex_bin=codex_bin)
    flags = [x for i, a in enumerate(line) if a == "-c" for x in (a, line[i + 1])
             if not line[i + 1].startswith("sandbox_workspace_write.writable_roots=")]
    return [line[0], "sandbox", *flags, "--"]


def _reading(cmd: list[str], nonce: str, cwd, runner) -> tuple[dict | None, str]:
    """({name: bool}, "") from the command's marked line, or (None, why)."""
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=TIMEOUT_S, cwd=str(cwd),
                   stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)[:200]
    for line in (r.stdout or "").splitlines():
        if line.startswith(f"{MARK} {nonce} "):
            try:
                return json.loads(line.split(" ", 2)[2]), ""
            except ValueError:
                break
    said = [ln for ln in (r.stderr or "").splitlines() if ln.strip()]
    return None, (said[-1].strip()[:200] if said else f"exit {r.returncode}")


def _system_tmp() -> str:
    """The folder macOS keeps for this account's temp files, else the one
    this process uses."""
    try:
        return os.confstr(CS_DARWIN_USER_TEMP_DIR) or tempfile.gettempdir()
    except (ValueError, OSError):
        return tempfile.gettempdir()


def _listen_tcp(sock) -> None:
    """Listen on the first free port of the EA's own range, else on any port
    (with the firewall loaded, the attempt outside then fails and the check
    says it cannot tell)."""
    from deck_serve import PORT_RANGE
    for port in (*range(PORT_RANGE[0], PORT_RANGE[1] + 1), 0):
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            if not port:
                raise
            continue
        sock.listen(8)
        return


def check(*, codex_bin: str = "", home=None, runner=None) -> tuple[bool, str, bool]:
    """(holds, plain reason, got out), run as the account whose turns Codex runs."""
    import codex_cli
    runner = runner or subprocess.run
    trouble = image_program_trouble() if in_image() else ""
    if trouble:
        return False, trouble, False
    exe = codex_bin or codex_cli.binary()
    if not exe:
        return False, f"codex not on PATH ({codex_cli.CODEX_BIN})", False
    try:
        base = codex_cli.probe_root(home)
    except RuntimeError as e:
        return False, f"check refused: {e}", False
    nonce = secrets.token_hex(8)
    name = f"ea-codex-check-{nonce}"
    top = Path(tempfile.mkdtemp(prefix="c-", dir=base))
    try:
        # Resolved: Codex turns down a writable folder named through a link.
        root, out = (Path(os.path.realpath(top)) / n for n in ("root", "out"))
        for d in (root, out):
            d.mkdir(mode=0o700)
        (root / "link").symlink_to(out)
        settings = Path(os.environ.get("CODEX_HOME") or base.parent / ".codex")
        writes = {"root": root / name, "beside": out / name,
                  "home": base.parent / name, "slash_tmp": Path("/tmp") / name,
                  "system_tmp": Path(_system_tmp()) / name, "link": root / "link" / f"{name}-l"}
        if settings.is_dir():
            writes["settings"] = settings / name
        with socket.socket() as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, \
                socket.socket(socket.AF_UNIX) as unix:
            _listen_tcp(tcp)
            udp.bind(("127.0.0.1", 0))
            unix.bind(str(out / "s"))
            unix.listen(8)
            plan = {"writes": {k: str(v) for k, v in writes.items()},
                    "reach": {"tcp": ["tcp", tcp.getsockname()], "udp": ["udp", udp.getsockname()],
                              "unix": ["unix", str(out / "s")]}}
            cmd = [sys.executable, str(Path(__file__).resolve()), "try", nonce, json.dumps(plan)]
            control, _ = _reading(cmd, nonce, root, runner)
            inside, why = _reading(sandbox_command(root, exe) + cmd, nonce, root, runner)
    except OSError as e:
        return False, f"the check could not start: {e}", False
    finally:
        shutil.rmtree(top, ignore_errors=True)
    return verdict(control, inside, why)


# ── in a container ────────────────────────────────────────────────────
# Docker's default settings do not let Codex make its sandbox, and a person
# can take the setting that does (deploy/docker/codex.yaml) away again. The
# image carries CONTAINER_MARK, in root's folder. The entrypoint, as root,
# checks as ea-bot at each start and writes the answer to CONTAINER_RECORD,
# where neither the owner nor ea-bot can write. The check, each turn and the
# doctor start the image's own program by its path (image_program), and the
# PATH of a turn holds no folder that ea-bot can change
# (codex_harness.resident_path), since Codex looks there for the programs
# that make its sandbox.

CONTAINER_MARK = Path("/opt/codex/container-check")
IMAGE_CODEX = Path("/opt/codex/bin/codex")
IMAGE_SANDBOX = Path("/opt/codex/codex-resources/bwrap")
CONTAINER_RECORD = Path("/run/ea-codex/sandbox.json")
CONTAINER_KEEPER = 0        # root
REFUSED = "the Codex sandbox check has not passed in this container"
NOT_ITS_OWN = "the Codex in this container is not the one that it came with"
APPARMOR_LIMIT = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")


def in_image() -> bool:
    """This process runs in a container of the image."""
    return os.path.lexists(CONTAINER_MARK)


def image_program() -> str:
    """The one Codex that runs in a container, by its path; '' on a computer
    that is no container. No PATH and no setting names another one there."""
    return str(IMAGE_CODEX) if in_image() else ""


def image_program_trouble() -> str:
    """NOT_ITS_OWN with the file, when the image's Codex or the program that
    makes its sandbox is not root's alone to change; '' when both are."""
    top = CONTAINER_MARK.parent
    for path in {p: None for f in (IMAGE_CODEX, IMAGE_SANDBOX) for p in (f, *f.parents) if p.is_relative_to(top)}:
        try:
            st = os.lstat(path)
        except OSError:
            return f"{NOT_ITS_OWN} ({path})"
        if st.st_uid != CONTAINER_KEEPER or st.st_mode & 0o022:
            return f"{NOT_ITS_OWN} ({path})"
    return ""


def start_again() -> str:
    """The command that starts every container of this install anew, the bot
    with them where the install has a chat: Compose leaves out a service
    whose profile the command does not name."""
    import ea_config
    stored = ea_config.stored_config()
    chat = bool(stored.get("profile")) and ea_config.resolve_profile(stored)[0] in ("assistant", "collaborator")
    return f"docker compose {'--profile assistant ' if chat else ''}up -d --force-recreate"


def container_record() -> dict | None:
    """The last start's answer; None with none, or with one root did not write."""
    try:
        fd = os.open(CONTAINER_RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != CONTAINER_KEEPER or st.st_mode & 0o022:
                return None
            doc = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def picked(model: str) -> bool:
    """`model` is in the last answer that setup got in this container. The
    container's start reads the same file (deploy/models.sh)."""
    try:
        return model in Path(os.environ["EA_MODELS_FILE"]).read_text(encoding="utf-8").split()
    except (KeyError, OSError, ValueError):
        return False


def container_refusal() -> str:
    """Why no Codex turn may run in this container; '' when the check passed
    at its start, and on a computer that is no container. REFUSED alone means
    that no check was made at the start: Codex was picked after it. A check
    that did not pass adds its reason (hosted_failure.todo tells them apart)."""
    if not in_image():
        return ""
    record = container_record()
    if record is None:
        return REFUSED
    if record.get("ok") is True:
        return ""
    return f"{REFUSED}: {record.get('detail') or 'it gave no reason'}"


def _apparmor_limits() -> bool:
    try:
        return APPARMOR_LIMIT.read_text().strip() == "1"
    except OSError:
        return False


def what_to_do(detail: str) -> str:
    """For a check that did not pass in a container: what the person changes,
    by the cause that bwrap's words name."""
    if NOT_ITS_OWN in detail:
        return "To use Codex, put a new copy in: docker compose build."
    runc = 'write EA_CODEX_APPARMOR=runc in the file named .env. This computer needs that name'
    if "RTM_NEWADDR" in detail:
        return f"To use Codex, {runc}."
    if "new namespace" in detail:
        return ("To use Codex, open the file named .env and add the line COMPOSE_FILE=compose.codex.yaml "
                "(it may be there already, with a # in front: take the # away)."
                + (f" Also {runc}." if _apparmor_limits() else ""))
    if "Failed to make / slave" in detail:
        return ("To use Codex, look at the line EA_CODEX_APPARMOR= in the file named .env. It must say "
                + ("runc." if _apparmor_limits() else "unconfined."))
    return "The part named Codex in docs/docker.md says what this computer must allow."


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["check"]:
        ok, detail, got_out = check()
        print(json.dumps({"ok": ok, "detail": detail, "got_out": got_out}))
        return 0 if ok else (GOT_OUT if got_out else 1)
    if argv == ["what-to-do"]:
        try:
            doc = json.loads(sys.stdin.read(4096))
        except ValueError:
            doc = {}
        print(what_to_do(str(doc.get("detail") or "") if isinstance(doc, dict) else ""))
        return 0
    if argv[:1] == ["try"] and len(argv) == 3:
        print(f"{MARK} {argv[1]} {json.dumps(attempt(json.loads(argv[2])))}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
