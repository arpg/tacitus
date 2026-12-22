"""The macOS peer check (botcore/botcore/chat/mac_peer.py): the client
socket's uid from the kernel's TCP socket list, read in xnu's layout, and
Tailscale's daemon from the process list. The lists are built here in
that layout; on a Mac one test reads the kernel's own."""
from __future__ import annotations

import logging
import os
import socket
import struct
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

from chat import web_frontend as wf  # noqa: E402

mp = wf.mac_peer

PEER, LOCAL = ("127.0.0.1", 50000), ("127.0.0.1", 8470)
ESTABLISHED = 4


def _pad(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 8)


def _addr(ip: str) -> bytes:
    """The 16 bytes of an xinpcb_n address union."""
    if ":" in ip:
        return socket.inet_pton(socket.AF_INET6, ip)
    return b"\0" * 12 + socket.inet_aton(ip)


def sock(local=PEER, remote=LOCAL, *, state=ESTABLISHED, uid=0, kernel=True,
         inp_len=mp.XINPCB_LEN, so_len=mp.XSOCKET_LEN, kinds=None) -> bytes:
    """One socket's records, as get_pcblist_n writes them: the client end
    is `local`, the server end `remote`."""
    v6 = ":" in local[0]
    inp = bytearray(inp_len)
    struct.pack_into("=II", inp, 0, inp_len, mp.XSO_INPCB)
    struct.pack_into(">HH", inp, 16, remote[1], local[1])
    inp[44] = 0x2 if v6 else 0x1
    inp[48:64] = _addr(remote[0])
    inp[64:80] = _addr(local[0])
    so = bytearray(so_len)
    struct.pack_into("=II", so, 0, so_len, mp.XSO_SOCKET)
    struct.pack_into("=I", so, 64, uid)
    if kernel:      # a user-space flow's records carry no kernel handle
        struct.pack_into("=Q", inp, 8, 0x1111)
        struct.pack_into("=Q", inp, 28, 7)
        struct.pack_into("=Q", so, 8, 0x2222)
        struct.pack_into("=Q", so, 28, 0x3333)
    tcp = bytearray(mp.XTCPCB_LEN)
    struct.pack_into("=II", tcp, 0, mp.XTCPCB_LEN, mp.XSO_TCPCB)
    struct.pack_into("=i", tcp, 36, state)
    parts = {mp.XSO_INPCB: bytes(inp), mp.XSO_SOCKET: bytes(so),
             mp.XSO_RCVBUF: struct.pack("=II", 32, mp.XSO_RCVBUF) + b"\0" * 24,
             mp.XSO_SNDBUF: struct.pack("=II", 32, mp.XSO_SNDBUF) + b"\0" * 24,
             mp.XSO_STATS: struct.pack("=II", 136, mp.XSO_STATS) + b"\0" * 128,
             mp.XSO_TCPCB: bytes(tcp)}
    order = kinds or (mp.XSO_INPCB, mp.XSO_SOCKET, mp.XSO_RCVBUF, mp.XSO_SNDBUF,
                      mp.XSO_STATS, mp.XSO_TCPCB)
    return b"".join(_pad(parts[k]) for k in order)


def table(*socks: bytes, tail: bool = True) -> bytes:
    head = struct.pack("=IIQQ", mp.XIG_LEN, len(socks), 1, 1)
    return head + b"".join(socks) + (head if tail else b"")


def test_the_live_kernel_socket_of_the_pair_gives_its_uid():
    assert mp.peer_uid(PEER, LOCAL, table(sock(uid=0))) == 0
    assert mp.peer_uid(PEER, LOCAL, table(sock(uid=497))) == 497
    # this server's own end, and other connections, are not the client's
    t = table(sock(LOCAL, PEER, uid=501), sock(("127.0.0.1", 50001), LOCAL, uid=7),
              sock(PEER, ("127.0.0.1", 8471), uid=8), sock(uid=0))
    assert mp.peer_uid(PEER, LOCAL, t) == 0
    assert mp.peer_uid(PEER, ("127.0.0.1", 9), t) is None


