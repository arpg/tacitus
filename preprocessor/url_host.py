"""The host of a URL, read one way for every check and every connection.

A check on a URL's host holds only when the client that connects reads the
same host. `read` is the one reader for the code that checks a host and
then connects (fetch_url, web_browser, remote_digests, list_digest,
browser_gate) and for the daily review of the requests (outbound_review).
It accepts a plain `scheme://host[:port]` start and refuses everything
two parsers could read differently, then returns the URL rebuilt from the
host it read. A caller contacts `url` from the result and never the text
it was given.

Refused anywhere in the URL: an ASCII control character. Refused in the
part before the path: white space, a backslash, a percent sign, user info
(an `@`), a port that is not 1 to 65535, an empty or over-long label, and
a letter the two editions of the international name standard map to two
different names (sharp s, final sigma, a joiner: such a host opens in its
`xn--` form). The path, the query and the fragment are the site's own
and stay as they are.

An international name becomes its ASCII form (`xn--`), which is the name
that is resolved, pinned, contacted and logged.

Standard library only: owner processes import it too.
"""
from __future__ import annotations

import ipaddress
import re
from typing import NamedTuple

WEB_SCHEMES = ("http", "https")
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_HOST = 253

_SCHEME_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_START_RE = re.compile(r"//([^/?#]*)(.*)", re.S)
_HOST_PORT_RE = re.compile(r"(\[[^\[\]]*\]|[^:\[\]]*)(?::([0-9]{0,5}))?")
_LABEL_RE = re.compile(r"[a-z0-9_-]{1,63}")
# IDNA 2003 and IDNA 2008 give two names for a host with one of these.
_TWO_NAMES = frozenset("\u00df\u1e9e\u03c2\u200c\u200d")


class UnclearURL(ValueError):
    """The URL's host is not one plain host."""


class OtherScheme(UnclearURL):
    """Not a web URL: the scheme is not one the caller takes."""


class WebURL(NamedTuple):
    url: str      # what to contact: the text with the host as read here
    scheme: str
    host: str     # lower case ASCII; an IPv6 address without its brackets
    port: int
    netloc: str   # the host, bracketed when IPv6, with the port if one was given


def _ascii_host(host: str) -> str:
    if host.isascii():
        name = host.lower()
    else:
        if len(host) > MAX_HOST:    # before the encoder, which is slow on a long text
            raise UnclearURL("the host is not a plain name or address")
        if _TWO_NAMES & set(host):
            raise UnclearURL("the host has a letter that two standards read as two names; "
                             "give the host in its xn-- form")
        try:
            name = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise UnclearURL("the host is not a valid name") from None
    labels = name.split(".")
    if len(labels) > 1 and labels[-1] == "":
        labels.pop()    # one trailing dot: the root
    if len(name) > MAX_HOST or not all(_LABEL_RE.fullmatch(label) for label in labels):
        raise UnclearURL("the host is not a plain name or address")
    return name


def read(url: str, schemes: tuple[str, ...] = WEB_SCHEMES) -> WebURL:
    """The one reading of `url`. Raises UnclearURL (OtherScheme for a scheme
    outside `schemes`) when there is none."""
    text = (url or "").strip()
    if _CONTROL_RE.search(text):    # the whole text, before any part of it is read
        raise UnclearURL("control character in the URL")
    m = _SCHEME_RE.match(text)
    scheme = m.group(1).lower() if m else ""
    if scheme not in schemes:
        raise OtherScheme(f"scheme {scheme or '(none)'!r} not allowed (only {'/'.join(schemes)})")
    start = _START_RE.fullmatch(text, m.end())
    if not start:
        raise UnclearURL("URL has no host")
    authority, rest = start.groups()
    if "@" in authority:
        raise UnclearURL("user info in the URL")
    if "\\" in authority:
        raise UnclearURL("backslash in the host part of the URL")
    if any(ch.isspace() for ch in authority):
        raise UnclearURL("white space in the host part of the URL")
    parts = _HOST_PORT_RE.fullmatch(authority)
    if not parts:
        raise UnclearURL("the host part is not a host and a port")
    host, port_text = parts.groups()
    if not host:
        raise UnclearURL("URL has no host")
    port = int(port_text) if port_text else DEFAULT_PORTS.get(scheme, 0)
    if port_text and not 1 <= port <= 65535:
        raise UnclearURL("the port is out of range")
    if host.startswith("["):
        try:
            if "%" in host:
                raise ValueError("zone id")
            host = str(ipaddress.IPv6Address(host[1:-1]))
        except ValueError:
            raise UnclearURL("the host is not a valid IPv6 address") from None
        shown = f"[{host}]"
    else:
        host = shown = _ascii_host(host)
    netloc = f"{shown}:{port}" if port_text else shown
    return WebURL(f"{scheme}://{netloc}{rest}", scheme, host, port, netloc)


def unclear(url: str) -> str:
    """Why a web URL has no one host, or '' when it has one. A text with
    another scheme, or with none, is not judged here."""
    try:
        read(url)
    except OtherScheme:
        return ""
    except UnclearURL as e:
        return str(e)
    return ""
