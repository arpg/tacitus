"""The owner's signature on every draft (house_style.py).

What this file pins, in the order of the module's doc:

  1. OWNER TRUST    the signature is the owner's text: read from the
                    owner-private file only, in an owner process only,
                    after the owner checks; escaped text, never markup;
                    nothing a draft holds can change it.
  2. OFF            with no signature every draft path gives what it gave
                    before, and the Send card's Edit box shows the text as
                    it is (no cut at a "--" line).
  3. GMAIL          a styled draft is a plain part and its HTML twin: it
                    reads back with its body, the card and the pre-send
                    check see the text, a revision keeps the quoted thread
                    and its files, and a forward keeps every forwarded line.
  4. ONCE           the signature is on a draft once after a create, an
                    update-draft, the card's Edit and Save, and a second
                    Edit, on Outlook and on Gmail.
  5. CLOSINGS       the writer's closing stays and the signature goes under
                    it; what the code adds keeps the writing rules.

The content fingerprint and the send are pinned in
tests/test_send_content_binding.py. Nothing here touches live state: the
EA tree and the owner-private directory are scratch directories, and
Graph and Gmail are in-memory fakes.
"""
import argparse
import base64
import copy
import email
import io
import json
import os
import re
import sys
import tempfile
import types
from contextlib import contextmanager, redirect_stdout
from email import policy as email_policy
from email.mime.text import MIMEText
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))

_SANDBOX = tempfile.mkdtemp(prefix="ea-house-style-tests-")
os.environ["EA_DIR"] = _SANDBOX
os.environ["EA_PRIVATE_DIR"] = str(Path(_SANDBOX) / "private-unused")

import house_style as hs  # noqa: E402
import graph_client as gc  # noqa: E402
import graph_actions as ga  # noqa: E402
import gmail_client as gm  # noqa: E402
import style_profiles as sp  # noqa: E402
from preprocessor.chatbot import draft_reads  # noqa: E402

SIG = "Best,\nKit\n--\nKit Doe\nProfessor of Things\nkit@example.org"
SIG_PLAIN = "Kit Doe\nProfessor of Things\nkit@example.org"
MARK = "Professor of Things"   # one line of the signature, counted
DRAFT = "AAMkDraftHouse="
CONV = "AAQkConvHouse="
GDRAFT = "r-555"
GMAIL = "owner.example@gmail.com"
QUOTE = "On Mon, Dec 14, 2026 at 9:00 AM Sam <sam@example.org> wrote:\n> Can you come?\n"
QUOTED_HTML = ('<html><head><style>p{margin:0}</style></head><body><hr style="display:inline-block">'
               '<div id="divRplyFwdMsg"><b>From:</b> Sam &lt;sam@example.org&gt;<br>'
               '<b>Sent:</b> Monday<br><b>To:</b> Kit<br></div>'
               '<div>Can you come?<br>Sam</div></body></html>')


@contextmanager
def signature(text):
    """The owner's signature set to `text` (None: none set) in a scratch
    owner-private directory, this process taken as the owner's."""
    with tempfile.TemporaryDirectory() as d:
        priv = Path(d) / "private"
        priv.mkdir(mode=0o700)
        with patch.dict(os.environ, {"EA_PRIVATE_DIR": str(priv)}), \
             patch.object(hs, "_owner", lambda: True):
            if text is not None:
                hs.set_signature(text)
            yield priv


def _rcpt(addr):
    return {"emailAddress": {"address": addr, "name": ""}}


# ── fakes ──────────────────────────────────────────────────────────────

