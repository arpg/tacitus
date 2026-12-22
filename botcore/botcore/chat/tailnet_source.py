"""Which device a request that `tailscale serve` forwards comes from: the
checks the web chat makes before it takes the Tailscale login header.

The peer check (web_frontend.peer_is_tailscaled) proves that tailscaled
opened the loopback connection. That does not prove that another device
sent the request. tailscaled also forwards a connection that this
machine makes to its own tailnet address, and it names this node's owner
for it; tailscaled also makes connections that local programs ask it
for, which no filter on a program's own sockets sees. So the header
counts only when all of these hold:

  * tailscaled is MIN_VERSION or newer. An older daemon also connects to
    loopback for a local program that asks, which then writes every
    header itself, these included.
  * tailscaled uses a kernel TUN device. In userspace networking mode it
    forwards a connection to this node's own tailnet address on to
    127.0.0.1 itself, with the bytes the client wrote, whoever the client
    is.
  * `X-Forwarded-For` is one address inside the tailnet's ranges.
    tailscale serve sets it to the address of the device the request came
    from and replaces any value a client sent, so on tailscaled's own
    connection it is the source device's.
  * That address is not this machine's: not loopback, not a tailnet
    service address, not one of the node's tailnet addresses as the
    daemon reports them, and not an address of any interface here (a bind
    to it fails with EADDRNOTAVAIL only when it is not local).

The node's addresses, the daemon's version and its TUN mode come from
`tailscale status --json`, run as the bot's own user from a fixed path
that only root or that user can write: nothing the assistant's account
can change. A good read is kept TTL_S seconds; a failed one is tried
again after RETRY_S. While none has succeeded the header never counts,
and the pairing cookie stays the way in.

Standard library only: scripts/ea-doctor.py loads this file by path.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import re
import socket
import stat
import subprocess
import threading
import time
from typing import Any, Callable, NamedTuple

# The oldest tailscaled that refuses to connect to loopback for a local
# program.
MIN_VERSION = (1, 98)
MIN_VERSION_TEXT = "1.98"
TAILNET_RANGES = (ipaddress.ip_network("100.64.0.0/10"),
                  ipaddress.ip_network("fd7a:115c:a1e0::/48"))
# tailscaled answers these itself (MagicDNS and the like) on every node.
SERVICE_ADDRS = frozenset({ipaddress.ip_address("100.100.100.100"),
                           ipaddress.ip_address("fd7a:115c:a1e0::53")})
# Where the CLI lives: the Linux packages, the snap, Homebrew and the Mac
# app. Never a PATH lookup: the bot's PATH is no proof of whose file runs.
CLI_PATHS = ("/usr/bin/tailscale", "/usr/sbin/tailscale", "/usr/local/bin/tailscale",
             "/snap/bin/tailscale", "/opt/homebrew/bin/tailscale",
             "/Applications/Tailscale.app/Contents/MacOS/Tailscale")
TTL_S = 60.0
RETRY_S = 30.0
RUN_TIMEOUT_S = 5.0
MAX_STATUS_BYTES = 4 * 1024 * 1024

PAIR = "pair this browser once with the pairing token"
UPGRADE = ("upgrade Tailscale to 1.98 or newer (on Debian or Ubuntu: sudo apt-get update && "
           "sudo apt-get install --only-upgrade tailscale; elsewhere tailscale.com/download), "
           "then restart the bot")
TUN_FIX = ("run tailscaled with its TUN device (without --tun=userspace-networking), then "
           "restart the bot")
NO_CLI = "no Tailscale command at a fixed place on this computer"


class NodeFacts(NamedTuple):
    """What the daemon said about this node: its tailnet addresses, its
    version text (the long form, "1.106.6-t..."; "" when it named none) and
    whether it uses a kernel TUN device (None when it did not say)."""
    addrs: frozenset
    version: str
    tun: bool | None = True


_lock = threading.Lock()
_cache: dict[str, Any] = {"facts": None, "at": 0.0, "why": ""}
_clock = time.monotonic


def _trusted_file(path: str) -> bool:
    """True when `path` resolves to a regular file that only root or this
    user can change: the file and its directory owned by one of them, with
    no write bit for group or others."""
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
        dst = os.stat(os.path.dirname(real) or "/")
    except OSError:
        return False
    me = os.geteuid()
    return (stat.S_ISREG(st.st_mode) and st.st_uid in (0, me) and not st.st_mode & 0o022
            and dst.st_uid in (0, me) and not dst.st_mode & 0o022)


def cli_path() -> str | None:
    """The first trusted CLI in CLI_PATHS; None when there is none."""
    for path in CLI_PATHS:
        if os.path.exists(path) and _trusted_file(path):
            return path
    return None


def parse_version(text: str) -> tuple[int, int] | None:
    """(major, minor) of a version text such as "1.106.6-t30c547a20"; None
    when it does not start with one."""
    m = re.match(r"\s*(\d{1,4})\.(\d{1,5})(?:\.\d+)?(?:[-+ ]|$)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_status(text: str) -> NodeFacts | None:
    """The node's facts from `tailscale status --json`: the top-level
    TailscaleIPs and Self.TailscaleIPs, Version and TUN. None when the text
    is not that JSON or names no address."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    raw: list = []
    for block in (data, data.get("Self")):
        if isinstance(block, dict) and isinstance(block.get("TailscaleIPs"), list):
            raw.extend(block["TailscaleIPs"])
    addrs = set()
    for a in raw:
        try:
            addrs.add(ipaddress.ip_address(str(a)))
        except ValueError:
            continue
    if not addrs:
        return None
    version = data.get("Version")
    tun = data.get("TUN")
    return NodeFacts(frozenset(addrs), version if isinstance(version, str) else "",
                     tun if isinstance(tun, bool) else None)


