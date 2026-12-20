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
"""
from __future__ import annotations

import base64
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
    """What the bot's tap does: request-confirm, bound to the card's nonce."""
    return ga._create_confirmation(action, nonce, "made-up tap")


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
    log = ms["log"].read_text()
    assert '"event": "signed_in"' in log
    code = _query(landed)["code"]
    for secret in (code, out["state"], "made-up-refresh", "made-up-access", "login.microsoftonline"):
        assert secret not in log, secret


def test_the_same_address_twice_is_refused_the_second_time(ms):
    out = _tap()
    landed = ms["fake"].authorize(_link(out["text"]))
    assert O.finish(landed)["status"] == "ok"
    with pytest.raises(O.Refused) as e:
        O.finish(landed)
    assert "does not match" in e.value.text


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
    deny = (REPO / "scripts" / "disallowed-tools.txt").read_text()
    for line in ("Bash(python3 *outlook_signin.py *)", "Bash(*outlook_signin.py *)",
                 "Bash(python3 -c *outlook_signin*)", "Bash(*graph_actions.py request-confirm *)"):
        assert line in deny, line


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
    def __init__(self):
        self.posts: list[tuple] = []

    def post(self, channel=None, thread_ts=None, text="", **kw):
        self.posts.append((channel, thread_ts, text))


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
    front, app, threads = _Front(), _Registry(), _Threads()
    statuses, cards, reactions = [], [], []
    ns = {"__file__": str(REPO / "preprocessor" / "chatbot" / "rooms.py"), "Path": Path, "sys": sys,
          "json": json, "threading": threads, "_chat": _chat, "app": app, "FRONTEND": front,
          "_active_lock": threading.Lock(), "_active_threads": set(),
          "_swap_reaction": lambda ch, ts, old, new: reactions.append(new),
          "_verify_button_user": lambda ev: ev.user_id == "U-OWNER",
          "_reject_if_stale_confirmation": lambda ev, label: False,
          "_card_value": lambda ev: ev.value if isinstance(ev.value, dict) else {},
          "_replace_buttons_with_status": lambda ch, ts, text: statuses.append((ch, ts, text)),
          "_deliver_confirmation": lambda ch, ts, card, what, kind: (cards.append((ch, ts, card, kind))
                                                                    or ("C-dm", "card-9")),
          "log": type("L", (), {k: staticmethod(lambda *a: None) for k in ("info", "warning", "error")})}
    exec(bot_source.block("# ── Outlook signs in again from the chat", "def _open_channel_action"), ns)
    ns["_outlook_signin_mod"] = lambda: O
    ns["_run_outlook_signin"] = _in_process
    ns["_mint_outlook_token"] = lambda nonce: _mint(nonce)
    return {"ns": ns, "app": app, "posts": front.posts, "statuses": statuses, "cards": cards,
            "reactions": reactions, "timers": threads.timers, "fake": ms["fake"]}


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
    assert cmd.index("_handle_outlook_signin(") < cmd.index("_handle_google_signin(")
    assert "_is_outlook_signin_text(text)" in bot_source.block("def _is_bot_command", "# How long")
    src = bot_source.text()
    for verb in ("check", "begin", "finish"):
        assert f'_run_outlook_signin("{verb}"' in src
    assert "input=request" in bot_source.block("def _run_outlook_signin", "def _mint_outlook_token")


def test_the_bots_log_keeps_the_code_of_a_pasted_outlook_address_out():
    import re
    src = (REPO / "ea-chat-bot.py").read_text()
    pattern = re.search(r're\.search\(r"(https\?://\(\?:localhost[^"]+)"', src).group(1)
    address = "http://localhost:8400/?code=made-up&state=outlook-" + "A" * 32
    assert O.owns_redirect(address) and re.search(pattern, address, re.I)


def test_the_slack_card_and_the_action_requests_know_the_signin_kind():
    from botcore.chat import action_requests, slack_frontend
    card = _chat.ConfirmationCard(kind="signin", title=":lock: *Sign in to Outlook again*",
                                  lines=O.card_lines(OWNER),
                                  actions=[_chat.CardAction("outlook_signin_start", "Sign in", {"nonce": "n"},
                                                            "primary", "sign in")])
    _text, blocks = slack_frontend.render_card(card)
    assert any(b.get("type") == "actions" for b in blocks)
    assert "signin" in action_requests.GATED and action_requests.ACTIONS["signin"] == "Sign in"
