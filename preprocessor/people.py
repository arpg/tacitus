#!/usr/bin/env python3
"""People: one identity per person, the second core store beside the
ledger (docs/ARCHITECTURE.md, "People: the shadow" and "People: the store").

Nothing here writes a source, changes a prompt or shows the owner
anything. It reads every place an address or a Teams identity lives,
builds the identity graph by fixed rules, counts it, behind a switch that
is off by default logs salted hashes of what the store would link and
propose, and builds the owner-private store that gives every sender a
stable person id. Owner process only: several sources are owner-private,
and a process that is not the owner's is refused in plain words.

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
  store_new_ident             the store lacks this identifier (store built)
  store_new_proposal:<rule>   the store has not recorded this question
  store                       the store's counts and how far it is behind
  store_unread                the store could not be read (the error's kind)
  incomplete                  the reads ran out of time; nothing compared
  failed                      the run failed (the key is the error's kind)
`shadow-state.json` there keeps the last run's hashed sets.

When the store exists, the same run also says how it differs from the
fresh graph: `store_new_ident` (an identifier the next build adds),
`store_new_proposal:<rule>` (a question the next build records, keyed as
its would_propose line) and one `store` line of counts.

The store (docs/ARCHITECTURE.md, "People: the store"): `people.sqlite` in
`<private dir>/people/` (0700, the file 0600), opened only in an owner
process; any other process gets NotOwner in plain words and nothing else
(a filtered view for the resident is a later step). Tables: persons (an
opaque `p_` id that is never reused, a kind, `merged_into`), identifiers
(the normalized identifier is the key: one person each, with the source
and time it was first seen and who asserted it), names (attributes, never
a key), facts (who wrote each and when), proposals (a pair of persons, the
rule, open, confirmed or rejected, and when it was asked and answered),
vetoes (a pair the owner called two people: never proposed again), events
(append-only: every create, link, proposal, question, merge and unmerge,
with the actor), and the W3C ORG tables, empty.

`build` reads the sources (read_sources), makes one person per graph
person, applies only the links by proof (P1, P2, self) and records every
proposal open. One transaction per batch, so it stops and resumes safely;
a second run changes nothing; a later run adds, never drops a person and
never reopens a rejected pair. A merge points one person at another
(`merged_into`), so an undo clears one field. merge, unmerge, confirm and
reject take the owner's word (`by="owner:..."`); no verb or lane calls
them.

    people.py census [--json]           counts only, never a name or address
    people.py shadow                    one shadow run now (once a day at most)
    people.py report [--days 7] [--json]   the shadow's counts
    people.py directory-probe [--json]  which directory reads the sign-in allows
    people.py build [--dry-run] [--json]   build or refresh the store (counts only)
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, TypedDict

try:
    from . import graph_scopes as _gs
    from . import ledger as _led
    from . import owner_trust as _ot
    from . import privacy_rules as _pr
except ImportError:  # run from preprocessor/
    import graph_scopes as _gs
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


# ── the words for organizations and roles (tables empty) ─────────────
# The owner chose the W3C Organization Ontology (ORG,
# https://www.w3.org/TR/vocab-org/) as the model of a person's place in an
# organization. The store has their tables (org_*), empty; later steps
# fill them. Each field names its ORG term (W3C OWL-Time for the
# interval). Every record also carries Tacitus's own provenance, as every
# fact does: `src` (who wrote it: owner, header for a directory read,
# assistant, model, code) and `at` (when).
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


def _n(count, one: str, many: str | None = None) -> str:
    """A count with its word in the right number: `1 service`, `2 services`
    (`many` when the plural is not `one` + s: person, people)."""
    return f"{count} {one if count == 1 else (many or one + 's')}"


def census_lines(c: dict) -> list[str]:
    """The census in plain lines: numbers and fixed words only."""
    i, x, p, s, n, r = (c["identifiers"], c["exact"], c["persons"], c["service"], c["names"], c["rows"])
    pr, a = c["proposals"], c["if_all_confirmed"]
    states = Counter(c["sources"].values())
    out = [
        "sources: " + ", ".join(f"{k} {c['sources'][k]}" for k in SOURCES if k in c["sources"]),
        f"  {states.get('read', 0)} read, {c['sources_skipped']} skipped"
        + ("" if c.get("complete", True) else "; the reads ran out of time"),
        f"identifiers: {_n(i['distinct'], 'distinct identifier')} ({i['mail']} mail, {i['teams']} Teams)",
        "  by source: " + ", ".join(f"{k} {v}" for k, v in i["by_source"].items()),
        f"exact rules: {_n(x['raw_strings'], 'raw string')}, of which {_n(x['collapsed'], 'collapses', 'collapse')} "
        f"by case and spacing; ledger senders: {_n(x['ledger_raw_strings'], 'raw string')}, "
        f"{_n(x['ledger_senders'], 'distinct address', 'distinct addresses')}, "
        f"{_n(x['ledger_collapsed'], 'collapses', 'collapse')}",
        f"links by proof: P2 {c['links'].get('P2', 0)}, self {c['links'].get('self', 0)}",
        f"people: {_n(p['total'], 'person', 'people')} in all ({_n(p['person'], 'person', 'people')}, "
        f"{_n(p['service'], 'service')}, {p['self']} self); {p['two_or_more_identifiers']} with two or more "
        f"identifiers",
        f"services: {_n(s['role_local_parts'], 'role-shaped local part')} ({s['role_by_words']} by the "
        f"design's words, {s['role_by_recurrence']} recurring at {ROLE_RECUR_DOMAINS}+ unrelated domains); "
        f"of them {_n(s['role_with_a_full_name'], 'carries', 'carry')} a full name; "
        f"{_n(s['service_persons'], 'service')}",
        f"proposals: C1 {pr['C1']} ({_n(pr['c1_groups'], 'group')}), C2 {pr['C2']}, C3 {pr['C3']}, "
        f"C5 {pr['C5']}; {_n(pr['distinct_pairs'], 'distinct pair')} (of them "
        f"{_n(pr['touching_service'], 'touches', 'touch')} a service, "
        f"{_n(pr['touching_self'], 'touches', 'touch')} the owner)",
        f"if every proposal were confirmed: {_n(a['persons'], 'person', 'people')}, {a['groups_joined']} joined "
        f"from {_n(a['identifiers_in_them'], 'identifier')}, the largest with {_n(a['largest'], 'identifier')}",
        f"never proposed: {_n(c['never_proposed']['one_word_name_groups'], 'one-word name group')}, "
        f"{_n(c['never_proposed']['same_local_part_unrelated_domains'], 'local part')} at unrelated domains",
        f"names in the records: {_n(n['record_names'], 'name')} (of them "
        f"{_n(n['one_person'], 'reaches', 'reach')} one person, {n['several']} several, {n['no_person']} none, "
        f"{n['one_word']} one word); {n['no_address']} with no address",
        f"  {_n(n['identifiers_with_a_name'], 'identifier')} with a full name, "
        f"{n['identifiers_with_two_or_more_names']} with two or more",
        f"rows: {_n(r['core_with_address'], 'core row')} with an address, {r['core_without_address']} without; "
        f"a person today (people table) {r['sender_in_people_table']}, after {r['sender_with_a_person']}; "
        f"{r['sender_in_a_proposal']} inside a proposal",
    ]
    if c.get("self"):
        out.append(f"the owner's addresses: {c['self'].get('tagger', 0)} by the tagger's keys, "
                   f"{c['self'].get('admissions', 0)} by the admissions filter's; "
                   f"{_n(c['self'].get('disagree', 0), 'differs', 'differ')}")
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
    """`d` and every missing folder above it, each made 0700 whatever the
    umask (a folder that exists keeps its mode), then the owner checks on
    `d`."""
    missing: list[Path] = []
    p = Path(d)
    while not os.path.lexists(p) and p.parent != p:
        missing.append(p)
        p = p.parent
    for p in reversed(missing):
        try:
            os.mkdir(p, 0o700)
        except FileExistsError:
            continue
        # Set by path: the folder was just made in one of the owner's own,
        # and a umask without the owner's read bit would refuse an open.
        os.chmod(p, 0o700)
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
    try:
        diff = store_diff(g, h)
    except Exception as e:
        diff = None
        found.append(line("store_unread", type(e).__name__))
    if diff is not None:
        found += [line("store_new_ident", k) for k in diff["new_idents"]]
        found += [line(f"store_new_proposal:{r}", k) for r, k in diff["new_proposals"]]
        found.append(line("store", counts=diff["counts"]))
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


def report_lines(rep: dict) -> list[str]:
    """The shadow's report in plain lines: numbers and fixed words only."""
    span = "the last day" if rep["days"] == 1 else f"the last {rep['days']} days"
    out = [f"{span}: {_n(rep['runs'], 'run')}, {_n(rep['lines'], 'line')} over {_n(rep['keys'], 'key')}"]
    out += [f"  {code} {n}" for code, n in rep["by"].items()]
    if rep["latest"]:
        out.append("the newest census:")
        out += ["  " + x for x in census_lines(rep["latest"])]
    if rep.get("store"):
        st = rep["store"]
        out.append(f"the store: {_n(st.get('people', 0), 'person', 'people')}, "
                   f"{_n(st.get('identifiers', 0), 'identifier')}, "
                   f"{_n(st.get('open_proposals', 0), 'open question')}; the next build adds "
                   f"{_n(st.get('new_identifiers', 0), 'identifier')} and "
                   f"{_n(st.get('new_proposals', 0), 'question')}")
    return out


