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
    people.py build [--dry-run] [--json]   build or refresh the store (counts only);
                                        it also gives a person to each row's link
                                        that has none yet (fill_links)
    people.py link-items [--dry-run | --apply] [--json]
                                        the backfill of the rows' people
                                        (item_people), a dry run by default

The rows' people (docs/ARCHITECTURE.md, "People: the links to rows"):
ledger.lodge's people step (lodge_links) and the owner's backfill
(link_items) work out who a row involves from structure (row_links), and
the owner's processes give each link its person (_resolve): code decides
identity, the local model's record only names a role. ledger.write_people
writes them. people_of, items_of, people_part (the item context) and
counterparts (the item tree's R2) read them, owner process only; no
decision reads them.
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
    """The owner's addresses through mail_tagger's and the admissions
    filter's names for institution.owner_addresses, which agree unless a
    test gives each its own; a disagreement is counted."""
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


def _clean_name(name_form) -> str:
    name = " ".join(str(name_form or "").split())[:NAME_MAX]
    if not re.search(r"[^\W\d_]", name):
        raise ValueError("no name to keep")
    return name


def _named(conn, name: str, kind: str, src: str, by: str, at: str, n: Counter) -> str:
    """The name-only person of `kind` with that full name when one exists
    (so later items about them join up), else a new one, with a C4
    question when a person with an address has that name. A one-word name
    always makes a new record and is never asked about."""
    key = _pr.name_key(name)
    if key:
        row = conn.execute("SELECT p.id FROM persons p JOIN names n ON n.person_id = p.id "
                           "WHERE p.name_only = 1 AND p.kind = ? AND n.name_key = ? "
                           "ORDER BY p.created_at, p.id LIMIT 1", (kind, key)).fetchone()
        if row:
            return row[0]
    about = kind != "service"
    pid = _create_person(conn, kind=kind, kind_src="code", created_src=src, at=at, actor=by,
                         name_only=True, data={"about": True} if about else {"owed_to": True})
    conn.execute("INSERT INTO names (person_id, ident, name, name_key, source, src, at) "
                 "VALUES (?, '', ?, ?, ?, ?, ?)", (pid, name, key, "about" if about else "owed_to", src, at))
    n["named"] += 1
    if key:
        _propose_c4(conn, pid, at, n, by)
    return pid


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
    name = _clean_name(name_form)
    at = _ts(now or _now())
    conn = _open_write()
    try:
        with _tx(conn):
            return _named(conn, name, "person", src, by, at, Counter())
    finally:
        conn.close()


def ensure_service(*, name_form: str, src: str = "model", by: str = "code:item",
                   now: datetime | None = None) -> str:
    """An office or a system an item is owed to (role owed_to: a portal, a
    program, a journal's office), from a name alone: a name-only person of
    kind `service`, the one of that full name when it exists, else a new
    one, joined to anyone only through a C4 question. Returns its id."""
    if src not in STORE_SRCS:
        raise ValueError(f"src is one of {', '.join(STORE_SRCS)}")
    name = _clean_name(name_form)
    at = _ts(now or _now())
    conn = _open_write()
    try:
        with _tx(conn):
            return _named(conn, name, "service", src, by, at, Counter())
    finally:
        conn.close()


def _open_existing() -> sqlite3.Connection | None:
    """The store for writing when it exists, None before the first build:
    nothing but the build creates it. Owner process only."""
    _require_owner()
    d = _store_dir(create=False)
    if d is None or not os.path.lexists(d / STORE_FILE):
        return None
    return _open_write()


def _ensure_ident(conn, i: str, *, name: str = "", src: str, by: str, at: str, n: Counter) -> str | None:
    """The person identifier `i` belongs to (merges followed), in conn's
    transaction: a new person of that one identifier (P1) when the store
    lacks it, `service` by structure when its local part is role-shaped
    and no full name comes with it. A better src raises the identifier's,
    nothing lowers it; a name form given is kept on it."""
    kind = _split(i)[0]
    if kind not in KINDS:
        return None
    row = conn.execute("SELECT person_id, src FROM identifiers WHERE ident = ?", (i,)).fetchone()
    if row is not None:
        own = row[0]
        if SRC_RANK.get(src, 99) < SRC_RANK.get(row[1], 99):
            conn.execute("UPDATE identifiers SET src = ?, updated_at = ? WHERE ident = ?", (src, at, i))
            _event(conn, "src", by, at, person=own, ident=i, data={"from": row[1], "to": src})
            n["src_raised"] += 1
    else:
        role_shaped = kind == "mail" and bool(ROLE_WORDS.match(_local_host(i)[0]))
        pkind = "service" if role_shaped and not _pr.name_key(name) else "person"
        own = _create_person(conn, kind=pkind, kind_src="code", created_src=src, at=at, actor=by)
        conn.execute("INSERT INTO identifiers (ident, kind, person_id, source, first_seen, src, updated_at) "
                     "VALUES (?,?,?,?,?,?,?)", (i, kind, own, "lodge", at, src, at))
        _event(conn, "link", by, at, person=own, ident=i, rule="P1", data={"source": "lodge", "src": src})
        n["persons"] += 1
        n["identifiers"] += 1
    clean = " ".join(str(name or "").split())[:NAME_MAX]
    if clean and re.search(r"[^\W\d_]", clean):
        cur = conn.execute("INSERT OR IGNORE INTO names (person_id, ident, name, name_key, source, src, at) "
                           "VALUES (?,?,?,?,?,?,?)", (own, i, clean, _pr.name_key(clean), "lodge", src, at))
        n["names"] += cur.rowcount
    return _root(conn, own)


def ensure_ident(kind: str, value, *, name_form: str = "", src: str = "header", by: str = "code:lodge",
                 now: datetime | None = None) -> str | None:
    """The person of an identifier first seen at lodge: the store's person
    for it, or a new person of that one identifier (P1, the rule every
    address follows). `src` is whose word the identifier is (STORE_SRCS:
    `header` when a message is behind it, `assistant` for an address a
    lane typed). None when the value is no identifier or there is no store
    yet (the build makes it; this never does). Owner process only."""
    i = ident(kind, value)
    if src not in STORE_SRCS:
        raise ValueError(f"src is one of {', '.join(STORE_SRCS)}")
    if not i:
        return None
    conn = _open_existing()
    if conn is None:
        return None
    try:
        with _tx(conn):
            return _ensure_ident(conn, i, name=name_form, src=src, by=by, at=_ts(now or _now()), n=Counter())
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
        mem = _memory_db()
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
            links = _fill_for_build(mem, dry_run=True, now=now)
            after = store_counts(mem)
        finally:
            mem.close()
        return _build_report(src, n, after, dry_run=True, store="present" if had else "none", links=links)
    d = _store_dir(create=True)
    with _build_lock(d):
        had = os.path.lexists(d / STORE_FILE)
        src = sources if sources is not None else read_sources(True)
        g = graph(src.sightings)
        conn = _open_write()
        try:
            n = _apply(conn, src, g, now, batch=batch, policy=policy)
            links = _fill_for_build(conn, dry_run=False, now=now)
            after = store_counts(conn)
        finally:
            conn.close()
    return _build_report(src, n, after, dry_run=False, store="present" if had else "created", links=links)


def _fill_for_build(store, *, dry_run: bool, now: datetime) -> dict:
    """The build's pass over the rows' links no person is on yet
    (fill_links); its failure never fails the build."""
    try:
        return fill_links(store, dry_run=dry_run, now=now)
    except Exception as e:
        print(f"people.py build: the links were not filled: {type(e).__name__}", file=sys.stderr)
        return {"error": type(e).__name__}


def _memory_db() -> sqlite3.Connection:
    """The dry runs' copy of the store: a database in memory only."""
    mem = sqlite3.connect(DRY_RUN_DB, uri=True, isolation_level=None)
    return mem


def _build_report(src: Sources, n: Counter, after: dict, *, dry_run: bool, store: str,
                  links: dict | None = None) -> dict:
    return {"dry_run": dry_run, "store": store, "sources": dict(src.status),
            "sources_skipped": sum(1 for v in src.status.values() if v != "read"),
            "writes": _writes(n), "after": after, "links": links or {}}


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
    lk = rep.get("links") or {}
    if lk.get("error"):
        out.append(f"the rows' links were not filled ({lk['error']})")
    elif lk.get("links"):
        out.append(f"the rows' links with no person yet: {_n(lk['links'], 'link')} on {_n(lk['rows'], 'row')}; "
                   f"given a person: {lk['filled']}; left out as the owner himself: {lk['removed']}; "
                   f"with no person still: {lk['unresolved']}")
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


# ── a row's people (item_people; docs/ARCHITECTURE.md, "People: the links to rows") ─
# Who a row involves comes from structure, never from a model deciding who
# a person is. The model's record names a role (the letter's person, its
# destinations, the work's counterpart); code decides identity: a name
# reaches a person with an address only when the thread's own headers pair
# that name with exactly one address, and any other name makes a name-only
# person (ensure_person, ensure_service) that a C4 question may join to
# someone. ledger.write_people is the one writer; these functions work out
# what it writes.

# The lodge paths whose sender comes from the mail's own headers, in an
# owner process (intake, its scheduling rows, the kept-mail rows, a work
# case's rows). Every other path's links are the assistant's claim.
HEADER_VERBS = ("intake", "add_entry", "kept", "case")
# Whose word a link's identifier is in the store (STORE_SRCS), by the
# link's src (ledger.PEOPLE_SRCS).
LINK_STORE_SRC = {"owner": "owner", "header": "header", "code": "header", "case": "assistant",
                  "record": "model", "assistant": "assistant"}
# The roles a name alone makes a person for: the person an item is about
# (owner decision 2) and the office or system it is owed to.
NAMED_ROLES = {"about": "person", "owed_to": "service"}
# The roles that say who the other side of an item is (the item tree's R2):
# a `service` counts only through `about`; the owner never does.
COUNTERPART_ROLES = ("asker", "about", "owed_to", "waiting_on")
LINKS_BY = "code:link-items"
FILL_BY = "code:build"
LETTER_ROLES = ("request", "reminder", "confirmation")
DESTINATIONS_MAX = 12
_PID = re.compile(r"p_[0-9a-f]{16}")


def name_ident(name) -> str:
    """`name:<as written>`, spaces folded; '' for no name."""
    clean = " ".join(str(name or "").split())[:NAME_MAX]
    return f"name:{clean}" if re.search(r"[^\W\d_]", clean) else ""


def ident_of(value) -> str:
    """What a lane or a case wrote, as an item_people identifier: an
    address, a Teams id or a person id as itself, anything else as a name;
    '' for an address that does not parse."""
    v = str(value or "").strip()
    if not v:
        return ""
    if "@" in v:
        return _mail(v)
    if _PID.fullmatch(v):
        return f"pid:{v}"
    t = ident("teams", v)
    return t or name_ident(v)


def _meta_of(row: dict) -> dict:
    m = row.get("metadata")
    if isinstance(m, str):
        try:
            m = json.loads(m or "{}")
        except ValueError:
            m = {}
    return m if isinstance(m, dict) else {}


def _record_result(record) -> dict:
    res = record.get("result") if isinstance(record, dict) else None
    return res if isinstance(res, dict) else {}


def _facts(record) -> dict:
    f = record.get("keep_facts") if isinstance(record, dict) else None
    return f if isinstance(f, dict) else {}


def header_pairs(row: dict, seen: dict | None = None, record: dict | None = None, thread=()) -> list:
    """The (identifier, name) pairs the thread's own headers give: the row's
    sender and name, the caller's (intake's) sender name, and each record's
    sender and the sender's name on the thread."""
    seen = seen or {}
    out = []
    sender = _mail(row.get("from_email"))
    for nm in (row.get("from_name"), seen.get("from_name")):
        if sender and nm:
            out.append((sender, str(nm)))
    for r in ([record] if isinstance(record, dict) else []) + [r for r in thread or () if isinstance(r, dict)]:
        i, nm = _mail(r.get("from")), _facts(r).get("name")
        if i and nm:
            out.append((i, str(nm)))
    return out


def paired(name, pairs) -> str:
    """The one identifier the headers pair this full name with, else '':
    a one-word name, or a name two addresses carry, pairs with none."""
    key = _pr.name_key(str(name or ""))
    if not key:
        return ""
    hits = {i for i, nm in pairs if _pr.name_key(nm) == key}
    return hits.pop() if len(hits) == 1 else ""


def _letter(res: dict) -> dict:
    x = res.get("letter")
    return x if isinstance(x, dict) and x.get("role") in LETTER_ROLES else {}


def _work(res: dict) -> dict:
    x = res.get("work")
    return x if isinstance(x, dict) and x.get("role") in LETTER_ROLES and x.get("kind") not in (None, "", "none") \
        else {}


def _waits(row: dict, meta: dict, res: dict) -> bool:
    """The other side owes the next move, by structure: a waiting row, a
    record that says the owner awaits a reply, or a thread that ends on the
    owner's own question (ledger.waiting_on_reply's mark, with no day
    limit: it says who, not how long)."""
    if _led.is_waiting(row):
        return True
    if res.get("state") == "awaiting-reply":
        return True
    brief = meta.get("thread_brief")
    w = brief.get("waiting_on_reply") if isinstance(brief, dict) else None
    return isinstance(w, dict) and bool(w.get("since"))


def row_links(row: dict, *, base: str, seen: dict | None = None, record: dict | None = None,
              thread=(), owner: bool = True) -> list[dict]:
    """The links a row's structure gives (no store read): pure.

    `row` a ledger row (its columns and `metadata`); `base` the src of what
    the row's own columns say (`header` when its sender came from the mail,
    `assistant` when a lane typed it); `seen` what the caller saw beyond
    the columns ({"from_name", "to", "cc", "exclude", "record" (the item's
    copy of the local model's record), "case" ({name, email, about, part}),
    "claims" ([role, who] a lane gives)}); `record` and `thread` the
    owner-side mail records of the row's message and of its thread.

      asker       the sender (base)
      waiting_on  the sender, when the row waits by structure (code)
      copied      the To and Cc the caller saw (base) and the record's
                  participants (header), less the sender and `exclude`
      about       the record's letter person (record); a case's
                  counterpart for a kind about a person (case)
      owed_to     the letter's destinations, and the work's counterpart
                  unless the headers pair it with the sender (record); a
                  case's counterpart for any other kind, a letter part's
                  destination (case)
      any         a lane's claim (assistant)
    With `owner` False (a resident process) every link is the assistant's
    claim. Each is {role, ident, src, name}; one per role and identifier,
    the best src kept."""
    seen = seen if isinstance(seen, dict) else {}
    meta = _meta_of(row)
    out: dict = {}

    def put(role, i, src, name=""):
        if not i:
            return
        if not owner:
            src = "assistant"
        k = (role, i)
        if k in out and _led.PEOPLE_SRC_RANK[out[k]["src"]] <= _led.PEOPLE_SRC_RANK[src]:
            return
        out[k] = {"role": role, "ident": i, "src": src, "name": " ".join(str(name or "").split())[:NAME_MAX]}

    sender = _mail(row.get("from_email"))
    rec_name = _facts(record).get("name") if record and _mail(record.get("from")) == sender else ""
    sender_name = row.get("from_name") or seen.get("from_name") or rec_name or ""
    put("asker", sender, base, sender_name)
    res = _record_result(record) or (seen.get("record") if isinstance(seen.get("record"), dict) else {})
    if sender and _waits(row, meta, res):
        put("waiting_on", sender, "code" if base == "header" else base, sender_name)
    pairs = header_pairs(row, seen, record, thread)
    names = {}
    for i, nm in pairs:
        names.setdefault(i, nm)
    skip = {sender} | {_mail(a) for a in seen.get("exclude") or ()}
    for a in list(seen.get("to") or ()) + list(seen.get("cc") or ()):
        i = _mail(a)
        if i and i not in skip:
            put("copied", i, base, names.get(i, ""))
    for a in _facts(record).get("participants") or ():
        i = _mail(a)
        if i and i not in skip:
            put("copied", i, "header", names.get(i, ""))
    letter = _letter(res)
    if letter.get("person"):
        put("about", name_ident(letter["person"]), "record", letter["person"])
    dests = [d.get("name") for d in letter.get("destinations") or () if isinstance(d, dict) and d.get("name")]
    for d in (dests or [letter.get("destination")])[:DESTINATIONS_MAX]:
        put("owed_to", name_ident(d), "record", d)
    work = _work(res)
    cp = str(work.get("counterpart") or "")
    if cp and not (sender and paired(cp, pairs) == sender):
        put("owed_to", name_ident(cp), "record", cp)
    case = seen.get("case") if isinstance(seen.get("case"), dict) else {}
    if case:
        role = "about" if case.get("about") else "owed_to"
        ci = _mail(case.get("email")) or name_ident(case.get("name"))
        if ci and not (role == "owed_to" and ci == sender):
            put(role, ci, "case", case.get("name") or "")
        if case.get("part"):
            put("owed_to", name_ident(case["part"]), "case", case["part"])
    for claim in seen.get("claims") or ():
        try:
            role, who = claim
        except (TypeError, ValueError):
            continue
        if role in _led.PEOPLE_ROLES:
            put(role, ident_of(who), "assistant", "" if "@" in str(who) else who)
    return sorted(out.values(), key=lambda x: (_led.PEOPLE_ROLES.index(x["role"]), x["ident"]))


def _resolve(conn, links: list, pairs, *, at: str, by: str, n: Counter) -> list[dict]:
    """Each link with its person, in the store's transaction on conn:
    an address or a Teams id is its identifier's person (one is made when
    the store lacks it); a person id the store holds is itself; a name for
    `about` or `owed_to` is the person of the one address the thread's
    headers pair it with (never for a lane's claim), else a name-only
    person; any other name stays unresolved. The owner is never waited on
    or copied: such a link is dropped."""
    out = []
    for link in links:
        i, role, src = link["ident"], link["role"], link["src"]
        kind, _, value = i.partition(":")
        pid = None
        if kind in KINDS:
            pid = _ensure_ident(conn, i, name=link.get("name") or "", src=LINK_STORE_SRC[src], by=by, at=at, n=n)
        elif kind == "pid":
            pid = _root(conn, value)
        elif kind == "name" and role in NAMED_ROLES:
            hit = paired(value, pairs) if src != "assistant" else ""
            if hit:
                pid = _ensure_ident(conn, hit, src="header", by=by, at=at, n=n)
                n["name_paired"] += 1
            else:
                pid = _named(conn, _clean_name(value), NAMED_ROLES[role], LINK_STORE_SRC[src], by, at, n)
        if pid and role in ("waiting_on", "copied") and \
                conn.execute("SELECT kind FROM persons WHERE id = ?", (pid,)).fetchone()[0] == "self":
            n["self_dropped"] += 1
            continue
        out.append({**link, "person_id": pid})
    return out


def _record_index() -> dict:
    """The owner's mail records by message and by thread
    (mail_privacy.load_index, cached by the file's change); {} when they
    cannot be read."""
    try:
        import mail_privacy
        return mail_privacy.load_index() or {}
    except Exception:
        return {}


def records_of(row: dict, index: dict | None) -> tuple:
    """(the record of the row's message, the records of its thread)."""
    idx = index or {}
    rec = (idx.get("by_id") or {}).get(str(row.get("source_message_id") or "")) or None
    conv = str(row.get("conversation_id") or (rec or {}).get("conversation_id") or "")
    return rec, list((idx.get("by_conv") or {}).get(conv) or []) if conv else []


def lodge_links(entry_id: str, fields: dict, meta: dict, seen: dict | None = None, *, verb: str = "",
                now: datetime | None = None, index: dict | None = None) -> list[dict]:
    """ledger.lodge's people step: a new row's links (row_links) and, in an
    owner process with a store, each one's person at once (_resolve). In
    any other process every link is the assistant's claim with no person:
    the owner's pass fills it (fill_links, from the nightly build, and
    link_items). The links ledger.write_people takes."""
    owner = owner_process()
    base = "header" if owner and verb in HEADER_VERBS else "assistant"
    row = dict(fields, id=entry_id, metadata=meta)
    record, thread = records_of(row, index if index is not None else _record_index()) if owner else (None, [])
    links = row_links(row, base=base, seen=seen, record=record, thread=thread, owner=owner)
    bare = [{**x, "person_id": None} for x in links]
    if not links or not owner:
        return bare
    try:
        conn = _open_existing()
    except Exception as e:
        print(f"NOTE: the people store was not opened for {entry_id}: {type(e).__name__}", file=sys.stderr)
        return bare
    if conn is None:
        return bare
    try:
        with _tx(conn):
            return _resolve(conn, links, header_pairs(row, seen, record, thread), at=_ts(now or _now()),
                            by="code:lodge", n=Counter())
    except Exception as e:
        print(f"NOTE: the people of {entry_id} were left for the owner's pass: {type(e).__name__}",
              file=sys.stderr)
        return bare
    finally:
        conn.close()


# ── the owner's passes over item_people ──────────────────────────────

def _ledger_write():
    conn = _led.guarded_connect(_led.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ledger_read():
    conn = _led.guarded_connect(_led.DB_PATH, read_only=True)
    conn.row_factory = sqlite3.Row
    return conn


def _has_links_table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'item_people'").fetchone() \
        is not None


def _links_by_ref(conn) -> dict:
    out: dict = defaultdict(list)
    if not _has_links_table(conn):
        return out
    for ref, role, i, pid, src in conn.execute("SELECT ref, role, ident, person_id, src FROM item_people "
                                               "ORDER BY ref, role, ident"):
        out[ref].append({"role": role, "ident": i, "person_id": pid, "src": src})
    return out


def _apply_links(plan: list, *, actor: str, verb: str, backfill: bool, batch: int) -> Counter:
    """Write each (ref, add, remove) through ledger.write_people, one
    transaction per batch of rows."""
    n: Counter = Counter()
    for chunk in _chunks(plan, batch):
        conn = _ledger_write()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for ref, add, remove in chunk:
                    try:
                        got = _led.write_people(conn, ref, add=add, remove=remove, actor=actor, verb=verb,
                                                backfill=backfill)
                    except ValueError:
                        n["refused"] += 1
                        continue
                    for k in ("added", "raised", "filled", "removed", "skipped"):
                        n[k] += got[k]
                    n["rows_changed"] += bool(got["people"])
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    return n


def _would(have: list, want: list) -> tuple[list, list, Counter]:
    """What write_people would do to a row that has `have` given `want`:
    (add, remove, counts). The owner's pass removes only a waiting or
    copied link it resolved to the owner himself."""
    n: Counter = Counter()
    old = {(x["role"], x["ident"]): x for x in have}
    add = []
    for x in want:
        cur = old.get((x["role"], x["ident"]))
        if cur is None:
            add.append(x)
            n["added"] += 1
            n[f"role:{x['role']}"] += 1
            n[f"src:{x['src']}"] += 1
            continue
        better = _led.PEOPLE_SRC_RANK[x["src"]] < _led.PEOPLE_SRC_RANK.get(cur["src"], 99)
        fill = cur["person_id"] is None and x.get("person_id")
        if better or fill:
            add.append({**x, "src": x["src"] if better else cur["src"]})
            n["raised"] += bool(better)
            n["filled"] += bool(fill)
    return add, [], n


def fill_links(store, *, dry_run: bool = False, index: dict | None = None, now: datetime | None = None,
               batch: int = BATCH, handled=()) -> dict:
    """The owner's pass over links no person is on yet (a resident's lodge,
    or one before the store existed): each gets its person as lodge would
    give it (_resolve, on `store`, a write connection to the store or its
    dry-run copy), and a waiting or copied link that is the owner himself
    is removed. A lane's name never reaches a person with an address here.
    With `dry_run` the ledger is only read. Counts only."""
    if not Path(_led.DB_PATH).exists():
        return {"rows": 0, "links": 0, "filled": 0, "removed": 0, "unresolved": 0}
    lc = _ledger_read()
    try:
        if not _has_links_table(lc):
            return {"rows": 0, "links": 0, "filled": 0, "removed": 0, "unresolved": 0}
        todo: dict = defaultdict(list)
        for ref, role, i, src in lc.execute("SELECT ref, role, ident, src FROM item_people "
                                            "WHERE person_id IS NULL ORDER BY ref, role, ident"):
            if (ref, role, i) not in handled:
                todo[ref].append({"role": role, "ident": i, "src": src, "name": ""})
        rows = {}
        for chunk in _chunks(sorted(todo), 500):
            for r in lc.execute(f"SELECT * FROM ledger WHERE id IN ({_qs(len(chunk))})", chunk):
                rows[r["id"]] = dict(r)
    finally:
        lc.close()
    at, n = _ts(now or _now()), Counter()
    needs_index = any(x["ident"].startswith("name:") and x["src"] != "assistant" for v in todo.values() for x in v)
    idx = (index if index is not None else _record_index()) if needs_index else {}
    plan = []
    with _tx(store):
        for ref in sorted(todo):
            row = rows.get(ref)
            if row is None:
                continue
            record, thread = records_of(row, idx)
            got = _resolve(store, todo[ref], header_pairs(row, None, record, thread), at=at, by=FILL_BY, n=n)
            kept = {(x["role"], x["ident"]) for x in got}
            add = [x for x in got if x["person_id"]]
            remove = [(x["role"], x["ident"]) for x in todo[ref] if (x["role"], x["ident"]) not in kept]
            n["unresolved"] += sum(1 for x in got if not x["person_id"])
            if add or remove:
                plan.append((ref, add, remove))
    out = {"rows": len(todo), "links": sum(len(v) for v in todo.values()),
           "filled": sum(len(a) for _r, a, _x in plan), "removed": sum(len(x) for _r, _a, x in plan),
           "unresolved": n["unresolved"]}
    if not dry_run and plan:
        _apply_links(plan, actor=FILL_BY, verb="fill", backfill=False, batch=batch)
    return out


def _asker_src(row: dict, record, thread, adds: dict) -> str:
    """`header` when a message is behind the row's sender (its record, a
    record of its thread, its thread brief, or the row is intake's: a
    detector's id or a detector's add event), else `assistant`."""
    sender = _mail(row.get("from_email"))
    for r in ([record] if record else []) + list(thread):
        if _mail(r.get("from")) == sender:
            return "header"
    brief = _meta_of(row).get("thread_brief")
    for m in (brief.get("messages") or []) if isinstance(brief, dict) else []:
        if isinstance(m, dict) and _mail(m.get("from")) == sender:
            return "header"
    rid = str(row.get("id") or "")
    if _led.is_detector_row(rid) or rid.startswith("kept-") or str(adds.get(rid) or "").startswith("detector:"):
        return "header"
    return "assistant"


def _case_seen(row: dict, cases: dict) -> dict:
    """The case a row belongs to, as row_links takes it: the counterpart,
    whether the kind is about a person, and a letter part's destination."""
    try:
        import cases as _cs
        link = _cs.case_link(row)
    except Exception:
        return {}
    c = cases.get(link.get("case")) if link else None
    if not c:
        return {}
    about = c["counterpart"] == "person"
    return {"name": c["name"], "email": c["email"], "about": about,
            "part": link.get("part") if about and link.get("role") == "part" else ""}


def _cases_table(conn) -> dict:
    try:
        import cases as _cs
        out = {}
        for cid, kind, name, email in conn.execute(
                "SELECT id, kind, counterpart_name, counterpart_email FROM cases"):
            try:
                cp = _cs._kind_of(kind).counterpart
            except Exception:
                cp = "org"
            out[cid] = {"name": name or "", "email": email or "", "counterpart": cp}
        return out
    except Exception:
        return {}


def _store_for_links(apply: bool):
    """The store a links pass resolves people in: the store itself with
    `apply`, else a copy of it in memory (a dry run writes nothing); None
    when there is no store yet."""
    if apply:
        return _open_existing()
    ro = _open_read()
    if ro is None:
        return None
    mem = _memory_db()
    try:
        ro.backup(mem)
    finally:
        ro.close()
    mem.execute("PRAGMA foreign_keys=ON")
    return mem


def link_items(*, apply: bool = False, now: datetime | None = None, batch: int = BATCH,
               index: dict | None = None) -> dict:
    """The owner's backfill of item_people for the rows that exist, from
    the same structure the lodge step reads (row_links): the sender of
    every row that has one, and, where the mail records still hold them,
    the thread's participants and the record's roles; a work case's
    counterpart and a letter part's destination. Each link gets its person
    as lodge gives it, on the store (on a copy in memory without `apply`,
    so a dry run writes nothing anywhere). Idempotent: a row's link is
    added once, a better src raises it, a missing person is filled, a
    lane's claim is never removed. One transaction per batch of rows, each
    row's change one event marked as backfill. Then the links still with
    no person are filled (fill_links). Counts only. Owner process only."""
    _require_owner()
    now = now or _now()
    at, n = _ts(now), Counter()
    if not Path(_led.DB_PATH).exists():
        return {"dry_run": not apply, "store": "none", "rows": 0}
    lc = _ledger_read()
    try:
        rows = [dict(r) for r in lc.execute("SELECT * FROM ledger ORDER BY id")]
        have = _links_by_ref(lc)
        cases = _cases_table(lc)
        try:
            adds = dict(lc.execute("SELECT entry_id, actor FROM ledger_events WHERE kind = 'add'").fetchall())
        except sqlite3.Error:
            adds = {}
    finally:
        lc.close()
    idx = index if index is not None else _record_index()
    store = _store_for_links(apply)
    plan, handled = [], set()
    try:
        for chunk in _chunks(rows, batch):
            with contextlib.ExitStack() as stack:
                if store is not None:
                    stack.enter_context(_tx(store))
                for row in chunk:
                    n["rows"] += 1
                    n["core"] += _led.is_core_row(row)
                    record, thread = records_of(row, idx)
                    n["with_record"] += record is not None
                    base = _asker_src(row, record, thread, adds) if row.get("from_email") else "assistant"
                    n["with_sender"] += bool(_mail(row.get("from_email")))
                    links = row_links(row, base=base, seen={"case": _case_seen(row, cases)}, record=record,
                                      thread=thread)
                    if store is not None:
                        links = _resolve(store, links, header_pairs(row, None, record, thread), at=at,
                                         by=LINKS_BY, n=n)
                    else:
                        links = [{**x, "person_id": None} for x in links]
                    handled |= {(row["id"], x["role"], x["ident"]) for x in links}
                    add, remove, w = _would(have.get(row["id"], []), links)
                    n.update(w)
                    if add or remove:
                        plan.append((row["id"], add, remove))
        if apply and plan:
            n["refused"] += _apply_links(plan, actor=LINKS_BY, verb="link-items", backfill=True,
                                         batch=batch)["refused"]
        filled = fill_links(store, dry_run=not apply, index=idx, now=now, batch=batch, handled=handled) \
            if store is not None else {"filled": 0, "removed": 0, "unresolved": 0}
        after = store_counts(store) if store is not None else None
    finally:
        if store is not None:
            store.close()
    changed = len(plan)
    had = store is not None
    roles = {r: n[f"role:{r}"] for r in _led.PEOPLE_ROLES}
    srcs = {s: n[f"src:{s}"] for s in _led.PEOPLE_SRCS}
    return {"dry_run": not apply, "store": "present" if had else "none", "rows": n["rows"],
            "core_rows": n["core"], "rows_with_sender": n["with_sender"], "rows_with_record": n["with_record"],
            "rows_changed": changed, "links_added": n["added"], "by_role": roles, "by_src": srcs,
            "raised": n["raised"], "filled": n["filled"] + filled["filled"],
            "self_dropped": n["self_dropped"] + filled["removed"], "unresolved": filled["unresolved"],
            "names_paired": n["name_paired"], "name_only_made": n["named"], "persons_made": n["persons"],
            "refused": n["refused"], "store_after": after}


def link_lines(rep: dict) -> list[str]:
    """link_items in plain lines: numbers and fixed words only."""
    verb = "would add" if rep["dry_run"] else "added"
    head = "a dry run: nothing was written" if rep["dry_run"] else "the links were written"
    if rep.get("store") == "none":
        head += "; there is no people store yet, so no link gets a person (run `people.py build` first)"
    if not rep.get("rows"):
        return [head, "no rows to link"]
    r = rep["by_role"]
    s = rep["by_src"]
    return [
        head,
        f"rows: {rep['rows']} ({rep['core_rows']} core); with a sender: {rep['rows_with_sender']}; "
        f"with a mail record: {rep['rows_with_record']}; "
        f"{'that would change' if rep['dry_run'] else 'changed'}: {rep['rows_changed']}",
        f"{verb} {_n(rep['links_added'], 'link')}: asker {r['asker']}, waiting_on {r['waiting_on']}, "
        f"copied {r['copied']}, about {r['about']}, owed_to {r['owed_to']}",
        "  by source: " + ", ".join(f"{k} {v}" for k, v in s.items()),
        f"confirmed by a header: {rep['raised']}; given a person: {rep['filled']}; "
        f"left out as the owner himself: {rep['self_dropped']}; with no person yet: {rep['unresolved']}",
        f"names paired by the thread's headers: {rep['names_paired']}; name-only records made: "
        f"{rep['name_only_made']}; {_n(rep['persons_made'], 'new person', 'new people')}",
    ]


# ── the readers (owner process; read-only) ───────────────────────────

def _standing(links: list) -> None:
    """Mark each link of one row `standing`: a lane's claim never outranks
    what the headers or code say. A claimed asker other than the one the
    headers give, and a claimed role for someone whose role the headers or
    code already give, are kept and marked not standing."""
    strong = ("owner", "header", "code")
    for x in links:
        x["standing"] = True
    who = lambda x: x["person"] or x["ident"]  # noqa: E731
    top = [x for x in links if x["role"] == "asker" and x["src"] in strong]
    for x in links:
        if x["src"] != "assistant":
            continue
        if x["role"] == "asker" and top and all(who(t) != who(x) for t in top):
            x["standing"] = False
        elif any(o is not x and o["src"] in strong and who(o) == who(x) and o["role"] != x["role"]
                 for o in links):
            x["standing"] = False


def _read_links(lc, refs) -> list:
    refs = sorted({r for r in refs if r})
    if not refs or not _has_links_table(lc):
        return []
    out = []
    for chunk in _chunks(refs, 500):
        out += [dict(zip(("ref", "role", "ident", "person_id", "src", "at", "by"), t)) for t in lc.execute(
            f"SELECT ref, role, ident, person_id, src, at, by FROM item_people WHERE ref IN ({_qs(len(chunk))}) "
            "ORDER BY ref, role, ident", chunk)]
    return out


def _person_of_link(c, x: dict, cache: dict) -> str | None:
    pid = x.get("person_id")
    if pid:
        if pid not in cache:
            cache[pid] = _root(c, pid)
        return cache[pid]
    kind, _, value = str(x.get("ident") or "").partition(":")
    if kind in KINDS:
        row = c.execute("SELECT person_id FROM identifiers WHERE ident = ?", (x["ident"],)).fetchone()
        return _root(c, row[0]) if row else None
    if kind == "pid":
        return _root(c, value)
    return None


def people_of(ref: str, *, parts: bool = True, ledger_conn=None, conn: sqlite3.Connection | None = None
              ) -> list[dict]:
    """Who row `ref` involves: its links and, with `parts`, each of its
    parts' links (ledger.parts_of), and for a part its item's asker and
    about; each {ref, role, ident, person (the whole person, merges
    followed; for a link no pass has filled yet, the store's person of
    its identifier), src, by, at, part, from_item, standing}. A name with
    no person stays a name. Owner process only; [] when there is no
    store or no table."""
    _require_owner()
    lc = ledger_conn if ledger_conn is not None else _ledger_read()
    try:
        refs = {ref}
        item_refs: set = set()
        if parts:
            refs |= {p["id"] for p in _led.parts_of(ref, conn=lc)}
            row = lc.execute("SELECT parent_id FROM ledger WHERE id = ?", (ref,)).fetchone() \
                if "parent_id" in {r[1] for r in lc.execute("PRAGMA table_info(ledger)")} else None
            if row and row[0]:
                item_refs = {row[0]}
        links = _read_links(lc, refs | item_refs)
    finally:
        if ledger_conn is None:
            lc.close()
    links = [x for x in links if x["ref"] in refs or x["role"] in ("asker", "about")]
    with _reading(conn) as c:
        cache: dict = {}
        for x in links:
            x["person"] = _person_of_link(c, x, cache) if c is not None else None
            x["part"] = x["ref"] != ref and x["ref"] not in item_refs
            x["from_item"] = x["ref"] in item_refs
    by_ref: dict = defaultdict(list)
    for x in links:
        by_ref[x["ref"]].append(x)
    for v in by_ref.values():
        _standing(v)
    return sorted(links, key=lambda x: (x["from_item"] is False, x["ref"],
                                        _led.PEOPLE_ROLES.index(x["role"]) if x["role"] in _led.PEOPLE_ROLES
                                        else 99, x["ident"]))


def items_of(person: str, roles=None, *, ledger_conn=None, conn: sqlite3.Connection | None = None) -> list[dict]:
    """The rows a person is on: every link to any part of the whole person
    (merges followed both ways), and the links no pass has filled yet
    whose identifier is one of the person's; `roles` keeps those roles.
    Each {ref, role, src}, once per row and role. Owner process only."""
    _require_owner()
    roles = tuple(roles) if roles else _led.PEOPLE_ROLES
    with _reading(conn) as c:
        if c is None:
            return []
        root = _root(c, person)
        if root is None:
            return []
        members, idents = _members(c, root), _group_idents(c, root)
    lc = ledger_conn if ledger_conn is not None else _ledger_read()
    try:
        if not _has_links_table(lc):
            return []
        q = (f"SELECT ref, role, src FROM item_people WHERE role IN ({_qs(len(roles))}) AND "
             f"(person_id IN ({_qs(len(members))})"
             + (f" OR (person_id IS NULL AND ident IN ({_qs(len(idents))}))" if idents else "") + ")")
        got = lc.execute(q, (*roles, *members, *idents)).fetchall()
    finally:
        if ledger_conn is None:
            lc.close()
    best: dict = {}
    for ref, role, src in got:
        k = (ref, role)
        if k not in best or _led.PEOPLE_SRC_RANK.get(src, 99) < _led.PEOPLE_SRC_RANK.get(best[k], 99):
            best[k] = src
    return [{"ref": r, "role": role, "src": s} for (r, role), s in sorted(best.items())]


def people_part(refs, *, ledger_conn=None) -> list[dict] | None:
    """The item context's people part, for an owner-side reader: each
    standing link of the item's rows (and their parts) as {role, person
    (an opaque, stable reference: the person id), name (the person's first
    name form, or the name as written), kind, src, row}; never an address.
    None outside an owner process, with no store, or with no links table:
    the part then records its gap."""
    try:
        if not owner_process():
            return None
        conn = _open_read()
    except Exception:
        return None
    if conn is None:
        return None
    try:
        lc = ledger_conn if ledger_conn is not None else _ledger_read()
        try:
            if not _has_links_table(lc):
                return None
            out, seen_ = [], set()
            for ref in sorted({r for r in refs if r}):
                for x in people_of(ref, ledger_conn=lc, conn=conn):
                    if not x["standing"]:
                        continue
                    k = (x["role"], x["person"] or x["ident"])
                    if k in seen_:
                        continue
                    seen_.add(k)
                    kind, _, value = x["ident"].partition(":")
                    name = (names_of(x["person"], conn=conn)[:1] or [""])[0] if x["person"] else \
                        (value if kind == "name" else "")
                    out.append({"role": x["role"], "person": x["person"] or "", "name": name,
                                "kind": (kind_of(x["person"], conn=conn) or "") if x["person"] else "",
                                "src": x["src"], "row": x["ref"]})
            return out
        finally:
            if ledger_conn is None:
                lc.close()
    finally:
        conn.close()


def counterparts(ledger_conn) -> dict | None:
    """{row id: the person ids on its counterpart roles} for the item
    tree's R2: asker, about, owed_to and waiting_on, merges followed; a
    `service` only through `about`; never the owner. None outside an owner
    process, with no store, or with no links table."""
    try:
        if not owner_process() or not _has_links_table(ledger_conn):
            return None
        conn = _open_read()
    except Exception:
        return None
    if conn is None:
        return None
    try:
        out: dict = defaultdict(set)
        cache: dict = {}
        kinds: dict = {}
        for ref, role, i, pid in ledger_conn.execute(
                f"SELECT ref, role, ident, person_id FROM item_people WHERE role IN "
                f"({_qs(len(COUNTERPART_ROLES))})", COUNTERPART_ROLES):
            p = _person_of_link(conn, {"ident": i, "person_id": pid}, cache)
            if not p:
                continue
            if p not in kinds:
                kinds[p] = conn.execute("SELECT kind FROM persons WHERE id = ?", (p,)).fetchone()[0]
            if kinds[p] == "self" or (kinds[p] == "service" and role != "about"):
                continue
            out[ref].add(p)
        return {k: frozenset(v) for k, v in out.items()}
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
    li = sub.add_parser("link-items", help="the backfill of the rows' people (item_people), counts only; "
                                           "a dry run unless --apply")
    mode = li.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="say what the backfill would write (the default)")
    mode.add_argument("--apply", action="store_true", help="write the links")
    li.add_argument("--json", action="store_true")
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
    if args.cmd == "link-items":
        try:
            rep = link_items(apply=bool(args.apply))
        except Exception as e:
            print(f"people.py link-items failed: {type(e).__name__}", file=sys.stderr)
            return 1
        print(json.dumps(rep, indent=2, sort_keys=True) if args.json else "\n".join(link_lines(rep)))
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
