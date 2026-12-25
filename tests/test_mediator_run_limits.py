"""The mail mediator holds a run to the limits of what it can prove it is.

What must hold, on either harness: a chat turn the bot's registry names as
running keeps its rights; a run the owner's side started with no turn keeps
them with a token the owner's file names; any other run gets a scheduled
run's limits (the draft gate, kept mail, page reads and booking links only);
a scheduled label is never loosened; a run the bot marked as the check of a
reply reads and changes nothing, for good; the drafting verbs are refused when
the owner's drafting switch is off; a refusal says what to do instead; and
a registry that cannot be read is logged, with the reads kept.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "preprocessor"))

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-run-limits-"))

import ea_config  # noqa: E402
import item_context as ic  # noqa: E402
import mail_mediation as M  # noqa: E402
import mail_mediator as mm  # noqa: E402
import owner_runs as runs  # noqa: E402
import owner_trust  # noqa: E402

LIVE = "18f0a1b2c3d-0a1b2c3d4e5f"
BODY = "/home/ea-bot/.ea/state/body.txt"


@pytest.fixture
def private(monkeypatch, tmp_path):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(runs, "_held", {})
    return d


def register(private, run_id=LIVE, **entry):
    f = private / ic.INFLIGHT_FILE
    data = json.loads(f.read_text()) if f.exists() else {}
    data[run_id] = {"lane": "mono", "started_at": time.time(), **entry}
    owner_trust.write_owner_file(f, json.dumps(data), mode=0o600)


@pytest.fixture
def mediator(monkeypatch, tmp_path, private):
    """The mediator's handler with its answers, its audit lines and the run
    ids its children get captured; no child runs."""
    box = types.SimpleNamespace(answers={}, audit=[], ran=[])
    queue = tmp_path / "mail-queue"
    queue.mkdir()
    monkeypatch.setattr(M, "QUEUE", queue)
    monkeypatch.setattr(mm.resident_io, "read_text", lambda p: Path(p).read_text())
    monkeypatch.setattr(mm, "_respond", lambda rid, out, err, rc: box.answers.__setitem__(
        rid, {"stdout": out, "stderr": err, "rc": rc}))
    monkeypatch.setattr(mm, "_audit", lambda tool, verb, outcome: box.audit.append((tool, verb, outcome)))
    monkeypatch.setattr(mm, "_drafting_on", lambda: True)
    monkeypatch.setattr(mm, "_gate_precheck", lambda *a: "")
    monkeypatch.setattr(mm, "_stage_paths", lambda rid, argv: (list(argv), None, [], []))
    monkeypatch.setattr(mm, "_execute", lambda rid, tool, verb, argv, run_id, *a, **k: box.ran.append(
        (tool, verb, run_id)))
    monkeypatch.setattr(mm, "_execute_resident", lambda rid, tool, verb, target, args, cwd, run_id, *a, **k:
                        box.ran.append((tool, verb, run_id)))
    monkeypatch.setattr(mm, "ASYNC_TOOLS", set())
    monkeypatch.setattr(mm, "ASYNC_VERBS", set())

    class Thread:
        def __init__(self, target, daemon=None):
            self.start = target
    monkeypatch.setattr(mm.threading, "Thread", Thread)

    def send(tool, verb, argv=None, **extra):
        rid = f"r{len(box.answers) + len(box.ran)}"
        req = queue / f"req-{rid}.json"
        req.write_text(json.dumps({"tool": tool, "verb": verb, "argv": argv or [verb], **extra}))
        before = len(box.ran)
        mm.handle(str(req))
        if len(box.ran) > before:
            return "ran", box.ran[-1][2]
        return "refused", json.loads(box.answers[rid]["stderr"])["message"]
    box.send = send
    return box


# ── the standing of a run ────────────────────────────────────────────

def test_a_turn_the_registry_names_keeps_its_rights(mediator, private):
    register(private)
    assert mediator.send("graph_actions", "create-draft", run_id=LIVE) == ("ran", LIVE)
    assert mediator.send("site_tools", "commit", run_id=LIVE) == ("ran", LIVE)
    assert mediator.send("web_browser", "fill", run_id=LIVE) == ("ran", LIVE)


@pytest.mark.parametrize("label", ["", "made-up-label", LIVE, "shadow-1", "proactive-1", "dev-shell-1"])
def test_a_run_nothing_proves_goes_on_as_a_scheduled_run(mediator, private, label):
    how, run_id = mediator.send("graph_actions", "search-mail", run_id=label)
    assert how == "ran" and run_id == "cron-unproven-" + (label or "no-label")
    import draft_gate
    import mail_privacy
    assert draft_gate.autonomous_run(run_id) and mail_privacy._cron_lane(run_id)


def test_an_unproven_label_stays_short_and_plain():
    label, limits = mm._standing("a b;$" * 20, "")
    assert limits == "scheduled" and len(label) == 64
    assert all(c.isalnum() or c in "._-" for c in label)


@pytest.mark.parametrize("entry", [{"lane": "deferred"}, {"lane": "resident"},
                                   {"started_at": 0}, {"started_at": time.time() + 9999}])
def test_an_entry_with_no_running_process_proves_nothing(mediator, private, entry):
    register(private, **entry)
    assert mediator.send("graph_actions", "search-mail", run_id=LIVE)[1].startswith("cron-unproven-")
    assert ic._live_entry(LIVE) == {}


@pytest.mark.parametrize("text", ["not json", "[]"])
def test_a_registry_that_cannot_be_read_is_logged_and_the_reads_stay(mediator, private, text):
    owner_trust.write_owner_file(private / ic.INFLIGHT_FILE, text, mode=0o600)
    assert mediator.send("graph_actions", "search-mail", run_id=LIVE)[0] == "ran"
    assert mediator.send("fetch_url", "fetch", ["fetch", "--url", "https://a.example/"], run_id=LIVE)[0] == "ran"
    marks = [m for t, v, m in mediator.audit if (t, v) == ("run", "standing")]
    assert len(marks) == 2 and all(m.startswith("REGISTRY-UNREADABLE scheduled limits apply: ") for m in marks)
    assert len(marks[0]) > len("REGISTRY-UNREADABLE scheduled limits apply: ")


def test_a_registry_that_is_not_there_names_no_run_and_logs_nothing(mediator, private):
    assert ic.run_standing(LIVE) == ("none", {}, "")
    mediator.send("graph_actions", "search-mail", run_id=LIVE)
    assert not [a for a in mediator.audit if a[0] == "run"]


def test_a_resident_process_gets_no_standing(monkeypatch, private):
    register(private)
    assert ic.run_standing(LIVE)[0] == "live"
    monkeypatch.setattr(ic._ot, "is_owner_process", lambda: False)
    assert ic.run_standing(LIVE)[0] == "unreadable"


# ── the owner's side's own proof ─────────────────────────────────────

@pytest.mark.parametrize("kind", sorted(runs.KINDS))
def test_a_run_the_owners_side_started_keeps_its_label(mediator, private, kind):
    token = runs.start(kind)
    assert runs.kind_of(token) == kind
    assert mediator.send("site_tools", "commit", run_id="shadow-1", owner_run=token) == ("ran", "shadow-1")
    assert mediator.send("graph_actions", "create-draft", owner_run=token) == ("ran", "")


def test_a_token_that_ended_ran_out_or_was_never_given_proves_nothing(mediator, private):
    token = runs.start("shell")
    assert runs.kind_of(token, now=time.time() + runs.KINDS["shell"] + 1) == ""
    assert runs.end(token) and not runs.end(token)
    for t in (token, "0" * 32, "", None, 7, {"a": 1}):
        assert runs.kind_of(t) == ""
        assert mediator.send("site_tools", "commit", owner_run=t)[0] == "refused"


def test_a_token_does_not_loosen_a_scheduled_label(mediator, private):
    token = runs.start("tool")
    register(private, "cron-briefing-1")
    assert mediator.send("site_tools", "commit", run_id="cron-briefing-1", owner_run=token)[0] == "refused"


def test_one_pane_holds_a_token_at_a_time_and_shells_do_not_end_each_other(private):
    pane, shell, other = runs.start("resident"), runs.start("shell"), runs.start("shell")
    new = runs.start("resident")
    assert [runs.kind_of(t) for t in (pane, new, shell, other)] == ["", "resident", "shell", "shell"]
    assert (private / runs.FILE).stat().st_mode & 0o077 == 0


def test_an_owner_process_keeps_one_token_and_renews_it(monkeypatch, private):
    first = runs.process_token()
    assert first and runs.process_token() == first
    assert runs.env_args() == [f"EA_OWNER_RUN={first}"]
    token, _, where = runs._held["tool"]
    runs._held["tool"] = (token, time.time() + runs.TOOL_MARGIN_S - 1, where)
    assert runs.process_token() not in ("", first)
    monkeypatch.setattr(runs._ot, "is_owner_process", lambda: False)
    monkeypatch.setattr(runs, "_held", {})
    assert runs.env_args() == [] and runs.kind_of(first) == ""
    with pytest.raises(runs._ot.OwnerTrustError):
        runs.start("tool")


def test_the_command_starts_and_ends_a_token(monkeypatch, capsys, private):
    assert runs.main(["start", "--kind", "shell"]) == 0
    token = capsys.readouterr().out.strip()
    assert runs.kind_of(token) == "shell"
    monkeypatch.setattr(sys, "stdin", io.StringIO(token + "\n"))
    assert runs.main(["end"]) == 0 and runs.kind_of(token) == ""
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert runs.main(["start", "--kind", "shell"]) == 1 and capsys.readouterr().out == ""


def test_a_request_carries_the_proof_and_a_resident_child_gets_a_good_one_only(monkeypatch, tmp_path, private):
    monkeypatch.setattr(M, "should_mediate", lambda: True)
    monkeypatch.setattr(M, "QUEUE", tmp_path / "queue")
    monkeypatch.setenv(runs.ENV, "a" * 32)
    M._request("graph_actions", "search-mail", ["search-mail"], wait_s=0)
    [req] = (tmp_path / "queue").glob("req-*.json")
    assert json.loads(req.read_text())[M.OWNER_RUN_FIELD] == "a" * 32

    monkeypatch.setattr(mm.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_dir="/home/resident"))
    token = runs.start("shell")

    def cmd(t):
        return mm._resident_net_cmd("fetch_url", "fetch", "/x.py", [], "", "", "", t)
    assert f"EA_OWNER_RUN={token}" in cmd(token)
    assert not [a for a in cmd("a" * 32) + cmd("") if a.startswith("EA_OWNER_RUN")]


def test_each_owner_side_start_with_no_turn_carries_a_token():
    shell = (ROOT / "scripts" / "ea-bot-shell.sh").read_text()
    pane = (ROOT / "scripts" / "ea-resident-inner.sh").read_text()
    for text, kind in ((shell, "shell"), (pane, "resident")):
        assert f"owner_runs.py\" start --kind {kind}" in text and '    EA_OWNER_RUN="$OWNER_RUN" \\\n' in text
    assert "trap end_owner_run EXIT" in shell and "\nexec sudo" not in shell
    cards = (ROOT / "preprocessor" / "plugin_cards.py").read_text()
    assert "env_args += _owner_runs.env_args()" in cards


def test_a_shell_ends_its_token_and_keeps_the_exit_status(tmp_path):
    text = (ROOT / "scripts" / "ea-bot-shell.sh").read_text()
    part = text[text.index('OWNER_RUN=$(python3'):text.index("cd /\n#")]
    code = tmp_path / "preprocessor"
    code.mkdir()
    (code / "owner_runs.py").write_text(
        "import sys, pathlib\n"
        "if sys.argv[1] == 'start': print('token-1')\n"
        f"else: pathlib.Path({str(tmp_path / 'ended')!r}).write_text(sys.stdin.read())\n")
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\nCODE_DIR={tmp_path}\n{part}\nsh -c 'exit 7'"])
    assert r.returncode == 7 and (tmp_path / "ended").read_text() == "token-1"


def test_shadow_scheduling_and_the_backtest_prove_their_runs(monkeypatch, private):
    import arm_backtest
    import sched_agent
    import tool_gateway
    monkeypatch.delenv("EA_CANNED_CALENDAR", raising=False)
    monkeypatch.setattr(tool_gateway, "lane_env", lambda **k: {})
    token = runs.process_token()
    assert f"EA_OWNER_RUN={token}" in sched_agent._resident_cmd("graph_actions", ["search-mail"], "1")
    assert not [a for a in sched_agent._resident_cmd("graph_actions", ["search-mail"], "1", live=True)
                if a.startswith("EA_OWNER_RUN")]
    assert f"EA_OWNER_RUN={token}" in arm_backtest._lane_env(1)


# ── a scheduled run's web verbs ──────────────────────────────────────

@pytest.mark.parametrize("label", ["cron-briefing-1", "", "made-up"])
def test_a_scheduled_run_reads_pages_and_booking_links_and_runs_no_git_step(mediator, private, label):
    for tool, verbs in M.RESIDENT_NET.items():
        for verb in verbs:
            how, what = mediator.send(tool, verb, run_id=label)
            assert how == ("ran" if tool in ("fetch_url", "booking_link") else "refused"), (tool, verb)
            if how == "refused":
                assert "Leave this step out" in what


@pytest.mark.parametrize("label", ["cron-briefing-1", "", "made-up"])
def test_a_scheduled_run_opens_and_closes_no_deck(mediator, private, label):
    for verb in sorted(M.SAFE["deck_serve"]):
        how, what = mediator.send("deck_serve", verb, run_id=label)
        assert how == ("refused" if verb in ("serve", "off") else "ran"), verb
        if how == "refused":
            assert "Leave it out" in what and "in the chat" in what
    register(private)
    assert mediator.send("deck_serve", "serve", run_id=LIVE) == ("ran", LIVE)
    for launcher in ("run-agent.sh", "run-plugin.sh"):
        assert "deck_serve.py" not in (ROOT / launcher).read_text(), "a scheduled Claude run has no such tool"


def test_a_scheduled_claude_run_has_the_same_web_tools():
    text = (ROOT / "run-agent.sh").read_text()
    for tool in M.RESIDENT_NET:
        assert (f"{tool}.py" in text) == (tool in M.SCHEDULED_RESIDENT_NET), tool


# ── the reply check ──────────────────────────────────────────────────

# Every verb the mediator runs that changes something. With READ_VERBS it
# names them all: a new verb goes in one of the two.
WRITES = {
    "graph_actions": {"create-draft", "create-reply", "update-draft", "delete-draft", "attach-file",
                      "create-forward", "remove-attachment", "archive-message", "archive-conversation",
                      "snooze-message", "mark-read", "mark-unread", "set-categories", "wake-snoozed",
                      "create-todo", "clear-hold"},
    "gmail_client": {"create-draft", "update-draft", "delete-draft", "create-forward", "mark-read",
                     "mark-unread", "attach-file", "remove-attachment"},
    "mail_actions": {"mark-read", "mark-unread", "create-draft", "create-reply", "update-draft",
                     "delete-draft", "create-forward"},
    "scheduling_engine": {"log-decision"},
    "deck_serve": {"serve", "off"},
    "web_browser": {"fill", "submit"},
    "poll_filler": {"fill-poll"},
    "email_writer": {"write"},
    "plugin_cards": {"consume-token"},
    "style_profiles": {"sync"},
    "site_tools": {"pull", "commit", "revert", "preview"},
    "overleaf_tools": {"clone", "commit", "pull", "preview"},
    "doc_review": {"open", "update", "reply", "resolve", "purge"},
}


def test_every_verb_is_named_a_read_or_a_write():
    for tool, verbs in {**M.SAFE, **M.RESIDENT_NET}.items():
        reads, writes = M.READ_VERBS.get(tool, set()), WRITES.get(tool, set())
        assert reads | writes == verbs and not reads & writes, tool
    assert set(M.READ_VERBS) | set(WRITES) == set(M.SAFE) | set(M.RESIDENT_NET)


def test_a_reply_check_reads_and_changes_nothing(mediator, private):
    register(private)
    runs.mark_checked(LIVE)
    for tool, verbs in {**M.SAFE, **M.RESIDENT_NET}.items():
        for verb in verbs:
            how, what = mediator.send(tool, verb, run_id=LIVE)
            assert how == ("ran" if verb in M.READ_VERBS.get(tool, ()) else "refused"), (tool, verb)
            if how == "refused":
                assert "answer with the reply alone" in what
    assert mediator.send("plugin_run", "run", ["run", "/srv/ea/plugins/a/b.py"], run_id=LIVE)[0] == "refused"


def test_a_reply_check_makes_no_calendar_hold(mediator, private, monkeypatch):
    monkeypatch.setattr(M, "is_ea_managed_autohold", lambda *a, **k: True)
    register(private)
    assert mediator.send("google_calendar_client", "create-event", run_id=LIVE)[0] == "ran"
    runs.mark_checked(LIVE)
    assert mediator.send("google_calendar_client", "create-event", run_id=LIVE)[0] == "refused"


def test_a_plugin_verb_is_a_read_when_its_manifest_says_so(monkeypatch):
    """The manifest's word is the rule; a verb with none goes by its name."""
    import plugin_registry
    said = {"get-times": {}, "list-stations": {}, "book": {}, "times": {"reads": True},
            "get-and-forget": {"reads": False}}
    monkeypatch.setattr(plugin_registry, "owner_verb",
                        lambda name, verb: said.get(verb) if name == "trains" else None)
    assert M.is_read("plugin:trains", "get-times") and M.is_read("plugin:trains", "list-stations")
    assert not M.is_read("plugin:trains", "book") and not M.is_read("plugin:trains", "")
    assert M.is_read("plugin:trains", "times")
    assert not M.is_read("plugin:trains", "get-and-forget")


