#!/usr/bin/env python3
"""
User preference rules: the EA's personalization layer.

The judgment that makes the EA *this* user's assistant (what to surface,
what to skip, who they are eligible for, how high the bar sits) lives in
one user-owned file, `~/.ea/config/preferences.json`: scoped rules in the
user's own words, injected into every prompt whose skill declares a
matching scope. A correction is `preferences.py add`, which the resident
can run from a Slack message, never a skill edit.

Rule shape:
    {"id": "standing-baas-not-opportunities",
     "kind": "avoid",                         # instruction | prefer | avoid | fact
     "scopes": ["funding", "newsletters"],    # see SCOPES below; "*" = everywhere
     "text": "Standing or office-wide BAAs are not opportunities; skip them.",
     "quote": "That office BAA is like the others, just noise - not actually an opportunity.",
     "date": "2026-09-01", "source": "chat", "status": "active"}

Calibration rows record how a run landed and what the user said, so the
bar moves with feedback:
    {"date": "2026-09-01", "scope": "newsletters:robotics-worldwide",
     "note": "1 of 17 posted (Foggy Docks); the user confirmed that was the right one."}

Scope matching: a rule scoped `newsletters` applies to a request for
`newsletters` and to `newsletters:rio-bulletin`; a rule scoped
`newsletters:rio-bulletin` applies only to that list; `*` applies to every
request. Skills declare what they consume in an HTML comment within their
first lines: `<!-- scopes: briefing, mail-triage -->` (`none` for a skill
that gets its rules another way). Plugins declare `"scopes": [...]` in
plugin.json.

Lanes that inject: run-agent.sh and run-plugin.sh append `render` output
to the skill text; ea-chat-bot.py appends it to the skill blurb of a
dispatch. Everything reads the file; only `add`, `calibrate`, `retire`,
`set-setting` and `reset-setting` write it, under a lock, in place, so
both the owner and the ea-bot user can write without the config directory
being group-writable.

Provenance: each rule and setting says who wrote it. `owner` when the
owner's own process wrote it (his shell, the bot); `assistant` when a
resident process did (a chat turn, a scheduled run, the replay of a
sandboxed turn's writes), whatever words it quotes: a resident's claim of
his words is not his word. `learned` when code wrote a setting from the
work record. This file is resident space, so its stamp is for display:
what counts is the owner's own record (owner_rules.py, owner-private).
His process records what it writes at once; a rule or a value a chat
turn writes on his quoted words is saved as the assistant's and staged,
and after the turn the bot raises it to his when the quote is his own
words in the message he typed and names what it changes. A Codex turn's
sandbox holds no config folder, so its write waits in STAGED_FILE; the
replay after the turn (apply_staged) makes the write and stages the
check for the turn that wrote it, as the write itself does in a Claude
turn. Only his rule
closes an item (`ledger.py close --user-rule`), and in an owner process
setting() calls a value his only on that record. A rule from before the
record keeps the standing it had (owner_rules.seed).

Typed settings: values code reads (`setting(key, default)`), beside the
rules, in the store's `settings` block: {key: {"value", "provenance",
"quote", "date", "source", "evidence"}}. Only the keys in SETTINGS exist;
the code default stays in the module that reads it, and a stored value
replaces it. No setting names a policy (keep levels, tiers, gate switches:
is_policy_key), so a preference can never stand in for one. A learned
value never replaces one the owner or the assistant set.

Usage:
    preferences.py render --skill skills/morning-briefing.md [--skill ...]
    preferences.py render --scope newsletters --scope funding
    preferences.py list [--scope S ...] [--all] [--json]
    preferences.py add --kind avoid --scope funding --text "..." \
        [--quote "..."] [--date YYYY-MM-DD] [--source chat|edit|migration] [--id ID]
    preferences.py add --kind instruction --scope privacy --text "<a plain sentence>" \
        --quote "<the user's words>" --match person:<address> --level summary
        (privacy rules: privacy_rules.py; --match person:<address>,
        name:<first and last name>, domain:<domain>, topic or engaged;
        --level local, facts, summary or full)
    preferences.py calibrate --scope newsletters:rio-bulletin --note "..." [--date D]
    preferences.py retire --id ID [--note "..."] [--quote "<the user's words>"]
    preferences.py show --id ID
    preferences.py settings [--json]
    preferences.py set-setting --key KEY --value VALUE --quote "<the user's words>"
    preferences.py reset-setting --key KEY

Privacy rules (scope `privacy`) are a policy, not a preference: they live in
the owner-private store (privacy_rules.py), never in this file. In the
owner's own process `add` and `retire` change that store at once. In any
other process (a chat turn, a scheduled run, a plugin) they check the rule
and stage it (owner_staged.py): the bot applies it after the turn only when
--quote holds the user's own words from that turn's message, so `retire` of
a privacy rule needs --quote too. `list`, `show` and `digest` show the
privacy rules from that store (the owner's copy outside an owner process).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, NamedTuple

try:
    import owner_trust as _owner_trust
    import resident_io as _resident_io
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import resident_io as _resident_io

EA_DIR = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
PREFS_FILE = EA_DIR / "config" / "preferences.json"
# A write the sandbox refused (a Codex turn: the config folder is not among
# its writable roots) waits here; `apply-staged` replays it after the turn,
# outside the sandbox, when the words it quotes are the user's.
STAGED_FILE = EA_DIR / "state" / "preferences-staged.jsonl"
REFUSED_FILE = EA_DIR / "state" / "preferences-staged-refused.jsonl"
# Several turns can stage at once (two threads or rooms on Codex): each
# line carries its turn's run id, and a replay takes only its own turn's
# lines. A line no replay of its turn took within this many seconds is
# dropped and logged (the age the owner-side staging uses).
STAGED_STALE_S = 3600
# A tier promotion and a privacy rule are not among them: the owner's
# process applies those (owner_staged.py), never this replay, which runs as
# the resident.
STAGED_VERBS = {"preferences": ("add", "calibrate", "retire", "set-setting", "reset-setting"),
                "onboarding": ("answer", "skip", "stop"),
                "site_tools": ("pull", "commit", "revert"),
                "doc_review": ("open", "update", "reply", "resolve")}
_APPLYING = False
# The chat turn whose staged write the replay runs now, when that turn is
# the replay's own (apply_staged); '' otherwise.
_REPLAY_RUN = ""

KINDS = ("instruction", "prefer", "avoid", "fact")
# Where a rule came from: the chat (any frontend), a hand edit, or the
# migration. "slack" is the old spelling of "chat" and is folded into it.
SOURCES = ("chat", "edit", "migration", "slack")
_SOURCE_ALIASES = {"slack": "chat"}


def source_label(source: str | None) -> str:
    """The source as a message names it."""
    s = str(source or "edit")
    return _SOURCE_ALIASES.get(s, s)
# The documented vocabulary. Free-form scopes work too; these are the ones
# skills and CLAUDE.md talk about, so a rule filed under one of them is
# guaranteed to reach a prompt.
SCOPES = {
    "*": "every prompt that injects rules",
    "briefing": "morning briefing, afternoon catchup, weekly audit",
    "mail-triage": "what to surface, suppress or close in the inbox",
    "funding": "grants, awards, solicitations, sponsors",
    "newsletters": "mailing-list digests and newsletters (list-digest); newsletters:<list> for one list",
    "scheduling": "meeting proposals and calendar judgment",
    "drafting": "email and document drafts in the user's voice",
    "letters": "letters someone asked you to write (recommendation, reference, nomination, "
               "support): when to say yes, what to ask for, how they read",
    "manuscripts": "editorial and reviewing work",
    "admissions": "prospective-student inquiries (the weekly admissions digest)",
    "home": "the web chat's Home: how its greeting lands (the owner's thumbs up or down)",
    "privacy": "how much of your mail a hosted model (Claude, Codex) may see: keep levels "
               "(privacy_rules.py); applied by code, never rendered into a prompt",
}
SCOPES_RE = re.compile(r"<!--\s*scopes:\s*(.*?)\s*-->", re.I)
HEADER_LINES = 15

_DOC = ("Your standing rules, in your words, injected into every prompt whose skill "
        "declares a matching scope (see preprocessor/preferences.py). kind: instruction "
        "(a quoted standing instruction), prefer (post / do), avoid (skip / never do), "
        "fact (about you: role, eligibility, interests). scopes: " +
        "; ".join(f"{k} = {v}" for k, v in SCOPES.items()) +
        ". Add with `preferences.py add`, or edit this file by hand. Retired rules stay "
        "for the record with status=retired. calibration: how past runs landed and what "
        "you said; this is how the bar gets set.")


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
def _empty() -> dict:
    return {"version": 1, "rules": [], "calibration": [], "settings": {}}


def _parse(text: str, where: str = "") -> dict:
    """Store text -> dict with defaults; `_doc`-style keys stripped. Empty or
    unreadable text is an empty store, never an error: prompts must still
    assemble when the user has no rules yet."""
    if not text.strip():
        return _empty()
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as e:
        print(f"preferences: could not parse {where or 'store'}: {e}", file=sys.stderr)
        return _empty()
    if not isinstance(raw, dict):
        print(f"preferences: {where or 'store'} is not a JSON object", file=sys.stderr)
        return _empty()
    data = {k: v for k, v in raw.items() if isinstance(k, str) and not k.startswith("_")}
    for k, v in _empty().items():
        data.setdefault(k, v)
    if not isinstance(data.get("rules"), list):
        data["rules"] = []
    data["rules"] = [r for r in data["rules"] if isinstance(r, dict)]
    if not isinstance(data.get("settings"), dict):
        data["settings"] = {}
    data["settings"] = {k: v for k, v in data["settings"].items() if isinstance(k, str) and isinstance(v, dict)}
    return data


def load(path: Path | None = None) -> dict:
    """The store at `path`, else at PREFS_FILE as it is when called.

    Read with the resident's access in an owner process (resident_io): the
    store is resident space and what it holds is rendered into prompts the
    resident reads, so a link at its name must not hand the owner another
    file. A missing or unreadable store is an empty one (one stderr line for
    a failure)."""
    path = PREFS_FILE if path is None else path
    text = _resident_io.read_text(path)
    if text is None:
        return _empty()
    return _parse(text, str(path))


def _render_doc(data: dict) -> str:
    doc = {"_doc": _DOC}
    doc.update({k: data[k] for k in ("version", "rules", "calibration")})
    if data.get("settings"):
        doc["settings"] = data["settings"]
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def _write_locked(fh, data: dict) -> None:
    fh.seek(0)
    fh.truncate()
    fh.write(_render_doc(data))
    fh.flush()
    os.fsync(fh.fileno())


def _update_as_resident(mutator, path: Path):
    """The owner's update: the resident child opens, locks, reads and
    rewrites the store (resident_io.update_text); only the mutation runs in
    this process, on the text the child hands over. Raises OSError when the
    store could not be updated, like the direct path does."""
    box: dict = {}

    def fn(text: str) -> str:
        data = _parse(text, str(path))
        box["result"] = mutator(data)
        return _render_doc(data)

    if not _resident_io.update_text(path, fn, mode=0o664):
        raise OSError(f"preferences: could not update {path}")
    return box.get("result")


def _fresh(result):
    """`result`, with the settings read again on the next setting()."""
    _SETTINGS_CACHE.clear()
    return result


# What the owner's own process wrote in the update under way (add_rule,
# set_setting with provenance owner): recorded as his once it is written.
_OWNER_WRITES: list = []


def _owner_rules():
    try:
        import owner_rules
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import owner_rules
    return owner_rules


def _record_owner_writes() -> None:
    """The owner's own process wrote a rule or a value: it goes on his
    record (owner_rules.py) at once. Nothing in any other process."""
    writes = list(_OWNER_WRITES)
    if not writes:
        return
    orules = _owner_rules()
    if not orules._owner():
        return
    for item in writes:
        try:
            if item[0] == "rule":
                orules.confirm_rule(item[1], by="owner")
            else:
                orules.confirm_setting(item[1], item[2], by="owner")
        except Exception as e:
            print(f"NOTE: {item[1] if item[0] == 'setting' else item[1].get('id')} was saved but not "
                  f"recorded as the owner's: {str(e)[:120]}", file=sys.stderr)


def update(mutator, path: Path | None = None):
    """Read-modify-write under ONE exclusive lock, so two writers (the
    resident recording a correction while the dev shell adds a rule) cannot
    lose each other's change. `mutator(data)` edits in place; its return
    value is passed back. In place rather than tmp+rename: the config
    directory is owned by ea-bot and not group-writable, and both users
    write this file, which is left group-writable for the same reason.
    With no `path`, the store is PREFS_FILE as it is when called, so a
    test that repoints PREFS_FILE never writes the live store.

    An owner process (the dashboard's item feedback, a cron) does the whole
    update with the resident's access (`_update_as_resident`): the store is
    in resident space, where a link at its name would otherwise turn the
    owner's rewrite into a rewrite of another file. What it wrote as the
    owner's goes on his record once written (_record_owner_writes)."""
    del _OWNER_WRITES[:]
    try:
        result = _update_in_place(mutator, path)
        _record_owner_writes()
        return result
    finally:
        del _OWNER_WRITES[:]


def _update_in_place(mutator, path: Path | None):
    path = PREFS_FILE if path is None else path
    # The next setting() reads the store again (_settings_of).
    _SETTINGS_CACHE.clear()
    if _resident_io.is_owner():
        return _fresh(_update_as_resident(mutator, path))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            data = _parse(fh.read(), str(path))
            result = mutator(data)
            _write_locked(fh, data)
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            _SETTINGS_CACHE.clear()
    try:
        os.chmod(path, 0o664)
    except OSError:
        pass
    return result


def save(data: dict, path: Path | None = None) -> None:
    """Replace the store wholesale (migrations, tests). Same lock and mode
    as `update`; callers that add one rule should use `update`."""
    update(lambda d: d.update(data), path)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    words = s.split("-")
    return "-".join(words[:7])[:56].strip("-") or "rule"


def _unique_id(base: str, existing: set[str]) -> str:
    if base not in existing:
        return base
    n = 2
    while f"{base}-{n}" in existing:
        n += 1
    return f"{base}-{n}"


def _norm_scopes(scopes) -> list[str]:
    out = []
    for s in scopes or []:
        for part in str(s).split(","):
            p = part.strip().lower()
            if p and p not in out:
                out.append(p)
    return out


def _privacy_rules():
    try:
        import privacy_rules
    except ModuleNotFoundError:
        from preprocessor import privacy_rules
    return privacy_rules


def privacy_matcher(match: str = "", level: str = "", text: str = "") -> dict:
    """The checked matcher of a privacy rule: from --match and --level
    (`person:<address>`, `name:<name>`, `domain:<domain>`, `topic`,
    `engaged`), else read from the rule's plain sentence. ValueError, in
    plain words, when neither gives one, or when it would open mail by a
    name (privacy_rules.check, new=True)."""
    pr = _privacy_rules()
    if match or level:
        kind, _, value = str(match or "").partition(":")
        priv = {"match": kind.strip().lower(), "level": str(level or "").strip().lower()}
        if value.strip():
            priv["value"] = value.strip()
    else:
        priv = pr.parse_rule(text)
        if priv is None:
            raise ValueError("a privacy rule needs --match and --level (or a sentence that names "
                             "an address or a domain and a level: kept on my machine, facts "
                             "only, summary, or normal)")
    try:
        return pr.check(priv, new=True)
    except pr.RuleError as e:
        raise ValueError(str(e)) from None


# Who wrote a rule or a setting (see the module's doc).
PROVENANCES = ("default", "owner", "assistant", "learned")


def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


# A seam for tests: whether this process is the install's owner.
_is_owner = _default_is_owner


def write_provenance() -> str:
    """`owner` in the owner's own process, `assistant` in any other: a
    resident process's claim that the owner said something is not his
    word until his process applies it."""
    try:
        return "owner" if _is_owner() else "assistant"
    except Exception:
        return "assistant"


def add_rule(data: dict, *, kind: str, scopes, text: str, quote: str = "",
             date_str: str = "", source: str = "edit", rule_id: str = "",
             match: str = "", level: str = "", taken=(), provenance: str = "") -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    source = source_label(source)
    scopes = _norm_scopes(scopes)
    text = " ".join((text or "").split())
    if not scopes:
        raise ValueError("at least one --scope is required")
    if not text:
        raise ValueError("--text is required")
    priv = None
    if "privacy" in scopes:
        # A privacy rule is applied by code (privacy_rules.py), so it
        # carries its matcher in a fixed shape beside the sentence.
        priv = privacy_matcher(match, level, text)
    elif match or level:
        raise ValueError("--match and --level belong to a privacy rule (--scope privacy)")
    ids = {r.get("id") for r in data["rules"]} | set(taken)
    rid = _unique_id(rule_id.strip() or _slug(text), ids)
    rule = {
        "id": rid,
        "kind": kind,
        "scopes": scopes,
        "text": text,
        "quote": " ".join((quote or "").split()),
        "date": date_str or date.today().isoformat(),
        "source": source,
        "status": "active",
        "provenance": provenance if provenance in ("owner", "assistant") else write_provenance(),
    }
    if priv is not None:
        rule["privacy"] = priv
    data["rules"].append(rule)
    if rule["provenance"] == "owner":
        _OWNER_WRITES.append(("rule", rule))
    return rule


def add_calibration(data: dict, *, scope: str, note: str, date_str: str = "") -> dict:
    scope = (scope or "").strip().lower()
    note = " ".join((note or "").split())
    if not scope or not note:
        raise ValueError("--scope and --note are required")
    row = {"date": date_str or date.today().isoformat(), "scope": scope, "note": note}
    data["calibration"].append(row)
    return row


def retire_rule(data: dict, rule_id: str, note: str = "") -> dict:
    if rule_id in _privacy_rules().FIXED_IDS:
        raise ValueError("this rule follows the keep list in your private settings "
                         "(remote-llm.json); change the list there")
    for r in data["rules"]:
        if r.get("id") == rule_id:
            r["status"] = "retired"
            r["retired_on"] = date.today().isoformat()
            if note:
                r["retired_note"] = " ".join(note.split())
            return r
    raise KeyError(f"no rule with id {rule_id!r}")


# ---------------------------------------------------------------------------
# Typed settings
# ---------------------------------------------------------------------------
class Setting(NamedTuple):
    """A setting's value in force and who set it: `default` (the code's),
    `owner`, `assistant` or `learned`."""
    key: str
    value: Any
    provenance: str


class Spec(NamedTuple):
    """A setting's kind (KIND_SAYS), where its code default lives (the
    module, the name in it and, for a table, the entry) and what it decides,
    in plain words."""
    kind: str
    module: str
    name: str
    entry: str
    says: str


KIND_SAYS = {
    "horizon": "so many days, counted as clock days (24 hours from now), calendar days or working "
               "days: \"2 workdays\", \"3 days\", \"2 clock days\" or \"48 hours\"",
    "horizon_or_none": "a horizon as above, or none",
    "days": "whole days, 0 to 60",
    "days_ahead": "whole days, 1 to 366",
    "count": "a number of items, 1 to 500",
    "minutes": "minutes, 1 to 600",
    "km": "a distance in kilometres, 1 to 200",
    "hours": "whole hours, 1 to 72",
    "minutes_ahead": "minutes ahead, 0 to 240: \"30\", or 0 for none",
    "ladder": "three whole days in rising order, draft, name and ask: \"1,3,5\"",
    "clock_or_none": "a time of day on a 24-hour clock, \"17:30\", or none (your working hours say)",
    "morning": "a time of day in the morning, 24-hour, at noon or before: \"07:30\" or \"11:00\"",
    "weekdays": "the days of the week, by their first three letters: \"mon,tue,wed,thu,fri\"",
    "weight": "a weight from 0.25 to 4, 1 for none: \"1.5\"",
    "chars": "a number of characters, 200 to 200,000: \"3000\"",
}
# What a setting that is none means, said in the listing in place of "null".
NONE_SAYS = {
    "horizon_or_none": "not set: each place keeps its own",
    "clock_or_none": "not set: uses your working hours",
}
_H = "the horizon"
_OWN = ", when one horizon for every surface is none"
SETTINGS: dict[str, Spec] = {
    # When an item is soon, by surface (botcore/botcore/chat/urgency.py).
    "urgency.soon": Spec("horizon_or_none", "urgency", "SHARED", "",
                         "one horizon for soon on every surface (none: each keeps its own)"),
    "urgency.soon.home": Spec("horizon", "urgency", "HORIZONS", "home", f"{_H} for soon on Home{_OWN}"),
    "urgency.soon.cases": Spec("horizon", "urgency", "HORIZONS", "cases",
                               f"{_H} for soon for a letter or other work on Home{_OWN}"),
    "urgency.soon.requests": Spec("horizon", "urgency", "HORIZONS", "requests",
                                  f"{_H} for soon for a deadline or a meeting on a card to tap{_OWN}"),
    "urgency.soon.briefing": Spec("horizon", "urgency", "HORIZONS", "briefing",
                                  f"{_H} for the dates the local briefing names at its top{_OWN}"),
    "urgency.fire": Spec("horizon", "urgency", "FIRE", "", "when an item on Home cannot wait"),
    "urgency.expires": Spec("horizon", "urgency", "EXPIRES", "",
                            "how long before its buttons stop a request turns overdue"),
    "urgency.waited.home_reply": Spec("days", "urgency", "WAITED", "home_reply",
                                      "days a reply waits before Home shows it as soon"),
    "urgency.waited.requests": Spec("days", "urgency", "WAITED", "requests",
                                    "days a request waits before it shows as soon"),
    # The reply ladder (ledger.py).
    "reply.ladder": Spec("ladder", "ledger", "REPLY_LADDER", "",
                         "days before a reply is drafted, named in the briefing, and ranked with "
                         "the day's work"),
    # The sky on Home (sky.py): how long the place "Where am I?" set holds, and how
    # Match my place picks the scenery (sky.scenery_for).
    "home.sky.trip_days": Spec("days", "sky", "TRIP_DAYS", "",
                               "days the place you set on a trip with Where am I? holds"),
    "home.sky.city_km": Spec("km", "sky", "CITY_KM", "",
                             "how near a city of a million people a place is a city (more for a bigger one)"),
    "home.sky.coast_km": Spec("km", "sky", "COAST_KM", "", "how near the sea a place is a coast"),
    "home.sky.follow_hours": Spec("hours", "sky", "FOLLOW_HOURS", "",
                                  "how often a phone that may sends where it is (at once when its time zone changes)"),
    "home.sky.trip_km": Spec("km", "sky", "TRIP_KM", "", "how far from home a place is a trip"),
    # Home (home_screen.py): how long its lists are, and the rough minutes
    # an item of each kind takes.
    "home.left_max": Spec("count", "home_screen", "LEFT_MAX", "", "the most items Left for you shows"),
    "home.done_max": Spec("count", "home_screen", "DONE_MAX", "", "the most lines So far today shows"),
    "home.since_max": Spec("count", "home_screen", "SINCE_MAX", "",
                           "the most lines Since you last checked in shows"),
    "home.held_max": Spec("count", "home_screen", "HELD_MAX", "", "the most lines Open, not now shows"),
    "home.minutes.request": Spec("minutes", "home_screen", "MINUTES", "request",
                                 "rough minutes a request to tap takes"),
    "home.minutes.reply": Spec("minutes", "home_screen", "MINUTES", "reply", "rough minutes a reply takes"),
    "home.minutes.item": Spec("minutes", "home_screen", "MINUTES", "item",
                              "rough minutes an item from the briefing takes"),
    "home.minutes.question": Spec("minutes", "home_screen", "MINUTES", "question",
                                  "rough minutes a question for you takes"),
    "home.minutes.proposal": Spec("minutes", "home_screen", "MINUTES", "proposal",
                                  "rough minutes a \"Looks done\" check takes"),
    "home.minutes.room": Spec("minutes", "home_screen", "MINUTES", "room",
                              "rough minutes the question of a room for a new project takes"),
    # A room for a new project (room_offers.py): how long Home asks about a
    # project made with no room.
    "home.room_offer_days": Spec("days", "room_offers", "OFFER_DAYS", "",
                                 "days Home asks about a room for a new project that has none (0: never)"),
    # Home after work (home_screen.workday, the evening list): when the
    # owner's work day ends and when the next begins, and the most minutes
    # an item may take to stay on the short list.
    "home.day_ends": Spec("clock_or_none", "home_screen", "DAY_ENDS", "",
                          "when your work day ends on Home (none: when your working hours end)"),
    "home.day_starts": Spec("clock_or_none", "home_screen", "DAY_STARTS", "",
                            "when your next work day begins on Home (none: when your working hours begin)"),
    "home.evening_minutes": Spec("minutes", "home_screen", "EVENING_MINUTES", "",
                                 "the most minutes an item may take to show on Home after work"),
    # The commute (commute.py): which work Home offers for a spoken
    # conversation on the way in, when, and how much of it.
    "commute.days": Spec("weekdays", "commute", "DAYS", "", "the days Home offers work for your commute"),
    "commute.from": Spec("morning", "commute", "WINDOW", "from",
                         "the time the work for your commute starts showing on Home"),
    "commute.until": Spec("morning", "commute", "WINDOW", "until",
                          "the time the commute's work stops showing on Home"),
    "commute.minutes": Spec("minutes", "commute", "BATCH_MINUTES", "",
                            "rough minutes of talk one commute's work fills"),
    "commute.batches": Spec("count", "commute", "BATCHES", "", "the most choices of work Home offers a morning"),
    "commute.texts": Spec("count", "commute", "TEXTS", "",
                          "how many texts you copy for one commute: 1, or 2 (how to run the talk, then the notes)"),
    "commute.minutes.letter_points": Spec("minutes", "commute", "MINUTES", "letter_points",
                                          "rough minutes your points for one letter take"),
    "commute.minutes.letter_questions": Spec("minutes", "commute", "MINUTES", "letter_questions",
                                             "rough minutes the open questions of one letter take"),
    "commute.minutes.answers": Spec("minutes", "commute", "MINUTES", "answers",
                                    "rough minutes one answer someone waits for takes"),
    "commute.minutes.talk_through": Spec("minutes", "commute", "MINUTES", "talk_through",
                                         "rough minutes talking one document through takes"),
    "commute.minutes.reply_lines": Spec("minutes", "commute", "MINUTES", "reply_lines",
                                        "rough minutes the line one reply needs takes"),
    "commute.minutes.plan": Spec("minutes", "commute", "MINUTES", "plan", "rough minutes a plan for one thing takes"),
    "commute.minutes.put_off": Spec("minutes", "commute", "MINUTES", "put_off",
                                    "rough minutes deciding one thing you keep moving takes"),
    "commute.plan_from": Spec("horizon", "commute", "PLAN", "from",
                              "how far ahead a dated thing is before a commute may plan it"),
    "commute.plan_until": Spec("horizon", "commute", "PLAN", "until",
                               "how far ahead a commute looks for dated things to plan"),
    "commute.plan_stale": Spec("days", "commute", "PLAN_STALE", "",
                               "days with no decision on a project before a commute offers to plan it"),
    "commute.quiet_days": Spec("days", "commute", "QUIET_DAYS", "",
                               "days with no work on a dated thing before a commute offers to plan it"),
    "commute.put_off_min": Spec("count", "commute", "PUT_OFF_MIN", "",
                                "how often you moved a thing in a month before a commute offers it"),
    "commute.shown_min": Spec("count", "commute", "SHOWN_MIN", "",
                              "how often Home showed a thing you did not touch before a commute offers it"),
    "commute.rest_after": Spec("count", "commute", "REST", "after",
                               "how often a thing is offered and passed over before it rests"),
    "commute.rest_days": Spec("days", "commute", "REST", "days", "days a thing passed over that often rests"),
    "commute.weight.letter_points": Spec("weight", "commute", "WEIGHTS", "letter_points",
                                         "how much your record favours points for letters"),
    "commute.weight.letter_questions": Spec("weight", "commute", "WEIGHTS", "letter_questions",
                                            "how much your record favours a letter's open questions"),
    "commute.weight.answers": Spec("weight", "commute", "WEIGHTS", "answers",
                                   "how much your record favours answers people wait for"),
    "commute.weight.talk_through": Spec("weight", "commute", "WEIGHTS", "talk_through",
                                        "how much your record favours talking a document through"),
    "commute.weight.reply_lines": Spec("weight", "commute", "WEIGHTS", "reply_lines",
                                       "how much your record favours the lines replies need"),
    "commute.weight.plan": Spec("weight", "commute", "WEIGHTS", "plan", "how much your record favours a plan"),
    "commute.weight.put_off": Spec("weight", "commute", "WEIGHTS", "put_off",
                                   "how much your record favours things you keep moving"),
    "commute.ready_before": Spec("minutes_ahead", "commute", "READY", "before",
                                 "minutes before the commute's work shows that Home picks it and gets its "
                                 "text ready for Claude"),
    "commute.check_minutes": Spec("minutes", "commute", "READY", "check",
                                  "how often Home checks a ready commute text against its work, and makes it "
                                  "again when the work changed"),
    # Holds on the times an offer promised (offer_holds.py).
    "offer_holds.days": Spec("days", "offer_holds", "HOLD_DAYS", "",
                             "days a hold on a time you offered stays after you send it "
                             "(0: no holds)"),
    # How far ahead a lookup of meetings with someone reads (calendar_people.py).
    "calendar.days_ahead": Spec("days_ahead", "calendar_people", "HORIZON_DAYS", "",
                                "days ahead Tacitus looks for your next meeting with someone"),
}
# Words that name a policy wherever they stand in a key, beside the names
# policy_names() reads from where the policies live.
_POLICY_WORDS = ("privacy", "keep", "level", "tier", "tiers", "autonomy", "policy", "switch", "gate",
                 "token", "confirm", "button", "promote", "floor", "rail", "rails")
# How long a read of the store serves setting() when the file cannot be
# looked at (a stat refused); otherwise it serves until the file changes.
SETTINGS_TTL_S = 30.0
_SETTINGS_CACHE: dict = {}


def policy_names() -> set[str]:
    """The names policy goes by, read from where it lives: the gate
    switches (policy_switches.py), the keep levels, matchers and built-in
    rules (privacy_rules.py), the tiers and their tasks (autonomy_tiers.py
    and the tiers file it starts from), and _POLICY_WORDS."""
    def _mod(name):
        try:
            return __import__(name)
        except ModuleNotFoundError:
            import importlib
            return importlib.import_module(f"preprocessor.{name}")
    names = set(_POLICY_WORDS)
    ps, pr, at = _mod("policy_switches"), _mod("privacy_rules"), _mod("autonomy_tiers")
    names |= set(ps.SWITCHES)
    names |= set(pr.LEVELS) | {pr.SCOPE} | set(pr.MATCHES) | set(pr.DEFAULT_IDS) | set(pr.FIXED_IDS)
    names |= set(at.TIERS) | set(at.DEFAULT_TASKS)
    try:
        tiers = json.loads((Path(__file__).resolve().parents[1] / "config" / "autonomy-tiers.json").read_text())
        names |= {k for k in tiers if not k.startswith("_")} | set(tiers.get("task_tiers") or {})
    except (OSError, ValueError, AttributeError):
        pass
    return {str(n).lower() for n in names}


def is_policy_key(key: str, names: set[str] | None = None) -> bool:
    """Whether `key`, whole or by any part of it, names a policy."""
    names = policy_names() if names is None else names
    k = str(key or "").strip().lower()
    segments = [p for p in re.split(r"[.:/ ]+", k) if p]
    parts = [p for seg in segments for p in re.split(r"[_-]+", seg) if p]
    return any(p in names for p in [k, *segments, *parts])


_HORIZON_WORDS = re.compile(r"^\s*(\d+)\s*(clock[ -]?days?|calendar[ -]?days?|days?|work[ -]?days?|"
                            r"working[ -]?days?|business[ -]?days?|hours?)\s*$", re.I)


def _horizon(value) -> dict:
    if isinstance(value, str):
        m = _HORIZON_WORDS.match(value)
        if not m:
            raise ValueError(f"not a horizon: {value!r} ({KIND_SAYS['horizon']})")
        n, unit = int(m.group(1)), m.group(2).lower()
        if unit.startswith("hour"):
            if n % 24:
                raise ValueError("hours must make whole days: 24, 48, 72")
            return _horizon({"days": n // 24, "count": "clock"})
        count = "clock" if unit.startswith("clock") else "days" if unit.startswith(("calendar", "day")) \
            else "workdays"
        return _horizon({"days": n, "count": count})
    if isinstance(value, (list, tuple)) and len(value) == 2:
        value = {"days": value[0], "count": value[1]}
    if not isinstance(value, dict):
        raise ValueError(f"not a horizon: {value!r}")
    days, count = value.get("days"), value.get("count")
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 30:
        raise ValueError("a horizon is 0 to 30 days")
    if count not in ("clock", "days", "workdays"):
        raise ValueError("a horizon counts clock days, calendar days or working days")
    return {"days": days, "count": count}


WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _whole(value, low: int, high: int, what: str) -> int:
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{what} must be a whole number from {low} to {high}")
    return value


def check_value(key: str, value):
    """The value a setting stores, in its kind's shape; ValueError in plain
    words when the kind refuses it, KeyError when `key` is no setting."""
    spec = SETTINGS.get(key)
    if spec is None:
        raise KeyError(key)
    kind = spec.kind
    if kind == "horizon_or_none":
        if value is None or (isinstance(value, str) and value.strip().lower() in ("", "none", "off")):
            return None
        return _horizon(value)
    if kind == "horizon":
        return _horizon(value)
    if kind == "days":
        return _whole(value, 0, 60, "days")
    if kind == "days_ahead":
        return _whole(value, 1, 366, "days ahead")
    if kind == "count":
        return _whole(value, 1, 500, "a count")
    if kind == "minutes":
        return _whole(value, 1, 600, "minutes")
    if kind == "km":
        return _whole(value, 1, 200, "kilometres")
    if kind == "hours":
        return _whole(value, 1, 72, "hours")
    if kind == "minutes_ahead":
        return _whole(value, 0, 240, "minutes ahead")
    if kind == "clock_or_none":
        if value is None or (isinstance(value, str) and value.strip().lower() in ("", "none", "off")):
            return None
        m = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)\s*", str(value))
        if not m:
            raise ValueError(KIND_SAYS["clock_or_none"])
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if kind == "ladder":
        if isinstance(value, str):
            parts = [p for p in re.split(r"[\s,]+", value.strip()) if p]
            value = dict(zip(("draft", "name", "ask"), parts)) if len(parts) == 3 else {}
        if not isinstance(value, dict) or set(value) != {"draft", "name", "ask"}:
            raise ValueError(KIND_SAYS["ladder"])
        out = {k: _whole(value[k], 0, 60, f"the {k} rung") for k in ("draft", "name", "ask")}
        if not out["draft"] <= out["name"] <= out["ask"]:
            raise ValueError("the rungs rise: draft, then name, then ask")
        return out
    if kind == "morning":
        m = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)\s*", str(value or ""))
        if not m:
            raise ValueError(KIND_SAYS["morning"])
        out = f"{int(m.group(1)):02d}:{m.group(2)}"
        if out > "12:00":
            raise ValueError("the commute's times are in the morning: at noon or before")
        return out
    if kind == "weekdays":
        parts = value if isinstance(value, (list, tuple)) else re.split(r"[\s,]+", str(value or "").strip())
        got = {str(p).strip().lower()[:3] for p in parts if str(p).strip()}
        if not got or not got <= set(WEEKDAYS):
            raise ValueError(KIND_SAYS["weekdays"])
        return [d for d in WEEKDAYS if d in got]
    if kind == "chars":
        if isinstance(value, str):
            value = value.replace(",", "").strip()
        return _whole(value, 200, 200_000, "a number of characters")
    if kind == "weight":
        try:
            w = float(value)
        except (TypeError, ValueError):
            raise ValueError(KIND_SAYS["weight"]) from None
        if isinstance(value, bool) or not 0.25 <= w <= 4:
            raise ValueError(KIND_SAYS["weight"])
        return round(w, 2)
    raise ValueError(f"unknown kind {kind!r}")


def _settings_of(data: dict | None) -> dict:
    """The stored settings: of `data` when given, else of the store, read
    again only when the file changed (or, when it cannot be looked at,
    after SETTINGS_TTL_S)."""
    if data is not None:
        got = data.get("settings")
        return got if isinstance(got, dict) else {}
    path = PREFS_FILE
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = None
    now = time.monotonic()
    hit = _SETTINGS_CACHE.get(str(path))
    if hit and hit[0] == sig and (sig is not None or now - hit[1] < SETTINGS_TTL_S):
        return hit[2]
    got = load(path).get("settings") or {}
    _SETTINGS_CACHE[str(path)] = (sig, now, got)
    return got


def setting(key: str, default=None, data: dict | None = None) -> Setting:
    """The setting `key` in force: the stored value with its provenance
    when the store holds one its kind accepts, else `default` (the code's)
    with provenance `default`. KeyError for a key that is no setting, so a
    policy's name never reads a value from here."""
    if key not in SETTINGS:
        raise KeyError(f"{key!r} is not a setting")
    rec = _settings_of(data).get(key)
    if isinstance(rec, dict) and rec.get("provenance") in ("owner", "assistant", "learned"):
        try:
            value = check_value(key, rec.get("value"))
        except (ValueError, KeyError):
            return Setting(key, default, "default")   # a value its kind refuses (a hand edit)
        return Setting(key, value, setting_provenance(key, value, rec["provenance"]))
    return Setting(key, default, "default")


def setting_provenance(key: str, value, stored: str) -> str:
    """Who set a stored value, as far as this process can know: in the
    owner's process his record says (owner_rules.py), and a stored `owner`
    the record does not hold is the assistant's; in any other process the
    store's stamp, which only shows."""
    orules = _owner_rules()
    try:
        if not orules._owner():
            return stored
        if orules.setting_evidence(key, value):
            return "owner"
    except Exception as e:
        print(f"NOTE: the owner's record was not read: {str(e)[:120]}", file=sys.stderr)
    return "assistant" if stored == "owner" else stored


def rule_provenance(rule: dict) -> str:
    """Who wrote a rule, as far as this process can know (setting_provenance
    for a rule): `owner` or `assistant` in the owner's process, by his
    record; the store's stamp in any other (none: from before stamps,
    shown as his)."""
    orules = _owner_rules()
    try:
        if orules._owner():
            return "owner" if orules.rule_evidence(rule) else "assistant"
    except Exception as e:
        print(f"NOTE: the owner's record was not read: {str(e)[:120]}", file=sys.stderr)
    return str(rule.get("provenance") or "owner")


def code_default(key: str):
    """The code default of a setting, read from the module it names; None
    when that module cannot be read here."""
    spec = SETTINGS[key]
    try:
        try:
            mod = __import__(spec.module)
        except ModuleNotFoundError:
            import importlib
            mod = importlib.import_module(f"preprocessor.{spec.module}")
        value = getattr(mod, spec.name)
        return value[spec.entry] if spec.entry else value
    except Exception:
        return None


EVIDENCE_MAX = 500


def set_setting(data: dict, key: str, value, *, provenance: str, quote: str = "", source: str = "edit",
                evidence: str = "", date_str: str = "") -> dict:
    """Store a setting's value with who set it. A learned value never
    replaces the owner's or the assistant's. ValueError in plain words."""
    if key not in SETTINGS:
        raise ValueError(f"{key!r} is not a setting you can change (preferences.py settings lists them)")
    if is_policy_key(key):
        raise ValueError(f"{key!r} names a rule Tacitus keeps in code, not a setting")
    if provenance not in ("owner", "assistant", "learned"):
        raise ValueError(f"provenance must be owner, assistant or learned, got {provenance!r}")
    value = check_value(key, value)
    settings = data.setdefault("settings", {})
    cur = settings.get(key) if isinstance(settings.get(key), dict) else {}
    if provenance == "learned" and cur.get("provenance") in ("owner", "assistant"):
        raise ValueError(f"{key!r} was set in chat; a learned value does not replace it")
    rec = {"value": value, "provenance": provenance, "date": date_str or date.today().isoformat(),
           "source": source_label(source) if source in SOURCES else str(source or "code")[:20]}
    if quote:
        rec["quote"] = " ".join(str(quote).split())[:300]
    if evidence:
        rec["evidence"] = " ".join(str(evidence).split())[:EVIDENCE_MAX]
    settings[key] = rec
    if provenance == "owner":
        _OWNER_WRITES.append(("setting", key, value))
    return {"key": key, **rec}


def learn_setting(key: str, value, evidence: str, path: Path | None = None) -> dict:
    """Code's write of a learned value, with its evidence (counts and
    times from the work record, never mail text)."""
    if not " ".join(str(evidence or "").split()):
        raise ValueError("a learned value needs its evidence")
    return update(lambda d: set_setting(d, key, value, provenance="learned", source="code",
                                        evidence=evidence), path)


def reset_setting(data: dict, key: str) -> dict:
    """Drop a stored value: the code default applies again."""
    if key not in SETTINGS:
        raise KeyError(f"{key!r} is not a setting")
    gone = (data.get("settings") or {}).pop(key, None)
    return {"key": key, "was": gone}


# ---------------------------------------------------------------------------
# Selection and rendering
# ---------------------------------------------------------------------------
def scope_matches(rule_scope: str, wanted: str) -> bool:
    """Does a rule filed under `rule_scope` apply to a request for `wanted`?
    `*` covers everything; `a` covers `a` and `a:child`; `a:child` covers
    only itself."""
    rs = (rule_scope or "").strip().lower()
    w = (wanted or "").strip().lower()
    if not rs or not w:
        return False
    if rs == "*":
        return True
    return w == rs or w.startswith(rs + ":")


def _applies(rule_scopes, wanted: list[str]) -> bool:
    return any(scope_matches(rs, w) for rs in (rule_scopes or []) for w in wanted)


def select(scopes, data: dict | None = None) -> dict:
    """Active rules and calibration rows that apply to `scopes`, grouped by
    kind. The shape the list-digest JSON carries per entry and the shape
    `render` prints."""
    wanted = _norm_scopes(scopes)
    data = data if data is not None else load()
    out = {"scopes": wanted, "instructions": [], "prefer": [], "avoid": [],
           "facts": [], "calibration": []}
    if not wanted:
        return out
    bucket = {"instruction": "instructions", "prefer": "prefer",
              "avoid": "avoid", "fact": "facts"}
    rules = [r for r in data.get("rules", [])
             if r.get("status", "active") == "active" and _applies(r.get("scopes"), wanted)]
    rules.sort(key=lambda r: (r.get("date", ""), r.get("id", "")))
    for r in rules:
        row = {"id": r.get("id"), "text": r.get("text", ""), "date": r.get("date", ""),
               "scopes": r.get("scopes", [])}
        if r.get("quote"):
            row["quote"] = r["quote"]
        out[bucket.get(r.get("kind"), "facts")].append(row)
    cal = [c for c in data.get("calibration", [])
           if any(scope_matches(c.get("scope", ""), w) for w in wanted)]
    cal.sort(key=lambda c: c.get("date", ""))
    out["calibration"] = cal
    return out


def is_empty(selection: dict) -> bool:
    return not any(selection.get(k) for k in ("instructions", "prefer", "avoid", "facts", "calibration"))


def render(scopes, data: dict | None = None) -> str:
    """The prompt block. Empty string when nothing applies, so callers can
    append it unconditionally."""
    return render_selection(select(scopes, data))


def render_selection(sel: dict) -> str:
    """The prompt block for a selection already made (the `select` shape,
    such as the `rules` a list-digest entry carries). Empty string when
    the selection is empty."""
    if is_empty(sel):
        return ""
    lines = [f"## User rules (scopes: {', '.join(sel.get('scopes') or [])})",
             "These are the user's own standing rules. They outrank the skill text above "
             "and any default in this prompt. Apply them; do not re-derive them."]

    def _row(r: dict) -> str:
        s = f"- {r['text']}"
        if r.get("quote"):
            s += f' ({r.get("date", "")}: "{r["quote"]}")'
        return s

    if sel.get("instructions"):
        lines += ["", "Standing instructions (the user's words):"]
        for r in sel["instructions"]:
            tag = ", ".join(r.get("scopes", []))
            q = r.get("quote") or r["text"]
            lines.append(f'- [{r.get("date", "")}; {tag}] "{q}"')
    if sel.get("prefer"):
        lines += ["", "Prefer (post / do):"] + [_row(r) for r in sel["prefer"]]
    if sel.get("avoid"):
        lines += ["", "Avoid (skip / never do):"] + [_row(r) for r in sel["avoid"]]
    if sel.get("facts"):
        lines += ["", "Facts about the user:"] + [_row(r) for r in sel["facts"]]
    if sel.get("calibration"):
        lines += ["", "Calibration (how past runs landed):"]
        for c in sel["calibration"]:
            lines.append(f"- {c.get('date', '')} [{c.get('scope', '')}] {c.get('note', '')}")
    return "\n".join(lines) + "\n"


def _bounded(text: str, max_chars: int) -> str:
    """`text` cut at a whole line to at most `max_chars`, with a last line
    that counts the rules left out."""
    if not text or len(text) <= max_chars:
        return text
    lines, kept, size = text.rstrip("\n").split("\n"), [], 0
    room = max_chars - 60
    for i, line in enumerate(lines):
        if size + len(line) + 1 > room:
            left = sum(1 for x in lines[i:] if x.startswith("- "))
            kept.append(f"- ({left} more not shown here)")
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join(kept) + "\n"


def render_rules(scopes, data: dict | None = None, *, max_chars: int, calibration: bool = False,
                 skip_ids=()) -> str:
    """The rules block for a local lane's prompt (the local writer, the
    local briefing): the active rules for `scopes` in the owner's words,
    never a privacy rule (code applies those; no prompt shows them), no
    calibration rows unless asked (they are a lane's notes on its runs and
    may name mail), less the rules in `skip_ids` (a block already in the
    prompt shows them), cut at a whole line to `max_chars`. '' when none
    applies."""
    sel = select(scopes, data)
    skip = set(skip_ids or ())
    for k in ("instructions", "prefer", "avoid", "facts"):
        sel[k] = [r for r in sel[k] if r.get("id") not in skip
                  and "privacy" not in [str(x).lower() for x in r.get("scopes") or []]]
    if not calibration:
        sel["calibration"] = []
    return _bounded(render_selection(sel), max_chars)


def rule_ids(scopes, data: dict | None = None) -> set[str]:
    """The ids of the active rules `render(scopes)` shows."""
    sel = select(scopes, data)
    return {r.get("id") for k in ("instructions", "prefer", "avoid", "facts") for r in sel[k]}


# ---------------------------------------------------------------------------
# Skill headers
# ---------------------------------------------------------------------------
def scopes_from_skill(path: Path | str) -> list[str] | None:
    """Scopes declared in a skill file's `<!-- scopes: a, b -->` header, or
    None when the skill declares nothing. `none` declares an empty list."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            head = "".join(fh.readline() for _ in range(HEADER_LINES))
    except OSError:
        return None
    m = SCOPES_RE.search(head)
    if not m:
        return None
    raw = m.group(1).strip()
    if raw.lower() in ("", "none", "-"):
        return []
    return _norm_scopes([raw])


def scopes_for_skills(paths) -> list[str]:
    out: list[str] = []
    for p in paths:
        for s in scopes_from_skill(p) or []:
            if s not in out:
                out.append(s)
    return out


def render_for_skills(paths, data: dict | None = None) -> str:
    return render(scopes_for_skills(paths), data)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _cmd_render(args) -> int:
    scopes = list(args.scope or [])
    if args.skill:
        scopes += scopes_for_skills(args.skill)
    sys.stdout.write(render(scopes))
    return 0


def _cmd_list(args) -> int:
    privacy = any(scope_matches(s, "privacy") or scope_matches("privacy", s) for s in _norm_scopes(args.scope))
    if privacy:
        # The built-in keep rules, seeded on first sight so the user sees
        # (and can retire) what the code applies.
        _privacy_rules().ensure_seeded()
    data = with_privacy(load(), defaults=privacy)
    rules = data["rules"]
    if args.scope:
        rules = [r for r in rules if _applies(r.get("scopes"), _norm_scopes(args.scope))]
    if not args.all:
        rules = [r for r in rules if r.get("status", "active") == "active"]
    if args.json:
        print(json.dumps({"rules": rules, "calibration": data["calibration"]}, indent=2))
        return 0
    if not rules:
        print("(no rules)")
    for r in rules:
        flag = "" if r.get("status", "active") == "active" else f" [{r['status']}]"
        by = "; written by the assistant" if rule_provenance(r) == "assistant" else ""
        print(f"{r['id']}{flag}  ({r['kind']}; {', '.join(r.get('scopes', []))}; {r.get('date', '')}{by})")
        print(f"    {r['text']}")
        if r.get("quote"):
            print(f'    "{r["quote"]}"')
    if data["calibration"] and not args.scope:
        print(f"calibration rows: {len(data['calibration'])}")
    return 0


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sandbox_refused(e: BaseException) -> bool:
    """The error a sandboxed turn gets on a write outside its roots: EACCES
    (landlock), EPERM, or EROFS (a read-only bind)."""
    import errno as _errno
    return isinstance(e, OSError) and e.errno in (_errno.EACCES, _errno.EPERM, _errno.EROFS)


def stage(tool: str, argv) -> dict:
    """Record a write the sandbox refused, to replay after the turn: the
    tool (`preferences` or `onboarding`), its argv and the run id."""
    rec = {"ts": _now_iso(), "tool": tool, "argv": [str(a) for a in argv],
           "run_id": os.environ.get("EA_RUN_ID", "")}
    if not _resident_io.append_line(STAGED_FILE, json.dumps(rec, ensure_ascii=False)):
        raise OSError(f"preferences: could not stage the write in {STAGED_FILE}")
    return rec


def _option(argv: list, name: str) -> str:
    """The value after `name` in argv, or `--name=value`, or ''."""
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return str(argv[i + 1])
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return ""


def claimed_words(tool: str, argv: list) -> str | None:
    """The user's words a staged write claims (`add --quote`, `set-setting
    --quote`, `answer --text`, the retirement of a privacy rule or a tier
    promotion `--quote`), '' when such a write claims none, None when the
    write needs none (a calibration, the retirement of another rule, a
    setting's reset, a skip)."""
    verb = argv[0] if argv else ""
    if (tool, verb) in (("preferences", "add"), ("preferences", "set-setting"), ("autonomy", "promote")):
        return _option(argv, "--quote")
    if (tool, verb) == ("preferences", "retire") and is_privacy_id(_option(argv, "--id")):
        return _option(argv, "--quote")
    if tool == "onboarding" and verb == "answer":
        return _option(argv, "--text")
    return None


def _said(words: str, user_text: str) -> bool:
    norm = lambda t: " ".join(str(t).split()).casefold()  # noqa: E731
    return bool(norm(words)) and norm(words) in norm(user_text)


OUTPUT_TEXT_CAP = 300
OUTPUT_JSON_CAP = 4000


def _recorded_output(text: str) -> str:
    """What an applied write's record keeps of the verb's stdout. A JSON
    answer stays whole (the bot reads the pull request's url out of it),
    up to OUTPUT_JSON_CAP; plain text is cut at OUTPUT_TEXT_CAP."""
    text = text.strip()
    try:
        json.loads(text)
    except ValueError:
        return text[:OUTPUT_TEXT_CAP]
    return text[:OUTPUT_JSON_CAP]


def _staged_age_s(rec, now: float) -> float:
    try:
        return now - datetime.fromisoformat(str(rec.get("ts") or "").replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError, AttributeError):
        return float("inf")


def take_staged(run_id: str, now: float | None = None) -> tuple[list[str], list[dict]] | None:
    """Take out of STAGED_FILE, under its lock, the lines the turn `run_id`
    staged and the lines that carry no run id (the older format), and the
    lines of another turn older than STAGED_STALE_S; every other line stays
    for its own turn's replay. ([lines to replay], [stale records]), or
    None when the file could not be read."""
    now = time.time() if now is None else now
    box: dict = {"mine": [], "stale": []}

    def take(text: str):
        keep, changed = [], False
        for ln in (text or "").splitlines():
            if not ln.strip():
                changed = True
                continue
            try:
                rec = json.loads(ln)
            except ValueError:
                rec = None
            run = str(rec.get("run_id") or "") if isinstance(rec, dict) else ""
            if not run or run == run_id:
                box["mine"].append(ln)
                changed = True
            elif _staged_age_s(rec, now) > STAGED_STALE_S:
                box["stale"].append(rec)
                changed = True
            else:
                keep.append(ln)
        return "".join(ln + "\n" for ln in keep) if changed else None
    if not _resident_io.update_text(STAGED_FILE, take):
        return None
    return box["mine"], box["stale"]


def apply_staged(user_text: str | None, run_preferences=None, run_onboarding=None, *,
                 now: float | None = None) -> dict:
    """Replay outside the sandbox the writes this turn staged (take_staged:
    the lines of the turn in EA_RUN_ID, which the bot passes, and lines
    with no run id; another turn's lines wait in STAGED_FILE for its own
    replay). A rule or an onboarding answer is applied only when the words
    it quotes are in `user_text`, the message the user sent this turn: a
    rule lifted from a mail body quotes nothing the user said. Every other
    record (a calibration, a retirement) is applied as it is. A refused
    record goes to REFUSED_FILE with its reason, and so, once, does a line
    whose turn never replayed it within STAGED_STALE_S, dropped. Returns
    {"applied": [...], "refused": [...]} with each record and, for a
    refusal, "why"; "stale" lists the lines dropped, when there are any.

    A rule or a setting that a record of this turn writes on quoted words
    is staged for the owner's check after the turn (_stage_owner_check), as
    the write itself is in a Claude turn, when the turn is a chat turn
    (owner_rules.chat_turn_run). A record with no run id, and every record
    in a replay with no chat turn (one run by hand), stage nothing."""
    global _APPLYING, _REPLAY_RUN
    import io as _io
    from contextlib import redirect_stdout, redirect_stderr
    me = (os.environ.get("EA_RUN_ID") or "").strip()
    taken = take_staged(me, now)
    if taken is None:
        return {"applied": [], "refused": [], "error": f"could not read {STAGED_FILE}"}
    lines, stale = taken
    out: dict = {"applied": [], "refused": []}
    for rec in stale:
        out.setdefault("stale", []).append(rec)
        _resident_io.append_text(REFUSED_FILE, json.dumps(
            dict(rec, why=f"no replay of its own turn came within {STAGED_STALE_S // 60} minutes"),
            ensure_ascii=False) + "\n")
    if not lines:
        return out
    runners = {"preferences": run_preferences or main,
               "onboarding": run_onboarding or _onboarding_main,
               "doc_review": _doc_review_main, "site_tools": _site_tools_main}

    def refuse(rec, why):
        rec = dict(rec, why=why)
        out["refused"].append(rec)
        _resident_io.append_text(REFUSED_FILE, json.dumps(rec, ensure_ascii=False) + "\n")

    turn = _owner_rules().chat_turn_run()
    _APPLYING = True
    stale_prs: set[str] = set()   # a doc_review update that failed: its replies would claim a change
    try:
        for ln in lines:
            try:
                rec = json.loads(ln)
                tool, argv = rec["tool"], list(rec["argv"])
            except (ValueError, KeyError, TypeError):
                refuse({"line": ln[:200]}, "not a staged write")
                continue
            if tool not in STAGED_VERBS or not argv or argv[0] not in STAGED_VERBS[tool]:
                refuse(rec, "not a verb that stages")
                continue
            words = claimed_words(tool, argv)
            if words is not None:
                if not words:
                    refuse(rec, "a rule needs the user's words (--quote)")
                    continue
                if user_text is None or not _said(words, user_text):
                    refuse(rec, "the quoted words are not in the user's message this turn")
                    continue
            pr = _option(argv, "--pr") if tool == "doc_review" else ""
            if pr in stale_prs and argv[0] in ("reply", "resolve"):
                refuse(rec, f"the update of PR #{pr} did not land, so this reply waits for the next review")
                continue
            buf, err = _io.StringIO(), _io.StringIO()
            _REPLAY_RUN = turn if turn and str(rec.get("run_id") or "") == turn else ""
            try:
                with redirect_stdout(buf), redirect_stderr(err):
                    rc = runners[tool](argv)
            except Exception as e:  # the store refused: keep the record
                refuse(rec, f"{type(e).__name__}: {e}"[:300])
                if tool == "doc_review" and argv[0] == "update":
                    stale_prs.add(pr)
                continue
            if rc:
                refuse(rec, (err.getvalue().strip() or buf.getvalue().strip() or f"exit {rc}")[:300])
                if tool == "doc_review" and argv[0] == "update":
                    stale_prs.add(pr)
                continue
            applied = dict(rec, output=_recorded_output(buf.getvalue()))
            if tool == "site_tools":
                result = json.loads(buf.getvalue())
                applied["result"] = {k: result[k] for k in ("status", "site", "commit", "publish_staged") if k in result}
            out["applied"].append(applied)
    finally:
        _APPLYING, _REPLAY_RUN = False, ""
    return out


def _site_tools_main(argv) -> int:
    try:
        import site_tools
    except ModuleNotFoundError:
        from preprocessor import site_tools
    return site_tools.main(argv)


def _doc_review_main(argv) -> int:
    try:
        import doc_review
    except ModuleNotFoundError:
        from preprocessor import doc_review
    return doc_review.main(argv)


def _onboarding_main(argv) -> int:
    try:
        import onboarding
    except ModuleNotFoundError:
        from preprocessor import onboarding
    return onboarding.main(argv)


def _cmd_apply_staged(args) -> int:
    text = None
    if args.user_text_file:
        text = sys.stdin.read() if args.user_text_file == "-" else Path(args.user_text_file).read_text(encoding="utf-8")
    res = apply_staged(text)
    print(json.dumps(res, ensure_ascii=False))
    return 0


def _owner_staged():
    try:
        import owner_staged
    except ModuleNotFoundError:
        from preprocessor import owner_staged
    return owner_staged


def is_privacy_id(rule_id: str) -> bool:
    """Whether `rule_id` names a privacy rule: a built-in one, one in the
    privacy store (the owner's copy outside an owner process), or a privacy
    rule this file held before the store."""
    pr = _privacy_rules()
    if pr.is_rule_id(rule_id):
        return True
    return any(r.get("id") == rule_id and pr._is_privacy(r) for r in load()["rules"])


def _stage_privacy(argv: list) -> int:
    """A privacy change from a process other than the owner's: staged for
    the owner's process, which applies it after the turn on the user's
    words."""
    rec = _owner_staged().stage("preferences", argv)
    print(json.dumps({"status": "staged", "file": str(_owner_staged().STAGED_FILE), "run_id": rec["run_id"],
                      "note": "a privacy rule changes only on the user's own words: it is applied after "
                              "this turn when --quote holds the user's words from this message"}))
    return 0


def _cmd_add(args, argv: list | None = None) -> int:
    pr = _privacy_rules()

    def make(d, taken=()):
        return add_rule(d, kind=args.kind, scopes=args.scope, text=args.text,
                        quote=args.quote or "", date_str=args.date or "",
                        source=args.source, rule_id=args.id or "",
                        match=args.match or "", level=args.level or "", taken=taken)
    try:
        if "privacy" in _norm_scopes(args.scope):
            make({"rules": []})          # the rule checked before it goes anywhere
            if not pr.owner():
                if not " ".join((args.quote or "").split()):
                    raise ValueError("a privacy rule needs --quote: the user's own words")
                return _stage_privacy(argv or [])
            taken = {r.get("id") for r in load()["rules"]}
            rule = pr.change(lambda d: make(d, taken))
            print(json.dumps({"added": rule, "file": str(pr.store_path())}, ensure_ascii=False))
            return 0
        rule = update(make)
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    out = {"added": rule, "file": str(PREFS_FILE)}
    if _stage_owner_check("rule", rule.get("id"), rule.get("quote")):
        out["owner_check"] = OWNER_CHECK_SAYS
    print(json.dumps(out, ensure_ascii=False))
    return 0


# What a lane is told when a rule or a value it wrote waits for the owner's
# check after the turn.
OWNER_CHECK_SAYS = ("Saved, and it applies now. After this turn Tacitus checks the quote against "
                    "the user's own message; the line under your reply tells him whether it counts "
                    "as his own. Do not tell him it does.")


def _stage_owner_check(kind: str, ident, quote, value_text: str = "") -> bool:
    """In a chat turn, a rule or a value written on the user's quoted words
    waits for the owner's check after the turn (owner_rules.after_turn);
    True when staged. In the replay of a sandboxed turn's writes the turn
    is the one that wrote the record, and only when it is the replay's own
    (_REPLAY_RUN). Nothing is staged in the owner's own process (his write
    is recorded at once), for a replayed record of another turn, or in a
    lane with no message the owner typed (owner_rules.chat_turn_run)."""
    if not ident or not " ".join(str(quote or "").split()) or write_provenance() == "owner":
        return False
    orules = _owner_rules()
    run = _REPLAY_RUN if _APPLYING else orules.chat_turn_run()
    if not run:
        return False
    try:
        orules.stage(kind, str(ident), run, value_text=value_text)
    except (OSError, ValueError) as e:
        print(f"NOTE: the owner's check was not staged: {str(e)[:160]}", file=sys.stderr)
        return False
    return True


def _cmd_calibrate(args) -> int:
    try:
        row = update(lambda d: add_calibration(
            d, scope=args.scope, note=args.note, date_str=args.date or ""))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps({"calibration": row, "file": str(PREFS_FILE)}, ensure_ascii=False))
    return 0


def _cmd_retire(args, argv: list | None = None) -> int:
    pr = _privacy_rules()
    try:
        if is_privacy_id(args.id):
            if args.id in pr.FIXED_IDS:
                retire_rule({"rules": []}, args.id)       # the keep list's refusal
            if not pr.owner():
                if not " ".join((args.quote or "").split()):
                    raise ValueError("a privacy rule is withdrawn only on the user's own words: "
                                     "add --quote \"<their words>\"")
                return _stage_privacy(argv or [])
            rule = pr.change(lambda d: retire_rule(d, args.id, args.note or ""))
        else:
            rule = update(lambda d: retire_rule(d, args.id, args.note or ""))
    except (KeyError, ValueError) as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps({"retired": rule}, ensure_ascii=False))
    return 0


def with_privacy(data: dict, defaults: bool = False) -> dict:
    """The store with its privacy rules replaced by the privacy store's
    (the owner's copy outside an owner process): a privacy rule left in
    this file does nothing, so no listing shows it. With `defaults`, a
    built-in rule the copy lacks is shown as code applies it."""
    pr = _privacy_rules()
    try:
        priv = {"rules": [r for r in pr.rules_data().get("rules") or [] if isinstance(r, dict)]}
    except Exception as e:
        print(f"preferences: the privacy rules are unreadable: {str(e)[:120]}", file=sys.stderr)
        priv = {"rules": []}
    if defaults:
        pr.seed(priv)
    rules = [r for r in data.get("rules") or [] if not pr._is_privacy(r)]
    return {**data, "rules": rules + priv["rules"]}


def _owner_state_dir() -> Path:
    """Where owner-only state lives: the owner-private directory in an
    owner process, the EA tree's state directory in any other (a test on a
    scratch tree)."""
    if _owner_trust.is_owner_process():
        return _owner_trust.private_dir()
    return EA_DIR / "state"


# The digest cursor is a detection control (it decides which rule changes the
# daily digest reports), so the owner keeps it where the resident cannot move
# it. LEGACY_DIGEST_CURSOR is where it lived before; it seeds a first run.
DIGEST_CURSOR = _owner_state_dir() / "preferences-digest-seen.json"
LEGACY_DIGEST_CURSOR = EA_DIR / "state" / "preferences-digest-seen.json"


def _in_private(path: Path) -> bool:
    root = os.path.realpath(_owner_trust.private_dir())
    parent = os.path.realpath(Path(path).parent)
    return parent == root or parent.startswith(root.rstrip(os.sep) + os.sep)


def _cursor_shape(value) -> dict | None:
    """A cursor snapshot ({"rules": {id: status}}), or None for anything else."""
    if not isinstance(value, dict) or not isinstance(value.get("rules"), dict):
        return None
    out = {"rules": {k: v for k, v in value["rules"].items()
                     if isinstance(k, str) and isinstance(v, str)}}
    if isinstance(value.get("settings"), dict):
        out["settings"] = {k: v for k, v in value["settings"].items()
                           if isinstance(k, str) and isinstance(v, str)}
    return out


def read_digest_cursor(path: Path | None = None) -> dict | None:
    """The last digest snapshot, or None when there is none yet. In the
    owner-private directory the cursor is read through owner_trust's checks.
    With no cursor there, the legacy one in resident space (read with the
    resident's access) seeds the first run, so the move reports the changes
    made since the last digest instead of absorbing them."""
    path = DIGEST_CURSOR if path is None else path
    text = None
    if _in_private(path):
        try:
            text = _owner_trust.read_owner_file(path).decode("utf-8")
        except FileNotFoundError:
            if path == DIGEST_CURSOR and LEGACY_DIGEST_CURSOR != path:
                text = _resident_io.read_text(LEGACY_DIGEST_CURSOR)
        except (OSError, _owner_trust.OwnerTrustError) as e:
            print(f"preferences: digest cursor refused: {e}", file=sys.stderr)
            return None
    else:
        text = _resident_io.read_text(path)
    if text is None:
        return None
    try:
        return _cursor_shape(json.loads(text))
    except ValueError:
        return None


def write_digest_cursor(seen: dict, path: Path | None = None) -> None:
    """Persist the digest snapshot: through owner_trust (mode 0600) in the
    owner-private directory, by atomic replace anywhere else."""
    path = DIGEST_CURSOR if path is None else path
    text = json.dumps(seen)
    if _in_private(path):
        _owner_trust.write_owner_file(path, text, mode=0o600)
        return
    try:
        import atomic_io as _atomic
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import atomic_io as _atomic
    _atomic.write_text(path, text)


def digest(data: dict, seen: dict | None) -> tuple[dict, dict]:
    """Rules added or retired since the last digest, and the settings
    changed (`settings`, only when one did).

    `seen` is the previous snapshot ({"rules": {id: status}, "settings":
    {key: value and provenance}}) or None when no cursor exists yet. A first run (seen is None) reports nothing and just
    seeds the snapshot, so the digest never dumps the whole store once. The
    new snapshot is returned for the caller to persist.
    """
    prev = (seen or {}).get("rules", {})
    now = {r.get("id"): r.get("status", "active") for r in data.get("rules", [])}
    stored = {k: v for k, v in (data.get("settings") or {}).items() if isinstance(v, dict)}
    marks = {k: json.dumps([v.get("value"), v.get("provenance")], sort_keys=True) for k, v in stored.items()}
    added, retired, changed = [], [], []
    if seen is not None:
        before = (seen or {}).get("settings") or {}
        changed = [{"key": k, "value": stored[k].get("value"), "provenance": _who_set(k, stored[k])}
                   for k in sorted(marks) if before.get(k) != marks[k]]
        changed += [{"key": k, "value": None, "provenance": "default"} for k in sorted(before) if k not in marks]
        by_id = {r.get("id"): r for r in data.get("rules", [])}
        for rid, st in now.items():
            was = prev.get(rid)
            if was is None and st == "active":
                added.append(by_id[rid])
            elif st == "retired" and was != "retired":
                retired.append(by_id[rid])
    report = {"added": added, "retired": retired}
    if changed:
        report["settings"] = changed
    return report, {"rules": now, "settings": marks}


def _who_set(key: str, rec: dict) -> str:
    """Who set a stored value, for the digest (setting_provenance)."""
    try:
        return setting_provenance(key, check_value(key, rec.get("value")), str(rec.get("provenance") or ""))
    except (ValueError, KeyError):
        return str(rec.get("provenance") or "")


DIGEST_MAX_LINES = 12


def _digest_lines(rules: list[dict], line) -> list[str]:
    """One bullet per distinct rule, a repeat count on duplicates, at most
    DIGEST_MAX_LINES bullets and then a count of the rest."""
    groups: dict[str, list] = {}
    for r in rules:
        text = line(r)
        groups.setdefault(text, []).append(r)
    out = [f"- {text}" + (f" (x{len(rs)})" if len(rs) > 1 else "")
           for text, rs in groups.items()]
    if len(out) > DIGEST_MAX_LINES:
        rest = len(out) - DIGEST_MAX_LINES
        out = out[:DIGEST_MAX_LINES] + [f"- {rest} more. Run `preferences.py list` to see all."]
    return out


def learned_changes(report: dict) -> list[dict]:
    """The settings the learner moved since the last digest (provenance
    `learned`): no one asked for them and there is nothing to act on, so
    they go to the digest's log, not into the message (docs/webchat.md,
    System notices)."""
    return [c for c in report.get("settings") or [] if c.get("provenance") == "learned"]


def render_digest(report: dict) -> str:
    """The digest as an assistant-voice message (STE), or '' when nothing
    changed. Every rule shapes what the EA surfaces or does, so the user
    reviews new ones and can catch a rule he did not set. A setting the
    learner moved is left out (learned_changes): the log has it."""
    added, retired = report.get("added") or [], report.get("retired") or []
    changed = [c for c in report.get("settings") or [] if c.get("provenance") != "learned"]
    if not added and not retired and not changed:
        return ""
    lines = [":memo: *Preferences changed.* Review these. Reply to correct any "
             "you did not set."]
    if added:
        lines += ["", f"*Added ({len(added)})*"]
        lines += _digest_lines(added, lambda r: (
            f"*{r.get('kind')}* [{', '.join(r.get('scopes') or [])}] {r.get('text')} "
            f"_via {source_label(r.get('source'))}_"))
    if retired:
        lines += ["", f"*Retired ({len(retired)})*"]
        lines += _digest_lines(retired, lambda r: (
            f"[{', '.join(r.get('scopes') or [])}] {r.get('text')}"))
    if changed:
        by = {"owner": "you", "assistant": "the assistant", "learned": "learned", "default": "back to default"}
        lines += ["", f"*Settings changed ({len(changed)})*"]
        lines += _digest_lines(changed, lambda c: (
            f"{c.get('key')}: back to the default" if c.get("provenance") == "default" else
            f"{c.get('key')} = {json.dumps(c.get('value'))} _via {by.get(c.get('provenance'), '?')}_"))
    return "\n".join(lines)


def _cmd_digest(args) -> int:
    data = with_privacy(load())
    seen = read_digest_cursor()
    report, new_seen = digest(data, seen)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(render_digest(report))
    if not args.dry_run:
        write_digest_cursor(new_seen)
    return 0


def _cmd_show(args) -> int:
    for r in with_privacy(load())["rules"]:
        if r.get("id") == args.id:
            print(json.dumps(r, indent=2, ensure_ascii=False))
            return 0
    print(json.dumps({"error": f"no rule with id {args.id!r}"}))
    return 2


def _value_arg(text: str):
    """--value as JSON when it parses (a number, a mapping, a list, null),
    else as the words given."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def _cmd_settings(args) -> int:
    data = load()
    rows = []
    for key, spec in SETTINGS.items():
        default = code_default(key)
        got = setting(key, default, data)
        rec = (data.get("settings") or {}).get(key) or {}
        row = {"key": key, "value": got.value, "provenance": got.provenance, "default": default,
               "kind": spec.kind, "says": spec.says}
        for k in ("quote", "date", "evidence"):
            if got.provenance != "default" and rec.get(k):
                row[k] = rec[k]
        rows.append(row)
    if args.json:
        print(json.dumps({"settings": rows}, indent=2, ensure_ascii=False, default=list))
        return 0
    for r in rows:
        by = {"default": "code default", "owner": "you set it", "assistant": "set in chat by the assistant",
              "learned": "learned from your record"}[r["provenance"]]
        value = NONE_SAYS.get(r["kind"], "not set") if r["value"] is None else json.dumps(r["value"], default=list)
        print(f"{r['key']} = {value}  ({by})")
        print(f"    {r['says']}; {KIND_SAYS[r['kind']]}")
    return 0


def _cmd_set_setting(args) -> int:
    quote = " ".join((args.quote or "").split())
    provenance = write_provenance()
    try:
        if args.key not in SETTINGS:
            if is_policy_key(args.key):
                raise ValueError(f"{args.key!r} names a rule Tacitus keeps in code, not a setting")
            raise ValueError(f"{args.key!r} is not a setting you can change (preferences.py settings lists them)")
        if provenance != "owner" and not quote:
            raise ValueError("a setting changes on the user's own words: add --quote \"<their words>\"")
        rec = update(lambda d: set_setting(d, args.key, _value_arg(args.value), provenance=provenance,
                                           quote=quote, source=args.source))
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    out = {"set": rec, "file": str(PREFS_FILE)}
    if _stage_owner_check("setting", args.key, quote, value_text=args.value):
        out["owner_check"] = OWNER_CHECK_SAYS
    print(json.dumps(out, ensure_ascii=False))
    return 0


def _cmd_reset_setting(args) -> int:
    try:
        rec = update(lambda d: reset_setting(d, args.key))
    except KeyError as e:
        print(json.dumps({"error": str(e).strip("'\"")}))
        return 2
    print(json.dumps({"reset": rec, "file": str(PREFS_FILE)}, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="User preference rules (personalization layer)", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("render", help="prompt block for the given scopes and/or skill files", allow_abbrev=False)
    p.add_argument("--scope", action="append")
    p.add_argument("--skill", action="append", help="skill file whose <!-- scopes: --> header to read")
    p = sub.add_parser("list", help="rules on file", allow_abbrev=False)
    p.add_argument("--scope", action="append")
    p.add_argument("--all", action="store_true", help="include retired rules")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("add", help="record a rule", allow_abbrev=False)
    p.add_argument("--kind", required=True, choices=KINDS)
    p.add_argument("--scope", action="append", required=True)
    p.add_argument("--text", required=True, help="the rule, one or two sentences")
    p.add_argument("--quote", help="the user's exact words, when they said it")
    p.add_argument("--date")
    p.add_argument("--source", default="edit", choices=SOURCES)
    p.add_argument("--id")
    p.add_argument("--match", help="privacy rules: person:<address>, name:<name>, domain:<domain>, "
                                    "topic or engaged")
    p.add_argument("--level", help="privacy rules: local, facts, summary or full")
    p = sub.add_parser("calibrate", help="record how a run landed / what the user said", allow_abbrev=False)
    p.add_argument("--scope", required=True)
    p.add_argument("--note", required=True)
    p.add_argument("--date")
    p = sub.add_parser("retire", help="retire a rule (kept for the record)", allow_abbrev=False)
    p.add_argument("--id", required=True)
    p.add_argument("--note")
    p.add_argument("--quote", help="the user's exact words; required to withdraw a privacy rule")
    p = sub.add_parser("show", allow_abbrev=False)
    p.add_argument("--id", required=True)
    p = sub.add_parser("digest", help="rules added/retired since the last digest", allow_abbrev=False)
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true",
                   help="do not advance the cursor (preview)")
    p = sub.add_parser("settings", help="the settings code reads, with who set each", allow_abbrev=False)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("set-setting", help="set a setting on the user's words", allow_abbrev=False)
    p.add_argument("--key", required=True)
    p.add_argument("--value", required=True, help="the value: a number, \"2 workdays\", \"1,3,5\" or JSON")
    p.add_argument("--quote", help="the user's exact words; required outside the owner's own process")
    p.add_argument("--source", default="chat", choices=SOURCES)
    p = sub.add_parser("reset-setting", help="drop a setting's value: the code default applies",
                       allow_abbrev=False)
    p.add_argument("--key", required=True)
    p = sub.add_parser("apply-staged", help="replay the writes a sandboxed turn staged", allow_abbrev=False)
    p.add_argument("--user-text-file", help="the user's message this turn ('-' reads stdin); "
                                            "a rule whose quote is not in it is refused")
    argv = list(sys.argv[1:] if argv is None else argv)
    args = ap.parse_args(argv)
    handler = {"render": _cmd_render, "list": _cmd_list, "add": _cmd_add,
               "calibrate": _cmd_calibrate, "retire": _cmd_retire,
               "show": _cmd_show, "digest": _cmd_digest, "settings": _cmd_settings,
               "set-setting": _cmd_set_setting, "reset-setting": _cmd_reset_setting,
               "apply-staged": _cmd_apply_staged}[args.cmd]
    try:
        if args.cmd in ("add", "retire"):
            return handler(args, argv)
        return handler(args)
    except OSError as e:
        # The sandbox of a Codex turn holds no config folder: the write
        # waits for apply-staged, which the bot runs after the turn.
        if _APPLYING or args.cmd not in STAGED_VERBS["preferences"] or not sandbox_refused(e):
            raise
        stage("preferences", argv)
        print(json.dumps({"status": "staged", "file": str(STAGED_FILE),
                          "note": "applied after this turn when the quote is the user's words"}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