def report(days: int, *, today: date, path: Path | None = None) -> dict:
    """The shadow's counts over the last `days` days: {"days", "runs",
    "lines", "by": {code: count}, "keys": distinct hashed keys,
    "latest": the newest census counts, "store": the newest store counts
    ({} before the store is built)}."""
    path = path if path is not None else shadow_path()
    since = date.fromordinal(today.toordinal() - max(int(days), 1) + 1).isoformat()
    by: Counter = Counter()
    keys: set = set()
    lines = runs = 0
    latest: dict = {}
    store: dict = {}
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
        elif code == "store":
            store = rec.get("counts") if isinstance(rec.get("counts"), dict) else store
        elif rec.get("key"):
            keys.add(str(rec["key"]))
    return {"days": int(days), "runs": runs, "lines": lines, "by": dict(sorted(by.items())),
            "keys": len(keys), "latest": latest, "store": store}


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
        cache_text = _gs.read_cache_text()
    if cache_text:
        try:
            scopes = _gs.scopes_in_cache(cache_text)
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


# ── the store (people.sqlite, owner-private) ─────────────────────────
# The second core store (docs/ARCHITECTURE.md, "People: the store"). Only
# an owner process opens it: the resident gets NotOwner and nothing else in
# this step (the filtered view it may read is a later step).

STORE_FILE = "people.sqlite"
BUILD_LOCK = ".build.lock"
# The dry run's copy of the store: a database in memory only, never on disk.
DRY_RUN_DB = "file:people-dry-run?mode=memory"
SCHEMA_VERSION = 1
# Graph persons, name forms or questions per transaction: a build stopped
# between two batches leaves every batch before it whole.
BATCH = 500
NAME_MAX = 200
# Who asserted an identifier, a name or a fact (people design, 1.3; a
# directory read by an owner process is `directory`), best first. A later
# sighting raises an identifier's src (a lane's address a header confirms),
# never lowers it.
STORE_SRCS = ("owner", "directory", "header", "assistant", "model", "code")
SRC_RANK = {s: i for i, s in enumerate(STORE_SRCS)}
PROPOSAL_STATES = ("open", "confirmed", "rejected")
# C4 (a name-only person's full name equal to a name of exactly one person
# with an address) is made by the store, not the graph.
STORE_RULES = PROPOSAL_RULES + ("C4",)
# The owner's merge questions (owner decision 3): at most one a day and
# five in any seven days.
ASK_PER_DAY = 1
ASK_PER_WEEK = 5
ASK_WEEK = timedelta(days=7)
BUILD_ACTOR = "code:build"
# The level on an ORG role or post is the owner's (or a directory read's),
# never a model's or a lane's.
LEVEL_SRCS = ("owner", "directory")

STORE_REFUSAL = ("Only the owner's own processes open the people store: it holds the addresses and "
                 "names of everyone in his mail. This process is not the owner's, so the store was "
                 "not opened.")


def _sql_in(values) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


