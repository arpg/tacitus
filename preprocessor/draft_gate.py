#!/usr/bin/env python3
"""Whether a reply may be drafted without the owner's word in this turn.

The scheduled lanes draft replies the owner did not ask for in that turn:
the remote briefing's plan and its reply queue, and the Claude morning
sweep. Whatever a model picked, code holds these rules there:

  1. The owner already decided the thread: a close of one of its rows in
     his words, by his click or under his rule (item_context.owner_word,
     read live: a word he reopened is gone, a no-reply word has no day
     limit). When it says no reply goes out, a follow-up gets no draft
     and one quiet question under the item's title: "They asked again.
     On Nov 14 you said no reply. Still no reply?". The Replies card's No
     reply needed is that answer.
  2. The ask is his own choice: yes or no, join or not, one option or
     another (the thread record's `decide` state, or the ask's words). It
     becomes a decision with answer buttons; the draft comes after his
     answer.
  3. The reply says yes or no to taking part in something: a program, a
     committee, a panel, a board.
  4. The reply goes to many people: a reply-all that reaches
     MANY_RECIPIENTS others or more.
  5. The thread is kept from hosted models (keep_gate): on the machine,
     no scheduled lane drafts on it; at `facts`, only the local writer's
     body goes (the remote briefing), never a hosted model's.
  6. The thread is a letter request (letters.py), or the row is any
     other work case (cases.py: a review, a form, a report): someone asks
     the owner for work that ends with a delivery. The work is the
     delivery, by its date; no scheduled lane drafts an email reply to
     it. His one decision (will you write it?) is a question with
     buttons.
  7. The reply is in a category whose drafts nobody asked for the owner
     drops more often than he sends (UNASKED_HELD; draft_outcomes.py
     counts them). A category is (sender, kind): the sender inside or
     outside his institution, the reply a meeting's or a plain one. No
     scheduled lane drafts there: the thread waits on the Replies card
     and on Home with Draft it, one tap from a draft, and its row's reply
     queue record says `offered`. Every other category is drafted as
     before.
  8. Since the message the reply answers, the owner wrote to the same
     people in another thread (ledger.elsewhere, from his Sent Items). It
     may have answered the ask, and a reply written without it repeats
     what he settled there (on one mailbox, 28 drafts in six weeks were
     made in that state). No scheduled lane drafts it: it is offered, as
     rule 7's are, and a drafting turn reads that thread first
     (item_context.block).

A meeting request is the scheduling lane's: rules 2 and 3 never read a
thread whose record is a meeting request or a scheduling row, so a yes
with times to a one-to-one meeting is still drafted. Rules 1 and 4 hold
for every thread.

check() gives the remote briefing the decision for a candidate before it
asks the writer. cron_refusal() is the same rule at the last step, in
graph_actions create-reply (and mail_actions for Gmail) for every run whose
id is a scheduled lane's (`cron-...`): a reply a scheduled lane may not
draft is refused there whoever asks for it. A chat turn, where the owner
asked for the reply, is not gated here.

Pure but for cron_refusal's ledger read and keep check (rule 5, which
reads the owner's mail records and fails closed) and rule 7's read of the
institution's domains (user-profile.json; with none, every sender counts
as outside and nothing is held).
"""
from __future__ import annotations

import os
import re
from datetime import date

try:
    import mail_completion
except ModuleNotFoundError:
    from preprocessor import mail_completion
try:
    import letters
except ModuleNotFoundError:
    from preprocessor import letters
try:
    import cases
except ModuleNotFoundError:
    from preprocessor import cases

# A reply-all that reaches this many people besides the owner is his call.
MANY_RECIPIENTS = 10
# Rule 6: a letter request gets the letter, never an unasked email reply.
LETTER_WHY = "a letter request: the work is the letter, not an email reply"
LETTER_LINE = "A letter request. I do not write a reply to it. The letter is the work."
LETTER_REFUSAL = ("this is a letter request: no scheduled run drafts an email reply to it. "
                  "The owner decides on the letter; a reply goes out only when he asks for one")
