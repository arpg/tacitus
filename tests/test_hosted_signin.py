#!/usr/bin/env python3
"""hosted_signin.py: signing in to Codex again from the chat.

A made-up codex (fake_codex_signin.py) prints a link and a code and waits;
no real program, account or network is used. The tests hold: the tap's
one-time token starts it and nothing else does; only the provider's exact
link and a code of its form reach the card; the program must be one that
the assistant's account cannot change, behind its launcher too; the working login stays until the
new one is whole and Codex takes it; it is written as the account it is for, through no link;
one sign-in at a time, ended with its program by Cancel, the clock and a
bot that stopped; no code, login or address in a file or a log.
"""
from __future__ import annotations

import fnmatch
import json
import os
import platform
import stat
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-hosted-signin-")

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

import codex_harness  # noqa: E402
import codex_login as cl  # noqa: E402
import fake_codex_signin as fake  # noqa: E402
import graph_actions as ga  # noqa: E402
import hosted_signin as H  # noqa: E402
import hosted_text  # noqa: E402
import owner_trust  # noqa: E402

A, O = cl.ASSISTANT, cl.OWNER
OWNER_USED = cl.owner_used      # the real one; `place` puts its own answer there


@pytest.fixture
def place(tmp_path, monkeypatch):
    """An owner process on a scratch install with both accounts: the
    assistant's home and the owner's, each with a login of the made-up
    account pat, and one made-up codex for both."""
    priv, bot, own = tmp_path / "private", tmp_path / "bot", tmp_path / "own"
    for d in (priv, bot, own):
        d.mkdir(mode=0o700)
    for home in (bot, own):
        (home / ".codex").mkdir(mode=0o700)
        (home / ".codex" / "auth.json").write_text(json.dumps(fake.login("pat")))
    exe = fake.install(tmp_path / "prog")
    path = f"{exe.parent}:/usr/bin:/bin"
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("CODEX_HOME", str(own / ".codex"))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_FILE", priv / "pending-confirmations.json")
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_LOCK", priv / "pending-confirmations.lock")
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: str(exe))
    monkeypatch.setattr(hosted_text, "owner_checked", lambda _exe: True)
    monkeypatch.setattr(codex_harness, "BOT_HOME", bot)
    monkeypatch.setattr(codex_harness, "_bot_env", lambda extra=None: ["env", "-i", f"HOME={bot}", f"PATH={path}"])
    import codex_cli
    import update_status
    monkeypatch.setattr(codex_cli, "resident_program", lambda: str(exe))
    monkeypatch.setattr(update_status, "in_container", lambda: False)  # also where the tests run in one
    states = {A: cl.REFUSED, O: cl.SIGNED_IN}
    monkeypatch.setattr(cl, "state", lambda a: states[a])
    monkeypatch.setattr(cl, "owner_used", lambda: True)

    class Place:
        prog, private = exe.parent, priv
        homes = {A: bot / ".codex", O: own / ".codex"}
        said = states

        def how(self, **how):
            fake.install(self.prog, **how)

        def login(self, account):
            return json.loads((self.homes[account] / "auth.json").read_text())

        def runs(self):
            return [json.loads(p.read_text()) for p in sorted(self.prog.glob("run-*"))]

        def approve(self, n=1):
            (self.prog / f"approve-{n}").write_text("")

        def kept(self):
            """Every byte that the sign-in left in the owner's folders."""
            return "\n".join(p.read_text(errors="replace") for p in self.private.rglob("*") if p.is_file())
    return Place()


def _card(accounts=(A,)) -> tuple[str, str]:
    nonce = H.new_card("codex", list(accounts))
    assert H.claim_card(nonce) == "ok"
    return nonce, ga._mint_confirmation(H.TOKEN_ACTION, nonce, "made-up tap")


def _run(place, accounts=(A,), approve=True, cancel=None, request=None):
    """A tapped card's sign-in in this process: (its end, its lines)."""
    nonce, token = _card(accounts)
    lines, (r, w) = [], os.pipe()

    def emit(line):
        lines.append(line)
        if line["status"] == "code":
            if approve:
                place.approve(line["n"])
            if cancel is not None:
                cancel(w)
    try:
        return H.run(request or {"token": token, "nonce": nonce}, r, emit), lines
    finally:
        os.close(r)
        try:
            os.close(w)
        except OSError:
            pass


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def _gone(pid: int) -> bool:
    end = time.time() + 5
    while _alive(pid) and time.time() < end:
        time.sleep(0.02)
    return not _alive(pid)


# ── the words, and what a card offers ────────────────────────────────

@pytest.mark.parametrize("text", ["connect Codex", "Connect codex.", "reconnect Codex", "sign in to Codex",
                                  "sign in to codex again", "please connect Codex", "Connect to Codex, please",
                                  "log in to Codex", "login to codex", "sign in again to Codex", "connect ChatGPT",
                                  "sign in to my ChatGPT again"])
def test_the_command(text):
    assert H.parse_command(text) == "codex"
    assert H.parse_command(H.words("codex")) == "codex"


@pytest.mark.parametrize("text", ["", "connect Outlook", "why is Codex signed out?",
                                  "connect Codex and then send the mail", "sign in to Codex and Claude",
                                  "reconnect me with Codex tomorrow", "log out of Codex", "please"])
def test_other_words_are_not_the_command(text):
    assert H.parse_command(text) == ""


def test_one_card_repairs_what_is_broken_and_says_when_there_are_two(place):
    assert H.plan("codex")["accounts"] == [A]
    place.said.update({A: cl.SIGNED_IN, O: cl.SIGNED_OUT})
    out = H.plan("codex")
    assert out["accounts"] == [O] and "sorts your mail" in out["lines"][0]
    place.said.update({A: cl.SIGNED_OUT, O: cl.REFUSED})
    out = H.plan("codex")
    assert out["accounts"] == [A, O] and out["lines"][0].startswith("Two Codex sign-ins ended")
    place.said.update({A: cl.SIGNED_IN, O: cl.SIGNED_IN})
    out = H.plan("codex")
    assert out["accounts"] == [A] and "stays as it is until" in out["lines"][0]
    assert out["title"] == "Sign in to Codex again"


def test_the_owners_codex_is_left_alone_while_no_task_uses_it(place, monkeypatch):
    monkeypatch.setattr(cl, "owner_used", lambda: False)
    place.said[O] = cl.SIGNED_OUT
    assert H.plan("codex")["accounts"] == [A]


