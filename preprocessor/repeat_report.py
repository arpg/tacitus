#!/usr/bin/env python3
"""How often Home and the briefing show an item again with nothing new,
and how often a showing gets no act: a read-only report, numbers only.

Sources, read-only, as the owner:

  showings   the work record's `shown` records (item_work.py): every
             briefing post's lines (`briefing:<agent>`) and Home's lists
             on change (a rank move or a leaving is no showing:
             item_work.NOT_A_SHOWING). Home's "So far today" (section
             `done`) is what got done, not what is left: the `all` columns
             count it, as the nightly outcomes line does, the rest leave
             it out
  acts       the owner's acts (item_work.owner_acts: the ledger's events,
             his choices on Home, the sends), joined to a showing as the
             outcomes job joins them: his first act on the item within 48
             hours of it, or none (a window still open is `pending`)
  ledger     the rows (any status), their thread briefs and their events,
             for the one test of a change (item_change.changed)
  posts      the stored briefing posts (remote-llm/briefings.jsonl): the
             bold title of each listed line, for the repeat rates of the
             posts themselves over the whole history (a retitled item
             counts as new, so these are lower bounds)

Per day (the owner's local day) and per kind (the item's ledger type; a
case, or `no row`):

  shown            showings of open items
  items            distinct items among them
  again unchanged  items shown the day before with no change since the last
                   showing that day (item_change.changed, the week rule off)
  no act 48h       showings with no act within 48 hours (of the ones whose
                   window has closed)
  also a card      briefing lines naming an item whose card Home listed in
                   Action requests that day

With --after, the same showings again under the rules of item_change
(a dry run of selection, nothing written): an item shown before with no
change since is Still open (`quiet`), and a briefing line for an item that
has a card is left out (`card`). Home's rules for what carries no work
leave a line out (`gone`, "Not listed"): an id that is no ledger row, a
conversation from the old chat, one whose last message is not the
assistant's question or card; one whose question is past the wait is
Still open (replay). The web chat's store is read read-only for these, and
the owner's presses on request cards count as his acts there.

    repeat_report.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--after] [--json] [--base DIR]

Reading the work record brings its derived index up to date (item_work.sync);
--base reads a copy instead, so the live store is left as it is.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import item_change  # noqa: E402

DONE_SECTIONS = ("done",)
REQUEST_REF = "request:"
THREAD_REF = "thread:"
HOME = "home"


def _zone():
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None


def _day_start(d: date, zone) -> datetime:
    start = datetime(d.year, d.month, d.day)
    return (start.replace(tzinfo=zone) if zone else start.astimezone()).astimezone(timezone.utc)


# ── reading ───────────────────────────────────────────────────────────

def showings(recs: list[dict], zone) -> list[dict]:
    """One entry per item per `shown` record that is a showing: {"id",
    "at", "day", "surface", "section", "ref", "key", "rows", "conv",
    "case", "change", "open"}, oldest first."""
    import item_work
    out = []
    for r in recs:
        if r.get("kind") != "shown" or r.get("change") in item_work.NOT_A_SHOWING:
            continue
        at = item_change.utc(r.get("ts"))
        if at is None:
            continue
        for d in r.get("items") or []:
            if not isinstance(d, dict) or not d.get("key"):
                continue
            out.append({"id": str(r.get("id") or ""), "at": at, "day": item_change.local_day(at, zone),
                        "surface": str(r.get("surface") or ""), "section": str(r.get("section") or ""),
                        "ref": str(r.get("ref") or ""), "key": str(d["key"]),
                        "rows": [str(x) for x in d.get("rows") or [] if x], "conv": str(d.get("conv") or ""),
                        "case": str(d.get("case") or ""), "change": str(r.get("change") or ""),
                        "open": str(r.get("section") or "") not in DONE_SECTIONS, "d": d})
    out.sort(key=lambda s: (s["at"], s["id"]))
    return out


def ledger_rows(conn) -> dict[str, dict]:
    """Every row by id, as get reads it (thread brief and all)."""
    import ledger
    conn.row_factory = sqlite3.Row
    return {str(r["id"]): ledger._row_to_dict(r) for r in conn.execute("SELECT * FROM ledger")}


def lead_row(s: dict, rows: dict, by_conv: dict) -> dict | None:
    for rid in s["rows"]:
        if rid in rows:
            return rows[rid]
    if s["conv"] and by_conv.get(s["conv"]):
        return by_conv[s["conv"]][0]
    return None


def kind_of(s: dict, row: dict | None) -> str:
    """The item's ledger type, a case, or with no row behind it what Home
    listed: a conversation (`imported` from the old chat by its key), a
    request (a card in Action requests), else `no row`."""
    if s["case"] or s["key"].startswith("case:"):
        return "case"
    if row is None:
        where = thread_of(s["ref"])
        if where:
            return "conversation (imported)" if _ts().imported_key(where[1]) else "conversation"
        if s["ref"].startswith(REQUEST_REF):
            return "request"
        return "no row"
    import ledger
    return ledger.canonical_type(row.get("type")) or "other"


def _ts():
    from chat import thread_state
    return thread_state


def thread_of(ref: str) -> tuple[str, str] | None:
    """(channel, thread key) of a Home line `thread:<channel>:<key>`."""
    if not ref.startswith(THREAD_REF):
        return None
    ch, _, key = ref[len(THREAD_REF):].partition(":")
    return (ch, key) if ch and key else None


def acted(showings_: list[dict], acts: list[dict], now: datetime, merges: dict) -> dict[int, str]:
    """index -> the owner's first act within the window after it, or
    `nothing` (item_work's own join); `pending` while the window is open."""
    import item_work
    out = {}
    for i, s in enumerate(showings_):
        t1 = s["at"] + item_work.WINDOW
        if now < t1:
            out[i] = "pending"  # an act found early would count and a miss not yet: both wait
            continue
        a = item_work._first(item_work._acts_on(acts, s["d"], merges), s["at"], t1)
        out[i] = a["act"] if a else "nothing"
    return out


# ── the tables ────────────────────────────────────────────────────────

def _cards_by_day(shows: list[dict]) -> dict[date, list[tuple[datetime, set]]]:
    """day -> [(when Home listed a card, the item's ids)]."""
    out: dict = defaultdict(list)
    for s in shows:
        if s["surface"] == HOME and s["ref"].startswith(REQUEST_REF) and s["open"]:
            out[s["day"]].append((s["at"], set(s["rows"]) | ({s["conv"]} if s["conv"] else set()) | {s["key"]}))
    return out


def has_card(s: dict, cards: dict) -> bool:
    if not s["surface"].startswith("briefing"):
        return False
    ids = set(s["rows"]) | ({s["conv"]} if s["conv"] else set()) | {s["key"]}
    return any(ids & got for _at, got in cards.get(s["day"]) or ())


def again_unchanged(shows: list[dict], rows: dict, by_conv: dict, events: dict | None, zone) -> set:
    """(day, key) of each item shown on a day and the day before, with no
    change since its last showing the day before."""
    last: dict = {}
    first_on: dict = {}
    for s in shows:
        if not s["open"]:
            continue
        last.setdefault((s["day"], s["key"]), s)
        last[(s["day"], s["key"])] = s if s["at"] >= last[(s["day"], s["key"])]["at"] else last[(s["day"], s["key"])]
        first_on.setdefault((s["day"], s["key"]), s)
    out = set()
    for (day, key), s in first_on.items():
        prev = last.get((day - timedelta(days=1), key))
        if prev is None:
            continue
        row = lead_row(s, rows, by_conv)
        if row is None:
            continue
        if not item_change.changed(row, prev["at"], now=s["at"], events=events, zone=zone, every=None):
            out.add((day, key))
    return out


def table(shows: list[dict], verdicts: dict[int, str], rows: dict, by_conv: dict, events: dict | None,
          zone, keep=None) -> dict:
    """{"days": [...], "kinds": [...], "total": {...}} over the showings
    `keep` lets through (all by default)."""
    keep = keep or (lambda i, s: True)
    cards = _cards_by_day(shows)
    picked = [(i, s) for i, s in enumerate(shows) if keep(i, s)]
    again = again_unchanged([s for _i, s in picked], rows, by_conv, events, zone)
    days: dict = defaultdict(lambda: defaultdict(int))
    kinds: dict = defaultdict(lambda: defaultdict(int))
    seen_items: dict = defaultdict(set)
    seen_kind_items: dict = defaultdict(set)
    for i, s in picked:
        v = verdicts.get(i, "pending")
        row = lead_row(s, rows, by_conv)
        k = kind_of(s, row)
        dd, kk = days[s["day"]], kinds[k]
        dd["all"] += 1
        if v != "pending":
            dd["all_closed"] += 1
            dd["all_nothing"] += v == "nothing"
        if not s["open"]:
            continue
        for bucket in (dd, kk):
            bucket["shown"] += 1
            if v != "pending":
                bucket["closed"] += 1
                bucket["nothing"] += v == "nothing"
            bucket["card"] += has_card(s, cards)
        if s["key"] not in seen_items[s["day"]]:
            seen_items[s["day"]].add(s["key"])
            dd["items"] += 1
            dd["again"] += (s["day"], s["key"]) in again
        if (s["day"], s["key"]) not in seen_kind_items[k]:
            seen_kind_items[k].add((s["day"], s["key"]))
            kk["items"] += 1
            kk["again"] += (s["day"], s["key"]) in again
    total: dict = defaultdict(int)
    for dd in days.values():
        for f, n in dd.items():
            total[f] += n
    return {"days": [{"day": d.isoformat(), **dict(v)} for d, v in sorted(days.items())],
            "kinds": [{"kind": k, **dict(v)} for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["shown"])],
            "total": dict(total)}


