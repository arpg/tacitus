"""Find or ask: how the words the owner types pick rows (docs/webchat.md,
Find or ask). One rule for every kind of row the bot ranks (a to-do, a
person, a conversation): each word typed must be found in the row, and a
row scores higher the better the words fit.

A word fits a word of the row's title when the title's word starts with
it, holds it, or is one typing error away from it (one letter wrong,
missing, added, or two swapped); a fit in the row's detail counts for
less. Case and accents do not matter. The app ranks the places it names
itself by the same rule (app.js, fits).

A state word ("open", "waiting", "closed", "done", "archived") at the
start or the end of what was typed is a filter, not a word to find: only
rows in that state are kept."""
from __future__ import annotations

import re
import unicodedata

_WORD = re.compile(r"[^\W_]+")

# What a state word at either end of the query keeps.
STATES = {"open": "open", "waiting": "waiting", "closed": "closed", "done": "closed", "archived": "archived"}

# A typing error is forgiven in a word of this many letters or more.
NEAR_MIN = 4


def fold(text) -> str:
    """Lower case, accents off."""
    flat = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in flat if not unicodedata.combining(c)).lower()


def words(text) -> list[str]:
    """The letters-and-digits words of `text`, folded."""
    return _WORD.findall(fold(text))


def parse(query: str) -> tuple[list[str], list[str]]:
    """(the words to find, the states to keep). A state word counts as a
    filter only at the start or the end of the query."""
    terms = words(query)
    states: list[str] = []
    while terms and terms[0] in STATES:
        states.append(STATES[terms.pop(0)])
    while terms and terms[-1] in STATES:
        states.append(STATES[terms.pop()])
    return terms, list(dict.fromkeys(states))


def near(a: str, b: str) -> bool:
    """True when `a` and `b` differ by one typing error at most."""
    if abs(len(a) - len(b)) > 1:
        return False
    i = j = miss = 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i, j = i + 1, j + 1
            continue
        miss += 1
        if miss > 1:
            return False
        if a[i + 1:i + 2] == b[j:j + 1] and a[i:i + 1] == b[j + 1:j + 2]:
            i, j = i + 2, j + 2
        elif len(a) > len(b):
            i += 1
        elif len(a) < len(b):
            j += 1
        else:
            i, j = i + 1, j + 1
    return miss + (len(a) - i) + (len(b) - j) <= 1


def fit(term: str, word: str) -> int:
    """How well `term` fits one word of a row: 4 the same word, 3 its
    start, 2 inside it, 1 a typing error away from its start, 0 no fit."""
    if word == term:
        return 4
    if word.startswith(term):
        return 3
    if len(term) >= 3 and term in word:
        return 2
    if len(term) >= NEAR_MIN and any(near(term, word[:n]) for n in (len(term) - 1, len(term), len(term) + 1)
                                     if 0 < n <= len(word) + 1):
        return 1
    return 0


def score(terms: list[str], title, detail="") -> float:
    """0 when a term fits nothing in the row; else higher for a better
    fit, a title fit worth twice a detail fit."""
    head, tail = words(title), words(detail)
    total = 0.0
    for t in terms:
        best = max([2 * fit(t, w) for w in head] + [fit(t, w) for w in tail] + [0])
        if not best:
            return 0.0
        total += best
    return total / max(len(terms), 1)


def rank(terms: list[str], states: list[str], rows: list[dict], limit: int) -> dict:
    """{"rows": the best `limit` of `rows`, "n": how many fit}. A row is
    {"title", "detail"?, "state"?, "at"?, ...}; with `states`, only a row in
    one of them. Best fit first, then the higher `rank`, then the newest
    (`at`). With no terms every row in the states fits."""
    kept = [r for r in rows if not states or r.get("state") in states]
    if terms:
        scored = [(score(terms, r.get("title"), r.get("detail")), r) for r in kept]
        scored = [(s, r) for s, r in scored if s > 0]
    else:
        scored = [(0.0, r) for r in kept] if states else []
    scored.sort(key=lambda sr: (-sr[0], -(sr[1].get("rank") or 0), -(sr[1].get("at") or 0)))
    return {"rows": [r for _, r in scored[:limit]], "n": len(scored)}
