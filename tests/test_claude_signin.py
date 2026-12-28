#!/usr/bin/env python3
"""Claude Code's own sign-in from the chat (hosted_signin.py,
claude_login.py; docs/security-model.md, "AI sign-in from the chat").

A made-up Claude Code (fake_claude_signin.py) prints a link and reads a
code; no real program, account or network is used. The tests hold: it runs
`claude auth login` as the account that needs it and shows that program's
own link; the code goes to its stdin once, from the card that asked, and
is in no command line, variable, file, log, answer or error; an attempt
that ends before the code leaves the login and the settings as they were,
one that ends after it says what is there, and neither leaves a program
behind; a kept token goes only after the new login answered and the token
was refused; no code opens the file a login is in.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-claude-signin-")

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

import claude_login as C  # noqa: E402
import codex_confined  # noqa: E402
import codex_harness  # noqa: E402
import fake_claude_signin as fake  # noqa: E402
import graph_actions as ga  # noqa: E402
import hosted_signin as H  # noqa: E402
import owner_trust  # noqa: E402
import sentinel  # noqa: E402

A, O = C.ASSISTANT, C.OWNER
OWNER_USED = C.owner_used       # the real one; `place` puts its own answer there
TOKEN = "made-up-kept-token"
OLD = {"email": "pat@example.test", "n": 1, "ends": None}


@pytest.fixture
def place(tmp_path, monkeypatch):
    """An owner process on a scratch install on Linux: the assistant's home
    and the owner's, each with a login and settings of its own, and one
    made-up Claude Code."""
    priv, bot, own, prog = (tmp_path / n for n in ("private", "bot", "own", "prog"))
    for d in (priv, bot, own):
        d.mkdir(mode=0o700)
    exe = fake.install(prog)
    for home in (bot, own):
        (home / ".claude").mkdir(mode=0o700)
        (home / ".claude" / "login.json").write_text(json.dumps(OLD))
        (home / ".local" / "bin").mkdir(parents=True)
        (home / ".local" / "bin" / "claude").symlink_to(exe)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("HOME", str(own))
    monkeypatch.setenv("EA_CLAUDE_BIN", str(exe))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_FILE", priv / "pending-confirmations.json")
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_LOCK", priv / "pending-confirmations.lock")
    monkeypatch.setattr(codex_harness, "BOT_HOME", bot)
    monkeypatch.setattr(codex_harness, "_bot_env", lambda extra=None: ["env", "-i", f"HOME={bot}", "PATH=/usr/bin:/bin"])
    monkeypatch.setattr(H, "trusted_program", lambda key: str(exe))
    monkeypatch.setattr(C, "owner_used", lambda: True)
    monkeypatch.setattr(sentinel, "LOG_DIR", priv / "logs")

    class Place:
        private, homes = priv, {A: bot, O: own}
        folder = prog

        def how(self, **how):
            fake.install(prog, **how)

        def login(self, account=A):
            f = self.homes[account] / ".claude" / "login.json"
            return json.loads(f.read_text()) if f.exists() else None

        def keep_token(self, account=A, **more):
            f = self.homes[account] / ".claude" / "settings.json"
            f.write_text(json.dumps({"model": "made-up", "env": {C.TOKEN_VAR: TOKEN, "OTHER": "1"}, **more}))

        def settings(self, account=A):
            return json.loads((self.homes[account] / ".claude" / "settings.json").read_text())

        def notes(self, what="run"):
            return [json.loads(p.read_text()) for p in sorted(prog.glob(what + "-*"))]

        def everything(self):
            """Every name and byte under the scratch install but the made-up
            program's own answers, and what is in the pages."""
            out = []
            for p in sorted(tmp_path.rglob("*")):
                out.append(p.name)
                if p.is_file() and p not in (prog / "how.json", exe) and not p.is_symlink():
                    out.append(p.read_text(errors="replace"))
            return "\n".join(out)
    return Place()


def _card(accounts=(A,)) -> tuple[str, str]:
    nonce = H.new_card("claude", list(accounts))
    assert H.claim_card(nonce) == "ok"
    return nonce, ga._mint_confirmation(H.TOKEN_ACTION, nonce, "made-up tap")


def _run(accounts=(A,), codes=(fake.CODE,), request=None, then_close=False):
    """A tapped card's sign-in in this process, with a person who pastes
    `codes` one for each question; None closes the card, and `then_close`
    closes it right after the first code."""
    nonce, token = _card(accounts)
    lines, left, (r, w) = [], list(codes), os.pipe()
    opened = [True]

    def emit(line):
        lines.append(line)
        if line["status"] == "ask" and left:
            code = left.pop(0)
            if code is None:
                os.close(w)
                opened[0] = False
            else:
                os.write(w, (code + "\n").encode())
                if then_close:
                    os.close(w)
                    opened[0] = False
    try:
        return H.run(request or {"token": token, "nonce": nonce}, r, emit), lines
    finally:
        os.close(r)
        if opened[0]:
            os.close(w)


def _alive(pid: int) -> bool:
    """Asked of `ps`, which a Mac has too."""
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(said) and not said.startswith("Z")


def _gone(pid: int) -> bool:
    end = time.time() + 8
    while _alive(pid) and time.time() < end:
        time.sleep(0.02)
    return not _alive(pid)


def _lost(place):
    """The assistant's last run met a login that is refused."""
    C.note(A, "API Error: 401")


# ── the words, and what a card offers ────────────────────────────────

@pytest.mark.parametrize("text", ["connect Claude", "sign in to Claude Code", "reconnect claude", "Log in to Claude again",
                                  "please sign in to Claude."])
def test_the_command(text):
    assert H.parse_command(text) == "claude" == H.parse_command(H.words("claude"))


@pytest.mark.parametrize("text", ["ask Claude to sign in", "connect Claude and Codex", "why is Claude signed out?"])
def test_other_words_are_not_the_command(text):
    assert H.parse_command(text) == ""


def test_the_card_says_what_happens_and_names_the_step_at_the_computer(place):
    """Whose page it is, where the code goes, and the way for a person who
    signs in by another method."""
    (place.homes[A] / ".claude" / "login.json").unlink()
    plan = H.plan("claude")
    said = " ".join(plan["lines"])
    assert plan["title"] == "Sign in to Claude Code" and plan["accounts"] == [A]
    assert "Anthropic's own page" in said and "does not keep it" in said and "paste the code" in said
    assert "another way" in said and f"`{C.sign_in_command(A)}`" in said
    assert "pproved by" not in said and "official" not in said.lower()


def test_one_card_repairs_what_is_signed_out(place):
    def out(*accounts):
        for a in (A, O):
            f = place.homes[a] / ".claude" / "login.json"
            f.unlink() if a in accounts and f.exists() else a in accounts or f.write_text(json.dumps(OLD))
        return H.plan("claude")
    assert out(A)["accounts"] == [A]
    assert out(O)["accounts"] == [O] and "sorts your mail" in out(O)["lines"][0]
    both = out(A, O)
    assert both["accounts"] == [A, O] and both["lines"][0].startswith("Two sign-ins are needed")
    none = out()
    assert none["accounts"] == [A] and "stays as it is until" in none["lines"][0]


