"""Insights for the line at the top of Home: one pattern in the owner's own
work, counted in code from the ledger, never by a model reading mail
(docs/webchat.md, Home, the greeting).

Home's greeting (home_screen.leads) may lead with one of these. Each is a
typed fact, its numbers counted here, which the template says in words at
the owner's push level and the owner's model may reword from the facts
alone (home_screen.writer_facts, checked_line, counts_ok). Nothing here
reads a title, a sender's name or a message: a row is its type, its dates,
its priority, its links and the history of its closes.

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
ranking lifts an item as it waits, and these insights compare how long
important and small items wait.

The insights (KINDS), in the order Home weighs them; each needs its
minimum before it is a pattern:

  split_today     at least SPLIT_MIN items closed today, none of them
                  important, and important items still open
  important_done  an important item closed today, no important item open,
                  and small ones left
  passed_over     the oldest important open item, open PASSED_DAYS or more,
                  while PASSED_MIN or more newer small items closed
  streak          STREAK_MIN or more days running (the days with a close of
                  the owner's; a day without one does not break it), he
                  closed an important item
  faster_week     important items closed in the last 7 days took half or
                  less of their usual time (the five weeks before)
  admin_fast      over PACE_DAYS, small items close in a day or two while
                  important ones (closed, or open so far) wait PACE_RATIO
                  times as long and PACE_GAP_DAYS more

What is open: what Home lists for the owner now, on the list or folded in
Still open (home_screen builds it, so what the owner set aside, what is
parked or waits on the other side, and a row the briefing dropped are not
here); a work case Home shows as one item is `case:<id>`. A close counts
once it stands: not a repeat folded into another row
(closure.STRUCTURAL_SIGNALS), not a row that lapsed, and not one reopened
after it.

Home shows at most one insight a day, never the same kind two days
running, and a slow pattern or a passed-over item once a week (fresh(),
REST_DAYS; Home keeps what it showed, home_screen.Home._saw).
"""
from __future__ import annotations

import hashlib
import json
import logging
import statistics
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("chat.web.home")

KINDS = ("split_today", "important_done", "passed_over", "streak", "faster_week", "admin_fast")
# How hard the line pushes (Settings, Home): the wording only, never the fact.
LEVELS = ("gentle", "plain", "push")
DEFAULT_LEVEL = "plain"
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
# The fewest days between two showings of one kind: 2 is never two days
# running; a pattern that changes slowly, or an item named as passed
# over, rests a week.
REST_DAYS = {"split_today": 2, "important_done": 2, "passed_over": 7, "streak": 7, "faster_week": 7,
             "admin_fast": 7}
# How many showings Home keeps (home_screen.Home._saw).
SAID_MAX = 30

IMPORTANT_PRIORITIES = frozenset({"high", "urgent", "p0"})
WORK_META = ("letter", "work", "work_case")
# The ledger's traits whose date is not the owner's own commitment: a
# meeting's (calendar_match) and one others owe (waiting).
NOT_DATED_TRAITS = ("calendar_match", "waiting")
OPEN_STATUSES = ("open", "follow_up", "snoozed")
# An important row in the line's words: its kind, never its title.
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
    projects = _links(conn, "SELECT pl.ledger_id FROM project_ledger pl JOIN projects p ON p.id = pl.project_id "
                            "WHERE p.horizon IN ('project', 'goal')")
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


def _key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, default=str).encode()).hexdigest()[:12]


