#!/usr/bin/env python3
"""How far a ledger row, a briefing item or a hand-off may go to a hosted
model: its keep level (docs/remote-llm.md, "Keep from frontier models";
docs/llm-lanes.md 2.3).

A hosted model (Claude, Codex, any frontier model) works an item on its
own, with no owner asking in that turn, only at `summary` or `full`: a
hand-off to the EA channel, a scheduled lane's reply draft. Below that
(`local`, `facts`) the item stays on the owner's own model: the
remote briefing lists it under Answer needed, and nothing hands it on. The
local writer may still draft a `facts` reply in a scheduled run; no
scheduled run drafts on a `local` thread. A channel that hosted turns
read names a kept item in code's fixed words only (kept_line).
Every path that decides this asks here, so one rule holds for all of
them: the remote briefing's candidates, hand-offs and reply queue, the
weekly audit's hand-offs, the bot's hand-off queue, a scheduled lane's
reply draft (draft_gate.cron_refusal), the inbox scan block and the
Replies card's rows, and the pre-send review's packet.

    label_level(item)    the level the item says itself, in code alone
    stricter(*levels)    the strictest of them
    levels(items)        {key: level}: the strictest of what each item
                         says and what the mail's records say
    people(item)         the fields a cut copy of an item needs for them
    annotate(items)      the same, written onto each item as `keep_level`
    may_hand_off(level)  True at `summary` and `full`
    split_handoffs(items)  (the ones a hosted model may take, the rest)
    refusal(items, ...)  '' or why a scheduled lane may not draft on them
    kept_line(level, ...)  the fixed words a hosted-read channel shows

What an item says itself (label_level): its `keep_level`, a `kept_level`
in plain words (privacy_rules.PLAIN), the same on its thread brief
(`thread_brief` or `brief`) and on its `metadata`, and a keep label
(`kept_from_frontier`, or the older `kept_from_claude`) on any of them.
A label with no level beside it reads `facts`, as does a reply-queue
entry's `kept`. What the records say: the strictest level among the thread's
records and the message's own (mail_privacy). The people the item names
count too, with a record or without one, and the ones who asked on a row
before the one it names now with them: `local` for anyone on the keep
list, and the level the privacy rules give mail from them (rules_level).
When those cannot be read, every item from mail (one with a conversation
or message id, or a person's address) reads `local`. The records live in
the owner's private store, so every caller is an owner process.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy_rules  # noqa: E402

LEVELS = privacy_rules.LEVELS
# The levels at which a hosted model may work an item on its own.
HANDOFF_LEVELS = privacy_rules.OPEN_LEVELS
LABELS = ("kept_from_frontier", "kept_from_claude")
_FROM_PLAIN = {v: k for k, v in privacy_rules.PLAIN.items()}
_ADDRESS_KEYS = ("from", "from_email", "sender")
_LIST_KEYS = ("to", "cc", "bcc")
_NAME_KEYS = ("from_name", "who")
# Who asked on a row before the person it names now (preprocess's reopen).
_EARLIER_KEY = "earlier_senders"
# The label an owner process keeps on each ledger row, open or closed, and on
# the mail filed to a project (mail_privacy.sync_levels): the level the owner's rules, his keep list and the mail's
# records give it. A resident process reads none of those, so this is how
# its ledger reads know. It is code's alone and follows the rules: a level
# the row states itself (`keep_level`, a keep label) is another key.
ROW_KEY = "rule_level"

# The note the reply queue records for an item kept from hosted models
# that needs more than a reply (the remote briefing's Answer needed pick).
KEPT_DECISION = ("Kept on your own model, so no hosted model works on it. It needs you: "
                 "open it in Outlook.")
# Why a scheduled lane may not draft on a kept thread (draft_gate).
KEPT_REFUSAL = "the thread is kept on the owner's own model"
STATED_REFUSAL = "the owner keeps the thread private"  # where no local model works on it
# A kept item where a list names it in a few words (Also open, Looks done).
KEPT_NAME = "A kept message"
# Set by the remote briefing for its own create-reply: the body is the
# local writer's, so a `facts` thread may take it (draft_gate rule 5).
# A mediated child (a resident's request) never carries it.
LOCAL_WRITER_ENV = "EA_DRAFT_WRITER"
_LINK_UNSAFE = str.maketrans({"<": "", ">": "", "|": " ", "*": "", "`": ""})


def stricter(*found: str) -> str:
    """The strictest of these levels; `full` for none."""
    level = "full"
    for f in found:
        level = privacy_rules.stricter(level, f) if f in LEVELS else level
    return level


def may_hand_off(level) -> bool:
    """A hosted model may work the item with no owner asking: `summary`
    or `full`. Anything else, a missing level included, may not."""
    return level in HANDOFF_LEVELS


def kept(level) -> bool:
    """Kept below Summary: the item stays on the owner's own model."""
    return level in ("local", "facts")


