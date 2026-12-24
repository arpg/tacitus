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

A pairing link of the web chat (`<chat address>/#tp=<code>`,
docs/webchat.md, Pairing) is left out in the same places: its code signs a
browser in as the owner, once, for ten minutes. The web chat refuses the
owner's words that hold one before it stores them or hands them on, and
ends the code (web_frontend.PAIR_LINK_RE). On every other front end the
bot answers such a message of the owner's itself, with no model call, and
ends the code where it serves the web chat's store (chatbot/rooms.py
_handle_pair_link); `redact` is the second lock, for every reader above.

Only a message the owner sent is a paste. A turn the bot built (a
hand-off, a scheduling follow-up) quotes subjects and names from mail,
and mail can hold text that reads as a pairing link or a sign-in address:
the turn's gate passes such a turn's text through `redact` and answers
nothing in it as the bot's own (chatbot/turn_gate.py).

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
# A pairing link of the web chat: the address up to the fragment, then the
# fragment `#tp=<code>` (the `#` may arrive percent-encoded). The fragment's
# name is web_frontend.PAIR_CODE_FRAGMENT.
# PAIR_LINK_RE finds the fragment alone; the address before it is the run
# back to the nearest space, quote or bracket (_pair_links), found in one
# pass, so a long run of text costs time in proportion to its length. The
# code is read as the web chat reads it (web_frontend.PAIR_LINK_RE: 16 to
# 128 characters), so both name the same code in one text.
PAIR_LINK_RE = re.compile(r"(?:#|%23)tp=[A-Za-z0-9_-]{16,128}", re.I)
_PAIR_MARKS = ("#tp=", "%23tp=")
_RUN_END_RE = re.compile(r"[\s<>|\"']")
PAIR_LEFT_OUT = "[a pairing link, its code left out]"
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


def _has_pair_mark(low: str) -> bool:
    return any(mark in low for mark in _PAIR_MARKS)


def has_pair_link(text: str) -> bool:
    """Whether `text` holds a pairing link of the web chat."""
    if not text:
        return False
    plain = _normal(text)
    return _has_pair_mark(plain.lower()) and PAIR_LINK_RE.search(plain) is not None


def pair_codes(text: str) -> list[str]:
    """The code of each pairing link in `text`, in order, for the caller
    that ends them. Never logged, stored or handed on. A code is the run
    of letters, digits, `-` and `_` after `tp=`, as the web chat reads it:
    one with such a character typed straight after it is not the code that
    was made, so it ends on its own clock, as the answer says."""
    if not has_pair_link(text):
        return []
    return [m.group(0).partition("=")[2] for m in PAIR_LINK_RE.finditer(_normal(text))]


def pair_link_text(ended: bool, replaced: bool = True) -> str:
    """The answer to a message that holds a pairing link: what happened to
    it and how to make a new code. `ended` says the bot ended the code;
    `replaced` that the message now shows its text with the link left out
    (False where the front end lets the bot change only its own posts: the
    link is still there to see, so the answer asks him to delete it)."""
    code = ("Its code no longer works." if ended else
            "Its code stops working ten minutes after it was made, and a new code ends it at once.")
    still = "" if replaced else " Your message still shows the link, so delete that message yourself."
    return (f":warning: That message holds a pairing link, so I did not read it or pass it on. A "
            f"pairing link opens only in the browser you want to pair, never in the chat. {code}"
            f"{still} "
            f"For a new one, open Settings, then Pair a browser, in {_brand.product()} on the "
            f"computer, or run `python3 scripts/webchat-pair.py` there.")


def _pair_links(plain: str) -> str:
    """`plain` with each pairing link in place of PAIR_LEFT_OUT: the
    fragment and the address before it, back to the nearest space, quote or
    bracket. Each character is read a fixed number of times."""
    out, done = [], 0
    for m in PAIR_LINK_RE.finditer(plain):
        start = done
        for sep in _RUN_END_RE.finditer(plain, done, m.start()):
            start = sep.end()
        out.append(plain[done:start])
        if start > done or not done:
            out.append(PAIR_LEFT_OUT)
        # else: a second fragment in the run a placeholder already stands for
        done = m.end()
    out.append(plain[done:])
    return "".join(out)


def redact(text: str) -> str:
    """`text` with each sign-in address in place of LEFT_OUT and each
    pairing link in place of PAIR_LEFT_OUT, read as queries() reads it
    (_normal): one written with HTML entities is left out too. Text with
    neither comes back as it was; text with one comes back with its
    entities decoded and the placeholder in its place."""
    if not text:
        return text
    plain = _normal(text)
    low = plain.lower()
    out = plain
    if _has_pair_mark(low):
        out = _pair_links(out)
    if "localhost" in low or "127.0.0.1" in low:
        out = ADDRESS_RE.sub(lambda m: LEFT_OUT if _is_signin(_query(m.group(0))) else m.group(0), out)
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
