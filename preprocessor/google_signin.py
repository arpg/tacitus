#!/usr/bin/env python3
"""Google sign-in from the chat: a link the user taps, an address they paste.

Why it exists. The person an install serves may have no terminal. Google's
desktop clients send a finished sign-in to a loopback address
(http://localhost:8400), which a phone cannot reach: the browser shows a
page that does not load, with the sign-in code in its address. The user
pastes that address into the chat, and the bot, an owner process, trades
the code for a token. The code is worth nothing without the PKCE verifier,
which stays in the owner-private directory, and Google takes it once.

The flow, owner side only (the bot; never the resident, never mediated):

    start(account, service)  the sign-in link; its state and verifier wait in
                             <private dir>/google-signin/<state>.json
    find_redirect(text)      the (state, code, error) a pasted address holds
    finish(text)             trades the code, saves the token, checks it

How a link is asked for: the user says `connect Google Drive <account>`,
`connect Google Calendar <account>` or `connect Gmail <account>` in the
chat, or the EA stages ~/.ea/state/pending-google-signin.json with
{"account": "<account>", "service": "drive" | "calendar" | "gmail"} and the
bot posts the link (ea-chat-bot.py, the staged-action protocol). The
terminal sign-ins (`drive_client.py setup`, `google_calendar_client.py
--setup`, `gmail_client.py --setup`) stay for an install with no chat.

SERVICES names what a sign-in is for: the scopes its client asks for today
(a test holds each list to the client's own), the client's own save, so
the token lands in the file that client reads, and a call that names the
account. Gmail asks for label changes (gmail.modify) only when the
account's Gmail token allows them already, the choice `gmail_client.py
setup --labels` made: a sign-in here keeps that choice and never widens a
token. A person who has no Gmail token yet can ask for label changes in
the same message, `connect Gmail <account> with labels`, where the client
may ask for them (published_apps.gmail_labels_offered); never by default,
never from a staged file (the resident's), and never for an account whose
token exists without them (that stays the terminal's `--labels`). A box the person unticks on Google's screen for such a scope is
left out of the saved token; a box for a scope the client needs fails
the sign-in.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

try:
    import release_packages  # noqa: F401  (this release's pinned packages first, docs/updates.md)
except ModuleNotFoundError:  # imported as preprocessor.<module>
    from preprocessor import release_packages  # noqa: F401
try:
    import brand as _brand
    import drive_client as _drive
    import owner_trust as _owner_trust
    import published_apps as _published
    import signin_addresses as _addresses
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import brand as _brand
    from preprocessor import drive_client as _drive
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import published_apps as _published
    from preprocessor import signin_addresses as _addresses

REDIRECT_URI = "http://localhost:8400"
PENDING_TTL_S = 2 * 24 * 3600
# How long a used link's mark stays, so a second paste of its address hears
# it was used: an hour after the claim (its time of change).
USED_TTL_S = 3600
_STATE_RE = re.compile(r"[A-Za-z0-9_-]{20,64}")
_EMAIL_RE = re.compile(r"^[^@\s/\\<>]+@[^@\s/\\<>]+\.[^@\s/\\<>]+$")
# The bot's own command: "connect Google Drive you@gmail.com", "connect
# Google Calendar ...", "connect Gmail ...". A calendar needs the word
# Google: "connect my calendar" may mean Outlook.
COMMAND_RE = re.compile(
    r"^\s*connect\s+(?:my\s+)?(?P<what>(?:google\s+)?drive|google\s+calendar|gmail|google\s+mail)\b"
    r"(?:\s+(?:for|as|with)\b)?\s*(?P<account>\S+@\S+?)?"
    r"(?P<labels>\s+(?:with|and)\s+(?:gmail\s+)?labels?(?:\s+changes?)?)?\s*[.!]?\s*$",
    re.I)
# The service each command word names.
_COMMAND_SERVICE = {"drive": "drive", "calendar": "calendar", "gmail": "gmail", "mail": "gmail"}


def _calendar():
    try:
        import google_calendar_client as mod
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import google_calendar_client as mod
    return mod


def _gmail():
    try:
        import gmail_client as mod
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import gmail_client as mod
    return mod


def _activation_link(e, api: str) -> str:
    """The page that turns `api` on in the client's Google Cloud project
    when the call `e` failed because it is off; "" for any other error."""
    if not _drive._api_disabled(e):
        return ""
    m = re.search(r"https://console\.(?:developers|cloud)\.google\.com/apis/api/"
                  + re.escape(api) + r"/overview\?project=[A-Za-z0-9_-]+", _drive._http_text(e))
    return m.group(0) if m else f"https://console.cloud.google.com/apis/library/{api}"


def _named(api: str, call) -> tuple[str, str]:
    """(the account `call` names, lower case; the activation link when the
    API is off). Raises the call's error for anything else."""
    try:
        return str(call() or "").strip().lower(), ""
    except Exception as e:  # noqa: BLE001 - googleapiclient's HttpError, checked here
        link = _activation_link(e, api)
        if link:
            return "", link
        raise


