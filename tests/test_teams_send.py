"""A Teams message goes out only on the owner's press, and only the text and
the chat that the card showed (graph_client.send_teams_message,
graph_actions.py send-chat, chatbot/teams_cards.py)."""
import ast
import base64
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))
import graph_actions as GA  # noqa: E402
import mail_mediation as MM  # noqa: E402

G = GA.graph
CHAT = "19:aaa_bbb@unq.gbl.spaces"


def _token():
    return "h." + base64.urlsafe_b64encode(json.dumps({"oid": "me"}).encode()).decode().rstrip("=") + ".s"


@pytest.fixture
def graph(monkeypatch):
    posts = []

    def direct(method, url, **kw):
        path = url.removeprefix(G.GRAPH_URL)
        if method == "POST":
            posts.append((path, kw["json"]))
        data = {"/chats": {"id": CHAT}}.get(path, {"id": "m1"})
        if method == "GET":
            data = {"value": [{"userId": "me", "displayName": "Me", "email": "me@example.edu"},
                              {"userId": "x", "displayName": "Sam Example", "email": "sam@example.edu"}]}
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)
    monkeypatch.setattr(G, "_direct", direct)
    monkeypatch.setattr(G, "_chat_write_token", _token)
    return posts


def _cli(capsys, tmp_path, *args, body="Hello there"):
    f = tmp_path / "body.txt"
    f.write_text(body)
    GA.cmd_send_chat(SimpleNamespace(**{"chat_id": None, "email": None, "check": False,
                                        "confirm_token": None, "body_file": str(f), **dict(args)}))
    return json.loads(capsys.readouterr().out)


def _approve(monkeypatch, subject):
    """One stored approval for `subject`, used once."""
    left = {("tok", "chat", subject)}

    def consume(token, action, ident):
        if (token, action, ident) not in left:
            return None
        left.clear()
        return {"action": action}
    monkeypatch.setattr(GA, "_validate_and_consume_token", consume)


def test_the_check_names_the_real_people_and_sends_nothing(graph, capsys, tmp_path):
    out = _cli(capsys, tmp_path, ("chat_id", CHAT), ("check", True))
    assert out["status"] == "ok" and out["people"] == ["Sam Example (sam@example.edu)"]
    assert graph == []
    out = _cli(capsys, tmp_path, ("email", "sam@example.edu"), ("check", True))
    assert out["people"] == ["sam@example.edu"] and graph == []      # no chat is made yet


def test_an_approval_sends_that_text_in_that_chat_once(graph, capsys, tmp_path, monkeypatch):
    _approve(monkeypatch, G.teams_subject(CHAT, "", "Hello there"))
    ok = (("chat_id", CHAT), ("confirm_token", "tok"))
    assert _cli(capsys, tmp_path, *ok, body="Another text")["status"] == "blocked"
    assert _cli(capsys, tmp_path, ("chat_id", "19:other@thread.v2"), ok[1])["status"] == "blocked"
    assert _cli(capsys, tmp_path, ok[0])["status"] == "blocked"
    assert graph == []
    assert _cli(capsys, tmp_path, *ok)["status"] == "sent"
    assert graph == [(f"/chats/{CHAT}/messages",
                      {"body": {"contentType": "text", "content": "Hello there"}})]
    assert _cli(capsys, tmp_path, *ok)["status"] == "blocked" and len(graph) == 1


def test_a_new_chat_is_made_only_by_the_approved_send(graph, capsys, tmp_path, monkeypatch):
    _approve(monkeypatch, G.teams_subject("", "sam@example.edu", "Hello there"))
    assert _cli(capsys, tmp_path, ("email", "sam@example.edu"), ("confirm_token", "tok"))["status"] == "sent"
    assert [p for p, _ in graph] == ["/chats", f"/chats/{CHAT}/messages"]


def test_the_library_sends_nothing_without_an_approval(graph):
    for token in (None, "made-up", "pre-approved:x"):
        assert G.send_teams_message(CHAT, "", "Hi", confirm_token=token)["status"] == "blocked"
    wrong = G.issue_inprocess_approval("chat", G.teams_subject(CHAT, "", "Other"))
    assert G.send_teams_message(CHAT, "", "Hi", confirm_token=wrong)["status"] == "blocked"
    assert graph == []


