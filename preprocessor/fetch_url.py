#!/usr/bin/env python3
"""Fetch a web page and extract readable text content.
Claude calls this via shell to read URLs found in emails.

Usage:
  python fetch_url.py --url "https://example.com/program" [--max-chars 4000] [--js]
  python fetch_url.py --url "https://example.com/photo.jpg" --save-image <path>

`fetch` is the one verb, and a call without it means it. A Codex turn's
sandbox has no network: there the call goes to the mediator, which runs
it as the resident outside the sandbox (mail_mediation.RESIDENT_NET).

A page read returns the text, the action links and the page's images
(og:image, then <img> sources with their alt text), so an image's own URL
can be found from the page that shows it. --save-image saves one image:
the same address policy and log as a page read, then only a PNG, JPEG,
GIF or WebP by its first bytes (never SVG, which can carry script), at
most MAX_IMAGE_BYTES, written to a new file (never over one, never
through a symlink, mode 0644) in a deck's folder or ~/.ea/state.

Safety: this is the EA's only general-purpose outbound-network primitive
and the URLs it receives come from untrusted email, so it enforces its
own address policy:
  * only http/https,
  * the host is one plain host that every client reads the same way
    (url_host.py), and the request goes to that host and no other,
  * the host must resolve to a globally routable address (no loopback,
    RFC1918, link-local/169.254.169.254, CGNAT/Tailscale 100.64/10,
    unique-local IPv6, IPv4-mapped forms of any of those),
  * redirects are walked one hop at a time and re-checked, never
    followed by requests; each request that the browser makes after a
    redirect comes back here and is checked like the first,
  * DNS is pinned to the validated addresses for the life of the
    request, so a rebind between check and connect cannot land on an
    internal service, and no other name resolves for it,
  * a page that needs a browser gets one with no network of its own: this
    process makes each of its requests under the same policy
    (browser_broker),
  * every fetch (URL, resolved IP, outcome) is appended to
    ~/.ea/logs/fetch-url.log for the sentinel.
"""

import argparse
import asyncio
import base64
import contextlib
import hashlib
import ipaddress
import json
import os
import queue
import re
import secrets
import socket
import string
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import getproxies


def _cli_argv(argv: list[str]) -> list[str]:
    """The command line with its verb in front: `--url ...` means `fetch`."""
    return list(argv) if argv[:1] == ["fetch"] else ["fetch", *argv]


if __name__ == "__main__":
    # Before requests and bs4, which a bare interpreter lacks: in a Codex
    # turn's sandbox the mediator runs the fetch, and this process exits.
    import mail_mediation
    mail_mediation.sandbox_forward("fetch_url", _cli_argv(sys.argv[1:]))

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
try:
    import owner_trust as _owner_trust
    import http_answer
    import url_host
except ModuleNotFoundError:
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import http_answer, url_host
import requests
from bs4 import BeautifulSoup
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.util import make_headers


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024  # 2 MB cap on raw HTML
MAX_IMAGE_BYTES = 15 * 1024 * 1024    # cap on one saved image
# The most time for one page or image, its redirects included. An image is
# larger, and a tool call that asks for one waits two minutes.
PAGE_TOTAL_S = 60
IMAGE_TOTAL_S = 100
MAX_PAGE_IMAGES = 15
# A Google file link needs the user's Google sign-in, which this fetcher
# never has: a private one answers 401 or a sign-in page. The hint names the
# reader that has it (drive_client.py, the install's read-only Drive login).
GOOGLE_FILE_HOSTS = ("docs.google.com", "drive.google.com")
GOOGLE_FILE_HINT = ("A Google Docs, Sheets, Slides or Drive link that needs a Google "
                    "sign-in: read it with drive_client.py read --url \"<the link>\".")
# Where --save-image may write: the decks' folders and the EA's state.
DECKS_ROOT = Path(os.environ.get("EA_DECKS_ROOT", str(Path.home() / "presentations"))) / "decks"
SAVE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
ACTION_LINK_KEYWORDS = re.compile(
    r"apply|submit|register|sign.?up|enroll|deadline|application|nomination|rsvp",
    re.IGNORECASE,
)

ALLOWED_SCHEMES = url_host.WEB_SCHEMES
MAX_REDIRECTS = 5
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
EA_DIR = _owner_trust.ea_dir()
LOG_PATH = EA_DIR / "logs" / "fetch-url.log"


class BlockedURL(Exception):
    """The URL failed the scheme/address policy. Nothing was fetched."""


# ── Audit log ───────────────────────────────────────────────────────────