def mail_app() -> str:
    """Where the user opens a message himself, for a kept item's line."""
    try:
        import accounts
        return "Outlook" if accounts.configured("mail") == "graph" else "your mail app"
    except Exception:
        return "your mail app"


def kept_line(level: str, *, day: str = "", who: str = "", subject: str = "", link: str = "",
              draft: bool = False) -> str:
    """The whole line a channel that hosted turns read shows for an item
    kept below Summary: fixed words from code, never a model's, with no
    more than the level lets a hosted reader see. `local`: the message's
    date alone; `facts`: also its sender and subject as the headers give
    them. `link` is the message's Outlook link; `draft` words the line for
    a reply that waits for Send."""
    facts = level == "facts"   # any other level shows the date alone
    who = " ".join(str(who or "").translate(_LINK_UNSAFE).split()) if facts else ""
    subject = " ".join(str(subject or "").translate(_LINK_UNSAFE).split()).rstrip(".") if facts else ""
    frm = f" from {who}" if who else ""
    on = (f" on {day}" if frm else f" from {day}") if day else ""
    about = f": {subject}" if subject else ""
    if draft:
        return f"A reply to the kept message{frm}{on} is ready{about}."
    opener = f"<{link}|Open it in {mail_app()}>" if link else f"Open it in {mail_app()}"
    return f"A kept message{frm}{on} needs you{about}. {opener}."


def kept_chat_line(count: int = 0, latest: str = "") -> str:
    """The whole line a hosted reader gets for a kept Teams chat: fixed
    words from code, how many messages the read found and the time of the
    last one. No name, topic or text."""
    try:
        at = datetime.fromisoformat(str(latest or "").replace("Z", "+00:00")).astimezone(timezone.utc)
        when = f", the last at {at:%Y-%m-%d %H:%M} UTC"
    except ValueError:
        when = ""
    said = f" with {count} message{'s' if count != 1 else ''}{when}" if count else ""
    return f"A kept Teams chat{said}. Open it in Teams."


def _meta(item: dict) -> dict:
    raw = item.get("metadata")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            m = json.loads(raw)
        except ValueError:
            return {}
        return m if isinstance(m, dict) else {}
    return {}


def _brief(item: dict) -> dict:
    for obj in (item, _meta(item)):
        for key in ("thread_brief", "brief"):
            b = obj.get(key)
            if isinstance(b, dict):
                return b
    return {}


def _said(obj: dict) -> str:
    """The level one object states: its own level when it names one, else
    `facts` for a keep label or a `kept` flag, else ''."""
    lv = obj.get("keep_level")
    if lv in LEVELS:
        return lv
    lv = _FROM_PLAIN.get(str(obj.get("kept_level") or "").strip())
    if lv:
        return lv
    if any(obj.get(k) for k in LABELS) or obj.get("kept") is True:
        return "facts"
    return ""


