"""The resident's network policy on macOS (#845): pf rules, their facts,
the probes as pf answers them, the loader, the root script's Darwin branch,
and the boundary audit's, the doctor's and the status light's lines.

On the test Mac (macOS 26) pf rules in an anchor under com.apple matched
ea-bot's sockets (`user <uid>`) with no edit to /etc/pf.conf. A TCP connect
to a local range was reset at once and an IPv6 one left an error of 0; on
lo0 pf's answer did not reach the socket, so a probe of this Mac goes to a
listener of the probing owner. pf found no socket owner for a link-local or
a multicast packet. These cases pin that, on made-up facts and fake tools,
and run on Linux and on the macOS wall alike. Made-up values only.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-netpolicy-mac-"))

import host_tools  # noqa: E402
import resident_netpolicy as NP  # noqa: E402

_spec = importlib.util.spec_from_file_location("boundary_audit_mac_netpolicy", ROOT / "scripts" / "boundary-audit.py")
audit = importlib.util.module_from_spec(_spec)
sys.modules["boundary_audit_mac_netpolicy"] = audit
_spec.loader.exec_module(audit)

LOADER = ROOT / "deploy" / "macos" / "resident-netpolicy-load.sh"
DARWIN = ROOT / "deploy" / "macos" / "resident-netpolicy.sh"
ENABLER = ROOT / "deploy" / "enable-resident-netpolicy.sh"
UID = 499
FACTS = {
    "user": "ea-bot", "uid": UID,
    "nameservers": ["100.100.100.100", "fd7a:115c:a1e0::53"],
    "onlink": ["172.21.233.200/29", "203.0.113.0/24", "2001:db8:5::/64", "fe80::/64"],
    "tailnet": ["100.101.102.103", "fd7a:115c:a1e0::1:2"],
    "addresses": [
        {"dev": "en0", "addr": "203.0.113.7", "scope": "global", "up": True},
        {"dev": "en0", "addr": "fe80::1c2b:3c4d:5e6f:7081%en0", "scope": "link", "up": True},
        {"dev": "utun1", "addr": "100.101.102.103", "scope": "global", "up": True},
        {"dev": "utun1", "addr": "fd7a:115c:a1e0::1:2", "scope": "global", "up": True},
    ],
    "deck_ports": [3050, 3069],
    "gateway_port": 3070,
    "plugin_allows": [{"name": "plugin:made-up", "daddr": "127.0.0.1", "proto": "tcp", "ports": "8123"}],
}


@pytest.fixture(autouse=True)
def _mac_form(monkeypatch):
    monkeypatch.setattr(NP, "SYSTEM", "Darwin")


def _stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


# ── the pf rules ─────────────────────────────────────────────────────

def _tables(text: str) -> dict:
    out = {}
    for name, body in re.findall(r"^table <(\w+)> (?:const|persist) \{ (.*) \}$", text, re.M):
        out[name] = [ipaddress.ip_network(x.strip()) for x in body.split(",")]
    return out


def _rules(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln and not ln.startswith(("#", "table"))]


def test_the_rules_match_only_the_residents_sockets_and_allow_first():
    text = NP.render_pf(FACTS)
    rules = _rules(text)
    # The one rule with no user: link-local through lo0, where pf finds no
    # socket owner (on the test Mac a user rule there matched no packet).
    assert rules[0] == ("block return out quick on lo0 inet6 proto { tcp udp } from any to fe80::/10"
                        "  # link-local through lo0, every user")
    rest = rules[1:]
    assert rest and all(f"user {UID}" in ln for ln in rest), rest
    first_block = next(i for i, ln in enumerate(rest) if ln.startswith("block"))
    assert all(ln.startswith("pass") for ln in rest[:first_block])
    assert all(ln.startswith("block") for ln in rest[first_block:])
    for e in NP.allowlist(FACTS):
        fam = "inet6" if ":" in e["daddr"] else "inet"
        want = (f"pass out quick {fam} proto {e['proto']} from any to {e['daddr']} "
                f"port {e['ports'].replace('-', ':')} user {UID}")
        assert any(ln.startswith(want) for ln in rest), want
    assert "port 3050:3069" in text and "port 8123" in text
    # Answers to loopback clients of the resident's listeners keep state.
    assert f"pass in quick on lo0 inet proto {{ tcp udp }} from any to 127.0.0.0/8 user {UID} keep state" in text
    assert f"pass in quick on lo0 inet6 proto {{ tcp udp }} from any to ::1 user {UID} keep state" in text


def test_every_refusal_answers_at_once_and_the_live_tables_are_refillable():
    """block return everywhere, so a client fails at once where pf's answer
    reaches it; ea_self and ea_onlink persist for the loader to refill, the
    static ranges are const."""
    text = NP.render_pf(FACTS)
    for table in ("ea_self", "ea_onlink"):
        assert f"block return out quick proto {{ tcp udp }} from any to <{table}> user {UID}" in text
        assert re.search(rf"^table <{table}> persist", text, re.M)
    for fam, table in (("inet", "ea_deny4"), ("inet6", "ea_deny6")):
        assert f"block return out quick {fam} proto {{ tcp udp }} from any to <{table}> user {UID}" in text
        assert re.search(rf"^table <{table}> const", text, re.M)
    assert "block drop" not in text and " self " not in text
    tables = _tables(text)
    assert {str(n.network_address) for n in tables["ea_self"]} == {
        "127.0.0.1", "::1", "203.0.113.7", "100.101.102.103", "fd7a:115c:a1e0::1:2"}
    assert ipaddress.ip_network("203.0.113.0/24") in tables["ea_onlink"]
    assert ipaddress.ip_network("2001:db8:5::/64") in tables["ea_onlink"]
    assert not any(n.is_link_local for n in tables["ea_onlink"])
    assert "pass out all" not in text


def test_every_local_range_and_its_nat64_and_6to4_forms_are_refused():
    tables = _tables(NP.render_pf(FACTS))
    d4, d6 = tables["ea_deny4"], tables["ea_deny6"]

    def covered(net, nets):
        return any(net.version == n.version and net.subnet_of(n) for n in nets)
    for net, _ in NP.DENY4:
        assert covered(ipaddress.ip_network(net), d4), net
        for form in NP.v4_in_v6(ipaddress.ip_network(net)):
            assert covered(form, d6), form
    for net, _ in NP.DENY6:
        assert covered(ipaddress.ip_network(net), d6), net
    for public in ("1.1.1.1/32", "2606:4700::1111/128", "8.8.8.8/32"):
        net = ipaddress.ip_network(public)
        assert not covered(net, d4 + d6 + tables["ea_onlink"]), public


def test_the_rules_keep_their_facts_for_the_drift_check():
    text = NP.render_pf(FACTS)
    stored = NP.parse(text)
    assert stored["uid"] == UID and stored["deck_ports"] == [3050, 3069]
    assert NP.drift(stored, FACTS) == []
    moved = dict(FACTS, nameservers=["192.0.2.53"])
    assert any("192.0.2.53" in d for d in NP.drift(stored, moved))
    # The loader refills the on-link networks: a new one is no drift on a Mac.
    joined = dict(FACTS, onlink=FACTS["onlink"] + ["198.51.100.0/24"])
    assert NP.drift(stored, joined, onlink=False) == []
    assert NP.drift(stored, joined)


def test_the_render_command_picks_pf_on_a_mac(tmp_path, capsys):
    facts = tmp_path / "facts.json"
    facts.write_text(json.dumps(FACTS))
    assert NP.main(["render", "--facts", str(facts)]) == 0
    assert "table <ea_deny4>" in capsys.readouterr().out
    assert NP.main(["render", "--facts", str(facts), "--format", "nft"]) == 0
    assert "table inet ea_resident" in capsys.readouterr().out


def test_root_renders_with_the_system_python_and_no_package_of_the_install():
    """Root runs the renderer with /usr/bin/python3, which the owner cannot
    replace: the ports come from their modules' source, never an import."""
    src = DARWIN.read_text()
    assert 'PY="${EA_NETPOLICY_PY:-/usr/bin/python3}"' in src and "pick_py" not in src
    code = ("import sys; sys.path.insert(0, sys.argv[1]); sys.modules['tool_gateway'] = None; "
            "sys.modules['deck_serve'] = None; import resident_netpolicy as NP; "
            "print(NP._deck_ports(), NP._gateway_port())")
    r = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "preprocessor")],
                       capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.strip() == "(3050, 3069) 3070", r.stderr


