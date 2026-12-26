#!/usr/bin/env python3
"""Which words of a message the owner typed, the one test every proof reads.

A message the bot takes as the owner's starts a turn. Three kinds of text
reach it under his name, and only one of them is his typed words:

  typed  words he wrote, or read and could change before he sent them:
         the composer (a Home "Ask" or a welcome example fills it, his
         Send sends it), a note on a Home item, the name in the room
         dialog. All of the text is his.
  tap    words a tap sends with no chance to read them: the Claude
         button's ask, a status light's action, a Home step whose words
         Tacitus or a model wrote. None of the text is his. The turn
         still runs; it reads mail by the rule for a lane on its own,
         and no privacy rule, tier, rule raise, close or letter decision
         can be confirmed on its words.
  order  a TACITUS RETURN block pasted back from the Claude app: his
         instruction, because he sent it, in another model's words. The
         turn counts as one he started (he sent it), but the block's
         words are never his for a proof; the words he typed around it
         are.

typed_words(text, raw) gives (kind, the words he typed). The web app
marks a canned send (`tap` in the request); the server also knows every
canned text (TAP_TEXTS), so a send without the mark is still a tap. The
mark can only take proof away, never add it: a forged or missing mark
gains nothing. A server-side caller that wraps his words in its own
(Home's answer opens with the item's title) passes his words alone as
`typed`.

A return block is found by its marker line, TACITUS RETURN, or, with no
marker, by its shape: two or more of its fixed section lines (DECISIONS,
EDITS, TO-DOS, EMAILS, OPEN, or a `handoff:` line naming a .claude.md
file). The block runs from the marker (or the fence that opens it) to
the fence that closes it, or to the end of the message when no fence
closes it. With no marker the whole message is taken as the block, but
for text after a closing fence: the safe side when no line says where
the block starts.

A hand-off ask (is_handoff_ask) is any message that asks for a file for
the Claude app: the Claude button's words, or words that load the
hand-off skill (prompt_logic: its phrases, or a plain request for the file). Its turn reads mail as a lane on its own
whatever the owner's setting, since its file leaves the machine.
"""
from __future__ import annotations

import re

# The Claude button's ask (the web app's HANDOFF_ASK; a test keeps the two
# the same).
HANDOFF_ASK = "Make a Claude handoff file for this conversation."
# Every text a tap sends as the owner's message: the Claude button's, and
# the status light's actions (status_light.py, `say`). A test reads both
# sources and fails on a canned send missing here.
TAP_TEXTS = (HANDOFF_ASK, "version", "connect Google Drive", "connect Google Calendar",
             "connect Gmail", "connect Outlook", "connect Codex", "connect Claude")

RETURN_MARK = "TACITUS RETURN"
# The fixed lines of a return block (skills/claude-handoff.md), each alone
# on its line.
SECTIONS = ("DECISIONS", "EDITS", "TO-DOS", "EMAILS", "OPEN")
# This many fixed lines make an unmarked block.
SHAPE_LINES = 2
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_MARK = re.compile(r"^\s*(?:(?:`{3,}|~{3,})[a-z]*\s*)?" + re.escape(RETURN_MARK) + r"\s*:?\s*$", re.I)
_HANDOFF_LINE = re.compile(r"^\s*handoff\s*:\s*\S+\.claude\.md\s*$", re.I)
# Words that ask for something to go in (the include exception).
_INCLUDE = re.compile(r"\b(?:include|including|put|add)\b", re.I)


def _norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


_TAPS = frozenset(_norm(t) for t in TAP_TEXTS)


def is_tap_text(text) -> bool:
    """True when `text` is one of the canned texts a tap sends."""
    return _norm(text) in _TAPS


def _section_line(line: str) -> bool:
    s = line.strip().rstrip(":").strip()
    return s.upper() in SECTIONS and s == s.upper() or bool(_HANDOFF_LINE.match(line))


def _block_end(lines: list[str], start: int, fenced: bool) -> int:
    """The index of the block's last line: the fence that closes it, else
    the message's last line."""
    if fenced:
        for i in range(start + 1, len(lines)):
            if _FENCE.match(lines[i]):
                return i
    return len(lines) - 1


