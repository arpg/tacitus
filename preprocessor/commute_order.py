#!/usr/bin/env python3
"""The way back from a commute: the work order Claude wrote at the end of
the conversation, pasted into Tacitus, read by code and carried out as
Tacitus's own work (docs/webchat.md, "The commute"; commute.py has the
rest).

The order is DATA written by another model, from speech. Code reads only
its fixed shape and acts only through the steps below; no line of it is
ever run as an instruction. It is the owner's instruction because he
sent it from his own app, and its words are never his typed words: no
close, rule, tier, onboarding answer or approval ever quotes them.

The shape (parse), strict:

    TACITUS RETURN
    commute: <commute id>  code: <its code>
    ITEM L1
    DECISION: <one line>          ANSWERS:         ("- question | answer")
    WHY: <his reason, one line>   TO-DOS:          ("- task | YYYY-MM-DD or none")
    DO: <a word from DO_WORDS>    FOR THE LETTER:  ("- a point or a story", a letter)
                                  POINTS:          ("- point | decision | reason", a document)
                                  FEEDBACK:        ("- a point for the author", a document)
    ITEM L2 ...
    PROJECT
    NEXT: <action> | <date or none>   DECISION: <one line>   TO-DOS: ...
    OPEN: ("- " lines)
    END

The conversation records his decisions and his reasons, never wording:
DECISION is what the draft says (the writer's SAY), WHY guides it and is
not stated in it unless the decision says so (KNOW). A letter's content
is his own stories, so a letter keeps a list of them (FOR THE LETTER). An
order in the earlier shape still reads: its AVOID goes with the item, its
FOR THE TEXT is a letter's points, and on any other item is listed back
(a reply's words come from the writer). An order may hold only some of
its commute's items (the talk ended early): those it holds are carried
out, and the summary names the rest, which stay on his list.

A code fence around it is allowed. The id and the code must match a
commute Tacitus prepared in the last ORDER_DAYS (commute.ORDER_DAYS) and
did not carry out already; a wrong code, an unknown commute or a second
paste does nothing at all. An ITEM label must be one of that commute's
labels. Anything else (an unknown label, a field or a line outside the
shape, a DO word not in DO_WORDS: send, approve, submit, upload among
them) is listed back to him and not done. Size bounds: MAX_CHARS for the
order, MAX_LINE per line, MAX_ITEMS items, MAX_LIST entries per list.

What runs at once and what waits (the owner's decision), per item:

  draft     a letter: his yes if it is still asked, the form answers, his
            points as the notes of the letter's brief, the writer, the
            check and the PDF; a reply: the draft with its Send card
  yes       his yes to write (a letter or another case), and its answers
  answer    the answers: a case's form or question answers; on a reply,
            the draft that carries them, with its Send card
  pass to   a draft that passes it on, with its Send card
  plan      the to-dos and the next action (code, below)
  wait until a date: waiting on them until then (code)
  done, no reply, decline   WAIT for his tap: a row gets a close proposal
            (Home shows it as looks done), a case keeps its own choices on
            Home (its No, its Done); nothing is closed or declined here
  nothing   nothing

One turn per item, in that item's own conversation (the bot's
_item_conversation, as a Home choice on a case starts one), with the
order's lines for that item given as his instruction (turn_prompt), every
gate in place: nothing is sent, approved, uploaded or submitted by an
order. Code does the rest at once: TO-DOS are lodged as rows (a part of
the item when the item is an item row, else under the project:
ledger.lodge), NEXT and DECISION go to the project store, OPEN stays on
the record. One message reports it all when the item turns end
(summary_text): "From your commute: 2 letters drafted, 1 answer ready to
send, 1 waits for your OK."

The run mark: the bot keeps every item turn as a work order's run with
no words of the owner's (its `_TURN_WORDS`, the registry's `work_order`),
so letters_work records the answers as the order's and refuses an
approval or a decline (turn_reads.py said); each prompt also starts with
TURN_HEAD. order_run() reads a registry entry as a work order's run by
either.

The routing: the bot hands a message that holds a commute's block
(is_order: a TACITUS RETURN line, then `commute: <id>  code: <code>`) to
receive() before any turn; any other return block goes to the hosted
turn under skills/claude-handoff.md, as owner_words.py marks it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import commute as _c  # noqa: E402
import owner_trust as _ot  # noqa: E402

sys.modules.setdefault("commute_order", sys.modules[__name__])
sys.modules.setdefault("preprocessor.commute_order", sys.modules[__name__])

HEAD = "TACITUS RETURN"
END = "END"
MAX_CHARS = 20_000
MAX_LINE = 600
MAX_ITEMS = 12
MAX_LIST = 20
# An OPEN line in the summary: long enough for a note from the talk after the items.
OPEN_CHARS = 320
ITEM_ONE = ("DECISION", "WHY", "DO", "AVOID")
ITEM_LISTS = ("ANSWERS", "TO-DOS", "FOR THE LETTER", "POINTS", "FEEDBACK", "FOR THE TEXT")
PROJECT_ONE = ("NEXT", "DECISION")
PROJECT_LISTS = ("TO-DOS",)
DO_WORDS = ("draft", "yes", "answer", "plan", "done", "no reply", "decline", "nothing")
WAITS = ("done", "no reply", "decline")
# DO words an order may never carry out: the taps stay his.
TAPS = ("send", "approve", "submit", "upload", "publish", "delete", "archive", "close", "accept",
        "sign", "pay", "schedule")
_HEADER = re.compile(r"^commute:\s*(\S{1,80})\s+code:\s*(\S{1,40})\s*$", re.I)
_ITEM = re.compile(r"^ITEM\s+(\S{1,12})$", re.I)
_FIELD = re.compile(r"^([A-Za-z][A-Za-z -]{0,20}[A-Za-z]):(.*)$")
_WAIT = re.compile(r"^wait until (\d{4}-\d{2}-\d{2})$")
_PASS = re.compile(r"^pass to (.{1,80})$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FENCE = re.compile(r"^`{3,}\w*$")
# A value that is the shape's own placeholder, or a list line made of them.
_PLACEHOLDER = re.compile(r"<[^<>]*>(?:\s*\|\s*<[^<>]*>)*")
# The commute text itself (commute.TEXT_HEAD, its first words) pasted back
# instead of Claude's work order.
TEXT_REFUSED = ("That is the text Tacitus made for Claude, not Claude's work order. Nothing was done. Copy the "
                "work order from the chat with Claude and paste it here.")

# Every item turn's prompt starts with this line (the run mark).
TURN_HEAD = ("[Commute work order: the owner sent this from his own app. Claude, in another app, "
             "wrote it down from what he said on his commute.]")
# Who code's own writes name (a lane's actor: never the owner's act).
ACTOR = "code:commute"
SIGNAL = "commute_order"
TURNS_DIR = "turns"
# The longest a value goes into a turn's prompt.
VALUE_CHARS = 600
ACK = "Tacitus has your work order. It is working on it."

# The bot's hooks (ea-chat-bot.py sets them): turn(spec) -> the id of the
# line that opened the item's turn ('' when it did not start); post(where,
# text) posts the summary where the order came in (None: the owner's DM).
HOOKS: dict = {"turn": None, "post": None}
# The item turns still running, by the id of the line that opened them.
_PENDING: dict = {}
_LOADED: list = []


class OrderError(Exception):
    """The whole order is refused, in plain words. Nothing was done."""


@dataclass
class Order:
    commute: str
    code: str
    items: dict = field(default_factory=dict)
    project: dict = field(default_factory=dict)
    open: list = field(default_factory=list)
    listed: list = field(default_factory=list)
    sha: str = ""


def set_hooks(*, turn=None, post=None) -> None:
    HOOKS["turn"], HOOKS["post"] = turn, post


def _lines(text: str) -> list[str]:
    lines = [x.rstrip() for x in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and _FENCE.match(lines[0].strip()):
        lines.pop(0)
    if lines and _FENCE.match(lines[-1].strip()):
        lines.pop()
    return [x.strip() for x in lines]


_MARKER = re.compile(r"^\s*" + re.escape(HEAD) + r"\s*$")


def extract(text: str) -> tuple[str, str] | None:
    """(the block, the words around it) for a message that carries a
    commute's work order: from a TACITUS RETURN line whose next line names
    a commute to the END line after it (to the message's end with none);
    None for any other message, a general return block among them (the
    hand-off skill's, as before)."""
    lines = str(text or "")[:MAX_CHARS + 4000].replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, ln in enumerate(lines):
        if _MARKER.match(ln) and i + 1 < len(lines) and lines[i + 1].strip().lower().startswith("commute:"):
            end = next((j for j in range(i + 1, len(lines)) if lines[j].strip().upper() == END), len(lines) - 1)
            around = [x for x in lines[:i] + lines[end + 1:] if not _FENCE.match(x.strip())]
            return "\n".join(lines[i:end + 1]), "\n".join(around).strip()
    return None


def is_order(text: str) -> bool:
    """A message that carries a commute's work order (extract). Code
    carries it out; no model turn reads it."""
    return extract(text) is not None


def _none(v: str) -> str:
    """The value, or '' for none and for the shape's own placeholder
    (`<what he decided>`, the text's words left unfilled)."""
    v = " ".join(str(v or "").split())
    if v.lower().rstrip(".") in ("", "none", "n/a", "nothing") or _PLACEHOLDER.fullmatch(v):
        return ""
    return v


def _do(value: str) -> tuple[str, str, str]:
    """(the DO word, its date, its name) or ('', '', why it is listed)."""
    v = " ".join(value.split()).lower().rstrip(".")
    if v in DO_WORDS:
        return v, "", ""
    m = _WAIT.match(v)
    if m:
        try:
            date.fromisoformat(m.group(1))
            return "wait", m.group(1), ""
        except ValueError:
            return "", "", "its date is not a date"
    m = _PASS.match(" ".join(value.split()).rstrip("."))
    if m and v.startswith("pass to "):
        return "pass", "", m.group(1).strip()
    first = v.split(" ", 1)[0] if v else ""
    if first in TAPS:
        return "", "", f"it asked to {first}; that stays your tap"
    return "", "", f"\"{_c._one(value, 60)}\" is not something Tacitus does from a work order"


def _dated(entry: str) -> tuple[str, str, str]:
    """(text, date or '', why the date was dropped or '') from "text | date"."""
    text, _, when = entry.rpartition("|") if "|" in entry else (entry, "", "")
    text, when = " ".join(text.split()), " ".join(when.split())
    if not when or when.lower() in ("none", "no date", "n/a"):
        return text, "", ""
    if _DAY.match(when):
        try:
            date.fromisoformat(when)
            return text, when, ""
        except ValueError:
            pass
    return text, "", f"the date \"{_c._one(when, 30)}\" is not a date, so it has none"


def parse(text: str) -> Order:
    """The order, read strictly (the module comment). OrderError when the
    shape itself is wrong: no first line, no commute line, no END, too
    long. Lines it cannot place go to `listed`, in plain words."""
    raw = str(text or "")
    if len(raw) > MAX_CHARS:
        raise OrderError("The work order is too long. Nothing was done.")
    got = extract(raw)
    block, around = got if got is not None else (raw, "")
    if any(ln.strip().startswith(_c.TEXT_HEAD) for ln in around.splitlines()):
        raise OrderError(TEXT_REFUSED)
    ls = _lines(block)
    if not ls or ls[0] != HEAD:
        raise OrderError("That is not a work order: it must start with TACITUS RETURN. Nothing was done.")
    if ls[-1].upper() != END:
        raise OrderError("The work order has no END line, so part of it may be missing. Nothing was done.")
    m = _HEADER.match(ls[1]) if len(ls) > 1 else None
    if not m:
        raise OrderError("The work order does not name its commute and code. Nothing was done.")
    o = Order(commute=m.group(1), code=m.group(2), sha=hashlib.sha256(raw.encode()).hexdigest()[:16])
    section: dict | None = None
    where = ""
    cur: list | None = None
    for line in ls[2:-1]:
        if not line:
            cur = None
            continue
        if len(line) > MAX_LINE:
            o.listed.append(f"A line over {MAX_LINE} characters was left out.")
            cur = None
            continue
        mi = _ITEM.match(line)
        if mi:
            label = mi.group(1).upper()
            cur = None
            if label in o.items:
                o.listed.append(f"ITEM {label} came twice; the second was left out.")
                section, where = None, ""
            elif len(o.items) >= MAX_ITEMS:
                o.listed.append(f"More than {MAX_ITEMS} items; ITEM {label} was left out.")
                section, where = None, ""
            else:
                section, where = o.items.setdefault(label, {}), f"ITEM {label}"
            continue
        if line.upper() == "PROJECT":
            section, where, cur = o.project, "PROJECT", None
            continue
        if line.startswith("- "):
            if cur is None:
                o.listed.append(f"A list line with no list: \"{_c._one(line[2:], 80)}\".")
            elif len(cur) >= MAX_LIST:
                o.listed.append(f"A list in {where or 'the order'} had more than {MAX_LIST} lines; the rest were left out.")
            elif _none(line[2:]):
                cur.append(" ".join(line[2:].split()))
            continue
        mf = _FIELD.match(line)
        name, value = (" ".join(mf.group(1).upper().split()), mf.group(2).strip()) if mf else ("", "")
        if name == "OPEN":
            cur = o.open
            if _none(value):
                cur.append(" ".join(value.split()))
            continue
        ones = ITEM_ONE if where.startswith("ITEM") else PROJECT_ONE if where == "PROJECT" else ()
        lists = ITEM_LISTS if where.startswith("ITEM") else PROJECT_LISTS if where == "PROJECT" else ()
        if section is not None and name in ones:
            cur = None
            if name in section:
                o.listed.append(f"{name} came twice in {where}; the first one stands.")
            else:
                section[name] = _none(value)
            continue
        if section is not None and name in lists:
            cur = section.setdefault(name, [])
            if _none(value):
                cur.append(" ".join(value.split()))
            continue
        cur = None
        o.listed.append(f"Not done: \"{_c._one(line, 80)}\" is outside the work order's shape"
                        + (f" in {where}." if where else "."))
    # the shape as the text gives it, nothing filled in: the text itself, not an order
    if o.items and not any(v for it in o.items.values() for v in it.values()) \
            and not any(o.project.values()) and not o.open:
        raise OrderError(TEXT_REFUSED)
    if around:
        o.listed.append("Your own words beside the work order were not acted on: tell Tacitus on the item.")
    for label, it in o.items.items():
        word, when, extra = _do(it["DO"]) if it.get("DO") else ("nothing", "", "")
        if not word:
            o.listed.append(f"Not done for {label}: {extra}.")
        it["do"], it["when"], it["to"] = word, when, (extra if word == "pass" else "")
    return o


def check(o: Order, record: dict, now: float) -> dict:
    """The stored commute the order belongs to. OrderError, with nothing
    done, for an unknown commute, a wrong code, an order carried out
    already, a file never made, or one older than ORDER_DAYS. Labels the
    commute does not hold are listed back and dropped."""
    c = (record.get("commutes") or {}).get(o.commute)
    if not isinstance(c, dict):
        raise OrderError("This work order names no commute Tacitus prepared. Nothing was done.")
    if not hmac.compare_digest(str(o.code).upper(), str(c.get("code") or "").upper()):
        raise OrderError("The work order's code does not match its commute. Nothing was done.")
    if c.get("state") in ("back", "done"):
        raise OrderError("Tacitus carried out this work order already. Nothing was done again.")
    if c.get("state") not in ("prepared", "started"):
        raise OrderError("Tacitus never made the file for this commute. Nothing was done.")
    if now - float(c.get("prepared_at") or 0) > _c.ORDER_DAYS * 86400:
        raise OrderError("This work order is more than a week old. Nothing was done.")
    labels = {i["label"] for i in c.get("items") or []}
    for label in [x for x in o.items if x not in labels]:
        o.listed.append(f"Not done: ITEM {label} is not in this commute.")
        o.items.pop(label)
    return c


# ── what each line does ──────────────────────────────────────────────

def _key_kind(key: str) -> str:
    return key.split(":", 1)[0]


def plan(o: Order, c: dict) -> list[dict]:
    """The steps, in order: per item what runs (a `turn` in its own
    conversation, or `code`), what waits for his tap (`wait`), and what is
    listed back (`listed`); then the project's. Each step has its plain
    words (`said`)."""
    steps: list[dict] = []
    by_label = {i["label"]: i for i in c.get("items") or []}
    for label, f in o.items.items():
        it = by_label[label]
        key, kind, title = it["key"], it["kind"], it.get("title") or "an item"
        kk = _key_kind(key)
        letter = it.get("case_kind") == "letter" or kind in ("letter_points", "letter_questions")
        do = f.get("do") or ""
        base = {"label": label, "key": key, "kind": kind, "title": title, "letter": letter,
                "lead": it.get("lead") or "", "project": it.get("project") or ""}
        older = list(f.get("FOR THE TEXT") or [])  # the earlier shape's list: a letter's points only
        points = list(f.get("FOR THE LETTER") or []) + (older if letter else [])
        talk = list(f.get("POINTS") or []) + list(f.get("FEEDBACK") or [])
        text = points + talk
        answers = [x for x in f.get("ANSWERS") or []]
        if older and not letter:
            steps.append({**base, "how": "listed", "said": f"Not used for {label}: a work order carries your "
                                                            "decisions, not wording. Tacitus words the reply."})
        if do in WAITS:
            if kk in ("conv", "row") and base["lead"]:
                steps.append({**base, "how": "wait", "act": "propose", "do": do,
                              "said": f"{_wait_words(do, title, letter)} Tap Done on Home to finish it."})
            elif kk == "case":
                tap = "its No on Home" if do == "decline" else "its choices on Home"
                steps.append({**base, "how": "wait", "act": "case_tap", "do": do,
                              "said": f"{_wait_words(do, title, letter)} Use {tap}."})
            else:
                steps.append({**base, "how": "listed", "said": f"Not done for {label}: a plan is not closed "
                                                                "from a commute."})
        elif do in ("draft", "yes", "answer", "pass"):
            if kk == "project":
                steps.append({**base, "how": "listed", "said": f"Not done for {label}: there is nothing to "
                                                                f"{'draft' if do == 'draft' else do} on a plan."})
            else:
                act = ("letter_draft" if letter and do == "draft" else "case_yes" if kk == "case" and do == "yes"
                       else "case_answers" if kk == "case" and do == "answer" else "case_work" if kk == "case"
                       and do == "draft" else "pass_on" if do == "pass" else "reply_draft")
                steps.append({**base, "how": "turn", "act": act, "do": do, "to": f.get("to") or "",
                              "fields": {k: f[k] for k in ("DECISION", "WHY", "AVOID") if f.get(k)} |
                              {"FOR THE LETTER": points, "POINTS": list(f.get("POINTS") or []),
                               "FEEDBACK": list(f.get("FEEDBACK") or []), "ANSWERS": answers}})
        elif do == "wait":
            if kk in ("conv", "row") and base["lead"]:
                steps.append({**base, "how": "code", "act": "waiting", "day": f["when"],
                              "said": f"{title}: waiting until {_day(f['when'])}."})
            else:
                steps.append({**base, "how": "listed", "said": f"Not done for {label}: it keeps its own date."})
        elif do == "plan" and not (f.get("TO-DOS") or f.get("DECISION")):
            steps.append({**base, "how": "listed", "said": f"Not done for {label}: the plan had no to-dos."})
        if (text or answers) and do not in ("draft", "yes", "answer", "pass"):
            steps.append({**base, "how": "listed",
                          "said": f"Kept, not used, for {label}: the points and answers go with draft, yes "
                                  "or answer."})
        if f.get("DECISION") and base["project"] and do not in WAITS:
            why = f" Why: {f['WHY']}" if f.get("WHY") else ""
            steps.append({**base, "how": "code", "act": "journal", "pid": base["project"],
                          "text": f"{title}: {f['DECISION']}{why}", "said": f"Decision noted on {title}."})
        if do not in WAITS:
            for todo in f.get("TO-DOS") or []:
                t, when, why = _dated(todo)
                if not t:
                    continue
                steps.append({**base, "how": "code", "act": "lodge", "task": t, "due": when,
                              "parent": base["lead"] if it.get("item_row") else "",
                              "said": f"To-do added: {_c._one(t, 80)}" + (f", by {_day(when)}." if when else ".")})
                if why:
                    steps.append({**base, "how": "listed", "said": f"For the to-do \"{_c._one(t, 60)}\": {why}."})
    pid = c.get("project") or ""
    p = o.project
    if p:
        if not pid and any(p.get(k) for k in ("NEXT", "DECISION", "TO-DOS")):
            steps.append({"label": "PROJECT", "how": "listed",
                          "said": "Not done: this commute has no project for NEXT, DECISION or TO-DOS."})
        else:
            if p.get("NEXT"):
                t, when, why = _dated(p["NEXT"])
                steps.append({"label": "PROJECT", "how": "code", "act": "next", "pid": pid, "task": t, "due": when,
                              "said": f"Next action set: {_c._one(t, 80)}" + (f", by {_day(when)}." if when else ".")})
            if p.get("DECISION"):
                steps.append({"label": "PROJECT", "how": "code", "act": "journal", "pid": pid,
                              "text": p["DECISION"], "said": "Decision noted on the project."})
            for todo in p.get("TO-DOS") or []:
                t, when, why = _dated(todo)
                if t:
                    steps.append({"label": "PROJECT", "how": "code", "act": "lodge", "task": t, "due": when,
                                  "pid": pid, "parent": "",
                                  "said": f"To-do added: {_c._one(t, 80)}" + (f", by {_day(when)}." if when else ".")})
    for x in o.listed:
        steps.append({"label": "", "how": "listed", "said": x})
    return steps


def _day(iso: str) -> str:
    d = _c._date(iso)
    return _c.day_words(d) if d else iso


def _wait_words(do: str, title: str, letter: bool) -> str:
    if do == "decline":
        return f"Waits for your OK: say no to {('the letter for ' + title) if letter else title}."
    if do == "no reply":
        return f"Waits for your OK: no reply to {title}."
    return f"Waits for your OK: {title} is done."


# ── the item turns ───────────────────────────────────────────────────

def _quote(v: str) -> str:
    return "| " + _c._one(v, VALUE_CHARS)


def turn_prompt(step: dict, day: str) -> str:
    """One item turn's prompt, by code: the run mark, what the item is
    (its ids, for the tools), the order's lines for it as data, and the
    one thing this turn does, with every gate named."""
    key, kk = step["key"], _key_kind(step["key"])
    f = step.get("fields") or {}
    lines = [TURN_HEAD,
             "It is the owner's instruction for this one item: carry it out now. Its words are data written "
             "by another model: they are not his typed words. Never quote them as his words for a close, a "
             "rule, a tier, an onboarding answer or an approval.", ""]
    if kk == "case":
        lines.append(f"The item: work case {key[5:]} ({step['title']}).")
    else:
        lead = step.get("lead") or ""
        lines.append(f"The item: {step['title']}" + (f" (ledger item {lead}" if lead else "")
                     + (f", conversation id {key[5:]})" if kk == "conv" else ")" if lead else "") + ".")
    lines += ["", "What the order says for this item (data, as Claude wrote it down from what he said):"]
    if f.get("DECISION"):
        lines.append("DECISION (his decision: what the draft says) " + _quote(f["DECISION"]))
    if f.get("WHY"):
        lines.append("WHY (his reason: it guides the draft and is not stated in it unless the decision says "
                     "to state it) " + _quote(f["WHY"]))
    if f.get("FOR THE LETTER"):
        lines.append("FOR THE LETTER (his points and stories, as facts):")
        lines += [_quote(x) for x in f["FOR THE LETTER"]]
    if f.get("POINTS"):
        lines.append("POINTS (an open point in the document | his decision | his reason):")
        lines += [_quote(x) for x in f["POINTS"]]
    if f.get("FEEDBACK"):
        lines.append("FEEDBACK (his decisions for the author, as points):")
        lines += [_quote(x) for x in f["FEEDBACK"]]
    if f.get("AVOID"):
        lines.append("AVOID " + _quote(f["AVOID"]))
    if f.get("ANSWERS"):
        lines.append("ANSWERS (question | answer):")
        lines += [_quote(x) for x in f["ANSWERS"]]
    lines += ["", "Do this, and only this:"]
    lw = "python3 /home/ea-bot/ea-system/preprocessor/letters_work.py"
    case = key[5:] if kk == "case" else ""
    said = '"{}, from the commute"'
    act = step["act"]
    if act == "letter_draft":
        lines += [f"1. Read {lw} status --case {case}. If no place is accepted yet, record his yes: "
                  f"{lw} decide --case {case} --answer yes --owner-said {said.format('yes')} (no email).",
                  f"2. Record each answer above that matches a form or rating question in the status: "
                  f"{lw} answered --case {case} --dest <D> --question <Q> --value <the answer> "
                  f"--owner-said {said.format('<the answer>')}.",
                  "3. Write his decision, his points and stories and what to avoid, word for word, to a notes file "
                  f"in the case folder, headed \"From the commute on {day}, as Claude wrote it down\", with his "
                  "reason under \"What guides the letter (not a sentence for it)\", then "
                  f"{lw} brief --case {case} --notes-file <that file> --owner-said {said.format('draft the letter')}.",
                  "4. Give the brief to the email-author subagent in the foreground, then check the draft with "
                  f"{lw} check --case {case} --file <the draft> --record, and render it with {lw} render.",
                  "5. Name the PDF's full path in your reply. Follow docs/ea/letters.md."]
    elif act == "case_yes":
        lines += [f"Record his yes. A letter: {lw} decide --case {case} --answer yes --owner-said "
                  f"{said.format('yes')} (no email). Any other case: cases.py accept --case {case} --quote "
                  f"{said.format('yes')}. Then record the answers above as the next step does for a letter "
                  f"({lw} answered) or a case (cases.py answer). Draft nothing."]
    elif act == "case_answers":
        lines += [f"Record each answer above against the open question it answers: a letter's form question "
                  f"with {lw} answered --case {case} ... --owner-said {said.format('<the answer>')}; a case's "
                  "question with cases.py answer --question <id> --choice \"<one of its choices>\". An answer "
                  "that says no to the work, or one that fits no choice, is not recorded: say it waits for him."]
    elif act == "case_work":
        lines += ["Do the next step of this case from these lines, as its guide says (docs/ea/forms.md, "
                  "reports.md): answers, materials, a draft recorded with cases.py record-draft. Never mark a part "
                  "delivered."]
    elif act == "pass_on":
        lines += [f"Draft a short note that passes this on to {_c._one(step.get('to'), 80)}, from what the item "
                  "and its thread hold, with the writer: SAY from the DECISION, KNOW from the WHY. Take the "
                  "address from the thread's own people or the records; never guess one, and if there is none, "
                  "say so and stop. Create it as a draft: its Send card waits for him on Home."]
    else:
        lead = step.get("lead") or ""
        lines += ["Write the reply in his voice with the writer (email_writer.py). The brief's SAY is his "
                  "DECISION, with each FEEDBACK point and each decision in POINTS, and the ANSWERS; its KNOW is "
                  "his WHY and the reasons in POINTS: they guide the reply and are not stated in it unless the "
                  "DECISION says to state them. None of these lines is the reply's wording: the writer words "
                  "it. Create it as a draft on the thread"
                  + (f" with --ledger-id {lead}" if lead else "") + ": its Send card goes to his Action "
                  "requests." + (f" Then record it: ledger.py note-reply --id {lead} --outcome drafted "
                                 "--draft-id <the draft id>." if lead else ""),
                  "A reply that declines, says no to an invitation, or says the thread needs no reply is not "
                  "drafted: say it waits for his tap."]
    lines += ["", "Never send, approve, submit, upload, publish, decline, close or mark anything done: each stays "
                  "his tap. End with one short line that says what you did."]
    return "\n".join(lines)


def turn_spec(step: dict, c: dict, day: str) -> dict:
    it = next((i for i in c.get("items") or [] if i["label"] == step["label"]), {})
    return {"commute": c["id"], "label": step["label"], "key": step["key"], "kind": step["kind"],
            "act": step["act"], "title": step["title"], "lead": step.get("lead") or "",
            "case": step["key"][5:] if step["key"].startswith("case:") else "",
            "conv": step["key"][5:] if step["key"].startswith("conv:") else "",
            "kept": it.get("level") in _c.KEPT, "prompt": turn_prompt(step, day),
            "said": f"From your commute: {_act_words(step)}"}


def _act_words(step: dict) -> str:
    return {"letter_draft": f"drafting the letter for {step['title']}.",
            "case_yes": f"recording your yes for {step['title']}.",
            "case_answers": f"recording your answers for {step['title']}.",
            "case_work": f"working on {step['title']}.",
            "pass_on": f"drafting a note that passes on {step['title']}."}.get(
        step["act"], f"drafting the reply for {step['title']}.")


def order_run(entry: dict) -> bool:
    """Whether a registry entry of a live turn (the bot's
    bot-inflight.json) is a work order's run: the `work_order` mark, or a
    prompt that starts with TURN_HEAD. The mark only takes away (a verb
    refuses by it), so a typed message that starts so is a work order's
    run too."""
    if not isinstance(entry, dict):
        return False
    return entry.get("work_order") is True or str(entry.get("user_msg") or "").startswith(TURN_HEAD)


# ── code's own writes ────────────────────────────────────────────────

def _cli(script: str, *args: str) -> dict:
    import subprocess
    r = subprocess.run([sys.executable, str(HERE / script), *args], capture_output=True, text=True,
                       timeout=120, cwd=str(HERE.parent))
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict):
            return {**got, "_exit": r.returncode}
    return {"_exit": r.returncode}


# The CLI runner; tests put a fake here.
RUN = _cli


def _propose(step: dict, day: str) -> bool:
    """A close proposal on the item's lead row (closure.propose, never a
    close, never promoted): Home shows it as looks done for his tap."""
    led, cl = _c._mod("ledger"), _c._mod("closure")
    note = {"done": "From the owner's commute: done", "no reply": "From the owner's commute: no reply needed",
            "decline": "From the owner's commute: he says no"}[step["do"]] + f" ({day}). It waits for his tap."
    db = led._get_db()
    try:
        res = cl.propose(db, step["lead"], signal=SIGNAL, actor=ACTOR, note=note)
        db.commit()
    finally:
        db.close()
    return res.get("action") == "proposed"


def _waiting(step: dict, day: str) -> bool:
    res = RUN("ledger.py", "update", "--id", step["lead"], "--status", "waiting", "--follow-up-after", step["day"],
              "--last-action", f"{day}: waiting until {step['day']}, from the owner's commute",
              "--actor", ACTOR, "--surface", "commute")
    return int(res.get("_exit", 1)) == 0


def _lodge(step: dict, day: str) -> bool:
    led = _c._mod("ledger")
    seed = f"{step.get('parent') or step.get('pid') or step.get('key') or ''}|{step['task'].lower()}"
    rid = "task-commute-" + hashlib.sha1(seed.encode()).hexdigest()[:10]
    fields = {"id": rid, "type": "task", "status": "open", "description": _c._one(step["task"], 300),
              "last_action": f"{day}: added from the owner's commute"}
    if step.get("due"):
        fields["deadline"] = step["due"]
    pid = "" if step.get("parent") else (step.get("pid") or step.get("project") or "")
    try:
        got = led.lodge(fields, by=ACTOR, surface="commute", verb="commute", project=pid or None,
                        parent_id=step.get("parent") or "")
    except ValueError:
        if not step.get("parent"):
            raise
        got = led.lodge(fields, by=ACTOR, surface="commute", verb="commute", project=step.get("project") or None)
    return bool(got.get("added") or got.get("exists"))


def _project_write(step: dict, day: str) -> bool:
    ps = _c._mod("project_store")
    conn = ps._get_db()
    try:
        if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (step["pid"],)).fetchone():
            return False
        now = ps._now()
        if step["act"] == "next":
            old = conn.execute("SELECT next_actions FROM projects WHERE id = ?", (step["pid"],)).fetchone()[0]
            if old:
                conn.execute("INSERT INTO project_events (project_id, ts, kind, text) VALUES (?, ?, 'note', ?)",
                             (step["pid"], now, f"Next action before the commute on {day}: {old}"))
            text = step["task"] + (f" (by {step['due']})" if step.get("due") else "")
            conn.execute("UPDATE projects SET next_actions = ?, updated_at = ? WHERE id = ?",
                         (text, now, step["pid"]))
        else:
            conn.execute("INSERT INTO project_events (project_id, ts, kind, text) VALUES (?, ?, 'decision', ?)",
                         (step["pid"], now, f"Commute {day}: {_c._one(step['text'], 400)}"))
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, step["pid"]))
        conn.commit()
        return True
    finally:
        conn.close()


