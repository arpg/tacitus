#!/usr/bin/env python3
"""The Graph gate: the one process that holds the Microsoft sign-in
(docs/security-model.md, The Graph gate).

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

A sign-in from the chat (graph_gate_signin.py) is the gate's own too: the
owner's tap on the bot's card mints a one-time token here
(`signin_confirm`, bound to the card and the action), `signin_begin`
spends it and makes the link, `signin_finish` trades the pasted address's
code. The verifier, the code's worth and the tokens never leave the gate.

The wire: one request and one answer per connection, each a 4-byte length
and a JSON object.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import http.client
import io
import json
import os
import secrets
import socket
import socketserver
import struct
import sys
import threading
import time
import zlib
from typing import Callable, Optional

# The gate runs with python3 -I, which leaves the script's directory off the
# import path; its own tree is the only place its modules come from.
if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
try:
    import graph_gate_policy as policy
    import graph_gate_passkey as passkey
    import graph_gate_signin as signin_mod
except ModuleNotFoundError:  # imported as preprocessor.graph_gate
    from preprocessor import graph_gate_policy as policy
    from preprocessor import graph_gate_passkey as passkey
    from preprocessor import graph_gate_signin as signin_mod

VERSION = 1
# The gate's sign-in from the chat, as `info` names it ("signin"): off
# unless root turned it on (EA_GATE_CHAT_SIGNIN=on in the root-owned
# gate.env, `enable-graph-gate.sh --chat-sign-in on`). The owner's side
# asks for it only where the gate says it has it, and names the computer's
# step elsewhere.
SIGNIN_VERSION = 1
SIGNIN_ACTION = "outlook_sign_in"     # graph_actions.py request-confirm's action
SIGNIN_TOKEN_FOR_S = 300              # begin follows its tap within this
MAX_SIGNIN_TOKENS = 8
SIGNIN_MINT_WINDOW_S = 600            # no more than SIGNIN_MINTS taps' tokens in this
SIGNIN_MINTS = 6
# What `info` says of the sign-in comes from a snapshot, made again in the
# background when older than this: `info` itself never waits on Microsoft.
FACTS_FOR_S = 60
FACTS_FIRST_WAIT_S = 20               # the first `info` after a start waits this long for one
# macOS has no /run; the job makes the folder in /var/run at each start
# (deploy/macos/graph-gate-run.py), as systemd's RuntimeDirectory does.
SOCKET_PATH = "/var/run/ea-gate/gate.sock" if sys.platform == "darwin" else "/run/ea-gate/gate.sock"
LOG_PATH = "/var/log/ea-gate/gate.log"
MAX_MESSAGE = 96 * 1024 * 1024       # an attachment travels as base64 in JSON
# The largest body the gate reads from Microsoft: what fits in one message
# as base64, with 64 KB left for the headers and the JSON round it.
MAX_ANSWER = (MAX_MESSAGE - 64 * 1024) // 4 * 3
SEND_PER_HOUR = 60
SEND_PER_DAY = 200
OBSERVE, ENFORCE = "observe", "enforce"
PASSKEYS_PATH = "/etc/ea-gate/passkeys.json"   # root writes it, the gate reads it
TICKETS_PATH = "/var/lib/ea-keys/tickets.json"
CHALLENGE_FOR_S = 300          # the owner's device answers within this
TICKET_FOR_S = 900             # a send follows its tap within this
SCHEDULED_FOR_S = 7 * 86400    # a scheduled send goes within this of its time
MAX_ITEMS = 100                # drafts one tap may cover (a "send all" card)
MAX_CHALLENGES = 64
PASS_HOURS = 12                # a day pass lives this long; 0: every send asks the device
MAX_PASSES = 16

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


class TooLarge(Exception):
    """An answer from Microsoft above MAX_ANSWER. The request was sent, so
    this is no refusal; the same request gives the same answer, so its
    status is one that no caller tries again."""
    status = 413

    def __init__(self):
        super().__init__(f"the answer is larger than the gate's limit of {MAX_ANSWER // 2 ** 20} MB")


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
                 per_hour: int = SEND_PER_HOUR, per_day: int = SEND_PER_DAY,
                 passkeys: Callable[[], list] = lambda: [],
                 tickets_path: Optional[str] = None, pass_s: float = 0,
                 signin: Optional["signin_mod.SignIn"] = None,
                 save_signin: Optional[Callable[[str], None]] = None):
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
        # The owner's passkey (graph_gate_passkey.py). With a key installed,
        # a send needs a ticket: the record that the owner's device signed
        # for this draft and this reviewed content.
        self._passkeys = passkeys
        self._challenges: dict[str, dict] = {}
        self._tickets_path = tickets_path
        self._tickets: dict[str, dict] = self._load_tickets()
        self._proof_lock = threading.Lock()
        # The day pass: after one signed tap, the owner's device holds a
        # long random value for `pass_s` seconds, and a tap that carries it
        # needs no new signature. Only its SHA-256 is here, in memory: no
        # file on this machine holds a pass, and a restart ends every one.
        self._pass_s = max(float(pass_s or 0), 0.0)
        self._passes: dict[str, float] = {}
        # The sign-in from the chat (graph_gate_signin.py): its links, and
        # the one-time tokens of the owner's taps, kept here as SHA-256 and
        # in memory only. With no `signin`, `info` names none and the
        # owner's side keeps the computer's step.
        self._signin = signin
        self._save_signin = save_signin
        self._signin_tokens: dict[str, dict] = {}
        self._signin_mints: collections.deque = collections.deque()
        # `info`'s snapshot of the sign-in (`account()`), its time, and
        # whether a refresh of it is under way.
        self._facts: Optional[dict] = None
        self._facts_lock = threading.Lock()
        self._facts_busy = False
        self._facts_ready = threading.Event()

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

    # -- the owner's passkey -------------------------------------------------
    def _keys(self) -> list:
        try:
            return list(self._passkeys() or [])
        except Exception:
            return []

    def _load_tickets(self) -> dict:
        if not self._tickets_path:
            return {}
        try:
            with open(self._tickets_path, encoding="utf-8") as f:
                doc = json.load(f)
            return {k: v for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_tickets(self) -> None:
        if not self._tickets_path:
            return
        tmp = f"{self._tickets_path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self._tickets, f)
        os.replace(tmp, self._tickets_path)

    @staticmethod
    def _ticket_key(target: str, fingerprint: str) -> str:
        return f"{target}\n{fingerprint}"

    @staticmethod
    def _items(raw) -> list:
        """The (draft id, fingerprint) pairs a challenge covers, or Refused."""
        if not isinstance(raw, list) or not raw or len(raw) > MAX_ITEMS:
            raise Refused("a passkey request names one to a hundred drafts")
        out = []
        for it in raw:
            target = str((it or {}).get("id") or "") if isinstance(it, dict) else ""
            fingerprint = str((it or {}).get("fingerprint") or "") if isinstance(it, dict) else ""
            if not target or not fingerprint or len(target) > 600 or len(fingerprint) > 200 \
                    or "\n" in target or "\n" in fingerprint:
                raise Refused("a passkey request names each draft and its reviewed content")
            out.append((target, fingerprint))
        return out

    def _challenge(self, req: dict) -> dict:
        """A new challenge for the owner's device, bound here to the drafts
        it stands for. `send_after` (epoch seconds) makes the tickets those
        of a scheduled send."""
        keys = self._keys()
        if not keys:
            raise Refused("no passkey is installed for the gate")
        items = self._items(req.get("items"))
        after = req.get("send_after")
        if after is not None and (not isinstance(after, (int, float)) or after <= 0):
            raise Refused("send_after is a time in seconds")
        now = self._clock()
        challenge = passkey.b64u(os.urandom(32))
        with self._proof_lock:
            for old in [c for c, v in self._challenges.items() if v["until"] < now]:
                del self._challenges[old]
            if len(self._challenges) >= MAX_CHALLENGES:
                raise Refused("too many passkey requests are open; try again in a few minutes")
            self._challenges[challenge] = {"items": items, "after": after, "until": now + CHALLENGE_FOR_S}
        return {"ok": True, "challenge": challenge, "timeout_s": CHALLENGE_FOR_S,
                "keys": [{"id": k["id"], "rp_id": k["rp_id"], "origin": k["origin"]} for k in keys]}

    def _approve(self, req: dict, peer: tuple) -> dict:
        """Check the device's signature for a challenge and keep a ticket
        for each draft the challenge stood for. A challenge is used once,
        right or wrong."""
        challenge = str(req.get("challenge") or "")
        now = self._clock()
        with self._proof_lock:
            held = self._challenges.pop(challenge, None)
        if held is None or held["until"] < now:
            raise Refused("this passkey request is too old; tap again")
        try:
            key = passkey.verify(req.get("assertion"), challenge, self._keys())
        except passkey.ProofError as e:
            self._write({"at": round(now, 3), "uid": peer[0], "pid": peer[1], "op": "approve",
                         "verdict": "refused", "why": str(e)}, must=False)
            raise Refused(f"the Graph gate did not accept the passkey: {e}") from None
        out = self._grant(held, now, peer, op="approve", how="passkey",
                          why="the owner's passkey signed", key=key.get("name") or key["id"][:16])
        if self._pass_s and not held["after"]:
            # Made only after the approval is on the record. The value goes
            # back once, to the device; the gate keeps its hash.
            value = passkey.b64u(os.urandom(32))
            with self._proof_lock:
                for h in [h for h, until in self._passes.items() if until < now]:
                    del self._passes[h]
                while len(self._passes) >= MAX_PASSES:
                    del self._passes[min(self._passes, key=self._passes.get)]
                self._passes[hashlib.sha256(value.encode("ascii")).hexdigest()] = now + self._pass_s
            out["pass"], out["pass_until"] = value, round(now + self._pass_s)
        return out

    def _grant(self, held: dict, now: float, peer: tuple, *, op: str, how: str, why: str, key: str) -> dict:
        """Keep a ticket for each draft `held` (a challenge) stood for, and
        write the line. `how` is the ticket's origin: "passkey" for a signed
        tap, "pass" for a tap under the day pass."""
        after = held["after"]
        start = (after - 120) if after else now
        until = (after + SCHEDULED_FOR_S) if after else now + TICKET_FOR_S
        with self._proof_lock:
            for k in [k for k, v in self._tickets.items() if v.get("until", 0) < now]:
                del self._tickets[k]
            for target, fingerprint in held["items"]:
                self._tickets[self._ticket_key(target, fingerprint)] = {
                    "from": start, "until": until, "how": how}
            self._save_tickets()
        # The line is written before the answer: an approval the log cannot
        # record gives no ticket the owner could not later account for.
        try:
            self._write({"at": round(now, 3), "uid": peer[0], "pid": peer[1], "op": op,
                         "verdict": "proof", "why": why,
                         "drafts": len(held["items"]), "scheduled": bool(after), "key": key}, must=True)
        except Refused:
            with self._proof_lock:
                for target, fingerprint in held["items"]:
                    self._tickets.pop(self._ticket_key(target, fingerprint), None)
                self._save_tickets()
            raise
        return {"ok": True, "drafts": len(held["items"])}

    def _use_pass(self, req: dict, peer: tuple) -> dict:
        """A tap under the day pass: the challenge names the drafts (the gate
        bound them when it made it), the pass is the device's. A right pass
        spends the challenge and gives the tickets. A wrong or ended pass
        leaves the challenge for the device to sign, and says `ended`. A
        scheduled send is never given under a pass."""
        challenge, value = str(req.get("challenge") or ""), req.get("pass")
        now = self._clock()
        with self._proof_lock:
            held = self._challenges.get(challenge)
        if held is None or held["until"] < now:
            raise Refused("this passkey request is too old; tap again")
        good = False
        if self._pass_s and not held["after"] and self._keys() and isinstance(value, str) and 20 <= len(value) <= 200:
            try:
                digest = hashlib.sha256(value.encode("ascii")).hexdigest()
            except UnicodeEncodeError:
                digest = ""
            with self._proof_lock:
                good = self._passes.get(digest, 0) >= now
        if not good:
            self._write({"at": round(now, 3), "uid": peer[0], "pid": peer[1], "op": "pass",
                         "verdict": "refused", "why": "no such day pass, or it ended"}, must=False)
            return {"ok": False, "refused": True, "ended": True, "status": 403,
                    "why": "the day pass ended; confirm on your device"}
        with self._proof_lock:
            if self._challenges.pop(challenge, None) is None:
                raise Refused("this passkey request is too old; tap again")
        return self._grant(held, now, peer, op="pass", how="pass", why="the owner's day pass", key="day pass")

    def _ticket(self, target: str, fingerprint: str) -> str:
        """How the ticket for this draft and content was given ("passkey",
        "pass"), or '' when none is valid now."""
        now = self._clock()
        with self._proof_lock:
            t = self._tickets.get(self._ticket_key(target, fingerprint))
        if not t or not t.get("from", 0) <= now <= t.get("until", 0):
            return ""
        return str(t.get("how") or "passkey")

    def _spend_ticket(self, target: str, fingerprint: str) -> None:
        with self._proof_lock:
            if self._tickets.pop(self._ticket_key(target, fingerprint), None) is not None:
                try:
                    self._save_tickets()
                except OSError:
                    pass

    # -- the sign-in from the chat -------------------------------------------
    # Off unless root turned it on (main, EA_GATE_CHAT_SIGNIN): with it off
    # there is no `signin` here, `info` names none, and each step below is
    # refused.
    # Who may ask: the socket serves root and the owner's uid alone (serve,
    # by the uid the kernel gives, _peer), so the assistant's account is answered
    # with a refusal before its request is read. An owner process passes
    # that check, and begin then needs a token this gate issued at the
    # owner's tap, for that card and this action, within five minutes,
    # once. The gate cannot see the tap: as for a send, the token is the
    # bot's word that the owner tapped, bound and spent here. What the
    # gate holds whatever the caller: the same account, Microsoft's login
    # host, a loopback redirect, and the verifier and the tokens in here.
    # What an owner process set on it can still do is deny: take the taps'
    # tokens (SIGNIN_MINTS in SIGNIN_MINT_WINDOW_S) or the links (MAX_LINKS)
    # for a while. It gets no token by it (docs/security-model.md, Layer 6).
    def _signin_refused(self, reason: str, why: str, **facts) -> dict:
        return {"ok": False, "refused": True, "status": 403, "reason": reason, "why": why, **facts}

    def _signin_confirm(self, req: dict, peer: tuple) -> dict:
        """The tap's one-time token: made here, kept as its hash, bound to
        the card and the action, one per card (a new one ends the card's
        older one); the value goes back once."""
        if self._signin is None:
            raise Refused("this gate makes no sign-in from the chat")
        action, card = str(req.get("action") or ""), str(req.get("id") or "")
        if action != SIGNIN_ACTION:
            raise Refused("the gate confirms a sign-in tap only")
        if not signin_mod.CARD_ID_RE.fullmatch(card):
            raise Refused("a sign-in tap names its card")
        now = self._clock()
        token = secrets.token_urlsafe(24)
        while token.startswith("-"):
            token = secrets.token_urlsafe(24)
        with self._proof_lock:
            while self._signin_mints and now - self._signin_mints[0] > SIGNIN_MINT_WINDOW_S:
                self._signin_mints.popleft()
            if len(self._signin_mints) >= SIGNIN_MINTS:
                raise Refused("too many sign-in taps in a few minutes; try again later")
            for k in [k for k, v in self._signin_tokens.items() if v["until"] < now or v["id"] == card]:
                del self._signin_tokens[k]
            if len(self._signin_tokens) >= MAX_SIGNIN_TOKENS:
                raise Refused("too many sign-in taps are open; try again in a few minutes")
            self._signin_mints.append(now)
            self._signin_tokens[hashlib.sha256(token.encode("ascii")).hexdigest()] = {
                "action": action, "id": card, "until": now + SIGNIN_TOKEN_FOR_S}
        self._write({"at": round(now, 3), "uid": peer[0], "pid": peer[1], "op": "signin_confirm",
                     "verdict": "token"}, must=False)
        return {"ok": True, "token": token, "expires_s": SIGNIN_TOKEN_FOR_S}

    def _signin_begin(self, req: dict, peer: tuple) -> dict:
        """Spend the tap's token, then make the link. A token is used once,
        right or wrong."""
        if self._signin is None:
            raise Refused("this gate makes no sign-in from the chat")
        now = self._clock()
        line = {"at": round(now, 3), "uid": peer[0], "pid": peer[1], "op": "signin_begin"}
        token, card, action = req.get("token"), str(req.get("id") or ""), str(req.get("action") or "")
        digest = ""
        if isinstance(token, str) and 20 <= len(token) <= 200:
            try:
                digest = hashlib.sha256(token.encode("ascii")).hexdigest()
            except UnicodeEncodeError:
                digest = ""
        with self._proof_lock:
            held = self._signin_tokens.pop(digest, None) if digest else None
        if (held is None or held["until"] < now or held["id"] != card
                or held["action"] != action or action != SIGNIN_ACTION):
            self._write({**line, "verdict": "refused", "why": "no confirmation"}, must=False)
            return self._signin_refused("no_confirmation", "the gate issued no token for this tap")
        try:
            link = self._signin.begin(card)
        except signin_mod.Refusal as e:
            self._write({**line, "verdict": "refused", "why": e.reason}, must=False)
            return self._signin_refused(e.reason, f"no sign-in link: {e.reason}", **e.facts)
        try:
            # A link the log cannot record is not given.
            self._write({**line, "verdict": "link"}, must=True)
        except Refused:
            self._signin.drop(link["state"])
            return self._signin_refused("log", "the gate could not write its log")
        return {"ok": True, **link}

    def _signin_finish(self, req: dict, peer: tuple) -> dict:
        """Trade a pasted address's code; keep the sign-in only for the
        account the link was made for, written down first."""
        if self._signin is None:
            raise Refused("this gate makes no sign-in from the chat")
        line = {"at": round(self._clock(), 3), "uid": peer[0], "pid": peer[1], "op": "signin_finish"}
        started = time.monotonic()
        out, serialized = self._signin.finish(req.get("query"))
        reason = str(out.get("reason") or "unknown")
        facts = {k: v for k, v in out.items() if k not in ("reason", "hash")}
        if serialized is None:
            self._write({**line, "verdict": "refused", "why": reason}, must=False)
            return self._signin_refused(reason, "no sign-in was kept", **facts)
        account = {"account": facts.get("account", "")}
        try:
            self._write({**line, "verdict": "signed_in", "account": out.get("hash", "")}, must=True)
        except Refused:
            return self._signin_refused("log", "the gate could not write its log", **account)
        try:
            with self._lock:   # the lock every refresh of the gate's cache holds
                if time.monotonic() - started > signin_mod.FINISH_DEADLINE_S:
                    # Past the deadline the owner may have been told that
                    # nothing changed: nothing is kept.
                    late = True
                else:
                    late = False
                    self._save_signin(serialized)
        except Exception as e:  # noqa: BLE001 - one plain word, never the cache
            self._write({**line, "verdict": "refused", "why": f"save: {type(e).__name__}"}, must=False)
            return self._signin_refused("save_failed", "the gate could not keep the sign-in",
                                        detail=type(e).__name__, **account)
        if late:
            self._write({**line, "verdict": "refused", "why": "timeout"}, must=False)
            return self._signin_refused("trade_failed", "too late to keep", detail="timeout", **account)
        self._stale_facts()
        return {"ok": True, "reason": reason, **facts}

    # -- one request -------------------------------------------------------
    def handle(self, req: dict, peer: tuple) -> dict:
        op = req.get("op")
        try:
            if op == "info":
                return self._info()
            if op == "challenge":
                return self._challenge(req)
            if op == "approve":
                return self._approve(req, peer)
            if op == "pass":
                return self._use_pass(req, peer)
            if op == "request":
                return self._request(req, peer)
            if op == "signin_confirm":
                return self._signin_confirm(req, peer)
            if op == "signin_begin":
                return self._signin_begin(req, peer)
            if op == "signin_finish":
                return self._signin_finish(req, peer)
            raise Refused("unknown request")
        except Refused as e:
            return {"ok": False, "refused": True, "status": e.status, "why": str(e)}
        except TooLarge as e:
            return {"ok": False, "status": e.status, "why": str(e)}

    # -- what `info` says of the sign-in ---------------------------------------
    # account() may ask Microsoft (a token to renew), so `info` never calls
    # it: it answers from a snapshot, and a thread of its own makes the
    # snapshot again when it is older than FACTS_FOR_S, outside the token
    # lock, as `info` did before it had one. One slow answer from Microsoft
    # then slows that thread alone, never `info` and never a request whose
    # token is still good.
    def _refresh_facts(self) -> None:
        try:
            value = dict(self._account() or {})
            value["signed_in"] = True
        except Exception as e:  # noqa: BLE001 - said as the gate's own words
            value = {"signed_in": False, "why": str(e)[:200]}
        with self._facts_lock:
            self._facts = {"at": self._clock(), "value": value}
            self._facts_busy = False
        self._facts_ready.set()

    def prime_facts(self) -> None:
        """Start a new snapshot now, unless one is being made."""
        with self._facts_lock:
            if self._facts_busy:
                return
            self._facts_busy = True
        threading.Thread(target=self._refresh_facts, daemon=True, name="gate-facts").start()

    def _stale_facts(self) -> None:
        """The snapshot is out of date (a sign-in was kept): make it again."""
        with self._facts_lock:
            if self._facts is not None:
                self._facts["at"] = float("-inf")
        self.prime_facts()

    def _facts_now(self) -> dict:
        with self._facts_lock:
            facts = self._facts
        if facts is None or self._clock() - facts["at"] > FACTS_FOR_S:
            self.prime_facts()
        if facts is None:
            # The first `info` after a start (the installer asks at once):
            # wait a little for the first snapshot, never long.
            self._facts_ready.wait(FACTS_FIRST_WAIT_S)
            with self._facts_lock:
                facts = self._facts
        if facts is None:
            return {"signed_in": False, "why": "the gate is still reading its sign-in; ask again"}
        return dict(facts["value"])

    def _info(self) -> dict:
        out = {"ok": True, "version": VERSION, "mode": self.mode, "passkeys": len(self._keys()),
               "pass_hours": round(self._pass_s / 3600, 2)}
        if self._signin is not None:
            # The capability, and the account a sign-in renews: read from
            # the cache, so it is named while the sign-in is gone too.
            out["signin"] = {"version": SIGNIN_VERSION,
                             "account": str(self._signin.held().get("username") or "")}
        try:
            out["api_base"] = self._api_base()
        except Exception as e:  # noqa: BLE001
            out["signed_in"], out["why"] = False, str(e)[:200]
            return out
        out.update(self._facts_now())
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
        spend = None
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
                fingerprint = str((confirm or {}).get("fingerprint") or "") if isinstance(confirm, dict) else ""
                if self._keys():
                    # A passkey is installed: the caller's word is not
                    # enough. The owner's device signed for this draft and
                    # this content, or the send does not leave.
                    proved = self._ticket(decision.target, fingerprint)
                    line["proof"] = proved or "none"
                    if not proved:
                        if self.mode == ENFORCE:
                            self._write({**line, "verdict": "refused",
                                         "why": "a send, no passkey proof"}, must=False)
                            raise Refused("the Graph gate needs your passkey for this send: "
                                          "tap Send in the web app and confirm on your device")
                        observed = True
                    else:
                        spend = (decision.target, fingerprint)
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
        if spend is not None and 200 <= status < 300:
            self._spend_ticket(*spend)     # one tap, one send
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
_GZIP = 16 + zlib.MAX_WBITS          # zlib's word for the gzip form


def _inflate(raw: bytes, wbits: int) -> bytes:
    """`raw` decompressed, up to MAX_ANSWER bytes. A gzip body can hold
    several parts one after the other; bytes after the end that are no
    such part are left out."""
    view, at, out = memoryview(raw), 0, bytearray()
    parts, inflater = 0, zlib.decompressobj(wbits)
    while at < len(raw):
        piece = view[at:at + 16384]
        try:
            out += inflater.decompress(piece, MAX_ANSWER + 1 - len(out))
        except zlib.error:
            if parts:
                break
            raise
        _check_size(len(out))
        at += len(piece) - len(inflater.unused_data)
        if inflater.eof:
            if wbits != _GZIP:
                break
            parts, inflater = parts + 1, zlib.decompressobj(wbits)
    return bytes(out)


def _check_size(size: int) -> None:
    if size > MAX_ANSWER:
        raise TooLarge()


class _Wire(io.RawIOBase):
    """What the connection gives for one answer: the body, and the sizes and
    lines round it. More than `most` bytes is an error, and so is a read
    that names no size."""

    def __init__(self, fp, most: int):
        super().__init__()
        self._fp, self._left = fp, most

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        got = self._fp.readinto1(buffer)
        self._left -= got
        if self._left < 0:
            raise TooLarge()
        return got

    def readall(self) -> bytes:
        raise http.client.IncompleteRead(b"")

    def close(self) -> None:
        self._fp.close()
        super().close()


def _body(raw_answer, encoding: str) -> bytes:
    """The body of one answer (a urllib3 response), decompressed. Both the
    bytes of the body as sent and the bytes they stand for have MAX_ANSWER
    as their limit; with all that comes round the body, twice that."""
    answer = raw_answer._fp              # http.client's own reader, and under it the connection
    if answer.fp is not None:
        answer.fp = io.BufferedReader(_Wire(answer.fp, 2 * MAX_ANSWER))
    got = bytearray()
    while True:
        piece = raw_answer.read(65536, decode_content=False)
        if not piece:
            break
        got += piece
        _check_size(len(got))
    raw, encoding = bytes(got), encoding.strip().lower()
    if encoding in ("gzip", "x-gzip"):
        return _inflate(raw, _GZIP)
    if encoding == "deflate":
        try:
            return _inflate(raw, zlib.MAX_WBITS)
        except zlib.error:                      # some servers leave the zlib header out
            return _inflate(raw, -zlib.MAX_WBITS)
    return raw


def _read_answer(resp, **_kw) -> None:
    """requests' hook for each answer it gets, a redirect it follows
    included: the body is read here, once and up to a limit, and `content`
    then gives it. An error is of the kind `content` itself raises, or
    TooLarge."""
    import requests
    from urllib3 import exceptions as wire
    failed = requests.exceptions
    try:
        resp._content = _body(resp.raw, resp.headers.get("Content-Encoding") or "")
        resp._content_consumed = True
    except wire.ProtocolError as e:
        raise failed.ChunkedEncodingError(e) from e
    except zlib.error as e:
        raise failed.ContentDecodingError(e) from e
    except wire.ReadTimeoutError as e:
        raise failed.ConnectionError(e) from e
    except wire.SSLError as e:
        raise failed.SSLError(e) from e
    finally:
        resp.raw.close()


def _http_send(method: str, url: str, *, headers=None, params=None, json=None,
               data=None, timeout=30) -> tuple:
    import requests
    # The two encodings _body undoes, whatever else the installed packages know.
    headers = {**(headers or {}), "Accept-Encoding": "gzip, deflate"}
    resp = requests.request(method, url, headers=headers, params=params, json=json,
                            data=data, timeout=timeout,
                            allow_redirects=(method == "GET"),
                            hooks={"response": _read_answer})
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


# macOS's socket options for the other end of a unix socket (<sys/un.h>):
# its credentials at the connect (struct xucred) and its process id.
_SOL_LOCAL, _LOCAL_PEERCRED, _LOCAL_PEERPID = 0, 0x001, 0x002


def _peer(sock) -> tuple:
    """(uid, pid) of the process on the other end, from the system:
    SO_PEERCRED, on macOS LOCAL_PEERCRED and LOCAL_PEERPID. An answer it
    cannot read is an error, and the caller is not served."""
    if sys.platform == "darwin":
        raw = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, 76)
        version, uid = struct.unpack_from("=II", raw)
        if version != 0:          # XUCRED_VERSION
            raise OSError("the caller's credentials have a form the gate does not know")
        (pid,) = struct.unpack("=i", sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4))
        return uid, pid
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
        # The requests that may wait to be taken. A socket whose queue is
        # full refuses the next caller at once, and the owner's services ask
        # many at the same moment. macOS keeps 128 at most.
        request_queue_size = 128

    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    server = Server(path, Handler)
    os.chmod(path, 0o666)   # who may ask is decided by the peer check above
    if ready is not None:
        ready.set()
    return server


def chat_signin(env, graph_client) -> dict:
    """The Gate's sign-in from the chat, as main passes it: on only where
    root's gate.env says EA_GATE_CHAT_SIGNIN=on (`enable-graph-gate.sh
    --chat-sign-in on`). Off, or any other value: none, and `info` names
    none, so the chat names the computer's step (docs/security-model.md, Layer
    6, "A sign-in from the chat", says what turning it on trades)."""
    if str(env.get("EA_GATE_CHAT_SIGNIN") or "").strip().lower() != "on":
        return {}
    return {"signin": signin_mod.SignIn(gc=graph_client, cache=lambda: graph_client._cache),
            "save_signin": signin_mod.save_into(graph_client)}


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

    passkeys_path = os.environ.get("EA_GATE_PASSKEYS", PASSKEYS_PATH)

    def passkeys() -> list:
        try:
            with open(passkeys_path, encoding="utf-8") as f:
                return passkey.load_keys(f.read())
        except OSError:
            return []

    gate = Gate(token_for=token_for, send=_http_send, api_base=graph_client._api_base,
                passkeys=passkeys, tickets_path=os.environ.get("EA_GATE_TICKETS", TICKETS_PATH),
                pass_s=3600 * float(os.environ.get("EA_GATE_PASS_HOURS", PASS_HOURS) or 0),
                log=_file_log(os.environ.get("EA_GATE_LOG", LOG_PATH)), mode=mode,
                account=account,
                per_hour=int(os.environ.get("EA_GATE_SEND_PER_HOUR", SEND_PER_HOUR)),
                per_day=int(os.environ.get("EA_GATE_SEND_PER_DAY", SEND_PER_DAY)),
                **chat_signin(os.environ, graph_client))
    gate.prime_facts()
    server = serve(gate, os.environ.get("EA_GATE_SOCKET", SOCKET_PATH), allowed)
    print(f"graph gate: serving uids {sorted(allowed)} in {gate.mode} mode, sign-in from the chat "
          f"{'on' if gate._signin else 'off'}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
