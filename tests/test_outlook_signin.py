#!/usr/bin/env python3
"""Tests for outlook_signin.py: Outlook signs in again from the chat.

The owner's tap on the bot's :lock: card is the one trigger, through the
one-time token the Send buttons use. These tests hold that against a fake
Microsoft identity endpoint (made-up accounts, codes and tokens; no
network): the link carries PKCE and the expected account, its verifier
waits owner-private, the pasted address saves the cache with the owner
checks only for the account the cache held, and every way it can end says
what to do next. They also hold the refusals: an expired link or code, a
tap by someone else, a second tap, a reaction instead of a tap, a model
turn that tries to stage or mint a sign-in, a process that is not the
owner's, the Graph gate. And the status light: the mail sign-in condition
offers Sign in again, and clears once the chat sign-in saved.

The last part holds the Graph gate's own sign-in (graph_gate_signin.py)
on a real socket: the gate mints and checks the tap's token, keeps the
verifier and the tokens, trades the code and checks the account; an older
gate keeps the computer's step.
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-outlook-signin-")

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

import bot_source  # noqa: E402
import chat as _chat  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client as gc  # noqa: E402
import outlook_signin as O  # noqa: E402
import owner_trust  # noqa: E402
import status_light as L  # noqa: E402
from plain_words import JARGON  # noqa: E402

OWNER = "pat.owner@example.test"
OWNER_OID = "00000000-0000-0000-0000-00000000aaaa"
OTHER = "someone.else@example.test"
OTHER_OID = "00000000-0000-0000-0000-00000000bbbb"
TENANT = "00000000-0000-0000-0000-0000000000tt"


def _b64(doc: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(doc).encode()).decode().rstrip("=")


class _Resp:
    def __init__(self, status: int, body: dict):
        self.status_code, self.text, self.headers = status, json.dumps(body), {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeMicrosoft:
    """Microsoft's identity endpoint as MSAL calls it: the discovery
    document and the token endpoint. `authorize` stands for the owner's
    browser at the sign-in page: it issues a code bound to the link's PKCE
    challenge and nonce, for the account that signs in."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.codes: dict[str, dict] = {}
        self.issued = 0

    def get(self, url, params=None, headers=None, **kw):
        self.calls.append(("GET", url))
        if "openid-configuration" in url:
            base = url.split("/v2.0/")[0]
            return _Resp(200, {"authorization_endpoint": base + "/oauth2/v2.0/authorize",
                               "token_endpoint": base + "/oauth2/v2.0/token",
                               "issuer": "https://login.microsoftonline.com/{tenantid}/v2.0"})
        return _Resp(404, {"error": "not_found"})

    def post(self, url, params=None, data=None, headers=None, **kw):
        data = dict(data or {})
        self.calls.append(("POST", url, data))
        if data.get("grant_type") != "authorization_code":
            return _Resp(400, {"error": "unsupported_grant_type"})
        grant = self.codes.pop(data.get("code"), None)
        if grant is None:
            return _Resp(400, {"error": "invalid_grant",
                               "error_description": "AADSTS70008: The provided authorization code "
                                                    "or refresh token has expired."})
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(data.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
        if challenge != grant["challenge"]:
            return _Resp(400, {"error": "invalid_grant", "error_description": "AADSTS501481: bad verifier"})
        now, self.issued = int(time.time()), self.issued + 1
        id_token = "e30." + _b64({"aud": data["client_id"], "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0",
                                  "iat": now, "exp": now + 3600, "nonce": grant["nonce"],
                                  "oid": grant["oid"], "tid": TENANT,
                                  "preferred_username": grant["user"]}) + ".made-up-signature"
        return _Resp(200, {"token_type": "Bearer", "scope": data.get("scope", ""), "expires_in": 3600,
                           "access_token": f"made-up-access-{self.issued}",
                           "refresh_token": f"made-up-refresh-{self.issued}",
                           "id_token": id_token,
                           "client_info": _b64({"uid": grant["oid"], "utid": TENANT})})

    def authorize(self, auth_uri: str, user: str = OWNER, oid: str = OWNER_OID) -> str:
        """The address the owner's browser lands on after signing in."""
        q = {k: v[0] for k, v in parse_qs(urlsplit(auth_uri).query).items()}
        code = f"made-up-code-{len(self.codes)}-{q['state'][-6:]}"
        self.codes[code] = {"challenge": q["code_challenge"], "nonce": q.get("nonce"), "user": user, "oid": oid}
        return (f"{q['redirect_uri']}/?code={code}&state={q['state']}"
                f"&client_info={_b64({'uid': oid, 'utid': TENANT})}&session_state=made-up")

    def token_posts(self) -> list:
        return [c for c in self.calls if c[0] == "POST"]


@pytest.fixture
def ms(tmp_path, monkeypatch):
    """An owner process on a scratch install: the private dir, the auth
    dir with an MSAL cache that holds the owner's account (made by one
    sign-in through the fake endpoint), the one-time token store, and the
    fake endpoint as MSAL's HTTP client. No Graph gate."""
    import msal
    # conftest.py stands MSAL's apps in for mocks so no test reaches
    # Microsoft; here MSAL is real and the fake endpoint answers it.
    monkeypatch.setattr(msal, "PublicClientApplication", msal.application.PublicClientApplication)
    monkeypatch.setattr(msal, "ConfidentialClientApplication",
                        msal.application.ConfidentialClientApplication)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    auth = tmp_path / "auth"
    auth.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(tmp_path / "no-gate"))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(owner_trust, "_resident_reads_tokens", lambda: False)  # mediation on
    monkeypatch.setattr(gc, "_checked_token_io", lambda: True)  # the owner's checked reads and writes
    monkeypatch.setattr(gc, "CACHE_FILE", auth / "msal_token_cache.json")
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_FILE", priv / "pending-confirmations.json")
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_LOCK", priv / "pending-confirmations.lock")
    fake = FakeMicrosoft()
    monkeypatch.setattr(O, "_HTTP_CLIENT", fake)
    _seed_cache(fake)
    fake.calls.clear()
    return {"fake": fake, "priv": priv, "dir": priv / O.SUBDIR, "cache": gc.CACHE_FILE,
            "log": priv / "logs" / O.AUDIT_LOG}


def _seed_cache(fake, user=OWNER, oid=OWNER_OID):
    """The sign-in the owner made once at the computer."""
    import warnings
    cache = gc._load_cache()
    app = gc._build_app(gc.WELL_KNOWN_CLIENTS[0][1], cache=cache, http_client=fake)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        flow = app.initiate_auth_code_flow(gc._effective_scopes(), redirect_uri="http://localhost:8400")
        landed = fake.authorize(flow["auth_uri"], user, oid)
        result = app.acquire_token_by_auth_code_flow(flow, _query(landed))
    assert "access_token" in result, result
    gc._write_cache_file(cache.serialize())


def _query(address: str) -> dict:
    return {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}


def _mint(nonce: str, action: str = O.TOKEN_ACTION) -> str:
    """What the bot's tap does: request-confirm, bound to the card's nonce
    (the gate's token where a gate makes the sign-in)."""
    return ga._mint_confirmation(action, nonce, "made-up tap")


def _tap(card=None) -> dict:
    """A card, the owner's tap on it (claim, then the minted token), and begin."""
    nonce = O.new_card()
    assert O.claim_card(nonce) == "ok"
    return O.begin({"token": _mint(nonce), "nonce": nonce,
                    "card": card or {"channel": "C-card", "id": "card-1"}})


def _link(text: str) -> str:
    """The sign-in link in a card's line."""
    return re.search(r"https://login\.microsoftonline\.com/\S+", text).group(0)


def _refresh_tokens() -> list:
    doc = json.loads(gc.CACHE_FILE.read_text())
    return sorted(v["secret"] for v in doc.get("RefreshToken", {}).values())


# ── the words ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["connect Outlook", "Connect my Outlook.", "reconnect outlook",
                                  "sign in to Outlook again", "  sign in outlook!  "])
def test_the_command(text):
    assert O.parse_command(text)


@pytest.mark.parametrize("text", ["connect Outlook for me tomorrow", "connect my calendar",
                                  "connect Google Drive pat@example.test", "why is Outlook slow?", ""])
def test_other_words_are_not_the_command(text):
    assert not O.parse_command(text)


def test_a_google_address_is_not_outlooks_and_an_outlook_one_is_found_in_any_wrapping():
    google = "http://localhost:8400/?state=AbCdEfGhIjKlMnOpQrStUvWx&code=4/0made-up&scope=x"
    assert not O.owns_redirect(google)
    ours = "http://localhost:8400/?code=made-up&state=outlook-AbCdEfGhIjKlMnOpQrStUvWxYz012345"
    for wrapped in (ours, f"here <{ours}>", ours.replace("&", "&amp;"),
                    ours.replace("localhost", "127.0.0.1"), f"<{ours}|{ours}>"):
        assert O.owns_redirect(wrapped), wrapped
        assert O.find_redirect(wrapped)["code"] == "made-up"


# ── begin: the link ──────────────────────────────────────────────────

def test_the_tap_makes_a_pkce_link_for_the_account_and_keeps_the_verifier_owner_private(ms):
    out = _tap()
    assert out["status"] == "link" and out["account"] == OWNER
    url = _link(out["text"])
    q = _query(url)
    assert url.startswith("https://login.microsoftonline.com/")
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert q["login_hint"] == OWNER and q["state"] == out["state"]
    assert q["state"].startswith(O.STATE_PREFIX) and q["redirect_uri"] == "http://localhost:8400"
    record = ms["dir"] / f"{out['state']}.json"
    assert record.stat().st_mode & 0o777 == 0o600 and ms["dir"].stat().st_mode & 0o777 == 0o700
    verifier = json.loads(record.read_text())["flow"]["code_verifier"]
    assert verifier and verifier not in json.dumps(out)
    assert ms["fake"].token_posts() == []          # nothing traded yet
    for words in O.card_lines(OWNER) + [out["text"]]:
        assert "\u2014" not in words and not JARGON.search(words), words


def test_the_link_goes_back_to_microsofts_own_login_host_only(ms):
    """The authority graph_client accepts is Microsoft's login host alone, so
    the link and the code trade go nowhere else."""
    out = _tap()
    assert {urlsplit(c[1]).hostname for c in ms["fake"].calls} == {"login.microsoftonline.com"}
    assert urlsplit(_link(out["text"])).hostname == "login.microsoftonline.com"


# ── finish: the pasted address ───────────────────────────────────────

