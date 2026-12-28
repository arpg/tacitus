"""The Graph gate (docs/security-model.md, The Graph gate): the list, the gate's
own checks, the wire, and graph_client with the gate installed. Every name,
address and id here is made up."""
import base64
import contextlib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import graph_gate as gate_mod  # noqa: E402
import graph_gate_client as client  # noqa: E402
import graph_gate_policy as policy  # noqa: E402

G = "https://graph.microsoft.com/v1.0"
R = "https://outlook.office.com/api/v2.0"


# -- the list ------------------------------------------------------------------
@pytest.mark.parametrize("method,url,body,verdict", [
    ("GET", f"{G}/me/messages", None, policy.ALLOW),
    ("GET", f"{G}/users?$top=5", None, policy.ALLOW),
    ("GET", f"{R}/me/messages/AAA=", None, policy.ALLOW),
    ("POST", f"{G}/me/messages", {"subject": "x"}, policy.ALLOW),
    ("POST", f"{G}/me/messages/AAA=/createReplyAll", {}, policy.ALLOW),
    ("POST", f"{G}/me/messages/AAA=/createForward", {}, policy.ALLOW),
    ("POST", f"{G}/me/messages/AAA=/move", {"destinationId": "archive"}, policy.ALLOW),
    ("POST", f"{G}/me/messages/AAA=/attachments", {"name": "a.pdf"}, policy.ALLOW),
    ("POST", f"{G}/me/mailFolders", {"displayName": "x"}, policy.ALLOW),
    ("POST", f"{G}/me/calendar/getSchedule", {}, policy.ALLOW),
    ("POST", f"{G}/me/todo/lists/L1/tasks", {"title": "x"}, policy.ALLOW),
    ("POST", f"{G}/me/events", {"subject": "focus"}, policy.ALLOW),
    ("POST", f"{G}/me/events", {"subject": "x", "attendees": []}, policy.ALLOW),
    ("PATCH", f"{G}/me/messages/AAA=", {"isRead": True}, policy.ALLOW),
    ("DELETE", f"{G}/me/messages/AAA=/attachments/B1", None, policy.ALLOW),
    # a tap
    ("POST", f"{G}/me/messages/AAA=/send", {}, policy.CONFIRM),
    ("POST", f"{R}/me/messages/AAA=/send", {}, policy.CONFIRM),
    ("POST", f"{G}/me/events", {"attendees": [{"emailAddress": {"address": "a@example.org"}}]}, policy.CONFIRM),
    ("POST", f"{R}/me/events", {"Attendees": [{"EmailAddress": {"Address": "a@example.org"}}]}, policy.CONFIRM),
    ("PATCH", f"{G}/me/events/E1", {"attendees": []}, policy.CONFIRM),
    # one fact first
    ("PATCH", f"{G}/me/events/E1", {"subject": "x"}, policy.CHECK),
    ("DELETE", f"{G}/me/events/E1", None, policy.CHECK),
    ("DELETE", f"{G}/me/messages/AAA=", None, policy.CHECK),
    # never
    ("POST", f"{G}/me/sendMail", {"message": {}}, policy.DENY),
    ("POST", f"{G}/me/messages/AAA=/reply", {}, policy.DENY),
    ("POST", f"{G}/me/messages/AAA=/forward", {}, policy.DENY),
    ("POST", f"{G}/me/events/E1/accept", {}, policy.DENY),
    ("POST", f"{G}/me/mailFolders/inbox/messageRules", {}, policy.DENY),
    ("PATCH", f"{G}/me/mailboxSettings", {}, policy.DENY),
    ("POST", f"{G}/me/messages/AAA=/permanentDelete", {}, policy.DENY),
    ("POST", f"{G}/$batch", {"requests": []}, policy.DENY),
    ("POST", f"{G}/users", {}, policy.DENY),
    ("PATCH", f"{G}/users/someone", {}, policy.DENY),
    ("POST", f"{G}/groups", {}, policy.DENY),
    ("POST", f"{G}/applications", {}, policy.DENY),
    ("DELETE", f"{G}/me/mailFolders/F1", None, policy.DENY),
    ("PUT", f"{G}/me/messages/AAA=", {}, policy.DENY),
    # not Microsoft's mail API, or a path that reads as another one
    ("GET", "https://example.org/v1.0/me/messages", None, policy.DENY),
    ("GET", "http://graph.microsoft.com/v1.0/me/messages", None, policy.DENY),
    ("GET", "https://graph.microsoft.com@example.org/v1.0/me", None, policy.DENY),
    ("GET", "https://graph.microsoft.com:444/v1.0/me", None, policy.DENY),
    ("GET", "https://graph.microsoft.com/beta/me/messages", None, policy.DENY),
    ("POST", f"{G}/me/messages/../sendMail", {}, policy.DENY),
    ("POST", f"{G}/me/messages/AAA%2Fsend", {}, policy.DENY),
    ("POST", f"{G}/me/messages/AAA=/%73end", {}, policy.DENY),
    ("POST", f"{G}/me//sendMail", {}, policy.DENY),
])
def test_the_list(method, url, body, verdict):
    assert policy.decide(method, url, body).verdict == verdict


def test_a_check_settles_on_the_fact():
    drop = policy.decide("DELETE", f"{G}/me/messages/AAA=")
    assert policy.settle(drop, {"isDraft": True}).verdict == policy.ALLOW
    assert policy.settle(drop, {"IsDraft": True}).verdict == policy.ALLOW
    assert policy.settle(drop, {"isDraft": False}).verdict == policy.CONFIRM
    assert policy.settle(drop, None).verdict == policy.CONFIRM
    assert policy.settle(drop, {}).verdict == policy.CONFIRM
    move = policy.decide("PATCH", f"{G}/me/events/E1", {"subject": "x"})
    assert policy.settle(move, {"attendees": []}).verdict == policy.ALLOW
    assert policy.settle(move, {"attendees": [{"x": 1}]}).verdict == policy.CONFIRM
    assert policy.settle(move, {"subject": "no attendees key"}).verdict == policy.CONFIRM


def test_a_confirmation_names_the_same_thing():
    send = policy.decide("POST", f"{G}/me/messages/AAA=/send", {})
    assert policy.confirmed(send, {"action": "send", "id": "AAA=", "fingerprint": "f1"})
    assert not policy.confirmed(send, {"action": "send", "id": "BBB=", "fingerprint": "f1"})
    assert not policy.confirmed(send, {"action": "send", "id": "AAA=", "fingerprint": ""})
    assert not policy.confirmed(send, {"action": "event", "id": "AAA=", "fingerprint": "f1"})
    assert not policy.confirmed(send, None)
    event = policy.decide("POST", f"{G}/me/events", {"attendees": [1]})
    assert policy.confirmed(event, {"action": "event"})


# -- the gate ------------------------------------------------------------------
class Upstream:
    """Microsoft, made up: records what the gate sent and answers from a table."""

    def __init__(self):
        self.calls = []
        self.answers = {}
        self.takes = lambda method: None      # what a request does before its answer

    def __call__(self, method, url, *, headers=None, params=None, json=None, data=None, timeout, total):
        assert 0 < timeout <= total
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params,
                           "json": json, "data": data})
        self.takes(method)
        status, body = self.answers.get((method, url), (200, {"ok": True}))
        return status, {"Content-Type": "application/json", "Set-Cookie": "no"}, json_bytes(body)