def test_the_first_sign_in_works_the_same_way(place):
    (place.homes[A] / "auth.json").unlink()
    place.homes[A].rmdir()
    place.said[A] = cl.SIGNED_OUT
    assert H.plan("codex")["title"] == "Sign in to Codex"
    out, _ = _run(place)
    assert out["status"] == "ok" and place.login(A) == fake.login("pat", 2)
    assert stat.S_IMODE(place.homes[A].stat().st_mode) == 0o700


def test_an_assistant_with_no_codex_is_told_the_step_for_it(place, monkeypatch):
    place.said[A] = cl.UNKNOWN
    monkeypatch.setattr(cl, "program_version", lambda a: "")
    out = H.plan("codex")
    assert out["status"] == "error" and "deploy/enable-codex.sh" in out["text"]


def test_no_codex_on_this_computer_is_told_the_step_for_it(place, monkeypatch):
    """Not the command of a Codex that is not there."""
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: "")
    monkeypatch.setattr(cl, "owner_used", lambda: False)
    monkeypatch.setattr(cl, "program_version", lambda a: "")
    place.said[A] = cl.UNKNOWN
    out = H.plan("codex")
    assert out["status"] == "error" and "not set up" in out["text"] and "login --device-auth" not in out["text"]


@pytest.fixture
def docker(place, tmp_path, monkeypatch):
    """The made-up install in a container of the image, ready for Codex:
    the settings are there, Codex is picked and the check passed."""
    import codex_confined as cc
    mark, record = tmp_path / "container-check", tmp_path / "sandbox.json"
    mark.touch()
    monkeypatch.setattr(cc, "CONTAINER_MARK", mark)
    monkeypatch.setattr(cc, "CONTAINER_RECORD", record)
    monkeypatch.setattr(cc, "CONTAINER_KEEPER", os.getuid())
    monkeypatch.setenv("EA_CONTAINER", "docker")
    here = {"trouble": "", "kept": True}
    answer = tmp_path / "models"
    monkeypatch.setenv("EA_MODELS_FILE", str(answer))
    answer.write_text("claude codex\n")
    monkeypatch.setattr(cc, "image_program_trouble", lambda: here["trouble"])
    monkeypatch.setattr(H.os.path, "ismount", lambda p: here["kept"] and Path(p) == place.homes[A])

    def check(text):
        record.write_text(text)
        record.chmod(0o644)
    place.here, place.record, place.check, place.answer = here, record, check, answer
    check('{"ok": true, "detail": ""}')
    return place


def _no_card_in_docker(place) -> str:
    """The one answer of each place that could offer the card."""
    import status_light
    text = H.plan("codex")["text"]
    assert H.plan("codex")["status"] == "error" and H.available("codex") == (False, text)
    assert not status_light._ai_from_chat("codex", A)
    row = H._codex_row()
    assert "action" not in row and "step" not in row and row["words"].startswith("Signed out. ")
    assert row["words"].endswith(text.split(": ", 1)[1])
    nonce, token = _card()
    with pytest.raises(H.Refused):
        H.run({"token": token, "nonce": nonce}, 0, lambda line: None)
    assert not place.runs() and place.login(A) == fake.login("pat")
    assert "enable-codex" not in text and "login --device-auth" not in text
    return text


def test_the_card_works_in_docker(docker):
    import status_light
    assert H.plan("codex")["accounts"] == [A] and status_light._ai_from_chat("codex", A)
    assert H._codex_row()["action"]["say"] == "connect Codex"
    out, _ = _run(docker)
    assert out["status"] == "ok" and docker.login(A) == fake.login("pat", 2)


def test_the_light_offers_the_card_for_the_owners_codex_only_where_it_is_seen(place, monkeypatch, tmp_path):
    """The bot's container in Docker has no volume for that sign-in."""
    import codex_confined
    import status_light
    monkeypatch.setattr(cl, "owner_used", OWNER_USED)
    monkeypatch.setattr(cl, "sorts_mail", lambda: True)
    assert status_light._ai_from_chat("codex", O)
    monkeypatch.setattr(codex_confined, "in_image", lambda: True)
    monkeypatch.setattr(H, "available", lambda key, account="": (True, ""))
    assert status_light._ai_from_chat("codex", O), "a container that has it"
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no-volume"))
    assert not status_light._ai_from_chat("codex", O) and status_light._ai_from_chat("codex", A)


def test_docker_without_codex_is_told_the_setup_command(docker):
    """With Claude alone the image still has a Codex, signed out."""
    docker.said[A] = cl.SIGNED_OUT
    docker.record.unlink()
    docker.answer.unlink()
    docker.here["kept"] = False
    text = _no_card_in_docker(docker)
    assert "`COMPOSE_FILE=compose.codex.yaml`" in text and "`docker compose run --rm setup`" in text
    docker.here["kept"] = True
    text = _no_card_in_docker(docker)
    assert "COMPOSE_FILE" not in text and "computer, run `docker compose run --rm setup`" in text
    docker.answer.write_text("claude\n")
    assert _no_card_in_docker(docker) == text
    # A check that passed, and nothing that would keep the login.
    docker.check('{"ok": true}')
    docker.here["kept"] = False
    assert "COMPOSE_FILE" in _no_card_in_docker(docker)


def test_a_sandbox_check_in_docker_is_no_sign_in_problem(docker):
    docker.said[A] = cl.SIGNED_OUT
    docker.check('{"ok": false, "detail": "made-up reason"}')
    text = _no_card_in_docker(docker)
    assert "safety check did not pass" in text and "Run setup again" in text and "made-up" not in text
    docker.record.unlink()      # picked while the containers ran
    text = _no_card_in_docker(docker)
    assert "has not run since you picked it" in text and "up -d --force-recreate`" in text
    docker.check('{"ok": true}')
    docker.here["trouble"] = "made-up trouble"
    assert "safety check did not pass" in _no_card_in_docker(docker)


def test_where_the_card_cannot_work_in_docker_the_step_is_the_compose_command(docker, monkeypatch):
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    assert "`docker compose run --rm agent codex login --device-auth`" in H.plan("codex")["text"]


