#!/usr/bin/env python3
"""Priority alerts: which new mail breaks through to the EA channel, and why.

The priority check (preprocess.run_priority_check, on cron, no model) reads
the last four hours of inbox mail and posts an alert for each message that
fires (chat_alerts.notify_priority_emails). What fires is the install's
choice, `priority_alerts.mode` in ea-config.json (docs/configuration.md):

  off     no alert; the check reads no mail
  people  mail from someone on the install's list (config/vip_senders.txt)
          and mail the user flagged (the default)
  all     those, plus mail the sender marked important and mail whose
          subject or preview carries one of KEYWORDS

Each alert says why it fired, in plain words (reason). Two words of the
old list are gone (FORMER_KEYWORDS): over eight months of the owner's
alerts, "reminder" fired more than any other trigger and its mail was
answered within a day 2 times in 109, and "asap" 0 times in 12. A word
with too few alerts to judge stays, behind "all".

    priority_alerts.py report [--days 42] [--since YYYY-MM-DD] [--json]

prints, for the alerts of the window (the ledger's priority-* rows, one per
alert), each trigger's count and what became of its mail within a day:
answered, written about in its chat thread (together: the alert was of
use), archived or closed by the user, closed another way, or left
sitting. It reads the ledger, the owner's sent-mail index and the web
chat's store read-only and prints counts only: no name, address or
subject.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

MODES = ("off", "people", "all")
DEFAULT_MODE = "people"

# The words that fire an alert in the "all" mode, matched anywhere in the
# subject or preview, any case.
KEYWORDS = (
    "urgent", "immediately", "time-sensitive", "deadline",
    "action required", "please respond", "by end of day", "by eod",
    "by tomorrow", "overdue", "past due", "final notice",
)
# The words the check matched before; the report still names them in older
# alerts.
FORMER_KEYWORDS = ("reminder", "asap")
KEYWORD_PATTERN = re.compile("|".join(re.escape(k) for k in KEYWORDS), re.IGNORECASE)

# Each trigger's id and the plain words an alert gives for it.
PEOPLE_TRIGGERS = ("vip", "flag")
REASONS = {
    "vip": "from someone on your list",
    "flag": "you flagged it",
    "importance": "the sender marked it important",
}


def mode(config_path: Path | None = None) -> str:
    """The install's mode (MODES); a missing or unknown value is the
    default."""
    try:
        import ea_config
    except ModuleNotFoundError:  # imported as preprocessor.priority_alerts
        from preprocessor import ea_config
    val = ea_config.load(config_path).get("priority_alerts")
    val = val.get("mode") if isinstance(val, dict) else None
    return val if val in MODES else DEFAULT_MODE


def triggers(message: dict, vip_senders) -> list[str]:
    """The triggers a Graph message trips, in a fixed order: "vip", "flag",
    "importance", then "kw:<word>" for each word of KEYWORDS it carries."""
    sender = ((message.get("from") or {}).get("emailAddress") or {}).get("address", "").lower()
    text = f"{message.get('bodyPreview') or ''} {message.get('subject') or ''}"
    out = []
    if sender and sender in vip_senders:
        out.append("vip")
    if (message.get("flag") or {}).get("flagStatus") == "flagged":
        out.append("flag")
    if message.get("importance") == "high":
        out.append("importance")
    low = text.lower()
    out += [f"kw:{k}" for k in KEYWORDS if k in low]
    return out


def fires(trigs, alert_mode: str) -> bool:
    """Whether a message with these triggers posts an alert in the mode."""
    if alert_mode == "off":
        return False
    if alert_mode == "people":
        return any(t in PEOPLE_TRIGGERS for t in trigs)
    return bool(trigs)


def reason(trigs) -> str:
    """Why the alert fired, in plain words: "from someone on your list, and
    you flagged it"; a keyword reads `it says "deadline"`."""
    parts = [REASONS[t] for t in trigs if t in REASONS]
    words = [t[3:] for t in trigs if t.startswith("kw:")]
    if words:
        parts.append("it says " + ", ".join(f'"{w}"' for w in words[:3]))
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + ", and " + parts[-1]


# ── the report ────────────────────────────────────────────────────────
# Read only. A row's outcome within a day of its alert, from the evidence the
# system keeps: the close the ledger recorded (closed_by: its signal names
# the user's own act), the owner's sent-mail index (a reply in the
# conversation), and the web chat (the owner wrote in the alert's thread).

DAY = timedelta(days=1)
OUTCOMES = ("answered", "chat", "archived", "closed_by_you", "closed_by_system", "closed_unrecorded",
            "sat")


