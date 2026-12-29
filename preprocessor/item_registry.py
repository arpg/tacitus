#!/usr/bin/env python3
"""One item: the obligations the owner would settle as one thing, as a
derived view over the ledger (docs/ARCHITECTURE.md, One item). Today the
registry runs in SHADOW: it builds the items beside Home, compares, and
logs where Home's lists disagree with it. No surface reads it.

An item is the ledger rows, the work case, the cards and the conversations
that one key names. The key rule, first match wins:

  1. `case:<case id>`  the row or its mail thread belongs to an open work
                       case (letters, reviews, forms, reports: case_surface)
  2. `conv:<conversation id>`  the row has a mail thread (a Gmail thread
                       id likewise)
  3. `row:<ledger id>` any other row

A row merged into another (project_store's `item_merges`) is followed to
its primary first, so it joins the primary's item wherever that lives. Two
asks on one thread are one item: its lead row decides its state, the others
are its parts.

How the other things resolve (`resolve(kind, value, snap)`):

  row           the rule above
  conversation  its case, else the one key its open rows share, else `conv:`
  draft         the rows its create and update records name
                (draft_events.ledger_ids_of), else the card's conversation
  card          a request or a card: its `draft_id` as a draft; else the
                rows, cases and conversations its values name
                (web_requests._keys); one key, or none
  proposal      the row that carries the close proposal
  view          a briefing or Home view item: its ledger id, else its
                conversation
  case          `case:<id>`
  chat          a conversation in the web chat: the rows and threads it
                names (thread_state.link_keys, item_threads); one that names
                several items attaches to none

A thing that resolves to no key, or to several, is `unresolved`.
`members(keys, snap)` says which rows and threads each key covers (item_context
reads the owner's word through it).

`state(item, today)`, first match wins: done (no open row, one closed
today), looks_done (a close proposal), held (the owner's Not done:
ledger.is_held), later (snoozed to a day), waiting (on them: a follow-up
day, or ledger.waiting_off_list), confirm (a card that needs the owner's
tap, Send or Create, waits for it), working (Tacitus writes its reply or
answers the owner's note), needs_you. Held wins over confirm: a held item
with a draft is held. `next_step(item)` is one of confirm, answer, reply,
do, check_done, wait, resume, none.

The shadow (`shadow`, from Home.tick when the web block's `home.registry`
is "shadow"; "off", the default, runs nothing) compares the items with the
lists Home built and appends one JSON line per disagreement to
`<private dir>/item-registry/disagreements.jsonl`, once per code and key a
day. A line holds codes and keys only: never a title, a line of mail or a
name. Row ids are written as `row:#` and the first 12 hex characters of
their sha1 (a hand-made row id can carry words from its description).
The codes:

  two_places      one item shows in two places, or twice in one
  held_card_left  a held item's card still shows (in Left for you, or
                  waiting in Action requests)
  ref_differs     an item on Home has another ref than at the last look
  state_differs   Home shows an item where its state does not put it
  unresolved      a line on Home names no item
  orphan_draft    a draft waits for Send with no row or case behind it
  not_selected    an item that needs the owner shows nowhere on Home

    item_registry.py report --days N [--json]   the counts by code
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from . import ledger as _led
    from . import owner_trust as _ot
except ImportError:  # run from preprocessor/
    import ledger as _led
    import owner_trust as _ot

_BOTCORE = str(Path(__file__).resolve().parents[1] / "botcore")
if _BOTCORE not in sys.path:
    sys.path.insert(0, _BOTCORE)
from botcore.chat.action_requests import GATED as _BOT_GATED  # noqa: E402

STATES = ("done", "looks_done", "held", "later", "waiting", "confirm", "working", "needs_you")
STEPS = ("confirm", "answer", "reply", "do", "check_done", "wait", "resume", "none")
CODES = ("two_places", "held_card_left", "ref_differs", "state_differs", "unresolved", "orphan_draft",
         "not_selected")
# Where each state puts an item on Home today: Left for you, Open, not now
# (`held`), So far today (`done`), or nowhere (`none`: Later and Waiting on
# them have no place yet).
PLACE = {"done": "done", "looks_done": "left", "held": "held", "later": "none", "waiting": "none",
         "confirm": "left", "working": "left", "needs_you": "left"}
# The order a row leads its item by: what decides the item first.
ROW_RANK = {"looks_done": 0, "held": 1, "needs_you": 2, "later": 3, "waiting": 4}
# The card kinds whose press passes the bot's confirmation gate: botcore's
# action_requests.GATED itself, the one list.
GATED = _BOT_GATED
# A card that sends a draft.
DRAFT_KINDS = frozenset({"send", "bulk", "schedule"})
CLOSED_STATUSES = ("completed", "closed")
# The shadow looks at most this often; a disagreement is logged once a day.
SHADOW_EVERY_S = 300
LOG_DIR = "item-registry"
LOG_FILE = "disagreements.jsonl"
# How much of the log's end the shadow reads to know what it logged today.
LOG_TAIL_BYTES = 256 * 1024
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def _gated() -> frozenset:
    """The gated card kinds (GATED)."""
    return GATED


# ── the snapshot one build reads ─────────────────────────────────────

@dataclass
class Snap:
    """What one build of the items reads. `snapshot(src)` takes it from
    Home's sources; a test builds one by hand."""
    today: date
    now: float = 0.0
    rows: dict = field(default_factory=dict)          # the open rows by id
    closed: list = field(default_factory=list)        # the rows closed today
    cases: list = field(default_factory=list)         # the open work cases
    merges: dict = field(default_factory=dict)        # merged row id -> its primary
    drafts: dict = field(default_factory=dict)        # draft id -> the row ids it names
    requests: dict = field(default_factory=dict)      # {"waiting": [...], "done": [...]}
    threads: dict = field(default_factory=dict)       # item_threads: key -> (channel, thread)
    conversations: list = field(default_factory=list)  # the web chat's needs_you conversations
    turns: dict = field(default_factory=dict)         # row id -> its reply turn
    notes: list = field(default_factory=list)         # the owner's notes on items


