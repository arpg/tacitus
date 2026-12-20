#!/usr/bin/env python3
"""House style for outgoing drafts: the owner's signature under the new
text of every draft, in a plain font, as HTML (docs/SETUP.md, "Email
signature").

Where the signature comes from. `signature.txt` in the owner-private
directory (owner_trust.private_dir()), read after the owner checks
(owner_trust.read_owner_file) and only in an owner process
(owner_trust.is_owner_process): the mail mediator's child that runs a
draft verb, the bot when it saves the owner's edit from a Send card, the
crons. The resident cannot write that directory, so neither a turn nor
mail content can change the signature, and no draft text is ever read
into it. Any other process (the resident, a test on a scratch tree) adds
no signature. There is no copy in the EA tree: every draft verb runs in
an owner process (the mediator runs in every mode), and no resident lane
shows the signature, so no process ever reads one from the resident's
space.

What it may hold. Plain text only, no markup: every character is escaped
before it enters an HTML body and each line becomes its own line there,
so a signature carries no tag, link, image or style (a mail app may still
show an address in it as a link). At most MAX_LINES lines of at most
MAX_LINE characters each, with no control or invisible character and none
of the dashes the owner's writing rules forbid (an em dash, an en dash,
"--"), so what the code adds keeps those rules and the pre-send checks
pass. A line that is only "--" starts the block: the lines above it are
a closing, which the writer chooses per contact (style_profiles), so they
are left out and the draft's own closing stays.

Where it goes. Under the draft's new text, its closing included, after a
blank line, and above any quoted thread or forwarded message, which stay
as they are. A new text that already ends with the signature (a body read
back from the draft and written again) still gets it once, and the Send
card's Edit box holds the text without it (editable_text), which Save
adds back. A draft with no new text (create-draft --no-body) is left as
it is. The signature goes in when the draft is written, so the card shows
it, the content fingerprint covers it and the send adds nothing.

Off. Without the file, or in a process that is not the owner's, every
function here gives its input back (or None, which tells the caller to do
what it did before), so every draft is byte for byte what it was without
this module.

    house_style.py show                        the signature this process adds
    house_style.py check FILE                  the lines FILE would add; exit 1 when refused
    house_style.py set-signature --file FILE   (owner) make FILE the signature; an empty file turns it off
"""
from __future__ import annotations

import argparse
import html
import os
import pwd
import re
import sys
import unicodedata
from pathlib import Path

try:
    import owner_trust
except ModuleNotFoundError:  # imported as preprocessor.house_style
    from preprocessor import owner_trust

FILE_NAME = "signature.txt"
MAX_LINES = 10
MAX_LINE = 120
MAX_BYTES = 4096
# Gmail's forward header (gmail_client.FORWARD_MARKER): a forward's new
# text ends where the first one starts.
FORWARD_MARKER = "---------- Forwarded message ---------"
_FORWARD_RE = re.compile(r"(?m)^[ \t]*" + re.escape(FORWARD_MARKER))
# The head of a quoted thread as a card's text shows it, at the start of a
# text: Outlook's rule and header block as a text read gives them
# (graph_actions._QUOTE_SPLIT_RE), an "Original Message" line, and an
# attribution line (one line, or two when wrapped).
_QUOTE_HEAD_RE = re.compile(
    r"\A[ \t]*(?:_{10,}|-----Original Message-----"
    r"|From:(?s:.{0,200}?)\n[ \t]*(?:Sent|Date|To):"
    r"|On\s[^\n]+wrote:[ \t]*(?:\n|\Z)"
    r"|On\s[^\n]+\n[^\n]*wrote:[ \t]*(?:\n|\Z))", re.IGNORECASE)
_DELIMITER_RE = re.compile(r"^[ \t]*-{2,}[ \t]*$")
# The dashes the owner's writing rules forbid (mail_links.new_text_errors
# blocks a send on them).
_FORBIDDEN = ("\u2014", "\u2013", "\u2015", "--")

# The font of the whole draft: Outlook's own default face on Outlook, a
# plain sans-serif at Gmail's default size on Gmail.
FONT = {
    "outlook": "font-family: Aptos, 'Segoe UI', sans-serif; font-size: 12pt;",
    "gmail": "font-family: Arial, Helvetica, sans-serif;",
}

