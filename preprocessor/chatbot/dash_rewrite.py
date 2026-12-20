"""The post-draft hook and the dash rewrite: the check a draft gets after
it is made, and the rewrite that takes an em-dash or en-dash out of a
body the owner did not write that way, with the rules that mask what
must keep its dash.

Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md).
"""
import json
import logging
import os
import re
import time
from preprocessor.chatbot.drafts import _send_error_is_missing

log = logging.getLogger("ea-chat-bot")

# Bound by ea-chat-bot.py once it has made the last of them, before any
# code of this module runs (chatbot.bind): the bot's own objects, never
# replaced after that.
BOUND = (
    "DRAFT_READ_RETRY_S", "FRONTEND", "SCRIPT_DIR", "_is_draft_read_error", "_private_tmp",
    "_refresh_send_confirmation",
)
DRAFT_READ_RETRY_S = None
FRONTEND = None
SCRIPT_DIR = None
_is_draft_read_error = None
_private_tmp = None
_refresh_send_confirmation = None


_EMDASH_ERROR_FRAGMENT = "em-dash"


def _is_emdash_error(msg: str) -> bool:
    return _EMDASH_ERROR_FRAGMENT in msg.lower()


# Line starts, in text or in an HTML body. Used to tell a signature
# delimiter from a dash someone typed mid-sentence.
_LINE_START_RE = re.compile(r"(?i)(?:^|\n|<br\s*/?>|<div[^>]*>|</div>|<p[^>]*>)")


def _has_authored_dash(body: str) -> bool:
    """True if the body contains a dash the style rule forbids.

    The true em/en dash is unambiguous. ASCII "--" is not: Outlook writes
    it as the signature delimiter on every reply, so testing for the
    substring would fire on every draft and hand the whole body to a
    rewriter that would eat the signature. Count it only where a word
    character precedes it on the same visual line, which a delimiter
    (alone on its line) never has. Matches how style_analysis counts the
    two forms apart.
    """
    body = _mask_dash_free_zones(body or "")[0]
    if "—" in body or "–" in body:
        return True
    for match in re.finditer(r"--", body):
        line_start = 0
        for boundary in _LINE_START_RE.finditer(body, 0, match.start()):
            line_start = boundary.end()
        before = body[line_start:match.start()]
        if re.search(r"\w", re.sub(r"<[^>]+>", "", before)):
            return True
    return False


# Where the quoted thread starts, tested in the SAME order as
# graph_client.preflight_check so the text the lint reads is exactly the
# text the rewrite may touch. Outlook strips standalone HTML comments from
# stored bodies, so EA_REPLY_END often does not survive the round trip and
# divRplyFwdMsg / <hr> are what actually delimit the thread.
_QUOTE_MARKERS_HTML = (r"<!--\s*EA_REPLY_END\s*-->",
                       r'<div\s+id="divRplyFwdMsg"',
                       r"<hr[\s/>]")
_QUOTE_MARKERS_TEXT = ("-----Original Message-----", "\nFrom:")


def _split_new_from_quoted(body: str,
                           body_type: str = "HTML") -> tuple[str, str, str]:
    """(prefix, new reply text, quoted thread). The three concatenate to
    `body`.

    `new` is what the EA wrote: below the document opener, above the quoted
    thread. `prefix` is the `<html><head>…<body>` shell (or the EA_REPLY
    opening marker), `quoted` is other people's words. When no quote
    boundary is found, `new` is the whole body and the other two are empty,
    so the caller still holds a complete body.
    """
    body = body or ""
    if (body_type or "").lower().startswith("html"):
        start = re.search(r"<!--\s*EA_REPLY_START\s*-->", body, re.IGNORECASE)
        end = re.search(r"<!--\s*EA_REPLY_END\s*-->", body, re.IGNORECASE)
        if start and end and start.end() < end.start():
            # The markers graph_client writes, when Outlook has not eaten
            # them: the reply is exactly what sits between the two.
            return body[:start.end()], body[start.end():end.start()], \
                body[end.start():]
        # Same boundary graph_client._split_quoted_thread computes, so the
        # fragment we hand back to update-draft lines up with where it will
        # re-insert it: above the <hr> Outlook parks over the header block,
        # not between the two.
        fwd = re.search(r'<div\s+id=["\']?divRplyFwdMsg', body, re.IGNORECASE)
        if fwd:
            window_start = max(0, fwd.start() - 300)
            hr = None
            for m in re.finditer(r"<hr[\s/>]", body[window_start:fwd.start()],
                                 re.IGNORECASE):
                hr = m
            boundary = window_start + hr.start() if hr else fwd.start()
        else:
            head = re.search(r"<body[^>]*>", body, re.IGNORECASE)
            after_head = head.end() if head else 0
            hr = re.search(r"<hr[\s/>]", body[after_head:], re.IGNORECASE)
            boundary = after_head + hr.start() if hr else None
        if boundary and boundary > 0:
            head = re.search(r"<body[^>]*>", body, re.IGNORECASE)
            head_end = head.end() if head and head.end() <= boundary else 0
            return body[:head_end], body[head_end:boundary], body[boundary:]
    else:
        for marker in _QUOTE_MARKERS_TEXT:
            idx = body.find(marker)
            if idx > 0:
                return "", body[:idx], body[idx:]
    return "", body, ""


