#!/usr/bin/env python3
"""Holds on the times an offer promised, from the send until the thread
settles.

When a message that offers or confirms times goes out (the Send button,
"I sent it myself", or a send from Outlook the bot notices), each time it
names is held on the owner's Outlook calendar with an EA hold: tentative,
tagged "EA Hold", no attendees, titled "Hold: offered to <who>". No other
meeting is put there while the other side decides: the solver reads the
hold as busy, says the slot is "on hold for an open offer", and the draft
gate (offer_check) refuses a reply to anyone else that names it.

Placed by place(), at most MAX_HOLDS per message, a window held up to
MAX_MINUTES, and only on a time that is free now (validate-draft, the
thread's own holds left out): a time already taken, already passed or
the recipients' own meeting gets none. Not placed when the owner said
not to: for one draft (the draft verbs' --no-hold, mark_no_hold), or for
every offer (the setting `offer_holds.days` at 0).

Released (clear-hold, which deletes only the EA's own holds):
  - the other side picks a time: the thread's holds on the other times
    (sched_acceptance.stage); the picked one stays until the invite exists
  - an event is created over a hold, the accepted invite included
    (release_overlapping, from the bot's Create)
  - a newer offer on the same thread: holds on times it no longer names
  - the offer goes stale: `offer_holds.days` days after the send (sweep)
  - the time passes (sweep)
  - the owner says to drop it: the lane runs `graph_actions.py clear-hold`,
    which forgets the record (forget); a hold he deleted by hand is
    forgotten when it comes due

Store: offer-holds.json in the owner-private directory: the holds, each
with its thread, and the drafts marked no-hold. Owner processes only (the
bot, the intake, the mediated draft verbs).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STORE_NAME = "offer-holds.json"
HOLD_DAYS = 5          # the waiting-on-reply window (ledger.WAITING_DAYS)
MAX_HOLDS = 4
MAX_MINUTES = 120
NO_HOLD_KEEP_DAYS = 30
GRAPH_ACTIONS = Path(__file__).resolve().parent / "graph_actions.py"


def _offer_check():
    try:
        import offer_check
    except ModuleNotFoundError:
        from preprocessor import offer_check
    return offer_check


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dt(s) -> datetime | None:
    """An ISO time; one with no offset is on the user's clock (a staged
    event keeps its times that way)."""
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if d.tzinfo:
        return d
    try:
        import user_tz
        return d.replace(tzinfo=user_tz.zone())
    except Exception:
        return d.replace(tzinfo=timezone.utc)


def hold_days() -> int:
    """Days a hold stays after the send (preferences setting
    `offer_holds.days`; 0 places none)."""
    try:
        import preferences
        return int(preferences.setting("offer_holds.days", HOLD_DAYS).value)
    except Exception:
        return HOLD_DAYS


# ── the store ─────────────────────────────────────────────────────────

def _path() -> Path:
    import owner_trust
    d = owner_trust.private_dir()
    if not d.exists():
        os.makedirs(d, mode=0o700, exist_ok=True)
    return d / STORE_NAME


def _parse(text: str) -> dict:
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("holds", [])
    data.setdefault("no_hold", {})
    return data


def load() -> dict:
    import owner_trust
    try:
        return _parse(owner_trust.read_owner_file(_path()).decode("utf-8", errors="replace"))
    except FileNotFoundError:
        return _parse("")


def _update(fn) -> None:
    import owner_trust

    def change(old: str):
        data = _parse(old)
        fn(data)
        return json.dumps(data, indent=1)
    owner_trust.update_owner_file(_path(), change)


def holds_for(conversation_id: str) -> list[dict]:
    if not conversation_id:
        return []
    return [h for h in load()["holds"] if h.get("conversation_id") == conversation_id]


def hold_ids(conversation_id: str) -> list[str]:
    """The event ids of the thread's own holds (what its own reply or
    invite may name: offer_check's `ignore`)."""
    return [h["event_id"] for h in holds_for(conversation_id) if h.get("event_id")]


