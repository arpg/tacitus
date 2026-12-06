"""What the EA knows about each request in the web chat's Action requests
(docs/webchat.md, Action requests): the web front end's request_context.

For each card the front end names, read-only:
- the ledger rows its buttons name (`ledger_id`, `ledger_ids`, `row`,
  `rows` in an action's value) and the open rows of the mail
  conversation it answers (`conversation_id`): the earliest deadline of
  the open ones is the request's `due`;
- the project those rows belong to (project_store's `project_ledger`),
  else the project the mail conversation is filed under
  (`project_messages`): its name is the request's `project`;
- for an event card, the start of the staged event its button carries
  (`payload_of`, the bot's own read of the staged payload, which leaves it
  in place): the request's `starts`;
- for a work case's card (a `case` in a value, case_surface: a letter,
  a review, a form, a report), the nearest due date of the case's open
  parts, beside its rows', and its briefing (case_briefing.request_views:
  the same briefing as its Home item, less the parts its card lists), as
  `briefing`.

`looked` is the other way: the owner opened a request's block (the app's
read of its thread), and a work case's card in it counts as his look at
the case (case_briefing.look), as an open on Home does.

A store that cannot be read gives nothing; the blocks then show no
project and no deadline.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

try:
    import ledger as _ledger
    import web_thread_state as _wts
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import ledger as _ledger
    from preprocessor import web_thread_state as _wts

log = logging.getLogger("chat.web.requests")

OPEN = frozenset({"open", "follow_up"})
EVENT_KINDS = frozenset({"event", "event_update"})
CHUNK = 400


def _values(card: Any) -> list[dict]:
    out = []
    for a in (card or {}).get("actions") or [] if isinstance(card, dict) else []:
        v = a.get("value") if isinstance(a, dict) else None
        if isinstance(v, str) and v.startswith("{"):
            try:
                v = json.loads(v)
            except ValueError:
                v = None
        if isinstance(v, dict):
            out.append(v)
    return out


# A live card older than this names no item for the post: Action requests
# sweeps older ones, and a card left that long is no reason to hide an item.
CARD_AGE_S = 7 * 86400
CARDS_FILE = "chat-cards.json"


def live_card_keys(path: Path | None = None, *, now: float | None = None,
                   max_age_s: float = CARD_AGE_S) -> tuple[set, set]:
    """(ledger ids, mail conversation ids) the live cards in Action requests
    name (the card registry, chat-cards.json in the owner-private dir),
    for the briefing's one-place rule; empty sets when it cannot be read."""
    import time
    try:
        import owner_trust
    except ModuleNotFoundError:  # imported as preprocessor.web_requests
        from preprocessor import owner_trust
    try:
        data = json.loads(owner_trust.read_owner_file(path or owner_trust.private_dir() / CARDS_FILE))
    except Exception:
        return set(), set()
    now = time.time() if now is None else now
    ids: set = set()
    convs: set = set()
    for row in (data.values() if isinstance(data, dict) else ()):
        if not isinstance(row, dict) or row.get("status") != "live":
            continue
        if now - float(row.get("created") or 0) > max_age_s:
            continue
        acts = row.get("actions") if isinstance(row.get("actions"), dict) else {}
        got_ids, got_convs = _keys({"actions": list(acts.values())})
        ids.update(got_ids)
        convs.update(got_convs)
    return ids, convs


def _keys(card: Any) -> tuple[list[str], list[str]]:
    """(ledger ids, mail conversation ids) the card's buttons name."""
    ids: list[str] = []
    convs: list[str] = []
    for v in _values(card):
        for key in ("ledger_id", "row"):
            if isinstance(v.get(key), str) and v[key]:
                ids.append(v[key])
        for key in ("ledger_ids", "rows"):
            if isinstance(v.get(key), list):
                ids += [str(i) for i in v[key] if i]
        if isinstance(v.get("conversation_id"), str) and v["conversation_id"]:
            convs.append(v["conversation_id"])
    return list(dict.fromkeys(ids)), list(dict.fromkeys(convs))


def _projects(ids: list[str], convs: list[str], db_path: Path | None) -> tuple[dict, dict]:
    """({ledger id: project name}, {conversation id: project name})."""
    by_row: dict[str, str] = {}
    by_conv: dict[str, str] = {}
    if not ids and not convs:
        return by_row, by_conv
    conn = _ledger.guarded_connect(db_path or _ledger.DB_PATH, read_only=True)
    try:
        conn.row_factory = sqlite3.Row
        for values, sql, out, col in (
                (ids, "SELECT pl.ledger_id AS k, p.name AS name FROM project_ledger pl JOIN projects p "
                      "ON p.id = pl.project_id WHERE pl.ledger_id IN ({q})", by_row, "k"),
                (convs, "SELECT pm.conversation_id AS k, p.name AS name FROM project_messages pm JOIN "
                        "projects p ON p.id = pm.project_id WHERE pm.conversation_id IN ({q})",
                 by_conv, "k")):
            for i in range(0, len(values), CHUNK):
                part = values[i:i + CHUNK]
                try:
                    rows = conn.execute(sql.format(q=",".join("?" * len(part))), part).fetchall()
                except sqlite3.Error:
                    rows = []  # a ledger with no project store yet
                for r in rows:
                    out.setdefault(r[col], r["name"])
    finally:
        conn.close()
    return by_row, by_conv


