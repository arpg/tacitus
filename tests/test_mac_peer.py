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
import threading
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
         inp_len=104, so_len=104, kinds=None, gen=7) -> bytes:
    """One socket's records as get_pcblist_n writes them (xnu's layout,
    pack(4)): the client end is `local`, the server end `remote`; `gen`
    is the socket's own generation."""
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
        struct.pack_into("=Q", inp, 28, gen)                       # inp_gencnt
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
    the sockets and the tail, which repeats the head's gen."""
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
    with pytest.raises(mp.Changed):
        mp.parse_pcblist(table(good, tail_gen=6))
    # the counts may differ: user-space flows are gathered before the lock
    assert len(mp.parse_pcblist(table(good, tail_count=2))) == 1
    assert len(mp.parse_pcblist(table(good))) == 1
    # sockets() reads again while it changes, and logs a layout it does not know once
    monkeypatch.setattr(mp, "DARWIN", True)
    answers = [table(good, tail_gen=6), table(good)]
    monkeypatch.setattr(mp, "socket_table", lambda: answers.pop(0))
    assert len(mp.sockets()) == 1 and not answers
    # a list that keeps changing is read for the time budget, then gives none
    monkeypatch.setattr(mp, "READ_BUDGET_S", 0.05)
    monkeypatch.setattr(mp, "socket_table", lambda: table(good, tail_gen=6))
    assert mp.sockets() is None
    # one that holds still after many changes is read
    monkeypatch.setattr(mp, "READ_BUDGET_S", 30)
    answers = [table(good, tail_gen=6)] * 9 + [table(good)]
    monkeypatch.setattr(mp, "socket_table", lambda: answers.pop(0))
    assert len(mp.sockets()) == 1 and not answers
    monkeypatch.setattr(mp, "socket_table", lambda: table(sock(so_len=96)))
    assert mp.sockets() is None and mp.sockets() is None
    lines = [r.getMessage() for r in caplog.records if "does not parse" in r.getMessage()]
    assert len(lines) == 1


@pytest.fixture
def reads(monkeypatch):
    """Stand-in reads of the kernel's list for client_socket(): the answers
    in order, then the last one again for every later read, or with
    `cycle` the answers from the first again; `seen` counts the reads."""
    seen = []

    def give(*answers, budget=0.05, cycle=False):
        seen.clear()

        def socket_table():
            seen.append(1)
            at = len(seen) - 1
            return answers[at % len(answers)] if cycle else answers[min(at, len(answers) - 1)]
        monkeypatch.setattr(mp, "DARWIN", True)
        monkeypatch.setattr(mp, "socket_table", socket_table)
        monkeypatch.setattr(mp, "READ_BUDGET_S", budget)
        monkeypatch.setattr(mp, "READ_PAUSE_S", 0.001)
        return seen
    return give


def changed(*socks: bytes) -> bytes:
    """A list whose generation moved while the kernel wrote it."""
    return table(*socks, tail_gen=6)


def test_a_list_that_never_holds_still_answers_when_two_reads_in_a_row_name_one_socket(reads):
    """On a machine that makes and frees sockets all the time no read holds
    still. One changed read is never an answer; two in a row that show the
    same one socket for the pair are."""
    other = sock(("127.0.0.1", 50001), LOCAL, uid=7)
    seen = reads(changed(sock(uid=0, pid=495)), changed(other, sock(uid=0, pid=495)))
    got = mp.client_socket(PEER, LOCAL)
    assert (got.uid, got.pid, got.state, got.kernel) == (0, 495, ESTABLISHED, True) and len(seen) == 2
    assert mp.last_reason() == ""
    # a read that held still decides alone, yes or no, whatever came before
    seen = reads(changed(sock(uid=0)), table(other), budget=30)
    assert mp.client_socket(PEER, LOCAL) is None and len(seen) == 2
    assert mp.last_reason() == "the list holds no socket for the pair"
    seen = reads(changed(other), changed(other), table(sock(uid=497, pid=3)), budget=30)
    assert mp.client_socket(PEER, LOCAL).uid == 497 and len(seen) == 3


@pytest.mark.parametrize("first, then", [
    (sock(uid=0, pid=495), sock(uid=0, pid=495, gen=8)),        # freed and made again
    (sock(uid=0, pid=495), sock(uid=0, pid=496)),               # another process used it
    (sock(uid=0, pid=495), sock(uid=497, pid=495)),             # another uid
    (sock(uid=0, pid=495), sock(uid=0, pid=495, epid=20)),      # now another's delegate
])
def test_two_changed_reads_that_differ_on_the_socket_are_no_answer(reads, first, then):
    """The two reads must show the same socket: its kernel handles and its
    own generation, its uid, its pids. Reads that keep differing end in no
    answer when the time is up, and the reason names no address."""
    # the two alternate for the whole budget: never two alike in a row
    seen = reads(changed(first), changed(then), budget=0.05, cycle=True)
    assert mp.client_socket(PEER, LOCAL) is None and len(seen) >= 3
    why = mp.last_reason()
    assert why.startswith(f"the socket list changed under each of {len(seen)} reads")
    assert "127.0.0.1" not in why and "50000" not in why and "8470" not in why