def test_a_pasted_address_signs_in_again_with_the_owner_checks(ms):
    before = _refresh_tokens()
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    res = O.finish(f"here it is <{landed.replace('&', '&amp;')}>")
    assert res["status"] == "ok" and OWNER in res["text"]
    assert res["card"] == {"channel": "C-card", "id": "card-1"}
    after = _refresh_tokens()
    assert after != before and any(t.startswith("made-up-refresh-") for t in after)
    assert ms["cache"].stat().st_mode & 0o077 == 0          # the owner's file, no group or other
    assert O.signed_in_at() and time.time() - O.signed_in_at() < 60
    assert not (ms["dir"] / f"{out['state']}.json").exists()   # one use
    used = (ms["dir"] / f"{out['state']}.used").read_text()
    assert "code_verifier" not in used and "flow" not in used    # the end mark keeps no verifier
    log = ms["log"].read_text()
    assert '"event": "signed_in"' in log
    code = _query(landed)["code"]
    for secret in (code, out["state"], "made-up-refresh", "made-up-access", "login.microsoftonline"):
        assert secret not in log, secret


def test_the_same_address_twice_is_refused_the_second_time_and_leaves_the_card(ms):
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    assert O.finish(landed)["status"] == "ok"
    again = O.finish(landed)
    assert again["status"] == "error" and "used already" in again["text"]
    assert "card" not in again                       # the card keeps the first paste's line
    assert len(ms["fake"].token_posts()) == 1


def test_a_claim_whose_mark_cannot_be_written_leaves_no_flow_on_disk(ms, monkeypatch):
    """The claimed record (its flow and verifier) gives way to a mark; when
    the mark cannot be written, the file goes, and the paste goes on with
    what it read."""
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    real = owner_trust.write_owner_file

    def failing(path, data, **kw):
        if str(path).endswith(".used"):
            raise OSError("made-up full disk")
        return real(path, data, **kw)
    monkeypatch.setattr(owner_trust, "write_owner_file", failing)
    assert O.finish(landed)["status"] == "ok"
    assert not list(ms["dir"].glob(out["state"] + ".*"))


def test_two_pastes_at_once_trade_the_code_once(ms):
    """The claim is a rename of the link's record: of pastes that race,
    one wins the link and every other finds it gone, whatever the timing."""
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    n = 6
    gate = threading.Barrier(n)
    results: list = []

    def paste():
        gate.wait()
        results.append(O.finish(landed))

    threads = [threading.Thread(target=paste) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(r["status"] for r in results) == ["error"] * (n - 1) + ["ok"]
    assert [r for r in results if "card" in r] == [r for r in results if r["status"] == "ok"]
    assert all("used already" in r["text"] for r in results if r["status"] == "error")
    assert len(ms["fake"].token_posts()) == 1


def test_a_paste_and_the_expiry_at_once_end_the_link_once(ms):
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    assert O.drop_link(out["state"]) is True             # the bot's expiry came first
    late = O.finish(landed)
    assert late["status"] == "error" and "more than 15 minutes old" in late["text"]
    assert "card" not in late and ms["fake"].token_posts() == []
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    assert O.finish(landed)["status"] == "ok"            # the paste came first
    assert O.drop_link(out["state"]) is False            # the expiry leaves the card as it is


def test_an_address_from_a_link_the_bot_never_sent_gets_a_warning(ms):
    """A lookalike link (an assistant steered to post its own, with its own
    verifier and a state like the bot's): the bot trades nothing and warns."""
    for state in ("outlook-" + "L" * 32, "outlook-../../x" + "y" * 20):
        res = O.finish(f"http://localhost:8400/?code=made-up-lookalike&state={state}")
        assert res["status"] == "error" and "card" not in res
        assert "did not come from a link I sent" in res["text"] and "Do not go on" in res["text"]
        assert "connect Outlook` for a new one" not in res["text"]
    assert ms["fake"].calls == []
    assert '"why": "not a link I sent"' in ms["log"].read_text()


def test_an_address_pasted_without_its_scheme_signs_in(ms):
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    bare = landed.split("://", 1)[1]
    assert bare.startswith("localhost:8400/?code=") and O.owns_redirect(bare)
    assert O.finish(f"here: {bare}")["status"] == "ok"


def test_the_code_trade_keeps_a_refresh_another_process_wrote_meanwhile(ms, monkeypatch):
    """The trade goes into a cache of its own; the merge into the owner's
    cache reads it again under the cache lock, so a refresh the mediator
    wrote while Microsoft answered stays."""
    import fcntl
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    real_post = ms["fake"].post

    def post_while_the_mediator_writes(url, *a, **kw):
        doc = json.loads(ms["cache"].read_text())
        doc.setdefault("RefreshToken", {})["made-up-other-client-key"] = {
            "secret": "made-up-mediator-refresh", "credential_type": "RefreshToken"}
        gc._write_cache_file(json.dumps(doc))
        return real_post(url, *a, **kw)

    monkeypatch.setattr(ms["fake"], "post", post_while_the_mediator_writes)
    held = []
    real_write = gc._write_cache_locked

    def write_and_see_the_lock(serialized):
        fd = os.open(gc.CACHE_FILE.with_suffix(".lock"), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append(False)
        except BlockingIOError:
            held.append(True)
        finally:
            os.close(fd)
        return real_write(serialized)

    monkeypatch.setattr(gc, "_write_cache_locked", write_and_see_the_lock)
    assert O.finish(landed)["status"] == "ok"
    tokens = _refresh_tokens()
    assert "made-up-mediator-refresh" in tokens and any(t.startswith("made-up-refresh-") for t in tokens)
    assert held and all(held)                         # every write ran under the cache lock


def test_a_sign_in_as_another_account_is_refused_and_saves_nothing(ms):
    before = ms["cache"].read_bytes()
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]), OTHER, OTHER_OID)
    res = O.finish(landed)
    assert res["status"] == "error" and f"You signed in as {OTHER}, not {OWNER}" in res["text"]
    assert ms["cache"].read_bytes() == before and O.signed_in_at() is None
    assert '"why": "another account"' in ms["log"].read_text()


def test_an_address_after_the_link_expired_is_refused_without_asking_microsoft(ms, monkeypatch):
    before = ms["cache"].read_bytes()
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    later = time.time() + O.LINK_TTL_S + 5
    monkeypatch.setattr(O.time, "time", lambda: later)
    res = O.finish(landed)
    assert res["status"] == "error" and "more than 15 minutes old" in res["text"]
    assert res["card"] == {"channel": "C-card", "id": "card-1"}
    assert ms["fake"].token_posts() == [] and ms["cache"].read_bytes() == before


def test_a_code_microsoft_calls_expired_is_refused_and_saves_nothing(ms):
    before = ms["cache"].read_bytes()
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    ms["fake"].codes.clear()                       # Microsoft's ten minutes passed
    res = O.finish(landed)
    assert res["status"] == "error" and "works only once" in res["text"]
    assert ms["cache"].read_bytes() == before and O.signed_in_at() is None


def test_a_refusal_on_microsofts_screen_and_a_conditional_access_one(ms):
    out = _tap()
    state = out["state"]
    res = O.finish(f"http://localhost:8400/?error=access_denied&state={state}")
    assert res["status"] == "error" and "you did not allow the access" in res["text"]
    out = _tap()
    res = O.finish(f"http://localhost:8400/?error=access_denied&error_description=AADSTS53003%3A+"
                   f"blocked+by+Conditional+Access&state={out['state']}")
    assert "you did not allow" in res["text"]
    out = _tap()
    res = O.finish(f"http://localhost:8400/?error=invalid_request&error_description=AADSTS53003%3A+"
                   f"blocked+by+Conditional+Access&state={out['state']}")
    assert res["status"] == "error" and "Conditional Access" in res["text"]
    out = _tap()
    res = O.finish(f"http://localhost:8400/?error=server_error&error_description=see+%3Chttps%3A%2F%2F"
                   f"example.test%7Cthis%3E+%5Bnow%5D%28x%29&state={out['state']}")
    assert res["status"] == "error" and "<" not in res["text"] and "[" not in res["text"]
    assert ms["fake"].token_posts() == []


def test_a_confidential_client_trades_with_its_secret_and_its_redirect(ms, monkeypatch):
    monkeypatch.setattr(gc, "_use_confidential", lambda: True)
    monkeypatch.setattr(gc, "GRAPH_CLIENT_SECRET", "made-up-client-secret")
    monkeypatch.setattr(gc, "GRAPH_REDIRECT_URI", "http://localhost:8400/callback")
    out = _tap()
    url = _link(out["text"])
    assert _query(url)["redirect_uri"] == "http://localhost:8400/callback"
    landed = ms["fake"].authorize(url).replace("/callback/?", "/callback?")
    assert O.finish(landed)["status"] == "ok"
    [post] = ms["fake"].token_posts()
    assert post[2].get("client_secret") == "made-up-client-secret"


# ── who may start one ────────────────────────────────────────────────

def test_begin_without_the_taps_token_contacts_no_one(ms):
    nonce = O.new_card()
    assert O.claim_card(nonce) == "ok"
    other = O.new_card()
    for token in ("", "forged-made-up-token", _mint(other), _mint(nonce, action="send")):
        with pytest.raises(O.Refused) as e:
            O.begin({"token": token, "nonce": nonce})
        assert "could not be confirmed" in e.value.text
    used = _mint(nonce)
    assert O.begin({"token": used, "nonce": nonce})["status"] == "link"
    with pytest.raises(O.Refused):
        O.begin({"token": used, "nonce": nonce})        # a token works once
    assert len([c for c in ms["fake"].calls if c[0] == "GET"]) <= 1 and ms["fake"].token_posts() == []


def test_a_double_tap_starts_one_sign_in(ms):
    nonce = O.new_card()
    assert O.claim_card(nonce) == "ok"
    assert O.claim_card(nonce) == "used"
    assert O.begin({"token": _mint(nonce), "nonce": nonce})["status"] == "link"
    with pytest.raises(O.Refused) as e:
        O.begin({"token": _mint(nonce), "nonce": nonce})
    assert "used already" in e.value.text
    assert len(list(ms["dir"].glob(O.STATE_PREFIX + "*.json"))) == 1


def test_a_cancelled_old_or_unknown_card_starts_nothing(ms, monkeypatch):
    nonce = O.new_card()
    assert O.drop_card(nonce) == "ok" and O.claim_card(nonce) == "cancelled"
    assert O.claim_card("made-up-nonce-that-no-card-has") == "unknown"
    assert O.claim_card("-flag-like") == "unknown"
    old = O.new_card()
    later = time.time() + O.CARD_TTL_S + 5
    monkeypatch.setattr(O.time, "time", lambda: later)
    assert O.claim_card(old) == "expired"


def test_a_card_is_only_begun_after_its_claim(ms):
    nonce = O.new_card()                            # posted, never tapped
    with pytest.raises(O.Refused):
        O.begin({"token": _mint(nonce), "nonce": nonce})
    assert ms["fake"].calls == []


def test_a_process_that_is_not_the_owners_is_refused(ms, monkeypatch):
    nonce = O.new_card()
    O.claim_card(nonce)
    token = _mint(nonce)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    for step in (O.check, lambda: O.begin({"token": token, "nonce": nonce}),
                 lambda: O.finish("http://localhost:8400/?code=x&state=outlook-" + "A" * 32)):
        with pytest.raises(O.Refused) as e:
            step()
        assert "Only the bot" in e.value.text
    assert ms["fake"].calls == []