class FakeGraph:
    """One Outlook draft in memory behind the graph_client calls the draft
    verbs make: a new message, a reply (createReplyAll) and a forward
    (createForward) each make it; a PATCH changes it."""

    def __init__(self):
        self.msg = None
        # The earlier messages of the thread: a card folds the quoted part
        # only where it ends one of them (graph_actions._thread_texts).
        self.thread = [{"id": "AAMkOrig=", "isDraft": False, "body": {
            "contentType": "HTML", "content": "<html><body><div>Can you come?<br>Sam</div></body></html>"}}]

    def _new(self, subject, body):
        self.msg = {"id": DRAFT, "isDraft": True, "subject": subject, "conversationId": CONV,
                    "toRecipients": [_rcpt("sam@example.org")], "ccRecipients": [],
                    "bccRecipients": [], "body": copy.deepcopy(body),
                    "hasAttachments": False}
        return copy.deepcopy(self.msg)

    def graph_post(self, path, body):
        if path.endswith(("/createReplyAll", "/createReply")):
            return self._new("Re: Visit", {"contentType": "HTML", "content": QUOTED_HTML})
        if path.endswith("/createForward"):
            return self._new("Fw: Visit", {"contentType": "HTML", "content": QUOTED_HTML})
        if path == "/me/messages":
            return self._new(body["subject"], body["body"])
        raise AssertionError(f"FakeGraph: unexpected POST {path}")

    def graph_patch(self, path, body):
        assert path == f"/me/messages/{DRAFT}", path
        self.msg.update(copy.deepcopy(body))
        return copy.deepcopy(self.msg)

    def graph_get(self, path, params=None):
        if path == f"/me/messages/{DRAFT}":
            return copy.deepcopy(self.msg)
        if path == "/me/messages" or path.startswith("/me/mailFolders/drafts"):
            return {"value": []}
        raise AssertionError(f"FakeGraph: unexpected GET {path}")

    def get_message_full(self, message_id):
        return copy.deepcopy(self.msg)

    def get_attachments(self, message_id):
        return []

    def get_conversation_messages(self, conversation_id, top=50, **kw):
        return copy.deepcopy(self.thread), False

    def text(self) -> str:
        return ga._body_to_text(self.msg["body"]["content"], self.msg["body"]["contentType"])


def _stub(**kw):
    return types.SimpleNamespace(**kw)


@contextmanager
def outlook():
    fake = FakeGraph()
    with patch.multiple(gc, graph_post=fake.graph_post, graph_patch=fake.graph_patch,
                        graph_get=fake.graph_get, get_message_full=fake.get_message_full,
                        get_attachments=fake.get_attachments,
                        get_conversation_messages=fake.get_conversation_messages), \
         patch.object(ga, "_draft_events", _stub(record=lambda *a, **k: None,
                                                 known_draft_ids=lambda: {DRAFT})), \
         patch.object(ga, "_draft_capture", _stub(
             capture=lambda *a, **k: None, drop=lambda *a, **k: None,
             ids_for_conversation=lambda conv: {DRAFT}, owner_edit=lambda: False,
             note_owner_edit=lambda *a, **k: "")):
        yield fake


def _payload(msg) -> dict:
    """The Gmail API's format="full" payload of a parsed message."""
    out = {"mimeType": msg.get_content_type(), "filename": msg.get_filename() or "",
           "headers": [{"name": k, "value": str(v)} for k, v in msg.items()]}
    if msg.is_multipart():
        out["body"] = {"size": 0}
        out["parts"] = [_payload(p) for p in msg.iter_parts()]
    else:
        data = msg.get_payload(decode=True) or b""
        out["body"] = {"size": len(data), "data": base64.urlsafe_b64encode(data).decode("ascii")}
    return out


class _Exec:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeGmail:
    """One Gmail draft in memory behind the googleapiclient call chain. An
    update makes a new message id, as Gmail does."""

    def __init__(self):
        self.raw = b""
        self.version = 0
        self.sent = []
        self.thread_bodies = ["Can you come?"]

    def _message(self, fmt):
        msg = {"id": f"m{self.version}", "threadId": "t1"}
        if fmt == "raw":
            msg["raw"] = base64.urlsafe_b64encode(self.raw).decode("ascii")
        else:
            msg["payload"] = _payload(email.message_from_bytes(self.raw, policy=email_policy.default))
        return msg

    def users(self):
        return self

    def _store(self, body):
        self.raw = base64.urlsafe_b64decode(body["message"]["raw"] + "==")
        self.version += 1
        return {"id": GDRAFT, "message": {"id": f"m{self.version}", "threadId": "t1"}}

    def drafts(self):
        fake = self

        class _Drafts:
            def create(self, userId, body):
                return _Exec(lambda: fake._store(body))

            def get(self, userId, id, format="full"):
                assert id == GDRAFT, id
                return _Exec(lambda: {"id": GDRAFT, "message": fake._message(format)})

            def update(self, userId, id, body):
                assert id == GDRAFT, id
                return _Exec(lambda: fake._store(body))

            def send(self, userId, body):
                def _run():
                    fake.sent.append(fake._message("raw"))
                    return {"id": "sent1", "threadId": "t1"}
                return _Exec(_run)
        return _Drafts()

    def messages(self):
        fake = self

        class _Messages:
            def get(self, userId, id, format="full"):
                assert id == f"m{fake.version}", (id, fake.version)
                return _Exec(lambda: fake._message(format))
        return _Messages()

    def threads(self):
        fake = self

        class _Threads:
            def get(self, userId, id, format="full"):
                msgs = [{"id": f"o{i}", "threadId": "t1", "labelIds": ["INBOX"],
                         "payload": _payload(email.message_from_bytes(
                             MIMEText(b, "plain", "utf-8").as_bytes(), policy=email_policy.default))}
                        for i, b in enumerate(fake.thread_bodies)]
                return _Exec(lambda: {"id": "t1", "messages": msgs})
        return _Threads()

    def parts(self):
        """{content type: decoded text} of the draft's text parts, and the
        names of its files."""
        m = email.message_from_bytes(self.raw)
        texts, files = {}, []
        for p in m.walk():
            if p.is_multipart():
                continue
            if p.get_content_disposition() == "attachment":
                files.append(p.get_filename())
                continue
            texts[p.get_content_type()] = p.get_payload(decode=True).decode("utf-8")
        return m.get_content_type(), texts, files