_SRC_IN = _sql_in(STORE_SRCS)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS persons (
  id          TEXT PRIMARY KEY,
  kind        TEXT NOT NULL CHECK (kind IN {_sql_in(PERSON_KINDS)}),
  kind_src    TEXT NOT NULL CHECK (kind_src IN {_SRC_IN}),
  name_only   INTEGER NOT NULL DEFAULT 0,
  merged_into TEXT REFERENCES persons(id) CHECK (merged_into IS NULL OR merged_into <> id),
  created_at  TEXT NOT NULL,
  created_src TEXT NOT NULL CHECK (created_src IN {_SRC_IN}),
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS persons_merged_into ON persons(merged_into);
CREATE UNIQUE INDEX IF NOT EXISTS persons_one_self ON persons(kind) WHERE kind = 'self';
CREATE TABLE IF NOT EXISTS identifiers (
  ident      TEXT PRIMARY KEY,
  kind       TEXT NOT NULL CHECK (kind IN {_sql_in(KINDS)}),
  person_id  TEXT NOT NULL REFERENCES persons(id),
  source     TEXT NOT NULL,
  first_seen TEXT NOT NULL,
  src        TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS identifiers_person ON identifiers(person_id);
CREATE TABLE IF NOT EXISTS names (
  person_id TEXT NOT NULL REFERENCES persons(id),
  ident     TEXT NOT NULL DEFAULT '',
  name      TEXT NOT NULL,
  name_key  TEXT NOT NULL DEFAULT '',
  source    TEXT NOT NULL,
  src       TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at        TEXT NOT NULL,
  PRIMARY KEY (person_id, ident, name, src)
);
CREATE INDEX IF NOT EXISTS names_key ON names(name_key);
CREATE TABLE IF NOT EXISTS facts (
  id         INTEGER PRIMARY KEY,
  person_id  TEXT NOT NULL REFERENCES persons(id),
  field      TEXT NOT NULL,
  value      TEXT NOT NULL,
  src        TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  by         TEXT NOT NULL,
  at         TEXT NOT NULL,
  retired_at TEXT
);
CREATE INDEX IF NOT EXISTS facts_person ON facts(person_id, field);
CREATE TABLE IF NOT EXISTS proposals (
  id          INTEGER PRIMARY KEY,
  a           TEXT NOT NULL REFERENCES persons(id),
  b           TEXT NOT NULL REFERENCES persons(id),
  rule        TEXT NOT NULL,
  rules       TEXT NOT NULL,
  first_seen  TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN {_sql_in(PROPOSAL_STATES)}),
  asked_at    TEXT,
  answered_at TEXT,
  answered_by TEXT,
  CHECK (a < b),
  UNIQUE (a, b)
);
CREATE INDEX IF NOT EXISTS proposals_status ON proposals(status);
CREATE TABLE IF NOT EXISTS vetoes (
  a  TEXT NOT NULL REFERENCES persons(id),
  b  TEXT NOT NULL REFERENCES persons(id),
  at TEXT NOT NULL,
  by TEXT NOT NULL,
  PRIMARY KEY (a, b),
  CHECK (a < b)
);
CREATE TABLE IF NOT EXISTS events (
  seq       INTEGER PRIMARY KEY AUTOINCREMENT,
  at        TEXT NOT NULL,
  kind      TEXT NOT NULL,
  actor     TEXT NOT NULL,
  person_id TEXT,
  other_id  TEXT,
  ident     TEXT,
  rule      TEXT,
  data      TEXT
);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, at);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'the people events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'the people events are append-only'); END;
CREATE TABLE IF NOT EXISTS org_organizations (
  id   TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  src  TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS org_units (
  id      TEXT PRIMARY KEY,
  name    TEXT NOT NULL,
  unit_of TEXT NOT NULL,
  src     TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at      TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS org_roles (
  id        TEXT PRIMARY KEY,
  name      TEXT NOT NULL,
  level     TEXT,
  level_src TEXT CHECK (level_src IS NULL OR level_src IN {_sql_in(LEVEL_SRCS)}),
  src       TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at        TEXT NOT NULL,
  CHECK ((level IS NULL) = (level_src IS NULL))
);
CREATE TABLE IF NOT EXISTS org_posts (
  id         TEXT PRIMARY KEY,
  post_in    TEXT NOT NULL,
  role       TEXT,
  held_by    TEXT REFERENCES persons(id),
  reports_to TEXT,
  level      TEXT,
  level_src  TEXT CHECK (level_src IS NULL OR level_src IN {_sql_in(LEVEL_SRCS)}),
  src        TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at         TEXT NOT NULL,
  CHECK ((level IS NULL) = (level_src IS NULL))
);
CREATE TABLE IF NOT EXISTS org_memberships (
  id           TEXT PRIMARY KEY,
  member       TEXT NOT NULL REFERENCES persons(id),
  organization TEXT NOT NULL,
  role         TEXT,
  member_start TEXT,
  member_end   TEXT,
  src          TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS org_reports_to (
  subject    TEXT NOT NULL,
  reports_to TEXT NOT NULL,
  src        TEXT NOT NULL CHECK (src IN {_SRC_IN}),
  at         TEXT NOT NULL,
  PRIMARY KEY (subject, reports_to)
);
"""
ORG_TABLES = ("org_organizations", "org_units", "org_roles", "org_posts", "org_memberships", "org_reports_to")


class Busy(RuntimeError):
    """Another build holds the store's build lock."""


def store_path() -> Path:
    """<private dir>/people/people.sqlite (neither created nor checked)."""
    return _ot.private_dir() / SHADOW_DIR / STORE_FILE


def _require_owner() -> None:
    if not owner_process():
        raise NotOwner(STORE_REFUSAL)


def _store_dir(create: bool) -> Path | None:
    """The store's folder, checked as every owner-private store's is: owned
    by this process's user, not a link, not writable by another, outside
    every resident tree. With `create` it is made 0700 (and set 0700 when
    it has group or other bits); otherwise None when it is missing."""
    d = _ot.private_dir() / SHADOW_DIR
    if _ot.inside_roots(d, _ot.resident_roots()):
        raise _ot.OwnerTrustError(f"{d} lies in the resident's space")
    if not create:
        if not os.path.lexists(d):
            return None
        _ot.check_owner_dir(d)
        return d
    _ensure_dir(d)
    if os.lstat(d).st_mode & 0o077:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _O_CLOEXEC)
        try:
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    return d


def _schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))


def _open_write() -> sqlite3.Connection:
    """The store for writing, created 0600 in its 0700 folder (owner only).
    Autocommit: every write goes through _tx."""
    _require_owner()
    path = _store_dir(create=True) / STORE_FILE
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    try:
        st = os.fstat(fd)
        if not (stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1):
            raise _ot.OwnerTrustError(f"{path} is not this process's own single-linked file")
        if st.st_mode & 0o777 != 0o600:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    _schema(conn)
    return conn


def _open_read() -> sqlite3.Connection | None:
    """The store read-only (owner only), None when there is none yet."""
    _require_owner()
    d = _store_dir(create=False)
    if d is None:
        return None
    path = d / STORE_FILE
    try:
        _ot.check_owner_file(path)
    except FileNotFoundError:
        return None
    if set(str(path)) & set("?#%"):
        raise _ot.OwnerTrustError("the people store's path holds a character a database address cannot carry")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    conn.execute("PRAGMA query_only=1")
    return conn


@contextlib.contextmanager
def _reading(conn: sqlite3.Connection | None):
    if conn is not None:
        yield conn
        return
    c = _open_read()
    try:
        yield c
    finally:
        if c is not None:
            c.close()