@dataclass
class Item:
    """One obligation: its key, its rows (the lead and its parts), the rows
    of it closed today, its work case, the waiting cards and the
    conversations that name it."""
    key: str
    today: date
    rows: dict = field(default_factory=dict)
    closed: list = field(default_factory=list)
    case: dict | None = None
    cards: list = field(default_factory=list)
    chats: list = field(default_factory=list)
    convs: set = field(default_factory=set)
    lead: str = ""
    parts: list = field(default_factory=list)
    writing: bool = False
    noting: bool = False


def _ts(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def snapshot(src, *, cases=None, merges=None, drafts=None, threads=None) -> Snap:
    """The Snap of Home's sources `src` (home_screen.Sources): its open
    rows (no plugin's), the rows closed on the owner's day, the requests,
    the conversations, the turns and the notes; the cases, merges, drafts
    and item threads as given (live_extras reads them). The briefing's own
    merges count too."""
    zone = src.zone
    today = datetime.fromtimestamp(src.now, zone).date()
    open_ids = getattr(src, "open_ids", None)
    rows = {str(lid): r for lid, r in (src.rows or {}).items()
            if lid and isinstance(r, dict) and not r.get("source")
            and (open_ids is None or lid in open_ids)}
    start = datetime.combine(today, datetime.min.time(), zone).timestamp()
    closed = [r for r in src.closed or [] if isinstance(r, dict) and r.get("id")
              and (_ts(r.get("closed_at")) or 0) >= start]
    merged = {str(o["id"]): str(o["merged_into"]) for o in (src.briefing or {}).get("open_obligations") or []
              if isinstance(o, dict) and o.get("id") and o.get("merged_into")}
    merged.update({str(k): str(v) for k, v in (merges or {}).items() if k and v})
    given = cases if cases is not None else getattr(src, "cases", None)
    return Snap(today=today, now=float(src.now), rows=rows, closed=closed,
                cases=[c for c in given or [] if isinstance(c, dict) and c.get("id")],
                merges=merged, drafts=dict(drafts or {}), requests=dict(src.requests or {}),
                threads=dict(threads or {}), conversations=list(getattr(src, "conversations", None) or []),
                turns=dict(getattr(src, "turns", None) or {}), notes=list(getattr(src, "notes", None) or []))


# ── the key rule ─────────────────────────────────────────────────────

def _cs():
    try:
        from . import case_surface as mod
    except ImportError:
        import case_surface as mod
    return mod


def _wr():
    try:
        from . import web_requests as mod
    except ImportError:
        import web_requests as mod
    return mod


def thread_of(row: dict) -> str:
    """A row's mail thread: its conversation id, else its Gmail thread id."""
    row = row or {}
    return str(row.get("conversation_id") or row.get("gmail_thread_id") or "")


def key_of(*, case: str = "", conv: str = "", row: str = "") -> str:
    """The key rule's one spelling, first match wins: `case:<id>` for a
    work case, else `conv:<conversation id>`, else `row:<ledger id>`; ''
    for none. The caller gives what it knows (a row already followed to
    its primary, a case already found); item_work builds its keys here."""
    case, conv, row = str(case or ""), str(conv or ""), str(row or "")
    if case:
        return f"case:{case}"
    if conv:
        return f"conv:{conv}"
    return f"row:{row}" if row else ""


def primary(lid: str, merges: dict | None) -> str:
    """Where a merged row leads (project_store's item_merges, merged id ->
    its primary), followed to the end; the row itself when it is not
    merged. A loop stops where it closes."""
    lid = str(lid or "")
    seen = {lid}
    while merges and lid in merges and str(merges[lid]) not in seen:
        lid = str(merges[lid])
        seen.add(lid)
    return lid


class _Keys:
    """The key rule over one snapshot: which open case owns a row or a
    thread, where a merge leads, the rows on each thread."""

    def __init__(self, snap: Snap) -> None:
        self.snap = snap
        self.by_id: dict = {str(r["id"]): r for r in snap.closed}
        self.by_id.update(snap.rows)
        self.merges = snap.merges
        self.case_ids: set = set()
        self.case_of_lid: dict = {}
        self.case_of_conv: dict = {}
        for case in sorted(snap.cases, key=lambda c: str(c.get("id"))):
            cid = str(case["id"])
            self.case_ids.add(cid)
            try:
                lids = _cs().ledger_ids(case, open_only=False)
                convs = _cs().threads(case, self.by_id)
            except Exception:
                lids, convs = [], set()
            for lid in lids:
                self.case_of_lid.setdefault(str(lid), cid)
            for conv in sorted(convs):
                self.case_of_conv.setdefault(str(conv), cid)
        self.on_conv: dict = {}
        for lid, row in snap.rows.items():
            conv = thread_of(row)
            if conv:
                self.on_conv.setdefault(conv, []).append(row)

    def primary(self, lid: str) -> str:
        return primary(lid, self.merges)

    def _row_case(self, row: dict) -> str:
        try:
            rec = _cs()._row_case(row)
        except Exception:
            rec = {}
        cid = str(rec.get("case") or rec.get("id") or "") if isinstance(rec, dict) else ""
        return cid if cid in self.case_ids else ""

    def row(self, row: dict) -> str:
        lid = self.primary(str(row.get("id") or ""))
        if not lid:
            return ""
        row = self.by_id.get(lid, row if str(row.get("id") or "") == lid else {"id": lid})
        cid = self.case_of_lid.get(lid) or self._row_case(row)
        conv = thread_of(row)
        if not cid and conv:
            cid = self.case_of_conv.get(conv, "")
        return key_of(case=cid, conv=conv, row=lid)

    def row_id(self, lid: str, conv: str = "") -> str:
        lid = str(lid or "")
        if not lid:
            return ""
        return self.row(self.by_id.get(lid) or {"id": lid, "conversation_id": conv})

    def conv(self, conv: str) -> str:
        conv = str(conv or "")
        if not conv:
            return ""
        if conv in self.case_of_conv:
            return key_of(case=self.case_of_conv[conv])
        keys = {self.row(r) for r in self.on_conv.get(conv, [])}
        return keys.pop() if len(keys) == 1 else key_of(conv=conv)

    def case(self, cid: str) -> str:
        return key_of(case=cid)


def _keys(snap: Snap) -> _Keys:
    """The key rule over `snap`, built once per snapshot."""
    got = getattr(snap, "_keys_memo", None)
    if got is None:
        got = _Keys(snap)
        snap._keys_memo = got
    return got


def key_for_row(row: dict, cases=(), merges: dict | None = None, rows: dict | None = None) -> str:
    """The key of one ledger row (the key rule above): `cases` the open work
    cases, `merges` merged id -> primary id, `rows` the open rows (where a
    merge leads)."""
    snap = Snap(today=date.min, rows=dict(rows or {}), cases=list(cases or ()), merges=dict(merges or {}))
    return _Keys(snap).row(row)


def _one(keys: set) -> str:
    keys.discard("")
    return next(iter(keys)) if len(keys) == 1 else ""


def _draft_key(draft_id: str, conv: str, snap: Snap, k: _Keys) -> str:
    lids = [str(i) for i in snap.drafts.get(str(draft_id)) or [] if i]
    if lids:
        return _one({k.row_id(i) for i in lids})
    return k.conv(conv)


def _card_key(value: Any, snap: Snap, k: _Keys) -> str:
    card = value.get("card") if isinstance(value, dict) and "card" in value else value
    if not isinstance(card, dict):
        return ""
    wr = _wr()
    vals = wr._values(card)
    for v in vals:
        if v.get("draft_id"):
            conv = next((str(x["conversation_id"]) for x in vals if x.get("conversation_id")), "")
            return _draft_key(str(v["draft_id"]), conv, snap, k)
    ids, convs = wr._keys(card)
    found = {k.row_id(i) for i in ids} | {k.conv(c) for c in convs} | {k.case(c) for c in wr._case_ids(card)}
    return _one(found)


def _store_key(key: str, k: _Keys) -> str:
    """An item_threads key (`row:<id>`, `case:<id>`, or a bare conversation
    id) as a registry key."""
    if key.startswith("row:"):
        return k.row_id(key[4:])
    if key.startswith("case:"):
        return k.case(key[5:])
    return k.conv(key)


def _chat_key(value: Any, snap: Snap, k: _Keys) -> str:
    if isinstance(value, (tuple, list)) and len(value) == 2:
        where = (str(value[0]), str(value[1]))
        return _one({_store_key(key, k) for key, at in snap.threads.items() if tuple(at) == where})
    if not isinstance(value, dict):
        return ""
    found = set()
    for i in value.get("_ids") or ():
        i = str(i)
        found.add(k.case(i) if i in k.case_ids and i not in k.by_id else k.row_id(i))
    found |= {k.conv(c) for c in value.get("_convs") or ()}
    if not found and value.get("channel"):
        return _chat_key((value.get("channel"), value.get("thread_key") or value.get("id") or ""), snap, k)
    return _one(found)


def resolve(kind: str, value: Any, snap: Snap) -> str:
    """The key of one thing (see the table above); '' when it names no item
    or several. `kind`: row, conversation, draft, card, proposal, view,
    case, chat."""
    k = _keys(snap)
    if kind in ("row", "proposal"):
        if isinstance(value, dict):
            return k.row(value)
        return k.row_id(str(value or ""))
    if kind == "conversation":
        return k.conv(str(value or ""))
    if kind == "draft":
        if isinstance(value, dict):
            return _draft_key(str(value.get("draft_id") or ""), str(value.get("conversation_id") or ""), snap, k)
        return _draft_key(str(value or ""), "", snap, k)
    if kind == "card":
        return _card_key(value, snap, k)
    if kind == "view":
        if not isinstance(value, dict):
            return ""
        lid, conv = str(value.get("ledger_id") or ""), str(value.get("conversation_id") or "")
        return k.row_id(lid, conv) if lid else k.conv(conv)
    if kind == "case":
        return k.case(str(value or ""))
    if kind == "chat":
        return _chat_key(value, snap, k)
    raise ValueError(f"no such kind: {kind}")


def members(keys, snap: Snap) -> dict[str, tuple[set, set]]:
    """{key: (row ids, conversation ids)}: what each key covers by the key
    rule over `snap`. The rows whose key it is (the open ones and those
    closed today), the rows merged into them, a work case's rows and
    threads, and the key's own conversation or row. A reader of every row
    on those threads (ledger.records) finds the rows closed earlier, so
    item_context asks here and joins nothing of its own."""
    k = _keys(snap)
    out: dict[str, tuple[set, set]] = {str(key): (set(), set()) for key in keys or () if key}
    if not out:
        return out
    for row in list(snap.rows.values()) + list(snap.closed):
        key = k.row(row)
        if key in out:
            out[key][0].add(str(row.get("id")))
            if thread_of(row):
                out[key][1].add(thread_of(row))
    for mid in snap.merges:
        key = k.row_id(str(mid))
        if key in out:
            out[key][0].add(str(mid))
    for case in snap.cases:
        key = k.case(str(case["id"]))
        if key in out:
            try:
                out[key][0].update(str(i) for i in _cs().ledger_ids(case, open_only=False))
                out[key][1].update(str(c) for c in _cs().threads(case, k.by_id))
            except Exception:
                pass
    for key, (ids, convs) in out.items():
        kind, _, value = key.partition(":")
        if kind == "conv" and value:
            convs.add(value)
        elif kind == "row" and value:
            ids.add(value)
    return out


# ── the items ────────────────────────────────────────────────────────

def _live(r: Any) -> bool:
    return isinstance(r, dict) and not r.get("working") and r.get("waiting", True) is not False


def row_state(row: dict, today: date) -> str:
    """One open row's own state (no cards, no turns): looks_done, held,
    later, waiting or needs_you; done for a closed one."""
    if str(row.get("status") or "open") in CLOSED_STATUSES:
        return "done"
    if isinstance(row.get("close_proposal"), dict):
        return "looks_done"
    if _led.is_held(row, today):
        return "held"
    day = today.isoformat()
    if str(row.get("snooze_until") or "")[:10] > day:
        return "later"
    if str(row.get("follow_up_after") or "")[:10] > day:
        return "waiting"
    try:
        if _led.waiting_off_list(row, today):
            return "waiting"
    except Exception:
        pass
    return "needs_you"


def _rank(lid: str, row: dict, today: date) -> tuple:
    try:
        owes = _led.reply_owed(row)
    except Exception:
        owes = False
    return (ROW_RANK.get(row_state(row, today), 9), 0 if owes else 1, _led.row_date(row) or "9999-99-99",
            str(row.get("date_identified") or ""), lid)


def _lead(item: Item, today: date) -> tuple[str, list]:
    order = sorted(item.rows, key=lambda lid: _rank(lid, item.rows[lid], today))
    return (order[0], order[1:]) if order else ("", [])


def build(snap: Snap) -> list[Item]:
    """The items of one snapshot: every open row, every row closed today,
    every open work case and every waiting card that names a key, each
    under its key; the conversations that name one item attach to it."""
    k = _keys(snap)
    items: dict[str, Item] = {}

    def item(key: str) -> Item:
        if key not in items:
            items[key] = Item(key=key, today=snap.today)
        return items[key]

    for lid, row in snap.rows.items():
        it = item(k.row(row))
        it.rows[lid] = row
    for row in snap.closed:
        if str(row["id"]) not in snap.rows:
            item(k.row(row)).closed.append(row)
    for case in snap.cases:
        item(k.case(str(case["id"]))).case = case
    for r in (snap.requests or {}).get("waiting") or []:
        if _live(r):
            key = _card_key(r, snap, k)
            if key:
                item(key).cards.append(r)
    for c in snap.conversations:
        if isinstance(c, dict) and c.get("channel"):
            key = _chat_key(c, snap, k)
            where = (str(c["channel"]), str(c.get("thread_key") or c.get("id") or ""))
            if key in items and where not in items[key].chats:
                items[key].chats.append(where)
    for tkey, where in snap.threads.items():
        key = _store_key(str(tkey), k)
        where = (str(where[0]), str(where[1]))
        if key in items and where not in items[key].chats:
            items[key].chats.append(where)
    for it in items.values():
        it.convs = {thread_of(r) for r in list(it.rows.values()) + it.closed if thread_of(r)}
        if it.case is not None:
            try:
                it.convs |= set(_cs().threads(it.case, k.by_id))
            except Exception:
                pass
        if it.key.startswith("conv:"):
            it.convs.add(it.key[5:])
        it.lead, it.parts = _lead(it, snap.today)
        it.writing = any(str((snap.turns.get(lid) or {}).get("state") or "") == "writing" for lid in it.rows)
        cid = it.key[5:] if it.key.startswith("case:") else ""
        it.noting = any(isinstance(n, dict) and n.get("state") == "working"
                        and ((n.get("lid") and n["lid"] in it.rows) or (n.get("conv") and n["conv"] in it.convs)
                             or (cid and n.get("case") == cid))
                        for n in snap.notes)
    return list(items.values())


def _card_kind(r: dict) -> str:
    card = r.get("card") if isinstance(r.get("card"), dict) else {}
    return str(card.get("kind") or "")


def _active(item: Item) -> str:
    gated = _gated()
    if any(_card_kind(r) in gated for r in item.cards):
        return "confirm"
    if item.writing or item.noting:
        return "working"
    return "needs_you"


def _case_waits(case: dict, today: date) -> bool:
    try:
        return bool(_cs().waits(case, today))
    except Exception:
        return False


def state(item: Item, today: date | None = None) -> str:
    """The item's one state (STATES), first match wins; held wins over
    confirm. A case decides its item, else its lead row; a lead row that
    needs the owner gives way to a card that waits for his tap, then to
    Tacitus's work on it (a reply being written, a note being answered)."""
    today = today or item.today
    if item.case is not None:
        return "later" if _case_waits(item.case, today) else _active(item)
    if not item.rows:
        return "done" if item.closed else _active(item)
    lead, _parts = _lead(item, today)
    st = row_state(item.rows[lead], today)
    return st if st in ("looks_done", "held", "later", "waiting") else _active(item)


def next_step(item: Item, today: date | None = None) -> str:
    """What comes next for the item (STEPS), in code."""
    st = state(item, today)
    fixed = {"done": "none", "looks_done": "check_done", "held": "resume", "later": "wait", "waiting": "wait",
             "confirm": "confirm", "working": "none"}
    if st in fixed:
        return fixed[st]
    if item.case is not None:
        try:
            asks = _cs().is_new(item.case) or bool(_cs().questions(item.case))
        except Exception:
            asks = False
        return "answer" if asks else "do"
    lead, _parts = _lead(item, today or item.today)
    row = item.rows.get(lead) or {}
    queued = row.get("reply_queue") if isinstance(row.get("reply_queue"), dict) else {}
    if queued.get("outcome") == "decision" and queued.get("note"):
        return "answer"
    try:
        if row and _led.reply_owed(row):
            return "reply"
    except Exception:
        pass
    return "do"


# ── Home's lists against the items ───────────────────────────────────

def entry_key(x: dict, snap: Snap) -> tuple[str, bool]:
    """(the key of a line Home lists, whether it names one): by its case,
    its request's card, its row, its mail thread or its conversation. A
    line that names nothing, or several items, gets `ref:<its ref>`."""
    k = _keys(snap)
    ref = str(x.get("id") or "")
    if x.get("_case"):
        return k.case(str(x["_case"])), True
    rid = str(x.get("_rid") or "")
    if rid:
        reqs = snap.requests or {}
        r = next((r for r in list(reqs.get("waiting") or []) + list(reqs.get("done") or [])
                  if isinstance(r, dict) and str(r.get("id") or "") == rid), None)
        if r is not None:
            key = _card_key(r, snap, k)
            return (key, True) if key else (f"ref:{ref}", False)
    if x.get("_lid"):
        return k.row_id(str(x["_lid"]), str(x.get("_conv") or "")), True
    if x.get("_conv"):
        return k.conv(str(x["_conv"])), True
    if x.get("_thread"):
        ch, tk = (list(x["_thread"]) + ["", ""])[:2]
        conv = next((c for c in snap.conversations if isinstance(c, dict)
                     and str(c.get("channel") or "") == str(ch)
                     and str(c.get("thread_key") or c.get("id") or "") == str(tk)), None)
        key = _chat_key(conv if conv is not None else (ch, tk), snap, k)
        if key:
            return key, True
    return f"ref:{ref}", False


def placed(left: list, held: list, done: list, snap: Snap) -> dict:
    """{key: [(place, line), ...]} for every line Home listed."""
    out: dict = {}
    for place, lines in (("left", left), ("held", held), ("done", done)):
        for x in lines or []:
            if isinstance(x, dict):
                key, _named = entry_key(x, snap)
                out.setdefault(key, []).append((place, x))
    return out


def refs_of(places: dict) -> dict:
    """{key: [Home's refs for it]} for the lines that name an item."""
    return {key: sorted({str(x.get("id") or "") for _p, x in hits})
            for key, hits in places.items() if not key.startswith("ref:")}


def _snap_of(items: list[Item]) -> Snap:
    rows, closed, cases = {}, [], []
    for it in items:
        rows.update(it.rows)
        closed += it.closed
        if it.case is not None:
            cases.append(it.case)
    today = items[0].today if items else date.min
    return Snap(today=today, rows=rows, closed=closed, cases=cases)


def _kind(ref: str) -> str:
    return ref.split(":", 1)[0] if ref else ""


def compare(items: list[Item], left: list, held: list, done: list, requests: list, *,
            snap: Snap | None = None, hidden: list = (), prev_refs: dict | None = None) -> list[dict]:
    """Where Home's lists (`left`: what is left, `held`: what the owner
    holds, `done`: So far today, each as home_screen builds it before the
    app's copy) and the waiting requests disagree with the items: a list of
    {"code", "key", "home"?, "state"?, "was"?, "now"?}. `hidden` are the
    lines a choice took off while its undo runs, and the ones folded under
    Still open (home_screen.still_open), skipped; `prev_refs` the
    refs at the last look (refs_of), for `ref_differs`."""
    snap = snap if snap is not None else _snap_of(items)
    by_key = {it.key: it for it in items}
    places = placed(left, held, done, snap)
    skip = {entry_key(x, snap)[0] for x in hidden or () if isinstance(x, dict)}
    out: list[dict] = []
    states = {it.key: state(it, snap.today) for it in items}
    flagged_held: set = set()
    for key, hits in places.items():
        if key in skip:
            continue
        where = "+".join(sorted({p for p, _x in hits}))
        if key not in by_key:
            out.append({"code": "unresolved", "key": key, "home": where})
            continue
        st = states[key]
        if len(hits) > 1:
            out.append({"code": "two_places", "key": key, "home": where, "state": st})
        got = {p for p, _x in hits}
        if st == "held" and any(p == "left" and x.get("kind") == "request" for p, x in hits):
            out.append({"code": "held_card_left", "key": key, "home": "left", "state": st})
            flagged_held.add(key)
        elif PLACE[st] not in got:
            out.append({"code": "state_differs", "key": key, "home": where, "state": st})
        old = (prev_refs or {}).get(key)
        now = sorted({str(x.get("id") or "") for _p, x in hits})
        if old and not set(old) & set(now):
            out.append({"code": "ref_differs", "key": key, "was": "+".join(sorted({_kind(r) for r in old})),
                        "now": "+".join(sorted({_kind(r) for r in now}))})
    for it in items:
        if it.key in places or it.key in skip:
            continue
        st = states[it.key]
        want = PLACE[st]
        if want == "left":
            out.append({"code": "not_selected", "key": it.key, "home": "none", "state": st})
        elif want != "none":
            out.append({"code": "state_differs", "key": it.key, "home": "none", "state": st})
    k = _keys(snap)
    gated = _gated()
    for r in requests or []:
        if not _live(r):
            continue
        key = _card_key(r, snap, k)
        if key in skip:
            continue
        kind = _card_kind(r)
        if key and key in by_key and states[key] == "held" and kind in gated and key not in flagged_held:
            out.append({"code": "held_card_left", "key": key, "home": "requests", "state": "held"})
            flagged_held.add(key)
        vals = _wr()._values(r.get("card"))
        if kind in DRAFT_KINDS or any(v.get("draft_id") for v in vals):
            it = by_key.get(key)
            if it is None or not (it.rows or it.closed or it.case is not None):
                out.append({"code": "orphan_draft", "key": key or f"ref:request:{r.get('id')}"})
    return out


# ── the shadow ───────────────────────────────────────────────────────

def live_extras(src) -> dict:
    """What a snapshot reads beyond Home's sources, read-only, each part {}
    or [] when it cannot be read: the open work cases (the sources' own
    when a test gave them), the merges (project_store.merged_into on a
    read-only connection), the rows each waiting draft names (the draft
    journal, read only when a card carries a draft) and the item threads."""
    out: dict = {"cases": getattr(src, "cases", None), "merges": {}, "drafts": {}, "threads": {}}
    if out["cases"] is None:
        try:
            out["cases"] = _cs().load_cases()
        except Exception:
            out["cases"] = []
    try:
        import sqlite3
        try:
            from . import project_store as _ps
        except ImportError:
            import project_store as _ps
        conn = _led.guarded_connect(_led.DB_PATH, read_only=True)
        try:
            conn.row_factory = sqlite3.Row
            out["merges"] = _ps.merged_into(conn)
        finally:
            conn.close()
    except Exception:
        out["merges"] = {}
    want: set = set()
    for r in (src.requests or {}).get("waiting") or []:
        if isinstance(r, dict):
            want |= {str(v["draft_id"]) for v in _wr()._values(r.get("card")) if v.get("draft_id")}
    if want:
        try:
            try:
                from . import draft_events as _de
            except ImportError:
                import draft_events as _de
            for _off, ev in _de.read_records(0):
                did = str(ev.get("draft_id") or "")
                if did in want:
                    lids = out["drafts"].setdefault(did, [])
                    lids += [i for i in _de.parse_ledger_ids(ev.get("ledger_ids") or ()) if i not in lids]
        except Exception:
            out["drafts"] = {}
    try:
        try:
            from . import item_threads as _it
        except ImportError:
            import item_threads as _it
        out["threads"] = _it.threads()
    except Exception:
        out["threads"] = {}
    return out


def log_path() -> Path | None:
    """The disagreement log in the owner-private directory; None in a
    process that is not the owner's, which writes nothing."""
    if not _ot.is_owner_process():
        return None
    return _ot.private_dir() / LOG_DIR / LOG_FILE


def safe_key(key: str) -> str:
    """A key as the log writes it: a case or a mail thread as it is (its
    id names no one), a row as `row:#<sha1>`, a line that named nothing as
    `ref:<its kind>:#<sha1>`."""
    kind, _, value = str(key).partition(":")
    if kind in ("case", "conv"):
        return key
    if kind == "ref":
        sub, _, rest = value.partition(":")
        return f"ref:{sub}:#{hashlib.sha1(rest.encode()).hexdigest()[:12]}"
    return f"{kind or 'key'}:#{hashlib.sha1(value.encode()).hexdigest()[:12]}"


# The fields a log line may carry: codes and keys, never words.
LINE_KEYS = ("day", "at", "code", "key", "home", "state", "was", "now")


def _logged_today(path: Path, day: str) -> set:
    """The (code, key) pairs the log's end holds for `day`."""
    seen: set = set()
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | _O_CLOEXEC)
    except OSError:
        return seen
    try:
        size = os.fstat(fd).st_size
        os.lseek(fd, max(0, size - LOG_TAIL_BYTES), os.SEEK_SET)
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("day") == day:
            seen.add((str(rec.get("code")), str(rec.get("key"))))
    return seen


