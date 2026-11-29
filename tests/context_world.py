"""One made-up world for the item context tests (tests/test_item_context.py,
tests/test_context_packs.py): a scratch ledger whose threads hold every
shape the owner's word takes today.

  conv-panel   his close in his own words, "no response"; then a
               scheduling row and a dropped-thread row with no copy of
               it, and a reply row that carries the copy
  conv-room    his No reply needed click (code's words, no words of his);
               a task on the thread carries the copy
  conv-budget  his close, reopened by hand; a task that carried the copy
               before the reopen
  conv-tour    a close with no words and no note: the only text is the
               assistant's last action; a deadline row with no copy
  conv-renew   his close, then new mail renewed the row; the row carries
               the copy
  conv-kept    an applicant thread kept on the machine: his close, and an
               open row with no copy
  conv-facts, conv-summary  open rows kept at facts and at summary
  conv-case    a review case's thread: his close, and the case's open row

Every name, address and line is invented. The clock is NOW."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import ledger  # noqa: E402

NOW = datetime(2026, 3, 10, 15, 0, tzinfo=timezone.utc)
NOW_TS = "2026-03-10T15:00:00Z"
TODAY = date(2026, 3, 10)
REPLY_CARD_NOTE = "No reply needed: the owner's click on the Replies card"

CASE = {"id": "case-k", "case_kind": "review", "name": "Referee report",
        "parts": [{"id": "p1", "name": "Referee report", "state": "accepted",
                   "ledger_id": "task-k1", "conversation_id": "conv-case"}]}


def _brief(conv: str, subject: str, sender: str, ask: str, latest: str, *,
           kept: str = "") -> dict:
    out = {"conversation_id": conv, "subject": subject, "ask": ask, "state": "needs-reply",
           "scheduling": "none", "needs_reply": True, "latest": latest, "last_inbound": latest,
           "people": [{"name": sender.split("@")[0].replace(".", " ").title(), "role": "asker"}],
           "messages": [{"id": f"m-{conv}", "own": False, "from": sender, "received": latest,
                         "gist": f"{ask} (the local model's reading)"}]}
    if kept:
        out["kept_level"] = kept
    return out


def _row(conn, rid: str, typ: str, status: str, desc: str, conv: str, sender: str, created: str, *,
         closed: str = "", last_action: str = "", notes: str = "", meta: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO ledger (id, type, status, description, from_email, from_name, "
        "source_message_id, conversation_id, date_identified, last_action, notes, metadata, "
        "created_at, updated_at, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, typ, status, desc, sender, sender.split("@")[0].replace(".", " ").title(),
         f"m-{conv}", conv, created, last_action, notes, json.dumps(meta or {}, sort_keys=True),
         created, closed or created, closed or None))


def _event(conn, ts: str, rid: str, kind: str, *, signal: str = "", actor: str = "cli:cli",
           evidence: dict | None = None, note: str = "") -> None:
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor, evidence, note) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (ts, rid, kind, "decisive" if kind == "close" else "", signal, actor,
                  json.dumps(evidence) if evidence else "", note))


def _carry(conn, rid: str) -> None:
    """The copy as the creation paths make it today (ledger.carry_owner_decisions)."""
    real = closure._now
    closure._now = lambda: NOW_TS
    try:
        ledger._carry_owner_decisions(conn, rid)
    finally:
        closure._now = real


def build(path: Path) -> Path:
    """The world's ledger at `path`."""
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)

    # conv-panel: his words, "no response".
    p = ("conv-panel", "Panel invitation", "robin.vale@example.org")
    _row(conn, "response-panel1", "response_needed", "completed", "Needs response: Panel invitation",
         p[0], p[2], "2026-03-02T09:00:00Z", closed="2026-03-04T16:00:00Z",
         last_action="not joining, per the owner")
    _event(conn, "2026-03-04T16:00:00Z", "response-panel1", "close", signal="user_stated",
           evidence={"quote": "Not joining the panel. No response please."},
           note="not joining, per the owner")
    brief = {"thread_brief": _brief(p[0], p[1], p[2], "Join the review panel in April.",
                                    "2026-03-06T08:00:00Z")}
    _row(conn, "sched-panel2", "scheduling", "open", "Scheduling request: Panel invitation", p[0], p[2],
         "2026-03-06T08:30:00Z", notes="Asks for a call to plan the panel.", meta=brief)
    _row(conn, "thread-panel3", "follow_up", "open", "Dropped thread: Panel invitation", p[0], p[2],
         "2026-03-06T08:40:00Z", notes="The thread went quiet.", meta=brief)
    _row(conn, "response-panel4", "response_needed", "open", "Needs response: Panel invitation", p[0],
         p[2], "2026-03-06T08:50:00Z", notes="Asks again whether he joins.", meta=brief)
    _carry(conn, "response-panel4")

    # conv-room: his No reply needed click; code's words.
    r = ("conv-room", "Seminar room", "lee.park@example.org")
    _row(conn, "response-room1", "response_needed", "completed", "Needs response: Seminar room", r[0],
         r[2], "2026-03-03T09:00:00Z", closed="2026-03-05T14:00:00Z", last_action=REPLY_CARD_NOTE)
    _event(conn, "2026-03-05T14:00:00Z", "response-room1", "close", signal="user_handled",
           note=REPLY_CARD_NOTE)
    _row(conn, "task-room2", "task", "open", "Book the seminar room", r[0], r[2],
         "2026-03-06T10:00:00Z", notes="Room for the spring seminar.",
         meta={"thread_brief": _brief(r[0], r[1], r[2], "Book room 210.", "2026-03-06T09:00:00Z")})
    _carry(conn, "task-room2")

    # conv-budget: his close, reopened by hand after a task carried the copy.
    b = ("conv-budget", "Budget question", "ari.moss@example.org")
    _row(conn, "response-budget1", "response_needed", "completed", "Needs response: Budget question",
         b[0], b[2], "2026-03-01T09:00:00Z", closed="2026-03-02T10:00:00Z",
         last_action="handled by phone, per the owner")
    _event(conn, "2026-03-02T10:00:00Z", "response-budget1", "close", signal="user_stated",
           evidence={"quote": "Handled it by phone."}, note="handled by phone, per the owner")
    _row(conn, "task-budget2", "task", "open", "Send the budget table", b[0], b[2],
         "2026-03-03T08:00:00Z", notes="The table for the spring budget.",
         meta={"thread_brief": _brief(b[0], b[1], b[2], "Send the table.", "2026-03-03T07:00:00Z")})
    _carry(conn, "task-budget2")
    _event(conn, "2026-03-07T09:00:00Z", "response-budget1", "reopen", signal="user_stated",
           evidence={"closed_by": {"signal": "user_stated"}}, note="handled by phone, per the owner")
    conn.execute("UPDATE ledger SET status = 'open', closed_at = NULL, updated_at = ? WHERE id = ?",
                 ("2026-03-07T09:00:00Z", "response-budget1"))

    # conv-tour: a close with no words and no note; the assistant's text.
    t = ("conv-tour", "Lab tour", "noor.hale@example.org")
    _row(conn, "task-tour1", "task", "completed", "Arrange the lab tour", t[0], t[2],
         "2026-02-25T09:00:00Z", closed="2026-03-01T12:00:00Z",
         last_action="Sent the tour times to the group")
    _event(conn, "2026-03-01T12:00:00Z", "task-tour1", "close", signal="user_stated")
    _row(conn, "deadline-tour2", "deadline", "open", "Due 2026-03-12: Lab tour headcount", t[0], t[2],
         "2026-03-08T09:00:00Z", notes="Headcount for the tour.",
         meta={"thread_brief": _brief(t[0], t[1], t[2], "Send the headcount.", "2026-03-08T08:00:00Z")})

    # conv-renew: his close, then new mail renewed the row.
    n = ("conv-renew", "Survey request", "kai.lund@example.org")
    _row(conn, "response-renew1", "response_needed", "open", "Needs response: Survey request", n[0],
         n[2], "2026-02-09T09:00:00Z", last_action="renewed on new mail",
         meta={"thread_brief": _brief(n[0], n[1], n[2], "Fill in the survey.", "2026-03-08T07:00:00Z")})
    _event(conn, "2026-02-10T09:00:00Z", "response-renew1", "close", signal="user_stated",
           evidence={"quote": "Not interested, ignore it."}, note="not interested, per the owner")
    _event(conn, "2026-03-08T07:00:00Z", "response-renew1", "renew", signal="user_stated",
           actor="intake", note="not interested, per the owner")
    _carry(conn, "response-renew1")

    # conv-kept: an applicant thread kept on the machine.
    k = ("conv-kept", "Applicant question", "jo.brandt@example.org")
    kept = {"kept_level": "Kept on your machine"}
    _row(conn, "response-kept0", "response_needed", "completed", "Needs response: Applicant question",
         k[0], k[2], "2026-03-01T09:00:00Z", closed="2026-03-03T09:00:00Z",
         last_action="no reply, per the owner", meta=kept)
    _event(conn, "2026-03-03T09:00:00Z", "response-kept0", "close", signal="user_stated",
           evidence={"quote": "No reply, I will call them."}, note="no reply, per the owner")
    _row(conn, "response-kept1", "response_needed", "open", "Needs response: Applicant question", k[0],
         k[2], "2026-03-08T09:00:00Z", notes="Asks about the deadline.",
         meta={**kept, "thread_brief": _brief(k[0], k[1], k[2], "Say when the deadline is.",
                                              "2026-03-08T08:00:00Z", kept="Kept on your machine")})
    for conv, level, rid in (("conv-facts", "Facts only", "response-facts1"),
                             ("conv-summary", "Summary", "response-summary1")):
        _row(conn, rid, "response_needed", "open", f"Needs response: {level} thread", conv,
             "sam.ito@example.org", "2026-03-08T09:00:00Z", notes="Asks for a date.",
             meta={"kept_level": level, "thread_brief": _brief(conv, f"{level} thread",
                                                               "sam.ito@example.org", "Give a date.",
                                                               "2026-03-08T08:00:00Z", kept=level)})

    # conv-case: a review case's thread.
    c = ("conv-case", "Referee request", "editor@example.org")
    _row(conn, "response-k0", "response_needed", "completed", "Needs response: Referee request", c[0],
         c[2], "2026-03-01T09:00:00Z", closed="2026-03-02T09:00:00Z",
         last_action="accepted, per the owner")
    _event(conn, "2026-03-02T09:00:00Z", "response-k0", "close", signal="user_stated",
           evidence={"quote": "Accepted, I will write the report."}, note="accepted, per the owner")
    _row(conn, "task-k1", "task", "open", "Write the referee report", c[0], c[2],
         "2026-03-02T09:30:00Z", notes="Report due in three weeks.",
         meta={"work_case": {"case": "case-k", "part": "p1"}})
    conn.commit()
    conn.close()
    return path


def open_rows(path: Path) -> list[dict]:
    """The open core rows as the preprocessor reads them (metadata merged)."""
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return [ledger._row_to_dict(r) for r in conn.execute(
            "SELECT * FROM ledger WHERE status NOT IN ('completed', 'closed') ORDER BY id")]
    finally:
        conn.close()
