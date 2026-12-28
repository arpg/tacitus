#!/usr/bin/env python3
"""The people an address line of a message names (From, To, Cc, Bcc).

The keep rules (mail_privacy.py, privacy_rules.py) count everyone on a
message, so a reader that holds a line as text must miss nobody on it.
These functions give each address that stands in the text, however the line
is written. Standard library only.
"""

from __future__ import annotations

import re
import string
from email.utils import getaddresses, parseaddr

LINES = ("to", "cc", "bcc")
_LOCAL = string.ascii_letters + string.digits + "._%+-"
_DOMAIN = re.compile(r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CLEAN = re.compile(r"[^\s<>(),;:@]+@[^\s<>(),;:@]+")
_WORDS = re.compile(r"[\s<>(),;:]+")


def _spans(text: str):
    pos, at = 0, text.find("@")
    while at >= 0:
        local = text[pos:at]
        start = pos + len(local.rstrip(_LOCAL))
        m = _DOMAIN.match(text, at + 1) if start < at else None
        if m:
            yield start, m.end()
        pos = m.end() if m else at + 1
        at = text.find("@", pos)


def find(text: str) -> list[str]:
    """Each mail address in `text`, read outward from each @ sign, so the
    time is in proportion to the text whatever a sender wrote."""
    return [text[a:b] for a, b in _spans(text)]


def _more(text: str, given: list[str]) -> list[str]:
    """The addresses in `text` beside the `given` ones, each one time. A
    given address is read as a whole word first: `find` sees only a part of
    one with an apostrophe or an & in it."""
    known = {a.lower() for a in given}
    words = (w.strip("'\"") for w in _WORDS.split(text) if "@" in w)
    out = {a.lower(): a for w in words if w.lower() not in known for a in find(w)}
    return [a for low, a in out.items() if low not in known]


def named(value) -> list[tuple[str, str]]:
    """(name, address) for each person a To, Cc or Bcc line is addressed to
    in its standard form. An address in a name is not one of them."""
    return [(n, a) for n, a in getaddresses([str(value or "")]) if a]


def beside(value) -> list[tuple[str, str]]:
    """("", address) for each other address in the text of the line."""
    return [("", a) for a in _more(str(value or ""), [a for _n, a in named(value) if _CLEAN.fullmatch(a)])]


def people(value) -> list[tuple[str, str]]:
    """Everyone on a To, Cc or Bcc line: `named`, then `beside`."""
    return named(value) + beside(value)


def sender(value, shown: str = "") -> tuple[str, str, list[str]]:
    """(name, address, others) of a From line. `others` are the addresses
    the line, or the name a reader shows for it (`shown`), holds beside the
    sender's. In a line of no standard form the sender is the last address."""
    text = str(value or "")
    name, addr = parseaddr(text)
    if not _CLEAN.fullmatch(addr):
        spans = list(_spans(text))
        if spans:
            start, end = spans[-1]
            name, addr = text[:start].strip(' \t"<('), text[start:end]
    return name, addr, _more(f"{text} {shown}", [addr] if addr else [])


def joined(headers, name: str) -> str:
    """The value of an address line, from a list of {"name", "value"}
    headers: all its values where a message repeats the line."""
    values = [str(h.get("value") or "").strip() for h in headers or []
              if str(h.get("name") or "").lower() == name]
    return ", ".join(v for v in values if v)
