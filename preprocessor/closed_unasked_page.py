"""The web app's Settings page "Closed without asking"
(`/api/settings/closed`): what Tacitus took off the owner's list without a
card, and when each kind of evidence may do that.

Two parts, one page:

  closes   every close made without a card in the last DAYS days
           (closure.unasked_closes, the list `ledger.py unasked` prints),
           the ones that still stand first: the item by the title Home
           gives it (a kept item by its fixed name, never its text), when,
           by which evidence in plain words, whether it still stands, and
           Not done on each that does.
  signals  each kind of evidence with a record, a hand or a close in the
           list: what the owner set for it (ask, quiet, or auto: his record
           decides), what it does now on each kind of item, and what it
           still needs before it closes without asking
           (closure_policy.progress).

The bot's process serves it, which is the owner's. GET reads the ledger
and the owner's policy file (closure_policy.load in an owner process:
never the resident's copy). POST makes one change:

  {"undo": "<row id>"}                    Not done on a close that stands:
                                          Home's own reopen (the hook the
                                          bot wires, close_cards._home_reopen),
                                          which opens the row through the
                                          ledger, vetoes the signal for it
                                          and lets the hill climb move the
                                          signal.
  {"signal": "<signal>", "hand": "..."}   closure_policy.set_hand: quiet,
                                          ask or auto.

A save runs only in an owner process and only from the owner's own web
chat: the front end's settings route needs the owner's sign-in and the
app's own origin and refuses a relayed request, and this page refuses a
process that is not the owner's before it reads the body. Nothing here
reads a staged file or any other request from the resident's space, so
no model turn and no tool of the assistant's can set a signal to quiet.
What the page says is in plain words (tests/plain_words.py).
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from typing import Any

try:
    import brand as _brand
    import closure as _closure
    import closure_policy as _cp
    import ledger as _ledger
except ModuleNotFoundError:  # imported as preprocessor.closed_unasked_page
    from preprocessor import brand as _brand
    from preprocessor import closure as _closure
    from preprocessor import closure_policy as _cp
    from preprocessor import ledger as _ledger

log = logging.getLogger("chat.web")

DAYS = 30
# The closes one answer holds; `more` counts the older ones past it.
MAX_CLOSES = 300
# The kinds of evidence one answer holds, the named ones first.
MAX_KINDS = 40
# The most of an unnamed signal's own name the page repeats.
NAME_CHARS = 40
AUTO = "auto"
HANDS = (_cp.HAND_ASK, _cp.QUIET, AUTO)

# Each kind of evidence in a person's words. A signal with no name here
# has the shape of a signal's name or reads "Other evidence" alone; with
# the shape it reads as the start of its own name, the marks taken out
# (name()). The ledger's events give the page its signals, and the
# assistant's account can write those, so no text of theirs reaches the
# page whole.
NAMES = {
    "llm:reconcile-elsewhere": "You answered it in another conversation",
    "llm:reconcile-no-ask": "The new mail asks nothing of you",
    "llm:whose-move": "The next step is someone else's",
    "quiet_week": "Nothing new came for a week",
    "llm:reconcile": "The nightly check of your list found it finished",
    "llm:reconcile-lapsed": "The nightly check found its date had passed",
    "llm:reconcile-duplicate": "It repeats another item",
    "llm:housekeeping": "An old item nothing has touched",
    "llm:open-claims-audit": "A check of what you said you would do found it finished",
    "llm:mail-tick": "New mail shows it is finished",
    "user_replied_outlook": "You replied from Outlook",
    "user_replied_gmail": "You replied from Gmail",
    "replied_to_new_ask": "You answered the new message",
    "user_archived": "You moved its mail out of your inbox",
    "replied_and_archived": "You replied and moved its mail out of your inbox",
    "replied_with_document": "You replied with a file",
    "reply_in_thread": "You wrote in its conversation",
    "user_wrote_in_thread": "You wrote to the people in its conversation",
    "handled_in_thread": "Your message in its conversation covers it",
    "inbound_ack:submission-ack": "A confirmation of your submission arrived",
    "meeting_response_sent": "You answered the invitation",
    "lapsed": "Its date passed",
    "calendar_event_match": "A matching meeting is on your calendar",
    "confirmation_email": "A confirmation arrived",
}
# What became of a close (closure.unasked_closes' `now`), in words.
STANDS = {"closed": "Still closed", "reopened": "You opened it again",
          "new mail": "New mail opened it again", "open": "Open again"}
# A close the item says was your doing that your own record does not hold.
UNRECORDED = "Marked as done by you, with no record that you did"
NOT_OWNER = "Not saved: only the part of {product} that runs as you changes this."
CHANGED = "It changed since you opened this page. Nothing was done."


def name(signal: str) -> str:
    """A signal (or policy key) in the owner's words."""
    base = _cp.base_signal(signal)
    known = NAMES.get(base)
    if known:
        return known
    if not _cp._SIGNAL_RE.fullmatch(base):
        return "Other evidence"
    words = " ".join(base.replace("llm:", "").replace(":", " ").replace("_", " ").replace("-", " ").split())
    words = words[:NAME_CHARS].strip()
    return f"Other evidence ({words})" if words else "Other evidence"


