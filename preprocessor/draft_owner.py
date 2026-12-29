#!/usr/bin/env python3
"""The owner's edit of a draft, kept owner-side, and which writes may
replace a body he edited.

When the owner saves a draft in a Send card's Edit window (the bot sets
draft_capture.OWNER_EDIT_ENV on that one child), the draft verb records
here, in the owner-private directory (FILE), that he edited that draft:
when, its thread, its mail system, and the words around each dash he
typed. His text itself is not kept here. The record is written in an
owner process whether or not the work record (item_work.py) is on, since
what it protects must not depend on that switch. It lives as long as a
capture does (draft_capture.RETENTION_DAYS) and goes with the draft
(drop).

Once a draft has such a record, no lane replaces its body. check() is what
every verb that writes a body over an existing draft asks first
(graph_actions update-draft and create-reply's reuse, gmail_client
update-draft):

  ''      the write goes ahead: the draft has no record, or this is his
          own edit again, or the bot's dash backstop (BOT_REWRITE_ENV, set
          by the bot on that one child), which leaves his dashes as they
          are, or the run is a chat turn he started (item_context.owner_run)
          that has read his text since his edit (note_read: get-message of
          the draft where the lane gets its text, gmail get-draft, or the
          writer's --draft-id revision, which reads it owner-side).
  READ    a chat turn he started that has not read his text since his
          edit: nothing changes, and answer() tells the assistant to read
          his text and make the change he asked for on it.
  LEAVE   any other run (a scheduled lane, the reply queue's turn, the
          remote briefing, a turn a restart re-ran): nothing changes, and
          answer() tells the assistant to leave the draft and say in one
          line whether the thread has a newer message his draft may not
          answer. He decides.

A mediated child (a resident's request) never carries either marker:
draft_capture.drop_owner_claim drops both.

The dashes he typed are his. The house rule against dashes is for the
assistant's writing, so the send-time check (mail_links.new_text_errors,
`own_dashes`) does not block on them and the bot's dash backstop does not
change them (own_dash_spans). A dash counts as his when the two words
before it and the two after it are the words around a dash in his edit.
A revision he asks for is the assistant's writing: a dash of his that the
revision rewrites around is no longer his.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

FILE = "draft-owner-edits.json"
# Set by the bot on the update-draft its dash backstop runs, and only there.
BOT_REWRITE_ENV = "EA_DRAFT_BOT_REWRITE"
OWNER_EDIT_ENV = "EA_DRAFT_OWNER_EDIT"     # draft_capture.OWNER_EDIT_ENV
RUN_ID_ENV = "EA_RUN_ID"                   # draft_events.RUN_ID_ENV
READ, LEAVE = "read", "leave"
# The status of a verb's answer when check() refused.
STATUS = "owner_edited"
KEEP_DAYS = 31                             # draft_capture.RETENTION_DAYS
# Seams for tests: whether this process is the install's owner, and the clock.
_is_owner = None
_clock = None

_TAG = re.compile(r"<[^>]*>")
# A dash the house rule counts (mail_links.new_text_errors): an em or en
# dash, or a double hyphen standing alone between words; and a word.
_TOKEN = re.compile(r"\u2014|\u2013|(?<![-\w])--(?![-\w])|[^\W_]+(?:'[^\W_]+)*")
_KIND = {"\u2014": "em", "\u2013": "en", "--": "hh"}
_AROUND = 2


def _now() -> datetime:
    return _clock() if _clock is not None else datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _owner() -> bool:
    try:
        if _is_owner is not None:
            return bool(_is_owner())
        import owner_trust
        return owner_trust.is_owner_process()
    except Exception:
        return False


def _key(draft_id: str) -> str:
    return hashlib.sha256(str(draft_id).encode("utf-8")).hexdigest()[:24]


def _path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / FILE


def _load() -> dict:
    """Every record, keyed by _key; {} outside an owner process or when
    the file is absent or unreadable."""
    if not _owner():
        return {}
    import owner_trust
    try:
        data = json.loads(owner_trust.read_owner_file(_path()) or b"{}")
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"draft_owner: the owner's edits are unreadable: {type(e).__name__}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _update(fn) -> bool:
    """Read-modify-write the records in an owner process; fn(records)
    changes them in place. False when nothing was written."""
    if not _owner():
        return False
    import owner_trust

    def change(old: str):
        try:
            data = json.loads(old or "{}")
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        cutoff = _iso(_now() - timedelta(days=KEEP_DAYS))
        data = {k: v for k, v in data.items()
                if isinstance(v, dict) and (v.get("edited_at") or "") >= cutoff}
        fn(data)
        return json.dumps(data, indent=1, sort_keys=True)
    try:
        owner_trust.check_owner_dir(_path().parent)
        return owner_trust.update_owner_file(_path(), change)
    except Exception as e:
        print(f"draft_owner: the owner's edits were not written: {type(e).__name__}", file=sys.stderr)
        return False


# ── the record ────────────────────────────────────────────────────────

def record(draft_id: str, body: str, *, conversation_id: str = "", provider: str = "outlook") -> bool:
    """Record the owner's edit of `draft_id` (the bot's Edit window): when,
    its thread, and the words around each dash in `body`. An owner process
    only. Never raises."""
    try:
        if not draft_id:
            return False
        entry = {"draft_id": draft_id, "conversation_id": conversation_id or "",
                 "provider": provider, "edited_at": _iso(_now()), "dashes": dash_keys(body)}

        def put(data: dict) -> None:
            old = data.get(_key(draft_id)) or {}
            entry["conversation_id"] = entry["conversation_id"] or old.get("conversation_id", "")
            entry["edits"] = int(old.get("edits") or 0) + 1
            data[_key(draft_id)] = entry
        return _update(put)
    except Exception:
        return False


def mark(draft_id: str) -> dict | None:
    """The record of the owner's edit of this draft, or None."""
    if not draft_id:
        return None
    m = _load().get(_key(draft_id))
    return m if isinstance(m, dict) and m.get("draft_id") == draft_id else None


