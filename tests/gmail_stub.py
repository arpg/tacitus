"""A made-up Gmail API for the tests: the subset of the googleapiclient
service gmail_backend calls (users().messages().list/get/modify,
attachments().get, threads().get, labels().list/get/create), answered from a
dict of raw messages, with every call recorded. `from_graph` turns a Graph
message dict of the tests into the raw Gmail message the same mail would
be. A modify or a create checks the sign-in's scopes (`scopes`): without
gmail.modify it answers 403 insufficientPermissions, as Gmail does."""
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


def from_graph(m: dict, labels=(), *, folder: str = "INBOX", headers=()) -> dict:
    """The raw Gmail message (format=full) for a Graph message dict, with
    `headers` ((name, value) pairs) added to the ones it implies. A body
    the Graph dict carries is the text part; else the preview."""
    extra = list(headers)
    headers = [{"name": "From", "value": _person(m["from"])},
               {"name": "To", "value": ", ".join(_person(r) for r in m.get("toRecipients") or [])},
               {"name": "Subject", "value": m.get("subject", "")},
               {"name": "Date", "value": format_datetime(
                   datetime.fromisoformat(m["sentDateTime"].replace("Z", "+00:00")))}]
    if m.get("ccRecipients"):
        headers.append({"name": "Cc", "value": ", ".join(_person(r) for r in m["ccRecipients"])})
    if m.get("importance") in ("high", "low"):
        headers.append({"name": "Importance", "value": m["importance"]})
    headers += [{"name": n, "value": v} for n, v in extra]
    label_ids = [folder] if folder else []
    if not m.get("isRead"):
        label_ids.append("UNREAD")
    if (m.get("flag") or {}).get("flagStatus") == "flagged":
        label_ids.append("STARRED")
    if m.get("isDraft"):
        label_ids.append("DRAFT")
    label_ids += list(labels)
    preview = m.get("bodyPreview", "")
    text = ((m.get("body") or {}).get("content")) or preview
    return {"id": m["id"], "threadId": m["conversationId"], "labelIds": label_ids,
            "snippet": html.escape(preview), "internalDate": _ms(m["receivedDateTime"]),
            "payload": {"mimeType": "text/plain", "headers": headers,
                        "body": {"size": len(text), "data": _b64(text)}}}


class _Req:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeGmail:
    """The service object. `messages` maps id -> raw message (format=full);
    `labels` is the labels.list answer; `fail` maps a call name
    ("messages.get", ...) to a list of errors raised in turn before it
    answers; `broken` maps a message id to the error each messages.get of it
    raises."""

    MODIFY = "https://www.googleapis.com/auth/gmail.modify"
    page = 500  # the most ids one messages.list gives

    def __init__(self, messages: dict | None = None, labels: list | None = None,
                 attachments: dict | None = None, scopes=None):
        self.messages_by_id = dict(messages or {})
        self.label_list = list(labels or [])
        self.attachment_data = dict(attachments or {})
        self.scopes = set(scopes if scopes is not None else [self.MODIFY])
        self.calls: list = []
        self.fail: dict = {}
        self.broken: dict = {}

    def _may_write(self):
        if self.MODIFY not in self.scopes:
            raise http_error(403, "insufficientPermissions")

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
    @staticmethod
    def _headers(m: dict) -> dict:
        return {h["name"].lower(): h["value"] for h in m["payload"]["headers"]}

    def _term(self, m: dict, tok: str) -> bool:
        """from:<addr>, list:<addr> or rfc822msgid:<id> on one message."""
        h = self._headers(m)
        if tok.startswith("from:"):
            return tok[5:].lower() in h.get("from", "").lower()
        if tok.startswith("list:"):
            addr = tok[5:].lower()
            dotted = addr.replace("@", ".", 1)
            return addr in h.get("list-post", "").lower() or dotted in h.get("list-id", "").lower()
        if tok.startswith("rfc822msgid:"):
            return tok[12:].lower() == h.get("message-id", "").strip("<>").lower()
        raise AssertionError(f"the stub does not read {tok!r}")

    def _match(self, m: dict, label_ids, q: str) -> bool:
        labels = set(m.get("labelIds") or [])
        if any(lb not in labels for lb in label_ids or []):
            return False
        q = q or ""
        if "(" in q:
            head, group = q.split("(", 1)
            group = group.rsplit(")", 1)[0]
            alts = [t.strip() for t in group.split(" OR ") if t.strip()]
            if not any(self._term(m, t) for t in alts):
                return False
            q = head
        for tok in q.split():
            if tok.startswith(("from:", "list:", "rfc822msgid:")):
                if not self._term(m, tok):
                    return False
                continue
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
        if "sizeEstimate" in m:
            out["sizeEstimate"] = m["sizeEstimate"]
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
            if not kw.get("includeSpamTrash") and not kw.get("labelIds") and "in:" not in kw.get("q", ""):
                hits = [m for m in hits if not {"SPAM", "TRASH"} & set(m.get("labelIds") or [])]
            hits.sort(key=lambda m: int(m["internalDate"]), reverse=True)
            size = min(int(kw.get("maxResults") or 100), self.svc.page)
            start = int(kw.get("pageToken") or 0)
            out = {"messages": [{"id": m["id"], "threadId": m["threadId"]} for m in hits[start:start + size]]}
            if len(hits) > start + size:
                out["nextPageToken"] = str(start + size)
            return out
        return self.svc._call("messages.list", kw, fn)

    def get(self, **kw):
        def fn():
            if kw["id"] in self.svc.broken:
                raise self.svc.broken[kw["id"]]
            m = self.svc.messages_by_id.get(kw["id"])
            if m is None:
                raise http_error(404, "notFound")
            return self.svc._shape(m, kw.get("format", "full"), kw.get("metadataHeaders"))
        return self.svc._call("messages.get", kw, fn)

    def attachments(self):
        return _Attachments(self.svc)

    def modify(self, **kw):
        def fn():
            self.svc._may_write()
            m = self.svc.messages_by_id.get(kw["id"])
            if m is None:
                raise http_error(404, "notFound")
            body = kw.get("body") or {}
            labels = [x for x in m.get("labelIds") or [] if x not in (body.get("removeLabelIds") or [])]
            labels += [x for x in body.get("addLabelIds") or [] if x not in labels]
            m["labelIds"] = labels
            return {"id": m["id"], "threadId": m["threadId"], "labelIds": list(labels)}
        return self.svc._call("messages.modify", kw, fn)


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

    def get(self, **kw):
        """One label with messagesTotal: how many messages carry it."""
        def fn():
            n = sum(1 for m in self.svc.messages_by_id.values() if kw["id"] in (m.get("labelIds") or []))
            return {"id": kw["id"], "messagesTotal": n}
        return self.svc._call("labels.get", kw, fn)

    def create(self, **kw):
        def fn():
            self.svc._may_write()
            name = kw["body"]["name"]
            if any(lb["name"].lower() == name.lower() for lb in self.svc.label_list):
                raise http_error(409, "duplicate")
            lb = {"id": f"Label_{len(self.svc.label_list) + 1}", "name": name, "type": "user"}
            self.svc.label_list.append(lb)
            return dict(lb)
        return self.svc._call("labels.create", kw, fn)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