def _connect(path: Path) -> sqlite3.Connection | None:
    """A read-only connection to a SQLite file, through the ledger's
    guarded open (in an owner process the file passes the owner checks
    first and is never created). None when it is missing."""
    if not Path(path).exists():
        return None
    try:
        import ledger
    except ModuleNotFoundError:
        from preprocessor import ledger
    conn = ledger.guarded_connect(path, read_only=True)
    conn.row_factory = sqlite3.Row
    return conn


def _ts(text) -> datetime | None:
    if not text:
        return None
    try:
        out = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


def row_triggers(row: dict) -> list[str]:
    """An alert's triggers: what the row recorded (metadata
    priority_alert.triggers), else read back from its notes ("Flags: VIP,
    urgent, flagged.") and its subject and preview. "urgent" with no word
    of the old list in the text was the sender's importance mark."""
    meta = row.get("metadata")
    meta = json.loads(meta) if isinstance(meta, str) and meta else (meta or {})
    kept = (meta.get("priority_alert") or {}).get("triggers") if isinstance(meta, dict) else None
    if isinstance(kept, list) and kept:
        return [str(t) for t in kept]
    notes = str(row.get("notes") or "")
    m = re.match(r"Flags: ([^.]*)\.", notes)
    flags = {f.strip() for f in (m.group(1) if m else "").split(",")}
    text = (str(row.get("description") or "").removeprefix("Priority email: ") + " "
            + notes[m.end() if m else 0:]).lower()
    out = []
    if "VIP" in flags:
        out.append("vip")
    if "flagged" in flags:
        out.append("flag")
    if "urgent" in flags:
        words = [k for k in KEYWORDS + FORMER_KEYWORDS if k in text]
        out += [f"kw:{k}" for k in words] if words else ["importance"]
    return out


def _signal_sets() -> dict:
    try:
        import closure
    except ModuleNotFoundError:
        from preprocessor import closure
    return {"answered": set(closure.REPLY_SIGNALS) | set(closure.LINKED_SIGNALS)
            | set(closure.MAIL_DONE_SIGNALS),
            "archived": set(closure.ARCHIVE_SIGNALS),
            "closed_by_you": set(closure.USER_SIGNALS)}


def outcome(row: dict, *, replies: list[datetime], chat: list[datetime], sets: dict) -> str:
    """What became of an alert's mail within a day of the alert: the
    user's own act first (answered, wrote in its chat thread, archived,
    closed by him), then a close the system made ("closed_unrecorded" when
    the row kept no route, as rows from before closed_by do), else "sat"."""
    start = _ts(row.get("created_at"))
    if start is None:
        return "sat"
    meta = row.get("metadata")
    meta = json.loads(meta) if isinstance(meta, str) and meta else (meta or {})
    by = meta.get("closed_by") if isinstance(meta, dict) else None
    by = by if isinstance(by, dict) else {}
    closed = _ts(by.get("at")) or _ts(row.get("closed_at"))
    in_day = closed is not None and closed - start <= DAY
    signal = str(by.get("signal") or "")
    if in_day and signal in sets["answered"] or any(start < t <= start + DAY for t in replies):
        return "answered"
    if any(start < t <= start + DAY for t in chat):
        return "chat"
    if in_day and signal in sets["archived"]:
        return "archived"
    if in_day and signal in sets["closed_by_you"]:
        return "closed_by_you"
    if in_day:
        return "closed_by_system" if signal else "closed_unrecorded"
    return "sat"


def _sent_times(path: Path) -> tuple[dict, str]:
    """{conversation id: [sent times]} from the owner's sent-mail index,
    and how far it reaches ("" when it cannot be read)."""
    conn = _connect(path)
    if conn is None:
        return {}, ""
    out: dict = {}
    try:
        for cid, at in conn.execute("SELECT conversation_id, sent_at FROM mail WHERE conversation_id != ''"):
            t = _ts(at)
            if t:
                out.setdefault(cid, []).append(t)
        row = conn.execute("SELECT MAX(sent_at) FROM mail").fetchone()
        return out, str(row[0] or "")[:10]
    except sqlite3.Error:
        return {}, ""
    finally:
        conn.close()


