#!/usr/bin/env python3
"""May belong with: a new mail row that looks like a new chain of an open
row's matter is shown beside that row, and the owner says with one tap
whether it is the same matter.

Why an offer and not a merge. A row is one mail chain, and one person
often writes about one matter on two chains (issues #685, #693). No rule
measured on the owner's mail was right nine times in ten, the bar a quiet
action needs: the nightly reconcile's own "duplicate" reading was right on
12 of its 19 decisions; the structural rules (the same sender within a few
days, an open row of the same project with the same person) on 0.14 to
0.59 of theirs; and in the week after the project link at intake, the four
pairs of rows known to be about one matter all shared the sender and none
shared a project. A wrong merge hides an obligation; a wrong offer costs a
glance. So code offers, the owner decides, and each answer is a labelled
pair for the next measurement.

The rule (offer_for), on a core mail row X (a detector or intake row,
ledger.row_origin) that is open, has a mail thread, was made in the last
WINDOW, carries no offer, and was never merged or unmerged:

  a candidate Y is a core row that is open, on another thread (or none),
  made before X and at most DAYS before it, and merged into nothing;
  Y matches by `sender` (the same sender, not the owner) or by `project`
  (X and Y share a project, the intake rule's guess counting, and a
  person: X's sender wrote in Y's thread, or Y's sender in X's);
  the offer names one Y: one that matches both ways first, then by
  sender, then by project; the newest of those.

X keeps the offer on its metadata, `belongs` {"with", "why", "at"}, written
by ledger.patch (actor ACTOR, verb `belongs`: one update event, which is no
work on the row). An offer holds while X and Y are open, unmerged and the
owner has not answered (live()).

The answers (answer(); `project_store.py same-matter`, from Home or from
the assistant on his word):

  same   X joins Y as one item (project_store.merge_items, `by` the owner
         or the assistant): the readers of open work show Y for both, and
         X is off Home's list. Undone by `project_store.py unmerge`.
  apart  the offer records the answer, and X gets no offer again.

Each answer is kept on the offer (`answer`, `answered_at`, `by`) with its
event, so `report` counts offers made, answered each way and left. The
owner's own answer also goes into his record (decision_record.py), which
the assistant account cannot write: a merge of a pair he said is not the
same matter is taken apart on the next run (keep_apart).

Where it shows: Home's opened item (home_items: one line, and the choices
Same matter and Not the same, each with its Undo window). Nothing closes,
merges, ranks or drafts on an offer alone.

Privacy: code only, no model call; an offer carries a row id and a word.

Switch: `"merge_offer": "off"` in the owner-private remote-llm.json turns
it off; it is on otherwise. It runs in an owner process, after the project
link at intake (project_intake.after_run).

    same_matter.py run [--dry-run]
    same_matter.py answer --id <row> same|apart [--actor <actor>] [--surface <where>]
    same_matter.py report [--days 7]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ACTOR = "code:same_matter"   # code:, so an offer is no work on the row (item_change.is_work)
KEY = "belongs"
VERB = "belongs"
WINDOW = timedelta(days=4)
DAYS = 7
SWITCH = "merge_offer"
SAME, APART = "same", "apart"
ANSWERS = (SAME, APART)
# The match words, best first.
BOTH, SENDER, PROJECT = "both", "sender", "project"
RANK = {BOTH: 0, SENDER: 1, PROJECT: 2}
CLOSED = ("completed", "closed")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _at(value) -> datetime | None:
    s = str(value or "").strip().replace(" ", "T")
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _ledger():
    import ledger
    return ledger


def _record():
    """decision_record.py: the owner's own record of his answers."""
    import decision_record
    return decision_record


def _addr(value) -> str:
    return str(value or "").strip().lower()


def is_open(row: dict | None) -> bool:
    return bool(row) and str(row.get("status") or "open") not in CLOSED


def mail_row(row: dict) -> bool:
    """A core row intake made from mail: a detector or intake row."""
    led = _ledger()
    return led.is_core_row(row) and led.row_origin(row.get("id") or "") in (
        led.ORIGIN_DETECTOR, led.ORIGIN_MAIL_WORK)