def test_the_check_marks_its_run_first_and_the_mark_stays(monkeypatch, mediator, private):
    """A request the pass wrote can be handled after the pass, or the turn,
    has ended."""
    from preprocessor.chatbot import turns
    monkeypatch.setattr(turns, "_active_dispatches", {LIVE: {"lane": "mono", "started_at": time.time()}})
    monkeypatch.setattr(turns, "_inflight_file", lambda: private / ic.INFLIGHT_FILE)
    monkeypatch.setattr(turns._owner_runs._ot, "is_owner_process", lambda: True)
    turns._persist_inflight_locked()
    assert mm._standing(LIVE, "") == (LIVE, "")
    held = turns._checked_runner(LIVE, lambda text: (text, mm._standing(LIVE, "")))
    assert held("a prompt") == ("a prompt", (LIVE, "check"))

    def refused():
        how, what = mediator.send("graph_actions", "create-draft", run_id=LIVE)
        return how == "refused" and what == mm.CHECK_REFUSAL
    assert refused(), "after the pass"
    turns._unregister_dispatch(LIVE)
    assert refused(), "after the turn"
    assert mediator.send("graph_actions", "get-conversation", run_id=LIVE)[0] == "ran"
    register(private, "another-run")
    assert mm._standing("another-run", "") == ("another-run", "")


