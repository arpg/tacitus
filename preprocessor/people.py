#!/usr/bin/env python3
"""People: one identity per person, read-only and in shadow
(docs/ARCHITECTURE.md, "People: the shadow").

The first step of the people store, the second core store beside the
ledger. Nothing here writes a source, changes a prompt or shows the owner
anything. It reads every place an address or a Teams identity lives,
builds the identity graph by fixed rules, counts it, and behind a switch
that is off by default logs salted hashes of what the store would link
and propose. Owner process only: several sources are owner-private, and a
process that is not the owner's is refused in plain words.

Identifiers (ident): `mail:<address>`, lowercased, with spaces and angle
brackets trimmed, valid by the address pattern privacy_rules uses; and
`teams:<object id>`, a directory object id (a GUID, bare or in the
`8:orgid:<guid>` form). A name is never a key: a name form is an
attribute, compared only through privacy_rules.name_key.

Sources (read_sources), each behind its own guard, so a missing one is
skipped and counted:
  ledger            every row's sender (from_email, from_name)
  briefs            the thread brief on a row: each message's sender, and
                    the names the local model's record gives (names only)
  people_table      the project store's people: address, name, aliases
                    (an address in the aliases is a lane's word, C3)
  project_people    the addresses linked to projects
  project_messages  the senders of mail filed to projects
  cases             a work case's counterpart, its name and aliases
  style             the style store's keys and display names
  self              the owner's own addresses (both profile readers)  [owner]
  engaged           the addresses the owner wrote to                  [owner]
  records           the mail records' sender, sender name and
                    participants (no other field is read)             [owner]
  teams             the Teams read in the briefing data: a chat
                    partner's address, name and object id when given  [owner]
read_sources(owner=False) leaves the sources marked [owner] unread.

The graph (graph). Code links on proof only:
  P1    the same identifier after normalizing: one node
  P2    one object that carries a Teams identity and an address together
  self  the owner's own addresses: one person of kind `self`
Everything else is a proposal between two whole persons:
  C1    the same full name (name_key: two or more words) on two persons
        with an address
  C2    the same local part on two hosts under one registrable domain
        (outbound_review.registrable)
  C3    an address a lane wrote into an alias, beside the address it is
        an alias of
  C5    a Teams display name equal to a name of exactly one person with
        an address, with no proof
Never, not even a proposal: a one-word name; the same local part at
unrelated domains (both counted); a chain: a proposal joins two persons
that its own rule joins, never a person and a neighbour's neighbour.

Kinds: `self` (the owner), `service` (an office or a system), `person`.
A person is `service` by structure: every identifier is an address whose
local part is role-shaped, and no name form of it is a full name. A local
part is role-shaped when its first word is one of the office and system
words the people census counted (issue #405; ROLE_WORDS, not extended), or
when the same local part recurs at ROLE_RECUR_DOMAINS or more unrelated
registrable domains (a mailbox name many organizations share).

The shadow: with `"people": "shadow"` in the private remote-llm.json (off
by default; `remote_llm.py set people shadow`), the local briefing run
(remote_briefing.run, not a dry run) starts `people.py shadow` in a
process of its own (spawn_shadow), so the run never waits. At most once a
day and within SHADOW_BUDGET_S it reads the sources and appends to
`<private dir>/people/shadow.jsonl`, salted hashes (salt in `.salt`
there, 0600) and counts only, once per code and key a day:
  would_link:<P2|self>        a link by proof
  would_propose:<C1|C2|C3|C5> a proposal, by rule
  new_ident                   an identifier the last run did not see
  proposal_gone:<rule>        a proposal the last run made, gone now
  link_gone:<rule>            a link the last run made, gone now
  baseline                    the first run: nothing to compare with
  sources_changed             other sources were read than last time
                              (one missing or failing): nothing compared
  census                      the day's counts (census())
  incomplete                  the reads ran out of time; nothing compared
  failed                      the run failed (the key is the error's kind)
`shadow-state.json` there keeps the last run's hashed sets.

    people.py census [--json]           counts only, never a name or address
    people.py shadow                    one shadow run now (once a day at most)
    people.py report [--days 7] [--json]   the shadow's counts
    people.py directory-probe [--json]  which directory reads the sign-in allows
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable, TypedDict

try:
    from . import ledger as _led
    from . import owner_trust as _ot
    from . import privacy_rules as _pr
except ImportError:  # run from preprocessor/
    import ledger as _led
    import owner_trust as _ot
    import privacy_rules as _pr

KINDS = ("mail", "teams")
SOURCES = ("ledger", "briefs", "people_table", "project_people", "project_messages", "cases",
           "style", "self", "engaged", "records", "teams")
OWNER_SOURCES = ("self", "engaged", "records", "teams")
LEDGER_SOURCES = ("ledger", "briefs", "people_table", "project_people", "project_messages", "cases")
# Whose word a sighting is (people design, section 1.3).
SRCS = ("owner", "header", "assistant", "model", "code")
LINK_RULES = ("P2", "self")
PROPOSAL_RULES = ("C1", "C2", "C3", "C5")
PERSON_KINDS = ("person", "self", "service")
# The office and system words the people census counted (issue #405: 56
# addresses looked like an office or a system). Not extended: the other half of the rule
# is structure (ROLE_RECUR_DOMAINS).
ROLE_WORDS = re.compile(r"^(no-?reply|do-?not-?reply|noreply|notifications?|info|admin|help|support|office"
                        r"|mailer|calendar|alerts?|news|team|hello|contact|service|services|system|bounce"
                        r"|postmaster|webmaster)\b")
ROLE_RECUR_DOMAINS = 3
# The same local part at unrelated domains is counted from this length on
# (shorter ones collide by chance), never proposed.
LOCAL_PART_COUNT_MIN = 6
# The keys a Teams read may carry a chat partner's object id under: the
# Graph member's `userId`, the owner plugin's `mri_oid`.
TEAMS_ID_KEYS = ("userId", "user_id", "oid", "mri_oid")
RECORDS_CHECK_EVERY = 2000

SHADOW_DIR = "people"
SHADOW_FILE = "shadow.jsonl"
STATE_FILE = "shadow-state.json"
SALT_FILE = ".salt"
SHADOW_LINE_KEYS = ("day", "at", "code", "key", "counts")
SHADOW_TAIL_BYTES = 512 * 1024
SHADOW_BUDGET_S = 30.0
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MRI = re.compile(r"8:orgid:(.+)")

REFUSAL = ("Only the owner's own processes read the people sources: the ledger's senders, the "
           "private mail records and the list of people he wrote to. This process is not the "
           "owner's, so nothing was read.")


class NotOwner(PermissionError):
    """A process that is not the owner's asked for the owner's sources."""


# ── the words for organizations and roles (not built yet) ────────────
# The owner chose the W3C Organization Ontology (ORG,
# https://www.w3.org/TR/vocab-org/) as the model of a person's place in an
# organization. Later steps store these; nothing here builds them. Each
# field names its ORG term (W3C OWL-Time for the interval). Every record
# also carries Tacitus's own provenance, as every fact does: `src` (who
# wrote it: owner, header for a directory read, assistant, model, code)
# and `at` (when).
#
# A directory read arrives in Microsoft Graph's user fields or in SCIM's
# (RFC 7643) user and enterprise-user fields. Where each lands:
#   Graph user companyName, SCIM enterprise organization
#       -> Organization.name (org:Organization)
#   Graph user department, SCIM enterprise department
#       -> OrganizationalUnit.name (org:OrganizationalUnit, org:unitOf the
#          Organization)
#   Graph user jobTitle, SCIM user title
#       -> Role.name of the Post the person holds (org:Post, org:role,
#          org:heldBy)
#   Graph user manager, SCIM enterprise manager.value
#       -> ReportsTo from the person (or the Post) to the manager's
#          (org:reportsTo)
#
# `level` is not an ORG term and no directory field carries it: it is
# Tacitus's own plain attribute of a Role or a Post, the rank that policy
# keys on ("never act on your own with this level"). Only the owner or a
# directory read sets it (src owner or header), never a model or a lane.

class Organization(TypedDict, total=False):
    """org:Organization: a university, a company, an agency."""
    id: str
    name: str                    # skos:prefLabel
    src: str
    at: str


class OrganizationalUnit(TypedDict, total=False):
    """org:OrganizationalUnit: a department, school or office that is part
    of an organization."""
    id: str
    name: str                    # skos:prefLabel
    unit_of: str                 # org:unitOf: the Organization or unit it is part of
    src: str
    at: str


class Role(TypedDict, total=False):
    """org:Role: the part a member plays (dean, program officer, student)."""
    id: str
    name: str                    # skos:prefLabel
    level: str                   # not an ORG term: the owner's rank for policy (see above)
    src: str
    at: str


class Interval(TypedDict, total=False):
    """time:Interval, the value of org:memberDuring."""
    start: str                   # time:hasBeginning
    end: str                     # time:hasEnd


class Membership(TypedDict, total=False):
    """org:Membership: a person's membership of an organization or a unit,
    in a role, over a time."""
    id: str
    member: str                  # org:member: the person id
    organization: str            # org:organization: an Organization or OrganizationalUnit id
    role: str                    # org:role: a Role id
    member_during: Interval      # org:memberDuring
    src: str
    at: str


class Post(TypedDict, total=False):
    """org:Post: a position in an organization that exists apart from who
    holds it (the chair of a department)."""
    id: str
    post_in: str                 # org:postIn: the Organization or unit
    role: str                    # org:role: a Role id
    held_by: str                 # org:heldBy: the person id (org:holds, read the other way)
    reports_to: str              # org:reportsTo: another Post id
    level: str                   # not an ORG term: the owner's rank for policy (see above)
    src: str
    at: str


class ReportsTo(TypedDict, total=False):
    """org:reportsTo between two people or two posts, as a directory's
    manager field gives it."""
    subject: str                 # the person or Post id that reports
    reports_to: str              # the person or Post id reported to
    src: str
    at: str


# ── identifiers ──────────────────────────────────────────────────────

def ident(kind: str, value) -> str:
    """The identifier for `value`: `mail:<address>` or `teams:<object id>`,
    '' when the value is not one. A name is never a key: kind `name`
    raises ValueError."""
    k = str(kind or "").strip().lower()
    if k not in KINDS:
        if k == "name":
            raise ValueError("a name is never a key: compare names with privacy_rules.name_key")
        raise ValueError(f"no identifier kind {kind!r}; the kinds are {', '.join(KINDS)}")
    v = str(value or "").strip()
    if k == "mail":
        v = v.lstrip("<").rstrip(">").strip().lower()
        return f"mail:{v}" if _pr._ADDR.fullmatch(v) else ""
    v = v.lower()
    m = _MRI.fullmatch(v)
    if m:
        v = m.group(1)
    return f"teams:{v}" if _GUID.fullmatch(v) else ""


def _mail(value) -> str:
    return ident("mail", value)


def _split(i: str) -> tuple[str, str]:
    kind, _, value = i.partition(":")
    return kind, value


def _local_host(i: str) -> tuple[str, str]:
    local, _, host = _split(i)[1].rpartition("@")
    return local, host


def _registrable(host: str) -> str:
    try:
        from . import outbound_review as _ob
    except ImportError:
        import outbound_review as _ob
    return _ob.registrable(host)


def _one_word(name: str) -> str:
    """A grouping key for a name form name_key turns down that still has
    letters (a one-word name), '' otherwise. Counted, never proposed."""
    if _pr.name_key(name) or not re.search(r"[^\W\d_]", name or ""):
        return ""
    return " ".join(str(name).lower().split())


# ── the sources ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class Sighting:
    """One identifier (or one name with none) as a source holds it."""
    ident: str                   # mail:<address> | teams:<id> | '' for a name with no identifier
    name: str = ""               # a name form as written; an attribute, never a key
    source: str = ""             # SOURCES
    src: str = ""                # SRCS: whose word it is
    seen: str = ""               # when the source last saw it (ISO), or ''
    also: str = ""               # a second identifier the same object carries (P2's proof)
    alias_of: str = ""           # the identifier a lane wrote this one beside (C3)


@dataclass
class Sources:
    """What read_sources found. `raw` ({source: {as written: identifier}})
    and `row_senders` (core rows per sender) hold addresses and stay in
    memory; nothing writes them."""
    sightings: list
    status: dict
    rows: dict = field(default_factory=dict)
    row_senders: Counter = field(default_factory=Counter)
    raw: dict = field(default_factory=dict)
    invalid: Counter = field(default_factory=Counter)
    self_readers: dict = field(default_factory=dict)
    complete: bool = True


class _Missing(Exception):
    """The source does not exist on this install."""


class _NoTime(Exception):
    """The reads ran past their deadline."""


class _Collector:
    """The sightings so far, one per identifier, name form, source, src and
    pointer, with the latest `seen`."""

    def __init__(self):
        self.seen: dict[tuple, Sighting] = {}
        self.raw: dict[str, dict] = defaultdict(dict)
        self.invalid: Counter = Counter()

    def add(self, source: str, src: str, raw="", *, name: str = "", seen: str = "", also: str = "",
            alias_of: str = "", kind: str = "mail") -> str:
        """One sighting of `raw` (an address or an object id), or of a name
        alone when `raw` is empty and `name` is given. Returns the identifier."""
        name = str(name or "").strip()
        i = ""
        if raw not in (None, ""):
            i = ident(kind, raw)
            if not i:
                self.invalid[source] += 1
                return ""
            self.raw[source][str(raw).strip()] = i
        elif not name:
            return ""
        key = (i, name, source, src, also, alias_of)
        prev = self.seen.get(key)
        seen = str(seen or "")
        if prev is None or seen > prev.seen:
            self.seen[key] = Sighting(i, name, source, src, seen, also, alias_of)
        return i

    def drop(self, source: str) -> None:
        """Forget what a source added before it failed: a failed source
        counts as unread, never half read."""
        self.seen = {k: v for k, v in self.seen.items() if k[2] != source}
        self.raw.pop(source, None)
        self.invalid.pop(source, None)


def _ro(path) -> sqlite3.Connection:
    """A read-only connection (ledger.guarded_connect: the owner checks in
    an owner process, `mode=ro` in every process) that refuses writes."""
    if not Path(path).exists():
        raise _Missing()
    conn = _led.guarded_connect(path, read_only=True)
    conn.execute("PRAGMA query_only=1")
    return conn


def _rows(conn, sql: str):
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e) or "no such column" in str(e):
            raise _Missing() from None
        raise


def _read_ledger(conn, c: _Collector, out: Sources) -> None:
    core_with = core_without = not_addr = 0
    for fe, fn, source, at in _rows(conn, "SELECT from_email, from_name, source, "
                                          "COALESCE(date_identified, created_at, '') FROM ledger"):
        core = not (source or "").strip()
        raw = (fe or "").strip()
        i = c.add("ledger", "header", raw, name=fn or "", seen=at) if raw else ""
        if raw and not i:
            not_addr += 1
        if core and i:
            core_with += 1
            out.row_senders[i] += 1
        elif core:
            core_without += 1
    out.rows.update(core_with_address=core_with, core_without_address=core_without, not_an_address=not_addr)


def _read_briefs(conn, c: _Collector) -> None:
    for (meta,) in _rows(conn, "SELECT metadata FROM ledger WHERE metadata LIKE '%thread_brief%'"):
        try:
            tb = (json.loads(meta or "{}") or {}).get("thread_brief")
        except (ValueError, AttributeError):
            continue
        if not isinstance(tb, dict):
            continue
        for m in tb.get("messages") or []:
            if isinstance(m, dict) and m.get("from"):
                c.add("briefs", "header", m.get("from"), seen=m.get("received") or "")
        for p in tb.get("people") or []:
            if isinstance(p, dict) and isinstance(p.get("name"), str):
                c.add("briefs", "model", name=p["name"])


def _read_people_table(conn, c: _Collector) -> None:
    for email, name, aliases, at in _rows(conn, "SELECT email, name, aliases, updated_at FROM people"):
        i = c.add("people_table", "assistant", email or "", name=name or "", seen=at or "")
        if not i:
            continue
        for piece in re.split(r"[,;]", aliases or ""):
            piece = piece.strip()
            if "@" in piece:
                for a in _pr._ADDR.findall(piece):
                    if _mail(a) != i:
                        c.add("people_table", "assistant", a, alias_of=i)
            elif piece:
                c.add("people_table", "assistant", email, name=piece, seen=at or "")


def _read_project_people(conn, c: _Collector) -> None:
    for (email,) in _rows(conn, "SELECT DISTINCT email FROM project_people"):
        c.add("project_people", "assistant", email or "")


def _read_project_messages(conn, c: _Collector) -> None:
    for fe, at in _rows(conn, "SELECT from_email, received FROM project_messages"):
        if fe:
            c.add("project_messages", "header", fe, seen=at or "")


def _read_cases(conn, c: _Collector) -> None:
    for email, name, aliases in _rows(conn, "SELECT counterpart_email, counterpart_name, aliases FROM cases"):
        i = c.add("cases", "assistant", email or "", name=name or "") if email else ""
        if not i and name:
            c.add("cases", "model", name=name)
        try:
            al = json.loads(aliases or "[]")
        except ValueError:
            al = []
        for a in al if isinstance(al, list) else []:
            a = str(a or "").strip()
            if "@" in a and i and _mail(a) != i:
                c.add("cases", "assistant", a, alias_of=i)
            elif a and "@" not in a and i:
                c.add("cases", "model", email, name=a)


def _read_style(c: _Collector) -> None:
    try:
        from . import style_profiles as _sp
    except ImportError:
        import style_profiles as _sp
    conn = _ro(_sp.DB_PATH)
    try:
        for contact, display, at in _rows(conn, "SELECT contact, display_name, last_sent_at FROM profiles"):
            c.add("style", "header", contact or "", name=display or "", seen=at or "")
    finally:
        conn.close()


def _read_self(c: _Collector, out: Sources) -> None:
    """Both readers of the owner's addresses (mail_tagger's and the
    admissions filter's keys differ); their disagreement is counted."""
    import admissions_filter
    import mail_tagger
    a = {x for x in mail_tagger._user_addresses() if _mail(x)}
    b = {x for x in admissions_filter._user_addresses() if _mail(x)}
    if not a and not b:
        raise _Missing()
    for x in a | b:
        c.add("self", "owner", x)
    out.self_readers.update(tagger=len({_mail(x) for x in a}), admissions=len({_mail(x) for x in b}),
                            disagree=len({_mail(x) for x in a} ^ {_mail(x) for x in b}))


