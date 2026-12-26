"""Whether the user sent a message, from what his mailbox says
(own_mail.py), and what the keep rules do with the answer: the mail tick,
the engaged store, the read verbs, the thread briefs and the gate.
Made-up people and domains only; nothing reaches the network."""
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmail_backend  # noqa: E402
import mail_gate as mg  # noqa: E402
import mail_privacy as mp  # noqa: E402
import own_mail  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
from test_keep_levels import (APPLICANT, APPLY_BODY, APPLY_SUBJECT, COLLEAGUE, ME, NOW, _chat,  # noqa: E402,F401
                              _iso, _msg, env)

INBOX, SENT, ARCHIVE = "f-inbox", "f-sent", "f-archive"


class Mailbox:
    """A mail client over a list of messages, each in its folder. `down`
    makes the listing of Sent Items fail, `no_folder` its id."""
    MAIL_FIELDS = "id"

    def __init__(self, *msgs, down=False, no_folder=False, no_headers=False):
        self.msgs, self.down, self.no_folder, self.no_headers = list(msgs), down, no_folder, no_headers
        self.sent_reads = []

    def get_folder(self, name):
        assert name == "sentitems"
        if self.no_folder:
            raise RuntimeError("HTTP 503")
        return {"id": SENT}

    def graph_get_all(self, path, params=None):
        if "sentitems" not in path:
            return [dict(m) for m in self.msgs]
        self.sent_reads.append(params)
        if self.down or (self.no_headers and "internetMessageHeaders" in params["$select"]):
            raise RuntimeError("HTTP 503")
        since = params["$filter"].split()[-1]
        return [dict(m) for m in self.msgs if m["parentFolderId"] == SENT and m["sentDateTime"] >= since]

    def get_message_full(self, mid):
        return next(dict(m) for m in self.msgs if m["id"] == mid)

    def get_attachments(self, mid):
        return []

    def get_conversation_messages(self, conv, top=50, include_drafts=False):
        return [dict(m) for m in self.msgs if m["conversationId"] == conv], False


def mail(mid, conv, frm=APPLICANT, to=ME, folder=INBOX, hours=2.0, body=APPLY_BODY, subject=APPLY_SUBJECT,
         **more):
    at = _iso(NOW - timedelta(hours=hours))
    return {**_msg(mid, conv, frm=frm, subject=subject, received=at), "sentDateTime": at,
            "toRecipients": [{"emailAddress": {"address": to}}], "parentFolderId": folder,
            "bodyPreview": body[:200], "body": {"contentType": "text", "content": body}, **more}


def sent(mid, conv, to=APPLICANT, body="Thank you for your message.", **more):
    return mail(mid, conv, frm=ME, to=to, body=body, **{"folder": SENT, "subject": "Re: " + APPLY_SUBJECT, **more})


def tick(box, now=NOW):
    out = mp.tick(graph=box, chat=_chat(), now=now)
    fresh()
    return out


def fresh():
    """What a restarted process holds: nothing."""
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


def level(mid):
    index = mp.load_index()
    return mp.level_of(index["by_id"][mid], index=index)


# ── the one answer ────────────────────────────────────────────────────

@pytest.mark.parametrize("change,answer", [
    ({}, True),
    ({"parentFolderId": INBOX}, False),
    ({"parentFolderId": ARCHIVE}, False),          # he moved it: a miss
    ({"parentFolderId": "f-of-another-mailbox"}, False),
    ({"parentFolderId": None}, False),             # the read did not ask
    ({"parentFolderId": "SENT"}, False),           # Gmail's label alone
    ({"isDraft": True}, False),
    ({"from": {"emailAddress": {"address": COLLEAGUE}}}, False),
    ({"parentFolderId": INBOX, "sent_copy": True}, True),
    ({"sent_copy": False}, False),
    ({"sent_copy": "yes"}, False),
])
def test_outlook_says_who_sent_a_message_by_its_folder(change, answer):
    assert own_mail.sent_by_user({**sent("s1", "c1"), **change}, {ME}, Mailbox()) is answer


def test_an_unreadable_folder_is_a_no_and_is_asked_for_again():
    m = sent("s1", "c1")
    box = Mailbox(no_folder=True)
    assert own_mail.sent_by_user(m, {ME}, box) is False
    with pytest.raises(RuntimeError):
        own_mail.sent_by_user(m, {ME}, box, strict=True)
    box.no_folder = False
    assert own_mail.sent_by_user(m, {ME}, box) is True
    assert own_mail.sent_by_user(m, {ME}) is False, "no client to ask"


OWN_HEADERS = ["From", "To", "Subject", "Date", "Message-ID"]


