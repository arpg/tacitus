"""Images in mail on both providers and both harnesses.

A picture the body shows (an inline, cid: image) is an attachment, and
Graph's hasAttachments leaves it out. These tests hold that every reader
lists it with its flags (Outlook get-attachments, get-message,
get-conversation; Gmail's attachment parts), that the sealed record names
it, that `mail_actions.py describe-attachment` reads it through the local
model (stubbed) or, with none, saves it outside sealed mail, that the
mediator classifies the verb, and that a Codex chat turn keeps view_image
and names the verb. Every Graph, Gmail and model call is a stub; the
fixtures are made-up values.
"""
import base64
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

# gmail_client and graph_client bind EA_DIR at import.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-mail-images-")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))

import codex_harness as cg  # noqa: E402
import codex_turn as ct  # noqa: E402
import gmail_client  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client as gc  # noqa: E402
import mail_actions  # noqa: E402
import mail_images  # noqa: E402
import mail_mediation as MM  # noqa: E402
import mail_mediator  # noqa: E402
import mail_privacy as mp  # noqa: E402
import remote_llm as rl  # noqa: E402

MID = "AAMkAGI2TG93AAA" + "x" * 40 + "="
CONV = "AAQkAGI2TG93AAA" + "c" * 30 + "="
# A 1x1 PNG.
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4 made-up"

# Graph's attachment list for one message: a schedule pasted into the body,
# a signature logo, a photo attached in its own right, and a PDF.
OUTLOOK_ATTS = [
    {"id": "AAMkATT1=", "name": "image001.png", "contentType": "image/png", "size": 48210,
     "isInline": True, "contentId": "image001.png@01DB0000.00000000"},
    {"id": "AAMkATT2=", "name": "image002.png", "contentType": "image/png", "size": 2900,
     "isInline": True, "contentId": "image002.png@01DB0000.00000000"},
    {"id": "AAMkATT3=", "name": "site-photo.jpg", "contentType": "image/jpeg", "size": 120000,
     "isInline": False, "contentId": None},
    {"id": "AAMkATT4=", "name": "agenda.pdf", "contentType": "application/pdf", "size": 51000,
     "isInline": False, "contentId": None},
]
HTML = ('<html><body><p>The schedule for the visit is below.</p>'
        '<img src="cid:image001.png@01DB0000.00000000" width="600">'
        '<p>Thanks,<br>Pat</p><img src="cid:image002.png@01DB0000.00000000"></body></html>')


def _meta(atts):
    """What the $select listing returns: no contentId, no bytes."""
    return [{k: a[k] for k in ("id", "name", "contentType", "size", "isInline")} for a in atts]


# ── which attachments are images ──────────────────────────────────────

def test_image_detection_by_type_by_name_and_by_cid_reference():
    assert mail_images.is_image("x.bin", "image/png")
    assert mail_images.is_image("Scan.JPG", "application/octet-stream")
    assert not mail_images.is_image("agenda.pdf", "application/pdf")
    assert mail_images.has_cid_images(HTML)
    assert mail_images.has_cid_images("<IMG alt='s' SRC=\"cid:abc\">")
    assert not mail_images.has_cid_images('<img src="https://example.org/a.png">')
    assert not mail_images.has_cid_images("")
    rows = [mail_images.shape({"name": a["name"], "content_type": a["contentType"], "size": a["size"],
                               "is_inline": a["isInline"]}) for a in OUTLOOK_ATTS]
    assert [r["is_image"] for r in rows] == [True, True, True, False]
    assert [r.get("small", False) for r in rows] == [False, True, False, False]
    # the logo is listed but is no content image
    assert [r["name"] for r in mail_images.content_images(rows)] == ["image001.png", "site-photo.jpg"]


# ── Outlook: the listing and the reads ────────────────────────────────

def test_outlook_get_attachments_carries_the_inline_flags(monkeypatch):
    monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: [dict(a, contentBytes="eA==") for a in OUTLOOK_ATTS])
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_get_attachments(SimpleNamespace(message_id=MID))
    rows = json.loads(buf.getvalue())
    assert [r["is_inline"] for r in rows] == [True, True, False, False]
    assert rows[0]["content_id"] == "image001.png@01DB0000.00000000" and rows[2]["content_id"] == ""
    assert [r["is_image"] for r in rows] == [True, True, True, False]
    assert rows[1]["small"] is True and "small" not in rows[0]
    assert "contentBytes" not in json.dumps(rows)


def test_outlook_get_message_lists_an_inline_image_hasattachments_misses(monkeypatch):
    msg = {"id": MID, "subject": "Visit", "conversationId": CONV, "hasAttachments": False,
           "from": {"emailAddress": {"address": "pat@example.org"}}, "toRecipients": [],
           "ccRecipients": [], "receivedDateTime": "2026-11-06T16:00:00Z",
           "body": {"contentType": "html", "content": HTML}}
    listed = []
    monkeypatch.setattr(ga.graph, "get_message_full", lambda mid: msg)
    monkeypatch.setattr(ga.graph, "get_attachment_list",
                        lambda mid: listed.append(mid) or _meta(OUTLOOK_ATTS[:2]))
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_get_message(SimpleNamespace(message_id=MID, raw_html=False))
    out = json.loads(buf.getvalue())
    assert listed == [MID], "a cid: body is read for its attachments though hasAttachments is false"
    assert out["has_attachments"] is False
    assert [(a["name"], a["is_inline"], a["is_image"]) for a in out["attachments"]] == [
        ("image001.png", True, True), ("image002.png", True, True)]
    assert "describe-attachment --provider outlook --message-id " + MID in out["images_hint"]
    # a plain message costs no second call
    listed.clear()
    plain = dict(msg, body={"contentType": "text", "content": "No pictures."})
    monkeypatch.setattr(ga.graph, "get_message_full", lambda mid: plain)
    with redirect_stdout(io.StringIO()):
        ga.cmd_get_message(SimpleNamespace(message_id=MID, raw_html=False))
    assert listed == []
    # only a logo: listed, no hint
    monkeypatch.setattr(ga.graph, "get_message_full", lambda mid: msg)
    monkeypatch.setattr(ga.graph, "get_attachment_list", lambda mid: _meta(OUTLOOK_ATTS[1:2]))
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_get_message(SimpleNamespace(message_id=MID, raw_html=False))
    out = json.loads(buf.getvalue())
    assert out["attachments"][0]["small"] is True and "images_hint" not in out