def _log_event(event: str, **fields) -> None:
    """Append one JSONL record. Never raises: logging must not break a fetch."""
    record = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "event": event}
    record.update({k: v for k, v in fields.items() if v is not None})
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass


# ── Address policy ──────────────────────────────────────────────────────

def _classify_address(ip):
    """Reason the address is off limits, or None when it is fetchable.

    `is_global` is the gate (it already covers RFC1918, loopback,
    link-local, CGNAT 100.64/10, reserved and documentation space on
    both families); the named checks run first only to give the log a
    useful reason string.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv4 address wearing a v6 hat still reaches the v4 host.
        mapped = ip.ipv4_mapped or ip.sixtofour
        if mapped is None and ip.teredo:
            mapped = ip.teredo[1]
        if mapped is not None:
            reason = _classify_address(mapped)
            return f"{reason} (IPv4-in-IPv6 {mapped})" if reason else None
    if str(ip) in ("169.254.169.254", "fd00:ec2::254"):
        return "cloud metadata service"
    if ip.is_unspecified:
        return "wildcard address"
    if ip.is_loopback:
        return "loopback address"
    if ip.is_link_local:
        return "link-local address"
    if ip.is_multicast:
        return "multicast address"
    if ip.is_private:
        return "private address"
    if ip.is_reserved:
        return "reserved address"
    if not ip.is_global:
        return "non-routable address"
    return None


def _check_literal(host: str):
    """The host as an IP object when it is an IP literal, else None."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def validate_url(url: str) -> dict:
    """Scheme, host and address policy for one URL.

    Returns {url, scheme, host, port, ips, addrinfo}. `url` is the text
    rebuilt from the host that was checked: the caller contacts that and
    not its own text. Raises BlockedURL when policy refuses it,
    requests.ConnectionError when DNS fails.
    """
    try:
        web = url_host.read(url)
    except url_host.UnclearURL as e:
        raise BlockedURL(str(e))
    url, scheme, host, port = web.url, web.scheme, web.host, web.port

    literal = _check_literal(host)
    if literal is not None:
        reason = _classify_address(literal)
        if reason:
            raise BlockedURL(f"{host} is a {reason}")
        family = socket.AF_INET6 if literal.version == 6 else socket.AF_INET
        sockaddr = ((str(literal), port, 0, 0) if literal.version == 6
                    else (str(literal), port))
        return {"url": url, "scheme": scheme, "host": host, "port": port,
                "ips": [str(literal)],
                "addrinfo": [(family, socket.SOCK_STREAM,
                              socket.IPPROTO_TCP, "", sockaddr)]}

    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM,
                                   socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as e:
        raise requests.ConnectionError(f"DNS resolution failed for {host}: {e}")
    if not infos:
        raise requests.ConnectionError(f"DNS resolution failed for {host}")

    ips = []
    for family, socktype, proto, canon, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        reason = _classify_address(ip)
        if reason:
            # ANY bad answer blocks: a rotating record must not get in
            # by luck of the draw.
            raise BlockedURL(f"{host} resolves to {ip} ({reason})")
        ips.append(str(ip))
    return {"url": url, "scheme": scheme, "host": host, "port": port,
            "ips": ips, "addrinfo": infos}


def _proxy_hosts() -> set:
    """The hosts of the proxies this process's environment names."""
    hosts = set()
    for proxy in getproxies().values():
        try:
            hosts.add(urlsplit(proxy if "://" in proxy else f"//{proxy}").hostname)
        except ValueError:
            continue
    return hosts


_pin = threading.local()    # .now: the (host, addrinfo) this thread is pinned to
_pin_lock = threading.Lock()
_pins_held = 0
_system_lookup = socket.getaddrinfo


def _pinned_lookup(h, port, family=0, type=0, proto=0, flags=0):  # noqa: A002
    """socket.getaddrinfo while any thread holds a pin: the thread's own pin
    decides, and a thread without one looks names up as always."""
    host, addrinfo = getattr(_pin, "now", None) or (None, ())
    if host is None:
        return _system_lookup(h, port, family, type, proto, flags)
    if h != host:
        if h not in _proxy_hosts():
            raise socket.gaierror(socket.EAI_NONAME, "not the host that was checked")
        return _system_lookup(h, port, family, type, proto, flags)
    return [e for e in addrinfo if family in (0, socket.AF_UNSPEC, e[0])] or list(addrinfo)


