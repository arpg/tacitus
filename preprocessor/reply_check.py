#!/usr/bin/env python3
"""The reply check's triggers and its record, in one place.

A project-room reply that states an item's status (submitted, due, still
open) is only as good as the read behind it, and a reply that says
something does not exist is only as good as the search behind it. After a
room turn the bot (ea-chat-bot.py, handle_message_async) runs check() over
the reply and the turn's own tool calls. A status claim with no read of
its kind in the turn, or any negative claim, sends the reply back once
with the sentences to verify (CLAUDE.md rule 14); the second pass
(reply_check_pass.py) returns the reply to post.

Every trigger is a named pattern below, so the log and the report
(reply_check_report.py) can say which pattern fired and whether its passes
changed anything. A pattern the logged passes showed to catch nothing is
in RETIRED, with what the log showed: it no longer triggers, and the
report still names it when it reads an older record.

Kinds of trigger:

  ledger    a ledger-status claim, when the turn made no ledger read
  mail      a claim about who replied, when the turn made no mail read
  negative  a claim that something does not exist or was not found,
            always (it needs two targeted searches, and the logged passes
            changed such replies even after the turn had searched)
  inability a claim that the assistant has no tool or cannot do a thing
            (open a file, download an attachment), always: a turn said it
            had no tool to download an Outlook attachment while one
            existed. This kind runs on every chat turn, not only a
            project room's (kinds_for).

The check applies to a turn that Claude, Codex or Antigravity answered
(applies(), HARNESSES; every kind in a project room, the inability kind
elsewhere); reply_check_pass runs the second pass on the
harness that answered. A turn the local model answered gets none.

The harnesses use the same read test. Codex and Antigravity commands arrive
as Bash rows with the command line (codex_turn._shape). Codex's hosted web
search arrives as a WebSearch row.

Pure: no ledger, no mail, no chat. The bot passes the reply and the tool
calls in and writes the record this module builds.
"""
from __future__ import annotations

import difflib
import re

# ── thresholds: every number the check and its report use ─────────────

# Sentences kept per kind of claim, and the characters kept of each.
CLAIMS_PER_KIND = 5
CLAIM_CHARS = 220
# A flagged sentence whose closest sentence in the posted reply is less
# alike than this counts as rewritten (difflib ratio, 0 to 1).
REWRITTEN_BELOW = 0.8
# The report's window, and the catches under which it marks a trigger
# for retirement over that window.
WINDOW_WEEKS = 6
RETIRE_BELOW_CATCHES = 1
# The second pass's time limit, on either harness, well past the longest
# logged pass; a pass that runs past it posts the first reply.
SECOND_PASS_TIMEOUT_S = 300
# A pass on a new thread (Codex) gets the turn's commands for their ids:
# the last this many, each cut to this many characters.
CONTEXT_COMMANDS = 25
CONTEXT_COMMAND_CHARS = 300
# A harness that reports tokens, not dollars (Codex): for the check's
# share of what the chat cost, its tokens weigh at the API's price ratios,
# a cached input token at a tenth of a fresh one, an output token at eight.
TOKEN_CACHED_WEIGHT = 0.1
TOKEN_OUTPUT_WEIGHT = 8.0

# ── the triggers ──────────────────────────────────────────────────────

