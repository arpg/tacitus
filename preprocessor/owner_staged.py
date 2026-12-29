#!/usr/bin/env python3
"""Rule changes only the owner's process makes, asked for by any other.

Two kinds of rule are policy, not preference: the keep rules (how much of a
message a hosted model may see, privacy_rules.py) and the autonomy tiers
(autonomy_tiers.py). Both live in the owner-private directory, so no
resident process (a chat turn on any model, a scheduled run, a plugin, a
shell as the resident) can change them, whatever tools it holds. A resident
process that runs one of these verbs

    preferences.py add --scope privacy ... --quote "<the user's words>"
    preferences.py retire --id <a privacy rule> --quote "<the user's words>"
    preferences.py repair --quote "<the user's words>"
    onboarding.py answer --id <a privacy question> --text "<the user's words>"
    autonomy_tiers.py promote --task <task> --tier <tier> [--contact <addr>] \\
        --quote "<the user's words>"
    autonomy_tiers.py inbox-completion --enabled on|off --quote "<the user's words>"

checks it, stages it here (STAGED_FILE: the tool, its argv and the run id
of the turn) and answers "staged". After a chat turn the bot, an owner
process, calls after_turn(): it takes the records that turn staged (its
run id) and runs each verb as the owner only when the words it quotes are
the owner's own words in the message that started the turn (owner_said).
The bot keeps the words the owner typed in that message (remember),
before any line the bot adds to it, so words from a mail, a card, a web
page, a tap's fixed text or a pasted return block are never taken for the
owner's (owner_words.typed_words decides which words he typed). holds()
says whether the turn counts as one he started (item_context.owner_turn
takes that as its proof): a message he typed, or a return block he
pasted (his instruction, though none of its words are his); not a tap,
and not a hand-off ask, whose file leaves the machine and so reads as a
lane on its own (handoff_reads decides, item_context.owner_turn). A turn
with no typed words (a button, a scheduled run, a plugin, a tap's fixed
text) has none, so its records are refused. A
record of another turn waits for that turn; one older than STALE_S is
dropped. Each record applied or refused goes to the owner-private log
(LOG_FILE), and the reply to the owner says what was saved and what was
not (note()).

The words check (owner_said): the quote, with case, spacing, curly quotes
and the punctuation at its ends ignored, is the owner's whole message, or
it has MIN_WORDS words or more and stands in the message as whole words.
A short quote ("yes", "3") passes only as the whole message. The model of
the turn reads the owner's message, so the quote must also name what the
change is about (names_subject): the person, the name or the domain of a
person rule, applicant mail or its files for a built-in rule, the task of
a promotion. "Yes, do that" saves no privacy rule; "treat Rowan as a
normal correspondent" does. An onboarding answer is the owner's whole
message, or all he typed after the answer line Home fills in
(owner_answered).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust as _owner_trust  # noqa: E402
import resident_io as _resident_io  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
STAGED_FILE = EA_DIR / "state" / "owner-staged.jsonl"
LOG_FILE = "owner-staged.jsonl"           # in the owner-private directory
SCRIPTS = {"preferences": "preferences.py", "onboarding": "onboarding.py", "autonomy": "autonomy_tiers.py",
           "transcripts": "transcript_watch.py"}
VERBS = {"preferences": ("add", "retire", "repair"), "onboarding": ("answer",), "autonomy": ("promote", "inbox-completion"),
         "transcripts": ("add-folder", "remove-folder", "auto")}
MIN_WORDS = 3
STALE_S = 3600
WORDS_CAP = 256
SYNC_S = 600
RUN_TIMEOUT_S = 60


def _owner() -> bool:
    return bool(_owner_trust.is_owner_process())


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _option(argv: list, name: str) -> str:
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            return str(argv[i + 1])
        if str(a).startswith(name + "="):
            return str(a)[len(name) + 1:]
    return ""


def _options(argv: list, name: str) -> list[str]:
    out = []
    for i, a in enumerate(argv):
        if a == name and i + 1 < len(argv):
            out.append(str(argv[i + 1]))
        elif str(a).startswith(name + "="):
            out.append(str(a)[len(name) + 1:])
    return out


# ── staging (any process) ─────────────────────────────────────────────

def stage(tool: str, argv) -> dict:
    """Record a change for the owner's process to apply after the turn:
    the tool, its argv and the run id (EA_RUN_ID). OSError when the record
    could not be written."""
    argv = [str(a) for a in argv]
    if tool not in VERBS or not argv or argv[0] not in VERBS[tool]:
        raise ValueError(f"{tool} {argv[:1]} is not a change the owner's process applies")
    rec = {"ts": _now_iso(), "tool": tool, "argv": argv, "run_id": os.environ.get("EA_RUN_ID", "")}
    if not _resident_io.append_line(STAGED_FILE, json.dumps(rec, ensure_ascii=False)):
        raise OSError(f"owner_staged: could not stage the change in {STAGED_FILE}")
    return rec


# ── the owner's words (the bot) ───────────────────────────────────────

_WORDS: "OrderedDict[str, dict]" = OrderedDict()
_WORDS_LOCK = threading.Lock()


def remember(msg_id: str, text: str, *, started: bool | None = None, handoff: bool = False) -> None:
    """Keep the words the owner typed in a message, under its message id,
    for the turn it starts (the bot, before it adds any line of its own).
    `started`: the turn counts as one he started (holds); by default when
    he typed words. `handoff`: the message asks for a file for the Claude
    app (item_context.owner_turn reads it by handoff_reads)."""
    if not msg_id:
        return
    words = str(text or "")
    rec = {"words": words, "started": bool(words.strip()) if started is None else bool(started),
           "handoff": bool(handoff)}
    with _WORDS_LOCK:
        _WORDS[str(msg_id)] = rec
        _WORDS.move_to_end(str(msg_id))
        while len(_WORDS) > WORDS_CAP:
            _WORDS.popitem(last=False)


def _rec(msg_id: str) -> dict:
    with _WORDS_LOCK:
        got = _WORDS.get(str(msg_id or ""))
    return got if isinstance(got, dict) else {}


def holds(msg_id: str) -> bool:
    """True while the bot keeps this message as one that starts a turn the
    owner started (remember, not yet taken by recall): a message he typed
    or a return block he pasted (item_context.owner_turn)."""
    return bool(_rec(msg_id).get("started"))


def handoff_ask(msg_id: str) -> bool:
    """True while the bot keeps this message as a hand-off ask."""
    return bool(_rec(msg_id).get("handoff"))


def typed(msg_id: str) -> str:
    """The words the owner typed in this message ('' for none), without
    taking them."""
    return str(_rec(msg_id).get("words") or "")


def recall(msg_id: str) -> str | None:
    """The words the owner typed in this message (taken once), or None
    when he typed none."""
    with _WORDS_LOCK:
        got = _WORDS.pop(str(msg_id or ""), None)
    words = str((got or {}).get("words") or "") if isinstance(got, dict) else ""
    return words if words.strip() else None


# The words he typed in every web message, and in every message whose typed
# words differ from its text (a tap's, a pasted block's, a Home answer's):
# kept owner-private, so a later turn's check of a quote against his
# messages in a conversation (the bot's _owner_words) reads each one as he
# typed it. In shadow mode a web message reaches the conversation as the
# bot's post, and with the web chat alone the store keeps what was sent
# (a tap's fixed text) as his row, so its note is the only record of what
# he typed: one with no note gives no words (typed_of's noted_only). Once
# the file passes TYPED_MAX_BYTES the newest notes stay, at most TYPED_KEEP
# of them in half that size: months of web messages at a busy owner's
# rate, longer than a conversation stays in use.
TYPED_FILE = "owner-typed-words.jsonl"
TYPED_KEEP = 10000
TYPED_MAX_BYTES = 4 * 1024 * 1024


def _typed_path() -> Path:
    return _owner_trust.private_dir() / TYPED_FILE


def _newest(lines: list[str]) -> list[str]:
    """The newest of `lines`: at most TYPED_KEEP, in half of TYPED_MAX_BYTES."""
    out, size = [], 0
    for ln in reversed(lines[-TYPED_KEEP:]):
        size += len(ln.encode("utf-8")) + 1
        if size > TYPED_MAX_BYTES // 2:
            break
        out.append(ln)
    return out[::-1]


def note_typed(msg_id: str, words: str) -> None:
    """Record that the message `msg_id` holds only `words` as his typed
    words. Owner process only; best effort."""
    if not msg_id or not _owner():
        return
    line = json.dumps({"id": str(msg_id), "words": str(words or "")[:4000]}, ensure_ascii=False)
    try:
        d = _owner_trust.private_dir()
        _owner_trust.check_owner_dir(d)
        p = d / TYPED_FILE
        try:
            big = os.stat(p).st_size > TYPED_MAX_BYTES
        except OSError:
            big = False
        if big:
            keep = _newest(_owner_trust.read_owner_file(p).decode("utf-8", "replace").splitlines())
            _owner_trust.write_owner_file(p, ("\n".join(keep + [line]) + "\n").encode(), mode=0o600)
            return
        fd = os.open(str(p), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                     | getattr(os, "O_CLOEXEC", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        print(f"owner_staged: the typed words of {msg_id} were not kept: {str(e)[:120]}", file=sys.stderr)


def _typed_record() -> dict:
    try:
        raw = _owner_trust.read_owner_file(_typed_path()).decode("utf-8", "replace")
    except Exception:
        return {}
    out = {}
    for ln in raw.splitlines():
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("id"):
            out[str(rec["id"])] = str(rec.get("words") or "")
    return out


def typed_of(messages, *, noted_only=()) -> list[str]:
    """The words the owner typed in each of `messages` ((message id, text)
    pairs from a conversation's history): what the bot recorded for the
    message (note_typed), else what the text alone shows
    (owner_words.his_part: none of a tap's fixed text or a pasted block).
    A message in `noted_only` counts only through its record: its text is
    not what he typed (a web message the primary shows as the bot's post),
    so with no record it gives no words. Empty ones are left out."""
    try:
        import owner_words
    except ModuleNotFoundError:
        from preprocessor import owner_words
    pairs = [(str(m or ""), str(t or "")) for m, t in messages or ()]
    need = {str(m) for m in noted_only or ()}
    kept = _typed_record() if pairs and _owner() else {}
    out = []
    for mid, text in pairs:
        if mid in kept:
            words = kept[mid]
        elif mid in need:
            words = ""
        else:
            words = owner_words.his_part(text)
        if words.strip():
            out.append(words)
    return out


_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})
_EDGE = " \t\n.,;:!?\"'"


# Slack sends an address or a link the owner typed as markup: the address
# behind "mailto" with its label after a bar, or a link with or without one.
_SLACK_LABELLED = re.compile(r"<(?:mailto[:]|https?://)[^|>\s]*\|([^>]*)>")
_SLACK_BARE = re.compile(r"<(?:mailto[:])?((?:https?://)?[^|>\s]+)>")


def _norm(text) -> str:
    t = _SLACK_BARE.sub(r"\1", _SLACK_LABELLED.sub(r"\1", str(text or "")))
    t = t.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return " ".join(t.translate(_QUOTES).split()).casefold()


def owner_said(words: str, text: str | None) -> bool:
    """Whether `words` are the owner's own words in `text` (the module
    docstring has the rule)."""
    w, t = _norm(words).strip(_EDGE), _norm(text)
    if not w or not t:
        return False
    if w == t.strip(_EDGE):
        return True
    if len(w.split()) < MIN_WORDS:
        return False
    return re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", t) is not None


# The answer line Home fills in for the question of the day (home_screen):
# what the owner types after it is his answer.
_ANSWER_LINE = re.compile(r"^my answer to today's question \(.*\):\s*", re.S)


def owner_answered(words: str, text: str | None) -> bool:
    """An onboarding answer: the owner's whole message, or the whole of what
    he typed after Home's answer line."""
    w, t = _norm(words).strip(_EDGE), _norm(text)
    if not w or not t:
        return False
    return w == _ANSWER_LINE.sub("", t, count=1).strip(_EDGE)


_APPLICANT_WORDS = ("applicant", "student", "prospective", "admission", "phd", "application")
_FILE_WORDS = ("file", "attachment", "cv", "resume", "document", "pdf")
# Address parts that name no one.
_NO_NAME = set(_APPLICANT_WORDS) | {"info", "mail", "email", "contact", "admin", "office", "hello", "team",
                                    "noreply", "reply", "the"}
# Task words that name no task by themselves.
_GENERIC_TASK = {"send", "draft", "email", "create", "update", "post", "prep"}
_ARCHIVE_WORDS = ("archiv", "inbox", "close", "closing")


def _matcher_words(priv: dict | None) -> list[str]:
    """The words that name what a privacy matcher is about."""
    priv = priv or {}
    m, v = priv.get("match"), str(priv.get("value") or "").lower()
    if m == "person":
        local = v.partition("@")[0]
        return [v] + [t for t in re.split(r"[^a-z]+", local) if len(t) >= 3 and t not in _NO_NAME]
    if m == "name":
        return re.findall(r"[a-z]{2,}", v)
    if m == "domain":
        first = v.split(".")[0]
        return [v] + ([first] if len(first) >= 3 else [])
    if m in ("topic", "engaged"):
        return list(_APPLICANT_WORDS)
    if m == "attachments":
        return list(_FILE_WORDS + _APPLICANT_WORDS)
    return []


def _folder_words(raw: str) -> list[str]:
    """What names a watched folder in the owner's words: its path as given
    (with `~` or the home spelled out) and its last part ("Zoom")."""
    path = " ".join(str(raw or "").split()).rstrip("/").lower()
    if not path:
        return []
    out = [path]
    if path.startswith("~/"):
        out.append(str(_owner_trust.owner_home()).lower() + path[1:])
    last = path.rsplit("/", 1)[-1]
    if len(last) >= 3 and last not in ("~",):
        out.append(last)
    return out


def _subject_words(tool: str, argv: list) -> list[str]:
    """The words of which a record's quote must hold one."""
    verb = argv[0] if argv else ""
    if tool == "transcripts" and verb == "auto":
        return ["auto", "automatic", "import"]
    if tool == "transcripts":
        return _folder_words(_option(argv, "--path"))
    if tool == "autonomy" and verb == "inbox-completion":
        return list(_ARCHIVE_WORDS)
    if tool == "autonomy":
        return [t for t in re.split(r"[^a-z]+", _option(argv, "--task").lower())
                if len(t) >= 4 and t not in _GENERIC_TASK]
    if tool == "preferences" and verb == "add":
        try:
            import preferences
            priv = preferences.privacy_matcher(_option(argv, "--match"), _option(argv, "--level"),
                                               _option(argv, "--text"))
        except Exception:
            return []
        return _matcher_words(priv)
    if tool == "preferences" and verb == "retire":
        pr = _privacy_rules()
        rid = _option(argv, "--id")
        row = next((r for r in pr.rules_data().get("rules") or [] if r.get("id") == rid), None)
        row = row or next((d for d in pr.DEFAULTS if d["id"] == rid), None)
        return _matcher_words(pr.rule_privacy(row) if row else None)
    if tool == "preferences" and verb == "repair":
        return ["privacy"]
    return []


def names_subject(subject: list[str], quote: str) -> bool:
    """Whether the quote names one of `subject`: an address, a domain or a
    path as it is, a word as the start of a word of the quote. A last
    folder name with spaces ("meeting notes") stands as it is too."""
    q = _norm(quote)
    words = re.findall(r"[a-z0-9]+", q)
    for s in subject:
        s = str(s or "").lower()
        if not s:
            continue
        if "@" in s or "." in s or "/" in s or " " in s:
            if s in q:
                return True
        elif any(w.startswith(s) for w in words):
            return True
    return False


# ── applying (the owner's process) ────────────────────────────────────

def claimed_words(tool: str, argv: list) -> str:
    """The owner's words a record quotes ('' when it quotes none)."""
    return " ".join(_option(argv, "--text" if tool == "onboarding" else "--quote").split())


def _privacy_rules():
    import privacy_rules
    return privacy_rules


def _rule_refusal(tool: str, argv: list) -> str:
    """Why a staged privacy rule cannot be made at all, in plain words (a
    rule by name that would open mail, a matcher the code cannot read), or
    ''. Checked before the words, so the owner hears the real reason."""
    if tool != "preferences" or argv[:1] != ["add"]:
        return ""
    try:
        import preferences
        preferences.privacy_matcher(_option(argv, "--match"), _option(argv, "--level"), _option(argv, "--text"))
    except ValueError as e:
        return str(e)
    return ""


def _not_ours(tool: str, argv: list) -> str:
    """Why a record is not a change this queue applies, or ''."""
    if tool not in VERBS or not argv or argv[0] not in VERBS[tool]:
        return "not a change the owner's process applies"
    if tool == "preferences" and argv[0] == "add":
        scopes = {p.strip().lower() for s in _options(argv, "--scope") for p in s.split(",")}
        if "privacy" not in scopes:
            return "not a privacy rule"
    if tool == "preferences" and argv[0] == "retire":
        if not _privacy_rules().is_rule_id(_option(argv, "--id")):
            return "not a privacy rule"
    if tool == "onboarding":
        try:
            import onboarding
            q = onboarding.bank_by_id().get(_option(argv, "--id")) or {}
        except Exception:
            q = {}
        if not isinstance(q.get("privacy"), dict):
            return "not a privacy question"
    return ""


def _subprocess_runner(tool: str, argv: list) -> tuple[int, str, str]:
    """Run the verb's script as this (the owner's) process, in a child, so
    its argument errors and its output stay out of the bot."""
    script = Path(__file__).resolve().parent / SCRIPTS[tool]
    try:
        p = subprocess.run([sys.executable, str(script), *argv], capture_output=True, text=True,
                           timeout=RUN_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        return 2, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout or "", p.stderr or ""


def _log(rec: dict) -> None:
    """One line onto the owner-private log; best effort."""
    try:
        d = _owner_trust.private_dir()
        _owner_trust.check_owner_dir(d)
        fd = os.open(str(d / LOG_FILE), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                     | getattr(os, "O_CLOEXEC", 0), 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _now_iso(), **rec}, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"owner_staged: the log line was not written: {str(e)[:120]}", file=sys.stderr)


def _age_s(rec: dict, now: float) -> float:
    try:
        return now - datetime.fromisoformat(str(rec.get("ts") or "")).timestamp()
    except (TypeError, ValueError):
        return float("inf")


def _has_records() -> bool:
    try:
        return os.stat(STAGED_FILE).st_size > 0
    except OSError:
        return False


def apply(owner_text: str | None, run_id: str, *, runner=None, now: float | None = None) -> dict:
    """Apply the records the turn `run_id` staged, each only when the words
    it quotes are the owner's own words in `owner_text` (the message that
    started the turn; None when no typed message did). Owner process only.
    Returns {"applied": [...], "refused": [...]}: each record with, when
    applied, the verb's output, and when refused, "why"."""
    out: dict = {"applied": [], "refused": []}
    if not _owner():
        return {**out, "error": "not the owner's process"}
    if not _has_records():
        return out
    now = time.time() if now is None else now
    box: dict = {"mine": [], "stale": []}

    def take(text: str) -> str:
        keep = []
        for ln in (text or "").splitlines():
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
                ok = isinstance(rec, dict) and isinstance(rec.get("argv"), list)
            except ValueError:
                rec, ok = {"line": ln[:200]}, False
            if ok and run_id and rec.get("run_id") == run_id:
                box["mine"].append(rec)
            elif not ok or _age_s(rec, now) > STALE_S:
                box["stale"].append(rec)
            else:
                keep.append(ln)
        return "".join(ln + "\n" for ln in keep)
    if not _resident_io.update_text(STAGED_FILE, take):
        return {**out, "error": f"could not read {STAGED_FILE}"}
    for rec in box["stale"]:
        _log({"outcome": "dropped", "why": "no turn of its own came", "record": rec})
    run = runner or _subprocess_runner

    def refuse(rec, why):
        rec = dict(rec, why=why)
        out["refused"].append(rec)
        _log({"outcome": "refused", "record": rec})

    for rec in box["mine"]:
        tool, argv = str(rec.get("tool") or ""), [str(a) for a in rec.get("argv") or []]
        why = _not_ours(tool, argv)
        if why:
            refuse(rec, why)
            continue
        why = _rule_refusal(tool, argv)
        if why:
            refuse(rec, "failed: " + why)
            continue
        words = claimed_words(tool, argv)
        if not words:
            refuse(rec, "no words")
            continue
        said = owner_answered if tool == "onboarding" else owner_said
        if not said(words, owner_text):
            refuse(rec, "not said")
            continue
        if tool != "onboarding" and not names_subject(_subject_words(tool, argv), words):
            refuse(rec, "subject not named")
            continue
        rc, stdout, stderr = run(tool, argv)
        if rc:
            refuse(rec, "failed: " + _error_of(stdout, stderr, rc))
            continue
        applied = dict(rec, output=stdout.strip()[:2000])
        out["applied"].append(applied)
        _log({"outcome": "applied", "record": applied})
    return out


def _error_of(stdout: str, stderr: str, rc: int) -> str:
    try:
        err = json.loads(stdout.strip().splitlines()[0]).get("error")
        if err:
            return str(err)[:300]
    except (ValueError, IndexError, AttributeError):
        pass
    return (stderr.strip() or stdout.strip() or f"exit {rc}")[-300:]


_SYNCED: dict = {"at": 0.0}


def sync_views(*, force: bool = False, now: float | None = None) -> None:
    """Rewrite the copies the resident reads (the tiers file, the privacy
    rules for display, the brand, the role vocabulary, the pack choice)
    when they differ from the owner's stores: at most once per SYNC_S
    unless `force`. Never raises."""
    now = time.monotonic() if now is None else now
    if not force and now - _SYNCED["at"] < SYNC_S:
        return
    _SYNCED["at"] = now
    for mod in ("autonomy_tiers", "privacy_rules", "brand", "role_vocabulary", "packs"):
        try:
            __import__(mod).sync_view()
        except Exception as e:
            print(f"owner_staged: {mod} copy not synced: {str(e)[:120]}", file=sys.stderr)


def after_turn(msg_id: str, run_id: str, *, runner=None) -> str:
    """The bot's step after a chat turn: apply what the turn staged on the
    owner's words (`msg_id`'s message), keep the resident's copies in step,
    raise to his the preference rules and settings the turn wrote on those
    words (owner_rules.after_turn), and return the lines for the reply (''
    when there is nothing to say)."""
    words = recall(msg_id)
    res = apply(words, run_id, runner=runner)
    sync_views(force=bool(res.get("applied")))
    return "\n".join(x for x in (note(res), _raise_rules(words, run_id, msg_id)) if x)


def _raise_rules(words: str | None, run_id: str, msg_id: str) -> str:
    """The preference rules and settings the turn wrote on the owner's
    quoted words, raised to his on those same words (owner_rules.py); the
    lines for the reply."""
    try:
        try:
            import owner_rules
        except ModuleNotFoundError:
            from preprocessor import owner_rules
        return owner_rules.after_turn(words, run_id, msg_id)
    except Exception as e:
        print(f"owner_staged: the turn's rules were not checked: {str(e)[:160]}", file=sys.stderr)
        return ""


# ── what the owner reads ──────────────────────────────────────────────

def _output(rec: dict) -> dict:
    try:
        return json.loads((rec.get("output") or "").splitlines()[0])
    except (ValueError, IndexError):
        return {}


_ARCHIVE_RULE = "closing an item when you archive its mail"


def _what(rec: dict) -> str:
    tool, argv = rec.get("tool"), rec.get("argv") or []
    if tool == "transcripts" and argv[:1] == ["auto"]:
        return f"automatic import of meeting transcripts {_option(argv, '--enabled')}"
    if tool == "transcripts":
        verb = "watch" if argv[:1] == ["add-folder"] else "stop watching"
        return f"{verb} {_option(argv, '--path')} for meeting transcripts"
    if tool == "autonomy" and argv[:1] == ["inbox-completion"]:
        return f"{_ARCHIVE_RULE} {_option(argv, '--enabled')}"
    if tool == "autonomy":
        who = _option(argv, "--contact")
        return (f"{_option(argv, '--task').replace('_', ' ')} as {_option(argv, '--tier')}"
                + (f" for {who}" if who else ""))
    if tool == "preferences" and argv[:1] == ["retire"]:
        return f"withdraw the privacy rule {_option(argv, '--id')}"
    if tool == "preferences" and argv[:1] == ["repair"]:
        return "put your privacy rules back"
    if tool == "onboarding":
        return f"your answer \"{_option(argv, '--text')}\" to the question about applicant mail"
    return _option(argv, "--text") or "the privacy rule"


def _applied_line(rec: dict) -> str:
    out, tool = _output(rec), rec.get("tool")
    if tool == "transcripts":
        verb = (rec.get("argv") or [""])[0]
        if verb == "auto":
            on = (out.get("changed") or {}).get("auto_import")
            return f":gear: Saved: automatic import of meeting transcripts is now {'on' if on else 'off'}."
        if verb == "add-folder":
            path = (out.get("added") or {}).get("path") or _option(rec.get("argv") or [], "--path")
            return f":gear: Saved: I watch {path} for meeting transcripts."
        path = (out.get("removed") or {}).get("path") or _option(rec.get("argv") or [], "--path")
        return f":gear: Saved: I no longer watch {path}."
    if tool == "autonomy" and (rec.get("argv") or [""])[0] == "inbox-completion":
        on = (out.get("changed") or {}).get("inbox_as_completion")
        return f":gear: Saved: {_ARCHIVE_RULE} is now {'on' if on else 'off'}."
    if tool == "autonomy":
        p = out.get("promoted") or {}
        who = f" for {p['contact']}" if p.get("contact") else ""
        return f":gear: Saved: {str(p.get('task') or '').replace('_', ' ')} is now {p.get('tier')}{who}."
    if tool == "preferences" and (rec.get("argv") or [""])[0] == "retire":
        return f":lock: Withdrawn: {(out.get('retired') or {}).get('text') or _what(rec)}"
    if tool == "preferences" and (rec.get("argv") or [""])[0] == "repair":
        rows, n = out.get("rules") or [], out.get("repaired") or 0
        mine = "".join(f"\n- {t}" for t in rows) + (f"\n- and {n - len(rows)} more" if n > len(rows) else "")
        return ":lock: Your privacy rules can be read again. " + (
            f"These rules of yours are on:{mine}\nTell me if one is missing." if mine else
            "No rule of yours is on. If you had one, tell me again whose mail to keep private.")
    rule = out.get("added") or out.get("recorded") or {}
    return f":lock: Saved your privacy rule: {rule.get('text') or _what(rec)}{_no_summary(rule)}"


def _no_summary(rule: dict) -> str:
    """What a rule that keeps mail does where no model of the user's own
    works on that mail: no summary of it is made. '' anywhere else."""
    try:
        import mail_privacy
        import privacy_rules
        import remote_llm
        level = str((privacy_rules.rule_privacy(rule) or {}).get("level") or "full")
        if level == "full" or not mail_privacy.by_stated_rules():
            return ""
        if remote_llm.config().get("chat_reads") == "full":
            return "\nMy scheduled runs do not read that mail from now on. I still read it when you ask me in chat."
        return "\nI do not read the text of that mail from now on. Open it in your mail app."
    except Exception as e:
        print(f"owner_staged: the rule's effect could not be told: {str(e)[:120]}", file=sys.stderr)
        return ""


_WHY = {"no words": "It did not carry your own words.",
        "not said": "Your message did not say it in those words. Tell me again in your own words.",
        "subject not named": "Your words did not name who or what it changes. Tell me again and name it.",
        "not a privacy rule": "It is not a privacy rule.",
        "not a privacy question": "It is not a privacy question."}


def _refused_line(rec: dict) -> str:
    why = str(rec.get("why") or "")
    text = _WHY.get(why) or (f"It was refused: {why[len('failed: '):]}" if why.startswith("failed: ") else why)
    if rec.get("tool") == "preferences" and why.startswith("failed: ") and any(_privacy_rules()._damaged()):
        text = f"Your privacy rules cannot be read. To put them back, type: {_privacy_rules().REPAIR_WORDS}"
    return f":lock: Not saved: {_what(rec)}. {text}"


def note(res: dict) -> str:
    """The lines the owner reads under the reply: each change saved, each
    refused and why."""
    lines = [_applied_line(r) for r in res.get("applied") or []]
    lines += [_refused_line(r) for r in res.get("refused") or []]
    return "\n".join(ln for ln in lines if ln)


if __name__ == "__main__":
    print(__doc__)
