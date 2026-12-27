"""The mail threads the owner opened to the hosted models, for the web app's
Settings, Models (`/api/settings/opened`): the way to take one back once its
item has left Home (docs/remote-llm.md, "Open one kept thread").

  GET   {"threads": [{"id", "title", "who", "at"}], "label"}, the newest
        first: the subject and the other person by the words Home uses, and
        when the owner opened it. A thread that another rule keeps private
        all the same shows no more than its level lets Home show, and one
        whose mail is gone has a fixed title. The subject and the person come
        from the records on this machine: no mail read, no model.
  POST  {"unshow": "<id>"}: Keep it private again on a thread of the list,
        through the hook that Home's own button calls (Hooks.show).

The page takes a thread back and cannot open one. `acts` gives it the rule of
Home's button: the web front end answers it only for a request that may press
a card's buttons.
"""
from __future__ import annotations

import logging
from typing import Any

try:
    import brand as _brand
except ModuleNotFoundError:  # imported as preprocessor.opened_threads
    from preprocessor import brand as _brand

log = logging.getLogger("chat.web")

CLOSED = ("completed", "closed")  # as ledger.get_open_entries has it
NO_SUBJECT = "A mail conversation"
GONE = "It is off the list already."
UNREADABLE = "Your privacy rules could not be read. Try again in a minute."


def _home():
    try:
        import home_items
    except ModuleNotFoundError:
        from preprocessor import home_items
    return home_items


def _opened() -> dict[str, float]:
    """{conversation id: when the owner opened it}. Owner process only."""
    import privacy_rules
    try:
        rows = (privacy_rules.read_store() or {}).get(privacy_rules.OPENED)
    except (PermissionError, privacy_rules.StoreError) as e:
        log.warning("web chat: the opened threads could not be read: %s", str(e)[:160])
        raise ValueError(UNREADABLE) from None
    ts = _home()._hs()._ts
    return {str(r["conversation_id"]): ts(r.get("at")) or 0.0 for r in (rows if isinstance(rows, list) else ())
            if isinstance(r, dict) and r.get("conversation_id")}


def _rows(convs) -> dict[str, list[dict]]:
    """Each thread's ledger rows, closed ones too, the oldest first."""
    try:
        import ledger
        return ledger.records((), convs, naming=False)["by_conv"]
    except Exception as e:
        log.warning("web chat: the opened threads' items could not be read: %s", str(e)[:160])
        return {}


def _named(conv: str, rows: list[dict], recs) -> tuple[str, str]:
    """(the subject, the other person) as Home shows them for the thread,
    from its records and its newest row; fixed words for a kept one."""
    import keep_gate
    import mail_privacy
    home = _home()
    newest = rows[-1] if rows else {}
    read = mail_privacy.thread_brief(conv, recs[1]) if recs else None
    # Opening a thread writes the briefs of its open rows only, so a closed
    # row still states the level from before. Its message and its people
    # count, and what it says itself only where it names the thread.
    said = [{"id": conv, "conversation_id": conv}] + [
        r if r.get("status") not in CLOSED or (read is None and r is newest) else
        {**{k: r.get(k) for k in ("id", "conversation_id", "source_message_id")},
         "earlier_senders": keep_gate._addresses(r)} for r in rows]
    if keep_gate.stricter(*keep_gate.levels(said, records=recs).values()) == "local":
        return keep_gate.KEPT_NAME, ""
    # With no name on the row: its address, else the last person who wrote.
    # `people` stays out, since the mail may only name them.
    brief = {k: v for k, v in (read or keep_gate._brief(newest)).items() if k != "people"}
    wrote = next((m.get("from") for m in reversed(brief.get("messages") or []) if not m["own"]), "")
    row = {**newest, "from_email": newest.get("from_email") or wrote, "thread_brief": brief}
    found = home.Found(item={}, conv=conv, row=row)
    return home._subject(found) or NO_SUBJECT, home._who(found)


def threads() -> list[dict]:
    """The rows of the list, the newest first."""
    opened = _opened()
    if not opened:
        return []
    import keep_gate
    try:
        recs = keep_gate._records()
    except Exception as e:
        log.warning("web chat: the opened threads' mail records could not be read: %s", str(e)[:160])
        recs = None
    rows, out = _rows(tuple(opened)), []
    for conv, at in sorted(opened.items(), key=lambda kv: -kv[1]):
        try:
            title, who = _named(conv, rows.get(conv) or [], recs)
        except Exception as e:  # it still has its row and its button
            log.warning("web chat: an opened thread could not be named: %s", str(e)[:160])
            title, who = NO_SUBJECT, ""
        out.append({"id": conv, "title": title, "who": who, "at": at})
    return out


class WebSettings:
    """`/api/settings/opened`."""
    acts = True

    def __init__(self, fe) -> None:
        self.fe = fe

    def _show(self):
        hooks = getattr(getattr(self.fe, "home", None), "hooks", None)
        return getattr(hooks, "show", None)

    def get(self) -> dict:
        return {"threads": threads() if self._show() else [], "label": _home().UNSHOW["label"]}

    def save(self, body: Any) -> dict:
        conv = body.get("unshow") if isinstance(body, dict) and set(body) == {"unshow"} else None
        show = self._show()
        if show is None or not isinstance(conv, str) or not conv:
            raise ValueError(f"{_brand.assistant()} knows no such change.")
        if conv not in _opened():
            return {**self.get(), "said": GONE}
        got = show(conv, False, None)
        if not got.get("ok"):
            raise ValueError(str(got.get("said") or UNREADABLE))
        self.fe.home.changed()
        return {**self.get(), "said": got.get("said") or ""}
