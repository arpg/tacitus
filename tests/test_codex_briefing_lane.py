#!/usr/bin/env python3
"""A scheduled lane on Codex goes through the checks of a lane on Claude.

The stretch of run-agent.sh from the model run to the claims check runs
here as it is, with the real codex_harness.py, open_claims_audit.py and
hosted_text.py under it. What stands in: `codex` and `claude` (fakes that
note each prompt and answer from a list), `sudo` (runs the command as this
account) and the owner check, which a scratch tree cannot pass. No model
runs and nothing is posted.

Usage:
    python3 -m pytest tests/test_codex_briefing_lane.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import hosted_failure as hf  # noqa: E402

GOOD = ":sunny: *Morning Briefing*\n:dart: 1. Answer the camera-ready form.\n"
NO_REPORT = "I updated the ledger and everything is in order."
LIMIT = "You've hit your usage limit. Upgrade to Pro or try again at 5:05 PM."
CAP = ("You hit your spend cap set by the owner of your workspace. "
       "Ask an owner to increase your spend cap to continue.")
NO_CREDITS = ("Your workspace is out of credits. Add credits to continue.",
              "Your workspace is out of credits. Ask your workspace owner to refill in order to continue.")

# A fake codex or claude: call N reads its prompt from stdin, keeps it with
# its arguments, and answers with replies/<name>/N (the last one repeats).
# A reply that starts with `!` is the program's own error.
FAKE = r'''#!{py}
import json, sys
from pathlib import Path
box = Path({box!r}); name = {name!r}; args = sys.argv[1:]
if name == "claude" and "-p" not in args:
    sys.exit(0)
seen = box / "seen" / name; seen.mkdir(parents=True, exist_ok=True)
n = len(list(seen.glob("*.json"))) + 1
(seen / f"{{n:02d}}.json").write_text(json.dumps({{"args": args, "prompt": sys.stdin.read()}}))
replies = sorted((box / "replies" / name).glob("*"))
if not replies:
    print("no answer is set up", file=sys.stderr); sys.exit(1)
text = replies[min(n, len(replies)) - 1].read_text()
bad = text.startswith("!")
if name == "codex":
    if bad:
        print(json.dumps({{"type": "turn.failed", "error": {{"message": text[1:]}}}})); sys.exit(1)
    print(json.dumps({{"type": "item.completed", "item": {{"id": "m", "type": "agent_message", "text": text}}}}))
    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
else:
    print(json.dumps({{"type": "result", "subtype": "success", "result": text.lstrip("!"), "total_cost_usd": 0}}))
    sys.exit(1 if bad else 0)
'''
# `sudo [-n] -u <user> env ...` as this account.
SUDO = '#!/bin/sh\nwhile [ "$1" != env ]; do shift; done\nexec "$@"\n'
# The scripts of the lane, as the owner's process. What they keep in the
# resident's space goes there directly: resident_io calls sudo by its path.
SHIM = '''import runpy, sys
sys.path.insert(0, {pre!r})
import owner_trust
owner_trust.is_owner_process = lambda: True
import resident_io
resident_io._owner_check = lambda: False
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''


def _program(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class Lane:
    def __init__(self, root: Path, hosted: dict | None):
        self.root, self.bot = root, root / "bot"
        self.ea = self.bot / ".ea"
        for d in ("state", "config", "logs", "docs"):
            (self.ea / d).mkdir(parents=True)
        (self.bot / ".local" / "state" / "ea-lanes").mkdir(parents=True)
        (root / "log").mkdir()
        self.private = root / "private"
        self.private.mkdir(mode=0o700)
        (self.ea / "state" / "briefing-latest.json").write_text("{}")
        (self.ea / "config" / "user-profile.json").write_text(json.dumps(
            {"name": "Kit Calloway", "email": "kit.calloway@example.edu"}))
        if hosted:
            f = self.private / "routing.json"
            f.write_text(json.dumps(hosted))
            f.chmod(0o600)
        for name in ("codex", "claude"):
            _program(self.bot / ".local" / "bin" / name,
                     FAKE.format(py=sys.executable, box=str(root), name=name))
            (root / "replies" / name).mkdir(parents=True)
        # both models are set up: Codex counts once its sign-in is there
        (self.bot / ".codex").mkdir()
        (self.bot / ".codex" / "auth.json").write_text("{}")
        _program(root / "bin" / "sudo", SUDO)
        (root / "shim.py").write_text(SHIM.format(pre=str(REPO / "preprocessor")))
        _program(root / "bin" / "python-owner",
                 f'#!/bin/sh\ncase "$1" in *.py) exec "{sys.executable}" "{root}/shim.py" "$@" ;; esac\n'
                 f'exec "{sys.executable}" "$@"\n')
        self.log = root / "log" / "run.log"

    def answers(self, name: str, *texts: str) -> None:
        for i, t in enumerate(texts, 1):
            (self.root / "replies" / name / f"{i:02d}").write_text(t)

    def calls(self, name: str) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted((self.root / "seen" / name).glob("*.json"))]

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("EA_", "GRAPH_", "CLAUDE"))}
        return {**env, "EA_DIR": str(self.ea), "EA_BOT_HOME": str(self.bot), "EA_BOT_SCRIPT_DIR": str(REPO),
                "EA_PRIVATE_DIR": str(self.private), "EA_AUDIT_NO_FETCH": "1", "HOME": str(self.root),
                "EA_CLAUDE_PROBE": "off",    # the probe names the account's real home
                "PATH": f"{self.root / 'bin'}{os.pathsep}{env['PATH']}"}

    def run(self, *, codex: bool, agent: str = "morning-briefing") -> dict:
        src = (REPO / "run-agent.sh").read_text()
        body = src[src.index("work_prompt_file() {"):src.index("# One line under the morning briefing")]
        set_up = {
            "PYTHON3": self.root / "bin" / "python-owner", "SCRIPT_DIR": REPO, "EA_DIR": self.ea,
            "STATE_DIR": self.ea / "state", "LOG_DIR": self.root / "log", "LOG_FILE": self.log,
            "OUTPUT_FILE": self.ea / "state" / "briefing-latest.json", "AGENT": agent,
            "TIMESTAMP": "20260902-070000", "MODEL": "opus", "ALLOWED_TOOLS": "Read", "DISALLOWED_TOOLS": "Agent",
            "EA_BOT_HOME": self.bot, "EA_BOT_SCRIPT_DIR": REPO, "PROMPT": "THE SKILL'S PROMPT",
            "WORK_RECORD_ON": 0, "REMOTE_BRIEFING": 0, "CODEX_LANE": int(codex), "RUN_FAILED_WHY": "",
            "LANE_NAME": "Codex" if codex else "Claude", "LANE_MODEL": "codex" if codex else "opus"}
        script = "set -euo pipefail\nCLAUDE_FLAGS=()\n" + "".join(
            f"{k}={_quote(str(v))}\n" for k, v in set_up.items()) \
            + 'log() { echo "[t] $*" >> "$LOG_FILE"; }\nwith_graph_secret() { "$@"; }\n' + body \
            + '\nprintf "%s\\0" "$CLAUDE_OUTPUT" "$VALIDATION" "$RUN_FAILED_WHY" "$LIST_DIGEST_DISPOSITION" "$AUDIT_SUMMARY"\n'
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=300,
                           stdin=subprocess.DEVNULL, env=self.env(), cwd=str(self.root))
        assert r.returncode == 0, (r.stderr[-1500:], self.log.read_text()[-1500:])
        post, validation, failed, digest, audit = r.stdout.split("\0")[:5]
        return {"post": post, "validation": validation, "failed": failed, "digest": digest,
                "audit": audit, "log": self.log.read_text()}


def _quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


@pytest.fixture
def lane(tmp_path):
    return lambda hosted=None: Lane(tmp_path, hosted)


ON_CODEX = {"hosted_default": "codex"}


def _row(lane: Lane) -> None:
    """An open row that the draft shows, and the closed reminders of the
    same reviews."""
    env = {**lane.env(), "PYTHONPATH": str(REPO / "preprocessor")}
    subprocess.run([sys.executable, "-c", "import ledger; ledger._get_db().close()"], env=env, check=True,
                   capture_output=True)
    db = sqlite3.connect(str(next(lane.ea.rglob("obligations-ledger.db"))))
    add = ("INSERT INTO ledger (id, type, status, description, last_action, conversation_id, date_identified, "
           "created_at, updated_at, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?)")
    now = datetime.now(timezone.utc)
    old, late = ((now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ") for d in (7, 1))
    db.execute(add, ("jrnl-review-0311", "deadline", "open", "2 JRNL manuscript reviews now due: 0311, 0420", "", "",
                     old, old, old, None))
    for n in ("0311", "0420"):
        db.execute(add, (f"response-{n}", "response_needed", "completed",
                         f"Needs response: Reviewer Assignments for Manuscript ID JRNL-2026-{n} are now due",
                         "The review was submitted.", f"conv-{n}", old, old, late, late))
    db.commit()
    db.close()


DRAFT = ":sunny: *Morning Briefing*\n:dart: 1. Submit the JRNL reviews 0311 and 0420 (jrnl-review-0311).\n"
VERDICT = json.dumps({"verdicts": [{"id": "jrnl-review-0311", "verdict": "done",
                                    "why": "Both reminder rows say the review was submitted."}]})
CORRECTED = ":sunny: *Morning Briefing*\n:white_check_mark: The JRNL reviews 0311 and 0420 are in."


# ── the lane on Codex ────────────────────────────────────────────────

def test_a_first_draft_that_is_no_report_gets_one_more_run_on_codex(lane):
    ln = lane(ON_CODEX)
    ln.answers("codex", NO_REPORT, GOOD)
    got = ln.run(codex=True)
    assert got["post"] == GOOD.strip() and got["validation"] == "ok" and not got["failed"]
    first, second = ln.calls("codex")
    assert "THE SKILL'S PROMPT" in first["prompt"] and "RETRY NOTICE" not in first["prompt"]
    assert "THE SKILL'S PROMPT" in second["prompt"]
    assert "RETRY NOTICE: Your previous attempt failed validation because: missing-format-anchor" in second["prompt"]
    assert ln.calls("claude") == []
    assert "Retrying Codex invocation (attempt 2/2)..." in got["log"] and "Retry succeeded" in got["log"]
    # the second run has its own label in the work record
    assert 'run_codex_lane "$RETRY_PROMPT" "${AGENT}-retry"' in (REPO / "run-agent.sh").read_text()


def test_a_draft_that_the_ledger_contradicts_is_corrected_on_the_chosen_model(lane):
    ln = lane(ON_CODEX)
    _row(ln)
    ln.answers("codex", DRAFT, VERDICT, CORRECTED)
    got = ln.run(codex=True)
    assert got["post"] == CORRECTED, got["log"]
    assert '"jrnl-review-0311"' in got["audit"]
    run, verdict, rewrite = ln.calls("codex")
    assert "jrnl-review-0311" in verdict["prompt"] and "response-0311" in verdict["prompt"]
    assert "Apply the corrections that follow" in rewrite["prompt"]
    # the two calls of the audit have no tools, the run has its own
    for call in (verdict, rewrite):
        assert "shell_tool" in " ".join(call["args"]) and "read-only" in " ".join(call["args"])
    assert "workspace-write" in " ".join(run["args"])
    assert ln.calls("claude") == []
    assert "codex answered" in got["log"]


def test_the_audit_goes_by_the_review_task_not_by_who_wrote_the_draft(lane):
    ln = lane({"hosted_default": "codex", "hosted": {"review": "claude"}})
    _row(ln)
    ln.answers("codex", DRAFT)
    ln.answers("claude", VERDICT, CORRECTED)
    got = ln.run(codex=True)
    assert got["post"] == CORRECTED, got["log"]
    assert len(ln.calls("codex")) == 1 and len(ln.calls("claude")) == 2


def test_a_usage_limit_in_the_audit_hands_it_over_and_no_model_leaves_the_draft(lane):
    ln = lane(ON_CODEX)
    _row(ln)
    ln.answers("codex", DRAFT, "!" + LIMIT)
    ln.answers("claude", VERDICT, CORRECTED)
    assert ln.run(codex=True)["post"] == CORRECTED


def test_with_no_model_for_the_audit_the_draft_posts_as_it_was(lane):
    ln = lane(ON_CODEX)
    _row(ln)
    ln.answers("codex", DRAFT, "!" + LIMIT)
    ln.answers("claude", "!You've hit your session limit")
    got = ln.run(codex=True)
    assert got["post"] == DRAFT.strip() and not got["failed"]
    assert "limit" not in got["post"] and "no model answered" in got["log"]


def test_a_usage_limit_gives_one_plain_line_and_no_second_run(lane):
    ln = lane(ON_CODEX)
    ln.answers("codex", "!" + LIMIT)
    got = ln.run(codex=True)
    assert got["post"] == (":warning: morning-briefing did not finish. Codex hit a usage limit. Codex says to try "
                           "again at 5:05 PM. Wait until the limit resets, then ask for it again in chat. "
                           "The next scheduled run also tries again.")
    assert got["failed"].startswith("Codex hit a usage limit. Codex says to try again at 5:05 PM.")
    assert len(ln.calls("codex")) == 1 and ln.calls("claude") == []
    assert "Upgrade to Pro" not in got["post"] and "Upgrade to Pro" in got["log"]
    assert not list((ln.root / "log").glob(".codex-lane.*"))


@pytest.mark.parametrize("chat,settings", [
    ("web", "You can also pick Claude in Settings, under Models. "),
    ("slack", ""),      # Slack has no Settings page
])
def test_a_spending_cap_says_who_can_raise_it_and_gets_no_second_run(lane, chat, settings):
    ln = lane(ON_CODEX)
    block = ln.private / "chat.json"
    block.write_text(json.dumps({"frontend": chat}))
    block.chmod(0o600)
    ln.answers("codex", "!" + CAP)
    got = ln.run(codex=True)
    assert got["post"] == (":warning: morning-briefing did not finish. The Codex workspace has reached its spending "
                           "cap. The owner of that workspace can raise it. After that, ask for it again in chat. "
                           f"{settings}The next scheduled run also tries again.")
    assert len(ln.calls("codex")) == 1 and ln.calls("claude") == []
    assert CAP not in got["post"] and CAP in got["log"]


@pytest.mark.parametrize("error", [
    "Rate limit reached for organization on tokens per min (TPM). Please try again in 11.054s.",
    "exceeded retry limit, last status: 429 Too Many Requests",
])
def test_a_service_that_is_busy_for_a_moment_gets_the_second_run(lane, error):
    ln = lane(ON_CODEX)
    ln.answers("codex", "!" + error, GOOD)
    got = ln.run(codex=True)
    assert got["post"] == GOOD.strip() and not got["failed"]
    assert len(ln.calls("codex")) == 2 and "Retry succeeded" in got["log"]


@pytest.mark.parametrize("error,runs,words", [
    ("exceeded retry limit, last status: 429 Too Many Requests", 2, "Codex was too busy. Wait a few minutes"),
    ("unexpected status 401 Unauthorized", 1, "The bot’s Codex account needs to sign in. Say `connect Codex` in"),
    ("stream disconnected before completion", 2, "Codex could not complete the request."),
])
def test_another_failure_gives_its_reason_and_only_a_passing_one_a_second_run(lane, error, runs, words):
    ln = lane(ON_CODEX)
    ln.answers("codex", "!" + error)
    got = ln.run(codex=True)
    assert got["post"].startswith(f":warning: morning-briefing did not finish. {words}")
    assert len(ln.calls("codex")) == runs and error not in got["post"]


def test_a_passing_failure_and_then_a_report_posts_the_report(lane):
    ln = lane(ON_CODEX)
    ln.answers("codex", "!stream disconnected before completion", GOOD)
    got = ln.run(codex=True)
    assert got["post"] == GOOD.strip() and not got["failed"]


def test_a_failed_digest_run_leaves_the_digests_for_the_next_one(tmp_path):
    for name in ("failed", "posted"):
        (tmp_path / name).mkdir()
    ln = Lane(tmp_path / "failed", ON_CODEX)
    ln.answers("codex", "!" + LIMIT)
    got = ln.run(codex=True, agent="list-digest")
    assert got["post"].startswith(":warning: list-digest did not finish.") and got["digest"] == ""
    ln = Lane(tmp_path / "posted", ON_CODEX)
    ln.answers("codex", ":newspaper: *Lists*\n- One call for papers.")
    assert ln.run(codex=True, agent="list-digest")["digest"] == "posted"


# ── the lane on Claude stays as it is ────────────────────────────────

def test_the_claude_lane_runs_retries_and_audits_with_the_same_calls(lane):
    ln = lane()
    _row(ln)
    ln.answers("claude", NO_REPORT, DRAFT, VERDICT, CORRECTED)
    got = ln.run(codex=False)
    assert got["post"] == CORRECTED, got["log"]
    calls = ln.calls("claude")
    models = [c["args"][c["args"].index("--model") + 1] for c in calls]
    tools = [c["args"][c["args"].index("--allowedTools") + 1] for c in calls]
    assert models == ["opus", "opus", "sonnet", "opus"] and tools == ["Read", "Read", "", ""]
    assert calls[0]["prompt"] == "THE SKILL'S PROMPT"
    assert calls[1]["prompt"].startswith("THE SKILL'S PROMPT\n\nRETRY NOTICE: ")
    assert ln.calls("codex") == []
    assert "Retrying Claude invocation (attempt 2/2)..." in got["log"]


def test_a_claude_limit_gives_the_same_kind_of_line(lane):
    ln = lane()
    ln.answers("claude", "!You've hit your session limit · resets 5pm")
    got = ln.run(codex=False)
    assert got["post"] == (":warning: morning-briefing did not finish. Claude hit a usage limit. It resets 5pm. "
                           "Wait until the limit resets, then ask for it again in chat. The next scheduled run also tries again.")
    assert got["failed"] == "Claude was unavailable (You've hit your session limit · resets 5pm)"
    assert len(ln.calls("claude")) == 2


@pytest.mark.parametrize("agent", ["weekly-audit", "morning-briefing"])
def test_the_claude_programs_error_is_never_a_report(lane, agent):
    ln = lane()
    _row(ln)
    ln.answers("claude", "!You've hit your session limit · resets 5pm")
    got = ln.run(codex=False, agent=agent)
    assert got["post"].startswith(f":warning: {agent} did not finish. Claude hit a usage limit.")
    assert got["failed"] and got["validation"] != "ok" and got["audit"] == ""
    assert len(ln.calls("claude")) == 2, "one more try, and no audit of a status line"


def test_a_weekly_audit_that_meets_a_passing_error_posts_the_second_try(lane):
    ln = lane()
    ln.answers("claude", '!API Error: 529 {"type":"overloaded_error"}', ":bar_chart: *Weekly audit*\nAll is in order.")
    got = ln.run(codex=False, agent="weekly-audit")
    assert got["post"].startswith(":bar_chart: *Weekly audit*") and not got["failed"]


def test_a_limit_in_the_rewrite_leaves_the_weekly_report(lane):
    ln = lane()
    _row(ln)
    ln.answers("claude", DRAFT, VERDICT, "!You've hit your session limit · resets 5pm")
    got = ln.run(codex=False, agent="weekly-audit")
    assert got["post"] == DRAFT.strip() and not got["failed"]
    assert "the rewrite failed validation" in got["log"]


def test_a_report_that_names_a_limit_is_a_report(lane):
    report = "*Weekly audit*\nThe mail service answered with a rate limit twice.\n" + "One item is closed.\n" * 40
    ln = lane()
    ln.answers("claude", report)
    got = ln.run(codex=False, agent="weekly-audit")
    assert got["post"] == report.strip() and got["validation"] == "ok" and len(ln.calls("claude")) == 1


# ── the reasons ──────────────────────────────────────────────────────

@pytest.mark.parametrize("error,kind", [
    (LIMIT, hf.LIMIT),
    ("codex turn failed: " + CAP, hf.LIMIT),
    ("You hit your spend cap set in your workspace. Increase your spend cap to continue.", hf.LIMIT),
    ("Your workspace has reached its monthly spending cap.", hf.LIMIT),
    ("codex turn failed: " + NO_CREDITS[0], hf.LIMIT),
    ("codex turn failed: " + NO_CREDITS[1], hf.LIMIT),
    ("codex turn failed: could not read notes on the spend cap", hf.OTHER),
    ("codex turn failed: exceeded retry limit, last status: 429 Too Many Requests", hf.BUSY),
    ("Rate limit reached for organization on tokens per min (TPM). Please try again in 11.054s.", hf.BUSY),
    ("429 Too Many Requests: usage_limit_reached", hf.LIMIT),
    ("You exceeded your current quota, please check your plan", hf.LIMIT),
    ("codex could not start: Disk quota exceeded (os error 122)", hf.OTHER),
    ("codex turn failed: design interrupted", hf.OTHER),
    ("unknown variant; assign in config.toml", hf.OTHER),
    ("codex turn failed: Your access token could not be refreshed because your refresh token was revoked. "
     "Please log out and sign in again.", hf.SIGN_IN),
    ("codex exit 1: Not logged in. Run codex login", hf.SIGN_IN),
    ("codex exit 127: env: 'codex': No such file or directory", hf.MISSING),
    ("codex not found (codex)", hf.MISSING),
    ("codex could not start: [Errno 13] Permission denied: '/x'", hf.PERMISSION),
    ("codex timed out after 1500s", hf.TIMEOUT),
    ("codex produced no final message", hf.OTHER),
    ("", hf.OTHER),
])
def test_the_programs_error_has_a_kind_and_never_shows(error, kind):
    assert hf.kind(error) == kind
    line = hf.ended(error, "Codex")
    assert "\n" not in line and len(line) < 220 and (not error or error not in line)


def test_only_a_workspace_that_its_owner_must_help_gets_the_words_for_one():
    cap = ":warning: The Codex workspace has reached its spending cap. The owner of that workspace can raise it. "
    assert hf.ended(CAP, "Codex").startswith(cap + "After that, ask again.")
    for error in NO_CREDITS:
        assert hf.ended(error, "Codex").startswith(
            ":warning: The Codex workspace is out of credits. The owner of that workspace can add more. "
            "After that, ask again.")
    for error in (LIMIT, "Your credit balance is too low", "You're out of credits until 5pm"):
        assert not any(hf.workspace_spent(error)) and "Wait until the limit resets" in hf.ended(error, "Codex")


def test_the_line_for_a_cap_comes_out_when_the_set_up_cannot_be_read(monkeypatch):
    import model_routing

    def unread(_model):
        raise model_routing.SetUpUnread("no answer")
    monkeypatch.setattr(model_routing, "is_set_up", unread)
    assert hf.ended(CAP, "Codex").endswith("can raise it. After that, ask again.")


def test_the_time_is_said_for_a_limit_alone():
    def words(error):
        return hf.detail(error, "Codex")
    assert words("usage limit reached, please try again in 3 days 2 hours. More").endswith(
        " Codex says to try again in 3 days 2 hours.")
    assert words("usage limit reached, try again in 2.5 hours.").endswith(" Codex says to try again in 2.5 hours.")
    # no part of a time in a form it does not know
    assert words("usage limit reached, try again at 2026-12-25T17:05") == "Codex hit a usage limit."
    assert "try again" not in words("timed out, try again in a moment")
    assert "try again" not in words("rate limit reached, try again in 11.054s")


# ── the choice of the program ────────────────────────────────────────

@pytest.mark.parametrize("routed,harness,remote,line", [
    ("claude", "codex", 0, "Harness: claude. EA_HARNESS is no longer read; choose Codex in Settings."),
    ("codex", "codex", 0, "Harness: codex (the hosted model for this task)"),
    ("claude", "claude", 0, ""),
    ("claude", None, 0, ""),
    ("claude", "codex", 1, ""),
])
def test_a_crontab_that_still_sets_ea_harness_gets_one_log_line(tmp_path, routed, harness, remote, line):
    src = (REPO / "run-agent.sh").read_text()
    body = src[src.index("CODEX_LANE=0\nLANE_NAME"):src.index("# Build the prompt from the skill file")]
    _program(tmp_path / "py", f"#!/bin/sh\necho {routed}\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("EA_")}
    env.update({"EA_HARNESS": harness, "EA_HARNESS_FORCE": "1"} if harness else {})
    script = (f"set -euo pipefail\nMODEL=opus REMOTE_BRIEFING={remote} AGENT=weekly-audit EA_DIR=/x SCRIPT_DIR=/x EA_BOT_HOME=/x "
              f"SKILL_FILE=/x/s.md LOG_FILE=/dev/null PYTHON3={_quote(str(tmp_path / 'py'))}\n"
              'log() { echo "$*"; }\n' + body + '\necho "lane=$CODEX_LANE"')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stderr
    out = r.stdout.splitlines()
    assert [x for x in out if x.startswith("Harness:")] == ([line] if line else [])
    assert out[-1] == f"lane={int(routed == 'codex')}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