def read_facts(run: Callable[..., Any] = subprocess.run) -> tuple[NodeFacts | None, str]:
    """(the node's facts, "") from the daemon, or (None, why not)."""
    cli = cli_path()
    if cli is None:
        return None, NO_CLI
    try:
        r = run([cli, "status", "--json", "--peers=false"], capture_output=True, text=True,
                timeout=RUN_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"`tailscale status` did not run ({type(e).__name__})"
    if r.returncode != 0:
        return None, "`tailscale status` failed; is tailscaled running and signed in?"
    facts = parse_status((r.stdout or "")[:MAX_STATUS_BYTES])
    if facts is None:
        return None, "`tailscale status` named no tailnet address for this computer"
    return facts, ""


def node_facts(refresh: bool = False) -> NodeFacts | None:
    """The node's facts, read once and kept TTL_S (a failure RETRY_S);
    `refresh` reads again unless the last read is under RETRY_S old (a
    daemon that was just started or upgraded). None while the daemon
    cannot be read."""
    now = _clock()
    with _lock:
        at, facts = _cache["at"], _cache["facts"]
        age = now - at
        if at > 0 and age < (TTL_S if facts is not None else RETRY_S) \
                and not (refresh and age >= RETRY_S):
            return facts
        facts, why = read_facts()
        _cache.update(facts=facts, at=now, why=why)
        return facts


def last_problem() -> str:
    """Why the last read of the daemon failed; "" after a good one."""
    with _lock:
        return _cache["why"]


def daemon_problem(facts: NodeFacts | None) -> tuple[str, str]:
    """(why this daemon rules the header out, the fix); ("", "") when it
    does not or was not read."""
    if facts is None:
        return "", ""
    got = parse_version(facts.version)
    if got is None:
        return "the Tailscale daemon did not say its version", UPGRADE
    if got < MIN_VERSION:
        return f"Tailscale {got[0]}.{got[1]} is older than {MIN_VERSION_TEXT}", UPGRADE
    if facts.tun is not True:
        return "Tailscale runs in userspace networking mode here", TUN_FIX
    return "", ""


def forwarded_source(values: list[str]) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The one address in the X-Forwarded-For values; None when there is
    not exactly one header holding exactly one plain address (no list, no
    port, no zone)."""
    if len(values) != 1:
        return None
    text = str(values[0]).strip()
    if not text or any(c in text for c in ",%[] \t"):
        return None
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def is_local_address(ip, make: Callable[..., Any] = socket.socket) -> bool:
    """True when `ip` is an address of this machine, as a bind to it says;
    any answer other than EADDRNOTAVAIL counts as local (so a host that
    lets anything bind any address refuses every source). A host with no
    IPv6 at all has no local IPv6 address."""
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        s = make(family, socket.SOCK_STREAM)
    except OSError as e:
        return not (ip.version == 6 and e.errno == errno.EAFNOSUPPORT)
    try:
        s.bind((str(ip), 0))
    except OSError as e:
        return e.errno != errno.EADDRNOTAVAIL
    finally:
        s.close()
    return True


def refusal(forwarded: list[str], facts: NodeFacts | None,
            local: Callable[[Any], bool] | None = None) -> str:
    """Why the login header does not count on this request, as the 401
    hint says it; "" when it counts. Called only for a connection the
    peer check took as tailscaled's. `local` stands in for
    is_local_address."""
    if facts is None:
        return f"the Tailscale daemon could not be read, so its sign-in is off; {PAIR}"
    why, fix = daemon_problem(facts)
    if why:
        return f"{why}, so its sign-in is off; {fix}, or {PAIR}"
    ip = forwarded_source(forwarded)
    if ip is None:
        return f"tailscale serve named no source device for this request; {PAIR}"
    if ip.is_loopback or ip.is_unspecified or ip in SERVICE_ADDRS or ip in facts.addrs:
        return f"this request came from this computer, not from another device; {PAIR}"
    if not any(ip.version == n.version and ip in n for n in TAILNET_RANGES):
        return f"this request came from outside the tailnet; {PAIR}"
    if (local or is_local_address)(ip):
        return f"this request came from this computer, not from another device; {PAIR}"
    return ""


def describe(facts: NodeFacts | None, why: str = "") -> tuple[str, str, str]:
    """(level, detail, fix) for the doctor's row: "ok", "info" (no
    Tailscale here) or "warn"."""
    if facts is None:
        if why == NO_CLI:
            return ("info", f"{why}; the web chat takes the pairing token only", "")
        return ("warn", f"{why or 'the Tailscale daemon could not be read'}; the web chat "
                f"takes the pairing token only until it can read it",
                "check `tailscale status` as yourself, then restart the bot")
    problem, fix = daemon_problem(facts)
    if problem:
        return ("warn", f"{problem}; the web chat takes the pairing token only until that "
                f"changes", fix)
    got = parse_version(facts.version)
    return ("ok", f"Tailscale {got[0]}.{got[1]}: the login counts only from another device "
            f"of the tailnet; a browser on this computer pairs once with the token", "")
