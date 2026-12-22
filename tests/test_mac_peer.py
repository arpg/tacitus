"""The macOS peer check (botcore/botcore/chat/mac_peer.py): the client
socket from the kernel's TCP socket list, in xnu's layout, and the
process that last used it, which must be Tailscale's daemon running as
root.

The lists below are built from xnu's layout written down here a second
time (the numbers are not the module's constants), which checks the
parser's logic, not the layout. The authority for the layout is the test
that reads the kernel's own list, which runs on a Mac (the macOS wall);
the struct offsets were also checked by compiling against xnu's structs
on the test Mac."""
from __future__ import annotations

import logging
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

from chat import web_frontend as wf  # noqa: E402

mp = wf.mac_peer

PEER, LOCAL = ("127.0.0.1", 50000), ("127.0.0.1", 8470)
ESTABLISHED, SYN_SENT, CLOSE_WAIT, FIN_WAIT_2, TIME_WAIT, CLOSED, LISTEN = 4, 2, 5, 9, 10, 0, 1
STANDALONE_BIN = ("/Library/SystemExtensions/0F0F0F0F-0000-4000-8000-000000000000/"
                  "io.tailscale.ipn.macsys.network-extension.systemextension/Contents/MacOS/"
                  "io.tailscale.ipn.macsys.network-extension")
BREW_BIN = "/opt/homebrew/Cellar/tailscale/1.106.4/bin/tailscaled"
USER_BIN = "/opt/homebrew/Cellar/python@3.12/3.12.16/bin/python3.12"


def _pad(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 8)


def _addr(ip: str) -> bytes:
    """The 16 bytes of an xinpcb_n address union."""
    if ":" in ip:
        return socket.inet_pton(socket.AF_INET6, ip)
    return b"\0" * 12 + socket.inet_aton(ip)


def sock(local=PEER, remote=LOCAL, *, state=ESTABLISHED, uid=0, pid=495, epid=0, kernel=True,
         inp_len=104, so_len=104, kinds=None) -> bytes:
    """One socket's records as get_pcblist_n writes them (xnu's layout,
    pack(4)): the client end is `local`, the server end `remote`."""
    v6 = ":" in local[0]
    inp = bytearray(inp_len)
    struct.pack_into("=II", inp, 0, inp_len, 0x10)                 # xi_len, XSO_INPCB
    struct.pack_into(">HH", inp, 16, remote[1], local[1])          # inp_fport, inp_lport
    inp[44] = 0x2 if v6 else 0x1                                   # inp_vflag
    inp[48:64] = _addr(remote[0])                                  # inp_dependfaddr
    inp[64:80] = _addr(local[0])                                   # inp_dependladdr
    so = bytearray(so_len)
    struct.pack_into("=II", so, 0, so_len, 0x1)                    # xso_len, XSO_SOCKET
    struct.pack_into("=Iii", so, 64, uid, pid, epid)               # so_uid, so_last_pid, so_e_pid
    if kernel:      # a user-space flow's records carry no kernel handle
        struct.pack_into("=Q", inp, 8, 0x1111)                     # xi_inpp
        struct.pack_into("=Q", inp, 28, 7)                         # inp_gencnt
        struct.pack_into("=Q", so, 8, 0x2222)                      # xso_so
        struct.pack_into("=Q", so, 28, 0x3333)                     # so_pcb
    tcp = bytearray(204)
    struct.pack_into("=II", tcp, 0, 204, 0x20)                     # xt_len, XSO_TCPCB
    struct.pack_into("=i", tcp, 36, state)                         # t_state
    parts = {0x10: bytes(inp), 0x1: bytes(so),
             0x2: struct.pack("=II", 32, 0x2) + b"\0" * 24,
             0x4: struct.pack("=II", 32, 0x4) + b"\0" * 24,
             0x8: struct.pack("=II", 136, 0x8) + b"\0" * 128,
             0x20: bytes(tcp)}
    order = kinds or (0x10, 0x1, 0x2, 0x4, 0x8, 0x20)
    return b"".join(_pad(parts[k]) for k in order)


def table(*socks: bytes, tail: bool = True, tail_gen: int = 5, tail_count: int | None = None) -> bytes:
    """A whole answer: the head (xig_len 24, xig_count, xig_gen, xig_sogen),
    the sockets and the tail, which repeats the head's count and gen."""
    head = struct.pack("=IIQQ", 24, len(socks), 5, 9)
    end = struct.pack("=IIQQ", 24, len(socks) if tail_count is None else tail_count, tail_gen, 11)
    return head + b"".join(socks) + (end if tail else b"")