@pytest.mark.parametrize("bad", ["", "me/messages", "19:a/../../me", "19:a?x=1", "19:a b"])
def test_only_a_chat_id_reaches_the_address(bad):
    with pytest.raises(ValueError):
        G._chat_path(bad)


def test_a_lost_answer_is_unknown_and_a_refusal_is_not_sent(graph, capsys, tmp_path, monkeypatch):
    def fails(error):
        def direct(*a, **kw):
            raise error
        monkeypatch.setattr(G, "_direct", direct)
        _approve(monkeypatch, G.teams_subject(CHAT, "", "Hello there"))
        return _cli(capsys, tmp_path, ("chat_id", CHAT), ("confirm_token", "tok"))
    lost = fails(requests.Timeout())
    assert lost["status"] == "unknown" and "Look in Teams" in lost["error"]
    refused = fails(requests.HTTPError(response=SimpleNamespace(status_code=403)))
    assert refused["status"] == "error" and "nothing was sent" in refused["error"]


def test_bad_input_and_a_missing_consent_are_said(graph, capsys, tmp_path, monkeypatch):
    assert _cli(capsys, tmp_path, ("chat_id", CHAT), ("check", True), body=" \n")["status"] == "blocked"
    assert _cli(capsys, tmp_path, ("chat_id", CHAT), ("check", True),
                body="x" * (G.TEAMS_TEXT_MAX + 1))["status"] == "blocked"
    assert _cli(capsys, tmp_path, ("email", "a@b.edu, c@d.edu"), ("check", True))["status"] == "blocked"

    def no_consent():
        raise G.TeamsSendUnavailable("no consent")
    monkeypatch.setattr(G, "_chat_write_token", no_consent)
    assert _cli(capsys, tmp_path, ("email", "a@b.edu"), ("check", True)) == {
        "status": "unavailable", "error": "no consent"}


def test_the_write_consent_is_asked_for_alone_and_never_past_the_gate(monkeypatch):
    asked = []
    monkeypatch.setattr(G, "_app", SimpleNamespace(
        get_accounts=lambda: [{"username": "me"}],
        acquire_token_silent=lambda scopes, account: asked.append(scopes) or {"access_token": "t"}))
    monkeypatch.setattr(G, "_save_cache", lambda cache: None)
    monkeypatch.setattr(G._gate, "on", lambda: False)
    assert G._chat_write_token() == "t" and asked == [G.CHAT_WRITE_SCOPES]
    monkeypatch.setattr(G._gate, "on", lambda: True)
    with pytest.raises(G.TeamsSendUnavailable):
        G._chat_write_token()
    assert len(asked) == 1


def test_the_resident_cannot_run_the_verb():
    assert "send-chat" in MM.GATED["graph_actions"] and "send-chat" not in MM.SAFE["graph_actions"]
    denied = (ROOT / "scripts" / "disallowed-tools.txt").read_text().splitlines()
    assert {"Bash(python3 *graph_actions.py send-chat *)", "Bash(*graph_actions.py send-chat *)"} <= set(denied)


# --- the card ---------------------------------------------------------------

def _card_module():
    """chatbot/teams_cards.py without the bot around it: its imports from
    the bot are left out, and each test sets those names."""
    from preprocessor import chat
    tree = ast.parse((ROOT / "preprocessor" / "chatbot" / "teams_cards.py").read_text())
    tree.body = [n for n in tree.body
                 if not (isinstance(n, ast.ImportFrom) and n.module.startswith("preprocessor"))]
    mod = ModuleType("teams_cards_alone")
    mod._chat, mod.app = chat, SimpleNamespace(action=lambda name: lambda fn: fn)
    exec(compile(tree, "teams_cards.py", "exec"), mod.__dict__)
    return mod