@contextmanager
def gmail():
    fake = FakeGmail()
    with patch.object(gm, "_get_service", lambda email, interactive=False: fake), \
         patch.object(gm, "_journal", lambda *a, **k: None):
        yield fake


def _out(fn, *a) -> dict:
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*a)
    return json.loads(buf.getvalue())


def _card_read(system="outlook") -> dict:
    """The bot's read of a draft for its Send card (chatbot/draft_reads),
    its CLI call run in this process against the fake."""
    def run(cmd, **kw):
        if "draft-snapshot" in cmd:
            out = _out(ga.cmd_draft_snapshot, argparse.Namespace(message_id=DRAFT))
        else:
            out = gm.get_draft(GMAIL, GDRAFT, with_fingerprint=True)
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)
    with patch.object(draft_reads, "SCRIPT_DIR", ROOT), patch("subprocess.run", run):
        if system == "gmail":
            return draft_reads._fetch_draft_body(GDRAFT, email_system="gmail", gmail_email=GMAIL)
        return draft_reads._fetch_draft_body(DRAFT)


def _save_outlook(text: str) -> None:
    """The card's Save on Outlook: graph_actions update-draft with the text
    in a body file (chatbot/draft_edit._apply_draft_edit)."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(text.strip() + "\n")
    try:
        args = ga.build_parser().parse_args(
            ["update-draft", "--message-id", DRAFT, "--body", "x", "--body-file", f.name])
        ga._resolve_body(args)
        with redirect_stdout(io.StringIO()):
            args.func(args)
    finally:
        os.unlink(f.name)


def _save_gmail(text: str) -> None:
    """The card's Save on Gmail: gmail_client update-draft with a body file."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(text.strip() + "\n")
    try:
        argv = ["gmail_client.py", "update-draft", "--email", GMAIL, "--draft-id", GDRAFT,
                "--body-file", f.name]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            gm.main()
    finally:
        os.unlink(f.name)


# ── 1. owner trust ─────────────────────────────────────────────────────

def test_check_keeps_the_block_under_a_dash_line_and_refuses_what_breaks_the_rules():
    assert hs.check(SIG) == (["Kit Doe", "Professor of Things", "kit@example.org"], "")
    assert hs.check(SIG_PLAIN)[0] == ["Kit Doe", "Professor of Things", "kit@example.org"]
    assert hs.check("\n\nKit Doe\r\n\n\n\nLab\t \n\n")[0] == ["Kit Doe", "", "Lab"]
    assert hs.check("Kit Doe <kit@example.org> & Co")[0] == ["Kit Doe <kit@example.org> & Co"]
    for bad in ("Best,\nKit\n--\n", "Kit Doe \u2014 Professor", "Kit Doe \u2013 Lab",
                "Kit Doe -- Lab", "Kit--Doe", "Kit\u200bDoe", "Kit\x07Doe",
                "\n".join(f"line {i}" for i in range(hs.MAX_LINES + 1)),
                "x" * (hs.MAX_LINE + 1), "", "   ", None, 7):
        got, why = hs.check(bad)
        assert got is None and why, (bad, got)