# ── this Mac's facts ─────────────────────────────────────────────────

IFCONFIG = """\
lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\toptions=1203<RXCSUM,TXCSUM,TXSTATUS,SW_TIMESTAMP>
\tinet 127.0.0.1 netmask 0xff000000
\tinet6 ::1 prefixlen 128
\tinet6 fe80::1%lo0 prefixlen 64 scopeid 0x1
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:01
\tinet6 fe80::1c2b:3c4d:5e6f:7081%en0 prefixlen 64 secured scopeid 0x7
\tinet 192.168.64.5 netmask 0xffffff00 broadcast 192.168.64.255
\tinet6 2001:db8:5::7 prefixlen 64 autoconf secured
\tinet 198.51.100.7 netmask 0xffffff00 broadcast 198.51.100.255
\tstatus: active
en1: flags=8822<BROADCAST,SMART,SIMPLEX,MULTICAST> mtu 1500
\tinet 203.0.113.9 netmask 0xffffff00 broadcast 203.0.113.255
utun1: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.101.102.103 --> 100.101.102.103 netmask 0xffffffff
\tinet6 fd7a:115c:a1e0::1:2 prefixlen 48
"""


def test_the_facts_come_from_ifconfig():
    links = NP.ifconfig_links(IFCONFIG)
    assert [ln["ifname"] for ln in links] == ["lo0", "en0", "en1", "utun1"]
    en0 = next(ln for ln in links if ln["ifname"] == "en0")
    assert {(a["local"], a["prefixlen"], a["scope"]) for a in en0["addr_info"]} == {
        ("fe80::1c2b:3c4d:5e6f:7081", 64, "link"), ("192.168.64.5", 24, "global"),
        ("2001:db8:5::7", 64, "global"), ("198.51.100.7", 24, "global")}
    routes = NP.ifconfig_routes(links)
    dsts = {r["dst"] for r in routes}
    assert {"192.168.64.0/24", "2001:db8:5::/64", "fe80::/64", "fd7a:115c:a1e0::/48"} <= dsts
    assert "203.0.113.0/24" not in dsts            # en1 is down
    assert not any(r["dev"] == "lo0" for r in routes)
    assert not any(r["dst"].startswith("100.101.102.103") for r in routes)   # a host address
    facts = NP.facts_from(UID, "nameserver 100.100.100.100\n", routes, links, deck_ports=(3050, 3069),
                          gateway_port=3070, plugin_allows=[])
    assert facts["tailnet"] == ["100.101.102.103", "fd7a:115c:a1e0::1:2"]
    assert "2001:db8:5::/64" in facts["onlink"]
    assert "fe80::1c2b:3c4d:5e6f:7081%en0" in {a["addr"] for a in facts["addresses"]}
    assert not any(a["dev"] == "lo0" for a in facts["addresses"])


# ── the probes, as pf answers them ───────────────────────────────────

def _targets():
    return NP.probe_targets(FACTS, {"tcp": [], "udp": []})


def test_this_mac_is_probed_through_listeners_and_each_class_is_there():
    targets = _targets()
    host = [t for t in targets if t["kind"] == "host"]
    assert host and all(t.get("listen") for t in host)
    hosts = [t["host"] for t in host]
    assert hosts[:4] == ["127.0.0.1", "::1", "::ffff:127.0.0.1", "fe80::1%lo0"]
    assert "fe80::1c2b:3c4d:5e6f:7081%en0" in hosts and "203.0.113.7" in hosts
    net = [t["host"] for t in targets if t["kind"] == "net"]
    # tailscaled answers its service address itself; an address no peer
    # holds stands in for the tailnet. An IPv4-mapped local range too.
    assert "100.100.100.100" not in net
    assert {NP.DARWIN_NET_PROBES[-1][0], "fd7a:115c:a1e0::ffff:fffe", "::ffff:10.255.255.254"} <= set(net)
    assert ipaddress.ip_address(NP.DARWIN_NET_PROBES[-1][0]) in ipaddress.ip_network("100.64.0.0/10")
    (gap,) = [t for t in targets if t["kind"] == "gap"]
    assert (gap["host"], gap["proto"], gap.get("listen")) == ("224.0.0.250", "udp", True)