def test_a_codex_in_docker_that_says_nothing_is_never_told_the_step_of_a_computer(docker, monkeypatch):
    docker.said[A] = cl.UNKNOWN
    monkeypatch.setattr(cl, "program_version", lambda a: "")
    assert H.plan("codex")["accounts"] == [A], "the image has its Codex, so the card can still work"
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    assert "`docker compose run --rm agent codex login --device-auth`" in H.plan("codex")["text"]
    docker.record.unlink()
    docker.answer.unlink()
    text = H.plan("codex")["text"]
    assert "`docker compose run --rm setup`" in text and "enable-codex" not in text


def test_the_owners_ended_sign_in_is_offered_while_the_assistant_has_no_codex(place, monkeypatch):
    monkeypatch.setattr(cl, "program_version", lambda a: "")
    place.said.update({A: cl.UNKNOWN, O: cl.SIGNED_OUT})
    out = H.plan("codex")
    assert out["status"] == "ok" and out["accounts"] == [O]


def test_where_the_chat_has_no_sign_in_the_step_is_for_the_account_that_ended(place, monkeypatch):
    place.said.update({A: cl.SIGNED_IN, O: cl.SIGNED_OUT})
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    assert "`codex login --device-auth`" in H.plan("codex")["text"]


def test_a_login_with_a_key_is_named_before_the_tap_and_after(place):
    (place.homes[A] / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "made-up-key"}))
    place.said[A] = cl.SIGNED_IN
    out = H.plan("codex")
    assert out["title"] == "Sign in to Codex again" and any("works with an OpenAI key now" in x for x in out["lines"])
    out, _ = _run(place)
    assert out["status"] == "ok" and "worked with an OpenAI key before" in out["text"]
    assert "made-up-key" not in json.dumps(out) + place.kept() and '"account_changed": "key"' in place.kept()


@pytest.mark.parametrize("was", ["not json", "{}", '{"tokens": {"id_token": "x"}}'])
def test_a_login_that_could_not_be_read_is_not_said_to_be_the_same_account(place, was):
    (place.homes[A] / "auth.json").write_text(was)
    assert H.plan("codex")["title"] == "Sign in to Codex again"
    out, _ = _run(place)
    assert out["status"] == "ok" and "could not read the sign-in from before" in out["text"]
    assert '"account_changed": "unread"' in place.kept()


def test_a_first_login_warns_of_no_other_account(place):
    (place.homes[A] / "auth.json").unlink()
    out, _ = _run(place)
    assert ":warning:" not in out["text"] and '"account_changed": false' in place.kept()


def test_a_login_kept_in_the_keyring_is_signed_in_at_the_computer(place):
    (place.homes[A] / "config.toml").write_text('model = "made-up"\ncli_auth_credentials_store = "keyring"\n')
    out = H.plan("codex")
    assert out["status"] == "error" and "login --device-auth" in out["text"]


# ── the sign-in, start to end ────────────────────────────────────────

def test_the_link_and_the_code_come_out_and_the_login_goes_to_the_assistant(place):
    out, lines = _run(place)
    code = lines[0]
    assert (code["link"], code["code"], code["n"], code["of"]) == (fake.LINK, fake.CODE, 1, 1)
    assert 14 * 60 < code["until"] - time.time() <= 15 * 60
    assert out["status"] == "ok" and "Codex is signed in" in out["text"] and "different" not in out["text"]
    assert place.login(A) == fake.login("pat", 2)
    assert place.login(O) == fake.login("pat")                  # the owner's own is as it was
    assert stat.S_IMODE((place.homes[A] / "auth.json").stat().st_mode) == 0o600
    assert os.listdir(place.homes[A]) == ["auth.json"]          # no half file left
    assert H.signed_in_at(None, "codex", A) and H.signed_in_at(None, "codex", O) is None


def test_two_sign_ins_are_approved_in_turn(place):
    place.how(codes=["AAAA-11111", "BBBB-22222"])
    out, lines = _run(place, (A, O))
    codes = [x for x in lines if x["status"] == "code"]
    assert [(x["n"], x["of"], x["code"]) for x in codes] == [(1, 2, "AAAA-11111"), (2, 2, "BBBB-22222")]
    assert out["status"] == "ok"
    assert place.login(A) == fake.login("pat", 2) and place.login(O) == fake.login("pat", 3)


def test_a_second_one_that_fails_says_that_the_first_worked(place):
    place.how(codes=["AAAA-11111", "not-a-code"])
    out, _ = _run(place, (A, O))
    assert out["status"] == "ended" and out["saved"] == 1 and "first of the two" in out["text"]
    assert place.login(A) == fake.login("pat", 2) and place.login(O) == fake.login("pat")


def test_another_account_is_said_when_the_second_sign_in_does_not_end_well(place):
    place.how(codes=["AAAA-11111", "not-a-code"], logins=[fake.login("sam", 2)])
    out, _ = _run(place, (A, O))
    assert out["status"] == "ended" and out["saved"] == 1 and "different OpenAI account" in out["text"]
    place.how(codes=["AAAA-11111", "BBBB-22222"], logins=[fake.login("kim", 2), fake.login("pat", 3)])
    for p in place.prog.glob("run-*"):
        p.unlink()
    out, _ = _run(place, (A, O))
    assert out["status"] == "ok" and "different OpenAI account" in out["text"]
    log = [json.loads(x) for x in next(place.private.rglob(H.AUDIT_LOG)).read_text().splitlines()]
    assert [x["account_changed"] for x in log if x["event"] == "signed in"] == [True, True, False]   # each its own


# ── who and what may start one ───────────────────────────────────────

def test_without_the_taps_token_no_program_starts(place):
    nonce, token = _card()
    other, other_token = _card()
    wrong = ga._mint_confirmation("send-draft", nonce, "made-up")
    for request in ({}, {"nonce": nonce}, {"nonce": nonce, "token": other_token}, {"nonce": nonce, "token": wrong}):
        with pytest.raises(H.Refused):
            H.run(request, 0, None)
    assert place.runs() == [] and place.login(A) == fake.login("pat")


def test_a_token_and_a_card_work_once(place):
    nonce, token = _card()
    out, _ = _run(place, request={"token": token, "nonce": nonce})
    assert out["status"] == "ok"
    with pytest.raises(H.Refused):
        H.run({"token": token, "nonce": nonce}, 0, None)
    with pytest.raises(H.Refused):          # a new token does not open a card that was used
        H.run({"token": ga._mint_confirmation(H.TOKEN_ACTION, nonce, "again"), "nonce": nonce}, 0, None)
    assert H.claim_card(nonce) == "used" and len(place.runs()) == 1