def mark_no_hold(draft_id: str) -> None:
    """The owner said this draft's times are not to be held."""
    if not draft_id:
        return
    now = _now()

    def fn(data):
        keep = now - timedelta(days=NO_HOLD_KEEP_DAYS)
        data["no_hold"] = {k: v for k, v in data["no_hold"].items() if (_dt(v) or now) >= keep}
        data["no_hold"][draft_id] = now.isoformat()
    _update(fn)


def no_hold(draft_id: str) -> bool:
    return bool(draft_id) and draft_id in load()["no_hold"]


def forget(event_id: str) -> None:
    """Drop the record of a hold that is gone (cleared by the lane or by hand)."""
    if event_id:
        _update(lambda data: data.__setitem__(
            "holds", [h for h in data["holds"] if h.get("event_id") != event_id]))


# ── the calendar ──────────────────────────────────────────────────────

def _run(argv: list[str], timeout: int = 60) -> dict:
    try:
        p = subprocess.run([sys.executable, str(GRAPH_ACTIONS)] + argv, capture_output=True,
                           text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        out = p.stdout or ""
        return json.loads(out[out.index("{"):]) if "{" in out else {}
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return {}


def create(subject: str, start: str, end: str) -> str:
    """Create one EA hold on Outlook as the bot creates a guestless event
    (its own confirmation token, no button); the event id, or ''."""
    tok = _run(["request-confirm", "--action", "create_event", "--message-id", subject,
                "--description", "Hold on a time an offer promised"], timeout=15).get("token")
    if not tok:
        return ""
    out = _run(["create-event", "--subject", subject, "--start", start, "--end", end,
                "--attendees", "", "--hold", f"--confirm-token={tok}"])
    return str(out.get("id") or "") if out.get("status") in ("event_created", "created") else ""


def clear(event_id: str) -> str:
    """clear-hold on one hold: 'cleared', 'gone' (no such event any more)
    or 'kept' (refused or failed)."""
    out = _run(["clear-hold", "--event-id", event_id])
    if out.get("status") == "hold_cleared":
        return "cleared"
    err = f"{out.get('error') or ''} {out.get('reason') or ''}".lower()
    return "gone" if ("404" in err or "not found" in err or "itemnotfound" in err) else "kept"


def _overlap(a_start, a_end, b_start, b_end) -> bool:
    a0, a1, b0, b1 = _dt(a_start), _dt(a_end), _dt(b_start), _dt(b_end)
    return bool(a0 and a1 and b0 and b1 and a0 < b1 and b0 < a1)


# ── placing ───────────────────────────────────────────────────────────

def place(conversation_id: str, body: str, recipients, *, draft_id: str = "", who: str = "",
          now: datetime | None = None, runner=None, creator=None, clearer=None) -> list[dict]:
    """Hold each time a sent message offered or confirmed, and release the
    thread's holds on times it no longer names. Returns the holds placed."""
    days = hold_days()
    if days <= 0 or (draft_id and no_hold(draft_id)):
        return []
    import accounts
    if accounts.calendar_write_refusal(owner=True):
        return []  # a calendar that is only read takes no hold
    import institution
    own = institution.own_address()
    people = [a for a in (str(x or "").strip().strip("<>").lower() for x in recipients or ())
              if a and a != own]
    if not people:
        return []
    oc = _offer_check()
    slots = oc.offered_slots(body, now)
    if not slots:
        return []
    creator, clearer = creator or create, clearer or clear
    # A newer offer on the thread replaces the older one.
    stale = [h for h in holds_for(conversation_id)
             if not any(_overlap(h.get("start"), h.get("end"), s, e) for s, e in slots)]
    for h in stale:
        _release([h], clearer, "a newer offer on the thread")
    mine = holds_for(conversation_id)
    sent_at = (now or _now()).astimezone(timezone.utc).isoformat()
    who = (who or people[0])[:60]
    placed = []
    for start, end in slots[:MAX_HOLDS]:
        s, e = _dt(start), _dt(end)
        if s is None or e is None:
            continue
        e = min(e, s + timedelta(minutes=MAX_MINUTES))
        end = e.isoformat()
        if any(_overlap(h.get("start"), h.get("end"), start, end) for h in mine):
            continue
        parsed = oc.check([start], people, duration=int((e - s).total_seconds() // 60),
                          ignore=[h["event_id"] for h in mine if h.get("event_id")], runner=runner)
        if parsed is None or any(isinstance(i, dict) and i.get("type") == "conflict"
                                 for i in parsed.get("issues") or []):
            continue  # unknown, taken, or their own meeting: no hold
        event_id = creator(oc.HOLD_PREFIX + who, start, end)
        if not event_id:
            continue
        rec = {"conversation_id": conversation_id, "event_id": event_id, "start": start,
               "end": end, "sent_at": sent_at, "draft_id": draft_id, "recipients": people}
        _update(lambda data, rec=rec: data["holds"].append(rec))
        mine.append(rec)
        placed.append(rec)
    return placed


def sent_offer(conversation_id: str, since: float, messages=None) -> dict:
    """The user's own message sent in the thread at or after `since` (epoch,
    a minute's slack): {"body", "recipients", "sent"}, or {}. `messages`
    stands in for the thread read (tests)."""
    import sched_thread_state as st
    if messages is None:
        if not conversation_id:
            return {}
        try:
            import accounts
            graph_client = accounts.mail()
            messages, _trunc = graph_client.get_conversation_messages(conversation_id, top=20)
        except Exception:
            return {}
    import institution
    own = institution.own_address()
    mine = []
    for m in messages or []:
        if m.get("isDraft") or st._addr(m) != own:
            continue
        sent = _dt(st._when(m))
        if sent and sent.timestamp() >= since - 60:
            mine.append((sent, m))
    if not mine:
        return {}
    sent, m = max(mine, key=lambda x: x[0])
    return {"body": st._text(m), "recipients": st.addrs(m, "to") + st.addrs(m, "cc"),
            "sent": sent.isoformat()}


# ── releasing ─────────────────────────────────────────────────────────

def _release(holds: list[dict], clearer, why: str) -> list[dict]:
    done = []
    for h in holds:
        outcome = clearer(h["event_id"])
        if outcome in ("cleared", "gone"):
            forget(h["event_id"])
            done.append(dict(h, released=why))
    return done


def release(conversation_id: str, *, keep_start: str = "", keep_end: str = "", why: str = "",
            clearer=None) -> list[dict]:
    """Release the thread's holds, but the one over [keep_start, keep_end)
    (the time the other side picked, held until its invite exists)."""
    holds = [h for h in holds_for(conversation_id)
             if not (keep_start and _overlap(h.get("start"), h.get("end"), keep_start,
                                             keep_end or keep_start))]
    return _release(holds, clearer or clear, why or "the other side picked a time")


def release_overlapping(start: str, end: str, *, clearer=None) -> list[dict]:
    """An event was created over [start, end): the holds there are done."""
    holds = [h for h in load()["holds"] if _overlap(h.get("start"), h.get("end"), start, end)]
    return _release(holds, clearer or clear, "an event was created at that time")


def sweep(now: datetime | None = None, *, clearer=None) -> list[dict]:
    """Release the holds whose offer went stale or whose time passed (one
    deleted by hand is forgotten then)."""
    now = now or _now()
    days = hold_days()
    due = []
    for h in load()["holds"]:
        sent, end = _dt(h.get("sent_at")), _dt(h.get("end"))
        if (end and end <= now) or (sent and days > 0 and sent + timedelta(days=days) <= now) \
                or days <= 0:
            due.append(h)
    return _release(due, clearer or clear, "the offer went stale")


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("list", help="the holds kept for open offers")
    sub.add_parser("sweep", help="release the stale ones")
    a = ap.parse_args(argv)
    if a.verb == "list":
        print(json.dumps(load()["holds"], indent=2))
    else:
        print(json.dumps(sweep(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
