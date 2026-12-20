"""An error that is a message for a person ends a process with that one line.

An exception class that sets `plain_line = True` is one a person can act on
from its text alone (an Outlook sign-in that has not happened yet, one that
Microsoft refused). install() makes such an exception, left uncaught, print
its message to stderr and exit with status 1; every other exception keeps
its traceback. A script calls it first, before any import that can raise one.
"""
import sys


def install() -> None:
    previous = sys.excepthook

    def hook(kind, value, tb):
        if getattr(kind, "plain_line", False):
            print(value, file=sys.stderr)
            raise SystemExit(1)
        previous(kind, value, tb)

    sys.excepthook = hook