@pytest.mark.parametrize("labels,headers,answer", [
    (["SENT"], OWN_HEADERS, True),
    (["SENT", "STARRED", "Label_7"], [*OWN_HEADERS, "Received"], True),
    (["INBOX"], OWN_HEADERS, False),
    ([], OWN_HEADERS, False),
    (["SENT"], [], False),
    *[(["SENT", other], OWN_HEADERS, False) for other in ("DRAFT", "INBOX", "SPAM", "TRASH")],
    *[(["SENT"], [*OWN_HEADERS, h.upper()], False) for h in own_mail.DELIVERY_HEADERS],
])
def test_gmail_says_who_sent_a_message_by_its_labels_and_headers(labels, headers, answer):
    assert own_mail.gmail_sent(labels, headers) is answer
    raw = {"id": "g1", "threadId": "t1", "labelIds": labels, "internalDate": "1762190000000",
           "payload": {"headers": [{"name": h, "value": ME if h == "From" else "x"} for h in headers]}}
    m = gmail_backend.to_message(raw)
    assert m["sent_copy"] is answer
    assert own_mail.sent_by_user(m, {ME}) is answer


def test_a_gmail_message_in_the_name_of_another_is_not_the_users():
    raw = {"id": "g1", "threadId": "t1", "labelIds": ["SENT"], "internalDate": "1762190000000",
           "payload": {"headers": [{"name": "From", "value": COLLEAGUE}]}}
    assert own_mail.sent_by_user(gmail_backend.to_message(raw), {ME}) is False


def test_a_gmail_search_asks_for_the_delivery_headers(monkeypatch):
    import gmail_client
    asked = []

    class Call:
        def __init__(self, value):
            self.value = value

        def execute(self):
            return self.value

    class Service:
        def users(self):
            return self
        messages = users

        def list(self, **kw):
            return Call({"messages": [{"id": "g1"}]})

        def get(self, **kw):
            asked.extend(kw["metadataHeaders"])
            return Call({"id": "g1", "threadId": "t1", "labelIds": ["SENT"], "payload": {"headers": [
                {"name": "From", "value": ME}, {"name": "Delivered-To", "value": ME}]}})
    monkeypatch.setattr(gmail_client, "_get_service", lambda *a, **kw: Service())
    [row] = gmail_client.search_messages(ME, "x")
    assert set(own_mail.DELIVERY_HEADERS) <= set(asked) and row["sent_copy"] is False


def _heads(*pairs):
    return {"internetMessageHeaders": [{"name": n, "value": v} for n, v in pairs]}


@pytest.mark.parametrize("more,answer", [
    ({}, False),
    (_heads(("Auto-Submitted", "no")), False),
    (_heads(("auto-submitted", "auto-replied; owner-email=x")), True),
    (_heads(("Auto-Submitted", "auto-generated")), True),
    (_heads(("X-Auto-Response-Suppress", "All")), False),
    ({"subject": "Automatic reply: Visit"}, True),
    ({"subject": "The automatic reply we set up"}, False),
])
def test_an_automatic_reply_says_so(more, answer):
    assert own_mail.automatic({**sent("s1", "c1"), **more}) is answer


# ── the mail tick ─────────────────────────────────────────────────────

def test_received_mail_with_the_users_address_lifts_nothing_now_or_later(env):
    first = mail("a1", "c1", hours=5)
    copy = mail("x1", "c1", frm=ME, to=APPLICANT, hours=4)
    out = tick(Mailbox(first, copy))
    assert out["ok"] == 2 and "engaged_new" not in out, "it is read as anyone else's"
    st = mp.load_state()
    assert st["sent_threads"] == {} and pr.load_engaged() == {}
    assert level("a1") == level("x1") == "local"
    assert mp.load_index()["by_id"]["x1"].get("own") is None
    later = mail("a2", "c2", hours=1)
    tick(Mailbox(first, copy, later), now=NOW + timedelta(minutes=10))
    assert level("a2") == "local" and pr.load_engaged() == {}


def test_mail_the_user_sent_lifts_the_thread_and_the_persons_next_one(env):
    first, reply = mail("a1", "c1", hours=5), sent("s1", "c1", hours=4)
    out = tick(Mailbox(first, reply))
    assert out["ok"] == 1 and out["skipped"] == 1 and out["engaged_new"] == 1
    assert mp.load_state()["sent_threads"] == {"c1": reply["sentDateTime"]}
    assert level("a1") == "summary"
    tick(Mailbox(first, reply, mail("a2", "c2", hours=1)), now=NOW + timedelta(minutes=10))
    assert level("a2") == "summary"


