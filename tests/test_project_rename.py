"""A project and its room are renamed together, through one function with
two doors (preprocessor/project_rename.py).

Door 1: the owner renames a project room in the chat app (the web app's
room menu here); the project's display name follows the room, the registry
and the owner room record follow, and a room name that only re-slugs the
display name keeps it. Door 2: the assistant stages pending-rename.json;
the bot renames the project and its room after the turn and posts one
line that names the project, never its id. Both doors share the checks: a
name another room holds fails as a whole, an unknown project is refused,
and a second rename to the same name changes nothing. A rename a stop cut
short is finished from its owner-private intent at the next tick. A
session room and an unregistered room keep today's behaviour.
`update-project --name` on a project with a room is refused and names the
staged file; on a project with no room it renames and keeps the old name as
an alias.

The bot's functions are exec'd from its source into a namespace over a
real web chat, the real room registry, the real owner room record and the
real project store, each in a temporary directory, as
tests/test_web_rooms.py does."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))
# The preprocessor modules fix their paths from EA_DIR on import: a scratch
# tree of this file's own, never the live one.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-rename-")
import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()

LOGIN = "owner@example.test"
SID = "5f0c2a9e-7b1d-4c3e-9a8f-0d1e2f3a4b5c"


def _fn_body(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    end = BOT_SRC.index("\ndef ", start + 1)
    return re.sub(r"\n@[^\n]*\s*$", "\n", BOT_SRC[start:end])


def _stmt(name: str) -> str:
    start = BOT_SRC.index(f"\n{name} = ") + 1
    lines = BOT_SRC[start:].split("\n")
    out = [lines[0]]
    for line in lines[1:]:
        if line and not line[0].isspace():
            break
        out.append(line)
    return "\n".join(out)


class _Log:
    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        return lambda msg, *a, **k: self.lines.append((level, str(msg)))


BOT_FNS = (
    "_rooms_on", "_core_room_names", "_core_channel", "_owned_room", "_room_members_ok",
    "_channel_scope", "_owner_dm_channels", "_owner_destination", "_record_owner_room",
    "_untrusted_room_text", "_room_not_permitted_text", "_unregistered_own_room",
    "_post_room_intro", "_open_project_channel", "_one_room_at_a_time", "_home_rooms_changed",
    "_rename_project", "_project_renamed", "_rename_project_action", "_finish_project_renames",
    "on_message", "_project_opening_post",
)


def _web(tmp_path):
    from preprocessor.chat.web_frontend import WebFrontend
    fe = WebFrontend.from_config({"port": 0, "tailscale_login": LOGIN,
                                  "public_url": "https://host.example.test/chat"},
                                 store_path=tmp_path / "webchat" / "webchat.sqlite",
                                 webui_dir=tmp_path / "webui", trusted_config=True)
    fe.poll_s = fe.pair_delay_s = 0.02
    return fe


def _add(store, pid: str, name: str) -> None:
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        rc = store.cmd_add_project(argparse.Namespace(
            id=pid, name=name, domain="work", kind=None, status="active", parent=None,
            summary="", next_actions="", aliases="", horizon="project"))
    assert rc == 0


@pytest.fixture
def bot(tmp_path, monkeypatch):
    """A namespace of the bot's room and rename functions over a started web
    chat, with the registry, the owner room record and the project store in
    `tmp_path`. Two projects: `hbr-07` (Harbor survey) and `cst-02`
    (Coastal mapping)."""
    from preprocessor import brand, chat, ea_channels, ea_config, owner_rooms, project_rename
    from preprocessor import project_store
    import ea_channels as bare_channels
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    (tmp_path / "config").mkdir()
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(ea_config, "CONFIG_FILE", tmp_path / "config" / "ea-config.json")
    (tmp_path / "config" / "ea-config.json").write_text(
        json.dumps({"profile": "collaborator", "profile_version": 2}))
    registry = tmp_path / "config" / "ea-channels.json"
    for mod in (ea_channels, bare_channels):
        monkeypatch.setattr(mod, "REGISTRY", registry)
    monkeypatch.setattr(project_store, "DB_PATH", tmp_path / "state" / "obligations-ledger.db")
    _add(project_store, "hbr-07", "Harbor survey")
    _add(project_store, "cst-02", "Coastal mapping")
    fe = _web(tmp_path)
    fe.start()
    log = _Log()
    homes: list = []

    def resolve(q):
        row = project_store._project(project_store._get_db(), q)
        return (q, row["name"], []) if row else ("", "", [])

    ns = {"json": json, "re": re, "time": time, "uuid": __import__("uuid"),
          "dataclasses": dataclasses, "log": log, "FRONTEND": fe, "_chat": chat, "_brand": brand,
          "CHANNEL_ID": fe.main_channel, "SCHED_CHANNEL_ID": fe.sched_channel,
          "OWNER_USER_ID": fe.owner_id, "BOT_USER_ID_CELL": [fe.bot_user_id],
          "EA_DIR": tmp_path, "_CHANNEL_SCOPE_CACHE": {}, "ROOM_MEMBERS_TTL_S": 300,
          "_ROOM_MEMBERS_CACHE": {}, "_owner_rooms": owner_rooms,
          "_resolve_dm_channel": lambda: fe.dm_channel(fe.owner_id),
          "_resolve_project_candidates": resolve,
          "_journal_room_note": lambda pid, text: None,
          "_publish_home": lambda: homes.append(1),
          "_dashboard_project_url": lambda pid: "",
          "_room_picker": lambda *a: {"ok": True, "picker": True, "text": "picker"},
          "threading": types.SimpleNamespace(Thread=threading.Thread, Lock=threading.Lock),
          "_last_message_lock": threading.Lock(), "_last_message_time": 0.0,
          "_active_lock": threading.Lock(), "_active_threads": set(),
          "_is_bot_command": lambda t: False, "handle_message_async": lambda *a: None}
    exec(compile(_stmt("_ROOM_OPEN_LOCK"), "ea-chat-bot.py[_ROOM_OPEN_LOCK]", "exec"), ns)
    exec(compile(_stmt("ROOMS_OFF_TEXT"), "ea-chat-bot.py[ROOMS_OFF_TEXT]", "exec"), ns)
    for name in BOT_FNS:
        exec(compile(_fn_body(name), f"ea-chat-bot.py[{name}]", "exec"), ns)
    ns["_open_project_channel"] = ns["_one_room_at_a_time"](ns["_open_project_channel"])
    fe.registry.event("message")(ns["on_message"])
    yield types.SimpleNamespace(ns=ns, fe=fe, store=project_store, channels=ea_channels,
                                owner_rooms=owner_rooms, rename=project_rename, log=log,
                                homes=homes)
    fe.stop()


def _room(b, pid: str) -> str:
    res = b.ns["_open_project_channel"]("main", "", "", pid)
    assert res["ok"] and res.get("opened"), res
    return res["room"]


def _project(b, pid: str) -> dict:
    return dict(b.store._project(b.store._get_db(), pid))


def _renamed_notes(b, pid: str) -> list[str]:
    return [r["text"] for r in b.store._get_db().execute(
        "SELECT text FROM project_events WHERE project_id=? AND text LIKE 'Renamed from %'",
        (pid,))]


def _thread(b, channel: str = "main") -> str:
    row, _ = b.fe.web_message(channel, "please rename the project", None)
    return row["thread_key"]


def _bot_lines(b, channel: str, thread_key: str) -> list[str]:
    """The bot's lines in a thread, in the Slack mrkdwn the bot wrote (the
    web chat stores bold as markdown's double asterisks)."""
    return [m["text"].replace("**", "*") for m in b.fe.store.thread(channel, thread_key)
            if m["author"] != "owner"]


