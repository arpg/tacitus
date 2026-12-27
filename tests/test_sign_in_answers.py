"""How a Microsoft sign-in reads an answer (graph_client._identity_client):
as MSAL's own HTTP client does, up to a size limit. A small server on this
computer stands for Microsoft's login host; every token is made up."""
import base64
import contextlib
import gzip
import http.server
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import msal
import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import graph_client as gc  # noqa: E402
import graph_gate as gate_mod  # noqa: E402
import http_answer  # noqa: E402
from http_answer import TooLarge  # noqa: E402

AUTHORITY = "https://login.microsoftonline.com/organizations"
SCOPES = ["Mail.Read"]
CONFIG, TOKEN, ALIASES = "/v2.0/.well-known/openid-configuration", "/oauth2/v2.0/token", "/discovery/instance"
OVER = b'{"made_up": "' + b"x" * gc.IDENTITY_MAX_ANSWER + b'"}'


def _b64(value) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def _tokens(name="new", **more) -> dict:
    return {"token_type": "Bearer", "scope": "Mail.Read", "expires_in": 3600, "access_token": f"made-up-{name}",
            "refresh_token": "made-up-refresh", "client_info": _b64({"uid": "u", "utid": "t"}),
            "id_token": "e30." + _b64({"aud": "made-up", "iss": AUTHORITY, "iat": 0, "exp": 2 ** 40, "oid": "u",
                                       "tid": "t", "preferred_username": "robin@example.test"}) + ".x", **more}


def page(body, *, encoding="", chunked=False, short=0, status="200 OK"):
    """One answer, as bytes; `short` of its last bytes never come."""
    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    if encoding == "gzip":
        body = gzip.compress(body)
    head = f"HTTP/1.1 {status}\r\nConnection: close\r\nContent-Type: application/json\r\n"
    head += f"Content-Encoding: {encoding}\r\n" if encoding else ""
    if chunked:
        head += "Transfer-Encoding: chunked\r\n\r\n"
        body = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in
                        (body[i:i + 700] for i in range(0, len(body), 700))) + b"0\r\n\r\n"
    else:
        head += f"Content-Length: {len(body)}\r\n\r\n"
    return (head.encode() + body)[:-short or None]


