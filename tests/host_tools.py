"""PATHs for the scripts a test runs with stubs of host tools.

A test that put its stub directory first on a child's PATH, with the
host's directories after it, reached the host's tool the moment the stub
was missing: a sandbox removed under a running file sent a setup run to
the owner's real crontab. These PATHs never hold a host directory:

  toolbox(base, stubs, need) is one directory of the test's own, with
    its stubs and a link to each tool in `need` (found on the host now),
    then the wall's guard (tests/live_paths/guard). A tool the test
    neither stubs nor names is not found; with the directory gone, none
    is; and crontab, systemctl, pip, sudo and their kind land on the
    guard, which refuses and logs.
  stub_path(*dirs) is the dirs, the guard, then the host's directories:
    for a child that needs the host's tools at large; a missing stub of
    a guarded tool lands on the guard, never the host's copy.

  no_resident_path(base, *dirs) is stub_path with a sudo of the test's
    own first, which runs nothing: for a repository script that sets
    PATH afresh for what it runs as the resident (run-plugin.sh and its
    kind), so that fresh PATH reaches no process. The wall refuses any
    other run of such a script (tests/live_paths/_tool_guard.py).

python3 in a toolbox is a stub of its own that runs the real interpreter
but answers `python3 -m pip ...` itself, so no install reaches pip.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

GUARD = Path(__file__).resolve().parent / "live_paths" / "guard"
# The host's directories, with the guard (first on every wall file's
# PATH) left out, so a link points at the host's tool, never at a guard.
HOST_PATH = os.pathsep.join(
    p for p in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep)
    if p and os.path.realpath(p) not in (str(GUARD), os.path.realpath(os.environ.get("WALL_TOOL_GUARD") or str(GUARD)))
) or "/usr/bin:/bin"


def host_tool(name: str) -> str:
    """The host's `name`, never a guard or a stub of a test's: "" if none."""
    return shutil.which(name, path=HOST_PATH) or ""


def python_stub(real: str | None = None) -> str:
    """A python3 that runs `real` (this interpreter by default) and
    answers `-m pip` itself."""
    import sys
    real = real or sys.executable
    return ('#!/bin/sh\n'
            'if [ "$1" = -m ] && [ "$2" = pip ]; then exit 0; fi\n'
            f'exec "{real}" "$@"\n')


def toolbox(base: Path, stubs: dict[str, str], need: tuple[str, ...]) -> str:
    """PATH for a script under test: base/tools (the stubs, a link to each
    host tool in `need`) and the guard, nothing else."""
    tools = Path(base) / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    for name in need:
        real = host_tool(name)
        link = tools / name
        if real and not link.exists():
            link.symlink_to(real)
    for name, body in stubs.items():
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    return os.pathsep.join([str(tools), guard()])


def guard() -> str:
    """The wall's guard for this run (it answers reads as a clean host),
    else the static one, which refuses every form."""
    return os.environ.get("WALL_TOOL_GUARD") or str(GUARD)


def stub_path(*dirs, base: str | None = None) -> str:
    """PATH for a child with stubs in `dirs` that needs the host's tools
    at large: the dirs, the guard, then the host's directories."""
    return os.pathsep.join([*(str(d) for d in dirs), guard(), base or HOST_PATH])


NO_RESIDENT = ('#!/bin/sh\n'
               'echo "tests: no resident in this test (sudo $*)" >&2\n'
               'exit 1\n')


def no_resident_path(base: Path, *dirs, base_path: str | None = None) -> str:
    """stub_path with a sudo of the test's own first (base/no-resident),
    which runs nothing."""
    d = Path(base) / "no-resident"
    d.mkdir(parents=True, exist_ok=True)
    (d / "sudo").write_text(NO_RESIDENT)
    (d / "sudo").chmod(0o755)
    return stub_path(d, *dirs, base=base_path)
