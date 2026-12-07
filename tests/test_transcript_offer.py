"""Transcript offers (preprocessor/transcript_offer.py): the words of the
offer, the card, the offers index, and the assistant's own import and skip
when the owner answers in words. Every value is made up."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import prompt_logic  # noqa: E402
import transcript_offer as to  # noqa: E402

DENVER = ZoneInfo("America/Denver")
NOW = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)        # 4:30 PM on a Friday in Denver


def _offer(**kw) -> dict:
    base = {"id": "tr0123456789", "name": "GMT20261204-210012_Recording.transcript.vtt",
            "start": "2026-12-04T14:00:12-07:00", "end": "2026-12-04T14:44:48-07:00",
            "time_from": "name", "minutes": 45, "speakers": ["Wren Fairbanks", "Tobin Marsh"],
            "speaker_count": 2, "meeting": None, "day": "2026-12-04", "status": "offered"}
    base.update(kw)
    return base


def test_the_sentence_says_when_how_long_and_how_many_speakers():
    assert to.offer_sentence(_offer(), NOW, DENVER) == \
        "A transcript from 2:00 to 2:44 PM today, about 45 minutes, two speakers."
    met = _offer(meeting={"subject": "Sensor review"})
    assert to.offer_sentence(met, NOW, DENVER) == \
        "Sensor review, from 2:00 to 2:44 PM today: a transcript of about 45 minutes, two speakers."
    saved = _offer(time_from="saved", start=None, end="2026-12-03T16:10:00-07:00", minutes=72,
                   speakers=[], speaker_count=0)
    assert to.offer_sentence(saved, NOW, DENVER) == \
        "A transcript saved at 4:10 PM yesterday, about 1 hour 10 minutes, speakers not named."


def test_times_across_noon_and_days_further_back():
    o = _offer(start="2026-12-01T11:30:00-07:00", end="2026-12-01T12:15:00-07:00")
    assert to.when_phrase(o, NOW, DENVER) == "from 11:30 AM to 12:15 PM on Tuesday"
    o = _offer(start="2026-11-20T09:00:00-07:00", end="2026-11-20T09:30:00-07:00")
    assert to.when_phrase(o, NOW, DENVER) == "from 9:00 to 9:30 AM on Friday, November 20"


def test_minutes_round_to_five_past_ten():
    assert to.minutes_phrase(7) == "about 7 minutes"
    assert to.minutes_phrase(43) == "about 45 minutes"
    assert to.minutes_phrase(60) == "about 1 hour"
    assert to.minutes_phrase(None) == "" and to.minutes_phrase(0) == ""


def test_a_card_for_one_transcript_has_fields_and_import_and_skip():
    c = to.card("tb0123456789", [_offer(meeting={"subject": "Sensor review"})], NOW, DENVER)
    assert c["title"] == ":page_facing_up: *Meeting transcript*" and c["card_kind"] == "transcript"
    assert dict(c["fields"]) == {"Event": "Sensor review", "When": "From 2:00 to 2:44 PM today",
                                 "Length": "About 45 minutes",
                                 "Speakers": "Wren Fairbanks, Tobin Marsh",
                                 "File": "GMT20261204-210012_Recording.transcript.vtt"}
    assert [(a["id"], a["label"], a["word"]) for a in c["actions"]] == [
        ("transcript_import", "Import", "import"), ("transcript_skip", "Skip", "skip")]
    assert c["actions"][0]["value"] == {"batch": "tb0123456789", "offers": ["tr0123456789"]}
    assert c["fallback"].endswith("Answer import or skip here.\nRef: tr0123456789")


def test_a_card_shows_an_event_subject_as_literal_text():
    import card_text
    c = to.card("tb0123456789", [_offer(meeting={"subject": "*Bold* <@U1> sync"}),
                                 _offer(id="tr1111111111")], NOW, DENVER)
    line = c["lines"][0]
    assert card_text.INERT_OPEN + "*Bold* <@U1> sync" + card_text.INERT_CLOSE in line


def test_the_plain_post_for_several_lists_each_and_names_the_refs():
    text = to.text_post([_offer(), _offer(id="tr1111111111", meeting={"subject": "Budget"})], NOW, DENVER)
    lines = text.splitlines()
    assert lines[0] == ":page_facing_up: Two meeting transcripts came in today:"
    assert lines[2].startswith("• Budget, from 2:00 to 2:44 PM today")
    assert lines[-1] == "Ref: tr0123456789, tr1111111111"


def test_an_answer_in_the_offers_thread_loads_the_guide():
    ctx = to.text_post([_offer()], NOW, DENVER)
    assert "transcripts" in prompt_logic.detect_needed_modules("import", context=ctx)
    assert "transcripts" in prompt_logic.detect_needed_modules("skip it", context=ctx)
    assert "transcripts" not in prompt_logic.detect_needed_modules("import")
    assert "transcripts" in prompt_logic.detect_needed_modules(
        "Can you watch the folder my meeting transcripts go to?")
    text = prompt_logic.topic_text({"transcripts"})
    assert "<!-- topic guide: docs/ea/transcripts.md -->" in text and "transcript_offer.py import" in text


# ── the assistant's commands ──────────────────────────────────────────

@pytest.fixture
def inbox(tmp_path, monkeypatch):
    ea = tmp_path / "ea"
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.delitem(sys.modules, to.DROP_MODULE, raising=False)
    folder = to.inbox_dir() / "tr0123456789"
    folder.mkdir(parents=True)
    (folder / "call.md").write_text("**Speaker 1:** Hello.\n**Speaker 2:** Hi.\n")
    (folder / "turns.json").write_text(json.dumps([{"speaker": "Speaker 1", "start": None,
                                                    "end": None, "text": "Hello."}]))
    offer = _offer(name="call.md", copy=str(folder / "call.md"), turns_file=str(folder / "turns.json"),
                   at="2026-12-04T23:00:00+00:00")
    to.update_index(lambda idx: idx.update({offer["id"]: offer}))
    return types.SimpleNamespace(ea=ea, folder=folder, offer=offer)


def _run(argv) -> tuple[int, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = to.main(argv)
    return rc, json.loads(buf.getvalue())


def test_list_and_show(inbox):
    rc, out = _run(["list"])
    assert rc == 0 and [o["id"] for o in out["offers"]] == ["tr0123456789"]
    rc, out = _run(["show", "--id", "tr0123456789"])
    assert rc == 0 and out["turns"][0]["text"] == "Hello." and out["turns_total"] == 1
    rc, out = _run(["show", "--id", "tr9999999999"])
    assert rc == 1 and "no transcript offer" in out["error"]


def test_import_with_no_filing_step_tells_the_turn_to_read_and_file_it(inbox):
    rc, out = _run(["import", "--id", "tr0123456789"])
    (r,) = out["results"]
    assert rc == 0 and r["status"] == "read" and r["file"] == inbox.offer["copy"]
    assert "project_store.py journal" in r["next"] and "ledger.py add" in r["next"]
    assert to.read_index()["tr0123456789"]["status"] == "imported"
    rc, out = _run(["import", "--id", "tr0123456789"])
    assert out["results"][0]["note"] == "already decided"


def test_the_dropped_file_path_is_only_the_bots_bound_part():
    part = types.ModuleType(to.DROP_MODULE)
    part.filedrop_file = lambda *a, **k: None
    part.FRONTEND = None                                          # loaded, not bound: not the bot
    sys.modules[to.DROP_MODULE] = part
    try:
        assert to.drop_path() is None
        assert to.hand_to_intake({"copy": "/x"}, ("C", "1")) is None
        part.FRONTEND = object()
        assert to.drop_path() is part.filedrop_file
        assert to.hand_to_intake({"copy": "/x"}, None) is None    # nowhere to put the receipt
    finally:
        sys.modules.pop(to.DROP_MODULE, None)


def test_skip_empties_the_copy_and_keeps_the_record(inbox):
    rc, out = _run(["skip", "--id", "tr0123456789"])
    assert rc == 0 and out["results"][0]["status"] == "skipped"
    assert (inbox.folder / "call.md").read_bytes() == b""
    assert json.loads((inbox.folder / "turns.json").read_text()) == []
    assert to.read_index()["tr0123456789"]["status"] == "skipped"


def test_erase_never_writes_outside_the_offers_own_folder(inbox, tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    bad = dict(inbox.offer, copy=str(victim), turns_file=str(inbox.folder / "turns.json"))
    assert to.erase_copy(bad) is False
    assert victim.read_text() == "keep me"


def test_the_index_refuses_ids_of_another_shape(inbox):
    to.update_index(lambda idx: idx.update({"../x": {"id": "../x"}, "tr-ab": {}}))
    assert set(to.read_index()) == {"tr0123456789"}
    assert to.valid_id(to.new_id("r")) and to.valid_id(to.new_id("b"))
    assert not to.valid_id("tr-0123456789")