@contextlib.contextmanager
def pinned_dns(host: str, addrinfo: list):
    """Force resolution of `host` to the addresses we just validated.

    Closes the check-then-connect window: urllib3 calls
    socket.getaddrinfo at connect time, and without this a hostile
    nameserver can answer publicly for our check and privately for the
    connection (DNS rebinding). This thread resolves no other name
    meanwhile (the machine's own proxy, if it has one, excepted): a client
    that asks for one is not on the way to the host that was checked.

    A pin belongs to its thread: threads that hold pins at the same time
    each resolve their own host and no other.
    """
    global _pins_held, _system_lookup
    before = getattr(_pin, "now", None)
    with _pin_lock:
        _pins_held += 1
        if socket.getaddrinfo is not _pinned_lookup:
            _system_lookup, socket.getaddrinfo = socket.getaddrinfo, _pinned_lookup
    _pin.now = (host, addrinfo)
    try:
        yield
    finally:
        _pin.now = before
        with _pin_lock:
            _pins_held -= 1
            if not _pins_held and socket.getaddrinfo is _pinned_lookup:
                socket.getaddrinfo = _system_lookup


# ── Fetchers ────────────────────────────────────────────────────────────

def _ascii(url: str | bytes) -> str:
    """`url` as a header carries it: a byte outside plain ASCII, or white
    space, becomes its percent form. The rest stays as it is."""
    return quote(url, safe=string.ascii_letters + string.digits + string.punctuation)


def one_hop(resp, **_kw) -> None:
    """A `response` hook for requests, for a caller that walks redirects by
    hand. requests prepares the next hop even when it may not follow it:
    that takes the Location for UTF-8 and wants the redirect's body, which
    no caller here needs."""
    if resp.is_redirect:
        resp._content = b""
        raw = resp.headers["Location"].encode("latin-1")
        try:
            raw.decode("utf-8")
        except UnicodeError:
            resp.headers["Location"] = _ascii(raw)


def next_hop(current: str, location: str) -> str:
    """The URL a redirect names. The answer is not checked: it goes through
    validate_url like any other URL before anything contacts it."""
    try:  # a header is read as Latin-1, and sites send UTF-8 in it
        location = location.encode("latin-1").decode("utf-8")
    except UnicodeDecodeError:
        location = _ascii(location.encode("latin-1"))
    except UnicodeEncodeError:
        pass
    try:
        target, mark, part = urljoin(current, location).partition("#")
    except ValueError as e:
        raise BlockedURL(f"unreadable redirect: {e}")
    if location.partition("#")[0].endswith("?") and not target.endswith("?"):
        target += "?"    # urljoin of Python before 3.14 leaves an empty query out
    return target + mark + part


def fetch_with_requests(url: str, timeout: int = 15,
                        max_redirects: int = MAX_REDIRECTS,
                        max_bytes: int = MAX_DOWNLOAD_BYTES,
                        total: float = PAGE_TOTAL_S) -> requests.Response:
    """GET `url`, validating every redirect hop. Redirects are walked by
    hand (allow_redirects=False) so a public URL cannot bounce us into an
    internal service. Each hop's log record carries one id for the call
    (`walk`), so outbound_review can tell the hops of one link. `timeout`
    is for one wait, `total` for all of it (http_answer.within)."""
    with http_answer.within(total) as web:
        return _walk_to(web, url, timeout, max_redirects, max_bytes)


def _walk_to(web: requests.Session, url: str, timeout: float, max_redirects: int,
             max_bytes: int) -> requests.Response:
    current, walk = url, secrets.token_hex(8)
    for hop in range(max_redirects + 1):
        info = validate_url(current)
        current = info["url"]
        with pinned_dns(info["host"], info["addrinfo"]):
            resp = web.get(
                current,
                headers={"User-Agent": USER_AGENT},
                timeout=timeout,
                stream=True,
                allow_redirects=False,
                hooks={"response": one_hop},
            )
        _log_event("fetch", url=current, host=info["host"],
                   ip=info["ips"][0], ips=info["ips"], method="requests",
                   status=resp.status_code, hop=hop, walk=walk)
        if resp.status_code in REDIRECT_STATUSES:
            location = resp.headers.get("Location", "")
            resp.close()
            if not location:
                raise requests.ConnectionError(
                    f"HTTP {resp.status_code} with no Location header")
            current = next_hop(current, location)
            continue
        resp.raise_for_status()
        chunks = []  # capped at max_bytes
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            chunks.append(chunk)
            total += len(chunk)
            if total >= max_bytes:
                break
        resp._content = b"".join(chunks)
        return resp
    raise BlockedURL(f"more than {max_redirects} redirects")