def offer_for(row: dict, others, *, links: dict, own=(), merged=frozenset(),
              days: int = DAYS) -> dict | None:
    """The one offer for `row` (X) among `others` (rows as
    ledger._row_to_dict gives them), or None: {"with", "why"}. `links` maps
    a row id to its project ids (firm or guessed), `own` holds the owner's
    addresses and `merged` the rows merged into another (or unmerged once:
    those never take an offer)."""
    led = _ledger()
    me = str(row.get("id") or "")
    conv = str(row.get("conversation_id") or "")
    born = _at(row.get("created_at"))
    if not me or not conv or born is None or me in merged or not is_open(row) or not mail_row(row):
        return None
    own = {_addr(a) for a in own or ()}
    sender = _addr(row.get("from_email"))
    sender = "" if sender in own or "@" not in sender else sender
    mine = set(links.get(me) or ())
    people = led.reply_people(row) - own
    best = None
    for other in others or ():
        oid = str(other.get("id") or "")
        if not oid or oid == me or oid in merged or not is_open(other) or not led.is_core_row(other):
            continue
        if conv and str(other.get("conversation_id") or "") == conv:
            continue
        made = _at(other.get("created_at"))
        if made is None or made >= born or born - made > timedelta(days=days):
            continue
        by_sender = bool(sender) and _addr(other.get("from_email")) == sender
        theirs = _addr(other.get("from_email"))
        shared_person = bool(sender and sender in led.reply_people(other)) or \
            bool(theirs and theirs not in own and theirs in people)
        by_project = bool(mine & set(links.get(oid) or ())) and shared_person
        if not (by_sender or by_project):
            continue
        why = BOTH if by_sender and by_project else SENDER if by_sender else PROJECT
        key = (RANK[why], -made.timestamp(), oid)
        if best is None or key < best[0]:
            best = (key, {"with": oid, "why": why})
    return best[1] if best else None


def record(row: dict | None) -> dict | None:
    """The row's offer as kept on it, answered or not; None when none."""
    rec = (row or {}).get(KEY)
    return rec if isinstance(rec, dict) and rec.get("with") else None


def live(row: dict | None, rows_by_id: dict, merged=frozenset()) -> dict | None:
    """The row's offer while it still asks the owner: X and Y open, neither
    merged (in `merged`, or marked `merged_into` as Home marks its rows),
    no answer yet. `rows_by_id` holds the open rows (or any rows, by id)."""
    rec = record(row)
    if not rec or rec.get("answer") or not is_open(row) or (row or {}).get("merged_into"):
        return None
    other = rows_by_id.get(str(rec["with"]))
    if not is_open(other) or other.get("merged_into") or str((row or {}).get("id") or "") in merged \
            or str(rec["with"]) in merged:
        return None
    return rec


# ── the pass ──────────────────────────────────────────────────────────

def _merged(conn) -> set:
    """Rows merged into another, and rows once unmerged (a veto)."""
    out = set()
    for sql in ("SELECT merged_id FROM item_merges", "SELECT merged_id FROM merge_vetoes"):
        try:
            out |= {str(r[0]) for r in conn.execute(sql)}
        except sqlite3.Error:
            pass
    return out


def _links(conn) -> dict:
    out: dict = {}
    try:
        for pid, lid in conn.execute("SELECT project_id, ledger_id FROM project_ledger"):
            out.setdefault(str(lid), set()).add(str(pid))
    except sqlite3.Error:
        pass
    return out


def _rows(conn, since: str) -> list[dict]:
    led = _ledger()
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    try:
        return [led._row_to_dict(r) for r in conn.execute(
            f"SELECT * FROM ledger WHERE {led.CORE_ROW_SQL} AND NOT {led.MADE_ITEM_SQL} "
            "AND replace(created_at, ' ', 'T') >= ? ORDER BY created_at", (since,))]
    finally:
        conn.row_factory = factory


def _own() -> set:
    try:
        import institution
        return institution.owner_addresses()
    except Exception:
        return set()


