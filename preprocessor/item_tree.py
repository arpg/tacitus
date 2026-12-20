#!/usr/bin/env python3
"""Items and their parts as today's data implies them, in shadow
(docs/ARCHITECTURE.md, "Parts inside one item: the tree in shadow").

Owner-side. Read-only but for the owner's backfill and unbackfill (the
end of this docstring): it changes no row otherwise, no schema and nothing
the owner sees, and writes nothing but its own log. The design gives an item
parts, one level deep (issue #381); before any of it is built, this module
derives the tree a backfill would make from what exists today, and counts
what the placement rules would do with each row that stands alone.

derive(snap), over the item registry's snapshot:
  1. A work case is one item. Its request row (`case_ledger_id`) becomes
     the item itself (made "request_row"); a case with no request row gets
     an item named for the case (`case:<id>`, made "case_id"). Its parts
     are the case's other rows (case_surface.ledger_ids), each keeping its
     id.
  2. A mail thread with two or more open rows outside any case gets an
     item made by code, `item-<the thread id's last 12 characters>` (made
     "thread"). Every open row on it becomes a part and keeps its id; the
     first row is never the item, whichever came first.
  3. A merge (`item_merges`, a merged row and its open primary) is the
     same thing twice: a merge pair, never a part. The merged row joins
     nothing.
  4. Every other open row is plain: an item of one. One level only.

compare(tree, items, snap) against item_registry.build, the codes:
  split              the registry joins open rows the tree keeps apart
  join               the tree joins open rows the registry keeps apart
  case_no_row        a work case with no request row
  part_other_thread  a part on another thread than its request row's
  thread_case_mix    a case's thread also carries an open row of no case
  orphan_part        an open row whose case record names no open case
  merge_pair         a merge whose primary is open (key the merged row,
                     with the primary)

placements(tree, snap, corpus, now): for each open plain row X, what code
would do with it on its own, by the cluster study's rules, first match
wins, with no word lists:
  attach  thread     an item has a part on X's thread (two or more:
                     `ambiguous`, no attach)
          renew      a row on X's thread closed in the last 30 days
          ref        X shares a reference identifier (project_store's
                     ENTITY_RE in the description) with a row open or
                     closed in the last 120 days
  offer   r2         the same counterpart, text similarity 0.3 or more,
                     within 45 days, both open at once, and no stream veto.
                     The counterpart: where both rows have people on their
                     counterpart roles (the people store's links, below),
                     a person they share; else, as before the store, the
                     same address, a shared person-name token, or a shared
                     rare thread participant
          r3         a shared project, within 14 days, similarity 0.2 or
                     more, no stream veto; only when r2 finds nothing
  veto    r2 | r3    a pair the rule matched that the stream veto removed
  apart   r2         a pair the name tokens would offer (or veto) that the
                     people store keeps apart: both rows have people, and
                     none is shared
  form               an item the attaches would make over a plain row
                     (`n` its rows); an attach to an existing item forms
                     none
X attaches to its one best target: never to two items, and two items are
never put together through it. Offers go to at most 3 targets (r3 to at
most 2), by similarity; the plain rows one rule matches are one offer of
one item over all of them. Offers and vetoes look at rows open, or closed
in the last 30 days, on other threads. Of two plain rows only the later
arrival looks at the earlier one, as at intake; a row inside an item is
looked at whatever its age, so an older plain row is checked again when a
newer row in an item matches it.

The signals are the study's own: similarity is the cosine of TF-IDF
vectors over character 3- to 5-grams inside word bounds (sublinear term
counts, smoothed idf, terms in 2 to 20% of the rows kept) of each
description with the sender's own name tokens and every person-name token
taken out; person-name tokens are the words of the people store's names
and aliases and of the rows' sender names that are capitalised in 80% or
more of their uses in descriptions, counted only when 25 rows or fewer
carry them; a rare participant is a name in the thread record's people
that 40 rows or fewer carry. The stream veto: each of the two rows has
three or more near-identical rows (digit-masked similarity 0.7 or more)
from its own sender on other threads, and the two share no reference
identifier.
The counterpart by person (an owner process, once the people store and
the rows' links exist: people.counterparts): a row's people are those on
its asker, about, owed_to and waiting_on links, merges followed, an office
or a system only through about, never the owner. When both rows have
people, a shared person decides and the name tokens leave the test; when
either has none, the test is today's. Each r2 offer or veto decided by
person carries `basis`: `person` (the name tokens agree) or `person_only`
(only the people store finds them one counterpart); a line with no basis
used the tokens. The case work key (cases.find_case) is not run here.

The shadow (`shadow`, from Home's tick beside the registry's shadow, under
the same `home.registry` "shadow" setting and at the same cadence) writes
each line once per code, rule and key pair a day to
`<private dir>/item-tree/shadow.jsonl`: codes, rules, hashed keys
(`row:#`, `item:#`, `case:#`, `conv:#`, `rows:#` and 12 hex characters of
a sha1) and counts. Never a title, a name or a line of text.

    item_tree.py report --days N [--json]   lines by code and by rule
    item_tree.py plan [--json]              the backfill's census, counts only
    item_tree.py backfill --dry-run         what the backfill would write (counts,
                                            hashed ids), read-only
    item_tree.py backfill --cases-only      the owner's step: work cases onto rows
    item_tree.py verify                     check it (exit 1 on a failing check)
    item_tree.py unbackfill                 the way back
    item_tree.py metrics --days N           structure writes and corrections

The backfill (below, "the backfill") is the one part of this module that
writes; everything else reads.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

try:
    from . import item_registry as _reg
    from . import ledger as _led
    from . import owner_trust as _ot
except ImportError:  # run from preprocessor/
    import item_registry as _reg
    import ledger as _led
    import owner_trust as _ot

CODES = ("split", "join", "case_no_row", "part_other_thread", "thread_case_mix", "orphan_part",
         "merge_pair")
PLACE_CODES = ("attach", "offer", "veto", "ambiguous", "form", "apart")
RULES = ("thread", "renew", "ref", "r2", "r3")
MADE = ("request_row", "case_id", "thread")
LOG_DIR = "item-tree"
LOG_FILE = "shadow.jsonl"
LOG_TAIL_BYTES = 512 * 1024
# The fields a line may carry: codes, rules, hashed keys and a count.
LINE_KEYS = ("day", "at", "code", "rule", "key", "with", "n", "basis")
# How an r2 line's counterpart was decided (absent: the name tokens).
BASES = ("person", "person_only")
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
DAY_S = 86400.0

# The thresholds the cluster study of a real ledger measured (#381).
RENEW_DAYS = 30          # a closed row on the same thread; the offers' pool
REF_DAYS = 120           # a closed row that shares a reference identifier
R2_DAYS, R2_SIM = 45, 0.3
R3_DAYS, R3_SIM = 14, 0.2
OFFER_CAP, R3_SLOTS = 3, 2
STREAM_SIM, STREAM_MIN = 0.7, 3
PERSON_DF_MAX = 25
PARTICIPANT_DF_MAX = 40
NAME_CAPITALISED = 0.8
NGRAMS = (3, 5)
MIN_DF, MAX_DF = 2, 0.2
OPEN_SLACK_S = 60

TOK = re.compile(r"[A-Za-z][A-Za-z'’-]{2,}")
_SPACES = re.compile(r"\s\s+")
_DIGITS = re.compile(r"\d+")


# ── the tree ─────────────────────────────────────────────────────────

@dataclass
class Plan:
    """One item the tree implies: `ref` its name (the request row's id,
    `case:<id>` or `item-<thread>`), how it is made, the case behind it,
    its parts (row ids) and the threads it covers."""
    ref: str
    made: str
    kind: str = ""
    case_id: str = ""
    row_id: str = ""
    parts: list = field(default_factory=list)
    convs: set = field(default_factory=set)
    req_conv: str = ""
    part_convs: dict = field(default_factory=dict)


@dataclass
class Tree:
    """The items (`items`, ref -> Plan), the open rows that stand alone
    (`plain`), the merge pairs (merged, primary), the item each member row
    is in (`of_row`: request rows and parts), the open plain rows on each
    thread (`plain_on`) and the open rows whose case record names no open
    case (`orphans`)."""
    items: dict = field(default_factory=dict)
    plain: set = field(default_factory=set)
    merge_pairs: list = field(default_factory=list)
    of_row: dict = field(default_factory=dict)
    plain_on: dict = field(default_factory=dict)
    orphans: list = field(default_factory=list)


def _cs():
    try:
        from . import case_surface as mod
    except ImportError:
        import case_surface as mod
    return mod


def thread_of(row: dict) -> str:
    """A row's mail thread: its conversation id, else its Gmail thread id."""
    return str((row or {}).get("conversation_id") or (row or {}).get("gmail_thread_id") or "")


def _case_record(row: dict) -> str:
    try:
        rec = _cs()._row_case(row)
    except Exception:
        rec = {}
    return str(rec.get("case") or rec.get("id") or "") if isinstance(rec, dict) else ""