def append(found: list[dict], *, day: str, at: float, state: dict, path: Path | None) -> list[dict]:
    """Append each disagreement not logged yet today to `path` (codes and
    keys only, the row ids hashed); the lines written."""
    if path is None:
        return []
    seen = state.get("seen")
    if not isinstance(seen, tuple) or seen[0] != day:
        seen = (day, _logged_today(path, day))
        state["seen"] = seen
    lines = []
    for d in found:
        rec = {"day": day, "at": round(float(at)), **{k: str(v) for k, v in d.items() if k in LINE_KEYS[2:]}}
        rec["key"] = safe_key(str(d.get("key") or ""))
        pair = (rec["code"], rec["key"])
        if pair in seen[1]:
            continue
        seen[1].add(pair)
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


def shadow(src, state: dict, *, now: float | None = None, path: Path | None = None,
           extras: Callable[[Any], dict] | None = None) -> list[dict]:
    """Home's tick hook (home.registry "shadow"): at most every
    SHADOW_EVERY_S, the items from `src` (Home's sources, with the lists
    build() made in `src.listed`) against Home's lists; each disagreement
    not logged today goes to the log (`path`, else log_path()). `state` is
    the caller's to keep between ticks. The lines written."""
    now = float(src.now if now is None else now)
    if now - float(state.get("at") or 0) < SHADOW_EVERY_S:
        return []
    listed = getattr(src, "listed", None) or {}
    if not listed or src.rows is None:
        return []
    state["at"] = now
    snap = snapshot(src, **(extras or live_extras)(src))
    items = build(snap)
    left, held, done = listed.get("left") or [], listed.get("held") or [], listed.get("done") or []
    found = compare(items, left, held, done, (src.requests or {}).get("waiting") or [], snap=snap,
                    hidden=list(listed.get("hidden") or []) + list(listed.get("quiet") or []),
                    prev_refs=state.get("refs"))
    state["refs"] = refs_of(placed(left, held, done, snap))
    return append(found, day=snap.today.isoformat(), at=now, state=state,
                  path=path if path is not None else log_path())