def lookup(buf: bytes, peer=PEER, local=LOCAL):
    return mp.client_socket(peer, local, mp.parse_pcblist(buf))


def test_the_one_established_kernel_socket_of_the_pair_is_the_client():
    got = lookup(table(sock(uid=0, pid=495)))
    assert (got.uid, got.pid, got.epid, got.state) == (0, 495, 0, ESTABLISHED)
    # this server's own end, and other connections, are not the client
    t = table(sock(LOCAL, PEER, uid=501, pid=20), sock(("127.0.0.1", 50001), LOCAL, uid=7),
              sock(PEER, ("127.0.0.1", 8471), uid=8), sock(uid=0, pid=495))
    assert lookup(t).pid == 495
    assert lookup(t, local=("127.0.0.1", 9)) is None
    assert mp.peer_uid(PEER, LOCAL, mp.parse_pcblist(table(sock(uid=497)))) == 497


def test_only_an_established_socket_counts_and_exactly_one():
    for other in (SYN_SENT, CLOSE_WAIT, FIN_WAIT_2, TIME_WAIT, CLOSED, LISTEN):
        assert lookup(table(sock(state=other))) is None, other
        assert lookup(table(sock(state=other, uid=0), sock(uid=497, pid=3))).uid == 497
    # two established sockets for one pair, even of one uid: no answer
    assert lookup(table(sock(uid=0), sock(uid=0))) is None
    assert lookup(table(sock(uid=0), sock(uid=497))) is None


def test_a_user_space_flow_never_counts_and_one_that_names_the_pair_gives_none():
    """A Skywalk flow's record has no uid (0, root's) and no kernel handle,
    and its addresses are the stack's own report."""
    assert lookup(table(sock(kernel=False))) is None
    assert lookup(table(sock(), sock(kernel=False))) is None
    assert lookup(table(sock(("127.0.0.1", 1), LOCAL, kernel=False), sock())).pid == 495


def test_ipv6_and_ipv4_mapped_addresses_match():
    assert lookup(table(sock()), ("::ffff:127.0.0.1", 50000), ("::ffff:127.0.0.1", 8470))
    six = sock(("::1", 50000), ("::1", 8470))
    assert lookup(table(six), ("::1", 50000), ("::1", 8470))
    assert lookup(table(six)) is None
    mapped = sock(("::ffff:127.0.0.1", 50000), ("::ffff:127.0.0.1", 8470))
    assert lookup(table(mapped))
    for bad in (("not an ip", 1), ("127.1", 1), ("", 1), (None, 1), ("127.0.0.1", "x"), ()):
        assert lookup(table(sock()), bad) is None


def test_a_list_in_another_layout_or_one_that_changed_gives_none(caplog, monkeypatch):
    caplog.set_level(logging.WARNING, logger="chat.web")
    monkeypatch.setattr(mp, "_layout_logged", [])
    good = sock()
    bad = [b"", struct.pack("=IIQQ", 20, 0, 0, 0) + good,          # another head
           table(good, tail=False),                                  # no tail
           table(good)[:-40],                                        # cut short
           table(good) + b"\0" * 8,                                  # bytes after the tail
           table(sock(inp_len=112)),                                 # a longer xinpcb_n
           table(sock(so_len=96)),                                   # a shorter xsocket_n
           table(sock(kinds=(0x10, 0x1, 0x1, 0x4, 0x8, 0x20))),      # a kind twice
           table(good[:-208])]                                       # one record missing
    weird = bytearray(table(good))
    struct.pack_into("=I", weird, 24 + 4, 0x40)                      # a kind it does not know
    bad.append(bytes(weird))
    short = bytearray(table(good, good))
    struct.pack_into("=I", short, 24 + len(good), 24)                # a short record mid-list
    bad.append(bytes(short))
    for buf in bad:
        with pytest.raises(ValueError):
            mp.parse_pcblist(buf)
    # the tail's generation or count is not the head's: the list changed
    for changed in (table(good, tail_gen=6), table(good, tail_count=2)):
        with pytest.raises(mp.Changed):
            mp.parse_pcblist(changed)
    assert len(mp.parse_pcblist(table(good))) == 1
    # sockets() reads again while it changes, and logs a layout it does not know once
    monkeypatch.setattr(mp, "DARWIN", True)
    answers = [table(good, tail_gen=6), table(good)]
    monkeypatch.setattr(mp, "socket_table", lambda: answers.pop(0))
    assert len(mp.sockets()) == 1 and not answers
    monkeypatch.setattr(mp, "socket_table", lambda: table(good, tail_gen=6))
    assert mp.sockets() is None
    monkeypatch.setattr(mp, "socket_table", lambda: table(sock(so_len=96)))
    assert mp.sockets() is None and mp.sockets() is None
    lines = [r.getMessage() for r in caplog.records if "does not parse" in r.getMessage()]
    assert len(lines) == 1


