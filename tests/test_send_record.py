#!/usr/bin/env python3
"""The send record: one line per draft that goes out, numbers only.

What must hold: a line names its draft by an opaque id and carries no
word of the mail, no subject and no recipient; the drafted body the card
registry holds is salted word hashes, never words; the edit measure counts
the words added and removed and the similarity; the report gives, by week,
the share by path, the share edited before sending and the median edit
size; and the bot writes the line on each send path, the button, a send
from the mail program and "Done: I sent it", with the drafted body that is
the assistant's last text on the card.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import threading
import types
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-send-record-"))

import atomic_io as _atomic  # noqa: E402
import send_record as sr  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()

DRAFTED = ("Hi Morgan,\n\nThursday at 2 works for me. I will bring the figures and the "
           "revised budget.\n\nBest,\nKit")
SENT_SAME = DRAFTED
SENT_EDITED = ("Hi Morgan,\n\nThursday at 3 works for me. I will bring the figures.\n\n"
               "Thanks,\nKit")
SECRET_WORDS = ("Morgan", "Thursday", "figures", "budget", "Kit")


def _fn_src(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    ends = [i for i in (BOT_SRC.find("\ndef ", start + 1), BOT_SRC.find("\n@", start + 1)) if i > 0]
    return BOT_SRC[start:min(ends)]


# ── the hold and the measure ───────────────────────────────────────────

def test_the_hold_keeps_no_word_of_the_body():
    held = sr.hold(DRAFTED)
    assert set(held) == {"salt", "words"}
    blob = json.dumps(held)
    assert not any(w.lower() in blob.lower() for w in SECRET_WORDS)
    assert len(held["words"].split()) == len(DRAFTED.split())
    # Each hold has its own salt: the same body gives other hashes.
    assert sr.hold(DRAFTED)["words"] != held["words"]


def test_an_unchanged_send_measures_as_unedited():
    m = sr.measure(sr.hold(DRAFTED), SENT_SAME)
    assert m == {"edited": False, "similarity": 1.0, "words_added": 0, "words_removed": 0}
    # White space alone is no edit: the words are what count.
    assert sr.measure(sr.hold(DRAFTED), DRAFTED.replace("\n\n", "\n"))["edited"] is False


def test_an_edited_send_counts_the_words_added_and_removed():
    m = sr.measure(sr.hold(DRAFTED), SENT_EDITED)
    # "2" -> "3", "figures and the revised budget." -> "figures.", "Best," -> "Thanks,"
    assert m["edited"] is True
    assert m["words_removed"] == 7 and m["words_added"] == 3
    assert 0.6 < m["similarity"] < 0.9
    assert sr.measure(None, SENT_EDITED) is None
    assert sr.measure(sr.hold(DRAFTED), None) is None
    assert sr.measure({"salt": "not hex", "words": "a"}, "x") is None


# ── the line ───────────────────────────────────────────────────────────

LINE_KEYS = {"v", "card", "provider", "path", "posted_at", "sent_at", "edited", "similarity",
             "words_added", "words_removed", "edited_in_card"}


def test_a_line_holds_numbers_and_an_opaque_id_only(tmp_path):
    draft_id = "AAMkAGQ1MDraftForMorgan="
    f = tmp_path / sr.FILE
    line = sr.note(draft_id, provider="outlook", path="mail_program", posted_at=1_790_000_000.0,
                   sent_at="2026-09-21T14:20:00Z", held=sr.hold(DRAFTED), sent_text=SENT_EDITED,
                   file=f)
    assert set(line) == LINE_KEYS
    assert line["card"] == sr.card_id(draft_id) and len(line["card"]) == 16
    assert line["posted_at"] == "2026-09-21T14:13:20Z" and line["sent_at"] == "2026-09-21T14:20:00Z"
    assert line["path"] == "mail_program" and line["edited"] is True
    raw = f.read_text()
    assert draft_id not in raw and not any(w.lower() in raw.lower() for w in SECRET_WORDS)
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    # A send with no text read is recorded with the edit unknown.
    told = sr.note("r12345678", provider="gmail", path="told", posted_at=None, sent_at="", file=f)
    assert told["edited"] is None and told["similarity"] is None and told["posted_at"] is None
    assert told["sent_at"]
    assert [r["path"] for r in sr.load(f)] == ["mail_program", "told"]


# ── the report ─────────────────────────────────────────────────────────

def _row(path, sent_at, edited=None, added=0, removed=0, sim=None, posted_at=None, in_card=False):
    return {"v": 1, "card": "0" * 16, "provider": "outlook", "path": path,
            "posted_at": posted_at, "sent_at": sent_at, "edited": edited, "similarity": sim,
            "words_added": added if edited is not None else None,
            "words_removed": removed if edited is not None else None, "edited_in_card": in_card}


def test_the_report_gives_each_week_its_paths_its_edits_and_the_edit_size():
    rows = [
        # the week of Monday 2026-11-30
        _row("button", "2026-12-01T10:00:00Z", False, sim=1.0, posted_at="2026-12-01T09:58:00Z"),
        _row("mail_program", "2026-12-01T11:00:00Z", True, 4, 2, 0.9, posted_at="2026-12-01T10:50:00Z"),
        _row("mail_program", "2026-12-02T11:00:00Z", True, 10, 10, 0.7, posted_at="2026-12-02T10:30:00Z"),
        _row("mail_program", "2026-12-03T11:00:00Z", False, sim=1.0, posted_at="2026-12-03T10:56:00Z"),
        _row("told", "2026-12-04T11:00:00Z"),
        # the week before
        _row("button", "2026-11-24T10:00:00Z", True, 1, 0, 0.98, in_card=True),
        # long ago: outside the weeks asked for
        _row("button", "2026-06-01T10:00:00Z", False, sim=1.0),
    ]
    weeks = sr.report(rows, weeks=2, today=date(2026, 12, 5))
    assert [w["week"] for w in weeks] == ["2026-11-30", "2026-11-23"]
    w = weeks[0]
    assert w["sent"] == 5 and w["paths"] == {"button": 1, "mail_program": 3, "told": 1}
    assert w["measured"] == 4 and w["edited"] == 2
    assert w["edited_by_path"] == {"button": [0, 1], "mail_program": [2, 3], "told": [0, 0]}
    assert w["median_words_changed"] == 13 and w["median_similarity"] == 0.8
    assert w["median_minutes"]["button"] == 2.0 and w["median_minutes"]["mail_program"] == 10.0
    assert weeks[1]["edited_in_card"] == 1
    text = sr.render(weeks)
    assert "Week of 2026-11-30: 5 sent." in text
    assert "By path: Send button 1 (20%), mail program 3 (60%), told 1 (20%)." in text
    assert "Edited before sending: 2 (50%) of 4 measured (Send button 0 of 1; mail program 2 of 3)." in text
    assert "Median edit: 13 words changed, similarity 0.80." in text
    assert sr.render([]) == "No sends recorded in these weeks."


def test_the_report_cli_reads_the_owners_store(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sr, "record_path", lambda: tmp_path / sr.FILE)
    sr.note("AAMkX=", provider="outlook", path="button", posted_at=None, sent_at=None,
            held=sr.hold(DRAFTED), sent_text=DRAFTED)
    assert sr.main(["report", "--json"]) == 0
    (week,) = json.loads(capsys.readouterr().out)
    assert week["sent"] == 1 and week["paths"]["button"] == 1 and week["edited"] == 0


# ── the bot: the registry's drafted body and the line on each path ─────

def _registry_ns(td: Path) -> dict:
    """The bot's draft-confirmation registry block, exec'd on a scratch dir."""
    ns = {
        "json": json, "re": re, "os": os, "time": __import__("time"), "_atomic": _atomic,
        "threading": threading, "EA_DIR": td, "MAX_CONFIRM_AGE_HOURS": 48,
        "_private_state": lambda name, _d=td: _d / "state" / name,
        "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                     warning=lambda *a, **k: None, error=lambda *a, **k: None),
        "_queue_bulk_candidate": lambda *a, **k: None,
        "_reply_draft_carded": lambda *a, **k: None,
        "_owner_draft_rows": lambda d: [],
    }
    start = BOT_SRC.index("# Draft-confirmation registry")
    end = BOT_SRC.index("def _replace_buttons_with_status")
    exec(compile(BOT_SRC[start:end], "bot[block]", "exec"), ns)
    ns["_owner_draft_rows"] = lambda d: []
    return ns


def test_the_registry_holds_the_assistants_last_text_and_never_the_owners(tmp_path):
    (tmp_path / "state").mkdir()
    ns = _registry_ns(tmp_path)
    note, setfp, load = ns["_note_draft_confirmation"], ns["_set_draft_fingerprint"], ns["_load_draft_confirms"]
    note("AAMkD=", "DM1", "1.1", "C1", "T1", fingerprint="fp1", drafted_body=DRAFTED)
    first = load()["AAMkD="]["drafted"]
    assert not any(w in json.dumps(load()) for w in SECRET_WORDS)
    assert sr.measure(first, DRAFTED)["edited"] is False
    # An assistant revision redrawn in place replaces it.
    setfp("AAMkD=", "1.1", "fp2", {}, drafted_body=SENT_EDITED)
    assert sr.measure(load()["AAMkD="]["drafted"], SENT_EDITED)["edited"] is False
    # The owner's edit in the card keeps it, and so does a redraw of his text.
    setfp("AAMkD=", "1.1", "fp3", {}, edited_in_card=True)
    row = load()["AAMkD="]
    assert row["edited_in_card"] is True and row["owner_fp"] == "fp3"
    setfp("AAMkD=", "1.1", "fp3", {}, drafted_body="His own words here")
    assert sr.measure(load()["AAMkD="]["drafted"], SENT_EDITED)["edited"] is False
    # A new card for a change made outside the card keeps it too.
    note("AAMkD=", "DM1", "2.2", "C1", "T1", fingerprint="fp4", drafted_body="Changed in Outlook",
         keep_drafted=True)
    row = load()["AAMkD="]
    assert sr.measure(row["drafted"], SENT_EDITED)["edited"] is False and row["edited_in_card"] is True
    # A later assistant revision on a new card takes over.
    note("AAMkD=", "DM1", "3.3", "C1", "T1", fingerprint="fp5", drafted_body=DRAFTED)
    assert sr.measure(load()["AAMkD="]["drafted"], DRAFTED)["edited"] is False


def test_a_send_writes_its_line_and_drops_the_hold(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    ns = _registry_ns(tmp_path)
    ns["_note_draft_confirmation"]("AAMkD=", "DM1", "1.1", "C1", "T1", fingerprint="fp1",
                                   drafted_body=DRAFTED)
    store = tmp_path / sr.FILE
    monkeypatch.setattr(sr, "record_path", lambda: store)
    exec(_fn_src("_note_draft_sent"), ns)
    ns["_note_draft_sent"]("AAMkD=", "mail_program", SENT_EDITED, "2026-09-21T14:20:00Z")
    (line,) = sr.load(store)
    assert line["path"] == "mail_program" and line["provider"] == "outlook"
    assert line["edited"] is True and line["words_added"] == 3 and line["words_removed"] == 7
    assert line["card"] == sr.card_id("AAMkD=") and line["posted_at"]
    assert "drafted" not in ns["_load_draft_confirms"]()["AAMkD="]
    # An unknown draft still gets its line, with the edit unknown.
    ns["_note_draft_sent"]("AAMkOLD=", "told")
    assert sr.load(store)[-1]["edited"] is None


def test_each_send_path_writes_the_record():
    """The Send button with the body it sent, the check with the words that
    went from the mail program, and Done: I sent it (with no text, and only
    when the draft itself is gone)."""
    ex = _fn_src("_execute_send")
    ok = ex[ex.index('if send_data.get("status") == "sent":'):]
    assert ok.index('_note_draft_sent(draft_id, "button", current.get("body", ""))') \
        < ok.index("_close_ledger_for_draft(")
    sweep = _fn_src("_reconcile_vanished_drafts")
    assert '_note_draft_sent(draft_id, "mail_program", sent.get("text"), sent.get("sent_at", ""))' in sweep
    told = _fn_src("handle_sent_myself")
    assert 'if not still_draft:\n        try:\n            _note_draft_sent(draft_id, "told", None, sent_at)' in told
    for poster in ("_post_send_confirmation", "_post_schedule_send_confirmation"):
        assert 'drafted_body=getattr(card, "body", None)' in _fn_src(poster), poster
    assert 'drafted_body=getattr(card, "body", None)' in _fn_src("_refresh_send_confirmation")
    assert "keep_drafted=True" in _fn_src("_recard_changed_draft")
