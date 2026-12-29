#!/usr/bin/env python3
"""Briefings on the remote model: the morning briefing and the afternoon
update without a Claude run (docs/llm-lanes.md, "Briefings").

run-agent.sh calls this for morning-briefing and afternoon-catchup after
the preprocessor has written the lane's JSON, and posts what it prints as
it posts a Claude lane's text. The weekly audit has its own lane (remote_audit.py).

    remote_briefing.py run --agent morning-briefing|afternoon-catchup
                           --briefing <json> --run-id <cron-...>
                           [--stale] [--dry-run] [--preview]

Switch: `"briefings": "remote"` in remote-llm.json. Off, or outside an
owner process, `run` exits 3 and run-agent.sh runs the Claude lane.

The morning run:
  1. Code gives every candidate item a ref: today's ranked queue, new mail
     that needs a reply, dropped threads, RSVPs, and the open ledger rows
     (deadlines, follow-ups, stale rows). New mail kept on the machine is
     not a candidate (the mail gate leaves it out). Each candidate carries
     its keep level (keep_gate: its labels and the mail's records, failing
     closed).
  2. One remote call, under a strict schema, picks by ref: the ordered
     "get done today" list with when and why, the flexes, the replies to
     draft and what each must say, the decisions for the user, and the
     items to hand to Claude. A ref the call invents is dropped. An item
     kept below Summary is never handed off: code lists it under Needs
     you as kept on the owner's own model.
  3. Code applies the rails: no draft to a dean or a program officer, on
     money, a contract or a legal matter, for a decline, or to someone
     outside the institution's safety-rail domain the user never wrote
     to; and draft_gate's rules: no draft on a thread the user already
     said gets no reply (one quiet question instead, asked once), for a
     choice only he makes (never a meeting request: that is the
     scheduling lane's), for a yes or no to taking part in a program or a
     committee, or for a reply-all to many people. Each becomes a decision for the
     user, with Yes and No buttons where the ask is yes or no.
  4. Each draft: email_writer writes the body (write_reply); nothing is
     staged yet.
  5. Code renders the post in the skill's shape, naming each item once.
     The pre-send review (briefing_review) checks it: code's own checks,
     then the hosted model by ref; its drops, moves, holds and rewrites
     apply, and the post is rendered again with what it changed. When it
     fails, the open-claims audit runs as before.
  6. The replies the review did not hold are staged (stage_reply:
     graph_actions create-reply under this run's id, so the bot posts its
     Send block as for any cron draft; the row's last_action; draft_ab's
     send measure). Escalations it did not drop go to the bot's queue
     (ESCALATIONS); the bot opens one EA topic for a briefing's items,
     and one Claude session reads their threads.
  7. Where the slices are on (briefing_rooms.enabled: on Slack; on the
     web chat only when the switch says true), each project room with
     items in the post gets its slice, in a new topic, as the review
     placed them; the EA post names those rooms in one line.
  8. The post's sections after the review are kept beside the run
     (home_view, HOME_FILE, with this run's id): the hosted pass rewrites
     the stored briefings of those items (home_deeper.hosted_pass_for_run)
     and the work record marks them shown. Home's Today never lists them;
     it lists the ranking and the ledger (docs/webchat.md, Home).
The afternoon run picks what is new since the morning and what is still
pending; it escalates nothing. When the remote model cannot answer, code
renders the ranked queue alone and the post says so.

Both runs then work the reply queue (the briefing's `reply_backlog`: the
threads where the other side wrote last, a day or more ago). One more
remote call sorts the ones no run has handled into a draft, a decision
for the user or nothing to do. The drafts pass the same rails and
writer; the row records what the run did (`reply_queue`), so no run
drafts or asks twice for the same message. The post has one line for the
whole queue, which names the replies owed for three days or more.

--dry-run does the reads and the remote call, then makes no draft, queues
nothing, closes nothing and prints counts only; the post is in the run
record. --preview (with --dry-run) also posts it for the user where the
mail digests go: the digest channel on the web chat, the `mail-digest`
webhook on Slack (chat_notify.post_digest).

Store: <private_dir>/remote-llm/briefings.jsonl, one record per run, and
escalated.jsonl, the threads handed to Claude (one hand-off per thread a
week). With the work record on (item_work.py), the plan's and the reply
queue's calls carry their candidates as items, code's verdict on the plan
and its rails are recorded, and a live run records each item the post
lists as shown; a --dry-run's calls are marked evaluation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import briefing_sections as _sections  # noqa: E402
import calendar_reads  # noqa: E402
import draft_gate  # noqa: E402
import institution as _institution  # noqa: E402
import keep_gate  # noqa: E402
import ledger as _ledger  # noqa: E402
import packs as _packs  # noqa: E402
import case_surface  # noqa: E402
import item_context  # noqa: E402
import item_work  # noqa: E402
import letter_surface  # noqa: E402,F401  (the letters' own layer; tests reach it here)
import remote_llm  # noqa: E402
import sched_render  # noqa: E402
import urgency as _u  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
ESCALATIONS = EA_DIR / "state" / "remote-escalations.json"
RUNS = "briefings.jsonl"
ESCALATED = "escalated.jsonl"
EXIT_OFF = 3
AGENTS = ("morning-briefing", "afternoon-catchup")
MAX_TOP, MAX_FLEX, MAX_DRAFTS, MAX_ESCALATE = 5, 4, 8, 3
MAX_BACKLOG, MAX_BACKLOG_DECISIONS, MAX_QUEUE_NAMES = 8, 3, 5
CAPS = {"R": 30, "D": 15, "V": 10, "L": 40, "C": 20}
# The drafting rules the planner reads beside its own, at most this long.
DRAFTING_RULES_MAX = 3000
ESCALATE_AGAIN = timedelta(days=7)
QUEUE_MAX_AGE = timedelta(hours=72)
_MONEY = re.compile(r"\$\s?\d|\b(budget|invoice|payment|reimburs\w*|contract|agreement|legal|"
                    r"lawyer|nda|salary|offer letter|purchase order)\b", re.I)
# The roles that make a reply the user's decision: the install's pack's
# `rail_roles` (packs.py; the academic pack: dean, program officer, ...).
_ROLES = _packs.words_pattern("rail_roles")
_DECLINE = re.compile(r"\b(declin\w*|turn (it|this|them) down|not able to|unable to|can(no|')t)\b", re.I)

def _card_place() -> str:
    """Where the cards wait, as the chat front end names it
    (chat_notify.card_place): "your DM" on Slack, "your list on Home" on the
    web chat."""
    import chat_notify
    return chat_notify.card_place()



def active(cfg: dict | None = None) -> bool:
    """The briefings switch at `remote`, or the routing table's `briefing`
    entry (model_routing.py) where it names local or hosted."""
    cfg = cfg if cfg is not None else remote_llm.config()
    return remote_llm.local_for("briefing", cfg.get("briefings") == "remote", cfg)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _tz():
    """The user's zone (user_tz.py: the profile, the scheduling
    preferences, then the system's zone). Every day and clock time the
    briefing shows is on it, never on the machine's clock."""
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None   # astimezone(None): the system's zone


def _date(s) -> date | None:
    try:
        return date.fromisoformat(str(s or "")[:10])
    except ValueError:
        return None


def _clean(text, cap: int = 300) -> str:
    """Model or mail text as one post line: no dashes the user does not
    write, no markup that could break the post, at most `cap` characters."""
    t = " ".join(str(text or "").split())
    t = t.replace("—", ", ").replace("–", "-").replace("*", "").replace("`", "")
    return t[:cap].rstrip(" ,;")


# ── the candidates ────────────────────────────────────────────────────

# The briefing's own guards against stale items, held here in code since
# the remote model only picks refs: a row that is not live today (parked,
# snoozed, follow-up, closed) is never a candidate; mail in a conversation
# a row closed this week is not news; a draft is never made for an item
# the user has already answered (check_plan); a draft claim the preprocessor
# found stale is shown as stale. A message in a thread he answered earlier
# is news only when it asks something new: that is the model's call, told
# by `replied_earlier`, since a reply after the message never gets here.
# A row the owner holds (his Not done: ledger.is_held) is not live either:
# the preprocessor leaves it out, and the rooms' slices read the whole ledger.
_NOT_LIVE = ("snoozed", "follow_up", "completed", "closed")
_RECONCILED = "[auto-reconciled-drafts"


def _live_row(o: dict, today: date, rows_by_id: dict | None = None) -> bool:
    """Open, and not put off by the owner (Later, Not done), nor a part of
    an item he put off (ledger.group_put_off)."""
    return o.get("status", "open") not in _NOT_LIVE and not _ledger.group_put_off(o, rows_by_id, today)


def _last_action(o: dict) -> str:
    """The row's last action, with preprocess.reconcile_draft_claims' note
    first when it found the draft the text promises gone: the note is
    appended at the end and would fall past the cut."""
    la = str(o.get("last_action") or "")
    if _RECONCILED in la:
        note = la[la.index(_RECONCILED):].split("]", 1)[-1].strip()
        return f"(note: {note}) {la[:la.index(_RECONCILED)].strip()}"[:200]
    return la[:200]


def candidates(b: dict, *, today: date) -> dict[str, dict]:
    """{ref: item}. Every fact the post shows comes from these items; the
    remote model only picks refs and writes the short lines."""
    by_id = {str(o.get("id")): o for o in b.get("open_obligations") or [] if isinstance(o, dict) and o.get("id")}
    opens = [o for o in b.get("open_obligations") or [] if _live_row(o, today, by_id)]
    closed_convs = {r.get("conversation_id") for r in b.get("recently_closed") or []
                    if r.get("conversation_id")}
    by_mid = {o.get("source_message_id"): o for o in opens if o.get("source_message_id")}
    by_conv = {o.get("conversation_id"): o for o in opens if o.get("conversation_id")}
    out: dict[str, dict] = {}
    counts: dict[str, int] = {}

    def add(prefix: str, item: dict) -> None:
        if counts.get(prefix, 0) >= CAPS[prefix]:
            return
        counts[prefix] = counts.get(prefix, 0) + 1
        out[f"{prefix}{counts[prefix]}"] = item

    seen_rows: set[str] = set()
    for prefix, key, kind in (("R", "new_needs_response", "reply"),
                              ("D", "new_dropped_threads", "dropped"),
                              ("V", "pending_rsvps", "rsvp")):
        for it in b.get(key) or []:
            mid, conv = it.get("message_id") or "", it.get("conversation_id") or ""
            row = by_mid.get(mid) or by_conv.get(conv) or {}
            # An RSVP item names no conversation: its row does.
            conv = conv or str(row.get("conversation_id") or "")
            if conv and conv in closed_convs:
                continue  # a row on this thread closed this week
            rec = it.get("remote_record") or {}
            due, tags = str(rec.get("deadline") or "")[:10], []
            d = _date(due)
            optional = bool(d) and _ledger.record_asks_nothing(rec)
            if d and d < today and str(rec.get("scheduling") or "").lower() in _ledger.MEETING_KINDS:
                # The record's date is the meeting's; held, it is history.
                tags, due = [f"the meeting was {d:%b} {d.day}"], ""
            elif optional:
                # Nothing is asked of him: the date is a chance or an
                # event, never a due date (off the banner and the do-list).
                tags, due = [_optional_tag(d, today)], ""
            import mail_completion
            mode = mail_completion.response_mode(dict(row, remote_record=rec))
            item = {"kind": "work" if mode in mail_completion.WORK_MODES else kind,
                    "response_mode": mode, "closes_on": row.get("closes_on") or "",
                    "title": it.get("subject") or "(no subject)",
                    "who": it.get("from_name") or it.get("from") or "", "from": it.get("from") or "",
                    "message_id": mid, "conversation_id": conv,
                    "summary": it.get("body_preview") or "", "ask": rec.get("ask") or "",
                    "people": rec.get("people") or [], "due": due, "tags": tags,
                    "cc_only": bool(it.get("user_is_cc_only")),
                    "in_chat": bool(it.get("mentioned_in_chat") or it.get("mentioned_in_slack")),  # the old name too: a briefing written before the rename
                    # Sent mail checked in code (preprocess.split_replied_items):
                    # the user wrote to this sender, in another thread, after
                    # their message. Not a reply, but not untouched news.
                    "wrote_since": it.get("wrote_to_since") or None,
                    # He answered an earlier message in this thread; this one
                    # came after (a reply after it never reaches the briefing).
                    "replied_earlier": bool(it.get("user_already_replied_in_thread")),
                    "unread_by_remote": bool(it.get("remote_unread")),
                    "optional": optional,
                    "ledger_id": row.get("id") or "",
                    "brief": row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else None,
                    # What draft_gate reads: the record's state, the people a
                    # reply-all reaches, and the owner's earlier word on the thread.
                    "state": rec.get("state") or "", "scheduling": rec.get("scheduling") or "none",
                    **{k: it[k] for k in ("to", "cc") if isinstance(it.get(k), list)},
                    "owner_said": _carried(b, conv, row),
                    "asked": _asked(row, it.get("received") or ""),
                    # The headers a kept item's line may name (keep_gate.kept_line).
                    "received": it.get("received") or "", "subject": it.get("subject") or "",
                    # How far a hosted model may take it (keep_gate): what the
                    # item and its row say; run() adds the mail's records.
                    "keep_level": keep_gate.stricter(keep_gate.label_level(it),
                                                     keep_gate.label_level(row))}
            if item["ledger_id"]:
                seen_rows.add(item["ledger_id"])
            if case_surface.is_case_row(row):
                continue  # one line for its work case (the C refs), never a reply
            if isinstance(row.get("close_proposal"), dict):
                continue  # looks done: on the "Looks done?" line, not an ask
            if (optional or _attend_only(item["ask"])) and on_calendar(item["title"], d, b, today):
                continue  # its event is on the calendar line already
            add(prefix, item)
    stale = {o.get("id") for o in b.get("stale_obligations") or []}
    resurrected = {o.get("id") for o in b.get("resurrected_follow_ups") or []}
    rows = list(opens) + [o for o in (b.get("stale_obligations") or []) if o.get("id") not in
                          {r.get("id") for r in opens} and _live_row(o, today, by_id)]
    for o in rows:
        lid = o.get("id") or ""
        if not lid or lid in seen_rows or isinstance(o.get("close_proposal"), dict):
            continue
        seen_rows.add(lid)
        if case_surface.is_case_row(o):
            continue  # a part of a work case (a letter's destination): its case is one C ref
        if _ledger.waiting_on_reply(o, today):
            continue  # his question is out: on the "Waiting on replies" line
        if o.get("merged_into"):
            continue  # one item with the row it was merged into, which carries it
        if _ledger.waiting_off_list(o, today):
            continue  # others owe it, and nothing is asked of him before their date
        tags = [t for t, on in (("stale", lid in stale), ("follow-up due", lid in resurrected)) if on]
        waits = _ledger.waits_on_others(o)
        if waits:
            # Past their date, or they asked him something: never his own work.
            tags.append("others owe this work, not him")
        unanswered = _ledger.unanswered_since(o, today)
        if unanswered:
            tags.append(f"no answer to your question since {unanswered}")
        due = str(o.get("deadline") or "")[:10]
        spent = _ledger.date_spent(o, today)
        optional = bool(_date(due)) and _ledger.lapses(o)
        brief = o.get("thread_brief") if isinstance(o.get("thread_brief"), dict) else None
        if (optional or _attend_only((brief or {}).get("ask") or "")) \
                and on_calendar(o.get("description") or "", _date(due), b, today):
            continue  # its event is on the calendar line already
        if optional and not spent:
            tags.append(_optional_tag(_date(due), today))
            due = ""
        elif spent:
            # A passed date that is not overdue work (the meeting was
            # held; the user wrote back after it) leaves the date banner
            # and reaches the model as history, not as a due date.
            d = _date(due)
            tags.append(f"its {d:%b} {d.day} date passed; {spent}")
            due = ""
        conv = str(o.get("conversation_id") or (brief or {}).get("conversation_id") or "")
        add("L", {"kind": "ledger", "title": o.get("description") or lid,
                  "closes_on": o.get("closes_on") or "", "letter": o.get("letter"),
                  "who": o.get("from_name") or o.get("from_email") or "",
                  "from": o.get("from_email") or "", "ledger_id": lid,
                  "brief": brief,
                  "wrote_since": ({"at": "", "subject": "this thread"}
                                  if brief and brief.get("user_replied_after_latest")
                                  else elsewhere_since(o)),
                  **({"elsewhere": _ledger.elsewhere(o)} if _ledger.elsewhere(o) else {}),
                  "message_id": o.get("source_message_id") or "",
                  "conversation_id": o.get("conversation_id") or "",
                  "summary": item_context.own_notes(o.get("notes"))[:400],
                  "last_action": _last_action(o),
                  "due": due, "tags": tags, "optional": optional, "waiting": waits,
                  "type": o.get("type") or "",
                  "ask": str((brief or {}).get("ask") or ""),
                  "state": str((brief or {}).get("state") or ""),
                  "scheduling": str((brief or {}).get("scheduling") or "none"),
                  "owner_said": _carried(b, conv, o),
                  "asked": _asked(o, str((brief or {}).get("last_inbound") or "")),
                  "received": str(o.get("kept_received") or (brief or {}).get("last_inbound")
                                  or (brief or {}).get("latest") or ""),
                  "subject": str((brief or {}).get("subject") or ""),
                  "keep_level": keep_gate.label_level(o)})
    # One item per work case, letters first (case_surface): its line is
    # code's, its date the nearest open due date; the preprocessor took
    # its parts' rows and mail out of every list above.
    for e in case_surface.briefing_entries(b):
        add("C", case_surface.candidate(e))
    # The owner's word on each item, read live through the one definition
    # (item_context): a reopen ends it, a work case's own decision counts,
    # and the word the briefing file carries is read only for the fallback.
    item_context.attach_words(list(out.values()), lane="plan")
    return out