# ── Home's lists in the work record ─────────────────────────────────
# With the work record on (item_work.py), Home records what it lists as
# `shown` records (home_screen.Home._record_shown), on change and never on
# every tick. shown_changes() says what changed since the last look:
#   new    an item appears on Home
#   moved  it changes section: left (Left for you), held (Open, not now,
#          and what travel holds), done (So far today); after work
#          (home_screen.evening) evening (the short list) and morning
#          (what waits for the morning in the fold)
#   rank   its rank moved RANK_STEP or more from the rank last recorded
#   day    the first look of a new day finds it still listed: one showing
#          a day, as a briefing post is one, so the outcomes join gives a
#          long-listed item a window every day
#   gone   it has been off Home for GONE_TICKS looks in a row, GONE_S
#          seconds or more after the first of them
# Three places: one finished item above another moves it one place, and
# two in a row two; three or more changes what the first screen of a phone
# shows (about five lines). Two looks and a minute: a choice on Home hides
# its item for its 30-second undo, and a ledger write brings a look within
# seconds, so two looks alone can fall inside the undo; with the minute, an
# undone choice records nothing. A key on two lines is recorded at its
# first (left before held before done). Each record names the look's mode
# (normal, travel, vacation) and shape (day, evening). A look whose ledger read failed
# records nothing. At most SHOWN_DAY_MAX records a day (the expected day is
# about 100 to 300: see docs/ARCHITECTURE.md, The work record).

