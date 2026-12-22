"""Who is on the other end of a loopback connection, on macOS.

The web chat takes the Tailscale login header only on a connection that
Tailscale's own daemon opened (web_frontend, docs/SECURITY.md "Web
chat"). On Linux the client socket's uid comes from /proc/net/tcp. A Mac
has no /proc. Its kernel lists every TCP socket, with the uid of the
process that created it, in the sysctl `net.inet.tcp.pcblist_n`, which
any user may read (netstat reads it). This module reads that list and the
process list through ctypes, with the standard library only.

The list's records are xnu's private structs (bsd/netinet/in_pcblist.c,
get_pcblist_n): per socket an xinpcb_n, an xsocket_n, two xsockbuf_n, an
xsockstat_n and an xtcpcb_n, each starting with its length and its kind,
padded to 8 bytes, under `#pragma pack(4)`. The offsets below are those
structs', the same on arm64 and x86_64. A record of another length or
kind, or a list that does not parse, gives no answer: the header is then
not taken, and pairing by token still signs a browser in.

A user-space network stack's flow (Skywalk) is in the list too, built
from the stack's own report: its xsocket_n carries no uid (0, root's) and
no kernel handle. Such a record never counts, and one that names the
connection makes the answer None.

The uid is the socket creator's, fixed when the socket is made. A client
that resets its connection after sending its request frees the address
pair, and a socket made after that could take the same pair before the
lookup. So the caller looks up, then checks that its own connection is
still up (connection_up): while it is, no other socket can hold the pair.

Tailscale on a Mac comes three ways (docs/macos-compat.md D):

- the standalone app: its network extension
  `io.tailscale.ipn.macsys.network-extension` runs as root;
- the open-source `tailscaled` (Homebrew's formula, started with sudo),
  as root;
- the App Store app: its extension runs as the signed-in user, so its
  sockets carry the uid every process of that user has. No check can
  tell it from such a process, and the header is not taken.

tailscaled_uid() is 0 while a Tailscale daemon runs as root, and None
otherwise. A root process holds every credential of the owner already
(it can read the pairing token), so taking a root socket's header gives
nothing away.
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import sys
from typing import NamedTuple

log = logging.getLogger("chat.web")

DARWIN = sys.platform == "darwin"
PCBLIST = b"net.inet.tcp.pcblist_n"

# The record kinds (xnu bsd/sys/socketvar.h) and one socket's full set.
XSO_SOCKET, XSO_RCVBUF, XSO_SNDBUF, XSO_STATS, XSO_INPCB, XSO_TCPCB = (
    0x001, 0x002, 0x004, 0x008, 0x010, 0x020)
_ALL_TCP = XSO_SOCKET | XSO_RCVBUF | XSO_SNDBUF | XSO_STATS | XSO_INPCB | XSO_TCPCB
# sizeof(struct xinpgen), the list's head and tail.
XIG_LEN = 24
# The lengths this code knows; another one is a layout it does not.
XINPCB_LEN, XSOCKET_LEN, XTCPCB_LEN = 104, 104, 204
# struct xinpcb_n: xi_inpp, the ports (network order), inp_gencnt,
# inp_vflag, the foreign and the local address (16 bytes each; an IPv4
# address is the last 4 of its in_addr_4in6).
_INP_INPP, _INP_FPORT, _INP_GENCNT, _INP_VFLAG, _INP_FADDR, _INP_LADDR = 8, 16, 28, 44, 48, 64
_INP_IPV4 = 0x1
# struct xsocket_n: xso_so, so_pcb, so_uid.
_SO_SO, _SO_PCB, _SO_UID = 8, 28, 64
# struct xtcpcb_n: t_state.
_TCP_STATE = 36
TCPS_CLOSED, TCPS_LISTEN, TCPS_TIME_WAIT = 0, 1, 10
_V4MAPPED = b"\x00" * 10 + b"\xff\xff"

# The process list: sysctl {CTL_KERN, KERN_PROC, KERN_PROC_ALL}, an array
# of struct kinfo_proc (<sys/sysctl.h>): p_pid, p_comm (the executable's
# name, cut to 16 bytes) and the effective uid (kp_eproc.e_ucred.cr_uid).
_KERN_PROC_ALL = (1, 14, 0)
KINFO_LEN = 648
_KP_PID, _KP_COMM, _KP_UID = 40, 243, 420
# Tailscale's daemons by executable name (module docstring).
STANDALONE = "io.tailscale.ipn.macsys.network-extension"
OPEN_SOURCE = "tailscaled"
APP_STORE = ("IPNExtension", "io.tailscale.ipn.macos.network-extension")
ROOT_DAEMONS = (STANDALONE, OPEN_SOURCE)

_libc = None
_layout_logged: list[str] = []


class Sock(NamedTuple):
    """One TCP socket of the list: `kernel` is False for a user-space
    stack's flow."""
    kernel: bool
    laddr: bytes
    lport: int
    faddr: bytes
    fport: int
    state: int
    uid: int


class Daemon(NamedTuple):
    pid: int
    uid: int
    name: str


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
    """The sockets of a `net.inet.tcp.pcblist_n` answer. ValueError when
    it is not one in the layout this code knows."""
    if len(buf) < XIG_LEN or struct.unpack_from("=I", buf, 0)[0] != XIG_LEN:
        raise ValueError("no list head")
    out: list[Sock] = []
    off, seen, at = XIG_LEN, 0, {}
    while True:
        if off + 8 > len(buf):
            raise ValueError("no list tail")
        size, kind = struct.unpack_from("=II", buf, off)
        if size <= XIG_LEN:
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
    return out


