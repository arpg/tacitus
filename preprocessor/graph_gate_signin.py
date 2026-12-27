"""The Graph gate's own sign-in (docs/security-model.md, The Graph gate, "A
sign-in from the chat"): the link, the code trade and the account check,
inside the gate, for a sign-in the owner begins with a tap in the chat.

Where the gate holds the Microsoft sign-in, the owner's processes hold no
token, so a sign-in from the chat is the gate's to make. The owner's side
(outlook_signin.py) relays two things only: the link out, and the address
the owner pasted back in. What makes the code in that address worth
something stays in the gate's memory: the PKCE verifier and the nonce of
each link (MSAL's flow), the client secret of a confidential client, and
the tokens the code trades for. None of them is in an answer, a log line
or a file of the owner's.

    held()          the account the gate's cache holds (its id and name),
                    read from the cache with no call to Microsoft; {} with
                    none
    begin()         a link for that account: MSAL's authorization-code flow
                    with PKCE on the loopback redirect the app registers,
                    with the account as the login hint, on Microsoft's own
                    login host. The flow waits here LINK_TTL_S, no more
                    than MAX_LINKS at once, and a restart of the gate ends
                    every one
    finish(query)   the pasted address's query: the link is claimed (one
                    finish wins, a second finds it gone), its age checked,
                    the code traded into a cache of its own, and the result
                    kept only when its account is the one the link was made
                    for. The gate saves it (save_into, under its token lock)

Each refusal is a reason code (REASONS) with plain words at most: a
provider's text is cut to letters, digits and a few marks.

The gate checks the owner's tap before begin (graph_gate.py,
signin_confirm and signin_begin); this module makes and ends links only.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import threading
import time
import warnings
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401

# How long a link's flow waits for its pasted address. Microsoft's code
# lives about ten minutes after the owner approves.
LINK_TTL_S = 15 * 60
# Links open at once: a tap makes one, and the owner taps once. A new link
# for a card replaces that card's older one.
MAX_LINKS = 4
# A finish gives up on its trade after this many seconds, and keeps nothing
# it got later: well under the owner's wait for the answer
# (graph_gate_client.SIGNIN_WAIT_S), so when the owner hears that nothing
# changed, nothing will. Each request to Microsoft gives up sooner
# (graph_client.IDENTITY_TIMEOUT_S).
FINISH_DEADLINE_S = 40
# A link's state starts with this, the prefix the owner's side answers
# (outlook_signin.STATE_PREFIX): a pasted address goes to the sign-in
# that made it, never to a model.
STATE_PREFIX = "outlook-"
LOGIN_HOST = "login.microsoftonline.com"
AUTHORITY_PREFIX = f"https://{LOGIN_HOST}/"
# The tap's card, as the owner's side names it (outlook_signin._NONCE_RE).
CARD_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{15,63}")
_STATE_RE = re.compile(re.escape(STATE_PREFIX) + r"[A-Za-z0-9_-]{20,64}")
# A loopback redirect: the code goes to this machine and nowhere else.
_LOOPBACK_RE = re.compile(r"^http://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?(?:/[^\s?#]*)?$")
# The parts of a pasted address the trade reads; nothing else is passed on.
QUERY_KEYS = ("code", "state", "error", "error_description", "client_info", "session_state")
_QUERY_MAX = 4096

# What a refusal can say. The owner's side turns each into the chat line.
REASONS = (
    "signed_in",        # the sign-in is saved
    "no_confirmation",  # begin without a token the gate issued for this card
    "no_account",       # the gate's cache holds no account to renew
    "busy",             # MAX_LINKS links are open
    "authority",        # the sign-in would leave Microsoft's login host
    "redirect",         # the redirect is not a loopback address
    "provider",         # Microsoft refused (with `error` and `detail`)
    "access_denied",    # the owner did not allow the access
    "trade_failed",     # the trade failed or took too long (`detail`: the kind, or "timeout")
    "another_account",  # a sign-in as another account (`got`)
    "unknown",          # no link of the gate's: used, never made, or the gate restarted
    "expired",          # the link is older than LINK_TTL_S
    "log",              # the gate's log could not record it, so nothing was kept
    "save_failed",      # the cache could not be written, so nothing was kept
)

# The identity provider's HTTP client for MSAL: None is graph_client's. Only
# code in this process sets it (the tests' fake endpoint); nothing read
# from a file or the environment does.
_HTTP_CLIENT = None


class Refusal(Exception):
    """A step that does not go on: `reason` from REASONS, `facts` plain."""

    def __init__(self, reason: str, **facts):
        super().__init__(reason)
        self.reason = reason
        self.facts = facts


def plain(text: Any, n: int = 160) -> str:
    """`text` with letters, digits, spaces and `.,:;'_-` only, at most `n`
    characters: a provider's words carry no link, mention or markup on."""
    line = re.sub(r"[^A-Za-z0-9 .,:;'_-]", " ", str(text or ""))
    return " ".join(line.split())[:n]


