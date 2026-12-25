"""Browser boundary and real form flow. No external site is submitted."""
import base64
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from urllib3 import HTTPHeaderDict

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import web_browser as W


def test_plans_cannot_smuggle_code_or_submission_into_preview():
    for plan in ["{}", '[{"action":"evaluate","selector":"body","value":"fetch(x)"}]',
                 '[{"action":"click","selector":"button"}]',
                 '[{"action":"fill","selector":"input","value":4}]',
                 '[{"action":"fill","selector":"input","label":"x","value":"x"}]',
                 '[{"action":"fill","selector":"input","value":"x","javascript":"x"}]']:
        with pytest.raises(ValueError):
            W.parse_actions(plan, "fill")
    with pytest.raises(ValueError):
        W.parse_actions('[{"action":"check","label":"Yes"}]', "read")


def test_upload_refuses_links_parent_swaps_and_files_outside_roots(tmp_path, monkeypatch):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    other = tmp_path / "private"
    other.mkdir()
    secret = other / "token"
    secret.write_text("private")
    monkeypatch.setattr(W.M, "_allowed_roots", lambda: [allowed])
    normal = allowed / "proposal.txt"
    normal.write_text("proposal")
    assert W.upload_file(str(normal))["buffer"] == b"proposal"
    (allowed / "file-link").symlink_to(secret)
    (allowed / "parent-link").symlink_to(other, target_is_directory=True)
    os.link(secret, allowed / "hard-link")
    for path in [secret, allowed / "file-link", allowed / "parent-link" / "token", allowed / "hard-link"]:
        with pytest.raises((ValueError, OSError)):
            W.upload_file(str(path))


def paused(url, method="GET", body=None, **headers):
    """The browser's event for one request (Fetch.requestPaused)."""
    request = {"url": url, "method": method, "headers": headers}
    if body is not None:
        request |= {"hasPostData": True, "postDataEntries": [{"bytes": base64.b64encode(body).decode()}]}
    return {"requestId": "1", "resourceType": "Document", "request": request}


class Reply:
    """A server's answer, as urllib3 gives it."""
    def __init__(self, body=b"", status=200, headers=()):
        self.status, self.headers, self.body = status, HTTPHeaderDict(headers), body

    def read1(self, size):
        body, self.body = self.body, b""
        return body


def connect_to(monkeypatch, answer, trace=None):
    """Put `answer(verb, target, body, headers)` in the place of the sites."""
    class Connection:
        def __init__(self, host, port, **settings):
            self.at = (host, port, settings)
        def connect(self):
            if trace is not None:
                trace.append(self.at)
        def request(self, verb, target, body, headers, preload_content):
            self.reply = answer(verb, target, body, headers)
        def getresponse(self):
            return self.reply
        def close(self):
            pass
    monkeypatch.setattr(W.F, "CONNECTIONS", {"http": Connection, "https": Connection})


def test_route_blocks_private_redirect_target_before_any_connection(monkeypatch):
    calls = []
    connect_to(monkeypatch, None, calls)
    for url in ["http://127.0.0.1/", "http://169.254.169.254/", "http://100.64.0.1/", "file:///etc/passwd"]:
        blocked = []
        assert W.route_handler(blocked)(paused(url))[0] == "Fetch.failRequest" and blocked
    assert not calls


def test_a_tracker_request_is_dropped_before_it_leaves_and_never_logged(monkeypatch):
    logged = []
    monkeypatch.setattr(W.F, "validate_url", lambda url: pytest.fail(f"validated {url}"))
    monkeypatch.setattr(W.F, "_log_event", lambda *a, **k: logged.append((a, k)))
    for url in ["https://www.google-analytics.com/g/collect?v=2&tid=G-X",
                "https://stats.g.doubleclick.net/g/collect?v=2",
                "https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js",
                "https://www.googletagmanager.com/gtag/js?id=G-X",
                "https://analytics.google.com/g/collect?v=2"]:
        blocked = []
        assert W.route_handler(blocked)(paused(url))[0] == "Fetch.failRequest" and blocked == [], url
    assert logged == []
    for url in ["https://docs.google.com/forms/d/e/x/viewform", "https://www.google.com/recaptcha/api.js",
                "https://notdoubleclick.net.example/", "https://example.org/?u=doubleclick.net"]:
        assert not W.is_tracker(url), url


