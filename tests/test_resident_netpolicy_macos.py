"""The resident's network policy on macOS (#845): pf rules, their facts,
the probes as pf answers them, the loader, the root script's Darwin branch,
and the boundary audit's and the doctor's lines.

On the test Mac (macOS 26) pf rules in an anchor under com.apple matched
ea-bot's sockets (`user <uid>`) with no edit to /etc/pf.conf; a TCP connect
to a local range was reset at once, one to this Mac ran to its timeout, a
UDP datagram was dropped with no error, and an IPv6 reset left an error of
0. These cases pin that, on made-up facts and fake tools, and run on Linux
and on the macOS wall alike. Made-up values only.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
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
    "onlink": ["172.21.233.200/29", "203.0.113.0/24", "2001:db8:5::/64"],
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
    for name, body in re.findall(r"^table <(\w+)> const \{ (.*) \}$", text, re.M):
        out[name] = [ipaddress.ip_network(x.strip()) for x in body.split(",")]
    return out


def test_the_rules_match_only_the_residents_sockets_and_allow_first():
    text = NP.render_pf(FACTS)
    rules = [ln for ln in text.splitlines() if ln and not ln.startswith(("#", "table"))]
    assert rules and all(f"user {UID}" in ln for ln in rules), rules
    first_block = next(i for i, ln in enumerate(rules) if ln.startswith("block"))
    assert all(ln.startswith("pass") for ln in rules[:first_block])
    assert all(ln.startswith("block") for ln in rules[first_block:])
    for e in NP.allowlist(FACTS):
        fam = "inet6" if ":" in e["daddr"] else "inet"
        want = (f"pass out quick {fam} proto {e['proto']} from any to {e['daddr']} "
                f"port {e['ports'].replace('-', ':')} user {UID}")
        assert any(ln.startswith(want) for ln in rules), want
    assert "port 3050:3069" in text and "port 8123" in text
    # Answers to loopback clients of the resident's listeners keep state.
    assert f"pass in quick on lo0 inet proto {{ tcp udp }} from any to 127.0.0.0/8 user {UID} keep state" in text
    assert f"pass in quick on lo0 inet6 proto {{ tcp udp }} from any to ::1 user {UID} keep state" in text


def test_this_mac_is_dropped_local_ranges_reset_and_udp_dropped():
    text = NP.render_pf(FACTS)
    assert f"block drop out quick proto {{ tcp udp }} from any to self user {UID}" in text
    for fam, table in (("inet", "ea_deny4"), ("inet6", "ea_deny6")):
        assert f"block return out quick {fam} proto tcp from any to <{table}> user {UID}" in text
        assert f"block drop out quick {fam} proto udp from any to <{table}> user {UID}" in text
    assert "block return out quick proto udp" not in text
    # No rule names anything but the resident: the internet stays open.
    assert "pass out all" not in text and not re.search(r"^block (return|drop) out quick( inet6?)? proto \S+ "
                                                       r"from any to \S+$", text, re.M)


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
    assert covered(ipaddress.ip_network("203.0.113.0/24"), d4)       # on-link, public
    assert covered(ipaddress.ip_network("2001:db8:5::/64"), d6)      # on-link, global IPv6
    for public in ("1.1.1.1/32", "2606:4700::1111/128", "8.8.8.8/32"):
        net = ipaddress.ip_network(public)
        assert not covered(net, d4 + d6), public


def test_the_rules_keep_their_facts_for_the_drift_check():
    text = NP.render_pf(FACTS)
    stored = NP.parse(text)
    assert stored["uid"] == UID and stored["deck_ports"] == [3050, 3069]
    assert NP.drift(stored, FACTS) == []
    moved = dict(FACTS, nameservers=["192.0.2.53"])
    assert any("192.0.2.53" in d for d in NP.drift(stored, moved))


def test_the_render_command_picks_pf_on_a_mac(tmp_path, capsys):
    facts = tmp_path / "facts.json"
    facts.write_text(json.dumps(FACTS))
    assert NP.main(["render", "--facts", str(facts)]) == 0
    assert "table <ea_deny4>" in capsys.readouterr().out
    assert NP.main(["render", "--facts", str(facts), "--format", "nft"]) == 0
    assert "table inet ea_resident" in capsys.readouterr().out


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
\tstatus: active
en1: flags=8822<BROADCAST,SMART,SIMPLEX,MULTICAST> mtu 1500
\tinet 198.51.100.9 netmask 0xffffff00 broadcast 198.51.100.255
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
        ("2001:db8:5::7", 64, "global")}
    routes = NP.ifconfig_routes(links)
    dsts = {r["dst"] for r in routes}
    assert {"192.168.64.0/24", "2001:db8:5::/64", "fe80::/64", "fd7a:115c:a1e0::/48"} <= dsts
    assert "198.51.100.0/24" not in dsts            # en1 is down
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


def test_the_probes_wait_for_udp_answers_and_leave_link_local_out():
    targets = _targets()
    udp = [t for t in targets if t["proto"] == "udp"]
    assert udp and all(t.get("reply") for t in udp)
    hosts = {t["host"] for t in targets}
    assert not any("%" in h for h in hosts), "pf finds no owner for a link-local packet"
    # tailscaled answers its service address itself; an address no peer
    # holds stands in for the tailnet.
    assert "100.100.100.100" not in {t["host"] for t in targets if t["kind"] == "net"}
    assert {NP.DARWIN_NET_PROBES[-1][0], "fd7a:115c:a1e0::ffff:fffe"} <= hosts
    assert ipaddress.ip_address(NP.DARWIN_NET_PROBES[-1][0]) in ipaddress.ip_network("100.64.0.0/10")
    wire = json.loads(NP.probe_argv(udp)[-1])
    assert all(w.get("reply") for w in wire)


def _answers(targets, **over):
    """Results as pf gives them on the test Mac, with `over` applied."""
    out = []
    for t in targets:
        if t["host"] in over:
            out.append(over[t["host"]])
        elif t["expect"] == "reached":
            out.append("open")
        elif t["kind"] == "host":
            out.append("ERRNO0" if ":" in t["host"] else "timeout")
        else:
            out.append("ERRNO0" if ":" in t["host"] else "ECONNREFUSED")
    return out


def test_the_policy_shows_as_silence_here_and_a_reset_on_local_ranges():
    targets = _targets()
    j = NP.judge(targets, _answers(targets))
    assert j["loaded"] and not j["deny_fail"] and not j["deny_unknown"] and not j["allow_fail"]
    # No policy: this Mac's stack answers at once, a local range not at all.
    none = {t["host"]: ("ECONNREFUSED" if t["kind"] == "host" else "timeout")
            for t in targets if t["expect"] == "refused"}
    j = NP.judge(targets, _answers(targets, **none))
    assert not j["loaded"] and j["deny_fail"]
    assert any("127.0.0.1" in d for d in j["deny_fail"])
    assert any("10.255.255.254" in d for d in j["deny_fail"])
    # Linux reads the same answers otherwise.
    assert NP.verdict("refused", "ECONNREFUSED", "net", "Linux") == "fail"
    assert NP.verdict("refused", "ECONNREFUSED", "net", "Darwin") == "pass"
    assert NP.verdict("refused", "ERRNO0", "host", "Linux") == "unknown"
    assert NP.verdict("refused", "ERRNO0", "host", "Darwin") == "pass"


def test_an_address_gained_since_the_last_load_is_no_evidence_but_loopback_is():
    """A reset from this Mac's own tailnet address, before the loader read
    it into `self` (after a boot, until the next run), reads as the
    stack's. Loopback is in `self` from the first load."""
    assert NP.verdict("refused", "ECONNREFUSED", "host", "Darwin", "100.101.102.103") == "unknown"
    assert NP.verdict("refused", "ECONNREFUSED", "host", "Darwin", "127.0.0.1") == "fail"
    assert NP.verdict("refused", "ECONNREFUSED", "host", "Linux", "100.101.102.103") == "fail"


