"""Which message an Outlook reply goes under (reply_anchor, issue #700).

A ledger row's source can be an older message of its thread, from before
someone was added, so create-reply may move the reply under a newer
message of the same exchange. It moves only when the newer message
counts (a folder the owner reads, a person wrote it), comes from someone
the reply reaches anyway, follows the owner's own last message, and the
reply then reaches everyone it reached before; --sender-only and --to keep
meaning the person named. Every test drives the real graph_client
functions over a made-up mailbox at the graph_get level, and the
create-reply tests run graph_actions.cmd_create_reply itself, so a stub
that lacks a function fails here instead of being caught.

All names, addresses and mail here are made up.
"""
import io
import json
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import graph_actions as ga  # noqa: E402
import graph_client as gc  # noqa: E402
import reply_anchor as ra  # noqa: E402

OWNER = "owner@example.edu"
ASKER = "asker@example.edu"
PEER = "peer@example.edu"
ADDED = "added@example.edu"
COLLEAGUE = "colleague@example.edu"
CONV = "CONV-REPLY-ANCHOR"

INBOX, ARCHIVE, ROOT = "FOLDER-INBOX", "FOLDER-ARCHIVE", "FOLDER-ROOT"
FOLDERS = {                      # id -> parent id
    INBOX: ROOT, ARCHIVE: ROOT, "FOLDER-SENT": ROOT, "FOLDER-JUNK": ROOT,
    "FOLDER-DELETED": ROOT, "FOLDER-DRAFTS": ROOT, "FOLDER-PROJECTS": INBOX,
    "FOLDER-PROJECTS-A": "FOLDER-PROJECTS", "FOLDER-ARCHIVE-OLD": ARCHIVE,
    "FOLDER-OTHER": ROOT,
}
WELL_KNOWN = {"inbox": INBOX, "archive": ARCHIVE, "msgfolderroot": ROOT,
              "sentitems": "FOLDER-SENT", "junkemail": "FOLDER-JUNK",
              "deleteditems": "FOLDER-DELETED", "drafts": "FOLDER-DRAFTS"}


def _who(*addresses):
    return [{"emailAddress": {"address": a}} for a in addresses]


def msg(mid, sender, minute, to=(), cc=(), *, folder=None, subject="Re: the site visit",
        kind="IPM.Note", headers=(), odata=None, reply_to=()):
    m = {"id": mid, "isDraft": False, "subject": subject,
         "receivedDateTime": f"2026-03-02T15:{minute:02d}:00Z",
         "from": {"emailAddress": {"address": sender}},
         "toRecipients": _who(*to), "ccRecipients": _who(*cc), "replyTo": _who(*reply_to),
         "parentFolderId": folder or ("FOLDER-SENT" if sender == OWNER else INBOX),
         "_class": kind, "_headers": [{"name": n, "value": v} for n, v in headers]}
    if odata:
        m["@odata.type"] = odata
    return m


def _http(status):
    return requests.exceptions.HTTPError(f"{status}", response=types.SimpleNamespace(status_code=status))


class Mailbox:
    """graph_get over a made-up mailbox: messages, folders, the reads made."""

    def __init__(self, thread, drafts=()):
        self.thread = list(thread)
        self.drafts = list(drafts)
        self.reads = []

    def by_id(self, mid):
        for m in self.thread:
            if m["id"] == mid:
                return m
        raise _http(404)

    def get(self, endpoint, params=None, *a, **k):
        params = params or {}
        self.reads.append(endpoint)
        if endpoint == "/me/mailFolders/drafts/messages":
            return {"value": list(self.drafts)}
        if endpoint.startswith("/me/mailFolders/"):
            key = endpoint.rsplit("/", 1)[-1]
            fid = WELL_KNOWN.get(key, key)
            if fid not in FOLDERS and fid != ROOT:
                raise _http(404)
            return {"id": fid, "parentFolderId": FOLDERS.get(fid, "")}
        if endpoint == "/me/messages":
            assert f"conversationId eq '{CONV}'" == params["$filter"]
            rows = [self._listed(m) for m in self.thread]
            if "$orderby" in params:             # --to's "latest message" read
                rows.sort(key=lambda m: m["receivedDateTime"], reverse=True)
                rows = rows[:params.get("$top", len(rows))]
            return {"value": rows}
        if endpoint.startswith("/me/messages/"):
            m = self.by_id(endpoint.rsplit("/", 1)[-1])
            if "$expand" in params:
                assert "0x001A" in params["$expand"]
                return {"id": m["id"], "internetMessageHeaders": m["_headers"],
                        "singleValueExtendedProperties": [{"id": "String 0x1a", "value": m["_class"]}]}
            return self._listed(m)
        raise AssertionError(f"unexpected read {endpoint}")

    @staticmethod
    def _listed(m):
        return {k: v for k, v in m.items() if not k.startswith("_")}