# Rule 6 for every other kind of work case (cases.py).
CASE_WHY = "work to deliver: the work is the delivery, not an email reply"
CASE_LINE = "This is work to deliver. I do not write a reply to it. The delivery is the work."
CASE_REFUSAL = ("this row is work to deliver: no scheduled run drafts an email reply to it. "
                "The owner decides on the work; a reply goes out only when he asks for one")
CRON_PREFIX = "cron-"
PROACTIVE_PREFIX = "proactive-"

# Rule 7, in one place. A category's drafts nobody asked for are held when
# more than UNASKED_DROP_OVER of them were dropped, over UNASKED_MIN_SETTLED
# settled ones at least (draft_outcomes.py report shows each category's
# rate and the ones these thresholds pick). UNASKED_HELD is the set they
# picked on the measured weeks: replies to people inside the institution
# that are not about a meeting were dropped 5 times in 8; replies outside
# it 1 in 6; replies about a meeting 0 in 6.
UNASKED_DROP_OVER = 0.5
UNASKED_MIN_SETTLED = 6
UNASKED_HELD = frozenset({("inside", "reply")})
UNASKED_WHY = "a reply to someone at your institution starts with you"
UNASKED_LINE = "No draft yet. A reply to someone at your institution starts with you: tap Draft it."
UNASKED_REFUSAL = ("no one asked for this reply and it goes to someone inside the owner's institution: "
                   "such drafts are dropped more often than sent, so it waits for the owner's Draft it")

# Rule 8: since their message the owner wrote to the same people in another
# thread (ledger.elsewhere).
ELSEWHERE_WHY = "you wrote to them since, in another thread"
ELSEWHERE_LINE = ("No draft yet: you wrote to them since, in another thread. If something is still "
                  "open, tap Draft it.")
ELSEWHERE_REFUSAL = ("the owner wrote to these people in another thread after their message: that "
                     "message may have answered it, so no scheduled run drafts a reply; it waits "
                     "for the owner's Draft it")

# The ask is his choice. The record writes the ask about him in the third
# person ("Decide whether to join...", "Reply with a 'Yes' or 'No'...").
_YES_NO = re.compile(r"\byes['\"\u2019\u201d]?\s*(?:or|/)\s*['\"\u2018\u201c]?no\b", re.I)
_DECIDE = re.compile(
    r"\bdecid(?:e|ing)\b|\b(?:make|give|share|needs?) (?:a |your |his |their )?decision\b|"
    r"\b(?:accept|join)\s+or\s+(?:decline|not)\b|\bopt (?:in|out)\b",
    re.I)
_CHOICE = re.compile(
    r"\bwhether (?:or not )?(?:to|he|you|chris|the user)\b[^.]{0,40}?\b(?:will|would|wants?|can|"
    r"join|participat\w*|accept|attend|serve|agree|like|plans?|take part)\b|\brsvp\b|"
    r"\b(?:confirm|indicate|let \w+ know)\b[^.]{0,30}\b(?:participation|interest|attendance|"
    r"availability to serve)\b",
    re.I)
# A reply that says yes or no to an invitation to take part in something:
# a program, a committee, a panel, a board. A yes to a meeting ("happy to
# join the call", "I can attend on Tuesday at 2") is the scheduling lane's
# and is not this, and an invitation the owner sends ("I would like to
# invite you to serve") is neither.
_MEETING_WORDS = r"(?:call|meeting|zoom|teams|chat|discussion|session|lunch|coffee|visit|talk|seminar)"
_BODY_WORDS = (r"program\w*|pilot|committee|board|panel|council|cohort|initiative|consortium|"
               r"network|working group|task force|search|study|fellowship|role|position|advisory|"
               r"commission|jury|team")
