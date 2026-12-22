"""Find the dispatch runs a restart orphaned.

One process listing works on Linux and macOS: `ps -axo pid=,ppid=,command=`
prints a process id, a parent id and the command line, with no header. The
BSD `pgrep -a` of a Mac prints ids only and a Mac has no /proc, so neither
gives a parent id there.
"""
from __future__ import annotations

# The command name of the Claude Code runs, not a model.
PROCESS = "claude"
LIST_COMMAND = ["ps", "-axo", "pid=,ppid=,command="]


def orphaned_dispatch_pids(listing: str) -> list[str]:
    """Pids of dispatch `claude` runs whose parent is init (pid 1).

    A dispatch run has `--session-id` and no `--resume`; the resident pane
    uses `--resume` and is never listed. The bot's own command line is
    skipped."""
    found: list[str] = []
    for line in listing.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, ppid, cmd = parts
        if not (pid.isdigit() and ppid.isdigit()):
            continue
        if (PROCESS in cmd and "--session-id" in cmd and "ea-chat-bot" not in cmd
                and "--resume" not in cmd and ppid == "1"):
            found.append(pid)
    return found