_DASH_ENTITY_RE = re.compile(r"&(?:mdash|ndash|#8212|#8211|#x2014|#x2013);", re.IGNORECASE)
_EN_ENTITIES = ("&ndash;", "&#8211;", "&#x2013;")
# Spans no dash rule may change: an HTML comment, a code span (a
# command-line flag is not punctuation), a tag's attributes, a URL, an
# address, a punycode label, an arrow. A private-use character already in
# the text is kept the same way, so every placeholder in the masked text
# is one this code wrote.
_DASH_KEEP_RE = re.compile(
    r"<!--.*?-->"
    r"|<code\b[^<>]*>.*?</code\s*>"
    r"|<pre\b[^<>]*>.*?</pre\s*>"
    r"|```.*?```"
    r"|`[^`\n]+`"
    r"|<(?P<name>/?[A-Za-z][\w:.-]*)(?P<attrs>[^<>]*)>"
    r"|<[!?][^<>]*>"
    r"|\b(?:https?|ftp)://[^\s<>\"']+"
    r"|\bwww\.[^\s<>\"']+"
    r"|\bmailto:[^\s<>\"']+"
    r"|[^\s<>\"']*\bxn--[^\s<>\"']*"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|\b[\w-]+(?:\.[\w-]+)+/[^\s<>\"']*"
    r"|&lt;--|--&gt;|<--|-->"
    r"|[\ue000-\ue00f]",
    re.IGNORECASE | re.DOTALL)
_DASH_MASK_OPEN, _DASH_MASK_CLOSE = "\ue000", "\ue00f"
_DASH_MASK_RE = re.compile("\ue000([\ue001-\ue00a]+)\ue00f")
_TIME_TOKEN = r"\d{1,2}(?::[0-5]\d)?(?:[ \t]?[AaPp]\.?[Mm]\b\.?)?"
_TIME_RANGE_RE = re.compile(
    rf"(?<![\d:.])({_TIME_TOKEN})[ \t]*[\u2014\u2013][ \t]*({_TIME_TOKEN})(?![\d:])")


def _mask_dash_free_zones(text: str) -> tuple[str, list[str]]:
    """(masked, originals): `text` with each _DASH_KEEP_RE span replaced
    by a placeholder of private-use characters, which no dash rule reads
    as a word, a digit, a dash or a space. A tag keeps its name, so the
    line-start rules still see it; only its attributes are masked."""
    originals: list[str] = []

    def _ph(original: str) -> str:
        originals.append(original)
        n = len(originals) - 1
        return (_DASH_MASK_OPEN + "".join(chr(0xE001 + int(c)) for c in str(n))
                + _DASH_MASK_CLOSE)

    def _one(m: re.Match) -> str:
        if m.group("name") is not None:
            attrs = m.group("attrs")
            if not attrs.strip(" \t/"):
                return m.group(0)
            return "<" + m.group("name") + _ph(attrs) + ">"
        return _ph(m.group(0))

    return _DASH_KEEP_RE.sub(_one, text or ""), originals


def _unmask_dash_free_zones(text: str, originals: list[str]) -> str:
    def _one(m: re.Match) -> str:
        n = int("".join(str(ord(c) - 0xE001) for c in m.group(1)))
        return originals[n] if n < len(originals) else m.group(0)
    return _DASH_MASK_RE.sub(_one, text)


def _replace_dashes(text: str) -> str:
    """The text with every dash the style rule forbids replaced, by fixed
    rules: a dash between two times becomes " to ", a dash between digits
    (a range) becomes a hyphen, a dash that opens a line (a bullet)
    becomes "- ", an en dash joining two words becomes a hyphen, and any
    other em or en dash becomes a comma. ASCII "--" counts only where
    _has_authored_dash counts it (a word earlier on the same visual line);
    the signature delimiter alone on its line stays. Works on plain text
    and on HTML. Tag attributes, comments, URLs, addresses and arrows are
    masked first (_mask_dash_free_zones), so no rule changes them."""
    text, originals = _mask_dash_free_zones(text or "")
    text = _DASH_ENTITY_RE.sub(
        lambda m: "\u2013" if m.group(0).lower() in _EN_ENTITIES else "\u2014", text)

    def _time_range(m: re.Match) -> str:
        left, right = m.group(1), m.group(2)
        if re.search(r":|[AaPp]\.?[Mm]", left + right):
            return f"{left} to {right}"
        return m.group(0)

    text = _TIME_RANGE_RE.sub(_time_range, text)
    text = re.sub(r"(?<=\d)[ \t]*[\u2014\u2013][ \t]*(?=\d)", "-", text)
    text = re.sub(
        r"((?:^|\n|<br\s*/?>|<div[^>]*>|<p[^>]*>|<li[^>]*>)[ \t]*)[\u2014\u2013][ \t]*",
        r"\1- ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?<=\w)\u2013(?=\w)", "-", text)

    def _ascii(body: str) -> str:
        out, last = [], 0
        for m in re.finditer(r"[ \t]*(?<!-)--(?!-)[ \t]*", body):
            line_start = 0
            for b in _LINE_START_RE.finditer(body, 0, m.start()):
                line_start = b.end()
            before = re.sub(r"<[^>]+>", "", body[line_start:m.start()])
            if re.search(r"\w", before):
                out.append(body[last:m.start()] + ", ")
                last = m.end()
        out.append(body[last:])
        return "".join(out)

    text = _ascii(text)
    text = re.sub(r"[ \t]*[\u2014\u2013][ \t]*", ", ", text)
    # Tidy what a comma left behind: before other punctuation, before a
    # line end, or doubled.
    text = re.sub(r",[ \t]*(?=[,.;:!?)\]])", "", text)
    text = re.sub(r",[ \t]+(?=\n|<br\s*/?>|</(?:p|div|li)>)", ",", text, flags=re.IGNORECASE)
    return _unmask_dash_free_zones(text, originals)


def _remote_text(prompt: str, *, purpose: str, max_tokens: int = 1500,
                 timeout: float = 60, slot_wait: float | None = None) -> str | None:
    """The remote model's answer to one prompt, or None when no remote
    endpoint is configured (remote_llm.config() names none) or the call
    fails. These small chat-side jobs never fall back to Claude. A chat
    purpose waits CHAT_SLOT_WAIT_S for a request slot unless `slot_wait`
    says otherwise (a long job can afford to queue)."""
    try:
        from preprocessor import remote_llm as _rl
    except ImportError:
        try:
            import remote_llm as _rl
        except ImportError:
            return None
    try:
        cfg = _rl.config()
        if not (cfg.get("endpoint") and cfg.get("model")):
            return None
        r = _rl.chat([{"role": "user", "content": prompt}], purpose=purpose,
                     max_tokens=max_tokens, timeout=timeout, cfg=cfg, slot_wait=slot_wait)
    except Exception as e:
        log.warning(f"remote {purpose} failed: {e}")
        return None
    return str(r.get("content") or "").strip() or None


# What stands in for each character of a dash the owner typed while the
# dash rules run (private-use characters outside _DASH_KEEP_RE's range).
_OWNER_DASH_PH = {"\u2014": "\ue010", "\u2013": "\ue011", "-": "\ue012"}


def _auto_rewrite_remove_dashes(draft_id: str) -> tuple[bool, str]:
    """Fetch the draft body, remove its em/en dashes, and update the draft
    in place.

    Fixed rules come first (_replace_dashes). Only a dash those rules
    leave goes to the remote model, when one is configured; no Claude call
    is made. Only the NEW reply text is touched: a dash in someone else's
    quoted paragraph is not ours to rewrite, and the length guard below is
    measured against the reply alone, because a long quoted thread can
    absorb the loss of the whole reply.

    A dash the owner typed in his own edit of the draft is his, not the
    assistant's: the house rule is for the assistant's writing, so his
    dashes are masked before the rules run and come back as he typed them
    (draft_owner.own_dash_spans), and the remote model is not asked to
    touch a body that holds any. The update-draft carries the backstop's
    marker (draft_owner.BOT_REWRITE_ENV), the one bot write a draft he
    edited takes.

    Returns (success, status_message). On any failure, returns False with
    a short reason; caller should fall back to the user-prompt path.
    """
    import subprocess as sp
    import tempfile
    try:
        from preprocessor import draft_owner as _do
    except ImportError:
        import draft_owner as _do

    # 1. Fetch the draft body
    try:
        result = sp.run(
            ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
             "get-message", "--message-id", draft_id, "--raw-html"],
            capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
        )
        msg = json.loads(result.stdout)
    except Exception as e:
        return False, f"could not fetch draft body: {e}"

    # --raw-html keeps the true HTML body. Without it get-message replaces
    # the body with extracted text truncated to 5000 chars, and writing that
    # back would silently shorten the draft.
    body = msg.get("body") or ""
    # update-draft accepts "Text" or "HTML" and nothing else, while Graph
    # reports "html" or "text".
    body_type = "HTML" if (
        msg.get("body_type") or "").lower().startswith("html") else "Text"
    if not body:
        return False, "draft body empty"
    # The quoted thread is not ours to rewrite, and on a long thread it is
    # most of the tokens. Split first, then test.
    _prefix, new_part, quoted_part = _split_new_from_quoted(body, body_type)
    if not new_part.strip():
        return False, "draft has no new reply text above the quoted thread"
    # The owner's own dashes stand in as placeholders no rule reads.
    mine = _do.own_dash_spans(new_part, _do.keys_for(draft_id))
    if mine and any(c in new_part for c in _OWNER_DASH_PH.values()):
        return False, "the draft holds the characters that stand in for the owner's dashes"
    held = new_part
    for start, end in reversed(mine):
        held = held[:start] + "".join(_OWNER_DASH_PH[c] for c in held[start:end]) + held[end:]
    if not _has_authored_dash(held):
        return False, "no em/en dashes found in the new reply text"

    # 2. Fixed rules first; the remote model only for a dash they leave.
    new_text = _replace_dashes(held)
    rewriter = "fixed rules"
    if _has_authored_dash(new_text) and not mine:
        prompt = (
            "Rewrite the email text below to remove every em-dash and "
            "en-dash, and every double hyphen used as a dash, replacing "
            "each with the most natural alternative punctuation (comma, "
            "period, semicolon, colon, parenthesis) or rephrasing the "
            "sentence if needed. Preserve everything else EXACTLY: HTML "
            "structure (if any), line breaks, signature, indentation, "
            "capitalisation, word choice. Do NOT add or remove any other "
            "content. Output ONLY the rewritten text, with no preamble, no "
            "markdown fences, no commentary.\n\n"
            f"Text (contentType={body_type}):\n{new_text}"
        )
        remote = _remote_text(prompt, purpose="chat-dash-rewrite",
                              max_tokens=min(8000, len(new_text) // 3 + 500),
                              timeout=120)
        if remote:
            if remote.startswith("```"):
                remote = re.sub(r"^```[a-zA-Z]*\n", "", remote)
                remote = re.sub(r"\n```$", "", remote).strip()
            # A dash the model left goes through the fixed rules again.
            new_text = _replace_dashes(remote)
            rewriter = "the remote model"

    for ch, ph in _OWNER_DASH_PH.items():
        new_text = new_text.replace(ph, ch)

    # The rewrite keeps the text and changes only the dashes, so a large
    # shrink means the model truncated or dropped structure. Measured
    # against the NEW portion, where the loss cannot hide behind a long
    # quoted thread.
    if len(new_text) < len(new_part) * 0.8:
        return False, (f"rewrite lost too much content ({len(new_part)} chars "
                       f"in, {len(new_text)} out), draft left alone")

    # What goes to update-draft is the NEW portion alone whenever a quoted
    # thread was found: graph_client.update_draft re-assembles a reply
    # around the thread it reads back from Graph. Handing it the whole
    # document would make it insert the thread a second time. With no
    # quoted thread, `new_text` IS the whole body.
    new_body = new_text

    # 3. Write to a temp file and call update-draft
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8",
            dir=str(_private_tmp()),
        ) as tf:
            tf.write(new_body)
            tmppath = tf.name
        try:
            result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "update-draft", "--message-id", draft_id,
                 "--body", "x", "--body-file", tmppath,
                 "--content-type", body_type],
                capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
                env={**os.environ, _do.BOT_REWRITE_ENV: "1"},
            )
            if result.returncode != 0:
                return False, f"update-draft failed: {result.stderr[:200]}"
        finally:
            try:
                os.remove(tmppath)
            except OSError:
                pass
    except Exception as e:
        return False, f"update-draft setup failed: {e}"

    return True, f"rewrote body without em/en dashes ({rewriter})"