def json_bytes(obj) -> bytes:
    return json.dumps(obj).encode()


def make(mode=gate_mod.ENFORCE, **kw):
    up, lines = Upstream(), []
    kw.setdefault("account", lambda: {"account": "owner@example.org"})
    g = gate_mod.Gate(token_for=lambda kind: f"tok-{kind}", send=up, api_base=lambda: G,
                      log=lines.append, mode=mode, **kw)
    return g, up, lines


def ask(g, method, url, **kw):
    return g.handle({"op": "request", "method": method, "url": url, **kw}, (1000, 42))


class GateClock:
    """The gate's clock, which goes on when a test says so."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        self.time = time.time
        self.sleep = time.sleep
        self.monotonic = lambda: self.now
        monkeypatch.setattr(gate_mod, "time", self)

    def takes(self, **seconds):
        def go_on(method):
            self.now += seconds.get(method, 0)
        return go_on


A_SEND = {"confirm": {"action": "send", "id": "AAA=", "fingerprint": "made-up"}}


@pytest.mark.parametrize("method,url,kw", [
    ("DELETE", f"{G}/me/messages/AAA=", {}),
    ("POST", f"{G}/me/messages/AAA=/send", A_SEND),
], ids=["a check", "a send"])
def test_no_write_begins_when_the_time_of_its_request_is_up(monkeypatch, method, url, kw):
    """The read before a write takes from the same time. The caller has left
    by then, and has told its person that the write was not made."""
    clock = GateClock(monkeypatch)
    g, up, lines = make()
    up.answers[("GET", f"{G}/me/messages/AAA=")] = (200, {"isDraft": True})
    up.takes = clock.takes(GET=65)
    got = ask(g, method, url, **kw)
    assert got["status"] == 504 and got["timeout"] is True and "refused" not in got
    assert [c["method"] for c in up.calls] == ["GET"]
    up.takes = clock.takes(GET=30)
    assert ask(g, method, url, **kw)["ok"]
    assert [c["method"] for c in up.calls] == ["GET", "GET", method]


def test_the_wait_for_a_token_is_in_the_time_of_the_request(monkeypatch):
    clock = GateClock(monkeypatch)
    totals = []

    def token(_kind):
        clock.now += 35
        return "tok"
    g = gate_mod.Gate(token_for=token, api_base=lambda: G, log=lambda line: None,
                      send=lambda *a, timeout, total, **kw: totals.append((timeout, total)) or (200, {}, b"{}"))
    assert ask(g, "GET", f"{G}/me/messages", timeout=60)["ok"]
    assert ask(g, "POST", f"{G}/me/messages", json={"subject": "x"}, timeout=30)["ok"]
    assert totals == [(60, 65), (30, 35)]


@pytest.mark.parametrize("error", [requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError])
def test_a_write_waits_for_the_fact_it_needs(error):
    """With no answer to the read before it, a write is not made."""
    g, up, lines = make()

    def broken(method):
        if method == "GET":
            raise error("made up")
    up.takes = broken
    for method, url, kw in (("DELETE", f"{G}/me/messages/AAA=", {}),
                            ("POST", f"{G}/me/messages/AAA=/send", A_SEND)):
        try:
            assert ask(g, method, url, **kw)["timeout"] is True
        except requests.exceptions.ConnectionError:            # serve() makes an answer of it
            assert error is requests.exceptions.ConnectionError
    assert [c["method"] for c in up.calls] == ["GET", "GET"] and lines == []


def test_a_read_gets_the_token_and_no_log_line():
    g, up, lines = make()
    got = ask(g, "GET", f"{G}/me/messages", params={"$top": 1},
              headers={"Authorization": "Bearer mine", "Prefer": "x", "X-Other": "y"})
    assert got["ok"] and got["status"] == 200
    sent = up.calls[0]["headers"]
    assert sent["Authorization"] == "Bearer tok-mail" and sent["Prefer"] == "x" and "X-Other" not in sent
    assert "Set-Cookie" not in got["headers"] and lines == []
    assert json.loads(base64.b64decode(got["body_b64"])) == {"ok": True}


def test_a_refused_write_never_leaves():
    g, up, lines = make()
    got = ask(g, "POST", f"{G}/me/sendMail", json={"message": {}})
    assert got["refused"] and got["status"] == 403 and up.calls == []
    assert lines[0]["verdict"] == "refused" and lines[0]["uid"] == 1000


def test_a_send_needs_its_confirmation_and_is_written_down():
    g, up, lines = make()
    url = f"{G}/me/messages/AAA=/send"
    assert ask(g, "POST", url, json={})["refused"] and up.calls == []
    up.answers[("GET", f"{G}/me/messages/AAA=")] = (200, {
        "subject": "The budget", "toRecipients": [{"emailAddress": {"address": "pat@example.org"}}],
        "ccRecipients": [], "bccRecipients": []})
    up.answers[("POST", url)] = (202, {})
    got = ask(g, "POST", url, json={}, confirm={"action": "send", "id": "AAA=", "fingerprint": "f1"})
    assert got["ok"] and got["status"] == 202
    assert [c["method"] for c in up.calls] == ["GET", "POST"]
    line = next(l for l in lines if l.get("verdict") == "confirm")
    assert line["send"] == {"subject": "The budget", "to": ["pat@example.org"], "cc": [], "bcc": []}
    assert line["confirm"]["fingerprint"] == "f1"
    assert lines[-1]["status"] == 202


def test_no_log_no_write():
    def broken(_line):
        raise OSError("disk full")
    up = Upstream()
    g = gate_mod.Gate(token_for=lambda k: "t", send=up, api_base=lambda: G, log=broken)
    got = ask(g, "POST", f"{G}/me/messages", json={"subject": "x"})
    assert got["refused"] and up.calls == []
    assert ask(g, "GET", f"{G}/me/messages")["ok"]


def test_the_send_limit():
    now = [1000.0]
    g, up, _ = make(clock=lambda: now[0], per_hour=2, per_day=3)
    url = f"{G}/me/messages/AAA=/send"
    ok = {"action": "send", "id": "AAA=", "fingerprint": "f"}
    assert ask(g, "POST", url, json={}, confirm=ok)["ok"]
    assert ask(g, "POST", url, json={}, confirm=ok)["ok"]
    third = ask(g, "POST", url, json={}, confirm=ok)
    assert third["refused"] and "limit" in third["why"]
    now[0] += 3700
    assert ask(g, "POST", url, json={}, confirm=ok)["ok"]
    assert ask(g, "POST", url, json={}, confirm=ok)["refused"]      # the day's three


def test_a_draft_is_deleted_and_a_message_is_not():
    g, up, _ = make()
    url = f"{G}/me/messages/AAA="
    up.answers[("GET", url)] = (200, {"isDraft": True})
    assert ask(g, "DELETE", url)["ok"]
    up.answers[("GET", url)] = (200, {"isDraft": False})
    assert ask(g, "DELETE", url)["refused"]
    assert ask(g, "DELETE", url, confirm={"action": "delete_message", "id": "AAA="})["ok"]
    up.answers[("GET", url)] = (404, {})
    assert ask(g, "DELETE", url)["refused"]


def test_an_event_with_guests_needs_a_tap_to_move_or_delete():
    g, up, _ = make()
    url = f"{G}/me/events/E1"
    up.answers[("GET", url)] = (200, {"attendees": []})
    assert ask(g, "DELETE", url)["ok"] and ask(g, "PATCH", url, json={"subject": "x"})["ok"]
    up.answers[("GET", url)] = (200, {"attendees": [{"emailAddress": {"address": "a@example.org"}}]})
    assert ask(g, "DELETE", url)["refused"]
    assert ask(g, "PATCH", url, json={"subject": "x"})["refused"]
    assert ask(g, "DELETE", url, confirm={"action": "delete_event", "id": "E1"})["ok"]
    assert ask(g, "PATCH", url, json={"subject": "x"}, confirm={"action": "update_event", "id": "E1"})["ok"]
    assert ask(g, "DELETE", url, confirm={"action": "delete_event", "id": "E2"})["refused"]


def test_observe_sends_and_marks_the_line():
    g, up, lines = make(mode=gate_mod.OBSERVE)
    assert ask(g, "POST", f"{G}/me/mailFolders/inbox/messageRules", json={})["ok"]
    assert lines[0]["verdict"] == "observed"
    # an address that is not Microsoft's is refused in every mode: the token never goes there
    assert ask(g, "POST", "https://example.org/v1.0/me/messages", json={})["refused"]
    assert all("example.org" not in c["url"] for c in up.calls)


def test_the_chat_sign_in_only_reads_chats():
    g, up, _ = make()
    assert ask(g, "GET", f"{G}/me/chats", kind="chat")["ok"]
    assert up.calls[-1]["headers"]["Authorization"] == "Bearer tok-chat"
    assert ask(g, "GET", f"{G}/me/messages", kind="chat")["refused"]
    assert ask(g, "POST", f"{G}/me/chats", kind="chat", json={})["refused"]


def test_a_hung_identity_endpoint_stalls_neither_info_nor_a_request():
    """`info` answers from its snapshot and makes the next one on a thread
    of its own, outside the token lock: while that thread waits on a
    provider that does not answer, `info` answers at once and a request
    whose token is good goes out."""
    import time
    hung, release = threading.Event(), threading.Event()
    calls = {"n": 0}

    def account():
        calls["n"] += 1
        if calls["n"] > 1:                 # the first snapshot is made; the next one hangs
            hung.set()
            release.wait(30)
        return {"account": "owner@example.org"}
    now = [1000.0]
    g, up, _ = make(account=account, clock=lambda: now[0])
    try:
        assert g.handle({"op": "info"}, (1000, 1))["signed_in"] is True
        now[0] += gate_mod.FACTS_FOR_S + 1                 # stale: the next info starts a refresh
        t0 = time.monotonic()
        got = g.handle({"op": "info"}, (1000, 1))
        assert hung.wait(5) and got["signed_in"] is True and got["account"] == "owner@example.org"
        assert time.monotonic() - t0 < 1
        t0 = time.monotonic()
        assert ask(g, "GET", f"{G}/me/messages")["ok"]
        assert g.handle({"op": "info"}, (1000, 1))["ok"]    # no second refresh while one waits
        assert time.monotonic() - t0 < 1 and calls["n"] == 2
    finally:
        release.set()


def test_the_first_info_waits_a_little_never_long(monkeypatch):
    import time
    release = threading.Event()
    monkeypatch.setattr(gate_mod, "FACTS_FIRST_WAIT_S", 0.3)
    g, _up, _ = make(account=lambda: release.wait(30) and {})
    try:
        t0 = time.monotonic()
        got = g.handle({"op": "info"}, (1000, 1))
        assert time.monotonic() - t0 < 2
        assert got["ok"] and got["signed_in"] is False and "still reading" in got["why"]
    finally:
        release.set()


def test_every_msal_app_the_gate_builds_has_a_timeout():
    """graph_client builds the gate's MSAL apps (its own at import, and the
    sign-in's): each gets a client that puts IDENTITY_TIMEOUT_S on every
    request, so no call to the provider waits for ever."""
    import msal

    import graph_client as gc
    seen = []
    real = msal.PublicClientApplication
    try:
        msal.PublicClientApplication = lambda *a, **kw: seen.append(kw) or object()
        gc._build_app("made-up-client-id")
        gc._build_app("made-up-client-id", timeout=3)
    finally:
        msal.PublicClientApplication = real
    assert [kw["http_client"].request.keywords for kw in seen] == [{"timeout": gc.IDENTITY_TIMEOUT_S}, {"timeout": 3}]
    assert 0 < gc.IDENTITY_TIMEOUT_S * 2 < __import__("graph_gate_signin").FINISH_DEADLINE_S


def test_no_sign_in_is_said_plainly():
    def none(_kind):
        raise RuntimeError("Graph token expired")
    g = gate_mod.Gate(token_for=none, send=Upstream(), api_base=lambda: G, log=lambda l: None)
    got = ask(g, "GET", f"{G}/me/messages")
    assert got["refused"] and got["status"] == 401 and "sign-in" in got["why"]


# -- the wire, and graph_client with the gate installed -------------------------
# The gate knows its caller by what the system says of the socket's other
# end (graph_gate._peer), which it can read on Linux and on macOS.
needs_peer_cred = pytest.mark.skipif(sys.platform not in ("linux", "darwin"),
                                     reason="the gate reads its caller's uid on Linux and macOS only")


@pytest.fixture
def sock_path():
    """A socket path every platform accepts: macOS allows 104 bytes for one,
    and a test's own temporary directory there is longer than that."""
    if sys.platform not in ("linux", "darwin"):
        # every test that opens a gate socket takes its path from here, so a
        # new one needs no mark of its own to stay off the other platforms
        pytest.skip("the gate reads its caller's uid on Linux and macOS only")
    d = tempfile.mkdtemp(prefix="gate-", dir="/tmp")
    path = os.path.join(d, "g.sock")
    assert len(path.encode()) < 100, path
    yield path
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def served(tmp_path, monkeypatch, sock_path):
    g, up, lines = make()
    path = sock_path
    server = gate_mod.serve(g, path, {os.geteuid()})
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    marker = tmp_path / "enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_SOCKET", path)
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    monkeypatch.delenv("EA_GRAPH_GATE", raising=False)
    client._info.update(at=0.0, value=None)
    yield g, up, lines
    server.shutdown()
    server.server_close()


