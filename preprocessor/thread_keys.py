#!/usr/bin/env python3
"""The mail ids beside a ledger row: the provider's own ids and the RFC
ids the sender wrote (docs/macos-native-accounts.md, "The row key").

A ledger row knows its thread by the provider's id (`conversation_id`,
`gmail_thread_id`). This module keeps, in the ledger database's
`thread_keys` table (ledger.THREAD_KEYS_SCHEMA), one line per row and
message it was lodged from:

    what the provider said      provider, account, mailbox, message_id,
                                thread_id, message_date
    what the sender wrote       rfc_message_id, rfc_root_id, rfc_references

A line holds no more than a hosted lane may read of the message. The
sender on a line is the one intake gave with the message: the row's, or,
for a row reopened on a newer message, that message's. fill never writes
one. For a message kept on the machine (keep level `local`) fill records
the provider's conversation id and date alone, in state `kept`: no RFC
id, no folder and no sender.

Nothing joins on it. No closure signal, no intake dedupe and no draft path
reads this table; `compare` below measures what a join would do, `check`
asks the mailbox where each row's message is now, and both print counts.

The rule a later reader keeps: a Message-ID is a hint, never proof
-----------------------------------------------------------------

A Message-ID and a References header are text in the mail, chosen by
whoever sent it. A mail can carry an id another mail already has, and can
name any thread in its References. So an RFC id means something only
together with a fact the sender does not control: the mailbox the message
was found in (provider, account, folder) and the provider's own id for it,
both read from the provider at record time, by the provider's id and never
by a search for the Message-ID. A line holds both halves, and `usable`
below is the one test: the provider answered for the id the row holds, in
a named mailbox, and no other message of that account is recorded with
the same Message-ID. Two messages with one Message-ID are `ambiguous`:
no rule picks one.

The table is in the ledger database, which the resident writes as it
writes the row's own `conversation_id`. A reader that acts on a line reads
the provider again and requires it to agree; the line alone decides
nothing.

From a line to a message: resolve
---------------------------------

`resolve` asks the mail client for the messages that carry the line's
Message-ID (find_rfc_message, any folder) and answers one of:

    same        one message, under the ids the row holds
    moved       one message, under another id: the answer has the
                provider's own message id and conversation id
    not found   no message; or one whose sender or date is not the line's
    ambiguous   several messages carry the Message-ID, or the provider did
                not show them all

Several are one message only when their sender, date, size and
conversation all agree; with the size unknown they are not. The ids in an
answer come from the provider, never from the line. It writes nothing, and
an error of the provider is raised, never an answer.

How a line is made
------------------

1. ledger.lodge notes a `pending` line for a row that names a message: a
   local write in the row's own transaction, no mail read. A failure
   leaves the row as it is.
2. fill() reads each pending line's message once, by the provider's id,
   through the mail client's get_message_fields (accounts.py, the reader
   contract), and writes what came back. Intake calls it after its rows
   are written (preprocess.update_ledger_from_analysis), a few lines a
   run, each read held to the run's time limit. It never raises. A
   provider that is down, throttling or slow ends the run and counts
   against no line; a read that fails for the line's own reason leaves it
   pending for the next run, three times at most.
3. `backfill` notes lines for rows lodged before the table existed and
   fills them, a bounded number a run. Only a person runs it: no deploy
   step, cron or hook calls it. `--retry-failed` reads failed lines again.

States: pending (noted, not read), recorded (the provider answered and the
mail has a Message-ID), no-id (the mail has none), kept (the message is
kept on the machine), gone (the provider does not have the id), unbound
(the provider answered with another id), failed (three reads failed).

Commands (JSON on stdout, counts only: never an id, an address or a
subject):

    thread_keys.py status
    thread_keys.py backfill [--limit 50] [--days 30] [--retry-failed]
    thread_keys.py compare [--db PATH] [--days N]
    thread_keys.py check [--limit 200] [--days 30]

`check` is read-only: for every open row and every row closed in the last
--days days it resolves the row's line and compares the answer with the
ids the row holds. It asks for one line at a time, --limit lines at most
(CHECK_MAX the ceiling). A line costs one request on Outlook, two when
several messages carry its Message-ID; on Gmail one search and one read
for each message found, FIND_TOP at most; a request the client tries
again counts once here. It stops at the first sign that the provider
cannot answer (provider_down) and when its time is spent.
"""
from __future__ import annotations

import argparse
import inspect
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402

# The fields one read asks for. `id`, `conversationId` and `parentFolderId`
# are the provider's own; the rest is the mail's. The sender, the
# recipients, the subject and the text are read for the keep check alone
# and never written.
FIELDS = ("id", "conversationId", "parentFolderId", "from", "receivedDateTime",
          "internetMessageId", "internetMessageHeaders",
          "toRecipients", "ccRecipients", "bccRecipients", "subject", "body")
