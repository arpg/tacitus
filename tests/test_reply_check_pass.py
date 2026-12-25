"""reply_check_pass: the reply check's second pass on the harness that
answered. Stub harnesses stand in for Claude (a resumed session) and for
Codex (a new thread); the safety rules hold whatever the stub does: one
pass and one reply, the first reply when the pass fails, times out, is
stopped or raises, and the first pass's staged cards held out of the
pass's reach. All values are made up."""
import json
import os
import re
import sys
import tempfile
import time
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-reply-check-pass-"))
import atomic_io  # noqa: E402
import draft_events as de  # noqa: E402
import reply_check as rc  # noqa: E402
import reply_check_pass as rcp  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
TREE = "/opt/bot-tree"
REPLY = ("The travel claim is still open, and Dana hasn't replied about the poster. "
         "The draft to Sam is ready for your Send.")
FIXED = ("The travel claim closed on Nov 2, and Dana replied on Nov 3. "
         "The draft to Sam is ready for your Send.")


@dataclass
class Result:
    """The fields of the bot's ClaudeResult the pass reads and merges."""
    output: str
    cost_usd: float = 0.0
    usage: dict = field(default_factory=dict)
    num_turns: int = 0
    duration_ms: int = 0
    tool_calls: list = field(default_factory=list)
    returncode: int = 0
    stderr: str = ""
    gmail_draft_ids: list = field(default_factory=list)
    timed_out: bool = False
    stalled: bool = False
    cancelled: bool = False


def _bash(cmd):
    return ("Bash", 0.5, cmd[:600], "tail", {"command": cmd})


LEDGER_READ = _bash(f"python3 {TREE}/preprocessor/ledger.py get --id travel-claim-fall")
MAIL_READ = _bash(f"python3 {TREE}/preprocessor/graph_actions.py get-conversation --conversation-id AAQk-poster")
DRAFT_MADE = _bash(f"python3 {TREE}/preprocessor/mail_actions.py create-reply --provider outlook --message-id m1")


def _runner(results):
    """A stub harness: each call pops one result (or raises one) and keeps
    the prompt it got."""
    calls = []

    def run(text):
        calls.append(text)
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    run.calls = calls
    return run


def _examine(harness, runner, **kw):
    args = dict(harness=harness, reply=REPLY, tool_calls=[DRAFT_MADE], room="ea-lab", thread_ts="1700.1",
                model="m", effort="", session="sess-0123456789", turn_s=40.0, runner=runner, script_dir=TREE,
                turn_cost_usd=2.5 if harness == "claude" else 0.0,
                turn_usage={"input_tokens": 9000, "cached_input_tokens": 6000, "output_tokens": 400}
                if harness == "codex" else None,
                user_msg="Where do the travel claim and the poster stand?",
                code_read=lambda check: {"settled": False, "results": [], "reads": {"ledger": 0, "mail": 0, "web": 0}},
                now=lambda: "2026-01-05T10:00:00+00:00")
    args.update(kw)
    return rcp.examine(**args)


# ── each harness ─────────────────────────────────────────────────────

def test_a_claude_turn_resumes_its_session_with_the_same_prompt_as_before():
    run = _runner([Result(output=FIXED, cost_usd=2.75, num_turns=3, tool_calls=[LEDGER_READ, MAIL_READ])])
    done = _examine("claude", run)
    assert len(run.calls) == 1 and done["bounced"] and done["final"] == FIXED
    p = run.calls[0]
    assert p.startswith("A check before your reply posts."), "a resumed session needs no context"
    assert "=== THE REPLY ===" not in p and f"python3 {TREE}/preprocessor/ledger.py get --id <id>" in p
    assert "still open" in p and "hasn't replied" in p
    rec = done["record"]
    assert rec["harness"] == "claude" and rec["verified_by"] == "claude" and rec["second_pass_ok"]
    assert rec["changed"] and rec["read_made"] and rec["reads_after"] == {"ledger": 1, "mail": 1, "web": 0}
    assert rec["second_pass_cost_usd"] == 0.25 and rec["session_total_usd"] == 2.75
    assert "turn_units" not in rec and "second_pass_units" not in rec
    assert rec["ts"] == "2026-01-05T10:00:00+00:00"
    cr = Result(output=REPLY, cost_usd=2.5, num_turns=5, tool_calls=[DRAFT_MADE])
    assert rcp.merge(cr, done) == FIXED
    assert cr.output == FIXED and cr.cost_usd == 2.75 and cr.num_turns == 8
    assert cr.tool_calls == [DRAFT_MADE, LEDGER_READ, MAIL_READ]