@needs_peer_cred
def test_the_client_gets_a_response_object(served):
    _g, up, _ = served
    up.answers[("GET", f"{G}/me/messages")] = (200, {"value": [{"id": "A"}]})
    resp = client.request("GET", f"{G}/me/messages", params={"$top": 1})
    assert resp.status_code == 200 and resp.json() == {"value": [{"id": "A"}]}
    resp.raise_for_status()
    up.answers[("GET", f"{G}/me/messages/gone")] = (404, {"error": {"code": "ErrorItemNotFound"}})
    with pytest.raises(requests.exceptions.HTTPError) as e:
        client.request("GET", f"{G}/me/messages/gone").raise_for_status()
    assert e.value.response.status_code == 404 and e.value.response.url.startswith(G)


@needs_peer_cred
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_time_out_is_a_time_out_for_the_caller(served, method):
    _g, up, _ = served

    def late(_method):
        raise requests.exceptions.ReadTimeout("the whole answer did not come in 70 seconds")
    up.takes = late
    with pytest.raises(requests.exceptions.ReadTimeout, match="did not come in 70 seconds"):
        client.request(method, f"{G}/me/messages")
    assert len(up.calls) == 1


@needs_peer_cred
@pytest.mark.parametrize("silent", ["Microsoft", "the gate"])
def test_a_time_out_has_its_plain_line(served, monkeypatch, silent):
    """What a command says and how it ends, so that the EA runs it again."""
    import argparse
    import scheduling_engine
    _g, up, _ = served

    def late(_method):
        raise requests.exceptions.ReadTimeout("the whole answer did not come in 70 seconds")

    read = gate_mod.read_message

    def mute(sock):
        """No answer reaches the caller. The gate's own thread still takes
        the message, or its hang-up meets the caller's writing."""
        if threading.current_thread() is not threading.main_thread():
            return read(sock)
        raise socket.timeout("timed out")
    if silent == "Microsoft":
        up.takes = late
    else:
        monkeypatch.setattr(gate_mod, "read_message", mute)
    said = io.StringIO()
    with contextlib.redirect_stderr(said), pytest.raises(SystemExit) as end:
        scheduling_engine.run_verb(argparse.Namespace(
            func=lambda _args: client.request("GET", f"{G}/me/calendarView")))
    assert end.value.code == 75
    assert said.getvalue() == ("Outlook did not answer (the request timed out). "
                               "Run the same command again in a minute.\n")