def _case_ids(card: Any) -> list[str]:
    return list(dict.fromkeys(str(v["case"]) for v in _values(card) if v.get("case")))


def _case_dues(keyed: dict) -> dict[str, str]:
    """{case id: the nearest due date of its open parts} for the work
    cases the cards name; {} when none does or the store is out of
    reach."""
    want = {c for card, _i, _v in keyed.values() for c in _case_ids(card)}
    if not want:
        return {}
    try:
        try:
            import case_surface as _cs
        except ModuleNotFoundError:
            from preprocessor import case_surface as _cs
        out = {}
        for case in _cs.load_cases():
            cid = str(case.get("id") or "")
            if cid in want:
                due = next((str(d.get("due"))[:10] for d in _cs.open_parts(case) if d.get("due")), "")
                if due:
                    out[cid] = due
        return out
    except Exception as e:
        log.warning("requests: the work cases could not be read: %s", e)
        return {}


def _case_briefings(keyed: dict) -> dict[str, dict]:
    """{case id: briefing} for the cases the cards name; {} when none does
    or the briefings are out of reach."""
    want = {c for card, _i, _v in keyed.values() for c in _case_ids(card)}
    if not want:
        return {}
    try:
        try:
            import case_briefing as _cb
        except ModuleNotFoundError:
            from preprocessor import case_briefing as _cb
        return _cb.request_views(want)
    except Exception as e:
        log.warning("requests: the case briefings could not be read: %s", e)
        return {}


def looked(cards: list[Any]) -> int:
    """The owner opened a block whose cards these are: each work case they
    name gets his look (case_briefing.look). How many; 0 when none names a
    case or the briefings' store is out of reach (logged)."""
    want = [c for card in cards or [] for c in _case_ids(card)]
    if not want:
        return 0
    try:
        try:
            import case_briefing as _cb
        except ModuleNotFoundError:
            from preprocessor import case_briefing as _cb
        return _cb.look(want)
    except Exception as e:
        log.warning("requests: the owner's look at a case was not kept: %s", e)
        return 0


def context(items: list[dict], *, payload_of: Callable[[dict], Any] | None = None,
            db_path: Path | None = None) -> dict[str, dict]:
    """{item id: {"project", "due", "starts", "briefing"}} for the items the
    front end names ({"id", "card"}); an item with nothing known is left out."""
    keyed = {str(it.get("id")): (it.get("card") or {}, *_keys(it.get("card"))) for it in items or []}
    all_ids = sorted({i for _c, ids, _v in keyed.values() for i in ids})
    all_convs = sorted({c for _c, _i, convs in keyed.values() for c in convs})
    rows: list[dict] = []
    by_row: dict = {}
    by_conv: dict = {}
    try:
        rows = _wts.ledger_rows(all_ids, all_convs, db_path)
        by_row, by_conv = _projects(all_ids, all_convs, db_path)
    except Exception as e:
        log.warning("requests: the ledger could not be read: %s", e)
    cases = _case_dues(keyed)
    briefs = _case_briefings(keyed)
    out: dict[str, dict] = {}
    for mid, (card, ids, convs) in keyed.items():
        mine = [r for r in rows if r["id"] in ids or (r["conversation_id"] and r["conversation_id"] in convs)]
        due = sorted([r["deadline"][:19] for r in mine if r["status"] in OPEN and r["deadline"]]
                     + [cases[c] for c in _case_ids(card) if cases.get(c)])
        project = next((by_row[r["id"]] for r in mine if r["id"] in by_row), "") or \
            next((by_conv[c] for c in convs if c in by_conv), "")
        starts = ""
        if payload_of is not None and isinstance(card, dict) and card.get("kind") in EVENT_KINDS:
            for v in _values(card):
                try:
                    got = payload_of(v)
                except Exception as e:
                    log.debug("requests: no staged event for a card: %s", e)
                    got = None
                if isinstance(got, dict) and (got.get("new_start") or got.get("start")):
                    starts = str(got.get("new_start") or got.get("start"))
                    break
        brief = next((briefs[c] for c in _case_ids(card) if briefs.get(c)), None)
        info = {k: v for k, v in (("project", project), ("due", due[0] if due else ""),
                                  ("starts", starts), ("briefing", brief)) if v}
        if info:
            out[mid] = info
    return out