@pytest.fixture
def host(monkeypatch):
    """The stand-in: `pages` holds what it answers, by the end of the path,
    and `asked` the requests. Each request to any address goes to it."""
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    base = AUTHORITY + "/oauth2/v2.0"
    it = SimpleNamespace(asked=[], hold=threading.Event(), pages={
        CONFIG: page({"authorization_endpoint": base + "/authorize", "token_endpoint": base + "/token",
                      "issuer": "https://login.microsoftonline.com/{tenantid}/v2.0"}),
        ALIASES: page({"tenant_discovery_endpoint": AUTHORITY + CONFIG, "metadata": []}),
        TOKEN: page(_tokens())})

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            end = next(e for e in it.pages if self.path.split("?")[0].endswith(e))
            it.asked.append((end, self.headers.get("Accept-Encoding")))
            self.close_connection = True
            if it.pages[end] is None:
                it.hold.wait(20)
                return
            try:
                self.wfile.write(it.pages[end])
            except OSError:
                pass
        do_GET = do_POST = _answer

        def log_message(self, *_a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    it.base = "http://127.0.0.1:%d" % server.server_port
    send = requests.adapters.HTTPAdapter.send

    def here(self, request, **kw):
        request.url = it.base + request.path_url
        return send(self, request, **kw)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", here)
    monkeypatch.setattr(msal, "PublicClientApplication", msal.application.PublicClientApplication)
    monkeypatch.setattr(gc, "AUTHORITY", AUTHORITY)
    monkeypatch.setattr(gc, "GRAPH_CLIENT_SECRET", "")
    yield it
    it.hold.set()
    server.shutdown()
    server.server_close()


def _cache(**more):
    """A sign-in made two hours ago: its access token is past its end."""
    cache = msal.SerializableTokenCache()
    cache.add({"client_id": "made-up", "scope": SCOPES, "token_endpoint": AUTHORITY + TOKEN,
               "response": _tokens("old", **more)}, now=time.time() - 7200)
    return cache


def ours(**kw):
    return gc._build_app("made-up", cache=_cache(), **kw)


def msals_own(**kw):
    return msal.application.PublicClientApplication("made-up", authority=AUTHORITY, token_cache=_cache(), **kw)


def renew(app):
    return app.acquire_token_silent(SCOPES, account=app.get_accounts()[0])


@pytest.mark.parametrize("form", [{}, {"encoding": "gzip"}, {"chunked": True}, {"encoding": "gzip", "chunked": True}],
                         ids=["plain", "gzip", "chunked", "chunked gzip"])
def test_a_sign_in_is_renewed(host, form):
    host.pages[CONFIG] = page(host.pages[CONFIG].split(b"\r\n\r\n", 1)[1], **form)
    host.pages[TOKEN] = page(_tokens(), **form)
    assert renew(ours())["access_token"] == "made-up-new"
    assert {end for end, _ in host.asked} >= {CONFIG, TOKEN}
    assert {encoding for _, encoding in host.asked} == {"gzip, deflate"}


def test_a_refused_sign_in_is_still_a_refusal(host):
    host.pages[TOKEN] = page({"error": "invalid_grant", "error_description": "made up"}, status="400 Bad Request")
    app = ours()
    assert renew(app) is None
    assert app.acquire_token_silent_with_error(SCOPES, app.get_accounts()[0])["error"] == "invalid_grant"


def test_the_client_is_as_msals_own(host, monkeypatch):
    """The session that makes one request is as the one MSAL keeps."""
    made, within = [], http_answer.within

    @contextlib.contextmanager
    def seen(*a, **kw):
        with within(*a, **kw) as web:
            made.append((web, a))
            yield web
    monkeypatch.setattr(http_answer, "within", seen)
    client, own = gc._identity_client(), msals_own(timeout=gc.IDENTITY_TIMEOUT_S).http_client
    client.get(AUTHORITY + CONFIG)
    (mine, (seconds,)), = made
    assert seconds == gc.IDENTITY_ANSWER_S
    own = getattr(own, "http_client", own)
    assert isinstance(own, requests.Session)

    def settings(client):
        return (client.verify, client.proxies or None, client.trust_env, client.cert, client.max_redirects,
                {scheme: a.max_retries.total for scheme, a in client.adapters.items()})
    assert settings(mine) == settings(own)
    assert client.request.keywords == own.request.keywords == {"timeout": gc.IDENTITY_TIMEOUT_S}


@pytest.mark.parametrize("bad", [
    None, "no connection", page({}, short=1), page({}, chunked=True, short=8), page(b"not made of json"),
    page({}).replace(b"Content-Type", b"Content-Encoding: gzip\r\nContent-Type"), page({}, status="503 No Service")],
    ids=["no answer in time", "no connection", "a short body", "a short chunk", "not json", "not gzip", "a 503"])
@pytest.mark.parametrize("where", [CONFIG, TOKEN], ids=["the addresses", "the token"])
def test_an_error_is_of_the_kind_msals_own_client_gives(host, bad, where):
    """The same kind, after the same requests."""
    def meet(make):
        host.pages, host.base = dict(pages), base
        app = None if where == CONFIG else make(timeout=1 if bad is None else 20)
        host.pages[where] = bad
        if bad == "no connection":
            host.base = "http://127.0.0.1:1"
        host.asked.clear()
        with pytest.raises(Exception) as caught:
            renew(app or make(timeout=1 if bad is None else 20))
        return caught.type, [end for end, _ in host.asked]
    pages, base = host.pages, host.base
    assert meet(ours) == meet(msals_own)


@pytest.mark.parametrize("form", [{}, {"chunked": True}, {"encoding": "gzip"}], ids=["plain", "chunked", "gzip"])
def test_an_answer_has_a_size_limit(host, form):
    app = ours()
    host.pages[TOKEN] = page(OVER, **form)
    with pytest.raises(TooLarge, match="larger than the limit of 1 MB"):
        renew(app)
    host.pages[CONFIG] = page(OVER, **form)
    with pytest.raises(TooLarge):
        ours()


def test_an_early_renewal_that_meets_the_limit_keeps_the_token(host):
    app = gc._build_app("made-up", cache=_cache(expires_in=90000, refresh_in=60))
    host.pages[TOKEN] = page(OVER)
    assert renew(app)["access_token"] == "made-up-old"
    assert host.asked[-1][0] == TOKEN


@pytest.fixture
def signed_in(host, monkeypatch, tmp_path):
    """graph_client with a sign-in to renew, and an answer over the limit."""
    app = ours()
    host.pages[TOKEN] = page(OVER)
    monkeypatch.setattr(gc, "_app", app)
    monkeypatch.setattr(gc._gate, "on", lambda: False)
    monkeypatch.setattr(gc, "_effective_scopes", lambda: SCOPES)
    monkeypatch.setattr(gc._retry, "STATE_FILE", tmp_path / "circuit-breakers.json")
    monkeypatch.setattr(gc, "CACHE_FILE", tmp_path / "msal_token_cache.json")
    gc._breakers.clear()
    yield host
    gc._breakers.clear()


def test_the_limit_is_no_missing_sign_in(signed_in, monkeypatch):
    import sentinel
    waits = []
    monkeypatch.setattr(gc.time, "sleep", waits.append)
    signed_in.asked.clear()
    with pytest.raises(TooLarge) as caught:
        gc.graph_get("/me/messages")
    assert sentinel.GRAPH_SIGN_IN_MARKER not in str(caught.value)
    assert gc.failure_line(caught.value) is None           # "try again" would not help
    assert [end for end, _ in signed_in.asked].count(TOKEN) == 1 and waits == []


@pytest.mark.parametrize("error", [requests.exceptions.ReadTimeout, requests.exceptions.ConnectionError])
def test_a_sign_in_that_does_not_answer_is_not_gone(error):
    def token(_kind="mail"):
        raise error("made up")
    held = {"username": "robin@example.test"}
    g = gate_mod.Gate(token_for=token, send=lambda *a, **kw: (200, {}, b"{}"), log=lambda line: None,
                      api_base=lambda: "https://graph.microsoft.com/v1.0", account=token, held=lambda: held)
    info = g.handle({"op": "info"}, (1000, 1))
    assert info["signed_in"] is True and "made up" in info["why"]
    with pytest.raises(error):
        g._token("mail")
    held.clear()
    with pytest.raises(gate_mod.Refused) as caught:
        g._token("mail")
    assert caught.value.status == 401


def test_the_gate_does_not_say_its_sign_in_is_gone(signed_in):
    sent, lines = [], []
    g = gate_mod.Gate(token_for=lambda _kind: gc.authenticate(), send=lambda *a, **kw: sent.append(a),
                      api_base=lambda: "https://graph.microsoft.com/v1.0", log=lines.append, per_hour=1,
                      account=lambda: {"account": gc.authenticate() and "robin@example.test"},
                      held=lambda: {"username": "robin@example.test"})
    base = "https://graph.microsoft.com/v1.0/me/messages/AAA"
    a_send = {"method": "POST", "url": base + "/send", "confirm": {
        "action": "send", "id": "AAA", "fingerprint": "made-up"}}
    # A delete and a send read the message first. A send that stops there is
    # not counted and is no line of the log: the second one meets no limit.
    for ask in ({"method": "GET", "url": base}, {"method": "DELETE", "url": base}, a_send, a_send):
        got = g.handle({"op": "request", **ask}, (1000, 1))
        assert got["status"] == 413 and "refused" not in got and "limit of 1 MB" in got["why"]
    info = g.handle({"op": "info"}, (1000, 1))
    assert info["signed_in"] is True and "limit of 1 MB" in info["why"]
    assert sent == [] and lines == [] and not g._sends


@pytest.mark.parametrize("holds", [True, False], ids=["an account to renew", "no account"])
def test_the_running_gate_knows_a_sign_in_by_its_cache(host, monkeypatch, tmp_path, holds):
    """With no account, the answer over the limit is the list MSAL asks for
    when it looks for one."""
    cache = _cache() if holds else msal.SerializableTokenCache()
    monkeypatch.setattr(gc, "_cache", cache)
    monkeypatch.setattr(gc, "_app", gc._build_app("made-up", cache=cache))
    monkeypatch.setattr(gc, "CACHE_FILE", tmp_path / "msal_token_cache.json")
    host.pages[TOKEN if holds else ALIASES] = page(OVER)
    monkeypatch.setenv("EA_GRAPH_GATE", "")              # main sets this and the next one
    monkeypatch.setattr(gc._owner_trust, "token_file_mode", gc._owner_trust.token_file_mode)
    monkeypatch.setenv("EA_GATE_LOG", str(tmp_path / "gate.log"))
    monkeypatch.setenv("EA_GATE_TICKETS", str(tmp_path / "tickets.json"))
    got = {}

    def serve(gate, *_a):
        got["info"] = gate.handle({"op": "info"}, (1000, 1))
        got["read"] = gate.handle({"op": "request", "method": "GET",
                                   "url": "https://graph.microsoft.com/v1.0/me/messages/AAA"}, (1000, 1))
        return SimpleNamespace(serve_forever=lambda: None, server_close=lambda: None)
    monkeypatch.setattr(gate_mod, "serve", serve)
    assert gate_mod.main() == 0
    assert got["info"]["signed_in"] is holds and "limit of 1 MB" in got["info"]["why"]
    assert got["read"]["status"] == (413 if holds else 401)


def test_the_sign_in_at_the_computer_has_the_client_too(host, monkeypatch):
    class Stop(Exception):
        pass
    made = []

    def app(*_a, **kw):
        made.append(kw["http_client"])
        raise Stop
    monkeypatch.setattr(msal, "PublicClientApplication", app)
    monkeypatch.setattr(gc, "_patch_wsl_browser", lambda: None)
    monkeypatch.setattr(gc, "GRAPH_AUTH_METHOD", "device_code")
    with pytest.raises(Stop):
        gc._interactive_seed(SCOPES)
    host.pages["/big"] = page(OVER)
    with pytest.raises(TooLarge):
        made[0].get("https://login.microsoftonline.com/big")
