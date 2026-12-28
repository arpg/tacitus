"""Claude Code's own sign-in from the chat: a token that is kept in the
account's settings, and what Settings says (preprocessor/claude_login.py;
preprocessor/hosted_signin.py SignInSettings). The scratch install is
claude_signin_world.py."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402

# The world first: it sets a scratch EA_DIR and the path to preprocessor/.
from claude_signin_world import (  # noqa: E402, F401  (place is a fixture)
    A, O, OLD, TOKEN, _lost, _run, place)
import claude_login as C  # noqa: E402
import hosted_signin as H  # noqa: E402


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
    assert "Claude cannot sort your mail on a Mac" in got["words"] and got["step"] == C.SORTING_STEP
    assert "Codex" not in got["words"] and "pick Codex below" in row("claude", "codex", out=(O,))["words"]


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
