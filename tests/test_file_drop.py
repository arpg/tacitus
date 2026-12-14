"""The bot's side of a file dropped with no conversation chosen
(preprocessor/chatbot/file_drop.py): one receipt per file in the
conversation the drop opened, filed only on a clear match, asked once
otherwise, a plain line for a file it cannot read; the owner's answer and
Wrong project; a transcript's one turn in its project's room or in the
drop's conversation. The front end, the room registry and the turn are
fakes; the project store and the reading are real. Every file and name
here is made up."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT))

from preprocessor import project_store as ps  # noqa: E402
from preprocessor.chat.types import ActionEvent, FileRef, InboundMessage, MessageRef  # noqa: E402
sys.path.insert(0, str(ROOT / "tests"))
import bot_source  # noqa: E402
bot_source.bind_private_state()  # a part this one imports makes a store's path as it loads
from preprocessor.chatbot import file_drop as fd  # noqa: E402

STORE = str(ROOT / "preprocessor" / "project_store.py")

VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
Ana Ruiz: Good morning. The boat dates first.

00:00:04.500 --> 00:00:09.000
<v Ben Okafor>We agreed on the week of the 14th.</v>

00:00:09.500 --> 00:00:14.000
Ana Ruiz: Good. Pat, can you send the permit form by Friday?

00:00:14.500 --> 00:00:20.000
Cy Parker: I will book the crew.

00:20:00.000 --> 00:20:05.000
Pat Owner: Yes, I will send it.
"""


class Front:
    """The front end as the part uses it: downloads, posts, reactions, mentions."""

    def __init__(self, files: dict):
        self.files, self.posts, self.cards, self.reacts, self.status = files, [], [], [], []
        self.n = 0

    def download(self, f, dest):
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        p = dest / f"20261206-101500_{f.name}"
        p.write_bytes(self.files[f.id])
        return str(p)

    def react(self, channel, ts, name):
        self.reacts.append((ts, name))
        return True

    def _ref(self, channel, thread_ts):
        self.n += 1
        return MessageRef(channel, f"m{self.n}", thread_ts or f"t{self.n}")

    def post(self, channel, text, thread_ts=None, **kw):
        ref = self._ref(channel, thread_ts)
        self.posts.append({"channel": channel, "thread": thread_ts, "text": text, "id": ref.id})
        return ref

    def post_card(self, channel, card, thread_ts=None):
        ref = self._ref(channel, thread_ts)
        self.cards.append({"channel": channel, "thread": thread_ts, "card": card, "ref": ref})
        return ref

    def mention(self, cid):
        return f"#room-{cid}"


