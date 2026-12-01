#!/usr/bin/env python3
"""The commute: work a spoken conversation can finish, offered each
workday morning, carried in one file to the Claude app, and done by
Tacitus from the work order that comes back (docs/webchat.md, "The
commute"; docs/ARCHITECTURE.md, "The commute").

The owner talks for about fifteen minutes on his way in. The Claude app
has no tools into Tacitus, so the talk gathers what Tacitus needs to act
alone afterwards: his points for a letter, the answers people wait for,
the line a reply needs, a plan with dates. Code picks the work, code
writes the file, and code carries out the order (commute_order.py). No
model call is made here.

The kinds of work (candidates), found from structure only: case states,
open questions, dates, counts and his own mark; never a word list.

  letter_points     a letter he said yes to, with no draft yet, due inside
                    the planning window or overdue, and no material only
                    the person can send still missing
  letter_questions  a letter with form or rating questions no one
                    answered, or questions left in its draft
  answers           a new case that waits for his yes or no, a case's open
                    question, or a reply whose decision has offered answers
  reply_lines       a reply Tacitus cannot draft alone: its stored deeper
                    briefing names what Tacitus does not know, or the
                    draft gate asked him a question with no choices
  plan              a dated task or deadline (or a case part) due inside the
                    planning window with no work in QUIET_DAYS and no
                    draft; or an active project with two or more open items
                    and no next action, or no decision in PLAN_STALE days
  put_off           an item he moved (Later, Not done) PUT_OFF_MIN times in
                    a month, or one Home showed SHOWN_MIN times with no act
  (his mark)        an item he put on the commute (mark) joins its own
                    kind's batch first, or put_off when it fits no kind;
                    the mark is for one commute: cleared once its item
                    went out in a file he sent, or at a pick once the
                    item closed or is no longer commute work

Hard filters first: the item needs him, is held, later or waiting (never
done, looks done, a card that waits for his tap, or work Tacitus is
doing); his word says no reply; a review case (it needs him to read); a
travel or vacation day; an item passed over REST["after"] times rests
REST["days"]. With the owner-side `handoff_reads` off (the default for
every install), an item kept from hosted models below Summary is no
candidate: the file would hold its fixed line alone.

A batch is one kind, filled to about BATCH_MINUTES by the minutes per
kind; a plan batch is one plan and the answers on the same project. The
score is work done x urgency x his record (a learned weight per kind,
`commute.weight.<kind>`, which the learner never moves once he set it).
At most BATCHES batches, at most one per project, one per kind before a
second of any; a kind offered on no day in EXPLORE_DAYS takes the last
place.

Every judgment is a typed setting (preferences.setting, `commute.*`):
the days, the morning window, the minutes per batch and per kind, how
many batches, the planning window, the rest rule. The switch is the web
block's `home.commute`: `off` (the default) runs nothing; `shadow` picks
once a morning in the window and logs hashed keys, kinds and scores to
`<private dir>/commute/shadow.jsonl` (never a title); `on` also records
the day's batches, makes each one's file ahead for the existing Send to
Claude share and keeps it current (ready: a file whose items changed is
made again; the ones he never sent leave the web store once the window
closes, sweep), and Home draws the card (card). A tap that finds no file
ready makes it then (`POST /api/home/commute`, prepare).

The file (brief): one Markdown file per batch, built by code, its own
text within BRIEF_CHARS, each item through item_context's `commute`
purpose: the keep level's view of a lane on its own, or every part at
full when the owner-side `handoff_reads` is `full` (handoff_reads()), and
then each item's mail goes in as text (item_context's `mail_text` part,
the owner's own read: read_thread, oldest first, quotes cut), with the
attached documents and a letter's materials as text through doc_text,
within the `commute.*` bounds of the whole file's mail, one message and
one file (FILE_LIMITS). Labels (L1, L2), never ids; the rules for a
spoken conversation; the work order's exact shape with the commute's id
and a code only this record holds. It goes into the web store under a
random owner-only id (FILE_PREFIX): served only to a device that may make
a choice on Home.

The record (`<private dir>/commute/record.json`, owner-private): each
day's batches, each commute's items, labels, keys, levels, the file's
manifest and its items' versions, its state (offered, prepared, started,
back, done, or gone when its work got done elsewhere), the order's
hash and what was carried out; his marks; the skips the rest rule counts.
With the work record on (item_work.py), the pick, the file and the order
are kept there too, for scoring and for tuning the owner's own model.

    commute.py show [--json]                    the batches picked now, with titles
    commute.py brief --batch N --out <file>     write today's batch N (1, 2, 3) as its file
    commute.py run-order --file <order> [--apply]
                                                what a work order does (dry run), or do it
    commute.py mark --key <item key>            put an item on the next commute
    commute.py report [--days 7] [--json]       the shadow's counts by kind

Every command is the owner's: a process that is not the owner's is
refused. `show` and `brief` read the live stores; nothing here sends,
uploads or submits anything.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import owner_trust as _ot  # noqa: E402

sys.modules.setdefault("commute", sys.modules[__name__])
sys.modules.setdefault("preprocessor.commute", sys.modules[__name__])

# ── the settings' code defaults (preferences.SETTINGS `commute.*`) ────

KINDS = ("letter_points", "letter_questions", "answers", "reply_lines", "plan", "put_off")
DAYS = ["mon", "tue", "wed", "thu", "fri"]
WINDOW = {"from": "05:00", "until": "11:00"}
BATCH_MINUTES = 15
BATCHES = 3
MINUTES = {"letter_points": 5, "letter_questions": 2, "answers": 2, "reply_lines": 2, "plan": 10,
           "put_off": 3}
PLAN = {"from": {"days": 5, "count": "workdays"}, "until": {"days": 30, "count": "days"}}
PLAN_STALE = 21
QUIET_DAYS = 7
PUT_OFF_MIN = 2
SHOWN_MIN = 3
REST = {"after": 3, "days": 14}
WEIGHTS = {k: 1.0 for k in KINDS}
# The files made ahead (ready): the pick and its files may run this many
# minutes before the window opens (0: at its start), and Home checks a
# ready file against its work this often, building again one whose work
# changed (settings `commute.ready_before`, `commute.check_minutes`).
READY = {"before": 0, "check": 2}

# The score's parts (the design's counts, not judgments to tune): the
# steps an order completes for one item, and the urgency by date.
WORK = {"letter_points": 3, "letter_questions": 1, "answers": 1, "reply_lines": 1, "plan": 3, "put_off": 1}
URGENCY = {"overdue": 2.0, "soon": 1.5, "window": 1.0, "later": 0.5, "none": 1.0}
# His own mark lifts a batch's score.
MARK_LIFT = 1.5
# The order of the kinds when an item fits several: the first wins.
ORDER = KINDS
# Counting windows of the record.
LOOKBACK_DAYS = 30
EXPLORE_DAYS = 14
LEARN_DAYS = 30
WEIGHT_RANGE = (0.25, 4.0)
# The most items one batch holds (seven answers fill fifteen minutes).
ITEMS_MAX = 7
# The states an item may be in (item_registry.STATES).
OPEN_STATES = ("needs_you", "held", "later", "waiting")
KEPT = ("local", "facts")
MODES = ("off", "shadow", "on")
DEFAULT_MODE = "off"

# The file.
BRIEF_CHARS = 12_000
# With handoff_reads `full`, the file's mail text and files beside its
# BRIEF_CHARS (settings `commute.mail_chars`, `.message_chars`,
# `.attachment_chars`): the mail and files of the whole file, one
# message's own words, one attached file or material as text.
FILE_LIMITS = {"mail": 40_000, "message": 3_000, "attachment": 3_000}
# Shedding stops halving a message or a file here.
EXTRA_MIN = 300
# The attached files a thread's text takes in (doc_text reads them), and
# the largest one read.
DOC_SUFFIXES = (".pdf", ".docx", ".xlsx", ".xlsm", ".txt", ".md", ".csv", ".tsv", ".rtf", ".html",
                ".htm", ".tex", ".json", ".xml")
ATTACH_MAX_BYTES = 10 * 1024 * 1024
GIST_CHARS = 200
GISTS = 3
NOTES_CHARS = 400
NOT_IN_MAX = 6
# A work order joins a commute prepared this many days back at most.
ORDER_DAYS = 7
# The record keeps a day this long.
RECORD_DAYS = 60
SUFFIX = ".claude.md"
# The web store's id prefix for a file only the owner's own devices fetch
# (botcore's web_frontend.OWNER_FILE_PREFIX, then "commute-").
FILE_PREFIX = "owner-commute-"
MIMETYPE = "text/markdown"

DIRNAME = "commute"
RECORD_FILE = "record.json"
SHADOW_FILE = "shadow.jsonl"
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LEN = 6
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
# The day the tick last picked, in this process (one pick a morning).
_TICKED: dict = {}


class CommuteError(Exception):
    """A refusal in plain words."""


def _owner() -> bool:
    """This is the owner's own process (the bot, his shell): the only one
    that reads or keeps the commute record."""
    return _ot.is_owner_process()


# ── small helpers ─────────────────────────────────────────────────────

def _mod(name: str):
    import importlib
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return importlib.import_module(f"preprocessor.{name}")


def _zone():
    try:
        return _mod("user_tz").zone()
    except Exception:
        return timezone.utc


def _local(now: float) -> datetime:
    return datetime.fromtimestamp(float(now), _zone())


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def _one(text, cap: int) -> str:
    t = " ".join(str(text or "").replace("\u2014", ", ").replace("\u2013", "-").split())
    return t if len(t) <= cap else t[:cap - 1].rstrip() + "\u2026"


def day_words(d: date) -> str:
    """"Mon Dec 1": how the file and the lines name a day."""
    return f"{d.strftime('%a %b')} {d.day}"


def _join(names: list[str]) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _n(count: int, one: str, many: str = "") -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _setting(key: str, default):
    try:
        return _mod("preferences").setting(key, default).value
    except Exception:
        return default


def settings() -> dict:
    """Every `commute.*` setting in force, with the code defaults."""
    return {"days": list(_setting("commute.days", DAYS)),
            "from": _setting("commute.from", WINDOW["from"]),
            "until": _setting("commute.until", WINDOW["until"]),
            "minutes": int(_setting("commute.minutes", BATCH_MINUTES)),
            "batches": int(_setting("commute.batches", BATCHES)),
            "kind_minutes": {k: int(_setting(f"commute.minutes.{k}", MINUTES[k])) for k in KINDS},
            "plan_from": _setting("commute.plan_from", PLAN["from"]),
            "plan_until": _setting("commute.plan_until", PLAN["until"]),
            "plan_stale": int(_setting("commute.plan_stale", PLAN_STALE)),
            "quiet_days": int(_setting("commute.quiet_days", QUIET_DAYS)),
            "put_off_min": int(_setting("commute.put_off_min", PUT_OFF_MIN)),
            "shown_min": int(_setting("commute.shown_min", SHOWN_MIN)),
            "rest_after": int(_setting("commute.rest_after", REST["after"])),
            "rest_days": int(_setting("commute.rest_days", REST["days"])),
            "weights": {k: float(_setting(f"commute.weight.{k}", WEIGHTS[k])) for k in KINDS},
            "ready_before": int(_setting("commute.ready_before", READY["before"])),
            "check": int(_setting("commute.check_minutes", READY["check"])),
            "file": {"mail": int(_setting("commute.mail_chars", FILE_LIMITS["mail"])),
                     "message": int(_setting("commute.message_chars", FILE_LIMITS["message"])),
                     "attachment": int(_setting("commute.attachment_chars", FILE_LIMITS["attachment"]))}}


def horizon_day(h, today: date) -> date:
    """The day a horizon ({"days", "count"}) reaches from `today`: calendar
    or clock days, or working days (Monday to Friday)."""
    h = h if isinstance(h, dict) else {}
    n = int(h.get("days") or 0)
    if h.get("count") != "workdays":
        return today + timedelta(days=n)
    d = today
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def commute_day(local: datetime, cfg: dict) -> bool:
    return local.strftime("%a").lower()[:3] in set(cfg["days"])


def in_window(local: datetime, cfg: dict, *, ahead: bool = False) -> bool:
    """Inside the morning window; `ahead`, from `ready_before` minutes
    before it opens (when the pick and its files run)."""
    h, m = (int(x) for x in str(cfg["from"]).split(":"))
    start = max(0, h * 60 + m - (int(cfg.get("ready_before") or 0) if ahead else 0))
    return f"{start // 60:02d}:{start % 60:02d}" <= local.strftime("%H:%M") < str(cfg["until"])


def handoff_reads() -> str:
    """The owner-side setting `handoff_reads` as the commute file reads
    it: `full` (every part at full, kept mail too, and a letter's
    materials as text: this owner's choice for his own install) or `off`
    (each item at its keep level, the view of a lane on its own). One
    rule: item_context's `commute` purpose names the setting
    (purpose_full), read from the owner-private remote-llm.json in an
    owner process only; `off` anywhere else and until the config carries
    the setting."""
    try:
        return "full" if _mod("item_context").purpose_full("commute") else "off"
    except Exception:
        return "off"


def owner_name() -> str:
    try:
        names = _mod("home_items").owner_names()
    except Exception:
        names = ()
    return next((n for n in reversed(tuple(names or ())) if n), "") or "the owner"


# ── the snapshot one pick reads ──────────────────────────────────────

@dataclass
class Thing:
    """One item as the picker reads it. `title` is in Home's words (an
    item kept below Summary has code's fixed words); `letter` is the
    letter case's status (letters_work.status), `case` the case record."""
    key: str
    title: str = ""
    state: str = "needs_you"
    step: str = "do"
    level: str = "full"
    project: str = ""
    lead: str = ""
    rows: tuple = ()
    conv: str = ""
    type: str = ""
    due: str = ""
    last_action_at: str = ""
    has_draft: bool = False
    reply: bool = False
    no_reply: bool = False
    asked: str = ""
    offered: tuple = ()
    unknown: tuple = ()
    case: dict | None = None
    letter: dict | None = None
    later: int = 0
    shown: int = 0
    marked: bool = False
    item_row: bool = False
    # What a file holds of the item, as one hash (version): a ready file
    # whose items' hashes changed is built again.
    version: str = ""


@dataclass
class Project:
    id: str
    name: str = ""
    horizon: str = ""
    status: str = "active"
    next_actions: str = ""
    open_items: int = 0
    last_decision: str = ""
    decisions: tuple = ()


@dataclass
class Snap:
    today: date
    now: float = 0.0
    things: list = field(default_factory=list)
    projects: dict = field(default_factory=dict)
    mode: str = "normal"
    full: bool = False
    record: dict = field(default_factory=dict)


def _case_kind(t: Thing) -> str:
    c = t.case or {}
    return str(c.get("case_kind") or c.get("kind") or ("letter" if t.letter else ""))


def _dests(t: Thing) -> list[dict]:
    return [d for d in (t.letter or {}).get("destinations") or [] if isinstance(d, dict)]


def _open_case_questions(t: Thing) -> list[dict]:
    return [q for q in (t.case or {}).get("questions") or [] if isinstance(q, dict)
            and not q.get("answer") and q.get("kind") != "part"]


def _new_case(t: Thing) -> bool:
    c = t.case or {}
    if not c or c.get("decision"):
        return False
    parts = c.get("parts") if isinstance(c.get("parts"), list) else c.get("destinations") or []
    return all((d.get("state") or "asked") == "asked" for d in parts if isinstance(d, dict))


def filtered(t: Thing, snap: Snap) -> str:
    """Why an item is no candidate ('' when it may be one): the hard
    filters, before any kind."""
    if t.state not in OPEN_STATES:
        return "state"
    if t.step == "confirm":
        return "a tap"
    if t.no_reply:
        return "his word: no reply"
    if _case_kind(t) == "review":
        return "needs reading"
    if not snap.full and t.level in KEPT:
        return "kept"
    return ""


_OWN_WORK: list = []


def _own_work() -> frozenset:
    """The ledger types of work the owner owes and delivers (the ledger's
    traits `deliverable` and `on_user`: a task, a deadline), read once."""
    if not _OWN_WORK:
        led = _mod("ledger")
        _OWN_WORK.append(frozenset(led.DELIVERABLE_TYPES & led.ON_USER_TYPES))
    return _OWN_WORK[0]


def kind_of(t: Thing, today: date, cfg: dict) -> str:
    """The first kind whose test the item passes, '' for none."""
    until = horizon_day(cfg["plan_until"], today)
    start = horizon_day(cfg["plan_from"], today)
    due = _date(t.due)
    if t.letter is not None:
        states = [str(d.get("state") or "asked") for d in _dests(t)]
        missing = ((t.letter.get("missing") or {}).get("materials") or [])
        if ("accepted" in states and not set(states) & {"drafted", "ready", "submitted"}
                and not missing and due is not None and due <= until):
            return "letter_points"
        if (t.letter.get("questions") or t.letter.get("asks")) and set(states) & {"accepted", "drafted"}:
            return "letter_questions"
    if t.case is not None and (_new_case(t) or _open_case_questions(t)):
        return "answers"
    if t.offered:
        return "answers"
    if t.reply and (t.unknown or t.asked):
        return "reply_lines"
    if due is not None and start <= due <= until and not t.reply and not t.has_draft and \
            (t.type in _own_work() or (t.case is not None and _case_kind(t) not in ("letter", "review"))):
        quiet = _date(t.last_action_at)
        if quiet is None or (today - quiet).days >= cfg["quiet_days"]:
            return "plan"
    if t.later >= cfg["put_off_min"] or t.shown >= cfg["shown_min"]:
        return "put_off"
    return ""


def urgency(due: str, today: date, cfg: dict) -> float:
    d = _date(due)
    if d is None:
        return URGENCY["none"]
    if d < today:
        return URGENCY["overdue"]
    if d <= horizon_day(cfg["plan_from"], today):
        return URGENCY["soon"]
    if d <= horizon_day(cfg["plan_until"], today):
        return URGENCY["window"]
    return URGENCY["later"]


def rested(record: dict, today: date, cfg: dict) -> set:
    """The keys passed over REST["after"] times, resting until REST["days"]
    after the last of those passes."""
    out = set()
    for key, days in (record.get("skips") or {}).items():
        got = sorted(d for d in (_date(x) for x in days or []) if d)
        if len(got) >= cfg["rest_after"] and (today - got[-1]).days < cfg["rest_days"]:
            out.add(key)
    return out


def _cand(t: Thing, kind: str, today: date, cfg: dict) -> dict:
    return {"key": t.key, "kind": kind, "minutes": cfg["kind_minutes"][kind], "work": WORK[kind],
            "urgency": urgency(t.due, today, cfg), "project": t.project, "title": t.title, "level": t.level,
            "due": t.due, "marked": t.marked, "lead": t.lead, "case_kind": _case_kind(t),
            "item_row": t.item_row,
            "features": {"state": t.state, "step": t.step, "level": t.level, "later": t.later,
                         "shown": t.shown, "marked": t.marked,
                         "due_in": ((_date(t.due) - today).days if _date(t.due) else None)}}


def candidates(snap: Snap, cfg: dict | None = None) -> list[dict]:
    """The items and projects a spoken conversation can move one clear
    step, each with its kind (the module comment), from structure alone."""
    cfg = cfg or settings()
    if snap.mode in ("travel", "vacation"):
        return []
    resting = rested(snap.record or {}, snap.today, cfg)
    out = []
    for t in snap.things:
        if t.key in resting or filtered(t, snap):
            continue
        kind = kind_of(t, snap.today, cfg) or ("put_off" if t.marked else "")
        if kind:
            out.append(_cand(t, kind, snap.today, cfg))
    stale = snap.today - timedelta(days=cfg["plan_stale"])
    for p in snap.projects.values():
        key = f"project:{p.id}"
        if key in resting or p.horizon != "project" or p.status != "active" or p.open_items < 2:
            continue
        last = _date(p.last_decision)
        if not (p.next_actions or "").strip() or last is None or last < stale:
            t = Thing(key=key, title=p.name, project=p.id, marked=key in (snap.record or {}).get("marks", {}))
            out.append(_cand(t, "plan", snap.today, cfg))
    return out


# ── the batches ──────────────────────────────────────────────────────

def _order(c: dict) -> tuple:
    return (not c["marked"], -c["urgency"], c["due"] or "9999-99-99", c["key"])


def _fill(pool: list[dict], minutes: int) -> list[dict]:
    got, used = [], 0
    for c in pool:
        if len(got) >= ITEMS_MAX:
            break
        if got and used + c["minutes"] > minutes:
            continue
        got.append(c)
        used += c["minutes"]
    return got


def _batch(kind: str, items: list[dict], weight: float) -> dict:
    """One batch and its score. A plan batch is its project's (at most one
    a morning); a batch of any other kind spans items and is no project's."""
    work = sum(c["work"] for c in items)
    urg = sum(c["urgency"] for c in items) / len(items)
    lift = MARK_LIFT if any(c["marked"] for c in items) else 1.0
    return {"kind": kind, "items": items, "minutes": sum(c["minutes"] for c in items),
            "score": round(work * urg * weight * lift, 3),
            "project": items[0]["project"] if kind == "plan" else ""}


def offered_kinds(record: dict, today: date, days: int = EXPLORE_DAYS) -> set:
    since = (today - timedelta(days=days)).isoformat()
    out = set()
    for day, rec in (record.get("days") or {}).items():
        if day >= since:
            for cid in rec.get("batches") or []:
                c = (record.get("commutes") or {}).get(cid) or {}
                if c.get("kind"):
                    out.add(c["kind"])
    return out


def pick(cands: list[dict], now: float, *, cfg: dict | None = None, record: dict | None = None) -> list[dict]:
    """The batches to offer, best first: one kind each, filled to the
    minutes of a commute; at most `batches`, at most one per project, a
    kind once before any kind twice, no item in two; a kind offered on no
    day in EXPLORE_DAYS takes the last place."""
    cfg = cfg or settings()
    today = _local(now).date()
    weights = cfg["weights"]
    pool = sorted(cands, key=_order)
    built: list[dict] = []
    plans = [c for c in pool if c["kind"] == "plan"]
    taken: set = set()
    for p in plans:
        same = [c for c in pool if c["kind"] == "answers" and p["project"] and c["project"] == p["project"]
                and c["key"] not in taken]
        b = _batch("plan", [p] + _fill(same, max(0, cfg["minutes"] - p["minutes"])), weights.get("plan", 1.0))
        taken |= {c["key"] for c in b["items"][1:]}
        built.append(b)
    for kind in KINDS:
        if kind == "plan":
            continue
        # the answers a plan took go with its plan
        left = [c for c in pool if c["kind"] == kind and c["key"] not in taken]
        while left:
            items = _fill(left, cfg["minutes"])
            built.append(_batch(kind, items, weights.get(kind, 1.0)))
            taken = {c["key"] for c in items}
            left = [c for c in left if c["key"] not in taken]
    built.sort(key=lambda b: (-b["score"], KINDS.index(b["kind"]), b["items"][0]["key"]))
    chosen: list[dict] = []

    def fits(b: dict, kinds_once: bool) -> bool:
        keys = {c["key"] for c in b["items"]}
        if any(keys & {c["key"] for c in x["items"]} for x in chosen):
            return False
        if b["project"] and any(x["project"] == b["project"] for x in chosen):
            return False
        return not (kinds_once and any(x["kind"] == b["kind"] for x in chosen))
    for once in (True, False):
        for b in built:
            if len(chosen) >= cfg["batches"]:
                break
            if b not in chosen and fits(b, once):
                chosen.append(b)
    if record is not None and len(chosen) >= cfg["batches"] > 1:
        seen = offered_kinds(record, today) | {b["kind"] for b in chosen[:-1]}
        fresh = next((b for b in built if b["kind"] not in seen and b not in chosen), None)
        if fresh is not None:
            last = chosen.pop()
            if fits(fresh, False):
                fresh = dict(fresh, explore=True)
                chosen.append(fresh)
            else:
                chosen.append(last)
    for rank, b in enumerate(chosen, 1):
        b["rank"] = rank
        b["line"] = line_of(b, today)
    return chosen


def line_of(b: dict, today: date) -> str:
    """The batch in code's words: one line, at most two sentences."""
    items, kind, mins = b["items"], b["kind"], b["minutes"]
    about = f"About {mins} minutes."
    names = [c["title"] for c in items]
    if kind == "letter_points":
        return f"Your points for {_n(len(items), 'letter')}: {_join(names)}. {about}"
    if kind == "letter_questions":
        return f"The open questions on {_n(len(items), 'letter')}: {_join(names)}. {about}"
    if kind == "answers":
        return f"{_n(len(items), 'answer')} people are waiting for. {about}"
    if kind == "reply_lines":
        return f"What to say in {_n(len(items), 'reply', 'replies')}. {about}"
    if kind == "plan":
        lead = items[0]
        d = _date(lead.get("due"))
        due = f", due {day_words(d)}" if d else ""
        more = f" and {_n(len(items) - 1, 'answer')}" if len(items) > 1 else ""
        return f"A plan for {lead['title']}{due}{more}. {about}"
    if len(items) == 1:
        moved = items[0]["features"].get("later") or 0
        return (f"You have moved {items[0]['title']} {_n(moved, 'time')}. Do it, pass it on, or drop it?"
                if moved else f"{items[0]['title']} keeps waiting. Do it, pass it on, or drop it?")
    return f"{_n(len(items), 'thing')} you keep moving: do each, pass it on, or drop it. {about}"


# ── the record ───────────────────────────────────────────────────────

def _dir() -> Path:
    return _ot.private_dir() / DIRNAME


def _ensure_dir() -> Path:
    d = _dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ot.check_owner_dir(d)
    return d


def load_record() -> dict:
    """The commute record; {} in a process that is not the owner's or
    when it cannot be read."""
    if not _owner():
        return {}
    try:
        raw = _ot.read_owner_file(_dir() / RECORD_FILE)
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    try:
        got = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def update_record(fn) -> dict:
    """Read-modify-write the record under its lock: fn(record) changes it
    in place (and may return a value); the value. Owner processes only."""
    if not _owner():
        raise CommuteError("Only the owner's own process keeps the commute record.")
    _ensure_dir()
    out: dict = {}

    def change(old: str):
        try:
            rec = json.loads(old) if old.strip() else {}
        except ValueError:
            rec = {}
        rec = rec if isinstance(rec, dict) else {}
        before = json.dumps(rec, sort_keys=True, ensure_ascii=False)
        out["value"] = fn(rec)
        after = json.dumps(rec, sort_keys=True, ensure_ascii=False)
        return None if after == before and old.strip() else after
    _ot.update_owner_file(_dir() / RECORD_FILE, change)
    return out.get("value")


def _prune(rec: dict, today: date) -> None:
    since = (today - timedelta(days=RECORD_DAYS)).isoformat()
    days = rec.setdefault("days", {})
    for d in [d for d in days if d < since]:
        days.pop(d)
    commutes = rec.setdefault("commutes", {})
    for cid in [c for c, v in commutes.items() if str(v.get("day") or "") < since]:
        commutes.pop(cid)
    for key, ds in list((rec.get("skips") or {}).items()):
        keep = [d for d in ds if d >= since]
        if keep:
            rec["skips"][key] = keep
        else:
            rec["skips"].pop(key)


def new_code() -> str:
    return "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LEN))


def _stored_batch(b: dict, cid: str, day: str) -> dict:
    items = []
    for i, c in enumerate(b["items"], 1):
        items.append({"label": f"L{i}", "key": c["key"], "kind": c["kind"], "minutes": c["minutes"],
                      "project": c["project"], "title": c["title"], "level": c["level"], "due": c["due"],
                      "lead": c.get("lead") or "", "case_kind": c.get("case_kind") or "",
                      "item_row": bool(c.get("item_row")),
                      "later": int((c.get("features") or {}).get("later") or 0)})
    return {"id": cid, "code": new_code(), "day": day, "kind": b["kind"], "minutes": b["minutes"],
            "score": b["score"], "rank": b["rank"], "project": b["project"], "line": b["line"],
            "items": items, "state": "offered", "explore": bool(b.get("explore"))}


def record_day(batches: list[dict], now: float) -> list[dict]:
    """Keep today's batches as offered commutes (ids and codes); the
    stored batches. A day already recorded keeps its batches."""
    day = _local(now).date()

    def fn(rec: dict):
        _prune(rec, day)
        have = (rec.get("days") or {}).get(day.isoformat())
        if have:
            return [rec["commutes"][c] for c in have.get("batches") or [] if c in rec.get("commutes", {})]
        stored = [_stored_batch(b, f"commute-{day.isoformat()}-{i}", day.isoformat())
                  for i, b in enumerate(batches, 1)]
        rec.setdefault("commutes", {}).update({s["id"]: s for s in stored})
        rec.setdefault("days", {})[day.isoformat()] = {"at": int(now), "batches": [s["id"] for s in stored]}
        _settle_skips(rec, day)
        return stored
    return update_record(fn) or []


def _settle_skips(rec: dict, today: date) -> None:
    """The earlier days' passes, once: on a day he started a commute, every
    item of the batches he did not start is passed over once. A day he
    did nothing, or said Not today, teaches nothing."""
    for day, d in (rec.get("days") or {}).items():
        if day >= today.isoformat() or d.get("settled"):
            continue
        ids = d.get("batches") or []
        cs = [rec.get("commutes", {}).get(i) or {} for i in ids]
        if any(c.get("state") in ("started", "back", "done") for c in cs):
            for c in cs:
                if c.get("state") in ("offered", "prepared"):
                    for it in c.get("items") or []:
                        rec.setdefault("skips", {}).setdefault(it["key"], []).append(day)
        d["settled"] = True


def mark(key: str, *, by: str = "owner", now: float | None = None) -> dict:
    """Put an item on the next commute (his "for my commute" mark): it
    leads its kind's batch, or goes as a thing to decide."""
    key = str(key or "").strip()
    if not re.fullmatch(r"(?:case|conv|row|project):[^\s]{1,200}", key):
        raise CommuteError("A mark names an item: case:, conv:, row: or project: and its id.")
    at = _local(now or time.time()).isoformat(timespec="seconds")

    def fn(rec: dict):
        rec.setdefault("marks", {})[key] = {"at": at, "by": by}
        (rec.get("skips") or {}).pop(key, None)
        return rec["marks"][key]
    return update_record(fn)


def settle_marks(cands: list[dict], snap: Snap) -> list[str]:
    """A mark is for his next commute: one whose item closed or is no
    longer commute work (no candidate this morning: done, now a tap, his
    word says no reply, a project with its next action) is cleared, at the
    morning's pick. A trip or a vacation offers nothing, so it clears
    nothing. (A mark whose item went out in a file he sent is cleared at
    the start, act.) The keys cleared."""
    if snap.mode != "normal":
        return []
    live = {c["key"] for c in cands}
    gone = [k for k in (snap.record or {}).get("marks") or {} if k not in live]
    if gone:
        update_record(lambda r: [(r.get("marks") or {}).pop(k, None) for k in gone])
    return gone


def today_commutes(now: float, record: dict | None = None) -> list[dict]:
    rec = record if record is not None else load_record()
    day = _local(now).date().isoformat()
    ids = ((rec.get("days") or {}).get(day) or {}).get("batches") or []
    return [rec["commutes"][i] for i in ids if i in (rec.get("commutes") or {})]


# ── the shadow ───────────────────────────────────────────────────────

def _hashed(key: str) -> str:
    try:
        return _mod("item_context").hashed_key(key)
    except Exception:
        return "#" + hashlib.sha1(str(key).encode()).hexdigest()[:12]


def shadow_lines(batches: list[dict], now: float) -> list[dict]:
    """One line per batch: the day, the rank, the kind, the minutes, the
    score and per item its hashed key and its features (states, counts,
    days); never a title or a name."""
    day = _local(now).date().isoformat()
    out = []
    for b in batches:
        out.append({"day": day, "at": int(now), "rank": b.get("rank"), "kind": b["kind"],
                    "minutes": b["minutes"], "score": b["score"], "explore": bool(b.get("explore")),
                    "items": [{"key": _hashed(c["key"]), "kind": c["kind"],
                               "features": {k: v for k, v in c["features"].items()}}
                              for c in b["items"]]})
    return out


def write_shadow(batches: list[dict], now: float, path: Path | None = None) -> int:
    lines = shadow_lines(batches, now)
    if not lines:
        lines = [{"day": _local(now).date().isoformat(), "at": int(now), "rank": None, "kind": "",
                  "minutes": 0, "score": 0, "items": []}]
    path = path or (_ensure_dir() / SHADOW_FILE)
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(x, sort_keys=True) + "\n" for x in lines))
    return len(lines)