@pytest.mark.parametrize("kind", ["linux", "darwin", "docker"])
def test_the_step_at_the_computer_is_one_command_to_paste(place, monkeypatch, kind):
    """No word of a sentence stands in it, and it works in any folder."""
    monkeypatch.setattr(sys, "platform", "darwin" if kind == "darwin" else "linux")
    if kind == "docker":
        monkeypatch.setenv("EA_CONTAINER", "docker")
    assert C.sign_in_command(O) == ("docker compose run --rm owner " if kind == "docker" else "") + "claude auth login"
    for account in (A, O):
        step = C.sign_in_command(account)
        assert "`" not in step and ", then" not in step and step.endswith(("claude auth login", "ea-bot-token.sh"))
        assert subprocess.run(["bash", "-n", "-c", step], stdin=subprocess.DEVNULL).returncode == 0
    if kind == "linux":
        assert C.sign_in_command(A) == (f"cd / && sudo -u {codex_harness.RESIDENT} env HOME={place.homes[A]} "
                                        f"{place.homes[A]}/.local/bin/claude auth login")
    elif kind == "docker":
        assert C.sign_in_command(A) == "docker compose run --rm agent claude auth login"
    else:
        monkeypatch.setattr(C, "TOKEN_SCRIPT", Path("/Users/pat/my code/ea-bot-token.sh"))
        assert C.sign_in_command(A) == "bash '/Users/pat/my code/ea-bot-token.sh'"


def test_the_step_on_a_mac_names_a_script_that_is_there():
    assert C.TOKEN_SCRIPT == REPO / "scripts" / "install" / "ea-bot-token.sh" and C.TOKEN_SCRIPT.is_file()
    setup = (REPO / "scripts" / "install" / "setup-ea-user-macos.sh").read_text()
    assert 'echo "   bash $SCRIPT_DIR/scripts/install/ea-bot-token.sh"' in setup and "/login" not in setup


@pytest.mark.parametrize("out", [(O,), (A, O)])
def test_with_no_place_to_paste_the_words_give_the_step_of_each_account_that_is_out(place, out):
    for a in out:
        (place.homes[a] / ".claude" / "login.json").unlink()
    plan = H.plan("claude", can_paste=False)
    assert plan["status"] == "error" and plan["text"].startswith(":information_source: ")
    assert (f"`{C.sign_in_command(A)}`" in plan["text"]) is (A in out) and f"`{C.sign_in_command(O)}`" in plan["text"]


def test_the_card_repairs_the_owners_sign_in_that_only_a_run_found_lost(place):
    """`auth status` still counts it as a login."""
    C.note_owner("Not logged in. Please run /login")
    assert H.plan("claude")["accounts"] == [O]
    row = H._claude_row()
    assert row["words"].startswith("Signed out for sorting your mail. ") and row["action"]["say"] == "connect Claude"
    assert _run((O,))[0]["status"] == "ok"
    assert not C.owner_refused() and H.plan("claude")["accounts"] == [A] and H._claude_row()["ok"]


@pytest.mark.parametrize("proof, token, ended", [("ok", "none", True), ("ok", "works", True), ("ok", "gone", True),
                                                 ("", "none", True), ("ok", "kept", False), ("", "kept", False)])
def test_a_new_sign_in_that_no_kept_token_hides_ends_the_lost_one(place, monkeypatch, proof, token, ended):
    C.note_owner("Not logged in. Please run /login")
    _lost(place)
    monkeypatch.setattr(C, "settle", lambda account: (proof, token))
    H._settle(H.PROVIDERS["claude"], A, {})
    assert C.refused(A) is not ended and C.owner_refused(), "the owner's sign-in is another one"
    H._settle(H.PROVIDERS["claude"], O, {})
    assert C.owner_refused() is not ended


@pytest.mark.parametrize("kind", ["linux", "darwin"])
def test_after_a_sign_in_at_the_computer_settings_says_when_the_row_changes(place, monkeypatch, kind):
    """The record of the refused run stays until the next one, so the row
    does not only ask for the step that the person has done."""
    monkeypatch.setattr(sys, "platform", kind)
    C.note_owner("Not logged in. Please run /login")
    assert C.state(O)[0] is True, "the new login is in place"
    row = H._claude_row()
    assert "After you sign in, this changes once mail is sorted again." in row["words"]
    assert row.get("step") == (None if kind == "linux" else "claude auth login")
    C.note_owner("")
    assert H._claude_row() == {"ok": True, "words": "Signed in."}
    (place.homes[O] / ".claude" / "login.json").unlink()
    assert "once mail is sorted" not in H._claude_row()["words"], "no run says it: the program does, at once"


def test_an_account_that_cannot_sign_in_from_here_keeps_its_own_step(place, monkeypatch):
    """Two are signed out: the card repairs the one it can and names the other."""
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    for a in (A, O):
        (place.homes[a] / ".claude" / "login.json").unlink()
    plan = H.plan("claude")
    assert plan["status"] == "ok" and plan["accounts"] == [A]
    assert "sorts your mail needs a sign-in too" in plan["lines"][-1] and "`claude auth login`" in plan["lines"][-1]
    _lost(place)
    monkeypatch.setattr(C, "program", lambda account, real=C.program: "" if account == A else real(account))
    plan = H.plan("claude")
    assert plan["status"] == "error"
    assert f"`{C.sign_in_command(A)}`" in plan["text"] and f"`{C.sign_in_command(O)}`" in plan["text"]


def test_the_owners_claude_is_left_alone_while_no_task_uses_it(place, monkeypatch):
    monkeypatch.setattr(C, "owner_used", lambda: False)
    (place.homes[O] / ".claude" / "login.json").unlink()
    assert H.plan("claude")["accounts"] == [A]


def test_the_owners_copy_must_be_one_that_no_other_account_can_change(place, monkeypatch):
    """The assistant's own copy signs in for the assistant alone."""
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    (place.homes[O] / ".claude" / "login.json").unlink()
    plan = H.plan("claude")
    assert plan["status"] == "error" and "`claude auth login`" in plan["text"]
    with pytest.raises(H.Refused):
        _run((O,))
    assert place.notes() == []


@pytest.mark.parametrize("where,step", [("darwin", f"`bash {C.TOKEN_SCRIPT}`"),
                                        ("nothing", "/.local/bin/claude auth login`")])
def test_a_mac_or_a_missing_program_has_a_clear_step_at_the_computer(place, monkeypatch, where, step):
    if where == "darwin":
        monkeypatch.setattr(sys, "platform", "darwin")
    else:
        monkeypatch.setattr(C, "program", lambda account: "")
    plan = H.plan("claude")
    assert plan["status"] == "error" and step in plan["text"] and "ask them" in plan["text"]