def test_the_command_line_refuses_a_process_that_is_not_the_owners(tmp_path):
    """This test's own process is no owner of an install (its EA tree is a
    scratch one), as the resident is not: each step answers with the
    refusal and starts nothing, whatever arrives on stdin."""
    env = {**os.environ, "EA_PRIVATE_DIR": str(tmp_path / "private")}
    (tmp_path / "private").mkdir(mode=0o700)
    for verb, stdin in (("begin", json.dumps({"token": "made-up", "nonce": "a" * 24})),
                        ("finish", "http://localhost:8400/?code=x&state=outlook-" + "A" * 32),
                        ("check", "")):
        p = subprocess.run([sys.executable, str(REPO / "preprocessor" / "outlook_signin.py"), verb],
                           input=stdin, capture_output=True, text=True, timeout=60, env=env)
        out = json.loads(p.stdout.strip().splitlines()[-1])
        assert p.returncode == 1 and out["status"] == "error" and "Only the bot" in out["text"]
    assert not (tmp_path / "private" / O.SUBDIR).exists()


def test_a_model_turn_cannot_stage_mint_or_run_a_sign_in():
    """No staged file asks for one, Google's staged sign-in has no Outlook
    service, the mediator runs no verb of it and refuses request-confirm,
    and the model lanes' deny list names the script and the token verb."""
    import google_signin
    import mail_mediation as M
    from preprocessor.chatbot import staged_claims
    files = " ".join(f"{k} {n}" for k, n in staged_claims.STAGED_ACTION_FILES)
    assert "outlook" not in files.lower()
    with pytest.raises(google_signin.SigninError):
        google_signin.start("pat@example.test", "outlook")
    assert "request-confirm" in M.GATED["graph_actions"]
    assert "outlook_signin" not in M.SAFE
    assert not any("outlook_sign_in" in verb for verbs in M.SAFE.values() for verb in verbs)
    denied = [ln[5:-1] for ln in (REPO / "scripts" / "disallowed-tools.txt").read_text().splitlines()
              if ln.startswith("Bash(") and ln.endswith(")")]
    for command in ("python3 /home/x/ea-system/preprocessor/outlook_signin.py begin",
                    "python3 preprocessor/outlook_signin.py",
                    "python3 -m preprocessor.outlook_signin finish",
                    "python -m outlook_signin check",
                    "python3 -c 'import outlook_signin; outlook_signin.begin({})'",
                    "/usr/bin/env python3 preprocessor/outlook_signin.py check",
                    "python3 /home/x/ea-system/preprocessor/graph_actions.py request-confirm "
                    "--action outlook_sign_in --message-id=n"):
        assert any(fnmatch.fnmatchcase(command, pat) for pat in denied), command


def test_the_gate_holds_the_sign_in_so_the_chat_names_its_step(ms, tmp_path, monkeypatch):
    marker = tmp_path / "gate-enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    ok, why = O.available()
    assert not ok and O.GATE_STEP in why
    nonce = O.new_card()
    O.claim_card(nonce)
    for step in (O.check, lambda: O.begin({"token": _mint(nonce), "nonce": nonce})):
        with pytest.raises(O.Refused) as e:
            step()
        assert O.GATE_STEP in e.value.text
    assert ms["fake"].calls == []


def test_no_account_to_renew_names_the_first_sign_in(ms):
    ms["cache"].unlink()
    with pytest.raises(O.Refused) as e:
        O.check()
    assert O.FIRST_STEP in e.value.text


def test_check_names_the_account_and_asks_microsoft_nothing(ms):
    assert O.check() == {"status": "ok", "account": OWNER}
    assert ms["fake"].calls == []


# ── the status light and the sentinel ────────────────────────────────

NOW = time.time()


def _light_ctx(ms, tmp_path):
    ctx = L.Ctx(now=NOW, private=ms["priv"], logs=tmp_path / "logs", sentinel_dir=tmp_path / "sentinel",
                boundary_file=tmp_path / "audit" / "state.json", ea=tmp_path / "ea", live=tmp_path / "live")
    ctx.sentinel_dir.mkdir()
    return ctx


def _sentinel_says_signed_out(ctx, checked):
    path = ctx.sentinel_dir / "results.json"
    path.write_text(json.dumps({
        "version": 1, "checked": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(checked)),
        "results": [{"check": "mail_sign_in", "ok": False, "detail": "Outlook sign-in is GONE"}],
        "since": {}, "cleared": []}))
    path.chmod(0o600)


def test_the_mail_sign_in_condition_offers_sign_in_again(ms, tmp_path):
    ctx = _light_ctx(ms, tmp_path)
    _sentinel_says_signed_out(ctx, NOW - 60)
    [c] = L.src_sentinel(ctx)
    assert c.id == "sentinel:mail_sign_in" and c.action == {"label": "Sign in again", "say": "connect Outlook"}
    assert c.todo == L.OUTLOOK_CHAT_TODO and O.parse_command(c.action["say"])
    for words in (c.title, c.line, c.todo, c.action["label"]):
        assert not JARGON.search(words) and "\u2014" not in words, words


def test_where_the_gate_holds_the_sign_in_the_light_keeps_the_computer_step(ms, tmp_path, monkeypatch):
    marker = tmp_path / "gate-enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    ctx = _light_ctx(ms, tmp_path)
    _sentinel_says_signed_out(ctx, NOW - 60)
    [c] = L.src_sentinel(ctx)
    assert c.action is None and c.todo == L.SENTINEL_WORDS["mail_sign_in"][3]


def test_the_condition_clears_once_the_chat_sign_in_saved(ms, tmp_path):
    ctx = _light_ctx(ms, tmp_path)
    _sentinel_says_signed_out(ctx, time.time() - 60)
    assert [c.id for c in L.src_sentinel(ctx)] == ["sentinel:mail_sign_in"]
    out = _tap()
    assert O.finish(ms["fake"].authorize(_link(out["text"])))["status"] == "ok"
    assert L.src_sentinel(ctx) == []
    # A sentinel run after the sign-in that still finds it gone shows it again.
    _sentinel_says_signed_out(ctx, time.time() + 60)
    assert [c.id for c in L.src_sentinel(ctx)] == ["sentinel:mail_sign_in"]


def test_the_sentinel_counts_a_chat_sign_in_until_the_next_mail_check(ms, tmp_path, monkeypatch):
    import sentinel as S
    log = tmp_path / "ledger-sync.log"
    monkeypatch.setattr(S, "LEDGER_SYNC_LOG", log)
    log.write_text('{"error": "Could not get inbox folder: Graph token expired and no refresh token '
                   'available. Run ..."}\n')
    os.utime(log, (time.time() - 600, time.time() - 600))
    ok, detail = S.check_mail_sign_in()
    assert not ok and "connect Outlook" in detail
    out = _tap()
    assert O.finish(ms["fake"].authorize(_link(out["text"])))["status"] == "ok"
    ok, detail = S.check_mail_sign_in()
    assert ok and "signed in again from the chat" in detail
    os.utime(log, (time.time() + 60, time.time() + 60))   # the next mail check failed again
    assert S.check_mail_sign_in()[0] is False


# ── the bot: the card, the tap, the paste ────────────────────────────

class _Front:
    bot_user_id = "U-BOT"

    def __init__(self):
        self.posts: list[tuple] = []
        self.updates: list[tuple] = []

    def post(self, channel=None, thread_ts=None, text="", **kw):
        self.posts.append((channel, thread_ts, text))

    def message_posted_at(self, ref):
        return None

    def update(self, ref, text):
        self.updates.append((ref, text))
        return True


class _Cards:
    """The card registry's post times (send.py's stale-card guard reads them)."""

    def __init__(self):
        self.at = None

    def posted_at(self, ref):
        return self.at


class _Registry:
    def __init__(self):
        self.handlers = {}

    def action(self, name):
        def wrap(fn):
            self.handlers[name] = fn
            return fn
        return wrap


class _Threads:
    """threading as the handlers use it: a thread runs at once, a timer is kept."""
    Lock = threading.Lock

    def __init__(self):
        self.timers = []

    def Thread(self, target, args=(), daemon=None):  # noqa: N802 - threading's name
        return type("T", (), {"start": lambda _s: target(*args)})()

    def Timer(self, wait, fn, args=()):  # noqa: N802 - threading's name
        t = type("Tm", (), {"daemon": False, "start": lambda _s: None})()
        self.timers.append((wait, fn, args))
        return t


def _in_process(verb: str, request: str = "") -> dict:
    """The bot's subprocess step, run here so the fake endpoint answers."""
    try:
        if verb == "check":
            return O.check()
        if verb == "begin":
            return O.begin(json.loads(request))
        return O.finish(request)
    except O.Refused as e:
        return {"status": "error", "text": e.text}


@pytest.fixture
def bot(ms):
    """The bot's Outlook sign-in code as it stands in rooms.py, with the
    real button checks of send.py (who may tap, the stale-card guard)."""
    front, app, threads, registry = _Front(), _Registry(), _Threads(), _Cards()
    statuses, cards, reactions = [], [], []
    ns = {"__file__": str(REPO / "preprocessor" / "chatbot" / "rooms.py"), "Path": Path, "sys": sys,
          "json": json, "time": time, "threading": threads, "_chat": _chat, "app": app,
          "FRONTEND": front, "OWNER_USER_ID": "U-OWNER", "_CARDS": registry,
          "_active_lock": threading.Lock(), "_active_threads": set(),
          "_swap_reaction": lambda ch, ts, old, new: reactions.append(new),
          "_replace_buttons_with_status": lambda ch, ts, text: statuses.append((ch, ts, text)),
          "_deliver_confirmation": lambda ch, ts, card, what, kind: (cards.append((ch, ts, card, kind))
                                                                    or ("C-dm", "card-9")),
          "log": type("L", (), {k: staticmethod(lambda *a: None) for k in ("info", "warning", "error")})}
    exec(bot_source.block("def _verify_button_user", '@app.action("approve_send")'), ns)
    exec(bot_source.block("# ── Outlook signs in again from the chat", "def _open_channel_action"), ns)
    ns["_outlook_signin_mod"] = lambda: O
    ns["_run_outlook_signin"] = _in_process
    ns["_mint_outlook_token"] = lambda nonce: _mint(nonce)
    return {"ns": ns, "app": app, "posts": front.posts, "statuses": statuses, "cards": cards,
            "reactions": reactions, "timers": threads.timers, "fake": ms["fake"], "registry": registry,
            "updates": front.updates}


def _press(bot, card, user="U-OWNER", action="outlook_signin_start", source="button"):
    act = next(a for a in card.actions if a.id == action)
    ev = _chat.ActionEvent(action_id=action, user_id=user, card=_chat.MessageRef("C-dm", "card-9", "card-9"),
                           value=act.value, source=source)
    bot["app"].handlers[action](ev)