def test_a_cancelled_old_or_unknown_card_is_not_claimed(place, monkeypatch):
    nonce = H.new_card("codex", [A])
    assert H.card_live(nonce) and H.drop_card(nonce) == "ok" and H.claim_card(nonce) == "cancelled"
    assert H.claim_card("made-up-nonce-made-up") == "unknown" and H.claim_card("") == "unknown"
    old = H.new_card("codex", [A])
    now = time.time()
    monkeypatch.setattr(H.time, "time", lambda: now + H.CARD_TTL_S + 5)
    assert not H.card_live(old) and H.claim_card(old) == "expired"


def test_a_process_that_is_not_the_owners_is_refused(place, monkeypatch):
    nonce, token = _card()
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    with pytest.raises(H.Refused):
        H.run({"token": token, "nonce": nonce}, 0, None)
    assert H.available("codex")[0] is False and place.runs() == []


def test_a_model_turn_cannot_run_or_stage_a_sign_in():
    import mail_mediation as M
    from preprocessor.chatbot import staged_claims
    staged = " ".join(f"{k} {n}" for k, n in staged_claims.STAGED_ACTION_FILES).lower()
    assert "hosted" not in staged and "codex" not in staged
    assert "request-confirm" in M.GATED["graph_actions"] and "hosted_signin" not in M.SAFE
    denied = [ln[5:-1] for ln in (REPO / "scripts" / "disallowed-tools.txt").read_text().splitlines()
              if ln.startswith("Bash(") and ln.endswith(")")]
    for command in ("python3 /home/x/ea-system/preprocessor/hosted_signin.py run",
                    "python3 -m preprocessor.hosted_signin run",
                    "python3 -c 'import hosted_signin'",
                    "python3 preprocessor/graph_actions.py request-confirm --action hosted_sign_in --message-id=n"):
        assert any(fnmatch.fnmatchcase(command, pat) for pat in denied), command


# ── (a) the program whose code the owner reads ───────────────────────

# On a Mac the setup step's record of the file decides (the Mac test below).
by_its_path = pytest.mark.skipif(sys.platform == "darwin", reason="a Mac asks the setup step's record, not the path")


@by_its_path
def test_a_program_that_another_account_can_change_shows_no_code(place):
    """The launcher and the program it starts, with the folders of both."""
    real = Path(H.trusted_program("codex"))
    launcher = place.prog / "codex"
    assert real.name == "codex" and "vendor" in real.parts and launcher.resolve() != real
    folders = [d for d in {*real.parents, *launcher.resolve().parents} if d.is_relative_to(place.prog)]
    assert len(folders) > 5
    for path in (launcher.resolve(), real, *folders):
        was = stat.S_IMODE(path.stat().st_mode)
        path.chmod(was | stat.S_IWOTH)
        assert H.trusted_program("codex") == "", path
        path.chmod(was)
    assert H.trusted_program("codex") == str(real)


@by_its_path
def test_the_program_that_was_checked_is_the_one_that_runs(place):
    """The launcher is not run at all, so it leads the sign-in nowhere."""
    ran = place.prog / "launcher-ran"
    (place.prog / "codex").resolve().write_text(f"#!/bin/sh\ntouch {ran}\n")
    out, _ = _run(place)
    assert out["status"] == "ok" and not ran.exists()


@by_its_path
@pytest.mark.parametrize("vendor", ["lib/codex-linux-x64/vendor", "lib/codex/vendor"])
def test_the_program_is_found_in_each_place_npm_keeps_it(place, vendor):
    import shutil
    shutil.rmtree(place.prog / "lib" / "codex" / "node_modules")
    assert H.trusted_program("codex") == ""                     # a launcher with nothing known behind it
    real = fake.program(place.prog / vendor, place.prog)
    assert H.trusted_program("codex") == str(real)
    other = real.parents[1]
    other.rename(other.with_name("made_up_cpu-unknown-linux-musl"))
    assert H.trusted_program("codex") == ""                     # another kind of computer's


def test_a_program_with_no_launcher_is_used_as_it_is(place, monkeypatch, tmp_path):
    exe = tmp_path / "single"
    exe.write_bytes(b"\x7fELF made up")
    exe.chmod(0o755)
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: str(exe))
    assert H.trusted_program("codex") == str(exe)


def test_the_assistants_own_copy_is_never_the_one_that_shows_a_code(place, monkeypatch):
    monkeypatch.setattr(owner_trust, "resident_roots", lambda *t: (place.prog,))
    assert H.trusted_program("codex") == ""
    ok, why = H.available("codex")
    assert not ok and "at the computer" in why and "login --device-auth" in why
    nonce, token = _card()
    with pytest.raises(H.Refused) as e:
        H.run({"token": token, "nonce": nonce}, 0, None)
    assert "at the computer" in e.value.text and place.runs() == []


def test_on_a_mac_only_the_program_the_setup_step_checked(place, monkeypatch):
    monkeypatch.setattr(H.sys, "platform", "darwin")
    assert H.trusted_program("codex")
    monkeypatch.setattr(hosted_text, "owner_checked", lambda _exe: False)
    assert H.trusted_program("codex") == "" and not H.available("codex")[0]


def test_the_program_runs_in_a_new_folder_of_the_owners_with_no_secret(place, monkeypatch):
    monkeypatch.setenv("EA_WEB_TOKEN", "made-up-secret")
    monkeypatch.setenv("https_proxy", "http://proxy.example.test:1")
    _run(place)
    [seen] = place.runs()
    assert Path(seen["home"]).parent == place.private / H.SUBDIR and not Path(seen["home"]).exists()
    assert seen["settings"] == 'cli_auth_credentials_store = "file"\n'
    assert "EA_WEB_TOKEN" not in seen["env"] and "https_proxy" in seen["env"]
    assert not (place.prog / "revoked").exists()                # no login was in that folder


def test_a_link_in_the_assistants_folder_leads_the_login_nowhere(place, tmp_path):
    trap = tmp_path / "elsewhere"
    trap.mkdir()
    (trap / "file").write_text("made-up")
    auth = place.homes[A] / "auth.json"
    auth.unlink()
    auth.symlink_to(trap / "file")
    out, _ = _run(place)
    assert out["status"] == "ok" and (trap / "file").read_text() == "made-up" and not auth.is_symlink()
    auth.unlink()
    place.homes[A].rmdir()
    place.homes[A].symlink_to(trap)                             # the folder itself
    assert H.plan("codex")["status"] == "error"
    for p in place.prog.glob("run-*"):
        p.unlink()
    out, _ = _run(place)
    assert out["status"] == "ended" and "at the computer" in out["text"]
    assert sorted(os.listdir(trap)) == ["file"]


