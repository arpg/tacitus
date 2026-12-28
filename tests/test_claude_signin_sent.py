"""A sign-in of Claude Code from the chat that is cut short after its code was
sent: the card says what is there, and no program stays behind
(claude_signin_world.py)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

# The world first: it sets a scratch EA_DIR and the path to preprocessor/.
from claude_signin_world import (  # noqa: E402, F401  (place is a fixture)
    A, ENDS, OLD, _bot, _card, _gone, _run, _spawn, place)
import claude_login as C  # noqa: E402
import fake_claude_signin as fake  # noqa: E402
import hosted_signin as H  # noqa: E402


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


def test_the_card_stays_while_a_code_is_checked(place):
    """The link's time is over by then, and the code is still at work."""
    live = H.Live(lambda: None)
    live._now = {"provider": "claude", "channel": "C1", "id": "m1", "nonce": "n", "n": 1, "of": 1, "link": fake.LINK,
                 "ask": "", "again": False, "until": time.time() - 1, "sent": True}
    assert live.shown()["paste"]
    live._now["sent"] = False
    assert live.shown() == {}


def test_a_program_that_hangs_on_the_code_is_ended(place, monkeypatch):
    monkeypatch.setattr(H, "CODE_WAIT_S", 1.5)
    place.how(hang=True)
    out, _ = _run()
    assert out["why"] == "sent" and _gone(place.notes()[0]["pid"])      # nothing here tells whether it finished
    (place.homes[A] / ".claude" / "login.json").write_text(json.dumps({**OLD, "ends": ENDS}))
    out, _ = _run()
    assert out["status"] == "ended" and out["why"] == "unreached" and place.login(A)["n"] == 1

if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