def candidates(h: History, *, now: float, zone: ZoneInfo, open_ids) -> list[dict]:
    """Every insight that holds now, in KINDS order: {"lead": "insight",
    "kind", and its facts (counts, days and a kind word only)}, each with
    `_key`, the fact's identity (fresh() and Home's record read it; never
    the model). `open_ids` are what Home lists now: row ids, and
    `case:<id>` for a work case."""
    if h is None:
        return []
    rows = h.rows
    today = datetime.fromtimestamp(now, zone).date()
    start = _day_start(today, zone)
    closes = [c for c in h.closes if c["at"] <= now and c["id"] in rows]
    imp_open = sorted((i for i in open_ids if i in rows and rows[i]["important"]), key=lambda i: rows[i]["created"])
    small_open = [i for i in open_ids if i in rows and not rows[i]["important"]]
    out: list[dict] = []

    today_ids = list(dict.fromkeys(c["id"] for c in closes if c["at"] >= start))
    imp_today = [i for i in today_ids if rows[i]["important"]]
    if len(today_ids) >= SPLIT_MIN and not imp_today and imp_open:
        out.append({"lead": "insight", "kind": "split_today", "closed": len(today_ids),
                    "important_left": len(imp_open), "_key": _key("split_today", sorted(imp_open))})
    if imp_today and not imp_open and small_open:
        out.append({"lead": "insight", "kind": "important_done", "important_closed": len(imp_today),
                    "_key": _key("important_done", sorted(imp_today))})

    for rid in imp_open:
        r = rows[rid]
        waited = int(_days(now - r["created"]))
        if waited < PASSED_DAYS:
            break
        newer = {c["id"] for c in closes if c["at"] >= r["created"] and rows[c["id"]]["created"] > r["created"]
                 and not rows[c["id"]]["important"]}
        if len(newer) >= PASSED_MIN:
            out.append({"lead": "insight", "kind": "passed_over", "what": r["what"], "days": waited,
                        "closed_since": len(newer), "_key": _key("passed_over", rid)})
            break

    streak = _streak(closes, rows, today=today, zone=zone)
    if streak and streak[0] >= STREAK_MIN:
        # "an important item" each day is a count of one, which the line may say
        out.append({"lead": "insight", "kind": "streak", "days": streak[0], "each_day": 1,
                    "_key": _key("streak", streak[1])})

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
            out.append({"lead": "insight", "kind": "faster_week", "days": max(1, round(r_)), "usual_days": round(u_),
                        "_key": _key("faster_week", today.isocalendar()[:2])})

    small = ages(lambda r: not r["important"], now - PACE_DAYS * DAY_S, now + 1)
    big = ages(is_imp, now - PACE_DAYS * DAY_S, now + 1) + [_days(now - rows[i]["created"]) for i in imp_open]
    if len(small) >= PACE_SMALL_MIN and len(big) >= PACE_IMPORTANT_MIN:
        s_, b_ = statistics.median(small), statistics.median(big)
        if b_ >= PACE_RATIO * max(s_, 1.0) and b_ - s_ >= PACE_GAP_DAYS:
            out.append({"lead": "insight", "kind": "admin_fast", "small_days": max(1, round(s_)),
                        "important_days": round(b_), "_key": _key("admin_fast")})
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


def fresh(cands: list[dict], said, *, today: date, visit_start: float) -> list[dict]:
    """The candidates Home may show now: none once an insight showed on an
    earlier visit today, only that one while this visit goes on, and none
    of a kind that showed fewer than REST_DAYS days ago. `said` is Home's
    record, [[day, key, kind, at], ...]."""
    shown_today = []
    last: dict[str, date] = {}
    for item in said or []:
        try:
            day, key, kind, at = date.fromisoformat(str(item[0])), str(item[1]), str(item[2]), float(item[3])
        except (TypeError, ValueError, IndexError):
            continue
        if day == today:
            shown_today.append((key, at))
        elif day < today and (kind not in last or day > last[kind]):
            last[kind] = day
    if any(at < visit_start for _key, at in shown_today):
        return []
    if shown_today:
        keys = {k for k, _at in shown_today}
        return [c for c in cands if c.get("_key") in keys]
    return [c for c in cands
            if c["kind"] not in last or (today - last[c["kind"]]).days >= REST_DAYS.get(c["kind"], 2)]


def noted(said, *, day: date, key: str, kind: str, at: float) -> list | None:
    """Home's record with this showing added, or None when it holds it
    for today already."""
    kept = [x for x in said or [] if isinstance(x, (list, tuple)) and len(x) == 4]
    if any(str(x[0]) == day.isoformat() and str(x[1]) == key for x in kept):
        return None
    return (kept + [[day.isoformat(), key, kind, at]])[-SAID_MAX:]


# ── the words, at each push level ────────────────────────────────────

def _n(count: int, one: str, many: str = "") -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def lines(ld: dict, level: str, *, after: bool = False) -> list[str]:
    """Every way the template says an insight at a push level, the one it
    prefers first. After work a push reads as plain: the day is over."""
    level = level if level in LEVELS else DEFAULT_LEVEL
    if after and level == "push":
        level = "plain"
    kind = ld.get("kind")
    say = _WORDS.get(kind)
    return say(ld, level) if say else []


