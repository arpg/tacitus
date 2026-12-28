"""Whose Codex sign-in is gone (preprocessor/codex_login.py): the program's
own word, and what the runs met since. The programs' answers are fakes; no
Codex and no sudo runs, and the record is in a temporary folder."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import codex_cli  # noqa: E402
import codex_harness  # noqa: E402,F401 -- before a test says the platform is another one
import codex_login as cl  # noqa: E402
import hosted_text  # noqa: E402
import owner_trust  # noqa: E402

REFUSED = {"harness_error": "Your access token could not be refreshed. Please log out and sign in again.",
           "exit_code": 1, "num_turns": 0, "thread_id": "t-1"}
ANSWERED = {"harness_error": "", "exit_code": 0, "num_turns": 1, "thread_id": "t-2"}


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """An owner process with a private folder of its own, and a Codex for
    each account that says `said[account]`; `at` is when ea-bot signed in."""
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    (tmp_path / "codex-home").mkdir()
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: "/opt/made-up/bin/codex")
    said = {cl.ASSISTANT: "Logged in using ChatGPT", cl.OWNER: "Logged in using ChatGPT",
            "at": time.time() - 3600, "asked": []}

    def run(cmd, env=None):
        said["asked"].append(cmd)
        account = cl.ASSISTANT if cmd[0] == "sudo" else cl.OWNER
        if cmd[-2:] == ["login", "status"]:
            if said[account] is None:
                return None
            # Codex says it on stderr.
            return subprocess.CompletedProcess(cmd, 1 if "Not" in said[account] else 0, "", said[account] + "\n")
        if "-I" in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"{int(said['at'])}\n", "")
        return subprocess.CompletedProcess(cmd, 0, "codex-cli 1.2.3\n", "")
    monkeypatch.setattr(cl, "_run", run)
    said["file"] = private / "logs" / cl.RECORD
    return said


def test_each_account_is_asked_through_its_own_program(owner):
    owner[cl.ASSISTANT] = "Not logged in"
    assert (cl.state(cl.ASSISTANT), cl.state(cl.OWNER)) == (cl.SIGNED_OUT, cl.SIGNED_IN)
    owner[cl.ASSISTANT], owner[cl.OWNER] = "Logged in using ChatGPT", "Not logged in"
    assert (cl.state(cl.ASSISTANT), cl.state(cl.OWNER)) == (cl.SIGNED_IN, cl.SIGNED_OUT)
    asked = [c for c in owner["asked"] if c[-2:] == ["login", "status"]]
    assert asked[0][:4] == ["sudo", "-n", "-u", "ea-bot"] and asked[1][0] == "/opt/made-up/bin/codex"


def test_a_sign_in_the_provider_ended_is_seen_by_the_run_that_met_it(owner):
    """`codex login status` still says "Logged in" for it."""
    cl.note(cl.ASSISTANT, REFUSED)
    assert cl.state(cl.ASSISTANT) == cl.REFUSED
    assert cl.state(cl.OWNER) == cl.SIGNED_IN, "the other account is another sign-in"
    assert owner["file"].stat().st_mode & 0o777 == 0o600


def test_a_new_sign_in_or_an_answer_ends_it(owner):
    cl.note(cl.ASSISTANT, REFUSED)
    owner["at"] = time.time() + 60
    assert cl.state(cl.ASSISTANT) == cl.SIGNED_IN, "signed in since"
    owner["at"] = time.time() - 3600
    assert cl.state(cl.ASSISTANT) == cl.REFUSED
    cl.note(cl.ASSISTANT, ANSWERED)
    assert cl.state(cl.ASSISTANT) == cl.SIGNED_IN
    assert json.loads(owner["file"].read_text()) == {}


def test_the_owners_new_sign_in_ends_it_too(owner, tmp_path):
    auth = tmp_path / "codex-home" / "auth.json"
    auth.write_text("{}")
    os.utime(auth, (time.time() - 3600,) * 2)
    cl.note(cl.OWNER, REFUSED)
    assert cl.state(cl.OWNER) == cl.REFUSED
    os.utime(auth, (time.time() + 60,) * 2)
    assert cl.state(cl.OWNER) == cl.SIGNED_IN


@pytest.mark.parametrize("error", [
    "You've hit your usage limit. Try again at 5:05 PM.",
    "You hit your spend cap set by the owner of your workspace.",
    "Your workspace is out of credits. Add credits to continue.",
    "exceeded retry limit, last status: 429 Too Many Requests",
    "codex timed out after 600s",
    "stream disconnected before completion",
])
def test_a_limit_or_an_outage_is_not_a_sign_out(owner, error):
    cl.note(cl.ASSISTANT, {**REFUSED, "harness_error": error})
    assert cl.state(cl.ASSISTANT) == cl.SIGNED_IN
    assert not owner["file"].exists()


def test_a_limit_leaves_a_lost_sign_in_as_it_was(owner):
    cl.note(cl.ASSISTANT, REFUSED)
    cl.note(cl.ASSISTANT, {**REFUSED, "harness_error": "usage limit reached"})
    assert cl.state(cl.ASSISTANT) == cl.REFUSED


def test_words_about_a_login_in_a_run_that_worked_are_no_sign_out(owner):
    cl.note(cl.ASSISTANT, {**REFUSED, "num_turns": 1})
    assert not owner["file"].exists()


def test_a_program_that_did_not_start_is_kept_until_one_does(owner):
    cl.note(cl.ASSISTANT, {"harness_error": "error: unexpected argument '--made-up'", "exit_code": 2,
                           "num_turns": 0, "thread_id": ""})
    assert cl.not_started_at() is not None and cl.state(cl.ASSISTANT) == cl.SIGNED_IN
    cl.note(cl.ASSISTANT, ANSWERED)
    assert cl.not_started_at() is None


@pytest.mark.parametrize("code", [-15, 143])
def test_a_run_that_a_person_stopped_says_nothing_about_the_program(owner, code):
    cl.note(cl.ASSISTANT, {"harness_error": f"exit {code}", "exit_code": code, "num_turns": 0, "thread_id": ""})
    assert cl.not_started_at() is None


def test_no_answer_is_unknown_and_not_signed_out(owner, monkeypatch):
    owner[cl.ASSISTANT] = None
    assert cl.state(cl.ASSISTANT) == cl.UNKNOWN
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: "")
    assert cl.state(cl.OWNER) == cl.UNKNOWN


def test_only_an_owner_process_keeps_the_record(owner, monkeypatch):
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    cl.note(cl.ASSISTANT, REFUSED)
    assert not owner["file"].exists() and cl.state(cl.ASSISTANT) == cl.SIGNED_IN


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"assistant": 3}', '{"assistant": {"refused": "soon"}}'])
def test_a_record_that_does_not_parse_changes_nothing(owner, text):
    owner["file"].parent.mkdir(mode=0o700)
    owner["file"].write_text(text)
    owner["file"].chmod(0o600)
    assert cl.state(cl.ASSISTANT) == cl.SIGNED_IN
    cl.note(cl.ASSISTANT, REFUSED)
    assert cl.state(cl.ASSISTANT) == cl.REFUSED


def test_the_command_names_the_account_that_signs_in(owner):
    theirs, mine = cl.sign_in_command(cl.ASSISTANT), cl.sign_in_command(cl.OWNER)
    assert theirs.startswith("cd / && sudo -u ea-bot env HOME=") and theirs.endswith(" login --device-auth")
    assert mine == "codex login --device-auth"


def test_every_run_hands_its_result_over(tmp_path, monkeypatch):
    """codex_cli.run says whose Codex ran: behind a prefix ea-bot's, else
    this user's."""
    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\ncat >/dev/null\necho 'Not logged in' >&2\nexit 1\n")
    codex.chmod(0o755)
    # Behind a prefix the program is the one on that PATH, never `codex_bin`.
    monkeypatch.setattr(codex_cli, "resident_program", lambda: str(codex))
    noted = []
    monkeypatch.setattr(cl, "note", lambda account, result: noted.append((account, result["exit_code"])))
    for prefix in ((), ("env", "A=1")):
        codex_cli.run("hi", cwd=tmp_path, codex_bin=str(codex), prefix=prefix, timeout=20)
    assert noted == [(cl.OWNER, 1), (cl.ASSISTANT, 1)]


