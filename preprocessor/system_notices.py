#!/usr/bin/env python3
"""The system's own notices in the web chat, and when they stop counting
as unread (docs/webchat.md, System notices).

The owner's unread count means that someone or something wants him. A
notice the system posted for itself stops counting once nothing is left
to do about it: its thread's read mark moves up to the notice (later
messages in the thread stay unread). Nothing is deleted or hidden.

The kinds (`notice=` on chat_notify.post and chat_alerts.post_to_chat):

  priority       a priority alert about one message (chat_alerts): settled
                 once the user answered its conversation (the priority
                 check saw the reply: note_answered) or no ledger row on its
                 message is open any more (archived, closed)
  run:<job>      a scheduled run that could not do its work (run-agent.sh,
                 run-plugin.sh), posted only while the status light is not
                 running (it is an entry in the light's history otherwise):
                 settled once a later run of the same job ended cleanly
                 (the record of scheduled runs, last_ok)
  held           the posts quiet hours held, delivered as one (quiet_hours):
                 settled by age alone
  light:<kind>   an alert for the status light that posted because the
                 light was not running (chat_notify.post): a state kind
                 (chat_notify.LIGHT_STATE_KINDS) is settled once the light
                 runs, since it shows the same state; a notice kind (a
                 check the owner must read) is never settled here

Every kind but a light notice kind is settled after NOTICE_DAYS days too.

The record is an owner file, `system-notices.json` in the owner-private
directory, written only by owner processes (owner_trust); a record that
fails the owner checks counts as empty. Entries older than KEEP_DAYS fall
off. The bot settles from the status light's tick (status_light.Light.tick),
at most once every SETTLE_EVERY_S.

Notices from before the record have no entry. A one-time cleanup marks
the old ones read; it is a dry run unless told to apply:

    system_notices.py cleanup [--days N] [--apply]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    from . import owner_trust
except ImportError:  # run from preprocessor/
    import owner_trust

FILE = "system-notices.json"
NOTICE_DAYS = 3
KEEP_DAYS = 14
SETTLE_EVERY_S = 300
KINDS = ("priority", "run", "held", "light")
ENTRIES_MAX = 500
_LOCK = threading.Lock()
_LAST_TICK = {"at": 0.0}

# The notices from before the record, by the words they open with.
LEGACY = (
    ("priority", re.compile(r"New priority email")),
    ("run", re.compile(r"could not (?:be )?run|remote briefing failed|could not be archived|"
                       r"could not collect its data|nothing new since last run", re.IGNORECASE)),
    ("light", re.compile(r"EA SENTINEL")),
)


def path() -> Path:
    return owner_trust.private_dir() / FILE


def _load() -> dict:
    try:
        doc = json.loads(owner_trust.read_owner_file(path()))
    except (OSError, ValueError, owner_trust.OwnerTrustError):
        return {}
    return {str(k): v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


@contextlib.contextmanager
def _locked():
    """This process's lock, and the record's lock file across processes
    (a cron alert and the bot's tick may write at once)."""
    with _LOCK:
        fd = None
        try:
            import fcntl
            p = path()
            fd = os.open(str(p.with_name(p.name + ".lock")),
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except (ImportError, OSError):
            fd = None
        try:
            yield
        finally:
            if fd is not None:
                os.close(fd)


def _save(rows: dict, now: float) -> None:
    rows = {k: v for k, v in rows.items() if now - float(v.get("at") or 0) <= KEEP_DAYS * 86400}
    if len(rows) > ENTRIES_MAX:
        keep = sorted(rows, key=lambda k: -float(rows[k].get("at") or 0))[:ENTRIES_MAX]
        rows = {k: rows[k] for k in keep}
    p = path()
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner_trust.write_owner_file(p, json.dumps(rows, indent=1, sort_keys=True) + "\n", mode=0o600)


def _kind(notice: str) -> tuple[str, str]:
    kind, _, arg = str(notice or "").partition(":")
    return kind, arg


def record(channel: str, thread: str, notice: str, *, conversation_id: str = "",
           message_id: str = "", now: float | None = None) -> None:
    """Keep a notice the web chat now shows in `thread` of `channel`."""
    kind, _ = _kind(notice)
    if kind not in KINDS or not channel or not thread:
        return
    now = time.time() if now is None else now
    key = "|".join((channel, thread, notice, message_id))
    with _locked():
        rows = _load()
        rows[key] = {"channel": channel, "thread": thread, "notice": notice, "at": now,
                     "conversation_id": conversation_id, "message_id": message_id}
        _save(rows, now)


def note_answered(sent: list, *, now: float | None = None) -> int:
    """Mark the priority notices whose conversation the user wrote in after
    the alert (`sent`: Graph sent messages, conversationId and
    sentDateTime). The number marked."""
    latest: dict = {}
    for m in sent or []:
        cid = m.get("conversationId")
        at = _epoch(m.get("sentDateTime") or m.get("receivedDateTime"))
        if cid and at and at > latest.get(cid, 0):
            latest[cid] = at
    if not latest:
        return 0
    now = time.time() if now is None else now
    with _locked():
        rows = _load()
        marked = 0
        for row in rows.values():
            cid = row.get("conversation_id")
            if (row.get("notice") == "priority" and not row.get("settled") and not row.get("answered_at")
                    and cid in latest and latest[cid] > float(row.get("at") or 0)):
                row["answered_at"] = latest[cid]
                marked += 1
        if marked:
            _save(rows, now)
        return marked


def _epoch(text) -> float:
    if not text:
        return 0.0
    from datetime import datetime, timezone
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def _light_notice_kinds() -> tuple:
    try:
        import chat_notify
    except ImportError:
        from preprocessor import chat_notify
    return tuple(chat_notify.LIGHT_NOTICE_KINDS)


def ledger_handled(message_id: str) -> bool:
    """Every ledger row on the message is past open (closed, archived,
    snoozed, waiting on someone else): its priority row, by its id, and
    any other row whose source is the message. False with no row."""
    if not message_id:
        return False
    try:
        import ledger
    except ImportError:
        from preprocessor import ledger
    ids = set(ledger.entry_ids_for_message(message_id)) | {f"priority-{message_id[-12:]}"}
    rows = [e for e in (ledger.get_entry(i) for i in sorted(ids)) if e]
    return bool(rows) and all(str(e.get("status") or "") != "open" for e in rows)


def settle_reason(row: dict, *, now: float, runs: dict, light_running: bool,
                  handled=ledger_handled) -> str:
    """Why a notice no longer counts as unread, or "" while it still does."""
    kind, arg = _kind(row.get("notice"))
    at = float(row.get("at") or 0)
    if kind == "light" and arg in _light_notice_kinds():
        return ""
    if now - at >= NOTICE_DAYS * 86400:
        return "old"
    if kind == "priority":
        if row.get("answered_at"):
            return "answered"
        return "handled" if handled(str(row.get("message_id") or "")) else ""
    if kind == "run":
        entry = runs.get(arg) if isinstance(runs.get(arg), dict) else {}
        return "a later run worked" if float(entry.get("last_ok") or 0) > at else ""
    if kind == "light":
        return "on the light" if light_running else ""
    return ""


def _upto(store, channel: str, thread: str, at: float) -> int | None:
    """The seq of the newest of the bot's messages in the thread posted by
    `at`: the read mark moves there, so a later message stays unread."""
    seqs = [int(m["seq"]) for m in store.thread(channel, thread, 1000)
            if m.get("author") == "bot" and float(m.get("posted_at") or 0) <= at + 1]
    return max(seqs) if seqs else None


def _runs() -> dict:
    try:
        import scheduled_runs
    except ImportError:
        from preprocessor import scheduled_runs
    return scheduled_runs.load()


def settle(store, *, now: float | None = None, light_running: bool = False, runs: dict | None = None,
           handled=ledger_handled) -> list[tuple[dict, str]]:
    """Settle the recorded notices that no longer want the owner: in each
    thread, the oldest notices up to the first one still open, whose read
    mark then moves up to the newest of them. (row, reason) for each one
    settled."""
    now = time.time() if now is None else now
    if not any(not r.get("settled") for r in _load().values()):
        return []
    runs = _runs() if runs is None else runs
    out: list[tuple[dict, str]] = []
    with _locked():
        rows = _load()
        threads: dict = {}
        for key, row in rows.items():
            if not row.get("settled"):
                threads.setdefault((row.get("channel"), row.get("thread")), []).append((key, row))
        changed = False
        for (channel, thread), items in threads.items():
            upto_at, done = None, []
            for key, row in sorted(items, key=lambda kv: float(kv[1].get("at") or 0)):
                why = settle_reason(row, now=now, runs=runs, light_running=light_running, handled=handled)
                if not why:
                    break
                upto_at = float(row.get("at") or 0)
                done.append((key, row, why))
            if upto_at is None:
                continue
            seq = _upto(store, channel, thread, upto_at)
            if seq is not None:
                store.mark_thread_read(channel, thread, upto=seq)
            for key, row, why in done:
                row.update(settled=now, why=why)
                out.append((row, why))
            changed = True
        if changed:
            _save(rows, now)
    return out


def tick(store, *, now: float | None = None) -> list[tuple[dict, str]]:
    """The status light's call, at most once every SETTLE_EVERY_S: the
    light runs, so its state kinds are settled too. Never raises."""
    now = time.time() if now is None else now
    if now - _LAST_TICK["at"] < SETTLE_EVERY_S:
        return []
    _LAST_TICK["at"] = now
    try:
        return settle(store, now=now, light_running=True)
    except Exception as e:
        print(f"[notices] the settle did not run ({type(e).__name__})", file=sys.stderr)
        return []


# ── the one-time cleanup of notices from before the record ───────────

def legacy_kind(text: str) -> str:
    """The kind of a notice from before the record, by its words, or ""."""
    for kind, rx in LEGACY:
        if rx.search(text or ""):
            return kind
    return ""


def cleanup(store, channel: str, *, days: float = NOTICE_DAYS, now: float | None = None,
            apply: bool = False) -> dict:
    """The unread threads of `channel` that are a notice from before the
    record: opened by the bot with words of LEGACY, the owner never wrote
    in them, and their newest message is at least `days` old. With `apply`
    each is marked read. {"threads", "messages", "kinds": {kind: threads}}."""
    now = time.time() if now is None else now
    row = store.channel(channel) or {}
    out = {"threads": 0, "messages": 0, "kinds": {}}
    for key, n in sorted((row.get("unread_threads") or {}).items()):
        msgs = store.thread(channel, key, 1000)
        if not msgs or msgs[0].get("author") != "bot" or any(m.get("author") == "owner" for m in msgs):
            continue
        kind = legacy_kind(msgs[0].get("text") or "")
        if not kind or now - max(float(m.get("posted_at") or 0) for m in msgs) < days * 86400:
            continue
        out["threads"] += 1
        out["messages"] += int(n)
        out["kinds"][kind] = out["kinds"].get(kind, 0) + 1
        if apply:
            store.mark_thread_read(channel, key)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cleanup", help="mark old system notices read (a dry run without --apply)")
    c.add_argument("--days", type=float, default=NOTICE_DAYS,
                   help=f"only notices at least this many days old (default {NOTICE_DAYS})")
    c.add_argument("--apply", action="store_true", help="mark them read; without it nothing changes")
    a = ap.parse_args(argv)
    try:
        import chat_notify
    except ImportError:
        from preprocessor import chat_notify
    if chat_notify.frontend_name() != "web":
        print("system_notices: the chat is not the web chat; it keeps no unread count here.")
        return 0
    fe = chat_notify._web_sender()
    if fe is None:
        return 1
    out = cleanup(fe.store, fe.main_channel, days=a.days, apply=a.apply)
    kinds = ", ".join(f"{k} {n}" for k, n in sorted(out["kinds"].items())) or "none"
    verb = "Marked read" if a.apply else "Would mark read"
    print(f"{verb}: {out['threads']} old system notices ({out['messages']} unread messages) in the EA "
          f"channel; by kind: {kinds}.")
    if not a.apply and out["threads"]:
        print("Nothing changed. Run it again with --apply to mark them read.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
