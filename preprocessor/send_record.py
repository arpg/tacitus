#!/usr/bin/env python3
"""The send record: for each draft that goes out, when its Send card was
posted, when it went, by which path, and how far the body that went moved
from the body the assistant drafted. Numbers only: no text, no subject, no
recipient, and the draft named by an opaque id.

It answers what the cards alone cannot: whether the owner edits a draft
before he sends it from his mail program, or sends it as it is. The first
points at the draft's text, the second at the card's place.

Store: <private_dir>/draft-sends.jsonl, owner-only (0600), one JSON line
per send, appended. The bot writes it (an owner process); nothing reads it
but the report below.

    v              1
    card           the first 16 hex characters of the sha256 of the draft id
    provider       outlook | gmail
    path           button        the Send button (or the Send-all card)
                   mail_program  sent from Outlook or Gmail, found by the
                                 bot's check of its open cards
                   told          "Done: I sent it" on a card that still
                                 carries it
    posted_at      when the Send card that settled was posted (UTC), or null
    sent_at        when the mail went out (UTC)
    edited         true when the words that went differ from the words
                   drafted; null when either side is unknown
    similarity     difflib's ratio over the two word lists, 0 to 1, or null
    words_added    words that went and were not drafted, or null
    words_removed  words drafted that did not go, or null
    edited_in_card true when the owner saved an edit in the card's Edit
                   window

The drafted body is the assistant's last text on the card: a revision it
makes replaces it, the owner's own edit in the card does not. While the
card is open the bot's registry row (draft-confirmations.json,
owner-private) holds it as salted word hashes (hold), never as words;
measure() hashes the sent text with the same salt, and the bot drops the
hold when the card settles.

CLI (as the owner):
    send_record.py report [--weeks N] [--json]
        By week: the sends, the share by each path, the share edited
        before sending (overall and by path), and the median edit size of
        the edited ones.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import secrets
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

FILE = "draft-sends.jsonl"
SCHEMA = 1
PATHS = ("button", "mail_program", "told")
PROVIDERS = ("outlook", "gmail")
# Bytes of each word's hash: a chance collision among the words of two
# bodies is far below one in a million.
HASH_BYTES = 6
SALT_BYTES = 8
DEFAULT_WEEKS = 8
_WORD = re.compile(r"\S+")

# One module under either name, so the bot's import and a plain one share
# the same store path.
sys.modules.setdefault("send_record", sys.modules[__name__])
sys.modules.setdefault("preprocessor.send_record", sys.modules[__name__])


def record_path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / FILE


def card_id(draft_id: str) -> str:
    """The opaque id a line names its draft by."""
    return hashlib.sha256(str(draft_id or "").encode("utf-8")).hexdigest()[:16]


def _hashes(text: str, salt: str) -> list[str]:
    key = bytes.fromhex(salt)
    return [hashlib.blake2b(w.encode("utf-8"), digest_size=HASH_BYTES, key=key).hexdigest()
            for w in _WORD.findall(text or "")]


def hold(text: str, salt: str = "") -> dict:
    """The drafted body as the registry keeps it: {"salt", "words"}, one
    salted hash per word in order, no word itself."""
    salt = salt or secrets.token_hex(SALT_BYTES)
    return {"salt": salt, "words": " ".join(_hashes(text, salt))}


def measure(held, sent_text) -> dict | None:
    """How far the text that went moved from the drafted body: edited,
    similarity, words_added, words_removed. None when either is unknown."""
    if not isinstance(held, dict) or not held.get("salt") or sent_text is None:
        return None
    try:
        drafted = str(held.get("words") or "").split()
        sent = _hashes(str(sent_text), str(held["salt"]))
    except (ValueError, TypeError):
        return None
    sm = difflib.SequenceMatcher(None, drafted, sent, autojunk=False)
    added = removed = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return {"edited": bool(added or removed),
            "similarity": round(sm.ratio(), 4) if (drafted or sent) else 1.0,
            "words_added": added, "words_removed": removed}


def _utc(value) -> str | None:
    """A UTC time as YYYY-MM-DDTHH:MM:SSZ from epoch seconds or an ISO
    string; None when there is none."""
    if value in (None, "", 0, 0.0):
        return None
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(float(value), timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def line_for(draft_id: str, *, provider: str, path: str, posted_at=None, sent_at=None,
             held=None, sent_text=None, edited_in_card: bool = False) -> dict:
    """The record line for one send."""
    m = measure(held, sent_text) or {}
    return {
        "v": SCHEMA, "card": card_id(draft_id),
        "provider": provider if provider in PROVIDERS else "other",
        "path": path if path in PATHS else "other",
        "posted_at": _utc(posted_at),
        "sent_at": _utc(sent_at) or _utc(datetime.now(timezone.utc).timestamp()),
        "edited": m.get("edited"), "similarity": m.get("similarity"),
        "words_added": m.get("words_added"), "words_removed": m.get("words_removed"),
        "edited_in_card": bool(edited_in_card),
    }


def note(draft_id: str, *, provider: str, path: str, posted_at=None, sent_at=None,
         held=None, sent_text=None, edited_in_card: bool = False,
         file: Path | None = None) -> dict:
    """Append one send's line and return it. Raises OSError when the store
    cannot be written; the bot's caller logs it and goes on."""
    line = line_for(draft_id, provider=provider, path=path, posted_at=posted_at,
                    sent_at=sent_at, held=held, sent_text=sent_text,
                    edited_in_card=edited_in_card)
    target = Path(file) if file else record_path()
    data = (json.dumps(line, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return line


def load(file: Path | None = None) -> list[dict]:
    """Every line of the store; a line that is not a JSON object is skipped."""
    target = Path(file) if file else record_path()
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out = []
    for raw in text.splitlines():
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _week_of(ts: str) -> date | None:
    """The Monday (UTC) of the week a send went out in."""
    try:
        d = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(timezone.utc).date()
    except (ValueError, TypeError):
        return None
    return d - timedelta(days=d.weekday())


def _median(values):
    vals = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(vals), 4) if vals else None


def _minutes(row: dict):
    try:
        a = datetime.fromisoformat(str(row["posted_at"]).replace("Z", "+00:00"))
        b = datetime.fromisoformat(str(row["sent_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError):
        return None
    return round((b - a).total_seconds() / 60.0, 1)


def report(lines: list[dict], weeks: int = DEFAULT_WEEKS, today: date | None = None) -> list[dict]:
    """By week, newest first, over the last `weeks` weeks: the sends, the
    count by path, how many of the measured ones were edited before they
    went (overall and by path), and of the edited ones the median words
    changed (added plus removed) and the median similarity; with the median
    minutes from card to send by path."""
    today = today or datetime.now(timezone.utc).date()
    first = today - timedelta(days=today.weekday()) - timedelta(weeks=max(1, weeks) - 1)
    by_week: dict = {}
    for row in lines:
        wk = _week_of(row.get("sent_at") or "")
        if wk is None or wk < first:
            continue
        by_week.setdefault(wk, []).append(row)
    out = []
    for wk in sorted(by_week, reverse=True):
        rows = by_week[wk]
        paths = {p: sum(1 for r in rows if r.get("path") == p) for p in PATHS}
        measured = [r for r in rows if isinstance(r.get("edited"), bool)]
        edited = [r for r in measured if r["edited"]]
        out.append({
            "week": wk.isoformat(), "sent": len(rows), "paths": paths,
            "measured": len(measured), "edited": len(edited),
            "edited_by_path": {p: [sum(1 for r in measured if r.get("path") == p and r["edited"]),
                                   sum(1 for r in measured if r.get("path") == p)]
                               for p in PATHS},
            "edited_in_card": sum(1 for r in rows if r.get("edited_in_card")),
            "median_words_changed": _median((r.get("words_added") or 0) + (r.get("words_removed") or 0)
                                            for r in edited),
            "median_similarity": _median(r.get("similarity") for r in edited),
            "median_minutes": {p: _median(_minutes(r) for r in rows if r.get("path") == p)
                               for p in PATHS},
        })
    return out


_PATH_WORDS = {"button": "Send button", "mail_program": "mail program", "told": "told"}


def _share(n: int, of: int) -> str:
    return f"{n} ({round(100.0 * n / of)}%)" if of else str(n)


def render(weeks: list[dict]) -> str:
    """The report as plain lines, one block per week."""
    if not weeks:
        return "No sends recorded in these weeks."
    blocks = []
    for w in weeks:
        n = w["sent"]
        lines = [f"Week of {w['week']}: {n} sent."]
        lines.append("  By path: " + ", ".join(
            f"{_PATH_WORDS[p]} {_share(w['paths'][p], n)}" for p in PATHS if w["paths"][p]) + ".")
        if w["measured"]:
            per = "; ".join(f"{_PATH_WORDS[p]} {e} of {m}"
                            for p, (e, m) in w["edited_by_path"].items() if m)
            lines.append(f"  Edited before sending: {_share(w['edited'], w['measured'])} of "
                         f"{w['measured']} measured ({per}).")
        else:
            lines.append("  Edited before sending: none measured.")
        if w["edited"]:
            lines.append(f"  Median edit: {w['median_words_changed']:g} words changed, "
                         f"similarity {w['median_similarity']:.2f}.")
        if w["edited_in_card"]:
            lines.append(f"  Edited in the card's Edit window first: {w['edited_in_card']}.")
        mins = "; ".join(f"{_PATH_WORDS[p]} {m:g}" for p, m in w["median_minutes"].items()
                         if m is not None)
        if mins:
            lines.append(f"  Median minutes from card to send: {mins}.")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The send record: drafts against what went out.",
                                     allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    rep = sub.add_parser("report", help="By week: sends by path, the share edited, the edit size",
                         allow_abbrev=False)
    rep.add_argument("--weeks", type=int, default=DEFAULT_WEEKS)
    rep.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    weeks = report(load(), weeks=args.weeks)
    print(json.dumps(weeks, indent=2) if args.json else render(weeks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