@contextlib.contextmanager
def _tx(conn: sqlite3.Connection):
    """One transaction: all of it or none of it."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


@contextlib.contextmanager
def _build_lock(d: Path):
    fd = os.open(d / BUILD_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("another build of the people store is running") from None
        yield
    finally:
        os.close(fd)


def _ts(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(text) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _qs(n: int) -> str:
    return ",".join("?" * n)


def _root(conn, pid: str | None) -> str | None:
    """The person `pid` ends at, following merged_into; None when unknown."""
    seen: set = set()
    while pid is not None and pid not in seen:
        seen.add(pid)
        row = conn.execute("SELECT merged_into FROM persons WHERE id = ?", (pid,)).fetchone()
        if row is None:
            return None
        if row[0] is None:
            return pid
        pid = row[0]
    return pid


_MEMBERS = ("WITH RECURSIVE m(id) AS (SELECT ? UNION SELECT p.id FROM persons p JOIN m ON p.merged_into = m.id) "
            "SELECT id FROM m")


def _members(conn, root: str) -> list[str]:
    """`root` and every person merged into it, at any depth."""
    return [r[0] for r in conn.execute(_MEMBERS, (root,))]


def _group_idents(conn, root: str) -> list[str]:
    ms = _members(conn, root)
    return [r[0] for r in conn.execute(
        f"SELECT ident FROM identifiers WHERE person_id IN ({_qs(len(ms))}) ORDER BY ident", ms)]


def _vetoed(conn, a: str, b: str) -> bool:
    """Whether the owner called any part of person `a` and any part of
    person `b` two people."""
    ma, mb = _members(conn, a), _members(conn, b)
    qa, qb = _qs(len(ma)), _qs(len(mb))
    return conn.execute(f"SELECT 1 FROM vetoes WHERE (a IN ({qa}) AND b IN ({qb})) OR (a IN ({qb}) AND b IN ({qa})) "
                        "LIMIT 1", ma + mb + mb + ma).fetchone() is not None


def _proposal_for(conn, a: str, b: str):
    """The first question between any part of `a` and any part of `b`:
    (id, status, rules) or None."""
    ma, mb = _members(conn, a), _members(conn, b)
    qa, qb = _qs(len(ma)), _qs(len(mb))
    return conn.execute(f"SELECT id, status, rules FROM proposals WHERE (a IN ({qa}) AND b IN ({qb})) "
                        f"OR (a IN ({qb}) AND b IN ({qa})) ORDER BY id LIMIT 1", ma + mb + mb + ma).fetchone()


def _event(conn, kind: str, actor: str, at: str, *, person: str | None = None, other: str | None = None,
           ident: str | None = None, rule: str | None = None, data: dict | None = None) -> int:
    cur = conn.execute("INSERT INTO events (at, kind, actor, person_id, other_id, ident, rule, data) "
                       "VALUES (?,?,?,?,?,?,?,?)",
                       (at, kind, actor, person, other, ident, rule,
                        json.dumps(data, sort_keys=True) if data is not None else None))
    return int(cur.lastrowid)


def _create_person(conn, *, kind: str, kind_src: str, created_src: str, at: str, actor: str,
                   name_only: bool = False, data: dict | None = None) -> str:
    while True:
        pid = "p_" + secrets.token_hex(8)
        if conn.execute("SELECT 1 FROM persons WHERE id = ?", (pid,)).fetchone() is None:
            break
    conn.execute("INSERT INTO persons (id, kind, kind_src, name_only, created_at, created_src, updated_at) "
                 "VALUES (?,?,?,?,?,?,?)", (pid, kind, kind_src, int(name_only), at, created_src, at))
    _event(conn, "create", actor, at, person=pid, data={"kind": kind, **(data or {})})
    return pid


def _keep_order(conn, roots) -> list[str]:
    """Which person a merge keeps, first: the owner's own, then one with an
    identifier over a name only, then the older, then the smaller id."""
    def key(pid):
        kind, created, name_only = conn.execute(
            "SELECT kind, created_at, name_only FROM persons WHERE id = ?", (pid,)).fetchone()
        return (kind != "self", name_only, created, pid)
    return sorted(set(roots), key=key)


def _rule_rank(rule: str) -> int:
    return STORE_RULES.index(rule) if rule in STORE_RULES else len(STORE_RULES)


# ── what a merge would carry (owner decision 1; recorded, not applied) ─

def _policy_holds(idents) -> dict:
    """What the owner's own policy files hold for these identifiers, read
    and never written (no store is adopted or seeded here): the keep list,
    the people he wrote to, his privacy rules by person, his per-person
    autonomy and the senders he moved back out of the admissions folder.
    A store that cannot be read is named in `unread`."""
    mails = {i: _split(i)[1] for i in idents if i.startswith("mail:")}
    out: dict = {"keep": {}, "engaged": [], "rules": [], "tiers": [], "restores": [], "unread": []}
    try:
        import remote_llm
        cfg = remote_llm.config()
        for i, a in mails.items():
            why = remote_llm.keep_reason(a, cfg)
            if why:
                out["keep"][i] = why
    except Exception:
        out["unread"].append("keep list")
    try:
        eng = _pr.load_engaged()
        out["engaged"] = sorted(i for i, a in mails.items() if a in eng)
    except Exception:
        out["unread"].append("engaged")
    try:
        data = _pr.read_store()
        for r in _pr.effective(data) if data is not None else []:
            if r.get("match") == "person" and _mail(r.get("value")) in mails:
                out["rules"].append({"id": r.get("id") or "", "level": r.get("level") or "",
                                     "ident": _mail(r.get("value"))})
    except Exception:
        out["unread"].append("privacy rules")
    try:
        import autonomy_tiers
        tiers = autonomy_tiers.read_store() or {}
        keys = {_mail(k) for k in (tiers.get("per_contact_overrides") or {}) if isinstance(k, str)}
        out["tiers"] = sorted(i for i in mails if i in keys)
    except Exception:
        out["unread"].append("autonomy tiers")
    try:
        import admissions_filter
        allowed = {_mail(a) for a in admissions_filter.load_state().get("allowed_senders") or []}
        out["restores"] = sorted(i for i in mails if i in allowed)
    except Exception:
        out["unread"].append("admissions")
    return out


def _would_carry(conn, keep: str, gone: str, *, by: str, policy=None) -> dict:
    """What the merge of `gone` into `keep` would carry across, by the
    owner's decisions, for the step that moves policy onto person ids. A
    keep crosses at once and only downward (the side with no keep gets
    it). His engagement, rules, tiers and restores cross only on his word;
    a merge by proof lists them under `waits_for_owner`. Nothing here
    changes a policy store: policy still reads its own files."""
    ka, kb = _group_idents(conn, keep), _group_idents(conn, gone)
    holds = (policy or _policy_holds)(ka + kb)
    side = {i: (keep, gone, kb) for i in ka}
    side.update({i: (gone, keep, ka) for i in kb})
    items: list = []

    def mails(xs):
        return [i for i in xs if i.startswith("mail:")]
    # A keep reaches every identifier of the other side, a Teams id too.
    kept_a = [i for i in ka if i in holds["keep"]]
    kept_b = [i for i in kb if i in holds["keep"]]
    if bool(kept_a) != bool(kept_b):
        frm, to, idents = side[(kept_a or kept_b)[0]]
        items.append({"what": "keep", "from": frm, "to": to, "idents": list(idents), "opens": False})
    # The rest is by address: it reaches the other side's addresses only.
    eng_a = [i for i in ka if i in holds["engaged"]]
    eng_b = [i for i in kb if i in holds["engaged"]]
    if bool(eng_a) != bool(eng_b):
        frm, to, idents = side[(eng_a or eng_b)[0]]
        items.append({"what": "engaged", "from": frm, "to": to, "idents": mails(idents), "opens": True})
    for r in holds["rules"]:
        if r["ident"] in side:
            frm, to, idents = side[r["ident"]]
            items.append({"what": "privacy rule", "id": r["id"], "level": r["level"], "from": frm, "to": to,
                          "idents": mails(idents), "opens": r["level"] in _pr.OPEN_LEVELS})
    for what, key in (("autonomy", "tiers"), ("restore", "restores")):
        for i in holds[key]:
            if i in side:
                frm, to, idents = side[i]
                items.append({"what": what, "ident": i, "from": frm, "to": to, "idents": mails(idents),
                              "opens": True})
    items = [x for x in items if x["idents"]]
    owner = str(by).startswith("owner")
    return {"carries": [x for x in items if owner or not x["opens"]],
            "waits_for_owner": [x for x in items if not owner and x["opens"]],
            "unread": holds["unread"], "policy_changed": False}


def _merge(conn, keep: str, gone: str, *, actor: str, rule: str, at: str, policy=None,
           proposal: int | None = None) -> int:
    """Point the whole person `gone` at `keep` (both roots): one field,
    one `merge` event with what it would carry. Returns the event's seq."""
    keep, gone = _root(conn, keep), _root(conn, gone)
    if keep is None or gone is None:
        raise ValueError("no such person")
    if keep == gone:
        raise ValueError("these are one person already")
    data: dict = {"would_carry": _would_carry(conn, keep, gone, by=actor, policy=policy)}
    if proposal is not None:
        data["proposal"] = proposal
    conn.execute("UPDATE persons SET merged_into = ?, updated_at = ? WHERE id = ? AND merged_into IS NULL",
                 (keep, at, gone))
    return _event(conn, "merge", actor, at, person=gone, other=keep, rule=rule, data=data)


def _veto(conn, x: str, y: str, *, at: str, by: str, data: dict | None = None) -> None:
    a, b = sorted((x, y))
    if a == b:
        return
    cur = conn.execute("INSERT OR IGNORE INTO vetoes (a, b, at, by) VALUES (?,?,?,?)", (a, b, at, by))
    if cur.rowcount:
        _event(conn, "veto", by, at, person=a, other=b, data=data)


def _owner_word(by: str) -> None:
    if not str(by or "").startswith("owner"):
        raise ValueError("only the owner's own word joins or parts two people (by='owner:...'); "
                         "code links on proof only, in build")


# ── merge, its undo and the owner's answers (no verb or lane calls them) ─

def merge(a: str, b: str, *, by: str, now: datetime | None = None, policy=None, rule: str = "owner") -> int:
    """The owner's word that `a` and `b` are one person: the one
    _keep_order puts second points at the other. Returns the merge
    event's seq. Owner process and `by="owner:..."` only."""
    _owner_word(by)
    conn = _open_write()
    try:
        with _tx(conn):
            ra, rb = _root(conn, a), _root(conn, b)
            if ra is None or rb is None:
                raise ValueError("no such person")
            if ra == rb:
                raise ValueError("these are one person already")
            keep, gone = _keep_order(conn, (ra, rb))
            return _merge(conn, keep, gone, actor=by, rule=rule, at=_ts(now or _now()), policy=policy)
    finally:
        conn.close()


