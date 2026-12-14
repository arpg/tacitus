#!/usr/bin/env python3
"""One line: can this process reach the internet?

    python3 -I net_probe.py <nonce>
    NETPROBE <nonce> tcp=open|closed dns=open|closed proxy=yes|no

`tcp` is a TCP connection to a public address (no name lookup), `dns` a
lookup of a public name, `proxy` whether a proxy variable is set (a
sandbox that cuts direct connections may still route through one). The
Antigravity readiness probe runs it inside the `agy` CLI's terminal
sandbox and, as the control, outside it as the resident
(antigravity_turn.net_probe). Nothing here reads or sends any data: a
connection is opened and closed at once.
"""
from __future__ import annotations

import os
import socket
import sys

TCP_TARGET = ("1.1.1.1", 443)
DNS_NAME = "example.com"
TIMEOUT_S = 5
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy")


def tcp() -> str:
    try:
        socket.create_connection(TCP_TARGET, TIMEOUT_S).close()
        return "open"
    except Exception:
        return "closed"


def dns() -> str:
    socket.setdefaulttimeout(TIMEOUT_S)
    try:
        return "open" if socket.getaddrinfo(DNS_NAME, 443) else "closed"
    except Exception:
        return "closed"


def proxy() -> str:
    return "yes" if any(os.environ.get(v) or os.environ.get(v.upper()) for v in PROXY_VARS) else "no"


def line(nonce: str) -> str:
    return f"NETPROBE {nonce} tcp={tcp()} dns={dns()} proxy={proxy()}"


if __name__ == "__main__":
    print(line(sys.argv[1] if len(sys.argv) > 1 else ""))
