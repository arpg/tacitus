#!/usr/bin/env python3
"""What a file for the Claude app may hold, decided by code (the bot).

The Claude button (or a typed ask for a hand-off) runs one turn that
writes `<name>.claude.md` (skills/claude-handoff.md). The file leaves the
machine: the owner shares it into the Claude app. The model writes its
prose, so code cannot rewrite it; code decides what the turn may read and
what the copy the bot attaches says about it:

  * The turn reads mail by the owner-private `handoff_reads` setting
    (remote_llm.py), never by `chat_reads` and never by how the ask came
    (a tap or typed words): `full` reads any mail at full (item_context
    gives the run a proof at full); `off`, the default, reads each kept
    message at its keep level for a hosted reader on its own (no proof).
    With `off` the turn also runs in a fresh side session, so nothing an
    earlier turn of the conversation read at a higher level is in its
    context.
  * The bot attaches a .claude.md file only from such a turn (the bot's
    hand-off registry); any other turn's .claude.md stays a path.
  * The attached copy starts with code's header: one line on what the
    file holds, and with `off` each kept item of the conversation and of
    the turn's mail reads at the level the file has it.
  * The include exception (`off`): an item his own typed words in the ask
    name (its sender's name, address or domain) and ask to include
    ("include", "put", "add") goes in, appended by code at the level his
    `chat_reads` gives a turn he started (item_context.typed_turn), and
    the header says so. A tap or a pasted block names nothing.
  * The work record keeps, per file, the setting and each item with its
    keep level and the level the file has it (a `claude_file` decision
    with the run id), so an export can tell what left the machine.

What it does not guarantee: the conversation's own messages go to the
turn as history, as they go to every turn of that conversation, so a
reply in it that quoted kept mail (a turn he typed with `chat_reads` at
full) can reach the file. The file's own prose is the model's: the
header states what code gave the turn, not what the model chose to write.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

RECORD_RULE = "claude_file"
RELEASES_TAIL_BYTES = 1024 * 1024
ITEMS_MAX = 20
INCLUDED_MAX = 3
# The views a file has an item at, in plain words for its header.
_VIEW_WORDS = {
    "fixed line": "kept on this machine; not in this file",
    "facts": "only who sent it, when and its subject are in this file",
    "summary": "only a summary is in this file, not its text",
}
_TOOL_LINE = re.compile(r"^(?:Conversation id|Message id|Source message id)\b|ledger\.py|mail_actions\.py", re.I)
_HEAD = re.compile(r"^Ledger item \S+: ")


def _ic():
    import item_context
    return item_context


def setting() -> str:
    """`handoff_reads`: "full" or "off" (the default, and on any error)."""
    try:
        import remote_llm
        return "full" if remote_llm.config().get("handoff_reads") == "full" else "off"
    except Exception:
        return "off"


# ── which items the file is about ────────────────────────────────────

def _thread_items(channel: str, thread: str) -> list[str]:
    """The items whose one conversation is this chat thread (item_threads)."""
    try:
        import item_threads
        got = item_threads.threads()
    except Exception:
        return []
    out = []
    for key, rec in got.items():
        if isinstance(rec, dict) and str(rec.get("channel")) == str(channel) \
                and str(rec.get("thread")) == str(thread):
            out.append(key if key.partition(":")[0] in ("row", "case", "conv") and ":" in key else f"conv:{key}")
    return out


def _run_threads(run_id: str) -> list[str]:
    """The kept threads the run's mediated mail reads touched (the release
    log's `flagged_threads` for the run)."""
    if not run_id:
        return []
    try:
        import mail_privacy
        import remote_llm
        p = remote_llm.store_dir() / mail_privacy.RELEASES
        with open(p, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - RELEASES_TAIL_BYTES))
            raw = f.read().decode("utf-8", "replace")
    except Exception:
        return []
    out: list[str] = []
    for ln in raw.splitlines():
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if isinstance(rec, dict) and rec.get("run_id") == run_id:
            out += [f"conv:{c}" for c in rec.get("flagged_threads") or [] if c]
    return out


def candidates(channel: str, thread: str, run_id: str) -> list[str]:
    """The item keys a hand-off file is about, each once: the items of its
    conversation, then the kept threads its turn read."""
    out: list[str] = []
    for k in _thread_items(channel, thread) + _run_threads(run_id):
        if k not in out:
            out.append(k)
    return out[:ITEMS_MAX]


# ── each item's level in the file ────────────────────────────────────

def _subject_words(ctx) -> list[str]:
    """The words his ask must hold to name the item: its sender's address,
    the name parts of the address and of the sender's name, its domain."""
    import owner_staged
    frm = str((ctx.parts.get("people").data or {}).get("from") or "") if ctx.parts.get("people") else ""
    m = re.search(r"<([^>]+)>", frm)
    addr = (m.group(1) if m else "").strip().lower()
    name = frm[:m.start()] if m else frm
    words = owner_staged._matcher_words({"match": "person", "value": addr}) if addr else []
    words += [t for t in re.findall(r"[a-z]+", name.lower()) if len(t) >= 3]
    if "@" in addr:
        dom = addr.partition("@")[2]
        first = dom.split(".")[0]
        words += [dom] + ([first] if len(first) >= 3 else [])
    return [w for w in dict.fromkeys(words) if w]