def test_the_mark_holds_whatever_else_proves_the_run(mediator, private):
    runs.mark_checked("a-run")
    assert mm._standing("a-run", runs.start("shell"))[1] == "check"
    runs.mark_checked("cron-a-run")
    assert mm._standing("cron-a-run", "") == ("cron-a-run", "check")


@pytest.mark.parametrize("run_id", ["", "../a-run", "a run"])
def test_no_pass_runs_when_the_mark_cannot_be_kept(monkeypatch, private, run_id):
    from preprocessor.chatbot import turns
    monkeypatch.setattr(turns._owner_runs._ot, "is_owner_process", lambda: True)
    with pytest.raises(RuntimeError, match="could not be marked"):
        turns._checked_runner(run_id, lambda text: pytest.fail("the pass ran"))("a prompt")
    (private / runs.CHECKED_DIR).write_text("a file where the folder goes")
    with pytest.raises(RuntimeError, match="could not be marked"):
        turns._checked_runner(LIVE, lambda text: pytest.fail("the pass ran"))("a prompt")


def test_a_mark_that_cannot_be_read_leaves_a_scheduled_runs_limits(mediator, private, monkeypatch):
    register(private)

    def fails(run_id):
        raise PermissionError("no")
    monkeypatch.setattr(runs, "is_checked", fails)
    assert mm._standing(LIVE, "") == (mm._unproven(LIVE), "scheduled")
    assert any("PermissionError" in outcome for _tool, _verb, outcome in mediator.audit)