_BODIES = f"(?:{_BODY_WORDS})"
_ANSWER = re.compile(
    r"\b(?:yes|happy to|glad to|delighted to|pleased to|honou?red to|would (?:like|love) to|"
    r"i(?:'d| would) (?:like|love) to|i will|i'll|i accept|i am in|i'm in|count me in|"
    r"no(?:,| thank)|unfortunately|regret|sorry|declin\w*|not able to|unable to|can(?:no|')t|"
    r"won'?t be able|will not|have to pass|must pass)\b(?:(?!invit)[^.]){0,60}?"
    r"(?:\b(?:participat\w*|take part|serve|be part of|be a part of|sit on|volunteer|sign up|"
    r"nominat\w*)\b(?!\s+(?:in |on |at |for )?(?:the |a |an |our |your |this |that )?"
    + _MEETING_WORDS + r"\b)"
    r"|\b(?:join|attend|accept|be on)\b(?:(?!\b" + _MEETING_WORDS + r"\b)[^.]){0,40}?\b"
    + _BODIES + r"\b)",
    re.I)
# "I accept your invitation to join the board", "I must decline the
# invitation to serve".
_ANSWER_INVITE = re.compile(
    r"\b(?:accept\w*|declin\w*)\b[^.]{0,20}\binvitation\b(?:(?!\b" + _MEETING_WORDS
    + r"\b)[^.]){0,50}?\b(?:" + _BODY_WORDS + r"|participat\w*|serve|take part)\b",
    re.I)
# An invitation to take part in something that is not a meeting: a team,
# a board, a program, a panel. An invitation to a repository, a document
# or a call is not this.
_INVITED = re.compile(
    r"\binvit\w*\b(?:(?!\b" + _MEETING_WORDS + r"\b)[^.]){0,80}?"
    r"(?:\b(?:participat\w*|serve|take part|be part|sit on|nominat\w*)\b"
    r"|\b(?:join|be on)\b(?:(?!\b" + _MEETING_WORDS + r"\b)[^.]){0,40}?\b" + _BODIES + r"\b)|"
    r"\b(?:would|will|do|are|is) (?:you|he|chris|the user) (?:like to|want to|be willing to|"
    r"be interested in|be able to|interested in|willing to)\s+(?:join|participat\w*|serve|take part|"
    r"be part|chair|lead)\b",
    re.I)
_DECLINE = re.compile(r"\b(declin\w*|turn (it|this|them) down|not able to|unable to|can(no|')t)\b", re.I)


def autonomous_run(run_id: str) -> bool:
    """A scheduled lane's run (run-agent.sh labels it `cron-<agent>-<ts>`):
    no owner asked for its drafts in that turn."""
    return str(run_id or "").startswith(CRON_PREFIX)


def proactive_run(run_id: str) -> bool:
    """A turn of the proactive scheduler (the bot labels it
    `proactive-<id>`): it runs on its own, on a scheduling request no one
    typed. Rule 1 holds for it at the last step (cron_refusal); its
    meeting replies are the scheduling rules' to judge, so the other
    rules do not."""
    return str(run_id or "").startswith(PROACTIVE_PREFIX)


def gated_run(run_id: str) -> bool:
    """A run cron_refusal may refuse: a scheduled lane's or the proactive
    scheduler's (no owner typed its request)."""
    return autonomous_run(run_id) or proactive_run(run_id)


def _meeting(scheduling: str, state: str) -> bool:
    return str(scheduling or "none").strip().lower() not in ("", "none") or state == "scheduling"


def _keep_gate():
    try:
        import keep_gate
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import keep_gate
    return keep_gate


