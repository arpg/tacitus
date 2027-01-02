"""Whether a request came from `tailscale serve`, and from which device:
the checks the web chat makes before it takes the Tailscale login header.

tailscale serve reaches the chat one of two ways.

  The Unix socket (Linux; the strong way). The chat listens on a socket
  in the owner-private directory, which no other account can open. On
  each connection the kernel names the connecting process (SO_PEERCRED);
  it must be root and the Tailscale daemon itself (unix_peer, is_daemon).
  The socket takes no TCP at all, so nothing that can make a loopback TCP
  connection can pass for tailscale serve there.

  Loopback TCP (the weaker way). The peer check (web_frontend) proves
  that a socket of tailscaled's opened the connection. That is proof only
  while no local program can have tailscaled carry bytes of its own to
  the chat's port. So over TCP the header also needs a kernel TUN device
  (in userspace networking mode tailscaled forwards a connection to the
  node's own address on to loopback with the client's bytes), and either
  a daemon release this module knows to be safe for it (DIAL_SAFE) or
  proof that the assistant's account cannot use tailscaled's local API at
  all (resident_blocked: the socket directory's ACL or mode, a daemon
  started after the root step's drop-in denied it, and no proxy listener
  of the daemon's own; read as the owner). A Mac has no such proof: there
  only a listed release counts (resident_blocked is False on a Mac). The
  root step still denies the assistant's account direct access to the
  daemon's local API there, as defence in depth
  (resident_direct_access_denied_mac, for the audit and the doctor).

Either way the request must come from another device of the tailnet:

  * tailscaled is MIN_VERSION or newer;
  * `X-Forwarded-For` is one address inside the tailnet's ranges.
    tailscale serve sets it to the address of the device the request came
    from and replaces any value a client sent;
  * that address is not this machine's: not loopback, not a tailnet
    service address, not one of the node's tailnet addresses as the
    daemon reports them, and not an address of any interface here
    (interface_addresses, and a bind test while the kernel lets nothing
    bind an address it does not hold).

The node's addresses, the daemon's version, its TUN mode and the Unix
targets of its serve routes come from `tailscale status --json` and
`tailscale serve status --json`, run as the bot's own user from a fixed
path that only root or that user can write. A good read is kept TTL_S
seconds; a failed one is tried again after RETRY_S. While none has
succeeded the header never counts, and the pairing cookie stays the way
in. The read runs outside the lock: one caller reads, the others take
the last answer (or wait up to WAIT_S for the first one).

Standard library only: scripts/ea-doctor.py loads this file by path.
"""
from __future__ import annotations

import errno
import ipaddress
import json
import os
import pwd
import re
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Callable, NamedTuple

# A Mac: only a listed release counts (no proof lifts the release rule
# there), and there is no Unix socket to switch tailscale serve to.
DARWIN = sys.platform == "darwin"
# The oldest tailscaled the header counts from at all.
MIN_VERSION = (1, 98)
MIN_VERSION_TEXT = "1.98"
# The daemon releases the header counts from over loopback TCP while the
# assistant's account can still use tailscaled's local API: (first, last)
# minor releases, inclusive; a last of None takes every later one. A
# release known to be safe for this joins the table.
DIAL_SAFE: tuple[tuple[tuple[int, int], tuple[int, int] | None], ...] = (((1, 98), (1, 98)),)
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
# tailscaled's local API socket on Linux (the package's, and the snap's).
DAEMON_SOCKETS = ("/run/tailscale/tailscaled.sock", "/var/run/tailscale/tailscaled.sock",
                  "/var/snap/tailscale/common/socket/tailscaled.sock")
DAEMON_UNITS = ("tailscaled.service", "snap.tailscale.tailscaled.service")
# The drop-in the root step gives the daemon's unit: before the daemon
# starts it denies the assistant's account the socket's directory
# (deploy/enable-resident-netpolicy.sh).
DROPIN_DIR = "/etc/systemd/system"
DENY_DROPIN = "ea-api-deny.conf"
# Daemon flags that open a local listener of their own (a SOCKS5 or HTTP
# proxy any local program may use), which no socket ACL covers.
PROXY_FLAGS = ("--socks5-server", "--outbound-http-proxy-listen")
# The owner a drop-in must have (root).
_ROOT_UID = 0
SYSTEMCTL = ("/usr/bin/systemctl", "/bin/systemctl")
TTL_S = 60.0
RETRY_S = 30.0
WAIT_S = 2.0
RUN_TIMEOUT_S = 5.0
MAX_STATUS_BYTES = 4 * 1024 * 1024

PAIR = "pair this browser once with the pairing token"
UPGRADE = ("upgrade Tailscale to 1.98 or newer (on Debian or Ubuntu: sudo apt-get update && "
           "sudo apt-get install --only-upgrade tailscale; elsewhere tailscale.com/download), "
           "then restart the bot")