@pytest.fixture
def drop(tmp_path, monkeypatch):
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"name": "Pat Owner"}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(ps, "DB_PATH", ea / "state" / "obligations-ledger.db")

    def store(*argv):
        out = subprocess.run([sys.executable, STORE, *argv], capture_output=True, text=True,
                             env=dict(os.environ, EA_DIR=str(ea)))
        assert out.returncode == 0, out.stdout + out.stderr
        return json.loads(out.stdout)
    store("add-project", "--id", "harbor-survey", "--name", "Harbor survey", "--domain", "work")
    store("add-project", "--id", "lab-move", "--name", "Lab move", "--domain", "work",
          "--aliases", "Bench Shuffle")
    store("add-project", "--id", "retreat-2027", "--name", "Retreat 2027", "--domain", "work",
          "--aliases", "Cedar Lodge")
    for email, name, project in [("ana.ruiz@example.edu", "Ana Ruiz", "harbor-survey"),
                                 ("ben.okafor@example.edu", "Ben Okafor", "harbor-survey"),
                                 ("cy.parker@example.edu", "Cy Parker", "harbor-survey"),
                                 ("owner@example.edu", "Pat Owner", "lab-move")]:
        store("add-person", "--email", email, "--name", name)
        store("link-person", "--project", project, "--email", email)

    front = Front({})
    turns, scopes = [], {}
    rooms = {"on": True}
    monkeypatch.setattr(fd, "FRONTEND", front)
    monkeypatch.setattr(fd, "EA_DIR", ea)
    monkeypatch.setattr(fd, "EA_BOT_SCRIPT_DIR", Path("/home/resident/ea-system"))
    monkeypatch.setattr(fd, "_resident_text", lambda p: Path(p).read_text() if Path(p).exists() else None)
    monkeypatch.setattr(fd, "_rooms_on", lambda: rooms["on"])
    monkeypatch.setattr(fd, "_channel_scope", lambda cid: scopes.get(cid))
    monkeypatch.setattr(fd, "_swap_reaction", lambda ch, ts, a, b: front.reacts.append((ts, b)))
    monkeypatch.setattr(fd, "_replace_buttons_with_status",
                        lambda ch, mid, text: front.status.append((ch, mid, text)))
    monkeypatch.setattr(fd, "_post_card", lambda ch, card, thread_ts=None: front.post_card(ch, card, thread_ts))
    monkeypatch.setattr(fd, "_filedrop_resident", lambda: None)
    def turn(*a):  # the turn ends at once, and lets its message go, as the real one does
        turns.append(a)
        with fd._active_lock:
            fd._active_threads.discard(a[2])
    monkeypatch.setattr(fd, "handle_message_async", turn)

    class Thread:  # the turn and the intake run at once, here
        def __init__(self, target, args=(), daemon=None):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(fd.threading, "Thread", Thread)

    from preprocessor import ea_channels
    monkeypatch.setattr(ea_channels, "for_project",
                        lambda pid, path=None: [c for c, s in scopes.items() if s.get("project") == pid])

    class Drop:
        pass
    d = Drop()
    d.ea, d.front, d.turns, d.scopes, d.rooms, d.store = ea, front, turns, scopes, rooms, store

    def run(*named, typed=""):
        refs = []
        for i, (name, data) in enumerate(named):
            front.files[f"f{i}"] = data.encode() if isinstance(data, str) else data
            refs.append(FileRef(name=name, url=f"/api/files/f{i}", id=f"f{i}"))
        fd.filedrop_start("main", "t-drop", "w-drop", refs, typed)
        return ps.list_files(ps._get_db())
    d.run = run
    return d


def _ev(action_id, card_ref, value="", selected="", block_id=""):
    return ActionEvent(action_id=action_id, user_id="owner", card=card_ref, value=value,
                       selected=selected, block_id=block_id)


def test_only_a_marked_upload_is_an_intake():
    files = [FileRef(name="a.txt", url="/api/files/f1", id="f1")]
    assert fd.filedrop_is_intake(InboundMessage(channel="main", msg_id="w1", text="", user_id="o", posted_at=0.0,
                                                files=files, raw={"source": "web", "intake": True}))
    assert not fd.filedrop_is_intake(InboundMessage(channel="main", msg_id="w1", text="", user_id="o", posted_at=0.0,
                                                    files=files, raw={"source": "web"}))
    assert not fd.filedrop_is_intake(InboundMessage(channel="main", msg_id="w1", text="", user_id="o", posted_at=0.0,
                                                    raw={"source": "web", "intake": True}))