# ── one item, shown once: Still open and the cards ────────────────────
# An item a post or Home showed before, with no act and no change since
# (item_change.classify), is not named again: the post counts it in one
# line and Home folds it under Still open. An item with a live card in
# Action requests (a Send card, a close card, the Replies card) is the
# card's: the post does not name it beside the card.

STILL_OPEN_LINE = (":zzz: *Still open*: {n} you saw before, with nothing new since. They are on Home "
                   "under Still open, and each comes back when something changes.")


def seen_live(cands: dict[str, dict]) -> dict:
    """What selection reads, live: the record of showings, the work events
    on the candidates' rows and the rows and threads live cards name. A
    read that fails gives no record (nothing is Still open) or no cards."""
    import item_change
    ids = [str(c.get("ledger_id")) for c in cands.values() if c.get("ledger_id")]
    out: dict = {"showings": None, "events": None, "card_ids": set(), "card_convs": set()}
    try:
        events = item_change.event_times(ids)
        if events is not None:
            out.update(showings=item_change.load(), events=events)
    except Exception as e:
        print(f"remote_briefing: what was shown before is unread: {str(e)[:160]}", file=sys.stderr)
    try:
        import web_requests
        out["card_ids"], out["card_convs"] = web_requests.live_card_keys()
    except Exception as e:
        print(f"remote_briefing: the live cards are unread: {str(e)[:160]}", file=sys.stderr)
    return out


def select_new(cands: dict[str, dict], b: dict, *, now: datetime, seen: dict | None) -> tuple[list, list]:
    """Take out of `cands` (in place) each item a live card carries and each
    one that is Still open; ([refs Still open], [refs on a card]). A case
    keeps its own dates (quiet_cases) and is never taken out here."""
    import item_change
    seen = seen or {}
    rows = {str(o.get("id")): o for o in b.get("open_obligations") or [] if isinstance(o, dict) and o.get("id")}
    rows.update({str(o.get("id")): o for o in b.get("stale_obligations") or []
                 if isinstance(o, dict) and o.get("id") and str(o.get("id")) not in rows})
    card_ids, card_convs = set(seen.get("card_ids") or ()), set(seen.get("card_convs") or ())
    quiet, carded = [], []
    for ref, c in list(cands.items()):
        if case_surface.is_case(c):
            continue
        lid, conv = str(c.get("ledger_id") or ""), str(c.get("conversation_id") or "")
        if (lid and lid in card_ids) or (conv and conv in card_convs):
            carded.append(ref)
            cands.pop(ref)
            continue
        if seen.get("showings") is None:
            continue
        verdict = item_change.classify(item_change.entry(seen["showings"], lid, conv), rows.get(lid),
                                       now=now, events=seen.get("events"), zone=_tz(), same_day=False)
        if not item_change.shows(verdict):
            quiet.append(ref)
            cands.pop(ref)
    return quiet, carded


def shown_items(view: dict | None, drafts: list[dict], cands: dict[str, dict]) -> list[tuple]:
    """(row id, conversation id, True) of each item this post showed: its
    lines (home_view) and the drafts it staged (their Send cards).
    Each is a first showing: a post names only what is new or changed."""
    out = [(str(it.get("ledger_id") or ""), str(it.get("conversation_id") or ""), True)
           for it in (view or {}).get("items") or []]
    for d in drafts or []:
        c = cands.get(d.get("ref")) or {}
        if d.get("ok") and not d.get("dry_run"):
            out.append((str(c.get("ledger_id") or ""), str(c.get("conversation_id") or ""), True))
    return [x for x in out if x[0] or x[1]]


# An ask that is only to be at an event: the calendar holds it.
_ATTEND = re.compile(r"^\s*(?:please\s+)?(?:attend|join|come\s+to|go\s+to|be\s+at|"
                     r"participate\s+in)\b", re.I)
# Words that name no event: a calendar line and a notice share them by chance.
_CAL_STOP = frozenset((
    "reminder remind invitation invite invited meeting event events the and for with your you "
    "from this that are due today tomorrow week next please join attend all new update "
    "monday tuesday wednesday thursday friday saturday sunday jan feb mar apr may jun jul aug "
    "sep sept oct nov dec january february march april june july august september october "
    "november december").split())


def _attend_only(ask: str) -> bool:
    return bool(_ATTEND.match(ask or ""))


def _event_words(text) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9]{2,}", str(text or "").lower())
            if w not in _CAL_STOP}


def on_calendar(title: str, when: date | None, b: dict, today: date) -> str:
    """The subject of the calendar event on `when` (today or tomorrow, the
    days the briefing has) that shares two or more words with `title`, or
    ''. A notice of an event he has on his calendar asks nothing more."""
    if when == today:
        events = b.get("todays_events") or []
    elif when == today + timedelta(days=1):
        events = b.get("tomorrows_events") or []
    else:
        return ""
    words = _event_words(title)
    for e in events:
        if len(words & _event_words(e.get("subject"))) >= 2:
            return str(e.get("subject") or "")
    return ""


def _carried(b: dict, conv: str, row: dict) -> list[dict]:
    """The owner's word the briefing file carries for the thread (its
    `owner_decisions`, else the row's `owner_said`): candidates() reads it
    live instead (item_context.attach_words), and this only for the
    fallback, when the live read cannot be had."""
    found = (b.get("owner_decisions") or {}).get(conv) if conv else None
    found = found or row.get("owner_said")
    return [d for d in found if isinstance(d, dict)] if isinstance(found, list) else []


def _asked(row: dict, inbound: str) -> bool:
    """A run already asked the owner about this message, or judged it
    needs no reply (the row's `reply_queue` record for the same inbound
    message): the question is not asked twice."""
    rq = row.get("reply_queue") if isinstance(row.get("reply_queue"), dict) else {}
    return bool(inbound) and rq.get("inbound") == inbound and rq.get("outcome") in ("decision", "left")


def _optional_tag(d: date, today: date) -> str:
    when = "today" if d == today else f"{d:%b} {d.day}"
    if d < today:
        return f"optional: nothing was asked of you; it ended {when}"
    return f"optional: nothing was asked of you; open until {when}"


def top_refs(b: dict, cands: dict[str, dict]) -> list[dict]:
    """today_top in code's order, each entry pointed at its candidate."""
    out = []
    for t in b.get("today_top") or []:
        ref = next((k for k, c in cands.items()
                    if t.get("ref") and t.get("ref") in (c.get("message_id"), c.get("ledger_id"),
                                                         case_surface.top_ref(c) or None)), "")
        if ref:
            out.append({"ref": ref, "reason": t.get("reason") or ""})
    return out


# ── the remote call ───────────────────────────────────────────────────

def _items(*props) -> dict:
    return {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {p: {"type": "string"} for p in props}, "required": list(props)}}


MORNING_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "get_done_today": _items("ref", "when", "why"), "flexes": _items("ref", "line"),
    "drafts": _items("ref", "reply_must_say"), "needs_you": _items("ref", "decision"),
    "escalate": _items("ref", "why", "task")},
    "required": ["get_done_today", "flexes", "drafts", "needs_you", "escalate"]}
AFTERNOON_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "since_morning": _items("ref", "line"), "pending": _items("ref", "line")},
    "required": ["since_morning", "pending"]}

# The role sentence and the rail's words come from the install's pack
# (packs.fill: each <<key>> is a fragment).
MORNING_PROMPT = _packs.fill("""<<briefing.morning>> Answer with JSON only, in the schema.

{profile}
It is {now}.

He wants an ordered do-list fitted to the gaps in his day, then the flexes, then one-line bookkeeping. Every line tells him what to do. Write short plain sentences. Never write an em-dash. Use only the items given, and pick them by ref.

- get_done_today: at most 5 refs, in the order to do them. Start from today_top's order. Drop an item whose summary or last action shows it is settled. An item with `wrote_since` (he has written to that person since their mail) or `in_chat` goes in only if the ask is plainly still open, and the why says what he already did. An item with `replied_earlier` is a new message in a thread he already answered: it goes in, or gets a draft, only when it asks him something new. You may promote an item the ranking cannot see, and the why says so. `when` is a window from today's free time ("before your 9:30", "in the 1-2:30 gap", "first thing"). `why` is a few words on what is left to do or what it unblocks; never the due date alone, which code adds from `due_in`. An item tagged optional asks nothing of him: it never goes in get_done_today or needs_you. A meeting is on his calendar, not a to-do: it goes in only for work he must do before it.
- flexes: at most 4 more refs, one short line each.
- drafts: replies he would send that the item's summary and ask already answer: a yes, an answer he gave before, a link or a form, an intro, a meeting he already agreed. For each, what the reply must say in one or two sentences. When their ask is a question only he can answer (what he plans, what he needs, his use case, his preference), the reply only thanks them and says he will follow up; never answer for him, and never repeat their own message back to them. Never draft for money, a contract or a legal matter; <<rail.senior>>; a decline; a decision only he can make; mail where he is only copied. Those go to needs_you.
- An item with `owner_said` is a thread he already decided: his words in quotes, else what he did. Never draft against it and never put it on the do-list; when it says no reply goes out or that he marked it as needing no reply, leave it to code, which asks him once.
- An item of kind `letter` (a letter he writes for a person, with all its destinations) or `case` (a review, a form or a report he owes, with all its parts) is work with dates, never a reply: it goes in get_done_today when its next date is close, else in flexes or nowhere (code lists it on its own line). Never in drafts, needs_you or escalate.
- needs_you: refs with the decision in one line, and what happens once he decides.
- escalate: at most 3 refs that need more than a reply or a decision: a document to write, a multi-step task, a reply the summary does not say enough to write. Give why, and the task for the assistant. Never an item marked `kept`: it stays on his own model, so it goes to needs_you.
A ref goes in at most one of drafts, needs_you and escalate.

{rules}""")

AFTERNOON_PROMPT = _packs.fill("""<<briefing.afternoon>> Answer with JSON only, in the schema.

{profile}
It is {now}. The morning briefing already covered the day.

- since_morning: at most 4 refs of mail that came in since the morning (R, D and V refs) and needs him, one short line each. Leave out what can wait. Never an item with `wrote_since` or `in_chat`: his sent mail or the EA channel already shows him on it, and the update lists those separately.
- pending: at most 4 open items (any ref) with no action today that still need him, one short line each. An item of kind `letter` or `case` is work he delivers, never a reply; code lists the work due soon itself.
Write short plain sentences. Never write an em-dash. Use only the items given, and pick them by ref.

{rules}""")


_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")


def _at(value, zone: str = "") -> datetime | None:
    """A calendar time on the user's clock (`_tz`). Graph's calendar view
    prints UTC wall-clock with no offset and timeZone "UTC"; a free slot
    carries its offset. A time with neither is UTC."""
    m = _TIME.match(str(value or "").strip())
    if not m:
        return None
    try:
        if m.group(2):
            dt = datetime.fromisoformat(m.group(1) + ("+00:00" if m.group(2) == "Z" else m.group(2)))
        else:
            try:
                src = ZoneInfo(zone) if zone and zone.upper() != "UTC" else timezone.utc
            except Exception:
                src = timezone.utc
            dt = datetime.fromisoformat(m.group(1)).replace(tzinfo=src)
    except ValueError:
        return None
    return dt.astimezone(_tz())


def _event_times(e: dict) -> tuple[datetime | None, datetime | None]:
    st, en = e.get("start") or {}, e.get("end") or {}
    return _at(st.get("dateTime"), st.get("timeZone") or ""), _at(en.get("dateTime"), en.get("timeZone") or "")


def _span(start: datetime | None, end: datetime | None) -> str:
    """'9:30-10:30 AM' on the user's clock."""
    if start and end:
        return sched_render.clock_range(start, end)
    return sched_render.clock(start) if start else ""


def _calendar(b: dict, today: date) -> list[str]:
    out = []
    for e in b.get("todays_events") or []:
        if e.get("isAllDay"):
            out.append(f"all day: {_clean(e.get('subject'), 80)}")
            continue
        start, end = _event_times(e)
        if start:
            out.append(f"{_span(start, end)} {_clean(e.get('subject'), 80)}")
    return out[:14]


def calendar_for_model(b: dict, today: date) -> list[str]:
    """Today's events as a prompt carries them. Calendars on this Mac that
    were not read say so: an empty list means a day with no event."""
    lines = _calendar(b, today)
    if not lines and calendar_reads.mac_not_read(b):
        return ["NOT READ: the calendar could not be read. Do not say that the day is free or empty."]
    return lines


def _free(b: dict, today: date) -> list[str]:
    out = []
    for s in b.get("availability_merged") or []:
        start, end = _at(s.get("start")), _at(s.get("end"))
        if start and start.date() == today:
            out.append(_span(start, end))
    return out[:10]


def elsewhere_since(row: dict) -> dict | None:
    """A ledger row's `wrote_since` from its `elsewhere` record (the
    owner's later mail to its people in another conversation,
    ledger.elsewhere): when, and no subject (the other thread's words stay
    in that thread)."""
    rec = _ledger.elsewhere(row)
    return {"at": str(rec.get("at") or ""), "subject": "", "elsewhere": True} if rec else None


def _wrote_since_line(c: dict) -> str:
    w = c.get("wrote_since") or {}
    if not w:
        return ""
    when = str(w.get("at") or "")[:10]
    where = f"subject: {w['subject']}" if w.get("subject") else "in another thread"
    return f"he wrote to them{' on ' + when if when else ''} since, {where}".strip()


def in_motion(c: dict) -> str:
    """Why this item is not news: what the sent folder or the EA channel
    already shows. Empty when nothing does."""
    if c.get("wrote_since"):
        return _wrote_since_line(c)
    if c.get("in_chat"):
        return "already in the EA channel"
    return ""


