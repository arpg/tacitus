#!/usr/bin/env python3
"""Transcript offers: the line that asks "Import it?", the offers the
assistant can read, and the hand-off to the filing step.

The owner's watcher (transcript_watch.py) finds a new meeting transcript in
a folder the owner named, copies it into the assistant's uploads
(`<EA_DIR>/uploads/transcripts/<offer id>/`) and offers it. This module is
the part both sides share:

  * the wording, made by code alone: one sentence per transcript ("Project
    sync, 2:00 to 2:45 PM today: a transcript of about 45 minutes, two
    speakers."), a card with Import and Skip for the bot (card()), and the
    same as a plain post where the bot shows no card (text_post());
  * the offers index (`offers.json` in the uploads folder): what each offer
    is, for the assistant to list, show, import or skip;
  * hand_to_intake(): the one call into the filing step, the dropped-file
    path's own.

The filing step
---------------

An imported transcript is filed the way a file the owner drops in the chat
is filed (docs/webchat.md, Filing a dropped file): the bot's file-drop
part reads it as the resident (file_intake.inspect_file), matches its
project (file_intake.match), records it in the project store, posts the
receipt (filed, or which project), and gives a transcript its one turn
that journals the decisions and adds the to-dos. hand_to_intake(offer,
place) calls that part's `filedrop_file(channel, thread_ts, path, name,
typed)` in the bot's process, where the part is loaded and bound:

  path    `drop_copy`, the file that part reads: the copy itself for a
          .vtt or .srt, else a WebVTT rendering of the same turns beside it
          (transcript_formats.as_webvtt), named after the meeting's start
          in Zoom's form when it is known, so the part's reader takes it as
          a transcript and its meeting hint has the time
  typed   the matched calendar event's subject: the words a drop carries,
          which the project match reads
  place   the conversation the receipt goes in: the card's thread for a
          press, a new thread in the main conversation for an automatic
          import

Anywhere else (a cron pass, a resident turn), or with no such part, the
import is an ordinary upload: the bot's press hands the file to a turn as
an upload line, and a resident turn reads the file and files what it finds
itself (docs/ea/transcripts.md).

CLI (the assistant, as the resident):

    transcript_offer.py list [--status offered|imported|skipped|failed|all]
    transcript_offer.py show --id <offer id> [--max-turns N]
    transcript_offer.py import --id <offer id> [--id ...]
    transcript_offer.py skip --id <offer id> [--id ...]

Folder and setting changes are transcript_watch.py's (add-folder,
remove-folder, auto), which a resident process stages for the owner.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resident_io as _rio  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402

SOURCE = "transcript-folder"
KIND = "meeting-transcript"
INBOX = ("uploads", "transcripts")
INDEX_NAME = "offers.json"
TURNS_NAME = "turns.json"
INDEX_KEEP = 300
STATUSES = ("offered", "imported", "skipped", "failed")
# Card action ids the bot's hook routes to transcript_watch.act().
IMPORT_ACTION = "transcript_import"
SKIP_ACTION = "transcript_skip"
CARD_KIND = "transcript"
ICON = ":page_facing_up:"
# Offer and batch ids carry no hyphen, so the web chat's thread links never
# read one as a ledger row's id (botcore thread_state.link_keys).
ID_RE = re.compile(r"^t[rb][0-9a-f]{10}$")
NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
                7: "seven", 8: "eight", 9: "nine", 10: "ten"}
SUBJECT_CHARS = 80


def ea_dir() -> Path:
    return _owner_trust.ea_dir()


def inbox_dir(base: Path | None = None) -> Path:
    return (base or ea_dir()).joinpath(*INBOX)


def index_path(base: Path | None = None) -> Path:
    return inbox_dir(base) / INDEX_NAME


def new_id(kind: str = "r") -> str:
    """A fresh offer id (`tr...`) or batch id (`tb...`)."""
    return f"t{kind}{secrets.token_hex(5)}"


def valid_id(value) -> bool:
    return bool(ID_RE.match(str(value or "")))


# ── wording ───────────────────────────────────────────────────────────

def _zone():
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return timezone.utc


def _dt(value, tz) -> datetime | None:
    if not value:
        return None
    try:
        d = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=tz)
    return d.astimezone(tz)


def _clock(d: datetime) -> str:
    return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"


def _span(a: datetime, b: datetime) -> str:
    if (a.hour < 12) == (b.hour < 12) and a.date() == b.date():
        return f"{_clock(a)[:-3]} to {_clock(b)}"
    return f"{_clock(a)} to {_clock(b)}"


def day_words(d: datetime, now: datetime) -> str:
    """`today`, `yesterday`, `on Friday` (this week), else `on Friday,
    December 4`."""
    days = (now.date() - d.date()).days
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if 1 < days < 7:
        return f"on {d:%A}"
    return f"on {d:%A}, {d:%B} {d.day}"


def when_phrase(offer: dict, now: datetime | None = None, tz=None) -> str:
    """`from 2:00 to 2:45 PM today` when the transcript's time span is
    known (its file name, its clock times or the calendar event it
    matched), else `saved at 4:10 PM today` (the file's own time)."""
    tz = tz or _zone()
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    start, end = _dt(offer.get("start"), tz), _dt(offer.get("end"), tz)
    if start and end and offer.get("time_from") in ("name", "clock", "event"):
        return f"from {_span(start, end)} {day_words(start, now)}"
    at = end or start
    if at is None:
        return ""
    return f"saved at {_clock(at)} {day_words(at, now)}"


def minutes_phrase(minutes) -> str:
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return ""
    m = int(round(minutes))
    if m >= 10:
        m = int(5 * round(m / 5))
    if m < 60:
        return f"about {m} minute{'s' if m != 1 else ''}"
    h, rest = divmod(m, 60)
    return f"about {h} hour{'s' if h != 1 else ''}" + (f" {rest} minutes" if rest else "")


def number_words(n: int) -> str:
    return NUMBER_WORDS.get(n, str(n))


def speakers_phrase(offer: dict) -> str:
    n = int(offer.get("speaker_count") or len(offer.get("speakers") or []))
    if n <= 0:
        return "speakers not named"
    return f"{number_words(n)} speaker{'s' if n != 1 else ''}"


def subject_of(offer: dict) -> str:
    """The matched calendar event's subject on one line, or ''."""
    try:
        import card_text
    except ImportError:  # pragma: no cover
        from preprocessor import card_text  # type: ignore
    meeting = offer.get("meeting") if isinstance(offer.get("meeting"), dict) else {}
    return card_text.short(str(meeting.get("subject") or ""), SUBJECT_CHARS)


def offer_sentence(offer: dict, now: datetime | None = None, tz=None, *, inert: bool = False) -> str:
    """One sentence about one transcript. `inert`: the event's subject as
    a span every front end shows as literal text (a card line)."""
    when = when_phrase(offer, now, tz)
    size = ", ".join(x for x in (minutes_phrase(offer.get("minutes")), speakers_phrase(offer)) if x)
    subject = subject_of(offer)
    if subject:
        if inert:
            import card_text
            subject = card_text.inert(subject, SUBJECT_CHARS)
        head = f"{subject}, {when}" if when else subject
        return f"{head}: a transcript of {size}."
    return f"A transcript {when}, {size}.".replace("  ", " ").replace(" ,", ",")


def _title(offers: list[dict]) -> str:
    n = len(offers)
    return (f"{ICON} *Meeting transcript*" if n == 1
            else f"{ICON} *{number_words(n).capitalize()} meeting transcripts*")


def card(batch_id: str, offers: list[dict], now: datetime | None = None, tz=None) -> dict:
    """The card for one batch (the transcripts of one day found in one
    pass): title, fields (one transcript) or lines (several), the Import
    and Skip actions, and the text a front end without cards shows. The
    actions' value names the batch and its offers; never a ledger row."""
    tz = tz or _zone()
    n = len(offers)
    value = {"batch": batch_id, "offers": [o["id"] for o in offers]}
    fields: list[tuple[str, str]] = []
    lines: list[str] = []
    if n == 1:
        o = offers[0]
        subject = subject_of(o)
        if subject:
            fields.append(("Event", subject))
        when = when_phrase(o, now, tz)
        if when:
            fields.append(("When", when[0].upper() + when[1:]))
        if minutes_phrase(o.get("minutes")):
            fields.append(("Length", minutes_phrase(o.get("minutes")).capitalize()))
        names = [str(s) for s in o.get("speakers") or []][:6]
        fields.append(("Speakers", ", ".join(names) if names else speakers_phrase(o).capitalize()))
        fields.append(("File", str(o.get("name") or "")))
        lines.append("Import it? Import files its decisions and tasks under the right project.")
    else:
        lines += [f"• {offer_sentence(o, now, tz, inert=True)}" for o in offers]
        lines.append("Import them? Import files their decisions and tasks under the right project.")
    return {
        "card_kind": CARD_KIND, "batch": batch_id, "title": _title(offers),
        "fields": fields, "lines": lines,
        "actions": [
            {"id": IMPORT_ACTION, "label": "Import" if n == 1 else "Import all",
             "style": "primary", "word": "import", "value": value},
            {"id": SKIP_ACTION, "label": "Skip" if n == 1 else "Skip all",
             "style": "danger", "word": "skip", "value": value},
        ],
        "fallback": text_post(offers, now, tz),
    }


def text_post(offers: list[dict], now: datetime | None = None, tz=None) -> str:
    """The offer as a plain post, for a front end that shows no card: the
    owner answers in words, and the turn reads the offer ids on its last
    line (docs/ea/transcripts.md)."""
    tz = tz or _zone()
    refs = "Ref: " + ", ".join(o["id"] for o in offers)
    if len(offers) == 1:
        return (f"{ICON} {offer_sentence(offers[0], now, tz)} Import it?\n"
                f"Answer import or skip here.\n{refs}")
    now_l = (now or datetime.now(timezone.utc)).astimezone(tz)
    first = _dt(offers[0].get("end") or offers[0].get("start"), tz)
    day = f" {day_words(first, now_l)}" if first else ""
    body = "\n".join(f"• {offer_sentence(o, now, tz)}" for o in offers)
    return (f"{ICON} {number_words(len(offers)).capitalize()} meeting transcripts came in{day}:\n"
            f"{body}\nImport them? Answer import or skip here. To take only some, name them.\n{refs}")


def receipt_text(lines: list[str]) -> str:
    return "\n".join(x for x in lines if x)


# ── the offers index (resident space) ─────────────────────────────────

def public(offer: dict) -> dict:
    """The fields of an offer the assistant reads: no path of the owner's."""
    keep = ("id", "batch", "name", "copy", "drop_copy", "turns_file", "form", "sha256", "start", "end",
            "time_from", "minutes", "speakers", "speaker_count", "meeting", "day", "status",
            "at", "decided_at", "how", "receipt")
    return {k: offer.get(k) for k in keep if k in offer}


def read_index(base: Path | None = None) -> dict:
    text = _rio.read_text(index_path(base))
    if not text:
        return {}
    try:
        doc = json.loads(text)
    except ValueError:
        return {}
    offers = doc.get("offers") if isinstance(doc, dict) else None
    return {k: v for k, v in (offers or {}).items() if valid_id(k) and isinstance(v, dict)}


def update_index(fn, base: Path | None = None) -> bool:
    """Read-modify-write the offers index under its lock: fn(offers) changes
    the dict in place. Writes with the resident's access in an owner
    process (resident_io)."""
    path = index_path(base)
    _rio.make_dir(path.parent)

    def change(old: str) -> str:
        try:
            doc = json.loads(old) if old.strip() else {}
        except ValueError:
            doc = {}
        offers = doc.get("offers") if isinstance(doc, dict) else None
        offers = {k: v for k, v in (offers or {}).items() if valid_id(k) and isinstance(v, dict)}
        fn(offers)
        if len(offers) > INDEX_KEEP:
            keep = sorted(offers, key=lambda k: str(offers[k].get("at") or ""))[-INDEX_KEEP:]
            offers = {k: offers[k] for k in keep}
        return json.dumps({"offers": offers}, ensure_ascii=False, indent=1) + "\n"
    if not _rio.ensure_file(path):
        return False
    return _rio.update_text(path, change)


def set_status(ids: list[str], status: str, *, how: str = "", receipt: str = "",
               now: datetime | None = None, base: Path | None = None) -> bool:
    stamp = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()

    def fn(offers: dict) -> None:
        for i in ids:
            if i in offers:
                offers[i].update(status=status, decided_at=stamp)
                if how:
                    offers[i]["how"] = how
                if receipt:
                    offers[i]["receipt"] = receipt[:400]
    return update_index(fn, base)


def erase_copy(offer: dict, base: Path | None = None) -> bool:
    """Empty a skipped offer's copy, its turns file and its WebVTT rendering
    in the uploads (with the resident's access), so the assistant keeps no
    text of it. The paths must lie inside the offer's own folder."""
    folder = inbox_dir(base) / str(offer.get("id") or "")
    ok = True
    done = set()
    for key, empty in (("copy", b""), ("turns_file", b"[]\n"), ("drop_copy", b"")):
        p = offer.get(key)
        if not p or p in done:
            continue
        done.add(p)
        try:
            inside = Path(os.path.realpath(p)).parent == Path(os.path.realpath(folder))
        except (OSError, ValueError):
            inside = False
        if not inside or not valid_id(offer.get("id")):
            ok = False
            continue
        ok = _rio.replace_bytes(Path(p), empty) and ok
    return ok


# ── the filing step ───────────────────────────────────────────────────

DROP_MODULE = "preprocessor.chatbot.file_drop"
DROP_FUNCTION = "filedrop_file"


def drop_path():
    """The bot's filing of one dropped file (`filedrop_file` of its
    file-drop part), when this is the bot's process and the part is loaded
    and bound; else None."""
    mod = sys.modules.get(DROP_MODULE)
    fn = getattr(mod, DROP_FUNCTION, None) if mod is not None else None
    if not callable(fn) or getattr(mod, "FRONTEND", None) is None:
        return None
    return fn


def typed_words(offer: dict) -> str:
    """What the filing reads as the words typed with the file: the matched
    meeting's subject."""
    return subject_of(offer)


def hand_to_intake(offer: dict, place: tuple | None) -> dict | None:
    """File one imported transcript as a dropped file is filed, with its
    receipt in `place` ((channel, thread)). {"ok", "message"} when the
    dropped-file path took it (or failed), None when there is no such path
    here (the caller's fallback: an ordinary upload). Never raises."""
    fn = drop_path()
    if fn is None or not place or not place[0]:
        return None
    path = str(offer.get("drop_copy") or offer.get("copy") or "")
    if not path:
        return {"ok": False, "message": "The transcript's copy is missing."}
    channel, thread_ts = place[0], place[1] if len(place) > 1 else ""
    try:
        fn(channel, thread_ts, path, Path(path).name, typed_words(offer))
    except Exception as e:
        return {"ok": False, "message": f"The filing step failed: {str(e)[:200]}"}
    return {"ok": True, "message": "", "via": "file_drop"}


# ── the resident's commands ───────────────────────────────────────────

READ_STEPS = ("Read the transcript (turns_file has its turns as speaker, start, end and text). "
              "Find its project (project_store.py match). Journal each decision the meeting made "
              "(project_store.py journal --kind decision). Add a ledger row for each thing the owner "
              "agreed to do (ledger.py add, with --deadline when the meeting set a date, else "
              "--closes-on manual), and a waiting row only for what the owner asked someone to do. "
              "Draft no mail. Then reply in five lines or fewer. docs/ea/transcripts.md has the steps.")


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def cmd_list(args) -> int:
    offers = read_index()
    want = args.status
    rows = [public(o) for o in sorted(offers.values(), key=lambda o: str(o.get("at") or ""),
                                      reverse=True)
            if want == "all" or o.get("status") == want]
    _print({"offers": rows, "count": len(rows)})
    return 0


def cmd_show(args) -> int:
    offers = read_index()
    o = offers.get(args.id)
    if not o:
        _print({"error": f"no transcript offer {args.id}"})
        return 1
    turns = []
    text = _rio.read_text(Path(o["turns_file"])) if o.get("turns_file") else None
    if text:
        try:
            turns = json.loads(text)
        except ValueError:
            turns = []
    out = public(o)
    out["turns"] = turns[: max(1, args.max_turns)]
    out["turns_total"] = len(turns)
    _print(out)
    return 0


def cmd_import(args) -> int:
    """The owner said import in words: a resident turn has no dropped-file
    path, so the turn files it itself (READ_STEPS)."""
    offers = read_index()
    out = []
    for i in args.id:
        o = offers.get(i)
        if not o:
            out.append({"id": i, "error": "no such offer"})
            continue
        if o.get("status") not in ("offered", "failed"):
            out.append({"id": i, "status": o.get("status"), "note": "already decided"})
            continue
        set_status([i], "imported", how="chat")
        out.append({"id": i, "status": "read", "file": o.get("copy"),
                    "turns_file": o.get("turns_file"), "meeting": subject_of(o), "next": READ_STEPS})
    _print({"results": out})
    return 0 if all("error" not in r for r in out) else 1


def cmd_skip(args) -> int:
    offers = read_index()
    out = []
    for i in args.id:
        o = offers.get(i)
        if not o:
            out.append({"id": i, "error": "no such offer"})
            continue
        if o.get("status") == "imported":
            out.append({"id": i, "status": "imported", "note": "already imported; nothing skipped"})
            continue
        erase_copy(o)
        set_status([i], "skipped", how="chat")
        out.append({"id": i, "status": "skipped"})
    _print({"results": out})
    return 0 if all("error" not in r for r in out) else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="transcript_offer.py", allow_abbrev=False,
                                description="Meeting transcripts offered from a watched folder.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list", allow_abbrev=False)
    s.add_argument("--status", default="offered", choices=(*STATUSES, "all"))
    s = sub.add_parser("show", allow_abbrev=False)
    s.add_argument("--id", required=True)
    s.add_argument("--max-turns", type=int, default=400)
    for name in ("import", "skip"):
        s = sub.add_parser(name, allow_abbrev=False)
        s.add_argument("--id", required=True, action="append")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return {"list": cmd_list, "show": cmd_show, "import": cmd_import, "skip": cmd_skip}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