_INVISIBLE_RE = re.compile(r"<(style|script|head|title)\b[^>]*>.*?</\1\s*>|<!--.*?-->",
                           re.IGNORECASE | re.DOTALL)
_BREAK_RE = re.compile(r"<br\s*/?>|</?(?:div|p|li|tr|h[1-6])\b[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")

_WARNED: set[str] = set()


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"house_style: {msg}", file=sys.stderr)


# ── the signature ─────────────────────────────────────────────────────

def owner_path() -> Path:
    """The signature: owner-private, written only by the owner."""
    return owner_trust.private_dir() / FILE_NAME


def _owner() -> bool:
    """True in an owner process: the only kind that reads the signature."""
    return owner_trust.is_owner_process()


def check(text) -> tuple[list[str] | None, str]:
    """(the lines a signature text adds, "") or (None, why it is refused).
    The lines above a line that is only "--" are left out, and so is that
    line; blank lines at either end are dropped and a run of them inside
    becomes one."""
    if not isinstance(text, str):
        return None, "it is not text"
    t = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.replace("\t", " ").rstrip() for ln in t.split("\n")]
    for i, ln in enumerate(lines):
        if _DELIMITER_RE.match(ln):
            lines = lines[i + 1:]
            break
    out: list[str] = []
    for ln in lines:
        if ln.strip():
            out.append(ln)
        elif out and out[-1]:
            out.append("")
    while out and not out[-1]:
        out.pop()
    if not out:
        return None, "it has no lines to add (the lines above a -- line are a closing and are left out)"
    if len(out) > MAX_LINES:
        return None, f"it has {len(out)} lines; at most {MAX_LINES}"
    for ln in out:
        if len(ln) > MAX_LINE:
            return None, f"a line is {len(ln)} characters long; at most {MAX_LINE}"
        if any(unicodedata.category(c).startswith("C") for c in ln):
            return None, "a line holds a control or invisible character"
        if any(d in ln for d in _FORBIDDEN):
            return None, "a line holds a dash the writing rules forbid (an em dash, an en dash or --)"
    return out, ""


def _read() -> str | None:
    """The owner's signature file as text, after the owner checks; None
    when it is absent or refused."""
    path = owner_path()
    try:
        data = owner_trust.read_owner_file(path)
    except FileNotFoundError:
        return None
    except (OSError, owner_trust.OwnerTrustError) as e:
        _warn(f"{path} is not used: {e}")
        return None
    if len(data) > MAX_BYTES:
        _warn(f"{path} is not used: it is over {MAX_BYTES} bytes")
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        _warn(f"{path} is not used: it is not UTF-8 text")
        return None


def lines() -> list[str]:
    """The lines of the signature this process adds; [] when it adds none
    (not an owner process, no file, or a file the checks refuse)."""
    if not _owner():
        return []
    text = _read()
    if text is None:
        return []
    got, why = check(text)
    if got is None:
        _warn(f"{owner_path()} is not used: {why}")
        return []
    return got


# ── finding it in a text ──────────────────────────────────────────────

def _norm(line: str) -> str:
    return " ".join(line.split())


def _rows(text: str) -> list[tuple[int, str]]:
    """(index, line) of every line of `text` that is not blank."""
    return [(i, ln) for i, ln in enumerate(text.split("\n")) if ln.strip()]


def _block_at(text: str, sig: list[str], last: bool) -> tuple[int, int] | None:
    """(first line, line after the last) of a copy of `sig` in `text`, its
    lines consecutive once blank lines are set aside, spacing aside: the
    copy that ends `text` (`last`), else the first one anywhere. None when
    there is none."""
    want = [_norm(x) for x in sig if x.strip()]
    rows = _rows(text)
    n = len(want)
    if not n or len(rows) < n:
        return None
    starts = [len(rows) - n] if last else range(len(rows) - n + 1)
    for k in starts:
        if [_norm(ln) for _, ln in rows[k:k + n]] == want:
            return rows[k][0], rows[k + n - 1][0] + 1
    return None


