"""Whether a calendar event costs the user time, for every module that asks.

The solver (scheduling_engine) and the EA-Managed mirrors
(calendar_reconciler) read events in different shapes and give one answer.
"""

from __future__ import annotations


def costs_no_time(shown: str, response: str, *, own: bool = False) -> bool:
    """True for an event the user declined or that the calendar shows as
    free, at any length.

    `shown` is the calendar's mark: Graph's showAs, Google's transparency.
    `response` is the user's own answer, "" when there is none, and `own`
    says that the user organizes the event.

    An invite from someone else that the user accepted costs its time also
    when it shows as free: that mark is the organizer's (Google's "Show as:
    Available"), and the calendar keeps it on acceptance."""
    if response == "declined":
        return True
    return (str(shown or "").lower() in ("free", "transparent")
            and (own or response != "accepted"))