TUN_FIX = ("run tailscaled with its TUN device (without --tun=userspace-networking), then "
           "restart the bot")
# The root step that takes tailscaled's local API away from the
# assistant's account (docs/security-model.md, Web chat).
LOCAL_API_STEP = "sudo bash deploy/enable-resident-netpolicy.sh"
NO_CLI = "no Tailscale command at a fixed place on this computer"
# The owner's command that prints a one-time pairing code (link and QR).
PAIR_STEP = "python3 scripts/webchat-pair.py"
# What a Mac does until a listed release runs there.
MAC_WAIT = ("each browser pairs once with a one-time code (Settings, then Pair a browser, or "
            f"{PAIR_STEP} on this computer); the Tailscale sign-in starts to count with no "
            "step once a release the chat lists as safe runs here")
TCP_WEAK = ("header sign-in runs over loopback TCP, the weaker mode: it rests on tailscaled "
            "carrying no other program's bytes to the chat's port")

# POSIX ACL entry tags (the system.posix_acl_access attribute).
_ACL_USER_OBJ, _ACL_USER, _ACL_GROUP_OBJ, _ACL_GROUP, _ACL_MASK, _ACL_OTHER = (
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20)


class NodeFacts(NamedTuple):
    """What the daemon said about this node: its tailnet addresses, its
    version text (the long form, "1.106.6-t..."; "" when it named none),
    whether it uses a kernel TUN device (None when it did not say), and the
    Unix socket paths its serve routes proxy to (None when its serve
    config could not be read)."""
    addrs: frozenset
    version: str
    tun: bool | None = True
    serve_unix: frozenset | None = frozenset()


_lock = threading.Lock()
_cache: dict[str, Any] = {"facts": None, "at": 0.0, "why": "", "reading": None}
_clock = time.monotonic
_pids: dict[str, Any] = {"pids": frozenset(), "at": 0.0}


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


def _first_trusted(paths) -> str | None:
    for path in paths:
        if os.path.exists(path) and _trusted_file(path):
            return path
    return None


def cli_path() -> str | None:
    """The first trusted CLI in CLI_PATHS; None when there is none."""
    return _first_trusted(CLI_PATHS)


