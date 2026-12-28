#!/usr/bin/env python3
"""How each draft ends, by who asked for it: counted in code, read-only,
with counts only. No name, address, subject or mail text leaves this
module; a draft is named by nothing.

A draft nobody asked for is one a run made on its own (draft_gate.gated_run):
a scheduled lane's (`cron-...`: the morning and afternoon briefing runs, the
morning sweep's picks and the reply queue's) or the proactive scheduler's
(`proactive-...`). A draft the owner asked for came from a chat turn: his
message, a card he pressed, Draft it on Home or on the Replies card.

What it reads, as the owner (each source is optional; a missing one leaves
its column unknown):

  the card registry   chat-cards.json: each Send card, its draft and
                      conversation, when it was posted, live or retired
  the send record     draft-sends.jsonl (send_record.py): each send, by
                      path, and how far its words moved from the draft
  the web chat store  webchat.sqlite: each Send card's settled line
                      ("Sent.", "Send cancelled. ..."), which also names the
                      ways a draft is dropped
  the draft journal   draft-events.jsonl (draft_events.py): the run that
                      made each draft and the rows it names
  the briefing runs   remote-llm/briefings.jsonl: per run, the drafts its
                      plan made and the ones its reply queue made
  the ledger          the row a draft answers: its kind, its sender and
                      the thread record (the mail privacy layer's state,
                      whether it asks for a reply, a meeting)
  the sent index      sent-index.db: whether the owner wrote to the sender
                      before (first contact)
  the VIP list        config/vip_senders.txt

A draft's outcome:

  sent     a send line in the send record, or a settled line that says it
           went: the Send button, the mail program, "Done: I sent it"
  dropped  the card was cancelled, the draft was deleted in the mail
           program, Handled or No reply needed was pressed; or every card
           of the draft is retired with no send recorded, once the send
           record runs
  open     a card of the draft is still live
  unknown  none of the above can be read

A revised card hands its draft to the next card; the draft's outcome is its
last card's. A draft that never had a Send card is not counted.

Blind spots: a draft cancelled on its card and sent later from the mail
program counts as dropped (its card no longer watches the draft). A Claude
lane run keeps no record of which drafts its reply queue step made: they
count as the morning sweep's. A run record from before the briefing runs
named their drafts gives counts only; a run that made both kinds counts
its drafts as "sweep or queue".

CLI (as the owner):
    draft_outcomes.py report [--weeks 6] [--json]
        The drafts made in the last N ISO weeks by source and outcome; the
        ones nobody asked for by ledger type, sender, contact, age, ask,
        record kind and meeting, the asked-for ones beside them; draft_gate
        rule 7's categories; then how often and how much the owner edits a
        draft before sending.
    draft_outcomes.py line [--json]
        Last week's drafts nobody asked for, as the line Home's first
        visit of a week shows under the closing line (closure_scorecard).
    draft_outcomes.py backtest [--weeks 6] [--json]
        draft_gate rule 7 replayed on the weeks' drafts nobody asked for:
        the drafts it would not have made, of them the dropped ones (saved
        work) and the sent ones (lost help), and the ones still made.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    import draft_gate as _gate
    import send_record as _send_record
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import draft_gate as _gate
    from preprocessor import send_record as _send_record

DEFAULT_WEEKS = 6
CARDS_FILE = "chat-cards.json"
WEB_STORE = "webchat.sqlite"
RUNS_FILE = "briefings.jsonl"
SENT_INDEX = "sent-index.db"
# A send to the sender less than this long before a draft is the reply it
# made, not an earlier contact.
CONTACT_SLACK = timedelta(hours=1)

SOURCES = ("sweep", "queue", "sweep_or_queue", "proactive", "asked", "unattributed")
SOURCE_WORDS = {"sweep": "morning sweep", "queue": "reply queue",
                "sweep_or_queue": "sweep or queue (one run made both)",
                "proactive": "proactive scheduler", "asked": "asked for",
                "unattributed": "no run on record"}
UNASKED = ("sweep", "queue", "sweep_or_queue", "proactive")
OUTCOMES = ("sent", "dropped", "open", "unknown")
DROP_KINDS = ("cancelled", "deleted", "handled")
# A settled Send card's line, after its emoji, and what it says happened.
# The words are the bot's own (ea-chat-bot.py), oldest wordings included.
LINE_KINDS = (("Sent from ", "mail_program"), ("Sent.", "button"), ("Marked as sent", "told"),
              ("Done. You sent it", "told"), ("Revised.", "revised"), ("Deleted in ", "deleted"),
              ("This draft was deleted", "deleted"), ("Send cancelled", "cancelled"),
              ("Handled.", "handled"), ("No reply needed", "handled"),
              ("You answered this in ", "handled"), ("A reply already went out in this thread", "handled"))
DIMENSIONS = (("type", "ledger type"), ("sender", "sender"), ("vip", "VIP sender"),
              ("contact", "contact"), ("age", "age of the thread when drafted"),
              ("ask", "the mail asks for a reply"), ("record", "record kind (mail privacy layer)"),
              ("kind", "meeting or reply"))


# ── reading ──────────────────────────────────────────────────────────

def _private() -> Path:
    import owner_trust
    return owner_trust.private_dir()


def _owner_json(path: Path):
    import owner_trust
    try:
        return json.loads(owner_trust.read_owner_file(path))
    except (OSError, ValueError, owner_trust.OwnerTrustError):
        return None


def line_kind(line: str) -> str:
    """What a settled Send card's line says (LINE_KINDS), or ''."""
    text = re.sub(r"^\s*(?::[\w+-]+:\s*)+", "", str(line or "")).lstrip("* ")
    return next((kind for start, kind in LINE_KINDS if text.startswith(start)), "")