def clean_query(query: Any) -> dict:
    """The keys of QUERY_KEYS whose values are short strings."""
    if not isinstance(query, dict):
        return {}
    return {k: query[k] for k in QUERY_KEYS
            if isinstance(query.get(k), str) and len(query[k]) <= _QUERY_MAX}


def home_id(result: dict) -> str:
    """The account a token answer is for, as MSAL names it in the cache:
    uid.utid from client_info, else oid.tid from the ID token."""
    raw = str(result.get("client_info") or "")
    try:
        info = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if info.get("uid") and info.get("utid"):
            return f"{info['uid']}.{info['utid']}"
    except Exception:  # noqa: BLE001 - fall back to the ID token's claims
        pass
    claims = result.get("id_token_claims") or {}
    return f"{claims['oid']}.{claims['tid']}" if claims.get("oid") and claims.get("tid") else ""


def same_account(want: dict, result: dict) -> bool:
    """Whether a token answer is for the account `want` names (its
    home_account_id, else its username)."""
    got, wanted = home_id(result), str(want.get("home_account_id") or "")
    if got and wanted:
        return got == wanted
    name = str((result.get("id_token_claims") or {}).get("preferred_username") or "").lower()
    return bool(name) and name == str(want.get("username") or "").lower()


def account_hash(result: dict) -> str:
    """A short hash of the account's id, for a log line."""
    return hashlib.sha256(home_id(result).encode()).hexdigest()[:12]


def held_account(cache) -> dict:
    """The account `cache` holds, the first as graph_client's silent
    sign-in takes it: {"home_account_id", "username"}, or {}."""
    import msal
    lookup = getattr(cache, "search", None) or cache.find  # find: msal before search
    accounts = [a for a in lookup(msal.TokenCache.CredentialType.ACCOUNT)
                if isinstance(a, dict) and a.get("home_account_id")]
    if not accounts:
        return {}
    a = accounts[0]
    return {"home_account_id": str(a["home_account_id"]), "username": str(a.get("username") or "")}


def new_state() -> str:
    return STATE_PREFIX + secrets.token_urlsafe(24)