@pytest.fixture
def mailbox(monkeypatch):
    def use(thread, drafts=()):
        box = Mailbox(thread, drafts)
        monkeypatch.setattr(gc, "graph_get", box.get)
        return box
    return use


def anchor(box_thread, mailbox, asked="REQ", sender_only=False):
    mailbox(box_thread)
    return gc.reply_anchor(CONV, asked, {OWNER}, sender_only=sender_only)


# ── the case it is for: someone was added after the message asked for ──

ADDS_A_PERSON = [
    msg("REQ", ASKER, 0, to=[OWNER]),
    msg("NEWER", ASKER, 20, to=[OWNER], cc=[ADDED]),
]


def test_a_newer_message_of_the_exchange_that_adds_a_person_is_chosen(mailbox):
    got = anchor(ADDS_A_PERSON, mailbox)
    assert got["id"] == "NEWER" and got["added"] == 1
    line = ra.note(got)
    assert "newer message of Mar 2, 15:20 UTC" in line and "1 person added since" in line


def test_a_reply_from_a_recipient_that_keeps_everyone_is_chosen(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER], cc=[PEER]),
              msg("PEER-REPLY", PEER, 10, to=[ASKER, OWNER])]
    got = anchor(thread, mailbox)
    assert got["id"] == "PEER-REPLY" and got["added"] == 0
    assert ra.note(got).endswith("It reaches the same people.")


def test_inbox_subfolders_and_archive_count(mailbox):
    for folder in ("FOLDER-PROJECTS-A", ARCHIVE):
        thread = [msg("REQ", ASKER, 0, to=[OWNER]),
                  msg("NEWER", ASKER, 20, to=[OWNER], cc=[ADDED], folder=folder)]
        assert anchor(thread, mailbox)["id"] == "NEWER", folder


# ── 1. only mail a person wrote, in a folder the owner reads ───────────

@pytest.mark.parametrize("folder", ["FOLDER-JUNK", "FOLDER-DELETED", "FOLDER-DRAFTS",
                                    "FOLDER-SENT", "FOLDER-OTHER", "FOLDER-ARCHIVE-OLD"])
def test_a_message_outside_the_inbox_and_archive_never_counts(mailbox, folder):
    thread = [msg("REQ", ASKER, 0, to=[OWNER]),
              msg("NEWER", ASKER, 20, to=[OWNER], cc=[ADDED], folder=folder)]
    got = anchor(thread, mailbox)
    assert got == {"id": ""} and ra.note(got) == ""


@pytest.mark.parametrize("newer", [
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], subject="Automatic reply: the site visit"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], kind="IPM.Note.Rules.OofTemplate.Microsoft"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], headers=[("Auto-Submitted", "auto-replied")]),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], headers=[("X-Auto-Response-Suppress", "All")]),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], kind="IPM.Schedule.Meeting.Resp.Pos"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], odata="#microsoft.graph.eventMessageResponse"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], subject="Accepted: site visit"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], kind="REPORT.IPM.Note.NDR"),
    msg("AUTO", "mailer-daemon@example.edu", 20, to=[OWNER], subject="Delivery Status Notification"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], kind="REPORT.IPM.Note.IPNRN"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED], subject="Read: the site visit"),
    msg("AUTO", ASKER, 20, to=[OWNER], cc=[ADDED],
        headers=[("Content-Type", "multipart/report; report-type=disposition-notification")]),
])
def test_an_automatic_reply_a_meeting_response_or_a_report_never_counts(mailbox, newer):
    got = anchor([msg("REQ", ASKER, 0, to=[OWNER]), newer], mailbox)
    assert got == {"id": ""}, newer