def load_cards(registry: Path | None = None, store: Path | None = None) -> list[dict]:
    """Every Send card in the registry: {"draft_id", "conversation_id",
    "posted_at" (epoch), "status", "line"}, `line` the web chat's settled
    line where its store has one."""
    data = _owner_json(registry or _private() / CARDS_FILE)
    if not isinstance(data, dict):
        return []
    lines: dict = {}
    path = store or _private() / WEB_STORE
    if Path(path).is_file():
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                for ch, mid, text in conn.execute(
                        "SELECT channel, id, text FROM messages WHERE kind='status' AND text IS NOT NULL"):
                    lines[(ch, mid)] = text
            finally:
                conn.close()
        except sqlite3.Error:
            lines = {}
    out = []
    for row in data.values():
        if not isinstance(row, dict) or row.get("kind") != "send":
            continue
        value = next((a.get("value") for a in (row.get("actions") or {}).values()
                      if isinstance(a, dict) and isinstance(a.get("value"), dict)
                      and a["value"].get("draft_id")), None)
        if not value:
            continue
        text = lines.get((row.get("channel"), row.get("msg_id"))) or ""
        out.append({"draft_id": str(value["draft_id"]),
                    "conversation_id": str(value.get("conversation_id") or ""),
                    "posted_at": float(row.get("posted_at") or row.get("created") or 0),
                    "status": str(row.get("status") or ""),
                    "line": text.strip().splitlines()[0] if text.strip() else ""})
    return out


def load_journal() -> list[dict]:
    try:
        import draft_events
    except ModuleNotFoundError:
        from preprocessor import draft_events
    return draft_events.read_since(0)


def _remote_store(name: str) -> list[dict] | None:
    """The JSON lines of one file in the remote model's owner-private store
    (remote_llm.store_dir), read as they are: None when it is absent. No
    directory is made."""
    try:
        import remote_llm
        path = _private() / remote_llm.STORE_DIRNAME / name
        if not path.is_file():
            return None
        out = []
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out
    except Exception:
        return None


def load_runs() -> list[dict]:
    return [r for r in _remote_store(RUNS_FILE) or () if not r.get("dry_run")]


def load_rows(conn: sqlite3.Connection | None = None) -> list[dict]:
    """The ledger's rows with what this report reads of them."""
    try:
        import ledger as _ledger
    except ModuleNotFoundError:
        from preprocessor import ledger as _ledger
    own = conn is None
    conn = conn or _ledger.guarded_connect(_ledger.DB_PATH, read_only=True)
    try:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        out = []
        for r in cur.execute("SELECT id, type, from_email, conversation_id, created_at, metadata "
                             "FROM ledger"):
            try:
                meta = json.loads(r["metadata"] or "{}")
            except ValueError:
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            out.append({"id": r["id"], "type": r["type"] or "", "from_email": r["from_email"] or "",
                        "conversation_id": r["conversation_id"] or "", "created_at": r["created_at"] or "",
                        "thread_brief": meta.get("thread_brief") if isinstance(meta.get("thread_brief"), dict)
                        else {}, "reply_queue": meta.get("reply_queue")
                        if isinstance(meta.get("reply_queue"), dict) else {}})
        return out
    finally:
        if own:
            conn.close()