def _drive_check(creds) -> tuple[str, str]:
    """(the account Drive names, the activation link when the API is off).
    Raises the Drive call's error for anything else."""
    from googleapiclient.discovery import build
    return _named("drive.googleapis.com", lambda: (
        build("drive", "v3", credentials=creds, cache_discovery=False)
        .about().get(fields="user(emailAddress)").execute().get("user") or {}).get("emailAddress"))


def _calendar_check(creds) -> tuple[str, str]:
    """(the account whose primary calendar the token reads, the activation
    link when the Calendar API is off)."""
    from googleapiclient.discovery import build
    return _named("calendar-json.googleapis.com", lambda: (
        build("calendar", "v3", credentials=creds, cache_discovery=False)
        .calendars().get(calendarId="primary").execute().get("id")))


def _gmail_check(creds) -> tuple[str, str]:
    """(the account Gmail names, the activation link when the Gmail API is
    off)."""
    from googleapiclient.discovery import build
    return _named("gmail.googleapis.com", lambda: (
        build("gmail", "v1", credentials=creds, cache_discovery=False)
        .users().getProfile(userId="me").execute().get("emailAddress")))


def _save_calendar(account: str, creds) -> None:
    """Where google_calendar_client reads the account's token."""
    gc = _calendar()
    gc._save_token(gc._token_path(account), creds)


def _save_gmail(account: str, creds) -> None:
    """Where gmail_client reads the account's token."""
    gm = _gmail()
    gm._save_token(gm._token_path(account), creds)


def _gmail_labels_kept(account: str) -> bool:
    """The account's Gmail token allows label changes now (gmail_client.py
    setup --labels), so a sign-in again asks for them again."""
    try:
        return _gmail().has_label_scope(account) is True
    except Exception:  # noqa: BLE001 - an unreadable token widens nothing
        return False


# Each entry: `scopes`, the ones the client asks for at every sign-in and
# the sign-in must get; `optional`, (scope, whether to ask for it for an
# account, the sentence the link adds when it does); `access`, words after
# "connected for <account>".
SERVICES = {
    "drive": {
        "label": "Google Drive",
        "scopes": _drive.SCOPES,
        "save": _drive._save_token,
        "check": _drive_check,
        "access": ", read only",
        "why": (f"{_brand.assistant()} can then open the Google Docs your mail links to. The access is "
                "read only: it cannot change, share or delete a file."),
        "done": f"{_brand.assistant()} can now open the Google Docs your mail links to.",
    },
    "calendar": {
        "label": "Google Calendar",
        # google_calendar_client.SCOPES: reading the calendars, and making
        # the events the owner approves with a button.
        "scopes": ["https://www.googleapis.com/auth/calendar"],
        "save": _save_calendar,
        "check": _calendar_check,
        "access": "",
        "why": (f"{_brand.assistant()} can then read this calendar when it looks for meeting times, "
                "and add an event when you press Create. Google asks for full calendar access, "
                f"which that needs; {_brand.assistant()} changes no event on your calendars without "
                "your button, except on its own EA-Managed calendar."),
        "done": f"{_brand.assistant()} can now read this calendar and add the events you approve.",
    },
    "gmail": {
        "label": "Gmail",
        # gmail_client.SCOPES: send, read a draft back, write drafts.
        "scopes": ["https://www.googleapis.com/auth/gmail.send",
                   "https://www.googleapis.com/auth/gmail.readonly",
                   "https://www.googleapis.com/auth/gmail.compose"],
        # gmail_client.LABEL_SCOPE, only where the token allows it already.
        "optional": [("https://www.googleapis.com/auth/gmail.modify", _gmail_labels_kept,
                      lambda: _gmail().labels_why())],
        "save": _save_gmail,
        "check": _gmail_check,
        "access": "",
        "why": (f"{_brand.assistant()} can then read this mailbox and write drafts in it. It sends "
                "an email only when you press Send."),
        "done": f"{_brand.assistant()} can now read this mailbox and write drafts in it.",
    },
}


class SigninError(Exception):
    """A sign-in step that cannot go on; `text` is the chat reply."""

    def __init__(self, text: str):
        super().__init__(text)
        self.text = text