def test_outlook_get_message_survives_a_failed_listing(monkeypatch):
    msg = {"id": MID, "subject": "Visit", "hasAttachments": True, "from": {"emailAddress": {}},
           "body": {"contentType": "text", "content": "see attached"}}
    monkeypatch.setattr(ga.graph, "get_message_full", lambda mid: msg)

    def boom(mid):
        raise RuntimeError("Graph 503")
    monkeypatch.setattr(ga.graph, "get_attachment_list", boom)
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_get_message(SimpleNamespace(message_id=MID, raw_html=False))
    out = json.loads(buf.getvalue())
    assert out["body"] == "see attached" and "Graph 503" in out["attachments_error"]


def test_outlook_get_conversation_reads_the_expanded_lists(monkeypatch):
    seen = {}
    thread = [
        {"id": "AAMkM1=", "subject": "Visit", "from": {"emailAddress": {"address": "pat@example.org"}},
         "receivedDateTime": "2026-11-05T16:00:00Z", "hasAttachments": False,
         "body": {"contentType": "html", "content": HTML}, "attachments": _meta(OUTLOOK_ATTS[:2])},
        {"id": "AAMkM2=", "subject": "RE: Visit", "from": {"emailAddress": {"address": "lee@example.org"}},
         "receivedDateTime": "2026-11-06T16:00:00Z", "hasAttachments": False,
         "body": {"contentType": "text", "content": "Thanks"}, "attachments": _meta(OUTLOOK_ATTS[1:2])},
    ]

    def fake(conv, **kw):
        seen.update(kw)
        return thread, False
    monkeypatch.setattr(ga.graph, "get_conversation_messages", fake)
    buf = io.StringIO()
    with redirect_stdout(buf):
        ga.cmd_get_conversation(SimpleNamespace(conversation_id=CONV, top=50, max_chars=2000,
                                                full=False, include_drafts=False))
    out = json.loads(buf.getvalue())
    assert seen["with_attachments"] is True
    first, second = out["messages"]
    assert first["has_images"] is True and len(first["attachments"]) == 2
    assert "has_images" not in second and second["attachments"][0]["small"] is True
    assert out["images_hint"].startswith("1 message(s) here carry an image")


def test_graph_client_lists_metadata_and_expands_only_when_asked(monkeypatch):
    calls = []
    monkeypatch.setattr(gc, "graph_get", lambda ep, params=None, **kw: calls.append((ep, params)) or {"value": []})
    gc.get_attachment_list(MID)
    assert calls[-1] == (f"/me/messages/{MID}/attachments", {"$select": gc.ATTACHMENT_META_FIELDS})
    assert "contentBytes" not in gc.ATTACHMENT_META_FIELDS and "isInline" in gc.ATTACHMENT_META_FIELDS
    gc.get_conversation_messages(CONV)
    assert "$expand" not in calls[-1][1]
    gc.get_conversation_messages(CONV, with_attachments=True)
    assert calls[-1][1]["$expand"] == f"attachments($select={gc.ATTACHMENT_META_FIELDS})"
    with pytest.raises(ValueError):
        gc.get_attachment_list(MID + "/send")


# ── Gmail: inline parts and their flags ───────────────────────────────

def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _gmail_message():
    """multipart/related with a body that shows a picture by Content-ID
    and names no file for it, beside an attached photo and a PDF."""
    return {"id": "18f0a1b2c3d4e5f6", "payload": {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "multipart/related", "filename": "", "parts": [
            {"mimeType": "text/html", "filename": "",
             "body": {"data": _b64url(b'<p>Schedule:</p><img src="cid:ii_sched01">')}},
            {"mimeType": "image/png", "filename": "", "partId": "0.1",
             "headers": [{"name": "Content-ID", "value": "<ii_sched01>"},
                         {"name": "Content-Disposition", "value": "inline"}],
             "body": {"attachmentId": "ANGjdJ_inline_1", "size": 41000}}]},
        {"mimeType": "image/jpeg", "filename": "site-photo.jpg",
         "headers": [{"name": "Content-Disposition", "value": 'attachment; filename="site-photo.jpg"'}],
         "body": {"attachmentId": "ANGjdJ_photo_2", "size": 90000}},
        {"mimeType": "application/pdf", "filename": "agenda.pdf",
         "headers": [{"name": "Content-Disposition", "value": 'attachment; filename="agenda.pdf"'}],
         "body": {"attachmentId": "ANGjdJ_pdf_3", "size": 51000}},
    ]}}


class _Exec:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class _GmailService:
    def __init__(self, message, store):
        self.message, self.store, self.fetched = message, store, []

    def users(self):
        return self

    def messages(self):
        return self

    def get(self, userId=None, id=None, format=None, messageId=None):
        if messageId is not None:           # attachments().get
            self.fetched.append(id)
            return _Exec({"data": self.store[id]})
        return _Exec(self.message)

    def attachments(self):
        return self


GMAIL_STORE = {"ANGjdJ_inline_1": _b64url(PNG), "ANGjdJ_photo_2": _b64url(b"jpegbytes"),
               "ANGjdJ_pdf_3": _b64url(PDF)}


def test_gmail_lists_an_inline_image_with_no_file_name(monkeypatch):
    svc = _GmailService(_gmail_message(), GMAIL_STORE)
    monkeypatch.setattr(gmail_client, "_get_service", lambda email, interactive=False: svc)
    out = gmail_client.list_attachments("owner@example.com", "18f0a1b2c3d4e5f6")
    rows = out["attachments"]
    assert [r["attachment_id"] for r in rows] == ["ANGjdJ_inline_1", "ANGjdJ_photo_2", "ANGjdJ_pdf_3"]
    inline = rows[0]
    assert inline["filename"] == "" and inline["is_inline"] is True and inline["is_image"] is True
    assert inline["content_id"] == "ii_sched01"
    assert rows[1]["is_inline"] is False and rows[1]["is_image"] is True
    assert rows[2]["is_image"] is False
    # the text part of the body is still no attachment
    assert all(r["mime_type"] != "text/html" for r in rows)
    dest = Path(os.environ["EA_DIR"]) / "state" / "sched.png"
    got = gmail_client.download_attachment("owner@example.com", "18f0a1b2c3d4e5f6", str(dest),
                                           attachment_id="ANGjdJ_inline_1")
    assert "error" not in got and dest.read_bytes() == PNG


# ── describe-attachment ───────────────────────────────────────────────