def edited(draft_id: str) -> bool:
    return mark(draft_id) is not None


def marked_in(conversation_id: str) -> set:
    """The draft ids on this thread that the owner edited in a card."""
    if not conversation_id:
        return set()
    return {m["draft_id"] for m in _load().values()
            if isinstance(m, dict) and m.get("conversation_id") == conversation_id and m.get("draft_id")}


def drop(draft_id: str) -> None:
    """Forget the record of a draft that is gone (deleted)."""
    if draft_id and mark(draft_id):
        _update(lambda data: data.pop(_key(draft_id), None))


def note_read(draft_id: str, *, sees_text: bool = True) -> bool:
    """Record that this run read the draft's current text: the proof
    check() asks of a chat turn he started before it revises his edit.
    Only in an owner process, for a draft he edited, in a run with an id,
    and only when the reader gets the text (`sees_text`). Never raises."""
    try:
        run_id = os.environ.get(RUN_ID_ENV, "")
        if not (draft_id and run_id and sees_text) or not mark(draft_id):
            return False

        def put(data: dict) -> None:
            m = data.get(_key(draft_id))
            if isinstance(m, dict):
                m["read_run"], m["read_at"] = run_id, _iso(_now())
        return _update(put)
    except Exception:
        return False


def drop_claims(mediated: bool) -> None:
    """A mediated child runs a resident's request: it speaks neither for
    the owner's Edit window nor for the bot's dash backstop
    (draft_capture.drop_owner_claim does the same)."""
    if mediated:
        os.environ.pop(OWNER_EDIT_ENV, None)
        os.environ.pop(BOT_REWRITE_ENV, None)


def lane_sees_text(msg: dict) -> bool:
    """Whether a lane that reads this draft gets its text: no rule
    holds mail back from it (mail_privacy.gate_on), or the draft reads `full`
    (draft_capture's keep decision). False when either cannot be told."""
    try:
        import mail_privacy
        if not mail_privacy.gate_on():
            return True
        import draft_capture
        import style_profiles
        return draft_capture.keep_level(msg, style_profiles._Keep(gate=True)) == "full"
    except Exception:
        return False


# ── the rule ──────────────────────────────────────────────────────────

