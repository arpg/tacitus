# Serve status fixtures

`tcp.json`, `socket.json`, `funnel.json` and `elsewhere.json` are written by
hand to cover each shape of `tailscale serve status --json` the root step
reads. `tests/test_apply_host.py` reads them.

The files named `captured-<version>-<form>.json` are output of a real client:

    tailscale serve status --json

taken after `tailscale serve --bg` published the chat's route in that form
(loopback TCP, or a Unix socket) on a client of the version in the name.
Two values are replaced before the file is kept: the machine's tailnet host
name and the socket's path, both with made-up ones. Every other byte stays.

The 1.106.4 socket capture happens to equal the hand-written `socket.json`
byte for byte, so the test checks that equality for that file only; the TCP capture differs and is an
added case. Funnel stays hand-written. A new capture for another client
version is a new `captured-<version>-*` file made the same way.