@needs_peer_cred
def test_a_refusal_is_an_error_with_the_reason(served):
    with pytest.raises(client.GateRefused) as e:
        client.request("POST", f"{G}/me/sendMail", json={})
    assert "refused" in str(e.value) and e.value.response.status_code == 403


@needs_peer_cred
def test_another_user_is_not_served(monkeypatch, sock_path):
    g, up, _ = make()
    path = sock_path
    server = gate_mod.serve(g, path, {os.geteuid() + 1})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("EA_GRAPH_GATE_SOCKET", path)
    try:
        with pytest.raises(client.GateRefused):
            client.request("GET", f"{G}/me/messages")
        assert up.calls == []
    finally:
        server.shutdown()
        server.server_close()


@needs_peer_cred
def test_many_requests_at_the_same_moment_are_all_answered(served):
    """The services ask at once after a start. A caller that finds the
    socket's queue full is refused by the system, before the gate sees it."""
    _g, up, _ = served
    up.answers[("GET", f"{G}/me/messages")] = (200, {"value": []})
    n, got = 20, []
    gate_opens = threading.Barrier(n)

    def ask_one():
        gate_opens.wait(10)
        try:
            got.append(client.request("GET", f"{G}/me/messages").status_code)
        except requests.exceptions.RequestException as e:
            got.append(str(e))
    for _round in range(5):
        callers = [threading.Thread(target=ask_one) for _ in range(n)]
        for t in callers:
            t.start()
        for t in callers:
            t.join(30)
    assert got == [200] * (5 * n)


def test_no_gate_is_a_connection_error(tmp_path, monkeypatch):
    monkeypatch.setenv("EA_GRAPH_GATE_SOCKET", str(tmp_path / "none.sock"))
    with pytest.raises(requests.exceptions.ConnectionError):
        client.request("GET", f"{G}/me/messages")


@needs_peer_cred
def test_graph_client_asks_the_gate_and_holds_no_token(served, monkeypatch):
    _g, up, lines = served
    import graph_client as gc

    def no_network(*a, **k):
        raise AssertionError("graph_client went to the network with the gate installed")
    monkeypatch.setattr(gc, "_direct", no_network)
    assert gc._gate.on() and gc._api_base() == G
    assert "Authorization" not in gc._headers()
    with pytest.raises(RuntimeError):
        gc.authenticate()

    up.answers[("GET", f"{G}/me/messages/AAA=")] = (200, {"Id": "AAA=", "isDraft": True})
    assert gc.graph_get("/me/messages/AAA=")["id"] == "AAA="
    assert up.calls[-1]["headers"]["Authorization"] == "Bearer tok-mail"
    gc.graph_patch("/me/messages/AAA=", {"isRead": True})
    gc.delete_draft("AAA=")                                   # a draft: no confirmation
    with pytest.raises(client.GateRefused):
        gc.graph_post("/me/messages/AAA=/send", {})           # the library's own gate skipped
    with gc._gate.confirming("send", "AAA=", "f1"):
        gc.graph_post("/me/messages/AAA=/send", {})
    assert [l["verdict"] for l in lines if "verdict" in l][-2:] == ["refused", "confirm"]


def test_the_gate_process_is_not_its_own_client(monkeypatch, tmp_path):
    marker = tmp_path / "enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    monkeypatch.delenv("EA_GRAPH_GATE", raising=False)
    assert client.on()
    monkeypatch.setenv("EA_GRAPH_GATE", "server")
    assert not client.on()


# -- the gate's tree -------------------------------------------------------------
def test_the_tree_the_installer_copies_holds_every_import(tmp_path):
    """The gate runs from a copy of GATE_PATHS alone, on a Python that reads
    no user directory (-I). graph_client must import there: a module it
    reaches outside those paths stops the gate at its start."""
    import re
    import shutil
    import subprocess
    root = Path(__file__).resolve().parent.parent
    script = (root / "deploy" / "enable-graph-gate.sh").read_text()
    paths = re.search(r'^GATE_PATHS="([^"]+)"', script, re.M).group(1).split()
    assert "preprocessor" in paths
    tree = tmp_path / "gate"
    for name in paths:
        shutil.copytree(root / name, tree / name, ignore=shutil.ignore_patterns("__pycache__"))
    ea = tmp_path / "ea"
    (ea / "auth").mkdir(parents=True)
    # What main() loads, then the calls the gate makes for a request and
    # for `info` (a token, the chat token, the API base, the account), so
    # the modules those load on their first call count too.
    code = """
import json, os, sys
tree = sys.argv[1]
sys.path.insert(0, os.path.join(tree, "preprocessor"))
import graph_gate, graph_client, graph_gate_signin
for call in (graph_client.authenticate, graph_client._chat_token, graph_client._api_base,
             graph_client._effective_scopes):
    try:
        call()
    except Exception:
        pass
graph_gate.chat_signin({"EA_GATE_CHAT_SIGNIN": "on"}, graph_client)["signin"].held()
root = os.path.realpath(tree)
print(json.dumps(sorted({os.path.relpath(os.path.realpath(m.__file__), root)
                         for m in list(sys.modules.values())
                         if getattr(m, "__file__", None)
                         and os.path.realpath(m.__file__).startswith(root + os.sep)})))
"""
    # -I drops PYTHONPATH and the user's own packages; PATH stays the wall's.
    env = dict(os.environ, EA_GRAPH_GATE="server", EA_DIR=str(ea), HOME=str(tmp_path))
    got = subprocess.run([sys.executable, "-I", "-c", code, str(tree)],
                         capture_output=True, text=True, cwd="/", env=env, timeout=120)
    assert got.returncode == 0, got.stderr[-800:]
    loaded = json.loads(got.stdout.strip().splitlines()[-1])
    assert "preprocessor/graph_client.py" in loaded
    # The boundary audit compares each of these with the repo's HEAD, so an
    # installed gate older than the code it runs is named until --update.
    import importlib.util
    spec = importlib.util.spec_from_file_location("boundary_audit_gate", root / "scripts" / "boundary-audit.py")
    audit = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("boundary_audit_gate", audit)   # its dataclasses look their module up
    spec.loader.exec_module(sys.modules["boundary_audit_gate"])
    audit = sys.modules["boundary_audit_gate"]
    assert sorted(audit.GATE_FILES) == loaded, (
        "set boundary-audit.py GATE_FILES to the modules the gate runs: " + json.dumps(loaded))


