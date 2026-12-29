#!/usr/bin/env python3
"""Email writer: the remote model writes an email body for a Claude lane,
in place of the `email-author` subagent (docs/remote-llm.md).

    email_writer.py write --to <addr> --brief-file <path> --out <path>
                          [--conversation-id <id>] [--draft-id <id>]
                          [--message-id <id>] [--ledger-id <row>]...
                          [--subject <s>] [--cc <a,b>] [--sender-only]
                          [--provider outlook|gmail]

The brief is what the caller would give the subagent: the recipient, the
request, what the reply must say. The remote model gets the subagent's
context (draft_ab.remote_messages: its instructions, the style profile of
`--to`, the voice guide, the brief and the text of any resident file the
brief names), the thread's last messages read from the mailbox (with
--conversation-id, quoted history cut) and the current draft (with
--draft-id, for a revision). Its answer goes through the A/B's
post-processing: notes to the caller split off, dashes fixed, and an
empty answer or a `NEED:` refused. For a contact with mail kept from
hosted models, the profile is the owner's whole one, that mail's samples
included (writer_profile); every hosted lane's `get` leaves them out.

With the `voice_examples` switch on, the instructions also carry a few
of the user's own sent emails closest to the brief (sent_index.py: same
recipient first, then anyone; never mail the EA wrote, never this
conversation), with what they do counted, and the style profile keeps
its numbers but not its own samples. The record lists the examples by
id, date and score.

The `writer_sampling` switch (`warm`, `hot`) replaces greedy decoding on
the draft call with a sampling preset (SAMPLING); the record names it.

The instructions also carry the owner's standing drafting rules (the
`drafting` scope and `*` of the preference store, preferences.render_rules):
his own words, the way the hosted lanes get them as a `## User rules`
block, with no calibration notes and no privacy rule, at most RULES_CHARS.
The record counts their characters.

A brief can carry a `KNOW:` part (facts and limits that keep the email
accurate) beside `SAY:` (what it says). A body that restates a KNOW line
gets one revision call, and a sentence that survives it is cut; the
record notes `know_leaks` and `know_fix`.

What the owner already said to them elsewhere (already_said). A row a
`--ledger-id` names may carry an `elsewhere` record: after their message
the owner wrote to its people in another thread (ledger.wrote_elsewhere,
from his Sent Items). The writer reads his own messages in those threads
after the record's time (one thread read each, at most
ledger.ELSEWHERE_CONVS in all), keeps the ones that went to the people of
this draft (its recipients and those who wrote in its thread, read here),
and puts them in the request as what he already said, to be said none of
it again. A body that restates one of their sentences goes through the
KNOW revision above (`said_leaks`). A body that goes back to a hosted lane
(Route) gets only the messages a keep decision leaves at full; the route
itself does not change. The record counts what was read
(`elsewhere_read`, `elsewhere_kept_out`). A row with no such record reads
no more mail.

Run as ea-bot, the CLI forwards through mail_mediation to the owner-side
mediator, which re-runs it as the owner, so the endpoint key and the mailbox
token stay owner-side. --brief-file is an input the mediator stages by
copy and --out an output it delivers back into ea-bot's allowed roots;
both are read and written here only as files this user owns.

Switch: `"drafting": "remote"` in remote-llm.json. Any other value turns
the writer off, and so does a process that is not the owner's (remote_llm
reads its config only there): the resident on an install without mail
mediation runs this CLI itself and always gets the writer-off fallback,
before the brief is read.

stdout is one JSON object:
    {"status": "ok", "writer": "remote", "out": <path>, "words": n,
     "notes": "<notes to the caller, or ''>", "body": "<the body>"}   exit 0
    {"status": "fallback", "reason": "...", "need": "<question>"}     exit 4
The body is in --out, ready for --body-file; `body` is there for the
caller to check facts against. A fallback (writer off, `NEED:`, empty,
late, endpoint error) means: write the body with the email-author subagent
as before, or by docs/ea/drafting-voice.md where there is none; `need` is present only for a `NEED:`. A bad argument is
{"status": "error", ...} on stderr with exit 2. Exit 3 is not this
script's: mail_mediation's shim exits 3 when the owner-side mediator does
not answer in time, and the caller treats it as a fallback too.

Where the body goes (the CLI; Route). The writer reads kept mail in full,
so its body can restate what that mail said. It goes back to the lane, as
above, only when that lane may read the thread at full: the mail gate does
not change reads (remote_llm.enforcing), or the thread, the draft and
every recipient read `full` (the one keep decision, draft_capture.keep_level:
mail_privacy.row_decision through style_profiles._Keep, each recipient's
level included), or the run is a chat turn the owner started
(item_context.owner_run) while his `chat_reads` setting is `full`. In
every other case the body never leaves the owner side: the writer makes
the draft itself with the lane's own draft verb (mail_actions.py run here,
so the Send card, the capture in the owner-private kept store, the draft
journal with the rows `--ledger-id` names, the fingerprint, the reply-all
and scheduled-lane rules hold as for a lane's call), nothing is written to
--out, and the lane gets only:
    {"status": "ok", "writer": "remote", "draft_created": true,
     "draft_id": <id>, "provider": <p>, "kept": true, "ledger_ids": [...],
     "line": "<what to post>", "next": "<what to do>"}               exit 0
The target is --draft-id (a revision: update-draft), --message-id or the
newest message of --conversation-id (create-reply), or --subject (a new
email: create-draft); with none of them the run stops before the model is
called (exit 2, the message says which to add). A draft verb that refuses
(the owner edited the draft, a scheduled lane's rule, the owner sent the
last message) answers "draft_created": false with its reason and `next`,
exit 0; one that fails is a fallback (exit 4). In such a run `notes` are
left out, `need` is a fixed line and every fallback reason is fixed words:
the local model wrote them from the kept text. `line` names people and the
subject only as far as the level lets a hosted reader see them
(keep_gate.kept_line). A body that goes back to a hosted lane is written
without kept style samples and without the owner's emails that a keep
decision keeps. In the open case the new options change nothing.

Store: <private_dir>/remote-llm/draft-writer.jsonl, one record per call
that reaches the writer. With the work record on (item_work.py), the
calls carry the thread as their item and code's verdict on the body is
recorded beside them. Each brief sent to the endpoint is also recorded
in the owner-private outbound log (outbound_log.py: size, hash, first 200
characters, size of the whole request), which the daily outbound review
counts. `recent_bodies(since)` reads the bodies back, so
the bot can match a draft to the writer output it holds.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def drop_stale_out(path: str) -> bool:
    """Remove the file at `path` when it is a regular file of this user's
    (never a link), so a body from an earlier run never stands in for this
    one's. True when one was removed. Never raises."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
            return False
        os.unlink(path)
        return True
    except (OSError, TypeError, ValueError):
        return False


def _out_arg(argv: list[str]) -> str:
    for i, a in enumerate(argv):
        if a == "--out" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--out="):
            return a[len("--out="):]
    return ""


if __name__ == "__main__":
    import id_handles as _id_handles
    sys.argv[1:] = _id_handles.resolve_argv(sys.argv[1:])
    from mail_mediation import forward_or_none, should_mediate
    if should_mediate():
        # The resident's side: the --out file of an earlier run goes first.
        # The owner side writes a new one only when the body may come back
        # (the module's doc: Where the body goes).
        drop_stale_out(_out_arg(sys.argv[1:]))
    # A draft the writer made gets the run's short handle beside its id;
    # every other answer prints as the owner side wrote it.
    forward_or_none("email_writer", sys.argv[1:],
                    transform=lambda t: _id_handles.annotate_output(t) if '"draft_id"' in t else t)
    # The thread read runs for the owner unless its caller set the lane.
    import retry_policy as _retry_policy
    _retry_policy.set_graph_lane(_retry_policy.INTERACTIVE, only_if_unset=True)