def _strip_trailing(text: str, sig: list[str]) -> str | None:
    """`text` without the copy of `sig` it ends with, its blank lines
    before it dropped; None when it does not end with one."""
    at = _block_at(text, sig, last=True)
    if at is None:
        return None
    return "\n".join(text.split("\n")[:at[0]]).rstrip()


def _html_text(body: str) -> str:
    """An HTML body's text, one line per line break or block."""
    t = _BREAK_RE.sub("\n", _INVISIBLE_RE.sub("", body or ""))
    return html.unescape(_TAG_RE.sub("", t))


def new_text_end(text: str) -> int:
    """Where the new text of a plain body ends: at its quoted history
    (mail_links.quote_start) or at a forward's first header, whichever
    comes first; len(text) when it has neither."""
    try:
        import mail_links
    except ModuleNotFoundError:  # imported as preprocessor.house_style
        from preprocessor import mail_links
    cut = mail_links.quote_start(text or "")
    m = _FORWARD_RE.search(text or "")
    if m and m.start() < cut:
        cut = m.start()
    return cut


def _without_trailing_head(text: str) -> str:
    """`text` without a quoted-thread head that ends it (header lines, an
    attribution line), which Save keeps from the draft. Only a head that
    runs to the end of the text is cut: header lines are a short run with
    no blank line in it, an attribution line is the last line; a line of
    the owner's own that starts like one, with text after it, stays."""
    rows = text.split("\n")
    for i in range(1, len(rows)):
        tail = "\n".join(rows[i:])
        m = _QUOTE_HEAD_RE.match(tail)
        if not m:
            continue
        if tail.lstrip()[:3].lower() == "on ":
            ends = not tail[m.end():].strip()
        else:
            ends = len(rows) - i <= 12 and not any(not r.strip() for r in rows[i:])
        if ends:
            return "\n".join(rows[:i]).rstrip()
    return text


def editable_text(text: str) -> str:
    """A draft's text as the owner edits it in a Send card
    (chatbot/draft_edit.py): without the signature, which Save adds back.
    The signature sits right under the new text, so when what follows it
    in a card's text is the head of the quoted thread (its header lines, an
    attribution line), which Save keeps from the draft, that is left out
    too, so it is not saved a second time. Anything else under it (a
    forwarded message, a line the owner added in his mail app) stays. With
    no signature, or none in the text, only a quote head that ends the text
    is cut; any other text stays exactly."""
    sig = lines()
    if not sig:
        return _without_trailing_head(text)
    at = _block_at(text, sig, last=False)
    if at is None:
        return _without_trailing_head(text)
    rows = text.split("\n")
    head = "\n".join(rows[:at[0]]).rstrip()
    tail = "\n".join(rows[at[1]:]).strip("\n")
    if not tail.strip() or _QUOTE_HEAD_RE.match(tail):
        return head
    return head + "\n\n" + tail


def without_signature(text: str) -> str:
    """`text` without the signature it ends with, for the style profiles:
    the signature is the code's text, not the owner's writing, and left in
    it would push his closing out of the lines a closing is read from.
    With no signature, or none at its end, `text` exactly."""
    sig = lines()
    if not sig:
        return text
    kept = _strip_trailing(text, sig)
    return text if kept is None else kept


# ── the HTML ──────────────────────────────────────────────────────────

def _esc(s: str) -> str:
    return html.escape(s)


def lines_html(text: str) -> str:
    """Plain text as HTML, one <div> per line and <div><br></div> for a
    blank one (the shape Gmail's own editor writes)."""
    return "".join(f"<div>{_esc(ln)}</div>" if ln.strip() else "<div><br></div>"
                   for ln in text.split("\n"))


def signature_html(sig: list[str]) -> str:
    """The signature as HTML: a blank line, then one <div> per line."""
    return "<div><br></div>" + lines_html("\n".join(sig))


def _wrap(inner: str, provider: str) -> str:
    return f'<div style="{FONT[provider]}">{inner}</div>'


