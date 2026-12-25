"""The models set up on this computer (docs/model-routing.md): with one set
up, no routed task ever starts another, and a run that fails says why in
plain words; with both, the owner's switch decides and Claude takes over a
call the other model gave no answer to.

The programs are fakes: `claude` and `codex` scripts that write down each
call, and a `sudo` that runs its command as the test's own user. A program
that may not be called is still on every PATH, so a call to it is seen."""
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT))
import ea_config  # noqa: E402
import hosted_failure  # noqa: E402
import hosted_text  # noqa: E402
import mail_tagger  # noqa: E402
import model_routing as mr  # noqa: E402
import model_tiers  # noqa: E402
import owner_trust  # noqa: E402
import bot_source  # noqa: E402

bot_source.bind_private_state()  # a part arms imports makes a store's path as it loads
from preprocessor.chatbot import arms, context_export as ce  # noqa: E402

ANSWER = '{"tags": {"1": ["fyi"]}}'
LIMIT = "You have hit your usage limit"
FAKE = """#!/bin/sh
echo {name} >> "{log}"
cat > /dev/null
if [ -e "{down}" ]; then echo '{bad}'; echo "{limit}" >&2; exit 1; fi
echo '{good}'
"""


def _events(name: str) -> tuple[str, str]:
    """What the program prints for an answer, and for a run at its limit."""
    if name == "claude":
        return json.dumps({"type": "result", "result": ANSWER, "total_cost_usd": 0}), ""
    return (json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": ANSWER}}),
            json.dumps({"type": "turn.failed", "error": {"message": LIMIT}}))