def _split_today(ld: dict, level: str) -> list[str]:
    n, m = int(ld.get("closed") or 0), int(ld.get("important_left") or 0)
    left = "The important one is still open." if m == 1 else f"The {m} important ones are still open."
    if level == "gentle":
        waits = "The important one waits" if m == 1 else f"The {m} important ones wait"
        return [f"Today went to small things, and that is all right. {waits} for you.",
                f"Small things filled today, and that is all right. {waits} for you."]
    if level == "push":
        nxt = "The important one is next" if m == 1 else f"One of the {m} important ones is next"
        return [f"Everything closed today was small. {nxt}; the rest can wait.",
                f"Today went to small things. {nxt}; the rest can wait."]
    return [f"Everything closed today was small. {left}", f"All {n} items closed today were small. {left}"]


def _important_done(ld: dict, level: str) -> list[str]:
    k = int(ld.get("important_closed") or 1)
    head = "The important one is done." if k == 1 else "The important ones are done."
    if level == "gentle":
        return [f"{head} Take the rest at your own pace."]
    if level == "push":
        return [f"{head} The small ones are quick; clear the next one."]
    return [f"{head} What is left is small.",
            f"You closed {_n(k, 'important item')} today. What is left is small."]


def _passed_over(ld: dict, level: str) -> list[str]:
    w = _cap(str(ld.get("what") or "an important item"))
    d, c = int(ld.get("days") or 0), int(ld.get("closed_since") or 0)
    if level == "gentle":
        return [f"{w} has waited {d} days. When you have a quiet hour, it is a good one to start."]
    if level == "push":
        return [f"{w} has waited {d} days while {c} newer items closed. It is the one that matters today; "
                "the rest can wait.",
                f"{w} has waited {d} days. It is the one that matters today; the rest can wait."]
    return [f"{w} has waited {d} days while {c} newer items closed.",
            f"{w} has been open {d} days. {c} newer items closed in that time."]


def _streak_words(ld: dict, level: str) -> list[str]:
    d = int(ld.get("days") or 0)
    if level == "gentle":
        return [f"{d} days running, you closed an important item. That is steady work."]
    if level == "push":
        return [f"{d} days running, you closed an important item. Make today the next one."]
    return [f"{d} days running, you closed an important item.",
            f"For {d} days running, an important item got done."]


def _faster_week(ld: dict, level: str) -> list[str]:
    r, u = int(ld.get("days") or 1), int(ld.get("usual_days") or 0)
    took = _n(r, "day")
    if level == "gentle":
        return [f"Important items moved faster this week: about {took}, against {u} usually. Well done."]
    if level == "push":
        return [f"Important items closed in about {took} this week, against {u} usually. Keep that pace."]
    return [f"Important items closed in about {took} this week. Usually they take about {u}.",
            f"This week important items took about {took}, against {u} usually."]


def _admin_fast(ld: dict, level: str) -> list[str]:
    s, i = int(ld.get("small_days") or 1), int(ld.get("important_days") or 0)
    quick = "in about a day" if s <= 1 else f"in about {s} days"
    if level == "gentle":
        return [f"You are quick with small items. Important work takes longer, about {i} days, and that is "
                "normal."]
    if level == "push":
        return [f"You close small items {quick}, but important ones wait about {i} days. "
                "Give your first hour to one."]
    return [f"You close small items {quick}. Important ones wait about {i} days.",
            f"Small items close {quick}; important ones take about {i} days."]


_WORDS = {"split_today": _split_today, "important_done": _important_done, "passed_over": _passed_over,
          "streak": _streak_words, "faster_week": _faster_week, "admin_fast": _admin_fast}
assert set(_WORDS) == set(KINDS)

# What each level asks of the owner's model (home_screen.greeting_prompt).
LEVEL_WORDS = {
    "gentle": "Push: gentle. Be kind; some days are hard. Never ask for more work.",
    "plain": "Push: plain. Say the point and stop: no nudge, no cheer.",
    "push": "Push: firm, like a good coach. Name the work that matters and say the rest can wait. "
            "Never guilt, never about people.",
}
