#!/usr/bin/env python3
"""The addresses of a person in a Teams chat, by directory id, for the
keep rules (privacy_rules.chat_decision).

A keep rule needs an address. A Teams read can give a person's directory
object id and no address: the teams-dms owner plugin does for everyone,
Graph does for an author who has left the chat. Microsoft's list of the
people the owner works with (`/me/people`, permission People.Read) gives
the id beside the addresses, so this module joins the two on the exact id.

Proof. Only an equal id says who a person is, and only an entry Microsoft
marks as a user of the owner's organization counts, with an address and
with every address readable. A name is never proof. A guest, an outside
contact, an id with no entry, a person with two ids: no address, and the
chat stays held back.

Every known address counts. For a person the id proves, the answer is each
address of the entry and the sign-in name, plus each address the list has
under the same full name and each one the people store holds for the same
person. The last two can only hold a chat back, never open one: they are
added to an address that is known already.

The list is read with one request, kept in an owner-private file
(`teams-directory.json`, through owner_trust's checks) and used for
MAX_AGE_S. It is read again before that when a chat has an id it does not
hold, at most once in MISSING_EVERY_S, and a failed read is not tried
again for RETRY_S. An older file is never used: when the new read fails,
nobody is known. The file is written by this module alone, and only an
owner process reads it; in any other process nobody is known.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

try:
    from . import owner_trust as _ot
    from . import people as _people
    from . import privacy_rules as _pr
except ImportError:  # run from preprocessor/
    import owner_trust as _ot
    import people as _people
    import privacy_rules as _pr

FILE_NAME = "teams-directory.json"
VERSION = 1
MAX_AGE_S = 24 * 3600
MISSING_EVERY_S = 3600
RETRY_S = 15 * 60
# One request holds the whole list in practice; PAGES bounds a longer one.
PAGE_SIZE = 1000
PAGES = 5
TIMEOUT_S = 25
FIELDS = "id,displayName,scoredEmailAddresses,userPrincipalName,personType"

_ADDRESS = re.compile(r"[^\s@]+@[^\s@]+")


class ReadFailed(Exception):
    """The list was not read whole."""


def cache_path() -> Path:
    return _ot.private_dir() / FILE_NAME


def member_id(member: dict) -> str:
    """The directory id a Teams read gives for one person, '' when it gives
    none, one that is not a directory id, or two that differ."""
    given = {str(member.get(k)) for k in _people.TEAMS_ID_KEYS if member.get(k)}
    ids = {_people.ident("teams", v).partition(":")[2] for v in given}
    return ids.pop() if len(ids) == 1 else ""


# ── the list ──────────────────────────────────────────────────────────

def _fetch() -> list[dict]:
    """The owner's people list from Graph. One try: a chat read is waiting
    for it, and with no answer the chat is held back. Raises ReadFailed
    unless every page came."""
    try:
        from . import accounts
    except ImportError:
        import accounts
    graph = accounts.mail()
    if not hasattr(graph, "_http"):
        raise ReadFailed("this mailbox has no Microsoft people list")
    url, params = f"{graph.GRAPH_URL}/me/people", {"$top": PAGE_SIZE, "$select": FIELDS}
    out: list[dict] = []
    for _page in range(PAGES):
        resp = graph._http("GET", graph._check_endpoint(url), params=params, headers=graph._headers(),
                           timeout=TIMEOUT_S)
        if resp.status_code != 200:
            raise ReadFailed(f"HTTP {resp.status_code}")
        page = resp.json()
        rows = page.get("value") if isinstance(page, dict) else None
        if not isinstance(rows, list):
            raise ReadFailed("an answer with no list")
        out += [r for r in rows if isinstance(r, dict)]
        url, params = page.get("@odata.nextLink"), None
        if not url:
            return out
    raise ReadFailed(f"more than {PAGES} pages")


def _addresses(entry: dict) -> list[str] | None:
    """Every address of one entry, lower case, the sign-in name among them;
    None when one of them cannot be read."""
    scored = entry.get("scoredEmailAddresses") or []
    if not isinstance(scored, list):
        return None
    given = [a.get("address") if isinstance(a, dict) else None for a in scored]
    if entry.get("userPrincipalName"):
        given.append(entry["userPrincipalName"])
    out = [str(a or "").strip().lower() for a in given]
    return list(dict.fromkeys(out)) if all(_ADDRESS.fullmatch(a) for a in out) else None


def _parsed(rows: list[dict]) -> dict:
    """{"people": {id: {"name", "addresses"}}, "names": {name key:
    addresses}}: the organization's own users by id, and the addresses of
    every person in the list by full name."""
    people: dict = {}
    names: dict = {}
    refused = set()
    for e in rows:
        kind = e.get("personType") if isinstance(e.get("personType"), dict) else {}
        if kind.get("class") != "Person":
            continue
        key, addrs = _pr.name_key(str(e.get("displayName") or "")), _addresses(e)
        if key and addrs:
            names[key] = list(dict.fromkeys(names.get(key, []) + addrs))
        oid = _people.ident("teams", e.get("id")).partition(":")[2]
        if not oid:
            continue
        if kind.get("subclass") != "OrganizationUser" or not e.get("scoredEmailAddresses") or not addrs \
                or any("#ext#" in a for a in addrs) or oid in people:
            refused.add(oid)
            continue
        people[oid] = {"name": key, "addresses": addrs}
    return {"people": {i: p for i, p in people.items() if i not in refused}, "names": names}


# ── the owner's copy ──────────────────────────────────────────────────

def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _load() -> dict:
    """The kept file; {} when there is none or its shape is not this
    module's. Raises when it fails the owner checks."""
    try:
        doc = json.loads(_ot.read_owner_file(cache_path()).decode("utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        return {}
    if not isinstance(doc, dict) or doc.get("version") != VERSION:
        return {}
    people, names = doc.get("people"), doc.get("names")
    if not isinstance(people, dict) or not isinstance(names, dict) \
            or not all(isinstance(p, dict) and isinstance(p.get("name"), str) and _strings(p.get("addresses"))
                       and p["addresses"] for p in people.values()) \
            or not all(_strings(a) for a in names.values()):
        return {}
    return doc


def _since(doc: dict, key: str, now: float) -> float:
    """Seconds since the time under `key`; endless when there is none or it
    lies ahead of the clock."""
    at = doc.get(key)
    if not isinstance(at, (int, float)) or isinstance(at, bool) or at > now:
        return float("inf")
    return now - at


def _current(wanted: set[str], now: float) -> dict:
    """The list to use now, read again when `wanted` (the ids of people
    with no address) needs it; {} when there is none inside its age."""
    doc = _load()
    fresh = _since(doc, "read_at", now) < MAX_AGE_S
    missing = wanted - set(doc.get("people") or {}) if fresh else wanted
    due = bool(missing) and _since(doc, "tried_at", now) >= RETRY_S \
        and (not fresh or _since(doc, "read_at", now) >= MISSING_EVERY_S)
    if due:
        try:
            doc = {"version": VERSION, "read_at": now, "tried_at": now, **_parsed(_fetch())}
            fresh = True
        except Exception as e:
            print(f"teams_directory: the people list was not read: {type(e).__name__}", file=sys.stderr)
            doc = {"version": VERSION, "read_at": 0, "people": {}, "names": {}, **doc, "tried_at": now}
        _ot.write_owner_file(cache_path(), json.dumps(doc, sort_keys=True) + "\n")
    return doc if fresh else {}


# ── the lookup ────────────────────────────────────────────────────────

class Book:
    """book(member, address) is every known address of one person in a
    chat, the one the chat gives first, or [] when the person cannot be
    checked."""

    def __init__(self, doc: dict | None = None, store: bool = False):
        self._people = (doc or {}).get("people") or {}
        self._names = (doc or {}).get("names") or {}
        self._store = store

    def _stored(self, oid: str, addrs: list[str]) -> list[str]:
        """The addresses the people store holds for the same person."""
        out: list[str] = []
        with _people.reader() as conn:
            if conn is None:
                return out
            for kind, value in [("teams", oid)] + [("mail", a) for a in addrs]:
                person = _people.person_for(kind, value, conn=conn) if value else None
                if person:
                    out += [i.partition(":")[2] for i in _people.identifiers_of(person, conn=conn)
                            if i.startswith("mail:")]
        return out

    def __call__(self, member: dict, address: str = "") -> list[str]:
        oid = member_id(member)
        entry = self._people.get(oid) or {}
        addrs = ([address] if address else []) + (entry.get("addresses") or [])
        if not addrs:
            return []
        keys = {entry.get("name"), _pr.name_key(str(member.get("displayName") or ""))} - {None, ""}
        for key in sorted(keys):
            addrs = addrs + (self._names.get(key) or [])
        if self._store:
            addrs = addrs + self._stored(oid, addrs)
        return list(dict.fromkeys(addrs))


def book(members: list[dict], *, now: float | None = None) -> Book:
    """The Book for these people of the chats at hand: `members` are those
    the chats give no address for, and only an id among them starts a read
    of the list. An empty Book, which knows only the addresses the chats
    give, in a process that is not the owner's."""
    if not _people.owner_process():
        return Book()
    now = time.time() if now is None else now
    wanted = {i for i in map(member_id, members) if i}
    try:
        doc = _current(wanted, now)
    except Exception as e:
        print(f"teams_directory: no directory for the Teams chats: {type(e).__name__}", file=sys.stderr)
        doc = {}
    return Book(doc, store=True)