import draft_ab  # noqa: E402
import item_work  # noqa: E402
import outbound_log  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm  # noqa: E402

STORE = "draft-writer.jsonl"
PURPOSE = "draft-writer"
BRIEF_CHARS = 40_000
THREAD_CHARS = 12_000
MESSAGE_CHARS = 4_000
# The owner's messages in other threads (already_said), in all.
SAID_CHARS = 6_000
# The rows of a run whose `elsewhere` records are read, at most.
SAID_ROWS = 5
DRAFT_CHARS = 8_000
RULES_CHARS = 3_000
REMOTE_TIMEOUT_S = 90
# The whole run, the style-profile read and the mailbox reads included,
# ends inside the mediator's 120-second limit on a child, so a late
# answer still reaches the caller as a fallback.
BUDGET_S = 105
# A run that makes the draft itself (Route) keeps this much of the budget
# for the draft verb, and the verb ends by EXTRA_S after the budget: still
# inside the mediator's limit.
DRAFT_STEP_S = 25
EXTRA_S = 10
EXIT_FALLBACK = 4
EXIT_ARG = 2
_ADDR = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


class ArgError(Exception):
    """A request the writer cannot take as given."""


class _Late(BaseException):
    """The run reached its time budget. A BaseException, so no handler on
    the way up mistakes it for an ordinary failure and carries on."""


@contextmanager
def _budget(seconds: float):
    """Raise _Late in the main thread once `seconds` have passed."""
    if (seconds <= 0 or not hasattr(signal, "SIGALRM")
            or threading.current_thread() is not threading.main_thread()):
        yield
        return

    def _late(signum, frame):
        raise _Late()

    old = signal.signal(signal.SIGALRM, _late)
    signal.alarm(max(1, int(seconds)))
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(value) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ── the inputs ────────────────────────────────────────────────────────

def recipient(addr: str) -> str:
    """`--to` as the address the style profile is read for."""
    a = (addr or "").strip().lower()
    if not _ADDR.fullmatch(a):
        raise ArgError(f"--to {addr!r} is not an email address")
    return a


def read_brief(path: str) -> str:
    """The brief, cut to BRIEF_CHARS. The file must be one this user owns
    in a directory this user owns, as the mediator's staged copy is; a
    path in the resident's space is refused, never followed."""
    try:
        raw = owner_trust.read_owner_file(path, allow_private_group=True)
    except FileNotFoundError:
        raise ArgError(f"--brief-file {path!r} does not exist") from None
    except (owner_trust.OwnerTrustError, OSError) as e:
        raise ArgError(f"--brief-file is not readable as this user's own file: {e}") from None
    brief = raw.decode("utf-8", errors="replace")[:BRIEF_CHARS]
    if not brief.strip():
        raise ArgError("--brief-file is empty")
    return brief


def _who(ea: dict | None) -> str:
    name = ((ea or {}).get("name") or "").strip()
    addr = ((ea or {}).get("address") or "").strip()
    if name and addr and name.lower() != addr.lower():
        return f"{name} <{addr}>"
    return addr or name


def _people(msg: dict, key: str) -> str:
    return ", ".join(w for w in (_who(r.get("emailAddress")) for r in msg.get(key) or []) if w)


def _header(msg: dict) -> str:
    when = (msg.get("receivedDateTime") or msg.get("sentDateTime") or "")[:16].replace("T", " ")
    parts = [f"From: {_who((msg.get('from') or {}).get('emailAddress'))}"]
    for label, key in (("To", "toRecipients"), ("Cc", "ccRecipients")):
        people = _people(msg, key)
        if people:
            parts.append(f"{label}: {people}")
    return f"--- {when} | " + " | ".join(parts) + " ---"


def thread_text(conversation_id: str, *, graph, msgs: list | None = None) -> tuple[str, int]:
    """(text, messages shown): the thread's last messages, oldest first,
    each cut to its own words and to MESSAGE_CHARS, about THREAD_CHARS
    in all. The newest message always shows. `msgs` is the thread as
    already read (graph.get_conversation_messages)."""
    if msgs is None:
        msgs, _ = graph.get_conversation_messages(conversation_id)
    blocks, total = [], 0
    for m in reversed(msgs or []):
        own = draft_ab.own_text(m)
        if not own:
            continue
        block = f"{_header(m)}\n{own[:MESSAGE_CHARS]}"
        if blocks and total + len(block) > THREAD_CHARS:
            break
        blocks.append(block)
        total += len(block)
    return "\n\n".join(reversed(blocks)), len(blocks)


def draft_message(draft_id: str, *, graph) -> dict:
    """The current draft as the mailbox gives it. For a draft the owner
    edited in its Send card, this read of his text is what lets a chat turn
    he started revise it (draft_owner.note_read)."""
    msg = graph.get_message_full(draft_id) or {}
    try:
        import draft_owner
        draft_owner.note_read(draft_id)
    except Exception as e:
        print(f"email_writer: the read of the draft was not noted: {type(e).__name__}", file=sys.stderr)
    return msg


def draft_text(draft_id: str, *, graph) -> tuple[str, str]:
    """(the current draft's own words, its conversation id); draft_message."""
    msg = draft_message(draft_id, graph=graph)
    return draft_ab.own_text(msg)[:DRAFT_CHARS], msg.get("conversationId") or ""


def _addr_set(msg: dict, fields=("toRecipients", "ccRecipients", "bccRecipients")) -> set[str]:
    return {str(((r or {}).get("emailAddress") or {}).get("address") or "").strip().lower()
            for f in fields for r in msg.get(f) or [] if isinstance(r, dict)} - {""}


def _sender(msg: dict) -> str:
    return str((((msg or {}).get("from") or {}).get("emailAddress") or {}).get("address") or "").strip().lower()


def elsewhere_threads(ledger_ids, *, own_conversation: str = "") -> dict[str, str]:
    """{conversation id: the time after which the owner's messages there
    are new} from the `elsewhere` records (ledger.elsewhere) of the rows
    `ledger_ids` names: at most SAID_ROWS rows and ledger.ELSEWHERE_CONVS
    threads, newest first, never the draft's own thread. The rows are
    resident state: an id that is not a plain mail id
    (mail_mediation.is_plain_id) is dropped before any read. {} when no
    row carries a record or the ledger cannot be read."""
    try:
        import ledger
        import mail_mediation
    except ModuleNotFoundError:  # imported as preprocessor.email_writer
        from preprocessor import ledger, mail_mediation
    found: dict[str, tuple[str, str]] = {}
    for lid in list(dict.fromkeys(ledger_ids or ()))[:SAID_ROWS]:
        try:
            row = ledger.get_entry(lid)
        except Exception:
            row = None
        rec = ledger.elsewhere(row) if isinstance(row, dict) else None
        last = (rec or {}).get("last") if isinstance((rec or {}).get("last"), dict) else {}
        for conv in (rec or {}).get("conversation_ids") or []:
            if not isinstance(conv, str) or conv == own_conversation \
                    or not mail_mediation.is_plain_id(conv):
                continue
            asof, newest = str(rec.get("asof") or ""), str(last.get(conv) or rec.get("at") or "")
            before = found.get(conv)
            # Two rows on one thread: the earlier ask, so no message of his
            # after either ask is left out.
            found[conv] = (min(asof, before[0]) if before else asof, max(newest, before[1] if before else ""))
    newest_first = sorted(found.items(), key=lambda kv: kv[1][1], reverse=True)
    return {c: v[0] for c, v in newest_first[:ledger.ELSEWHERE_CONVS]}


