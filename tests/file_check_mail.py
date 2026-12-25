"""A made-up Outlook mailbox for the mail gate's check of a file read
(mail_privacy.file_decision): graph_client's two reads for it, over a list
of Graph-shaped messages, with every request counted."""


class CheckMail:
    MAIL_FIELDS = "id"

    def __init__(self, messages=(), *, fail=None, cut=False):
        self.messages, self.fail, self.cut, self.calls = list(messages), fail, cut, []

    def message_to_check(self, mid, *, lane=None, deadline=None):
        self.calls.append(("message", mid, lane))
        assert deadline is not None, "a check has a time limit"
        if self.fail:
            raise self.fail
        hit = next((m for m in self.messages if m["id"] == mid), None)
        if hit is None:
            raise RuntimeError("404 no such message")
        return dict(hit)

    def conversation_to_check(self, conv, *, lane=None, deadline=None):
        self.calls.append(("thread", conv, lane))
        assert deadline is not None, "a check has a time limit"
        if self.fail:
            raise self.fail
        return [dict(m) for m in self.messages if m.get("conversationId") == conv], self.cut


def install(monkeypatch, mp, messages=(), **kw) -> CheckMail:
    """The mailbox the gate (`mp`, the caller's mail_privacy) reads in this
    test, with nothing held from another one."""
    box = CheckMail(messages, **kw)
    monkeypatch.setattr(mp, "_FILE_THREADS", {})
    monkeypatch.setattr(mp, "_SEEN_CONVS", {})
    monkeypatch.setattr(mp, "_default_graph", lambda: box)
    return box