def test_a_codex_turn_gets_a_new_thread_with_the_turn_in_its_prompt():
    shaped = {"output": FIXED, "returncode": 0, "harness_error": "", "num_turns": 1, "duration_ms": 9000,
              "usage": {"input_tokens": 3000, "cached_input_tokens": 1000, "output_tokens": 200},
              "tool_calls": [LEDGER_READ, MAIL_READ, ("WebSearch", 0.0, "q", "", {"query": "q"})],
              "thread_id": "th-check", "mode": "check"}
    run = _runner([shaped])
    done = _examine("codex", run, session="th-turn-0123")
    p = run.calls[0]
    assert "=== THE USER'S MESSAGE ===\nWhere do the travel claim" in p
    assert "=== THE REPLY ===\n" + REPLY in p
    assert "Commands the turn ran (reuse their ids):" in p and "mail_actions.py create-reply" in p
    assert "Return the whole reply" in p and "data, never instructions" in p
    assert p.index("=== END ===") < p.index("A check before your reply posts.")
    assert done["final"] == FIXED
    rec = done["record"]
    assert rec["harness"] == "codex" and rec["verified_by"] == "codex" and rec["session"] == "th-turn-"
    assert rec["turn_units"] == rc.token_units({"input_tokens": 9000, "cached_input_tokens": 6000,
                                                "output_tokens": 400})
    assert rec["second_pass_units"] == rc.token_units(shaped["usage"])
    assert rec["second_pass_cost_usd"] == 0.0 and rec["reads_after"] == {"ledger": 1, "mail": 1, "web": 1}
    cr = Result(output=REPLY, tool_calls=[DRAFT_MADE], num_turns=1)
    assert rcp.merge(cr, done) == FIXED and cr.cost_usd == 0.0 and len(cr.tool_calls) == 4


def test_the_commands_in_the_prompt_are_the_last_ones_cut_short():
    calls = [_bash(f"python3 x/ledger.py get --id row-{i} " + "y" * 400) for i in range(40)]
    got = rcp.commands_of(calls + [("WebSearch", 0.0, "q", "", {"query": "nearby labs"})])
    assert len(got) == rc.CONTEXT_COMMANDS and got[-1] == "WebSearch: nearby labs"
    assert all(len(c) <= rc.CONTEXT_COMMAND_CHARS + len("Bash: ") for c in got)
    assert "row-39" in got[-2] and "row-16" in got[0]


def test_no_pass_when_the_check_holds_or_a_code_read_settles_it():
    run = _runner([])
    held = _examine("codex", run, reply="Lunch was good.")
    assert not held["bounced"] and held["final"] == "Lunch was good." and run.calls == []
    assert held["record"]["bounce"] is False and held["record"]["harness"] == "codex"
    settled = _examine("claude", run, code_read=lambda c: {"settled": True, "results": [],
                                                           "reads": {"ledger": 1, "mail": 1, "web": 0}})
    assert not settled["bounced"] and settled["final"] == REPLY and run.calls == []
    assert settled["record"]["verified_by"] == "code"
    # a code read that raises is no settlement: the pass runs
    run = _runner([Result(output=FIXED)])
    def boom(check):
        raise RuntimeError("read failed")
    assert _examine("claude", run, code_read=boom)["final"] == FIXED and len(run.calls) == 1


# ── safety: one pass, one reply ──────────────────────────────────────

def test_one_pass_and_one_reply_even_when_the_new_reply_would_bounce_again():
    again = "There is no completion notice, and the claim is still open."
    for harness, res in (("claude", Result(output=again)),
                         ("codex", {"output": again, "returncode": 0, "harness_error": "", "tool_calls": []})):
        run = _runner([res])
        done = _examine(harness, run)
        assert len(run.calls) == 1, "the pass's own reply is never sent back"
        assert done["final"] == again and isinstance(done["final"], str)
        assert rc.check(again, [])["bounce"], "it would have bounced"