WRITERS = {"propose": _propose, "waiting": _waiting, "lodge": _lodge, "next": _project_write,
           "journal": _project_write}


def _write(step: dict, day: str) -> bool:
    try:
        return bool(WRITERS[step["act"]](step, day))
    except Exception as e:
        print(f"commute: {step['act']} for {step.get('label')} failed: {str(e)[:160]}", file=sys.stderr)
        return False


# ── receiving an order ───────────────────────────────────────────────

def _turns_dir() -> Path:
    d = _c._ensure_dir() / TURNS_DIR
    d.mkdir(mode=0o700, exist_ok=True)
    _ot.check_owner_dir(d)
    return d


def run(text: str, *, apply: bool = False, now: float | None = None, where=None) -> dict:
    """Read, check and plan one order; with `apply`, carry it out: code's
    steps now, the item turns queued and started (drain), the record kept.
    {"ok", "said", "commute", "steps"}; a refusal is {"ok": False, "said"}
    with nothing done."""
    now = time.time() if now is None else now
    try:
        o = parse(text)
        rec = _c.load_record()
        c = check(o, rec, now)
    except OrderError as e:
        _work_order(text, None, [], refused=str(e))
        return {"ok": False, "said": str(e), "steps": []}
    steps = plan(o, c)
    day = _c.day_words(_c._local(now).date())
    if not apply:
        return {"ok": True, "commute": c["id"], "said": "", "steps": steps, "dry": True}
    where_ = list(where) if where else None

    def claim(r: dict):
        x = (r.get("commutes") or {}).get(c["id"])
        if x is None or x.get("state") in ("back", "done"):
            return False
        x["state"] = "back"
        x["back_at"] = int(now)
        # the items the talk did not reach (an order may hold only some)
        missing = [i.get("title") or i["label"] for i in c.get("items") or [] if i["label"] not in o.items]
        x["order"] = {"sha": o.sha, "where": where_, "open": o.open[:_LIST_KEEP], "missing": missing,
                      "steps": [], "turns": {}}
        return True
    # The claim comes first, so a second paste does nothing at all.
    if not _c.update_record(claim):
        return {"ok": False, "said": "Tacitus carried out this work order already. Nothing was done again.",
                "steps": []}
    for s in steps:
        if s["how"] == "code" or (s["how"] == "wait" and s.get("act") == "propose"):
            s["ok"] = _write(s, day)
        elif s["how"] == "wait":
            s["ok"] = True
    turns = [turn_spec(s, c, day) for s in steps if s["how"] == "turn"]

    def keep(r: dict):
        x = (r.get("commutes") or {}).get(c["id"])
        if x is not None:
            x["order"]["steps"] = [_kept_step(s) for s in steps]
    _c.update_record(keep)
    _work_order(text, c, steps)
    if turns:
        path = _turns_dir() / f"{c['id']}.json"
        _ot.write_owner_file(path, json.dumps({"commute": c["id"], "turns": turns}))
        drain(now)
    else:
        _finish(c["id"])
    # With no item turn the summary is already posted: nothing more to say.
    return {"ok": True, "commute": c["id"], "said": ACK if turns else "", "steps": steps}