# ── the loader ───────────────────────────────────────────────────────

def test_the_loaders_fallback_ranges_are_the_policys():
    src = LOADER.read_text()
    local4 = re.search(r'^LOCAL4="([^"]*)"', src, re.M).group(1).split()
    local6 = re.search(r'^LOCAL6="([^"]*)"', src, re.M).group(1).split()
    assert local4 == [n for n, _ in NP.DENY4]
    assert local6 == [n for n, _ in NP.DENY6]


def _loader_host(tmp_path, resident=True, refs=""):
    fake = tmp_path / "bin"
    fake.mkdir()
    log = tmp_path / "pfctl.log"
    _stub(fake / "pfctl", (
        f'echo "pfctl $*" >> {log}\n'
        'case "$*" in\n'
        f'  "-s References") cat {tmp_path}/refs 2>/dev/null ;;\n'
        '  -E) echo "No ALTQ support in kernel"; echo "pf enabled"; echo "Token : 1234567" ;;\n'
        f'  *"-f -"*) cat > {tmp_path}/fallback.pf ;;\n'
        'esac\n'
        f'[ -e {tmp_path}/refuse ] && case "$*" in *-f\\ /*) exit 1 ;; esac\n'
        'exit 0\n'))
    _stub(fake / "id", f'[ "$1 $2" = "-u ea-bot" ] && {{ {"echo " + str(UID) + "; exit 0" if resident else "exit 1"}; }}\n'
                       'exec /usr/bin/id "$@"\n')
    (tmp_path / "refs").write_text(refs)
    return fake, log