def parse_version(text: str) -> tuple[int, int] | None:
    """(major, minor) of a version text such as "1.106.6-t30c547a20"; None
    when it does not start with one."""
    m = re.match(r"\s*(\d{1,4})\.(\d{1,5})(?:\.\d+)?(?:[-+ ]|$)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def dial_safe(version: tuple[int, int] | None) -> bool:
    """True for a release in DIAL_SAFE."""
    if version is None:
        return False
    return any(first <= version and (last is None or version <= last) for first, last in DIAL_SAFE)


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


def parse_serve_unix(text: str) -> frozenset | None:
    """The Unix socket paths the serve routes in `tailscale serve status
    --json` proxy to (a handler's Proxy "unix:<path>"); an empty set for
    an empty config; None when the text is not that JSON."""
    text = (text or "").strip()
    if not text:
        return frozenset()
    try:
        cfg = json.loads(text)
    except ValueError:
        return None
    if not isinstance(cfg, dict):
        return None
    out = set()
    for web in (cfg.get("Web") or {}).values():
        for handler in ((web or {}).get("Handlers") or {}).values():
            proxy = (handler or {}).get("Proxy") if isinstance(handler, dict) else None
            if isinstance(proxy, str) and "unix:" in proxy:
                path = proxy.split("unix:", 1)[1].split("?", 1)[0]
                if path.startswith("/"):
                    out.add(os.path.normpath(path))
    return frozenset(out)


def read_facts(run: Callable[..., Any] = subprocess.run) -> tuple[NodeFacts | None, str]:
    """(the node's facts, "") from the daemon, or (None, why not)."""
    cli = cli_path()
    if cli is None:
        return None, NO_CLI
    kw = dict(capture_output=True, text=True, timeout=RUN_TIMEOUT_S, stdin=subprocess.DEVNULL)
    try:
        r = run([cli, "status", "--json", "--peers=false"], **kw)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"`tailscale status` did not run ({type(e).__name__})"
    if r.returncode != 0:
        return None, "`tailscale status` failed; is tailscaled running and signed in?"
    facts = parse_status((r.stdout or "")[:MAX_STATUS_BYTES])
    if facts is None:
        return None, "`tailscale status` named no tailnet address for this computer"
    serve_unix = None
    try:
        s = run([cli, "serve", "status", "--json"], **kw)
        if s.returncode == 0:
            serve_unix = parse_serve_unix((s.stdout or "")[:MAX_STATUS_BYTES])
    except (OSError, subprocess.SubprocessError):
        pass
    return facts._replace(serve_unix=serve_unix), ""


def node_facts(refresh: bool = False) -> NodeFacts | None:
    """The node's facts, read once and kept TTL_S (a failure RETRY_S);
    `refresh` reads again unless the last read is under RETRY_S old (a
    daemon that was just started or upgraded). None while the daemon
    cannot be read. One caller reads at a time, outside the lock; the
    others take the last answer, or wait up to WAIT_S for the first."""
    now = _clock()
    with _lock:
        at, facts = _cache["at"], _cache["facts"]
        age = now - at
        if at > 0 and age < (TTL_S if facts is not None else RETRY_S) \
                and not (refresh and age >= RETRY_S):
            return facts
        flight = _cache.get("reading")
        if flight is None:
            flight = _cache["reading"] = threading.Event()
            mine = True
        else:
            mine = False
    if not mine:
        if facts is not None:
            return facts
        flight.wait(WAIT_S)
        with _lock:
            return _cache["facts"]
    try:
        facts, why = read_facts()
    except Exception as e:  # a failed read is a refusal, never a crash
        facts, why = None, f"`tailscale status` did not run ({type(e).__name__})"
    with _lock:
        _cache.update(facts=facts, at=_clock(), why=why, reading=None)
    flight.set()
    return facts


def last_problem() -> str:
    """Why the last read of the daemon failed; "" after a good one."""
    with _lock:
        return _cache["why"]


def routes_to(facts: NodeFacts | None, path: str) -> bool | None:
    """Whether a serve route proxies to the Unix socket `path`; None when
    the serve config could not be read."""
    if facts is None or facts.serve_unix is None:
        return None
    return bool(path) and os.path.normpath(path) in facts.serve_unix


def daemon_problem(facts: NodeFacts | None, *, transport: str = "tcp",
                   blocked: bool = False) -> tuple[str, str]:
    """(why this daemon rules the header out on `transport`, the fix);
    ("", "") when it does not or was not read. `blocked`: the assistant's
    account cannot use tailscaled's local API (resident_blocked)."""
    if facts is None:
        return "", ""
    got = parse_version(facts.version)
    if got is None:
        return "the Tailscale daemon did not say its version", UPGRADE
    if got < MIN_VERSION:
        return f"Tailscale {got[0]}.{got[1]} is older than {MIN_VERSION_TEXT}", UPGRADE
    if transport != "tcp":
        return "", ""
    if facts.tun is not True:
        return "Tailscale runs in userspace networking mode here", TUN_FIX
    if DARWIN and not dial_safe(got):
        # A Mac has no Unix socket for tailscale serve and no proof that
        # lifts the release rule: only a listed release counts there.
        return (f"on a Mac the chat trusts the Tailscale sign-in only on a release it lists as "
                f"safe, and Tailscale {got[0]}.{got[1]} is not one", MAC_WAIT)
    if not dial_safe(got) and not blocked:
        return (f"over loopback TCP the chat trusts Tailscale {got[0]}.{got[1]} only while the "
                "assistant's account cannot use tailscaled's local API",
                f"switch tailscale serve to the chat's Unix socket, or run {LOCAL_API_STEP}")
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


def interface_addresses(fib: str = "/proc/net/fib_trie",
                        inet6: str = "/proc/net/if_inet6") -> frozenset | None:
    """Every address the interfaces of this machine hold, from the kernel's
    tables (Linux); None where they cannot be read."""
    try:
        fib_text = open(fib, encoding="ascii", errors="replace").read()
        v6_text = open(inet6, encoding="ascii", errors="replace").read() \
            if os.path.exists(inet6) else ""
    except OSError:
        return None
    out = set()
    leaf = None
    for line in fib_text.splitlines():
        s = line.strip()
        if s.startswith("|-- "):
            leaf = s[4:].strip()
        elif s == "/32 host LOCAL" and leaf:
            try:
                out.add(ipaddress.ip_address(leaf))
            except ValueError:
                pass
    for line in v6_text.splitlines():
        f = line.split()
        if f and len(f[0]) == 32:
            try:
                out.add(ipaddress.ip_address(int(f[0], 16)))
            except ValueError:
                pass
    return frozenset(out)


def nonlocal_bind() -> bool:
    """True when the kernel lets a program bind an address this machine
    does not hold, so a bind proves nothing."""
    for p in ("/proc/sys/net/ipv4/ip_nonlocal_bind", "/proc/sys/net/ipv6/ip_nonlocal_bind"):
        try:
            if open(p).read().strip() not in ("", "0"):
                return True
        except OSError:
            continue
    return False


def is_local_address(ip, make: Callable[..., Any] = socket.socket, *,
                     addrs: frozenset | None | bool = False, loose: bool | None = None) -> bool:
    """True when `ip` is an address of this machine: in the interfaces'
    table, or, while the kernel binds only addresses it holds, as a bind
    to it says (any answer but EADDRNOTAVAIL counts as local). With
    non-local binds allowed and no table, every address counts as local.
    A host with no IPv6 at all has no local IPv6 address. `addrs` and
    `loose` stand in for interface_addresses() and nonlocal_bind()."""
    table = interface_addresses() if addrs is False else addrs
    if table and ip in table:
        return True
    if nonlocal_bind() if loose is None else loose:
        return table is None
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
            local: Callable[[Any], bool] | None = None, *, transport: str = "tcp",
            blocked: bool = False, pair: str = PAIR) -> str:
    """Why the login header does not count on this request, as the 401
    hint says it; "" when it counts. Called only for a connection proven
    to be the daemon's (the TCP peer check, or the Unix socket's peer).
    `local` stands in for is_local_address; `pair` is the pairing step."""
    if facts is None:
        return f"the Tailscale daemon could not be read, so its sign-in is off; {pair}"
    why, fix = daemon_problem(facts, transport=transport, blocked=blocked)
    if why:
        return f"{why}, so its sign-in is off; {fix}, or {pair}"
    ip = forwarded_source(forwarded)
    if ip is None:
        return f"tailscale serve named no source device for this request; {pair}"
    if ip.is_loopback or ip.is_unspecified or ip in SERVICE_ADDRS or ip in facts.addrs:
        return f"this request came from this computer, not from another device; {pair}"
    if not any(ip.version == n.version and ip in n for n in TAILNET_RANGES):
        return f"this request came from outside the tailnet; {pair}"
    if (local or is_local_address)(ip):
        return f"this request came from this computer, not from another device; {pair}"
    return ""