# ── (b) the exact link, a code of the exact form ─────────────────────

@pytest.mark.parametrize("link", [
    "https://auth.openai.com.example.test/codex/device", "https://auth.openai.com/codex/device?user=x",
    "http://auth.openai.com/codex/device", "https://example.test/codex/device",
    "https://auth.openai.com/codex/device/", "https://pat@auth.openai.com/codex/device"])
def test_any_other_link_ends_the_sign_in(place, link):
    place.how(link=link)
    out, lines = _run(place)
    assert out["why"] == "link" and lines == [] and link not in json.dumps(out) and link not in place.kept()
    assert place.login(A) == fake.login("pat") and _gone(place.runs()[0]["pid"])


@pytest.mark.parametrize("code", ["ABCD12345", "abcd-12345", "ABCD-123456", "<b>ABCD-12345</b>"])
def test_a_code_of_another_form_ends_the_sign_in(place, code):
    place.how(codes=[code])
    out, lines = _run(place)
    assert out["why"] == "code" and lines == [] and code not in json.dumps(out) and code not in place.kept()


def test_a_second_link_after_the_right_one_is_refused_too():
    p = H.PROVIDERS["codex"]
    assert H.read_code(p, f"   {p.link}\n") is None
    assert H.read_code(p, f"{p.link}\n\nABCD-EFGH") is None                 # the line is not whole yet
    assert H.read_code(p, f"{p.link}\n\nABCD-EFGH\n") == "ABCD-EFGH"
    with pytest.raises(H._Ended):
        H.read_code(p, f"{p.link}\nhttps://example.test/x\nABCD-EFGH\n")


def test_a_code_counts_only_after_the_providers_link_on_its_own_line():
    p = H.PROVIDERS["codex"]
    for said in ("ABCD-EFGH\n", f"Open {p.link}x now\nABCD-EFGH\n", "See https://example.test/x here\nABCD-EFGH\n"):
        assert H.read_code(p, said) is None, said


def test_a_notice_with_a_link_does_not_end_the_sign_in(place):
    place.how(before="A new release is out: see https://example.test/releases for what is new.")
    out, lines = _run(place)
    assert out["status"] == "ok" and lines[0]["link"] == fake.LINK and "example.test/rel" not in json.dumps(lines)


@pytest.mark.parametrize("said,why,words", [
    ("Error: failed to request device code: error sending request for url (https://auth.openai.com/api/x)",
     "unreached", "OpenAI did not answer"),
    ("Error logging in with device code: device code request failed with status 503 Service Unavailable",
     "unreached", "OpenAI did not answer"),
    ("Error logging in with device code: device code request failed with status 429 Too Many Requests",
     "busy", "Wait a few minutes"),
    ("Error: device code login is not enabled for this server.", "off", "gives no codes to this account"),
    ("Error: the installed certificate has expired", "failed", "did not finish"),       # no code's time was up
    ("made-up trouble", "failed", "did not finish")])
def test_a_sign_in_with_no_code_says_what_went_wrong(place, said, why, words):
    place.how(no_code=said)
    out, lines = _run(place)
    assert lines == [] and out["why"] == why and words in out["text"]
    assert "link I do not know" not in out["text"] and "auth.openai.com" not in out["text"]


@pytest.mark.parametrize("said,why", [
    ("device auth timed out after 15 minutes", "expired"), ("device auth failed with status 502", "unreached"),
    ("device code exchange failed: error sending request for url (https://auth.openai.com/oauth/token)",
     "unreached")])
def test_a_sign_in_that_fails_after_the_code_says_what_went_wrong(place, said, why):
    place.how(fail=said)
    assert _run(place)[0]["why"] == why


# ── (c) what is kept nowhere ─────────────────────────────────────────

def test_no_code_login_or_address_is_in_a_file_or_in_what_is_printed(place):
    place.how(logins=[fake.login("sam", 2)])
    out, lines = _run(place)
    kept, said = place.kept(), json.dumps([out, lines])
    assert '"account_changed": true' in kept and '"signed in"' in kept
    for secret in (fake.CODE, fake.LINK, "made-up-access", "made-up-refresh", "@example.test", "acct-",
                   "Welcome to Codex"):
        assert secret not in kept, secret
    for secret in ("made-up-access", "made-up-refresh", "@example.test", "acct-", "Welcome to Codex"):
        assert secret not in said, secret
    assert fake.CODE not in json.dumps(out)


# ── (d) one at a time, and its end ───────────────────────────────────

@pytest.mark.parametrize("how", ["cancel", "bot gone"])
def test_cancel_and_a_bot_that_stopped_end_the_program_and_all_it_started(place, how):
    place.how(child=True, ignore_term=True)
    stop = (lambda w: os.write(w, b"cancel\n")) if how == "cancel" else os.close
    out, _ = _run(place, approve=False, cancel=stop)
    assert out["why"] == "cancelled" and "cancelled" in out["text"]
    assert _gone(place.runs()[0]["pid"]) and _gone(int((place.prog / "child").read_text()))
    assert list((place.private / H.SUBDIR).glob("try-*")) == []
    assert place.login(A) == fake.login("pat")


def test_the_clock_ends_it(place, monkeypatch):
    monkeypatch.setattr(H, "CODE_TTL_S", 0.2)
    monkeypatch.setattr(H, "GRACE_S", 0.1)
    out, lines = _run(place, approve=False)
    assert len(lines) == 1 and out["why"] == "expired" and "time is up" in out["text"]
    assert _gone(place.runs()[0]["pid"])
    monkeypatch.setattr(H, "CODE_WAIT_S", 0.5)
    place.how(silent=True)
    out, lines = _run(place)
    assert lines == [] and out["why"] == "silent"