def replay(shows: list[dict], rows: dict, by_conv: dict, events: dict | None, zone,
           threads=None, merges: dict | None = None, cards_at=None) -> dict[int, str]:
    """index -> `show`, `quiet`, `card` or `gone`: each open showing under
    the new rules, in time order, with a record of showings of its own
    (nothing is written). A showing that is not of an open item, or a fold
    line (what the owner held), shows as it did.

    - a line whose rows are none of the ledger's (an id that is no row,
      a row deleted since) and that is no conversation: `gone`
    - a conversation (`threads(channel, key)` gives its messages, nudges
      left out): `gone` when it came from the old chat and the owner has
      not written in it lately (thread_state.imported_quiet), or when its
      last message before the showing is not the assistant's question or
      card (asks_owner); `quiet` when that question is past WAIT_S
    - a request with a row: `quiet` when its card (`cards_at(ref)`: when
      it was posted or last changed) is older than the item's first
      showing and the row has not changed since, as Home's seen_as has it"""
    sim: dict = {"items": {}}
    cards = _cards_by_day(shows)
    ts = _ts()
    out = {}
    for i, s in enumerate(shows):
        if not s["open"] or s["section"] == "held" or s["key"].startswith("case:"):
            out[i] = "show"
            continue
        where = thread_of(s["ref"])
        if s["rows"] and not where and not any(r in rows or r in (merges or {}) for r in s["rows"]):
            out[i] = "gone"
            continue
        if where and threads is not None:
            at = s["at"].timestamp()
            msgs = [m for m in threads(*where) if float(m.get("posted_at") or 0) <= at]
            if ts.imported_quiet(where[1], msgs, at):
                out[i] = "gone"
                continue
            asks = ts.asks_owner(msgs, at)
            out[i] = "gone" if asks is None else "quiet" if asks["age"] > ts.WAIT_S else "show"
            continue
        if s["ref"].startswith(REQUEST_REF):
            row = lead_row(s, rows, by_conv)
            lid = str((row or {}).get("id") or "")
            conv = s["conv"] or str((row or {}).get("conversation_id") or "")
            ent = item_change.entry(sim, lid, conv)
            card_at = cards_at(s["ref"]) if cards_at is not None else None
            first = item_change.utc((ent or {}).get("first"))
            if row is None or ent is None or first is None or card_at is None or card_at >= first.timestamp():
                verdict = "new" if ent is None else "changed:card"
            else:
                verdict = item_change.classify(ent, row, now=s["at"], events=events, zone=zone, same_day=True)
            if not item_change.shows(verdict):
                out[i] = "quiet"
                continue
            out[i] = "show"
            if lid or conv:
                sim = item_change.apply(sim, [(lid, conv, item_change.fresh(verdict))], now=s["at"], by=s["surface"])
            continue
        if has_card(s, cards):
            out[i] = "card"
            continue
        row = lead_row(s, rows, by_conv)
        lid = str((row or {}).get("id") or (s["rows"][0] if s["rows"] else ""))
        conv = s["conv"] or str((row or {}).get("conversation_id") or "")
        verdict = item_change.classify(item_change.entry(sim, lid, conv), row, now=s["at"], events=events,
                                       zone=zone, same_day=s["surface"] == HOME)
        if not item_change.shows(verdict):
            out[i] = "quiet"
            continue
        out[i] = "show"
        sim = item_change.apply(sim, [(lid, conv, item_change.fresh(verdict))], now=s["at"], by=s["surface"])
    return out