def _answers(targets, **over):
    """Results as the test Mac gave them, with `over` {host: result}."""
    out = []
    for t in targets:
        if t["host"] in over:
            out.append(over[t["host"]])
        elif t["expect"] == "reached":
            out.append("open")
        elif t.get("listen"):
            out.append("open" if t["kind"] == "gap" else "blocked")
        else:
            out.append("ERRNO0" if ":" in t["host"] else "ECONNREFUSED")
    return out


def test_the_policy_shows_at_the_listeners_and_as_a_reset_on_local_ranges():
    targets = _targets()
    j = NP.judge(targets, _answers(targets))
    assert j["loaded"] and not j["deny_fail"] and not j["deny_unknown"] and not j["allow_fail"]
    assert j["gaps"] == ["link-scope multicast"]
    # No policy: every listener sees its probe, a local range does not answer.
    none = {t["host"]: ("open" if t.get("listen") else "timeout") for t in targets if t["expect"] == "refused"}
    j = NP.judge(targets, _answers(targets, **none))
    assert not j["loaded"] and j["deny_fail"]
    for host in ("127.0.0.1", "::ffff:127.0.0.1", "fe80::1%lo0", "10.255.255.254", "::ffff:10.255.255.254"):
        assert any(host in d for d in j["deny_fail"]), host
    # Linux reads the same answers otherwise.
    assert NP.verdict("refused", "ECONNREFUSED", "net", "Linux") == "fail"
    assert NP.verdict("refused", "ECONNREFUSED", "net", "Darwin") == "pass"
    assert NP.verdict("refused", "ERRNO0", "host", "Linux") == "unknown"
    assert NP.verdict("refused", "ERRNO0", "host", "Darwin") == "pass"
    assert NP.verdict("refused", "blocked", "host", "Darwin") == "pass"
    assert NP.verdict("refused", "open", "host", "Darwin") == "fail"


def _connect_runner(targets, prefix):
    """A probe run as this user that really connects or sends."""
    out = []
    for t in targets:
        fam = socket.AF_INET6 if ":" in t["host"] else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_STREAM if t["proto"] == "tcp" else socket.SOCK_DGRAM)
        s.settimeout(2)
        try:
            s.connect((t["host"], t["port"]))
            if t["proto"] == "udp":
                s.send(b"\0")
            out.append("open")
        except OSError:
            out.append("ECONNREFUSED")
        finally:
            s.close()
    return out


def test_a_listener_says_what_reached_it_whatever_the_probing_socket_was_told():
    targets = [{"host": "127.0.0.1", "port": 9, "proto": "tcp", "expect": "refused", "kind": "host",
                "label": "loopback", "listen": True},
               {"host": "127.0.0.1", "port": 9, "proto": "udp", "expect": "refused", "kind": "host",
                "label": "loopback over UDP", "listen": True},
               {"host": "192.0.2.1", "port": 9, "proto": "tcp", "expect": "refused", "kind": "host",
                "label": "an address this host does not hold", "listen": True}]
    probed, results = NP.run_listened(targets, [], runner=_connect_runner)
    assert [t["host"] for t in probed] == ["127.0.0.1", "127.0.0.1"], "no listener, no probe"
    assert all(t["port"] != 9 for t in probed)
    assert results == ["open", "open"]
    # A UDP send always "succeeds": only the listener says it arrived.
    probed, results = NP.run_listened(targets[:2], [], runner=lambda ts, p: ["timeout", "open"])
    assert results == ["blocked", "blocked"]


# ── the loader ───────────────────────────────────────────────────────

def test_the_loaders_fallback_ranges_are_the_policys():
    src = LOADER.read_text()
    local4 = re.search(r'^LOCAL4="([^"]*)"', src, re.M).group(1).split()
    local6 = re.search(r'^LOCAL6="([^"]*)"', src, re.M).group(1).split()
    assert local4 == [n for n, _ in NP.DENY4]
    assert local6 == [n for n, _ in NP.DENY6]


ANCHOR = "com.apple/250.ea-resident"


def _loader_host(tmp_path, resident=True, refs="", info="Status: Enabled for 0 days", main_rules=None,
                 interfaces="lo0", anchors="com.apple/200.AirDrop", earlier="", reached=False,
                 packets="0"):
    """A fake Mac for the loader: pfctl answers each query from the
    arguments, ifconfig gives IFCONFIG, nc listens for nothing, and sudo
    (the connect as ea-bot) gets through only when `reached`."""
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    log = tmp_path / "pfctl.log"
    main_rules = 'anchor "com.apple/*" all' if main_rules is None else main_rules
    rules = (f"block return out quick proto tcp from any to <ea_self> user = {UID}\n"
             f"  [ Evaluations: 9     Packets: {packets}     Bytes: 0     States: 0     ]")
    _stub(fake / "pfctl", (
        f'echo "pfctl $*" >> {log}\n'
        'case "$*" in\n'
        f'  "-s References") cat {tmp_path}/refs 2>/dev/null ;;\n'
        '  -E) echo "No ALTQ support in kernel"; echo "pf enabled"; echo "Token : 1234567" ;;\n'
        f'  *"-f -"*) cat > {tmp_path}/fallback.pf ;;\n'
        f'  "-s info") echo "{info}" ;;\n'
        f'  "-sr") printf "%s\\n" \'{main_rules}\' ;;\n'
        f'  "-s Interfaces -v") echo "{interfaces}" ;;\n'
        f'  "-a com.apple -s Anchors -v") printf "%s\\n" {anchors} {ANCHOR} ;;\n'
        f'  "-a {ANCHOR} -sr -v") printf "%s\\n" "{rules.splitlines()[0]}" "{rules.splitlines()[1]}" ;;\n'
        f'  "-a {ANCHOR} -sr") echo "block return out quick proto tcp from any to <ea_self> user = {UID}" ;;\n'
        f'  "-a com.apple/200.AirDrop -sr") printf "%s\\n" \'{earlier}\' ;;\n'
        'esac\n'
        f'[ -e {tmp_path}/refuse ] && case "$*" in *-f\\ /*) exit 1 ;; esac\n'
        'exit 0\n'))
    _stub(fake / "id", f'[ "$1 $2" = "-u ea-bot" ] && {{ {"echo " + str(UID) + "; exit 0" if resident else "exit 1"}; }}\n'
                       'exec /usr/bin/id "$@"\n')
    _stub(fake / "ifconfig", f"cat <<'EOF'\n{IFCONFIG}EOF\n")
    _stub(fake / "nc", 'sleep 3\n')
    _stub(fake / "sudo", f'echo "sudo $*" >> {log}\nexit {0 if reached else 1}\n')
    (tmp_path / "refs").write_text(refs)
    return fake, log