@pytest.fixture
def procs(monkeypatch):
    """A stand-in process table, {pid: (euid, executable path)}, and a
    stand-in for the kernel's list (`now["sock"]`)."""
    table_ = {495: (0, STANDALONE_BIN), 381: (0, BREW_BIN), 32550: (497, USER_BIN),
              77: (0, "/usr/sbin/cupsd"), os.getpid(): (os.geteuid(), USER_BIN)}
    now = {"sock": mp.Sock(True, b"", 0, b"", 0, ESTABLISHED, 0, 495, 0), "signed": True}
    monkeypatch.setattr(mp, "DARWIN", True)
    monkeypatch.setattr(mp, "client_socket", lambda peer, local, socks=None: now["sock"])
    monkeypatch.setattr(mp, "proc_uid", lambda pid: table_.get(pid, (None, ""))[0])
    monkeypatch.setattr(mp, "pid_path", lambda pid: table_.get(pid, (None, ""))[1])
    monkeypatch.setattr(mp, "signed_by_tailscale", lambda path: now["signed"])
    return table_, now


def _sock(uid, pid, epid=0):
    return mp.Sock(True, b"", 0, b"", 0, ESTABLISHED, uid, pid, epid)


def test_only_a_socket_last_used_by_tailscales_root_daemon_passes(procs):
    table_, now = procs
    for s, want in ((_sock(0, 495), True),                 # the standalone app's extension
                    (_sock(0, 381), True),                 # tailscaled from Homebrew
                    (_sock(0, 32550), False),              # root made it, a user's process wrote
                    (_sock(0, 77), False),                 # another root process
                    (_sock(0, os.getpid()), False),        # this user's own process
                    (_sock(497, 495), False),              # not made by root
                    (_sock(0, 495, epid=32550), False),    # a delegate for another process
                    (_sock(0, 495, epid=495), True),
                    (_sock(0, 0), False),                  # a kernel-made socket
                    (_sock(0, 4242), False)):              # a process that is gone
        now["sock"] = s
        assert mp.opened_by_tailscale(PEER, LOCAL) is want, s
    now["sock"] = None
    assert mp.opened_by_tailscale(PEER, LOCAL) is False
    # the standalone app without Tailscale's signature, or no longer root
    now["sock"], now["signed"] = _sock(0, 495), False
    assert mp.opened_by_tailscale(PEER, LOCAL) is False
    now["signed"] = True
    table_[495] = (501, STANDALONE_BIN)
    assert mp.opened_by_tailscale(PEER, LOCAL) is False
    # installed elsewhere, under the right name: no
    table_[495] = (0, "/tmp/x/io.tailscale.ipn.macsys.network-extension")
    assert mp.opened_by_tailscale(PEER, LOCAL) is False
    table_[381] = (0, "/Users/someone/bin/tailscaled")
    now["sock"] = _sock(0, 381)
    assert mp.opened_by_tailscale(PEER, LOCAL) is False


def test_the_daemon_is_read_again_at_each_check(procs):
    """A daemon that stopped, and a pid another process took in between,
    fail the next check; nothing is kept from an earlier one."""
    table_, now = procs
    assert mp.opened_by_tailscale(PEER, LOCAL)
    table_[495] = (497, USER_BIN)          # the pid now belongs to a user's process
    assert not mp.opened_by_tailscale(PEER, LOCAL)
    del table_[495]
    assert not mp.opened_by_tailscale(PEER, LOCAL)
    table_[495] = (0, STANDALONE_BIN)
    assert mp.opened_by_tailscale(PEER, LOCAL)
    # the path changes between the two reads of one check
    reads = iter([STANDALONE_BIN, USER_BIN])
    mp_pid_path = mp.pid_path
    try:
        mp.pid_path = lambda pid: next(reads)
        assert not mp.opened_by_tailscale(PEER, LOCAL)
    finally:
        mp.pid_path = mp_pid_path


def test_off_a_mac_nothing_passes(monkeypatch):
    monkeypatch.setattr(mp, "DARWIN", False)
    assert mp.socket_table() is None and mp.sockets() is None and mp.tailscale_daemons() == []
    assert mp.opened_by_tailscale(PEER, LOCAL) is False


