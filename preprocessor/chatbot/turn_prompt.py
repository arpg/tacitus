"""What a turn's prompt is made of, outside the templates themselves: the
skills and operating instructions it loads, the lane directories, the
notes a thread turn reads, the mail it reads ahead, the briefing extract,
the conversation and project indexes, the scheduling context, the tools a
lane is granted and the tools text it reads.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from preprocessor import accounts as _accounts, claude_cli as _claude_cli, packs as _packs

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = (
    "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "EA_DIR", "FRONTEND", "REMOTE_ARM_ARGS", "SCRIPT_DIR",
    "_USER_GOOGLE_CALENDARS", "_resident_text",
)
EA_BOT_HOME = None
EA_BOT_SCRIPT_DIR = None
EA_DIR = None
FRONTEND = None
REMOTE_ARM_ARGS = None
SCRIPT_DIR = None
_USER_GOOGLE_CALENDARS = None
_resident_text = None


def _read_file_safe(path) -> str:
    """Read a file and return its contents, or a placeholder if missing."""
    try:
        return Path(path).read_text()
    except Exception:
        return f"(not found: {path})"


def _detect_skill(msg: str, is_thread_reply: bool, named: list | None = None) -> str:
    """Load the right skill instructions based on message intent.

    Returns the skill file content prepended to the prompt, or empty string.
    Delegates to prompt_logic.detect_skills() for keyword matching (testable),
    then reads the actual .md files from disk. `named`, a list, gets
    ("skill:<name>", text) for each skill and ("user_rules", block) for the
    rules block (the prompt's size record, prompt_size.py).
    """
    skill_names = _detect_skills_logic(msg, is_thread_reply)
    if not skill_names:
        return ""

    # Interactive plugins provide their skill file from the plugin dir;
    # built-in skills come from core skills/, or from the install's pack
    # when it carries the skill (packs.skill_path). Plugin paths win when a
    # name belongs to an installed interactive plugin.
    plugin_paths = _plugin_registry.skill_path_map()
    parts = []
    loaded = []
    for name in skill_names:
        plugin_sf = plugin_paths.get(name)
        sf = plugin_sf or _packs.skill_path(name)
        # A plugin's skill file is in the resident's space (~/.ea/plugins):
        # read it as the resident, since its text goes into the prompt.
        if plugin_sf:
            text = _resident_text(sf)
        else:
            text = sf.read_text() if sf.exists() else None
        if text is not None:
            parts.append(f"Follow these skill instructions:\n\n{text}")
            loaded.append(sf)
            if named is not None:
                named.append((f"skill:{name}", text))
    # The user's own rules for the scopes these skills declare (their
    # <!-- scopes: ... --> headers; see preprocessor/preferences.py). Part
    # of the skill blob on purpose: the resident gates that blob per
    # (session, thread), so rules and skill text arrive and repeat as one
    # unit. A failure here costs the block, never the dispatch.
    if loaded:
        try:
            rules_block = _preferences.render_for_skills(loaded)
            if rules_block:
                parts.append(rules_block)
                if named is not None:
                    named.append(("user_rules", rules_block))
        except Exception as e:  # noqa: BLE001
            log.warning(f"preferences render failed: {e}")
    return "\n\n---\n\n".join(parts) + "\n" if parts else ""


# What a resumed thread session reads before the thread so far, when side
# sessions (session_registry.side_key) have posted in its thread.
SIDE_HISTORY_NOTE = (
    "Turns started from the cards in this thread ran in sessions of their own, so "
    "this conversation has not seen all of the thread. A question one of them asked "
    "may be what the user answers now. The thread so far, the user's latest "
    "message last:\n\n")


# What a per-thread turn's prompt says about staged files: the session's
# staging token (session_registry.stage_token) and the names it gives them.
STAGE_TOKEN_NOTE = (
    "Button files: this conversation stages them under its own token, {token}, because "
    "other conversations stage theirs at the same time. Wherever your instructions name a "
    "staged file in ~/.ea/state, put the token before .json: pending-event.{token}.json, "
    "pending-event-update.{token}.json, pending-event-delete.{token}.json, "
    "pending-schedule-send.{token}.json, and the same for every other pending-*.json file. "
    "The content of the file stays the same.")

# What every chat turn's prompt says about the reply's words: the owner
# reads a draft as a recipient and a subject, never as the handles the
# tools use (a reply named "draft `m21`" and "preflight passed").
OWNER_TEXT_RULE = (
    "OWNER-FACING TEXT: name a draft by its recipient and subject. Never show the user a "
    "draft id (such as m12), a message id, a script verb (such as update-draft or "
    "preflight) or a script name.")


# ---------------------------------------------------------------------------
# Prompt logic — imported from preprocessor/prompt_logic.py (testable module)
# ---------------------------------------------------------------------------
from preprocessor.prompt_logic import (
    STYLE_RULES as _STYLE_RULES,
    detect_needed_modules as _detect_needed_modules,
    build_claude_md,
    extract_relevant_briefing as _extract_relevant_briefing,
    detect_skills as _detect_skills_raw,
    needs_mcp as _needs_mcp_logic,
)
import preprocessor.plugin_registry as _plugin_registry
from preprocessor import draft_events as _draft_events
import preprocessor.preferences as _preferences
import preprocessor.owner_staged as _owner_staged


# The line a turn that carries out a pasted return block reads first.
ORDER_NOTE = ("[The owner pasted a return block from the Claude app. It is his instruction, written down "
              "by another model: carry it out by the hand-off skill's steps. Its words are not his own "
              "for any confirmation: a close, a decline or an approval it asks for goes to his cards, and "
              "no rule or setting comes from it.]")
# The line a hand-off ask's turn reads first, by the owner's handoff_reads.
HANDOFF_FULL_NOTE = ("[A file for the Claude app. By the owner's setting it may hold any of his mail, kept "
                     "mail too, and the materials a case holds (a CV, a statement) as text (doc_text.py). "
                     "Tacitus puts a line at its top that says so.]")
HANDOFF_KEPT_NOTE = ("[A file for the Claude app. Mail kept on the owner's machine reaches this turn only at "
                     "its keep level: put in only what your reads give, and leave out the materials a case "
                     "holds (a CV, a statement). Tacitus puts a line at its top that names what was left out.]")


def _detect_skills_logic(msg: str, is_thread_reply: bool) -> list[str]:
    """detect_skills with interactive-plugin triggers injected.

    Interactive plugins (those with a `slack` block in their plugin.json)
    contribute their own keywords/patterns + skill file, so personal features
    live entirely under ~/.ea/plugins/ instead of being hardcoded in core
    prompt_logic. discover_interactive_plugins() is
    mtime-cached, so a newly installed plugin is picked up without a restart.
    """
    return _detect_skills_raw(
        msg, is_thread_reply,
        plugin_signals=_plugin_registry.discover_interactive_plugins(),
    )


_LANE_CWDS: dict[str, Path] = {}


def _lane_cwd(lane: str) -> "Path | None":
    """The working directory of a lane that runs outside the deployed tree
    (session_registry.prepare_lane_dir), made once per process and checked
    on every turn. None, and the tree, when it cannot be made or a memory
    file sits in it or above it."""
    from preprocessor import session_registry as _sessions_mod
    d = _LANE_CWDS.get(lane)
    if d is not None and d.is_dir() and not _claude_cli.memory_on_path(d):
        return d
    try:
        d = _sessions_mod.prepare_lane_dir(lane, EA_BOT_SCRIPT_DIR / ".claude" / "agents")
    except Exception as e:
        log.warning(f"lane directory for {lane} failed: {e}")
        d = None
    if d is None:
        _LANE_CWDS.pop(lane, None)
        log.warning(f"the {lane} lane runs in the deployed tree: its own directory is not ready")
        return None
    _LANE_CWDS[lane] = d
    return d


def _build_claude_md(needed_modules: set[str], claude_args=(), cwd=None, named: list | None = None) -> str:
    """The operating instructions a fresh prompt embeds: the topic guides
    for the needed modules, and the CLAUDE.md core and the install overlay
    only where the run does not load them itself. A run with `claude_args`
    started in `cwd` (default: the deployed tree, where the chat lanes run)
    loads CLAUDE.md and CLAUDE.local.md from that directory unless it is
    --bare (claude_cli.discovered_memory). `named` as in build_claude_md."""
    discovered = _claude_cli.discovered_memory(claude_args, cwd or EA_BOT_SCRIPT_DIR)
    full_text = "" if "CLAUDE.md" in discovered else _read_file_safe(SCRIPT_DIR / "CLAUDE.md")
    return build_claude_md(needed_modules, full_text, discovered=discovered, named=named)


def _instructions_block(claude_md: str) -> str:
    """The fenced operating-instructions section of a fresh prompt, or ''
    when the run loads everything itself and no topic guide applies."""
    if not claude_md.strip():
        return ""
    return f"=== OPERATING INSTRUCTIONS ===\n{claude_md.strip()}\n=== END OPERATING INSTRUCTIONS ==="


def _prompt_size_record(prompt: str, parts, *, kind: str, fresh: bool, run_dir=None, arm: str = "",
                        room: str = "", thread: bool = False) -> "dict | None":
    """The size record of the prompt a turn sends (prompt_size.measure),
    logged in one line. On a fresh run it adds the memory files the harness
    loads from the run's directory (`run_dir`, default the deployed tree)
    by itself (Claude Code; Codex gets the
    same through codex_turn.context_block); a resume adds none, since the
    session holds them. None when the record cannot be made: the turn goes
    on without it."""
    try:
        from preprocessor import prompt_size as _ps
        loaded = {}
        if fresh:
            base = run_dir or EA_BOT_SCRIPT_DIR
            args = list(REMOTE_ARM_ARGS) if arm == "remote" else []
            loaded = _ps.loaded_sizes(_claude_cli.discovered_memory(args, base), base)
        rec = _ps.measure(prompt, parts, loaded=loaded, lane=kind, fresh=bool(fresh),
                          room=room, thread=bool(thread), arm=arm or "claude")
        log.info("prompt size: " + _ps.summary(rec))
        return rec
    except Exception as e:
        log.warning(f"prompt size record skipped: {e}")
        return None


def _mail_view(verb: str, data, msg_id: str = ""):
    """A read the bot made as the owner (graph_actions `verb`'s JSON), as
    the chat-reads rule hands it to this turn's hosted model
    (mail_privacy.read_view): with `msg_id`, the owner's typed message,
    the turn carries item_context.owner_turn's proof. None when the check
    cannot run: the caller then carries nothing of the mail."""
    try:
        from preprocessor import item_context as _ic
        import mail_privacy as _mp  # noqa: PLC0415  (preprocessor/ on sys.path, as keep_gate reads it)
        turn = _ic.owner_turn(msg_id) if msg_id else None
        return _mp.read_view(verb, data, turn=turn)
    except Exception as e:
        log.warning(f"mail read for the prompt left out: the keep check failed ({e})")
        return None


def _turn_levels(msg_id: str = "") -> dict:
    """The chat-reads rule's answer for this turn ({keep level: the level
    it reads at}; item_context.levels_for): `msg_id`, the owner's typed
    message, is the proof. The strict answer of a lane on its own when
    the check cannot run."""
    try:
        from preprocessor import item_context as _ic
        return _ic.levels_for(_ic.owner_turn(msg_id) if msg_id else None)
    except Exception as e:
        log.warning(f"chat reads: the rule could not run, the strict reading holds ({e})")
        return {"local": "local", "facts": "facts", "summary": "summary", "full": "full"}


def _presearch_inbox(briefing_extract: str, msg_id: str = "") -> str:
    """Pre-search inbox for entities not matched in the briefing/ledger.

    When the briefing extract contains a WARNING (no matches) or NOTE
    (low-confidence), run quick ``search-mail`` queries so the LLM already
    has Outlook message IDs and doesn't waste a tool call searching. The
    hits reach the prompt as the chat-reads rule gives them to this turn
    (_mail_view; `msg_id` is the owner's typed message, the proof).
    """
    if ("WARNING: No matching obligations found for:" not in briefing_extract
            and "NOTE: Low-confidence matches for:" not in briefing_extract):
        return ""

    # Extract entity names from the warning/note line
    m = re.search(
        r"(?:WARNING: No matching obligations found for|"
        r"NOTE: Low-confidence matches for): (.+?)$",
        briefing_extract, re.MULTILINE,
    )
    if not m:
        return ""

    entity_names = [e.strip() for e in m.group(1).split(",") if e.strip()][:3]
    if not entity_names:
        return ""

    log.info(f"Pre-searching inbox for unmatched entities: {entity_names}")

    def _search_one(entity: str) -> tuple[str, list[dict]]:
        """Run a single search-mail query. Returns (entity, hits)."""
        try:
            result = subprocess.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "search-mail", "--query", entity, "--top", "3"],
                capture_output=True, text=True, timeout=10,
                cwd=str(SCRIPT_DIR),
            )
            if result.returncode != 0 or not result.stdout.strip():
                return entity, []
            emails = _mail_view("search-mail", json.loads(result.stdout), msg_id)
            if not isinstance(emails, list):
                return entity, []
            return entity, [e for e in emails
                            if isinstance(e, dict) and not e.get("_note")]
        except Exception as exc:
            log.debug(f"Pre-search for '{entity}' failed: {exc}")
            return entity, []

    # Run searches in parallel (typically 1-3 entities, ~1-2s total)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=3) as pool:
        search_results = list(pool.map(_search_one, entity_names))

    parts = [
        "=== PRE-FETCHED INBOX RESULTS ===",
        "(Searched because these entities weren't matched in the obligations ledger.)",
    ]
    found_any = False

    for entity, hits in search_results:
        if not hits:
            continue
        found_any = True
        parts.append(f"\nInbox search '{entity}' ({len(hits)} results):")
        for em in hits:
            subj = em.get("subject", "(no subject)")
            sender = em.get("from", "?")
            hit_id = em.get("id", "?")
            conv_id = em.get("conversation_id", "")
            preview = str(em.get("preview") or "")[:120]
            if em.get("kept_level") and "subject" not in em:
                parts.append(f"  - [{em['kept_level']}]")   # a fixed line: no sender, no subject
            else:
                parts.append(f"  - [{subj}] from {sender}"
                             + (f" ({em['kept_level']})" if em.get("kept_level") else ""))
            parts.append(f"    Message ID: {hit_id}")
            if conv_id:
                parts.append(f"    Conversation ID: {conv_id}")
            if preview:
                parts.append(f"    Preview: {preview}")

    if not found_any:
        log.info("Pre-search: no inbox hits for any entity")
        return ""

    total_hits = sum(len(h) for _, h in search_results)
    log.info(f"Pre-search: injecting {total_hits} inbox results for "
             f"{sum(1 for _, h in search_results if h)}/{len(entity_names)} entities")
    parts.append(
        "\nUse these IDs directly: read a thread with graph_actions.py "
        "get-conversation --conversation-id <id>, reply with mail_actions.py "
        "create-reply --provider outlook. Do not search again for these names."
    )
    parts.append("=== END INBOX RESULTS ===")
    return "\n".join(parts)


# Reply-intent keywords: user wants to draft/reply/respond
_REPLY_INTENT_RE = re.compile(
    r"\b(?:reply|respond|draft|email\s+back|write\s+back|get\s+back\s+to|"
    r"answer|follow\s*up\s+with|reach\s+out)\b",
    re.IGNORECASE,
)


def _prefetch_email_body(msg: str, extract: str, injected_ids: list[str], msg_id: str = "") -> str:
    """Pre-fetch the email body for the top obligation when reply intent is detected.

    Eliminates a get-message tool call during Claude execution.
    Only fetches when: reply intent detected, high-confidence match in extract,
    and we have a Message ID. Max 1 email, 5s timeout. The read goes into
    the prompt as the chat-reads rule gives it to this turn (_mail_view):
    the text in a turn the owner typed (`msg_id`, the proof) with his
    `chat_reads` at `full`, else what the message's keep level and the mail
    gate allow (the record, its facts, or a fixed line).
    """
    if not _REPLY_INTENT_RE.search(msg):
        return ""

    # Don't pre-fetch for scheduling/triage/snooze — those don't need the body
    lower = msg.lower()
    if any(kw in lower for kw in ("schedule", "reschedule", "move my",
                                   "close", "archive", "mark done",
                                   "snooze", "remind me")):
        return ""

    # Get the first injected ID from the obligations section (not inbox search)
    # Look for "Outlook Message ID:" in the extract before the inbox results
    ob_section = extract.split("=== PRE-FETCHED INBOX RESULTS ===")[0] if "PRE-FETCHED" in extract else extract
    ob_ids = re.findall(r"Outlook Message ID:\s*(AAMk[A-Za-z0-9_\-+/=]{20,})", ob_section)
    if not ob_ids:
        return ""

    mail_id = ob_ids[0]  # First (highest-confidence) match
    log.info(f"Pre-fetching email body for Message ID: ...{mail_id[-20:]}")

    try:
        result = subprocess.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "get-message", "--message-id", mail_id],
            capture_output=True, text=True, timeout=5,
            cwd=str(SCRIPT_DIR),
        )
        if result.returncode != 0 or not result.stdout.strip():
            log.debug(f"Pre-fetch email body failed: rc={result.returncode}")
            return ""

        email_data = _mail_view("get-message", json.loads(result.stdout), msg_id)
        if not isinstance(email_data, dict):
            return ""
        body = str(email_data.get("body") or "")
        subject = email_data.get("subject", "(no subject)")
        sender = email_data.get("from", "?")

        if not body:
            return ""

        # Cap at 5KB
        if len(body) > 5000:
            body = body[:5000] + "\n[... truncated at 5KB ...]"

        # A record, a facts view or a fixed line says so; the text is "Body".
        kept = str(email_data.get("kept_level") or "")
        what = ("Body" if not (email_data.get("sealed") or kept)
                else f"In place of the text ({kept or 'sealed mail'}: the local model's record or "
                     "code's fixed line, never the text)")
        log.info(f"Pre-fetched email body: {len(body)} chars from {sender}")
        return (
            f"=== PRE-FETCHED EMAIL BODY ===\n"
            f"(Pre-loaded because high-confidence match + reply intent detected.)\n"
            f"Message ID: {mail_id}\n"
            + (f"From: {sender}\nSubject: {subject}\n" if "subject" in email_data else "")
            + f"{what}:\n{body}\n"
            f"=== END EMAIL BODY ==="
        )
    except Exception as e:
        log.debug(f"Pre-fetch email body error: {e}")
        return ""


def _load_briefing_extract(msg: str, msg_id: str = "") -> tuple[str, list[str]]:
    """Load latest briefing JSON and extract data relevant to this message.

    Returns (extract_text, list_of_message_ids_injected).
    The ID list is used by dispatch logging to detect redundant tool calls.
    `msg_id` is the owner's typed message, for the project pack's proof.
    """
    briefing_path = EA_DIR / "state" / "briefing-latest.json"
    # The whole owner copy of this run's file (briefing_copy): the extract
    # applies the chat-reads rule for this turn itself (levels below).
    try:
        from preprocessor import briefing_copy as _bc
        briefing_text = _bc.read_text(briefing_path)
    except Exception as e:
        log.warning(f"briefing copy unreadable, the file is read: {e}")
        briefing_text = _resident_text(briefing_path)
    if briefing_text is None:
        return "", []
    try:
        briefing = json.loads(briefing_text)
        # Check freshness
        generated = briefing.get("generated_at", "")
        stale_warning = ""
        if generated:
            try:
                gen_dt = datetime.fromisoformat(generated)
                age_hours = (datetime.now(timezone.utc) - gen_dt).total_seconds() / 3600
                if age_hours > 6:
                    stale_warning = (f"(Briefing data is {age_hours:.0f}h old — "
                                     f"verify via ledger.py search for fresh data)\n\n")
            except ValueError:
                pass
        extract = _extract_relevant_briefing(msg, briefing, levels=_turn_levels(msg_id))

        # Pre-fetch inbox results for unmatched entities
        if extract:
            inbox_hits = _presearch_inbox(extract, msg_id)
            if inbox_hits:
                extract = extract + "\n\n" + inbox_hits

        # Extract all Message IDs injected into the prompt (AAMk... pattern)
        injected_ids = re.findall(r"(AAMk[A-Za-z0-9_\-+/=]{20,})", extract or "")

        # Pre-fetch email body when high-confidence match + reply intent
        if extract and injected_ids:
            body_block = _prefetch_email_body(msg, extract, injected_ids, msg_id)
            if body_block:
                extract = extract + "\n\n" + body_block

        # Project pack: when the message clearly names a project (alias,
        # name, or a member), inject its monolithic context so the
        # session starts warm instead of re-deriving from mail + ledger.
        pack_block = _project_pack_for(msg, msg_id)
        if pack_block:
            extract = (pack_block + "\n\n" + extract) if extract else pack_block
        # Cross-project awareness: whenever ONE project is in hand (a pack
        # matched, or the message is about filing/projects), the index of
        # every active project rides along, so the EA can say "this is
        # also sandia-engagement" and file there.
        index_block = _project_index_for(msg, bool(pack_block))
        if index_block:
            extract = (extract + "\n\n" + index_block) if extract else index_block

        text = stale_warning + extract if extract else stale_warning
        return text, injected_ids
    except Exception as e:
        log.warning(f"Failed to load briefing extract: {e}")
        return "", []


_CONV_INDEX_CACHE: dict = {"ts": 0.0, "text": "", "rows": []}
_CONV_INDEX_TTL_S = 120
_CONV_CUE_RE = re.compile(
    r"\bsessions?\b|\bconversations?\b|\belsewhere\b|\bother (?:thread|room|window|chat|tab)s?\b|"
    r"\bwhat else\b|\bmeanwhile\b|\bin parallel\b|\bthe (?:fable|opus|shell|terminal)\b", re.I)


def _session_index_run(*args: str) -> str:
    """Run preprocessor/session_index.py as ea-bot (its transcripts are
    its own, mode 600) the way claude itself is run; '' on any failure."""
    try:
        r = subprocess.run(
            ["sudo", "-n", "-u", "ea-bot", "env", f"HOME={EA_BOT_HOME}", f"EA_DIR={EA_DIR}",
             "python3", f"{EA_BOT_SCRIPT_DIR}/preprocessor/session_index.py", *args],
            capture_output=True, text=True, timeout=25)
        if r.returncode != 0:
            log.warning(f"session_index failed rc={r.returncode}: {(r.stderr or '')[-200:]}")
            return ""
        return r.stdout
    except Exception as e:
        log.warning(f"session_index unavailable: {e}")
        return ""


def _conversation_index_for(msg: str, session_id: str, is_new: bool) -> str:
    """CONVERSATION INDEX: what the other sessions on this host are doing.
    Injected on a new session, in any project or session room or the DM,
    and when the message talks about other conversations. Cached two
    minutes across threads; the current session is left out."""
    m = msg or ""
    if not (is_new or _CONV_CUE_RE.search(m) or m.startswith("[From ")):
        return ""
    now = time.time()
    if now - _CONV_INDEX_CACHE["ts"] > _CONV_INDEX_TTL_S:
        _CONV_INDEX_CACHE["text"] = _session_index_run("--max-chars", "2200", "--days", "7")
        _CONV_INDEX_CACHE["ts"] = now
    text = _CONV_INDEX_CACHE["text"]
    if not text:
        return ""
    # drop this session's own row (the cache is shared across threads)
    if session_id:
        short = session_id[:8]
        keep, skip = [], False
        for ln in text.splitlines():
            if ln.startswith("- ") and f"`{short}`" in ln:
                skip = True
                continue
            if ln.startswith("- ") or ln.startswith("("):
                skip = False
            if not skip:
                keep.append(ln)
        text = "\n".join(keep)
    return text


_PROJECT_INDEX_CACHE: dict = {"ts": 0.0, "text": ""}
_PROJECT_INDEX_TTL_S = 600
_PROJECT_CUE_RE = re.compile(
    r"\bprojects?\b|\bfile (?:this|it|that|under)\b|\bwhich project\b|"
    r"\bcross[- ]?(?:file|project)|\bjournal\b|\bbelongs? to\b", re.I)


def _project_index_for(msg: str, project_in_hand: bool) -> str:
    """The one-screen index of active projects (project_store.index_brief),
    cached ten minutes, injected when a project pack matched, when the
    message is in a project or session room, or when it talks about
    projects or filing. Failure-silent, like the pack."""
    if not (project_in_hand or _PROJECT_CUE_RE.search(msg or "")
            or (msg or "").startswith("[From the private #")
            or (msg or "").startswith("[From #tmp-")):
        return ""
    now = time.time()
    if now - _PROJECT_INDEX_CACHE["ts"] > _PROJECT_INDEX_TTL_S:
        try:
            import project_store  # noqa: PLC0415
            _PROJECT_INDEX_CACHE["text"] = project_store.index_brief()
        except Exception as e:
            log.warning(f"project index skipped: {e}")
            _PROJECT_INDEX_CACHE["text"] = ""
        _PROJECT_INDEX_CACHE["ts"] = now
    text = _PROJECT_INDEX_CACHE["text"]
    if not text:
        return ""
    return (text + "\n(Use `project_store.py pack --project <id>` for any of "
            "them; file or journal cross-project items under the project they "
            "belong to, not the room you are in.)")


def _project_pack_for(msg: str, msg_id: str = "") -> str:
    """Best-matching project pack for a dispatch message, or "".

    Threshold 3 means a deliberate signal (project id, a name-like alias,
    or the full project name) or two weaker ones (member + name word, a
    common-word alias + anything); a lone surname or common word never
    drags in a whole project. Failure-silent: the pack is an accelerant,
    never a dependency. For the owner's typed message (`msg_id`), the
    pack carries item_context.owner_turn's proof, so his `chat_reads`
    choice applies to the voice lines of people with kept mail."""
    try:
        import project_store  # noqa: PLC0415  (preprocessor/ on sys.path)
        hits = project_store.match_projects(msg or "")
        if not hits or hits[0]["score"] < 3:
            return ""
        turn = None
        if msg_id:
            import item_context  # noqa: PLC0415
            turn = item_context.owner_turn(msg_id)
        pack = project_store.build_pack(hits[0]["id"], turn=turn)
        if not pack:
            return ""
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
        return ("PROJECT CONTEXT (auto-matched to '" + pack["project"]
                + "', snapshot " + stamp + "). Orient from it. Before you "
                "assert an item's status, deadline or last action, read that "
                "item live this turn (ledger.py get --id <id>, or the mail "
                "thread) and say what you read:\n"
                + pack["brief"])
    except Exception as e:
        log.warning(f"project pack skipped: {e}")
        return ""


# The reasons a hosted turn did not take the scheduling digest, each logged
# once per process.
_DIGEST_REFUSED: set = set()


def _scheduling_digest_on() -> bool:
    """ea-config.json `scheduling_digest`; off when it cannot be read."""
    try:
        from preprocessor import ea_config as _ea_config
        return _ea_config.scheduling_digest_enabled()
    except Exception:
        return False


def _build_scheduling_context(needed_modules: set[str], named: list | None = None,
                              on_claude: bool = True) -> str:
    """Return scheduling rules + preferences if the scheduling module is
    needed. With the digest setting on, a turn on Claude (`on_claude`) has
    the digest and a line naming the full file for its rules
    (remote_sched_prompt.hosted_rules), while the digest's stamp matches the
    rules file; the full file otherwise. Codex always gets the full file: it
    makes more mistakes with the digest (docs/llm-lanes.md). `named`, a list, gets ("skill:scheduling-rules.md", text) or
    ("scheduling_digest", text), and ("scheduling_preferences", text) (the
    prompt's size record)."""
    if "scheduling" not in needed_modules:
        return ""
    sched_rules = _read_file_safe(SCRIPT_DIR / "skills" / "scheduling-rules.md")
    sched_prefs = _resident_text(EA_DIR / "config" / "scheduling-preferences.json") or ""
    parts = []
    pick = {"mode": "full"}
    if sched_rules and on_claude and _scheduling_digest_on():
        try:
            from preprocessor import remote_sched_prompt as _rsp
            pick = _rsp.hosted_rules(
                sched_rules, _read_file_safe(SCRIPT_DIR / "prompts" / "CLAUDE-scheduling-remote.md"),
                model_path=str(EA_BOT_SCRIPT_DIR / "skills" / "scheduling-rules.md"))
        except Exception as e:
            pick = {"mode": "full", "why": f"the digest could not be read ({e})"}
        if pick["mode"] != "digest" and pick.get("why") not in _DIGEST_REFUSED:
            _DIGEST_REFUSED.add(pick.get("why"))
            log.warning(f"scheduling digest not used, the turn carries the full rules: {pick.get('why')}")
    if pick["mode"] == "digest":
        parts.append(pick["text"])
        if named is not None:
            named.append(("scheduling_digest", pick["digest"]))
    elif sched_rules:
        parts.append(f"SCHEDULING RULES (authoritative source):\n{sched_rules}")
        if named is not None:
            named.append(("skill:scheduling-rules.md", sched_rules))
    if sched_prefs:
        parts.append(f"Scheduling preferences (JSON):\n{sched_prefs}")
        if named is not None:
            named.append(("scheduling_preferences", sched_prefs))
    return "\n\n".join(parts)


def _needs_mcp(msg: str, needed_modules: set[str],
               is_thread_reply: bool = False) -> bool:
    """Thin wrapper around prompt_logic.needs_mcp()."""
    return _needs_mcp_logic(msg, needed_modules, is_thread_reply)


_BASH_ONLY_TOOLS = (
    "Bash(python3 {script_dir}/preprocessor/mail_actions.py *),"
    "Bash(python3 {script_dir}/preprocessor/graph_actions.py *),"
    "Bash(python3 {script_dir}/preprocessor/gmail_client.py *),"
    "Bash(python3 {script_dir}/preprocessor/google_calendar_client.py *),"
    "Bash(python3 {script_dir}/preprocessor/scheduling_engine.py *),"
    "Bash(python3 {script_dir}/preprocessor/fetch_url.py *),"
    "Bash(python3 {script_dir}/preprocessor/web_browser.py *),"
    # A private Google Doc, Sheet, Slides or Drive file (fetch_url.py gets
    # HTTP 401 there): read-only, through the mediator's Drive sign-in.
    "Bash(python3 {script_dir}/preprocessor/drive_client.py *),"
    "Bash(python3 {script_dir}/preprocessor/email_to_pdf.py *),"
    # Read-only text of a .docx, PDF or text file under ~/.ea's document
    # folders: a dontAsk lane refuses unzip and `python3 -c`.
    "Bash(python3 {script_dir}/preprocessor/doc_text.py *),"
    # A .docx from markdown, written under ~/.ea's document folders.
    "Bash(python3 {script_dir}/preprocessor/doc_write.py *),"
    "Bash(python3 {script_dir}/preprocessor/poll_filler.py *),"
    "Bash(python3 {script_dir}/preprocessor/booking_link.py *),"
    "Bash(python3 {script_dir}/preprocessor/compile_letter.py *),"
    # The work on a letter case (docs/ea/letters.md): the owner's decision
    # with their words, materials, the letter's brief, copies, PDF, approval
    # and the submission steps. Nothing in it sends.
    "Bash(python3 {script_dir}/preprocessor/letters_work.py *),"
    "Bash(python3 {script_dir}/preprocessor/ledger.py *),"
    # What the user says about one item (docs/ea/inbox-completion.md): it runs
    # ledger.py, preferences.py and graph_actions.py, each granted here.
    "Bash(python3 {script_dir}/preprocessor/item_feedback.py *),"
    "Bash(python3 {script_dir}/preprocessor/project_store.py *),"
    # Letter cases (letters.py): a person's letter, its places and dates.
    "Bash(python3 {script_dir}/preprocessor/letters.py *),"
    # Work cases of every kind (cases.py): a review, a form, a report.
    "Bash(python3 {script_dir}/preprocessor/cases.py *),"
    "Bash(python3 {script_dir}/preprocessor/style_profiles.py *),"
    # JSON from the scripts above is read with jq, which runs no command and
    # writes no file (a `| python3 -c` filter is a general interpreter and is
    # refused). uniq only as a filter: `uniq IN OUT` would write a file.
    "Bash(jq *),Bash(uniq),Bash(uniq -c),"
    # The remote email writer (CLAUDE.md "Drafting in the user's voice").
    # As ea-bot it only forwards to the owner-side mediator, which holds the
    # endpoint key and writes the body back into ~/.ea/state.
    "Bash(python3 {script_dir}/preprocessor/email_writer.py write *),"
    "Bash(python3 {script_dir}/preprocessor/alert.py *),"
    "Bash(python3 {script_dir}/preprocessor/page_watch.py *),"
    # CLAUDE.md documents this as THE thread-attachment path. Running as
    # ea-bot it holds no Slack token, so it stages into
    # ~/.ea/state/outbox/ for the token-holding bot to upload.
    "Bash(python3 {script_dir}/preprocessor/slack_upload.py *),"
    # The same path under its frontend-neutral name.
    "Bash(python3 {script_dir}/preprocessor/chat_upload.py *),"
    # The personalization store (CLAUDE.md "Personal rules"): a standing
    # preference is recorded with `preferences.py add` instead of anyone
    # editing a skill. One ea-bot-owned config file.
    "Bash(python3 {script_dir}/preprocessor/preferences.py *),"
    "Bash(python3 {script_dir}/preprocessor/autonomy_tiers.py *),"
    "Bash(python3 {script_dir}/preprocessor/onboarding.py *),"
    # The conversation index: what the other sessions on this host are
    # doing. Read-only over the ea-bot user's own transcripts.
    "Bash(python3 {script_dir}/preprocessor/session_index.py *),"
    # Meeting transcripts from a watched folder (docs/ea/transcripts.md): the
    # offers, and the folder verbs, which a resident process only stages for
    # the owner's process to apply on his own words. Not `tick`: the pass
    # runs as the owner.
    "Bash(python3 {script_dir}/preprocessor/transcript_offer.py *),"
    "Bash(python3 {script_dir}/preprocessor/transcript_watch.py add-folder *),"
    "Bash(python3 {script_dir}/preprocessor/transcript_watch.py remove-folder *),"
    "Bash(python3 {script_dir}/preprocessor/transcript_watch.py auto *),"
    "Bash(python3 {script_dir}/preprocessor/transcript_watch.py status*),"
    # Deferred sends: ONLY the cancel verb. `add` parks a draft the */5 cron
    # later sends unattended, so it stays denied (scripts/disallowed-tools.txt)
    # behind the confirm-token'd schedule-send button. `cancel` only STOPS
    # mail going out, so it needs no button.
    "Bash(python3 {script_dir}/preprocessor/scheduled_sends.py cancel *),"
    # Working documents reviewed as GitHub pull requests (docs/ea/doc-review.md),
    # in ea-bot's own clone with the bot account's fine-grained token. The token's
    # scope (one repo, contents and pull requests) is the boundary. Raw git
    # is not allowed: its options run arbitrary commands, which would undo
    # the lane's allowlist; doc_review.py covers every step.
    "Bash(python3 {script_dir}/preprocessor/doc_review.py *),"
    # The EA's GitHub Pages sites (docs/ea/sites.md): the same shape as
    # doc_review, one bot-account token per site repository, contents only.
    "Bash(python3 {script_dir}/preprocessor/site_tools.py *),"
    # Overleaf projects (docs/ea/overleaf.md): the same shape, with a token
    # on the EA's own Overleaf account; the projects the user invites that
    # account to are the boundary.
    "Bash(python3 {script_dir}/preprocessor/overleaf_tools.py *),"
    # Plain reads, so a search through a draft does not wait on the
    # auto-mode classifier. None of them runs another command.
    "Bash(grep *),Bash(head *),Bash(tail *),Bash(wc *),"
    # Glob and Grep read no more than Read and Bash(grep *) do. A subagent
    # (Explore) searches with them; without them it can only guess names.
    "Glob,Grep,"
    # Write and Edit come from _resident_write_grants(), scoped to the
    # paths the EA writes (preprocessor/resident_write_paths.py).
    "Bash(cat *),Bash(ls *),Read,WebFetch,WebSearch,"
    # Subagents: the email-author agent (.claude/agents/email-author.md)
    # writes email and letter bodies on its own model.
    "Agent"
)

def _load_disallowed_tools() -> str:
    """Load --disallowedTools CSV from scripts/disallowed-tools.txt.

    Defense-in-depth: even though the bot's --allowedTools is a coarse
    `Bash(python3 .../graph_actions.py *)` glob (which technically matches
    send-draft / request-confirm / etc.), the gated subcommands inside
    graph_actions.py also refuse to run without a valid confirm-token.
    This list ensures the LLM can never even attempt to invoke them at
    the tool-permission layer.

    File format: one tool pattern per line, '#' comments OK. Concatenated
    into a comma-separated CSV.
    """
    path = SCRIPT_DIR / "scripts" / "disallowed-tools.txt"
    paths = [path]
    # "drafting": false in ea-config.json adds every drafting verb, as in
    # the other launchers, and so does the owner's copy of the switch
    # (policy_switches.py); a failed read counts as off.
    try:
        from preprocessor import ea_config as _ea_config
        drafting = _ea_config.profile_features()["drafting"]
    except Exception as e:
        log.warning(f"drafting switch unreadable, drafting verbs denied: {e}")
        drafting = False
    if not drafting:
        paths.append(SCRIPT_DIR / "scripts" / "disallowed-tools.no-drafting.txt")
    lines = []
    for p in paths:
        if p.exists():
            for ln in p.read_text().splitlines():
                s = ln.strip()
                if s and not s.startswith("#") and s not in lines:
                    lines.append(s)
    # Denials an enabled plugin declares (docs/plugins.md) join the list.
    try:
        from preprocessor.plugin_registry import denied_tools as _plugin_denied_tools
        lines += [t for t in _plugin_denied_tools() if t not in lines]
    except Exception as e:
        log.warning(f"plugin tool denials unavailable: {e}")
    return ",".join(lines)


_MCP_TOOLS = (
    # Gmail MCP, reads only: search and read the user's primary Gmail. Tool
    # names must match the live claude.ai Gmail connector: search_threads /
    # get_thread / list_drafts / list_labels (NO `gmail_` prefix, and there
    # is no read_message; reads come back through get_thread). A `gmail_*`
    # name matches nothing and the request is denied. Drafts are written
    # with mail_actions.py create-draft / update-draft in every account:
    # the connector's create_draft rewrote every link as a google.com/url?q=
    # redirect, so it and update_draft are denied
    # (scripts/disallowed-tools.txt).
    "mcp__claude_ai_Gmail__search_threads,mcp__claude_ai_Gmail__get_thread,"
    "mcp__claude_ai_Gmail__list_drafts,mcp__claude_ai_Gmail__list_labels,"
    # Google Drive MCP, reads only (the same verbs run-plugin.sh grants; the
    # write verbs are on scripts/disallowed-tools.txt).
    "mcp__claude_ai_Google_Drive__search_files,mcp__claude_ai_Google_Drive__read_file_content,"
    "mcp__claude_ai_Google_Drive__get_file_metadata,mcp__claude_ai_Google_Drive__list_recent_files,"
    # The chat platform's read tools (Slack MCP, reading only) come from
    # FRONTEND.llm_tool_grants() in _build_allowed_tools; a frontend with
    # no MCP connector grants none.
    # Google Calendar: NOT included. Use google_calendar_client.py via Bash
    # instead — MCP gcal tools are unreliable in subprocess environments.
)


def _plugin_tool_grants() -> str:
    """Comma-prefixed Bash grants for interactive plugins' own scripts.

    A plugin whose skill instructs the resident to run its scripts must
    also be RUNNABLE, or the call dies at the permission gate. Cached: the
    registry re-scans only when the plugins dir changes."""
    try:
        from preprocessor import plugin_registry
        # The default scan: EA_DIR/plugins, plus the v2 plugins the owner's
        # lock enables (docs/plugins.md) whose files still match the lock.
        grants = plugin_registry.plugin_tool_grants()
        if plugin_registry.integrity_failures():
            # A changed plugin gets no grant; the health channel hears once.
            threading.Thread(target=plugin_registry.alert_integrity_failures,
                             daemon=True, name="plugin-integrity-alert").start()
        if plugin_registry.unadopted_pending():
            # An old-style chat plugin the owner never adopted gets no skill
            # and no grant; he hears once, with the command that adopts it.
            threading.Thread(target=plugin_registry.alert_unadopted,
                             daemon=True, name="plugin-unadopted-alert").start()
        return ("," + ",".join(grants)) if grants else ""
    except Exception as e:
        log.warning(f"plugin tool grants unavailable: {e}")
        return ""


def _resident_write_grants() -> str:
    """Comma-prefixed Edit rules for the paths the EA writes. Empty (no
    file tools) when the module is missing: the grant fails closed."""
    try:
        from preprocessor.resident_write_paths import grants_csv
        return "," + grants_csv(str(EA_BOT_HOME), str(EA_DIR))
    except Exception as e:
        log.warning(f"write grants unavailable, the file tools are off: {e}")
        return ""


def _build_allowed_tools(use_mcp: bool) -> str:
    """Build the --allowedTools string, with or without MCP tools."""
    bash_tools = (_BASH_ONLY_TOOLS.format(script_dir=EA_BOT_SCRIPT_DIR)
                  + _resident_write_grants() + _plugin_tool_grants())
    if use_mcp:
        chat_grants = FRONTEND.llm_tool_grants()
        return _MCP_TOOLS + (chat_grants + "," if chat_grants else "") + bash_tools
    return bash_tools


def _body_file_path(msg_ts: str, step_id: str | None = None) -> str:
    """Return a unique reply-body file path for this invocation.

    Uses the Slack message timestamp (unique per user message) plus an
    optional step_id for parallel step safety. Each subprocess gets its
    own file — no cross-invocation collisions.
    """
    safe_ts = msg_ts.replace(".", "-")
    if step_id:
        return f"{EA_BOT_HOME}/.ea/state/reply-body-{safe_ts}.{step_id}.txt"
    return f"{EA_BOT_HOME}/.ea/state/reply-body-{safe_ts}.txt"


# A body or a brief file in the resident's state this long after it was
# written is from a run that is over (_purge_stale_bodies).
STALE_BODY_S = 3600


def _purge_stale_bodies(now: float | None = None) -> int:
    """Remove the email bodies and writer briefs an earlier run left in the
    resident's state: each reply-body*.txt (the operating file's
    reply-body.txt, a turn's reply-body-<ts>.txt and its .brief.txt) an hour
    after it was written. The writer's body for a kept thread never lands
    there now (email_writer, "Where the body goes"); this takes out what
    older runs left. How many went; never raises."""
    import glob as _glob
    gone = 0
    try:
        cutoff = (time.time() if now is None else now) - STALE_BODY_S
        for f in _glob.glob(str(EA_DIR / "state" / "reply-body*.txt")):
            try:
                if os.path.getmtime(f) < cutoff:
                    os.unlink(f)
                    gone += 1
            except OSError:
                pass
    except Exception:
        pass
    return gone


def _tools_block(body_file: str, needed_modules: set[str] | None = None) -> str:
    """Return the tools documentation block (shared between mono and step prompts).

    body_file: per-invocation path for email body text, unique per subprocess.
    needed_modules: set of active modules (from _detect_needed_modules).
    """
    bf = body_file
    sd = EA_BOT_SCRIPT_DIR

    scheduling_tool_block = ""
    # Poll-filling also uses scheduling_engine internally (it treats the
    # poll's slot grid as an external attendee's availability), so it
    # needs the same canonical/forbidden/absolute-paths rules. Without
    # this, polls-only requests get the bare "use scheduling_engine.py
    # <subcommand>" hint and the model burns turns rediscovering the API.
    if needed_modules and (
        "scheduling" in needed_modules or "polls" in needed_modules
    ):
        scheduling_tool_block = f"""
- SCHEDULING: `scheduling_engine.py` has EXACTLY FIVE subcommands
  (plus `reschedule-brief` for a "can we move it?" email). Pick by the
  question:

  * Open propose ("what times work?"):
      python3 {sd}/preprocessor/scheduling_engine.py propose-meeting \\
        --duration <minutes> --days-ahead <days> --num-options <N> \\
        --attendees '<JSON array>' [--constraints '<JSON array>']
      Attendee JSON: [{{"email":"name@example.edu","name":"Name","type":"internal|external",
        "availability":[{{"day":"YYYY-MM-DD","start":"HH:MM","end":"HH:MM"}}]}}]

  * Specific-time check ("is this exact slot free?"):
      python3 {sd}/preprocessor/scheduling_engine.py validate-draft \\
        --times '[\"YYYY-MM-DDTHH:MM:SS-06:00\"]' --duration <minutes>

  * People check ("are THESE people free in THIS window?", including a
    window the user already holds, e.g. adding someone to a 1:1):
      python3 {sd}/preprocessor/scheduling_engine.py check-attendees \\
        --attendees a@example.edu,b@example.edu \\
        --start YYYY-MM-DDTHH:MM:SS --end YYYY-MM-DDTHH:MM:SS
    Returns free/busy per person and the user's own events in the
    window with their ids. `--ignore-event <id>` (on this verb,
    validate-draft and propose-meeting) treats one of the user's own
    events as free for that call.

  * After-send pattern learning:
      python3 {sd}/preprocessor/scheduling_engine.py log-decision \\
        --event "..." --action moved|kept|cancelled \\
        --for "..." --contact "..." --contact-type colleague|external|dean|vip

  * Suggest preference updates from history:
      python3 {sd}/preprocessor/scheduling_engine.py review-patterns

  TRUST THE OUTPUT. ONE call per question, no re-checking. Before you
  write that you could not check something, name the verb you ran and
  what it returned; if no verb covers the question, say that instead.

  FORBIDDEN (these subcommands NO LONGER EXIST — argparse will reject
  with "invalid choice"): new-meeting, add-attendee, add-constraint,
  solve-meeting, find-slots, check-slots, get-availability. The
  multi-step workflow is gone — `propose-meeting` does it all in one
  call.

  DATE HYGIENE: if the user names a weekday + day-of-month (e.g.
  "Tue May 27"), VERIFY before acting:
  `date -d "2026-05-27"` → if it prints "Wed", that combination is
  wrong; ASK the user which they meant. Don't silently pick one."""
    else:
        scheduling_tool_block = f"""
- Bash(python3 {sd}/preprocessor/scheduling_engine.py <subcommand>) for scheduling"""

    google_calendar_block = (f"""- An event on one of the user's Google calendars ({_USER_GOOGLE_CALENDARS})
  goes through the Create button like an Outlook event: stage
  ~/.ea/state/pending-event.json with "calendar": "<account>", and
  "attendees" (email addresses) when it has guests. A JSON array with one
  Outlook object and one Google object puts the same event on both. To
  move or delete one, or change its guests ("attendees": the full list
  after the change), put the same key and the Google event_id (from
  google_calendar_client.py get-events) in pending-event-update.json or
  pending-event-delete.json.
""" if _USER_GOOGLE_CALENDARS else "")
    calendar_note = _accounts.calendar_write_note(owner=True)
    if calendar_note:
        google_calendar_block += f"- {calendar_note}\n"
    return f"""Tools available:
- COMMAND SHAPE (every lane): the Bash allowlist matches the literal
  command line. One script per Bash call, always as
  `python3 {sd}/preprocessor/<script>.py ...`. A `cd`, a `;`, a `&&`, a
  relative path, a `~`, a bare `python`, a shell variable, a loop or a
  `$(...)` matches nothing and is refused. Read a script's JSON with jq
  in its own call.
  A refusal reads "Permission to use Bash has been denied because Claude
  Code is running in don't ask mode". That is a command-shape error on
  the one call, never a lane outage: rewrite the command in the shape
  above and run it again. Do not report to the user that shell access is
  gone, do not spawn an agent to audit permissions, and do not touch
  ~/.claude/settings.json; those are dead ends in this subprocess.
- Read/Write/Edit files
- Bash(python3 {sd}/preprocessor/mail_actions.py <verb> --provider outlook|gmail)
  for mail on both providers: search, get-message, get-draft, create-draft,
  create-reply, update-draft, delete-draft, create-forward, preflight-check,
  mark-read, mark-unread, and describe-attachment --all-images (an image on a
  message, a picture in the body included, read out as text; never tell the
  user an image could not be read before you run it). A fact the mail
  record leaves out (kept or sealed mail, what a forward carried): ask
  --provider outlook --conversation-id <id> --question "<the fact>"; the
  local model answers from the full text. Check a draft's
  recipients before sending with preflight-check. Never search plus a
  get-message per hit -- search matches
  loosely, so you pay for hits that are not in the thread.
  IMPORTANT for drafts: Write body text to {bf} first,
  then use --body-file {bf} (avoids shell escaping issues).
  If Write fails with "File has not been read yet", Read the file first, then use Write
  (or Edit to replace the entire content). Do NOT skip the body file — the draft WILL be
  empty without it.
- Bash(python3 {sd}/preprocessor/graph_actions.py <cmd>) for Outlook only:
  get-conversation, list-mail, create-event, update-event, delete-event, get-event,
  archive-message, snooze-message, wake-snoozed, get-attachments, scan-attachments,
  attach-file and remove-attachment (on a draft; a swap is remove, then attach).
  To READ A THREAD: get-conversation --conversation-id <id>. ONE call for
  the whole thread, quoted history stripped. Every search / list-mail row
  carries conversation_id. For "what is newest in <folder>": list-mail
  --folder sentitems --top 25 (server-side newest-first).
- Bash(python3 {sd}/preprocessor/ledger.py <cmd>) for obligations:
  add, update, close, get, list, search, stats
  (Do NOT read/edit the .db file directly — use this CLI)
- Bash(python3 {sd}/preprocessor/project_store.py <cmd>) for project context:
  pack --project <id> (the monolithic read), match --text "...",
  journal --project <id> --text "..." --kind decision|milestone|note,
  file-message, link-person, add-person, list, tree, get,
  files [--since YYYY-MM-DD] [--query "..."] (the files the user dropped,
  with each one's path and gist; "did you see it?" starts here).
  Journal decisions and milestones as they happen; file notable emails to
  their project. A project pack may already be injected above — do not
  re-fetch it.
- Gmail MCP — for Gmail search (may be unavailable; use mail_actions.py search --provider gmail as fallback)
{google_calendar_block}- The EA-Managed calendar is YOUR OWN rule store, and you may edit it
  freely without asking. No button, no pending-event file:
    google_calendar_client.py list-ea-managed [--show-instances]
      -> every hold with its event_id (start here; you need the id)
    google_calendar_client.py update-event --event-id <id>
      [--start <ISO>] [--end <ISO>] [--summary "p1 ..."] [--recurrence RRULE]
    google_calendar_client.py delete-event --event-id <id>
  Both default to the EA-Managed calendar and REFUSE any other one, so
  use them for holds and preference tokens (wh/nm/p0/p1/p2/wr) only.
  A real meeting still goes through pending-event-update.json /
  pending-event-delete.json, because moving it mails the attendees.
  Entries marked [auto] are reconciler-owned: a hand edit to the time
  is overwritten within 30 minutes, though an edited token WORD is
  preserved. Change the underlying meeting instead.{scheduling_tool_block}
- Bash(python3 {sd}/preprocessor/fetch_url.py --url <url>) for reading web pages
- Bash(python3 {sd}/preprocessor/web_browser.py read --url <url>) for on-demand
  browser reads, including links found in email or earlier turns. This runs
  through the mediator outside Codex's network sandbox, as ea-bot.
  web_browser.py fill --url <url> --actions-json '<array>' previews forms;
  submit also needs --submit-selector and --success-text. Read web-reading.md
  for action shapes and submission verification. Fill and submit stage an
  owner confirmation card; no data entry or upload runs before the click.
  Use this path when fetch_url.py cannot read a page; do not ask the user
  for screenshots first.
- Bash(python3 {sd}/preprocessor/drive_client.py read --url <link>) for a Google
  Doc, Sheet, Slides or Drive file (private links answer 401 to fetch_url);
  search --query "<words>" finds one, download --output saves one for doc_text.py
- Bash(python3 {sd}/preprocessor/doc_text.py <path>) for the text of a .docx,
  .xlsx, PDF or text file under ~/.ea (state, docs, uploads, letters,
  research): comments come at the end; --tracked marks tracked changes; a
  sheet prints as a table with row numbers and column letters
- Bash(python3 {sd}/preprocessor/doc_write.py docx --in <file.md> --out <path>.docx)
  for a Word file: write the content as markdown first (headings, lists,
  tables, **bold**), the output goes under ~/.ea/docs, letters, state or
  research; --template <docx> keeps a letterhead's styles and headers;
  --comments <file.json> adds Word comments: a JSON list of objects with
  "anchor" (text as it reads in the document) and "text" (the comment);
  the result's comments_missing names the anchors it did not find.
  Never hand-write RTF or XML for a document someone will open in Word.
- Bash(python3 {sd}/preprocessor/doc_write.py xlsx --in <rows.csv> --out <path>.xlsx)
  for a spreadsheet: write the rows as CSV first. --template <xlsx> copies
  a form with its header and styles; --start-row N --replace writes the
  rows from row N and clears the old ones below; --set C4="text" fills one
  cell. Read the result back with doc_text.py before you attach it."""


# The turn's four templates (docs/dev/bot-split.md). Each takes what its
# text reads, under the names the text reads them by, and returns the
# prompt and the named parts its size record measures (prompt_size.py).


def scheduling_prompt(*, sched_core, user_profile, scheduling_context, staged_guide, user_rules,
                      tools_block, task_block, sched_named, task_named):
    """The scheduling lane's prompt: the whole lane in the scheduling
    channel, and a pure top-level scheduling ask anywhere else."""
    prompt = f"""{sched_core}

=== USER PROFILE ===
{user_profile}
=== END USER PROFILE ===

{scheduling_context}

STAGED EVENTS (JSON shapes and workflows):
{staged_guide}

{user_rules}

{tools_block}

{OWNER_TEXT_RULE}

{task_block}"""
    size_parts = [("operating_file", sched_core), ("profile", user_profile), *sched_named,
                  ("guide:scheduling.md", staged_guide), ("user_rules", user_rules),
                  ("tools", tools_block), *task_named]
    return prompt, size_parts


def reply_prompt(*, _PS, user_profile, writing_style_block, briefing_extract, reply_skill, tools_block,
                 EA_BOT_SCRIPT_DIR, user_msg):
    """The slim reply prompt: a simple email reply with no other module."""
    prompt = f"""You are an EA reply assistant. Draft the reply and create the Outlook draft.

{_PS['format_rule_reply']}

=== USER PROFILE ===
{user_profile}
=== END USER PROFILE ===

{writing_style_block}

{briefing_extract}

ENTITY ACCURACY RULE: When the user references a specific person, email, or
event, locate the exact matching item in the obligations data above or via
ledger search BEFORE acting. If you cannot find a match, tell the user and ask
for clarification. NEVER guess or fabricate entity names.

Follow these skill instructions:

{reply_skill}

{tools_block}

SAFETY:
- Create drafts via create-reply. Do NOT call send-draft.
- The bot auto-posts :lock: Send/Cancel block after you create the draft.
  DO NOT post the draft body yourself or ask "want any changes?" — the
  :lock: block IS the approval step. Just create the draft and post
  ONE short confirmation line.
- Use reply-all by default. Use --sender-only for polls only.
- NEVER guess contact names. Use exact names from email headers.
- Write body to file first, then use --body-file.

{_STYLE_RULES}

PATHS:
All ea-system scripts live at /home/ea-bot/ea-system/preprocessor/. Every
Bash call is one script on its absolute path, never ~/.ea/preprocessor/...
(which does not exist), never `cd` plus a relative name, never two
commands joined with `;` or `&&`.

If a Bash call comes back "Permission to use Bash has been denied because
Claude Code is running in don't ask mode":
- The shape of that one command was wrong. Rewrite it as
  `python3 /home/ea-bot/ea-system/preprocessor/<script>.py ...` and run
  it again. The lane's shell is not gone; the other scripts still run.
- Do NOT tell the user that shell access was denied, invoke
  permission-diagnosis skills, spawn sub-Agents to audit permissions, or
  try to edit ~/.claude/settings.json. Those paths are dead ends in this
  subprocess and waste the turn budget.

EFFICIENCY RULE — TURN BUDGET:
You have a STRICT budget of 8 tool-call turns.
If the email cannot be found, tell the user IMMEDIATELY. Do NOT search repeatedly.
Plan your tool calls before executing.

{_PS['output_only']}
{OWNER_TEXT_RULE}
Use ledger.py for obligation tracking (add/update/close/list/search).
To close a ledger item the user said is done: python3 {EA_BOT_SCRIPT_DIR}/preprocessor/ledger.py close --id <item_id> --note "reason" --user-said "<their words>". When it only looks done, ledger.py propose --id <item_id> --why "<evidence>" (the user confirms on the card; CLAUDE.md rule 8)

The user's message:
> {user_msg}"""
    size_parts = [("profile", user_profile), ("writing_style", writing_style_block),
                  ("briefing", briefing_extract), ("skill:reply.md", reply_skill),
                  ("tools", tools_block), ("style_rules", _STYLE_RULES), ("message", user_msg)]
    return prompt, size_parts


def main_prompt(*, _PS, instructions, user_profile, briefing_extract, skill_instructions, task_block,
                tools_block, scheduling_context, EA_BOT_SCRIPT_DIR, EA_DIR, thread_ts, md_named,
                skill_named, task_named, sched_named):
    """The main prompt of a fresh session. The run in the deployed tree
    loads CLAUDE.md and CLAUDE.local.md itself, so `instructions` carries
    the topic guides only; a --bare remote-arm run gets the core and the
    overlay there. This prompt always runs with CLAUDE.md, so it does not
    restate CLAUDE.md's rules on revising a draft (rule 5a) or closing a
    ledger row (rules 7 and 8)."""
    prompt = f"""You are the EA agent responding to a real-time {_PS['platform']} message.

{_PS['format_rule_main']}

{instructions}

=== USER PROFILE ===
{user_profile}
=== END USER PROFILE ===

{briefing_extract}

ENTITY ACCURACY RULE: When the user references a specific person, email, poll,
or event, locate the exact matching item in the obligations data above or via
ledger search BEFORE acting. If you cannot find a match, tell the user and ask
for clarification. NEVER guess or fabricate entity names, poll names, or URLs.

{_STYLE_RULES}

File paths (read ONLY if this specific task requires them — avoid loading files not needed):
- Obligations ledger: python3 {EA_BOT_SCRIPT_DIR}/preprocessor/ledger.py (list/get/search/add/update/close)
- Autonomy tiers: {EA_DIR}/config/autonomy-tiers.json
- Project store: Bash(python3 {EA_BOT_SCRIPT_DIR}/preprocessor/project_store.py pack --project <id>)
- VIP senders: {EA_DIR}/config/vip_senders.txt
- Scheduled sends: {EA_DIR}/state/scheduled-sends.json

When the user attaches files (receipts, images, PDFs):
- Files are downloaded to {EA_DIR}/uploads/ with the local path in the message.
- For a .docx, an .xlsx or a PDF: read it with
  python3 {EA_BOT_SCRIPT_DIR}/preprocessor/doc_text.py <local path>.
- For receipts: copy to {EA_DIR}/receipts/<trip_name>/ and update the
  obligations ledger entry (via ledger.py update). Confirm what you saved
  and the current receipt tally for that trip.
- For images: you can read/view the local file path directly.

{skill_instructions}

{task_block}

{tools_block}

USAGE QUERY: If the user asks "usage", "quota", or "limits", the bot
handles it automatically (zero tokens). Do NOT attempt to answer usage
questions yourself.

{scheduling_context}

EFFICIENCY RULE — TURN BUDGET:
You have a STRICT budget of 8 tool-call turns for simple tasks (reschedule,
single draft, single reply, status check).
If a task is IMPOSSIBLE (e.g., the email has no RSVP mechanism, a link does not
exist, a person is not found), report this IMMEDIATELY and stop. Do NOT search
repeatedly or try workarounds — one check, then tell the user.
Do NOT:
- Read CLAUDE.md, CLAUDE.local.md or config files: the instructions are already loaded.
- Read briefing-latest.json — the relevant extract is already above.
- Search the ledger for general context on a simple task; there, search only for a
  specific ID. A request to scan the inbox, or to say what else needs attention, is
  not a simple task: the REPLIES THAT WAIT block, when the prompt has one, lists the
  rows the reply must account for.
- Call find-slots, check-slots, or get-availability — those commands do not exist.
Plan your tool calls before executing.
For scheduling: ONE call to propose-meeting.
For a reschedule:
  1. get-event (if event ID not in briefing)
  2. Write pending-event-update.json
  3. Respond — DONE.
In ANY pending-event*.json you write, include "thread_ts": "{thread_ts}"
alongside the event fields. It is optional and changes nothing about the
event; it pins the pointer and the result to THIS conversation. The
{_PS['confirm_sentence_wrapped']}

To send a draft LATER (a follow-up after someone's trip, a nudge next
Monday): create the draft as usual, then write
{EA_DIR}/state/pending-schedule-send.json with
{{"draft_id": "<id>", "send_after": "YYYY-MM-DDTHH:MM", "description":
"...", "ledger_id": "<optional>", "thread_ts": "{thread_ts}"}}.
The bot posts a :lock: Schedule/Cancel block; the click is what queues it.
Do NOT call graph_actions.py schedule-send or scheduled_sends.py add
yourself — both are denied, and staging the file is the whole job. A JSON
array stages several at once. NEVER pick the time yourself: if the user
did not give one, ask.

{_PS['output_only']}
{_PS['history_note']}
{OWNER_TEXT_RULE}
Just write the response text directly. Never mention sandboxes, tool restrictions, or
blocked tools in your output — the user does not need to know.
{_PS['format_rule_closing']}"""
    size_parts = [*md_named, ("profile", user_profile), ("briefing", briefing_extract),
                  ("style_rules", _STYLE_RULES), *skill_named, *task_named,
                  ("tools", tools_block), *sched_named]
    return prompt, size_parts


def continuation_prompt(*, _PS, stopped_note, quick_note, user_msg, skill_instructions, skill_named,
                        EA_DIR, thread_ts):
    """The slim prompt of a resumed session: it already carries the
    operating instructions, the briefing extract, the tool history and the
    drafts it made, so this adds only the reply and the reminders."""
    continuation_skills = (
        f"\nSkill instructions relevant to this message:\n"
        f"{skill_instructions}\n" if skill_instructions.strip() else ""
    )
    # The note sits before the reply, so the reply is what the turn
    # reads last.
    stopped_block = f"{stopped_note}\n\n" if stopped_note else ""
    if quick_note:
        stopped_block = f"{quick_note}\n\n" + stopped_block
    prompt = f"""{_PS['continuation_header']}

{stopped_block}The user replied:
> {user_msg}
{continuation_skills}
Reminders:
- {_PS['output_only_resume']}
- {OWNER_TEXT_RULE}
- To revise a draft you created earlier, use update-draft with its id. NEVER create a second draft for the same email. The bot then retires the old Send card and posts a new one for the revised draft, with a pointer in this thread: say in one line what you changed.
- Do NOT call send-draft. {_PS['confirm_sentence']} For calendar changes, write the pending-event JSON files — the bot posts the :lock: buttons automatically. Include "thread_ts": "{thread_ts}" in them so the pointer and the result land in this thread.
- To send a draft at a future time, write {EA_DIR}/state/pending-schedule-send.json with "draft_id", "send_after" (ISO), "description" and "thread_ts": "{thread_ts}". The bot posts a :lock: Schedule button. Do NOT call schedule-send yourself.
- Fresh data beats memory: if calendar/inbox state may have changed since earlier in this conversation, re-check with tools."""
    size_parts = [("message", user_msg), *skill_named]
    return prompt, size_parts
