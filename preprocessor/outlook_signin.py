#!/usr/bin/env python3
"""Outlook signs in again from the chat: a card the owner taps, a link the
owner opens on a phone, and the address the browser lands on, pasted back.

Why it exists. The person an install serves may have no terminal. When the
Outlook sign-in can no longer renew, `python3 preprocessor/graph_client.py`
at Tacitus's computer was the only way back. Google's sign-ins come from
the chat already (google_signin.py); this is Outlook's, on the same
pattern: Microsoft's authorization-code flow with PKCE on the loopback
redirect the app registers. A phone cannot reach that address, so the
browser shows a page that does not load, with the one-time code in its
address. The owner pastes the address into the chat, and the bot trades
the code with the PKCE verifier it kept owner-private.

Who may start one (docs/security-model.md, Gated actions). Only the owner's tap
on the bot's own :lock: card, by the confirmation the Send buttons use:

    `connect Outlook`   the owner's own message (or the status light's
                        "Sign in again", which says it) asks for the card;
                        it starts nothing
    the tap on Sign in  the bot checks the clicker is the owner, claims the
                        card once (claim_card), mints a one-time token at
                        that moment (graph_actions.py request-confirm,
                        action `outlook_sign_in`, bound to the card's
                        nonce) and runs `begin` with it on stdin
    begin               consumes the token and the claimed card, reads the
                        account the owner's MSAL cache already holds and
                        asks Microsoft for the link (login_hint that
                        account); the flow, its verifier and its nonce wait
                        owner-private for LINK_TTL_S
    the pasted address  `finish` claims the link by renaming its record
                        (one paste wins, a second finds it used), trades
                        the code into a cache of its own, and merges that
                        into the owner's cache under the cache lock, with
                        graph_client's owner checks, only when the account
                        that signed in is the one the cache held; then it
                        records the time and an audit line

So no text starts a sign-in: a message asks for a card, and an address
completes only a link the owner's tap began, for a state whose verifier
lies in the owner-private directory. There is no staged file for it (the
resident's space never asks for one), the mail mediator has no verb of
it, the model lanes' deny list names this file, and every step refuses a
process that is not the owner's (owner_trust.is_owner_process). A code
from a sign-in as another account, or for a link someone else opened, is
refused and saves nothing. An address whose state is no link this module
made gets a warning not to go on with that link, and no reader that
hands chat text to a model keeps a pasted address's code
(signin_addresses.py).

Where the Graph gate holds the sign-in (graph_gate_client.on()), the
owner holds no Microsoft token. Where root turned the gate's sign-in from
the chat on (its `info` names "signin"; off by default), the gate makes
the sign-in (graph_gate_signin.py) and this module only relays: the card
names the account the gate's cache holds, the tap's token is minted and
kept by the gate (request-confirm asks it, gate_token), `begin` spends it
at the gate and puts the gate's link on the card, and `finish` hands the
pasted address's query to the gate, which claims the link, trades the
code with the verifier it kept, checks the account and keeps the sign-in.
The link records here hold the card and the time, never a flow. The
owner's own sign-in never runs where root installed the gate, even in a
process whose EA_GRAPH_GATE_MARKER (a test hook) turns on() off: each step
also reads the root marker at its fixed path (gate_installed).

Where it does not apply, the reply says what does:
  - the Graph gate holds the sign-in and makes none from the chat (off, or
    a gate older than that): the gate's own step on the computer
    (docs/security-model.md, The Graph gate);
  - the cache (the owner's, or the gate's) holds no account yet: the
    first sign-in is done at the computer, so there is an account to bind
    the chat sign-in to.

What never leaves the owner's side: the token and the cache (written by
graph_client.merge_cache_file with the owner checks), the PKCE verifier
and the nonce (owner-private, 0600), and the code (on stdin, never on a
command line or in a log). The audit log (`outlook-signin.log` in the
owner's log folder) has the time, the step and whether the account was
the expected one.

Usage (the bot runs these as the owner; the request comes on stdin):
    python3 preprocessor/outlook_signin.py check
    python3 preprocessor/outlook_signin.py begin   < {"token": ..., "nonce": ..., "card": {...}}
    python3 preprocessor/outlook_signin.py finish  < the pasted text
Each prints one JSON object: {"status": ..., "text": <the chat line>, ...}.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
try:
    import brand as _brand
    import graph_gate_signin as _gs
    import owner_trust as _owner_trust
    import signin_addresses as _addresses
except ModuleNotFoundError:  # imported as preprocessor.outlook_signin
    from preprocessor import brand as _brand
    from preprocessor import graph_gate_signin as _gs
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import signin_addresses as _addresses

# How long a link's flow waits for its pasted address. Microsoft's code
# lives about ten minutes after the owner approves.
LINK_TTL_S = 15 * 60
# How long a posted card takes its one tap.
CARD_TTL_S = 24 * 3600
# The one-time token's action (graph_actions.py request-confirm).
TOKEN_ACTION = "outlook_sign_in"
SUBDIR = "outlook-signin"
CARDS_FILE = "cards.json"
SIGNED_IN_FILE = "signed-in.json"
AUDIT_LOG = "outlook-signin.log"
STATE_PREFIX = _gs.STATE_PREFIX
GATE_STEP = "sudo bash deploy/enable-graph-gate.sh --sign-in"
FIRST_STEP = "python3 preprocessor/graph_client.py"
# What Microsoft's error carries when the registration lacks the redirect
# the chat's sign-in uses (a reason code, or the error's own name), and the
# two ways out.
REDIRECT_CODES = ("AADSTS50011", "redirect_uri_mismatch")
REDIRECT_FIX = (f"sign in on the computer with `{FIRST_STEP}`, or add `http://localhost` under the "
                "registration's Mobile and desktop applications platform (docs/AUTHENTICATION.md, "
                "Option B).")

# The owner's command: "connect Outlook", "reconnect my Outlook", "sign in
# to Outlook again".
COMMAND_RE = re.compile(
    r"^\s*(?:(?:re)?connect\s+(?:my\s+)?outlook|sign\s+in\s+(?:to\s+)?(?:my\s+)?outlook)"
    r"(?:\s+again)?\s*[.!]?\s*$", re.I)
_NONCE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{15,63}")
_STATE_RE = re.compile(re.escape(STATE_PREFIX) + r"[A-Za-z0-9_-]{20,64}")

# The identity provider's HTTP client for MSAL: None is graph_client's. Only
# code in this process sets it (the tests' fake endpoint); nothing read
# from a file or the environment does.
_HTTP_CLIENT = None


def _product() -> str:
    return _brand.product()


def _again() -> str:
    return "Say `connect Outlook` for a new one."


class Refused(Exception):
    """A step that cannot go on; `text` is the chat line."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