# Lines intake fills in one run, and the seconds it may spend on them.
FILL_PER_RUN = 8
FILL_SECONDS = 20.0
# Reads of one line before it is marked failed.
MAX_TRIES = 3
BACKFILL_DEFAULT = 50
BACKFILL_MAX = 500
# Lines one `check` asks the provider about, and the messages one search
# shows: a second one already makes a Message-ID ambiguous or a copy.
CHECK_DEFAULT = 200
CHECK_MAX = 1000
FIND_TOP = 3
# The seconds a run may spend for each line, and the most one line may.
SECONDS_PER_LINE = 3.0
LINE_SECONDS = 30.0
# A References chain is kept as its first id (the root) and its newest ids.
MAX_REFERENCES = 40
MAX_ID_CHARS = 512
STATES = ("pending", "recorded", "no-id", "kept", "gone", "unbound", "failed")
# What a line of a message kept on the machine may hold beside its state.
KEPT_COLUMNS = ("thread_id", "message_date")
_MSGID_RE = re.compile(r"<([^<>\s]+)>")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def bare(value) -> str:
    """A Message-ID without its angle brackets or surrounding space; "" for
    one too long to be an id."""
    out = str(value or "").strip().strip("<>").strip()
    return out if len(out) <= MAX_ID_CHARS and not re.search(r"\s", out) else ""


def _ids(value) -> list[str]:
    return [i for i in _MSGID_RE.findall(str(value or "")) if len(i) <= MAX_ID_CHARS]


def _header(msg: dict, name: str) -> str:
    for h in msg.get("internetMessageHeaders") or ():
        if isinstance(h, dict) and str(h.get("name") or "").lower() == name:
            return str(h.get("value") or "")
    return ""


def rfc_ids(msg: dict) -> dict:
    """{"message_id", "root", "references"} from one message read: the
    Message-ID, the thread's root (the first id in References, else
    In-Reply-To, else its own: RFC 5322 keeps the root first, as
    native_accounts.thread_root reads it) and the chain (References, then
    In-Reply-To when References lacks it), cut to its root and newest
    ids."""
    own = bare(msg.get("internetMessageId") or _header(msg, "message-id"))
    refs = list(dict.fromkeys(_ids(_header(msg, "references"))))
    for i in _ids(_header(msg, "in-reply-to")):
        if i not in refs:
            refs.append(i)
    refs = [r for r in refs if r != own]
    if len(refs) > MAX_REFERENCES:
        refs = refs[:1] + refs[-(MAX_REFERENCES - 1):]
    return {"message_id": own, "root": refs[0] if refs else own, "references": refs}


def line_from_message(asked_id: str, msg: dict, *, level: str = "full") -> dict:
    """The columns one read fills (pure). The provider's `id` must be the id
    asked for: an answer for another id binds nothing (`unbound`). The
    sender is never among them. At keep level `local` the line is `kept`
    and holds KEPT_COLUMNS alone: a sender noted on it is taken off."""
    got = str((msg or {}).get("id") or "")
    if not isinstance(msg, dict) or got != asked_id:
        return {"state": "unbound"}
    out = {"thread_id": str(msg.get("conversationId") or ""),
           "message_date": str(msg.get("receivedDateTime") or "")[:32]}
    if level == "local":
        return dict(out, state="kept", from_email="")
    ids = rfc_ids(msg)
    out.update({"mailbox": str(msg.get("parentFolderId") or ""),
                "rfc_message_id": ids["message_id"],
                "rfc_root_id": ids["root"] if ids["message_id"] else "",
                "rfc_references": json.dumps(ids["references"] if ids["message_id"] else []),
                "state": "recorded" if ids["message_id"] else "no-id"})
    return out


def _status_code(exc) -> int:
    """The HTTP status an error carries: `.response.status_code` (requests,
    the Gmail backend's NotFound) or `.resp.status` (the Google client)."""
    for holder, name in (("response", "status_code"), ("resp", "status")):
        try:
            code = int(getattr(getattr(exc, holder, None), name, 0) or 0)
        except (TypeError, ValueError):
            code = 0
        if code:
            return code
    return 0


def _chain(exc):
    seen = 0
    while exc is not None and seen < 5:
        yield exc
        exc = exc.__cause__ or exc.__context__
        seen += 1


def provider_down(exc) -> str:
    """Why an error says the provider cannot answer now, whatever the
    message asked for: its breaker is open, it throttles, it timed out or
    it failed on its own side. "" for an error of the one read."""
    for e in _chain(exc):
        name = type(e).__name__
        if name == "CircuitOpen":
            return "breaker open"
        code = _status_code(e)
        if code == 429 or name == "GraphThrottled":
            return "throttled"
        if code == 403 and "ratelimit" in str(e).replace(" ", "").lower():
            return "throttled"
        if code >= 500:
            return "service error"
        if isinstance(e, (TimeoutError, ConnectionError)) or name in (
                "Timeout", "ConnectTimeout", "ReadTimeout", "ConnectionError", "ServerNotFoundError"):
            return "no answer"
    return ""