def test_no_test_sees_the_machines_gate():
    """conftest.py points the marker at a path that does not exist, so a
    test on a machine with the gate installed never asks the live gate;
    and the fixed path the owner's own sign-in reads, through its module
    attribute, since no environment variable moves it."""
    assert os.environ["EA_GRAPH_GATE_MARKER"] != client.MARKER
    assert not os.path.exists(os.environ["EA_GRAPH_GATE_MARKER"]) and not client.on()
    assert client.ROOT_MARKER != client.MARKER and not client.installed()


def test_the_root_marker_is_read_whatever_the_environment_says(tmp_path, monkeypatch):
    root = tmp_path / "enabled"
    root.write_text("")
    monkeypatch.setattr(client, "ROOT_MARKER", str(root))
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(tmp_path / "pointed-elsewhere"))
    assert client.installed() and not client.on()
    root.unlink()
    assert not client.installed()


def test_a_marker_that_cannot_be_looked_at_reads_as_installed(tmp_path, monkeypatch):
    """Only a marker that is not there means no gate: one behind a folder
    this process cannot search, or under a path that is not a folder, reads
    as installed, so the owner's own sign-in refuses rather than guesses."""
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "enabled").write_text("")
    shut.chmod(0)
    try:
        monkeypatch.setattr(client, "ROOT_MARKER", str(shut / "enabled"))
        assert client.installed()          # as root the stat succeeds: installed all the same
    finally:
        shut.chmod(0o700)
    afile = tmp_path / "a-file"
    afile.write_text("")
    monkeypatch.setattr(client, "ROOT_MARKER", str(afile / "enabled"))
    assert client.installed()
    real_stat = os.stat

    def refused(path, *a, **kw):
        if str(path) == client.ROOT_MARKER:
            raise PermissionError(13, "made-up refusal")
        return real_stat(path, *a, **kw)
    monkeypatch.setattr(client, "ROOT_MARKER", str(tmp_path / "missing" / "enabled"))
    assert not client.installed()
    monkeypatch.setattr(client.os, "stat", refused)
    assert client.installed()


def test_the_test_hook_patches_the_module_as_it_loads_and_imports_nothing_itself(tmp_path):
    """conftest.py points ROOT_MARKER at a missing path as graph_gate_client
    loads, under either name, without importing it (or `requests`) itself."""
    import subprocess
    here = Path(__file__).resolve().parent
    code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import conftest; "
            "assert 'graph_gate_client' not in sys.modules, 'imported at collection'; "
            "sys.path.insert(0, sys.argv[2]); sys.path.insert(0, sys.argv[3]); "
            "import graph_gate_client as a; from preprocessor import graph_gate_client as b; "
            "print(a.ROOT_MARKER == b.ROOT_MARKER == os.environ['EA_GRAPH_GATE_MARKER'] != a.MARKER)")
    r = subprocess.run([sys.executable, "-c", code, str(here), str(here.parent / "preprocessor"),
                        str(here.parent)], capture_output=True, text=True, timeout=120, cwd=str(tmp_path))
    assert r.returncode == 0 and r.stdout.strip().splitlines()[-1] == "True", r.stderr[-800:]


# -- the owner's passkey -----------------------------------------------------------
import hashlib  # noqa: E402

import graph_gate_passkey as pk  # noqa: E402

ORIGIN, RP = "https://chat.example.org:8444", "chat.example.org"


class Device:
    """A phone with one passkey, made up: signs what a browser would."""

    def __init__(self, origin=ORIGIN, rp=RP):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        self._key = ec.generate_private_key(ec.SECP256R1())
        spki = self._key.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
        self.origin, self.rp = origin, rp
        self.entry = {"id": pk.b64u(os.urandom(16)), "public_key": pk.b64u(spki),
                      "rp_id": rp, "origin": origin, "name": "a phone"}

    def sign(self, challenge, *, flags=0x05, origin=None, kind="webauthn.get", rp=None):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        client = json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin}).encode()
        auth = hashlib.sha256((rp or self.rp).encode()).digest() + bytes([flags]) + (7).to_bytes(4, "big")
        sig = self._key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": self.entry["id"], "authenticator_data": pk.b64u(auth),
                "client_data_json": pk.b64u(client), "signature": pk.b64u(sig)}


def test_a_passkey_proof_is_checked_part_by_part():
    phone, other = Device(), Device()
    keys = pk.load_keys(json.dumps({"keys": [phone.entry, {"id": "x"}, "junk"]}))
    assert [k["id"] for k in keys] == [phone.entry["id"]]
    ch = pk.b64u(os.urandom(32))
    assert pk.verify(phone.sign(ch), ch, keys)["name"] == "a phone"
    bad = {
        "another request": phone.sign(pk.b64u(os.urandom(32))),
        "another address than": phone.sign(ch, origin="https://evil.example.net"),
        "for another address": phone.sign(ch, rp="evil.example.net"),
        "did not check": phone.sign(ch, flags=0x01),          # present, not verified
        "not an answer": phone.sign(ch, kind="webauthn.create"),
        "not installed": other.sign(ch),
    }
    for words, assertion in bad.items():
        with pytest.raises(pk.ProofError, match=words):
            pk.verify(assertion, ch, keys)
    forged = dict(phone.sign(ch), signature=other.sign(ch)["signature"])
    with pytest.raises(pk.ProofError, match="signature"):
        pk.verify(forged, ch, keys)
    with pytest.raises(pk.ProofError):
        pk.verify(None, ch, keys)
    assert re_code(pk.code_of(phone.entry["public_key"]))


def re_code(code):
    import re
    return re.fullmatch(r"[0-9A-F]{4}-[0-9A-F]{4}", code)


def proofed(tmp_path=None, mode=gate_mod.ENFORCE, clock=None):
    phone = Device()
    up, lines = Upstream(), []
    g = gate_mod.Gate(token_for=lambda kind: "tok", send=up, api_base=lambda: G, log=lines.append,
                      mode=mode, passkeys=lambda: pk.load_keys(json.dumps({"keys": [phone.entry]})),
                      tickets_path=str(tmp_path / "tickets.json") if tmp_path else None,
                      **({"clock": clock} if clock else {}))
    return g, up, lines, phone


SEND = f"{G}/me/messages/AAA=/send"
WORD = {"action": "send", "id": "AAA=", "fingerprint": "f1"}    # the caller's word alone


def tap(g, phone, items, **kw):
    ch = g.handle({"op": "challenge", "items": items, **kw}, (1000, 1))
    assert ch["ok"], ch
    return g.handle({"op": "approve", "challenge": ch["challenge"],
                     "assertion": phone.sign(ch["challenge"])}, (1000, 1))