# Ad and analytics hosts a page's scripts send beacons to, matched by
# suffix. The browser drops each such request before it leaves the
# machine: no form or page text needs one, and each beacon is data the
# page sends from the EA's browser. A dropped request is neither logged as
# a fetch nor reported as blocked, so the outbound review never flags one.
TRACKER_HOSTS = ("doubleclick.net", "googlesyndication.com", "googletagmanager.com",
                 "google-analytics.com", "analytics.google.com", "googleadservices.com",
                 "adservice.google.com", "fundingchoicesmessages.google.com")


def is_tracker(url: str) -> bool:
    try:
        host = (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return False
    return any(host == s or host.endswith("." + s) for s in TRACKER_HOSTS)


# The browser has no working network: a dead proxy, no name lookup, no
# QUIC, and no direct WebRTC UDP. Only browser_broker performs HTTP for it.
DEAD_PROXY = "http://127.0.0.1:9"
BROWSER_ARGS = ("--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                "--proxy-bypass-list=<-loopback>",
                "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1")
MAX_BROWSER_RESPONSE_BYTES = 8 * 1024 * 1024    # one response
MAX_BROWSER_BYTES = 128 * 1024 * 1024           # all the responses of one read
BROWSER_WORKERS = 16        # requests of one browser that run at the same time
BROWSER_READ_S = 60         # the whole read of a page, more than its two waits:
PAGE_LOAD_MS, PAGE_IDLE_MS = 30000, 20000
CONNECT_S, SILENT_S = 10, 30    # one address; a server that sends nothing
CONNECTIONS = {"http": HTTPConnection, "https": HTTPSConnection}
_NOT_SENT = {"host", "content-length", "connection", "accept-encoding"}
_NOT_PASSED = {"content-encoding", "content-length", "transfer-encoding", "connection", "location"}


def _request_target(url: str) -> str:
    """The path and query of `url` as the request line carries them: as they
    are written, with no second encoding."""
    rest = re.sub(r"^[a-z]+://[^/?#]*", "", url.partition("#")[0])
    return _ascii(rest if rest.startswith("/") else f"/{rest}")


def browser_broker(method: str, on_fail, *, check=None, skip=()):
    """The function that answers one of the browser's requests.

    It takes the event of one paused request (Fetch.requestPaused of the
    browser's debugging protocol) and returns the command that ends the
    pause and its parameters. The request passes validate_url and goes out
    from here on a connection of its own, with DNS pinned to the addresses
    it validated, and with no environment proxy or netrc login. Several
    threads may call it at the same time: they share only the count of
    bytes and `on_fail`. `ended`, when set, stops an answer that still
    arrives.

    One event is one hop. A redirect goes back to the browser as the
    redirect it is, with a target that names one plain host, and the
    browser's next request comes back here as an event of its own. So the
    browser applies its own rules to each hop (cookies, the address a
    page's parts are relative to, what one site may read of another) and
    this policy applies to each hop too.

    `check(url)` raises for an address the caller refuses, on every hop.
    `skip` names resource types that are dropped. `on_fail(url, error,
    page)` hears of each request that did not go through; `page` says that
    it was for a page and not for a part of one.
    """
    size, counting = 0, threading.Lock()

    def count(piece: bytes) -> None:
        nonlocal size
        with counting:
            size += len(piece)
            if size > MAX_BROWSER_BYTES:
                raise ValueError(f"the page's parts exceed {MAX_BROWSER_BYTES // (1024 * 1024)} MiB")

    def fetch(url, verb, headers, body, page, ended) -> tuple[int, list, bytes]:
        if check:
            check(url)
        info = validate_url(url)
        tls = {"cert_reqs": "CERT_REQUIRED", "ca_certs": requests.certs.where()} if info["scheme"] == "https" else {}
        with contextlib.closing(CONNECTIONS[info["scheme"]](
                info["host"], info["port"], timeout=CONNECT_S, **tls)) as conn:
            conn.auto_open = 0    # the pinned connection is the only one
            with pinned_dns(info["host"], info["addrinfo"]):
                conn.connect()
            conn.timeout = SILENT_S
            conn.request(verb, _request_target(info["url"]), body=body, preload_content=False,
                         headers={**headers, **make_headers(accept_encoding=True)})
            response = conn.getresponse()
            status = response.status
            _log_event("fetch", url=info["url"], host=info["host"] if page else None,
                       ip=info["ips"][0], method=method, http_method=verb, status=status)
            # A header sent twice stays two lines (Set-Cookie).
            got = list(response.headers.items())
            passed = [(k, v) for k, v in got if k.lower() not in _NOT_PASSED]
            location = next((v for k, v in got if k.lower() == "location"), "")
            if status in REDIRECT_STATUSES and location:
                target = _redirect_target(info["url"], location,
                                          status in (307, 308) and verb not in ("GET", "HEAD"))
                return status, [*passed, ("Location", target)], b""
            content = bytearray()
            # read1 gives what has arrived, so a slow answer is stopped too.
            while piece := response.read1(65536):
                if ended and ended.is_set():
                    raise requests.Timeout("the read of the page ended before this answer did")
                count(piece)
                content += piece
                if len(content) > MAX_BROWSER_RESPONSE_BYTES:
                    raise ValueError(f"browser response exceeds {MAX_BROWSER_RESPONSE_BYTES // (1024 * 1024)} MiB")
            return status, passed, bytes(content)

    def answer(event: dict, ended: threading.Event | None = None) -> tuple[str, dict]:
        request, kind = event["request"], event.get("resourceType", "")
        url, page = request["url"], kind == "Document"
        if not is_tracker(url) and kind.lower() not in skip:
            try:
                headers = {k: v for k, v in request["headers"].items() if k.lower() not in _NOT_SENT}
                status, got, content = fetch(url, request["method"], headers, _sent_body(request),
                                             page, ended)
                return "Fetch.fulfillRequest", {
                    "responseCode": status, "responseHeaders": [{"name": k, "value": v} for k, v in got],
                    "body": base64.b64encode(content).decode()}
            except Exception as e:
                _log_event("blocked" if isinstance(e, (BlockedURL, ValueError)) else "error",
                           url=url, method=method, reason=str(e)[:400], page=page or None)
                on_fail(url, e, page)
        return "Fetch.failRequest", {"errorReason": "Failed"}
    return answer


def _sent_body(request: dict) -> bytes | None:
    """The data of a paused request, whole or not at all."""
    if not request.get("hasPostData"):
        return None
    parts = [entry.get("bytes") for entry in request.get("postDataEntries") or []]
    if not parts or None in parts:
        raise ValueError("the browser did not give the request's data")
    return b"".join(base64.b64decode(part) for part in parts)


def _redirect_target(url: str, location: str, resend: bool) -> str:
    """The address a redirect of `url` names, as text that has one reading.
    `resend`: the browser sends the request's data again to the target."""
    try:
        target = url_host.read(next_hop(url, location))
    except url_host.UnclearURL as e:
        raise BlockedURL(str(e))
    if resend and _origin(url) != (target.scheme, target.host, target.port):
        raise BlockedURL("a redirect sends the request's data to another site")
    return _ascii(target.url)


def _origin(url: str) -> tuple:
    try:
        web = url_host.read(url)
    except url_host.UnclearURL as e:
        raise BlockedURL(str(e))
    return web.scheme, web.host, web.port


@contextlib.contextmanager
def brokered_browser(answer, seconds: float):
    """A fresh browser context whose every request `answer` answers: a
    browser_broker. The pause is set on the browser and not on a page, so
    it holds for every page, frame and worker, and for the request that
    follows each redirect. A request that is not answered goes nowhere.

    BROWSER_WORKERS threads call `answer`, so the parts of a page load
    together and the browser's own time limits hold while a server is
    slow. After `seconds` the browser closes, whatever the page or a
    server still does: what waits on the page then raises. No thread is
    waited for, and the process may end while one runs.
    """
    from greenlet import greenlet
    from playwright.sync_api import sync_playwright
    waiting, ended, late = queue.SimpleQueue(), threading.Event(), False
    with sync_playwright() as p:
        loop = asyncio.get_running_loop()    # playwright's own, in this thread
        browser = p.chromium.launch(headless=True, proxy={"server": DEAD_PROXY},
                                    args=list(BROWSER_ARGS))

        def on_browser_thread(function, *args):
            # Playwright's calls run in a greenlet of this thread, beside the loop.
            greenlet(function).switch(*args)

        def work():
            while (event := waiting.get()) is not None:
                if not ended.is_set():
                    done = answer(event, ended)
                    with contextlib.suppress(RuntimeError):    # the loop has closed
                        loop.call_soon_threadsafe(on_browser_thread, give, event["requestId"], done)

        def give(request_id, done):
            for command, values in (done, ("Fetch.failRequest", {"errorReason": "Failed"})):
                if ended.is_set():
                    return
                with contextlib.suppress(Exception):    # the page is gone, or the browser refused the answer
                    requests_of.send(command, {"requestId": request_id, **values})
                    return

        def stop():
            nonlocal late
            late = True
            ended.set()
            with contextlib.suppress(Exception):
                browser.close()

        timer = loop.call_later(seconds, on_browser_thread, stop)
        for _ in range(BROWSER_WORKERS):
            threading.Thread(target=work, daemon=True).start()
        try:
            requests_of = browser.new_browser_cdp_session()
            requests_of.on("Fetch.requestPaused", lambda event: waiting.put(event))
            requests_of.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
            context = browser.new_context(service_workers="block", accept_downloads=False,
                                          user_agent=USER_AGENT)
            # The pause does not cover WebSockets. A socket that is
            # routed and not connected reaches no server. Closing it in the
            # callback would wait on the loop that runs the callback.
            context.route_web_socket("**/*", lambda ws: None)
            yield context
        except Exception as e:
            if late:
                raise requests.Timeout(f"the page was not read within {seconds:g} seconds") from e
            raise
        finally:
            timer.cancel()
            ended.set()
            for _ in range(BROWSER_WORKERS):
                waiting.put(None)
            browser.close()


def check_shown(page) -> None:
    """Raise when the browser shows its own error page: a page load that
    was refused or failed after the first one."""
    if page.evaluate("() => location.protocol") == "chrome-error:":
        raise requests.ConnectionError("the page did not load")


def open_url(page, url: str, timeout: int) -> None:
    """Load `url`, through its redirects."""
    page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    check_shown(page)


def fetch_with_playwright(url: str) -> str:
    """The page's HTML after its scripts ran. Its images, fonts and media
    are not loaded: only the text and the links are read."""
    url = validate_url(url)["url"]
    failed = []
    answer = browser_broker("playwright", lambda _url, error, page: page and failed.append(error),
                            skip=("image", "media", "font"))
    with brokered_browser(answer, BROWSER_READ_S) as context:
        page = context.new_page()
        try:
            open_url(page, url, PAGE_LOAD_MS)
            with contextlib.suppress(Exception):    # a page that keeps a connection open
                page.wait_for_load_state("networkidle", timeout=PAGE_IDLE_MS)
            check_shown(page)
            return page.content()
        except Exception:
            # The page itself did not load: say why, not that the browser gave up.
            if failed:
                raise failed[-1]
            raise


def extract(html: str, max_chars: int):
    soup = BeautifulSoup(html, "html.parser")

    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else None

    meta_desc = None
    meta_tag = soup.find("meta", attrs={"name": "description"})
    if meta_tag and meta_tag.get("content"):
        meta_desc = meta_tag["content"].strip()

    for tag_name in ("script", "style", "nav", "footer", "header", "aside", "iframe", "noscript"):
        for el in soup.find_all(tag_name):
            el.decompose()

    content_el = (
        soup.find("main")
        or soup.find("article")
        or soup.find("div", attrs={"role": "main"})
        or soup.find("body")
    )

    if not content_el:
        return title, meta_desc, "", [], 0, False

    # Action links are read off the DOM before the text conversion.
    links = []
    seen_hrefs = set()
    for a in content_el.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(strip=True)
        if not href or href.startswith("#") or href.startswith("javascript:"):
            continue
        # Keep links with action-oriented text or href keywords
        if ACTION_LINK_KEYWORDS.search(text) or ACTION_LINK_KEYWORDS.search(href):
            if href not in seen_hrefs:
                seen_hrefs.add(href)
                links.append({"text": text[:120], "href": href[:500]})
                if len(links) >= 10:
                    break

    raw_text = content_el.get_text(separator="\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", raw_text)
    full_length = len(text)

    # Truncate at sentence/paragraph boundary
    truncated = False
    if len(text) > max_chars:
        cut = text[:max_chars]
        last_break = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind("\n\n"))
        if last_break > max_chars * 0.5:
            text = text[: last_break + 1]
        else:
            text = cut
        truncated = True

    return title, meta_desc, text, links, full_length, truncated