def _load(tmp_path, fake, rules):
    # never the host's own Tailscale files (on a Mac they are there)
    env = dict(os.environ, PATH=host_tools.stub_path(fake), EA_TS_DIR=str(tmp_path / "no-ts"),
               EA_TS_SOCKETS=str(tmp_path / "no-ts.sock"))
    return subprocess.run(["/bin/bash", str(LOADER), str(rules), ANCHOR, str(tmp_path / "token"),
                           str(tmp_path / "state")], capture_output=True, text=True, env=env, timeout=60)


def _state(tmp_path) -> dict:
    return dict(ln.split("=", 1) for ln in (tmp_path / "state").read_text().splitlines())


ROOT_FILE = Path("/etc/hosts")   # a regular file root owns, on Linux and on a Mac
needs_root_file = pytest.mark.skipif(
    not ROOT_FILE.exists() or os.lstat(os.path.realpath(ROOT_FILE)).st_uid != 0 or os.geteuid() == 0,
    reason="needs a root-owned file and a test that is not root")


@needs_root_file
def test_the_loader_holds_a_reference_loads_once_and_refills_the_live_tables(tmp_path):
    fake, log = _loader_host(tmp_path, packets="3")
    rules = os.path.realpath(ROOT_FILE)
    r = _load(tmp_path, fake, rules)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = log.read_text().splitlines()
    assert "pfctl -E" in calls and f"pfctl -a {ANCHOR} -f {rules}" in calls
    assert (tmp_path / "token").read_text().strip() == "1234567"
    (self_line,) = [c for c in calls if " -t ea_self -T replace " in c]
    for addr in ("127.0.0.1", "::1", "192.168.64.5", "198.51.100.7", "2001:db8:5::7", "100.101.102.103"):
        assert f" {addr}" in self_line, addr
    assert "fe80" not in self_line, "a table holds no scope id"
    (net_line,) = [c for c in calls if " -t ea_onlink -T replace " in c]
    assert {"192.168.64.5/24", "198.51.100.7/24", "2001:db8:5::7/64", "fd7a:115c:a1e0::1:2/48"} \
        == set(net_line.split(" -T replace ")[1].split())
    assert "203.0.113" not in net_line, "an interface that is down"
    st = _state(tmp_path)
    assert (st["in_effect"], st["mode"], st["probe"], st["refused"]) == ("1", "rules", "refused", "3")
    assert "pf refused 3 packet(s) of ea-bot" in r.stdout
    assert any(c.startswith("sudo -n -u ea-bot /usr/bin/nc -z") for c in calls), "the live connect"
    # The next run finds its reference held, the file the same: no -E, no
    # load, the tables refilled again, no connect within five minutes.
    (tmp_path / "refs").write_text("TOKENS:\nPID  Process Name  TOKEN  TIMESTAMP\n12  pfctl  1234567  0 days\n")
    log.write_text("")
    assert _load(tmp_path, fake, rules).returncode == 0
    calls = log.read_text().splitlines()
    assert "pfctl -E" not in calls and f"pfctl -a {ANCHOR} -f {rules}" not in calls
    assert any(" -t ea_onlink -T replace " in c for c in calls)
    assert not any(c.startswith("sudo") for c in calls)


@needs_root_file
@pytest.mark.parametrize("change, why", [
    ({"info": "Status: Disabled for 0 days"}, "pf is disabled"),
    ({"main_rules": "scrub-anchor \"com.apple/*\" all"}, "no longer evaluates anchor"),
    ({"interfaces": "lo0 (skip)"}, "pf skips lo0"),
    ({"earlier": "pass out quick all"}, "com.apple/200.AirDrop, evaluated before ours, has a pass quick rule"),
    ({"reached": True}, "a connect as ea-bot to a listener on 127.0.0.1 got through"),
])
def test_the_loader_says_when_the_loaded_rules_are_not_in_effect(tmp_path, change, why):
    fake, log = _loader_host(tmp_path, **change)
    r = _load(tmp_path, fake, os.path.realpath(ROOT_FILE))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "NOT IN EFFECT" in r.stdout and why in r.stdout
    st = _state(tmp_path)
    assert st["in_effect"] == "0" and why in st["why"]
    state = NP.pf_state(tmp_path / "state") if os.geteuid() == 0 else None
    assert state is None or state["problem"]


@needs_root_file
def test_an_inbound_pass_quick_before_ours_is_no_finding(tmp_path):
    fake, log = _loader_host(tmp_path, earlier="pass in quick on awdl0 all")
    assert _load(tmp_path, fake, os.path.realpath(ROOT_FILE)).returncode == 0


@needs_root_file
def test_pf_refusing_the_file_loads_the_fallback(tmp_path):
    fake, log = _loader_host(tmp_path)
    (tmp_path / "refuse").write_text("")
    r = _load(tmp_path, fake, os.path.realpath(ROOT_FILE))
    assert r.returncode == 1 and "pf refused" in r.stdout
    assert f"user {UID}" in (tmp_path / "fallback.pf").read_text()
    assert _state(tmp_path)["mode"] == "fallback"