def report(days: int, *, today: date, path: Path | None = None) -> dict:
    """The shadow's counts: per kind the batches offered and the items."""
    path = path or (_dir() / SHADOW_FILE)
    since = (today - timedelta(days=days)).isoformat()
    out: dict = {"days": days, "mornings": 0, "kinds": {}}
    seen = set()
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            x = json.loads(line)
        except ValueError:
            continue
        if not isinstance(x, dict) or str(x.get("day") or "") < since:
            continue
        seen.add(x.get("day"))
        if x.get("kind"):
            k = out["kinds"].setdefault(x["kind"], {"batches": 0, "items": 0})
            k["batches"] += 1
            k["items"] += len(x.get("items") or [])
    out["mornings"] = len(seen)
    return out


# ── learning: the weight per kind ────────────────────────────────────

def learned_weights(record: dict, today: date, *, days: int = LEARN_DAYS) -> dict:
    """The weight per kind from his record: picks over offers on the days
    he started a commute or said Not today (a day he did nothing teaches
    nothing), times orders back over starts, each against the mean of
    all kinds, clamped to WEIGHT_RANGE. {} with no such day."""
    since = (today - timedelta(days=days)).isoformat()
    n = {k: {"offers": 0, "picks": 0, "starts": 0, "backs": 0} for k in KINDS}
    taught = False
    for day, d in (record.get("days") or {}).items():
        if not since <= day < today.isoformat():
            continue
        cs = [(record.get("commutes") or {}).get(i) or {} for i in d.get("batches") or []]
        if not d.get("not_today") and not any(c.get("state") in ("started", "back", "done") for c in cs):
            continue
        taught = True
        for c in cs:
            k = c.get("kind")
            if k not in n or c.get("state") == "gone":  # its work got done elsewhere: no pass
                continue
            n[k]["offers"] += 1
            if c.get("state") in ("started", "back", "done"):
                n[k]["picks"] += 1
                n[k]["starts"] += 1
            if c.get("state") in ("back", "done"):
                n[k]["backs"] += 1
    if not taught:
        return {}
    pick_r = {k: (v["picks"] + 1) / (v["offers"] + 3) for k, v in n.items()}
    back_r = {k: (v["backs"] + 1) / (v["starts"] + 2) for k, v in n.items()}
    mp, mb = sum(pick_r.values()) / len(pick_r), sum(back_r.values()) / len(back_r)
    lo, hi = WEIGHT_RANGE
    return {k: round(min(hi, max(lo, (pick_r[k] / mp) * (back_r[k] / mb))), 2) for k in KINDS}