def _pending_dir() -> Path:
    d = _owner_trust.private_dir() / "google-signin"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def _client_source() -> str:
    return _published.google_client_source(_drive.CLIENT_SECRET_FILE)


def _client_config() -> dict:
    source = _client_source()
    if source == "published":
        return _published.google_client_config()
    if source == "file":
        return _drive._read_json(_drive.CLIENT_SECRET_FILE)
    raise SigninError(":x: This install has no Google sign-in client yet. The person who set it "
                      "up adds one first (docs/SETUP.md 'Google OAuth app').")


def _flow(scopes, **kwargs):
    from google_auth_oauthlib.flow import Flow
    return Flow.from_client_config(_client_config(), scopes, redirect_uri=REDIRECT_URI, **kwargs)


def check_account(account: str, service: str = "drive") -> str:
    account = (account or "").strip().strip("<>").lower()
    if not _EMAIL_RE.match(account):
        label = (SERVICES.get(service) or SERVICES["drive"])["label"]
        raise SigninError(f":x: {account or 'That'} is not an email address. Say: "
                          f"`connect {label} you@gmail.com`.")
    return account


def parse_connect(text: str):
    """None when `text` is not the connect command, else (the service it
    names, the account it names, "" when none)."""
    m = COMMAND_RE.match(text or "")
    if not m:
        return None
    service = _COMMAND_SERVICE[m.group("what").split()[-1].lower()]
    return service, (m.group("account") or "").strip().strip("<>")


def wants_labels(text: str) -> bool:
    """Whether `text` is `connect Gmail <account> with labels`: the person's
    own word that the Gmail sign-in may ask for label changes. A word of
    another service's command never counts."""
    m = COMMAND_RE.match(text or "")
    return bool(m and m.group("labels")
                and _COMMAND_SERVICE[m.group("what").split()[-1].lower()] == "gmail")


def parse_command(text: str):
    """None when `text` is not the connect command, else the account it
    names ("" when it names none)."""
    found = parse_connect(text)
    return None if found is None else found[1]


def _asked(service: str, account: str, labels: bool = False) -> list[str]:
    """The scopes a sign-in of `account` asks for: the service's own, and
    each optional one the account keeps; with `labels` (the person's own
    word, Gmail only) the optional ones too, where `_check_labels` allows."""
    spec = SERVICES[service]
    if labels:
        _check_labels(service, account)
    return list(spec["scopes"]) + [scope for scope, keep, _why in spec.get("optional", ())
                                   if (labels and service == "gmail") or keep(account)]


def _check_labels(service: str, account: str) -> None:
    """Refuses (SigninError) a request for label changes that this sign-in
    cannot ask for: another service, a Google client that may not ask for
    them yet, or an account whose Gmail token exists without them (a token
    is never widened from here)."""
    terminal = f"python3 preprocessor/gmail_client.py setup --email {account} --labels"
    if service != "gmail":
        raise SigninError(":x: Only the Gmail sign-in has label changes to allow.")
    if not _published.gmail_labels_offered(_drive.CLIENT_SECRET_FILE):
        raise SigninError(":x: This install's Google sign-in may not ask for Gmail label changes yet. "
                          f"Say `connect Gmail {account}` for the rest, or use your own Google client "
                          f"(docs/SETUP.md, Google OAuth app) and run `{terminal}` in a terminal.")
    try:
        has = _gmail().has_label_scope(account)
    except Exception:  # noqa: BLE001 - an unreadable token is not widened
        has = False
    if has is False:
        raise SigninError(f":x: {account} is signed in to Gmail without label changes already. "
                          f"This chat never widens a sign-in: run `{terminal}` in a terminal.")


def start(account: str, service: str = "drive", channel: str = "", thread_ts: str = "",
          labels: bool = False) -> dict:
    """The sign-in link for one account and service; its state, PKCE
    verifier and the scopes it asks for wait owner-private for
    PENDING_TTL_S. `labels` is the person's word `with labels`."""
    spec = SERVICES.get(service)
    if not spec:
        raise SigninError(f":x: There is no sign-in for {service!r}.")
    account = check_account(account, service)
    scopes = _asked(service, account, labels)
    state = secrets.token_urlsafe(24)
    flow = _flow(scopes, state=state)
    url, _ = flow.authorization_url(prompt="consent", access_type="offline", login_hint=account)
    record = {"state": state, "verifier": flow.code_verifier, "account": account,
              "service": service, "scopes": scopes, "created": time.time(),
              "channel": str(channel or ""), "thread_ts": str(thread_ts or "")}
    _owner_trust.write_owner_file(_pending_dir() / f"{state}.json", json.dumps(record))
    _prune()
    return {"url": url, "state": state, "account": account, "service": service,
            "scopes": scopes, "own_client": _client_source() == "file"}