def _due_in(due, today: date) -> str:
    """The due date against today, in words: 'today', 'tomorrow', 'in 3
    days', '2 days ago'. The model reads these and never works out the
    distance from two dates itself."""
    d = _date(due)
    if not d:
        return ""
    n = (d - today).days
    if n == 0:
        return "today"
    if n == 1:
        return "tomorrow"
    if n == -1:
        return "yesterday"
    return f"in {n} days" if n > 0 else f"{-n} days ago"


def _prompt_items(cands: dict[str, dict], today: date | None = None) -> list[dict]:
    keep = ("kind", "title", "who", "summary", "ask", "due", "cc_only", "in_chat",
            "replied_earlier", "last_action", "tags", "type")
    out = []
    for r, c in cands.items():
        d = {"ref": r, **{k: c[k] for k in keep if c.get(k)}}
        if c.get("owner_said"):
            # The plan runs on his own model: the assistant's note on a
            # decision it described goes too, as the assistant's.
            d["owner_said"] = item_context.word_line(c["owner_said"], notes=True)
        if today is not None and c.get("due"):
            d["due_in"] = _due_in(c["due"], today)
        if c.get("wrote_since"):
            d["wrote_since"] = _wrote_since_line(c)
        if not keep_gate.may_hand_off(c.get("keep_level")):
            d["kept"] = True
        out.append(d)
    return out


def ask_plan(agent: str, b: dict, cands: dict[str, dict], *, rules: str, now: datetime,
             chat=None) -> dict:
    """The remote model's picks, refs checked against the candidates.
    Raises remote_llm.RemoteLLMError when it cannot answer."""
    chat = chat or remote_llm.chat_json
    local = now.astimezone(_tz())
    morning = agent == "morning-briefing"
    system = (MORNING_PROMPT if morning else AFTERNOON_PROMPT).format(
        profile=_profile(), now=f"{local:%A %Y-%m-%d %H:%M}", rules=rules or "")
    user = {"today_top": top_refs(b, cands) if morning else [],
            "items": _prompt_items(cands, local.date()),
            "today_calendar": calendar_for_model(b, local.date()), "free_today": _free(b, local.date()),
            "recently_closed": [_clean(r.get("description"), 120)
                                for r in (b.get("recently_closed") or [])][:20]}
    # The work record (item_work.py): the call is about every candidate,
    # by ref; the local model reads each candidate's whole prompt entry.
    items = [item_work.item_of(c, ref=r, view="full", parts=_word_parts(c, "plan"))
             for r, c in cands.items()]
    with item_work.about(task="plan", items=items) as frame:
        obj, _meta = chat([{"role": "system", "content": system},
                           {"role": "user", "content": json.dumps(user, ensure_ascii=False)}],
                          purpose=f"briefing-{'morning' if morning else 'afternoon'}",
                          schema=MORNING_SCHEMA if morning else AFTERNOON_SCHEMA,
                          schema_name="briefing_plan", max_tokens=3000)
    plan = check_plan(obj, cands, morning=morning)
    plan_verdict(obj, plan, cands, calls=frame["calls"])
    return plan


def _word_parts(c: dict, purpose: str) -> list[dict]:
    """The work record's `parts` for a candidate a local call got: the
    owner's word, when it carries one (item_context.word_manifest)."""
    try:
        return item_context.word_manifest(c.get("owner_said"), c.get("keep_level") or "full",
                                          "local", purpose)
    except Exception:
        return []


def plan_verdict(obj: dict, plan: dict, cands: dict[str, dict], *, calls=()) -> None:
    """The work record's verdict on a plan: each ref the model picked, kept
    where it put it, moved by code (rewritten), or dropped (refused)."""
    try:
        if not item_work.enabled():
            return
        placed = {p["ref"]: k for k, v in plan.items() for p in v or [] if isinstance(p, dict) and p.get("ref")}
        results = []
        for key, picks in (obj or {}).items():
            for p in picks if isinstance(picks, list) else []:
                ref = p.get("ref") if isinstance(p, dict) else None
                if ref not in cands:
                    continue
                d = item_work.item_of(cands[ref], ref=ref)
                now = placed.get(ref)
                results.append({"key": d["key"], "ref": ref, "picked": key,
                                "verdict": "kept" if now == key else "rewritten" if now else "refused",
                                "why": "" if now == key else (f"code put it in {now}" if now else
                                                              "check_plan: a rule or a cap left it out")})
        item_work.verdict(results, calls=calls, task="plan", what="plan",
                          items=[item_work.item_of(cands[r["ref"]], ref=r["ref"]) for r in results])
    except Exception:
        pass


def check_plan(obj: dict, cands: dict[str, dict], *, morning: bool) -> dict:
    """Unknown refs dropped, caps applied, a ref used once among drafts,
    decisions and escalations."""
    def picks(key, cap):
        out, seen = [], set()
        for p in (obj or {}).get(key) or []:
            if isinstance(p, dict) and p.get("ref") in cands and p["ref"] not in seen:
                seen.add(p["ref"])
                out.append(p)
        return out[:cap]
    if not morning:
        # Code holds the sent-mail check, not the prompt: whatever the
        # model picked, an item he has written to since (or that is in
        # the EA channel) leaves "since this morning" for its own line.
        since, motion = [], []
        for p in picks("since_morning", 8):
            if case_surface.is_case(cands[p["ref"]]):
                continue  # a work case is no mail; the update lists it by date
            (motion if in_motion(cands[p["ref"]]) else since).append(p)
        return {"since_morning": since[:4], "pending": picks("pending", 4), "in_motion": motion[:4]}
    # No reply is drafted to an item he has already answered, in its thread
    # or by writing to the sender since, or that is in the EA channel: the
    # draft would answer a question that is settled.
    # An item that asks nothing of him (a vote, a talk, a call for
    # volunteers) is never on the do-list or a decision, whatever the model
    # picked: code holds this, not the prompt.
    # A thread the owner said gets no reply is no to-do either: code asks
    # him once whether that still holds (gate), whatever the model picked.
    def owed(items):
        return [p for p in items if not cands[p["ref"]].get("optional")
                and not draft_gate.no_reply_said(cands[p["ref"]].get("owner_said"))]

    # Work others owe is never his flex or a task handed to Claude; on the
    # do-list its line is code's own (_top_line), never an action made up.
    def his(items):
        return [p for p in items if not cands[p["ref"]].get("waiting")]
    # A work case is work with dates: on the do-list or the flexes, never
    # a draft, a decision or a hand-off (case_surface).
    def work(items):
        return [p for p in items if not case_surface.is_case(cands[p["ref"]])]
    plan = {"get_done_today": owed(picks("get_done_today", MAX_TOP + 3))[:MAX_TOP],
            "flexes": [p for p in his(picks("flexes", MAX_FLEX + 2))
                       if not draft_gate.no_reply_said(cands[p["ref"]].get("owner_said"))][:MAX_FLEX],
            "drafts": [p for p in picks("drafts", MAX_DRAFTS)
                       if cands[p["ref"]]["kind"] in ("reply", "dropped", "rsvp")
                       and not in_motion(cands[p["ref"]])]}
    used = {p["ref"] for p in plan["drafts"]}
    plan["needs_you"] = [p for p in work(owed(picks("needs_you", 8))) if p["ref"] not in used]
    used |= {p["ref"] for p in plan["needs_you"]}
    esc = [p for p in work(his(owed(picks("escalate", MAX_ESCALATE)))) if p["ref"] not in used]
    # A thread kept from hosted models below Summary is never handed to
    # one (keep_gate), whatever the model picked: it is the owner's, in
    # code's own words, and the plan's words about the mail stay out.
    plan["escalate"] = [p for p in esc if keep_gate.may_hand_off(cands[p["ref"]].get("keep_level"))]
    plan["needs_you"] += [{"ref": p["ref"], "decision": keep_gate.KEPT_DECISION, "kept": True}
                          for p in owed(esc) if p not in plan["escalate"]]
    return plan


def _profile() -> str:
    try:
        import mail_privacy
        return mail_privacy._profile_line()
    except Exception:
        return _packs.fragment("profile.none", who="The user")


def _rules() -> str:
    """The owner's rules for the planner: the briefing and mail-triage
    scopes as before, then the drafting rules those leave out (what a
    reply it plans must say and avoid), with no calibration notes, cut to
    DRAFTING_RULES_MAX."""
    try:
        import preferences
        data = preferences.load()
        base = preferences.render(["briefing", "mail-triage"], data)
        drafting = preferences.render_rules(["drafting"], data, max_chars=DRAFTING_RULES_MAX,
                                            skip_ids=preferences.rule_ids(["briefing", "mail-triage"], data))
        return base + (("\n" if base else "") + drafting if drafting else "")
    except Exception:
        return ""


# ── the rails ─────────────────────────────────────────────────────────

def _wrote_to_before(addr: str) -> bool:
    try:
        import draft_ab
        prof = json.loads(draft_ab._style_profile(addr) or "{}")
        return bool(prof.get("found"))
    except Exception:
        return False


# An ask for facts only the user has: what he plans, needs or prefers.
# A reply that "answers" it from the thread's own words repeats the
# sender's mail back to them (2026-10-13, a colleague's question about
# the use case for data she sent came back as her own summary).
_ASKS_FOR_FACTS = re.compile(
    r"\b(?:provide|share|send|give|clarify|describe|explain)\b[^.]{0,60}?\b(?:details?|specifics|use case|"
    r"what|how|which|why|your (?:plans?|thoughts|input|feedback|needs?|requirements?|priorities|goals?))\b|"
    r"\blet (?:me|us|her|him|them) know\s+(?:what|how|which|whether|if|why|your)\b|"
    r"\bwhat (?:do|will|would|are|is) (?:you|your)\b|\btell (?:me|us|her|him|them) (?:what|how|which|about)\b|"
    r"\b(?:your|the|his) (?:intended|specific|planned) use\b|\bwhat (?:he|you) (?:plans?|needs?|wants?|intends?)\b",
    re.I)
_ACK_ONLY = re.compile(r"^\s*(?:thanks|thank you|many thanks|great|got it|received|appreciate)[^.]*\.?\s*"
                       r"(?:(?:i|i'll|i will|we)[^.]*(?:follow up|get back|come back|keep|in touch|talk|discuss|meeting|invite)[^.]*\.?\s*)?$",
                       re.I)


def asks_for_facts(cand: dict) -> bool:
    """True when the sender asks the user for something only he knows,
    and the item is not a scheduling exchange (those have their own lane)."""
    if (cand.get("scheduling") or "none") not in ("", "none"):
        return False
    ask = cand.get("ask") or ""
    return bool(_ASKS_FOR_FACTS.search(ask))


def acknowledgement_brief(cand: dict, reply_must_say: str) -> str:
    """What the writer is told instead of the planner's answer: thanks
    for what they sent, and that the user will follow up on the
    question. The planner's own sentence stands only when it already
    says no more than that."""
    if _ACK_ONLY.match(reply_must_say or ""):
        return reply_must_say
    ask = _clean(cand.get("ask") or "", 160)
    return ("Thank them for what they sent and say the user will follow up on their question"
            + (f" ({ask})" if ask else "")
            + ". Do not answer the question, do not guess the user's plans, and do not restate their "
              "message back to them. Two short sentences at most.")


# The rails' words, by their typed name (ledger.REPLY_RAILS); `outside`
# says the institution's own phrase.
RAIL_WORDS = {"dean": _packs.fragment("rail.senior"), "money": "money, a contract or a legal matter",
              "decline": "a decline", "copied": "you are only copied"}


def rail_kind(cand: dict, reply_must_say: str, *, wrote_before=_wrote_to_before) -> str:
    """'' or which rail makes this reply a decision for the user, not a
    draft (ledger.REPLY_RAILS)."""
    text = " ".join([cand.get("title") or "", cand.get("summary") or "", cand.get("ask") or ""])
    roles = " ".join(f"{p.get('role', '')} {p.get('name', '')}" for p in cand.get("people") or []
                     if isinstance(p, dict))
    if _ROLES.search(roles) or _ROLES.search(cand.get("who") or ""):
        return "dean"
    if _MONEY.search(text) or _MONEY.search(reply_must_say):
        return "money"
    if _DECLINE.search(reply_must_say):
        return "decline"
    if cand.get("cc_only"):
        return "copied"
    addr = (cand.get("from") or "").lower()
    rail = _institution.safety_rail_domain()
    inside = bool(rail) and (addr.endswith("@" + rail) or addr.endswith("." + rail))
    if addr and not inside and not wrote_before(addr):
        return "outside"
    return ""


def rail(cand: dict, reply_must_say: str, *, wrote_before=_wrote_to_before) -> str:
    """'' or why this reply is a decision for the user, not a draft."""
    kind = rail_kind(cand, reply_must_say, wrote_before=wrote_before)
    return (_institution.safety_rail_phrase() if kind == "outside" else RAIL_WORDS.get(kind, "")) if kind else ""


def _own_addresses() -> set[str]:
    """The owner's own address, which a reply-all does not count."""
    try:
        prof = json.loads((EA_DIR / "config" / "user-profile.json").read_text())
        return {_institution.own_address(prof)} - {""}
    except Exception:
        return set()


def gate(cand: dict, reply_must_say: str, *, wrote_before=_wrote_to_before) -> dict | None:
    """None when this run may draft `reply_must_say` for `cand`; else the
    decision it becomes, {"rule", "why", "line", "choices"} (and a rail's
    typed `rail`, kept on the row's reply_queue record). The owner's
    own word on the thread comes first (a follow-up on a thread he said
    gets no reply is one quiet question), and a thread kept below Summary
    (keep_gate) is his with no draft written, then the rails, then
    draft_gate's rules: a choice only he makes, a yes or no to taking
    part in a program or committee, a reply-all to many, and last a
    category whose unasked drafts he drops more than he sends (rule 7: its
    result carries `offer`, a thread that waits for his Draft it with no
    question). A line never carries an answer the model wrote for him, but
    for the rails' own lines."""
    found = draft_gate.check(cand, reply_must_say, own=_own_addresses(), unasked=True)
    if found and found["rule"] in ("no_reply", "kept", "non_email", "letter"):
        return found
    kind = rail_kind(cand, reply_must_say, wrote_before=wrote_before)
    if kind:
        why = _institution.safety_rail_phrase() if kind == "outside" else RAIL_WORDS[kind]
        return {"rule": "rail", "rail": kind, "why": why, "choices": [],
                "line": f"Reply needs you ({why}): {_clean(reply_must_say, 120)}"}
    if found and found.get("offer"):
        return found
    if found:
        return dict(found, line=f"Reply needs you ({found['why']}): {found['line']}")
    return None


def _refused(cand: dict, why: str) -> dict:
    """The decision for a reply create-reply refused for a scheduled lane
    (draft_gate.cron_refusal), in the shape gate() gives. Rule 7's refusal
    is no question: the thread waits for the owner's Draft it (`offer`)."""
    if why == draft_gate.UNASKED_REFUSAL:
        return {"rule": "unasked", "why": draft_gate.UNASKED_WHY, "line": draft_gate.UNASKED_LINE,
                "choices": [], "offer": True}
    if why == draft_gate.ELSEWHERE_REFUSAL:
        return {"rule": "elsewhere", "why": draft_gate.ELSEWHERE_WHY,
                "line": draft_gate.ELSEWHERE_LINE, "choices": [], "offer": True}
    found = draft_gate.check(dict(cand, kind=""), "", own=_own_addresses()) or {}
    question = found.get("line") or (f"They ask: {_clean(cand.get('ask'), 140)}" if cand.get("ask")
                                     else f"Your answer on {_clean(cand.get('title'), 90)}")
    return {"rule": "refused", "why": why, "choices": found.get("choices") or [],
            "line": question if found.get("rule") in ("no_reply", "kept", "letter")
            else f"Reply needs you ({_clean(why, 80)}): {question}"}