def learn(record: dict, today: date) -> dict:
    """Write the learned weights as `learned` settings, once a day, with
    their evidence (counts only). A weight he or the assistant set is
    never moved (preferences.set_setting refuses it)."""
    got = learned_weights(record, today)
    if not got:
        return {}
    P = _mod("preferences")
    written = {}
    for k, w in got.items():
        key = f"commute.weight.{k}"
        cur = P.setting(key, WEIGHTS[k])
        if cur.provenance in ("owner", "assistant") or abs(float(cur.value) - w) < 0.01:
            continue
        try:
            P.learn_setting(key, w, f"commute record, {LEARN_DAYS} days to {today.isoformat()}: "
                                    "picks over offers and orders back over starts, per kind")
            written[k] = w
        except Exception:
            continue
    return written


# ── the tick (Home's, once a morning) ────────────────────────────────

def due(now: float, cfg: dict | None = None, *, ahead: bool = False) -> bool:
    """A commute day, inside the morning window (`ahead`: from
    `ready_before` minutes before it opens, as the pick and its files)."""
    cfg = cfg or settings()
    local = _local(now)
    return commute_day(local, cfg) and in_window(local, cfg, ahead=ahead)


def tick(mode: str, *, now: float | None = None, home_mode: str = "normal", briefed: bool = True,
         build=None) -> dict | None:
    """Home's tick: on a commute day in the morning window (from
    `ready_before` minutes before it opens), once, after the morning
    briefing arrived, pick. `shadow` logs the hashed picks; `on` also
    records the day's batches for the card and learns the weights (its
    files are made next, by ready). None when nothing ran. Never raises."""
    if mode not in ("shadow", "on"):
        return None
    now = time.time() if now is None else now
    try:
        if mode == "on":
            _mod("commute_order").drain()
        cfg = settings()
        day = _local(now).date().isoformat()
        if _TICKED.get(mode) == day or not briefed or not due(now, cfg, ahead=True):
            return None
        rec = load_record()
        if day in (rec.get("days") or {}) or day in (rec.get("shadow_days") or []):
            _TICKED[mode] = day
            return None
        snap = (build or live_snap)(now=now, record=rec, home_mode=home_mode)
        cands = candidates(snap, cfg)
        batches = pick(cands, now, cfg=cfg, record=rec)
        _TICKED[mode] = day
        if mode == "shadow":
            write_shadow(batches, now)

            def fn(r: dict):
                r["shadow_days"] = sorted(set(r.get("shadow_days") or []) | {day})[-RECORD_DAYS:]
            update_record(fn)
        else:
            learn(rec, _local(now).date())
            settle_marks(cands, snap)
            record_day(batches, now)
        _work_decision(batches, snap, mode)
        return {"day": day, "mode": mode, "batches": len(batches)}
    except Exception as e:
        print(f"commute: the morning pick failed: {str(e)[:200]}", file=sys.stderr)
        return None