def _engaged_path() -> Path:
    import remote_llm
    return _ot.private_dir() / remote_llm.STORE_DIRNAME / _pr.ENGAGED_FILE


def _read_engaged(c: _Collector) -> None:
    path = _engaged_path()
    if not path.exists():
        raise _Missing()
    # load_engaged answers {} for a file it refuses: the owner checks first,
    # so a refused file is `failed`, not an empty read.
    _ot.check_owner_file(path)
    for addr, at in _pr.load_engaged().items():
        c.add("engaged", "header", addr, seen=at)


def _records_path() -> Path:
    import mail_privacy
    import remote_llm
    return _ot.private_dir() / remote_llm.STORE_DIRNAME / mail_privacy.EXTRACTIONS


def _read_records(c: _Collector, deadline: float | None) -> None:
    """The mail records, streamed: the sender, the sender's name and the
    participants (keep_facts); no other field is kept."""
    path = _records_path()
    try:
        _ot.check_owner_dir(path.parent)
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    except FileNotFoundError:
        raise _Missing() from None
    with os.fdopen(fd, "rb") as f:
        for n, line in enumerate(f, 1):
            if deadline is not None and n % RECORDS_CHECK_EVERY == 0 and time.monotonic() > deadline:
                raise _NoTime()
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            facts = rec.get("keep_facts") if isinstance(rec.get("keep_facts"), dict) else {}
            at = str(rec.get("received") or "")
            if rec.get("from"):
                c.add("records", "header", rec["from"], name=str(facts.get("name") or ""), seen=at)
            for p in facts.get("participants") or []:
                if isinstance(p, str) and p:
                    c.add("records", "header", p, seen=at)


