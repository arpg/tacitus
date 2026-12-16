#!/usr/bin/env python3
"""House style for outgoing drafts: the install's signature, appended
inside a provider-appropriate font wrap, as HTML. Shared by every
draft-writing entry point (graph_actions.py's draft verbs and
gmail_client.py's MIME builder), so the transform lives in one place.

Off unless ~/.ea/config/signature.html exists (setup writes it): an
install without one keeps plain-text drafts exactly as before.
"""
from __future__ import annotations

import os
import re
from pathlib import Path


def house_style_signature() -> str:
    """Return the user's HTML signature, or "" if none configured.

    Presence of ~/.ea/config/signature.html is the switch that enables
    house styling below (font wrap + signature). Installs without a
    signature file keep plain-text drafts.
    """
    try:
        return signature_path().read_text().strip()
    except OSError:
        return ""


# Per-provider font wrap. Outlook: Aptos 12pt, Outlook's own default
# face. Gmail: a plain sans-serif at Gmail's default size; an Office font
# there looks out of place.
_FONT_STYLE_BY_PROVIDER = {
    "outlook": "font-family: Aptos, 'Segoe UI', sans-serif; font-size: 12pt;",
    "gmail": "font-family: Arial, Helvetica, sans-serif;",
}


_GAP = r"(?:\s|&nbsp;|<br\s*/?>|</?(?:p|div|span)[^>]*>)*"
# At a line start: after a newline or a tag (<br>, <p>), never mid-sentence.
_LINE_START = r"(?:\A|(?<=\n)|(?<=>))"


def _signature_name(sig: str) -> str:
    """The name the signature's closing ends with ("All the best,
    Robin" -> "Robin"): the last word before its "--" line."""
    text = re.sub(r"<[^>]+>", "\n", sig.split("--", 1)[0])
    words = re.findall(r"[^\W\d_][\w.'-]*", text)
    return words[-1].rstrip(".") if words else ""


def drop_trailing_signoff(body: str, sig: str) -> str:
    """`body` without a closing of its own at the very end: the signature's
    name on its own line, after an optional short closing line ("Best,",
    "All the best,"). The signature starts with the closing, so a body
    that also signs off sends it twice. A name inside a sentence is kept."""
    name = _signature_name(sig)
    if not name:
        return body
    closing = r"(?:[^\W\d_][\w' ]{0,28}," + _GAP + r")?"
    pat = re.compile(_LINE_START + r"[ \t]*" + closing + re.escape(name) + r"[.!]?"
                     + r"(?=" + _GAP + r"\Z)", re.IGNORECASE)
    hits = list(pat.finditer(body))
    if not hits:
        return body
    m = hits[-1]
    head, tail = body[:m.start()], body[m.end():]
    head = re.sub(r"(?:\s|&nbsp;|<br\s*/?>)+\Z", "", head)
    return head + (tail if tail.strip() else "")


def editable_text(text: str) -> str:
    """A draft's plain text as the owner should edit it: only the words
    above the signature's "--" line. The signature and the quoted thread
    under it come back on save (house style, update_draft); left in the
    edit box they were saved as text and the signature was added again."""
    head = re.split(r"(?m)^[ \t]*--[ \t]*$", text or "", maxsplit=1)[0]
    sig = house_style_signature()
    if sig:
        head = drop_trailing_signoff(head.rstrip(), sig)
    return head.strip()


def apply_house_style(body: str, content_type: str,
                       provider: str = "outlook") -> tuple[str, str]:
    """Wrap an outgoing draft body in the user's house style (a plain
    sans-serif font wrap, provider-appropriate — see
    _FONT_STYLE_BY_PROVIDER — with the configured signature appended).
    Returns (body, content_type).

    - Text bodies are HTML-escaped and newlines become <br> so the agent can
      keep writing plain prose while the email still renders styled.
    - HTML bodies are wrapped as-is.
    - The signature is skipped if it already appears in the body (idempotent
      across draft revisions via update-draft).
    """
    import html as _html
    sig = house_style_signature()
    if not sig:
        return body, content_type  # feature off (no signature configured)
    if sig not in body:
        body = drop_trailing_signoff(body, sig)
    if (content_type or "Text").lower() == "html":
        inner = body
    else:
        # No trailing newline: it put a third <br> before the signature.
        inner = _html.escape(body.rstrip()).replace("\n", "<br>\n")
    # Signature goes INSIDE the styled div, not appended after it — a sig
    # appended outside the div picks up no font styling at all and renders
    # in the client's default font (observed: Times New Roman in Outlook)
    # instead of the intended one.
    wrapped_inner = inner
    if sig not in body:
        # Blank line between the message text and the signature's "--".
        wrapped_inner += "<br><br>" + sig
    font_style = _FONT_STYLE_BY_PROVIDER.get(
        (provider or "outlook").lower(), _FONT_STYLE_BY_PROVIDER["outlook"])
    wrapped = f'<div style="{font_style}">' + wrapped_inner + "</div>"
    return wrapped, "HTML"


def signature_path() -> Path:
    return Path(os.environ.get("EA_DIR") or (Path.home() / ".ea")) / "config" / "signature.html"


def write_signature(text: str) -> Path | None:
    """Save a pasted plain-text signature as signature.html (escaped, one
    <br> per line); an empty one removes the file, which turns house
    style off. The path written, or None."""
    import html as _html
    p = signature_path()
    lines = [ln.rstrip() for ln in (text or "").strip().splitlines()]
    if not lines:
        p.unlink(missing_ok=True)
        return None
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("<br>\n".join(_html.escape(ln) for ln in lines) + "\n")
    return p


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="The install's email signature (house style).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set-signature", help="save a plain-text signature as signature.html")
    s.add_argument("--file", required=True, help="a text file with the signature; empty turns it off")
    a = ap.parse_args()
    out = write_signature(Path(a.file).read_text())
    print(f"saved {out}" if out else "no signature: drafts stay plain text")