def test_with_a_passkey_the_callers_word_does_not_send():
    g, up, lines, phone = proofed()
    assert g.handle({"op": "info"}, (1000, 1))["passkeys"] == 1
    got = ask(g, "POST", SEND, json={}, confirm=WORD)
    assert got["refused"] and "passkey" in got["why"] and up.calls == []
    assert tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}])["ok"]
    up.answers[("POST", SEND)] = (202, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 202
    assert [l for l in lines if l.get("verdict") == "proof"][0]["drafts"] == 1
    assert next(l for l in lines if l.get("verdict") == "confirm")["proof"] == "passkey"
    # one tap, one send
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["refused"]


@pytest.mark.parametrize("text", ["", "{half", "[]", "{}", '{"keys": null}', '{"keys": [{"id": "x"}]}', "[" * 200000],
                         ids=str.__len__)
def test_a_passkey_file_that_cannot_be_used_sends_nothing(text):
    """It does not count as no passkey installed. Reads go on."""
    g, up, lines, _phone = proofed()
    g._passkeys = lambda: pk.load_keys(text)
    got = ask(g, "POST", SEND, json={}, confirm=WORD)
    assert got["refused"] and "passkey file cannot be used" in got["why"] and up.calls == []
    assert lines[-1]["verdict"] == "refused" and lines[-1]["proof"] == "unknown"
    info = g.handle({"op": "info"}, (1000, 1))
    assert info["passkeys"] == 0 and info["passkeys_unusable"] is True
    got = g.handle({"op": "challenge", "items": [{"id": "AAA=", "fingerprint": "f1"}]}, (1000, 1))
    assert "passkey file cannot be used" in got["why"]
    assert not ask(g, "GET", f"{G}/me/messages/AAA=").get("refused")
    g.mode = gate_mod.OBSERVE
    ask(g, "POST", SEND, json={}, confirm=WORD)
    assert [c["method"] for c in up.calls][-1] == "POST"
    assert [l["verdict"] for l in lines if l.get("proof") == "unknown" and "verdict" in l] == ["refused", "observed"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_the_gate_tells_no_passkey_file_from_one_it_cannot_open(tmp_path):
    path = tmp_path / "passkeys.json"
    assert gate_mod.read_passkeys(str(path)) == []
    path.write_text(json.dumps({"keys": []}))
    assert gate_mod.read_passkeys(str(path)) == []
    path.chmod(0)
    with pytest.raises(OSError):
        gate_mod.read_passkeys(str(path))


def test_a_ticket_is_for_one_draft_and_one_content():
    g, up, _, phone = proofed()
    tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}])
    assert ask(g, "POST", SEND, json={}, confirm=dict(WORD, fingerprint="f2"))["refused"]     # edited after the tap
    other = f"{G}/me/messages/BBB=/send"
    assert ask(g, "POST", other, json={}, confirm={"action": "send", "id": "BBB=", "fingerprint": "f1"})["refused"]
    assert [c for c in up.calls if c["method"] == "POST"] == []


def test_a_failed_send_keeps_its_ticket_for_the_retry():
    g, up, _, phone = proofed()
    tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}])
    up.answers[("POST", SEND)] = (503, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 503
    up.answers[("POST", SEND)] = (202, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 202


def test_a_challenge_is_used_once_and_dies_in_five_minutes():
    now = [1000.0]
    g, _up, lines, phone = proofed(clock=lambda: now[0])
    items = [{"id": "AAA=", "fingerprint": "f1"}]
    ch = g.handle({"op": "challenge", "items": items}, (1000, 1))["challenge"]
    wrong = Device().sign(ch)
    assert g.handle({"op": "approve", "challenge": ch, "assertion": wrong}, (1000, 1))["refused"]
    assert lines[-1]["verdict"] == "refused" and lines[-1]["op"] == "approve"
    assert g.handle({"op": "approve", "challenge": ch, "assertion": phone.sign(ch)}, (1000, 1))["refused"]   # spent
    ch = g.handle({"op": "challenge", "items": items}, (1000, 1))["challenge"]
    now[0] += gate_mod.CHALLENGE_FOR_S + 1
    assert g.handle({"op": "approve", "challenge": ch, "assertion": phone.sign(ch)}, (1000, 1))["refused"]
    assert g.handle({"op": "challenge", "items": []}, (1000, 1))["refused"]
    assert g.handle({"op": "challenge", "items": [{"id": "A"}]}, (1000, 1))["refused"]


def test_a_ticket_dies_and_a_scheduled_one_waits_for_its_time(tmp_path):
    now = [1000.0]
    g, up, _, phone = proofed(tmp_path, clock=lambda: now[0])
    up.answers[("POST", SEND)] = (202, {})
    tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}])
    now[0] += gate_mod.TICKET_FOR_S + 1
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["refused"]
    tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}], send_after=now[0] + 3600)
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["refused"]            # not yet
    now[0] += 3600
    # the gate started again in between: the ticket is in its file
    g2 = gate_mod.Gate(token_for=lambda k: "tok", send=up, api_base=lambda: G, log=lambda l: None,
                       passkeys=lambda: [phone.entry], tickets_path=str(tmp_path / "tickets.json"),
                       clock=lambda: now[0])
    assert ask(g2, "POST", SEND, json={}, confirm=WORD)["status"] == 202
    assert json.loads((tmp_path / "tickets.json").read_text()) == {}


def test_one_tap_covers_each_draft_of_a_send_all_card():
    g, up, _, phone = proofed()
    assert tap(g, phone, [{"id": "AAA=", "fingerprint": "f1"}, {"id": "BBB=", "fingerprint": "f9"}])["drafts"] == 2
    for mid, fp in (("AAA=", "f1"), ("BBB=", "f9")):
        url = f"{G}/me/messages/{mid}/send"
        up.answers[("POST", url)] = (202, {})
        assert ask(g, "POST", url, json={}, confirm={"action": "send", "id": mid, "fingerprint": fp})["status"] == 202