def _run_post_draft_hook(draft_id: str, channel: str, thread_ts: str,
                          email_system: str = "outlook") -> None:
    """Run preflight checks on a newly-created draft and surface any
    findings to Slack BEFORE the :lock: confirmation block is rendered.

    This is the "post-draft" stage in the lifecycle: draft has been
    created (or updated), but the user hasn't been asked to Send yet.
    Surfacing preflight output here lets the user fix style/correctness
    issues (Teams links, empty bodies, missing quoted threads) during
    review rather than discovering them at Send time.

    Em-dash / en-dash errors are auto-fixed: fixed rules replace the
    dashes, the remote model rewrites any they leave (no Claude call), the
    draft is updated in place, and preflight runs again. Other errors still
    surface to Slack so the user can patch them. This avoids the
    user prompt for the most common preflight nag.

    Gmail drafts are skipped because preflight_check is Graph-specific.
    """
    if email_system != "outlook":
        return
    import subprocess as sp

    def _run_once() -> tuple[list, list]:
        try:
            result = sp.run(
                ["python3", str(SCRIPT_DIR / "preprocessor" / "graph_actions.py"),
                 "preflight-check", "--message-id", draft_id],
                capture_output=True, text=True, timeout=30, cwd=str(SCRIPT_DIR),
            )
            data = json.loads(result.stdout)
            return list(data.get("errors") or []), list(data.get("warnings") or [])
        except Exception as e:
            log.warning(f"post-draft hook: preflight subprocess failed: {e}")
            return [], []

    def _run_preflight() -> tuple[list, list]:
        """Preflight's findings. A read of the draft that missed it is tried
        again (DRAFT_READ_RETRY_S); one that still fails is logged and left
        out of the post, since the Send card's own read says so in one plain
        line."""
        errors, warnings = _run_once()
        for wait in DRAFT_READ_RETRY_S:
            if not any(_is_draft_read_error(e) and _send_error_is_missing(e) for e in errors):
                break
            time.sleep(wait)
            errors, warnings = _run_once()
        unread = [e for e in errors if _is_draft_read_error(e)]
        if unread:
            log.warning(f"post-draft hook: draft ...{draft_id[-12:]} not read: {str(unread[0])[:300]}")
        return [e for e in errors if not _is_draft_read_error(e)], warnings

    errors, warnings = _run_preflight()

    # If em-dashes are flagged, try to auto-fix without bothering the user.
    emdash_errors = [e for e in errors if _is_emdash_error(e)]
    other_errors = [e for e in errors if not _is_emdash_error(e)]
    rewrite_status = None  # None | "ok" | "failed:<reason>"

    if emdash_errors:
        ok, status = _auto_rewrite_remove_dashes(draft_id)
        rewrite_status = "ok" if ok else f"failed: {status}"
        log.info(f"post-draft hook: em-dash auto-fix → {rewrite_status}")
        if ok:
            # Re-run preflight; em-dash error should be gone.
            errors, warnings = _run_preflight()
            other_errors = [e for e in errors if not _is_emdash_error(e)]
            emdash_errors = [e for e in errors if _is_emdash_error(e)]
            # The body changed. A :lock: block already up for this draft
            # shows the pre-rewrite text, and what the user reviews has to
            # be what gets sent.
            try:
                _refresh_send_confirmation(draft_id)
            except Exception as e:
                log.warning(f"post-draft hook: confirmation refresh "
                            f"failed: {e}")

    if not errors and not warnings and rewrite_status is None:
        return

    lines: list[str] = []
    if rewrite_status == "ok" and not errors and not warnings:
        # Pure auto-fix success: short, low-key status only.
        lines.append(":sparkles: _Auto-fixed em-dashes in the draft._")
    else:
        lines.append(":mag: *Preflight on the draft I just created:*")
        if rewrite_status == "ok":
            lines.append(":sparkles: Auto-fixed em-dashes.")
        elif rewrite_status and rewrite_status.startswith("failed"):
            lines.append(f":warning: Em-dash auto-fix did not complete ({rewrite_status[8:]}); "
                         f"please remove dashes manually.")
        for e in other_errors + emdash_errors:
            lines.append(f":x: {e}")
        for w in warnings:
            lines.append(f":grey_exclamation: {w}")
        if errors:
            lines.append(
                "_The :lock: Send/Cancel block still appears below — Send will be "
                "blocked until errors are fixed. Reply with edits or open the draft "
                "in Outlook to patch._"
            )

    if not lines:
        return
    try:
        FRONTEND.post(
            channel=channel, thread_ts=thread_ts,
            text="\n".join(lines),
        )
    except Exception as e:
        log.warning(f"post-draft hook: slack post failed: {e}")