def load_sent_to(path: Path | None = None) -> dict | None:
    """{address: [sent_at, ...]} from the sent index; None without one."""
    p = path or _private() / SENT_INDEX
    if not Path(p).is_file():
        return None
    out: dict = {}
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            for recipients, at in conn.execute("SELECT recipients, sent_at FROM mail"):
                try:
                    people = json.loads(recipients or "[]")
                except ValueError:
                    continue
                for a in people if isinstance(people, list) else ():
                    addr = a.get("address") if isinstance(a, dict) else a
                    if addr:
                        out.setdefault(str(addr).strip().lower(), []).append(str(at or ""))
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return out


def load_vips() -> set[str]:
    try:
        import preprocess
        return set(preprocess.load_vip_senders())
    except Exception:
        return set()


# ── one record per draft ─────────────────────────────────────────────

def _parse(ts) -> datetime | None:
    if isinstance(ts, (int, float)):
        return datetime.fromtimestamp(float(ts), timezone.utc) if ts else None
    try:
        dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def week_of(day: date) -> str:
    y, w, _ = day.isocalendar()
    return f"{y}-W{w:02d}"


def _run_kinds(runs) -> dict:
    """run id -> how its drafts split: {"plan": ids, "queue": ids} when the
    run named them, else {"queue_n", "total"}."""
    out = {}
    for r in runs or ():
        rid = r.get("run_id")
        if not rid:
            continue
        ids = r.get("draft_ids") if isinstance(r.get("draft_ids"), dict) else None
        if ids:
            out[rid] = {"plan": set(ids.get("plan") or ()), "queue": set(ids.get("queue") or ())}
        else:
            out[rid] = {"queue_n": int((r.get("backlog") or {}).get("drafted") or 0),
                        "total": int(r.get("drafts") or 0)}
    return out


def source_of(run_id: str, draft_id: str, runs: dict) -> str:
    """Which lane made a draft (SOURCES), from the run that made it."""
    if not run_id:
        return "unattributed"
    if _gate.proactive_run(run_id):
        return "proactive"
    if not _gate.autonomous_run(run_id):
        return "asked"
    rec = runs.get(run_id)
    if rec is None:
        return "sweep"          # a Claude lane run: it keeps no record
    if "plan" in rec:
        return "queue" if draft_id in rec["queue"] else "sweep"
    if not rec["queue_n"]:
        return "sweep"
    return "queue" if rec["queue_n"] >= rec["total"] else "sweep_or_queue"


def outcome_of(cards: list[dict], sent_path: str, record_since: float | None) -> tuple[str, str]:
    """(outcome, how) for one draft from its cards (oldest first) and its
    send line's path ('' when none)."""
    if sent_path:
        return "sent", sent_path
    settled = [(c, line_kind(c.get("line"))) for c in cards]
    last = next(((c, k) for c, k in reversed(settled) if k != "revised"), None)
    if last and last[1]:
        kind = last[1]
        if kind in _send_record.PATHS:
            return "sent", kind
        if kind in DROP_KINDS:
            return "dropped", kind
    if any(c.get("status") == "live" for c in cards):
        return "open", "live"
    newest = max(float(c.get("posted_at") or 0) for c in cards)
    if record_since is not None and newest >= record_since:
        return "dropped", "retired"
    return "unknown", ""


def _age_band(days: float | None, ladder: dict) -> str:
    if days is None:
        return "unknown"
    if days < ladder["draft"]:
        return f"under {ladder['draft']} day{'s' if ladder['draft'] != 1 else ''}"
    if days < ladder["name"]:
        return f"{ladder['draft']} to {ladder['name'] - 1} days"
    if days < ladder["ask"]:
        return f"{ladder['name']} to {ladder['ask'] - 1} days"
    return f"{ladder['ask']} days or more"


def _reply_types() -> frozenset:
    """The ledger types a reply delivers (their traits, never names)."""
    try:
        import ledger as _ledger
    except ModuleNotFoundError:
        from preprocessor import ledger as _ledger
    return _ledger.types_with("reply_shaped") | _ledger.types_with("closes_on_reply")