def test_connect_outlook_posts_a_lock_card_and_starts_nothing(bot):
    assert bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    [(ch, ts, card, kind)] = bot["cards"]
    assert (ch, ts, kind, card.kind) == ("C-main", "t1", "signin", "signin")
    assert card.title.startswith(":lock:") and card.no_default
    assert [a.id for a in card.actions] == ["outlook_signin_start", "outlook_signin_cancel"]
    assert any(OWNER in line for line in card.lines)
    assert bot["fake"].calls == [] and bot["reactions"] == ["white_check_mark"]
    assert not bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m2", "what is on my calendar?")


def test_the_owners_tap_posts_the_link_and_the_pasted_address_signs_in(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    _press(bot, card)
    busy, link = bot["statuses"]
    assert busy[2].startswith(":hourglass_flowing_sand:") and link[:2] == ("C-dm", "card-9")
    assert "login.microsoftonline.com" in link[2] and OWNER in link[2]
    [(wait, expire, args)] = bot["timers"]
    assert wait > O.LINK_TTL_S
    _press(bot, card)                                   # a second tap: the link stays
    assert len(bot["statuses"]) == 2 and len(bot["timers"]) == 1
    url = _link(link[2])
    landed = bot["fake"].authorize(url)
    assert bot["ns"]["_handle_outlook_signin"]("C-dm", None, "m3", landed)
    assert bot["statuses"][-1] == ("C-dm", "card-9", bot["ns"]["OUTLOOK_SIGNED_IN"])
    assert "signed in again" in bot["posts"][-1][2] and bot["reactions"][-1] == "white_check_mark"
    expire(*args)                                       # finished: the expiry changes nothing
    assert bot["statuses"][-1][2] == bot["ns"]["OUTLOOK_SIGNED_IN"]
    n = len(bot["statuses"])
    assert bot["ns"]["_handle_outlook_signin"]("C-dm", None, "m4", landed)   # pasted again
    assert len(bot["statuses"]) == n and "used already" in bot["posts"][-1][2]


def test_a_tap_by_someone_else_or_a_reaction_starts_nothing(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    _press(bot, card, user="U-SOMEONE-ELSE")
    _press(bot, card, source="reaction")
    _press(bot, card, source="code")
    assert bot["statuses"] == [] and bot["fake"].calls == []
    _press(bot, card)                                   # the owner's tap still works
    assert "login.microsoftonline.com" in bot["statuses"][-1][2]


def test_cancel_then_tap_starts_nothing(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    _press(bot, card, action="outlook_signin_cancel")
    assert "No sign-in started" in bot["statuses"][-1][2]
    _press(bot, card)
    assert "cancelled" in bot["statuses"][-1][2] and bot["fake"].calls == []


def test_an_unused_link_leaves_the_card_when_it_expires(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    _press(bot, bot["cards"][0][2])
    [(_wait, expire, args)] = bot["timers"]
    expire(*args)
    assert bot["statuses"][-1][2] == O.expired_text()
    assert "login.microsoftonline" not in bot["statuses"][-1][2]


def test_where_the_gate_holds_the_sign_in_the_command_names_its_step(bot, tmp_path, monkeypatch):
    marker = tmp_path / "gate-enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    assert bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    assert bot["cards"] == [] and O.GATE_STEP in bot["posts"][-1][2]


def test_the_bot_answers_the_command_and_the_address_before_google_and_any_model():
    cmd = bot_source.block("def _handle_bot_command", "    # \"adopt session <uuid>")
    assert (cmd.index("_handle_outlook_signin(") < cmd.index("_handle_google_signin(")
            < cmd.index("_handle_unmatched_signin(") < cmd.index("_leave_out_signin_address("))
    bot_source.bind_private_state()
    from preprocessor.chatbot import room_scope
    for text in ("connect Outlook", ADDRESS, "http://" + ADDRESS, "localhost:8400/?code=x"):
        assert room_scope._is_bot_command(text), text
    assert "_is_outlook_signin_text(text)" in bot_source.block("def _is_bot_command", "# How long")
    src = bot_source.text()
    for verb in ("check", "begin", "finish"):
        assert f'_run_outlook_signin("{verb}"' in src
    assert "input=request" in bot_source.block("def _run_outlook_signin", "def _mint_outlook_token")


def test_with_no_owner_id_every_tap_is_refused(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    bot["ns"]["OWNER_USER_ID"] = None
    _press(bot, card)
    assert bot["statuses"] == [] and bot["fake"].calls == []
    assert "No owner id is set" in bot["posts"][-1][2]
    assert O.claim_card(card.actions[0].value["nonce"]) == "ok"   # the card was never claimed


def test_the_bots_own_id_cannot_tap(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    bot["ns"]["OWNER_USER_ID"] = _Front.bot_user_id     # even where the setting names the bot
    _press(bot, card, user=_Front.bot_user_id)
    assert bot["statuses"] == [] and bot["fake"].calls == []


def test_a_stale_card_is_refused_and_starts_nothing(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    bot["registry"].at = time.time() - 49 * 3600
    _press(bot, card)
    [(_ch, _ts, line)] = bot["statuses"]
    assert "stale" in line and bot["fake"].calls == []
    assert O.claim_card(card.actions[0].value["nonce"]) == "ok"   # the card was never claimed


def test_an_address_with_no_state_gets_the_warning_and_no_model(bot):
    ns = bot["ns"]
    assert not ns["_handle_unmatched_signin"]("C-main", "t1", "m1", "what is on my calendar?")
    assert ns["_handle_unmatched_signin"]("C-main", "t1", "m2", "localhost:8400/?code=made-up-code")
    assert "did not come from a link I sent" in bot["posts"][-1][2] and bot["reactions"][-1] == "x"


# a pairing link of the web chat, pasted on another front end

PAIR_CODE = "Mm" * 16     # made up
PAIR_LINK = "https://host.example.test/chat/#tp=" + PAIR_CODE


class _Reacts(_Front):
    def __init__(self):
        super().__init__()
        self.reacts: list[tuple] = []

    def react(self, channel, msg_id, name):
        self.reacts.append((channel, msg_id, name))
        return True


@pytest.mark.parametrize("channel", ["C-room", "D-owner"])
@pytest.mark.parametrize("shape", ["{link}", "pair with {link} please",
                                   "host.example.test/chat/%23tp={code}"])
def test_a_pasted_pairing_link_gets_the_warning_and_no_model(bot, channel, shape):
    """In a room and in the DM, a message that holds a pairing link is the
    bot's own to answer: the warning, an x, the message with its link left
    out where the front end allows, and no model turn (the gate ends there)."""
    from preprocessor import signin_addresses as A
    ns, front = bot["ns"], _Reacts()
    ns["FRONTEND"] = front
    text = shape.format(link=PAIR_LINK, code=PAIR_CODE)
    ns["_active_threads"].add("m1")
    assert ns["_handle_pair_link"](channel, "t1", "m1", text) is True
    [(ch, ts, said)] = front.posts
    assert (ch, ts) == (channel, "t1") and said == A.pair_link_text(False)
    assert "pairing link" in said and "Pair a browser" in said and "scripts/webchat-pair.py" in said
    assert PAIR_CODE not in said and "tp=" not in said
    assert front.reacts == [(channel, "m1", "x")] and "m1" not in ns["_active_threads"]
    [(ref, shown)] = front.updates
    assert (ref.channel, ref.id) == (channel, "m1") and PAIR_CODE not in shown and A.PAIR_LEFT_OUT in shown


def test_where_the_message_stays_as_sent_the_answer_asks_the_owner_to_delete_it(bot):
    """A front end that lets the bot change only its own posts leaves the
    link in the owner's message: the answer says so and asks him to delete
    the message. Where the message was replaced, it asks nothing."""
    from preprocessor import signin_addresses as A

    class _Fixed(_Reacts):
        def update(self, ref, text):
            super().update(ref, text)
            return False

    class _Refuses(_Reacts):
        def update(self, ref, text):
            raise RuntimeError("cannot change this message")

    for front in (_Fixed(), _Refuses()):
        bot["ns"]["FRONTEND"] = front
        assert bot["ns"]["_handle_pair_link"]("C-main", "t1", "m1", f"here {PAIR_LINK}") is True
        [(_, _, said)] = front.posts
        assert said == A.pair_link_text(False, False) and "delete that message yourself" in said
        assert PAIR_CODE not in said
    assert "delete" not in A.pair_link_text(False) and "delete" not in A.pair_link_text(True, True)
    from plain_words import JARGON
    assert not JARGON.search(A.pair_link_text(False, False))


def test_a_message_with_no_pairing_link_is_unchanged(bot):
    ns, front = bot["ns"], _Reacts()
    ns["FRONTEND"] = front
    for text in ("what is on my calendar?", "see https://host.example.test/chat/#/status", "tp=abc",
                 "connect Outlook", ""):
        assert ns["_handle_pair_link"]("C-main", "t1", "m1", text) is False, text
    assert front.posts == [] and front.reacts == [] and front.updates == []


def test_a_pasted_pairing_link_ends_its_code_where_the_bot_serves_the_web_chat(bot, tmp_path):
    """Beside another front end (the web chat as its shadow) the bot holds
    the web chat's store: the code in a pasted link no longer works."""
    from chat.web_frontend import WebStore
    from preprocessor import signin_addresses as A
    store = WebStore(tmp_path / "web" / "webchat.sqlite")
    try:
        store.add_pair_code(PAIR_CODE, via="Settings")
        front = _Reacts()
        front.shadow = type("Web", (), {"store": store})()
        bot["ns"]["FRONTEND"] = front
        assert bot["ns"]["_handle_pair_link"]("C-main", "t1", "m1", f"here {PAIR_LINK}")
        assert front.posts[-1][2] == A.pair_link_text(True) and "no longer works" in front.posts[-1][2]
        assert store.spend_pair_code(PAIR_CODE) is None           # ended
        # a link whose code is not the live one ends nothing
        store.add_pair_code("Nn" * 16, via="Settings")
        assert bot["ns"]["_handle_pair_link"]("C-main", "t1", "m2", f"again {PAIR_LINK}")
        assert front.posts[-1][2] == A.pair_link_text(False)
        assert store.spend_pair_code("Nn" * 16) is not None
    finally:
        store.close()


def test_a_pairing_link_answer_that_fails_still_starts_no_model(bot):
    class _Down(_Reacts):
        def post(self, **kw):
            raise RuntimeError("chat is down")
    bot["ns"]["FRONTEND"] = _Down()
    assert bot["ns"]["_handle_pair_link"]("C-main", "t1", "m1", PAIR_LINK) is True


def test_the_gate_answers_a_pairing_link_before_anything_else_reads_it():
    """The turn's gate asks for a pairing link first (the `pair_link` turn
    recording runs it while the bot drains for a restart). Room and DM
    messages that hold one keep their own text (no prefix)."""
    bot_source.bind_private_state()
    from preprocessor.chatbot import room_scope
    assert room_scope._is_bot_command(PAIR_LINK) and room_scope._is_bot_command(f"see {PAIR_LINK} now")
    assert not room_scope._is_bot_command("see https://host.example.test/chat/ now")
    from preprocessor import signin_addresses as A
    assert A.pair_codes(f"a {PAIR_LINK} b host.example.test/%23tp={'Nn' * 16}") == [PAIR_CODE, "Nn" * 16]
    assert A.pair_codes("no link here") == []
    from plain_words import JARGON
    for ended in (True, False):
        assert not JARGON.search(A.pair_link_text(ended)) and "\u2014" not in A.pair_link_text(ended)
    # neither the link nor its code is logged
    handler = bot_source.block("def _end_pair_codes", "def _leave_out_signin_address")
    assert "{code}" not in handler and "{user_msg}" not in handler and "{codes}" not in handler


def test_a_pasted_address_leaves_its_code_out_of_the_web_chats_copy(bot, tmp_path):
    from chat.web_frontend import OWNER, WebFrontend
    web = WebFrontend.from_config({"port": 0, "tailscale_login": "owner@example.test",
                                   "public_url": "https://host.example.test/chat"},
                                  store_path=tmp_path / "web" / "webchat.sqlite",
                                  webui_dir=tmp_path / "webui", trusted_config=True)
    text = "here: http://localhost:8400/?code=made-up-secret-code&state=outlook-" + "Q" * 32
    row = web.store.add_message("main", mid=None, thread_key=None, author=OWNER, kind="message",
                                text=text)
    bot["ns"]["FRONTEND"] = web
    bot["ns"]["_leave_out_signin_address"]("main", row["thread_key"], row["id"], text)
    stored = web.store.message("main", row["id"])["text"]
    assert "made-up-secret-code" not in stored and "here:" in stored

    class _Slack(_Front):
        def update(self, ref, text):
            raise RuntimeError("cant_update_message")
    bot["ns"]["FRONTEND"] = _Slack()
    bot["ns"]["_leave_out_signin_address"]("C", "t", "m", text)   # Slack: no crash, readers redact


ADDRESS = "localhost:8400/?code=made-up-secret-code&state=outlook-" + "R" * 32


class _Msg:
    def __init__(self, text, bot=False):
        self.text, self.is_bot, self.is_self = text, bot, bot
        self.channel, self.msg_id, self.user_id, self.raw, self.files = "C", "m", "U-OWNER", {}, []
        self.posted_at, self.thread_key = time.time(), "t"


@pytest.mark.parametrize("pasted", [ADDRESS, "http://" + ADDRESS,
                                    "<http://" + ADDRESS.replace("&", "&amp;") + ">",
                                    ADDRESS.replace("localhost", "127.0.0.1")])
def test_a_pasted_address_reaches_no_model_with_its_code(pasted):
    """Each place that hands chat text to a model or keeps it for one: the
    thread history a turn reads, the chat the briefing reads, a default
    conversation title, the conversation index; and the bot's log, its
    kept words and a conversation's export pass the text through redact."""
    import chat_read
    import session_index
    import session_registry
    import signin_addresses as A
    secret = "made-up-secret-code"
    assert secret not in A.redact(f"see {pasted} please") and A.LEFT_OUT in A.redact(pasted)
    ns = {"FRONTEND": type("F", (), {"thread_replies": staticmethod(
        lambda ch, ts, n: [_Msg("connect Outlook"), _Msg("the link", bot=True), _Msg(pasted)])})(),
        "_signin_addresses": A, "log": type("L", (), {"error": staticmethod(lambda *a: None)})}
    exec(bot_source.block("def fetch_thread_history", "def _part_block"), ns)
    history = ns["fetch_thread_history"]("C", "t")
    assert "[User]: connect Outlook" in history and secret not in history and A.LEFT_OUT in history
    assert secret not in chat_read._sender_and_text(_Msg(pasted), "C", "U-BOT", lambda c, i: False)[1]
    assert secret not in session_registry.title_from_message(pasted)
    assert secret not in session_index._clean(f"[From the DM] {pasted}", 400)
    import re
    src = bot_source.text()
    assert "shown = _signin_addresses.redact(user_msg)[:80]" in src
    assert secret not in A.redact(f"here {pasted}")[:80]
    keep = bot_source.block("def _keep_owner_words", "kind, words = _ow.typed_words(text, raw)")
    assert "text = _addresses.redact(text)" in keep
    export = (REPO / "preprocessor" / "chatbot" / "context_export.py").read_text()
    assert "text = _addresses.redact(msg.text.strip())" in export


def test_ordinary_links_and_text_stay_as_they_are():
    import signin_addresses as A
    for text in ("see https://docs.example.test/x?code=1", "the dev server at localhost:3000?tab=2",
                 "mylocalhost:8400/?code=1 is not an address", "no address here"):
        assert A.redact(text) == text and not A.has_address(text), text


def test_the_slack_card_and_the_action_requests_know_the_signin_kind():
    from botcore.chat import action_requests, slack_frontend
    card = _chat.ConfirmationCard(kind="signin", title=":lock: *Sign in to Outlook again*",
                                  lines=O.card_lines(OWNER),
                                  actions=[_chat.CardAction("outlook_signin_start", "Sign in", {"nonce": "n"},
                                                            "primary", "sign in")])
    _text, blocks = slack_frontend.render_card(card)
    assert any(b.get("type") == "actions" for b in blocks)
    assert "signin" in action_requests.GATED and action_requests.ACTIONS["signin"] == "Sign in"


# ── the Graph gate's own sign-in (graph_gate_signin.py) ──────────────
# Where the gate holds the Microsoft sign-in, the gate makes the chat's:
# it mints the tap's token and checks it itself, keeps the verifier and
# the tokens in its memory and home, trades the code and checks the
# account. These run a real gate on a real socket, with the gate's own
# fake identity endpoint; the owner's side never reaches Microsoft.

import shutil  # noqa: E402
import socket  # noqa: E402

import graph_gate as gate_mod  # noqa: E402
import graph_gate_client as gate_client  # noqa: E402
import graph_gate_signin as GS  # noqa: E402

G = "https://graph.microsoft.com/v1.0"
CARD_ID = "made-up-card-nonce-0001"


@pytest.fixture
def sock_path():
    """A short socket path (macOS allows 104 bytes); the gate reads its
    caller's uid on Linux and on macOS."""
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("the gate reads its caller's uid on Linux and macOS only")
    d = tempfile.mkdtemp(prefix="gate-", dir="/tmp")
    path = os.path.join(d, "g.sock")
    yield path
    shutil.rmtree(d, ignore_errors=True)


def _serve(g, path, tmp_path, monkeypatch, uids=None):
    """Serve `g` on `path` to `uids` (this test's own uid), and point the
    owner's side at it as an installed gate."""
    server = gate_mod.serve(g, path, {os.geteuid()} if uids is None else uids)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    marker = tmp_path / "gate-enabled"
    marker.write_text("")
    monkeypatch.setenv("EA_GRAPH_GATE_SOCKET", path)
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(marker))
    monkeypatch.delenv("EA_GRAPH_GATE", raising=False)
    gate_client._info.update(at=0.0, value=None)
    return server


@pytest.fixture
def gated(ms, tmp_path, monkeypatch, sock_path):
    """An install whose gate makes the sign-in: the gate's cache holds the
    owner's account (the one the computer's sign-in made), its links and
    taps' tokens live in the gate's memory, its log is `lines`, and its
    own fake endpoint answers MSAL. The owner's fake endpoint stays
    silent: the owner's side never reaches Microsoft."""
    gate_fake = FakeMicrosoft()
    gate_fake.issued = 100                                  # its tokens differ from the first sign-in's
    monkeypatch.setattr(GS, "_HTTP_CLIENT", gate_fake)
    # The gate is no owner process: its cache goes through graph_client's
    # plain branch (a temp file renamed over the old), as in production.
    monkeypatch.setattr(gc, "_checked_token_io", lambda: False)
    monkeypatch.setattr(gc, "_cache", gc._load_cache())     # the gate's cache, in its memory
    clock = [time.time()]
    lines: list = []
    turned_on = gate_mod.chat_signin({"EA_GATE_CHAT_SIGNIN": "on"}, gc)   # root's setting, as main reads it
    signin = turned_on["signin"]
    signin._clock = lambda: clock[0]
    g = gate_mod.Gate(token_for=lambda kind: "made-up-gate-token", send=lambda *a, **k: (200, {}, b"{}"),
                      api_base=lambda: G, log=lines.append, account=lambda: {"account": OWNER},
                      clock=lambda: clock[0], **turned_on)
    server = _serve(g, sock_path, tmp_path, monkeypatch)
    yield {**ms, "gate": g, "signin": signin, "lines": lines, "gate_fake": gate_fake, "clock": clock,
           "owner_fake": ms["fake"]}
    server.shutdown()
    server.server_close()
    gate_client._info.update(at=0.0, value=None)


def _gate_tap(card=None) -> dict:
    """The owner's tap where the gate makes the sign-in: the card, its
    claim, request-confirm's token (the gate's) and begin."""
    nonce = O.new_card()
    assert O.claim_card(nonce) == "ok"
    return O.begin({"token": ga._mint_confirmation(O.TOKEN_ACTION, nonce, "made-up tap"), "nonce": nonce,
                    "card": card or {"channel": "C-card", "id": "card-1"}})


def _kept_in_the_gate(gated, out: dict) -> list[str]:
    """The link's verifier and nonce: values that never leave the gate."""
    flow = gated["signin"]._links[out["state"]]["flow"]
    return [flow["code_verifier"], flow["nonce"]]


def _owner_private_text(ms) -> str:
    return "\n".join(p.read_text(errors="replace") for p in ms["priv"].rglob("*") if p.is_file())


def test_where_the_gate_makes_the_sign_in_the_chat_signs_it_in_again(gated):
    assert O.available() == (True, "")
    assert O.check() == {"status": "ok", "account": OWNER}
    before = _refresh_tokens()
    out = _gate_tap()
    assert out["status"] == "link" and out["account"] == OWNER
    url = _link(out["text"])
    q = _query(url)
    assert urlsplit(url).hostname == "login.microsoftonline.com"
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert q["login_hint"] == OWNER and q["state"] == out["state"]
    assert q["state"].startswith(O.STATE_PREFIX) and q["redirect_uri"] == "http://localhost:8400"
    record = json.loads((gated["dir"] / f"{out['state']}.json").read_text())
    assert record["gate"] is True and "flow" not in record          # the flow is the gate's
    kept = _kept_in_the_gate(gated, out)
    for text in (json.dumps(out), _owner_private_text(gated), json.dumps(gated["lines"])):
        assert not any(s in text for s in kept)

    landed = gated["gate_fake"].authorize(url)
    res = O.finish(f"here it is <{landed.replace('&', '&amp;')}>")
    assert res["status"] == "ok" and OWNER in res["text"]
    assert res["card"] == {"channel": "C-card", "id": "card-1"}
    after = _refresh_tokens()
    assert after != before and any(t.startswith("made-up-refresh-") for t in after)
    held = json.loads(gc._cache.serialize())                    # the gate's memory has it too
    assert sorted(v["secret"] for v in held["RefreshToken"].values()) == after
    assert O.signed_in_at() and time.time() - O.signed_in_at() < 60
    assert gated["owner_fake"].calls == []                       # the owner's side never asked Microsoft
    assert {urlsplit(c[1]).hostname for c in gated["gate_fake"].calls} == {"login.microsoftonline.com"}
    ops = [(ln["op"], ln["verdict"]) for ln in gated["lines"]]
    assert ops == [("signin_confirm", "token"), ("signin_begin", "link"), ("signin_finish", "signed_in")]
    assert all(ln["uid"] == os.geteuid() for ln in gated["lines"])
    code = _query(landed)["code"]
    for text in (json.dumps(gated["lines"]), gated["log"].read_text(), _owner_private_text(gated)):
        for secret in (code, "made-up-access-", "made-up-refresh-", *kept):
            assert secret not in text, secret
    assert out["state"] not in json.dumps(gated["lines"])       # the gate's log names no link
    assert O.finish(landed)["status"] == "error"                 # once
    assert len(gated["gate_fake"].token_posts()) == 1


def test_the_gate_spends_only_a_token_it_issued_for_that_card(gated):
    """An owner process that skips the tap: no token, a forged one, the
    owner store's own (the gate never issued it), one for another card,
    one for another action, one too old, one used already. Each is
    refused by the gate, and each token is spent at its first try."""
    a = O.TOKEN_ACTION

    def begin(token, card=CARD_ID, action=a):
        return gate_client.signin_begin(token, card, action)

    for token in ("", "forged-made-up-token-value-0001", ga._create_confirmation(a, CARD_ID, "made-up")):
        got = begin(token)
        assert got["refused"] and got["reason"] == "no_confirmation"
    other = gate_client.signin_confirm(a, "made-up-card-nonce-0002")
    assert begin(other)["reason"] == "no_confirmation"
    assert begin(other, card="made-up-card-nonce-0002")["reason"] == "no_confirmation"   # spent
    with pytest.raises(gate_client.GateRefused):
        gate_client.signin_confirm("send", CARD_ID)              # the gate mints for a sign-in only
    token = gate_client.signin_confirm(a, CARD_ID)
    assert begin(token, action="send")["reason"] == "no_confirmation"
    old = gate_client.signin_confirm(a, CARD_ID)
    gated["clock"][0] += gate_mod.SIGNIN_TOKEN_FOR_S + 1
    assert begin(old)["reason"] == "no_confirmation"
    assert gated["gate_fake"].calls == []
    token = gate_client.signin_confirm(a, CARD_ID)
    assert begin(token)["ok"] is True
    assert begin(token)["reason"] == "no_confirmation"          # once
    assert gated["gate_fake"].token_posts() == []


def test_the_owner_side_needs_the_gates_token_as_well(gated):
    """begin as the bot runs it, with a token request-confirm would have
    minted with no gate (the owner store's alone): the owner's check
    passes, the gate's does not, and nothing reaches Microsoft."""
    nonce = O.new_card()
    O.claim_card(nonce)
    with pytest.raises(O.Refused) as e:
        O.begin({"token": ga._create_confirmation(O.TOKEN_ACTION, nonce, "made-up"), "nonce": nonce})
    assert "could not be confirmed" in e.value.text
    assert gated["gate_fake"].calls == [] and gated["lines"][-1]["verdict"] == "refused"


def test_request_confirm_says_so_when_the_gate_gives_no_token(gated, monkeypatch, capsys):
    import argparse

    def none(*a, **k):
        raise gate_client.GateRefused("made-up refusal")
    monkeypatch.setattr(gate_client, "signin_confirm", none)
    ga.cmd_request_confirm(argparse.Namespace(action=O.TOKEN_ACTION, message_id=CARD_ID,
                                              description="made-up tap", fingerprint=""))
    out = json.loads(capsys.readouterr().out)
    assert "token" not in out and "Graph gate" in out["error"]
    assert ga._load_pending() == {}


def test_the_assistants_account_is_not_served(ms, tmp_path, monkeypatch, sock_path):
    """The socket serves root and the owner's uid alone: any other uid (the
    assistant's) is refused before its request is read, for every step;
    the owner's side then sees no sign-in from the chat and names the
    computer's step."""
    gate_fake = FakeMicrosoft()
    monkeypatch.setattr(GS, "_HTTP_CLIENT", gate_fake)
    lines: list = []
    g = gate_mod.Gate(token_for=lambda k: "t", send=lambda *a, **k: (200, {}, b"{}"), api_base=lambda: G,
                      log=lines.append, signin=GS.SignIn(gc=gc, cache=gc._load_cache),
                      save_signin=lambda s: None)
    server = _serve(g, sock_path, tmp_path, monkeypatch, uids={os.geteuid() + 1})
    try:
        with pytest.raises(gate_client.GateRefused) as e:
            gate_client.signin_confirm(O.TOKEN_ACTION, CARD_ID)
        assert "owner's processes only" in str(e.value)
        for got in (gate_client.signin_begin("made-up-token-value-0000001", CARD_ID, O.TOKEN_ACTION),
                    gate_client.signin_finish({"state": "outlook-" + "A" * 32, "code": "made-up"})):
            assert got["refused"] and "owner's processes only" in got["why"]
        ok, why = O.available()
        assert not ok and O.GATE_STEP in why
        assert lines == [] and gate_fake.calls == []
    finally:
        server.shutdown()
        server.server_close()
        gate_client._info.update(at=0.0, value=None)


def test_a_sign_in_as_another_account_is_refused_by_the_gate(gated):
    before = gated["cache"].read_bytes()
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]), OTHER, OTHER_OID)
    res = O.finish(landed)
    assert res["status"] == "error" and f"You signed in as {OTHER}, not {OWNER}" in res["text"]
    assert gated["cache"].read_bytes() == before and O.signed_in_at() is None
    assert OTHER not in gc._cache.serialize()
    assert (gated["lines"][-1]["verdict"], gated["lines"][-1]["why"]) == ("refused", "another_account")


def test_an_expired_link_is_refused_by_the_owner_side_and_by_the_gate(gated, monkeypatch):
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    later = time.time() + O.LINK_TTL_S + 5
    with monkeypatch.context() as m:
        m.setattr(O.time, "time", lambda: later)
        res = O.finish(landed)
    assert res["status"] == "error" and "more than 15 minutes old" in res["text"]
    assert not any(ln["op"] == "signin_finish" for ln in gated["lines"])   # the gate was not asked
    # An owner process that skips the owner's record: the gate's own clock.
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    gated["clock"][0] += GS.LINK_TTL_S + 5
    got = gate_client.signin_finish(_query(landed))
    assert got["refused"] and got["reason"] == "expired"
    assert gated["gate_fake"].token_posts() == []


def _race(n, fn):
    barrier, results = threading.Barrier(n), []

    def run():
        barrier.wait()
        results.append(fn())
    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def test_two_pastes_at_once_trade_the_code_once_at_the_gate(gated):
    """Six pastes of one address at once, through the owner's side and,
    skipping it, straight to the gate: one claim wins, one code trade."""
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    results = _race(6, lambda: O.finish(landed))
    assert sorted(r["status"] for r in results) == ["error"] * 5 + ["ok"]
    assert len(gated["gate_fake"].token_posts()) == 1
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    results = _race(6, lambda: gate_client.signin_finish(_query(landed)))
    assert sorted(str(r.get("reason")) for r in results) == ["signed_in"] + ["unknown"] * 5
    assert len(gated["gate_fake"].token_posts()) == 2


@pytest.mark.parametrize("setting", [None, "", "off", "yes", "ON "])
def test_the_chat_sign_in_is_on_only_where_root_said_on(setting):
    env = {} if setting is None else {"EA_GATE_CHAT_SIGNIN": setting}
    got = gate_mod.chat_signin(env, gc)
    assert ("signin" in got) is (setting == "ON ")      # "on", any case, trimmed
    g = gate_mod.Gate(token_for=lambda k: "t", send=lambda *a, **k: (200, {}, b"{}"), api_base=lambda: G,
                      log=lambda line: None, **got)
    assert ("signin" in g.handle({"op": "info"}, (1000, 1))) is (setting == "ON ")
    if "signin" not in got:
        refused = g.handle({"op": "signin_confirm", "action": O.TOKEN_ACTION, "id": CARD_ID}, (1000, 1))
        assert refused["refused"] and "no sign-in from the chat" in refused["why"]


def test_only_the_root_flag_turns_the_chat_sign_in_on():
    """The setting lives in the root-owned gate.env. The installer's repair
    keeps what is set, --update leaves gate.env alone, and the one line that
    writes the setting is the --chat-sign-in flag's."""
    script = (REPO / "deploy" / "enable-graph-gate.sh").read_text()

    def body(name):
        return re.search(rf"^{name}\(\)\{{\n(.*?)^\}}", script, re.M | re.S).group(1)
    assert "EA_GATE_CHAT_SIGNIN" not in body("update")
    assert "EA_GATE_CHAT_SIGNIN)=" in body("write_env")                # kept on a repair, never added
    writers = [ln for ln in script.splitlines() if "EA_GATE_CHAT_SIGNIN=%s" in ln or "gate_setting EA_GATE_CHAT_SIGNIN" in ln]
    assert len(writers) == 1 and writers[0].strip() in body("chat_sign_in")
    assert "--chat-sign-in) chat_sign_in" in script and "--chat-sign-in on|off" in script


def test_an_older_gate_or_one_with_the_chat_sign_in_off_keeps_the_computers_step(
        bot, ms, tmp_path, monkeypatch, sock_path):
    """A gate installed before its sign-in from the chat, or one where root
    left it off: its `info` names no "signin", so the chat names the
    computer's step as before, no card is posted, request-confirm mints
    the owner store's token alone, and the light keeps the computer's step."""
    lines: list = []
    old = gate_mod.Gate(token_for=lambda k: "t", send=lambda *a, **k: (200, {}, b"{}"), api_base=lambda: G,
                        log=lines.append, account=lambda: {"account": OWNER},
                        **gate_mod.chat_signin({"EA_GATE_CHAT_SIGNIN": "off"}, gc))
    server = _serve(old, sock_path, tmp_path, monkeypatch)
    try:
        assert gate_client.info(fresh=True)["ok"] and "signin" not in gate_client.info()
        ok, why = O.available()
        assert not ok and O.GATE_STEP in why and why == ":information_source: " + O._gate_line()
        nonce = O.new_card()
        O.claim_card(nonce)
        token = _mint(nonce)
        assert lines == []                                   # no token asked of the old gate
        for step in (O.check, lambda: O.begin({"token": token, "nonce": nonce})):
            with pytest.raises(O.Refused) as e:
                step()
            assert O.GATE_STEP in e.value.text
        assert bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
        assert bot["cards"] == [] and O.GATE_STEP in bot["posts"][-1][2]
        ctx = _light_ctx(ms, tmp_path)
        _sentinel_says_signed_out(ctx, NOW - 60)
        [c] = L.src_sentinel(ctx)
        assert c.action is None and c.todo == L.SENTINEL_WORDS["mail_sign_in"][3]
        assert ms["fake"].calls == []
    finally:
        server.shutdown()
        server.server_close()
        gate_client._info.update(at=0.0, value=None)


def test_the_bot_signs_the_gate_in_from_a_tap(bot, gated):
    bot["ns"]["_mint_outlook_token"] = lambda nonce: ga._mint_confirmation(O.TOKEN_ACTION, nonce, "made-up tap")
    assert bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    card = bot["cards"][0][2]
    assert any(OWNER in line for line in card.lines)
    _press(bot, card)
    link = bot["statuses"][-1][2]
    assert "login.microsoftonline.com" in link and OWNER in link
    landed = gated["gate_fake"].authorize(_link(link))
    assert bot["ns"]["_handle_outlook_signin"]("C-dm", None, "m3", landed)
    assert bot["statuses"][-1] == ("C-dm", "card-9", bot["ns"]["OUTLOOK_SIGNED_IN"])
    assert "signed in again" in bot["posts"][-1][2] and gated["owner_fake"].calls == []


def test_the_light_offers_sign_in_again_and_clears_through_the_gate(gated, tmp_path):
    ctx = _light_ctx(gated, tmp_path)
    _sentinel_says_signed_out(ctx, time.time() - 60)
    [c] = L.src_sentinel(ctx)
    assert c.action == {"label": "Sign in again", "say": "connect Outlook"} and c.todo == L.OUTLOOK_CHAT_TODO
    out = _gate_tap()
    assert O.finish(gated["gate_fake"].authorize(_link(out["text"])))["status"] == "ok"
    assert L.src_sentinel(ctx) == []


def test_a_refresh_the_gate_saved_meanwhile_stays(gated, monkeypatch):
    """The trade goes into a cache of its own with no lock held; the save
    merges it into the gate's file under the cache lock and reads the
    gate's memory again from the file, all under the gate's token lock,
    so a refresh saved while Microsoft answered stays in both."""
    import fcntl
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    real_post = gated["gate_fake"].post

    def post_while_the_gate_refreshes(url, *a, **kw):
        doc = json.loads(gated["cache"].read_text())
        doc.setdefault("RefreshToken", {})["made-up-chat-client-key"] = {
            "secret": "made-up-chat-refresh", "credential_type": "RefreshToken"}
        gc._write_cache_file(json.dumps(doc))
        gc._cache.deserialize(json.dumps(doc))
        return real_post(url, *a, **kw)

    monkeypatch.setattr(gated["gate_fake"], "post", post_while_the_gate_refreshes)
    held = []
    real_write = gc._write_cache_locked

    def write_and_see_the_locks(serialized):
        fd = os.open(gc.CACHE_FILE.with_suffix(".lock"), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held.append("no cache lock")
        except BlockingIOError:
            held.append("both" if gated["gate"]._lock.locked() else "no token lock")
        finally:
            os.close(fd)
        return real_write(serialized)

    monkeypatch.setattr(gc, "_write_cache_locked", write_and_see_the_locks)
    assert O.finish(landed)["status"] == "ok"
    tokens = _refresh_tokens()
    assert "made-up-chat-refresh" in tokens and any(t.startswith("made-up-refresh-") for t in tokens)
    in_memory = json.loads(gc._cache.serialize())
    assert sorted(v["secret"] for v in in_memory["RefreshToken"].values()) == tokens
    # The test's own write ran with neither lock of the gate's held; the
    # save, with both.
    assert held[-1] == "both"


def test_the_gate_gives_no_link_and_keeps_no_sign_in_its_log_cannot_record(gated):
    lines = gated["lines"]

    def log(line):
        if line.get("verdict") in ("link", "signed_in"):
            raise OSError("made-up full disk")
        lines.append(line)
    gated["gate"]._log = log
    with pytest.raises(O.Refused):
        _gate_tap()
    assert gated["signin"].open_links() == 0                   # the link was dropped
    gated["gate"]._log = lines.append
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    before = gated["cache"].read_bytes()
    gated["gate"]._log = log
    res = O.finish(landed)
    assert res["status"] == "error" and "could not record or keep" in res["text"]
    assert gated["cache"].read_bytes() == before and O.signed_in_at() is None


def test_the_gates_sign_in_stays_on_microsofts_host_and_a_loopback_redirect(gated, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(gc, "AUTHORITY", "https://login.example.test/common")
        with pytest.raises(O.Refused) as e:
            _gate_tap()
        assert "authority" in e.value.text and O.GATE_STEP in e.value.text
    with monkeypatch.context() as m:
        m.setattr(gc, "_use_confidential", lambda: True)
        m.setattr(gc, "GRAPH_REDIRECT_URI", "https://redirect.example.test/cb")
        with pytest.raises(O.Refused) as e:
            _gate_tap()
        assert "redirect" in e.value.text
    assert gated["gate_fake"].calls == []
    assert [ln["why"] for ln in gated["lines"] if ln["verdict"] == "refused"] == ["authority", "redirect"]


def test_the_gates_refusals_are_reason_codes_and_plain_words(gated):
    out = _gate_tap()
    res = O.finish(f"http://localhost:8400/?error=access_denied&state={out['state']}")
    assert res["status"] == "error" and "you did not allow the access" in res["text"]
    out = _gate_tap()
    q = {"error": "server_error", "state": out["state"],
         "error_description": "see <https://example.test|this> [now](x) @here"}
    got = gate_client.signin_finish(q)
    assert got["reason"] == "provider" and got["error"] == "server_error"
    assert not set(got["detail"]) & set("<>[]()|/@") and "here" in got["detail"]
    out = _gate_tap()
    res = O.finish(f"http://localhost:8400/?error=server_error&error_description=see+%3Chttps%3A%2F%2F"
                   f"example.test%7Cthis%3E+%5Bnow%5D%28x%29&state={out['state']}")
    assert res["status"] == "error" and "<" not in res["text"] and "[" not in res["text"]
    assert gated["gate_fake"].token_posts() == []


def test_no_more_than_four_links_wait_at_the_gate(gated):
    for _ in range(GS.MAX_LINKS):
        assert _gate_tap()["status"] == "link"
    with pytest.raises(O.Refused) as e:
        _gate_tap()
    assert "Too many" in e.value.text
    gated["clock"][0] += GS.LINK_TTL_S + 1
    assert _gate_tap()["status"] == "link"                     # the old links ended


def test_the_gate_names_its_account_while_its_sign_in_is_gone(gated):
    def gone():
        raise RuntimeError("Graph token expired and no refresh token available")
    gated["gate"]._account = gone
    got = gate_client.info(fresh=True)
    assert got["signed_in"] is False and got["signin"] == {"version": 1, "account": OWNER}
    assert O.check() == {"status": "ok", "account": OWNER}


def test_a_gate_with_no_account_names_the_first_sign_in(gated):
    gated["cache"].unlink()
    gc._cache.deserialize("{}")
    gate_client._info.update(at=0.0, value=None)
    with pytest.raises(O.Refused) as e:
        O.check()
    assert O.GATE_STEP in e.value.text and "no Outlook sign-in to renew" in e.value.text


def test_a_pasted_gate_address_reaches_no_model_and_a_lookalike_gets_the_warning(gated):
    import signin_addresses as A
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    code = _query(landed)["code"]
    assert O.owns_redirect(landed) and code not in A.redact(f"here {landed}")
    lookalike = f"http://localhost:8400/?code=made-up-lookalike&state=outlook-{'L' * 32}"
    res = O.finish(lookalike)
    assert "did not come from a link I sent" in res["text"]
    assert not any(ln["op"] == "signin_finish" for ln in gated["lines"])   # the gate was not asked
    assert O.finish(landed)["status"] == "ok"
    for text in (json.dumps(gated["lines"]), gated["log"].read_text(), _owner_private_text(gated)):
        assert code not in text


# ── the review's cases: time limits, the save, denial, the link's host ──

def test_a_slow_trade_keeps_nothing_and_its_link_is_spent(gated, monkeypatch):
    """A trade that takes longer than the gate's deadline is dropped, and
    the link with it: the owner hears that nothing changed, and nothing
    does, now or later. The owner's wait is longer than the deadline."""
    assert gate_client.SIGNIN_WAIT_S >= GS.FINISH_DEADLINE_S + 15
    monkeypatch.setattr(GS, "FINISH_DEADLINE_S", 0.2)
    before = gated["cache"].read_bytes()
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    real_post = gated["gate_fake"].post

    def slow(*a, **kw):
        time.sleep(0.5)
        return real_post(*a, **kw)
    monkeypatch.setattr(gated["gate_fake"], "post", slow)
    got = gate_client.signin_finish(_query(landed))
    assert got["refused"] and (got["reason"], got["detail"]) == ("trade_failed", "timeout")
    assert gated["cache"].read_bytes() == before
    # Dropped as it came back: the log never says it was kept.
    assert [ln["verdict"] for ln in gated["lines"] if ln["op"] == "signin_finish"] == ["refused"]
    assert gate_client.signin_finish(_query(landed))["reason"] == "unknown"   # the link is spent


def test_a_save_that_waits_past_the_deadline_keeps_nothing(gated, monkeypatch):
    """The trade came back in time, but the token lock was held past the
    deadline: the gate keeps nothing and says so."""
    monkeypatch.setattr(GS, "FINISH_DEADLINE_S", 0.3)
    before = gated["cache"].read_bytes()
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))
    results = []
    with gated["gate"]._lock:                                  # a refresh that does not end
        t = threading.Thread(target=lambda: results.append(gate_client.signin_finish(_query(landed))))
        t.start()
        for _ in range(100):
            if gated["gate_fake"].token_posts():
                break
            time.sleep(0.02)
        time.sleep(0.5)
    t.join(timeout=30)
    assert results[0]["refused"] and results[0]["detail"] == "timeout"
    assert gated["cache"].read_bytes() == before
    assert ("signin_finish", "refused") == (gated["lines"][-1]["op"], gated["lines"][-1]["verdict"])


def test_a_save_the_file_refuses_changes_neither_file_nor_memory(gated, monkeypatch):
    before_file, before_memory = gated["cache"].read_bytes(), gc._cache.serialize()
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))

    def refuse(_serialized):
        raise OSError("made-up read-only disk")
    monkeypatch.setattr(gc, "merge_cache_file", refuse)
    res = O.finish(landed)
    assert res["status"] == "error" and "could not record or keep" in res["text"]
    assert gated["cache"].read_bytes() == before_file and gc._cache.serialize() == before_memory


def test_the_save_takes_memory_from_the_merged_object_not_a_read_back(gated, monkeypatch):
    """Memory gets the new sign-in from the object in hand; a read of the
    file after the merge, which could fail or differ, is never made."""
    out = _gate_tap()
    landed = gated["gate_fake"].authorize(_link(out["text"]))

    def no_read_back(_path):
        raise AssertionError("the save read the cache file back")
    monkeypatch.setattr(gc, "_read_auth_text", no_read_back)
    # merge_cache_file reads the file it merges into; here it writes what it
    # is given, so the only reads left would be the save's own.
    monkeypatch.setattr(gc, "merge_cache_file", gc._write_cache_file)
    assert O.finish(landed)["status"] == "ok"
    memory = json.loads(gc._cache.serialize())
    assert "made-up-refresh-101" in {v["secret"] for v in memory["RefreshToken"].values()}


def test_minting_is_limited_and_a_card_keeps_one_token_and_one_link(gated):
    """An owner process with no tap can take the taps' tokens for a while:
    denial only. Each card holds one token and one link; a new one ends the
    old; minting stops after SIGNIN_MINTS in its window."""
    a = O.TOKEN_ACTION
    first = gate_client.signin_confirm(a, CARD_ID)
    second = gate_client.signin_confirm(a, CARD_ID)              # the card's newer token
    assert gate_client.signin_begin(first, CARD_ID, a)["reason"] == "no_confirmation"
    assert gate_client.signin_begin(second, CARD_ID, a)["ok"] is True
    third = gate_client.signin_confirm(a, CARD_ID)
    assert gate_client.signin_begin(third, CARD_ID, a)["ok"] is True
    assert gated["signin"].open_links() == 1                     # the card's older link ended
    for n in range(gate_mod.SIGNIN_MINTS - 3):
        gate_client.signin_confirm(a, f"made-up-card-nonce-01{n:02d}")
    with pytest.raises(gate_client.GateRefused) as e:
        gate_client.signin_confirm(a, "made-up-card-nonce-0999")
    assert "too many sign-in taps" in str(e.value)
    gated["clock"][0] += gate_mod.SIGNIN_MINT_WINDOW_S + 1
    assert gate_client.signin_confirm(a, "made-up-card-nonce-0999")


class _ElsewhereMicrosoft(FakeMicrosoft):
    """A discovery document whose sign-in page is on another host."""

    def get(self, url, params=None, headers=None, **kw):
        resp = super().get(url, params=params, headers=headers, **kw)
        if "openid-configuration" in url:
            doc = json.loads(resp.text)
            doc["authorization_endpoint"] = "https://login.example.test/oauth2/v2.0/authorize"
            resp = _Resp(200, doc)
        return resp


def test_a_link_to_another_host_is_never_given(gated, monkeypatch):
    """The gate checks the link it made: a sign-in page anywhere but
    Microsoft's login host is refused, whatever the discovery said."""
    elsewhere = _ElsewhereMicrosoft()
    monkeypatch.setattr(GS, "_HTTP_CLIENT", elsewhere)
    with pytest.raises(O.Refused) as e:
        _gate_tap()
    assert "authority" in e.value.text
    assert gated["signin"].open_links() == 0
    assert gated["lines"][-1]["why"] == "authority"


def _with_owner_client_info(landed: str) -> str:
    """The landed address with the owner's client_info in place of the one
    the provider put there."""
    owner_info = base64.urlsafe_b64encode(
        json.dumps({"uid": OWNER_OID, "utid": TENANT}).encode()).decode().rstrip("=")
    return re.sub(r"client_info=[^&]+", f"client_info={owner_info}", landed)


def test_the_owners_client_info_in_the_address_does_not_pass_another_account(gated):
    """The account is the token answer's own, never the address's: a
    sign-in as someone else with the owner's client_info pasted in is
    refused at the gate."""
    before = gated["cache"].read_bytes()
    out = _gate_tap()
    landed = _with_owner_client_info(gated["gate_fake"].authorize(_link(out["text"]), OTHER, OTHER_OID))
    res = O.finish(landed)
    assert res["status"] == "error" and f"You signed in as {OTHER}" in res["text"]
    assert gated["cache"].read_bytes() == before


def test_the_owners_client_info_in_the_address_does_not_pass_another_account_owner_side(ms):
    before = ms["cache"].read_bytes()
    out = _tap()
    landed = _with_owner_client_info(ms["fake"].authorize(_link(out["text"]), OTHER, OTHER_OID))
    res = O.finish(landed)
    assert res["status"] == "error" and f"You signed in as {OTHER}" in res["text"]
    assert ms["cache"].read_bytes() == before


def test_the_marker_override_is_the_owners_alone_and_fails_closed(ms, tmp_path, monkeypatch):
    """EA_GRAPH_GATE_MARKER (a test hook) can send an owner process past the
    gate to the owner's own sign-in. Nothing the resident writes sets it:
    the bot's units read owner-private env files, the mediator builds its
    children's environment, and ~/.ea/.env is read through an allowlist
    that does not name it. And on a gate install the owner's own sign-in
    has no account to renew (the installer took the owner's token files),
    so it refuses."""
    assert "EA_GRAPH_GATE_MARKER" not in owner_trust.DOTENV_SETTING_KEYS
    assert "EA_GRAPH_GATE_MARKER" not in owner_trust.SECRET_KEYS
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(tmp_path / "pointed-elsewhere"))
    ms["cache"].unlink()                                         # a gate install: no owner token file
    with pytest.raises(O.Refused) as e:
        O.check()
    assert O.FIRST_STEP in e.value.text and ms["fake"].calls == []