def meeting_row(row: dict) -> bool:
    """A ledger row about placing a meeting: a row of a type that matches
    the calendar (ledger.CALENDAR_MATCH_TYPES), a sched- row, or a thread
    whose record is a meeting request."""
    try:
        import ledger as _ledger
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ledger as _ledger
    brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else {}
    return (_ledger.canonical_type(row.get("type")) in _ledger.CALENDAR_MATCH_TYPES
            or str(row.get("id") or "").startswith("sched-")
            or _meeting(str(brief.get("scheduling") or "none"), str(brief.get("state") or "")))


def _inside(addr: str) -> bool:
    try:
        import institution
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import institution
    try:
        return institution.is_internal(addr)
    except Exception:
        return False


def unasked_category(item: dict, sender: str = "") -> tuple[str, str]:
    """(sender, kind) of a reply for rule 7: the sender `inside` or
    `outside` the owner's institution (`unknown` with no address), and
    `meeting` when the thread record, the row's kind or its id says it
    places a meeting, else `reply`. Reads a remote briefing candidate
    (from, state, scheduling, brief, type) or a ledger row (from_email,
    thread_brief, type, id); `sender` overrides the item's address."""
    item = item if isinstance(item, dict) else {}
    addr = str(sender or item.get("from") or item.get("from_email") or "").strip().lower()
    who = ("inside" if _inside(addr) else "outside") if "@" in addr else "unknown"
    brief = item.get("brief") if isinstance(item.get("brief"), dict) else \
        item.get("thread_brief") if isinstance(item.get("thread_brief"), dict) else {}
    meeting = (_meeting(str(item.get("scheduling") or "none"), str(item.get("state") or ""))
               or meeting_row({"type": item.get("type"), "id": item.get("id") or item.get("ledger_id") or "",
                               "thread_brief": brief}))
    return who, "meeting" if meeting else "reply"


def unasked_held(item: dict, sender: str = "") -> bool:
    """Rule 7: a reply in this category waits for the owner's Draft it."""
    return unasked_category(item, sender) in UNASKED_HELD


def unasked_picks(rates: dict) -> set:
    """The categories the thresholds hold, from {category: (dropped,
    settled)}: more than UNASKED_DROP_OVER dropped over UNASKED_MIN_SETTLED
    settled at least. draft_outcomes.py sets this beside UNASKED_HELD."""
    return {cat for cat, (dropped, settled) in rates.items()
            if settled >= UNASKED_MIN_SETTLED and dropped > UNASKED_DROP_OVER * settled}


def _brief_states(brief: dict | None) -> list[str]:
    """The states of the other side's messages since the owner last wrote
    in the thread, and the thread's own."""
    if not isinstance(brief, dict):
        return []
    out = [str(brief.get("state") or "")]
    for m in brief.get("messages") or []:
        if not isinstance(m, dict):
            continue
        if m.get("own"):
            out = [str(brief.get("state") or "")]
        else:
            out.append(str(m.get("state") or ""))
    return out


def owner_choice(ask: str, state: str = "", scheduling: str = "none", brief: dict | None = None) -> bool:
    """The answer the thread wants is the owner's choice: the record says
    `decide` (the thread's, or a message's since he last wrote), or the
    ask is yes or no, whether, accept or decline, or an invitation to join
    something. Never for a meeting request (the thread's `scheduling` or
    `scheduling` state): placing a meeting is the scheduling lane's."""
    # A meeting request is the scheduling lane's, whatever its words:
    # "decide on a time", "yes or no for Tuesday" are the solver's.
    if _meeting(scheduling, state):
        return False
    if state == "decide" or "decide" in _brief_states(brief):
        return True
    asks = " ".join(x for x in [ask or "", str((brief or {}).get("ask") or "")] if x)
    return bool(_YES_NO.search(asks) or _DECIDE.search(asks) or _CHOICE.search(asks)
                or _INVITED.search(asks))


def answers_invitation(text: str) -> str:
    """'accepts' or 'declines' when the reply says yes or no to an
    invitation (to join, take part, serve, attend), else ''."""
    m = _ANSWER.search(str(text or "")) or _ANSWER_INVITE.search(str(text or ""))
    if not m:
        return ""
    return "declines" if _DECLINE.search(m.group(0)) or re.match(
        r"(?i)no\b|unfortunately|regret|sorry|won'?t|will not|have to pass|must pass", m.group(0)) \
        else "accepts"