def _briefing_chats(briefing) -> list | None:
    """The Teams chats in the briefing data (recent_teams_dms.chats), None
    when it carries none."""
    if not isinstance(briefing, dict):
        return None
    t = briefing.get("recent_teams_dms")
    chats = t.get("chats") if isinstance(t, dict) else None
    return chats if isinstance(chats, list) else None


def _latest_briefing() -> dict | None:
    import resident_io
    text = resident_io.read_text(_ot.ea_dir() / "state" / "briefing-latest.json")
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _teams_object(c: _Collector, obj: dict, name: str) -> None:
    """One object of the Teams read: its address and its object id, when it
    carries them. Both on one object is P2's proof."""
    mail = c.add("teams", "header", obj.get("email") or "", name=name) if obj.get("email") else ""
    oid = next((obj.get(k) for k in TEAMS_ID_KEYS if obj.get(k)), "")
    if oid:
        c.add("teams", "header", oid, name=name, also=mail, kind="teams")


def _read_teams(c: _Collector, chats) -> None:
    if chats is None:
        raise _Missing()
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        for m in chat.get("members") or []:
            if isinstance(m, dict):
                _teams_object(c, m, str(m.get("displayName") or m.get("display_name") or ""))
        if chat.get("chat_type", "oneOnOne") == "oneOnOne":
            _teams_object(c, chat, str(chat.get("display_name") or ""))