def check(draft_id: str) -> str:
    """'' when this process may write over the draft's body, else READ or
    LEAVE (the module's doc)."""
    if not draft_id:
        return ""
    if os.environ.get(OWNER_EDIT_ENV) == "1" or os.environ.get(BOT_REWRITE_ENV) == "1":
        return ""
    m = mark(draft_id)
    if m is None:
        return ""
    run_id = os.environ.get(RUN_ID_ENV, "")
    try:
        import item_context
        started = bool(run_id) and item_context.owner_run(run_id)
    except Exception:
        started = False
    if not started:
        return LEAVE
    if m.get("read_run") == run_id and (m.get("read_at") or "") >= (m.get("edited_at") or "~"):
        return ""
    return READ


def answer(draft_id: str, why: str, *, provider: str = "outlook", news: bool = False,
           kept: bool = False) -> dict:
    """What the verb prints when check() refused: in plain words, what was
    done (nothing) and what the assistant does next; `news` for a caller in
    code (the remote briefing). It names the draft in its words only, never
    under an id key: a caller that takes an `id` for a draft it made (the
    scheduling agent's undo deletes those) must find none."""
    reason = ("The owner changed this draft in its Send card, so it stays as he wrote it. "
              "Nothing was changed.")
    if why == READ:
        if kept:
            nxt = (f"Make the change he asked for on his text: run email_writer.py write with "
                   f"--draft-id {draft_id} and a brief that says only that change. When its "
                   f"answer says draft_created, it revised the draft itself; otherwise run "
                   f"update-draft with this draft id and the writer's body.")
        else:
            nxt = (f"Read his text first: mail_actions.py get-draft --provider {provider} "
                   f"--draft-id {draft_id}. Make only the change he asked for, on his text, not "
                   f"on your earlier draft. Then run update-draft again with this draft id.")
        return {"status": STATUS, "reason": reason,
                "do_this_instead": nxt + " Do not create a new draft."}
    line = ("A newer message came in on this thread after his edit, so his draft may not "
            "answer it. Say that in one line in your reply; he decides."
            if news else "Say in one line that his edited draft is waiting for him.")
    return {"status": STATUS, "reason": reason, "news": bool(news),
            "do_this_instead": "Do not update this draft and do not create another one for "
                               "this thread. " + line}


# ── his dashes ────────────────────────────────────────────────────────

def _blank_tags(text: str) -> str:
    """`text` with each tag replaced by spaces of its length, so a match's
    position is its position in `text`."""
    return _TAG.sub(lambda m: " " * len(m.group(0)), text or "")


def _dashes(text: str) -> list:
    """[(start, end, key)] for each dash in `text` (HTML or plain)."""
    toks = list(_TOKEN.finditer(_blank_tags(text)))
    out = []
    for i, t in enumerate(toks):
        kind = _KIND.get(t.group(0))
        if not kind:
            continue
        before = [x.group(0).lower() for x in toks[max(0, i - 6):i] if x.group(0) not in _KIND][-_AROUND:]
        after = [x.group(0).lower() for x in toks[i + 1:i + 7] if x.group(0) not in _KIND][:_AROUND]
        out.append((t.start(), t.end(), f"{kind}|{' '.join(before)}|{' '.join(after)}"))
    return out


def dash_keys(text: str) -> list:
    """The words around each dash in `text`, as the record keeps them."""
    return sorted({k for _s, _e, k in _dashes(text)})


def keys_for(draft_id: str) -> list:
    """The dash keys of his edit of this draft; [] when he made none."""
    m = mark(draft_id) or {}
    return [k for k in m.get("dashes") or [] if isinstance(k, str)]


def own_dash_spans(text: str, keys) -> list:
    """[(start, end)] of the dashes in `text` that are his (`keys`)."""
    keys = set(keys or ())
    return [(s, e) for s, e, k in _dashes(text) if k in keys] if keys else []


def without_own_dashes(text: str, keys) -> str:
    """`text` with each of his dashes replaced by a space, for a check of
    the assistant's dashes alone."""
    spans = own_dash_spans(text, keys)
    for s, e in reversed(spans):
        text = text[:s] + " " * (e - s) + text[e:]
    return text
