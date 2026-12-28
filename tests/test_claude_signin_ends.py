"""An attempt to sign Claude Code in from the chat that ends before its code
was sent, or that is refused: it leaves the login, the settings and the
token as they were, and no program behind (claude_signin_world.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

# The world first: it sets a scratch EA_DIR and the path to preprocessor/.
from claude_signin_world import (  # noqa: E402, F401  (place is a fixture)
    A, OLD, _bot, _card, _gone, _run, _spawn, place)
import claude_login as C  # noqa: E402
import fake_claude_signin as fake  # noqa: E402
import hosted_signin as H  # noqa: E402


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


def test_the_clock_ends_it(place, monkeypatch):
    monkeypatch.setattr(H, "CODE_TTL_S", 0.5)
    out, lines = _run(codes=())
    assert len(lines) == 1 and out["why"] == "expired" and "time for this sign-in is up" in out["text"]
    assert _gone(place.notes()[0]["pid"])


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

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