def label_level(item: dict) -> str:
    """The strictest level the item, its metadata and its thread brief
    state; `full` when none states one. Code alone: no store is read."""
    level = _row_label(item)
    for obj in (item, _meta(item), _brief(item)):
        said = _said(obj) if isinstance(obj, dict) else ""
        if said:
            level = privacy_rules.stricter(level, said)
    return level


def _row_label(item: dict) -> str:
    """The level the row's ROW_KEY label gives, `full` with none."""
    return stricter(*(str(obj.get(ROW_KEY) or "") for obj in (item, _meta(item))))


def _ids(item: dict) -> tuple[str, str]:
    brief = _brief(item)
    conv = str(item.get("conversation_id") or item.get("conversationId")
               or brief.get("conversation_id") or "")
    mid = str(item.get("source_message_id") or item.get("message_id") or "")
    return conv, mid


def _from_mail(item: dict) -> bool:
    conv, mid = _ids(item)
    return bool(conv or mid or _addresses(item))


def _found(value) -> list[str]:
    """The mail addresses in one field, lowercase."""
    if isinstance(value, dict):
        value = value.get("address") or (value.get("emailAddress") or {}).get("address")
    if not isinstance(value, str) or "@" not in value:
        return []
    return [a.lower() for a in privacy_rules._ADDR.findall(value) or [value.strip()]]


def _earlier(item: dict) -> list[str]:
    return [a for obj in (item, _meta(item)) for v in obj.get(_EARLIER_KEY) or [] for a in _found(v)]


def _senders(item: dict) -> list[str]:
    return [a for k in _ADDRESS_KEYS for a in _found(item.get(k))]


def _copied(item: dict) -> list[str]:
    lines = [item.get(k) or [] for k in _LIST_KEYS]
    return [a for vs in lines for v in ([vs] if isinstance(vs, (str, dict)) else vs) for a in _found(v)]


def _addresses(item: dict) -> list[str]:
    return _earlier(item) + _senders(item) + _copied(item)


def people(item: dict, *, sender: str | None = None) -> dict:
    """The fields that name an item's people, for a copy that is cut to
    other fields (a lane's candidate, a hand-off, a reply-queue entry), so
    the check gives the copy the level it gives the item. `sender` is the
    one a copy names as its sender ('' for none) where it does not take the
    item's own: the others who asked then read as earlier ones."""
    senders = _senders(item)
    first = sender.strip().lower() if sender is not None else (senders[0] if senders else "")
    before = [a for a in dict.fromkeys(_earlier(item) + senders) if a != first]
    return {**({"from": first} if first else {}), **({_EARLIER_KEY: before} if before else {}),
            **{k: item[k] for k in _LIST_KEYS if item.get(k)}}


def _name(item: dict) -> str:
    """The sender's name as the item gives it, or ''."""
    for k in _NAME_KEYS:
        if isinstance(item.get(k), str) and item[k].strip():
            return item[k]
    for k in _ADDRESS_KEYS:
        v = item.get(k)
        if isinstance(v, dict):
            v = v.get("name") or (v.get("emailAddress") or {}).get("name")
            if isinstance(v, str) and v.strip():
                return v
    return ""


def rules_level(item: dict, cfg: dict, ctx: dict) -> str:
    """The level the privacy rules give the people an item names, as they
    give it to a message (privacy_rules.decide): each person who asked is
    its sender, and the ones on its To and Cc lines are copied on it. The
    user's own addresses count for nothing. Where no keep level is in force
    (model_routing.keeps_mail), the rules the user stated count alone, and
    `full` with none (privacy_rules.stated_holds). No mail and no record is
    read."""
    import model_routing
    if not model_routing.keeps_mail(cfg):
        if not privacy_rules.stated_holds():
            return "full"
        ctx = privacy_rules.stated(ctx)
    user = ctx.get("user") or ()
    earlier, senders, copied = ([a for a in found if a not in user]
                                for found in (_earlier(item), _senders(item), _copied(item)))
    level = "full"
    for sender, name in [(a, "") for a in earlier] + [(a, _name(item)) for a in senders or [""]]:
        people = [a for a in (sender, *copied) if a]
        if people or name:
            level = privacy_rules.stricter(level, privacy_rules.decide(
                {"participants": people}, sender=sender, name=name, ctx=ctx)["level"])
    return level


