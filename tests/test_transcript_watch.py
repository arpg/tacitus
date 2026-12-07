"""Watched transcript folders (preprocessor/transcript_watch.py): the owner's
pass takes a stable meeting transcript once, copies that one file into the
assistant's uploads and offers it; a press imports or skips it. Every file,
name and meeting here is made up."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import owner_staged  # noqa: E402
import transcript_offer as to  # noqa: E402
import transcript_watch as tw  # noqa: E402

FIX = REPO / "tests" / "fixtures" / "transcripts"
UTC = timezone.utc


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An owner process with its own private dir, home and EA tree."""
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    home = tmp_path / "home"
    (home / "Documents" / "Zoom").mkdir(parents=True)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(tw, "_owner", lambda: True)
    monkeypatch.setattr(tw._owner_trust, "owner_home", lambda: home)
    monkeypatch.setattr(tw._owner_trust, "resident_roots", lambda *a: (ea.resolve(),))
    monkeypatch.setattr(tw, "SYSTEM_ROOTS", ("/etc", "/usr"))
    monkeypatch.setattr(tw, "_zone", lambda: UTC)
    monkeypatch.setattr(to, "_zone", lambda: UTC)
    monkeypatch.setattr(owner_staged, "STAGED_FILE", ea / "state" / "owner-staged.jsonl")
    monkeypatch.delitem(sys.modules, to.DROP_MODULE, raising=False)
    ns = types.SimpleNamespace(ea=ea, private=private, home=home, folder=home / "Documents" / "Zoom",
                               posts=[], now=time.time() + 120)
    ns.poster = lambda text: ns.posts.append(text) or True
    return ns


def _put(folder: Path, name: str, *, src: str | None = None, age_s: float = 600) -> Path:
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIX / (src or name), p)
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


def _tick(env, calendar=None, now=None):
    return tw.tick(now=now or env.now, calendar=calendar or (lambda lo, hi: []), poster=env.poster)


def _offers(env) -> dict:
    return to.read_index(env.ea)


def _inbox_files(env) -> list[Path]:
    base = env.ea / "uploads" / "transcripts"
    return sorted(p.relative_to(base) for p in base.rglob("*") if p.is_file())


# ── the copy boundary and the once-only rule ──────────────────────────

def test_one_transcript_is_copied_offered_once_and_nothing_else_leaves_the_folder(env):
    tw.add_folder(str(env.folder))
    vtt = _put(env.folder, "GMT20261204-210012_Recording.transcript.vtt")
    _put(env.folder, "notes.md")
    (env.folder / "budget-secrets.txt").write_text("account 0000, the code is hunter2\n" * 20)
    _put(env.folder, ".hidden/speaker-n.md", src="speaker-n.md")
    outside = env.home / "elsewhere.md"
    shutil.copyfile(FIX / "speaker-n.md", outside)
    (env.folder / "linked.md").symlink_to(outside)
    deep = _put(env.folder, "a/b/c/speaker-n.md", src="speaker-n.md")
    elsewhere = env.home / "elsewhere"
    _put(elsewhere, "web-transcript.txt")
    (env.folder / "linked-dir").symlink_to(elsewhere, target_is_directory=True)

    res = _tick(env)
    assert res["offers"] == 1 and not res["problems"]
    offers = _offers(env)
    assert len(offers) == 1
    (oid, offer), = offers.items()
    assert to.valid_id(oid) and offer["status"] == "offered" and offer["form"] == "webvtt"
    assert "source_path" not in offer and "folder" not in offer     # no owner path in the index
    assert _inbox_files(env) == sorted([Path(oid) / vtt.name, Path(oid) / "turns.json",
                                        Path("offers.json")])
    copied = env.ea / "uploads" / "transcripts" / oid / vtt.name
    assert copied.read_bytes() == vtt.read_bytes()
    turns = json.loads((copied.parent / "turns.json").read_text())
    assert turns[0]["speaker"] == "Wren Fairbanks"

    state = tw.load_state()
    assert state["files"][str(vtt)]["outcome"] == "offered"
    assert state["files"][str(env.folder / "notes.md")]["outcome"] == "not-transcript"
    assert str(env.folder / "linked.md") not in state["files"]
    assert not any(".hidden" in k for k in state["files"])
    assert str(deep) not in state["files"]                          # deeper than MAX_DEPTH
    assert not any("linked-dir" in k for k in state["files"])       # a linked folder is not entered
    assert len(env.posts) == 1 and "Import it?" in env.posts[0] and f"Ref: {oid}" in env.posts[0]

    assert _tick(env)["offers"] == 0 and len(env.posts) == 1        # once
    _put(env.folder, "copy of the same.vtt", src="GMT20261204-210012_Recording.transcript.vtt")
    assert _tick(env)["offers"] == 0                                # same content, other name
    assert tw.load_state()["files"][str(env.folder / "copy of the same.vtt")]["outcome"] == "duplicate"


