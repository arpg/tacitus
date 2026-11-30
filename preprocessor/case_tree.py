#!/usr/bin/env python3
"""The rows that mirror a work case: its item and its parts (issue #381,
the parts design's phase A: the backfill, A3, and dual-write, A4).

The case store (cases.py) stays the writer and the source of truth in
phase A. A case's ledger rows mirror it:

  the item   the case's request row (`case_ledger_id`), promoted to type
             `item`: its metadata gains `work` {kind, case_id, made:
             "request_row", type: the type it had}; nothing else on it
             changes. A case with no request row gets a row code makes:
             its id is the case id, type `item`, open or closed as the
             case is, no thread, closes_on manual, the case's own link
             with role "case" (so every reader that leaves a case's rows
             out leaves it out too) and `work` {kind, case_id, made:
             "case_id"}. `cases.case_ledger_id` stays as it is.
  a part     each case part's own row: parent_id the item, and `part`
             {id, kind, step, method} (the case part's id, its state and
             how it is delivered). Names, links and drafts stay in the
             store, under its keep level.

sync(conn, case_id) makes the rows agree with the store for one case:
idempotent, through ledger.lodge, ledger.patch and ledger.unmake_item
only, so every change is an event (an attach records its old and new
item). It never moves updated_at. item_tree.py backfill runs it once per
case and turns the switch on; from then on cases.py runs it at the end of
each write that changes a case's shape (a case opened again, a row taken
in, a part made or moved, a part's state, a decision, a merge), while the
switch is on. A failure there is printed and never fails the case's own
write: verify finds the drift and the next sync mends it.

The case store closes a case's request row when the case closes, as it
always has; sync closes a made item the same way (the kind's case-done or
declined signal) and renews it when the store reopens the case. Roll-up
(ledger.roll_up) leaves a case's item alone. A merged case has no item:
its parts belong to the case it joined. An item that no longer stands for
its case (another row became the request row, the case was merged) is
retired once its parts moved: a promoted row gets its own type back, a
made row is removed.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone

try:
    import ledger as _led
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import ledger as _led

SWITCH = "cases_dual"
SWITCH_SCHEMA = ("CREATE TABLE IF NOT EXISTS item_switches (key TEXT PRIMARY KEY, "
                 "value TEXT NOT NULL, at TEXT NOT NULL)")
CODE_ACTOR = "code:cases"
BACKFILL_ACTOR = "code:backfill"
VERB = "case-tree"
MADE_REQUEST, MADE_CASE = "request_row", "case_id"
LETTER_KEY, WORK_KEY = "letter", "work_case"
OPEN_LEVELS = ("full", "summary")
# The lodge steps a made item leaves out, each with why.
MAKE_SKIPS = {
    "end_on_add": "an item's type and closes_on are code's, never read off its words",
    "conversation": "a made item has no mail of its own",
    "owner_decisions": "a made item has no thread to carry his word from",
    "placement": "a made item mirrors its case; the case's rows keep their own places",
    "row_written": "nothing on Home shows a made item",
}
SKIPS = {"demote": "the mirror of a case's state says nothing of a closing signal"}


def _cases():
    try:
        import cases as mod
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import cases as mod
    return mod


def _closure():
    try:
        import closure as mod
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import closure as mod
    return mod


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── the switch ───────────────────────────────────────────────────────

def tree_on(conn) -> bool:
    """Whether dual-write is on: the backfill turned it on and no
    unbackfill turned it off."""
    try:
        r = conn.execute("SELECT value FROM item_switches WHERE key = ?", (SWITCH,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(r) and r[0] == "on"


def set_tree(conn, on: bool) -> None:
    """Turn dual-write on or off, in the caller's transaction."""
    conn.execute(SWITCH_SCHEMA)
    if on:
        conn.execute("INSERT OR REPLACE INTO item_switches (key, value, at) VALUES (?, 'on', ?)",
                     (SWITCH, _now()))
    else:
        conn.execute("DELETE FROM item_switches WHERE key = ?", (SWITCH,))


# ── what a case's rows should be ─────────────────────────────────────

