"""The web chat's status light: is everything working right now.

The owner's bot (an owner process) answers that question from the state
the system already keeps, with no probe of its own. Each source below
reads one record and gives conditions; a condition has an id, a level
(`warn` or `problem`), a few words for the light's line, one plain
sentence, what the owner can do (with an action the app can offer, where
one exists), since when, and a technical detail and the log lines of its
component for the drill-down. The overall level is the worst condition's,
and `ok` with none. docs/webchat.md, Status light, has the table.

The sources:

  sentinel    the sentinel's results.json (every 10 minutes): the bot,
              the briefings, the schedule, the Claude and Outlook
              sign-ins, the mail mediator; and its own staleness
  breakers    circuit-breakers.json: Outlook not answering, or limiting
              Tacitus (a warning however long: Microsoft's outage asks
              nothing of the owner; red means the owner must act), another
              service down
  boundary    the boundary audit's state (daily): a protection that does
              not hold, or a check to look at
  plugins     the bot's own check of each installed plugin (the record
              of posted failures where it cannot run): an add-on switched off
  notices     the alerts the owner must read (chat_notify, a notice kind),
              kept in the web chat's store until marked read: by the owner
              (Got it), or by the light once the check behind the notice
              passes (NOTICE_CHECKS, the one table of those kinds)
  usage       the plan's saved rate-limit reading (rate_limits.py)
  local       the owner's own model (model_routing.local_status)
  relay       the relay client, when one runs
  update      the updater's status (update_status.doctor_row)
  drive       the Drive accounts user-profile.json lists with no sign-in
  review      the briefing's pre-send check (briefing_review's state file):
              failed on several days in a row
  scheduled   the record of scheduled runs (scheduled_runs.py, written by
              run-agent.sh on each run's way out, and by the self-tests): a
              job that failed three times in a row, the weekly release
              tests and a confirmed nightly self-test failure once
  calendars   the record of calendars the owner's last calendar read could
              not read (calendar_reads.py, written by the preprocess), and
              of an EA-Managed calendar it read that holds no working hours
  pdf         the level the owner's last PDF read used (pdf_child.RECORD,
              written by the read): a warning when it was below the sandbox
  pause       the pause as a scheduled run reads it as it starts
              (ea_config.scheduled_pause): red while it cannot be read, as
              no scheduled run starts then and chat answers nothing
  accounts    the owner's record of which mail and calendar are read
              (accounts.owner_choice): red while it is there and cannot be
              read, as neither is read then
  privacy     the owner's privacy rules and keep list
              (privacy_rules.notice): red while they, or an entry of them,
              cannot be read and mail is held back for it, and while the
              keep list holds for a model that cannot be used
  signin      the web chat's Tailscale sign-in (tailnet_source.posture): a
              warning while it runs over loopback TCP, the weaker mode, or
              is off for this Tailscale

Noise never colours the light: the crontab-versus-master drift, the
resident pane (chat turns do not use it), a tuning or tool model's own
breaker, an update channel set in the wrong file or a tree not yet laid
out for updates (the doctor reports those).

Trust (docs/security-model.md, Owner trust rules). Every file the sources read
in the owner's private space is checked as an owner file. What comes from
the resident's space (the breakers, user-profile.json) adds a condition in
the fixed words here, with only checked fields (a known service name, a
count, a time, a fixed kind of error) in its detail, never its text. A
notice's text is the poster's own report, shown escaped in the drill-down.

The light's memory (when each condition began, what pushed, its history)
lives in the web chat's store (`light_memory`), so a restart keeps it. A
condition that turns red and may interrupt (`push`) sends one notification
that opens the status sheet; a second one waits at least PUSH_AGAIN_S, and
the notification clears once every condition that pushed has cleared.

The history (docs/webchat.md, Status light, History) is one entry per
condition: its start, each change of its level or words, and its end (it
cleared, or the owner read the notice), newest first, for HISTORY_KEEP_S
and at most HISTORY_MAX entries. A condition back within REOPEN_S of its
end continues its entry, so a check that flaps is one entry, not one a
flap. A report a poster hands the light (chat_notify, an event kind) is an
entry that starts and ends at once. Entries that ended after the owner
last opened the sheet are the summary's `news`: the app marks the light
quietly until he opens it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import brand as _brand
    import log_redact
    import owner_trust
    import remote_llm as _remote_llm
except ModuleNotFoundError:  # imported as preprocessor.status_light
    from preprocessor import brand as _brand
    from preprocessor import log_redact, owner_trust
    from preprocessor import remote_llm as _remote_llm

def _notices():
    try:
        import system_notices
    except ModuleNotFoundError:
        from preprocessor import system_notices
    return system_notices


RANK = {"ok": 0, "warn": 1, "problem": 2}
# The sentinel runs every 10 minutes; results older than this mean it stopped.
SENTINEL_STALE_S = 40 * 60
# A computer that woke or was started again, or a pause that ended, gives the
# sentinel this long to run again before old results count as stopped.
SENTINEL_GRACE_S = 15 * 60
GRAPH_BREAKERS = ("graph", "graph-background")
# Readings and outages that must last this long before the light shows them.
# The owner's own model: as long as a load on its server lasts on this
# install (remote_llm.load_grace_s: the loads measured over the last two
# weeks, at least two slow loads back to back, LOCAL_GRACE_S); a load in
# progress never shows at all.
LOCAL_GRACE_S = _remote_llm.DOWN_AFTER_S
RELAY_GRACE_S = 10 * 60
# A plan reading older than this says nothing about now.
USAGE_FRESH_S = 12 * 3600
USAGE_WARN_PERCENT = 90.0
# The history: two weeks of entries, at most HISTORY_MAX (the open ones
# always kept), each with its last CHANGES_MAX changes; a condition back
# within REOPEN_S of its end continues its entry.
HISTORY_KEEP_S = 14 * 86400
HISTORY_MAX = 200
CHANGES_MAX = 10
REOPEN_S = 30 * 60
# A condition that pushed does not push again for this long.
PUSH_AGAIN_S = 6 * 3600
# A summary asked for within this long of the last read is the cached one.
SUMMARY_FRESH_S = 10.0
# The drill-down's bounds: the newest lines of the window, each cut, all capped.
LOG_LINES = 20
LOG_LINE_CHARS = 300
LOG_TOTAL_CHARS = 6000
LOG_WINDOW_S = 3600
LOG_READ_BYTES = 256 * 1024
DETAIL_CHARS = 4000

_NAME_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
_PLUGIN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_PRINTABLE_RE = re.compile(r"[^\x20-\x7e]")

# The second sentence of every step that only someone at Tacitus's computer
# can take: the plain line is complete without the details, which hold the
# commands for that person.
ASK = f"If someone set {_brand.product()} up for you, ask them."
NEEDS_A_LOOK = f"{_brand.product()}'s computer needs a look. " + ASK


@dataclass
class Condition:
    """One thing that is not right now."""
    id: str
    level: str
    title: str
    line: str
    todo: str = ""
    component: str = ""
    detail: str = ""
    since: float | None = None
    until: float | None = None
    push: bool = False
    action: dict | None = None
    notice: int | None = None
    grace_s: float = 0.0
    # `todo` in words that are true where the app draws no Got it and no
    # settings button (a relayed session, docs/webchat.md, Status light).
    # "" leaves it to away_todo, which answers "" when `todo` names neither.
    todo_away: str = ""

    def public(self) -> dict:
        out = {"id": self.id, "level": self.level, "title": self.title, "line": self.line,
               "todo": self.todo, "since": self.since, "read": self.notice is not None}
        away = self.todo_away or away_todo(self.todo, self.action)
        if away:
            out["todo_away"] = away
        if self.until:
            out["until"] = self.until
        if self.action:
            out["action"] = dict(self.action)
        return out


@dataclass
class Ctx:
    """Where the sources read, and now. Ctx.live() is the running bot's."""
    now: float
    private: Path
    logs: Path
    sentinel_dir: Path
    boundary_file: Path
    ea: Path
    live: Path
    store: Any = None
    relay: Any = None
    # {plugin: [problem]} for the installed plugins that fail their check.
    plugins_checked: Callable[[], dict] | None = None
    # [{"name", "kind", "note"}] for the plugins refused something now
    # (plugin_registry.refused_plugins); None reads nothing.
    plugins_refused: Callable[[], list] | None = None
    # ea-bot's home, for the check of its Python environment; None skips it.
    resident_home: Path | None = None
    # The notices this look marked read because their check passes
    # (src_notices), by condition id, each with its words: they end in the
    # history as cleared, not as read.
    settled: dict | None = None

    @classmethod
    def live_ctx(cls, store=None, relay=None) -> Ctx:
        try:
            from log_paths import owner_log_dir, sentinel_dir
        except ModuleNotFoundError:
            from preprocessor.log_paths import owner_log_dir, sentinel_dir
        home = Path.home()
        return cls(now=time.time(), private=owner_trust.private_dir(), logs=owner_log_dir(),
                   sentinel_dir=sentinel_dir(),
                   boundary_file=home / ".local" / "state" / "ea-boundary-audit" / "state.json",
                   ea=owner_trust.ea_dir(),
                   live=Path(os.environ.get("EA_LIVE_DIR") or "/opt/ea-system"),
                   store=store, relay=relay, plugins_checked=_plugins_checked,
                   plugins_refused=_plugins_refused, resident_home=owner_trust.resident_home())


# ── reading ──────────────────────────────────────────────────────────

def _owner_json(path: Path) -> dict | None:
    """An owner file's JSON object: a regular file this user owns that no
    one else can write, one link, no link at its name. None when it is
    missing; OwnerTrustError or ValueError when it fails the checks or
    does not parse, which the source reports as a check it could not read."""
    try:
        raw = owner_trust.read_owner_file(path, check_dir=False)
    except FileNotFoundError:
        return None
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return data