def derive(snap: _reg.Snap) -> Tree:
    """The tree `snap` implies (the rules in the module docstring). Pure:
    reads only the snapshot."""
    tree = Tree()
    rows = snap.rows or {}
    by_id: dict = {str(r.get("id")): r for r in snap.closed or [] if isinstance(r, dict)}
    by_id.update(rows)
    case_ids: set = set()
    for case in sorted(snap.cases or [], key=lambda c: str(c.get("id"))):
        cid = str(case.get("id") or "")
        if not cid or str(case.get("status") or "") == "merged":
            continue    # a merged case's parts are the case it joined
        case_ids.add(cid)
        req = str(case.get("case_ledger_id") or "")
        ref, made = (req, "request_row") if req else (f"case:{cid}", "case_id")
        if ref in tree.items or (req and req in tree.of_row):
            continue
        try:
            lids = [str(i) for i in _cs().ledger_ids(case, open_only=False)]
            convs = {str(c) for c in _cs().threads(case, by_id)}
            parts_of = _cs().parts(case)
        except Exception:
            lids, convs, parts_of = ([req] if req else []), set(), []
        part_convs = {str(d.get("ledger_id")): str(d.get("conversation_id") or "")
                      for d in parts_of if d.get("ledger_id")}
        parts = [i for i in lids if i != req and i not in tree.of_row]
        for lid in parts:
            if not part_convs.get(lid):
                part_convs[lid] = thread_of(by_id.get(lid) or {})
        plan = Plan(ref=ref, made=made, kind=str(case.get("case_kind") or case.get("kind") or ""),
                    case_id=cid, row_id=req, parts=parts, convs=convs,
                    req_conv=thread_of(by_id.get(req) or {}) if req else "",
                    part_convs={lid: part_convs.get(lid, "") for lid in parts})
        tree.items[ref] = plan
        for lid in parts + ([req] if req else []):
            tree.of_row.setdefault(lid, ref)
    merges = {str(k): str(v) for k, v in (snap.merges or {}).items() if k and v}
    tree.merge_pairs = sorted(merges.items())
    on_thread: dict = defaultdict(list)
    for lid in sorted(rows):
        if lid in tree.of_row or lid in merges:
            continue
        cid = _case_record(rows[lid])
        if cid and cid not in case_ids:
            tree.orphans.append(lid)
        conv = thread_of(rows[lid])
        if conv:
            on_thread[conv].append(lid)
    for conv in sorted(on_thread):
        lids = on_thread[conv]
        if len(lids) < 2:
            continue
        ref, n = f"item-{conv[-12:]}", 1
        while ref in tree.items:
            n += 1
            ref = f"item-{conv[-12:]}-{n}"
        tree.items[ref] = Plan(ref=ref, made="thread", parts=list(lids), convs={conv}, req_conv=conv,
                               part_convs={lid: conv for lid in lids})
        for lid in lids:
            tree.of_row[lid] = ref
    for lid in sorted(rows):
        if lid not in tree.of_row and lid not in merges:
            tree.plain.add(lid)
            conv = thread_of(rows[lid])
            if conv:
                tree.plain_on.setdefault(conv, []).append(lid)
    return tree


def attach_plan(row: dict, tree: Tree) -> tuple[str, str]:
    """What the design's thread rule does with `row` over `tree` (rule 2
    of its attach plan), as (rule, ref): ("thread", item ref) when exactly
    one item covers its thread; ("thread_new", "row:<id>") when one plain
    row is there (code makes an item over both); ("ambiguous_thread", "")
    for two or more; ("none", "") for none or no thread. The row itself
    never counts."""
    conv = thread_of(row)
    if not conv:
        return "none", ""
    me = str(row.get("id") or "")
    items = sorted(ref for ref, p in tree.items.items() if conv in p.convs)
    plain = [lid for lid in tree.plain_on.get(conv, []) if lid != me]
    top = len(items) + len(plain)
    if top == 0:
        return "none", ""
    if top > 1:
        return "ambiguous_thread", ""
    return ("thread", items[0]) if items else ("thread_new", f"row:{plain[0]}")


# ── the comparison with the registry ─────────────────────────────────

def compare(tree: Tree, items: list, snap: _reg.Snap | None = None) -> list[dict]:
    """Where the tree differs from the registry's items (`items`, from
    item_registry.build over the same snapshot): [{"code", "key", "with"?}]
    with raw keys (the log hashes them)."""
    out: list[dict] = []
    merged = {m for m, _ in tree.merge_pairs}
    reg_of: dict = {}
    for it in items or []:
        for lid in getattr(it, "rows", {}) or {}:
            reg_of[str(lid)] = it.key
    group = {lid: tree.of_row.get(lid, f"row:{lid}") for lid in reg_of if lid not in merged}
    reg_groups: dict = defaultdict(set)
    tree_groups: dict = defaultdict(set)
    for lid, g in group.items():
        reg_groups[reg_of[lid]].add(g)
        tree_groups[g].add(reg_of[lid])
    for key in sorted(reg_groups):
        if len(reg_groups[key]) > 1:
            out.append({"code": "split", "key": key})
    for g in sorted(tree_groups):
        if len(tree_groups[g]) > 1:
            out.append({"code": "join", "key": f"item:{g}"})
    rows = (snap.rows if snap is not None else None) or {}
    case_threads: set = set()
    for ref in sorted(tree.items):
        plan = tree.items[ref]
        if plan.made == "case_id":
            out.append({"code": "case_no_row", "key": f"case:{plan.case_id}"})
        if plan.made == "request_row":
            for lid in plan.parts:
                conv = plan.part_convs.get(lid, "")
                if conv and conv != plan.req_conv:
                    out.append({"code": "part_other_thread", "key": f"row:{lid}"})
        if plan.made != "thread":
            case_threads |= plan.convs
    seen_mix: set = set()
    for lid in sorted(rows):
        if lid in merged:
            continue
        ref = tree.of_row.get(lid)
        if ref and tree.items[ref].made != "thread":
            continue
        conv = thread_of(rows[lid])
        if conv and conv in case_threads and conv not in seen_mix:
            seen_mix.add(conv)
            out.append({"code": "thread_case_mix", "key": f"conv:{conv}"})
    for lid in tree.orphans:
        out.append({"code": "orphan_part", "key": f"row:{lid}"})
    for m, p in tree.merge_pairs:
        out.append({"code": "merge_pair", "key": f"row:{m}", "with": f"row:{p}"})
    return out


# ── the signals of the cluster study ─────────────────────────────────

def char_wb(text: str, lo: int = NGRAMS[0], hi: int = NGRAMS[1]) -> list[str]:
    """Character n-grams inside word bounds, each word padded with one
    space on each side; a word no longer than n counts once (the analyzer
    the study used: scikit-learn's char_wb, lower-cased)."""
    out: list[str] = []
    add = out.append
    for w in _SPACES.sub(" ", str(text or "").lower()).split():
        w = f" {w} "
        size = len(w)
        for n in range(lo, hi + 1):
            off = 0
            add(w[off:off + n])
            while off + n < size:
                off += 1
                add(w[off:off + n])
            if off == 0:
                break
    return out


class Tfidf:
    """TF-IDF over `docs` (id -> text) as the study fitted it: char_wb
    n-grams, sublinear term counts (1 + ln tf), smoothed idf
    (ln((1 + n) / (1 + df)) + 1), terms kept in at least `min_df` rows and
    at most `max_df` of them (a share), each vector of unit length. Only
    the idf is kept; a vector is made when first asked for."""

    def __init__(self, docs: dict, *, min_df: int = MIN_DF, max_df: float | None = None) -> None:
        self.docs = docs
        df: Counter = Counter()
        for text in docs.values():
            df.update(set(char_wb(text)))
        n = len(docs)
        top = max_df * n if max_df is not None else float(n)
        self.idf = {t: math.log((1 + n) / (1 + v)) + 1.0 for t, v in df.items() if min_df <= v <= top}
        self._vec: dict = {}

    def vec(self, key: str) -> dict:
        got = self._vec.get(key)
        if got is None:
            tf = Counter(t for t in char_wb(self.docs.get(key, "")) if t in self.idf)
            w = {t: (1.0 + math.log(c)) * self.idf[t] for t, c in tf.items()}
            norm = math.sqrt(sum(x * x for x in w.values()))
            got = {t: x / norm for t, x in w.items()} if norm else {}
            self._vec[key] = got
        return got

    def sim(self, a: str, b: str) -> float:
        va, vb = self.vec(a), self.vec(b)
        if len(va) > len(vb):
            va, vb = vb, va
        return sum(x * vb.get(t, 0.0) for t, x in va.items())


@dataclass
class Rec:
    """One core row as the signals read it (in memory only)."""
    id: str
    open: bool
    conv: str
    sender: str
    identified: float | None
    closed: float | None
    own: frozenset
    toks: frozenset
    refs: frozenset
    people: frozenset


