"""The owner's side of the Graph gate (graph_gate.py; docs/security-model.md, The
Graph gate): when the gate is installed, graph_client sends each Microsoft
request here in place of the network, and holds no token.

on()          the gate is installed on this machine (a marker only root
              writes), and this process is not the gate itself
installed()   the root marker itself exists, whatever the environment says:
              asked by a step that must never run beside an installed gate
request()     one request through the gate; the answer is a
              requests.Response, so the callers' status, JSON and retry
              code runs unchanged
confirming()  names the confirmation the requests inside it carry: a send,
              an event with guests, a delete. graph_client opens it only
              after its own token check passed
info()        what the gate says of its sign-in (the API base, the account)
signin()      the gate's sign-in from the chat, where the installed gate has
              it (`info`'s "signin"): its version and the account it
              renews; None for an older gate
signin_confirm(), signin_begin(), signin_finish()
              the three steps of that sign-in (graph_gate_signin.py); the
              owner's side relays the link out and the pasted address in
"""
from __future__ import annotations

import base64
import contextlib
import json as _json
import os
import socket
import threading
import time
from typing import Optional

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
import requests

try:
    import graph_gate as _wire
except ModuleNotFoundError:  # imported as preprocessor.graph_gate_client
    from preprocessor import graph_gate as _wire

MARKER = "/etc/ea-gate/enabled"
# The path installed() reads. on() reads EA_GRAPH_GATE_MARKER first, a test
# hook that lets a test run with no gate; no environment variable moves
# this one, so a step that must not run outside the gate where root
# installed it (the owner's own Outlook sign-in, outlook_signin.py) refuses
# there even in a process whose environment points on() elsewhere. Tests
# point this attribute at a missing path (tests/conftest.py).
ROOT_MARKER = MARKER
_INFO_FOR_S = 60.0
# How long the owner's side waits for the gate's answer to a sign-in step:
# longer than the gate takes before it gives up on a trade
# (graph_gate_signin.FINISH_DEADLINE_S), so a step the owner hears failed
# keeps nothing later.
SIGNIN_WAIT_S = 60

_local = threading.local()
_info: dict = {"at": 0.0, "value": None}


class GateRefused(requests.exceptions.HTTPError):
    """The gate did not send the request. The message is the gate's reason
    in plain words."""


def _marker() -> str:
    return os.environ.get("EA_GRAPH_GATE_MARKER") or MARKER


def _socket_path() -> str:
    return os.environ.get("EA_GRAPH_GATE_SOCKET") or _wire.SOCKET_PATH


def on() -> bool:
    """True when this process must ask the gate. Only a marker that is not
    there reads as no gate; one this process cannot look at (a permission
    error, a path that is not a folder) reads as a gate, so the process
    asks it and is refused, never sent to Microsoft directly."""
    if os.environ.get("EA_GRAPH_GATE") == "server":
        return False
    try:
        os.stat(_marker())
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def installed() -> bool:
    """True when root installed the gate on this machine: its marker at the
    fixed path (ROOT_MARKER), whatever EA_GRAPH_GATE_MARKER says. Only a
    marker that is not there reads as no gate; one this process cannot
    look at (a permission error, a path that is not a folder) reads as
    installed, so the owner's own sign-in refuses rather than guesses."""
    try:
        os.stat(ROOT_MARKER)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


@contextlib.contextmanager
def confirming(action: str, identifier: str = "", fingerprint: str = ""):
    """The requests made inside carry this confirmation."""
    before = getattr(_local, "confirm", None)
    _local.confirm = {"action": action, "id": identifier or "", "fingerprint": fingerprint or ""}
    try:
        yield
    finally:
        _local.confirm = before


def _ask(message: dict, timeout: float) -> dict:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(_socket_path())
            _wire.write_message(sock, message)
            answer = _wire.read_message(sock)
    except socket.timeout as e:
        raise requests.exceptions.Timeout(f"the Graph gate did not answer in time: {e}") from None
    except OSError as e:
        raise requests.exceptions.ConnectionError(f"the Graph gate does not answer: {e}") from None
    if answer is None:
        raise requests.exceptions.ConnectionError("the Graph gate closed the connection")
    return answer


def _response(method: str, url: str, status: int, headers: dict, content: bytes,
              params=None) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp._content = content
    resp.headers = requests.structures.CaseInsensitiveDict(headers or {})
    resp.url = url
    resp.reason = requests.status_codes._codes.get(status, [""])[0].replace("_", " ").title()
    resp.encoding = "utf-8"
    resp.request = _prepared(method, url, params)
    return resp


def _prepared(method: str, url: str, params=None) -> Optional[requests.PreparedRequest]:
    """The request that an answer or an error names: graph_client tells from
    its address whether an error is Outlook's."""
    try:
        return requests.Request(method, url, params=params).prepare()
    except Exception:
        return None