def _room_lines(b, channel: str) -> list[str]:
    out = []
    for t in b.fe.store.threads(channel, 50):
        out += [m["text"] for m in b.fe.store.thread(channel, t["thread_key"])
                if m["author"] != "owner"]
    return out


# ── the names ────────────────────────────────────────────────────────

def test_a_room_is_named_by_the_rule_that_names_every_new_room(bot):
    """The rename's room name is the new-room rule (ea_channels.slug), cut
    to the chat app's limit, and _open_project_channel names a new room
    through the same helper."""
    from preprocessor import ea_channels, project_rename
    fe = types.SimpleNamespace(limits=types.SimpleNamespace(room_name_chars=12))
    assert project_rename.room_name_for("Harbor Survey 2027", bot.fe) == "ea-harbor-survey-2027"
    assert project_rename.room_name_for("Harbor Survey 2027", fe) == "ea-harbor-su"
    assert project_rename.room_name_for("Harbor", fe) == ea_channels.slug("Harbor", max_len=12)
    no_limit = types.SimpleNamespace(limits=types.SimpleNamespace(room_name_chars=0))
    assert project_rename.room_name_for("Harbor", no_limit) == "ea-harbor"
    assert "_project_rename.room_name_for(name.lstrip(\"#\") if name else pid, FRONTEND)" \
        in _fn_body("_open_project_channel")
    assert "_ea_channels.slug(" not in _fn_body("_open_project_channel")