# ── the Unix socket's peer ─────────────────────────────────────────────

def unix_peer(conn: socket.socket) -> tuple[int, int, int] | None:
    """(pid, uid, gid) of the process that connected to this Unix socket,
    as the kernel recorded it (SO_PEERCRED); None where it cannot say."""
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        pid, uid, gid = struct.unpack("3i", raw)
    except (OSError, struct.error):
        return None
    return pid, uid, gid


def _exe(pid: int) -> str | None:
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None


def _comm(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


def daemon_main_pids(refresh: bool = False,
                     run: Callable[..., Any] = subprocess.run) -> frozenset | None:
    """The main pids systemd records for the Tailscale daemon's units,
    looked up as this user and kept until `refresh` (at most once in
    RETRY_S); None on a host without systemctl."""
    tool = _first_trusted(SYSTEMCTL)
    if tool is None:
        return None
    now = _clock()
    with _lock:
        if _pids["at"] > 0 and not (refresh and now - _pids["at"] >= RETRY_S):
            return _pids["pids"]
    pids = set()
    for unit in DAEMON_UNITS:
        try:
            r = run([tool, "show", "--property=MainPID", "--value", unit], capture_output=True,
                    text=True, timeout=RUN_TIMEOUT_S, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0 and r.stdout.strip().isdigit() and int(r.stdout.strip()) > 0:
            pids.add(int(r.stdout.strip()))
    with _lock:
        _pids.update(pids=frozenset(pids), at=_clock())
    return frozenset(pids)


def is_daemon(pid: int, uid: int) -> bool:
    """True when the process `pid`, running as `uid`, is the Tailscale
    daemon: root, and its executable is `tailscaled` (/proc/<pid>/exe, where
    this user may read it), else its pid is the daemon unit's main pid in
    systemd, else (no systemd) its name is tailscaled."""
    if uid != 0 or pid <= 0:
        return False
    exe = _exe(pid)
    if exe is not None:
        return os.path.basename(exe.removesuffix(" (deleted)")) == "tailscaled"
    pids = daemon_main_pids()
    if pids is None:
        return _comm(pid) == "tailscaled"
    return pid in pids or pid in (daemon_main_pids(refresh=True) or ())


# ── whether the assistant's account can use tailscaled's local API ────

def _acl(path: str) -> list[tuple[int, int, int]] | None:
    """The access ACL of `path` as (tag, perm, id) entries; None when it has
    none beyond its mode."""
    getx = getattr(os, "getxattr", None)
    if getx is None:
        return None
    try:
        raw = getx(path, "system.posix_acl_access")
    except OSError:
        return None
    if len(raw) < 4 or struct.unpack_from("<I", raw)[0] != 2 or (len(raw) - 4) % 8:
        raise ValueError("an ACL in a form this check does not read")
    return [struct.unpack_from("<HHI", raw, off) for off in range(4, len(raw), 8)]


def grants(st: os.stat_result, acl: list | None, uid: int, gids: set, bit: int) -> bool:
    """Whether a process of `uid` with groups `gids` gets permission `bit`
    (4 read, 2 write, 1 search) on a file with stat `st` and access ACL
    `acl`, by the POSIX rules: the owner, a named user, the groups, then
    others; named users and groups are cut by the mask."""
    if uid == 0:
        return True
    mode = st.st_mode
    if acl is None:
        if uid == st.st_uid:
            return bool((mode >> 6) & bit)
        if st.st_gid in gids:
            return bool((mode >> 3) & bit)
        return bool(mode & bit)
    entries = {(t, i) if t in (_ACL_USER, _ACL_GROUP) else (t, None): p for t, p, i in acl}
    mask = entries.get((_ACL_MASK, None), 7)
    if uid == st.st_uid:
        return bool(entries.get((_ACL_USER_OBJ, None), 0) & bit)
    if (_ACL_USER, uid) in entries:
        return bool(entries[(_ACL_USER, uid)] & mask & bit)
    matched = False
    for (tag, gid), perm in entries.items():
        if (tag == _ACL_GROUP_OBJ and st.st_gid in gids) or (tag == _ACL_GROUP and gid in gids):
            matched = True
            if perm & mask & bit:
                return True
    if matched:
        return False
    return bool(entries.get((_ACL_OTHER, None), 0) & bit)


def unit_show(unit: str, props: tuple[str, ...],
              run: Callable[..., Any] = subprocess.run) -> dict | None:
    """The properties systemd gives for `unit`, read as this user; None on a
    host without systemctl or when it does not answer."""
    tool = _first_trusted(SYSTEMCTL)
    if tool is None:
        return None
    try:
        r = run([tool, "show", unit, "--property=" + ",".join(props)], capture_output=True,
                text=True, timeout=RUN_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)


def daemon_unit(show: Callable[..., dict | None] | None = None) -> tuple[str, dict] | None:
    """(unit, its properties) for the daemon unit that runs now; None when
    none does or systemd cannot say."""
    for unit in DAEMON_UNITS:
        info = (show or unit_show)(unit, ("MainPID", "ExecMainStartTimestampMonotonic",
                                          "DropInPaths"))
        if info and str(info.get("MainPID", "0")).isdigit() and int(info["MainPID"]) > 0:
            return unit, info
    return None


def deny_started(unit: str, info: dict, *, clock_offset: float | None = None) -> bool:
    """True when the daemon unit started after the root step's drop-in was
    in place: the drop-in is root's alone, holds the ExecStartPre line,
    systemd loaded it, and the main process started after its last change
    (its mtime, on the monotonic clock systemd's start time is on).
    `clock_offset` stands in for time.time() - time.monotonic()."""
    path = os.path.join(DROPIN_DIR, f"{unit}.d", DENY_DROPIN)
    try:
        st = os.lstat(path)
        text = open(path, encoding="utf-8", errors="replace").read()
        started = int(info.get("ExecMainStartTimestampMonotonic", "0")) / 1e6
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_uid != _ROOT_UID or st.st_mode & 0o022:
        return False
    if "ExecStartPre=+" not in text or path not in str(info.get("DropInPaths", "")).split():
        return False
    offset = time.time() - time.monotonic() if clock_offset is None else clock_offset
    return started > 0 and started > st.st_mtime - offset


def daemon_proxies(pid: int, proc: str = "/proc") -> bool | None:
    """True when the daemon runs with a local proxy listener of its own
    (PROXY_FLAGS); False when its command line names none; None when it
    cannot be read (which never counts as blocked)."""
    try:
        with open(f"{proc}/{pid}/cmdline", "rb") as f:
            args = f.read().split(b"\0")
    except OSError:
        return None
    return any(a.decode("utf-8", "replace").startswith(PROXY_FLAGS) for a in args)


_UNSET = object()


def resident_blocked(user: str, paths=DAEMON_SOCKETS, *, unit: Any = _UNSET,
                     proxies: Callable[[int], bool | None] | None = None) -> bool | None:
    """True only when the account `user` provably cannot use tailscaled's
    local API, read as this user: every daemon socket's directory refuses
    it search (an ACL entry or the mode), the daemon started after the root
    step's drop-in put that deny in place before the socket existed (so no
    connection from before it survives), and the daemon opens no proxy
    listener of its own. False when anything of that does not hold or
    cannot be read; None with no such account or no socket. `unit` and
    `proxies` stand in for daemon_unit() and daemon_proxies(). False on a
    Mac: what the root step does there (resident_direct_access_denied_mac)
    denies the account's direct access only, and lifts nothing."""
    if DARWIN:
        return False
    if not user:
        return None
    try:
        pw = pwd.getpwnam(user)
        gids = set(os.getgrouplist(user, pw.pw_gid))
    except (KeyError, OSError):
        return None
    found = False
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if not stat.S_ISSOCK(st.st_mode):
            continue
        found = True
        d = os.path.dirname(os.path.realpath(p))
        try:
            if grants(os.stat(d), _acl(d), pw.pw_uid, gids, 1):
                return False
        except (OSError, ValueError):
            return False
    if not found:
        return None
    got = daemon_unit() if unit is _UNSET else unit
    if not got or not deny_started(got[0], got[1]):
        return False
    return (proxies or daemon_proxies)(int(got[1]["MainPID"])) is False


# ── macOS: the assistant account's direct access to the local API ────
#
# Defence in depth, never a proof for the header. A Mac's Tailscale
# daemons have two kinds of local API endpoint: the standalone app's (a
# loopback TCP port whose requests need the token in a root-owned file,
# /Library/Tailscale/sameuserproof-<port>) and the open-source daemon's
# Unix socket. The root step's loader (deploy/macos/
# resident-netpolicy-load.sh, run as root every minute) denies the
# assistant's account the standalone app's folder, with entries new files
# there inherit, and the daemon's socket (after the daemon makes it: it
# lives in a shared folder no deny can cover); checks as that account that
# a read and a connect fail; looks, as a best effort, for a connection of
# that account's to a daemon socket left from before the deny; and writes
# what it found to its state file. pf, which the same loader keeps in
# effect, refuses that account every address of this Mac, so the token's
# port and any listener of the daemon's are closed to it as well. This
# covers the account's own reach; it does not cover a socket some other
# root process makes, which is why it lifts no rule.

MAC_TS_DIR = "/Library/Tailscale"
MAC_SOCKETS = ("/var/run/tailscaled.socket",)
MAC_STATE = "/var/run/ea-resident-netpolicy.state"
# How old the loader's last word may be (it runs every minute).
MAC_STATE_MAX_AGE_S = 180.0
_MAC_ACL_EXTENDED = 0x00000100


def mac_endpoints(ts_dir: str = MAC_TS_DIR, sockets=MAC_SOCKETS) -> list[tuple[str, str]]:
    """(path, "token" or "socket") for each local API endpoint of a
    Tailscale daemon on this Mac."""
    out = []
    try:
        names = sorted(os.listdir(ts_dir))
    except OSError:
        names = []
    for name in names:
        p = os.path.join(ts_dir, name)
        try:
            if name.startswith("sameuserproof-") and name[len("sameuserproof-"):].isdigit() \
                    and stat.S_ISREG(os.lstat(p).st_mode):
                out.append((p, "token"))
        except OSError:
            continue
    for p in sockets:
        try:
            if stat.S_ISSOCK(os.lstat(p).st_mode):
                out.append((p, "socket"))
        except OSError:
            continue
    return out


def parse_mac_acl(text: str) -> list[tuple[str, int, str, frozenset]]:
    """acl_to_text's form of a macOS ACL as (kind, id, "allow" or "deny",
    rights) entries, in order. ValueError for a line it does not read (an
    entry for a uuid with no account, for one)."""
    lines = (text or "").splitlines()
    if not lines or not lines[0].startswith("!#acl"):
        raise ValueError("not an ACL text")
    out = []
    for line in lines[1:]:
        if not line.strip():
            continue
        f = line.split(":")
        # kind:uuid:name:id:allow|deny[,flags]:rights
        verdict = f[4].split(",", 1)[0] if len(f) == 6 else ""
        if len(f) != 6 or f[0] not in ("user", "group") or verdict not in ("allow", "deny") \
                or not f[3].isdigit():
            raise ValueError(f"an ACL entry this check does not read: {line!r}")
        out.append((f[0], int(f[3]), verdict, frozenset(f[5].split(","))))
    return out


def mac_acl(path: str) -> list[tuple[str, int, str, frozenset]] | None:
    """The extended ACL of `path` (acl_get_file), None when it has none."""
    import ctypes
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    lib.acl_get_file.restype = ctypes.c_void_p
    lib.acl_get_file.argtypes = (ctypes.c_char_p, ctypes.c_int)
    lib.acl_to_text.restype = ctypes.c_void_p
    lib.acl_to_text.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ssize_t))
    lib.acl_free.argtypes = (ctypes.c_void_p,)
    acl = lib.acl_get_file(os.fsencode(path), _MAC_ACL_EXTENDED)
    if not acl:
        if ctypes.get_errno() == errno.ENOENT:
            return None
        raise OSError(ctypes.get_errno(), f"no ACL read for {path}")
    try:
        n = ctypes.c_ssize_t(0)
        txt = lib.acl_to_text(acl, ctypes.byref(n))
        if not txt:
            raise OSError(ctypes.get_errno(), f"no ACL text for {path}")
        try:
            return parse_mac_acl(ctypes.string_at(txt, n.value).decode("utf-8", "replace"))
        finally:
            lib.acl_free(txt)
    finally:
        lib.acl_free(acl)