class SignIn:
    """The gate's links, in its memory. `gc` is graph_client as the gate
    loads it (the app, the scopes, the redirect, the authority); `cache`
    returns the gate's own token cache."""

    def __init__(self, *, gc, cache: Callable[[], Any], clock: Callable[[], float] = time.time):
        self._gc = gc
        self._cache = cache
        self._clock = clock
        self._links: dict[str, dict] = {}
        self._lock = threading.Lock()

    def held(self) -> dict:
        try:
            return held_account(self._cache())
        except Exception:  # noqa: BLE001 - a cache that cannot be read holds no account
            return {}

    def _app(self, cache):
        extra = {"http_client": _HTTP_CLIENT} if _HTTP_CLIENT is not None else {}
        return self._gc._build_app(self._gc.WELL_KNOWN_CLIENTS[0][1], cache=cache, **extra)

    def _redirect(self) -> str:
        """The redirect the app registers (outlook_signin._redirect_uri),
        refused unless it is a loopback address."""
        gc = self._gc
        try:
            uri = gc.GRAPH_REDIRECT_URI if gc._use_confidential() else gc._published_redirect_uri()
        except Exception:  # noqa: BLE001 - a redirect with no usable port
            raise Refusal("redirect") from None
        if not _LOOPBACK_RE.match(str(uri or "")):
            raise Refusal("redirect")
        return uri

    def _prune(self, now: float) -> None:
        for state in [s for s, v in self._links.items() if now - v["created"] > LINK_TTL_S]:
            del self._links[state]

    def begin(self, card: str = "") -> dict:
        """A link for the held account, for the card `card`: {"state",
        "auth_uri", "account", "expires_at"}, or Refusal. The flow stays
        here; an older link for the same card ends."""
        want = self.held()
        if not want:
            raise Refusal("no_account")
        if not str(self._gc.AUTHORITY or "").startswith(AUTHORITY_PREFIX):
            raise Refusal("authority")
        redirect = self._redirect()
        now = self._clock()
        state = new_state()
        with self._lock:
            self._prune(now)
            for old in [s for s, v in self._links.items() if card and v.get("card") == card]:
                del self._links[old]
            if len(self._links) >= MAX_LINKS:
                raise Refusal("busy")
            self._links[state] = {"flow": None, "created": now, "card": card, **want}   # the place, held
        try:
            import msal
            with warnings.catch_warnings():
                # The code must come back in the address the owner pastes,
                # so the response is a query, not the form post MSAL suggests.
                warnings.simplefilter("ignore", UserWarning)
                flow = self._app(msal.SerializableTokenCache()).initiate_auth_code_flow(
                    self._gc._effective_scopes(), redirect_uri=redirect, state=state,
                    login_hint=want["username"] or None)
            uri = str(flow.get("auth_uri") or "")
            parts = urlsplit(uri)
            if flow.get("state") != state or parts.scheme != "https" or parts.hostname != LOGIN_HOST:
                raise Refusal("authority")
        except Refusal:
            self.drop(state)
            raise
        except Exception as e:  # noqa: BLE001 - MSAL's and the discovery's errors
            self.drop(state)
            raise Refusal("provider", error=type(e).__name__, detail="") from None
        with self._lock:
            if state not in self._links:   # pruned meanwhile: an hour-long discovery
                raise Refusal("provider", error="timeout", detail="")
            self._links[state]["flow"] = flow
        return {"state": state, "auth_uri": uri, "account": want["username"],
                "expires_at": now + LINK_TTL_S}

    def drop(self, state: str) -> bool:
        """Forget a link; True when it still waited."""
        with self._lock:
            return self._links.pop(state, None) is not None

    def open_links(self) -> int:
        with self._lock:
            self._prune(self._clock())
            return len(self._links)

    def finish(self, query: Any) -> tuple[dict, Optional[str]]:
        """Trade the code of a pasted address's query. Returns (the answer,
        the new cache serialized): the cache only for a sign-in as the
        account the link was made for, else None. The link is claimed
        first, whatever comes next: a second finish finds it gone."""
        q = clean_query(query)
        state = q.get("state", "")
        rec = None
        if _STATE_RE.fullmatch(state):
            with self._lock:
                rec = self._links.pop(state, None)   # one finish wins
        if rec is None or not isinstance(rec.get("flow"), dict):
            return {"reason": "unknown"}, None
        out = {"account": rec.get("username") or ""}
        age = self._clock() - float(rec.get("created") or 0)
        if not 0 <= age <= LINK_TTL_S:
            return {**out, "reason": "expired"}, None
        if q.get("error") or not q.get("code"):
            if q.get("error") == "access_denied":
                return {**out, "reason": "access_denied"}, None
            return {**out, "reason": "provider", "error": plain(q.get("error") or "no code", 40),
                    "detail": plain(q.get("error_description"))}, None
        import msal
        # The code is traded into a cache of its own, with no lock held while
        # Microsoft answers; the gate merges it into its own cache after.
        fresh = msal.SerializableTokenCache()
        started = time.monotonic()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                result = self._app(fresh).acquire_token_by_auth_code_flow(rec["flow"], q)
        except Exception as e:  # noqa: BLE001 - a state MSAL refuses, the network
            return {**out, "reason": "trade_failed", "detail": type(e).__name__}, None
        if time.monotonic() - started > FINISH_DEADLINE_S:
            # Too late to be told: the owner may have heard that nothing
            # changed. The link is spent, and what came back is dropped.
            return {**out, "reason": "trade_failed", "detail": "timeout"}, None
        if not isinstance(result, dict) or "access_token" not in result:
            result = result if isinstance(result, dict) else {}
            return {**out, "reason": "provider", "error": plain(result.get("error") or "no token", 40),
                    "detail": plain(result.get("error_description"))}, None
        if not same_account(rec, result):
            got = re.sub(r"[^A-Za-z0-9@._+-]", "",
                         str((result.get("id_token_claims") or {}).get("preferred_username") or ""))[:120]
            return {**out, "reason": "another_account", "got": got}, None
        return {**out, "reason": "signed_in", "hash": account_hash(result)}, fresh.serialize()


def merged(current: str, new: str) -> str:
    """`new`'s entries over `current`'s, section by section, as MSAL
    replaces an entry of the same key (graph_client.merge_cache_file)."""
    out = json.loads(current or "{}")
    for section, entries in json.loads(new).items():
        if isinstance(entries, dict):
            if not isinstance(out.get(section), dict):
                out[section] = {}
            out[section].update(entries)
    return json.dumps(out)


def save_into(gc) -> Callable[[str], None]:
    """How the gate keeps a sign-in from the chat, given graph_client as
    the gate loads it. The gate calls it under its token lock, the lock
    every refresh it makes for a request holds.

    Its cache in memory takes the new entries first, from the merged object
    in hand (nothing is read back), so any save after this one, of any
    thread, writes the new sign-in. Then the file is merged under its lock
    (graph_client.merge_cache_file: a refresh written a moment before
    stays). When the file cannot be written, memory goes back to what it
    was and the error goes up: the sign-in is kept in both or in neither."""
    def save(serialized: str) -> None:
        before = gc._cache.serialize()
        after = merged(before, serialized)
        gc._cache.deserialize(after)
        try:
            gc.merge_cache_file(after)
        except BaseException:
            gc._cache.deserialize(before)
            raise
    return save