def _ts(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value > 0 else None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "?"


def _plain(text, limit: int = 200) -> str:
    """Text from a record, on one line, printable ASCII, cut."""
    return _PRINTABLE_RE.sub("?", " ".join(str(text or "").split()))[:limit]


# ── the sentinel ─────────────────────────────────────────────────────
# Each check's words: (level, title, line, todo, push). A check the
# sentinel adds later gets GENERIC_CHECK until it has its own.

SENTINEL_WORDS = {
    "service_active": ("problem", f"{_brand.product()} stopped", f"{_brand.product()} stopped running on its computer.",
                       f"{_brand.product()} needs to be started again on its computer. " + ASK, False),
    "service_enabled": ("warn", "Start at boot is off",
                        f"{_brand.product()} will not start by itself after its computer restarts.",
                        f"Nothing is broken now. {_brand.product()} needs to be set to start by itself on its "
                        "computer. " + ASK, False),
    "no_duplicate_bot": ("warn", "A second copy runs", f"A second copy of {_brand.product()} is running.",
                         f"The extra copy needs to be stopped on {_brand.product()}'s computer. " + ASK, False),
    "briefing_posted": ("problem", "A briefing is missing", "The last morning briefing did not arrive.",
                        f"Ask {_brand.assistant()} for a briefing if you need one now. The next one comes at its usual time.",
                        False),
    "afternoon_posted": ("warn", "An afternoon update is missing", "The last afternoon update did not arrive.",
                         "Nothing to do. The next one comes at its usual time.", False),
    "weekly_audit": ("warn", "No weekly review", "The weekly review did not run this week.",
                     "Nothing to do. It runs again next week.", False),
    "cron_heartbeat": ("problem", "Scheduled work stopped",
                       f"{_brand.product()}'s scheduled work stopped: briefings and mail checks do not run.",
                       f"{_brand.product()}'s schedule needs to be started again on its computer. " + ASK, True),
    "recent_failures": ("warn", "A scheduled job failed", "A scheduled job failed in the last day.",
                        "Nothing to do unless it keeps happening. If it does and someone set "
                        f"{_brand.product()} up for you, ask them.", False),
    "deferred_queue": ("warn", "Held messages are stuck",
                       "Messages held for your quiet hours did not go out.", NEEDS_A_LOOK, False),
    "deploy_integrity": ("warn", "Running an older copy",
                         f"{_brand.product()} is running an older copy of itself than the one installed.",
                         f"{_brand.product()} needs a restart on its computer to use its newest copy. " + ASK,
                         False),
    "ea_bot_login": ("problem", "Claude sign-in needs you",
                     f"{_brand.product()} is signed out of Claude, so it cannot answer or write.",
                     f"{_brand.product()} needs you to sign in to Claude again on its computer. " + ASK, True),
    "ea_bot_codex_login": ("problem", "Codex sign-in needs you",
                           f"{_brand.product()} is signed out of Codex, so it cannot answer or write.",
                           f"{_brand.product()} needs you to sign in to Codex again on its computer. " + ASK, True),
    "owner_codex_login": ("problem", "Codex sign-in needs you",
                          "Your own Codex is signed out, so new mail is not sorted.",
                          f"Sign in to Codex again on {_brand.product()}'s computer, in your own account. " + ASK,
                          True),
    "owner_claude_login": ("problem", "Claude sign-in needs you",
                           "Your own Claude is signed out, so new mail is not sorted.",
                           f"Sign in to Claude again on {_brand.product()}'s computer, in your own account. "
                           "This light changes once mail is sorted again. " + ASK,
                           True),
    "mail_sign_in": ("problem", "Mail sign-in needs you",
                     f"{_brand.product()} is signed out of Outlook, so it cannot read or send mail.",
                     f"{_brand.product()} needs you to sign in to Outlook again on its computer. " + ASK, True),
    "gmail_sign_in": ("problem", "Mail sign-in needs you",
                      f"{_brand.product()} is signed out of Gmail, so it cannot read or send mail.",
                      f"Tap Connect, and {_brand.product()} sends you a link to sign in to Gmail again.", True),
    "tagger_heartbeat": ("warn", "Mail sorting stopped",
                         f"{_brand.product()} stopped sorting new mail into categories.",
                         f"{_brand.product()}'s schedule needs a look on its computer. " + ASK, False),
    "mail_mediator": ("problem", "Mail helper stopped",
                      "The helper that reaches your mail stopped, so mail reads and drafts fail.",
                      f"The mail helper needs to be started again on {_brand.product()}'s computer. " + ASK, True),
}
# The title of a check that has no words above, for the alert in chat and
# for the light's own source of the same problem.
SENTINEL_TITLES = {
    "pause_readable": f"{_brand.product()} holds its work",
    "privacy_readable": "Your privacy settings need a repair",
    "crontab_drift": "The schedule was changed",
    "resident_pane": "A background session stopped",
    "circuit_breakers": "An outside service does not answer",
    "ledger_parts": "The task list needs a repair",
}
# A sentinel condition a tap can fix: the button's label and the words it sends.
SENTINEL_ACTIONS = {"gmail_sign_in": {"label": "Connect", "say": "connect Gmail"}}
# Outlook signs in again from the chat (outlook_signin.py), the Graph
# gate's sign-in too where the installed gate makes one: "Sign in again"
# says the words that ask the bot for its :lock: sign-in card, and the
# mail sign-in condition and an Outlook calendar's say so. Where a gate
# older than that holds it, the words above stand: the gate's step is
# done on the computer.
OUTLOOK_CHAT_ACTION = {"label": "Sign in again", "say": "connect Outlook"}
OUTLOOK_CHAT_TODO = (f"Tap Sign in again, and {_brand.product()} sends you a card to sign in to "
                     "Outlook again from your phone.")


def _outlook_signin():
    try:
        import outlook_signin
    except ModuleNotFoundError:
        from preprocessor import outlook_signin
    return outlook_signin


def _outlook_from_chat() -> bool:
    """Whether Outlook signs in again from the chat on this install."""
    try:
        return _outlook_signin().available()[0]
    except Exception:
        return False


# The AI sign-ins, by the service and the account of each check
# (codex_login.py, claude_login.py): they come back from the chat too, on a
# card whose one tap repairs every account that is signed out
# (hosted_signin.py).
AI_ACCOUNT = {"ea_bot_login": ("claude", "Claude", "assistant"),
              "ea_bot_codex_login": ("codex", "Codex", "assistant"),
              "owner_codex_login": ("codex", "Codex", "owner"),
              "owner_claude_login": ("claude", "Claude", "owner")}


def _ai_chat_words(name: str) -> tuple[str, dict]:
    """What to do and the button, where the service signs in from the chat."""
    return (f"Tap Sign in again, and {_brand.product()} sends you a card to sign in to {name} again from your phone.",
            {"label": "Sign in again", "say": f"connect {name}"})


def _hosted_signin():
    try:
        import hosted_signin
    except ModuleNotFoundError:
        from preprocessor import hosted_signin
    return hosted_signin


def _ai_from_chat(key: str, account: str) -> bool:
    """Whether this account of the service signs in again from the chat on
    this install."""
    try:
        return _hosted_signin().repairs(key, account)
    except Exception:
        return False


def _ai_back(ctx: Ctx, key: str, account: str, checked: float | None) -> bool:
    """A chat sign-in put this account's login in place after the
    sentinel's last run, which found it gone (hosted_signin.signed_in_at)."""
    try:
        at = _hosted_signin().signed_in_at(ctx.private, key, account)
    except Exception:
        return False
    return bool(at and checked and at > checked)


def _signed_in_since(ctx: Ctx, checked: float | None) -> bool:
    """A chat sign-in saved the Outlook account after the sentinel's last
    run: the mail sign-in it found gone is back. The owner-private record
    (outlook_signin.signed_in_at) says when; the sentinel's next run reads
    the same record until the next mail check has run."""
    try:
        at = _outlook_signin().signed_in_at(ctx.private)
    except Exception:
        return False
    return bool(at and checked and at > checked)


GENERIC_CHECK = ("warn", "A check failed", f"One of {_brand.product()}'s own checks failed.", NEEDS_A_LOOK, False)
# Never on the light: drift between the installed schedule and its saved
# copy (the symptom checks see what it breaks), the resident pane (chat
# turns do not run there), the breakers (the breaker source reads them), and
# the pause and the privacy rules (a source of their own reads each, with or
# without a sentinel).
# How the sentinel's recent_failures detail names a failed-attempt file (sentinel.FAILED_ATTEMPT; a test holds the two together).
FAILED_ATTEMPT = "failed-attempt file:"
SENTINEL_NOISE = frozenset({"crontab_drift", "resident_pane", "circuit_breakers", "pause_readable",
                            "privacy_readable"})
# The deploy check when the program files are not protected: a problem.
_UNSAFE_TREE = ("problem", "Program files unprotected",
                f"{_brand.product()}'s program files are not protected from its helper account.",
                f"{_brand.product()}'s computer needs its protection step run again. " + ASK, True)


# A lost sign-in that stops nothing: the words in the sentinel's detail that
# say so (sentinel.CODEX_COVERED, CLAUDE_SPARE), and the light's line then.
_SIGN_IN_COVERED = {
    "ea_bot_login": ("no work is set to Claude now",
                     f"{_brand.product()} is signed out of Claude. Codex does its work."),
    "ea_bot_codex_login": ("Claude does that work meanwhile",
                           f"{_brand.product()} is signed out of Codex. Claude does its work until you sign in."),
    "owner_codex_login": ("Claude does that work meanwhile",
                          "Your own Codex is signed out. Claude sorts your mail until you sign in."),
}


def _sentinel_words(check: str, detail: str) -> tuple:
    says, covered = _SIGN_IN_COVERED.get(check, ("", ""))
    if says and says in detail:
        _level, title, _line, todo, _push = SENTINEL_WORDS[check]
        return "warn", title, covered, todo, False
    if check == "deploy_integrity" and "UNSAFE" in detail:
        return _UNSAFE_TREE
    return SENTINEL_WORDS.get(check, GENERIC_CHECK)


def alert_words(check: str, detail: str = "") -> tuple[str, str]:
    """The title and the sentence of a check in the sentinel's alert; no
    sentence for a check the light has none for."""
    if check in SENTINEL_WORDS:
        return _sentinel_words(check, detail)[1:3]
    return SENTINEL_TITLES.get(check, f"{_brand.product()} needs a look"), ""


def sentinel_results(ctx: Ctx) -> dict | None:
    return _owner_json(ctx.sentinel_dir / "results.json")


def _paused() -> bool:
    """The owner's pause is on, which the sentinel keeps too: it runs no
    check, so its results get old."""
    try:
        import ea_config
    except ModuleNotFoundError:
        from preprocessor import ea_config
    return ea_config.scheduled_pause()[0] in ("paused", "owner-paused")


def src_sentinel(ctx: Ctx) -> list[Condition]:
    doc = sentinel_results(ctx)
    if doc is None:
        return []
    checked = _ts(doc.get("checked"))
    out = []
    if (checked is None or ctx.now - checked > SENTINEL_STALE_S) and not _paused():
        out.append(Condition("sentinel", "warn", "Checks stopped",
                             f"{_brand.product()}'s own checks stopped running, so this light may be out of date.",
                             f"{_brand.product()}'s schedule needs to be started again on its computer. " + ASK,
                             "sentinel",
                             f"The sentinel's last run: {_iso(checked)} (it runs every 10 minutes).",
                             since=checked, grace_s=SENTINEL_GRACE_S))
    since = doc.get("since") if isinstance(doc.get("since"), dict) else {}
    for r in doc.get("results") or []:
        if not isinstance(r, dict) or r.get("ok") is not False:
            continue
        check = str(r.get("check") or "")
        if not _NAME_RE.match(check) or check in SENTINEL_NOISE:
            continue
        if check == "mail_sign_in" and _signed_in_since(ctx, checked):
            continue
        ai, name, account = AI_ACCOUNT.get(check, ("", "", ""))
        if ai and _ai_back(ctx, ai, account, checked):
            continue
        detail = str(r.get("detail") or "")[:DETAIL_CHARS]
        if check == "recent_failures":
            # A failed run the briefing checks and the record of scheduled runs already show (or that a retry
            # mended) is not a second condition: only a failed-attempt file, which nothing else sees, is.
            files = [h.strip() for h in detail.split(";") if FAILED_ATTEMPT in h]
            if not files:
                continue
            detail = "Failed-attempt files in the last day: " + "; ".join(
                h.split(FAILED_ATTEMPT, 1)[1].strip() for h in files)
        level, title, line, todo, push = _sentinel_words(check, detail)
        action = dict(SENTINEL_ACTIONS[check]) if check in SENTINEL_ACTIONS else None
        if check == "mail_sign_in" and _outlook_from_chat():
            todo, action = OUTLOOK_CHAT_TODO, dict(OUTLOOK_CHAT_ACTION)
        if ai and _ai_from_chat(ai, account):
            todo, action = _ai_chat_words(name)
        out.append(Condition(f"sentinel:{check}", level, title, line, todo, "sentinel",
                             f"Sentinel check {check}, last run {_iso(checked)}:\n{detail}",
                             since=_ts(since.get(check)), push=push, action=action))
    return out


def sentinel_cleared(ctx: Ctx) -> list[dict]:
    """The sentinel's own recoveries (results.json keeps two days), as
    ended entries: they explain a red light the bot did not see (it was
    down, say)."""
    try:
        doc = sentinel_results(ctx) or {}
    except Exception:
        return []
    out = []
    for c in doc.get("cleared") or []:
        if not isinstance(c, dict):
            continue
        check, until = str(c.get("check") or ""), _ts(c.get("until"))
        if not _NAME_RE.match(check) or check in SENTINEL_NOISE or check == "recent_failures" or not until \
                or ctx.now - until > HISTORY_KEEP_S:
            continue
        level, title, line, _todo, _push = _sentinel_words(check, "")
        out.append({"id": f"sentinel:{check}", "level": level, "title": title, "line": line,
                    "since": _ts(c.get("since")), "until": until, "how": "fixed", "component": "sentinel"})
    return out


# ── the circuit breakers (resident space: fixed words, checked fields) ─

def _error_kind(error) -> str:
    text = str(error or "")
    if re.search(r"\b429\b", text):
        return "too many requests (HTTP 429)"
    if re.search(r"\bHTTP 5\d\d\b", text):
        return "server error (HTTP 5xx)"
    if "timeout" in text.lower() or "timed out" in text.lower():
        return "no answer in time"
    return "another error"


def src_breakers(ctx: Ctx) -> list[Condition]:
    try:
        import retry_policy
    except ModuleNotFoundError:
        from preprocessor import retry_policy
    graph, others = [], []
    for b in retry_policy.open_breakers():
        name = str(b.get("service") or "")
        if name in GRAPH_BREAKERS:
            graph.append(b)
        elif _NAME_RE.match(name) and not name.startswith("remote-llm"):
            others.append(b)
    out = []
    if graph:
        began = min((_ts(b.get("since")) or _ts(b.get("opened_at")) or ctx.now) for b in graph)
        kinds = {_error_kind(b.get("last_error")) for b in graph}
        throttled = kinds == {"too many requests (HTTP 429)"}
        title = f"Outlook is limiting {_brand.product()}" if throttled else "Outlook is not answering"
        line = (f"Microsoft is limiting how often {_brand.product()} reads your mail." if throttled
                else "Outlook is not answering, so mail is not read for now.")
        detail = "\n".join(
            f"Breaker {b['service']}: open since {_iso(_ts(b.get('since')) or _ts(b.get('opened_at')))}, "
            f"{int(b.get('failures') or 0)} failures in a row, {int(b.get('opens') or 0)} openings; "
            f"last error: {_error_kind(b.get('last_error'))}" for b in graph)
        out.append(Condition("mail-service", "warn", title, line,
                             f"Nothing to do. {_brand.product()} keeps trying, and the light turns green when "
                             "Outlook answers again.", "graph", detail, since=began))
    for b in others:
        out.append(Condition(f"service:{b['service']}", "warn", "A service is not answering",
                             f"One of the services {_brand.product()} uses is not answering. {_brand.product()} keeps trying.",
                             f"Nothing to do. {_brand.product()} keeps trying.", "",
                             f"Breaker {b['service']}: open since {_iso(_ts(b.get('opened_at')))}, "
                             f"{int(b.get('failures') or 0)} failures in a row; last error: "
                             f"{_error_kind(b.get('last_error'))}",
                             since=_ts(b.get("opened_at"))))
    return out


# ── the boundary audit ───────────────────────────────────────────────

# The audit's one finding that an update of the product makes by itself: the
# mail gate's code is root's, so it takes a new version only from the owner's
# own command (scripts/boundary-audit.py, check_graph_gate; a test holds the
# name and the command together).
GATE_BEHIND = "graph gate: its list is the committed one"
GATE_UPDATE = "sudo bash deploy/enable-graph-gate.sh --update"
# A check is no notice, so its card has no Got it: it says what ends it.
CLEARS_ITSELF = "This goes away by itself once the check passes."


def src_boundary(ctx: Ctx) -> list[Condition]:
    doc = _owner_json(ctx.boundary_file)
    if not doc:
        return []
    rows = []
    for entry in doc.get("fingerprint") or []:
        name, _, rest = str(entry).partition("|")
        status = rest.partition("|")[0]
        if status in ("FAIL", "WARN") and name:
            rows.append((status, _plain(name, 120)))
    if not rows:
        return []
    failed = any(s == "FAIL" for s, _n in rows)
    detail = (f"The boundary audit (scripts/boundary-audit.py), checked {_iso(_ts(doc.get('checked')))}:\n"
              + "\n".join(f"{s} {n}" for s, n in sorted(rows))
              + "\nIts table with each fix is in the owner's boundary-audit.log."
              + "\nThe audit runs once a day, and again at the end of each owner step that changes what it checks. "
                "After a fix by hand, python3 scripts/boundary-audit.py on the "
                "computer checks again now, and this clears when every check passes.")
    if failed:
        return [Condition("boundary", "problem", "A safety check failed",
                          "A daily safety check found a protection that does not hold.",
                          f"{NEEDS_A_LOOK} {CLEARS_ITSELF}",
                          "boundary", detail, push=True)]
    if [n for _s, n in rows] == [GATE_BEHIND]:
        name = _brand.product()
        where, command = f"On {name}'s computer, in {name}'s folder", GATE_UPDATE
        if os.path.islink(ctx.live):
            # The release's own script, which runs from any folder.
            where, command = f"On {name}'s computer", GATE_UPDATE.replace("deploy/", f"{ctx.live}/deploy/")
        return [Condition("boundary", "warn", "The mail gate needs its update",
                          f"{name} was updated, and the part that guards your mail still runs the version before. "
                          "Your mail stays guarded.",
                          f"{where}, run: {command} . {ASK} "
                          "This goes away by itself after that.",
                          "boundary", detail)]
    return [Condition("boundary", "warn", "A safety check needs a look",
                      "A daily safety check found something to look at.",
                      f"{NEEDS_A_LOOK} {CLEARS_ITSELF}",
                      "boundary", detail)]


# ── the plugins' integrity ───────────────────────────────────────────

def _plugins_checked() -> dict:
    """{plugin: [problem]} for the installed plugins whose files do not
    match the lock, by the check the bot runs before each turn
    (plugin_registry.verified_plugins, cached on each tree's signature)."""
    try:
        import plugin_registry
    except ModuleNotFoundError:
        from preprocessor import plugin_registry
    plugin_registry.verified_plugins()
    return plugin_registry.integrity_failures()


def _plugins_refused() -> list:
    """The plugins an owner process refuses something now: an old-style
    plugin that is switched on and was never adopted, and a recorded ledger
    call outside the accepted access (plugin_registry.refused_plugins)."""
    try:
        import plugin_registry
    except ModuleNotFoundError:
        from preprocessor import plugin_registry
    return plugin_registry.refused_plugins()


def _src_plugins_refused(ctx: Ctx) -> list[Condition]:
    try:
        rows = list(ctx.plugins_refused()) if ctx.plugins_refused is not None else []
    except Exception:
        rows = []
    out = []
    for r in rows:
        name, kind = str(r.get("name") or ""), str(r.get("kind") or "")
        if not _PLUGIN_RE.match(name):
            continue
        if kind == "unadopted":
            out.append(Condition(
                f"plugin-off:{name}", "warn", "An add-on is off until you approve it",
                f"An older add-on was never approved, so {_brand.product()} keeps it off.",
                f"To use it, approve it on {_brand.product()}'s computer. " + ASK, "",
                str(r.get("note") or "")))
        elif kind == "ledger":
            out.append(Condition(
                f"plugin-refused:{name}", "warn", "An add-on asked for more than you approved",
                f"An add-on tried to read or change your list of open items, and {_brand.product()} said no.",
                f"If you want it to, approve that on {_brand.product()}'s computer. " + ASK, "",
                str(r.get("note") or "")))
    return out


def src_plugins(ctx: Ctx) -> list[Condition]:
    """The plugins switched off for a change in their files, and the ones
    refused a grant they have no right to (_src_plugins_refused). The record a
    post leaves (plugin-integrity-alerts.json) forgets a plugin only when
    the process that checks it finds it passing, so it can outlive the
    problem; the bot's own check of every installed plugin is the answer
    when it runs, and the record only when it cannot."""
    failing: set = set()
    try:
        if ctx.plugins_checked is None:
            raise LookupError("no check here")
        failing = set(ctx.plugins_checked())
    except Exception:
        record = _owner_json(ctx.private / "plugin-integrity-alerts.json") or {}
        failing = {n for n in record if isinstance(n, str)}
    out = []
    for name in sorted(failing):
        if not _PLUGIN_RE.match(name):
            continue
        out.append(Condition(
            f"plugin:{name}", "problem", "An add-on is switched off",
            f"An add-on's files changed, so {_brand.product()} switched it off.",
            f"If you did not change this add-on, it needs a look on {_brand.product()}'s computer. " + ASK, "",
            f"Plugin {name}: its files no longer match what the owner installed, so it gets no "
            f"skill, tool grant or scheduled run until they do.\n"
            f"Check it: python3 scripts/ea-plugin.py verify {name}\n"
            f"Restore it, or accept the change: python3 scripts/ea-plugin.py update {name}"))
    return out + _src_plugins_refused(ctx)


# ── notices: the alerts the owner must read ──────────────────────────
# (level, title, line, todo, push) per kind (chat_notify.LIGHT_NOTICE_KINDS).

NOTICE_WORDS = {
    "tripwire": ("problem", "Private mail check failed",
                 "Mail kept for your own model could not be read safely.",
                 f"{_brand.product()} changes nothing by itself. If someone set {_brand.product()} up for you, show them "
                 "this. Tap Got it once you have.", True),
    "persistence": ("warn", "A setting changed",
                    f"{_brand.product()}'s helper changed one of the files that guide its later work.",
                    f"Nothing to do if you expected it. If not, and someone set {_brand.product()} up for you, "
                    "show them this. Tap Got it once you have looked.", False),
    "outbound": ("problem", "A web safety check failed",
                 f"A check on how {_brand.product()} uses the web found a protection that did not hold.",
                 f"If someone set {_brand.product()} up for you, show them this. Tap Got it once you have.", True),
    "outbound-check": ("warn", "Web requests to check",
                       f"The daily check of what {_brand.product()} fetched from the web found requests to look at.",
                       "Most are harmless: a new site, a long address. Read the list. Tap Got it once you have.", False),
    "signin-grace": ("problem", "Phone sign-in changes soon",
                     f"The sign-in from your phone keeps working for a few days only, until a safer way "
                     f"is set up on {_brand.product()}'s computer.",
                     f"Someone at {_brand.product()}'s computer needs to do one of two short steps before "
                     f"the day this names. If someone set {_brand.product()} up for you, show them this. "
                     "Tap Got it once you have.", True),
    "browser-paired": ("warn", "A browser was paired",
                       f"A browser was signed in to {_brand.product()} with a one-time code.",
                       "If that was not you, open Settings, then Paired browsers, and tap Remove "
                       "beside it. If it was you, tap Got it.", True),
    "pairing-attempts": ("warn", "Wrong pairing codes",
                         f"Someone tried several times to sign a browser in to {_brand.product()} with "
                         "a code that does not work. No browser was signed in.",
                         f"Nothing to do if that was you. If not, and someone set {_brand.product()} up "
                         "for you, show them this. Tap Got it once you have.", True),
    "preferences": ("warn", "Your rules changed",
                    f"A standing rule or a setting that guides {_brand.product()} changed since yesterday.",
                    f"Read the list. If you did not ask for a change, tell {_brand.product()} to undo it. "
                    "Tap Got it once you have looked.", False),
}
GENERIC_NOTICE = ("warn", "A report to read", f"{_brand.product()} has a report for you to read.",
                  "Tap Got it once you have read it.", False)


def _notice_words(kind: str) -> tuple:
    return NOTICE_WORDS.get(kind, GENERIC_NOTICE)


# The app draws Got it, and a button that opens a settings page, only in
# the owner's own web chat: a relayed session may not mark a notice read
# (web_frontend, `/api/status/<id>/read`) or change a setting. There the
# card says where that is done, and names no button it does not show.
GOT_IT = "Got it"
AWAY_TODO = f"To clear this, open {_brand.product()} on your own network."
AWAY_SETTINGS = f"To change this, open {_brand.product()} on your own network."


def away_todo(todo: str, action: dict | None = None) -> str:
    """`todo` for a screen that draws neither Got it nor a button that
    opens a settings page: each sentence that names Got it gives way to
    AWAY_TODO, and each that names the settings button of `action` to
    AWAY_SETTINGS. "" for a `todo` that names neither."""
    label = str((action or {}).get("label") or "") if (action or {}).get("settings") else ""
    names = [(GOT_IT, AWAY_TODO)] + ([(label, AWAY_SETTINGS)] if label else [])
    kept, tail = [], []
    for x in re.split(r"(?<=\.)\s+", todo):
        hit = [words for name, words in names if name in x]
        if not hit:
            kept.append(x)
        tail += [w for w in hit if w not in tail]
    return " ".join([*kept, *tail]) if tail else ""


# ── notices with a check behind them ─────────────────────────────────
# A notice that asks for a step is done with when the check behind that
# step passes: the light marks it read, and it ends in the history as
# cleared. This table is the one place that says which kinds those are.
# Each check answers True (it passes now), False (it does not) or None (it
# cannot tell now, and the notice stays). A kind that is not here has no
# check behind it: reading it is the point, so it stays until the owner
# taps Got it.


def _signin_grace_over(ctx: Ctx) -> bool | None:
    """The grace notice (web_frontend.TCP_GRACE_NOTICE) asks for one of two
    steps while header sign-in over loopback TCP runs on the grace alone,
    which the sign-in's posture reports as a problem. A posture that judged
    the sign-in and is not that problem means the grace no longer holds the
    sign-in up; src_signin goes on showing the posture as it stands. A
    posture that does not say it judged the sign-in (tailnet_source.Posture,
    `judged`: the daemon was not read, or reports a problem of its own)
    judged nothing: the grace may still hold, so the notice stays."""
    mod = sys.modules.get("botcore.chat.tailnet_source")
    posture = mod.current_posture(owner=ctx.store) if mod is not None else None
    if not posture or posture[0] not in ("ok", "info", "warn", "problem"):
        return None
    if getattr(posture, "judged", False) is not True:
        return None
    return posture[0] != "problem"


NOTICE_CHECKS: dict[str, Callable[[Ctx], bool | None]] = {
    "signin-grace": _signin_grace_over,
}


def notice_check_passes(ctx: Ctx, kind: str) -> bool:
    """True when `kind` has a check behind it and that check passes now. A
    check that fails to run says nothing, and the notice stays."""
    check = NOTICE_CHECKS.get(kind)
    if check is None:
        return False
    try:
        return check(ctx) is True
    except Exception:
        return False


# ── events: reports that are history entries, not conditions ─────────
# (level, title, line) per kind a poster names (chat_notify.LIGHT_EVENT_KINDS),
# stored as `event:<kind>`; `run:<job>` is a scheduled run that posted a
# status line in place of its work. `info` marks an entry that tells, not
# warns.

EVENT_WORDS = {
    "eval": ("warn", "Self-test report", f"The nightly test of {_brand.product()}'s own answers sent a report."),
    "eval-flake": ("info", "Self-test case missed once",
                   f"One case of the nightly test of {_brand.product()}'s own answers failed once and "
                   "passed when it ran again."),
    "could-not-run": ("info", "A self-test could not run",
                      "A self-test stopped at a Claude usage limit. It runs again later."),
    "release-tests": ("warn", "Release test report", "The weekly release tests were not all green."),
    "reconcile": ("info", "Nightly look at open items", f"{_brand.product()} went through the open items overnight."),
    "closure-signals": ("info", "How items close changed",
                        "A sign that an item is done now closes it, or asks you first."),
    "remote-report": ("info", "Your own AI's report", "Your own AI model reported on the mail it read."),
    "remote-warning": ("warn", "Your own AI needs a look",
                       "Your own AI model's numbers for the mail it read passed a limit."),
    "invite-eval": ("info", "Invite check report", "The nightly check of meeting invites sent a report."),
    "housekeeping": ("info", "Old items tidied", f"{_brand.product()} tidied the notes on old items overnight."),
    "tidy": ("info", "Old scratch files", f"{_brand.product()}'s daily tidy looked at its old scratch files."),
}
GENERIC_EVENT = ("info", "A report", f"One of {_brand.product()}'s own checks sent a report.")


def _event_words(kind: str) -> tuple:
    if kind.startswith("run:"):
        job = kind[4:]
        name = JOB_NAMES.get(job, "")
        what = f"{_brand.assistant()}'s {name}" if name else f"One of {_brand.assistant()}'s scheduled jobs"
        return ("warn", "A scheduled job did not run", f"{what} could not do its work this time.")
    return EVENT_WORDS.get(kind, GENERIC_EVENT)


def src_notices(ctx: Ctx) -> list[Condition]:
    if ctx.store is None:
        return []
    out = []
    passed: dict[str, bool] = {}
    for n in ctx.store.light_notices(unread=True):
        kind = str(n.get("kind") or "")
        if kind not in passed:
            passed[kind] = notice_check_passes(ctx, kind)
        if passed[kind]:
            ctx.store.light_notice_read(int(n["id"]), ctx.now)
            level, title, line, _todo, _push = _notice_words(kind)
            if ctx.settled is None:
                ctx.settled = {}
            ctx.settled[f"notice:{int(n['id'])}"] = {
                "notice": int(n["id"]), "level": level, "title": title, "line": line,
                "since": _ts(n.get("at")) or ctx.now}
            continue
        level, title, line, todo, push = _notice_words(kind)
        out.append(Condition(f"notice:{int(n['id'])}", level, title, line, todo, "",
                             str(n.get("text") or ""), since=_ts(n.get("at")), push=push,
                             notice=int(n["id"]), todo_away=away_todo(todo)))
    return out


# ── the plan's usage ─────────────────────────────────────────────────

def src_usage(ctx: Ctx) -> list[Condition]:
    try:
        import rate_limits
    except ModuleNotFoundError:
        from preprocessor import rate_limits
    reading = rate_limits.load("resident", path=ctx.private / rate_limits.FILE_NAME)
    if not reading:
        return []
    taken = reading["ts"].timestamp()
    if ctx.now - taken > USAGE_FRESH_S:
        return []
    full, near = [], []
    for name, w in sorted(reading["windows"].items()):
        resets = _ts(w.get("resets_at"))
        if resets is not None and resets <= ctx.now:
            continue
        pct = float(w.get("percent_used") or 0)
        if w.get("status") == "rejected" or pct >= 100:
            full.append((name, pct, resets))
        elif pct >= USAGE_WARN_PERCENT or w.get("status") == "allowed_warning":
            near.append((name, pct, resets))
    if not full and not near:
        return []
    # The reading is the Claude plan's (rate_limits: Claude runs report
    # it), so the words name Claude: on an install whose chat runs on
    # Codex, a full Claude plan stops only the work done on Claude.
    detail = f"The Claude plan's reading from {_iso(taken)} ({_plain(reading.get('source'), 64)}):\n" + "\n".join(
        f"{n}: {p:.0f}% used, resets {_iso(r)}" for n, p, r in full + near)
    if full:
        until = max((r for _n, _p, r in full if r), default=None)
        return [Condition("usage", "problem", "Claude plan limit reached",
                          f"{_brand.product()} has used all of its Claude plan for now, so its work on Claude waits.",
                          "Nothing to do. Claude works again when the plan resets.", "", detail,
                          until=until, push=True)]
    until = min((r for _n, _p, r in near if r), default=None)
    return [Condition("usage", "warn", "Claude plan nearly used",
                      f"{_brand.product()} has used most of its Claude plan for now.",
                      "Nothing to do. Its work on Claude may stop for a while before the plan resets.",
                      "", detail, until=until)]


# ── the owner's own model ────────────────────────────────────────────

def _hosted_name(model_routing) -> str:
    """The hosted model the owner's tasks run on without an override, as
    the Models screen names it; "a hosted model" when it cannot be read."""
    try:
        m = model_routing.for_model(model_routing.default_model())
        return m.name if m and m.name else "a hosted model"
    except Exception:
        return "a hosted model"


def local_grace_s() -> float:
    """How long a load of the owner's own model may run before the light
    shows it (remote_llm.load_grace_s); LOCAL_GRACE_S when that cannot be
    read."""
    try:
        return float(_remote_llm.load_grace_s())
    except Exception:
        return float(LOCAL_GRACE_S)


def src_local(ctx: Ctx) -> list[Condition]:
    """The owner's own model, when it is not answering. A load in progress
    (the server swapped another model in, and ours comes back in minutes)
    is no warning, and neither are loading answers until the episode is
    older than a load on this install lasts (local_grace_s); past that it
    shows at once, since the load already used the grace. Not answering
    with no episode (the breaker paused calls) waits the grace from when
    the light first sees it."""
    try:
        import model_routing
    except ModuleNotFoundError:
        from preprocessor import model_routing
    st = model_routing.local_status()
    if not st.get("configured") or st.get("loading") or st.get("reachable") is not False:
        return []
    grace = local_grace_s()
    if isinstance(st.get("down_since"), (int, float)):
        if ctx.now - float(st["down_since"]) < grace:
            return []
        grace = 0.0
    tech = model_routing.local_status(verbose=True).get("detail") or ""
    return [Condition("local", "warn", "Your own AI model is not answering",
                      "Your own AI model is not answering, so the work it does for you waits.",
                      "Nothing to do if its server is restarting it. If it lasts, that server needs a look. "
                      f"To keep that work going meanwhile, tap Open Models and give it to {_hosted_name(model_routing)}.",
                      "local", f"Model {_plain(st.get('model'), 80)}: {tech}",
                      since=float(st["down_since"]) if isinstance(st.get("down_since"), (int, float)) else None,
                      action={"label": "Open Models", "settings": "routing"}, grace_s=grace,
                      todo_away="Nothing to do if its server is restarting it. If it lasts, that server "
                                f"needs a look. To give that work to {_hosted_name(model_routing)} meanwhile, "
                                f"open {_brand.product()} on your own network.")]


# ── the relay ────────────────────────────────────────────────────────

def src_relay(ctx: Ctx) -> list[Condition]:
    relay = ctx.relay
    if relay is None:
        return []
    st = relay.status()
    if st.get("connected"):
        return []
    last_ok = _ts(st.get("last_ok"))
    return [Condition("relay", "warn", "Away from home is down",
                      f"Your phone cannot reach {_brand.product()} away from home right now. "
                      "On your own network it works.",
                      f"Nothing to do. {_brand.product()} keeps trying.", "",
                      f"The relay client is not connected; last answer {_iso(last_ok)}; "
                      f"last error: {_plain(st.get('last_error'), 160) or 'none'}",
                      since=last_ok, grace_s=RELAY_GRACE_S)]


# ── the updater ──────────────────────────────────────────────────────

UPDATE_WORDS = {
    "failed": ("An update did not install", "The last update did not install.",
               f"Nothing to do. {_brand.product()} tries again within the hour."),
    "stopped": ("Updates stopped", f"{_brand.product()}'s updater stopped before it could install anything.",
                f"{_brand.product()}'s updater needs a look on its computer. " + ASK),
    "key": ("An update waits for you", "A new release is signed with a new key and waits.",
            f"Someone needs to confirm the new key on {_brand.product()}'s computer before it installs. " + ASK),
    "held": ("An update is on hold", "An update is on hold.",
             "Nothing to do. It installs with the next release."),
    "packages": ("An update needs a package", "An update waits for a Python package that is not installed.",
                 f"Someone needs to install it on {_brand.product()}'s computer with one command. " + ASK),
    "stale": ("Updates are not checked", f"{_brand.product()} has not looked for updates for two days.",
              f"{_brand.product()}'s update timer needs a look on its computer. " + ASK),
}


def src_update(ctx: Ctx) -> list[Condition]:
    try:
        import update_status as us
    except ModuleNotFoundError:
        from preprocessor import update_status as us
    status, detail, fix = us.doctor_row(ctx.live, ctx.private, ctx.ea, ctx.now)
    if status == "PASS" or us.tree_kind(ctx.live) != "layout" or us.misplaced_channel(ctx.private, ctx.ea):
        return []
    st = us.load_status(ctx.private)
    code = ("failed" if (st.get("last_apply") or {}).get("result") == "failed"
            else "stopped" if (st.get("last_error") or {}).get("error")
            else "key" if (st.get("key_change") or {}).get("version")
            else "packages" if (st.get("held_back") or {}).get("packages")
            else "held" if (st.get("held_back") or {}).get("version") else "stale")
    title, line, todo = UPDATE_WORDS[code]
    return [Condition("update", "warn", title, line, todo, "update",
                      f"{detail}\nFix: {fix}" if fix else detail,
                      action={"label": "Show version", "say": "version"})]


# ── ea-bot's own Python environment ──────────────────────────────────

def src_resident_packages(ctx: Ctx) -> list[Condition]:
    """A package in requirements.txt that ea-bot's venv lacks (the names of
    its dist-info folders, read only; nothing runs there). No condition
    when there is no venv or it holds every package."""
    if ctx.resident_home is None:
        return []
    try:
        import claude_cli
    except ModuleNotFoundError:
        from preprocessor import claude_cli
    venv, req = ctx.resident_home / "ea-system" / ".venv", ctx.live / "requirements.txt"
    gone = claude_cli.resident_venv_missing(venv, req)
    if not gone:
        return []
    kind, fix = claude_cli.resident_fix(venv, ctx.live, ctx.private, ctx.ea, now=ctx.now)
    todo = ("It is for whoever set this computer up to decide how to install it. " + ASK
            if kind == "owner" else
            f"Someone needs to install it on {_brand.product()}'s computer with one command. " + ASK)
    return [Condition("resident-packages", "warn", "The assistant needs a package",
                      f"{_brand.product()}'s own Python environment lacks a package, so some of its work can fail.",
                      todo,
                      "resident-packages", f"Missing in the assistant's environment: {', '.join(gone)}.\n"
                      f"Fix: {fix}")]


# ── Google Drive (user-profile.json is resident space: a count only) ─

def src_drive(ctx: Ctx) -> list[Condition]:
    try:
        import resident_io
    except ModuleNotFoundError:
        from preprocessor import resident_io
    try:
        prof = json.loads(resident_io.read_text(ctx.ea / "config" / "user-profile.json") or "{}")
    except ValueError:
        return []
    listed = [str(a).strip().lower() for a in (prof.get("drive_accounts") or [])
              if isinstance(prof, dict) and isinstance(a, str) and a.strip()][:20]
    auth = ctx.ea / "auth"
    missing = [a for a in listed
               if not (auth / f"google_token_{a.replace('@', '_at_').replace('.', '_')}_drive.json").exists()]
    if not missing:
        return []
    return [Condition("drive", "warn", "Google Drive is not connected",
                      f"{_brand.product()} cannot open the Google Drive files your mail links to.",
                      f"Tap Connect, and {_brand.product()} sends you a link to sign in.", "",
                      f"{len(missing)} of the {len(listed)} Drive accounts in user-profile.json "
                      "have no Drive sign-in (docs/SETUP.md, Google Drive).",
                      action={"label": "Connect", "say": "connect Google Drive"})]


# ── the briefing's pre-send check ────────────────────────────────────

REVIEW_TODO = {
    "limit": "Nothing to do. It works again when the plan resets.",
}
REVIEW_TODO_DEFAULT = ("Nothing to do if it works tomorrow. If it keeps failing and someone set "
                       f"{_brand.product()} up for you, ask them.")


def src_review(ctx: Ctx) -> list[Condition]:
    try:
        import briefing_review
    except ModuleNotFoundError:
        from preprocessor import briefing_review
    state = _owner_json(ctx.private / "remote-llm" / briefing_review.STATE)
    today = datetime.fromtimestamp(ctx.now).astimezone().date()
    n, last = briefing_review.failing_days(state, today=today)
    if n < briefing_review.FAIL_DAYS:
        return []
    reason = str((last or {}).get("reason") or "error")
    reason = reason if _NAME_RE.match(reason) else "error"
    return [Condition("review", "warn", "Briefing not checked",
                      f"For {n} days, {_brand.product()} could not check the briefing before it went out.",
                      REVIEW_TODO.get(reason, REVIEW_TODO_DEFAULT), "",
                      f"The pre-send review failed on {n} days in a row; the last reason: {reason}, "
                      f"at {_plain((last or {}).get('at'), 40) or '?'} (remote-llm/{briefing_review.REVIEW_LOG}).")]


# ── scheduled jobs that keep failing ─────────────────────────────────
# The plain name of each job run-agent.sh runs, and of the jobs that
# record themselves (scheduled_runs.py); another job is "a scheduled job".

JOB_NAMES = {
    "morning-briefing": "morning briefing",
    "afternoon-catchup": "afternoon update",
    "weekly-audit": "weekly review",
    "scheduling-check": "check for meeting requests",
    "priority-check": "check for urgent mail",
    "intake-check": "check for new mail that needs you",
    "list-digest": "mailing-list digest",
    "admissions-digest": "admissions digest",
    "nightly-eval": "nightly test of its own answers",
    "release-tests": "weekly release tests",
    "install-check": "install check on the test machine",
}
# The prefix of a job's run logs, where it is not the job's name.
LOG_NAMES = {"nightly-eval": "eval-full"}
# Where a job keeps each run's report, where it is not a run log.
JOB_REPORTS = {"install-check": "Each run's report: install-check/reports/ in the owner's private folder "
                                "(docs/dev/vm-install-check.md, Scheduled run).",
               "release-tests": "Each run's report: release-tests/runs/<run id>.json in the owner's "
                                "private folder (docs/EVAL.md, Release tests)."}
# How a job's line ends, where "so it does not do its work" is not what
# its failure means.
JOB_AFTER = {
    "nightly-eval": "one of its answers is not the one the test expects",
    "release-tests": "some of its answers are worse than the tests allow",
    "install-check": "a step of the clean install did not work",
}
# The light's few words, where "A scheduled job keeps failing" is not what
# a job's record says (a weekly job shows after one failed run; the nightly
# self-test records only a failure it confirmed: tests/evals/nightly.py).
JOB_TITLES = {"release-tests": "Weekly release tests failed", "install-check": "Install check failed",
              "nightly-eval": "Nightly self-test failed"}
# A job whose failure leaves the owner without his day's work is a problem;
# a later update, a weekly review, a digest or the self-tests (a warning for
# whoever maintains Tacitus) is a warning. A job not named is a problem.
JOB_LEVEL = {"afternoon-catchup": "warn", "weekly-audit": "warn", "list-digest": "warn",
             "admissions-digest": "warn", "nightly-eval": "warn", "release-tests": "warn", "install-check": "warn"}
# The owner's switches for the self-tests (tests/evals/eval_gates.py): a
# job switched off there never shows.
EVALS_FILE = "evals.json"
JOB_SWITCHES = {"nightly-eval": "eval_full_enabled", "release-tests": "release_tests_enabled"}


def _evals_on(ctx: Ctx, key: str = "eval_full_enabled") -> bool:
    """A self-test's switch, as tests/evals/eval_gates.py reads it: `key`
    in the owner's evals.json, on when the file or the key is absent, off
    when the file fails the owner checks or does not parse. Off, its record
    never shows: the test does not run there."""
    try:
        doc = _owner_json(ctx.private / EVALS_FILE)
    except Exception:
        return False
    return doc is None or doc.get(key, True) is not False


def src_scheduled(ctx: Ctx) -> list[Condition]:
    """Each scheduled job whose last runs all failed (scheduled_runs.fail_runs:
    three, one for the weekly release tests; the record run-agent.sh and the
    self-tests keep); its next clean run clears it. A self-test shows only
    where its switch is on (_evals_on)."""
    try:
        import scheduled_runs
    except ModuleNotFoundError:
        from preprocessor import scheduled_runs
    doc = _owner_json(ctx.private / scheduled_runs.FILE_NAME) or {}
    out = []
    for job, e in sorted(scheduled_runs.failing(doc).items()):
        if job in JOB_SWITCHES and not _evals_on(ctx, JOB_SWITCHES[job]):
            continue
        n = int(e.get("fails") or 0)
        name = JOB_NAMES.get(job, "")
        what = f"{_brand.assistant()}'s {name}" if name else f"One of {_brand.assistant()}'s scheduled jobs"
        failed = "failed on the last run" if n == 1 else f"failed {n} times in a row"
        # A service that does not answer (Outlook's outage, a limit) asks
        # nothing of the owner, as the breakers' own condition says. A
        # self-test's line is its verdict (a case's name), never an error.
        service = job not in JOB_AFTER and _error_kind(e.get("error")) != "another error"
        # A self-test's record names the case that failed (its `case`).
        case = _plain(e.get("case"), scheduled_runs.CASE_CHARS) if job in JOB_AFTER else ""
        out.append(Condition(
            f"scheduled:{job}", "warn" if service else JOB_LEVEL.get(job, "problem"),
            JOB_TITLES.get(job, "A scheduled job keeps failing"),
            f"{what} {failed}: {JOB_AFTER[job]}." + (f" The case: {case}." if case else "")
            if job in JOB_AFTER else
            f"{what} {failed}, so it does not do its work.",
            "Nothing to do. A service it uses is not answering, and it tries again on its next run."
            if service else
            "It clears by itself once a run works. If it does not, it needs a look on "
            f"{_brand.product()}'s computer. " + ASK, "",
            f"Job {job}: {n} failed run{'' if n == 1 else 's'} in a row since {_iso(_ts(e.get('since')))}; "
            f"the last at {_iso(_ts(e.get('last_run')))}, exit status {int(e.get('rc') or 0)}.\n"
            f"Its last error line: {_plain(e.get('error'), scheduled_runs.ERROR_CHARS) or 'none kept'}\n"
            + JOB_REPORTS.get(job, f"Each run's log: {LOG_NAMES.get(job, job)}-<date>-<time>.log in the "
                                   "owner's log folder."),
            since=_ts(e.get("since"))))
    return out


# ── calendars that cannot be read, working hours not set ─────────────
# The record the owner's preprocess writes (calendar_reads.py). Its
# account names come from the resident's space, so the words name only
# the calendars' kind and count. A sign-in that is gone signs in again
# from the chat: Google's with Connect, Outlook's with Sign in again where
# the Graph gate does not hold it. Working hours are set on the calendar
# itself, so that warning says how.

CALENDAR_KINDS = {"google": "Google", "outlook": "Outlook"}
CALENDAR_REASONS = {"sign-in": "its sign-in is gone or refused", "service": "the calendar service did not answer",
                    "other": "the read failed"}
CALENDAR_FIX = {
    "google": "Sign in again from the chat: connect Google Calendar <account> (google_signin.py), or in a "
              "terminal: python3 preprocessor/google_calendar_client.py --setup, then --test "
              "(docs/SETUP.md, Google OAuth app).",
    "outlook": "Sign in again from the chat: connect Outlook, then Sign in on its card (outlook_signin.py), "
               "or in a terminal: docs/AUTHENTICATION.md, 1. Microsoft Outlook (Graph API).",
}


def _kinds(rows: list[dict]) -> str:
    return " and ".join(CALENDAR_KINDS[k] for k in CALENDAR_KINDS if any(r["kind"] == k for r in rows))


def src_calendars(ctx: Ctx) -> list[Condition]:
    """The calendars the owner's last calendar read could not read: one
    warning for them all, since the oldest; the next good read of an
    account clears it (the calendars on a Mac are a warning of their own:
    no time is offered without them). And, from the same record, an EA-Managed calendar
    that holds no working hours: its own warning, cleared by the next read
    that finds them. And, on a mode that needs the calendar, no EA-Managed
    calendar set up at all: one warning, cleared once it is. Each
    scheduling answer still says so itself."""
    try:
        import calendar_reads
    except ModuleNotFoundError:
        from preprocessor import calendar_reads
    doc = _owner_json(ctx.private / calendar_reads.FILE_NAME) or {}
    rows = calendar_reads.failing(doc)
    out = _unread_calendars([r for r in rows if r["kind"] != "macos"])
    out += [_unread_mac(r) for r in rows if r["kind"] == "macos"]
    wh = calendar_reads.no_working_hours(doc)
    if wh:
        out.append(_no_working_hours(wh))
    nc = calendar_reads.no_ea_calendar(doc)
    if nc and _mode_needs_calendar(ctx):
        out.append(_no_ea_calendar(nc))
    return out


def _mode_needs_calendar(ctx: Ctx) -> bool:
    """Whether the install's mode creates calendar events (the Create
    button: assistant, collaborator). ea-config.json is resident space: the
    mode is the only field read, and an unreadable file reads as no."""
    try:
        import resident_io
        import ea_config
    except ModuleNotFoundError:
        from preprocessor import resident_io, ea_config
    try:
        stored = json.loads(resident_io.read_text(ctx.ea / "config" / "ea-config.json") or "{}")
    except ValueError:
        return False
    if not isinstance(stored, dict):
        return False
    mode, _, _ = ea_config.resolve_profile({"profile": stored.get("profile"),
                                            "profile_version": stored.get("profile_version")})
    return bool(ea_config.PROFILE_FEATURES[mode]["buttons"])


def _no_ea_calendar(nc: dict) -> Condition:
    """No EA-Managed calendar is set up, so the solver has no working hours
    and offers no meeting times. Fixed words, no push."""
    return Condition(
        "ea-calendar", "warn", "No calendar for working hours",
        f"No EA-Managed calendar is set up, so {_brand.product()} offers no meeting times.",
        "Create a calendar named \"EA-Managed\" in Google Calendar, add a repeating event named "
        "\"wh Working Hours\" to it, and record its id. docs/SETUP.md, The EA-Managed calendar, "
        "has the steps. This clears at the next calendar read.", "",
        f"The last calendar read, at {_iso(nc['last'])}, found no EA-Managed calendar in the "
        f"scheduling preferences, and no read since {_iso(nc['since'])} has found one "
        "(calendar-reads.json, preprocessor/calendar_reads.py). Each scheduling answer says that "
        "availability cannot be computed. The doctor reports it as the EA-Managed calendar check.",
        since=nc["since"])


def _unread_calendars(rows: list[dict]) -> list[Condition]:
    if not rows:
        return []
    n, kinds = len(rows), _kinds(rows)
    line = (f"{_brand.product()} cannot read your {kinds} calendar, so the times it offers may clash "
            "with meetings on it." if n == 1 else
            f"{_brand.product()} cannot read {n} of your {kinds} calendars, so the times it offers may "
            "clash with meetings on them.")
    signed_out = [r for r in rows if r["reason"] == "sign-in"]
    # A Google calendar signs in again from the chat (google_signin.py):
    # Connect sends the words that ask for the link. Outlook does too
    # (outlook_signin.py), except where an older Graph gate holds its sign-in;
    # one button per condition, Google's first.
    google_out = any(r["kind"] == "google" for r in signed_out)
    outlook_out = [r for r in signed_out if r["kind"] == "outlook"]
    outlook_chat = bool(outlook_out) and _outlook_from_chat()
    action = ({"label": "Connect", "say": "connect Google Calendar"} if google_out
              else dict(OUTLOOK_CHAT_ACTION) if outlook_chat else None)
    if google_out:
        todo = f"Tap Connect, and {_brand.product()} sends you a link to sign in to Google again."
        if outlook_chat:
            todo += " To sign in to Outlook again too, say connect Outlook."
        elif outlook_out:
            todo += (f" {_brand.product()} also needs you to sign in to Outlook again on its "
                     "computer. " + ASK)
    elif outlook_chat:
        todo = OUTLOOK_CHAT_TODO
    elif signed_out:
        todo = f"{_brand.product()} needs you to sign in to {_kinds(signed_out)} again on its computer. " + ASK
    elif all(r["reason"] == "service" for r in rows):
        todo = f"Nothing to do. {_brand.product()} tries again on its next calendar read, and this clears then."
    else:
        todo = NEEDS_A_LOOK
    detail = "\n".join(
        [f"The last calendar read, at {_iso(max(r['last'] for r in rows))}, could not read "
         f"{n} calendar{'' if n == 1 else 's'} (calendar-reads.json, preprocessor/calendar_reads.py):"]
        + [f"{CALENDAR_KINDS[r['kind']]} calendar: not read since {_iso(r['since'])}; "
           f"{CALENDAR_REASONS[r['reason']]}." for r in rows]
        + [CALENDAR_FIX[k] for k in CALENDAR_KINDS if any(r["kind"] == k for r in signed_out)])
    return [Condition("calendars", "warn", "A calendar cannot be read", line, todo, "", detail,
                      since=rows[0]["since"], action=action)]


def _unread_mac(r: dict) -> Condition:
    """The calendars on the Mac were not read (native_accounts), so no
    meeting time is offered."""
    slow = r["reason"] == "service"
    return Condition(
        "mac-calendar", "warn", "The Mac's calendars cannot be read",
        f"{_brand.product()} cannot read the calendars on your Mac, so it offers no meeting times.",
        "Check that the Mac is awake and that you are logged in. This clears at the next calendar read."
        if slow else
        "On the Mac, open System Settings, Privacy & Security, Calendars, and give "
        f"{_brand.product()} full access. If it has full access, {NEEDS_A_LOOK}", "",
        f"The last calendar read, at {_iso(r['last'])}, could not read the calendars on this Mac "
        f"(calendar-reads.json, preprocessor/calendar_reads.py): not read since {_iso(r['since'])}; "
        + ("the app did not answer in time" if slow else CALENDAR_REASONS["other"])
        + ". The doctor's native accounts rows say which part fails "
        "(docs/macos-native-accounts.md, Read the calendars on this Mac).",
        since=r["since"])


def _no_working_hours(wh: dict) -> Condition:
    """The EA-Managed calendar was read and holds no working hours, so the
    solver offers no time at all. Fixed words: the calendar's name comes
    from the resident's space."""
    return Condition(
        "working-hours", "warn", "Working hours are not set",
        f"Your EA-Managed calendar has no working hours, so {_brand.product()} offers no meeting times.",
        "Add your working hours to the EA-Managed calendar in Google Calendar: a repeating event "
        "named \"wh Working Hours\", for example Monday to Friday, 9:00 to 17:00. This clears at "
        "the next calendar read.", "",
        f"The last read of the EA-Managed calendar, at {_iso(wh['last'])}, found no working-hours "
        f"(wh) event in the days it reads ahead, and no read since {_iso(wh['since'])} has found one "
        "(calendar-reads.json, preprocessor/calendar_reads.py). Each scheduling answer says that "
        "availability cannot be computed. How to set them: docs/SCHEDULING.md, Change working hours.",
        since=wh["since"])


# ── the level the owner's PDF reads used ─────────────────────────────

PDF_CHECK = ("Run python3 preprocessor/pdf_child.py --check on the computer; docs/security-model.md, "
             "Mail attachments, says what each level protects.")


def src_pdf(ctx: Ctx) -> list[Condition]:
    """The level the owner's last PDF read used (pdf_child.record, an
    owner file): nothing for the sandbox or no record; a warning for the
    separated fallback and for no read at all. Checked fields only."""
    try:
        import pdf_child
    except ModuleNotFoundError:
        from preprocessor import pdf_child
    rec = pdf_child.recorded(_owner_json(ctx.private / pdf_child.RECORD))
    if rec is None or rec["level"] == pdf_child.SANDBOXED:
        return []
    detail = (f"Level: {rec['level']} ({rec['how']}) since {_iso(rec['since'])}; last read "
              f"{_iso(rec['last'])} (pdf-reader.json, preprocessor/pdf_child.py).\n")
    if rec["level"] == pdf_child.SEPARATED:
        return [Condition(
            "pdf", "warn", "PDFs read with less protection",
            f"{_brand.product()} reads the PDFs in your mail with a separate, limited program, because "
            "this computer has no sandbox for them.",
            f"Nothing to do now. For the full protection, {_brand.product()}'s computer needs a newer "
            "system. " + ASK, "pdf",
            detail + "Fix: a Linux kernel with Landlock (5.13 or later, landlock in the lsm list) and "
            "seccomp, or sandbox-exec on macOS. " + PDF_CHECK, since=rec["since"])]
    return [Condition(
        "pdf", "warn", "PDFs in mail are not read",
        f"{_brand.product()} skips the text of the PDFs in your mail, because this computer can neither "
        "sandbox nor separately read them.",
        f"Someone needs to install a PDF reader on {_brand.product()}'s computer. " + ASK, "pdf",
        detail + "Fix: install poppler-utils (pdftotext), or run on a Linux kernel with Landlock and "
        "seccomp. " + PDF_CHECK, since=rec["since"])]


# ── the resident's network policy on macOS ──────────────────────────

def src_netpolicy(ctx: Ctx, system: str | None = None, state=None) -> list[Condition]:
    """macOS, where the policy is installed: what its loader found at its
    last run, a minute old at most (resident_netpolicy.pf_state). A warning
    when the policy is not in effect (pf off, the anchor not evaluated, lo0
    skipped, an earlier pass quick, a connect from the assistant that got
    through), when the loader runs on its fallback, or when it stopped."""
    import platform
    try:
        import resident_netpolicy as NP
    except ModuleNotFoundError:
        from preprocessor import resident_netpolicy as NP
    if (system or platform.system()) != "Darwin" or not Path(NP.PF_RULES_FILE).exists():
        return []
    state = state if state is not None else NP.pf_state()
    if not state.get("problem"):
        return []
    return [Condition(
        "netpolicy", "warn", "The assistant's network limit is not in effect",
        f"{_brand.product()}'s account may reach this Mac's own services and your local network: "
        f"{state['problem']}.",
        "Run sudo bash deploy/enable-resident-netpolicy.sh --status on the computer. " + ASK, "netpolicy",
        f"{NP.PF_STATE_FILE}: {state.get('why') or state['problem']} (deploy/macos/resident-netpolicy-load.sh, "
        "docs/security-model.md).")]


# ── the web chat's Tailscale sign-in ───────────────────────────────

def src_signin(ctx: Ctx, posture=None) -> list[Condition]:
    """The running web chat's Tailscale sign-in (tailnet_source.posture,
    which the chat publishes while it serves): a warning while it runs over
    loopback TCP, the weaker mode, or is off for this Tailscale, each with
    its fix; nothing when tailscale serve reaches the chat on its Unix
    socket, or no web chat runs here."""
    if posture is None:
        mod = sys.modules.get("botcore.chat.tailnet_source")
        posture = mod.current_posture(owner=ctx.store) if mod is not None else None
    if not posture or posture[0] not in ("warn", "problem"):
        return []
    level, detail, fix = posture
    if level == "problem":
        return [Condition(
            "signin", "problem", "Phone sign-in changes soon",
            f"The sign-in from your phone keeps working only until the day the steps name; then each "
            f"new browser asks for the sign-in code.",
            f"Someone at {_brand.product()}'s computer needs to do one of two short steps before then. "
            + ASK, "signin", f"{detail}. Steps: {fix} (botcore/botcore/chat/tailnet_source.py, "
            "docs/security-model.md, Web chat).", push=True)]
    if "pairing token only" in detail or "every browser pairs" in detail:
        title = "Phones sign in with the code only"
        line = (f"{_brand.product()} does not take the sign-in from your phone on this computer now, "
                "so each new browser enters the sign-in code once.")
    else:
        title = "Phone sign-in uses the weaker way"
        line = (f"{_brand.product()} takes the sign-in from your phone through a way that is safe "
                "only while this computer stays as it is now; a safer way is one short step.")
    return [Condition(
        "signin", "warn", title, line,
        f"Someone at {_brand.product()}'s computer can switch to the safer way. " + ASK, "signin",
        f"{detail}." + (f" Steps: {fix}" if fix else "") +
        " (botcore/botcore/chat/tailnet_source.py, docs/security-model.md, Web chat).")]


def src_pause(ctx: Ctx) -> list[Condition]:
    """The pause that cannot be read, in the words of the one answer every
    scheduled run takes. The light asks for itself: a run that does not
    start leaves no record, and an install may schedule no sentinel. A
    pause that was set is no problem."""
    try:
        import ea_config
    except ModuleNotFoundError:
        from preprocessor import ea_config
    state, line = ea_config.scheduled_pause()
    if state != "unreadable":
        return []
    return [Condition(
        "pause", "problem", SENTINEL_TITLES["pause_readable"],
        f"{_brand.product()} cannot tell whether you paused it, so it does no scheduled work "
        "and answers no messages.",
        f"One of {_brand.product()}'s settings files needs a repair on its computer. " + ASK,
        "", _plain(line, DETAIL_CHARS), push=True)]


def src_accounts(ctx: Ctx) -> list[Condition]:
    """The owner's record of which mail and calendar are read
    (accounts.owner_choice), there and not readable: every read of mail and
    of the main calendar stops, and each stopped job says so only in its own
    log. The light asks for itself, as src_pause does."""
    try:
        import accounts
    except ModuleNotFoundError:
        from preprocessor import accounts
    _doc, err = accounts.owner_choice()
    if not err:
        return []
    return [Condition(
        "accounts", "problem", "Mail and calendar are not read",
        f"{_brand.product()} cannot read the file that says which mail and calendar are yours, so it reads "
        "neither.",
        f"{_brand.product()}'s setup needs to be run again on its computer. " + ASK,
        "", _plain(err, DETAIL_CHARS), push=True)]


def src_privacy(ctx: Ctx) -> list[Condition]:
    """The owner's privacy rules or keep list, there and not readable, or
    held for a model of his own that cannot be used (privacy_rules.notice,
    which quotes nothing of them): mail is then held
    back, by the mail gate or, with the gate off, by the lanes that apply
    the rules on their own, so answers get short with no other word of why.
    Nothing when no mail is held back. The light asks for itself, as
    src_pause does."""
    try:
        import privacy_rules
    except ModuleNotFoundError:
        from preprocessor import privacy_rules
    line, todo = privacy_rules.notice()
    if not line:
        return []
    return [Condition(
        "privacy", "problem", SENTINEL_TITLES["privacy_readable"], line,
        f"One of {_brand.product()}'s settings files needs a repair on its computer. " + ASK,
        "", _plain(todo, DETAIL_CHARS), push=True)]


SOURCES: list[tuple[str, Callable[[Ctx], list[Condition]]]] = [
    ("sentinel", src_sentinel), ("breakers", src_breakers), ("boundary", src_boundary),
    ("plugins", src_plugins), ("notices", src_notices), ("usage", src_usage),
    ("local", src_local), ("relay", src_relay), ("update", src_update), ("resident-packages", src_resident_packages),
    ("drive", src_drive),
    ("review", src_review), ("scheduled", src_scheduled), ("calendars", src_calendars),
    ("pdf", src_pdf), ("netpolicy", src_netpolicy), ("signin", src_signin),
    ("pause", src_pause), ("accounts", src_accounts), ("privacy", src_privacy),
]


def conditions(ctx: Ctx, sources=None) -> list[Condition]:
    """Every source's conditions. A source that fails adds one warning in
    fixed words, with the kind of error and no text of it."""
    out = []
    for name, fn in sources or SOURCES:
        try:
            out.extend(fn(ctx))
        except Exception as e:
            out.append(Condition(f"source:{name}", "warn", "A check could not run",
                                 f"{_brand.product()} could not read one of its own checks.",
                                 NEEDS_A_LOOK, "",
                                 f"The {name} source failed: {type(e).__name__}."))
    return out


def worst(conds) -> str:
    level = "ok"
    for c in conds:
        lv = c.level if isinstance(c, Condition) else c.get("level")
        if RANK.get(lv, 0) > RANK[level]:
            level = lv
    return level


def overall_line(conds: list) -> str:
    if not conds:
        return "All good"
    if len(conds) == 1:
        c = conds[0]
        return c.title if isinstance(c, Condition) else c["title"]
    return f"{len(conds)} things need a look"


# ── the drill-down's log lines ───────────────────────────────────────

def _tail(path: Path) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - LOG_READ_BYTES))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = text.splitlines()
    return lines[1:] if size > LOG_READ_BYTES else lines