def _sock(buf: bytes, inp: int, so: int, tcp: int) -> Sock:
    v4 = bool(buf[inp + _INP_VFLAG] & _INP_IPV4)
    fport, lport = struct.unpack_from(">HH", buf, inp + _INP_FPORT)
    handles = (struct.unpack_from("=Q", buf, inp + _INP_INPP)[0],
               struct.unpack_from("=Q", buf, inp + _INP_GENCNT)[0],
               struct.unpack_from("=Q", buf, so + _SO_SO)[0],
               struct.unpack_from("=Q", buf, so + _SO_PCB)[0])
    return Sock(kernel=all(handles),
                laddr=_addr(bytes(buf[inp + _INP_LADDR:inp + _INP_LADDR + 16]), v4), lport=lport,
                faddr=_addr(bytes(buf[inp + _INP_FADDR:inp + _INP_FADDR + 16]), v4), fport=fport,
                state=struct.unpack_from("=i", buf, tcp + _TCP_STATE)[0],
                uid=struct.unpack_from("=I", buf, so + _SO_UID)[0])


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


def peer_uid(peer: tuple, local: tuple, table: bytes | None = None) -> int | None:
    """The uid that made the client socket of a TCP connection: the
    kernel socket whose local end is `peer` and whose remote end is
    `local` (this server's end). None when no live kernel socket
    matches, when the matches disagree, when a user-space flow names the
    pair, or when the list does not parse. `table` stands in for the
    kernel's list (tests)."""
    try:
        pkey, pport = ip_key(str(peer[0])), int(peer[1])
        lkey, lport = ip_key(str(local[0])), int(local[1])
    except (IndexError, TypeError, ValueError):
        return None
    if pkey is None or lkey is None:
        return None
    if table is None:
        table = socket_table()
        if table is None:
            return None
    try:
        socks = parse_pcblist(table)
    except (ValueError, struct.error) as e:
        _layout(str(e))
        return None
    uids: set[int] = set()
    for s in socks:
        if (s.laddr, s.lport, s.faddr, s.fport) != (pkey, pport, lkey, lport):
            continue
        if not s.kernel:
            return None
        if s.state in (TCPS_CLOSED, TCPS_LISTEN, TCPS_TIME_WAIT):
            continue
        uids.add(s.uid)
    return uids.pop() if len(uids) == 1 else None


def connection_up(conn: socket.socket) -> bool:
    """True while this server's end of a connection is still connected:
    the kernel then holds the address pair for it, so the client socket a
    lookup just found is this connection's. A reset connection answers
    getpeername with an error."""
    try:
        conn.getpeername()
    except OSError:
        return False
    return True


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


def _proc_list() -> bytes | None:
    import ctypes
    lib = _lib()
    mib = (ctypes.c_int * 3)(*_KERN_PROC_ALL)
    for _ in range(4):
        size = ctypes.c_size_t(0)
        if lib.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
            return None
        cap = size.value + 32 * KINFO_LEN
        buf = ctypes.create_string_buffer(cap)
        size = ctypes.c_size_t(cap)
        if lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) == 0:
            return buf.raw[:size.value]
        if ctypes.get_errno() != 12:
            return None
    return None


def _pid_name(pid: int) -> str:
    """The executable's file name of a process (proc_pidpath, which any
    user may call), "" when it is gone."""
    import ctypes
    path = ctypes.create_string_buffer(4096)
    if _lib().proc_pidpath(pid, path, 4096) <= 0:
        return ""
    return os.path.basename(path.value.decode("utf-8", "replace"))


def _is_tailscale(comm: str) -> bool:
    return comm in (OPEN_SOURCE, "IPNExtension") or comm.startswith("io.tailscale.ip")


def tailscale_daemons() -> list[Daemon]:
    """The running Tailscale daemons of any of the three kinds, with their
    effective uid; [] off macOS or when the process list cannot be read."""
    if not DARWIN:
        return []
    buf = _proc_list()
    if buf is None:
        return []
    out = []
    for pid, uid, comm in parse_kinfo(buf):
        if not _is_tailscale(comm):
            continue
        name = _pid_name(pid)
        if name in ROOT_DAEMONS or name in APP_STORE:
            out.append(Daemon(pid, uid, name))
    return out


def root_daemon_uid(daemons: list[Daemon]) -> int | None:
    """0 when one of `daemons` is the standalone app's extension or
    tailscaled running as root; else None (the App Store app, a daemon
    run as a user, none)."""
    return 0 if any(d.uid == 0 and d.name in ROOT_DAEMONS for d in daemons) else None


def tailscaled_uid() -> int | None:
    """The uid whose sockets carry Tailscale's identity header here: 0
    while a Tailscale daemon runs as root, else None."""
    return root_daemon_uid(tailscale_daemons())


def variant(daemons: list[Daemon]) -> str:
    """Which Tailscale this Mac runs, in words for the doctor."""
    names = []
    for d in daemons:
        if d.name == STANDALONE:
            what = "the standalone app"
        elif d.name == OPEN_SOURCE:
            what = "tailscaled"
        else:
            what = "the App Store app"
        what += " (root)" if d.uid == 0 else " (as a user)"
        if what not in names:
            names.append(what)
    return ", ".join(names) or "no Tailscale daemon running"