def test_old_marks_go_and_only_the_owners_side_makes_one(private, monkeypatch):
    runs.mark_checked("old-run")
    old = private / runs.CHECKED_DIR / "old-run"
    os.utime(old, (1, 1))
    runs.mark_checked(LIVE)
    assert not old.exists() and runs.is_checked(LIVE) and not runs.is_checked("old-run")
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    with pytest.raises(owner_trust.OwnerTrustError):
        runs.mark_checked("resident-run")


# ── the registry on disk follows the turns ───────────────────────────

@pytest.fixture
def registry(monkeypatch, private):
    from preprocessor.chatbot import turns
    monkeypatch.setattr(turns, "_active_dispatches", {})
    monkeypatch.setattr(turns, "_persist_retry", [])
    monkeypatch.setattr(turns, "_inflight_file", lambda: private / ic.INFLIGHT_FILE)
    return turns


def test_a_registry_that_was_not_written_is_written_later(registry, monkeypatch, private):
    timers = []

    class Timer:
        def __init__(self, after, call):
            self.call = call
            timers.append(self)

        def start(self):
            pass
    monkeypatch.setattr(registry.threading, "Timer", Timer)
    registry._register_dispatch(LIVE, "room", "t1")
    assert ic.run_standing(LIVE)[0] == "live" and not timers
    real = registry._atomic.write_json

    def full_disk(*a, **k):
        raise OSError("no space")
    monkeypatch.setattr(registry._atomic, "write_json", full_disk)
    registry._unregister_dispatch(LIVE)
    registry._unregister_dispatch("another-run")
    assert len(timers) == 1, "one timer waits at a time"
    timers[0].call()
    assert len(timers) == 2 and ic.run_standing(LIVE)[0] == "live"
    monkeypatch.setattr(registry._atomic, "write_json", real)
    timers[1].call()
    assert len(timers) == 2 and ic.run_standing(LIVE)[0] == "none"


