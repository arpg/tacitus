#!/usr/bin/env python3
"""The Graph gate: the one process that holds the Microsoft sign-in
(docs/SECURITY.md, The Graph gate).

It runs as its own user from a tree only root can change. The owner's
processes hold no Microsoft token: they hand each request to this gate on a
local socket, the gate reads it against a fixed list
(graph_gate_policy.py), adds the token and sends it. A request the list
does not allow never leaves this machine, whatever process of the owner
made it: the bot, a scheduled job, or a coding session at the owner's
terminal.

The gate signs in with graph_client's own sign-in code (the copy in its
tree), so every sign-in an install can use works here: a registered app,
the published app, a confidential client.

What the gate adds beside the list:

  a log     one line for every write, in a file the owner can read and
            cannot change; a send's line names the people and the subject
  a limit   no more than SEND_PER_HOUR and SEND_PER_DAY sends, whoever
            asks
  a mode    "observe" sends what the list would refuse and marks the line,
            for the first days of an install; "enforce" refuses

The confirmation a send carries is the caller's word that the owner tapped
Send; the gate cannot see the tap. It checks that the confirmation names
this message and its reviewed content, and writes it down.

The wire: one request and one answer per connection, each a 4-byte length
and a JSON object.
"""
from __future__ import annotations

import base64
import collections
import json
import os
import socket
import socketserver
import struct
import sys
import threading
import time
from typing import Callable, Optional

# The gate runs with python3 -I, which leaves the script's directory off the
# import path; its own tree is the only place its modules come from.
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import graph_gate_policy as policy
except ModuleNotFoundError:  # imported as preprocessor.graph_gate
    from preprocessor import graph_gate_policy as policy

VERSION = 1
SOCKET_PATH = "/run/ea-gate/gate.sock"
LOG_PATH = "/var/log/ea-gate/gate.log"
MAX_MESSAGE = 96 * 1024 * 1024       # an attachment travels as base64 in JSON
SEND_PER_HOUR = 60
SEND_PER_DAY = 200
OBSERVE, ENFORCE = "observe", "enforce"

# Request headers a caller may set. The gate writes Authorization itself.
_HEADERS = ("content-type", "prefer", "consistencylevel", "accept")
# Answer headers the caller needs (retry timing, paging, type).
_ANSWER_HEADERS = ("content-type", "retry-after", "location", "request-id",
                   "client-request-id", "x-ms-ags-diagnostic", "content-range")

# The Teams chat reads: the only use of the chat token.
_CHAT_PATH = ("/me/chats", "/chats/")


class Refused(Exception):
    """A request the gate does not send. `status` is the HTTP-like code the
    caller sees (403 refused or over the send limit, 401 no sign-in)."""

    def __init__(self, why: str, status: int = 403):
        super().__init__(why)
        self.status = status


def read_message(sock) -> Optional[dict]:
    head = _read_exact(sock, 4)
    if head is None:
        return None
    (size,) = struct.unpack(">I", head)
    if size > MAX_MESSAGE:
        raise ValueError("message too large")
    raw = _read_exact(sock, size)
    if raw is None:
        return None
    got = json.loads(raw)
    if not isinstance(got, dict):
        raise ValueError("not an object")
    return got


def write_message(sock, obj: dict) -> None:
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    sock.sendall(struct.pack(">I", len(raw)) + raw)


def _read_exact(sock, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(1 << 20, n - len(buf)))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def _people(message, key: str) -> list[str]:
    low = {str(k).lower(): v for k, v in (message or {}).items()}
    out = []
    for r in low.get(key.lower()) or []:
        addr = {str(k).lower(): v for k, v in (r or {}).items()}.get("emailaddress") or {}
        addr = {str(k).lower(): v for k, v in addr.items()}
        if addr.get("address"):
            out.append(str(addr["address"]))
    return out


