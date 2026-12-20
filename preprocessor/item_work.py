#!/usr/bin/env python3
"""The work record: every model call, code's own choices and the owner's
outcomes, kept owner-private for good, as the base for scoring and later
tuning the owner's own model (docs/ARCHITECTURE.md, "The work record";
docs/llm-lanes.md 2.20).

Switch: `"work_record": "on"` in the private remote-llm.json
(`remote_llm.py set work_record on`). Off by default, and off in every
process that is not the owner's: nothing is written then.

Store, <private_dir>/item-work/ (0700, files 0600), written only here:

    YYYY-MM/records.jsonl       one JSON line per record, appended, never
                                rewritten (forget is the one exception)
    YYYY-MM/blobs/<sha256>      each input and output once, gzip, named by
                                the hash of its scrubbed text
    YYYY-MM/records.jsonl.gz    a closed month: compressed, read-only,
    YYYY-MM/SHA256SUMS          with the checksum of every file in it
    index.sqlite                derived: (item key, task, month, offset,
                                record id, time); rebuild-index recreates it
    failures.jsonl              when and where a write failed (no content)

Record kinds, each with `purpose` (work | tuning | evaluation) and the
items it is about (`items`: key, member row ids, conversation id, keep
level, the view sent):

    call      one model call: task, lane, model, local or hosted, harness,
              settings, run id, tokens, latency, input and output hashes
    decision  code's own choice where no model ran: the rule and its inputs
    verdict   what code did with a model's answer: kept, refused, rewritten
    shown     an item shown to the owner: surface, section, rank (Home's
              own lists on change: `change` new, moved, rank, day, gone)
    act       the owner's choice on Home: the choice, the act it is, an
              Undo (its `undo` names the choice it took back)
    outcome   the owner's first act within 48 hours of a `shown`, or a miss
    edit      the assistant's draft (input) and the owner's own text (output):
              `where` card, his edit in a Send card's Edit window
              (draft_capture.note_owner_edit), or sent, the draft against
              the email he sent (the monthly style report's pairs)
    tombstone what forget removed: the key's hash, the date, the count
    turn      one tool-using run of a harness (a chat turn, a lane): the
              prompt code built, the harness's steering, the transcript and
              what it did (the block "tool-using turns" below); `reads`
              says whether the owner-turn rule applied (the proof) and his
              `chat_reads`, and the mediator's `mail_read` decisions of the
              same run id give each kept thread's level and what was read

A scrubber runs before every write and takes out one-time tokens, button
payloads, OAuth and API tokens, passwords, cookies, authorization headers,
sign-in links' codes, pairing, push and relay keys, and secret values from
the environment. Attachment bytes and images are never stored: a hash, a
name and a size stand in for them.

Writing never breaks or slows its caller: every public writer swallows its
own failure, counts it and returns. Appends take a shared lock on the store
and give up after BUSY_WAIT_S while forget or close-month holds it.

Only an owner process holds the store. A resident process writes nothing
(the switch reads off there) and cannot read it: the private dir is the
owner's, 0700. Nothing here sends a stored input to any model: the offline
replay reads and scores, and a model-calling replay is a later step whose
hosted half rebuilds its packet through briefing_review.item_record.

CLI (as the owner):
    item_work.py stats                      counts and bytes by month, task, purpose
    item_work.py rebuild-index              recreate index.sqlite from the months
    item_work.py close-month [--month M]    close every past month (or M)
    item_work.py verify [--month M]         check closed months' checksums
    item_work.py outcomes [--day D]         join `shown` to the owner's first act
                                            (default: three days ago)
    item_work.py replay --day D --task T --offline
                                            score stored outputs against outcomes
    item_work.py nightly                    close-month, outcomes, drain-turns: the owner's cron
    item_work.py drain-turns                record the turns waiting in pending/
    item_work.py forget --item <key> [--yes]
                                            remove one item's records
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import contextvars
import fcntl
import gzip
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust  # noqa: E402

DIRNAME = "item-work"
RECORDS = "records.jsonl"
CLOSED = "records.jsonl.gz"
SUMS = "SHA256SUMS"
BLOBS = "blobs"
INDEX = "index.sqlite"
FAILURES = "failures.jsonl"
LOCK = ".lock"
SCHEMA = 1
KINDS = ("call", "decision", "verdict", "shown", "act", "outcome", "edit", "tombstone")
PURPOSES = ("work", "tuning", "evaluation")
VIEWS = ("full", "summary", "fixed line", "none")
PURPOSE_ENV = "EA_WORK_PURPOSE"
SWITCH = "work_record"
# How long an append waits for forget or close-month before it gives up.
BUSY_WAIT_S = 1.0
# How long a read of the switch stands in this process.
SWITCH_TTL_S = 30.0
# One failure line per place and error kind per this many seconds.
FAILURE_EVERY_S = 60.0
# The owner's first act counts within this window after an item is shown.
WINDOW = timedelta(hours=48)
# A send's edit measure (draft_ab) counts for a send close this near it.
SEND_PAIR_S = 600
# outcomes with no --day: this many days back, so every window has closed.
OUTCOME_LAG_DAYS = 3
# The acts an outcome names after its first.
THEN_MAX = 3
# An `edit` record's `where`: the owner's edit in a Send card's Edit window,
# and the draft against the email he sent.
CARD_EDIT = "card"
SENT_EDIT = "sent"
EDIT_TASK = "draft_edit"
# How long before a send an edit in the card still names it: a draft can
# wait days between the edit and the send.
EDIT_LOOKBACK = timedelta(days=14)
# Home's `shown` records that are no showing of their own: a rank move is
# the same showing, and `gone` says it left.
NOT_A_SHOWING = ("rank", "gone")
SECRET = "<secret>"

BACKUP_NOTE = ("The nightly mirror and any weekly backup checkpoint still hold the old months. "
               "Remove the item there too, or let those copies age out.")

# One module under either name, so the frame `about` sets is the one the
# call hooks read however a caller imported this file.
sys.modules.setdefault("item_work", sys.modules[__name__])
sys.modules.setdefault("preprocessor.item_work", sys.modules[__name__])

COUNTS = {"written": 0, "failed": 0, "busy": 0, "skipped": 0}
_FAILED_AT: dict[str, float] = {}
_SWITCH: dict = {"at": -1e18, "on": False}
_ENV_SECRETS: list[str] | None = None
_FRAME: contextvars.ContextVar = contextvars.ContextVar("item_work_frame", default=None)


# ── who may write, and where ──────────────────────────────────────────

def _owner() -> bool:
    return owner_trust.is_owner_process()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _zone():
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(_zone()).isoformat(timespec="seconds")


def _utc(ts) -> datetime | None:
    """An aware UTC time from an ISO string (a `Z`, an offset, or none:
    then UTC); None when it is not one."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _utc_text(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def enabled() -> bool:
    """The switch, read at most every SWITCH_TTL_S: on only in an owner
    process whose private remote-llm.json says `"work_record": "on"`."""
    mono = time.monotonic()
    if mono - _SWITCH["at"] < SWITCH_TTL_S:
        return _SWITCH["on"]
    on = False
    try:
        if _owner():
            import remote_llm
            on = remote_llm.config().get(SWITCH) == "on"
    except Exception:
        on = False
    _SWITCH.update(at=mono, on=on)
    return on


def reset_switch() -> None:
    """Forget the cached switch, so the next write reads it again."""
    _SWITCH.update(at=-1e18, on=False)


def root() -> Path:
    """<private_dir>/item-work, created 0700 and checked: a directory this
    process owns, not a link, outside every resident tree, with no group or
    other bits. Raises OwnerTrustError or OSError."""
    d = owner_trust.private_dir() / DIRNAME
    if owner_trust.inside_roots(d, owner_trust.resident_roots()):
        raise owner_trust.OwnerTrustError(f"{d} lies in the resident's space")
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    st = owner_trust.check_owner_dir(d)
    if st.st_mode & 0o077:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    return d


def _subdir(parent: Path, name: str) -> Path:
    d = parent / name
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    owner_trust.check_owner_dir(d)
    return d


def _month_of(dt: datetime) -> str:
    return dt.astimezone(_zone()).strftime("%Y-%m")


def _months(base: Path) -> list[str]:
    return sorted(p.name for p in base.iterdir()
                  if p.is_dir() and not p.is_symlink() and re.fullmatch(r"\d{4}-\d{2}", p.name))


def _closed(mdir: Path) -> bool:
    return (mdir / CLOSED).exists()


@contextlib.contextmanager
def _store_lock(base: Path, exclusive: bool, wait: float | None):
    """The store's lock: shared for an append, exclusive for forget and
    close-month. With `wait`, raise BlockingIOError once that many seconds
    pass without it."""
    fd = os.open(base / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if wait is None:
            fcntl.flock(fd, mode)
        else:
            end = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise
                    time.sleep(0.02)
        yield
    finally:
        os.close(fd)


def _open_append(path: Path) -> int:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1:
        os.close(fd)
        raise owner_trust.OwnerTrustError(f"{path} is not this process's own single-linked file")
    if st.st_mode & 0o777 != 0o600:
        os.fchmod(fd, 0o600)
    return fd


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _fail(where: str, e: BaseException) -> None:
    """Count a failed write and note it once a minute per place and kind:
    the place and the error's type, never its text (it may hold content)."""
    COUNTS["failed"] += 1
    tag = f"{where}:{type(e).__name__}"
    mono = time.monotonic()
    if mono - _FAILED_AT.get(tag, -1e18) < FAILURE_EVERY_S:
        return
    _FAILED_AT[tag] = mono
    try:
        fd = _open_append(root() / FAILURES)
        try:
            _write_all(fd, (json.dumps({"ts": _utc_text(_now()), "where": where,
                                        "error": type(e).__name__}) + "\n").encode())
        finally:
            os.close(fd)
    except Exception:
        pass


# ── the scrubber ──────────────────────────────────────────────────────

# Keys whose value is a secret wherever they appear (lowercase, `-` as `_`).
SECRET_KEYS = frozenset({
    "token", "access_token", "refresh_token", "id_token", "auth_token", "bearer",
    "confirm_token", "confirmation_token", "one_time_token", "card_token", "csrf_token",
    "session_token", "pair_token", "pairing_token", "relay_key", "relay_token", "push_key",
    "p256dh", "psk", "private_key", "vapid_private_key", "device_private",
    "api_key", "apikey", "x_api_key", "client_secret", "secret", "secret_key",
    "password", "passwd", "pwd", "passphrase", "cookie", "cookies", "set_cookie",
    "authorization", "proxy_authorization", "auth", "auth_header", "otp", "code_verifier",
})
SECRET_SUFFIXES = ("_token", "_secret", "_password", "_api_key", "_apikey", "_cookie", "_psk")
# Keys that hold a button's payload, inside a list of actions or buttons.
PAYLOAD_KEYS = frozenset({"value", "payload", "callback_data", "action_value"})
ACTION_LISTS = frozenset({"actions", "buttons", "elements", "choices_payload"})
# Keys that hold attachment bytes: a hash and a size stand in.
BYTES_KEYS = frozenset({"contentbytes", "content_bytes", "attachment_bytes", "file_bytes",
                        "raw_bytes", "base64", "image_base64", "data_base64"})
IMAGE_TYPES = frozenset({"image_url", "image", "input_image"})

_DATA_URI = re.compile(r"data:[\w.+-]+/[\w.+-]+(?:;[\w=.+-]+)*;base64,[A-Za-z0-9+/=_-]+")
_LONG_B64 = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{400,}={0,2}")
_BYTES_FIELD = re.compile(r'(?i)("(?:contentBytes|content_bytes|attachment_bytes|file_bytes|raw_bytes|base64|'
                          r'image_base64|data_base64)"\s*:\s*)"([^"\\]*)"')
_AUTH_LINE = re.compile(r"(?im)^(\s*(?:proxy-)?authorization\s*:\s*).+$")
_COOKIE_LINE = re.compile(r"(?im)^(\s*(?:set-)?cookie\s*:\s*).+$")
_URL = re.compile(r"https?://[^\s\"'<>)\]]+")
_URL_PARAM = re.compile(
    r"(?i)([?&#;](?:code|state|token|access_token|refresh_token|id_token|otp|ticket|sig|signature|auth|"
    r"key|apikey|api_key|password|session|sid|t|login_token|magic|nonce|client_secret|pair|pairing|"
    r"psk|secret)=)[^&#;\s\"'<>]+")
_PUSH_URL = re.compile(r"(?i)(https://(?:[a-z0-9.-]*push[a-z0-9.-]*|fcm\.googleapis\.com/fcm/send|"
                       r"[a-z0-9.-]*notify\.windows\.com)/)\S+")
_FLAG = re.compile(r"(?i)(--(?:confirm-token|card-token|token|api-key|password|secret|client-secret|"
                   r"pair-token)[= ])\S+")
_AUTH_INLINE = re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)(?:(?:bearer|basic|token|digest)\s+)?"
                          r"[^\s\"',;}]+")
_ENV_NAMED = re.compile(r"(?i)token|secret|passw|api_?key|credential|private_?key|cookie|auth|session|"
                        r"pair|psk|relay|push|vapid")
# A value after a name that reads as a secret (`token=`, `"api_key": `):
# the word is found first, then the rest of the name and the value after it.
_SECRET_WORD = re.compile(r"(?i)token|secret|passw(?:or)?d?|api[_-]?key|credential|private[_-]?key|"
                          r"cookie|authorization|psk|relay[_-]?key|push[_-]?key|p256dh")
_NAMED_TAIL = re.compile(r"[A-Za-z0-9_.-]*\"?\s*[:=]\s*\"?([^\s\",;}]{4,})")


def _token_rules() -> list:
    """log_redact's token shapes, without its bearer-or-basic rule (which
    would take the word after "basic" in any sentence), and a bearer rule
    that wants a token's length."""
    try:
        import log_redact
        rules = [(rx, rep) for rx, rep in log_redact.TOKEN_RULES if "bearer" not in rx.pattern]
    except Exception:
        rules = []
    return rules + [(re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 " + SECRET)]


TOKEN_RULES = _token_rules()


def _env_secrets() -> list[str]:
    """Secret values this process holds: environment entries whose names
    read as secrets (and the owner's named secrets), longest first."""
    global _ENV_SECRETS
    if _ENV_SECRETS is None:
        vals = set()
        for k, v in os.environ.items():
            if v and len(v) >= 8 and (k in owner_trust.SECRET_KEYS or _ENV_NAMED.search(k)) \
                    and not os.path.isabs(v):
                vals.add(v)
        try:
            vals |= {v for v in owner_trust.private_secrets().values() if v and len(v) >= 8}
        except Exception:
            pass
        _ENV_SECRETS = sorted(vals, key=len, reverse=True)
    return _ENV_SECRETS


def _digest(raw: bytes) -> dict:
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def _b64_bytes(text: str) -> bytes:
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), validate=False)
    except Exception:
        return text.encode()


def _attachment(text: str) -> str:
    d = _digest(_b64_bytes(text.split(",", 1)[-1]))
    return f"<attachment sha256={d['sha256']} bytes={d['bytes']}>"


def _named_values(text: str) -> str:
    """Each value after a secret's name replaced; a count (all digits,
    `max_tokens: 1500`) stays."""
    out, pos = [], 0
    for m in _SECRET_WORD.finditer(text):
        if m.start() < pos:
            continue
        tail = _NAMED_TAIL.match(text, m.end())
        if not tail or tail.group(1).isdigit():
            continue
        out += [text[pos:tail.start(1)], SECRET]
        pos = tail.end(1)
    out.append(text[pos:])
    return "".join(out)


