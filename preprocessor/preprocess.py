"""
EA Preprocessor – analyzes mail, calendars, and tasks to produce
a slim briefing JSON for Claude. Runs entirely without Claude tokens.

Usage:
    python preprocess.py --mode full-daily
    python preprocess.py --mode scheduling-check
    python preprocess.py --mode priority-check
    python preprocess.py --mode full-weekly
"""

import argparse
import json
import os
import re
try:
    import owner_trust as _owner_trust
    import atomic_io as _atomic
    import resident_io as _rio
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import atomic_io as _atomic
    from preprocessor import resident_io as _rio
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Ensure the preprocessor package is importable
sys.path.insert(0, str(Path(__file__).parent))
import release_packages  # noqa: E402,F401  (this release's pinned packages first, docs/updates.md)
# The mail and calendar clients of the configured backend (accounts.py):
# graph_client itself for the graph backend, imported here as before.
if __name__ == "__main__":
    # The mail client signs in as it is built, so an install with no Outlook
    # sign-in yet stops at graph = accounts.mail(): one plain line, not a
    # traceback.
    import plain_errors
    plain_errors.install()
import accounts
graph = accounts.mail()
calendar_client = accounts.calendar()
import institution as _institution
import packs as _packs
import role_vocabulary as _vocab
import google_calendar_client as gcal
# The one availability model (token preferences + merged busy time). The
# briefing's `availability_merged` comes from here so it cannot disagree
# with what the solver enforces.
import scheduling_engine as sched_engine
import pdf_utils

EA_DIR = _owner_trust.ea_dir()
CONFIG_DIR = EA_DIR / "config"
STATE_DIR = EA_DIR / "state"
# The state directory is resident space. An owner process (the cron run) never
# creates it: the install provides it, and a missing one fails the first write.
if not _rio.is_owner():
    STATE_DIR.mkdir(parents=True, exist_ok=True)

# -------------------------------------------------------------------
# User-configurable settings loaded from config files with fallbacks
# -------------------------------------------------------------------

def _load_config_json(filename: str, fallback: dict) -> dict:
    """Load a JSON config file from EA_DIR/config, falling back to default."""
    path = CONFIG_DIR / filename
    if path.exists():
        try:
            data = json.loads(path.read_text())
            # Strip _doc and _example keys (template scaffolding)
            return {k: v for k, v in data.items()
                    if not k.startswith("_")}
        except (json.JSONDecodeError, OSError):
            pass
    return fallback


def _load_preprocessor_config() -> dict:
    """Load preprocessor-config.json with sensible defaults."""
    defaults = {
        "stale_thread_days": 3,
        "stale_thread_days_weekly_audit": 2,
        "writing_style_window_days": 14,
        "inbox_philosophy": {"mode": "inbox_zero", "read_entire_inbox": True},
    }
    return _load_config_json("preprocessor-config.json", defaults)


PREPROCESSOR_CONFIG = _load_preprocessor_config()


def _load_user_email() -> str:
    """Load user's email from profile for To/CC detection."""
    path = CONFIG_DIR / "user-profile.json"
    if path.exists():
        try:
            return _institution.own_address(json.loads(path.read_text()))
        except (json.JSONDecodeError, OSError):
            pass
    return ""


USER_EMAIL = _load_user_email()

# -------------------------------------------------------------------
# Delta tracking – only surface NEW items to Claude
# -------------------------------------------------------------------
SEEN_MESSAGES_FILE = STATE_DIR / "seen-messages.json"
SEEN_CONVERSATIONS_FILE = STATE_DIR / "seen-conversations.json"
SURFACED_RESPONSES_FILE = STATE_DIR / "surfaced-responses.json"


def _read_state_json(path: Path):
    """A state file in the resident's space, read with the resident's access
    (so a link at its name reaches nothing the resident could not read) and
    parsed; None when it is absent. Raises OSError when it exists but could
    not be read, so a caller never saves an empty result over real data."""
    text = _rio.read_text(path)
    if text is None:
        if os.path.lexists(path):
            raise OSError(f"could not read {path}")
        return None
    return json.loads(text)


def _str_map(data, path: Path) -> dict:
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def load_seen_messages() -> set:
    data = _read_state_json(SEEN_MESSAGES_FILE)
    # An empty object is the empty set: scripts/install/setup.sh seeded this
    # file as {} on installs made before it wrote [].
    if data is None or data == {}:
        return set()
    if not isinstance(data, list):
        raise ValueError(f"{SEEN_MESSAGES_FILE}: expected a JSON list")
    return {x for x in data if isinstance(x, str)}


def save_seen_messages(seen: set):
    _atomic.write_text(SEEN_MESSAGES_FILE, json.dumps(list(seen)), mode=0o664)


def load_seen_conversations() -> dict:
    """Map of conversation_id -> last seen datetime ISO string."""
    data = _read_state_json(SEEN_CONVERSATIONS_FILE)
    return {} if data is None else _str_map(data, SEEN_CONVERSATIONS_FILE)


def save_seen_conversations(seen: dict):
    _atomic.write_text(SEEN_CONVERSATIONS_FILE, json.dumps(seen), mode=0o664)


def load_surfaced_responses() -> dict:
    """Map of conversation_id → last surfaced message timestamp (ISO string).

    Migrates from the old format (list of IDs) automatically.
    """
    data = _read_state_json(SURFACED_RESPONSES_FILE)
    if data is None:
        return {}
    if isinstance(data, list):
        # Migrate: old format was a list of conversation IDs.
        # Use empty string so any new message will be newer.
        return {cid: "" for cid in data if isinstance(cid, str)}
    return _str_map(data, SURFACED_RESPONSES_FILE)


def save_surfaced_responses(surfaced: dict):
    _atomic.write_text(SURFACED_RESPONSES_FILE, json.dumps(surfaced, indent=2), mode=0o664)


def filter_to_delta(messages: list, seen_ids: set) -> tuple[list, set]:
    """
    Split messages into new (unseen) and return updated seen set.
    Returns (new_messages, updated_seen_set).
    """
    new_msgs = [m for m in messages if m.get("id") not in seen_ids]
    updated_seen = seen_ids | {m["id"] for m in messages if m.get("id")}
    return new_msgs, updated_seen


def filter_conversations_delta(
    dropped_threads: list, seen_convs: dict
) -> tuple[list, dict]:
    """
    Only return dropped threads with new activity since last check.
    """
    new_dropped = []
    updated_convs = dict(seen_convs)

    for thread in dropped_threads:
        conv_id = thread.get("conversation_id", "")
        received = thread.get("received", "")
        last_seen = seen_convs.get(conv_id, "")

        if received > last_seen:
            new_dropped.append(thread)
            updated_convs[conv_id] = received

    return new_dropped, updated_convs


def suppress_closed_conversations(items: list, label: str) -> list:
    """Drop derived items whose conversation the user already CLOSED in the
    ledger, unless the message arrived after the closure (genuinely new
    inbound). This is the anti-re-derivation gate: without it, unarchived
    inbox artifacts of a closed conversation become "new" obligations the
    next morning."""
    try:
        closed = _ledger_mod.get_closed_conversation_times()
    except Exception as e:
        print(f"  suppress_closed_conversations skipped ({e})", file=sys.stderr)
        return items
    if not closed:
        return items
    kept, dropped_n = [], 0
    for it in items:
        closed_at = closed.get(it.get("conversation_id", ""))
        if closed_at and (it.get("received", "") or "") <= closed_at:
            dropped_n += 1
            continue
        kept.append(it)
    if dropped_n:
        print(f"  {label}: suppressed {dropped_n} item(s) from conversations "
              f"already closed in the ledger", file=sys.stderr)
    return kept


# -------------------------------------------------------------------
# Sent-reply cross-referencing
# -------------------------------------------------------------------
# The ledger filter above only knows about items the user (or bot)
# explicitly closed. A reply the user dashed off from his phone closes
# nothing. These helpers match surfaced items against actual outbound
# mail: same conversation, or, for a reply that starts a fresh thread,
# same counterparty plus the same prefix-stripped subject.


def build_sent_reply_index(sent: list) -> dict:
    """Index outbound mail three ways: conversation_id -> latest sent time,
    (recipient, normalized subject) -> latest sent time, and recipient ->
    the latest mail to them (time and subject), whatever the thread."""
    conv_times: dict = {}
    pair_times: dict = {}
    recip_latest: dict = {}
    for m in sent:
        ts = m.get("sentDateTime") or m.get("receivedDateTime", "")
        if not ts:
            continue
        cid = m.get("conversationId")
        if cid and ts > conv_times.get(cid, ""):
            conv_times[cid] = ts
        subj = _norm_subject(m.get("subject", ""))
        for recip in (m.get("toRecipients") or []) + (m.get("ccRecipients") or []):
            addr = (recip.get("emailAddress") or {}).get("address", "").lower()
            if not addr:
                continue
            if ts > (recip_latest.get(addr) or {}).get("at", ""):
                recip_latest[addr] = {"at": ts, "subject": (m.get("subject") or "")[:120]}
            if subj:
                key = (addr, subj)
                if ts > pair_times.get(key, ""):
                    pair_times[key] = ts
    return {"conv": conv_times, "pair": pair_times, "recip": recip_latest}


def split_replied_items(items: list, reply_index: dict, source: str) -> tuple:
    """Partition items into (still_open, handled_by_reply).

    An item is handled when the user's latest outbound to that thread or
    counterparty is NEWER than the inbound that surfaced the item. Newer
    inbound than the reply keeps the item open (they answered back).

    Mail to the same sender in ANOTHER thread after their message is not
    a reply, but the briefing must not present the ask as untouched news
    either: the item stays open and carries `wrote_to_since` (when, and
    the subject), for the writer to say "you wrote to X since"."""
    still_open, handled = [], []
    for it in items:
        received = it.get("received", "") or ""
        replied_at, match = "", ""
        counterparty = (it.get("from") or "").lower()
        t = reply_index["conv"].get(it.get("conversation_id", ""), "")
        if t and t > received:
            replied_at, match = t, "same-conversation"
        else:
            subj = _norm_subject(it.get("subject", ""))
            if counterparty and subj:
                t = reply_index["pair"].get((counterparty, subj), "")
                if t and t > received:
                    replied_at, match = t, "recipient+subject"
        if not replied_at and counterparty:
            latest = (reply_index.get("recip") or {}).get(counterparty) or {}
            if latest.get("at", "") > received:
                it["wrote_to_since"] = {"at": latest["at"], "subject": latest.get("subject", "")}
        if replied_at:
            handled.append({
                "subject": it.get("subject", ""),
                "from": it.get("from", ""),
                "from_name": it.get("from_name", ""),
                "received": received,
                "replied_at": replied_at,
                "match": match,
                "source": source,
                **{k: it[k] for k in ("keep_level", "kept_level") if it.get(k)},
            })
        else:
            still_open.append(it)
    return still_open, handled


# -------------------------------------------------------------------
# Chat mention reconciliation
# -------------------------------------------------------------------
def annotate_chat_mentions(items: list, chat_messages: list) -> int:
    """Tag briefing items already being discussed in the EA channel.

    Matching is deliberately conservative: the counterparty's name (a
    token of 4+ chars) or two significant subject words must appear in a
    recent message. Tagged items carry the matching snippet so the
    briefing can say "already in play in the chat" instead of re-raising."""
    tagged = 0
    prepared = []
    for msg in chat_messages or []:
        text = (msg.get("text") or "").lower()
        if text:
            prepared.append((text, msg))
    if not prepared:
        return 0
    for it in items:
        name_tokens = [t for t in re.split(r"\W+", (it.get("from_name") or "").lower())
                       if len(t) >= 4]
        subj_tokens = [t for t in re.split(r"\W+", _norm_subject(it.get("subject", "")))
                       if len(t) >= 5]
        for text, msg in prepared:
            name_hit = any(t in text for t in name_tokens)
            subj_hits = sum(1 for t in subj_tokens if t in text)
            if name_hit or subj_hits >= 2:
                it["mentioned_in_chat"] = {
                    "sender": msg.get("sender", ""),
                    "ts": msg.get("ts", "") or msg.get("timestamp", ""),
                    "snippet": (msg.get("text") or "")[:160],
                }
                tagged += 1
                break
    return tagged


# -------------------------------------------------------------------
# Deterministic priority queue
# -------------------------------------------------------------------
# Ranking is computed here, in code, so "what needs doing today" is a
# property of the data, not of prompt wording.
_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], 1)}


def _place_in_year(d: datetime, now: datetime) -> datetime:
    """The year of a date that was written with none: the one that puts it
    at most 90 days back, else ahead. "January 5" seen in November is next
    year; "December 30" seen on January 2 was three days ago, not a date
    next December."""
    if (now - d).days > 90:
        return d.replace(year=d.year + 1)
    if (d - now).days > 275:
        return d.replace(year=d.year - 1)
    return d


def _parse_deadline_date(text: str) -> "datetime | None":
    """Best-effort parse of extracted deadline strings ('August 15',
    'Aug 15, 2026', '8/15', '8/15/26'). Returns tz-aware UTC or None."""
    if not text:
        return None
    now = datetime.now(timezone.utc)
    t = text.strip().lower().rstrip(".,")
    m = re.match(r"([a-z]+)\s+(\d{1,2})(?:,?\s*(\d{4}))?$", t)
    if m and (m.group(1)[:3] in {k[:3] for k in _MONTHS} or m.group(1) in _MONTHS):
        month = next((v for k, v in _MONTHS.items()
                      if k == m.group(1) or k[:3] == m.group(1)[:3]), None)
        if month:
            year = int(m.group(3)) if m.group(3) else now.year
            try:
                d = datetime(year, month, int(m.group(2)), tzinfo=timezone.utc)
                return d if m.group(3) else _place_in_year(d, now)
            except ValueError:
                return None
    m = re.match(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?$", t)
    if m:
        year = now.year
        if m.group(3):
            year = int(m.group(3))
            if year < 100:
                year += 2000
        try:
            d = datetime(year, int(m.group(1)), int(m.group(2)),
                         tzinfo=timezone.utc)
            return d if m.group(3) else _place_in_year(d, now)
        except ValueError:
            return None
    return None


def _parse_ledger_deadline(value) -> "datetime | None":
    """Parse a ledger row's `deadline` field to a tz-aware UTC date.

    Rows written by the EA use 'YYYY-MM-DD', but the column is free
    text: it can be absent, empty, an ISO timestamp, or prose ('TBD',
    'end of the month'). The briefing is an unattended cron job, so a
    bad value returns None and never raises.
    """
    if not isinstance(value, str):
        return None
    t = value.strip()
    if not t:
        return None
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ]|$)", t)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)),
                            int(m.group(3)), tzinfo=timezone.utc)
        except ValueError:
            return None
    # Hand-written entries sometimes carry 'Aug 31' or '8/31'; reuse the
    # same free-text parser the email deadline path uses.
    return _parse_deadline_date(t)


def _title(text, limit: int) -> str:
    """A ledger description in a fixed width: ledger.brief_title (a
    word-boundary cut with an ellipsis), imported here to keep the
    module's import order."""
    import ledger
    return ledger.brief_title(text or "", limit)


def _user_zone():
    """The user's zone (user_tz.py: the profile, the scheduling
    preferences, then the system's zone). The briefing's day is the
    user's, never the machine's."""
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None   # astimezone(None): the system's zone


def _user_today(days: int = 0) -> str:
    """The user's date, `days` from now, 'YYYY-MM-DD'."""
    return (datetime.now(_user_zone()) + timedelta(days=days)).strftime("%Y-%m-%d")


def _event_local_day(e: dict) -> str:
    """The event's start date on the user's clock, 'YYYY-MM-DD'. Graph's
    calendar view prints UTC wall-clock with no offset (timeZone "UTC");
    an all-day event's date is its own date."""
    st = e.get("start") or {}
    raw = str(st.get("dateTime") or "")
    if e.get("isAllDay") or len(raw) < 19:
        return raw[:10]
    try:
        from zoneinfo import ZoneInfo
        zone = str(st.get("timeZone") or "UTC")
        src = timezone.utc if zone.upper() == "UTC" else ZoneInfo(zone)
    except Exception:
        src = timezone.utc
    m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$", raw)
    try:
        if m and m.group(2):
            off = "+00:00" if m.group(2) == "Z" else m.group(2)
            dt = datetime.fromisoformat(m.group(1) + off)
        else:
            dt = datetime.fromisoformat(raw[:19]).replace(tzinfo=src)
        return dt.astimezone(_user_zone()).strftime("%Y-%m-%d")
    except ValueError:
        return raw[:10]


def _close_proposals(obligations: list) -> list[dict]:
    """The open rows that carry a close proposal, for the briefing."""
    out = []
    for ob in obligations or []:
        prop = ob.get("close_proposal")
        if isinstance(prop, dict):
            out.append({"id": ob.get("id"), "description": _title(ob.get("description"), 160),
                        "why": (prop.get("why") or "")[:200], "since": prop.get("first_at") or ""})
    return out[:20]


def _onboarding_question() -> dict | None:
    """The first-week question of the day (preprocessor/onboarding.py),
    recorded as asked, or None: the bank is done, the questions are off,
    today's is still open, or the lookup failed."""
    try:
        import onboarding
        rows = onboarding.next_questions(count=1)
    except Exception as e:
        print(f"  Onboarding question skipped: {e}", file=sys.stderr)
        return None
    return rows[0] if rows else None


def _mark_parked(obligations: list) -> None:
    """Stamp `parked_until` on every row a future follow_up_after or
    snooze_until parks, so the briefing writer sees in the row itself
    that it must not be raised yet."""
    for ob in obligations or []:
        until = _ledger_mod.parked_until(ob)
        if until:
            ob["parked_until"] = until


def _owner_words(rows: list) -> None:
    """Each row's `owner_said` as the briefing file carries it: the owner's
    word on its item, read live (item_context.attach_words), his own words
    only; and its notes without the copy of that word carry_owner_decisions
    put first in them, so no reader of the file takes a copy for his word.
    The rows in memory only: the ledger is not written."""
    ic = _ledger_mod._item_context()
    ic.attach_words(rows, lane="briefing_file", compact=True)
    for ob in rows or []:
        if isinstance(ob, dict) and ob.get("notes"):
            ob["notes"] = ic.own_notes(ob["notes"])


def _mark_keep(rows: list) -> None:
    """Stamp each row from mail kept from hosted models with its keep
    level (keep_gate: its labels and the owner's mail records, failing
    closed): `keep_level`, and `kept_level` in plain words. Every lane
    that reads the briefing sees which rows stay on the owner's own
    model; a scheduled lane's draft on one is refused in code
    (draft_gate). A row of ordinary mail gets no stamp."""
    try:
        import keep_gate
        import privacy_rules
        keep_gate.annotate(rows or [])
    except Exception as e:
        print(f"  Keep levels: not stamped ({str(e)[:120]})", file=sys.stderr)
        return
    for ob in rows or []:
        if ob.get("keep_level") == "full":
            ob.pop("keep_level", None)
        elif ob.get("keep_level"):
            ob["kept_level"] = privacy_rules.plain(ob["keep_level"])


def _mark_rows(entries: list, key: str = "id") -> list:
    """The entries of a list that names ledger rows by a few of their
    fields (closed lately, lapsed, looks done, merged), each with the keep
    level of its whole row, as _mark_keep stamps it: such an entry holds no
    label and no person of its own. `key` is the field with the row's id."""
    import keep_gate
    import privacy_rules
    at = keep_gate.row_levels([e.get(key) for e in entries or []])
    for e in entries or []:
        level = keep_gate.stricter(e.get("keep_level") or "", at.get(str(e.get(key)), "local"))
        if level != "full":
            e.update(keep_level=level, kept_level=privacy_rules.plain(level))
    return entries


def _staged_drafts(msgs: list) -> list[dict]:
    """The Drafts folder as the briefing lists it, each draft with the keep
    level its thread and the people it goes to give it."""
    out = [{"subject": m.get("subject", ""), "created": m.get("receivedDateTime", ""),
            "conversation_id": m.get("conversationId", ""), "id": m.get("id", "")} for m in msgs]
    held = [{"conversation_id": m.get("conversationId", ""), "source_message_id": m.get("id", ""),
             "to": m.get("toRecipients") or [], "cc": m.get("ccRecipients") or []} for m in msgs]
    _mark_keep(held)
    for draft, h in zip(out, held):
        draft.update({k: h[k] for k in ("keep_level", "kept_level") if h.get(k)})
    return out