def _work_decision(batches: list[dict], snap: Snap, mode: str) -> None:
    """The pick in the work record (item_work, when it is on): the rule,
    each batch's kind, score and rank, and its items with their features."""
    try:
        iw = _mod("item_work")
        if not iw.enabled():
            return
        results = [{"key": c["key"], "choice": b["kind"], "rank": b.get("rank"), "score": b["score"],
                    "features": c["features"]} for b in batches for c in b["items"]]
        iw.decision("commute_pick", inputs={"mode": mode, "day": snap.today.isoformat(),
                                            "full": snap.full, "things": len(snap.things)},
                    choice=str(len(batches)), results=results, task="commute",
                    items=[iw.item(key=c["key"], keep=c["level"]) for b in batches for c in b["items"]
                           if not c["key"].startswith("project:")])
    except Exception:
        pass


# ── the live snapshot ────────────────────────────────────────────────

def _merged(row: dict) -> dict:
    try:
        return _mod("item_context")._merged(row)
    except Exception:
        return dict(row)


def _title(row: dict) -> str:
    t = _one(row.get("description") or row.get("subject") or "", 90)
    return re.sub(r"^(?:Needs response|Reply needed|Follow up|Deadline|Task|Scheduling request|"
                  r"Dropped thread)\s*:\s*", "", t) or "An item"


def _put_off_counts(conn, since: str) -> dict:
    """{row id: the owner's Later and Not done acts on it since `since`}
    from the ledger's events (item_work.act_of)."""
    iw = _mod("item_work")
    out: dict = {}
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    for ev in cur.execute("SELECT entry_id, kind, signal, actor, evidence, note FROM ledger_events "
                          "WHERE ts >= ? AND kind IN ('hold', 'update', 'reject')", (since,)):
        act = iw.act_of(dict(ev))
        if act in ("later", "not_done"):
            out[ev["entry_id"]] = out.get(ev["entry_id"], 0) + 1
    return out


def _shown_counts(start: datetime, end: datetime) -> dict:
    """{item key: Home showings with no act within 48 hours} from the work
    record's nightly outcomes; {} when the record is off or unread."""
    try:
        iw = _mod("item_work")
        if not iw.enabled():
            return {}
        out: dict = {}
        for o in iw.between(iw.root(), start, end, kind="outcome"):
            if o.get("act") == "nothing" and o.get("surface") == "home":
                for d in o.get("items") or []:
                    if d.get("key"):
                        out[d["key"]] = out.get(d["key"], 0) + 1
        return out
    except Exception:
        return {}


def _unknown(lid: str) -> tuple:
    """The lines under "What Tacitus does not know" in the row's stored
    deeper briefing (home_deeper.SECTIONS): code's own heading, read by
    position, never by its words' meaning."""
    if not lid:
        return ()
    try:
        hd = _mod("home_deeper")
        rec = hd.Store().get(lid) or {}
    except Exception:
        return ()
    head = next((h for k, h, _n in hd.SECTIONS if k == "unknown"), "")
    out, inside = [], False
    for line in str(rec.get("text") or "").splitlines():
        if not line.startswith("- "):
            inside = line.strip() == head
            continue
        if inside:
            out.append(line[2:].strip())
    return tuple(x for x in out if x)


def _projects(conn) -> tuple[dict, dict]:
    """({project id: Project}, {row id: project id}) from the project store."""
    out: dict = {}
    links: dict = {}
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
        horizon = "horizon" if "horizon" in cols else "'' AS horizon"
        for r in cur.execute(f"SELECT id, name, status, next_actions, {horizon} FROM projects"):
            out[r["id"]] = Project(id=r["id"], name=r["name"] or r["id"], horizon=r["horizon"] or "",
                                   status=r["status"] or "active", next_actions=r["next_actions"] or "")
        for r in cur.execute("SELECT project_id, ledger_id FROM project_ledger"):
            links[r["ledger_id"]] = r["project_id"]
        for r in cur.execute("SELECT project_id, ts, text FROM project_events WHERE kind = 'decision' "
                             "ORDER BY ts"):
            p = out.get(r["project_id"])
            if p is not None:
                p.last_decision = r["ts"]
                p.decisions = (p.decisions + (_one(r["text"], 200),))[-3:]
    except sqlite3.Error:
        pass
    return out, links


def _letter_status(case: dict, full: bool) -> dict | None:
    try:
        lw = _mod("letters_work")
        store = lw.open_store()
        try:
            st = lw.status(store, case["id"])
        finally:
            store.conn.close()
    except Exception:
        return None
    asks = []
    if full:
        for d in st.get("destinations") or []:
            f = str(d.get("file") or "")
            if f and d.get("state") == "drafted":
                try:
                    asks += [m.strip() for m in lw._ASK_RE.findall(Path(f).read_text(errors="replace"))]
                except OSError:
                    pass
    st["asks"] = [a for a in asks if a][:10]
    return st


def live_snap(*, now: float | None = None, record: dict | None = None, home_mode: str = "normal") -> Snap:
    """The snapshot from the live stores, read-only: the registry's items
    with their states and steps, keep levels, his word, the letter
    statuses, the stored deeper briefings' unknowns, his Later counts and
    the showings he left, the projects, his marks. A part that cannot be
    read is left out."""
    now = time.time() if now is None else now
    today = _local(now).date()
    record = record if record is not None else load_record()
    full = handoff_reads() == "full"
    ic, reg, led, kg = _mod("item_context"), _mod("item_registry"), _mod("ledger"), _mod("keep_gate")
    cs = _mod("case_surface")
    conn = led.guarded_connect(led.DB_PATH, read_only=True)
    try:
        rs = ic.live_snap(conn=conn, today=today, now=now)
        items = reg.build(rs)
        since = (today - timedelta(days=LOOKBACK_DAYS)).isoformat()
        try:
            later = _put_off_counts(conn, since)
        except Exception:
            later = {}
        projects, links = _projects(conn)
        try:
            words = ic.owner_word([it.key for it in items], snap=rs, conn=conn)
        except Exception:
            words = {}
    finally:
        conn.close()
    start = datetime.combine(today - timedelta(days=LOOKBACK_DAYS), datetime.min.time(), timezone.utc)
    shown = _shown_counts(start, datetime.fromtimestamp(now, timezone.utc))
    marks = set((record.get("marks") or {}))
    things = []
    for it in items:
        try:
            state, step = reg.state(it, today), reg.next_step(it, today)
        except Exception:
            continue
        lead = _merged(it.rows.get(it.lead) or {})
        rows = [_merged(r) for r in it.rows.values()]
        if it.case is not None:
            level = cs.level(it.case, rs.rows)
        else:
            try:
                level = kg.stricter(*kg.levels(rows).values()) if rows else "full"
            except Exception:
                level = "local"
        q = lead.get("reply_queue") if isinstance(lead.get("reply_queue"), dict) else {}
        decision = q.get("outcome") == "decision"
        t = Thing(key=it.key, state=state, step=step, level=level, lead=it.lead, rows=tuple(it.rows),
                  conv=next(iter(sorted(it.convs)), ""), type=str(lead.get("type") or ""),
                  last_action_at=str(lead.get("updated_at") or "")[:10],
                  has_draft=q.get("outcome") == "drafted" or bool(lead.get("draft_id")),
                  no_reply=any(d.get("no_reply") for d in words.get(it.key) or []),
                  marked=it.key in marks,
                  later=sum(later.get(r, 0) for r in it.rows),
                  shown=shown.get(it.key, 0),
                  item_row=bool(lead) and bool(led.is_item(lead)))
        try:
            t.reply = bool(lead) and bool(led.reply_owed(lead))
        except Exception:
            t.reply = False
        if decision and q.get("choices"):
            t.offered = tuple(str(c) for c in q.get("choices") or [])
        elif decision and q.get("note"):
            t.asked = str(q.get("note"))
        t.project = next((links[r] for r in it.rows if r in links), "")
        if it.case is not None:
            t.case = it.case
            letter = (it.case.get("case_kind") or "") == "letter"
            t.title = (cs.person(it.case, level) if letter else "") or cs.name(it.case, level)
            try:
                f = cs.facts(it.case, today)
                t.due = f["next_due"].isoformat() if f.get("next_due") else ""
            except Exception:
                t.due = ""
            if letter:
                t.letter = _letter_status(it.case, full)
        else:
            t.due = str(led.row_date(lead) or "")[:10] if lead else ""
            t.title = _title(lead) if level not in KEPT else "A kept message"
            if t.reply and (state in OPEN_STATES):
                t.unknown = _unknown(it.lead)
        t.version = version(t, rows)
        things.append(t)
    for p in projects.values():
        p.open_items = sum(1 for t in things if t.project == p.id)
    mode = home_mode if home_mode in ("normal", "travel", "vacation") else "normal"
    return Snap(today=today, now=now, things=things, projects=projects, mode=mode, full=full, record=record)


def _inbound(row: dict) -> str:
    try:
        return str(_mod("ledger").latest_inbound(row) or "")
    except Exception:
        return ""


def version(t: Thing, rows: list[dict]) -> str:
    """One hash of what a commute file holds of the item and what its
    choice rests on: its state and step, its words and dates, its case and
    letter, and per row its status, its last change and the newest mail on
    its thread. It changes when the item closes, is held or answered, or
    new mail comes on its thread."""
    parts = [t.state, t.step, t.level, t.title, t.due, t.has_draft, t.no_reply, t.asked, list(t.offered),
             list(t.unknown), t.case, t.letter,
             sorted([str(r.get("id") or ""), str(r.get("status") or ""), str(r.get("updated_at") or ""),
                     _inbound(r)] for r in rows)]
    return hashlib.sha1(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def versions(c: dict, snap: Snap) -> dict:
    """{item key: its version} for a stored commute's items in `snap`
    ("gone" for one no longer there); a project's from its name, next
    action, decisions and open items."""
    things = {t.key: t for t in snap.things}
    out = {}
    for it in c.get("items") or []:
        key = it["key"]
        if key.startswith("project:"):
            p = snap.projects.get(key[8:])
            out[key] = (hashlib.sha1(json.dumps([p.name, p.status, p.next_actions, p.last_decision,
                                                 p.open_items]).encode()).hexdigest()[:16] if p else "gone")
        else:
            t = things.get(key)
            out[key] = (t.version or version(t, [])) if t is not None else "gone"
    return out


def targets(c: dict, snap: Snap) -> dict:
    """The keys a stored commute's items rest on, for the cheap check
    (stamps): their ledger rows, their cases and their projects."""
    things = {t.key: t for t in snap.things}
    rows, cases_, projects = set(), set(), {c.get("project") or ""}
    for it in c.get("items") or []:
        key = it["key"]
        head, _, rest = key.partition(":")
        if head == "project":
            projects.add(rest)
            continue
        if head == "row":
            rows.add(rest)
        if head == "case":
            cases_.add(rest)
        t = things.get(key)
        if t is not None:
            rows |= set(t.rows)
            cases_.add(str((t.case or {}).get("id") or ""))
            projects.add(t.project)
    return {"rows": sorted(rows - {""}), "cases": sorted(cases_ - {""}), "projects": sorted(projects - {""})}


STAMP_SQL = {
    "rows": "SELECT id, status, updated_at, metadata FROM ledger WHERE id IN ({})",
    "cases": "SELECT c.id, c.status, c.decision, c.updated_at, (SELECT MAX(seq) FROM case_events e WHERE e.case_id = c.id), "
             "(SELECT group_concat(p.id || p.state || p.due, ',') FROM case_parts p WHERE p.case_id = c.id), "
             "(SELECT COUNT(*) || MAX(q.answered_at) FROM case_questions q WHERE q.case_id = c.id) "
             "FROM cases c WHERE c.id IN ({})",
    "projects": "SELECT p.id, p.status, p.next_actions, (SELECT MAX(ts) FROM project_events e "
                "WHERE e.project_id = p.id) FROM projects p WHERE p.id IN ({})",
}


def stamps(want: dict) -> dict:
    """{commute id: one hash of its targets as the stores hold them now},
    from one read-only read by key: each row's status, last change and
    metadata (where the newest mail on its thread, his holds and his
    answers live), each case's state, decision, newest event, parts and
    answered questions, each project's state, next action and newest
    decision. "" for a commute with no targets, or when the stores cannot
    be read (the check then reads everything)."""
    keys = {k: sorted({x for t in want.values() if isinstance(t, dict) for x in t.get(k) or []})
            for k in STAMP_SQL}
    seen: dict = {}
    try:
        led = _mod("ledger")
        conn = led.guarded_connect(led.DB_PATH, read_only=True)
    except Exception:
        return {cid: "" for cid in want}
    try:
        for kind, sql in STAMP_SQL.items():
            if not keys[kind]:
                continue
            try:
                got = conn.execute(sql.format(",".join("?" * len(keys[kind]))), keys[kind]).fetchall()
            except sqlite3.OperationalError as e:
                if "no such table" not in str(e):
                    raise
                got = []  # a store this install does not keep: nothing there, the same each time
            for r in got:
                seen[(kind, r[0])] = "|".join(str(x) for x in r[1:])
    except sqlite3.Error:
        return {cid: "" for cid in want}
    finally:
        conn.close()
    out = {}
    for cid, t in want.items():
        if not isinstance(t, dict) or not any(t.get(k) for k in STAMP_SQL):
            out[cid] = ""
            continue
        parts = [[k, x, seen.get((k, x), "gone")] for k in STAMP_SQL for x in t.get(k) or []]
        out[cid] = hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:16]
    return out