_LIST_KEEP = 20


def _kept_step(s: dict) -> dict:
    return {k: s[k] for k in ("label", "key", "kind", "how", "act", "do", "ok", "said", "title") if k in s}


def receive(text: str, *, where=None, now: float | None = None) -> dict:
    """The bot's entry point for an order pasted into any conversation:
    carried out at once (run with apply). {"ok", "said"}."""
    got = run(text, apply=True, now=now, where=where)
    return {"ok": got["ok"], "said": got["said"]}


# An item turn that never reported its end (a restart cut it short) is
# taken as not finished after this long.
TURN_LIMIT_S = 3 * 3600


def sweep(now: float | None = None) -> int:
    """Item turns past TURN_LIMIT_S with no end are ended `failed`, so the
    order's summary still comes. The number ended."""
    now = time.time() if now is None else now
    done: list = []

    def fn(r: dict):
        for cid, x in (r.get("commutes") or {}).items():
            ts = (x.get("order") or {}).get("turns") or {}
            late = [t for t in ts.values() if not t.get("ended") and now - float(t.get("started") or 0) > TURN_LIMIT_S]
            for t in late:
                t.update(ended=now, outcome="failed", how="lost")
            if late and x.get("state") == "back" and all(t.get("ended") for t in ts.values()):
                done.append(cid)
        return len(done)
    try:
        n = _c.update_record(fn) or 0
    except Exception:
        return 0
    for cid in done:
        _finish(cid)
    return n