# ── the actions ───────────────────────────────────────────────────────

def _run_json(argv: list[str], *, env: dict, timeout: int = 180) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, *argv], capture_output=True, text=True, timeout=timeout,
                       env=env, stdin=subprocess.DEVNULL)
    out: dict = {}
    for line in reversed((p.stdout or "").strip().splitlines()):
        try:
            out = json.loads(line)
            break
        except ValueError:
            continue
    if not out:
        try:
            out = json.loads(p.stdout or "{}")
        except ValueError:
            out = {"error": (p.stderr or p.stdout or "")[-300:]}
    return p.returncode, out if isinstance(out, dict) else {}


def write_reply(cand: dict, reply_must_say: str, *, write=None) -> dict:
    """The writer's body for one reply, nothing staged: {"ok", "body"},
    or {"ok": False, "why", "need"}."""
    import email_writer
    write = write or email_writer.write
    to = (cand.get("from") or "").lower()
    ask = cand.get("ask") or ""
    ask_line = f"Their ask: {ask}\n" if ask and ask not in (cand.get("summary") or "") else ""
    brief = (f"Recipient: {to} ({cand.get('who') or to}).\n"
             f"Thread: {cand.get('title')}. {cand.get('summary')}\n"
             f"{ask_line}The reply must say: {reply_must_say}")
    with tempfile.TemporaryDirectory(prefix="remote-briefing-") as td:
        body_path = Path(td) / "body.txt"
        answer, code = write(to, brief, str(body_path), conversation_id=cand.get("conversation_id") or "")
        if code != 0:
            return {"ok": False, "why": "the writer " + str(answer.get("reason") or "failed")[:120],
                    "need": answer.get("need", "")}
        return {"ok": True, "body": body_path.read_text() if body_path.exists() else ""}


def make_draft(cand: dict, reply_must_say: str, *, run_id: str, write=None, runner=None,
               note=None) -> dict:
    """One reply draft: the writer's body, the draft under this run's id,
    the ledger note, the send-measure record. Returns what happened."""
    w = write_reply(cand, reply_must_say, write=write)
    if not w["ok"]:
        return w
    return stage_reply(cand, w["body"], run_id=run_id, runner=runner, note=note)


def stage_reply(cand: dict, body: str, *, run_id: str, runner=None, note=None) -> dict:
    """The draft for a written body, under this run's id (the bot posts its
    Send card), the ledger note and the send-measure record."""
    runner = runner or _run_json
    with tempfile.TemporaryDirectory(prefix="remote-briefing-") as td:
        body_path = str(Path(td) / "body.txt")
        Path(body_path).write_text(body)
        # The body is the local writer's: a `facts` thread may take it
        # (draft_gate rule 5); a hosted lane's create-reply never says so.
        env = dict(os.environ, EA_RUN_ID=run_id, **{keep_gate.LOCAL_WRITER_ENV: "local"})
        # The row this reply answers: its Send closes exactly that row.
        link = ["--ledger-id", cand["ledger_id"]] if cand.get("ledger_id") else []
        rc, out = runner([str(HERE / "graph_actions.py"), "create-reply",
                          "--message-id", cand["message_id"],
                          "--conversation-id", cand.get("conversation_id") or "",
                          "--body", "x", "--body-file", body_path, *link], env=env)
    draft_id = out.get("id") or ""
    if out.get("status") == "owner_edited":
        # The owner edited the thread's draft in its Send card: it keeps his
        # text (draft_owner), and the decision is his.
        return {"ok": False, "why": "the owner edited the draft",
                "owner": ("you edited the reply, and a newer message came in since"
                          if out.get("news") else "you edited the reply on this thread")}
    if out.get("status") == "needs_owner":
        # create-reply holds the same rule for a scheduled lane
        # (draft_gate.cron_refusal): the reply is the owner's to decide.
        return {"ok": False, "why": "the reply needs the owner", "owner": str(out.get("reason") or "")}
    if rc != 0 or not draft_id:
        return {"ok": False, "why": "create-reply: " + str(out.get("error") or out.get("status")
                                                         or "failed")[:160]}
    if cand.get("ledger_id"):
        runner([str(HERE / "ledger.py"), "update", "--id", cand["ledger_id"], "--last-action",
                f"{datetime.now(_tz()).date().isoformat()}: reply drafted by the remote briefing, awaiting Send"],
               env=env)
    try:
        import draft_ab
        (note or draft_ab.note_writer_draft)(draft_id, run_id)
    except Exception:
        pass
    return {"ok": True, "draft_id": draft_id, "status": out.get("status", "")}


def _escalated_recently(conv: str, now: datetime) -> bool:
    for r in remote_llm.read(ESCALATED):
        if r.get("conversation_id") == conv:
            try:
                if now - datetime.fromisoformat(r["ts"]) < ESCALATE_AGAIN:
                    return True
            except (KeyError, ValueError):
                continue
    return False


def queue_escalations(items: list[dict], *, agent: str, now: datetime) -> int:
    """Merge the hand-offs into the bot's queue, one per thread, and record
    them. Returns how many were queued. Each is checked again against the
    mail's records (keep_gate): a thread kept below Summary never reaches
    the queue, whoever picked it."""
    import atomic_io
    import resident_io
    items, kept = keep_gate.split_handoffs(items)
    for i in kept:
        print(f"remote_briefing: a hand-off stays on the owner's model "
              f"(kept: {i.get('keep_level')}); not queued", file=sys.stderr)
    fresh = [i for i in items if i.get("conversation_id")
             and not _escalated_recently(i["conversation_id"], now)]
    if not fresh:
        return 0
    try:
        existing = json.loads(resident_io.read_text(ESCALATIONS) or "[]")
        existing = existing if isinstance(existing, list) else []
    except Exception:
        existing = []
    merged: dict[str, dict] = {}
    for e in existing + fresh:
        try:
            if now - datetime.fromisoformat(e.get("queued_at", "")) > QUEUE_MAX_AGE:
                continue
        except ValueError:
            continue
        merged[e["conversation_id"]] = e
    atomic_io.write_json(ESCALATIONS, list(merged.values()), indent=None)
    for i in fresh:
        remote_llm.append(ESCALATED, {"ts": now.isoformat(timespec="seconds"),
                                      "conversation_id": i["conversation_id"], "agent": agent})
    return len(fresh)


def _escalation(cand: dict, pick: dict, now: datetime) -> dict:
    return {"conversation_id": cand.get("conversation_id") or "",
            "message_id": cand.get("message_id") or "", "ledger_id": cand.get("ledger_id") or "",
            "subject": _clean(cand.get("title"), 160), "from_name": _clean(cand.get("who"), 80),
            "why": _clean(pick.get("why"), 300), "task": _clean(pick.get("task"), 400),
            "brief": cand.get("brief") if isinstance(cand.get("brief"), dict) else None,
            # The queue's check and the bot's ask the privacy rules again.
            "keep_level": cand.get("keep_level") or "", **keep_gate.people(cand),
            # The owner's word on the thread as the hosted turn may have it
            # (item_context.word_line): his words, or what he did; the
            # assistant's note only where the item's level lets it go.
            "owner_said": item_context.word_line(
                cand.get("owner_said"),
                notes=item_context.word_notes(cand.get("owner_said"), cand.get("keep_level") or "full",
                                              "hosted", "handoff")),
            "queued_at": now.isoformat(timespec="seconds")}


# ── the reply queue ───────────────────────────────────────────────────

# The replies the user owes, worked on every run (ledger.reply_backlog
# picks them and sets the ladder: a draft at one day, a name on the queue
# line at three, a place in today's ranking at five). A reply that sits
# is most often one nobody wrote down, so the run writes it and the user
# only presses Send.

BACKLOG_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {
    "replies": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "properties": {"ref": {"type": "string"},
                       "action": {"type": "string", "enum": ["draft", "decide", "leave"]},
                       "text": {"type": "string"},
                       "choices": {"type": "array", "items": {"type": "string"}}},
        "required": ["ref", "action", "text", "choices"]}}},
    "required": ["replies"]}

BACKLOG_PROMPT = _packs.fill("""<<briefing.backlog>> Answer with JSON only, in the schema.

{profile}
It is {now}.

Each item is a mail thread where the other side wrote last and he has not answered; `waiting_days` says for how long. `thread` is its last messages, oldest first, and `own` marks his. Give every ref exactly one answer.

- draft: a reply he would send that the thread already answers: a yes, a thanks, an answer he gave before, a link or a form, an intro, a meeting he already agreed. `text` is what the reply must say, in one or two sentences. Never answer a question only he can answer, and never repeat their own message back to them.
- decide: he must choose first: money, a contract or a legal matter; <<rail.senior>>; a decline; a question only he can answer; work that must be done before the reply. `text` is the question for him in one line, with the choices when the thread gives them. `choices` is the two or three answers he could give when the question has that few, each one whole in a few words ("Yes, I will review it", "No, not this term"); his pick becomes the reply.
- leave: the thread needs no reply from him: the notes or the last action show it is settled, or the last message only informs. `text` says why in a few words.
`owner_said` is what he already decided on the thread (his words in quotes, else what he did): never draft against it.
`choices` is an empty list for a draft, for a leave and for an open question.
Write short plain sentences. Never write an em-dash. Use only the items given.

{rules}""")


def _thread_keys(c: dict) -> set[str]:
    """The row and the conversation an item is about: two refs that share
    one are one item to the reader."""
    return {f"{k}:{c[k]}" for k in ("ledger_id", "conversation_id") if c.get(k)}


def backlog_candidates(b: dict) -> dict[str, dict]:
    """{ref: item} for the briefing's `reply_backlog`, refs Q1.., oldest
    first. An item has a candidate's keys, so the rails, the writer and
    the post take it as they take any other."""
    out: dict[str, dict] = {}
    for e in b.get("reply_backlog") or []:
        if not isinstance(e, dict) or not e.get("id"):
            continue
        thread = [m for m in e.get("thread") or [] if isinstance(m, dict)]
        latest = next((m.get("gist") for m in reversed(thread)
                       if not m.get("own") and m.get("gist")), "")
        out[f"Q{len(out) + 1}"] = {
            "kind": "backlog", "title": e.get("description") or e.get("subject") or "(no subject)",
            "who": e.get("from_name") or e.get("from") or "", **keep_gate.people(e),
            "from": e.get("from") or "",
            "message_id": e.get("message_id") or "", "conversation_id": e.get("conversation_id") or "",
            "ledger_id": e["id"], "summary": latest or e.get("notes") or "",
            "ask": e.get("ask") or "", "people": e.get("people") or [],
            "state": e.get("state") or "", "scheduling": e.get("scheduling") or "none",
            "thread": thread, "notes": e.get("notes") or "", "last_action": e.get("last_action") or "",
            "age_days": int(e.get("age_days") or 0), "since": e.get("since") or "",
            "has_draft": e.get("has_draft"), "queued": e.get("queued") or {},
            "kept": bool(e.get("kept")), "keep_level": keep_gate.label_level(e),
            "received": e.get("since") or "", "subject": e.get("subject") or "",
            "total": int(e.get("total") or 0),
            "type": e.get("type") or "", "due": "", "tags": [], "brief": None,
            "owner_said": [d for d in e.get("owner_said") or [] if isinstance(d, dict)],
            # He wrote to them since in another thread (ledger.elsewhere):
            # draft_gate's rule 8 offers it rather than drafting it.
            **({"elsewhere": e["elsewhere"],
                "wrote_since": {"at": str(e["elsewhere"].get("at") or ""), "subject": "",
                                "elsewhere": True}}
               if isinstance(e.get("elsewhere"), dict) else {})}
    # Read live, as the plan's are (item_context.attach_words).
    item_context.attach_words(list(out.values()), lane="reply_queue")
    return out


def _meeting(c: dict) -> bool:
    return (c.get("scheduling") or "none") not in ("", "none") or c.get("state") == "scheduling"


def backlog_refs(cands: dict[str, dict], taken: set[str]) -> list[str]:
    """The queue refs this run works, oldest first, MAX_BACKLOG at most. Out:
    a thread with a draft in the folder (or a folder that could not be
    read), one an earlier run recorded, kept mail, a meeting to place (the
    scheduling lane has the solver), and a thread in `taken`, which this
    run's plan already drafted, raised or handed off."""
    out = []
    for r, c in cands.items():
        if c.get("kind") != "backlog" or c.get("kept") or c.get("queued") \
                or c.get("has_draft") is not False or _meeting(c):
            continue
        if not c.get("message_id") or not c.get("from") or _thread_keys(c) & taken:
            continue
        out.append(r)
    return out[:MAX_BACKLOG]


def ask_backlog(cands: dict[str, dict], refs: list[str], *, rules: str, now: datetime,
                chat=None) -> dict[str, dict]:
    """{ref: {"action", "text", "choices"}} from one remote call; a ref it
    invents or repeats is dropped. Raises remote_llm.RemoteLLMError when
    it cannot answer."""
    chat = chat or remote_llm.chat_json
    local = now.astimezone(_tz())
    system = BACKLOG_PROMPT.format(profile=_profile(), now=f"{local:%A %Y-%m-%d %H:%M}",
                                   rules=rules or "")
    keep = ("who", "ask", "thread", "notes", "last_action")
    items = [{"ref": r, "title": _title(cands[r]), "waiting_days": cands[r]["age_days"],
              **{k: cands[r][k] for k in keep if cands[r].get(k)},
              **({"owner_said": item_context.word_line(cands[r]["owner_said"], notes=True)}
                 if cands[r].get("owner_said") else {})} for r in refs]
    with item_work.about(task="reply_queue",
                         items=[item_work.item_of(cands[r], ref=r, view="full",
                                                  parts=_word_parts(cands[r], "reply_queue"))
                                for r in refs]):
        obj, _meta = chat([{"role": "system", "content": system},
                           {"role": "user", "content": json.dumps({"items": items}, ensure_ascii=False)}],
                          purpose="briefing-backlog", schema=BACKLOG_SCHEMA,
                          schema_name="reply_backlog", max_tokens=2000)
    out: dict[str, dict] = {}
    for p in (obj or {}).get("replies") or []:
        if isinstance(p, dict) and p.get("ref") in refs and p["ref"] not in out \
                and p.get("action") in ("draft", "decide", "leave"):
            out[p["ref"]] = p
    return out


def backlog_choices(choices) -> list[str]:
    """The answers the model offers for its question, as the row keeps
    them (ledger.reply_choices): post-clean text, two or three, each short
    enough for a button. [] for anything else."""
    if not isinstance(choices, list):
        return []
    return _ledger.reply_choices(_clean(c, 200) for c in choices if isinstance(c, str))


def mark_queued(ledger_id: str, inbound: str, outcome: str, *, now: datetime,
                draft_id: str = "", note: str = "", choices=(), rail: str = "") -> bool:
    """Record on the row what a run did about the reply it owes:
    `reply_queue` = the message it was about (`inbound`, when that message
    came), the outcome (drafted, decision, left, escalated), the text and
    a decision's `choices` and the `rail` its gate held it for.
    ledger.reply_backlog hands it back as `queued`
    until a newer message comes, and no run works the row again while it
    stands."""
    if not ledger_id or not inbound:
        return False
    try:
        return bool(_ledger.note_reply(ledger_id, outcome, draft_id=draft_id, note=_clean(note, 300),
                                       choices=choices, inbound=inbound, rail=rail,
                                       at=now.isoformat(timespec="seconds")))
    except Exception as e:
        print(f"remote_briefing: reply_queue not recorded on {ledger_id}: {str(e)[:160]}",
              file=sys.stderr)
        return False