def test_a_file_still_being_written_waits_for_a_quiet_minute(env):
    tw.add_folder(str(env.folder))
    p = env.folder / "web-transcript.txt"
    shutil.copyfile(FIX / "web-transcript.txt", p)          # its change time is now
    res = _tick(env, now=time.time())
    assert res["offers"] == 0 and res["waiting"] == 1 and not env.posts
    with p.open("a") as f:
        f.write("\nSpeaker 2  32:10\nBye.\n")
    assert _tick(env, now=time.time() + 30)["offers"] == 0
    assert _tick(env, now=time.time() + tw.STABLE_S + 5)["offers"] == 1


def test_a_partial_download_name_is_never_taken(env):
    tw.add_folder(str(env.folder))
    _put(env.folder, "GMT20261204-210012_Recording.transcript.vtt.crdownload",
         src="GMT20261204-210012_Recording.transcript.vtt")
    assert _tick(env)["seen"] == 0 and not _offers(env)


def test_a_folders_first_pass_leaves_older_files_alone(env):
    _put(env.folder, "speaker-n.md", age_s=3 * 86400)
    tw.add_folder(str(env.folder))
    assert _tick(env)["offers"] == 0
    assert tw.load_state()["files"][str(env.folder / "speaker-n.md")]["outcome"] == "before"
    _put(env.folder, "web-transcript.txt")
    assert _tick(env)["offers"] == 1


def test_a_changed_file_with_new_content_is_offered_again(env):
    tw.add_folder(str(env.folder))
    p = _put(env.folder, "speaker-n.md")
    assert _tick(env)["offers"] == 1
    with p.open("a") as f:
        f.write("\n**Speaker 1:** One more point about the budget.\n")
    t = time.time() - 600
    os.utime(p, (t, t))
    assert _tick(env)["offers"] == 1


# ── the offer: wording, the calendar, the batch ───────────────────────

def test_the_calendar_event_at_the_transcripts_time_names_the_meeting(env):
    tw.add_folder(str(env.folder))
    _put(env.folder, "GMT20261204-210012_Recording.transcript.vtt")
    events = [{"subject": "Lunch", "start": {"dateTime": "2026-12-04T18:00:00.0000000", "timeZone": "UTC"},
               "end": {"dateTime": "2026-12-04T19:00:00.0000000", "timeZone": "UTC"}},
              {"subject": "Sensor review", "start": {"dateTime": "2026-12-04T21:00:00.0000000",
                                                       "timeZone": "UTC"},
               "end": {"dateTime": "2026-12-04T21:45:00.0000000", "timeZone": "UTC"}}]
    _tick(env, calendar=lambda lo, hi: events)
    (offer,) = _offers(env).values()
    assert offer["meeting"]["subject"] == "Sensor review"
    assert offer["time_from"] == "name" and offer["start"].startswith("2026-12-04T21:00:12")
    assert env.posts[0].startswith(":page_facing_up: Sensor review, from 9:00 to 9:44 PM")