def test_no_passkey_installed_keeps_the_callers_word():
    g, up, lines = make()
    assert g.handle({"op": "challenge", "items": [{"id": "A", "fingerprint": "f"}]}, (1000, 1))["refused"]
    up.answers[("POST", SEND)] = (202, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 202
    assert "proof" not in next(l for l in lines if l.get("verdict") == "confirm")


def test_observe_mode_marks_a_send_with_no_proof():
    g, up, lines, _phone = proofed(mode=gate_mod.OBSERVE)
    up.answers[("POST", SEND)] = (202, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 202
    assert next(l for l in lines if l.get("verdict") == "observed")["proof"] == "none"


def test_the_client_carries_a_tap_to_the_gate(served):
    g, up, _lines = served
    phone = Device()
    g._passkeys = lambda: [phone.entry]
    client._info.update(at=0.0, value=None)
    assert client.needs_proof()
    ch = client.challenge([{"id": "AAA=", "fingerprint": "f1"}])
    assert ch["keys"][0]["rp_id"] == RP
    with pytest.raises(client.GateRefused, match="did not accept"):
        client.approve(ch["challenge"], Device().sign(ch["challenge"]))
    ch = client.challenge([{"id": "AAA=", "fingerprint": "f1"}])
    assert client.approve(ch["challenge"], phone.sign(ch["challenge"]))["drafts"] == 1
    up.answers[("POST", SEND)] = (202, {})
    with client.confirming("send", "AAA=", "f1"):
        assert client.request("POST", SEND, json={}).status_code == 202


# -- a tap in the web chat, and the settings page ------------------------------------
import gate_passkey_page as page_mod  # noqa: E402


def test_the_drafts_a_tap_stands_for():
    confirms = {
        "D1": {"status": "live", "fingerprint": "f1", "message_ts": "w10"},
        "D2": {"status": "live", "fingerprint": "f2", "message_ts": "w11", "email_system": "gmail"},
        "D3": {"status": "consumed", "fingerprint": "f3", "message_ts": "w12"},
        "D4": {"status": "live", "fingerprint": "f4", "message_ts": "w13"},
    }
    batches = {"b1": {"ids": ["D1", "D2", "D3", "D4"], "fingerprints": {"D1": "f1", "D4": "changed"}}}
    f = lambda aid, value, card="w10": page_mod.items_for(aid, value, card, confirms, batches)  # noqa: E731
    assert f("approve_send", {"draft_id": "D1"}) == ([{"id": "D1", "fingerprint": "f1"}], None)
    assert f("approve_send", {"draft_id": "D1"}, card="w99") == ([], None)       # an older card of the draft
    assert f("approve_send", {"draft_id": "D2", "email_system": "gmail"}, card="w11") == ([], None)
    assert f("approve_send", {"draft_id": "D3"}, card="w12") == ([], None)       # already sent
    items, after = f("approve_schedule_send", {"draft_id": "D1", "send_after": "2031-05-06T09:00:00+00:00"})
    from datetime import datetime, timezone
    assert items == [{"id": "D1", "fingerprint": "f1"}]
    assert after == datetime(2031, 5, 6, 9, tzinfo=timezone.utc).timestamp()
    assert f("approve_schedule_send", {"draft_id": "D1", "send_after": "soon"}) == ([], None)
    assert f("approve_bulk_send", "b1") == ([{"id": "D1", "fingerprint": "f1"}], None)   # only what the card listed, unchanged
    assert f("cancel_send", {"draft_id": "D1"}) == ([], None)
    assert f("approve_event", {"e": 1}) == ([], None)


def test_a_tap_asks_the_gate_and_hands_the_answer_on(served, tmp_path, monkeypatch):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))    # tap keeps where the passkeys work there
    g, up, _lines = served
    phone = Device()
    confirms = lambda: {"AAA=": {"status": "live", "fingerprint": "f1", "message_ts": "w1"}}  # noqa: E731
    tap = lambda answer=None, aid="approve_send": page_mod.tap(  # noqa: E731
        aid, {"draft_id": "AAA="}, "w1", answer, confirms=confirms, batches=dict)
    assert tap() is None                      # no passkey installed: the tap goes on as before
    g._passkeys = lambda: [phone.entry]
    client._info.update(at=0.0, value=None)
    assert tap(aid="cancel_send") is None     # not a send
    ask_ = tap()["ask"]
    assert ask_["keys"][0]["origin"] == ORIGIN and ask_["timeout_s"] == 300 and ask_["pass_ok"] is False
    with pytest.raises(ValueError, match="did not accept"):
        tap({"challenge": ask_["challenge"], "assertion": Device().sign(ask_["challenge"])})
    ask_ = tap()["ask"]
    assert tap({"challenge": ask_["challenge"], "assertion": phone.sign(ask_["challenge"])}) is None
    up.answers[("POST", SEND)] = (202, {})
    with client.confirming("send", "AAA=", "f1"):
        assert client.request("POST", SEND, json={}).status_code == 202


def test_the_settings_page_keeps_a_request_and_installs_nothing(served, tmp_path, monkeypatch):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path))
    phone = Device()
    fe = type("FE", (), {"owner_id": "owner"})()
    page = page_mod.PasskeySettings(fe)
    got = page.get()
    assert got["gate"] is True and got["passkeys"] == 0 and got["pending"] is None and got["command"].startswith("sudo ")
    client_data = pk.b64u(json.dumps({"type": "webauthn.create", "challenge": got["challenge"], "origin": ORIGIN}).encode())
    body = {"id": phone.entry["id"], "public_key": phone.entry["public_key"], "alg": -7,
            "client_data_json": client_data, "rp_id": RP}
    out = page.save(body)
    assert out["pending"]["code"] == pk.code_of(phone.entry["public_key"]) and out["passkeys"] == 0
    held = json.loads((tmp_path / page_mod.PENDING).read_text())
    assert pk.clean_key(held)["origin"] == ORIGIN and (tmp_path / page_mod.PENDING).stat().st_mode & 0o777 == 0o600
    for wrong in ({**body, "alg": -257}, {**body, "rp_id": "evil.example.net"}, {**body, "public_key": pk.b64u(b"junk")},
                  {**body, "client_data_json": pk.b64u(b'{"type":"webauthn.get","origin":"%s"}' % ORIGIN.encode())}, "x"):
        with pytest.raises(ValueError):
            page.save(wrong)


# -- the day pass ---------------------------------------------------------------------
def passed(tmp_path=None, hours=12.0, clock=None):
    """A gate with one passkey and a day pass of `hours`."""
    phone = Device()
    up, lines = Upstream(), []
    g = gate_mod.Gate(token_for=lambda kind: "tok", send=up, api_base=lambda: G, log=lines.append,
                      passkeys=lambda: [phone.entry], pass_s=hours * 3600,
                      tickets_path=str(tmp_path / "tickets.json") if tmp_path else None,
                      **({"clock": clock} if clock else {}))
    return g, up, lines, phone


def signed_tap(g, phone, items, **kw):
    ch = g.handle({"op": "challenge", "items": items, **kw}, (1000, 1))["challenge"]
    return g.handle({"op": "approve", "challenge": ch, "assertion": phone.sign(ch)}, (1000, 1))


def pass_tap(g, value, items, **kw):
    ch = g.handle({"op": "challenge", "items": items, **kw}, (1000, 1))["challenge"]
    return ch, g.handle({"op": "pass", "challenge": ch, "pass": value}, (1000, 1))


ONE, TWO = [{"id": "AAA=", "fingerprint": "f1"}], [{"id": "BBB=", "fingerprint": "f2"}]
SEND2 = f"{G}/me/messages/BBB=/send"


def test_one_signed_tap_gives_a_pass_and_the_next_send_needs_no_signature(tmp_path):
    g, up, lines, phone = passed(tmp_path)
    assert g.handle({"op": "info"}, (1000, 1))["pass_hours"] == 12
    first = signed_tap(g, phone, ONE)
    value = first["pass"]
    assert first["ok"] and len(value) >= 40 and first["pass_until"] > 0
    up.answers[("POST", SEND)] = (202, {})
    up.answers[("POST", SEND2)] = (202, {})
    assert ask(g, "POST", SEND, json={}, confirm=WORD)["status"] == 202
    # the next draft: the pass, no signature
    _ch, got = pass_tap(g, value, TWO)
    assert got == {"ok": True, "drafts": 1}
    assert ask(g, "POST", SEND2, json={}, confirm={"action": "send", "id": "BBB=", "fingerprint": "f2"})["status"] == 202
    proofs = [l["proof"] for l in lines if l.get("verdict") == "confirm"]
    assert proofs == ["passkey", "pass"]
    assert [l["why"] for l in lines if l.get("op") == "pass"] == ["the owner's day pass"]
    # the pass is in no log line and in no file of the gate's: only its hash is kept, in memory
    assert value not in json.dumps(lines) and value not in (tmp_path / "tickets.json").read_text()
    assert value not in repr(vars(g))
    assert hashlib.sha256(value.encode()).hexdigest() in g._passes