@dataclass
class Want:
    """One case's rows as the store implies them: `item` its item's id
    ("" for a merged case), `made` how (MADE_REQUEST, MADE_CASE), `parts`
    {row id: part metadata}, `work` the item's work metadata."""
    case_id: str
    kind: str
    status: str
    item: str = ""
    made: str = ""
    parts: dict = field(default_factory=dict)
    work: dict = field(default_factory=dict)
    case: dict = field(default_factory=dict)


def _row(conn, rid: str):
    return _led._sql_row(conn, rid) if rid else None


def _parent(row) -> str:
    return str(dict(row).get("parent_id") or "") if row is not None else ""


def _meta(row) -> dict:
    return _led._meta_of(row) if row is not None else {}


def _core(row) -> bool:
    return row is not None and _led.is_core_row(row)


def _kind_name(name: str) -> str:
    try:
        k = _cases().kind(name)
    except Exception:
        k = None
    return k.name if k is not None else str(name or "")


def want(conn, case_id: str) -> Want | None:
    """The rows case `case_id` implies (read-only); None for no case."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    c = cur.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
    if c is None:
        return None
    w = Want(case_id=case_id, kind=_kind_name(c["kind"]), status=str(c["status"] or ""), case=dict(c))
    if w.status == "merged":
        return w
    req = str(c["case_ledger_id"] or "")
    rr = _row(conn, req)
    if req and _core(rr) and not _parent(rr):
        w.item, w.made = req, MADE_REQUEST
        was = _led.work_of(rr).get("type") if _led.is_item(rr) else rr["type"]
        w.work = {"kind": w.kind, "case_id": case_id, "made": MADE_REQUEST,
                  "type": _led.canonical_type(was) or "task"}
    else:
        w.item, w.made = case_id, MADE_CASE
        w.work = {"kind": w.kind, "case_id": case_id, "made": MADE_CASE}
    for d in cur.execute("SELECT id, ledger_id, state, method FROM case_parts WHERE case_id = ? "
                         "ORDER BY created_at, id", (case_id,)).fetchall():
        lid = str(d["ledger_id"] or "")
        if not lid or lid == w.item or lid in w.parts or not _core(_row(conn, lid)):
            continue
        w.parts[lid] = {"id": d["id"], "kind": w.kind, "step": d["state"], "method": d["method"]}
    return w


def _link(w: Want) -> tuple[str, dict]:
    if w.kind == "letter":
        return LETTER_KEY, {"case": w.case_id, "destination": "", "role": "case"}
    return WORK_KEY, {"kind": w.kind, "case": w.case_id, "part": "", "role": "case"}


def _closed(w: Want) -> bool:
    return w.status not in ("open", "")


def _close_signal(w: Want) -> str:
    try:
        k = _cases().kind(w.kind)
        names = k.signal_names if k is not None else ()
    except Exception:
        names = ()
    names = names or (f"{w.kind}_delivered", f"{w.kind}_declined", f"{w.kind}_done")
    return names[1] if w.status == "declined" else names[2]


def _made_fields(w: Want) -> dict:
    """A made item's row, as lodge takes it (_new_row's words for a case's
    row: a kept case's names no one)."""
    c, k = w.case, None
    try:
        k = _cases().kind(w.kind)
    except Exception:
        pass
    level = str(c.get("keep_level") or "full")
    key, link = _link(w)
    meta = {"closes_on": "manual", "work": dict(w.work), key: link}
    if level in OPEN_LEVELS:
        who = c.get("counterpart_name") or c.get("title") or (
            "someone" if k is not None and k.counterpart == "person" else "a request")
        desc = k.head(who) if k is not None else f"{w.kind} for {who}"
    else:
        desc = (k.kept_row_words if k is not None else "") or \
            f"{k.noun if k is not None else w.kind} request (kept on your own model)"
        meta["keep_level"] = level
    if _closed(w):
        meta["closed_by"] = {"signal": _close_signal(w), "actor": BACKFILL_ACTOR, "tier": "decisive",
                             "at": c.get("closed_at") or ""}
    return {"id": w.item, "type": _led.ITEM, "status": "completed" if _closed(w) else "open",
            "description": desc[:200], "date_identified": c.get("opened") or None,
            "last_action": "", "notes": "", "metadata": meta}