def _load(tmp_path, fake, rules):
    env = dict(os.environ, PATH=host_tools.stub_path(fake))
    return subprocess.run(["/bin/bash", str(LOADER), str(rules), "com.apple/250.ea-resident",
                           str(tmp_path / "token")], capture_output=True, text=True, env=env, timeout=30)


ROOT_FILE = Path("/etc/hosts")   # a regular file root owns, on Linux and on a Mac


@pytest.mark.skipif(not ROOT_FILE.exists() or os.lstat(ROOT_FILE).st_uid != 0 or os.geteuid() == 0,
                    reason="needs a root-owned file and a test that is not root")
def test_the_loader_holds_a_reference_and_loads_a_rules_file_root_owns(tmp_path):
    fake, log = _loader_host(tmp_path)
    r = _load(tmp_path, fake, os.path.realpath(ROOT_FILE))
    assert r.returncode == 0, r.stdout + r.stderr
    calls = log.read_text().splitlines()
    assert "pfctl -E" in calls and f"pfctl -a com.apple/250.ea-resident -f {os.path.realpath(ROOT_FILE)}" in calls
    assert (tmp_path / "token").read_text().strip() == "1234567"
    # The next run finds its reference held and takes no other.
    (tmp_path / "refs").write_text("TOKENS:\nPID  Process Name  TOKEN  TIMESTAMP\n12  pfctl  1234567  0 days\n")
    log.write_text("")
    assert _load(tmp_path, fake, os.path.realpath(ROOT_FILE)).returncode == 0
    assert "pfctl -E" not in log.read_text().splitlines()
    # Another program's pfctl -d drops every reference: the run takes one again.
    (tmp_path / "refs").write_text("")
    assert _load(tmp_path, fake, os.path.realpath(ROOT_FILE)).returncode == 0
    assert "pfctl -E" in log.read_text().splitlines()
    # pf refuses the file: the fallback, and exit 1.
    (tmp_path / "refuse").write_text("")
    r = _load(tmp_path, fake, os.path.realpath(ROOT_FILE))
    assert r.returncode == 1 and "pf refused" in r.stdout
    assert f"user {UID}" in (tmp_path / "fallback.pf").read_text()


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
        assert f"block return out quick proto tcp from any to {{ self, 0.0.0.0/8," in fallback
        assert f"user {UID}" in fallback and "pass" not in fallback.replace("passes", "")
        for net, _ in NP.DENY4 + NP.DENY6:
            assert net in fallback
        assert f"-f {rules}" not in log.read_text()