def page_images(html: str, base: str) -> list[dict]:
    """The page's images, the share image first: [{src, alt}], absolute
    http(s) URLs only, at most MAX_PAGE_IMAGES."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()

    def add(src, alt=""):
        src = urljoin(base, (src or "").strip())
        if urlsplit(src).scheme not in ALLOWED_SCHEMES or src in seen:
            return
        seen.add(src)
        out.append({"src": src, "alt": " ".join(str(alt or "").split())[:120]})

    for prop in ("og:image", "og:image:url", "twitter:image"):
        m = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
        if m and m.get("content"):
            add(m["content"], "share image")
    for img in soup.find_all("img"):
        add(img.get("src") or img.get("data-src"), img.get("alt"))
        if len(out) >= MAX_PAGE_IMAGES:
            break
    return out[:MAX_PAGE_IMAGES]


def image_kind(data: bytes) -> str:
    """The file suffix for a PNG, JPEG, GIF or WebP by its first bytes;
    '' for anything else."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def _save_roots() -> list[Path]:
    roots = []
    for r in (DECKS_ROOT, EA_DIR / "state"):
        try:
            roots.append(r.resolve(strict=True))
        except (OSError, RuntimeError):
            continue
    return roots


def _make_scratch_folder(folder: Path) -> None:
    """Make the assistant's scratch folder (`state/scratch`, CLAUDE.md "File
    locations") when it is the folder named; any other missing folder stays
    missing."""
    try:
        if folder.name != "scratch" or \
                folder.parent.resolve(strict=True) != (EA_DIR / "state").resolve(strict=True):
            return
    except (OSError, RuntimeError):
        return
    try:
        import resident_io
    except ModuleNotFoundError:  # imported as preprocessor.fetch_url
        from preprocessor import resident_io
    resident_io.make_dir(EA_DIR / "state" / "scratch", 0o2770)