def test_a_transcript_known_only_by_its_saved_time_takes_the_meeting_that_just_ended(env):
    tw.add_folder(str(env.folder))
    p = _put(env.folder, "meta.json")                  # about 30 minutes, saved 10 minutes ago
    saved = datetime.fromtimestamp(p.stat().st_mtime, UTC)
    ev = {"subject": "Prototype check-in",
          "start": {"dateTime": (saved.replace(microsecond=0) - __import__("datetime").timedelta(minutes=40))
                    .replace(tzinfo=None).isoformat(), "timeZone": "UTC"},
          "end": {"dateTime": (saved.replace(microsecond=0) - __import__("datetime").timedelta(minutes=8))
                  .replace(tzinfo=None).isoformat(), "timeZone": "UTC"}}
    _tick(env, calendar=lambda lo, hi: [ev])
    (offer,) = _offers(env).values()
    assert offer["meeting"]["subject"] == "Prototype check-in" and offer["time_from"] == "event"


def test_one_days_transcripts_are_one_card_with_a_list_when_the_bot_is_up(env):
    tw.add_folder(str(env.folder))
    tw.beat(env.now)
    for name in ("speaker-n.md", "web-transcript.txt", "meta.json"):
        _put(env.folder, name)
    res = _tick(env)
    assert res["offers"] == 3 and res["posts"] == ["card"] and not env.posts
    (post,) = tw.claim_posts()
    assert tw.claim_posts() == []                       # taken once
    assert post["kind"] == "card" and post["title"] == ":page_facing_up: *Three meeting transcripts*"
    assert len([ln for ln in post["lines"] if ln.startswith("• ")]) == 3
    ids = set(_offers(env))
    for a in post["actions"]:
        assert set(a["value"]) == {"batch", "offers"} and set(a["value"]["offers"]) == ids
    assert [a["label"] for a in post["actions"]] == ["Import all", "Skip all"]


def test_card_values_and_text_never_carry_a_ledger_id(env):
    from botcore.chat import thread_state
    tw.add_folder(str(env.folder))
    tw.beat(env.now)
    _put(env.folder, "speaker-n.md")
    _tick(env)
    (post,) = tw.claim_posts()
    msgs = [{"text": "\n".join([post["title"], *post["lines"]]),
             "card": {"actions": [{"id": a["id"], "value": a["value"]} for a in post["actions"]]}},
            {"text": post["fallback"]}]
    assert thread_state.link_keys(msgs) == ([], [])
    for a in post["actions"]:
        assert not {"ledger_id", "ledger_ids", "conversation_id"} & set(a["value"])


# ── a press ───────────────────────────────────────────────────────────

def _carded(env, names=("speaker-n.md",)):
    tw.add_folder(str(env.folder))
    tw.beat(env.now)
    for n in names:
        _put(env.folder, n)
    _tick(env)
    (post,) = tw.claim_posts()
    return post["actions"][0]["value"]


def test_import_with_no_filing_step_hands_the_files_back_as_an_upload(env):
    value = _carded(env, ("speaker-n.md", "web-transcript.txt"))
    res = tw.act(value, "import", now=env.now)
    assert res["ok"] and res["status"] == ":white_check_mark: Imported 2 transcripts."
    assert len(res["upload"]) == 2
    text = tw.upload_turn_text(res["upload"])
    for u in res["upload"]:
        assert f"saved at {u['path']}" in text and Path(u["path"]).is_file()
    assert {o["status"] for o in _offers(env).values()} == {"imported"}
    again = tw.act(value, "import", now=env.now)
    assert again["upload"] == [] and "Already done" in again["status"]


def _drop_part(monkeypatch, fail: str = ""):
    """A stand-in for the bot's bound file-drop part: what it was handed."""
    calls = []
    part = types.ModuleType(to.DROP_MODULE)
    part.FRONTEND = object()

    def filedrop_file(channel, thread_ts, local, name, typed=""):
        if fail:
            raise RuntimeError(fail)
        calls.append({"channel": channel, "thread_ts": thread_ts, "local": local, "name": name,
                      "typed": typed})
    part.filedrop_file = filedrop_file
    monkeypatch.setitem(sys.modules, to.DROP_MODULE, part)
    return calls