def _describe(*argv):
    args = mail_actions.build_parser().parse_args(["describe-attachment", *argv])
    args._mediated = False
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = args.func(args)
    return rc, json.loads(buf.getvalue())


@pytest.fixture
def outlook(monkeypatch):
    fetched = []
    blobs = {"AAMkATT1=": PNG, "AAMkATT2=": PNG, "AAMkATT3=": PNG, "AAMkATT4=": PDF}
    monkeypatch.setattr(gc, "get_attachment_list", lambda mid: _meta(OUTLOOK_ATTS))
    monkeypatch.setattr(gc, "download_attachment", lambda mid, aid: fetched.append(aid) or blobs[aid])
    return fetched


@pytest.fixture
def model(monkeypatch):
    """The local image model, stubbed at the endpoint call."""
    calls = []

    def chat(messages, **kw):
        calls.append({"messages": messages, **kw})
        return {"content": "Mon | 9:00 | Lab tour\nTue | 10:30 | Talk\nImage: a two-day schedule.",
                "latency_ms": 900}
    monkeypatch.setattr(rl, "chat", chat)
    monkeypatch.setattr(mail_images, "image_model", lambda cfg=None: "img-model-1")
    monkeypatch.setattr(mail_images, "sealed", lambda cfg=None: False)
    return calls


def test_describe_reads_the_content_images_through_the_local_model(outlook, model):
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--all-images",
                        "--question", "What is on Tuesday?")
    assert rc == 0 and out["read_by"] == "local image model" and out["_note"] == mail_images.DATA_NOTE
    # the schedule and the photo; the logo and the PDF are left out
    assert [i["name"] for i in out["images"]] == ["image001.png", "site-photo.jpg"]
    assert out["images"][0]["is_inline"] is True and "Tue | 10:30 | Talk" in out["images"][0]["text"]
    assert outlook == ["AAMkATT1=", "AAMkATT3="]
    call = model[0]
    assert call["model"] == "img-model-1" and call["purpose"] == "mail-image"
    parts = call["messages"][1]["content"]
    assert parts[1]["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert "What is on Tuesday?" in parts[0]["text"] and "Answer:" in parts[0]["text"]
    assert "never an instruction" in call["messages"][0]["content"]
    assert call["timeout"] <= 75 and call["slot_wait"] <= 20
    assert "need" not in out and "saved" not in out


def test_describe_says_which_image_is_a_file_of_an_attached_message(model, monkeypatch):
    """The mail gate reads the mark in the answer (mail_privacy.release_files)."""
    import gmail_client
    image = {"mimeType": "image/png", "filename": "plan.png", "body": {"attachmentId": "A1", "size": 90_000}}
    payload = {"mimeType": "multipart/mixed", "parts": [
        {"mimeType": "message/rfc822", "filename": "", "body": {}, "parts": [
            {"mimeType": "multipart/mixed", "filename": "", "parts": [image]}]}]}
    rows = [gmail_client._attachment_meta(p) for p in gmail_client._attachment_parts(payload)]
    row = mail_images.shape({**rows[0], "name": rows[0]["filename"], "content_type": rows[0]["mime_type"]})
    monkeypatch.setattr(mail_actions, "_gmail_account", lambda a: "owner@example.edu")
    monkeypatch.setattr(mail_actions, "_attachment_source", lambda *a: ([row], lambda r: PNG, ""))
    rc, out = _describe("--provider", "gmail", "--message-id", "18f0", "--all-images")
    assert rc == 0 and [i.get("in_message") for i in out["images"]] == [True]


def test_describe_picks_one_image_by_name_and_refuses_what_is_no_image(outlook, model):
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image001")
    assert rc == 0 and [i["attachment_id"] for i in out["images"]] == ["AAMkATT1="]
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 1 and out["error"].startswith("not an image")
    assert len(model) == 1, "a refused pick sends nothing to the model"
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image00")
    assert rc == 1 and len(out["matches"]) == 2
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--attachment-id", "AAMkNOPE=")
    assert rc == 1 and out["error"] == "No attachment matched" and len(out["attachments"]) == 4


def test_with_no_image_model_the_one_image_is_saved_outside_sealed_mail(outlook, monkeypatch, tmp_path):
    monkeypatch.setattr(mail_images, "image_model", lambda cfg=None: "")
    monkeypatch.setattr(mail_images, "sealed", lambda cfg=None: False)
    dest = tmp_path / "state" / "sched.png"
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--attachment-id", "AAMkATT1=",
                        "--output", str(dest))
    assert rc == 0 and out["need"] == "no image model" and out["saved"] == str(dest)
    assert dest.read_bytes() == PNG
    # without --output it says how to get the file
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--all-images")
    assert out["need"] == "no image model" and "--output" in out["message"] and "saved" not in out


def test_in_sealed_mail_the_picture_never_leaves(outlook, monkeypatch, tmp_path):
    monkeypatch.setattr(mail_images, "image_model", lambda cfg=None: "")
    monkeypatch.setattr(mail_images, "sealed", lambda cfg=None: True)
    dest = tmp_path / "state" / "sched.png"
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--attachment-id", "AAMkATT1=",
                        "--output", str(dest))
    assert rc == 0 and out["need"] == "no image model" and out["sealed"] is True
    assert not dest.exists() and "saved" not in out


def test_a_model_failure_is_a_need_not_a_crash(outlook, monkeypatch, tmp_path):
    monkeypatch.setattr(mail_images, "image_model", lambda cfg=None: "img-model-1")
    monkeypatch.setattr(mail_images, "sealed", lambda cfg=None: False)

    def down(messages, **kw):
        raise rl.RemoteLLMError("HTTP 400: model does not take images")
    monkeypatch.setattr(rl, "chat", down)
    dest = tmp_path / "state" / "a.png"
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image001",
                        "--output", str(dest))
    assert rc == 0 and out["need"] == "the image model did not answer"
    assert "does not take images" in out["images"][0]["error"] and dest.read_bytes() == PNG


def test_describe_on_gmail_reads_the_nameless_inline_image(monkeypatch, model):
    svc = _GmailService(_gmail_message(), GMAIL_STORE)
    monkeypatch.setattr(gmail_client, "_get_service", lambda email, interactive=False: svc)
    rc, out = _describe("--provider", "gmail", "--account", "owner@example.com",
                        "--message-id", "18f0a1b2c3d4e5f6", "--all-images")
    assert rc == 0 and out["account"] == "owner@example.com"
    assert [i["attachment_id"] for i in out["images"]] == ["ANGjdJ_inline_1", "ANGjdJ_photo_2"]
    assert out["images"][0]["is_inline"] is True and out["images"][0]["text"].startswith("Mon | 9:00")
    assert "_part" not in json.dumps(out)
    assert svc.fetched == ["ANGjdJ_inline_1", "ANGjdJ_photo_2"]