def recipients(item: dict, own=()) -> int | None:
    """How many people a reply-all to the item reaches besides the owner:
    its sender, To and Cc. None when the item does not say."""
    to, cc = item.get("to"), item.get("cc")
    if not isinstance(to, list) and not isinstance(cc, list):
        return None
    mine = {str(a).lower() for a in own if a}
    people = {str(a).strip().lower() for a in [item.get("from")] + list(to or []) + list(cc or [])
              if a and str(a).strip()}
    return len(people - mine)


def _day(at: str) -> str:
    try:
        d = date.fromisoformat(str(at or "")[:10])
    except ValueError:
        return ""
    return f"{d:%b} {d.day}"


def no_reply_said(owner_said) -> dict | None:
    """The newest of the owner's decisions on the thread that says no
    reply goes out, or None."""
    return next((d for d in owner_said or () if isinstance(d, dict) and d.get("no_reply")), None)


def quiet_line(said: dict) -> str:
    """The one quiet question on a thread the owner said gets no reply:
    "They asked again. On Nov 14 you said no reply. Still no reply?"."""
    when = _day((said or {}).get("at") or (said or {}).get("ts"))
    return f"They asked again. {'On ' + when + ' you' if when else 'Earlier you'} said no reply. Still no reply?"


def _ic():
    try:
        import item_context
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import item_context
    return item_context


def no_reply_refusal(said: dict) -> str:
    """The refusal for a reply on a thread the owner said gets none: his
    words when they are his, else what he did, never code's words as his."""
    ic = _ic()
    when = _day(said.get("at") or said.get("ts"))
    words = ic.his_words(said)
    if words:
        return (f"the owner said no reply on this thread{' on ' + when if when else ''} "
                f"(\"{_clip(words, 100)}\")")
    return f"the owner {ic.describe(said)}{' on ' + when if when else ''}: no reply goes out"


def _clip(text, cap: int) -> str:
    t = " ".join(str(text or "").split()).replace("—", ", ").replace("*", "").replace("`", "")
    if len(t) <= cap:
        return t
    cut = t[:cap - 1]
    return (cut[:cut.rfind(" ")] if " " in cut else cut).rstrip(" ,;:") + "…"


def yes_no(ask: str) -> bool:
    return bool(re.search(r"\byes['\"’”]?\s*(?:or|/)\s*['\"‘“]?no\b", ask or "", re.I))


