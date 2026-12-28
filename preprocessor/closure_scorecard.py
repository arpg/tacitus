#!/usr/bin/env python3
"""How well closing works, week by week, counted in code with no model call.

The owner wants nearly every finished item to close without his word, and
no item closed that is not done. This module counts both from what the
system records already, read-only:

  the ledger's history  `ledger_events` (closure.py writes one event per
                        close, reopen, renew, proposal, confirm and reject),
                        joined to the rows: core rows only (no plugin's row,
                        no item code made as a new row)
  the missed-closure    `~/.ea/logs/missed-closures.log`, one line per close
  log                   the owner had to state (log_missed_closure.py)

Weeks are ISO weeks (Monday to Sunday) on the owner's clock (user_tz); the
events are stored in UTC.

How each close is counted (its path), in this order:

  duplicate   a repeat folded into another row, a detector sibling the same
              evidence closed, an item that followed its parts
              (closure.STRUCTURAL_SIGNALS). Bookkeeping, not an item: left
              out of every number below but its own column.
  owner       the owner told Tacitus: his words in chat (user_stated), a
              Done or Handled or No reply needed tap, a decline, or any
              close the missed-closure log names for that row within a day
              of it (a letter he said was submitted, a model lane's claim
              of his words that he then confirmed).
  confirmed   a "Looks done?" proposal he answered yes (user_confirmed).
  rule        a standing rule of his closed it (user_rule, the admissions
              filter).
  quiet       a signal the hill climb lets close at once without a card
              (tier quiet).
  promoted    a signal the hill climb promoted to close at once (tier
              promoted).
  evidence    every other close: decisive evidence (his archive or reply, a
              send he approved, a draft card's "sent it myself", a date
              that passed, a submission acknowledged).

A close stands unless a reopen undoes it. A renew (a new message on a
closed row's thread, closure.note_renew) leaves the close standing: the
old ask was answered and a new one came. A close followed by another close
with no reopen recorded between them stands.

The two headline numbers, per week:

  recall      Of the items finished that week, the share closed without
              the owner having to say so. An item is finished in the week
              its close stood; a row closed, reopened and closed again
              counts once, by the close that stood. Caught: the paths
              evidence, promoted, quiet, rule and confirmed. Missed: owner.
              `alone` is the same share without confirmed: closed with no
              tap of his at all.
  precision   Of the closes and proposals the system made that week, the
              share that stood. A close made at once (evidence, promoted,
              quiet, rule) stands unless it was reopened. A proposal (one
              per row until it is answered) stands when he confirmed it or
              the row closed another way while it waited; it does not when
              he answered "Still open". A proposal still waiting is left
              out.

Blind spots:

  - Recall sees only items that closed. A finished item still open, and a
    row with no way to close but his word that he never closes, count in
    no week: the open rows are the backlog this number cannot see
    (`open_now` counts them by how they close).
  - Owner-stated closes are read from the close signals and the log. A
    statement the code did not tag either way counts as caught.
  - A confirmed proposal counts as caught, though he tapped once.
  - A close stands until a reopen, so the latest weeks have had less time
    to be reopened: their precision can still fall.
  - A renew counts as the close standing; a renew that hid a wrong close is
    not counted against precision.
  - A proposal that waited while the row closed another way counts as
    right, though he never answered it.
  - The history starts when `ledger_events` was created; a week before it
    has no events.

Under the table, `open_now` counts the open rows by how they close
(ledger.how_it_closes): the word their writer declared, or the one their
kind gives. A `manual` row closes only on the owner's word or a draft,
event or send that names it.

One more line counts the drafts nobody asked for (draft_outcomes.py: a
scheduled lane's or the proactive scheduler's) by the week they were
made: how many, and how many of them the owner dropped. It is the measure
of draft_gate's rule 7, and Home's first visit of a week shows last week's
under the closing line.

And one counts the archive check's comparison (ledger_sync's record, its
`reads` setting): on how many runs its lighter way, one listing of the
inbox, was tried beside every row's own read, how many times the two
disagreed, and the requests each way used. Home shows last week's under
the drafts line while the check runs a comparing way (shadow, or the
listing's daily full pass); with the per-row way there is no line.

Usage:
    python3 preprocessor/closure_scorecard.py weeks [--weeks 6] [--json]
    python3 preprocessor/closure_scorecard.py line [--json]
    (--db PATH and --log PATH read a copy instead of the live files)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    import owner_trust as _owner_trust
    import brand as _brand
    import closure as _closure
    import ledger as _ledger
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import brand as _brand
    from preprocessor import closure as _closure
    from preprocessor import ledger as _ledger

PATHS = ("evidence", "promoted", "quiet", "rule", "confirmed", "owner")
# Closed with no tap of the owner's.
ALONE = ("evidence", "promoted", "quiet", "rule")
# Closed without the owner having to say so.
CAUGHT = ALONE + ("confirmed",)
DUPLICATE = "duplicate"
# The owner's own act on the item: his words, his tap, his decline.
OWNER_SIGNALS = frozenset({"user_stated", "user_dashboard", "user_handled", "user_feedback",
                           "user_declined"})
RULE_SIGNALS = frozenset({"user_rule"}) | _closure.RULE_SIGNALS
# A missed-closure line this close to a close of its row names that close.
OWNER_WINDOW = timedelta(days=1)
ANSWERS = ("confirmed", "still_open", "closed_otherwise", "pending")
DEFAULT_WEEKS = 6
EVENT_KINDS = ("close", "reopen", "renew", "propose", "confirm", "reject")


def _ea_dir() -> Path:
    return _owner_trust.ea_dir()


def missed_log_path() -> Path:
    return _ea_dir() / "logs" / "missed-closures.log"


def _parse(ts) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def week_of(day: date) -> str:
    """The ISO week of a date, as "2026-W48"."""
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


def week_start(label: str) -> date:
    """The Monday of an ISO week label."""
    y, w = label.split("-W")
    return date.fromisocalendar(int(y), int(w), 1)


def last_weeks(today: date, n: int) -> list[str]:
    """The labels of the `n` ISO weeks that end with today's, oldest first."""
    monday = today - timedelta(days=today.weekday())
    return [week_of(monday - timedelta(days=7 * k)) for k in range(n - 1, -1, -1)]


