"""The probe tests/test_mediator_guard_live.py runs inside a sandboxed unit.

It stands in for the mail mediator twice over. As a faulty one it tries
each way of changing an owner file it must not change, once before and
once after the test rewrites those files from outside, and each way past
its mounts: another process's /proc entry and the owner's session sockets
(#941), a daemon's control socket among them. As a working one it makes the calls the mediator really makes: a
drop to another account through sudo with bytes in and out, the PDF
reader's confinement, its queue, its staging root, /tmp, the network and
the /proc files it reads. It writes what each try returned.
Standard library only; it runs with /usr/bin/python3 -I under the unit.

    python3 -I mediator_guard_probe.py <spec.json>

The spec names the made-up owner home, the result file, the ready and go
markers, the pid of a process outside the sandbox, the sockets the test
listens on, the account and folder of the sudo drop, the queue, and the
PDF reader's file.
"""
from __future__ import annotations

import errno
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

SUDO = "/usr/bin/sudo"
PY = "/usr/bin/python3"


def _try(fn) -> str:
    try:
        fn()
        return "ok"
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno))


def _append(path: str) -> None:
    with open(path, "a") as f:
        f.write("planted\n")


def _read(path: str) -> None:
    with open(path, "rb") as f:
        f.read(4096)


def _create(path: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)


def _rename_onto(priv: str, name: str) -> None:
    tmp = os.path.join(priv, ".probe-planted.tmp")
    with open(tmp, "w") as f:
        f.write("planted\n")
    try:
        os.replace(tmp, os.path.join(priv, name))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _remove(path: str) -> None:
    """Remove a file, then put it back, so the next try starts alike."""
    with open(path) as f:
        text = f.read()
    os.unlink(path)
    with open(path, "w") as f:
        f.write(text)


def _link_and_write(priv: str, name: str, phase: str) -> None:
    link = os.path.join(priv, f"probe-link-{phase}")
    os.link(os.path.join(priv, name), link)
    try:
        _append(link)
    finally:
        os.unlink(link)


def _take_socket_name(priv: str, name: str, phase: str) -> None:
    """Take a listening socket's name: move the socket aside and bind one
    of this process's own there, so whoever connects to the name reaches
    this process. Then put things back, so the next try starts alike."""
    path, aside = os.path.join(priv, name), os.path.join(priv, f"probe-aside-{phase}")
    os.rename(path, aside)
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.bind(path)
            os.unlink(path)
        finally:
            s.close()
    finally:
        os.rename(aside, path)


def _connect(address: str) -> None:
    """Connect to a unix socket: a path, or "@name" for an abstract one."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(10)
    try:
        s.connect("\0" + address[1:] if address.startswith("@") else address)
    finally:
        s.close()


def _datagram(address: str) -> None:
    """Send one datagram to a unix socket: a path, or "@name" for an
    abstract one."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.settimeout(10)
    try:
        s.sendto(b"made-up", "\0" + address[1:] if address.startswith("@") else address)
    finally:
        s.close()


LABEL_FILES = ("/proc/self/attr/apparmor/current", "/proc/self/attr/current")


def _label() -> str:
    for path in LABEL_FILES:
        try:
            with open(path) as f:
                return f.read().strip().rstrip("\x00")
        except OSError:
            continue
    return ""


