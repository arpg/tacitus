"""The HTTP server class of the pages this machine serves for its owner.

`http.server.HTTPServer` asks the name service for the name of its own
address while it binds. Nothing here reads that name, and on a machine
where the lookup gets no answer it holds the start for half a minute.
`LocalHTTPServer` binds without it: `server_name` is the address itself.

The web chat (botcore) and the relay (relay/relay_server.py) do not
import from this folder; each does the same in its own server class.
Standard library only.
"""
from __future__ import annotations

import socketserver
from http.server import ThreadingHTTPServer


class LocalHTTPServer(ThreadingHTTPServer):
    """A ThreadingHTTPServer that looks up no name when it binds."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
