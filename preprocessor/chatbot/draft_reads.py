"""The owner-side read of a draft: its recipients, subject, body (the new
text above the quoted thread), files and content fingerprint, as the
bot reads it for a card and a send, and whether a draft is still
unsent.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import re
from preprocessor import mail_links as _mail_links

# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):
# the bot's own objects, made once at its start and never replaced.
BOUND = ("SCRIPT_DIR",)
SCRIPT_DIR = None


def _fetch_draft_body(draft_id: str, email_system: str = "outlook",
                      gmail_email: str = "") -> dict:
    """Fetch a draft message and return parsed fields for the confirmation block.

    email_system: "outlook" or "gmail"
    gmail_email: required for Gmail (e.g., "you@gmail.com")

    "fingerprint" is the content fingerprint (draft_fingerprint.py) of the
    same read the other fields come from, computed owner-side by this
    process's own call: the card shows what the fingerprint covers.
    """
    import subprocess as sp

    if email_system == "gmail":
        if not gmail_email:
            return {"error": "Gmail email address not specified"}
        result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "get-gmail-draft", "--email", gmail_email, "--draft-id", draft_id,
             "--with-fingerprint"],
            capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
        )
        try:
            data = json.loads(result.stdout)
        except Exception:
            return {"error": f"Could not fetch Gmail draft: {result.stderr[:200]}"}
        if "error" in data:
            return data
        redirects = list(data.get("redirects") or [])
        resources = [str(u) for u in data.get("remote_resources") or []]
        # Every text part when there is more than one, else the one body.
        # The first part's quoted history goes in the collapsed block, but
        # only from where the owner-side read found it matching an earlier
        # message of the thread (quote_cut); each other part follows the
        # authored text under its own label.
        parts = [str(p) for p in data.get("text_parts") or []] or [data.get("body", "") or ""]
        cut = data.get("quote_cut")
        if not isinstance(cut, int) or isinstance(cut, bool) or not 0 <= cut <= len(parts[0]):
            cut = len(parts[0])
        own, quoted = parts[0][:cut], parts[0][cut:]
        for i, extra in enumerate(parts[1:], start=2):
            own = own.rstrip() + f"\n\n[Text part {i}]\n" + extra
        return {
            "to": data.get("to", ""),
            "from": data.get("from", "") or "",
            "cc": data.get("cc", ""),
            "bcc": data.get("bcc", ""),
            "reply_to": data.get("reply_to", "") or "",
            "subject": data.get("subject", "(no subject)"),
            "body": own.strip(),
            "quoted": quoted.strip(),
            "conversation_id": data.get("conversation_id", ""),
            "redirects": redirects,
            "link_warning": _mail_links.redirect_warning(redirects),
            "remote_resources": resources,
            "resource_warning": _mail_links.remote_resource_warning(resources),
            "attachments": list(data.get("attachments") or []),
            "fingerprint": data.get("fingerprint", ""),
        }

    # Outlook path (default): one read gives the card's fields, the
    # attachment list and the fingerprint of exactly that content.
    result = sp.run(
        ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
         "draft-snapshot", "--message-id", draft_id],
        capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
    )
    try:
        data = json.loads(result.stdout)
    except Exception:
        return {"error": f"Could not fetch draft: {result.stderr[:200]}"}
    if "error" in data:
        return {"error": str(data["error"])}

    # graph_actions.py draft-snapshot returns get-message's flattened format:
    #   to: [{name, address}], cc: [{name, address}], body: "text", body_type: "Text|HTML"
    # plus bcc, attachments [{id, name, content_type, size}] and fingerprint.
    to_list = [r.get("address", "") if isinstance(r, dict) else str(r)
               for r in data.get("to", [])]
    cc_list = [r.get("address", "") if isinstance(r, dict) else str(r)
               for r in data.get("cc", [])]
    bcc_list = [r.get("address", "") if isinstance(r, dict) else str(r)
                for r in data.get("bcc", []) or []]
    reply_to = [r.get("address", "") if isinstance(r, dict) else str(r)
                for r in data.get("reply_to", []) or []]
    subject = data.get("subject", "(no subject)")
    body = data.get("body", "")
    body_type = data.get("body_type", "Text")
    resources = [str(u) for u in data.get("remote_resources") or []]

    if body_type.lower() == "html":
        # draft-snapshot extracts an HTML body to text; a raw HTML body is
        # cut at Outlook's quote marker, and both halves go on the card.
        import html
        import re as _re

        def _text(part: str) -> str:
            part = _re.sub(r'<br\s*/?>', '\n', part, flags=_re.IGNORECASE)
            part = _re.sub(r'</(p|div|li|tr|h[1-6])\s*>', '\n', part, flags=_re.IGNORECASE)
            part = _re.sub(r'<[^>]+>', '', part)
            return html.unescape(_re.sub(r'\n{3,}', '\n\n', part))
        resources = resources or _mail_links.remote_resources(body)
        cut = len(body)
        for marker in [r'<div\s+id="divRplyFwdMsg"', r'<!--\s*EA_REPLY_START',
                       r'<hr\s*/?>', r'<div\s+style="border:none;border-top:solid']:
            match = _re.search(marker, body, _re.IGNORECASE)
            if match:
                cut = match.start()
                break
        # The new part only, hrefs included: a link in the quoted email is
        # the sender's. The marker is markup the model can write and this
        # read checks it against no earlier message, so the card collapses
        # nothing: all of the text is shown.
        redirects = _mail_links.redirect_links(body[:cut])
        own, quoted = _text(body), ""
    else:
        # The snapshot's split: the authored text, then the quoted thread.
        if "body_own" in data:
            own, quoted = data.get("body_own") or "", data.get("body_quoted") or ""
        else:
            own, quoted = body, ""
        redirects = _mail_links.redirect_links(_mail_links.new_text(re.split(
            r"\n_{10,}[ \t]*\n|-----Original Message-----", own, maxsplit=1)[0]))

    body, quoted = own.strip(), quoted.strip()

    return {
        "to": ", ".join(to_list),
        "cc": ", ".join(cc_list) if cc_list else "",
        "bcc": ", ".join(bcc_list) if bcc_list else "",
        "reply_to": ", ".join(a for a in reply_to if a),
        "subject": subject,
        "body": body,
        "quoted": quoted,
        "conversation_id": data.get("conversation_id", ""),
        "redirects": redirects,
        "link_warning": _mail_links.redirect_warning(redirects),
        "remote_resources": resources,
        "resource_warning": _mail_links.remote_resource_warning(resources),
        "attachments": [a.get("name") or "" for a in data.get("attachments") or []
                        if isinstance(a, dict)],
        "fingerprint": data.get("fingerprint", ""),
        "is_draft": data.get("is_draft"),
    }


def _draft_still_unsent(draft_id: str, email_system: str = "outlook",
                        gmail_email: str = "") -> bool:
    """True only when a read shows the draft is still an unsent draft. A
    draft that cannot be read (sent and gone, deleted, or a failed read)
    is not held up: the owner's word stands."""
    if not draft_id:
        return False
    try:
        d = _fetch_draft_body(draft_id, email_system=email_system, gmail_email=gmail_email)
    except Exception:
        return False
    # A sent draft is gone (Gmail drops it; Outlook moves it to Sent Items
    # under a new id) or reads with isDraft false.
    return "error" not in d and d.get("is_draft") is not False