@pytest.mark.parametrize("no_headers", [False, True])
def test_an_automatic_reply_is_not_the_user_writing(env, no_headers):
    auto = sent("s1", "c1", **{"subject": "Automatic reply: " + APPLY_SUBJECT},
                **_heads(("Auto-Submitted", "auto-replied")))
    tick(Mailbox(mail("a1", "c1", hours=5), auto, no_headers=no_headers))
    assert level("a1") == "local"
    assert mp.load_state()["sent_threads"] == {} and pr.load_engaged() == {}


def test_a_list_copy_of_the_users_mail_reads_as_before(env):
    """His mail to a list comes back to the Inbox: ordinary mail stays in
    full, and a thread he did write in stays lifted."""
    said = sent("s1", "c1", to="group@lists.example.org", subject="Seminar on Friday", body="The room is 210.")
    copy = mail("x1", "c1", frm=ME, to="group@lists.example.org", subject="Seminar on Friday",
                body="The room is 210.")
    tick(Mailbox(said, copy))
    assert level("x1") == "full"
    tick(Mailbox(sent("s2", "c2", to="group@lists.example.org", body=APPLY_BODY),
                 mail("x2", "c2", frm=ME, to="group@lists.example.org")), now=NOW + timedelta(minutes=10))
    assert level("x2") == "summary"


def test_mail_to_oneself_is_one_message_of_the_thread(env):
    note = dict(subject="Things to buy", body="Bread.", hours=2)
    box = Mailbox(sent("s1", "c1", to=ME, **note), mail("x1", "c1", frm=ME, **note))
    assert tick(box)["ok"] == 1
    assert level("x1") == "full" and mp.load_state()["sent_threads"].keys() == {"c1"}
    assert pr.load_engaged() == {}, "he is not a person he wrote to"
    wrote = []
    mp.sync_briefs(graph=box, chat=_chat(), rows=[{"id": "r1", "conversation_id": "c1"}], now=NOW,
                   write=lambda i, **f: wrote.append(f["thread_brief"]))
    fresh()
    assert wrote[0]["message_count"] == 1 and "keep_level" not in wrote[0]


def test_mail_other_software_sends_in_his_name_reads_as_a_senders(env):
    tick(Mailbox(mail("x1", "c1", frm=ME, to=COLLEAGUE, subject="Your booking", body="Tuesday at 2 pm."),
                 mail("x2", "c2", frm=ME, to=COLLEAGUE)))
    assert level("x1") == "full" and level("x2") == "local"


def test_a_sent_message_he_moved_keeps_what_it_recorded(env):
    first, reply = mail("a1", "c1", hours=5), sent("s1", "c1", hours=4)
    tick(Mailbox(first, reply))
    moved = {**reply, "id": "s1-moved", "parentFolderId": ARCHIVE}
    tick(Mailbox(first, moved), now=NOW + timedelta(minutes=10))
    assert level("a1") == "summary" and mp.load_state()["sent_threads"].keys() == {"c1"}


def test_the_pass_waits_for_the_folder_it_could_not_read(env):
    box = Mailbox(sent("s1", "c1"), no_folder=True)
    out = tick(box)
    assert out["held"] == 1 and out["ok"] == 0 and rl.read(mp.EXTRACTIONS) == []
    box.no_folder = False
    assert tick(box, now=NOW + timedelta(minutes=10))["skipped"] == 1


# ── what an earlier version stored ────────────────────────────────────

def _earlier(*own):
    """The tick state, the engaged store and the records of an install from
    before the mailbox was asked. `own` are the messages it took for his."""
    st = mp.load_state()
    st.update(own_sent={"c1": _iso(NOW), "c2": _iso(NOW)}, engaged_seeded="2026-10-01T00:00:00Z", engaged_days=365,
              last_tick=_iso(NOW - timedelta(minutes=10)))
    mp.save_state(st)
    _write_engaged({APPLICANT: _iso(NOW)})
    for m in own:
        rl.append(mp.EXTRACTIONS, {**mp._base_record(m), "own": True, "status": "ok", "keep_level": "full",
                                   "keep_facts": {"participants": [ME], "name": "", "topic": False},
                                   "result": {"summary": "RAW", "state": "fyi"}})
    fresh()


def _write_engaged(people):
    path = rl.store_dir() / "engaged.json"
    path.write_text(json.dumps({"version": 1, "people": people}))
    path.chmod(0o600)