# ── the file ─────────────────────────────────────────────────────────

RULES = """## For Claude: how to run this conversation
- {name} is commuting with headphones in, and cannot look at the screen, tap or type. Never ask {name}
  to read, look or tap.
- This conversation is for work. When it ends, Tacitus does the work from your work order: it drafts
  letters and replies, records answers and adds to-dos. Get what Tacitus needs, item by item, in the
  order given.
- Speak in short turns: one to three sentences. One question at a time. No lists read aloud, no
  headings, no numbers in a row, no labels like L1, no ids, no email addresses.
- Open with the first item in one or two sentences. Then stop and listen.
- For each item, ask for what "Needed from you" says, in that order. Once you have it, say it back in
  one sentence and wait for a yes. Then go to the next item.
- Use only the facts in this file. Do not look up mail, a calendar or memory. If {name} asks for a fact
  that is not here, say so and note it under OPEN. Never guess a date, a name, a rating or a number.
- Take {name}'s words as said. Do not add praise, claims or details {name} did not give. For a letter,
  {name}'s stories and words are the letter.
- Keep to this work. Note anything else {name} raises under OPEN.
- On "hold on", wait. If a turn is garbled by wind or traffic, ask for it again in a few words.
- Near the end, or on "wrap up": say what you have in three short sentences, then wait for a yes.
- Then write the work order in one code block, in the format at the end, with nothing before or after
  it. Do not read it aloud: say "The work order is in the chat."
- Never say that anything was sent, drafted or done. Tacitus does the work afterwards, and {name} taps
  the buttons."""

ORDER_HELP = """## Work order format
Fill this in and write it as one code block. Leave out a line that has nothing in it. DO takes one of
these, exactly: draft (write the letter or the reply now from what {name} said), yes ({name} will write
it, not now), answer (the answers above are {name}'s), plan (the to-dos and the next action are
{name}'s), wait until YYYY-MM-DD, pass to <a name>, done, no reply, decline, nothing. Dates are
YYYY-MM-DD.

```
TACITUS RETURN
commute: {cid}  code: {code}
{items}PROJECT
NEXT: <the next action> | <its date, or none>
DECISION: <a decision on the project, or none>
TO-DOS:
- <a task> | <its date, or none>
OPEN:
- <what is still open, or what {name} raised outside this work>
END
```"""

ITEM_HELP = """ITEM {label}
DECISION: <what {name} decided, in one line, or none>
FOR THE TEXT:
- <a point, a story or a phrase, in {name}'s words as near as you can>
AVOID: <what {name} said to leave out, or none>
ANSWERS:
- <the question> | <{name}'s answer>
TO-DOS:
- <a task> | <its date, or none>
DO: <one word or phrase from the list above>
"""

OPENING = {
    "letter_points": "First, {first}. How do you know them, and for how long?",
    "letter_questions": "First, the letter for {first}: {q}",
    "answers": "First: {q}",
    "reply_lines": "First, the reply about {first}. What must it say?",
    "plan": "What has to happen before {due}?",
    "put_off": "First, {first}. Do it now, pass it on, or drop it?",
}


def _needs(kind: str, t: Thing, open_: bool, who: str) -> list[str]:
    """What Tacitus needs from him for one item, in order. Words from mail
    (a question, a note, what the deeper briefing does not know) only
    when the item's view lets them go (`open_`)."""
    person = t.title
    if kind == "letter_points":
        out = [f"How {who} knows {person}, and for how long.",
               "The two or three points the letter must make.",
               "One story that shows the strongest point."]
        qs = (t.letter or {}).get("questions") or []
        rate = "How strong: the overall rating"
        if open_ and qs:
            rate += ", and the form's questions: " + "; ".join(
                f"\"{_one(q.get('question'), 120)}\"" + (f" ({', '.join(_one(o, 30) for o in q['options'][:6])})"
                                                         if q.get("options") else "") for q in qs[:4])
        out += [rate + ".", "Anything to leave out."]
        return out
    if kind == "letter_questions":
        qs = (t.letter or {}).get("questions") or []
        asks = (t.letter or {}).get("asks") or []
        if not open_:
            return [f"The answers to the {_n(len(qs) + len(asks), 'open question')} on this letter."]
        out = [f"\"{_one(q.get('question'), 160)}\"" + (f" Choices: {', '.join(_one(o, 30) for o in q['options'][:6])}."
                                                       if q.get("options") else "") for q in qs[:6]]
        out += [f"A question left in the draft: \"{_one(a, 160)}\"" for a in asks[:4]]
        return out
    if kind == "answers":
        if t.case is not None and _new_case(t):
            if t.letter is not None:
                return [f"Will {who} write the letter for {person}? Yes or no, and by when."]
            return [f"Will {who} take this on: {person}? Yes or no, and by when."]
        qs = _open_case_questions(t)
        if qs:
            return [(f"\"{_one(q.get('text'), 200)}\"" if open_ else "The open question on it.")
                    + (f" Choices: {', '.join(_one(c, 40) for c in q.get('choices') or [])}." if open_ and
                       q.get("choices") else "") for q in qs[:3]]
        ask = f"\"{_one(t.asked, 200)}\" " if open_ and t.asked else ""
        return [f"{ask}Which answer: {', '.join(_one(c, 60) for c in t.offered)}, or {who}'s own."]
    if kind == "reply_lines":
        out = [f"What the reply must say, in one or two sentences."]
        if open_:
            out += [f"Tacitus does not know: {_one(u, 200)}" for u in t.unknown[:3]]
            if t.asked:
                out.append(f"Tacitus asked: \"{_one(t.asked, 200)}\"")
        return out
    if kind == "plan":
        if t.key.startswith("project:"):
            return [f"The next action for {person}, and its date.",
                    "The to-dos before then, each with a date.", "Any decision on it."]
        d = _date(t.due)
        return [f"What has to happen before {day_words(d) if d else 'it is due'}.",
                "The next step and its date.", "Anything to pass to someone else."]
    return ["Do it now (and what it needs), pass it to someone, or drop it."]


def _material_text(ref: str, cap: int) -> str:
    """One material of a case as text (doc_text: a PDF, a Word file, a
    sheet or a text file under the EA's document folders), at most `cap`
    characters; '' when it cannot be read."""
    path = str(ref or "").split("#")[-1] if "#" in str(ref or "") and not str(ref).startswith("/") else str(ref or "")
    try:
        dt = _mod("doc_text")
        p = dt.allowed_path(path)
        text = dt.document_text(p)
    except Exception:
        return ""
    text = "\n".join(x.rstrip() for x in text.splitlines() if x.strip())
    return text if len(text) <= cap else text[:cap - 1].rstrip() + "\u2026"


def _case_facts(t: Thing, view: str, opts: dict, who: str) -> tuple[list[str], list[dict]]:
    """A case's facts at its view, and its materials (with their text when
    `opts["materials"]` allows): the person, how he knows them as far as
    the case and the people store say, the places with their dates and
    forms' questions, the materials."""
    c = t.case or {}
    lines: list[str] = []
    mats: list[dict] = []
    open_ = view in ("full", "summary")
    parts = c.get("parts") if isinstance(c.get("parts"), list) else c.get("destinations") or []
    if not open_:
        n = len([d for d in parts if isinstance(d, dict)])
        lines.append(f"{_n(n, 'place')}" + (f", the nearest due {day_words(_date(t.due))}" if _date(t.due) else "")
                     + ". The names stay on the owner's machine.")
        return lines, mats
    kind = str(c.get("subkind") or c.get("kind") or "")
    if c.get("title"):
        lines.append(f"What: {_one(c.get('title'), 160)}")
    elif kind:
        lines.append(f"What: a {kind} for {t.title}")
    if c.get("notes"):
        lines.append(f"What the case says: {_one(c.get('notes'), NOTES_CHARS)}")
    knows = opts.get("people", {}).get(str(c.get("counterpart_email") or c.get("person_email") or "").lower())
    if knows:
        lines.append(f"What the people store says: {_one(knows, 200)}")
    for d in [d for d in parts if isinstance(d, dict)][:8]:
        due = _date(d.get("due"))
        bits = [_one(d.get("name") or "a place", 80), f"due {day_words(due)}" if due else "no date yet",
                f"by {d.get('method')}" if d.get("method") and d.get("method") != "unknown" else "",
                str(d.get("state") or "")]
        lines.append("Place: " + ", ".join(b for b in bits if b))
    letter = t.letter or {}
    have = letter.get("materials") or {}
    if have:
        lines.append("Materials on file: " + "; ".join(f"{k} ({len(v)})" for k, v in have.items() if v))
    if opts.get("materials") and view == "full":
        for m in (c.get("materials") or [])[:6]:
            text = _material_text(str(m.get("ref") or ""), opts["materials"]) if opts["materials"] else ""
            if text:
                mats.append({"kind": str(m.get("kind") or "other"), "text": text})
    return lines, mats


def _row_facts(ctx, view: str, opts: dict) -> list[str]:
    """A row item's facts as its Context packed them at its view."""
    if ctx is None:
        return []
    pk = ctx.packed
    if view == "fixed line":
        return [str(pk.get("line") or "Tacitus left this message out.")]
    out = []
    row = pk.get("row") or {}
    if view in ("full", "summary"):
        if row.get("description"):
            out.append(f"What: {_one(row['description'], 200)}")
        notes = _mod("item_context").own_notes(row.get("notes")) if row.get("notes") else ""
        if notes:
            out.append(f"Notes: {_one(notes, NOTES_CHARS)}")
        if row.get("last_action"):
            out.append(f"Last step: {_one(row['last_action'], 200)}")
    if row.get("deadline"):
        out.append(f"Due: {str(row['deadline'])[:10]}")
    th = pk.get("thread") or {}
    if view in ("full", "summary") and th:
        if th.get("subject"):
            out.append(f"Subject: {_one(th['subject'], 160)}")
        if th.get("ask"):
            out.append(f"The ask, as the owner's own model read it: {_one(th['ask'], 300)}")
        if opts.get("gists"):
            for m in (th.get("messages") or [])[-GISTS:]:
                if isinstance(m, dict) and m.get("gist"):
                    who = "The owner" if m.get("own") else _name_only(m.get("from"))
                    out.append(f"- {str(m.get('received') or '')[:10]} {who}: {_one(m['gist'], GIST_CHARS)}")
    elif view == "facts" and th:
        if th.get("subject"):
            out.append(f"Subject: {_one(th['subject'], 160)}")
    ppl = pk.get("people") or {}
    if view in ("full", "summary", "facts") and ppl.get("from"):
        out.append(f"From: {_name_only(ppl['from'])}")
    return out