def _bounded(rows: list[tuple[float | None, str]], since: float | None, now: float) -> list[str]:
    """The newest LOG_LINES rows in [since - LOG_WINDOW_S, now], each cut and
    redacted, LOG_TOTAL_CHARS in all."""
    lo = (since or now) - LOG_WINDOW_S
    kept = [t for at, t in rows if at is None or lo <= at <= now + 60][-LOG_LINES:]
    out, total = [], 0
    for text in reversed(kept):
        line = log_redact.redact(_PRINTABLE_RE.sub("?", text))[:LOG_LINE_CHARS]
        if total + len(line) > LOG_TOTAL_CHARS:
            break
        out.append(line)
        total += len(line)
    return out[::-1]


_SENTINEL_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (PROBLEM ([a-z_]+): .*|all checks ok)$")
_GRAPH_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ graph_client\[\d+\] [A-Z]+ "
                         r"(Graph API (?:HTTP \d{3}|timeout)\b[^\n]{0,120})$")
_MEDIATOR_LINE = re.compile(r"^(\d{9,11}) ([\w-]{1,40}) ([\w-]{1,40}) (rc=[1-9]\d{0,3}|[A-Z][A-Z-]{2,30})$")
_UPDATE_LINE = re.compile(r"^\[update\] ")


def log_lines(ctx: Ctx, c: Condition) -> tuple[list[str], str]:
    """(lines, the log they come from) for a condition's component: only
    owner logs that hold no mail, only lines of a known shape, bounded and
    redacted. Logs that can hold mail (the ledger sync, the tagger, the
    bot's own log) are never read here."""
    comp, since = c.component, c.since
    if comp == "sentinel":
        check = c.id.partition(":")[2]
        rows = []
        for ln in _tail(ctx.logs / "sentinel.log"):
            m = _SENTINEL_LINE.match(ln)
            if m and (m.group(3) == check if check else True):
                rows.append((_ts(m.group(1)), ln))
        return _bounded(rows, since, ctx.now), "sentinel.log"
    if comp == "graph":
        rows = [(_ts(m.group(1).replace(" ", "T")), f"{m.group(1)} {m.group(2)}")
                for m in map(_GRAPH_LINE.match, _tail(ctx.logs / "graph-client.log")) if m]
        return _bounded(rows, since, ctx.now), "graph-client.log"
    if comp == "mediator":
        rows = [(float(m.group(1)), f"{_iso(float(m.group(1)))} {m.group(2)} {m.group(3)} {m.group(4)}")
                for m in map(_MEDIATOR_LINE.match, _tail(ctx.logs / "mail-mediator.log")) if m]
        return _bounded(rows, since, ctx.now), "mail-mediator.log"
    if comp == "boundary":
        lines = _tail(ctx.logs / "boundary-audit.log")
        start = max((i for i, ln in enumerate(lines) if ln.startswith("STATUS ")), default=-1)
        rows = [(None, ln) for ln in lines[start + 1:] if re.match(r"^(warn|FAIL)\s", ln)]
        return _bounded(rows, None, ctx.now), "boundary-audit.log"
    if comp == "update":
        rows = [(None, ln) for ln in _tail(ctx.logs / "update.log") if _UPDATE_LINE.match(ln)]
        return _bounded(rows, None, ctx.now), "update.log"
    if comp == "local":
        rows = []
        for ln in _tail(ctx.private / "remote-llm" / "calls.jsonl"):
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("ok") is not False:
                continue
            kind = _plain(str(rec.get("error") or "error").split(":", 1)[0], 60)
            cls = rec.get("class") if rec.get("class") in ("loading", "down", "error") else ""
            rows.append((_ts(rec.get("ts")), f"{_plain(rec.get('ts'), 40)} {_plain(rec.get('purpose'), 40)} "
                                             f"failed{f' ({cls})' if cls else ''}: {kind}"))
        return _bounded(rows, since, ctx.now), "the local model's call log"
    return [], ""