def link_text(started: dict) -> str:
    """The chat message that carries the link: why, then four steps."""
    spec = SERVICES[started["service"]]
    acct = started["account"]
    why = spec["why"] + "".join(f" {also()}" for scope, _keep, also in spec.get("optional", ())
                                if scope in (started.get("scopes") or ()))
    lines = [f":key: *Connect {spec['label']} for {acct}*",
             f"Why: {why}",
             f"1. Open this link and sign in as {acct}: {started['url']}"]
    n = 2
    if started.get("own_client"):
        lines.append(f"{n}. Google may say that it has not verified the app. The app is this "
                     f"install's own: tap *Advanced*, then the link that continues.")
        n += 1
    lines.append(f"{n}. Allow the {spec['label']} access, and leave each box ticked.")
    lines.append(f"{n + 1}. Your browser then opens a page that does not load. That is expected. "
                 f"Copy the whole address from the address bar and paste it here.")
    lines.append("The link works for two days. After you approve, paste the address within "
                 "ten minutes.")
    return "\n".join(lines)


def find_redirect(text: str):
    """(state, code, error) from the first loopback address in `text` that
    carries a state, with or without its scheme (signin_addresses.py),
    else None."""
    for q in _addresses.queries(text):
        if q.get("state"):
            return q["state"], q.get("code") or "", q.get("error") or ""
    return None


def is_redirect(text: str) -> bool:
    return find_redirect(text) is not None


def _take(state: str) -> dict | None:
    """Claim a link's record for its one use, whatever comes next: its file
    is renamed to `<state>.used` first, in the checked folder, so of two
    pastes one rename wins and the other finds the file gone (as
    outlook_signin._take does). The winner reads the record from its new
    name, which is then replaced, atomically, by one that keeps only the
    mark that the link was ours and is done, never the verifier; when that
    cannot be written, the file goes. A claim cut off between the rename
    and the replace leaves the verifier at most USED_TTL_S (_prune). None
    when the link was not waiting; {} when its record cannot be read."""
    if not _STATE_RE.fullmatch(state or ""):
        return None
    d = _pending_dir()
    try:
        with _owner_trust.open_owner_dir(d) as dfd:
            os.rename(f"{state}.json", f"{state}.used", src_dir_fd=dfd, dst_dir_fd=dfd)
    except (FileNotFoundError, _owner_trust.OwnerTrustError):
        return None
    try:
        record = json.loads(_owner_trust.read_owner_file(d / f"{state}.used"))
    except (FileNotFoundError, ValueError, OSError, _owner_trust.OwnerTrustError):
        record = None
    try:
        _owner_trust.write_owner_file(d / f"{state}.used", json.dumps({"state": state, "used": time.time()}))
    except (OSError, _owner_trust.OwnerTrustError):
        try:
            (d / f"{state}.used").unlink()
        except OSError:
            pass
    _prune()
    if not isinstance(record, dict) or record.get("state") != state:
        return {}
    return record


def _was_ours(state: str) -> bool:
    return bool(_STATE_RE.fullmatch(state or "")) and (_pending_dir() / f"{state}.used").exists()


def _prune() -> None:
    """Forget links older than PENDING_TTL_S, and done marks claimed more
    than USED_TTL_S ago (the later of their times of change and of
    writing: the claim's rename moves the first, so a mark just claimed
    stays, and one a claim left with its verifier goes within the hour)."""
    now = time.time()
    try:
        for path in _pending_dir().glob("*.json"):
            try:
                if path.stat().st_mtime < now - PENDING_TTL_S:
                    path.unlink()
            except OSError:
                pass
        for path in _pending_dir().glob("*.used"):
            try:
                st = path.stat()
                if max(st.st_mtime, st.st_ctime) < now - USED_TTL_S:
                    path.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _granted(token: dict) -> set[str]:
    scope = (token or {}).get("scope") or []
    return set(scope.split() if isinstance(scope, str) else scope)


def _record_scopes(record: dict, spec: dict) -> list[str]:
    """The scopes the link asked for, as its record keeps them: the
    service's own, and only optional ones of that service. An older record
    with none asked for the service's own."""
    allowed = list(spec["scopes"]) + [scope for scope, _k, _w in spec.get("optional", ())]
    asked = [s for s in record.get("scopes") or [] if isinstance(s, str) and s in allowed]
    return asked if set(spec["scopes"]) <= set(asked) else list(spec["scopes"])