SHOWN_SURFACE = "home"
RANK_STEP = 3
GONE_TICKS = 2
GONE_S = 60.0
SHOWN_DAY_MAX = 1500


def home_lines(listed: dict) -> list[tuple[str, int, dict]]:
    """(section, rank, line) of every line Home shows: Left for you as the
    app draws it (`shown`, after travel; else `left`), or after work the
    short list (`evening`) and what waits for the morning (`morning`);
    Open, not now (what travel holds, then what the owner holds), So far
    today."""
    left = listed.get("shown")
    if left is None:
        left = listed.get("left") or []
    held = list(listed.get("away") or []) + list(listed.get("held") or [])
    after = listed.get("shape") == "evening"
    out = []
    for section, lines in (("evening" if after else "left", left), ("morning", listed.get("morning") or []),
                           ("held", held), ("done", listed.get("done") or [])):
        for rank, x in enumerate((x for x in lines if isinstance(x, dict)), 1):
            out.append((section, rank, x))
    return out


def _parts(key: str, x: dict, it: Item | None, snap: Snap) -> dict:
    """What a `shown` record names of the item: its key, its rows, its
    thread, its case and its keep level (item_work.item's fields)."""
    rows = list(it.rows) + [str(r["id"]) for r in it.closed] if it is not None else []
    if not rows and x.get("_lid"):
        rows = [str(x["_lid"])]
    convs = sorted(it.convs) if it is not None else []
    conv = str(x.get("_conv") or (key[5:] if key.startswith("conv:") else "") or (convs[0] if convs else ""))
    case = key[5:] if key.startswith("case:") else ""
    lead = (snap.rows.get(it.lead) or {}) if it is not None and it.lead else {}
    return {"key": key, "rows": rows, "conv": conv, "case": case,
            "keep": str(lead.get("keep_level") or x.get("keep_level") or "")}


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pressed(src, ref: str) -> float | None:
    """When the owner pressed the card a Home line of kind request stood
    for (`ref` "request:<message id>"): the card is now a status line in
    Action requests' answered ones and the line says it was acted on
    (thread_state.outcome `acted`, never one that expired or failed). The
    press is the owner's act on the item, which the work record would not
    see otherwise: a card for a mail thread with no row, a Publish or a
    Create card. None for any other line."""
    if not ref.startswith("request:"):
        return None
    rid = ref.split(":", 1)[1]
    try:
        from chat import thread_state as ts
    except ModuleNotFoundError:  # imported as preprocessor.item_registry
        from preprocessor.chat import thread_state as ts
    for r in (getattr(src, "requests", None) or {}).get("done") or []:
        if isinstance(r, dict) and str(r.get("id") or "") == rid and r.get("kind") == "status" \
                and not r.get("waiting") and ts.outcome(r.get("text")) == "acted":
            return max(float(r.get("posted_at") or 0), float(r.get("updated_at") or 0)) or None
    return None


