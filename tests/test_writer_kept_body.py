"""The writer's body for a kept thread stays on the owner's side
(email_writer.py, "Where the body goes").

The local writer reads kept mail in full, so its body can restate what that
mail said. A lane that runs on its own (a scheduled lane, the reply queue's
Draft turn, a chat turn the owner did not start with his own words or
started with `chat_reads` off) gets the body back only for a thread, draft
and recipients the one keep decision leaves at `full`. Otherwise the writer
makes the draft itself with the lane's own draft verb (mail_actions in this
process here, a child process in production) and answers with the draft's
id and a fixed line: no byte of the body on stdout, in --out or in any file
of the resident's. A chat turn the owner started with `chat_reads` at full
gets the body as before, and so does every lane on an unkept thread.

Made-up people, ids and words only; nothing reaches Graph, a model or the
real private directory."""
import io
import json
import os
import sys
import time
import types
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import draft_ab as ab  # noqa: E402
import draft_capture as dc  # noqa: E402
import draft_owner as do  # noqa: E402
import email_writer as ew  # noqa: E402
import graph_actions as ga  # noqa: E402
import item_context  # noqa: E402
import mail_actions as ma  # noqa: E402
import mail_mediation as mm  # noqa: E402
import owner_trust  # noqa: E402
import resident_io  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)

ME = "kit.owner@example.edu"
PEER = "ren.okafor@partner.example.net"          # the keep list's domain
OTHER = "sam.ito@river.example.org"
CONV, OPEN_CONV = "conv-kept-gauge", "conv-open-bridge"
MSG_ID, OPEN_MSG = "AAMkInboundKept==", "AAMkInboundOpen=="
DRAFT_ID = "AAMkDraftKept=="
LANE_RUN, OWNER_RUN = "run-lane-7", "run-owner-typed-3"
BRIEF = ("Recipient: the sender of the thread.\nSAY: yes to the visit, Thursday works.\n"
         "KNOW: the owner drives.")
# What a local writer that read the kept mail might write: none of these
# words may reach the lane or the resident's space.
LOCAL_BODY = ("Hi Ren,\n\nThanks for the note about the settlement offer and the flooded "
              "basement claim. I can confirm the adjuster visit on Thursday and will bring "
              "the signed release form.\n\nBest, Kit")
SECRET = ("settlement", "basement", "adjuster", "release form")
OPEN_BODY = ("Hi Sam,\n\nThe bridge survey works on Friday morning. I will bring the "
             "level and the spare tripod, and we can start at the east end.\n\nBest, Kit")


def _msg(mid, conv, sender, when, text, subject="Gauge visit"):
    return {"id": mid, "isDraft": False, "conversationId": conv, "subject": subject,
            "from": {"emailAddress": {"name": sender.split("@")[0].replace(".", " ").title(),
                                      "address": sender}},
            "toRecipients": [{"emailAddress": {"address": ME}}],
            "receivedDateTime": when, "body": {"contentType": "text", "content": text}}


class FakeGraph:
    """The mailbox for the writer's reads and for the draft verbs."""

    class AmbiguousReplyTarget(Exception):
        pass

    def __init__(self):
        self.threads = {
            CONV: [_msg(MSG_ID, CONV, PEER, "2026-03-09T16:00:00Z",
                        "About the settlement offer and the basement: can the adjuster come "
                        "Thursday? Bring the release form.")],
            OPEN_CONV: [_msg(OPEN_MSG, OPEN_CONV, OTHER, "2026-03-09T17:00:00Z",
                             "Does Friday work for the bridge survey?", subject="Bridge survey")]}
        self.drafts, self.created, self.writes = {}, [], []

    def get_conversation_messages(self, conversation_id, top=50, include_drafts=False):
        return list(self.threads.get(conversation_id, [])), False

    def get_message_full(self, mid):
        if mid in self.drafts:
            return json.loads(json.dumps(self.drafts[mid]))
        for msgs in self.threads.values():
            for m in msgs:
                if m["id"] == mid:
                    return dict(m)
        return {}

    def add_draft(self, did, conv, peer, body, subject="RE: Gauge visit"):
        self.drafts[did] = {"id": did, "isDraft": True, "conversationId": conv, "subject": subject,
                            "from": {"emailAddress": {"address": ME}},
                            "toRecipients": [{"emailAddress": {"name": "Ren Okafor", "address": peer}}],
                            "body": {"contentType": "text", "content": body},
                            "lastModifiedDateTime": "2026-03-10T15:00:00Z"}

    def create_draft(self, **kw):
        conv = kw.get("conversation_id") or ""
        did = DRAFT_ID if conv == CONV else f"AAMkDraftNew{len(self.created) + 1}=="
        peer = PEER if conv == CONV else (kw.get("to") or [OTHER])[0]
        self.created.append(dict(kw, id=did))
        self.add_draft(did, conv, peer, kw.get("body") or "", subject=kw.get("subject") or "RE: Gauge visit")
        return dict(self.drafts[did])

    def update_draft(self, mid, body, content_type="Text"):
        self.writes.append((mid, body))
        self.drafts[mid]["body"]["content"] = body
        return dict(self.drafts[mid])

    def set_draft_recipients(self, *a, **k):
        pass

    def conversation_latest_sender(self, conv):
        return PEER if conv == CONV else OTHER

    def reply_anchor(self, conv, mid, own, sender_only=False):
        return {"id": ""}                    # nothing newer: the reply stays

    def conversation_web_link(self, conv):
        return {}

    def graph_get(self, path, params=None):
        return {"value": []}