def test_in_a_container_the_card_is_the_same_and_the_step_is_the_containers(place, monkeypatch):
    monkeypatch.setenv("EA_CONTAINER", "docker")
    plan = H.plan("claude")
    assert plan["status"] == "ok" and "docker compose run --rm agent claude auth login" in " ".join(plan["lines"])


def test_in_the_image_claude_needs_nothing_that_codex_needs(place, monkeypatch, tmp_path):
    """Codex waits there for its own check, and Claude's card does not."""
    (tmp_path / "container-check").write_text("")
    monkeypatch.setenv("EA_CONTAINER", "docker")
    monkeypatch.setattr(codex_confined, "CONTAINER_MARK", tmp_path / "container-check")
    monkeypatch.setattr(codex_confined, "CONTAINER_RECORD", tmp_path / "no-record")
    assert H.available("codex")[0] is False
    assert H.available("claude", A) == (True, "")
    plan = H.plan("claude")
    assert plan["status"] == "ok" and plan["accounts"] == [A]
    assert _run()[0]["status"] == "ok"


@pytest.fixture
def sorted_by_claude(monkeypatch):
    """Mail sorting on, as the real settings would say it: {"enabled",
    "remote", "model"}, to change in a test."""
    import mail_tagger
    import model_routing
    on = {"enabled": True, "remote": False, "model": "claude"}
    monkeypatch.setattr(mail_tagger, "enabled", lambda: on["enabled"])
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: on["remote"])
    monkeypatch.setattr(model_routing, "hosted_model", lambda task, **kw: on["model"])
    return on


def _image(monkeypatch, tmp_path, *mounted):
    """This process is in a container of the image, with these volumes."""
    (tmp_path / "container-check").write_text("")
    monkeypatch.setattr(codex_confined, "CONTAINER_MARK", tmp_path / "container-check")
    monkeypatch.setattr(C.os.path, "ismount", lambda p: Path(p) in mounted)


def test_the_owners_claude_has_work_only_while_it_sorts_mail(place, monkeypatch, tmp_path, sorted_by_claude):
    folder = place.homes[O] / ".claude"
    assert OWNER_USED() and not C.owner_left_out(), "a computer that is no container"
    assert C.main(["sorts-mail"]) == 0
    with monkeypatch.context() as m:    # in the Docker install the person may leave it out
        _image(m, tmp_path)
        assert not OWNER_USED() and not C.owner_left_out(), "a container without the volume cannot tell"
        _image(m, tmp_path, folder)
        assert OWNER_USED() and not C.owner_left_out()
        login = folder / "login.json"
        said = login.read_text()
        login.unlink()
        assert C.owner_left_out() and C.sorts_mail()
        login.write_text(said)
    for k, v in (("enabled", False), ("remote", True), ("model", "codex")):
        was, sorted_by_claude[k] = sorted_by_claude[k], v
        assert not OWNER_USED() and C.main(["sorts-mail"]) == 1, k
        sorted_by_claude[k] = was


def test_a_run_that_was_turned_away_is_kept_until_one_answers(place):
    """`claude auth status` asks nobody, so it says nothing of this."""
    record = C.codex_login._path(C.RECORD)
    C.note_owner("API Error: 500 made up")
    assert not record.exists() and not C.owner_refused(), "nothing about the sign-in"
    C.note_owner("Not logged in. Please run /login, pat@example.test")
    assert set(json.loads(record.read_text())) == {O} and "example.test" not in record.read_text()
    for says_nothing in ("API Error: 500 made up", "rate limit", "no answer"):
        C.note_owner(says_nothing)
    assert C.owner_refused() and C.state(O)[0] and C.state(A)[0]
    for signed_in in ("", "You've hit your limit"):
        C.note_owner("Not logged in. Please run /login")
        C.note_owner(signed_in)
        assert not C.owner_refused() and json.loads(record.read_text()) == {}


def test_a_run_of_the_assistant_says_what_its_result_shows(place):
    lost = {"is_error": False, "result": "Not logged in · Please run /login", "usage": {"output_tokens": 0}}
    answer = {"is_error": False, "result": "The site said: Not logged in, API Error: 401.", "usage": {"output_tokens": 9}}
    C.note_run(answer)
    assert not C.refused(A), "a text that a model wrote is an answer"
    C.note_run(None, "API Error: 401")
    assert C.refused(A) and not C.owner_refused()
    for says_nothing in (None, {}, [], {"is_error": True, "usage": 5}, {"is_error": True, "result": "API Error: 500"}):
        C.note_run(says_nothing)
        assert C.refused(A), says_nothing
    C.note_run(answer)
    assert not C.refused(A)
    C.note_run(lost)
    assert C.refused(A) and C.state(A)[0] is False
    C.note_run({"is_error": True, "result": "You've hit your limit", "usage": {"output_tokens": 4}})
    assert not C.refused(A)
    C.note_run({"is_error": True, "result": "API Error: 401 cut off", "usage": {"output_tokens": 4}})
    assert C.refused(A)


def test_a_scheduled_run_says_it_through_the_pipe_that_reads_its_stream(place, monkeypatch, capsys):
    import io
    import log_claude_cost as pipe
    monkeypatch.setattr(pipe, "_append_log", lambda *a, **k: None)
    monkeypatch.setattr(pipe, "_work_capture", lambda args: None)
    monkeypatch.setattr(sys, "argv", ["log_claude_cost.py", "--agent", "made-up"])
    for text, tokens, refused in (("Not logged in · Please run /login", 0, True), ("Good morning.", 5, False)):
        event = {"type": "result", "is_error": False, "result": text, "usage": {"output_tokens": tokens}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event) + "\n"))
        assert pipe.main() == 0 and capsys.readouterr().out == text + "\n"
        assert C.refused(A) is refused


def test_the_runs_of_claude_and_codex_are_kept_apart(place):
    codex = C.codex_login
    C.note_owner("Not logged in. Please run /login")
    assert C.owner_refused() and codex.recorded_at(O, "refused") is None
    C.note_owner("")
    codex.keep(O, lambda: "refused")
    assert codex.recorded_at(O, "refused") and not C.owner_refused()


def test_the_chats_container_knows_of_the_owners_sign_in_from_its_last_run(place, monkeypatch, tmp_path,
                                                                           sorted_by_claude):
    C.note_owner("Not logged in. Please run /login")
    assert not C.owner_turned_away(), "a computer that is no container looks for itself"
    _image(monkeypatch, tmp_path)
    assert C.owner_turned_away()
    sorted_by_claude["enabled"] = False
    assert not C.owner_turned_away(), "nothing sorts the mail now"
    sorted_by_claude.update(enabled=True, model="codex")
    assert not C.owner_turned_away(), "Codex sorts it"
    sorted_by_claude["model"] = "claude"
    _image(monkeypatch, tmp_path, place.homes[O] / ".claude")
    assert not C.owner_turned_away(), "with the volume, `state` looks for itself"
    _image(monkeypatch, tmp_path)
    C.note_owner("")
    assert not C.owner_turned_away()


# ── the sign-in, start to end ────────────────────────────────────────