def _pick_row(ids: list[str], conv: str, by_id: dict, by_conv: dict) -> dict | None:
    """The row a draft answers: one it names, else a reply row on its
    conversation, else any row there."""
    for i in ids:
        if i in by_id:
            return by_id[i]
    rows = by_conv.get(conv) or []
    replies = _reply_types()
    return next((r for r in rows if r.get("type") in replies), rows[0] if rows else None)


def collect(*, cards, sends=(), journal=(), runs=(), rows=(), sent_to=None, vips=frozenset(),
            zone=None, ladder=None) -> list[dict]:
    """One record per draft that had a Send card: when it was made, its
    week, source, outcome and the categories the report counts by (the
    sender and the kind are draft_gate rule 7's, unasked_category). Pure
    but for that rule's read of the institution's domains: every source
    comes in as data."""
    zone = zone or timezone.utc
    ladder = ladder or {"draft": 1, "name": 3, "ask": 5}
    sent_paths = {}
    starts = []
    for s in sends or ():
        if isinstance(s, dict) and s.get("card"):
            sent_paths[str(s["card"])] = str(s.get("path") or "other")
            at = _parse(s.get("sent_at"))
            if at:
                starts.append(at.timestamp())
    record_since = min(starts) if starts else None
    try:
        import draft_events
    except ModuleNotFoundError:
        from preprocessor import draft_events
    made, ids_of = {}, {}
    for e in journal or ():
        did = e.get("draft_id") if isinstance(e, dict) else None
        if not did:
            continue
        lids = draft_events.parse_ledger_ids(e.get("ledger_ids") or ())
        if lids:
            ids_of.setdefault(did, [])
            ids_of[did] += [x for x in lids if x not in ids_of[did]]
        if e.get("action") == "created" and did not in made:
            made[did] = (str(e.get("run_id") or ""), _parse(e.get("ts")))
    run_map = _run_kinds(runs)
    by_id = {r["id"]: r for r in rows or () if r.get("id")}
    by_conv: dict = {}
    for r in rows or ():
        if r.get("conversation_id"):
            by_conv.setdefault(r["conversation_id"], []).append(r)
    by_draft: dict = {}
    for c in sorted(cards or (), key=lambda c: float(c.get("posted_at") or 0)):
        by_draft.setdefault(c["draft_id"], []).append(c)
    vips = {v.lower() for v in vips or ()}
    out = []
    for did, cs in by_draft.items():
        run_id, at = made.get(did, ("", None))
        at = at or _parse(cs[0].get("posted_at"))
        if at is None:
            continue
        src = source_of(run_id, did, run_map)
        outcome, how = outcome_of(cs, sent_paths.get(_send_record.card_id(did), ""), record_since)
        row = _pick_row(ids_of.get(did, []), cs[0].get("conversation_id") or "", by_id, by_conv)
        brief = (row or {}).get("thread_brief") or {}
        addr = str((row or {}).get("from_email") or "").strip().lower()
        inbound = _parse(brief.get("last_inbound")) or _parse(((row or {}).get("reply_queue") or {})
                                                               .get("inbound"))
        age = (at - inbound).total_seconds() / 86400 if inbound and inbound <= at else None
        if sent_to is None or not addr:
            contact = "unknown"
        else:
            before = [t for t in (_parse(x) for x in sent_to.get(addr, ())) if t and t < at - CONTACT_SLACK]
            contact = "known" if before else "first contact"
        try:
            import ledger as _ledger
            kind_of = _ledger.canonical_type(row["type"]) if row else "no row"
        except Exception:
            kind_of = (row or {}).get("type") or "no row"
        sender, kind = _gate.unasked_category(row) if row else ("unknown", "unknown")
        out.append({
            "week": week_of(at.astimezone(zone).date()), "made_at": at.isoformat(),
            "source": src, "unasked": src in UNASKED if src != "unattributed" else None,
            "outcome": outcome, "how": how, "cards": len(cs),
            "type": kind_of or "no row",
            "sender": sender,
            "vip": ("VIP" if addr in vips or addr.split("@")[-1] in vips else "not VIP") if addr else "unknown",
            "contact": contact,
            "age": _age_band(age, ladder),
            "ask": ("asks for a reply" if brief.get("needs_reply") and brief.get("ask") else "no ask")
            if brief else "unknown",
            "record": str(brief.get("state") or "none") if brief else "unknown",
            "kind": kind,
            "category": f"{sender} {kind}",
        })
    return out