TRIGGERS: dict[str, tuple[tuple[str, str], ...]] = {
    "ledger": (
        ("already-done", r"\balready (?:submitted|done|handled|filed|registered|paid)"),
        ("not-yet", r"\bnot yet (?:submitted|in|filed|done|paid|sent)"),
        ("still-open", r"\bstill (?:open|pending|due|outstanding)"),
        ("is-due-or-closed", r"\b(?:is|was|are|were|remains) (?:due|closed|overdue)"),
        ("is-open", r"\b(?:is|was|remains) (?:still )?open"
                    r"(?! ?-?(?:access|source|question|problem|ended|ing| for review))"),
        ("deadline-is", r"\bdeadline (?:is|was)"),
        ("due-date", r"\bdue (?:on |by )?(?:mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun"
                     r"|jul|aug|sep|oct|nov|dec)[a-z]*\.? ?\d"),
        ("marked-done", r"\bmarked (?:done|closed)"),
    ),
    "mail": (
        ("has-not-replied", r"\bhas(?:n'?t| not) (?:replied|responded|answered|written back)\b"),
        ("no-reply-yet", r"\bno (?:reply|answer|response) (?:yet|so far)\b"),
        ("still-waiting", r"\bstill (?:waiting|unanswered|silent)\b"),
        ("you-owe-reply", r"\byou (?:still )?owe [^.;\n]{0,40}(?:reply|answer|response)\b"),
        ("awaiting-reply", r"\bawaiting (?:a |his |her |their )?(?:reply|answer|response)\b"),
        ("already-replied", r"\b(?:already|you) (?:sent|replied|wrote|answered)\b"),
        ("went-unanswered", r"\bwent unanswered\b"),
        ("last-reply-was", r"\b(?:last|latest) (?:reply|message) (?:was|came)\b"),
    ),
    "negative": (
        ("could-not-find", r"\bcould ?n(?:o|')t find\b"),
        ("did-not-find", r"\bdid ?n(?:o|')t find\b"),
        ("there-is-no", r"\b(?:there|it) (?:is|was|are|were) no\b"),
        ("no-such", r"\bno such\b"),
        ("does-not-exist", r"\b(?:does|do) ?n(?:o|')t exist\b"),
        ("nothing-found", r"\bnothing (?:else |more )?(?:exists|turned up|came up|found|to find)\b"),
        ("no-other-kind", r"\bno (?:other|new|public|published|direct|period|primary|listed|known"
                          r"|named|second) [a-z]+\b"),
        ("every-route-tried", r"\b(?:every|all) [^.;\n]{0,50}?(?:tried|exhausted|(?:address|inbox"
                              r"|channel|contact|route|avenue)[^.;\n]{0,30}?(?:used|taken))\b"),
        ("not-anywhere", r"\bnot (?:listed|available|reachable|findable|published|public) anywhere\b"),
        ("is-not-public", r"\b(?:is|are) not (?:public|listed|online|reachable)\b"),
    ),
    "inability": (
        ("no-tool", r"\b(?:I )?(?:have|has) no (?:tool|way|verb|command|access)\b"
                    r"|\bno tool (?:that|to|for|here)\b"),
        ("cannot-act", r"\bI (?:can ?no?t|can'?t|could ?n(?:o|')t|am (?:not able|unable)|was "
                       r"(?:not able|unable)) (?:to )?(?:still )?(?:open|download|read|retrieve|access"
                       r"|fetch|attach|send|see|view)\b"),
        ("cannot-open-it", r"\b(?:can ?no?t|can'?t|could ?n(?:o|')t|unable to) (?:be )?(?:open(?:ed)?"
                           r"|download(?:ed)?|read|retrieve(?:d)?) (?:the|this|that|its|it|your)\b"),
        ("not-supported", r"\b(?:only reads|does ?n(?:o|')t support|is not supported|not available "
                          r"to me|outside (?:my|what I))\b"),
    ),
}

# Patterns the logged passes showed to catch nothing: they no longer
# trigger. (kind, name, pattern, what the log showed.)
RETIRED: tuple[tuple[str, str, str, str], ...] = (
    ("ledger", "closed-on", r"\bclosed (?:on|as|it)",
     "4 passes, no catch: the reply reports its own act (\"I replied and closed it\")"),
    ("mail", "no-reply-to", r"\bno (?:reply|answer|response) (?:to|from|in)\b",
     "1 pass, no catch: the pass changed the reply with no read"),
)

# A sentence about money changing hands or about a class's calendar is
# not a statement of the user's own obligation, however it conjugates
# "due"; a condition, someone else's words, or an idiom of quantity is not
# the reply asserting that something does not exist.
EXCLUDE: dict[str, str] = {
    "ledger": (r"\$\s?\d|\b(?:deposit|payment|invoice|surcharge|promotion|promo|APR|credit card"
               r"|0% card|students?|teams?|homework|assignments?|concept document|syllabus|exam)\b"),
    "negative": r"\b(?:if|unless|whether|told|said|says)\b|\bno (?:need|room|time|space|rush|hurry)\b",
    # someone else's inability, a condition, or the send the user's button owns
    "inability": r"\b(?:if|unless|whether|told|said|says|they|he|she)\b|\bsend (?:it|the|this|mail|email)",
}

