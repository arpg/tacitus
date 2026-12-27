"""Start the Graph gate on a Mac (docs/security-model.md, Layer 6).

launchd runs this file as root, from /opt/ea-gate, a tree only root can
change. launchd has no form of three things systemd does for the gate on
Linux, so this file does them and then becomes the gate, as the user
ea-keys and with no way back to root:

  RuntimeDirectory   the folder of the socket. macOS empties /var/run at
                     each start of the computer.
  EnvironmentFile    /etc/ea-gate/gate.env, read as data.
  ProtectSystem      the sandbox in graph-gate.sb.

Standard library only: nothing but Python itself runs as root.
"""
from __future__ import annotations

import os
import pwd
import stat
import sys

USER = "ea-keys"
ENV_FILE = "/etc/ea-gate/gate.env"
RUN_DIR = "/var/run/ea-gate"
TREE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SANDBOX = "/usr/bin/sandbox-exec"
LOG_MAX = 1_000_000


def settings(path: str) -> dict:
    """The KEY=value lines of a file that is root's and that no one else
    can write. One pair of quotes round a value goes, as in systemd."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise SystemExit(f"{path} is not root's alone; the gate does not start")
        text = f.read()
    out = {}
    for line in text.splitlines():
        key, eq, value = line.strip().partition("=")
        if not eq or not key.replace("_", "").isalnum():
            continue
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def make_run_dir(path: str, uid: int, gid: int) -> None:
    """The folder of the socket, the gate's own: everyone can enter it,
    only the gate can put a socket there."""
    try:
        os.mkdir(path, 0o755)
    except FileExistsError:
        pass
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid not in (0, uid):
            raise SystemExit(f"{path} belongs to another user; the gate does not start")
        os.fchown(fd, uid, gid)
        os.fchmod(fd, 0o755)
    finally:
        os.close(fd)


def trim_log(fd: int) -> None:
    """The job's own log starts again once it is large."""
    try:
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and st.st_size > LOG_MAX:
            os.ftruncate(fd, 0)
    except OSError:
        pass


def command(tree: str) -> list:
    """The gate in its sandbox, on the Python that runs this file. The
    warning that is off is urllib3's about the TLS library Apple builds
    its Python with."""
    return [SANDBOX, "-f", os.path.join(tree, "deploy", "macos", "graph-gate.sb"),
            sys.executable, "-I", "-W", "ignore:urllib3", os.path.join(tree, "preprocessor", "graph_gate.py")]


def become(uid: int, gid: int) -> None:
    os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)
    if os.getuid() != uid or os.geteuid() != uid or os.getegid() != gid:
        raise SystemExit("could not leave root; the gate does not start")
    try:
        os.setuid(0)
    except OSError:
        return
    raise SystemExit("could not leave root; the gate does not start")


def main() -> None:
    who = pwd.getpwnam(USER)
    if who.pw_uid == 0 or who.pw_gid == 0:
        raise SystemExit(f"{USER} must not be root; the gate does not start")
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    env.update(settings(ENV_FILE))
    trim_log(2)
    make_run_dir(RUN_DIR, who.pw_uid, who.pw_gid)
    os.umask(0o027)
    os.chdir("/")
    become(who.pw_uid, who.pw_gid)
    words = command(TREE)
    os.execve(words[0], words, env)


if __name__ == "__main__":
    main()