# ── counting ─────────────────────────────────────────────────────────

def _tally(recs) -> dict:
    t = {o: 0 for o in OUTCOMES}
    for r in recs:
        t[r["outcome"]] += 1
    t["drafts"] = sum(t[o] for o in OUTCOMES)
    settled = t["sent"] + t["dropped"]
    t["drop_rate"] = round(t["dropped"] / settled, 3) if settled else None
    return t


def in_weeks(recs, labels) -> list[dict]:
    keep = set(labels)
    return [r for r in recs if r["week"] in keep]


def report(recs) -> dict:
    """The counts: by source, then the drafts nobody asked for by each
    dimension, with the asked-for drafts beside them."""
    unasked = [r for r in recs if r["unasked"] is True]
    asked = [r for r in recs if r["unasked"] is False]
    by_source = {s: _tally([r for r in recs if r["source"] == s]) for s in SOURCES}
    dims = {}
    for key, _words in DIMENSIONS:
        values = sorted({r[key] for r in recs if r["unasked"] is not None})
        dims[key] = {v: {"unasked": _tally([r for r in unasked if r[key] == v]),
                         "asked": _tally([r for r in asked if r[key] == v])} for v in values}
    return {"drafts": len(recs), "unasked": _tally(unasked), "asked": _tally(asked),
            "by_source": by_source, "by": dims, "rule": rule(unasked),
            "weeks": sorted({r["week"] for r in recs})}


def _cat(words: str) -> tuple:
    return tuple(words.split(" ", 1))


def rule(unasked) -> dict:
    """draft_gate rule 7 against the drafts nobody asked for: each
    category's counts, the categories its thresholds pick on these drafts
    (`picked`) and the ones it holds now (`held`, UNASKED_HELD)."""
    cats = {c: _tally([r for r in unasked if r["category"] == c])
            for c in sorted({r["category"] for r in unasked})}
    picked = _gate.unasked_picks({_cat(c): (t["dropped"], t["sent"] + t["dropped"])
                                  for c, t in cats.items()})
    return {"categories": cats, "picked": sorted(" ".join(p) for p in picked),
            "held": sorted(" ".join(h) for h in _gate.UNASKED_HELD),
            "drop_over": _gate.UNASKED_DROP_OVER, "min_settled": _gate.UNASKED_MIN_SETTLED}


# ── the backtest ─────────────────────────────────────────────────────

# The sources rule 7 holds: a scheduled lane's runs (draft_gate.autonomous_run),
# not the proactive scheduler's.
HELD_SOURCES = ("sweep", "queue", "sweep_or_queue")


def held_now(r: dict, held=None) -> bool:
    """Would rule 7 have kept this draft from being made? Its source is a
    scheduled lane's and its category is held. The category is read from
    the row as it stands now, as the thread stood when it was drafted."""
    held = _gate.UNASKED_HELD if held is None else held
    return r["source"] in HELD_SOURCES and _cat(r["category"]) in held


def backtest(recs, held=None) -> dict:
    """Rule 7 replayed on the drafts nobody asked for: the ones it would
    not have made (`held`: the dropped ones are saved work, the sent ones
    lost help) and the ones it would still make (`made`), each by
    outcome, and by source."""
    unasked = [r for r in recs if r["unasked"] is True]
    out_ = [r for r in unasked if held_now(r, held)]
    kept = [r for r in unasked if not held_now(r, held)]
    total = _tally(unasked)
    return {"all": total, "held": _tally(out_), "made": _tally(kept),
            "by_source": {s: {"held": _tally([r for r in out_ if r["source"] == s]),
                              "made": _tally([r for r in kept if r["source"] == s])}
                          for s in UNASKED},
            "weeks": sorted({r["week"] for r in recs})}