def _woken(entries: list) -> list[dict]:
    """The snoozed messages that came back, as the briefing lists them,
    each with the keep level its mail, its sender and its ledger row give
    it."""
    out = [{k: e[k] for k in ("description", "message_id", "conversation_id", "ledger_id", "from_email", "from_name")
            if e.get(k)} for e in entries]
    _mark_keep(out)
    _mark_rows([e for e in out if e.get("ledger_id")], "ledger_id")
    return out


def _mark_receipts(travel: list, inbox: list) -> list:
    """The travel findings, each with the keep level of every receipt it
    names (`receipt_levels`, in the order of `receipt_subjects`): a lane's
    copy leaves out the subjects of the kept ones (item_context.
    briefing_view)."""
    ids = {i for f in travel for i in f.get("receipt_message_ids") or []}
    if not ids:
        return travel
    import keep_gate
    levels = keep_gate.levels([{**keep_gate.people(m), "from_name": keep_gate._name(m), "id": m["id"],
                                "source_message_id": m["id"], "conversation_id": m.get("conversationId", "")}
                               for m in inbox if m.get("id") in ids])
    for f in travel:
        f["receipt_levels"] = [levels.get(i, "local") for i in f.get("receipt_message_ids") or []]
    return travel


_CLOCK_TIME_RE = re.compile(
    r"\b(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?))(?:\s*(?:MT|MDT|MST|ET|PT|CT))?", re.IGNORECASE)


def _unparks_today(ob: dict, today) -> bool:
    """True when follow_up_after or snooze_until names today's date."""
    for field in ("follow_up_after", "snooze_until"):
        raw = str(ob.get(field) or "").strip()[:10]
        if len(raw) == 10 and raw == today.isoformat():
            return True
    return False


def _clock_time_in(text: str) -> str:
    """The first clock time written in `text` ('10:00am', '7:30 p.m.'), or ''."""
    m = _CLOCK_TIME_RE.search(text or "")
    return re.sub(r"\s+", "", m.group(1)).lower() if m else ""


def _case_view(open_obligations: list, mail=None) -> dict:
    """The work cases the briefing shows, letters and every other kind
    (case_surface.briefing_view; `mail`, the run's new inbox messages,
    gives each case its news), {} without the store or on any failure:
    the briefing goes on as if there were none."""
    try:
        return _case_surface.briefing_view(open_obligations, mail=mail)
    except Exception as e:
        print(f"  Work cases skipped: {str(e)[:160]}", file=sys.stderr)
        return {}


def without_held(rows: list, deadlines: list, stale: list, today) -> tuple[list, list, list]:
    """(rows, deadline items, stale rows) less what the owner holds: each
    row ledger.is_held says he holds on `today` (his local date), any other
    row on its thread, and the deadline mail on those threads (read from
    the whole inbox, so it is no new mail). The rows kept lose their hold
    record: a hold that ended is no fact for a lane."""
    held = {o.get("id") for o in rows or [] if _ledger_mod.is_held(o, today)}
    convs = {o.get("conversation_id") for o in rows or [] if o.get("id") in held and o.get("conversation_id")}
    if held:
        print(f"  Held by the owner: {len(held)} row(s) left out of the lists", file=sys.stderr)
    keep = [o for o in rows or [] if o.get("id") not in held and o.get("conversation_id") not in convs]
    old = [o for o in stale or [] if o.get("id") not in held and not (o.get("conversation_id")
                                                                       and o["conversation_id"] in convs)]
    # A hold that ended is history: the lanes read the row as any other.
    for o in keep + old:
        o.pop(_ledger_mod.HOLD, None)
    return keep, [d for d in deadlines or [] if not (d.get("conversation_id") and d["conversation_id"] in convs)], old


def briefing_rows(open_obligations: list, today_top: list, cap: int = 30) -> list:
    """The open rows the briefing JSON carries: the rows today_top names
    first, in its order, then the rest in theirs, `cap` in all. The lanes
    see only this slice, so a ranked row cut from it is a ranked row the
    briefing can never show."""
    ranked = [t.get("ref") for t in today_top or [] if t.get("ref")]
    by_id = {o.get("id"): o for o in open_obligations if o.get("id")}
    head = [by_id[r] for r in dict.fromkeys(ranked) if r in by_id]
    taken = {o.get("id") for o in head}
    return (head + [o for o in open_obligations if o.get("id") not in taken])[:cap]


def build_today_top(needs_resp: list, dropped: list, deadlines: list,
                    rsvps: list, obligations: list, vip_senders: list,
                    cap: int = 5, floor: int = 30) -> tuple:
    """Score every actionable item and return (today_top, everything_else).

    today_top: at most `cap` items scoring >= `floor`, each with a
    human-readable reason string. everything_else: one-liners for the
    rest, so the briefing can digest instead of enumerate."""
    now = datetime.now(timezone.utc)
    vips = {v.lower() for v in (vip_senders or [])}
    scored = []

    def add(it, source, title, ref, score, reasons, counterparty=""):
        # The item's keep level goes with it: an entry here holds none of
        # the fields the keep check reads.
        scored.append({
            "source": source,
            "title": title,
            "ref": ref,
            "counterparty": counterparty,
            "score": score,
            "reason": "; ".join(reasons),
            **{k: it[k] for k in ("keep_level", "kept_level") if it.get(k)},
        })

    for it in needs_resp or []:
        score, reasons = 0, []
        if it.get("from", "").lower() in vips:
            score += 25; reasons.append("VIP sender")
        if it.get("user_is_direct_recipient"):
            score += 15
        if it.get("user_is_cc_only"):
            score -= 20; reasons.append("CC only")
        days = it.get("days_in_inbox", 0) or 0
        score += min(days * 2, 20)
        if days >= 5:
            reasons.append(f"waiting {days}d")
        score += min((it.get("response_signals", 0) or 0) * 3, 15)
        if it.get("importance") == "high":
            score += 10; reasons.append("marked high importance")
        if it.get("mentioned_in_chat"):
            score += 10; reasons.append("already discussed in the EA channel")
        if not reasons:
            reasons.append("needs a reply")
        add(it, "needs_response", it.get("subject", ""), it.get("message_id", ""),
            score, reasons, it.get("from_name") or it.get("from", ""))

    for it in dropped or []:
        score, reasons = 10, ["dropped thread"]
        if it.get("from", "").lower() in vips:
            score += 25; reasons.append("VIP sender")
        days = it.get("days_stale", 0) or 0
        score += min(days * 2, 20)
        if days:
            reasons.append(f"stale {days}d")
        if it.get("user_is_cc_only"):
            score -= 20
        add(it, "dropped_thread", it.get("subject", ""), it.get("message_id", ""),
            score, reasons, it.get("from_name") or it.get("from", ""))

    for it in deadlines or []:
        score, reasons = 15, []
        due = _parse_deadline_date(it.get("extracted_date", ""))
        if it.get("owed_to_user"):
            # A date the user set for other people. Their replies are not
            # the user's overdue work; keep it in the digest, out of the
            # queue.
            when = f" by {due:%b %-d}" if due else ""
            add(it, "deadline", it.get("subject", ""), it.get("message_id", ""),
                5, [f"your own ask{when}; answers owed to you"],
                it.get("from_name") or it.get("from", ""))
            continue
        if it.get("answered_at"):
            # The user wrote in this thread after the reminder: its date
            # is history, and a row that carries the thread has its own.
            add(it, "deadline", it.get("subject", ""), it.get("message_id", ""),
                5, [f"you replied {str(it['answered_at'])[:10]}"],
                it.get("from_name") or it.get("from", ""))
            continue
        if due:
            days_left = (due - now).days
            if days_left < 0:
                score += 100; reasons.append(f"OVERDUE since {due:%b %-d}")
            elif days_left <= 2:
                score += 60; reasons.append(f"due {due:%b %-d} ({days_left}d)")
            elif days_left <= 7:
                score += 25; reasons.append(f"due {due:%b %-d}")
            else:
                reasons.append(f"due {due:%b %-d} (not urgent yet)")
        else:
            reasons.append(f"deadline: {it.get('deadline_text', '')[:40]}")
        add(it, "deadline", it.get("subject", ""), it.get("message_id", ""),
            score, reasons, it.get("from_name") or it.get("from", ""))

    for it in rsvps or []:
        add(it, "rsvp", it.get("subject", ""), it.get("message_id", ""),
            20, ["RSVP pending"], it.get("from_name") or it.get("from", ""))

    # Obligation scoring reads the DATE, not the entry type. Proximity
    # credit mirrors the email deadline path above, so the two paths rank
    # a given due date the same way.
    today = now.date()
    local_today = now.astimezone(_user_zone()).date()
    ask_days = _ledger_mod.reply_ladder()["ask"]
    for ob in obligations or []:
        if ob.get("status") in ("snoozed", "follow_up", "completed"):
            continue
        # A future follow_up_after or snooze_until parks the row: it is
        # not actionable yet, so it never enters the queue or the digest,
        # whatever its deadline says.
        if _ledger_mod.parked_until(ob, local_today):
            continue
        # A row that looks done waits on the user's one-click confirm
        # (closure.py); it goes on the "Looks done?" line, not the queue.
        if isinstance(ob.get("close_proposal"), dict):
            continue
        # The thread ends on the user's own question: the next move is the
        # other side's, for ledger.WAITING_DAYS; the post lists it as waiting.
        if _ledger_mod.waiting_on_reply(ob, local_today):
            continue
        # Others owe it and ask nothing of him before their date; or it is
        # one item with the row it was merged into, which ranks for both.
        if _ledger_mod.waiting_off_list(ob, local_today) or ob.get("merged_into"):
            continue
        score, reasons = 5, []
        unanswered = _ledger_mod.unanswered_since(ob, local_today)
        if unanswered:
            reasons.append(f"no answer to your question since {unanswered}")
        # A row parked until today was parked FOR today: the day its
        # window opens is its day, deadline field or not. A clock time in
        # the description is the moment itself and rides along in the
        # reason so the writer can put it first with the time.
        unparks = _unparks_today(ob, local_today)
        if unparks:
            score += 60
            at = _clock_time_in(ob.get("description") or "")
            reasons.append(f"window opens today{' at ' + at if at else ''}")
        due = _parse_ledger_deadline(ob.get("deadline"))
        spent = _ledger_mod.date_spent(ob, local_today) if due else ""
        if spent:
            # The date passed, but it is not overdue work: a meeting that
            # has happened, or a reminder the user wrote back on after
            # its date. The row keeps its place; the date earns nothing.
            reasons.append(f"its {due:%b %-d} date passed; {spent}")
        elif due:
            # Ledger deadlines are dates, not instants, so compare whole
            # days. Otherwise anything due today reads as overdue by
            # -1 from mid-morning onward.
            days_left = (due.date() - today).days
            if days_left < 0:
                # The email path gives a flat +100 here, which works for
                # mail because a message stops arriving once it is dead.
                # A ledger row three weeks past due is usually blocked,
                # not urgent, so overdue enters the same band as "due
                # now" and earns a small premium per day late; priority
                # and staleness order the band.
                late = -days_left
                score += 60 + min(late * 3, 15)
                reasons.append(f"OVERDUE since {due:%b %-d} ({late}d late)")
            elif days_left == 0:
                score += 60; reasons.append(f"due TODAY ({due:%b %-d})")
            elif days_left <= 2:
                score += 60; reasons.append(f"due {due:%b %-d} ({days_left}d)")
            elif days_left <= 7:
                score += 25; reasons.append(f"due {due:%b %-d}")
            else:
                reasons.append(f"due {due:%b %-d} (not urgent yet)")
        elif ob.get("type") == "deadline":
            # No usable date, but the entry declares itself a deadline.
            # Keep the legacy flat credit for that case only: it is the
            # one place where the type still carries information the
            # date field does not.
            score += 40; reasons.append("ledger deadline (no date on entry)")
        # Free-text column like `deadline`: 'high' and 'low' are what the
        # EA writes, everything else (absent, 'normal', junk) is neutral.
        priority = str(ob.get("priority") or "").strip().lower()
        if priority == "high":
            score += 15; reasons.append("high priority")
        elif priority == "low":
            score -= 10
        stale = ob.get("days_stale", 0) or 0
        # A reply's age runs from the other side's last message, not from
        # the day the row was written. From the reply ladder's last rung
        # (ledger.reply_ladder, which the `reply.ladder` setting can move)
        # it is today's work: the credit lifts it to the floor, under
        # anything due or overdue.
        owed = _ledger_mod.reply_age(ob, local_today, _user_zone()) \
            if _ledger_mod.reply_owed(ob) else None
        if owed is not None:
            stale = owed
        score += min(stale * 2, 20)
        # He wrote to these people in another thread since their message
        # (ledger.elsewhere): the reply may be done there, so the row is
        # not called a reply owed and gets no ladder credit.
        there = _ledger_mod.elsewhere(ob) if owed is not None else None
        if there:
            reasons.append(f"reply owed? {_ledger_mod.elsewhere_note(there, _user_zone())}")
        elif owed is not None and owed >= ask_days:
            score += 15; reasons.append(f"reply owed for {owed}d")
        elif stale >= 5:
            reasons.append(f"open {stale}d without action")
        if not reasons:
            reasons.append("open obligation")
        add(ob, "obligation", _title(ob.get("description"), 100), ob.get("id", ""),
            score, reasons)

    scored.sort(key=lambda x: x["score"], reverse=True)
    today_top = [s for s in scored if s["score"] >= floor][:cap]
    top_refs = {s["ref"] for s in today_top}
    everything_else = [
        {"source": s["source"], "title": s["title"][:80], "score": s["score"],
         **{k: s[k] for k in ("keep_level", "kept_level") if s.get(k)}}
        for s in scored if s["ref"] not in top_refs
    ]
    return today_top, everything_else


# -------------------------------------------------------------------
# Configuration – customize these for your workflow
# -------------------------------------------------------------------
# VIP senders: emails from these addresses trigger priority alerts
VIP_SENDERS_FILE = EA_DIR / "config" / "vip_senders.txt"

# Scheduling keywords (case-insensitive)
# A request to MOVE a meeting that already exists. Detected as a scheduling
# request like the rest, and tagged kind="reschedule" so the proactive lane
# runs the reschedule brief (find the meeting, weigh the sender's history)
# instead of proposing from scratch.
RESCHEDULE_KEYWORDS = [
    r"reschedul", r"move (?:our|the|this|that) (?:meeting|call|1:1|one[- ]on[- ]one|chat|sync)",
    r"push (?:it|this|that|our meeting|our call)?\s*(?:back|out|to)",
    r"postpone", r"bump (?:our|the|this) (?:meeting|call)",
    r"no longer works?", r"doesn'?t work (?:for me )?(?:any ?more|now|after all)",
    r"(?:can'?t|cannot|won'?t be able to|unable to) make (?:it|our|the|that|this)",
    r"(?:something|a conflict|an? (?:appointment|meeting)) (?:came|has come) up",
    r"(?:a )?conflict (?:with|on|at) (?:our|the|that|this)",
    r"(?:different|another|new|later|earlier) (?:time|day|slot)",
    r"shift (?:our|the|this) (?:meeting|call)",
]
RESCHEDULE_PATTERN = re.compile("|".join(RESCHEDULE_KEYWORDS), re.IGNORECASE)

SCHEDULING_KEYWORDS = [
    "when are you free", "when are you available", "available times",
    "schedule a meeting", "find a time", "book a time",
    "can we meet", "let's meet", "doodle", "when2meet", "calendly",
    "would .* work for you", "what times work", "check your availability",
    "schedule a call", "set up a meeting", "open on your calendar",
    "on your calendar", "check your calendar", "send a calendar invite",
    "calendar invite", "still work for you", "still free",
    "are you still (?:free|available)",
    r"(?:%2F|\b)cal\.com(?:/|%2F)[\w.-]+(?:/|%2F)[\w.-]+",
] + RESCHEDULE_KEYWORDS
SCHEDULING_PATTERN = re.compile(
    "|".join(SCHEDULING_KEYWORDS), re.IGNORECASE
)


def classify_scheduling_kind(text: str) -> str:
    """"reschedule" when the mail asks to move a meeting that exists,
    else "new". The proactive lane branches on it."""
    return "reschedule" if RESCHEDULE_PATTERN.search(text or "") else "new"

# Past-tense / completed scheduling — NOT a request, skip these.
# Catches: "I scheduled a meeting", "thank you for filling out the when2meet",
# "meeting is scheduled for Tuesday", "I went ahead and scheduled", etc.
SCHEDULING_DONE_PATTERNS = re.compile(
    r"|".join([
        r"(?:i|we|i've|we've|i\s+have|we\s+have)\s+(?:already\s+|went\s+ahead\s+and\s+)?scheduled",
        r"(?:has|have)\s+been\s+scheduled",
        r"(?:is|are)\s+scheduled\s+for",
        r"meeting\s+(?:is|has\s+been)\s+set",
        r"(?:thank|thanks)\s+.{0,30}(?:filled|filling)\s+out",
        r"(?:filled|already\s+filled)\s+out\s+the\s+(?:when2meet|doodle|whenisgood|calendly|timeful|poll)",
        r"already\s+scheduled",
        r"went\s+ahead\s+and\s+(?:scheduled|booked|set\s+up)",
    ]),
    re.IGNORECASE,
)

# Priority alerts: what fires and why (priority_alerts.py, the install's
# `priority_alerts.mode`). The urgency words fire only in the "all" mode.
import priority_alerts as _priority_alerts

# Receipt / reimbursement indicators
RECEIPT_KEYWORDS = [
    "receipt", "invoice", "confirmation", "itinerary", "booking",
    "reservation", "hotel", "flight", "airfare", "uber", "lyft",
    "expense", "reimbursement", "travel authorization",
]
RECEIPT_PATTERN = re.compile("|".join(RECEIPT_KEYWORDS), re.IGNORECASE)

# The words of the install's kind of work (role_vocabulary.py): grant and
# agency keywords, and the publishers and subject phrases of automated mail
# beyond the built-in ones below. A vocabulary with no grant keywords never
# marks a thread as grant work.
_VOCAB = _vocab.load()
GRANT_KEYWORDS = list(_VOCAB["grant_keywords"])
GRANT_PATTERN = (re.compile("|".join(GRANT_KEYWORDS), re.IGNORECASE)
                 if GRANT_KEYWORDS else None)


def load_vip_senders() -> set:
    if VIP_SENDERS_FILE.exists():
        return {
            line.strip().lower()
            for line in VIP_SENDERS_FILE.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        }
    return set()


# -------------------------------------------------------------------
# Thread drop detection
# -------------------------------------------------------------------
def _is_list_mail(m: dict) -> bool:
    """Mail from a list named in list-digests.json belongs to the
    list-digest agent, which posts a summary and archives it. It is never
    a reply owed, a dropped thread, a deadline or a priority alert."""
    try:
        import list_digest
        return list_digest.is_list_mail(m)
    except Exception:
        return False


_REPLY_PREFIX_RE = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|sv|tr)\s*:\s*)+", re.IGNORECASE)


def _norm_subject(subject: str) -> str:
    """Subject with every reply/forward prefix stripped, lowercased and
    whitespace-collapsed: the key that joins a thread's messages when the
    conversation id is missing."""
    s = _REPLY_PREFIX_RE.sub("", subject or "")
    return " ".join(s.lower().split())


def _user_started_threads(sent: list) -> tuple[dict, dict]:
    """(by conversation id, by normalized subject) -> the earliest time
    the user sent a message with a BARE subject, i.e. opened the thread."""
    by_conv: dict[str, str] = {}
    by_subject: dict[str, str] = {}
    for s in sent or []:
        subject = s.get("subject") or ""
        if _REPLY_PREFIX_RE.match(subject):
            continue
        ts = s.get("sentDateTime") or s.get("receivedDateTime") or ""
        if not ts:
            continue
        cid = s.get("conversationId") or ""
        if cid and (cid not in by_conv or ts < by_conv[cid]):
            by_conv[cid] = ts
        key = _norm_subject(subject)
        if key and (key not in by_subject or ts < by_subject[key]):
            by_subject[key] = ts
    return by_conv, by_subject