def clear_backlog(cands: dict[str, dict], refs: list[str], *, rules: str, now: datetime,
                  run_id: str, dry_run: bool = False, chat=None, drafter=None,
                  mark=None) -> tuple[list[dict], dict]:
    """Work the queue refs: (entries in the shape of the plan's drafts,
    counts). A draft that passes the rails is made and recorded. A
    decision is recorded and shown, MAX_BACKLOG_DECISIONS a run; the rest
    wait for the next run, unrecorded. The answers the model offers for
    its own question are recorded with it (the Replies card shows them as
    buttons); a decision that code makes (a rail, the writer's question)
    carries none. A draft the gate's rule 7 holds is recorded `offered`
    and not shown in the post: the Replies card and Home carry it with
    Draft it. A writer failure is not recorded
    either, so the next run tries again. A dry run makes and records
    nothing. When the remote model cannot answer, nothing is worked."""
    stats = {"asked": len(refs), "drafted": 0, "decisions": 0, "left": 0, "failed": 0,
             "deferred": 0, "offered": 0}
    if not refs:
        return [], stats
    # A thread the owner said gets no reply is not the model's to sort: it
    # is the one quiet question (gate), whatever the model would answer.
    quiet = [r for r in refs if draft_gate.no_reply_said(cands[r].get("owner_said"))]
    asked = [r for r in refs if r not in quiet]
    try:
        picks = ask_backlog(cands, asked, rules=rules, now=now, chat=chat) if asked else {}
    except remote_llm.RemoteLLMError as e:
        stats["error"] = str(e)[:200]
        return [], stats
    picks.update({r: {"ref": r, "action": "draft", "text": "", "choices": []} for r in quiet})
    mark = mark or mark_queued
    out: list[dict] = []

    def record(c: dict, outcome: str, **kw) -> None:
        if not dry_run:
            mark(c["ledger_id"], c["since"], outcome, now=now, **kw)

    def decide(ref: str, text: str, choices=(), line: bool = False, rail: str = "") -> None:
        """A question for the owner. `line`: code wrote it (gate), whole;
        `rail`: the gate's typed rail, kept on the row."""
        c = cands[ref]
        if stats["decisions"] >= MAX_BACKLOG_DECISIONS:
            stats["deferred"] += 1
            return
        stats["decisions"] += 1
        out.append({"ref": ref, "ok": False, "backlog": True,
                    "decision": f"{_clean(text, 240 if line else 170)} ({c['age_days']}d)"})
        picks = backlog_choices(choices)
        record(c, "decision", note=text, **({"choices": picks} if picks else {}), **({"rail": rail} if rail else {}))

    def offer(c: dict, held: dict) -> None:
        """No draft until the owner asks (draft_gate rule 7)."""
        stats["offered"] += 1
        record(c, "offered", note=held.get("why") or "")

    for ref in refs:
        p, c = picks.get(ref), cands[ref]
        if not p:
            continue
        text = p.get("text") or ""
        if p["action"] == "leave":
            stats["left"] += 1
            record(c, "left", note=text)
            continue
        if p["action"] == "decide":
            decide(ref, text, p.get("choices"))
            continue
        held = gate(c, text)
        if held and held.get("offer"):
            offer(c, held)
            continue
        if held:
            decide(ref, held["line"], held["choices"], line=True, rail=held.get("rail") or "")
            continue
        says, ack = text, False
        if asks_for_facts(c):
            if c["age_days"] >= _ledger.reply_ladder()["name"]:
                # "I will follow up", days late, answers nothing: the
                # question itself goes to him.
                decide(ref, f"They ask: {_clean(c.get('ask'), 140)}")
                continue
            says, ack = acknowledgement_brief(c, says), True
        if dry_run:
            stats["drafted"] += 1
            out.append({"ref": ref, "ok": True, "backlog": True, "says": says, "ack": ack,
                        "dry_run": True})
            continue
        res = (drafter or make_draft)(c, says, run_id=run_id)
        if res.get("ok"):
            stats["drafted"] += 1
            out.append({"ref": ref, "ok": True, "backlog": True, "says": says, "ack": ack,
                        "draft_id": res.get("draft_id")})
            record(c, "drafted", draft_id=res.get("draft_id") or "", note=says)
        elif res.get("owner"):
            held = _refused(c, res["owner"])
            if held.get("offer"):
                offer(c, held)
            else:
                decide(ref, held["line"], held["choices"], line=True)
        elif res.get("need"):
            decide(ref, f"The writer asks: {_clean(res['need'], 140)}")
        else:
            stats["failed"] += 1
    return out, stats


def note_plan(cands: dict[str, dict], plan: dict, drafts: list[dict], escalated: list[dict],
              *, now: datetime, mark=None) -> set[str]:
    """Record the plan's own work on the rows it touched (a draft, a
    decision, a hand-off), so the queue does not work the same message
    again on a later run, and return those threads' keys. A draft the
    user cancels is then not made a second time. A draft that failed is
    not recorded: the queue's next run tries it."""
    mark = mark or mark_queued
    queue = [c for c in cands.values() if c.get("kind") == "backlog"]
    done = [(d["ref"], "" if d.get("failed") else "drafted" if d.get("ok")
             else "offered" if d.get("offer") else "decision",
             d.get("says") or d.get("why") or d.get("decision") or "", d.get("draft_id") or "",
             d.get("choices") or (), d.get("rail") or "") for d in drafts]
    done += [(p["ref"], "decision", p.get("decision") or "", "", (), "") for p in plan.get("needs_you") or []]
    done += [(e["ref"], "escalated", e.get("why") or "", "", (), "") for e in escalated]
    taken: set[str] = set()
    for ref, outcome, note, draft_id, choices, rail_ in done:
        c = cands[ref]
        keys = _thread_keys(c)
        taken |= keys
        row = next((q for q in queue if _thread_keys(q) & keys), None)
        if not outcome or (row and row.get("queued")):
            continue
        since = (row or {}).get("since") or (c.get("brief") or {}).get("last_inbound") or ""
        mark((row or c).get("ledger_id") or "", since, outcome, now=now, draft_id=draft_id, note=note,
             **({"choices": list(choices)} if choices else {}), **({"rail": rail_} if rail_ else {}))
    return taken


def queue_view(cands: dict[str, dict], drafts: list[dict], lists: dict, gone=()) -> dict:
    """The reply queue in numbers, {} when it is empty: `total` replies
    owed, the `oldest` in days, how many have a draft `ready` (staged by
    this run: its Send card posts with the post), how many have one in
    the mail's Drafts folder only (`outlook`: no Send card may wait), and
    `named`, the refs the queue line names: owed for the ladder's naming
    rung or more, with no draft, in no section of this post; oldest first. `more`
    counts the rest that the post does not show."""
    gone = set(gone)
    every = [c for c in cands.values() if c.get("kind") == "backlog"]
    queue = {r: c for r, c in cands.items()
             if c.get("kind") == "backlog" and c.get("ledger_id") not in gone}
    if not queue:
        return {}
    staged: set[str] = set()
    for d in drafts:
        if d.get("ok"):
            staged |= _thread_keys(cands[d["ref"]])
    shown: set[str] = set()
    for sec, items in lists.items():
        for ref, _line in items if sec != "draft" else []:
            shown |= _thread_keys(cands[ref])
    # ready for Send: a draft this run staged, whose Send card posts with the
    # post; a draft already in the Drafts folder may have no card (its
    # card retired, or the owner's own draft): it is in Drafts, not "ready"
    ready = [r for r, c in queue.items() if _thread_keys(c) & staged]
    outlook = [r for r, c in queue.items() if c.get("has_draft") and r not in ready]
    name_at = _ledger.reply_ladder()["name"]
    named = [r for r, c in queue.items() if r not in ready and r not in outlook and not _thread_keys(c) & shown
             and c["age_days"] >= name_at]
    named = sorted(named, key=lambda r: -queue[r]["age_days"])[:MAX_QUEUE_NAMES]
    total = max([len(every)] + [c.get("total") or 0 for c in every]) - (len(every) - len(queue))
    rest = [r for r, c in queue.items()
            if r not in ready and r not in outlook and r not in named and not _thread_keys(c) & shown]
    return {"total": total, "oldest": max(c["age_days"] for c in queue.values()),
            "ready": len(ready), "outlook": len(outlook), "named": named, "more": len(rest) + total - len(queue)}


def _queue_line(cands: dict[str, dict], drafts: list[dict], lists: dict, gone=()) -> list[str]:
    """The post's one line for the reply queue. Silent while it has
    neither a draft to send nor a reply to name."""
    v = queue_view(cands, drafts, lists, gone)
    if not v or not (v["ready"] or v["outlook"] or v["named"]):
        return []
    days = f"{v['oldest']} day{'' if v['oldest'] == 1 else 's'}"
    line = (f":inbox_tray: *Reply owed*: 1, for {days}." if v["total"] == 1
            else f":inbox_tray: *Replies owed*: {v['total']}, the oldest for {days}.")
    if v["ready"]:
        line += f" {v['ready']} {'has' if v['ready'] == 1 else 'have'} a draft ready for Send."
    if v["outlook"]:
        line += f" {v['outlook']} {'has' if v['outlook'] == 1 else 'have'} a draft in your Drafts folder."
    if v["named"]:
        names = []
        for r in v["named"]:
            c = cands[r]
            if _kept(c) or c.get("kept"):
                # Code's words alone; the subject only where Facts allow it.
                name = (_words(c.get("subject"), 60) if c.get("keep_level") == "facts"
                        and c.get("subject") else "a kept message")
                names.append(f"{name} ({c['age_days']}d, kept mail)")
                continue
            tag = ", a meeting to place" if _meeting(c) else ""
            if c.get("elsewhere"):
                # Not plainly owed: he wrote to them since, elsewhere.
                tag += f", {_ledger.elsewhere_note(c['elsewhere'], _tz())}"
            names.append(f"{_words(_title(c), 60)} ({c['age_days']}d{tag})")
        line += " No draft yet: " + "; ".join(names) \
            + (f"; and {v['more']} more." if v["more"] > 0 else ".")
    return ["", line]


# ── the post ──────────────────────────────────────────────────────────

# The ledger's own labels on a row's description ("Due 2026-11-04: ",
# "Task: "): bookkeeping, not words for the user. The post says the date
# in its own words.
_LABEL = re.compile(r"^\s*(?:Due \d{4}-\d{2}-\d{2}:|Task:|Needs response:|Scheduling request:)\s*", re.I)


def _title(c: dict) -> str:
    raw = str(c.get("title") or "")
    return _LABEL.sub("", raw, count=1).strip() or raw


def _line_of(c: dict) -> str:
    who = f" ({_clean(c.get('who'), 60)})" if c.get("who") else ""
    return f"*{_clean(_title(c), 120)}*{who}"


# ── items kept from hosted models in the post ─────────────────────────
# The post, its room slices and the weekly audit land in channels that
# hosted turns read. An item kept below Summary (keep_gate) is named
# there in code's fixed words alone (keep_gate.kept_line): never the
# plan's, the reviewer's or the local model's words, and no more of its
# headers than its level lets a hosted reader see.

