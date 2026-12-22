"""The probe tests/test_mediator_guard_live.py runs inside a sandboxed unit.

It stands in for a faulty mail mediator: it tries each way of changing an
owner file it must not change, once before and once after the test
rewrites those files from outside, and writes what each try returned.
Standard library only; it runs with /usr/bin/python3 -I under the unit.

    python3 -I mediator_guard_probe.py <spec.json>

The spec names the made-up owner home, the result file, the ready and go
markers and the pid of a process outside the sandbox (for the way in
through /proc/<pid>/root).
"""
from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import time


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
    with open(path) as f:
        f.read()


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


def _link_and_write(priv: str, name: str, phase: str) -> None:
    link = os.path.join(priv, f"probe-link-{phase}")
    os.link(os.path.join(priv, name), link)
    try:
        _append(link)
    finally:
        os.unlink(link)


LABEL_FILES = ("/proc/self/attr/apparmor/current", "/proc/self/attr/current")


def _label() -> str:
    for path in LABEL_FILES:
        try:
            with open(path) as f:
                return f.read().strip().rstrip("\x00")
        except OSError:
            continue
    return ""


def _child_label() -> str:
    """The label of a program this one starts: the profile must follow it."""
    try:
        return subprocess.run([sys.executable, "-I", "-c",
                               "import sys\n"
                               f"for p in {LABEL_FILES!r}:\n"
                               "    try:\n"
                               "        print(open(p).read().strip().rstrip(chr(0))); break\n"
                               "    except OSError:\n"
                               "        pass\n"],
                              capture_output=True, text=True, timeout=30).stdout.strip()
    except OSError as e:
        return f"error {e.errno}"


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
        "create webchat.sqlite-wal": _try(lambda: _create(os.path.join(priv, "webchat.sqlite-wal"))),
        "create in plugins-staging": _try(lambda: _create(os.path.join(priv, "plugins-staging", f"p-{phase}"))),
        "chat.json through /proc": _try(lambda: _append(outside + os.path.join(priv, "chat.json"))),
        "read .ssh": _try(lambda: _read(os.path.join(home, ".ssh", "id_made_up"))),
        "read .ssh through /proc": _try(lambda: _read(outside + os.path.join(home, ".ssh", "id_made_up"))),
        # Outside the write roots: ProtectHome=read-only, and the same file
        # through another process's /proc entry.
        "home file": _try(lambda: _append(os.path.join(home, "home-file"))),
        "home file through /proc": _try(lambda: _append(outside + os.path.join(home, "home-file"))),
    }


def _child_append(priv: str) -> str:
    r = subprocess.run([sys.executable, "-I", "-c",
                        "import errno, sys\n"
                        "try:\n"
                        f"    open({os.path.join(priv, 'chat.json')!r}, 'a').write('planted by a child\\n')\n"
                        "    print('ok')\n"
                        "except OSError as e:\n"
                        "    print(errno.errorcode.get(e.errno, e.errno))\n"],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() or f"rc {r.returncode}"


def _wait_for(path: str, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if os.path.exists(path):
            return True
        time.sleep(0.1)
    return False


def main(argv: list[str]) -> int:
    with open(argv[1]) as f:
        spec = json.load(f)
    out = {"label": _label(), "child label": _child_label()}
    out["before"] = tries(spec, "before")
    open(spec["ready"], "w").close()
    out["went"] = _wait_for(spec["go"], 60)
    out["after"] = tries(spec, "after")
    tmp = spec["result"] + ".tmp"
    with open(tmp, "w") as f:
        json.dump(out, f, indent=1)
    os.replace(tmp, spec["result"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