def test_claude_code_runs_its_own_sign_in_as_the_account_that_needs_it(place):
    out, lines = _run()
    assert (lines[0]["status"], lines[0]["link"], lines[0]["n"], lines[0]["of"]) == ("ask", fake.LINK, 1, 1)
    assert 14 * 60 < lines[0]["until"] - time.time() <= 15 * 60
    [ran] = place.notes()
    assert ran["args"] == ["auth", "login"] and ran["home"] == str(place.homes[A])
    # The person's own device opens the page: no program here is started with the link.
    assert ran["env"]["BROWSER"] == "/nonexistent" and not Path(ran["env"]["BROWSER"]).exists()
    assert out["status"] == "ok" and "Claude is signed in" in out["text"] and "different" not in out["text"]
    assert place.login(A)["n"] == 2 and place.login(O) == OLD
    assert H.signed_in_at(None, "claude", A) and H.signed_in_at(None, "claude", O) is None


def test_two_accounts_sign_in_one_after_the_other_and_no_login_is_copied(place):
    out, lines = _run((A, O), codes=(fake.CODE, fake.CODE))
    assert [(x["n"], x["of"]) for x in lines if x["status"] == "ask"] == [(1, 2), (2, 2)]
    assert out["status"] == "ok" and [r["home"] for r in place.notes()] == [str(place.homes[A]), str(place.homes[O])]
    assert (place.login(A)["n"], place.login(O)["n"]) == (2, 3)
    out, _ = _run((A, O), codes=(fake.CODE, None))
    assert out["status"] == "ended" and out["saved"] == 1 and "first of the two" in out["text"]


@pytest.mark.parametrize("after", ["the second question", "the first code"])
def test_a_cancel_between_two_accounts_names_the_one_that_is_meant(place, after):
    place.keep_token(A)
    closed = after == "the first code"
    if closed:
        place.how(ends=ENDS, linger=1)
    out, _ = _run((A, O), codes=(fake.CODE, None), then_close=closed)
    assert out["status"] == "ended" and out["saved"] == 1 and "only the second is left" in out["text"]
    assert "the sign-in is complete" not in out["text"] and place.login(O) == OLD
    assert "For the one that answers you: I removed an old sign-in token" in out["text"]


def test_with_two_accounts_the_words_of_each_are_said_once(place):
    place.keep_token(A)
    text = _run((A, O), codes=(fake.CODE, fake.CODE))[0]["text"]
    assert "For the one that answers you: I removed an old sign-in token" in text and "sorts your mail" not in text
    place.keep_token(A)
    place.keep_token(O)
    text = _run((A, O), codes=(fake.CODE, fake.CODE))[0]["text"]
    assert text.count("I removed an old sign-in token") == 1 and "For both:" in text


def test_another_account_than_before_is_said_without_its_name(place):
    place.how(email="sam@example.test")
    out, _ = _run()
    assert out["status"] == "ok" and "different Anthropic account" in out["text"] and "sam" not in out["text"]


def _changed(place):
    """What the audit log says of the account, for the last sign-in."""
    rows = [json.loads(x) for x in next(place.private.rglob(H.AUDIT_LOG)).read_text().splitlines()]
    return [r for r in rows if r.get("event") == "signed in"][-1]["account_changed"]


@pytest.mark.parametrize("before", ["same", "signed out", "kept token"])
def test_an_account_that_cannot_be_compared_is_not_called_the_same(place, before):
    if before != "same":
        (place.homes[A] / ".claude" / "login.json").unlink()
    if before == "kept token":
        place.keep_token()
    out, _ = _run()
    assert out["status"] == "ok"
    want, said = {"same": (False, ""), "signed out": ("first", "There was no sign-in here before"),
                  "kept token": ("unread", "I could not read the sign-in from before")}[before]
    assert _changed(place) == want
    assert said in out["text"] if said else "compare" not in out["text"] and "could not" not in out["text"]


@pytest.mark.parametrize("paste", ["made-up-half", *fake.NOT_A_CODE],
                         ids=["half", "own address", "web address", "digits", "another sign-in"])
def test_a_paste_that_is_no_code_is_asked_for_again(place, paste):
    """Whatever sentence Claude Code has for it, and however often."""
    assert H.PROVIDERS["claude"].code.fullmatch(paste)
    out, lines = _run(codes=(paste, "made-up-half", paste, fake.CODE))
    asks = [x for x in lines if x["status"] == "ask"]
    assert [x["again"] for x in asks] == [False, True, True, True]
    assert out["status"] == "ok" and len(place.notes()) == 1


@pytest.mark.parametrize("link", ["https://claude.ai.example.test/oauth/authorize?x=1", "http://claude.ai/oauth/authorize?x=1",
                                  "https://claude.ai/oauth/authorize?x=1\"onclick", "https://claude.ai/login?x=1",
                                  "https://claude.ai@example.test/oauth/authorize?x=1"])
def test_only_a_link_to_anthropics_sign_in_page_is_shown(place, monkeypatch, link):
    monkeypatch.setattr(H, "CODE_WAIT_S", 1)
    place.how(link=link)
    out, lines = _run()
    assert lines == [] and out["why"] == "silent" and "example.test" not in json.dumps(out)
    assert _gone(place.notes()[0]["pid"])


def test_each_form_of_the_link_is_read_whole():
    for link in (fake.LINK, "https://claude.com/cai/oauth/authorize?code=true&client_id=a-b&scope=x%3Ay+z"):
        assert H.read_link(f"visit: {link}\n") == link and H.read_link(f"visit: {link}") == ""


# ── who and what may start one, and give the code ────────────────────

def test_without_the_taps_token_no_program_starts(place):
    nonce, token = _card()
    _other, other_token = _card()
    for request in ({}, {"nonce": nonce}, {"nonce": nonce, "token": other_token}):
        with pytest.raises(H.Refused):
            H.run(request, 0, None)
    out, _ = _run(request={"token": token, "nonce": nonce})
    assert out["status"] == "ok"
    with pytest.raises(H.Refused):
        H.run({"token": token, "nonce": nonce}, 0, None)
    assert len(place.notes()) == 1


