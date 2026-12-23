"""first_process: a small first process for a service that is process 1.

A unit with a process list of its own (systemd's PrivatePIDs=,
deploy/mediator-sandbox.sh) starts its program as process 1 of that list.
The kernel gives process 1 every process whose parent ends first, and a
process nobody waits for stays in the process table as a zombie when it
ends. The service waits only for the children it starts (subprocess), and
it must keep doing so: a wait for any child would take the exit status of
its own children away from subprocess.

So the service does not stay process 1. `split()` forks: the child goes on
as the service, and this process stays as the first process and does three
things only. It waits for every process it is handed and so clears each
one that ends; it passes a stop signal on to the service; and it leaves
with the service's exit status when the service ends, which ends the
unit's process list with it.

    first_process.split()     # returns in the service; never in process 1

The kernel hands process 1 only the signals it has a handler for, so the
handlers that pass a stop on are in place before the fork: a stop that
comes while the fork is under way is kept and passed on once the service
exists. The service gets back the handlers it had.

Outside such a unit (any other process id) `split()` returns at once and
changes nothing.
"""
from __future__ import annotations

import os
import signal
import sys

# The signals a service manager or a person stops a service with.
PASSED_ON = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT)


def needed() -> bool:
    """Whether this process is process 1 of its process list."""
    return os.getpid() == 1


def exit_code(status: int) -> int:
    """The exit code that stands for a wait status: the child's own, or
    128 plus the signal that ended it, as a shell reports it."""
    code = os.waitstatus_to_exitcode(status)
    return code if code >= 0 else 128 - code


def wait_for(service: int) -> int:
    """Wait for every child of this process until `service` ends; its exit
    code. Each other child that ends meanwhile is one this process was
    handed, and the wait clears it."""
    while True:
        try:
            pid, status = os.wait()
        except ChildProcessError:
            return 1
        if pid == service:
            return exit_code(status)


def split(*, force: bool = False) -> None:
    """In process 1 (or with `force`, for a test that stands in for one):
    fork, return in the child, and stay here as the first process until
    the child ends. Anywhere else: return."""
    if not (force or needed()):
        return
    sys.stdout.flush()
    sys.stderr.flush()
    service, early = 0, []

    def pass_on(signum, _frame):
        if not service:
            early.append(signum)
            return
        try:
            os.kill(service, signum)
        except ProcessLookupError:
            pass
    before = {s: signal.signal(s, pass_on) for s in PASSED_ON}
    service = os.fork()
    if service == 0:
        # The service: its own handlers back, and a stop that came before
        # the fork is its to take as it takes any.
        for s, handler in before.items():
            signal.signal(s, handler)
        for s in early:
            os.kill(os.getpid(), s)
        return
    while early:
        pass_on(early.pop(0), None)
    os._exit(wait_for(service))