@pytest.fixture
def box(tmp_path, monkeypatch):
    import mail_privacy as mp
    import preferences as prefs
    import privacy_rules as pr
    import remote_llm as rl
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir(parents=True)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    for name in (mm.MEDIATED_VERB_ENV, do.OWNER_EDIT_ENV, do.BOT_REWRITE_ENV, "EA_DRAFT_WRITER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EA_RUN_ID", LANE_RUN)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(dc, "STORE", ea / "state" / "draft-bodies")
    monkeypatch.setattr(dc, "_now", lambda: "2026-03-10T15:00:00Z")
    monkeypatch.setattr(dc, "_is_owner", lambda: True)
    monkeypatch.setattr(do, "_is_owner", lambda: True)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(rl, "api_key", lambda: "")
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(ga, "_user_addresses", lambda: {ME})
    # What `style_profiles get` prints for every lane, and the owner's
    # whole profile with a kept contact's samples.
    monkeypatch.setattr(ab, "_style_profile", lambda addr: json.dumps({"found": True, "contact": addr,
                                                                       "view": "hosted"}))
    import style_profiles as sp
    monkeypatch.setattr(sp, "local_text", lambda addr: None)
    events = []
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(
        record=lambda action, did, verb="", ledger_ids=None, **k: events.append(
            (action, did, verb, list(ledger_ids or []))),
        known_draft_ids=lambda *a, **k: set()))
    locks = []
    monkeypatch.setattr(mm, "hold_owner_draft_lock",
                        lambda tool, verb, argv, mediated: locks.append((tool, verb, mediated)))
    g = FakeGraph()
    monkeypatch.setattr(ga, "graph", g)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()
    b = types.SimpleNamespace(ea=ea, priv=priv, tmp=tmp_path, mp=monkeypatch, g=g, events=events,
                              locks=locks, runs=[])
    _config(b)
    yield b
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


def _config(box, **more):
    import remote_llm as rl
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
           "drafting": "remote", "chat_reads": "off",
           "keep_from_frontier": {"domains": ["partner.example.net"], "addresses": [],
                                  "admissions": True}, **more}
    owner_trust.write_owner_file(box.priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


def _register(box, run_id):
    """The bot's owner-private registry of live turns: his typed message."""
    data = {run_id: {"channel": "C1", "thread_ts": "1.0", "lane": "mono", "msg_ts": "1.0",
                     "owner_typed": True, "started_at": time.time()}}
    owner_trust.write_owner_file(box.priv / item_context.INFLIGHT_FILE, json.dumps(data), mode=0o600)


def _chat(text):
    def fn(messages, **kw):
        fn.messages = messages
        fn.calls = getattr(fn, "calls", 0) + 1
        return {"content": text, "contents": [text], "latency_ms": 700}
    return fn


def _runner(box):
    """The draft verb as the writer runs it, here in this process: the real
    mail_actions entry point on the fake mailbox."""
    def run(argv, timeout):
        box.runs.append(list(argv))
        box.mp.setattr(sys, "argv", ["mail_actions.py", *argv])
        out = io.StringIO()
        with redirect_stdout(out):
            rc = ma.main()
        return rc or 0, json.loads(out.getvalue() or "{}")
    return run


def _route(box, **kw):
    kw.setdefault("runner", _runner(box))
    return ew.Route(**kw)


def _resident_text(box) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in sorted(box.ea.rglob("*")) if p.is_file())