def shown_changes(src, state: dict, *, now: float | None = None,
                  extras: Callable[[Any], dict] | None = None) -> list[tuple[dict, str, int | None, dict]]:
    """What changed on Home since the last look (see above), as the
    `shown` records to write: [(parts, section, rank, {"change", "since",
    "ref", "was"?})]. `state` is the caller's to keep (and to store across
    a restart); a look with nothing changed builds no items and returns
    []."""
    now = float(src.now if now is None else now)
    listed = getattr(src, "listed", None) or {}
    if not listed or src.rows is None:
        return []
    day = datetime.fromtimestamp(now, src.zone).date().isoformat()
    lines = home_lines(listed)
    fp = hashlib.sha1(json.dumps([day, [(sec, rank, str(x.get("id") or "")) for sec, rank, x in lines]])
                      .encode()).hexdigest()[:16]
    have = state.setdefault("items", {})
    if fp == state.get("fp") and not any(v.get("miss") for v in have.values()):
        return []
    if state.get("day") != day:
        state.update(day_count=0)
    snap = snapshot(src, **(extras or live_extras)(src))
    by_key = {it.key: it for it in build(snap)}
    current: dict = {}
    for section, rank, x in lines:
        key, _named = entry_key(x, snap)
        if key and key not in current:
            current[key] = (section, rank, x)
    new_day = bool(state.get("day")) and state.get("day") != day
    look = {k: str(listed[k]) for k in ("mode", "shape") if listed.get(k)}
    out: list = []
    for key, (section, rank, x) in current.items():
        was = have.get(key)
        extra: dict = {}
        if was is None:
            change, since = "new", now
        else:
            since = float(was.get("since") or now)
            if was.get("section") != section:
                change, extra = "moved", {"was": was.get("section")}
            elif abs(rank - int(was.get("rank") or 0)) >= RANK_STEP:
                change, extra = "rank", {"was": was.get("rank")}
            elif new_day:
                change = "day"
            else:
                was["miss"] = 0
                was.pop("off", None)
                continue
        parts = _parts(key, x, by_key.get(key), snap)
        have[key] = {"section": section, "rank": rank, "since": since, "parts": parts, "miss": 0,
                     "ref": str(x.get("id") or "")}
        out.append((parts, section, rank, {"change": change, "since": _stamp(since),
                                           "ref": str(x.get("id") or ""), **extra, **look}))
    for key in [k for k in have if k not in current]:
        rec = have[key]
        rec["miss"] = int(rec.get("miss") or 0) + 1
        off = float(rec.setdefault("off", now))  # the first look without it
        if rec["miss"] >= GONE_TICKS and now - off >= GONE_S:
            parts = rec.get("parts") or {"key": key}
            press = pressed(src, str(rec.get("ref") or ""))
            out.append((parts, str(rec.get("section") or ""), None,
                        {"change": "gone", "since": _stamp(float(rec.get("since") or now)), **look,
                         **({"pressed": _stamp(press)} if press else {})}))
            del have[key]
    room = max(0, SHOWN_DAY_MAX - int(state.get("day_count") or 0))
    if len(out) > room:
        state["dropped"] = int(state.get("dropped") or 0) + len(out) - room
        out = out[:room]
    state.update(fp=fp, day=day, day_count=int(state.get("day_count") or 0) + len(out))
    return out