def request(method: str, url: str, *, headers: Optional[dict] = None, params=None,
            json=None, data=None, timeout: float = 30, kind: str = "mail") -> requests.Response:
    """One Microsoft request through the gate."""
    message = {"op": "request", "method": method.upper(), "url": url, "kind": kind,
               "timeout": timeout}
    if headers:
        message["headers"] = {k: v for k, v in headers.items() if k.lower() != "authorization"}
    if params:
        message["params"] = params
    if json is not None:
        message["json"] = json
    elif data is not None:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        message["data_b64"] = base64.b64encode(raw).decode("ascii")
    confirm = getattr(_local, "confirm", None)
    if confirm:
        message["confirm"] = confirm
    try:
        answer = _ask(message, float(timeout) + 45)
    except requests.exceptions.Timeout as e:
        e.request = _prepared(method, url, params)
        raise
    if answer.get("ok"):
        return _response(method, url, int(answer["status"]), answer.get("headers") or {},
                         base64.b64decode(answer.get("body_b64") or ""), params)
    status = int(answer.get("status") or 502)
    why = str(answer.get("why") or "the Graph gate failed")
    if answer.get("timeout"):       # the kind of error that a request with no gate gives
        raise requests.exceptions.ReadTimeout(why, request=_prepared(method, url, params))
    resp = _response(method, url, status, {"X-EA-Gate": "refused"},
                     _json.dumps({"error": {"code": "GraphGate", "message": why}}).encode("utf-8"),
                     params)
    resp.reason = why               # so raise_for_status says the gate's words
    if answer.get("refused"):
        raise GateRefused(why, response=resp, request=resp.request)
    return resp


def info(*, fresh: bool = False) -> dict:
    """The gate's account of itself, kept for a minute. {} when it does not
    answer."""
    now = time.monotonic()
    if not fresh and _info["value"] is not None and now - _info["at"] < _INFO_FOR_S:
        return _info["value"]
    try:
        got = _ask({"op": "info"}, 30)
    except requests.exceptions.RequestException:
        got = {}
    _info["at"], _info["value"] = now, got if isinstance(got, dict) else {}
    return _info["value"]


def _said(answer: dict, method: str = "POST") -> dict:
    """The gate's answer to a passkey step, or GateRefused with its words."""
    if answer.get("ok"):
        return answer
    why = str(answer.get("why") or "the Graph gate failed")
    raise GateRefused(why, response=_response(method, "https://graph.microsoft.com/v1.0/", int(answer.get("status") or 502),
                                              {"X-EA-Gate": "refused"}, why.encode("utf-8")))


def needs_proof() -> bool:
    """True when the gate is installed here and has a passkey: a send then
    needs the owner's device to sign for it (graph_gate_passkey.py)."""
    return on() and int(info().get("passkeys") or 0) > 0


def challenge(items: list, send_after: Optional[float] = None) -> dict:
    """A challenge for the owner's device, for these drafts: `items` is
    [{"id": draft id, "fingerprint": the reviewed content's}]. The answer
    has "challenge", "timeout_s" and the installed "keys"."""
    message = {"op": "challenge", "items": items}
    if send_after:
        message["send_after"] = send_after
    return _said(_ask(message, 30))


def approve(challenge_text: str, assertion: dict) -> dict:
    """Hand the device's signature to the gate. On a yes the gate holds a
    ticket for each draft of the challenge; the send that follows uses it."""
    return _said(_ask({"op": "approve", "challenge": challenge_text, "assertion": assertion}, 30))


def signin() -> Optional[dict]:
    """{"version", "account"} where the gate installed here makes a sign-in
    from the chat; None where it does not answer or is older than that
    (then the sign-in stays the computer's step)."""
    got = info().get("signin")
    try:
        return got if isinstance(got, dict) and int(got.get("version") or 0) >= 1 else None
    except (TypeError, ValueError):
        return None


def signin_confirm(action: str, identifier: str) -> str:
    """The one-time token of the owner's tap on a sign-in card, minted and
    kept by the gate, bound to the card (`identifier`) and the action.
    GateRefused when the gate does not give one."""
    answer = _said(_ask({"op": "signin_confirm", "action": action, "id": identifier}, 30))
    token = answer.get("token")
    if not isinstance(token, str) or not token:
        raise GateRefused("the Graph gate gave no token")
    return token


def signin_begin(token: str, identifier: str, action: str) -> dict:
    """Spend the tap's token at the gate and get the link: {"ok": True,
    "state", "auth_uri", "account", "expires_at"}, or {"ok": False,
    "reason", ...}. A connection error raises requests' own."""
    return _ask({"op": "signin_begin", "token": token, "id": identifier, "action": action}, SIGNIN_WAIT_S)


def signin_finish(query: dict) -> dict:
    """Hand the gate a pasted address's query: {"ok": True, "reason":
    "signed_in", "account"}, or {"ok": False, "reason", ...}."""
    return _ask({"op": "signin_finish", "query": query}, SIGNIN_WAIT_S)


def use_pass(challenge_text: str, value: str) -> dict:
    """A tap under the owner's day pass: `value` is the pass the device
    holds, the challenge names the drafts. On a yes the gate holds the
    tickets. {"ok": False, "ended": True} when the pass is wrong or ended
    (the device must sign); GateRefused for every other refusal. The pass
    is handed on and kept nowhere."""
    answer = _ask({"op": "pass", "challenge": challenge_text, "pass": value}, 30)
    if answer.get("ended"):
        return {"ok": False, "ended": True}
    return _said(answer)