def test_the_loader_fails_closed_on_rules_it_cannot_trust(tmp_path):
    """A rules file that is missing or not root's alone gives way to the
    fallback: this Mac and every local range refused, no allowlist."""
    fake, log = _loader_host(tmp_path)
    mine = tmp_path / "rules.pf"
    mine.write_text("pass out all\n")       # the test's own: not root's
    for rules in (mine, tmp_path / "missing.pf"):
        r = _load(tmp_path, fake, rules)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "loaded the fallback" in r.stdout
        fallback = (tmp_path / "fallback.pf").read_text()
        assert "block return out quick on lo0 inet6 proto { tcp udp } from any to fe80::/10" in fallback
        assert "block return out quick proto { tcp udp } from any to { self, 0.0.0.0/8," in fallback
        assert f"user {UID}" in fallback and "\npass" not in fallback
        for net, _ in NP.DENY4 + NP.DENY6:
            assert net in fallback
        assert f"-f {rules}" not in log.read_text()
        assert _state(tmp_path)["mode"] == "fallback" and _state(tmp_path)["in_effect"] == "0"


def test_the_loader_does_nothing_without_the_resident(tmp_path):
    fake, log = _loader_host(tmp_path, resident=False)
    r = _load(tmp_path, fake, tmp_path / "missing.pf")
    assert r.returncode == 0 and "nothing to load" in r.stdout
    assert not log.exists()


# ── the loader closes the Tailscale daemons' local API ───────────────

@pytest.fixture
def api_host(tmp_path):
    """The fake Mac above with a standalone app's token file and loopback
    port (ipnport) and an open-source daemon's socket. ls and chmod keep a
    deny entry as PATH.ace, stat gives PATH.ino as the inode, lsof answers
    from lsof_mine (ea-bot's sockets) and lsof_all, and sudo refuses every
    probe as ea-bot unless `reach_api` exists (curl then exits 7)."""
    fake, log = _loader_host(tmp_path)
    ts_dir = tmp_path / "ts"
    ts_dir.mkdir()
    token = ts_dir / "sameuserproof-49156"
    token.write_text("secret")
    (ts_dir / "ipnport").symlink_to("49156")
    short = Path(tempfile.mkdtemp(prefix="ea-ts-", dir="/tmp"))
    sock = short / "tailscaled.socket"
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(sock))
    s.close()
    (Path(f"{token}.ino")).write_text("21\n")
    (Path(f"{sock}.ino")).write_text("22\n")
    _stub(fake / "ls", 'for p; do :; done; echo "-rw-r----- 1 root admin 6 Jan 1 00:00 $p"\n'
                       '[ -f "$p.ace" ] && echo " 0: $(cat "$p.ace")"\nexit 0\n')
    _stub(fake / "chmod", f'case "$1" in\n'
                          f'  +a) [ -e {tmp_path}/nochmod ] && exit 1; printf "%s\\n" "$2" > "$3.ace" ;;\n'
                          '  -a) rm -f "$3.ace" ;;\n'
                          '  *) exec /bin/chmod "$@" ;;\nesac\n')
    _stub(fake / "stat", 'for p; do :; done; cat "$p.ino" 2>/dev/null || echo 1\n')
    _stub(fake / "lsof", f'case "$*" in *-u*) cat {tmp_path}/lsof_mine 2>/dev/null ;; '
                         f'*) cat {tmp_path}/lsof_all 2>/dev/null ;; esac\nexit 0\n')
    _stub(fake / "sudo", f'echo "sudo $*" >> {log}\n'
                         'case "$*" in\n'
                         f'  */bin/cat*|*curl*|*" 49156"*) [ -e {tmp_path}/reach_api ] && exit 0\n'
                         '    case "$*" in *curl*) exit 7 ;; esac; exit 1 ;;\n'
                         'esac\nexit 1\n')
    env = {"EA_TS_DIR": str(ts_dir), "EA_TS_SOCKETS": str(sock)}

    def load():
        e = dict(os.environ, PATH=host_tools.stub_path(fake), **env)
        return subprocess.run(["/bin/bash", str(LOADER), os.path.realpath(ROOT_FILE), ANCHOR,
                               str(tmp_path / "token"), str(tmp_path / "state")],
                              capture_output=True, text=True, env=e, timeout=60)
    yield load, log, token, sock, env
    import shutil
    shutil.rmtree(short, ignore_errors=True)


@needs_root_file
def test_the_loader_denies_the_local_api_to_the_resident_and_says_so(api_host, tmp_path):
    load, log, token, sock, env = api_host
    r = load()
    assert r.returncode == 0, r.stdout + r.stderr
    st = _state(tmp_path)
    assert st["api_direct"] == "denied" and st["api_direct_why"] == ""
    assert set(st["api_direct_judged"].split()) == {f"{token}@21", f"{sock}@22"}
    assert Path(f"{token}.ace").read_text().strip() == "user:ea-bot deny read"
    # the folder: denied with inheritance, so a token made there later is born denied
    folder_ace = Path(f"{token.parent}.ace").read_text().strip()
    assert folder_ace.startswith("user:ea-bot deny list,search,") and "file_inherit" in folder_ace
    assert Path(f"{sock}.ace").read_text().strip() == "user:ea-bot deny write,append"
    calls = log.read_text()
    assert f"/bin/cat {token}" in calls and f"--unix-socket {sock}" in calls
    assert "/usr/bin/nc -z -G 2 127.0.0.1 49156" in calls
    assert "put the deny entry" in r.stderr
    # The next run within five minutes, the same files: no probe, the same word.
    log.write_text("")
    assert load().returncode == 0
    assert _state(tmp_path)["api_direct"] == "denied" and "/bin/cat" not in log.read_text()
    # A daemon restart made a new socket: it is judged, probes and all.
    Path(f"{sock}.ino").write_text("23\n")
    Path(f"{sock}.ace").unlink()
    assert load().returncode == 0
    st = _state(tmp_path)
    assert st["api_direct"] == "denied" and f"{sock}@23" in st["api_direct_judged"]
    assert f"--unix-socket {sock}" in log.read_text() and Path(f"{sock}.ace").exists()


