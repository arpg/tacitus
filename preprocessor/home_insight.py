"""This week's patterns in the owner's own work: counted in code from the
ledger, never by a model reading mail (docs/webchat.md, This week).

Settings, This week shows them (home_screen.Home.week, week_lines): a
pattern about an item names it in the words Today shows for it, else it
is not shown; a figure about all items (how fast, how many days running)
names none. Nothing here reads a title, a sender's name or a message: a
row is its type, its dates, its priority, its links and the history of
its closes; the names come from Today's own list.

What counts as important (important()): a ledger row is important when

  priority  the lane that wrote it marked it high (`priority` high, urgent
            or p0; the ranking's "high priority", preprocess.build_today_top)
  vip       its sender is on the VIP list (config/vip_senders.txt; the
            ranking's "VIP sender")
  work      it is a piece of work: a part of an item (`parent_id`) or a
            work case's row (a letter, a review, a form, a report:
            case_parts, the cases' own rows, a `letter`, `work` or
            `work_case` record in its metadata)
  dated     it carries a date of its own (`deadline`), and its type is not
            a meeting's or one others owe (ledger.types_with: calendar_match,
            waiting)
  + project and it belongs to a project or a goal in the project store (not
            an area): the two together, never one alone

Everything else is small: a reply or a task with no date, no project, no
VIP and no priority, the administrative mail. A date alone is not enough
(a form due Friday is small work with a date), nor a project alone (a
project's routine mail). Age and the ranking's score are not signals: the
ranking lifts an item as it waits, and these patterns compare how long
important and small items wait.

The patterns (KINDS); each needs its minimum before it is a pattern:

  split_today     at least SPLIT_MIN items closed today, none of them
                  important, and important items still open (named)
  passed_over     the oldest important open item, open PASSED_DAYS or more,
                  while PASSED_MIN or more newer small items closed (named)
  streak          STREAK_MIN or more days running (the days with a close of
                  the owner's; a day without one does not break it), he
                  closed an important item
  faster_week     important items closed in the last 7 days took half or
                  less of their usual time (the five weeks before)
  admin_fast      over PACE_DAYS, small items close in a day or two while
                  important ones (closed, or open so far) wait PACE_RATIO
                  times as long and PACE_GAP_DAYS more

What is open: what Today lists for the owner now (home_screen builds it, so
what he put off, what is parked or waits on the other side are not here);
a work case Today shows as one item is `case:<id>`. A close counts once it
stands: not a repeat folded into another row
(closure.STRUCTURAL_SIGNALS), not a row that lapsed, and not one reopened
after it.
"""
from __future__ import annotations

import json
import logging
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("chat.web.home")

KINDS = ("split_today", "passed_over", "streak", "faster_week", "admin_fast")
# The history read: closes and rows this far back, and every open row.
LOOKBACK_DAYS = 42
# split_today: this many closes today before "all small" is a pattern.
SPLIT_MIN = 5
# passed_over: an important item open this many days, while this many
# newer small items closed.
PASSED_DAYS = 7
PASSED_MIN = 10
# streak: this many days running; how far back a streak is counted.
STREAK_MIN = 3
STREAK_LOOK_DAYS = 21
# faster_week: the last 7 days against the 35 before, at least this many
# closes in each, the recent time at most this share of the usual, and
# this many days faster.
FASTER_RECENT_MIN = 3
FASTER_USUAL_MIN = 8
FASTER_RATIO = 0.5
FASTER_GAP_DAYS = 2
# admin_fast: the window, the closes it needs of each kind, how many times
# as long important items wait and by how many days at least.
PACE_DAYS = 14
PACE_SMALL_MIN = 10
PACE_IMPORTANT_MIN = 4
PACE_RATIO = 2.0
PACE_GAP_DAYS = 3
IMPORTANT_PRIORITIES = frozenset({"high", "urgent", "p0"})
WORK_META = ("letter", "work", "work_case")
# The ledger's traits whose date is not the owner's own commitment: a
# meeting's (calendar_match) and one others owe (waiting).
NOT_DATED_TRAITS = ("calendar_match", "waiting")
OPEN_STATUSES = ("open", "follow_up", "snoozed")
# An important row in a pattern's words: its kind, never its title.
WHAT = {"deadline": "a task", "task": "a task", "response_needed": "a reply", "follow_up": "a follow-up",
        "scheduling": "a meeting to schedule", "reimbursement": "a reimbursement", "draft_pending": "a draft",
        "dispute": "a dispute", "waiting": "a task"}