REASONS = {"ledger": "ledger-status-without-read", "mail": "mail-status-without-read",
           "negative": "negative-claim", "inability": "inability-claim"}
KINDS = tuple(TRIGGERS)

_COMPILED = {k: tuple((n, re.compile(p, re.I)) for n, p in v) for k, v in TRIGGERS.items()}
_RETIRED = {k: tuple((n, re.compile(p, re.I)) for kk, n, p, _ in RETIRED if kk == k) for k in KINDS}
_EXCLUDE = {k: re.compile(p, re.I) for k, p in EXCLUDE.items()}
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")

# ── the reads behind a claim ──────────────────────────────────────────

# A read is the script's name plus a read verb with its option, anywhere in
# the command: runs wrap the script in a shell variable or a loop as often
# as they call it directly.
_LEDGER_SCRIPT_RE = re.compile(r"ledger\.py")
_LEDGER_VERB_RE = re.compile(r"\b(?:get|list|search|show|find)\s+--")
_MAIL_SCRIPT_RE = re.compile(r"mail_actions\.py|graph_actions\.py|gmail_client\.py")
_MAIL_VERB_RE = re.compile(
    r"\b(?:search|search-threads|search-mail|get-conversation|get-message|get-thread"
    r"|list-mail|list-threads|calendar-view|ask)\s+--")
_MAIL_MCP_RE = re.compile(r"^mcp__claude_ai_Gmail__(?:search|get|list)")
# A ledger read straight from its database (sqlite3 and a select).
_LEDGER_DB_RE = re.compile(r"obligations-ledger\.db")
_SELECT_RE = re.compile(r"\bselect\b", re.I)
# Claude's web tools and Codex's hosted search (codex_turn._shape names it
# WebSearch); a page read through a script: fetch_url.py, or web_browser.py
# read, which a Codex turn's sandbox hands to the mediator.
_WEB_TOOLS = ("WebSearch", "WebFetch")
_WEB_SCRIPT_RE = re.compile(r"fetch_url\.py|web_browser\.py\s+read\b")


def tool_reads(tool_calls) -> dict:
    """How many live reads the turn made, by kind: ledger, mail, web.
    tool_calls rows are (name, elapsed, args_summary, result, args_dict),
    from a Claude run or a Codex one (codex_turn._shape)."""
    n = {"ledger": 0, "mail": 0, "web": 0}
    for tc in tool_calls or []:
        name = tc[0] if tc else ""
        full = tc[4] if len(tc) > 4 and isinstance(tc[4], dict) else {}
        text = str(full.get("command", "")) if full else str(tc[2] if len(tc) > 2 else "")
        if name in _WEB_TOOLS or (name == "Bash" and _WEB_SCRIPT_RE.search(text)):
            n["web"] += 1
        elif _MAIL_MCP_RE.match(name) or (
                name == "Bash" and _MAIL_SCRIPT_RE.search(text) and _MAIL_VERB_RE.search(text)):
            n["mail"] += 1
        elif name == "Bash" and (
                (_LEDGER_SCRIPT_RE.search(text) and _LEDGER_VERB_RE.search(text))
                or (_LEDGER_DB_RE.search(text) and _SELECT_RE.search(text))):
            n["ledger"] += 1
    return n


# ── the claims ────────────────────────────────────────────────────────

# The typographic apostrophes read as the straight one, so "can\u2019t" and
# "can't" match the same triggers.
_APOSTROPHES = str.maketrans({"\u2019": "'", "\u2018": "'"})