def owner_process() -> bool:
    return bool(_ot.is_owner_process())


def _now() -> datetime:
    return datetime.now(timezone.utc)


def read_sources(owner: bool = True, *, teams_chats=None, deadline: float | None = None) -> Sources:
    """Every source that exists, each behind its own guard: a missing one
    is marked `missing`, a failing one `failed` (one line on stderr), and
    with `owner` False the owner sources are `not read`. Owner process
    only: any other raises NotOwner, in plain words. `teams_chats` is the
    Teams read (the briefing's `recent_teams_dms.chats`); None reads the
    latest briefing data. Past `deadline` (time.monotonic) the rest is
    `no time` and the result is not complete."""
    if not owner_process():
        raise NotOwner(REFUSAL)
    c = _Collector()
    out = Sources(sightings=[], status={})
    conn = None
    try:
        try:
            conn = _ro(_led.DB_PATH)
        except _Missing:
            conn = None
        readers = {
            "ledger": lambda: _read_ledger(conn, c, out),
            "briefs": lambda: _read_briefs(conn, c),
            "people_table": lambda: _read_people_table(conn, c),
            "project_people": lambda: _read_project_people(conn, c),
            "project_messages": lambda: _read_project_messages(conn, c),
            "cases": lambda: _read_cases(conn, c),
            "style": lambda: _read_style(c),
            "self": lambda: _read_self(c, out),
            "engaged": lambda: _read_engaged(c),
            "records": lambda: _read_records(c, deadline),
            "teams": lambda: _read_teams(c, teams_chats if teams_chats is not None
                                         else _briefing_chats(_latest_briefing())),
        }
        for name in SOURCES:
            if not owner and name in OWNER_SOURCES:
                out.status[name] = "not read"
                continue
            if not out.complete or (deadline is not None and time.monotonic() > deadline):
                out.status[name], out.complete = "no time", False
                continue
            if name in LEDGER_SOURCES and conn is None:
                out.status[name] = "missing"
                continue
            try:
                readers[name]()
                out.status[name] = "read"
            except _Missing:
                out.status[name] = "missing"
            except _NoTime:
                out.status[name], out.complete = "no time", False
            except Exception as e:
                out.status[name] = "failed"
                c.drop(name)
                if name == "ledger":
                    out.rows.clear()
                    out.row_senders.clear()
                print(f"people: the {name} source was skipped: {type(e).__name__}", file=sys.stderr)
    finally:
        if conn is not None:
            conn.close()
    out.sightings = list(c.seen.values())
    out.raw = {k: dict(v) for k, v in c.raw.items()}
    out.invalid = c.invalid
    return out


# ── the identity graph ───────────────────────────────────────────────

@dataclass(frozen=True)
class Person:
    key: str                     # its smallest identifier: stable while its identifiers stay
    idents: tuple
    names: frozenset             # the full-name keys (name_key) of its name forms
    kind: str                    # PERSON_KINDS


@dataclass(frozen=True)
class Proposal:
    rule: str
    a: str                       # a person key
    b: str                       # another person key; a < b


@dataclass
class Graph:
    persons: dict                # person key -> Person
    person_of: dict              # identifier -> person key
    links: list                  # (rule, identifier, identifier), each once
    proposals: list              # Proposal, one per rule and pair
    stats: dict = field(default_factory=dict)