def _user_last_sent_by_conv(sent: list) -> dict[str, str]:
    """conversation id -> the latest time the user sent in that thread."""
    out: dict[str, str] = {}
    for s in sent or []:
        cid = s.get("conversationId") or ""
        ts = s.get("sentDateTime") or s.get("receivedDateTime") or ""
        if cid and ts and ts > out.get(cid, ""):
            out[cid] = ts
    return out


def detect_dropped_threads(
    inbox: list, sent: list, stale_days: int = 3
) -> list:
    """
    Find threads where:
    - Last message was inbound (in inbox)
    - No sent reply in the same conversation since
    - Older than stale_days
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)

    # Index: conversationId -> latest sent datetime
    sent_by_conv = {}
    for m in sent:
        conv = m.get("conversationId")
        if not conv:
            continue
        dt = datetime.fromisoformat(
            m["receivedDateTime"].replace("Z", "+00:00")
        )
        if conv not in sent_by_conv or dt > sent_by_conv[conv]:
            sent_by_conv[conv] = dt

    # Check inbox threads
    dropped = []
    seen_convs = set()
    for m in inbox:
        conv = m.get("conversationId")
        if not conv or conv in seen_convs:
            continue
        seen_convs.add(conv)
        if _is_list_mail(m):
            continue

        received = datetime.fromisoformat(
            m["receivedDateTime"].replace("Z", "+00:00")
        )
        if received > cutoff:
            continue  # Too recent to be "dropped"

        # Was there a sent reply after this message?
        last_sent = sent_by_conv.get(conv)
        if last_sent and last_sent >= received:
            continue  # We replied

        # Skip drafts, read-receipts, noreply
        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )
        if any(skip in from_addr for skip in [
            "noreply", "no-reply", "mailer-daemon", "postmaster",
            "notifications", "donotreply"
        ]):
            continue

        # Detect To/CC — is the user directly addressed or just CC'd?
        to_addrs = [r.get("emailAddress", {}).get("address", "").lower()
                    for r in m.get("toRecipients", [])]
        cc_addrs = [r.get("emailAddress", {}).get("address", "").lower()
                    for r in m.get("ccRecipients", [])]
        user_is_to = any(USER_EMAIL == a for a in to_addrs) if USER_EMAIL else True
        user_is_cc_only = (not user_is_to and
                           any(USER_EMAIL == a for a in cc_addrs)) if USER_EMAIL else False

        days_stale = (datetime.now(timezone.utc) - received).days

        # Categorize
        preview = m.get("bodyPreview", "") + " " + m.get("subject", "")
        category = "response_needed"
        if RECEIPT_PATTERN.search(preview):
            category = "reimbursement"
        elif GRANT_PATTERN and GRANT_PATTERN.search(preview):
            category = "grant_action"
        elif SCHEDULING_PATTERN.search(preview):
            category = "scheduling"

        dropped.append({
            "message_id": m["id"],
            "conversation_id": conv,
            "subject": m.get("subject", "(no subject)"),
            "from": from_addr,
            "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
            "to": to_addrs,
            "cc": cc_addrs,
            "user_is_direct_recipient": user_is_to,
            "user_is_cc_only": user_is_cc_only,
            "received": m["receivedDateTime"],
            "days_stale": days_stale,
            "has_attachments": m.get("hasAttachments", False),
            "category": category,
            "importance": m.get("importance", "normal"),
            "is_flagged": m.get("flag", {}).get("flagStatus") == "flagged",
            "body_preview": m.get("bodyPreview", "")[:500],
        })

    # Sort by staleness descending
    dropped.sort(key=lambda x: x["days_stale"], reverse=True)
    return dropped


# -------------------------------------------------------------------
# Writing style analysis
# -------------------------------------------------------------------
def analyze_writing_style(sent: list) -> dict:
    """
    Extract the user's email writing patterns from sent mail.
    Returns greeting/closing preferences, avg length, and per-contact style.
    Zero extra API calls -- uses the sent mail already fetched.
    """
    # Common greetings and closings to detect
    GREETING_PATTERNS = [
        (r"^Hey (\w+)", "Hey {name},"),
        (r"^Hi (\w+)", "Hi {name},"),
        (r"^Hello (\w+)", "Hello {name},"),
        (r"^Dear (\w+)", "Dear {name},"),
        (r"^Good (?:morning|afternoon|evening)", "Good {time},"),
    ]
    CLOSING_PATTERNS = [
        "best", "cheers", "thanks", "thank you", "regards",
        "sincerely", "all the best", "take care", "warmly",
    ]

    # Per-contact accumulator
    contact_data = defaultdict(lambda: {
        "greetings": [], "closings": [], "lengths": [],
        "has_contractions": 0, "has_exclamation": 0, "count": 0,
    })
    all_greetings = []
    all_closings = []
    all_lengths = []
    contraction_count = 0
    total_count = 0

    for m in sent:
        preview = m.get("bodyPreview", "").strip()
        if not preview or len(preview) < 20:
            continue

        # Identify primary recipient
        to_list = m.get("toRecipients", [])
        if not to_list:
            continue
        recip_addr = to_list[0].get("emailAddress", {}).get("address", "").lower()

        total_count += 1
        word_count = len(preview.split())
        all_lengths.append(word_count)

        cd = contact_data[recip_addr]
        cd["count"] += 1
        cd["lengths"].append(word_count)

        # Detect greeting (first line)
        first_line = preview.split("\n")[0].strip().rstrip(",")
        for pat, fmt in GREETING_PATTERNS:
            if re.match(pat, first_line, re.IGNORECASE):
                all_greetings.append(fmt)
                cd["greetings"].append(fmt)
                break

        # Detect closing (last few lines)
        lines = [l.strip() for l in preview.split("\n") if l.strip()]
        for line in lines[-3:]:
            line_lower = line.rstrip(",.!").lower()
            for closing in CLOSING_PATTERNS:
                if line_lower == closing or line_lower.startswith(closing + ","):
                    all_closings.append(closing.title())
                    cd["closings"].append(closing.title())
                    break

        # Formality markers
        has_contraction = bool(re.search(
            r"\b(don't|can't|won't|wouldn't|shouldn't|couldn't|isn't|aren't|I'm|I'll|I've|it's|that's|there's|we're|they're)\b",
            preview, re.IGNORECASE
        ))
        if has_contraction:
            contraction_count += 1
            cd["has_contractions"] += 1
        if "!" in preview:
            cd["has_exclamation"] += 1

    if total_count == 0:
        return {}

    # Compute defaults
    def most_common(lst):
        if not lst:
            return None
        counts = defaultdict(int)
        for item in lst:
            counts[item] += 1
        return max(counts, key=counts.get)

    avg_len = sum(all_lengths) // len(all_lengths) if all_lengths else 80
    rate = contraction_count / total_count
    try:
        from style_profiles import contraction_guidance
    except ImportError:
        from preprocessor.style_profiles import contraction_guidance

    # Build per-contact profiles (only for contacts with 3+ emails)
    per_contact = {}
    for addr, cd in contact_data.items():
        if cd["count"] < 3:
            continue
        avg_contact_len = sum(cd["lengths"]) // len(cd["lengths"])
        greeting = most_common(cd["greetings"])
        closing = most_common(cd["closings"])

        # Infer tone from formality markers
        contraction_rate = cd["has_contractions"] / cd["count"]
        if contraction_rate > 0.5:
            tone = "casual"
        elif contraction_rate > 0.2:
            tone = "casual-professional"
        else:
            tone = "formal"

        per_contact[addr] = {
            "greeting": greeting,
            "closing": closing,
            "avg_length": avg_contact_len,
            "sample_count": cd["count"],
            "tone": tone,
        }

    return {
        "default_greeting": most_common(all_greetings) or "Hi {name},",
        "default_closing": most_common(all_closings) or "Best,",
        "avg_length_words": avg_len,
        "contraction_rate": round(rate, 2),
        "contractions": contraction_guidance(rate),
        "per_contact": per_contact,
    }


# The remote record's scheduling kinds that make a request of the lane.
# "confirmation" is the other side accepting a time the user offered: the
# keyword pass never sees it (the user has written to that thread), and it
# is the moment an invite and a confirming reply are due. The model also
# writes it for mail that only confirms something (a talk slot, a room,
# attendance), so a record's confirmation counts only when the user's own
# Sent mail in the thread offered the time it names.
RECORD_SCHED_KINDS = ("request", "proposes-times", "reschedule", "confirmation")


def _sched_description(kind: str, subject: str) -> str:
    lead = {"reschedule": "Reschedule request: ", "confirmation": "Time accepted: ",
            "proposes-times": "Times proposed: "}.get(kind or "", "Scheduling request: ")
    return lead + (subject or "")[:80]


def _sent_with_bodies(days: int = 14) -> list:
    """The user's Sent mail with bodies, for the thread-state pass: an
    offer of times is longer than a preview. Empty when Graph is not
    reachable; the pass then finds nothing, and of the record pass only
    the acceptances wait for a run that reads the offer."""
    try:
        return graph.get_sent(days_back=days, full_body=True)
    except Exception as e:
        print(f"  sent bodies not read ({e}); the thread-state pass is skipped", file=sys.stderr)
        return []


UNPLACED_OFFER = "You named your times on their clock, so check which hour they mean."


def detect_scheduling_requests(inbox: list, sent: list, gate=None, sent_full: list | None = None) -> list:
    """Find emails that contain scheduling requests we haven't responded to.

    Two passes: the keyword list over the preview (a thread the user has
    already written to is skipped there), then, with a mail gate, the
    remote records: a message whose record says it is scheduling (an
    acceptance of a time the user offered, times proposed back, a request
    the list misses) is a request too, also in a thread the user has
    written to, as long as it arrived after the user's last message there.
    A record item carries the record's `offered_times` and `ask`. A record
    that says nothing is owed (state fyi or awaiting-reply, no reply
    needed) adds nothing.

    A third pass needs no model: where the user's own last message in a
    thread names clock times (sched_thread_state), an inbound after it
    that names one of them, or the day of only one of them, is an
    acceptance (kind "confirmation", the one time) and one that names
    other times is a counter ("proposes-times"). `sent_full` is the Sent
    mail with bodies; with a gate and none given it is fetched once. The
    record and third passes also read a reply an Outlook rule filed
    outside the Inbox, in a conversation the user offered times in
    (_replies_elsewhere).

    An acceptance needs the user's offer: a record's "confirmation" stays
    only when this pass agrees, or when a time the record names is one
    the user offered in that thread. Otherwise it is dropped here, and the
    message stays an ordinary mail item. When the record alone chose one
    of several offered times, the item keeps its kind with a `handoff`
    reason: a thread reads it, code stages nothing.

    A grounded acceptance leaves with `acceptance`: the event code stages
    for it, or the reason a thread must decide (sched_acceptance); a reply
    that names several offered times or other times, or an offered time
    with a doubt ("works if we can use Zoom"), leaves with its `handoff`
    reason and an `acceptance` that carries that reason and no event, so
    neither filter of queue_scheduling loses it (mail_gate.acceptances,
    register_new_scheduling_requests)."""
    sent_convs = {m.get("conversationId") for m in sent if m.get("conversationId")}
    requests_found = []
    import mail_privacy as _mp

    for m in inbox:
        preview = (m.get("bodyPreview", "") + " " + m.get("subject", "")).lower()
        if not SCHEDULING_PATTERN.search(preview):
            continue
        # Skip if the email reports scheduling is DONE, not requesting it
        if SCHEDULING_DONE_PATTERNS.search(preview):
            continue
        # Skip if we already replied
        if m.get("conversationId") in sent_convs:
            continue
        from_addr = m.get("from", {}).get("emailAddress", {}).get("address", "")
        if any(skip in from_addr.lower() for skip in ["noreply", "no-reply", "notifications"]):
            continue

        requests_found.append({
            "message_id": m["id"],
            "conversation_id": m.get("conversationId", ""),
            "subject": m.get("subject", ""),
            "from": from_addr,
            "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
            "received": m["receivedDateTime"],
            "body_preview": m.get("bodyPreview", "")[:500],
            "kind": classify_scheduling_kind(preview),
        })

    if gate is not None and sent_full is None:
        sent_full = _sent_with_bodies()
    import sched_thread_state as _sts
    offers = _sts.offers_from_sent(sent_full) if sent_full else {}
    # A reply an Outlook rule filed outside the Inbox, in a conversation the
    # user offered times in, counts for the two passes that read replies.
    inbox = list(inbox) + _replies_elsewhere(inbox, offers, gate)

    if gate is not None and getattr(gate, "on", False):
        sent_times: dict = {}
        for m in sent:
            cid = m.get("conversationId")
            ts = m.get("sentDateTime") or m.get("receivedDateTime", "")
            if cid and ts > sent_times.get(cid, ""):
                sent_times[cid] = ts
        have = {r["message_id"] for r in requests_found}
        for m in inbox:
            mid = m.get("id", "")
            if not mid or mid in have:
                continue
            if _mp.CALENDAR_RESPONSE_SUBJECT.match(m.get("subject") or ""):
                continue  # Outlook's own meeting response, not an ask
            rec = gate.record_fields({"message_id": mid, "conversation_id": m.get("conversationId", "")})
            if not rec or rec.get("scheduling") not in RECORD_SCHED_KINDS:
                continue
            if not rec.get("needs_reply") and rec.get("state") not in _mp.ACTION_STATES:
                continue  # a notice, a reminder, an update: nothing is owed
            conv = m.get("conversationId", "")
            if conv and (m.get("receivedDateTime", "") or "") <= sent_times.get(conv, ""):
                continue  # the user wrote after it: answered
            from_addr = m.get("from", {}).get("emailAddress", {}).get("address", "")
            if any(skip in from_addr.lower() for skip in ["noreply", "no-reply", "notifications"]):
                continue
            kind = rec.get("scheduling")
            requests_found.append({
                "message_id": mid,
                "conversation_id": conv,
                "subject": m.get("subject", ""),
                "from": from_addr,
                "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
                "received": m.get("receivedDateTime", ""),
                "body_preview": m.get("bodyPreview", "")[:500],
                "kind": kind if kind in ("reschedule", "confirmation", "proposes-times") else "new",
                "offered_times": [str(t) for t in (rec.get("offered_times") or [])],
                "ask": str(rec.get("ask") or "")[:300],
                "from_record": True,
            })

    import invite_offer as _io
    slots: dict = {}
    if offers:
        have = {r["message_id"]: r for r in requests_found}
        for m in inbox:
            mid, conv = m.get("id", ""), m.get("conversationId", "")
            offer = offers.get(conv)
            if not mid or not offer or (m.get("receivedDateTime", "") or "") <= offer["at"]:
                continue
            if _mp.CALENDAR_RESPONSE_SUBJECT.match(m.get("subject") or ""):
                continue
            from_addr = m.get("from", {}).get("emailAddress", {}).get("address", "")
            if any(skip in from_addr.lower() for skip in ["noreply", "no-reply", "notifications"]):
                continue
            try:
                state, picks, others = _sts.classify_reply(m.get("bodyPreview", "") or "", offer["times"] or offer["unplaced"],
                                                           today=_sts.day_of(m), at=_sts._dt(m.get("receivedDateTime")))
            except Exception as e:  # one message's reading never stops the others
                print(f"  message {mid[-8:]} not read for a time: {type(e).__name__}", file=sys.stderr)
                continue
            handoff = ""
            if not offer["times"]:
                # Another time they name may be on either clock: a thread reads it.
                if state == "none" and not _io.says_yes_to_a_day(_sts.new_text(m.get("bodyPreview", "") or "")):
                    continue
                kind, times, handoff = "proposes-times", [t["start"] for t in others], UNPLACED_OFFER
                note = "Answered times that the user named on their clock."
            elif state == "accepted":
                kind, times, note = "confirmation", [picks[0]["start"]], f"Accepted {picks[0]['start']}, one of the times the user offered."
                slots[mid] = picks[0]
            elif state in ("counter", "several", "unsure"):
                kind, times, note = "proposes-times", [t["start"] for t in (picks + others)], "Named other times than the user offered."
                if state == "unsure":
                    note = "Named a time the user offered, and did not simply say yes to it."
                    handoff = "They named a time you offered, but not with a plain yes."
                else:
                    handoff = (f"They named {len(picks)} of the times you offered." if state == "several"
                               else "They named a time you did not offer.")
            else:
                continue
            prior = have.get(mid)
            if state == "unsure" and prior is not None and prior["kind"] == "confirmation" and picks[0].get("limit") \
                    and len(offer["times"]) == 1 and _sts.match_offered(prior["offered_times"], [dict(offer["times"][0], end=None)]):
                continue  # "Tuesday after 2 PM works" for the one time offered, 2:15 PM: the record's yes settles it
            if prior is not None:
                # The record pass found it too: the thread's own times win,
                # and the two agree or the item says they do not.
                # A yes to another hour that the text gives no full time for
                # ("Tuesday after 3 PM works") leaves the record's own times.
                prior["offered_times"] = times or [t for t in prior.get("offered_times") or []
                                                   if offer["times"] and _sts.match_offered([t], offer["times"]) is None]
                prior["kind"] = kind
                prior["offered_match"] = (state == "accepted")
                if handoff:
                    prior["handoff"] = handoff
                continue
            requests_found.append({
                "message_id": mid, "conversation_id": conv, "subject": m.get("subject", ""),
                "from": from_addr, "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
                "received": m.get("receivedDateTime", ""), "body_preview": m.get("bodyPreview", "")[:500],
                "kind": kind, "offered_times": times, "ask": note, "from_state": True,
                "offered_match": state == "accepted", **({"handoff": handoff} if handoff else {}),
            })

    words = {m.get("id"): _sts.new_text(m.get("bodyPreview", "") or "") for m in inbox if m.get("id")}
    grounded = []
    for r in requests_found:
        offer = offers.get(r.get("conversation_id") or "")
        if r.get("kind") == "confirmation" and offer and not offer["times"] and offer["at"] < (r.get("received") or ""):
            r.update(kind="proposes-times", offered_times=[], handoff=UNPLACED_OFFER)
        if r.get("kind") == "confirmation" and r.get("from_record") and not r.get("offered_match"):
            pick = (_sts.match_offered(r.get("offered_times"), offer["times"])
                    if offer and offer["at"] < (r.get("received") or "") else None)
            if pick is None:
                continue  # no time the user offered: not an acceptance
            r.update(offered_times=[pick["start"]], offered_match=True)
            at = _sts._dt(r.get("received")) or datetime.now(timezone.utc)
            if _io.refuses(words.get(r["message_id"], ""), pick, at, _sts._tz()):
                continue  # their own words say no to it: no acceptance
            if _io.hour_open(words.get(r["message_id"], ""), pick, at, _sts._tz()):
                r["handoff"] = "They named a time you offered, but not with a plain yes."
            elif _io.off_our_clock(words.get(r["message_id"], ""), False, _sts._tz(), at):
                r["handoff"] = "They named the time on another clock."
            elif _io.another_hour(words.get(r["message_id"], ""), pick, offer["times"], at, _sts._tz()):
                r["handoff"] = "They named a time you did not offer."
            elif len(offer["times"]) > 1:
                # Their words name none of the times; the record alone chose
                # one of several. A thread reads it; code stages nothing.
                r["handoff"] = "Their reply names no day or time, and you offered several."
            else:
                slots[r["message_id"]] = pick
        grounded.append(r)
        if r.get("handoff"):
            # An answer to the user's offer that code cannot settle passes
            # every filter an acceptance passes, so a thread or a row says it.
            r["acceptance"] = {"event": None, "why": r["handoff"], "notes": [], "answer": True}
    _plan_acceptances(grounded, slots, offers, {m.get("id"): m for m in inbox if m.get("id")})
    return grounded


ELSEWHERE_DAYS = 2
_ELSEWHERE_FIELDS = ("id", "subject", "from", "toRecipients", "ccRecipients", "receivedDateTime", "sentDateTime",
                     "bodyPreview", "conversationId", "isDraft", "parentFolderId")


def _fetch_reply(message_id: str, conversation_id: str, received: str) -> dict:
    """One reply's fields from the mail client: by its id (a rule files a
    message before the record store reads it, so the id holds), else from
    its conversation by the minute it arrived (a message moved by hand
    has a new id). {} when neither finds it. Tests replace this."""
    get = getattr(graph, "get_message_fields", None)
    if get is not None:
        try:
            m = get(message_id, _ELSEWHERE_FIELDS) or {}
            if m.get("id"):
                return m
        except Exception:
            pass
    conv_get = getattr(graph, "get_conversation_fields", None)
    if conv_get is None or not conversation_id:
        return {}
    try:
        for m in conv_get(conversation_id, _ELSEWHERE_FIELDS) or []:
            if str(m.get("receivedDateTime") or "")[:16] == str(received or "")[:16]:
                return m
    except Exception:
        pass
    return {}


def _replies_elsewhere(inbox: list, offers: dict, gate, now: datetime | None = None) -> list:
    """The replies of the last ELSEWHERE_DAYS days that came after the
    user's offer in its conversation, whose record calls them an
    acceptance ("confirmation"), but that the Inbox fetch does not have:
    an Outlook rule filed them in a folder, or they were moved before a
    run saw them. The record store knows every inbound message, wherever
    it sits (mail_privacy's tick reads them all), so the gate's index names
    them; one the acceptance log has handled is not read again. [] without
    a gate or an offer."""
    index = getattr(gate, "index", None) if gate is not None and getattr(gate, "on", False) else None
    if not offers or not isinstance(index, dict):
        return []
    have = {m.get("id") for m in inbox or []}
    now = now or getattr(gate, "now", None) or datetime.now(timezone.utc)
    since = (now - timedelta(days=ELSEWHERE_DAYS)).isoformat()
    user = getattr(gate, "user", set()) or set()
    handled = None
    out = []
    for conv, offer in offers.items():
        for rec in (index.get("by_conv") or {}).get(conv) or []:
            mid, received = rec.get("id") or "", str(rec.get("received") or "")
            if rec.get("status") != "ok" or (rec.get("result") or {}).get("scheduling") != "confirmation":
                continue
            if not mid or mid in have or rec.get("own") or str(rec.get("from") or "").lower() in user:
                continue
            if _iso_key(received) < _iso_key(since) or _iso_key(received) <= _iso_key(offer.get("at") or ""):
                continue
            if handled is None:
                handled = _acceptances_handled()
            if mid in handled or f"{conv}|{received[:16]}" in handled:
                continue
            m = _fetch_reply(mid, conv, received)
            if m.get("id") and m.get("id") not in have and not m.get("isDraft") and m.get("conversationId") == conv:
                have.add(m["id"])
                out.append(m)
    return out


def _acceptances_handled() -> set:
    """The message ids and conversation|minute keys the acceptance log has
    staged, handed off or found existing."""
    try:
        import sched_acceptance as _acc
        recs = _acc._store_read()
    except Exception:
        return set()
    return {str(r.get(k) or "") for r in recs for k in ("message_id", "key") if r.get(k)}


def _iso_key(s: str) -> str:
    """An ISO time as a sortable UTC string ('' stays '')."""
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()


def _plan_acceptances(items: list, slots: dict, offers: dict, inbox_by_id: dict, ctx: dict | None = None,
                      now: datetime | None = None) -> None:
    """Give each grounded acceptance its `acceptance`: the event code
    stages for it, or the reason it cannot (sched_acceptance.build_event).
    The offer's and the reply's text are read here and kept out of the
    item; a failure leaves the item as it was, for the model thread."""
    want = [r for r in items if r.get("kind") == "confirmation" and r.get("offered_match")
            and r.get("message_id") in slots]
    if not want:
        return
    try:
        import sched_acceptance as _acc
        import sched_thread_state as _sts
        ctx = ctx or _acc.context()
    except Exception as e:
        print(f"  acceptances not planned: {e}", file=sys.stderr)
        return
    for r in want:
        m = inbox_by_id.get(r["message_id"]) or {}
        offer = offers.get(r.get("conversation_id") or "")
        if not offer:
            continue
        reply = {"from": r.get("from") or "", "from_name": r.get("from_name") or "",
                 "to": _sts.addrs(m, "to"), "cc": _sts.addrs(m, "cc"),
                 "subject": r.get("subject") or "", "text": _sts.new_text(m.get("bodyPreview") or "")}
        try:
            r["acceptance"] = _acc.build_event(slots[r["message_id"]], offer=offer, reply=reply, ctx=ctx,
                                               conversation_id=r.get("conversation_id") or "", now=now)
        except Exception as e:
            print(f"  acceptance {r['message_id'][-8:]} not planned: {e}", file=sys.stderr)


PROACTIVE_QUEUE_FILE = STATE_DIR / "scheduling-proactive-queue.json"
PROACTIVE_QUEUE_MAX_AGE_H = 72


def register_new_scheduling_requests(scheduling: list) -> list:
    """The requests the ledger has not seen: add each as a sched- row (so
    it never re-notifies) and return them. Shared by the hourly
    scheduling check and the ten-minute intake, so a request is opened
    once whichever sees it first.

    An answer to the user's offer (an `acceptance` key) is the exception: the
    intake's needs-response pass runs first and may already hold the
    message on the thread's response row. The answer still goes on, once
    (sched_acceptance.seen), with that row as its `row_id`, so the invite
    is staged, or the thread opens, and the row records it."""
    known_ids = _ledger_mod.get_all_source_message_ids()
    new = []
    staged_before = None
    for s in scheduling:
        if s["message_id"] not in known_ids:
            new.append(s)
            continue
        if not isinstance(s.get("acceptance"), dict):
            continue
        import sched_acceptance as _acc
        if staged_before is None:
            staged_before = _acc._store_read()
        if _acc.seen(s, staged_before):
            continue
        rows = _ledger_mod.entry_ids_for_message(s["message_id"])
        if rows:
            s["row_id"] = rows[0]
        new.append(s)
    for s in new:
        if s.get("row_id"):
            continue
        notes = s.get("body_preview", "")[:300]
        if s.get("offered_times"):
            notes = f"Times named: {', '.join(s['offered_times'][:6])}. " + (s.get("ask") or notes)
        s["row_id"] = f"sched-{s['message_id'][-12:]}"
        _ledger_mod.add_entry(
            entry_id=s["row_id"],
            entry_type="scheduling",
            description=_sched_description(s.get("kind"), s["subject"]),
            from_email=s.get("from", ""),
            from_name=s.get("from_name", ""),
            source_message_id=s["message_id"],
            notes=notes[:500],
            actor="detector:scheduling",
        )
    return new


def lane_scheduling(found: list, gate) -> list:
    """The scheduling detector's items as the scheduling lane takes them:
    what the gate passes, and the answers to the user's offer it leaves
    out (mail_gate.Gate.acceptances: a reply the record calls FYI, and kept
    mail whose invite code stages or whose row says what is open, with no
    text)."""
    passed = gate.items(found)
    extra = getattr(gate, "acceptances", None)
    if callable(extra):
        passed += extra(found, passed)
    return passed


def _whole_words(message_id: str) -> str:
    """One message's own words from its whole body, since a preview is cut;
    "" when it cannot be read."""
    import sched_thread_state as _sts
    try:
        return _sts.new_text(((graph.get_message_full(message_id) or {}).get("body") or {}).get("content") or "")
    except Exception as e:
        print(f"  message {message_id[-8:]} not read: {e}", file=sys.stderr)
        return ""


def queue_scheduling(found: list, gate) -> tuple[list, int]:
    """Register the new scheduling requests, stage the invite for each
    grounded acceptance (sched_acceptance.stage, no model), and merge
    the rest into the bot's proactive queue. (new requests, queue length).
    An acceptance whose invite is on the calendar or waits for Create
    already leaves first, with no row and no thread
    (sched_acceptance.quiet_existing).
    With no scheduling channel no thread opens and no card is posted, so
    nothing is staged and the requests register as before. A request that a
    rule the user stated keeps private, with no local model to work on it,
    gets its row alone: no model turn takes it (mail_gate.Gate.held_level)."""
    items = lane_scheduling(found, gate)
    private = [s for s in items if s.get("keep_level")] if getattr(gate, "levels", None) is not None else []
    for s in private:
        s.pop("acceptance", None)
    items = [s for s in items if s not in private]
    if not sched_channel_configured():
        items = [{k: v for k, v in s.items() if k != "acceptance"} for s in items if not s.get("kept")]
    else:
        try:
            import sched_acceptance as _acc
            items = _acc.quiet_existing(items, whole=_whole_words)
        except Exception as e:
            print(f"  existing invites not checked: {e}", file=sys.stderr)
    new = register_new_scheduling_requests(items)
    try:
        import sched_acceptance as _acc
        new = _acc.stage(new)
    except Exception as e:
        print(f"  acceptances not staged: {e}", file=sys.stderr)
        for s in new:
            s.pop("acceptance", None)
        new = [s for s in new if not s.get("kept")]
    queued = write_proactive_queue(new)
    return new + register_new_scheduling_requests(private), queued


def sched_channel_configured(chat: dict | None = None) -> bool:
    """Is a dedicated scheduling channel configured for the chat frontend?
    On the web chat alone, its Scheduling channel unless the web block says
    `"sched": false` (ea_config.web_sched_on); on Slack, EA_SCHED_CHANNEL_ID."""
    if chat is None:
        try:
            import ea_config
            chat = ea_config.get_chat()
        except Exception:
            chat = {}
    frontend = chat.get("frontend") or "slack"
    if frontend == "web":
        return _ea_config.web_sched_on(chat)
    return bool(os.environ.get("EA_SCHED_CHANNEL_ID", "").strip())


def write_proactive_queue(reqs: list, path: Path | None = None,
                          now: datetime | None = None) -> int:
    """Merge new scheduling requests into the bot's proactive queue.

    The bot opens each queued request once (it keeps a seen set keyed by
    conversation id), so the queue is a union by conversation id, never an
    overwrite: two writers minutes apart (intake, then the hourly check)
    must not drop an entry the bot has not read yet. Entries older than
    PROACTIVE_QUEUE_MAX_AGE_H fall off. Only written when a scheduling
    channel is configured. Returns the queue length."""
    if not sched_channel_configured():
        return 0
    path = path or PROACTIVE_QUEUE_FILE
    now = now or datetime.now(timezone.utc)
    # Read with the resident's access (resident_io refuses a link or a hard
    # link at the name): the merge is written back into the resident's state
    # directory, so the read must not hand this process a file only the
    # owner may read.
    try:
        text = _rio.read_text(path)
        existing = json.loads(text) if text else []
        if not isinstance(existing, list):
            existing = []
    except Exception:
        existing = []
    merged: dict = {}
    for r in existing + list(reqs or []):
        if not isinstance(r, dict):
            continue
        key = r.get("conversation_id") or r.get("message_id") or ""
        if not key:
            continue
        try:
            age_h = (now - datetime.fromisoformat(
                str(r.get("received", "")).replace("Z", "+00:00"))).total_seconds() / 3600
        except Exception:
            age_h = 0.0
        if age_h > PROACTIVE_QUEUE_MAX_AGE_H:
            continue
        merged[key] = r
    out = list(merged.values())
    _atomic.write_json(path, out, indent=None)
    return len(out)


# -------------------------------------------------------------------
# Priority email detection
# -------------------------------------------------------------------
def detect_priority_emails(
    inbox: list, vip_senders: set, sent: list = None, hours_back: int = 4,
    mode: str | None = None,
) -> list:
    """Find high-priority emails from recent hours: those whose triggers
    fire in `mode` (priority_alerts.MODES; None reads the install's). Each
    row names its triggers and the plain words for them (`reason`).

    If sent is provided, skip emails in conversations the user already replied
    to, unless new inbound arrived after the latest sent timestamp. Outlook's
    auto-generated "Accepted:" calendar-acceptance message lands in the sent
    folder too, so accepting an invite also counts as closing the thread.
    """
    mode = mode or _priority_alerts.mode()
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours_back)

    sent_conv_times: dict = {}
    if sent:
        for s in sent:
            cid = s.get("conversationId")
            if cid:
                ts = s.get("sentDateTime") or s.get("receivedDateTime", "")
                if ts > sent_conv_times.get(cid, ""):
                    sent_conv_times[cid] = ts

    priority = []

    for m in inbox:
        received = datetime.fromisoformat(
            m["receivedDateTime"].replace("Z", "+00:00")
        )
        if received < cutoff:
            continue
        if _is_list_mail(m):
            continue

        conv = m.get("conversationId")
        if conv and conv in sent_conv_times:
            if m.get("receivedDateTime", "") <= sent_conv_times[conv]:
                continue

        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )
        trigs = _priority_alerts.triggers(m, vip_senders)
        is_vip = "vip" in trigs
        is_urgent = any(t == "importance" or t.startswith("kw:") for t in trigs)
        is_flagged = "flag" in trigs

        if _priority_alerts.fires(trigs, mode):
            priority.append({
                "message_id": m["id"],
                "conversation_id": conv or "",
                "subject": m.get("subject", ""),
                "from": from_addr,
                "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
                "received": m["receivedDateTime"],
                "body_preview": m.get("bodyPreview", "")[:500],
                "is_vip": is_vip,
                "is_urgent": is_urgent,
                "is_flagged": is_flagged,
                "importance": m.get("importance", "normal"),
                "triggers": trigs,
                "reason": _priority_alerts.reason(trigs),
            })

    return priority


# -------------------------------------------------------------------
# Receipt / travel expense detection
# -------------------------------------------------------------------
def detect_unreimbursed_travel(
    inbox: list, sent: list, calendar_events: list
) -> list:
    """
    Cross-reference travel-related emails/attachments against calendar
    to find trips that may not have been reimbursed.
    """
    # Find calendar events that look like travel
    travel_events = []
    for e in calendar_events:
        subj = (e.get("subject", "") or "").lower()
        loc = (e.get("location", {}).get("displayName", "") or "").lower()
        if any(kw in subj + " " + loc for kw in [
            "travel", "flight", "conference", "workshop", "visit",
            "ttx", "exercise", "summit", "symposium", "meeting"
        ]):
            travel_events.append(e)

    # Find receipt-like emails
    receipt_emails = []
    for m in inbox:
        preview = (
            m.get("bodyPreview", "") + " " + m.get("subject", "")
        )
        if RECEIPT_PATTERN.search(preview) and m.get("hasAttachments"):
            receipt_emails.append(m)

    # Check if reimbursement was submitted (look for sent emails about it)
    reimbursement_sent = any(
        RECEIPT_PATTERN.search(m.get("subject", "") + " " + m.get("bodyPreview", ""))
        and any(kw in (m.get("bodyPreview", "") + " " + m.get("subject", "")).lower()
                for kw in ["reimbursement", "expense report", "receipts attached"])
        for m in sent
    )

    findings = []
    if receipt_emails and not reimbursement_sent:
        findings.append({
            "type": "unreimbursed_receipts",
            "receipt_count": len(receipt_emails),
            "related_travel_events": [
                {
                    "subject": e.get("subject", ""),
                    "start": e["start"]["dateTime"][:10],
                    "location": e.get("location", {}).get("displayName", ""),
                }
                for e in travel_events[:5]
            ],
            "receipt_subjects": [
                m.get("subject", "") for m in receipt_emails[:10]
            ],
            "receipt_message_ids": [m["id"] for m in receipt_emails[:10]],
        })

    return findings


# -------------------------------------------------------------------
# Needs-response detection (simpler than dropped threads)
# -------------------------------------------------------------------
def _on_domain(addr: str, domain: str) -> bool:
    """True when the address's host is `domain` or a subdomain of it;
    `notexample.edu` is not on `example.edu`."""
    domain = str(domain or "").strip().lower().lstrip("@")
    addr = str(addr or "").strip().lower()
    if not domain or "@" not in addr:
        return False
    host = addr.rsplit("@", 1)[-1].rstrip(">").strip()
    return host == domain or host.endswith("." + domain)


_LETTER_WORD = re.compile(r"recommend|referee|reference", re.I)


def _asks_for_a_letter(sender: str, subject: str, preview: str) -> bool:
    """A request or reminder for a recommendation letter, by the letter
    rules (case_kinds/letter.py). Portals send them from no-reply
    addresses, yet each one is the user's to answer, so the automated-sender
    filters do not apply. The subject must name it: a portal's other mail
    mentions letters in its text."""
    if not _LETTER_WORD.search(subject) or "you have submitted" in subject.lower():
        return False
    from case_kinds import letter
    got = letter.detect({"subject": subject, "from": sender, "ask": preview}, plugin_senders=((), ()))
    return bool(got) and got["role"] in ("request", "reminder")


def detect_needs_response(inbox: list, sent: list) -> list:
    """
    Emails in the inbox that likely need a response.
    Include-by-default: every unreplied human email is a candidate.
    Automated/newsletter/notification emails are excluded.
    Positive signals determine priority ranking, NOT inclusion.
    """
    user_email = USER_EMAIL

    # Map conversation ID → latest sent datetime (to detect new inbound after reply)
    sent_conv_times = {}
    for m in sent:
        cid = m.get("conversationId")
        if cid:
            ts = m.get("sentDateTime") or m.get("receivedDateTime", "")
            if ts > sent_conv_times.get(cid, ""):
                sent_conv_times[cid] = ts
    sent_convs = set(sent_conv_times.keys())

    # Build set of addresses the user has emailed (known contacts)
    sent_to_addrs = set()
    for s in sent:
        for recip in s.get("toRecipients", []):
            addr = recip.get("emailAddress", {}).get("address", "")
            if addr:
                sent_to_addrs.add(addr.lower())

    vip_senders = load_vip_senders()
    _own_domain = _institution.own_domain()

    # Automated sender patterns (exclude these entirely)
    AUTO_SENDER_PATTERNS = [
        "noreply", "no-reply", "mailer-daemon", "notifications",
        "donotreply", "do-not-reply", "calendar", "teams",
        "bounce", "postmaster", "daemon", "automated",
        "alerts@", "digest@", "updates@",
        "marketing@", "promo@", "news@",
        "support@", "billing@", "service@",
    ]
    # Automated sender domains (full domain match, exclude)
    AUTO_SENDER_DOMAINS = [
        "mail.google.com", "facebookmail.com",
        "linkedin.com", "indeed.com",
        *_VOCAB["automated_sender_domains"],
    ]
    # Automated subject patterns (exclude)
    AUTO_SUBJECT_PATTERNS = [
        "unsubscribe", "newsletter", "weekly digest", "daily digest",
        "out of office", "automatic reply", "auto-reply", "autoreply",
        "your trial", "your subscription",
        # Receipt-shaped confirmations: the system acknowledging YOUR
        # action owes no reply.
        "we received your", "has been received", "request received",
        "approved! your", "has been approved",
        "thank you for submitting", "confirmation of your",
        *_VOCAB["automated_subjects"],
    ]
    # Calendar notification prefixes (exclude)
    CALENDAR_PREFIXES = [
        "accepted:", "declined:", "tentative:", "canceled:",
        "updated invitation:", "invitation:",
    ]

    needs_response = []
    seen_convs = set()

    for m in inbox:
        conv = m.get("conversationId")
        if conv in seen_convs:
            continue
        seen_convs.add(conv)
        if _is_list_mail(m):
            continue

        # Detect To/CC — is the user directly addressed or just CC'd?
        to_addrs = [r.get("emailAddress", {}).get("address", "").lower()
                    for r in m.get("toRecipients", [])]
        cc_addrs = [r.get("emailAddress", {}).get("address", "").lower()
                    for r in m.get("ccRecipients", [])]
        user_is_to = any(user_email == a for a in to_addrs) if user_email else True
        user_is_cc_only = (not user_is_to and
                           any(user_email == a for a in cc_addrs)) if user_email else False

        # Skip conversations we replied to UNLESS there's a newer inbound
        user_already_replied = conv in sent_convs
        if user_already_replied:
            last_sent = sent_conv_times[conv]
            msg_received = m.get("receivedDateTime", "")
            if msg_received <= last_sent:
                continue
            # New inbound after our last reply — this is a new turn

        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )
        subject = m.get("subject", "")
        subject_lower = subject.lower()

        # --- Exclusions: automated/non-human emails ---
        asks_letter = _asks_for_a_letter(from_addr, subject or "", m.get("bodyPreview") or "")
        from_domain = from_addr.split("@")[-1] if "@" in from_addr else ""
        if not asks_letter and (any(pat in from_addr for pat in AUTO_SENDER_PATTERNS)
                                or from_domain in AUTO_SENDER_DOMAINS):
            continue
        if any(pat in subject_lower for pat in AUTO_SUBJECT_PATTERNS):
            continue
        if any(subject_lower.startswith(pfx) for pfx in CALENDAR_PREFIXES):
            continue
        # Delivery status / read receipts
        if m.get("internetMessageHeaders") and not asks_letter:
            headers = {h.get("name", "").lower(): h.get("value", "")
                       for h in m["internetMessageHeaders"]}
            if "x-auto-response-suppress" in headers:
                continue
            if headers.get("auto-submitted", "") not in ("", "no"):
                continue

        # --- Priority scoring (higher = more urgent, but all items included) ---
        preview = m.get("bodyPreview", "")
        preview_lower = preview.lower()
        signals = 1  # baseline: someone emailed you and you haven't replied

        # Content signals
        if "?" in preview:
            signals += 1
        if any(w in preview_lower for w in [
            "please", "could you", "can you", "would you",
            "let me know", "your thoughts", "rsvp", "respond",
            "action required", "needed", "deadline",
        ]):
            signals += 1

        # Metadata signals
        if m.get("importance") == "high":
            signals += 2
        if m.get("flag", {}).get("flagStatus") == "flagged":
            signals += 2

        # Relationship signals
        if from_addr in vip_senders:
            signals += 3
        if _on_domain(from_addr, _own_domain):
            signals += 1
        if from_addr in sent_to_addrs:
            signals += 1  # known contact

        # Direct message (not CC'd to many people)
        to_count = len(m.get("toRecipients", []))
        cc_count = len(m.get("ccRecipients", []))
        if to_count <= 2 and cc_count == 0:
            signals += 1  # personal/direct email

        # Staleness
        received = datetime.fromisoformat(
            m["receivedDateTime"].replace("Z", "+00:00")
        )
        days_old = (datetime.now(timezone.utc) - received).days
        if days_old > 7:
            signals += 2  # old and still in inbox
        if days_old > 14:
            signals += 2  # very old

        needs_response.append({
            "message_id": m["id"],
            "conversation_id": conv,
            "subject": subject,
            "from": from_addr,
            "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
            "to": to_addrs,
            "cc": cc_addrs,
            "user_is_direct_recipient": user_is_to,
            "user_is_cc_only": user_is_cc_only,
            "user_already_replied_in_thread": user_already_replied,
            "received": m["receivedDateTime"],
            "days_in_inbox": days_old,
            "body_preview": preview[:500],
            "importance": m.get("importance", "normal"),
            "response_signals": signals,
        })

    needs_response.sort(key=lambda x: x["response_signals"], reverse=True)
    return needs_response


# -------------------------------------------------------------------
# Group thread detection (for thread-digest skill)
# -------------------------------------------------------------------
# Group lists live in config/group-senders.json; the code ships none.
_GROUP_SENDERS_FALLBACK: dict = {}
GROUP_SENDERS = _load_config_json("group-senders.json", _GROUP_SENDERS_FALLBACK)

# Flatten for fast lookup
_ALL_GROUP_ADDRS = set()
_ADDR_TO_GROUP = {}
for _grp, _addrs in GROUP_SENDERS.items():
    for _a in _addrs:
        _ALL_GROUP_ADDRS.add(_a.lower())
        _ADDR_TO_GROUP[_a.lower()] = _grp


def detect_noisy_group_threads(inbox: list) -> list:
    """Identify group email threads with many replies (reply-all storms).

    Returns threads grouped by group name with message count and last
    activity, so the thread-digest skill can summarize them efficiently.
    """
    # Group by conversationId
    conv_messages: dict[str, list] = defaultdict(list)
    conv_group: dict[str, str] = {}

    for m in inbox:
        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )
        # Check To/CC for group addresses too
        all_addrs = [from_addr]
        for recip in m.get("toRecipients", []):
            all_addrs.append(
                recip.get("emailAddress", {}).get("address", "").lower()
            )
        for recip in m.get("ccRecipients", []):
            all_addrs.append(
                recip.get("emailAddress", {}).get("address", "").lower()
            )

        matched_group = None
        for addr in all_addrs:
            if addr in _ADDR_TO_GROUP:
                matched_group = _ADDR_TO_GROUP[addr]
                break

        if matched_group:
            conv_id = m.get("conversationId", m["id"])
            conv_messages[conv_id].append(m)
            conv_group[conv_id] = matched_group

    # Only surface threads with >= 3 messages (actual noise)
    noisy = []
    for conv_id, messages in conv_messages.items():
        if len(messages) < 3:
            continue
        latest = max(messages, key=lambda x: x.get("receivedDateTime", ""))
        noisy.append({
            "conversation_id": conv_id,
            "group": conv_group[conv_id],
            "subject": latest.get("subject", ""),
            "message_count": len(messages),
            "latest_received": latest.get("receivedDateTime", ""),
            "latest_from": latest.get("from", {}).get("emailAddress", {}).get("name", ""),
            "latest_preview": latest.get("bodyPreview", "")[:300],
        })

    noisy.sort(key=lambda x: x["message_count"], reverse=True)
    return noisy


# -------------------------------------------------------------------
# Deadline extraction (for deadline-watchdog skill)
# -------------------------------------------------------------------
DEADLINE_PATTERN = re.compile(
    r"(?:due|deadline|by|before|submit.+?by|must be completed by|"
    r"respond by|action required|overdue|expir)"
    r"[:\s]*"
    r"(\w+\s+\d{1,2}(?:,?\s*\d{4})?|\d{1,2}/\d{1,2}(?:/\d{2,4})?|"
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+night|\s+morning|\s+evening)?)",
    re.IGNORECASE,
)

# Sender domain -> deadline category. Personal vendors (insurers, banks,
# clubs) belong in config/deadline-senders.json; the code keeps only the
# institutional default: the institution's own domains take the install's
# pack's word for them ("university" in the academic pack, "work" in general).
_DEADLINE_SENDERS_FALLBACK = {d: _packs.fragment("deadline.institution")
                              for d in _institution.domains()}
DEADLINE_SENDERS = _load_config_json("deadline-senders.json", _DEADLINE_SENDERS_FALLBACK)


def detect_deadlines(inbox: list, sent: list | None = None) -> list:
    """Extract emails with deadline signals, categorized by domain.

    One item per conversation (its newest message), and a date the user
    set for OTHER people is marked `owed_to_user`. Otherwise a charge the
    user wrote himself mints one OVERDUE item per reply. `sent` is what
    says who opened the thread; without it nothing is owed_to_user. An
    item the user has answered in its own thread since it arrived carries
    `answered_at`: the charge was met or taken up, so it is not overdue
    work (build_today_top)."""
    root_by_conv, root_by_subject = _user_started_threads(sent or [])
    last_sent = _user_last_sent_by_conv(sent or [])
    best: dict[str, dict] = {}
    order: list[str] = []
    for m in inbox:
        if _is_list_mail(m):
            continue
        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )
        subject = m.get("subject", "")
        preview = m.get("bodyPreview", "")
        combined = f"{subject} {preview}".lower()

        # Check for deadline keywords
        match = DEADLINE_PATTERN.search(combined)
        has_reminder = "reminder" in subject.lower()
        has_action = "action" in subject.lower() or "take action" in combined

        if not (match or has_reminder or has_action):
            continue

        # Categorize by sender domain
        domain = "general"
        for sender_pattern, cat in DEADLINE_SENDERS.items():
            if sender_pattern in from_addr:
                domain = cat
                break

        received = m.get("receivedDateTime", "")
        conv = m.get("conversationId") or m["id"]
        opened = root_by_conv.get(conv) or root_by_subject.get(_norm_subject(subject), "")
        item = {
            "message_id": m["id"],
            "conversation_id": m.get("conversationId", ""),
            "subject": subject,
            "from": from_addr,
            "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
            "received": received,
            "domain": domain,
            "deadline_text": match.group(0) if match else "",
            "extracted_date": match.group(1) if match else "",
            "body_preview": preview[:400],
            "is_reminder": has_reminder,
            # The user opened this thread before the message arrived: the
            # date in it is the user's ask of others, not the user's work.
            "owed_to_user": bool(opened and received and opened < received),
        }
        prev = best.get(conv)
        if prev is None:
            best[conv] = item
            order.append(conv)
        elif received > (prev.get("received") or ""):
            best[conv] = item

    for conv in order:
        item = best[conv]
        answered = last_sent.get(item["conversation_id"]) if item["conversation_id"] else ""
        if answered and answered > (item.get("received") or ""):
            item["answered_at"] = answered
    return [best[c] for c in order]


# -------------------------------------------------------------------
# RSVP / invitation detection (for rsvp-handler skill)
# -------------------------------------------------------------------
RSVP_PATTERN = re.compile(
    r"(?:rsvp|invitation|you(?:'re| are) invited|"
    r"please (?:register|confirm|respond)|"
    r"will you (?:be |attend)|"
    r"can you (?:make it|attend|come))",
    re.IGNORECASE,
)


def detect_pending_rsvps(inbox: list) -> list:
    """Find invitation/RSVP emails that haven't been responded to."""
    rsvps = []
    for m in inbox:
        if _is_list_mail(m):
            continue
        subject = m.get("subject", "")
        preview = m.get("bodyPreview", "")
        combined = f"{subject} {preview}"

        # Calendar invitation emails
        is_calendar_invite = (
            "invitation:" in subject.lower()
            or "invited" in subject.lower()
            or "rsvp" in combined.lower()
        )

        if not (is_calendar_invite or RSVP_PATTERN.search(combined)):
            continue

        from_addr = (
            m.get("from", {}).get("emailAddress", {}).get("address", "").lower()
        )

        rsvps.append({
            "message_id": m["id"],
            # The thread and the people a reply-all reaches: the owner's
            # earlier word on the thread and the reply-all rule read them
            # (draft_gate).
            "conversation_id": m.get("conversationId", ""),
            "subject": subject,
            "from": from_addr,
            "from_name": m.get("from", {}).get("emailAddress", {}).get("name", ""),
            "to": [r.get("emailAddress", {}).get("address", "").lower()
                   for r in m.get("toRecipients") or []],
            "cc": [r.get("emailAddress", {}).get("address", "").lower()
                   for r in m.get("ccRecipients") or []],
            "received": m.get("receivedDateTime", ""),
            "body_preview": preview[:400],
            "is_calendar_invite": "invitation:" in subject.lower(),
        })

    return rsvps


# -------------------------------------------------------------------
# Teams DMs (an owner plugin's verb)
# -------------------------------------------------------------------
def get_teams_dms(days_back: int = 1) -> list:
    """Recent Teams 1:1 DMs, in the shape `graph_actions get-teams-dms`
    prints under "chats". From the owner plugin that declares that verb
    (docs/plugins.md) when one is enabled; otherwise through Graph when the
    app has Chat.Read consent. [] when neither, or when the source fails.
    The keep rules apply before the briefing data holds a chat: a kept one
    is a fixed line with its message count and time (mail_privacy.chats_view)."""
    return _kept_chats_out(_read_teams_dms(days_back))


def _kept_chats_out(chats: list) -> list:
    if not chats:
        return []
    try:
        import mail_privacy
        return mail_privacy.chats_view(chats)
    except Exception as e:
        print(f"  Teams DMs: the keep rules could not be checked, so no chat is shown: {str(e)[:200]}",
              file=sys.stderr)
        return []


def _read_teams_dms(days_back: int) -> list:
    import plugin_verbs
    res = plugin_verbs.call_alias("graph_actions", "get-teams-dms",
                                  ["--days", str(int(days_back))])
    if res is None:
        try:
            return graph.get_graph_teams_chats(days_back=days_back) or []
        except Exception as e:
            print(f"  Teams DMs: the Graph read failed: {str(e)[:200]}", file=sys.stderr)
            return []
    rc, out, err = res
    if rc != 0:
        print(f"  Teams DMs: the plugin verb failed (exit {rc}): {err.strip()[-200:]}",
              file=sys.stderr)
        return []
    try:
        data = json.loads(out or "{}")
    except ValueError:
        return []
    chats = data.get("chats") if isinstance(data, dict) else None
    return chats if isinstance(chats, list) else []


# -------------------------------------------------------------------
# Availability computation
# -------------------------------------------------------------------
# Calendar read failures from the most recent
# compute_merged_availability() call.
LAST_CALENDAR_FETCH_ERRORS: list = []
# The working hours (the wh windows on the EA-Managed calendar) the last
# availability read found, by day (scheduling_engine.compute_free_slots's
# `work_hours`): the briefing carries them, the owner's working hours by day.
LAST_WORK_HOURS: dict = {}


def _mac_not_read(exc) -> dict | None:
    """The `calendar_fetch_errors` entry for a failed read of the calendars
    on this Mac (native_accounts), or None for any other error."""
    import calendar_reads
    import native_accounts
    line = native_accounts.not_read_line(exc)
    return {"account": calendar_reads.MAC_ACCOUNT, "kind": "macos", "error": line, "code": exc.code} if line else None


def _read_calendar(*windows: dict) -> tuple[list, dict | None]:
    """(the calendar view of each window, None). The calendars on a Mac that
    cannot be read give empty views and the entry that says so: the run goes
    on for the mail, and compute_merged_availability offers no time. Every
    other backend's error ends the run."""
    try:
        return [calendar_client.get_calendar_view(**w) for w in windows], None
    except Exception as e:
        entry = _mac_not_read(e)
        if entry is None:
            raise
        return [[] for _ in windows], entry


def _events_ahead(calendar: list, not_read: dict | None) -> int | None:
    """How many events the calendar holds; None when it was not read, which
    is not a calendar with none."""
    return None if not_read else len(calendar)


def compute_merged_availability(
    outlook_events: list,
    days_ahead: int = 14,
    not_read: dict | None = None,
) -> list:
    """
    Free time slots across ALL calendars:
    - Outlook events (passed in)
    - All configured Google Calendar accounts (fetched automatically)

    Delegates to `scheduling_engine.compute_free_slots`, the single
    availability model: working hours, no-meeting blocks and preferences
    come from the tokened events on the EA-Managed calendar, exactly as
    the solver reads them. A second implementation here would publish
    slots the solver rejects.

    A slot is free ONLY if free in ALL calendars. `not_read` is
    _read_calendar's entry when the owner's own calendar was not read: no
    slot is published then.
    """
    # Fetch Google Calendar events for all configured accounts
    google_events = gcal.get_all_events(days_ahead=days_ahead)

    now = datetime.now(timezone.utc)
    try:
        # A plain event on an EA-Managed calendar the Mac holds takes its time.
        own = sched_engine.own_ea_managed_events(now, now + timedelta(days=days_ahead))
        google_events = google_events + (own or [])
        result = sched_engine.compute_free_slots(
            outlook_events=outlook_events,
            google_events=google_events,
            days_ahead=days_ahead,
        )
    except Exception as e:
        # The EA-Managed calendar can be on the Mac too.
        entry = _mac_not_read(e)
        if entry is None:
            raise
        not_read = not_read or entry
        result = {"calendar_fetch_errors": sched_engine.calendar_fetch_errors(), "ea_managed_read": False}
    if not_read:
        result = {**result, "slots": [],
                  "calendar_fetch_errors": [not_read, *result.get("calendar_fetch_errors", [])]}

    # Surface per-account fetch failures instead of silently treating a
    # dead account as "completely free" (which makes the solver propose
    # times over real meetings). Briefing builders copy this into
    # `calendar_fetch_errors`; skills must warn and treat availability
    # as non-authoritative when non-empty.
    global LAST_CALENDAR_FETCH_ERRORS, LAST_WORK_HOURS
    LAST_CALENDAR_FETCH_ERRORS = list(result.get("calendar_fetch_errors", []))
    LAST_WORK_HOURS = dict(result.get("work_hours") or {})
    for err in LAST_CALENDAR_FETCH_ERRORS:
        print(f"  WARNING calendar fetch failed: {err['account']}: "
              f"{err['error']}", file=sys.stderr)
    # The accounts this read could not read (the journal, not the solver's
    # own "no working hours" line) go to the owner's record the status
    # light shows; a good read clears an account (calendar_reads.py). So
    # does an EA-Managed calendar read that found no working hours: its
    # own condition, kept as it was when that calendar's read failed.
    import calendar_reads
    calendar_reads.note("google", sched_engine.calendar_fetch_errors(),
                        no_working_hours=no_working_hours(result),
                        no_ea_calendar=result.get("ea_managed_read", True) is None)
    calendar_reads.note("macos", [{**not_read, "error": not_read["code"]}] if not_read else [])

    return result.get("slots", [])


def no_working_hours(result: dict) -> bool | None:
    """What a compute_free_slots result says of the working hours for the
    owner's record (calendar_reads.note): True when the EA-Managed calendar
    was read and holds no `wh` event, False when it holds one or there is
    no such calendar, None when its read failed."""
    read = result.get("ea_managed_read", True)
    if read is False:
        return None
    return read is True and not result.get("has_wh")


# -------------------------------------------------------------------
# Obligations ledger management (SQLite via ledger.py)
# -------------------------------------------------------------------
import ledger as _ledger_mod
import case_surface as _case_surface
import ea_config as _ea_config
import scheduled_sends as _scheduled_sends_mod


MAIL_ROW_PREFIXES = ("response-", "task-", "deadline-")


def mail_row_kind(item: dict) -> dict:
    """The row a needs-response item becomes: {prefix, type, description,
    deadline, notes}. Without a remote record (the mail switch off) it is
    the response row it always was. With one (enforce), the record's
    state and deadline type it: a dated todo or decision is a `deadline`
    row, an undated one a `task` row, the rest a `response_needed` row.
    A nudge about work the user owes thus tracks the work, not the
    nudge, and archiving the nudge does not close it (only response rows
    are detector rows)."""
    subject = item.get("subject") or "(no subject)"
    rr = item.get("remote_record") if isinstance(item.get("remote_record"), dict) else None
    out = {"prefix": "response-", "type": "response_needed",
           "description": f"Needs response: {subject}", "deadline": "",
           "notes": (item.get("body_preview") or "")[:500]}
    if not rr:
        return out
    state, deadline = rr.get("state"), str(rr.get("deadline") or "")[:10]
    import mail_completion
    mode = mail_completion.response_mode(rr)
    work = mode in mail_completion.WORK_MODES
    owes = work or state in ("todo", "decide")
    # A meeting's date (a reminder, an invitation, a time proposal) is
    # when it happens, not a date the user owes something by: it never
    # mints a deadline row, which would read OVERDUE once the meeting
    # has been held.
    if str(rr.get("scheduling") or "").strip().lower() in _ledger_mod.MEETING_KINDS:
        deadline = ""
    if deadline and (owes or not rr.get("needs_reply")):
        out.update(prefix="deadline-", type="deadline", deadline=deadline,
                   description=f"Due {deadline}: {subject}")
        if _ledger_mod.record_asks_nothing(rr):
            # Nothing is asked of the user, so the date is a chance that
            # closes or an event (a vote, a contest, a talk), not a debt:
            # the row closes itself once the date passes (ledger.lapses).
            out["closes_on"] = "lapse"
    elif owes:
        out.update(prefix="task-", type="task", description=f"Task: {subject}")
    if work:
        out["closes_on"] = "submission" if mode in ("submission", "form") else "manual"
    if rr.get("ask"):
        out["notes"] = (f"{out['notes']} Ask: {str(rr['ask']).strip()}").strip()[:500]
    return out


def _reopen_mail_row_if_newer(entry_id: str, item: dict, kind: dict) -> bool:
    """A thread's row is keyed by the conversation, so a second ask in a
    thread whose row was closed found the id taken and was dropped. When
    the new message arrived after the close, the row opens again on it:
    the new source id, the new ask, the person who sent it, and closure's
    renew record (the close stood; evidence from before the new message
    does not close it again, and evidence after it proposes the close).
    When another person sent it, the row's people gain them and keep the
    first. A message whose record asks nothing, or only for an acknowledgement
    (ledger.record_courtesy_only), opens nothing."""
    row = _ledger_mod.get_entry(entry_id)
    if not row or row.get("status") not in ("completed", "closed"):
        return False
    import cases
    if cases.is_case_row(row):
        # A work case's row ends on its delivery; a later mail in its
        # thread (a thank-you, a reminder) is the cases' to read
        # (ingest_letters), never a reopen.
        return False
    closed_at = row.get("closed_at") or row.get("updated_at") or ""
    received = item.get("received", "") or ""
    if not received or received <= closed_at:
        return False
    if _ledger_mod.record_courtesy_only(item.get("remote_record")):
        # A thank-you or an acknowledgement after the close asks nothing
        # new: the close stands, and so does the reply that made it.
        print(f"  {entry_id} stays closed: the new message asks nothing", file=sys.stderr)
        return False
    first = (row.get("from_email") or "").strip().lower()
    sender = (item.get("from") or "").strip()
    # The reply that answers the new ask goes to the person who asks it
    # (closure_scrubber._forward_only_reason). The user's own message asks
    # him nothing, so it never takes the other person's place, and neither
    # does a sender no reply can be addressed to (an internal directory name).
    moved = "@" in sender and sender.lower() != first \
        and sender.lower() not in _institution.owner_addresses()
    asker = {"from_email": sender, "from_name": item.get("from_name") or ""} if moved else {}
    # The keep check reads everyone who has asked on the row
    # (keep_gate._addresses), so the first person's address stays with it.
    earlier = {"earlier_senders": lambda had: sorted({*(had or []), first})} if moved and first else {}
    try:
        now = _ledger_mod._now()
        _ledger_mod.patch(
            entry_id, {**asker, "status": "open", "source_message_id": item.get("message_id", ""),
                       "description": kind["description"], "notes": kind["notes"][:500],
                       "last_action": f"{now[:10]}: reopened, a new message after the close",
                       "closed_at": None, "email_archived": 0},
            earlier,
            renew=received, actor="detector:intake", verb="renew", skip=RENEW_SKIPS)
        # His word at the close stands on the new ask: the notes were just
        # replaced by the new message's.
        _ledger_mod.carry_owner_decisions(entry_id)
        if moved:
            seen = _row_people(item)
            # The first person is the row's already, by the role they have.
            seen["exclude"] = sorted({*seen["exclude"], first} - {""})
            _ledger_mod.link_people(entry_id, seen, actor="detector:intake", verb="renew")
        try:
            import thread_keys
            thread_keys.note(entry_id, via="renew", sender=item.get("from") or "")
        except Exception:
            pass
        print(f"  reopened {entry_id}: a new message arrived after its close", file=sys.stderr)
        return True
    except Exception as e:
        print(f"  reopen of {entry_id} failed: {e}", file=sys.stderr)
        return False


# The patch step intake's reopen on a new message leaves out (ledger.patch).
RENEW_SKIPS = {
    "hold": "a new message reopening a closed thread was never a decision on the row; the "
            "hold, if any, ends on that newer message by its own rule",
}
# The patch step intake's draft-claim note leaves out.
DRAFT_CLAIM_SKIPS = {
    "closed_note": "the note is appended to the last action, which keeps the closing line",
}

# The lodge steps intake's own rows leave out (ledger.lodge), each with why.
INTAKE_ROW_SKIPS = {
    **_ledger_mod.INTAKE_SKIPS,
    "conversation": "the detector hands over the mail's own conversation id; a mail read per "
                    "row would slow every run",
}
# The scheduling and dropped-thread rows also leave out the owner's
# earlier word, as they always have.
THREAD_ROW_SKIPS = {
    **INTAKE_ROW_SKIPS,
    "owner_decisions": "kept as these rows always were; every lane that drafts reads his word "
                       "on the thread (owner_decisions) whatever the row says",
}


def _row_people(item: dict) -> dict:
    """What intake saw of a new row's people, for the lodge's people step
    (people.row_links): the sender's name, the To and Cc (the owner's own
    address and the group lists left out) and the local model's record the
    item carries. The row's columns do not change."""
    skip = {USER_EMAIL} | _ALL_GROUP_ADDRS
    out = {"from_name": item.get("from_name") or "", "exclude": sorted(a for a in skip if a)}
    for k in ("to", "cc"):
        out[k] = [a for a in item.get(k) or () if isinstance(a, str) and a and a.lower() not in skip]
    rec = item.get("remote_record")
    if isinstance(rec, dict):
        out["record"] = rec
    return out


# Set by a run from the command line: only a real run reads mail for the
# thread keys, never an import of this module.
THREAD_KEYS_FILL = False


def _record_thread_keys() -> None:
    """The new rows' mail ids, read from the provider (thread_keys.fill): a
    few single-message reads a run, after the rows are written. Nothing
    joins on what it records, and no failure here reaches intake."""
    if not THREAD_KEYS_FILL:
        return
    try:
        import thread_keys
        got = thread_keys.fill(graph, via="intake")
        if got.get("read"):
            print(f"  Thread keys: {got['recorded']} recorded of {got['read']} read", file=sys.stderr)
    except Exception as e:
        print(f"  thread keys skipped: {type(e).__name__}", file=sys.stderr)


def update_ledger_from_analysis(
    ledger: list,
    dropped_threads: list,
    travel_findings: list,
    needs_response: list | None = None,
    scheduling_requests: list | None = None,
) -> list:
    """Add new items to the SQLite ledger, skip duplicates."""
    # Load all tracked message IDs once (any status, any entry type)
    # so we don't re-add emails already tracked by priority/scheduling checks
    all_tracked_msgs = _ledger_mod.get_all_source_message_ids()

    # --- Needs response items ---
    for item in (needs_response or []):
        msg_id = item.get("message_id", "")
        conv_id = item.get("conversation_id", "")
        if not msg_id:
            continue
        # Skip if this message is already tracked under any entry ID
        if msg_id in all_tracked_msgs:
            continue
        # Use last 12 chars of conversation_id (unique suffix; first 12 is shared mailbox GUID)
        key = conv_id if conv_id else msg_id
        kind = mail_row_kind(item)
        entry_id = f"{kind['prefix']}{key[-12:]}"
        if _ledger_mod.entry_exists(entry_id):
            _reopen_mail_row_if_newer(entry_id, item, kind)
            continue
        # Skip if another mail row, a thread- or a sched- entry already
        # covers this conversation
        if any(_ledger_mod.entry_exists(f"{p}{key[-12:]}")
               for p in MAIL_ROW_PREFIXES + ("thread-", "sched-") if p != kind["prefix"]):
            continue
        _ledger_mod.lodge({
            "id": entry_id, "type": kind["type"], "status": "open",
            "description": kind["description"], "from_email": item.get("from", ""),
            "source_message_id": item.get("message_id", ""), "conversation_id": conv_id,
            "deadline": kind["deadline"] or None, "last_action": "", "notes": kind["notes"][:500],
            "metadata": {"closes_on": kind["closes_on"]} if kind.get("closes_on") else {},
        }, by="detector:needs-reply", verb="intake", people=_row_people(item), skip=INTAKE_ROW_SKIPS)

    # --- Scheduling requests ---
    for item in (scheduling_requests or []):
        msg_id = item.get("message_id", "")
        conv_id = item.get("conversation_id", "")
        if not msg_id:
            continue
        if msg_id in all_tracked_msgs:
            continue
        key = conv_id if conv_id else msg_id
        entry_id = f"sched-{key[-12:]}"
        if _ledger_mod.entry_exists(entry_id):
            continue
        _ledger_mod.lodge({
            "id": entry_id, "type": "scheduling", "status": "open",
            "description": f"Scheduling request: {item.get('subject', '(no subject)')}",
            "from_email": item.get("from", ""), "source_message_id": item.get("message_id", ""),
            "conversation_id": conv_id, "last_action": "",
            "notes": item.get("body_preview", "")[:200],
        }, by="detector:scheduling", verb="intake", people=_row_people(item), skip=THREAD_ROW_SKIPS)

    # --- Dropped threads ---
    for thread in dropped_threads:
        msg_id = thread.get("message_id", "")
        if msg_id and msg_id in all_tracked_msgs:
            continue
        key = thread.get("conversation_id", msg_id)
        entry_id = f"thread-{key[-12:]}"
        if _ledger_mod.entry_exists(entry_id):
            continue
        # Skip if a mail row or a sched- entry already covers this conversation
        conv_id = thread.get("conversation_id", "")
        if conv_id and any(_ledger_mod.entry_exists(f"{p}{key[-12:]}")
                           for p in MAIL_ROW_PREFIXES + ("sched-",)):
            continue
        _ledger_mod.lodge({
            "id": entry_id, "type": _ledger_mod.canonical_type(thread["category"]),
            "status": "open", "description": f"Dropped thread: {thread['subject']}",
            "from_email": thread["from"], "source_message_id": thread["message_id"],
            "conversation_id": thread.get("conversation_id", ""), "last_action": "",
            "notes": (thread.get("body_preview") or "")[:200],
        }, by="detector:dropped-thread", verb="intake", people=_row_people(thread), skip=THREAD_ROW_SKIPS)

    for finding in travel_findings:
        key = f"travel-{finding['receipt_count']}"
        # Check if any open travel entry exists
        db = _ledger_mod._get_db()
        has_open = db.execute(
            "SELECT 1 FROM ledger WHERE id LIKE 'travel-%' AND status = 'open'"
        ).fetchone()
        db.close()
        if not has_open:
            _ledger_mod.lodge({
                "id": key, "type": "reimbursement", "status": "open",
                "description": f"Unreimbursed travel: {finding['receipt_count']} receipts found",
                "notes": json.dumps(finding["related_travel_events"]),
                "metadata": {"receipt_message_ids": finding["receipt_message_ids"]},
            }, by="detector:travel", verb="intake", skip=INTAKE_ROW_SKIPS)

    _record_thread_keys()
    # Return current open entries for the briefing
    return _ledger_mod.get_open_entries()


def ingest_letters(gate, inbox: list) -> list:
    """Work requests, reminders and confirmations among the fetched mail
    (cases.py, every kind whose detection is on; letters first): a request
    joins its case with the row intake made for it (or a new row, for a
    service's automated mail the needs-response detector leaves out), and
    a confirmation marks its part delivered, or asks which part once. The
    local model's records decide; kept mail is read too, and its case
    keeps the mail's keep level. Never raises."""
    if not getattr(gate, "on", False):
        return []
    try:
        import cases
        import letters
        by_id = (gate.index or {}).get("by_id") or {}
        recs, levels = [], {}
        for m in inbox or []:
            rec = by_id.get(m.get("id") or "")
            if (not rec or rec.get("status") != "ok" or rec.get("own")
                    or (rec.get("from") or "") in getattr(gate, "user", ())):
                continue
            name = ((m.get("from") or {}).get("emailAddress") or {}).get("name") or ""
            recs.append(dict(rec, from_name=name))
            levels[rec.get("id") or ""] = gate.decision(rec).get("level", "full")
        if not recs:
            return []
        rows = _letter_rows_for(recs)
        done = [letters._legacy_result(d) if d.get("kind") == "letter" else d
                for d in cases.ingest(recs, rows_by_message=rows, levels=levels)]
        acted = [d for d in done if d.get("action") not in ("none", "unmatched", "waiting")]
        if acted:
            print(f"  Work cases: {len(acted)} mail(s) joined to cases", file=sys.stderr)
        if any(d.get("action") == "waiting" for d in done):
            print("  Work cases: waiting for the owner's cases.py migrate --apply", file=sys.stderr)
        return done
    except Exception as e:
        print(f"  Work cases: skipped ({e})", file=sys.stderr)
        return []


def _letter_rows_for(recs: list[dict]) -> dict:
    """{message id: ledger row} for the mail the intake made a row for: the
    row of the message itself, else the open intake row of its thread."""
    mids = [r.get("id") or "" for r in recs if r.get("id")]
    convs = {r.get("id") or "": r.get("conversation_id") or "" for r in recs}
    out: dict = {}
    db = _ledger_mod._get_db()
    try:
        for i in range(0, len(mids), 400):
            part = mids[i:i + 400]
            marks = ",".join("?" * len(part))
            for r in db.execute(f"SELECT id, source_message_id FROM ledger WHERE {_ledger_mod.CORE_ROW_SQL} "
                                f"AND source_message_id IN ({marks})", part):
                out[r["source_message_id"]] = r["id"]
        for mid, conv in convs.items():
            if mid in out or not conv:
                continue
            r = db.execute("SELECT id FROM ledger WHERE conversation_id = ? AND (source IS NULL OR source = '') AND "
                           "status IN ('open', 'snoozed', 'follow_up') AND metadata NOT LIKE "
                           "'%\"letter\"%' ORDER BY created_at DESC", (conv,)).fetchone()
            if r and str(r["id"]).startswith(_ledger_mod.INTAKE_PREFIXES):
                out[mid] = r["id"]
    finally:
        db.close()
    return out


# -------------------------------------------------------------------
# PDF attachment scanning – extract actionable info from PDFs
# -------------------------------------------------------------------
def enrich_with_attachment_hints(email_items: list, label: str = "") -> list:
    """
    For email items that have attachments, scan PDFs for actionable info
    (submission emails, deadlines, required docs, portal URLs).
    Adds an 'attachment_hints' field to items where something is found.

    Only scans PDFs — skips images, Office docs, etc.
    Designed to be cheap: max 3 PDFs per message, max 2MB each.

    The PDFs are read as pdf_utils reads them for an owner process
    (pdf_child chooses the level); on a host with no sandbox, as the
    assistant account only for the files the keep gate would hand it.
    """
    scanned = 0
    enriched = 0
    for item in email_items:
        if not item.get("has_attachments", False):
            continue
        msg_id = item.get("message_id")
        if not msg_id:
            continue

        scanned += 1
        try:
            # Only a host with no sandbox reads a PDF as the assistant, so
            # only there is the message asked about.
            import mail_privacy
            import pdf_child
            resident_ok = (pdf_child.choose().get("level") == pdf_child.SEPARATED
                           and mail_privacy.message_files_reach_resident(
                               msg_id, conv=str(item.get("conversation_id") or ""), graph=graph))
        except Exception:
            resident_ok = False
        hints = pdf_utils.scan_message_pdf_attachments(msg_id, graph, resident_ok=resident_ok)
        if hints:
            item["attachment_hints"] = hints
            enriched += 1

    if scanned > 0:
        print(f"  PDF scan ({label}): {scanned} messages scanned, "
              f"{enriched} had actionable info", file=sys.stderr)
    return email_items


# -------------------------------------------------------------------
# Main briefing assembly
# -------------------------------------------------------------------
# Deliberately narrow: only claims about OUTLOOK drafts pending a send.
# "staged to pending-chat.json" (design notes) must not match.
_STAGED_CLAIM_RE = re.compile(
    r"(?i)await(?:ing)?\s+(?:your\s+)?send\b|sitting\s+unsent|"
    r"unsent\s+in\s+(?:outlook\s+)?drafts|drafts?\s+staged\s+awaiting|"
    r"staged\s+in\s+(?:outlook\s+)?drafts|in\s+outlook\s+drafts\s+awaiting|"
    r"click\s+\*?send\b")
_DRAFT_ID_TOKEN_RE = re.compile(r"([A-Za-z0-9+/_-]{10,}={0,2})(?=[\s).,;\]]|$)")


def reconcile_draft_claims(open_obligations: list, staged_drafts: list) -> int:
    """Annotate open items whose notes claim a staged draft that no
    longer exists in the Drafts folder. Matching: the item's
    conversation_id has no draft, AND no draft id ends with any id-like
    token from the notes (notes usually carry truncated ids). Appends a
    dated auto-note ONCE per item; the note self-corrects for every
    consumer (briefing, packs, App Home)."""
    marker = "[auto-reconciled-drafts"
    draft_convs = {d.get("conversation_id") for d in staged_drafts if d.get("conversation_id")}
    draft_ids = [d.get("id", "") for d in staged_drafts]
    n = 0
    for ob in open_obligations or []:
        text = f"{ob.get('last_action') or ''} {ob.get('notes') or ''}"
        if marker in text or not _STAGED_CLAIM_RE.search(text):
            continue
        if ob.get("conversation_id") and ob["conversation_id"] in draft_convs:
            continue  # a draft really is staged in this thread
        tokens = [t for t in _DRAFT_ID_TOKEN_RE.findall(text) if len(t) >= 10]
        if any(did.endswith(t) for t in tokens for did in draft_ids if did):
            continue  # a referenced draft still exists
        try:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            line = (f" {marker} {stamp}] the staged draft(s) referenced above "
                    f"are no longer in Drafts - sent or deleted; treat those "
                    f"notes as history, not pending work.")
            _ledger_mod.patch(ob["id"], {"last_action": lambda old, line=line: (old or "") + line},
                              actor="code:intake", verb="draft-claims", skip=DRAFT_CLAIM_SKIPS)
            n += 1
        except Exception:
            continue
    return n


def _mail_gate(msgs: list, label: str, budget_s: float = 60.0):
    """The gate over the mail this run fetched (mail_gate.py). It passes
    everything through unless the mail switch is `enforce`; then the
    detectors' output reaches the ledger, the scheduling queue and the
    lanes' JSON as the remote model's records, FYI and kept mail left out."""
    import mail_gate
    return mail_gate.Gate(msgs, label=label, graph=graph, budget_s=budget_s)


def _obligations_by_list(entries: list) -> dict:
    """The non-closed rows split by list, by STATUS except for waiting:
    waiting is a row someone else owes (ledger.is_waiting, the type),
    whatever its status; follow_up and snoozed are rows parked until a
    date (their status); open is every other row, the work in front of the
    user now, so an open row of type follow_up counts as open. The four
    add up to open_obligations."""
    out = {"open": 0, "follow_up": 0, "snoozed": 0, "waiting": 0}
    for e in entries:
        if _ledger_mod.is_waiting(e):
            out["waiting"] += 1
        elif e.get("status") in ("follow_up", "snoozed"):
            out[e["status"]] += 1
        else:
            out["open"] += 1
    return out

def run_full_daily(force_full: bool = False) -> dict:
    """
    Daily preprocessing with delta tracking.
    Reads the ENTIRE inbox (it IS the task queue), then only surfaces
    NEW items since last run to minimize Claude's token intake.
    Set force_full=True for the first run or after state reset.
    """
    print("Running daily preprocessing (delta mode)...", file=sys.stderr)

    # Run ledger sync first: close any items whose email was archived
    # since last run. This prevents stale items from appearing in the briefing.
    try:
        import ledger_sync
        import argparse as _ap
        _sync_args = _ap.Namespace()
        ledger_sync.cmd_check(_sync_args)
        print("  Ledger sync: reconciled with inbox", file=sys.stderr)
    except Exception as e:
        print(f"  Ledger sync: skipped ({e})", file=sys.stderr)

    # Load delta tracking state
    seen_ids = load_seen_messages()
    seen_convs = load_seen_conversations()
    is_first_run = len(seen_ids) == 0 or force_full

    # Read the ENTIRE inbox — no time filter, no cap.
    # If you have 20 messages, this reads 20. If 150, reads 150.
    inbox = graph.get_entire_inbox()
    print(f"  Inbox: {len(inbox)} messages", file=sys.stderr)

    # Sent mail: go back far enough to cover the oldest inbox message.
    # This ensures we can detect whether we replied to anything in the inbox.
    if inbox:
        oldest = min(
            datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
            for m in inbox
        )
        sent_days_back = (datetime.now(timezone.utc) - oldest).days + 1
        sent_days_back = max(sent_days_back, 14)  # minimum 14 days
    else:
        sent_days_back = 14
    sent = graph.get_sent(days_back=sent_days_back)
    print(f"  Sent: {len(sent)} messages ({sent_days_back}d window)", file=sys.stderr)

    # Archive, for the closure scrubber only. Archiving a conversation in
    # Outlook moves the user's OWN sent copy out of Sent Items, so the
    # `get_sent` above cannot see a reply in an archived thread, and an
    # archived thread is the likeliest to be finished work. Failure is
    # non-fatal: the scrubber treats the archive as an additive source.
    try:
        archive = graph.get_messages("archive", days_back=sent_days_back)
        print(f"  Archive: {len(archive)} messages "
              f"({sent_days_back}d window)", file=sys.stderr)
    except Exception as e:
        archive = []
        print(f"  Archive: unavailable ({e})", file=sys.stderr)

    flagged = graph.get_flagged()
    (calendar,), calendar_not_read = _read_calendar({"days_ahead": 14})
    working_hours = calendar_client.get_working_hours()

    # Pre-briefing closure scrubber: walks open ledger items and closes
    # any where the user has already replied (Outlook or Gmail) or the
    # latest inbound is an acknowledgment. Runs BEFORE the detect_*
    # functions so the closed conversation_ids reach the loop-closure
    # filter below on this same run.
    try:
        import closure_scrubber
        _gmail_accts = closure_scrubber._load_user_gmail_accounts()
        _scrub = closure_scrubber.scrub_closures(
            outlook_sent=sent,
            outlook_inbox=inbox,
            # Additive, and read by the two conversation-id-free signals
            # only: the user's archived sent copies, and inbound in
            # archived threads.
            outlook_archive=archive,
            # The calendar_event_match signal needs the forward-looking
            # calendar; without it the signal receives [] and never fires.
            # `calendar` is the same 14-day view the briefing uses.
            calendar_events=calendar,
            gmail_accounts=_gmail_accts,
            dry_run=False,
            # A reply on a row a new message reopened is judged by who has
            # written in the thread since.
            outlook_thread_fetch=closure_scrubber.thread_reader(graph),
        )
        if _scrub["closed"]:
            print(f"  Closure scrubber: closed {_scrub['closed']} ledger items "
                  f"({_scrub['checked']} checked)", file=sys.stderr)
            for c in _scrub["closures"]:
                print(f"    - {c['id']}: {c['reason']}", file=sys.stderr)
        else:
            print(f"  Closure scrubber: {_scrub['checked']} checked, "
                  f"0 closed", file=sys.stderr)
    except Exception as e:
        print(f"  Closure scrubber: skipped ({e})", file=sys.stderr)

    # The detectors read the raw inbox; what they return goes through the
    # gate. Mail the remote model has not read is not marked seen.
    gate = _mail_gate(inbox, "full-daily", budget_s=120.0)

    # Separate new messages from already-seen
    new_inbox, seen_ids = filter_to_delta(gate.ready(inbox), seen_ids)
    new_sent, seen_ids = filter_to_delta(sent, seen_ids)
    print(f"  New since last run: {len(new_inbox)} inbox, {len(new_sent)} sent", file=sys.stderr)

    # Run analysis on ALL inbox messages (for accuracy) but only surface
    # threads/items involving NEW messages to Claude
    all_dropped = gate.items(suppress_closed_conversations(
        detect_dropped_threads(
            inbox, sent,
            stale_days=PREPROCESSOR_CONFIG.get("stale_thread_days", 3)),
        "dropped_threads"))
    all_needs_resp = gate.items(suppress_closed_conversations(
        detect_needs_response(inbox, sent), "needs_response"))
    all_scheduling = gate.items(detect_scheduling_requests(inbox, sent, gate=gate))
    travel = _mark_receipts(detect_unreimbursed_travel(inbox, sent, calendar), inbox)

    # Filter to delta: only surface items never shown to the user before.
    # Once surfaced, it's in the obligations ledger — no need to repeat.
    # Use --rerun to clear surfaced state and re-surface everything.
    surfaced_responses = load_surfaced_responses()

    if is_first_run:
        # First run or --rerun: surface EVERYTHING.
        dropped_delta = all_dropped
        needs_resp_delta = all_needs_resp
        scheduling_delta = all_scheduling
        print(f"  {'Rerun' if force_full else 'First run'}: surfacing all "
              f"{len(all_dropped)} dropped, "
              f"{len(all_needs_resp)} needs-response, "
              f"{len(all_scheduling)} scheduling", file=sys.stderr)
    else:
        dropped_delta, seen_convs = filter_conversations_delta(
            all_dropped, seen_convs
        )
        # Surface needs-response items that are new OR have a newer message
        # than when we last surfaced them. This catches re-opened threads
        # (e.g., someone replies after we already responded).
        needs_resp_delta = [
            r for r in all_needs_resp
            if r.get("conversation_id") not in surfaced_responses
            or r.get("received", "") > surfaced_responses.get(r.get("conversation_id"), "")
        ]
        # For scheduling: new messages only (scheduling is time-sensitive)
        new_msg_ids = {m["id"] for m in new_inbox}
        scheduling_delta = [
            s for s in all_scheduling if s.get("message_id") in new_msg_ids
        ]
        print(f"  Delta: {len(dropped_delta)} dropped, "
              f"{len(needs_resp_delta)} needs-response, "
              f"{len(scheduling_delta)} scheduling", file=sys.stderr)

    # ── Loop closure: filter out items already handled ────────────────
    # Cross-check delta items against ledger + sent mail to prevent
    # surfacing items the user or bot already acted on.
    closed_convs = _ledger_mod.get_closed_conversation_ids()
    closed_msgs = _ledger_mod.get_closed_source_message_ids()

    pre_filter = len(needs_resp_delta)
    needs_resp_delta = [
        r for r in needs_resp_delta
        if r.get("conversation_id") not in closed_convs
        and r.get("message_id") not in closed_msgs
    ]
    dropped_delta = [
        d for d in dropped_delta
        if d.get("conversation_id") not in closed_convs
        and d.get("message_id") not in closed_msgs
    ]
    scheduling_delta = [
        s for s in scheduling_delta
        if s.get("conversation_id") not in closed_convs
        and s.get("message_id") not in closed_msgs
    ]
    filtered_out = pre_filter - len(needs_resp_delta)
    if filtered_out:
        print(f"  Loop closure: filtered {filtered_out} already-handled items",
              file=sys.stderr)

    # Sent-reply cross-referencing: anything the user answered — in-thread
    # or via a fresh thread to the same person+subject — moves out of the
    # actionable lists and into handled_by_reply (briefed as one line).
    # The keep levels go on first: an answered item holds no mail id.
    _mark_keep(needs_resp_delta)
    _mark_keep(dropped_delta)
    reply_index = build_sent_reply_index(sent)
    needs_resp_delta, handled_nr = split_replied_items(
        needs_resp_delta, reply_index, "needs_response")
    dropped_delta, handled_dr = split_replied_items(
        dropped_delta, reply_index, "dropped_thread")
    handled_by_reply = handled_nr + handled_dr
    if handled_by_reply:
        print(f"  Sent-reply match: moved {len(handled_by_reply)} item(s) "
              f"to handled_by_reply", file=sys.stderr)

    # Mark these conversations as surfaced with their message timestamp
    for r in needs_resp_delta:
        cid = r.get("conversation_id", "")
        if cid:
            surfaced_responses[cid] = r.get("received", "")

    # --- Writing style (from sent mail, zero extra API calls) ---
    writing_style = analyze_writing_style(sent)

    # Fold this batch into the PERSISTENT per-contact style DB: the
    # briefing's writing_style only covers the recent window, while the
    # DB accumulates every contact ever emailed plus few-shot snippets.
    # Drafting lanes query it via `style_profiles.py get --contact <addr>`.
    try:
        import style_profiles
        style_profiles.update_from_messages(sent)
    except Exception as e:
        print(f"  style-profiles update skipped: {e}", file=sys.stderr)

    # --- New detectors (all run on full inbox, zero extra API calls) ---
    group_threads = gate.strip(detect_noisy_group_threads(inbox))
    deadlines = gate.items(detect_deadlines(inbox, sent))
    pending_rsvps = gate.items(detect_pending_rsvps(inbox))
    print(f"  Group threads: {len(group_threads)}, "
          f"Deadlines: {len(deadlines)}, "
          f"RSVPs: {len(pending_rsvps)}", file=sys.stderr)

    # Scan PDF attachments on new items for actionable info
    # (submission addresses, deadlines, required docs, portals)
    enrich_with_attachment_hints(dropped_delta, "dropped")
    enrich_with_attachment_hints(needs_resp_delta, "needs-response")
    enrich_with_attachment_hints(scheduling_delta, "scheduling")

    # Save updated tracking state
    save_seen_messages(seen_ids)
    save_seen_conversations(seen_convs)
    save_surfaced_responses(surfaced_responses)

    # Update ledger with new findings (atomic writes via SQLite)
    update_ledger_from_analysis(
        [], dropped_delta, travel,
        needs_response=needs_resp_delta,
        scheduling_requests=scheduling_delta,
    )
    ingest_letters(gate, inbox)

    # Resurrect follow-up items whose date has arrived, and the snoozed
    # rows whose snooze has ended: both are open work again from today.
    resurrected = _ledger_mod.resurrect_due_follow_ups()
    try:
        resurrected += _ledger_mod.resurrect_due_snoozed()
    except Exception as e:
        print(f"  Snooze wake skipped: {e}", file=sys.stderr)

    # Close the rows whose date passed and ended them: a vote, an RSVP or
    # an event that asked nothing of the user (ledger.close_lapsed).
    try:
        lapsed = _ledger_mod.close_lapsed()
    except Exception as e:
        print(f"  Lapse sweep skipped: {e}", file=sys.stderr)
        lapsed = []
    if lapsed:
        print(f"  Lapsed: {sum(1 for r in lapsed if r['action'] == 'closed')} closed, "
              f"{sum(1 for r in lapsed if r['action'] == 'proposed')} proposed", file=sys.stderr)

    # Pre-filter stale obligations (>7 days open)
    stale = _ledger_mod.get_stale_entries(7)
    _mark_keep(stale)

    # Wake snoozed emails (move back to inbox if due)
    try:
        import graph_actions as _graph_actions_mod
        woken_snoozed = _woken(_graph_actions_mod.wake_snoozed_emails().get("back") or [])
    except Exception:
        woken_snoozed = []

    # Scheduled sends due today
    try:
        sends_due_today = _scheduled_sends_mod.get_due_today()
    except Exception:
        sends_due_today = []

    # Fetch recent Slack messages from EA channel (last 24h)
    try:
        import chat_read
        chat_messages = chat_read.fetch_recent_messages(hours_back=24)
        chat_summary = chat_read.summarize_for_briefing(chat_messages)
        user_msg_count = chat_summary["user_message_count"]
        print(f"  EA channel: {chat_summary['message_count']} messages "
              f"({user_msg_count} from user)", file=sys.stderr)
    except Exception as e:
        print(f"  chat reader: failed ({e}), continuing without", file=sys.stderr)
        chat_summary = {"message_count": 0, "user_message_count": 0,
                         "messages": [], "user_instructions": []}

    # Tag items already being discussed in the EA channel (48h window)
    try:
        chat_48h = chat_read.fetch_recent_messages(hours_back=48) \
            if chat_summary.get("message_count") else chat_summary.get("messages", [])
    except Exception:
        chat_48h = chat_summary.get("messages", [])
    n_tagged = annotate_chat_mentions(
        needs_resp_delta + dropped_delta, chat_48h)
    if n_tagged:
        print(f"  chat reconciliation: tagged {n_tagged} item(s) already "
              f"in play in the chat", file=sys.stderr)

    # Fetch recent Teams DMs (the owner plugin that reads the Teams chat
    # service; none when it is not installed)
    teams_summary = {"message_count": 0, "chats": []}
    try:
        teams_dms = get_teams_dms(days_back=1)
        if teams_dms:
            total_msgs = sum(len(c.get("messages", [])) or c.get("message_count", 0) for c in teams_dms)
            teams_summary = {
                "message_count": total_msgs,
                "chat_count": len(teams_dms),
                "chats": teams_dms[:15],
            }
            print(f"  Teams DMs: {len(teams_dms)} chats, {total_msgs} messages",
                  file=sys.stderr)
        else:
            print("  Teams DMs: none (no plugin, no token or no recent messages)",
                  file=sys.stderr)
    except Exception as e:
        print(f"  Teams DMs: failed ({e}), continuing without", file=sys.stderr)

    # Compute availability for scheduling requests
    availability = compute_merged_availability(calendar, not_read=calendar_not_read)

    open_obligations = _ledger_mod.get_open_entries()

    # De-duplicate open_obligations: if the same conversation_id has both
    # a "thread-" and a "response-" entry, keep only one (prefer response-).
    # This prevents duplicate items from cluttering the briefing.
    _seen_convs_ob = {}
    _deduped_obligations = []
    for ob in open_obligations:
        cid = ob.get("conversation_id", "")
        if not cid:
            _deduped_obligations.append(ob)
            continue
        existing = _seen_convs_ob.get(cid)
        if existing is None:
            _seen_convs_ob[cid] = len(_deduped_obligations)
            _deduped_obligations.append(ob)
        else:
            # Keep the more specific entry (response > thread > sched)
            existing_id = _deduped_obligations[existing]["id"]
            if existing_id.startswith("thread-") and not ob["id"].startswith("thread-"):
                _deduped_obligations[existing] = ob
            # Otherwise keep the one already there
    if len(open_obligations) != len(_deduped_obligations):
        print(f"  Dedup: {len(open_obligations)} → {len(_deduped_obligations)} "
              f"open obligations (removed {len(open_obligations) - len(_deduped_obligations)} dupes)",
              file=sys.stderr)
    open_obligations = _deduped_obligations
    _mark_parked(open_obligations)
    _mark_keep(open_obligations)
    # The owner's word on each row's item (item_context: the one
    # definition, read live), in the carried shape: his own words only.
    # No lane drafts against it.
    _owner_words(open_obligations)

    # Count totals for the summary
    delta_item_count = (
        len(dropped_delta) + len(needs_resp_delta) + len(scheduling_delta)
    )

    # ── Draft-claim reconciliation ───────────────────────────────────
    # Ledger narrative rots: "two drafts staged awaiting Send" stays in
    # last_action after the user sends them, and the briefing then
    # instructs clicking Send on ghosts. Ground truth is the Drafts
    # folder: fetch it, publish it as staged_drafts (the ONLY permissible
    # source for send instructions), and auto-annotate open items whose
    # staged claims no longer match a living draft.
    staged_drafts, drafts_read = [], False
    try:
        _draft_msgs = graph.get_messages("drafts", days_back=90)
        drafts_read = True
        staged_drafts = _staged_drafts(_draft_msgs)
        reconciled = reconcile_draft_claims(open_obligations, staged_drafts)
        if reconciled:
            print(f"  Draft-claim reconcile: annotated {reconciled} item(s) "
                  f"whose staged drafts are gone (sent/deleted)",
                  file=sys.stderr)
            open_obligations = _ledger_mod.get_open_entries()
            _mark_parked(open_obligations)
            _mark_keep(open_obligations)
            _owner_words(open_obligations)
    except Exception as e:
        print(f"  Draft-claim reconcile skipped: {e}", file=sys.stderr)

    # Entity-level auto-merge: fold sibling items about one underlying
    # matter (shared ticket/manuscript/award token) into a view-level
    # aggregation. Never silent: new merges are announced in the
    # briefing and badged in App Home, and `project_store.py unmerge`
    # reverses one.
    try:
        import project_store as _ps_mod
        auto_merged = _ps_mod.auto_merge_scan()
        if auto_merged:
            print(f"  Auto-merge: {len(auto_merged)} new group(s): "
                  + ", ".join(m["entity"] for m in auto_merged),
                  file=sys.stderr)
    except Exception as e:
        print(f"  Auto-merge scan skipped: {e}", file=sys.stderr)
        auto_merged = []
    # A row merged into another is one item with it: the readers of open
    # work (the ranking, the remote briefing) show the row it merged into.
    try:
        _merged = _ps_mod.merged_into()
        for ob in open_obligations:
            if ob.get("id") in _merged:
                ob["merged_into"] = _merged[ob["id"]]
    except Exception as e:
        print(f"  Merge marks skipped: {e}", file=sys.stderr)

    # The rows the owner holds (his Not done, "still open, not now":
    # ledger.is_held, the predicate Home asks) are in none of the
    # briefing's lists, nor is mail on their threads that is not new,
    # until new mail, their date or his own work brings them back. The
    # totals still count them: they are open.
    all_open = open_obligations
    open_obligations, deadlines, stale = without_held(open_obligations, deadlines, stale,
                                                      datetime.now(_user_zone()).date())

    # Work cases (case_surface): one item per case, letters and every
    # other kind. Its parts' rows and their mail never rank or list on
    # their own; a new message on its threads is the case's news.
    case_view = _case_view(open_obligations, mail=new_inbox)
    # Deterministic priority queue: ranking happens HERE, in code, so the
    # briefing leads with what needs doing instead of enumerating.
    _mark_keep(deadlines)
    _mark_keep(pending_rsvps)
    today_top, everything_else = build_today_top(
        *_case_surface.without(case_view, needs_resp_delta, dropped_delta, deadlines,
                               pending_rsvps, open_obligations), load_vip_senders())
    if today_top:
        print(f"  Priority queue: {len(today_top)} today-top item(s), "
              f"{len(everything_else)} in the digest", file=sys.stderr)

    briefing = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "full-daily-delta",
        "is_first_run": is_first_run,
        "mail_gate": gate.summary(),
        "delta_summary": {
            "new_inbox_messages": len(new_inbox),
            "new_sent_messages": len(new_sent),
            "total_delta_items": delta_item_count,
            "total_inbox": len(inbox),
            "flagged_count": len(flagged),
            "events_next_14d": _events_ahead(calendar, calendar_not_read),
            "open_obligations": len(all_open),
            # ea-config.json "obligation_split": {"enabled": true}; off, the
            # footer keeps its one total.
            **({"obligations_by_list": _obligations_by_list(all_open)}
               if _ea_config.obligation_split_enabled() else {}),
        },
        # Ranked queue, computed in code. The briefing LEADS with today_top
        # (each entry carries its reason); everything_else is digest-only.
        "today_top": today_top,
        "everything_else": everything_else[:40],
        # Items the user already answered by email — briefed as one line
        # ("also handled by your replies: ..."), never as open asks.
        "handled_by_reply": handled_by_reply[:15],
        # The Drafts folder, verbatim. THE only source of truth for any
        # "click Send" instruction — ledger notes about drafts are
        # narrative that rots the moment the user sends.
        "staged_drafts": staged_drafts[:20],
        # NEW entity-level aggregations this run (a shared ticket or
        # manuscript id folded sibling items together). Announce each in
        # one line so a false merge is caught by eyeballs, not silence.
        "auto_merged": _mark_rows(auto_merged[:10], "primary_id"),
        # Items surfaced to user for the first time (or re-surfaced on --rerun)
        "new_dropped_threads": dropped_delta[:15],
        "new_needs_response": needs_resp_delta[:50],
        "new_scheduling_requests": scheduling_delta,
        # True when a dedicated scheduling channel is configured:
        # the proactive loop opens scheduling requests as conversations there, so
        # briefings should condense them to a one-line handoff, not full detail.
        "scheduling_channel_active": sched_channel_configured(),
        "travel_reimbursement": travel,
        # Availability is always current (cheap, just time slots)
        "availability_merged": availability[:15],
        # Non-empty when a calendar source failed to load: availability
        # above is then INCOMPLETE — skills must warn, not schedule.
        "calendar_fetch_errors": LAST_CALENDAR_FETCH_ERRORS,
        # The wh windows by day: the owner's working hours.
        "work_hours": LAST_WORK_HOURS,
        # Ledger is the persistent brain – Claude reads this
        # instead of re-reading old emails
        # The rows today_top ranks come first, so the queue's rows are
        # always in the slice the briefing lanes read.
        "open_obligations": briefing_rows(open_obligations, today_top),
        # The rows that have owed a reply for a day or more
        # (ledger.reply_backlog), oldest first, each with what a writer
        # needs: most are cut from the slice above. `has_draft` is None
        # when the Drafts folder could not be read.
        "reply_backlog": _ledger_mod.reply_backlog(
            open_obligations, datetime.now(_user_zone()).date(), zone=_user_zone(),
            draft_convs=({d.get("conversation_id") for d in staged_drafts}
                         if drafts_read else None)),
        # The owner's word on the threads of the new mail above
        # ({conversation id: [decision]}, item_context.words_by_conv, in
        # the carried shape): a close in his words, by his click or under
        # his rule. A follow-up on such a thread is never drafted against
        # it (draft_gate).
        "owner_decisions": _ledger_mod._item_context().words_by_conv(
            {i.get("conversation_id") for i in
             list(needs_resp_delta) + list(dropped_delta) + list(pending_rsvps)
             if isinstance(i, dict)}, lane="briefing_file", compact=True),
        # Rows closed this run because their date passed and their mail
        # asked nothing (ledger.close_lapsed): one "Quietly handled" line.
        "lapsed": _mark_rows([r for r in lapsed if r["action"] == "closed"][:20]),
        # Closed in the last 7 days. DO-NOT-SURFACE list: anything here is
        # settled — never brief it as open/pending, regardless of what
        # prior briefings or emails suggest.
        "recently_closed": _mark_rows(_ledger_mod.get_recently_closed(days=7)[:20]),
        # Open rows that look done, waiting on the user's one-click confirm
        # (the bot posts the card). Never brief them as open asks, and never
        # as closed: one "Looks done?" line, each with its why.
        "close_proposals": _mark_rows(_close_proposals(open_obligations)),
        # The first-week question of the day, or None. The morning briefing
        # ends with it; the afternoon catchup ignores it.
        "onboarding_question": _onboarding_question(),
        "working_hours": working_hours,
        # Today's schedule is always included (small, essential). The day
        # is the user's: an evening event is UTC's next day.
        "todays_events": [
            e for e in calendar
            if _event_local_day(e) == _user_today()
        ],
        "tomorrows_events": [
            e for e in calendar
            if _event_local_day(e) == _user_today(1)
        ],
        # --- New skill data (zero extra API calls) ---
        "noisy_group_threads": group_threads[:10],
        "deadline_items": deadlines[:15],
        "pending_rsvps": pending_rsvps[:10],
        # Writing style profile (from sent mail analysis)
        "writing_style": writing_style,
        # --- Automated bookkeeping (no LLM tool calls needed) ---
        "resurrected_follow_ups": resurrected[:10],
        "stale_obligations": stale[:15],
        "woken_snoozed": woken_snoozed,
        "scheduled_sends_due_today": sends_due_today,
        # Recent Slack messages from user's EA channel (last 24h)
        "recent_chat_messages": chat_summary,
        # Recent Teams DMs (last 24h, from the teams-dms owner plugin)
        "recent_teams_dms": teams_summary,
    }

    return _case_surface.apply_briefing(briefing, case_view)


def run_scheduling_check() -> dict:
    """Lightweight check for new scheduling requests.

    Only fetches the last 2 days of inbox (not the entire inbox).
    Scheduling requests older than that are stale and already covered
    by the morning briefing's full-daily run.

    Dedup: skips emails already tracked in the ledger (any status).
    New items are auto-added to the ledger on first detection.
    """
    print("Running scheduling check...", file=sys.stderr)

    inbox = graph.get_messages("inbox", days_back=2)
    sent = graph.get_sent(days_back=7)
    (calendar,), calendar_not_read = _read_calendar({"days_ahead": 14})
    working_hours = calendar_client.get_working_hours()

    gate = _mail_gate(inbox, "scheduling-check")
    new_scheduling, _queued = queue_scheduling(detect_scheduling_requests(inbox, sent, gate=gate), gate)

    availability = compute_merged_availability(calendar, not_read=calendar_not_read)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "scheduling-check",
        "mail_gate": gate.summary(),
        "scheduling_requests": new_scheduling,
        "availability_merged": availability[:20],
        "calendar_fetch_errors": LAST_CALENDAR_FETCH_ERRORS,
        # The wh windows by day: the owner's working hours.
        "work_hours": LAST_WORK_HOURS,
        "working_hours": working_hours,
    }


