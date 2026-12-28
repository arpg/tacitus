"""Keep EA draft bodies long enough to learn from what the user changed.

The style signal is the diff between what the EA drafted and what the user
sent. This holds the last EA-authored body for each draft; the monthly
style harvest pairs each one against the sent message from the same
conversation, hands the resident the before/after, and purges anything
past the retention window, so the store never becomes a shadow copy of
the mail.

Retention covers the harvest cadence with a few days' overlap, so
nothing is dropped between runs and nothing older than one harvest is
kept.

Best-effort throughout. A capture failure must never break the draft
operation that just succeeded.

The owner's own edit is not a capture. When he saves a draft in a Send
card's Edit window, the bot runs update-draft with OWNER_EDIT_ENV set in
that one child's environment (a mediated child, which runs a resident's
request, drops it). That edit goes to note_owner_edit instead: the
assistant's draft stays here as the before text, so the pair of the
assistant's draft against what he sent shows his edit, and nothing of his
text is written in the resident's space. Owner-side, with the work record
on (item_work.py), it is kept for good as an `edit` record (where `card`:
the assistant's draft and his text, the item and its keep level), which
the outcomes join reads for "sent after edit" and the monthly style report
reads to mark the pairs he edited in the card. With the work record off
his text is recorded nowhere; the pair still compares the assistant's
draft with what he sent.

Whatever the work record's switch, the owner process also records that he
edited the draft (draft_owner.record), so no lane writes over his text
afterwards (draft_owner.check).

A body for a thread kept from hosted models is not kept here. In an owner
process (the mail mediator's child runs every draft verb a lane asks for)
capture() asks the one keep decision for the draft (keep_level: the draft
as a message through mail_privacy.row_decision, the thread's own level
included, made stricter by each recipient's level). Below `full` the
capture goes to the owner-private KEPT_FILE and this store keeps no body
of that draft. Which writer made the body does not move it back: the
local writer (keep_gate.LOCAL_WRITER_ENV, set only by the remote briefing
for its own create-reply) may have read the kept mail in full, and a
resident's request (a mediated child, where that marker is dropped) cannot
prove its body is a hosted lane's own, so an unknown writer counts as the
local one. The record names the writer it knows (`writer`). In an owner
process load_all() reads both stores, so the style report's pairing,
ea_written, draft_backtest and create-reply's provenance check see every
capture; a resident process sees this store alone. purge() and drop()
cover both. sweep_kept() is the owner's pass that moves out of this store
what a keep decision keeps now (style_profiles' write pass runs it).

The store is in the resident's space and both users write it (the resident,
and the owner's graph_actions under mail mediation or from the bot). Writes
and reads go through resident_io, so an owner process touches the store
only with the resident's access. Listing the whole store from an owner
process takes one resident child (_DUMP_CHILD) instead of one per file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
    import resident_io as _rio
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import resident_io as _rio

EA_DIR = _owner_trust.ea_dir()
STORE = EA_DIR / "state" / "draft-bodies"
RETENTION_DAYS = 31
# The owner-private store of captures for kept threads (the module's doc).
KEPT_FILE = "draft-bodies-kept.json"
# The local writer's marker (keep_gate.LOCAL_WRITER_ENV).
LOCAL_WRITER_ENV = "EA_DRAFT_WRITER"
# Below this a "draft" is a stub and the diff teaches nothing.
MIN_WORDS = 15
# Set by the bot in the environment of the update-draft it runs for the
# owner's Edit window, and only there (the module's doc).
OWNER_EDIT_ENV = "EA_DRAFT_OWNER_EDIT"
# Seam for tests: whether this process is the install's owner.
_is_owner = None

_TAG_RE = re.compile(r"<[^>]+>")


def _key(draft_id: str) -> str:
    """Filename for a draft id.

    Graph ids are long and contain / and +, so they cannot be filenames.
    """
    return hashlib.sha256(draft_id.encode("utf-8")).hexdigest()[:24]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(prior: dict, draft_id: str, body: str, verb: str, conversation_id: str,
            subject: str, to: list | None) -> dict:
    return {
        "draft_id": draft_id,
        "conversation_id": conversation_id or prior.get("conversation_id", ""),
        "subject": subject or prior.get("subject", ""),
        "to": to or prior.get("to") or [],
        "verb": verb or prior.get("verb", ""),
        "first_captured_at": prior.get("first_captured_at") or _now(),
        "captured_at": _now(),
        "revisions": (prior.get("revisions") or 0) + 1,
        "body": body,
    }


def _as_message(conversation_id: str, subject: str, to: list | None, body: str = "") -> dict:
    """A draft as a Graph message, for the keep decision, from what the
    capture knows of it."""
    return {"conversationId": conversation_id or "", "subject": subject or "", "isDraft": True,
            "toRecipients": [{"emailAddress": {"address": a}} for a in to or [] if a],
            "body": {"contentType": "text", "content": body or ""}}


def capture(draft_id: str, body: str, *, verb: str = "",
            conversation_id: str = "", subject: str = "",
            to: list | None = None, msg: dict | None = None) -> None:
    """Record the body the EA just wrote for this draft.

    Overwrites on update: what the user edits from is the last thing the EA
    wrote, so an earlier revision is not the baseline for the diff. `msg`
    is the draft as the mail service returned it, for the keep decision
    (the module's doc); without it the decision reads the draft from the
    other arguments.
    """
    try:
        if not draft_id or not body:
            return
        text = _TAG_RE.sub(" ", body) if "<" in body else body
        if len(text.split()) < MIN_WORDS:
            return
        if _owner_process():
            m = dict(msg) if isinstance(msg, dict) else {}
            m.setdefault("conversationId", conversation_id or "")
            m.setdefault("subject", subject or "")
            m.setdefault("isDraft", True)
            if not m.get("toRecipients") and to:
                m["toRecipients"] = _as_message("", "", to)["toRecipients"]
            m.setdefault("body", {"contentType": "text", "content": body})
            level = keep_level(m)
            if level != "full":
                _capture_kept(draft_id, body, level, verb=verb,
                              conversation_id=conversation_id or m.get("conversationId") or "",
                              subject=subject or m.get("subject") or "", to=to)
                return
        path = STORE / f"{_key(draft_id)}.json"
        prior = {}
        try:
            prior = json.loads(_rio.read_text(path) or "{}")
        except Exception:
            prior = {}
        if not isinstance(prior, dict):
            prior = {}
        _rio.replace_text(path, json.dumps(
            _record(prior, draft_id, body, verb, conversation_id, subject, to), indent=2), 0o664)
    except Exception:
        pass


def _writer() -> str:
    """The writer this process can vouch for: `local` when the local
    writer's marker is set (a mediated child never keeps it), else
    `unknown`, which counts as the local writer (the module's doc)."""
    return "local" if os.environ.get(LOCAL_WRITER_ENV) == "local" else "unknown"


def _kept_path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / KEPT_FILE


def _kept_load() -> dict:
    """The owner-private captures, by _key; {} outside an owner process or
    with no store."""
    if not _owner_process():
        return {}
    try:
        import owner_trust
        data = json.loads(owner_trust.read_owner_file(_kept_path()) or b"{}")
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"draft_capture: the kept captures are unreadable: {type(e).__name__}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def _kept_update(fn) -> bool:
    """Read-modify-write the owner-private captures; fn(data) changes them
    in place. False outside an owner process or when nothing was written."""
    if not _owner_process():
        return False
    import owner_trust

    def change(old: str):
        try:
            data = json.loads(old or "{}")
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        fn(data)
        return json.dumps(data, indent=1, sort_keys=True)
    try:
        owner_trust.check_owner_dir(_kept_path().parent)
        return owner_trust.update_owner_file(_kept_path(), change)
    except Exception as e:
        print(f"draft_capture: the kept capture was not written: {type(e).__name__}", file=sys.stderr)
        return False


def _resident_remove(path: Path) -> None:
    """Take a capture out of the resident's store: unlink it, or, where
    this process may not, leave an empty record in its place."""
    try:
        path.unlink(missing_ok=True)
        return
    except Exception:
        pass
    try:
        _rio.replace_text(path, "{}", 0o664)
    except Exception:
        pass


def _capture_kept(draft_id: str, body: str, level: str, *, verb: str, conversation_id: str,
                  subject: str, to: list | None) -> None:
    """capture() for a kept thread: owner-side, and none of it here."""
    path = STORE / f"{_key(draft_id)}.json"
    prior = {}
    try:
        old = json.loads(_rio.read_text(path) or "{}")
        prior = old if isinstance(old, dict) and old.get("draft_id") == draft_id else {}
    except Exception:
        prior = {}

    def put(data: dict) -> None:
        mine = data.get(_key(draft_id))
        base = mine if isinstance(mine, dict) and mine.get("draft_id") == draft_id else prior
        rec = _record(base, draft_id, body, verb, conversation_id, subject, to)
        rec.update(keep=level, writer=_writer())
        data[_key(draft_id)] = rec
    if _kept_update(put):
        _resident_remove(path)


def owner_edit() -> bool:
    """True when this update-draft is the owner's own edit from the bot's
    Edit window: OWNER_EDIT_ENV is set, which a mediated child never keeps
    (graph_actions and mail_actions drop it there)."""
    return os.environ.get(OWNER_EDIT_ENV) == "1"


def drop_owner_claim(mediated: bool) -> None:
    """Call in a mail tool's main right after check_child_parse: a mediated
    child runs a resident's request, which never speaks for the owner's
    Edit window nor for the bot's dash backstop (draft_owner.BOT_REWRITE_ENV)."""
    if mediated:
        os.environ.pop(OWNER_EDIT_ENV, None)
        os.environ.pop("EA_DRAFT_BOT_REWRITE", None)


def _owner_process() -> bool:
    try:
        if _is_owner is not None:
            return bool(_is_owner())
        try:
            import owner_trust
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import owner_trust
        return owner_trust.is_owner_process()
    except Exception:
        return False


def keep_level(msg: dict, keep=None) -> str:
    """The keep level of a draft: the draft as a message
    (mail_privacy.row_decision, through style_profiles._Keep, its thread's
    level included), made stricter by each recipient's own level. `keep`
    is a style_profiles._Keep to reuse. A failed decision reads `local`."""
    try:
        import privacy_rules
        import style_profiles
        keep = keep if keep is not None else style_profiles._Keep()
        if not msg.get("from"):
            user = sorted(getattr(keep, "ctx", {}).get("user") or []) if getattr(keep, "ok", False) else []
            if user:
                msg = {**msg, "from": {"emailAddress": {"address": user[0]}}, "isDraft": True}
        level = keep.message(msg)
        for field in ("toRecipients", "ccRecipients", "bccRecipients"):
            for r in msg.get(field) or []:
                addr = ((r or {}).get("emailAddress") or {}).get("address") or ""
                if addr:
                    level = privacy_rules.stricter(level, keep.contact(addr.lower()))
        return level
    except Exception:
        return "local"


_keep_level = keep_level


def note_owner_edit(draft_id: str, body: str, *, msg: dict | None = None,
                    ledger_ids=()) -> str:
    """Record the owner's edit of a draft from the Send card's Edit window
    (the module's doc). The capture is left as it is: the assistant's
    draft stays the before text, and nothing is written in the resident's
    space. In an owner process the fact that he edited it is recorded
    owner-side (draft_owner.record), whatever the work record's switch;
    with the work record on, one `edit` record (where `card`) also keeps
    the assistant's draft and his text, keyed to the draft's thread and
    rows, with the keep level. Returns the work record's id, or ''. Never
    raises."""
    try:
        if not draft_id or not _owner_process():
            return ""
        msg = msg if isinstance(msg, dict) else {}
        try:
            import draft_owner
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import draft_owner
        # The fact that he edited it, whatever the work record's switch:
        # no lane writes over his text after this (draft_owner.check).
        draft_owner.record(draft_id, body, conversation_id=msg.get("conversationId") or "",
                           provider="outlook")
        try:
            import item_work
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import item_work
        if not item_work.enabled():
            return ""
        before = _body_of(draft_id)
        rows = [str(r) for r in ledger_ids or () if r]
        d = item_work.item(rows=rows, conv=msg.get("conversationId") or "",
                           keep=_keep_level(msg) if msg else "local")
        return item_work.edit(item_work.CARD_EDIT, d, before, body, draft_id=draft_id,
                              subject=msg.get("subject") or "")
    except Exception as e:
        print(f"draft_capture: the owner's edit was not recorded: {type(e).__name__}",
              file=sys.stderr)
        return ""


def ids_for_conversation(conversation_id: str) -> set:
    """Draft ids the EA captured for one conversation.

    Half of the create-reply provenance check: the dedupe may only ever
    overwrite a draft the EA itself wrote. Captures are skipped for stub
    bodies (MIN_WORDS), so this is a partial view by design -- pair it
    with draft_events.known_draft_ids().
    """
    if not conversation_id:
        return set()
    out = set()
    for rec in load_all():
        if rec.get("conversation_id") == conversation_id and rec.get("draft_id"):
            out.add(rec["draft_id"])
    return out


# The program one resident child runs to list the store for an owner process.
# It imports only the standard library and depends on no file the resident
# can change. argv: <store>. Every *.json directly in the store is opened
# without following a link at its name and taken only when it is a
# single-linked regular file; the reply is `DRAFT-CAPTURE-OK <n>\n` and n
# bytes of JSON, a list of [name, text].
_DUMP_OK = b"DRAFT-CAPTURE-OK "
_DUMP_CHILD = r'''
import json, os, stat, sys
OK = b"DRAFT-CAPTURE-OK "
MAX = 4194304
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
store = sys.argv[1]
out = []
try:
    names = sorted(os.listdir(store))
except FileNotFoundError:
    names = []
for name in names:
    if not name.endswith(".json"):
        continue
    try:
        fd = os.open(os.path.join(store, name), FLAGS)
    except OSError:
        continue
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > MAX:
            continue
        chunks = []
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(fd)
    out.append([name, b"".join(chunks).decode("utf-8", "replace")])
payload = json.dumps(out).encode()
sys.stdout.buffer.write(OK + str(len(payload)).encode() + b"\n" + payload)
sys.stdout.buffer.flush()
'''
DUMP_TIMEOUT_S = 60


def _dump_via_resident() -> list:
    """[(name, text)] for every capture, read by one resident child; [] on
    any outcome but a clean framed reply (fail closed)."""
    argv = [_rio._resident_python(), "-I", "-c", _DUMP_CHILD,
            _rio._resolved(os.path.abspath(STORE))]
    p = None
    try:
        p = _rio._spawn(argv)
        out, _err = p.communicate(b"", timeout=DUMP_TIMEOUT_S)
    except Exception as e:
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
        print(f"draft_capture: resident listing failed: {e}", file=sys.stderr)
        return []
    head, sep, payload = (out or b"").partition(b"\n")
    digits = head[len(_DUMP_OK):] if head.startswith(_DUMP_OK) else b""
    if p.returncode != 0 or not sep or not digits.isdigit() or int(digits) != len(payload):
        print("draft_capture: resident listing gave no valid reply", file=sys.stderr)
        return []
    try:
        rows = json.loads(payload)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [(r[0], r[1]) for r in rows
            if isinstance(r, list) and len(r) == 2 and isinstance(r[0], str)
            and isinstance(r[1], str) and "/" not in r[0] and r[0] not in (".", "..")]


def _raw_captures() -> list:
    """[(path, text)] for every capture in the store."""
    if _rio._via_child():
        return [(STORE / n, t) for n, t in _dump_via_resident()]
    out = []
    try:
        paths = sorted(STORE.glob("*.json"))
    except Exception:
        return []
    for path in paths:
        text = _rio.read_text(path)
        if text is not None:
            out.append((path, text))
    return out


def _load_with_paths() -> list:
    out = []
    try:
        for path, text in _raw_captures():
            try:
                rec = json.loads(text)
            except Exception:
                continue
            if isinstance(rec, dict):
                out.append((path, rec))
    except Exception:
        return []
    return sorted(out, key=lambda p: p[1].get("captured_at", ""))


def load_all() -> list:
    """Every capture, oldest first: this store's, and in an owner process
    the owner-private ones for kept threads too (the later capture of a
    draft wins where both stores hold one)."""
    recs = [rec for _, rec in _load_with_paths()]
    kept = [r for r in _kept_load().values() if isinstance(r, dict) and r.get("draft_id")]
    if not kept:
        return recs
    by_id: dict = {}
    loose = []
    for r in recs + kept:
        did = r.get("draft_id")
        if not did:
            loose.append(r)
        elif (r.get("captured_at") or "") >= (by_id.get(did, {}).get("captured_at") or ""):
            by_id[did] = r
    return sorted(loose + list(by_id.values()), key=lambda r: r.get("captured_at", ""))


def _body_of(draft_id: str) -> str:
    """The captured body of one draft, from either store; '' for none."""
    try:
        rec = json.loads(_rio.read_text(STORE / f"{_key(draft_id)}.json") or "{}")
        if isinstance(rec, dict) and rec.get("draft_id") == draft_id and rec.get("body"):
            return rec["body"]
    except Exception:
        pass
    rec = _kept_load().get(_key(draft_id))
    return (rec.get("body") or "") if isinstance(rec, dict) and rec.get("draft_id") == draft_id else ""


def drop(draft_id: str) -> None:
    try:
        (STORE / f"{_key(draft_id)}.json").unlink(missing_ok=True)
    except Exception:
        pass
    if _kept_load().get(_key(draft_id)):
        _kept_update(lambda data: data.pop(_key(draft_id), None))


def purge(days: int = RETENTION_DAYS) -> int:
    """Delete captures past the retention window, in both stores. Returns
    how many went.

    Unlinks the file it actually read rather than recomputing the name
    from the draft id, so a record whose filename ever drifts from its
    key is still purged instead of counted and left behind.
    """
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    removed = 0
    for path, rec in _load_with_paths():
        if (rec.get("captured_at") or "") < cutoff:
            try:
                path.unlink(missing_ok=True)
                removed += 1
            except Exception:
                continue
    old = [k for k, r in _kept_load().items()
           if not isinstance(r, dict) or (r.get("captured_at") or "") < cutoff]
    if old and _kept_update(lambda data: [data.pop(k, None) for k in old]):
        removed += len(old)
    return removed


def sweep_kept(keep=None) -> int:
    """The owner's pass over this store: each capture whose draft a keep
    decision now keeps below `full` (keep_level, from the draft's thread,
    subject and recipients as the capture holds them) moves to the
    owner-private store, and this store keeps no body of it. `keep` is a
    style_profiles._Keep to reuse. Returns how many moved; 0 outside an
    owner process. Never raises."""
    if not _owner_process():
        return 0
    try:
        if keep is None:
            import style_profiles
            keep = style_profiles._Keep()
        moving = []
        for path, rec in _load_with_paths():
            if not rec.get("draft_id") or not rec.get("body"):
                continue
            msg = _as_message(rec.get("conversation_id") or "", rec.get("subject") or "",
                              rec.get("to") or [], rec.get("body") or "")
            level = keep_level(msg, keep)
            if level != "full":
                moving.append((path, rec, level))
        if not moving:
            return 0

        def put(data: dict) -> None:
            for _path, rec, level in moving:
                k = _key(rec["draft_id"])
                have = data.get(k)
                if isinstance(have, dict) and (have.get("captured_at") or "") >= (rec.get("captured_at") or ""):
                    continue
                data[k] = {**rec, "keep": level, "writer": rec.get("writer") or "unknown",
                           "moved_at": _now()}
        if not _kept_update(put):
            return 0
        for path, _rec, _level in moving:
            _resident_remove(path)
        return len(moving)
    except Exception as e:
        print(f"draft_capture: the kept sweep stopped: {type(e).__name__}", file=sys.stderr)
        return 0


def _norm(text: str) -> list:
    """Words, case-folded, for comparing meaning rather than whitespace."""
    return re.findall(r"[a-z0-9']+", (text or "").lower())


def pair_with_sent(sent: list, captures: list | None = None) -> list:
    """Match each captured draft to the message it became.

    Keyed on conversationId, which survives the send; the draft's own id
    does not. Falls back to an exact subject match for a fresh draft that
    had no conversation yet. `sent_message` is the sent message itself,
    for the caller's keep decision; it is never saved.
    """
    import style_profiles as sp

    captures = load_all() if captures is None else captures
    if not captures:
        return []

    by_conv, by_subject = {}, {}
    for m in sent or []:
        if m.get("isDraft"):
            continue
        conv = m.get("conversationId") or ""
        when = m.get("sentDateTime") or ""
        body = m.get("body")
        content = body.get("content") if isinstance(body, dict) else ""
        entry = {"sent_at": when,
                 "text": sp._own_text(sp._html_to_text(content or "")),
                 "subject": m.get("subject") or "", "message": m}
        if not entry["text"]:
            continue
        # keep the earliest send after a capture, so a later message in
        # the same thread is not mistaken for the edited draft
        if conv:
            by_conv.setdefault(conv, []).append(entry)
        subj = re.sub(r"(?i)^\s*(re|fw|fwd):\s*", "", entry["subject"]).strip()
        if subj:
            by_subject.setdefault(subj.lower(), []).append(entry)

    pairs = []
    for rec in captures:
        cands = by_conv.get(rec.get("conversation_id") or "", [])
        if not cands:
            subj = re.sub(r"(?i)^\s*(re|fw|fwd):\s*",
                          "", rec.get("subject") or "").strip().lower()
            cands = by_subject.get(subj, [])
        after = sorted((c for c in cands
                        if c["sent_at"] >= (rec.get("captured_at") or "")),
                       key=lambda c: c["sent_at"])
        if not after:
            continue
        drafted = sp._own_text(sp._html_to_text(rec.get("body") or ""))
        final = after[0]["text"]
        if len(final.split()) < MIN_WORDS:
            continue
        dw, fw = _norm(drafted), _norm(final)
        if not dw:
            continue
        kept = len(set(dw) & set(fw))
        pairs.append({
            "draft_id": rec.get("draft_id") or "",
            "conversation_id": (rec.get("conversation_id")
                                or after[0]["message"].get("conversationId") or ""),
            "subject": rec.get("subject") or after[0]["subject"],
            "to": rec.get("to") or [],
            "sent_at": after[0]["sent_at"],
            "revisions": rec.get("revisions", 1),
            "draft_words": len(dw),
            "sent_words": len(fw),
            "length_change_pct": round(100 * (len(fw) - len(dw)) / len(dw)),
            # rough overlap, enough to rank which pairs are worth reading
            "overlap_pct": round(100 * kept / len(set(dw))),
            "drafted": drafted,
            "sent": final,
            "sent_message": after[0]["message"],
        })
    return sorted(pairs, key=lambda p: p["overlap_pct"])