def test_route_pins_dns_disables_proxy_and_preserves_post(monkeypatch):
    trace = []
    logged = []
    monkeypatch.setattr(W.F, "_log_event", lambda event, **k: logged.append((event, k.get("url"))))

    def validate(url):
        if "127.0.0.1" in url:
            raise W.F.BlockedURL("127.0.0.1 is a loopback address")
        return {"url": url, "scheme": "https", "host": "public.example", "port": 443,
                "ips": ["8.8.8.8"], "addrinfo": ["pinned"]}
    monkeypatch.setattr(W.F, "validate_url", validate)

    @contextmanager
    def pinned(host, addresses):
        trace.append((host, addresses))
        yield
        trace.append("unpin")
    monkeypatch.setattr(W.F, "pinned_dns", pinned)

    set_twice = [("Set-Cookie", "a=1"), ("Set-Cookie", "b=2")]
    reply = {"body": b"body", "headers": [("X-Kept", "yes"), ("Content-Encoding", "gzip"), *set_twice]}

    def site(verb, target, body, headers):
        assert (verb, target, body) == ("POST", "/", b"answer=yes")
        assert headers["cookie"] == "ephemeral=yes" and "host" not in headers
        return Reply(**reply)
    connect_to(monkeypatch, site, trace)
    event = paused("https://public.example", "POST", b"answer=yes", host="attacker", cookie="ephemeral=yes")
    cookies = [{"name": "Set-Cookie", "value": "a=1"}, {"name": "Set-Cookie", "value": "b=2"}]
    blocked = []
    answer = W.route_handler(blocked)
    assert answer(event) == ("Fetch.fulfillRequest", {
        "responseCode": 200, "responseHeaders": [{"name": "X-Kept", "value": "yes"}, *cookies],
        "body": base64.b64encode(b"body").decode()})
    # The connection is made to the checked host while its addresses are pinned.
    pin, (host, port, settings), unpin = trace
    assert (pin, host, port, unpin) == (("public.example", ["pinned"]), "public.example", 443, "unpin")
    assert settings["cert_reqs"] == "CERT_REQUIRED" and Path(settings["ca_certs"]).is_file()
    # A redirect goes back to the browser with a target that has one
    # reading, and the request that follows it is checked like any other.
    reply = {"status": 302, "headers": [*set_twice, ("Location", "http://127.0.0.1/a b")]}
    assert answer(event) == ("Fetch.fulfillRequest", {
        "responseCode": 302, "responseHeaders": [*cookies, {"name": "Location", "value": "http://127.0.0.1/a%20b"}],
        "body": ""})
    assert not blocked
    assert answer(paused("http://127.0.0.1/a%20b"))[0] == "Fetch.failRequest" and "loopback" in blocked[0]["error"]
    for target in ("file:///etc/passwd", "https://name@public.example/", "https://public.example:0/"):
        reply = {"status": 302, "headers": {"Location": target}}
        assert answer(event)[0] == "Fetch.failRequest" and logged[-1] == ("blocked", "https://public.example")
    # A request whose data the browser holds back is not sent without it.
    event["request"]["postDataEntries"].append({})
    assert answer(event)[0] == "Fetch.failRequest" and "data" in blocked[-1]["error"]


def test_mediator_runs_browser_as_resident_with_no_owner_environment(tmp_path, monkeypatch):
    import mail_mediator as MM
    queue = tmp_path / "queue"
    queue.mkdir()
    monkeypatch.setattr(MM.M, "QUEUE", queue)
    monkeypatch.setattr(MM.M, "EA_DIR", tmp_path)
    monkeypatch.setattr(MM, "AUDIT", tmp_path / "audit")
    monkeypatch.setattr(MM, "ASYNC_TOOLS", set())
    monkeypatch.setenv("OWNER_SECRET", "must-not-cross")
    monkeypatch.setenv(W.G.TOKEN_ENV, "must-not-forward-an-approval")
    monkeypatch.setattr(MM.pwd, "getpwnam", lambda name: SimpleNamespace(pw_dir="/home/ea-bot"))
    seen = []
    def child(cmd, **kw):
        seen.append((cmd, kw))
        return SimpleNamespace(stdout='{"ok":true}', stderr="", returncode=0)
    monkeypatch.setattr(MM.subprocess, "run", child)
    req = queue / "req-browser.json"
    req.write_text(json.dumps({"tool": "web_browser", "verb": "read",
                               "argv": ["read", "--url", "https://forms.example/form"]}))
    MM.handle(str(req))
    assert len(seen) == 1
    cmd, kw = seen[0]
    assert cmd[:7] == ["sudo", "-n", "-u", "ea-bot", "env", "-i", "HOME=/home/ea-bot"]
    assert kw["env"] == {"PATH": "/usr/bin:/bin"}
    assert "EA_BROWSER_DIRECT=1" in cmd and "must-not-cross" not in str(seen)
    assert "must-not-forward-an-approval" not in str(seen)
    assert json.loads((queue / "resp-browser.json").read_text())["rc"] == 0