def mac_grants(st: os.stat_result, acl: list | None, uid: int, gids: set, right: str) -> bool:
    """Whether a process of `uid` with groups `gids` gets `right` ("read"
    or "write") on a file with stat `st` and macOS ACL `acl`: the first
    entry for that user or one of those groups that names the right
    decides; with none, the mode."""
    if uid == 0:
        return True
    for kind, ident, verdict, rights in acl or ():
        if right in rights and ((kind == "user" and ident == uid)
                                or (kind == "group" and ident in gids)):
            return verdict == "allow"
    bit = 4 if right == "read" else 2
    if uid == st.st_uid:
        return bool((st.st_mode >> 6) & bit)
    if st.st_gid in gids:
        return bool((st.st_mode >> 3) & bit)
    return bool(st.st_mode & bit)


def _root_file(st: os.stat_result) -> bool:
    return st.st_uid == _ROOT_UID and not st.st_mode & 0o022


def mac_state(path: str = MAC_STATE, trusted: Callable[[os.stat_result], bool] = _root_file,
              ) -> dict | None:
    """The loader's key=value lines, from a regular file root alone can
    change in a directory root owns (only root, or the daemon group whose
    one member is root, may write it); None otherwise."""
    try:
        st = os.lstat(path)
        dst = os.stat(os.path.dirname(path) or "/")
        if not stat.S_ISREG(st.st_mode) or not trusted(st):
            return None
        if not (trusted(dst) or (dst.st_uid == st.st_uid and dst.st_gid in (0, 1)
                                 and not dst.st_mode & 0o002)):
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(65536)
    except OSError:
        return None
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def resident_direct_access_denied_mac(user: str, *, now: float | None = None,
                                      state: dict | None = None,
                                      endpoints: list[tuple[str, str]] | None = None,
                                      acl: Callable[[str], list | None] = mac_acl) -> bool | None:
    """True when the account `user`'s direct access to the local API of
    every Tailscale daemon on this Mac is denied: the loader's state is at
    most MAC_STATE_MAX_AGE_S old, says pf's policy is in effect and the
    direct access denied, and names every endpoint there is now by its
    inode; and, read again as the owner, each endpoint's mode and ACL
    refuse the account (a read of a token, a write, which a connect needs,
    to a socket). Defence in depth for the audit and the doctor, never a
    proof for the header. False when anything of that does not hold or
    cannot be read; None with no such account or no endpoint. `state`,
    `endpoints` and `acl` stand in for mac_state(), mac_endpoints() and
    mac_acl()."""
    if not user:
        return None
    try:
        pw = pwd.getpwnam(user)
        gids = set(os.getgrouplist(user, pw.pw_gid))
    except (KeyError, OSError):
        return None
    eps = mac_endpoints() if endpoints is None else endpoints
    if not eps:
        return None
    got = mac_state() if state is None else state
    if not got:
        return False
    try:
        age = (time.time() if now is None else now) - float(got.get("time", ""))
    except ValueError:
        return False
    if not -5.0 <= age <= MAC_STATE_MAX_AGE_S:
        return False
    if got.get("in_effect") != "1" or got.get("api_direct") != "denied":
        return False
    judged = set(got.get("api_direct_judged", "").split())
    for path, kind in eps:
        try:
            st = os.lstat(path)
            if f"{path}@{st.st_ino}" not in judged:
                return False
            if mac_grants(st, acl(path), pw.pw_uid, gids, "read" if kind == "token" else "write"):
                return False
        except (OSError, ValueError):
            return False
    return True