def run_intake_check() -> dict:
    """Intraday capture of ORDINARY needs-response emails into the ledger.

    Without it the 4 AM full-daily is the only path that turns regular
    mail into response-* items, so a Tuesday-2pm email does not exist on
    the desk, App Home, or the merge scan until the next morning. This
    mode runs the same detection, suppression and sent-reply
    cross-referencing on a 2-day window and feeds
    update_ledger_from_analysis, whose dedupe (tracked message ids,
    existing response-/thread-/sched- entries) makes it idempotent and
    safe alongside the 4 AM run.

    SILENT by design: no Slack post, no per-email notification. Items
    appear on the desk, App Home and tray. Priority alerts keep their
    loud path; merge announcements stay with the bot's 15-minute
    heartbeat, which scans AFTER this creates items.
    """
    print("Running intake check...", file=sys.stderr)

    inbox = graph.get_messages("inbox", days_back=2)
    sent = graph.get_sent(days_back=3)

    gate = _mail_gate(inbox, "intake-check")
    needs = gate.items(suppress_closed_conversations(
        detect_needs_response(inbox, sent), "intake"))
    reply_index = build_sent_reply_index(sent)
    needs, handled = split_replied_items(needs, reply_index, "needs_response")

    before = set(_ledger_mod.get_all_source_message_ids())
    update_ledger_from_analysis([], [], [], needs_response=needs,
                                scheduling_requests=None)
    ingest_letters(gate, inbox)
    after = set(_ledger_mod.get_all_source_message_ids())
    created = len(after - before)
    if created:
        print(f"  Intake: {created} new response item(s) captured",
              file=sys.stderr)

    # Scheduling and reschedule requests ride the same ten-minute cadence
    # into the bot's proactive queue, so a "can we move Tuesday?" reaches
    # the scheduling channel within minutes instead of at the next hourly
    # check. Same detector, same ledger dedupe, same queue merge; an
    # accepted time gets its invite staged by code on the way.
    new_scheduling, queued = queue_scheduling(detect_scheduling_requests(inbox, sent, gate=gate), gate)
    if new_scheduling:
        print(f"  Intake: {len(new_scheduling)} scheduling request(s) queued "
              f"({sum(1 for s in new_scheduling if s.get('kind') == 'reschedule')} "
              f"reschedule, {sum(1 for s in new_scheduling if s.get('staged_event'))} "
              f"invite(s) staged)", file=sys.stderr)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "intake-check",
        "mail_gate": gate.summary(),
        "created": created,
        "already_handled_by_reply": len(handled),
        "scheduling_requests": new_scheduling,
        "proactive_queue_len": queued,
    }