def _entities() -> Callable[[str], set]:
    """project_store.extract_entities (the reference identifiers its
    ENTITY_RE finds), or a finder of none where it cannot load."""
    try:
        try:
            from . import project_store as _ps
        except ImportError:
            import project_store as _ps
        return _ps.extract_entities
    except Exception:
        return lambda text: set()


def _people(raw: Any) -> frozenset:
    """The thread record's people names, spaces folded, lower case."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return frozenset()
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(re.sub(r"\s+", " ", str(p["name"]).strip().lower())
                     for p in raw if isinstance(p, dict) and p.get("name"))


class Corpus:
    """Every core row's signals, from one read: the name tokens, the two
    TF-IDF fits, the stream counts, and the indexes the rules look up.
    `from_rows` takes plain dicts (a test's, or read_corpus's)."""

    def __init__(self) -> None:
        self.recs: dict[str, Rec] = {}
        self.names: frozenset = frozenset()
        self.person: dict[str, frozenset] = {}
        self.part_df: Counter = Counter()
        self.projects: dict[str, frozenset] = {}
        self.text: Tfidf | None = None
        self.masked: Tfidf | None = None
        self.by: dict[str, dict] = {k: defaultdict(list) for k in
                                    ("conv", "sender", "person", "people", "ref", "project", "pid")}
        self.pids: dict[str, frozenset] = {}
        self._stream: dict[str, int] = {}
        self.signature: Any = None

    @classmethod
    def from_rows(cls, rows: list[dict], *, people: list | None = None, projects: list | None = None,
                  signature: Any = None, pids: dict | None = None) -> "Corpus":
        """`rows`: dicts with id, status, description, from_email,
        from_name, conversation_id, gmail_thread_id, date_identified,
        created_at, closed_at, source and `people` (the thread record's
        people list, or its JSON); every row of the ledger, a plugin's too
        (its words count for the name tokens only). `people`: (name,
        aliases) of the people store. `projects`: (project id, row id).
        `pids`: {row id: the person ids on its counterpart roles}
        (people.counterparts), None before the people store."""
        c = cls()
        c.signature = signature
        raw: set = set()
        for name, aliases in people or []:
            raw |= {t.lower() for t in TOK.findall(f"{name or ''} {aliases or ''}")}
        cap: Counter = Counter()
        low: Counter = Counter()
        core: list[dict] = []
        refs_of = _entities()
        for r in rows:
            raw |= {t.lower() for t in TOK.findall(str(r.get("from_name") or ""))}
            for t in TOK.findall(str(r.get("description") or "")):
                (cap if t[0].isupper() else low)[t.lower()] += 1
            if not str(r.get("source") or "").strip() and r.get("id"):
                core.append(r)
        c.names = frozenset(t for t in raw if cap[t] + low[t] == 0
                            or cap[t] / (cap[t] + low[t]) >= NAME_CAPITALISED)
        df: Counter = Counter()
        docs_w: dict = {}
        docs_m: dict = {}
        for r in core:
            lid = str(r["id"])
            desc = str(r.get("description") or "")
            toks = frozenset(t.lower() for t in TOK.findall(desc))
            own = frozenset(t.lower() for t in TOK.findall(str(r.get("from_name") or "")))
            df.update(toks)
            sender = str(r.get("from_email") or "").strip().lower()
            closed = _reg._ts(r.get("closed_at"))
            status = str(r.get("status") or "open")
            rec = Rec(id=lid, open=status not in _reg.CLOSED_STATUSES, conv=thread_of(r), sender=sender,
                      identified=_reg._ts(r.get("date_identified")) or _reg._ts(r.get("created_at")),
                      closed=closed, own=own, toks=toks, refs=frozenset(refs_of(desc)),
                      people=_people(r.get("people")))
            c.recs[lid] = rec
            docs_w[lid] = " ".join(t.lower() for t in TOK.findall(desc)
                                   if t.lower() not in own and t.lower() not in c.names)
            docs_m[lid] = _DIGITS.sub("#", desc.lower())
            c.part_df.update(rec.people)
        for lid, rec in c.recs.items():
            c.person[lid] = frozenset(t for t in rec.toks if t in c.names and df[t] <= PERSON_DF_MAX)
        proj: dict = defaultdict(set)
        for pid, lid in projects or []:
            if str(lid) in c.recs:
                proj[str(lid)].add(str(pid))
        c.projects = {k: frozenset(v) for k, v in proj.items()}
        c.pids = {str(k): frozenset(v) for k, v in (pids or {}).items() if str(k) in c.recs and v}
        c.text = Tfidf(docs_w, max_df=MAX_DF)
        c.masked = Tfidf(docs_m, max_df=None)
        for lid in sorted(c.recs):
            rec = c.recs[lid]
            if rec.conv:
                c.by["conv"][rec.conv].append(lid)
            if rec.sender:
                c.by["sender"][rec.sender].append(lid)
            for t in c.person[lid]:
                c.by["person"][t].append(lid)
            for p in rec.people:
                if c.part_df[p] <= PARTICIPANT_DF_MAX:
                    c.by["people"][p].append(lid)
            for x in rec.refs:
                c.by["ref"][x].append(lid)
            for p in c.projects.get(lid, ()):
                c.by["project"][p].append(lid)
            for p in sorted(c.pids.get(lid, ())):
                c.by["pid"][p].append(lid)
        return c

    # the pair signals, as the study's feat() names them

    def sim_c(self, a: str, b: str) -> float:
        return self.text.sim(a, b) if self.text else 0.0

    def stream_row(self, a: str) -> int:
        """How many rows of a's sender on other threads read the same with
        the digits masked (similarity 0.7 or more)."""
        got = self._stream.get(a)
        if got is None:
            ra = self.recs[a]
            got = 0
            if ra.sender and self.masked is not None:
                for b in self.by["sender"].get(ra.sender, ()):
                    if b != a and self.recs[b].conv != ra.conv and self.masked.sim(a, b) >= STREAM_SIM:
                        got += 1
            self._stream[a] = got
        return got

    def stream_pair(self, a: str, b: str) -> bool:
        """The stream veto: both rows come from a template source and they
        share no reference identifier."""
        if self.recs[a].refs & self.recs[b].refs:
            return False
        return self.stream_row(a) >= STREAM_MIN and self.stream_row(b) >= STREAM_MIN

    def counterpart(self, a: str, b: str) -> bool:
        """The same counterpart (counterpart_basis's answer)."""
        return self.counterpart_basis(a, b)[0]

    def counterpart_basis(self, a: str, b: str) -> tuple[bool, str, bool]:
        """(the same counterpart, the basis, what the name tokens say): by
        person when both rows have people on their counterpart roles (a
        shared person decides; basis `person`, or `person_only` when the
        tokens would not match), else the tokens' answer (basis '')."""
        tokens = self.token_counterpart(a, b)
        pa, pb = self.pids.get(a), self.pids.get(b)
        if pa and pb:
            same = bool(pa & pb)
            return same, ("person" if tokens or not same else "person_only"), tokens
        return tokens, "", tokens

    def token_counterpart(self, a: str, b: str) -> bool:
        """The same counterpart from the rows' own fields (the test before
        the people store): the same address, a shared person-name token,
        or a shared rare participant of the thread record."""
        ra, rb = self.recs[a], self.recs[b]
        if ra.sender and ra.sender == rb.sender:
            return True
        if self.person.get(a, frozenset()) & self.person.get(b, frozenset()):
            return True
        return any(self.part_df[p] <= PARTICIPANT_DF_MAX for p in ra.people & rb.people)

    def gap_days(self, a: str, b: str) -> float:
        ta, tb = self.recs[a].identified or 0.0, self.recs[b].identified or 0.0
        return abs(ta - tb) / DAY_S

    def first_open(self, a: str, b: str) -> bool:
        """Both open at once: the earlier row was still open (to the
        minute) when the later one came."""
        ra, rb = self.recs[a], self.recs[b]
        first, second = (ra, rb) if (ra.identified or 0) <= (rb.identified or 0) else (rb, ra)
        return first.closed is None or first.closed >= (second.identified or 0) - OPEN_SLACK_S

    def same_project(self, a: str, b: str) -> bool:
        return bool(self.projects.get(a, frozenset()) & self.projects.get(b, frozenset()))


def read_signature(conn) -> tuple:
    """A cheap fingerprint of what the corpus reads: the ledger's row count
    and newest change, the project store's people, the project links'
    count, the rows' people links."""
    out: list = []
    for sql in ("SELECT COUNT(*), MAX(updated_at) FROM ledger",
                "SELECT COUNT(*), MAX(updated_at) FROM people",
                "SELECT COUNT(*) FROM project_ledger",
                "SELECT COUNT(*), MAX(at), COUNT(person_id) FROM item_people"):
        try:
            out.append(tuple(conn.execute(sql).fetchone() or ()))
        except sqlite3.Error:
            out.append(())
    return tuple(out)


def read_corpus(conn, *, signature: Any = None) -> Corpus:
    """The corpus from the ledger database on `conn` (read-only use): every
    row's text fields and the thread record's people, the people store's
    names, the project links, and in an owner process the person ids on
    each row's counterpart roles (people.counterparts; none before the
    people store). A missing table reads as empty."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ledger)")}
    want = ["id", "status", "description", "from_email", "from_name", "conversation_id",
            "gmail_thread_id", "date_identified", "created_at", "closed_at", "source"]
    have = [c for c in want if c in cols]
    people_sql = ("CASE WHEN json_valid(metadata) THEN json_extract(metadata, '$.thread_brief.people') END"
                  if "metadata" in cols else "NULL")
    cur = conn.execute(f"SELECT {', '.join(have)}, {people_sql} FROM ledger")
    rows = []
    for t in cur:
        d = dict(zip(have, t[:-1]))
        d["people"] = t[-1]
        rows.append(d)
    try:
        ppl = [(r[0], r[1]) for r in conn.execute("SELECT name, aliases FROM people")]
    except sqlite3.Error:
        ppl = []
    try:
        # The firm links: the intake rule's guess offers no merge (r3).
        try:
            from . import project_store as _ps
        except ImportError:
            import project_store as _ps
        proj = _ps.firm_links(conn)
    except sqlite3.Error:
        proj = []
    return Corpus.from_rows(rows, people=ppl, projects=proj, signature=signature, pids=_counterparts(conn))


def _counterparts(conn) -> dict | None:
    """people.counterparts on the ledger connection, None when the people
    store or the links cannot be read (the tokens' test stands)."""
    try:
        try:
            from . import people as _people
        except ImportError:
            import people as _people
        return _people.counterparts(conn)
    except Exception:
        return None


# ── what code would do with each plain row ───────────────────────────

def _target(lid: str, tree: Tree) -> str:
    ref = tree.of_row.get(lid)
    return f"item:{ref}" if ref else f"row:{lid}"


def _before(a: str, b: str, corpus: Corpus) -> bool:
    """a came in before b (ties by id)."""
    return (corpus.recs[a].identified or 0.0, a) < (corpus.recs[b].identified or 0.0, b)


def _seen(y: str, x: str, tree: Tree, corpus: Corpus, merged: set) -> bool:
    """y may be looked at from plain row x: another row, not merged away,
    and when it is a plain row too, the earlier of the two."""
    if y == x or y in merged or y not in corpus.recs:
        return False
    return y not in tree.plain or _before(y, x, corpus)


def _in_pool(rec: Rec, now: float, days: int) -> bool:
    return rec.open or (rec.closed is not None and rec.closed >= now - days * DAY_S)


def place_one(x: str, tree: Tree, snap_row: dict, corpus: Corpus, now: float, merged: set) -> list[dict]:
    """The lines for one open plain row `x` (raw keys): an attach, an
    ambiguous thread, or its offers and vetoes."""
    out: list[dict] = []
    key = f"row:{x}"
    rule, ref = attach_plan(snap_row or {"id": x}, tree)
    if rule == "thread":
        return [{"code": "attach", "rule": "thread", "key": key, "with": f"item:{ref}"}]
    if rule == "ambiguous_thread":
        return [{"code": "ambiguous", "rule": "thread", "key": key}]
    rx = corpus.recs.get(x)
    if rx is None:
        return out
    if rx.conv:
        closed = [y for y in corpus.by["conv"].get(rx.conv, ())
                  if y != x and y not in merged and y not in tree.of_row
                  and not corpus.recs[y].open and _in_pool(corpus.recs[y], now, RENEW_DAYS)]
        if closed:
            y = max(closed, key=lambda i: (corpus.recs[i].closed or 0.0, i))
            return [{"code": "attach", "rule": "renew", "key": key, "with": f"row:{y}"}]
    best: dict = {}
    for r in sorted(rx.refs):
        for y in corpus.by["ref"].get(r, ()):
            if not _seen(y, x, tree, corpus, merged) or not _in_pool(corpus.recs[y], now, REF_DAYS):
                continue
            t = _target(y, tree)
            score = (len(rx.refs & corpus.recs[y].refs), 1 if t.startswith("item:") else 0, corpus.sim_c(x, y))
            if t not in best or score > best[t]:
                best[t] = score
    if best:
        t = max(best, key=lambda k: (best[k], k))
        return [{"code": "attach", "rule": "ref", "key": key, "with": t}]
    cands: set = set(corpus.by["sender"].get(rx.sender, ())) if rx.sender else set()
    for tok in corpus.person.get(x, ()):
        cands |= set(corpus.by["person"].get(tok, ()))
    for p in rx.people:
        cands |= set(corpus.by["people"].get(p, ()))
    for p in corpus.projects.get(x, ()):
        cands |= set(corpus.by["project"].get(p, ()))
    for p in corpus.pids.get(x, ()):
        cands |= set(corpus.by["pid"].get(p, ()))
    found: dict = {"r2": {}, "r3": {}}
    for y in sorted(cands):
        if not _seen(y, x, tree, corpus, merged):
            continue
        ry = corpus.recs[y]
        if (rx.conv and ry.conv == rx.conv) or not _in_pool(ry, now, RENEW_DAYS):
            continue
        gap = corpus.gap_days(x, y)
        if gap > R2_DAYS:
            continue
        sim = corpus.sim_c(x, y)
        near = sim >= R2_SIM and corpus.first_open(x, y)
        same, basis, tokens = corpus.counterpart_basis(x, y) if near else (False, "", False)
        r2 = near and same
        t = _target(y, tree)
        if near and tokens and not same:
            out.append({"code": "apart", "rule": "r2", "key": key, "with": t, "basis": "person"})
        r3 = not r2 and gap <= R3_DAYS and sim >= R3_SIM and corpus.same_project(x, y)
        if not (r2 or r3):
            continue
        rule = "r2" if r2 else "r3"
        if corpus.stream_pair(x, y):
            out.append({"code": "veto", "rule": rule, "key": key, "with": t,
                        **({"basis": basis} if r2 and basis else {})})
            continue
        if sim > found[rule].get(t, (-1.0, "", ""))[0]:
            found[rule][t] = (sim, y, basis if r2 else "")
    rule = "r2" if found["r2"] else "r3"
    pick = found[rule]
    if not pick:
        return out
    offers: dict = {t: s for t, (s, _y, _b) in pick.items() if t.startswith("item:")}
    bases: dict = {t: b for t, (_s, _y, b) in pick.items() if t.startswith("item:")}
    rows = sorted(t[4:] for t in pick if t.startswith("row:"))
    if len(rows) == 1:
        offers[f"row:{rows[0]}"] = pick[f"row:{rows[0]}"][0]
        bases[f"row:{rows[0]}"] = pick[f"row:{rows[0]}"][2]
    elif rows:
        offers["rows:" + ",".join(rows)] = max(pick[f"row:{r}"][0] for r in rows)
        got = {pick[f"row:{r}"][2] for r in rows}
        bases["rows:" + ",".join(rows)] = "person_only" if "person_only" in got else \
            ("person" if "person" in got else "")
    cap = OFFER_CAP if rule == "r2" else min(OFFER_CAP, R3_SLOTS)
    for t in sorted(offers, key=lambda k: (-offers[k], k))[:cap]:
        out.append({"code": "offer", "rule": rule, "key": key, "with": t,
                    **({"basis": bases[t]} if bases.get(t) else {})})
    return out


def _forms(attaches: list[dict]) -> list[dict]:
    """The items the attaches would make: each attach is an edge from its
    row to its target, every row has one; a chain ending at a plain row (a
    row that attaches nowhere, or a closed one) makes one item there, of
    every row on the chain. A chain ending at an item joins it and makes
    none. Never two items in one: each row has one edge."""
    edge = {a["key"]: (a["with"], a["rule"]) for a in attaches}
    groups: dict = defaultdict(lambda: {"n": 0, "rules": set()})
    for start in edge:
        node, rules, seen = start, set(), {start}
        while node in edge:
            nxt, rule = edge[node]
            rules.add(rule)
            if nxt in seen:
                break
            seen.add(nxt)
            node = nxt
        if node.startswith("item:"):
            continue
        g = groups[node]
        g["n"] += 1
        g["rules"] |= rules
    return [{"code": "form", "rule": "+".join(sorted(g["rules"])), "key": root, "n": g["n"] + 1}
            for root, g in sorted(groups.items())]


def placements(tree: Tree, snap: _reg.Snap, corpus: Corpus, *, now: float) -> list[dict]:
    """Every open plain row's lines (place_one), then the items the
    attaches would form (raw keys)."""
    merged = {m for m, _ in tree.merge_pairs}
    out: list[dict] = []
    for x in sorted(tree.plain):
        out += place_one(x, tree, (snap.rows or {}).get(x) or {"id": x}, corpus, now, merged)
    return out + _forms([d for d in out if d["code"] == "attach"])


# ── the log ──────────────────────────────────────────────────────────

def hashed(key: str) -> str:
    """A key as the log writes it: its kind, then `#` and the first 12 hex
    characters of the sha1 of the rest. Nothing in clear."""
    kind, _, value = str(key or "").partition(":")
    if not value:
        kind, value = "key", kind
    return f"{kind}:#{hashlib.sha1(value.encode()).hexdigest()[:12]}"


def log_path() -> Path | None:
    """The shadow's log in the owner-private directory; None in a process
    that is not the owner's, which writes nothing."""
    if not _ot.is_owner_process():
        return None
    return _ot.private_dir() / LOG_DIR / LOG_FILE


def _pair(rec: dict) -> tuple:
    return (str(rec.get("code") or ""), str(rec.get("rule") or ""), str(rec.get("key") or ""),
            str(rec.get("with") or ""))


def _logged_today(path: Path, day: str) -> set:
    """The (code, rule, key, with) the log's end holds for `day`."""
    seen: set = set()
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    except OSError:
        return seen
    try:
        size = os.fstat(fd).st_size
        os.lseek(fd, max(0, size - LOG_TAIL_BYTES), os.SEEK_SET)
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
            seen.add(_pair(rec))
    return seen


def line(found: dict, *, day: str, at: float) -> dict:
    """One log line from a raw finding: its code and rule, its keys
    hashed, its count; nothing else."""
    rec: dict = {"day": day, "at": round(float(at)), "code": str(found.get("code") or "")}
    if found.get("rule"):
        rec["rule"] = str(found["rule"])
    rec["key"] = hashed(str(found.get("key") or ""))
    if found.get("with"):
        rec["with"] = hashed(str(found["with"]))
    if isinstance(found.get("n"), int):
        rec["n"] = int(found["n"])
    if found.get("basis") in BASES:
        rec["basis"] = found["basis"]
    return rec


def append(found: list[dict], *, day: str, at: float, state: dict, path: Path | None) -> list[dict]:
    """Append each finding not logged yet today to `path`; the lines
    written."""
    if path is None:
        return []
    seen = state.get("seen")
    if not isinstance(seen, tuple) or seen[0] != day:
        seen = (day, _logged_today(Path(path), day))
        state["seen"] = seen
    lines = []
    for f in found:
        rec = line(f, day=day, at=at)
        p = _pair(rec)
        if p in seen[1]:
            continue
        seen[1].add(p)
        lines.append(rec)
    if not lines:
        return []
    d = Path(path).parent
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ot.check_owner_dir(d)
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(rec, sort_keys=True) + "\n" for rec in lines))
    return lines