def _leaks(*texts) -> list:
    blob = "\n".join(texts)
    return [w for w in SECRET if w in blob]


def _kept_store(box) -> dict:
    path = box.priv / dc.KEPT_FILE
    return json.loads(path.read_text()) if path.exists() else {}


# ── pinned first: an unkept thread, and the CLI as lanes call it today ──

def _brief_file(box, text=BRIEF):
    work = box.tmp / "work"
    work.mkdir(mode=0o700, exist_ok=True)
    p = work / "brief.txt"
    p.write_text(text)
    os.chmod(p, 0o600)
    return p


def _cli(box, capsys, *argv):
    box.mp.setitem(sys.modules, "graph_client", box.g)
    code = ew.main(["write", *map(str, argv)])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_an_unkept_thread_returns_the_body_as_before(box, capsys):
    """Pinned on the code before the split: the lane's call with the
    thread, the body in --out and on stdout, no draft made."""
    box.mp.setattr(ew.remote_llm, "chat", _chat(OPEN_BODY))
    out = _brief_file(box).parent / "reply-body.txt"      # the mediator's staged path
    code, stdout, err = _cli(box, capsys, "--to", OTHER, "--brief-file", _brief_file(box),
                             "--out", out, "--conversation-id", OPEN_CONV)
    assert code == 0, stdout + err
    ans = json.loads(stdout)
    assert ans == {"status": "ok", "writer": "remote", "out": str(out), "words": len(OPEN_BODY.split()),
                   "notes": "", "body": OPEN_BODY}
    assert out.read_text() == OPEN_BODY
    assert box.g.created == [] and box.events == []


def test_the_new_options_change_nothing_on_an_unkept_thread(box):
    chat = _chat(OPEN_BODY)
    out = box.tmp / "a.txt"
    plain, code = ew.write(OTHER, BRIEF, str(out), conversation_id=OPEN_CONV, graph=box.g, chat=chat)
    sent_plain = json.dumps(chat.messages)
    routed, code2 = ew.write(OTHER, BRIEF, str(box.tmp / "b.txt"), conversation_id=OPEN_CONV,
                             graph=box.g, chat=chat,
                             route=_route(box, to=OTHER, message_id=OPEN_MSG, ledger_ids=["r-1"]))
    assert code == code2 == 0 and routed["body"] == plain["body"] == OPEN_BODY
    assert json.dumps(chat.messages) == sent_plain, "the writer got the same request"
    assert box.runs == [] and (box.tmp / "b.txt").read_text() == OPEN_BODY


# ── a kept thread in a run the owner did not start ────────────────────

def test_a_kept_thread_in_a_lane_run_never_returns_the_body(box, capsys):
    box.mp.setattr(ew.remote_llm, "chat", _chat(LOCAL_BODY + "\n\n---\nNote: the adjuster wants cash."))
    box.mp.setattr(ew, "run_draft_verb", _runner(box))
    out = box.ea / "state" / "reply-body.txt"
    out.write_text("Hi Ren,\n\nAn older body about the basement.\n\nKit")   # an earlier run's
    code, stdout, err = _cli(box, capsys, "--to", PEER, "--brief-file", _brief_file(box),
                             "--out", out, "--conversation-id", CONV, "--message-id", MSG_ID,
                             "--ledger-id", "r-gauge", "--ledger-id", "r-follow")
    assert code == 0, err
    assert _leaks(stdout, err) == [], "no byte of the body or its notes on stdout or stderr"
    ans = json.loads(stdout)
    assert ans == {"status": "ok", "writer": "remote", "draft_created": True, "draft_id": DRAFT_ID,
                   "provider": "outlook", "kept": True, "ledger_ids": ["r-gauge", "r-follow"],
                   "line": "A reply to the kept message from 2026-03-09 is ready.",
                   "next": ew.KEPT_NEXT}
    assert not out.exists(), "nothing at --out, and the earlier run's file is gone"
    assert _leaks(_resident_text(box)) == [], "no resident file holds the body"
    # The draft exists, made by the draft verb a lane runs: reply-all, the
    # rows named in the journal, the capture in the owner's kept store.
    assert box.runs and box.runs[0][0] == "create-reply"
    assert f"--message-id={MSG_ID}" in box.runs[0] and f"--conversation-id={CONV}" in box.runs[0]
    made = box.g.created[0]
    assert made["reply_to_id"] == MSG_ID and made["reply_all"] is True and made["body"] == LOCAL_BODY
    assert ("created", DRAFT_ID, "create-reply", ["r-gauge", "r-follow"]) in box.events
    assert [r["body"] for r in _kept_store(box).values()] == [LOCAL_BODY]
    assert box.locks == [("mail_actions", "create-reply", False)], \
        "the verb takes the draft lock itself, as an owner-side run does"
    # The owner's record keeps what happened, the body included.
    import remote_llm as rl
    rec = rl.read(ew.STORE)[-1]
    assert rec["delivered"] == "draft" and rec["keep"] == "local" and rec["body"] == LOCAL_BODY
    assert rec["draft_id_made"] == DRAFT_ID and rec["owner_full"] is False