def test_a_message_whose_class_cannot_be_read_is_not_chosen(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER]),
              msg("NEWER", ASKER, 20, to=[OWNER], cc=[ADDED], kind="")]
    assert anchor(thread, mailbox) == {"id": ""}


def test_an_automatic_message_is_skipped_and_the_person_before_it_is_chosen(mailbox):
    thread = ADDS_A_PERSON + [msg("OOF", ADDED, 25, to=[ASKER, OWNER],
                                  kind="IPM.Note.Rules.OofTemplate.Microsoft")]
    assert anchor(thread, mailbox)["id"] == "NEWER"


# ── 2. the reviewer's aside: a third person who came in on a forward ──

ASIDE = [msg("REQ", ASKER, 0, to=[OWNER]),
         msg("FWD", OWNER, 5, to=[COLLEAGUE]),
         msg("ASIDE", COLLEAGUE, 7, to=[OWNER])]


@pytest.mark.parametrize("sender_only", [False, True])
def test_the_aside_never_takes_over_a_reply_meant_for_the_asker(mailbox, sender_only):
    # The owner's own forward is the floor, so a later answer from the
    # asker would count; the colleague's answer never does.
    got = anchor(ASIDE, mailbox, sender_only=sender_only)
    assert got["id"] == "" and got["why"] == "sender"
    assert ra.note(got).startswith("The reply stays under the message asked for.")


def test_an_answer_from_a_person_the_reply_does_not_reach_is_passed_over(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER]),
              msg("STRANGER", "stranger@example.org", 9, to=[OWNER, ASKER], cc=[ADDED])]
    assert anchor(thread, mailbox)["why"] == "sender"


def test_after_an_aside_a_newer_message_from_the_asker_still_counts(mailbox):
    thread = ASIDE + [msg("ASKER-AGAIN", ASKER, 30, to=[OWNER], cc=[ADDED])]
    assert anchor(thread, mailbox)["id"] == "ASKER-AGAIN"


# ── 3. --sender-only keeps meaning the person named ───────────────────

def test_sender_only_never_changes_the_person_answered(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER], cc=[PEER]),
              msg("PEER-REPLY", PEER, 10, to=[ASKER, OWNER])]
    got = anchor(thread, mailbox, sender_only=True)
    assert got["id"] == "" and got["why"] == "sender"


def test_sender_only_moves_only_to_the_same_person(mailbox):
    got = anchor(ADDS_A_PERSON, mailbox, sender_only=True)
    assert got["id"] == "NEWER" and got["added"] == 0
    # A Reply-To that names someone else is a different person answered.
    thread = [msg("REQ", ASKER, 0, to=[OWNER]),
              msg("NEWER", ASKER, 20, to=[OWNER], reply_to=[PEER])]
    assert anchor(thread, mailbox, sender_only=True)["why"] == "drops"


# ── 4. the owner's own messages: nothing he wrote or added is lost ─────

def test_when_the_newest_message_is_the_owners_nothing_moves(mailbox):
    thread = ADDS_A_PERSON + [msg("MINE", OWNER, 40, to=[ASKER, ADDED, PEER])]
    got = anchor(thread, mailbox)
    assert got == {"id": ""} and ra.note(got) == ""


def test_a_message_older_than_the_owners_last_one_is_never_chosen(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER]),
              msg("NEWER", ASKER, 20, to=[OWNER], cc=[ADDED]),
              msg("MINE", OWNER, 30, to=[ASKER, ADDED, PEER]),
              msg("OOF", PEER, 35, to=[OWNER], kind="IPM.Note.Rules.OofTemplate.Microsoft")]
    assert anchor(thread, mailbox) == {"id": ""}


def test_a_message_the_owner_sent_stays_where_the_caller_put_it(mailbox):
    thread = [msg("MINE", OWNER, 0, to=[ASKER]),
              msg("ANSWER", ASKER, 10, to=[OWNER], cc=[ADDED])]
    assert anchor(thread, mailbox, asked="MINE") == {"id": ""}