# The statuses that say the provider has no message under this id: it is
# gone, or the row names something that is not a mail id.
NO_SUCH_MESSAGE = (400, 404)


def _read(client, message_id: str, deadline: float) -> dict:
    """One message through the client's get_message_fields, with the run's
    deadline (a time.monotonic() value) when the client takes one."""
    fn = client.get_message_fields
    try:
        takes = "deadline" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        takes = False
    if takes:
        return fn(message_id, list(FIELDS), deadline=deadline)
    return fn(message_id, list(FIELDS))


def keep_check():
    """level(entry_id, message) for one run: the keep level of a message
    just read, the strictest of the keep rules over the message itself
    (mail_privacy.keep_decision) and its records (keep_gate). Read once
    from the owner's store. Raises when the rules cannot be read; the
    function it returns raises when one message cannot be decided."""
    import admissions_filter
    import keep_gate
    import mail_privacy
    import privacy_rules
    cfg, index, ctx = keep_gate._records()

    def level(entry_id: str, msg: dict) -> str:
        _facts, dec = mail_privacy.keep_decision(msg, admissions_filter.whole_text(msg), cfg, ctx=ctx)
        item = {"id": entry_id, "message_id": str(msg.get("id") or ""),
                "conversation_id": str(msg.get("conversationId") or "")}
        found = keep_gate.levels([item], records=(cfg, index, ctx), strict=True)[entry_id]
        return privacy_rules.stricter(dec["level"], found)

    return level


def _open(db_path=None, *, read_only: bool = False) -> sqlite3.Connection:
    if db_path is None and not read_only:
        return ledger._get_db()
    conn = ledger.guarded_connect(db_path or ledger.DB_PATH, read_only=read_only)
    conn.row_factory = sqlite3.Row
    if not read_only:
        for sql in ledger.THREAD_KEYS_SCHEMA:
            conn.execute(sql)
    return conn


def _has_table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'thread_keys'"
                        ).fetchone() is not None


def _primary() -> tuple[str, str]:
    """(provider, account) of the mail client this process reads: "gmail"
    and its account, "macos" and "" for the mail on this Mac, else "graph"
    and ""."""
    try:
        import accounts
        backend = accounts.configured("mail")
        if backend == "gmail":
            return "gmail", accounts.account("mail")
        if backend == "macos":
            return "macos", ""
    except Exception:
        pass
    return "graph", ""


