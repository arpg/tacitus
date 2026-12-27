"""instruction_files: the look before and after a live Codex run for the files a
later session loads by name (a CLAUDE.md, an AGENTS.md, an MCP server file, a
`.claude`, `.codex` or `.agents` folder's content) in the folders it writes."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
import codex_harness as cg  # noqa: E402
import codex_turn as ct  # noqa: E402
import instruction_files as inf  # noqa: E402


def _child(cmd):
    """The listing in a real child of this file, without the resident."""
    return subprocess.run([sys.executable, "-I", str(REPO / "preprocessor" / "instruction_files.py"),
                           *cmd[cmd.index("-I") + 2:]], capture_output=True, text=True, timeout=30)


def _put(path: Path, text: str = "x") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def _watch(folders, posts):
    return inf.Watch(folders, runner=_child, post=lambda text: posts.append(text) or True)


@pytest.mark.parametrize("name", [
    "CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "AGENTS.override.md", "agents.md", ".mcp.json", "deep/er/AGENTS.md",
    ".claude/settings.json", ".codex/config.toml", ".agents/skills/x/SKILL.md", "deep/.claude/hooks/run.sh"])
def test_a_new_instruction_file_in_a_writable_folder_is_reported(tmp_path, name):
    posts = []
    watch = _watch([tmp_path / "docs"], posts)
    path = _put(tmp_path / "docs" / name)
    assert watch.report() == [path]
    assert len(posts) == 1 and f"• new `{inf.shown(path)}`" in posts[0] and "1 file(s)" in posts[0]


def test_what_was_there_before_the_run_is_not_reported_until_it_changes(tmp_path):
    posts = []
    kept, edited = _put(tmp_path / "research" / "CLAUDE.md"), _put(tmp_path / "research" / "a" / "CLAUDE.md")
    assert _watch([tmp_path], posts).report() == [] and posts == []
    watch = _watch([tmp_path], posts)
    st = os.stat(edited)
    Path(edited).write_text("y")
    os.utime(edited, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.utime(kept)
    assert watch.report() == [edited], "by what it holds, not by its times"
    assert f"• changed `{inf.shown(edited)}`" in posts[0] and f"`{inf.shown(kept)}`" not in posts[0]


def test_the_ordinary_files_of_a_run_are_not_reported(tmp_path):
    """Drafts, notes, a data base, the empty guard folders the sandbox
    makes and a clone's own `.git` hold no instructions."""
    posts = []
    watch = _watch([tmp_path], posts)
    for name in ("state/reply-body.txt", "docs/p/notes.md", "docs/p/readme.md", "state/x.json",
                 "docs/clone/.git/config", "docs/clone/node_modules/m/AGENTS.md"):
        _put(tmp_path / name)
    for name in (".codex", ".agents", ".git"):
        (tmp_path / "state" / name).mkdir()
    assert watch.report() == [] and posts == []


def test_a_link_is_listed_by_its_target_and_never_followed(tmp_path):
    secret = _put(tmp_path / "elsewhere" / "private.txt", "do not read")
    top = tmp_path / "docs"
    top.mkdir()
    (top / "AGENTS.md").symlink_to(secret)
    (top / ".codex").symlink_to(tmp_path / "elsewhere")
    found = inf.scan([top])["files"]
    assert set(found) == {str(top / "AGENTS.md"), str(top / ".codex")}
    assert all(mark.startswith("link:") for mark in found.values())


def test_a_folder_inside_another_is_listed_once(tmp_path):
    (tmp_path / "state" / "codex-live").mkdir(parents=True)
    (tmp_path / "state2").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "state")
    assert inf.tops([tmp_path / "state", tmp_path / "state" / "codex-live", tmp_path / "link", tmp_path / "state2"]) \
        == [str(tmp_path / "state"), str(tmp_path / "state2")]