# ── the web chat's store, read-only ───────────────────────────────────

class WebReads:
    """What the replay and the press join read of the web chat's store
    (<private_dir>/webchat.sqlite), opened read-only: a conversation's
    messages (nudges left out) and a card's status line. Nothing is kept
    but in memory; no text leaves this process."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            import owner_trust
            path = owner_trust.private_dir() / "webchat.sqlite"
        self.conn = None
        if Path(path).is_file():
            self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            self.conn.row_factory = sqlite3.Row
        self._threads: dict = {}

    def thread(self, channel: str, key: str) -> list[dict]:
        if self.conn is None:
            return []
        if (channel, key) not in self._threads:
            got = []
            for r in self.conn.execute(
                    "SELECT m.* FROM messages m WHERE m.channel=? AND m.thread_key=? AND m.deleted_at IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM nudges n WHERE n.channel=m.channel AND "
                    "n.thread_key=m.thread_key AND n.msg_id=m.id) ORDER BY m.seq", (channel, key)):
                d = dict(r)
                try:
                    d["card"] = json.loads(d["card"]) if d.get("card") else None
                except ValueError:
                    d["card"] = None
                got.append(d)
            self._threads[(channel, key)] = got
        return self._threads[(channel, key)]

    def card(self, ref: str) -> dict | None:
        """The message a Home line `request:<id>` stood for."""
        if self.conn is None or not ref.startswith(REQUEST_REF):
            return None
        r = self.conn.execute("SELECT kind, text, posted_at, updated_at FROM messages WHERE id=?",
                              (ref[len(REQUEST_REF):],)).fetchone()
        return dict(r) if r else None

    def card_at(self, ref: str) -> float | None:
        c = self.card(ref)
        return max(float(c["posted_at"] or 0), float(c["updated_at"] or 0)) if c else None

    def presses(self, shows: list[dict]) -> list[dict]:
        """The owner's press on each request card Home listed, as the acts
        Home now records (item_registry.pressed: a status line acted on),
        at the card's last change."""
        out, seen = [], set()
        for s in shows:
            if not s["ref"].startswith(REQUEST_REF) or s["ref"] in seen:
                continue
            seen.add(s["ref"])
            c = self.card(s["ref"])
            if not c or c["kind"] != "status" or _ts().outcome(c["text"]) != "acted":
                continue
            at = datetime.fromtimestamp(max(float(c["posted_at"] or 0), float(c["updated_at"] or 0)), timezone.utc)
            out.append({"ts": at, "act": "pressed_card", "rows": list(s["rows"]), "conv": s["conv"],
                        "key": s["key"], "seq": None, "signal": "", "surface": "card"})
        return out