CASE_WHAT = {"letter": "a letter", "review": "a review", "form": "a form", "report": "a report"}
DAY_S = 86400


def _ledger():
    try:
        import ledger
    except ModuleNotFoundError:  # imported as preprocessor.home_insight
        from preprocessor import ledger
    return ledger


def _closure():
    try:
        import closure
    except ModuleNotFoundError:
        from preprocessor import closure
    return closure


def _ts(value) -> float | None:
    """A Unix time from an ISO text (none: UTC) or a number; None for none."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value > 0 else None
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        try:
            dt = datetime.fromisoformat(raw[:10])
        except ValueError:
            return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _meta(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        got = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# ── importance ───────────────────────────────────────────────────────

def important(row: dict, *, vips=frozenset(), projects=frozenset(), work=frozenset()) -> tuple[str, ...]:
    """The signals that make a row important (the module's docstring), in a
    fixed order; () for a small row. `vips` are lower-case addresses,
    `projects` the ids of rows linked to a project or a goal, `work` the ids
    of rows a work case names."""
    meta = _meta(row.get("metadata"))
    rid = str(row.get("id") or "")
    got = []
    if str(row.get("priority") or "").strip().lower() in IMPORTANT_PRIORITIES:
        got.append("priority")
    if str(row.get("from_email") or "").strip().lower() in vips and row.get("from_email"):
        got.append("vip")
    if row.get("parent_id") or rid in work or any(meta.get(k) or row.get(k) for k in WORK_META):
        got.append("work")
    led = _ledger()
    undated = frozenset().union(*(led.types_with(t) for t in NOT_DATED_TRAITS))
    dated = bool(row.get("deadline")) and led.canonical_type(row.get("type")) not in undated
    if dated and rid in projects:
        got.append("dated_project")
    return tuple(got)


def what(row: dict) -> str:
    """An important row in the line's words: "a letter", "a review", "a task"."""
    meta = _meta(row.get("metadata"))
    if meta.get("letter") or row.get("letter"):
        return "a letter"
    return WHAT.get(str(row.get("type") or ""), "a task")


# ── the history ──────────────────────────────────────────────────────

@dataclass
class History:
    """What the insights are counted from, read at `at`: the rows (each
    {"type", "created", "important", "what"}) and the closes that stand
    ({"id", "at", "by"}: "you" for the owner's own, oldest first). `open`
    is the rows open at `at` as the history says (full rows, for a look at
    an earlier time); Home counts what it lists instead (candidates'
    `open_ids`)."""
    at: float
    rows: dict = field(default_factory=dict)
    closes: list = field(default_factory=list)
    open: dict = field(default_factory=dict)


def _links(conn, sql: str) -> set:
    try:
        return {str(r[0]) for r in conn.execute(sql) if r[0]}
    except Exception:
        return set()


def _project_rows(conn) -> set:
    """The rows linked to a project or a goal by a firm link: the intake
    rule's guess (project_store.guessed_links) shows a project and makes
    no row important."""
    try:
        try:
            import project_store
        except ModuleNotFoundError:  # imported as preprocessor.home_insight
            from preprocessor import project_store
        guessed = project_store.guessed_links(conn)
        return {str(lid) for lid, pid in conn.execute(
            "SELECT pl.ledger_id, pl.project_id FROM project_ledger pl JOIN projects p "
            "ON p.id = pl.project_id WHERE p.horizon IN ('project', 'goal')")
            if lid and (lid, pid) not in guessed}
    except Exception:
        return set()


def read(conn, *, now: float, vips=frozenset(), owner_signals=frozenset(),
         lookback_days: int = LOOKBACK_DAYS) -> History:
    """The history as of `now` from a ledger connection (read-only): core
    rows created or closed within `lookback_days`, and every row open now;
    the close, reopen and renew events up to `now`. Nothing after `now` is
    read, so an earlier time gives the history as it was then (the
    measurement's replay)."""
    led, clo = _ledger(), _closure()
    cutoff = _iso(now - lookback_days * DAY_S)
    upto = _iso(now + 1)
    projects = _project_rows(conn)
    work = _links(conn, "SELECT ledger_id FROM case_parts") | _links(conn, "SELECT case_ledger_id FROM cases") \
        | _links(conn, "SELECT case_ledger_id FROM letter_cases_v1")
    cur = conn.cursor()
    cur.row_factory = None
    cols = ("id", "type", "status", "priority", "from_email", "deadline", "parent_id", "metadata", "created_at",
            "closed_at", "conversation_id")
    sql = (f"SELECT {', '.join(cols)} FROM ledger WHERE {led.CORE_ROW_SQL} AND NOT {led.MADE_ITEM_SQL} "
           f"AND created_at <= ? AND (created_at >= ? OR closed_at >= ? OR status IN "
           f"({', '.join('?' * len(OPEN_STATUSES))}))")
    full = {}
    for r in cur.execute(sql, (upto, cutoff, cutoff, *OPEN_STATUSES)):
        d = dict(zip(cols, r))
        full[str(d["id"])] = d
    h = History(at=now)
    for rid, d in full.items():
        h.rows[rid] = {"type": str(d.get("type") or ""), "created": _ts(d.get("created_at")) or now,
                       "important": important(d, vips=vips, projects=projects, work=work), "what": what(d)}
    # a work case Home lists as one item (case_surface.home_left): `case:<id>`
    for sql, word in (("SELECT id, kind, opened FROM cases", None),
                      ("SELECT id, 'letter', opened FROM letter_cases_v1", "a letter")):
        try:
            for cid, kind, opened in conn.execute(sql):
                at = _ts(opened)
                if cid and at is not None and at <= now:
                    h.rows[f"case:{cid}"] = {"type": "case", "created": at, "important": ("work",),
                                             "what": word or CASE_WHAT.get(str(kind or ""), "a piece of work")}
        except Exception:
            continue
    try:
        evs = cur.execute("SELECT seq, ts, entry_id, kind, tier, signal, actor FROM ledger_events WHERE kind IN "
                          "('close', 'reopen', 'renew') AND ts >= ? AND ts <= ? ORDER BY seq",
                          (_iso(now - (lookback_days + 1) * DAY_S), upto)).fetchall()
    except Exception:  # a ledger with no history yet
        evs = []
    skip = set(clo.STRUCTURAL_SIGNALS) | set(clo.LAPSE_SIGNALS)
    state: dict[str, str] = {}
    pending: dict[str, dict] = {}
    for _seq, ts, eid, kind, _tier, signal, actor in evs:
        at = _ts(ts)
        eid = str(eid or "")
        if at is None or at > now or eid not in full:
            continue
        if kind == "close":
            state[eid] = "closed"
            if str(signal or "") in skip:
                continue
            mine = str(signal or "") in owner_signals or str(actor or "").startswith("user")
            if eid in pending:
                h.closes.append(pending.pop(eid))   # a close followed by another close stands
            pending[eid] = {"id": eid, "at": at, "by": "you" if mine else "tacitus"}
        else:
            state[eid] = "open"
            close = pending.pop(eid, None)
            if close is not None and clo.is_renewal(kind, str(actor or "")):
                h.closes.append(close)               # a renew leaves the close standing
    h.closes.extend(pending.values())
    h.closes.sort(key=lambda c: c["at"])
    for rid, d in full.items():
        closed = _ts(d.get("closed_at"))
        is_open = state.get(rid) == "open" if rid in state else not (closed and closed <= now)
        if is_open:
            h.open[rid] = d
    return h


def vip_senders() -> set[str]:
    """The VIP list (config/vip_senders.txt in the resident's space), read
    with the resident's access (resident_io); empty when it cannot be read."""
    try:
        try:
            import owner_trust
            import resident_io
        except ModuleNotFoundError:
            from preprocessor import owner_trust, resident_io
        text = resident_io.read_text(Path(owner_trust.ea_dir()) / "config" / "vip_senders.txt") or ""
    except Exception:
        return set()
    return {line.strip().lower() for line in text.splitlines() if line.strip() and not line.startswith("#")}


def load(now: float, *, owner_signals=frozenset()) -> History | None:
    """The live history: the ledger read-only, the VIP list. None when the
    ledger cannot be read."""
    led = _ledger()
    try:
        conn = led.guarded_connect(led.DB_PATH, read_only=True)
    except Exception as e:
        log.warning("home: the insights' history could not be read: %s", e)
        return None
    try:
        return read(conn, now=now, vips=vip_senders(), owner_signals=owner_signals)
    except Exception as e:
        log.warning("home: the insights' history could not be read: %s", e)
        return None
    finally:
        conn.close()


# ── the insights ─────────────────────────────────────────────────────

def _day_start(day: date, zone: ZoneInfo) -> float:
    return datetime.combine(day, datetime.min.time(), zone).timestamp()


def _days(seconds: float) -> float:
    return max(seconds, 0.0) / DAY_S


def candidates(h: History, *, now: float, zone: ZoneInfo, open_ids) -> list[dict]:
    """Every pattern that holds now, in KINDS order: {"kind", and its facts
    (counts and days)}, with the ids of the items it is about where it is
    about some (`id` for passed_over, `ids` for split_today: what is open
    and important, oldest first). `open_ids` are what Today lists now: row
    ids, and `case:<id>` for a work case."""
    if h is None:
        return []
    rows = h.rows
    today = datetime.fromtimestamp(now, zone).date()
    start = _day_start(today, zone)
    closes = [c for c in h.closes if c["at"] <= now and c["id"] in rows]
    imp_open = sorted((i for i in open_ids if i in rows and rows[i]["important"]), key=lambda i: rows[i]["created"])
    out: list[dict] = []

    today_ids = list(dict.fromkeys(c["id"] for c in closes if c["at"] >= start))
    imp_today = [i for i in today_ids if rows[i]["important"]]
    if len(today_ids) >= SPLIT_MIN and not imp_today and imp_open:
        out.append({"kind": "split_today", "closed": len(today_ids), "important_left": len(imp_open),
                    "ids": imp_open})

    for rid in imp_open:
        r = rows[rid]
        waited = int(_days(now - r["created"]))
        if waited < PASSED_DAYS:
            break
        newer = {c["id"] for c in closes if c["at"] >= r["created"] and rows[c["id"]]["created"] > r["created"]
                 and not rows[c["id"]]["important"]}
        if len(newer) >= PASSED_MIN:
            out.append({"kind": "passed_over", "what": r["what"], "days": waited, "closed_since": len(newer),
                        "id": rid})
            break

    streak = _streak(closes, rows, today=today, zone=zone)
    if streak and streak[0] >= STREAK_MIN:
        out.append({"kind": "streak", "days": streak[0]})

    def ages(pick, lo: float, hi: float) -> list[float]:
        seen, got = set(), []
        for c in closes:
            if lo <= c["at"] < hi and c["id"] not in seen and pick(rows[c["id"]]):
                seen.add(c["id"])
                got.append(_days(c["at"] - rows[c["id"]]["created"]))
        return got
    is_imp = lambda r: bool(r["important"])  # noqa: E731
    recent = ages(is_imp, now - 7 * DAY_S, now + 1)
    usual = ages(is_imp, now - LOOKBACK_DAYS * DAY_S, now - 7 * DAY_S)
    if len(recent) >= FASTER_RECENT_MIN and len(usual) >= FASTER_USUAL_MIN:
        r_, u_ = statistics.median(recent), statistics.median(usual)
        if r_ <= u_ * FASTER_RATIO and u_ - r_ >= FASTER_GAP_DAYS:
            out.append({"kind": "faster_week", "days": max(1, round(r_)), "usual_days": round(u_)})

    small = ages(lambda r: not r["important"], now - PACE_DAYS * DAY_S, now + 1)
    big = ages(is_imp, now - PACE_DAYS * DAY_S, now + 1) + [_days(now - rows[i]["created"]) for i in imp_open]
    if len(small) >= PACE_SMALL_MIN and len(big) >= PACE_IMPORTANT_MIN:
        s_, b_ = statistics.median(small), statistics.median(big)
        if b_ >= PACE_RATIO * max(s_, 1.0) and b_ - s_ >= PACE_GAP_DAYS:
            out.append({"kind": "admin_fast", "small_days": max(1, round(s_)), "important_days": round(b_)})
    return out


def _streak(closes: list[dict], rows: dict, *, today: date, zone: ZoneInfo) -> tuple[int, str] | None:
    """(days running, the first of them) on which the owner closed an
    important item, over the days with a close of his within
    STREAK_LOOK_DAYS: back from today when he closed one today, else from
    the day before; None when the latest such day had none."""
    days: dict[date, bool] = {}
    for c in closes:
        if c["by"] != "you":
            continue
        d = datetime.fromtimestamp(c["at"], zone).date()
        if (today - d).days <= STREAK_LOOK_DAYS:
            days[d] = days.get(d, False) or bool(rows[c["id"]]["important"])
    if not days.get(today):
        days.pop(today, None)   # today is not over: it breaks nothing yet
    n, began = 0, None
    for d in sorted(days, reverse=True):
        if not days[d]:
            break
        n, began = n + 1, d
    return (n, began.isoformat()) if n else None


# ── the words ────────────────────────────────────────────────────────

# The most items a pattern names; the rest are a count.
NAMES_MAX = 3


def _n(count: int, one: str, many: str = "") -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _named(ids, names: dict) -> list[str]:
    return [names[i] for i in ids if names.get(i)]


def week_lines(cands: list[dict], names: dict) -> list[str]:
    """Each pattern in `cands` (candidates) as one plain line, in its
    order. A pattern about items names them by `names` ({id: the words
    Today shows}), and is left out where none has a name; a figure names
    none. No nudge, no cheer: the fact and its numbers."""
    out: list[str] = []
    for c in cands:
        kind = c.get("kind")
        if kind == "passed_over":
            name = names.get(c.get("id") or "")
            if name:
                out.append(f"{name} has waited {_n(int(c['days']), 'day')}; "
                           f"{_n(int(c['closed_since']), 'item')} made after it have closed.")
        elif kind == "split_today":
            got = _named(c.get("ids") or (), names)
            if got:
                more = len(c.get("ids") or ()) - min(len(got), NAMES_MAX)
                listed = "; ".join(got[:NAMES_MAX]) + (f"; and {more} more" if more > 0 else "")
                out.append(f"{_n(int(c['closed']), 'item')} closed today, none of them important. "
                           f"Important and still open: {listed}.")
        elif kind == "streak":
            out.append(f"You closed an important item on each of the last {int(c['days'])} days you closed anything.")
        elif kind == "faster_week":
            out.append(f"Important items closed in about {_n(int(c['days']), 'day')} this week; "
                       f"usually they take about {_n(int(c['usual_days']), 'day')}.")
        elif kind == "admin_fast":
            quick = "about a day" if int(c["small_days"]) <= 1 else f"about {int(c['small_days'])} days"
            out.append(f"Small items close in {quick}; important ones wait about "
                       f"{_n(int(c['important_days']), 'day')}.")
    return out
