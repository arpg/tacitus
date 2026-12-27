"""The proof of the owner's tap that the Graph gate checks before a send
(docs/security-model.md, The Graph gate, "The owner's passkey").

A passkey is a key pair the owner's phone or computer makes for the web
chat's address. The private half stays in the device and signs only after
the device checked the owner (a face, a finger, the device's code). The
public half is installed for the gate by root. A process of the owner's
user has neither the private half nor a way to write the public half, so
it cannot make the proof.

This module is pure: verify() takes what the browser returned
(WebAuthn's assertion), the challenge the gate gave, and the installed
keys, and says which key signed it, or why none did. The gate holds the
challenge and what it stands for (which draft, which reviewed content).

Only ES256 keys (P-256, SHA-256): the algorithm every platform passkey
offers. The signature check is the `cryptography` package's, from the
system's own package, never a user's.
"""
from __future__ import annotations

import base64
import hashlib
import json
from typing import Optional
try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401

FLAG_USER_PRESENT = 0x01
FLAG_USER_VERIFIED = 0x04


class ProofError(Exception):
    """The assertion is not a proof. The message is plain words."""


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def un_b64u(text) -> bytes:
    if not isinstance(text, str) or not text or len(text) > 8192:
        raise ProofError("a part of the proof is missing")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        raise ProofError("a part of the proof is not readable") from None


def code_of(public_key_b64: str) -> str:
    """The short code of a public key, shown on the device that made it and
    by the installer, so the owner sees that root installs the key the
    device made: XXXX-XXXX from the key's SHA-256."""
    digest = hashlib.sha256(un_b64u(public_key_b64)).hexdigest().upper()
    return f"{digest[:4]}-{digest[4:8]}"


def clean_key(entry) -> Optional[dict]:
    """One installed key as the gate uses it, or None for an entry that is
    not one: {"id", "public_key" (SPKI DER, base64url), "rp_id", "origin",
    "name"}."""
    if not isinstance(entry, dict):
        return None
    out = {k: entry.get(k) for k in ("id", "public_key", "rp_id", "origin")}
    if not all(isinstance(v, str) and v and len(v) < 4096 for v in out.values()):
        return None
    if not out["origin"].startswith("https://"):
        return None
    out["name"] = str(entry.get("name") or "")[:80]
    return out


def load_keys(text: str) -> list[dict]:
    """The installed keys in the text of the gate's passkey file. An entry
    that is not a key is left out. ProofError for a text that is damaged, or
    that has entries and no key: it does not say that none is installed."""
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        doc = None
    held = doc.get("keys") if isinstance(doc, dict) else None
    keys = [k for k in (clean_key(e) for e in held) if k] if isinstance(held, list) else []
    if not isinstance(held, list) or (held and not keys):
        raise ProofError("the passkey file is damaged")
    return keys


def _verify_es256(public_key_b64: str, signature: bytes, signed: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    try:
        key = serialization.load_der_public_key(un_b64u(public_key_b64))
    except Exception:
        return False
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        return False
    try:
        key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False
    except Exception:
        return False


def verify(assertion, challenge: str, keys: list[dict]) -> dict:
    """The installed key that signed `assertion` for `challenge`, or
    ProofError. `assertion` is {"id", "authenticator_data",
    "client_data_json", "signature"}, each base64url, as the browser
    returned them.

    Checked: the key is an installed one; the browser says this was a
    sign-in answer to this very challenge, made on the address the key was
    registered for; the device says the same address, that a person was
    there and that it checked who; and the signature over all of that is
    the key's."""
    if not isinstance(assertion, dict):
        raise ProofError("no proof was sent")
    key = next((k for k in keys if k["id"] == assertion.get("id")), None)
    if key is None:
        raise ProofError("this passkey is not installed for the gate")
    client_raw = un_b64u(assertion.get("client_data_json"))
    auth = un_b64u(assertion.get("authenticator_data"))
    signature = un_b64u(assertion.get("signature"))
    try:
        client = json.loads(client_raw)
    except ValueError:
        raise ProofError("the browser's part of the proof is not readable") from None
    if not isinstance(client, dict) or client.get("type") != "webauthn.get":
        raise ProofError("the proof is not an answer to a sign-in request")
    if client.get("challenge") != challenge:
        raise ProofError("the proof answers another request")
    if client.get("origin") != key["origin"]:
        raise ProofError("the proof was made on another address than the passkey's")
    if client.get("crossOrigin") is True:
        raise ProofError("the proof was made inside another site's page")
    if len(auth) < 37:
        raise ProofError("the device's part of the proof is too short")
    if auth[:32] != hashlib.sha256(key["rp_id"].encode("utf-8")).digest():
        raise ProofError("the device made the proof for another address")
    flags = auth[32]
    if not flags & FLAG_USER_PRESENT or not flags & FLAG_USER_VERIFIED:
        raise ProofError("the device did not check that it was you")
    if not _verify_es256(key["public_key"], signature, auth + hashlib.sha256(client_raw).digest()):
        raise ProofError("the signature is not this passkey's")
    return key