def render_backtest(bt: dict) -> str:
    weeks = bt["weeks"]
    span = f"{weeks[0]} to {weeks[-1]}" if weeks else "no weeks"
    a, h, m = bt["all"], bt["held"], bt["made"]

    def share(n, of):
        return f"{n} of {of} ({round(100 * n / of)}%)" if of else f"{n} of {of}"
    lines = [f"Rule 7 replayed on the drafts nobody asked for, made {span}:", "",
             f"  {'':<28} {'drafts':>6} {'sent':>5} {'dropped':>8} {'open':>5} {'unknown':>8}  {'drop':>5}",
             _row("all", a, 28), _row("not made (rule 7 holds it)", h, 28),
             _row("made as before", m, 28), "",
             f"  Not made: {h['drafts']}. Saved work (he dropped it): {h['dropped']}. "
             f"Lost help (he sent it): {h['sent']}.",
             f"  Of the drops, {share(h['dropped'], a['dropped'])} are not made; of the sends, "
             f"{share(h['sent'], a['sent'])}.",
             f"  The drafts still made: {m['dropped']} dropped of {m['sent'] + m['dropped']} settled "
             f"({_pct(m['drop_rate'])}), against {_pct(a['drop_rate'])} before."]
    for s in UNASKED:
        cell = bt["by_source"][s]
        if cell["held"]["drafts"] or cell["made"]["drafts"]:
            lines.append(f"  {SOURCE_WORDS[s]}: {cell['held']['drafts']} not made "
                         f"({cell['held']['dropped']} dropped, {cell['held']['sent']} sent), "
                         f"{cell['made']['drafts']} made.")
    return "\n".join(lines)


# ── the weekly line ──────────────────────────────────────────────────

def week_count(recs, label: str) -> dict:
    """The drafts nobody asked for made in ISO week `label`: {"week",
    "made", "sent", "dropped", "open", "unknown", "drop_rate"}."""
    t = _tally([r for r in recs if r["unasked"] is True and r["week"] == label])
    return {"week": label, "made": t["drafts"], "sent": t["sent"], "dropped": t["dropped"],
            "open": t["open"], "unknown": t["unknown"], "drop_rate": t["drop_rate"]}


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def sentence(w: dict) -> str:
    """One plain line for a week's count, or "" when no draft nobody asked
    for was made: "Last week Tacitus made 5 drafts you did not ask for. You
    sent 3 and dropped 2." The assistant's name is the brand's."""
    n = int(w.get("made") or 0)
    if not n:
        return ""
    try:
        import brand
    except ModuleNotFoundError:
        from preprocessor import brand
    text = f"Last week {brand.assistant()} made {_n(n, 'draft')} you did not ask for."
    did = [f"{verb} {int(w.get(key) or 0)}" for verb, key in (("sent", "sent"), ("dropped", "dropped"))
           if w.get(key)]
    if did:
        text += " You " + " and ".join(did) + "."
    if w.get("open"):
        text += f" {int(w['open'])} still {'waits' if int(w['open']) == 1 else 'wait'}."
    return text


def week_line(*, today: date | None = None, zone=None) -> dict:
    """The line for the ISO week before today's (week_count, with "line"),
    read live from the cards, the send record, the draft journal and the
    briefing runs; no ledger read."""
    zone = zone or _zone()
    today = today or datetime.now(zone).date()
    label = week_of(today - timedelta(days=7))
    recs = collect(cards=load_cards(), sends=_send_record.load(), journal=load_journal(),
                   runs=load_runs(), zone=zone)
    w = week_count(recs, label)
    return dict(w, line=sentence(w))


# ── edits before sending ─────────────────────────────────────────────