# ── the sign-in's standing, for the doctor and the status light ───────

def grace_date(until: float) -> str:
    """The day a grace ends, as the owner reads it (local time)."""
    return time.strftime("%Y-%m-%d", time.localtime(until))


class Posture(tuple):
    """What posture() returns: the tuple (level, detail, fix), and `judged`,
    whether the sign-in itself was judged. False means the daemon could not
    be read or reports a problem of its own (a bot start before the daemon
    answers, a daemon restart): the level says nothing yet about how the
    sign-in runs, and a reader that waits for the sign-in to change
    (status_light's check behind the grace notice) waits on."""
    judged: bool

    def __new__(cls, level: str, detail: str, fix: str, *, judged: bool) -> "Posture":
        self = super().__new__(cls, (level, detail, fix))
        self.judged = bool(judged)
        return self


def posture(facts: NodeFacts | None, why: str = "", *, socket_path: str = "",
            tcp_mode: str = "auto", blocked: bool | None = None,
            serve_line: str = "", grace_until: float | None = None,
            now: float | None = None) -> Posture:
    """(level, detail, fix), as a Posture: "ok", "info" (no Tailscale
    here), "warn", or "problem" while an install's grace keeps header
    sign-in over TCP on a release the chat would otherwise refuse there (it
    ends on a date). `socket_path` is the chat's Unix socket ("" when it
    has none), `tcp_mode` the web block's tailscale_header_tcp ("auto",
    "on", "off"), `blocked` resident_blocked's answer, `serve_line` the
    command that points tailscale serve at the socket, `grace_until` when
    the grace ends (None for none). A return that could not judge the
    sign-in says so (`judged=False`); every return of _judged_posture did."""
    if facts is None:
        if why == NO_CLI:
            return Posture("info", f"{why}; the web chat takes the pairing token only", "",
                           judged=True)
        return Posture("warn", f"{why or 'the Tailscale daemon could not be read'}; the web chat "
                       f"takes the pairing token only until it can read it",
                       "check `tailscale status` as yourself, then restart the bot", judged=False)
    problem, fix = daemon_problem(facts, transport="unix")
    if problem:
        return Posture("warn", f"{problem}; the web chat takes the pairing token only until that "
                       f"changes", fix, judged=False)
    return Posture(*_judged_posture(facts, socket_path=socket_path, tcp_mode=tcp_mode,
                                    blocked=blocked, serve_line=serve_line,
                                    grace_until=grace_until, now=now), judged=True)