def _shown(ctx, view: str) -> dict:
    """What the header may show of an item at `view`: its day always, its
    sender's name and subject from facts up, never an address."""
    thread = (ctx.parts.get("thread").data or {}) if ctx.parts.get("thread") else {}
    people = (ctx.parts.get("people").data or {}) if ctx.parts.get("people") else {}
    day = str(thread.get("latest") or "")[:10]
    if view == "fixed line":
        return {"day": day}
    who = re.sub(r"\s*<[^>]*>", "", str(people.get("from") or "")).strip()
    return {"day": day, "who": who, "subject": " ".join(str(thread.get("subject") or "").split())}


def entries(keys, *, mode: str, words: str = "", proof=None) -> list[dict]:
    """Each item of the file: {"key", "keep" (its keep level), "view" (the
    level the file has it at), "included" (his typed words put it in),
    "shown" (what the header may say of it)}. Items code cannot read are
    left out of the list."""
    import owner_staged
    import owner_words
    ic = _ic()
    asks = bool(words) and owner_words.asks_to_include(words)
    out = []
    for key in keys:
        try:
            ctx = ic.for_item(key, purpose="claude_file", reader="hosted", turn=None)
        except Exception:
            continue
        level = ctx.level
        if mode == "full":
            view, included = "full", False
        else:
            lane = ic.reads(level, "hosted", "claude_file", turn=None)
            view = _view_of(lane)
            included = False
            if (asks and proof is not None and lane != "full"
                    and owner_staged.names_subject(_subject_words(ctx), words)):
                view, included = _view_of(ic.reads(level, "hosted", "claude_file", turn=proof)), True
        out.append({"key": key, "keep": level, "view": view, "included": included,
                    "shown": _shown(ctx, "full" if included else view)})
    named = [e for e in out if e["included"]]
    if len(named) > INCLUDED_MAX:
        # His words name too many to be one ask: none goes in on them.
        for e in named:
            e["included"] = False
            e["view"] = _view_of(ic.reads(e["keep"], "hosted", "claude_file", turn=None))
    return out


def _view_of(read: str) -> str:
    return {"local": "fixed line", "facts": "facts", "summary": "summary"}.get(read, "full")


# ── the copy the bot attaches ────────────────────────────────────────

def _item_line(e: dict) -> str:
    s = e.get("shown") or {}
    who, day, subject = s.get("who") or "", s.get("day") or "", s.get("subject") or ""
    head = "A message" + (f" from {who}" if who else "") + (f" on {day}" if day else "")
    about = f' about "{subject}"' if subject and e["view"] != "fixed line" else ""
    return f"{head}{about}: {_VIEW_WORDS.get(e['view'], 'in full')}."


def header(items: list[dict], mode: str) -> str:
    """Code's lines at the top of the file, as a Markdown quote."""
    if mode == "full":
        return "> From Tacitus: by the owner's setting, this file may include mail kept on this machine.\n"
    out = [e for e in items if e["view"] != "full" and not e["included"]]
    inc = [e for e in items if e["included"]]
    if not out and not inc:
        return "> From Tacitus: no mail kept on this machine is in this file.\n"
    lines = ["> From Tacitus: mail kept on this machine is in this file only as its keep level allows."]
    lines += [f"> - {_item_line(e)}" for e in out]
    if inc:
        lines.append(f"> - The owner asked to include {len(inc)} kept message"
                     f"{'' if len(inc) == 1 else 's'}: at the end of this file.")
    return "\n".join(lines) + "\n"


def appendix(items: list[dict], proof) -> str:
    """The items his typed words put in: each item's block at the level his
    proof gives (item_context.block), without ids or tool lines."""
    inc = [e for e in items if e["included"]]
    if not inc or proof is None:
        return ""
    ic = _ic()
    parts = ["", "## Kept mail the owner asked to include", ""]
    for e in inc:
        try:
            text, _ctx = ic.block(e["key"], purpose="claude_file", turn=proof)
        except Exception:
            continue
        lines = [_HEAD.sub("", ln) for ln in text.splitlines() if not _TOOL_LINE.search(ln)]
        parts += lines + [""]
    return "\n".join(parts)


def stamp(data: bytes, items: list[dict], mode: str, proof=None) -> bytes:
    """The bytes the bot attaches: code's header, the model's file, and
    what his typed words put in."""
    body = data.decode("utf-8", "replace")
    return (header(items, mode) + "\n" + body.rstrip("\n") + "\n" + appendix(items, proof)).encode("utf-8")


def record(run_id: str, name: str, items: list[dict], mode: str, *, typed: bool) -> str:
    """The work record's line for one file: the setting and each item with
    its keep level and the level the file has it."""
    try:
        import item_work
        return item_work.decision(
            RECORD_RULE, run_id=run_id,
            inputs={"handoff_reads": mode, "typed": bool(typed), "file": str(name)[:120]},
            items=[item_work.item(key=e["key"], conv=e["key"][5:] if e["key"].startswith("conv:") else "",
                                  keep=e["keep"], view=e["view"], included=e["included"] or None)
                   for e in items])
    except Exception:
        return ""


def build(data: bytes, *, name: str, channel: str, thread: str, run_id: str, mode: str,
          words: str = "", proof=None) -> bytes:
    """The attached copy of one hand-off file, recorded in the work record."""
    items = entries(candidates(channel, thread, run_id), mode=mode, words=words, proof=proof)
    record(run_id, name, items, mode, typed=bool(words))
    return stamp(data, items, mode, proof)


if __name__ == "__main__":
    print(__doc__)