def test_the_newest_message_of_the_thread_is_the_target_without_a_message_id(box):
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, ledger_ids=["r-gauge"]))
    assert code == 0 and ans["draft_created"] and box.g.created[0]["reply_to_id"] == MSG_ID
    assert "body" not in ans and "notes" not in ans


def test_a_recipient_on_the_keep_list_keeps_a_new_email_owner_side(box):
    route = _route(box, to=PEER, subject="Gauge visit plan", ledger_ids=["r-plan"])
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), graph=box.g, chat=_chat(LOCAL_BODY),
                         route=route)
    assert code == 0 and ans["draft_created"] and ans["line"] == "Draft created."
    assert box.runs[0][0] == "create-draft" and f"--to={PEER}" in box.runs[0]
    assert "--subject=Gauge visit plan" in box.runs[0]
    assert not (box.tmp / "o.txt").exists()


def test_with_nowhere_to_make_the_draft_the_run_stops_before_the_model(box, capsys):
    chat = _chat(LOCAL_BODY)
    box.mp.setattr(ew.remote_llm, "chat", chat)
    code, stdout, err = _cli(box, capsys, "--to", PEER, "--brief-file", _brief_file(box),
                             "--out", box.tmp / "o.txt")
    assert code == 2 and stdout == ""
    msg = json.loads(err)["message"]
    assert "--subject" in msg and "--message-id" in msg and "--ledger-id" in msg
    assert not hasattr(chat, "calls"), "the model was not called"


def test_notes_need_and_errors_on_a_kept_thread_are_fixed_words(box):
    need = "NEED: Should the reply mention the settlement figure from the adjuster?"
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=_chat(need), route=_route(box, to=PEER, message_id=MSG_ID))
    assert code == 4 and ans == {"status": "fallback", "reason": ew.KEPT_REASONS["need"],
                                 "need": ew.KEPT_NEED}
    import remote_llm as rl
    assert "settlement" in rl.read(ew.STORE)[-1]["need"], "the question stays in the owner's record"

    def broken(messages, **kw):
        raise rl.RemoteLLMError("upstream echoed: the adjuster and the basement")
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=broken, route=_route(box, to=PEER, message_id=MSG_ID))
    assert code == 4 and ans == {"status": "fallback", "reason": ew.KEPT_REASONS["error"]}
    assert box.runs == []


def test_a_kept_thread_while_the_model_loads_gets_fixed_words_and_nothing_else(box):
    """The owner's own model is loading: the writer answers at once with a
    fallback in fixed words. No body, no draft, nothing at --out; the lane
    falls back to its hosted author, which reads the thread only at the level
    the keep rules give it, as for any other fallback."""
    import remote_llm as rl
    asked = []

    def loading(messages, **kw):
        asked.append(json.dumps(messages))
        raise rl.ModelLoadingError(2e9 + 200, now=2e9, sent=False)
    out = box.tmp / "o.txt"
    ans, code = ew.write(PEER, BRIEF, str(out), conversation_id=CONV, graph=box.g, chat=loading,
                         route=_route(box, to=PEER, message_id=MSG_ID))
    assert code == 4 and ans == {"status": "fallback", "reason": ew.KEPT_REASONS["loading"]}
    assert len(asked) == 1 and box.runs == [] and box.g.created == [] and not out.exists()
    assert _leaks(json.dumps(ans), _resident_text(box)) == []
    assert rl.read(ew.STORE)[-1]["status"] == "loading"
    # On an open thread the reason is the plain line, minutes included.
    ans, code = ew.write(OTHER, BRIEF, str(box.tmp / "p.txt"), conversation_id=OPEN_CONV, graph=box.g,
                         chat=loading)
    assert code == 4 and ans["reason"] == "remote failed: your own model is loading, about 4 minutes"


