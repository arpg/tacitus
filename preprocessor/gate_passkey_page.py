"""Settings, "Passkey for Send" (/api/settings/passkey; docs/security-model.md,
The Graph gate, "The owner's passkey").

The web app makes a passkey on the owner's device and posts its public
half here. This page does not turn it on: it keeps the public half in the
owner-private directory as a request, with a short code. The owner then
runs `sudo bash deploy/enable-graph-gate.sh --passkey`, sees the same
code, and says yes; only that step, as root, installs the key for the
gate. A process of the owner's user can write a request and cannot
install one.

GET   {"gate": the gate is installed, "passkeys": how many keys the gate
       has, "unusable": its passkey file is there and cannot be used, "origins": the addresses they are for, as far as known,
       "pending": {"code", "at"} or None, "challenge", "user", "command",
       "status_command": says what to do about a file that cannot be used}
POST  {"id", "public_key", "alg", "client_data_json", "rp_id"} from
      navigator.credentials.create: kept as the request; the answer is
      GET's.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urlsplit

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
try:
    import atomic_io
    import graph_gate_client as gate
    import graph_gate_passkey as passkey
    import owner_trust
except ModuleNotFoundError:  # imported as preprocessor.gate_passkey_page
    from preprocessor import atomic_io, owner_trust
    from preprocessor import graph_gate_client as gate
    from preprocessor import graph_gate_passkey as passkey

PENDING = "gate-passkey-pending.json"
# The addresses the gate's passkeys are for, as its last request to sign
# named them (the 428's `keys[].origin`): owner-private, origins only, so
# the app can say where Send works before a tap (docs/webchat.md, A
# passkey for Send). Never a key, an id or anything a proof is made of.
ORIGINS = "gate-passkey-origins.json"
COMMAND = "sudo bash deploy/enable-graph-gate.sh --passkey"
STATUS_COMMAND = "sudo bash deploy/enable-graph-gate.sh --status"
ES256 = -7


def pending_path():
    return owner_trust.private_dir() / PENDING


def read_pending() -> dict | None:
    try:
        doc = json.loads(pending_path().read_text())
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and passkey.clean_key(doc) else None


def request_from(body: Any, now: float) -> dict:
    """The request to keep for what the browser posted, or ValueError in
    plain words."""
    if not isinstance(body, dict):
        raise ValueError("No passkey was sent.")
    if body.get("alg") != ES256:
        raise ValueError("This device made a kind of passkey the gate does not read. Try another device.")
    try:
        client = json.loads(passkey.un_b64u(body.get("client_data_json")))
        passkey.un_b64u(body.get("id"))
        spki = passkey.un_b64u(body.get("public_key"))
    except (passkey.ProofError, ValueError):
        raise ValueError("The passkey did not arrive whole. Try again.") from None
    if not isinstance(client, dict) or client.get("type") != "webauthn.create":
        raise ValueError("The passkey did not arrive whole. Try again.")
    origin = str(client.get("origin") or "")
    host = urlsplit(origin).hostname or ""
    rp_id = str(body.get("rp_id") or "")
    if not origin.startswith("https://") or not host or rp_id != host:
        raise ValueError("A passkey is made on the app's own https address.")
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = serialization.load_der_public_key(spki)
        if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
            raise ValueError
    except ImportError:
        pass        # the installer and the gate check the key again
    except Exception:
        raise ValueError("This device made a kind of passkey the gate does not read. Try another device.") from None
    return {"id": body["id"], "public_key": body["public_key"], "rp_id": rp_id, "origin": origin,
            "name": f"made {time.strftime('%Y-%m-%d', time.localtime(now))} on {host}", "at": int(now)}


def _origin_only(value) -> str:
    """`scheme://host[:port]` of an https origin, else ""."""
    try:
        parts = urlsplit(str(value or ""))
    except ValueError:      # not an address at all
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/") or parts.query or parts.username:
        return ""
    return f"https://{parts.netloc.lower()}"


def note_origins(keys) -> None:
    """Keep the addresses the gate's keys are for, from its request to sign.
    Never raises."""
    got = sorted({o for o in (_origin_only((k or {}).get("origin")) for k in keys or [] if isinstance(k, dict)) if o})
    if not got:
        return
    try:
        path = owner_trust.private_dir() / ORIGINS
        try:
            had = json.loads(path.read_text()).get("origins")
        except (OSError, ValueError, AttributeError):
            had = None
        if had != got:
            atomic_io.write_json(path, {"origins": got, "at": int(time.time())}, mode=0o600)
    except Exception:
        pass


def origins() -> list[str]:
    """The addresses the installed passkeys are for, as the gate last named
    them; [] with no passkey installed or none named yet."""
    try:
        if not gate.needs_proof():
            return []
        got = json.loads((owner_trust.private_dir() / ORIGINS).read_text())["origins"]
        return [o for o in map(_origin_only, got) if o]
    except Exception:       # a damaged record is no record
        return []


# -- a tap on Send --------------------------------------------------------------
def items_for(action_id: str, value, card_id, confirms: dict, batches: dict) -> tuple[list, float | None]:
    """(the Outlook drafts a tap on this button would send, each with the
    fingerprint its card showed; the send time of a scheduled send).
    `confirms` is the bot's record of its Send cards by draft id, `batches`
    its "send all" cards. Empty for every other button, for Gmail, and for
    a draft with no live card of this id: the bot's handler then answers
    the tap as it always did (it sends nothing for those)."""

    def item(draft_id, card=None):
        entry = confirms.get(draft_id or "") or {}
        if entry.get("status") != "live" or not entry.get("fingerprint"):
            return None
        if (entry.get("email_system") or "outlook") != "outlook":
            return None
        if card is not None and str(entry.get("message_ts") or "") != str(card or ""):
            return None
        return {"id": draft_id, "fingerprint": entry["fingerprint"]}

    val = value if isinstance(value, dict) else {}
    if action_id == "approve_send":
        if val.get("email_system", "outlook") != "outlook":
            return [], None
        one = item(val.get("draft_id"), card_id)
        return ([one] if one else []), None
    if action_id == "approve_schedule_send":
        try:
            after = datetime.fromisoformat(str(val.get("send_after") or "")).timestamp()
        except ValueError:
            return [], None
        one = item(val.get("draft_id"), card_id)
        return ([one] if one else []), after
    if action_id == "approve_bulk_send":
        batch = batches.get(value if isinstance(value, str) else "") or {}
        listed = batch.get("fingerprints") or {}
        items = [it for it in (item(d) for d in batch.get("ids") or [])
                 if it and listed.get(it["id"]) == it["fingerprint"]]
        return items, None
    return [], None


def tap(action_id: str, value, card_id, answer, *, confirms: Callable[[], dict],
        batches: Callable[[], dict]) -> dict | None:
    """One tap on a card in the web chat. None: the tap goes on (no gate,
    no passkey installed, not a send, or the gate now holds its tickets).
    Else one of

      {"ask": {...}}    the request the owner's device must sign; `pass_ok`
                        says a day pass may answer it instead
      {"grant": {...}}  the tap goes on, and the app keeps this day pass
                        ("pass", "pass_until") for the next ones
      {"ended": True}   the day pass the app sent is wrong or ended; the
                        device signs the request it already has

    `answer` is None, the device's signature ({"challenge", "assertion"})
    or its day pass ({"challenge", "pass"}). The pass is handed to the
    gate and kept nowhere here. Every other refusal is a ValueError in
    plain words."""
    if not gate.needs_proof():
        return None
    try:
        if isinstance(answer, dict) and "pass" in answer:
            got = gate.use_pass(str(answer.get("challenge") or ""), answer.get("pass"))
            return None if got.get("ok") else {"ended": True}
        if isinstance(answer, dict):
            got = gate.approve(str(answer.get("challenge") or ""), answer.get("assertion"))
            if got.get("pass"):
                return {"grant": {"pass": got["pass"], "pass_until": got.get("pass_until")}}
            return None
        items, after = items_for(action_id, value, card_id, confirms(), batches())
        if not items:
            return None
        got = gate.challenge(items, after)
        note_origins(got.get("keys"))
        return {"ask": {"challenge": got["challenge"], "timeout_s": got.get("timeout_s", 300),
                        "keys": got.get("keys") or [],
                        "pass_ok": after is None and float(gate.info().get("pass_hours") or 0) > 0}}
    except gate.GateRefused as e:
        raise ValueError(str(e)) from None
    except Exception as e:
        raise ValueError(f"The Graph gate did not answer: {str(e)[:120]}") from None


class PasskeySettings:
    def __init__(self, fe) -> None:
        self.fe = fe

    def get(self) -> dict:
        on = gate.on()
        info = gate.info(fresh=True) if on else {}
        held = read_pending()
        owner = str(getattr(self.fe, "owner_id", "") or "owner")
        return {"gate": on, "passkeys": int(info.get("passkeys") or 0),
                "unusable": bool(info.get("passkeys_unusable")), "origins": origins() if on else [],
                "pending": {"code": passkey.code_of(held["public_key"]), "at": held.get("at")} if held else None,
                "challenge": passkey.b64u(os.urandom(32)),
                "user": {"id": passkey.b64u(hashlib.sha256(owner.encode()).digest()[:16]), "name": owner[:64]},
                "command": COMMAND, "status_command": STATUS_COMMAND}

    def save(self, body: Any, who: dict | None = None) -> dict:
        if not gate.on():
            raise ValueError("The Graph gate is not installed on this machine.")
        doc = request_from(body, time.time())
        atomic_io.write_json(pending_path(), doc, mode=0o600)
        return self.get()
