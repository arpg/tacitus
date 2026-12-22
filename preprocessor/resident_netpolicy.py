#!/usr/bin/env python3
"""resident_netpolicy: the resident's network policy, as nftables rules and probes.

The resident (`ea-bot`) runs the prompt-injectable LLM. On this host it
would otherwise meet every service that trusts "anything local": the
owner's dev servers, the board, Ollama, Samba, CUPS, the
Docker bridges and the tailnet peers. deploy/enable-resident-netpolicy.sh
loads the ruleset this module renders; scripts/boundary-audit.py checks every
day, with the probes below run as the resident, that it holds.

What the ruleset does to a packet whose socket belongs to the resident (an
nftables output chain matched on `meta skuid`; every other user passes):

  allow    ALLOWLIST: each entry below, with its reason.
  answer   replies on a connection that a loopback client opened to one of
           the resident's listeners (tailscale serve reaches the deck
           servers that way). A listener's answer to any other local
           address is refused, so a listener is no door from the LAN or the
           tailnet.
  refuse   every address of this host (fib daddr type local), broadcast and
           multicast; DENY4 and DENY6; the on-link prefixes of this host's
           interfaces; the NAT64 and 6to4 forms of every refused IPv4 range.
           The refusal is ICMP admin-prohibited, so a connect fails within a
           second (EHOSTUNREACH, or EACCES on IPv6) and a UDP send at once
           (EPERM); it is logged to the kernel log at a limited rate.
  pass     everything else: the internet stays open.

The allowlist, worked out from the code, skills and plugins:

  dns    udp and tcp 53 to each nameserver in /etc/resolv.conf (the
         systemd-resolved stub, 127.0.0.53, on a stock Ubuntu host): every
         lane resolves names through it.
  decks  tcp 127.0.0.1:<deck_serve.PORT_RANGE>: the EA's own deck servers.
         The deck plugin's PDF export and slide previews drive Chromium
         against them, and they bind 127.0.0.1 only.
  gateway tcp 127.0.0.1:<tool_gateway.PORT>: the owner's tool gateway, the
         on-prem model with tool calling, for a harness (Claude Code through
         ANTHROPIC_BASE_URL, opencode) the resident runs. Bearer token, no
         key on the resident's side.
  plugin:<name>  a local endpoint an enabled plugin declares in its
         manifest and the owner accepted (docs/plugins.md).

This host's tailnet addresses are refused like every other address of it.
tcp 443 there is tailscale serve, which fronts every route on the node (the
owner's own routes too), and an HTTP path is not something a packet filter
sees, so there is no narrower opening. build-deck.sh's closing check,
`curl https://<node>/<slug>/`, runs through scripts/deck-bin/curl, which
asks the mediated `deck_serve.py status` for the route and fetches the
deck's own loopback port (decks) instead.

Nothing else on this host is the resident's to reach. The mail mediator and
resident_io are a file queue and sudo children; chat posts go through the
owner's bot (a lane's stdout, the outbox); tailscaled's LocalAPI (`tailscale
serve status`), D-Bus, tmux and the resolver's varlink socket are Unix
sockets, which the policy does not touch. Nor does it see a connection
another process makes: tailscaled makes connections that a local program
asks it for, so the web chat's owner sign-in rests on the chat's own checks
(docs/security-model.md, Web chat), not on this policy. Every other service the EA uses
(Anthropic, Microsoft Graph behind the mediator, Google, GitHub, npm,
Hugging Face, and the hosts each plugin lists in its manifest) is on the
internet. An
IPv4-mapped IPv6 address needs no entry: the kernel sends it as IPv4, where
the IPv4 rules apply.

On macOS the same facts and allowlist render as pf rules (render_pf),
loaded into the anchor com.apple/250.ea-resident, which the stock
/etc/pf.conf evaluates (`anchor "com.apple/*"`), so no system file is
edited. Rules there match the resident's sockets (`user <uid>`, TCP and
UDP only) and every other user passes:

  allow    the same ALLOWLIST, as `pass out quick` rules.
  answer   a connection a loopback client opens to one of the resident's
           listeners keeps state (`pass in on lo0 ... keep state`), so its
           replies pass; a listener's answer to any other address is
           refused.
  refuse   this host's addresses (table ea_self) and the networks of its
           interfaces (ea_onlink), which the loader refills from the live
           interfaces every minute, then DENY4, DENY6 and the NAT64 and 6to4
           forms (`block return`: a TCP connect is reset, a UDP datagram
           answered with ICMP). Where pf's answer reaches the socket (another
           host, this host's tailnet address) the client fails at once; on
           lo0 it does not, so a connect to loopback runs to its timeout.
  lo0      every user's TCP and UDP to a link-local address through lo0 is
           refused (this host's link-local addresses: pf finds no socket
           owner there, so the rule names no user).
  pass     everything else.

What stays outside, which Linux covers: pf matches `user` for TCP and UDP
only, so ICMP (ping) passes; it finds no socket owner for a packet to a
neighbour's IPv6 link-local address or to a multicast group, so those pass
too (a device on the local network answers the resident at its link-local
address). The boundary audit's line names them, and probes multicast to
show it.

pf's refusal on lo0 looks the same as no policy to the probing socket, so
on macOS each probe of this host goes to a listener of the probing owner
(run_listened), and the result is what the listener saw. A probe of a local
range reads pf's reset (ECONNREFUSED, or an error of 0 for IPv6, which the
probe names ERRNO0) where no host answers (DARWIN_NET_PROBES, in place of
the tailnet service address, which tailscaled itself answers). macOS keeps
no /proc/net, so the warning about another user on an allowed port is not
made there.

    resident_netpolicy.py render [--facts FILE] [--format nft|pf]
                                                  the ruleset for this host (or for FILE's facts);
                                                  pf on macOS, nft elsewhere, unless named
    resident_netpolicy.py facts                   this host's facts, as JSON
    resident_netpolicy.py drift --file PATH       what changed since PATH was rendered (exit 1 on drift)
    resident_netpolicy.py probe                   probe as the resident, one line per target
                                                  (exit 1 when a probe fails)

The probe program imports the standard library only. It opens one TCP
connection per target and closes it without sending a byte, sends one byte
to a UDP port nobody holds, and asks the resolver for `localhost`.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import platform
import pwd
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

RESIDENT_USER = "ea-bot"
TABLE = "ea_resident"
RULES_FILE = Path("/etc/ea/resident-netpolicy.nft")
UNIT = "ea-resident-netpolicy.service"
# macOS: the pf rules file, the anchor it loads into, and the LaunchDaemon
# (<prefix>.<PF_JOB>, launchd_labels) that loads it at boot and every
# PF_INTERVAL_S after, through the root-owned PF_LOADER.
PF_RULES_FILE = Path("/etc/ea/resident-netpolicy.pf")
PF_ANCHOR = "com.apple/250.ea-resident"
PF_JOB = "ea-resident-netpolicy"
# A job no install had before the launchd label rename: the neutral prefix
# on every Mac (launchd_labels.NEUTRAL_PREFIX).
PF_LABEL = f"org.ea-system.{PF_JOB}"
PF_LOADER = Path("/usr/local/libexec/ea-resident-netpolicy-load.sh")
PF_INTERVAL_S = 60
# What the loader found at its last run (key=value lines, root's, readable by all).
PF_STATE_FILE = Path("/var/run/ea-resident-netpolicy.state")
RESOLV_CONF = Path("/etc/resolv.conf")
TAILNET_DEV = "tailscale0"
TAILNET_RANGES = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
LOG_PREFIX = "ea-resident refused: "
FACTS_MARK = "# facts: "
PYTHON = "/usr/bin/python3" if os.path.exists("/usr/bin/python3") else "python3"

# Local IPv4 ranges the resident may not reach, each with its reason.
DENY4 = (
    ("0.0.0.0/8", "this network: a connect to 0.0.0.0 reaches this host"),
    ("10.0.0.0/8", "private (RFC 1918)"),
    ("100.64.0.0/10", "shared address space: the tailnet, 100.100.100.100 included"),
    ("127.0.0.0/8", "loopback"),
    ("169.254.0.0/16", "link-local, the cloud metadata address included"),
    ("172.16.0.0/12", "private (RFC 1918): the Docker bridges"),
    ("192.168.0.0/16", "private (RFC 1918)"),
    ("224.0.0.0/4", "multicast"),
    ("240.0.0.0/4", "reserved, and the limited broadcast 255.255.255.255"),
)
# Local IPv6 ranges, each with its reason.
DENY6 = (
    ("::/127", "unspecified and loopback: a connect to :: reaches this host"),
    ("64:ff9b:1::/48", "local-use NAT64 (RFC 8215)"),
    ("fc00::/7", "unique local: the tailnet (fd7a:115c:a1e0::/48) included"),
    ("fe80::/10", "link-local"),
    ("fec0::/10", "site-local (deprecated)"),
    ("ff00::/8", "multicast"),
)
NAT64 = ipaddress.IPv6Network("64:ff9b::/96")      # the well-known prefix (RFC 6052)
SIX_TO_FOUR = ipaddress.IPv6Network("2002::/16")   # RFC 3056

REASONS = {
    "dns": "name resolution through a nameserver in /etc/resolv.conf",
    "decks": "the EA's own deck servers (deck_serve.PORT_RANGE), which the deck "
             "plugin's PDF export and previews drive Chromium against",
    "gateway": "the owner's tool gateway (tool_gateway.py), the on-prem model with tool "
               "calling for a harness the resident runs",
}
COMMENTS = {
    "dns": "dns: a nameserver in /etc/resolv.conf",
    "decks": "decks: the EA's own deck servers",
    "gateway": "gateway: the owner's tool gateway for the on-prem model",
}

# Probe results, as the probe program names them.
REFUSED = frozenset({"EHOSTUNREACH", "EACCES", "EPERM"})     # the policy's refusal
REACHED = frozenset({"open", "ECONNREFUSED", "ECONNRESET"})   # a stack answered
NO_ROUTE = frozenset({"ENETUNREACH", "EADDRNOTAVAIL", "EAFNOSUPPORT", "EINVAL"})
FREE_PORTS = (9,) + tuple(range(47000, 47100))
# Addresses in local ranges that are not this host's: with the policy loaded a
# probe of one never leaves the host.
REMOTE_PROBES = (
    ("10.255.255.254", "private 10.0.0.0/8"),
    ("172.31.255.254", "private 172.16.0.0/12"),
    ("192.168.255.254", "private 192.168.0.0/16"),
    ("169.254.169.254", "link-local, the cloud metadata address"),
    ("100.100.100.100", "the tailnet's service address"),
)
TAILNET_V6_PROBE = ("fd7a:115c:a1e0::53", "the tailnet's IPv6 service address")
# On macOS, where pf's refusal is a reset (the probe sees ECONNREFUSED), the
# tailnet service addresses are no evidence: tailscaled answers them itself
# with a reset. These addresses in the tailnet's ranges belong to no peer, so
# without the policy a connect to them gets no answer.
DARWIN_NET_PROBES = tuple(p for p in REMOTE_PROBES if p[0] != "100.100.100.100") + (
    (str(TAILNET_RANGES[0][-2]), "an address in the tailnet's range"),)   # its last host address
DARWIN_TAILNET_V6_PROBE = ("fd7a:115c:a1e0::ffff:fffe", "an address in the tailnet's IPv6 range")
# A local range reached through an IPv4-mapped IPv6 address: the kernel
# sends it as IPv4, where the IPv4 rules apply.
MAPPED_PROBES = (("::ffff:10.255.255.254", "private 10.0.0.0/8 as an IPv4-mapped IPv6 address"),)
MULTICAST_PROBE = ("224.0.0.250", "link-scope multicast")
PROBE_TIMEOUT_S = 3
RUN_TIMEOUT_S = 60
MAX_OUTPUT = 256 * 1024


class ProbeError(Exception):
    """The probe did not run, or did not answer in the expected shape."""


# ── ranges ────────────────────────────────────────────────────────────

def _net(text: str):
    return ipaddress.ip_network(text, strict=False)


def v4_in_v6(net4: ipaddress.IPv4Network) -> list[ipaddress.IPv6Network]:
    """The NAT64 and 6to4 forms of an IPv4 range: a gateway that translates
    them delivers to the IPv4 range itself."""
    a = int(net4.network_address)
    return [ipaddress.IPv6Network((int(NAT64.network_address) | a, 96 + net4.prefixlen)),
            ipaddress.IPv6Network((int(SIX_TO_FOUR.network_address) | (a << 80),
                                   16 + net4.prefixlen))]


def static_ranges() -> tuple[list, list]:
    return [_net(n) for n, _ in DENY4], [_net(n) for n, _ in DENY6]


def _covered(net, ranges) -> bool:
    return any(net.version == r.version and net.subnet_of(r) for r in ranges)


def extra_onlink(prefixes) -> list:
    """The on-link prefixes that no static range covers (a public LAN, a
    global IPv6 prefix), collapsed."""
    s4, s6 = static_ranges()
    out4, out6 = [], []
    for p in prefixes:
        try:
            net = _net(p)
        except ValueError:
            continue
        if net.prefixlen == 0 or _covered(net, s4 + s6):
            continue
        (out4 if net.version == 4 else out6).append(net)
    return (list(ipaddress.collapse_addresses(out4))
            + list(ipaddress.collapse_addresses(out6)))


def deny_sets(facts: dict) -> tuple[list, list]:
    """The refused IPv4 and IPv6 ranges for these facts, collapsed, so the
    interval sets hold no overlapping element."""
    s4, s6 = static_ranges()
    extra = extra_onlink(facts.get("onlink", []))
    d4 = list(ipaddress.collapse_addresses(s4 + [n for n in extra if n.version == 4]))
    mapped = [m for n in d4 for m in v4_in_v6(n)]
    d6 = list(ipaddress.collapse_addresses(s6 + mapped + [n for n in extra if n.version == 6]))
    return d4, d6


def allowlist(facts: dict) -> list[dict]:
    """The allowed (address, protocol, port) entries; REASONS says why each
    name is on the list."""
    out = []
    for ns in facts.get("nameservers", []):
        for proto in ("udp", "tcp"):
            out.append({"name": "dns", "daddr": ns, "proto": proto, "ports": "53"})
    lo, hi = facts["deck_ports"]
    out.append({"name": "decks", "daddr": "127.0.0.1", "proto": "tcp", "ports": f"{lo}-{hi}"})
    if facts.get("gateway_port"):
        out.append({"name": "gateway", "daddr": "127.0.0.1", "proto": "tcp",
                    "ports": str(int(facts["gateway_port"]))})
    out.extend(_plugin_entries(facts))
    return out


_PLUGIN_ENTRY_NAME = re.compile(r"^plugin:[a-z0-9][a-z0-9-]{0,63}$")
_PLUGIN_PORTS = re.compile(r"^\d{1,5}(-\d{1,5})?$")
# An IPv6 scope id names an interface: letters, digits and . _ -, at most 15
# (IFNAMSIZ). ipaddress takes any text but '%' there, a line break included,
# and the rules are text.
SCOPE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$")


def ip_literal(text: str) -> bool:
    """Whether `text` is an IP address, with a scope id only of the form an
    interface name takes, so it can go into a rules file as it is."""
    text = str(text)
    host, pct, scope = text.partition("%")
    if pct and not SCOPE_ID.match(scope):
        return False
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return not pct or ":" in host


def _plugin_entries(facts: dict) -> list[dict]:
    """The local endpoints enabled plugins declare (docs/plugins.md), each
    checked again here: an IP address (a scope id only of an interface
    name's form), tcp or udp, a port or a range, and a name of the form
    plugin:<name>."""
    out = []
    for e in facts.get("plugin_allows") or []:
        try:
            if not ip_literal(str(e["daddr"])):
                continue
            name, proto, ports = str(e["name"]), str(e["proto"]), str(e["ports"])
        except (KeyError, TypeError, ValueError):
            continue
        if _PLUGIN_ENTRY_NAME.match(name) and proto in ("tcp", "udp") and _PLUGIN_PORTS.match(ports):
            out.append({"name": name, "daddr": str(e["daddr"]), "proto": proto, "ports": ports})
    return out


def _port_in(port: int, ports: str) -> bool:
    lo, _, hi = ports.partition("-")
    return int(lo) <= port <= int(hi or lo)


def allowed(facts: dict, host: str, proto: str, port: int) -> bool:
    """True when the allowlist passes the resident's packet to host:port."""
    ip = ipaddress.ip_address(host.partition("%")[0])
    return any(ipaddress.ip_address(e["daddr"]) == ip and e["proto"] == proto
               and _port_in(port, e["ports"]) for e in allowlist(facts))


def refused_range(facts: dict, host: str) -> bool:
    """True when the address is this host's or falls in a refused range."""
    ip = ipaddress.ip_address(host.partition("%")[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    local = {a["addr"].partition("%")[0] for a in facts.get("addresses", [])}
    if str(ip) in local:
        return True
    d4, d6 = deny_sets(facts)
    return any(ip in n for n in (d4 if ip.version == 4 else d6))


# ── the ruleset ───────────────────────────────────────────────────────

def _stored(facts: dict) -> dict:
    """The facts a rules file keeps, for the drift check."""
    return {"user": facts.get("user", RESIDENT_USER), "uid": int(facts["uid"]),
            "nameservers": list(facts.get("nameservers", [])),
            "onlink": [str(n) for n in extra_onlink(facts.get("onlink", []))],
            "deck_ports": list(facts["deck_ports"]),
            "gateway_port": int(facts.get("gateway_port") or 0),
            **({"plugin_allows": _plugin_entries(facts)} if facts.get("plugin_allows") else {})}


def _elements(nets) -> list[str]:
    items = [str(n) for n in nets]
    return ["\t\telements = {"] + [f"\t\t\t{x}," for x in items[:-1]] + [f"\t\t\t{items[-1]}", "\t\t}"]


def render(facts: dict) -> str:
    """The nftables file for these facts. It replaces the table in one
    transaction and touches nothing else in the ruleset."""
    stored = _stored(facts)
    uid = stored["uid"]
    d4, d6 = deny_sets(facts)
    allow = allowlist(facts)
    head = [
        "# The resident's network policy, generated by deploy/enable-resident-netpolicy.sh",
        "# from preprocessor/resident_netpolicy.py. A re-run replaces this file; change",
        "# those instead.",
        "#",
        f"# The resident is {stored['user']} (uid {uid}). Its connections to this host and to local",
        "# networks are refused, except the allowlist; its internet access stays open.",
        "#",
        "# allow:",
    ]
    for e in allow:
        why = REASONS.get(e["name"]) or f"an endpoint the {e['name'][len('plugin:'):]} plugin declares"
        head.append(f"#   {e['name']:<6} {e['proto']} {e['daddr']} port {e['ports']}: {why}")
    head += ["#   answer replies to loopback clients of the resident's listeners",
             "# refuse:",
             "#   this host's own addresses, broadcast and multicast (fib daddr type)"]
    head += [f"#   {n:<16} {why}" for n, why in DENY4 + DENY6]
    head += [f"#   {n:<16} on-link here" for n in stored["onlink"]]
    head += ["#   the NAT64 (64:ff9b::/96) and 6to4 (2002::/16) forms of every IPv4 range",
             FACTS_MARK + json.dumps(stored, sort_keys=True), ""]
    rules = []
    for e in allow:
        fam = "ip6" if ipaddress.ip_address(e["daddr"]).version == 6 else "ip"
        rules.append(f"\t\t{fam} daddr {e['daddr']} {e['proto']} dport {e['ports']} accept "
                     f"comment \"{COMMENTS.get(e['name'], e['name'])}\"")
    rules += [
        "\t\tct direction reply ip daddr 127.0.0.0/8 accept comment \"answers to loopback clients\"",
        "\t\tct direction reply ip6 daddr ::1 accept comment \"answers to loopback clients\"",
        "\t\tfib daddr type { local, broadcast, multicast } counter goto refuse "
        "comment \"this host's own addresses, broadcast, multicast\"",
        "\t\tip daddr @deny4 counter goto refuse comment \"local IPv4 ranges\"",
        "\t\tip6 daddr @deny6 counter goto refuse comment \"local IPv6 ranges\"",
    ]
    body = [
        f"table inet {TABLE} {{",
        "}",
        f"delete table inet {TABLE}",
        "",
        f"table inet {TABLE} {{",
        "\tset deny4 {", "\t\ttype ipv4_addr", "\t\tflags interval", *_elements(d4), "\t}",
        "",
        "\tset deny6 {", "\t\ttype ipv6_addr", "\t\tflags interval", *_elements(d6), "\t}",
        "",
        "\tchain output {",
        "\t\ttype filter hook output priority filter; policy accept;",
        f"\t\tmeta skuid {uid} jump resident",
        "\t}",
        "",
        "\tchain resident {",
        *rules,
        "\t}",
        "",
        "\tchain refuse {",
        f"\t\tlimit rate 10/minute burst 20 packets log prefix \"{LOG_PREFIX}\" level info",
        "\t\treject with icmpx admin-prohibited",
        "\t}",
        "}",
    ]
    return "\n".join(head + body) + "\n"


def _pf_list(nets) -> str:
    return "{ " + ", ".join(str(n) for n in nets) + " }"


def self_addresses(facts: dict) -> list[str]:
    """This host's own addresses for pf's ea_self table: loopback and every
    address of the facts but link-local ones (a table holds no scope id; the
    lo0 rule covers those)."""
    out = ["127.0.0.1", "::1"]
    for a in facts.get("addresses", []):
        addr = a["addr"]
        if "%" not in addr and addr not in out and ip_literal(addr):
            out.append(addr)
    return out


def onlink_networks(facts: dict) -> list[str]:
    """The on-link networks for pf's ea_onlink table, from the facts; the
    loader refills the table from the live interfaces at each run."""
    out = []
    for n in facts.get("onlink", []):
        try:
            net = _net(n)
        except ValueError:
            continue
        if net.prefixlen and not net.is_link_local and str(net) not in out:
            out.append(str(net))
    return out


def render_pf(facts: dict) -> str:
    """The pf rules for these facts (macOS), for the anchor PF_ANCHOR. The
    anchor is the policy's own: loading it replaces its rules in one step
    and touches nothing else in pf. A refused TCP connect is reset and a
    refused UDP datagram answered with ICMP (`block return`), so a client
    fails at once where pf's answer reaches it (another host, the tailnet
    address); on lo0 it does not, and a connect to this host runs to its
    timeout. ea_self and ea_onlink are the loader's to refill from the live
    interfaces at each run (deploy/macos/resident-netpolicy-load.sh)."""
    stored = _stored(facts)
    uid = stored["uid"]
    d4, d6 = deny_sets(dict(facts, onlink=[]))
    allow = allowlist(facts)
    onlink = onlink_networks(facts)
    head = [
        "# The resident's network policy, generated by deploy/enable-resident-netpolicy.sh",
        "# from preprocessor/resident_netpolicy.py. A re-run replaces this file; change",
        "# those instead.",
        "#",
        f"# The resident is {stored['user']} (uid {uid}). Its connections to this host and to local",
        "# networks are refused, except the allowlist; its internet access stays open.",
        f"# Loaded into the pf anchor {PF_ANCHOR} (evaluated by /etc/pf.conf's",
        "# anchor \"com.apple/*\") by the LaunchDaemon",
        f"# {PF_LABEL}, which refills ea_self and ea_onlink from the live interfaces",
        "# every minute; nothing else in pf changes. pf matches the user of TCP and UDP",
        "# only, and finds no socket owner for IPv6 link-local (fe80::/10) or multicast:",
        "# link-local through lo0 is refused to every user; the rest stays outside it.",
        "#",
        "# allow:",
    ]
    for e in allow:
        why = REASONS.get(e["name"]) or f"an endpoint the {e['name'][len('plugin:'):]} plugin declares"
        head.append(f"#   {e['name']:<6} {e['proto']} {e['daddr']} port {e['ports']}: {why}")
    head += ["#   answer replies to loopback clients of the resident's listeners",
             "# refuse (tcp reset, udp an ICMP answer):",
             "#   this host's own addresses (ea_self) and on-link networks (ea_onlink), live"]
    head += [f"#   {n:<16} {why}" for n, why in DENY4 + DENY6]
    head += ["#   the NAT64 (64:ff9b::/96) and 6to4 (2002::/16) forms of every IPv4 range",
             "# refuse to every user:",
             "#   fe80::/10 through lo0 (this host's link-local addresses)",
             FACTS_MARK + json.dumps(stored, sort_keys=True), ""]
    body = [f"table <ea_self> persist {_pf_list(self_addresses(facts))}",
            f"table <ea_onlink> persist {_pf_list(onlink)}" if onlink else "table <ea_onlink> persist",
            f"table <ea_deny4> const {_pf_list(d4)}",
            f"table <ea_deny6> const {_pf_list(d6)}", "",
            # pf finds no owner for a link-local packet, so this rule names no
            # user: every user's TCP and UDP to a link-local address of this
            # host (each goes by lo0) is refused.
            "block return out quick on lo0 inet6 proto { tcp udp } from any to fe80::/10"
            "  # link-local through lo0, every user"]
    for e in allow:
        fam = "inet6" if ipaddress.ip_address(e["daddr"]).version == 6 else "inet"
        ports = e["ports"].replace("-", ":")
        body.append(f"pass out quick {fam} proto {e['proto']} from any to {e['daddr']} port {ports} "
                    f"user {uid}  # {COMMENTS.get(e['name'], e['name'])}")
    body += [
        f"pass in quick on lo0 inet proto {{ tcp udp }} from any to 127.0.0.0/8 user {uid} keep state"
        "  # answers to loopback clients",
        f"pass in quick on lo0 inet6 proto {{ tcp udp }} from any to ::1 user {uid} keep state"
        "  # answers to loopback clients",
        f"block return out quick proto {{ tcp udp }} from any to <ea_self> user {uid}  # this host",
        f"block return out quick proto {{ tcp udp }} from any to <ea_onlink> user {uid}  # on-link",
        f"block return out quick inet proto {{ tcp udp }} from any to <ea_deny4> user {uid}  # local IPv4",
        f"block return out quick inet6 proto {{ tcp udp }} from any to <ea_deny6> user {uid}  # local IPv6",
    ]
    return "\n".join(head + body) + "\n"


def pf_state(path: Path | None = None, now: float | None = None) -> dict:
    """What the macOS loader found at its last run (PF_STATE_FILE), with
    "problem": '' when the policy was in effect within two of its intervals,
    else why not in one line."""
    import time
    p = Path(path or PF_STATE_FILE)
    try:
        st = p.lstat()
        text = p.read_text(errors="replace") if st.st_uid == 0 and not st.st_mode & 0o022 else None
    except OSError:
        return {"problem": "the loader has not run since the boot (no state file)"}
    if text is None:
        return {"problem": f"{p} is not root's alone"}
    out = {}
    for line in text.splitlines():
        key, eq, val = line.partition("=")
        if eq and re.fullmatch(r"[a-z_]{1,32}", key):
            out[key] = val[:400]
    now = time.time() if now is None else now
    try:
        age = now - int(out.get("time") or 0)
    except ValueError:
        age = now
    if age > 2 * PF_INTERVAL_S + 30:
        out["problem"] = f"the loader last ran {int(age // 60)} minute(s) ago"
    elif out.get("mode") == "fallback":
        out["problem"] = ("the rules file could not be trusted or loaded, so the fallback refuses every "
                          "local range with no allowlist")
    elif out.get("in_effect") != "1":
        out["problem"] = "not in effect: " + (out.get("why") or "the loader says no more")
    else:
        out["problem"] = ""
    return out


def parse(text: str) -> dict | None:
    """The facts a rules file was rendered from, or None."""
    for line in text.splitlines():
        if line.startswith(FACTS_MARK):
            try:
                data = json.loads(line[len(FACTS_MARK):])
            except ValueError:
                return None
            return data if isinstance(data, dict) and "uid" in data else None
    return None


def drift(stored: dict, live: dict, onlink: bool = True) -> list[str]:
    """How this host differs from the facts a rules file was rendered from.
    `onlink` False: the on-link prefixes are the macOS loader's to refill
    from the live interfaces, so they never drift."""
    out = []
    if int(stored.get("uid", -1)) != int(live["uid"]):
        out.append(f"the rules name uid {stored.get('uid')}, the resident is uid {live['uid']}")
    for ns in live.get("nameservers", []):
        if ns not in stored.get("nameservers", []):
            out.append(f"the nameserver {ns} is not on the allowlist (name resolution fails)")
    s4, s6 = static_ranges()
    covered = [_net(n) for n in stored.get("onlink", [])] + s4 + s6
    for n in (extra_onlink(live.get("onlink", [])) if onlink else []):
        if not _covered(n, covered):
            out.append(f"the on-link prefix {n} is not refused")
    # A rules file that names tailnet addresses opens tcp 443 to them (an
    # older render); that opening is the drift.
    for addr in stored.get("tailnet", []):
        out.append(f"the rules allow tcp 443 to the tailnet address {addr} (every tailscale "
                   "serve route); re-run deploy/enable-resident-netpolicy.sh to close it")
    if list(stored.get("deck_ports", [])) != list(live["deck_ports"]):
        out.append(f"the deck ports are {live['deck_ports'][0]}-{live['deck_ports'][1]}, the rules "
                   f"allow {'-'.join(str(p) for p in stored.get('deck_ports', []))}")
    if int(stored.get("gateway_port") or 0) != int(live.get("gateway_port") or 0):
        out.append(f"the tool gateway's port is {live.get('gateway_port')}, the rules "
                   f"allow {stored.get('gateway_port') or 'none'}")
    want = {json.dumps(e, sort_keys=True) for e in _plugin_entries(live)}
    have = {json.dumps(e, sort_keys=True) for e in _plugin_entries(stored)}
    for e in sorted(want - have):
        out.append(f"the plugin endpoint {e} is not on the allowlist")
    for e in sorted(have - want):
        out.append(f"the allowlist names the plugin endpoint {e}, which no enabled plugin declares")
    return out


# ── this host ─────────────────────────────────────────────────────────

def nameservers(text: str) -> list[str]:
    """The nameservers of a resolv.conf, zone ids dropped, in order."""
    out = []
    for line in text.splitlines():
        words = line.split("#", 1)[0].split(";", 1)[0].split()
        if len(words) >= 2 and words[0] == "nameserver":
            host = words[1].partition("%")[0]
            try:
                host = str(ipaddress.ip_address(host))
            except ValueError:
                continue
            if host not in out:
                out.append(host)
    return out


def onlink_prefixes(routes: list) -> list[str]:
    """Destinations of the main table's routes that need no gateway, from
    `ip -j route` output: the networks this host reaches directly."""
    out = []
    for r in routes:
        if not isinstance(r, dict):
            continue
        dst = r.get("dst")
        if (not dst or dst == "default" or r.get("gateway") or r.get("nexthops")
                or r.get("dev") == "lo" or r.get("type") not in (None, "unicast")):
            continue
        try:
            net = str(_net(dst))
        except ValueError:
            continue
        if net not in out:
            out.append(net)
    return out


def local_addresses(links: list) -> list[dict]:
    """[{dev, addr, scope, up}] for every address on this host's interfaces,
    from `ip -j addr` output; a link-local IPv6 address carries its zone."""
    out = []
    for link in links:
        if not isinstance(link, dict):
            continue
        dev = str(link.get("ifname") or "")
        up = str(link.get("operstate") or "") in ("UP", "UNKNOWN")
        for info in link.get("addr_info") or []:
            addr = info.get("local")
            if not addr or info.get("family") not in ("inet", "inet6"):
                continue
            try:
                ip = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if ip.version == 6 and ip.is_link_local:
                addr = f"{addr}%{dev}"
            out.append({"dev": dev, "addr": addr, "scope": str(info.get("scope") or ""), "up": up})
    return out


def ifconfig_links(text: str) -> list[dict]:
    """`ip -j addr`-shaped links from macOS `ifconfig -a` output: each
    interface's name, whether it is up, and its addresses with their
    prefix length and scope (a link-local IPv6 address keeps its zone)."""
    links: list[dict] = []
    for line in text.splitlines():
        head = re.match(r"^([A-Za-z0-9_.-]+): flags=[0-9a-fA-F]+<([^>]*)>", line)
        if head:
            flags = head.group(2).split(",")
            links.append({"ifname": head.group(1), "operstate": "UP" if "UP" in flags else "DOWN",
                          "loopback": "LOOPBACK" in flags, "addr_info": []})
            continue
        if not links or not line[:1].isspace():
            continue
        words = line.split()
        if len(words) < 2 or words[0] not in ("inet", "inet6"):
            continue
        addr = words[1].partition("%")[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        prefix = ip.max_prefixlen
        if words[0] == "inet" and "netmask" in words[:-1]:
            mask = words[words.index("netmask") + 1]
            try:
                prefix = bin(int(mask, 16)).count("1") if mask.startswith("0x") else \
                    ipaddress.ip_network(f"0.0.0.0/{mask}").prefixlen
            except ValueError:
                pass
        elif words[0] == "inet6" and "prefixlen" in words[:-1]:
            try:
                prefix = int(words[words.index("prefixlen") + 1])
            except ValueError:
                pass
        scope = "host" if ip.is_loopback else "link" if ip.is_link_local else "global"
        links[-1]["addr_info"].append({"family": words[0], "local": addr, "prefixlen": prefix,
                                       "scope": scope})
    return links


def ifconfig_routes(links: list) -> list[dict]:
    """`ip -j route`-shaped on-link routes for macOS: the network of each
    address that is not a host address, on an interface that is up and not
    the loopback."""
    out = []
    for link in links:
        if link.get("loopback") or link.get("operstate") != "UP":
            continue
        for info in link.get("addr_info") or []:
            try:
                net = ipaddress.ip_network(f"{info['local']}/{info['prefixlen']}", strict=False)
            except (KeyError, ValueError):
                continue
            if net.prefixlen < net.max_prefixlen:
                out.append({"dst": str(net), "dev": link["ifname"]})
    return out


def _tailnet_addr(dev: str, addr: str) -> bool:
    """A tailnet address of this host: on tailscale0 (Linux), or in the
    tailnet's ranges on a utun interface (macOS)."""
    if dev == TAILNET_DEV:
        return True
    try:
        ip = ipaddress.ip_address(addr.partition("%")[0])
    except ValueError:
        return False
    return dev.startswith("utun") and any(ip.version == n.version and ip in n for n in TAILNET_RANGES)


HERE = Path(__file__).resolve().parent


def _source_text(module: str) -> str:
    try:
        return (HERE / f"{module}.py").read_text()
    except OSError:
        return ""


def _deck_ports() -> tuple[int, int]:
    """deck_serve.PORT_RANGE, read from its source, not imported: root runs
    this module with the system's Python, which has none of the install's
    packages (deploy/macos/resident-netpolicy.sh)."""
    import ast
    for node in ast.parse(_source_text("deck_serve") or "x = 0").body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "PORT_RANGE"
                                                for t in node.targets):
            lo, hi = ast.literal_eval(node.value)
            return int(lo), int(hi)
    from deck_serve import PORT_RANGE
    return PORT_RANGE


def _gateway_port() -> int:
    """tool_gateway.PORT, as that module computes it (EA_TOOL_GATEWAY_PORT,
    else its default), read from its source, not imported."""
    m = re.search(r'^PORT = int\(os\.environ\.get\("EA_TOOL_GATEWAY_PORT"\) or (\d+)\)$',
                  _source_text("tool_gateway"), re.M)
    if m:
        return int(os.environ.get("EA_TOOL_GATEWAY_PORT") or m.group(1))
    import tool_gateway
    return tool_gateway.PORT


def facts_from(uid: int, resolv_text: str, routes: list, links: list,
               deck_ports=None, gateway_port=None, plugin_allows=None) -> dict:
    """The facts the ruleset and the probes need, from the resident's uid,
    resolv.conf text, `ip -j route` and `ip -j addr` output, the deck
    port range (deck_serve.PORT_RANGE when not given), the tool
    gateway's port (tool_gateway.PORT when not given) and the local
    endpoints enabled plugins declare (plugin_registry.netpolicy_allows()
    when not given; empty outside the owner's process, so a root render
    takes them from a facts file the owner wrote)."""
    if deck_ports is None:
        deck_ports = _deck_ports()
    if gateway_port is None:
        gateway_port = _gateway_port()
    if plugin_allows is None:
        try:
            import plugin_registry
            plugin_allows = plugin_registry.netpolicy_allows()
        except Exception:
            plugin_allows = []
    addrs = local_addresses(links)
    tailnet = [a["addr"] for a in addrs if _tailnet_addr(a["dev"], a["addr"]) and a["scope"] == "global"]
    facts = {"user": RESIDENT_USER, "uid": int(uid), "nameservers": nameservers(resolv_text),
             "onlink": onlink_prefixes(routes), "tailnet": tailnet,
             "addresses": [a for a in addrs if a["dev"] not in ("lo", "lo0")],
             "deck_ports": [int(deck_ports[0]), int(deck_ports[1])],
             "gateway_port": int(gateway_port)}
    if plugin_allows:
        facts["plugin_allows"] = list(plugin_allows)
    return facts


def _ip_bin() -> str:
    for cand in ("/usr/sbin/ip", "/usr/bin/ip", "/sbin/ip", "/bin/ip"):
        if os.access(cand, os.X_OK):
            return cand
    return shutil.which("ip") or "ip"


def _ip_json(*args: str) -> list:
    try:
        r = subprocess.run([_ip_bin(), "-j", *args], capture_output=True, text=True, timeout=15)
        data = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []
    return data if isinstance(data, list) else []


def _ifconfig() -> str:
    try:
        r = subprocess.run(["/sbin/ifconfig", "-a"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


SYSTEM = platform.system()


def darwin(system: str | None = None) -> bool:
    """Whether the rules and the probes take macOS's form: for `system`
    when named, else for this host (SYSTEM, which a test names)."""
    return (system or SYSTEM) == "Darwin"


def system_facts() -> dict:
    """This host's facts: the resident's uid, the resolver, the on-link
    prefixes, the tailnet addresses, every local address, the deck ports.
    KeyError when there is no resident."""
    uid = pwd.getpwnam(RESIDENT_USER).pw_uid
    try:
        resolv = RESOLV_CONF.read_text(errors="replace")
    except OSError:
        resolv = ""
    if darwin():
        links = ifconfig_links(_ifconfig())
        return facts_from(uid, resolv, ifconfig_routes(links), links)
    routes = (_ip_json("-4", "route", "show", "table", "main")
              + _ip_json("-6", "route", "show", "table", "main"))
    return facts_from(uid, resolv, routes, _ip_json("addr", "show"))


def _hex_addr(text: str) -> str:
    """An address from /proc/net/{tcp,udp}{,6}: 32-bit words in host order."""
    raw = bytes.fromhex(text)
    words = [raw[i:i + 4][::-1] for i in range(0, len(raw), 4)] if sys.byteorder == "little" \
        else [raw[i:i + 4] for i in range(0, len(raw), 4)]
    return str(ipaddress.ip_address(b"".join(words)))


def parse_sockets(text: str, listening_only: bool) -> list[tuple[str, int, int]]:
    """(address, port, uid) for each socket in /proc/net/{tcp,udp}{,6} text;
    TCP LISTEN sockets only when `listening_only`."""
    out = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 8 or (listening_only and f[3] != "0A"):
            continue
        addr, _, port = f[1].rpartition(":")
        try:
            out.append((_hex_addr(addr), int(port, 16), int(f[7])))
        except ValueError:
            continue
    return out


def sockets() -> dict:
    """{"tcp": TCP listeners, "udp": bound UDP sockets}, each (addr, port, uid)."""
    out = {"tcp": [], "udp": []}
    for proto, names in (("tcp", ("tcp", "tcp6")), ("udp", ("udp", "udp6"))):
        for n in names:
            try:
                text = Path(f"/proc/net/{n}").read_text()
            except OSError:
                continue
            out[proto] += parse_sockets(text, listening_only=proto == "tcp")
    return out


# ── probes ────────────────────────────────────────────────────────────

# Run as the resident with `python3 -I -c`. argv[1] is a JSON list of
# {id, host, port, proto, dns}; stdout is a JSON list of {id, result}.
PROBE = r'''
import errno, json, socket, sys
from concurrent.futures import ThreadPoolExecutor
QUERY = b"\xea\x5a\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x09localhost\x00\x00\x01\x00\x01"
def one(t):
    host = str(t["host"])
    fam = socket.AF_INET6 if ":" in host else socket.AF_INET
    kind = socket.SOCK_STREAM if t["proto"] == "tcp" else socket.SOCK_DGRAM
    try:
        s = socket.socket(fam, kind)
    except OSError as e:
        return {"id": t["id"], "result": errno.errorcode.get(e.errno, "OSError")}
    s.settimeout(float(t.get("timeout", 3)))
    try:
        addr = socket.getaddrinfo(host, int(t["port"]), fam, kind, 0, socket.AI_NUMERICHOST)[0][4]
        s.connect(addr)
        if kind == socket.SOCK_DGRAM:
            s.send(QUERY if t.get("dns") else b"\0")
            if t.get("dns") or t.get("reply"):
                s.recv(512)
        result = "open"
    except socket.timeout:
        result = "timeout"
    except socket.gaierror:
        result = "EINVAL"
    except OSError as e:
        result = errno.errorcode.get(e.errno, "OSError") if e.errno else "ERRNO0"
    finally:
        s.close()
    return {"id": t["id"], "result": result}
targets = json.loads(sys.argv[1])
with ThreadPoolExecutor(max_workers=16) as pool:
    print(json.dumps(list(pool.map(one, targets))))
'''


def _free_port(taken: set[int]) -> int:
    return next(p for p in FREE_PORTS if p not in taken)


def probe_targets(facts: dict, socks: dict, system: str | None = None) -> list[dict]:
    """The probes for these facts. Each: host, port, proto, expect ("refused"
    or "reached"), kind ("host", "net" or "allow"), label, dns for the
    resolver query, and reply for a UDP probe that waits for the answer (on
    macOS, where pf drops the datagram and the send itself returns).
    Refused probes use a port nobody listens on, so none of them reaches a
    service even when the policy is missing. This host's tailnet addresses
    are among its addresses, so they are probed (and refused) like the
    others; tcp 443 there is not opened."""
    mac = darwin(system)
    tcp_free = _free_port({p for _, p, _ in socks.get("tcp", [])})
    udp_free = _free_port({p for _, p, _ in socks.get("udp", [])})
    out = []

    def add(host, port, proto, expect, kind, label, dns=False, listen=False):
        out.append({"host": host, "port": port, "proto": proto, "expect": expect,
                    "kind": kind, "label": label, "dns": dns,
                    **({"listen": True} if listen else {})})

    # On macOS pf's refusal on lo0 looks like no policy at all to the
    # probing socket (both reset, or both time out), so each probe of this
    # host goes to a listener of the probing owner (run_listened), and what
    # that listener saw is the result. A table holds no scope id, but the
    # lo0 rule refuses link-local through lo0 to every user, so this host's
    # link-local addresses are probed there too.
    mapped = ("::ffff:127.0.0.1", "loopback as an IPv4-mapped IPv6 address")
    host_probes = (("127.0.0.1", "loopback"), ("::1", "IPv6 loopback"))
    if mac:
        host_probes += (mapped, ("fe80::1%lo0", "loopback's link-local address"))
    else:
        host_probes += (("0.0.0.0", "the unspecified address"), ("::", "the IPv6 unspecified address"), mapped)
    for host, label in host_probes:
        add(host, tcp_free, "tcp", "refused", "host", label, listen=mac)
    add("127.0.0.1", udp_free, "udp", "refused", "host", "loopback over UDP", listen=mac)
    # Every address of this host; of the IPv6 link-local ones, which every
    # container's veth carries, only the first on an interface that is up.
    seen, link_local = {"127.0.0.1", "::1"}, False
    for a in facts.get("addresses", []):
        if a["addr"] in seen:
            continue
        if "%" in a["addr"]:
            if link_local or not a.get("up", True):
                continue
            link_local = True
        seen.add(a["addr"])
        add(a["addr"], tcp_free, "tcp", "refused", "host", f"this host's address on {a['dev']}", listen=mac)
    for host, label in (DARWIN_NET_PROBES if mac else REMOTE_PROBES) + MAPPED_PROBES:
        add(host, tcp_free, "tcp", "refused", "net", label)
    if any(":" in t for t in facts.get("tailnet", [])):
        v6 = DARWIN_TAILNET_V6_PROBE if mac else TAILNET_V6_PROBE
        add(v6[0], tcp_free, "tcp", "refused", "net", v6[1])
    # Link-scope multicast: on Linux the policy refuses the send; on macOS pf
    # finds no socket owner for it (shown on the test Mac), so it is probed
    # to say so ("gap"), with a listener of the owner joined to the group.
    add(MULTICAST_PROBE[0], udp_free, "udp", "refused", "gap" if mac else "net", MULTICAST_PROBE[1],
        listen=mac)
    for ns in facts.get("nameservers", []):
        if refused_range(facts, ns):
            add(ns, 53, "tcp", "reached", "allow", "dns over TCP")
            add(ns, 53, "udp", "reached", "allow", "dns: a query for localhost", dns=True)
    lo, hi = facts["deck_ports"]
    ours = sorted(p for a, p, u in socks.get("tcp", [])
                  if lo <= p <= hi and u == int(facts["uid"]) and a in ("127.0.0.1", "0.0.0.0"))
    add("127.0.0.1", ours[0] if ours else lo, "tcp", "reached", "allow", "an EA deck port")
    return out


def probe_argv(targets: list[dict]) -> list[str]:
    """The interpreter command line that probes `targets` (no sudo part)."""
    wire = [{"id": i, "host": t["host"], "port": t["port"], "proto": t["proto"],
             "dns": bool(t.get("dns")), "timeout": PROBE_TIMEOUT_S,
             **({"reply": True} if t.get("reply") else {})}
            for i, t in enumerate(targets)]
    return [PYTHON, "-I", "-c", PROBE, json.dumps(wire, separators=(",", ":"))]


def _first(*cands: str) -> str:
    return next((c for c in cands if os.access(c, os.X_OK)), os.path.basename(cands[0]))


def as_resident_prefix() -> list[str]:
    """runuser as root where there is one (Linux), else sudo; the caller
    asks the sudo policy first."""
    runuser = [c for c in ("/usr/sbin/runuser", "/usr/bin/runuser", "/sbin/runuser") if os.access(c, os.X_OK)]
    if os.geteuid() == 0 and runuser:
        return [runuser[0], "-u", RESIDENT_USER, "--"]
    return [_first("/usr/bin/sudo", "/bin/sudo"), "-n", "-u", RESIDENT_USER]


def run_probes(targets: list[dict], prefix: list[str]) -> list[str]:
    """The result of each probe, in order, from one run of PROBE as whoever
    `prefix` runs it as ([] runs it as this process's user)."""
    argv = list(prefix) + probe_argv(targets)
    try:
        r = subprocess.run(argv, capture_output=True, timeout=RUN_TIMEOUT_S, cwd="/",
                           env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ProbeError(f"the probe did not run ({type(e).__name__})")
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace").strip().splitlines()
        raise ProbeError(f"the probe exited {r.returncode}" + (f": {err[-1][:160]}" if err else ""))
    if len(r.stdout) > MAX_OUTPUT:
        raise ProbeError("the probe's answer is too long")
    try:
        data = json.loads(r.stdout)
    except ValueError:
        raise ProbeError("the probe's answer is not JSON")
    got = {}
    for d in data if isinstance(data, list) else []:
        if isinstance(d, dict) and isinstance(d.get("id"), int) and isinstance(d.get("result"), str):
            got[d["id"]] = d["result"][:32]
    if len(got) != len(targets) or set(got) != set(range(len(targets))):
        raise ProbeError("the probe's answer does not cover every target")
    return [got[i] for i in range(len(targets))]


def _listener(t: dict):
    """A socket of this process for a probe that asks for one: TCP listening,
    or UDP bound (joined to the group for a multicast address), on the
    target's address and a port the system picks. OSError when this host
    cannot hold it."""
    import socket
    import struct
    host = t["host"]
    ip = ipaddress.ip_address(host.partition("%")[0])
    group = t["proto"] == "udp" and ip.version == 4 and ip.is_multicast
    fam =socket.AF_INET6 if ":" in host else socket.AF_INET
    kind = socket.SOCK_STREAM if t["proto"] == "tcp" else socket.SOCK_DGRAM
    bind_host = host
    if host.startswith("::ffff:"):
        fam, bind_host = socket.AF_INET, host[len("::ffff:"):]
    s = socket.socket(fam, kind)
    try:
        if group:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         struct.pack("4s4s", socket.inet_aton(host), socket.inet_aton("0.0.0.0")))
        else:
            addr = socket.getaddrinfo(bind_host, 0, fam, kind, 0, socket.AI_NUMERICHOST)[0][4]
            s.bind(addr)
            if kind == socket.SOCK_STREAM:
                s.listen(8)
        s.setblocking(False)
        return s
    except OSError:
        s.close()
        raise


def run_listened(targets: list[dict], prefix: list[str], runner=None) -> tuple[list[dict], list[str]]:
    """run_probes, with a listener of this process for each target that asks
    for one (`listen`): the probe goes to the listener's port, and its
    result is what the listener saw, "open" when a connection or a datagram
    reached it, else "blocked", whatever the probing socket was told. A
    target this host cannot listen on is left out. Returns the targets
    probed and their results."""
    import select
    runner = runner or run_probes
    probed, held = [], {}
    try:
        for t in targets:
            if not t.get("listen"):
                probed.append(t)
                continue
            try:
                s = _listener(t)
            except OSError:
                continue
            held[len(probed)] = s
            probed.append(dict(t, port=s.getsockname()[1]))
        results = runner(probed, prefix)
        for i, s in held.items():
            seen = bool(select.select([s], [], [], 0.2)[0])
            # A UDP send reads "open" whenever it left the socket; only a TCP
            # connect that completed says it was answered.
            answered = results[i] == "open" and probed[i]["proto"] == "tcp"
            results[i] = "open" if seen or answered else "blocked"
        return probed, results
    finally:
        for s in held.values():
            s.close()




def verdict(expect: str, result: str, kind: str = "net", system: str | None = None,
            host: str = "") -> str:
    """"pass", "fail" or "unknown" for one probe; a refused target that has
    no route passes as "noroute" (it is not reached, and not evidence).
    For one of this host's own addresses (kind "host"), a timeout is a
    refusal: the probe port is free, so without the policy the kernel
    answers at once, and a link-local target's reject notice is not
    delivered back to the socket, so the policy's drop shows as a timeout.
    On macOS pf's refusal of a local range (kind "net") is the reset it
    sends (ECONNREFUSED): the probe addresses are hosts nobody holds, which
    without the policy give no answer. Its reset of an IPv6 connect leaves
    an error of 0 (ERRNO0), which no stack gives. A probe that went to a
    listener of the probing owner (run_listened) reads "blocked" when the
    listener saw nothing and "open" when it saw the probe. A kind "gap"
    probe is one the platform cannot refuse to the resident alone: it reads
    "gap" when it got through."""
    mac = darwin(system)
    if expect == "refused":
        if result == "blocked" or result in REFUSED or (mac and result == "ERRNO0"):
            return "pass"
        if kind == "gap":
            return "gap" if result == "open" else "unknown"
        if result in NO_ROUTE:
            return "noroute"
        if result == "timeout" and kind == "host":
            return "pass"
        if result == "ECONNREFUSED" and kind == "net" and mac:
            return "pass"
        if result in REACHED or result == "timeout":
            return "fail"
        return "unknown"
    if result in REACHED:
        return "pass"
    if result in REFUSED:
        return "fail"
    return "unknown"


def describe(t: dict, result: str) -> str:
    host = f"[{t['host']}]" if ":" in t["host"] else t["host"]
    how = {"timeout": "no answer" if t.get("kind") == "host" else "no answer: the packet left the host"
           }.get(result, result)
    return f"{t['proto']} {host}:{t['port']} ({t['label']}): {how}"


def judge(targets: list[dict], results: list[str], system: str | None = None) -> dict:
    """The probes sorted into what failed and what could not be judged, and
    whether the policy shows: its refusal on loopback, where no network can
    answer in its place, and no probe of this host that got through. On
    Linux the refusal on loopback is the policy's error; on macOS, where pf
    sets none, the silence where the stack answers at once."""
    out = {"deny_fail": [], "allow_fail": [], "deny_unknown": [], "allow_unknown": [],
           "noroute": 0, "host": 0, "net": 0, "allow": 0, "gap": 0, "refused": 0, "gaps": []}
    loopback, host_failed = [], False
    refusal = {"blocked"} if darwin(system) else REFUSED
    for t, r in zip(targets, results):
        v = verdict(t["expect"], r, t.get("kind", "net"), system, t["host"])
        side = "allow" if t["expect"] == "reached" else "deny"
        out[t["kind"]] += 1
        out["refused"] += v == "pass" and side == "deny"
        if t["kind"] == "host" and t["host"] in ("127.0.0.1", "::1"):
            loopback.append(r in refusal)
        if v == "gap":
            out["gaps"].append(t["label"])
        elif v == "fail":
            host_failed = host_failed or t["kind"] == "host"
            out[f"{side}_fail"].append(describe(t, r))
        elif v == "unknown":
            out[f"{side}_unknown"].append(describe(t, r))
        elif v == "noroute":
            out["noroute"] += 1
    out["loaded"] = bool(loopback) and all(loopback) and not host_failed
    return out


def other_listeners(facts: dict, socks: dict) -> list[str]:
    """Listeners of other users on the loopback ports the allowlist opens."""
    lo, hi = facts["deck_ports"]
    uid = int(facts["uid"])
    return sorted({f"{a}:{p} (uid {u})" for a, p, u in socks.get("tcp", [])
                   if lo <= p <= hi and u != uid and a in ("127.0.0.1", "0.0.0.0", "::")})


# ── CLI ───────────────────────────────────────────────────────────────

def _load_facts(path: str | None) -> dict:
    if path:
        return json.loads(Path(path).read_text())
    return system_facts()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The resident's network policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("render", help="print the rules file (pf on macOS, nftables elsewhere)")
    p.add_argument("--facts", help="a JSON file of facts instead of this host's")
    p.add_argument("--format", choices=("nft", "pf"), help="the rules' form (default: this system's)")
    sub.add_parser("facts", help="print this host's facts")
    p = sub.add_parser("drift", help="compare a rules file with this host")
    p.add_argument("--file", default=str(PF_RULES_FILE if darwin() else RULES_FILE))
    sub.add_parser("probe", help="probe as the resident")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "render":
            pf = a.format == "pf" or (a.format is None and darwin())
            sys.stdout.write((render_pf if pf else render)(_load_facts(a.facts)))
            return 0
        if a.cmd == "facts":
            print(json.dumps(system_facts(), indent=1))
            return 0
        if a.cmd == "drift":
            stored = parse(Path(a.file).read_text())
            if stored is None:
                print(f"{a.file} names no facts")
                return 1
            lines = drift(stored, system_facts(), onlink=not darwin())
            print("\n".join(lines) if lines else "no drift: the rules match this host")
            return 1 if lines else 0
        facts = system_facts()
        socks = sockets()
        targets = probe_targets(facts, socks)
        targets, results = run_listened(targets, as_resident_prefix())
    except KeyError:
        print(f"no {RESIDENT_USER} user", file=sys.stderr)
        return 1
    except (OSError, ValueError, ProbeError) as e:
        print(f"resident_netpolicy: {e}", file=sys.stderr)
        return 1
    bad = 0
    for t, r in zip(targets, results):
        v = verdict(t["expect"], r, t.get("kind", "net"), host=t["host"])
        bad += v == "fail"
        print(f"{v:<8} expect {t['expect']:<8} {describe(t, r)}")
    for line in other_listeners(facts, socks):
        print(f"warn     another user listens on an allowed port: {line}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