def run_priority_check() -> dict:
    """
    Lightweight, high-frequency check for urgent emails.
    Fetches the last day of inbox messages (read and unread) and filters
    to the last 4 hours via detect_priority_emails. This catches emails
    the user opened on mobile but hasn't acted on yet.

    Dedup: skips emails already tracked in the ledger (any status).
    New items are auto-added to the ledger on first detection.

    The install's mode (priority_alerts.mode) says what fires; "off" reads
    no mail. The run's sent mail also marks the earlier alerts whose
    conversation the user has answered since (system_notices.note_answered),
    so they stop counting as unread.
    """
    print("Running priority check...", file=sys.stderr)
    mode = _priority_alerts.mode()
    if mode == "off":
        print("  priority alerts are off (priority_alerts.mode); no mail read", file=sys.stderr)
        return {"generated_at": datetime.now(timezone.utc).isoformat(), "mode": "priority-check",
                "alert_mode": mode, "priority_emails": [], "teams_dms": []}

    vip_senders = load_vip_senders()
    # Last day of messages (read + unread); the 4-hour filter is in detect_priority_emails
    recent = graph.get_messages("inbox", days_back=1)
    sent = graph.get_sent(days_back=2)
    try:
        import system_notices
        system_notices.note_answered(sent)
    except Exception as e:
        print(f"  answered alerts not noted: {type(e).__name__}", file=sys.stderr)

    gate = _mail_gate(recent, "priority-check")
    priority = gate.items(detect_priority_emails(recent, vip_senders, sent=sent, hours_back=4,
                                                 mode=mode))

    # Filter out emails already tracked in the ledger
    known_ids = _ledger_mod.get_all_source_message_ids()
    new_priority = [p for p in priority if p["message_id"] not in known_ids]

    # Auto-add new items to ledger so they won't re-notify
    for p in new_priority:
        flags = []
        if p.get("is_vip"): flags.append("VIP")
        if p.get("is_urgent"): flags.append("urgent")
        if p.get("is_flagged"): flags.append("flagged")
        _ledger_mod.add_entry(
            entry_id=f"priority-{p['message_id'][-12:]}",
            entry_type="response_needed",
            description=f"Priority email: {p['subject'][:80]}",
            from_email=p.get("from", ""),
            from_name=p.get("from_name", ""),
            source_message_id=p["message_id"],
            notes=f"Flags: {', '.join(flags)}. {p.get('body_preview', '')[:250]}",
            priority="high" if p.get("is_urgent") else None,
            metadata={"alert_triggers": p.get("triggers") or []},
            actor="detector:priority",
        )

    # Also check for recent Teams DMs (lightweight, optional)
    teams_dms = []
    try:
        raw_dms = get_teams_dms(days_back=1)
        # Filter to DMs with messages in last 4 hours
        cutoff = datetime.now(timezone.utc) - timedelta(hours=4)
        for chat in raw_dms:
            if chat.get("kept_level"):
                last = chat.get("latest")
                if last and datetime.fromisoformat(last.replace("Z", "+00:00")) >= cutoff:
                    teams_dms.append(chat)
                continue
            recent_msgs = [
                m for m in chat.get("messages", [])
                if m.get("created") and
                datetime.fromisoformat(m["created"].replace("Z", "+00:00")) >= cutoff
            ]
            if recent_msgs:
                teams_dms.append({
                    "display_name": chat.get("display_name", "?"),
                    "email": chat.get("email", ""),
                    "recent_messages": recent_msgs[:3],
                })
    except Exception:
        pass  # Teams is optional

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "priority-check",
        "alert_mode": mode,
        "mail_gate": gate.summary(),
        "priority_emails": new_priority,
        "teams_dms": teams_dms,
    }