def edits(lines, ab=None) -> dict:
    """How often and how much the owner edits a draft before it goes: from
    the send record (every path), and from the drafting A/B's Send-button
    record (`ab`, draft_ab's outcomes) when given."""
    sends = [r for r in lines or () if isinstance(r, dict) and r.get("card")]
    ats = sorted(t for t in (_parse(r.get("sent_at")) for r in sends) if t)
    measured = [r for r in sends if isinstance(r.get("edited"), bool)]
    edited = [r for r in measured if r["edited"]]
    changed = [(r.get("words_added") or 0) + (r.get("words_removed") or 0) for r in edited]
    out = {"sends": len(sends), "first": ats[0].isoformat() if ats else None,
           "last": ats[-1].isoformat() if ats else None,
           "days": (ats[-1] - ats[0]).days + 1 if ats else 0,
           "paths": {p: sum(1 for r in sends if r.get("path") == p) for p in _send_record.PATHS},
           "measured": len(measured), "edited": len(edited),
           "edited_by_path": {p: [sum(1 for r in edited if r.get("path") == p),
                                  sum(1 for r in measured if r.get("path") == p)]
                              for p in _send_record.PATHS},
           "median_words_changed": statistics.median(changed) if changed else None,
           "median_similarity": statistics.median(r["similarity"] for r in edited
                                                  if isinstance(r.get("similarity"), (int, float)))
           if edited else None}
    if ab is not None:
        sent = [r for r in ab if isinstance(r, dict) and r.get("outcome") == "sent"
                and isinstance(r.get("edit_ratio"), (int, float))]
        moved = [r for r in sent if not r.get("unchanged")]
        abts = sorted(t for t in (_parse(r.get("ts")) for r in sent) if t)
        out["button_ab"] = {
            "sends": len(sent), "unchanged": len(sent) - len(moved),
            "changed_after_revision": sum(1 for r in moved if (r.get("revisions") or 0) > 0),
            "changed_without_revision": sum(1 for r in moved if not (r.get("revisions") or 0)),
            "median_edit_ratio": statistics.median(r["edit_ratio"] for r in moved) if moved else None,
            "first": abts[0].isoformat() if abts else None, "last": abts[-1].isoformat() if abts else None}
    return out


def load_ab() -> list[dict] | None:
    try:
        import draft_ab
    except Exception:
        return None
    return _remote_store(draft_ab.OUTCOMES)


# ── rendering ────────────────────────────────────────────────────────

def _pct(rate) -> str:
    return "-" if rate is None else f"{round(rate * 100)}%"


def _row(label: str, t: dict, width: int) -> str:
    return (f"  {label:<{width}} {t['drafts']:>6} {t['sent']:>5} {t['dropped']:>8} {t['open']:>5} "
            f"{t['unknown']:>8}  {_pct(t['drop_rate']):>5}")


def render(rep: dict, ed: dict | None = None) -> str:
    weeks = rep["weeks"]
    span = f"{weeks[0]} to {weeks[-1]}" if weeks else "no weeks"
    width = max(len(w) for w in SOURCE_WORDS.values())
    out = [f"Drafts with a Send card, made {span}: {rep['drafts']}.",
           "",
           f"  {'source':<{width}} {'drafts':>6} {'sent':>5} {'dropped':>8} {'open':>5} {'unknown':>8}  "
           f"{'drop':>5}"]
    out += [_row(SOURCE_WORDS[s], rep["by_source"][s], width) for s in SOURCES]
    out.append(_row("nobody asked for (all)", rep["unasked"], width))
    out.append("")
    out.append("  drop: dropped of sent and dropped.")
    for key, words in DIMENSIONS:
        table = rep["by"].get(key) or {}
        if not table:
            continue
        w = max([len(str(v)) for v in table] + [len(words)])
        out += ["", f"Nobody asked for, by {words} (asked for beside it):",
                f"  {words:<{w}} {'drafts':>6} {'sent':>5} {'dropped':>8} {'drop':>5}   "
                f"{'asked':>6} {'drop':>5}"]
        for v, cell in sorted(table.items(), key=lambda kv: (-kv[1]["unasked"]["drafts"], str(kv[0]))):
            u, a = cell["unasked"], cell["asked"]
            out.append(f"  {str(v):<{w}} {u['drafts']:>6} {u['sent']:>5} {u['dropped']:>8} "
                       f"{_pct(u['drop_rate']):>5}   {a['drafts']:>6} {_pct(a['drop_rate']):>5}")
    r = rep.get("rule")
    if r and r["categories"]:
        w = max(len(c) for c in r["categories"])
        out += ["", f"Rule 7 (draft_gate): a category is held when more than "
                    f"{round(r['drop_over'] * 100)}% of its drafts nobody asked for were dropped, "
                    f"over {r['min_settled']} settled at least.",
                f"  {'category':<{w}} {'drafts':>6} {'sent':>5} {'dropped':>8} {'drop':>5}  held now"]
        for c, t in r["categories"].items():
            out.append(f"  {c:<{w}} {t['drafts']:>6} {t['sent']:>5} {t['dropped']:>8} "
                       f"{_pct(t['drop_rate']):>5}  {'yes' if c in r['held'] else 'no'}")
        same = r["picked"] == r["held"]
        out.append(f"  The thresholds pick: {', '.join(r['picked']) or 'none'}. Held now: "
                   f"{', '.join(r['held']) or 'none'}." + ("" if same else " They differ: move "
                                                           "UNASKED_HELD in draft_gate.py when the "
                                                           "counts hold."))
    if ed is not None:
        out += ["", render_edits(ed)]
    return "\n".join(out)