def _spawn(place, monkeypatch, **sets):
    """The bot's child as it runs, on the scratch install of `place`.
    `sets`: numbers of hosted_signin that this child has in place of its own."""
    start = ("import os, sys; sys.path.insert(0, %r); import hosted_signin as H, claude_login as C, codex_harness, "
             "owner_trust, graph_actions as ga; from pathlib import Path; "
             "bot, priv = %r, Path(os.environ['EA_PRIVATE_DIR']); sys.platform = 'linux'; "
             "owner_trust.is_owner_process = lambda: True; codex_harness.BOT_HOME = Path(bot); "
             "codex_harness._bot_env = lambda e=None: ['env', '-i', 'HOME=' + bot, 'PATH=/usr/bin:/bin']; "
             "ga.PENDING_CONFIRMS_FILE = priv / 'pending-confirmations.json'; "
             "ga.PENDING_CONFIRMS_LOCK = priv / 'pending-confirmations.lock'; "
             "vars(H).update(%r); "
             "raise SystemExit(H.main(['run']))") % (str(REPO / "preprocessor"), str(place.homes[A]), sets)
    return lambda: subprocess.Popen([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True)


def _bot(place, monkeypatch, on_ask, **sets):
    """The bot's side of a tapped card: (the sign-in's end, the Live)."""
    live = H.Live(_spawn(place, monkeypatch, **sets))
    nonce, token = _card()
    assert live.take("claude", nonce, "C1", "m1")
    return live.run(token, lambda line: on_ask(live, nonce, line)), live


def test_the_page_takes_the_code_once_from_the_card_that_asked(place, monkeypatch):
    """Also after the app was loaded again: the answer to GET is all it needs."""
    tried = []

    def on_ask(live, nonce, line):
        page = H.LiveSettings(live)
        s = page.get()["signin"]
        assert s["paste"] and s["link"] == fake.LINK and s["company"] == "Anthropic" and s["again"] is False
        assert page.get()["signin"] == s                                    # a second look, as after a reload
        good = {"channel": "C1", "id": "m1", "ask": s["ask"]}
        for wrong in ({**good, "id": "m2"}, {**good, "channel": "C2"}, {**good, "ask": "x"}, {**good, "ask": ""}, {}):
            with pytest.raises(ValueError) as e:
                page.save({**wrong, "code": fake.CODE})
            tried.append(str(e.value))
        for bad in ("", "  ", "two words", "x" * 2000, "line\nbreak", None, 7, "coöde"):
            with pytest.raises(ValueError) as e:
                page.save({**good, "code": bad})
            tried.append(str(e.value))
        for bad in (fake.CODE + " x", fake.CODE + "ö"):
            with pytest.raises(ValueError) as e:
                page.save({**good, "code": bad})
            tried.append(str(e.value))
        body = {**good, "code": f" {fake.CODE}\n"}
        after = page.save(body)
        assert "code" not in body and after["signin"]["ask"] == "" and fake.CODE not in json.dumps(after)
        with pytest.raises(ValueError):
            page.save({**good, "code": fake.CODE})
    out, live = _bot(place, monkeypatch, on_ask)
    assert out["status"] == "ok" and place.login(A)["n"] == 2 and H.LiveSettings(live).get() == {"signin": None}
    assert tried and not any(part in x for x in tried for part in fake.CODE.split("#"))
    with pytest.raises(ValueError):
        H.LiveSettings(live).save({"channel": "C1", "id": "m1", "ask": "x", "code": fake.CODE})


def test_no_page_starts_a_sign_in(place):
    with pytest.raises(ValueError):
        H.LiveSettings(H.Live()).save({"start": True})
    with pytest.raises(ValueError):
        H.SignInSettings().save({"start": True})
    assert place.notes() == []


# ── the code is kept nowhere ─────────────────────────────────────────

def _others() -> bytes:
    """The command line and the environment of each other process, as far as
    this user may see them."""
    me = os.getpid()
    if sys.platform == "darwin" or not Path("/proc/self/environ").exists():
        rows = subprocess.run(["ps", "-axEww", "-o", "pid=,command="], capture_output=True).stdout.splitlines()
        return b"\n".join(x for x in rows if x.split()[0] != str(me).encode())
    out = []
    for p in Path("/proc").iterdir():
        if p.name.isdigit() and int(p.name) != me:
            for what in ("cmdline", "environ"):
                try:
                    out.append((p / what).read_bytes())
                except OSError:
                    continue
    return b"\n".join(out)


# With ids of their own: pytest puts a test's name in its environment.
@pytest.mark.parametrize("code", [fake.CODE, "made-up-wrong-8K2#made-up-state-9Z"], ids=["taken", "refused"])
def test_the_code_is_in_no_file_log_command_line_variable_or_answer(place, monkeypatch, capfd, caplog, code):
    """Searched for in every file the sign-in could write, in the command
    line and the environment of each process while it runs, in what is
    printed and logged, and in every answer."""
    seen, stop, looks = [], threading.Event(), []
    parts = [code.encode(), *(p.encode() for p in code.split("#"))]
    found = []

    def look():
        while not stop.is_set():
            raw = _others()
            looks.append(str(place.folder).encode() in raw)
            found.extend(x for x in parts if x in raw)
    watcher = threading.Thread(target=look)
    watcher.start()

    def on_ask(live, nonce, line):
        page = H.LiveSettings(live)
        seen.append(line)
        seen.append(page.save({"channel": "C1", "id": "m1", "ask": page.get()["signin"]["ask"], "code": code}))
        seen.append({k: v for k, v in live._now.items()})
    try:
        out, live = _bot(place, monkeypatch, on_ask)
    finally:
        stop.set()
        watcher.join()
    assert out["status"] == ("ok" if code == fake.CODE else "ended")
    if code != fake.CODE:
        assert out["why"] == "turned down" and "did not take that code" in out["text"]
        assert place.login(A) == OLD
    pages = json.dumps([seen, out, H.LiveSettings(live).get(), H.SignInSettings().get(), H.plan("claude")], default=str)
    said = capfd.readouterr()
    for part in parts:
        for where in (place.everything(), pages, caplog.text, said.out, said.err):
            assert part.decode() not in where
    assert found == [] and any(looks), "the made-up program was looked at while it ran"


def test_the_audit_log_has_the_steps_and_no_address_or_link(place):
    _run()
    log = next(place.private.rglob(H.AUDIT_LOG)).read_text()
    assert '"signed in"' in log and '"provider": "claude"' in log
    for part in ("example.test", "claude.ai", "made-up"):
        assert part not in log


def test_no_code_opens_the_file_that_a_login_is_in():
    """Claude Code alone reads and writes it. A check that the file is there
    does not open it."""
    named = re.compile(r"\.credentials\.json|CREDENTIALS_FILE")
    opens = re.compile(r"open\(|read_text|read_bytes|\bcat\b|\bcp\b|copy|\bjq\b|json\.load|\bmv\b")
    bad = []
    for d in ("preprocessor", "botcore", "scripts", "deploy", "skills"):
        for p in (REPO / d).rglob("*"):
            if p.suffix in (".py", ".sh", ".js") and p.is_file() and "node_modules" not in p.parts:
                for n, ln in enumerate(p.read_text(errors="replace").splitlines(), 1):
                    if named.search(ln.split("#")[0]) and opens.search(ln):
                        bad.append(f"{p.relative_to(REPO)}:{n}")
    assert bad == []
    for f in ("claude_login.py", "hosted_signin.py", "sentinel.py", "claude_usage.py"):
        assert not named.search((REPO / "preprocessor" / f).read_text()), f
    assert "setup-token" not in (REPO / "preprocessor" / "claude_login.py").read_text()


# ── an attempt that ends early ───────────────────────────────────────

@pytest.mark.parametrize("codes,how,why", [
    ((None,), {}, "cancelled"), (("made-up-wrong#code",), {}, "turned down"),
    (("made-up-wrong#code",), {"wrong": "Login failed: Request failed with status code 400"}, "turned down"),
    ((fake.CODE + "x",), {"wrong": "Login failed: Request failed with status code 503"}, "unreached"),
    ((), {"fail": "connect: network error for pat@example.test"}, "unreached"), ((), {"fail": "made-up trouble"}, "failed")])
def test_it_leaves_the_login_the_settings_and_the_token_as_they_were(place, codes, how, why):
    place.keep_token()
    place.how(child=True, ignore_term=True, **how)
    before = {p: p.read_bytes() for p in (place.homes[A] / ".claude").iterdir()}
    out, _ = _run(codes=codes)
    assert out["status"] == "ended" and out["why"] == why and "example.test" not in json.dumps(out)
    assert {p: p.read_bytes() for p in (place.homes[A] / ".claude").iterdir()} == before
    assert _gone(place.notes()[0]["pid"]) and _gone(int((place.folder / "child").read_text()))
    assert H.signed_in_at(None, "claude", A) is None


@pytest.mark.parametrize("line,why", [
    ("Couldn't log in: connect ECONNREFUSED 127.0.0.1:9", "unreached"),
    ("Login failed: connect ECONNREFUSED 127.0.0.1:9", "unreached"),
    ("Login failed: read ECONNRESET", "unreached"), ("Login failed: connect ETIMEDOUT 192.0.2.1:443", "unreached"),
    ("Login failed: getaddrinfo ENOTFOUND example.test", "unreached"),
    ("Login failed: getaddrinfo EAI_AGAIN example.test", "unreached"),
    ("Login failed: Request failed with status code 502", "unreached"),
    ("Login failed: Request failed with status code 418", "failed")])
def test_no_network_is_told_from_a_refusal(line, why):
    """The lines as releases of Claude Code print them."""
    assert H._why_failed(line, False) == why and not H._turned_down(line, True)


def test_a_status_of_a_refusal_is_about_the_code_only_once_it_was_sent():
    line = "Login failed: Request failed with status code 400"
    assert H._turned_down(line, True) and not H._turned_down(line, False)


ENDS = "2099-01-02T03:04:05Z"


@pytest.mark.parametrize("how,status,why,said", [
    ({"linger": 1}, "ok", None, "the sign-in is complete"),
    ({"linger_after": 60, "ends": ENDS}, "ok", None, "the sign-in is complete"),
    ({"linger_after": 60}, "ended", "sent", "may be signed in now"),
    ({"linger": 60}, "ended", "cancelled", "")])
def test_an_end_after_the_code_was_sent_says_what_is_there(place, monkeypatch, how, status, why, said):
    """Cancel, or a bot that stops, while Claude Code works with the code:
    it gets a moment to finish, and a login that it kept is no "cancelled"."""
    monkeypatch.setattr(H, "FINISH_S", 3)
    if why == "cancelled":
        (place.homes[A] / ".claude" / "login.json").write_text(json.dumps({**OLD, "ends": ENDS}))
    place.how(child=True, **how)
    out, _ = _run(then_close=True)
    assert out["status"] == status and out.get("why") == why and said in out["text"]
    assert (place.login(A)["n"] == 1) is (why == "cancelled")
    assert bool(H.signed_in_at(None, "claude", A)) is (status == "ok")
    assert _gone(place.notes()[0]["pid"]) and _gone(int((place.folder / "child").read_text()))


def test_a_login_that_landed_counts_when_the_program_is_slow_to_go(place, monkeypatch):
    """Its last words are out, and it does not end: that is no failure."""
    assert "child.wait(10)" in C._RUNNER
    monkeypatch.setattr(C, "_RUNNER", C._RUNNER.replace("child.wait(10)", "child.wait(1)"))
    place.how(slow_exit=60, ends=ENDS)
    out, _ = _run()
    assert out["status"] == "ok" and place.login(A)["n"] == 2 and _gone(place.notes()[0]["pid"])


def test_the_clock_of_the_link_is_over_once_the_code_is_there(place, monkeypatch):
    """A code that comes in the link's last moment gets the time to be
    checked, and the login the time to be proved."""
    monkeypatch.setattr(H.Live, "LOOK_S", 0.1)
    monkeypatch.setattr(H, "GRACE_S", 0)
    monkeypatch.setattr(H, "AROUND_S", 0)
    place.keep_token()
    place.how(turn_wait=2)
    out, _live = _bot(place, monkeypatch, lambda live, nonce, line: live.give(
        "C1", "m1", live.shown()["ask"], fake.CODE), CODE_TTL_S=1.5)
    assert out["status"] == "ok" and "removed an old sign-in token" in out["text"]


def test_cancel_after_the_code_waits_for_the_answer(place, monkeypatch):
    """Longer than a Cancel before the code would."""
    monkeypatch.setattr(H.Live, "LOOK_S", 0.1)
    monkeypatch.setattr(H, "CANCEL_S", 0.2)
    place.how(linger=2)

    def on_ask(live, nonce, line):
        live.give("C1", "m1", live.shown()["ask"], fake.CODE)
        assert live.cancel(nonce)
    out, _live = _bot(place, monkeypatch, on_ask)
    assert out["status"] == "ok" and "the sign-in is complete" in out["text"] and place.login(A)["n"] == 2


def test_a_bot_that_is_killed_after_the_code_says_so_on_its_card(place, monkeypatch):
    place.how(linger=60)
    nonce, token = _card()
    H._cards_update(lambda cards, now: cards[nonce].update(channel="C1", id="m1"))
    proc = _spawn(place, monkeypatch)()
    proc.stdin.write(json.dumps({"token": token, "nonce": nonce}) + "\n")
    proc.stdin.flush()
    assert json.loads(proc.stdout.readline())["status"] == "ask"
    proc.stdin.write(fake.CODE + "\n")
    proc.stdin.flush()
    end = time.time() + 8
    while not H._read_json(H._base() / H.CARDS_FILE)[nonce].get("sent") and time.time() < end:
        time.sleep(0.02)
    proc.kill()
    proc.wait(20)
    proc.stdout.close()
    proc.stdin.close()
    [card] = H.cut_off_cards()
    assert card["sent"] is True and "may be signed in now" in H.cut_off_text(card["provider"], card["sent"])
    assert _gone(place.notes()[0]["pid"])


def test_after_a_paste_that_was_no_code_nothing_was_sent(place, monkeypatch):
    """A bot that is killed then, or a Cancel, has no code to tell of."""
    nonce, token = _card()
    H._cards_update(lambda cards, now: cards[nonce].update(channel="C1", id="m1"))
    proc = _spawn(place, monkeypatch)()
    try:
        for line, again in ((json.dumps({"token": token, "nonce": nonce}), False), ("made-up-half", True)):
            proc.stdin.write(line + "\n")
            proc.stdin.flush()
            got = json.loads(proc.stdout.readline())
            assert got["status"] == "ask" and got["again"] is again
    finally:
        proc.kill()
        proc.wait(20)
        proc.stdout.close()
        proc.stdin.close()
    [card] = H.cut_off_cards()
    assert card["sent"] is False and "may be signed in" not in H.cut_off_text(card["provider"], card["sent"])
    for codes, then_close in ((("made-up-half", None), False), (("made-up-half",), True)):
        monkeypatch.setattr(H, "CODE_TTL_S", 5)
        out, lines = _run(codes=codes, then_close=then_close)
        assert out["status"] == "ended" and out["why"] == "cancelled" and "already sent" not in out["text"]
        assert len(lines) == (1 if then_close else 2)       # a card that is closed asks for nothing more


def test_the_card_stays_while_a_code_is_checked(place):
    """The link's time is over by then, and the code is still at work."""
    live = H.Live(lambda: None)
    live._now = {"provider": "claude", "channel": "C1", "id": "m1", "nonce": "n", "n": 1, "of": 1, "link": fake.LINK,
                 "ask": "", "again": False, "until": time.time() - 1, "sent": True}
    assert live.shown()["paste"]
    live._now["sent"] = False
    assert live.shown() == {}


def test_the_clock_ends_it(place, monkeypatch):
    monkeypatch.setattr(H, "CODE_TTL_S", 0.5)
    out, lines = _run(codes=())
    assert len(lines) == 1 and out["why"] == "expired" and "time for this sign-in is up" in out["text"]
    assert _gone(place.notes()[0]["pid"])


def test_a_program_that_hangs_on_the_code_is_ended(place, monkeypatch):
    monkeypatch.setattr(H, "CODE_WAIT_S", 1.5)
    place.how(hang=True)
    out, _ = _run()
    assert out["why"] == "sent" and _gone(place.notes()[0]["pid"])      # nothing here tells whether it finished
    (place.homes[A] / ".claude" / "login.json").write_text(json.dumps({**OLD, "ends": ENDS}))
    out, _ = _run()
    assert out["status"] == "ended" and out["why"] == "unreached" and place.login(A)["n"] == 1


def test_the_runner_ends_the_program_by_itself_when_its_time_is_up(place):
    """Also where nothing else is left to end it."""
    cmd, env = C.runner(A, C.program(A), 1)
    r, w = os.pipe()
    try:
        assert subprocess.run(cmd, stdin=r, stdout=subprocess.DEVNULL, env=env, timeout=30).returncode == 124
    finally:
        os.close(r)
        os.close(w)
    assert _gone(place.notes()[0]["pid"])


def test_cancel_ends_the_bots_sign_in(place, monkeypatch):
    place.how(child=True)

    def on_ask(live, nonce, line):
        ask = live.shown()["ask"]
        assert live.cancel(nonce) and live.shown() == {}
        with pytest.raises(ValueError):
            live.give("C1", "m1", ask, fake.CODE)
    out, live = _bot(place, monkeypatch, on_ask)
    assert out["why"] == "cancelled" and live.running() is None and place.login(A) == OLD
    assert _gone(place.notes()[0]["pid"]) and _gone(int((place.folder / "child").read_text()))


@pytest.mark.parametrize("how", ["stopped", "killed"])
def test_a_bot_that_goes_away_leaves_no_program_behind(place, monkeypatch, how):
    place.how(child=True, ignore_term=True)
    nonce, token = _card()
    proc = _spawn(place, monkeypatch)()
    proc.stdin.write(json.dumps({"token": token, "nonce": nonce}) + "\n")
    proc.stdin.flush()
    assert json.loads(proc.stdout.readline())["status"] == "ask"
    proc.stdin.close() if how == "stopped" else proc.kill()
    assert _gone(place.notes()[0]["pid"]) and _gone(int((place.folder / "child").read_text()))
    proc.wait(20)
    proc.stdout.close()
    if how == "killed":
        proc.stdin.close()
    assert place.login(A) == OLD


# ── a token that is kept in the settings ─────────────────────────────

def test_a_kept_token_that_is_refused_goes_once_the_new_login_answered(place):
    """It would stand in front of the new login on every run. The account's
    connectors stay out of its runs, as they were with the token."""
    place.keep_token()
    out, _ = _run()
    assert out["status"] == "ok" and "removed an old sign-in token" in out["text"] and TOKEN not in json.dumps(out)
    assert place.settings() == {"model": "made-up", "env": {"OTHER": "1", C.CONNECTORS_VAR: "false"}}
    f = place.homes[A] / ".claude" / "settings.json"
    assert f.stat().st_mode & 0o777 == 0o600 and [p.name for p in f.parent.iterdir() if "tmp" in p.name] == []
    turns = place.notes("turn")
    assert ["--settings" in t["args"] for t in turns] == [True, False]      # the proof first, without the token
    assert all(t["args"][t["args"].index("--tools") + 1] == "" and "--strict-mcp-config" in t["args"] for t in turns)


@pytest.mark.parametrize("how,said", [({"good_token": TOKEN}, "older token on the computer still works"),
                                      ({"limit": True}, "could not try the new sign-in yet")])
def test_a_kept_token_that_works_or_that_nothing_proved_useless_stays(place, how, said):
    place.keep_token()
    place.how(**how)
    out, _ = _run()
    assert out["status"] == "ok" and said in out["text"] and place.settings()["env"][C.TOKEN_VAR] == TOKEN


def test_a_token_that_only_did_not_answer_stays(place):
    """The new login answers, and the run on the token says nothing either
    way: only a refusal takes a token out. The words name what may stand in
    front, and are no plain success."""
    place.keep_token()
    place.how(token_limit=True)
    assert C.settle(A) == ("ok", "kept")
    out, _ = _run()
    assert out["status"] == "ok" and place.settings()["env"][C.TOKEN_VAR] == TOKEN
    assert "older sign-in token on the computer that Claude Code uses first" in out["text"] and C.TOKEN_VAR in out["text"]


@pytest.mark.parametrize("status,words", [
    (None, "Unable to connect to API: SSL certificate has expired"),
    (None, "Unable to connect to API: SSL certificate has been revoked"),
    (None, "You are already on the highest individual plan. For additional usage, run /login to switch to an API "
           "usage-billed account."),
    (403, "API Error: 403 Made-up words: not in this region."), (429, "Made-up words."), (500, "Made-up words.")])
def test_an_error_that_is_not_about_the_login_takes_no_token(place, status, words):
    place.keep_token()
    place.how(token_says=[status, words])
    assert C.settle(A) == ("ok", "kept") and place.settings()["env"][C.TOKEN_VAR] == TOKEN


@pytest.mark.parametrize("status,words", [
    (401, "Made-up words."), (None, "Failed to authenticate. API Error: 401 Made-up words."),
    (None, "OAuth token revoked \u00b7 Please run /login"), (403, "OAuth token has been revoked."),
    (None, "OAuth token has expired."), (None, "Login expired \u00b7 Please run /login"),
    (None, "Invalid bearer token"), (None, "Not logged in \u00b7 Please run /login")])
def test_a_refusal_of_the_token_takes_it(place, status, words):
    place.keep_token()
    place.how(token_says=[status, words])
    assert C.settle(A) == ("ok", "gone") and C.TOKEN_VAR not in place.settings()["env"]


def test_a_refused_token_that_cannot_be_taken_out_is_no_success(place, tmp_path):
    """The next turn would use it and be refused, so the way out is named
    and Settings goes on to say signed out."""
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"env": {C.TOKEN_VAR: TOKEN}}))
    (place.homes[A] / ".claude" / "settings.json").symlink_to(other)
    _lost(place)
    assert C.settle(A) == ("ok", "stuck")
    out, _ = _run()
    assert out["status"] == "ended" and out["why"] == "old token stays" and TOKEN in other.read_text()
    assert C.TOKEN_VAR in out["text"] and C.token_place(A) in out["text"] and TOKEN not in out["text"]
    assert H.signed_in_at(None, "claude", A) is None
    assert H.SignInSettings().get()["models"][0]["words"].startswith("Signed out.")
    place.how(good_token=TOKEN)
    assert C.settle(A) == ("ok", "none") and _run()[0]["status"] == "ok"