def test_mediator_submission_timeout_is_unknown_not_safe_to_retry(tmp_path, monkeypatch):
    import mail_mediator as MM
    import subprocess
    queue = tmp_path / "queue"
    queue.mkdir()
    monkeypatch.setattr(MM.M, "QUEUE", queue)
    monkeypatch.setattr(MM.M, "EA_DIR", tmp_path)
    monkeypatch.setattr(MM, "AUDIT", tmp_path / "audit")
    monkeypatch.setattr(MM, "ASYNC_TOOLS", set())
    monkeypatch.setattr(MM.pwd, "getpwnam", lambda name: SimpleNamespace(pw_dir="/home/ea-bot"))
    calls = []
    def child(cmd, **kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 120)
    monkeypatch.setattr(MM.subprocess, "run", child)
    argv = ["submit", "--url", "https://forms.example/form", "--actions-json", "[]",
            "--submit-selector", "button", "--success-text", "Recorded"]
    req = queue / "req-timeout.json"
    req.write_text(json.dumps({"tool": "web_browser", "verb": "submit", "argv": argv}))
    MM.handle(str(req))
    response = json.loads((queue / "resp-timeout.json").read_text())
    result = json.loads(response["stdout"])
    assert len(calls) == 1 and response["rc"] == 3
    assert result["submitted"] is None and "Status unknown" in result["error"]


FORM = """<!doctype html><html><body>
<form id="f"><label>Name<input name="name" required></label>
<label for="area">Area</label><select id="area" name="area"><option>Choose</option><option>Research</option></select>
<label><input type="checkbox" name="agree">I agree</label>
<button type="button" onclick="document.querySelector('#second').hidden=false">Next</button>
<div id="second" hidden><label>Units<input name="units"></label>
<button type="submit">Submit request</button></div></form>
<script>document.querySelector('form').onsubmit=async e=>{e.preventDefault();
await fetch('/record',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});
document.body.innerHTML='<h1>Response recorded</h1>'};</script>
</body></html>"""

TWINS = """<!doctype html><html><body><form>
<fieldset><legend>Project lead</legend><label>First Name<input name="lead_first"></label></fieldset>
<fieldset><legend>Requester</legend><label>First Name<input name="req_first"></label></fieldset>
</form></body></html>"""


class _SlowPage:
    """A page on a busy machine: its screenshot runs past its timeout."""
    url = "https://forms.example/apply"

    def evaluate(self, script):
        return [{"label": "Name", "name": "name", "value": "Entered", "selector": "#name"}]

    def locator(self, selector):
        return SimpleNamespace(inner_text=lambda timeout: "Apply here")

    def screenshot(self, full_page):
        raise TimeoutError("Page.screenshot: Timeout 15000ms exceeded.")

    def title(self):
        return "Apply"


def test_a_slow_screenshot_keeps_the_fields_and_says_what_was_not_read(tmp_path, monkeypatch):
    """A snapshot reads each part on its own: a screenshot that times out
    leaves the fields, the text and the title, and names itself in
    `unread`; a read that ends well stays ok."""
    monkeypatch.setattr(W.F, "EA_DIR", tmp_path)
    got = W.snapshot(_SlowPage(), 1000)
    assert got["fields"][0]["value"] == "Entered" and got["content"] == "Apply here" and got["title"] == "Apply"
    assert got["screenshot"] == "" and got["unread"] == ["screenshot: Page.screenshot: Timeout 15000ms exceeded."]

    @contextmanager
    def page_of(url, blocked, policy):
        yield _SlowPage()
    monkeypatch.setattr(W, "open_page", page_of)
    monkeypatch.setattr(W.F, "validate_url", lambda url: {"host": "forms.example", "ips": ["8.8.8.8"], "addrinfo": []})
    monkeypatch.setattr(W.F, "_log_event", lambda *a, **k: None)
    args = SimpleNamespace(verb="read", url=_SlowPage.url, actions_json="[]", max_chars=1000)
    result = W.run(args)
    assert result["ok"] is True and result["fields"][0]["name"] == "name" and "error" not in result
    # The page itself gone after an error: the result says so, never quietly without it.
    monkeypatch.setattr(W, "snapshot", lambda page, n: (_ for _ in ()).throw(
        RuntimeError("Target page, context or browser has been closed")))
    result = W.run(args)
    assert result["ok"] is False and result["unread"] == ["page: Target page, context or browser has been closed"]


