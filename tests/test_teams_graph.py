"""Teams 1:1 chats through Graph (delegated Chat.Read): the reader keeps
recent real messages, stops at the first chat older than the window, names
the other member, and says "not available" (None) without consent."""
import base64
import json
import sys
import pytest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import graph_client  # noqa: E402

ME = "oid-me"


def test_chat_and_message_pages_are_read_until_the_window_ends(monkeypatch):
    chats_next = graph_client.GRAPH_URL + "/me/chats?$skiptoken=next"
    messages_next = graph_client.GRAPH_URL + "/chats/c1/messages?$skiptoken=next"
    calls = []
    pages = {
        "/me/chats": {"value": [_chat("c1", _ago(hours=1))], "@odata.nextLink": chats_next},
        chats_next: {"value": [_chat("c2", _ago(hours=3)), _chat("old", _ago(days=3))],
                     "@odata.nextLink": "must-not-fetch-chats"},
        "/chats/c1/messages": {"value": [_msg("m1", _ago(hours=1))],
                               "@odata.nextLink": messages_next},
        messages_next: {"value": [_msg("m2", _ago(hours=2)), _msg("old", _ago(days=3))],
                        "@odata.nextLink": "must-not-fetch-messages"},
        "/chats/c2/messages": {"value": [_msg("m3", _ago(hours=3))]},
    }

    def get(path, token, params):
        calls.append((path, params))
        return pages[path]
    monkeypatch.setattr(graph_client, "_chat_get", get)
    chats = graph_client.get_graph_teams_chats(token=_token())
    assert [c["chat_id"] for c in chats] == ["c1", "c2"]
    assert [[m["id"] for m in c["messages"]] for c in chats] == [["m1", "m2"], ["m3"]]
    assert (chats_next, {}) in calls and (messages_next, {}) in calls