def test_beside_an_installed_gate_the_owner_side_refuses_whatever_the_environment(ms, tmp_path,
                                                                                   monkeypatch):
    """Where root installed the gate, the owner's own sign-in never runs,
    even in a process whose EA_GRAPH_GATE_MARKER points elsewhere and with
    an owner cache that holds the account (#891): check, begin and finish
    each read root's marker at its fixed path and name the gate's step,
    and nothing reaches Microsoft or the owner's cache."""
    import graph_gate_client as gate_client
    nonce = O.new_card()
    O.claim_card(nonce)
    token = _mint(nonce)
    out = O.begin({"token": token, "nonce": nonce, "card": {"channel": "C", "id": "m"}})
    landed = ms["fake"].authorize(_link(out["text"]))            # a link made before root installed it
    before = ms["cache"].read_bytes()
    ms["fake"].calls.clear()
    root = tmp_path / "root-gate-enabled"
    root.write_text("")
    monkeypatch.setattr(gate_client, "ROOT_MARKER", str(root))
    monkeypatch.setenv("EA_GRAPH_GATE_MARKER", str(tmp_path / "pointed-elsewhere"))
    assert not O.gate_on() and O.gate_installed()
    ok, why = O.available()
    assert not ok and O.GATE_STEP in why
    with pytest.raises(O.Refused) as e:
        O.check()
    assert O.GATE_STEP in e.value.text
    nonce2 = O.new_card()
    O.claim_card(nonce2)
    token2 = _mint(nonce2)
    with pytest.raises(O.Refused) as e:
        O.begin({"token": token2, "nonce": nonce2})
    assert O.GATE_STEP in e.value.text
    res = O.finish(landed)
    assert res["status"] == "error" and "Graph gate holds the Outlook sign-in" in res["text"]
    assert ms["fake"].calls == [] and ms["cache"].read_bytes() == before
    # The refused begin spent neither the tap's token nor the card.
    monkeypatch.setattr(gate_client, "ROOT_MARKER", str(tmp_path / "gone"))
    assert O.begin({"token": token2, "nonce": nonce2})["status"] == "link"