def test_changed_reads_never_lift_the_rule_of_one_established_kernel_socket(reads):
    """What client_socket accepts stays what it was, however often the
    reads agree: one kernel socket, established, and no flow for the pair."""
    for socks in ((sock(state=SYN_SENT),), (sock(state=TIME_WAIT),), (sock(kernel=False),),
                  (sock(), sock(kernel=False)), (sock(uid=0), sock(uid=0, gen=8)),
                  (sock(("127.0.0.1", 50001), LOCAL),), ()):
        seen = reads(changed(*socks))
        assert mp.client_socket(PEER, LOCAL) is None, socks
        assert len(seen) >= 3 and mp.last_reason().startswith("the socket list changed under each of")
    # a socket seen once and then gone
    reads(changed(sock()), changed())
    assert mp.client_socket(PEER, LOCAL) is None
    # the same socket seen only in every other read is never "in a row":
    # the read between shows no socket, two of them, or a flow beside it
    for gap in (changed(), changed(sock(), sock(gen=8)), changed(sock(), sock(kernel=False)),
                changed(sock(state=TIME_WAIT))):
        seen = reads(changed(sock()), gap, cycle=True)
        assert mp.client_socket(PEER, LOCAL) is None, gap
        assert len(seen) >= 3 and mp.last_reason().startswith("the socket list changed under each of")
    # a list that cannot be read, or in another layout, after a changed read
    reads(changed(sock()), None)
    assert mp.client_socket(PEER, LOCAL) is None
    assert mp.last_reason() == "the socket list could not be read"
    reads(changed(sock()), table(sock(so_len=96)))
    assert mp.client_socket(PEER, LOCAL) is None
    assert mp.last_reason() == "the socket list does not parse"
    # the daemon check follows as for a still list: this socket is no daemon's
    reads(changed(sock(uid=497, pid=3)))
    assert mp.opened_by_tailscale(PEER, LOCAL) is False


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
    monkeypatch.setattr(mp, "signed_by_tailscale", lambda path, **kw: now["signed"])
    # tailscaled's binary and folders: root's alone unless a test says not
    monkeypatch.setattr(mp, "root_chain", lambda path: now.get("root_chain", True))
    return table_, now


def _sock(uid, pid, epid=0):
    return mp.Sock(True, b"", 0, b"", 0, ESTABLISHED, uid, pid, epid)