def test_without_the_pass_a_send_still_needs_the_device():
    g, up, _lines, phone = passed()
    signed_tap(g, phone, ONE)
    # a process with no pass: the caller's word, a made-up pass, the hash itself
    assert ask(g, "POST", SEND2, json={}, confirm={"action": "send", "id": "BBB=", "fingerprint": "f2"})["refused"]
    ch, got = pass_tap(g, "x" * 43, TWO)
    assert got["ended"] and got["refused"]
    assert pass_tap(g, next(iter(g._passes)), TWO)[1]["ended"]
    assert pass_tap(g, None, TWO)[1]["ended"]
    assert ask(g, "POST", SEND2, json={}, confirm={"action": "send", "id": "BBB=", "fingerprint": "f2"})["refused"]
    # the refused pass left the challenge for the device to sign
    assert g.handle({"op": "approve", "challenge": ch, "assertion": phone.sign(ch)}, (1000, 1))["ok"]
    assert [c for c in up.calls if c["method"] == "POST"] == []


def test_a_pass_ends_with_its_hours_and_with_the_gate(tmp_path):
    now = [1000.0]
    g, _up, _lines, phone = passed(tmp_path, hours=12, clock=lambda: now[0])
    value = signed_tap(g, phone, ONE)["pass"]
    now[0] += 12 * 3600 - 5
    assert pass_tap(g, value, TWO)[1]["ok"]
    now[0] += 10
    assert pass_tap(g, value, TWO)[1]["ended"]
    # a new gate process (a restart, a passkey removed with --passkey-remove): no pass lives
    value = signed_tap(g, phone, ONE)["pass"]
    g2 = gate_mod.Gate(token_for=lambda k: "tok", send=Upstream(), api_base=lambda: G, log=lambda l: None,
                       passkeys=lambda: [phone.entry], pass_s=12 * 3600,
                       tickets_path=str(tmp_path / "tickets.json"), clock=lambda: now[0])
    assert pass_tap(g2, value, TWO)[1]["ended"]
    # the keys are gone while the gate runs: no pass is taken
    g._passkeys = lambda: []
    assert g.handle({"op": "pass", "challenge": "x", "pass": value}, (1000, 1))["refused"]


def test_a_scheduled_send_is_never_given_under_a_pass():
    now = [1000.0]
    g, _up, _lines, phone = passed(clock=lambda: now[0])
    value = signed_tap(g, phone, ONE)["pass"]
    later = now[0] + 3600
    _ch, got = pass_tap(g, value, TWO, send_after=later)
    assert got["ended"]
    # and a signed Schedule tap gives no pass
    assert "pass" not in signed_tap(g, phone, TWO, send_after=later)


def test_zero_hours_is_a_signature_for_every_send():
    g, _up, _lines, phone = passed(hours=0)
    first = signed_tap(g, phone, ONE)
    assert first["ok"] and "pass" not in first
    assert pass_tap(g, "x" * 43, TWO)[1]["ended"]
    assert g.handle({"op": "info"}, (1000, 1))["pass_hours"] == 0


def test_a_pass_challenge_is_spent_once_and_an_old_one_is_refused():
    now = [1000.0]
    g, _up, _lines, phone = passed(clock=lambda: now[0])
    value = signed_tap(g, phone, ONE)["pass"]
    ch, got = pass_tap(g, value, TWO)
    assert got["ok"]
    again = g.handle({"op": "pass", "challenge": ch, "pass": value}, (1000, 1))
    assert again["refused"] and "ended" not in again
    ch = g.handle({"op": "challenge", "items": TWO}, (1000, 1))["challenge"]
    now[0] += gate_mod.CHALLENGE_FOR_S + 1
    assert g.handle({"op": "pass", "challenge": ch, "pass": value}, (1000, 1))["refused"]


def test_a_tap_with_the_day_pass_through_the_client_and_the_tap_logic(served):
    g, up, lines = served
    phone = Device()
    g._passkeys = lambda: [phone.entry]
    g._pass_s = 12 * 3600
    client._info.update(at=0.0, value=None)
    rows = {"AAA=": {"status": "live", "fingerprint": "f1", "message_ts": "w1"},
            "BBB=": {"status": "live", "fingerprint": "f2", "message_ts": "w2"}}
    tap = lambda did, card, answer=None, aid="approve_send", **v: page_mod.tap(  # noqa: E731
        aid, {"draft_id": did, **v}, card, answer, confirms=lambda: rows, batches=dict)
    ask_ = tap("AAA=", "w1")["ask"]
    assert ask_["pass_ok"] is True
    granted = tap("AAA=", "w1", {"challenge": ask_["challenge"], "assertion": phone.sign(ask_["challenge"])})
    value = granted["grant"]["pass"]
    assert set(granted) == {"grant"} and granted["grant"]["pass_until"] > 0
    # the second draft: the pass in place of a signature
    ask_ = tap("BBB=", "w2")["ask"]
    assert tap("BBB=", "w2", {"challenge": ask_["challenge"], "pass": value}) is None
    up.answers[("POST", SEND2)] = (202, {})
    with client.confirming("send", "BBB=", "f2"):
        assert client.request("POST", SEND2, json={}).status_code == 202
    # a wrong pass: the app is told it ended, and signs the request it holds
    ask_ = tap("AAA=", "w1")["ask"]
    assert tap("AAA=", "w1", {"challenge": ask_["challenge"], "pass": "y" * 43}) == {"ended": True}
    assert tap("AAA=", "w1", {"challenge": ask_["challenge"], "assertion": phone.sign(ask_["challenge"])})["grant"]["pass"] != value
    # a scheduled send says the pass cannot answer it
    assert tap("AAA=", "w1", aid="approve_schedule_send", send_after="2031-05-06T09:00:00+00:00")["ask"]["pass_ok"] is False
    # nothing of the client's or the page's keeps a pass
    assert value not in repr(vars(client)) and value not in repr(vars(page_mod)) and value not in json.dumps(lines)


def test_a_marker_that_cannot_be_read_still_sends_the_process_to_the_gate(tmp_path, monkeypatch):
    """Only a missing marker reads as no gate: a permission error or a path
    through a file reads as a gate, so the process is refused, not sent to
    Microsoft with its own token."""
    monkeypatch.delenv("EA_GRAPH_GATE", raising=False)
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(tmp_path / "missing"))
    assert not client.on()
    a_file = tmp_path / "file"
    a_file.write_text("x")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(a_file / "marker"))
    assert client.on()
    shut = tmp_path / "shut"
    shut.mkdir()
    (shut / "marker").write_text("x")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(shut / "marker"))
    assert client.on()
    shut.chmod(0)
    try:
        if os.geteuid() != 0:
            assert client.on()
    finally:
        shut.chmod(0o700)
    monkeypatch.setenv("EA_GRAPH_GATE", "server")
    assert not client.on()
