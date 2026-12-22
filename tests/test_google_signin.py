#!/usr/bin/env python3
"""Tests for google_signin.py, the Google sign-in a user does from the chat.

A user with no terminal connects a Google account with a link the bot
posts and the address their browser lands on, pasted back. These tests
hold the owner side to that: the link carries PKCE and the account, its
verifier waits owner-private, a pasted address is found in whatever the
chat wraps it in, and finishing says what to do next in every way it can
end. No network: the token trade and the Drive check are stubbed.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-signin-")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

import pytest  # noqa: E402

import google_signin as G  # noqa: E402

CLIENT = {"installed": {"client_id": "123-test.apps.googleusercontent.com",
                        "client_secret": "public-test-secret",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["http://localhost"]}}


@pytest.fixture
def signin(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(G, "_client_config", lambda: CLIENT)
    monkeypatch.setattr(G, "_client_source", lambda: "file")
    saved = {}
    monkeypatch.setitem(G.SERVICES["drive"], "save", lambda acct, creds: saved.setdefault(acct, creds))
    monkeypatch.setitem(G.SERVICES["drive"], "check", lambda creds: ("you@gmail.com", ""))
    return {"dir": priv / "google-signin", "saved": saved}


class FakeFlow:
    """What finish() needs of a Flow: fetch_token and credentials."""
    seen = {}

    def __init__(self, token=None, error=None):
        self.token, self.error = token, error
        self.credentials = object()

    def fetch_token(self, code):
        FakeFlow.seen["code"] = code
        if self.error:
            raise self.error
        return self.token


def _fake_flow(monkeypatch, token=None, error=None):
    def make(scopes, **kwargs):
        FakeFlow.seen.update(kwargs)
        return FakeFlow(token, error)
    monkeypatch.setattr(G, "_flow", make)


def _redirect(state, code="4/0AbCdEf", extra=""):
    return f"http://localhost:8400/?state={state}&code={code}&scope=https://www.googleapis.com/auth/drive.readonly{extra}"


def test_start_makes_a_pkce_link_and_keeps_the_verifier_owner_private(signin):
    out = G.start("You@Gmail.com")
    q = parse_qs(urlsplit(out["url"]).query)
    assert out["account"] == "you@gmail.com" and out["own_client"] is True
    assert q["login_hint"] == ["you@gmail.com"] and q["state"] == [out["state"]]
    assert q["code_challenge_method"] == ["S256"] and q["code_challenge"]
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["redirect_uri"] == ["http://localhost:8400"]
    assert q["scope"] == ["https://www.googleapis.com/auth/drive.readonly"]
    path = signin["dir"] / f"{out['state']}.json"
    record = json.loads(path.read_text())
    assert record["account"] == "you@gmail.com" and len(record["verifier"]) >= 43
    assert path.stat().st_mode & 0o077 == 0 and signin["dir"].stat().st_mode & 0o077 == 0
    text = G.link_text(out)
    assert out["url"] in text and "Why:" in text and "paste it here" in text
    assert "Advanced" in text and "—" not in text


def test_a_bad_account_or_service_is_refused(signin):
    with pytest.raises(G.SigninError):
        G.start("not-an-address")
    with pytest.raises(G.SigninError):
        G.start("you@gmail.com", service="photos")


@pytest.mark.parametrize("text,account", [
    ("connect Google Drive you@gmail.com", "you@gmail.com"),
    ("Connect my google drive for you@gmail.com.", "you@gmail.com"),
    ("connect drive <you@gmail.com>", "you@gmail.com"),
    ("connect google drive", ""),
])
def test_the_connect_command(text, account):
    assert G.parse_command(text) == account


@pytest.mark.parametrize("text", ["connect the dots", "please connect google drive later today",
                                  "disconnect google drive you@gmail.com"])
def test_other_words_are_not_the_command(text):
    assert G.parse_command(text) is None


@pytest.mark.parametrize("wrap", [
    "{u}", "here it is: {u}", "<{u}>", "<{u}|localhost>", "{u}\nthanks",
    "{amp}",
])
def test_a_pasted_address_is_found_in_what_the_chat_wraps_it_in(wrap):
    state = "S" * 32
    u = _redirect(state)
    text = wrap.format(u=u, amp=u.replace("&", "&amp;"))
    assert G.find_redirect(text) == (state, "4/0AbCdEf", "")
    assert G.is_redirect(text)
    assert G.find_redirect(u.replace("localhost:8400", "127.0.0.1:8400"))[0] == state


def test_ordinary_text_and_links_are_not_a_sign_in():
    assert not G.is_redirect("see https://docs.google.com/document/d/abc/edit?state=x")
    assert not G.is_redirect("http://localhost:8400/ with no query")
    assert not G.is_redirect("meeting at 10")


def test_finish_trades_the_code_with_the_stored_verifier_and_saves_the_token(signin, monkeypatch):
    out = G.start("you@gmail.com")
    record = json.loads((signin["dir"] / f"{out['state']}.json").read_text())
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    res = G.finish("pasted: " + _redirect(out["state"]))
    assert res["status"] == "ok" and res["account"] == "you@gmail.com"
    assert FakeFlow.seen["code_verifier"] == record["verifier"]
    assert FakeFlow.seen["state"] == out["state"] and FakeFlow.seen["code"] == "4/0AbCdEf"
    assert "you@gmail.com" in signin["saved"]
    assert "connected" in res["text"] and "read only" in res["text"]
    assert not (signin["dir"] / f"{out['state']}.json").exists(), "a link is used once"
    again = G.finish(_redirect(out["state"]))
    assert again["status"] == "error" and "used already" in again["text"]


def test_a_sign_in_as_another_account_is_filed_under_that_account(signin, monkeypatch):
    monkeypatch.setitem(G.SERVICES["drive"], "check", lambda creds: ("other@gmail.com", ""))
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, token={"scope": " ".join(G.SERVICES["drive"]["scopes"])})
    res = G.finish(_redirect(out["state"]))
    assert res["account"] == "other@gmail.com" and "other@gmail.com" in signin["saved"]
    assert "not you@gmail.com" in res["text"]


def test_a_drive_api_that_is_off_saves_the_token_and_gives_the_enable_link(signin, monkeypatch):
    link = "https://console.developers.google.com/apis/api/drive.googleapis.com/overview?project=123"
    monkeypatch.setitem(G.SERVICES["drive"], "check", lambda creds: ("", link))
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "api_off" and link in res["text"] and "Enable" in res["text"]
    assert "you@gmail.com" in signin["saved"] and "do not need to sign in again" in res["text"]


def test_an_unticked_drive_box_is_named(signin, monkeypatch):
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, token={"scope": "openid"})
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "error" and "box ticked" in res["text"] and not signin["saved"]


def test_a_used_or_late_code_asks_for_a_new_link(signin, monkeypatch):
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, error=RuntimeError("(invalid_grant) Bad Request"))
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "error" and "only once" in res["text"]
    assert "connect Google Drive you@gmail.com" in res["text"]


def test_a_refusal_on_the_consent_screen(signin, monkeypatch):
    out = G.start("you@gmail.com")
    res = G.finish(f"http://localhost:8400/?error=access_denied&state={out['state']}")
    assert res["status"] == "error" and "did not allow" in res["text"]


def test_an_unknown_or_old_link_is_refused(signin, monkeypatch):
    unknown = G.finish(_redirect("Z" * 32))["text"]
    assert "did not come from a link I sent" in unknown and "Do not go on" in unknown
    out = G.start("you@gmail.com")
    path = signin["dir"] / f"{out['state']}.json"
    record = json.loads(path.read_text())
    record["created"] = time.time() - G.PENDING_TTL_S - 5
    path.write_text(json.dumps(record))
    assert "two days" in G.finish(_redirect(out["state"]))["text"]
    assert G.finish(_redirect("../../etc/passwd" + "x" * 20))["status"] == "error"


def test_six_pastes_at_once_trade_the_code_once(signin, monkeypatch):
    """A double paste, or the app sending one message twice: each paste
    claims the link by renaming its record before any trade, so one
    finishes and the others hear it was used, with one token request."""
    import threading
    out = G.start("you@gmail.com")
    trades, lock = [], threading.Lock()

    class SlowFlow(FakeFlow):
        def fetch_token(self, code):
            with lock:
                trades.append(code)
            time.sleep(0.05)
            return {"scope": G.SERVICES["drive"]["scopes"]}
    monkeypatch.setattr(G, "_flow", lambda scopes, **kw: SlowFlow())
    gate, results = threading.Barrier(6), []

    def paste():
        gate.wait()
        res = G.finish(_redirect(out["state"]))
        with lock:
            results.append(res)
    threads = [threading.Thread(target=paste) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(trades) == 1, trades
    assert sorted(r["status"] for r in results) == ["error"] * 5 + ["ok"]
    assert all("used already" in r["text"] for r in results if r["status"] == "error")
    # The record keeps the done mark only: no verifier stays behind.
    assert set(json.loads((signin["dir"] / f"{out['state']}.used").read_text())) == {"state", "used"}
    assert not (signin["dir"] / f"{out['state']}.json").exists()


def test_a_failed_trade_uses_the_link_up_too(signin, monkeypatch):
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, error=RuntimeError("(invalid_grant) Bad Request"))
    assert "only once" in G.finish(_redirect(out["state"]))["text"]
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    again = G.finish(_redirect(out["state"]))
    assert again["status"] == "error" and "used already" in again["text"]
    assert set(json.loads((signin["dir"] / f"{out['state']}.used").read_text())) == {"state", "used"}


def test_a_claim_whose_mark_cannot_be_written_leaves_no_verifier(signin, monkeypatch):
    """The claim replaces the record with a verifier-free mark; when that
    write fails, the file goes, and the paste goes on with the record it
    read."""
    out = G.start("you@gmail.com")
    real = G._owner_trust.write_owner_file

    def failing(path, data, **kw):
        if str(path).endswith(".used"):
            raise OSError("made-up full disk")
        return real(path, data, **kw)
    monkeypatch.setattr(G._owner_trust, "write_owner_file", failing)
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    assert G.finish(_redirect(out["state"]))["status"] == "ok"
    assert not (signin["dir"] / f"{out['state']}.used").exists()
    assert not (signin["dir"] / f"{out['state']}.json").exists()


def test_a_claim_cut_off_after_the_rename_keeps_its_verifier_an_hour_at_most(signin, monkeypatch):
    """A claim that died between the rename and the mark leaves the whole
    record under the done name; the next prune past USED_TTL_S takes it,
    and a fresh mark stays until then."""
    cut = G.start("you@gmail.com")
    os.rename(signin["dir"] / f"{cut['state']}.json", signin["dir"] / f"{cut['state']}.used")
    done = G.start("you@gmail.com")
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    G.finish(_redirect(done["state"]))
    G._prune()
    assert (signin["dir"] / f"{cut['state']}.used").exists()
    later = time.time() + G.USED_TTL_S + 60
    monkeypatch.setattr(G.time, "time", lambda: later)
    G._prune()
    assert not (signin["dir"] / f"{cut['state']}.used").exists()
    assert not (signin["dir"] / f"{done['state']}.used").exists()
    assert G.USED_TTL_S <= 3600 < G.PENDING_TTL_S


# ---------------------------------------------------------------------------
# The bot's side: the command, the pasted address, the staged request
# ---------------------------------------------------------------------------

BOT = HERE.parent / "ea-chat-bot.py"
import bot_source  # noqa: E402  (the bot's source, its parts included)


def _block(start: str, end: str) -> str:
    return bot_source.block(start, end)


class _Front:
    def __init__(self):
        self.posts = []

    def post(self, channel=None, thread_ts=None, text=""):
        self.posts.append((channel, thread_ts, text))


@pytest.fixture
def bot(signin, monkeypatch):
    import re as _re
    import threading
    front = _Front()
    reactions = []
    ns = {"re": _re, "FRONTEND": front, "_active_lock": threading.Lock(),
          "_active_threads": set(),
          "_swap_reaction": lambda ch, ts, old, new: reactions.append(new),
          "log": type("L", (), {"warning": staticmethod(lambda *a: None),
                                "info": staticmethod(lambda *a: None),
                                "error": staticmethod(lambda *a: None)})}
    exec(_block("def _google_signin_mod", "def _is_bot_command"), ns)
    exec(_block("def _post_google_signin_link", "# ── Outlook signs in again from the chat"), ns)
    ns["_google_signin_mod"] = lambda: G
    return {"ns": ns, "posts": front.posts, "reactions": reactions}


def test_the_connect_command_posts_the_link_and_no_model_runs(bot):
    ns = bot["ns"]
    assert ns["_handle_google_signin"]("stream:1", "t1", "m1", "connect Google Drive you@gmail.com")
    [(ch, ts, text)] = bot["posts"]
    assert (ch, ts) == ("stream:1", "t1") and "accounts.google.com" in text and "Why:" in text
    assert bot["reactions"] == ["white_check_mark"]


def test_the_command_without_an_account_asks_which(bot):
    assert bot["ns"]["_handle_google_signin"]("c", "t", "m", "connect google drive")
    assert "Which Google account" in bot["posts"][0][2]


def test_a_pasted_address_finishes_the_sign_in_in_the_bot(bot, monkeypatch):
    out = G.start("you@gmail.com")
    _fake_flow(monkeypatch, token={"scope": G.SERVICES["drive"]["scopes"]})
    assert bot["ns"]["_handle_google_signin"]("c", "t", "m", "here: " + _redirect(out["state"]))
    assert "connected for you@gmail.com" in bot["posts"][-1][2]
    assert bot["reactions"][-1] == "white_check_mark"


def test_other_messages_pass_through_to_the_ea(bot):
    assert not bot["ns"]["_handle_google_signin"]("c", "t", "m", "what is on my calendar?")
    assert not bot["posts"]


def test_the_staged_request_posts_the_link_where_it_was_asked(bot):
    bot["ns"]["_google_signin_action"]("c", "t", {"account": "you@gmail.com", "service": "drive"})
    assert "Connect Google Drive for you@gmail.com" in bot["posts"][0][2]
    bot["ns"]["_google_signin_action"]("c", "t", {})
    assert "without an account" in bot["posts"][1][2]


def test_the_bot_wires_the_sign_in_before_the_ea_and_keeps_the_code_out_of_its_log():
    src = bot_source.text()
    assert '("google_signin", "pending-google-signin.json")' in src
    assert "+ PUBLISH_ACTION_FILES + GOOGLE_SIGNIN_ACTION_FILES + BROWSER_ACTION_FILES)" in src
    cmd = _block("def _handle_bot_command", "    # \"adopt session <uuid>")
    assert "_handle_google_signin(channel, thread_ts, msg_ts, user_msg)" in cmd
    assert "shown = _signin_addresses.redact(user_msg)[:80]" in src
    assert "_is_google_signin_text(text)" in _block("def _is_bot_command", "# How long")


def test_the_log_redaction_matches_every_address_the_sign_in_accepts():
    import signin_addresses as A
    src = BOT.read_text()
    line = src[src.index("shown = "):].split("\n", 1)[0]
    assert line.strip() == "shown = _signin_addresses.redact(user_msg)[:80]"
    plain = _redirect("S" * 32)
    for text in (plain, "<" + plain.replace("localhost", "127.0.0.1") + ">", plain.split("://", 1)[1],
                 plain.replace("?", "&#63;"), plain.replace("&", "&amp;"),
                 plain.replace("localhost", "&#108;ocalhost").replace("?", "&#x3f;")):
        assert G.is_redirect(A._normal(text)) and "4/0AbCdEf" not in A.redact(text)
        assert A.LEFT_OUT in A.redact(text)
    assert A.redact("see https://docs.google.com/x?code=1") == "see https://docs.google.com/x?code=1"


# ---------------------------------------------------------------------------
# Google Calendar and Gmail from the chat (issue 602)
# ---------------------------------------------------------------------------

import google_calendar_client as GC  # noqa: E402
import gmail_client as GM  # noqa: E402

CAL = "https://www.googleapis.com/auth/calendar"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def _creds(scopes):
    from google.oauth2.credentials import Credentials
    return Credentials("made-up-access", refresh_token="made-up-refresh",
                       token_uri="https://oauth2.googleapis.com/token",
                       client_id="123-test.apps.googleusercontent.com",
                       client_secret="public-test-secret", scopes=list(scopes))


def _flow_with(monkeypatch, granted, creds_scopes):
    """A token trade Google answers with `granted`, its credentials holding
    `creds_scopes` (oauthlib's: the scopes asked)."""
    asked = {}

    class Flow(FakeFlow):
        def __init__(self):
            super().__init__(token={"scope": " ".join(granted)})
            self.credentials = _creds(creds_scopes)

    def make(scopes, **kwargs):
        asked["scopes"] = list(scopes)
        return Flow()
    monkeypatch.setattr(G, "_flow", make)
    return asked


def _scope_of(url: str) -> list[str]:
    return parse_qs(urlsplit(url).query)["scope"][0].split()


def test_each_service_asks_for_what_its_client_asks_for_today():
    assert G.SERVICES["drive"]["scopes"] == __import__("drive_client").SCOPES
    assert G.SERVICES["calendar"]["scopes"] == GC.SCOPES
    assert G.SERVICES["gmail"]["scopes"] == GM.SCOPES
    assert [s for s, _k, _w in G.SERVICES["gmail"]["optional"]] == [GM.LABEL_SCOPE]
    assert not G.SERVICES["calendar"].get("optional") and not G.SERVICES["drive"].get("optional")


@pytest.mark.parametrize("text,found", [
    ("connect Google Calendar you@gmail.com", ("calendar", "you@gmail.com")),
    ("Connect my google calendar for <you@gmail.com>.", ("calendar", "you@gmail.com")),
    ("connect Gmail you@gmail.com", ("gmail", "you@gmail.com")),
    ("connect my google mail", ("gmail", "")),
    ("connect Google Drive you@gmail.com", ("drive", "you@gmail.com")),
    ("connect google calendar", ("calendar", "")),
])
def test_the_connect_command_names_its_service(text, found):
    assert G.parse_connect(text) == found
    assert G.parse_command(text) == found[1]


@pytest.mark.parametrize("text", ["connect my calendar", "connect calendar you@gmail.com",
                                  "connect the gmail inbox later", "disconnect gmail you@gmail.com"])
def test_a_calendar_without_google_and_other_words_are_not_the_command(text):
    assert G.parse_connect(text) is None


def test_a_calendar_link_carries_the_calendar_scope_alone(signin):
    out = G.start("you@gmail.com", "calendar")
    assert _scope_of(out["url"]) == [CAL] and out["scopes"] == [CAL]
    record = json.loads((signin["dir"] / f"{out['state']}.json").read_text())
    assert record["service"] == "calendar" and record["scopes"] == [CAL]
    text = G.link_text(out)
    assert "Connect Google Calendar for you@gmail.com" in text and "without your button" in text


def test_a_first_gmail_link_never_asks_for_label_changes(signin):
    out = G.start("you@gmail.com", "gmail")
    assert _scope_of(out["url"]) == GM.SCOPES and MODIFY not in out["url"]
    assert "labels" not in G.link_text(out)


def test_a_gmail_token_that_allows_label_changes_asks_for_them_again(signin, monkeypatch):
    monkeypatch.setattr(GM, "has_label_scope", lambda acct: acct == "you@gmail.com")
    out = G.start("you@gmail.com", "gmail")
    assert _scope_of(out["url"]) == GM.SCOPES + [MODIFY]
    assert GM.labels_why() in G.link_text(out)
    assert _scope_of(G.start("other@gmail.com", "gmail")["url"]) == GM.SCOPES


def test_a_finished_calendar_sign_in_writes_the_file_the_calendar_client_reads(signin, monkeypatch):
    monkeypatch.setitem(G.SERVICES["calendar"], "save", G._save_calendar)
    monkeypatch.setitem(G.SERVICES["calendar"], "check", lambda creds: ("you@gmail.com", ""))
    out = G.start("you@gmail.com", "calendar")
    asked = _flow_with(monkeypatch, [CAL], [CAL])
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "ok" and asked["scopes"] == [CAL]
    assert "Google Calendar is connected for you@gmail.com." in res["text"]
    loaded = GC._load_token(GC._token_path("you@gmail.com"))
    assert loaded.refresh_token == "made-up-refresh" and loaded.scopes == GC.SCOPES


def test_a_finished_gmail_sign_in_writes_the_file_the_gmail_client_reads(signin, monkeypatch):
    monkeypatch.setitem(G.SERVICES["gmail"], "save", G._save_gmail)
    monkeypatch.setitem(G.SERVICES["gmail"], "check", lambda creds: ("you@gmail.com", ""))
    out = G.start("you@gmail.com", "gmail")
    _flow_with(monkeypatch, GM.SCOPES, GM.SCOPES)
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "ok" and "Gmail is connected for you@gmail.com." in res["text"]
    loaded = GM._load_token(GM._token_path("you@gmail.com"))
    assert loaded.scopes == GM.SCOPES and GM.has_label_scope("you@gmail.com") is False


def test_label_changes_left_unticked_save_the_rest_and_say_so(signin, monkeypatch):
    monkeypatch.setattr(GM, "has_label_scope", lambda acct: True)
    monkeypatch.setitem(G.SERVICES["gmail"], "save", G._save_gmail)
    monkeypatch.setitem(G.SERVICES["gmail"], "check", lambda creds: ("you@gmail.com", ""))
    out = G.start("you@gmail.com", "gmail")
    asked = _flow_with(monkeypatch, GM.SCOPES, GM.SCOPES + [MODIFY])
    res = G.finish(_redirect(out["state"]))
    assert asked["scopes"] == GM.SCOPES + [MODIFY]
    assert res["status"] == "ok" and "left label changes off" in res["text"]
    saved = json.loads(GM._token_path("you@gmail.com").read_text())
    assert saved["scopes"] == GM.SCOPES


def test_a_gmail_sign_in_without_drafting_is_refused_and_saves_nothing(signin, monkeypatch):
    saved = {}
    monkeypatch.setitem(G.SERVICES["gmail"], "save", lambda acct, creds: saved.setdefault(acct, creds))
    out = G.start("you@gmail.com", "gmail")
    _flow_with(monkeypatch, [GM.SCOPES[0]], GM.SCOPES)
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "error" and "Leave each Gmail box ticked" in res["text"] and not saved
    assert "connect Gmail you@gmail.com" in res["text"]


def test_a_calendar_api_that_is_off_gives_its_enable_link(signin, monkeypatch):
    class Off(Exception):
        resp = type("R", (), {"status": 403})()
        content = (b'{"error": {"message": "Google Calendar API has not been used in project 123 '
                   b'before or it is disabled. Enable it by visiting https://console.developers.'
                   b'google.com/apis/api/calendar-json.googleapis.com/overview?project=123"}}')

    def boom():
        raise Off()
    assert G._named("calendar-json.googleapis.com", boom) == (
        "", "https://console.developers.google.com/apis/api/calendar-json.googleapis.com/overview?project=123")
    assert G._named("gmail.googleapis.com", lambda: "You@Gmail.com") == ("you@gmail.com", "")
    with pytest.raises(RuntimeError):
        G._named("gmail.googleapis.com", lambda: (_ for _ in ()).throw(RuntimeError("other")))


def test_a_record_cannot_widen_what_its_service_asks_for(signin):
    spec = G.SERVICES["gmail"]
    assert G._record_scopes({"scopes": GM.SCOPES + [MODIFY, CAL]}, spec) == GM.SCOPES + [MODIFY]
    assert G._record_scopes({"scopes": [MODIFY]}, spec) == GM.SCOPES
    assert G._record_scopes({}, G.SERVICES["drive"]) == G.SERVICES["drive"]["scopes"]


def test_the_bot_posts_a_calendar_or_gmail_link_for_its_command(bot):
    ns = bot["ns"]
    assert ns["_handle_google_signin"]("c", "t", "m", "connect Google Calendar you@gmail.com")
    assert "Connect Google Calendar for you@gmail.com" in bot["posts"][-1][2]
    assert _scope_of(bot["posts"][-1][2].split("sign in as you@gmail.com: ")[1].split()[0]) == [CAL]
    assert ns["_handle_google_signin"]("c", "t", "m", "connect gmail")
    assert "`connect Gmail you@gmail.com`" in bot["posts"][-1][2]
    ns["_google_signin_action"]("c", "t", {"account": "you@gmail.com", "service": "gmail"})
    assert "Connect Gmail for you@gmail.com" in bot["posts"][-1][2]


def test_the_status_light_connect_words_ask_the_bot_for_a_calendar_link(bot):
    import status_light
    assert status_light._unread_calendars([{"kind": "google", "since": 1.0, "last": 2.0,
                                            "reason": "sign-in"}])[0].action["say"] == \
        "connect Google Calendar"
    assert bot["ns"]["_handle_google_signin"]("c", "t", "m", "connect Google Calendar")
    assert "Which Google account" in bot["posts"][-1][2]


def _labels_offered(monkeypatch, offered=True):
    """Labels may be asked for, and the account has no Gmail token yet."""
    monkeypatch.setattr(G._published, "gmail_labels_offered", lambda secret_file: offered)
    monkeypatch.setattr(GM, "has_label_scope", lambda acct: None)


def test_the_connect_command_knows_with_labels_for_gmail_only():
    assert G.parse_connect("connect Gmail you@gmail.com with labels") == ("gmail", "you@gmail.com")
    assert G.wants_labels("connect Gmail you@gmail.com with labels")
    assert G.wants_labels("connect gmail you@gmail.com and label changes.")
    assert not G.wants_labels("connect Gmail you@gmail.com")
    assert not G.wants_labels("connect Gmail with you@gmail.com")
    assert not G.wants_labels("connect Google Drive you@gmail.com with labels")
    assert G.parse_connect("connect Google Drive you@gmail.com with labels") == ("drive", "you@gmail.com")


def test_a_first_gmail_link_with_labels_asks_for_them_on_the_persons_word(signin, monkeypatch):
    _labels_offered(monkeypatch)
    out = G.start("you@gmail.com", "gmail", labels=True)
    assert _scope_of(out["url"]) == GM.SCOPES + [MODIFY]
    assert GM.labels_why() in G.link_text(out)
    assert _scope_of(G.start("you@gmail.com", "gmail")["url"]) == GM.SCOPES  # a plain one never asks


def test_a_link_with_labels_is_refused_where_the_client_may_not_ask_for_them(signin, monkeypatch):
    _labels_offered(monkeypatch, offered=False)
    with pytest.raises(G.SigninError) as e:
        G.start("you@gmail.com", "gmail", labels=True)
    assert "gmail_client.py setup --email you@gmail.com --labels" in e.value.text
    assert not list(signin["dir"].glob("*.json"))


def test_a_link_with_labels_never_widens_an_existing_gmail_token(signin, monkeypatch):
    _labels_offered(monkeypatch)
    monkeypatch.setattr(GM, "has_label_scope", lambda acct: False)
    with pytest.raises(G.SigninError) as e:
        G.start("you@gmail.com", "gmail", labels=True)
    assert "never widens" in e.value.text
    monkeypatch.setattr(GM, "has_label_scope", lambda acct: True)
    assert _scope_of(G.start("you@gmail.com", "gmail", labels=True)["url"]) == GM.SCOPES + [MODIFY]


def test_labels_are_for_gmail_only(signin, monkeypatch):
    _labels_offered(monkeypatch)
    with pytest.raises(G.SigninError):
        G.start("you@gmail.com", "drive", labels=True)


def test_a_finished_gmail_sign_in_with_labels_keeps_the_scope_and_a_plain_one_says_how(signin, monkeypatch):
    _labels_offered(monkeypatch)
    monkeypatch.setitem(G.SERVICES["gmail"], "save", lambda acct, creds: None)
    monkeypatch.setitem(G.SERVICES["gmail"], "check", lambda creds: ("you@gmail.com", ""))
    out = G.start("you@gmail.com", "gmail", labels=True)
    plain = G.start("you@gmail.com", "gmail")
    asked = _flow_with(monkeypatch, GM.SCOPES + [MODIFY], GM.SCOPES + [MODIFY])
    res = G.finish(_redirect(out["state"]))
    assert res["status"] == "ok" and asked["scopes"] == GM.SCOPES + [MODIFY]
    assert "with labels" not in res["text"]
    _flow_with(monkeypatch, GM.SCOPES, GM.SCOPES)
    res = G.finish(_redirect(plain["state"]))
    assert "`connect Gmail you@gmail.com with labels`" in res["text"]