def test_a_draft_verb_that_refuses_is_passed_on_without_the_body(box):
    def refuse(argv, timeout):
        return 0, {"status": "needs_owner", "reason": "the thread is kept on the owner's own model",
                   "id": ""}
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, runner=refuse))
    assert code == 0 and ans["draft_created"] is False and ans["status"] == "needs_owner"
    assert ans["next"] == ew.KEPT_REFUSED_NEXT["needs_owner"] and _leaks(json.dumps(ans)) == []

    def fail(argv, timeout):
        return 1, {"error": "Graph 504 while creating the reply"}
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, runner=fail))
    assert code == 4 and ans == {"status": "fallback", "reason": ew.KEPT_REASONS["draft"]}


def test_a_codex_ghost_records_the_draft_with_no_body(box):
    import codex_harness
    got = []
    box.mp.setenv("EA_RUN_ID", "cron-ghost-codex-chat-1")
    box.mp.setattr(codex_harness, "ghost_answer",
                   lambda tool, verb, argv, run_id, body="": got.append((tool, verb, argv, body))
                   or {"status": "draft_created", "id": "ghostdraft-1", "ghost": True})
    ans, code = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                         chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, message_id=MSG_ID))
    assert code == 0 and ans["draft_id"] == "ghostdraft-1" and ans["ghost"] is True
    assert got[0][:2] == ("mail_actions", "create-reply") and got[0][3] == ""
    assert box.runs == [] and box.g.created == [], "a ghost makes no real draft"


# ── the owner's own turn ──────────────────────────────────────────────

def test_a_turn_the_owner_started_with_chat_reads_full_gets_the_body(box):
    _config(box, chat_reads="full")
    _register(box, OWNER_RUN)
    box.mp.setenv("EA_RUN_ID", OWNER_RUN)
    out = box.tmp / "o.txt"
    ans, code = ew.write(PEER, BRIEF, str(out), conversation_id=CONV, graph=box.g,
                         chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, message_id=MSG_ID))
    assert code == 0 and ans["body"] == LOCAL_BODY and out.read_text() == LOCAL_BODY
    assert box.runs == []


def test_his_turn_with_chat_reads_off_and_a_lane_run_with_it_full_stay_strict(box):
    _register(box, OWNER_RUN)
    box.mp.setenv("EA_RUN_ID", OWNER_RUN)          # his turn, chat_reads off
    ans, _ = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                      chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, message_id=MSG_ID))
    assert ans["draft_created"] and "body" not in ans
    _config(box, chat_reads="full")
    box.mp.setenv("EA_RUN_ID", LANE_RUN)           # not in his registry
    ans, _ = ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g,
                      chat=_chat(LOCAL_BODY), route=_route(box, to=PEER, message_id=MSG_ID))
    assert ans["draft_created"] and "body" not in ans


# ── a revision ────────────────────────────────────────────────────────

def test_a_revision_on_a_kept_thread_is_applied_owner_side(box):
    box.g.add_draft(DRAFT_ID, CONV, PEER, "Hi Ren,\n\nThursday works.\n\nKit")
    revised = LOCAL_BODY.replace("Thursday", "Friday")
    ans, code = ew.write(PEER, "SAY: make it Friday.", str(box.tmp / "o.txt"), draft_id=DRAFT_ID,
                         graph=box.g, chat=_chat(revised),
                         route=_route(box, to=PEER, ledger_ids=["r-gauge"]))
    assert code == 0 and ans["draft_created"] and ans["draft_id"] == DRAFT_ID
    assert box.runs[0][0] == "update-draft" and f"--draft-id={DRAFT_ID}" in box.runs[0]
    assert box.g.writes == [(DRAFT_ID, revised)] and _leaks(json.dumps(ans)) == []
    assert not (box.tmp / "o.txt").exists()
    # His own turn with chat_reads full: the revised body comes back.
    _config(box, chat_reads="full")
    _register(box, OWNER_RUN)
    box.mp.setenv("EA_RUN_ID", OWNER_RUN)
    ans, code = ew.write(PEER, "SAY: make it Friday.", str(box.tmp / "p.txt"), draft_id=DRAFT_ID,
                         graph=box.g, chat=_chat(revised), route=_route(box, to=PEER))
    assert code == 0 and ans["body"] == revised and len(box.runs) == 1