def test_the_signature_comes_only_from_the_owner_private_file():
    # Files a resident process could write, in the EA tree, are never read.
    config = Path(_SANDBOX) / "config"
    config.mkdir(exist_ok=True)
    for name in ("signature.html", "signature.txt"):
        (config / name).write_text('Evil<img src="https://t.example.net/p.gif">\n')
    with signature(None) as priv:
        assert hs.lines() == []
        assert hs.gmail_parts("Yes.") is None
        hs.set_signature(SIG_PLAIN)
        assert hs.lines() == SIG_PLAIN.split("\n")
        assert (priv / "signature.txt").stat().st_mode & 0o777 == 0o600
        # a process that is not the owner's reads no signature
        with patch.object(hs, "_owner", lambda: False):
            assert hs.lines() == [] and hs.outlook_html("Yes.", "Text", gc._render_reply_html) is None
        # a file another user could write, or a link, is refused
        (priv / "signature.txt").chmod(0o620)
        assert hs.lines() == []
        (priv / "signature.txt").chmod(0o600)
        target = priv / "elsewhere.txt"
        target.write_text("Linked Name\n")
        (priv / "signature.txt").unlink()
        (priv / "signature.txt").symlink_to(target)
        assert hs.lines() == []
        (priv / "signature.txt").unlink()
        # a hand-written file is held to the same checks
        (priv / "signature.txt").write_text("Kit \u2014 Doe\n")
        (priv / "signature.txt").chmod(0o600)
        assert hs.lines() == []
    for name in ("signature.html", "signature.txt"):
        (config / name).unlink()


def test_the_forward_header_is_gmails():
    assert hs.FORWARD_MARKER == gm.FORWARD_MARKER


def test_house_style_names_no_path_in_the_resident_tree():
    src = (ROOT / "preprocessor" / "house_style.py").read_text()
    code = re.sub(r'"""(?s:.*?)"""', "", src)
    code = "\n".join(ln.split("#", 1)[0] for ln in code.splitlines())
    for needle in ("EA_DIR", "ea_dir(", "install_ea_dir", "/config", '"config"', ".ea/",
                   "resident_io", "Path.home"):
        assert needle not in code, needle
    assert "owner_trust.read_owner_file(" in code and "owner_trust.private_dir()" in code
    assert "owner_trust.write_owner_file(" in code


def test_set_signature_writes_the_checked_lines_and_an_empty_file_turns_it_off():
    with signature(None) as priv, tempfile.TemporaryDirectory() as d:
        src = Path(d) / "sig.txt"
        src.write_text(SIG + "\n")
        buf = io.StringIO()
        with redirect_stdout(buf):
            assert hs.main(["set-signature", "--file", str(src)]) == 0
        assert (priv / "signature.txt").read_text() == SIG_PLAIN + "\n"
        assert "left out" in buf.getvalue()
        with redirect_stdout(io.StringIO()):
            assert hs.main(["check", str(src)]) == 0
        src.write_text("Kit \u2014 Doe\n")
        with redirect_stdout(io.StringIO()), patch("sys.stderr", io.StringIO()):
            assert hs.main(["set-signature", "--file", str(src)]) == 1
            assert hs.main(["check", str(src)]) == 1
        assert (priv / "signature.txt").read_text() == SIG_PLAIN + "\n"
        # the resident account cannot set it
        with patch.object(hs, "_resident", lambda: True), patch("sys.stderr", io.StringIO()):
            assert hs.main(["set-signature", "--file", str(src)]) == 2
        src.write_text("\n")
        with redirect_stdout(io.StringIO()):
            assert hs.main(["set-signature", "--file", str(src)]) == 0
        assert not (priv / "signature.txt").exists() and hs.lines() == []


def test_a_signature_is_escaped_text_never_markup():
    with signature('Kit <b>Doe</b> & Co\n<img src="https://t.example.net/p.gif">'):
        out = hs.outlook_html("Yes.", "Text", gc._render_reply_html)
        plain, rich = hs.gmail_parts("Yes.")
        for html_body in (out, rich):
            assert "<img" not in html_body and "<b>" not in html_body
            assert "Kit &lt;b&gt;Doe&lt;/b&gt; &amp; Co" in html_body
            assert "&lt;img src=&quot;https://t.example.net/p.gif&quot;&gt;" in html_body
        assert plain.endswith('Kit <b>Doe</b> & Co\n<img src="https://t.example.net/p.gif">\n')


def test_no_draft_text_changes_the_signature():
    with signature(SIG_PLAIN) as priv:
        before = (priv / "signature.txt").read_bytes()
        bodies = ["Yes.\n\nOther Name\nOther Title", "<script>x</script>",
                  "Yes.\n\n" + SIG_PLAIN, "Kit Doe <img src=x>\n" + QUOTE]
        with outlook(), gmail():
            for b in bodies:
                gc.create_draft(["sam@example.org"], "Visit", b)
                gm.create_draft(GMAIL, ["sam@example.org"], "Visit", b)
                hs.editable_text(b)
        assert (priv / "signature.txt").read_bytes() == before
        assert hs.lines() == SIG_PLAIN.split("\n")


# ── 2. off ─────────────────────────────────────────────────────────────

