"""A file dropped with no conversation chosen (preprocessor/file_intake.py):
what it is by cheap rules, which project its content matches and how sure
that is, and the project store's record of it (project_files: file it,
list it, move it with what was written from it, the pack's Files lines).
Every file and name here is made up."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))

import file_intake as fi  # noqa: E402
import project_store as ps  # noqa: E402

STORE = str(ROOT / "preprocessor" / "project_store.py")
LEDGER = str(ROOT / "preprocessor" / "ledger.py")

VTT = """WEBVTT

1
00:00:01.000 --> 00:00:04.000
Ana Ruiz: Good morning. Let us go over the harbor survey plan.

2
00:00:04.500 --> 00:00:09.000
Ana Ruiz: First the boat dates.

3
00:00:09.500 --> 00:00:14.000
<v Ben Ode>We agreed on the week of the 14th.</v>

4
00:00:14.500 --> 00:00:20.000
Ana Ruiz: Good. I will send the permit form by Friday.

5
00:42:00.000 --> 00:42:05.000
Ben Ode: Thanks, bye.
"""

ZOOM_TXT = """[Ana Ruiz] 10:02:33
Hello everyone, thanks for joining.
[Ben Ode] 10:02:40
Hi Ana.
[Ana Ruiz] 10:03:01
We decided to move the field days.
[Ben Ode] 10:04:12
Fine with me, I will book the boat.
"""

LABELLED_TXT = """00:00:05 Ana Ruiz: Can we fix the date?
00:00:09 Ben Ode: The 14th works.
00:00:15 Ana Ruiz: Then the 14th it is.
00:00:21 Ben Ode: I will tell the crew.
"""

MEMO = """To: Lab members
From: Office
Date: 2026-12-01 10:00

Lab move schedule