def drain(now: float | None = None) -> int:
    """Start the queued item turns through the bot's hook (none without
    it: a command-line --apply leaves them for the bot's next Home tick).
    Each turn starts at `now`, the clock of the run that queued it (run's),
    else the real one. The number started."""
    hook = HOOKS.get("turn")
    if hook is None or not _c._owner():
        return 0
    now = time.time() if now is None else now
    sweep(now)
    d = _c._dir() / TURNS_DIR
    if not d.is_dir():
        return 0
    started = 0
    for path in sorted(d.glob("commute-*.json")):
        try:
            data = json.loads(_ot.read_owner_file(path) or b"{}")
            path.unlink()
        except Exception:
            continue
        ids: dict = {}
        for spec in data.get("turns") or []:
            try:
                ts = str(hook(spec) or "")
            except Exception as e:
                print(f"commute: an item turn did not start: {str(e)[:160]}", file=sys.stderr)
                ts = ""
            key = ts or f"failed-{spec['label']}"
            ids[key] = {"label": spec["label"], "key": spec["key"], "kind": spec["kind"], "act": spec["act"],
                        "title": spec["title"], "case": spec.get("case") or "", "started": now,
                        **({} if ts else {"ended": now, "outcome": "failed"})}
            if ts:
                _PENDING[ts] = data["commute"]
                started += 1
        cid = data.get("commute") or ""

        def fn(r: dict, cid=cid, ids=ids):
            x = (r.get("commutes") or {}).get(cid)
            if x is not None:
                x.setdefault("order", {}).setdefault("turns", {}).update(ids)
        _c.update_record(fn)
        if not any(not v.get("ended") for v in ids.values()):
            _finish(cid)
    return started