def check(item: dict, says: str = "", *, own=(), unasked: bool = False) -> dict | None:
    """None when a scheduled lane may draft the reply `says` for `item` (a
    remote briefing candidate: title, ask, state, scheduling, brief,
    owner_said, kind, to/cc, keep_level, from). Else the decision for the
    owner: {"rule", "why" (a few words), "line" (the question, one line),
    "choices" (answers for buttons, maybe none)}. The line never carries
    the answer a model proposed: the answer is his to give. `unasked`: no
    one asked for this draft (a scheduled lane's run), so rule 7 applies
    too; its result carries "offer": the thread waits for his Draft it,
    with no question."""
    title = _clip(item.get("title") or "this thread", 90)
    ask = str(item.get("ask") or "")
    if letters.is_letter_request(item):
        return {"rule": "letter", "why": LETTER_WHY, "line": LETTER_LINE, "choices": []}
    if cases.is_case_request(item):
        return {"rule": "case", "why": CASE_WHY, "line": CASE_LINE, "choices": []}
    if mail_completion.non_email_work(item):
        return {"rule": "non_email", "why": "the request needs work, not an email reply",
                "line": ask or "Complete the requested work; keep it open until it is delivered.",
                "choices": []}
    brief = item.get("brief") if isinstance(item.get("brief"), dict) else None
    if brief is None and isinstance(item.get("thread"), list):
        # A reply-queue entry: its last messages, each with its state.
        brief = {"messages": item["thread"]}
    said = no_reply_said(item.get("owner_said"))
    if said:
        return {"rule": "no_reply", "why": "you said no reply earlier", "choices": [],
                "line": quiet_line(said)}
    question = f"They ask: {_clip(ask, 140)}" if ask else f"Your answer on {title}"
    if item.get("keep_level") == "local":
        # Rule 5: no scheduled run drafts on a thread kept on the machine.
        return {"rule": "kept", "why": "kept on your own model", "choices": [],
                "line": f"Reply needs you (kept on your own model): {question}"}
    there = item.get("elsewhere")
    if unasked and isinstance(there, dict) and there.get("conversation_ids"):
        # Rule 8: he wrote to them since, in another thread.
        return {"rule": "elsewhere", "why": ELSEWHERE_WHY, "line": ELSEWHERE_LINE, "choices": [],
                "offer": True}
    picks = ["Yes", "No"] if yes_no(ask) else []
    state, scheduling = str(item.get("state") or ""), str(item.get("scheduling") or "none")
    if owner_choice(ask, state, scheduling, brief):
        return {"rule": "owner_choice", "why": "the answer is your decision", "line": question,
                "choices": picks}
    answer = "" if _meeting(scheduling, state) else answers_invitation(says)
    if answer:
        return {"rule": "invitation", "why": f"it {answer} an invitation", "line": question,
                "choices": picks}
    n = recipients(item, own)
    if n is not None and n >= MANY_RECIPIENTS:
        return {"rule": "many", "why": f"a reply to all {n} people on it", "line": question,
                "choices": picks}
    if unasked and unasked_held(item):
        return {"rule": "unasked", "why": UNASKED_WHY, "line": UNASKED_LINE, "choices": [],
                "offer": True}
    return None


# ── the last step: create-reply in a scheduled lane ───────────────────