# ── the shadow ───────────────────────────────────────────────────────

SHADOW_EVERY_S = _reg.SHADOW_EVERY_S


def due(state: dict, now: float) -> bool:
    """The shadow's cadence: at most every SHADOW_EVERY_S (the registry's)."""
    return float(now) - float(state.get("at") or 0) >= SHADOW_EVERY_S


def _extras(src) -> dict:
    """What the tree reads beyond Home's sources, read-only: the open work
    cases (the sources' own when a test gave them) and the merges."""
    cases = getattr(src, "cases", None)
    if cases is None:
        try:
            cases = _cs().load_cases()
        except Exception:
            cases = []
    return {"cases": list(cases or []), "merges": _merges()}


def _merges() -> dict:
    try:
        try:
            from . import project_store as _ps
        except ImportError:
            import project_store as _ps
        conn = _led.guarded_connect(_led.DB_PATH, read_only=True)
        try:
            conn.row_factory = sqlite3.Row
            return dict(_ps.merged_into(conn) or {})
        finally:
            conn.close()
    except Exception:
        return {}


def _live_pass(tree: Tree, snap: _reg.Snap, state: dict, *, now: float, day: str) -> list[dict]:
    """The placement pass over the live database, read-only. It reads the
    database's fingerprint first and does nothing when neither it, the day
    nor the tree changed since the last pass (it would log nothing new);
    the corpus is built for the pass and dropped after it."""
    conn = _led.guarded_connect(_led.DB_PATH, read_only=True)
    try:
        mark = (read_signature(conn), day, _tree_print(tree))
        if state.get("placed") == mark:
            return []
        corpus = read_corpus(conn, signature=mark[0])
    finally:
        conn.close()
    out = placements(tree, snap, corpus, now=now)
    state["placed"] = mark
    return out