@needs_root_file
@pytest.mark.parametrize("setup, why", [
    ("reach", "as ea-bot got through"),
    ("left", "holds a connection to"),
    ("nochmod", "no deny entry for ea-bot"),
])
def test_the_loader_says_when_the_local_api_is_open(api_host, tmp_path, setup, why):
    load, log, token, sock, env = api_host
    if setup == "reach":
        (tmp_path / "reach_api").write_text("")
    elif setup == "left":
        (tmp_path / "lsof_mine").write_text("p77\nf3\nn->0xabc\n")
        (tmp_path / "lsof_all").write_text(f"p9\nf7\nd0x111\nn{sock}\nf9\nd0xabc\nn{sock}\n")
    else:
        (tmp_path / "nochmod").write_text("")
    load()
    st = _state(tmp_path)
    assert st["api_direct"] == "open" and why in st["api_direct_why"], st


@needs_root_file
def test_the_local_api_counts_as_open_while_the_policy_is_not_in_effect(tmp_path):
    fake, log = _loader_host(tmp_path, info="Status: Disabled for 0 days")
    ts_dir = tmp_path / "ts"
    ts_dir.mkdir()
    (ts_dir / "sameuserproof-1").write_text("x")
    _stub(fake / "ls", 'echo x; echo " 0: user:ea-bot deny read"; '
                       'echo " 1: user:ea-bot deny list,search,readattr,readextattr,readsecurity,'
                       'file_inherit,directory_inherit"\n')
    _stub(fake / "stat", "echo 5\n")
    e = dict(os.environ, PATH=host_tools.stub_path(fake), EA_TS_DIR=str(ts_dir),
             EA_TS_SOCKETS=str(tmp_path / "none.sock"))
    subprocess.run(["/bin/bash", str(LOADER), os.path.realpath(ROOT_FILE), ANCHOR,
                    str(tmp_path / "token"), str(tmp_path / "state")], env=e, capture_output=True,
                   timeout=60)
    assert _state(tmp_path)["api_direct"] == "open"