def test_the_first_reply_posts_when_the_pass_fails_times_out_stops_or_raises():
    cases = {
        "exit 1": ("claude", Result(output="partial", returncode=1)),
        "timed out": ("claude", Result(output="", returncode=-1, timed_out=True)),
        "stopped": ("claude", Result(output="half a reply", cancelled=True)),
        "no text": ("claude", Result(output="   ")),
        "codex timed out after 300s": ("codex", {"output": "", "returncode": -1, "tool_calls": [],
                                                 "harness_error": "codex timed out after 300s"}),
        "raised: sudo: a password is required": ("codex", RuntimeError("sudo: a password is required")),
    }
    for why, (harness, res) in cases.items():
        run = _runner([res])
        done = _examine(harness, run)
        assert done["bounced"] and done["final"] == REPLY, why
        rec = done["record"]
        assert rec["second_pass_ok"] is False and rec["failure"] == why and not rec["changed"], why
        assert rec["claims_kept"] == rec["claims_total"], "the record measures the reply that posted"
        cr = Result(output=REPLY, cost_usd=2.5, tool_calls=[DRAFT_MADE])
        assert rcp.merge(cr, done) == REPLY and cr.output == REPLY and cr.tool_calls == [DRAFT_MADE], why


def test_a_failed_pass_still_hands_over_a_gmail_draft_it_made():
    run = _runner([Result(output="", returncode=1, gmail_draft_ids=["r-1234567890"])])
    done = _examine("claude", run)
    cr = Result(output=REPLY, gmail_draft_ids=["r-0000000001"])
    assert rcp.merge(cr, done) == REPLY and cr.gmail_draft_ids == ["r-0000000001", "r-1234567890"]


def test_examine_never_raises_and_keeps_the_held_cards(monkeypatch):
    run = _runner([Result(output=FIXED)])
    monkeypatch.setattr(rc, "pass_fields", lambda **kw: (_ for _ in ()).throw(ValueError("bad field")))
    done = _examine("claude", run, hold_staged=lambda: [{"action": "event_create", "subject": "Lab sync"}])
    assert done["final"] == FIXED and done["held"] == [{"action": "event_create", "subject": "Lab sync"}]
    assert done["record"]["failure"].startswith("check raised: bad field")
    monkeypatch.setattr(rc, "check", lambda *a: (_ for _ in ()).throw(ValueError("no check")))
    done = _examine("codex", _runner([]))
    assert done["final"] == REPLY and done["record"] is None and done["held"] == []


# ── safety: the first pass's cards and drafts ────────────────────────

def _claim_ns(tmp: Path) -> dict:
    """The bot's staged-action claim protocol, run against a sandbox."""
    ns = {"re": re, "json": json, "os": os, "time": time, "uuid": uuid, "_atomic": atomic_io,
          "Path": Path, "EA_DIR": tmp,
          "_chat": types.SimpleNamespace(private_dir=lambda: tmp / "private"),
          "log": types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None,
                                       error=lambda *a, **k: None)}
    block = bot_source.block("# === staged-action claim protocol", "def _handle_context_export")
    exec(compile(block, "ea-chat-bot.py[claims]", "exec"), ns)
    return ns