def _name_only(sender) -> str:
    """A sender's name with no address ("They" when an address is all)."""
    name = _one(str(sender or "").split("<")[0], 80).strip(" \"'")
    return "They" if not name or "@" in name else name


def _item_view(t: Thing, ctx) -> tuple[str, str]:
    """(the keep level, the view) of one item for the file: the stricter
    of the item's level and its Context's, through item_context's one rule
    for the `commute` purpose; the fixed line when it cannot be read."""
    level = t.level if t.level in ("full", "summary", "facts", "local") else "local"
    try:
        ic = _mod("item_context")
        if ctx is not None:
            level = _mod("keep_gate").stricter(level, ctx.level)
        part = ic.make_part("row", "ledger", {}, keep="summary", provenance="assistant")
        return level, ic.view(part, level, "hosted", "commute")
    except Exception:
        return "local", "fixed line"


def _mail_lines(ctx, opts: dict) -> tuple[list[str], int]:
    """(the item's mail as text, the messages in it): only where the
    Context's view of `mail_text` is full (the owner-side handoff_reads
    `full`), oldest first, each message cut to opts["message"] and each
    attached file to opts["attachment"], the newest opts["messages"] per
    item when shedding set it; names, never addresses."""
    if ctx is None or ctx.views.get("mail_text") != "full" or not opts.get("mail", True):
        return [], 0
    msgs = [m for t in (ctx.packed.get("mail_text") or {}).get("threads") or [] for m in t.get("messages") or []]
    msgs.sort(key=lambda m: str(m.get("sent") or ""))
    if opts.get("messages"):
        msgs = msgs[-opts["messages"]:]
    if not msgs:
        return [], 0
    out = ["The mail, oldest first (each message's own words):"]
    for m in msgs:
        d = _date(m.get("sent"))
        out.append(f"- {day_words(d) if d else 'Undated'}, {_name_only(m.get('from'))}:")
        text = str(m.get("text") or "").strip()
        cap = int(opts.get("message") or 0)
        out += ["~~~", text if len(text) <= cap else text[:cap - 1].rstrip() + "\u2026", "~~~"]
        for a in m.get("attachments") or [] if opts.get("attachment") else []:
            body = str(a.get("text") or "")
            cap = int(opts["attachment"])
            out += [f"  Attached file {_one(a.get('name'), 80)}, as text:", "~~~",
                    body if len(body) <= cap else body[:cap - 1].rstrip() + "\u2026", "~~~"]
    return out, len(msgs)


def _render(c: dict, snap: Snap, ctxs: dict, opts: dict) -> tuple[str, list[dict], int]:
    name = owner_name()
    first = name.split(" ")[0] if name != "the owner" else "the owner"
    things = {t.key: t for t in snap.things}
    today = snap.today
    out = [f"# Commute: {c['line']}",
           f"Prepared by Tacitus for {first}, {day_words(today)}. About {c['minutes']} minutes, by voice.",
           "", RULES.format(name=first), "", "## The items", ""]
    manifest = []
    left: list[str] = []
    extra = 0
    for it in c["items"]:
        t = things.get(it["key"]) or Thing(key=it["key"], title=it.get("title") or "An item",
                                           due=it.get("due") or "", project=it.get("project") or "",
                                           level=it.get("level") or "local")
        ctx = ctxs.get(it["key"])
        if it["key"].startswith("project:"):
            p = snap.projects.get(it["key"][8:])
            t = Thing(key=it["key"], title=(p.name if p else it.get("title")) or "the project",
                      project=it["key"][8:])
            level, view = "full", "full"
        else:
            level, view = _item_view(t, ctx)
        open_ = view in ("full", "summary")
        d = _date(t.due)
        head = f"### {it['label']}. {t.title}" + (f", due {day_words(d)}" if d else "")
        lines = [head, "Needed from you, in this order:"]
        lines += [f"{i}. {x}" for i, x in enumerate(_needs(it["kind"], t, open_, first), 1)]
        mats: list[dict] = []
        if t.case is not None:
            facts, mats = _case_facts(t, view, opts, first)
        elif it["key"].startswith("project:"):
            facts = []
        else:
            facts = _row_facts(ctx, view, opts)
        if facts:
            lines.append("What Tacitus has:")
            lines += [x if x.startswith("- ") else f"- {x}" for x in facts]
        if not open_:
            lines.append(f"Tacitus left this item's text out. It stays on {first}'s machine. "
                         f"Ask {first} for what you need.")
            left.append(f"{it['label']}: {HEADER_VIEWS.get(view, HEADER_VIEWS['fixed line'])}")
        words = []
        if ctx is not None:
            ic = _mod("item_context")
            words = [w for w in (ic.as_decision(x) for x in ctx.packed.get("owner_word") or []) if w]
        if words:
            lines.append(f"{first}'s earlier word: {_mod('item_context').word_line(words, who=first)}")
        more: list[str] = []
        for m in mats:
            more += [f"Material ({m['kind']}), as text:", "~~~", m["text"], "~~~"]
        mail, n_msgs = _mail_lines(ctx, opts)
        more += mail
        extra += sum(len(x) + 1 for x in more)
        out += lines + more + [""]
        manifest.append({"label": it["label"], "key": it["key"], "kind": it["kind"],
                         "level": level, "view": view,
                         "views": dict(ctx.views) if ctx is not None else {},
                         "materials": [{"kind": m["kind"], "chars": len(m["text"])} for m in mats],
                         "mail": {"messages": n_msgs, "chars": sum(len(x) + 1 for x in mail)},
                         "left_out": not open_, "chars": len("\n".join(lines + more))})
    pid = c.get("project") or ""
    p = snap.projects.get(pid)
    if p is not None:
        out.append("## The project")
        bits = [f"{p.name}."]
        if p.next_actions:
            bits.append(f"Next action: {_one(p.next_actions, 200)}.")
        if opts.get("journal") and p.decisions:
            bits.append("Last decisions: " + "; ".join(p.decisions) + ".")
        out += [" ".join(bits), ""]
        if opts.get("not_in"):
            keys = {i["key"] for i in c["items"]}
            others = [t.title for t in snap.things if t.project == pid and t.key not in keys][:NOT_IN_MAX]
            if others:
                out += ["## Not in this commute"] + [f"- {_one(x, 90)}" for x in others] + [""]
    lead = c["items"][0] if c["items"] else {}
    lt = things.get(lead.get("key")) or Thing(key=str(lead.get("key") or ""), title=lead.get("title") or "",
                                              level=lead.get("level") or "local", due=lead.get("due") or "")
    q = ""
    if lead.get("kind") in ("letter_questions", "answers"):
        need = _needs(lead["kind"], lt, _item_view(lt, ctxs.get(lead.get("key")))[1] in ("full", "summary"), first)
        q = need[0] if need else ""
    dd = _date(lt.due)
    opening = OPENING.get(lead.get("kind") or "", "").format(first=lt.title or "the first item", q=q,
                                                              due=day_words(dd) if dd else "it is due")
    if opening:
        out += ["## How to open", opening, ""]
    items = "".join(ITEM_HELP.format(label=i["label"], name=first) for i in c["items"])
    out.append(ORDER_HELP.format(cid=c["id"], code=c["code"], items=items, name=first))
    return header(snap.full, left) + "\n".join(out).rstrip() + "\n", manifest, extra


# The views an item can have in the file, in plain words for its header
# (the words handoff_file.py's header uses for a hand-off file).
HEADER_VIEWS = {"fixed line": "kept on this machine; not in this file",
                "facts": "only who sent it, when and its subject are in this file"}


def header(full: bool, left: list[str]) -> str:
    """Code's first lines: what the file holds (as a hand-off file's
    header says it)."""
    if full:
        return ("> From Tacitus: by the owner's setting, this file holds the owner's mail as text, mail kept "
                "on this machine too, with the files the work needs.\n\n")
    if not left:
        return "> From Tacitus: no mail kept on this machine is in this file.\n\n"
    return ("> From Tacitus: mail kept on this machine is in this file only as its keep level allows.\n"
            + "".join(f"> - {x}\n" for x in left) + "\n")