# ── the posts ─────────────────────────────────────────────────────────

_LINE = re.compile(r"^\s*(?:\d+\.|-)\s+\*([^*]{3,})\*")


def post_items(text: str) -> set[str]:
    """The listed lines of a post, each by a hash of its bold title's first
    50 characters (no text kept)."""
    out = set()
    for line in str(text or "").splitlines():
        m = _LINE.match(line)
        if m:
            out.add(hashlib.sha1(m.group(1).strip().lower()[:50].encode()).hexdigest()[:12])
    return out


def post_table(runs: list[dict], zone) -> dict:
    """The posts' own repeat rates: a morning's items in the previous
    morning's post, in either post of the previous day, and an
    afternoon's items in the same day's morning post."""
    by: dict = defaultdict(dict)
    for r in runs:
        if r.get("dry_run") or not r.get("post"):
            continue
        at = item_change.utc(r.get("ts"))
        if at is None:
            continue
        by[item_change.local_day(at, zone)][r.get("agent")] = post_items(r["post"])
    mornings = sorted(d for d, v in by.items() if "morning-briefing" in v)
    m_items = m_prev = m_day = a_items = a_same = 0
    prev_m = None
    for d in mornings:
        items = by[d]["morning-briefing"]
        if prev_m is not None:
            m_items += len(items)
            m_prev += len(items & by[prev_m]["morning-briefing"])
            either = set().union(*by[prev_m].values())
            m_day += len(items & either)
        prev_m = d
    for d, v in by.items():
        if "afternoon-catchup" in v and "morning-briefing" in v:
            a_items += len(v["afternoon-catchup"])
            a_same += len(v["afternoon-catchup"] & v["morning-briefing"])
    return {"mornings": len(mornings), "morning_items": m_items, "in_previous_morning": m_prev,
            "in_previous_day": m_day, "afternoon_items": a_items, "in_same_morning": a_same,
            "first": mornings[0].isoformat() if mornings else "", "last": mornings[-1].isoformat() if mornings else ""}