def test_the_signature_check_is_kept_per_build(tmp_path, monkeypatch):
    exe = tmp_path / "X.systemextension" / "Contents" / "MacOS" / "X"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"one")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0 if len(calls) == 1 else 1, b"", b"")
    monkeypatch.setattr(mp.subprocess, "run", run)
    monkeypatch.setattr(mp, "_sig_cache", {})
    assert mp.signed_by_tailscale(str(exe)) and mp.signed_by_tailscale(str(exe))
    assert len(calls) == 1
    assert calls[0][-1] == str(tmp_path / "X.systemextension")
    assert any(a.startswith("-R=") and mp.TAILSCALE_TEAM in a for a in calls[0])
    exe.write_bytes(b"a new build")
    os.utime(exe, ns=(1, 2))
    assert not mp.signed_by_tailscale(str(exe)) and len(calls) == 2
    assert not mp.signed_by_tailscale(str(tmp_path / "gone"))


def kinfo(pid: int, uid: int, comm: str) -> bytes:
    b = bytearray(648)
    struct.pack_into("=i", b, 40, pid)
    b[243:243 + len(comm[:16])] = comm[:16].encode()
    struct.pack_into("=I", b, 420, uid)
    return bytes(b)


def test_the_process_table_and_the_doctors_words(monkeypatch):
    buf = kinfo(495, 0, mp.STANDALONE) + kinfo(381, 0, "tailscaled") + kinfo(0, 0, "kernel_task")
    assert mp.parse_kinfo(buf) == [(495, 0, "io.tailscale.ipn"), (381, 0, "tailscaled")]
    D = mp.Daemon
    assert mp.root_daemon_uid([D(495, 0, STANDALONE_BIN)]) == 0
    assert mp.root_daemon_uid([D(381, 0, BREW_BIN)]) == 0
    assert mp.root_daemon_uid([D(700, 501, "/Applications/Tailscale.app/IPNExtension")]) is None
    assert mp.root_daemon_uid([D(381, 501, BREW_BIN)]) is None
    assert mp.root_daemon_uid([D(381, 0, "/tmp/tailscaled")]) is None
    assert mp.root_daemon_uid([]) is None
    assert mp.daemon_version(BREW_BIN) == "1.106.4"
    assert mp.daemon_version("/usr/local/bin/tailscaled") == ""
    assert mp.variant([D(381, 0, BREW_BIN)]) == "tailscaled 1.106.4 (root)"
    assert mp.variant([D(700, 501, "/x/IPNExtension")]) == "the App Store app (as a user)"
    assert mp.variant([]) == "no Tailscale daemon running"
    monkeypatch.setattr(mp, "DARWIN", True)
    monkeypatch.setattr(mp, "_proc_list", lambda: kinfo(495, 0, mp.STANDALONE)
                        + kinfo(12, 0, "io.tailscale.ipX") + kinfo(13, 0, "launchd")
                        + kinfo(14, 0, "tailscaled"))
    paths = {495: STANDALONE_BIN, 12: "/x/io.tailscale.ipXother", 14: "/tmp/tailscaled"}
    monkeypatch.setattr(mp, "pid_path", lambda pid: paths.get(pid, ""))
    assert mp.tailscale_daemons() == [D(495, 0, STANDALONE_BIN)]
    monkeypatch.setattr(mp, "_proc_list", lambda: None)
    assert mp.tailscale_daemons() == []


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
    """The authority for the layout: the kernel's own list names this
    process's socket, with this uid and this pid, and the check refuses
    it (this process is no Tailscale daemon)."""
    assert mp.sockets()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cli = socket.create_connection(srv.getsockname())
    cli.sendall(b"x")
    conn, peer = srv.accept()
    try:
        got = mp.client_socket(peer, conn.getsockname())
        assert got is not None and got.kernel and got.state == ESTABLISHED
        assert (got.uid, got.pid, got.epid) == (os.geteuid(), os.getpid(), 0)
        assert mp.peer_uid(conn.getsockname(), peer) == os.geteuid()   # this server's own end
        assert mp.client_socket(peer, ("127.0.0.1", 1)) is None
        assert mp.opened_by_tailscale(peer, conn.getsockname()) is False
        assert mp.proc_uid(os.getpid()) == os.geteuid()
        assert os.path.basename(mp.pid_path(os.getpid())).lower().startswith("python")
    finally:
        for s in (cli, conn, srv):
            s.close()
    assert isinstance(mp.tailscale_daemons(), list)