def test_dead_sockets_are_skipped_and_two_owners_give_none():
    for dead in (mp.TCPS_TIME_WAIT, mp.TCPS_LISTEN, mp.TCPS_CLOSED):
        assert mp.peer_uid(PEER, LOCAL, table(sock(state=dead, uid=0), sock(uid=497))) == 497
        assert mp.peer_uid(PEER, LOCAL, table(sock(state=dead, uid=0))) is None
    assert mp.peer_uid(PEER, LOCAL, table(sock(uid=0), sock(uid=497))) is None


def test_a_user_space_flow_never_counts_and_one_that_names_the_pair_gives_none():
    """A Skywalk flow's record has no uid (0, root's) and no kernel handle,
    and its addresses are the stack's own report."""
    assert mp.peer_uid(PEER, LOCAL, table(sock(kernel=False, uid=0))) is None
    assert mp.peer_uid(PEER, LOCAL, table(sock(uid=0), sock(kernel=False, uid=0))) is None
    assert mp.peer_uid(PEER, LOCAL, table(sock(("127.0.0.1", 1), LOCAL, kernel=False),
                                          sock(uid=0))) == 0


def test_ipv6_and_ipv4_mapped_addresses_match():
    assert mp.peer_uid(("::ffff:127.0.0.1", 50000), ("::ffff:127.0.0.1", 8470),
                       table(sock(uid=0))) == 0
    six = sock(("::1", 50000), ("::1", 8470), uid=0)
    assert mp.peer_uid(("::1", 50000), ("::1", 8470), table(six)) == 0
    assert mp.peer_uid(PEER, LOCAL, table(six)) is None
    mapped = sock(("::ffff:127.0.0.1", 50000), ("::ffff:127.0.0.1", 8470), uid=0)
    assert mp.peer_uid(PEER, LOCAL, table(mapped)) == 0
    for bad in (("not an ip", 1), ("127.1", 1), ("", 1), (None, 1), ("127.0.0.1", "x"), ()):
        assert mp.peer_uid(bad, LOCAL, table(sock(uid=0))) is None


def test_a_list_in_another_layout_gives_none_and_says_so_once(caplog, monkeypatch):
    caplog.set_level(logging.WARNING, logger="chat.web")
    monkeypatch.setattr(mp, "_layout_logged", [])
    good = sock(uid=0)
    bad = [b"", struct.pack("=IIQQ", 20, 0, 0, 0) + good,          # another head
           table(good, tail=False),                                  # no tail
           table(good)[:-40],                                        # cut short
           table(sock(inp_len=112, uid=0)),                          # a longer xinpcb_n
           table(sock(so_len=96, uid=0)),                            # a shorter xsocket_n
           table(sock(kinds=(mp.XSO_INPCB, mp.XSO_SOCKET, mp.XSO_SOCKET, mp.XSO_SNDBUF,
                             mp.XSO_STATS, mp.XSO_TCPCB), uid=0)),   # a kind twice
           table(good[:-208])]                                       # one record missing
    weird = bytearray(table(good))
    struct.pack_into("=I", weird, mp.XIG_LEN + 4, 0x40)              # a kind it does not know
    bad.append(bytes(weird))
    for buf in bad:
        assert mp.peer_uid(PEER, LOCAL, buf) is None
    assert mp.peer_uid(PEER, LOCAL, table(good)) == 0
    lines = [r.getMessage() for r in caplog.records if "does not parse" in r.getMessage()]
    assert lines and len(lines) == len(set(lines))


def test_off_a_mac_there_is_no_table_and_no_daemon(monkeypatch):
    monkeypatch.setattr(mp, "DARWIN", False)
    assert mp.socket_table() is None and mp.tailscale_daemons() == []
    assert mp.peer_uid(PEER, LOCAL) is None and mp.tailscaled_uid() is None