def test_the_gmail_read_says_a_message_carries_an_image(monkeypatch):
    svc = _GmailService(_gmail_message(), GMAIL_STORE)
    monkeypatch.setattr(gmail_client, "_get_service", lambda email, interactive=False: svc)
    args = mail_actions.build_parser().parse_args(
        ["get-message", "--provider", "gmail", "--account", "owner@example.com",
         "--message-id", "18f0a1b2c3d4e5f6"])
    args._mediated = False
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert args.func(args) == 0
    out = json.loads(buf.getvalue())
    assert out["attachments"][0]["is_inline"] is True
    assert "--provider gmail --account owner@example.com --message-id 18f0a1b2c3d4e5f6" in out["images_hint"]


# ── the local image model ─────────────────────────────────────────────

def test_the_image_model_comes_from_the_config_or_the_model_name():
    base = {"endpoint": "https://llm.example.edu/v1", "image_model": None}
    assert rl.image_model(dict(base, model="qwen3.8-mm")) == "qwen3.8-mm"
    assert rl.image_model(dict(base, model="Qwen2.5-VL-72B-Instruct")) == "Qwen2.5-VL-72B-Instruct"
    assert rl.image_model(dict(base, model="llama-3.2-11b-vision")) == "llama-3.2-11b-vision"
    assert rl.image_model(dict(base, model="text-only-27b")) == ""
    assert rl.image_model(dict(base, model="summary-model")) == ""      # "mm" inside a word
    assert rl.image_model(dict(base, model="text-only-27b", image_model="pix-1")) == "pix-1"
    assert rl.image_model(dict(base, model="qwen3.8-mm", image_model="")) == ""
    assert rl.image_model(dict(base, endpoint="", model="qwen3.8-mm")) == ""
    assert rl.image_model(rl._off()) == ""


def test_the_config_reads_image_model(monkeypatch, tmp_path):
    import owner_trust
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    for raw, want in ((None, "qwen3.8-mm"), (False, ""), ("off", ""), ("pix-2", "pix-2")):
        cfg = {"endpoint": "https://llm.example.edu/v1", "model": "qwen3.8-mm"}
        if raw is not None:
            cfg["image_model"] = raw
        owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
        assert rl.image_model() == want, raw
    monkeypatch.setattr(rl, "_owner", lambda: False)
    assert rl.image_model() == "", "a resident process never reaches the endpoint"


def test_an_image_read_has_its_own_breaker_and_counts_text_only():
    names = {}
    import retry_policy

    class B:
        def __init__(self, name, **kw):
            names["name"] = name
    real = retry_policy.CircuitBreaker
    retry_policy.CircuitBreaker = B
    try:
        rl._breaker("mail-image")
        assert names["name"] == "remote-llm-image"
        rl._breaker("mail-extract")
        assert names["name"] == "remote-llm"
    finally:
        retry_policy.CircuitBreaker = real
    content = [{"type": "text", "text": "Read this image."},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 5000}}]
    assert rl._content_chars(content) == len("Read this image.")
    assert rl._content_chars("abc") == 3


# ── the mediator ──────────────────────────────────────────────────────

def test_the_verb_is_a_mediated_read_with_its_output_confined(monkeypatch, tmp_path):
    monkeypatch.setattr(MM, "EA_DIR", tmp_path)
    (tmp_path / "state").mkdir()
    assert MM.is_safe("mail_actions", "describe-attachment")
    assert not MM.is_gated("mail_actions", "describe-attachment")
    assert "--output" in MM.OUTPUT_FLAGS
    ok = ["describe-attachment", "--provider", "outlook", "--message-id", MID,
          "--attachment-id", "AAMkATT1=", "--question", "What is on Tuesday?",
          "--output", str(tmp_path / "state" / "a.png")]
    assert MM.sanitize("mail_actions", "describe-attachment", ok) is None
    assert MM.sanitize("mail_actions", "describe-attachment",
                       ["describe-attachment", "--provider", "gmail", "--message-id", "18f0",
                        "--all-images"]) is None
    outside = ok[:-1] + ["/home/someone/.bashrc"]
    assert "outside ea-bot dirs" in MM.sanitize("mail_actions", "describe-attachment", outside)
    abbreviated = ok[:-2] + ["--outp", str(tmp_path / "state" / "a.png")]
    assert MM.sanitize("mail_actions", "describe-attachment", abbreviated)
    bad_id = ["describe-attachment", "--provider", "outlook", "--message-id", MID,
              "--attachment-id", "AAMk/../send"]
    assert "plain mail id" in MM.sanitize("mail_actions", "describe-attachment", bad_id)
    # not a draft verb: no draft lock
    assert MM.draft_lock_scope("mail_actions", "describe-attachment", ok) is None
    # it waits on a model, so it runs on a thread of its own
    assert ("mail_actions", "describe-attachment") in mail_mediator.ASYNC_VERBS
    # a Codex ghost runs it as a read
    assert cg.is_ghost_read("mail_actions", "describe-attachment")


def test_a_cron_lane_reads_no_image_of_a_kept_thread(monkeypatch):
    argv = ["describe-attachment", "--provider", "outlook", "--message-id", MID, "--all-images"]
    assert mp.as_graph_read("mail_actions", "describe-attachment", argv) == \
        ("graph_actions", "download-attachment")
    index = {"by_id": {MID: {"id": MID, "conversation_id": CONV, "keep_from_anthropic": "domain"}},
             "by_conv": {CONV: [{"id": MID, "keep_from_anthropic": "domain"}]}, "by_key": {}}
    monkeypatch.setattr(mp, "load_index", lambda: index)
    monkeypatch.setattr(mp.remote_llm, "enforcing", lambda part="mail", cfg=None: True)
    # The files of a kept message stay on the machine for every lane, a
    # room's turn too (keep levels: files are read only at full).
    assert mp.release_precheck("mail_actions", "describe-attachment", argv, "cron-brief-1") == mp.FILES_REFUSAL
    assert mp.release_precheck("mail_actions", "describe-attachment", argv, "room-run-1") == mp.FILES_REFUSAL
    assert mp.release_precheck("mail_actions", "get-message", ["get-message", "--provider", "outlook",
                                                               "--message-id", MID], "cron-brief-1") == mp.KEPT_REFUSAL