def test_only_a_socket_last_used_by_tailscales_root_daemon_passes(procs):
    table_, now = procs
    for s, want in ((_sock(0, 495), True),                 # the standalone app's extension
                    (_sock(0, 381), True),                 # tailscaled, its folders root's
                    (_sock(0, 32550), False),              # root made it, another process used it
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
    # tailscaled at its place, but in folders someone other than root may
    # change (Homebrew's are the person's who installed it): no
    table_[381] = (0, BREW_BIN)
    assert mp.opened_by_tailscale(PEER, LOCAL) is True
    now["root_chain"] = False
    assert mp.opened_by_tailscale(PEER, LOCAL) is False


def test_root_chain_needs_root_alone_on_the_file_and_every_folder(tmp_path):
    own = tmp_path / "tailscaled"
    own.write_text("")
    assert mp.root_chain(str(own)) is False or os.geteuid() == 0
    assert mp.root_chain(str(tmp_path / "missing")) is False
    system = "/bin/sh"
    if os.lstat(os.path.realpath(system)).st_uid == 0:
        assert mp.root_chain(system) is True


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
    monkeypatch.setattr(mp, "_sig_running", set())
    monkeypatch.setattr(mp, "_sig_failed", {})
    assert mp.signed_by_tailscale(str(exe), wait=True) and mp.signed_by_tailscale(str(exe))
    assert len(calls) == 1
    assert calls[0][-1] == str(tmp_path / "X.systemextension")
    assert any(a.startswith("-R=") and mp.TAILSCALE_TEAM in a for a in calls[0])
    exe.write_bytes(b"a new build")
    os.utime(exe, ns=(1, 2))
    assert not mp.signed_by_tailscale(str(exe), wait=True) and len(calls) == 2
    assert not mp.signed_by_tailscale(str(tmp_path / "gone"))


def test_a_request_never_waits_for_the_signature_check(tmp_path, monkeypatch):
    """The check runs in the background: a request gets False at once until
    there is an answer (it fails closed); a check that hangs to its timeout
    keeps no answer and runs again only after SIG_RETRY_S."""
    import threading
    exe = tmp_path / "Y.systemextension" / "Contents" / "MacOS" / "Y"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"y")
    gate, calls = threading.Event(), []

    def run(cmd, **kw):
        calls.append(cmd)
        if not gate.wait(5):
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    monkeypatch.setattr(mp.subprocess, "run", run)
    monkeypatch.setattr(mp, "_sig_cache", {})
    monkeypatch.setattr(mp, "_sig_running", set())
    monkeypatch.setattr(mp, "_sig_failed", {})
    t0 = time.monotonic()
    assert mp.signed_by_tailscale(str(exe)) is False and mp.signed_by_tailscale(str(exe)) is False
    assert time.monotonic() - t0 < 1.0
    gate.set()
    for _ in range(100):
        if mp.signed_by_tailscale(str(exe)):
            break
        time.sleep(0.02)
    assert mp.signed_by_tailscale(str(exe)) is True and len(calls) == 1
    # a check that times out keeps no answer and waits SIG_RETRY_S
    other = tmp_path / "Z.systemextension" / "Contents" / "MacOS" / "Z"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"z")

    def hang(cmd, **kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    monkeypatch.setattr(mp.subprocess, "run", hang)
    assert mp.signed_by_tailscale(str(other), wait=True) is False
    n = len(calls)
    assert mp.signed_by_tailscale(str(other)) is False and len(calls) == n   # not again yet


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
        assert wf.connection_up(conn)
        cli.shutdown(socket.SHUT_WR)            # a half close keeps it up
        time.sleep(0.1)
        assert wf.connection_up(conn)
        cli.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        cli.close()
        for _ in range(50):
            if not wf.connection_up(conn):
                break
            time.sleep(0.02)
        assert not wf.connection_up(conn)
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


@pytest.mark.skipif(not mp.DARWIN, reason="the kernel's socket list is a Mac's")
def test_on_a_busy_mac_a_live_pair_always_resolves_and_a_dead_one_never():
    """While other threads open and close loopback connections, which
    changes the kernel's list under the reads, every lookup of a live
    connection names this process's socket, and a pair its client has
    reset, or one nobody holds, names none."""
    stop = threading.Event()

    def churn():
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(16)
        while not stop.is_set():
            try:
                c = socket.create_connection(srv.getsockname(), timeout=5)
                a, _ = srv.accept()
                a.close()
                c.close()
            except OSError:
                pass
            time.sleep(0.002)
        srv.close()

    threads = [threading.Thread(target=churn, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    missed, dead = [], []
    try:
        for i in range(150):
            cli = socket.create_connection(srv.getsockname())
            cli.sendall(b"x")
            conn, peer = srv.accept()
            local = conn.getsockname()
            got = mp.client_socket(peer, local)
            if got is None or (got.uid, got.pid, got.state) != (os.geteuid(), os.getpid(), ESTABLISHED):
                missed.append((i, mp.last_reason()))
            cli.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            cli.close()                                   # a reset: the pair is free again
            if i % 50 == 0 and (mp.client_socket(peer, local) is not None
                                or mp.client_socket((peer[0], 1), local) is not None):
                dead.append(i)
            conn.close()
    finally:
        stop.set()
        srv.close()
        for t in threads:
            t.join(10)
    assert not missed, missed[:5]
    assert not dead, dead


# ── the assistant's direct access on a Mac (resident_direct_access_denied_mac) ──

ts = wf.tailnet_source


def test_a_macos_acl_text_reads_in_order():
    text = ("!#acl 1\nuser:9B97A1FF-0000-4000-8000-000000000001:assistant:499:deny:read\n"
            "group:ABCDEFAB-0000-4000-8000-000000000002:staff:20:allow,inherited:read,write\n")
    assert ts.parse_mac_acl(text) == [("user", 499, "deny", frozenset({"read"})),
                                      ("group", 20, "allow", frozenset({"read", "write"}))]
    for bad in ("", "user:x:y:499:deny:read", "!#acl 1\nuser:U:name::deny:read",
                "!#acl 1\nuser:U:name:499:maybe:read", "!#acl 1\nuser:U:499:deny:read"):
        with pytest.raises(ValueError):
            ts.parse_mac_acl(bad)


def _st(mode, uid=0, gid=80, ino=7):
    return os.stat_result((mode, ino, 0, 1, uid, gid, 0, 0, 0, 0))


def test_the_first_matching_entry_decides_and_the_mode_after_it():
    token = _st(0o100640)                      # root:admin, rw-r-----
    sock = _st(0o140666, gid=1)                # a socket open to all
    me, staff, admin = 499, {20}, {20, 80}
    deny_r = [("user", me, "deny", frozenset({"read"}))]
    deny_w = [("user", me, "deny", frozenset({"write", "append"}))]
    assert not ts.mac_grants(token, None, me, staff, "read")
    assert ts.mac_grants(token, None, me, admin, "read")            # in the token's group
    assert not ts.mac_grants(token, deny_r, me, admin, "read")      # the deny comes first
    assert ts.mac_grants(token, [("group", 20, "allow", frozenset({"read"}))], me, staff, "read")
    assert ts.mac_grants(sock, None, me, staff, "write")
    assert not ts.mac_grants(sock, deny_w, me, staff, "write")
    assert ts.mac_grants(sock, [("user", 1, "deny", frozenset({"write"}))], me, staff, "write")
    assert ts.mac_grants(sock, deny_w, 0, staff, "write")           # root is not refused


def test_the_loaders_state_counts_only_from_a_file_root_alone_can_change(tmp_path):
    f = tmp_path / "state"
    f.write_text("time=1\nin_effect=1\napi_direct=denied\n")
    f.chmod(0o644)
    os.chmod(tmp_path, 0o755)
    if os.geteuid() != 0:
        assert ts.mac_state(str(f)) is None                         # the test's file, not root's
    mine = lambda st: st.st_uid == os.geteuid() and not st.st_mode & 0o022  # noqa: E731
    assert ts.mac_state(str(f), trusted=mine)["api_direct"] == "denied"
    f.chmod(0o666)
    assert ts.mac_state(str(f), trusted=mine) is None
    f.chmod(0o644)
    os.chmod(tmp_path, 0o777)
    assert ts.mac_state(str(f), trusted=mine) is None
    os.chmod(tmp_path, 0o755)
    assert ts.mac_state(str(tmp_path / "missing"), trusted=mine) is None


@pytest.fixture
def proof(tmp_path):
    """resident_direct_access_denied_mac on made-up endpoints (files in tmp_path standing
    in for a token and a socket) and a made-up loader state."""
    import pwd
    user = pwd.getpwuid(os.geteuid()).pw_name
    token, sock = tmp_path / "token", tmp_path / "sock"
    token.write_text("x")
    sock.write_text("")
    eps = [(str(token), "token"), (str(sock), "socket")]
    judged = " ".join(f"{p}@{os.lstat(p).st_ino}" for p, _k in eps)
    state = {"time": "1000", "in_effect": "1", "api_direct": "denied", "api_direct_judged": judged}
    acls = {str(token): [("user", os.geteuid(), "deny", frozenset({"read"}))],
            str(sock): [("user", os.geteuid(), "deny", frozenset({"write", "append"}))]}

    def run(user=user, now=1060.0):
        return ts.resident_direct_access_denied_mac(user, now=now, state=state, endpoints=eps,
                                       acl=lambda p: acls[p])
    return run, state, acls, eps


def test_the_proof_holds_only_while_every_part_does(proof):
    run, state, acls, eps = proof
    assert run() is True
    for key, bad in (("in_effect", "0"), ("api_direct", "open"), ("time", "800"), ("time", "x"),
                     ("time", "1100")):
        good = state[key]
        state[key] = bad
        assert run() is False, (key, bad)
        state[key] = good
    # an endpoint the loader has not judged (a socket a daemon restart made)
    judged = state["api_direct_judged"]
    state["api_direct_judged"] = judged.split()[0]
    assert run() is False
    state["api_direct_judged"] = judged
    # the owner's own reading: an endpoint whose ACL lets the account in
    tok = eps[0][0]
    keep = acls[tok]
    acls[tok] = [("user", os.geteuid(), "allow", frozenset({"read"}))]
    assert run() is False
    acls[tok] = keep
    assert run() is True
    assert run(user="") is None and run(user="no-such-account-here") is None
    assert ts.resident_direct_access_denied_mac("x", state=state, endpoints=[]) is None


def test_on_a_mac_no_proof_lifts_the_release_rule(monkeypatch):
    """On a Mac the header counts only on a listed release: resident_blocked
    is False there whatever the root step did (its deny covers the
    assistant's direct access only), and a refusal says that pairing is the
    way in until a listed release runs."""
    monkeypatch.setattr(ts, "DARWIN", True)
    monkeypatch.setattr(ts, "resident_direct_access_denied_mac", lambda user: True)
    assert ts.resident_blocked("assistant") is False
    for blocked in (False, True):
        why, fix = ts.daemon_problem(ts.NodeFacts(frozenset({1}), "1.106.4"), blocked=blocked)
        assert "release it lists as safe" in why and fix == ts.MAC_WAIT
        assert "webchat-pair.py" in fix and "with no step" in fix
    assert ts.daemon_problem(ts.NodeFacts(frozenset({1}), "1.98.2"), blocked=False) == ("", "")
    level, detail, fix = ts.posture(ts.NodeFacts(frozenset({1}), "1.106.4"), blocked=True)
    assert level == "info" and ts.MAC_WAIT in detail and fix == ""  # no step on a Mac: the light stays quiet