def cron_refusal(*, run_id: str, conversation_id: str = "", ledger_ids=(), body: str = "",
                 recipient_count: int | None = None, decisions=None, rows=None,
                 keep_records=None, local_writer: bool | None = None, sender: str = "") -> str:
    """'' when a scheduled lane may make this reply draft, else why not, in
    plain words. `rows` (the ledger rows the draft names, as
    ledger.get_entry gives them) and `decisions` (the owner's on the
    conversation and on those rows' conversations) are read from the
    ledger when not given; `keep_records` stands in for the mail's
    records in the keep check (keep_gate.levels). `local_writer` says the
    body is the local writer's (the remote briefing sets
    keep_gate.LOCAL_WRITER_ENV for its own create-reply; read from the
    environment when not given). `sender` is the address of the message
    answered (rule 7), else the first row's sender. A chat turn's run is
    never refused here; a proactive scheduler's run (proactive_run) only by
    rule 1."""
    proactive = proactive_run(run_id)
    if not autonomous_run(run_id) and not proactive:
        return ""
    if decisions is None or rows is None:
        try:
            import ledger as _ledger
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import ledger as _ledger
        if rows is None:
            rows = []
            for lid in ledger_ids or ():
                try:
                    row = _ledger.get_entry(lid)
                except Exception:
                    row = None
                if row:
                    rows.append(row)
        if decisions is None:
            # The owner's word on the thread and on each row's item, live
            # (item_context): never a row's copy, so a word he reopened
            # holds nothing.
            things = [conversation_id] if conversation_id else []
            things += [r for r in rows if isinstance(r, dict)]
            try:
                found = _ic().words_for(things, lane="draft_gate")
            except Exception:
                found = [[d for d in r.get("owner_said") or [] if isinstance(d, dict)]
                         for r in rows if isinstance(r, dict)]
            decisions = [d for got in found for d in got]
    said = no_reply_said(decisions)
    if proactive:
        return no_reply_refusal(said) if said else ""
    if any(letters.is_letter_request(r) for r in rows or ()):
        return LETTER_REFUSAL
    if any(cases.is_case_request(r) for r in rows or ()):
        return CASE_REFUSAL
    thread = _case_thread(conversation_id)
    if thread:
        return LETTER_REFUSAL if thread == "letter" else CASE_REFUSAL
    if any(mail_completion.non_email_work(r) for r in rows or ()):
        return "this request requires completing and delivering work, not an email reply"
    if said:
        return no_reply_refusal(said)
    # Rule 5 (keep_gate, failing closed): no scheduled lane drafts on a
    # thread kept on the machine; on a `facts` thread only the local
    # writer's body goes, never a hosted model's.
    kg = _keep_gate()
    if local_writer is None:
        local_writer = os.environ.get(kg.LOCAL_WRITER_ENV) == "local"
    kept = kg.refusal(rows or (), conversation_id=conversation_id, records=keep_records,
                      local_writer=local_writer)
    if kept:
        return kept
    meeting = False
    for row in rows or ():
        brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else None
        if meeting_row(row):
            meeting = True
            continue
        if brief and owner_choice(str(brief.get("ask") or ""), str(brief.get("state") or ""),
                                  str(brief.get("scheduling") or "none"), brief):
            return "the answer is the owner's decision"
    answer = "" if meeting else answers_invitation(body)
    if answer:
        return f"the reply {answer} an invitation"
    if recipient_count is not None and recipient_count >= MANY_RECIPIENTS:
        return f"a reply to all {recipient_count} people on the thread"
    if any(_elsewhere(r) for r in rows or ()):
        return ELSEWHERE_REFUSAL
    # Rule 7: a draft that names no row has no known kind (a meeting or a
    # reply), and it goes on as before.
    first = next((r for r in rows or () if isinstance(r, dict)), None)
    if first and not meeting and unasked_held(first, sender):
        return UNASKED_REFUSAL
    return ""


def _elsewhere(row) -> bool:
    """The row's `elsewhere` record still holds (ledger.elsewhere)."""
    if not isinstance(row, dict):
        return False
    try:
        import ledger as _ledger
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ledger as _ledger
    return bool(_ledger.elsewhere(row))


def hint_for(why: str) -> str:
    """What a scheduled run does with a refusal of cron_refusal: record a
    rule 7 or rule 8 thread as offered, any other as the owner's decision."""
    return OFFER_HINT if why in (UNASKED_REFUSAL, ELSEWHERE_REFUSAL) else NEEDS_OWNER_HINT


def _case_thread(conversation_id: str) -> str:
    """The kind of the open work case on this conversation (cases.py), or
    "". "" when the ledger cannot be read: the rows the draft names still
    decide."""
    if not conversation_id:
        return ""
    try:
        conn = cases.connect()
    except Exception:
        return ""
    try:
        c = cases.case_for_conversation(conn, conversation_id)
        return c["kind"] if c else ""
    except Exception:
        return ""
    finally:
        conn.close()


def _letter_thread(conversation_id: str) -> bool:
    """The conversation holds an open letter row (letters.py)."""
    return _case_thread(conversation_id) == "letter"


NEEDS_OWNER_HINT = ("A scheduled run may not draft this reply. Record the question for the owner "
                    "instead: ledger.py note-reply --id <row> --outcome decision --note \"<the "
                    "question, one line>\" (with --choice for two or three short answers). Do not "
                    "retry; --force does not apply here.")
OFFER_HINT = ("A scheduled run does not draft this reply: it waits for the owner's Draft it. Record "
              "it instead: ledger.py note-reply --id <row> --outcome offered. The Replies card and "
              "Home show it with Draft it. Do not write it as a question for him. Do not retry; "
              "--force does not apply here.")