def test_a_run_that_its_time_limit_ends_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(W.F, "EA_DIR", tmp_path)
    monkeypatch.setattr(W.F, "LOG_PATH", tmp_path / "fetch-url.log")
    monkeypatch.setattr(W.F, "validate_url", lambda url: {"url": url})
    monkeypatch.setattr(W, "BROWSER_S", 0)

    @contextmanager
    def closed(url, blocked, policy):
        raise RuntimeError("the browser has been closed")
        yield
    monkeypatch.setattr(W, "open_page", closed)
    result = W.run(SimpleNamespace(verb="read", url=_SlowPage.url, actions_json="[]", max_chars=1000))
    assert not result["ok"] and "limit of 0 seconds" in result["error"]


def test_a_form_that_never_opened_says_so_and_names_a_missing_browser_plainly(tmp_path, monkeypatch):
    monkeypatch.setattr(W.F, "EA_DIR", tmp_path)
    monkeypatch.setattr(W.F, "LOG_PATH", tmp_path / "fetch-url.log")
    monkeypatch.setattr(W.F, "validate_url", lambda url: {"url": url})
    monkeypatch.setattr(W.G, "require", lambda item: None)
    monkeypatch.setenv(W.G.TOKEN_ENV, "made-up")
    fill = SimpleNamespace(verb="fill", url=_SlowPage.url, max_chars=1000,
                           actions_json=json.dumps([{"action": "fill", "label": "Name", "value": "Test Person"}]))
    read = SimpleNamespace(verb="read", url=_SlowPage.url, actions_json="[]", max_chars=1000)
    missing = "BrowserType.launch: Executable doesn't exist at /made/up/chrome-headless-shell\nplaywright install"
    for why, shown in ((missing, W.G.NOT_INSTALLED), ("no route", "no route")):
        @contextmanager
        def fails(url, blocked, policy):
            raise RuntimeError(why)
            yield
        monkeypatch.setattr(W, "open_page", fails)
        got = W.run(fill)
        assert (got["ok"], got["submitted"], got["started"], got["error"]) == (False, False, False, shown)
        # The assistant's own read keeps the browser's words.
        assert W.run(read)["error"] == why
    # A form that opened and then failed never says that it did not open.
    monkeypatch.setattr(W, "open_page", contextmanager(lambda url, blocked, policy: iter([_SlowPage()])))
    assert "started" not in W.run(fill)