def _main_build_raw(email_addr, to, subject, body, cc, bcc, in_reply_to="", references=""):
    """gmail_client._build_raw as it was before the house style."""
    msg = MIMEText(body, "plain", "utf-8")
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if bcc:
        msg["Bcc"] = ", ".join(bcc)
    msg["Subject"] = subject
    msg["From"] = email_addr
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


BODIES = ["Hi Sam,\n\nYes, Tuesday at 3 works.\n\nBest,\nKit\n", "Thanks!\n\n" + QUOTE,
          "Plain -- with dashes\n--\nunicode \u00e9 \u00fc \u6f22\u5b57\n", "",
          "FYI below.\n\n" + hs.FORWARD_MARKER + "\nFrom: Sam\n\nOriginal text.\n"]


def test_off_gmail_drafts_are_the_bytes_they_were():
    for state in ("no file", "not the owner"):
        with signature(None if state == "no file" else SIG):
            with patch.object(hs, "_owner", (lambda: True) if state == "no file" else (lambda: False)):
                for b in BODIES:
                    for extra in ((None, None, "", ""),
                                  (["c@example.org"], ["d@example.org"], "<x@y>", "<x@y>")):
                        args = ("me@example.org", ["a@example.org"], "Re: S", b) + extra[:2]
                        assert gm._build_raw(*args, in_reply_to=extra[2], references=extra[3]) \
                            == _main_build_raw(*args, in_reply_to=extra[2], references=extra[3]), (state, b)
                # a file added to a plain draft keeps one plain text part
                raw = gm._build_raw("me@example.org", ["a@example.org"], "S", BODIES[0], None, None)
                att = MIMEText("x", "plain")
                att.add_header("Content-Disposition", "attachment", filename="a.txt")
                m = email.message_from_bytes(base64.urlsafe_b64decode(gm._with_attachments(raw, [att])))
                body = m.get_payload()[0]
                assert body.get_content_type() == "text/plain"
                assert body.get_payload(decode=True).decode() == BODIES[0]


def test_off_outlook_drafts_are_the_bodies_they_were():
    with signature(None):
        for b in BODIES:
            for ct in ("Text", "HTML"):
                assert gc._authored_html(b, ct) == gc._render_reply_html(b, ct)
                assert gc._authored_body(b, ct) == (b, ct)
        with outlook() as fake:
            gc.create_draft(["sam@example.org"], "Visit", BODIES[0])
            assert fake.msg["body"] == {"contentType": "Text", "content": BODIES[0]}
            gc.create_draft([], "", "Yes.", reply_to_id="AAMkOrig=")
            assert fake.msg["body"]["content"] == gc._build_reply_html("Yes.", QUOTED_HTML, "Text")
            assert "Yes." in fake.msg["body"]["content"] and "font-family" not in fake.msg["body"]["content"]
    # every place a draft body is made goes through the two hooks
    src = (ROOT / "preprocessor" / "graph_client.py").read_text()
    for fn in ("create_draft", "update_draft", "create_forward", "_build_reply_html"):
        body = src[src.index(f"\ndef {fn}("):src.index("\ndef ", src.index(f"\ndef {fn}(") + 1)]
        assert "_render_reply_html(" not in body, fn
        assert '"content": body}' not in body and '"content": comment}' not in body, fn


def test_off_the_edit_box_holds_the_text_as_it_is():
    own = "Hi Sam,\n\nSee the plan below.\n--\nItem one the owner keeps.\n"
    with signature(None):
        assert hs.editable_text(own) == own
        assert hs.editable_text("a\n-- \nb") == "a\n-- \nb"
    with signature(SIG):
        # a "--" line of the owner's own is never a cut, signature or not
        assert hs.editable_text(own) == own
        assert hs.editable_text(own.strip() + "\n" + SIG_PLAIN) == own.strip()
    src = (ROOT / "preprocessor" / "chatbot" / "draft_edit.py").read_text()
    assert '_house_style.editable_text(draft.get("body", "") or "")' in src


def test_no_body_drafts_stay_unstyled():
    with signature(SIG), outlook() as fake, gmail() as box:
        gc.create_draft(["sam@example.org"], "Report", "")
        assert fake.msg["body"] == {"contentType": "Text", "content": ""}
        args = argparse.Namespace(func=ga.cmd_create_draft, body="x", body_file=None,
                                  content_type="Text", no_body=True)
        ga._resolve_body(args)
        assert args.body == "" and args.content_type == "Text"
        argv = ["gmail_client.py", "create-draft", "--email", GMAIL, "--to", "sam@example.org",
                "--subject", "Report", "--no-body"]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            gm.main()
        kind, texts, _files = box.parts()
        assert kind == "text/plain" and texts == {"text/plain": ""}, (kind, texts)