def run(conn=None, *, now: datetime | None = None, window: timedelta = WINDOW, own=None,
        dry_run: bool = False) -> dict:
    """One pass: each open mail row made in the last `window` that has no
    offer gets one when the rule finds one. Returns {"rows", "offers":
    [{"id", "with", "why"}]}: ids and words, never text."""
    import project_store
    now = now or _now()
    mine = conn is None
    conn = conn if conn is not None else project_store._get_db()
    try:
        since = _iso(now - window - timedelta(days=DAYS))[:19]
        rows = _rows(conn, since)
        start = now - window
        news = [r for r in rows if (_at(r.get("created_at")) or now) >= start and is_open(r)
                and mail_row(r) and record(r) is None]
        out = {"rows": len(news), "offers": []}
        if not news:
            return out
        merged = _merged(conn)
        links = _links(conn)
        own = _own() if own is None else own
        opened = [r for r in rows if is_open(r)]
        for row in news:
            got = offer_for(row, opened, links=links, own=own, merged=merged)
            if not got:
                continue
            if not dry_run:
                rec = {**got, "at": _iso(now)}
                _ledger().patch(row["id"], meta={KEY: rec}, actor=ACTOR, verb=VERB, touch=False,
                                conn=conn)
                conn.commit()
            out["offers"].append({"id": row["id"], **got})
        return out
    finally:
        if mine:
            conn.close()


def active(cfg: dict | None = None) -> bool:
    """On in an owner process unless remote-llm.json says
    `"merge_offer": "off"`."""
    import remote_llm
    cfg = cfg if cfg is not None else remote_llm.config()
    return remote_llm._owner() and cfg.get(SWITCH, "on") != "off"


def keep_apart(conn=None) -> list[str]:
    """Undo each merge of a pair the owner's own record says is not the
    same matter (decision_record.kept_apart: his last answer on the pair).
    His answer on the row is a field the assistant account can write, and
    a merge takes a row off Home's list, so his record decides: the row
    stands alone again (project_store.unmerge_item, which also keeps a scan
    from making the merge again). The pair is matched in both orders: a
    merge of either row into the other. A merge of one of the two into a
    third row is not covered. An owner process only; returns the rows it
    took apart."""
    import project_store
    pairs = _record().kept_apart()
    if not pairs:
        return []
    mine = conn is None
    conn = conn if conn is not None else project_store._get_db()
    try:
        undone = []
        for merged, primary in conn.execute("SELECT merged_id, primary_id FROM item_merges").fetchall():
            if (str(merged), str(primary)) in pairs or (str(primary), str(merged)) in pairs:
                project_store.unmerge_item(conn, str(merged), actor=ACTOR)
                undone.append(str(merged))
        if undone:
            conn.commit()
        return undone
    finally:
        if mine:
            conn.close()


def after_run(**kw) -> dict | None:
    """The pass an owner process runs after the project link at intake:
    nothing when the switch is off or this is not an owner process; a pass
    that fails is noted and never fails its caller. It first takes apart
    any merge the owner's record refuses (keep_apart)."""
    try:
        undone = keep_apart(kw.get("conn"))
        if undone:
            print(f"same_matter: {len(undone)} merged rows stand alone again: the owner said "
                  "they are not the same matter", file=sys.stderr)
    except Exception as e:
        print(f"same_matter: the keep-apart check failed: {type(e).__name__}: {str(e)[:160]}",
              file=sys.stderr)
    try:
        if not active():
            return None
        rec = run(**kw)
    except Exception as e:
        print(f"same_matter: the pass failed: {type(e).__name__}: {str(e)[:160]}", file=sys.stderr)
        return None
    if rec.get("offers"):
        print(f"same_matter: {len(rec['offers'])} of {rec['rows']} new rows may belong with an open row",
              file=sys.stderr)
    return rec


# ── the answer ────────────────────────────────────────────────────────