def test_a_display_name_follows_a_room_name():
    from preprocessor.project_rename import display_name_from_room as follow
    # a slug: dashes read as spaces, the current name's case kept, first letter capital
    assert follow("ea-nsf-harbor-survey", "NSF Harbor") == "NSF Harbor survey"
    assert follow("ea-tide-gauges", "Harbor survey") == "Tide gauges"
    assert follow("#ea-harbor_survey_2027", "Harbor survey") == "Harbor survey 2027"
    # typed with spaces: his words as typed
    assert follow("Coastal Mapping 2027", "Coastal mapping") == "Coastal Mapping 2027"
    assert follow("ea-Coastal Plan", "x") == "Coastal Plan"
    # only a re-slug of the current name: the display name stays
    assert follow("ea-nsf-harbor-survey", "NSF Harbor Survey") == "NSF Harbor Survey"
    assert follow("nsf harbor survey", "NSF Harbor Survey") == "NSF Harbor Survey"
    assert follow("", "Harbor survey") == "Harbor survey"
    assert follow("ea-", "Harbor survey") == "Harbor survey"


# ── door 2: chat ─────────────────────────────────────────────────────

def test_a_staged_rename_renames_the_project_and_its_room_and_says_so(bot):
    cid = _room(bot, "hbr-07")
    assert bot.fe.store.channel(cid)["name"] == "ea-hbr-07"
    key = _thread(bot)
    bot.homes.clear()
    bot.ns["_rename_project_action"]("main", key, {"project": "hbr-07",
                                                   "name": "Harbor Survey 2027"})
    assert bot.fe.store.channel(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.fe.store.channel(cid)["description"] == "Tacitus project channel: Harbor Survey 2027"
    assert bot.channels.scope_of(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.owner_rooms.get(cid)["name"] == "ea-harbor-survey-2027"
    row = _project(bot, "hbr-07")
    assert row["name"] == "Harbor Survey 2027" and row["id"] == "hbr-07"
    assert "Harbor survey" in row["aliases"].split(",")
    assert _renamed_notes(bot, "hbr-07") == ["Renamed from Harbor survey to Harbor Survey 2027"]
    # match still finds the project by its old name
    assert [h["id"] for h in bot.store.match_projects("news on the harbor survey")][:1] == ["hbr-07"]
    lines = _bot_lines(bot, "main", key)
    assert len(lines) == 1, lines
    assert lines[0].startswith(":file_folder: The project is now called *Harbor Survey 2027*.")
    assert "#ea-harbor-survey-2027" in lines[0] and "hbr-07" not in lines[0]
    # the room is served under its id as before, and Home was told
    assert bot.ns["_channel_scope"](cid)["project"] == "hbr-07"
    assert bot.homes and not bot.rename.pending()


def test_a_second_rename_to_the_same_name_changes_nothing(bot):
    cid = _room(bot, "hbr-07")
    calls = []
    real = bot.fe.rename
    bot.fe.rename = lambda channel, name: (calls.append(name), real(channel, name))[1]
    key = _thread(bot)
    act = {"project": "hbr-07", "name": "Harbor Survey 2027"}
    bot.ns["_rename_project_action"]("main", key, dict(act))
    aliases = _project(bot, "hbr-07")["aliases"]
    bot.homes.clear()
    bot.ns["_rename_project_action"]("main", key, dict(act))
    assert calls == ["ea-harbor-survey-2027"]
    assert _project(bot, "hbr-07")["aliases"] == aliases
    assert len(_renamed_notes(bot, "hbr-07")) == 1
    assert not bot.homes
    assert _bot_lines(bot, "main", key)[-1].startswith(
        ":file_folder: The project is already called *Harbor Survey 2027*.")
    assert bot.fe.store.channel(cid)["name"] == "ea-harbor-survey-2027"


def test_a_name_another_room_holds_fails_as_a_whole(bot):
    hbr = _room(bot, "hbr-07")
    cst = _room(bot, "cst-02")
    key = _thread(bot)
    # another project's room holds the name (the registry knows it)
    bot.ns["_rename_project_action"]("main", key, {"project": "cst-02", "name": "HBR 07"})
    assert _bot_lines(bot, "main", key)[-1] == (
        ":x: Another room already has the name #ea-hbr-07. Nothing changed. "
        "Choose a different name.")
    # a room the registry does not know holds it (the chat app refuses)
    bot.fe.create_private_room("ea-tide-gauges")
    bot.ns["_rename_project_action"]("main", key, {"project": "cst-02", "name": "Tide Gauges"})
    assert _bot_lines(bot, "main", key)[-1].startswith(
        ":x: Another room already has the name #ea-tide-gauges. Nothing changed.")
    assert _project(bot, "cst-02")["name"] == "Coastal mapping"
    assert _project(bot, "cst-02")["aliases"] == ""
    assert bot.fe.store.channel(cst)["name"] == "ea-cst-02"
    assert bot.channels.scope_of(cst)["name"] == "ea-cst-02"
    assert bot.owner_rooms.get(cst)["name"] == "ea-cst-02"
    assert bot.fe.store.channel(hbr)["name"] == "ea-hbr-07"
    assert _renamed_notes(bot, "cst-02") == [] and not bot.rename.pending()


def test_a_staged_rename_for_an_unknown_project_is_refused(bot):
    cid = _room(bot, "hbr-07")
    key = _thread(bot)
    bot.ns["_rename_project_action"]("main", key, {"project": "no-such-project",
                                                   "name": "Harbor Survey 2027"})
    bot.ns["_rename_project_action"]("main", key, {"name": "Harbor Survey 2027"})
    bot.ns["_rename_project_action"]("main", key, {"project": "hbr-07", "name": "  "})
    assert _bot_lines(bot, "main", key) == [
        ":x: I did not find that project. Nothing changed.",
        ":x: The rename named no project. Nothing changed.",
        ":x: The new name is empty. Nothing changed."]
    assert _project(bot, "hbr-07")["name"] == "Harbor survey"
    assert bot.fe.store.channel(cid)["name"] == "ea-hbr-07"
    assert not bot.rename.pending()


def test_a_project_with_no_room_is_renamed_alone(bot):
    key = _thread(bot)
    bot.ns["_rename_project_action"]("main", key, {"project": "cst-02",
                                                   "name": "Coastal Mapping 2027"})
    assert _project(bot, "cst-02")["name"] == "Coastal Mapping 2027"
    assert _bot_lines(bot, "main", key) == [
        ":file_folder: The project is now called *Coastal Mapping 2027*."]
    assert bot.channels.for_project("cst-02") == []


def test_a_registered_room_the_owner_record_does_not_name_is_never_renamed(bot):
    """The registry is ea-bot space: a row naming a room the bot did not
    create for the owner gets no rename; the project's name still changes."""
    other = bot.fe.create_private_room("ea-other-room").id
    bot.channels.register(other, "cst-02", "ea-other-room", kind="project")
    key = _thread(bot)
    bot.ns["_rename_project_action"]("main", key, {"project": "cst-02", "name": "Coastal Plan"})
    assert bot.fe.store.channel(other)["name"] == "ea-other-room"
    assert bot.channels.scope_of(other)["name"] == "ea-other-room"
    assert _project(bot, "cst-02")["name"] == "Coastal Plan"


def test_shadow_mode_renames_the_primarys_room_and_the_mirror(bot, tmp_path):
    """Slack primary, web mirror: the staged rename renames the channel on
    the primary through the composite, and the mirror's row follows."""
    from preprocessor.chat.memory_frontend import MemoryFrontend
    from preprocessor.chat.shadow_frontend import ShadowFrontend
    from preprocessor.chat.types import RoomRef

    class SlackLike(MemoryFrontend):
        name = "slack"

        def create_private_room(self, name, description=""):
            room = super().create_private_room(name, description)
            cid = f"C0ROOM{40 + len(self.created_rooms)}"
            self.rooms[cid] = self.rooms.pop(room.id)
            self.rooms[cid].id = cid
            return RoomRef(cid, name, f"https://x.slack.example/archives/{cid}")

        def rename(self, channel, name):
            self._room(channel).name = name

    primary = SlackLike()
    web = _web(tmp_path / "shadow")
    composite = ShadowFrontend(primary, web)
    bot.ns.update({"FRONTEND": composite, "CHANNEL_ID": composite.main_channel,
                   "OWNER_USER_ID": composite.owner_id,
                   "BOT_USER_ID_CELL": [composite.bot_user_id], "_resolve_dm_channel": lambda: "D_OWNER"})
    try:
        cid = _room(bot, "hbr-07")
        bot.ns["_rename_project_action"]("C_MAIN", "", {"project": "hbr-07",
                                                        "name": "Harbor Survey 2027"})
        assert primary.rooms[cid].name == "ea-harbor-survey-2027"
        assert web.store.channel(cid)["name"] == "ea-harbor-survey-2027"
        assert bot.channels.scope_of(cid)["name"] == "ea-harbor-survey-2027"
        assert _project(bot, "hbr-07")["name"] == "Harbor Survey 2027"
    finally:
        web.stop()


# ── door 1: the room menu ────────────────────────────────────────────

def test_a_project_room_renamed_in_the_app_renames_its_project(bot):
    cid = _room(bot, "hbr-07")
    before = _room_lines(bot, cid)
    row, after = bot.fe.web_rename(cid, "ea-harbor-survey-2027")
    assert row["name"] == "ea-harbor-survey-2027" and after is not None
    after()  # the HTTP route runs it once the answer is sent
    assert _project(bot, "hbr-07")["name"] == "Harbor survey 2027"
    assert "Harbor survey" in _project(bot, "hbr-07")["aliases"].split(",")
    assert bot.channels.scope_of(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.owner_rooms.get(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.ns["_channel_scope"](cid)["project"] == "hbr-07"
    # his words, typed with spaces, are the project's name as typed
    row, after = bot.fe.web_rename(cid, "Harbor Survey Phase 2")
    after()
    assert _project(bot, "hbr-07")["name"] == "Harbor Survey Phase 2"
    assert bot.channels.scope_of(cid)["name"] == "Harbor Survey Phase 2"
    assert bot.fe.store.channel(cid)["name"] == "Harbor Survey Phase 2"
    # the rename is not a message: no line in the room
    assert _room_lines(bot, cid) == before
    assert not bot.rename.pending()


def test_a_room_renamed_to_its_project_name_re_slugged_keeps_the_name(bot):
    from preprocessor import project_store
    conn = project_store._get_db()
    project_store.rename_project(conn, "hbr-07", "NSF Harbor Survey")
    cid = _room(bot, "hbr-07")
    _, after = bot.fe.web_rename(cid, "ea-nsf-harbor-survey")
    after()
    assert _project(bot, "hbr-07")["name"] == "NSF Harbor Survey"
    assert bot.channels.scope_of(cid)["name"] == "ea-nsf-harbor-survey"
    assert bot.owner_rooms.get(cid)["name"] == "ea-nsf-harbor-survey"
    assert len(_renamed_notes(bot, "hbr-07")) == 1


def test_a_session_room_and_an_unknown_room_keep_todays_rename(bot):
    from preprocessor import ea_channels
    room = bot.fe.create_private_room("tmp-5f0c2a9e")
    bot.owner_rooms.record(room.id, name="tmp-5f0c2a9e", kind="session")
    ea_channels.register(room.id, session_id=SID, name="tmp-5f0c2a9e", kind="session")
    _, after = bot.fe.web_rename(room.id, "tmp-planning")
    after()
    assert ea_channels.scope_of(room.id)["name"] == "tmp-planning"
    assert bot.owner_rooms.get(room.id)["name"] == "tmp-planning"
    assert [_project(bot, p)["name"] for p in ("hbr-07", "cst-02")] == ["Harbor survey",
                                                                        "Coastal mapping"]
    # a room the registry does not name: nothing follows a rename of it
    loose = bot.fe.create_private_room("ea-loose").id
    _, after = bot.fe.web_rename(loose, "ea-coastal-mapping")
    after()
    assert ea_channels.scope_of(loose) is None
    assert _project(bot, "cst-02")["name"] == "Coastal mapping"
    assert not bot.rename.pending()


# ── a stop in the middle ─────────────────────────────────────────────

def test_a_rename_cut_short_is_finished_at_the_next_tick(bot, monkeypatch):
    from preprocessor import ea_channels
    cid = _room(bot, "hbr-07")
    key = _thread(bot)
    real = ea_channels.rename
    monkeypatch.setattr(ea_channels, "rename",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    bot.ns["_rename_project_action"]("main", key, {"project": "hbr-07",
                                                   "name": "Harbor Survey 2027"})
    assert _bot_lines(bot, "main", key)[-1] == (
        ":warning: The rename stopped before the end. I will finish it in the next 10 minutes.")
    # the chat room took it; the registry and the store wait
    assert bot.fe.store.channel(cid)["name"] == "ea-harbor-survey-2027"
    assert ea_channels.scope_of(cid)["name"] == "ea-hbr-07"
    assert _project(bot, "hbr-07")["name"] == "Harbor survey"
    intent = bot.rename.pending()["hbr-07"]
    assert (intent["name"], intent["room_name"], intent["channel"], intent["old_name"]) == (
        "Harbor Survey 2027", "ea-harbor-survey-2027", cid, "Harbor survey")
    monkeypatch.setattr(ea_channels, "rename", real)
    bot.ns["_finish_project_renames"]()
    assert ea_channels.scope_of(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.owner_rooms.get(cid)["name"] == "ea-harbor-survey-2027"
    row = _project(bot, "hbr-07")
    assert row["name"] == "Harbor Survey 2027" and "Harbor survey" in row["aliases"].split(",")
    assert not bot.rename.pending()
    # the tick after finds nothing to do
    bot.ns["_finish_project_renames"]()
    assert len(_renamed_notes(bot, "hbr-07")) == 1


def test_an_intent_with_nothing_done_yet_is_carried_out_in_full(bot):
    """A stop right after the intent was written: the next start renames
    the chat room too."""
    cid = _room(bot, "hbr-07")
    bot.rename._put_intent("hbr-07", {"name": "Harbor Survey 2027",
                                      "room_name": "ea-harbor-survey-2027", "channel": cid,
                                      "old_name": "Harbor survey", "source": "chat", "at": 1})
    bot.ns["_finish_project_renames"]()
    assert bot.fe.store.channel(cid)["name"] == "ea-harbor-survey-2027"
    assert bot.channels.scope_of(cid)["name"] == "ea-harbor-survey-2027"
    assert _project(bot, "hbr-07")["name"] == "Harbor Survey 2027"
    assert not bot.rename.pending()


def test_the_repair_runs_at_start_and_on_every_hygiene_tick():
    loop = _fn_body("_room_hygiene_loop")
    assert loop.index("_finish_project_renames()") < loop.index("_room_hygiene_pass()")
    assert "threading.Thread(target=_room_hygiene_loop, daemon=True).start()" in BOT_SRC


# ── the header post and the wiring ───────────────────────────────────

def test_the_rooms_header_post_shows_the_name_not_the_id(bot):
    first = bot.ns["_project_opening_post"]("hbr-07").split("\n")[0]
    assert first == ":file_folder: *Harbor survey*  (work)"
    assert "{_brand.assistant()} project channel: {pname}\"[:250]" in _fn_body("_open_project_channel")
    assert "({pid})" not in _fn_body("_open_project_channel")


def test_the_staged_rename_is_wired_and_the_assistant_is_told():
    assert '("rename_project", "pending-rename.json")' in BOT_SRC
    assert 'elif kind == "rename_project":\n        _rename_project_action(channel, thread_ts, act)' \
        in BOT_SRC
    assert 'if f[0] in ("open_channel", "rename_project"))' in BOT_SRC
    door1 = BOT_SRC[BOT_SRC.index('if msg.subtype == "channel_rename" and _scope is not None:'):]
    door1 = door1[:door1.index("    # Only a person's message")]
    assert '_rename_project(_scope["project"], room_name=new_name, channel=channel,' in door1
    import codex_turn
    assert "pending-rename.json" in codex_turn.STAGED_FILES
    core = " ".join((ROOT / "CLAUDE.md").read_text().split())
    assert "pending-rename.json" in core and "never ask the user to rename one" in core
    assert "renames it and its room" in core
    import prompt_logic
    assert prompt_logic.detect_needed_modules("please rename this project to Tide") >= {"projects"}
    assert len((ROOT / "CLAUDE.md").read_bytes()) <= 25000
    guide = " ".join((ROOT / "docs" / "ea" / "project-store.md").read_text().split())
    assert "pending-rename.json" in guide and "update-project --name" in guide
    primer = (ROOT / "preprocessor" / "resident_context.py").read_text()
    assert "pending-rename.json" in primer


# ── update-project --name ────────────────────────────────────────────

def _cli(ea_dir: Path, *argv) -> tuple[int, dict]:
    env = dict(os.environ, EA_DIR=str(ea_dir))
    p = subprocess.run([sys.executable, str(ROOT / "preprocessor" / "project_store.py"), *argv],
                       capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, json.loads(p.stdout)


def test_update_project_renames_a_project_with_no_room_and_refuses_one_with_a_room(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "state").mkdir()
    for pid, name in (("hbr-07", "Harbor survey"), ("cst-02", "Coastal mapping")):
        assert _cli(tmp_path, "add-project", "--id", pid, "--name", name,
                    "--domain", "work")[0] == 0
    (tmp_path / "config" / "ea-channels.json").write_text(json.dumps(
        {"r1": {"kind": "project", "project": "hbr-07", "name": "ea-hbr-07"}}))
    rc, out = _cli(tmp_path, "update-project", "--id", "hbr-07", "--name", "Harbor Survey 2027",
                   "--summary", "new summary")
    assert rc == 1 and "pending-rename.json" in out["error"] and "nothing changed" in out["error"]
    rc, got = _cli(tmp_path, "get", "--project", "hbr-07")
    assert got["name"] == "Harbor survey" and not got.get("summary")
    # the same name is no rename
    rc, out = _cli(tmp_path, "update-project", "--id", "hbr-07", "--name", "Harbor survey")
    assert rc == 0 and out["ok"]
    # no room: the name changes and the old name stays as an alias
    rc, out = _cli(tmp_path, "update-project", "--id", "cst-02", "--name", "Coastal Plan",
                   "--aliases", "CMAP")
    assert rc == 0 and out["ok"]
    rc, got = _cli(tmp_path, "get", "--project", "cst-02")
    assert got["name"] == "Coastal Plan" and got["aliases"] == "CMAP,Coastal mapping"
    rc, hits = _cli(tmp_path, "match", "--text", "the coastal mapping data")
    assert hits[0]["id"] == "cst-02"
    rc, out = _cli(tmp_path, "update-project", "--id", "cst-02", "--name", " ")
    assert rc == 1 and "empty" in out["error"]


def test_rename_project_keeps_one_alias_per_old_name(tmp_path, monkeypatch):
    from preprocessor import project_store
    monkeypatch.setattr(project_store, "DB_PATH", tmp_path / "ledger.db")
    _add(project_store, "hbr-07", "Harbor survey (phase 1), north")
    conn = project_store._get_db()
    out = project_store.rename_project(conn, "hbr-07", "Harbor Survey")
    assert out == {"changed": True, "old": "Harbor survey (phase 1), north",
                   "alias": "Harbor survey phase 1 north"}
    assert project_store.rename_project(conn, "hbr-07", "Harbor Survey")["changed"] is False
    # back and forth: each old name once, none twice
    project_store.rename_project(conn, "hbr-07", "Harbor survey phase 1 north")
    project_store.rename_project(conn, "hbr-07", "Harbor Survey")
    assert _project(types.SimpleNamespace(store=project_store), "hbr-07")["aliases"] == \
        "Harbor survey phase 1 north,Harbor Survey"
    with pytest.raises(KeyError):
        project_store.rename_project(conn, "no-such", "X")
    with pytest.raises(ValueError):
        project_store.rename_project(conn, "hbr-07", "  ")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