# ── the report ───────────────────────────────────────────────────────

def read_log(path: Path | None = None) -> list[dict]:
    """Every line of the log; [] when there is none."""
    path = path or (_ot.private_dir() / LOG_DIR / LOG_FILE)
    try:
        data = _ot.read_owner_file(path)
    except FileNotFoundError:
        return []
    out = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("code"):
            out.append(rec)
    return out


def report(days: int, *, today: date, path: Path | None = None) -> dict:
    """The counts by code over the last `days` days up to `today`: each
    count is one key on one day; `keys` the distinct keys."""
    days = max(1, int(days))
    since = (today - timedelta(days=days - 1)).isoformat()
    recs = [r for r in read_log(path) if since <= str(r.get("day") or "") <= today.isoformat()]
    counts = Counter(str(r["code"]) for r in recs)
    keys: dict = {}
    for r in recs:
        keys.setdefault(str(r["code"]), set()).add(str(r.get("key")))
    return {"since": since, "until": today.isoformat(), "days": days,
            "counts": {c: counts[c] for c in sorted(counts, key=lambda c: (CODES.index(c) if c in CODES else 99, c))},
            "keys": {c: len(v) for c, v in keys.items()}}


def _print_report(rep: dict) -> None:
    print(f"Item registry disagreements, {rep['since']} to {rep['until']}:")
    if not rep["counts"]:
        print("  none logged")
        return
    for code, n in rep["counts"].items():
        k = rep["keys"].get(code, 0)
        print(f"  {code:<16} {n:>6}  ({k} item{'' if k == 1 else 's'})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="item_registry.py", description="The item registry's shadow log.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("report", help="the counts of the disagreements by code")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "report":
        rep = report(args.days, today=_led.local_today())
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            _print_report(rep)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