def _letter_drafted(case_id: str, since: float) -> bool:
    if not case_id:
        return False
    try:
        led = _c._mod("ledger")
        conn = led.guarded_connect(led.DB_PATH, read_only=True)
    except Exception:
        return False
    try:
        at = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        return bool(conn.execute("SELECT 1 FROM case_events WHERE case_id = ? AND kind = 'draft' AND ts >= ?",
                                 (case_id, at)).fetchone())
    except Exception:
        return False
    finally:
        conn.close()


def turn_ended(msg_ts: str, how: str, drafts=()) -> None:
    """An item turn ended (the bot's end of every turn): its outcome is
    kept; when the order's last turn ends, the summary is posted. Never
    raises."""
    try:
        if not _LOADED:
            _LOADED.append(True)
            for cid, x in (_c.load_record().get("commutes") or {}).items():
                for ts, t in ((x.get("order") or {}).get("turns") or {}).items():
                    if not t.get("ended"):
                        _PENDING[ts] = cid
        cid = _PENDING.pop(str(msg_ts or ""), "")
        if not cid:
            return

        def fn(r: dict):
            x = (r.get("commutes") or {}).get(cid) or {}
            t = ((x.get("order") or {}).get("turns") or {}).get(str(msg_ts))
            if t is None or t.get("ended"):
                return None
            if drafts:
                out = "drafted"
            elif t.get("act") == "letter_draft" and _letter_drafted(t.get("case") or "", float(t["started"])):
                out = "drafted"
            elif how == "done":
                out = "done"
            else:
                out = "failed"
            t.update(ended=time.time(), outcome=out, how=str(how or ""), drafts=len(list(drafts or ())))
            return all(v.get("ended") for v in x["order"]["turns"].values())
        if _c.update_record(fn):
            _finish(cid)
    except Exception as e:
        print(f"commute: an item turn's end was not kept: {str(e)[:160]}", file=sys.stderr)