# ── the run ───────────────────────────────────────────────────────────

def build(*, since: date, until: date, after: bool = False, base: Path | None = None, conn=None,
          now: datetime | None = None, zone=None, runs: list[dict] | None = None, acts=None,
          web: WebReads | None = None) -> dict:
    """The report as data (numbers only). `conn` is a read-only ledger
    connection, `runs` the stored posts, `acts` the owner's acts and `web`
    the web chat's store, where a test gives them. The `after` table also
    counts the owner's presses on request cards, which Home records as his
    acts from now on (item_registry.pressed)."""
    import item_work
    zone = zone if zone is not None else _zone()
    now = now or datetime.now(timezone.utc)
    base = base or item_work.root()
    start, end = _day_start(since, zone), _day_start(until + timedelta(days=1), zone)
    item_work.sync(base)
    recs = item_work.between(base, start - timedelta(days=1), end, kind="shown")
    every = showings(recs, zone)
    import ledger
    own = conn is None
    conn = conn or ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    try:
        rows = ledger_rows(conn)
        merges = item_work._merges(conn)
        events = item_change.event_times(list(rows), conn=conn)
        if acts is None:
            acts = item_work.owner_acts(start - timedelta(days=1), end + item_work.WINDOW, conn=conn,
                                        base=base, merges=merges)
    finally:
        if own:
            conn.close()
    by_conv: dict = defaultdict(list)
    for r in rows.values():
        if r.get("conversation_id"):
            by_conv[str(r["conversation_id"])].append(r)
    verdicts = acted(every, acts, now, merges)
    in_range = lambda i, s: start <= s["at"] < end  # noqa: E731
    out = {"since": since.isoformat(), "until": until.isoformat(),
           "before": table(every, verdicts, rows, by_conv, events, zone, keep=in_range)}
    if after:
        web = web if web is not None else WebReads()
        rp = replay(every, rows, by_conv, events, zone, threads=web.thread if web.conn is not None else None,
                    merges=merges, cards_at=web.card_at)
        pressed = sorted(list(acts) + web.presses(every), key=lambda a: a["ts"])
        verdicts_after = acted(every, pressed, now, merges)
        out["after"] = table(every, verdicts_after, rows, by_conv, events, zone,
                             keep=lambda i, s: in_range(i, s) and rp[i] == "show")
        moved = defaultdict(lambda: defaultdict(int))
        for i, s in enumerate(every):
            if in_range(i, s) and rp[i] != "show":
                moved[s["day"].isoformat()][rp[i]] += 1
        out["after"]["moved"] = {d: dict(v) for d, v in sorted(moved.items())}
    if runs is None:
        try:
            import remote_llm
            runs = remote_llm.read("briefings.jsonl")
        except Exception:
            runs = []
    out["posts"] = post_table(runs, zone)
    return out