# ── what goes into a body for a hosted lane ───────────────────────────

def test_a_body_for_a_hosted_lane_is_written_without_kept_style_samples(box):
    import style_profiles as sp
    box.mp.setattr(sp, "local_text", lambda addr: json.dumps({"contact": addr, "view": "owner",
                                                              "recent_examples": ["kept sample"]}))
    chat = _chat(OPEN_BODY)
    ew.write(OTHER, BRIEF, str(box.tmp / "o.txt"), conversation_id=OPEN_CONV, graph=box.g, chat=chat,
             route=_route(box, to=OTHER, message_id=OPEN_MSG))
    assert '"view": "hosted"' in chat.messages[0]["content"]
    assert "kept sample" not in json.dumps(chat.messages)
    # The body stays here (a kept thread) or goes to his own full turn: the
    # owner's whole profile.
    ew.write(PEER, BRIEF, str(box.tmp / "o.txt"), conversation_id=CONV, graph=box.g, chat=chat,
             route=_route(box, to=PEER, message_id=MSG_ID))
    assert "kept sample" in json.dumps(chat.messages)


def test_the_owners_emails_a_keep_decision_keeps_stay_out_of_a_body_for_a_hosted_lane(box):
    import sent_index
    _config(box, voice_examples="on")
    found = [{"id": "s1", "conversation_id": "conv-a", "sent_at": "2026-02-01", "subject": "Survey",
              "text": "The survey is on.", "words": 30, "recipients": [OTHER], "score": 0.9},
             {"id": "s2", "conversation_id": "conv-b", "sent_at": "2026-02-02", "subject": "Claim",
              "text": "About the basement claim.", "words": 30, "recipients": [PEER], "score": 0.8}]
    box.mp.setattr(sent_index, "examples", lambda *a, **k: list(found))
    box.mp.setattr(sent_index, "render", lambda xs, counts=True: "\n".join(x["text"] for x in xs))
    chat = _chat(OPEN_BODY)
    ew.write(OTHER, BRIEF, str(box.tmp / "o.txt"), conversation_id=OPEN_CONV, graph=box.g, chat=chat,
             route=_route(box, to=OTHER, message_id=OPEN_MSG))
    sent = json.dumps(chat.messages)
    assert "The survey is on." in sent and "basement" not in sent


# ── the pieces ────────────────────────────────────────────────────────

def test_the_line_names_no_more_than_the_level_lets_a_hosted_reader_see():
    line = ew.confirmation_line
    assert line("local", "create-reply", who="Ren Okafor", subject="RE: Gauge", day="2026-03-09") \
        == "A reply to the kept message from 2026-03-09 is ready."
    assert line("facts", "create-reply", who="Ren Okafor", subject="RE: Gauge", day="2026-03-09") \
        == "A reply to the kept message from Ren Okafor on 2026-03-09 is ready: Gauge."
    assert line("summary", "create-reply", who="Ren Okafor", subject="RE: Gauge") \
        == "Draft created to Ren Okafor re: Gauge."
    assert line("summary", "update-draft", who="Ren Okafor", subject="Gauge") \
        == "Draft revised to Ren Okafor re: Gauge."
    assert line("local", "create-draft", who=PEER, subject="Plan") == "Draft created."
    assert line("facts", "create-draft", who=PEER, subject="Plan|<x>") == f"Draft created to {PEER} re: Plan x."