def _narrowed(creds, scopes: list[str], granted: set[str]):
    """`creds` holding only `scopes`, the ones Google granted of those
    asked, so the saved token loads and refreshes with what it has (as
    gmail_client._as_granted keeps a terminal sign-in's)."""
    from google.oauth2.credentials import Credentials
    kept = Credentials(creds.token, refresh_token=creds.refresh_token,
                       id_token=getattr(creds, "id_token", None), token_uri=creds.token_uri,
                       client_id=creds.client_id, client_secret=creds.client_secret,
                       scopes=list(scopes), granted_scopes=sorted(granted))
    kept.expiry = creds.expiry
    return kept


def finish(text: str) -> dict:
    """Trade the code in a pasted address for a token, save it and check it.
    The paste claims the link first (_take), so of two pastes of one
    address, or a double tap of Send, only one trades the code; the other
    hears it was used. Returns {"status": "ok"|"api_off"|"error", "text":
    <the chat reply>, ...}."""
    found = find_redirect(text)
    if not found:
        return {"status": "error", "text": ":x: That message holds no sign-in address."}
    state, code, error = found
    record = _take(state)  # one use, whatever comes next
    if record is None and _was_ours(state):
        return {"status": "error",
                "text": ":information_source: That sign-in address was used already, so nothing "
                        "more changed."}
    if record is None:
        # No link this module made (or one long gone): a warning, never a
        # way on with it (signin_addresses.unmatched_text).
        return {"status": "error", "text": _addresses.unmatched_text()}
    try:
        age = time.time() - float(record.get("created") or 0)
    except (TypeError, ValueError):
        age = -1
    if not record or not 0 <= age <= PENDING_TTL_S:
        return {"status": "error",
                "text": ":x: That sign-in link is more than two days old, so its address no longer "
                        "works. Say `connect Google Drive <account>` (or Google Calendar, or Gmail) "
                        "for a new one."}
    service, requested = record["service"], record["account"]
    spec = SERVICES.get(service) or SERVICES["drive"]
    asked = _record_scopes(record, spec)
    again = f"Say `connect {spec['label']} {requested}` for a new link."
    if error or not code:
        why = "you did not allow the access" if error == "access_denied" else f"Google answered {error or 'no code'}"
        return {"status": "error", "text": f":x: The sign-in did not finish: {why}. {again}"}
    # Google returns only the scopes the user left ticked; the check below
    # reads them instead of oauthlib's scope-change exception.
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    try:
        flow = _flow(asked, state=state, code_verifier=record["verifier"])
        token = flow.fetch_token(code=code)
    except SigninError as e:
        return {"status": "error", "text": e.text}
    except Exception as e:  # noqa: BLE001 - oauthlib raises its own error classes
        detail = "it works only once, and only for about ten minutes" \
            if "invalid_grant" in str(e) else str(e)[:160]
        return {"status": "error",
                "text": f":x: Google refused that sign-in address: {detail}. {again}"}
    granted = _granted(token)
    missing = set(spec["scopes"]) - granted
    if missing:
        return {"status": "error",
                "text": f":x: The sign-in did not include the {spec['label']} access. "
                        f"{again} Leave each {spec['label']} box ticked."}
    creds = flow.credentials
    unticked = [s for s in asked if s not in granted]
    if unticked:
        creds = _narrowed(creds, [s for s in asked if s in granted], granted)
    account, activation = requested, ""
    try:
        named, activation = spec["check"](creds)
        account = named or requested
    except Exception:  # noqa: BLE001 - saved anyway; the reader reports a later failure
        pass
    spec["save"](account, creds)
    out = {"account": account, "requested": requested, "service": service}
    other = (f" You signed in as {account}, not {requested}; {_brand.assistant()} uses {account}."
             if account != requested else "")
    if activation:
        return {**out, "status": "api_off", "activation_url": activation,
                "text": f":warning: The sign-in for {account} worked, but the {spec['label']} "
                        f"API is turned off in this app's Google Cloud project. Open {activation}, "
                        f"tap *Enable*, and wait a minute. You do not need to sign in again."
                        + other}
    left = (f" You left label changes off, so {_brand.assistant()} changes no Gmail label."
            if service == "gmail" and unticked else "")
    if service == "gmail" and not any(s in granted for s, _k, _w in spec.get("optional", ())) \
            and not unticked and _published.gmail_labels_offered(_drive.CLIENT_SECRET_FILE):
        left = (f" To let {_brand.assistant()} sort your mail into Gmail labels, say "
                f"`connect Gmail {account} with labels`; until then it changes no label.")
    return {**out, "status": "ok",
            "text": f":white_check_mark: {spec['label']} is connected for {account}{spec['access']}. "
                    f"{spec['done']}" + left + other}