def _project_hygiene(days: int = 30) -> dict:
    try:
        import project_store
        return {"days": days, "candidates": project_store.dormancy_candidates(days=days)}
    except Exception as e:
        print(f"  project hygiene skipped: {e}", file=sys.stderr)
        return {"days": days, "candidates": [], "error": str(e)[:120]}


def run_full_weekly() -> dict:
    """
    Deep weekly audit – 14-day lookback, all analyses.
    This is the ONE run that does a full scan. It also resets delta tracking
    so the following week starts clean.
    """
    print("Running full weekly preprocessing...", file=sys.stderr)

    # Read ENTIRE inbox — same as daily, the inbox is the task queue
    inbox = graph.get_entire_inbox()
    print(f"  Inbox: {len(inbox)} messages", file=sys.stderr)

    # Sent window covers the oldest inbox message
    if inbox:
        oldest = min(
            datetime.fromisoformat(m["receivedDateTime"].replace("Z", "+00:00"))
            for m in inbox
        )
        sent_days_back = (datetime.now(timezone.utc) - oldest).days + 1
        sent_days_back = max(sent_days_back, 14)
    else:
        sent_days_back = 14
    sent = graph.get_sent(days_back=sent_days_back)
    print(f"  Sent: {len(sent)} messages ({sent_days_back}d window)", file=sys.stderr)

    flagged = graph.get_flagged()
    now_utc = datetime.now(timezone.utc)
    (calendar, past_calendar), calendar_not_read = _read_calendar(
        {"days_ahead": 21}, {"start": now_utc - timedelta(days=60), "end": now_utc})
    working_hours = calendar_client.get_working_hours()
    todo_lists = graph.get_todo_lists()

    gate = _mail_gate(inbox, "full-weekly", budget_s=120.0)
    dropped = gate.items(suppress_closed_conversations(
        detect_dropped_threads(
            inbox, sent,
            stale_days=PREPROCESSOR_CONFIG.get(
                "stale_thread_days_weekly_audit", 2)),
        "dropped_threads"))
    scheduling = gate.items(detect_scheduling_requests(inbox, sent, gate=gate))
    needs_resp = gate.items(suppress_closed_conversations(
        detect_needs_response(inbox, sent), "needs_response"))
    travel = _mark_receipts(detect_unreimbursed_travel(inbox, sent, past_calendar), inbox)
    group_threads = gate.strip(detect_noisy_group_threads(inbox))
    deadlines = gate.items(detect_deadlines(inbox, sent))
    pending_rsvps = gate.items(detect_pending_rsvps(inbox))

    # Update ledger with new findings (atomic writes via SQLite)
    update_ledger_from_analysis([], dropped, travel)

    open_obligations = _ledger_mod.get_open_entries()
    _mark_keep(open_obligations)
    availability = compute_merged_availability(calendar, not_read=calendar_not_read)

    # RESET delta tracking for the new week
    # This means Monday morning's run will be a "first run" with full context
    save_seen_messages(set())
    save_seen_conversations({})

    # For the weekly audit, we send the FULL dropped threads and obligations
    # but we keep it targeted: only the top items by severity, with
    # enough context for Claude (Opus) to do pattern analysis
    briefing = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "full-weekly",
        "mail_gate": gate.summary(),
        "summary": {
            "inbox_total": len(inbox),
            "sent_window_days": sent_days_back,
            "sent_count": len(sent),
            "flagged_count": len(flagged),
            "events_next_21d": _events_ahead(calendar, calendar_not_read),
            "open_obligations": len(open_obligations),
            "archived_this_week": sum(1 for o in open_obligations if o.get("email_archived")),
            "todo_lists": len(todo_lists),
        },
        # Weekly gets full list, but capped to keep tokens reasonable
        "dropped_threads": dropped[:25],
        "needs_response": needs_resp[:15],
        "scheduling_requests": scheduling,
        "travel_reimbursement": travel,
        "availability_merged": availability[:20],
        "calendar_fetch_errors": LAST_CALENDAR_FETCH_ERRORS,
        # The wh windows by day: the owner's working hours.
        "work_hours": LAST_WORK_HOURS,
        "open_obligations": open_obligations,
        "recently_closed": _mark_rows(_ledger_mod.get_recently_closed(days=7)[:20]),
        "close_proposals": _mark_rows(_close_proposals(open_obligations)),
        # The PARA pass: projects (horizon project) with no open items and
        # no activity for 30 days, for the audit to propose as dormant.
        "project_hygiene": _project_hygiene(),
        "working_hours": working_hours,
        "todo_lists": [
            {"id": l["id"], "name": l["displayName"]} for l in todo_lists
        ],
        # --- New skill data ---
        "noisy_group_threads": group_threads[:15],
        "deadline_items": deadlines[:20],
        "pending_rsvps": pending_rsvps[:15],
    }

    return _case_surface.apply_briefing(briefing, _case_view(open_obligations))


