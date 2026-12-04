#!/usr/bin/env python3
"""Whose move it is on a thread a new message reopened.

A reply row closes, then more mail comes on its thread and intake opens
it again (closure.note_renew). Often that mail asks the owner nothing: a
thank-you, a status note, other people talking. An assistant who reads
the thread sees whose move it is; a rule that reads only "is there a
question in the last message" does not, because a message that answers
the owner's own question, or picks one of the times he offered, hands the
move back to him without asking anything.

read() gives the thread's full text to the local model (remote_llm), on
this machine, so kept mail is read like any other, and asks in this
order: what the owner's own last message did, what the messages after it
do, then whether anything falls to him. The answer is the row's `move`
(metadata): {"verdict": asks | no_ask | unsure, "owner_last_act",
"since_then", "asof" (the latest message read), "at"}. The hourly
closure_scrubber reads a reopened row's thread once it has been quiet
QUIET_H hours, once per latest message, and a "no_ask" is the closure
signal `llm:whose-move`.

On 86 reopened rows of one mailbox that stayed quiet two days, "no_ask"
was right for 36 the owner never wrote in again and wrong for 6 he
answered later; a hosted model given the same prompt found a subset (27
and 2). The plain question "does the last message ask him something"
was wrong about one time in four.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

SIGNAL = "llm:whose-move"
# The thread's latest message is this old before the row's thread is read:
# half of the owner's answers to a reopening message come within a day.
QUIET_H = 48
LAST = 8
MSG_CHARS = 6000
TIMEOUT_S = 180
VERDICTS = ("asks", "no_ask", "unsure")
# The two readings a "no_ask" needs, as the prompt has it: his last act
# left nothing hanging, and the later mail puts nothing to him. The text
# is untrusted mail, so code holds the model to its own steps.
NO_ASK_AFTER = frozenset({"answered_or_informed", "none"})
NO_ASK_SINCE = frozenset({"thanks_or_acknowledges", "status_or_fyi", "talks_to_others"})

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "owner_last_act": {"type": "string", "enum": [
            "asked_question", "requested_something", "promised_action", "offered_times",
            "answered_or_informed", "none"]},
        "since_then": {"type": "string", "enum": [
            "asks_him", "answers_his_question", "delivers_what_he_requested",
            "picks_or_discusses_time", "thanks_or_acknowledges", "status_or_fyi",
            "talks_to_others"]},
        "verdict": {"type": "string", "enum": list(VERDICTS)},
    },
    "required": ["owner_last_act", "since_then", "verdict"],
}

PROMPT = """You read one email thread, oldest message first. The owner of the mailbox is {owner}. His part in this thread looked finished, then more mail came. Two days have passed and he has not written again. Decide whether anything now falls to him.

Work in this order.

1. owner_last_act: what his own last message in the thread did. "asked_question" (he asked something and waits on the answer), "requested_something" (he asked for a file, details, input), "promised_action" (he said he would send, schedule, invite, check, update or follow up), "offered_times" (he proposed times or a meeting), "answered_or_informed" (he answered or told them something, with nothing left hanging), "none" (he wrote nothing in the thread).

2. since_then: what the messages after his last one mainly do. "asks_him" (a question, a request, a decision or work put to him, or to a group he must answer for), "answers_his_question" (gives him the answer or the input he asked for), "delivers_what_he_requested", "picks_or_discusses_time" (accepts, declines or counters a time; anything about when or where to meet), "thanks_or_acknowledges", "status_or_fyi" (a report or notice that needs nothing from him), "talks_to_others" (the discussion goes on among other people and puts nothing to him).

3. verdict:
- "asks" when something falls to him. A question or request to him does. So does an answer to a question he asked, input he requested, or a file sent for his review: he asked for it because he means to act on it. So does any move on a time or a meeting when he is the one who sends the invitation or said he would. So does a promise of his that is still open: nothing in the thread shows he kept it.
- "no_ask" only when nothing falls to him: thanks, an acknowledgement, a confirmation that closes the matter with no detail left open, a status report or notice after he had answered, or other people talking among themselves. His last act must have left nothing hanging.
- "unsure" when you cannot tell. Prefer "unsure" to a guess.

Answer with one JSON object and nothing else: {{"owner_last_act": "...", "since_then": "...", "verdict": "asks" | "no_ask" | "unsure"}}."""


def _owner() -> str:
    """The owner as the prompt names him: his name and addresses."""
    try:
        import mail_privacy
        import resident_io
        prof = json.loads(resident_io.read_text(
            mail_privacy.EA_DIR / "config" / "user-profile.json") or "{}")
        who = [str(prof.get("name") or "").strip()] + sorted(mail_privacy._user_addresses())
    except Exception:
        who = []
    return ", ".join(w for w in who if w) or "the person whose mailbox this is"


def _when(msg: dict) -> str:
    return str(msg.get("receivedDateTime") or msg.get("sentDateTime") or "")


def read(graph, conversation_id: str, *, chat=None, fetch=None, now: datetime | None = None,
         upto: str = "") -> dict | None:
    """The move on this thread from its last LAST messages (those no later
    than `upto`, when given), or None when the thread or the model cannot
    be read. `fetch` (conversation id -> messages with bodies, oldest
    first) and `chat` (remote_llm.chat_json) stand in for Graph and the
    model in tests."""
    try:
        if fetch is None:
            import mail_tuning
            msgs = mail_tuning.conversation(graph, conversation_id)
        else:
            msgs = fetch(conversation_id)
    except Exception:
        return None
    msgs = [m for m in msgs or [] if not upto or _when(m) <= upto]
    if not msgs:
        return None
    msgs = msgs[-LAST:]
    try:
        import mail_ask
        email, _cut = mail_ask.compose(
            msgs, [mail_ask.message_text(m, whole=False)[:MSG_CHARS] for m in msgs])
        if chat is None:
            import remote_llm
            chat = remote_llm.chat_json
        obj, _meta = chat([{"role": "system", "content": PROMPT.format(owner=_owner())},
                           {"role": "user", "content": email}],
                          purpose="whose-move", schema=SCHEMA, schema_name="whose_move",
                          max_tokens=300, timeout=TIMEOUT_S)
    except Exception:
        return None
    if not isinstance(obj, dict) or obj.get("verdict") not in VERDICTS:
        return None
    last, since = str(obj.get("owner_last_act") or ""), str(obj.get("since_then") or "")
    props = SCHEMA["properties"]
    if last not in props["owner_last_act"]["enum"] or since not in props["since_then"]["enum"]:
        return None
    verdict = obj["verdict"]
    if verdict == "no_ask" and not (last in NO_ASK_AFTER and since in NO_ASK_SINCE):
        verdict = "unsure"
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"verdict": verdict, "owner_last_act": last, "since_then": since,
            "asof": _when(msgs[-1]), "at": stamp}


def reader(graph):
    """conversation id -> read(), for the scrubber's live pass; None with
    no Graph."""
    if graph is None:
        return None
    return lambda conversation_id: read(graph, conversation_id)