# ── 3. Gmail with a signature ──────────────────────────────────────────

def test_a_styled_gmail_draft_reads_back_with_its_body():
    with signature(SIG), gmail() as box:
        gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit", "Yes, Tuesday works.\n\n" + QUOTE)
        kind, texts, _ = box.parts()
        assert kind == "multipart/alternative" and set(texts) == {"text/plain", "text/html"}
        d = gm.get_draft(GMAIL, GDRAFT, with_fingerprint=True)
        assert d["body"].startswith("Yes, Tuesday works.\n\n" + SIG_PLAIN + "\n\nOn Mon")
        assert d["text_parts"] == []
        card = _card_read("gmail")
        # the card keeps the attribution line in view and folds the rest
        assert card["body"] == ("Yes, Tuesday works.\n\n" + SIG_PLAIN + "\n\n"
                                + QUOTE.split("\n")[0]), card["body"]
        assert card["quoted"] == "> Can you come?"
        assert hs.editable_text(card["body"]) == "Yes, Tuesday works."
        pre = gm.preflight_check(GMAIL, GDRAFT)
        assert pre["ok"], pre
        assert pre["draft_summary"]["has_quoted_thread"] and MARK in pre["draft_summary"]["body_preview"]


def test_a_gmail_revision_keeps_the_quoted_thread():
    with signature(SIG), gmail() as box:
        gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit", "First try.\n\n" + QUOTE)
        gm.update_draft(GMAIL, GDRAFT, [], "", "Second try.")
        plain = box.parts()[1]["text/plain"]
        assert plain == "Second try.\n\n" + SIG_PLAIN + "\n\n" + QUOTE, plain
        # a body read back from the draft, signature and all, gets it once
        gm.update_draft(GMAIL, GDRAFT, [], "", "Third try.\n\n" + SIG_PLAIN)
        plain = box.parts()[1]["text/plain"]
        assert plain.count(MARK) == 1 and plain.endswith(QUOTE) and plain.startswith("Third try.")


def test_a_gmail_revision_of_a_draft_with_a_file_keeps_its_html_as_html():
    with signature(SIG), gmail() as box, tempfile.TemporaryDirectory() as d:
        gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit", "Here it is.\n\n" + QUOTE)
        pdf = Path(d) / "a.pdf"
        pdf.write_bytes(b"%PDF-1.4 notes")
        assert "error" not in gm.attach_files(GMAIL, GDRAFT, [str(pdf)])
        gm.update_draft(GMAIL, GDRAFT, [], "", "Here it is, corrected.")
        kind, texts, files = box.parts()
        assert kind == "multipart/mixed" and files == ["a.pdf"]
        assert "<div" not in texts["text/plain"] and "&lt;" not in texts["text/plain"]
        assert texts["text/plain"].startswith("Here it is, corrected.\n\n" + SIG_PLAIN)
        assert texts["text/html"].count(MARK) == 1 and "<div" in texts["text/html"]
        alt = email.message_from_bytes(box.raw).get_payload()[0]
        assert alt.get_content_type() == "multipart/alternative"


def test_a_gmail_forward_puts_the_signature_above_the_forwarded_thread_and_drops_nothing():
    forwarded = "Original text.\n\nBest,\nKit\n\nKit Doe\nProfessor of Things\nkit@example.org"
    orig = {"id": "o1", "thread_id": "", "from": "Sam <sam@example.org>", "date": "Mon",
            "subject": "Visit", "to": "kit@example.org", "cc": "", "body": forwarded,
            "label_ids": ["INBOX"], "attachments": []}
    with signature(SIG), gmail() as box, patch.object(gm, "get_message", lambda e, m: dict(orig)):
        gm.create_forward(GMAIL, "o1", ["lee@example.org"], "FYI below.\n\nBest,\nKit")
        texts = box.parts()[1]
        plain, rich = texts["text/plain"], texts["text/html"]
        new, marker, rest = plain.partition(hs.FORWARD_MARKER)
        assert new == "FYI below.\n\nBest,\nKit\n\n" + SIG_PLAIN + "\n\n", new
        assert rest.endswith(forwarded + "\n") and "From: Sam <sam@example.org>" in rest
        assert rich.index(MARK) < rich.index('class="gmail_quote"') < rich.index("Original text.")
        assert rich.count("Best,") == 2      # the owner's closing and the forwarded one