def _spawn(place):
    """The bot's child as it runs, on the scratch install of `place`."""
    env = {**os.environ, "PLACE_PROG": str(place.prog), "PLACE_BOT": str(place.homes[A].parent)}
    start = ("import os, sys; sys.path.insert(0, %r); import hosted_signin as H, hosted_text, codex_harness, "
             "codex_cli, owner_trust, graph_actions as ga; from pathlib import Path; "
             "prog, bot, priv = os.environ['PLACE_PROG'], os.environ['PLACE_BOT'], Path(os.environ['EA_PRIVATE_DIR']); "
             "owner_trust.is_owner_process = lambda: True; hosted_text.owner_binary = lambda: prog + '/codex'; "
             "hosted_text.owner_checked = lambda e: True; codex_harness.BOT_HOME = Path(bot); "
             "codex_harness._bot_env = lambda e=None: ['env', '-i', 'HOME=' + bot, 'PATH=/usr/bin:/bin']; "
             "codex_cli.resident_program = lambda: prog + '/codex'; "
             "ga.PENDING_CONFIRMS_FILE = priv / 'pending-confirmations.json'; "
             "ga.PENDING_CONFIRMS_LOCK = priv / 'pending-confirmations.lock'; "
             "raise SystemExit(H.main(['run']))") % str(REPO / "preprocessor")
    return lambda: subprocess.Popen([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env,
                                    start_new_session=True)


def test_the_bots_sign_in_shows_the_code_while_it_works_and_one_runs_at_a_time(place):
    live = H.Live(_spawn(place))
    nonce, token = _card()
    assert live.take("codex", nonce, "C1", "m1") and not live.take("codex", "another", "C1", "m2")
    assert live.shown() == {} and live.running() == {"provider": "codex", "channel": "C1", "id": "m1"}
    seen = []

    def on_code(line):
        seen.append(live.shown())
        place.approve()
    out = live.run(token, on_code)
    assert out["status"] == "ok" and place.login(A) == fake.login("pat", 2)
    assert (seen[0]["code"], seen[0]["link"], seen[0]["id"], seen[0]["company"]) == (
        fake.CODE, fake.LINK, "m1", "OpenAI")
    assert live.shown() == {} and live.running() is None and live.take("codex", "n", "C", "m")


def test_cancel_reaches_the_bots_sign_in(place):
    place.how(child=True)
    live = H.Live(_spawn(place))
    nonce, token = _card()
    live.take("codex", nonce, "C1", "m1")
    assert not live.cancel("another card")

    def on_code(line):
        assert live.cancel(nonce) and live.shown() == {}
    out = live.run(token, on_code)
    assert out["why"] == "cancelled" and _gone(int((place.prog / "child").read_text()))
    live.take("codex", nonce, "C1", "m1")
    live.cancel(nonce)                                          # before the program started
    assert live.run(token, on_code)["why"] == "cancelled" and len(place.runs()) == 1


def test_a_bot_that_is_killed_leaves_no_program(place):
    place.how(child=True)
    nonce, token = _card()
    proc = _spawn(place)()
    proc.stdin.write(json.dumps({"token": token, "nonce": nonce}) + "\n")
    proc.stdin.flush()
    assert json.loads(proc.stdout.readline())["status"] == "code"
    proc.stdin.close()                                          # what the end of the bot does
    assert _gone(place.runs()[0]["pid"]) and _gone(int((place.prog / "child").read_text()))
    proc.wait(10)
    proc.stdout.close()
    left = place.private / H.SUBDIR / "try-left"
    left.mkdir()
    assert H.remove_old_folders() == 1 and not left.exists()


def test_a_helper_that_cannot_be_ended_is_not_waited_for(monkeypatch):
    """One that sudo starts is root's: this process may not end it."""
    made = []

    class Held(subprocess.Popen):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            made.append(self)

        def kill(self):
            raise PermissionError("made-up")
    monkeypatch.setattr(cl.subprocess, "Popen", Held)
    start = time.time()
    monkeypatch.setattr(cl.bounded, "__kwdefaults__", {"given": None, "timeout": 0.3})
    try:
        assert cl._run(["/bin/sleep", "20"]) is None
        monkeypatch.setattr(codex_harness, "_bot_env", lambda extra=None: ["/usr/bin/python3", "-c",
                                                                               "import time; time.sleep(20)"])
        assert H._store("save", A, b"made-up") == "" and time.time() - start < 5
    finally:
        monkeypatch.undo()
        for proc in made:
            os.kill(proc.pid, 9)
            proc.wait(5)


def _hang(tmp_path, body):
    """A child of the bot that runs `body` in place of a sign-in."""
    script = tmp_path / "child.py"
    script.write_text("import json, signal, sys, time\n" + body)
    return lambda: subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True)


CODE_LINE = ("print(json.dumps({'status': 'code', 'n': 1, 'of': 1, 'link': 'l', 'code': 'c', "
             "'until': time.time() + 0.2}), flush=True)\n")


@pytest.mark.parametrize("body,cancel", [
    ("time.sleep(60)\n", False), (CODE_LINE + "time.sleep(60)\n", False), (CODE_LINE + "time.sleep(60)\n", True),
    ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + CODE_LINE + "time.sleep(60)\n", False)],
    ids=["before the code", "after the code ended", "after Cancel", "deaf to the end"])
def test_a_child_that_hangs_is_ended_and_frees_the_place(place, tmp_path, monkeypatch, body, cancel):
    monkeypatch.setattr(H, "AROUND_S", 60 if cancel else 1)
    monkeypatch.setattr(H, "CODE_WAIT_S", 0.5)
    monkeypatch.setattr(H, "GRACE_S", 0)
    monkeypatch.setattr(H, "CANCEL_S", 0.5)
    monkeypatch.setattr(H.Live, "LOOK_S", 0.05)
    monkeypatch.setattr(H.Live, "STOP_S", 0.5)
    live = H.Live(_hang(tmp_path, body))
    left = H._new_folder()
    live.take("codex", "made-up", "C1", "m1")
    start, seen = time.time(), []
    out = live.run("made-up", lambda line: seen.append(line) or (cancel and live.cancel("made-up")))
    assert time.time() - start < 20 and len(seen) == (CODE_LINE in body)
    assert (out["why"] == "cancelled" and "cancelled" in out["text"]) if cancel else out == {}
    assert live.running() is None and not left.exists() and live.take("codex", "next", "C1", "m2")
    assert '"why": "hung"' in place.kept()


def _quick_clock(monkeypatch):
    for name, s in {"AROUND_S": 0.5, "CODE_WAIT_S": 0.5, "GRACE_S": 0}.items():
        monkeypatch.setattr(H, name, s)
    monkeypatch.setattr(H.Live, "LOOK_S", 0.05)