def run_list_digest() -> dict:
    """Mailing-list digest triage input for skills/list-digest.md: the
    digests found in the inbox, split into items, job posts already
    dropped. The logic lives in list_digest.py; it is registered here so
    run-agent.sh keeps a single preprocess entry point per agent."""
    import list_digest
    return list_digest.collect()


def run_admissions_digest() -> dict:
    """The weekly admissions-inquiry digest input for the academic pack's
    admissions-digest skill: the last week of the admissions-inquiries
    folder, grouped by sender. The logic lives in admissions_filter.py."""
    import admissions_filter
    if not admissions_filter.enabled():
        return {"mode": "admissions-digest", "digests": [], "disabled": True}
    return keep_admissions_digest(admissions_filter.collect())


def keep_admissions_digest(data: dict, cfg: dict | None = None, *, index: dict | None = None,
                           ctx: dict | None = None) -> dict:
    """The admissions digest's input as the hosted lane may read it: this
    mode feeds the Claude or Codex lane (the local digest lane,
    remote_digests.py, reads the folder itself). With a local model set
    up, each message kept from hosted models (privacy_rules.py: applicant
    mail is, by default) loses its text: a summary-level one carries the
    local model's record instead, a local or facts one nothing but its
    subject, date and flags. With no local model only the rules the user
    stated keep a message (privacy_rules.stated), and with none of them the
    input is as it was read, less the mark of its reader (WHOLE_SCORE)."""
    import admissions_filter as af
    import remote_llm
    import model_routing
    cfg = cfg if cfg is not None else remote_llm.config()
    import privacy_rules
    alone = not model_routing.keeps_mail(cfg)
    if alone and not privacy_rules.stated_holds():
        for g in data.get("digests") or []:
            for m in g.get("messages") or []:
                m.pop(af.WHOLE_SCORE, None)
        return data
    import mail_gate
    import mail_privacy
    index = index if index is not None else mail_privacy.load_index()
    ctx = ctx if ctx is not None else mail_privacy.keep_context(cfg)
    if alone:
        ctx = privacy_rules.stated(ctx)
        cfg = ctx["cfg"]
    kept = 0
    for g in data.get("digests") or []:
        for m in g.get("messages") or []:
            rec = index["by_id"].get(m.get("message_id") or "")
            msg = {"id": m.get("message_id") or "", "conversationId": m.get("conversation_id") or "",
                   "subject": m.get("subject") or "",
                   "from": {"emailAddress": {"address": g.get("from") or "", "name": g.get("name") or ""}},
                   af.WHOLE_SCORE: m.pop(af.WHOLE_SCORE, None)}
            dec = mail_privacy.text_decision(rec, msg, m.get("text") or "", cfg, index=index, ctx=ctx)
            if dec["level"] == "full":
                continue
            kept += 1
            ok = rec is not None and rec.get("status") == "ok"
            m["text"] = mail_gate.remote_text(rec) if dec["level"] == "summary" and ok else ""
            m["kept_level"] = privacy_rules.plain(dec["level"])
    if kept:
        data["kept_note"] = (f"{kept} message(s) are kept from hosted models: each shows its "
                             "subject and date, and a summary only where kept_level is Summary.")
    return data