def test_a_turn_that_runs_the_model_again_stays_registered(registry, monkeypatch, mediator):
    """Each run of the model has its own full time, so a long turn can
    outlast one entry's life."""
    from preprocessor.chatbot import claude_run
    now = [time.time()]
    monkeypatch.setattr(registry.time, "time", lambda: now[0])
    registry._register_dispatch(LIVE, "room", "t1")
    for _ in range(3):
        now[0] += registry.DISPATCH_TTL_S - 60
        claude_run._LIVE_RUNS.register(LIVE, None)
        claude_run._LIVE_RUNS.forget(LIVE)
        registry._register_dispatch("another-run", "room", "t2")
    assert mm._standing(LIVE, "") == (LIVE, "")
    claude_run._LIVE_RUNS.register("ended-run", None)
    claude_run._LIVE_RUNS.forget("ended-run")
    assert "ended-run" not in registry._active_dispatches
    now[0] += ic.OWNER_RUN_TTL_S + 60
    assert mm._standing(LIVE, "")[1] == "scheduled", "a turn that stopped renewing proves nothing"


# ── the drafting switch ──────────────────────────────────────────────

def test_the_drafting_verbs_are_the_ones_the_deny_list_names():
    text = (ROOT / "scripts" / "disallowed-tools.no-drafting.txt").read_text()
    named = {}
    for tool, verb in re.findall(r"^Bash\(python3 \*(\w+)\.py ([a-z-]+) \*\)$", text, re.M):
        named.setdefault(tool, set()).add(verb)
    assert named == M.DRAFTING_VERBS
    assert all(verbs <= M.SAFE[tool] for tool, verbs in M.DRAFTING_VERBS.items())