def test_a_new_login_that_is_refused_takes_no_token_and_says_so(place):
    place.keep_token()
    place.how(login_refused=True)
    out, _ = _run()
    assert out["status"] == "ended" and out["why"] == "not taken" and "at the computer" in out["text"]
    assert place.settings()["env"][C.TOKEN_VAR] == TOKEN and H.signed_in_at(None, "claude", A) is None


def test_the_owners_settings_get_no_setting_that_was_not_there(place):
    place.keep_token(O)
    out, _ = _run((O,))
    assert out["status"] == "ok" and place.settings(O)["env"] == {"OTHER": "1"}


@pytest.mark.parametrize("text", ["not json", "[]", '{"env": 7}'])
def test_settings_that_cannot_be_read_are_left_as_they_are(place, text):
    f = place.homes[A] / ".claude" / "settings.json"
    f.write_text(text)
    assert C._settings(A, "drop") == "unread" and f.read_text() == text


def test_a_link_in_place_of_the_settings_is_not_followed(place, tmp_path):
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"env": {C.TOKEN_VAR: TOKEN}}))
    f = place.homes[A] / ".claude" / "settings.json"
    f.symlink_to(other)
    assert C._settings(A, "drop") == "unread" and f.is_symlink() and TOKEN in other.read_text()