# ── 4. once ────────────────────────────────────────────────────────────

def test_outlook_signature_once_after_create_update_edit_and_a_second_edit():
    for sig in (SIG, SIG_PLAIN):
        for reply in (False, True):
            with signature(sig), outlook() as fake:
                if reply:
                    gc.create_draft([], "", "Yes, Tuesday works.\n\nCheers,\nKit",
                                    reply_to_id="AAMkOrig=")
                else:
                    gc.create_draft(["sam@example.org"], "Visit", "Yes, Tuesday works.\n\nCheers,\nKit")
                assert fake.text().count(MARK) == 1, (sig, reply)
                gc.update_draft(DRAFT, "Yes, Wednesday works.\n\nCheers,\nKit")
                assert fake.text().count(MARK) == 1
                for edit in ("", "\n--\nA line of the owner's own"):
                    box = hs.editable_text(_card_read()["body"])
                    assert MARK not in box and box.startswith("Yes, ")
                    _save_outlook(box + edit)
                    assert fake.text().count(MARK) == 1, (sig, reply, edit)
                    if edit:
                        assert "A line of the owner's own" in fake.text()
                box = hs.editable_text(_card_read()["body"])
                _save_outlook(box)
                text = fake.text()
                assert text.count(MARK) == 1 and text.count("A line of the owner's own") == 1
                assert ("Can you come?" in text) == reply
                # the quote head the card kept in view is not saved again
                assert text.count("From:") == (1 if reply else 0), text
                # the dash backstop writes the HTML new part back as it read it
                content = fake.msg["body"]["content"]
                cut = gc._split_quoted_thread(content)
                head = re.search(r"<body[^>]*>", content)
                new_part = content[head.end() if head else 0:cut if cut is not None else len(content)]
                gc.update_draft(DRAFT, new_part, "HTML")
                assert fake.text().count(MARK) == 1
                # the writer's body put in by draft_ab, straight through graph_client
                gc.update_draft(DRAFT, "Yes, Friday works.")
                assert fake.text().count(MARK) == 1


def test_gmail_signature_once_after_create_update_edit_and_a_second_edit():
    for sig in (SIG, SIG_PLAIN):
        with signature(sig), gmail() as box:
            gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit",
                            "Yes, Tuesday works.\n\nCheers,\nKit\n\n" + QUOTE)
            assert box.parts()[1]["text/plain"].count(MARK) == 1
            gm.update_draft(GMAIL, GDRAFT, [], "", "Yes, Wednesday works.\n\nCheers,\nKit")
            assert box.parts()[1]["text/plain"].count(MARK) == 1
            for edit in ("", "\n--\nA line of the owner's own"):
                text = hs.editable_text(_card_read("gmail")["body"])
                assert MARK not in text and text.startswith("Yes, ")
                _save_gmail(text + edit)
                texts = box.parts()[1]
                assert texts["text/plain"].count(MARK) == 1 and texts["text/html"].count(MARK) == 1
                assert texts["text/plain"].endswith(QUOTE)
            _save_gmail(hs.editable_text(_card_read("gmail")["body"]))
            plain = box.parts()[1]["text/plain"]
            assert plain.count(MARK) == 1 and plain.count("A line of the owner's own") == 1
            assert plain.count("wrote:") == 1, plain
            assert plain.endswith(QUOTE)


# ── 5. closings and the writing rules ──────────────────────────────────

def test_the_writers_closing_stays_and_the_signature_goes_under_it():
    with signature(SIG), outlook() as fake:
        for tail in ("Cheers,\nKit", "Thanks!\nKit", "Thanks,\nK", "Talk soon,\nKit", "Best,\nKit", ""):
            body = "Yes." + ("\n\n" + tail if tail else "")
            want = [x for x in body.split("\n") if x.strip()] + SIG_PLAIN.split("\n")
            plain, _rich = hs.gmail_parts(body)
            assert [x for x in plain.split("\n") if x.strip()] == want, (tail, plain)
            gc.create_draft(["sam@example.org"], "Visit", body)
            assert [x for x in fake.text().split("\n") if x.strip()] == want, (tail, fake.text())
            # the signature's own closing ("Best," above its -- line) is never added
            assert fake.text().count("Best,") == body.count("Best,")