def unmerge(merge_seq: int, *, by: str, now: datetime | None = None) -> int:
    """Undo one merge: clear the one field it set, write `unmerge`, and
    veto the pair, so it is never proposed again. Identifiers never
    moved, so nothing else changes. Returns the unmerge event's seq."""
    _owner_word(by)
    conn = _open_write()
    try:
        with _tx(conn):
            ev = conn.execute("SELECT kind, person_id, other_id, data FROM events WHERE seq = ?",
                              (int(merge_seq),)).fetchone()
            if ev is None or ev[0] != "merge":
                raise ValueError("no such merge")
            _kind, gone, keep, raw = ev
            row = conn.execute("SELECT merged_into FROM persons WHERE id = ?", (gone,)).fetchone()
            if row is None or row[0] != keep:
                raise ValueError("that merge is undone already")
            at = _ts(now or _now())
            data = json.loads(raw or "{}")
            conn.execute("UPDATE persons SET merged_into = NULL, updated_at = ? WHERE id = ?", (at, gone))
            seq = _event(conn, "unmerge", by, at, person=gone, other=keep,
                         data={"merge": int(merge_seq), "withdraws": data.get("would_carry")})
            _veto(conn, gone, keep, at=at, by=by, data={"unmerge": seq})
            if data.get("proposal") is not None:
                conn.execute("UPDATE proposals SET status = 'rejected', answered_at = ?, answered_by = ? "
                             "WHERE id = ?", (at, by, data["proposal"]))
            return seq
    finally:
        conn.close()


def _open_question(conn, proposal_id: int):
    row = conn.execute("SELECT a, b, rule, status FROM proposals WHERE id = ?", (int(proposal_id),)).fetchone()
    if row is None:
        raise ValueError("no such question")
    if row[3] != "open":
        raise ValueError("that question is answered")
    return row


def confirm(proposal_id: int, *, by: str, now: datetime | None = None, policy=None) -> int | None:
    """The owner's "Same person": merge the two persons of the question
    (the merge event names it) and mark it confirmed. Returns the merge
    event's seq, None when they had become one person already."""
    _owner_word(by)
    conn = _open_write()
    try:
        with _tx(conn):
            a, b, rule, _s = _open_question(conn, proposal_id)
            at = _ts(now or _now())
            ra, rb = _root(conn, a), _root(conn, b)
            seq = None
            if ra != rb:
                keep, gone = _keep_order(conn, (ra, rb))
                seq = _merge(conn, keep, gone, actor=by, rule=rule, at=at, policy=policy,
                             proposal=int(proposal_id))
            conn.execute("UPDATE proposals SET status = 'confirmed', answered_at = ?, answered_by = ? WHERE id = ?",
                         (at, by, int(proposal_id)))
            return seq
    finally:
        conn.close()


def reject(proposal_id: int, *, by: str, now: datetime | None = None) -> None:
    """The owner's "Different people": the question is rejected and the
    pair vetoed (the two persons as asked, and as they stand now), so no
    later build proposes it again."""
    _owner_word(by)
    conn = _open_write()
    try:
        with _tx(conn):
            a, b, _rule, _s = _open_question(conn, proposal_id)
            at = _ts(now or _now())
            conn.execute("UPDATE proposals SET status = 'rejected', answered_at = ?, answered_by = ? WHERE id = ?",
                         (at, by, int(proposal_id)))
            _veto(conn, a, b, at=at, by=by, data={"proposal": int(proposal_id)})
            _veto(conn, _root(conn, a), _root(conn, b), at=at, by=by, data={"proposal": int(proposal_id)})
    finally:
        conn.close()


# Forgetting a person (owner decision 6; not built): `forget(person, by)`
# goes here, owner shell only. It deletes the person's rows in every table
# of this store in one transaction (dropping and re-creating the events
# triggers inside it), leaves a tombstone (a hash of the id, the date, the
# counts), and lists the policy entries that name the person for the owner
# to edit. It does NOT rewrite the work record kept for training
# (item_work): forgetting a person changes the stores that describe people,
# never the record of the work.


# ── lookups for later steps (owner process; read-only and cheap) ─────

def reader():
    """One read-only connection for many lookups (`with people.reader() as
    conn:`); conn is None when there is no store. Owner process only."""
    return _reading(None)


def person_for(kind: str, value, *, conn: sqlite3.Connection | None = None) -> str | None:
    """The person an identifier belongs to, following merged_into to the
    end; None when the value is no identifier, the store does not hold it
    or there is no store. A resident process gets NotOwner."""
    i = ident(kind, value)
    with _reading(conn) as c:
        if not i or c is None:
            return None
        row = c.execute("SELECT person_id FROM identifiers WHERE ident = ?", (i,)).fetchone()
        return _root(c, row[0]) if row else None


def identifiers_of(person: str, *, conn: sqlite3.Connection | None = None) -> list[str]:
    """Every identifier of the whole person (merges followed both ways)."""
    with _reading(conn) as c:
        root = _root(c, person) if c is not None else None
        return _group_idents(c, root) if root else []


def names_of(person: str, *, conn: sqlite3.Connection | None = None) -> list[str]:
    """The whole person's name forms, each once: the owner's first, then a
    directory's or a header's, then a lane's, then a model's."""
    with _reading(conn) as c:
        root = _root(c, person) if c is not None else None
        if not root:
            return []
        ms = _members(c, root)
        rows = c.execute(f"SELECT name, src, at FROM names WHERE person_id IN ({_qs(len(ms))})", ms).fetchall()
    rows.sort(key=lambda r: (SRC_RANK.get(r[1], len(STORE_SRCS)), r[2], r[0]))
    return list(dict.fromkeys(r[0] for r in rows))


def kind_of(person: str, *, conn: sqlite3.Connection | None = None) -> str | None:
    """person, service or self, of the whole person; None when unknown."""
    with _reading(conn) as c:
        root = _root(c, person) if c is not None else None
        if not root:
            return None
        return c.execute("SELECT kind FROM persons WHERE id = ?", (root,)).fetchone()[0]


# ── a person an item is about (owner decision 2) ─────────────────────

def _propose_c4(conn, pid: str, at: str, n: Counter, actor: str) -> None:
    """C4: a name-only person's full name equal to a name of exactly one
    person with an address is a question, never a link."""
    me = _root(conn, pid)
    keys = sorted({r[0] for r in conn.execute(
        "SELECT name_key FROM names WHERE person_id = ? AND name_key <> ''", (pid,))})
    for k in keys:
        hits = set()
        for (q,) in conn.execute("SELECT DISTINCT n.person_id FROM names n JOIN identifiers i "
                                 "ON i.person_id = n.person_id WHERE n.name_key = ? AND i.kind = 'mail'", (k,)):
            r = _root(conn, q)
            if r and r != me:
                hits.add(r)
        if len(hits) == 1:
            _propose(conn, pid, hits.pop(), ["C4"], at, n, actor)


def ensure_person(*, name_form: str, about: bool = True, src: str = "model", by: str = "code:item",
                  now: datetime | None = None) -> str:
    """The person an item is about, from a name alone (owner decision 2):
    the name-only record of that full name when one exists (so later
    items about them join up), else a new one. A name-only person has no
    identifier; it joins a person with an address only through a C4
    question the owner answers, never by code. A one-word name always
    makes a new record and is never proposed. Returns the person id."""
    if not about:
        raise ValueError("a name alone makes a person only for the person an item is about")
    if src not in STORE_SRCS:
        raise ValueError(f"src is one of {', '.join(STORE_SRCS)}")
    name = " ".join(str(name_form or "").split())[:NAME_MAX]
    if not re.search(r"[^\W\d_]", name):
        raise ValueError("no name to keep")
    key = _pr.name_key(name)
    at = _ts(now or _now())
    conn = _open_write()
    try:
        with _tx(conn):
            if key:
                row = conn.execute("SELECT p.id FROM persons p JOIN names n ON n.person_id = p.id "
                                   "WHERE p.name_only = 1 AND n.name_key = ? ORDER BY p.created_at, p.id LIMIT 1",
                                   (key,)).fetchone()
                if row:
                    return row[0]
            pid = _create_person(conn, kind="person", kind_src="code", created_src=src, at=at, actor=by,
                                 name_only=True, data={"about": True})
            conn.execute("INSERT INTO names (person_id, ident, name, name_key, source, src, at) "
                         "VALUES (?, '', ?, ?, 'about', ?, ?)", (pid, name, key, src, at))
            if key:
                _propose_c4(conn, pid, at, Counter(), by)
            return pid
    finally:
        conn.close()