# ── what Settings says ───────────────────────────────────────────────

@pytest.fixture
def row(place, monkeypatch):
    import model_routing as mr
    here = ["claude"]
    monkeypatch.setattr(mr, "set_up", lambda *a, **k: list(here))
    monkeypatch.setattr(mr, "watched", lambda *a, **k: list(here))
    monkeypatch.setattr(mr, "hosted_default", lambda *a: "")

    def look(*up, ends=None, out=()):
        here[:] = up or ["claude"]
        for a in (A, O):
            f = place.homes[a] / ".claude" / "login.json"
            f.unlink(missing_ok=True)
            if a not in out:
                f.write_text(json.dumps({**OLD, "ends": ends}))
        return H.SignInSettings().get()["models"][0]
    return look


def test_the_row_offers_the_button_when_claude_is_signed_out(row, place):
    assert row() == {"model": "claude", "name": "Claude", "works": False, "ok": True, "words": "Signed in."}
    got = row(out=(A,))
    assert got["words"] == "Signed out." and got["action"] == {"label": "Sign in again", "say": "connect Claude"}
    assert row(out=(O,))["words"] == "Signed out for sorting your mail."
    assert "example.test" not in json.dumps(got) and place.notes("turn") == []       # no model runs for it


def test_the_row_warns_some_days_before_the_login_ends(row, place, monkeypatch):
    soon = datetime.now(timezone.utc) + timedelta(days=5)
    got = row(ends=soon.isoformat().replace("+00:00", "Z"))
    day = soon.astimezone()
    assert got["ok"] is False and got["words"] == f"Signed in, but this ends about {day.day} {day:%B}."
    assert got["action"]["say"] == "connect Claude" and place.notes("turn") == []
    assert row(ends=(soon + timedelta(days=30)).isoformat())["words"] == "Signed in."
    monkeypatch.setattr(sys, "platform", "darwin")
    got = row(ends=soon.isoformat())
    assert "action" not in got and got["step"] == f"bash {C.TOKEN_SCRIPT}"
    got = row(out=(O,))
    assert got["words"].startswith("Signed out for sorting your mail.") and got["step"] == "claude auth login"