def listed(base: str, data: dict) -> bool:
    """Whether the page gives this signal a row and a choice: one it has a
    name for, one the owner's processes make, one that starts out closing
    without asking, or one the owner's own file holds a hand or a state
    for. A signal that only the ledger's events name gets neither: the
    assistant's account can write those."""
    if not _cp.in_loop(base):
        return False
    if (base in NAMES or base in _cp.LLM_LOOP or base in _cp.WATCHED or base in _cp.SEEDED
            or base in _cp.SEEDED_RENEWED or base in (data.get("hand") or {})):
        return True
    return any(_cp.base_signal(k) == base and isinstance(rec, dict) and rec.get("state")
               for k, rec in (data.get("signals") or {}).items())


def _kind(key: str) -> str:
    """The kind of item a policy key is about, in words; "" for the plain key."""
    s, parts = str(key or ""), []
    again = s.endswith(_cp.RENEWED_SUFFIX)
    if again:
        s = s[:-len(_cp.RENEWED_SUFFIX)]
    if s.endswith("+" + _ledger.ORIGIN_MAIL_WORK):
        parts.append("on mail that asks for work")
    elif s.endswith("+" + _ledger.ORIGIN_WORK):
        parts.append(f"on items {_brand.assistant()} tracks for you")
    if again:
        parts.append("after a new message opened the item again")
    return ", ".join(parts)


def _key_line(k: dict, hand: str, does: str, single: bool) -> str:
    """One policy key's line: what it does now and what it still needs."""
    kind = _kind(k["key"]) or "on other mail"
    head = "" if single and kind == "on other mail" else kind[0].upper() + kind[1:] + ": "
    have = (f"You agreed with {k['confirmed']} of its last {k['decisions']}" if k["decisions"]
            else "You have answered none yet")
    if does == _cp.PROMOTED and hand == _cp.QUIET:
        return (f"{head}Closes without asking now, on every item: its record earned that before "
                f"you chose Close quietly. {have}.")
    if does in _cp.AT_ONCE:
        return f"{head}Closes without asking now. {have}."
    if hand == _cp.HAND_ASK:
        return f"{head}Asks you first, because you set it. {have}."
    if does == _cp.DEMOTED and hand == _cp.QUIET:
        return (f"{head}Asks you first, because you opened one of its closes again. "
                "Close quietly waits until your answers agree with it again.")
    if does == _cp.DEMOTED:
        return (f"{head}Asks you first, because you opened one of its closes again. "
                "It closes by itself again when your answers agree with it.")
    if k["needs"] == 0:
        return f"{head}Asks you first. {have}. That is enough: it starts to close without asking tonight."
    if k["needs"] is None:
        return f"{head}Asks you first. {have}. Too many were Not done for it to close without asking soon."
    n = k["needs"]
    when = (f", about {k['weeks']} week{'s' if k['weeks'] != 1 else ''} at the rate you answer"
            if k["weeks"] else "")
    return (f"{head}Asks you first. {have}. It needs {n} more Done answer{'s' if n != 1 else ''} "
            f"in a row before it closes without asking{when}.")


def _home():
    try:
        import home_screen
    except ModuleNotFoundError:
        from preprocessor import home_screen
    return home_screen