class _Union:
    def __init__(self, items: Iterable[str]):
        self.parent = {i: i for i in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        if rb < ra:
            ra, rb = rb, ra
        self.parent[rb] = ra
        return True


def _pairs(keys) -> list[tuple[str, str]]:
    ks = sorted(set(keys))
    return [(ks[i], ks[j]) for i in range(len(ks)) for j in range(i + 1, len(ks))]


def graph(sightings: Iterable[Sighting]) -> Graph:
    """The identity graph by the rules in the module's docstring: links on
    proof, proposals between whole persons, never a chain."""
    sightings = [s for s in sightings if isinstance(s, Sighting)]
    idents = sorted({s.ident for s in sightings if s.ident} | {s.also for s in sightings if s.also}
                    | {s.alias_of for s in sightings if s.alias_of})
    keys: dict[str, set] = defaultdict(set)
    one_words: dict[str, set] = defaultdict(set)
    for s in sightings:
        if s.ident and s.name:
            k = _pr.name_key(s.name)
            if k:
                keys[s.ident].add(k)
            elif _one_word(s.name):
                one_words[s.ident].add(_one_word(s.name))
    u = _Union(idents)
    links: set = set()
    for s in sightings:
        if s.ident and s.also and s.ident != s.also:
            u.union(s.ident, s.also)
            links.add(("P2",) + tuple(sorted((s.ident, s.also))))
    selves = sorted({s.ident for s in sightings if s.source == "self" and s.ident})
    for other in selves[1:]:
        u.union(selves[0], other)
        links.add(("self", selves[0], other))
    members: dict[str, list] = defaultdict(list)
    for i in idents:
        members[u.find(i)].append(i)
    person_of = {i: root for root, ids in members.items() for i in ids}

    # Role-shaped local parts: the design's words, or a local part many
    # unrelated domains share.
    mails = [i for i in idents if i.startswith("mail:")]
    reg_of = {i: _registrable(_local_host(i)[1]) for i in mails}
    local_domains: dict[str, set] = defaultdict(set)
    for i in mails:
        local_domains[_local_host(i)[0]].add(reg_of[i])
    by_words = {i for i in mails if ROLE_WORDS.match(_local_host(i)[0])}
    by_recur = {i for i in mails if len(local_domains[_local_host(i)[0]]) >= ROLE_RECUR_DOMAINS}
    role = by_words | by_recur
    self_root = person_of.get(selves[0]) if selves else None

    persons = {}
    for root, ids in members.items():
        names = frozenset(k for i in ids for k in keys.get(i, ()))
        if root == self_root:
            kind = "self"
        elif all(i in role for i in ids) and not names:
            kind = "service"
        else:
            kind = "person"
        persons[root] = Person(root, tuple(sorted(ids)), names, kind)

    found: set = set()
    with_mail = {r for r, p in persons.items() if any(i.startswith("mail:") for i in p.idents)}
    # C1: one full name on two persons with an address (name forms of addresses only).
    name_persons: dict[str, set] = defaultdict(set)
    for i in mails:
        for k in keys.get(i, ()):
            name_persons[k].add(person_of[i])
    c1_groups = 0
    for k, ps in name_persons.items():
        if len(ps) >= 2:
            c1_groups += 1
            found.update(("C1", a, b) for a, b in _pairs(ps))
    # C2: one local part on two hosts under one registrable domain.
    sib: dict[tuple, set] = defaultdict(set)
    for i in mails:
        local, host = _local_host(i)
        sib[(local, reg_of[i])].add((host, person_of[i]))
    for hosts in sib.values():
        for (h1, p1), (h2, p2) in ((x, y) for x in hosts for y in hosts):
            if h1 < h2 and p1 != p2:
                found.add(("C2",) + tuple(sorted((p1, p2))))
    # C3: an address a lane wrote beside another.
    for s in sightings:
        if s.ident and s.alias_of:
            a, b = person_of[s.ident], person_of[s.alias_of]
            if a != b:
                found.add(("C3",) + tuple(sorted((a, b))))
    # C5: a Teams name equal to a name of exactly one person with an address.
    for r, p in persons.items():
        if r in with_mail:
            continue
        for k in p.names:
            hits = name_persons.get(k, set()) - {r}
            if len(hits) == 1:
                found.add(("C5",) + tuple(sorted((r, next(iter(hits))))))
    proposals = [Proposal(rule, a, b) for rule, a, b in sorted(found)]

    # Counted, never proposed.
    one_word_persons: dict[str, set] = defaultdict(set)
    for i in mails:
        for w in one_words.get(i, ()):
            one_word_persons[w].add(person_of[i])
    unrelated = {lp for lp, doms in local_domains.items()
                 if len(lp) >= LOCAL_PART_COUNT_MIN and len(doms) >= 2}
    stats = {"c1_groups": c1_groups,
             "one_word_name_groups": sum(1 for ps in one_word_persons.values() if len(ps) >= 2),
             "same_local_part_unrelated_domains": len(unrelated),
             "role_local_parts": len(role), "role_by_words": len(by_words),
             "role_by_recurrence": len(by_recur),
             "role_with_a_full_name": sum(1 for i in role if persons[person_of[i]].names)}
    return Graph(persons, person_of, sorted(links), proposals, stats)


# ── the census ───────────────────────────────────────────────────────

def _confirmed(g: Graph) -> dict:
    """The persons if every proposal were confirmed (an upper bound: the
    owner answers each pair on its own)."""
    u = _Union(g.persons)
    for p in g.proposals:
        u.union(p.a, p.b)
    sizes: Counter = Counter()
    joined: Counter = Counter()
    for r, p in g.persons.items():
        root = u.find(r)
        sizes[root] += len(p.idents)
        joined[root] += 1
    multi = [n for root, n in sizes.items() if joined[root] >= 2]
    return {"persons": len(sizes), "groups_joined": len(multi), "identifiers_in_them": sum(multi),
            "largest": max(sizes.values(), default=0)}


def counts(src: Sources, g: Graph) -> dict:
    """The census of what was read and the graph: counts and source states
    only, never a name, an address or a hash."""
    by_source: dict[str, set] = defaultdict(set)
    for s in src.sightings:
        if s.ident:
            by_source[s.source].add(s.ident)
    idents = set(g.person_of)
    raw_all = {k: v for m in src.raw.values() for k, v in m.items()}
    ledger_raw = src.raw.get("ledger", {})
    rules = Counter(p.rule for p in g.proposals)
    pairs = {(p.a, p.b) for p in g.proposals}
    in_props = {k for ab in pairs for k in ab}
    kinds = Counter(p.kind for p in g.persons.values())
    # Names in the local model's records: who they would reach by an exact
    # full name (C4 measured, not proposed).
    name_persons: dict[str, set] = defaultdict(set)
    for r, p in g.persons.items():
        if any(i.startswith("mail:") for i in p.idents):
            for k in p.names:
                name_persons[k].add(r)
    rec_names = {s.name for s in src.sightings if not s.ident and s.name and s.source == "briefs"}
    one_word = {_one_word(n) for n in rec_names if _one_word(n)}
    full = {_pr.name_key(n) for n in rec_names if _pr.name_key(n)}
    hit = Counter(min(len(name_persons.get(k, ())), 2) for k in full)
    named = {s.ident for s in src.sightings if s.ident and s.name and _pr.name_key(s.name)}
    forms: dict[str, set] = defaultdict(set)
    for s in src.sightings:
        if s.ident and _pr.name_key(s.name):
            forms[s.ident].add(_pr.name_key(s.name))
    people_table = {s.ident for s in src.sightings if s.source == "people_table" and not s.alias_of and s.ident}
    rs = src.row_senders
    return {
        "sources": dict(src.status),
        "sources_skipped": sum(1 for v in src.status.values() if v != "read"),
        "complete": bool(src.complete),
        "identifiers": {"distinct": len(idents),
                        "mail": sum(1 for i in idents if i.startswith("mail:")),
                        "teams": sum(1 for i in idents if i.startswith("teams:")),
                        "by_source": {k: len(v) for k, v in sorted(by_source.items())},
                        "not_an_identifier": dict(sorted(src.invalid.items()))},
        "exact": {"raw_strings": len(raw_all), "collapsed": len(raw_all) - len(set(raw_all.values())),
                  "ledger_raw_strings": len(ledger_raw), "ledger_senders": len(set(ledger_raw.values())),
                  "ledger_collapsed": len(ledger_raw) - len(set(ledger_raw.values()))},
        "links": {r: sum(1 for x in g.links if x[0] == r) for r in LINK_RULES},
        "persons": {"total": len(g.persons),
                    "two_or_more_identifiers": sum(1 for p in g.persons.values() if len(p.idents) >= 2),
                    **{k: kinds.get(k, 0) for k in PERSON_KINDS}},
        "service": {k: g.stats[k] for k in ("role_local_parts", "role_by_words", "role_by_recurrence",
                                            "role_with_a_full_name")} | {"service_persons": kinds.get("service", 0)},
        "proposals": {**{r: rules.get(r, 0) for r in PROPOSAL_RULES}, "distinct_pairs": len(pairs),
                      "c1_groups": g.stats["c1_groups"],
                      "touching_service": sum(1 for a, b in pairs if "service" in
                                              (g.persons[a].kind, g.persons[b].kind)),
                      "touching_self": sum(1 for a, b in pairs if "self" in
                                           (g.persons[a].kind, g.persons[b].kind))},
        "if_all_confirmed": _confirmed(g),
        "never_proposed": {k: g.stats[k] for k in ("one_word_name_groups", "same_local_part_unrelated_domains")},
        "names": {"record_names": len(full) + len(one_word), "one_person": hit.get(1, 0),
                  "several": hit.get(2, 0), "no_person": hit.get(0, 0), "one_word": len(one_word),
                  "no_address": hit.get(0, 0) + len(one_word),
                  "identifiers_with_a_name": len(named),
                  "identifiers_with_two_or_more_names": sum(1 for v in forms.values() if len(v) >= 2)},
        "self": dict(src.self_readers),
        "rows": {"core_with_address": src.rows.get("core_with_address", 0),
                 "core_without_address": src.rows.get("core_without_address", 0),
                 "not_an_address": src.rows.get("not_an_address", 0),
                 "sender_in_people_table": sum(n for i, n in rs.items() if i in people_table),
                 "sender_with_a_person": sum(n for i, n in rs.items() if i in g.person_of),
                 "sender_in_a_proposal": sum(n for i, n in rs.items() if g.person_of.get(i) in in_props)},
    }


def census(owner: bool = True, *, sources: Sources | None = None, teams_chats=None) -> dict:
    """counts() over read_sources(owner) (or `sources`) and its graph.
    Owner process only (NotOwner otherwise)."""
    src = sources if sources is not None else read_sources(owner, teams_chats=teams_chats)
    return counts(src, graph(src.sightings))


def census_lines(c: dict) -> list[str]:
    """The census in plain lines: numbers and fixed words only."""
    i, x, p, s, n, r = (c["identifiers"], c["exact"], c["persons"], c["service"], c["names"], c["rows"])
    pr, a = c["proposals"], c["if_all_confirmed"]
    states = Counter(c["sources"].values())
    out = [
        "sources: " + ", ".join(f"{k} {c['sources'][k]}" for k in SOURCES if k in c["sources"]),
        f"  {states.get('read', 0)} read, {c['sources_skipped']} skipped"
        + ("" if c.get("complete", True) else "; the reads ran out of time"),
        f"identifiers: {i['distinct']} distinct ({i['mail']} mail, {i['teams']} Teams)",
        "  by source: " + ", ".join(f"{k} {v}" for k, v in i["by_source"].items()),
        f"exact rules: {x['raw_strings']} raw strings, {x['collapsed']} collapse by case and spacing; "
        f"ledger senders {x['ledger_raw_strings']} raw, {x['ledger_senders']} distinct, "
        f"{x['ledger_collapsed']} collapse",
        f"links by proof: P2 {c['links'].get('P2', 0)}, self {c['links'].get('self', 0)}",
        f"people: {p['total']} ({p['person']} people, {p['service']} services, {p['self']} self); "
        f"{p['two_or_more_identifiers']} with two or more identifiers",
        f"services: {s['role_local_parts']} role-shaped local parts ({s['role_by_words']} by the design's "
        f"words, {s['role_by_recurrence']} recurring at {ROLE_RECUR_DOMAINS}+ unrelated domains); "
        f"{s['role_with_a_full_name']} of them carry a full name; {s['service_persons']} services",
        f"proposals: C1 {pr['C1']} ({pr['c1_groups']} groups), C2 {pr['C2']}, C3 {pr['C3']}, C5 {pr['C5']}; "
        f"{pr['distinct_pairs']} distinct pairs ({pr['touching_service']} touch a service, "
        f"{pr['touching_self']} touch the owner)",
        f"if every proposal were confirmed: {a['persons']} people, {a['groups_joined']} joined from "
        f"{a['identifiers_in_them']} identifiers, the largest {a['largest']}",
        f"never proposed: {c['never_proposed']['one_word_name_groups']} one-word name groups, "
        f"{c['never_proposed']['same_local_part_unrelated_domains']} local parts at unrelated domains",
        f"names in the records: {n['record_names']} ({n['one_person']} reach one person, {n['several']} several, "
        f"{n['no_person']} none, {n['one_word']} one word); {n['no_address']} with no address",
        f"  identifiers with a full name {n['identifiers_with_a_name']}, with two or more "
        f"{n['identifiers_with_two_or_more_names']}",
        f"rows: {r['core_with_address']} core rows with an address, {r['core_without_address']} without; "
        f"a person today (people table) {r['sender_in_people_table']}, after {r['sender_with_a_person']}; "
        f"{r['sender_in_a_proposal']} inside a proposal",
    ]
    if c.get("self"):
        out.append(f"the owner's addresses: {c['self'].get('tagger', 0)} by the tagger's keys, "
                   f"{c['self'].get('admissions', 0)} by the admissions filter's, "
                   f"{c['self'].get('disagree', 0)} differ")
    return out


# ── the shadow in the local briefing run ─────────────────────────────

def shadow_on(cfg: dict | None = None) -> bool:
    """The switch: `"people": "shadow"` in the private remote-llm.json,
    read in an owner process only."""
    try:
        if cfg is None:
            try:
                from . import remote_llm as _rl
            except ImportError:
                import remote_llm as _rl
            cfg = _rl.config()
        return (cfg or {}).get("people") == "shadow"
    except Exception:
        return False


def shadow_path() -> Path | None:
    """The shadow log; None in a process that is not the owner's, which
    writes nothing."""
    if not owner_process():
        return None
    return _ot.private_dir() / SHADOW_DIR / SHADOW_FILE


def _ensure_dir(d: Path) -> None:
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ot.check_owner_dir(d)


def _salt(d: Path) -> bytes:
    p = d / SALT_FILE
    try:
        raw = _ot.read_owner_file(p).strip()
        if len(raw) >= 32:
            return raw
    except FileNotFoundError:
        pass
    raw = secrets.token_hex(32).encode()
    _ot.write_owner_file(p, raw + b"\n", mode=0o600)
    return raw


def _hasher(salt: bytes):
    def h(kind: str, value: str) -> str:
        return f"{kind}:#{hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()[:16]}"
    return h


def _read_state(d: Path) -> dict:
    try:
        data = json.loads(_ot.read_owner_file(d / STATE_FILE))
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _logged_today(path: Path, day: str) -> set:
    seen: set = set()
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    except OSError:
        return seen
    try:
        size = os.fstat(fd).st_size
        os.lseek(fd, max(0, size - SHADOW_TAIL_BYTES), os.SEEK_SET)
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(fd)
    for line in b"".join(chunks).decode("utf-8", "replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("day") == day:
            seen.add((str(rec.get("code")), str(rec.get("key") or "")))
    return seen


def _append(path: Path, found: list[dict], day: str) -> list[dict]:
    """Append each line whose code and key are not logged today."""
    seen = _logged_today(path, day)
    lines = []
    for rec in found:
        pair = (rec["code"], rec.get("key") or "")
        if pair in seen:
            continue
        seen.add(pair)
        lines.append({k: rec[k] for k in SHADOW_LINE_KEYS if k in rec})
    if not lines:
        return []
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(rec, sort_keys=True) + "\n" for rec in lines))
    return lines