def already_said(threads: dict[str, str], *, graph, people: set[str], owner: set[str],
                 rec: dict, keep=None) -> tuple[str, list[str]]:
    """(the text of the owner's messages in `threads` ({conversation id:
    the time after which they count}, elsewhere_threads) that went to one
    of `people`, oldest first, about SAID_CHARS in all; their sentences
    that count as points he made, said_lines). One thread read each.
    `keep(msg)` says whether a message may be shown (Route.open_message
    for a body that goes back to a hosted lane); a message it refuses is
    counted in `elsewhere_kept_out`, never shown. `elsewhere_read` counts
    the messages shown; a thread that cannot be read is counted in
    `elsewhere_errors` and the rest go on."""
    if not threads or not people or not owner:
        return "", []
    picked, kept_out, errors = [], 0, 0
    for conv, asof in threads.items():
        after = _when(asof)
        try:
            msgs, _ = graph.get_conversation_messages(conv)
        except Exception:
            errors += 1
            continue
        for m in msgs or []:
            if not isinstance(m, dict) or m.get("isDraft") or _sender(m) not in owner:
                continue
            at = _when(m.get("sentDateTime") or m.get("receivedDateTime"))
            if at is None or (after is not None and at <= after) or not (_addr_set(m) & people):
                continue
            if keep is not None and not keep(m):
                kept_out += 1
                continue
            own = draft_ab.own_text(m).strip()
            if own:
                picked.append((at, m, own))
    if errors:
        rec["elsewhere_errors"] = errors
    if kept_out:
        rec["elsewhere_kept_out"] = kept_out
    if not picked:
        return "", []
    picked.sort(key=lambda x: x[0])
    blocks, total, lines = [], 0, []
    for at, m, own in reversed(picked):
        block = f"{_header(m)}\n{own[:MESSAGE_CHARS]}"
        if blocks and total + len(block) > SAID_CHARS:
            break
        blocks.append(block)
        total += len(block)
        lines += said_lines(own[:MESSAGE_CHARS])
    rec["elsewhere_read"] = len(blocks)
    return "\n\n".join(reversed(blocks)), lines


def draft_people(to: str, cc=(), thread=(), draft: dict | None = None, owner=()) -> set[str]:
    """The people of this draft, read here and not from the ledger: its
    recipients (`to`, `cc`, the current draft's), and everyone who wrote
    in its thread, less the owner."""
    out = {to.strip().lower()} | {str(a).strip().lower() for a in cc or ()}
    out |= _addr_set(draft or {})
    out |= {_sender(m) for m in thread or () if isinstance(m, dict)}
    return {a for a in out if "@" in a} - {str(a).lower() for a in owner or ()}


def _owner_addresses() -> set[str]:
    try:
        import institution
        return institution.owner_addresses()
    except Exception as e:
        print(f"email_writer: the owner's addresses were not read: {type(e).__name__}", file=sys.stderr)
        return set()


def drafting_rules() -> str:
    """The owner's drafting rules as the writer's instructions carry them
    (preferences.render_rules: the `drafting` scope and `*`, his words
    only, no calibration notes, no privacy rule, at most RULES_CHARS), or
    '' when there are none or the store cannot be read."""
    try:
        try:
            import preferences
        except ModuleNotFoundError:  # imported as preprocessor.email_writer
            from preprocessor import preferences
        return preferences.render_rules(["drafting"], max_chars=RULES_CHARS)
    except Exception as e:
        print(f"email_writer: the drafting rules were not read: {str(e)[:160]}", file=sys.stderr)
        return ""


SAID_HEAD = ("=== Already said to them in another thread (oldest first): say none of it "
             "again; write only what is new ===")


def messages(brief: str, to: str, *, thread: str = "", draft: str = "",
             examples: str = "", profile: str | None = None, rules: str = "",
             said: str = "") -> list[dict]:
    """The subagent's context for the brief, with the user's own emails
    (`examples`, sent_index.render) and his drafting rules (`rules`,
    drafting_rules) added to the instructions and the thread, what he
    already said to them in another thread (`said`, already_said) and the
    current draft added to the request. `profile` replaces the live
    style-profile read."""
    msgs = draft_ab.remote_messages(brief, to, profile=profile)
    if examples:
        msgs[0] = {**msgs[0], "content": f"{msgs[0]['content']}\n\n{examples}"}
    if rules.strip():
        msgs[0] = {**msgs[0], "content": f"{msgs[0]['content']}\n\n{rules.strip()[:RULES_CHARS]}"}
    user = msgs[-1]["content"]
    if thread:
        user += f"\n\n=== The thread (oldest first) ===\n{thread}"
    if said:
        user += f"\n\n{SAID_HEAD}\n{said}"
    if draft:
        user += ("\n\n=== The current draft. Revise it as the request says; keep what "
                 f"the request does not change. ===\n{draft}")
    msgs[-1] = {**msgs[-1], "content": user}
    return msgs


# ── the brief's KNOW part ─────────────────────────────────────────────
#
# A brief has two parts: SAY, what the email says, and KNOW, facts and
# limits that keep it accurate ("no claim that the system works yet",
# "the core scope has no flight requirement"). A writer that states a
# KNOW line hands the recipient a disclaimer or a scope fence nobody
# volunteers, and recipients read that as a model's writing. The writer
# is told so; a body that still restates a KNOW line gets one revision
# call, and a sentence that survives it is cut.