def _mark_keep(rows: list[dict]) -> None:
    """Write each row's `keep_level` as Home does (home_screen.mark_keep):
    one shared check; when it cannot run, every row from mail reads `local`."""
    if not rows:
        return
    kg = _home()._keep()
    try:
        found = kg.levels(rows, key=lambda i: str(id(i)))
        for row in rows:
            row["keep_level"] = found.get(str(id(row)), "local")
    except Exception as e:
        log.warning("closed without asking: the keep check could not run; mail items read local: %s", e)
        from_mail = _home()._from_mail
        for row in rows:
            if from_mail(row):
                row["keep_level"] = "local"


def _title(row: dict | None) -> str:
    """A row as Home's Done list names it: a kept item by its fixed name."""
    hs = _home()
    row = row or {}
    if hs.is_kept(row.get("keep_level")):
        return hs.kept_name()
    return hs._plain(row.get("description"), 120) or "An item"


def _order(found: list[dict]) -> list[dict]:
    """The closes that stand first, each newest first."""
    hs = _home()
    return sorted(found, key=lambda r: (r["now"] != "closed", -(hs._ts(r["at"]) or 0)))


def _found(conn, now) -> list[dict]:
    return _order(_closure.unasked_closes(conn, since=_cp._iso(now - timedelta(days=DAYS))))


def _stands(lid: str) -> bool:
    """Whether `lid` has a close made without a card that still stands: the
    events alone, with no row, keep check or decision read."""
    path = _cp.ledger_path()
    if not path.exists():
        return False
    conn = _ledger.guarded_connect(path, read_only=True)
    try:
        return any(r["id"] == lid and r["now"] == "closed" for r in _found(conn, _cp._now_dt()))
    finally:
        conn.close()


def _read(now=None) -> tuple[list[dict], dict, list]:
    """(the closes made without a card in the last DAYS days in the page's
    order, {id: row} for the MAX_CLOSES the page shows, the decisions of
    the lookback) from the ledger. Only the rows shown are read and put
    through the keep check."""
    now = now or _cp._now_dt()
    path = _cp.ledger_path()
    if not path.exists():
        return [], {}, []
    conn = _ledger.guarded_connect(path, read_only=True)
    try:
        found = _found(conn, now)
        ids = sorted({r["id"] for r in found[:MAX_CLOSES]})
        rows: dict = {}
        conn.row_factory = sqlite3.Row
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for r in conn.execute(f"SELECT * FROM ledger WHERE id IN ({','.join('?' * len(chunk))})", chunk):
                rows[str(r["id"])] = dict(r)
        ds = _cp.decisions(conn, since=_cp._iso(now - timedelta(days=_cp.LOOKBACK_DAYS)), now=now)
    finally:
        conn.close()
    _mark_keep(list(rows.values()))
    return found, rows, [d for d in ds if d.known <= _cp._iso(now)]


def closes(found: list[dict], rows: dict) -> list[dict]:
    """The page's list from the closes in the page's order (_read): the
    first MAX_CLOSES. A close whose row is no longer in the ledger has no
    Not done: nothing is left to open."""
    hs = _home()
    return [{"id": r["id"], "title": _title(rows.get(r["id"])), "at": hs._ts(r["at"]) or 0,
             "why": UNRECORDED if r.get("unrecorded") else name(r["signal"]),
             "state": STANDS.get(r["now"], "Open again"),
             "undo": r["now"] == "closed" and r["id"] in rows} for r in found[:MAX_CLOSES]]