@pytest.mark.parametrize("label", [LIVE, "cron-briefing-1", ""])
def test_no_run_writes_a_draft_with_the_drafting_switch_off(mediator, private, monkeypatch, label):
    register(private)
    monkeypatch.setattr(mm, "_drafting_on", lambda: False)
    for tool, verbs in M.DRAFTING_VERBS.items():
        for verb in verbs:
            how, what = mediator.send(tool, verb, run_id=label)
            assert how == "refused" and "Put the text in your reply instead" in what, (tool, verb)
    assert mediator.send("graph_actions", "search-mail", run_id=label)[0] == "ran"
    assert mediator.send("graph_actions", "delete-draft", run_id=label)[0] == "ran"


def test_the_switch_is_the_owners_and_an_unreadable_one_is_off(monkeypatch):
    import email_writer
    for on in (mm._drafting_on, email_writer._drafting_on):
        for drafting in (True, False):
            monkeypatch.setattr(ea_config, "profile_features", lambda drafting=drafting: {"drafting": drafting})
            assert on() is drafting

        def broken():
            raise OSError("made up")
        monkeypatch.setattr(ea_config, "profile_features", broken)
        assert on() is False


def test_the_writer_makes_no_draft_of_its_own_with_the_switch_off(monkeypatch):
    import email_writer
    monkeypatch.setattr(email_writer, "_drafting_on", lambda: False)
    route = types.SimpleNamespace(plan=lambda draft_id: ("create-draft", []))
    answer, code = email_writer.Route.make(route, "body", "", {}, timeout=60)
    assert code == email_writer.EXIT_ARG and answer["message"] == M.DRAFTING_OFF


# ── the refusals ─────────────────────────────────────────────────────

def test_a_refused_unproven_run_is_told_how_to_get_a_run_of_its_own(mediator, private):
    assert mm.UNPROVEN_HINT in mediator.send("site_tools", "commit", run_id="made-up")[1]
    assert mm.UNPROVEN_HINT not in mediator.send("site_tools", "commit", run_id="cron-briefing-1")[1]


def test_the_mediator_cannot_write_the_proofs_in_its_sandbox():
    for f in ("deploy/mediator-sandbox.sh", "deploy/macos/mediator-sandbox.sh"):
        text = (ROOT / f).read_text()
        listed = re.search(r'^PRIVATE_READONLY="([^"]*)"', text, re.M).group(1).split()
        assert runs.FILE in listed and ic.INFLIGHT_FILE in listed, f
        assert runs.CHECKED_DIR in [name.rstrip("/") for name in listed], f