def test_a_transcript_of_one_projects_people_is_filed_and_read_in_its_room(drop):
    drop.scopes["room-1"] = {"project": "harbor-survey", "kind": "project"}
    (row,) = drop.run(("call.vtt", VTT))
    assert (row["project_id"], row["how"], row["kind"]) == ("harbor-survey", "match", "transcript")
    assert row["text_path"].endswith("call.vtt.turns.txt")
    (c,) = drop.front.cards
    card = c["card"]
    assert (c["channel"], c["thread"], card.kind, card.undo) == ("main", "t-drop", "file_filed", True)
    assert "call.vtt" in card.title and "Harbor survey" in card.title
    assert "Matched by its people." in card.lines
    assert any("I am reading it in #room-room-1" in line for line in card.lines)
    assert [(a.id, a.label) for a in card.actions] == [("filedrop_wrong", "Wrong project")]
    assert "call.vtt" in card.fallback_text and "Harbor survey" in card.fallback_text
    # the turn: one line opens a thread in the room, and the turn runs there
    seed = drop.front.posts[-1]
    assert seed["channel"] == "room-1" and seed["thread"] is None and "Reading" in seed["text"]
    ((channel, key, msg_ts, prompt, user, is_reply),) = drop.turns
    assert (channel, msg_ts, user, is_reply) == ("room-1", seed["id"], "file-drop", False)
    fid = row["id"]
    assert f"as file {fid}" in prompt and row["text_path"] in prompt
    assert (f"/home/resident/ea-system/preprocessor/project_store.py journal --project harbor-survey "
            f"--kind decision --file-id {fid}") in prompt
    assert f"--set source_file={fid} --project harbor-survey" in prompt
    assert "--closes-on manual" in prompt and "`waiting` row" in prompt
    assert f"project_store.py link-file --id {fid}" in prompt and "reads only" in prompt
    assert "five lines or fewer" in prompt and "Draft no mail" in prompt
    assert drop.front.reacts == [("w-drop", "eyes"), ("w-drop", "white_check_mark")]


def test_with_no_room_the_transcript_is_read_in_the_drops_conversation(drop):
    drop.rooms["on"] = False
    drop.scopes["room-1"] = {"project": "harbor-survey", "kind": "project"}
    drop.run(("call.vtt", VTT))
    assert any(line.startswith("I am reading it here") for line in drop.front.cards[0]["card"].lines)
    ((channel, key, _ts, _prompt, _user, is_reply),) = drop.turns
    assert (channel, key, is_reply) == ("main", "t-drop", True)


def test_no_clear_match_asks_once_and_files_nothing(drop):
    (row,) = drop.run(("parking.txt", "Parking changes\n\nThe east lot closes in January.\n"))
    assert (row["project_id"], row["how"]) == ("", "pending")
    (c,) = drop.front.cards
    card = c["card"]
    assert card.kind == "file_ask" and card.no_default and not card.undo
    assert card.title == ":file_folder: Which project is this file for?"  # no name on a lock screen
    assert "parking.txt" in card.lines[0] and "names no project I know" in " ".join(card.lines)
    assert [(a.id, a.label, a.value) for a in card.actions] == \
        [("filedrop_pick", "No project", {"f": row["id"], "p": ""})]
    assert {v for _l, v in card.select.options} == {"harbor-survey", "lab-move", "retreat-2027"}
    assert card.block_id == f"filedrop-pick::{row['id']}"
    assert drop.turns == []


def test_two_close_projects_are_both_offered_and_the_pick_files_it(drop):
    (row,) = drop.run(("dates.txt", "Bench Shuffle and Cedar Lodge\n\nDates for both.\n"))
    assert row["project_id"] == ""
    card = drop.front.cards[0]["card"]
    assert [a.label for a in card.actions] == ["Lab move", "Retreat 2027", "No project"]
    assert {v for _l, v in card.select.options} == {"harbor-survey"}
    ref = drop.front.cards[0]["ref"]
    fd.filedrop_pick(_ev("filedrop_pick", ref, card.actions[1].value))
    got = ps.get_file(ps._get_db(), row["id"])
    assert (got["project_id"], got["how"]) == ("retreat-2027", "owner")
    assert drop.front.status[-1][2].startswith(":file_folder: Filed ")
    assert "Retreat 2027" in drop.front.status[-1][2]