def test_chat_pagination_never_sends_the_token_to_another_host(monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("request sent to an untrusted host")
    monkeypatch.setattr(graph_client, "_direct", unexpected)
    with pytest.raises(ValueError, match="Graph API host"):
        graph_client._chat_get("https://example.org/v1.0/chats", "secret", {})


def _token(oid=ME):
    payload = base64.urlsafe_b64encode(json.dumps({"oid": oid}).encode()).decode().rstrip("=")
    return f"h.{payload}.s"


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat().replace("+00:00", "Z")


def _chat(cid, last, other="Sam Example"):
    return {"id": cid, "chatType": "oneOnOne",
            "lastMessagePreview": {"createdDateTime": last},
            "members": [{"userId": ME, "displayName": "Me"},
                        {"userId": "oid-" + cid, "displayName": other,
                         "email": f"{cid}@example.org"}]}


def _msg(mid, created, text="hi", kind="message", sender="Sam Example", deleted=None):
    return {"id": mid, "messageType": kind, "createdDateTime": created,
            "deletedDateTime": deleted, "body": {"content": f"<p>{text}</p>"},
            "from": {"user": {"displayName": sender}}}


def test_recent_chats_keep_real_messages_in_the_window(monkeypatch):
    calls = []
    pages = {
        "/me/chats": {"value": [_chat("c1", _ago(hours=2)), _chat("c2", _ago(hours=5)),
                                _chat("c3", _ago(days=3)), _chat("c4", _ago(hours=1))]},
        "/chats/c1/messages": {"value": [
            _msg("m1", _ago(hours=2), "see you <b>at 3</b>"),
            _msg("m2", _ago(hours=3), kind="systemEventMessage"),
            _msg("m3", _ago(hours=4), deleted=_ago(hours=1)),
            _msg("m4", _ago(days=2), "old")]},
        "/chats/c2/messages": {"value": [_msg("m5", _ago(days=2))]},
    }

    def get(path, token, params):
        calls.append(path)
        return pages[path]
    monkeypatch.setattr(graph_client, "_chat_get", get)
    chats = graph_client.get_graph_teams_chats(days_back=1, token=_token())
    assert chats == [{
        "chat_id": "c1", "chat_type": "oneOnOne", "display_name": "Sam Example",
        "email": "c1@example.org",
        "members": [{"displayName": "Sam Example", "email": "c1@example.org", "userId": "oid-c1"}],
        "messages": [{"id": "m1", "from": "Sam Example", "body": "see you at 3",
                      "body_preview": "see you at 3",
                      "created": pages["/chats/c1/messages"]["value"][0]["createdDateTime"],
                      "message_type": "message"}]}]
    # c2 had nothing recent; the list stops at c3, older than the window,
    # so c4 after it (out of order) is never read.
    assert calls == ["/me/chats", "/chats/c1/messages", "/chats/c2/messages"]


def test_members_hold_every_other_person_the_keep_rules_must_see(monkeypatch):
    """A guest with no user id, an author who has left the chat and a list
    Graph cut short are all in `members`; the user and an app are not."""
    chat = _chat("c1", _ago(hours=1))
    chat["chatType"] = "group"
    chat["members"].append({"userId": None, "displayName": "Guest Example", "email": "guest@partner.example.org"})
    chat["members@odata.nextLink"] = "more"
    gone, app, mine = _msg("m1", _ago(hours=1)), _msg("m2", _ago(hours=1)), _msg("m3", _ago(hours=1))
    gone["from"]["user"] = {"id": "oid-gone", "displayName": "Gone Example"}
    app["from"] = {"application": {"displayName": "A bot"}, "user": None}
    mine["from"]["user"]["id"] = ME
    pages = {"/me/chats": {"value": [chat]}, "/chats/c1/messages": {"value": [gone, app, mine]}}
    monkeypatch.setattr(graph_client, "_chat_get", lambda path, token, params: pages[path])
    [got] = graph_client.get_graph_teams_chats(token=_token())
    assert [(m["displayName"], m["email"]) for m in got["members"]] == [
        ("Sam Example", "c1@example.org"), ("Guest Example", "guest@partner.example.org"),
        ("", ""), ("Gone Example", "")]
    assert len(got["messages"]) == 3


def test_no_chat_consent_is_none_not_an_empty_list(monkeypatch):
    monkeypatch.setattr(graph_client, "_chat_token", lambda: None)
    assert graph_client.get_graph_teams_chats() is None


def test_the_chat_token_is_asked_for_alone(monkeypatch):
    asked = []

    class App:
        def get_accounts(self):
            return [{"username": "u"}]

        def acquire_token_silent(self, scopes, account):
            asked.append(scopes)
            return {"error": "invalid_grant"}
    monkeypatch.setattr(graph_client, "_app", App())
    assert graph_client._chat_token() is None
    assert asked == [["https://graph.microsoft.com/Chat.Read"]]
    assert not set(graph_client.CHAT_READ_SCOPES) & set(graph_client.SCOPES)


def test_get_teams_chats_is_a_safe_read_and_says_unavailable(monkeypatch, capsys):
    import graph_actions
    import mail_mediation
    assert "get-teams-chats" in mail_mediation.SAFE["graph_actions"]
    # The plugin's verb name stays free: a core verb of that name would hide it.
    assert "get-teams-dms" not in mail_mediation.SAFE["graph_actions"]
    monkeypatch.setattr(graph_actions.graph, "get_graph_teams_chats", lambda days_back=1: None)
    graph_actions.cmd_get_teams_chats(type("A", (), {"days": 2})())
    assert json.loads(capsys.readouterr().out)["status"] == "unavailable"


def test_group_chats_and_whole_messages_are_read_meeting_chats_skipped(monkeypatch):
    long = "word " * 200
    group = {"id": "g1", "chatType": "group", "topic": "",
             "lastMessagePreview": {"createdDateTime": _ago(hours=1)},
             "members": [{"userId": ME, "displayName": "Me"},
                         {"userId": "oid-a", "displayName": "Ana Example"},
                         {"userId": "oid-b", "displayName": "Bo Example"}]}
    meeting = dict(group, id="t1", chatType="meeting")
    pages = {"/me/chats": {"value": [meeting, group]},
             "/chats/g1/messages": {"value": [_msg("m1", _ago(hours=1), long, sender="Ana Example")]}}
    monkeypatch.setattr(graph_client, "_chat_get", lambda path, token, params: pages[path])
    (chat,) = graph_client.get_graph_teams_chats(days_back=1, token=_token())
    assert (chat["chat_type"], chat["display_name"], chat["email"]) == \
        ("group", "Ana Example, Bo Example", "")
    msg = chat["messages"][0]
    assert msg["body"] == long.strip() and len(msg["body_preview"]) == 300



def test_one_chat_that_fails_leaves_the_others_listed(monkeypatch):
    # A Graph 504 on one chat's messages names that chat with its error;
    # the other chats still come back.
    def get(path, token, params):
        if path == "/chats/bad/messages":
            raise RuntimeError("504 Server Error: Gateway Timeout")
        return {"/me/chats": {"value": [_chat("bad", _ago(hours=1), other="Ana Example"),
                                        _chat("c2", _ago(hours=2))]},
                "/chats/c2/messages": {"value": [_msg("m1", _ago(hours=2))]}}[path]
    monkeypatch.setattr(graph_client, "_chat_get", get)
    chats = graph_client.get_graph_teams_chats(days_back=1, token=_token())
    assert [(c["chat_id"], c["display_name"], c["messages"]) for c in chats][0] == \
        ("bad", "Ana Example", [])
    assert "504" in chats[0]["messages_error"]
    assert [m["id"] for m in chats[1]["messages"]] == ["m1"] and "messages_error" not in chats[1]


SAFE = ("https://nam10.safelinks.protection.outlook.com/?url=https%3A%2F%2Fapply.example.edu%2Fref%2F17%3Fa%3D1%26b%3D2"
        "&amp;data=05%7C02&amp;reserved=0")


def _quote(mid, preview):
    return {"id": mid, "contentType": "messageReference", "contentUrl": None, "content": json.dumps({
        "messageId": mid, "messagePreview": preview, "messageSender": {"user": {"displayName": "Sam Example"}}})}


@pytest.mark.parametrize("original_reads", [True, False])
def test_a_quote_brings_the_quoted_message_with_its_link(monkeypatch, original_reads):
    msg = _msg("m2", _ago(hours=1), "This link")
    msg["body"]["content"] = '<attachment id="m1"></attachment>\n<p>This link</p>'
    msg["attachments"] = [_quote("m1", "Here is the link https://nam10.safe\u2026")]
    original = _msg("m1", _ago(days=9), f'Here is the link <a title="x" href="{SAFE}" rel="y">https://nam10.safe\u2026</a>')

    def get(path, token, params):
        if path == "/chats/c1/messages/m1":
            if not original_reads:
                raise RuntimeError("404")
            return original
        return {"/me/chats": {"value": [_chat("c1", _ago(hours=1))]}, "/chats/c1/messages": {"value": [msg]}}[path]
    monkeypatch.setattr(graph_client, "_chat_get", get)
    [chat] = graph_client.get_graph_teams_chats(token=_token())
    said = "https://apply.example.edu/ref/17?a=1&b=2" if original_reads else "https://nam10.safe\u2026"
    assert chat["messages"][0]["body"] == f'This link\n[quotes Sam Example: "Here is the link {said}"]'


def test_links_files_and_cards_are_read():
    read = lambda content, *atts: graph_client._teams_text({"body": {"content": content}, "attachments": list(atts)})
    assert read(f'<p>the <a href="{SAFE}"><b>form</b></a> &amp; <a href="mailto:a@example.org">Ana</a></p>') == \
        "the form (https://apply.example.edu/ref/17?a=1&b=2) & Ana"
    assert read('<attachment id="f"></attachment>', {"contentType": "reference", "name": "cv.pdf",
                "contentUrl": "https://files.example.org/cv.pdf", "content": None}) == \
        "[file: cv.pdf https://files.example.org/cv.pdf]"
    card = {"type": "AdaptiveCard", "body": [{"type": "TextBlock", "text": "Poll: lunch?"}],
            "selectAction": {"type": "Action.OpenUrl", "url": "https://poll.example.org/1"}}
    assert read("", {"contentType": "application/vnd.microsoft.card.adaptive", "content": json.dumps(card)}) == \
        "[card: Poll: lunch? | https://poll.example.org/1]"
    assert read("hi", {"contentType": "x", "content": "not json"}) == "hi\n[attachment]"


def test_the_author_of_a_quote_counts_as_in_the_chat(monkeypatch):
    msg = _msg("m2", _ago(hours=1), "see this")
    quote = json.loads(_quote("m1", "old words")["content"])
    quote["messageSender"]["user"].update(id="oid-gone", displayName="Ana Example")
    msg["attachments"] = [dict(_quote("m1", ""), content=json.dumps(quote))]
    pages = {"/me/chats": {"value": [_chat("c1", _ago(hours=1))]}, "/chats/c1/messages": {"value": [msg]},
             "/chats/c1/messages/m1": _msg("m1", _ago(days=9), "old words")}
    monkeypatch.setattr(graph_client, "_chat_get", lambda path, token, params: pages[path])
    [chat] = graph_client.get_graph_teams_chats(token=_token())
    assert "oid-gone" in {m["userId"] for m in chat["members"]}