@pytest.fixture(autouse=True)
def private(monkeypatch, tmp_path_factory):
    """What was reported, in an owner-private directory of this test."""
    d = tmp_path_factory.mktemp("private")
    d.chmod(0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    return d


class Said:
    def __init__(self, out):
        self.stdout = out


def _limited(monkeypatch, **limits):
    """The look under small limits, in this process."""
    for name, value in limits.items():
        monkeypatch.setattr(inf, name, value)
    return lambda cmd: Said(json.dumps(inf.scan(cmd[cmd.index("-I") + 2:])))


def test_a_run_that_fills_a_folder_past_the_limit_is_reported_with_the_file_it_leaves(tmp_path):
    """The real child and the real limit."""
    posts = []
    watch = _watch([tmp_path / "docs", tmp_path / "state"], posts)
    path, other = _put(tmp_path / "docs" / "deep" / "AGENTS.md"), _put(tmp_path / "state" / "CLAUDE.md")
    (tmp_path / "docs" / ".agents").mkdir()
    for i in range(inf.MAX_FOUND + 1):
        (tmp_path / "docs" / ".agents" / str(i)).touch()
    found = watch.report()
    assert {path, other} <= set(found)
    assert len(posts) == 1 and "file(s) that a later session" in posts[0]
    assert f"• not read to the end `{inf.shown(str(tmp_path / 'docs'))}`" in posts[0]
    assert f"`{inf.shown(str(tmp_path / 'state'))}`" not in posts[0], "the folder that was read whole is not named"


def test_a_folder_past_the_limit_is_reported_once_and_a_later_new_file_there_still_is(tmp_path, monkeypatch):
    runner, posts = _limited(monkeypatch, MAX_FOUND=3), []

    def watch():
        return inf.Watch([tmp_path], runner=runner, post=lambda t: posts.append(t) or True)
    for i in range(6):
        _put(tmp_path / ".agents" / str(i))
    assert watch().report() == [] and len(posts) == 1 and "not read to the end" in posts[0]
    assert watch().report() == [] and len(posts) == 1, "the same state is not said twice"
    second = watch()
    path = _put(tmp_path / "CLAUDE.md")
    assert second.report() == [path] and len(posts) == 2 and "not read to the end" not in posts[1]
    for i in range(6):
        (tmp_path / ".agents" / str(i)).unlink()
    assert watch().report() == [] and len(posts) == 2
    for i in range(6):
        _put(tmp_path / ".agents" / str(i))
    watch().report()
    assert len(posts) == 3 and "not read to the end" in posts[2], "said again after a whole look in between"


def test_a_file_the_look_before_did_not_reach_is_new_only_when_it_changed_after_the_run_began():
    before = {"files": {"/w/a/AGENTS.md": "1"}, "times": {}, "looked": ["/w", "/x"], "stopped": ["/w"]}
    after = {"files": {"/w/a/AGENTS.md": "2", "/w/b/AGENTS.md": "1", "/w/c/AGENTS.md": "1", "/x/AGENTS.md": "1"},
             "times": {"/w/a/AGENTS.md": 9.0, "/w/b/AGENTS.md": 9.0, "/w/c/AGENTS.md": 11.0, "/x/AGENTS.md": 9.0},
             "looked": ["/w", "/x"], "stopped": []}
    assert inf.compare(before, after, 10.0) == (["/w/c/AGENTS.md", "/x/AGENTS.md"], ["/w/a/AGENTS.md"])
    assert inf.compare(None, after, 10.0) == (["/w/c/AGENTS.md"], []), "no look before the run"
    assert "/w/c/AGENTS.md" in inf.compare(before, after, after["times"]["/w/c/AGENTS.md"] + 0.005)[0], \
        "the kernel's stamp can be some milliseconds behind the clock"


def test_the_entry_and_the_time_limit_each_stop_a_look_and_name_the_folder(tmp_path, monkeypatch):
    for top in ("a", "b"):
        _put(tmp_path / top / "AGENTS.md")
    for i in range(5):
        _put(tmp_path / "a" / "d" / str(i))
    folders = [tmp_path / "a", tmp_path / "b"]
    monkeypatch.setattr(inf, "MAX_ENTRIES", 3)
    doc = inf.scan(folders)
    assert doc["stopped"] == [str(folders[0])] and set(doc["files"]) == {str(f / "AGENTS.md") for f in folders}
    monkeypatch.setattr(inf, "MAX_ENTRIES", 200_000)
    now = [0.0]

    def slow():
        now[0] += 1.0
        return now[0]
    doc = inf.scan(folders, clock=slow)
    assert doc["stopped"] == [str(folders[0])], "one slow folder takes its part of the time and not the other's"
    assert str(folders[1] / "AGENTS.md") in doc["files"]


def test_looks_without_an_answer_are_logged_and_reported_once_when_they_repeat(tmp_path, caplog, private):
    def late(cmd):
        raise subprocess.TimeoutExpired(cmd, 1)
    posts = []
    for runner in (late, lambda c: Said(""), lambda c: Said("[]"), lambda c: Said('{"files": {}}'), late):
        caplog.clear()
        assert inf.Watch([tmp_path], runner=runner, post=lambda t: posts.append(t) or True).report() == []
        assert "could not be listed" in caplog.text
        assert len(posts) == (json.loads((private / inf.STATE_FILE).read_text())["failed"] >= inf.FAILED_LOOKS)
    assert len(posts) == 1 and f"The last {inf.FAILED_LOOKS} looks" in posts[0]
    _watch([tmp_path], posts).report()
    assert len(posts) == 1 and json.loads((private / inf.STATE_FILE).read_text())["failed"] == 0


def test_a_look_that_fails_before_the_run_does_not_keep_the_one_after_from_reporting(tmp_path):
    posts, answers = [], [lambda c: Said(""), _child]
    old = _put(tmp_path / "old" / "AGENTS.md")
    # The start in the look's own clock: the look is another process, which
    # the shifted wall leaves on the real one.
    written = inf.listing([tmp_path], (), _child)["times"][old]
    inf.time.sleep(0.1)
    watch = inf.Watch([tmp_path], runner=lambda c: answers.pop(0)(c), post=lambda t: posts.append(t) or True)
    watch.started = written + 0.05
    path = _put(tmp_path / "AGENTS.md")
    assert watch.report() == [path] and len(posts) == 1


def test_a_notice_that_was_not_posted_is_said_after_the_next_run(tmp_path, monkeypatch):
    runner, posts = _limited(monkeypatch, MAX_FOUND=1), []
    for i in range(3):
        _put(tmp_path / ".agents" / str(i))
    inf.Watch([tmp_path], runner=runner, post=lambda t: False).report()
    inf.Watch([tmp_path], runner=runner, post=lambda t: posts.append(t) or True).report()
    assert len(posts) == 1


def test_an_ordinary_run_keeps_no_state(tmp_path, private):
    _put(tmp_path / "CLAUDE.md")
    assert _watch([tmp_path], []).report() == [] and list(private.iterdir()) == []


def test_a_failed_post_never_stops_the_turn(tmp_path):
    def broken(text):
        raise RuntimeError("no chat")
    watch = inf.Watch([tmp_path], runner=_child, post=broken)
    path = _put(tmp_path / "AGENTS.md")
    assert watch.report() == [path]


def test_the_report_shows_a_name_as_plain_text_and_stays_short():
    text = inf.render(["/d/`x`\n<b>/AGENTS.md"] + [f"/d/{i}/AGENTS.md" for i in range(30)], [])
    assert "• new `/d/?x???b?/AGENTS.md`" in text
    assert text.count("• new") == inf.SHOWN and f"and {31 - inf.SHOWN} more" in text


def test_a_path_over_200_characters_is_shown_by_its_end():
    fits = "/" + "d" * 189 + "/AGENTS.md"
    assert len(fits) == 200 and inf.shown(fits) == fits
    long = "/" + fits
    assert inf.shown(long) == "…" + long[-199:]
    text = inf.render([long], [long], [long])
    for row in ("new", "changed", "not read to the end"):
        assert f"• {row} `…{long[-199:]}`" in text


def test_the_look_runs_as_the_resident_on_the_deployed_file():
    seen = []

    class Said:
        stdout = json.dumps({"files": {}, "times": {}, "looked": ["/w"], "stopped": []})
    inf.listing(["/w"], cg._bot_env(), lambda cmd: seen.append(cmd) or Said())
    assert seen[0][:4] == ["sudo", "-n", "-u", cg.RESIDENT]
    assert seen[0][-4:] == ["python3", "-I", str(cg.BOT_TREE / "preprocessor" / "instruction_files.py"), "/w"]


# ── the runs it stands around ─────────────────────────────────────────

@pytest.fixture
def looks(monkeypatch):
    """The looks and the Codex runs, in order."""
    events = []

    class Fake:
        def __init__(self, folders, prefix=()):
            events.append(("before", [str(f) for f in folders], list(prefix)))

        def report(self):
            events.append(("after",))
            return []
    monkeypatch.setattr(inf, "Watch", Fake)
    monkeypatch.setattr(ct.instruction_files, "Watch", Fake)
    monkeypatch.setattr(cg.instruction_files, "Watch", Fake)
    return events


def _codex(events):
    def run(prompt, **kw):
        events.append(("codex", [str(kw["cwd"]), *map(str, kw["add_dirs"]), str(kw["tmp_dir"])]))
        return {"output": "ok", "tool_calls": [], "usage": {}, "duration_s": 1, "exit_code": 0,
                "harness_error": "", "files": [], "thread_id": "th", "num_turns": 1}
    return run


@pytest.fixture
def chat(monkeypatch, tmp_path):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    (tmp_path / "private").mkdir(mode=0o700)
    monkeypatch.setattr(ct, "context_block", lambda cwd=None: "")
    monkeypatch.setattr(ct, "live_write_paths", lambda: [ct.REAL_EA_DIR / "state", ct.REAL_EA_DIR / "docs"])
    monkeypatch.setattr(ct, "_ensure_live_cwd", lambda runner=None: None)
    monkeypatch.setattr(ct, "_apply_staged", lambda text, runner=None, run_id="": {})
    monkeypatch.setattr(ct, "_prefetch_sites", lambda runner=None: {"status": "ok", "sites": []})
    monkeypatch.setattr(ct, "_prefetch_pages", lambda text, runner=None: [])


@pytest.mark.parametrize("kind", ["chat turn", "reply check", "scheduled run"])
def test_each_live_codex_run_is_looked_at_before_and_after_in_every_folder_it_writes(chat, looks, kind):
    if kind == "chat turn":
        ct.run_turn("P", thread_key="t-look", run_id="r", live=True, codex_run=_codex(looks))
    elif kind == "reply check":
        ct.run_check("P", run_id="r", codex_run=_codex(looks))
    else:
        cg.run_lane_live("P", agent="morning-briefing", run_id="r", codex_run=_codex(looks))
    before, codex, after = looks
    assert (before[0], codex[0], after[0]) == ("before", "codex", "after")
    assert before[1] == codex[1] and before[2] == cg._bot_env()


def test_a_replay_in_its_scratch_folder_is_not_looked_at(chat, looks, monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "prepare_scratch", lambda jid, runner=None, **kw: tmp_path / "scratch" / jid / "ea")
    monkeypatch.setattr(ct, "read_staged", lambda root: {})
    ct.run_turn("P", thread_key="t-ghost", run_id="r", live=False, codex_run=_codex(looks))
    assert [e[0] for e in looks] == ["codex"]