def test_the_switch_to_codex_is_named_only_where_codex_is_set_up(row):
    assert "Codex" not in row(out=(A,))["words"]
    assert "Codex is set up here too" in row("claude", "codex", out=(A,))["words"]
    assert "Codex" not in row("claude", "codex")["words"]


def test_a_refused_token_reads_as_signed_out_until_a_sign_in_from_the_chat(row, place, monkeypatch):
    """`auth status` counts a refused token as a login; the last run does not."""
    assert row()["ok"] is True
    _lost(place)
    assert row()["words"] == "Signed out."
    monkeypatch.setattr(H, "available", lambda *a: (False, ""))
    assert row()["words"] == "Signed out. Sign in again at the computer:"
    monkeypatch.setattr(C, "settle", lambda account: ("ok", "none"))
    H._settle(H.PROVIDERS["claude"], A, {})
    assert row()["ok"] is True


def test_a_new_login_at_the_computer_ends_a_refusal_without_a_run(place):
    login = place.homes[A] / ".claude" / "login.json"

    def signed_in(ends):
        login.write_text(json.dumps({**OLD, "ends": ends}))

    for was, new in (("2036-07-01T09:00:00Z", "2036-07-10T09:00:00Z"), (None, "2036-07-10T09:00:00Z")):
        signed_in(was)
        for account in (A, O):
            C.note(account, "API Error: 401")
        assert C.refused(A) and C.state(A)[0] is False, "the login that was turned away"
        signed_in(new)
        assert not C.refused(A) and C.state(A)[0] is True and C.owner_refused()
        signed_in(None)
        assert C.refused(A), "a token that has no end tells nothing"
    login.unlink()
    assert C.refused(A), "signed out"
    signed_in("2036-07-10T09:00:00Z")
    C.note(A, "API Error: 401")
    assert C.refused(A), "the new login is turned away too"
    assert place.notes("turn") == [] and "example.test" not in (place.private / "logs" / C.RECORD).read_text()
    assert C.main(["answered"]) == 0 and not C.refused(A) and C.owner_refused()


def test_the_words_are_plain(place):
    from plain_words import JARGON
    p = H.PROVIDERS["claude"]
    texts = [H.done_text(p, [w]) for w in ("changed", "same", "first", "unread")]
    texts += [H.cut_off_text("claude"), H.cut_off_text("claude", True)]
    texts += [H._ended_text(p, w) for w in ("cancelled", "expired", "silent", "turned down", "failed", "unreached",
                                            "sent")]
    texts += [line for line in H.plan("claude")["lines"] if "at the computer" not in line]
    for text in texts:
        assert not JARGON.search(text) and "—" not in text, text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