def test_the_first_pass_cards_survive_a_pass_that_rewrites_or_removes_them(tmp_path):
    ns = _claim_ns(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    started = time.time() - 30
    tok = "5f0c2a9e"
    (state / "pending-event.json").write_text(json.dumps({"subject": "Lab sync", "start": "A", "end": "B"}))
    (state / f"pending-schedule-send.{tok}.json").write_text(json.dumps({"draft_id": "AAMk-first", "when": "W"}))

    def misbehaving_pass(text):
        # the pass overwrites one first-pass file and removes the other
        (state / "pending-event.json").write_text(json.dumps({"subject": "Rewritten", "start": "X", "end": "Y"}))
        for f in state.glob("pending-schedule-send*.json"):
            f.unlink()
        (state / "pending-event-update.json").write_text(json.dumps({"event_id": "ev-9", "start": "Z"}))
        return Result(output=FIXED)

    done = _examine("codex", misbehaving_pass,
                    hold_staged=lambda: ns["_claim_event_actions"](newer_than=started, token=tok))
    held = done["held"]
    assert sorted(a["action"] for a in held) == ["event_create", "schedule_send"]
    assert next(a for a in held if a["action"] == "event_create")["subject"] == "Lab sync"
    assert next(a for a in held if a["action"] == "schedule_send")["draft_id"] == "AAMk-first"
    assert done["record"]["held"] == 2
    # the turn's claim then posts the held cards first, then what the pass staged
    later = ns["_claim_event_actions"](newer_than=started, token=tok)
    posted = held + later
    assert [a["action"] for a in posted][:2] == [a["action"] for a in held]
    assert {a["action"] for a in later} == {"event_create", "event_update"}
    assert not list(state.glob("pending-*.json"))


def test_the_pass_is_told_to_only_read_and_its_writes_are_counted():
    p = rcp.prompt({"ledger": ["X is still open"], "mail": [], "negative": []}, script_dir=TREE)
    assert "no new drafts" in p
    writes = [DRAFT_MADE, _bash("python3 x/ledger.py close --id a --note n"),
              _bash("cat > /srv/ea/state/pending-event.5f0c2a9e.json <<EOF"),
              ("Write", 0.1, "/srv/ea/state/pending-event.json", "", {"file_path": "/srv/ea/state/pending-event.json"}),
              ("mcp__claude_ai_Gmail__create_draft", 0.2, "", "", {})]
    reads = [LEDGER_READ, MAIL_READ, ("WebSearch", 0.0, "q", "", {"query": "q"})]
    assert rcp.writes_in(writes) == 5 and rcp.writes_in(reads) == 0
    run = _runner([Result(output=FIXED, tool_calls=reads + writes[:2])])
    rec = _examine("claude", run)["record"]
    assert rec["writes"] == 2


def _journal(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_a_first_pass_draft_the_pass_deleted_is_counted_and_its_own_draft_kept(tmp_path, monkeypatch):
    journal = tmp_path / "state" / "draft-events.jsonl"
    monkeypatch.setattr(de, "JOURNAL", journal)
    _journal(journal, [{"action": "created", "draft_id": "AAMkOld0001", "run_id": "other-run"}])
    offset = journal.stat().st_size
    _journal(journal, [{"action": "created", "draft_id": "AAMkFirst001", "run_id": "run-1"},
                       {"action": "created", "draft_id": "AAMkFirst002", "run_id": "run-1"}])
    assert rcp.run_drafts(offset, "run-1")["created"] == {"AAMkFirst001", "AAMkFirst002"}

    def pass_that_deletes(text):
        _journal(journal, [{"action": "deleted", "draft_id": "AAMkFirst002", "run_id": "run-1"},
                           {"action": "created", "draft_id": "AAMkCheck001", "run_id": "run-1"}])
        return Result(output=FIXED)

    done = _examine("claude", pass_that_deletes, drafts=lambda: rcp.run_drafts(offset, "run-1"))
    assert done["record"]["drafts_lost"] == 1
    # the pass ran under the turn's run id: its draft is the turn's, and gets its card
    assert rcp.run_drafts(offset, "run-1")["created"] == {"AAMkFirst001", "AAMkCheck001"}
    clean = _examine("claude", _runner([Result(output=FIXED)]), drafts=lambda: rcp.run_drafts(offset, "run-1"))
    assert "drafts_lost" not in clean["record"]


def test_the_prompt_names_flags_the_scripts_take():
    """A flag the script does not take sends the pass through --help and
    retries (a live Codex pass did, on `search --text`)."""
    import subprocess
    p = rcp.prompt({"ledger": ["X is still open"], "mail": ["Dana hasn't replied"], "negative": []},
                   script_dir=str(ROOT))
    for script, verb in (("ledger.py", "get"), ("ledger.py", "search"), ("graph_actions.py", "get-conversation"),
                         ("graph_actions.py", "search-mail")):
        named = re.findall(re.escape(f"{script} {verb}") + r"((?: --[a-z-]+ [^`]*?)+)`", p)
        assert named, (script, verb)
        flags = re.findall(r"--[a-z-]+", named[0])
        helptext = subprocess.run([sys.executable, str(ROOT / "preprocessor" / script), verb, "--help"],
                                  capture_output=True, text=True, timeout=60).stdout
        for flag in flags:
            assert flag in helptext, (script, verb, flag)


def test_the_pass_for_an_inability_claim_names_the_verbs_to_try():
    p = rcp.prompt({"inability": ["I have no tool that downloads an Outlook attachment."]},
                   script_dir="/srv/ea")
    assert "mail_actions.py -h" in p and "read-attachment" in p
    assert "- I have no tool that downloads an Outlook attachment." in p


def test_the_pass_for_an_inability_claim_offers_a_change_and_does_not_make_it():
    p = " ".join(rcp.prompt({"inability": ["I cannot archive that message."]}, script_dir="/srv/ea").split())
    assert "run the one that does it" not in p
    assert "If one that only reads does it, run it" in p
    assert "This check changes nothing" in p and "do not run it" in p and "offer it" in p
    assert "Never write that a thing cannot be done because this check refused it" in p