def note(entry_id: str, *, conn=None, db_path=None, via: str = "note", sender: str | None = None) -> bool:
    """A pending line for the message the row names now (a row reopened on
    a newer message names a new one). `sender` is that message's sender,
    the row's when omitted. Never raises."""
    own = conn is None
    try:
        db = _open(db_path) if own else conn
    except Exception:
        return False
    try:
        row = db.execute("SELECT source_message_id, conversation_id, gmail_thread_id, from_email "
                         "FROM ledger WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            return False
        keys = ("source_message_id", "conversation_id", "gmail_thread_id", "from_email")
        fields = dict(zip(keys, tuple(row)))
        if sender is not None:
            fields["from_email"] = sender
        ok = ledger.note_thread_key(db, entry_id, fields, via=via)
        if own:
            db.commit()
        return ok
    except Exception:
        return False
    finally:
        if own:
            db.close()


def fill(client, *, limit: int = FILL_PER_RUN, seconds: float = FILL_SECONDS, via: str = "",
         provider: str | None = None, account: str | None = None, db_path=None,
         clock=time.monotonic, keep=None) -> dict:
    """Read up to `limit` pending lines' messages through `client`
    (get_message_fields) and write what the provider said, as far as the
    message's keep level allows (`keep`: level(entry_id, message), default
    keep_check()). The newest lines first; only lines of this client's
    provider (`skipped` counts the others). Stops after `seconds`, which
    each read gets as its deadline; when the provider cannot answer now
    (provider_down), with no try counted; when the keep check cannot run;
    or at the first sign that this process cannot read mail at all (a
    PermissionError, a client with no get_message_fields). Never raises.
    Returns counts by outcome."""
    out = {"read": 0, "recorded": 0, "no-id": 0, "kept": 0, "gone": 0, "unbound": 0, "failed": 0,
           "retry": 0, "skipped": 0, "stopped": ""}
    try:
        if provider is None:
            provider, acct = _primary()
            account = acct if account is None else account
        account = str(account or "")
        limit = max(0, int(limit))
        db = _open(db_path)
    except Exception as e:
        out["stopped"] = f"not opened: {type(e).__name__}"
        return out
    try:
        if not limit or not _has_table(db):
            return out
        # A row of a second Gmail mailbox beside Outlook has no reader
        # here: the primary client would answer for another mailbox.
        out["skipped"] = _pending(db, provider, other=True)
        lines = db.execute(
            "SELECT entry_id, message_id, tries FROM thread_keys WHERE state = 'pending' "
            "AND provider IN ('', ?) ORDER BY noted_at DESC, entry_id LIMIT ?",
            (provider, limit)).fetchall()
        start = clock()
        for ln in lines:
            spent = clock() - start
            if spent > seconds:
                out["stopped"] = "time"
                break
            if keep is None:
                try:
                    keep = keep_check()
                except Exception as e:
                    out["stopped"] = f"keep check: {type(e).__name__}"
                    break
            mid = ln["message_id"]
            out["read"] += 1
            try:
                msg = _read(client, mid, time.monotonic() + max(0.0, seconds - spent))
            except (PermissionError, AttributeError) as e:
                out["read"] -= 1
                out["stopped"] = f"no reader: {type(e).__name__}"
                break
            except Exception as e:
                down = provider_down(e)
                if down:
                    out["read"] -= 1
                    out["stopped"] = f"provider: {down}"
                    break
                if _status_code(e) in NO_SUCH_MESSAGE:
                    got = {"state": "gone"}
                else:
                    tries = int(ln["tries"] or 0) + 1
                    got = {"state": "failed" if tries >= MAX_TRIES else "pending", "tries": tries}
            else:
                got = line_from_message(mid, msg)
                if got["state"] != "unbound":
                    try:
                        got = line_from_message(mid, msg, level=keep(ln["entry_id"], msg))
                    except Exception as e:
                        out["read"] -= 1
                        out["stopped"] = f"keep check: {type(e).__name__}"
                        break
            state = got["state"]
            out["retry" if state == "pending" else state] += 1
            if state != "pending":
                got.update(provider=provider, account=account, recorded_at=_now())
                if via:
                    got["via"] = via
            cols = sorted(got)
            db.execute(f"UPDATE thread_keys SET {', '.join(c + ' = ?' for c in cols)} "
                       "WHERE entry_id = ? AND message_id = ? AND state = 'pending'",
                       [got[c] for c in cols] + [ln["entry_id"], mid])
            db.commit()
    except Exception as e:
        out["stopped"] = f"error: {type(e).__name__}"
    finally:
        db.close()
    return out


def _pending(db, provider: str, *, other: bool = False) -> int:
    """Pending lines this provider's client reads, or with `other` the
    ones it does not."""
    return db.execute("SELECT COUNT(*) FROM thread_keys WHERE state = 'pending' AND provider "
                      + ("NOT IN" if other else "IN") + " ('', ?)", (provider,)).fetchone()[0]


def retry_failed(*, provider: str | None = None, db_path=None) -> int:
    """Failed lines of this provider set back to pending, with no try
    counted. Returns how many."""
    provider = provider or _primary()[0]
    db = _open(db_path)
    try:
        n = db.execute("UPDATE thread_keys SET state = 'pending', tries = 0 WHERE state = 'failed' "
                       "AND provider IN ('', ?)", (provider,)).rowcount
        db.commit()
        return n
    finally:
        db.close()


# The rows a backfill and a check look at: from mail, open or closed since
# a time (one parameter).
_LIVE_ROWS = ("COALESCE(l.source_message_id, '') != '' AND (l.status NOT IN ('completed', 'closed') "
              "OR COALESCE(l.closed_at, l.updated_at) >= ?)")


def _since(days: int, now: datetime | None) -> str:
    return ((now or datetime.now(timezone.utc)) - timedelta(days=max(0, days))
            ).strftime("%Y-%m-%dT%H:%M:%SZ")


def note_missing(*, days: int = 30, limit: int = BACKFILL_MAX, db_path=None,
                 now: datetime | None = None) -> int:
    """Pending lines for rows that name a message and have no line for it:
    every open row, and each row closed in the last `days` days; `limit`
    at most, the newest first. Returns how many were noted."""
    db = _open(db_path)
    try:
        rows = db.execute(
            "SELECT l.id, l.source_message_id, l.conversation_id, l.gmail_thread_id, l.from_email "
            f"FROM ledger l WHERE {_LIVE_ROWS} "
            "AND NOT EXISTS (SELECT 1 FROM thread_keys k WHERE k.entry_id = l.id "
            "AND k.message_id = l.source_message_id) ORDER BY l.created_at DESC LIMIT ?",
            (_since(days, now), max(0, int(limit)))).fetchall()
        n = sum(1 for r in rows if ledger.note_thread_key(db, r["id"], dict(r), via="backfill"))
        db.commit()
        return n
    finally:
        db.close()


def backfill(client, *, limit: int = BACKFILL_DEFAULT, days: int = 30, db_path=None,
             retry: bool = False, provider: str | None = None, account: str | None = None,
             keep=None) -> dict:
    """Note lines for rows that have none, then fill up to `limit` pending
    lines (BACKFILL_MAX at most a run); with `retry`, failed lines are read
    again. Run it again while `left` is above 0: `left` counts the pending
    lines this install's mail client reads, `other_provider` the pending
    lines of another mailbox, which no run here reads."""
    limit = max(1, min(int(limit), BACKFILL_MAX))
    if provider is None:
        provider, acct = _primary()
        account = acct if account is None else account
    again = retry_failed(provider=provider, db_path=db_path) if retry else 0
    noted = note_missing(days=days, limit=limit, db_path=db_path)
    got = fill(client, limit=limit, seconds=max(FILL_SECONDS, limit * SECONDS_PER_LINE), via="backfill",
               db_path=db_path, provider=provider, account=account, keep=keep)
    other = got.pop("skipped", 0)
    db = _open(db_path, read_only=True)
    try:
        left = _pending(db, provider)
    finally:
        db.close()
    return {"noted": noted, "retried": again, **got, "left": left, "other_provider": other}


def status(*, db_path=None) -> dict:
    """Counts: rows that name a message, rows with a line, lines by state."""
    db = _open(db_path, read_only=True)
    try:
        rows = db.execute("SELECT COUNT(*) FROM ledger WHERE COALESCE(source_message_id, '') != ''"
                          ).fetchone()[0]
        if not _has_table(db):
            return {"table": False, "rows_from_mail": rows, "rows_with_line": 0, "lines": {}}
        with_line = db.execute(
            "SELECT COUNT(*) FROM ledger l WHERE COALESCE(l.source_message_id, '') != '' AND EXISTS "
            "(SELECT 1 FROM thread_keys k WHERE k.entry_id = l.id AND k.message_id = l.source_message_id)"
        ).fetchone()[0]
        lines: dict[str, int] = {}
        for state, n in db.execute("SELECT state, COUNT(*) FROM thread_keys GROUP BY state"):
            lines[_state(state)] = lines.get(_state(state), 0) + n
        return {"table": True, "rows_from_mail": rows, "rows_with_line": with_line, "lines": lines}
    finally:
        db.close()


# ── compare: the provider's join against a join on the recorded chain ───

def _state(value) -> str:
    """A state this module writes, else "other": the table is the
    assistant's to write, so a command prints no state it finds there."""
    value = str(value or "pending")
    return value if value in STATES else "other"


def usable(line: dict, *, duplicates: frozenset = frozenset()) -> str:
    """"" when a line's RFC ids may be read as a hint for its row, else the
    reason they may not: the line is not recorded, the provider named no
    mailbox or no id for it, or another message of the same account is
    recorded with the same Message-ID."""
    state = _state(line.get("state"))
    if state != "recorded":
        return state
    if not line.get("rfc_message_id"):
        return "no-id"
    if not line.get("provider") or not line.get("mailbox") or not line.get("message_id"):
        return "unbound"
    if (line["provider"], line.get("account") or "", line["rfc_message_id"]) in duplicates:
        return "ambiguous"
    return ""


def _duplicates(lines) -> frozenset:
    """The (provider, account, Message-ID) keys recorded for more than one
    message. Two lines are one message when the provider gave both the same
    conversation and the same date: a message moved to another folder has
    a new provider id and is still itself, so a row that holds a line from
    before the move and one from after is not ambiguous."""
    seen: dict[tuple, set] = {}
    for ln in lines:
        if ln.get("state") == "recorded" and ln.get("rfc_message_id"):
            key = (ln.get("provider") or "", ln.get("account") or "", ln["rfc_message_id"])
            same = (ln.get("thread_id") or "", ln.get("message_date") or "")
            # A line with no conversation or no date is only itself.
            seen.setdefault(key, set()).add(same if all(same) else ("id", ln.get("message_id") or ""))
    return frozenset(k for k, v in seen.items() if len(v) > 1)


def _row_thread(row: dict) -> str:
    return str(row.get("conversation_id") or row.get("gmail_thread_id") or "").strip()


def _by_entry(lines) -> dict[str, list]:
    out: dict[str, list] = {}
    for ln in lines:
        out.setdefault(ln["entry_id"], []).append(ln)
    return out


def _line_of(row: dict, mine: list) -> dict | None:
    """The line of the message the row names now, among the row's lines
    `mine`; a row whose message id was healed after a move keeps the line
    of its thread."""
    thread = _row_thread(row)
    return next((ln for ln in mine if ln["message_id"] == row["source_message_id"]), None) or \
        next((ln for ln in sorted(mine, key=lambda x: x.get("noted_at") or "", reverse=True)
              if thread and ln.get("thread_id") == thread), None)


# ── resolve: from a line to the provider's own ids ──────────────────────

def _address(value) -> str:
    """The bare address, in lower case, of a message's `from` or of a
    line's sender."""
    if isinstance(value, dict):
        value = (value.get("emailAddress") or {}).get("address")
    return parseaddr(str(value or ""))[1].strip().lower()


def _instant(value) -> int | None:
    """An ISO 8601 time in seconds, or None when it names no instant."""
    try:
        dt = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(dt.timestamp()) if dt.tzinfo else None


def unresolvable(line: dict, *, duplicates: frozenset = frozenset()) -> str:
    """"" when a line has what `resolve` compares, else why it has not."""
    why = usable(line, duplicates=duplicates)
    if not why and not _address(line.get("from_email")):
        why = "no sender"
    if not why and _instant(line.get("message_date")) is None:
        why = "no date"
    return why


def _one_message(a: dict, b: dict) -> bool:
    """Whether two messages with one Message-ID are copies of one."""
    return (bool(a.get("size")) and a.get("size") == b.get("size")
            and bool(_address(a.get("from"))) and _address(a.get("from")) == _address(b.get("from"))
            and _instant(a.get("receivedDateTime")) is not None
            and _instant(a.get("receivedDateTime")) == _instant(b.get("receivedDateTime"))
            and a.get("conversationId") == b.get("conversationId"))


def resolve(client, line: dict, *, message_id: str | None = None, thread_id: str | None = None,
            duplicates: frozenset = frozenset(), deadline: float | None = None) -> dict:
    """Where the message of one line is now, asked of `client` (the
    docstring above names the answers): {"answer", "why", "asked",
    "message_id", "thread_id", "thread_changed"}. `message_id` and
    `thread_id` are the ids to compare with, those of the line when
    omitted. The answer holds ids only for `same` and `moved`. A line that
    is not usable, or names no sender or no date, is answered with no read
    (`asked` False). Raises what the client raises."""
    def answer(word, why="", *, asked=True, found=None):
        now = str((found or {}).get("conversationId") or "")
        return {"answer": word, "why": why, "asked": asked,
                "message_id": str((found or {}).get("id") or ""), "thread_id": now,
                "thread_changed": bool(found and held_thread and now != held_thread)}

    held = str(line.get("message_id") if message_id is None else message_id)
    held_thread = str((line.get("thread_id") if thread_id is None else thread_id) or "")
    why = unresolvable(line, duplicates=duplicates)
    if why:
        return answer("ambiguous" if why == "ambiguous" else "not found", why, asked=False)
    want = line["rfc_message_id"].casefold()
    found, more = client.find_rfc_message(line["rfc_message_id"], top=FIND_TOP, deadline=deadline)
    if more:
        return answer("ambiguous", "more than one read shows")
    found = [m for m in found if bare(m.get("internetMessageId")).casefold() == want]
    if not found:
        return answer("not found", "no message")
    if not all(_one_message(found[0], m) for m in found[1:]):
        return answer("ambiguous", "several messages")
    m = next((m for m in found if m.get("id") == held), None) or \
        min(found, key=lambda m: str(m.get("id") or ""))
    if not m.get("id") or not m.get("conversationId"):
        return answer("not found", "no provider id")
    if _address(m.get("from")) != _address(line["from_email"]):
        return answer("not found", "another sender")
    if _instant(m.get("receivedDateTime")) != _instant(line["message_date"]):
        return answer("not found", "another date")
    same = m["id"] == held and (not held_thread or m["conversationId"] == held_thread)
    return answer("same" if same else "moved", found=m)


def check(client, *, limit: int = CHECK_DEFAULT, days: int = 30, db_path=None,
          provider: str | None = None, account: str | None = None, now: datetime | None = None,
          clock=time.monotonic) -> dict:
    """Read-only, and counts only: where the messages of the ledger's live
    rows are now, against the ids the rows hold. `left_out` counts by
    reason the rows whose line cannot be asked about, `not_checked` the
    rows past the limit or after a stop. The rows made last come first."""
    if provider is None:
        provider, acct = _primary()
        account = acct if account is None else account
    limit = max(1, min(int(limit), CHECK_MAX))
    out = {"table": True, "rows": 0, "left_out": {}, "searched": 0, "same": 0, "moved": 0,
           "not_found": 0, "ambiguous": 0, "thread_changed": 0, "why": {}, "refused": 0,
           "not_checked": 0, "stopped": ""}
    db = _open(db_path, read_only=True)
    try:
        rows = [dict(r) for r in db.execute(
            "SELECT l.id, l.source_message_id, l.conversation_id, l.gmail_thread_id FROM ledger l "
            f"WHERE {_LIVE_ROWS} ORDER BY l.created_at DESC, l.id", (_since(days, now),))]
        out["rows"] = len(rows)
        if not _has_table(db):
            return dict(out, table=False)
        lines = [dict(r) for r in db.execute("SELECT * FROM thread_keys")]
    finally:
        db.close()
    dup, by_entry = _duplicates(lines), _by_entry(lines)
    start, seconds = clock(), max(FILL_SECONDS, limit * SECONDS_PER_LINE)

    def count(where: dict, why: str) -> None:
        where[why] = where.get(why, 0) + 1

    for r in rows:
        line = _line_of(r, by_entry.get(r["id"]) or [])
        why = "no line" if line is None else unresolvable(line, duplicates=dup)
        if not why and (line["provider"], line["account"] or "") != (provider, account or ""):
            why = "another mailbox"
        if why and why != "ambiguous":
            count(out["left_out"], why)
            continue
        left = seconds - (clock() - start)
        if not out["stopped"] and left <= 0:
            out["stopped"] = "time"
        if out["stopped"] or (not why and out["searched"] >= limit):
            out["not_checked"] += 1
            continue
        try:
            got = resolve(client, line, message_id=r["source_message_id"], thread_id=_row_thread(r),
                          duplicates=dup, deadline=time.monotonic() + min(left, LINE_SECONDS))
        except Exception as e:
            down = provider_down(e)
            if not down and _status_code(e) == 400:
                out["searched"] += 1
                out["refused"] += 1  # the provider refuses this one id
                continue
            out["stopped"] = f"provider: {down}" if down else f"error: {type(e).__name__}"
            out["not_checked"] += 1
            continue
        out["searched"] += got["asked"]
        out[got["answer"].replace(" ", "_")] += 1
        out["thread_changed"] += got["thread_changed"]
        if got["why"]:
            count(out["why"], got["why"])
    return out


# ── compare, the join ───────────────────────────────────────────────────

class _Sets:
    """Union-find over hashable keys."""

    def __init__(self):
        self.parent: dict = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


def _pairs(sizes) -> int:
    return sum(n * (n - 1) // 2 for n in sizes)


def _partition_counts(by_provider: dict, by_other: dict) -> dict:
    """Two groupings of the same rows, each {group key: set of rows}:
    how many provider threads the other join keeps whole, splits, and how
    many of its groups span several provider threads; then the same in rows
    and in pairs of rows."""
    other_of = {row: key for key, rows in by_other.items() for row in rows}
    provider_of = {row: key for key, rows in by_provider.items() for row in rows}
    identical = split = 0
    for rows in by_provider.values():
        groups = {other_of[r] for r in rows}
        if len(groups) > 1:
            split += 1
        elif by_other[next(iter(groups))] == rows:
            identical += 1
    merged = sum(1 for rows in by_other.values() if len({provider_of[r] for r in rows}) > 1)
    agree = sum(1 for r in provider_of if by_provider[provider_of[r]] == by_other[other_of[r]])
    both: dict[tuple, int] = {}
    for r in provider_of:
        key = (provider_of[r], other_of[r])
        both[key] = both.get(key, 0) + 1
    p_both = _pairs(both.values())
    return {"threads": len(by_other), "provider_threads_identical": identical,
            "provider_threads_split": split, "threads_merging_provider_threads": merged,
            "rows_same_partners": agree, "rows_different_partners": len(provider_of) - agree,
            "pairs_joined_by_both": p_both,
            "pairs_joined_by_provider_only": _pairs(len(v) for v in by_provider.values()) - p_both,
            "pairs_joined_by_this_only": _pairs(len(v) for v in by_other.values()) - p_both}


def compare(*, db_path=None, days: int | None = None, now: datetime | None = None) -> dict:
    """Read-only. For the ledger's rows from mail (those made in the last
    `days` days, or all), how a join on the recorded RFC ids would group
    them against today's join on the provider's thread id: once by the
    root (`rfc_root_id` equal) and once by the chain (any id shared between
    two rows' Message-ID and References). Rows are compared inside one
    mailbox account only. Counts, never an id."""
    db = _open(db_path, read_only=True)
    try:
        out = {"rows_from_mail": 0, "left_out": {}, "rows_compared": 0}
        if not _has_table(db):
            return dict(out, table=False)
        where, args = "COALESCE(source_message_id, '') != ''", []
        if days is not None:
            since = (now or datetime.now(timezone.utc)) - timedelta(days=max(0, days))
            where += " AND created_at >= ?"
            args.append(since.strftime("%Y-%m-%dT%H:%M:%SZ"))
        rows = [dict(r) for r in db.execute(
            f"SELECT id, source_message_id, conversation_id, gmail_thread_id FROM ledger WHERE {where}",
            args)]
        lines = [dict(r) for r in db.execute("SELECT * FROM thread_keys")]
    finally:
        db.close()
    dup = _duplicates(lines)
    by_entry = _by_entry(lines)
    left: dict[str, int] = {}
    kept = []
    moved = 0
    for r in rows:
        thread = _row_thread(r)
        line = _line_of(r, by_entry.get(r["id"]) or [])
        why = "no line" if line is None else usable(line, duplicates=dup)
        if not why and not thread:
            why = "no provider thread id on the row"
        if why:
            left[why] = left.get(why, 0) + 1
            continue
        if line.get("thread_id") and line["thread_id"] != thread:
            moved += 1
        kept.append((r["id"], (line["provider"], line.get("account") or ""), thread, line))
    by_provider: dict[tuple, set] = {}
    by_root: dict[tuple, set] = {}
    sets = _Sets()
    for rid, box, thread, line in kept:
        by_provider.setdefault((box, thread), set()).add(rid)
        by_root.setdefault((box, line.get("rfc_root_id") or line["rfc_message_id"]), set()).add(rid)
        own = (box, line["rfc_message_id"])
        sets.find(own)
        try:
            refs = json.loads(line.get("rfc_references") or "[]")
        except ValueError:
            refs = []
        for ref in refs if isinstance(refs, list) else []:
            sets.union(own, (box, str(ref)))
    by_chain: dict[tuple, set] = {}
    for rid, box, _thread, line in kept:
        by_chain.setdefault(sets.find((box, line["rfc_message_id"])), set()).add(rid)
    out.update(rows_from_mail=len(rows), left_out=dict(sorted(left.items())), rows_compared=len(kept),
               table=True, row_thread_differs_from_recorded=moved,
               provider={"threads": len(by_provider),
                         "threads_with_two_or_more_rows": sum(1 for v in by_provider.values() if len(v) > 1)},
               root_join=_partition_counts(by_provider, by_root),
               chain_join=_partition_counts(by_provider, by_chain))
    return out


# ── command line ────────────────────────────────────────────────────────

def _client():
    import accounts
    return accounts.mail()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The mail ids beside a ledger row. Counts only.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="rows from mail, rows with a line, lines by state")
    b = sub.add_parser("backfill", help="note and fill lines for rows lodged before the table "
                                        "existed; an owner process; a bounded number a run")
    b.add_argument("--limit", type=int, default=BACKFILL_DEFAULT,
                   help=f"lines to read this run (default {BACKFILL_DEFAULT}, at most {BACKFILL_MAX})")
    b.add_argument("--days", type=int, default=30,
                   help="closed rows as far back as this many days (default 30); open rows always")
    b.add_argument("--retry-failed", action="store_true",
                   help="read again the lines three failed reads left as failed")
    c = sub.add_parser("compare", help="read-only: the provider's join against a join on the "
                                       "recorded RFC ids")
    c.add_argument("--db", default=None, help="a ledger database to read (default: this install's)")
    c.add_argument("--days", type=int, default=None, help="rows made in the last N days (default: all)")
    k = sub.add_parser("check", help="read-only: where the messages of the live rows are now; an "
                                     "owner process; a bounded number of reads")
    k.add_argument("--limit", type=int, default=CHECK_DEFAULT,
                   help=f"lines to ask about (default {CHECK_DEFAULT}, at most {CHECK_MAX}); a line "
                        f"costs 1 or 2 requests on Outlook, at most {1 + FIND_TOP} on Gmail")
    k.add_argument("--days", type=int, default=30,
                   help="closed rows as far back as this many days (default 30); open rows always")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "status":
            out = status()
        elif args.cmd == "compare":
            out = compare(db_path=args.db, days=args.days)
        else:
            try:
                client = _client()
            except PermissionError:
                print(json.dumps({"status": "error", "message": f"{args.cmd} reads mail: run it as the "
                                  "owner, who holds the mail sign-in"}))
                return 2
            out = (check(client, limit=args.limit, days=args.days) if args.cmd == "check" else
                   backfill(client, limit=args.limit, days=args.days, retry=args.retry_failed))
    except ledger.UnsafeDatabase:
        print(json.dumps({"status": "error", "message": "an owner process opens only the install's "
                          "own ledger: leave --db out, or run compare --db as the assistant's account"}))
        return 1
    except (sqlite3.Error, OSError) as e:
        print(json.dumps({"status": "error", "message": f"the ledger could not be read "
                          f"({type(e).__name__}): set EA_DIR to the install's data folder, as the "
                          "owner's timer line for run-agent.sh does"}))
        return 1
    print(json.dumps({"status": "ok", **out}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