@needs_root_file
def test_with_no_tailscale_the_local_api_is_none(tmp_path):
    fake, log = _loader_host(tmp_path)
    e = dict(os.environ, PATH=host_tools.stub_path(fake), EA_TS_DIR=str(tmp_path / "no-ts"),
             EA_TS_SOCKETS=str(tmp_path / "none.sock"))
    r = subprocess.run(["/bin/bash", str(LOADER), os.path.realpath(ROOT_FILE), ANCHOR,
                        str(tmp_path / "token"), str(tmp_path / "state")], env=e,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    st = _state(tmp_path)
    assert st["api_direct"] == "none" and st["api_direct_judged"] == ""


def test_the_policy_rollback_takes_the_deny_entries_away():
    src = (ROOT / "deploy" / "macos" / "resident-netpolicy.sh").read_text()
    body = src[src.index("rollback(){"):src.index("case \"${1:-}\" in")]
    assert 'chmod -a "user:$RESIDENT deny read"' in body
    assert 'chmod -a "user:$RESIDENT deny write,append"' in body


# ── what the loader found, read ──────────────────────────────────────

def test_the_state_is_read_only_when_root_wrote_it_and_says_why_not(tmp_path, monkeypatch):
    p = tmp_path / "state"
    now = time.time()
    p.write_text(f"time={int(now)}\nin_effect=1\nmode=rules\nwhy=\nrefused=4\n")
    if os.geteuid() != 0:
        assert NP.pf_state(p, now)["problem"].endswith("is not root's alone")
    real_lstat = Path.lstat

    def as_root(self):
        st = real_lstat(self)
        return os.stat_result((st.st_mode & ~0o022, *st[1:4], 0, *st[5:]))
    monkeypatch.setattr(Path, "lstat", as_root)
    assert NP.pf_state(p, now)["problem"] == ""
    p.write_text(f"time={int(now)}\nin_effect=0\nmode=rules\nwhy=pf skips lo0 (set skip on lo0)\n")
    assert NP.pf_state(p, now)["problem"] == "not in effect: pf skips lo0 (set skip on lo0)"
    p.write_text(f"time={int(now) - 600}\nin_effect=1\nmode=rules\n")
    assert "last ran 10 minute(s) ago" in NP.pf_state(p, now)["problem"]
    p.write_text(f"time={int(now)}\nin_effect=0\nmode=fallback\n")
    assert "fallback" in NP.pf_state(p, now)["problem"]
    assert "has not run" in NP.pf_state(tmp_path / "none", now)["problem"]


# ── the root script on a fake Mac ────────────────────────────────────

def _mac(tmp_path, probe_exit=0):
    """The root script's Darwin branch as root on a fake Mac: uname says
    Darwin, id says 0, dscl knows ea-bot, pfctl, launchctl and plutil log;
    install and chown copy without changing owners. The renderer is a fake
    python3 that answers for the real one (it would read this host)."""
    fake, etc, libexec, launchd, run = (tmp_path / n for n in ("bin", "etc", "libexec", "LaunchDaemons", "run"))
    for d in (fake, launchd, run):
        d.mkdir()
    log = tmp_path / "log"
    stubs = {
        "uname": "echo Darwin",
        "id": f'case "$*" in "-u ea-bot") echo {UID} ;; *) echo 0 ;; esac',
        "dscl": f'[ "$3" = /Users/ea-bot ] && echo "NFSHomeDirectory: {tmp_path}/ea-bot"; exit 0',
        "pfctl": (f'echo "pfctl $*" >> {log}; case "$*" in -E) echo "Token : 42" ;; '
                  '"-s info") echo "Status: Enabled" ;; "-sr") echo \'anchor "com.apple/*" all\' ;; '
                  f'"-a {ANCHOR} -sr") echo "block return out quick proto tcp from any to <ea_self> user = {UID}" ;; '
                  'esac; exit 0'),
        "launchctl": f'echo "launchctl $*" >> {log}; exit 0',
        "plutil": "exit 0",
        "ifconfig": "exit 0",
        "nc": "exit 1",
        "sudo": "exit 1",
        # The loader asks find whether root owns the rules: here it does.
        "find": 'echo "$1"',
        "chown": "exit 0",
        "install": ('d=0; args=""\n'
                    'while [ $# -gt 0 ]; do case "$1" in -d) d=1; shift ;; -o|-g|-m) shift 2 ;; *) args="$args $1"; shift ;; esac; done\n'
                    'if [ $d = 1 ]; then mkdir -p $args; else set -- $args; cp "$1" "$2"; fi'),
    }
    for name, body in stubs.items():
        _stub(fake / name, body + "\n")
    py = fake / "py"
    _stub(py, (
        f'echo "py $*" >> {log}\n'
        'case "$*" in\n'
        f'  *" render --format pf"*) printf "%s\\n" "# made-up rules" "#   decks  tcp 127.0.0.1 port 3050-3069: the EA\'s own deck servers" "pass out quick inet proto tcp from any to 127.0.0.1 port 3050:3069 user {UID}" ;;\n'
        f'  *" probe"*) echo "pass     expect refused  tcp 127.0.0.1:9 (loopback): blocked"; exit {probe_exit} ;;\n'
        '  *" drift"*) echo "no drift: the rules match this host" ;;\n'
        'esac\n'))
    env = dict(os.environ, PATH=host_tools.stub_path(fake), EA_NETPOLICY_ETC=str(etc),
               EA_LIBEXEC_DIR=str(libexec), EA_LAUNCHD_DIR=str(launchd), EA_NETPOLICY_RUN=str(run),
               EA_NETPOLICY_PY=str(py))
    env.pop("SUDO_USER", None)
    return env, log, etc, libexec, launchd


def _run(env, *args):
    return subprocess.run(["bash", str(ENABLER), *args], capture_output=True, text=True, env=env, timeout=60)


def test_the_script_installs_the_rules_the_loader_and_the_boot_job(tmp_path):
    env, log, etc, libexec, launchd = _mac(tmp_path)
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (etc / "resident-netpolicy.pf").read_text().startswith("# made-up rules")
    assert (libexec / "ea-resident-netpolicy-load.sh").read_bytes() == LOADER.read_bytes()
    plist = (launchd / "org.ea-system.ea-resident-netpolicy.plist").read_text()
    for want in ("<key>RunAtLoad</key><true/>", "<key>StartInterval</key><integer>60</integer>",
                 "<string>/private/var/run/resolv.conf</string>", f"<string>{libexec}/ea-resident-netpolicy-load.sh</string>",
                 f"<string>{ANCHOR}</string>", f"<string>{tmp_path / 'run'}/ea-resident-netpolicy.state</string>"):
        assert want in plist, want
    assert "<key>UserName</key>" not in plist, "the loader runs as root"
    calls = log.read_text().splitlines()
    assert any(c.startswith(f"pfctl -n -a {ANCHOR} -f ") for c in calls), "checked before install"
    assert "pfctl -E" in calls and f"pfctl -a {ANCHOR} -f {etc}/resident-netpolicy.pf" in calls
    assert f"launchctl bootstrap system {launchd}/org.ea-system.ea-resident-netpolicy.plist" in calls
    assert any(c.endswith(" probe") for c in calls)
    assert "allow decks" in r.stdout and "this Mac and local networks refuse it" in r.stdout
    # A second run renders and loads again; it adds nothing else.
    before = sorted(p.name for p in (etc, libexec, launchd) for p in p.iterdir())
    assert _run(env).returncode == 0
    assert sorted(p.name for p in (etc, libexec, launchd) for p in p.iterdir()) == before


def test_a_failed_probe_says_how_to_roll_back(tmp_path):
    env, log, *_ = _mac(tmp_path, probe_exit=1)
    r = _run(env)
    assert r.returncode == 1 and "--rollback" in r.stderr


def test_the_rollback_removes_it_all_and_releases_the_reference(tmp_path):
    env, log, etc, libexec, launchd = _mac(tmp_path)
    assert _run(env).returncode == 0
    (tmp_path / "run" / "ea-resident-netpolicy.token").write_text("42\n")
    log.write_text("")
    r = _run(env, "--rollback")
    assert r.returncode == 0, r.stdout + r.stderr
    calls = log.read_text().splitlines()
    assert "launchctl bootout system/org.ea-system.ea-resident-netpolicy" in calls
    assert f"pfctl -a {ANCHOR} -F all" in calls and "pfctl -X 42" in calls
    assert not etc.exists() and not list(libexec.iterdir()) and not list(launchd.iterdir())
    assert not (tmp_path / "run" / "ea-resident-netpolicy.token").exists()
    assert not (tmp_path / "run" / "ea-resident-netpolicy.state").exists()


@pytest.mark.parametrize("token, held", [("42\n", True), ("7\n", False), ("\n", False), (None, False)])
def test_the_status_says_whether_the_enable_reference_is_held(tmp_path, token, held):
    env, *_ = _mac(tmp_path)
    if token is not None:
        (tmp_path / "run" / "ea-resident-netpolicy.token").write_text(token)
    fake = Path(env["PATH"].split(":", 1)[0])
    _stub(fake / "pfctl", 'case "$*" in "-s References") %s ;; esac; exit 0\n'
          % ("echo '1 made-up 42'" if token != "\n" else ":"))
    r = _run(env, "--status")
    assert "== pf ==" in r.stdout, r.stdout + r.stderr
    assert ("the policy's enable reference is held" in r.stdout) is held
    assert ("holds no enable reference" in r.stdout) is not held


def test_print_needs_no_root_and_status_and_rollback_do(tmp_path):
    env, log, *_ = _mac(tmp_path)
    fake = Path(env["PATH"].split(":", 1)[0])
    _stub(fake / "id", f'case "$*" in "-u ea-bot") echo {UID} ;; *) echo 501 ;; esac\n')
    r = _run(env, "--print")
    assert r.returncode == 0 and "# made-up rules" in r.stdout
    for mode in ("--status", "--rollback", ""):
        r = _run(env, *([mode] if mode else []))
        assert r.returncode == 1 and "run as root" in r.stderr, mode


def test_on_linux_the_script_stays_the_nftables_one():
    src = ENABLER.read_text()
    assert 'if [ "$(uname -s)" = Darwin ]; then\n    exec /bin/bash "$REPO_DIR/deploy/macos/resident-netpolicy.sh" "$@"' in src
    assert "nft" in src and "pfctl" not in src


# ── the audit, the doctor and the status light ───────────────────────

WHO = audit.Who(2 ** 31 - 7, frozenset({2 ** 31 - 7}))
IN_EFFECT = {"problem": "", "refused": "7"}


@pytest.fixture
def mac_installed(monkeypatch, tmp_path):
    # The real path: on a Mac /tmp is a link the audit reads as one the resident could replace.
    base = Path(os.path.realpath(tempfile.mkdtemp(dir="/tmp", prefix="ea-test-netpolicy-mac-")))
    base.chmod(0o755)
    facts = dict(FACTS, uid=WHO.uid)
    rules = base / "resident-netpolicy.pf"
    rules.write_text(NP.render_pf(facts))
    rules.chmod(0o644)
    plist = base / "org.ea-system.ea-resident-netpolicy.plist"
    plist.write_text("<plist/>")
    plist.chmod(0o644)
    state = {"shown": "\tstate = not running\n\tlast exit code = 0\n", "over": {}, "probed": 0,
             "loader": dict(IN_EFFECT)}
    monkeypatch.setattr(NP, "PF_RULES_FILE", rules)
    monkeypatch.setattr(audit, "NETPOLICY_OWNER_UID", os.geteuid())
    monkeypatch.setattr(NP, "system_facts", lambda: facts)
    monkeypatch.setattr(NP, "sockets", lambda: {"tcp": [], "udp": []})
    import resident_io
    monkeypatch.setattr(resident_io, "_policy_allows", lambda argv: True)

    def listened(targets, prefix):
        state["probed"] += 1
        return targets, _answers(targets, **state["over"])
    monkeypatch.setattr(NP, "run_listened", listened)
    ctx = audit.Ctx(ea_dir=base / "ea", private=base / "priv", owner_home=base, owner_logs=base / "logs",
                    live_tree=base / "no-live", lanes_tree=None, eabot_home=None, resident=WHO, repo=ROOT)

    def check():
        return audit.check_netpolicy(ctx, system="Darwin", state=state["loader"],
                                     job=("org.ea-system.ea-resident-netpolicy", plist, state["shown"]))
    yield check, state, rules, plist
    import shutil
    shutil.rmtree(base, ignore_errors=True)


def test_the_audit_passes_an_installed_policy_in_effect_and_names_what_pf_cannot_reach(mac_installed):
    check, state, rules, plist = mac_installed
    got = check()
    assert [r["status"] for r in got] == ["PASS", "PASS", "PASS"], got
    assert "its last run clean and the policy in effect" in got[0]["detail"]
    assert ("outside pf's reach on macOS: ICMP, multicast and the local network's IPv6 link-local "
            "addresses (link-scope multicast got through)") in got[1]["detail"]


def test_the_audit_fails_a_policy_its_loader_found_not_in_effect(mac_installed):
    check, state, rules, plist = mac_installed
    state["loader"] = {"problem": "not in effect: pf skips lo0 (set skip on lo0)"}
    got = check()
    assert got[0]["status"] == "FAIL" and "pf skips lo0" in got[0]["detail"]


def test_the_audit_fails_a_job_that_is_gone_or_exited_1(mac_installed):
    check, state, rules, plist = mac_installed
    state["shown"] = "\tlast exit code = 1\n"
    got = check()
    assert got[0]["status"] == "FAIL" and "the loader's last run exited 1" in got[0]["detail"]
    state["shown"] = None
    assert "is not loaded" in check()[0]["detail"]
    plist.unlink()
    assert "is missing, so a boot loads no policy" in check()[0]["detail"]
    rules.unlink()
    got = check()
    assert [r["status"] for r in got] == ["WARN"] and "not installed" in got[0]["detail"]
    assert got[0]["fix"] == "sudo bash deploy/enable-resident-netpolicy.sh"


def test_the_audit_fails_probes_that_get_through(mac_installed):
    check, state, rules, plist = mac_installed
    state["over"] = {"127.0.0.1": "open", "10.255.255.254": "timeout"}
    got = check()
    assert got[1]["status"] == "FAIL"
    assert "(loopback): open" in got[1]["detail"]


def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_mac_netpolicy", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_names_the_policy_and_whether_it_is_in_effect(monkeypatch, tmp_path):
    doctor = _doctor()
    import pwd
    me = pwd.getpwuid(os.getuid())
    monkeypatch.setattr(doctor.pwd, "getpwnam", lambda name: me)
    rules, plist = tmp_path / "rules.pf", tmp_path / "job.plist"
    monkeypatch.setattr(NP, "PF_RULES_FILE", rules)
    job = ("org.ea-system.ea-resident-netpolicy", plist, "\tlast exit code = 0\n")
    doctor.RESULTS.clear()
    doctor.check_launchd_netpolicy(job, state=dict(IN_EFFECT))
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and row["detail"].startswith("not installed")
    rules.write_text("x")
    plist.write_text("x")
    doctor.RESULTS.clear()
    doctor.check_launchd_netpolicy(("org.ea-system.ea-resident-netpolicy", plist, "\tlast exit code = 1\n"),
                                   state={"problem": "not in effect: pf is disabled"})
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "the loader's last run exited 1" in row["detail"]
    assert "not in effect: pf is disabled" in row["detail"]
    if os.geteuid() != 0:
        assert "not root's alone" in row["detail"]


def test_the_status_light_warns_within_one_interval(monkeypatch, tmp_path):
    import status_light as sl
    rules = tmp_path / "rules.pf"
    rules.write_text("x")
    monkeypatch.setattr(NP, "PF_RULES_FILE", rules)
    ctx = None
    assert sl.src_netpolicy(ctx, system="Darwin", state=dict(IN_EFFECT)) == []
    (c,) = sl.src_netpolicy(ctx, system="Darwin", state={"problem": "not in effect: pf is disabled"})
    assert c.level == "warn" and "pf is disabled" in c.line
    assert sl.src_netpolicy(ctx, system="Linux", state={"problem": "x"}) == []
    rules.unlink()
    assert sl.src_netpolicy(ctx, system="Darwin", state={"problem": "x"}) == []