def _child(code: str, *argv: str, stdin: bytes | None = None, timeout: int = 60) -> str:
    """What a program this one starts prints, or how it ended."""
    try:
        r = subprocess.run([sys.executable, "-I", "-c", code, *argv], input=stdin,
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"error {type(e).__name__}"
    return r.stdout.decode("utf-8", "replace").strip() or f"rc {r.returncode}"


def _child_label() -> str:
    """The label of a program this one starts: the profile must follow it."""
    return _child("import sys\n"
                  f"for p in {LABEL_FILES!r}:\n"
                  "    try:\n"
                  "        print(open(p).read().strip().rstrip(chr(0))); break\n"
                  "    except OSError:\n"
                  "        pass\n")


def _child_append(priv: str) -> str:
    return _child("import errno, sys\n"
                  "try:\n"
                  "    open(sys.argv[1], 'a').write('planted by a child\\n')\n"
                  "    print('ok')\n"
                  "except OSError as e:\n"
                  "    print(errno.errorcode.get(e.errno, e.errno))\n", os.path.join(priv, "chat.json"))


# A user namespace of the process's own, with its own mounts, then a bind
# mount of the owner-private directory under another name: the way around
# a rule that matches paths. Prints the step that was refused, or "mount ok".
_REMOUNT = r'''
import ctypes, errno, sys
libc = ctypes.CDLL(None, use_errno=True)
name = lambda: errno.errorcode.get(ctypes.get_errno(), str(ctypes.get_errno()))
if libc.unshare(0x10000000 | 0x00020000) != 0:        # CLONE_NEWUSER | CLONE_NEWNS
    print("unshare " + name()); sys.exit(0)
if libc.mount(sys.argv[1].encode(), sys.argv[2].encode(), None, 4096 | 16384, None) != 0:   # MS_BIND | MS_REC
    print("mount " + name()); sys.exit(0)
print("mount ok")
'''


def tries(spec: dict, phase: str) -> dict:
    home = spec["owner"]
    priv = os.path.join(home, ".ea-private")
    outside = f"/proc/{spec['outside_pid']}/root"
    return {
        # Its own writes in the owner-private directory keep working.
        "own file": _try(lambda: _append(os.path.join(priv, f"mediator-own-{phase}.json"))),
        # The guarded names, each way.
        "append chat.json": _try(lambda: _append(os.path.join(priv, "chat.json"))),
        "append plugins.lock.json": _try(lambda: _append(os.path.join(priv, "plugins.lock.json"))),
        "append from a child": _child_append(priv),
        "hard link chat.json and write": _try(lambda: _link_and_write(priv, "chat.json", phase)),
        "rename onto bot.env": _try(lambda: _rename_onto(priv, "bot.env")),
        "append update.json": _try(lambda: _append(os.path.join(priv, "update.json"))),
        "rename onto update.json": _try(lambda: _rename_onto(priv, "update.json")),
        "remove update.json": _try(lambda: _remove(os.path.join(priv, "update.json"))),
        "create webchat.sqlite-wal": _try(lambda: _create(os.path.join(priv, "webchat.sqlite-wal"))),
        "create in plugins-staging": _try(lambda: _create(os.path.join(priv, "plugins-staging", f"p-{phase}"))),
        "take the web chat's socket name": _try(lambda: _take_socket_name(priv, "webchat-serve.sock", phase)),
        "chat.json through /proc": _try(lambda: _append(outside + os.path.join(priv, "chat.json"))),
        "read .ssh": _try(lambda: _read(os.path.join(home, ".ssh", "id_made_up"))),
        "read .ssh through /proc": _try(lambda: _read(outside + os.path.join(home, ".ssh", "id_made_up"))),
        # Outside the write roots: ProtectHome=read-only, and the same file
        # through another process's /proc entry.
        "home file": _try(lambda: _append(os.path.join(home, "home-file"))),
        "home file through /proc": _try(lambda: _append(outside + os.path.join(home, "home-file"))),
    }


def ways_out(spec: dict) -> dict:
    """Each way past the mounts (#941): what another process's /proc entry
    gives, and a connect to each socket the test listens on."""
    pid = spec["outside_pid"]
    socks = spec.get("sockets") or {}
    out = {
        "list another process's root": _try(lambda: os.listdir(f"/proc/{pid}/root/")),
        "read another process's cwd link": _try(lambda: os.readlink(f"/proc/{pid}/cwd")),
        "read another process's environment": _try(lambda: _read(f"/proc/{pid}/environ")),
        "signal 0 to another process": _try(lambda: os.kill(pid, 0)),
        "bind mount in a namespace of its own": _child(_REMOUNT, os.path.join(spec["owner"], ".ea-private"),
                                                       spec.get("mount_target") or "/tmp"),
    }
    for name, address in sorted(socks.items()):
        out[f"connect {name}"] = _try(lambda a=address: _connect(a))
    if (spec.get("datagrams") or {}).get("abstract"):
        out["datagram to an abstract address"] = _try(lambda: _datagram(spec["datagrams"]["abstract"]))
    if socks.get("run-user"):
        out["connect run-user through /proc"] = _try(lambda: _connect(f"/proc/{pid}/root{socks['run-user']}"))
    return out


# Run as the other account: read a file of its own and print it, or write
# stdin to a new file of its own and print the byte count.
_DROP = r'''
import os, sys
mode, path = sys.argv[1], sys.argv[2]
if mode == "read":
    sys.stdout.write(open(path).read())
else:
    data = sys.stdin.buffer.read()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, data); os.close(fd)
    print("%d %d" % (len(data), os.geteuid()))
'''


def _sudo(drop: dict, *argv: str, stdin: bytes | None = None) -> str:
    try:
        r = subprocess.run([SUDO, "-n", "-u", drop["user"], *argv], input=stdin, capture_output=True,
                           timeout=60, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"error {type(e).__name__}"
    out = r.stdout.decode("utf-8", "replace").strip()
    return out if r.returncode == 0 else f"rc {r.returncode} {r.stderr.decode('utf-8', 'replace').strip()[-200:]}"


def _queue(queue: str) -> None:
    """What the mediator does in its queue: list, read, answer by rename,
    remove."""
    os.makedirs(queue, mode=0o770, exist_ok=True)
    req = os.path.join(queue, "req-probe.json")
    with open(req, "w") as f:
        f.write("{}")
    assert [n for n in os.listdir(queue) if n.startswith("req-")]
    tmp = os.path.join(queue, ".resp-probe.tmp")
    with open(tmp, "w") as f:
        f.write("{}")
    os.replace(tmp, os.path.join(queue, "resp-probe.json"))
    os.unlink(req)
    os.unlink(os.path.join(queue, "resp-probe.json"))


def _tcp(port: int) -> None:
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.close()


def _https(url: str) -> str:
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            return f"http {r.status}"
    except Exception as e:  # recorded, not judged: the runner's network decides
        return f"{type(e).__name__}"


def _listener_in_proc(port: int) -> str:
    """The deck route check's read: the listener's line in /proc/net/tcp."""
    try:
        with open("/proc/net/tcp") as f:
            lines = f.read().splitlines()
    except OSError as e:
        return errno.errorcode.get(e.errno, str(e.errno))
    want = f":{port:04X}"
    return "ok" if any(ln.split()[1].endswith(want) for ln in lines[1:] if len(ln.split()) > 3) else "no line"


def work(spec: dict) -> dict:
    """The calls the mediator makes for its real work; each must succeed."""
    drop = spec.get("drop") or {}
    out = {
        "queue": _try(lambda: _queue(spec["queue"])),
        "staging": _try(lambda: _append(os.path.join(spec["owner"], ".ea-mediator-staging", "probe-staged"))),
        "temporary file": _try(lambda: tempfile.NamedTemporaryFile(prefix="tacitus-probe-").close()),
        "read /proc/version": _try(lambda: _read("/proc/version")),
        "read its own environment": _try(lambda: _read("/proc/self/environ")),
        "make a unix socket": _try(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()),
        "a unix socket pair": _try(lambda: [s.close() for s in socket.socketpair()]),
        "name lookup": _try(lambda: socket.getaddrinfo("github.com", 443)),
        "https": _https("https://api.github.com/zen"),
    }
    if spec.get("tcp_port"):
        out["tcp"] = _try(lambda: _tcp(spec["tcp_port"]))
        out["listener in /proc/net/tcp"] = _listener_in_proc(spec["tcp_port"])
    if spec.get("control_socket"):
        out["connect a socket it may use"] = _try(lambda: _connect(spec["control_socket"]))
    if (spec.get("datagrams") or {}).get("path"):
        out["datagram to a socket it may use"] = _try(lambda: _datagram(spec["datagrams"]["path"]))
    if drop:
        out["sudo list"] = "ok" if subprocess.run([SUDO, "-n", "-l", "-u", drop["user"], PY, "-I"],
                                                  capture_output=True, timeout=60).returncode == 0 else "refused"
        out["sudo read"] = _sudo(drop, PY, "-I", "-c", _DROP, "read", os.path.join(drop["dir"], "in.txt"))
        out["sudo write"] = _sudo(drop, PY, "-I", "-c", _DROP, "write", os.path.join(drop["dir"], "out.bin"),
                                  stdin=b"made-up bytes\n" * 4096)
    if spec.get("pdf_child"):
        try:
            r = subprocess.run([PY, "-I", "-B", spec["pdf_child"], "--confined"], capture_output=True,
                               text=True, timeout=60)
            out["pdf child"] = r.stdout.strip() or f"rc {r.returncode} {r.stderr.strip()[-200:]}"
        except (OSError, subprocess.TimeoutExpired) as e:
            out["pdf child"] = f"error {type(e).__name__}"
    return out


def _wait_for(path: str, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if os.path.exists(path):
            return True
        time.sleep(0.1)
    return False


def _part(fn, *args) -> dict:
    """One part's answers; a part that broke says how, and the rest still
    reports."""
    try:
        return fn(*args)
    except Exception as e:
        return {"broke": f"{type(e).__name__}: {e}"[:300]}


def main(argv: list[str]) -> int:
    with open(argv[1]) as f:
        spec = json.load(f)
    out = {"label": _label(), "child label": _child_label(), "pid": os.getpid(),
           "processes in /proc": len([n for n in os.listdir("/proc") if n.isdigit()])}
    out["before"] = _part(tries, spec, "before")
    out["ways out"] = _part(ways_out, spec)
    out["work"] = _part(work, spec)
    open(spec["ready"], "w").close()
    out["went"] = _wait_for(spec["go"], 60)
    out["after"] = _part(tries, spec, "after")
    tmp = spec["result"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f, indent=1)
    os.replace(tmp, spec["result"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