_PART = re.compile(r"^\s*(SAY|KNOW)\s*:\s*(.*)$", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset("""the and for but not nor with from that this these those there their
they them then than into onto over under about above below also just only very
any all each some such our ours your yours its his her who whom which what when
where how why are was were been being has have had does did doing will would
shall should can could may might must yet now one two say says said""".split())
# A sentence restates a KNOW line when it holds this share of the line's
# content words, and the line has at least KNOW_MIN of them.
LEAK_SHARE = 0.6
KNOW_MIN = 3
# A sentence of the owner's message in another thread counts as a line to
# keep out only with this many content words: a greeting, a thanks or a
# sign-off he writes in every email is no point he already made.
SAID_MIN = 5
FIX_MIN_S = 20


def brief_parts(brief: str) -> tuple[str, list[str]]:
    """(the brief without its KNOW part, the KNOW part's sentences). A
    brief with no `KNOW:` heading has no KNOW part."""
    keep, know, part = [], [], "say"
    for line in (brief or "").splitlines():
        m = _PART.match(line)
        if m:
            part = m.group(1).lower()
            line = m.group(2)
        (know if part == "know" else keep).append(line)
    sentences = [x.strip(" -*\u2022\t") for x in _SENTENCE.split("\n".join(know))]
    return "\n".join(keep), [x for x in sentences if x]


def _content(text: str) -> set[str]:
    out = set()
    for w in _TOKEN.findall((text or "").lower()):
        if len(w) < 3 or w in _STOP:
            continue
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


def _covers(line: set[str], sentence: set[str]) -> bool:
    return len(line) >= KNOW_MIN and len(line & sentence) / len(line) >= LEAK_SHARE


def said_lines(text: str) -> list[str]:
    """The sentences of the owner's messages in another thread that count
    as points he made (SAID_MIN content words or more)."""
    out = [x.strip(" -*\u2022\t") for x in _SENTENCE.split(text or "")]
    return [x for x in out if len(_content(x)) >= SAID_MIN]


def know_leaks(brief: str, body: str, also=()) -> list[str]:
    """The body's sentences that restate a KNOW line, or one of `also`
    (said_lines: what the owner already wrote to them in another thread),
    that the SAY part does not also carry."""
    say, know = brief_parts(brief)
    know = know + list(also or ())
    if not know:
        return []
    said = [_content(x) for x in _SENTENCE.split(say)]
    lines = [k for k in (_content(x) for x in know)
             if not any(_covers(k, s) for s in said)]
    leaks = []
    for sentence in _SENTENCE.split(body or ""):
        words = _content(sentence)
        if len(words) >= KNOW_MIN and any(_covers(k, words) for k in lines):
            leaks.append(sentence.strip())
    return leaks


def cut_sentences(body: str, sentences: list[str]) -> str:
    """The body without these sentences, its paragraphs kept."""
    paras = []
    for para in body.split("\n\n"):
        for s in sentences:
            para = para.replace(s, "")
        para = re.sub(r"[ \t]{2,}", " ", para).strip()
        if para:
            paras.append(para)
    return "\n\n".join(paras)


def _drop_know(brief: str, body: str, meta: dict, msgs: list[dict], rec: dict, *,
               chat, left: float, said=()) -> tuple[str, dict]:
    """The body with no sentence that restates a KNOW line or a point the
    owner already made in another thread (`said`, said_lines): one
    revision call when there is time for it, then a cut of what is left."""
    leaks = know_leaks(brief, body, said)
    if not leaks:
        return body, meta
    rec["know_leaks"] = leaks[:10]
    repeats = [x for x in leaks if x not in know_leaks(brief, body)]
    if repeats:
        rec["said_leaks"] = len(repeats)
    fixed = ""
    if left >= FIX_MIN_S:
        known = [x for x in leaks if x not in repeats]
        ask = ""
        if known:
            ask = ("These sentences state what the brief put under KNOW, which is for "
                   "accuracy only and never goes in the email:\n"
                   + "\n".join(f"- {x}" for x in known) + "\n")
        if repeats:
            ask += ("These sentences repeat what the owner already wrote to them in another "
                    "thread:\n" + "\n".join(f"- {x}" for x in repeats) + "\n")
        ask += ("Write the email again without them, and without any sentence "
                "that only makes sense next to them. Change nothing else.")
        revised, rmeta = draft_ab.remote_body(
            brief, "", chat=chat, purpose=PURPOSE, timeout=max(5, min(REMOTE_TIMEOUT_S, left)),
            messages=[*msgs, {"role": "assistant", "content": body},
                      {"role": "user", "content": ask}])
        if revised and not know_leaks(brief, revised, said):
            fixed, meta = revised, {**meta, **rmeta}
            rec["know_fix"] = "revised"
    if not fixed:
        fixed = cut_sentences(body, know_leaks(brief, body, said))
        rec["know_fix"] = "cut"
    return fixed, meta


# ── decoding ──────────────────────────────────────────────────────────
#
# Greedy decoding (temperature 0) gives the most likely word every time,
# and the most likely email is a flat one: shorter than the user's, with
# none of their exclamation marks or asides. `writer_sampling` in
# remote-llm.json picks a preset for the draft call; the KNOW revision
# stays greedy, since it must change only what it is told to.

SAMPLING = {
    # The model's recommended non-thinking settings (tool_gateway.SAMPLING).
    "warm": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0,
             "presence_penalty": 1.0},
    "hot": {"temperature": 1.0, "top_p": 0.95, "top_k": 40, "min_p": 0.0,
            "presence_penalty": 1.0},
}


_NUMBER = re.compile(r"\d[\d:/.,$%-]*")


def unsourced_numbers(body: str, sources: str) -> list[str]:
    """Numbers in `body` (times, dates, amounts, counts) that appear
    nowhere in `sources`: the brief, the thread and the current draft."""
    found = {m.strip(".,:-/") for m in _NUMBER.findall(body or "")}
    return sorted(n for n in found if n and n not in (sources or ""))


def sampled_body(brief: str, to: str, *, chat, messages: list[dict], purpose: str,
                 timeout: float, sampling: dict | None, left=None) -> tuple[str, dict]:
    """The draft call with `sampling`, kept to what greedy decoding would
    risk. A sampled answer gets one greedy retry when it asks for more
    (`NEED:`), comes back empty, or holds a number found in none of the
    messages: sampled, the writer asked about twice as often as greedy on
    the same briefs, and now and then put a count in prose that no source
    gave. Sampling changes how the email reads, never what it states.
    `left` is a callable giving the seconds still in the budget."""
    body, meta = draft_ab.remote_body(brief, to, chat=chat, messages=messages, purpose=purpose,
                                      timeout=timeout, sampling=sampling)
    first = ""
    if sampling and not body and meta.get("kind") in ("need", "empty"):
        first = meta.get("kind")
    elif sampling and body:
        # The writer's own instructions hold numbers too (the profile's
        # rates); the facts come from the request.
        if unsourced_numbers(body, str(messages[-1].get("content") or "")):
            first = "number"
    if first and (left is None or left() >= FIX_MIN_S):
        t = timeout if left is None else max(5, min(REMOTE_TIMEOUT_S, left()))
        body, meta = draft_ab.remote_body(brief, to, chat=chat, messages=messages,
                                          purpose=purpose, timeout=t)
        meta = {**meta, "greedy_retry": first}
    return body, meta


def writer_sampling(cfg: dict | None = None) -> dict | None:
    """The sampling preset the `writer_sampling` switch names, or None
    (greedy) when it is off."""
    cfg = cfg if cfg is not None else remote_llm.config()
    return SAMPLING.get(cfg.get("writer_sampling") or "")


# ── the user's own emails ─────────────────────────────────────────────

def examples_on(cfg: dict | None = None) -> bool:
    """The `voice_examples` switch: the writer is shown the user's own
    emails closest to the brief (sent_index.py)."""
    cfg = cfg if cfg is not None else remote_llm.config()
    return cfg.get("voice_examples") == "on"


def numbers_only(profile: str) -> str:
    """A style profile without its sample emails: the rates and lengths.
    With the user's own emails in the prompt, the profile's few latest
    samples only add noise, and until the profiles are purged of
    EA-written mail (ea_written.py) some of them are the writer's."""
    try:
        p = json.loads(profile)
    except ValueError:
        return profile
    if isinstance(p, dict):
        p.pop("recent_examples", None)
        p.pop("closing", None)
    return json.dumps(p)


def writer_profile(to: str) -> str:
    """The style profile the writer, the owner's own model, reads: what
    `style_profiles.py get` prints for every lane, or, for a contact with
    mail kept from hosted models, the owner's whole profile with that
    mail's samples (style_profiles.local_text, read here as the owner)."""
    try:
        import style_profiles
        text = style_profiles.local_text(to)
    except Exception as e:
        print(f"email_writer: the kept style samples were not read: {str(e)[:160]}", file=sys.stderr)
        text = None
    return text if text is not None else draft_ab._style_profile(to)


def voice_examples(brief: str, to: str, conversation_id: str, rec: dict, route=None) -> str:
    """The prompt section of the user's own emails for this brief, or ''
    (switch off, empty index, endpoint down). Matched on the SAY part:
    what the email says, not the limits behind it. For a body that goes
    back to a hosted lane (`route`), an email a keep decision keeps is
    left out."""
    if not examples_on():
        return ""
    t0 = time.monotonic()
    try:
        import sent_index
        say, _ = brief_parts(brief)
        found = sent_index.examples(say, to, conversation_id=conversation_id)
    except Exception as e:
        rec["examples_error"] = f"{type(e).__name__}: {str(e)[:160]}"
        return ""
    if route is not None and not route.reads_kept():
        kept = [x for x in found if not route.open_example(x)]
        if kept:
            found = [x for x in found if x not in kept]
            rec["examples_kept_out"] = len(kept)
    rec["examples"] = [{"id": x["id"][-16:], "sent_at": x["sent_at"], "score": x["score"],
                        "same_recipient": to.lower() in x["recipients"]} for x in found]
    rec["examples_ms"] = int((time.monotonic() - t0) * 1000)
    return sent_index.render(found, counts=True)