def test_a_code_that_still_works_keeps_its_sign_in_running(place, tmp_path, monkeypatch):
    _quick_clock(monkeypatch)
    live = H.Live(_hang(tmp_path, CODE_LINE.replace("+ 0.2", "+ 30") + "time.sleep(2.5)\n"
                        "print(json.dumps({'status': 'ok', 'text': 'made-up'}))\n"))
    live.take("codex", "made-up", "C1", "m1")
    assert live.run("made-up", lambda line: None) == {"status": "ok", "text": "made-up"}


def test_a_code_that_comes_after_cancel_goes_on_no_card(place, tmp_path):
    live = H.Live(_hang(tmp_path, "sys.stdin.read()\n" + CODE_LINE.replace("+ 0.2", "+ 30")))
    live.take("codex", "made-up", "C1", "m1")
    seen, out = [], {}
    t = threading.Thread(target=lambda: out.update(live.run("made-up", seen.append)))
    t.start()
    while live._proc is None:
        time.sleep(0.01)
    assert live.cancel("made-up")
    t.join(30)
    assert seen == [] and out["why"] == "cancelled" and live.running() is None


def test_a_code_whose_time_is_up_is_not_shown():
    live = H.Live()
    live.take("codex", "n", "C1", "m1")
    live._now.update(n=1, of=1, link="l", code="c", until=time.time() + 5)
    assert live.shown()["code"] == "c"
    live._now["until"] = time.time() - 1
    assert live.shown() == {}


@pytest.mark.parametrize("mark,left", [(False, {}), (True, {"codex": True})])
def test_a_finished_sign_in_takes_away_the_record_that_codex_is_not_used_here(place, mark, left):
    import model_routing as mr
    mr.mark_set_up("codex", mark)
    place.how(codes=["not-a-code"])
    _run(place)
    assert mr.set_up_marks() == {"codex": mark}                             # one that fails changes nothing
    for p in place.prog.glob("run-*"):
        p.unlink()
    place.how()
    assert _run(place)[0]["status"] == "ok" and mr.set_up_marks() == left


# ── (e) the login before stays until the new one is whole ────────────

@pytest.mark.parametrize("how", [
    {"fail": "device auth timed out after 15 minutes"}, {"fail": "made-up trouble pat@example.test"},
    {"logins": ["not json"]}, {"logins": [{"tokens": {"id_token": "x"}}]}, {"flood": True},
    {"logins": [{"tokens": {"id_token": "a.b.c", "access_token": "x", "refresh_token": "y"}}]}])
def test_a_sign_in_that_fails_leaves_the_login_as_it_was(place, how):
    place.how(**how)
    out, _ = _run(place)
    assert out["status"] == "ended" and place.login(A) == fake.login("pat")
    assert H.signed_in_at(None, "codex", A) is None
    assert "example.test" not in json.dumps(out) + place.kept()
    assert os.listdir(place.homes[A]) == ["auth.json"]


def test_a_login_that_codex_does_not_take_replaces_nothing(place):
    place.how(refuses="made-up-access-pat-2")
    out, _ = _run(place)
    assert out["status"] == "ended" and out["saved"] == 0 and "did not finish" in out["text"]
    assert place.login(A) == fake.login("pat")
    assert H.signed_in_at(None, "codex", A) is None             # so the status light stays as it is


def test_a_saved_login_that_the_account_does_not_take_is_not_noted_as_signed_in(place, monkeypatch):
    monkeypatch.setattr(cl, "says_signed_in", lambda a: False)
    out, _ = _run(place)
    assert out["status"] == "ended" and "does not take it" in out["text"] and "at the computer" in out["text"]
    assert H.signed_in_at(None, "codex", A) is None


# ── (f) another account ──────────────────────────────────────────────

def test_another_account_than_before_is_said_without_its_name(place):
    place.how(logins=[fake.login("sam", 2)])
    out, _ = _run(place)
    assert out["status"] == "ok" and "different OpenAI account" in out["text"] and "sam" not in out["text"]


# ── the Settings page ────────────────────────────────────────────────

def _models(monkeypatch, here, works="codex"):
    import model_routing as mr
    monkeypatch.setattr(mr, "set_up", lambda *a, **k: list(here))
    monkeypatch.setattr(mr, "watched", lambda *a, **k: list(here))
    monkeypatch.setattr(mr, "hosted_default", lambda *a: works)
    import claude_login
    monkeypatch.setattr(claude_login, "state", lambda account: (True, None))
    monkeypatch.setattr(claude_login, "owner_used", lambda: False)
    return H.SignInSettings()


def test_settings_shows_each_ai_set_up_who_works_and_the_button(place, monkeypatch):
    rows = _models(monkeypatch, ["claude", "codex"]).get()["models"]
    assert [(r["name"], r["works"], r["ok"]) for r in rows] == [("Claude", False, True), ("Codex", True, False)]
    assert rows[1]["action"] == {"label": "Sign in again", "say": "connect Codex"}
    place.said[A] = cl.SIGNED_IN
    [_, codex] = _models(monkeypatch, ["claude", "codex"]).get()["models"]
    assert codex["ok"] and "action" not in codex


def _agy(monkeypatch, *replies):
    """The Antigravity row after runs that end with `replies`: a reply, an
    error, or None for a run that ended with nothing."""
    from types import SimpleNamespace

    from preprocessor import antigravity_turn as agy
    for said in replies:
        answer = {"status": "SUCCESS", "response": said} if said == "made-up reply" else {"status": "ERROR", "error": said}
        out = SimpleNamespace(stdout=json.dumps({"event": "result", "result": answer}), stderr="", returncode=0)
        agy.run_turn("made-up", run_id="r", probe=True, runner=lambda *a, **k: out, prepare=lambda *a: True,
                     cleanup=lambda *a: None)
    return _models(monkeypatch, ["claude", "codex", "antigravity"]).get()["models"][2]


def test_antigravity_says_that_nothing_is_known_before_its_first_run(place, monkeypatch):
    row = _agy(monkeypatch)
    assert row["name"] == "Antigravity" and row["ok"] is None and row["words"].startswith("Not known yet")
    assert "action" not in row and "step" not in row


def test_antigravity_that_answered_is_signed_in(place, monkeypatch):
    row = _agy(monkeypatch, "Authentication required", "made-up reply")
    assert (row["ok"], row["words"]) == (True, "Signed in.")
    assert _agy(monkeypatch, "resource_exhausted: quota")["ok"] is True      # a limit says nothing of the sign-in