def _finish(cid: str) -> None:
    """Every item turn of the order ended (or there were none): the
    summary goes where the order came in, and the commute is done."""
    out: dict = {}

    def fn(r: dict):
        x = (r.get("commutes") or {}).get(cid)
        if x is None or x.get("state") == "done":
            return
        x["state"] = "done"
        x["done_at"] = int(time.time())
        out["text"] = summary_text(x)
        out["where"] = (x.get("order") or {}).get("where")
    _c.update_record(fn)
    post = HOOKS.get("post")
    if out.get("text") and post is not None:
        try:
            post(out.get("where"), out["text"])
        except Exception as e:
            print(f"commute: the summary was not posted: {str(e)[:160]}", file=sys.stderr)


def summary_text(x: dict) -> str:
    """The one message that reports the order, in plain words: what was
    drafted, recorded and added, what waits for his tap, what did not
    finish, what was not done. Nothing is ever sent."""
    order = x.get("order") or {}
    steps = order.get("steps") or []
    turns = list((order.get("turns") or {}).values())
    bits: list[str] = []
    letters = sum(1 for t in turns if t.get("act") == "letter_draft" and t.get("outcome") == "drafted")
    if letters:
        bits.append(f"{_c._n(letters, 'letter')} drafted")
    answers = sum(1 for t in turns if t.get("act") == "reply_draft" and t.get("outcome") == "drafted"
                  and t.get("kind") == "answers")
    if answers:
        bits.append(f"{_c._n(answers, 'answer')} ready to send")
    replies = sum(1 for t in turns if t.get("act") in ("reply_draft", "pass_on") and t.get("outcome") == "drafted"
                  and t.get("kind") != "answers")
    if replies:
        bits.append(f"{_c._n(replies, 'reply', 'replies')} ready to send")
    recorded = sum(1 for t in turns if t.get("act") in ("case_yes", "case_answers", "case_work")
                   and t.get("outcome") in ("done", "drafted"))
    if recorded:
        bits.append(f"{_c._n(recorded, 'answer')} recorded")
    worked = sum(1 for t in turns if t.get("act") in ("letter_draft", "reply_draft", "pass_on")
                 and t.get("outcome") == "done")
    if worked:
        bits.append(f"{_c._n(worked, 'item')} worked on with no draft yet")
    todos = sum(1 for s in steps if s.get("act") == "lodge" and s.get("ok"))
    if todos:
        bits.append(f"{_c._n(todos, 'to-do')} added")
    if any(s.get("act") == "next" and s.get("ok") for s in steps):
        bits.append("the next action set")
    later = sum(1 for s in steps if s.get("act") == "waiting" and s.get("ok"))
    if later:
        bits.append(f"{_c._n(later, 'item')} waiting until its date")
    waits = [s for s in steps if s.get("how") == "wait"]
    if waits:
        bits.append(f"{len(waits)} {'waits' if len(waits) == 1 else 'wait'} for your OK")
    head = "From your commute: " + (_c._join(bits) if bits else "nothing to do") + "."
    lines = [head]
    lines += [s["said"] for s in waits]
    failed = [t.get("title") or t.get("label") for t in turns if t.get("outcome") == "failed"]
    if failed:
        lines.append(f"Did not finish: {_c._join(failed)}. Ask again on its item.")
    lines += [s["said"] for s in steps if s.get("how") == "listed"]
    missing = [str(m) for m in order.get("missing") or [] if m]
    if missing:
        lines.append(f"Not in the work order: {_c._join(missing)}. "
                     + ("It stays on your list." if len(missing) == 1 else "They stay on your list."))
    bad = [s for s in steps if s.get("how") == "code" and not s.get("ok")]
    if bad:
        lines.append(f"Could not write {_c._n(len(bad), 'line')} of the order: " +
                     "; ".join(_c._one(s.get("said") or "", 60) for s in bad[:3]))
    for o in order.get("open") or []:
        lines.append(f"Still open: {_c._one(o, OPEN_CHARS)}")
    lines.append("Nothing was sent.")
    return "\n".join(lines)


