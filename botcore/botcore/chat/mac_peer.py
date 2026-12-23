"""Who is on the other end of a loopback connection, on macOS.

The web chat takes the Tailscale login header only on a connection that
Tailscale's own daemon opened (web_frontend, docs/security-model.md "Web
chat"). On Linux the client socket's uid comes from /proc/net/tcp. A Mac
has no /proc. Its kernel lists every TCP socket in the sysctl
`net.inet.tcp.pcblist_n`, which any user may read (netstat reads it):
the addresses, the state, the uid that made the socket and the process
that last used it. This module reads that list and the process table
through ctypes, with the standard library only.

The list's records are xnu's private structs (bsd/netinet/in_pcblist.c,
get_pcblist_n): a head, per socket an xinpcb_n, an xsocket_n, two
xsockbuf_n, an xsockstat_n and an xtcpcb_n, each starting with its
length and its kind, padded to 8 bytes, under `#pragma pack(4)`, and a
tail that repeats the head's generation. The offsets below are those
structs', the same on arm64 and x86_64 (checked on a Mac by compiling
against them; tests/test_mac_peer.py reads the kernel's own list there).
A record of another length or kind, a tail that does not match the head,
or a list that does not parse gives no answer: the header is then not
taken, and pairing by token still signs a browser in.

opened_by_tailscale() is the check. Every part must hold:

- the client end of the address pair is exactly one established kernel
  socket. A user-space network stack's flow (Skywalk) is listed too,
  built from the stack's own report, with no uid (0, root's) and no
  kernel handle: one that names the pair makes the answer no;
- the list held still while the kernel wrote it, or two reads in a row
  name the same socket for the pair (client_socket). On a machine that
  opens and closes sockets all the time (a test wall, a build, a sync)
  no read holds still, and one changed read alone is never an answer;
- root made it (so_uid 0);
- the process that last used it (so_last_pid) is, when the check runs,
  Tailscale's daemon itself: a root process running from the daemon's
  installed path, the standalone app's network extension (whose bundle
  must also carry Tailscale's code signature) or `tailscaled` (whose
  binary and folders root alone may change). The uid alone is not
  enough: a socket made by root is no proof of who asked for it, and
  so_last_pid names the process that used it;
- the socket is no other process's delegate (so_e_pid is 0 or that pid).

A client that resets its connection after its request frees the address
pair, and a socket made after that could take the pair before the
lookup. So the caller (web_frontend.login_refusal) looks up, then checks
that its own connection is still up (web_frontend.connection_up): while
it is, no other socket can hold the pair. After both, the shared checks
of tailnet_source judge the request itself: another device of the
tailnet, the daemon's version and TUN mode, and, on a Mac, a release the
chat lists as safe (no other proof lifts that rule there).

Tailscale on a Mac comes three ways (docs/macos-compat.md D): the
standalone app (its extension runs as root) and `tailscaled` started
with sudo from a folder root alone may change can pass; Homebrew's
folders belong to the person who installed it, so its `tailscaled`
does not; the App Store app's extension runs as the signed-in
user, so its sockets carry the uid every process of that user has, and
it never passes. A root process holds every credential of the owner
already (it can read the pairing token), so a root daemon's socket gives
nothing away.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import NamedTuple

log = logging.getLogger("chat.web")

DARWIN = sys.platform == "darwin"
PCBLIST = b"net.inet.tcp.pcblist_n"

# The record kinds (xnu bsd/sys/socketvar.h) and one socket's full set.
XSO_SOCKET, XSO_RCVBUF, XSO_SNDBUF, XSO_STATS, XSO_INPCB, XSO_TCPCB = (
    0x001, 0x002, 0x004, 0x008, 0x010, 0x020)
_ALL_TCP = XSO_SOCKET | XSO_RCVBUF | XSO_SNDBUF | XSO_STATS | XSO_INPCB | XSO_TCPCB
# sizeof(struct xinpgen), the list's head and tail: xig_len, xig_count,
# xig_gen (the PCB generation, 8 bytes at 8), xig_sogen.
XIG_LEN = 24
# The lengths this code knows; another one is a layout it does not.
XINPCB_LEN, XSOCKET_LEN, XTCPCB_LEN = 104, 104, 204
# struct xinpcb_n: xi_inpp, the ports (network order), inp_gencnt,
# inp_vflag, the foreign and the local address (16 bytes each; an IPv4
# address is the last 4 of its in_addr_4in6).
_INP_INPP, _INP_FPORT, _INP_GENCNT, _INP_VFLAG, _INP_FADDR, _INP_LADDR = 8, 16, 28, 44, 48, 64
_INP_IPV4 = 0x1
# struct xsocket_n: xso_so, so_pcb, so_uid, so_last_pid, so_e_pid.
_SO_SO, _SO_PCB, _SO_UID, _SO_LAST_PID, _SO_E_PID = 8, 28, 64, 68, 72
# struct xtcpcb_n: t_state.
_TCP_STATE = 36
TCPS_ESTABLISHED = 4
_V4MAPPED = b"\x00" * 10 + b"\xff\xff"

# The process table: sysctl {CTL_KERN, KERN_PROC, KERN_PROC_ALL} (or
# KERN_PROC_PID and a pid), struct kinfo_proc (<sys/sysctl.h>): p_pid,
# p_comm (the executable's name, cut to 16 bytes) and the effective uid
# (kp_eproc.e_ucred.cr_uid).
_KERN_PROC, _KERN_PROC_ALL, _KERN_PROC_PID = (1, 14), 0, 1
KINFO_LEN = 648
_KP_PID, _KP_COMM, _KP_UID = 40, 243, 420
# Tailscale's daemons by installed path. The standalone app's extension
# lives where macOS puts system extensions; tailscaled where Homebrew's
# formula or Tailscale's own install puts it (proc_pidpath gives the
# path with its links resolved). The App Store app is named for the
# doctor's words only: it never passes.
STANDALONE = "io.tailscale.ipn.macsys.network-extension"
OPEN_SOURCE = "tailscaled"
STANDALONE_PATH = re.compile(
    r"/Library/SystemExtensions/[0-9A-Fa-f-]{36}/io\.tailscale\.ipn\.macsys\.network-extension"
    r"\.systemextension/Contents/MacOS/io\.tailscale\.ipn\.macsys\.network-extension")
OPEN_SOURCE_PATH = re.compile(
    r"(?:/opt/homebrew|/usr/local)/Cellar/tailscale/[0-9A-Za-z._-]+/bin/tailscaled"
    r"|/usr/local/bin/tailscaled|/opt/homebrew/bin/tailscaled")
APP_STORE = ("IPNExtension", "io.tailscale.ipn.macos.network-extension")
# The standalone app's signature: Apple's chain to Tailscale's developer
# team (the team id every Tailscale macOS build is signed with).
TAILSCALE_TEAM = "W5364U7YZB"
_REQUIREMENT = f'anchor apple generic and certificate leaf[subject.OU] = "{TAILSCALE_TEAM}"'
CODESIGN = "/usr/bin/codesign"

_libc = None
_layout_logged: list[str] = []
# Why the last lookup on this thread gave no socket (last_reason).
_last = threading.local()
_sig_lock = threading.Lock()
_sig_cache: dict[tuple, bool] = {}
# Signature checks running in the background, and when one last gave no
# answer (it timed out or did not run), by file.
_sig_running: set[tuple] = set()
_sig_failed: dict[tuple, float] = {}
SIG_TIMEOUT_S = 60.0
SIG_RETRY_S = 60.0


class Sock(NamedTuple):
    """One TCP socket of the list: `kernel` is False for a user-space
    stack's flow; `pid` is the process that last used it, `epid` the one
    it is a delegate for (0 when none). `ident` holds the kernel's
    handles for the socket and the socket's own generation, which the
    kernel changes when it frees the socket: the same `ident` in two
    reads is the same socket, never one made later at the same place."""
    kernel: bool
    laddr: bytes
    lport: int
    faddr: bytes
    fport: int
    state: int
    uid: int
    pid: int
    epid: int
    ident: tuple = ()


class Daemon(NamedTuple):
    pid: int
    uid: int
    path: str


def _lib():
    global _libc
    if _libc is None:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        size_p = ctypes.POINTER(ctypes.c_size_t)
        lib.sysctlbyname.argtypes = (ctypes.c_char_p, ctypes.c_void_p, size_p,
                                     ctypes.c_void_p, ctypes.c_size_t)
        lib.sysctl.argtypes = (ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                               size_p, ctypes.c_void_p, ctypes.c_size_t)
        lib.proc_pidpath.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32)
        for fn in (lib.sysctlbyname, lib.sysctl, lib.proc_pidpath):
            fn.restype = ctypes.c_int
        _libc = lib
    return _libc


def _layout(why: str) -> None:
    """Log once that the list has a layout this code does not know."""
    if why not in _layout_logged:
        _layout_logged.append(why)
        log.warning("web chat: the macOS socket list does not parse (%s); the Tailscale "
                    "sign-in header is not taken, and pairing by token still works", why)


class Changed(ValueError):
    """The list changed while the kernel wrote it (the tail's generation
    is not the head's): read it again."""


def _none(why: str) -> None:
    """Keep why a lookup gave no socket, for this thread, and log it at
    debug level. The text names a cause, never an address or a port."""
    _last.why = why
    log.debug("web chat: the macOS peer lookup gave no socket: %s", why)


def last_reason() -> str:
    """Why the last client_socket() call on this thread gave None; "" when
    it gave a socket. For a log line or a test's message."""
    return getattr(_last, "why", "")


def ip_key(ip: str) -> bytes | None:
    """An address as packed bytes: 4 for IPv4 and an IPv4-mapped IPv6
    address, 16 for other IPv6; None when it is not an address."""
    try:
        if ":" not in ip:
            return socket.inet_aton(ip) if ip.count(".") == 3 else None
        packed = socket.inet_pton(socket.AF_INET6, ip.split("%", 1)[0])
    except (OSError, ValueError):
        return None
    return packed[12:] if packed[:12] == _V4MAPPED else packed


def _addr(raw: bytes, v4: bool) -> bytes:
    if v4:
        return raw[12:]
    return raw[12:] if raw[:12] == _V4MAPPED else raw


def parse_pcblist(buf: bytes) -> list[Sock]:
    """The sockets of a `net.inet.tcp.pcblist_n` answer. Changed when the
    tail's PCB generation is not the head's (the kernel writes both under
    the list's lock, so a difference means the list changed while it was
    read; the counts are not compared, since the user-space flows they
    include are gathered before the lock); ValueError when it is not a
    list in the layout this code knows."""
    socks, changed = _parse(buf)
    if changed:
        raise Changed("the list changed while it was read")
    return socks


def _parse(buf: bytes) -> tuple[list[Sock], bool]:
    """parse_pcblist's sockets, and whether the list changed while the
    kernel wrote it, for a caller that reads a changed list too
    (client_socket)."""
    if len(buf) < XIG_LEN or struct.unpack_from("=I", buf, 0)[0] != XIG_LEN:
        raise ValueError("no list head")
    head_gen = struct.unpack_from("=Q", buf, 8)[0]
    out: list[Sock] = []
    changed = False
    off, seen, at = XIG_LEN, 0, {}
    while True:
        if off + 8 > len(buf):
            raise ValueError("no list tail")
        size, kind = struct.unpack_from("=II", buf, off)
        if size <= XIG_LEN:
            # The tail: a whole xinpgen that ends the answer.
            if size != XIG_LEN or off + XIG_LEN != len(buf):
                raise ValueError("a short record before the end")
            changed = struct.unpack_from("=Q", buf, off + 8)[0] != head_gen
            break
        if off + size > len(buf):
            raise ValueError("a record runs past the end")
        if not kind & _ALL_TCP or kind & (kind - 1) or kind & seen:
            raise ValueError(f"record kind {kind:#x} out of order")
        want = {XSO_INPCB: XINPCB_LEN, XSO_SOCKET: XSOCKET_LEN, XSO_TCPCB: XTCPCB_LEN}.get(kind)
        if want is not None and size != want:
            raise ValueError(f"record kind {kind:#x} is {size} bytes, not {want}")
        seen |= kind
        at[kind] = off
        if seen == _ALL_TCP:
            out.append(_sock(buf, at[XSO_INPCB], at[XSO_SOCKET], at[XSO_TCPCB]))
            seen, at = 0, {}
        off += (size + 7) & ~7
    if seen:
        raise ValueError("the list ends inside a socket's records")
    return out, changed


def _sock(buf: bytes, inp: int, so: int, tcp: int) -> Sock:
    v4 = bool(buf[inp + _INP_VFLAG] & _INP_IPV4)
    fport, lport = struct.unpack_from(">HH", buf, inp + _INP_FPORT)
    handles = (struct.unpack_from("=Q", buf, inp + _INP_INPP)[0],
               struct.unpack_from("=Q", buf, inp + _INP_GENCNT)[0],
               struct.unpack_from("=Q", buf, so + _SO_SO)[0],
               struct.unpack_from("=Q", buf, so + _SO_PCB)[0])
    uid, pid, epid = struct.unpack_from("=Iii", buf, so + _SO_UID)
    return Sock(kernel=all(handles),
                laddr=_addr(bytes(buf[inp + _INP_LADDR:inp + _INP_LADDR + 16]), v4), lport=lport,
                faddr=_addr(bytes(buf[inp + _INP_FADDR:inp + _INP_FADDR + 16]), v4), fport=fport,
                state=struct.unpack_from("=i", buf, tcp + _TCP_STATE)[0],
                uid=uid, pid=pid, epid=epid, ident=handles)


def socket_table() -> bytes | None:
    """The kernel's `net.inet.tcp.pcblist_n` answer; None off macOS or on
    an error."""
    if not DARWIN:
        return None
    import ctypes
    lib = _lib()
    for _ in range(4):
        size = ctypes.c_size_t(0)
        if lib.sysctlbyname(PCBLIST, None, ctypes.byref(size), None, 0) != 0:
            return None
        cap = size.value + 64 * 1024
        buf = ctypes.create_string_buffer(cap)
        size = ctypes.c_size_t(cap)
        if lib.sysctlbyname(PCBLIST, buf, ctypes.byref(size), None, 0) == 0:
            return buf.raw[:size.value]
        if ctypes.get_errno() != 12:     # ENOMEM: the list grew; read again
            return None
    return None


# How long sockets() and client_socket() keep reading while the list
# changes under them, and the pause between reads. Every socket opened or
# closed on the machine changes the list's generation, so a busy machine
# (a test wall, a build) can change it under every read for seconds.
READ_BUDGET_S = 2.0
READ_PAUSE_S = 0.005


def sockets() -> list[Sock] | None:
    """The kernel's TCP sockets, read again while the list changes under
    the read (at least three reads, then until READ_BUDGET_S has passed);
    None when it cannot be read or parsed, or never held still."""
    deadline = time.monotonic() + READ_BUDGET_S
    tries = 0
    while True:
        tries += 1
        table = socket_table()
        if table is None:
            return None
        try:
            return parse_pcblist(table)
        except Changed:
            if tries >= 3 and time.monotonic() >= deadline:
                return None
            time.sleep(READ_PAUSE_S)
        except (ValueError, struct.error) as e:
            _layout(str(e))
            return None


def _pick(socks: list[Sock], key: tuple) -> tuple[Sock | None, str]:
    """The one established kernel socket of `socks` for the address pair
    `key`, or None and why not."""
    matches = [s for s in socks if (s.laddr, s.lport, s.faddr, s.fport) == key]
    if not matches:
        return None, "the list holds no socket for the pair"
    if any(not s.kernel for s in matches):
        return None, "a user-space flow names the pair"
    live = [s for s in matches if s.state == TCPS_ESTABLISHED]
    if len(live) != 1:
        return None, f"the pair has {len(live)} established sockets of {len(matches)}, not one"
    return live[0], ""


def _read() -> tuple[list[Sock], bool] | None:
    """One read of the kernel's list: its sockets, and whether the list
    changed while the kernel wrote it; None when it cannot be read or
    parsed."""
    table = socket_table()
    if table is None:
        _none("the socket list could not be read")
        return None
    try:
        return _parse(table)
    except (ValueError, struct.error) as e:
        _layout(str(e))
        _none("the socket list does not parse")
        return None


def _lookup(key: tuple) -> Sock | None:
    """client_socket's answer from the kernel's own list.

    A read that held still decides alone, yes or no. A read that changed
    under the kernel's hand (some socket on the machine was made or freed
    meanwhile) may not be whole, so it decides nothing alone: the answer
    then needs two reads in a row that each show one established kernel
    socket for the pair and no flow, and show the same socket, by its
    kernel handles, its own generation, its uid, its pids and its state.
    Anything else is read again, at least three times and until
    READ_BUDGET_S has passed, and then the answer is None."""
    deadline = time.monotonic() + READ_BUDGET_S
    tries, before = 0, None
    while True:
        tries += 1
        got = _read()
        if got is None:
            return None
        socks, changed = got
        s, why = _pick(socks, key)
        if not changed:
            if s is None:
                _none(why)
            return s
        if s is not None and s.ident and s == before:
            return s
        before = s
        if tries >= 3 and time.monotonic() >= deadline:
            _none(f"the socket list changed under each of {tries} reads, and no two in a row "
                  "showed the same socket for the pair (the last: " + (why or "one socket") + ")")
            return None
        time.sleep(READ_PAUSE_S)


def client_socket(peer: tuple, local: tuple, socks: list[Sock] | None = None) -> Sock | None:
    """The client socket of a TCP connection: the one established kernel
    socket whose local end is `peer` and whose remote end is `local`
    (this server's end). None when there is none or more than one, when
    a user-space flow names the pair, or when the list cannot be read or
    never gave a proof (_lookup); last_reason() then says which.
    `socks` stands in for the kernel's list (tests)."""
    _last.why = ""
    try:
        key = (ip_key(str(peer[0])), int(peer[1]), ip_key(str(local[0])), int(local[1]))
    except (IndexError, TypeError, ValueError):
        return _none("the pair is not two addresses with ports")
    if key[0] is None or key[2] is None:
        return _none("the pair is not two addresses with ports")
    if socks is None:
        return _lookup(key)
    s, why = _pick(socks, key)
    if s is None:
        _none(why)
    return s


def peer_uid(peer: tuple, local: tuple, socks: list[Sock] | None = None) -> int | None:
    """The uid that made the client socket of a TCP connection
    (client_socket), or None."""
    s = client_socket(peer, local, socks)
    return s.uid if s is not None else None


# the process table

def parse_kinfo(buf: bytes) -> list[tuple[int, int, str]]:
    """(pid, effective uid, p_comm) per struct kinfo_proc in `buf`."""
    out = []
    for off in range(0, len(buf) - KINFO_LEN + 1, KINFO_LEN):
        pid = struct.unpack_from("=i", buf, off + _KP_PID)[0]
        comm = bytes(buf[off + _KP_COMM:off + _KP_COMM + 17]).split(b"\0", 1)[0]
        uid = struct.unpack_from("=I", buf, off + _KP_UID)[0]
        if pid > 0:
            out.append((pid, uid, comm.decode("utf-8", "replace")))
    return out


def _kern_proc(which: int, arg: int | None) -> bytes | None:
    import ctypes
    lib = _lib()
    names = [*_KERN_PROC, which] + ([arg] if arg is not None else [])
    mib = (ctypes.c_int * len(names))(*names)
    for _ in range(4):
        size = ctypes.c_size_t(0)
        if lib.sysctl(mib, len(names), None, ctypes.byref(size), None, 0) != 0:
            return None
        cap = size.value + 32 * KINFO_LEN
        buf = ctypes.create_string_buffer(cap)
        size = ctypes.c_size_t(cap)
        if lib.sysctl(mib, len(names), buf, ctypes.byref(size), None, 0) == 0:
            return buf.raw[:size.value]
        if ctypes.get_errno() != 12:
            return None
    return None


def _proc_list() -> bytes | None:
    return _kern_proc(_KERN_PROC_ALL, None)


def proc_uid(pid: int) -> int | None:
    """The effective uid of a running process (KERN_PROC_PID, which any
    user may read), None when it is gone."""
    buf = _kern_proc(_KERN_PROC_PID, pid)
    if not buf or len(buf) < KINFO_LEN:
        return None
    got = parse_kinfo(buf[:KINFO_LEN])
    return got[0][1] if got and got[0][0] == pid else None


def pid_path(pid: int) -> str:
    """The executable's path of a process (proc_pidpath, which any user
    may call), "" when it is gone."""
    import ctypes
    path = ctypes.create_string_buffer(4096)
    if _lib().proc_pidpath(pid, path, 4096) <= 0:
        return ""
    return path.value.decode("utf-8", "replace")


def _bundle(path: str) -> str:
    return path.split("/Contents/MacOS/", 1)[0]


def _sig_key(path: str) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (_bundle(path), st.st_ino, st.st_size, st.st_mtime_ns)


def _check_signature(key: tuple) -> None:
    """codesign against _REQUIREMENT for one file, its answer kept; a run
    that times out or does not start keeps no answer and may run again
    after SIG_RETRY_S."""
    ok = None
    try:
        r = subprocess.run([CODESIGN, "--verify", f"-R={_REQUIREMENT}", key[0]],
                           capture_output=True, timeout=SIG_TIMEOUT_S, check=False)
        ok = r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    with _sig_lock:
        _sig_running.discard(key)
        if ok is None:
            _sig_failed[key] = time.monotonic()
        else:
            _sig_cache[key] = ok


def signed_by_tailscale(path: str, *, wait: bool = False) -> bool:
    """True when the bundle of `path` carries Tailscale's code signature.
    The check hashes the whole binary and takes seconds, so it runs in the
    background and its answer is kept per file, by its inode, size and
    time (a new build is checked again). A request never waits for it:
    until there is an answer it gets False, and the check starts unless
    one runs or the last one gave no answer under SIG_RETRY_S ago.
    `wait` runs the check here (warm(), on its own thread)."""
    key = _sig_key(path)
    if key is None:
        return False
    with _sig_lock:
        if key in _sig_cache:
            return _sig_cache[key]
        failed = _sig_failed.get(key)
        due = key not in _sig_running and (failed is None or
                                           time.monotonic() - failed >= SIG_RETRY_S)
        if due:
            _sig_running.add(key)
    if due and wait:
        _check_signature(key)
    elif due:
        threading.Thread(target=_check_signature, args=(key,), name="mac-peer-codesign",
                         daemon=True).start()
    with _sig_lock:
        return _sig_cache.get(key, False)


def warm() -> None:
    """Check the signature of each running standalone app now, so the
    first request finds the answer (web_frontend starts this)."""
    for d in tailscale_daemons():
        if d.uid == 0 and daemon_kind(d.path) == STANDALONE:
            signed_by_tailscale(d.path, wait=True)


def root_chain(path: str) -> bool:
    """True when `path` and every folder above it belong to root and no
    one else may write them: only root can then change what runs there."""
    try:
        p = os.path.realpath(path)
        while True:
            st = os.lstat(p)
            if st.st_uid != 0 or st.st_mode & 0o022:
                return False
            parent = os.path.dirname(p)
            if parent == p:
                return True
            p = parent
    except OSError:
        return False


def daemon_version(path: str) -> str:
    """The version of the daemon installed at `path`: the standalone
    app's from its bundle's Info.plist, Homebrew's tailscaled's from its
    Cellar directory; "" when it cannot be read."""
    kind = daemon_kind(path)
    if kind == STANDALONE:
        import plistlib
        try:
            with open(_bundle(path) + "/Contents/Info.plist", "rb") as f:
                got = plistlib.load(f).get("CFBundleShortVersionString")
        except (OSError, ValueError, plistlib.InvalidFileException):
            return ""
        return got if isinstance(got, str) else ""
    m = re.fullmatch(r"(?:/opt/homebrew|/usr/local)/Cellar/tailscale/([0-9][0-9A-Za-z._-]*)/bin/"
                     r"tailscaled", path) if kind == OPEN_SOURCE else None
    return m.group(1) if m else ""


def daemon_kind(path: str) -> str:
    """STANDALONE or OPEN_SOURCE when `path` is where that daemon is
    installed; "" otherwise."""
    if STANDALONE_PATH.fullmatch(path):
        return STANDALONE
    if OPEN_SOURCE_PATH.fullmatch(path):
        return OPEN_SOURCE
    return ""


def is_root_daemon(pid: int) -> bool:
    """True when `pid` is, now, a root process running Tailscale's daemon
    from its installed path (the standalone app's also signed by
    Tailscale). Read at each check, so a daemon that stopped, or a pid
    another process took, fails."""
    if pid <= 0 or proc_uid(pid) != 0:
        return False
    path = pid_path(pid)
    kind = daemon_kind(path)
    if not kind:
        return False
    if kind == STANDALONE and not signed_by_tailscale(path):
        return False
    # tailscaled carries no signature to check: its binary and folders must
    # be root's alone (Homebrew's belong to the person who installed it)
    if kind == OPEN_SOURCE and not root_chain(path):
        return False
    # the same process still: its uid and its path, read again
    return proc_uid(pid) == 0 and pid_path(pid) == path


def opened_by_tailscale(peer: tuple, local: tuple) -> bool:
    """True when the client socket of this connection was made by root
    and last used by Tailscale's daemon running as root, as the module
    docstring says. False off macOS."""
    if not DARWIN:
        return False
    s = client_socket(peer, local)
    if s is None or s.uid != 0 or s.epid not in (0, s.pid):
        return False
    return is_root_daemon(s.pid)


# what the doctor says

def _is_tailscale(comm: str) -> bool:
    return comm in (OPEN_SOURCE, "IPNExtension") or comm.startswith("io.tailscale.ip")


def tailscale_daemons() -> list[Daemon]:
    """The running Tailscale daemons of any of the three kinds, with their
    effective uid and path; [] off macOS or when the process table
    cannot be read."""
    if not DARWIN:
        return []
    buf = _proc_list()
    if buf is None:
        return []
    out = []
    for pid, uid, comm in parse_kinfo(buf):
        if not _is_tailscale(comm):
            continue
        path = pid_path(pid)
        if daemon_kind(path) or os.path.basename(path) in APP_STORE:
            out.append(Daemon(pid, uid, path))
    return out


def root_daemon_uid(daemons: list[Daemon]) -> int | None:
    """0 when one of `daemons` is the standalone app's extension or
    tailscaled, installed where it belongs and running as root; else None
    (the App Store app, a daemon run as a user, none)."""
    return 0 if any(d.uid == 0 and daemon_kind(d.path) for d in daemons) else None


def variant(daemons: list[Daemon]) -> str:
    """Which Tailscale this Mac runs, in words for the doctor."""
    names = []
    for d in daemons:
        kind = daemon_kind(d.path)
        what = ("the standalone app" if kind == STANDALONE else
                "tailscaled" if kind == OPEN_SOURCE else "the App Store app")
        version = daemon_version(d.path)
        what += (f" {version}" if version else "") + (" (root)" if d.uid == 0 else " (as a user)")
        if what not in names:
            names.append(what)
    return ", ".join(names) or "no Tailscale daemon running"