def answer(conn, row_id: str, said: str, *, actor: str = "", surface: str = "",
           now: datetime | None = None) -> dict:
    """The owner's answer to the row's offer (or the assistant's on his
    word): SAME merges the row into the offer's row (project_store.
    merge_items), APART keeps them apart. Either is kept on the offer.
    Refused, with nothing written, when the row has no offer or its row
    is no longer open. The caller commits."""
    import project_store
    led = _ledger()
    if said not in ANSWERS:
        return {"ok": False, "error": f"the answer is {SAME} or {APART}"}
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    try:
        got = conn.execute("SELECT * FROM ledger WHERE id = ?", (row_id,)).fetchone()
        row = led._row_to_dict(got) if got else None
        rec = record(row)
        if not rec:
            return {"ok": False, "error": f"{row_id} has no offer"}
        if said == SAME:
            by = "owner" if str(actor or "").startswith("owner") else ""
            done = project_store.merge_items(conn, row_id, str(rec["with"]), by=by, actor=actor)
            if not done.get("ok"):
                return done
            by = done["by"]
        else:
            by = project_store.link_source("owner" if str(actor or "").startswith("owner") else "")
        stamp = _iso(now or _now())
        led.patch(row_id, meta={KEY: {**rec, "answer": said, "answered_at": stamp, "by": by}},
                  actor=actor or "cli", surface=surface, verb=VERB, touch=False, conn=conn)
        if by == "owner":
            # His answer in his own record too (an owner process only): the
            # offer on the row is a field the assistant account can write.
            _record().note(said, row_id, **{"with": str(rec["with"])}, actor=actor)
    finally:
        conn.row_factory = factory
    return {"ok": True, "id": row_id, "with": rec["with"], "answer": said, "by": by}


# ── the count ─────────────────────────────────────────────────────────

def report(conn, *, days: int = 7, now: datetime | None = None) -> dict:
    """Offers made in the last `days` and what became of each: answered
    same or apart (and by whom), merged later another way, left while
    open, or ended with a row closed. Counts and ids only."""
    now = now or _now()
    since = _iso(now - timedelta(days=days))
    out = {"days": days, "offers": 0, "same": 0, "apart": 0, "open": 0, "ended": 0,
           "why": {}, "by": {}}
    merged = _merged(conn)
    led = _ledger()
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    try:
        rows = {r["id"]: led._row_to_dict(r) for r in conn.execute(
            "SELECT * FROM ledger WHERE metadata LIKE ?", (f'%"{KEY}"%',))}
        ids = [r["id"] for r in rows.values() if (record(r) or {}).get("at", "") >= since]
        extra = {}
        withs = sorted({str(record(rows[i])["with"]) for i in ids} - set(rows))
        for k in range(0, len(withs), 500):
            chunk = withs[k:k + 500]
            extra.update({r["id"]: led._row_to_dict(r) for r in conn.execute(
                f"SELECT * FROM ledger WHERE id IN ({','.join('?' * len(chunk))})", chunk)})
    finally:
        conn.row_factory = factory
    every = {**extra, **rows}
    for i in ids:
        rec = record(rows[i])
        out["offers"] += 1
        out["why"][rec.get("why", "")] = out["why"].get(rec.get("why", ""), 0) + 1
        if rec.get("answer") in ANSWERS:
            out[rec["answer"]] += 1
            key = f"{rec['answer']}:{rec.get('by') or 'owner'}"
            out["by"][key] = out["by"].get(key, 0) + 1
        elif live(rows[i], every, merged):
            out["open"] += 1
        else:
            out["ended"] += 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="offer the new rows of the last days", allow_abbrev=False)
    r.add_argument("--dry-run", action="store_true", help="decide, write nothing")
    a_ = sub.add_parser("answer", help="the owner's answer to a row's offer", allow_abbrev=False)
    a_.add_argument("--id", required=True)
    a_.add_argument("said", choices=ANSWERS)
    a_.add_argument("--actor", default="")
    a_.add_argument("--surface", default="")
    rp = sub.add_parser("report", help="the offers of the last days and their answers",
                        allow_abbrev=False)
    rp.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)
    import project_store
    if a.cmd == "run":
        if not active():
            print("same_matter: off (merge_offer, or not an owner process)", file=sys.stderr)
            return 3
        print(json.dumps(run(dry_run=a.dry_run)))
        return 0
    conn = project_store._get_db()
    try:
        if a.cmd == "answer":
            out = answer(conn, a.id, a.said, actor=a.actor or "cli", surface=a.surface)
            if out.get("ok"):
                conn.commit()
            print(json.dumps(out))
            return 0 if out.get("ok") else 1
        print(json.dumps(report(conn, days=a.days)))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