def save_image(url: str, dest: str) -> dict:
    """Fetch one image under the address policy and write it to a new
    file at `dest` (the suffix follows the image's real type)."""
    result = {"url": url, "saved": None, "error": None}
    target = Path(dest).expanduser()
    if not SAVE_NAME_RE.match(target.name):
        result["error"] = "the file name may use letters, digits, '.', '_' and '-' only"
        return result
    try:
        if not target.parent.exists():
            _make_scratch_folder(target.parent)
        folder = target.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        result["error"] = f"no such folder: {target.parent}"
        return result
    if not any(folder.is_relative_to(r) for r in _save_roots()):
        result["error"] = (f"{target.parent} is outside the folders an image may be saved in "
                           f"({DECKS_ROOT}, {EA_DIR / 'state'})")
        return result
    try:
        info = validate_url(url)
        resp = fetch_with_requests(url, max_bytes=MAX_IMAGE_BYTES + 1, total=IMAGE_TOTAL_S)
    except BlockedURL as e:
        _log_event("blocked", url=url, reason=str(e), method="save-image")
        result["error"] = f"Blocked: {e}"
        return result
    except requests.HTTPError as e:
        result["error"] = f"HTTP {e.response.status_code}"
        _log_event("error", url=url, method="save-image", reason=result["error"])
        return result
    except (requests.RequestException, OSError) as e:
        result["error"] = f"Fetch failed: {e}"
        _log_event("error", url=url, method="save-image", reason=str(e))
        return result
    data = resp.content or b""
    ctype = resp.headers.get("content-type", "")
    if len(data) > MAX_IMAGE_BYTES:
        result["error"] = f"over {MAX_IMAGE_BYTES // (1024 * 1024)} MB"
        _log_event("refused", url=url, method="save-image", reason=result["error"])
        return result
    kind = image_kind(data)
    if not kind:
        result["error"] = (f"not a PNG, JPEG, GIF or WebP image (content-type {ctype or 'none'}); "
                           "for a page, read it and take an image URL from `images`")
        _log_event("refused", url=url, method="save-image", reason="not an image", ctype=ctype)
        return result
    final = folder / (target.stem + kind)
    try:
        fd = os.open(final, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except FileExistsError:
        result["error"] = f"{final} exists; pick another name"
        return result
    except OSError as e:
        result["error"] = f"cannot write {final}: {e}"
        return result
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    digest = hashlib.sha256(data).hexdigest()
    _log_event("saved", url=url, ip=info["ips"][0], method="save-image", bytes=len(data),
               type=kind[1:], sha256=digest, dest=str(final))
    result.update(saved=str(final), bytes=len(data), type=kind[1:], sha256=digest)
    return result


def _google_file(url: str) -> bool:
    try:
        return (urlsplit(url).hostname or "").lower() in GOOGLE_FILE_HOSTS
    except ValueError:
        return False


def run(url: str, max_chars: int, force_js: bool):
    result = {
        "url": url,
        "title": None,
        "meta_description": None,
        "content": None,
        "content_length": 0,
        "truncated": False,
        "links": [],
        "images": [],
        "method": None,
        "error": None,
    }

    html = None
    method = "requests"

    if url.lower().endswith(".pdf"):
        result["error"] = "URL points to a PDF. Download it or use scan-attachments instead."
        return result

    # Scheme + address policy before anything opens a socket or a browser.
    try:
        info = validate_url(url)
    except BlockedURL as e:
        _log_event("blocked", url=url, reason=str(e),
                   method="playwright" if force_js else "requests")
        result["error"] = f"Blocked: {e}"
        return result
    except requests.ConnectionError as e:
        _log_event("error", url=url, reason=str(e), outcome="dns")
        result["error"] = f"Connection failed: {e}"
        return result
    resolved_ip = info["ips"][0]

    if force_js:
        method = "playwright"
        try:
            html = fetch_with_playwright(url)
        except ImportError:
            result["error"] = "Playwright not installed. Cannot render JS pages."
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason=result["error"])
            return result
        except BlockedURL as e:
            result["error"] = f"Blocked: {e}"
            _log_event("blocked", url=url, reason=str(e), method=method)
            return result
        except Exception as e:
            result["error"] = f"Playwright error: {e}"
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason=str(e))
            return result
    else:
        try:
            resp = fetch_with_requests(url)
            content_type = resp.headers.get("content-type", "")
            if "application/pdf" in content_type:
                result["error"] = "URL returned a PDF. Download it or use scan-attachments instead."
                _log_event("done", url=url, preflight_ip=resolved_ip, method=method,
                           outcome="pdf")
                return result
            html = resp.text
        except BlockedURL as e:
            result["error"] = f"Blocked: {e}"
            _log_event("blocked", url=url, reason=str(e), method=method)
            return result
        except requests.Timeout:
            result["error"] = "The page did not answer in time"
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason="timeout")
            return result
        except requests.HTTPError as e:
            result["error"] = f"HTTP {e.response.status_code}"
            if e.response.status_code in (401, 403) and _google_file(url):
                result["hint"] = GOOGLE_FILE_HINT
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason=result["error"])
            return result
        except requests.ConnectionError as e:
            result["error"] = f"Connection failed: {e}"
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason=str(e))
            return result
        except Exception as e:
            result["error"] = str(e)
            _log_event("error", url=url, preflight_ip=resolved_ip, method=method,
                       reason=str(e))
            return result

    extracted = extract(html, max_chars)
    title, meta_desc, text, links, full_length, truncated = extracted

    # Auto-fallback to Playwright if content is suspiciously short or empty
    has_scripts = "<script" in html.lower()
    empty_response = len(html.strip()) < 500
    if len(text) < 200 and (has_scripts or empty_response) and not force_js:
        try:
            html = fetch_with_playwright(url)
            extracted = extract(html, max_chars)
            title, meta_desc, text, links, full_length, truncated = extracted
            method = "playwright"
        except Exception:
            pass  # Keep the requests result

    result["title"] = title
    result["meta_description"] = meta_desc
    result["content"] = text
    result["content_length"] = full_length
    result["truncated"] = truncated
    result["links"] = links
    try:
        result["images"] = page_images(html, url)
    except Exception:
        result["images"] = []
    result["method"] = method

    if len(text) < 50:
        result["warning"] = "Very little content extracted. Page may require login or is mostly images/JS."
    if _google_file(url) and (len(text) < 50 or "sign in" in (title or "").lower()
                              or "sign-in" in (title or "").lower()):
        result["hint"] = GOOGLE_FILE_HINT

    _log_event("done", url=url, preflight_ip=resolved_ip, method=method, outcome="ok",
               chars=full_length)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch and extract web page content", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    fetch = sub.add_parser("fetch", allow_abbrev=False,
                           help="read a page or save an image (the verb a call without one means)")
    fetch.add_argument("--url", required=True, help="URL to fetch")
    fetch.add_argument("--max-chars", type=int, default=4000,
                       help="Max characters of extracted text (default 4000)")
    fetch.add_argument("--js", action="store_true",
                       help="Force Playwright rendering for JS-heavy pages")
    fetch.add_argument("--save-image", metavar="PATH",
                       help="save the image at --url to a new file (a deck's folder or ~/.ea/state)")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        import mail_mediation
    except ImportError:
        from preprocessor import mail_mediation
    parser = _parser()
    args = parser.parse_args(_cli_argv(sys.argv[1:] if argv is None else argv))
    mail_mediation.check_child_parse(parser, args)

    try:
        output = (save_image(args.url, args.save_image) if args.save_image
                  else run(args.url, args.max_chars, args.js))
    except Exception as e:
        output = {"url": args.url, "error": f"Unexpected error: {e}"}

    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