def shadow(*, now: datetime | None = None, briefing: dict | None = None, path: Path | None = None,
           sources: Sources | None = None, budget_s: float = SHADOW_BUDGET_S) -> list[dict]:
    """The people shadow (the module's docstring): at most once a day, the
    graph over every source as salted-hash codes and the census counts,
    and what changed since the last run. Returns the lines written; []
    outside an owner process, when today's run is done, or when nothing
    is new. `briefing` is the run's briefing data (its Teams read)."""
    path = path if path is not None else shadow_path()
    if path is None:
        return []
    d = Path(path).parent
    now = now or _now()
    day = now.astimezone().date().isoformat()
    at = int(now.timestamp())
    _ensure_dir(d)
    prev = _read_state(d)
    if prev.get("day") == day:
        return []
    if sources is None:
        sources = read_sources(True, teams_chats=_briefing_chats(briefing),
                               deadline=time.monotonic() + budget_s)
    if not sources.complete:
        return _append(path, [{"day": day, "at": at, "code": "incomplete", "key": ""}], day)
    g = graph(sources.sightings)
    h = _hasher(_salt(d))
    idents = sorted(h(_split(i)[0], i) for i in g.person_of)
    links = sorted(f"{r}|{h('pair', a + '|' + b)}" for r, a, b in g.links)
    props = sorted(f"{p.rule}|{h('pair', p.a + '|' + p.b)}" for p in g.proposals)

    def line(code: str, key: str = "", **kw) -> dict:
        return {"day": day, "at": at, "code": code, "key": key, **kw}
    found = [line(f"would_link:{x.split('|')[0]}", x.split("|")[1]) for x in links]
    found += [line(f"would_propose:{x.split('|')[0]}", x.split("|")[1]) for x in props]
    read = sorted(k for k, v in sources.status.items() if v == "read")
    if not isinstance(prev.get("idents"), list):
        found.append(line("baseline"))
    elif prev.get("read") != read:
        found.append(line("sources_changed"))
    else:
        old = set(prev["idents"])
        found += [line("new_ident", k) for k in idents if k not in old]
        found += [line(f"proposal_gone:{x.split('|')[0]}", x.split("|")[1])
                  for x in sorted(set(prev.get("proposals") or []) - set(props))]
        found += [line(f"link_gone:{x.split('|')[0]}", x.split("|")[1])
                  for x in sorted(set(prev.get("links") or []) - set(links))]
    found.append(line("census", counts=counts(sources, g)))
    written = _append(path, found, day)
    _ot.write_owner_file(d / STATE_FILE, json.dumps(
        {"version": 1, "day": day, "read": read, "idents": idents, "links": links, "proposals": props})
        + "\n", mode=0o600)
    return written