# ── where the body goes ───────────────────────────────────────────────
#
# The module's doc, "Where the body goes". The words below reach a hosted
# lane in place of anything the local model wrote from kept mail.

KEPT_NEED = ("The writer needs a fact the brief does not give. This thread is kept on the "
             "owner's machine, so its question stays there. Ask the user what the reply must "
             "say, put that in the brief, and run the writer again.")
KEPT_REASONS = {"timeout": "late: the writer did not finish in time",
                "loading": "the owner's own model is loading on its server; it answers again in a few minutes",
                "need": "the writer asked for more",
                "empty": "the writer gave no usable body",
                "error": "the writer failed",
                "draft": "the draft could not be made on the owner's machine"}
KEPT_NEXT = ("The writer made this draft itself: the thread is kept on the owner's machine, so "
             "the body stays there and you do not see it. Do not create, update or delete a "
             "draft for this reply, and do not look for the body in a file. Post `line` as your "
             "one-line confirmation; the Send card reaches the owner on its own. Where your task "
             "records the draft, use `draft_id`.")
KEPT_REFUSED_NEXT = {
    "needs_owner": "No draft was made: the reply is the owner's to decide. Say that in one line.",
    "skipped": ("No draft was made: the owner sent the last message on this thread. Say that in "
                "one line and ask him whether a reply should go out."),
}
_ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_SUBJECT_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg)\s*:\s*)+", re.IGNORECASE)
# What a draft verb prints when it made or revised the draft.
MADE = ("reply_draft_created", "draft_created", "reused_existing_draft", "updated")
# The answers of a draft verb that refused, passed on to the lane in its own words.
REFUSED = ("owner_edited", "needs_owner", "skipped", "refused")


def owner_reads_full() -> bool:
    """True for a chat turn the owner started (item_context.owner_run: the
    bot's owner-private registry names this run with his typed message)
    while his `chat_reads` setting is `full`. False in any other run, in a
    resident process, or when a check fails."""
    run_id = os.environ.get("EA_RUN_ID", "")
    if not run_id:
        return False
    try:
        import item_context
        if not item_context.owner_run(run_id):
            return False
        return remote_llm.config().get("chat_reads") == "full"
    except Exception:
        return False


def _gate_on() -> bool:
    """The mail gate changes what a lane reads (enforce, ghost, sealed), or
    a rule the user stated does without it. A check that fails counts as
    on."""
    try:
        import mail_privacy
        return mail_privacy.gate_on()
    except Exception:
        return True


def _addr_of(r) -> str:
    return str(((r or {}).get("emailAddress") or {}).get("address") or "").strip()


def _name_of(r) -> str:
    ea = (r or {}).get("emailAddress") or {}
    return str(ea.get("name") or ea.get("address") or "").strip()


def _plain(text, cap: int = 120) -> str:
    """One line of header words for a fixed line: no link marks, no
    newlines, at most `cap` characters."""
    import keep_gate
    return " ".join(str(text or "").translate(keep_gate._LINK_UNSAFE).split())[:cap].rstrip()


def confirmation_line(level: str, verb: str, *, who: str = "", subject: str = "",
                      day: str = "") -> str:
    """The one line a lane posts for a draft the writer made itself, with
    no more than `level` lets a hosted reader see: below Summary the fixed
    line of keep_gate.kept_line (`local`: the date alone; `facts`: also the
    sender and the subject); at Summary the recipient and the subject."""
    import keep_gate
    who, day = _plain(who, 80), _plain(day, 20)
    subject = _plain(_SUBJECT_PREFIX.sub("", subject or ""))
    if keep_gate.kept(level) and verb != "create-draft":
        return keep_gate.kept_line(level, day=day, who=who, subject=subject, draft=True)
    if level == "local":
        return "Draft created."
    head = "Draft revised" if verb == "update-draft" else "Draft created"
    return head + (f" to {who}" if who else "") + (f" re: {subject}" if subject else "") + "."


