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
  * hand_to_intake(): the one call into the filing step.

The filing step
---------------

hand_to_intake(path, meta) calls `file_intake.offer(path, source=SOURCE,
meta=meta)` when the module `file_intake` is installed and has `offer`.
What this side expects of it (docs/transcripts.md, "The filing step"):

  path    the copy under `<EA_DIR>/uploads/transcripts/<offer id>/`, which
          the resident can read; `meta["turns_file"]` beside it holds the
          turns in one shape (speaker, start, end, text) as JSON
  source  "transcript-folder"
  meta    kind "meeting-transcript", the offer id, the file's own name, its
          form, its time span (ISO, the user's zone), minutes, speakers and
          the calendar event it matched ({"subject", "start", "end"}) or None
  returns a dict with `ok` (bool) and `message` (one line for the owner:
          the receipt, or why it did not file); it does not raise for a bad
          file, and it may queue the work and return at once
  callers the bot's process (an Import press), the owner's watcher (with
          automatic import on) and a resident turn (`transcript_offer.py
          import`, when the owner answers in words)

With no such module the import is an ordinary upload: the bot's press hands
the file to a turn in the conversation as an upload line (the bot's hook,
docs/transcripts.md), and a resident turn reads the file itself and files
what it finds (docs/ea/transcripts.md).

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
    return Path(os.environ.get("EA_DIR", str(Path.home() / ".ea")))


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
    return card_text.one_line(str(meeting.get("subject") or ""), SUBJECT_CHARS)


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
    keep = ("id", "batch", "name", "copy", "turns_file", "form", "sha256", "start", "end",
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
    """Empty a skipped offer's copy and turns file in the uploads (with the
    resident's access), so the assistant keeps no text of it. The paths
    must lie inside the offer's own folder."""
    folder = inbox_dir(base) / str(offer.get("id") or "")
    ok = True
    for key, empty in (("copy", b""), ("turns_file", b"[]\n")):
        p = offer.get(key)
        if not p:
            continue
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

def intake_module():
    """The filing step's module when it is installed with `offer`, else
    None."""
    try:
        import file_intake  # type: ignore
    except ImportError:
        return None
    return file_intake if callable(getattr(file_intake, "offer", None)) else None


def intake_meta(offer: dict) -> dict:
    meta = {k: offer.get(k) for k in ("name", "form", "start", "end", "time_from", "minutes",
                                       "speakers", "meeting", "turns_file")}
    meta.update(kind=KIND, offer=offer.get("id"))
    return meta


def hand_to_intake(path, meta: dict) -> dict | None:
    """The filing step's answer for one transcript ({"ok", "message"}), or
    None when the step is not installed. Never raises."""
    mod = intake_module()
    if mod is None:
        return None
    try:
        res = mod.offer(str(path), source=SOURCE, meta=dict(meta))
    except Exception as e:
        return {"ok": False, "message": f"The filing step failed: {str(e)[:200]}"}
    if not isinstance(res, dict):
        res = {"ok": bool(res)}
    try:
        import card_text
        msg = card_text.one_line(str(res.get("message") or ""), 300)
    except ImportError:  # pragma: no cover
        msg = str(res.get("message") or "")[:300]
    return {**res, "ok": bool(res.get("ok")), "message": msg}


# ── the resident's commands ───────────────────────────────────────────

READ_STEPS = ("Read the transcript (the turns file has it in one shape). File what it holds: "
              "match the project (project_store.py match), journal each decision "
              "(project_store.py journal), and add each task someone took on for the owner "
              "(ledger.py add). Then tell the owner in two or three lines what you filed. "
              "docs/ea/transcripts.md has the steps.")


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
        res = hand_to_intake(o.get("copy"), intake_meta(o))
        if res is None:
            set_status([i], "imported", how="chat")
            out.append({"id": i, "status": "read", "file": o.get("copy"),
                        "turns_file": o.get("turns_file"), "next": READ_STEPS})
        elif res["ok"]:
            set_status([i], "imported", how="chat", receipt=res["message"])
            out.append({"id": i, "status": "imported", "message": res["message"]})
        else:
            set_status([i], "failed", how="chat", receipt=res["message"])
            out.append({"id": i, "status": "failed", "message": res["message"]})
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