# ── the build ────────────────────────────────────────────────────────

def _best(sightings) -> dict:
    """{identifier: (src, source)}: the best word on it (STORE_SRCS order),
    then the first source in SOURCES order."""
    best: dict = {}

    def offer(i, s, source):
        if not i:
            return
        key = (SRC_RANK.get(s, len(STORE_SRCS)), SOURCES.index(source) if source in SOURCES else len(SOURCES))
        if i not in best or key < best[i][0]:
            best[i] = (key, s if s in STORE_SRCS else "code", source)
    for x in sightings:
        offer(x.ident, x.src, x.source)
        offer(x.also, x.src, x.source)
    return {i: (s, source) for i, (_k, s, source) in best.items()}


def _chunks(items: list, size: int):
    size = max(1, int(size))
    for k in range(0, len(items), size):
        yield items[k:k + size]


def _apply_person(conn, p: Person, best: dict, at: str, n: Counter, policy) -> None:
    """One graph person into the store: its new identifiers on the person
    that already holds one of them (a link by proof), or on a new person;
    persons the proof joins are merged by code, unless the owner vetoed
    the pair; a lane's address a header confirms gets src header."""
    have = {}
    for i in p.idents:
        row = conn.execute("SELECT person_id, src FROM identifiers WHERE ident = ?", (i,)).fetchone()
        if row:
            have[i] = row
    proof = "self" if p.kind == "self" else "P2"
    roots = {r for r in (_root(conn, pid) for pid, _s in have.values()) if r}
    created = False
    if p.kind == "self":
        row = conn.execute("SELECT id FROM persons WHERE kind = 'self'").fetchone()
        target = _root(conn, row[0]) if row else None
        if target is None:
            target = _create_person(conn, kind="self", kind_src="owner", created_src="owner", at=at,
                                    actor=BUILD_ACTOR)
            created = True
    elif roots:
        target = _keep_order(conn, roots)[0]
    else:
        src = min((best.get(i, ("code", ""))[0] for i in p.idents), key=lambda s: SRC_RANK.get(s, 99))
        target = _create_person(conn, kind=p.kind, kind_src="code", created_src=src, at=at, actor=BUILD_ACTOR)
        created = True
    n["persons"] += created
    for r in _keep_order(conn, roots - {target}):
        if _vetoed(conn, target, r):
            n["proof_vetoed"] += 1
            continue
        _merge(conn, target, r, actor=BUILD_ACTOR, rule=proof, at=at, policy=policy)
        n["merges"] += 1
    first = created and p.kind != "self"
    for i in p.idents:
        s, source = best.get(i, ("code", ""))
        if i in have:
            old = have[i][1]
            if SRC_RANK.get(s, 99) < SRC_RANK.get(old, 99):
                conn.execute("UPDATE identifiers SET src = ?, updated_at = ? WHERE ident = ?", (s, at, i))
                _event(conn, "src", BUILD_ACTOR, at, person=have[i][0], ident=i, data={"from": old, "to": s})
                n["src_raised"] += 1
            continue
        rule = "P1" if first else proof
        first = False
        conn.execute("INSERT INTO identifiers (ident, kind, person_id, source, first_seen, src, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (i, _split(i)[0], target, source, at, s, at))
        _event(conn, "link", BUILD_ACTOR, at, person=target, ident=i, rule=rule, data={"source": source, "src": s})
        n["identifiers"] += 1
        n[f"link:{rule}"] += 1
    if not created and p.kind != "self":
        kind, kind_src = conn.execute("SELECT kind, kind_src FROM persons WHERE id = ?", (target,)).fetchone()
        if kind_src == "code" and kind != p.kind and set(_group_idents(conn, target)) == set(p.idents):
            conn.execute("UPDATE persons SET kind = ?, updated_at = ? WHERE id = ?", (p.kind, at, target))
            _event(conn, "kind", BUILD_ACTOR, at, person=target, data={"from": kind, "to": p.kind})
            n["kind_changed"] += 1


def _propose(conn, pa: str, pb: str, rules, at: str, n: Counter, actor: str) -> int | None:
    """An open question between the whole persons of `pa` and `pb`, unless
    they are one person, the owner vetoed the pair, or a question between
    them exists in any state (an answered one is never reopened). Returns
    its id."""
    ra, rb = _root(conn, pa), _root(conn, pb)
    if ra is None or rb is None:
        return None
    if ra == rb:
        n["one_person"] += 1
        return None
    a, b = sorted((ra, rb))
    if _vetoed(conn, a, b):
        n["vetoed"] += 1
        return None
    rules = sorted(set(rules), key=_rule_rank)
    have = _proposal_for(conn, a, b)
    if have:
        qid, status, old = have
        merged = sorted(set(old.split(",")) | set(rules), key=_rule_rank)
        if status == "open" and merged != old.split(","):
            conn.execute("UPDATE proposals SET rules = ? WHERE id = ?", (",".join(merged), qid))
        n["known"] += 1
        return qid
    cur = conn.execute("INSERT INTO proposals (a, b, rule, rules, first_seen, status) VALUES (?,?,?,?,?, 'open')",
                       (a, b, rules[0], ",".join(rules), at))
    qid = int(cur.lastrowid)
    _event(conn, "propose", actor, at, person=a, other=b, rule=rules[0], data={"proposal": qid, "rules": rules})
    n["proposals"] += 1
    for r in rules:
        n[f"propose:{r}"] += 1
    return qid


def _apply(conn, src: Sources, g: Graph, now: datetime, *, batch: int = BATCH, policy=None) -> Counter:
    """The build's writes, one transaction per batch: the owner's own
    person first, then every other graph person, the name forms, the
    graph's questions and the C4 questions of name-only persons."""
    at = _ts(now)
    n: Counter = Counter()
    best = _best(src.sightings)
    persons = sorted(g.persons.values(), key=lambda p: (p.kind != "self", p.key))
    for chunk in _chunks(persons, batch):
        with _tx(conn):
            for p in chunk:
                _apply_person(conn, p, best, at, n, policy)
    forms: dict = {}
    for s in src.sightings:
        name = " ".join(str(s.name or "").split())[:NAME_MAX]
        if not s.ident or not name or s.src not in STORE_SRCS:
            continue
        rank = SOURCES.index(s.source) if s.source in SOURCES else len(SOURCES)
        k = (s.ident, name, s.src)
        if k not in forms or rank < forms[k][0]:
            forms[k] = (rank, s.source)
    for chunk in _chunks(sorted(forms.items()), batch):
        with _tx(conn):
            for (i, name, s), (_r, source) in chunk:
                row = conn.execute("SELECT person_id FROM identifiers WHERE ident = ?", (i,)).fetchone()
                if row is None:
                    continue
                cur = conn.execute("INSERT OR IGNORE INTO names (person_id, ident, name, name_key, source, src, at) "
                                   "VALUES (?,?,?,?,?,?,?)", (row[0], i, name, _pr.name_key(name), source, s, at))
                n["names"] += cur.rowcount
    pairs: dict = defaultdict(set)
    for q in g.proposals:
        pairs[(q.a, q.b)].add(q.rule)
    for chunk in _chunks(sorted(pairs.items()), batch):
        with _tx(conn):
            for (a, b), rules in chunk:
                ra = conn.execute("SELECT person_id FROM identifiers WHERE ident = ?", (a,)).fetchone()
                rb = conn.execute("SELECT person_id FROM identifiers WHERE ident = ?", (b,)).fetchone()
                if ra and rb:
                    _propose(conn, ra[0], rb[0], rules, at, n, BUILD_ACTOR)
    name_only = [r[0] for r in conn.execute(
        "SELECT id FROM persons WHERE name_only = 1 AND merged_into IS NULL ORDER BY id").fetchall()]
    for chunk in _chunks(name_only, batch):
        with _tx(conn):
            for pid in chunk:
                _propose_c4(conn, pid, at, n, BUILD_ACTOR)
    return n


def store_counts(conn) -> dict:
    """The store in counts only: people (persons not merged into another),
    by kind, name-only, with two or more identifiers; identifiers by kind;
    name forms; questions by state and the open ones by rule; vetoes;
    events; the ORG tables."""
    persons = conn.execute("SELECT id, kind, merged_into, name_only FROM persons").fetchall()
    parent = {pid: m for pid, _k, m, _n in persons}

    def root(pid):
        seen = set()
        while parent.get(pid) and pid not in seen:
            seen.add(pid)
            pid = parent[pid]
        return pid
    per_root: Counter = Counter()
    kinds: Counter = Counter()
    for i, pid in conn.execute("SELECT ident, person_id FROM identifiers"):
        per_root[root(pid)] += 1
        kinds[_split(i)[0]] += 1
    roots = [(pid, k, n_) for pid, k, m, n_ in persons if m is None]
    by_status = dict(conn.execute("SELECT status, COUNT(*) FROM proposals GROUP BY status").fetchall())
    open_rules = Counter(r for (r,) in conn.execute("SELECT rule FROM proposals WHERE status = 'open'"))
    return {
        "persons": len(persons), "people": len(roots), "merged": len(persons) - len(roots),
        "kinds": {k: sum(1 for _p, kk, _n in roots if kk == k) for k in PERSON_KINDS},
        "name_only": sum(1 for pid, _k, n_ in roots if n_ and not per_root.get(pid)),
        "two_or_more_identifiers": sum(1 for pid, _k, _n in roots if per_root.get(pid, 0) >= 2),
        "identifiers": {k: kinds.get(k, 0) for k in KINDS},
        "names": conn.execute("SELECT COUNT(*) FROM names").fetchone()[0],
        "facts": conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
        "proposals": {s: by_status.get(s, 0) for s in PROPOSAL_STATES},
        "open_by_rule": {r: open_rules.get(r, 0) for r in STORE_RULES},
        "vetoes": conn.execute("SELECT COUNT(*) FROM vetoes").fetchone()[0],
        "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
        "org": {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ORG_TABLES},
    }


def _writes(n: Counter) -> dict:
    return {"persons": n["persons"], "identifiers": n["identifiers"], "names": n["names"],
            "links": {r: n[f"link:{r}"] for r in ("P1", "P2", "self")},
            "merges_by_proof": n["merges"], "proof_vetoed": n["proof_vetoed"], "src_raised": n["src_raised"],
            "kind_changed": n["kind_changed"],
            "proposals": {"pairs": n["proposals"], **{r: n[f"propose:{r}"] for r in STORE_RULES}},
            "proposals_known": n["known"], "proposals_vetoed": n["vetoed"], "proposals_one_person": n["one_person"]}


def build(*, dry_run: bool = False, now: datetime | None = None, sources: Sources | None = None,
          batch: int = BATCH, policy=None) -> dict:
    """Build or refresh the store from the sources (read_sources), by
    proof only; counts only come back. With `dry_run` the same writes run
    on a copy in memory (the store, when there is one, is read, never
    opened for writing) and the counts say what a build would write.
    Owner process only (NotOwner); Busy when another build runs."""
    _require_owner()
    now = now or _now()
    if dry_run:
        src = sources if sources is not None else read_sources(True)
        g = graph(src.sightings)
        mem = sqlite3.connect(DRY_RUN_DB, uri=True, isolation_level=None)
        try:
            ro = _open_read()
            had = ro is not None
            if ro is not None:
                try:
                    ro.backup(mem)
                finally:
                    ro.close()
            mem.execute("PRAGMA foreign_keys=ON")
            _schema(mem)
            n = _apply(mem, src, g, now, batch=batch, policy=policy)
            after = store_counts(mem)
        finally:
            mem.close()
        return _build_report(src, n, after, dry_run=True, store="present" if had else "none")
    d = _store_dir(create=True)
    with _build_lock(d):
        had = os.path.lexists(d / STORE_FILE)
        src = sources if sources is not None else read_sources(True)
        g = graph(src.sightings)
        conn = _open_write()
        try:
            n = _apply(conn, src, g, now, batch=batch, policy=policy)
            after = store_counts(conn)
        finally:
            conn.close()
    return _build_report(src, n, after, dry_run=False, store="present" if had else "created")


def _build_report(src: Sources, n: Counter, after: dict, *, dry_run: bool, store: str) -> dict:
    return {"dry_run": dry_run, "store": store, "sources": dict(src.status),
            "sources_skipped": sum(1 for v in src.status.values() if v != "read"),
            "writes": _writes(n), "after": after}


def build_lines(rep: dict) -> list[str]:
    """A build's report in plain lines: numbers and fixed words only."""
    w, a = rep["writes"], rep["after"]
    verb = "would write" if rep["dry_run"] else "wrote"
    p = w["proposals"]
    head = ("a dry run: nothing was written" if rep["dry_run"]
            else {"created": "the store was created", "present": "the store was refreshed"}.get(rep["store"], ""))
    if rep["dry_run"]:
        head += "; the store " + ("exists" if rep["store"] == "present" else "does not exist yet")
    out = [
        head,
        "sources: " + ", ".join(f"{k} {rep['sources'][k]}" for k in SOURCES if k in rep["sources"])
        + f" ({rep['sources_skipped']} skipped)",
        f"{verb}: {_n(w['persons'], 'person', 'people')}, {_n(w['identifiers'], 'identifier')} "
        f"(P1 {w['links']['P1']}, P2 {w['links']['P2']}, self {w['links']['self']}), "
        f"{_n(w['names'], 'name form')}; {_n(w['merges_by_proof'], 'merge', 'merges')} by proof "
        f"({w['proof_vetoed']} held back by your answer); "
        f"{_n(w['src_raised'], 'identifier')} confirmed by a header, {_n(w['kind_changed'], 'kind')} changed",
        f"questions {'to record' if rep['dry_run'] else 'recorded'}: {p['pairs']} "
        f"(C1 {p['C1']}, C2 {p['C2']}, C3 {p['C3']}, C5 {p['C5']}, C4 {p['C4']}); "
        f"{w['proposals_known']} known already, {w['proposals_vetoed']} answered no before, "
        f"{w['proposals_one_person']} already one person",
        f"the store {'would hold' if rep['dry_run'] else 'holds'}: {_n(a['people'], 'person', 'people')} "
        f"({_n(a['kinds']['person'], 'person', 'people')}, "
        f"{_n(a['kinds']['service'], 'office or system', 'offices or systems')}, {a['kinds']['self']} the owner, "
        f"{a['name_only']} by name only; {a['two_or_more_identifiers']} with two or more identifiers), "
        f"{a['identifiers']['mail']} mail and {_n(a['identifiers']['teams'], 'Teams identifier')}, "
        f"{_n(a['names'], 'name form')}",
        f"  questions: {a['proposals']['open']} open, {a['proposals']['confirmed']} confirmed, "
        f"{a['proposals']['rejected']} rejected; {_n(a['vetoes'], 'veto', 'vetoes')}, {a['merged']} merged; "
        f"{_n(a['events'], 'event')}",
    ]
    return out


def store_diff(g: Graph, h) -> dict | None:
    """How the store differs from the fresh graph `g`, for the shadow:
    the identifiers it lacks and the questions it has not recorded (each
    salted with `h`, keyed as the shadow's own would_propose line), and
    counts. None when there is no store."""
    conn = _open_read()
    if conn is None:
        return None
    try:
        person_of = dict(conn.execute("SELECT ident, person_id FROM identifiers").fetchall())
        new_idents = sorted(h(_split(i)[0], i) for i in g.person_of if i not in person_of)
        pairs: dict = defaultdict(list)
        for q in g.proposals:
            pairs[(q.a, q.b)].append(q.rule)
        new_props = []
        for (a, b), rules in sorted(pairs.items()):
            pa, pb = person_of.get(a), person_of.get(b)
            if pa and pb:
                ra, rb = _root(conn, pa), _root(conn, pb)
                if ra == rb or _vetoed(conn, ra, rb) or _proposal_for(conn, ra, rb):
                    continue
            new_props += [(r, h("pair", a + "|" + b)) for r in sorted(rules)]
        c = store_counts(conn)
        return {"new_idents": new_idents, "new_proposals": new_props,
                "counts": {"people": c["people"], "identifiers": sum(c["identifiers"].values()),
                           "open_proposals": c["proposals"]["open"], "new_identifiers": len(new_idents),
                           "new_proposals": len({k for _r, k in new_props})}}
    finally:
        conn.close()


# ── the merge questions' pace (owner decision 3) ─────────────────────

def _row_counts() -> dict:
    """{identifier: (open core rows, all core rows)} by sender, read-only."""
    try:
        conn = _ro(_led.DB_PATH)
    except _Missing:
        return {}
    try:
        out: dict = defaultdict(lambda: [0, 0])
        for fe, status in _rows(conn, f"SELECT from_email, status FROM ledger WHERE {_led.CORE_ROW_SQL} "
                                      "AND from_email IS NOT NULL AND from_email <> ''"):
            i = _mail(fe)
            if i:
                out[i][1] += 1
                out[i][0] += status in _led.OPEN_STATUSES
        return {k: (v[0], v[1]) for k, v in out.items()}
    except _Missing:
        return {}
    finally:
        conn.close()


def _candidates(conn) -> list[dict]:
    """The open questions still worth asking: two persons that are not one
    yet and that the owner has not called two people, one per pair."""
    out, seen = [], set()
    for qid, a, b, rule, rules, first_seen, asked_at in conn.execute(
            "SELECT id, a, b, rule, rules, first_seen, asked_at FROM proposals WHERE status = 'open' ORDER BY id"):
        ra, rb = _root(conn, a), _root(conn, b)
        if ra is None or rb is None or ra == rb:
            continue
        pair = tuple(sorted((ra, rb)))
        if pair in seen or _vetoed(conn, *pair):
            continue
        seen.add(pair)
        out.append({"id": qid, "a": pair[0], "b": pair[1], "rule": rule, "rules": rules.split(","),
                    "first_seen": first_seen, "asked_at": asked_at,
                    "_idents": _group_idents(conn, pair[0]) + _group_idents(conn, pair[1])})
    return out


def next_proposal(now: datetime, *, rows: dict | None = None) -> dict | None:
    """The one "Same person?" question to show at `now`, or None: at most
    ASK_PER_DAY a day (the day of `now` in its own zone) and ASK_PER_WEEK in
    the seven days up to `now`, counted from the `ask` events. A question
    asked today and not yet answered stays the day's question. Otherwise
    the order: never asked before asked and left unanswered; then the
    pairs that touch the most open obligations (core rows whose sender is
    an identifier of either person), so an answer first joins up live
    work; then the most rows in all; then the most rules that agree; then
    the oldest. `rows` is {identifier: (open, all)} (the ledger's when
    None). Returns ids and counts only (mark_asked records the asking)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    conn = _open_read()
    if conn is None:
        return None
    try:
        cands = _candidates(conn)
        asks = [t for t in (_when(r[0]) for r in conn.execute("SELECT at FROM events WHERE kind = 'ask'")) if t]
    finally:
        conn.close()
    if not cands:
        return None
    tz, today = now.tzinfo, now.date()

    def weigh(c):
        idents = c.pop("_idents")
        c["open_rows"] = sum(rows.get(i, (0, 0))[0] for i in idents)
        c["rows"] = sum(rows.get(i, (0, 0))[1] for i in idents)
        return c
    for c in cands:
        t = _when(c["asked_at"])
        if t and t.astimezone(tz).date() == today:
            rows = rows if rows is not None else _row_counts()
            return weigh(c)
    if sum(1 for t in asks if t.astimezone(tz).date() == today) >= ASK_PER_DAY:
        return None
    if sum(1 for t in asks if now - ASK_WEEK < t <= now) >= ASK_PER_WEEK:
        return None
    rows = rows if rows is not None else _row_counts()
    cands = [weigh(c) for c in cands]
    cands.sort(key=lambda c: (c["asked_at"] is not None, -c["open_rows"], -c["rows"], -len(c["rules"]),
                              c["first_seen"], c["id"]))
    return cands[0]


def mark_asked(proposal_id: int, now: datetime) -> None:
    """Record that the question was shown to the owner at `now` (its
    asked_at and one `ask` event, which the pace counts)."""
    conn = _open_write()
    try:
        with _tx(conn):
            a, b, _rule, _s = _open_question(conn, proposal_id)
            at = _ts(now)
            conn.execute("UPDATE proposals SET asked_at = ? WHERE id = ?", (at, int(proposal_id)))
            _event(conn, "ask", "code:pace", at, person=a, other=b, data={"proposal": int(proposal_id)})
    finally:
        conn.close()


# ── the owner's command line ─────────────────────────────────────────

def _refuse() -> int:
    print("people.py reads the owner's own stores: run it as the owner.", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="People: one identity per person (owner only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("census", help="counts only: identifiers, links, proposals, coverage")
    c.add_argument("--json", action="store_true")
    r = sub.add_parser("report", help="the shadow's counts")
    r.add_argument("--days", type=int, default=7)
    r.add_argument("--json", action="store_true")
    d = sub.add_parser("directory-probe", help="which directory reads the sign-in allows (no network)")
    d.add_argument("--json", action="store_true")
    sub.add_parser("shadow", help="one shadow run now (the briefing run starts it once a day)")
    b = sub.add_parser("build", help="build or refresh the people store: links by proof only, questions "
                                     "stored and never applied (counts only)")
    b.add_argument("--dry-run", action="store_true", help="say what a build would write; write nothing")
    b.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not owner_process():
        return _refuse()
    if args.cmd == "shadow":
        now = _now()
        try:
            print(_n(len(shadow(now=now)), "line"))
        except Exception as e:
            _note_failure(e, now)
            print(f"people.py shadow failed: {type(e).__name__}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "build":
        try:
            rep = build(dry_run=args.dry_run)
        except Busy:
            print("Another build of the people store is running; this one wrote nothing.")
            return 0
        except Exception as e:
            print(f"people.py build failed: {type(e).__name__}", file=sys.stderr)
            return 1
        print(json.dumps(rep, indent=2, sort_keys=True) if args.json else "\n".join(build_lines(rep)))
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
        print("\n".join(report_lines(rep)))
        return 0
    rep = directory_probe()
    print(json.dumps(rep, indent=2, sort_keys=True) if args.json else "\n".join(probe_lines(rep)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
