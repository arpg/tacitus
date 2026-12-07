"""A card a scheduled run stages goes into the thread of the post that run
makes, not to the channel's top level: chat_notify records the post with
the run's start, the bot's event sweeper waits while a run's marker stands
and then threads the cards staged during the run under that post. Only
where Slack has the web chat as its shadow: the web chat alone and Slack
alone record no post, and their sweeper neither waits nor moves a card."""
import ast
import json
import os
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))

import chat_notify  # noqa: E402

NOW = 1_800_000_000.0
import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _bot_fns(private: Path, frontend=None) -> dict:
    names = {"_run_posts_recorded", "_scheduled_run_active", "_scheduled_post_for"}
    body = [n for n in ast.parse(BOT_SRC).body
            if (isinstance(n, ast.FunctionDef) and n.name in names)
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "SCHEDULED_RUN_MAX_S"
                                                  for t in n.targets))]
    ns = {"json": json, "time": types.SimpleNamespace(time=lambda: NOW), "CHANNEL_ID": "C_MAIN",
          "FRONTEND": frontend, "_chat": types.SimpleNamespace(private_dir=lambda: private)}
    exec(compile(ast.Module(body=body, type_ignores=[]), "ea-chat-bot.py", "exec"), ns)
    return ns


def _poller_body() -> str:
    start = BOT_SRC.index("def _pending_events_poller(")
    return BOT_SRC[start:BOT_SRC.index("\ndef ", start + 1)]


def _record(private: Path, **rec) -> None:
    (private / "last-ea-post.json").write_text(json.dumps(rec))


def test_the_post_is_recorded_with_the_run_start(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: NOW)
    monkeypatch.setenv("EA_SCHEDULED_RUN_START", str(int(NOW) - 120))
    chat_notify._note_ea_post(types.SimpleNamespace(channel="C_MAIN", id="111.222"))
    rec = json.loads((tmp_path / chat_notify.LAST_EA_POST).read_text())
    assert rec == {"channel": "C_MAIN", "ts": "111.222", "at": NOW, "run_start": NOW - 120}


def test_a_post_no_run_made_is_recorded_without_a_start(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: NOW)
    for value in ("", "not-a-number"):
        monkeypatch.setenv("EA_SCHEDULED_RUN_START", value)
        chat_notify._note_ea_post(types.SimpleNamespace(channel="C_MAIN", id="111.222"))
        assert json.loads((tmp_path / chat_notify.LAST_EA_POST).read_text())["run_start"] == 0


def test_a_card_staged_during_the_run_goes_into_its_post_thread(tmp_path):
    fns = _bot_fns(tmp_path)
    _record(tmp_path, channel="C_MAIN", ts="111.222", at=NOW, run_start=NOW - 600)
    assert fns["_scheduled_post_for"](NOW - 300) == {"channel": "C_MAIN", "thread_ts": "111.222"}
    assert fns["_scheduled_post_for"](NOW - 600) == {"channel": "C_MAIN", "thread_ts": "111.222"}
    assert fns["_scheduled_post_for"](NOW + 60) is None     # staged after the post: not that run's
    assert fns["_scheduled_post_for"](NOW - 900) is None    # staged before the run began
    assert fns["_scheduled_post_for"](0) is None


def test_a_post_no_run_made_takes_no_card(tmp_path):
    fns = _bot_fns(tmp_path)
    _record(tmp_path, channel="C_MAIN", ts="111.222", at=NOW)
    assert fns["_scheduled_post_for"](NOW - 60) is None
    _record(tmp_path, channel="C_MAIN", ts="111.222", at=NOW, run_start=0)
    assert fns["_scheduled_post_for"](NOW - 60) is None


def test_a_run_longer_than_the_cap_threads_only_its_last_hour(tmp_path):
    fns = _bot_fns(tmp_path)
    cap = fns["SCHEDULED_RUN_MAX_S"]
    _record(tmp_path, channel="C_MAIN", ts="111.222", at=NOW, run_start=NOW - 2 * cap)
    assert fns["_scheduled_post_for"](NOW - cap - 1) is None
    assert fns["_scheduled_post_for"](NOW - cap + 1) == {"channel": "C_MAIN", "thread_ts": "111.222"}


def test_no_record_or_a_broken_one_takes_no_card(tmp_path):
    fns = _bot_fns(tmp_path)
    assert fns["_scheduled_post_for"](NOW - 60) is None
    (tmp_path / "last-ea-post.json").write_text("{not json")
    assert fns["_scheduled_post_for"](NOW - 60) is None


def test_a_running_lane_holds_the_sweep_and_a_stale_marker_does_not(tmp_path):
    fns = _bot_fns(tmp_path)
    assert fns["_scheduled_run_active"]() is False
    mark = tmp_path / "scheduled-run.morning-briefing.123"
    mark.write_text("")
    os.utime(mark, (NOW - 30, NOW - 30))
    assert fns["_scheduled_run_active"]() is True
    old = NOW - 2 * fns["SCHEDULED_RUN_MAX_S"]
    os.utime(mark, (old, old))
    assert fns["_scheduled_run_active"]() is False


def test_only_slack_with_a_web_shadow_records_a_run_post(tmp_path):
    """The web chat alone (the owner's front end) and Slack alone have no
    `shadow`: chat_notify records no post there (_send_through_shadow is
    the one writer), so the sweeper must neither wait nor thread."""
    assert _bot_fns(tmp_path, types.SimpleNamespace())["_run_posts_recorded"]() is False
    assert _bot_fns(tmp_path, types.SimpleNamespace(shadow=None))["_run_posts_recorded"]() is False
    assert _bot_fns(tmp_path, types.SimpleNamespace(shadow=object()))["_run_posts_recorded"]() is True
    notify = (ROOT / "preprocessor" / "chat_notify.py").read_text()
    assert notify.count("_note_ea_post(") == 2  # its definition and the shadow path's one call


def test_the_sweeper_waits_and_threads_only_where_run_posts_are_recorded():
    body = _poller_body()
    assert "threads_runs = _run_posts_recorded()" in body
    assert "if threads_runs and _scheduled_run_active():" in body
    assert "_scheduled_post_for(mtime) if threads_runs else None" in body
    assert body.index("_dispatch_that_could_have_written(mtime)") < body.index("_scheduled_post_for(mtime)")


def test_run_agent_leaves_its_marker_and_start_and_removes_the_marker_on_exit():
    src = (ROOT / "run-agent.sh").read_text()
    mark = 'RUN_MARK="${EA_PRIVATE_DIR:-$HOME/.ea-private}/scheduled-run.${AGENT}.$$"'
    assert mark in src
    assert "trap 'rm -f \"$RUN_MARK\"' EXIT" in src
    assert src.index(mark) < src.index("export EA_SCHEDULED_RUN_START") < src.index("alerts.post_to_chat('ea-assistant'")
