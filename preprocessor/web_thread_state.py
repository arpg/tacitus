"""The EA's side of the web chat's conversation states (docs/webchat-state.md).

botcore's thread_state.ThreadStates runs the rules and the tick over the
web chat's store. This module gives it what only the EA has:

  ledger_rows(ledger_ids, conversation_ids)
      the ledger rows a batch of threads links to, by id or by
      conversation id: read-only queries on one connection
      (ledger.guarded_connect), never a write. Each row is {"id", "type",
      "status", "conversation_id", "deadline", "last_action"} in the
      ledger's own words (the canonical type and status; a `waiting`
      status stays `waiting`). The model reads the deadline and the last
      action of a row the rules leave to it (as about() lets each reader
      have it). With the item context shadow on, it also compares the
      owner's word on those rows' items with what the rows show, as the
      rules read them (item_context.thread_state_shadow).

  about(ctxs, reader)
      what each conversation a model step reads is about, for that reader
      (`local`, the owner's own model, or `hosted`), through item_context
      (for_conversations: a lane that runs on its own, purpose
      thread_state): the items it names (its linked rows, the mail
      conversations its cards name, the thread an alert or a hand-off
      opened for one, item_threads), their keep level and the owner's
      word on them. The keep rule: the hosted model reads a conversation's
      messages only when every item it and its cards name is kept at
      `full` (item_context.view of the conversation part); one that names
      no item reads as `local` on an install that keeps mail on its own
      machine (a local model is set up: a turn the owner started may have
      read kept mail into it without naming it) and as `full` on one that
      keeps none. A conversation kept off the hosted model goes to the
      owner's own model (kept_answer) or, when none answers, to code. For
      a hosted reader each linked row goes at its item's view (a kept row:
      its type, status and date and the fixed line, never its last
      action), a card's title at its own items' level (the kept form,
      home_screen.kept_title). Both readers get the owner's word on each
      item in his own words where he gave them, else in plain words that
      say whose words they are, and `stands` (no reply needed, or held) for
      the code rule after the model's answer (thread_state.admit). A
      reopen ends his word (item_context.owner_word). With the shadow on,
      a conversation the keep rule holds off the hosted model is logged
      (`kept_off`), on either route. A failure keeps the conversations off
      the hosted model (the engine's rule).

  kept_answer(prompt)
      the local model's text for one conversation kept off the hosted
      model, whatever the route, when a local model is set up; else None
      (code sets its state).

  stands(ctxs)
      for the rules (thread_state.decide's `stands`): the owner's word that
      stands on what each conversation's linked rows belong to
      (item_context.conversation_stands): `hold` when he set it aside with
      Not done (ledger.is_held, read from the rows as they are now),
      `no_reply` when his word that no reply is needed covers it, else ''.
      The registry's snapshot it resolves keys with is kept SNAP_S seconds.

  work(descriptors)
      the work record's frame around one thread-state call
      (item_work.about, task `thread_state`): each item it is about, with
      its keep level and the views the call took.

  route()
      which model judges this tick, from the `thread_state` task of the
      routing table (model_routing.py): `local` (set to local, with a local
      model), `auto` (set to auto, with a local model: the local model, and
      Claude for the threads left when it does not answer) or `hosted` (set
      to hosted, or no local model set up: `local` with no endpoint reads
      hosted, as the table reads it everywhere). `off` while the assistant
      is paused.

  model_answer(prompt)
      the local model's text for one thread, on the local and auto routes:
      the local endpoint (remote_llm.chat, purpose `chat-thread-state`: the
      bot's small jobs' breaker, and a short wait for a request slot), with
      the answer's JSON schema. None on the hosted route, or when the
      endpoint does not answer.

  hosted_answer(prompt)
      Claude's text for a batch of threads (thread_state.batch_prompt: up
      to 20 threads, one JSON array back), on the hosted and auto routes.
      One tool-less run of the Claude CLI as the resident
      (mail_privacy._run_claude, the call the nightly ledger reconcile, the
      briefing's pre-send review and the scheduling backstop make), on the
      `thread_state` model of ea-config.json's `models`, else opus. It runs
      in the bot's own process on the engine's worker thread, never as a
      chat turn. A failure returns None (the states stay as they were) and
      is logged once an hour.

  quiet_now()
      True while the owner's quiet hours hold (quiet_hours.should_defer for
      a normal post: the window in the active timezone, at home only when
      the config says so). The engine posts no "Still need this?" nudge
      then. A check that fails counts as quiet.

  observe(event, ctx, ...)
      the engine's observer (thread_state.ThreadStates.observer). Each
      model answer and each owner tap becomes a record in the closure
      label store (closure_labels.py, docs/ea/closure-signals.md); an
      answer code held to the owner's word is also a `verdict` in the work
      record, and a state code set for a kept conversation a `decision`
      (and `kept_code` in the shadow). Once a tick, with the shadow on,
      each conversation's state is compared with the state of the items it
      names (item_context.state_codes: done_open, held_needs_you,
      no_reply_needs_you), codes and hashed keys only. A tap also closes
      the loop on the ledger where it is safe:

      - Done (the thread header) on a "This looks done" card whose buttons still act
        is the card's Close: `ledger.py confirm` for each row the card
        names that still carries its proposal, and the card's buttons
        give way to a status line (CARD_STATUS, the bot's), so one tap
        settles the card, the row and the conversation.
      - Done on any other conversation: a linked open row that
        carries a close proposal is confirmed the same way; any other
        linked open row closes on the owner's word (`ledger.py close
        --user-said "marked done in the web chat"`), which archives its
        mail as any close does, and is logged with log_missed_closure.py,
        since a closure the owner had to state is a detector defect.
      - Not done on a conversation whose row carries a close proposal
        rejects it (`ledger.py reject`; on a live "This looks done" card
        that is its Still open, and the card gives way to a status line);
        on one whose row a signal closed in the last REOPEN_DAYS days (not
        the owner's own word, nor a duplicate fold) reopens it (`ledger.py
        update --status open`, which vetoes the closing signal). Either way
        the row is then held, still open and not now (`ledger.py hold`,
        ledger.is_held: out of Home's list and the briefing until new mail,
        its date or the owner brings it back), and gets item_feedback's
        `still_open`. Any other open linked row is held as it is: Not done
        means what it means on Home and the cards. The engine then reads
        the thread again, and a conversation whose rows are held is put
        aside (thread_state.ASIDE) until the hold ends. A Not done that
        holds nothing (no linked row, or none to hold) needs him as before,
        and goes to the shadow (`not_done_unheld`).
      - The owner's own message in a conversation whose item he put aside
        is his work on it: its held linked rows' holds end (`ledger.py
        unhold`), as Home's note ends them.

      Nothing is written for an automated post (a briefing names many
      rows), for more than WRITEBACK_CAP rows, or for several open rows
      on different mail threads; a card names its own rows, so none of
      those limits holds a card's Close. Every write goes through those
      CLIs, as the bot's other ledger writes do; nothing writes the
      database here. The owner's typed "done" (quick_answers.py) runs
      the same plan and write-back when the plan holds one row, with his
      own words as the record and the missed-closure log after it.

enable(frontend) hands them to a web front end (ea-chat-bot.py calls it
for the web chat, alone or as a shadow).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path

try:
    import closure as _closure
    import closure_labels as _labels
    import ledger as _ledger
    import model_routing as _routing
    import remote_llm as _remote
    from chat import thread_state as _ts
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import closure as _closure
    from preprocessor import closure_labels as _labels
    from preprocessor import ledger as _ledger
    from preprocessor import model_routing as _routing
    from preprocessor import remote_llm as _remote
    from preprocessor.chat import thread_state as _ts

log = logging.getLogger("chat.web.state")

TASK = "thread_state"
PURPOSE = "chat-thread-state"
TIMEOUT_S = 45
MAX_TOKENS = 300
# The hosted call: the model when ea-config.json's `models` names none for
# the task (the tier the reconcile and the backstop use), and how long one
# run may take.
HOSTED_MODEL = "opus"
HOSTED_TIMEOUT_S = 300
# Ids one query names at most (SQLite's bound on parameters is higher).
CHUNK = 400
# Seconds between two log lines on the same thing (a hosted run that
# fails, quiet hours that cannot be read).
QUIET_S = 3600

_said: dict[str, float] = {}


def _say_once(key: str, msg: str, level: int = logging.INFO) -> None:
    now = time.monotonic()
    if now - _said.get(key, -QUIET_S - 1) >= QUIET_S:
        _said[key] = now
        log.log(level, msg)


def ledger_rows(ledger_ids: list, conversation_ids: list,
                db_path: Path | None = None) -> list[dict]:
    """The ledger rows named by id or by conversation id, read-only, in
    one connection; [] when none is named. Raises when the ledger cannot
    be opened (the engine logs it once and goes on without rows)."""
    ids = sorted({str(i) for i in ledger_ids or [] if i})
    convs = sorted({str(c) for c in conversation_ids or [] if c})
    if not ids and not convs:
        return []
    conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
    found: dict[str, sqlite3.Row] = {}
    try:
        conn.row_factory = sqlite3.Row
        # The type a promoted row had (ledger.shown_type), where the table
        # keeps metadata (a scratch table may not).
        has_meta = any(r[1] == "metadata" for r in conn.execute("PRAGMA table_info(ledger)"))
        rtype = _ledger.SHOWN_TYPE_SQL if has_meta else "type"
        for col, values in (("id", ids), ("conversation_id", convs)):
            for i in range(0, len(values), CHUNK):
                part = values[i:i + CHUNK]
                for r in conn.execute(f"SELECT id, {rtype} AS type, status, "
                                      f"conversation_id, deadline, "
                                      f"last_action FROM ledger "
                                      f"WHERE {col} IN ({','.join('?' * len(part))})", part):
                    found[r["id"]] = r
    finally:
        conn.close()
    out = []
    for r in found.values():
        word = _ledger._word(r["status"])
        # A `waiting` status (and its spellings) stays a status: the rules
        # read it as waiting on someone else.
        status = "waiting" if word in _ledger.STATUS_IS_TYPE else _ledger.STATUS_ALIASES.get(word, word)
        out.append({"id": r["id"], "type": _ledger.canonical_type(r["type"]), "status": status,
                    "conversation_id": r["conversation_id"] or "",
                    "deadline": r["deadline"] or "", "last_action": r["last_action"] or ""})
    _context_shadow(out, db_path)
    return out


# The item context shadow over what the thread-state call is given
# (item_context.thread_state_shadow, behind `"item_context": "shadow"` in the
# private remote-llm.json): at most once in this many seconds.
CONTEXT_SHADOW_S = 300
_context_shadow_at = [-1e18]


def _context_shadow(rows: list[dict], db_path: Path | None = None) -> None:
    """Compare the owner's word on the items these rows belong to with what
    the rows show the model; codes and hashed keys only, to the
    owner-private log. Never slows the engine past one read every
    CONTEXT_SHADOW_S seconds, and never raises."""
    mono = time.monotonic()
    if not rows or mono - _context_shadow_at[0] < CONTEXT_SHADOW_S:
        return
    _context_shadow_at[0] = mono
    try:
        try:
            import item_context as _ic
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import item_context as _ic
        if not _ic.shadow_on():
            return
        conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
        try:
            _ic.thread_state_shadow(rows, conn=conn)
        finally:
            conn.close()
    except Exception as e:
        _say_once("context-shadow", f"web chat: the item context shadow was skipped: {str(e)[:200]}")


def route() -> str:
    """Which model judges now: `local`, `auto` (the local model, then
    Claude for what it leaves when it does not answer), `hosted`, or `off`
    while the assistant is paused: the rules alone set the states then, and
    the first tick after it asks for the threads they left open. The engine
    reads it once a tick."""
    try:
        import ea_config
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ea_config
    if ea_config.scheduled_pause()[0] != "running":
        return "off"
    value = _routing.value(TASK)
    if value == "hosted" or not _routing.local_ready(_remote.config()):
        return "hosted"
    return "auto" if value == "auto" else "local"


def _local(prompt: str) -> str:
    res = _remote.chat([{"role": "user", "content": prompt}], purpose=PURPOSE,
                       schema=_ts.ANSWER_SCHEMA, schema_name="thread_state",
                       max_tokens=MAX_TOKENS, timeout=TIMEOUT_S)
    return str(res.get("content") or "")


def model_answer(prompt: str) -> str | None:
    """The local model's text for one thread's prompt, or None when it
    cannot answer now (the tick stops asking it until the next one)."""
    try:
        if route() not in ("local", "auto"):
            return None
        return _local(prompt)
    except Exception as e:
        log.warning("web chat: the local model did not judge a thread: %s", e)
        return None


def kept_answer(prompt: str) -> str | None:
    """The local model's text for a conversation kept off the hosted
    model, whatever the route: the owner's own model may read everything.
    None with no local model set up, or when it does not answer (code sets
    the state then)."""
    try:
        if not _routing.local_ready(_remote.config()):
            return None
        return _local(prompt)
    except Exception as e:
        log.warning("web chat: the local model did not judge a kept conversation: %s", e)
        return None


def _hosted(prompt: str) -> str:
    """One tool-less hosted call (hosted_text: Claude, or Codex when the
    routing table names it for `thread_state`), as the reconcile and the
    backstop make theirs; its answer text. Raises on a failed run."""
    try:
        import ea_config
        import hosted_text
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ea_config, hosted_text
    model = ea_config.get_models().get(TASK) or HOSTED_MODEL
    r = hosted_text.run(TASK, prompt, model, timeout=HOSTED_TIMEOUT_S)
    if r.get("rc") or not r.get("text"):
        raise RuntimeError(f"{r.get('model_used')} rc={r.get('rc')}: {(r.get('stderr') or '')[-160:]}")
    return str(r["text"])


# The hosted runner; tests put a fake here.
HOSTED = _hosted


def hosted_answer(prompt: str) -> str | None:
    """The hosted model's text for a batch of threads, or None when the
    route is local or the run failed (logged once an hour; the states stay
    as they were)."""
    try:
        if route() not in ("hosted", "auto"):
            return None
        return HOSTED(prompt)
    except Exception as e:
        _say_once("hosted-failed", f"web chat: the hosted model did not judge the thread states; "
                                   f"they stay as they were: {str(e)[:300]}", logging.WARNING)
        return None


def quiet_now() -> bool:
    """True while the owner's quiet hours hold; True when they cannot be
    read, so no nudge goes out at night by mistake."""
    try:
        try:
            import quiet_hours
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import quiet_hours
        return bool(quiet_hours.should_defer("normal"))
    except Exception as e:
        _say_once("quiet", f"web chat: quiet hours could not be read, so no nudge goes out: {e}")
        return True


# ── what a conversation is about: the keep rule and the owner's word ──

# The keep records the levels are read from: None reads the owner's
# (keep_gate), failing closed; a test gives False (labels only).
RECORDS = None
# The card kinds that send a draft: a kept one is named as a kept reply.
DRAFT_CARDS = frozenset({"send", "bulk", "schedule"})


def _ic():
    try:
        import item_context
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import item_context
    return item_context


def keeps_mail() -> bool:
    """True when this install keeps mail on its own machine: a local model
    is set up, so the keep list and the mail records exist (keep_gate).
    True when that, or the settings that say it, cannot be read."""
    try:
        return bool(_routing.keeps_mail(_remote.config()))
    except Exception:
        return True


# How long the registry's snapshot that stands() resolves keys with is
# kept: the rules read it on every change. The rows the word is read
# from are read fresh each time.
SNAP_S = 60.0
_snap_memo: dict = {"at": -1e18, "snap": None, "path": None}


def _snap(conn, path) -> object:
    """The registry's snapshot of the ledger at `path`, read again after
    SNAP_S seconds or for another ledger."""
    mono = time.monotonic()
    if _snap_memo["snap"] is None or _snap_memo["path"] != str(path) or mono - _snap_memo["at"] >= SNAP_S:
        _snap_memo.update(at=mono, snap=_ic().live_snap(conn=conn), path=str(path))
    return _snap_memo["snap"]


def stands(ctxs: list[dict], *, db_path: Path | None = None, snap=None) -> list[str]:
    """The owner's word that stands on what each conversation names, for
    the rules (see the module's note). Raises when the ledger cannot be
    read: the engine then gives the rules no word."""
    threads = thread_keys()
    links = [{"rows": ctx.get("ledger") or [], "convs": ctx.get("convs") or [],
              "keys": threads.get((str(ctx.get("channel")), str(ctx.get("key"))), [])} for ctx in ctxs]
    path = db_path or _ledger.DB_PATH
    conn = _ledger.guarded_connect(path, read_only=True)
    try:
        return _ic().conversation_stands(links, conn=conn,
                                         snap=snap if snap is not None else _snap(conn, path))
    finally:
        conn.close()


def thread_keys() -> dict[tuple[str, str], list[str]]:
    """(channel, thread) -> the item_threads keys of the thread an alert or
    a hand-off opened for an item, whatever its age; {} when the record
    cannot be read."""
    try:
        try:
            import item_threads
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import item_threads
        out: dict[tuple[str, str], list[str]] = {}
        for key, at in item_threads._load().items():
            if isinstance(at, dict) and at.get("channel") and at.get("thread"):
                out.setdefault((str(at["channel"]), str(at["thread"])), []).append(str(key))
        return out
    except Exception:
        return {}


def card_keys(messages: list[dict]) -> dict[str, dict]:
    """{message id: {"ids", "convs"}} for each card among `messages` whose
    value names a row or a mail conversation (thread_state._walk, as
    link_keys reads a card)."""
    out: dict[str, dict] = {}
    for m in messages or []:
        card = m.get("card") if isinstance(m, dict) else None
        if not isinstance(card, dict) or not m.get("id"):
            continue
        keys: dict[str, list] = {"conversation_id": [], "ledger_id": []}
        _ts._walk(card, keys)
        if keys["ledger_id"] or keys["conversation_id"]:
            out[str(m["id"])] = {"ids": keys["ledger_id"], "convs": keys["conversation_id"]}
    return out


def chat_key(ctx: dict) -> str:
    """A conversation's key in the shadow (hashed when written)."""
    return f"chat:{ctx.get('channel')}/{ctx.get('key')}"


def word_line(d: dict) -> str:
    """One word of the owner's on an item, for the prompt: his quote as his
    own words; his tap in the app's words, said to be the app's; else the
    note Tacitus wrote, said to be Tacitus's (item_context's provenance).
    Its day first, and "No reply goes out." when it says so."""
    day = str(d.get("at") or "")[:10] or "an earlier day"
    tail = " No reply goes out." if d.get("no_reply") else ""
    text = " ".join(str(d.get("text") or "").split())
    if d.get("provenance") == "owner" and d.get("said"):
        return f'{day}, in his own words: "{" ".join(str(d["said"]).split())}"{tail}'
    if d.get("provenance") == "code":
        return (f"{day}, by his tap; the app's words for it: {text.rstrip('.')}.{tail}" if text
                else f"{day}, by his tap.{tail}")
    return (f"{day}, he closed it; Tacitus's note, not his words: {text.rstrip('.')}.{tail}" if text
            else f"{day}, he closed it, with no words of his.{tail}")


def _words_of(got: dict, reader: str) -> list[str]:
    """The owner's word on the conversation's items, newest first, as the
    reader may have it."""
    ds = []
    for w in (got.get("words") or {}).values():
        ds += list(w["full"] if reader == "local" else w["data"])
    ds.sort(key=lambda d: (str(d.get("ts") or ""), str(d.get("row") or "")), reverse=True)
    return [word_line(d) for d in ds[:_ts.WORD_CAP]]


def _worded(got: dict) -> set:
    """The rows whose close is a word of the owner's that stands."""
    return {str(d.get("row") or "") for w in (got.get("words") or {}).values() for d in w["full"]}


def _local_rows(ctx: dict, got: dict) -> list[dict]:
    """The linked rows whole, for the owner's own model, less the close
    note of a closed row whose close is his standing word: the word's own
    line says it, with whose words they are."""
    worded = _worded(got)
    return [{k: v for k, v in r.items() if k != "last_action"}
            if str(r.get("id") or "") in worded and r.get("status") not in OPEN_STATUSES else r
            for r in ctx.get("ledger") or []]


def _hosted_rows(ctx: dict, got: dict) -> list[dict]:
    """The linked rows as the hosted reader may see them: each at its
    item's view (item_context), with the fixed line in place of a kept
    row's words, and as _local_rows less a close note his word says. A
    row the read did not cover gives its type and status alone."""
    worded = _worded(got)
    out = []
    for r in ctx.get("ledger") or []:
        v = (got.get("rows") or {}).get(str(r.get("id") or ""))
        if v is None:
            out.append({"type": r.get("type"), "status": r.get("status")})
            continue
        row = dict(v.get("data") or {})
        if str(r.get("id") or "") in worded and r.get("status") not in OPEN_STATUSES:
            row.pop("last_action", None)
        if v.get("line"):
            row["line"] = v["line"]
        out.append(row)
    return out


def _titles(ctx: dict, got: dict) -> dict[str, str]:
    """{message id: the kept form of the card's title} for each card in the
    conversation or linked to it whose own items' level a hosted reader
    may not have its words at (home_screen.kept_title)."""
    try:
        import home_screen
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import home_screen
    kinds = {str(m.get("id")): str((m.get("card") or {}).get("kind") or "")
             for m in list(ctx.get("messages") or []) + list(ctx.get("linked") or [])
             if isinstance(m, dict) and isinstance(m.get("card"), dict)}
    return {mid: home_screen.kept_title(c["level"], draft=kinds.get(mid) in DRAFT_CARDS)
            for mid, c in (got.get("cards") or {}).items() if c.get("view") not in ("full", "summary")}


def _work_items(got: dict, reader: str) -> list[dict]:
    """The work record's descriptor of each item the conversation names:
    its key, rows, thread, keep level and the views the call took."""
    try:
        try:
            import item_work
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import item_work
        out = []
        for key, it in (got.get("items") or {}).items():
            whole = reader == "local"
            row_views = sorted({v["view"] for v in (got.get("rows") or {}).values() if v.get("key") == key})
            word = (got.get("words") or {}).get(key)
            parts = [{"name": "conversation", "view": "full" if whole else got.get("messages", "none")},
                     {"name": "row", "view": "full" if whole else (row_views[0] if len(row_views) == 1
                                                                   else ",".join(row_views) or "none")}]
            if word:
                parts.append({"name": "owner_word", "view": "full" if whole else word["view"]})
            out.append(item_work.item(key=key, rows=it.get("rows") or [], conv=it.get("conv") or "",
                                      keep=it.get("level") or "",
                                      view="full" if whole else got.get("messages", "none"),
                                      parts=parts, state=it.get("state") or ""))
        return out
    except Exception:
        return []


def about(ctxs: list[dict], reader: str, *, db_path: Path | None = None,
          records=None, snap=None) -> list[dict]:
    """The item info (thread_state.ITEM_KEYS) of each conversation a model
    step reads, for `reader` (local or hosted); see the module's note.
    `records` and `snap` stand in for the keep records and the registry's
    snapshot in tests. Raises when the ledger cannot be read: the engine
    then keeps every one of them off the hosted model."""
    ic = _ic()
    threads = thread_keys()
    links = []
    for ctx in ctxs:
        cards = card_keys([m for m in ctx.get("messages") or [] if m.get("kind") in ("card", "status")]
                          + list(ctx.get("linked") or []))
        links.append({"rows": ctx.get("ledger") or [], "convs": ctx.get("convs") or [],
                      "keys": threads.get((str(ctx.get("channel")), str(ctx.get("key"))), []),
                      "cards": cards})
    conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
    try:
        got = ic.for_conversations(links, unknown="local" if keeps_mail() else "full", conn=conn,
                                   records=RECORDS if records is None else records, snap=snap)
    finally:
        conn.close()
    out: list[dict] = []
    kept: list[tuple[str, str, str]] = []
    for ctx, g in zip(ctxs, got):
        info: dict = {"stands": g["stands"], "words": _words_of(g, reader),
                      "work": _work_items(g, reader), "named": g["named"]}
        info["ledger"] = _local_rows(ctx, g)
        if reader == "hosted":
            info["hosted"] = g["messages"] == "full"
            info["ledger"] = _hosted_rows(ctx, g)
            info["titles"] = _titles(ctx, g)
        # Counted on either route: how often the keep rule holds a
        # conversation, by what it names.
        if g["messages"] != "full":
            kept.append(("kept_off", chat_key(ctx), "linked" if g["named"] else "unlinked"))
        out.append(info)
    _shadow_codes(kept)
    return out


def work(descriptors: list[dict]):
    """The work record's frame around one thread-state call
    (item_work.about), naming its items."""
    try:
        import item_work
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import item_work
    return item_work.about(task="thread_state", items=list(descriptors or []))


def _shadow_codes(found: list, *, now=None) -> None:
    """Codes and hashed keys to the item context shadow, when it is on;
    never raises."""
    if not found:
        return
    try:
        ic = _ic()
        if ic.shadow_on():
            ic.log_codes(found, now=now)
    except Exception as e:
        _say_once("state-shadow", f"web chat: the item context shadow was skipped: {str(e)[:200]}")


# The conversations' states against their items': at most once in this
# many seconds.
_states_at = [-1e18]


def _states_shadow(threads: list[dict], *, db_path: Path | None = None) -> None:
    """Each conversation's state against the state of the items it names
    (item_context.state_codes), with the shadow on: codes and hashed keys
    only. At most once every CONTEXT_SHADOW_S seconds; never raises."""
    mono = time.monotonic()
    if not threads or mono - _states_at[0] < CONTEXT_SHADOW_S:
        return
    _states_at[0] = mono
    try:
        ic = _ic()
        if not ic.shadow_on():
            return
        keys = thread_keys()
        rows = [{**t, "keys": keys.get((str(t.get("channel")), str(t.get("key"))), [])} for t in threads]
        conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
        try:
            found = ic.state_codes(rows, conn=conn)
        finally:
            conn.close()
        ic.log_codes(found)
    except Exception as e:
        _say_once("state-shadow", f"web chat: the item context shadow was skipped: {str(e)[:200]}")


def _work_note(kind: str, ctx: dict, **info) -> None:
    """The work record of code's part in a thread-state step: a `verdict`
    for an answer code held to the owner's word, a `decision` for a state
    code set with no model. Never raises."""
    try:
        try:
            import item_work
        except ModuleNotFoundError:  # imported as preprocessor.<mod>
            from preprocessor import item_work
        if not item_work.enabled():
            return
        items = list((ctx.get("item") or {}).get("work") or [])
        row = info.get("row") or {}
        if kind == "verdict":
            answer = info.get("answer") or {}
            item_work.verdict([{"key": d.get("key"), "verdict": "rewritten",
                                "why": f"the owner's word stands ({info.get('admitted')})",
                                "proposed": answer.get("state"), "now": row.get("state")}
                               for d in items], calls=info.get("calls") or (), items=items,
                              task=TASK, what="state")
        else:
            item_work.decision("thread_state_code", inputs={"why": "kept off the hosted model, "
                                                                   "and no local model answered"},
                               choice=str(row.get("state") or ""), items=items, task=TASK)
    except Exception:
        pass


# ── the owner's tap and the model's answer: labels and the write-back ──

HERE = Path(__file__).resolve().parent
# The owner's words a write-back close records (closure.py: the owner's
# statement closes), and the source the missed-closure log names.
WEB_DONE_PHRASE = "marked done in the web chat"
WEB_DONE_NOTE = "done, per the owner (web chat)"
WEB_SOURCE = "web-chat"
WRITEBACK_CAP = 3
REOPEN_DAYS = 7
CLI_TIMEOUT_S = 180
# Rows a tap may close: the ledger's open statuses, and the older
# `waiting` status.
OPEN_STATUSES = tuple(_ledger.OPEN_STATUSES) + ("waiting",)
# Rows Not done holds (ledger.py hold takes an open row; a snoozed one has
# its own day).
HOLD_STATUSES = ("open", "follow_up")
# Interaction types whose threads name rows in passing (a briefing lists
# many): a tap there writes nothing back.
NO_WRITEBACK = frozenset({"automated", "briefing_reply"})


def _entries(ids: list, db_path: Path | None = None) -> list[dict]:
    """The full ledger rows (metadata merged) for `ids`, read-only."""
    ids = sorted({str(i) for i in ids or [] if i})
    if not ids:
        return []
    conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
    out: list[dict] = []
    try:
        conn.row_factory = sqlite3.Row
        for i in range(0, len(ids), CHUNK):
            part = ids[i:i + CHUNK]
            out += [_ledger._row_to_dict(r) for r in conn.execute(
                f"SELECT * FROM ledger WHERE id IN ({','.join('?' * len(part))})", part)]
    finally:
        conn.close()
    return out


def auto_closed(entry: dict) -> str:
    """The signal that closed a row with no word or click of the owner's,
    or "" (the owner closed it, a duplicate was folded, or it is open)."""
    if str(entry.get("status") or "") not in ("completed", "closed"):
        return ""
    cb = entry.get("closed_by") if isinstance(entry.get("closed_by"), dict) else {}
    last = entry.get("last_action") or ""
    sig = str(cb.get("signal") or "") or _closure.infer_signal(last)
    if sig in ("duplicate_of", "detector_sibling"):
        return ""
    if sig:
        return "" if sig in _closure.USER_SIGNALS else sig
    prov = _labels._provenance(last)
    return prov if prov in ("scrubber", "briefing_llm", "inbox_archive") else ""


def proposal_card(messages: list[dict], now: float) -> tuple[dict, list[str]] | None:
    """The live "This looks done" card in a thread and the ledger ids its
    buttons name (each action's `ledger_id` or `ledger_ids`), or None."""
    for m in reversed(messages or []):
        card = m.get("card") if isinstance(m.get("card"), dict) else {}
        if card.get("kind") != "close" or not _ts._live(m, now):
            continue
        ids: list[str] = []
        for a in card.get("actions") or []:
            v = a.get("value") if isinstance(a, dict) else None
            if not isinstance(v, dict):
                continue
            for x in [v.get("ledger_id")] + list(v.get("ledger_ids") or []):
                if isinstance(x, str) and x and x not in ids:
                    ids.append(x)
        if ids:
            return m, ids
    return None


def _card_plan(ctx: dict, state: str, now: float, entries: list[dict] | None) -> dict | None:
    """A tap on a live proposal card's own thread: the header's Done is the
    card's Done (confirm), Not done its Not done (reject), for the rows the card
    names that still carry a proposal. None when the thread holds no
    such card."""
    got = proposal_card(ctx.get("messages") or [], now)
    if got is None:
        return None
    m, ids = got
    found = entries if entries is not None else _entries(ids)
    pending = [e["id"] for e in found if e.get("id") in ids and not _closure.is_plugin_row(e)
               and str(e.get("status") or "") in OPEN_STATUSES
               and isinstance(e.get("close_proposal"), dict)]
    op = "confirm" if state == "done" else "reject"
    return {"action": op if pending else "none", "ops": [(op, i) for i in pending],
            "card": (str(m.get("channel") or ctx.get("channel") or ""), str(m.get("id") or ""))}


def writeback_plan(ctx: dict, state: str, *, now: float,
                   entries: list[dict] | None = None) -> dict:
    """What a tap writes back: {"action", "ops": [(op, ledger id), ...]},
    with "card": (channel, message id) for a proposal card the tap
    answers, and for Not done "held", the linked rows already held. op
    is confirm, close, reject, reopen or hold. The action says why
    nothing is written when the ops are empty (none, automated,
    ambiguous)."""
    if state not in _ts.WRITES_BACK:
        return {"action": "none", "ops": []}
    card = _card_plan(ctx, state, now, entries)
    if card is not None:
        return card
    rows = ctx.get("ledger") or []
    if not rows:
        return {"action": "none", "ops": []}
    kind = (ctx.get("channel_row") or {}).get("kind")
    if _labels.interaction_type(ctx.get("messages") or [], kind,
                                ctx.get("origin") or "") in NO_WRITEBACK:
        return {"action": "automated", "ops": []}
    found = entries if entries is not None else _entries([r.get("id") for r in rows])
    found = [e for e in found if not _closure.is_plugin_row(e)]
    if state == "done":
        open_ = [e for e in found if str(e.get("status") or "") in OPEN_STATUSES]
        if not open_:
            return {"action": "none", "ops": []}
        convs = {str(e.get("conversation_id") or "") for e in open_}
        if len(open_) > WRITEBACK_CAP or (len(open_) > 1 and (len(convs) > 1 or "" in convs)):
            return {"action": "ambiguous", "ops": []}
        # A row that looked done was right: the tap confirms its proposal
        # (no missed closure); any other row closes on the owner's word.
        ops = [("confirm" if isinstance(e.get("close_proposal"), dict) else "close", e["id"])
               for e in open_]
        return {"action": "_".join(sorted({op for op, _ in ops})), "ops": ops}
    since = now - REOPEN_DAYS * 86400
    ops = [("reject", e["id"]) for e in found
           if str(e.get("status") or "") in OPEN_STATUSES
           and isinstance(e.get("close_proposal"), dict)]
    for e in found:
        closed_at = _labels.epoch(e.get("closed_at"))
        if closed_at is None or closed_at < since:
            continue
        if auto_closed(e) or (e.get("last_action") or "") == WEB_DONE_NOTE:
            ops.append(("reopen", e["id"]))
    held = [e["id"] for e in found if _ledger.is_held(e)]
    if len(ops) > WRITEBACK_CAP:
        return {"action": "ambiguous", "ops": [], "held": held}
    # Not done on any other open row is what it is on Home and the cards:
    # still open, not now (at most WRITEBACK_CAP of them). A row already
    # held stays as it is.
    holds = [("hold", e["id"]) for e in found
             if str(e.get("status") or "") in HOLD_STATUSES
             and not isinstance(e.get("close_proposal"), dict) and e["id"] not in held]
    if len(holds) > WRITEBACK_CAP:
        if not ops:
            return {"action": "ambiguous", "ops": [], "held": held}
        holds = []
    ops += holds
    if not ops:
        return {"action": "none", "ops": [], "held": held}
    names = sorted({op for op, _ in ops})
    return {"action": "_".join(names), "ops": ops, "held": held}


def _cli(script: str, *args: str) -> dict:
    """One of the EA's CLIs as this process (the bot runs its ledger verbs
    this way); its last JSON line, with `_exit`."""
    r = subprocess.run([sys.executable, str(HERE / script), *args], capture_output=True,
                       text=True, timeout=CLI_TIMEOUT_S, cwd=str(HERE.parent))
    out: dict = {}
    for line in reversed((r.stdout or "").strip().splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, dict):
            out = got
            break
    out["_exit"] = r.returncode
    return out


# The CLI runner; tests put a fake ledger here.
RUN = _cli
# The bot's hook that replaces a card's buttons with a status line:
# fn(channel, message id, text). The bot sets it (ea-chat-bot.py); None
# leaves the card as it is.
CARD_STATUS = None
# The status line a proposal card takes when a tap on its thread answered it.
CARD_DONE = {"confirm": ":white_check_mark: Done. It is off your list.",
             "reject": ":pushpin: Not done. Tacitus holds it for a week, or until something changes.",
             "none": ":information_source: It changed since the card. Nothing was done."}


def _hold(lid: str, kept_open, where: tuple = ()) -> None:
    """Not done is "still open, not now": a row the tap kept open or opened
    again is held (`ledger.py hold`). A hold that is not written leaves the
    row on the list as before, and says so in the log."""
    if not kept_open:
        return
    res = RUN("ledger.py", "hold", "--id", lid, "--actor", WEB_SOURCE, *where)
    if not res.get("ok"):
        log.warning("web chat: ledger row %s was kept open but not held: %s", lid,
                    res.get("error") or res.get("_exit"))


def _log_missed(lid: str, said: str, later: bool) -> None:
    """The missed-closure log of a close on the owner's word. It reads his
    mail and calendar for its autopsy, which takes seconds, so `later` runs
    it on a thread of its own (LOGGING keeps the live ones) and the caller's
    answer does not wait for it."""
    args = ("log_missed_closure.py", "--ledger-id", lid, "--user-message", said,
            "--source", WEB_SOURCE, "--quiet")
    if not later:
        RUN(*args)
        return

    def run() -> None:
        try:
            RUN(*args)
        except Exception as e:
            log.warning("web chat: the missed closure of %s was not logged: %s", lid, e)
    t = threading.Thread(target=run, name="missed-closure", daemon=True)
    LOGGING[:] = [x for x in LOGGING if x.is_alive()] + [t]
    t.start()


# The missed-closure logs running on their own threads (_log_missed).
LOGGING: list[threading.Thread] = []


def run_writeback(plan: dict) -> list[dict]:
    """Carry out a plan's ops through the CLIs; one result per op. A
    proposal card the plan answers then gives way to its status line. A
    plan's `surface` (home, chat) goes to the row's history. A plan's
    `said` is the owner's own words for a close on his word (a typed
    "done", quick_answers.py), in place of WEB_DONE_PHRASE; `log_after`
    runs the missed-closure log after the close returns (_log_missed)."""
    today = date.today().isoformat()
    done = []
    where = ("--surface", str(plan["surface"])) if plan.get("surface") else ()
    said = " ".join(str(plan.get("said") or "").split()) or WEB_DONE_PHRASE
    for op, lid in plan.get("ops") or []:
        try:
            if op == "confirm":
                res = RUN("ledger.py", "confirm", "--id", lid, "--actor", WEB_SOURCE, *where)
            elif op == "close":
                res = RUN("ledger.py", "close", "--id", lid, "--user-said", said,
                          "--note", WEB_DONE_NOTE, *where)
                if res.get("action") == "closed":
                    _log_missed(lid, said, bool(plan.get("log_after")))
            elif op == "reject":
                res = RUN("ledger.py", "reject", "--id", lid, "--actor", WEB_SOURCE, *where)
                _hold(lid, res.get("ok"), where)
                RUN("item_feedback.py", "--id", lid, "--kind", "still_open", "--source", WEB_SOURCE)
            elif op == "hold":
                res = RUN("ledger.py", "hold", "--id", lid, "--actor", WEB_SOURCE, *where)
            elif op == "reopen":
                res = RUN("ledger.py", "update", "--id", lid, "--status", "open", "--last-action",
                          f"{today}: reopened; the owner marked the conversation as needing "
                          f"them (web chat)", "--actor", WEB_SOURCE, *where)
                _hold(lid, res.get("ok") and not res.get("warning")
                      and (res.get("entry") or {}).get("status", "open") in _ledger.OPEN_STATUSES, where)
                RUN("item_feedback.py", "--id", lid, "--kind", "still_open", "--source", WEB_SOURCE)
            else:
                continue
        except Exception as e:
            log.warning("web chat: the ledger write-back (%s %s) failed: %s", op, lid, e)
            done.append({"op": op, "id": lid, "ok": False})
            continue
        log.info("web chat: owner tap wrote back %s on ledger row %s: %s", op, lid,
                 res.get("action") or res.get("error") or res.get("_exit"))
        done.append({"op": op, "id": lid, "ok": bool(res.get("ok", res.get("_exit") == 0))})
    card = plan.get("card")
    ops = {op for op, _ in plan.get("ops") or []}
    # A card whose rows were all settled elsewhere loses its dead buttons too.
    word = ops.pop() if len(ops) == 1 and any(d["ok"] for d in done) else \
        "none" if not ops else ""
    if card and word and callable(CARD_STATUS):
        try:
            CARD_STATUS(card[0], card[1], CARD_DONE[word])
        except Exception as e:
            log.warning("web chat: the card a tap answered kept its buttons: %s", e)
    return done


def observe(event: str, ctx: dict, *, now: float, store=None, **info) -> None:
    """The engine's observer. A model answer becomes a label record; an
    owner tap becomes a label record (with what it writes back) and then
    the write-back itself."""
    if event == "states":
        _states_shadow(info.get("threads") or [])
        return
    if event == "wrote":
        _unhold(ctx)
        return
    if event == "code":
        _work_note("decision", ctx, **info)
        _shadow_codes([("kept_code", chat_key(ctx),
                        "linked" if (ctx.get("item") or {}).get("named") else "unlinked")])
        return
    if event == "model":
        if info.get("admitted"):
            _work_note("verdict", ctx, **info)
        _labels.record_model(ctx, answer=info.get("answer"), row=info.get("row"), now=now,
                             store=store, via=info.get("via"))
        return
    if event != "owner":
        return
    row, before = info.get("row") or {}, info.get("before") or {}
    try:
        plan = writeback_plan(ctx, str(row.get("state") or ""), now=now)
    except Exception as e:
        log.warning("web chat: the ledger write-back for an owner tap was not planned: %s", e)
        plan = {"action": "error", "ops": []}
    try:
        _labels.record_owner_tap(ctx, row=row, before=before, now=now, store=store,
                                 writeback=plan["action"])
    except Exception as e:
        log.warning("web chat: the owner tap was not recorded as a closure label: %s", e)
    done = run_writeback({**plan, "surface": "chat"})
    if str(row.get("state") or "") == "needs_you" and not plan.get("card") \
            and not plan.get("held") and not any(d["ok"] for d in done):
        # A Not done that held nothing: it needs him, as before.
        _shadow_codes([("not_done_unheld", chat_key(ctx), "linked" if ctx.get("ledger") else "unlinked")])


def _unhold(ctx: dict) -> None:
    """The owner wrote in a conversation whose item he put aside: his own
    work on it ends each held linked row's hold (`ledger.py unhold`), as
    Home's note does. Never raises."""
    try:
        for e in _entries([r.get("id") for r in ctx.get("ledger") or []])[:WRITEBACK_CAP]:
            if not _ledger.is_held(e):
                continue
            res = RUN("ledger.py", "unhold", "--id", e["id"], "--actor", WEB_SOURCE,
                      "--why", "the owner wrote in its conversation", "--surface", "chat")
            log.info("web chat: the hold on %s ended: %s", e["id"],
                     "ok" if res.get("ok") else res.get("error") or res.get("_exit"))
    except Exception as e:
        log.warning("web chat: a hold the owner worked on did not end: %s", e)


def enable(frontend) -> bool:
    """Turn the conversation states on for a web front end; False for a
    front end that has none."""
    on = getattr(frontend, "enable_thread_state", None)
    if not callable(on):
        return False
    states = on(ledger=ledger_rows, model=model_answer, hosted=hosted_answer, route=route,
                quiet=quiet_now, about=about, kept=kept_answer, work=work, stands=stands)
    if states is not None and hasattr(states, "observer"):
        states.observer = observe
    return True