def items_of(conn, case_id: str) -> list:
    """The items that say they stand for this case (`work.case_id`)."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    return cur.execute(
        "SELECT * FROM ledger WHERE type = ? AND (CASE WHEN json_valid(metadata) THEN "
        "json_extract(metadata, '$.work.case_id') END) = ? ORDER BY id", (_led.ITEM, case_id)).fetchall()


def _under(conn, item_id: str) -> list:
    return _led._part_rows(conn, item_id) if item_id else []


def steps(conn, w: Want) -> list[dict]:
    """The writes sync would make for `w`, in order, read-only: {"op",
    "row", ...}. op: make, promote, rework (the item's work metadata),
    take_out, attach, step (a part's metadata), retire, close, renew,
    problem (a row that cannot take its place, with why)."""
    out: list[dict] = []
    item = _row(conn, w.item) if w.item else None
    if w.item:
        if item is None:
            out.append({"op": "make", "row": w.item})
        elif w.made == MADE_REQUEST and not _led.is_item(item):
            out.append({"op": "promote", "row": w.item})
        elif not _led.is_item(item):
            out.append({"op": "problem", "row": w.item, "why": "the case's id names a row that is no item"})
            return out
        elif _led.work_of(item) != w.work or (w.made == MADE_CASE and _meta(item).get(_link(w)[0]) !=
                                               _link(w)[1]):
            out.append({"op": "rework", "row": w.item})
    others = [r for r in items_of(conn, w.case_id) if r["id"] != w.item]
    for lid in [r["id"] for r in _under(conn, w.item)] if item is not None else []:
        if lid not in w.parts:
            out.append({"op": "take_out", "row": lid, "item": w.item})
    mine = {r["id"] for r in others} | {w.item}
    for lid, pm in w.parts.items():
        r = _row(conn, lid)
        if _parent(r) == w.item:
            if _meta(r).get("part") != pm:
                out.append({"op": "step", "row": lid})
            continue
        if _led.is_item(r):
            out.append({"op": "problem", "row": lid, "why": "a part's row is an item"})
        elif _parent(r) and _parent(r) not in mine:
            out.append({"op": "problem", "row": lid, "why": "a part's row is under another item"})
        elif "part" in _meta(r) and not _parent(r):
            out.append({"op": "problem", "row": lid, "why": "a part's row has a `part` key of its own"})
        else:
            out.append({"op": "attach", "row": lid, "item": w.item, "from": _parent(r)})
    for r in others:
        for p in _under(conn, r["id"]):
            if p["id"] not in w.parts:
                out.append({"op": "take_out", "row": p["id"], "item": r["id"]})
        out.append({"op": "retire", "row": r["id"]})
    if w.item and w.made == MADE_CASE and item is not None and _led.is_item(item):
        is_open = item["status"] in _led.OPEN_STATUSES
        if _closed(w) and is_open:
            out.append({"op": "close", "row": w.item, "signal": _close_signal(w)})
        elif not _closed(w) and not is_open:
            out.append({"op": "renew", "row": w.item})
    return out


# ── the writes ───────────────────────────────────────────────────────

def prior_type(conn, row) -> str:
    """The type a promoted item had: its work metadata, else its promotion
    event (`changed.type` [old, item]), else task."""
    was = _led.work_of(row).get("type")
    if was and was != _led.ITEM:
        return str(was)
    try:
        for (ev,) in conn.execute("SELECT evidence FROM ledger_events WHERE entry_id = ? AND kind = "
                                  "'update' ORDER BY seq", (row["id"],)).fetchall():
            ch = (json.loads(ev or "{}") or {}).get("changed") or {}
            t = ch.get("type")
            if isinstance(t, list) and len(t) == 2 and t[1] == _led.ITEM and t[0]:
                return str(t[0])
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        pass
    return "task"


def retire(conn, row, *, actor: str, verb: str = VERB) -> str:
    """An item that no longer stands for its case, holding no part: a
    promoted row gets its own type back and loses `work`; a made row is
    removed (ledger.unmake_item). Returns "demoted" or "unmade"."""
    if _led.made_item(row):
        _led.unmake_item(row["id"], by=actor, verb=verb, conn=conn)
        return "unmade"
    _led.patch(row["id"], {"type": prior_type(conn, row)}, {"work": _led.DROP}, actor=actor,
               verb=verb, what="retired", touch=False, item_type=True, conn=conn)
    return "demoted"


def apply(conn, w: Want, ops: list[dict], *, actor: str, verb: str = VERB) -> dict:
    """Make the writes `ops` (steps(conn, w)) in conn's transaction.
    Returns the counts by op."""
    done: dict = {}

    def did(op: str) -> None:
        done[op] = done.get(op, 0) + 1
    order = ("make", "promote", "rework", "take_out", "attach", "step", "retire", "close", "renew")
    for name in order:
        for o in [o for o in ops if o["op"] == name]:
            rid = o["row"]
            if name == "make":
                out = _led.lodge(_made_fields(w), by=actor, verb=verb, conn=conn, item_type=True,
                                 skip=MAKE_SKIPS)
                if out.get("added") and _closed(w):
                    _led.patch(rid, {"closed_at": w.case.get("closed_at") or _now()}, actor=actor,
                               verb=verb, touch=False, conn=conn)
            elif name == "promote":
                _led.patch(rid, {"type": _led.ITEM}, {"work": dict(w.work)}, actor=actor, verb=verb,
                           what="promoted", touch=False, item_type=True, conn=conn)
            elif name == "rework":
                key, link = _link(w)
                meta = {"work": dict(w.work)}
                if w.made == MADE_CASE:
                    meta[key] = link
                _led.patch(rid, meta=meta, actor=actor, verb=verb, what="item", touch=False, conn=conn)
            elif name == "take_out":
                _led.patch(rid, meta={"part": _led.DROP}, actor=actor, verb=verb, what="taken_out",
                           touch=False, parent_id=_led.DROP, conn=conn)
            elif name == "attach":
                _led.patch(rid, meta={"part": dict(w.parts[rid])}, actor=actor, verb=verb,
                           what="attached", touch=False, parent_id=o["item"], conn=conn)
            elif name == "step":
                _led.patch(rid, meta={"part": dict(w.parts[rid])}, actor=actor, verb=verb, what="step",
                           touch=False, conn=conn)
            elif name == "retire":
                r = _row(conn, rid)
                if r is not None:
                    retire(conn, r, actor=actor, verb=verb)
            elif name == "close":
                _closure().settle(conn, rid, signal=o["signal"], actor=actor,
                                  note=f"its case is {w.status}", evidence={"case": w.case_id},
                                  sweep=False)
            elif name == "renew":
                _led.patch(rid, {"status": "open"}, actor=actor, verb=verb, renew=_now(),
                           reopen_actor=actor, skip=SKIPS, conn=conn)
            did(name)
    return done


def sync(conn, case_id: str, *, actor: str = CODE_ACTOR, verb: str = VERB, force: bool = False) -> dict:
    """Make case `case_id`'s rows agree with the store (want, steps,
    apply), in conn's transaction (one of its own when none is open), under
    a savepoint: a failure is rolled back, printed and returned as
    {"error"}, never raised, so a case's own write never fails for it. Off
    unless the switch is on or `force` (the backfill). Returns {"case",
    "done": {op: n}, "problems": [...]}."""
    if not case_id or (not force and not tree_on(conn)):
        return {"case": case_id, "done": {}, "off": True}
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("SAVEPOINT case_tree")
    factory = conn.row_factory
    try:
        w = want(conn, case_id)
        if w is None:
            out = {"case": case_id, "done": {}}
        else:
            ops = steps(conn, w)
            out = {"case": case_id, "done": apply(conn, w, ops, actor=actor, verb=verb),
                   "problems": [o for o in ops if o["op"] == "problem"]}
        conn.execute("RELEASE case_tree")
    except Exception as e:
        conn.execute("ROLLBACK TO case_tree")
        conn.execute("RELEASE case_tree")
        print(f"case_tree: case {case_id} was not mirrored: {type(e).__name__}: {str(e)[:200]}",
              file=sys.stderr)
        out = {"case": case_id, "done": {}, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    finally:
        conn.row_factory = factory
    if own:
        conn.commit()
    return out


def mirror(conn, *case_ids: str) -> None:
    """cases.py's one call at the end of a write that changes a case's
    shape: sync each case while the switch is on."""
    if not tree_on(conn):
        return
    for cid in dict.fromkeys(c for c in case_ids if c):
        sync(conn, cid)