def render_edits(ed: dict) -> str:
    if not ed["sends"]:
        lines = ["Edits before sending: the send record holds no send yet."]
    else:
        lines = [f"Edits before sending (the send record, {ed['first'][:10]} to {ed['last'][:10]}, "
                 f"{ed['days']} day{'s' if ed['days'] != 1 else ''}): {ed['sends']} sends "
                 f"(Send button {ed['paths']['button']}, mail program {ed['paths']['mail_program']}, "
                 f"told {ed['paths']['told']}).",
                 f"  Measured (both texts known): {ed['measured']}. Edited before sending: {ed['edited']}"
                 + "".join(f"; {p} {e} of {m}" for p, (e, m) in ed["edited_by_path"].items() if m) + "."]
        if ed["edited"]:
            lines.append(f"  Median edit: {ed['median_words_changed']:g} words changed, "
                         f"similarity {ed['median_similarity']:.2f}.")
        if ed["days"] < 14 or ed["measured"] < 30:
            lines.append(f"  Thin: {ed['days']} day{'s' if ed['days'] != 1 else ''} and {ed['measured']} "
                         "measured sends. Read it as a first look, not a rate.")
    ab = ed.get("button_ab")
    if ab and ab["sends"]:
        lines.append(f"Send button path only (the drafting A/B record, {str(ab['first'])[:10]} to "
                     f"{str(ab['last'])[:10]}): {ab['sends']} sends; {ab['unchanged']} went as drafted; "
                     f"{ab['changed_after_revision']} changed after the assistant revised the draft; "
                     f"{ab['changed_without_revision']} changed with no revision on record.")
    return "\n".join(lines)


# ── CLI ──────────────────────────────────────────────────────────────

def _zone():
    try:
        import user_tz
    except ModuleNotFoundError:
        from preprocessor import user_tz
    return user_tz.zone()


def gather(*, zone=None) -> list[dict]:
    """Every source read live, joined (collect)."""
    try:
        import ledger as _ledger
        ladder = _ledger.reply_ladder()
    except Exception:
        ladder = None
    return collect(cards=load_cards(), sends=_send_record.load(), journal=load_journal(),
                   runs=load_runs(), rows=load_rows(), sent_to=load_sent_to(), vips=load_vips(),
                   zone=zone, ladder=ladder)


def last_weeks(today: date, n: int) -> list[str]:
    monday = today - timedelta(days=today.weekday())
    return [week_of(monday - timedelta(days=7 * k)) for k in range(max(1, n) - 1, -1, -1)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="How each draft ends, by who asked for it (counts only)",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    rep = sub.add_parser("report", help="drafts by source and outcome, and edits before sending",
                         allow_abbrev=False)
    rep.add_argument("--weeks", type=int, default=DEFAULT_WEEKS)
    rep.add_argument("--json", action="store_true")
    ln = sub.add_parser("line", help="last week's line for the drafts nobody asked for",
                        allow_abbrev=False)
    ln.add_argument("--json", action="store_true")
    bt = sub.add_parser("backtest", help="draft_gate rule 7 replayed on the weeks' unasked drafts",
                        allow_abbrev=False)
    bt.add_argument("--weeks", type=int, default=DEFAULT_WEEKS)
    bt.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    zone = _zone()
    if args.cmd == "line":
        got = week_line(zone=zone)
        print(json.dumps(got, indent=2) if args.json else (got["line"] or "No draft nobody asked for last week."))
        return 0
    labels = last_weeks(datetime.now(zone).date(), args.weeks)
    recs = in_weeks(gather(zone=zone), labels)
    if args.cmd == "backtest":
        got = backtest(recs)
        print(json.dumps(got, indent=2) if args.json else render_backtest(got))
        return 0
    got = report(recs)
    ed = edits(_send_record.load(), load_ab())
    if args.json:
        print(json.dumps({"report": got, "edits": ed}, indent=2, default=list))
    else:
        print(render(got, ed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
