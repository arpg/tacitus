"""Sign-in addresses pasted into the chat, found and left out.

Google's and Microsoft's sign-ins from the chat (google_signin.py,
outlook_signin.py) end on a loopback address, http://localhost:<port>/?
code=...&state=..., that a phone cannot open, so the owner pastes it
back. The code in it is worth something only with the PKCE verifier of
the link it came from. The bot's own verifier stays owner-private and is
gone once the address is used; but a link the bot did not send (one a
hijacked assistant posted, with a verifier of its own) makes the code
worth something to whoever holds that verifier. So no copy of a pasted
address goes on: every place that hands chat text to a model or keeps it
for one passes the text through `redact`. They are:

  - the bot's message log (ea-chat-bot.py, the "Message from" line, with
    a pattern of its own that masks the same addresses)
  - the owner's typed words the bot keeps (chatbot/turns.py
    _keep_owner_words, owner_staged.py)
  - the thread history a turn reads (ea-chat-bot.py fetch_thread_history)
  - the chat the briefing and a lane read (chat_read.py)
  - a conversation's export for a new session (chatbot/context_export.py)
  - a conversation's default title (session_registry.title_from_message)
  - the conversation index (session_index.py)

The web chat's store keeps the owner's words through `redact` from the
first write on (botcore's owner_text, installed by the chat package): the
bot is handed the message as typed, and the store's row, its search index
and its event log never hold the code, not even before the bot answers.
Where the front end lets the bot change the owner's message after (the web
chat), the bot also replaces it with the redacted text once it answered;
Slack lets a bot change only its own posts, so there the readers above
are the whole rule.

An address is found with or without its scheme (a copy from a phone's
address bar may drop it), on either loopback name and any port, and is a
sign-in address when its query names a `code` or a `state`.
"""
from __future__ import annotations

import html
import re
from urllib.parse import parse_qs, urlsplit

try:
    import brand as _brand
except ModuleNotFoundError:  # imported as preprocessor.signin_addresses
    from preprocessor import brand as _brand

# A loopback address with a query: the scheme optional (then the host
# starts a word), any port, a path, the query up to the first space,
# quote or bracket (Slack wraps a link in <...|...>).
ADDRESS_RE = re.compile(
    r"(?:https?://|(?<![\w./@-]))(?:localhost|127\.0\.0\.1)(?::\d{1,5})?"
    r"(?:/[^\s?<>|\"']*)?\?[^\s<>|\"']+", re.I)
LEFT_OUT = "[a sign-in address, its code left out]"
_SCHEME_RE = re.compile(r"^https?://", re.I)


def _query(address: str) -> dict:
    """The address's query as {name: first value}; Slack's `&amp;` read as `&`."""
    raw = html.unescape(address)
    if not _SCHEME_RE.match(raw):
        raw = "http://" + raw
    try:
        return {k: v[0] for k, v in parse_qs(urlsplit(raw).query).items() if v}
    except ValueError:
        return {}


def _is_signin(q: dict) -> bool:
    return "code" in q or "state" in q


def _normal(text: str) -> str:
    """The text both sign-ins and `redact` read: HTML entities decoded
    (Slack writes `&` as `&amp;`, and a paste may carry other entities), so
    what a sign-in would trade is exactly what `redact` leaves out."""
    return html.unescape(text or "")


def queries(text: str) -> list[dict]:
    """Each sign-in address in `text`, as its query, in order."""
    out = []
    for m in ADDRESS_RE.finditer(_normal(text)):
        q = _query(m.group(0))
        if _is_signin(q):
            out.append(q)
    return out


def has_address(text: str) -> bool:
    """Whether `text` holds a sign-in address."""
    return bool(queries(text))


def redact(text: str) -> str:
    """`text` with each sign-in address in place of LEFT_OUT, read as
    queries() reads it (_normal): an address written with HTML entities is
    left out too. Text with no sign-in address comes back as it was; text
    with one comes back with its entities decoded and LEFT_OUT in each
    address's place."""
    if not text:
        return text
    plain = _normal(text)
    low = plain.lower()
    if "localhost" not in low and "127.0.0.1" not in low:
        return text
    out = ADDRESS_RE.sub(lambda m: LEFT_OUT if _is_signin(_query(m.group(0))) else m.group(0), plain)
    return text if out == plain else out


def unmatched_text() -> str:
    """The answer to a pasted sign-in address that no link the bot sent
    made: a warning, never a way on with it. Such a link may be one an
    assistant was steered to post: whoever holds its verifier could trade
    the code for the owner's own sign-in."""
    return (f":warning: That sign-in address did not come from a link I sent, so I did nothing "
            f"with it. Do not go on with the link it came from, and do not paste its address "
            f"again. A sign-in link from {_brand.product()} comes only after you ask for one "
            f"yourself: `connect Outlook` and a tap on Sign in, or `connect Google Drive`, "
            f"`connect Google Calendar` or `connect Gmail`. If you did not expect a sign-in, tell "
            f"whoever set {_brand.product()} up for you.")