def test_import_files_each_transcript_as_a_dropped_file_with_its_receipt_in_the_cards_thread(
        env, monkeypatch):
    calls = _drop_part(monkeypatch)
    tw.add_folder(str(env.folder))
    tw.beat(env.now)
    _put(env.folder, "speaker-n.md")
    _put(env.folder, "GMT20261204-210012_Recording.transcript.vtt")
    events = [{"subject": "Sensor review", "start": {"dateTime": "2026-12-04T21:00:00", "timeZone": "UTC"},
               "end": {"dateTime": "2026-12-04T21:45:00", "timeZone": "UTC"}}]
    _tick(env, calendar=lambda lo, hi: events)
    posts = tw.claim_posts()
    assert len(posts) == 2                                         # two days, two cards
    for post in posts:
        res = tw.act(post["actions"][0]["value"], "import", now=env.now, channel="C-main",
                     thread_ts="1712.5")
        assert res["ok"] and res["upload"] == [] and res["message"] == ""
    by_name = {Path(c["local"]).name: c for c in calls}
    vtt = by_name["GMT20261204-210012_Recording.transcript.vtt"]  # a cue file goes as it is
    assert vtt["typed"] == "Sensor review" and vtt["channel"] == "C-main" and vtt["thread_ts"] == "1712.5"
    md = by_name["speaker-n.vtt"]                                  # any other form, as WebVTT
    rendered = Path(md["local"]).read_text()
    assert rendered.startswith("WEBVTT") and "<v Speaker 2>I can write the methods section first." in rendered
    assert Path(md["local"]).parent == Path(next(o["copy"] for o in _offers(env).values()
                                                 if o["name"] == "speaker-n.md")).parent
    assert {o["status"] for o in _offers(env).values()} == {"imported"}


def test_a_rendering_is_named_after_the_meetings_start_for_the_filings_time_hint(env):
    tw.add_folder(str(env.folder))
    _put(env.folder, "2026-12-04 14.00.12 Budget/meeting_saved_closed_caption.txt",
         src="meeting_saved_closed_caption.txt")
    _tick(env)
    (o,) = _offers(env).values()
    assert Path(o["drop_copy"]).name == "GMT20261204-140012_meeting_saved_closed_caption.vtt"
    assert Path(o["drop_copy"]).is_file() and Path(o["copy"]).name == "meeting_saved_closed_caption.txt"


def test_a_filing_step_that_fails_leaves_the_offer_failed_and_says_why(env, monkeypatch):
    _drop_part(monkeypatch, fail="model busy")
    res = tw.act(_carded(env), "import", now=env.now, channel="C-main", thread_ts="1712.5")
    assert not res["ok"] and res["status"] == ":warning: Imported 0 of 1."
    assert "model busy" in res["message"]
    (o,) = _offers(env).values()
    assert o["status"] == "failed"


def test_with_no_conversation_to_file_in_the_import_is_an_upload(env, monkeypatch):
    calls = _drop_part(monkeypatch)
    res = tw.act(_carded(env), "import", now=env.now)
    assert calls == [] and len(res["upload"]) == 1


def test_skip_empties_the_copy_and_the_file_is_never_offered_again(env):
    value = _carded(env)
    (o,) = _offers(env).values()
    res = tw.act(value, "skip", now=env.now)
    assert res["ok"] and res["status"] == ":white_check_mark: Skipped."
    assert Path(o["copy"]).read_bytes() == b"" and json.loads(Path(o["turns_file"]).read_text()) == []
    assert o["drop_copy"] != o["copy"] and Path(o["drop_copy"]).read_bytes() == b""  # the rendering too
    assert _offers(env)[o["id"]]["status"] == "skipped"
    assert tw.load_state()["offers"][o["id"]]["status"] == "skipped"
    assert _tick(env)["offers"] == 0