def outlook_html(body: str, content_type: str, render) -> str | None:
    """The new text of an Outlook draft as HTML with the signature under
    it, or None when there is no signature or no new text (the caller then
    does what it did without this module). `render` turns a Text body into
    HTML (graph_client._render_reply_html: Outlook's own paragraphs, as a
    reply without a signature gets). An HTML body that already ends with
    the signature comes back as it is."""
    sig = lines()
    if not sig or not (body or "").strip():
        return None
    if (content_type or "Text").lower() == "html":
        if _block_at(_html_text(body), sig, last=True) is not None:
            return body
        return _wrap(body + signature_html(sig), "outlook")
    kept = _strip_trailing(body, sig)
    text = body if kept is None else kept
    return _wrap((render(text, "Text") if text.strip() else "") + signature_html(sig), "outlook")


def gmail_parts(body: str) -> tuple[str, str] | None:
    """(plain text, HTML) of a Gmail draft body with the signature under
    its new text, or None when there is no signature or no new text (the
    draft is then one plain part, as without this module). The quoted
    history or forwarded messages below the new text are kept whole: as
    they are in the plain part, escaped in a gmail_quote block in the
    HTML."""
    sig = lines()
    if not sig:
        return None
    body = body or ""
    cut = new_text_end(body)
    new, rest = body[:cut], body[cut:]
    if not new.strip():
        return None
    kept = _strip_trailing(new, sig)
    new = new.rstrip() if kept is None else kept
    plain = (new + "\n\n" if new else "") + "\n".join(sig) + "\n"
    rich = _wrap((lines_html(new) if new else "") + signature_html(sig), "gmail")
    if rest.strip():
        plain += "\n" + rest
        rich += ('<br><div class="gmail_quote">'
                 + _esc(rest.strip()).replace("\n", "<br>") + "</div>")
    return plain, rich


# ── command line ──────────────────────────────────────────────────────

def _resident() -> bool:
    """True when this process runs as the resident account."""
    try:
        return pwd.getpwuid(os.geteuid()).pw_name == owner_trust.resident_user()
    except KeyError:
        return False


def set_signature(text: str) -> list[str] | None:
    """Make `text` the signature (checked; written owner-private, mode
    600) and return its lines; an empty text removes the file and returns
    None. Raises ValueError with the reason when the checks refuse it."""
    path = owner_path()
    if not (text or "").strip():
        try:
            with owner_trust.open_owner_dir(path.parent) as dfd:
                os.unlink(path.name, dir_fd=dfd)
        except FileNotFoundError:
            pass
        return None
    got, why = check(text)
    if got is None:
        raise ValueError(why)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    owner_trust.write_owner_file(path, "\n".join(got) + "\n", mode=0o600)
    return got


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The owner's email signature (house style).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="the signature this process adds")
    p = sub.add_parser("check", help="the lines a signature text would add")
    p.add_argument("file")
    p = sub.add_parser("set-signature", help="(owner) make a text file the signature")
    p.add_argument("--file", required=True,
                   help="a text file with the signature; an empty file turns it off")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        sig = lines()
        print("\n".join(sig) if sig else "no signature: drafts are left as they are")
        return 0
    try:
        text = Path(a.file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        print(f"house_style: cannot read {a.file}: {e}", file=sys.stderr)
        return 1
    if a.cmd == "check":
        got, why = check(text)
        if got is None:
            print(f"refused: {why}")
            return 1
        print("\n".join(got))
        return 0
    if _resident():
        print("house_style: the signature is the owner's; run this as the owner, at a terminal",
              file=sys.stderr)
        return 2
    try:
        got = set_signature(text)
    except ValueError as e:
        print(f"refused: {e}; nothing was written", file=sys.stderr)
        return 1
    except (OSError, owner_trust.OwnerTrustError) as e:
        print(f"house_style: {owner_path()} was not written: {e}", file=sys.stderr)
        return 1
    if got is None:
        print("no signature: drafts are left as they are")
        return 0
    dropped = any(_DELIMITER_RE.match(ln) for ln in text.splitlines())
    print(f"saved {owner_path()}; every draft now ends with:")
    print("\n".join(got))
    if dropped:
        print("(the lines above the -- line are a closing: the writer picks the closing for "
              "each person, so they are left out)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
