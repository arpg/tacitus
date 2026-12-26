#!/usr/bin/env python3
"""hosted_signin.py: signing in to Codex again from the chat.

A made-up codex (fake_codex_signin.py) prints a link and a code and waits;
no real program, account or network is used. The tests hold: the tap's
one-time token starts it and nothing else does; only the provider's exact
link and a code of its form reach the card; the program must be one that
the assistant's account cannot change; the working login stays until the
new one is whole; it is written as the account it is for, through no link;
one sign-in at a time, ended with its program by Cancel, the clock and a
bot that stopped; no code, login or address in a file or a log.
"""
from __future__ import annotations

import fnmatch
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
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
    monkeypatch.setattr(codex_cli, "resident_program", lambda: str(exe))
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
                                  "sign in to codex again"])
def test_the_command(text):
    assert H.parse_command(text) == "codex"
    assert H.parse_command(H.words("codex")) == "codex"


@pytest.mark.parametrize("text", ["", "connect Outlook", "connect Claude", "why is Codex signed out?",
                                  "connect Codex and then send the mail", "please connect Codex"])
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

def test_a_program_that_another_account_can_change_shows_no_code(place, monkeypatch):
    exe = place.prog / "codex"
    assert H.trusted_program("codex") == str(exe)
    for path in (exe, place.prog, place.prog / "node"):
        was = stat.S_IMODE(path.stat().st_mode)
        path.chmod(was | stat.S_IWOTH)
        assert H.trusted_program("codex") == "", path
        path.chmod(was)
    (place.prog / "node").unlink()
    monkeypatch.setattr(H, "_search_path", lambda _exe: str(place.prog))
    assert H.trusted_program("codex") == ""                     # no node that is known to be ours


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
    assert H.read_code(p, f"Open {p.link}\n") is None
    assert H.read_code(p, f"Open {p.link}\n\nABCD-EFGH") is None            # the line is not whole yet
    assert H.read_code(p, f"Open {p.link}\n\nABCD-EFGH\n") == "ABCD-EFGH"
    with pytest.raises(H._Ended):
        H.read_code(p, f"{p.link}\nor https://example.test/x\nABCD-EFGH\n")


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
    import sentinel
    monkeypatch.setattr(sentinel, "_claude_login", lambda: (True, "made-up"))
    return H.SignInSettings()


def test_settings_shows_each_ai_set_up_who_works_and_the_button(place, monkeypatch):
    rows = _models(monkeypatch, ["claude", "codex"]).get()["models"]
    assert [(r["name"], r["works"], r["ok"]) for r in rows] == [("Claude", False, True), ("Codex", True, False)]
    assert rows[1]["action"] == {"label": "Sign in again", "say": "connect Codex"}
    place.said[A] = cl.SIGNED_IN
    [_, codex] = _models(monkeypatch, ["claude", "codex"]).get()["models"]
    assert codex["ok"] and "action" not in codex


def test_an_ai_with_no_sign_in_check_never_shows_anothers_state(place, monkeypatch):
    rows = _models(monkeypatch, ["claude", "codex", "antigravity"]).get()["models"]
    assert rows[0]["ok"] is True and rows[2]["name"] == "Antigravity"
    assert rows[2]["ok"] is None and "action" not in rows[2] and "step" not in rows[2]


def test_with_claude_alone_settings_says_nothing_about_codex(place, monkeypatch):
    out = _models(monkeypatch, ["claude"], "claude").get()
    assert [r["model"] for r in out["models"]] == ["claude"] and "odex" not in json.dumps(out)


def test_claude_signed_out_names_the_computers_step(place, monkeypatch):
    import sentinel
    page = _models(monkeypatch, ["claude"], "claude")
    monkeypatch.setattr(sentinel, "_claude_login", lambda: (False, "made-up"))
    [row] = page.get()["models"]
    assert row["ok"] is False and row["step"] == sentinel.LOGIN_FIX and "action" not in row


def test_where_the_chat_has_no_sign_in_settings_names_the_step(place, monkeypatch):
    page = _models(monkeypatch, ["codex"])
    monkeypatch.setattr(H, "trusted_program", lambda key: "")
    [row] = page.get()["models"]
    assert "action" not in row and row["step"].endswith("login --device-auth")


def test_no_settings_page_starts_a_sign_in(place):
    for page in (H.LiveSettings(H.Live()), H.SignInSettings()):
        with pytest.raises(ValueError):
            page.save({"start": True})
    assert H.LiveSettings(H.Live()).get() == {"signin": None} and place.runs() == []


def test_the_words_on_the_card_are_plain(place):
    from plain_words import JARGON
    p = H.PROVIDERS["codex"]
    texts = [H.done_text(p, True), p.help]
    texts += [H._ended_text(p, w) for w in ("cancelled", "expired", "off", "link", "code", "silent", "failed")]
    for accounts, broken in (([A], True), ([A], False), ([O], True), ([A, O], True)):
        texts += H._card_lines(p, accounts, broken)
    for text in texts:
        assert not JARGON.search(text) and "—" not in text, text


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
