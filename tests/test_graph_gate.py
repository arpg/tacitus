"""The Graph gate (docs/SECURITY.md, The Graph gate): the list, the gate's
own checks, the wire, and graph_client with the gate installed. Every name,
address and id here is made up."""
import base64
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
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

    def __call__(self, method, url, *, headers=None, params=None, json=None, data=None, timeout=30):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params,
                           "json": json, "data": data})
        status, body = self.answers.get((method, url), (200, {"ok": True}))
        return status, {"Content-Type": "application/json", "Set-Cookie": "no"}, json_bytes(body)


def json_bytes(obj) -> bytes:
    return json.dumps(obj).encode()


def make(mode=gate_mod.ENFORCE, **kw):
    up, lines = Upstream(), []
    g = gate_mod.Gate(token_for=lambda kind: f"tok-{kind}", send=up, api_base=lambda: G,
                      log=lines.append, mode=mode, account=lambda: {"account": "owner@example.org"}, **kw)
    return g, up, lines


def ask(g, method, url, **kw):
    return g.handle({"op": "request", "method": method, "url": url, **kw}, (1000, 42))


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


def test_no_sign_in_is_said_plainly():
    def none(_kind):
        raise RuntimeError("Graph token expired")
    g = gate_mod.Gate(token_for=none, send=Upstream(), api_base=lambda: G, log=lambda l: None)
    got = ask(g, "GET", f"{G}/me/messages")
    assert got["refused"] and got["status"] == 401 and "sign-in" in got["why"]


# -- the wire, and graph_client with the gate installed -------------------------
# The gate knows its caller by SO_PEERCRED, which Linux alone has: the gate
# is a Linux feature (docs/SECURITY.md), and so are the tests of its socket.
needs_peer_cred = pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"),
                                     reason="the gate reads its caller's uid with SO_PEERCRED (Linux)")


@pytest.fixture
def sock_path():
    """A socket path every platform accepts: macOS allows 104 bytes for one,
    and a test's own temporary directory there is longer than that."""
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
    for name in ("get", "post", "patch", "delete", "request"):
        monkeypatch.setattr(gc.requests, name, no_network)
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
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import graph_gate, graph_client; "
            "print(graph_client.__file__)")
    # -I drops PYTHONPATH and the user's own packages; PATH stays the wall's.
    env = dict(os.environ, EA_GRAPH_GATE="server", EA_DIR=str(ea), HOME=str(tmp_path))
    got = subprocess.run([sys.executable, "-I", "-c", code, str(tree / "preprocessor")],
                         capture_output=True, text=True, cwd="/", env=env, timeout=60)
    assert got.returncode == 0, got.stderr[-800:]
    assert got.stdout.strip().startswith(str(tree))


def test_no_test_sees_the_machines_gate():
    """conftest.py points the marker at a path that does not exist, so a
    test on a machine with the gate installed never asks the live gate."""
    assert os.environ["EA_GRAPH_GATE_MARKER"] != client.MARKER
    assert not os.path.exists(os.environ["EA_GRAPH_GATE_MARKER"]) and not client.on()