class Gate:
    """The decisions, apart from the socket: handle() takes one request
    object and the caller's (uid, pid) and returns the answer object."""

    def __init__(self, *, token_for: Callable[[str], Optional[str]],
                 send: Callable[..., tuple],
                 api_base: Callable[[], str],
                 log: Callable[[dict], None],
                 mode: str = ENFORCE,
                 account: Callable[[], dict] = lambda: {},
                 clock: Callable[[], float] = time.time,
                 per_hour: int = SEND_PER_HOUR, per_day: int = SEND_PER_DAY):
        self._token_for = token_for
        self._send = send
        self._api_base = api_base
        self._log = log
        self._account = account
        self._clock = clock
        self.mode = mode if mode in (OBSERVE, ENFORCE) else ENFORCE
        self._per_hour, self._per_day = per_hour, per_day
        self._sends: collections.deque = collections.deque()
        self._lock = threading.Lock()

    # -- the parts ---------------------------------------------------------
    def _token(self, kind: str) -> str:
        with self._lock:
            try:
                token = self._token_for(kind)
            except Exception as e:
                raise Refused(f"the gate has no Microsoft sign-in: {str(e)[:200]}", 401) from None
        if not token:
            raise Refused("the gate has no Microsoft sign-in for this", 401)
        return token

    def _call(self, kind: str, method: str, url: str, **kw) -> tuple:
        headers = dict(kw.pop("headers", None) or {})
        headers["Authorization"] = f"Bearer {self._token(kind)}"
        return self._send(method, url, headers=headers, **kw)

    def _fact(self, base: str, decision: policy.Decision) -> Optional[dict]:
        """The one fact a CHECK needs, read with the gate's own token."""
        rest = base.endswith("/api/v2.0")
        field = {policy.IS_DRAFT: "isDraft", policy.NO_GUESTS: "attendees"}[decision.check]
        if rest:
            field = field[0].upper() + field[1:]
        try:
            status, _h, body = self._call("mail", "GET", base + decision.probe,
                                          params={"$select": field}, timeout=30)
            return json.loads(body) if status == 200 else None
        except Refused:
            raise
        except Exception:
            return None

    def _send_record(self, base: str, target: str) -> dict:
        """Who a draft goes to and its subject, for the log line of a send."""
        rest = base.endswith("/api/v2.0")
        select = "subject,toRecipients,ccRecipients,bccRecipients"
        if rest:
            select = "Subject,ToRecipients,CcRecipients,BccRecipients"
        try:
            status, _h, body = self._call("mail", "GET", f"{base}/me/messages/{target}",
                                          params={"$select": select}, timeout=30)
            msg = json.loads(body) if status == 200 else {}
        except Refused:
            raise
        except Exception:
            msg = {}
        low = {str(k).lower(): v for k, v in msg.items()}
        return {"subject": str(low.get("subject") or "")[:200],
                "to": _people(msg, "toRecipients"), "cc": _people(msg, "ccRecipients"),
                "bcc": _people(msg, "bccRecipients")}

    def _count_send(self) -> None:
        now = self._clock()
        with self._lock:
            while self._sends and now - self._sends[0] > 86400:
                self._sends.popleft()
            hour = sum(1 for t in self._sends if now - t <= 3600)
            if hour >= self._per_hour or len(self._sends) >= self._per_day:
                raise Refused("the gate's send limit is reached; try again later")
            self._sends.append(now)

    # -- one request -------------------------------------------------------
    def handle(self, req: dict, peer: tuple) -> dict:
        op = req.get("op")
        try:
            if op == "info":
                return self._info()
            if op == "request":
                return self._request(req, peer)
            raise Refused("unknown request")
        except Refused as e:
            return {"ok": False, "refused": True, "status": e.status, "why": str(e)}

    def _info(self) -> dict:
        out = {"ok": True, "version": VERSION, "mode": self.mode}
        try:
            out["api_base"] = self._api_base()
            out.update(self._account() or {})
            out["signed_in"] = True
        except Exception as e:
            out["signed_in"] = False
            out["why"] = str(e)[:200]
        return out

    def _request(self, req: dict, peer: tuple) -> dict:
        method = str(req.get("method") or "").upper()
        url = str(req.get("url") or "")
        kind = "chat" if req.get("kind") == "chat" else "mail"
        body = req.get("json")
        confirm = req.get("confirm")
        line = {"at": round(self._clock(), 3), "uid": peer[0], "pid": peer[1],
                "method": method, "url": url.split("?", 1)[0][:300]}

        where = policy.split(url)
        decision = policy.decide(method, url, body)
        if kind == "chat":
            path = where[1] if where else ""
            if method != "GET" or not path.startswith(_CHAT_PATH):
                decision = policy.Decision(policy.DENY, "the chat sign-in only reads chats")
        if req.get("data_b64") is not None and method == "GET":
            decision = policy.Decision(policy.DENY, "a read carries no body")
        if decision.verdict == policy.CHECK:
            decision = policy.settle(decision, self._fact(where[0], decision))

        observed = False
        if decision.verdict == policy.DENY:
            if self.mode == ENFORCE or where is None:
                self._write({**line, "verdict": "refused", "why": decision.why}, must=False)
                raise Refused(f"the Graph gate refused this request: {decision.why}")
            observed = True
        elif decision.verdict == policy.CONFIRM:
            if not policy.confirmed(decision, confirm):
                if self.mode == ENFORCE:
                    self._write({**line, "verdict": "refused", "why": decision.why + ", no confirmation"},
                                must=False)
                    raise Refused(f"the Graph gate needs a confirmation for {decision.why}")
                observed = True
            line["confirm"] = {k: str((confirm or {}).get(k) or "")[:200]
                               for k in ("action", "id", "fingerprint")} if isinstance(confirm, dict) else None
            if decision.action == policy.SEND:
                line["send"] = self._send_record(where[0], decision.target)
                self._count_send()

        if method != "GET":
            # The line is written before the request leaves: a write the log
            # cannot record is not made.
            self._write({**line, "verdict": "observed" if observed else decision.verdict,
                         "why": decision.why}, must=True)

        headers = {k: str(v) for k, v in (req.get("headers") or {}).items()
                   if str(k).lower() in _HEADERS}
        kw = {"headers": headers, "timeout": min(float(req.get("timeout") or 30), 300.0)}
        if isinstance(req.get("params"), dict):
            kw["params"] = req["params"]
        if body is not None:
            kw["json"] = body
        elif req.get("data_b64") is not None:
            kw["data"] = base64.b64decode(req["data_b64"])
        status, answer_headers, content = self._call(kind, method, url, **kw)
        if method != "GET":
            self._write({**line, "status": status}, must=False)
        return {"ok": True, "status": status,
                "headers": {k: v for k, v in (answer_headers or {}).items()
                            if str(k).lower() in _ANSWER_HEADERS},
                "body_b64": base64.b64encode(content or b"").decode("ascii")}

    def _write(self, line: dict, *, must: bool) -> None:
        try:
            self._log(line)
        except Exception as e:
            if must:
                raise Refused(f"the gate could not write its log: {str(e)[:120]}") from None