def scrub_text(text: str) -> str:
    """`text` with every secret shape and binary run replaced."""
    if not text:
        return text
    t = _DATA_URI.sub(lambda m: _attachment(m.group(0)), text)
    t = _LONG_B64.sub(lambda m: _attachment(m.group(0)), t)
    t = _BYTES_FIELD.sub(lambda m: m.group(1) + json.dumps(_attachment(m.group(2))), t)
    for rx, rep in TOKEN_RULES:
        t = rx.sub(rep, t)
    t = _AUTH_LINE.sub(lambda m: m.group(1) + SECRET, t)
    t = _COOKIE_LINE.sub(lambda m: m.group(1) + SECRET, t)
    t = _AUTH_INLINE.sub(lambda m: m.group(1) + SECRET, t)
    t = _PUSH_URL.sub(lambda m: m.group(1) + SECRET, t)
    t = _URL.sub(lambda m: _URL_PARAM.sub(lambda p: p.group(1) + SECRET, m.group(0)), t)
    t = _FLAG.sub(lambda m: m.group(1) + SECRET, t)
    t = _named_values(t)
    for v in _env_secrets():
        if v in t:
            t = t.replace(v, SECRET)
    return t


def _secret_key(k: str) -> bool:
    n = str(k).lower().replace("-", "_")
    return n in SECRET_KEYS or n.endswith(SECRET_SUFFIXES)


def scrub(obj, _parent: str = ""):
    """A copy of `obj` with secrets, payloads and attachment bytes taken
    out: by key anywhere in the structure, by shape in every string."""
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, (bytes, bytearray, memoryview)):
        d = _digest(bytes(obj))
        return f"<attachment sha256={d['sha256']} bytes={d['bytes']}>"
    if isinstance(obj, dict):
        if obj.get("type") == "image" and "sha256" in obj:
            return dict(obj)
        if str(obj.get("type") or "").lower() in IMAGE_TYPES:
            raw = json.dumps(obj, sort_keys=True, default=str).encode()
            return {"type": "image", **_digest(raw), "name": str(obj.get("name") or "")[:200]}
        out = {}
        for k, v in obj.items():
            key = str(k)
            low = key.lower().replace("-", "_")
            if _secret_key(key) and v not in (None, "", 0, False) and not isinstance(v, (int, float)):
                out[key] = SECRET
            elif low in BYTES_KEYS and isinstance(v, (str, bytes, bytearray)):
                raw = v if isinstance(v, (bytes, bytearray)) else _b64_bytes(v)
                out[key] = _digest(bytes(raw))
            elif _parent in ACTION_LISTS and low in PAYLOAD_KEYS:
                out[key] = "<payload>"
            else:
                out[key] = scrub(v, low)
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub(v, _parent) for v in obj]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return scrub_text(str(obj))


# ── items and context ─────────────────────────────────────────────────

def item_key(*, case: str = "", conversation_id: str = "", row_id: str = "") -> str:
    """The item key by the one rule (item_registry.key_of): `case:<id>` for
    a work case, else `conv:<conversation id>`, else `row:<ledger id>`; ''
    for none. A record keeps its member rows too: a row merged into
    another (item_merges) keeps its own `row:` key here, and the outcomes
    join follows the merge to the primary (item_registry.primary)."""
    return _registry().key_of(case=case, conv=conversation_id, row=row_id)


def _registry():
    import item_registry
    return item_registry


def item(*, rows=(), conv: str = "", case: str = "", keep: str = "", view: str = "",
         ref: str = "", key: str = "", **extra) -> dict:
    """One item descriptor: its key (`key` when the caller has the
    registry's, else by the one rule), member row ids, conversation id,
    and where known its keep level, the view the model got and its ref in
    the input (the marker forget cuts by)."""
    rows = [str(r) for r in rows if r]
    d = {"key": str(key or "") or item_key(case=case, conversation_id=conv, row_id=rows[0] if rows else ""),
         "rows": rows, "conv": str(conv or "")}
    if case:
        d["case"] = str(case)
    for k, v in (("keep", keep), ("view", view), ("ref", ref)):
        if v:
            d[k] = str(v)
    for k, v in extra.items():
        if v not in (None, "", [], {}):
            d[k] = v
    return d


def item_of(obj: dict | None, *, keep: str | None = None, view: str = "", ref: str = "",
            row_id: str = "", **extra) -> dict:
    """An item descriptor from a ledger row, a briefing candidate or a
    Home list entry: `ledger_id` (or `row_id`), `conversation_id`, a
    case's id and rows, `keep_level`."""
    o = obj if isinstance(obj, dict) else {}
    rows = [row_id or o.get("ledger_id") or ""]
    rows += list(o.get("case_rows") or o.get("letter_rows") or [])
    case = o.get("_case") or (o.get("case") if o.get("kind") in ("case", "letter") else "") or ""
    return item(rows=list(dict.fromkeys(r for r in rows if r)), conv=o.get("conversation_id") or "",
                case=str(case), keep=keep if keep is not None else (o.get("keep_level") or ""),
                view=view, ref=ref, **extra)


@contextlib.contextmanager
def about(*, task: str = "", items=None, purpose: str = "", template: str = "", **extra):
    """Name the task, the items and the purpose of the model calls made
    inside: the call hooks read them. Yields the frame; `frame["calls"]`
    lists the call records made in it. Never raises on its own account."""
    parent = _FRAME.get()
    frame = {"task": task or (parent or {}).get("task") or "",
             "items": list(items) if items is not None else list((parent or {}).get("items") or []),
             "purpose": purpose or (parent or {}).get("purpose") or "",
             "template": template or (parent or {}).get("template") or "",
             "extra": {**((parent or {}).get("extra") or {}), **extra}, "calls": []}
    token = _FRAME.set(frame)
    try:
        yield frame
    finally:
        try:
            _FRAME.reset(token)
        except Exception:
            pass
        if parent is not None:
            parent["calls"].extend(frame["calls"])


def current() -> dict:
    """The frame the code runs in now (about): {"task", "items", ...}, or {}."""
    frame = _FRAME.get()
    return dict(frame) if isinstance(frame, dict) else {}


# Lanes (remote_llm purposes, hosted_text tasks) and the task each is.
TASKS = (("briefing-morning", "plan"), ("briefing-afternoon", "plan"),
         ("briefing-backlog", "reply_queue"), ("briefing-review", "review"),
         ("briefing-audit", "audit"), ("weekly-audit", "audit"), ("chat-home-deeper", "deeper"),
         ("chat-home-case", "deeper"), ("chat-home", "home"), ("chat-thread-state", "thread_state"),
         ("draft-", "draft"), ("voice-eval", "draft"), ("mail-extract", "extract"),
         ("mail-tune", "extract"), ("mail-tag", "tag"), ("mail-image", "image"),
         ("mail-ask", "ask"), ("sched-", "scheduling"), ("tool-gateway", "chat"),
         ("digest-", "digest"), ("ghost-", "evaluation"), ("reconcile", "reconcile"),
         ("plugin:", "plugin"), ("ping", "ping"), ("review", "review"),
         ("thread_state", "thread_state"), ("tagging", "tag"), ("briefing", "deeper"))
EVALUATION_LANES = ("voice-eval", "ghost-", "draft-backtest", "ping", "reconcile-ping")
TUNING_LANES = ("mail-tune",)


def task_of(lane: str) -> str:
    lane = str(lane or "")
    for prefix, task in TASKS:
        if lane == prefix or lane.startswith(prefix):
            return task
    return lane or "other"


def purpose_of(lane: str = "", frame: dict | None = None) -> str:
    """work, tuning or evaluation: the frame's word, then EA_WORK_PURPOSE,
    then the lane's name (a tuning run's `mail-tune*`, an evaluation's
    `voice-eval*`, `ghost-*`, `draft-backtest`, a ping)."""
    for p in ((frame or {}).get("purpose"), os.environ.get(PURPOSE_ENV, "")):
        if p in PURPOSES:
            return p
    lane = str(lane or "")
    if lane.startswith(TUNING_LANES):
        return "tuning"
    if lane.startswith(EVALUATION_LANES):
        return "evaluation"
    return "work"


# ── writing ───────────────────────────────────────────────────────────

def _canon(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=str).encode("utf-8")