# ── 6. the reply reaches the same people or more, or it stays ─────────

def test_a_newer_message_that_drops_someone_is_passed_over_and_said(mailbox):
    thread = [msg("REQ", ASKER, 0, to=[OWNER], cc=[PEER]),
              msg("NARROW", ASKER, 20, to=[OWNER], cc=[ADDED])]
    got = anchor(thread, mailbox)
    assert got["id"] == "" and got["why"] == "drops"
    assert (got["dropped"], got["added"]) == (1, 1)
    assert ra.note(got) == ("The reply stays under the message asked for. Under the newer "
                            "message of Mar 2, 15:20 UTC it would not reach 1 person it reaches "
                            "now, and it would reach 1 person more.")


@pytest.mark.parametrize("seed", range(40))
def test_a_moved_reply_never_reaches_fewer_people(mailbox, seed):
    """Every thread of a made-up family: whatever is chosen reaches
    everyone the message asked for reached."""
    import random
    rnd = random.Random(seed)
    cast = [ASKER, PEER, ADDED, COLLEAGUE, "fifth@example.org"]
    thread = [msg("REQ", ASKER, 0, to=[OWNER] + rnd.sample(cast[1:], rnd.randint(0, 2)))]
    for i in range(1, 7):
        sender = rnd.choice(cast + [OWNER])
        others = rnd.sample([a for a in cast + [OWNER] if a != sender], rnd.randint(1, 3))
        thread.append(msg(f"M{i}", sender, i * 5, to=others[:1], cc=others[1:],
                          folder=rnd.choice([INBOX, ARCHIVE, "FOLDER-JUNK", None])))
    for sender_only in (False, True):
        got = anchor(thread, mailbox, sender_only=sender_only)
        if got["id"]:
            new = next(m for m in thread if m["id"] == got["id"])
            before = ra.reach(thread[0], {OWNER}, sender_only)
            after = ra.reach(new, {OWNER}, sender_only)
            assert before <= after and (after == before or not sender_only)
            assert ra.addr(new["from"]) in ra.people(thread[0]) - {OWNER}


# ── create-reply itself ───────────────────────────────────────────────

def _args(**over):
    base = dict(message_id="REQ", conversation_id=CONV, cc=None, sender_only=False, to=None,
                content_type="Text", body="Thanks, that works.", force=False, ledger_id=[])
    base.update(over)
    return types.SimpleNamespace(**base)


@pytest.fixture
def reply(monkeypatch, mailbox):
    """cmd_create_reply over the real graph_client with a made-up mailbox:
    (output, the reply targets create_draft was given)."""
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.setattr(ga, "graph", gc)
    monkeypatch.setattr(ga, "_user_addresses", lambda: {OWNER})
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(record=lambda *a, **k: None))
    monkeypatch.setattr(ga, "_draft_capture", types.SimpleNamespace(capture=lambda *a, **k: None))
    monkeypatch.setattr(ga, "_user_zone", lambda: None)

    def run(thread, real_create=False, **over):
        box = mailbox(thread)
        made = []
        monkeypatch.setattr(gc, "graph_patch", lambda ep, body: {"id": "NEWDRAFT"})
        if real_create:
            def post(endpoint, body):
                mid = endpoint.split("/")[3]
                box.by_id(mid)                       # 404 for a stale id
                made.append((mid, endpoint.endswith("createReplyAll")))
                return {"id": "NEWDRAFT", "body": {"content": "<div>quoted</div>"}}
            monkeypatch.setattr(gc, "graph_post", post)
        else:
            def no_post(*a, **k):
                raise AssertionError("create_draft is stubbed: nothing posts")
            monkeypatch.setattr(gc, "graph_post", no_post)
            monkeypatch.setattr(gc, "create_draft", lambda **k: made.append(
                (k["reply_to_id"], k["reply_all"])) or {"id": "NEWDRAFT"})
        buf = io.StringIO()
        with redirect_stdout(buf):
            ga.cmd_create_reply(_args(**over))
        return json.loads(buf.getvalue()), made
    return run