# Modes that read the inbox for triage. Each first runs the admissions
# filter, so an applicant's cold email is in its folder before any
# detector can turn it into a needs-response row.
ADMISSIONS_SWEEP_MODES = ("full-daily", "scheduling-check", "priority-check",
                          "intake-check", "full-weekly")

MODES = {
    "full-daily": run_full_daily,
    "scheduling-check": run_scheduling_check,
    "priority-check": run_priority_check,
    "intake-check": run_intake_check,
    "full-weekly": run_full_weekly,
    "list-digest": run_list_digest,
    "admissions-digest": run_admissions_digest,
}

if __name__ == "__main__":
    # A tick: its Graph calls run in the background lane unless its caller
    # set one (retry_policy.graph_lane).
    import retry_policy
    retry_policy.set_graph_lane(retry_policy.BACKGROUND, only_if_unset=True)
    parser = argparse.ArgumentParser(description="EA Preprocessor")
    parser.add_argument(
        "--mode",
        choices=MODES.keys(),
        required=True,
        help="Processing mode",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Output file (default: stdout)",
    )
    parser.add_argument(
        "--rerun",
        action="store_true",
        help="Clear surfaced state and re-surface all items (use after detection improvements)",
    )
    args = parser.parse_args()

    if args.rerun:
        # Clear surfaced-responses so all items are treated as new
        save_surfaced_responses({})
        print("Rerun: cleared surfaced-responses state", file=sys.stderr)

    import requests as _req

    # The inbox window reads of this run (the admissions sweep's and the
    # check's own) come from the last tick's listing when there is a fresh
    # one (mail_snapshot), and so do its sent reads of up to seven days.
    import mail_snapshot
    if accounts.share_tick_reads(mail_snapshot.MAX_AGE_WINDOW):
        graph = accounts.with_shared_reads(graph)
    THREAD_KEYS_FILL = True

    if args.mode in ADMISSIONS_SWEEP_MODES:
        import admissions_filter
        admissions_filter.preprocess_hook()

    for _attempt in range(1, 3):
        try:
            if args.mode in ("full-daily",):
                result = MODES[args.mode](force_full=args.rerun)
            else:
                result = MODES[args.mode]()
            break
        except (_req.exceptions.ConnectionError, _req.exceptions.Timeout) as e:
            if _attempt == 2:
                raise
            print(f"Preprocessor failed (attempt {_attempt}/2): {e}",
                  file=sys.stderr)
            print("Retrying in 10s...", file=sys.stderr)
            time.sleep(10)

    # The rows this run and the lanes since the last tick wrote get their
    # privacy label before a lane reads the ledger.
    import mail_privacy
    mail_privacy.sync_levels()

    if args.output:
        # The whole data stays owner-private for the owner's own readers;
        # the file in the resident's state dir is what a lane on its own
        # may read (briefing_copy, the chat-reads rule).
        import briefing_copy
        briefing_copy.write(args.output, result)
        print(f"Written to {args.output}", file=sys.stderr)
    else:
        print(json.dumps(result, indent=2))

    # The project link at intake (project_intake.py): the rows this run
    # and the lanes since the last one made get their project, as an
    # annotation. Off outside an owner process or by its switch; it never
    # fails the run.
    import project_intake
    project_intake.after_run()
    # Then a new mail row that may belong with an open row is offered to
    # the owner beside it (same_matter.py: an annotation and two taps on
    # Home); off by its switch, never failing the run.
    import same_matter
    same_matter.after_run()
