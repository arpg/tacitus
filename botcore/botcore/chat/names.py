"""The names a person meets in the chat: the product's (the app's title,
its Home Screen name, a notice's title) and the assistant's (the label on
its messages, "Ask <assistant>", "<assistant> replied").

The bot built on botcore says where they come from with `use(source)`:
`source()` returns a mapping with `product`, `assistant` and `engine`. It
is asked at each call, so a source that keeps its own answer costs
nothing. Without a source, or for a value it gives that fails the check,
the name is ENGINE.

Each name reaches the app's page (as text), a push notification and chat
text, so each one is checked here too: 1 to 24 characters of letters,
digits, space, hyphen, apostrophe or period, starting with a letter.
"""
from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable, Mapping

log = logging.getLogger(__name__)

ENGINE = "Tacitus"
NAME_MAX = 24
_MARKS = frozenset("0123456789 -'.")
_source: list[Callable[[], Mapping]] = []


def use(source: Callable[[], Mapping] | None) -> None:
    """Take the names from `source()` from now on; None goes back to ENGINE."""
    _source[:] = [source] if source is not None else []


def valid(value) -> str | None:
    """`value` as a name (NFC), or None when it fails the check."""
    if not isinstance(value, str):
        return None
    v = unicodedata.normalize("NFC", value)
    if not 1 <= len(v) <= NAME_MAX or not v[0].isalpha():
        return None
    return v if all(c.isalpha() or c in _MARKS for c in v) else None


def current() -> dict[str, str]:
    """{product, assistant, engine}: the source's names, ENGINE for each one
    it does not give or gives wrong."""
    got: Mapping = {}
    if _source:
        try:
            got = _source[0]() or {}
        except Exception as e:  # a name is always there to show
            log.warning("chat names: the source failed (%s); %s is used", e, ENGINE)
            got = {}
    return {k: valid(got.get(k)) or ENGINE for k in ("product", "assistant", "engine")}


def product() -> str:
    return current()["product"]


def assistant() -> str:
    return current()["assistant"]


def engine() -> str:
    return current()["engine"]


def powered_by() -> str:
    """"Powered by <engine>", or "" when the product goes by the engine's name."""
    n = current()
    return "" if n["product"] == n["engine"] else f"Powered by {n['engine']}"