# ── what a message is ────────────────────────────────────────────────

def parse_command(text: str) -> bool:
    """Whether `text` is the owner's `connect Outlook`."""
    return bool(COMMAND_RE.match(text or ""))


def find_redirect(text: str) -> dict | None:
    """The query of the first sign-in address in `text` (with or without
    its scheme, signin_addresses.py) that carries an Outlook state, as
    {name: first value}; None when there is none."""
    return next((q for q in _addresses.queries(text)
                 if str(q.get("state") or "").startswith(STATE_PREFIX)), None)


def owns_redirect(text: str) -> bool:
    """A pasted address this module answers: its state is one of the
    links it makes (live or not; finish says which)."""
    return find_redirect(text) is not None


# ── where it keeps things (all owner-private) ────────────────────────

def _base(private: Path | None = None) -> Path:
    return Path(private or _owner_trust.private_dir()) / SUBDIR


def _dir() -> Path:
    """The owner-private folder, made 0700 when missing (in the private
    directory the install made); refused when it fails the owner checks."""
    d = _base()
    d.mkdir(mode=0o700, exist_ok=True)
    _owner_trust.check_owner_dir(d)
    return d


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(_owner_trust.read_owner_file(path))
    except (FileNotFoundError, ValueError, OSError, _owner_trust.OwnerTrustError):
        return None
    return data if isinstance(data, dict) else None