def _age(state, seconds):
    """A link's record made `seconds` ago."""
    path = O._dir() / f"{state}.json"
    rec = json.loads(path.read_text())
    rec["created"] = time.time() - seconds
    path.write_text(json.dumps(rec))


def test_a_link_past_its_time_is_dropped_with_its_card_after_a_restart(ms):
    old = _tap({"channel": "C-card", "id": "card-old"})
    fresh = _tap({"channel": "C-card", "id": "card-fresh"})
    _age(old["state"], 16 * 60)
    _age(fresh["state"], 5 * 60)
    assert O.drop_expired_links() == [{"channel": "C-card", "id": "card-old"}]
    assert O.drop_expired_links() == []                    # each link ends once
    late = O.finish(ms["fake"].authorize(_link(old["text"])))
    assert late["status"] == "error" and "card" not in late
    assert O.finish(ms["fake"].authorize(_link(fresh["text"])))["status"] == "ok"   # a link still in time works


def test_the_bots_sweep_takes_an_old_link_off_its_card(bot):
    bot["ns"]["_handle_outlook_signin"]("C-main", "t1", "m1", "connect Outlook")
    _press(bot, bot["cards"][0][2])
    link = bot["statuses"][-1]
    assert "login.microsoftonline.com" in link[2]
    [state] = [p.stem for p in O._dir().glob(O.STATE_PREFIX + "*.json")]
    bot["ns"]["_LAST_LINK_SWEEP"][0] = 0.0
    bot["ns"]["_sweep_outlook_links"]()
    assert bot["statuses"][-1] == link                      # still in time: the card keeps its link
    _age(state, 16 * 60)
    bot["ns"]["_LAST_LINK_SWEEP"][0] = 0.0
    bot["ns"]["_sweep_outlook_links"]()
    assert bot["statuses"][-1] == ("C-dm", "card-9", O.expired_text())