def test_a_press_with_a_value_the_store_does_not_hold_does_nothing(env):
    value = _carded(env)
    assert "no transcript" in tw.act({"batch": "x", "offers": ["../etc"]}, "import")["status"]
    other = {"batch": to.new_id("b"), "offers": value["offers"]}
    assert "Already done" in tw.act(other, "import")["status"]
    assert {o["status"] for o in _offers(env).values()} == {"offered"}


def test_automatic_import_files_without_asking_and_posts_a_receipt(env):
    tw.add_folder(str(env.folder))
    tw.set_auto(True)
    _put(env.folder, "speaker-n.md")
    res = _tick(env)
    assert res["posts"] == ["auto"]
    (o,) = _offers(env).values()
    assert o["status"] == "imported" and o["how"] == "auto"
    assert env.posts[0].startswith(":page_facing_up: Imported on its own: A transcript saved at")
    assert f"saved at {o['copy']}" in env.posts[0]


def test_automatic_import_in_the_bots_step_goes_through_the_dropped_file_path(env, monkeypatch):
    calls = _drop_part(monkeypatch)
    tw.add_folder(str(env.folder))
    tw.set_auto(True)
    _put(env.folder, "speaker-n.md")
    (post,) = tw.bot_tick(now=env.now, calendar=lambda lo, hi: [])
    assert post["kind"] == "file" and post["text"].startswith(":page_facing_up: Imported on its own:")
    assert calls == [] and {o["status"] for o in _offers(env).values()} == {"offered"}
    res = tw.act(post["value"], "import", now=env.now, channel="C-main", thread_ts="1800.1", how="auto")
    assert res["ok"] and len(calls) == 1 and calls[0]["thread_ts"] == "1800.1"
    (o,) = _offers(env).values()
    assert o["status"] == "imported" and o["how"] == "auto"


def test_a_cron_pass_while_the_bot_runs_its_step_leaves_the_automatic_import_to_the_bot(env):
    """A cron line kept from before the bot's step: its pass, with no filing
    step in its own process, stages the import for the bot, which files it
    through the dropped file's path."""
    tw.add_folder(str(env.folder))
    tw.set_auto(True)
    tw.beat(env.now)
    _put(env.folder, "speaker-n.md")
    res = _tick(env)
    assert res["posts"] == ["file"] and not env.posts
    assert {o["status"] for o in _offers(env).values()} == {"offered"}
    (post,) = tw.claim_posts()
    assert post["kind"] == "file" and set(post["value"]) == {"batch", "offers"}


def test_the_bots_step_runs_a_pass_and_returns_the_card(env):
    assert tw.bot_tick(now=env.now) == []                        # no folder: nothing, no beat
    assert not tw.bot_alive(env.now)
    tw.add_folder(str(env.folder))
    _put(env.folder, "speaker-n.md")
    posts = tw.bot_tick(now=env.now, calendar=lambda lo, hi: [])
    assert [p["kind"] for p in posts] == ["card"] and tw.bot_alive(env.now)
    assert posts[0]["fields"][-1] == ("File", "speaker-n.md") or posts[0]["fields"][-1] == ["File", "speaker-n.md"]


# ── which folders may be watched, and who changes the list ────────────

def test_folder_refusals(env, tmp_path, monkeypatch):
    def refused(p):
        with pytest.raises(tw.Refused) as e:
            tw.add_folder(p)
        return str(e.value)
    assert "too wide" in refused(str(env.home))
    assert "too wide" in refused("/")
    (env.home / ".secret").mkdir()
    assert "hidden" in refused(str(env.home / ".secret"))
    assert "assistant's own space" in refused(str(env.ea / "state"))
    assert "private folder" in refused(str(env.private))
    assert "does not exist" in refused(str(env.home / "nowhere"))
    (env.home / "file.txt").write_text("x")
    assert "not a folder" in refused(str(env.home / "file.txt"))
    assert "full path" in refused("Documents/Zoom")
    assert "system folder" in refused("/etc")
    (env.home / "Library" / "Keychains").mkdir(parents=True)
    assert "private app data" in refused(str(env.home / "Library" / "Keychains"))
    assert tw.add_folder("~/Documents/Zoom")["path"] == str(env.folder.resolve())
    assert tw.add_folder(str(env.folder))["already"] is True


