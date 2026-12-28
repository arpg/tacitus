"""The guests of an event on one of the user's Google calendars: the staged
addresses read one way by the bot (the card, the press) and by
google_calendar_client (the write), and the key that binds a press's
one-time token to exactly those guests.

Standard library only: the bot imports it without the Google packages.
"""
import hashlib
import json
import re

_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def addresses(value) -> list:
    """A staged guest field (a list or a comma-separated string) as its
    non-empty entries, in order."""
    items = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    return [str(a).strip() for a in items if str(a).strip()]


def bad_entry(required, optional="") -> str:
    """The first entry that is not one plain email address, or "". A name
    with no address is never guessed."""
    return next((a for a in addresses(required) + addresses(optional)
                 if not _ADDRESS.fullmatch(a)), "")


def guest_list(required, optional="") -> list:
    """Google attendees for a new event: each address once, optional where
    `optional` names it (graph_client.attendee_list for Outlook)."""
    opt = {a.lower() for a in addresses(optional)}
    out: dict = {}
    for a in addresses(required) + addresses(optional):
        out.setdefault(a.lower(), {"email": a, **({"optional": True} if a.lower() in opt else {})})
    return list(out.values())


def is_kept(entry: dict) -> bool:
    """A Google attendee entry no staged list removes: a room, the
    calendar's own entry, or the organizer's."""
    return bool(entry.get("resource") or entry.get("self") or entry.get("organizer"))


def merged(current: list, required, optional="") -> list:
    """The whole guest list a change leaves on a Google event, which a patch
    replaces outright. The staged lists mean what they mean on Outlook
    (graph_client.update_event): `required` replaces the people, `optional`
    alone keeps everyone, and an optional guest who stays is optional. A
    guest who stays keeps their whole entry, so their answer stands, and
    the is_kept entries stay."""
    kept = [a for a in current if is_kept(a)]
    held = {str(a.get("email") or "").lower() for a in kept}
    people = {str(a.get("email") or "").lower(): a for a in current if not is_kept(a)}
    names = addresses(required) or [a.get("email") or "" for a in people.values()]
    out = []
    for new in guest_list(names, optional):
        key = new["email"].lower()
        if key in held:
            continue
        old = people.get(key)
        out.append({**old, **new, "email": old["email"]} if old else new)
    return kept + out


def confirm_key(account: str, ident: str, required="", optional="") -> str:
    """What a Google calendar button's token is bound to: the account and
    the title (create) or the event id (update, delete), and, when the
    event or the change names guests, a digest of exactly those guests."""
    key = f"{account}:{ident}"
    guests = guest_list(required, optional)
    if not guests:
        return key
    named = sorted((g["email"].lower(), bool(g.get("optional"))) for g in guests)
    digest = hashlib.sha256(json.dumps(named).encode()).hexdigest()
    return f"guests:{digest}:{key}"
