"""The Google calendar backend of the accounts seam (accounts.py): intake's
calendar view from one Google account, for an install with no Microsoft
account.

    import accounts
    cal = accounts.calendar()   # a GoogleCalendarBackend when calendar.backend is "google"

Google calendars already count toward free time on every install: the
accounts in scheduling-preferences.json are read by google_calendar_client
(get_all_events) and merged into the availability intake computes and the
solver reads. This backend reuses that client's token handling and the same
events.list read for the calendar view intake lists (the briefing's
calendar), which on Outlook comes from Graph's calendarView. When the same
account is also in scheduling-preferences.json its events reach the free
time twice, which changes no free slot.

Each event is a dict in the shape of a Graph calendarView event (UTC times):

    id              id
    subject         summary ("" when there is none)
    start, end      {"dateTime": "YYYY-MM-DDTHH:MM:SS.0000000", "timeZone": "UTC"};
                    an all-day event starts at 00:00 of its date and ends
                    at 00:00 of its end date
    isAllDay        the event has dates, not times
    showAs          "free" for a transparent event, "tentative" for a
                    tentative event or one the account answered maybe,
                    else "busy"
    attendees       [{"emailAddress": {"address", "name"}, "type":
                    "optional" or "required", "status": {"response"}}]
    organizer       {"emailAddress": {"address", "name"}}
    location        {"displayName"}
    responseStatus  {"response"}: the account's own answer (accepted,
                    declined, tentativelyAccepted, none), and "organizer"
                    for its own event unless it declined or answered maybe
    type            "occurrence" for an instance of a series, else
                    "singleInstance"
    seriesMasterId  recurringEventId, or None
    categories      [] (Google events have no categories)
    isOrganizer     the account organises it

Cancelled instances are left out. get_working_hours() returns {}: working
hours live on the EA-Managed calendar as `wh` events, which the availability
model reads on every backend.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

RESPONSES = {"accepted": "accepted", "declined": "declined",
             "tentative": "tentativelyAccepted", "needsAction": "none"}
PAGE_SIZE = 250


def _gcal():
    try:
        import google_calendar_client
    except ModuleNotFoundError as e:
        if e.name != "google_calendar_client":
            raise
        from preprocessor import google_calendar_client
    return google_calendar_client


def _utc(value: str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000")


def _when(raw: dict) -> dict:
    if raw.get("dateTime"):
        return {"dateTime": _utc(raw["dateTime"]), "timeZone": "UTC"}
    return {"dateTime": f"{raw.get('date', '')}T00:00:00.0000000", "timeZone": "UTC"}


def _person(p: dict) -> dict:
    addr = str(p.get("email") or "")
    return {"emailAddress": {"address": addr, "name": str(p.get("displayName") or addr)}}


def to_event(item: dict) -> dict:
    """One Google event (events.list, singleEvents) in Graph's calendarView
    shape (the map above)."""
    org = item.get("organizer") or {}
    me = next((a for a in item.get("attendees") or [] if a.get("self")), None)
    mine = RESPONSES.get((me or {}).get("responseStatus", ""), "none")
    own = org.get("self") is True
    if item.get("transparency") == "transparent":
        show = "free"
    elif item.get("status") == "tentative" or mine == "tentativelyAccepted":
        show = "tentative"
    else:
        show = "busy"
    return {
        "id": item.get("id", ""),
        "subject": item.get("summary", "") or "",
        "start": _when(item.get("start") or {}),
        "end": _when(item.get("end") or {}),
        "isAllDay": "date" in (item.get("start") or {}) and "dateTime" not in (item.get("start") or {}),
        "showAs": show,
        "attendees": [{**_person(a), "type": "optional" if a.get("optional") else "required",
                       "status": {"response": RESPONSES.get(a.get("responseStatus", ""), "none")}}
                      for a in item.get("attendees") or []],
        "organizer": _person(org),
        "location": {"displayName": item.get("location", "") or ""},
        "responseStatus": {"response": "organizer" if own and mine in ("none", "accepted") else mine},
        "type": "occurrence" if item.get("recurringEventId") else "singleInstance",
        "seriesMasterId": item.get("recurringEventId") or None,
        "categories": [],
        "isOrganizer": own,
    }


class GoogleCalendarBackend:
    """The calendar contract over one Google account's primary calendar.
    The service is built on the first call through google_calendar_client;
    `service` hands one in (the tests' recorded answers)."""

    def __init__(self, account: str, service=None):
        self.account = (account or "").strip().lower()
        self._service = service

    def __repr__(self) -> str:
        return f"GoogleCalendarBackend({self.account!r})"

    def _svc(self):
        if self._service is None:
            if not self.account:
                raise RuntimeError("calendar.backend is google but no Google account is named; "
                                   "run: python3 preprocessor/accounts.py set --mail <backend> "
                                   "--calendar google --calendar-account <address>")
            service = _gcal()._build_service(self.account)
            if service is None:
                raise RuntimeError(f"no Google Calendar sign-in for {self.account}; run: python3 "
                                   f"preprocessor/google_calendar_client.py --setup")
            self._service = service
        return self._service

    def get_calendar_view(self, start=None, end=None, days_ahead: int = 14) -> list:
        start = start or datetime.now(timezone.utc)
        end = end or start + timedelta(days=days_ahead)
        items, token = [], None
        while True:
            kw = {"calendarId": "primary", "timeMin": start.isoformat(), "timeMax": end.isoformat(),
                  "singleEvents": True, "orderBy": "startTime", "maxResults": PAGE_SIZE}
            if token:
                kw["pageToken"] = token
            resp = self._svc().events().list(**kw).execute()
            items += resp.get("items") or []
            token = resp.get("nextPageToken")
            if not token:
                break
        events = [to_event(i) for i in items if i.get("status") != "cancelled"]
        events.sort(key=lambda e: e["start"]["dateTime"])
        return events

    def get_working_hours(self) -> dict:
        return {}

    def failure_line(self, exc) -> None:
        """No plain line for a Google error: the solver's verb runner
        raises it as it is (graph_client.failure_line's answer for an error
        that is not Graph's)."""
        return None

    def is_ea_hold(self, event: dict) -> tuple:
        """EA holds are Outlook events; on Google the EA's holds live on
        the EA-Managed calendar, which the solver reads apart."""
        return False, "not an Outlook event"
