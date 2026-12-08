"""One conversation in the EA channel per mail conversation, on the web chat.

Two posters open a thread in the EA channel about a mail item the owner
never asked about: the priority-email alert (chat_alerts,
notify_priority_emails, through chat_notify.post) and a hand-off from a
briefing (ea-chat-bot.py, _remote_escalation_tick). Each records here the
thread it opened under the mail's conversation id. The later one posts
into that thread instead of opening another (the bot runs a hand-off's
turn there with the thread as history), and an alert about a message the
thread already carries posts nothing.

Web chat only (chat_notify.frontend_name): Slack keeps one post per alert.
A thread older than KEEP_DAYS is not reused; the next post opens a new one
and takes its place. Only owner processes read or write the record, through
owner_trust; a record that fails the owner checks counts as none.

    {"<conversation id>": {"channel": "main", "thread": "t812", "at": 1790000000,
                           "messages": ["<message id>", ...], "rows": ["<ledger id>"]}}

Home keeps an item's one conversation here too (home_items.keep_conversation:
under its mail conversation id, `row:<id>` or `case:<id>`), with the ledger
rows the item stands for (`rows`). A turn in that thread is about that item,
so a draft it makes delivers those rows (item_drafts, item_of).
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

try:
    from . import owner_trust
except ImportError:  # run from preprocessor/
    import owner_trust

FILE = "item-threads.json"
KEEP_DAYS = 14
MESSAGES_MAX = 20
_LOCK = threading.Lock()


def path() -> Path:
    return owner_trust.private_dir() / FILE


def on() -> bool:
    """True on the web chat, where a post can join a thread by its key."""
    try:
        try:
            import chat_notify
        except ImportError:
            from preprocessor import chat_notify
        return chat_notify.frontend_name() == "web"
    except Exception:
        return False


def _load() -> dict:
    try:
        doc = json.loads(owner_trust.read_owner_file(path()))
    except (OSError, ValueError, owner_trust.OwnerTrustError):
        return {}
    return {str(k): v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}


@contextlib.contextmanager
def _locked():
    """This process's lock, and the record's lock file across processes
    (the bot and a cron alert may write at once)."""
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


def find(conversation_id: str, *, now: float | None = None) -> dict | None:
    """{"channel", "thread", "messages"} of the conversation's thread, or
    None: none recorded, older than KEEP_DAYS, or the record unreadable."""
    if not conversation_id:
        return None
    row = _load().get(str(conversation_id))
    if not row or not row.get("channel") or not row.get("thread"):
        return None
    if (now or time.time()) - float(row.get("at") or 0) > KEEP_DAYS * 86400:
        return None
    return {"channel": str(row["channel"]), "thread": str(row["thread"]),
            "messages": [str(m) for m in row.get("messages") or []]}


def threads(*, now: float | None = None) -> dict:
    """{key: (channel, thread)} of every thread recorded and not older than
    KEEP_DAYS ({} when the record cannot be read): Home's one list reads it
    to know which conversation is an item's own."""
    now = now or time.time()
    return {k: (str(v["channel"]), str(v["thread"])) for k, v in _load().items()
            if v.get("channel") and v.get("thread") and now - float(v.get("at") or 0) <= KEEP_DAYS * 86400}


def carries(conversation_id: str, message_id: str) -> bool:
    """The conversation's thread already carries this message."""
    row = find(conversation_id)
    return bool(row and message_id and message_id in row["messages"])


def item_of(channel: str, thread: str, *, now: float | None = None) -> dict | None:
    """{"key", "rows"} of the item whose one conversation is `thread` in
    `channel` (the newest such record within KEEP_DAYS), or None. `rows` are
    the ledger rows recorded with it, else the row a `row:<id>` key names."""
    if not (channel and thread):
        return None
    now = now or time.time()
    best = None
    for k, v in _load().items():
        if str(v.get("channel")) != str(channel) or str(v.get("thread")) != str(thread):
            continue
        if now - float(v.get("at") or 0) > KEEP_DAYS * 86400:
            continue
        if best is None or float(v.get("at") or 0) > float(best[1].get("at") or 0):
            best = (k, v)
    if best is None:
        return None
    key, v = best
    rows = [str(r) for r in v.get("rows") or [] if r]
    if not rows and key.startswith("row:"):
        rows = [key[4:]]
    return {"key": key, "rows": rows}


def record(conversation_id: str, channel: str, thread: str, message_ids=(), *,
           now: float | None = None, rows=()) -> None:
    """Name `thread` in `channel` as the conversation's one thread and add
    the messages it now carries, and the ledger rows its item stands for
    (`rows`). Entries past KEEP_DAYS fall off."""
    if not (conversation_id and channel and thread):
        return
    now = now or time.time()
    with _locked():
        entries = {k: v for k, v in _load().items()
                   if now - float(v.get("at") or 0) <= KEEP_DAYS * 86400}
        row = entries.get(conversation_id) or {}
        same = row.get("thread") == thread
        msgs = list(row.get("messages") or []) if same else []
        msgs += [m for m in message_ids if m and m not in msgs]
        held = [str(r) for r in row.get("rows") or [] if r] if same else []
        held += [str(r) for r in rows if r and str(r) not in held]
        entries[conversation_id] = {"channel": channel, "thread": thread, "at": now,
                                    "messages": msgs[-MESSAGES_MAX:], **({"rows": held} if held else {})}
        p = path()
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        owner_trust.write_owner_file(p, json.dumps(entries, indent=1, sort_keys=True) + "\n",
                                     mode=0o600)