# -- the process ---------------------------------------------------------------
def _http_send(method: str, url: str, *, headers=None, params=None, json=None,
               data=None, timeout=30) -> tuple:
    import requests
    resp = requests.request(method, url, headers=headers, params=params, json=json,
                            data=data, timeout=timeout,
                            allow_redirects=(method == "GET"))
    return resp.status_code, dict(resp.headers), resp.content


def _file_log(path: str) -> Callable[[dict], None]:
    lock = threading.Lock()

    def write(line: dict) -> None:
        raw = (json.dumps(line, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        with lock:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o640)
            try:
                os.write(fd, raw)
            finally:
                os.close(fd)
    return write


def _discard(sock, limit: int = 1 << 20) -> None:
    """Read and drop one message of at most `limit` bytes, with a short
    wait; a longer one, or none, is left where it is."""
    try:
        sock.settimeout(2)
        head = _read_exact(sock, 4)
        if head is None:
            return
        (size,) = struct.unpack(">I", head)
        left = min(size, limit)
        while left > 0:
            chunk = sock.recv(min(65536, left))
            if not chunk:
                return
            left -= len(chunk)
    except OSError:
        pass


def _peer(sock) -> tuple:
    """(uid, pid) of the process on the other end (SO_PEERCRED)."""
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    pid, uid, _gid = struct.unpack("3i", raw)
    return uid, pid


def serve(gate: Gate, path: str, allowed_uids: set, *, ready: Optional[threading.Event] = None):
    """Serve `gate` on the socket at `path` to the users in `allowed_uids`,
    until the returned server's shutdown()."""

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                peer = _peer(self.request)
                if peer[0] not in allowed_uids:
                    # The caller's request is taken off the socket first: an
                    # answer to a socket that still holds unread bytes can
                    # reach the caller as a reset connection, not as the
                    # refusal.
                    _discard(self.request)
                    write_message(self.request, {"ok": False, "refused": True, "status": 403,
                                                 "why": "the Graph gate serves the owner's processes only"})
                    return
                self.request.settimeout(330)
                req = read_message(self.request)
                if req is None:
                    return
                write_message(self.request, gate.handle(req, peer))
            except Exception as e:
                try:
                    write_message(self.request, {"ok": False, "status": 502,
                                                 "why": f"gate error: {type(e).__name__}: {str(e)[:200]}"})
                except Exception:
                    pass

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
        allow_reuse_address = True

    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    server = Server(path, Handler)
    os.chmod(path, 0o666)   # who may ask is decided by the peer check above
    if ready is not None:
        ready.set()
    return server


def main() -> int:
    # The marker that tells graph_client it is the gate: it signs in itself
    # and never asks a gate.
    os.environ["EA_GRAPH_GATE"] = "server"
    import graph_client
    # The cache is the gate's alone, in a home no other user opens: never a
    # group bit, whatever the install's mail mediation says of the owner's
    # token files.
    graph_client._owner_trust.token_file_mode = lambda: (0o600, None)

    allowed = {0}
    for part in os.environ.get("EA_GATE_ALLOW_UIDS", "").replace(",", " ").split():
        allowed.add(int(part))
    mode = os.environ.get("EA_GATE_MODE", ENFORCE).strip().lower()

    def token_for(kind: str) -> Optional[str]:
        return graph_client._chat_token() if kind == "chat" else graph_client.authenticate()

    def account() -> dict:
        out = {}
        accounts = graph_client._app.get_accounts()
        if accounts:
            out["account"] = accounts[0].get("username", "")
        chat = graph_client._chat_token()
        out["chat"] = bool(chat)
        if chat:
            out["chat_oid"] = graph_client._decode_jwt_payload(chat).get("oid", "")
        token = graph_client.authenticate()
        claims = graph_client._decode_jwt_payload(token)
        out["scopes"] = str(claims.get("scp") or "").split()
        out["expires"] = claims.get("exp")
        return out

    gate = Gate(token_for=token_for, send=_http_send, api_base=graph_client._api_base,
                log=_file_log(os.environ.get("EA_GATE_LOG", LOG_PATH)), mode=mode,
                account=account,
                per_hour=int(os.environ.get("EA_GATE_SEND_PER_HOUR", SEND_PER_HOUR)),
                per_day=int(os.environ.get("EA_GATE_SEND_PER_DAY", SEND_PER_DAY)))
    server = serve(gate, os.environ.get("EA_GATE_SOCKET", SOCKET_PATH), allowed)
    print(f"graph gate: serving uids {sorted(allowed)} in {gate.mode} mode", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
