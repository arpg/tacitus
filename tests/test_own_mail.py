"""Whether the user sent a message, from what his mailbox says
(own_mail.py), and what the rules do with the answer: the mail tick, the
engaged store, the read verbs, the thread briefs, the gate and the ledger.
Made-up people and domains only; nothing reaches the network."""
import contextlib
import io
import json
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmail_backend  # noqa: E402
import graph_actions as ga  # noqa: E402
import graph_client  # noqa: E402
import ledger  # noqa: E402
import ledger_reconcile  # noqa: E402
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
    makes the listing of Sent Items fail, `no_folder` its id, `no_headers`
    the listing that asks for the header fields."""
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
        asked = params["$select"].split(",")
        return [{k: v for k, v in m.items() if k in asked} for m in self.msgs
                if m["parentFolderId"] == SENT and m["sentDateTime"] >= since]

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


def test_every_gmail_read_answers_by_the_delivery_headers(monkeypatch):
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

        def threads(self):
            return Thread()

        def get(self, **kw):
            asked.extend(kw.get("metadataHeaders") or [])
            return Call(message)

    class Thread:
        def get(self, **kw):
            return Call({"messages": [message]})
    heads = [{"name": "From", "value": ME}]
    message = {"id": "g1", "threadId": "t1", "labelIds": ["SENT"], "payload": {"headers": heads}}
    monkeypatch.setattr(gmail_client, "_get_service", lambda *a, **kw: Service())
    for answer in (True, False):
        [row] = gmail_client.search_messages(ME, "x")
        [in_thread] = gmail_client.get_thread(ME, "t1")["messages"]
        assert [r["sent_copy"] for r in (row, in_thread, gmail_client.get_message(ME, "g1"))] == [answer] * 3
        heads.append({"name": "Delivered-To", "value": ME})
    assert set(own_mail.DELIVERY_HEADERS) | set(own_mail.AUTOMATIC_HEADERS) <= set(asked)
    for more in ([], [{"name": "Auto-Submitted", "value": "no"}], [{"name": "Precedence", "value": "bulk"}],
                 [{"name": "Auto-Submitted", "value": "auto-replied"}], [{"name": "X-Autoreply", "value": "yes"}],
                 [{"name": "X-Autorespond", "value": "x"}], [{"name": "Precedence", "value": "auto_reply"}]):
        heads[:] = [{"name": "From", "value": ME}, {"name": "Subject", "value": "Re: The review"}, *more]
        [row] = gmail_client.search_messages(ME, "x")
        assert row["automatic"] is bool(more and more[0]["value"] not in ("no", "bulk")), more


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
    ({"subject": "Automatische Antwort: Besuch"}, True),
    ({"subject": "R\u00e9ponse automatique : Visite"}, True),
    ({"subject": "Respuesta autom\u00e1tica: Visita"}, True),
])
def test_an_automatic_reply_says_so(more, answer):
    assert own_mail.automatic({**sent("s1", "c1"), **more}) is answer


@pytest.mark.parametrize("more,answer", [
    ({}, False),
    (_heads(("Received", "x"), ("Authentication-Results", "x"), ("ARC-Seal", "x"), ("X-MS-Has-Attach", "")), False),
    (_heads(("Return-Path", ME)), True),
    (_heads(("delivered-to", ME)), True),
])
def test_a_delivered_message_says_so(more, answer):
    assert own_mail.delivered({**sent("s1", "c1"), **more}) is answer


# ── the mail tick ─────────────────────────────────────────────────────

def test_mail_the_mailbox_shows_as_received_lifts_nothing_now_or_later(env):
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


@pytest.mark.parametrize("subject", ["Automatic reply: " + APPLY_SUBJECT, "I am away this week"])
def test_an_automatic_reply_is_not_the_user_writing(env, subject):
    """Also when the listing fails once with the header fields in it: the
    tick waits, and never takes the answer without them."""
    auto = sent("s1", "c1", subject=subject, **_heads(("Auto-Submitted", "auto-replied")))
    box = Mailbox(mail("a1", "c1", hours=5), auto, no_headers=True)
    for i, box.no_headers in enumerate([True, False, False]):
        tick(box, now=NOW + timedelta(minutes=10 * i))
        assert level("a1") == "local"
        assert not mp.load_state().get("sent_threads") and pr.load_engaged() == {}
    assert mp.load_state()["sent_rule"] == pr.SENT_RULE and len(box.sent_reads) == 3


def test_a_delivered_message_lifts_nothing(env):
    filed = sent("x1", "c1", **_heads(("Received", "x"), ("Return-Path", ME)))
    tick(Mailbox(mail("a1", "c1", hours=5), filed))
    assert level("a1") == "local" and pr.load_engaged() == {}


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


def test_a_sent_message_filed_before_the_tick_lists_it_lifts_nothing(env):
    first, reply = mail("a1", "c1", hours=5), sent("s1", "c1", hours=4, folder=ARCHIVE)
    tick(Mailbox(first, reply))
    assert level("a1") == "local" and pr.load_engaged() == {}
    tick(Mailbox(first, reply, sent("s2", "c1", hours=1)), now=NOW + timedelta(minutes=10))
    assert level("a1") == "summary", "his next one does"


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


def test_a_person_whose_sent_mail_was_archived_waits_for_his_next_message(env):
    first, filed = mail("a1", "c1", hours=5), sent("s1", "c1", hours=24 * 60, folder=ARCHIVE)
    _earlier()
    box = Mailbox(first, filed)
    tick(box)
    assert level("a1") == "local" and pr.load_engaged() == {}
    box.msgs.append(sent("s2", "c2", hours=1))
    tick(box, now=NOW + timedelta(minutes=10))
    assert level("a1") == "summary" and pr.load_engaged().keys() == {APPLICANT}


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


def _row(rid, conv, **brief):
    """An open row; with `brief`, one whose thread brief an earlier version
    wrote."""
    return {"id": rid, "conversation_id": conv, "type": "follow_up", **({"thread_brief": {
        "updated": _iso(NOW), "latest": _iso(NOW - timedelta(hours=4)), "own_checked": True, "message_count": 1,
        "messages": [{"gist": "RAW"}], **brief}} if brief else {})}


def _briefs(box, *rows, now=NOW, **more):
    by_id = {r["id"]: r for r in rows}
    out = mp.sync_briefs(graph=box, chat=_chat(), rows=list(rows), now=now,
                         write=lambda i, **f: by_id[i].update(f), **more)
    fresh()
    return out


def test_a_brief_made_before_is_read_again_when_the_sent_mail_is_read(env):
    first, copy = mail("a1", "c1", hours=5), mail("x1", "c1", frm=ME, to=APPLICANT, hours=4)
    _earlier(copy)
    row = _row("r1", "c1", keep_level="summary")
    box = Mailbox(first, copy)
    tick(box)
    assert _briefs(box, row)["fetched"] == 1
    assert row["thread_brief"]["keep_level"] == "local" and row["thread_brief"]["message_count"] == 2
    assert _briefs(box, row, now=NOW + timedelta(minutes=10))["fetched"] == 0, "once"


def test_a_brief_made_before_never_stays_more_open_while_the_sent_mail_cannot_be_read(env):
    """Only the threads with such a record wait for it, and only for their
    fetch: each brief gets the stricter level at once."""
    first, copy = mail("a1", "c1", hours=5), mail("x1", "c1", frm=ME, to=APPLICANT, hours=4)
    alone = mail("x2", "c2", frm=ME, to=COLLEAGUE, hours=4)
    plain = mail("p3", "c3", frm=COLLEAGUE, subject="Seminar on Friday", body="The room is 210.")
    _earlier(copy, alone)
    held, lone, other = _row("r1", "c1", keep_level=""), _row("r2", "c2", keep_level=""), _row("r3", "c3")
    box = Mailbox(first, copy, alone, plain, down=True)
    tick(box)
    out = _briefs(box, held, lone, other)
    assert out["fetched"] == 1 and other["thread_brief"]["own_checked"] is True
    assert held["thread_brief"]["keep_level"] == "local" and "RAW" not in json.dumps([held, lone])
    assert "own_rule" not in held["thread_brief"] and "own_rule" not in lone["thread_brief"]
    assert _briefs(box, held, lone, other)["written"] == 0, "nothing new to say"
    box.down = False
    tick(box, now=NOW + timedelta(minutes=10))
    assert _briefs(box, held, lone, other, now=NOW + timedelta(minutes=10))["fetched"] == 2
    assert [r["thread_brief"]["message_count"] for r in (held, lone)] == [2, 1]
    assert held["thread_brief"]["keep_level"] == lone["thread_brief"]["keep_level"] == "local"


def test_a_thread_that_left_the_mailbox_is_fetched_once(env):
    gone = [mail(f"x{i}", f"c{i}", frm=ME, to=APPLICANT, hours=4) for i in range(mp.SEAL_INLINE_CAP + 2)]
    _earlier(*gone)
    rows = [_row(f"r{i}", f"c{i}", keep_level="") for i in range(len(gone))]
    rows[1].pop("thread_brief")
    live = _row("live", "c-live")
    box = Mailbox(mail("a1", "c-live", hours=5), sent("s1", "c-live", hours=4))
    tick(box)
    assert _briefs(box, *rows, live)["fetched"] == mp.SEAL_INLINE_CAP
    assert _briefs(box, *rows, live)["fetched"] == 3
    assert _briefs(box, *rows, live)["fetched"] == 0
    assert live["thread_brief"]["message_count"] == 2 and "RAW" not in json.dumps(rows)
    assert all(r["thread_brief"]["messages"] == [] for r in rows)


def test_a_thread_that_waits_for_the_other_side_still_waits_when_he_filed_his_question(env):
    first, filed = mail("a1", "c1", hours=5), sent("s1", "c1", hours=4, folder=ARCHIVE)
    since = filed["receivedDateTime"]
    _earlier(filed)
    row = _row("r1", "c1", waiting_on_reply={"since": since, "asked": "RAW"})
    box = Mailbox(first, filed)
    tick(box)
    _briefs(box, row)
    assert row["thread_brief"]["own_rule"] == pr.SENT_RULE
    assert row["thread_brief"]["waiting_on_reply"] == {"since": since, "asked": ""}
    assert ledger.waiting_on_reply(row, NOW.date())
    box.msgs.append(mail("a2", "c1", hours=1))
    tick(box, now=NOW + timedelta(minutes=10))
    _briefs(box, row, now=NOW + timedelta(minutes=10))
    assert "waiting_on_reply" not in row["thread_brief"] and not ledger.waiting_on_reply(row, NOW.date())


def test_a_thread_brief_reads_his_messages_by_what_the_mailbox_says(env):
    """Before any tick: the received one gets a sender's record and level,
    the sent one is his, and keeps its record when he moves it."""
    received, own = mail("x1", "c1", frm=ME, to=COLLEAGUE), sent("s2", "c2", to=COLLEAGUE)
    rows = _row("r1", "c1"), _row("r2", "c2")
    box = Mailbox(received, own, no_folder=True)
    assert _briefs(box, *rows)["errors"] == 2 and rl.read(mp.EXTRACTIONS) == []
    assert all("thread_brief" not in r for r in rows), "a folder that cannot be read is asked for again"
    box.no_folder = False
    assert _briefs(box, *rows)["own_extracted"] == 2
    by_id = mp.load_index()["by_id"]
    assert "own" not in by_id["x1"] and not by_id["x1"]["key"].endswith(mp.SENT_KEY) and level("x1") == "local"
    assert by_id["s2"]["own"] is True and by_id["s2"]["key"].endswith(mp.SENT_KEY)
    box.msgs[1] = {**own, "id": "s2-moved", "parentFolderId": ARCHIVE}
    later = NOW + timedelta(minutes=10)
    out = _briefs(box, rows[1], now=later, own_sent={"c2": _iso(later)})
    assert out["fetched"] == 1 and out["own_extracted"] == 0
    assert [r["id"] for r in rl.read(mp.EXTRACTIONS) if r.get("own")] == ["s2"]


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


PLACES = {"/me/mailFolders/sentitems/messages": SENT, "/me/mailFolders/inbox/messages": INBOX}


@pytest.fixture
def outlook(monkeypatch):
    """graph_client over a list of messages: each answer holds only the
    fields the request names, as Graph's does."""
    msgs = [mail("x1", "c1", frm=ME, to=COLLEAGUE), sent("s2", "c2", to=COLLEAGUE, body=APPLY_BODY)]

    def graph_get(path, params=None, **_kw):
        want = str((params or {}).get("$select") or "").split(",")

        def shown(m):
            return {k: v for k, v in m.items() if k in want}
        if path == "/me/mailFolders/sentitems":
            return {"id": SENT}
        if path.startswith("/me/messages/"):
            return next(shown(m) for m in msgs if m["id"] == path.rsplit("/", 1)[1])
        where = str((params or {}).get("$filter") or "")
        return {"value": [shown(m) for m in msgs if m["parentFolderId"] == PLACES.get(path, m["parentFolderId"])
                          and ("conversationId" not in where or f"'{m['conversationId']}'" in where)]}
    monkeypatch.setattr(graph_client, "graph_get", graph_get)
    monkeypatch.setattr(own_mail, "_SENT_FOLDER", (None, ""))
    monkeypatch.setattr(ga, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(ga, "message_attachments", lambda m: ([], ""))
    monkeypatch.setattr(mp, "_default_graph", lambda: graph_client)
    monkeypatch.setattr(mp, "_FILE_THREADS", {})
    monkeypatch.setattr(mp, "_SEEN_CONVS", {})
    return msgs


@pytest.mark.parametrize("argv", [
    ["get-message", "--message-id", "{id}"], ["get-conversation", "--conversation-id", "{conv}"],
    ["search-mail", "--query", "position"], ["list-mail", "--folder", "{folder}"]], ids=lambda a: a[0])
def test_every_outlook_read_says_whether_the_mailbox_shows_it_as_sent(env, outlook, argv):
    for m, folder, answer in ((outlook[0], "inbox", False), (outlook[1], "sentitems", True)):
        call = [a.format(id=m["id"], conv=m["conversationId"], folder=folder) for a in argv]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ga.run_verb(ga.build_parser().parse_args(call))
        data = json.loads(out.getvalue())
        rows = data.get("messages", [data]) if isinstance(data, dict) else data
        assert next(r for r in rows if r["id"] == m["id"])["sent_copy"] is answer
        words = APPLY_BODY[:40]
        assert words in out.getvalue()
        got, refusal = mp.release_filter("graph_actions", argv[0], call, "cron-morning-1", out.getvalue())
        shown = refusal == "" and words in json.dumps(
            next((r for r in _rows(got) if r.get("id") == m["id"]), {}))
        assert shown is answer, argv[0]


def _rows(text):
    data = json.loads(text)
    return data.get("messages", [data]) if isinstance(data, dict) else data


def test_the_files_of_a_message_are_his_when_the_mailbox_shows_it_as_sent(env, outlook):
    def files(mid):
        return mp.release_precheck("graph_actions", "download-attachment",
                                   ["download-attachment", "--message-id", mid], "1a2b-c3d4")
    assert files("x1") == mp.FILES_REFUSAL and files("s2") == ""


def test_a_gmail_read_carries_the_proof_to_the_gate(env):
    row = {"id": "g1", "thread_id": "t1", "from": ME, "to": COLLEAGUE, "subject": APPLY_SUBJECT, "body": APPLY_BODY}
    index, cfg = mp.load_index(), rl.config()
    for more, want in (({"sent_copy": True}, "full"), ({"sent_copy": False}, "local"), ({}, "local")):
        got = mp._gmail_row({**row, **more})
        assert got["sent_copy"] is (want == "full")
        assert mp.row_decision(got, index, cfg)[1]["level"] == want
    m = {"id": "g1", "from": {"emailAddress": {"address": ME}}, "sent_copy": True, "subject": "x"}
    assert gmail_backend._pick(m, ["id", "from"]) == {k: m[k] for k in ("id", "from", "sent_copy")}
    assert "sent_copy" not in gmail_backend._pick(m, ["id", "subject"])


def test_a_message_read_on_the_way_out_is_his_when_the_mailbox_shows_it_as_sent(env):
    received = mail("x1", "c1", frm=ME, to=APPLICANT)
    own = sent("s2", "c2", to=COLLEAGUE)
    asked = []

    def chat(text, **kw):
        asked.append(json.dumps(text, default=str))
        return _chat()(text, **kw)
    mp._inline_records([received, own], graph=Mailbox(received, own), cfg=rl.config(), chat=chat,
                       budget_s=20, user={ME})
    fresh()
    by_id = mp.load_index()["by_id"]
    assert "own" not in by_id["x1"] and not by_id["x1"]["key"].endswith(mp.SENT_KEY) and level("x1") == "local"
    assert by_id["s2"]["own"] is True and by_id["s2"]["key"].endswith(mp.SENT_KEY)
    assert sum("sent by the user himself" in t for t in asked) == 1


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
    assert g.classify({"message_id": "x1"}) == ("own", None) == g.classify({"message_id": "s1"})
    assert g.classify({"message_id": "x2"})[0] == "kept"


# ── the ledger ────────────────────────────────────────────────────────

def test_a_received_copy_of_the_users_mail_makes_no_row_and_closes_none():
    def rec(mid, frm, hours, state):
        return {"key": mid, "id": mid, "conversation_id": "c1", "from": frm, "subject": "Visit", "status": "ok",
                "received": _iso(NOW - timedelta(hours=hours)), "keep_from_frontier": "listed domain mil",
                "result": {"state": state, "needs_reply": state == "todo", "ask": "", "summary": "x",
                           "deadline": "", "scheduling": "none"}}

    def plan(recs, rows):
        return mp.kept_row_plan({"by_key": {r["key"]: r for r in recs}, "by_conv": {"c1": recs}}, rows,
                                user={ME}, now=NOW)
    assert plan([rec("x1", ME, 1, "todo")], [])["create"] == []
    asks, copy = rec("m1", "sam@unit.mil", 5, "todo"), rec("x1", ME, 1, "fyi")
    [row] = plan([asks], [])["create"]
    row = {"status": "open", "source_message_id": "m1", **row}
    assert plan([asks, copy], [row]) == {"create": [], "update": [], "close": []}
    later = rec("m2", "sam@unit.mil", 1, "fyi")
    assert len(plan([asks, later], [row])["close"]) == 1, "the other side's message does propose it"


def test_a_received_copy_of_the_users_mail_opens_no_case(monkeypatch):
    import cases
    import preprocess
    seen = []
    monkeypatch.setattr(cases, "ingest", lambda recs, **kw: seen.extend(r["id"] for r in recs) or [])
    monkeypatch.setattr(preprocess, "_letter_rows_for", lambda recs: {})

    class Gate:
        on, user = True, {ME}
        index = {"by_id": {"x1": {"id": "x1", "status": "ok", "from": ME},
                           "m1": {"id": "m1", "status": "ok", "from": COLLEAGUE}}}

        def decision(self, rec):
            return {"level": "full"}
    preprocess.ingest_letters(Gate(), [{"id": "x1"}, {"id": "m1"}])
    assert seen == ["m1"]


def test_the_nightly_check_reads_the_threads_he_wrote_in(env):
    reply = sent("s1", "c1")
    tick(Mailbox(reply))
    assert ledger_reconcile._own_sent() == {"c1": reply["sentDateTime"]}