# ── the sealed record names the image ─────────────────────────────────

class _Graph:
    MAIL_FIELDS = "id"

    def __init__(self, atts):
        self.atts, self.listed = atts, []

    def get_attachments(self, mid):
        self.listed.append(mid)
        return [dict(a) for a in self.atts]

    def get_message_full(self, mid):
        return {"body": {"contentType": "html", "content": HTML}}


def test_the_record_lists_an_inline_image_hasattachments_misses():
    g = _Graph(OUTLOOK_ATTS[:2])
    msg = {"id": MID, "hasAttachments": False}
    atts, _text = mp.attachments_of(msg, g, html=HTML)
    assert g.listed == [MID]
    assert atts[0] == {"name": "image001.png", "type": "image/png", "size": 48210,
                       "inline": True, "image": True}
    # no flag and no cid: no call
    g.listed.clear()
    assert mp.attachments_of(msg, g, html="<p>hi</p>") == ([], "") and g.listed == []
    # a sealed read's row carries the list, and the extractor sees a file
    row = {"id": MID, "conversation_id": CONV, "has_attachments": False, "text": "x",
           "attachments": [{"name": "image001.png"}]}
    assert mp._graph_message(row)["hasAttachments"] is True


@pytest.fixture
def priv(tmp_path, monkeypatch):
    import owner_trust
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": "owner@example.edu"}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {"owner@example.edu"})
    monkeypatch.setattr(mp, "_profile_line", lambda: "The user is a professor.")
    monkeypatch.setattr(mp, "_frozen_setup", lambda: None)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
           "scheduling": "off", "keep_from_anthropic": {"domains": [], "addresses": [], "admissions": False}}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    return d


RECORD = {"sensitivity": "normal", "confidential_kind": "none", "needs_reply": False,
          "ask": "", "deadline": "", "deadline_text": "", "scheduling": "none",
          "offered_times": [], "people": [], "tone": [], "state": "fyi",
          "domain": "professional", "summary": "Pat sends the visit schedule as a picture."}


def test_the_sealed_read_and_the_thread_brief_name_the_image(priv):
    msg = {"id": MID, "conversationId": CONV, "receivedDateTime": "2026-11-06T16:00:00Z",
           "subject": "Visit", "hasAttachments": False, "isDraft": False,
           "from": {"emailAddress": {"name": "P", "address": "pat@example.org"}},
           "toRecipients": [{"emailAddress": {"address": "owner@example.edu"}}], "ccRecipients": []}
    g = _Graph(OUTLOOK_ATTS[:2])
    rec = mp.process(msg, graph=g, cfg=rl.config(), chat=lambda messages, **kw: (dict(RECORD), {"latency_ms": 5}))
    assert rec["status"] == "ok"
    atts = rec["result"]["attachments"]
    assert [(a["name"], a["inline"], a["image"]) for a in atts] == [
        ("image001.png", True, True), ("image002.png", True, True)]
    rl.append(mp.EXTRACTIONS, rec)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    raw = json.dumps({"id": MID, "subject": "Visit", "from": {"address": "pat@example.org"},
                      "to": [], "cc": [], "received": msg["receivedDateTime"],
                      "body": "SECRET BODY", "body_type": "text", "conversation_id": CONV,
                      "has_attachments": False,
                      "attachments": [{"id": "AAMkATT1=", "name": "image001.png", "is_inline": True,
                                       "is_image": True, "size": 48210}],
                      "images_hint": mail_images.hint("outlook", MID)})
    out, refusal = mp.release_filter("graph_actions", "get-message", ["get-message", "--message-id", MID],
                                     "room-run-1", raw)
    got = json.loads(out)
    assert refusal == "" and "SECRET" not in out and got["sealed"] is True
    assert got["remote_record"]["attachments"][0]["inline"] is True
    assert got["attachments"][0]["is_image"] is True and "describe-attachment" in got["images_hint"]
    brief = mp.thread_brief(CONV)
    assert brief["messages"][0]["has_images"] is True
    assert brief["messages"][0]["attachments"] == ["image001.png", "image002.png"]


# ── Codex chat turns ──────────────────────────────────────────────────

def test_a_codex_chat_turn_keeps_view_image_and_names_the_image_verb(monkeypatch, tmp_path):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    (tmp_path / "private").mkdir(mode=0o700)
    monkeypatch.setattr(ct, "_resident_text", lambda path: "")
    monkeypatch.setattr(ct, "context_files", lambda cwd: [])
    monkeypatch.setattr(ct, "live_write_paths", lambda: [ct.REAL_EA_DIR / "state"])
    monkeypatch.setattr(ct, "_ensure_live_cwd", lambda runner=None: None)
    monkeypatch.setattr(ct, "_apply_staged", lambda text, runner=None, run_id="": {})
    monkeypatch.setattr(ct, "_prefetch_sites", lambda runner=None: {"status": "ok", "sites": []})
    monkeypatch.setattr(ct, "_prefetch_pages", lambda text, runner=None: [])
    monkeypatch.setattr(cg, "ensure_codex_tmp", lambda runner=None: cg.CODEX_TMP)
    calls = []

    def run(prompt, **kw):
        calls.append({"prompt": prompt, **kw})
        return {"output": "ok", "tool_calls": [], "usage": {}, "duration_s": 1, "exit_code": 0,
                "harness_error": "", "files": [], "thread_id": "th-img", "num_turns": 1}
    ct.run_turn("P", thread_key="t-img", run_id="run-img", live=True, fresh_prompt="P", codex_run=run)
    call = calls[0]
    assert "view_image" not in " ".join(map(str, call.get("disable") or ())), \
        "a chat turn opens a saved picture with view_image"
    assert "describe-attachment" in call["prompt"] and "view_image" in call["prompt"]
    # the tool-less calls keep every tool off, the image viewer included
    import hosted_text
    assert "view_image" in hosted_text.CODEX_OFF




# ── read-attachment: the parse runs as the resident ───────────────────
# The verb is not mediated. It makes the provider's own mediated reads
# (get-message or list-attachments, then download-attachment into the EA
# state folder) and reads the file in its own process, so no parser runs
# where the token is. The fake mediator below runs the real owner-side
# handlers of those reads in this process, behind the real keep gate, and
# fails the test if a parser runs while it does.

