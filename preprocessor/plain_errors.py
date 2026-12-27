"""An error that is a message for a person ends a process with that one line.

An exception class that sets `plain_line = True` is one a person can act on
from its text alone (an Outlook sign-in that has not happened yet, one that
Microsoft refused). install() makes such an exception, left uncaught, print
its message to stderr and exit with status 1; every other exception keeps
its traceback. The class may name another exit status (`exit_code`). A script
calls it first, before any import that can raise one; a second call changes
nothing.
"""
import sys


def install() -> None:
    previous = sys.excepthook
    if getattr(previous, "plain_errors", False):
        return

    def hook(kind, value, tb):
        if getattr(kind, "plain_line", False):
            print(value, file=sys.stderr)
            raise SystemExit(getattr(kind, "exit_code", 1))
        previous(kind, value, tb)

    hook.plain_errors = True
    sys.excepthook = hook