# ── a registration with no redirect for the chat ─────────────────────

def test_the_link_names_the_redirect_only_for_a_registration_made_for_the_computer(ms, monkeypatch):
    monkeypatch.setattr(gc, "CLIENT_PATH", "custom")
    monkeypatch.setattr(gc, "GRAPH_AUTH_METHOD", "device_code")
    text = _tap()["text"]
    assert "AADSTS50011" in text and O.FIRST_STEP in text and "http://localhost" in text
    assert "Mobile and desktop applications" in text
    assert "—" not in text and not JARGON.search(text)
    for client, method in (("custom", "interactive"), ("custom", ""), ("published", "device_code")):
        monkeypatch.setattr(gc, "CLIENT_PATH", client)
        monkeypatch.setattr(gc, "GRAPH_AUTH_METHOD", method)
        assert "AADSTS50011" not in _tap()["text"], (client, method)


@pytest.mark.parametrize("error,description", [
    ("invalid_request", "AADSTS50011: The redirect URI does not match the ones configured"),
    ("redirect_uri_mismatch", ""),
])
def test_a_redirect_mismatch_coming_back_says_the_registration_cannot_sign_in_here(ms, error, description):
    from urllib.parse import quote_plus
    out = _tap()
    res = O.finish(f"http://localhost:8400/?error={error}&error_description={quote_plus(description)}"
                   f"&state={out['state']}")
    assert res["status"] == "error"
    assert "cannot sign in here" in res["text"] and O.FIRST_STEP in res["text"]
    assert "Option B" in res["text"] and "—" not in res["text"]
