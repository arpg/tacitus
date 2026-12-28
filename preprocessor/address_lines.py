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
from collections import Counter
from email.utils import getaddresses, parseaddr

LINES = ("to", "cc", "bcc")
_LOCAL = string.ascii_letters + string.digits + "._%+-"
_DOMAIN = re.compile(r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_CLEAN = re.compile(r"[^\s<>(),;:@]+@[^\s<>(),;:@]+")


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
    """The addresses in `text` beside the `given` ones, each one time. What
    `find` sees of a given address (it knows no apostrophe) is no other one."""
    left = Counter(find(text))
    left.subtract(part for a in given for part in find(a))
    known = {a.lower() for a in given}
    out = {a.lower(): a for a, n in left.items() if n > 0 and a.lower() not in known}
    return list(out.values())


def people(value) -> list[tuple[str, str]]:
    """(name, address) for each person on a To, Cc or Bcc line, and
    ("", address) for each other address in the text."""
    text = str(value or "")
    if not text.strip():
        return []
    given = [(n, a) for n, a in getaddresses([text]) if a]
    return given + [("", a) for a in _more(text, [a for _n, a in given if _CLEAN.fullmatch(a)])]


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