def _records():
    """(config, index, keep context): the owner's keep list, the local
    model's records and the rules in force. With no local model the index
    is empty and the list too. Raises when they cannot be read."""
    import mail_privacy
    import remote_llm
    cfg = remote_llm.config()
    return cfg, mail_privacy.load_index(), mail_privacy.keep_context(cfg)


def _record_level(item: dict, cfg: dict, index: dict, ctx: dict) -> str:
    import mail_privacy
    import model_routing
    import remote_llm
    level = "full"
    conv, mid = _ids(item)
    if not model_routing.keeps_mail(cfg) and privacy_rules.stated_holds():
        ctx = privacy_rules.stated(ctx)   # the rules the user stated alone
    if conv:
        level = privacy_rules.stricter(level, mail_privacy.conversation_level(conv, index, ctx))
    rec = index["by_id"].get(mid) if mid else None
    if rec is not None:
        level = privacy_rules.stricter(level, mail_privacy.level_of(rec, index=index, ctx=ctx))
    if any(remote_llm.keep_reason(a, cfg) for a in _addresses(item)):
        level = "local"
    if level != "local":
        level = privacy_rules.stricter(level, rules_level(item, cfg, ctx))
    if ctx.get("unread") and _from_mail(item):
        # Nobody can say whom the rules name, so mail with no record yet is
        # as kept as mail with one (privacy_rules.decide).
        if model_routing.keeps_mail(cfg) or (ctx.get("rules_unread") and privacy_rules.stated_holds()):
            level = privacy_rules.stricter(level, "facts")
    return level


def _reader(records=None) -> tuple[Callable[[dict], str] | None, bool]:
    """(the function from an item to its records' level, whether the rules
    could be read); `records` as levels() takes it. Raises when the store
    cannot be read."""
    recs = _records() if records is None else (records or None)
    if recs is None or callable(recs):
        return recs, True
    cfg, index, ctx = recs
    return (lambda i: _record_level(i, cfg, index, ctx)), not ctx.get("unread")


def _checked(item: dict, recs: Callable[[dict], str], strict: bool = False) -> tuple[str, bool]:
    """(the level the records give the item, whether the check gave one):
    when it fails, `local` for an item from mail and `full` for another
    (with `strict` the failure raises)."""
    try:
        found = recs(item)
    except Exception:
        if strict:
            raise
        found = None
    if found in LEVELS:
        return found, True
    return ("local" if _from_mail(item) else "full"), False


def levels(items: Iterable[dict], *, key: Callable[[dict], str] | None = None,
           records=None, strict: bool = False) -> dict[str, str]:
    """{key(item): level} for each item, the strictest of label_level and
    the mail's records. `key` defaults to the row id (`id`, else
    `ledger_id`). `records` stands in for the store: (config, index,
    context), a function from an item to its records' level, or False for
    none. Fails closed: when the records cannot be read, or one item's
    check fails, an item from mail reads `local`; with `strict` the
    failure raises instead, for a caller that would rather ask again."""
    key = key or (lambda i: str(i.get("id") or i.get("ledger_id") or ""))
    items = [i for i in items if isinstance(i, dict)]
    out: dict[str, str] = {}
    try:
        recs, _read = _reader(records)
    except Exception as e:
        if strict:
            raise
        print(f"keep_gate: the keep check could not run, mail items stay local: {str(e)[:120]}",
              file=sys.stderr)
        for i in items:
            out[key(i)] = "local" if _from_mail(i) else label_level(i)
        return out
    for i in items:
        level = label_level(i)
        if recs is not None and level != "local":
            level = stricter(level, _checked(i, recs, strict)[0])
        k = key(i)
        out[k] = privacy_rules.stricter(out.get(k, "full"), level) if k in out else level
    return out