class Computer:
    """One made-up computer: the resident's home with the models in `up`,
    and both programs on the owner's PATH."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.log = tmp_path, tmp_path / "calls"
        self.home, self.private = tmp_path / "resident", tmp_path / "private"
        self.private.mkdir(mode=0o700)
        self.owner_bin = tmp_path / "bin"
        self.mp = monkeypatch
        self.log.write_text("")

    def _program(self, folder: Path, name: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        good, bad = _events(name)
        p = folder / name
        p.write_text(FAKE.format(name=name, log=self.log, down=self.tmp / f"{name}-down", bad=bad, good=good,
                                 limit=LIMIT))
        p.chmod(0o755)

    def set(self, *up: str) -> "Computer":
        for name in ("claude", "codex"):
            self._program(self.owner_bin, name)
            if name in up:
                self._program(self.home / ".local" / "bin", name)
        if "codex" in up:
            (self.home / ".codex").mkdir(exist_ok=True)
            (self.home / ".codex" / "auth.json").write_text("{}")
        return self

    def fail(self, name: str) -> None:
        (self.tmp / f"{name}-down").write_text("")

    def called(self) -> list[str]:
        """The programs called since the last look."""
        out = self.log.read_text().split()
        self.log.write_text("")
        return out

    def switch(self, model: str = "") -> None:
        block = ea_config.routing_from_block({"tasks": {}, **({"hosted_default": model} if model else {})})
        self.mp.setattr(ea_config, "get_routing", lambda *a, **k: block)
        self.mp.setattr(ea_config, "get_routing_source", lambda *a, **k: (block, "routing.json"))


@pytest.fixture
def computer(tmp_path, monkeypatch):
    import codex_harness
    import mail_privacy
    c = Computer(tmp_path, monkeypatch)
    c.owner_bin.mkdir()
    sudo = c.owner_bin / "sudo"
    sudo.write_text('#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do [ "$1" = -u ] && shift; shift; done\nexec "$@"\n')
    sudo.chmod(0o755)
    (c.home / ".local" / "state" / "ea-lanes").mkdir(parents=True)
    monkeypatch.setenv("PATH", f"{c.owner_bin}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("EA_BOT_HOME", str(c.home))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(c.private))
    for name in ("EA_CLAUDE_BIN", "CLAUDE_BIN", "EA_CODEX_BIN", "EA_HARNESS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(mr, "RESIDENT_PATH", (".local/bin",))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(codex_harness, "BOT_HOME", c.home)
    monkeypatch.setattr(codex_harness, "resident_path", lambda *a, **k: [str(c.home / ".local/bin"), "/usr/bin", "/bin"])
    monkeypatch.setattr(mail_privacy, "EA_BOT_HOME", c.home)
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    monkeypatch.setattr(mail_tagger, "_owner_state_dir", lambda: c.private)
    # On a Mac the owner's Codex starts only after its check
    # (tests/test_codex_owner_check_macos.py); these tests are about which
    # model is chosen.
    monkeypatch.setattr(hosted_text, "owner_checked", lambda exe: True)
    import codex_cli
    monkeypatch.setattr(codex_cli, "resident_program", lambda: str(c.home / ".local/bin/codex"))
    c.switch()
    return c


def _other(model: str) -> str:
    return {"claude": "codex", "codex": "claude"}[model]


# ── one model set up ──────────────────────────────────────────────────

@pytest.mark.parametrize("only", ["claude", "codex"])
@pytest.mark.parametrize("switch", ["", "claude", "codex"])
def test_with_one_model_every_routed_task_runs_on_it_whatever_the_switch_says(computer, only, switch):
    computer.set(only).switch(switch)
    assert mr.set_up() == [only]
    for task in mr.TASKS:
        r = hosted_text.run(task, "the text", "a-model", timeout=20)
        assert r["text"] == ANSWER and r["model_used"] == only and not r["fell_back"], (task, r)
        assert computer.called() == [only], task
    tags, _usage = mail_tagger.ask_model("the text")
    assert tags and computer.called() == [only], "the mail sort"
    for agent in [*mr.AGENT_TASK, "an-agent-with-no-task"]:
        assert mr.harness(agent) == only, agent
    for lane in ("main", "sched-channel", "sched-draft", "project"):
        tier = model_tiers.resolve(lane=lane, user_msg="hello", routing=ea_config.get_routing())["tier"]
        assert mr.for_model(tier).key == only, lane
    for arm in ("claude", "codex"):
        assert mr.for_model(mr.run_arm(arm)).key == only
    assert mr.fallback(only) == ""


@pytest.mark.parametrize("only", ["claude", "codex"])
def test_with_one_model_a_failed_call_ends_and_says_what_to_do(computer, only):
    computer.set(only).switch(_other(only))
    computer.fail(only)
    for task in mr.TASKS:
        r = hosted_text.run(task, "the text", "a-model", timeout=20)
        assert not r["text"] and r["rc"], task
        assert computer.called() == [only], task
    if only == "codex":
        assert r["failed"] == (":warning: Codex hit a usage limit. Wait until the limit resets, then try again.")
    assert mail_tagger.ask_model("the text") == ({}, {})
    assert computer.called() == [only], "the messages stay for the next tick"


@pytest.mark.parametrize("only", ["claude", "codex"])
def test_naming_the_other_model_in_a_message_runs_the_one_that_is_set_up_and_says_so(computer, only):
    computer.set(only)
    tag = {"claude": "codex", "codex": "opus"}[only]
    pick = model_tiers.resolve(lane="main", user_msg="hello", tag=tag, routing=ea_config.get_routing())
    assert mr.for_model(pick["tier"]).key == only and pick["note"] == "not-set-up"
    assert "the model you named is not set up" in model_tiers.label(pick["tier"], note=pick["note"])


# ── both set up ───────────────────────────────────────────────────────

@pytest.mark.parametrize("switch", ["claude", "codex"])
def test_with_both_the_switch_decides(computer, switch):
    computer.set("claude", "codex").switch(switch)
    for task in mr.TASKS:
        # A reply is written by the model that runs the turn: such a task
        # has no model of its own, and asked alone it is Claude's.
        want = "claude" if task in mr.TURN_TASKS else switch
        assert hosted_text.run(task, "the text", "a-model", timeout=20)["model_used"] == want, task
        assert computer.called() == [want], task
    mail_tagger.ask_model("the text")
    assert computer.called() == [switch]
    assert {mr.harness(a) for a in mr.AGENT_TASK} == {switch}


def test_with_both_claude_takes_a_call_codex_gave_no_answer_to_and_never_the_other_way(computer):
    computer.set("claude", "codex").switch("codex")
    computer.fail("codex")
    r = hosted_text.run("briefing", "the text", "a-model", timeout=20)
    assert r["text"] == ANSWER and r["model_used"] == "claude" and r["fell_back"]
    assert computer.called() == ["codex", "claude"]
    assert mail_tagger.ask_model("the text")[0] and computer.called() == ["codex", "claude"]
    (computer.tmp / "codex-down").unlink()
    computer.switch("claude")
    computer.fail("claude")
    assert not hosted_text.run("briefing", "the text", "a-model", timeout=20)["text"]
    assert computer.called() == ["claude"]


def test_with_no_switch_the_computer_with_both_runs_as_one_with_claude_alone(computer):
    computer.set("claude", "codex")
    assert set(mr.hosted_map().values()) == {"claude"}
    computer.switch("codex")
    assert mr.hosted_map()["chat"] == "codex" and mr.hosted_default() == "codex"


# ── what "set up" means ───────────────────────────────────────────────

def test_a_limit_or_a_lost_sign_in_never_makes_a_model_not_set_up(computer):
    """The program and its login file are the fact; a run that fails today
    is not."""
    computer.set("claude", "codex").switch("codex")
    computer.fail("codex")
    for _ in range(3):
        hosted_text.run("briefing", "the text", "a-model", timeout=20)
    assert mr.set_up() == ["claude", "codex"] and mr.hosted_model("briefing") == "codex"
    assert not (computer.private / mr.SET_UP_FILE).exists(), "a run writes no record"
    (computer.home / ".codex" / "auth.json").unlink()   # signed out by hand: Codex was removed from use
    assert mr.set_up() == ["claude"]


def test_the_record_outranks_the_computer_and_a_dropped_line_asks_it_again(computer, capsys):
    computer.set("claude")
    assert mr.main(["set-up", "--add", "codex"]) == 0
    record = computer.private / mr.SET_UP_FILE
    assert record.stat().st_mode & 0o777 == 0o600 and mr.set_up() == ["claude", "codex"]
    assert mr.main(["set-up", "--remove", "claude"]) == 0 and mr.set_up() == ["codex"]
    capsys.readouterr()
    assert mr.main(["needs", "claude"]) == 3
    assert capsys.readouterr().out == "Claude is not set up on this computer. Codex is.\n"
    assert mr.main(["set-up", "--look", "claude"]) == 0 and mr.set_up() == ["claude", "codex"]
    assert mr.main(["set-up", "--look", "codex"]) == 0 and mr.set_up() == ["claude"]
    capsys.readouterr()
    assert mr.main(["set-up", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"set_up": ["claude"], "recorded": {}}


@pytest.mark.parametrize("text, mode", [("{not json", 0o600), ('{"models": {"codex": "yes"}}', 0o600),
                                        ('{"models": {"other": true}}', 0o600), ("[]", 0o600),
                                        ('{"models": {"codex": true}}', 0o666)])
def test_a_record_that_cannot_be_used_starts_nothing_and_says_so(computer, capsys, text, mode):
    computer.set("claude", "codex")
    record = computer.private / mr.SET_UP_FILE
    record.write_text(text)
    record.chmod(mode)
    r = hosted_text.run("briefing", "the text", "a-model", timeout=20)
    assert not r["text"] and "cannot read its list of the models" in r["failed"] and str(record) in r["failed"]
    assert mail_tagger.ask_model("the text") == ({}, {})
    assert computer.called() == []
    capsys.readouterr()
    assert mr.main(["harness", "--agent", "morning-briefing"]) == 3
    assert "cannot read its list" in capsys.readouterr().out


def test_the_resident_works_from_the_computer_and_changes_no_record(computer, monkeypatch):
    computer.set("claude", "codex")
    mr.mark_set_up("codex", False)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    assert mr.set_up() == ["claude", "codex"]
    with pytest.raises(mr.RoutingRefused):
        mr.mark_set_up("claude", False)


def test_no_model_recorded_as_set_up_starts_nothing(computer):
    computer.set()
    for m in mr.HOSTED:
        mr.mark_set_up(m, False)
    r = hosted_text.run("chat", "the text", "a-model", timeout=20)
    assert r["failed"] == "Claude is not set up on this computer." and r["rc"] == 127
    with pytest.raises(mr.NotSetUp):
        mr.harness("morning-briefing")
    assert computer.called() == []


# ── Settings ──────────────────────────────────────────────────────────

def test_settings_names_the_one_model_and_the_choice_appears_with_the_second(computer):
    computer.set("codex")
    one = mr.payload()
    assert one["set_up"] == ["codex"] and one["hosted_default"] == "codex"
    names = {r["task"]: r["hosted_name"] for r in one["rows"]}
    assert names["briefing"] == "Codex"
    assert names["mail"] == names["drafting"] == mr.TURN_MODEL == "the model that runs the turn"
    with pytest.raises(mr.RoutingRefused) as no:
        mr.save({}, hosted_default="claude")
    assert str(no.value) == "Claude is not set up on this computer. Codex is."
    with pytest.raises(mr.RoutingRefused) as no:
        mr.save({}, hosted={"briefing": "claude"})
    assert str(no.value) == "Claude is not set up on this computer. Codex is."
    computer.set("claude", "codex")
    assert mr.payload()["set_up"] == ["claude", "codex"]
    mr.save({}, hosted_default="claude")


# ── a turn that had started work ──────────────────────────────────────

@pytest.mark.parametrize("command", [
    "cat a.txt | head -3", "jq .x f.json 2>/dev/null", "bash -lc 'ls -l && grep -n x y'",
    "python3 /home/ea-bot/ea-system/preprocessor/ledger.py get --id 4",
    "python3 /home/ea-bot/ea-system/preprocessor/mail_actions.py search --provider outlook --query x",
    "sed -n 1,20p notes.md", "find . -name '*.py'"])
def test_a_known_read_is_no_start_of_work(command):
    assert not hosted_failure.changes_something(command)


@pytest.mark.parametrize("command", [
    "echo x > a.txt", "rm a.txt", "cat $(some-program)", "sed -i s/a/b/ f", "find . -delete",
    "python3 /home/ea-bot/ea-system/preprocessor/ledger.py add --type task",
    "python3 /home/ea-bot/ea-system/preprocessor/mail_actions.py create-reply --provider outlook",
    "python3 notes.py", "bash run.sh", "ls && rm a", "an-unknown-program", "cat 'a"])
def test_any_other_command_counts_as_started_work(command):
    assert hosted_failure.changes_something(command)


def _codex_turn(monkeypatch, events, error="timed out after 600 s"):
    from preprocessor import codex_turn

    def run_turn(prompt, *, on_event, **_k):
        for ev in events:
            on_event(ev)
        return {"harness_error": error}
    monkeypatch.setattr(codex_turn, "run_turn", run_turn)
    return arms._codex_turn_live(prompt="p", fresh_prompt="p", run_id="r1", thread_ts="1.2", lane="main")


def _command(text, state="completed"):
    return {"type": f"item.{state}", "item": {"type": "command_execution", "command": text, "aggregated_output": "ok"}}


def test_a_codex_turn_that_changed_something_is_not_handed_to_claude(monkeypatch):
    draft = "python3 /x/preprocessor/mail_actions.py create-reply --provider outlook"
    for events in ([_command(draft)], [_command(draft, "started")],
                   [{"type": "item.started", "item": {"type": "file_change"}}],
                   [{"type": "item.started", "item": {"type": "mcp_tool_call"}}]):
        cr, rec = _codex_turn(monkeypatch, events)
        assert rec["started_work"] and cr is not None, "the turn ends here"
        assert cr.output == (":warning: Codex timed out. It had already started the work. "
                             "Check any cards below before retrying.")
    cr, _rec = _codex_turn(monkeypatch, [_command(draft)])
    assert [c[0] for c in cr.tool_calls] == ["Bash"], "the cards of what it staged can appear"


def test_a_codex_turn_that_only_read_may_be_taken_over(monkeypatch):
    cr, rec = _codex_turn(monkeypatch, [_command("cat notes.md"), {"type": "item.completed",
                                                                  "item": {"type": "reasoning"}}])
    assert cr is None and not rec["started_work"]


# ── a scheduled run (run-agent.sh) ────────────────────────────────────

def _python(computer) -> str:
    """A `python3` whose model_routing.py runs as the owner's and looks for
    the programs in the made-up home alone."""
    shim = computer.tmp / "shim.py"
    shim.write_text("import sys\nsys.path.insert(0, sys.argv[1].rsplit('/', 1)[0])\n"
                    "import owner_trust, model_routing\nowner_trust.is_owner_process = lambda: True\n"
                    "model_routing.RESIDENT_PATH = ('.local/bin',)\nraise SystemExit(model_routing.main(sys.argv[2:]))\n")
    exe = computer.owner_bin / "python3"
    exe.write_text(f'#!/bin/sh\ncase "$1" in */model_routing.py) exec "{sys.executable}" "{shim}" "$@" ;; esac\n'
                   f'exec "{sys.executable}" "$@"\n')
    exe.chmod(0o755)
    return str(exe)


def _route(computer, agent="morning-briefing", harness=""):
    """The part of run-agent.sh that picks the model, run for real."""
    src = (ROOT / "run-agent.sh").read_text()
    start = src.index('CODEX_LANE=0\nROUTED_HARNESS=""\n')
    block = src[start:src.index('if [[ "$CODEX_LANE" == 1 ]]; then\n    log "Invoking', start)]
    script = ("set -euo pipefail\nlog() { :; }\nCLAUDE_OUTPUT=''; RUN_FAILED_WHY=''; REMOTE_BRIEFING=0\n"
              + block + 'echo "codex=$CODEX_LANE done=$REMOTE_BRIEFING"\necho "$CLAUDE_OUTPUT"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env={
        **os.environ, "AGENT": agent, "PYTHON3": _python(computer), "SCRIPT_DIR": str(ROOT),
        "EA_DIR": str(computer.tmp / "ea"), "LOG_FILE": str(computer.tmp / "log"), "EA_HARNESS": harness})
    assert r.returncode == 0, r.stderr
    first, _, said = r.stdout.partition("\n")
    return first, said.strip()


def _record(computer, **marks):
    p = computer.private / mr.SET_UP_FILE
    p.write_text(json.dumps({"models": {"claude": False, "codex": False, "antigravity": False, **marks}}))
    p.chmod(0o600)


def test_a_scheduled_run_starts_the_model_that_is_set_up_or_none(computer):
    computer.set("claude", "codex")
    for agent in ("morning-briefing", "list-digest", "an-agent-with-no-task"):
        _record(computer, codex=True)
        assert _route(computer, agent) == ("codex=1 done=0", ""), agent
        _record(computer, claude=True)
        assert _route(computer, agent) == ("codex=0 done=0", ""), agent
    assert _route(computer, harness="codex") == ("codex=0 done=0", ""), "EA_HARNESS names a model that is not here"
    _record(computer, claude=True, codex=True)
    assert _route(computer, harness="codex") == ("codex=1 done=0", "")
    _record(computer)
    assert _route(computer) == ("codex=0 done=1", ":warning: morning-briefing did not run. "
                                                  "Claude is not set up on this computer.")
    (computer.private / mr.SET_UP_FILE).write_text("{")
    first, said = _route(computer)
    assert first == "codex=0 done=1" and "cannot read its list of the models" in said


def test_no_script_or_owner_program_takes_claude_when_the_question_fails():
    for name in ("run-agent.sh", "run-plugin.sh"):
        assert "echo claude" not in (ROOT / name).read_text(), name


def test_the_line_for_a_run_that_did_not_finish(capsys, monkeypatch):
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO("401 Unauthorized"))
    assert hosted_failure.main(["ended", "--model", "codex", "--again", "ask for it again in chat"]) == 0
    assert capsys.readouterr().out == (
        ":warning: The bot’s Codex account needs to sign in. Sign in to Codex again on the computer that "
        "runs it, then ask for it again in chat.\n")


# ── the context export ────────────────────────────────────────────────

@pytest.fixture
def export(tmp_path, monkeypatch, computer):
    """run(claude_writes) -> (posts, the briefing that went into the file)."""
    posts, briefings = [], []
    ea = tmp_path / "ea"
    front = SimpleNamespace(post=lambda **k: posts.append(k.get("text", "")) or "1.1",
                            thread_replies=lambda *a, **k: [], upload=lambda **k: None,
                            upload_file=lambda *a, **k: None)
    monkeypatch.setattr(ce, "FRONTEND", front)
    monkeypatch.setattr(ce, "EA_DIR", ea)
    monkeypatch.setattr(ce, "EA_BOT_HOME", str(computer.home))
    monkeypatch.setattr(ce, "MODEL", "a-model")
    monkeypatch.setattr(ce, "SCRIPT_DIR", ROOT)
    monkeypatch.setattr(ce, "_DISALLOWED_TOOLS", "")
    monkeypatch.setattr(ce, "_swap_reaction", lambda *a: None)
    monkeypatch.setattr(ce, "_remote_text", lambda *a, **k: "")
    monkeypatch.setattr(ce, "_build_claude_md", lambda *a: "")
    monkeypatch.setattr(ce, "_resident_write_grants", lambda: "")
    monkeypatch.setattr(ce, "_sudo_claude_cmd", lambda args: ["sudo", "-u", "ea-bot",
                                                             str(computer.home / ".local/bin/claude"), *args])
    files = {}
    monkeypatch.setattr(ce, "_resident_io", SimpleNamespace(
        make_dir=lambda *a: True, read_text=lambda p: files.get(str(p)),
        replace_text=lambda p, text, mode: files.update({str(p): text}) or True))
    monkeypatch.setattr(ce._chat, "private_dir", lambda: computer.private)
    real = subprocess.run

    def run(cmd, *a, **k):
        if cmd[0] != "python3":
            return real(cmd, *a, **k)
        if "package" in cmd:
            out = Path(cmd[cmd.index("--export-dir") + 1])
            briefings.append((out / "briefing.md").read_text())
        return SimpleNamespace(returncode=1, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", run)

    def go():
        posts.clear()
        briefings.clear()
        files.clear()
        ce._handle_context_export("ea", "1.2", "1.3")
        return posts, briefings[0]
    return go


def test_the_context_export_uses_the_model_that_is_set_up(computer, export, caplog):
    caplog.set_level(logging.CRITICAL)
    computer.set("codex")
    posts, text = export()
    assert text == ANSWER and computer.called() == ["codex"]
    computer.fail("codex")
    posts, text = export()
    assert computer.called() == ["codex"] and text != ANSWER, "the plain record stands in"
    said = [p for p in posts if "Codex hit a usage limit." in p]
    assert len(said) == 1 and said[0].endswith("with no summary.")


def test_the_context_export_on_claude_runs_claude_alone(computer, export, caplog):
    caplog.set_level(logging.CRITICAL)
    computer.set("claude")
    _posts, _text = export()
    assert computer.called() == ["claude"]
    computer.set("claude", "codex").switch("codex")
    _posts, text = export()
    assert computer.called() == ["codex"] and text == ANSWER
    computer.fail("codex")
    export()
    assert computer.called() == ["codex", "claude"]


# ── the resident session and its shell, both Claude's ─────────────────

def test_the_resident_session_is_used_only_where_claude_is_set_up(computer, monkeypatch):
    import resident_bridge
    monkeypatch.setattr(ea_config, "load", lambda *a, **k: {"resident_mode": True})
    computer.set("codex")
    assert not resident_bridge.enabled()
    computer.set("claude", "codex")
    assert resident_bridge.enabled()


def test_the_resident_pane_does_not_start_without_claude(computer):
    computer.set("codex")
    _python(computer)
    tmux = computer.owner_bin / "tmux"
    tmux.write_text(f'#!/bin/sh\necho tmux >> "{computer.log}"\nexit 1\n')
    tmux.chmod(0o755)
    r = subprocess.run(["bash", str(ROOT / "scripts" / "ea-resident-pane.sh"), "ensure"], capture_output=True,
                       text=True, timeout=60, env=dict(os.environ))
    assert r.returncode == 0, r.stderr
    assert "Claude is not set up on this computer. Codex is." in r.stdout and "does not start" in r.stdout
    assert computer.called() == []


# ── writing with no email-author subagent ─────────────────────────────

def test_every_guide_says_who_writes_where_there_is_no_email_author():
    for doc in ("CLAUDE.md", "docs/ea/letters.md", "docs/ea/reviews.md", "prompts/CLAUDE-scheduling.md"):
        text = " ".join((ROOT / doc).read_text().split())
        assert "(Codex has none)" in text and "docs/ea/drafting-voice.md" in text, doc
    import codex_harness
    suffix = codex_harness.codex_suffix(Path("/x/.ea"), "chat", live=True, mediated=False)
    assert "you write it yourself" in suffix and "docs/ea/drafting-voice.md" in suffix