def patterns_in(sentence: str, kind: str, *, retired: bool = False) -> list[str]:
    """The names of the `kind` triggers the sentence matches, after the
    kind's exclusion; with `retired`, the retired ones it matches too."""
    sentence = sentence.translate(_APOSTROPHES)
    ex = _EXCLUDE.get(kind)
    if ex is not None and ex.search(sentence):
        return []
    table = _COMPILED[kind] + (_RETIRED[kind] if retired else ())
    return [n for n, rx in table if rx.search(sentence)]


def claims(reply: str, kind: str) -> list[tuple[str, list[str]]]:
    """Up to CLAIMS_PER_KIND sentences of the reply that a `kind` trigger
    matches, each with the names of the triggers it matched."""
    out: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for s in _SENTENCE_SPLIT_RE.split(reply or ""):
        s = s.strip(" -•*>`_")
        if not s or s in seen:
            continue
        names = patterns_in(s, kind)
        if not names:
            continue
        seen.add(s)
        out.append((s[:CLAIM_CHARS], names))
        if len(out) >= CLAIMS_PER_KIND:
            break
    return out


def kinds_for(scope_kind: str) -> tuple[str, ...]:
    """The trigger kinds a turn gets: every kind in a project room, the
    inability kind alone anywhere else (the EA channel, a DM)."""
    return KINDS if scope_kind == "project" else ("inability",)


def check(reply: str, tool_calls, kinds: tuple[str, ...] = KINDS) -> dict:
    """What the reply asserts against what the turn read. `bounce` is True
    when a ledger-status claim has no ledger read behind it, a mail-status
    claim has no mail read behind it, or the reply carries a negative
    claim. `patterns` names the triggers that fired, as "kind:name"."""
    reads = tool_reads(tool_calls)
    found = {
        "ledger": claims(reply, "ledger") if reads["ledger"] == 0 else [],
        "mail": claims(reply, "mail") if reads["mail"] == 0 else [],
        "negative": claims(reply, "negative"),
        "inability": claims(reply, "inability"),
    }
    found = {k: (v if k in kinds else []) for k, v in found.items()}
    reasons = [REASONS[k] for k in KINDS if found[k]]
    pats = sorted({f"{k}:{n}" for k in KINDS for _, names in found[k] for n in names})
    return {"reads": reads, "ledger": [s for s, _ in found["ledger"]],
            "mail": [s for s, _ in found["mail"]], "negative": [s for s, _ in found["negative"]],
            "inability": [s for s, _ in found["inability"]],
            "reasons": reasons, "patterns": pats, "bounce": bool(reasons)}


# Claude resumes its session. Codex and Antigravity start fresh
# conversations on the verify prompt (reply_check_pass).
HARNESSES = ("claude", "codex", "antigravity")


def harness_of(*, claude: bool, hosted: str = "") -> str:
    """Name the harness that answered, including Claude after a fallback."""
    if claude:
        return "claude"
    return hosted if hosted in HARNESSES else "local"


def applies(scope_kind: str, *, harness: str, enabled: bool) -> bool:
    """Whether a turn gets the check: a turn that a harness in HARNESSES
    answered, with the check switched on (ea_config room_reply_check). A
    project room's turn gets every kind, any other turn the inability kind
    alone (kinds_for)."""
    return bool(enabled and harness in HARNESSES and kinds_for(scope_kind))


def token_units(usage: dict | None) -> float:
    """A run's tokens as one cost figure, for a harness that reports no
    dollars (Codex): fresh input at 1, cached input at TOKEN_CACHED_WEIGHT,
    output at TOKEN_OUTPUT_WEIGHT. `input_tokens` counts the cached ones
    too."""
    u = usage if isinstance(usage, dict) else {}
    try:
        inp = max(int(u.get("input_tokens") or 0), 0)
        cached = min(max(int(u.get("cached_input_tokens") or 0), 0), inp)
        out = max(int(u.get("output_tokens") or 0), 0)
    except (TypeError, ValueError):
        return 0.0
    return round((inp - cached) + cached * TOKEN_CACHED_WEIGHT + out * TOKEN_OUTPUT_WEIGHT, 1)