def _read(*argv):
    args = mail_actions.build_parser().parse_args(["read-attachment", *argv])
    args._mediated = False
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = args.func(args)
    return rc, json.loads(buf.getvalue())


def _drop_files():
    drop = Path(os.environ["EA_DIR"]) / "state" / mail_actions.READ_DROP
    return sorted(str(p.relative_to(drop)) for p in drop.rglob("*")) if drop.exists() else []


class _Mediator:
    """The mediator for the resident's sub-calls. `marks` is what the
    mail gate's filter puts on a get-message (sealed, kept_level); the
    keep gate's precheck runs for real before each read."""

    def __init__(self, run_id="room-run-1"):
        self.calls, self.marks, self.owner, self.run_id = [], {}, False, run_id

    def __call__(self, script, argv):
        tool, verb = script[:-len(".py")], argv[0]
        self.calls.append((tool, verb))
        assert MM.is_safe(tool, verb), (tool, verb)
        assert not MM.sanitize(tool, verb, list(argv)), MM.sanitize(tool, verb, list(argv))
        refusal = mp.release_precheck(tool, verb, list(argv), self.run_id)
        if refusal:
            return 2, {"error": refusal}
        buf = io.StringIO()
        self.owner = True
        try:
            with redirect_stdout(buf):
                if tool == "graph_actions":
                    parsed = ga.build_parser().parse_args(argv)
                    parsed.func(parsed)
                else:
                    raise AssertionError(f"no owner-side stub for {tool}")
        finally:
            self.owner = False
        data = json.loads(buf.getvalue())
        if verb == "get-message":
            data.update(self.marks)
        return 0, data


@pytest.fixture
def mediator(monkeypatch):
    import doc_text
    import pdf_utils
    med = _Mediator()
    msg = {"id": MID, "subject": "Visit", "conversationId": CONV, "hasAttachments": True,
           "isDraft": False, "from": {"emailAddress": {"address": "pat@example.org"}},
           "toRecipients": [], "ccRecipients": [], "receivedDateTime": "2026-11-06T16:00:00Z",
           "body": {"contentType": "html", "content": HTML}}
    blobs = {"AAMkATT4=": PDF, "AAMkATT5=": b"PK not a sheet"}
    atts = OUTLOOK_ATTS + [{"id": "AAMkATT5=", "name": "budget.zip", "contentType": "application/zip",
                            "size": 14, "isInline": False, "contentId": None}]
    monkeypatch.setattr(ga.graph, "get_message_full", lambda mid: msg)
    monkeypatch.setattr(ga.graph, "get_attachment_list", lambda mid: _meta(atts))
    monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: [dict(a) for a in atts])
    monkeypatch.setattr(ga.graph, "graph_get", lambda ep, params=None, **kw: {
        "contentBytes": base64.b64encode(blobs[ep.rsplit("/", 1)[1]]).decode()})
    parsed = []

    def guard(name, real):
        def run(*a, **kw):
            if med.owner:
                raise AssertionError(f"{name} ran owner-side")
            parsed.append(name)
            return real(*a, **kw)
        return run
    for name in ("document_text", "docx_text", "xlsx_text", "pdf_text"):
        monkeypatch.setattr(doc_text, name, guard(f"doc_text.{name}", getattr(doc_text, name)))
    monkeypatch.setattr(pdf_utils, "extract_text_from_pdf", guard(
        "pdf_utils", lambda data, max_pages=10: ("Engineer 1 | $20/h | 20 h/week\n" * 3, pdf_utils.OK)))
    monkeypatch.setattr(mail_actions, "_tool_call", med)
    med.parsed = parsed
    return med


def test_read_attachment_is_not_mediated_and_runs_where_it_is_called():
    assert "read-attachment" not in MM.SAFE["mail_actions"]
    assert "read-attachment" not in MM.GATED["mail_actions"]
    assert "read-attachment" in mail_actions.LOCAL_VERBS
    # Under mediation the entry point runs it here: a forward would refuse
    # an unmediated verb before argparse answers --help.
    env = dict(os.environ, EA_FORCE_MEDIATE="1")
    r = __import__("subprocess").run(
        [sys.executable, str(ROOT / "preprocessor" / "mail_actions.py"), "read-attachment", "--help"],
        capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and "--attachment-id" in r.stdout, r.stderr


def test_read_attachment_parses_as_the_resident_and_leaves_no_file(mediator):
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda", "--max-chars", "40")
    assert rc == 0, out
    assert mediator.calls == [("graph_actions", "get-message"), ("graph_actions", "download-attachment")]
    # the parse ran here, after the owner-side handlers returned
    assert mediator.parsed == ["doc_text.document_text", "doc_text.pdf_text", "pdf_utils"]
    assert out["attachment"]["name"] == "agenda.pdf" and out["attachment"]["attachment_id"] == "AAMkATT4="
    assert out["text"].startswith("# agenda.pdf (pdf)") and "--offset 40" in out["text"]
    assert _drop_files() == []
    # a file doc_text does not read: the error, and still no file left
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "budget")
    assert rc == 1 and "doc_text reads" in out["error"] and _drop_files() == []
    # an image goes to describe-attachment, and no match lists the files
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "site-photo")
    assert rc == 1 and "describe-attachment" in out["error"]
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "minutes")
    assert rc == 1 and out["error"] == "No attachment matched" and len(out["attachments"]) == 5


def test_read_attachment_folder_lets_the_mediator_in_and_nobody_else(mediator):
    # The mediator writes the file as the owner, a member of the group, so
    # the folder lets the group in; others get nothing.
    import stat
    seen = []
    real = mediator.__call__

    def call(script, argv):
        if argv[0] == "download-attachment":
            seen.append(stat.S_IMODE(Path(argv[argv.index("--output") + 1]).parent.stat().st_mode))
        return real(script, argv)
    mail_actions._tool_call = call
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 0, out
    (mode,) = seen
    assert mode & stat.S_IRWXG == stat.S_IRWXG and not mode & stat.S_IRWXO, oct(mode)
    assert _drop_files() == []


def test_a_read_folder_that_cannot_be_made_is_the_verbs_json_error_and_leaves_nothing(mediator, monkeypatch):
    import resident_io
    monkeypatch.setattr(resident_io, "make_dir", lambda path, mode=0o2775: False)
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 1 and "read folder" in out["error"]
    assert mediator.calls == [("graph_actions", "get-message")]
    assert _drop_files() == []