def _tree_print(tree: Tree) -> str:
    return hashlib.sha1(json.dumps([sorted(tree.of_row.items()), sorted(tree.plain)]).encode()).hexdigest()


def shadow(src, state: dict, *, now: float | None = None, path: Path | None = None,
           extras: Callable[[Any], dict] | None = None,
           corpus: Callable[[], Corpus] | None = None) -> list[dict]:
    """Home's tick hook, beside item_registry.shadow (the same setting and
    cadence): the tree from Home's sources `src`, its differences from the
    registry, and what the placement rules would do; each line not logged
    today goes to the log (`path`, else log_path()). In a process that is
    not the owner's it reads and writes nothing. `state` is the caller's
    to keep between ticks; `corpus`, a test's, stands for the live read.
    The lines written. A failure in the placement pass is logged and
    leaves the tree's lines standing."""
    now = float(src.now if now is None else now)
    if not due(state, now) or getattr(src, "rows", None) is None:
        return []
    state["at"] = now
    path = path if path is not None else log_path()
    if path is None:
        return []
    snap = _reg.snapshot(src, **(extras or _extras)(src))
    day = snap.today.isoformat()
    tree = derive(snap)
    found = compare(tree, _reg.build(snap), snap)
    try:
        if corpus is not None:
            found += placements(tree, snap, corpus(), now=now)
        else:
            found += _live_pass(tree, snap, state, now=now, day=day)
    except Exception as e:
        print(f"item_tree: the placement pass failed: {str(e)[:200]}", file=sys.stderr)
    return append(found, day=day, at=now, state=state, path=path)


# ── the owner's command line ─────────────────────────────────────────

def read_log(path: Path | None = None) -> list[dict]:
    """Every line of the log; [] when there is none."""
    path = path or (_ot.private_dir() / LOG_DIR / LOG_FILE)
    try:
        data = _ot.read_owner_file(path)
    except FileNotFoundError:
        return []
    out = []
    for raw in data.decode("utf-8", "replace").splitlines():
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("code"):
            out.append(rec)
    return out


def report(days: int, *, today: date, path: Path | None = None) -> dict:
    """The lines of the last `days` days up to `today`: each line is one
    code, rule and key pair on one day. `codes` the tree's differences by
    code (and `keys`, the distinct keys); `placed` the placement lines by
    code and rule; `attach_to` attaches to an existing item or to a plain
    row; `formed` the items the attaches would make and their rows;
    `r2_basis` the r2 offers and vetoes by how the counterpart was decided
    (`tokens`, `person`, `person_only`) and the pairs held `apart`."""
    days = max(1, int(days))
    since = (today - timedelta(days=days - 1)).isoformat()
    recs = [r for r in read_log(path) if since <= str(r.get("day") or "") <= today.isoformat()]
    codes: Counter = Counter()
    keys: dict = defaultdict(set)
    placed: dict = defaultdict(Counter)
    attach_to: Counter = Counter()
    basis: Counter = Counter()
    formed = {"items": 0, "rows": 0}
    for r in recs:
        code = str(r["code"])
        if code in CODES:
            codes[code] += 1
            keys[code].add(str(r.get("key")))
        elif code == "form":
            formed["items"] += 1
            formed["rows"] += int(r.get("n") or 0)
        elif code in PLACE_CODES:
            placed[code][str(r.get("rule") or "")] += 1
            if code == "attach":
                attach_to["item" if str(r.get("with") or "").startswith("item:") else "row"] += 1
            if r.get("rule") == "r2":
                basis["apart" if code == "apart" else str(r.get("basis") or "tokens")] += 1
    order = {c: i for i, c in enumerate(CODES)}
    return {"since": since, "until": today.isoformat(), "days": days,
            "codes": {c: codes[c] for c in sorted(codes, key=lambda c: order.get(c, 99))},
            "keys": {c: len(v) for c, v in keys.items()},
            "placed": {c: dict(sorted(placed[c].items(), key=lambda kv: (RULES.index(kv[0])
                                                                        if kv[0] in RULES else 99)))
                       for c in PLACE_CODES if c in placed},
            "attach_to": dict(attach_to), "formed": formed,
            "r2_basis": {k: basis.get(k, 0) for k in ("tokens", "person", "person_only", "apart")}}


def _print_report(rep: dict) -> None:
    print(f"Item tree shadow, {rep['since']} to {rep['until']} (one line = one key pair on one day):")
    if not rep["codes"] and not rep["placed"] and not rep["formed"]["items"]:
        print("  none logged")
        return
    for code, n in rep["codes"].items():
        k = rep["keys"].get(code, 0)
        print(f"  {code:<18} {n:>6}  ({k} key{'' if k == 1 else 's'})")
    for code, by_rule in rep["placed"].items():
        print(f"  {code:<18} " + ", ".join(f"{rule or '-'} {n}" for rule, n in by_rule.items()))
    if rep["attach_to"]:
        print(f"  attached to an item {rep['attach_to'].get('item', 0)}, "
              f"to a row standing alone {rep['attach_to'].get('row', 0)}")
    print(f"  items the attaches would form: {rep['formed']['items']} "
          f"over {rep['formed']['rows']} rows")
    b = rep.get("r2_basis") or {}
    if any(b.values()):
        print(f"  r2 counterpart: by name tokens {b.get('tokens', 0)}, "
              f"by person {b.get('person', 0) + b.get('person_only', 0)} "
              f"(found only by person {b.get('person_only', 0)}); kept apart by person {b.get('apart', 0)}")