# ── what the second pass changed, as numbers ──────────────────────────

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def claim_change(flagged: list[str], final: str) -> dict:
    """How much of the flagged sentences the posted reply kept: `kept` is
    the count found word for word, `similarity` the lowest closest-match
    ratio over them (1.0 when every one was kept; None with none flagged).
    Numbers only: the record carries no text of the reply."""
    if not flagged:
        return {"claims_total": 0, "claims_kept": 0, "claim_similarity": None}
    whole = _norm(final)
    sentences = [_norm(s) for s in _SENTENCE_SPLIT_RE.split(final or "") if s.strip()]
    kept, low = 0, 1.0
    for s in flagged:
        ns = _norm(s)
        if ns and ns[:90] in whole:
            kept += 1
            continue
        best = max((difflib.SequenceMatcher(None, ns[:200], t[:200]).ratio() for t in sentences),
                   default=0.0)
        low = min(low, best)
    return {"claims_total": len(flagged), "claims_kept": kept, "claim_similarity": round(low, 3)}


def record(*, ts: str, room: str, thread_ts: str, model: str, effort: str, session: str,
           check_result: dict | None, turn_s: float, turn_total_usd: float,
           harness: str = "claude", turn_units: float | None = None) -> dict:
    """The log record of one examined turn, before any second pass. The
    bot adds the pass's fields (pass_fields) to a bounce. Sizes, counts,
    names of patterns and the flagged sentences (in `claims`, as before);
    never the reply itself. `harness` names what answered the turn; a turn
    on a harness that reports tokens (Codex) has `turn_units`
    (token_units) for its cost, and its `session` is that harness's
    thread."""
    c = check_result or {"reads": {}, "reasons": [], "patterns": [], "bounce": False}
    r = {"ts": ts, "room": room, "thread_ts": thread_ts, "harness": harness or "claude",
         "model": model, "effort": effort,
         "session": (session or "")[:8], "bounce": bool(c.get("bounce")),
         "reads_before": c.get("reads") or {}, "turn_s": round(float(turn_s or 0), 1),
         "turn_total_usd": round(float(turn_total_usd or 0), 4)}
    if turn_units is not None:
        r["turn_units"] = round(float(turn_units), 1)
    if r["bounce"]:
        r.update({"reasons": c.get("reasons") or [], "patterns": c.get("patterns") or [],
                  "claims": {k: c.get(k) or [] for k in KINDS}})
    else:
        r["session_total_usd"] = r["turn_total_usd"]
    return r


def pass_fields(*, check_result: dict, first: str, final: str, ok: bool, changed: bool,
                reads_after: dict, second_s: float, pass_cost: float, session_total_usd: float,
                verified_by: str, code_results: list | None = None, pass_units: float | None = None,
                failure: str = "", held: int = 0, writes: int = 0, drafts_lost: int = 0) -> dict:
    """The second pass's fields of a bounce record: what it read, whether
    it changed the reply and how much of the flagged sentences survived,
    its time and its own cost (the session's running total after it is
    `session_total_usd`; on a harness that reports tokens, `pass_units`). `failure`
    says why a pass gave no reply (the first one posted); `held` counts
    the first pass's staged cards kept out of the pass's reach, `writes`
    the write commands the pass ran, `drafts_lost` the first pass's drafts
    it deleted."""
    flagged = [s for k in KINDS for s in check_result.get(k) or []]
    out = {"reads_after": reads_after, "read_made": bool(sum((reads_after or {}).values())),
           "second_pass_ok": ok, "changed": changed, "second_pass_s": round(float(second_s), 1),
           "second_pass_cost_usd": round(float(pass_cost), 3), "cost_is_delta": True,
           "session_total_usd": round(float(session_total_usd or 0), 4),
           "first_chars": len(first or ""), "final_chars": len(final or ""),
           **claim_change(flagged, final if ok else first),
           "verified_by": verified_by, "code_results": code_results or []}
    if pass_units is not None:
        out["second_pass_units"] = round(float(pass_units), 1)
    if failure:
        out["failure"] = str(failure)[:200]
    for k, v in (("held", held), ("writes", writes), ("drafts_lost", drafts_lost)):
        if v:
            out[k] = int(v)
    return out