@pytest.fixture
def card():
    T = _card_module()
    s = SimpleNamespace(T=T, posts=[], cards=[], status=[], calls=[], store={}, stale=False, owner=True,
                        check={"status": "ok", "people": ["Sam Example (sam@example.edu)"],
                               "subject_id": "subject#" + "a" * 64},
                        send={"status": "sent"})

    def run(*args):
        s.calls.append(args)
        if args[0] == "request-confirm":
            return {"token": "tok"}
        return s.check if "--check" in args else s.send

    class Now:
        def __init__(self, target, args, daemon):
            self.go = lambda: target(*args)

        def start(self):
            self.go()

    def value(base, payload):
        s.store["r"] = payload
        return json.dumps({**base, "payload_ref": "r"})
    T._teams_json = run
    T.FRONTEND = SimpleNamespace(post=lambda **kw: s.posts.append(kw["text"]))
    T._deliver_confirmation = lambda ch, ts, c, *a: s.cards.append(c)
    T._staged_button_value = value
    T._staged_button_payload = lambda v: s.store.pop(v["payload_ref"], None)
    T._drop_button_payload = lambda k: s.store.pop(k, None)
    T._card_value = lambda ev: ev.value
    T._verify_button_user = lambda ev: s.owner
    T._reject_if_stale_confirmation = lambda ev, what: s.stale
    T._claim_plugin_card = lambda ev: True
    T._replace_buttons_with_status = lambda ch, i, text: s.status.append(text)
    T.threading = SimpleNamespace(Thread=Now)
    s.press = lambda: SimpleNamespace(value=s.cards[0].actions[0].value,
                                      card=SimpleNamespace(channel="C1", id="1"))
    return s


def test_the_card_shows_microsofts_names_and_the_whole_text(card):
    from preprocessor.chat import slack_frontend as SF
    body = "First line\nSecond <https://x.example|line>\n" + "long " * 900
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "recipient": "Someone Else", "body": body})
    shown = json.dumps(SF.RENDERERS["teams_chat"](card.cards[0]))
    assert "Sam Example (sam@example.edu)" in shown and "Someone Else" not in shown
    assert shown.count("long") == 900 and "mrkdwn" not in shown
    assert all("--confirm-token" not in " ".join(c) for c in card.calls)


@pytest.mark.parametrize("act", [{"chat_id": CHAT}, {"body": "Hi"},
                                 {"chat_id": CHAT, "email": "a@b.edu", "body": "Hi"}])
def test_a_staged_file_that_is_not_one_message_gets_no_button(card, act):
    card.T._post_teams_card("C1", "t1", act)
    assert not card.cards and not card.calls and "no Send button" in card.posts[0]


def test_no_consent_is_said_in_place_of_the_card(card):
    card.check = {"status": "unavailable", "error": "the app has no Chat.ReadWrite consent"}
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "body": "Hi"})
    assert not card.cards and "no Chat.ReadWrite consent" in card.posts[0]


def test_the_press_approves_the_subject_the_card_showed_and_sends(card):
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "body": "Hi"})
    card.T.handle_approve_teams_chat(card.press())
    assert "subject#" + "a" * 64 in card.calls[1] and "--confirm-token=tok" in card.calls[2]
    assert card.status[-1].startswith(":white_check_mark:")
    card.T.handle_approve_teams_chat(card.press())                 # the text is used up
    assert "nothing was sent" in card.status[-1] and len(card.calls) == 3


@pytest.mark.parametrize("field, value", [("owner", False), ("stale", True)])
def test_a_strangers_or_a_stale_press_sends_nothing(card, field, value):
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "body": "Hi"})
    setattr(card, field, value)
    card.T.handle_approve_teams_chat(card.press())
    assert len(card.calls) == 1


def test_cancel_sends_nothing_and_a_failed_send_is_shown(card):
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "body": "Hi"})
    card.T.handle_cancel_teams_chat(card.press())
    assert len(card.calls) == 1 and not card.store and "Nothing was sent" in card.status[-1]
    card.cards.clear()
    card.send = {"status": "unknown", "error": "Look in Teams before you send it again"}
    card.T._post_teams_card("C1", "t1", {"chat_id": CHAT, "body": "Hi"})
    card.T.handle_approve_teams_chat(card.press())
    assert "Look in Teams" in card.status[-1] and "sent." not in card.status[-1]