def _judged_posture(facts: NodeFacts, *, socket_path: str, tcp_mode: str, blocked: bool | None,
                    serve_line: str, grace_until: float | None,
                    now: float | None) -> tuple[str, str, str]:
    """posture() for a daemon that was read and has no problem of its own:
    how the sign-in runs. Every return here judged the sign-in."""
    switch = f"switch tailscale serve to the chat's Unix socket: {serve_line}" if serve_line \
        else "switch tailscale serve to the chat's Unix socket"
    got = parse_version(facts.version)
    v = f"Tailscale {got[0]}.{got[1]}"
    tail = "the login counts only from another device of the tailnet"
    if socket_path and routes_to(facts, socket_path):
        extra = ("; header sign-in over TCP is on too, as the web block's tailscale_header_tcp "
                 "asks" if tcp_mode == "on" else "")
        return ("ok", f"{v}: tailscale serve reaches the chat on its Unix socket, which only the "
                f"Tailscale daemon can open; {tail}{extra}", "")
    if tcp_mode == "off":
        return ("warn", f"{v}: header sign-in over TCP is off and tailscale serve does not reach "
                "the chat's Unix socket, so every browser pairs with the token", switch)
    problem, _fix = daemon_problem(facts, transport="tcp", blocked=bool(blocked))
    both = f"{switch}; or run {LOCAL_API_STEP}" if socket_path else f"run {LOCAL_API_STEP}"
    if problem and grace_until is not None and (time.time() if now is None else now) < grace_until \
            and not daemon_problem(facts, transport="tcp", blocked=True)[0]:
        return ("problem", f"{v}: header sign-in over loopback TCP still works on this install's "
                f"old checks until {grace_date(grace_until)} only; from then the web chat takes the "
                "pairing token only, unless one of the two steps is done", both)
    if problem and DARWIN:
        # Pairing by code is the strict way, and a Mac has no step to take: nothing to warn of.
        return ("info", f"{problem}, so {MAC_WAIT}", "")
    if problem:
        return ("warn", f"{problem}, so the web chat takes the pairing token only", both)
    basis = ("the assistant's account cannot use tailscaled's local API" if blocked
             else f"{v} is a release the chat trusts over TCP")
    return ("warn", f"{v}: {TCP_WEAK} ({basis}); {tail}", switch if socket_path else "")


_POSTURE: list[tuple[Callable[[], tuple[str, str, str]], Any]] = []


def publish_posture(fn: Callable[[], tuple[str, str, str]] | None, owner: Any = None) -> None:
    """The running web chat's own posture(), for the status light, with the
    store it serves (`owner`); None withdraws it."""
    _POSTURE[:] = [(fn, owner)] if fn is not None else []


def current_posture(owner: Any = None) -> tuple[str, str, str] | None:
    """The running web chat's posture; None when no web chat runs here, or
    when `owner` is given and is not the store that chat serves."""
    if not _POSTURE:
        return None
    fn, mine = _POSTURE[0]
    if owner is not None and mine is not owner:
        return None
    return fn()


def describe(facts: NodeFacts | None, why: str = "") -> tuple[str, str, str]:
    """(level, detail, fix) for a daemon alone (no chat settings known)."""
    return posture(facts, why)