def annotate(items: Iterable[dict], *, records=None, strict: bool = False) -> list[dict]:
    """Write each item's level (levels) onto it as `keep_level`; returns
    the items."""
    items = [i for i in items if isinstance(i, dict)]
    found = levels(items, key=lambda i: str(id(i)), records=records, strict=strict)
    for i in items:
        i["keep_level"] = found.get(str(id(i)), "local")
    return items


def row_levels(ids: Iterable[str], *, records=None) -> dict[str, str]:
    """{row id: level} for ledger rows a list names with a few of their
    fields (closed lately, looks done): each is checked as the whole row,
    since the list holds no label and no person. A row that cannot be read
    is `local`. Owner process."""
    ids = [str(i) for i in dict.fromkeys(ids) if i]
    try:
        import ledger
        whole = ledger.records(ids, (), naming=False)["rows"] if ids else {}
    except Exception as e:
        print(f"keep_gate: the rows could not be read, they stay local: {str(e)[:120]}", file=sys.stderr)
        whole = {}
    found = levels(whole.values(), records=records)
    return {i: found.get(i, "local") for i in ids}


def label_changes(rows: Iterable[dict], *, records=None) -> dict[str, str]:
    """{row id: the ROW_KEY label it should carry, '' for none} for each
    row whose label is not the one the rules, the keep list and the records
    give it now. What the row states itself does not count, so a label goes
    when nothing holds it any more. While the rules or the records cannot
    be read, or the check of one row fails, a label only gets stricter, and
    a row from mail gets one."""
    try:
        recs, read = _reader(records)
        recs = recs or (lambda i: "full")
    except Exception as e:
        print(f"keep_gate: the keep check could not run, mail rows are labelled local: {str(e)[:120]}",
              file=sys.stderr)
        recs, read = (lambda i: ""), False
    out: dict[str, str] = {}
    for r in rows:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        was, (now, sure) = _row_label(r), _checked(r, recs)
        if not (read and sure):
            now = stricter(was, now)
        if now != was:
            out[str(r["id"])] = "" if now == "full" else now
    return out


def mark_kept(rows: Iterable[dict], *, records=None) -> list[dict]:
    """Reply-queue rows (ledger.reply_backlog) with `keep_level` and
    `kept` set from the shared check: kept below `summary`."""
    rows = annotate(rows, records=records)
    for r in rows:
        r["kept"] = bool(r.get("kept")) or not may_hand_off(r["keep_level"])
    return rows


def split_handoffs(items: Iterable[dict], *, records=None,
                   strict: bool = False) -> tuple[list[dict], list[dict]]:
    """(the hand-offs a hosted model may take, the ones it may not), each
    item checked again here with its own `keep_level` as one source."""
    items = annotate(items, records=records, strict=strict)
    ok = [i for i in items if may_hand_off(i["keep_level"])]
    return ok, [i for i in items if not may_hand_off(i["keep_level"])]


def refusal(items: Iterable[dict] = (), *, conversation_id: str = "", records=None,
            local_writer: bool = False) -> str:
    """'' when a scheduled lane may draft on these rows and this thread,
    else KEPT_REFUSAL (STATED_REFUSAL where the rules the user stated hold
    alone): never at `local`; at `facts` only when the body is
    the local writer's (`local_writer`), never a hosted model's. Fails
    closed as levels() does."""
    pool = [i for i in items if isinstance(i, dict)]
    if conversation_id:
        pool.append({"conversation_id": conversation_id})
    if not pool:
        return ""
    level = stricter(*levels(pool, key=lambda i: str(id(i)), records=records).values())
    if level == "local" or (level == "facts" and not local_writer):
        import mail_privacy
        return STATED_REFUSAL if mail_privacy.by_stated_rules() else KEPT_REFUSAL
    return ""