def split_order(text) -> tuple[str, str] | None:
    """(the words around the block, the block) when `text` carries a pasted
    return block, else None. Every block in the message is taken out."""
    lines = str(text or "").splitlines()
    around: list[str] = []
    blocks: list[str] = []
    found = False
    i = 0
    while i < len(lines):
        if _MARK.match(lines[i]):
            fenced = bool(_FENCE.match(lines[i]))
            start = i
            if not fenced and around and _FENCE.match(around[-1]):
                around.pop()            # the fence just before the marker opens the block
                fenced = True
            end = _block_end(lines, i, fenced)
            blocks.append("\n".join(lines[start:end + 1]))
            found = True
            i = end + 1
            continue
        around.append(lines[i])
        i += 1
    if not found:
        if sum(1 for ln in lines if _section_line(ln)) < SHAPE_LINES:
            return None
        # No marker: everything up to a fence that closes the block is the
        # block's (where it starts cannot be told).
        first = next(i for i, ln in enumerate(lines) if _section_line(ln))
        opened = next((i for i in range(first - 1, -1, -1) if _FENCE.match(lines[i])), None)
        end = _block_end(lines, opened, True) if opened is not None else len(lines) - 1
        if end < first:
            end = len(lines) - 1
        return "\n".join(lines[end + 1:]).strip(), "\n".join(lines[:end + 1])
    return "\n".join(around).strip(), "\n\n".join(blocks)


def is_order(text) -> bool:
    return split_order(text) is not None


def typed_words(text, raw: dict | None = None) -> tuple[str, str]:
    """(kind, the words he typed) for a message the bot takes as the owner's:
    kind "typed" (all of `text`), "tap" (none) or "order" (the words around
    the pasted block). `raw` is the frontend's record of the message: `tap`
    True for a canned send the web app marks, `typed` for the words a
    server-side caller says he typed inside its own text."""
    raw = raw if isinstance(raw, dict) else {}
    text = str(text or "")
    if raw.get("tap") is True or is_tap_text(text):
        return "tap", ""
    base = str(raw["typed"]) if isinstance(raw.get("typed"), str) else text
    if raw.get("typed") is not None and not base.strip():
        return "tap", ""
    got = split_order(base)
    if got is not None:
        return "order", got[0]
    return "typed", base


def his_part(text) -> str:
    """The words of `text` that can be his for a proof, read from the text
    alone (a message in a conversation's history): none of a canned text,
    none of a pasted block. owner_staged.typed_of adds what the bot kept
    for a message it took (a Home answer's own words, a Home step)."""
    return typed_words(text)[1]


def _handoff_phrases() -> tuple[str, ...]:
    try:
        try:
            from . import prompt_logic as _pl
        except ImportError:
            import prompt_logic as _pl
        for name, phrases in _pl.SKILL_SIGNALS:
            if name == "claude-handoff":
                return tuple(p for p in phrases if p != RETURN_MARK.lower())
    except Exception:
        pass
    return ("claude handoff", "handoff file", "handoff doc", "hand off to claude")


def _asks_for_file(text) -> bool:
    try:
        try:
            from . import prompt_logic as _pl
        except ImportError:
            import prompt_logic as _pl
        return _pl.asks_for_claude_file(text)
    except Exception:
        return False


def is_handoff_ask(text) -> bool:
    """True when the message asks for a file for the Claude app (the Claude
    button's words, or words that load the hand-off skill), not when it
    carries a return block."""
    if is_tap_text(text) and _norm(text) == _norm(HANDOFF_ASK):
        return True
    if is_order(text):
        return False
    low = _norm(text)
    return any(p in low for p in _handoff_phrases()) or _asks_for_file(text)


def asks_to_include(words) -> bool:
    """True when his words ask for something to go in (include, put, add):
    with an item they name, the hand-off's include exception."""
    return bool(_INCLUDE.search(str(words or "")))


if __name__ == "__main__":
    print(__doc__)