def _rows_by_id(conn, ids) -> dict:
    out: dict = {}
    ids = sorted({str(i) for i in ids if i})
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        for r in cur.execute(f"SELECT * FROM ledger WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            d = _led._row_to_dict(r)
            out[str(d["id"])] = d
    return out


def plan(*, conn=None, cases: list | None = None, today: date | None = None) -> dict:
    """The census a backfill of today's tree would produce, read-only and
    counts only: every work case (open and closed), the open core rows,
    the merges and the repeats. `unread` holds a plain line for each of
    the cases and the merges that could not be read: a census without
    them counts nothing."""
    own = conn is None
    conn = conn or _led.guarded_connect(_led.DB_PATH, read_only=True)
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    unread: list = []
    try:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        rows = {}
        for r in cur.execute("SELECT * FROM ledger WHERE status NOT IN ('completed', 'closed') AND "
                             + _led.CORE_ROW_SQL + " AND NOT " + _led.MADE_ITEM_SQL):
            d = _led._row_to_dict(r)
            rows[str(d["id"])] = d
        if cases is None:
            cases = _cs().load_cases(conn, open_only=False, errors=unread)
        cases = [c for c in cases or [] if isinstance(c, dict) and c.get("id")]
        member_ids: set = set()
        for case in cases:
            try:
                member_ids |= set(_cs().ledger_ids(case, open_only=False))
            except Exception:
                pass
        closed = [r for lid, r in _rows_by_id(conn, member_ids - set(rows)).items()]
        try:
            merges_all = int(conn.execute("SELECT COUNT(*) FROM item_merges").fetchone()[0])
        except sqlite3.Error:
            merges_all = 0
        merges = _merges_on(conn, unread)
        try:
            folded = int(conn.execute(
                "SELECT COUNT(DISTINCT id) FROM ledger WHERE id IN (SELECT entry_id FROM ledger_events "
                "WHERE kind = 'close' AND signal = 'duplicate_of') OR (CASE WHEN json_valid(metadata) THEN "
                "json_extract(metadata, '$.closed_by.signal') END) = 'duplicate_of'").fetchone()[0])
        except sqlite3.Error:
            folded = 0
        try:
            st = _led.parts_state(conn, count=True)
            schema = {"column": st["column"], "parts": st["parts"], "items": st["items"],
                      "broken": st["broken"], "guards": sum(v == "ok" for v in st["schema"].values()),
                      "of": len(st["schema"])}
        except sqlite3.Error:
            schema = {"column": False, "parts": None, "items": None, "broken": None, "guards": 0,
                      "of": len(_led.PART_SCHEMA)}
    finally:
        conn.row_factory = factory
        if own:
            conn.close()
    snap = _reg.Snap(today=today or _led.local_today(), rows=rows, closed=closed, cases=cases, merges=merges)
    tree = derive(snap)
    made = Counter(p.made for p in tree.items.values())
    case_parts = [lid for p in tree.items.values() if p.made != "thread" for lid in p.parts]
    thread_parts = [lid for p in tree.items.values() if p.made == "thread" for lid in p.parts]
    codes = Counter(f["code"] for f in compare(tree, [], snap) if f["code"] not in ("split", "join"))
    return {"cases": len(cases), "cases_open": sum(1 for c in cases if str(c.get("status")) == "open"),
            "items": {m: made.get(m, 0) for m in MADE}, "items_total": len(tree.items),
            "request_rows": made.get("request_row", 0),
            "parts": {"case": len(case_parts), "case_open": sum(1 for lid in case_parts if lid in rows),
                      "thread": len(thread_parts)},
            "shared_threads": made.get("thread", 0),
            "open_rows": len(rows), "plain_open": len(tree.plain), "orphans": len(tree.orphans),
            "repeats": {"merges": merges_all, "merges_open_primary": len(tree.merge_pairs),
                        "folded": folded},
            "codes": {c: codes[c] for c in CODES if codes.get(c)},
            "parts_column": schema, "unread": unread}


def _merges_on(conn, errors: list | None = None) -> dict:
    """The open merges (project_store.merged_into) on `conn`, read with
    rows by name; {} when they cannot be read, with its plain line added
    to `errors` when the caller passes a list."""
    try:
        try:
            from . import project_store as _ps
        except ImportError:
            import project_store as _ps
        with _cs().by_name(conn):
            return {str(k): str(v) for k, v in (_ps.merged_into(conn) or {}).items()}
    except Exception as e:
        if errors is not None:
            errors.append(_cs().unread_line("the merges", e))
        return {}


def _print_plan(p: dict) -> None:
    it = p["items"]
    print(f"Work cases: {p['cases']} ({p['cases_open']} open)")
    print(f"Items: {p['items_total']} ({it['request_row']} request rows become the item, "
          f"{it['case_id']} made for a case with no request row, {it['thread']} made for a shared thread)")
    print(f"Parts: {p['parts']['case']} of cases ({p['parts']['case_open']} open), "
          f"{p['parts']['thread']} on shared threads")
    print(f"Request rows: {p['request_rows']}; shared threads: {p['shared_threads']}")
    print(f"Open rows: {p['open_rows']}, of them standing alone: {p['plain_open']}; "
          f"with a case record naming no open case: {p['orphans']}")
    r = p["repeats"]
    print(f"Repeats (never parts): {r['merges']} merges ({r['merges_open_primary']} with an open primary), "
          f"{r['folded']} rows closed as a repeat")
    if p["codes"]:
        print("Codes: " + ", ".join(f"{c} {n}" for c, n in p["codes"].items()))
    print(parts_line(p.get("parts_column") or {}))
    for line in p.get("unread") or []:
        print(f"Not counted: {line}")


def parts_line(c: dict) -> str:
    """The plan's line on the database's parts column (ledger.parts_state)."""
    if not c.get("column"):
        return "Parts column: not added yet (the next open of the database adds it)"
    broken = f", {c['broken']} breaking the shape" if c.get("broken") else ""
    return (f"Parts column: added, {c.get('guards', 0)} of {c.get('of', 0)} shape guards in place; "
            f"rows under an item: {c.get('parts', 0)}{broken}; items: {c.get('items', 0)}")


# ── the backfill: work cases onto rows (the owner's step) ───────────
# backfill makes each work case's rows mirror it (case_tree.sync: the
# request row promoted to be the case's item, or an item made with the
# case's id, and each part's row put under it), one transaction per case,
# idempotent and resumable, and turns dual-write on so the rows follow the
# store from then on. Rows that share a mail thread are not made into
# items here: their one line with its parts inside changes what Home, the
# briefing and the reply queue show, which is the step that moves those
# surfaces (the parts design's B3). unbackfill turns dual-write off and
# puts every row back as it was, reading the events: each part's item
# before its first attach, each promoted row's type before its promotion;
# a made item is removed. verify checks the result against the store and
# the readers.

def _hashes(ids) -> list[str]:
    return sorted(hashed(f"row:{i}") for i in ids)


def _ct():
    try:
        from . import case_tree as mod
    except ImportError:
        import case_tree as mod
    return mod


def _cases_mod():
    try:
        from . import cases as mod
    except ImportError:
        import cases as mod
    return mod


def _case_ids(conn) -> list[str]:
    """Every work case's id; [] before the case store exists. Any other
    failure to read raises: a pass over no cases would look like success."""
    try:
        return [str(r[0]) for r in conn.execute("SELECT id FROM cases ORDER BY id")]
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return []   # no case store yet
        raise


def _thread_items(conn) -> int:
    """The shared threads a later step makes into items (counts only)."""
    try:
        return int(plan(conn=conn)["items"].get("thread", 0))
    except Exception:
        return 0


def backfill(*, dry_run: bool = False, conn=None) -> dict:
    """Mirror every work case onto rows (case_tree.sync per case, its own
    transaction), and turn dual-write on first. With `dry_run`, read-only:
    what it would write. Counts and hashed ids only: {"cases", "ops": {op:
    n}, "keys": {op: [hashed]}, "problems": [{"why", "key"}], "threads_left",
    "dry_run"}."""
    ct = _ct()
    own = conn is None
    if own:
        conn = (_led.guarded_connect(_led.DB_PATH, read_only=True) if dry_run
                else _cases_mod().connect())
    try:
        ops: Counter = Counter()
        keys: dict = defaultdict(set)
        problems: list = []
        ids = _case_ids(conn)
        if not dry_run:
            if conn.in_transaction:
                conn.commit()
            conn.execute("BEGIN IMMEDIATE")
            ct.set_tree(conn, True)
            conn.commit()
        for cid in ids:
            w = ct.want(conn, cid)
            if w is None:
                continue
            for o in ct.steps(conn, w):
                ops[o["op"]] += 1
                keys[o["op"]].add(o["row"])
                if o["op"] == "problem":
                    problems.append({"why": o["why"], "key": hashed(f"row:{o['row']}")})
            if not dry_run:
                got = ct.sync(conn, cid, actor=ct.BACKFILL_ACTOR, verb="backfill", force=True)
                if got.get("error"):
                    problems.append({"why": got["error"], "key": hashed(f"case:{cid}")})
        return {"cases": len(ids), "ops": dict(sorted(ops.items())),
                "keys": {op: _hashes(v) for op, v in sorted(keys.items())},
                "problems": problems, "threads_left": _thread_items(conn), "dry_run": bool(dry_run)}
    finally:
        if own:
            conn.close()


def _first_parent(conn, row_id: str):
    """The item a row was under before code first attached it (its first
    event that moved parent_id: [old, new]); None when it had none."""
    for (ev,) in conn.execute("SELECT evidence FROM ledger_events WHERE entry_id = ? AND kind IN "
                              "('add', 'update') ORDER BY seq", (row_id,)).fetchall():
        try:
            ch = (json.loads(ev or "{}") or {}).get("changed") or {}
        except (ValueError, AttributeError):
            continue
        pair = ch.get("parent_id") if isinstance(ch, dict) else None
        if isinstance(pair, list) and len(pair) == 2:
            return pair[0]
    return None


def unbackfill(*, conn=None) -> dict:
    """The way back: dual-write off, then per work case item (its own
    transaction) each part back under the item it had before (none, for
    every part the backfill attached) with its `part` key gone, and the
    item itself retired: a promoted row gets the type it had and loses
    `work`; a made item is removed. Idempotent. {"items", "parts",
    "demoted", "unmade", "problems"}."""
    ct = _ct()
    own = conn is None
    conn = conn or _cases_mod().connect()
    out = {"items": 0, "parts": 0, "demoted": 0, "unmade": 0, "problems": []}
    try:
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        ct.set_tree(conn, False)
        conn.commit()
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        items = cur.execute(
            "SELECT * FROM ledger WHERE type = ? AND (CASE WHEN json_valid(metadata) THEN "
            "json_extract(metadata, '$.work.case_id') END) IS NOT NULL ORDER BY id", (_led.ITEM,)).fetchall()
        case_items = {r["id"] for r in items}
        for item in items:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for part in _led._part_rows(conn, item["id"]):
                    was = _first_parent(conn, part["id"])
                    back = was if was and was not in case_items and _led.is_item(
                        _led._sql_row(conn, str(was))) else _led.DROP
                    _led.patch(part["id"], meta={"part": _led.DROP}, actor=ct.BACKFILL_ACTOR,
                               verb="unbackfill", what="taken_out", touch=False, parent_id=back, conn=conn)
                    out["parts"] += 1
                fresh = _led._sql_row(conn, item["id"])
                out[ct.retire(conn, fresh, actor=ct.BACKFILL_ACTOR, verb="unbackfill")] += 1
                out["items"] += 1
                conn.commit()
            except Exception as e:
                conn.rollback()
                out["problems"].append({"why": f"{type(e).__name__}: {str(e)[:160]}",
                                        "key": hashed(f"row:{item['id']}")})
        return out
    finally:
        if own:
            conn.close()


class _reading:
    """A step of verify that reads a source: a failure in it adds the
    source's plain line to `unread` and lets the other steps run."""

    def __init__(self, unread: list, what: str):
        self.unread, self.what = unread, what

    def __enter__(self):
        return self

    def __exit__(self, kind, e, tb):
        if e is not None and isinstance(e, Exception):
            self.unread.append(_cs().unread_line(self.what, e))
            return True
        return False


def structure(conn) -> dict:
    """The tree's shape read straight from the tables, with no reader in
    between (verify's second opinion, never resting on case_tree or a
    case surface): {check: set of row or case ids}. For every case not
    merged away, each part whose row is a core row other than the case's
    own request row is under an item (part_without_item); all of a case's
    parts are under one item (parts_under_two_items); that item is a row
    of type item (part_item_not_an_item) with no item above it
    (part_item_under_an_item); and no row anywhere is under a row that is
    missing or not an item (parent_not_item). Raises when the tables
    cannot be read (a store with no cases yet has nothing to check)."""
    bad: dict = defaultdict(set)
    try:
        parts = conn.execute(
            "SELECT cp.case_id, cp.ledger_id, l.parent_id, i.id, i.type, i.parent_id "
            "FROM case_parts cp JOIN cases c ON c.id = cp.case_id JOIN ledger l ON l.id = cp.ledger_id "
            "LEFT JOIN ledger i ON i.id = l.parent_id "
            "WHERE COALESCE(c.status, '') != 'merged' AND COALESCE(cp.ledger_id, '') != '' "
            "AND cp.ledger_id != COALESCE(c.case_ledger_id, '') AND " + _led.core_row_sql("l")).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
        parts = []   # no case store yet
    above: dict = defaultdict(set)
    for r in parts:
        case_id, lid, parent, item, kind, item_parent = (r[0], r[1], r[2], r[3], r[4], r[5])
        if not parent:
            bad["part_without_item"].add(str(lid))
            continue
        above[str(case_id)].add(str(parent))
        if item is None or kind != _led.ITEM:
            bad["part_item_not_an_item"].add(str(lid))
        elif item_parent:
            bad["part_item_under_an_item"].add(str(lid))
    for case_id, items in above.items():
        if len(items) > 1:
            bad["parts_under_two_items"].add(case_id)
    for r in conn.execute("SELECT p.id FROM ledger p LEFT JOIN ledger i ON i.id = p.parent_id "
                          "WHERE p.parent_id IS NOT NULL AND (i.id IS NULL OR i.type IS NOT 'item')"):
        bad["parent_not_item"].add(str(r[0]))
    return bad


def verify(*, conn=None) -> dict:
    """Check the backfill read-only: every case's item and parts as the
    store implies them (case_tree.steps has nothing left to do), no part
    whose item is missing or no item, no item a case does not want, the
    census of `plan` equal to the database's (parts_state), no new
    split or join against the registry for a case, no case whose own row a
    later request took over (cases.taken_over; `cases.py
    repair-request-rows` mends it), the readers' pins:
    no made item in the open rows the readers list (get_open_entries), in
    the closed rows Home lists or in the recently closed; every promoted
    row read as the type it had; every case item a case row to the close
    policy, the reply queue and the registry; and the shape read straight
    from the tables (structure). The connection is read with rows by name
    whatever its own row factory. Every source it reads must be read: one
    that cannot be (the cases through their surfaces, the merges, any
    step's table) puts its plain line in `unread`, and verify fails, since
    a check over what it could not read proves nothing. {"ok", "unread":
    [lines], "checks": {name: n failing}, "keys": {name: [hashed]},
    "census": {...}}."""
    ct = _ct()
    own = conn is None
    conn = conn or _led.guarded_connect(_led.DB_PATH, read_only=True)
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    bad: dict = defaultdict(set)
    unread: list = []
    want_parts, want_items = 0, set()
    st: dict = {}
    made: set = set()
    cases: list = []
    on = False
    try:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        with _reading(unread, "the work cases' rows"):
            for cid in _case_ids(conn):
                w = ct.want(conn, cid)
                if w is None:
                    continue
                if w.item:
                    want_items.add(w.item)
                    want_parts += len(w.parts)
                for o in ct.steps(conn, w):
                    name = {"make": "case_without_item", "promote": "case_without_item",
                            "attach": "part_not_attached", "take_out": "part_of_no_case",
                            "retire": "item_of_no_case", "problem": "problem"}.get(o["op"], "out_of_step")
                    if o["op"] in ("make", "promote") and w.status != "open":
                        name = "closed_case_without_item"
                    bad[name].add(o["row"])
        with _reading(unread, "the parts column"):
            st = _led.parts_state(conn, count=True)
        with _reading(unread, "the tree's shape"):
            for name, ids in structure(conn).items():
                bad[name] |= ids
        items: dict = {}
        with _reading(unread, "the items"):
            items = {r["id"]: r for r in cur.execute("SELECT * FROM ledger WHERE type = ?", (_led.ITEM,))}
            for iid, r in items.items():
                d = _led._row_to_dict(r)
                if iid in want_items and not _cases_mod().is_case_row(d):
                    bad["case_item_not_case_row"].add(iid)
                if _led.work_of(r).get("made") == _led.PROMOTED and d.get("type") == _led.ITEM:
                    bad["promoted_reads_as_item"].add(iid)
            closure = _led._closure_mod()
            for iid in want_items & set(items):
                d = _led._row_to_dict(items[iid])
                if _led.reply_owed(d) or closure.tier("user_replied_outlook", d) != closure.PROPOSAL:
                    bad["case_item_reads_new"].add(iid)
            made = {i for i, r in items.items() if _led.made_item(r)}
        with _reading(unread, "the open rows"):
            listed = {str(r.get("id")) for r in _led.get_open_entries(include_plugins=True)}
            bad["made_item_listed"] |= made & listed
        with _reading(unread, "the closed rows"):
            bad["made_item_closed_listed"] |= made & {str(r["id"]) for r in _led.get_recently_closed(
                days=3650)}
        with _reading(unread, "the census"):
            census = plan(conn=conn)
            unread += [line for line in census.get("unread") or [] if line not in unread]
            if census["parts_column"].get("parts") != want_parts:
                bad["census_parts"].add(f"{census['parts_column'].get('parts')}!={want_parts}")
            case_items_planned = census["items"]["request_row"] + census["items"]["case_id"]
            if case_items_planned != len(want_items):
                bad["census_items"].add(f"{case_items_planned}!={len(want_items)}")
        with _reading(unread, "the registry"):
            snap_rows = {}
            for r in cur.execute("SELECT * FROM ledger WHERE status NOT IN ('completed', 'closed') AND "
                                 + _led.CORE_ROW_SQL + " AND NOT " + _led.MADE_ITEM_SQL):
                snap_rows[str(r["id"])] = _led._row_to_dict(r)
            got: list = []
            cases = _cs().load_cases(conn, open_only=False, errors=got)
            merges = _merges_on(conn, got)
            unread += [line for line in got if line not in unread]
            snap = _reg.Snap(today=_led.local_today(), rows=snap_rows, cases=cases, merges=merges)
            tree = derive(snap)
            for f in compare(tree, _reg.build(snap), snap):
                if f["code"] in ("split", "join") and (str(f["key"]).startswith("case:") or any(
                        str(f["key"]).endswith(i) for i in want_items)):
                    bad[f"registry_{f['code']}"].add(str(f["key"]))
        with _reading(unread, "the request rows"):
            for f in _cases_mod().taken_over(conn):
                bad["request_row_taken_over"].add(f["case"])
        with _reading(unread, "the dual-write switch"):
            on = ct.tree_on(conn)
    finally:
        conn.row_factory = factory
        if own:
            conn.close()
    checks = {k: len(v) for k, v in sorted(bad.items()) if v}
    return {"ok": not checks and on and not unread, "dual_write": on, "unread": unread, "checks": checks,
            "keys": {k: sorted(hashed(f"row:{i}") for i in v)[:20] for k, v in sorted(bad.items()) if v},
            "census": {"case_items": len(want_items), "case_parts": want_parts,
                       "items": st.get("items"), "rows_under_an_item": st.get("parts"),
                       "made_items": len(made), "cases_read": len(cases)}}


# ── the metrics: structure writes and corrections, from events ───────
# Counts only, from ledger_events alone (the parts design's section 6.2):
# parts code attached (by actor), parts moved or taken out (by code, and
# by the owner, which no surface offers yet), roll-up closes by signal,
# the items roll-up opened again, parts closed with their item on his word,
# items made, promoted, retired and removed, and the --all-parts refusals
# by lane.

def metrics(days: int, *, conn=None, today: date | None = None) -> dict:
    days = max(1, int(days))
    since = ((today or _led.local_today()) - timedelta(days=days - 1)).isoformat()
    own = conn is None
    conn = conn or _led.guarded_connect(_led.DB_PATH, read_only=True)
    out: dict = defaultdict(Counter)
    try:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        try:
            evs = cur.execute("SELECT kind, signal, actor, evidence FROM ledger_events WHERE ts >= ? "
                              "ORDER BY seq", (since,)).fetchall()
        except sqlite3.OperationalError:
            evs = []
    finally:
        if own:
            conn.close()
    for e in evs:
        kind, sig, actor = e["kind"], str(e["signal"] or ""), str(e["actor"] or "")
        try:
            ev = json.loads(e["evidence"] or "{}")
        except ValueError:
            ev = {}
        ev = ev if isinstance(ev, dict) else {}
        code = actor.startswith(("code:", "detector:"))
        pair = (ev.get("changed") or {}).get("parent_id") if isinstance(ev.get("changed"), dict) else None
        if kind in ("add", "update") and isinstance(pair, list) and len(pair) == 2:
            old, new = pair
            who = "code" if code else "owner"
            if new and not old:
                out["attached"][actor if code else who] += 1
            elif old and new:
                out["moved"][who] += 1
            elif old and not new:
                out["taken_out"][f"{who}:{ev.get('verb') or ''}" if code else who] += 1
        if kind == "update" and ev.get("what") in ("promoted", "retired", "unmade"):
            out["items"][ev["what"]] += 1
        if kind == "add" and ((ev.get("changed") or {}).get("type") or [None, None])[-1] == _led.ITEM:
            out["items"]["made"] += 1
        if kind == "close" and sig in _led.ROLLUP_SIGNALS:
            out["rollup_closes"][sig] += 1
        if kind == "close" and ev.get("with_item"):
            out["closed_with_item"][sig] += 1
        if kind == "reopen" and sig == _led.PART_REOPENED:
            out["rollup_reopens"]["reopen"] += 1
        if kind == "renew" and actor == _led.ROLLUP_ACTOR:
            out["rollup_reopens"]["renew"] += 1
        if kind == "refuse" and sig == "all_parts":
            out["all_parts_refused"][actor.removeprefix("cli:") or "?"] += 1
    return {"since": since, "days": days, **{k: dict(sorted(v.items())) for k, v in sorted(out.items())}}


def _print_counts(title: str, got: dict) -> None:
    print(title)
    for line in got.get("unread") or []:
        print(f"  {line}")
    for k, v in got.items():
        if isinstance(v, dict):
            print(f"  {k}: " + (", ".join(f"{a} {n}" for a, n in v.items()) if v else "none"))
        elif not isinstance(v, list):
            print(f"  {k}: {v}")


def _structure_cmd(args) -> int:
    if args.cmd == "backfill" and not args.dry_run and not args.cases_only:
        print("Shared mail threads are not made into items yet (that step changes what Home and the "
              "briefing show). Run with --cases-only to mirror the work cases.", file=sys.stderr)
        return 2
    started = time.monotonic()
    if args.cmd == "backfill":
        got = backfill(dry_run=args.dry_run)
        title = ("Backfill, dry run (nothing written):" if args.dry_run
                 else "Backfill done (dual-write is on):")
    elif args.cmd == "unbackfill":
        got = unbackfill()
        title = "Unbackfill done (dual-write is off):"
    elif args.cmd == "verify":
        got = verify()
        title = ("Verify: all checks pass" if got["ok"] else
                 "Verify: failed, it could not read everything it checks" if got.get("unread") else
                 "Verify: checks failing")
    else:
        got = metrics(args.days)
        title = f"Parts metrics since {got['since']} (counts only):"
    if args.json:
        print(json.dumps(got, indent=2, sort_keys=True))
    else:
        _print_counts(title, got)
        if args.cmd == "backfill":
            print(f"  shared threads left for a later step: {got['threads_left']}")
        print(f"({time.monotonic() - started:.1f} s)")
    if args.cmd == "verify":
        return 0 if got["ok"] else 1
    return 1 if got.get("problems") else 0


def _refuse() -> int:
    print("item_tree.py reads the owner's own stores: run it as the owner.", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="item_tree.py",
                                 description="Items and their parts in shadow (read-only, owner only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report", help="the shadow's lines by code and by rule")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--json", action="store_true")
    pp = sub.add_parser("plan", help="the census a backfill would produce, counts only")
    pp.add_argument("--json", action="store_true")
    bp = sub.add_parser("backfill", help="mirror every work case onto rows (the owner's step)")
    bp.add_argument("--dry-run", action="store_true", help="read-only: what it would write")
    bp.add_argument("--cases-only", action="store_true",
                    help="work cases only (shared threads wait for a later step); needed for a run")
    bp.add_argument("--json", action="store_true")
    up = sub.add_parser("unbackfill", help="the way back: every row as it was before the backfill")
    up.add_argument("--json", action="store_true")
    vp = sub.add_parser("verify", help="check the backfill against the case store and the readers")
    vp.add_argument("--json", action="store_true")
    mp = sub.add_parser("metrics", help="structure writes and corrections, counts only")
    mp.add_argument("--days", type=int, default=7)
    mp.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not _ot.is_owner_process():
        return _refuse()
    if args.cmd in ("backfill", "unbackfill", "verify", "metrics"):
        return _structure_cmd(args)
    if args.cmd == "report":
        rep = report(args.days, today=_led.local_today())
        if args.json:
            print(json.dumps(rep, indent=2, sort_keys=True))
        else:
            _print_report(rep)
        return 0
    started = time.monotonic()
    got = plan()
    if args.json:
        print(json.dumps(got, indent=2, sort_keys=True))
    else:
        _print_plan(got)
        print(f"({time.monotonic() - started:.1f} s, nothing written)")
    return 1 if got.get("unread") else 0


if __name__ == "__main__":
    sys.exit(main())