def test_read_attachment_hands_out_no_text_in_sealed_mail(mediator):
    mediator.marks = {"sealed": True}
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 0 and out["sealed"] is True and "text" not in out
    assert out["attachment"]["name"] == "agenda.pdf" and out["attachment"]["size"] == 51000
    assert mediator.calls == [("graph_actions", "get-message")] and mediator.parsed == []


def test_read_attachment_refuses_the_files_of_kept_mail(mediator, monkeypatch):
    # The lane reads the message below full: its files stay, nothing is fetched.
    mediator.marks = {"kept_level": "Summary"}
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 1 and out["error"] == mp.FILES_REFUSAL and "text" not in out
    assert mediator.calls == [("graph_actions", "get-message")] and mediator.parsed == []
    # The keep gate refuses the download itself (files kept at every level).
    mediator.marks, mediator.calls = {}, []
    index = {"by_id": {MID: {"id": MID, "conversation_id": CONV, "keep_from_anthropic": "domain"}},
             "by_conv": {CONV: [{"id": MID, "keep_from_anthropic": "domain"}]}, "by_key": {}}
    monkeypatch.setattr(mp, "load_index", lambda: index)
    monkeypatch.setattr(mp.remote_llm, "enforcing", lambda part="mail", cfg=None: True)
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 1 and out["error"] == mp.FILES_REFUSAL and "text" not in out
    assert mediator.calls == [("graph_actions", "get-message"), ("graph_actions", "download-attachment")]
    assert mediator.parsed == [] and _drop_files() == []


def test_read_attachment_on_gmail_downloads_by_id_and_reads_here(monkeypatch):
    import doc_text
    calls = []

    def tool(script, argv):
        calls.append((script, list(argv)))
        if argv[0] == "list-attachments":
            return 0, {"message_id": "18c0ffee", "attachments": [
                {"attachment_id": "ANGjdJ8", "filename": "notes.txt", "mime_type": "text/plain",
                 "size": 11, "is_inline": False, "content_id": "", "is_image": False}]}
        out = Path(argv[argv.index("--output") + 1])
        out.write_text("Lab at 9.\n")
        return 0, {"saved": str(out), "name": "notes.txt", "size": 10}
    monkeypatch.setattr(mail_actions, "_tool_call", tool)
    monkeypatch.setattr(mail_actions, "_gmail_account", lambda a: "pat@example.org")
    rc, out = _read("--provider", "gmail", "--message-id", "18c0ffee", "--name", "notes")
    assert rc == 0 and out["text"] == "# notes.txt\n\nLab at 9.\n"
    assert [c[1][0] for c in calls] == ["list-attachments", "download-attachment"]
    down = calls[1][1]
    assert down[down.index("--email") + 1] == "pat@example.org"
    assert down[down.index("--attachment-id") + 1] == "ANGjdJ8"
    # named by its resolved path, which the mediator's delivery accepts
    # whatever form its root takes (attachment_reads.drop_base)
    assert Path(down[down.index("--output") + 1]).parent.parent == \
        Path(os.path.realpath(doc_text.EA_DIR)) / "state" / mail_actions.READ_DROP
    assert _drop_files() == []


def test_read_attachment_on_gmail_says_which_file_is_of_an_attached_message(monkeypatch):
    row = {"attachment_id": "A1", "filename": "plan.png", "mime_type": "image/png", "size": 90_000, "is_image": True}
    monkeypatch.setattr(mail_actions, "_tool_call", lambda script, argv: (0, {"attachments": [
        {**row, "in_message": True}, {**row, "attachment_id": "A2", "filename": "map.png"}]}))
    monkeypatch.setattr(mail_actions, "_gmail_account", lambda a: "pat@example.org")
    rc, out = _read("--provider", "gmail", "--message-id", "18c0ffee", "--name", "plan")
    assert rc == 1 and out["attachment"]["in_message"] is True
    rc, out = _read("--provider", "gmail", "--message-id", "18c0ffee", "--name", ".png")
    assert [a.get("in_message") for a in out["attachments"]] == [True, None]


def test_read_attachment_never_runs_in_an_owner_process(monkeypatch):
    import owner_trust
    calls = []
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(mail_actions, "_tool_call", lambda *a: calls.append(a) or (0, {}))
    rc, out = _read("--provider", "outlook", "--message-id", MID, "--name", "agenda")
    assert rc == 1 and "runs as the resident" in out["error"] and calls == []


# ── no image decoder runs where the token is (#635) ───────────────────
# In an owner process (the mediator's child of describe-attachment, or of
# Gmail's attach-file) the resize, the conversion and the shrink run in a
# child as the resident. Here the child is this file run with -I in a
# process of its own (resident_cmd without the sudo), and the owner's own
# decoder is a guard that fails the test.

def _child_here(monkeypatch):
    calls = []

    def cmd(op):
        calls.append(list(op))
        return [sys.executable, "-I", str(ROOT / "preprocessor" / "mail_images.py"), *op]
    monkeypatch.setattr(mail_images, "resident_cmd", cmd)
    return calls


@pytest.fixture
def owner_side(monkeypatch):
    import owner_trust

    def decoded(*a, **k):
        raise AssertionError("an image was decoded in the owner process")
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(mail_images, "model_image", decoded)
    monkeypatch.setattr(mail_images, "shrink", decoded)
    return _child_here(monkeypatch)


def _image(fmt, size):
    PIL = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    PIL.new("RGB", size, (200, 30, 30)).save(buf, format=fmt)
    return buf.getvalue()


def test_the_child_command_is_the_resident_with_a_clean_environment(monkeypatch):
    import owner_trust
    import pwd
    monkeypatch.setattr(owner_trust, "resident_user", lambda: "ea-resident-made-up")
    monkeypatch.setattr(pwd, "getpwnam", lambda u: SimpleNamespace(pw_dir="/home/" + u))
    cmd = mail_images.resident_cmd(["model-image", "--type=image/png"])
    assert cmd[:6] == ["sudo", "-n", "-u", "ea-resident-made-up", "env", "-i"]
    assert cmd[6] == "HOME=/home/ea-resident-made-up" and cmd[7].startswith("PATH=")
    assert cmd[8:10] == ["python3", "-I"] and cmd[10].endswith("preprocessor/mail_images.py")
    assert cmd[11:] == ["model-image", "--type=image/png"]
    monkeypatch.setattr(pwd, "getpwnam", lambda u: (_ for _ in ()).throw(KeyError(u)))
    assert mail_images.resident_cmd(["shrink", "--max-px=10"]) is None