# ── reading ──────────────────────────────────────────────────────────

def read_missed(path: Path | None = None) -> list[tuple[str, str]]:
    """(ts, ledger id) of each line of the missed-closure log; a line that
    is not JSON or lacks either is skipped. The log is in the resident's
    space, read with its access (resident_io)."""
    p = Path(path) if path else missed_log_path()
    try:
        import resident_io as _rio
    except ModuleNotFoundError:
        from preprocessor import resident_io as _rio
    text = _rio.read_text(p) or ""
    out = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("ts") and rec.get("ledger_id"):
            out.append((str(rec["ts"]), str(rec["ledger_id"])))
    return out


def read_events(conn: sqlite3.Connection) -> tuple[list[dict], set[str]]:
    """(the transitions in order, the ids of the rows left out: a plugin's
    rows and the items code made as new rows)."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    left_out = {r["id"] for r in cur.execute(
        f"SELECT id FROM ledger WHERE NOT {_ledger.CORE_ROW_SQL} OR {_ledger.MADE_ITEM_SQL}")}
    try:
        evs = [dict(r) for r in cur.execute(
            "SELECT seq, ts, entry_id, kind, tier, signal, actor FROM ledger_events "
            f"WHERE kind IN ({', '.join('?' * len(EVENT_KINDS))}) ORDER BY seq", EVENT_KINDS)]
    except sqlite3.OperationalError:   # a ledger with no history yet
        evs = []
    return [e for e in evs if e["entry_id"] not in left_out], left_out


def _open_ledger() -> sqlite3.Connection:
    return _ledger.guarded_connect(_ledger.DB_PATH, read_only=True)


# ── counting ─────────────────────────────────────────────────────────

def close_path(signal: str, tier: str, owner_logged: bool) -> str:
    """The path of one close (the module's docstring has the order)."""
    sig = str(signal or "")
    if sig in _closure.STRUCTURAL_SIGNALS:
        return DUPLICATE
    if owner_logged or sig in OWNER_SIGNALS or sig.endswith("_declined"):
        return "owner"
    if sig == "user_confirmed":
        return "confirmed"
    if sig in RULE_SIGNALS:
        return "rule"
    if tier == _closure.QUIET:
        return "quiet"
    if tier == _closure.PROMOTED:
        return "promoted"
    return "evidence"


def _owner_logged(events: list[dict], missed: list[tuple[str, str]]) -> set[int]:
    """The seq of each close a missed-closure line names: for each line, the
    close of its row nearest in time, within OWNER_WINDOW."""
    closes: dict[str, list[tuple[datetime, int]]] = {}
    for e in events:
        at = _parse(e["ts"])
        if e["kind"] == "close" and at is not None:
            closes.setdefault(e["entry_id"], []).append((at, e["seq"]))
    out = set()
    for ts, lid in missed:
        at = _parse(ts)
        if at is None:
            continue
        near = [(abs(at - c_at), seq) for c_at, seq in closes.get(lid, ())
                if abs(at - c_at) <= OWNER_WINDOW]
        if near:
            out.add(min(near)[1])
    return out


def _blank(label: str) -> dict:
    return {"week": label, "start": week_start(label).isoformat(),
            "finished": 0, "paths": {p: 0 for p in PATHS}, "duplicates": 0,
            "undone": {p: 0 for p in PATHS}, "came_back": 0,
            "closes_at_once": 0, "closes_stood": 0,
            "proposals": {"asked": 0, **{a: 0 for a in ANSWERS}},
            "reopens": 0, "renews": 0, "told": 0,
            "recall": None, "alone": None, "precision": None}


def _share(num: int, den: int) -> float | None:
    return round(num / den, 3) if den else None


def scorecard(conn: sqlite3.Connection, missed: list[tuple[str, str]], *, zone: ZoneInfo,
              today: date, weeks: int = DEFAULT_WEEKS) -> list[dict]:
    """One dict per ISO week, the last `weeks` ending with today's, oldest
    first. Reads `conn` (the ledger and its events) and `missed` (the
    missed-closure log's (ts, ledger id) pairs); writes nothing."""
    events, left_out = read_events(conn)
    owner_logged = _owner_logged(events, missed)
    out: dict[str, dict] = {}

    def wk(ts) -> dict | None:
        at = _parse(ts)
        if at is None:
            return None
        label = week_of(at.astimezone(zone).date())
        return out.setdefault(label, _blank(label))

    finished: dict[str, dict[str, str]] = {}   # week -> {row: path of the close that stood}
    came_back: dict[str, set[str]] = {}

    def settle_close(eid: str, close: dict, stood: bool) -> None:
        w, path = close["w"], close["path"]
        if path in ALONE:
            w["closes_at_once"] += 1
            w["closes_stood"] += stood
        if stood:
            finished.setdefault(w["week"], {})[eid] = path
            return
        w["undone"][path] += 1
        if path in ALONE:
            came_back.setdefault(w["week"], set()).add(eid)

    by_row: dict[str, list[dict]] = {}
    for e in events:
        by_row.setdefault(e["entry_id"], []).append(e)
    for eid, evs in by_row.items():
        close = None     # the latest close no reopen or renew has decided yet
        asked = None     # the week of the proposal waiting for its answer
        for e in evs:
            w = wk(e["ts"])
            if w is None:
                continue
            k = e["kind"]
            if k == "propose":
                if asked is None:
                    asked = w
                    w["proposals"]["asked"] += 1
            elif k in ("confirm", "reject"):
                if asked is not None:
                    asked["proposals"]["confirmed" if k == "confirm" else "still_open"] += 1
                    asked = None
            elif k == "close":
                path = close_path(e["signal"], e["tier"] or "", e["seq"] in owner_logged)
                if asked is not None:
                    answer = "confirmed" if e["signal"] == "user_confirmed" else "closed_otherwise"
                    asked["proposals"][answer] += 1
                    asked = None
                if close is not None:
                    settle_close(eid, close, True)
                    close = None
                if path == DUPLICATE:
                    w["duplicates"] += 1
                    continue
                close = {"w": w, "path": path}
            elif k in ("reopen", "renew"):
                renewal = (_closure.is_renewal(k, e["actor"] or "")
                           or e["signal"] == _ledger.PART_REOPENED)
                w["renews" if renewal else "reopens"] += 1
                if close is not None:
                    settle_close(eid, close, renewal)
                    close = None
        if close is not None:
            settle_close(eid, close, True)
        if asked is not None:
            asked["proposals"]["pending"] += 1

    for ts, lid in missed:
        if lid in left_out:
            continue
        w = wk(ts)
        if w is not None:
            w["told"] += 1

    labels = last_weeks(today, weeks)
    rows = []
    for label in labels:
        w = out.get(label) or _blank(label)
        rows_done = finished.get(label, {})
        for path in rows_done.values():
            w["paths"][path] += 1
        w["finished"] = len(rows_done)
        w["came_back"] = len(came_back.get(label, ()))
        caught = sum(w["paths"][p] for p in CAUGHT)
        w["recall"] = _share(caught, w["finished"])
        w["alone"] = _share(sum(w["paths"][p] for p in ALONE), w["finished"])
        p = w["proposals"]
        judged = w["closes_at_once"] + p["confirmed"] + p["closed_otherwise"] + p["still_open"]
        w["precision"] = _share(w["closes_stood"] + p["confirmed"] + p["closed_otherwise"], judged)
        rows.append(w)
    return rows


def open_now(conn: sqlite3.Connection) -> dict:
    """The open core rows by how they close (ledger.how_it_closes): {"open",
    "declared": {word: n}, "derived": {word: n}, "unstored": n}. `manual`
    rows close only on the owner's word or a draft, event or send that names
    them: the backlog recall cannot see. `unstored` counts the rows that
    carry no word at all (written before lodge derived one; `ledger.py
    backfill` gives them theirs)."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    out = {"open": 0, "declared": {}, "derived": {}, "unstored": 0}
    sql = (f"SELECT id, type, source, metadata FROM ledger WHERE status IN "
           f"({', '.join('?' * len(_ledger.OPEN_STATUSES))}) AND {_ledger.CORE_ROW_SQL} "
           f"AND NOT {_ledger.MADE_ITEM_SQL}")
    for r in cur.execute(sql, _ledger.OPEN_STATUSES):
        try:
            meta = json.loads(r["metadata"] or "{}")
        except ValueError:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        word, how = _ledger.how_it_closes({**meta, "id": r["id"], "type": r["type"], "source": r["source"]})
        out["open"] += 1
        out[how][word] = out[how].get(word, 0) + 1
        if how == "derived" and not meta.get(_ledger.DERIVED_CLOSES_ON):
            out["unstored"] += 1
    return out


def open_line(o: dict) -> str:
    """open_now as one line under the table."""
    def words(d: dict) -> str:
        return ", ".join(f"{k} {v}" for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))) or "none"
    return (f"Open now: {o['open']}. How they close, declared: {words(o['declared'])}; "
            f"derived from their kind: {words(o['derived'])} ({o['unstored']} not yet stored).")


# ── the weekly line ──────────────────────────────────────────────────

def _items(n: int) -> str:
    return f"{n} finished {'item' if n == 1 else 'items'}"


def sentence(w: dict) -> str:
    """One plain sentence for a week's numbers, or "" when nothing finished:
    "Last week 31 of 40 finished items closed without you having to tell
    Tacitus, 9 of them with a yes on a card, and 2 came back." The
    assistant's name is the brand's (brand.assistant). `came back` is the
    items the assistant closed by itself that were opened again."""
    n = int(w.get("finished") or 0)
    if not n:
        return ""
    paths = w.get("paths") or {}
    caught = sum(int(paths.get(p) or 0) for p in CAUGHT)
    card = int(paths.get("confirmed") or 0)
    back = int(w.get("came_back") or 0)
    text = f"Last week {caught} of {_items(n)} closed without you having to tell {_brand.assistant()}"
    if card:
        text += f", {card} of them with a yes on a card"
    if back:
        text += f", and {back} came back"
    return text + "."


def week_line(*, today: date | None = None, zone: ZoneInfo | None = None,
              conn: sqlite3.Connection | None = None,
              missed: list[tuple[str, str]] | None = None) -> dict:
    """The line for the ISO week before today's: {"week", "line",
    "finished", "caught", "came_back", "drafts", "drafts_line", "sync"},
    the line "" when nothing finished. `drafts` and `drafts_line` are the
    drafts nobody asked for that week (unasked_week): how many were made,
    sent and dropped, and their own line ("" when none was made, or when
    they cannot be read). `sync` is the archive check's comparison that
    week (sync_week). Opens the ledger read-only and reads the log unless
    given them."""
    zone = zone or _zone()
    today = today or datetime.now(zone).date()
    own = conn is None
    conn = _open_ledger() if own else conn
    try:
        rows = scorecard(conn, read_missed() if missed is None else missed, zone=zone,
                         today=today, weeks=2)
    finally:
        if own:
            conn.close()
    w = rows[0]
    try:
        d = unasked_week(today=today, zone=zone)
    except Exception as e:
        print(f"closure_scorecard: last week's unasked drafts were not counted: {str(e)[:160]}",
              file=sys.stderr)
        d = {}
    return {"week": w["week"], "line": sentence(w), "finished": w["finished"],
            "caught": sum(w["paths"][p] for p in CAUGHT), "came_back": w["came_back"],
            "drafts": {k: int(d.get(k) or 0) for k in ("made", "sent", "dropped", "open")},
            "drafts_line": str(d.get("line") or ""),
            "sync": sync_week(w["week"])}


# ── the archive check's two ways of reading ──────────────────────────

def sync_counts(label: str) -> dict:
    """ledger_sync's record for one ISO week (ledger_sync.week_counts):
    its runs, the runs that compared the inbox listing with every row's
    own read, the disagreements and the rows they named, and the requests
    of each way on the compared runs. Zeros when there is no record."""
    try:
        import ledger_sync as _sync
    except ModuleNotFoundError:
        from preprocessor import ledger_sync as _sync
    start = week_start(label)
    return _sync.week_counts(start, start + timedelta(days=7))


def sync_line(c: dict) -> str:
    """One plain line for a week of the archive check's comparison, or ""
    when it did not run a comparing way that week: "Last week the check
    that closes items you archive tried a lighter way to read your inbox on
    672 runs. It agreed with the full way on every item. It used 1,344
    mailbox requests where the full way used 20,832.\""""
    runs, compared = int(c.get("runs") or 0), int(c.get("compared") or 0)
    if not runs:
        return ""
    if not compared:
        return (f"Last week the check that closes items you archive could not try its lighter "
                f"way to read your inbox on any of its {runs:,} runs.")
    k, rows = int(c.get("disagreed") or 0), int(c.get("rows_disagreed") or 0)
    text = (f"Last week the check that closes items you archive tried a lighter way to read "
            f"your inbox on {compared:,} {'run' if compared == 1 else 'runs'}.")
    if not k:
        text += " It agreed with the full way on every item."
    else:
        text += (f" It disagreed with the full way {k:,} {'time' if k == 1 else 'times'}, "
                 f"on {rows:,} {'item' if rows == 1 else 'items'}.")
    old, new = int(c.get("cmp_per_row") or 0), int(c.get("cmp_listing") or 0)
    if old:
        text += f" It used {new:,} mailbox requests where the full way used {old:,}."
    return text


def sync_week(label: str) -> dict:
    """{"line", "runs", "compared", "disagreed", "rows"} for one ISO week;
    the line "" when the check compared nothing that week or the record
    cannot be read."""
    try:
        c = sync_counts(label)
    except Exception as e:
        print(f"closure_scorecard: the archive check's record was not read: {str(e)[:160]}",
              file=sys.stderr)
        c = {}
    return {"line": sync_line(c), "runs": int(c.get("runs") or 0),
            "compared": int(c.get("compared") or 0), "disagreed": int(c.get("disagreed") or 0),
            "rows": int(c.get("rows_disagreed") or 0)}


def unasked_week(*, today: date, zone: ZoneInfo) -> dict:
    """The drafts nobody asked for in the week before today's, with their
    line (draft_outcomes.week_line): the drop rate the gate's rule 7 is
    measured by, week after week."""
    try:
        import draft_outcomes
    except ModuleNotFoundError:
        from preprocessor import draft_outcomes
    return draft_outcomes.week_line(today=today, zone=zone)


def _zone() -> ZoneInfo:
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    return user_tz.zone()


# ── the table ────────────────────────────────────────────────────────

COLUMNS = (
    ("week", "week", lambda w: w["week"]),
    ("done", "items finished (rows once)", lambda w: w["finished"]),
    ("evid", "closed on decisive evidence", lambda w: w["paths"]["evidence"]),
    ("prom", "closed at once, promoted signal", lambda w: w["paths"]["promoted"]),
    ("quiet", "closed at once, quiet tier", lambda w: w["paths"]["quiet"]),
    ("rule", "closed by a standing rule", lambda w: w["paths"]["rule"]),
    ("card", "proposal confirmed", lambda w: w["paths"]["confirmed"]),
    ("owner", "the owner had to say so", lambda w: w["paths"]["owner"]),
    ("dup", "repeats and siblings (not items)", lambda w: w["duplicates"]),
    ("back", "closed at once, then reopened (rows)", lambda w: w["came_back"]),
    ("asked", "proposals made", lambda w: w["proposals"]["asked"]),
    ("yes", "  answered yes", lambda w: w["proposals"]["confirmed"]),
    ("still", "  answered still open", lambda w: w["proposals"]["still_open"]),
    ("other", "  row closed another way", lambda w: w["proposals"]["closed_otherwise"]),
    ("wait", "  no answer yet", lambda w: w["proposals"]["pending"]),
    ("reop", "reopens (the close was wrong)", lambda w: w["reopens"]),
    ("renew", "renews (a new message)", lambda w: w["renews"]),
    ("told", "missed-closure log lines", lambda w: w["told"]),
    ("recall", "caught / finished", lambda w: _pct(w["recall"])),
    ("alone", "closed with no tap / finished", lambda w: _pct(w["alone"])),
    ("prec", "stood / closes and answered proposals", lambda w: _pct(w["precision"])),
)


def _pct(value) -> str:
    return "-" if value is None else f"{round(value * 100)}%"


def table(rows: list[dict]) -> str:
    """The weeks as a text table, with a legend under it."""
    cells = [[name for name, _, _ in COLUMNS]] + [[str(get(w)) for _, _, get in COLUMNS] for w in rows]
    widths = [max(len(r[i]) for r in cells) for i in range(len(COLUMNS))]
    lines = ["  ".join(c.rjust(widths[i]) if i else c.ljust(widths[i]) for i, c in enumerate(r))
             for r in cells]
    lines.append("")
    lines += [f"{name:>6}  {words}" for name, words, _ in COLUMNS[1:]]
    return "\n".join(lines)


# ── CLI ──────────────────────────────────────────────────────────────

def _connect(db: str | None) -> sqlite3.Connection:
    if not db:
        return _open_ledger()
    return _ledger.guarded_connect(Path(db), read_only=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="How well closing works, per week")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, helptext in (("weeks", "the last N weeks as a table"),
                           ("line", "the owner's line for last week")):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("--json", action="store_true")
        p.add_argument("--db", help="read this ledger file instead of the live one")
        p.add_argument("--log", help="read this missed-closure log instead of the live one")
        if name == "weeks":
            p.add_argument("--weeks", type=int, default=DEFAULT_WEEKS)
    args = ap.parse_args(argv)
    zone = _zone()
    today = datetime.now(zone).date()
    conn = _connect(args.db)
    try:
        missed = read_missed(Path(args.log) if args.log else None)
        if args.cmd == "line":
            got = week_line(today=today, zone=zone, conn=conn, missed=missed)
            print(json.dumps(got, indent=2) if args.json else "\n".join(
                x for x in (got["line"] or "Nothing finished last week.", got["drafts_line"],
                            got["sync"]["line"]) if x))
            return 0
        rows = scorecard(conn, missed, zone=zone, today=today, weeks=max(1, args.weeks))
        now = open_now(conn)
    finally:
        conn.close()
    drafts = unasked_weeks([w["week"] for w in rows], zone=zone)
    syncs = [dict(sync_week(w["week"]), week=w["week"]) for w in rows]
    if args.json:
        print(json.dumps({"weeks": rows, "open_now": now, "unasked_drafts": drafts,
                          "archive_check": syncs}, indent=2))
    else:
        made = any(w["made"] for w in drafts)
        ran = any(s["runs"] for s in syncs)
        print(table(rows) + "\n\n" + open_line(now) + ("\n" + unasked_line(drafts) if made else "")
              + ("\n" + sync_table_line(syncs) if ran else ""))
    return 0


def unasked_weeks(labels: list[str], *, zone: ZoneInfo) -> list[dict]:
    """draft_outcomes.week_count for each week label, oldest first; []
    when the drafts cannot be read."""
    try:
        try:
            import draft_outcomes as _do
        except ModuleNotFoundError:
            from preprocessor import draft_outcomes as _do
        recs = _do.collect(cards=_do.load_cards(), sends=_do._send_record.load(),
                           journal=_do.load_journal(), runs=_do.load_runs(), zone=zone)
    except Exception as e:
        print(f"closure_scorecard: the unasked drafts were not counted: {str(e)[:160]}", file=sys.stderr)
        return []
    return [_do.week_count(recs, label) for label in labels]


def unasked_line(weeks: list[dict]) -> str:
    """The weeks' drafts nobody asked for as one line under the table."""
    return "Drafts nobody asked for, dropped of made: " + "; ".join(
        f"{w['week']} {w['dropped']} of {w['made']}" for w in weeks) + "."


def sync_table_line(weeks: list[dict]) -> str:
    """The archive check's comparison as one line under the table."""
    return "Archive check, lighter way, disagreements of compared runs: " + "; ".join(
        f"{w['week']} {w['disagreed']} of {w['compared']}" for w in weeks) + "."


if __name__ == "__main__":
    sys.exit(main())