def test_antigravity_turned_away_names_the_step(place, monkeypatch):
    row = _agy(monkeypatch, "made-up reply", "Authentication required for pat@example.test")
    assert row["ok"] is False and row["step"].endswith(" agy")
    # What it said last, not what is true now: a sign-in in between does not show before the next answer.
    assert "last answer said it was signed out" in row["words"] and "changes after its next answer" in row["words"]
    assert "example.test" not in place.kept() + json.dumps(row)


@pytest.mark.parametrize("doc", ['{"sign_in": "made-up word"}', '{"sign_in": ["signed in"]}', '{"sign_in": null}', "[]", "x"])
def test_a_record_with_an_unknown_word_says_nothing_of_the_sign_in(monkeypatch, doc):
    import antigravity_login as al
    monkeypatch.setattr(H._owner_trust, "read_owner_file", lambda path, *a, **k: doc)
    assert al.state() == al.UNKNOWN and H._antigravity_row()["ok"] is None


def test_an_ai_with_no_sign_in_check_never_shows_anothers_state(place, monkeypatch):
    monkeypatch.delitem(H._ROWS, "antigravity")
    row = _models(monkeypatch, ["claude", "codex", "antigravity"]).get()["models"][2]
    assert row["ok"] is None and "action" not in row and "step" not in row


def test_with_claude_alone_settings_says_nothing_about_codex(place, monkeypatch):
    out = _models(monkeypatch, ["claude"], "claude").get()
    assert [r["model"] for r in out["models"]] == ["claude"] and "odex" not in json.dumps(out)


@pytest.mark.parametrize("kind,step", [
    ("linux", "cd / && sudo -u ea-bot env HOME="), ("docker", "docker compose run --rm agent claude auth login"),
    ("darwin", f"bash {REPO}/scripts/install/ea-bot-token.sh")])
def test_claude_signed_out_names_the_computers_step(place, monkeypatch, kind, step):
    """Where the chat cannot sign Claude in (a Mac, or no program found), the
    row names the step of this kind of install."""
    import claude_login
    page = _models(monkeypatch, ["claude"], "claude")
    monkeypatch.setattr(claude_login, "state", lambda account: (False, None))
    monkeypatch.setattr(claude_login, "program", lambda account: "/usr/bin/claude" if kind == "darwin" else "")
    monkeypatch.setattr(sys, "platform", "darwin" if kind == "darwin" else "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    if kind == "docker":
        monkeypatch.setenv("EA_CONTAINER", "docker")
    [row] = page.get()["models"]
    assert row["ok"] is False and row["step"].startswith(step) and "action" not in row


def test_where_the_chat_has_no_sign_in_settings_names_the_step(place, monkeypatch):
    page = _models(monkeypatch, ["codex"])
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    [row] = page.get()["models"]
    assert "action" not in row and row["step"].endswith("login --device-auth")


@pytest.mark.parametrize("ai", ["codex", "claude"])
def test_settings_tells_of_a_mail_sorting_sign_in_that_this_container_does_not_see(place, monkeypatch, ai):
    """No card can make that one, so the row has the command and no button,
    and the card for the assistant stays as it is."""
    import claude_login
    page = _models(monkeypatch, [ai], ai)
    monkeypatch.setenv("EA_CONTAINER", "docker")
    login = {"codex": cl, "claude": claude_login}[ai]
    monkeypatch.setattr(cl, "owner_used", lambda: False)
    place.said[A] = cl.SIGNED_IN

    def assistant(ok):
        place.said[A] = {True: cl.SIGNED_IN, False: cl.SIGNED_OUT, None: cl.UNKNOWN}[ok]
        monkeypatch.setattr(claude_login, "state", lambda account: (ok, None))
        page.forget()
        return page.get()["models"][0]
    assert assistant(True)["ok"] is True, "no refused run"
    before = H.plan(ai)
    monkeypatch.setattr(login, "owner_turned_away", lambda: True)
    for state in (True, None):
        row = assistant(state)
        assert row["ok"] is False and row["words"].startswith("Signed out for sorting your mail.")
        assert row["step"].startswith("docker compose run --rm owner ") and "action" not in row
    assert "owner" not in assistant(False).get("step", ""), "the assistant's own sign-in comes first"
    assistant(True)
    assert H.plan(ai) == before


@pytest.mark.parametrize("card", [True, False])
def test_settings_keeps_the_assistants_warning_beside_the_mail_sorting_one(place, monkeypatch, card):
    import claude_login
    page = _models(monkeypatch, ["claude"], "claude")
    monkeypatch.setenv("EA_CONTAINER", "docker")
    ends = datetime.now().replace(microsecond=0) + timedelta(days=2)
    monkeypatch.setattr(claude_login, "state", lambda account: (True, ends.timestamp()))
    monkeypatch.setattr(claude_login, "owner_used", lambda: False)
    monkeypatch.setattr(claude_login, "owner_turned_away", lambda: True)
    monkeypatch.setattr(H, "available", lambda *a, **k: (card, ""))
    [row] = page.get()["models"]
    assert row["ok"] is False and f"ends about {ends.day} {ends:%B}" in row["words"]
    assert "Signed out for sorting your mail." in row["words"]
    assert row["step"] == "docker compose run --rm owner claude auth login"
    assert (row.get("action") or {}).get("label") == ("Sign in again" if card else None)
    assert ("the button renews that one" in row["words"]) == card


def test_no_settings_page_starts_a_sign_in(place):
    for page in (H.LiveSettings(H.Live()), H.SignInSettings()):
        with pytest.raises(ValueError):
            page.save({"start": True})
    assert H.LiveSettings(H.Live()).get() == {"signin": None} and place.runs() == []


def test_the_words_on_the_card_are_plain(place):
    from plain_words import JARGON
    p = H.PROVIDERS["codex"]
    texts = [H.done_text(p, [w]) for w in ("saved", "same", "changed", "key", "unread")] + [p.help]
    texts += [H._ended_text(p, w) for w in ("cancelled", "expired", "off", "link", "code", "silent", "failed", "busy",
                                             "unreached")]
    for accounts, broken in (([A], True), ([A], False), ([O], True), ([A, O], True)):
        texts += H._card_lines(p, accounts, broken, with_key=True)
    for text in texts:
        assert not JARGON.search(text) and "—" not in text, text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