# ── the light: memory, summary, pushes ───────────────────────────────

class Light:
    """The status light the web front end serves (WebFrontend.light): its
    summary, a condition's details, marking a notice read, and the tick.
    `push_on` says whether a red condition may push (the web chat runs
    alone: in shadow mode the primary's health channel has the alert)."""

    def __init__(self, fe, *, ctx: Callable[[], Ctx] | None = None,
                 push_on: Callable[[], bool] | None = None,
                 clock: Callable[[], float] = time.time, sources=None) -> None:
        self.fe = fe
        self._ctx = ctx or (lambda: Ctx.live_ctx(store=fe.store, relay=getattr(fe, "relay", None)))
        self.push_on = push_on or (lambda: True)
        self.clock = clock
        self.sources = sources
        self._cache: tuple[float, dict, list[Condition]] | None = None

    def _context(self) -> Ctx:
        ctx = self._ctx()
        ctx.now = self.clock()
        return ctx

    def refresh(self) -> tuple[dict, list[Condition]]:
        """Read every source, update the memory and give (summary, the
        conditions shown)."""
        ctx = self._context()
        now = ctx.now
        found = conditions(ctx, self.sources)
        store = self.fe.store
        mem = store.light_memory()
        seen = mem.get("seen") if isinstance(mem.get("seen"), dict) else {}
        active = mem.get("active") if isinstance(mem.get("active"), dict) else {}
        cleared = [c for c in (mem.get("cleared") or []) if isinstance(c, dict)]
        pushed = mem.get("pushed") if isinstance(mem.get("pushed"), dict) else {}
        shown, new_seen = [], {}
        for c in found:
            first = float(seen.get(c.id) or now)
            new_seen[c.id] = first
            if c.grace_s and now - first < c.grace_s:
                continue
            if c.since is None:
                c.since = float((active.get(c.id) or {}).get("since") or first)
            shown.append(c)
        new_active = {}
        for c in shown:
            rec = dict(active.get(c.id) or {})
            rec.update(level=c.level, title=c.title, line=c.line, since=c.since,
                       notice=c.notice is not None)
            new_active[c.id] = rec
        history = self._history(mem, shown, ctx)
        mem.pop("cleared", None)  # the day's list from before the history, folded into it
        mem.update(seen=new_seen, active=new_active, history=history, pushed={
            k: v for k, v in pushed.items() if isinstance(v, (int, float)) and now - v < PUSH_AGAIN_S})
        self._mem = mem
        # The worst first; within a level, a notice the owner must read on top.
        shown.sort(key=lambda c: (-RANK[c.level], c.notice is None, c.since or now))
        summary = {"level": worst(shown), "line": overall_line(shown),
                   "conditions": [c.public() for c in shown],
                   "history": [_public_entry(e) for e in history],
                   "news": self._news(history, now),
                   "as_of": now}
        self._cache = (now, summary, shown)
        return summary, shown

    def _read_notice(self, cid: str) -> bool:
        if not cid.startswith("notice:"):
            return False
        try:
            row = self.fe.store.light_notice(int(cid.partition(":")[2]))
        except Exception:
            return False
        return bool(row and row.get("read_at"))

    def _history(self, mem: dict, shown: list[Condition], ctx: Ctx) -> list[dict]:
        """The history after this look: each condition shown has its open
        entry (a new one, or the one it left within REOPEN_S, or the one it
        changed in), each open entry not shown ends, the sentinel's own
        recoveries and the reports posted since the last look are added,
        and what is past HISTORY_KEEP_S or HISTORY_MAX goes."""
        now = ctx.now
        history = [e for e in (mem.get("history") or []) if isinstance(e, dict) and e.get("key")]
        if "history" not in mem:  # a memory from before the history: its day of cleared rows
            history = [{**c, "key": f"{c.get('id')}@{int(float(c.get('since') or c.get('until') or now))}",
                        "changes": []} for c in mem.get("cleared") or [] if isinstance(c, dict) and c.get("id")]
        ids = {c.id for c in shown}
        for e in history:
            if e.get("until") is None and e["id"] not in ids:
                read = (e.get("notice") is not None and e["id"] not in (ctx.settled or ())
                        and self._read_notice(e["id"]))
                e.update(until=now, how="read" if read else "fixed")
        for cid, w in (ctx.settled or {}).items():  # settled at the first look that saw it: one closed entry
            if not any(e["id"] == cid for e in history):
                history.append({"key": f"{cid}@{int(w['since'])}", "id": cid, "since": w["since"], "until": now,
                                "how": "fixed", "changes": [], "component": "", "notice": w["notice"],
                                "level": w["level"], "title": w["title"], "line": w["line"]})
        for c in shown:
            e = next((x for x in history if x["id"] == c.id and x.get("until") is None), None)
            if e is None:
                e = next((x for x in history if x["id"] == c.id and x.get("how") == "fixed"
                          and now - float(x.get("until") or 0) <= REOPEN_S), None)
                if e is not None:
                    _change(e, now, "back", c, cleared=float(e["until"]))
                    e.update(until=None, how="")
            if e is None:
                e = {"key": f"{c.id}@{int(c.since or now)}", "id": c.id, "since": c.since or now,
                     "until": None, "how": "", "changes": [], "component": c.component, "notice": c.notice}
                history.append(e)
            elif (e.get("level"), e.get("title")) != (c.level, c.title) and e.get("level"):
                _change(e, now, "changed", c)
            e.update(level=c.level, title=c.title, line=c.line)
        for r in sentinel_cleared(ctx):
            if not any(x["id"] == r["id"] and float(x.get("since") or 0) <= r["until"] + 900
                       and (x.get("until") is None or float(x["until"]) >= float(r.get("since") or r["until"]) - 900)
                       for x in history):
                history.append({**r, "key": f"{r['id']}@{int(r.get('since') or r['until'])}", "changes": []})
        history += self._events(mem)
        history = [e for e in history if e.get("until") is None or now - float(e["until"]) <= HISTORY_KEEP_S]
        history.sort(key=lambda e: -float(now if e.get("until") is None else e["until"]))
        ended = [e for e in history if e.get("until") is not None]
        drop = {id(e) for e in ended[max(0, HISTORY_MAX - (len(history) - len(ended))):]}
        return [e for e in history if id(e) not in drop]

    def _events(self, mem: dict) -> list[dict]:
        """The reports posters handed the light since the last look
        (chat_notify, an event kind), each an entry that starts and ends at
        its time; `event_seq` remembers the last one taken."""
        try:
            rows = self.fe.store.light_events_since(int(mem.get("event_seq") or 0))
        except Exception:
            return []
        out = []
        for r in rows:
            mem["event_seq"] = max(int(mem.get("event_seq") or 0), int(r["id"]))
            level, title, line = _event_words(str(r["kind"])[len("event:"):])
            at = float(r["at"])
            out.append({"key": f"event:{int(r['id'])}", "id": f"event:{int(r['id'])}", "level": level,
                        "title": title, "line": line, "since": at, "until": at, "how": "event",
                        "changes": [], "notice": int(r["id"])})
        return out

    def _news(self, history: list[dict], now: float) -> int:
        """The entries that ended since the owner last opened the sheet,
        save the notices he read himself: the light's quiet mark. A store
        with no mark yet takes now, so an update brings no mark."""
        store = self.fe.store
        try:
            opened = store.light_opened()
            if opened is None:
                store.light_open(now)
                opened = now
        except Exception:
            return 0
        return sum(1 for e in history if e.get("until") is not None and e.get("how") != "read"
                   and float(e["until"]) > opened)

    def _save(self) -> None:
        self.fe.store.set_light_memory(self._mem)

    @staticmethod
    def signature(summary: dict) -> str:
        key = [summary["level"], [(c["id"], c["level"], c["title"], c["line"], c["todo"],
                                   c.get("todo_away", "")) for c in summary["conditions"]],
               [(e["key"], e.get("until"), e["level"], len(e.get("changes") or [])) for e in summary["history"]],
               summary.get("news")]
        return hashlib.sha256(json.dumps(key, sort_keys=True, default=str).encode()).hexdigest()[:16]

    def tick(self) -> dict:
        """One look: the memory saved, the tick's mark, a `light` event when
        the summary changed, one push for what newly turned red, and the
        notification cleared once everything that pushed has cleared."""
        summary, shown = self.refresh()
        mem, now = self._mem, summary["as_of"]
        sig = self.signature(summary)
        if sig != mem.get("sig"):
            mem["sig"] = sig
            self.fe.light_changed(summary)
        self._push(shown, mem, now)
        self._save()
        self.fe.store.light_mark()
        # The system's own notices in the chat that nothing is left to do
        # about stop counting as unread (system_notices; at most once in
        # SETTLE_EVERY_S, never raises).
        _notices().tick(self.fe.store, now=now)
        return summary

    def _push(self, shown: list[Condition], mem: dict, now: float) -> None:
        pushed = mem.setdefault("pushed", {})
        due = [c for c in shown if c.push and c.level == "problem" and not mem["active"][c.id].get("pushed")
               and now - float(pushed.get(c.id) or 0) >= PUSH_AGAIN_S]
        if due and self.push_on():
            body = due[0].line if len(due) == 1 else f"{len(due)} things need a look."
            url = f"{self.fe.app_url()}#/status"
            try:
                self.fe.notify(_brand.product(), body, url, "status", urgency="high", dedupe=True)
            except Exception:
                pass
            for c in due:
                mem["active"][c.id]["pushed"] = now
                pushed[c.id] = now
            mem["push_open"] = True
        if mem.get("push_open") and not any(r.get("pushed") for r in mem["active"].values()):
            mem["push_open"] = False
            try:
                self.fe.light_clear()
            except Exception:
                pass

    def summary(self) -> dict:
        if self._cache and self.clock() - self._cache[0] < SUMMARY_FRESH_S:
            return self._cache[1]
        return self.tick()

    def _current(self, cid: str) -> Condition | None:
        if not self._cache or self.clock() - self._cache[0] >= SUMMARY_FRESH_S:
            self.tick()
        return next((c for c in self._cache[2] if c.id == cid), None) if self._cache else None

    def details(self, cid: str) -> dict | None:
        """A condition's technical detail and its log lines (redacted,
        bounded), for the owner's own web chat, by a condition's id or a
        history entry's key; None for neither."""
        c = self._current(cid)
        if c is None:
            return self._entry_details(cid)
        lines, source = log_lines(self._context(), c)
        return {"id": c.id, "detail": log_redact.redact(c.detail)[:DETAIL_CHARS],
                "log": lines, "log_from": source}

    def _entry_details(self, key: str) -> dict | None:
        """A history entry's details: a report's or a notice's own text, or
        a past condition's words, times and its part's log lines from its
        start to its end."""
        e = next((x for x in (self.fe.store.light_memory().get("history") or [])
                  if isinstance(x, dict) and x.get("key") == key), None)
        if e is None:
            return None
        if e.get("notice") is not None:
            row = self.fe.store.light_notice(int(e["notice"])) or {}
            return {"id": key, "detail": log_redact.redact(str(row.get("text") or ""))[:DETAIL_CHARS],
                    "log": [], "log_from": ""}
        ctx = self._context()
        if e.get("until") is not None:
            ctx.now = float(e["until"])
        past = Condition(str(e["id"]), str(e.get("level") or "warn"), str(e.get("title") or ""),
                         str(e.get("line") or ""), component=str(e.get("component") or ""),
                         since=float(e.get("since") or ctx.now))
        lines, source = log_lines(ctx, past)
        return {"id": key, "detail": f"{past.title}: {past.line}\nFrom {_iso(past.since)} to "
                                     f"{_iso(e.get('until')) if e.get('until') else 'now'}.",
                "log": lines, "log_from": source}

    def mark_read(self, cid: str) -> dict | None:
        """The owner read a notice: it ends in the history as read; the new
        summary. None for an id that is no notice shown."""
        c = self._current(cid)
        if c is None or c.notice is None:
            return None
        self.fe.store.light_notice_read(c.notice, self.clock())
        self._cache = None
        return self.tick()

    def mark_seen(self) -> dict:
        """The owner opened the sheet: the quiet mark goes; the new summary."""
        self.fe.store.light_open(self.clock())
        self._cache = None
        return self.tick()


def _change(entry: dict, at: float, what: str, c: Condition, cleared: float | None = None) -> None:
    """A change in an entry: it came back (`back`, with `cleared`, when it
    had cleared, so the app can tell the entry in order: cleared at one
    time, back at the next) or its level or words changed (`changed`), the
    last CHANGES_MAX kept."""
    row = {"at": at, "what": what, "level": c.level, "title": c.title}
    if cleared is not None:
        row["cleared"] = cleared
    entry["changes"] = [*(entry.get("changes") or []), row][-CHANGES_MAX:]


def _public_entry(e: dict) -> dict:
    """An entry as the app reads it: its words, times, how it ended and its
    changes; `details` when there is more to read (a report's text, a
    notice's, or a part's log lines)."""
    out = {k: e.get(k) for k in ("key", "id", "level", "title", "line", "since", "until", "how")}
    out["changes"] = [dict(x) for x in e.get("changes") or []]
    if e.get("notice") is not None or e.get("component"):
        out["details"] = True
    return out