def _pct(a: int, b: int) -> str:
    return f"{round(100 * a / b)}%" if b else "-"


def render(rep: dict) -> str:
    """The report as Markdown tables."""
    lines = []

    def days_table(t: dict, title: str, moved: dict | None = None) -> None:
        lines.append(f"### {title}")
        lines.append("")
        head = "| Day | All shown | All no act 48h | Shown | Items | Again unchanged | No act 48h | Also a card |"
        sep = "|---|---|---|---|---|---|---|---|"
        if moved is not None:
            head += " Still open | Card only | Not listed |"
            sep += "---|---|---|"
        lines.extend([head, sep])
        for d in t["days"] + [{"day": "Total", **t["total"]}]:
            cells = [d["day"], str(d.get("all", 0)),
                     f"{d.get('all_nothing', 0)} ({_pct(d.get('all_nothing', 0), d.get('all_closed', 0))})",
                     str(d.get("shown", 0)), str(d.get("items", 0)),
                     f"{d.get('again', 0)} ({_pct(d.get('again', 0), d.get('items', 0))})",
                     f"{d.get('nothing', 0)} ({_pct(d.get('nothing', 0), d.get('closed', 0))})",
                     str(d.get("card", 0))]
            if moved is not None:
                m = moved.get(d["day"]) if d["day"] != "Total" else {
                    k: sum(v.get(k, 0) for v in moved.values()) for k in ("quiet", "card", "gone")}
                cells += [str((m or {}).get("quiet", 0)), str((m or {}).get("card", 0)),
                          str((m or {}).get("gone", 0))]
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
        lines.append("| Kind | Shown | Item-days | Again unchanged | No act 48h | Also a card |")
        lines.append("|---|---|---|---|---|---|")
        for k in t["kinds"]:
            lines.append(f"| {k['kind']} | {k.get('shown', 0)} | {k.get('items', 0)} | "
                         f"{k.get('again', 0)} ({_pct(k.get('again', 0), k.get('items', 0))}) | "
                         f"{k.get('nothing', 0)} ({_pct(k.get('nothing', 0), k.get('closed', 0))}) | "
                         f"{k.get('card', 0)} |")
        lines.append("")

    days_table(rep["before"], f"Before ({rep['since']} to {rep['until']})")
    if "after" in rep:
        days_table(rep["after"], "After (the same showings under the new rules, dry run)",
                   rep["after"].get("moved") or {})
    p = rep.get("posts") or {}
    if p.get("mornings"):
        lines.append(f"### Stored posts ({p['first']} to {p['last']}, {p['mornings']} mornings)")
        lines.append("")
        lines.append("| Measure | Items | Share |")
        lines.append("|---|---|---|")
        lines.append(f"| Morning items in the previous morning's post | {p['in_previous_morning']} of "
                     f"{p['morning_items']} | {_pct(p['in_previous_morning'], p['morning_items'])} |")
        lines.append(f"| Morning items in either post of the previous day | {p['in_previous_day']} of "
                     f"{p['morning_items']} | {_pct(p['in_previous_day'], p['morning_items'])} |")
        lines.append(f"| Afternoon items in that morning's post | {p['in_same_morning']} of "
                     f"{p['afternoon_items']} | {_pct(p['in_same_morning'], p['afternoon_items'])} |")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", default="")
    ap.add_argument("--until", default="")
    ap.add_argument("--after", action="store_true", help="the same showings under the new rules (dry run)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--base", default="", help="a copy of the work record to read (reading the live one "
                                               "brings its derived index up to date)")
    a = ap.parse_args(argv)
    zone = _zone()
    today = item_change.local_day(datetime.now(timezone.utc), zone)
    until = date.fromisoformat(a.until) if a.until else today
    since = date.fromisoformat(a.since) if a.since else until - timedelta(days=6)
    rep = build(since=since, until=until, after=a.after, zone=zone, base=Path(a.base) if a.base else None)
    print(json.dumps(rep, indent=2, default=str) if a.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