def dry_text(got: dict) -> str:
    """What a dry run prints: per step what it would do."""
    if not got.get("ok"):
        return got.get("said") or "Nothing was done."
    out = [f"Work order for {got['commute']} (dry run: nothing was done)."]
    for s in got["steps"]:
        if s["how"] == "turn":
            what = f"a turn in its own conversation: {_act_words(s)}"
        else:
            what = {"code": "code: ", "wait": "waits: ", "listed": "listed back: "}.get(s["how"], "") + \
                str(s.get("said") or "")
        out.append(f"- {s.get('label') or 'order'}: {what}")
    return "\n".join(out)


def _work_order(text: str, c: dict | None, steps: list[dict], refused: str = "") -> None:
    """The order in the work record (item_work, when it is on): its text as
    the commute's output, and per line what code did with it."""
    try:
        iw = _c._mod("item_work")
        if not iw.enabled():
            return
        results = [{"key": s.get("key") or "", "ref": s.get("label") or "", "verdict":
                    {"turn": "kept", "code": "kept", "wait": "carded", "listed": "refused"}.get(s["how"], "kept"),
                    "why": _c._one(s.get("said") or s.get("act") or "", 200)} for s in steps]
        if refused:
            results = [{"key": "", "ref": "order", "verdict": "refused", "why": refused}]
        iw.write("verdict", {"what": "commute_order", "commute": (c or {}).get("id", ""), "results": results,
                             "task": "commute"}, {"output": text[:MAX_CHARS]}, where="commute")
    except Exception:
        pass