def test_a_folder_that_cannot_be_read_says_so_once_with_the_macos_permission(env, monkeypatch):
    tw.add_folder(str(env.folder))
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(tw, "folder_refusal", lambda p: tw._permission_words(p))
    _tick(env)
    _tick(env)
    assert len(env.posts) == 1 and "Full Disk Access" in env.posts[0]
    assert tw.status()["folders"][0]["problem"].startswith("macOS does not let Tacitus read")


def test_the_resident_stages_a_folder_change_and_the_owners_words_apply_it(env, monkeypatch):
    monkeypatch.setattr(tw, "_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "chat-run-1")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = tw.main(["add-folder", "--path", "~/Documents/Zoom", "--quote", "watch my Zoom folder please"])
    assert rc == 0 and json.loads(out.getvalue())["status"] == "staged"
    with contextlib.redirect_stdout(io.StringIO()):
        assert tw.main(["add-folder", "--path", "~/Documents/Zoom"]) == 2      # no quote
        assert tw.main(["tick"]) == 2                                           # not the owner
    assert tw.load_config()["folders"] == []                                    # nothing applied

    def runner(tool, argv):
        monkeypatch.setattr(tw, "_owner", lambda: True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tw.main(argv)
        return rc, buf.getvalue(), ""
    monkeypatch.setattr(owner_staged, "_owner", lambda: True)
    res = owner_staged.apply("Yes, watch my Zoom folder please", "chat-run-1", runner=runner)
    assert len(res["applied"]) == 1 and not res["refused"]
    assert [f["path"] for f in tw.load_config()["folders"]] == [str(env.folder.resolve())]
    assert tw.load_config()["folders"][0]["how"] == "chat"
    assert "I watch" in owner_staged.note(res) and "for meeting transcripts" in owner_staged.note(res)


def test_the_owners_words_must_name_the_folder(env, monkeypatch):
    monkeypatch.setattr(tw, "_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "chat-run-2")
    with contextlib.redirect_stdout(io.StringIO()):
        tw.main(["add-folder", "--path", "~/Documents/Zoom", "--quote", "yes do that for me"])
    monkeypatch.setattr(owner_staged, "_owner", lambda: True)
    res = owner_staged.apply("yes do that for me", "chat-run-2",
                             runner=lambda tool, argv: (0, "{}", ""))
    assert res["applied"] == [] and res["refused"][0]["why"] == "subject not named"


def test_automatic_import_is_staged_too(env, monkeypatch):
    monkeypatch.setattr(tw, "_owner", lambda: False)
    monkeypatch.setenv("EA_RUN_ID", "chat-run-3")
    with contextlib.redirect_stdout(io.StringIO()):
        assert tw.main(["auto", "--enabled", "on", "--quote", "import my transcripts automatically"]) == 0
    rec = json.loads(owner_staged.STAGED_FILE.read_text().splitlines()[-1])
    assert rec["tool"] == "transcripts" and rec["argv"][:3] == ["auto", "--enabled", "on"]
    assert owner_staged.names_subject(owner_staged._subject_words("transcripts", rec["argv"]),
                                      "import my transcripts automatically")


def test_the_residents_view_holds_the_folders_and_the_setting(env):
    tw.add_folder(str(env.folder))
    tw.set_auto(True)
    view = json.loads((env.ea / "state" / "transcript-folders.json").read_text())
    assert view == {"folders": [{"path": str(env.folder.resolve()), "problem": ""}], "auto_import": True}
    tw.remove_folder(str(env.folder))
    assert json.loads((env.ea / "state" / "transcript-folders.json").read_text())["folders"] == []
    with pytest.raises(tw.Refused):
        tw.remove_folder(str(env.folder))


def test_a_read_goes_through_no_link_below_the_watched_folder(env):
    sub = env.folder / "rec"
    _put(sub, "speaker-n.md")
    assert tw.read_file(env.folder, ("rec", "speaker-n.md")) == (FIX / "speaker-n.md").read_bytes()
    shutil.rmtree(sub)
    _put(env.home / "private-notes", "speaker-n.md")
    sub.symlink_to(env.home / "private-notes", target_is_directory=True)
    assert tw.read_file(env.folder, ("rec", "speaker-n.md")) is None
    (env.folder / "f.md").symlink_to(env.home / "private-notes" / "speaker-n.md")
    assert tw.read_file(env.folder, ("f.md",)) is None


def test_in_a_folder_of_many_recordings_the_newest_are_read_first(env, monkeypatch):
    monkeypatch.setattr(tw, "MAX_DIRS", 4)
    tw.add_folder(str(env.folder))
    for i in range(8):
        _put(env.folder / f"rec-{i}", "meta.json", age_s=3600 * (10 - i))
    old = time.time() - 3600 * 20
    for i in range(7):
        os.utime(env.folder / f"rec-{i}", (old + i, old + i))
    res = _tick(env)
    # the watched folder and three subfolders fit; the newest recording is among them
    assert res["seen"] == 3
    assert str(env.folder / "rec-7" / "meta.json") in tw.load_state()["files"]


# ── the Settings row (WebSettings, in the bot's process) ──────────────

def test_the_settings_row_lists_adds_removes_and_sets_the_choice_as_the_owner(env):
    """The web app's Settings row: the folders named so far with each one's
    problem, then one change per save, applied in the owner's process with
    `how` "settings"; a refusal is the folder check's own sentence."""
    page = tw.WebSettings()
    assert page.get() == {"folders": [], "auto_import": False, "max": tw.MAX_FOLDERS}
    got = page.save({"add": "~/Documents/Zoom"}, who={"credential": "cred-made-up"})
    assert got["saved"] is True and got["folders"] == [{"path": str(env.folder.resolve()), "problem": ""}]
    assert tw.load_config()["folders"][0]["how"] == "settings"
    (env.home / ".hidden-notes").mkdir()
    with pytest.raises(ValueError, match="hidden folder"):
        page.save({"add": str(env.home / ".hidden-notes")})
    with pytest.raises(ValueError, match="full path"):
        page.save({"add": "Documents/Zoom"})
    assert page.save({"auto": True})["auto_import"] is True
    for bad in ({}, {"add": ""}, {"auto": "yes"}, {"add": "~/a", "auto": True}, {"rename": "~/a"}, ["add"]):
        with pytest.raises(ValueError):
            page.save(bad)
    assert page.save({"remove": str(env.folder.resolve())})["folders"] == []
    with pytest.raises(ValueError, match="not on the list"):
        page.save({"remove": str(env.folder.resolve())})
    view = json.loads((env.ea / "state" / "transcript-folders.json").read_text())
    assert view == {"folders": [], "auto_import": True}  # the resident's copy follows


def test_the_settings_row_changes_nothing_from_a_resident_process(env, monkeypatch):
    """The row's save runs the owner's functions, which refuse a resident
    process: a chat turn can still only stage a change."""
    monkeypatch.setattr(tw, "_owner", lambda: False)
    page = tw.WebSettings()
    assert page.get()["folders"] == []
    for body in ({"add": str(env.folder)}, {"auto": True}):
        with pytest.raises(ValueError, match="Only your own process"):
            page.save(body)
    monkeypatch.setattr(tw, "_owner", lambda: True)
    assert tw.load_config() == {"folders": [], "auto_import": False}


def test_home_s_settings_page_serves_the_row_beside_it(env):
    """The bot's web wiring makes Home's Settings page, which registers the
    row's page beside it once (`/api/settings/transcripts`)."""
    import home_screen
    fe = types.SimpleNamespace(settings_pages={}, cfg={}, home=None)
    home_screen.HomeSettings(fe)
    page = fe.settings_pages["transcripts"]
    assert isinstance(page, tw.WebSettings)
    home_screen.HomeSettings(fe)
    assert fe.settings_pages["transcripts"] is page
    home_screen.HomeSettings(types.SimpleNamespace(cfg={}, home=None))  # a front end with no pages: nothing
