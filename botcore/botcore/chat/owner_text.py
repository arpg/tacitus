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
startup: a function from text to text that does not raise. Without one,
every word is kept.
"""
from __future__ import annotations

from collections.abc import Callable

_filter: list[Callable[[str], str]] = []


def use(fn: Callable[[str], str] | None) -> None:
    """Keep `fn(text)` of the owner's words from now on; None keeps them all."""
    _filter[:] = [fn] if fn is not None else []


def keep(text: str) -> str:
    """What the store keeps of `text`, words the owner wrote."""
    if not text or not _filter:
        return text
    return _filter[0](text)