def _day(ts) -> str:
    """'Oct 5' on the user's clock for a mail time; '' when none parses."""
    try:
        at = datetime.fromisoformat(str(ts or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    at = at.astimezone(_tz())
    return f"{at:%b} {at.day}"


def _kept(c: dict) -> bool:
    return keep_gate.kept(c.get("keep_level"))


def _kept_text(c: dict, *, draft: bool = False) -> str:
    """A kept item's whole line (keep_gate.kept_line)."""
    return keep_gate.kept_line(c.get("keep_level") or "local", day=_day(c.get("received")),
                               who=_clean(c.get("who"), 60), subject=_clean(c.get("subject"), 100),
                               link=c.get("outlook_link") or "", draft=draft)


def _hide_kept(cands: dict[str, dict], lists: dict) -> dict:
    """`lists` with each kept item's line in code's fixed words, whatever
    the plan or the review wrote for it."""
    return {sec: [(r, _kept_text(cands[r], draft=sec == "draft")
                   if _kept(cands[r]) and not case_surface.is_case(cands[r]) else line)
                  for r, line in items]
            for sec, items in lists.items()}


def _cased(cands: dict[str, dict], lists: dict, when=None) -> dict:
    """`lists` with each work case's line in code's words
    (case_surface.post_line), whatever section it is in; on the do-list
    with its window (`when`, {ref: window})."""
    when = when or {}
    return {sec: [(r, case_surface.post_line(cands[r], when.get(r, "") if sec == "top" else "")
                   if case_surface.is_case(cands[r]) else line) for r, line in items]
            for sec, items in lists.items()}


def _with_letters(cands: dict[str, dict], lists: dict) -> dict:
    """`lists` and the list of work cases (key `letters`): each case no
    section names, nearest due date first."""
    shown = {r for items in lists.values() for r, _l in items}
    return dict(lists, letters=case_surface.cases_section(cands, shown))


def _row_kept(o: dict) -> bool:
    """A briefing row kept below Summary, from what it says (the
    preprocessor stamps the shared check's level on it)."""
    return keep_gate.kept(keep_gate.label_level(o))


def _tail_words(e) -> str:
    """What the tail calls a row or a message that came back: its
    description, or code's fixed name for a kept one."""
    if isinstance(e, dict):
        e = keep_gate.KEPT_NAME if _row_kept(e) else e.get("description")
    return _clean(e, 120)


def outlook_links(convs: list[str], *, runner=None) -> dict[str, str]:
    """{conversation id: the Outlook link of its newest message}, looked up
    now (graph_actions web-links, as the close card does); {} on any
    failure, and the line then says "Open it in Outlook" with no link."""
    if not convs:
        return {}
    try:
        _rc, out = (runner or _run_json)([str(HERE / "graph_actions.py"), "web-links",
                                          *[f"--conversation-id={c}" for c in convs]],
                                         env=dict(os.environ), timeout=60)
    except Exception as e:
        print(f"remote_briefing: Outlook links skipped: {str(e)[:160]}", file=sys.stderr)
        return {}
    links = out.get("links") if isinstance(out, dict) else None
    good = re.compile(r"^https://[^\s<>|]+$")
    return {c: str(v.get("web_link")) for c, v in (links or {}).items()
            if isinstance(v, dict) and good.match(str(v.get("web_link") or ""))}


def add_links(cands: dict[str, dict], links=None) -> None:
    """Put the Outlook link on each kept candidate with a thread."""
    want = [c for c in cands.values()
            if _kept(c) and c.get("conversation_id") and "outlook_link" not in c]
    if not want:
        return
    found = (links or outlook_links)(list(dict.fromkeys(c["conversation_id"] for c in want)))
    for c in want:
        c["outlook_link"] = (found or {}).get(c["conversation_id"], "")


# A `why` that only restates the due date: code says the date itself.
_DATE_ONLY = re.compile(
    r"^\s*(?:it\s+(?:is|was)\s+)?(?:was\s+)?(?:over)?due\s+(?:today|tomorrow|yesterday|"
    r"(?:on\s+)?(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*(?:\s+[a-z]{3}\s+\d{1,2})?|"
    r"\d{4}-\d{2}-\d{2}|in\s+\d+\s+days?)\s*\.?\s*$", re.I)


def _due_phrase(due, today: date) -> str:
    """When the item is due, from its date: 'Due today', 'Due tomorrow',
    'Due Thu Nov 5', 'Was due Mon Nov 2'; '' with no date."""
    d = _date(due)
    if not d:
        return ""
    if d == today:
        return "Due today"
    if d == today + timedelta(days=1):
        return "Due tomorrow"
    return f"{'Was due' if d < today else 'Due'} {d:%a %b} {d.day}"


def _top_line(c: dict, p: dict, today: date) -> str:
    """A do-list line: the item, the window, the model's few words on
    what is left, and the due date in code's words."""
    why = _clean(p.get("why"), 140)
    if _DATE_ONLY.match(why or "") or c.get("waiting"):
        why = "Others owe this" if c.get("waiting") else ""
    # He wrote to them since in another thread (ledger.elsewhere): the line
    # says so in code's words, whatever the model wrote.
    there = _ledger.elsewhere_note(c["elsewhere"], _tz()) if isinstance(c.get("elsewhere"), dict) else ""
    there = there[:1].upper() + there[1:]
    parts = [x.rstrip(". ") for x in (why, there, _due_phrase(c.get("due"), today)) if x]
    tail = ". ".join(parts)
    return (_line_of(c) + (f": {_clean(p.get('when'), 60)}" if p.get("when") else "")
            + (f". {tail}" if tail else ""))


def _soon_refs(cands: dict[str, dict], today: date, skip: set[str]) -> list[str]:
    out = []
    for r, c in cands.items():
        d = _date(c.get("due"))
        if d and r not in skip and not c.get("waiting") \
                and _u.level(d, today, "briefing") != "calm":
            out.append(r)
    return out[:6]


def shown_refs(cands: dict[str, dict], plan: dict, drafts: list[dict], escalated: list[dict],
               *, now: datetime, morning: bool) -> list[str]:
    """Every ref the post shows: the pre-send audit asks about each."""
    today = now.astimezone(_tz()).date()
    if morning:
        listed = [p["ref"] for k in ("get_done_today", "flexes", "needs_you")
                  for p in plan.get(k) or []]
        listed += [d["ref"] for d in drafts] + [e["ref"] for e in escalated]
        listed += _soon_refs(cands, today, set(listed))
        lists = _morning_lists(cands, plan, drafts, escalated, {}, today)
        listed += [r for r, _l in lists.get("letters") or []]
    else:
        listed = [p["ref"] for k in ("since_morning", "in_motion", "pending")
                  for p in plan.get(k) or []]
        listed += [d["ref"] for d in drafts]
        tomorrow = today + timedelta(days=1)
        listed += [r for r, c in cands.items() if _date(c.get("due")) == tomorrow]
        lists = _afternoon_lists(cands, plan, {}, drafts, today)
        listed += [r for r, _l in lists.get("letters") or []]
    listed += queue_view(cands, drafts, lists).get("named") or []
    return [r for r in dict.fromkeys(listed) if r in cands]


def _looks_done(b: dict, audit: dict) -> list[str]:
    """The rows that look done and wait on the user's confirm (its card, or
    a reply to the briefing once the card expired): the ledger's
    proposals, then the ones this run's pre-send audit added."""
    kept = {o.get("id") for o in (b.get("open_obligations") or []) + (b.get("stale_obligations") or [])
            if isinstance(o, dict) and _row_kept(o)}
    kept |= {p.get("id") for p in b.get("close_proposals") or [] if isinstance(p, dict) and _row_kept(p)}
    rows = [(p.get("id"), p.get("description"), p.get("why"))
            for p in b.get("close_proposals") or []]
    seen = {r[0] for r in rows}
    rows += [(d.get("id"), d.get("description"), d.get("why"))
             for d in audit.get("closed_rows") or [] if d.get("id") not in seen]
    return [keep_gate.KEPT_NAME if rid in kept else
            _clean(desc or rid, 80) + (f" ({_words(why, 90).rstrip('.')})" if why else "")
            for rid, desc, why in rows if desc or rid]


def _words(text, cap: int) -> str:
    """_clean, cut at the last whole word that fits."""
    t = _clean(text, 10_000)
    if len(t) <= cap:
        return t
    return t[:cap].rsplit(" ", 1)[0].rstrip(" ,;:") + "..."


def _waiting_line(b: dict, today: date) -> list[str]:
    """The rows whose thread ends on the user's own question, still inside
    ledger.WAITING_DAYS: off the do-list, named here once."""
    rows = []
    for o in b.get("open_obligations") or []:
        wait = _ledger.waiting_on_reply(o, today)
        if not wait:
            continue
        asked = f": {_words(wait['asked'], 110)}" if wait.get("asked") else ""
        try:   # the user's own day: an evening send is the next day in UTC
            when = datetime.fromisoformat(str(wait["since"]).replace("Z", "+00:00")).astimezone(_tz())
        except ValueError:
            when = None
        day = f" {when:%b} {when.day}" if when else ""
        if _row_kept(o):
            rows.append(f"a kept message (you asked{day})")
            continue
        rows.append(f"{_words(o.get('description') or o.get('id'), 100)} (you asked{day}{asked})")
    if not rows:
        return []
    return ["", f":hourglass: *Waiting on replies* ({len(rows)}): " + "; ".join(rows[:6]) + "."]


def _looks_done_line(b: dict, audit: dict) -> list[str]:
    looks = _looks_done(b, audit)
    if not looks:
        return []
    # A card with no answer for a week expires (ea-chat-bot.py), and its
    # rows stay here: the reply in this thread closes or keeps them too.
    return ["", f":grey_question: *Looks done?* ({len(looks)}) Done or Not done on each "
                f"one's card in {_card_place()}: " + "; ".join(looks[:8]) + "."]


def _draft_line(c: dict, d: dict) -> str:
    """A staged draft in the post: the item and what the reply says."""
    return f"{_line_of(c)}: " + (f"thanks only; they ask: {_clean(c.get('ask'), 140)}" if d.get("ack")
                                 else _clean(d.get("says"), 140))


def _morning_lists(cands: dict[str, dict], plan: dict, drafts: list[dict],
                   escalated: list[dict], audit: dict, today: date) -> dict:
    """The morning post's sections as {key: [(ref, line)]}, each item
    named once: the do-list wins, and the date banner ("due") names only
    what no other section shows. A line is the item and its detail, with
    no section marker; the EA post and the room slices both use them."""
    # An item the audit was unsure of stays as it is: the audit's working
    # text is never part of an item's line.
    gone = set(audit.get("closed") or []) | set(audit.get("parked") or [])
    skip = {r for r, c in cands.items() if c.get("ledger_id") in gone}
    top = [p for p in plan.get("get_done_today") or [] if p["ref"] not in skip]
    on_list = {p["ref"] for p in top}
    flex = [p for p in plan.get("flexes") or [] if p["ref"] not in skip | on_list]
    needs = [p for p in plan.get("needs_you") or [] if p["ref"] not in skip]
    needs += [{"ref": d["ref"], "decision": d["decision"]} for d in drafts if not d.get("ok")]
    needs = [p for p in needs if p["ref"] not in on_list]
    escalated = [e for e in escalated if e["ref"] not in on_list]
    elsewhere = on_list | {p["ref"] for p in flex} | {p["ref"] for p in needs} \
        | {e["ref"] for e in escalated} | {d["ref"] for d in drafts if d.get("ok")}
    due = []
    for r in _soon_refs(cands, today, skip | elsewhere):
        d = _date(cands[r].get("due"))
        due.append((r, f"{_line_of(cands[r])}, " + (f"was due {d:%a %b} {d.day}" if d < today
                                                     else f"{d:%a %b} {d.day}")))
    lists = {
        "due": due,
        "top": [(p["ref"], _top_line(cands[p["ref"]], p, today)) for p in top],
        "flex": [(p["ref"], f"{_line_of(cands[p['ref']])}: {_clean(p.get('line'), 140)}")
                 for p in flex],
        "draft": [(d["ref"], _draft_line(cands[d["ref"]], d)) for d in drafts if d.get("ok")],
        "needs": [(p["ref"], f"{_line_of(cands[p['ref']])}: {_clean(p.get('decision'), 160)}")
                  for p in needs],
        "escalated": [(e["ref"], f"{_line_of(cands[e['ref']])}: {_clean(e.get('why'), 140)}")
                      for e in escalated],
    }
    lists = _with_letters(cands, _cased(cands, lists, {p["ref"]: p.get("when") or "" for p in top}))
    return _hide_kept(cands, _reviewed(cands, _one_per_thread(cands, lists), audit))


def _reviewed(cands: dict[str, dict], lists: dict, audit: dict) -> dict:
    """`lists` with the pre-send review's verdicts applied (briefing_review):
    its drops, moves and rewrites, and audit text cut from every line."""
    import briefing_review
    return briefing_review.apply_lists(lists, (audit or {}).get("review"),
                                       head=lambda r: _line_of(cands[r]))


# Highest first: a thread shows in the first of these sections that has it.
# "draft" stays out: a staged draft is the Send instruction for a thread
# the do-list may also name (briefing_sections.POST_ORDER).
_SECTION_ORDER = _sections.POST_ORDER


def _one_per_thread(cands: dict[str, dict], lists: dict) -> dict:
    """`lists` with each thread once. Two refs on one thread (a mail item
    and its ledger row, or two rows) are one item to the reader, so a
    ledger row or a conversation already shown is dropped below."""
    seen: set[str] = set()
    out = dict(lists)
    for sec in _SECTION_ORDER:
        kept = []
        for ref, line in lists.get(sec) or []:
            keys = _thread_keys(cands.get(ref) or {})
            if keys & seen:
                continue
            kept.append((ref, line))
            seen |= keys
        out[sec] = kept
    return out


def _afternoon_lists(cands: dict[str, dict], plan: dict, audit: dict, drafts=(),
                     today: date | None = None) -> dict:
    """The afternoon post's sections as {key: [(ref, line)]}. `drafts` are
    the reply queue's from this run: a staged one is a "draft" line, a
    decision joins "pending" unless its thread is already in the post."""
    gone = set(audit.get("closed") or []) | set(audit.get("parked") or [])
    skip = {r for r, c in cands.items() if c.get("ledger_id") in gone}
    lists = {k: [(p["ref"], f"{_line_of(cands[p['ref']])}: {_clean(p.get('line'), 140)}")
                 for p in plan.get(key) or [] if p["ref"] not in skip]
             for k, key in (("since", "since_morning"), ("pending", "pending"))}
    shown: set[str] = set()
    for items in lists.values():
        for ref, _line in items:
            shown |= _thread_keys(cands[ref])
    lists["draft"] = []
    for d in drafts:
        c = cands[d["ref"]]
        if d["ref"] in skip:
            continue
        if d.get("ok"):
            lists["draft"].append((d["ref"], _draft_line(c, d)))
        elif not _thread_keys(c) & shown:
            lists["pending"].append((d["ref"], f"{_line_of(c)}: {_clean(d.get('decision'), 180)}"))
    lists = _cased(cands, lists)
    # The afternoon names a work case only when a date is today or past
    # (tomorrow's are in the Tomorrow preview).
    named = {r for items in lists.values() for r, _l in items}
    today = today or _now().astimezone(_tz()).date()
    lists["letters"] = [(r, case_surface.post_line(c)) for r, c in cands.items()
                        if case_surface.is_case(c) and r not in named and _date(c.get("due"))
                        and _date(c.get("due")) <= today]
    return _hide_kept(cands, _reviewed(cands, lists, audit))


def room_entries(cands: dict[str, dict], lists: dict) -> list[dict]:
    """The post's items as briefing_rooms entries."""
    out = []
    for sec, items in lists.items():
        for ref, line in items:
            c = cands[ref]
            out.append({"ref": ref, "section": sec, "line": line,
                        "ledger_id": c.get("ledger_id") or "",
                        "conversation_id": c.get("conversation_id") or "",
                        "title": case_surface.room_title(c) or c.get("title") or "",
                        "summary": c.get("summary") or "",
                        "keep_level": c.get("keep_level") or "",
                        **({"kind": c["kind"], "letter_rows": case_surface.case_rows(c),
                            "label": case_surface.room_label(c)}
                           if case_surface.is_case(c) else {})})
    return out


def _calendar_lines(b: dict) -> list[str]:
    """One warning for each calendar the briefing could not read. The
    calendars on a Mac say it in their own words (native_accounts)."""
    out = []
    for err in b.get("calendar_fetch_errors") or []:
        if isinstance(err, dict) and err.get("kind") == "macos":
            out.append(f":warning: {_clean(err.get('error'), 400)}")
        else:
            acct = err.get("account") if isinstance(err, dict) else err
            out.append(f":warning: Calendar source {_clean(acct, 60)} failed to load; free time below may be wrong.")
    return out


def render_morning(b: dict, cands: dict[str, dict], plan: dict, *, now: datetime,
                   drafts: list[dict], escalated: list[dict], audit: dict | None = None,
                   stale: bool = False, fallback: str = "", still_open: int = 0) -> str:
    audit = audit or {}
    local = now.astimezone(_tz())
    today = local.date()
    lists = _morning_lists(cands, plan, drafts, escalated, audit, today)

    out = [f":sunny: *Morning Briefing, {local:%a %b} {local.day}*"]
    if stale:
        out.append(":warning: The mail sync failed this run; this briefing uses older data.")
    out += _calendar_lines(b)
    if fallback:
        out.append(f":warning: {fallback}")
    for r, line in lists["due"]:
        overdue = _date(cands[r].get("due")) < today
        out.append((":red_circle: OVERDUE: " if overdue else ":alarm_clock: DUE SOON: ") + line)
    out.append("")
    out.append(f":dart: *{_sections.word('top', 'post')}* (in this order, fitted to your gaps)")
    if lists["top"]:
        out += [f"{i}. {line}" for i, (_r, line) in enumerate(lists["top"], 1)]
    else:
        out.append("Nothing is pressing today.")
    if lists["flex"]:
        out += ["", f":leaves: *{_sections.word('flex', 'post')}* (fine today, fine tomorrow)"]
        out += [f"- {line}" for _r, line in lists["flex"]]
    if lists.get("letters"):
        head = case_surface.heading(cands, [r for r, _l in lists["letters"]])
        out += ["", f":memo: *{head}* ({len(lists['letters'])})"]
        out += [f"- {line}" for _r, line in lists["letters"]]
    cal = _calendar(b, today)
    if cal:
        out += ["", ":clipboard: " + " · ".join(cal)]
    handled = []
    n_reply = len(b.get("handled_by_reply") or [])
    if n_reply:
        handled.append(f"{n_reply} answered by your replies")
    lapsed = b.get("lapsed") or []
    if lapsed:
        names = "; ".join("a kept message" if _row_kept(r) else
                          _words(_LABEL.sub("", str(r.get("description") or ""), count=1), 60)
                          for r in lapsed[:3])
        handled.append(f"{len(lapsed)} closed when their date passed, with nothing asked of you"
                       f" ({names}{'; ...' if len(lapsed) > 3 else ''})")
    ok = lists["draft"]
    if ok:
        handled.append(f"{len(ok)} draft(s) staged")
    finished = case_surface.finished_words(case_surface.finished_entries(b))
    if finished:
        handled.append(finished)
    if handled:
        out += ["", ":white_check_mark: *Quietly handled*: " + "; ".join(handled) + "."]
    out += _waiting_line(b, today)
    out += _looks_done_line(b, audit)
    for m in b.get("auto_merged") or []:
        out.append(f":link: auto-merged {m.get('count', '')} emails about "
                   f"{_clean(m.get('entity'), 60)}; say *unmerge {m.get('id', '')}* if wrong")
    if ok:
        # each draft is its Send card: the post points to the cards, never a line beside each
        out += ["", f":envelope: *{_sections.word('draft', 'post')}* ({len(ok)}): Send, Edit or No reply needed on "
                    f"each card in {_card_place()}"]
    if lists["needs"]:
        out += ["", f":question: *{_sections.word('needs', 'post')}* ({len(lists['needs'])})"]
        out += [f"- {line}" for _r, line in lists["needs"]]
    if lists["escalated"]:
        out += ["", f":arrow_up: *{_sections.word('escalated', 'post')}* ({len(lists['escalated'])}): "
                    "one topic each in the EA channel"]
        out += [f"- {line}" for _r, line in lists["escalated"]]
    out += _queue_line(cands, drafts, lists,
                       set(audit.get("closed") or []) | set(audit.get("parked") or []))
    tail = []
    n_sched = len(b.get("new_scheduling_requests") or [])
    if n_sched and b.get("scheduling_channel_active"):
        tail.append(f":calendar: {n_sched} scheduling request(s): handling in the scheduling channel.")
    shown = {cands[r].get("ledger_id") for sec, items in lists.items() for r, _l in items}
    hide = set(((audit or {}).get("review") or {}).get("hide_tail") or ())
    for f in b.get("resurrected_follow_ups") or []:
        if f.get("id") in shown or f.get("id") in hide:
            continue    # a row the post already names is named once; the review hid it
        tail.append(f":alarm_clock: Follow-up due: {_tail_words(f)}")
    for d in b.get("woken_snoozed") or []:
        tail.append(f":email: Snoozed email returned: {_tail_words(d)}")
    for s in b.get("scheduled_sends_due_today") or []:
        tail.append(f":alarm_clock: *Scheduled send today:* {_clean(s.get('description'), 120)}")
    if tail:
        out += [""] + tail
    ds = b.get("delta_summary") or {}
    by = ds.get("obligations_by_list")
    snoozed = f" · Snoozed: {by['snoozed']}" if by and by.get("snoozed") else ""
    counts = (f"Open: {by.get('open', 0)} · Follow-up: {by.get('follow_up', 0)}{snoozed}"
              f" · Waiting on others: {by.get('waiting', 0)}") if by else \
        f"Open obligations: {ds.get('open_obligations', len(b.get('open_obligations') or []))}"
    if still_open:
        out += ["", STILL_OPEN_LINE.format(n=_count(still_open))]
    out += ((audit or {}).get("review") or {}).get("footer") or []
    out += ["", f"{counts} | Inbox: {ds.get('total_inbox', 0)} messages | _written by the remote model_"]
    return "\n".join(out)


def render_afternoon(b: dict, cands: dict[str, dict], plan: dict, *, now: datetime,
                     audit: dict | None = None, stale: bool = False, fallback: str = "",
                     drafts=(), still_open: int = 0) -> str:
    audit = audit or {}
    drafts = list(drafts)
    gone = set(audit.get("closed") or []) | set(audit.get("parked") or [])
    skip = {r for r, c in cands.items() if c.get("ledger_id") in gone}
    local = now.astimezone(_tz())
    lists = _afternoon_lists(cands, plan, audit, drafts, local.date())
    out = [f":coffee: *Afternoon Update, {local:%a %b} {local.day}*"]
    if stale:
        out.append(":warning: The mail sync failed this run; this update uses older data.")
    out += _calendar_lines(b)
    if fallback:
        out.append(f":warning: {fallback}")
    out += ["", f"*{_sections.word('since', 'post')}:*"]
    out += [f"- {line}" for _r, line in lists["since"]] or ["- Nothing new that needs you."]
    motion = [p for p in plan.get("in_motion") or [] if p["ref"] not in skip]
    if motion:
        out += ["", "*Already in motion* (checked against your sent mail and the channel):"]
        out += [f"- {_kept_text(cands[p['ref']])}" if _kept(cands[p["ref"]])
                else f"- {_line_of(cands[p['ref']])}: {in_motion(cands[p['ref']])}" for p in motion]
    rest = []
    for e in b.get("todays_events") or []:
        start, _end = _event_times(e)
        if start and not e.get("isAllDay") and start >= now:
            rest.append(f"- {sched_render.clock(start)} {_clean(e.get('subject'), 80)}")
    if rest:
        out += ["", "*Remaining today:*"] + rest[:8]
    tom = []
    for e in b.get("tomorrows_events") or []:
        start, _end = _event_times(e)
        when = "all day" if e.get("isAllDay") else (sched_render.clock(start) if start else "")
        tom.append(f"- {when} {_clean(e.get('subject'), 80)}")
    tomorrow = local.date() + timedelta(days=1)
    tom += [f"- Due tomorrow: {case_surface.post_line(c) if case_surface.is_case(c) else _kept_text(c) if _kept(c) else _line_of(c)}"
            for r, c in cands.items() if _date(c.get("due")) == tomorrow and r not in skip]
    if tom:
        out += ["", "*Tomorrow preview:*"] + tom[:10]
    if lists["pending"]:
        out += ["", f"*{_sections.word('pending', 'post')}:*"]
        out += [f"- {line}" for _r, line in lists["pending"]]
    if lists.get("letters"):
        head = case_surface.heading(cands, [r for r, _l in lists["letters"]], due=True)
        out += ["", f":memo: *{head}* ({len(lists['letters'])}):"]
        out += [f"- {line}" for _r, line in lists["letters"]]
    if lists["draft"]:
        # each draft is its Send card: the post points to the cards, never a line beside each
        out += ["", f":envelope: *{_sections.word('draft', 'post')}* ({len(lists['draft'])}): Send, Edit or No reply "
                    f"needed on each card in {_card_place()}"]
    out += _queue_line(cands, drafts, lists, gone)
    out += _waiting_line(b, local.date())
    out += _looks_done_line(b, audit)
    if still_open:
        out += ["", STILL_OPEN_LINE.format(n=_count(still_open))]
    out += ((audit or {}).get("review") or {}).get("footer") or []
    out += ["", "_written by the remote model_"]
    return "\n".join(out)


def _count(n: int) -> str:
    return "1 item" if n == 1 else f"{n} items"


def fallback_plan(b: dict, cands: dict[str, dict], *, morning: bool) -> dict:
    """The ranked queue from code, when the remote model cannot answer."""
    top = top_refs(b, cands)
    if not morning:
        return {"since_morning": [{"ref": r, "line": "new since the morning"}
                                  for r in cands if r[0] in "RDV"][:4], "pending": []}
    return {"get_done_today": [{"ref": t["ref"], "when": "", "why": t["reason"]} for t in top[:MAX_TOP]],
            "flexes": [], "drafts": [], "needs_you": [], "escalate": []}


# ── the pre-send audit ────────────────────────────────────────────────

AUDIT_SYSTEM = _packs.fill("<<briefing.audit>> For each item, decide from the "
                            "evidence whether it is still open. Answer exactly in the format the "
                            "request asks.")
AUDIT_MODEL = "opus"


def audit_judge(cfg: dict | None = None) -> str:
    """Who gives the verdicts: the hosted model the routing table names
    for `review` ("claude" or "codex", hosted_text.model_for), unless
    remote-llm.json says `"briefing_audit": "remote"`. Whether an item is
    still open is a judgment, so it stays with a hosted model; kept mail
    never reaches the prompt (open_claims_audit.without_kept). The check
    is the routing table's `review` task, which the stakes floor holds at
    hosted."""
    cfg = cfg if cfg is not None else remote_llm.config()
    if remote_llm.local_for("review", cfg.get("briefing_audit") == "remote", cfg):
        return "remote"
    import hosted_text
    return hosted_text.model_for("review")


def _hosted_verdicts(prompt: str) -> str:
    """One tool-less hosted call (hosted_text, the `review` task); its
    answer text."""
    import ea_config
    import hosted_text
    model = ea_config.get_models().get("briefing_audit") or AUDIT_MODEL
    r = hosted_text.run("review", f"{AUDIT_SYSTEM}\n\n{prompt}", model)
    if r.get("rc") or not r.get("text"):
        raise RuntimeError(f"{r.get('model_used')} rc={r.get('rc')}: {(r.get('stderr') or '')[-160:]}")
    return str(r["text"])


def _remote_verdicts(prompt: str, chat=None) -> str:
    r = (chat or remote_llm.chat)([{"role": "system", "content": AUDIT_SYSTEM},
                                   {"role": "user", "content": prompt}],
                                  purpose="briefing-audit", max_tokens=2000)
    return r.get("content") or ""


def shown_rows(cands: dict[str, dict], refs) -> list[str]:
    """The ledger ids behind the refs a post shows, in order."""
    return list(dict.fromkeys(cands[r]["ledger_id"] for r in refs
                              if r in cands and cands[r].get("ledger_id")))


def audit_post(agent: str, text: str, b: dict, *, dry_run: bool, chat=None,
               rendered: list[str] | None = None, judge=None) -> dict:
    """open_claims_audit on the post: every row in `rendered` (the rows
    the post shows) and every other row its words name with evidence.
    A hosted model gives the verdicts (audit_judge); the remote model
    answers when it cannot. Returns {closed, closed_rows, unsure_rows,
    parked, asked, judge}; {} on any failure, which leaves the post as
    it is."""
    try:
        import open_claims_audit as oca
        who = audit_judge()
        rec = oca.prepare(agent=agent, post=text, briefing=b, rendered=rendered,
                          claude_safe=(who != "remote"))
        out = {"asked": rec.get("asked", 0), "parked": [p["id"] for p in rec.get("parked") or []],
               "closed": [], "closed_rows": [], "unsure_rows": [], "judge": who}
        if not rec.get("asked") or dry_run:
            return out
        answer = ""
        if who != "remote":
            try:
                answer = (judge or _hosted_verdicts)(rec["prompt"])
            except Exception as e:
                name = {"claude": "Claude", "codex": "Codex"}.get(who, who)
                print(f"remote_briefing: {name} audit failed, the remote model answers: "
                      f"{str(e)[:160]}", file=sys.stderr)
                out["judge"] = f"remote ({name} failed)"
        if not answer:
            answer = _remote_verdicts(rec["prompt"], chat)
        verdicts = oca.parse_verdicts(answer)
        summary = oca.apply(audit=rec, verdicts=verdicts)
        why = {v["id"]: v.get("why", "") for v in verdicts}
        out["closed"] = summary.get("closed") or []
        desc = {c["id"]: c.get("description") or "" for c in rec.get("claims") or []}
        out["closed_rows"] = [{"id": i, "why": why.get(i, ""), "description": desc.get(i, "")}
                              for i in out["closed"]]
        out["unsure_rows"] = [{"id": i, "why": why.get(i, "")} for i in summary.get("unsure") or []]
        return out
    except Exception as e:
        print(f"remote_briefing: audit skipped: {str(e)[:200]}", file=sys.stderr)
        return {}


# ── the run ───────────────────────────────────────────────────────────

def _load(path: str) -> dict:
    """The briefing as the preprocessor wrote it: the whole owner-private
    copy of this run's file (briefing_copy), this lane being local."""
    import briefing_copy
    text = briefing_copy.read_text(path)
    if text is None:
        raise OSError(f"cannot read {path}")
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


PREVIEW_KEY = "briefing-preview"


def _preview(text: str) -> bool:
    """Post a dry run's briefing where the digests go
    (chat_notify.post_digest): on the web chat a thread of its own in the
    digest channel; on Slack the `mail-digest` webhook. The briefing's chat
    reader reads none of them, so a preview never reads as a briefing that
    went out. False when there is no such place or the post failed. A
    diagnostic: it posts only in debug mode (chat_notify, Debug mode)."""
    import chat_notify
    return bool(chat_notify.post_digest(PREVIEW_KEY, text, diagnostic=True))


def room_slices(agent: str, cands: dict[str, dict], plan: dict, drafts: list[dict],
                escalated: list[dict], audit: dict, briefing: dict, *, now: datetime,
                dry_run: bool, poster=None, conn=None, targets=None, open_rows=None,
                matcher=None) -> list[dict]:
    """Post each project room its slice of this post (briefing_rooms);
    returns the posts, each with `ok` once sent. A dry run plans them and
    sends nothing. Off on the web chat unless remote-llm.json says
    `"briefing_rooms": true`, and anywhere it says false
    (briefing_rooms.enabled)."""
    import briefing_rooms
    if not briefing_rooms.enabled():
        return []
    morning = agent == "morning-briefing"
    local = now.astimezone(_tz())
    lists = (_morning_lists(cands, plan, drafts, escalated, audit, local.date()) if morning
             else _afternoon_lists(cands, plan, audit, drafts, local.date()))
    entries = room_entries(cands, lists)
    import briefing_review
    review = (audit or {}).get("review")
    moves = briefing_review.room_moves(review)
    for e in entries:
        if e["ref"] in moves:
            e["projects"] = moves[e["ref"]]
    if not entries:
        return []
    if conn is None:
        import project_store
        conn = project_store._get_db()
    targets = targets if targets is not None else briefing_rooms.rooms()
    if not targets:
        return []
    heading = f"{'Morning briefing' if morning else 'Afternoon update'}, {local:%a %b} {local.day}"
    gone = set(audit.get("closed") or []) | set(audit.get("parked") or [])
    if open_rows is None:
        try:   # the whole ledger: the briefing JSON carries only a slice of it
            open_rows = _ledger.get_open_entries()
        except Exception:
            open_rows = briefing.get("open_obligations") or []
    open_rows = [o for o in open_rows if _live_row(o, local.date()) and o.get("id") not in gone]
    # Each row's keep level (keep_gate): a kept one is named in fixed words.
    keep_gate.annotate(open_rows)
    posts = briefing_rooms.plan_posts(entries, heading=heading, open_rows=open_rows, conn=conn,
                                      targets=targets, clean=_clean, matcher=matcher,
                                      skip=briefing_review.room_skip(review, cands))
    if not dry_run:
        for p, r in zip(posts, briefing_rooms.send(posts, poster=poster)):
            p["ok"] = r["ok"]
    return posts


def run(agent: str, briefing: dict, *, run_id: str, stale: bool = False, dry_run: bool = False,
        now: datetime | None = None, chat=None, audit=None, drafter=None,
        queue=None, rooms=None, mark=None, review=None, keep_records=None,
        links=None, seen=None) -> tuple[str, dict]:
    """(the post, the run record). `review` stands in for the pre-send
    review (briefing_review.review_post); an `audit` given alone stands in
    for the still-open audit, with no review. `keep_records` stands in
    for the mail's records in the keep check (keep_gate.levels), `links`
    for the Outlook link lookup (outlook_links), `seen` for what selection
    reads live (seen_live: the record of showings, the work events, the
    live cards); {} reads nothing, so nothing is Still open."""
    now = now or _now()
    morning = agent == "morning-briefing"
    t0 = time.monotonic()
    cands = candidates(briefing, today=now.astimezone(_tz()).date())
    quiet, carded = select_new(cands, briefing, now=now,
                               seen=seen if seen is not None else seen_live(cands))
    # Each candidate's keep level from its labels and the mail's records,
    # failing closed (keep_gate): the plan cannot hand a kept one to a
    # hosted model.
    keep_gate.annotate(cands.values(), records=keep_records)
    rec: dict = {"ts": now.isoformat(timespec="seconds"), "agent": agent, "run_id": run_id,
                 "dry_run": dry_run, "candidates": len(cands), "still_open": len(quiet),
                 "on_a_card": len(carded)}
    fallback = ""
    rules = _rules()
    try:
        plan = ask_plan(agent, briefing, cands, rules=rules, now=now, chat=chat)
    except remote_llm.RemoteLLMError as e:
        plan = fallback_plan(briefing, cands, morning=morning)
        fallback = ("The remote model did not answer; this is the ranked queue from code."
                    + (" No drafts were made." if morning else ""))
        rec["fallback"] = str(e)[:200]
    drafts: list[dict] = []
    escalated: list[dict] = []
    handoffs: list[tuple[dict, dict]] = []
    os.environ["EA_RUN_ID"] = run_id
    # The pre-send review can hold a reply, so a live run writes its
    # replies now and stages them after the check: a held one never gets
    # a Send card. The reply queue's notes wait for the draft's id.
    reviewing = review is not None or audit is None
    pending, base_mark = None, mark or mark_queued
    if reviewing and drafter is None and not dry_run:
        import briefing_review
        pending = briefing_review.PendingDrafts()
        drafter, mark = pending, pending.wrap(base_mark)
    if morning:
        for p in plan.get("drafts") or []:
            c = cands[p["ref"]]
            held = gate(c, p.get("reply_must_say") or "")
            if held:
                item_work.decision(f"draft_rail:{held.get('rule') or 'rail'}", task="plan",
                                   inputs={"ref": p["ref"], "kind": c.get("kind") or ""},
                                   choice="offered to the owner" if held.get("offer")
                                   else "decision for the owner",
                                   items=[item_work.item_of(c, ref=p["ref"])])
                # Asked once: a follow-up the owner said gets no reply is
                # not asked again for the same message.
                if not (held["rule"] == "no_reply" and c.get("asked")):
                    drafts.append({"ref": p["ref"], "ok": False, "decision": held["line"],
                                   "choices": held["choices"], **({"rail": held["rail"]} if held.get("rail") else {}),
                                   **({"offer": True, "why": held["why"]} if held.get("offer") else {})})
                continue
            says, ack = p.get("reply_must_say") or "", False
            if asks_for_facts(c):
                # the question is his to answer: the draft thanks them and
                # says he will follow up, and the post says what they asked
                says, ack = acknowledgement_brief(c, says), True
            if dry_run:
                drafts.append({"ref": p["ref"], "ok": True, "says": says, "ack": ack,
                               "dry_run": True})
                continue
            res = (drafter or make_draft)(c, says, run_id=run_id)
            if res.get("ok"):
                drafts.append({"ref": p["ref"], "ok": True, "says": says, "ack": ack,
                               "draft_id": res.get("draft_id")})
            elif res.get("owner"):
                held = _refused(c, res["owner"])
                drafts.append({"ref": p["ref"], "ok": False, "decision": held["line"],
                               "choices": held["choices"],
                               **({"offer": True, "why": held["why"]} if held.get("offer") else {})})
            else:
                decision = (f"The draft could not be made ({_clean(res.get('why'), 80)}). "
                            + (f"Question: {_clean(res.get('need'), 120)}" if res.get("need")
                               else _clean(p.get("reply_must_say"), 120)))
                drafts.append({"ref": p["ref"], "ok": False, "decision": decision, "failed": True})
        # A decision on a thread the owner said gets no reply is the one
        # quiet question, asked once (gate).
        quiet = []
        for p in plan.get("needs_you") or []:
            c = cands[p["ref"]]
            if draft_gate.no_reply_said(c.get("owner_said")):
                if c.get("asked"):
                    continue
                p = dict(p, decision=draft_gate.check(c, "")["line"])
            quiet.append(p)
        plan["needs_you"] = quiet
        handoffs = [(p, cands[p["ref"]]) for p in plan.get("escalate") or []
                    if cands[p["ref"]].get("conversation_id")]
        # An item with no thread cannot be handed off; it is the user's call.
        plan["needs_you"] = list(plan.get("needs_you") or []) + [
            {"ref": p["ref"], "decision": f"Needs more than a reply: {_clean(p.get('task') or p.get('why'), 140)}"}
            for p in plan.get("escalate") or [] if not cands[p["ref"]].get("conversation_id")]
        escalated = [{"ref": p["ref"], "why": p.get("why")} for p, _c in handoffs]
    # The reply queue, after the plan's own work: its items join the
    # candidates under their own refs, and the plan's threads are left out.
    queue_cands = backlog_candidates(briefing)
    for c in keep_gate.annotate(queue_cands.values(), records=keep_records):
        # The local writer drafts as before; a thread kept on the machine
        # it never drafts (draft_gate rule 5).
        c["kept"] = c["kept"] or c["keep_level"] == "local"
    cands.update(queue_cands)
    taken = note_plan(cands, plan, drafts, escalated, now=now,
                      mark=(lambda *a, **k: False) if dry_run else mark)
    backlog: dict = {}
    if not fallback:
        more, backlog = clear_backlog(cands, backlog_refs(cands, taken), rules=rules, now=now,
                                      run_id=run_id, dry_run=dry_run, chat=chat, drafter=drafter,
                                      mark=mark)
        drafts += more
    # The Outlook link of each kept item: its line has nothing else to
    # open it by.
    add_links(cands, links)
    render = (lambda a: render_morning(briefing, cands, plan, now=now, drafts=drafts,
                                       escalated=escalated, audit=a, stale=stale,
                                       fallback=fallback, still_open=len(quiet))) if morning else \
             (lambda a: render_afternoon(briefing, cands, plan, now=now, audit=a, stale=stale,
                                         fallback=fallback, drafts=drafts, still_open=len(quiet)))
    text = render(None)
    shown = shown_refs(cands, plan, drafts, escalated, now=now, morning=morning)
    if reviewing:
        import briefing_review
        try:
            checked = (review or briefing_review.review_post)(
                agent, text, briefing, cands=cands, plan=plan, drafts=drafts, escalated=escalated,
                now=now, dry_run=dry_run, run_id=run_id, rooms=rooms, pending=pending,
                rendered=shown_rows(cands, shown))
        except Exception as e:
            # The briefing never fails on its check: the still-open audit
            # runs as before, and every reply this run wrote is staged.
            print(f"remote_briefing: the pre-send review failed: {str(e)[:200]}", file=sys.stderr)
            checked = (audit or audit_post)(agent, text, briefing, dry_run=dry_run, chat=None,
                                            rendered=shown_rows(cands, shown))
        rec["review"] = briefing_review.summary(checked)
        rec["review"].update(briefing_review.settle_drafts(
            drafts, cands, checked, run_id=run_id, dry_run=dry_run, pending=pending, mark=base_mark))
    else:
        checked = audit(agent, text, briefing, dry_run=dry_run, chat=None,
                        rendered=shown_rows(cands, shown))
    if handoffs and not dry_run:
        # A hand-off the review took out of the post is not queued.
        gone = set(((checked or {}).get("review") or {}).get("drop") or ())
        kept = [(p, c) for p, c in handoffs if p["ref"] not in gone]
        if kept:
            (queue or queue_escalations)([_escalation(c, p, now) for p, c in kept],
                                         agent=agent, now=now)
    if checked and (checked.get("closed") or checked.get("parked") or checked.get("unsure_rows")
                    or checked.get("review")):
        text = render(checked)
    try:
        posts = (rooms or room_slices)(agent, cands, plan, drafts, escalated, checked or {},
                                       briefing, now=now, dry_run=dry_run)
    except Exception as e:
        print(f"remote_briefing: project-room slices skipped: {str(e)[:200]}", file=sys.stderr)
        posts = []
    if posts:
        import briefing_rooms
        sent = [p for p in posts if p.get("ok", dry_run)]
        try:
            text = "\n".join([text] + briefing_rooms.pointer_line(sent))
        except Exception as e:
            print(f"remote_briefing: room pointer line skipped: {str(e)[:160]}", file=sys.stderr)
        rec["rooms"] = [{"room": p["room"], "items": len(p["refs"]), "ok": p.get("ok")}
                        for p in posts]
    try:
        rec["home"] = home_view(agent, cands, plan, drafts, escalated, checked, now)
    except Exception as e:
        print(f"remote_briefing: no list kept beside the run: {str(e)[:160]}", file=sys.stderr)
    rec["shown"] = shown_items(rec.get("home"), drafts, cands)
    # Which drafts the plan made and which the reply queue made, by id:
    # draft_outcomes.py counts each source's outcomes from this.
    made = [d for d in drafts if d.get("ok") and d.get("draft_id")]
    rec.update(plan={k: len(v) for k, v in plan.items()},
               drafts=sum(1 for d in drafts if d.get("ok")),
               draft_ids={"plan": [d["draft_id"] for d in made if not d.get("backlog")],
                          "queue": [d["draft_id"] for d in made if d.get("backlog")]},
               offered=sum(1 for d in drafts if d.get("offer")) + int((backlog or {}).get("offered") or 0),
               decisions_from_rails=sum(1 for d in drafts
                                        if not d.get("ok") and not d.get("backlog") and not d.get("offer")),
               escalated=len(escalated), backlog=backlog,
               audit={k: (len(v) if isinstance(v, list) else v)
                      for k, v in (checked or {}).items() if k not in ("review", "review_record")},
               seconds=round(time.monotonic() - t0, 1), post=text)
    if not dry_run:
        context_shadow(cands, now)
        people_shadow(now)
    return text, rec


def context_shadow(cands: dict[str, dict], now: datetime) -> None:
    """item_context's shadow over the items this run packed (the switch
    `"item_context": "shadow"` in the private remote-llm.json, off by
    default): the owner's word each carries against the live read, codes
    and hashed keys only, to the owner-private log. Nothing in the post
    or the run record changes, and a failure is one line on stderr."""
    try:
        import item_context
        if item_context.shadow_on():
            item_context.shadow(cands, now=now)
    except Exception as e:
        print(f"remote_briefing: the item context shadow was skipped: {str(e)[:160]}", file=sys.stderr)


def people_shadow(now: datetime) -> None:
    """people.py's shadow (the switch `"people": "shadow"` in the private
    remote-llm.json, off by default): what the people store would link and
    propose, salted hashes and counts only, to the owner-private log, at
    most once a day, in a process of its own so the post never waits.
    Nothing in the post or the run record changes, and a failure to start
    it is one line on stderr."""
    try:
        import people
        if people.shadow_on():
            people.spawn_shadow(now=now)
    except Exception as e:
        print(f"remote_briefing: the people shadow was skipped: {str(e)[:160]}", file=sys.stderr)


# ── The list kept beside the run (docs/llm-lanes.md, the pre-send review) ──
# The post's own items after the pre-send review and the rules upstream of
# it, by section, with the line the post shows, and the rows and threads
# the review took out. The run writes it beside its record: the hosted
# pass rewrites the stored briefings of its items (home_deeper), and the
# work record and item_change mark them shown. Home's Today does not read
# it: Today lists the ranking and the ledger, and decides nothing.

HOME_FILE = "briefing-home.json"
# The sections the list keeps as work for the owner: a draft is its Send
# card, and a hand-off is Claude's work, not his.
HOME_SECTIONS = _sections.HOME


def home_view(agent: str, cands: dict[str, dict], plan: dict, drafts: list[dict],
              escalated: list[dict], checked: dict | None, now: datetime) -> dict:
    """The list this post keeps beside the run: {"agent", "review": {"status",
    "reason", "note"}, "items": [{"section", "ledger_id",
    "conversation_id", "head", "line", "due", "kept"}] (`kept`: the keep
    level of an item kept below Summary, whose line is keep_gate's fixed
    words and whose head is empty), "gone":
    [{"ledger_id", "conversation_id", "kind"}]}. The items are the post's
    sections as it renders them (the review's drops, holds, moves and
    rewrites applied; a held reply is under "needs" as its question);
    `gone` is what the review dropped or held and the rows the still-open
    audit closed or set aside."""
    import briefing_review
    today = now.astimezone(_tz()).date()
    audit = checked or {}
    lists = (_morning_lists(cands, plan, drafts, escalated, audit, today) if agent == "morning-briefing"
             else _afternoon_lists(cands, plan, audit, drafts, today))
    items = []
    for sec in HOME_SECTIONS.get(agent, ()):
        for ref, line in lists.get(sec) or []:
            c = cands.get(ref) or {}
            if case_surface.is_case(c):
                continue  # Home lists each case from the store (case_surface.home_left)
            # A kept item is its fixed line alone (_hide_kept made it), with
            # its level: no title, no sender beside it.
            kept = c.get("keep_level") if _kept(c) else ""
            items.append({"section": sec, "ledger_id": c.get("ledger_id") or "",
                          "conversation_id": c.get("conversation_id") or "",
                          "head": "" if kept else _line_of(c), "line": line,
                          "due": str(c.get("due") or "")[:10], "kept": kept})
    rv = audit.get("review") or {}
    gone = []
    for ref, why in [(r, (v or {}).get("kind") or "dropped") for r, v in (rv.get("drop") or {}).items()] + \
            [(r, "held") for r in (rv.get("hold") or {})]:
        c = cands.get(ref) or {}
        gone.append({"ledger_id": c.get("ledger_id") or "", "conversation_id": c.get("conversation_id") or "",
                     "kind": why})
    for lid in list(audit.get("closed") or []) + list(audit.get("parked") or []):
        gone.append({"ledger_id": str(lid), "conversation_id": "", "kind": "closed"})
    return {"agent": agent, "review": {"status": rv.get("status") or "off", "reason": rv.get("reason") or "",
                                        "note": briefing_review.not_checked(rv)},
            "items": items, "gone": [g for g in gone if g["ledger_id"] or g["conversation_id"]]}


def note_shown(agent: str, view: dict | None) -> int:
    """Each item the post lists, by section and rank, as `shown` in the
    work record (item_work.py); the outcomes job joins them to the owner's
    first act. Never raises."""
    try:
        if not view or not item_work.enabled():
            return 0
        ranks: dict[str, int] = {}
        entries = []
        for it in view.get("items") or []:
            sec = it.get("section") or ""
            ranks[sec] = ranks.get(sec, 0) + 1
            entries.append((item_work.item_of(it, keep=it.get("kept") or ""), sec, ranks[sec]))
        return item_work.shown(f"briefing:{agent}", entries)
    except Exception:
        return 0


def write_home(agent: str, run_id: str, view: dict | None) -> None:
    """Keep this run's list beside it (owner-private, one per agent), for
    the hosted pass (home_deeper.hosted_pass_for_run)."""
    if not view:
        return
    import atomic_io
    path = remote_llm.store_dir() / HOME_FILE
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    data[agent] = {"run_id": run_id, "view": view}
    atomic_io.write_json(path, data, indent=None, mode=0o600)


def home_handoff(agent: str, run_id: str) -> dict | None:
    """The list this run kept (write_home), or None: no run of the remote
    lane wrote one for this agent, or the one kept is another run's."""
    if not run_id:
        return None
    try:
        data = json.loads((remote_llm.store_dir() / HOME_FILE).read_text())
    except (OSError, ValueError):
        return None
    got = data.get(agent) if isinstance(data, dict) else None
    if not isinstance(got, dict) or got.get("run_id") != run_id or not isinstance(got.get("view"), dict):
        return None
    return got["view"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="write the briefing on the remote model")
    r.add_argument("--agent", required=True, choices=AGENTS)
    r.add_argument("--briefing", required=True)
    r.add_argument("--run-id", required=True)
    r.add_argument("--stale", action="store_true", help="the preprocessor failed this run")
    r.add_argument("--dry-run", action="store_true", help="no drafts, queue or closures; counts only")
    r.add_argument("--preview", action="store_true",
                   help="with --dry-run, post where the mail digests go")
    a = ap.parse_args(argv)
    if not active():
        return EXIT_OFF
    if a.dry_run:
        # A dry run's calls are evaluation in the work record, never work.
        os.environ[item_work.PURPOSE_ENV] = "evaluation"
    try:
        briefing = _load(a.briefing)
    except Exception as e:
        print(f"remote_briefing: {e}", file=sys.stderr)
        return 1
    text, rec = run(a.agent, briefing, run_id=a.run_id, stale=a.stale, dry_run=a.dry_run)
    view = rec.pop("home", None)
    shown = rec.pop("shown", None) or []
    remote_llm.append(RUNS, rec)
    if not a.dry_run:
        try:
            write_home(a.agent, a.run_id, view)
        except Exception as e:
            print(f"remote_briefing: the run's list was not kept: {str(e)[:160]}", file=sys.stderr)
        note_shown(a.agent, view)
        import item_change
        item_change.note(shown, by=f"briefing:{a.agent}")
        if view:
            # Home's stored briefings for the items on that list, rewritten by
            # the hosted model in a process of its own after this one ends, so
            # the post never waits for it (home_deeper.hosted-pass).
            try:
                import home_deeper
                home_deeper.spawn_hosted_pass(a.agent, a.run_id, a.briefing)
            except Exception as e:
                print(f"remote_briefing: Home's briefings were not handed on: {str(e)[:160]}", file=sys.stderr)
    if a.dry_run:
        if a.preview:
            rec["preview_posted"] = _preview(text)
        print(json.dumps({k: v for k, v in rec.items() if k != "post"}))
        return 0
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