def test_a_transcript_that_waited_is_read_once_the_owner_picks(drop):
    """Two speakers alone score 2: the transcript asks first; the menu's
    pick files it and starts its turn, in the conversation when the
    project has no room."""
    text = VTT.replace("Cy Parker:", "Pat Owner:")
    (row,) = drop.run(("sync.vtt", text))
    assert row["project_id"] == "" and drop.turns == []
    c = drop.front.cards[0]
    fd.filedrop_pick_menu(_ev("filedrop_pick_menu", c["ref"], selected="harbor-survey",
                              block_id=c["card"].block_id))
    assert ps.get_file(ps._get_db(), row["id"])["project_id"] == "harbor-survey"
    ((channel, key, _ts, prompt, _user, is_reply),) = drop.turns
    assert (channel, key, is_reply) == ("main", c["ref"].thread_key, True)
    assert "--project harbor-survey" in prompt
    assert "I am reading it here" in drop.front.status[-1][2]


def test_no_project_keeps_the_file_and_the_turn_journals_nothing(drop):
    text = VTT.replace("Cy Parker:", "Pat Owner:")
    (row,) = drop.run(("sync.vtt", text))
    c = drop.front.cards[0]
    no = next(a for a in c["card"].actions if a.label == "No project")
    fd.filedrop_pick(_ev("filedrop_pick", c["ref"], no.value))
    assert ps.get_file(ps._get_db(), row["id"])["how"] == "owner"
    assert "Kept " in drop.front.status[-1][2] and "with no project" in drop.front.status[-1][2]
    prompt = drop.turns[0][3]
    assert "with no project" in prompt and "no project to journal under" in prompt
    assert "journal --project" not in prompt and "--project " not in prompt.split("2.", 1)[1].split("3.")[0]


def test_wrong_project_asks_again_and_moves_what_was_written_from_it(drop):
    drop.run(("call.vtt", VTT))
    row = ps.list_files(ps._get_db())[0]
    drop.store("journal", "--project", "harbor-survey", "--kind", "decision", "--file-id",
               str(row["id"]), "--text", "Boat week is the 14th.")
    filed = drop.front.cards[0]
    fd.filedrop_wrong(_ev("filedrop_wrong", filed["ref"], filed["card"].actions[0].value))
    assert drop.front.status[-1][2].endswith("choose its project below.")
    ask = drop.front.cards[-1]["card"]
    assert ask.kind == "file_ask" and "It is under *" in " ".join(ask.lines)
    assert "harbor-survey" not in {v for _l, v in ask.select.options}
    assert "harbor-survey" not in [a.value.get("p") for a in ask.actions]
    fd.filedrop_pick_menu(_ev("filedrop_pick_menu", drop.front.cards[-1]["ref"], selected="lab-move",
                              block_id=ask.block_id))
    assert ps.get_file(ps._get_db(), row["id"])["project_id"] == "lab-move"
    said = drop.front.status[-1][2]
    assert "1 journal entry and 0 ledger rows went with it." in said
    assert "Boat week" in ps.build_pack("lab-move")["brief"]
    assert len(drop.turns) == 1  # the transcript was read once, before the correction


def test_a_file_it_cannot_read_gets_a_plain_line_and_no_project(drop):
    (row,) = drop.run(("blob.bin", b"\x00\x01 made-up binary"))
    assert (row["project_id"], row["how"]) == ("", "none")
    assert row["gist"].startswith("Not read: ")
    assert drop.front.cards == [] and drop.turns == []
    (line,) = drop.front.posts
    assert line["thread"] == "t-drop" and line["text"].startswith(":warning: I could not read ")
    assert "nothing was filed" in line["text"]


def test_a_clear_document_is_filed_with_no_turn(drop):
    (row,) = drop.run(("plan.txt", "Bench Shuffle plan\n\nBoxes arrive on Monday.\n"),
                      ("more.txt", "Parking changes\n\nThe east lot closes.\n"))[1:]
    assert (row["project_id"], row["how"], row["kind"]) == ("lab-move", "match", "document")
    kinds = [c["card"].kind for c in drop.front.cards]
    assert kinds == ["file_filed", "file_ask"] and drop.turns == []
    assert not any("reading it" in line for line in drop.front.cards[0]["card"].lines)