class Route:
    """Where one CLI run's body goes (the module's doc, "Where the body
    goes"), decided owner-side: back to the lane, or into the draft the
    writer makes with the lane's own draft verb. `runner(argv, timeout)` runs
    that verb and returns (exit code, its JSON answer); tests replace it."""

    def __init__(self, *, to: str, cc=(), provider: str = "outlook", message_id: str = "",
                 subject: str = "", ledger_ids=(), sender_only: bool = False,
                 owner_full: bool | None = None, active: bool | None = None, keep=None,
                 runner=None, owner_allows: str = "", no_hold: bool = False):
        self.to, self.cc = to, [a for a in cc if a]
        # The owner's words allowing a time the draft gate refuses
        # (offer_check), passed on to the draft verb.
        self.owner_allows = " ".join(str(owner_allows or "").split())[:300]
        self.no_hold = bool(no_hold)
        self.provider, self.message_id, self.subject = provider, message_id, subject
        self.ledger_ids, self.sender_only = list(ledger_ids), sender_only
        self.active = _gate_on() if active is None else bool(active)
        self.owner_full = owner_reads_full() if owner_full is None else bool(owner_full)
        # None until decide(): an undecided run counts as kept.
        self.level = None if self.active else "full"
        self.conversation_id = ""
        self.target: dict = {}
        self.draft: dict = {}
        self._keep = keep
        self.runner = runner or run_draft_verb

    # the decision

    def private(self) -> bool:
        """The body stays owner-side."""
        return not self.owner_full and self.level != "full"

    def reads_kept(self) -> bool:
        """The writer may read kept text (kept style samples, kept emails of
        the owner's): the body stays here, or its reader may read it all."""
        return not self.active or self.owner_full or self.private()

    def _level_of(self, msg: dict) -> str:
        import draft_capture
        if self._keep is None:
            try:
                import style_profiles
                self._keep = style_profiles._Keep(gate=True)
            except Exception:
                return "local"
        return draft_capture.keep_level(msg, self._keep)

    def planned(self, body: str = "") -> dict:
        """The draft about to be made, as a message, for the keep decision."""
        to = [self.to] + self.cc if not self.draft else []
        return {"conversationId": self.conversation_id, "subject": self.subject, "isDraft": True,
                "toRecipients": [{"emailAddress": {"address": a}} for a in to if a],
                "body": {"contentType": "text", "content": body or ""}}

    def decide(self, *, conversation_id: str = "", thread=(), draft: dict | None = None) -> None:
        """The level before the body is written: every message of the thread
        (each with its recipients), the live draft and the planned draft."""
        self.conversation_id = conversation_id or (draft or {}).get("conversationId") or ""
        self.draft = draft or {}
        msgs = [m for m in thread or [] if isinstance(m, dict)]
        inbound = [m for m in msgs if not m.get("isDraft")]
        if self.message_id:
            self.target = next((m for m in inbound if m.get("id") == self.message_id), {})
        else:
            dated = [m for m in inbound if m.get("id")]
            self.target = max(dated, key=lambda m: m.get("receivedDateTime") or m.get("sentDateTime")
                              or "") if dated else {}
        if not self.active:
            return
        import privacy_rules
        level = "full"
        for m in msgs + ([self.draft] if self.draft else []) + [self.planned()]:
            level = privacy_rules.stricter(level, self._level_of(m))
        self.level = level

    def recheck(self, body: str) -> None:
        """The level again with the body in the planned draft, as the
        capture of the draft decides it."""
        if self.active:
            import privacy_rules
            self.level = privacy_rules.stricter(self.level or "full", self._level_of(self.planned(body)))

    def open_message(self, msg: dict) -> bool:
        """A message of the mailbox (the owner's own in another thread,
        already_said) that a keep decision leaves at full."""
        return not self.active or self._level_of(msg) == "full"

    def open_example(self, x: dict) -> bool:
        """An email of the owner's (sent_index) that a keep decision leaves
        at full."""
        if not self.active:
            return True
        msg = {"id": x.get("id") or "", "conversationId": x.get("conversation_id") or "",
               "subject": x.get("subject") or "", "isDraft": False,
               "toRecipients": [{"emailAddress": {"address": a}} for a in x.get("recipients") or []
                                if isinstance(a, str)],
               "body": {"contentType": "text", "content": x.get("text") or ""}}
        return self._level_of(msg) == "full"

    # the draft

    def plan(self, draft_id: str) -> tuple[str, list] | str:
        """(the draft verb, its options as (flag, value) pairs; value None
        for a switch), or why there is nothing to make the draft on."""
        rows = [("--ledger-id", r) for r in self.ledger_ids]
        rows += [("--owner-allows", self.owner_allows)] if self.owner_allows else []
        rows += [("--no-hold", None)] if self.no_hold else []
        cc = [("--cc", ",".join(self.cc))] if self.cc else []
        base = [("--provider", self.provider)]
        if draft_id:
            return "update-draft", base + [("--draft-id", draft_id)] + cc + rows
        mid = self.message_id or self.target.get("id") or ""
        if mid or (self.provider == "gmail" and self.conversation_id):
            opts = base + ([("--message-id", mid)] if mid else [("--thread-id", self.conversation_id)])
            if self.conversation_id and self.provider == "outlook":
                opts.append(("--conversation-id", self.conversation_id))
            if self.sender_only:
                opts.append(("--sender-only", None))
            return "create-reply", opts + cc + rows
        if self.subject:
            return "create-draft", base + [("--to", self.to), ("--subject", self.subject)] + cc + rows
        return ("This email goes to a thread or a person kept on the owner's machine, so the "
                "writer makes the draft itself and must know where. Run it again with "
                "--message-id <the message you answer> or --conversation-id <the thread> for a "
                "reply, --draft-id <id> to revise a draft, or --subject \"<subject>\" for a new "
                "email. Add --ledger-id <row> for each item the draft answers.")

    def make(self, body: str, draft_id: str, rec: dict, *, timeout: float) -> tuple[dict, int]:
        """Make or revise the draft with `body`, owner-side, and return the
        lane's answer (never the body) and the exit code."""
        planned = self.plan(draft_id)
        if isinstance(planned, str):
            return {"status": "error", "message": planned}, EXIT_ARG
        if not _drafting_on():
            import mail_mediation
            return {"status": "error", "message": mail_mediation.DRAFTING_OFF}, EXIT_ARG
        verb, opts = planned
        rec["draft_verb"] = verb
        if timeout < 5:
            rec["draft_status"] = "no time"
            return {"status": "fallback", "reason": KEPT_REASONS["timeout"]}, EXIT_FALLBACK
        run_id = os.environ.get("EA_RUN_ID", "")
        if run_id.startswith("cron-ghost-"):
            code, out = self._ghost(verb, opts, run_id)
        else:
            code, out = self._run(verb, opts, body, timeout)
        status = str(out.get("status") or "")
        made_id = str(out.get("id") or out.get("draft_id") or out.get("message_id") or "")
        rec["draft_status"], rec["draft_id_made"] = status or f"rc={code}", made_id
        if code == 0 and made_id and status not in REFUSED and "error" not in out \
                and (status in MADE or not status):
            return self._made(verb, made_id, out), 0
        if status in REFUSED:
            nxt = (str(out.get("do_this_instead") or "") if status == "owner_edited"
                   else KEPT_REFUSED_NEXT.get(status, ""))
            return {"status": status, "writer": "remote", "draft_created": False, "kept": True,
                    "reason": _plain(out.get("reason") or status, 400),
                    "next": nxt or "No draft was made. Say that in one line."}, 0
        return {"status": "fallback", "reason": KEPT_REASONS["draft"]}, EXIT_FALLBACK

    def _made(self, verb: str, draft_id: str, out: dict) -> dict:
        level = self.level or "local"
        if verb == "update-draft":
            to = (self.draft.get("toRecipients") or [{}])[0]
            who, subject = _name_of(to), self.draft.get("subject") or ""
        elif verb == "create-draft":
            who, subject = self.to, self.subject
        else:
            who = _name_of((self.target.get("from") or {})) or self.to
            subject = self.target.get("subject") or self.subject
        day = str(self.target.get("receivedDateTime") or self.target.get("sentDateTime") or "")[:10]
        answer = {"status": "ok", "writer": "remote", "draft_created": True, "draft_id": draft_id,
                  "provider": self.provider, "kept": True, "ledger_ids": list(self.ledger_ids),
                  "line": confirmation_line(level, verb, who=who, subject=subject, day=day),
                  "next": KEPT_NEXT}
        if out.get("ghost"):
            answer["ghost"] = True
        return answer

    def _argv(self, verb: str, opts: list) -> list[str]:
        """The verb's command line, each value attached to its flag, so no
        value is ever read as an option."""
        return [verb] + [flag if value is None else f"{flag}={value}" for flag, value in opts]

    def _run(self, verb: str, opts: list, body: str, timeout: float) -> tuple[int, dict]:
        import owner_trust
        fd, path = tempfile.mkstemp(dir=str(owner_trust.private_dir()), prefix="writer-body-",
                                    suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            os.chmod(path, 0o600)
            return self.runner(self._argv(verb, opts) + [f"--body-file={path}"], timeout)
        except Exception as e:
            print(f"email_writer: the draft verb did not run: {type(e).__name__}", file=sys.stderr)
            return 1, {}
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _ghost(self, verb: str, opts: list, run_id: str) -> tuple[int, dict]:
        """A Codex ghost's run: the draft verb is recorded, never run, and
        the record holds no body (codex_harness.ghost_answer)."""
        try:
            import codex_harness
            argv = [verb] + [x for flag, value in opts for x in ((flag,) if value is None else (flag, value))]
            got = codex_harness.ghost_answer("mail_actions", verb, argv, run_id, body="")
            return 0, got or {}
        except Exception as e:
            print(f"email_writer: the ghost's draft was not recorded: {type(e).__name__}", file=sys.stderr)
            return 1, {}


def _drafting_on() -> bool:
    """The owner's drafting switch (ea_config.profile_features): off when
    it cannot be read. The writer's own draft verb runs in this owner
    process, past the mediator's check of the same switch."""
    try:
        import ea_config
        return bool(ea_config.profile_features().get("drafting"))
    except Exception:
        return False


# The variables a lane's draft verb never carries from the mediator's child:
# each speaks for the owner (his Edit window, the bot's dash backstop), for
# the local writer of a scheduled run, or forwards the call again.
_LANE_DROPS = ("EA_MEDIATED_VERB", "EA_DRAFT_OWNER_EDIT", "EA_DRAFT_BOT_REWRITE", "EA_DRAFT_WRITER",
               "EA_FORCE_MEDIATE")


def run_draft_verb(argv: list[str], timeout: float) -> tuple[int, dict]:
    """Run `mail_actions.py <argv>` in this owner process's name, as a lane's
    request runs in the mediator's child: its own draft lock
    (mail_mediation.hold_owner_draft_lock), the run's id for the draft
    journal and the Send card, no claim for the owner or the local writer.
    (exit code, its JSON answer or {})."""
    env = {k: v for k, v in os.environ.items() if k not in _LANE_DROPS}
    try:
        p = subprocess.run([sys.executable, str(HERE / "mail_actions.py"), *argv],
                           cwd=str(HERE.parent), capture_output=True, text=True,
                           timeout=max(1.0, timeout), env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 3, {"status": "error"}
    for text in (p.stdout, p.stderr):
        try:
            got = json.loads((text or "").strip() or "null")
        except ValueError:
            continue
        if isinstance(got, dict):
            return p.returncode, got
    return p.returncode, {}


# ── the call ──────────────────────────────────────────────────────────

def note_brief(brief: str, rec: dict) -> None:
    """Record, owner-side, the brief about to go to the remote endpoint: its
    size, a hash and its first characters, and the size of the whole
    request (the brief carries ea-bot's words and the files it names). The
    daily outbound review counts these (outbound_review.py)."""
    try:
        endpoint = str(remote_llm.config().get("endpoint") or "")
    except Exception:
        endpoint = ""
    outbound_log.note_owner(
        "remote_brief", "email_writer", host=outbound_log.host_of(endpoint),
        run_id=rec.get("run_id", ""), recipient_domain=rec.get("recipient_domain", ""),
        conversation_id=rec.get("conversation_id", ""), draft_id=rec.get("draft_id", ""),
        sent_chars=rec.get("sent_chars", 0), **outbound_log.brief_fields(brief))


def _compose_and_write(brief: str, to: str, conversation_id: str, draft_id: str,
                       rec: dict, *, graph, chat, t0: float, budget: float,
                       route: Route | None = None, ledger_ids=()) -> tuple[str, dict]:
    thread = draft = ""
    draft_msg: dict = {}
    if draft_id:
        try:
            draft_msg = draft_message(draft_id, graph=graph)
        except Exception as e:
            return "", {"reason": f"draft unreadable: {str(e)[:200]}", "kind": "error"}
        draft = draft_ab.own_text(draft_msg)[:DRAFT_CHARS]
        rec["conversation_id"] = rec["conversation_id"] or draft_msg.get("conversationId") or ""
        rec["draft_chars"] = len(draft)
    thread_msgs: list = []
    if conversation_id:
        try:
            thread_msgs, _ = graph.get_conversation_messages(conversation_id)
            thread, rec["thread_messages"] = thread_text(conversation_id, graph=graph,
                                                         msgs=thread_msgs or [])
        except Exception as e:
            # The brief carries what the reply must say; the thread only
            # adds to it, so the body is still written without it.
            rec["thread_error"] = str(e)[:200]
    if route is not None:
        route.decide(conversation_id=rec["conversation_id"], thread=thread_msgs, draft=draft_msg)
        rec.update(keep=route.level, owner_full=route.owner_full)
        if route.private():
            # The run makes the draft itself: there must be somewhere to
            # make it before the model is called, and time to make it.
            planned = route.plan(draft_id)
            if isinstance(planned, str):
                return "", {"reason": planned, "kind": "target"}
            budget -= DRAFT_STEP_S
    said, said_sentences = "", []
    threads = elsewhere_threads(ledger_ids, own_conversation=rec["conversation_id"]) if ledger_ids else {}
    if threads:
        # What the owner already wrote to these people in another thread
        # (already_said). A body that goes back to a hosted lane shows only
        # what a keep decision leaves at full.
        if graph is None:
            import accounts
            graph = accounts.mail()
        owner = _owner_addresses()
        people = draft_people(to, route.cc if route is not None else (), thread_msgs, draft_msg, owner)
        keep = None if route is None or route.reads_kept() else route.open_message
        said, said_sentences = already_said(threads, graph=graph, people=people, owner=owner,
                                            rec=rec, keep=keep)
        rec["elsewhere_threads"] = len(threads)
    examples = voice_examples(brief, to, rec["conversation_id"], rec, route=route)
    if not to:
        profile = None
    elif route is None or route.reads_kept():
        profile = writer_profile(to)
    else:
        # The body goes back to a hosted lane: the profile it would read
        # itself (style_profiles get), without the kept samples.
        profile = draft_ab._style_profile(to)
    if profile is not None and examples:
        profile = numbers_only(profile)
    rules = drafting_rules()
    if rules:
        rec["rules_chars"] = len(rules)
    msgs = messages(brief, to, thread=thread, draft=draft, examples=examples, profile=profile,
                    rules=rules, said=said)
    rec["sent_chars"] = sum(len(str(m.get("content") or "")) for m in msgs)
    note_brief(brief, rec)
    left = budget - (time.monotonic() - t0) - 2
    sampling = writer_sampling()
    if sampling:
        rec["sampling"] = remote_llm.config().get("writer_sampling")
    body, meta = sampled_body(brief, to, chat=chat, messages=msgs, purpose=PURPOSE,
                              timeout=max(5, min(REMOTE_TIMEOUT_S, left)), sampling=sampling,
                              left=lambda: budget - (time.monotonic() - t0) - 2)
    if meta.get("greedy_retry"):
        rec["greedy_retry"] = meta["greedy_retry"]
    if body:
        body, meta = _drop_know(brief, body, meta, msgs, rec, chat=chat,
                                left=budget - (time.monotonic() - t0) - 2, said=said_sentences)
    return body, meta


WRITER_OFF = {"status": "fallback", "reason": "writer off"}


def writer_on() -> bool:
    """The drafting switch at `remote`, or the routing table's `drafting`
    entry (model_routing.py) where it names local or hosted."""
    cfg = remote_llm.config()
    return remote_llm.local_for("drafting", cfg.get("drafting") == "remote", cfg)


def write(to: str, brief: str, out: str, *, conversation_id: str = "", draft_id: str = "",
          graph=None, chat=None, budget: float = BUDGET_S,
          route: Route | None = None, ledger_ids=None) -> tuple[dict, int]:
    """(the JSON answer, exit code). Writes the body to `out` and records
    the call; never raises past the writer's own failures. With `route`
    (the CLI), a body that may not go back to the lane goes into the draft
    the writer makes itself (the module's doc, "Where the body goes"), and
    `out` is left without one. `ledger_ids` (the route's when None) are
    the rows the draft answers: what the owner already said to their people
    in another thread is read for them (already_said)."""
    if not writer_on():
        return dict(WRITER_OFF), EXIT_FALLBACK
    t0 = time.monotonic()
    rows = list(ledger_ids if ledger_ids is not None else (route.ledger_ids if route is not None else ()))
    rec = {"ts": _now_iso(), "run_id": os.environ.get("EA_RUN_ID", "")[:64],
           "recipient_domain": to.rsplit("@", 1)[-1],
           "conversation_id": conversation_id, "draft_id": draft_id,
           "brief": brief[:20000]}
    frame: dict = {"calls": []}
    try:
        with _budget(budget):
            if graph is None and (conversation_id or draft_id):
                import accounts
                graph = accounts.mail()
            with item_work.about(task="draft", items=_work_items(conversation_id),
                                 draft_id=draft_id) as frame:
                body, meta = _compose_and_write(brief, to, conversation_id, draft_id, rec,
                                                graph=graph, chat=chat, t0=t0, budget=budget,
                                                route=route, ledger_ids=rows)
    except _Late:
        body, meta = "", {"reason": f"late: no body within {int(budget)} seconds",
                          "kind": "timeout"}
    except Exception as e:
        body, meta = "", {"reason": f"writer failed: {type(e).__name__}: {str(e)[:200]}",
                          "kind": "error"}
    notes = meta.get("notes", "")
    rec.update(body=body, notes=notes,
               latency_ms=meta.get("latency_ms") or int((time.monotonic() - t0) * 1000))
    if body and route is not None:
        route.recheck(body)
        rec["keep"] = route.level
    private = route is not None and route.private()
    if private:
        # Nothing of this run goes to --out, and a file left there from an
        # earlier run goes (the resident's side removed its own already).
        drop_stale_out(out)
    if body and private:
        rec.update(delivered="draft", words=len(body.split()),
                   dashes_fixed=meta.get("dashes_fixed", 0))
        answer, code = route.make(body, draft_id, rec,
                                  timeout=budget + EXTRA_S - (time.monotonic() - t0))
        rec["status"] = "ok" if answer.get("draft_created") else str(answer.get("status") or "error")
        if rec["status"] != "ok":
            rec["reason"] = str(answer.get("reason") or answer.get("message") or "")[:400]
    else:
        if body:
            try:
                owner_trust.write_owner_file(out, body, mode=0o600)
            except (owner_trust.OwnerTrustError, OSError) as e:
                body, meta = "", {"reason": f"--out not writable as this user's own file: {e}",
                                  "kind": "error"}
                rec["body"] = ""
        if body:
            rec.update(status="ok", words=len(body.split()), dashes_fixed=meta.get("dashes_fixed", 0))
            if route is not None:
                rec["delivered"] = "out"
            answer = {"status": "ok", "writer": "remote", "out": out, "words": rec["words"],
                      "notes": notes, "body": body}
            code = 0
        elif meta.get("kind") == "target":
            rec.update(status="target", reason="no draft target for a kept thread")
            answer, code = {"status": "error", "message": meta.get("reason", "")}, EXIT_ARG
        else:
            kind = meta.get("kind") or "error"
            rec.update(status=kind, reason=meta.get("reason", "unusable"))
            if private:
                # Words the local model wrote from kept mail, or an error
                # that may quote it, stay in the owner's record.
                answer = {"status": "fallback", "reason": KEPT_REASONS.get(kind, KEPT_REASONS["error"])}
                if kind == "need":
                    rec["need"] = meta.get("need", "")
                    answer["need"] = KEPT_NEED
            else:
                answer = {"status": "fallback", "reason": rec["reason"]}
                if kind == "need":
                    rec["need"] = answer["need"] = meta.get("need", "")
            code = EXIT_FALLBACK
    try:
        remote_llm.append(STORE, rec)
    except OSError as e:
        print(f"email_writer: record not written: {e}", file=sys.stderr)
    _work_verdict(rec, frame)
    return answer, code


def _work_items(conversation_id: str) -> list[dict]:
    return [item_work.item(conv=conversation_id)] if conversation_id else []


def _work_verdict(rec: dict, frame: dict) -> None:
    """What code did with the writer's answer, in the work record: kept
    (the body went to --out as written), rewritten (dashes fixed, a KNOW
    line revised or cut), or refused (a fallback, with its reason)."""
    try:
        if not item_work.enabled():
            return
        ok = rec.get("status") == "ok"
        changed = bool(rec.get("dashes_fixed") or rec.get("know_leaks") or rec.get("know_fix"))
        d = item_work.item(conv=rec.get("conversation_id") or "")
        item_work.verdict([{"key": d["key"], "verdict": "refused" if not ok else "rewritten" if changed else "kept",
                            "why": rec.get("reason") or ("dashes fixed or a KNOW line cut" if changed else ""),
                            "need": rec.get("need") or "", "draft_id": rec.get("draft_id") or ""}],
                          calls=(frame or {}).get("calls") or [], items=[d] if d["key"] else [],
                          task="draft", what="email body")
    except Exception:
        pass


def recent_bodies(since_iso: str) -> list[dict]:
    """The bodies the writer produced at or after `since_iso`, oldest
    first: [{ts, run_id, draft_id, conversation_id, recipient_domain,
    body, notes}]."""
    since = _when(since_iso)
    if since is None:
        raise ValueError(f"not an ISO time: {since_iso!r}")
    keys = ("ts", "run_id", "draft_id", "conversation_id", "recipient_domain", "body", "notes")
    out = []
    for r in remote_llm.read(STORE):
        when = _when(r.get("ts"))
        if r.get("status") == "ok" and r.get("body") and when is not None and when >= since:
            out.append({k: r.get(k, "") for k in keys})
    return out


# ── CLI ───────────────────────────────────────────────────────────────

def _error(message: str) -> int:
    print(json.dumps({"status": "error", "message": message}), file=sys.stderr)
    return 2


def build_parser() -> argparse.ArgumentParser:
    """The CLI's argument parser, also what the mediator's argv tripwire
    parses with (tests/test_mediator_argv_tripwire.py)."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="verb", required=True)
    p = sub.add_parser("write", help="write one email body with the remote model", allow_abbrev=False)
    p.add_argument("--to", required=True, help="the recipient whose style profile applies")
    p.add_argument("--brief-file", required=True,
                   help="what the caller would give the email-author subagent")
    p.add_argument("--out", required=True, help="where the body is written")
    p.add_argument("--conversation-id", default="", help="add the thread's last messages")
    p.add_argument("--draft-id", default="", help="revise this draft")
    # Where the draft goes when the writer makes it itself (a kept thread
    # or recipient): the draft verbs' own options. Unused otherwise.
    p.add_argument("--message-id", default="", help="the message the reply answers")
    p.add_argument("--ledger-id", action="append", default=[], dest="ledger_id",
                   help="a row the draft delivers (repeat for more)")
    p.add_argument("--subject", default="", help="the subject of a new email")
    p.add_argument("--cc", default="", help="comma-separated addresses for the Cc line")
    p.add_argument("--sender-only", action="store_true", help="reply to the sender alone")
    p.add_argument("--owner-allows", default="", dest="owner_allows",
                   help="the owner's own words allowing a time the draft gate refuses "
                        "(passed on to the draft verb)")
    p.add_argument("--no-hold", action="store_true", dest="no_hold",
                   help="the times offered are not to be held once sent: the owner said so, "
                        "or the solver's offer says hold: false (a group offer)")
    p.add_argument("--provider", default="outlook", choices=["outlook", "gmail"],
                   help="the mailbox the draft goes in")
    return ap


def route_for(a, to: str) -> Route:
    """The CLI's Route from its options; ArgError for a value no draft verb
    takes."""
    rows = [str(r).strip() for r in a.ledger_id if str(r).strip()]
    bad = [r for r in rows if not _ROW_ID.fullmatch(r)]
    if bad:
        raise ArgError(f"--ledger-id {bad[0]!r} is not a row id")
    cc = [x.strip().lower() for x in (a.cc or "").split(",") if x.strip()]
    for x in cc:
        if not _ADDR.fullmatch(x):
            raise ArgError(f"--cc {x!r} is not an email address")
    return Route(to=to, cc=cc, provider=a.provider, message_id=a.message_id.strip(),
                 subject=" ".join((a.subject or "").split())[:300], ledger_ids=rows,
                 sender_only=bool(a.sender_only), owner_allows=a.owner_allows,
                 no_hold=bool(a.no_hold))


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    try:
        import mail_mediation as _mm_child
    except ModuleNotFoundError:
        from preprocessor import mail_mediation as _mm_child
    _mm_child.check_child_parse(ap, a)  # the verb the mediator checked
    try:
        to = recipient(a.to)
    except ArgError as e:
        return _error(str(e))
    if not writer_on():
        # The caller falls back to the email-author subagent. The brief is
        # not read: a resident run checks it against the owner's rules, which
        # the resident's own state directory (group-writable) never passes.
        print(json.dumps(WRITER_OFF))
        return EXIT_FALLBACK
    try:
        brief = read_brief(a.brief_file)
        route = route_for(a, to)
    except ArgError as e:
        return _error(str(e))
    try:
        answer, code = write(to, brief, a.out, conversation_id=a.conversation_id.strip(),
                             draft_id=a.draft_id.strip(), route=route)
    except Exception as e:
        answer = {"status": "fallback", "reason": f"writer failed: {type(e).__name__}"}
        code = EXIT_FALLBACK
    if code == EXIT_ARG:
        print(json.dumps(answer), file=sys.stderr)
        return code
    print(json.dumps(answer))
    return code


if __name__ == "__main__":
    sys.exit(main())
