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
    tombstone what forget removed: the key's hash, the date, the count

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
    item_work.py nightly                    close-month, then outcomes: the owner's cron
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
KINDS = ("call", "decision", "verdict", "shown", "act", "outcome", "tombstone")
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
             results=None, task: str = "") -> str:
    """Code's own choice where no model ran: the rule, its inputs, and per
    item what it chose (`results`: [{key, ref, choice, why}])."""
    rec = {"rule": rule, "inputs": inputs or {}}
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
    if kind == "reopen" and (ev.get("actor") or "") != c.RENEW_ACTOR:
        return "not_done"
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
             "answer": "told_tacitus", "note": "told_tacitus", "start": "told_tacitus", "undo": "undo"}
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
        out.append({"ts": _utc(r.get("ts")), "act": word,
                    "rows": [_registry().primary(x, merges) for x in d.get("rows") or []],
                    "conv": d.get("conv") or "", "seq": None, "signal": "", "surface": "home",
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
    store), and the send measure's sends and cancels. A ledger event that
    writes a choice he made on Home (the same act on the same item within
    COMMIT_S after it) is that choice, counted once. Rows are followed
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
    return sorted((a for a in acts if a["ts"] is not None), key=lambda a: a["ts"])


def _acts_on(acts: list[dict], d: dict, merges: dict | None = None) -> list[dict]:
    rows = {_registry().primary(r, merges or {}) for r in d.get("rows") or []}
    conv = d.get("conv") or ""
    return [a for a in acts if (rows & set(a["rows"])) or (conv and a["conv"] == conv)]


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
    of OUTCOME_LAG_DAYS ago (keywords go to outcomes)."""
    base = base or root()
    return {"closed": close_month(base=base), "outcomes": outcomes(_lag_day(), base=base, **kw)}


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
    sub.add_parser("nightly", help="close every past month, then the outcomes of three days ago")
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


if __name__ == "__main__":
    raise SystemExit(main())