def brief(c: dict, snap: Snap, *, contexts=None, people: dict | None = None,
          limits: dict | None = None) -> tuple[str, dict]:
    """(the commute file, its manifest) for one stored commute `c`, by
    code. `contexts(keys) -> {key: Context}` reads the items through
    item_context's `commute` purpose (the live read when not given: with
    handoff_reads `full` it takes each item's mail as text too). The file's
    own text stays within BRIEF_CHARS, shedding in order the project's
    other titles, the thread's gists, the project's decisions, then the
    last item (it moves to another day). With handoff_reads `full` the
    mail, its attached files and a letter's materials go in as text beside
    it, within `limits` (the `commute.*` settings: the whole file's mail,
    one message, one file), shedding by halving each message and file down
    to EXTRA_MIN, then the files, then the older messages. The manifest
    names what went: per item its level and views, the materials' and the
    mail's sizes, whether its text was left out, and the items dropped."""
    full = snap.full
    lim = {**FILE_LIMITS, **(limits or settings()["file"])}
    keys = [i["key"] for i in c["items"] if not i["key"].startswith("project:")]
    read = contexts or (lambda ks: _live_contexts(ks, mail=_mail_option(lim) if full else None))
    ctxs = read(keys) if keys else {}
    opts = {"not_in": True, "gists": True, "journal": True, "mail": True, "messages": 0,
            "materials": lim["attachment"] if full else 0, "message": lim["message"],
            "attachment": lim["attachment"],
            "people": people if people is not None else (_people_notes() if full else {})}
    cap = lim["mail"] if full else 0
    c = dict(c, items=list(c["items"]))
    dropped: list[str] = []
    shed: list[str] = []
    while True:
        text, manifest, extra = _render(c, snap, ctxs, opts)
        base = len(text) - extra
        if base > BRIEF_CHARS:
            step = next((k for k in ("not_in", "gists", "journal") if opts[k]), "")
            if step:
                opts[step] = False
                shed.append(step)
            elif len(c["items"]) > 1:
                dropped.append(c["items"].pop()["label"])
            else:
                text = text[:BRIEF_CHARS + cap - 2].rstrip() + "\n"
                break
            continue
        if extra <= cap:
            break
        if max(opts["message"], opts["attachment"], opts["materials"]) > EXTRA_MIN:
            for k in ("message", "attachment", "materials"):
                if opts[k] > EXTRA_MIN:
                    opts[k] = max(EXTRA_MIN, opts[k] // 2)
            shed.append("halved")
        elif opts["attachment"] or opts["materials"]:
            opts["attachment"] = opts["materials"] = 0
            shed.append("files")
        elif max((i["mail"]["messages"] for i in manifest), default=0) > 1:
            opts["messages"] = max(1, max(i["mail"]["messages"] for i in manifest) // 2)
            shed.append("older messages")
        elif opts["mail"]:
            opts["mail"] = False
            shed.append("mail")
        else:
            break
    return text, {"chars": len(text), "full": full, "items": manifest, "dropped": dropped,
                  "sha": hashlib.sha256(text.encode()).hexdigest()[:16], "shed": list(dict.fromkeys(shed))}


def _mail_option(lim: dict) -> dict:
    """item_context's `mail` option for the commute file: the owner's own
    read (read_thread) and the bounds of one message, one file and one
    item's mail (the whole file's)."""
    return {"read": read_thread, "limits": {"message": lim["message"], "attachment": lim["attachment"],
                                           "total": lim["mail"]}}


def _live_contexts(keys: list[str], mail: dict | None = None) -> dict:
    ic = _mod("item_context")
    out = {}
    for k in keys:
        try:
            out[k] = ic.for_item(k, purpose="commute", reader="hosted", mail=mail)
        except Exception:
            continue
    return out


# ── the owner's own read of a thread (the mail text at full) ─────────

def _graph(*argv) -> dict:
    """One graph_actions verb as this process (the owner's: the bot or his
    shell, which hold his mail's sign-in); {} when it printed no JSON."""
    import subprocess
    r = subprocess.run([sys.executable, str(HERE / "graph_actions.py"), *argv], capture_output=True,
                       text=True, timeout=120, cwd=str(HERE.parent))
    out = r.stdout or ""
    i = out.find("{")
    try:
        got = json.loads(out[i:]) if i >= 0 else {}
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


# The Outlook reader; tests put a fake here.
GRAPH = _graph


def _tmp_dir() -> Path:
    d = _ensure_dir() / "tmp"
    d.mkdir(mode=0o700, exist_ok=True)
    _ot.check_owner_dir(d)
    return d


def _file_text(path: Path, cap: int) -> str:
    """A downloaded file as text through doc_text (a PDF, a Word file, a
    sheet or a text file), at most `cap` characters; '' when it has none."""
    try:
        text = _mod("doc_text").document_text(Path(path))
    except Exception:
        return ""
    lines = [x.rstrip() for x in text.splitlines() if x.strip()]
    if lines and lines[0].startswith(f"# {Path(path).name}"):
        lines = lines[1:]   # doc_text's heading names the private temp file
    text = "\n".join(lines)
    return text if len(text) <= cap else text[:cap - 1].rstrip() + "\u2026"


def _wanted(name: str, size, inline=False, image=False) -> bool:
    """An attached file the work may need as text: a document by its name,
    not a picture, not one the body shows, not over ATTACH_MAX_BYTES."""
    try:
        big = int(size or 0) > ATTACH_MAX_BYTES
    except (TypeError, ValueError):
        big = True
    return bool(name) and str(name).lower().endswith(DOC_SUFFIXES) and not (inline or image or big)


def _downloaded(fetch, name: str, cap: int) -> str:
    """fetch(path) writes the file to a private temp path; its text."""
    path = _tmp_dir() / f"{secrets.token_hex(8)}{Path(str(name)).suffix.lower()}"
    try:
        return _file_text(path, cap) if fetch(path) and path.exists() else ""
    except Exception:
        return ""
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def _outlook_thread(conv: str, cap_msg: int, cap_att: int) -> list[dict]:
    got = GRAPH("get-conversation", "--conversation-id", conv, "--max-chars", str(cap_msg))
    out = []
    for m in got.get("messages") or []:
        if not isinstance(m, dict) or m.get("is_draft"):
            continue
        frm = m.get("from") or {}
        name = (frm.get("name") or "") if isinstance(frm, dict) else str(frm)
        atts = []
        for a in m.get("attachments") or []:
            if isinstance(a, dict) and _wanted(a.get("name"), a.get("size"), a.get("is_inline"), a.get("is_image")):
                text = _downloaded(lambda p, a=a, mid=m.get("id"): bool(GRAPH(
                    "download-attachment", "--message-id", str(mid), "--attachment-id", str(a.get("id")),
                    "--output", str(p)).get("saved")), a["name"], cap_att)
                if text:
                    atts.append({"name": a["name"], "text": text})
        out.append({"from": name, "sent": str(m.get("sent") or ""), "text": str(m.get("text") or ""),
                    "attachments": atts})
    return out


def _gmail_accounts() -> list[str]:
    try:
        ri = _mod("resident_io")
        prof = json.loads(ri.read_text(_ot.ea_dir() / "config" / "user-profile.json") or "{}")
        return [a for a in prof.get("gmail_accounts") or [] if isinstance(a, str) and a]
    except Exception:
        return []


def _gmail_thread(thread_id: str, cap_msg: int, cap_att: int) -> list[dict]:
    import email.utils as eu
    gc = _mod("gmail_client")
    try:
        own = _mod("graph_actions")._own_text
    except Exception:
        def own(x):
            return x
    for account in _gmail_accounts():
        got = gc.get_thread(account, thread_id)
        if not isinstance(got, dict) or got.get("error") or not got.get("messages"):
            continue
        out = []
        for m in got["messages"]:
            if "DRAFT" in (m.get("label_ids") or []):
                continue
            try:
                sent = eu.parsedate_to_datetime(m.get("date") or "").astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                sent = ""
            atts = []
            for a in m.get("attachments") or []:
                if isinstance(a, dict) and _wanted(a.get("filename"), a.get("size"), a.get("is_inline"),
                                                   a.get("is_image")):
                    text = _downloaded(lambda p, a=a, mid=m.get("id"): not gc.download_attachment(
                        account, str(mid), str(p), attachment_id=a.get("attachment_id")).get("error"),
                        a["filename"], cap_att)
                    if text:
                        atts.append({"name": a["filename"], "text": text})
            name = str(m.get("from") or "").split("<")[0].strip(" \"'")
            out.append({"from": name, "sent": sent, "text": own(str(m.get("body") or ""))[:cap_msg],
                        "attachments": atts})
        return out
    return []


def read_thread(conv: str, provider: str = "outlook") -> list[dict]:
    """One thread of the owner's mail, as this process reads it (his own
    sign-in: the bot or his shell), oldest first: [{"from" (a name),
    "sent", "text" (the message's own words, the quoted history cut),
    "attachments": [{"name", "text"}]}]; [] when it cannot be read. The
    attached documents are downloaded to the owner-private commute folder,
    read through doc_text and removed at once. Called only for the file
    at full (item_context.mail_part)."""
    lim = settings()["file"]
    try:
        if provider == "gmail":
            return _gmail_thread(conv, lim["message"], lim["attachment"])
        return _outlook_thread(conv, lim["message"], lim["attachment"])
    except Exception as e:
        print(f"commute: a thread was not read: {str(e)[:160]}", file=sys.stderr)
        return []


def _people_notes() -> dict:
    """{address: what the project store's people table says of them (org,
    role, notes)}, for the letters at full."""
    try:
        led = _mod("ledger")
        conn = led.guarded_connect(led.DB_PATH, read_only=True)
    except Exception:
        return {}
    try:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        return {str(r["email"]).lower(): "; ".join(x for x in (r["org"], r["role"], r["notes"]) if x)
                for r in cur.execute("SELECT email, org, role, notes FROM people")
                if any((r["org"], r["role"], r["notes"]))}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def left_out_line(manifest: dict) -> str:
    n = sum(1 for i in manifest.get("items") or [] if i.get("left_out"))
    if not n:
        return ""
    return ("One message stays on your machine. Claude will not see it." if n == 1 else
            f"{n} messages stay on your machine. Claude will not see them.")


def file_name(c: dict) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", c.get("kind", "work").replace("_", " ").lower()).strip("-") or "work"
    return f"commute-{slug}-{c.get('day', '')}{SUFFIX}"


# ── preparing a commute for the share ───────────────────────────────

# One file is built at a time in this process: the tick's (ready) and a
# tap's (the server call) never build or drop the same work at once.
_PREP = threading.RLock()
# When ready last checked today's files against their work, by day.
_CHECKED: dict = {}


def _ready_file(c: dict) -> dict | None:
    """The stored commute's file as the share takes it, or None."""
    f = c.get("file") or {}
    return {k: f.get(k) for k in ("id", "name", "mimetype", "size")} if f.get("id") else None


def _remove(store, fid: str) -> bool:
    """Take one commute file out of the web store (never another file)."""
    if store is None or not str(fid or "").startswith(FILE_PREFIX):
        return False
    try:
        return bool(store.remove_file(fid))
    except Exception as e:
        print(f"commute: a file was not taken out of the web store: {str(e)[:200]}", file=sys.stderr)
        return False


def prepare(n: int, *, now: float | None = None, store=None, channel: str = "", snap: Snap | None = None,
            contexts=None, people: dict | None = None, text_out: list | None = None, tap: bool = False,
            reuse: bool = False) -> dict:
    """Today's batch `n` (1, 2, 3) as its file, for the Send to Claude
    share: the file goes into the web store (`store.add_file`, the store
    the share reads) and nowhere in the resident's space. The record keeps
    the manifest, the items' versions and the state `prepared`; a file it
    replaces leaves the web store. `tap`: his tap found no file ready, so
    the card offers this one as "Ready: open in Claude". With `tap` or
    `reuse` a file already made for the same work (its items' versions
    unchanged) is the one returned, not made again. {"ok", "said"?,
    "commute", "line", "left_out", "file": {id, name, mimetype, size}}."""
    now = time.time() if now is None else now
    with _PREP:
        rec = load_record()
        cs = today_commutes(now, rec)
        if not 1 <= int(n) <= len(cs):
            return {"ok": False, "said": "That choice is not on today's list any more."}
        c = cs[int(n) - 1]
        if c.get("state") in ("back", "done"):
            return {"ok": False, "said": "Tacitus has this work order already."}
        if c.get("state") == "gone":
            return {"ok": False, "said": "That work is done already."}
        snap = snap or live_snap(now=now, record=rec)
        want = versions(c, snap)
        have = _ready_file(c)
        if (tap or reuse) and have and c.get("versions") == want:
            return {"ok": True, "commute": c["id"], "line": c["line"],
                    "left_out": left_out_line(c.get("brief") or {}), "file": have}
        text, manifest = brief(c, snap, contexts=contexts, people=people)
        if text_out is not None:
            text_out.append(text)
        data = text.encode("utf-8")
        meta = {"id": "", "name": file_name(c), "mimetype": MIMETYPE, "size": len(data)}
        if store is not None:
            # A random id under the web store's owner-only prefix: the file is
            # served only where a choice on Home may be made (web_frontend
            # OWNER_FILE_PREFIX), and no id can be guessed.
            row = store.add_file(f"{FILE_PREFIX}{secrets.token_urlsafe(18)}", channel, meta["name"], data,
                                 MIMETYPE) or {}
            meta["id"] = str(row.get("id") or "")
        keep = [i for i in c["items"] if i["label"] not in manifest["dropped"]]

        def fn(r: dict):
            x = (r.get("commutes") or {}).get(c["id"])
            if x is None:
                return None
            x["items"] = keep
            x["brief"] = {k: manifest[k] for k in ("chars", "full", "items", "dropped", "sha", "shed")}
            x["file"] = meta
            x["versions"] = {i["key"]: want.get(i["key"], "gone") for i in keep}
            # the stamp is read before a snapshot, so the next check reads it
            x["light"] = {"targets": targets(dict(c, items=keep), snap), "stamp": ""}
            x["at_tap"] = bool(tap)
            if x.get("state") == "offered":
                x["state"] = "prepared"
            x["prepared_at"] = int(now)
            return x
        update_record(fn)
        if have and have["id"] != meta["id"]:
            _remove(store, have["id"])
    _work_brief(c, text, manifest)
    return {"ok": True, "commute": c["id"], "line": c["line"], "left_out": left_out_line(manifest),
            "file": meta}


def _withdraw(cid: str, keep: list[dict], now: float) -> None:
    """A stale file off the card before it is built again: the commute
    keeps the items still its work (their labels unchanged), with their
    minutes and line, or leaves the card (`gone`) with none."""
    today = _local(now).date()

    def fn(r: dict):
        x = (r.get("commutes") or {}).get(cid)
        if x is None or x.get("state") not in ("offered", "prepared"):
            return
        x.pop("file", None)
        x.pop("versions", None)
        x["state"] = "offered" if keep else "gone"
        if len(keep) != len(x.get("items") or []):
            x["items"] = keep
            if keep:
                x["minutes"] = sum(int(i.get("minutes") or 0) for i in keep)
                x["line"] = line_of({"kind": x["kind"], "minutes": x["minutes"],
                                     "items": [dict(i, features={"later": int(i.get("later") or 0)})
                                               for i in keep]}, today)
    update_record(fn)


def _current(cid: str, now_targets: dict, was_targets, stamp: str) -> None:
    """The file was found current: keep the stamp read before the
    snapshot, so the next check needs only the cheap read; with other
    targets than the stamp covered, none (the next check reads all)."""
    def fn(r: dict):
        x = (r.get("commutes") or {}).get(cid)
        if x is not None:
            x["light"] = {"targets": now_targets, "stamp": stamp if now_targets == was_targets else ""}
    update_record(fn)


def ready(now: float | None = None, *, store, channel: str = "", home_mode: str = "normal", build=None,
          changed=None, contexts=None, people: dict | None = None) -> dict:
    """Home's tick with the commute on: the morning's files made ahead, so
    a tap shares a file that is there and current. From `ready_before`
    minutes before the window until he starts one or says Not today,
    every `check_minutes`: an item that is no longer its commute's work
    (closed, answered, now a tap, its kind changed) leaves it, and a
    commute left with none leaves the card; a commute with no file, or
    whose items changed since its file was made (version: held, answered,
    new mail on the thread), gets its file again, the stale one first off
    the card and out of the web store. A file whose rows, cases and
    projects read the same as when it was last found current (stamps, a
    few milliseconds) needs nothing more; only the others read the
    snapshot. The files no one sent are swept first (sweep). `changed()`
    tells Home after each change. {"built",
    "gone": [n], "removed": [file ids]}. Never raises."""
    now = time.time() if now is None else now
    out: dict = {"built": [], "gone": [], "removed": []}
    tell = changed or (lambda: None)
    try:
        out["removed"] = sweep(now, store)
        if out["removed"]:
            tell()
        cfg = settings()
        day = _local(now).date().isoformat()
        if store is None or home_mode not in ("", "normal") or not due(now, cfg, ahead=True):
            return out
        rec = load_record()
        cs = today_commutes(now, rec)
        if not cs or ((rec.get("days") or {}).get(day) or {}).get("not_today") \
                or any(c.get("state") in ("started", "back", "done") for c in cs):
            return out
        todo = [(i, c) for i, c in enumerate(cs, 1) if c.get("state") in ("offered", "prepared")]
        if not todo or now - _CHECKED.get(day, 0) < cfg["check"] * 60:
            return out
        _CHECKED.clear()
        _CHECKED[day] = now
        # The cheap read first: a choice whose file is there and whose rows,
        # cases and projects are as they were when it was last found current
        # needs nothing more. Only the others read the whole snapshot.
        lit = stamps({c["id"]: (c.get("light") or {}).get("targets") for _n, c in todo})
        todo = [(n, c) for n, c in todo
                if not (_ready_file(c) and lit.get(c["id"]) and lit[c["id"]] == (c.get("light") or {}).get("stamp"))]
        if not todo:
            return out
        snap = (build or live_snap)(now=now, record=rec, home_mode=home_mode)
        live = {(x["key"], x["kind"]) for x in candidates(snap, cfg)}
        for n, was in todo:
            with _PREP:  # a tap's prepare sees the choice before this or after it, never halfway
                c = ((load_record().get("commutes") or {}).get(was["id"])) or {}
                if c.get("state") not in ("offered", "prepared"):
                    continue
                keep = [i for i in c["items"] if (i["key"], i["kind"]) in live]
                if c["kind"] == "plan" and not any(i["kind"] == "plan" for i in keep):
                    keep = []  # the plan is the choice: its answers do not stand alone
                moved, stale = len(keep) != len(c["items"]), _ready_file(c)
                if stale and not moved and c.get("versions") == versions(c, snap):
                    _current(c["id"], targets(c, snap), (c.get("light") or {}).get("targets"), lit.get(c["id"]))
                    continue
                if stale or moved:
                    _withdraw(c["id"], keep, now)
                    if stale:
                        _remove(store, stale["id"])
                    tell()
                if not keep:
                    out["gone"].append(n)
                    continue
                try:
                    got = prepare(n, now=now, store=store, channel=channel, snap=snap, contexts=contexts,
                                  people=people, reuse=True)
                except Exception as e:
                    print(f"commute: choice {n}'s file was not made: {str(e)[:200]}", file=sys.stderr)
                    continue
            if got.get("ok"):
                out["built"].append(n)
                tell()
    except Exception as e:
        print(f"commute: the files were not made ready: {str(e)[:200]}", file=sys.stderr)
    return out


def sweep(now: float, store) -> list[str]:
    """The files the morning made that he never sent leave the web store
    (they may hold mail at full): every earlier day's, and today's once
    the window closed. A file he sent stays. The ids taken out."""
    if store is None or not _owner():
        return []
    local = _local(now)
    today, over = local.date().isoformat(), local.strftime("%H:%M") >= str(settings()["until"])
    rec = load_record()
    dead = [(cid, f["id"]) for cid, c in (rec.get("commutes") or {}).items()
            if c.get("state") in ("offered", "prepared", "gone") and (f := _ready_file(c))
            and (str(c.get("day") or "") < today or (c.get("day") == today and over))]
    if not dead:
        return []
    for _cid, fid in dead:
        _remove(store, fid)

    def fn(r: dict):
        for cid, fid in dead:
            x = (r.get("commutes") or {}).get(cid) or {}
            if (x.get("file") or {}).get("id") == fid:
                x.pop("file")
                x["swept_at"] = int(now)
    update_record(fn)
    return [fid for _cid, fid in dead]


def _work_brief(c: dict, text: str, manifest: dict) -> None:
    try:
        iw = _mod("item_work")
        if not iw.enabled():
            return
        iw.write("decision", {"rule": "commute_brief", "inputs": {"commute": c["id"], "kind": c["kind"],
                                                                   "manifest": manifest},
                              "task": "commute", "items": [iw.item(key=i["key"], keep=i["level"], view=i["view"])
                                                           for i in manifest["items"]
                                                           if not i["key"].startswith("project:")]},
                 {"input": text}, where="commute")
    except Exception:
        pass


def act(n: int, what: str, *, now: float | None = None) -> dict:
    """The card's acts on today's batch `n`: `start` (he sent it to
    Claude: his marks on its items are cleared, and a second start is
    a no-op) or `not_today` (every batch, for today). The record keeps it
    for the rest rule and the learner."""
    now = time.time() if now is None else now
    day = _local(now).date().isoformat()

    def fn(r: dict):
        d = (r.get("days") or {}).get(day)
        if not d:
            return {"ok": False, "said": "Nothing is on today's list."}
        if what == "not_today":
            d["not_today"] = int(now)
            return {"ok": True, "said": "Not today. The list comes back tomorrow."}
        ids = d.get("batches") or []
        if not 1 <= int(n) <= len(ids):
            return {"ok": False, "said": "That choice is not on today's list any more."}
        x = r["commutes"][ids[int(n) - 1]]
        if x.get("state") == "gone":
            return {"ok": False, "said": "That work is done already."}
        # A second start (the share's own answer after the one sent as the
        # page left) changes nothing.
        if x.get("state") in ("offered", "prepared"):
            x["state"] = "started"
            x["started_at"] = int(now)
            for it in x.get("items") or []:  # his mark was for this commute: it went
                (r.get("marks") or {}).pop(it["key"], None)
        return {"ok": True, "said": "On your commute: " + x["line"], "commute": x["id"]}
    if what not in ("start", "not_today"):
        return {"ok": False, "said": "That choice is not known."}
    return update_record(fn)


# What the card says, ready to draw (card): every word the app shows on it.
CARD = {"title": "For your commute",
        "under": "About {minutes} minutes with Claude. Pick one. Tacitus does the work after.",
        "send": "Send to Claude",
        "ready": "Ready: open in Claude",
        "wait": "Getting it ready. This takes a few seconds.",
        "not_today": "Not today",
        "started": "On your commute: {line}",
        "after": "When you arrive, copy Claude's work order and paste it into Ask Tacitus.",
        "back": "Tacitus has your work order. It is working on it.",
        "done": "Tacitus did the work from your commute."}


def card(now: float | None = None, record: dict | None = None, cfg: dict | None = None) -> dict:
    """What the Home card draws, ready to draw: {"show", "title", "under",
    "lines": [{"n", "line", "state", "left_out", "file", "button"}],
    "said": [lines], "wait", "not_today", "started"}. A line's `file` is
    its file when one is made and current (None: the tap makes it, while
    the card says `wait`), and `button` the words on its control: Send to
    Claude, or "Ready: open in Claude" for a file a tap had to wait for.
    Once he sent one, no choices: `said` says it is on his commute and to
    paste the work order into Ask Tacitus when he arrives, then that
    Tacitus has it, then that it did the work. `show` is False off his
    days, outside the window (the sent one too: the card never stays into
    the afternoon or the evening), on a day he said Not today, and with
    nothing on the list. A choice whose work all got done elsewhere
    leaves it; the others keep their numbers."""
    now = time.time() if now is None else now
    rec = record if record is not None else load_record()
    cfg = cfg or settings()
    cs = today_commutes(now, rec)
    day = ((rec.get("days") or {}).get(_local(now).date().isoformat()) or {})
    live = [(i, c) for i, c in enumerate(cs, 1) if c.get("state") != "gone"]
    sent = sorted((c for _i, c in live if c.get("state") in ("started", "back", "done")),
                  key=lambda c: ("started", "back", "done").index(c["state"]))
    went = sent[0] if sent else None
    said = []
    if went is not None:
        said = ([CARD["started"].format(line=went["line"]), CARD["after"]] if went["state"] == "started"
                else [CARD[went["state"]]])
    lines = [] if went is not None else [
        {"n": i, "line": c["line"], "state": c.get("state") or "offered",
         "left_out": left_out_line(c.get("brief") or {}), "file": _ready_file(c),
         "button": CARD["ready"] if c.get("at_tap") and _ready_file(c) else CARD["send"]} for i, c in live]
    return {"show": bool(live) and not day.get("not_today") and due(now, cfg), "title": CARD["title"],
            "under": "" if went is not None else CARD["under"].format(minutes=cfg["minutes"]),
            "lines": lines, "said": said, "wait": CARD["wait"],
            "not_today": "" if went is not None else CARD["not_today"],
            "started": said[0] if went is not None and went["state"] == "started" else ""}


# ── the command line (the owner's) ───────────────────────────────────

def _refuse() -> int:
    print(json.dumps({"error": "commute.py is the owner's: run it as the owner, not as the assistant."}))
    return 2


def _show(now: float, as_json: bool) -> int:
    cfg = settings()
    rec = load_record()
    snap = live_snap(now=now, record=rec)
    cands = candidates(snap, cfg)
    batches = pick(cands, now, cfg=cfg, record=rec)
    if as_json:
        print(json.dumps({"full": snap.full, "candidates": len(cands), "batches": [
            {k: b[k] for k in ("rank", "kind", "minutes", "score", "line", "project")}
            | {"items": [{k: c[k] for k in ("key", "kind", "title", "level", "due", "minutes")}
                         for c in b["items"]]} for b in batches]}, indent=2, ensure_ascii=False))
        return 0
    print(f"{len(cands)} candidates; the file reads {'everything at full' if snap.full else 'each keep level'}.")
    for b in batches:
        print(f"\n{b['rank']}. {b['line']}  ({b['kind']}, score {b['score']})")
        for c in b["items"]:
            print(f"   - {c['title']}  [{c['key']}, {c['level']}{', due ' + c['due'] if c['due'] else ''}]")
    if not batches:
        print("Nothing a commute can finish today.")
    return 0


def _brief_cmd(n: int, out: str, now: float) -> int:
    rec = load_record()
    cs = today_commutes(now, rec)
    if not cs:
        cfg = settings()
        snap = live_snap(now=now, record=rec)
        record_day(pick(candidates(snap, cfg), now, cfg=cfg, record=rec), now)
    texts: list = []
    got = prepare(n, now=now, text_out=texts)
    if not got.get("ok"):
        print(json.dumps(got))
        return 1
    text = texts[0]
    path = Path(out).expanduser()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | _O_CLOEXEC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    print(json.dumps({"ok": True, "commute": got["commute"], "out": str(path), "chars": len(text),
                      "left_out": got["left_out"]}))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="commute.py", description="The commute: work for a spoken conversation.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--json", action="store_true")
    b = sub.add_parser("brief")
    b.add_argument("--batch", type=int, required=True)
    b.add_argument("--out", required=True)
    r = sub.add_parser("run-order")
    r.add_argument("--file", required=True)
    r.add_argument("--apply", action="store_true")
    m = sub.add_parser("mark")
    m.add_argument("--key", required=True)
    rp = sub.add_parser("report")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not _owner():
        return _refuse()
    now = time.time()
    try:
        if args.cmd == "show":
            return _show(now, args.json)
        if args.cmd == "brief":
            return _brief_cmd(args.batch, args.out, now)
        if args.cmd == "run-order":
            text = Path(args.file).expanduser().read_text(encoding="utf-8", errors="replace")
            co = _mod("commute_order")
            got = co.run(text, apply=args.apply, now=now)
            print(co.dry_text(got) if not args.apply else json.dumps(got, indent=2, ensure_ascii=False,
                                                                     default=str))
            return 0 if got.get("ok") else 1
        if args.cmd == "mark":
            print(json.dumps({"ok": True, "mark": mark(args.key)}))
            return 0
        if args.cmd == "report":
            got = report(args.days, today=_local(now).date())
            print(json.dumps(got, indent=None if args.json else 2))
            return 0
    except CommuteError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    return 2


if __name__ == "__main__":
    sys.exit(main())
