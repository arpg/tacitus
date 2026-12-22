"""What the web chat's store keeps of the owner's own words.

A host may leave part of what the owner types out of every copy the store
keeps, from the first write on. The EA leaves out the code of a pasted
sign-in address (preprocessor/signin_addresses.py): with the verifier of
the link it came from, the code is worth a sign-in, so no reader of the
store (the conversation-state judge that hands threads to a model, the
search, an export) may see it, not even in the moment before the bot
answers the message.

The message the bot is handed keeps the words as typed, so the bot can act
on them; the store's row, its search index, its event log and the edit
history get `keep(text)`. `use(fn)` installs the host's filter once at
startup: a function from text to text. Without one, every word is kept.

A filter that fails keeps nothing of that text: the store gets
PLACEHOLDER and the log the error's kind, never the text. The write goes
on, so a message already handed on (shadow mode hands it to the primary
before it is stored) is not refused and sent again by the browser's
retry.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

log = logging.getLogger(__name__)

PLACEHOLDER = "[this message was not kept: the check of its words failed]"

_filter: list[Callable[[str], str]] = []


def use(fn: Callable[[str], str] | None) -> None:
    """Keep `fn(text)` of the owner's words from now on; None keeps them all."""
    _filter[:] = [fn] if fn is not None else []


def keep(text: str) -> str:
    """What the store keeps of `text`, words the owner wrote."""
    if not text or not _filter:
        return text
    try:
        out = _filter[0](text)
    except Exception as e:  # noqa: BLE001 - fail closed, whatever the filter raised
        log.error("web chat: the filter for the owner's words failed (%s); a placeholder is kept",
                  type(e).__name__)
        return PLACEHOLDER
    if not isinstance(out, str):
        log.error("web chat: the filter for the owner's words returned %s; a placeholder is kept",
                  type(out).__name__)
        return PLACEHOLDER
    return out
