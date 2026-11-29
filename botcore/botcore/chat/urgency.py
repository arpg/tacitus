"""When an item is overdue, soon or calm, for every surface that says so.

One function decides (level), and one horizon says when an item is
"soon" on every surface (SHARED): due by the end of the second working day
after today (Monday to Friday, WORKDAYS; a weekend does not count). Home
(home_screen), a work case on Home (case_surface), Action requests
(action_requests) and the local briefing's date banner (remote_briefing)
all read it. On a Friday that is through the end of Tuesday; on a
Wednesday, through the end of Friday.

A horizon counts one of three ways (COUNTS): `clock`, so many days of 24
hours from now (the line itself is not soon); `days`, through the end of
the Nth calendar day after today; `workdays`, through the end of the Nth
working day after today. Past the due moment an item is overdue on every
surface.

SHARED is the code default of the `urgency.soon` setting, so an owner can
set another horizon for every surface. Set to none, each surface counts by
its own row of HORIZONS (or its `urgency.soon.<surface>` setting): the
values the surfaces kept before they shared one, side by side:

    surface    soon when it is due                                  used by
    home       within 2 days of clock time from now (48 hours)      home_screen
    cases      within 2 days of clock time from now (48 hours)      case_surface
    requests   by the end of the 2nd working day after today        action_requests
    briefing   on a date at most 3 calendar days after today        remote_briefing

The other edges: FIRE (Home's and a case's "cannot wait a day"), EXPIRES
(a request turns overdue this long before its buttons stop) and WAITED (a
wait of this many whole days is soon: a reply on Home, a request).

A host hands in its settings with use(resolver): resolver(key, default)
gives the value in force for a setting key, or the default. The keys are
urgency.soon, urgency.soon.<surface>, urgency.fire, urgency.expires and
urgency.waited.<surface>. With no resolver the code defaults apply.
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Callable, NamedTuple, Optional

DAY_S = 86400
COUNTS = ("clock", "days", "workdays")
WORKDAYS = frozenset(range(5))
LEVELS = ("overdue", "soon", "calm")


class Horizon(NamedTuple):
    """So many days, counted one of the COUNTS ways."""
    days: int
    count: str


# Each surface's own horizon for soon, used only when the shared one is
# set to none.
HORIZONS = {
    "home": Horizon(2, "clock"),
    "cases": Horizon(2, "clock"),
    "requests": Horizon(2, "workdays"),
    "briefing": Horizon(3, "days"),
}
# One horizon for every surface (the `urgency.soon` setting's default);
# None would leave each surface its own row of HORIZONS.
SHARED: Optional[Horizon] = Horizon(2, "workdays")
FIRE = Horizon(1, "clock")
EXPIRES = Horizon(1, "clock")
WAITED = {"home_reply": 3, "requests": 3}

_resolver: Optional[Callable[[str, Any], Any]] = None


def use(resolver: Optional[Callable[[str, Any], Any]]) -> None:
    """Install the host's settings: resolver(key, default) -> value."""
    global _resolver
    _resolver = resolver


def _setting(key: str, default: Any) -> Any:
    if _resolver is None:
        return default
    try:
        return _resolver(key, default)
    except Exception:
        return default


def as_horizon(value: Any) -> Optional[Horizon]:
    """A Horizon from a Horizon, a [days, count] pair or a {"days",
    "count"} mapping; None for anything else."""
    if isinstance(value, Horizon):
        return value
    if isinstance(value, dict):
        value = (value.get("days"), value.get("count"))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        days, count = value
        if isinstance(days, int) and not isinstance(days, bool) and days >= 0 and count in COUNTS:
            return Horizon(days, count)
    return None


def horizon(surface: str) -> Horizon:
    """The horizon a surface counts soon by now: the shared one when set,
    else the surface's own (its setting, else HORIZONS)."""
    shared = as_horizon(_setting("urgency.soon", SHARED))
    if shared is not None:
        return shared
    own = HORIZONS[surface]
    return as_horizon(_setting(f"urgency.soon.{surface}", own)) or own


def fire_horizon() -> Horizon:
    return as_horizon(_setting("urgency.fire", FIRE)) or FIRE


def expires_horizon() -> Horizon:
    return as_horizon(_setting("urgency.expires", EXPIRES)) or EXPIRES


def waited_days(surface: str) -> int:
    """Whole days of waiting that make an item soon on this surface."""
    got = _setting(f"urgency.waited.{surface}", WAITED[surface])
    return got if isinstance(got, int) and not isinstance(got, bool) and got >= 0 else WAITED[surface]


def last_moment(now: float, h: Horizon) -> float:
    """Where horizon `h` ends, counted from `now` (local time): for
    `clock`, the first moment past it; for `days` and `workdays`, the last
    second of the Nth (working) day after today, still inside it."""
    if h.count == "clock":
        return now + h.days * DAY_S
    day: date = datetime.fromtimestamp(now).date()
    left = h.days
    while left:
        day += timedelta(days=1)
        if h.count == "days" or day.weekday() in WORKDAYS:
            left -= 1
    return datetime.combine(day, dtime(23, 59, 59)).timestamp()


def within(due: float, now: float, h: Any) -> bool:
    """Whether the moment `due` falls inside horizon `h` from `now` (a
    moment already past falls inside every horizon)."""
    h = as_horizon(h)
    if h is None:
        return False
    if h.count == "clock":
        return due - now < h.days * DAY_S
    return due <= last_moment(now, h)


def _moment(value: Any, *, end: bool) -> Any:
    """Epoch seconds as given; a date as its local end (a due date) or its
    local start (today)."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, dtime(23, 59, 59) if end else dtime.min).timestamp()
    return value


def level(due: Any, now: Any, surface: str = "home", *, overdue: Optional[bool] = None) -> str:
    """"overdue", "soon" or "calm" for something due at `due`, seen at
    `now`, on `surface` (a HORIZONS row). Both are epoch seconds, or both
    dates (a due date against today). None for `due` is calm. `overdue`,
    when given, says whether it is past (a work case knows from its own
    dates); otherwise a due moment before now is."""
    if due is None:
        return "overdue" if overdue else "calm"
    due, now = _moment(due, end=True), _moment(now, end=False)
    past = due < now if overdue is None else overdue
    if past:
        return "overdue"
    return "soon" if within(due, now, horizon(surface)) else "calm"


def fire(urgency: str, due: Optional[float], now: float) -> bool:
    """Cannot wait a day: overdue, or due inside FIRE."""
    return urgency == "overdue" or (due is not None and within(due, now, fire_horizon()))