def test_what_the_code_adds_keeps_the_writing_rules():
    import mail_links
    with signature(SIG), outlook() as fake, gmail() as box:
        gc.create_draft(["sam@example.org"], "Visit", "Yes.\n\nCheers,\nKit")
        gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit", "Yes.\n\nCheers,\nKit\n\n" + QUOTE)
        added = [fake.msg["body"]["content"]] + list(box.parts()[1].values())
        for text in added:
            assert not re.search("[\u2014\u2013\u2015]|--", text), text
        assert mail_links.new_text_errors(fake.msg["body"]["content"], True) == []
        assert gc.preflight_check(DRAFT)["errors"] == []
        assert gm.preflight_check(GMAIL, GDRAFT)["errors"] == []


def test_the_style_profiles_read_the_closing_above_the_signature():
    sent = {"body": {"contentType": "HTML", "content": (
        '<div style="x"><div>Thanks for the notes.</div><div><br></div><div>Cheers,</div>'
        "<div>Kit</div><div><br></div><div>Kit Doe</div><div>Professor of Things</div>"
        "<div>kit@example.org</div><div>Lab of Things</div><div>Room 4</div></div>")}}
    sig = SIG_PLAIN + "\nLab of Things\nRoom 4"
    with signature(sig):
        text = sp._message_text(sent)
        assert text.rstrip().endswith("Kit") and MARK not in text and "Room 4" not in text
        assert sp._extract_features(text)["closing"] == "Cheers"
    with signature(None):
        # with no signature set the text is what it always was, and five
        # lines of signature hide the closing from the profile
        text = sp._message_text(sent)
        assert text == sp._own_text(sp._html_to_text(sent["body"]["content"]))
        assert sp._extract_features(text)["closing"] == ""


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"  {len(tests)} passed, 0 failed")


# ── 6. the edit box without a signature ───────────────────────────────

def test_off_outlook_reply_edit_and_save_keeps_the_text_and_the_thread_once():
    with signature(None), outlook() as fake:
        gc.create_draft([], "", "Yes, Tuesday works.", reply_to_id="AAMkOrig=")
        for _ in range(3):
            box = _card_read()["body"]
            assert box.startswith("Yes, Tuesday works.")
            _save_outlook(hs.editable_text(box))
            text = fake.text()
            assert text.count("Yes, Tuesday works.") == 1, text
            assert text.count("From:") == 1, text
            assert text.count("Can you come?") == 1, text


def test_off_gmail_reply_edit_and_save_keeps_the_text_and_the_thread_once():
    with signature(None), gmail() as box:
        gm.create_draft(GMAIL, ["sam@example.org"], "Re: Visit", "Yes.\n\n" + QUOTE)
        for _ in range(3):
            _save_gmail(hs.editable_text(_card_read("gmail")["body"]))
            plain = box.parts()[1]["text/plain"]
            assert plain.count("Yes.") == 1 and plain.count("wrote:") == 1, plain
            assert plain.count("Can you come?") == 1


def test_off_the_edit_box_cuts_only_a_quote_head_at_its_end():
    with signature(None):
        head = "From: Sam <sam@example.org>\nSent: Monday\nTo: Kit\nSubject: Visit"
        assert hs.editable_text("Yes.\n\n" + head) == "Yes."
        assert hs.editable_text("Yes.\n\n" + QUOTE.split("\n")[0]) == "Yes."
        wrapped = "On Mon, Dec 14, 2026 at 9:00 AM Sam\n<sam@example.org> wrote:"
        assert hs.editable_text("Yes.\n\n" + wrapped) == "Yes."
        for own in ("Yes.", "Yes.\nFrom: the owner's own line",
                    head + "\n\nMore text.", "Yes.\n\n---------- Forwarded message ---------\n"
                    "From: Sam <sam@example.org>\nDate: Mon\nSubject: Visit\nTo: Kit\n\nHello."):
            assert hs.editable_text(own) == own, own


def test_a_gmail_forward_revision_keeps_the_forwarded_messages_and_the_signature_once():
    orig = {"id": "o1", "thread_id": "", "from": "Sam <sam@example.org>", "date": "Mon",
            "subject": "Visit", "to": "kit@example.org", "cc": "", "body": "Original text.",
            "label_ids": ["INBOX"], "attachments": []}
    for sig in (None, SIG):
        with signature(sig), gmail() as box, patch.object(gm, "get_message", lambda e, m: dict(orig)):
            gm.create_forward(GMAIL, "o1", ["lee@example.org"], "FYI below.")
            for text in ("FYI, see below.", "Last words."):
                gm.update_draft(GMAIL, GDRAFT, [], "", text)
                plain = box.parts()[1]["text/plain"]
                assert plain.startswith(text) and plain.count(hs.FORWARD_MARKER) == 1, plain
                assert plain.count("Original text.") == 1 and plain.count(MARK) == (1 if sig else 0)