def test_the_owners_codex_has_work_only_while_it_sorts_mail(monkeypatch, tmp_path):
    import codex_confined
    import mail_tagger
    import model_routing
    on = {"enabled": True, "remote": False, "model": "codex"}
    monkeypatch.setattr(mail_tagger, "enabled", lambda: on["enabled"])
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: on["remote"])
    monkeypatch.setattr(model_routing, "hosted_model", lambda task, **kw: on["model"])
    # No sign-in of the computer that runs this test counts in it.
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert cl.owner_used() and not cl.owner_left_out(), "a computer that is no container"
    assert cl.main(["sorts-mail"]) == 0
    with monkeypatch.context() as m:    # in the Docker install the person may leave it out
        m.setattr(codex_confined, "in_image", lambda: True)
        assert not cl.owner_used() and not cl.owner_left_out(), "a container without the volume cannot tell"
        m.setattr(os.path, "ismount", lambda p: Path(p) == tmp_path)
        assert cl.sorts_mail() and cl.owner_left_out() and not cl.owner_used()
        (tmp_path / "auth.json").write_text("{}")
        assert cl.owner_used() and not cl.owner_left_out()
        (tmp_path / "auth.json").unlink()
        # Only a container without the volume goes by the record of the runs.
        m.setattr(cl, "recorded_at", lambda account, what: 1.0 if (account, what) == (cl.OWNER, "refused") else None)
        assert not cl.owner_turned_away()
        m.setattr(os.path, "ismount", lambda p: False)
        assert cl.owner_turned_away()
        m.setitem(on, "remote", True)
        assert not cl.owner_turned_away(), "a local model sorts the mail"
    for k, v in (("enabled", False), ("remote", True), ("model", "claude")):
        was, on[k] = on[k], v
        assert not cl.owner_used() and cl.main(["sorts-mail"]) == 1, k
        on[k] = was