def spawn_shadow(*, now: datetime | None = None, popen=None) -> dict:
    """Start `people.py shadow` in a process of its own, detached (as Home's
    hosted pass is), so the briefing run that calls it never waits for the
    reads. {"started": bool}; nothing starts outside an owner process or
    once today's run is done."""
    path = shadow_path()
    if path is None:
        return {"started": False, "why": "not the owner's process"}
    day = (now or _now()).astimezone().date().isoformat()
    if path.parent.is_dir() and _read_state(path.parent).get("day") == day:
        return {"started": False, "why": "done today"}
    import subprocess
    cmd = [sys.executable, str(Path(__file__).resolve()), "shadow"]
    (popen or subprocess.Popen)(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    return {"started": True}


def _note_failure(e: Exception, now: datetime) -> None:
    """A failed shadow run is one `failed` line (the error's kind only)."""
    path = shadow_path()
    if path is None:
        return
    try:
        day = now.astimezone().date().isoformat()
        _ensure_dir(path.parent)
        _append(path, [{"day": day, "at": int(now.timestamp()), "code": "failed",
                        "key": type(e).__name__}], day)
    except Exception:
        pass


def report(days: int, *, today: date, path: Path | None = None) -> dict:
    """The shadow's counts over the last `days` days: {"days", "runs",
    "lines", "by": {code: count}, "keys": distinct hashed keys,
    "latest": the newest census counts}."""
    path = path if path is not None else shadow_path()
    since = date.fromordinal(today.toordinal() - max(int(days), 1) + 1).isoformat()
    by: Counter = Counter()
    keys: set = set()
    lines = runs = 0
    latest: dict = {}
    try:
        text = Path(path).read_text(encoding="utf-8") if path is not None else ""
    except OSError:
        text = ""
    for raw in text.splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(rec, dict) or str(rec.get("day") or "") < since:
            continue
        lines += 1
        code = str(rec.get("code") or "")
        by[code] += 1
        if code == "census":
            runs += 1
            latest = rec.get("counts") if isinstance(rec.get("counts"), dict) else latest
        elif rec.get("key"):
            keys.add(str(rec["key"]))
    return {"days": int(days), "runs": runs, "lines": lines, "by": dict(sorted(by.items())),
            "keys": len(keys), "latest": latest}


# ── directory reads the sign-in allows ───────────────────────────────

# Each read Tacitus's own code could make to join identities or read a
# person's organization, and the Microsoft Graph delegated permissions
# that allow it (Microsoft's published permission tables; a broader one
# covers a narrower).
_USER_ALL = ("User.Read.All", "User.ReadWrite.All", "Directory.Read.All", "Directory.ReadWrite.All",
             "Directory.AccessAsUser.All")
DIRECTORY_READS = {
    "user_by_id": ("a directory user by object id or address, with its address and sign-in "
                   "name: proof that joins a Teams identity and an address",
                   ("User.ReadBasic.All",) + _USER_ALL),
    "org_fields": ("a directory user's company, department and job title", _USER_ALL),
    "manager": ("a directory user's manager", _USER_ALL),
    "chat_members": ("the members of the owner's Teams chats, each with object id and address: proof",
                     ("Chat.ReadBasic", "Chat.Read", "Chat.ReadWrite")),
    "relevant_people": ("the people the owner works with most, with address, job title and department",
                        ("People.Read", "People.Read.All")),
    "own_contacts": ("the owner's own Outlook contacts", ("Contacts.Read", "Contacts.ReadWrite")),
}
PROOF_READS = ("user_by_id", "chat_members")
# The resources whose scopes are Graph's: no prefix, Graph's address, or
# Graph's application id.
_GRAPH_PREFIXES = ("https://graph.microsoft.com/", "00000003-0000-0000-c000-000000000000/")


def _token_cache_path() -> Path:
    """graph_client's MSAL token cache (graph_client.CACHE_FILE), under the
    EA tree."""
    return _ot.ea_dir() / "auth" / "msal_token_cache.json"


def _scopes_in_cache(text: str) -> set[str]:
    """The Graph scopes the cached tokens were granted (each entry's
    `target`). A token itself (`secret`) is dropped as it is parsed."""
    data = json.loads(text, object_hook=lambda o: {k: v for k, v in o.items() if k != "secret"})
    out: set[str] = set()
    for section in ("AccessToken", "RefreshToken"):
        for entry in ((data or {}).get(section) or {}).values():
            for s in str((entry or {}).get("target") or "").split():
                if "/" not in s:
                    out.add(s)
                elif s.lower().startswith(_GRAPH_PREFIXES):
                    out.add(s.rsplit("/", 1)[-1])
    return {s for s in out if s and not s.startswith(".")}


def directory_probe(*, cache_text: str | None = None, settings: dict | None = None) -> dict:
    """Which directory reads the current Microsoft sign-in would allow,
    from what is on this machine: the scopes the cached Graph tokens were
    granted (no token is decoded or sent), else the scopes the sign-in
    asks for (GRAPH_SCOPES in the private settings or the environment).
    No network call. Owner process only (NotOwner otherwise)."""
    if not owner_process():
        raise NotOwner(REFUSAL)
    scopes: set[str] = set()
    read_from = "nothing"
    if cache_text is None:
        try:
            cache_text = _ot.read_owner_file(_token_cache_path(), allow_private_group=True).decode("utf-8")
        except (OSError, _ot.OwnerTrustError, UnicodeDecodeError):
            cache_text = None
    if cache_text:
        try:
            scopes = _scopes_in_cache(cache_text)
        except (ValueError, AttributeError):
            scopes = set()
        read_from = "token cache" if scopes else read_from
    if not scopes:
        st = settings if settings is not None else _ot.private_settings(frozenset({"GRAPH_SCOPES"}))
        raw = (st or {}).get("GRAPH_SCOPES") or ("" if settings is not None else os.environ.get("GRAPH_SCOPES", ""))
        scopes = {s.rsplit("/", 1)[-1] for s in raw.replace(",", " ").split() if s}
        read_from = "sign-in settings" if scopes else "nothing"
    have = {s.lower() for s in scopes}
    reads = {k: any(p.lower() in have for p in perms) for k, (_what, perms) in DIRECTORY_READS.items()}
    return {"read_from": read_from, "scopes": sorted(scopes), "reads": reads,
            "proof": any(reads[k] for k in PROOF_READS)}


def probe_lines(p: dict) -> list[str]:
    if p["read_from"] == "nothing":
        return ["No sign-in scopes are on this machine (no token cache, no GRAPH_SCOPES setting): "
                "sign in again, then run this once more."]
    out = [f"scopes, from the {p['read_from']}: {', '.join(p['scopes']) or 'none'}"]
    for k, (what, perms) in DIRECTORY_READS.items():
        out.append(f"  {'yes' if p['reads'][k] else 'no '}  {what} (needs one of {', '.join(perms)})")
    out.append("Teams and mail can be joined by proof from the directory." if p["proof"] else
               "No read here joins Teams and mail by proof: the store will ask instead.")
    return out


# ── the owner's command line ─────────────────────────────────────────

def _refuse() -> int:
    print("people.py reads the owner's own stores: run it as the owner.", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="People: one identity per person (read-only, owner only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("census", help="counts only: identifiers, links, proposals, coverage")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("report", help="the shadow's counts")
    r.add_argument("--days", type=int, default=7)
    r.add_argument("--json", action="store_true")
    d = sub.add_parser("directory-probe", help="which directory reads the sign-in allows (no network)")
    d.add_argument("--json", action="store_true")
    sub.add_parser("shadow", help="one shadow run now (the briefing run starts it once a day)")
    args = ap.parse_args(argv)
    if not owner_process():
        return _refuse()
    if args.cmd == "shadow":
        now = _now()
        try:
            print(f"{len(shadow(now=now))} lines")
        except Exception as e:
            _note_failure(e, now)
            print(f"people.py shadow failed: {type(e).__name__}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "census":
        rep = census()
        print(json.dumps(rep, indent=2, sort_keys=True) if args.json else "\n".join(census_lines(rep)))
        return 0
    if args.cmd == "report":
        rep = report(args.days, today=_now().astimezone().date())
        if args.json:
            print(json.dumps(rep, indent=2, sort_keys=True))
            return 0
        print(f"the last {rep['days']} days: {rep['runs']} runs, {rep['lines']} lines over {rep['keys']} keys")
        for code, n in rep["by"].items():
            print(f"  {code} {n}")
        if rep["latest"]:
            print("the newest census:")
            print("\n".join("  " + x for x in census_lines(rep["latest"])))
        return 0
    rep = directory_probe()
    print(json.dumps(rep, indent=2, sort_keys=True) if args.json else "\n".join(probe_lines(rep)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