The move starts on Monday at 09:00. Boxes arrive at 08:30.
Please label your benches.
"""

NOTES = """Agenda: 10:00 budget, 10:30 hiring, 11:00 space
Action: Ana to draft the plan
Action: Ben to book rooms
Decision: hold the retreat in spring
Notes: next call at 14:00
"""


@pytest.fixture
def ea(tmp_path, monkeypatch):
    d = tmp_path / "ea"
    (d / "uploads").mkdir(parents=True)
    (d / "state").mkdir()
    monkeypatch.setenv("EA_DIR", str(d))
    return d


def drop(ea: Path, name: str, data) -> Path:
    p = ea / "uploads" / name
    p.write_bytes(data.encode() if isinstance(data, str) else data)
    return p


# ── what it is ────────────────────────────────────────────────────────

def test_a_vtt_with_two_speakers_is_a_transcript_with_its_cues_joined_and_the_times_dropped(ea):
    p = drop(ea, "20261206-101500_GMT20261205-170102_Recording.transcript.vtt", VTT)
    info = fi.inspect(p, "GMT20261205-170102_Recording.transcript.vtt", clean=True, ea_dir=ea)
    assert info["kind"] == "transcript" and info["readable"] and not info["error"]
    assert info["speakers"] == ["Ana Ruiz", "Ben Ode"]
    assert info["duration_s"] == 2525
    assert info["gist"] == "A meeting transcript, about 42 minutes, 2 speakers: Ana Ruiz and Ben Ode."
    turns = Path(info["text_path"]).read_text()
    assert info["text_path"] == str(p) + ".turns.txt"
    assert turns.splitlines() == [
        "Ana Ruiz: Good morning. Let us go over the harbor survey plan. First the boat dates.",
        "Ben Ode: We agreed on the week of the 14th.",
        "Ana Ruiz: Good. I will send the permit form by Friday.",
        "Ben Ode: Thanks, bye."]
    assert "-->" not in turns and "00:00" not in turns and "<v" not in turns


@pytest.mark.parametrize("name,text", [("call.txt", ZOOM_TXT), ("call-notes.md", LABELLED_TXT)])
def test_a_text_transcript_is_known_by_its_speaker_turns_and_timestamps(ea, name, text):
    info = fi.inspect(drop(ea, name, text), name, ea_dir=ea)
    assert info["kind"] == "transcript", info
    assert info["speakers"] == ["Ana Ruiz", "Ben Ode"]
    assert info["head"].startswith("Ana Ruiz: ")


@pytest.mark.parametrize("name,text,title", [
    ("memo.txt", MEMO, "Lab move schedule"),
    ("notes.txt", NOTES, ""),
    ("plan.md", "# Retreat plan\n\nAna: likes spring.\nBen: likes fall.\n", "Retreat plan"),
])
def test_a_memo_or_notes_with_labels_and_times_is_a_document(ea, name, text, title):
    """Header fields (To:, Date:), note labels (Action:, Decision:) and
    clock times do not make a transcript: no speaker speaks twice with
    three timestamps."""
    info = fi.inspect(drop(ea, name, text), name, ea_dir=ea)
    assert info["kind"] == "document" and info["readable"] and info["speakers"] == []
    if title:
        assert info["title"] == title
        assert info["gist"].startswith(title + " (a document, ")


def test_a_spreadsheet_an_image_and_an_unreadable_file(ea):
    sheet = fi.inspect(drop(ea, "budget.csv", "line,amount\nboat,1200\nfuel,300\n"), "budget.csv", ea_dir=ea)
    assert sheet["kind"] == "spreadsheet" and sheet["readable"]
    image = fi.inspect(drop(ea, "whiteboard.png", b"\x89PNG\r\n\x1a\n made-up"), "whiteboard.png", ea_dir=ea)
    assert (image["kind"], image["readable"], image["gist"]) == ("image", True, "An image.")
    blob = fi.inspect(drop(ea, "blob.bin", b"\x00\x01\x02 made-up binary"), "blob.bin", ea_dir=ea)
    assert (blob["kind"], blob["readable"]) == ("unknown", False)
    assert blob["error"] == "I cannot read a .bin file"
    broken = fi.inspect(drop(ea, "broken.docx", b"PK not really a zip"), "broken.docx", ea_dir=ea)
    assert not broken["readable"] and broken["error"].startswith("I could not read its text")
    empty = fi.inspect(drop(ea, "empty.vtt", "WEBVTT\n\n"), "empty.vtt", ea_dir=ea)
    assert not empty["readable"] and empty["error"] == "it has no captions in it"


def test_a_file_outside_the_document_folders_is_not_read(ea, tmp_path):
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("made-up")
    info = fi.inspect(outside, "elsewhere.txt", ea_dir=ea)
    assert not info["readable"] and "outside the folders" in info["error"]


# ── which project, and how sure ───────────────────────────────────────

@pytest.mark.parametrize("hits,confidence,project,offered", [
    ([], "ask", "", []),                                                       # nothing matched
    ([{"id": "a", "score": 2}], "ask", "", ["a"]),                             # below FILE_AT
    ([{"id": "a", "score": 3}], "high", "a", []),                              # a deliberate signal
    ([{"id": "a", "score": 3}, {"id": "b", "score": 2}], "ask", "", ["a", "b"]),  # two close
    ([{"id": "a", "score": 4}, {"id": "b", "score": 2}], "high", "a", ["b"]),  # a clear lead
    ([{"id": "a", "score": 5}, {"id": "b", "score": 1}, {"id": "c", "score": 1},
      {"id": "d", "score": 1}], "high", "a", ["b", "c"]),
    ([{"id": "a", "score": 1}, {"id": "b", "score": 1}, {"id": "c", "score": 1},
      {"id": "d", "score": 1}], "ask", "", ["a", "b", "c"]),                   # at most three choices
])
def test_the_filing_rule_files_only_a_clear_winner(hits, confidence, project, offered):
    d = fi.decide(hits)
    assert (d["confidence"], d["project"]) == (confidence, project)
    assert [c["id"] for c in d["candidates"]] == offered
    assert (fi.FILE_AT, fi.LEAD, fi.OFFER_AT, fi.MAX_CHOICES) == (3, 2, 1, 3)


def _store(ea: Path):
    def run(*argv):
        out = subprocess.run([sys.executable, STORE, *argv], capture_output=True, text=True,
                             env=dict(os.environ, EA_DIR=str(ea)))
        assert out.returncode == 0, out.stdout + out.stderr
        return json.loads(out.stdout) if out.stdout.strip().startswith(("{", "[")) else out.stdout
    run("add-project", "--id", "harbor-survey", "--name", "Harbor survey", "--domain", "work")
    run("add-project", "--id", "lab-move", "--name", "Lab move", "--domain", "work",
        "--aliases", "Bench Shuffle")
    run("add-project", "--id", "retreat-2027", "--name", "Retreat 2027", "--domain", "work",
        "--aliases", "Cedar Lodge")
    for email, name, project in [("ana.ruiz@example.edu", "Ana Ruiz", "harbor-survey"),
                                 ("ben.ode@example.edu", "Ben Ode", "harbor-survey"),
                                 ("cy.park@example.edu", "Cy Park", "harbor-survey"),
                                 ("owner@example.edu", "Pat Owner", "harbor-survey"),
                                 ("owner@example.edu", "Pat Owner", "lab-move"),
                                 ("owner@example.edu", "Pat Owner", "retreat-2027")]:
        run("add-person", "--email", email, "--name", name)
        run("link-person", "--project", project, "--email", email)
    return run


def _conn(ea: Path):
    return ps._get_db(ea / "state" / "obligations-ledger.db")


def test_a_transcript_whose_speakers_are_one_projects_people_files_there(ea):
    _store(ea)
    text = VTT.replace("Ben Ode: Thanks, bye.", "Cy Park: Thanks, bye.")
    info = fi.inspect(drop(ea, "call.vtt", text), "call.vtt", ea_dir=ea)
    d = fi.match(info, conn=_conn(ea))
    assert (d["confidence"], d["project"]) == ("high", "harbor-survey")
    assert "member" in d["by"] and fi.why(["member", "name"]) == "its name and its people"


def test_two_people_alone_ask_and_the_owner_never_counts(ea):
    """Two speakers of one project score 2: the match asks. The owner,
    who is in every project and speaks in every meeting, is taken out, so
    he never tips a file into a project."""
    _store(ea)
    text = ("00:00:05 Ana Ruiz: Hello.\n00:00:09 Pat Owner: Hi.\n"
            "00:00:15 Ana Ruiz: Plan?\n00:00:21 Pat Owner: Yes.\n")
    info = fi.inspect(drop(ea, "sync.txt", text), "sync.txt", ea_dir=ea)
    assert info["kind"] == "transcript"
    with_owner = fi.match(info, conn=_conn(ea))
    without = fi.match(info, exclude=["Pat Owner"], conn=_conn(ea))
    assert without["confidence"] == "ask"
    assert [c["id"] for c in without["candidates"]] == ["harbor-survey"]
    assert {c["id"] for c in with_owner["candidates"]} >= {"lab-move", "retreat-2027"}


@pytest.mark.parametrize("name,text,typed,confidence,project,offered", [
    # the project's alias in the title files it
    ("memo.txt", "Bench Shuffle plan\n\nBoxes arrive on Monday.\n", "", "high", "lab-move", []),
    # a memo that names no project asks, with no choices but the menu
    ("note.txt", "Parking changes\n\nThe east lot closes in January.\n", "", "ask", "", []),
    # two projects named equally: ask, with both
    ("both.txt", "Bench Shuffle and Cedar Lodge\n\nDates for both.\n", "", "ask", "",
     ["lab-move", "retreat-2027"]),
    # words typed with the drop count
    ("scan.txt", "Boxes and labels.\n", "for the bench shuffle", "high", "lab-move", []),
])
def test_a_document_files_only_on_a_clear_match(ea, name, text, typed, confidence, project, offered):
    _store(ea)
    info = fi.inspect(drop(ea, name, text), name, ea_dir=ea)
    d = fi.match(info, typed=typed, conn=_conn(ea))
    assert (d["confidence"], d["project"]) == (confidence, project), d
    assert sorted(c["id"] for c in d["candidates"]) == sorted(offered)


def test_the_salient_part_is_the_name_the_words_the_speakers_and_the_head(ea):
    info = {"name": "20261206-101500_harbor_notes.v2.txt", "speakers": ["Ana Ruiz", "Speaker 2"],
            "title": "Boat dates", "head": "x" * (fi.HEAD_CHARS + 50)}
    text = fi.salient(info, "fyi")
    assert text.startswith("harbor notes v2\nfyi\nAna Ruiz\nBoat dates\n")
    assert "Speaker 2" not in text and "20261206" not in text


# ── the record ────────────────────────────────────────────────────────

def test_a_file_moves_with_its_journal_entries_and_ledger_rows(ea):
    run = _store(ea)
    p = drop(ea, "call.vtt", VTT)
    filed = run("file-document", "--path", str(p), "--project", "harbor-survey",
                "--kind", "transcript", "--gist", "A meeting transcript.")
    fid = filed["id"]
    run("journal", "--project", "harbor-survey", "--kind", "decision", "--file-id", str(fid),
        "--text", "Boat week is the 14th.")
    run("journal", "--project", "harbor-survey", "--text", "An entry of its own.")
    env = dict(os.environ, EA_DIR=str(ea))
    out = subprocess.run([sys.executable, LEDGER, "add", "--id", "permit-form", "--type", "task",
                          "--description", "Send the permit form", "--closes-on", "manual",
                          "--project", "harbor-survey", "--set", f"source_file={fid}"],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stdout + out.stderr
    pack = run("pack", "--project", "harbor-survey")
    assert "Files the user dropped" in pack["brief"]
    assert f"call.vtt (transcript): A meeting transcript. [{p}]" in pack["brief"]
    moved = run("move-file", "--id", str(fid), "--project", "lab-move", "--quote", "wrong project")
    assert (moved["from"], moved["to"], moved["journal"], moved["rows"]) == \
        ("harbor-survey", "lab-move", 1, ["permit-form"])
    lab = run("pack", "--project", "lab-move")["brief"]
    assert "Boat week is the 14th." in lab and "permit-form" in lab and "call.vtt" in lab
    harbor = run("pack", "--project", "harbor-survey")["brief"]
    assert "Boat week" not in harbor and "An entry of its own." in harbor and "call.vtt" not in harbor
    gone = run("move-file", "--id", str(fid), "--project", "none")
    assert (gone["to"], gone["journal"]) == ("", 1)
    assert "Boat week" not in run("pack", "--project", "lab-move")["brief"]
    assert [f["id"] for f in run("files", "--project", "none")] == [fid]


def test_files_lists_by_project_day_and_words_and_a_meeting_links(ea):
    run = _store(ea)
    a = run("file-document", "--path", str(drop(ea, "a.txt", "x")), "--project", "lab-move",
            "--gist", "Bench plan")["id"]
    b = run("file-document", "--path", str(drop(ea, "b.vtt", VTT)), "--kind", "transcript",
            "--gist", "A meeting transcript")["id"]
    assert [f["id"] for f in run("files")] == [b, a]
    assert [f["id"] for f in run("files", "--project", "lab-move")] == [a]
    assert [f["id"] for f in run("files", "--query", "bench")] == [a]
    assert run("files", "--since", "2999-01-01") == []
    run("link-file", "--id", str(b), "--event-id", "AAMkAD-made-up=", "--event-title", "Boat sync")
    assert [f["id"] for f in run("files", "--query", "boat sync")] == [b]
    out = subprocess.run([sys.executable, STORE, "journal", "--project", "lab-move", "--text", "x",
                          "--file-id", "999"], capture_output=True, text=True,
                         env=dict(os.environ, EA_DIR=str(ea)))
    assert out.returncode == 1 and "no file 999" in out.stdout
    conn = _conn(ea)
    assert ps.file_document(conn, path=str(ea / "uploads" / "c.txt"), project="nope")["ok"] is False
    assert ps.link_file_event(conn, a, "two words")["ok"] is False


# ── run as the resident ───────────────────────────────────────────────

class _Done:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_an_owner_process_reads_the_file_in_a_child_as_the_resident(ea):
    seen = {}
    uploads = ea / "uploads"
    answer = {"kind": "transcript", "readable": True, "speakers": ["Ana Ruiz", 7], "gist": "g",
              "duration_s": 60, "head": "Ana Ruiz: hi", "extra": "dropped",
              "text_path": str(uploads / "call.vtt.turns.txt")}

    def runner(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return _Done(0, json.dumps(answer))
    resident = {"user": "resident-user", "home": "/home/resident", "ea_dir": str(ea),
                "path_env": "/usr/bin:/bin"}
    info = fi.inspect_file(uploads / "call.vtt", "call.vtt", resident=resident, uploads=uploads,
                           runner=runner)
    cmd = seen["cmd"]
    assert cmd[:4] == ["sudo", "-n", "-u", "resident-user"]
    assert cmd[cmd.index("python3") + 1] == "-I"
    assert "/home/resident/ea-system/preprocessor/file_intake.py" in cmd
    assert f"--path={uploads / 'call.vtt'}" in cmd and "--name=call.vtt" in cmd
    assert seen["kw"]["cwd"] == "/" and seen["kw"]["timeout"] == fi.INSPECT_TIMEOUT_S
    assert info["speakers"] == ["Ana Ruiz"] and "extra" not in info
    assert info["text_path"] == str(uploads / "call.vtt.turns.txt")
    # what the child says is data: a path outside the uploads, a kind of its own
    bad = dict(answer, kind="script", text_path="/home/owner/.ssh/id_rsa.turns.txt")
    info = fi.inspect_file(uploads / "x", "x", resident=resident, uploads=uploads,
                           runner=lambda cmd, **kw: _Done(0, json.dumps(bad)))
    assert (info["kind"], info["text_path"]) == ("unknown", "")
    failed = fi.inspect_file(uploads / "x", "x", resident=resident, uploads=uploads,
                             runner=lambda cmd, **kw: _Done(1, "", "Traceback\nValueError: made-up"))
    assert not failed["readable"] and failed["error"] == "the reader stopped (ValueError: made-up)"
    junk = fi.inspect_file(uploads / "x", "x", resident=resident, uploads=uploads,
                           runner=lambda cmd, **kw: _Done(0, "not json"))
    assert not junk["readable"] and junk["error"] == "the reader gave no answer"


def test_the_cli_prints_the_inspection(ea):
    p = drop(ea, "call.vtt", VTT)
    out = subprocess.run([sys.executable, "-I", str(ROOT / "preprocessor" / "file_intake.py"),
                          "inspect", f"--path={p}", "--name=call.vtt", "--clean"],
                         capture_output=True, text=True, env=dict(os.environ, EA_DIR=str(ea)))
    info = json.loads(out.stdout)
    assert info["kind"] == "transcript" and Path(info["text_path"]).is_file()


def test_the_meeting_hint_reads_the_file_name_then_the_drop_time():
    dropped = datetime(2026, 12, 6, 21, 3, tzinfo=timezone.utc)
    zoom = fi.meeting_hint("20261206-140300_GMT20261205-170102_Recording.transcript.vtt", dropped, 2525)
    began = datetime(2026, 12, 5, 17, 1, 2, tzinfo=timezone.utc).astimezone()
    assert zoom.startswith(f"The file name says it began at {began:%Y-%m-%d %H:%M}")
    assert zoom.endswith("It runs about 42 minutes.")
    assert fi.meeting_hint("2026-12-05 10.00.12 Weekly sync.txt", dropped) == \
        "The file name carries the date 2026-12-05 10:00."
    plain = fi.meeting_hint("call.vtt", dropped)
    assert plain.startswith(f"It was dropped at {dropped.astimezone():%Y-%m-%d %H:%M}")