def _chat_times(store: Path, threads: dict) -> dict:
    """{conversation id: [times the owner wrote in its chat thread]}, for
    the conversations whose thread the item-threads record still names."""
    conn = _connect(store)
    if conn is None or not threads:
        return {}
    out: dict = {}
    try:
        for cid, (channel, thread) in threads.items():
            for (at,) in conn.execute("SELECT posted_at FROM messages WHERE channel=? AND thread_key=? "
                                      "AND author='owner' AND history=0", (channel, thread)):
                out.setdefault(cid, []).append(datetime.fromtimestamp(float(at), timezone.utc))
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _item_threads(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return {k: (str(v.get("channel")), str(v.get("thread"))) for k, v in doc.items()
            if isinstance(v, dict) and v.get("channel") and v.get("thread")} if isinstance(doc, dict) else {}


def report(*, ledger_db: Path, since: datetime, until: datetime | None = None,
           sent_db: Path | None = None, store: Path | None = None,
           threads_file: Path | None = None) -> dict:
    """The window's alerts by trigger and outcome: {"alerts", "since",
    "until", "sent_through", "triggers": {trigger: {"n", <outcome>: count}},
    "all": {"n", <outcome>: count}}. Counts only."""
    conn = _connect(ledger_db)
    if conn is None:
        raise FileNotFoundError(f"no ledger at {ledger_db}")
    until = until or datetime.now(timezone.utc)
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM ledger WHERE id LIKE 'priority-%' AND created_at >= ? AND created_at < ? "
            "ORDER BY created_at", (since.strftime("%Y-%m-%dT%H:%M:%SZ"), until.strftime("%Y-%m-%dT%H:%M:%SZ")))]
    finally:
        conn.close()
    sent, sent_through = _sent_times(sent_db) if sent_db else ({}, "")
    chat = _chat_times(store, _item_threads(threads_file)) if store and threads_file else {}
    sets = _signal_sets()
    blank = lambda: {"n": 0, **{o: 0 for o in OUTCOMES}}  # noqa: E731
    by_trigger: dict = {}
    total = blank()
    for row in rows:
        cid = str(row.get("conversation_id") or "")
        what = outcome(row, replies=sent.get(cid, []), chat=chat.get(cid, []), sets=sets)
        total["n"] += 1
        total[what] += 1
        for t in dict.fromkeys(row_triggers(row)) or ["unknown"]:
            cell = by_trigger.setdefault(t, blank())
            cell["n"] += 1
            cell[what] += 1
    return {"alerts": len(rows), "since": since.date().isoformat(), "until": until.date().isoformat(),
            "sent_through": sent_through, "triggers": by_trigger, "all": total}


def _useful(cell: dict) -> int:
    """The alerts whose mail the user answered, or wrote about in the
    alert's thread, within a day: the alert's precision counts these."""
    return cell["answered"] + cell["chat"]


def _pct(a: int, n: int) -> str:
    return f"{round(100 * a / n)}%" if n else "-"


def render(rep: dict) -> str:
    """The report as a Markdown table, the triggers by count, then all."""
    head = ("| Trigger | Alerts | Answered | Wrote in its thread | Of use (precision) "
            "| Archived or closed by you | Closed another way | Sat |")
    lines = [f"Priority alerts {rep['since']} to {rep['until']}: {rep['alerts']}, "
             "one ledger row each. Each column counts what happened to the mail within a day "
             "of its alert; an alert with two triggers counts under both.", "",
             head, "|---|---:|---:|---:|---:|---:|---:|---:|"]

    def line(name: str, c: dict) -> str:
        return (f"| {name} | {c['n']} | {c['answered']} | {c['chat']} "
                f"| {_useful(c)} ({_pct(_useful(c), c['n'])}) | {c['archived'] + c['closed_by_you']} "
                f"| {c['closed_by_system'] + c['closed_unrecorded']} | {c['sat']} |")

    names = {"vip": "From someone on the list", "flag": "Flagged by you",
             "importance": "Marked important by the sender", "unknown": "Not recorded"}
    for t, c in sorted(rep["triggers"].items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        name = names.get(t) or (f'Says "{t[3:]}"' if t.startswith("kw:") else t)
        lines.append(line(name, c))
    lines.append(line("**Every alert**", rep["all"]))
    if rep.get("sent_through"):
        lines += ["", f"Replies come from the closes the ledger recorded and from the sent-mail index, "
                      f"which reaches {rep['sent_through']}."]
    return "\n".join(lines)


def _paths() -> dict:
    try:
        import owner_trust
    except ModuleNotFoundError:
        from preprocessor import owner_trust
    private = owner_trust.private_dir()
    return {"ledger_db": owner_trust.ea_dir() / "state" / "obligations-ledger.db",
            "sent_db": private / "sent-index.db", "store": private / "webchat.sqlite",
            "threads_file": private / "item-threads.json"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="each trigger's alerts and what became of their mail")
    r.add_argument("--days", type=int, default=42, help="the window, back from now (default 42)")
    r.add_argument("--since", default="", help="the window's first day, YYYY-MM-DD (over --days)")
    r.add_argument("--json", action="store_true")
    sub.add_parser("mode", help="print the install's mode")
    a = ap.parse_args(argv)
    if a.cmd == "mode":
        print(mode())
        return 0
    now = datetime.now(timezone.utc)
    since = (datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc) if a.since
             else now - timedelta(days=a.days))
    try:
        rep = report(since=since, until=now, **_paths())
    except FileNotFoundError as e:
        print(f"priority_alerts: {e}", file=sys.stderr)
        return 1
    print(json.dumps(rep, indent=1, sort_keys=True) if a.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