def test_the_loader_does_nothing_without_the_resident(tmp_path):
    fake, log = _loader_host(tmp_path, resident=False)
    r = _load(tmp_path, fake, tmp_path / "missing.pf")
    assert r.returncode == 0 and "nothing to load" in r.stdout
    assert not log.exists()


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
        "pfctl": f'echo "pfctl $*" >> {log}; case "$*" in -E) echo "Token : 42" ;; esac; exit 0',
        "launchctl": f'echo "launchctl $*" >> {log}; exit 0',
        "plutil": "exit 0",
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
        f'  *" probe"*) echo "pass     expect refused  tcp 127.0.0.1:9 (loopback): no answer"; exit {probe_exit} ;;\n'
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
    for want in ("<key>RunAtLoad</key><true/>", "<key>StartInterval</key><integer>300</integer>",
                 "<string>/private/var/run/resolv.conf</string>", f"<string>{libexec}/ea-resident-netpolicy-load.sh</string>",
                 "<string>com.apple/250.ea-resident</string>"):
        assert want in plist, want
    assert "<key>UserName</key>" not in plist, "the loader runs as root"
    calls = log.read_text().splitlines()
    assert any(c.startswith("pfctl -n -a com.apple/250.ea-resident -f ") for c in calls), "checked before install"
    assert "pfctl -E" in calls and f"pfctl -a com.apple/250.ea-resident -f {etc}/resident-netpolicy.pf" in calls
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
    assert "pfctl -a com.apple/250.ea-resident -F all" in calls and "pfctl -X 42" in calls
    assert not etc.exists() and not list(libexec.iterdir()) and not list(launchd.iterdir())
    assert not (tmp_path / "run" / "ea-resident-netpolicy.token").exists()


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


# ── the audit and the doctor ─────────────────────────────────────────

WHO = audit.Who(2 ** 31 - 7, frozenset({2 ** 31 - 7}))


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
    state = {"shown": "\tstate = not running\n\tlast exit code = 0\n", "over": {}, "probed": 0}
    monkeypatch.setattr(NP, "PF_RULES_FILE", rules)
    monkeypatch.setattr(audit, "NETPOLICY_OWNER_UID", os.geteuid())
    monkeypatch.setattr(NP, "system_facts", lambda: facts)
    monkeypatch.setattr(NP, "sockets", lambda: {"tcp": [], "udp": []})
    import resident_io
    monkeypatch.setattr(resident_io, "_policy_allows", lambda argv: True)

    def probes(targets, prefix):
        state["probed"] += 1
        return _answers(targets, **state["over"])
    monkeypatch.setattr(NP, "run_probes", probes)
    ctx = audit.Ctx(ea_dir=base / "ea", private=base / "priv", owner_home=base, owner_logs=base / "logs",
                    live_tree=base / "no-live", lanes_tree=None, eabot_home=None, resident=WHO, repo=ROOT)

    def check():
        return audit.check_netpolicy(ctx, system="Darwin",
                                     job=("org.ea-system.ea-resident-netpolicy", plist, state["shown"]))
    yield check, state, rules, plist
    import shutil
    shutil.rmtree(base, ignore_errors=True)


def test_the_audit_passes_an_installed_policy_that_holds_and_names_what_pf_cannot_reach(mac_installed):
    check, state, rules, plist = mac_installed
    got = check()
    assert [r["status"] for r in got] == ["PASS", "PASS", "PASS"], got
    assert "loaded, its last run clean" in got[0]["detail"]
    assert "outside pf's reach on macOS: ICMP, and IPv6 link-local" in got[1]["detail"]


def test_the_audit_fails_a_job_that_is_gone_or_loaded_its_fallback(mac_installed):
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
    state["over"] = {"127.0.0.1": "ECONNREFUSED", "10.255.255.254": "timeout"}
    got = check()
    assert got[1]["status"] == "FAIL"
    assert "127.0.0.1:9 (loopback): ECONNREFUSED" in got[1]["detail"]


def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_mac_netpolicy", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_names_the_policy_on_a_mac(monkeypatch, tmp_path):
    doctor = _doctor()
    import pwd
    me = pwd.getpwuid(os.getuid())
    monkeypatch.setattr(doctor.pwd, "getpwnam", lambda name: me)
    rules, plist = tmp_path / "rules.pf", tmp_path / "job.plist"
    monkeypatch.setattr(NP, "PF_RULES_FILE", rules)
    job = ("org.ea-system.ea-resident-netpolicy", plist, "\tlast exit code = 0\n")
    doctor.RESULTS.clear()
    doctor.check_launchd_netpolicy(job)
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and row["detail"].startswith("not installed")
    rules.write_text("x")
    plist.write_text("x")
    doctor.RESULTS.clear()
    doctor.check_launchd_netpolicy(("org.ea-system.ea-resident-netpolicy", plist, "\tlast exit code = 1\n"))
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "the loader's last run exited 1" in row["detail"]
    if os.geteuid() != 0:
        assert "not root's alone" in row["detail"]