def _put_blob(mdir: Path, raw: bytes) -> str:
    """Store `raw` once in the month (gzip), named by its sha256."""
    sha = hashlib.sha256(raw).hexdigest()
    bdir = _subdir(mdir, BLOBS)
    if os.path.lexists(bdir / sha):
        return sha
    tmp = f".{sha}.{secrets.token_hex(4)}.tmp"
    fd = os.open(bdir / tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            _write_all(fd, gzip.compress(raw, compresslevel=6, mtime=0))
        finally:
            os.close(fd)
        os.replace(bdir / tmp, bdir / sha)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(bdir / tmp)
        raise
    return sha


def _new_id(now: datetime) -> str:
    return f"{int(now.timestamp() * 1000):x}-{secrets.token_hex(4)}"


def _append(rec: dict, blobs: dict | None = None, *, now: datetime | None = None,
            base: Path | None = None, wait: float = BUSY_WAIT_S) -> str:
    """Scrub, store the blobs, append one line; the record id. Raises."""
    now = now or _now()
    base = base or root()
    with _store_lock(base, False, wait):
        month = _month_of(now)
        mdir = _subdir(base, month)
        if _closed(mdir):
            mdir = _subdir(base, _month_of(_now()))
            if _closed(mdir):
                raise RuntimeError("the month is closed")
        out = {"v": SCHEMA, "id": rec.get("id") or _new_id(now), "ts": _iso(now)}
        out.update({k: v for k, v in rec.items() if k not in ("id", "ts", "v")})
        for name, value in (blobs or {}).items():
            if value is None:
                out[name] = ""
                continue
            raw = _canon(scrub(value))
            out[name] = _put_blob(mdir, raw)
            out.setdefault("chars", {})[name] = len(raw)
        line = _canon(scrub(out)) + b"\n"
        fd = _open_append(mdir / RECORDS)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _write_all(fd, line)
        finally:
            os.close(fd)
    COUNTS["written"] += 1
    return out["id"]


def write(kind: str, rec: dict, blobs: dict | None = None, *, where: str = "") -> str:
    """One record of `kind` when the switch is on; the record id, or ''.
    Never raises: a failure is counted and noted (failures.jsonl)."""
    try:
        if not enabled():
            COUNTS["skipped"] += 1
            return ""
        frame = _FRAME.get() or {}
        rec = dict(rec, kind=kind)
        rec.setdefault("purpose", purpose_of(rec.get("lane", ""), frame))
        rec.setdefault("task", frame.get("task") or task_of(rec.get("lane", "")))
        if "items" not in rec:
            rec["items"] = list(frame.get("items") or [])
        run_id = os.environ.get("EA_RUN_ID", "")
        if run_id and "run_id" not in rec:
            rec["run_id"] = run_id[:64]
        if frame.get("extra"):
            rec.setdefault("context", frame["extra"])
        rid = _append(rec, blobs)
        if kind == "call" and frame:
            frame["calls"].append(rid)
        return rid
    except BlockingIOError:
        COUNTS["busy"] += 1
        return ""
    except Exception as e:
        _fail(where or kind, e)
        return ""


def _local_call(messages, *, lane: str, model: str, settings: dict, ok: bool, contents=None,
               usage: dict | None = None, latency_ms=None, queue_ms=None, error: str = "",
               finish=None) -> str:
    """remote_llm's hook: one call to the owner's own model."""
    if not enabled():
        COUNTS["skipped"] += 1
        return ""
    frame = _FRAME.get() or {}
    u = usage or {}
    out = None
    if contents:
        out = contents[0] if len(contents) == 1 else list(contents)
    rec = {"lane": lane, "model": model, "where": "local", "harness": "openai-compatible",
           "settings": {k: v for k, v in (settings or {}).items() if v not in (None, "", {})},
           "tokens": {"in": u.get("prompt_tokens"), "out": u.get("completion_tokens")},
           "latency_ms": latency_ms, "ok": bool(ok)}
    if queue_ms is not None:
        rec["queue_ms"] = queue_ms
    if finish:
        rec["finish"] = finish
    if error:
        rec["error"] = str(error)[:300]
    if frame.get("template"):
        rec["template"] = frame["template"]
    return write("call", rec, {"input": list(messages or []), "output": out}, where="local_call")


def _hosted_call(task: str, prompt: str, result: dict, *, model: str, seconds: float,
                timeout=None, harness: str = "") -> str:
    """hosted_text's hook: one tool-less call to a hosted model."""
    if not enabled():
        COUNTS["skipped"] += 1
        return ""
    frame = _FRAME.get() or {}
    r = result or {}
    used = str(r.get("model_used") or model or "")
    u = r.get("usage") or {}
    if not harness:
        try:
            import model_routing
            harness = model_routing.harness_of(used)
        except Exception:
            harness = ""
    rec = {"lane": task, "model": used, "where": "hosted", "harness": harness or "",
           "settings": {k: v for k, v in (("model", model), ("timeout", timeout)) if v},
           "tokens": {"in": u.get("input_tokens") or u.get("prompt_tokens"),
                      "out": u.get("output_tokens") or u.get("completion_tokens")},
           "latency_ms": int(seconds * 1000), "ok": not r.get("rc") and bool(r.get("text"))}
    if r.get("cost_usd") is not None:
        rec["cost_usd"] = r.get("cost_usd")
    if r.get("fell_back"):
        rec["fell_back"] = str(r["fell_back"])[:200]
    if r.get("rc") and r.get("stderr"):
        rec["error"] = str(r["stderr"])[-300:]
    if frame.get("template"):
        rec["template"] = frame["template"]
    return write("call", rec, {"input": {"prompt": prompt}, "output": r.get("text") or None},
                 where="hosted_call")


def _decision(rule: str, *, inputs: dict | None = None, choice: str = "", items=None,
             results=None, task: str = "", run_id: str = "") -> str:
    """Code's own choice where no model ran: the rule, its inputs, and per
    item what it chose (`results`: [{key, ref, choice, why}]). `run_id`
    names the run it was made for (the mediator's, which has no
    EA_RUN_ID of its own), so the run's `turn` record joins it."""
    rec = {"rule": rule, "inputs": inputs or {}}
    if run_id:
        rec["run_id"] = str(run_id)[:64]
    if choice:
        rec["choice"] = choice
    if results:
        rec["results"] = list(results)
    if items is not None:
        rec["items"] = list(items)
    if task:
        rec["task"] = task
    return write("decision", rec, where="decision")


def _verdict(results, *, calls=(), items=None, task: str = "", what: str = "") -> str:
    """What code did with a model's answer, per item: [{key, ref, verdict
    (kept | refused | rewritten), why}]."""
    rec = {"calls": [c for c in calls if c], "results": list(results or [])}
    if what:
        rec["what"] = what
    if items is not None:
        rec["items"] = list(items)
    if task:
        rec["task"] = task
    return write("verdict", rec, where="verdict")


def _shown(surface: str, entries) -> int:
    """One `shown` record per item a surface showed: [(item descriptor,
    section, rank)], or with a fourth part, the fields Home adds (change,
    since, ref, was). The number written."""
    n = 0
    for entry in entries or []:
        d, section, rank = entry[:3]
        more = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
        rec = {**more, "surface": surface, "section": section, "rank": rank, "items": [d],
               "task": "shown", "purpose": "work"}
        if d.get("key") and write("shown", rec, where="shown"):
            n += 1
    return n


def _act(surface: str, choice: str, d: dict, **fields) -> str:
    """The owner's choice on a surface (Home): its act word (home_act),
    the item, and what the caller adds (deferred, undo, words, day)."""
    rec = {"surface": surface, "choice": str(choice or "")[:80], "act": home_act(choice),
           "items": [d] if d and d.get("key") else [], "task": "act", "purpose": "work"}
    rec.update({k: v for k, v in fields.items() if v not in (None, "", [], {})})
    return write("act", rec, where="act")


def _edit(where: str, d: dict, before: str, after: str, **fields) -> str:
    """The assistant's draft and the owner's own text for one draft
    (`where`: CARD_EDIT or SENT_EDIT), as the input and output blobs, so
    forget treats them as any record's; the item with its keep level, and
    what the caller adds (draft id, subject, the figures)."""
    rec = {"where": str(where or ""), "items": [d] if d and d.get("key") else [],
           "task": EDIT_TASK, "purpose": "work"}
    rec.update({k: v for k, v in fields.items() if v not in (None, "", [], {})})
    return write("edit", rec, {"input": before or "", "output": after or ""}, where="edit")


# The public writers: each never raises into its caller.

def _safe(fn, where: str, empty, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as e:
        _fail(where, e)
        return empty


def local_call(messages, **kw) -> str:
    """remote_llm's hook: one call to the owner's own model (see
    _local_call for the keywords); the record id, or ''."""
    return _safe(_local_call, "local_call", "", messages, **kw)


def hosted_call(task: str, prompt: str, result: dict, **kw) -> str:
    """hosted_text's hook: one tool-less call to a hosted model; the
    record id, or ''."""
    return _safe(_hosted_call, "hosted_call", "", task, prompt, result, **kw)


def decision(rule: str, **kw) -> str:
    """Code's own choice where no model ran (see _decision)."""
    return _safe(_decision, "decision", "", rule, **kw)


def verdict(results, **kw) -> str:
    """What code did with a model's answer (see _verdict)."""
    return _safe(_verdict, "verdict", "", results, **kw)


def shown(surface: str, entries) -> int:
    """Each item a surface showed (see _shown); the number written."""
    return _safe(_shown, "shown", 0, surface, entries)


def act(surface: str, choice: str, d: dict, **fields) -> str:
    """The owner's choice on Home (see _act); the record id, or ''."""
    return _safe(_act, "act", "", surface, choice, d, **fields)


def edit(where: str, d: dict, before: str, after: str, **fields) -> str:
    """The assistant's draft and the owner's text (see _edit); the record
    id, or ''."""
    return _safe(_edit, "edit", "", where, d, before, after, **fields)


def edits(where: str = "", *, since: datetime | None = None, base: Path | None = None) -> list[dict]:
    """The `edit` records (of `where`) since `since` (default: all), oldest
    first; [] when the record is off or unreadable. Never raises."""
    try:
        if not enabled():
            return []
        base = base or root()
        sync(base)
        recs = between(base, since or datetime(1970, 1, 1, tzinfo=timezone.utc),
                       _now() + timedelta(days=1), kind="edit")
        return [r for r in recs if not where or r.get("where") == where]
    except Exception as e:
        _fail("edits", e)
        return []


# ── reading ───────────────────────────────────────────────────────────

def _month_stream(mdir: Path):
    """The month's records as a binary stream (the closed file decompressed)."""
    if _closed(mdir):
        return gzip.open(mdir / CLOSED, "rb")
    return open(mdir / RECORDS, "rb")


def _lines(mdir: Path, start: int = 0):
    """(offset, record or None, bytes) of each whole line from `start`; a
    torn last line is left for the next read."""
    try:
        f = _month_stream(mdir)
    except FileNotFoundError:
        return
    with f:
        if start:
            f.seek(start)
        off = start
        for line in f:
            if not line.endswith(b"\n"):
                return
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            yield off, rec if isinstance(rec, dict) else None, len(line)
            off += len(line)


def month_lines(mdir: Path, start: int = 0):
    """(offset, record) of each whole line from `start` that holds one."""
    for off, rec, _n in _lines(mdir, start):
        if rec is not None:
            yield off, rec


def records(base: Path | None = None, *, months=None):
    """Every record, oldest month first: (month, offset, record)."""
    base = base or root()
    for m in months or _months(base):
        for off, rec in month_lines(base / m):
            yield m, off, rec


def blob(month: str, sha: str, base: Path | None = None):
    """A stored input or output, decoded; None when absent."""
    if not sha or not re.fullmatch(r"[0-9a-f]{64}", sha):
        return None
    base = base or root()
    try:
        raw = gzip.decompress(owner_trust.read_owner_file(base / month / BLOBS / sha))
    except (OSError, owner_trust.OwnerTrustError):
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", errors="replace")


# ── the index ─────────────────────────────────────────────────────────

INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS months (month TEXT PRIMARY KEY, indexed INTEGER NOT NULL DEFAULT 0,
                                   closed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, month TEXT, offset INTEGER, bytes INTEGER,
                                    kind TEXT, task TEXT, purpose TEXT, ts TEXT, ts_utc TEXT,
                                    input TEXT, output TEXT);
CREATE TABLE IF NOT EXISTS refs (ref TEXT, record_id TEXT, task TEXT, month TEXT, offset INTEGER,
                                 ts_utc TEXT);
CREATE INDEX IF NOT EXISTS refs_ref ON refs(ref);
CREATE INDEX IF NOT EXISTS records_ts ON records(ts_utc);
CREATE INDEX IF NOT EXISTS records_month ON records(month);
"""


def _index(base: Path) -> sqlite3.Connection:
    """The index of the store at `base`, which is always root(): the path
    is built from the private dir, so the owner trust check can see it."""
    path = owner_trust.private_dir() / DIRNAME / INDEX
    if os.path.realpath(base) != os.path.realpath(path.parent):
        raise ValueError(f"{base} is not the work record's store")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    os.close(fd)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.executescript(INDEX_SCHEMA)
    return conn


def _refs_of(rec: dict) -> list[str]:
    out = []
    for d in rec.get("items") or []:
        if not isinstance(d, dict):
            continue
        out.append(str(d.get("key") or ""))
        out += [f"row:{r}" for r in d.get("rows") or []]
        if d.get("conv"):
            out.append(f"conv:{d['conv']}")
        if d.get("case"):
            out.append(f"case:{d['case']}")
    return list(dict.fromkeys(r for r in out if r)) or [""]


def _index_month(conn: sqlite3.Connection, base: Path, month: str) -> int:
    mdir = base / month
    row = conn.execute("SELECT indexed, closed FROM months WHERE month = ?", (month,)).fetchone()
    start, was_closed = (row[0], row[1]) if row else (0, 0)
    closed = _closed(mdir)
    if was_closed and closed:
        return 0
    n, end = 0, start
    for off, rec, raw_len in _lines(mdir, start):
        end = off + raw_len
        if rec is None:
            continue
        ts_utc = _utc(rec.get("ts"))
        tu = _utc_text(ts_utc) if ts_utc else ""
        rid = str(rec.get("id") or f"{month}:{off}")
        conn.execute("INSERT OR REPLACE INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, month, off, raw_len, rec.get("kind") or "", rec.get("task") or "",
                      rec.get("purpose") or "", rec.get("ts") or "", tu,
                      rec.get("input") or "", rec.get("output") or ""))
        conn.executemany("INSERT INTO refs VALUES (?,?,?,?,?,?)",
                         [(r, rid, rec.get("task") or "", month, off, tu) for r in _refs_of(rec)])
        n += 1
    # The offset after the last whole line: the next read starts there.
    conn.execute("INSERT OR REPLACE INTO months VALUES (?,?,?)", (month, end, 1 if closed else 0))
    return n


def sync(base: Path | None = None) -> int:
    """Bring the index up to the months: the lines appended since the last
    read, and the months not seen yet. The number of records added."""
    base = base or root()
    conn = _index(base)
    try:
        n = 0
        with conn:
            for m in _months(base):
                n += _index_month(conn, base, m)
        return n
    finally:
        conn.close()


def _drop_month(conn: sqlite3.Connection, month: str) -> None:
    conn.execute("DELETE FROM records WHERE month = ?", (month,))
    conn.execute("DELETE FROM refs WHERE month = ?", (month,))
    conn.execute("DELETE FROM months WHERE month = ?", (month,))


def rebuild_index(base: Path | None = None) -> int:
    """Recreate index.sqlite from the months; the records indexed."""
    base = base or root()
    for suffix in ("", "-journal", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(base / (INDEX + suffix))
    return sync(base)


def dump_index(base: Path | None = None) -> dict:
    """Every table of the index, sorted: what rebuild-index must reproduce."""
    base = base or root()
    conn = _index(base)
    try:
        return {t: sorted(tuple(r) for r in conn.execute(f"SELECT * FROM {t}"))
                for t in ("months", "records", "refs")}
    finally:
        conn.close()


def _query(base: Path, sql: str, args=()) -> list[tuple]:
    conn = _index(base)
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def _load(base: Path, picks) -> list[dict]:
    """The records at (month, offset) pairs, each month read once."""
    by_month: dict[str, set] = {}
    for m, off in picks:
        by_month.setdefault(m, set()).add(off)
    out = []
    for m in sorted(by_month):
        want = by_month[m]
        for off, rec in month_lines(base / m):
            if off in want:
                out.append(dict(rec, _month=m))
    return out


def between(base: Path, start: datetime, end: datetime, kind: str = "", task: str = "") -> list[dict]:
    """The records with start <= time < end (and of `kind`, `task`)."""
    sql = "SELECT month, offset FROM records WHERE ts_utc >= ? AND ts_utc < ?"
    args: list = [_utc_text(start), _utc_text(end)]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    if task:
        sql += " AND task = ?"
        args.append(task)
    recs = _load(base, _query(base, sql, args))
    return sorted(recs, key=lambda r: (_utc(r.get("ts")) or _now(), r.get("id") or ""))


# ── stats ─────────────────────────────────────────────────────────────

def _dir_bytes(d: Path) -> int:
    total = 0
    with contextlib.suppress(FileNotFoundError):
        for p in d.rglob("*"):
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
    return total


def stats(base: Path | None = None) -> dict:
    """Counts and bytes by month, task and purpose; the closed months; the
    failures noted."""
    base = base or root()
    sync(base)
    out: dict = {"months": {}, "tasks": {}, "purposes": {}, "kinds": {}}
    for m, task, purpose, kind, n, nbytes in _query(
            base, "SELECT month, task, purpose, kind, COUNT(*), SUM(bytes) FROM records "
                  "GROUP BY month, task, purpose, kind"):
        mo = out["months"].setdefault(m, {"records": 0, "record_bytes": 0})
        mo["records"] += n
        mo["record_bytes"] += nbytes or 0
        for key, name in (("tasks", task), ("purposes", purpose), ("kinds", kind)):
            slot = out[key].setdefault(name or "?", {"records": 0, "record_bytes": 0})
            slot["records"] += n
            slot["record_bytes"] += nbytes or 0
    for m in _months(base):
        mo = out["months"].setdefault(m, {"records": 0, "record_bytes": 0})
        mo["closed"] = _closed(base / m)
        mo["disk_bytes"] = _dir_bytes(base / m)
        mo["blobs"] = sum(1 for _ in (base / m / BLOBS).glob("*")) if (base / m / BLOBS).is_dir() else 0
    failures = 0
    with contextlib.suppress(FileNotFoundError):
        failures = sum(1 for _ in (base / FAILURES).open())
    out["failures_noted"] = failures
    out["this_process"] = dict(COUNTS)
    return out


# ── closing a month ───────────────────────────────────────────────────

def _sums(mdir: Path) -> str:
    lines = []
    for p in [mdir / CLOSED] + sorted((mdir / BLOBS).glob("*") if (mdir / BLOBS).is_dir() else []):
        if p.is_file() and not p.name.startswith("."):
            lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(mdir)}")
    return "\n".join(lines) + "\n"


def _seal(mdir: Path) -> None:
    """Checksums, then every file 0400 and the directories 0500."""
    owner_trust.write_owner_file(mdir / SUMS, _sums(mdir), mode=0o400)
    for p in sorted(mdir.rglob("*"), reverse=True):
        if p.is_symlink():
            continue
        os.chmod(p, 0o500 if p.is_dir() else 0o400)
    os.chmod(mdir, 0o500)


def _unseal(mdir: Path) -> None:
    os.chmod(mdir, 0o700)
    for p in mdir.rglob("*"):
        if not p.is_symlink():
            os.chmod(p, 0o700 if p.is_dir() else 0o600)


def close_month(month: str = "", *, base: Path | None = None, today: date | None = None) -> list[str]:
    """Close `month`, or every month before this one that is still open:
    records compressed, checksums written, everything read-only. A month
    not yet past is refused. The months closed."""
    base = base or root()
    this = (today or _now().astimezone(_zone()).date()).strftime("%Y-%m")
    want = [month] if month else [m for m in _months(base) if m < this]
    if any(m >= this for m in want):
        raise ValueError(f"{month} has not ended; only a past month closes")
    done = []
    with _store_lock(base, True, None):
        for m in want:
            mdir = base / m
            if not mdir.is_dir() or _closed(mdir):
                continue
            raw = b""
            with contextlib.suppress(FileNotFoundError):
                raw = owner_trust.read_owner_file(mdir / RECORDS)
            owner_trust.write_owner_file(mdir / CLOSED, gzip.compress(raw, mtime=0), mode=0o600)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(mdir / RECORDS)
            _seal(mdir)
            done.append(m)
    sync(base)
    return done


def verify(month: str = "", *, base: Path | None = None) -> dict:
    """{month: [the files whose checksum differs or that are missing]}
    for each closed month (or `month`); [] means it is intact."""
    base = base or root()
    out = {}
    for m in [month] if month else _months(base):
        mdir = base / m
        if not _closed(mdir):
            continue
        bad = []
        try:
            want = (mdir / SUMS).read_text().splitlines()
        except FileNotFoundError:
            out[m] = [SUMS]
            continue
        listed = set()
        for line in want:
            sha, _, name = line.partition("  ")
            listed.add(name)
            p = mdir / name
            if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != sha:
                bad.append(name)
        bad += [str(p.relative_to(mdir)) for p in (mdir / BLOBS).glob("*")
                if (mdir / BLOBS).is_dir() and str(p.relative_to(mdir)) not in listed]
        out[m] = sorted(bad)
    return out


# ── forget ────────────────────────────────────────────────────────────

def matches(d: dict, key: str) -> bool:
    """An item descriptor is the item `key` names: by its key, or by the
    row, thread or case the key names (a key that changed still resolves)."""
    if not isinstance(d, dict) or not key:
        return False
    if d.get("key") == key:
        return True
    kind, _, ident = key.partition(":")
    return bool(ident) and ((kind == "row" and ident in (d.get("rows") or []))
                            or (kind == "conv" and d.get("conv") == ident)
                            or (kind == "case" and d.get("case") == ident))


def _refs_in(obj) -> set:
    """Every "ref" value in a structure (not inside JSON held in strings)."""
    found: set = set()
    if isinstance(obj, dict):
        if isinstance(obj.get("ref"), str):
            found.add(obj["ref"])
        for v in obj.values():
            found |= _refs_in(v)
    elif isinstance(obj, list):
        for v in obj:
            found |= _refs_in(v)
    return found


def _cut_struct(obj, refs: set):
    """`obj` with each list element that is about forgotten refs alone
    taken out (an item's entry with all it holds), through nested lists,
    dicts and JSON held in strings."""
    if isinstance(obj, list):
        out = []
        for x in obj:
            if isinstance(x, (dict, list)):
                got = _refs_in(x)
                if got and got <= refs:
                    continue
            out.append(_cut_struct(x, refs))
        return out
    if isinstance(obj, dict):
        return {k: _cut_struct(v, refs) for k, v in obj.items()}
    if isinstance(obj, str):
        return cut_text(obj, refs)
    return obj


_JSON_START = re.compile(r"[\[{]")


def cut_text(text: str, refs) -> str:
    """`text` with every JSON block in it cut as _cut_struct cuts: a
    packet or an answer that covered several items keeps the others."""
    refs = set(refs)
    if not any(json.dumps(r) in text for r in refs):
        return text
    dec, out, i = json.JSONDecoder(), [], 0
    while True:
        m = _JSON_START.search(text, i)
        if not m:
            out.append(text[i:])
            return "".join(out)
        j = m.start()
        try:
            obj, end = dec.raw_decode(text, j)
        except ValueError:
            out.append(text[i:j + 1])
            i = j + 1
            continue
        out.append(text[i:j])
        out.append(json.dumps(_cut_struct(obj, refs), ensure_ascii=False))
        i = end


def has_ref(obj, refs) -> bool:
    """True when a forgotten ref still marks something in `obj`."""
    refs = set(refs)
    if isinstance(obj, dict):
        return obj.get("ref") in refs or any(has_ref(v, refs) for v in obj.values())
    if isinstance(obj, list):
        return any(has_ref(v, refs) for v in obj)
    if isinstance(obj, str):
        return any(re.search(r'"ref"\s*:\s*' + re.escape(json.dumps(r)), obj) for r in refs)
    return False


def _forget_month(base: Path, month: str, key: str, *, dry: bool) -> dict:
    mdir = base / month
    kept, removed, changed = [], 0, 0
    new_blobs: dict[str, bytes] = {}
    for _off, rec in month_lines(mdir):
        its = [d for d in rec.get("items") or [] if isinstance(d, dict)]
        hit = [d for d in its if matches(d, key)]
        if not hit:
            kept.append(rec)
            continue
        if len(hit) == len(its):
            removed += 1
            continue
        changed += 1
        rec = dict(rec, items=[d for d in its if not matches(d, key)])
        if isinstance(rec.get("results"), list):
            rec["results"] = [r for r in rec["results"] if not (
                isinstance(r, dict) and (matches(r, key) or r.get("ref") in [d.get("ref") for d in hit]))]
        refs = [d["ref"] for d in hit if d.get("ref")]
        if rec.get("blobs"):
            # A turn's parts carry no item markers: they go with any item it was about.
            rec["blobs"], rec.setdefault("cut", {})["blobs"] = [], "a turn's parts go with any item it named"
            refs = []
        for name in ("input", "output"):
            sha = rec.get(name)
            if not sha:
                continue
            if len(refs) < len(hit):
                # No marker for some item: the whole blob goes from this record.
                rec[name], rec.setdefault("cut", {})[name] = "", "an item without a marker was forgotten"
                continue
            value = _cut_struct(blob(month, sha, base), set(refs))
            if value is None or has_ref(value, refs):
                # The item's lines could not be told apart: the blob goes.
                rec[name], rec.setdefault("cut", {})[name] = "", "the forgotten item's lines were not separable"
                continue
            raw = _canon(value)
            new_sha = hashlib.sha256(raw).hexdigest()
            new_blobs[new_sha] = raw
            rec[name] = new_sha
        kept.append(rec)
    used = {r.get(n) for r in kept for n in ("input", "output") if r.get(n)}
    used |= {b for r in kept for b in r.get("blobs") or []}
    on_disk = {p.name for p in (mdir / BLOBS).glob("*")} if (mdir / BLOBS).is_dir() else set()
    gone = sorted(b for b in on_disk - used if not b.startswith("."))
    out = {"month": month, "removed": removed, "changed": changed, "blobs_removed": len(gone)}
    if dry or not (removed or changed):
        return out
    closed = _closed(mdir)
    if closed:
        _unseal(mdir)
    data = b"".join(_canon(r) + b"\n" for r in kept)
    for sha, raw in new_blobs.items():
        _put_blob(mdir, raw)
    for b in gone:
        if b not in new_blobs:
            os.unlink(mdir / BLOBS / b)
    if closed:
        owner_trust.write_owner_file(mdir / CLOSED, gzip.compress(data, mtime=0), mode=0o600)
        _seal(mdir)
    else:
        owner_trust.write_owner_file(mdir / RECORDS, data, mode=0o600)
    return out


def forget(key: str, *, yes: bool = False, base: Path | None = None) -> dict:
    """Remove one item's records: a record about it alone goes, a record
    about several keeps the others with this item's lines cut from its
    input and output, a blob no record names any more is deleted, a
    closed month gets new checksums, and one tombstone line is appended.
    Without `yes`, says what it would remove and changes nothing."""
    base = base or root()
    if not re.fullmatch(r"(?:case|conv|row):\S+", key or ""):
        raise ValueError("an item key is case:<id>, conv:<conversation id> or row:<ledger id>")
    sync(base)
    months = sorted({m for (m,) in _query(base, "SELECT DISTINCT month FROM refs WHERE ref = ?", (key,))})
    plan = [_forget_month(base, m, key, dry=True) for m in months]
    out = {"item": key, "months": [p for p in plan if p["removed"] or p["changed"]],
           "records_removed": sum(p["removed"] for p in plan),
           "records_cut": sum(p["changed"] for p in plan),
           "blobs_removed": sum(p["blobs_removed"] for p in plan), "note": BACKUP_NOTE}
    if not yes or not out["months"]:
        out["done"] = False
        return out
    with _store_lock(base, True, None):
        done = [_forget_month(base, p["month"], key, dry=False) for p in out["months"]]
        conn = _index(base)
        try:
            with conn:
                for p in done:
                    _drop_month(conn, p["month"])
        finally:
            conn.close()
    sync(base)
    count = sum(p["removed"] + p["changed"] for p in done)
    _append({"kind": "tombstone", "purpose": "work", "task": "forget", "items": [],
             "key_sha256": hashlib.sha256(key.encode()).hexdigest()[:16],
             "date": _now().astimezone(_zone()).date().isoformat(), "count": count,
             "months": [p["month"] for p in done]}, base=base, wait=10.0)
    out["done"] = True
    return out


# ── outcomes ──────────────────────────────────────────────────────────

def _closure():
    import closure
    return closure


def act_of(ev: dict) -> str:
    """The owner's act a ledger event records, or '' when the event is not
    his (an evidence close, a model's proposal, a fold, a renewal)."""
    c = _closure()
    kind, sig = ev.get("kind") or "", ev.get("signal") or ""
    if kind == "close":
        if sig in c.LINKED_SIGNALS or sig == "send_reply_row":
            return "sent"
        if str(ev.get("note") or "").lower().startswith("no reply needed"):
            return "no_reply_needed"
        if sig in c.USER_SIGNALS or sig in c.REPLY_SIGNALS or sig in c.ARCHIVE_SIGNALS:
            return "done"
        return ""
    if kind == "confirm":
        return "done"
    if kind in ("reject", "hold"):
        return "not_done"
    if kind == "reopen" and (ev.get("actor") or "") != c.RENEW_ACTOR \
            and sig != c._ledger.PART_REOPENED:
        return "not_done"   # an item its part reopened is the part's act, counted there
    if kind == "update":
        # Later and Waiting on them (ledger.py update records `what`), when
        # no lane, detector or code made the change.
        what = _evidence(ev).get("what")
        return what if what in ("later", "waiting") and not not_owner(ev.get("actor")) else ""
    return ""


# Actors (a ledger event's actor column) that are not the owner: a model
# lane, a detector, code, intake's renewal, a resident CLI's lane. The
# owner's own shell is `cli:owner`; `unknown` may be him (a chat turn that
# named no actor) and counts.
NOT_OWNER_PREFIXES = ("lane:", "detector:", "code:", "intake", "cli:")


def not_owner(actor) -> bool:
    a = str(actor or "")
    return a != "cli:owner" and a.startswith(NOT_OWNER_PREFIXES)


def _evidence(ev: dict) -> dict:
    raw = ev.get("evidence")
    if isinstance(raw, dict):
        return raw
    try:
        got = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


# A choice on Home (home_items.Acts) as the owner's act in an outcome. A
# link (open, outlook) is recorded and never joined: it opens a page, and
# what he then does there is its own act.
HOME_ACTS = {"done": "done", "not_needed": "no_reply_needed", "later": "later", "waiting": "waiting",
             "not_done": "not_done", "reopen": "not_done", "draft": "told_tacitus", "say": "told_tacitus",
             "answer": "told_tacitus", "note": "told_tacitus", "start": "told_tacitus", "undo": "undo",
             "room": "opened_room", "not_now": "not_now", "pressed": "pressed_card",
             # Not mine closes the row as a Done does (its ledger event is the same act)
             "not_mine": "done"}
HOME_ACT_HEADS = {"answer": "told_tacitus", "which": "answered", "letter": "answered", "case": "answered"}
# A choice on Home is written to the ledger once its undo window passes (a
# tick, at most a few minutes after a restart): a ledger event of the same
# act on the same item this soon after it is that write, not a second act.
# Not done writes at once, a moment before its choice is recorded: the
# slack covers it.
COMMIT_S = 900
COMMIT_SLACK_S = 120


def home_act(choice: str) -> str:
    """The act a Home choice records ('' for a link)."""
    choice = str(choice or "")
    if choice in HOME_ACTS:
        return HOME_ACTS[choice]
    return HOME_ACT_HEADS.get(choice.split(":", 1)[0], "")


def _merges(conn) -> dict[str, str]:
    """merged row -> its primary, every merge (a closed primary's too: a
    past day's join follows it); {} without the table."""
    try:
        return {str(a): str(b) for a, b in conn.execute("SELECT merged_id, primary_id FROM item_merges")}
    except sqlite3.Error:
        return {}


def _home_acts(base: Path, start: datetime, end: datetime, merges: dict) -> list[dict]:
    """The owner's choices on Home in [start, end) from the record, as
    acts: an Undo takes back the choice it names, a link is no act."""
    sync(base)
    recs = between(base, start, end, kind="act")
    undone = {r.get("undo") for r in recs if r.get("choice") == "undo" and r.get("undo")}
    out = []
    for r in recs:
        word = str(r.get("act") or "")
        if not word or word == "undo" or (r.get("undo") and r.get("undo") in undone):
            continue
        d = ((r.get("items") or [{}])[0]) or {}
        out.append({"ts": _utc(r.get("at") or r.get("ts")), "act": word,
                    "rows": [_registry().primary(x, merges) for x in d.get("rows") or []],
                    "conv": d.get("conv") or "", "key": d.get("key") or "", "seq": None, "signal": "",
                    "surface": r.get("surface") or "home",
                    "choice": r.get("choice") or "", "act_id": r.get("id") or ""})
    return out


def _same_item(a: dict, b: dict) -> bool:
    return bool(set(a["rows"]) & set(b["rows"])) or bool(a["conv"] and a["conv"] == b["conv"])


def _ledger_conn():
    import ledger
    return ledger.guarded_connect(ledger.DB_PATH, read_only=True)


def _drafts_rows() -> dict[str, list[str]]:
    """draft id -> the rows its journal records name."""
    import draft_events
    out: dict[str, list[str]] = {}
    for _off, ev in draft_events.read_records(0):
        if ev.get("draft_id") and ev.get("ledger_ids"):
            rows = out.setdefault(str(ev["draft_id"]), [])
            rows += [str(r) for r in ev["ledger_ids"] if str(r) not in rows]
    return out


def _draft_outcomes() -> tuple[list[dict], dict[str, str]]:
    """The send measure's outcomes (draft_ab: sent with its edit ratio,
    cancelled) and draft id -> conversation id from its assignments."""
    import draft_ab
    import remote_llm
    conv = {str(a.get("draft_id")): str(a.get("conversation_id") or "")
            for a in remote_llm.read(draft_ab.ASSIGN) if a.get("draft_id")}
    return remote_llm.read(draft_ab.OUTCOMES), conv


def owner_acts(start: datetime, end: datetime, *, conn=None, drafts_rows=None,
               draft_outcomes=None, base: Path | None = None, merges: dict | None = None) -> list[dict]:
    """The owner's acts in [start, end): from the ledger's events (Later and
    Waiting on them among them), his choices on Home (with `base`, the
    store), the send measure's sends and cancels, and (with `base`) a send
    of a draft he edited in its Send card as `sent_after_edit`. A ledger
    event that writes a choice he made on Home (the same act on the same
    item within COMMIT_S after it) is that choice, counted once. Rows are followed
    through `merges` to their primary. [{ts, act, rows, conv, seq, signal,
    draft_id?, surface?}], oldest first."""
    own = conn is None
    conn = conn or _ledger_conn()
    acts: list[dict] = []
    try:
        conn.row_factory = sqlite3.Row
        if merges is None:
            merges = _merges(conn)
        lo, hi = _utc_text(start), _utc_text(end)
        try:
            evs = conn.execute("SELECT seq, ts, entry_id, kind, tier, signal, actor, note, evidence "
                               "FROM ledger_events WHERE ts >= ? AND ts < ? ORDER BY seq", (lo, hi)).fetchall()
        except sqlite3.OperationalError:
            evs = []    # a ledger from before the events table
        ids = sorted({e["entry_id"] for e in evs})
        conv_of = {}
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            q = ",".join("?" * len(chunk))
            for r in conn.execute(f"SELECT id, conversation_id FROM ledger WHERE id IN ({q})", chunk):
                conv_of[r["id"]] = r["conversation_id"] or ""
        for e in evs:
            act = act_of(dict(e))
            if act:
                acts.append({"ts": _utc(e["ts"]), "act": act,
                             "rows": [_registry().primary(e["entry_id"], merges)],
                             "conv": conv_of.get(e["entry_id"], ""), "seq": e["seq"],
                             "signal": e["signal"] or ""})
    finally:
        if own:
            conn.close()
    if base is not None:
        try:
            home = _home_acts(base, start - timedelta(seconds=COMMIT_S), end, merges)
        except Exception as e:
            print(f"item_work: the choices on Home are unread: {type(e).__name__}", file=sys.stderr)
            home = []
        acts = [a for a in acts if a["ts"] is None or not any(
            h["act"] == a["act"] and h["ts"] is not None
            and -COMMIT_SLACK_S <= (a["ts"] - h["ts"]).total_seconds() <= COMMIT_S and _same_item(h, a)
            for h in home)]
        acts += [h for h in home if h["ts"] is not None and start <= h["ts"] < end]
    rows_of: dict = {}
    try:
        rows_of = drafts_rows if drafts_rows is not None else _drafts_rows()
        if draft_outcomes is None:
            outs, conv_of_draft = _draft_outcomes()
        else:
            outs, conv_of_draft = draft_outcomes
        for o in outs:
            ts = _utc(o.get("ts"))
            if ts is None or not (start <= ts < end) or not o.get("draft_id"):
                continue
            did = str(o["draft_id"])
            if o.get("outcome") == "cancelled":
                act = "cancelled"
            elif o.get("outcome") == "sent":
                act = "sent_as_written" if o.get("unchanged") else "sent_after_edit"
            else:
                continue
            acts.append({"ts": ts, "act": act,
                         "rows": [_registry().primary(r, merges or {}) for r in rows_of.get(did) or []],
                         "conv": conv_of_draft.get(did, ""), "seq": None, "signal": "", "draft_id": did})
    except Exception as e:
        print(f"item_work: the send measure is unread: {type(e).__name__}", file=sys.stderr)
    if base is not None:
        try:
            acts += _sends_after_card_edit(acts, _card_edits(base, start, end, rows_of, merges or {}))
        except Exception as e:
            print(f"item_work: the edits in the card are unread: {type(e).__name__}", file=sys.stderr)
    return sorted((a for a in acts if a["ts"] is not None), key=lambda a: a["ts"])


def _card_edits(base: Path, start: datetime, end: datetime, rows_of: dict,
                merges: dict) -> list[dict]:
    """The owner's edits in a Send card's Edit window from EDIT_LOOKBACK
    before `start` to `end`, each with its draft's rows (its record's and
    the draft journal's) and thread."""
    sync(base)
    out = []
    for r in between(base, start - EDIT_LOOKBACK, end, kind="edit"):
        ts = _utc(r.get("ts"))
        if r.get("where") != CARD_EDIT or ts is None:
            continue
        d = ((r.get("items") or [{}])[0]) or {}
        did = str(r.get("draft_id") or "")
        rows = list(dict.fromkeys([str(x) for x in d.get("rows") or []]
                                  + [str(x) for x in rows_of.get(did) or []]))
        out.append({"ts": ts, "rows": [_registry().primary(x, merges) for x in rows],
                    "conv": d.get("conv") or "", "draft_id": did})
    return out


def _sends_after_card_edit(acts: list[dict], edits: list[dict]) -> list[dict]:
    """A send through the card (`sent`) that no send measure covers, of an
    item whose draft the owner edited in the card after the item's last
    send before it: `sent_after_edit`, at the send's time, which _first
    folds into the send as it folds the send measure's own line."""
    sends = [a for a in acts if a["act"] == "sent" and a["ts"] is not None]
    measured = [a for a in acts if a["act"].startswith("sent_") and a["ts"] is not None]
    out: list[dict] = []
    for s in sends:
        if any(_same_item(m, s) and abs((m["ts"] - s["ts"]).total_seconds()) <= SEND_PAIR_S
               for m in measured + out):
            continue
        last = max((x["ts"] for x in sends if x["ts"] < s["ts"] and _same_item(x, s)), default=None)
        hit = [e for e in edits if e["ts"] <= s["ts"] and (last is None or e["ts"] > last)
               and _same_item(e, s)]
        if hit:
            out.append({"ts": s["ts"], "act": "sent_after_edit", "rows": s["rows"], "conv": s["conv"],
                        "seq": None, "signal": "", "draft_id": hit[-1]["draft_id"],
                        "edited_in_card": True})
    return out


def _acts_on(acts: list[dict], d: dict, merges: dict | None = None) -> list[dict]:
    rows = {_registry().primary(r, merges or {}) for r in d.get("rows") or []}
    conv, key = d.get("conv") or "", d.get("key") or ""
    return [a for a in acts if (rows & set(a["rows"])) or (conv and a["conv"] == conv)
            or (key and a.get("key") == key)]


def _first(acts: list[dict], t0: datetime, t1: datetime) -> dict | None:
    hits = [a for a in acts if t0 <= a["ts"] <= t1]
    if not hits:
        return None
    first = dict(hits[0])
    if first["act"] == "sent":
        # The send measure says whether the body went as written.
        for a in hits:
            if a["act"].startswith("sent_") and abs((a["ts"] - first["ts"]).total_seconds()) <= SEND_PAIR_S:
                first["act"] = a["act"]
                break
    # What followed in the window (a send after Tell Tacitus, say): the
    # first act alone would hide it.
    then = []
    for a in hits[1:]:
        word = a["act"]
        if word == "sent" and any(b["act"].startswith("sent_") and
                                  abs((b["ts"] - a["ts"]).total_seconds()) <= SEND_PAIR_S for b in hits):
            continue    # the send measure's own line names it, with its edits
        if word == first["act"] or (then and then[-1]["act"] == word):
            continue
        then.append({"act": word, "seconds": int((a["ts"] - t0).total_seconds())})
    if then:
        first["then"] = then[:THEN_MAX]
    return first


def _day_span(day: date) -> tuple[datetime, datetime]:
    z = _zone()
    start = datetime(day.year, day.month, day.day).replace(tzinfo=z) if z else \
        datetime(day.year, day.month, day.day).astimezone()
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def _outcome_key(o: dict) -> tuple:
    """One outcome per item shown, and one per missed act."""
    key = ((o.get("items") or [{}])[0] or {}).get("key", "")
    if o.get("miss"):
        return ("miss", key, o.get("seq"), o.get("act"), o.get("at"))
    return ("shown", o.get("shown") or "", key)


def outcomes(day: date, *, base: Path | None = None, conn=None, drafts_rows=None,
             draft_outcomes=None, now: datetime | None = None, dry_run: bool = False) -> dict:
    """The nightly join, code only: each item shown on `day` gets the
    owner's first act within WINDOW after it was shown (or `nothing`),
    and each act of his on `day` on an item nothing showed in the WINDOW
    before it is a miss. A window still open is left for a later run;
    a pair already written is not written again."""
    base = base or root()
    now = now or _now()
    sync(base)
    d0, d1 = _day_span(day)
    shown_recs = between(base, d0 - WINDOW, d1, kind="shown")
    own = conn is None
    conn = conn or _ledger_conn()
    try:
        merges = _merges(conn)
        acts = owner_acts(d0 - WINDOW, d1 + WINDOW, conn=conn, drafts_rows=drafts_rows,
                          draft_outcomes=draft_outcomes, base=base, merges=merges)
    finally:
        if own:
            conn.close()
    done = {_outcome_key(o) for o in between(base, d0 - WINDOW, now + timedelta(days=1), kind="outcome")
            if o.get("for_day") == day.isoformat()}
    out = {"day": day.isoformat(), "shown": 0, "acted": 0, "nothing": 0, "misses": 0, "pending": 0,
           "written": 0, "acts": {}}
    todo: list[dict] = []
    for s in shown_recs:
        t0 = _utc(s.get("ts"))
        if t0 is None or not (d0 <= t0 < d1) or s.get("change") in NOT_A_SHOWING:
            continue
        for d in s.get("items") or []:
            out["shown"] += 1
            t1 = t0 + WINDOW
            a = _first(_acts_on(acts, d, merges), t0, t1)
            if a is None and now < t1:
                out["pending"] += 1
                continue
            act = a["act"] if a else "nothing"
            out["acts"][act] = out["acts"].get(act, 0) + 1
            out["acted" if a else "nothing"] += 1
            rec = {"act": act, "shown": s.get("id") or "", "surface": s.get("surface") or "",
                   "section": s.get("section") or "", "rank": s.get("rank"),
                   "shown_at": s.get("ts"), "seconds": int((a["ts"] - t0).total_seconds()) if a else None,
                   "seq": a["seq"] if a else None, "signal": (a or {}).get("signal") or "",
                   "items": [d]}
            for k in ("change", "since"):
                if s.get(k):
                    rec[k] = s[k]
            if a and a.get("then"):
                rec["then"] = a["then"]
            if a and a.get("act_id"):
                rec["act_id"] = a["act_id"]
            if _outcome_key(rec) not in done:
                todo.append(rec)
    missed: set = set()
    for a in acts:
        if not (d0 <= a["ts"] < d1):
            continue
        d = item(rows=a["rows"], conv=a["conv"])
        if (d["key"], a["act"]) in missed:
            continue    # one send closes several rows on a thread: one miss
        missed.add((d["key"], a["act"]))
        # A choice on Home was made on a line Home showed; any record of a
        # showing in the window before (a rank move or a leaving too) counts.
        seen = a.get("surface") == "home"
        for s in shown_recs if not seen else ():
            ts = _utc(s.get("ts"))
            if ts is not None and a["ts"] - WINDOW <= ts <= a["ts"] and \
                    any(matches(x, d["key"])
                        or {_registry().primary(r, merges) for r in x.get("rows") or []} & set(a["rows"])
                        or (a["conv"] and x.get("conv") == a["conv"]) for x in s.get("items") or []):
                seen = True
                break
        if seen or not d["key"]:
            continue
        out["misses"] += 1
        rec = {"act": a["act"], "miss": True, "shown": "", "at": _iso(a["ts"]), "seq": a["seq"],
               "signal": a.get("signal") or "", "items": [d]}
        if a.get("draft_id"):
            rec["draft_id"] = a["draft_id"]
        if _outcome_key(rec) not in done:
            todo.append(rec)
    if not dry_run:
        for rec in todo:
            rec.update(for_day=day.isoformat(), task="outcome", purpose="work")
            try:
                _append({"kind": "outcome", **rec}, base=base)
                out["written"] += 1
            except Exception as e:
                _fail("outcomes", e)
    return out


# ── replay (offline) ──────────────────────────────────────────────────

def _picks(value, section: str = "") -> dict[str, str]:
    """ref -> the list the answer put it in, from a JSON answer."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    out: dict[str, str] = {}
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, list):
                for x in v:
                    if isinstance(x, dict) and x.get("ref"):
                        out.setdefault(str(x["ref"]), x.get("action") or k)
                    elif isinstance(x, (dict, list)):
                        for r, s in _picks(x, k).items():
                            out.setdefault(r, s)
            elif isinstance(v, dict):
                for r, s in _picks(v, k).items():
                    out.setdefault(r, s)
    return out


def replay(day: date, task: str, *, base: Path | None = None, offline: bool = True) -> dict:
    """Score the stored outputs of `task`'s calls on `day` against the
    stored outcomes: per list the model put items in, how many the owner
    acted on and how. Reads the store only; sends nothing anywhere.
    A model-calling replay is a later step."""
    if not offline:
        raise ValueError("only --offline is built: a replay that calls a model is a later step")
    base = base or root()
    sync(base)
    d0, d1 = _day_span(day)
    calls = between(base, d0, d1, kind="call", task=task)
    days = {day.isoformat(), (day + timedelta(days=1)).isoformat()}
    outs = [o for o in between(base, d0, _now() + timedelta(days=1), kind="outcome")
            if not o.get("miss") and o.get("for_day") in days]
    score: dict[str, dict] = {}
    n_items = 0
    for c in calls:
        picks = _picks(blob(c["_month"], c.get("output") or "", base))
        for d in c.get("items") or []:
            n_items += 1
            sec = picks.get(d.get("ref") or "", "not picked")
            mine = [o for o in outs if any(matches(x, d.get("key", "")) or matches(d, x.get("key", ""))
                                           for x in o.get("items") or [])
                    and (_utc(o.get("shown_at")) or d1) >= (_utc(c.get("ts")) or d0)]
            mine.sort(key=lambda o: _utc(o.get("shown_at")) or d1)
            slot = score.setdefault(sec, {"items": 0, "acted": 0, "nothing": 0, "no_outcome": 0, "acts": {}})
            slot["items"] += 1
            if not mine:
                slot["no_outcome"] += 1
                continue
            act = mine[0].get("act") or "nothing"
            slot["acts"][act] = slot["acts"].get(act, 0) + 1
            slot["acted" if act != "nothing" else "nothing"] += 1
    return {"day": day.isoformat(), "task": task, "offline": True, "calls": len(calls),
            "items": n_items, "by_list": score}


# ── CLI ───────────────────────────────────────────────────────────────

def _lag_day() -> date:
    return _now().astimezone(_zone()).date() - timedelta(days=OUTCOME_LAG_DAYS)


def nightly(*, base: Path | None = None, **kw) -> dict:
    """The owner's nightly job: every past month closed, then the outcomes
    of OUTCOME_LAG_DAYS ago (keywords go to outcomes), then the turns no
    bot recorded (drain_turns)."""
    base = base or root()
    out = {"closed": close_month(base=base), "outcomes": outcomes(_lag_day(), base=base, **kw)}
    out["turns"] = _safe(drain_turns, "turn_drain", {}, base=base)
    return out


def _day(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a day (YYYY-MM-DD): {s!r}") from None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats", help="counts and bytes by month, task and purpose")
    sub.add_parser("rebuild-index", help="recreate index.sqlite from the months")
    p = sub.add_parser("close-month", help="close every past month that is open (or --month)")
    p.add_argument("--month", default="")
    p = sub.add_parser("verify", help="check the closed months against their checksums")
    p.add_argument("--month", default="")
    p = sub.add_parser("outcomes", help="join the items shown on a day to the owner's first act")
    p.add_argument("--day", type=_day, default=None, help=f"default: {OUTCOME_LAG_DAYS} days ago")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("replay", help="score a day's stored outputs against outcomes")
    p.add_argument("--day", type=_day, required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--offline", action="store_true", help="score stored outputs; call no model")
    sub.add_parser("nightly", help="close every past month, the outcomes of three days ago, the waiting turns")
    sub.add_parser("drain-turns", help="record the tool-using turns waiting in pending/")
    p = sub.add_parser("forget", help="remove one item's records (asks for --yes)")
    p.add_argument("--item", required=True, help="case:<id>, conv:<conversation id> or row:<ledger id>")
    p.add_argument("--yes", action="store_true", help="do it; without it, only say what would go")
    a = ap.parse_args(argv)
    if not _owner():
        print("item_work: the work record is the owner's; run this as the owner", file=sys.stderr)
        return 2
    try:
        if a.cmd == "stats":
            out = stats()
        elif a.cmd == "rebuild-index":
            out = {"indexed": rebuild_index()}
        elif a.cmd == "close-month":
            out = {"closed": close_month(a.month)}
        elif a.cmd == "verify":
            out = verify(a.month)
            print(json.dumps(out, indent=2))
            return 1 if any(out.values()) else 0
        elif a.cmd == "outcomes":
            out = outcomes(a.day or _lag_day(), dry_run=a.dry_run)
        elif a.cmd == "nightly":
            out = nightly()
        elif a.cmd == "drain-turns":
            out = drain_turns()
        elif a.cmd == "replay":
            if not a.offline:
                print("item_work: only --offline is built; a replay that calls a model is a later step",
                      file=sys.stderr)
                return 2
            out = replay(a.day, a.task, offline=True)
        else:
            out = forget(a.item, yes=a.yes)
            if not a.yes:
                out["ask"] = "Nothing was removed. Run again with --yes to remove it."
    except (ValueError, owner_trust.OwnerTrustError, OSError) as e:
        print(f"item_work: {a.cmd} refused: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, default=str))
    return 0



# ── tool-using turns ──────────────────────────────────────────────────
#
# A `turn` is one tool-using run of a harness: a chat turn in any room or
# thread, a reply-draft side session, a Home note turn, a cron or plugin
# lane, an owner-side run with tools, and the on-prem model's turns
# through the tool gateway (Claude Code is the harness there too). It is a
# kind of its own, not a `call`: one turn is many model requests and tool
# runs, its input is the harness's steering plus the prompt code composed,
# and its output is a transcript, so `replay` and the call statistics keep
# their meaning and an export picks turns by kind.
#
# The source is the event stream an owner process already reads while the
# turn runs (Claude Code's stream-json, Codex's --json), handed over when
# it ends (turn_capture). The hand-over is a spool in <store>/pending/,
# owner-private: the bot hands it to its recorder thread in memory and that
# thread writes it at once; any other process writes it itself. A drainer
# records each spool and deletes it: the bot's thread, the nightly job, or
# `item_work.py drain-turns`. So a turn is recorded after a restart that
# came between its end and its recording, and nothing on the reply path
# waits for the store. The steering the harness itself sent (Claude Code's
# system prompt and tool list) is read from the resident's session file
# with the resident's own access (resident_io), as untrusted data.

TURN = "turn"
PENDING = "pending"
TURN_SESSIONS = "turn-sessions.json"
TURN_FORMATS = ("claude-stream-json", "codex-json")
# Raw event bytes one run keeps while it streams; past it only result lines
# are kept and the rest is counted.
STREAM_CAP = 16 * 1024 * 1024
# A spool larger than this is refused when it is read back.
SPOOL_CAP = 48 * 1024 * 1024
# A tool result (or any other text in a transcript) is kept whole up to
# this; past it, its head, the sha256 of the whole and its true size.
BLOB_CAP = 128 * 1024
# A tool result at least this long is its own blob, stored once a month.
RESULT_BLOB_MIN = 4 * 1024
# A run of the composed prompt's paragraphs at least this long is its own
# blob: the operating text, guides and skills repeat from turn to turn.
CHUNK_MIN = 2 * 1024
CHUNK_MAX = 16 * 1024
# The resident's session file is used for steering only up to this size.
SESSION_CAP = 8 * 1024 * 1024
# A spool that failed this many times is deleted (its failure is noted).
SPOOL_TRIES = 3
# With the switch off, a spool this old is deleted unrecorded.
SPOOL_STALE_S = 86400.0
DRAIN_EVERY_S = 30.0
# What stands in for a tool result that read a secrets file or the
# environment: the result never reaches the store.
WITHHELD = "<withheld: the call read a secrets file or the environment>"
# The items a turn's tool calls name (a thread, a row): at most this many.
TOUCHED_MAX = 20

_SPOOL_NAME = re.compile(r"^([0-9a-f]{6,16}-[0-9a-f]{8})(?:\.(\d))?\.spool$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_TURN_Q: dict = {"queue": None, "thread": None}


class Capture:
    """The raw event lines of one run, up to STREAM_CAP bytes. `meta` and
    `prompt` are the dispatcher's: what it knows of the run, and the prompt
    it composed. Adding never raises."""

    def __init__(self, fmt: str, *, cap: int = STREAM_CAP, prompt: str = "", meta: dict | None = None):
        self.fmt, self.cap = fmt, cap
        self.prompt = prompt or ""
        self.meta = dict(meta or {})
        self.lines: list[str] = []
        self.bytes = 0
        self.dropped = 0
        self.started = time.time()

    def add(self, line) -> None:
        try:
            s = line if isinstance(line, str) else str(line)
            s = s.strip()
            if not s:
                return
            if self.bytes + len(s) <= self.cap or '"result"' in s[:40]:
                self.lines.append(s)
                self.bytes += len(s)
            else:
                self.dropped += 1
        except Exception:
            pass

    @classmethod
    def of_text(cls, fmt: str, text: str, **kw) -> "Capture":
        c = cls(fmt, **kw)
        for line in str(text or "").splitlines():
            c.add(line)
        return c


def reads_of(run_id: str) -> dict:
    """What a turn's record keeps of the chat-reads rule (`reads`): whether
    the run was proven a chat turn the owner started when it ran (the bot's
    registry, item_context.run_turn) and his `chat_reads` then. With the
    mediator's `mail_read` decisions, joined by run id, it tells an export
    which kept mail a hosted model read in full. Called while the run is
    live; never raises."""
    try:
        import item_context
        return item_context.turn_record(item_context.run_turn(str(run_id or "")))
    except Exception:
        return {"owner_turn": False, "chat_reads": "off"}


def claude_meta(args, extra_env: dict | None = None) -> dict:
    """What a Claude Code command line says of its run: model, effort, the
    session (its id, resumed or new, kept on disk or not), whether it runs
    bare, and whether it runs on the on-prem model through the tool gateway
    (ANTHROPIC_BASE_URL in its environment). Never an environment value."""
    a = [str(x) for x in (args or [])]

    def after(flag):
        try:
            i = a.index(flag)
            return a[i + 1] if i + 1 < len(a) else ""
        except ValueError:
            return ""
    resume, new = after("--resume"), after("--session-id")
    return {"model": after("--model"), "effort": after("--effort"),
            "session_id": resume or new, "resumed": bool(resume),
            "persisted": "--no-session-persistence" not in a, "bare": "--bare" in a,
            "gateway": bool((extra_env or {}).get("ANTHROPIC_BASE_URL"))}


def turn_capture(capture: Capture | None, *, harness: str, meta: dict | None = None) -> str:
    """Hand one finished run to the recorder: in the bot to its recorder
    thread, in memory; in any other process as a spool file. The frame
    `about` set in this thread names its task, items and purpose. The spool
    id, or ''. Never raises, never waits on the store, and does nothing
    with the switch off."""
    try:
        if capture is None or not enabled():
            return ""
        frame = _FRAME.get() or {}
        m = {**capture.meta, **(meta or {})}
        for k in ("task", "purpose", "template"):
            if not m.get(k) and frame.get(k):
                m[k] = frame[k]
        if "items" not in m and frame.get("items"):
            m["items"] = list(frame["items"])
        if frame.get("extra"):
            m["context"] = {**(frame["extra"] or {}), **(m.get("context") or {})}
        if not m.get("run_id") and os.environ.get("EA_RUN_ID"):
            m["run_id"] = os.environ["EA_RUN_ID"][:64]
        # Decided here, in the process that ran the turn: its environment
        # (EA_WORK_PURPOSE) is not the drainer's.
        m["purpose"] = purpose_of(str(m.get("lane") or ""), {"purpose": m.get("purpose")})
        m.setdefault("started", capture.started)
        m.setdefault("ended", time.time())
        now = _now()
        spool = {"v": 1, "id": _new_id(now), "fmt": capture.fmt, "harness": harness, "meta": m,
                 "prompt": capture.prompt, "dropped": capture.dropped, "lines": list(capture.lines)}
        q = _TURN_Q["queue"]
        t = _TURN_Q["thread"]
        if q is not None and t is not None and t.is_alive():
            q.put(spool)
        else:
            _spool_write(spool)
        return spool["id"]
    except Exception as e:
        _fail("turn_capture", e)
        return ""


def _spool_bytes(spool: dict) -> bytes:
    head = {k: v for k, v in spool.items() if k != "lines"}
    return (json.dumps(head, ensure_ascii=False, default=str) + "\n"
            + "".join(line + "\n" for line in spool.get("lines") or [])).encode("utf-8")


def _spool_write(spool: dict, base: Path | None = None) -> Path:
    """The spool as <store>/pending/<id>.spool, owner-only: one header line
    (the dispatcher's facts and the prompt), then the raw event lines."""
    base = base or root()
    pdir = _subdir(base, PENDING)
    path = pdir / f"{spool['id']}.spool"
    owner_trust.write_owner_file(path, _spool_bytes(spool), mode=0o600)
    return path


def read_spool(path: Path) -> dict:
    """A spool read back without trusting it: not a link, this process's
    own single-linked file in its own directory (owner_trust), no larger
    than SPOOL_CAP, unchanged while it was read, and the shape it must
    have. Raises ValueError, OwnerTrustError or OSError."""
    st = owner_trust.check_owner_file(path)
    if st.st_nlink != 1:
        raise owner_trust.OwnerTrustError(f"{path} has more than one name")
    if st.st_size > SPOOL_CAP:
        raise ValueError(f"the spool is {st.st_size} bytes, over {SPOOL_CAP}")
    raw = owner_trust.read_owner_file(path)
    after = os.lstat(path)
    if len(raw) != st.st_size or (after.st_size, after.st_mtime_ns, after.st_ino) != \
            (st.st_size, st.st_mtime_ns, st.st_ino):
        raise ValueError("the spool changed while it was read")
    head, _, rest = raw.partition(b"\n")
    spool = json.loads(head)
    if not isinstance(spool, dict) or spool.get("fmt") not in TURN_FORMATS \
            or not isinstance(spool.get("meta"), dict) or not isinstance(spool.get("prompt", ""), str):
        raise ValueError("not a spool")
    m = _SPOOL_NAME.match(Path(path).name)
    if not m or spool.get("id") != m.group(1):
        raise ValueError("the spool's id is not its name")
    spool["lines"] = [x for x in rest.decode("utf-8", errors="replace").split("\n") if x]
    return spool


# ── the adapters: one per harness's event stream ──────────────────────

class TurnAdapter:
    """Reads one harness's event lines into the parts of a turn record:
    `events` (the transcript, in order, as the harness wrote it less what
    is noise), `calls` (each tool call: id, tool, input, ok, result text,
    parent), `final`, `usage`, `cost_usd`, `num_turns`, `duration_ms`,
    `duration_api_ms`, `is_error`, `errors`, `session_id`, `model`,
    `version`, `init`, `uuids`, `bad_lines`. Input is untrusted data: each
    line is parsed as JSON and nothing else."""
    fmt = ""
    harness = ""

    def parse(self, lines) -> dict:
        raise NotImplementedError

    @staticmethod
    def _blank() -> dict:
        return {"events": [], "calls": [], "final": "", "usage": {}, "cost_usd": None, "num_turns": 0,
                "duration_ms": None, "duration_api_ms": None, "is_error": False, "errors": [],
                "session_id": "", "model": "", "version": "", "init": None, "uuids": [], "bad_lines": 0}

    @staticmethod
    def _load(line):
        try:
            ev = json.loads(line)
        except (ValueError, TypeError):
            return None
        return ev if isinstance(ev, dict) else None


def _result_text(content) -> str:
    """A tool result's text: a string, or the text parts of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") for c in content
                         if isinstance(c, dict) and c.get("type") == "text")
    return "" if content is None else str(content)


class ClaudeStreamAdapter(TurnAdapter):
    """Claude Code's `--output-format stream-json --verbose`: a system init
    line (session id, model, version, tools), assistant lines (text,
    thinking, tool_use), user lines (tool_result), subagent lines carrying
    `parent_tool_use_id`, and one or more result lines."""
    fmt = "claude-stream-json"
    harness = "claude-code"
    # Noise for the record: the plan's usage windows, partial deltas.
    SKIP = frozenset({"rate_limit_event", "stream_event"})

    def parse(self, lines) -> dict:
        out = self._blank()
        calls: dict[str, dict] = {}
        for line in lines or []:
            ev = self._load(line)
            if ev is None:
                out["bad_lines"] += 1
                continue
            t = ev.get("type")
            if t in self.SKIP:
                continue
            if ev.get("uuid"):
                out["uuids"].append(str(ev["uuid"]))
            if t == "system" and ev.get("subtype") == "init":
                out["session_id"] = out["session_id"] or str(ev.get("session_id") or "")
                out["model"] = out["model"] or str(ev.get("model") or "")
                out["version"] = out["version"] or str(ev.get("claude_code_version") or "")
                if out["init"] is None:
                    out["init"] = {k: v for k, v in ev.items() if k not in ("session_id", "uuid")}
                out["events"].append({"type": "system", "subtype": "init", "steering": "harness"})
                continue
            if t == "assistant":
                msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                blocks = []
                for b in msg.get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    b = dict(b)
                    if b.get("type") in ("thinking", "redacted_thinking"):
                        sig = b.pop("signature", None) or b.pop("data", None)
                        if sig:
                            b["signature_bytes"] = len(str(sig))
                    if b.get("type") == "tool_use":
                        calls[str(b.get("id") or "")] = {
                            "id": str(b.get("id") or ""), "tool": str(b.get("name") or ""),
                            "input": b.get("input") if isinstance(b.get("input"), dict) else {"value": b.get("input")},
                            "ok": None, "result": "", "parent": ev.get("parent_tool_use_id") or ""}
                    blocks.append(b)
                out["model"] = out["model"] or str(msg.get("model") or "")
                out["events"].append({
                    "type": "assistant", "uuid": ev.get("uuid"), "ts": ev.get("timestamp"),
                    "parent": ev.get("parent_tool_use_id"), "model": msg.get("model"),
                    "id": msg.get("id"), "stop_reason": msg.get("stop_reason"),
                    "usage": msg.get("usage"), "content": blocks})
                continue
            if t == "user":
                msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
                content = msg.get("content")
                blocks = []
                for b in content if isinstance(content, list) else [{"type": "text", "text": content}]:
                    if not isinstance(b, dict):
                        continue
                    b = dict(b)
                    if b.get("type") == "tool_result":
                        c = calls.get(str(b.get("tool_use_id") or ""))
                        if c is not None:
                            c["ok"] = not b.get("is_error")
                            c["result"] = _result_text(b.get("content"))
                    blocks.append(b)
                rec = {"type": "user", "uuid": ev.get("uuid"), "ts": ev.get("timestamp"),
                       "parent": ev.get("parent_tool_use_id"), "content": blocks}
                tur = ev.get("tool_use_result")
                if isinstance(tur, dict):
                    # The harness's own copy of the result: only its small
                    # facts (sizes, codes); the text the model saw is above.
                    rec["result_facts"] = {k: (v if not isinstance(v, str) else f"<{len(v)} chars>")
                                           for k, v in tur.items()
                                           if isinstance(v, (int, float, bool, str)) or v is None}
                out["events"].append(rec)
                continue
            if t == "result":
                out["final"] = str(ev.get("result") or "")
                out["usage"] = ev.get("usage") if isinstance(ev.get("usage"), dict) else out["usage"]
                for k in ("num_turns", "duration_ms", "duration_api_ms"):
                    if ev.get(k) is not None:
                        out[k] = ev.get(k)
                if ev.get("total_cost_usd") is not None:
                    out["cost_usd"] = ev.get("total_cost_usd")
                out["is_error"] = bool(ev.get("is_error"))
                out["session_id"] = out["session_id"] or str(ev.get("session_id") or "")
                out["events"].append({k: v for k, v in ev.items() if k not in ("session_id",)})
                continue
            out["events"].append(ev)
        out["calls"] = list(calls.values())
        return out


class CodexJsonAdapter(TurnAdapter):
    """Codex's `codex exec --json`: thread.started, item.completed for each
    agent message, reasoning, command, file change, tool call, web search
    and error, turn.completed with the usage, turn.failed or error."""
    fmt = "codex-json"
    harness = "codex"

    def parse(self, lines) -> dict:
        out = self._blank()
        usage: dict = {}
        messages = []
        for line in lines or []:
            ev = self._load(line)
            if ev is None:
                out["bad_lines"] += 1
                continue
            t = ev.get("type")
            if t == "thread.started":
                out["session_id"] = str(ev.get("thread_id") or "")
                continue
            if t in ("turn.started", "item.started", "item.updated"):
                continue
            if t == "turn.completed":
                out["num_turns"] += 1
                u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
                for k, v in u.items():
                    if isinstance(v, (int, float)):
                        usage[k] = usage.get(k, 0) + v
                out["events"].append(ev)
                continue
            if t in ("turn.failed", "error"):
                err = ev.get("error") if isinstance(ev.get("error"), dict) else ev
                out["is_error"] = True
                out["errors"].append(str(err.get("message") or "the turn failed")[:300])
                out["events"].append(ev)
                continue
            if t != "item.completed":
                out["events"].append(ev)
                continue
            item = dict(ev.get("item") or {})
            kind = item.get("type")
            iid = str(item.get("id") or "")
            if kind == "agent_message":
                messages.append(str(item.get("text") or ""))
            elif kind == "command_execution":
                out["calls"].append({"id": iid, "tool": "Bash", "input": {"command": str(item.get("command") or "")},
                                     "ok": item.get("exit_code") == 0, "result": str(item.get("aggregated_output") or ""),
                                     "parent": ""})
            elif kind == "mcp_tool_call":
                out["calls"].append({"id": iid, "tool": f"mcp:{item.get('server')}.{item.get('tool')}",
                                     "input": item.get("arguments") if isinstance(item.get("arguments"), dict)
                                     else {"value": item.get("arguments")},
                                     "ok": item.get("status") == "completed" and not item.get("error"),
                                     "result": json.dumps(item.get("result"), default=str)[:BLOB_CAP]
                                     if item.get("result") is not None else "", "parent": ""})
            elif kind == "file_change":
                out["calls"].append({"id": iid, "tool": "file_change",
                                     "input": {"paths": [str(c.get("path") or "") for c in item.get("changes") or []
                                                         if isinstance(c, dict)]},
                                     "ok": item.get("status") != "failed", "result": "", "parent": ""})
            elif kind == "web_search":
                out["calls"].append({"id": iid, "tool": "web_search", "input": {"query": item.get("query")},
                                     "ok": True, "result": "", "parent": ""})
            elif kind == "error":
                out["errors"].append(str(item.get("message") or "")[:300])
            out["events"].append({"type": "item", "item": item})
        out["final"] = messages[-1].strip() if messages else ""
        out["usage"] = usage
        return out


TURN_ADAPTERS = {a.fmt: a for a in (ClaudeStreamAdapter(), CodexJsonAdapter())}


# ── secrets files: their contents never reach the store ───────────────

_SECRET_BASENAME = re.compile(
    r"(?i)^(?:\.env(?:\.[\w.-]+)?|[\w.-]*secrets?[\w.-]*\.(?:env|json|ya?ml|txt|toml|ini)|"
    r"[\w.-]*credentials?[\w.-]*|\.netrc|\.pgpass|\.git-credentials|id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?|"
    r"[\w.-]+\.(?:pem|key|p12|pfx|keystore|jks)|[\w.-]*tokens?[\w.-]*\.(?:json|txt|bin|cache|db)|"
    r"[\w.-]+\.token|[\w.-]*token[_.-]?cache[\w.-]*|auth\.json|cookies?(?:\.[\w]+)?)$")
_SECRET_DIR = re.compile(r"(?i)(?:^|/)(?:\.ea-private|\.ssh|\.gnupg|\.aws|\.password-store|auth)(?:/|$)")
_ENV_DUMP = re.compile(r"(?:^|[;&|(]\s*|\bsudo\s+)(?:env|export\s+-p|declare\s+-x|set)\s*(?:$|[;&|)>])"
                       r"|\bprintenv\b|/proc/(?:self|\d+)/environ")
_PATHISH = re.compile(r"[^\s'\"`=<>|;&()]+")


def reads_secrets(call: dict) -> bool:
    """True when a tool call reads a secrets file (by name or by folder) or
    dumps the environment: its result must not be stored."""
    inp = call.get("input") if isinstance(call.get("input"), dict) else {}
    texts = [str(v) for k, v in inp.items() if isinstance(v, (str, int, float)) and
             k in ("command", "file_path", "path", "pattern", "glob", "notebook_path", "value", "url")]
    texts += [str(p) for p in inp.get("paths") or [] if isinstance(inp.get("paths"), list)]
    for text in texts:
        if _ENV_DUMP.search(text):
            return True
        for tok in _PATHISH.findall(text):
            tok = tok.rstrip(",.:")
            base = tok.rsplit("/", 1)[-1]
            if base and _SECRET_BASENAME.match(base):
                return True
            if "/" in tok and _SECRET_DIR.search(tok):
                return True
    return False


def _withhold(parsed: dict) -> int:
    """Each result of a call that reads secrets replaced by WITHHELD, in
    the calls and in the transcript. The number withheld."""
    bad = {c["id"] for c in parsed.get("calls") or [] if reads_secrets(c)}
    if not bad:
        return 0
    for c in parsed["calls"]:
        if c["id"] in bad:
            c["result"] = WITHHELD
    for ev in parsed.get("events") or []:
        if ev.get("type") == "user":
            for b in ev.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and str(b.get("tool_use_id")) in bad:
                    b["content"] = WITHHELD
            if ev.get("result_facts") and any(isinstance(b, dict) and str(b.get("tool_use_id")) in bad
                                              for b in ev.get("content") or []):
                ev["result_facts"] = {}
        elif ev.get("type") == "item":
            item = ev.get("item") or {}
            if str(item.get("id")) in bad:
                for k in ("aggregated_output", "result", "output"):
                    if k in item:
                        item[k] = WITHHELD
    return len(bad)


# ── what a turn did, read from its tool calls (code, no model) ────────

_SCRIPT_VERB = re.compile(r"preprocessor/([a-z_][a-z0-9_]*)\.py\s+([a-z][a-z0-9-]*)")
_DRAFT_VERBS = frozenset({"create-draft", "create-reply", "update-draft", "create-forward", "delete-draft",
                          "attach-file", "remove-attachment"})
_DRAFT_SCRIPTS = frozenset({"mail_actions", "gmail_client", "graph_actions"})
_LEDGER_READS = frozenset({"list", "get", "search", "types", "show", "export", "stats"})
_STAGED = re.compile(r"(pending-[a-z0-9-]+\.json)")
_DRAFT_ID = re.compile(r'"(?:draft_id|draftId|id)"\s*:\s*"([A-Za-z0-9+/=_.-]{8,200})"')
_CONV_ARG = re.compile(r"--conversation-id[= ]['\"]?([A-Za-z0-9+/=_.:-]{6,300})")
_ROW_ARG = re.compile(r"(?:--ledger-id|ledger\.py\s+[a-z-]+\s+(?:[^|;&]*?\s)?--id)[= ]['\"]?([A-Za-z0-9_.:-]{2,120})")


def turn_effects(calls) -> dict:
    """What a turn did as far as its tool calls show: each EA script and
    verb it ran (with the call's success), the drafts it made or changed,
    the ledger verbs that write, the cards it staged (pending-*.json), the
    files it wrote, the subagents and web tools it used."""
    out: dict = {"scripts": [], "drafts": [], "ledger": [], "cards": [], "writes": [], "subagents": [],
                 "web": []}
    for c in calls or []:
        tool = str(c.get("tool") or "")
        inp = c.get("input") if isinstance(c.get("input"), dict) else {}
        ok = c.get("ok")
        if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "file_change"):
            paths = [str(inp.get("file_path") or inp.get("notebook_path") or "")] + \
                [str(p) for p in inp.get("paths") or []]
            for p in (p for p in paths if p):
                base = p.rsplit("/", 1)[-1]
                out["writes"].append(base)
                if _STAGED.fullmatch(base):
                    out["cards"].append(base)
        elif tool in ("Agent", "Task"):
            out["subagents"].append(str(inp.get("subagent_type") or "general"))
        elif tool in ("WebFetch", "WebSearch", "web_search"):
            out["web"].append(tool)
        cmd = str(inp.get("command") or "")
        if not cmd:
            continue
        for script, verb in _SCRIPT_VERB.findall(cmd):
            out["scripts"].append([script, verb, ok])
            if script in _DRAFT_SCRIPTS and verb in _DRAFT_VERBS:
                d = {"script": script, "verb": verb, "ok": ok}
                m = _DRAFT_ID.search(str(c.get("result") or ""))
                if m and verb != "delete-draft":
                    d["id"] = m.group(1)
                out["drafts"].append(d)
            elif script == "ledger" and verb not in _LEDGER_READS:
                out["ledger"].append({"verb": verb, "ok": ok})
        if (">" in cmd or "tee " in cmd) and _STAGED.search(cmd):
            out["cards"] += _STAGED.findall(cmd)
    for k in ("scripts", "drafts", "ledger"):
        out[k] = out[k][:80]
    for k in ("cards", "writes", "subagents", "web"):
        out[k] = list(dict.fromkeys(out[k]))[:40]
    return {k: v for k, v in out.items() if v}


def touched_items(calls) -> list[dict]:
    """The threads and rows a turn's tool calls name (`--conversation-id`,
    `--ledger-id`, a ledger verb's `--id`), as item descriptors marked
    `via: tool`, so forget finds the turn by them. A command that names a
    thread and rows together names one item."""
    found: dict[str, dict] = {}
    for c in calls or []:
        inp = c.get("input") if isinstance(c.get("input"), dict) else {}
        cmd = str(inp.get("command") or "")
        convs = list(dict.fromkeys(_CONV_ARG.findall(cmd)))
        rows = list(dict.fromkeys(_ROW_ARG.findall(cmd)))
        if not convs and not rows:
            continue
        pairs = [(conv, rows) for conv in convs] if convs else [("", [r]) for r in rows]
        for conv, rs in pairs:
            d = item(rows=rs, conv=conv, via="tool")
            have = found.get(d["key"])
            if have is None:
                found[d["key"]] = d
            else:
                have["rows"] = list(dict.fromkeys(have["rows"] + d["rows"]))
    return list(found.values())[:TOUCHED_MAX]


# ── the steering the harness sent, from the resident's session file ───

def _claude_home() -> str:
    try:
        import pwd
        return pwd.getpwnam("ea-bot").pw_dir
    except (KeyError, ImportError):
        return "/home/ea-bot"


def session_file_path(session_id: str, cwd: str, home: str | None = None) -> Path | None:
    """Claude Code's transcript of a session in the resident's home: the
    folder named after the working directory (every character outside
    [A-Za-z0-9] a '-'), the file named after the session id. None when the
    id is not a UUID or there is no working directory."""
    if not _UUID.match(str(session_id or "")) or not cwd:
        return None
    folder = re.sub(r"[^A-Za-z0-9]", "-", str(cwd))
    return Path(home or _claude_home()) / ".claude" / "projects" / folder / f"{session_id}.jsonl"


def session_steering(path: Path | None, uuids, *, reader=None) -> tuple[list[tuple[str, object]], str]:
    """The harness's own steering for one turn, from its session file read
    with the resident's access (resident_io.read_bytes: the final name is
    never followed, only a single-linked regular file is read): the system
    prompt and tool list of each request shape the turn's requests used
    (`api-request-shape` lines, which recent Claude Code versions write),
    and the context the harness attached in the turn (`attachment` lines).
    The turn is found by the uuids its stream carried; a torn last line is
    left out; a file over SESSION_CAP, missing, or without the turn gives
    nothing. ([(name, value)], what happened)."""
    if path is None:
        return [], "no session file"
    uuids = [u for u in uuids or [] if u]
    if not uuids:
        return [], "no turn in the stream"
    if reader is None:
        import resident_io
        reader = resident_io.read_bytes
    data = reader(str(path))
    if data is None:
        return [], "unread"
    if len(data) > SESSION_CAP:
        return [], f"over {SESSION_CAP} bytes; not used"
    body = bytes(data)
    if not body.endswith(b"\n"):
        body = body[:body.rfind(b"\n") + 1]     # the last line is being written
    rows = []
    for raw in body.split(b"\n"):
        if not raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if isinstance(d, dict):
            rows.append(d)
    pos = {str(d.get("uuid")): i for i, d in enumerate(rows) if d.get("uuid")}
    hits = [pos[u] for u in uuids if u in pos]
    if not hits:
        return [], "the turn is not in the session file"
    start, end = min(hits), max(hits)
    for i in range(start - 1, -1, -1):
        d = rows[i]
        if d.get("type") == "user" and not any(
                isinstance(b, dict) and b.get("type") == "tool_result"
                for b in ((d.get("message") or {}).get("content") or [] if isinstance(d.get("message"), dict)
                          and isinstance((d.get("message") or {}).get("content"), list) else [])):
            start = i
            break
    shapes = {str(d.get("shapeHash")): d.get("shape") for d in rows[:end + 1]
              if d.get("type") == "api-request-shape" and isinstance(d.get("shape"), dict)}
    used = list(dict.fromkeys(str(d.get("shapeHash")) for d in rows[start:end + 1]
                              if d.get("type") in ("api-request", "api-request-shape") and d.get("shapeHash")))
    out: list[tuple[str, object]] = []
    for h in used:
        shape = shapes.get(h) or {}
        for part in ("system", "tools"):
            if shape.get(part) is not None:
                out.append((part, shape[part]))
    for d in rows[start:end + 1]:
        if d.get("type") == "attachment" and d.get("attachment") is not None and not d.get("isSidechain"):
            out.append(("attachment", d["attachment"]))
    return out, "read"


def operating_file(tree_run: bool, *, bare: bool = False, tree: Path | None = None) -> tuple[str, str] | None:
    """(name, text) of the operating file a Claude Code run in the deployed
    tree loads by itself (CLAUDE.md), read from this process's own code
    tree, which is the same commit; None for a bare run or a run elsewhere
    (a lane directory, the resident's home), whose prompt carries its
    rules and is kept whole."""
    if bare or not tree_run:
        return None
    tree = tree or Path(__file__).resolve().parent.parent
    try:
        return "operating file", (tree / "CLAUDE.md").read_text(encoding="utf-8")
    except OSError:
        return None


# ── recording ─────────────────────────────────────────────────────────

def prompt_chunks(text: str) -> list[str]:
    """`text` cut into runs of whole paragraphs, the cuts chosen by each
    paragraph's own content, so a block that repeats cuts the same way
    wherever it sits. Joined, they give back `text`."""
    if not text:
        return []
    parts = re.split(r"(\n{2,})", text)
    units = [parts[i] + (parts[i + 1] if i + 1 < len(parts) else "") for i in range(0, len(parts), 2)]
    out, cur, size = [], [], 0
    for u in units:
        cur.append(u)
        size += len(u)
        if (hashlib.sha256(u.encode("utf-8", "replace")).digest()[0] & 3) == 0 or size >= CHUNK_MAX:
            out.append("".join(cur))
            cur, size = [], 0
    if cur:
        out.append("".join(cur))
    return [c for c in out if c]


class _Parts:
    """The blobs one turn record puts in its month: each stored once by the
    hash of its scrubbed text, and listed in the record's `blobs`."""

    def __init__(self, mdir: Path):
        self.mdir = mdir
        self.shas: list[str] = []

    def put(self, value) -> tuple[str, int]:
        raw = _canon(value)
        sha = _put_blob(self.mdir, raw)
        if sha not in self.shas:
            self.shas.append(sha)
        return sha, len(raw)

    def text(self, text: str, cap: int = BLOB_CAP) -> dict:
        """A long text as a blob: its head up to `cap`, with the sha256 and
        size of the whole."""
        whole = text.encode("utf-8", "replace")
        head = text if len(whole) <= cap else whole[:cap].decode("utf-8", "ignore")
        sha, _n = self.put(head)
        ref = {"blob": sha, "bytes": len(whole)}
        if len(whole) > cap:
            ref.update(kept=len(head.encode("utf-8")), sha256=hashlib.sha256(whole).hexdigest())
        return ref


def _cap_strings(obj, counts: dict):
    """Every string longer than BLOB_CAP cut to its head with a note of its
    true size and hash."""
    if isinstance(obj, str):
        raw = obj.encode("utf-8", "replace")
        if len(raw) <= BLOB_CAP:
            return obj
        counts["cut"] = counts.get("cut", 0) + 1
        counts["bytes_cut"] = counts.get("bytes_cut", 0) + len(raw) - BLOB_CAP
        return raw[:BLOB_CAP].decode("utf-8", "ignore") + \
            f"\n[cut: {len(raw)} bytes in all, sha256 {hashlib.sha256(raw).hexdigest()}]"
    if isinstance(obj, dict):
        return {k: _cap_strings(v, counts) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_cap_strings(v, counts) for v in obj]
    return obj


def _blob_results(events, parts: _Parts, counts: dict):
    """Each long tool result in the transcript as its own blob (capped), in
    place: Claude's tool_result content, Codex's command output."""
    def move(text):
        n = len(text.encode("utf-8", "replace"))
        if n < RESULT_BLOB_MIN:
            return text
        ref = parts.text(text)
        counts["result_blobs"] = counts.get("result_blobs", 0) + 1
        if ref.get("kept"):
            counts["cut"] = counts.get("cut", 0) + 1
            counts["bytes_cut"] = counts.get("bytes_cut", 0) + ref["bytes"] - ref["kept"]
        return ref
    for ev in events:
        if ev.get("type") == "user":
            for b in ev.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    c = b.get("content")
                    if isinstance(c, str):
                        b["content"] = move(c)
                    elif isinstance(c, list):
                        for part in c:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                part["text"] = move(part["text"])
        elif ev.get("type") == "item":
            item = ev.get("item") or {}
            for k in ("aggregated_output", "result"):
                if isinstance(item.get(k), str):
                    item[k] = move(item[k])


def _place(base: Path, session_id: str, *, persisted: bool) -> int | None:
    """The turn's place among the recorded turns of its session (0 for the
    first), counted in <store>/turn-sessions.json; None for no session."""
    if not session_id or not persisted:
        return None
    path = base / TURN_SESSIONS
    try:
        seen = json.loads(owner_trust.read_owner_file(path))
        seen = seen if isinstance(seen, dict) else {}
    except FileNotFoundError:
        seen = {}
    except (ValueError, OSError, owner_trust.OwnerTrustError):
        seen = {}
    n = int(seen.get(session_id) or 0)
    seen[session_id] = n + 1
    owner_trust.write_owner_file(path, json.dumps(seen, separators=(",", ":")).encode(), mode=0o600)
    return n


def _iso_ts(t) -> str:
    try:
        return _iso(datetime.fromtimestamp(float(t), timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def record_turn(spool: dict, *, base: Path | None = None, reader=None, tree: Path | None = None,
                home: str | None = None) -> str:
    """One `turn` record from a spool: the transcript (scrubbed, secrets
    files' results withheld, long tool results as capped blobs), the
    prompt as code built it (paragraph runs stored once by hash), the
    steering (the harness's tools and settings, the operating file, the
    system prompt and tool list from the session file, each stored once by
    hash), what the turn did, and the dispatcher's facts. The record id
    (the spool's). Raises."""
    base = base or root()
    adapter = TURN_ADAPTERS[spool["fmt"]]
    meta = dict(spool.get("meta") or {})
    parsed = adapter.parse(spool.get("lines") or [])
    withheld = _withhold(parsed)
    gateway = bool(meta.get("gateway"))
    where = "local" if gateway or meta.get("where") == "local" else "hosted"
    session_id = str(meta.get("session_id") or parsed["session_id"] or "")
    persisted = bool(meta.get("persisted", True))
    steering: list[tuple[str, object]] = []
    if parsed.get("init"):
        steering.append(("harness", parsed["init"]))
    # The folder Claude Code names after its own working directory, as its
    # init line reports it; the dispatcher's, when the stream had no init.
    cwd = str((parsed.get("init") or {}).get("cwd") or meta.get("cwd") or "")
    if adapter.harness == "claude-code":
        op = operating_file(bool(meta.get("tree_run")), bare=bool(meta.get("bare")), tree=tree)
        if op:
            steering.append(op)
    note = ""
    if adapter.harness == "claude-code" and persisted and meta.get("session_file", True):
        try:
            found, note = session_steering(session_file_path(session_id, cwd, home),
                                           parsed["uuids"], reader=reader)
            steering += found
        except Exception as e:
            note = f"unread ({type(e).__name__})"
    # Scrub first: every hash and every cap is of scrubbed text.
    events = scrub(parsed["events"])
    calls = scrub(parsed["calls"])
    prompt = scrub_text(spool.get("prompt") or "")
    steering = [(name, scrub(value)) for name, value in steering]
    u = parsed.get("usage") or {}
    now = datetime.fromtimestamp(float(meta.get("ended") or time.time()), timezone.utc)
    counts = {"events": len(events), "tool_calls": len(calls), "withheld": withheld,
              "bad_lines": parsed["bad_lines"], "dropped_lines": int(spool.get("dropped") or 0)}
    items = [d for d in meta.get("items") or [] if isinstance(d, dict)]
    known = {d.get("key") for d in items}
    items += [d for d in touched_items(calls) if d.get("key") not in known]
    rid = str(spool.get("id") or _new_id(now))
    with _store_lock(base, False, BUSY_WAIT_S):
        mdir = _subdir(base, _month_of(now))
        if _closed(mdir):
            mdir = _subdir(base, _month_of(_now()))
            if _closed(mdir):
                raise RuntimeError("the month is closed")
        parts = _Parts(mdir)
        steer = []
        for name, value in steering:
            sha, n = parts.put(value)
            steer.append({"name": name, "sha": sha, "bytes": n})
        rope = []
        for chunk in prompt_chunks(prompt):
            if len(chunk) >= CHUNK_MIN:
                sha, n = parts.put(chunk)
                rope.append({"h": sha, "n": n})
            else:
                rope.append({"t": chunk})
        _blob_results(events, parts, counts)
        events = _cap_strings(events, counts)
        prompt_sha, prompt_n = parts.put(rope)
        transcript_sha, transcript_n = parts.put(events)
        rec = {
            "kind": TURN, "id": rid, "task": str(meta.get("task") or "chat"),
            "lane": str(meta.get("lane") or ""), "room": str(meta.get("room") or ""),
            "harness": adapter.harness, "via_gateway": gateway,
            "harness_version": parsed.get("version") or "", "format": adapter.fmt,
            "model": str(meta.get("model") or parsed.get("model") or ""),
            "model_reported": str(parsed.get("model") or ""), "effort": str(meta.get("effort") or ""),
            "where": where, "export": "local" if where == "local" else "as-sent",
            "session": {"id": session_id, "resumed": bool(meta.get("resumed")), "persisted": persisted,
                        "place": _place(base, session_id, persisted=persisted)},
            "run_id": str(meta.get("run_id") or "")[:64],
            "purpose": meta.get("purpose") if meta.get("purpose") in PURPOSES else "work",
            "items": items, "started": _iso_ts(meta.get("started")),
            "latency_ms": int(max(0.0, float(meta.get("ended") or 0) - float(meta.get("started") or 0)) * 1000)
            if meta.get("started") and meta.get("ended") else None,
            "duration_ms": parsed.get("duration_ms"), "duration_api_ms": parsed.get("duration_api_ms"),
            "num_turns": parsed.get("num_turns"),
            "tokens": {"in": u.get("input_tokens") or u.get("prompt_tokens"),
                       "out": u.get("output_tokens") or u.get("completion_tokens"),
                       "cache_read": u.get("cache_read_input_tokens") or u.get("cached_input_tokens"),
                       "cache_write": u.get("cache_creation_input_tokens")},
            "cost_usd": parsed.get("cost_usd"),
            "exit": {"rc": meta.get("rc"), "ok": bool(meta.get("ok", not parsed.get("is_error"))),
                     "timed_out": bool(meta.get("timed_out")), "cancelled": bool(meta.get("cancelled")),
                     "error": str(meta.get("error") or "; ".join(parsed.get("errors") or []))[:300]},
            "steering": steer, "input": prompt_sha, "prompt_bytes": len(prompt.encode("utf-8", "replace")),
            "output": transcript_sha, "reply_bytes": len(parsed.get("final") or ""),
            "effects": turn_effects(calls), "counts": counts, "blobs": parts.shas,
        }
        if note:
            rec["steering_note"] = note
        for k in ("context", "template", "label"):
            if meta.get(k):
                rec[k] = meta[k]
        if isinstance(meta.get("reads"), dict):
            rec["reads"] = {"owner_turn": bool(meta["reads"].get("owner_turn")),
                            "chat_reads": "full" if meta["reads"].get("chat_reads") == "full" else "off"}
        out = {"v": SCHEMA, "id": rid, "ts": _iso(now)}
        out.update({k: v for k, v in rec.items() if k != "id"})
        line = _canon(scrub(out)) + b"\n"
        fd = _open_append(mdir / RECORDS)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _write_all(fd, line)
        finally:
            os.close(fd)
    COUNTS["written"] += 1
    return rid


def _recorded(base: Path, rid: str) -> bool:
    try:
        return bool(_query(base, "SELECT 1 FROM records WHERE id = ?", (rid,)))
    except Exception:
        return False


def drain_turns(*, base: Path | None = None, limit: int = 500, reader=None, tree: Path | None = None,
                home: str | None = None) -> dict:
    """Record the spools in <store>/pending/, oldest first, and delete each
    once its record is written; one drainer at a time (a lock in the
    folder). A spool whose turn is already in the store is deleted (a
    drain that stopped between the write and the delete). A spool that
    cannot be read back is deleted with its failure noted; one that fails
    to record is tried SPOOL_TRIES times, then deleted. With the switch
    off nothing is recorded and a spool older than a day is deleted.
    Counts of what happened."""
    out = {"recorded": 0, "skipped": 0, "failed": 0, "deleted": 0, "left": 0, "busy": False}
    if not _owner():
        raise owner_trust.OwnerTrustError("only an owner process drains the work record")
    base = base or root()
    pdir = base / PENDING
    if not pdir.is_dir():
        return out
    owner_trust.check_owner_dir(pdir)
    fd = os.open(pdir / ".drain.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            out["busy"] = True
            return out
        names = sorted(n for n in os.listdir(pdir) if _SPOOL_NAME.match(n))
        if not names:
            return out
        on = enabled()
        if on:
            try:
                sync(base)
            except Exception:
                pass
        for name in names[:limit]:
            path = pdir / name
            m = _SPOOL_NAME.match(name)
            rid, tries = m.group(1), int(m.group(2) or 0)
            if not on:
                try:
                    if time.time() - os.lstat(path).st_mtime > SPOOL_STALE_S:
                        os.unlink(path)
                        out["deleted"] += 1
                    else:
                        out["left"] += 1
                except OSError:
                    pass
                continue
            try:
                spool = read_spool(path)
            except Exception as e:
                _fail("turn_spool_read", e)
                with contextlib.suppress(OSError):
                    os.unlink(path)
                out["failed"] += 1
                out["deleted"] += 1
                continue
            if _recorded(base, rid):
                with contextlib.suppress(OSError):
                    os.unlink(path)
                out["skipped"] += 1
                continue
            try:
                record_turn(spool, base=base, reader=reader, tree=tree, home=home)
            except BlockingIOError:
                COUNTS["busy"] += 1
                out["busy"] = True
                break
            except Exception as e:
                _fail("turn_record", e)
                out["failed"] += 1
                with contextlib.suppress(OSError):
                    if tries + 1 >= SPOOL_TRIES:
                        os.unlink(path)
                        out["deleted"] += 1
                    else:
                        os.replace(path, pdir / f"{rid}.{tries + 1}.spool")
                continue
            with contextlib.suppress(OSError):
                os.unlink(path)
            out["recorded"] += 1
        return out
    finally:
        os.close(fd)


def start_turn_worker() -> bool:
    """The bot's recorder thread: each turn handed over (turn_capture) is
    written as a spool at once, then every spool is recorded, the ones
    other processes left too; with nothing handed over it drains every
    DRAIN_EVERY_S. Started once; True when it runs. Never raises."""
    try:
        import queue
        import threading
        t = _TURN_Q["thread"]
        if t is not None and t.is_alive():
            return True
        q = queue.Queue()
        t = threading.Thread(target=_turn_worker, args=(q,), name="work-record-turns", daemon=True)
        _TURN_Q.update(queue=q, thread=t)
        t.start()
        return True
    except Exception as e:
        _fail("turn_worker", e)
        return False


def stop_turn_worker(wait_s: float = 5.0) -> None:
    """End the recorder thread once it has written what was handed over
    (a stop mark on its queue), and wait for it. A process that ends
    needs no call: the thread is a daemon. Never raises."""
    try:
        q, t = _TURN_Q["queue"], _TURN_Q["thread"]
        _TURN_Q.update(queue=None, thread=None)
        if t is not None and t.is_alive():
            q.put(_STOP)
            t.join(wait_s)
    except Exception as e:
        _fail("turn_worker", e)


_STOP = object()


def _turn_worker(q) -> None:
    import queue
    stop = False
    while not stop:
        try:
            batch = []
            try:
                batch.append(q.get(timeout=DRAIN_EVERY_S))
            except queue.Empty:
                pass
            while True:
                try:
                    batch.append(q.get_nowait())
                except queue.Empty:
                    break
            stop = any(x is _STOP for x in batch)
            batch = [x for x in batch if x is not _STOP]
            for spool in batch:
                _safe(_spool_write, "turn_spool", None, spool)
            if not stop and (batch or enabled()):
                _safe(drain_turns, "turn_drain", {})
        except Exception as e:
            _fail("turn_worker", e)
            time.sleep(1.0)


def turn_parts(rec: dict, base: Path | None = None) -> dict:
    """A turn record read back whole: {"prompt": the composed prompt,
    "transcript": the events with each result blob's text in place,
    "steering": {name: [values]}}. For an export or a check; the owner's."""
    base = base or root()
    month = rec.get("_month") or str(rec.get("ts") or "")[:7]
    rope = blob(month, rec.get("input") or "", base) or []
    prompt = "".join(p["t"] if "t" in p else (blob(month, p.get("h") or "", base) or "")
                     for p in rope if isinstance(p, dict))

    def fill(obj):
        if isinstance(obj, dict):
            if set(obj) >= {"blob", "bytes"} and isinstance(obj.get("blob"), str):
                return blob(month, obj["blob"], base)
            return {k: fill(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [fill(v) for v in obj]
        return obj
    steering: dict = {}
    for s in rec.get("steering") or []:
        steering.setdefault(s.get("name") or "", []).append(blob(month, s.get("sha") or "", base))
    return {"prompt": prompt, "transcript": fill(blob(month, rec.get("output") or "", base) or []),
            "steering": steering}

if __name__ == "__main__":
    raise SystemExit(main())