def test_stored_entries_count_for_nothing_until_they_are_made_again(env):
    real, copy = sent("s1", "c1", hours=4), mail("x2", "c2", frm=ME, to=APPLICANT, hours=4)
    first, second = mail("a1", "c1", hours=5), mail("a2", "c2", hours=5, frm="other.applicant@mail.example.net")
    _earlier()
    ctx = mp.keep_context(rl.config())
    assert not ctx["own_convs"] and not ctx["engaged"], "before the first tick too"
    box = Mailbox(first, second, real, copy, down=True)
    for i in range(2):      # a failed read, and a restart after it
        tick(box, now=NOW + timedelta(minutes=10 * i))
        assert level("a1") == level("a2") == "local"
        assert mp.load_state().get("sent_rule") != pr.SENT_RULE
    box.down = False
    tick(box, now=NOW + timedelta(minutes=30))
    assert level("a1") == "summary" and level("a2") == "local"
    st = mp.load_state()
    assert st["sent_threads"].keys() == {"c1"} and pr.load_engaged().keys() == {APPLICANT}
    assert not {"own_sent", "engaged_seeded", "engaged_days"} & set(st)
    n = len(box.sent_reads)
    tick(Mailbox(first, second), now=NOW + timedelta(minutes=40))
    assert len(box.sent_reads) == n, "once"


def test_the_users_stored_records_are_his_only_when_he_sent_them(env):
    real, copy = sent("s1", "c1", hours=4), mail("x2", "c2", frm=ME, to=COLLEAGUE, hours=4)
    _earlier(real, copy)
    index = mp.load_index()
    assert not {"s1", "x2"} & set(index["by_id"]) and index["old_own"] == {"c1", "c2"}
    tick(Mailbox(real, copy))
    index = mp.load_index()
    assert index["by_id"]["s1"]["own"] is True and index["by_id"]["s1"]["result"]["summary"] == "RAW"
    assert index["by_id"]["x2"].get("own") is None and level("x2") == "local"
    tick(Mailbox(real, copy), now=NOW + timedelta(minutes=10))
    assert sum(r["id"] == "s1" for r in rl.read(mp.EXTRACTIONS)) == 2, "stored once more, and once"


def test_a_brief_made_before_is_read_again_and_waits_for_the_sent_mail(env):
    first, copy = mail("a1", "c1", hours=5), mail("x1", "c1", frm=ME, to=APPLICANT, hours=4)
    _earlier(copy)
    row = {"id": "r1", "conversation_id": "c1",
           "thread_brief": {"updated": _iso(NOW), "latest": copy["receivedDateTime"], "own_checked": True,
                            "message_count": 2, "keep_level": "summary"}}
    box = Mailbox(first, copy, down=True)

    def briefs(now):
        return mp.sync_briefs(graph=box, chat=_chat(), rows=[row], now=now, write=lambda i, **f: row.update(f))
    assert "skipped" in briefs(NOW)
    box.down = False
    tick(box)
    assert briefs(NOW)["fetched"] == 1
    fresh()
    assert row["thread_brief"]["keep_level"] == "local"
    assert briefs(NOW + timedelta(minutes=10))["fetched"] == 0, "once"


# ── the read verbs and the gate ───────────────────────────────────────

def _read(mid, conv, **more):
    return json.dumps({"id": mid, "subject": APPLY_SUBJECT, "from": {"address": ME}, "to": [COLLEAGUE], "cc": [],
                       "received": _iso(NOW), "body": "RAW " + APPLY_BODY, "body_type": "text",
                       "conversation_id": conv, **more})


def test_a_read_gives_the_users_own_words_when_he_sent_them(env):
    argv = ["get-message", "--message-id", "m1"]
    out, refusal = mp.release_filter("graph_actions", "get-message", argv, "1a2b-c3d4",
                                     _read("m1", "c1", sent_copy=True))
    assert refusal == "" and "RAW" in out
    for more in ({"sent_copy": False}, {}):
        out, refusal = mp.release_filter("graph_actions", "get-message", argv, "cron-morning-1",
                                         _read("m2", "c2", **more))
        assert "RAW" not in out + refusal, more


def test_a_draft_of_the_users_reads_as_his(env):
    out, refusal = mp.release_filter("graph_actions", "get-message", ["get-message", "--message-id", "d1"],
                                     "1a2b-c3d4", _read("d1", "c1", is_draft=True))
    assert refusal == "" and "RAW" in out


def test_the_gate_holds_no_sent_mail_and_reads_the_rest(env, monkeypatch):
    real = sent("s1", "c1", to=COLLEAGUE)
    plain = mail("x1", "c2", frm=ME, to=COLLEAGUE, subject="Seminar on Friday", body="The room is 210.")
    kept = mail("x2", "c3", frm=ME, to=COLLEAGUE)
    box = Mailbox(real, plain, kept)
    asked = []

    def chat(messages, **kw):
        asked.append(messages)
        return _chat()(messages)
    g = mg.Gate([real, plain, kept], label="test", cfg=rl.config(), graph=box, chat=chat, now=NOW)
    out = g.items([{"message_id": m["id"], "conversation_id": m["conversationId"], "subject": m["subject"],
                    "body_preview": m["bodyPreview"]} for m in (real, plain, kept)])
    assert len(asked) == 2
    assert {o["message_id"] for o in out} == {"s1", "x1"}