def kinfo(pid: int, uid: int, comm: str) -> bytes:
    b = bytearray(mp.KINFO_LEN)
    struct.pack_into("=i", b, 40, pid)
    b[243:243 + len(comm[:16])] = comm[:16].encode()
    struct.pack_into("=I", b, 420, uid)
    return bytes(b)


def test_the_process_list_gives_pid_uid_and_name():
    buf = kinfo(495, 0, mp.STANDALONE) + kinfo(381, 0, "tailscaled") + kinfo(0, 0, "kernel_task")
    assert mp.parse_kinfo(buf) == [(495, 0, "io.tailscale.ipn"), (381, 0, "tailscaled")]


def test_only_a_tailscale_daemon_running_as_root_makes_the_uid(monkeypatch):
    D = mp.Daemon
    assert mp.root_daemon_uid([D(495, 0, mp.STANDALONE)]) == 0
    assert mp.root_daemon_uid([D(381, 0, mp.OPEN_SOURCE)]) == 0
    # the App Store app's extension runs as the signed-in user, like every
    # process of that user: no proof, so no uid
    assert mp.root_daemon_uid([D(700, 501, "IPNExtension")]) is None
    assert mp.root_daemon_uid([D(381, 501, mp.OPEN_SOURCE)]) is None
    assert mp.root_daemon_uid([]) is None
    assert mp.root_daemon_uid([D(700, 501, "IPNExtension"), D(381, 0, mp.OPEN_SOURCE)]) == 0
    assert mp.variant([D(495, 0, mp.STANDALONE), D(381, 0, mp.OPEN_SOURCE)]) \
        == "the standalone app (root), tailscaled (root)"
    assert mp.variant([D(700, 501, "IPNExtension")]) == "the App Store app (as a user)"
    assert mp.variant([]) == "no Tailscale daemon running"
    # the names come from the full path, after the 16-byte p_comm match
    monkeypatch.setattr(mp, "DARWIN", True)
    monkeypatch.setattr(mp, "_proc_list", lambda: kinfo(495, 0, mp.STANDALONE)
                        + kinfo(12, 0, "io.tailscale.ipX") + kinfo(13, 0, "launchd")
                        + kinfo(14, 0, "tailscaled"))
    names = {495: mp.STANDALONE, 12: "io.tailscale.ipXother", 14: "not-tailscaled"}
    monkeypatch.setattr(mp, "_pid_name", lambda pid: names.get(pid, ""))
    assert mp.tailscale_daemons() == [D(495, 0, mp.STANDALONE)]
    assert mp.tailscaled_uid() == 0
    monkeypatch.setattr(mp, "_proc_list", lambda: None)
    assert mp.tailscale_daemons() == [] and mp.tailscaled_uid() is None


def test_a_connection_reset_by_its_client_is_no_longer_up():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, _peer = srv.accept()
    try:
        assert mp.connection_up(conn)
        cli.shutdown(socket.SHUT_WR)            # a half close keeps it up
        time.sleep(0.1)
        assert mp.connection_up(conn)
        cli.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        cli.close()
        for _ in range(50):
            if not mp.connection_up(conn):
                break
            time.sleep(0.02)
        assert not mp.connection_up(conn)
    finally:
        for s in (cli, conn, srv):
            s.close()


@pytest.mark.skipif(not mp.DARWIN, reason="the kernel's socket list is a Mac's")
def test_on_a_mac_the_kernels_list_names_this_process_as_the_client():
    assert mp.parse_pcblist(mp.socket_table())
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    conn, peer = srv.accept()
    try:
        assert mp.peer_uid(peer, conn.getsockname()) == os.geteuid()
        assert mp.peer_uid(conn.getsockname(), peer) == os.geteuid()   # this server's own end
        assert mp.peer_uid(peer, ("127.0.0.1", 1)) is None
    finally:
        for s in (cli, conn, srv):
            s.close()
    assert isinstance(mp.tailscale_daemons(), list)