def signals(found: list[dict], ds: list, data: dict, now=None) -> list[dict]:
    """Each kind of evidence the page shows: one the owner set by hand, one
    with a state in the policy, one that starts out closing without asking
    (closure_policy.seeded), one he has answered a card of, one that
    closed something in the list, and the watched ones; of those, only
    the ones listed() passes, and MAX_KINDS at most, the named ones first.
    The ones that close without asking now come first, then the ones with
    the most answers."""
    bases = set(_cp.WATCHED) | set(data.get("hand") or {})
    bases |= {_cp.base_signal(k) for k, rec in (data.get("signals") or {}).items() if rec.get("state")}
    bases |= {_cp.base_signal(d.signal) for d in ds if d.track in _cp.PROPOSING}
    bases |= {_cp.base_signal(r["signal"]) for r in found}
    if data:
        bases |= set(_cp.SEEDED) | set(_cp.SEEDED_RENEWED)
    out = []
    shown = sorted((b for b in bases if listed(b, data)), key=lambda b: (b not in NAMES, b))[:MAX_KINDS]
    for base in shown:
        p = _cp.progress(base, ds, now=now, data=data)
        hand = p["hand"] or AUTO
        keys = list(p["keys"])
        again = base + _cp.RENEWED_SUFFIX
        if base in _cp.SEEDED_RENEWED and again not in {k["key"] for k in keys}:
            # its reopened items start out closing without asking, before any answer
            keys.append({"key": again, "decisions": 0, "confirmed": 0, "kept_open": 0,
                         "needs": _cp.needed([]), "per_week": 0, "weeks": None})
        does = {k["key"]: _cp.recorded(k["key"]) for k in keys}
        quiet = [k for k in keys if does[k["key"]] in _cp.AT_ONCE]
        now_words = ("Closes without asking" if len(quiet) == len(keys)
                     else "Closes some without asking" if quiet else "Asks you first")
        out.append({"signal": base, "name": name(base), "hand": hand, "now": now_words,
                    "lines": [_key_line(k, p["hand"], does[k["key"]], len(keys) == 1) for k in keys],
                    "_rank": (0 if quiet else 1, -sum(k["decisions"] for k in keys))})
    out.sort(key=lambda s: (s["_rank"], s["name"]))
    return [{k: v for k, v in s.items() if k != "_rank"} for s in out]


class WebSettings:
    """`/api/settings/closed` for the front end `fe` (module docstring)."""

    def __init__(self, fe: Any = None) -> None:
        self.fe = fe

    def get(self) -> dict:
        found, rows, ds = _read()
        out = {"days": DAYS, "closes": closes(found, rows), "more": max(0, len(found) - MAX_CLOSES),
               "signals": [], "on": False}
        if not _cp._owner():
            # The hands are the owner's file's alone: a process that is not
            # his shows the list and no control.
            return out
        _cp.forget()  # the file as it is now, not a cached read
        out["on"] = bool(_cp.enabled())
        out["signals"] = signals(found, ds, _cp.load())
        return out

    def _reopen(self, lid: str) -> str:
        home = getattr(self.fe, "home", None)
        hook = getattr(getattr(home, "hooks", None), "reopen", None)
        if hook is None:
            raise ValueError(f"{_brand.assistant()} cannot do that from here.")
        got = hook(lid) or {}
        changed = getattr(home, "changed", None)
        if callable(changed):
            changed()
        if not got.get("ok"):
            raise ValueError(CHANGED)
        return str(got.get("said") or "Not done. It is open again.")

    def save(self, body: Any, who: dict | None = None) -> dict:
        if not _cp._owner():
            raise ValueError(NOT_OWNER.format(product=_brand.product()))
        by = str((who or {}).get("credential") or "unknown")[:20]
        if isinstance(body, dict) and set(body) == {"undo"} and isinstance(body["undo"], str):
            lid = body["undo"]
            if not _stands(lid):
                raise ValueError(CHANGED)
            said = self._reopen(lid)
            log.info("web chat: a close made without a card was undone (%s): %s", by, lid)
            return {**self.get(), "saved": True, "said": said}
        if (isinstance(body, dict) and set(body) == {"signal", "hand"}
                and isinstance(body["signal"], str) and body["hand"] in HANDS):
            base = _cp.base_signal(body["signal"])
            if base != body["signal"] or not listed(base, _cp.load()):
                raise ValueError(f"{_brand.assistant()} knows no such kind of evidence to set.")
            got = _cp.set_hand(base, body["hand"])
            if got.get("refused"):
                log.warning("web chat: the hand on %s was not saved: %s", base, got["refused"])
                raise ValueError(f"{_brand.product()} could not write its settings file.")
            log.info("web chat: the hand on %s saved (%s): %s", base, by, body["hand"])
            return {**self.get(), "saved": True, "said": "Saved."}
        raise ValueError("Choose Not done on one item, or Ask me, Close quietly or Let my record decide for one kind.")
