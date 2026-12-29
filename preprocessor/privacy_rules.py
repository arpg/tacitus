#!/usr/bin/env python3
"""Keep levels: how much of one message a hosted model may see. A hosted
model is any frontier model the EA runs on: Claude, Codex, or one added
later. Every check here keys on that class, never on a model's name
(model_routing.is_hosted). docs/remote-llm.md, "Keep from frontier models".

Four levels, from the most private:

  local    the cron lanes drop it and the mediator refuses a cron read of
           it; a chat read gets the local model's record, never the text;
           its files are never read or described
  facts    code-derived fields only (mail_privacy.FACT_FIELDS): sender,
           subject, dates, offered and accepted times, the kind of ask,
           the deadline, file names and flags; no text and no summary
  summary  the local model's record: the summary, the ask, the deadline.
           The EA tracks the thread, drafts through the writer and
           schedules; it never reads the text or the files
  full     ordinary mail

The level comes from matchers checked in this order:

  participant  anyone on the keep list (`keep_from_frontier` in
               remote-llm.json, owner-private): local. No rule in the
               preferences store raises it.
  person       a rule the user gave for one address, a name or a domain.
               A domain rule only keeps mail closer (local or facts); a
               rule that opens mail names one person's address. A name is
               the sender's to choose, so a rule by name only ever makes
               mail closer than it would be without the rule: a new one
               that would open mail is refused (check(new=True)), and an
               older one opens nothing (decide).
  quoted       the people whose words a message quotes, by the address on
               the quote: each counts as the sender of a message of his own
               for the keep list and the rules above, on every message, and
               the strictest level holds. A rule that opens a person opens
               nothing where he is quoted. A quote that gives a name and no
               address is held to the rules by name.
  topic        mail from outside the institution that the admissions
               filter scores as applicant mail: local by default.
  engaged      evidence the resident cannot write: the user's own message,
               a thread the user has sent in, an address the user has sent
               mail to (the engaged-person store, filled from the user's
               sent mail by an owner process), or a sender or thread the
               user moved back from the admissions folder: topic mail
               rises to the engaged rule's level (summary, the ceiling the
               owner chose). Only the user's own acts count (OWNER_ACTS),
               and a message is the user's own act when his mailbox shows
               that he sent it (own_mail.py), not by its sender line.
               What the sender chose is no evidence: words that say the
               message answers the user, words that introduce a student,
               a colleague copied on it. The admissions filter still
               leaves such a message in the inbox, and it stays kept
               until the user answers from the mailbox the EA reads.
               The project store, the style profiles, the VIP file and
               the list settings are resident space and never count. (Which addresses are the user's and
               which domains are internal still comes from the profile,
               user-profile.json, as everywhere else.)
  opened       a thread the user opened himself, with the button on its
               item in the web chat (opened_threads in the owner store,
               open_thread): its topic mail is full, new messages too. The
               keep list and a rule that keeps a person stay as they are,
               for a person whose words are quoted too.
  attachments  the files on topic mail stay local at every level; a
               file is read only at full.

With a local model and the mail switch on, every matcher above counts. The
rules the user stated himself hold on every other install too (stated_holds):
with no local model, or with the mail switch off, mail one of them keeps is
decided by them alone (stated), the keep list and the built-in rules stay out
of it, and a rule at `summary` holds at `facts`, since nobody writes a summary
of the mail there.

A Teams chat is held to the keep list and the person, name and domain
rules (chat_decision), for every person in it.

The rules are a policy, so they live with the owner, beside the keep list:
`privacy-rules.json` in the owner-private directory (STORE_FILE), read and
written only by an owner process. The built-in rules are seeded there, so
`preferences.py list --scope privacy` shows them and `retire --id <id>`
withdraws one (the keep-list rule follows the private config and cannot
be retired). A rule the user adds outranks them:

    preferences.py add --kind instruction --scope privacy \\
        --text "Treat Pat Doe as a normal correspondent." \\
        --quote "<the user's words>" --match person:pat@example.org --level full

In an owner process (the owner's own shell) that writes the owner store at
once. In any other process (a chat turn, a scheduled run, a plugin) the
change is staged (owner_staged.py) and the bot applies it after the turn
only when the quoted words are the user's own words in that turn's
message. The first owner read adopts the privacy rules the preferences
store held before (adopt()); from then on a privacy rule in the
preferences store does nothing. A copy for display (VIEW_FILE, in the EA
tree's state folder) is rewritten by the owner after every change and
kept in step after chat turns; no decision reads it in an owner process.

The level is decided again at each read from the facts the extraction
stored (keep_facts on the record), the rules and the engagement now, so a
reply the user sends today lifts the applicant's earlier mail too.

    privacy_rules.py show [--json]     the rules in force, in plain words
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import remote_llm  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402

LEVELS = ("local", "facts", "summary", "full")
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
# The words every surface uses for a level.
PLAIN = {"local": "Kept on your machine", "facts": "Facts only", "summary": "Summary",
         "full": "Normal mail"}
SCOPE = "privacy"
MATCHES = ("participant", "topic", "engaged", "attachments", "person", "name", "domain")
PERSON_MATCHES = ("person", "name", "domain")
OPEN_LEVELS = ("summary", "full")
# The levels a rule by name or by domain may set: the rest of the ladder.
CLOSER_LEVELS = tuple(lvl for lvl in LEVELS if lvl not in OPEN_LEVELS)

# The built-in rules, seeded into the store. Their text is what the user
# reads in `preferences.py list --scope privacy`: it comes from here, never
# from the stored row (`shown`), so it says what the code does.
DEFAULTS = (
    {"id": "privacy-keep-list", "privacy": {"match": "participant", "level": "local"},
     "text": "With the mail gate on, mail with anyone on your keep list stays on your machine. "
             "With full chat reads on, a chat message you type can still read it. The list is "
             "in your private settings; change it there."},
    {"id": "privacy-applicant-mail", "privacy": {"match": "topic", "level": "local"},
     "text": "With the mail gate on, mail from prospective students stays on your machine. "
             "With full chat reads on, a chat message you type can still read it."},
    {"id": "privacy-engaged-applicants", "privacy": {"match": "engaged", "level": "summary"},
     "text": "With the mail gate on, once you have written to an applicant, the assistant may "
             "read a short summary of their mail, made on your machine. With full chat reads on, "
             "a chat message you type can still read the mail itself."},
    {"id": "privacy-applicant-files", "privacy": {"match": "attachments", "level": "local"},
     "text": "With the mail gate on, files that prospective students send stay on your machine. "
             "With full chat reads on, a chat message you type can still read them."},
)
DEFAULT_IDS = tuple(d["id"] for d in DEFAULTS)
# A rule that follows the private config: the store shows it, and only
# the config changes it.
FIXED_IDS = ("privacy-keep-list",)

# The rules in force: owner-private, beside remote-llm.json.
STORE_FILE = "privacy-rules.json"
STORE_LOCK = ".privacy-rules.lock"
# Beside it: the rules when all of them could last be read (_last_good), and
# a store that could not, which a repair took away (repair).
LAST_FILE = "privacy-rules-last.json"
DAMAGED_FILE = "privacy-rules-damaged.json"
# What the user types to have them put back (owner_staged.py).
REPAIR_WORDS = "repair my privacy rules"
# The threads the user opened himself, in that store: [{"conversation_id", "at"}].
OPENED = "opened_threads"
# The owner's copy for display in resident space (state/); never a source.
VIEW_FILE = "privacy-rules-view.json"
ENGAGED_FILE = "engaged.json"
ENGAGED_CAP = 5000
# What a store that counts was filled from: mail the mailbox shows as sent
# (own_mail.py). A store with another version lifts nothing.
ENGAGED_VERSION = 2
CTX_TTL_S = 120.0
PARTICIPANT_CAP = 20
# Why mail or a chat is kept while the rules cannot be read.
UNREAD = "the rules cannot be read"

_ADDR = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# What no single person's name holds: a list of names, or an address.
_NOT_ONE_NAME = re.compile(r"[;<>]|\S@\S")
_DOMAIN = re.compile(r"(?<![\w@.])@?((?:[a-z0-9-]+\.)+[a-z]{2,})\b", re.I)


class RuleError(ValueError):
    """A privacy rule the code cannot apply, in plain words."""


# ── levels ────────────────────────────────────────────────────────────

def rank(level: str) -> int:
    return RANK.get(level, RANK["full"])


def stricter(a: str, b: str) -> str:
    return a if rank(a) <= rank(b) else b


def plain(level: str) -> str:
    return PLAIN.get(level, PLAIN["full"])


# Words that name a level, checked in this order ("keep everything" is
# local before "everything" is read as full).
_LEVEL_WORDS = (
    ("local", re.compile(r"\b(?:on (?:my|this|your) (?:own )?(?:machine|computer|server)|local(?:ly)?|"
                         r"keep (?:it|them|all|everything)|nothing at all|see nothing|never)\b", re.I)),
    ("facts", re.compile(r"\b(?:facts?|who (?:wrote|sent)|only who|when it came|not (?:the )?words|"
                         r"not what)\b", re.I)),
    ("summary", re.compile(r"\bsummar(?:y|ies|ise|ize)\b", re.I)),
    ("full", re.compile(r"\b(?:normal(?:ly)?|ordinary|like any other|full|everything|all of it)\b", re.I)),
)


def parse_level(text: str, answers: dict | None = None) -> str:
    """The level a user's words name, or ''. `answers` maps a numbered
    answer ("1", "2", "3") to its level, for a question that lists them."""
    t = " ".join(str(text or "").split())
    if not t:
        return ""
    if t.lower() in LEVELS:
        return t.lower()
    m = re.match(r"^\(?([1-9])\)?(?:[.):\s]|$)", t)
    if answers and m and m.group(1) in answers:
        return answers[m.group(1)]
    for level, rx in _LEVEL_WORDS:
        if rx.search(t):
            return level
    return ""


def name_key(name: str) -> str:
    """'Doe, Pat' and 'Pat Doe' are one person: sorted lowercase words of
    two or more letters, at least two of them (admissions_filter's key)."""
    words = sorted(w for w in re.findall(r"[a-z]{2,}", (name or "").lower()))
    return " ".join(words) if len(words) >= 2 else ""


def _domain_of(addr: str) -> str:
    return (addr or "").rsplit("@", 1)[-1].strip().lower()


def _in_domain(addr: str, dom: str) -> bool:
    d = _domain_of(addr)
    return bool(d and dom and (d == dom or d.endswith("." + dom)))


# ── rules ─────────────────────────────────────────────────────────────

def name_opens_refusal() -> str:
    """Why a new rule by name may not open mail, in plain words."""
    closer = " or ".join(plain(lvl).lower() for lvl in CLOSER_LEVELS)
    return ("a rule that opens mail needs the person's email address, not a name: anyone can send "
            f"mail under any name. Give the address. A rule by name can only keep mail closer ({closer}).")


def check(priv: dict, *, new: bool = False) -> dict:
    """A privacy matcher made whole, or RuleError: a known match, a level,
    a value that can match mail where the match needs one and none where it
    does not, and no domain-wide opening. With `new` (a rule being made),
    no rule by name that opens mail either; a rule already in the store is
    read as it is, and decide() keeps only the closing effect of one by
    name."""
    if not isinstance(priv, dict):
        raise RuleError("a privacy rule needs a match and a level")
    match = str(priv.get("match") or "").strip().lower()
    level = str(priv.get("level") or "").strip().lower()
    value = priv.get("value") or ""
    if match not in MATCHES:
        raise RuleError(f"the match must be one of {', '.join(MATCHES)}")
    if level not in LEVELS:
        raise RuleError(f"the level must be one of {', '.join(LEVELS)}")
    out = {"match": match, "level": level}
    if match not in PERSON_MATCHES:
        if value:
            raise RuleError(f"a rule for {match} names nobody; a rule for one sender is a person, name or "
                            "domain rule")
    else:
        value = value.strip() if isinstance(value, str) else ""
        if match == "person":
            value = value.lower().lstrip("<").rstrip(">")
            if not (_ADDR.fullmatch(value) and remote_llm._KEEP_ENTRY["addresses"].fullmatch(value)):
                raise RuleError("a person rule names one email address")
        elif match == "domain":
            value = value.lower().lstrip("@.").rstrip(".")
            if "." not in value or not remote_llm._KEEP_ENTRY["domains"].fullmatch(value):
                raise RuleError("a domain rule names one domain, such as example.org")
            if level in OPEN_LEVELS:
                raise RuleError("a rule that opens mail names one person; a whole domain can only "
                                "be kept closer (local or facts)")
        else:
            if not name_key(value) or _NOT_ONE_NAME.search(value):
                raise RuleError("a name rule needs one person's first and last name; or give the address")
            if new and level in OPEN_LEVELS:
                raise RuleError(name_opens_refusal())
        out["value"] = value
    return out


def parse_rule(text: str) -> dict | None:
    """A matcher read from a plain sentence, or None: an address, a domain
    or a name ("treat <name> as ..."), and a level word. Shapes: "Treat
    <person> as a normal correspondent." and "Keep everything from
    <domain> on my machine." """
    t = " ".join(str(text or "").split())
    level = parse_level(t)
    if not level:
        return None
    m = _ADDR.search(t)
    if m:
        return {"match": "person", "value": m.group(0).lower(), "level": level}
    m = _DOMAIN.search(t)
    if m:
        return {"match": "domain", "value": m.group(1).lower(), "level": level}
    m = re.search(r"\btreat\s+(.+?)\s+as\b", t, re.I)
    if m and name_key(m.group(1)):
        return {"match": "name", "value": m.group(1).strip(), "level": level}
    return None


def rule_privacy(rule: dict) -> dict | None:
    """The checked matcher of one store rule, or None when the rule names
    none the code can apply."""
    try:
        if isinstance(rule.get("privacy"), dict):
            return check(rule["privacy"])
        parsed = parse_rule(rule.get("text") or "")
        return check(parsed) if parsed else None
    except RuleError:
        return None


def prefs_path() -> Path:
    """The preferences store as the EA_DIR of this call names it: where the
    privacy rules lived before the owner store (adopt() reads it once)."""
    ea = _owner_trust.ea_dir()
    return ea / "config" / "preferences.json"


def view_path() -> Path:
    """The owner's copy of the rules for display, in the EA tree's state."""
    ea = _owner_trust.ea_dir()
    return ea / "state" / VIEW_FILE


def store_path() -> Path:
    """The rules in force: owner-private, beside the keep list."""
    import owner_trust
    return owner_trust.private_dir() / STORE_FILE


def owner() -> bool:
    """True in an owner process: the only kind that reads the rules in
    force or changes them."""
    return bool(remote_llm._owner())


def _is_privacy(rule: dict) -> bool:
    scopes = rule.get("scopes")
    return isinstance(scopes, list) and SCOPE in [str(s).strip().lower() for s in scopes]


def _rid(rule) -> str:
    """The entry's id, or "" for one that has none or whose id is no text."""
    rid = rule.get("id") if isinstance(rule, dict) else None
    return rid if isinstance(rid, str) else ""


# The entries of a store read from a file that are no rule at all, with
# their places: every reader of `rules` gets objects alone, and a write
# puts these back (_entries), so a repair still finds them.
_ASIDE = "_aside"


def _shape(raw) -> dict | None:
    """A store read from a file: {"version", "rules": [...], ...}, or None
    when it is not one."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        return None
    aside = [(i, r) for i, r in enumerate(raw["rules"]) if not isinstance(r, dict)]
    return {**{k: v for k, v in raw.items() if k != _ASIDE},
            "rules": [r for r in raw["rules"] if isinstance(r, dict)], **({_ASIDE: aside} if aside else {})}


def _entries(data: dict) -> list:
    """The store's entries as its file holds them, the ones _shape set
    aside at their places."""
    out = list(data.get("rules") or [])
    for i, r in data.get(_ASIDE) or []:
        out.insert(i, r)
    return out


class StoreError(RuntimeError):
    """The owner store, or the preferences store it is made from, exists
    and cannot be read. `path` is the file to repair."""

    def __init__(self, message: str, path: Path | None = None):
        super().__init__(message)
        self.path = path or store_path()


def read_store() -> dict | None:
    """The owner store, or None when there is none yet. Owner process only;
    StoreError when the file fails the owner checks or is not a store."""
    if not owner():
        raise PermissionError("the privacy rules in force are read only by an owner process")
    import owner_trust
    try:
        raw = json.loads(owner_trust.read_owner_file(store_path()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, owner_trust.OwnerTrustError) as e:
        raise StoreError(f"{store_path()} is unreadable: {str(e)[:160]}") from None
    data = _shape(raw)
    if data is None:
        raise StoreError(f"{store_path()} holds no rules list")
    return data


def _write_store(data: dict) -> None:
    import owner_trust
    doc = {"_doc": "The keep rules in force (privacy_rules.py). Change them in chat, or as the owner with "
                   "preferences.py add|retire --scope privacy; a privacy rule in the preferences store does "
                   "nothing.",
           **{k: v for k, v in data.items() if not str(k).startswith("_")}, "rules": _entries(data)}
    doc.setdefault("version", 1)
    owner_trust.write_owner_file(store_path(), (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode(),
                                 mode=0o600)
    _remember(data)


def _last_good() -> dict | None:
    """The rules as they were when all of them could last be read, or None
    when no copy says."""
    import owner_trust
    try:
        data = _shape(json.loads(owner_trust.read_owner_file(store_path().with_name(LAST_FILE))))
    except Exception:
        return None
    return None if data is None or unreadable(data) else data


def _remember(data: dict) -> None:
    """Keep a copy of rules that can all be read, for the day they cannot
    (stated_holds, repair). Never raises: a process that may not write it,
    such as the sandboxed mail service, leaves it to the others."""
    if data.get("unread") or unreadable(data):
        return
    doc = {k: v for k, v in data.items() if not str(k).startswith("_")}
    try:
        if _last_good() != doc:
            import owner_trust
            owner_trust.write_owner_file(store_path().with_name(LAST_FILE),
                                         (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode(), mode=0o600)
    except Exception:
        pass


def repair() -> list[dict]:
    """Put the rules back where they, or an entry of them, cannot be read:
    the entries that can be read as they are, and each rule of the last good
    copy that is not among them. The damaged file stays beside the new one
    (DAMAGED_FILE). The user's own rules in force come back. Owner process
    only (change), on the user's own words (owner_staged.py)."""
    if not owner():
        raise PermissionError("the privacy rules are repaired only in the owner's process")
    with _store_lock():
        try:
            data = read_store() or adopt()
        except StoreError:
            data = None
        if data is None or unreadable(data):
            last = _last_good() or {}
            now = {**last, **{k: v for k, v in (data or {}).items() if k != _ASIDE}}
            now["rules"] = [r for r in (data or {}).get("rules") or [] if _readable(r)]
            have = {_rid(r) for r in now["rules"]}
            now["rules"] += [r for r in last.get("rules") or [] if _rid(r) not in have]
            seed(now)
            if os.path.lexists(store_path()):
                os.replace(store_path(), store_path().with_name(DAMAGED_FILE))
            _write_store(now)
            data = now
    write_view(data)
    reset()
    return [r for r in effective(shown(data)) if not r["builtin"]]


@contextmanager
def _store_lock():
    """One writer of the owner store at a time, across processes."""
    import owner_trust
    d = owner_trust.private_dir()
    owner_trust.check_owner_dir(d)
    fd = os.open(str(d / STORE_LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# What a preferences store may hold beside its rules (preferences._empty).
_BESIDE_RULES = ("version", "calibration", "settings")


def _legacy() -> list:
    """The preferences store's entries that adopt() takes over: its privacy
    rules, and an entry with a matcher that is not written as one, which the
    owner store then names (unreadable). No file is a new install, with
    none, and so is a file with no `rules` and no part it does not know;
    a blank file may be one that lost its text. StoreError when there is one and it cannot be read."""
    import resident_io
    path = prefs_path()
    text = resident_io.read_text(path)
    if text is None:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return []
        except OSError:
            pass
        raise StoreError(f"{path} is unreadable", path)
    try:
        raw = json.loads(text)
    except ValueError:
        raw = None
    if isinstance(raw, dict) and all(k in _BESIDE_RULES or k.startswith("_") for k in raw):
        return []       # settings alone: the preferences store reads it so too
    data = _shape(raw)
    if data is None:
        raise StoreError(f"{path} holds no rules list", path)
    return [r for r in data["rules"] if _is_privacy(r) or r.get("privacy") is not None]


def adopt() -> dict:
    """Make the owner store from the privacy rules the preferences store
    holds now (its privacy-scoped rules, active and retired, as they are),
    with any missing built-in rule seeded, so the rules in force on the day
    of the move stay in force. Owner process, under the store lock; the
    store is made once, and a privacy rule in the preferences store does
    nothing after that. StoreError, with nothing written, while the
    preferences store cannot be read: the next read tries again."""
    rules = _legacy()
    data = _shape({"version": 1, "rules": rules,
                   "adopted": {"at": _now_iso(), "from": "preferences.json", "rules": len(rules)}})
    seed(data)
    _write_store(data)
    write_view(data)
    return data


def _owner_data() -> dict:
    """The owner store, adopted on the first read. A store that cannot be
    read, or made, gives the built-in rules alone, marked `unread` (the file
    to repair): decide then gives no mail above facts, and chat_decision
    keeps every chat."""
    try:
        data = read_store()
        if data is not None:
            return data
        with _store_lock():
            data = read_store()
            return data if data is not None else adopt()
    except Exception as e:
        print(f"privacy_rules: the rules in force are unreadable, the built-in rules apply: {str(e)[:160]}",
              file=sys.stderr)
        return {"rules": [], "unread": str(getattr(e, "path", None) or store_path())}


def _view_data() -> dict:
    """The owner's copy for display (any other process); empty when there
    is none yet (the built-in rules then apply as code holds them)."""
    try:
        import resident_io
        text = resident_io.read_text(view_path())
        data = _shape(json.loads(text)) if text else None
    except Exception:
        data = None
    return data or {"rules": []}


def rules_data() -> dict:
    """The privacy rules: the owner store in an owner process (the rules in
    force), the owner's copy for display in any other. A process other than
    the owner's decides nothing a hosted model sees: the mediator and the
    owner's mail tick make every such decision."""
    return shown(_owner_data() if owner() else _view_data())


def _answer_text(rule: dict) -> str | None:
    """The sentence a pack's privacy question has now for the level of a
    rule its answer made (onboarding.record_answer names it
    `onboarding-<question>`, with a number behind a second one); None for
    any other rule, and when no pack words that level. Never raises."""
    rid = str(rule.get("id") or "")
    if rule.get("source") != "onboarding" or not _is_privacy(rule):
        return None
    try:
        import onboarding
        import packs
        level = (rule_privacy(rule) or {}).get("level")
        for name in packs.names():
            for q in ((packs._pack(name) or {}).get("questions") or {}).get("questions") or []:
                base = onboarding.RULE_PREFIX + str(q.get("id") or "")
                if isinstance(q.get("privacy"), dict) and re.fullmatch(re.escape(base) + r"(-\d+)?", rid):
                    return (q.get("rule_texts") or {}).get(level) or None
    except Exception:
        pass
    return None


def shown(data: dict) -> dict:
    """The rules as the user reads them: a built-in one, and one made by the
    answer to a pack's privacy question, has the text the code holds now,
    whatever text it was stored with. `data` is not changed."""
    texts = {d["id"]: d["text"] for d in DEFAULTS}

    def row(r):
        text = (texts.get(_rid(r)) or _answer_text(r)) if isinstance(r, dict) else None
        return {**r, "text": text} if text else r
    return {**data, "rules": [row(r) for r in data.get("rules") or []]}


def change(mutator):
    """Change the rules in force: `mutator(data)` edits the owner store in
    place; its return value comes back. Owner process only (PermissionError
    elsewhere): a resident process stages the change (owner_staged.py)."""
    if not owner():
        raise PermissionError("a privacy rule changes only in the owner's process; it is staged "
                              "and applied after the turn when the words are the user's")
    with _store_lock():
        data = read_store()
        if data is None:
            data = adopt()
        result = mutator(data)
        _write_store(data)
    write_view(data)
    reset()
    return result


# How long a changed rule waits for the items' labels (relabel): well under
# the time the owner's step after a chat turn gives the whole command.
RELABEL_S = 20


def relabel() -> None:
    """Give every item the level the rules in force give it now
    (mail_privacy.sync_levels), for the commands that change a rule: a
    label then follows the rule at once, also where no mail tick runs.
    Never raises, and waits RELABEL_S at most, so a busy ledger does not
    make a saved rule read as a failed command: the next mail tick or
    preprocess run writes what is left."""
    def work():
        try:
            import mail_privacy
            mail_privacy.sync_levels()
        except Exception as e:
            print(f"privacy_rules.relabel: {str(e)[:120]}", file=sys.stderr)
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(RELABEL_S)


def _opened(data: dict | None) -> set[str]:
    """The conversation ids of the threads the user opened himself."""
    rows = (data or {}).get(OPENED)
    return {str(r["conversation_id"]) for r in (rows if isinstance(rows, list) else ())
            if isinstance(r, dict) and r.get("conversation_id")}


def open_thread(conv: str, on: bool = True) -> bool:
    """Open one thread to the hosted models, or (`on` False) keep it as the
    rules say again. True when that changed the store. The user's own click
    alone calls it (thread_keep.show). Owner process only (change)."""
    conv = str(conv or "").strip()
    if not conv:
        return False

    def edit(data):
        if (conv in _opened(data)) == on:
            return False
        rows = [r for r in data.get(OPENED) or [] if isinstance(r, dict) and r.get("conversation_id") != conv] \
            if isinstance(data.get(OPENED), list) else []
        data[OPENED] = rows + ([{"conversation_id": conv, "at": _now_iso()}] if on else [])
        return True
    return change(edit)


def _view_text(data: dict) -> str:
    doc = {"_doc": "A copy of your privacy rules, for display. The rules in force are in the owner's "
                   "private settings; a change to this file does nothing and is overwritten.",
           "version": 1, "rules": [r for r in shown(data)["rules"] if isinstance(r, dict)]}
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def write_view(data: dict, path: Path | None = None) -> bool:
    """Write the copy for display (owner process, with the resident's
    access) at `path`, else view_path(). Never raises."""
    try:
        import resident_io
        return resident_io.replace_text(path or view_path(), _view_text(data))
    except Exception as e:
        print(f"privacy_rules: the copy for display was not written: {str(e)[:120]}", file=sys.stderr)
        return False


def sync_view() -> bool:
    """Rewrite the copy for display when it differs from the rules in force
    (owner process; a no-op elsewhere). True when it was rewritten."""
    if not owner():
        return False
    try:
        data = read_store()
    except Exception:
        return False
    if data is None:
        return False
    try:
        import resident_io
        if resident_io.read_text(view_path()) == _view_text(data):
            return False
    except Exception:
        pass
    return write_view(data)


def is_rule_id(rule_id: str, data: dict | None = None) -> bool:
    """Whether `rule_id` names a privacy rule: a built-in one, or one in the
    rules (`data`, else rules_data())."""
    rid = str(rule_id or "").strip()
    if not rid:
        return False
    if rid in DEFAULT_IDS:
        return True
    data = data if data is not None else rules_data()
    return any(r.get("id") == rid for r in data.get("rules") or [] if isinstance(r, dict))


def effective(data: dict | None = None) -> list[dict]:
    """The rules in force, in the order they are checked: the user's own
    (newest first), then the built-in ones that are not retired. A
    built-in rule missing from the store applies as code holds it, and so
    does one whose status is no known one. Each row: {"id", "match",
    "level", "value"?, "text", "source", "builtin"}."""
    data = data if data is not None else rules_data()
    rules = [r for r in data.get("rules") or [] if isinstance(r, dict)]
    by_id = {_rid(r): r for r in rules}
    own = []
    for i, r in enumerate(rules):
        if _rid(r) in DEFAULT_IDS or not _is_privacy(r) or r.get("status", "active") != "active":
            continue
        p = rule_privacy(r)
        if p:
            own.append((str(r.get("date") or ""), i, {**p, "id": _rid(r), "text": r.get("text") or "",
                                                     "source": r.get("source") or "", "builtin": False}))
    own.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = [row for _d, _i, row in own]
    for d in DEFAULTS:
        row = by_id.get(d["id"])
        if row is not None and row.get("status") == "retired" and d["id"] not in FIXED_IDS:
            continue
        out.append({**d["privacy"], "id": d["id"], "text": d["text"],
                    "source": "default", "builtin": True})
    return out


def _readable(entry) -> bool:
    """The code can say what this entry of the store does: a retired rule,
    a built-in one, or an active privacy rule with a matcher and a level.
    An entry with a built-in rule's id is that rule as the code holds it
    (effective), so one that asks for something else, or for a closer
    level, is not read."""
    if not isinstance(entry, dict) or entry.get("status", "active") not in ("active", "retired") or \
            not isinstance(entry.get("id", ""), str):
        return False
    if entry.get("status") == "retired":
        return True
    p = rule_privacy(entry)
    held = next((d["privacy"] for d in DEFAULTS if d["id"] == entry.get("id")), None)
    if held is None:
        return _is_privacy(entry) and p is not None
    return entry.get("privacy") is None or \
        bool(p) and p["match"] == held["match"] and rank(p["level"]) >= rank(held["level"])


def unreadable(data: dict | None = None) -> list[int]:
    """The numbers (from 1, in the store's order) of the entries the code
    cannot read as a rule. With one of them the whole store counts as
    unread (build_context): nobody can say whom the entry names."""
    data = data if data is not None else rules_data()
    return [n for n, r in enumerate(_entries(data), 1) if not _readable(r)]


def seed(data: dict) -> list[str]:
    """Add the built-in rules the store lacks (an edit of `change`);
    returns their ids. A retired one is not brought back."""
    have = {_rid(r) for r in data.get("rules") or []}
    added = []
    for d in DEFAULTS:
        if d["id"] in have:
            continue
        data.setdefault("rules", []).append({
            "id": d["id"], "kind": "instruction", "scopes": [SCOPE], "text": d["text"], "quote": "",
            "date": date.today().isoformat(), "source": "default", "status": "active",
            "privacy": dict(d["privacy"])})
        added.append(d["id"])
    return added


def ensure_seeded(path: Path | None = None) -> list[str] | None:
    """Seed the built-in rules into the owner store when any is missing
    (adopting the store first when there is none); the ids added, or None
    when the store could not be written. Outside an owner process there is
    nothing to seed ([]). Never raises: the rules apply from code either
    way. `path` is not read; it is kept for older callers."""
    if not owner():
        return []
    try:
        data = _owner_data()
        have = {_rid(r) for r in data.get("rules") or []}
        if all(i in have for i in DEFAULT_IDS):
            return []
        return change(seed) or []
    except Exception as e:
        print(f"privacy_rules: the built-in rules were not seeded: {str(e)[:120]}", file=sys.stderr)
        return None


def _first(rules: list[dict], match: str) -> dict | None:
    return next((r for r in rules if r.get("match") == match), None)


# ── the engaged-person store (owner-private) ──────────────────────────

def _store_path() -> Path:
    return remote_llm.store_dir() / ENGAGED_FILE


def _engaged_raw() -> dict:
    """The engaged store as it is on disk, or {} (outside an owner process,
    none, unreadable, or filled by another rule: ENGAGED_VERSION)."""
    if not remote_llm._owner():
        return {}
    try:
        import owner_trust
        raw = json.loads(owner_trust.read_owner_file(_store_path()))
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"privacy_rules: the engaged store is unreadable: {str(e)[:120]}", file=sys.stderr)
        return {}
    return raw if isinstance(raw, dict) and raw.get("version") == ENGAGED_VERSION else {}


def engaged_current() -> bool:
    """Whether there is an engaged store that counts."""
    return bool(_engaged_raw())


def load_engaged() -> dict[str, str]:
    """{address: when the user last wrote to it}. Empty outside an owner
    process."""
    people = _engaged_raw().get("people")
    return {str(k).lower(): str(v) for k, v in (people or {}).items() if isinstance(k, str) and "@" in k}


def note_engaged(sent: dict[str, str], *, fresh: bool = False) -> int:
    """Record {address: when} for mail the user sent; the number of
    addresses new to the store. `fresh` writes the store from `sent` alone.
    Owner process; a no-op elsewhere."""
    if not (sent or fresh) or not remote_llm._owner():
        return 0
    import owner_trust
    people = {} if fresh else load_engaged()
    new = 0
    for addr, at in sent.items():
        a = str(addr or "").strip().lower()
        if not _ADDR.fullmatch(a):
            continue
        if a not in people:
            new += 1
        if str(at or "") > people.get(a, ""):
            people[a] = str(at or "")
    if len(people) > ENGAGED_CAP:
        people = dict(sorted(people.items(), key=lambda kv: kv[1], reverse=True)[:ENGAGED_CAP])
    owner_trust.write_owner_file(_store_path(), (json.dumps({"version": ENGAGED_VERSION, "people": people}) + "\n").encode(),
                                 mode=0o600)
    _CTX.update(at=0.0, ctx=None)
    return new


# ── the context of a decision ─────────────────────────────────────────

_CTX: dict = {"at": 0.0, "ctx": None, "store": None}


def _store_mark():
    """What changes when the owner store is written; None where it cannot
    be seen."""
    try:
        st = os.stat(store_path())
        return st.st_mtime_ns, st.st_ino
    except Exception:
        return None


def reset() -> None:
    """Drop the cached context (a test, or a write that changes it)."""
    _CTX.update(at=0.0, ctx=None)
    _STATED_HELD.update(at=0.0, holds=None)


def _user_addresses() -> set[str]:
    """The user's own addresses (institution.owner_addresses)."""
    import institution
    return institution.owner_addresses()


def _own_convs() -> set[str]:
    try:
        import mail_privacy
        return set((mail_privacy.load_state().get("sent_threads") or {}).keys())
    except Exception:
        return set()


# The admissions filter's exemptions that record an act of the user, the
# only ones that lift a keep level. Its others come from what the sender
# wrote (the text, the name, who is copied) or from resident space (the
# profile, the VIP file, the list settings). A record may hold any of them
# (`keep_facts.exempt`), so engaged_reason checks this list at every read.
OWNER_ACTS = ("sender restored by the user", "conversation restored by the user",
              "the user sent in this conversation", "the user has written to this sender")
# The ones a sent message makes. A record that holds one of them says which
# rule told a sent message (`exempt_rule`); one without it does not count,
# and the threads and people of today decide.
SENT_ACTS = OWNER_ACTS[2:]
SENT_RULE = 2


def _admissions_context(user: set[str], known: set[str], convs: set[str]) -> dict:
    """The admissions filter's context for a keep decision: only evidence
    the resident cannot write. `known` is the engaged-person store (the
    addresses the user sent mail to), `convs` the threads the user sent in
    (both owner-private, filled from the user's own mail), and in an owner
    process the senders and threads the user moved back out of the
    admissions folder (the filter's owner-private state). The style
    profiles, the VIP file, the project store and the list settings sit in
    resident space, where a resident turn could add an applicant, so they
    never lift a level here (the filter's own sweep still reads them to
    decide what leaves the inbox)."""
    base = {"user": set(user), "known_addrs": set(known), "known_names": set(), "sent_convs": set(convs),
            "vips": set(), "lists": None, "allowed_senders": set(), "allowed_convs": set()}
    if not remote_llm._owner():
        return base
    try:
        import admissions_filter as af
        state = af.load_state()
        base["allowed_senders"] = {str(a).lower() for a in state.get("allowed_senders") or []}
        base["allowed_convs"] = {str(c) for c in state.get("allowed_conversations") or []}
    except Exception as e:
        print(f"privacy_rules: the admissions context is partial: {str(e)[:120]}", file=sys.stderr)
    return base


def build_context(cfg: dict | None = None, *, data: dict | None = None, rules: list[dict] | None = None,
                  own_convs=None, engaged=None, user=None, af_ctx: dict | None = None) -> dict:
    """Everything a decision reads besides the message. Each part can be
    given (a test); the rest is read: the rules in force, the user's
    threads from the tick state, the engaged store and the admissions
    filter's owner-private context. `unread` is True when the rules, an
    entry of them or the keep list (`keep_unread`) could not be read."""
    cfg = cfg if cfg is not None else remote_llm.config()
    unread = False
    if rules is None:
        try:
            data = data if data is not None else rules_data()
            rules = effective(data)
            unread = bool(data.get("unread") or unreadable(data))
        except Exception as e:
            print(f"privacy_rules: the store is unreadable, the built-in rules apply: {str(e)[:120]}",
                  file=sys.stderr)
            rules, unread = effective({"rules": []}), True
    is_owner = remote_llm._owner()
    # Only the owner's own store opens a thread, never the copy for display.
    opened = _opened(data) if is_owner else set()
    own_convs = set(own_convs) if own_convs is not None else (_own_convs() if is_owner else set())
    engaged = {str(a).lower() for a in (engaged if engaged is not None else (load_engaged() if is_owner else {}))}
    user = set(user) if user is not None else _user_addresses()
    if af_ctx is None:
        af_ctx = _admissions_context(user, engaged, own_convs)
    return {"cfg": cfg, "keep": remote_llm.keep_list(cfg), "rules": rules, "own_convs": own_convs,
            "engaged": engaged, "user": user, "af": af_ctx, "rules_unread": unread,
            "unread": unread or bool(cfg.get("keep_unread")), "opened": opened}


# ── the rules the user stated, on every install ───────────────────────

# What a stated rule can match to keep mail back by itself: `engaged` only
# loosens the topic rule, and `participant` is the keep list's.
_STATED = (*PERSON_MATCHES, "topic", "attachments")
_STATED_HELD: dict = {"at": 0.0, "holds": None, "store": None}


def _states_one(data: dict) -> bool:
    """Whether the user stated a rule that keeps mail back: one that can be
    read, or an entry of his that cannot and may be one."""
    return any(not r["builtin"] and r["match"] in _STATED and r["level"] != "full" for r in effective(data)) or \
        any(_rid(r) not in DEFAULT_IDS and not _readable(r) for r in data.get("rules") or [])


def stated_holds() -> bool:
    """True when a rule the user stated keeps mail back, so it is in force
    with no local model and with the mail switch off. Rules that cannot be
    read count, since nobody can say whom they name, unless the last good
    copy says that none was stated (_last_good). An install with no such
    rule pays one look at the store's time stamp, and no store is made for
    the answer. Owner process; False elsewhere, where an item's own label
    says its level (mail_privacy.sync_levels)."""
    if not owner():
        return False
    now, mark = time.monotonic(), _store_mark()
    held = dict(_STATED_HELD)
    if held["holds"] is not None and now - held["at"] < CTX_TTL_S and held["store"] == mark:
        return held["holds"]
    try:
        data = found = read_store()
        if data is None:
            data = _owner_data() if _legacy() else {"rules": []}
    except Exception:
        data = {"rules": [], "unread": True}
    holds = _states_one(data)
    if data.get("unread") or unreadable(data):
        last = _last_good()
        return holds or last is None or _states_one(last)
    if found is not None or _last_good() is None:
        _remember(data)
    _STATED_HELD.update(at=now, holds=holds, store=_store_mark())
    return holds


def stated(ctx: dict) -> dict:
    """The decision context with the user's stated rules alone (`stated`):
    no keep list and no built-in rule, applicant mail only by a rule he
    stated for it, and `facts` where a rule says `summary`."""
    rules = [{**r, "level": "facts"} if r.get("level") == "summary" else r
             for r in ctx.get("rules") or [] if not r.get("builtin")]
    keep = {"domains": [], "addresses": [],
            "admissions": any(r.get("match") in ("topic", "attachments") for r in rules)}
    cfg = {**(ctx.get("cfg") or {}), remote_llm.KEEP_KEY: keep, "keep_unread": [], "keep_held": []}
    return {**ctx, "cfg": cfg, "keep": keep, "rules": rules, "unread": bool(ctx.get("rules_unread")),
            "stated": True, "quoted_levels": {}}


def context(*, refresh: bool = False) -> dict:
    """The decision context, cached for CTX_TTL_S per process (the
    mediator and the mail tick are long-running), and read again at once
    when the owner store was written."""
    now, mark = time.monotonic(), _store_mark()
    held = _CTX["ctx"]   # read once: reset() may clear it in another thread
    if not refresh and held is not None and now - _CTX["at"] < CTX_TTL_S and _CTX.get("store") == mark:
        return held
    ctx = build_context()
    _CTX.update(at=now, ctx=ctx, store=mark)
    return ctx


# ── facts and the decision ────────────────────────────────────────────

def _addr(rec) -> str:
    return (((rec or {}).get("emailAddress") or {}).get("address") or "").strip().lower()


def _name(rec) -> str:
    return (((rec or {}).get("emailAddress") or {}).get("name") or "").strip()


def participants(msg: dict, *, hidden: bool = True) -> list[str]:
    """Everyone on a message, its sender first. The Bcc line, which the
    mailbox shows on the user's own mail alone, counts unless `hidden` is
    False."""
    fields = ("toRecipients", "ccRecipients", *(("bccRecipients",) if hidden else ()))
    everyone = [_addr(msg.get("from")), *(_addr(r) for k in fields for r in msg.get(k) or [])]
    return list(dict.fromkeys(a for a in everyone if a))


def _facts_people(everyone: list[str], ctx: dict) -> list[str]:
    """The participants a record holds: the first PARTICIPANT_CAP, and each
    one after them that a rule names."""
    named = [r for r in ctx.get("rules") or [] if r.get("match") in ("person", "domain")]
    return everyone[:PARTICIPANT_CAP] + [
        a for a in everyone[PARTICIPANT_CAP:]
        if any(a == r.get("value") if r["match"] == "person" else _in_domain(a, str(r.get("value") or ""))
               for r in named)]


# The people one message quotes that are decided one by one. A message with
# more of them stays on the machine where the keep list or a rule names an
# address or a domain (_quoted_level).
QUOTED_FROM_CAP = 400
MANY_QUOTED = "many people quoted"


def quoted_people(msg: dict, body: str, ctx: dict | None = None) -> dict:
    """The facts of the people a message quotes, from its text and from what
    its reader said of the rest (WHOLE_SCORE): `quoted_from`, their
    addresses, and `quoted_rules`, the ids of the owner's rules by name that
    a quote matches. Only what there is; no name is in it."""
    import admissions_filter as af
    text = body if isinstance(body, af.WholeText) else af.whole_text({"body": {"content": body or ""}})
    mark = msg.get(af.WHOLE_SCORE) or {}
    people = list(dict.fromkeys([*text.quoted_from, *(mark.get("from") or [])]))[:QUOTED_FROM_CAP + 1]
    named = {r.get("id"): set(name_key(str(r.get("value") or "")).split())
             for r in (ctx if ctx is not None else context()).get("rules") or []
             if r.get("match") == "name" and r.get("level") != "full"}
    heads = [set(re.findall(r"[a-z]{2,}", n.lower()))
             for n in [*text.quoted_names, *(mark.get("names") or [])]] if named else []
    rules = [i for i, words in named.items() if i and words and any(words <= h for h in heads)]
    return {**({"quoted_from": people} if people else {}), **({"quoted_rules": rules} if rules else {})}


def with_quoted(facts: dict, more: dict) -> dict:
    """`facts` with the quoted people of `more` (quoted_people) added."""
    out = dict(facts)
    for key in ("quoted_from", "quoted_rules"):
        both = list(dict.fromkeys([*(facts.get(key) or []), *(more.get(key) or [])]))
        if both:
            out[key] = both[:QUOTED_FROM_CAP + 1]
    return out


def message_facts(msg: dict, body: str, cfg: dict | None = None, *, own: bool = False,
                  ctx: dict | None = None) -> dict:
    """What a decision needs of one Graph-shaped message, from its headers
    and text (its whole text, admissions_filter.whole_text, or a row's text
    with the WHOLE_SCORE its reader gave), in code: the keep-list reason,
    whether it is applicant mail (its score, and `quoted`, whose words say
    so when its own do not), the act of the user that exempts it
    (OWNER_ACTS), the participants, the sender's name and the people it
    quotes (quoted_people), whoever sent it. A message of the
    user's own is applicant mail only by the words it quotes from someone
    outside. Stored on the record as keep_facts; no text is kept."""
    cfg = cfg if cfg is not None else remote_llm.config()
    everyone = participants(msg)
    people = everyone
    if len(everyone) > PARTICIPANT_CAP:
        people = _facts_people(everyone, ctx if ctx is not None else context())
    listed = ""
    for a in everyone:
        listed = remote_llm.keep_reason(a, cfg)
        if listed:
            break
    frm = _addr(msg.get("from"))
    facts = {"listed": listed, "topic": False, "score": 0, "exempt": "",
             "participants": people, "name": _name(msg.get("from"))[:80], **quoted_people(msg, body, ctx)}
    if not (own or frm) or remote_llm.keep_list(cfg).get("admissions", True) is False:
        return facts
    try:
        import admissions_filter as af
        user = (ctx or {}).get("user") or _user_addresses()
        # The user's own address on a message his mailbox does not show as
        # sent (`own` False) opens nothing: the text is scored.
        if not own and af.is_internal(frm) and frm not in user:
            return facts
        said = msg.get(af.WHOLE_SCORE) or {}
        if not said.get("score"):
            said = af.match(msg.get("subject") or "", body or "")
        if own:
            others = [a for a in everyone if a not in user]
            inside = any(a not in user for a in participants(msg, hidden=False)) and \
                all(af.is_internal(a) for a in others)
            # A quote that names nobody is a colleague's when every other
            # person on the message is one.
            facts["quoted"] = [a for a in said["quoted"] if a not in user
                               and not (af.is_internal(a) if a else inside)]
            facts["topic"] = bool(facts["quoted"])
            return facts
    except Exception:
        return facts
    facts.update(score=said["score"], quoted=[] if said["alone"] else list(said["quoted"]))
    if said["score"]:
        facts["topic"] = True
        try:
            ctx = ctx if ctx is not None else context()
            why = af.exclusion(msg, ctx["af"]) if ctx.get("af") else ""
        except Exception:
            why = ""
        facts["exempt"] = why if why in OWNER_ACTS else ""
        if why in SENT_ACTS:
            facts["exempt_rule"] = SENT_RULE
    return facts


def engaged_reason(facts: dict, *, sender: str, name: str = "", conv: str = "", own: bool = False,
                   ctx: dict) -> str:
    """Why the user is engaged with this sender or thread, or ''. Each
    reason is evidence the resident cannot write (_admissions_context)."""
    if own:
        return "the user's own message"
    act = facts.get("exempt")
    if act in OWNER_ACTS and (act not in SENT_ACTS or facts.get("exempt_rule") == SENT_RULE):
        return str(act)
    s = (sender or "").strip().lower()
    if conv and conv in ctx.get("own_convs", ()):
        return "the user wrote in this thread"
    if s and s in ctx.get("engaged", ()):
        return "the user has written to them"
    af_ctx = ctx.get("af")
    if s and af_ctx:
        try:
            import admissions_filter as af
            why = af.exclusion({"from": {"emailAddress": {"address": s, "name": name or ""}},
                                "conversationId": conv or ""}, af_ctx)
            if why in OWNER_ACTS:
                return why
        except Exception:
            pass
    return ""


def _matches(rule: dict, *, sender: str, name: str, people: list[str]) -> bool:
    m, v = rule.get("match"), str(rule.get("value") or "")
    if m == "person":
        # A rule that opens mail follows its sender; one that keeps it
        # closer covers the person anywhere on the message.
        return sender == v if rule.get("level") in OPEN_LEVELS else v in people
    if m == "name":
        k = name_key(v)
        return bool(k) and k == name_key(name)
    if m == "domain":
        return any(_in_domain(a, v) for a in people)
    return False


def _internal(addr: str) -> bool:
    try:
        import admissions_filter as af
        return bool(addr) and af.is_internal(addr)
    except Exception:
        return False


def _quoted_level(facts: dict, ctx: dict) -> dict | None:
    """The strictest decision that the people a message quotes give it: each
    address as the sender of a message, the user's own left out, and each
    rule by name that a quote matches, while it is in force. None where they
    keep nothing. The messages of a thread quote the same people, so one read
    decides each address once (`quoted_levels`, mail_privacy.keep_context)."""
    people = facts.get("quoted_from") or []
    if len(people) > QUOTED_FROM_CAP and chat_needs_address(ctx):
        return {"level": "local", "reason": MANY_QUOTED, "rule": "", "files_kept": True, "engaged": ""}
    held, user = ctx.get("quoted_levels", {}), ctx.get("user", ())
    for a in people:
        if a not in held:
            held[a] = decide({"participants": [a]}, sender=a, ctx=ctx)
    each = [held[a] for a in people if held[a]["level"] != "full" and a not in user]
    each += [{"level": r["level"], "reason": "your rule", "rule": r["id"], "files_kept": True, "engaged": ""}
             for r in ctx.get("rules") or [] if r.get("id") in (facts.get("quoted_rules") or ())
             and r.get("match") == "name" and r.get("level") != "full"]
    return min(each, key=lambda d: rank(d["level"]), default=None)


def decide(facts: dict, *, sender: str = "", name: str = "", conv: str = "", own: bool = False,
           ctx: dict | None = None) -> dict:
    """{"level", "reason", "rule", "files_kept", "engaged"} for one
    message: `reason` says why it is kept ('' at full), `rule` the rule
    that set the level, `files_kept` whether its files stay on the
    machine (always below full, and for applicant mail at every level).
    While the rules or the keep list cannot be read (`unread`), nobody can
    say whom they name: no mail is above facts, and mail that what can be
    read keeps closer stays closer. The records hold the facts, not this
    answer, so mail reads as before once the file is repaired."""
    ctx = ctx if ctx is not None else context()
    if ctx.get("unread"):
        got = decide(facts, sender=sender, name=name, conv=conv, own=own, ctx={**ctx, "unread": False})
        if rank(got["level"]) <= rank("facts"):
            return got
        return {"level": "facts", "reason": UNREAD, "rule": "", "files_kept": True, "engaged": ""}
    rules = ctx.get("rules") if ctx.get("rules") is not None else effective({"rules": []})
    sender = (sender or "").strip().lower()
    people = [str(a).lower() for a in facts.get("participants") or ([sender] if sender else [])]
    name = name or str(facts.get("name") or "")

    def out(level, reason, rule, *, files=False, engaged=""):
        return {"level": level, "reason": reason if level != "full" else "", "rule": rule,
                "files_kept": bool(files) or level != "full", "engaged": engaged}

    # The record names the keep list as it was read then; a decision by the
    # stated rules alone does not count it.
    listed = "" if ctx.get("stated") else str(facts.get("listed") or "")
    if not listed:
        for a in people:
            listed = remote_llm.keep_reason(a, ctx.get("cfg") or {})
            if listed:
                break
    if listed:
        return out("local", listed, "privacy-keep-list")
    if facts.get("quoted_from") or facts.get("quoted_rules"):
        alone = decide({k: v for k, v in facts.items() if k not in ("quoted_from", "quoted_rules")},
                       sender=sender, name=name, conv=conv, own=own, ctx=ctx)
        theirs = _quoted_level(facts, ctx)
        return theirs if theirs and rank(theirs["level"]) < rank(alone["level"]) else alone
    topic = bool(facts.get("topic")) and ctx.get("keep", {}).get("admissions", True) is not False
    quoted = facts.get("quoted") or []
    if topic and quoted and own:
        # The user's own message with an applicant's words below his: as
        # closed as a message from each of them, and as his message to all
        # these people without the words, so a rule for one of them lifts
        # no rule for another.
        each = [decide({**facts, "quoted": [], "exempt": "", "name": ""}, sender=a, conv=conv, ctx=ctx)
                for a in quoted]
        each.append(decide({**facts, "topic": False, "quoted": [], "participants": [*people, *filter(None, quoted)]},
                           sender=sender, name=name, conv=conv, own=own, ctx=ctx))
        return min(each, key=lambda d: rank(d["level"]))
    if topic and quoted and all(a in ctx.get("user", ()) or _internal(a) for a in quoted) and \
            engaged_reason(facts, sender=sender, name=name, conv=conv, own=own, ctx=ctx):
        # Someone the user writes with answers him, and the words that match
        # are the user's own or a colleague's, quoted below the answer. From
        # anyone else the address on a quote is only a claim.
        topic = False
    files = bool(topic and _first(rules, "attachments"))
    for i, r in enumerate(rules):
        if r.get("match") in PERSON_MATCHES and _matches(r, sender=sender, name=name, people=people):
            if r.get("match") != "person" or sender != str(r.get("value") or ""):
                # The sender chooses the name, and who else is on the
                # message: a rule by name, a rule for a domain, and a rule
                # for a person who is not the sender apply only where they
                # keep the mail closer than the decision without them.
                other = decide(facts, sender=sender, name=name, conv=conv, own=own,
                               ctx={**ctx, "rules": rules[:i] + rules[i + 1:]})
                if rank(r["level"]) >= rank(other["level"]):
                    return other
            return out(r["level"], "your rule", r.get("id") or "", files=files)
    if not topic:
        return out("full", "", "")
    if conv and conv in ctx.get("opened", ()):
        # The click lifts the topic alone: a person whose words are quoted
        # counts as one who wrote, for the keep list and the rules.
        each = [decide({"participants": [*people, a]}, sender=a, conv=conv, ctx=ctx) for a in quoted if a]
        shut = min(each, key=lambda d: rank(d["level"]), default=None)
        if shut and shut["level"] != "full":
            return out(shut["level"], shut["reason"], shut["rule"])
        return out("full", "", "", files=files)
    trule = _first(rules, "topic")
    level, rule_id = (trule["level"], trule.get("id") or "") if trule else ("full", "")
    erule = _first(rules, "engaged")
    why = ""
    if erule and rank(erule["level"]) > rank(level):
        why = engaged_reason(facts, sender=sender, name=name, conv=conv, own=own, ctx=ctx)
        if why:
            level, rule_id = erule["level"], erule.get("id") or ""
    return out(level, "admissions", rule_id, files=files, engaged=why)


# ── Teams chats ───────────────────────────────────────────────────────

# A guest's sign-in name in a Teams directory holds the guest's own
# address: pat_partner.example.org#EXT#@host.example is
# pat@partner.example.org (a domain has no underscore, so the last one is
# the @).
_GUEST = re.compile(r"^(.+)_([^_@]+)#ext#@", re.IGNORECASE)
# A directory id a source shows where it has no name.
_OBJECT_ID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.IGNORECASE)
# A chat is judged as one 1:1 chat with its display name when the source
# names no members. Any other kind of chat then has members nobody named.
ONE_TO_ONE = "oneOnOne"


def _chat_people(chat: dict) -> list[tuple[str, str, dict]]:
    """(address, name, the source's entry) of each other person in a chat,
    '' for what its source does not give. The user is not one of them."""
    members = chat.get("members")
    if not members:
        members = [{**chat, "displayName": chat.get("display_name")}
                   if chat.get("chat_type", ONE_TO_ONE) == ONE_TO_ONE else {}]
    out = []
    for m in members:
        m = m if isinstance(m, dict) else {}
        addr = str(m.get("email") or "").strip().lower()
        guest = _GUEST.match(addr)
        if guest:
            addr = f"{guest.group(1)}@{guest.group(2)}"
        name = str(m.get("displayName") or "").strip()
        out.append((addr if "@" in addr else "", "" if _OBJECT_ID.match(name) else name, m))
    return out


def _closer(ctx: dict) -> set:
    """What the rules that keep a person closer match on."""
    return {r.get("match") for r in ctx.get("rules") or []
            if r.get("match") in PERSON_MATCHES and r.get("level") != "full"}


def chat_needs_address(ctx: dict) -> bool:
    """True when the keep list or a rule names an address or a domain, so a
    chat opens only when each person's address is known."""
    keep = ctx.get("keep") or {}
    return bool(keep.get("domains") or keep.get("addresses") or _closer(ctx) & {"person", "domain"})


def chat_checks_people(ctx: dict) -> bool:
    """True when the keep list or a rule can hold a chat back for a person
    in it."""
    return bool(chat_needs_address(ctx) or _closer(ctx))


def chat_entries(chat: dict) -> list[tuple[str, dict]]:
    """(address, the source's entry) of each other person in a chat."""
    return [(addr, m) for addr, _name, m in _chat_people(chat)]


def chat_decision(chat: dict, ctx: dict, known=None) -> dict:
    """decide() for one Teams chat (graph_client.get_graph_teams_chats'
    shape): the strictest level any other person in it has under the keep
    list and the person, name and domain rules. The applicant rules do not
    apply: a chat is not scored. A person whose address the source does
    not give counts as kept on the machine when the keep list or a rule
    names an address or a domain; one with no full name does too, when a
    rule names a person by name. So a rule that cannot be checked keeps
    the chat, and rules that cannot be read (`unread`) keep every chat.
    `known(entry, address)` (teams_directory.Book) gives every known
    address of a person, [] when there is none, and the names known beside
    the one the chat shows: each address and each name is held to the
    rules, and the strictest answer stands."""
    if ctx.get("unread"):
        return {"level": "local", "reason": UNREAD, "rule": "", "files_kept": True,
                "engaged": ""}
    by_name, by_address = "name" in _closer(ctx), chat_needs_address(ctx)
    best = {"level": "full", "reason": "", "rule": "", "files_kept": False, "engaged": ""}
    people = [(name, *(known(entry, addr) if known else ([addr] if addr else [], [])))
              for addr, name, entry in _chat_people(chat)]
    everyone = [addr for _name, addrs, _others in people for addr in addrs]
    for name, addrs, others in people:
        if (by_address and not addrs) or (by_name and not name_key(name)):
            answers = [{**best, "level": "local", "reason": "a person the rules cannot check", "rule": "",
                        "files_kept": True}]
        else:
            answers = [decide({"participants": everyone}, sender=addr, name=n, ctx=ctx)
                       for addr in addrs or [""] for n in [name, *others]]
        for got in answers:
            if rank(got["level"]) < rank(best["level"]):
                best = got
    return best


# ── what the rules say, in plain words ────────────────────────────────

def describe(ctx: dict | None = None) -> list[str]:
    """One line per rule in force, in order."""
    ctx = ctx if ctx is not None else context()
    keep = ctx.get("keep") or {}
    lines = []
    for r in ctx.get("rules") or []:
        if r["match"] == "participant":
            n_d, n_a = len(keep.get("domains") or []), len(keep.get("addresses") or [])
            lines.append(f"Keep list ({n_d} domain{'s' if n_d != 1 else ''}, {n_a} "
                         f"address{'es' if n_a != 1 else ''}): {plain(r['level'])}.")
        elif r["match"] == "topic":
            if keep.get("admissions", True) is False:
                lines.append("Applicant mail: the rule is off in your private settings.")
            else:
                lines.append(f"Applicant mail: {plain(r['level'])}.")
        elif r["match"] == "engaged":
            lines.append(f"Applicants you have written to: {plain(r['level'])}.")
        elif r["match"] == "attachments":
            lines.append(f"Files from applicants: {plain(r['level'])}.")
        elif r["match"] == "name" and r["level"] in OPEN_LEVELS:
            lines.append(f"{r.get('value')}: {plain(r['level'])} (your rule {r.get('id')}); a rule by name "
                         "only keeps mail closer, it opens none.")
        else:
            lines.append(f"{r.get('value')}: {plain(r['level'])} (your rule {r.get('id')}).")
    return lines


def name_openers(data: dict | None = None) -> list[str]:
    """Ids of active rules by name at a level that opens mail: made before
    names could not open mail, they now only keep mail closer."""
    return [r["id"] for r in effective(data) if r.get("match") == "name" and r.get("level") in OPEN_LEVELS]


def _damaged() -> tuple[str, list[int]]:
    """(the rules file that cannot be read, the numbers of its entries that
    cannot be), ("", []) when all of it is read."""
    try:
        data = rules_data()
        return str(data.get("unread") or ""), unreadable(data)
    except Exception:
        return str(store_path()), []


def _holding(cfg: dict) -> str:
    """What holds mail back while the rules cannot be read: `gate`, every
    read, by the mail gate or, with it off, because the user's own rules are
    the ones that cannot be read (stated_holds); `lanes`, the places that
    apply the rules on their own (model_routing.keeps_mail); '' when nothing
    does."""
    import model_routing
    if remote_llm.enforcing("mail", cfg) or (stated_holds() and any(_damaged())):
        return "gate"
    return "lanes" if model_routing.keeps_mail(cfg) else ""


def repairs(cfg: dict | None = None) -> list[str]:
    """What of the owner's rules, keep list and mail gate settings cannot be
    read, or names a model that cannot be used while the keep list holds for
    it, each with what it does until then and the step that repairs it;
    [] when all is read, and when no mail is held back for it (the rules are
    read, with no model of the owner's own and the gate off). An entry is named by its number,
    never by its text."""
    cfg = cfg if cfg is not None else remote_llm.config()
    holding = _holding(cfg)
    if not holding:
        return []
    held = ("mail is held to its facts and every Teams chat is kept" if holding == "gate" else
            "mail is held to its facts where it is sorted, summed up, listed or handed to a plugin")
    out = []
    lost, bad = _damaged()
    ask = f'type "{REPAIR_WORDS}" in chat, or'
    if lost:
        out.append(f"your privacy rules cannot be read, so {held}: {ask} repair {lost} or put back a copy of it "
                   "from your backup")
    elif bad:
        one = len(bad) == 1
        out.append(f"{'entry' if one else 'entries'} {', '.join(map(str, bad[:5]))}{' and more' if bad[5:] else ''} "
                   f"of your privacy rules cannot be read, so {held}: {ask} correct {'it' if one else 'them'} in "
                   f"{store_path()}, or take {'it' if one else 'them'} out")
    gate = cfg.get("gate_unread") or []
    if gate:
        import model_routing
        # The steps that turn the gate off, less the one already taken.
        off = ["set mail to off there"] if cfg.get("mail") != "off" else []
        if remote_llm.UNUSABLE in gate and model_routing.value("mail") == "local":
            off.append("run `python3 preprocessor/model_routing.py set mail auto`")
        if cfg.get("keep_held"):
            off.append("take the endpoint out")
        out.append(f"the settings of your mail gate cannot be read ({'; '.join(gate)}), so {held}: correct them in "
                   f"{remote_llm.CONFIG_FILE}, or {model_routing._and(off)} if you have no model of your own "
                   "(docs/remote-llm.md)")
    keep = [k for k in cfg.get("keep_unread") or [] if k not in gate]
    if keep:
        out.append(f"your keep list cannot be read ({'; '.join(keep[:5])}), so {held}: correct "
                   f"{remote_llm.KEEP_KEY} in {remote_llm.CONFIG_FILE} (docs/remote-llm.md)")
    if cfg.get("keep_held") and not gate:
        out.append("the model of your own cannot be used, so the mail your keep list names is held back where mail "
                   f"is sorted, summed up, listed or handed to a plugin: correct its endpoint (https) and model in "
                   f"{remote_llm.CONFIG_FILE}, or take the endpoint out if you have none, and the keep list then "
                   "keeps nothing back (docs/remote-llm.md)")
    return out


def notice(cfg: dict | None = None) -> tuple[str, str]:
    """(the plain line for a person, the repairs) while mail is held back
    because the rules cannot be read, or the keep list's mail alone because
    the owner's model cannot be used; ("", "") otherwise. The web chat's
    status light and the sentinel's alert on Slack both say it."""
    cfg = cfg if cfg is not None else remote_llm.config()
    todo = repairs(cfg)
    if not todo:
        return "", ""
    import brand
    if len(todo) == 1 and cfg.get("keep_held") and not cfg.get("gate_unread"):
        return (f"{brand.product()} cannot use your own AI model, because its settings are not right. Mail from the "
                "people on your keep list stays private for now, so answers about it say less."), todo[0]
    so = ("keeps all your mail and Teams chats private for now. Its answers about them say less."
          if _holding(cfg) == "gate" else
          "treats all your mail as private when it sorts it, sums it up, lists it or gives it to a plugin. "
          "Those parts say less for now.")
    back = f' To put your privacy rules back, type in chat: {REPAIR_WORDS}' if any(_damaged()) else ""
    return f"{brand.product()} cannot tell whose mail you want kept private, so it {so}{back}", "; ".join(todo)


def doctor_row(cfg: dict | None = None) -> tuple[str, str, str]:
    """(PASS | WARN, the rules in force in one line, the fix)."""
    cfg = cfg if cfg is not None else remote_llm.config()
    ctx = build_context(cfg)
    own = [r for r in ctx["rules"] if not r.get("builtin")]
    detail = " ".join(describe(ctx))
    if own:
        detail += f" {len(own)} rule{'s' if len(own) != 1 else ''} of yours."
    fixes = []
    if cfg.get("keep_legacy_key"):
        fixes.append(f"rename {remote_llm.LEGACY_KEEP_KEY} to {remote_llm.KEEP_KEY} in "
                     f"{remote_llm.CONFIG_FILE}")
    if cfg.get("keep_unknown_key"):
        fixes.append(f"{remote_llm.CONFIG_FILE} has a setting that starts with keep_ and that no code reads, so it "
                     f"keeps nothing: correct its name (the keep list is {remote_llm.KEEP_KEY})")
    fixes += repairs(cfg)
    by_name = name_openers()
    if by_name:
        fixes.append(f"rules by name that would open mail now only keep it closer: {', '.join(by_name[:5])} "
                     "(to open a person's mail, add a rule with their address and retire these)")
    return ("WARN" if fixes else "PASS"), detail, "; ".join(fixes)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show", help="the rules in force, in plain words")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    ctx = build_context()
    if a.json:
        print(json.dumps({"rules": ctx["rules"], "lines": describe(ctx)}, indent=2))
    else:
        print("\n".join(describe(ctx)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
