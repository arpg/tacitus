#!/usr/bin/env python3
"""Which rows the owner's side put into a work case, by its own record.

A work case's rows are joined in the ledger database, which is resident
space: a model lane links a row into a case with a case verb, and the
database cannot say afterwards whose link it is. Two rows of one case fold
into each other with no word of the owner's (a repeat loses no
obligation), so the join itself must not be the lane's to make.

The proof that a row's place in a case is not a lane's is this record,
`<private_dir>/case-links.json` (0600), which only an owner process writes
or reads:

    {"version": 1, "rows": {"<row id>": {"case": "<case id>", "part": "<part id>",
                                         "role": "part|case", "by": "<who>",
                                         "at": "<when>"}}}

`part` is the part the row was linked to ("" for a row of the case itself)
and `role` says which of the two it is: two rows repeat each other only in
the same place of a case, never across two of its parts.

Who writes it. cases.link_row, in an owner process: intake, which joins a
mail's own row to the case its headers and text name, and the owner's own
steps (his tap on a card, his shell). A case verb a model lane runs is a
resident process and writes nothing here. A merge of two cases by an owner
process moves its rows' entries (moved).

Who reads it. The owner's step after a run (ledger.py check-claims,
closure.check_claims): a lane's fold of one row into another of the same
case closes when this record holds both rows in the same place of the case
they are in now (place_of; ledger.owner_joined), and a lane's mark that a
part is delivered closes the part's row when the record holds that row in
that case (ledger.owner_linked); any other stays a proposal the owner
confirms. A link a lane re-made after the owner's side made one names
another case or place than the record, so it does not count. In a resident
process every read is empty.

An entry is kept LINKS_KEEP_DAYS from its last write, at most LINKS_MAX
of them, the newest first.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

RECORD_NAME = "case-links.json"
VERSION = 1
LINKS_KEEP_DAYS = 730
LINKS_MAX = 20000


def _default_owner() -> bool:
    return bool(_owner_trust.is_owner_process())


# A seam for tests: whether this process is the install's owner.
_owner = _default_owner


def record_path() -> Path:
    return _owner_trust.private_dir() / RECORD_NAME


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rows(text: str) -> dict:
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    rows = data.get("rows") if isinstance(data, dict) else None
    return {str(k): v for k, v in rows.items() if isinstance(v, dict)} if isinstance(rows, dict) else {}


def _read() -> dict:
    """The record's rows; {} when there is none, it fails the owner checks
    or this is not an owner process."""
    if not _owner():
        return {}
    try:
        return _rows(_owner_trust.read_owner_file(record_path()).decode("utf-8"))
    except (OSError, ValueError, _owner_trust.OwnerTrustError):
        return {}


def _update(fn) -> None:
    """Change the record's rows under its lock (fn(rows) in place). Owner
    process only. Never raises: a link the record misses makes a fold a
    proposal, never a wrong close."""
    try:
        if not _owner():
            return
        _owner_trust.check_owner_dir(_owner_trust.private_dir())

        def step(old: str):
            rows = _rows(old)
            before = json.dumps(rows, sort_keys=True)
            fn(rows)
            cutoff = (datetime.now(timezone.utc)
                      - timedelta(days=LINKS_KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
            kept = sorted(((k, v) for k, v in rows.items() if str(v.get("at") or "") >= cutoff),
                          key=lambda kv: str(kv[1].get("at") or ""))[-LINKS_MAX:]
            after = json.dumps(dict(kept), sort_keys=True)
            if after == before and old.strip():
                return None
            return json.dumps({"version": VERSION, "rows": dict(kept)}, sort_keys=True) + "\n"

        _owner_trust.update_owner_file(record_path(), step)
    except Exception:
        pass


def note(row_id: str, case_id: str, by: str = "", *, part: str = "", role: str = "part") -> None:
    """Record that the owner's side put `row_id` into `case_id`, at the
    part `part` or as a row of the case itself (`role` "case"). In any
    process but the owner's nothing is written."""
    row_id, case_id = str(row_id or ""), str(case_id or "")
    if not row_id or not case_id:
        return
    role = "case" if role == "case" else "part"
    ent = {"case": case_id, "part": "" if role == "case" else str(part or ""), "role": role,
           "by": str(by or "code")[:60], "at": _now()}
    _update(lambda rows: rows.__setitem__(row_id, ent))


def moved(from_case: str, into_case: str) -> None:
    """An owner process merged `from_case` into `into_case`: the rows the
    record holds in the first are in the second."""
    from_case, into_case = str(from_case or ""), str(into_case or "")
    if not from_case or not into_case:
        return

    def step(rows: dict) -> None:
        for ent in rows.values():
            if ent.get("case") == from_case:
                ent["case"] = into_case

    _update(step)


def case_of(row_id: str) -> str:
    """The case the record holds `row_id` in; "" for none, and in any
    process but the owner's."""
    ent = _read().get(str(row_id or ""))
    return str(ent.get("case") or "") if isinstance(ent, dict) else ""


def place_of(row_id: str) -> dict:
    """{"case", "part", "role"} as the record holds `row_id`; {} for none,
    and in any process but the owner's."""
    ent = _read().get(str(row_id or ""))
    if not isinstance(ent, dict) or not ent.get("case"):
        return {}
    role = "case" if ent.get("role") == "case" else "part"
    return {"case": str(ent["case"]), "part": "" if role == "case" else str(ent.get("part") or ""),
            "role": role}


def same_case(row_id: str, other_id: str, case_id: str) -> bool:
    """True when the record holds both rows in `case_id`: the case the
    ledger says they share now. False in any process but the owner's."""
    case_id = str(case_id or "")
    if not case_id or not row_id or not other_id:
        return False
    return all(place_of(r).get("case") == case_id for r in (row_id, other_id))
