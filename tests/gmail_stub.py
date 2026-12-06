"""A made-up Gmail API for the tests: the subset of the googleapiclient
service gmail_backend calls (users().messages().list/get, attachments().get,
threads().get, labels().list), answered from a dict of raw messages, with
every call recorded. `from_graph` turns a Graph message dict of the tests
into the raw Gmail message the same mail would be."""
from __future__ import annotations

import base64
import html
import json
from datetime import datetime, timezone
from email.utils import format_datetime

import httplib2
from googleapiclient.errors import HttpError


def http_error(status: int, reason: str = "") -> HttpError:
    body = {"error": {"code": status, "message": reason or "error",
                      "errors": [{"reason": reason}] if reason else []}}
    return HttpError(httplib2.Response({"status": str(status)}), json.dumps(body).encode())


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


def _ms(iso: str) -> str:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return str(int(dt.timestamp() * 1000))


def _person(r: dict) -> str:
    ea = r.get("emailAddress") or {}
    name, addr = ea.get("name") or "", ea.get("address") or ""
    return f"{name} <{addr}>" if name and name != addr else addr


def from_graph(m: dict, labels=(), *, folder: str = "INBOX") -> dict:
    """The raw Gmail message (format=full) for a Graph message dict."""
    headers = [{"name": "From", "value": _person(m["from"])},
               {"name": "To", "value": ", ".join(_person(r) for r in m.get("toRecipients") or [])},
               {"name": "Subject", "value": m.get("subject", "")},
               {"name": "Date", "value": format_datetime(
                   datetime.fromisoformat(m["sentDateTime"].replace("Z", "+00:00")))}]
    if m.get("ccRecipients"):
        headers.append({"name": "Cc", "value": ", ".join(_person(r) for r in m["ccRecipients"])})
    if m.get("importance") in ("high", "low"):
        headers.append({"name": "Importance", "value": m["importance"]})
    label_ids = [folder] if folder else []
    if not m.get("isRead"):
        label_ids.append("UNREAD")
    if (m.get("flag") or {}).get("flagStatus") == "flagged":
        label_ids.append("STARRED")
    if m.get("isDraft"):
        label_ids.append("DRAFT")
    label_ids += list(labels)
    preview = m.get("bodyPreview", "")
    return {"id": m["id"], "threadId": m["conversationId"], "labelIds": label_ids,
            "snippet": html.escape(preview), "internalDate": _ms(m["receivedDateTime"]),
            "payload": {"mimeType": "text/plain", "headers": headers,
                        "body": {"size": len(preview), "data": _b64(preview)}}}


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeGmail:
    """The service object. `messages` maps id -> raw message (format=full);
    `labels` is the labels.list answer; `fail` maps a call name
    ("messages.get", ...) to a list of errors raised in turn before it
    answers."""

    def __init__(self, messages: dict | None = None, labels: list | None = None,
                 attachments: dict | None = None):
        self.messages_by_id = dict(messages or {})
        self.label_list = list(labels or [])
        self.attachment_data = dict(attachments or {})
        self.calls: list = []
        self.fail: dict = {}

    # the resource chain
    def users(self):
        return self

    def messages(self):
        return _Messages(self)

    def threads(self):
        return _Threads(self)

    def labels(self):
        return _Labels(self)

    def _call(self, name: str, kw: dict, fn):
        def run():
            self.calls.append({"call": name, **{k: v for k, v in kw.items() if k != "userId"}})
            errs = self.fail.get(name) or []
            if errs:
                raise errs.pop(0)
            return fn()
        return _Req(run)

    # answers
    def _match(self, m: dict, label_ids, q: str) -> bool:
        labels = set(m.get("labelIds") or [])
        if any(lb not in labels for lb in label_ids or []):
            return False
        for tok in (q or "").split():
            if tok.startswith("after:"):
                if int(m["internalDate"]) // 1000 <= int(tok[6:]):
                    return False
            elif tok == "is:unread":
                if "UNREAD" not in labels:
                    return False
            elif tok.startswith("-in:"):
                name = tok[4:].upper()
                name = {"CHATS": "CHAT", "DRAFTS": "DRAFT"}.get(name, name)
                if name in labels:
                    return False
            else:
                raise AssertionError(f"the stub does not read {tok!r}")
        return True

    def _shape(self, m: dict, fmt: str, headers=None) -> dict:
        if fmt == "full":
            return json.loads(json.dumps(m))
        out = {k: m[k] for k in ("id", "threadId", "labelIds", "snippet", "internalDate")}
        if fmt == "metadata":
            want = {h.lower() for h in headers or []}
            out["payload"] = {"headers": [h for h in m["payload"]["headers"]
                                          if not want or h["name"].lower() in want]}
        return out


class _Messages:
    def __init__(self, svc: FakeGmail):
        self.svc = svc

    def list(self, **kw):
        def fn():
            hits = [m for m in self.svc.messages_by_id.values()
                    if self.svc._match(m, kw.get("labelIds"), kw.get("q", ""))]
            hits.sort(key=lambda m: int(m["internalDate"]), reverse=True)
            return {"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in hits]}
        return self.svc._call("messages.list", kw, fn)

    def get(self, **kw):
        def fn():
            m = self.svc.messages_by_id.get(kw["id"])
            if m is None:
                raise http_error(404, "notFound")
            return self.svc._shape(m, kw.get("format", "full"), kw.get("metadataHeaders"))
        return self.svc._call("messages.get", kw, fn)

    def attachments(self):
        return _Attachments(self.svc)


class _Attachments:
    def __init__(self, svc: FakeGmail):
        self.svc = svc

    def get(self, **kw):
        def fn():
            data = self.svc.attachment_data.get((kw["messageId"], kw["id"]))
            if data is None:
                raise http_error(404, "notFound")
            return {"size": len(data), "data": base64.urlsafe_b64encode(data).decode()}
        return self.svc._call("attachments.get", kw, fn)


class _Threads:
    def __init__(self, svc: FakeGmail):
        self.svc = svc

    def get(self, **kw):
        def fn():
            msgs = [m for m in self.svc.messages_by_id.values() if m["threadId"] == kw["id"]]
            if not msgs:
                raise http_error(404, "notFound")
            msgs.sort(key=lambda m: int(m["internalDate"]))
            return {"id": kw["id"], "messages": [self.svc._shape(m, kw.get("format", "full"),
                                                                  kw.get("metadataHeaders"))
                                                  for m in msgs]}
        return self.svc._call("threads.get", kw, fn)


class _Labels:
    def __init__(self, svc: FakeGmail):
        self.svc = svc

    def list(self, **kw):
        return self.svc._call("labels.list", kw, lambda: {"labels": list(self.svc.label_list)})


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