def audit(event: str, **fields) -> None:
    """One line in the owner's audit log: the time, the step and plain
    facts. Never a code, a link or a token."""
    try:
        try:
            from log_paths import owner_log
        except ModuleNotFoundError:
            from preprocessor.log_paths import owner_log
        line = json.dumps({"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                           "event": event, **fields}, sort_keys=True)
        fd = os.open(owner_log(AUDIT_LOG), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW,
                     0o600)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as e:  # noqa: BLE001 - the step's own answer stands
        print(f"outlook_signin: audit line not written: {type(e).__name__}", file=sys.stderr)


# ── the card's one tap ───────────────────────────────────────────────

def _cards_update(fn) -> None:
    def change(old: str) -> str:
        try:
            cards = json.loads(old or "{}")
        except ValueError:
            cards = {}
        cards = cards if isinstance(cards, dict) else {}
        now = time.time()
        cards = {k: v for k, v in cards.items()
                 if isinstance(v, dict) and isinstance(v.get("at"), (int, float))
                 and now - v["at"] < 2 * CARD_TTL_S}
        fn(cards, now)
        return json.dumps(cards, indent=1)
    _owner_trust.update_owner_file(_dir() / CARDS_FILE, change)


def new_card() -> str:
    """A nonce for one new card, recorded live. Never starts with '-', so
    no command line reads it as a flag."""
    nonce = secrets.token_urlsafe(18)
    while not _NONCE_RE.fullmatch(nonce):
        nonce = secrets.token_urlsafe(18)
    _cards_update(lambda cards, now: cards.__setitem__(nonce, {"state": "live", "at": now}))
    return nonce


def _move(nonce: str, want: str, to: str) -> str:
    """Move the card from `want` to `to` under the lock. Returns "ok", or
    why not: "used", "cancelled", "expired", "unknown"."""
    out = ["unknown"]

    def fn(cards, now):
        row = cards.get(nonce) if _NONCE_RE.fullmatch(nonce or "") else None
        if not row:
            return
        if now - row["at"] > CARD_TTL_S:
            out[0] = "expired"
        elif row.get("state") == want:
            row.update(state=to, changed=now)
            out[0] = "ok"
        else:
            out[0] = "cancelled" if row.get("state") == "cancelled" else "used"
    _cards_update(fn)
    return out[0]


def claim_card(nonce: str) -> str:
    """The tap's claim: "ok" once for a live card younger than CARD_TTL_S,
    else why not. A second tap, a redelivered one or one after a restart
    finds the card claimed."""
    return _move(nonce, "live", "claimed")


def drop_card(nonce: str) -> str:
    """Cancel: "ok" when the card was still live."""
    return _move(nonce, "live", "cancelled")


# ── the light and the sentinel ───────────────────────────────────────

def _gate():
    try:
        import graph_gate_client as gate
    except ModuleNotFoundError:
        from preprocessor import graph_gate_client as gate
    return gate


def gate_on() -> bool:
    return _gate().on()


def gate_signin() -> dict | None:
    """Where the gate holds the sign-in: its sign-in from the chat
    ({"version", "account"}), or None where root has not turned it on, the
    gate is older than that, or it does not answer."""
    try:
        return _gate().signin()
    except Exception:  # noqa: BLE001 - a gate that cannot say has none
        return None


def _gate_line() -> str:
    return (f"On this computer the Graph gate holds the Outlook sign-in, so it is renewed on the "
            f"computer: `{GATE_STEP}` (docs/security-model.md, The Graph gate). If someone set "
            f"{_product()} up for you, ask them.")


def _gate_first_line() -> str:
    return (f":information_source: The Graph gate holds no Outlook sign-in to renew yet. The first "
            f"one is done on the computer: `{GATE_STEP}` (docs/security-model.md, The Graph gate). If "
            f"someone set {_product()} up for you, ask them.")


def gate_installed() -> bool:
    """Whether root installed the gate on this machine: its marker at the
    fixed path, whatever the environment tells gate_on(). The owner's own
    sign-in never runs then. gate_on() honours EA_GRAPH_GATE_MARKER, a test
    hook, and an owner process with it pointed elsewhere would otherwise
    take the owner's path on a gate install, with a token outside the
    gate. A gate module that cannot say counts as installed."""
    try:
        return bool(_gate().installed())
    except Exception:  # noqa: BLE001 - refuse rather than guess
        return True


def available() -> tuple[bool, str]:
    """(whether this install signs in to Outlook again from the chat, the
    chat line when it does not). Cheap: no cache is read; where the gate
    holds the sign-in, its `info` (kept a minute) says whether it makes
    one. Where root installed the gate but this process does not ask it,
    the owner's own sign-in is refused all the same."""
    if gate_on():
        if gate_signin() is None:
            return False, ":information_source: " + _gate_line()
    elif gate_installed():
        return False, ":information_source: " + _gate_line()
    return True, ""


def gate_token(nonce: str) -> str:
    """The tap's one-time token where the gate makes the sign-in: minted
    and kept by the gate, bound to the card's nonce and the action, and
    stored by request-confirm in the owner's store too, so `begin` checks
    it on both sides. "" where no gate makes it (the owner's store alone
    mints it then)."""
    if not (_NONCE_RE.fullmatch(nonce or "") and gate_on() and gate_signin() is not None):
        return ""
    return _gate().signin_confirm(TOKEN_ACTION, nonce)


def signed_in_at(private: Path | None = None) -> float | None:
    """When the last chat sign-in saved its account, from the owner-private
    record; None when there is none or it fails the owner checks."""
    rec = _read_json(_base(private) / SIGNED_IN_FILE)
    try:
        at = float((rec or {}).get("at") or 0)
    except (TypeError, ValueError):
        return None
    return at if at > 0 else None


# ── the steps (owner processes only) ─────────────────────────────────

def _require_owner() -> None:
    if not _owner_trust.is_owner_process():
        raise Refused(":x: Only the bot, as the owner, signs in to Outlook from the chat. "
                      "Nothing was started.")


def _on_path() -> None:
    """graph_client and graph_actions import their siblings by bare name."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)


def _graph():
    """graph_client, loaded only in a step that runs as the owner: it reads
    the token cache as it loads."""
    _on_path()
    import graph_client as gc
    return gc


def _app(gc, cache):
    extra = {"http_client": _HTTP_CLIENT} if _HTTP_CLIENT is not None else {}
    return gc._build_app(gc.WELL_KNOWN_CLIENTS[0][1], cache=cache, **extra)


def _redirect_uri(gc) -> str:
    """The redirect the app registers: GRAPH_REDIRECT_URI (the Web
    platform) for a confidential client, else http://localhost:<port>,
    whose port Entra ignores for a public client."""
    return gc.GRAPH_REDIRECT_URI if gc._use_confidential() else gc._published_redirect_uri()


def _expected(cache) -> dict:
    """The account the owner's cache holds, the first as graph_client's
    silent sign-in takes it: the one a chat sign-in must be. Read from the
    cache itself, with no call to Microsoft."""
    import msal
    lookup = getattr(cache, "search", None) or cache.find  # find: msal before search
    accounts = [a for a in lookup(msal.TokenCache.CredentialType.ACCOUNT)
                if isinstance(a, dict) and a.get("home_account_id")]
    if not accounts:
        raise Refused(f":information_source: {_product()} has no Outlook sign-in to renew yet. The "
                      f"first one is done on its computer: `{FIRST_STEP}` (docs/AUTHENTICATION.md). "
                      f"If someone set {_product()} up for you, ask them.")
    a = accounts[0]
    return {"home_account_id": str(a["home_account_id"]), "username": str(a.get("username") or "")}


def check() -> dict:
    """Whether a card can lead anywhere, and the account it signs in."""
    _require_owner()
    ok, why = available()
    if not ok:
        raise Refused(why)
    if gate_on():
        account = str((gate_signin() or {}).get("account") or "")
        if not account:
            raise Refused(_gate_first_line())
        return {"status": "ok", "account": account}
    return {"status": "ok", "account": _expected(_graph()._load_cache())["username"]}


def _consume_token(token: str, nonce: str) -> bool:
    """Take the tap's one-time token from the store the Send button's
    tokens live in (graph_actions, owner-private); True once."""
    _on_path()
    import graph_actions as ga
    try:
        return ga._validate_and_consume_token(token, TOKEN_ACTION, nonce) is not None
    except Exception:  # noqa: BLE001 - a store that cannot be read confirms nothing
        return False


def card_lines(account: str) -> list[str]:
    """What the :lock: card says above Sign in and Cancel."""
    return [f"This renews the Outlook sign-in that {_product()} uses to read your mail and "
            "write drafts.",
            f"Tap Sign in, and a Microsoft link takes this card's place. Sign in there as "
            f"{account}; a sign-in as another account is refused.",
            "Nothing starts until you tap Sign in."]


def registration_note(gc) -> str:
    """What to say beside the link when the install's own app registration
    may have no redirect for the chat: GRAPH_AUTH_METHOD=device_code names
    the terminal's device-code sign-in, which needs none (docs/
    AUTHENTICATION.md, Option B). The published app and any other method
    register the redirect, so they get no note."""
    if gc.CLIENT_PATH == "published" or gc.GRAPH_AUTH_METHOD != "device_code":
        return ""
    return ("This Outlook registration is set up for the computer's sign-in alone, so it may have no "
            f"redirect for this chat. If Microsoft shows AADSTS50011, it cannot sign in from the "
            f"chat: {REDIRECT_FIX}")


def link_text(account: str, url: str, note: str = "") -> str:
    """The card's line once the tap began the sign-in: the link and two
    steps. The bot replaces it when the sign-in ends or the link expires."""
    return "\n".join([
        f":key: *Sign in to Outlook as {account}*",
        f"1. Open this link and sign in as {account}: {url}",
        "2. Your browser then opens a page that does not load. That is expected. Copy the whole "
        "address from the address bar and paste it in this chat.",
        f"The link works once, for {LINK_TTL_S // 60} minutes. A sign-in as another account is "
        "refused.",
        *([note] if note else []),
    ])


def expired_text() -> str:
    return (f":hourglass: This Outlook sign-in link expired, and nothing changed. "
            f"{_again()}")


def begin(request: dict) -> dict:
    """After the owner's tap: take the tap's token and the claimed card,
    then ask Microsoft for the link. Nothing reaches Microsoft before both
    checks pass."""
    _require_owner()
    ok, why = available()
    if not ok:
        raise Refused(why)
    nonce = str(request.get("nonce") or "")
    token = str(request.get("token") or "")
    if not (_NONCE_RE.fullmatch(nonce) and token and _consume_token(token, nonce)):
        audit("refused", step="begin", why="no confirmation")
        raise Refused(":x: This tap could not be confirmed, so no sign-in started. " + _again())
    if _move(nonce, "claimed", "begun") != "ok":
        audit("refused", step="begin", why="card not claimed")
        raise Refused(":x: This card was used already, so no second sign-in started. " + _again())
    if gate_on():
        return _gate_begin(token, nonce, request)
    gc = _graph()
    cache = gc._load_cache()
    want = _expected(cache)
    state = STATE_PREFIX + secrets.token_urlsafe(24)
    try:
        app = _app(gc, cache)
        redirect = _redirect_uri(gc)
        with warnings.catch_warnings():
            # The code must come back in the address the owner pastes, so
            # the response is a query, not the form post MSAL suggests.
            warnings.simplefilter("ignore", UserWarning)
            flow = app.initiate_auth_code_flow(gc._effective_scopes(), redirect_uri=redirect,
                                               state=state, login_hint=want["username"] or None)
    except Exception as e:  # noqa: BLE001 - MSAL's and the discovery's errors
        audit("refused", step="begin", why=type(e).__name__)
        raise Refused(f":x: Microsoft did not give a sign-in link ({type(e).__name__}). "
                      "Try again in a minute.") from None
    if "auth_uri" not in flow or flow.get("state") != state:
        raise Refused(":x: Microsoft did not give a sign-in link. Try again in a minute.")
    now = _link_record(state, nonce, want["username"], request, flow=flow,
                       home_account_id=want["home_account_id"])
    audit("link", nonce=nonce[:6])
    return {"status": "link", "state": state, "account": want["username"],
            "expires_at": now + LINK_TTL_S,
            "text": link_text(want["username"], flow["auth_uri"], registration_note(gc))}


def _link_record(state: str, nonce: str, account: str, request: dict, **extra) -> float:
    """Write a link's owner-private record (the card it sits on, its time,
    its account, and `extra`); returns the time."""
    now = time.time()
    card = request.get("card") if isinstance(request.get("card"), dict) else {}
    record = {"state": state, "created": now, "nonce": nonce, "username": account, **extra,
              "card": {"channel": str(card.get("channel") or ""), "id": str(card.get("id") or "")}}
    _owner_trust.write_owner_file(_dir() / f"{state}.json", json.dumps(record))
    _prune()
    return now


def _gate_begin_words(reason: str) -> str:
    """The chat's line for the gate's refusal of a begin."""
    if reason == "no_account":
        return _gate_first_line()
    if reason == "no_confirmation":
        return ":x: This tap could not be confirmed, so no sign-in started. " + _again()
    if reason == "busy":
        return (f":x: Too many Outlook sign-in links are open, so no new one started. Try again in "
                f"{LINK_TTL_S // 60} minutes.")
    if reason == "provider":
        return ":x: Microsoft did not give a sign-in link. Try again in a minute."
    return (f":x: The Graph gate did not make a sign-in link ({_gs.plain(reason or 'no reason', 40)}), "
            f"and nothing changed. On the computer: `{GATE_STEP}`.")


def _gate_begin(token: str, nonce: str, request: dict) -> dict:
    """begin where the gate holds the sign-in: the gate spends the tap's
    token (its own, minted at the tap) and makes the link; the record here
    keeps the card and the time, never a flow."""
    gate = _gate()
    try:
        ans = gate.signin_begin(token, nonce, TOKEN_ACTION)
    except Exception as e:  # noqa: BLE001 - requests' connection errors
        audit("refused", step="begin", why=f"gate: {type(e).__name__}", gate=True)
        raise Refused(":x: The Graph gate did not answer, so no sign-in started. Try again in a "
                      "minute.") from None
    if not ans.get("ok"):
        reason = str(ans.get("reason") or "")
        audit("refused", step="begin", why=_gs.plain(reason or ans.get("why") or "gate", 40), gate=True)
        raise Refused(_gate_begin_words(reason))
    state, uri = str(ans.get("state") or ""), str(ans.get("auth_uri") or "")
    account = re.sub(r"[^A-Za-z0-9@._+-]", "", str(ans.get("account") or ""))[:120]
    parts = urlsplit(uri)
    if not (_STATE_RE.fullmatch(state) and parts.scheme == "https" and parts.hostname == _gs.LOGIN_HOST):
        audit("refused", step="begin", why="gate link", gate=True)
        raise Refused(":x: The Graph gate gave no usable sign-in link. Try again in a minute.")
    now = _link_record(state, nonce, account, request, gate=True)
    audit("link", nonce=nonce[:6], gate=True)
    return {"status": "link", "state": state, "account": account,
            "expires_at": now + LINK_TTL_S, "text": link_text(account, uri)}


def _take(state: str, mark: str) -> dict | None:
    """Claim a link's record for one end, `mark` ("used" or "expired"):
    its file is renamed to `<state>.<mark>` first, in the checked folder,
    so of two pastes (or a paste and the expiry) one rename wins and the
    other finds the file gone. The winner gets the record, read from its
    new name, which then keeps only the end it came to (no flow, no
    verifier). None when the link was not waiting. A gate's link
    (`"gate": true`) has no flow here: the gate holds it."""
    if not _STATE_RE.fullmatch(state or "") or mark not in ("used", "expired"):
        return None
    d = _dir()
    try:
        with _owner_trust.open_owner_dir(d) as dfd:
            os.rename(f"{state}.json", f"{state}.{mark}", src_dir_fd=dfd, dst_dir_fd=dfd)
    except (FileNotFoundError, _owner_trust.OwnerTrustError):
        return None
    rec = _read_json(d / f"{state}.{mark}")
    try:
        _owner_trust.write_owner_file(d / f"{state}.{mark}", json.dumps({"state": state, mark: time.time()}))
    except (OSError, _owner_trust.OwnerTrustError):
        # No flow or verifier stays on disk: the mark goes with it.
        try:
            (d / f"{state}.{mark}").unlink()
        except OSError:
            pass
    if not rec or rec.get("state") != state or not (isinstance(rec.get("flow"), dict)
                                                    or rec.get("gate") is True):
        return {}
    return rec


def _ended(state: str) -> str:
    """How a link that no longer waits ended: "used", "expired", or ""
    when this module never made it (or forgot it long ago)."""
    if not _STATE_RE.fullmatch(state or ""):
        return ""
    for mark in ("used", "expired"):
        if (_dir() / f"{state}.{mark}").exists():
            return mark
    return ""


def drop_link(state: str) -> bool:
    """The bot's expiry: forget a link no address came back for. True when
    it still waited (then the card loses the link); False when a paste
    took it first."""
    return _take(state, "expired") is not None


def drop_expired_links() -> list[dict]:
    """The links the bot's own timer no longer watches: each one still
    waiting more than LINK_TTL_S (and the timer's five seconds) after its
    record was made, dropped as drop_link drops one. A bot that restarted
    meanwhile lost its timers, so its cards still show the link. Returns
    {"channel", "id"} for each such link's card, to take the link off."""
    cutoff = time.time() - LINK_TTL_S - 10
    out = []
    try:
        names = sorted(p.name for p in _dir().glob(STATE_PREFIX + "*.json"))
    except (OSError, _owner_trust.OwnerTrustError):
        return out
    for name in names:
        state = name[:-len(".json")]
        rec = _read_json(_dir() / name)
        if not rec or rec.get("state") != state or not isinstance(rec.get("created"), (int, float)) \
                or rec["created"] > cutoff:
            continue
        taken = _take(state, "expired")
        card = (taken or {}).get("card") if isinstance((taken or {}).get("card"), dict) else {}
        if card.get("channel") and card.get("id"):
            out.append({"channel": str(card["channel"]), "id": str(card["id"])})
    return out


def _prune() -> None:
    """Forget links long past their time (twice LINK_TTL_S, so the bot's
    own expiry, at LINK_TTL_S, still finds each one it watches), and their
    end marks."""
    cutoff = time.time() - 2 * LINK_TTL_S
    try:
        for path in _dir().glob(STATE_PREFIX + "*"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass
    except OSError:
        pass


# The account checks the gate makes too (graph_gate_signin.py).
_home_id = _gs.home_id
_same_account = _gs.same_account


def _refusal(result: dict) -> str:
    """Microsoft's refusal in one plain line, with the next step where its
    code names one (graph_client._PUBLISHED_ERRORS)."""
    gc = _graph()
    err = f"{result.get('error', '')}: {result.get('error_description', '')}"
    if any(code in err for code in REDIRECT_CODES):
        return ("Microsoft refused the sign-in: this app registration has no redirect for a sign-in "
                f"from the chat, so it cannot sign in here. {REDIRECT_FIX}")
    if "invalid_grant" in err:
        return ("Microsoft refused that sign-in address: it works only once, and only for about "
                "ten minutes. " + _again())
    for codes, fix in gc._PUBLISHED_ERRORS:
        if any(code in err for code in codes):
            return f"Microsoft refused the sign-in: {fix}."
    # A pasted address carries this text, so the chat gets plain words
    # only: no link, mention or markup.
    line = re.sub(r"[^A-Za-z0-9 .,:;'_-]", " ",
                  str(result.get("error_description") or result.get("error") or ""))
    line = " ".join(line.split())
    return f"Microsoft refused the sign-in ({line[:160] or 'no reason given'}). " + _again()


def finish(text: str) -> dict:
    """Trade the code in a pasted address, then save the cache only for
    the account the link was made for. Returns {"status": "ok"|"error",
    "text"}, and "card", the card the link sits on, only to the paste that
    claimed the link: a second paste of it, or one after its expiry, never
    changes the card. An address whose state is no link this module made
    gets the warning (signin_addresses.unmatched_text)."""
    _require_owner()
    q = find_redirect(text)
    if not q:
        raise Refused(":x: That message holds no Outlook sign-in address.")
    state = str(q.get("state") or "")
    rec = _take(state, "used")  # one use, whatever comes next
    if rec is None:
        ended = _ended(state)
        audit("refused", step="finish", why=f"link {ended}" if ended else "not a link I sent")
        if ended == "used":
            return {"status": "error", "text": ":information_source: That sign-in address was used "
                                               "already, so nothing more changed."}
        if ended == "expired":
            return {"status": "error", "text": f":x: That sign-in link is more than {LINK_TTL_S // 60} "
                                               "minutes old, so its address no longer works, and "
                                               "nothing changed. " + _again()}
        return {"status": "error", "text": _addresses.unmatched_text()}
    out = {"card": rec.get("card") or {}, "account": rec.get("username") or ""}

    def refused(line: str, why: str) -> dict:
        audit("refused", step="finish", why=why)
        return {**out, "status": "error", "text": ":x: " + line}

    try:
        age = time.time() - float(rec.get("created") or 0)
    except (TypeError, ValueError):
        age = -1
    if not rec or not 0 <= age <= LINK_TTL_S:
        return refused(f"That sign-in link is more than {LINK_TTL_S // 60} minutes old, so its "
                       "address no longer works, and nothing changed. " + _again(), "expired")
    if rec.get("gate") is True:
        return _gate_finish(q, out, refused)

    if q.get("error") or not q.get("code"):
        if q.get("error") == "access_denied":
            return refused("The sign-in did not finish: you did not allow the access. " + _again(),
                           "access_denied")
        return refused(_refusal({"error": q.get("error") or "no code",
                                 "error_description": q.get("error_description") or ""}),
                       str(q.get("error") or "no code")[:40])
    if gate_on() or gate_installed():
        return refused("The Graph gate holds the Outlook sign-in now, so this link saves nothing, and "
                       "nothing changed. " + _again(), "gate on" if gate_on() else "gate installed")
    gc = _graph()
    import msal
    # The code is traded into a cache of its own, with no lock held while
    # Microsoft answers; only the account the link was made for is then
    # merged into the owner's cache, under the lock its writers take.
    fresh = msal.SerializableTokenCache()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            result = _app(gc, fresh).acquire_token_by_auth_code_flow(rec["flow"], q)
    except Exception as e:  # noqa: BLE001 - a state MSAL refuses, the network
        return refused(f"The sign-in did not finish ({type(e).__name__}). " + _again(),
                       type(e).__name__)
    if "access_token" not in result:
        return refused(_refusal(result), str(result.get("error") or "no token")[:40])
    if not _same_account(rec, result):
        got = re.sub(r"[^A-Za-z0-9@._+-]", "",
                     str((result.get("id_token_claims") or {}).get("preferred_username") or ""))[:120]
        got = got or "another account"
        return refused(f"You signed in as {got}, not {rec.get('username') or 'the account I use'}. "
                       f"{_product()} keeps the sign-in it had, and nothing changed. Say `connect "
                       f"Outlook` and sign in as {rec.get('username') or 'that account'}.",
                       "another account")
    gc.merge_cache_file(fresh.serialize())
    return _signed_in(out, account=_gs.account_hash(result))


def _signed_in(out: dict, **fields) -> dict:
    """The record the status light and the sentinel read, the audit line
    and the chat's line, once a sign-in is saved."""
    _owner_trust.write_owner_file(_dir() / SIGNED_IN_FILE, json.dumps({"at": time.time()}))
    audit("signed_in", **fields)
    return {**out, "status": "ok",
            "text": f":white_check_mark: Outlook is signed in again as {out['account']}. "
                    f"{_product()} reads your mail and writes drafts again."}


def _gate_finish(q: dict, out: dict, refused) -> dict:
    """finish where the gate made the link: the pasted address's query
    goes to the gate, which claims its link, trades the code with the
    verifier it kept, checks the account and keeps the sign-in. Each
    answer is a reason code, said here in plain words."""
    if not gate_on():
        return refused("The Graph gate no longer holds the Outlook sign-in, so this link saves "
                       "nothing, and nothing changed. " + _again(), "gate off")
    gate = _gate()
    try:
        ans = gate.signin_finish(_gs.clean_query(q))
    except Exception as e:  # noqa: BLE001 - requests' connection errors
        import requests
        if isinstance(e, requests.exceptions.Timeout):
            # The gate gives up on a trade, and keeps nothing after, well
            # before this wait ends (graph_gate_signin.FINISH_DEADLINE_S).
            return refused("The Graph gate did not answer in time, so the sign-in did not finish, "
                           "and nothing changed. " + _again(), "gate: timeout")
        return refused("The Graph gate stopped answering, so I cannot tell whether the sign-in "
                       "finished. If mail still fails, say `connect Outlook` for a new link.",
                       f"gate: {type(e).__name__}")
    reason = str(ans.get("reason") or "")
    if ans.get("ok") and reason == "signed_in":
        return _signed_in(out, gate=True)
    account = out["account"] or "the account I use"
    if reason == "unknown":
        return refused("That sign-in link is no longer waiting at the Graph gate (it restarted, or "
                       "the link was used), and nothing changed. " + _again(), "gate: unknown")
    if reason == "expired":
        return refused(f"That sign-in link is more than {LINK_TTL_S // 60} minutes old, so its "
                       "address no longer works, and nothing changed. " + _again(), "expired")
    if reason == "access_denied":
        return refused("The sign-in did not finish: you did not allow the access. " + _again(),
                       "access_denied")
    if reason == "provider":
        return refused(_refusal({"error": _gs.plain(ans.get("error"), 40),
                                 "error_description": _gs.plain(ans.get("detail"))}),
                       _gs.plain(ans.get("error") or "provider", 40))
    if reason == "trade_failed":
        return refused(f"The sign-in did not finish ({_gs.plain(ans.get('detail'), 40) or 'no reason'}). "
                       + _again(), "trade_failed")
    if reason == "another_account":
        got = re.sub(r"[^A-Za-z0-9@._+-]", "", str(ans.get("got") or ""))[:120] or "another account"
        return refused(f"You signed in as {got}, not {account}. {_product()} keeps the sign-in it "
                       f"had, and nothing changed. Say `connect Outlook` and sign in as {account}.",
                       "another account")
    if reason in ("log", "save_failed"):
        return refused("The Graph gate could not record or keep the sign-in, so nothing changed. "
                       "Try again in a minute.", f"gate: {reason}")
    return refused(f"The Graph gate did not finish the sign-in ({_gs.plain(reason or 'no reason', 40)}), "
                   f"and nothing changed. " + _again(), f"gate: {_gs.plain(reason, 40)}")


# ── command line (the bot's subprocess) ──────────────────────────────

def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    verb = argv[0] if argv else ""
    if verb not in ("check", "begin", "finish") or len(argv) != 1:
        print(json.dumps({"status": "error", "text": "usage: outlook_signin.py check|begin|finish "
                                                     "(the request on stdin)"}))
        return 2
    try:
        if verb == "check":
            out = check()
        elif verb == "begin":
            try:
                request = json.loads(sys.stdin.read() or "{}")
            except ValueError:
                request = {}
            out = begin(request if isinstance(request, dict) else {})
        else:
            out = finish(sys.stdin.read())
    except Refused as e:
        out = {"status": "error", "text": e.text}
    except Exception as e:  # noqa: BLE001 - one plain line, never the request
        out = {"status": "error",
               "text": f":x: The Outlook sign-in failed on this machine ({type(e).__name__}). "
                       "Try again in a minute."}
    print(json.dumps(out))
    return 1 if out.get("status") == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