def test_real_browser_inspects_previews_and_verifies_submission(tmp_path, monkeypatch):
    """Actual Chromium, with HTTP transport replaced by an in-memory site.

    All routing, rendering, DOM discovery, fill replay, POST and success
    detection are real. No sockets or external form responses are needed.
    """
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("Chromium is not installed; install it to run the browser integration test")
    monkeypatch.setattr(W.F, "EA_DIR", tmp_path)
    monkeypatch.setattr(W, "CONFIRM_TIMEOUT_MS", 1000)
    monkeypatch.setattr(W.F, "validate_url", lambda url: {
        "url": url, "scheme": "https", "host": "forms.example", "port": 443, "ips": ["8.8.8.8"], "addrinfo": []})
    responses = []

    def site(verb, target, body, headers):
        if verb == "POST":
            responses.append(json.loads(body))
            return Reply(b"ok", headers={"Content-Type": "text/html"})
        if target == "/down":
            raise OSError("no route")
        if target == "/old":
            return Reply(status=301, headers={"Location": "/twins"})
        return Reply((TWINS if target == "/twins" else FORM).encode(), headers={"Content-Type": "text/html"})
    connect_to(monkeypatch, site)
    args = SimpleNamespace(verb="read", url="https://forms.example/", actions_json="[]", max_chars=12000)
    result = W.run(args)
    assert result["ok"] and result["submitted"] is False and not responses
    assert any(f["label"] == "Name" for f in result["fields"])
    assert Path(result["screenshot"]).is_file()
    args.verb = "fill"
    args.actions_json = json.dumps([
        {"action": "fill", "label": "Name", "value": "Test Person"},
        {"action": "select", "label": "Area", "value": "Research"},
        {"action": "check", "label": "I agree"},
        {"action": "next", "selector": "button[type=button]"},
        {"action": "fill", "label": "Units", "value": "450000"}])
    # Without an owner-click capability, this prepares a card. It reads the
    # form to check the plan's targets and must not enter answers, upload
    # or submit anything.
    staged = W.run(args)
    assert staged["approval_required"] and not responses
    assert (tmp_path / "state" / "pending-browser.json").is_file()
    # A label that two fields share is refused at staging, before any card,
    # with the selector of each field and the section it sits in.
    two = SimpleNamespace(verb="fill", url="https://forms.example/twins", max_chars=12000, actions_json=json.dumps(
        [{"action": "fill", "label": "First Name", "value": "Test"}]))
    (tmp_path / "state" / "pending-browser.json").unlink()
    with pytest.raises(W.TargetError) as err:
        W.run(two)
    assert "matches 2 fields" in str(err.value) and "name lead_first" in str(err.value)
    assert 'section "Requester"' in str(err.value) and not (tmp_path / "state" / "pending-browser.json").exists()
    fields = {f["name"]: f["selector"] for f in W.run(SimpleNamespace(
        verb="read", url=two.url, actions_json="[]", max_chars=12000))["fields"]}
    assert fields["lead_first"] in str(err.value)
    two.actions_json = json.dumps([{"action": "fill", "selector": fields["req_first"], "value": "Test"}])
    assert W.run(two)["approval_required"]
    # A form that has moved is read at its new address.
    moved = W.run(SimpleNamespace(verb="read", url="https://forms.example/old", actions_json="[]", max_chars=12000))
    assert moved["ok"] and moved["url"] == two.url and len(moved["fields"]) == 2, moved
    # A form that does not load is staged with a note that its fields went unchecked.
    two.url = "https://forms.example/down"
    assert "did not load" in W.run(two)["message"]
    two.url = "https://forms.example/twins"
    # The rest exercises the already-approved worker. Token binding has
    # separate tests, without weakening any production check.
    monkeypatch.setenv(W.G.TOKEN_ENV, "test-approval")
    monkeypatch.setattr(W.G, "require", lambda item: None)
    # An approved plan with a shared label enters nothing.
    two.actions_json = json.dumps([{"action": "fill", "selector": fields["req_first"], "value": "Entered"},
                                   {"action": "fill", "label": "First Name", "value": "Test"}])
    stopped = W.run(two)
    assert not stopped["ok"] and "matches 2 fields" in stopped["error"]
    assert not any(f["value"] == "Entered" for f in stopped["fields"])
    result = W.run(args)
    assert result["ok"] and not result["submitted"] and not responses, result
    assert any(f["value"] == "450000" for f in result["fields"])
    # A preview cannot click a submit button under the navigation operation.
    original = args.actions_json
    args.actions_json = json.dumps(json.loads(original) + [{"action": "next", "selector": "button[type=submit]"}])
    refused = W.run(args)
    assert not refused["ok"] and "non-submit" in refused["error"] and not responses
    args.actions_json = original
    args.verb = "submit"
    args.submit_selector = "button[type=submit]"
    args.success_text = "Response recorded"
    result = W.run(args)
    assert result["ok"] and result["submitted"] is True and result["submit_clicked"] is True
    assert responses == [{"name": "Test Person", "area": "Research", "agree": "on", "units": "450000"}]
    # An incorrect success marker must not claim failure or retry the POST.
    args.success_text = "Different confirmation"
    result = W.run(args)
    assert not result["ok"] and result["submitted"] is None and result["submit_clicked"] is True
    assert len(responses) == 2 and "Status unknown" in result["error"]
    # The run's own limit, while it waits for the confirmation: the same.
    monkeypatch.setattr(W, "CONFIRM_TIMEOUT_MS", 60000)
    monkeypatch.setattr(W, "BROWSER_S", 8)
    result = W.run(args)
    assert not result["ok"] and result["submitted"] is None and result["submit_clicked"] is True, result
    assert len(responses) == 3 and result["error"].startswith("Submission confirmation was not observed"), result
    assert "closed" in result["unread"][0], "the limit closed the browser"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