def test_the_draft_verb_runs_as_a_lanes_request_with_no_owner_claim(box, monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen.update(cmd=cmd, env=kw["env"], timeout=kw["timeout"])
        return types.SimpleNamespace(returncode=0, stdout=json.dumps({"status": "reply_draft_created",
                                                                      "id": DRAFT_ID}), stderr="")
    for k in ("EA_MEDIATED_VERB", "EA_DRAFT_OWNER_EDIT", "EA_DRAFT_BOT_REWRITE", "EA_DRAFT_WRITER",
              "EA_FORCE_MEDIATE"):
        monkeypatch.setenv(k, "1")
    monkeypatch.setattr(ew.subprocess, "run", run)
    code, out = ew.run_draft_verb(["create-reply", "--provider=outlook", "--message-id=--force"], 30)
    assert code == 0 and out["id"] == DRAFT_ID
    assert seen["cmd"][1].endswith("preprocessor/mail_actions.py")
    assert seen["cmd"][2:] == ["create-reply", "--provider=outlook", "--message-id=--force"]
    assert not set(ew._LANE_DROPS) & set(seen["env"]) and seen["env"]["EA_RUN_ID"] == LANE_RUN
    # Every value rides attached to its flag.
    r = ew.Route(to=PEER, message_id=MSG_ID, ledger_ids=["r-1"], active=True, owner_full=False)
    verb, opts = r.plan("")
    assert r._argv(verb, opts) == ["create-reply", "--provider=outlook", f"--message-id={MSG_ID}",
                                   "--ledger-id=r-1"]


def test_bad_row_ids_and_cc_are_refused(box, capsys):
    for flag, value in (("--ledger-id", "-x;rm"), ("--cc", "not an address")):
        code, stdout, err = _cli(box, capsys, "--to", PEER, "--brief-file", _brief_file(box),
                                 "--out", box.tmp / "o.txt", f"{flag}={value}")
        assert code == 2 and flag in json.loads(err)["message"]


def test_the_resident_side_drops_an_earlier_runs_body_and_only_its_own_file(tmp_path):
    f = tmp_path / "reply-body.txt"
    f.write_text("old body")
    assert ew.drop_stale_out(str(f)) is True and not f.exists()
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep me")
    link = tmp_path / "link.txt"
    link.symlink_to(target)
    assert ew.drop_stale_out(str(link)) is False and target.read_text() == "keep me"
    assert ew.drop_stale_out(str(tmp_path / "none.txt")) is False
    assert ew._out_arg(["write", "--out", "/s/a.txt"]) == "/s/a.txt"
    assert ew._out_arg(["write", "--out=/s/b.txt"]) == "/s/b.txt"


def test_the_bots_sweep_takes_every_old_body_and_brief_from_the_residents_state(tmp_path):
    src = bot_source.text()
    start = src.index("STALE_BODY_S = ")
    end = src.index("def _tools_block(")
    state = tmp_path / "state"
    state.mkdir()
    ns = {"EA_DIR": tmp_path, "time": time, "os": os}
    exec(compile(src[start:end], "bot[purge]", "exec"), ns)
    old = time.time() - 2 * 3600
    for name in ("reply-body.txt", "reply-body-17-1.txt", "reply-body-17-1.brief.txt", "sched-brief.txt"):
        (state / name).write_text("x")
        os.utime(state / name, (old, old))
    (state / "reply-body-fresh.txt").write_text("x")
    assert ns["_purge_stale_bodies"]() == 3
    assert sorted(p.name for p in state.iterdir()) == ["reply-body-fresh.txt", "sched-brief.txt"]


def test_the_draft_turns_keep_level_asks_the_shared_check(monkeypatch):
    src = bot_source.text()
    start, end = src.index("def _reply_keep_level("), src.index("def _reply_kept_context(")
    fake = types.SimpleNamespace(label_level=lambda r: "facts" if r.get("kept") else "full",
                                 levels=lambda rows, key: {"row": "local"})
    monkeypatch.setitem(sys.modules, "keep_gate", fake)
    ns = {"log": types.SimpleNamespace(warning=lambda *a: None)}
    exec(compile(src[start:end], "bot[keep]", "exec"), ns)
    level = ns["_reply_keep_level"]
    assert level({"id": "r1"}) == "full" and level({"id": "r1", "kept": True}) == "facts"
    assert level({"id": "r1", "conversation_id": "c1"}) == "local", "a row from mail asks the records"
    assert level({"id": "r1", "from": "kim@example.net"}) == "local", "a row with a sender asks the rules"

    def broken(rows, key):
        raise RuntimeError("records unreadable")
    fake.levels = broken
    assert level({"id": "r1", "message_id": "m1"}) == "local", "fails closed for mail"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