def test_create_reply_goes_under_the_newer_message_and_says_so(reply):
    out, made = reply(ADDS_A_PERSON)
    assert made == [("NEWER", True)]
    assert out["status"] == "reply_draft_created"
    assert out["anchor"].startswith("The reply goes under the newer message of Mar 2, 15:20")


@pytest.mark.parametrize("sender_only", [False, True])
def test_create_reply_keeps_the_aside_out(reply, sender_only):
    out, made = reply(ASIDE, sender_only=sender_only)
    assert made == [("REQ", not sender_only)], made
    assert out["status"] == "reply_draft_created"
    assert "stays under the message asked for" in out["anchor"]


def test_create_reply_with_to_keeps_its_own_anchoring(reply):
    out, made = reply(ASIDE, to=ASKER)
    # --to anchors on the thread's latest message, as before, and names
    # the person; the anchor rule does not run, and the answer says where
    # the reply went.
    assert made == [("ASIDE", True)]
    assert out["anchor"] == ("The reply goes under the newest message in this thread, of "
                             "Mar 2, 15:07 UTC, not under the message asked for. It goes to "
                             "the people named with --to.")
    out, made = reply(ASIDE, to=ASKER, message_id="ASIDE")
    assert made == [("ASIDE", True)] and "anchor" not in out


def test_create_reply_under_the_owners_newest_message_moves_nothing(reply):
    thread = ADDS_A_PERSON + [msg("MINE", OWNER, 40, to=[ASKER, ADDED, PEER])]
    out, made = reply(thread, force=True)
    assert made == [("REQ", True)] and "anchor" not in out


def test_create_reply_without_force_still_skips_when_the_owner_answered(reply):
    thread = ADDS_A_PERSON + [msg("MINE", OWNER, 40, to=[ASKER, ADDED])]
    out, made = reply(thread)
    assert out["status"] == "skipped" and made == []


def test_a_stale_id_on_a_branched_thread_is_still_refused(reply):
    out, made = reply(ASIDE, real_create=True, message_id="GONE")
    assert out["status"] == "refused" and "several senders" in out["reason"]
    assert made == []


def test_a_stale_id_on_a_two_person_thread_re_resolves_and_says_so(reply):
    thread = [msg("REQ-MOVED", ASKER, 0, to=[OWNER], folder=ARCHIVE),
              msg("MINE", OWNER, 5, to=[ASKER]),
              msg("ANSWER", ASKER, 9, to=[OWNER])]
    out, made = reply(thread, real_create=True, message_id="GONE")
    assert made == [("ANSWER", True)]
    assert out["anchor"] == ra.STALE_NOTE


def test_the_times_are_checked_for_the_people_the_move_adds(reply, monkeypatch):
    seen = []

    def refusal(body, people, ignore=()):
        seen.append(sorted(people))
        return {"status": "refused", "reason": "the time is taken"} if ADDED in people else None

    import offer_check
    monkeypatch.setattr(offer_check, "offered_times", lambda body: ["Tue 10:00"])
    monkeypatch.setattr(offer_check, "refusal", refusal)
    out, made = reply(ADDS_A_PERSON, body="Tuesday at 10 works.")
    assert seen == [[ASKER, OWNER], [ADDED, ASKER, OWNER]]
    assert out["status"] == "refused" and made == []


def test_a_graph_error_keeps_the_callers_message(reply, monkeypatch):
    def broken(*a, **k):
        raise _http(503)
    monkeypatch.setattr(gc, "reply_anchor", broken)
    out, made = reply(ADDS_A_PERSON)
    assert made == [("REQ", True)] and "anchor" not in out


def test_a_stub_without_reply_anchor_fails_loudly(monkeypatch):
    """The fault the review found: a graph stub that lacks the function
    must not pass as 'kept the caller's message'."""
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.setattr(ga, "_user_addresses", lambda: {OWNER})
    monkeypatch.setattr(ga, "_ea_authored_draft_ids", lambda conv: [])
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(
        conversation_latest_sender=lambda cid: ASKER,
        get_message_full=lambda mid: {"conversationId": CONV},
        create_draft=lambda **k: {"id": "NEWDRAFT"}))
    with pytest.raises(AttributeError, match="reply_anchor"):
        with redirect_stdout(io.StringIO()):
            ga.cmd_create_reply(_args())