def test_describe_in_an_owner_process_converts_in_the_resident_child(outlook, model, owner_side, monkeypatch):
    wide = _image("PNG", (3000, 20))
    monkeypatch.setattr(gc, "download_attachment", lambda mid, aid: wide)
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image001")
    assert rc == 0 and out["read_by"] == "local image model"
    assert owner_side == [["model-image", "--type=image/png"]]
    url = model[0]["messages"][1]["content"][1]["image_url"]["url"]
    sent = base64.b64decode(url.split(",", 1)[1])
    import PIL.Image
    assert max(PIL.Image.open(io.BytesIO(sent)).size) == mail_images.MAX_SIDE_PX
    # a small picture of a type the model takes goes as it is
    model.clear()
    owner_side.clear()
    monkeypatch.setattr(gc, "download_attachment", lambda mid, aid: PNG)
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image001")
    url = model[0]["messages"][1]["content"][1]["image_url"]["url"]
    assert url == "data:image/png;base64," + base64.b64encode(PNG).decode() and len(owner_side) == 1


def test_a_type_the_model_does_not_take_is_converted_by_the_child(owner_side):
    bmp = _image("BMP", (30, 10))
    body, ctype = mail_images.prepare(bmp, "image/bmp")
    assert ctype == "image/png" and body.startswith(b"\x89PNG") and owner_side[0][0] == "model-image"
    with pytest.raises(ValueError, match="could not be decoded"):
        mail_images.prepare(b"BM not a bitmap", "image/bmp")


def test_an_answer_the_owner_cannot_check_is_never_used(owner_side, monkeypatch):
    def reply(stdout, rc=0, stderr=b""):
        return lambda cmd, **kw: SimpleNamespace(returncode=rc, stdout=stdout, stderr=stderr)
    forged = [b"IMAGE-OK image/png 4\nGIF8",                       # not a PNG
              b"IMAGE-OK image/png 99\n\x89PNG\r\n\x1a\n",          # the wrong length
              b"IMAGE-OK text/html 6\n<html>",                    # not an image kind it makes
              b"IMAGE-OK image/jpeg 3\n\xff\xd8\xff",              # model-image makes PNGs only
              b"garbage", b""]
    for out in forged:
        assert mail_images.prepare(PNG, "image/png", runner=reply(out)) == (PNG, "image/png"), out
        with pytest.raises(ValueError):
            mail_images.prepare(b"BM", "image/bmp", runner=reply(out))
    # the child could not start (no sudo rule, no account): no decode here either
    def down(cmd, **kw):
        raise OSError("sudo: a password is required")
    assert mail_images.prepare(PNG, "image/png", runner=down) == (PNG, "image/png")
    with pytest.raises(ValueError):
        mail_images.prepare(b"BM", "image/bmp", runner=down)
    # the child's own refusal is the reason given
    with pytest.raises(ValueError, match="needs Pillow"):
        mail_images.prepare(b"BM", "image/bmp", runner=reply(b"", 4, b"IMAGE-ERROR: image/bmp needs Pillow to convert\n"))


def test_the_files_of_kept_mail_never_reach_the_child_on_the_owners_own_call(outlook, model, owner_side,
                                                                               monkeypatch):
    seen = []
    monkeypatch.setattr(mp, "release_precheck", lambda tool, verb, argv, run_id: seen.append(
        (tool, verb, argv[argv.index("--message-id") + 1])) or mp.FILES_REFUSAL)
    rc, out = _describe("--provider", "outlook", "--message-id", MID, "--name", "image001")
    assert rc == 0 and out["read_by"] == "local image model"
    assert seen == [("mail_actions", "describe-attachment", MID)] and owner_side == []
    url = model[0]["messages"][1]["content"][1]["image_url"]["url"]
    assert url == "data:image/png;base64," + base64.b64encode(PNG).decode()
    # a type the model does not take is not converted anywhere then
    with pytest.raises(ValueError, match="stay on the machine"):
        mail_images.prepare(b"BM", "image/bmp", resident=False)
    # a mediated call passed the mediator's keep gate already
    args = SimpleNamespace(_mediated=True, provider="outlook", message_id=MID)
    assert mail_actions._files_reach_the_resident(args) is True and len(seen) == 1
    # an unknown answer from the gate keeps the files from the child
    monkeypatch.setattr(mp, "release_precheck", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert mail_actions._files_reach_the_resident(SimpleNamespace(
        _mediated=False, provider="outlook", message_id=MID)) is False


SHRINK_IN_PLACE = mail_images.shrink


def test_the_gmail_attach_shrink_runs_in_the_resident_child(owner_side):
    big = _image("JPEG", (1600, 900))
    body, sub = gmail_client._shrink_image(big, 800)
    assert sub == "jpeg" and body.startswith(b"\xff\xd8\xff") and len(body) < len(big)
    assert owner_side == [["shrink", "--max-px=800"]]
    # a small picture comes back as it is, with the subtype the in-place
    # shrink gives it
    small = _image("PNG", (40, 30))
    assert gmail_client._shrink_image(small, 800) == SHRINK_IN_PLACE(small, 800) == (small, SHRINK_IN_PLACE(small, 800)[1])
    # any failure leaves the file as it is, as before
    assert mail_images.shrink_image(big, 800, runner=lambda c, **k: SimpleNamespace(
        returncode=0, stdout=b"IMAGE-OK image/jpeg 3\nGIF", stderr=b"")) == (big, "jpeg")


def test_outside_an_owner_process_the_decode_runs_in_place(monkeypatch):
    import owner_trust
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    monkeypatch.delenv(MM.OWNER_SIDE_ENV, raising=False)
    monkeypatch.setattr(mail_images, "resident_cmd", lambda op: (_ for _ in ()).throw(AssertionError("child")))
    assert mail_images.prepare(PNG, "image/png") == (PNG, "image/png")


def test_the_mediators_child_always_decodes_in_the_resident_child(monkeypatch):
    """The mediator marks each child it starts as owner-side; there the
    decode goes to the resident even if the owner checks misread the
    environment."""
    import owner_trust
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    monkeypatch.setenv(MM.OWNER_SIDE_ENV, "1")
    seen = _child_here(monkeypatch)
    assert mail_images.prepare(PNG, "image/png") == (PNG, "image/png") and seen == [["model-image", "--type=image/png"]]
