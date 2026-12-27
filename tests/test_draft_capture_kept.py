"""A draft body for a thread kept from hosted models stays out of the
shared draft store (draft_capture.py).

The draft verbs run owner-side (the mail mediator's child), and the local
writer there may have read kept mail in full, so its body can restate what
the mail said. In an owner process capture() asks the draft's keep level
(the one decision: mail_privacy.row_decision through style_profiles._Keep,
the thread and every recipient included); below `full` the capture goes to
the owner-private store and the resident's store keeps no body. A body of
unknown writer counts as the local writer's. Owner processes still pair,
count and recognize it. An unkept thread is unchanged. The owner's sweep
moves out what the shared store already holds of a kept thread.

Made-up people, ids and words only; nothing reaches Graph, a model or the
real private directory."""
import io
import json
import sys
import types
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_capture as dc  # noqa: E402
import draft_owner as do  # noqa: E402
import graph_actions as ga  # noqa: E402
import mail_actions as ma  # noqa: E402
import mail_mediation as mm  # noqa: E402
import owner_trust  # noqa: E402
import resident_io  # noqa: E402

ME = "owner@example.edu"
PEER = "ren.okafor@partner.example.net"
OTHER = "sam.ito@river.example.org"
DRAFT_ID = "AAMkDraftKept=="
MSG_ID = "AAMkInboundKept=="
CONV = "conv-kept-gauge"
OPEN_CONV = "conv-open-bridge"
# What a local writer that read the kept mail might write: none of these
# words may land in the resident's space.
LOCAL_BODY = ("Hi Ren,\n\nThanks for the note about the settlement offer and the flooded "
              "basement claim. I can confirm the adjuster visit on Thursday and will bring "
              "the signed release form.\n\nBest, Kit")
SECRET = ("settlement", "basement", "adjuster")
OPEN_BODY = ("Hi Sam,\n\nThe bridge survey works on Friday morning. I will bring the "
             "level and the spare tripod, and we can start at the east end.\n\nBest, Kit")


class FakeGraph:
    class AmbiguousReplyTarget(Exception):
        pass

    def __init__(self):
        self.made = 0

    def _msg(self, did, conv, peer, body):
        return {"id": did, "isDraft": True, "conversationId": conv, "subject": "RE: Visit",
                "from": {"emailAddress": {"address": ME}},
                "toRecipients": [{"emailAddress": {"address": peer}}],
                "body": {"contentType": "text", "content": body}}

    def get_message_full(self, mid):
        conv, peer = (CONV, PEER) if "Kept" in mid else (OPEN_CONV, OTHER)
        return {"id": mid, "conversationId": conv, "subject": "Visit",
                "from": {"emailAddress": {"address": peer}},
                "toRecipients": [{"emailAddress": {"address": ME}}],
                "body": {"contentType": "text", "content": "Can you confirm Thursday?"}}

    def conversation_latest_sender(self, conv):
        return PEER

    def reply_anchor(self, conv, mid, own, sender_only=False):
        return {"id": ""}                    # nothing newer: the reply stays

    def graph_get(self, path, params=None):
        return {"value": []}

    def create_draft(self, **kw):
        self.made += 1
        conv = kw.get("conversation_id") or CONV
        peer = PEER if conv == CONV else OTHER
        did = DRAFT_ID if conv == CONV else f"AAMkDraftOpen{self.made}=="
        return self._msg(did, conv, peer, kw.get("body") or "")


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
    for name in ("EA_RUN_ID", mm.MEDIATED_VERB_ENV, do.OWNER_EDIT_ENV, do.BOT_REWRITE_ENV,
                 "EA_DRAFT_WRITER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(dc, "STORE", ea / "state" / "draft-bodies")
    monkeypatch.setattr(dc, "_now", lambda: "2026-03-10T15:00:00Z")
    monkeypatch.setattr(dc, "_is_owner", lambda: True)
    monkeypatch.setattr(do, "_is_owner", lambda: True)
    # The keep rules as the owner's process reads them: the partner's
    # domain is on the keep list.
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(rl, "api_key", lambda: "")
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
           "keep_from_frontier": {"domains": ["partner.example.net"], "addresses": [],
                                  "admissions": True}}
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(
        record=lambda *a, **k: None, known_draft_ids=lambda *a, **k: set()))
    g = FakeGraph()
    monkeypatch.setattr(ga, "graph", g)
    yield types.SimpleNamespace(ea=ea, priv=priv, tmp=tmp_path, mp=monkeypatch, g=g)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


def _resident_text(box) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in sorted(box.ea.rglob("*")) if p.is_file())


def _kept(box) -> dict:
    path = box.priv / dc.KEPT_FILE
    return json.loads(path.read_text()) if path.exists() else {}


def _reply(box, body, msg_id=MSG_ID, conv=CONV):
    f = box.tmp / "body.txt"
    f.write_text(body, encoding="utf-8")
    out = io.StringIO()
    with redirect_stdout(out):
        ga.run_verb(ga.build_parser().parse_args(
            ["create-reply", "--message-id", msg_id, "--conversation-id", conv, "--body", "x",
             "--body-file", str(f)]))
    return json.loads(out.getvalue())


def _sent(text, conv=CONV, peer=PEER, when="2026-03-10T17:00:00Z"):
    return {"id": "s-1", "conversationId": conv, "sentDateTime": when, "subject": "RE: Visit",
            "from": {"emailAddress": {"address": ME}},
            "toRecipients": [{"emailAddress": {"address": peer}}],
            "body": {"contentType": "text", "content": text}}


# ── pinned first: a thread nobody keeps ───────────────────────────────

def test_an_unkept_thread_is_captured_in_the_shared_store_as_before(box):
    got = _reply(box, OPEN_BODY, msg_id="AAMkInboundOpen==", conv=OPEN_CONV)
    assert got["status"] == "reply_draft_created"
    recs = dc.load_all()
    assert len(recs) == 1 and recs[0]["body"] == OPEN_BODY and recs[0]["conversation_id"] == OPEN_CONV
    assert "keep" not in recs[0] and "writer" not in recs[0]
    assert "bridge survey" in _resident_text(box) and _kept(box) == {}


def test_a_draft_is_the_owners_own_writing_whoever_wrote_down_that_it_is_one(box):
    """The applicant words count in a sender's mail, never in his draft,
    also where the mail service's answer does not say `isDraft`."""
    import institution
    import privacy_rules as pr
    box.mp.setattr(institution, "owner_addresses", lambda *a, **k: {ME})
    pr.reset()
    words = ("I am a prospective PhD student and I am seeking PhD positions in your lab. That is how "
             "the notes for the open day begin, and I would like you to read them before Friday.")
    to = [{"emailAddress": {"address": OTHER}}]
    body = {"contentType": "text", "content": words}
    assert dc.keep_level({"conversationId": OPEN_CONV, "toRecipients": to, "body": body}) == "full"
    msg = {"from": {"emailAddress": {"address": ME}}, "toRecipients": to, "body": body}
    dc.capture("d-open", words, conversation_id=OPEN_CONV, subject="Open day", msg=msg)
    assert [r["body"] for r in dc.load_all()] == [words] and _kept(box) == {}


def test_a_resident_process_captures_as_before(box):
    box.mp.setattr(dc, "_is_owner", lambda: False)
    dc.capture(DRAFT_ID, LOCAL_BODY, verb="create-reply", conversation_id=CONV,
               subject="RE: Visit", to=[PEER])
    assert dc.load_all()[0]["body"] == LOCAL_BODY and _kept(box) == {}


# ── a kept thread ─────────────────────────────────────────────────────

def test_the_local_writers_draft_on_a_kept_thread_stays_owner_side(box):
    box.mp.setenv("EA_DRAFT_WRITER", "local")      # the remote briefing's own create-reply
    got = _reply(box, LOCAL_BODY)
    assert got["status"] == "reply_draft_created" and got["id"] == DRAFT_ID
    assert not any(w in _resident_text(box) for w in SECRET)
    kept = list(_kept(box).values())
    assert len(kept) == 1 and kept[0]["body"] == LOCAL_BODY
    assert kept[0]["keep"] == "local" and kept[0]["writer"] == "local"
    assert (box.priv / dc.KEPT_FILE).stat().st_mode & 0o077 == 0


def test_an_unknown_writer_on_a_kept_thread_is_the_strict_case(box):
    """A resident's request through the mediator: the writer's marker is
    dropped there, so the body may be the local writer's."""
    f = box.tmp / "lane.txt"
    f.write_text(LOCAL_BODY, encoding="utf-8")
    box.mp.setenv(mm.MEDIATED_VERB_ENV, "create-reply")
    box.mp.setenv("EA_DRAFT_WRITER", "local")
    box.mp.setattr(sys, "argv", ["mail_actions.py", "create-reply", "--provider", "outlook",
                                 "--message-id", MSG_ID, "--conversation-id", CONV,
                                 "--body-file", str(f)])
    with redirect_stdout(io.StringIO()):
        assert ma.main() == 0
    kept = list(_kept(box).values())
    assert len(kept) == 1 and kept[0]["writer"] == "unknown"
    assert not any(w in _resident_text(box) for w in SECRET)


def test_a_hosted_lanes_own_body_on_a_kept_thread_goes_owner_side_too(box):
    """Its own body only restates the record it was given, but nothing in
    the request can prove that, so it is handled as the strict case; every
    reader that needs it runs owner-side and still finds it."""
    hosted = ("Hi Ren,\n\nThanks for your message. Thursday works for the visit and I will "
              "bring what we discussed. Talk soon.\n\nBest, Kit")
    _reply(box, hosted)
    assert [r["body"] for r in _kept(box).values()] == [hosted]
    assert "Thursday works for the visit" not in _resident_text(box)
    assert dc.load_all()[0]["body"] == hosted


def test_owner_side_readers_still_pair_count_and_recognize_it(box):
    import draft_backtest
    import ea_written
    import style_analysis as sa
    box.mp.setenv("EA_DRAFT_WRITER", "local")
    _reply(box, LOCAL_BODY)
    sent = LOCAL_BODY.replace("Thursday", "Thursday at ten")
    pairs = dc.pair_with_sent([_sent(sent)])
    assert len(pairs) == 1 and pairs[0]["draft_id"] == DRAFT_ID
    box.mp.setattr(dc, "purge", lambda *a, **k: 0)
    assert sa.harvest_edits([_sent(sent)])["pairs"] == 1
    assert ea_written.load(box.priv).is_ea_written(sent, CONV, "2026-03-10T17:00:00Z"), \
        "his sent mail is not taken for his own voice"
    assert DRAFT_ID in draft_backtest._captured()
    assert dc.ids_for_conversation(CONV) == {DRAFT_ID}, "create-reply's provenance check"
    # A resident process sees none of it.
    box.mp.setattr(dc, "_is_owner", lambda: False)
    assert dc.load_all() == [] and dc.ids_for_conversation(CONV) == set()


def test_the_ghost_weeks_hosted_judge_gets_no_kept_capture(box):
    import ghost_week
    _reply(box, LOCAL_BODY)
    _reply(box, OPEN_BODY, msg_id="AAMkInboundOpen==", conv=OPEN_CONV)
    got = ghost_week._draft_bodies([DRAFT_ID, "AAMkDraftOpen2=="])
    assert [d["body"] for d in got] == [OPEN_BODY]


def test_purge_and_drop_cover_the_owner_store(box):
    _reply(box, LOCAL_BODY)
    assert dc.purge(days=10_000) == 0 and len(_kept(box)) == 1
    dc.drop(DRAFT_ID)
    assert _kept(box) == {}
    _reply(box, LOCAL_BODY)
    assert dc.purge(days=0) == 1 and _kept(box) == {}


# ── the sweep ─────────────────────────────────────────────────────────

def test_the_owners_sweep_moves_out_what_the_shared_store_holds_of_a_kept_thread(box):
    # As the store stood before: captures written with no keep check.
    box.mp.setattr(dc, "_is_owner", lambda: False)
    dc.capture(DRAFT_ID, LOCAL_BODY, verb="create-reply", conversation_id=CONV,
               subject="RE: Visit", to=[PEER])
    dc.capture("AAMkDraftOpen9==", OPEN_BODY, verb="create-reply", conversation_id=OPEN_CONV,
               subject="RE: Survey", to=[OTHER])
    assert any(w in _resident_text(box) for w in SECRET)
    box.mp.setattr(dc, "_is_owner", lambda: True)
    assert dc.sweep_kept() == 1
    assert not any(w in _resident_text(box) for w in SECRET)
    assert "bridge survey" in _resident_text(box), "an unkept thread stays where it was"
    kept = list(_kept(box).values())
    assert len(kept) == 1 and kept[0]["draft_id"] == DRAFT_ID and kept[0]["keep"] == "local"
    assert kept[0]["captured_at"] == "2026-03-10T15:00:00Z" and kept[0]["writer"] == "unknown"
    assert {r["draft_id"] for r in dc.load_all()} == {DRAFT_ID, "AAMkDraftOpen9=="}
    assert dc.sweep_kept() == 0, "a second pass finds nothing"


def test_the_sweep_does_nothing_in_a_resident_process(box):
    box.mp.setattr(dc, "_is_owner", lambda: False)
    dc.capture(DRAFT_ID, LOCAL_BODY, verb="create-reply", conversation_id=CONV,
               subject="RE: Visit", to=[PEER])
    assert dc.sweep_kept() == 0 and any(w in _resident_text(box) for w in SECRET)


def test_the_style_profiles_owner_pass_runs_the_sweep(box):
    import style_profiles as sp
    box.mp.setattr(dc, "_is_owner", lambda: False)
    dc.capture(DRAFT_ID, LOCAL_BODY, verb="create-reply", conversation_id=CONV,
               subject="RE: Visit", to=[PEER])
    box.mp.setattr(dc, "_is_owner", lambda: True)
    box.mp.setattr(sp, "_owner", lambda: True)
    box.mp.setattr(sp, "_kept_connect", lambda create=False: None)
    box.mp.setattr(sp, "DB_PATH", box.tmp / "style.db")
    got = sp.update_from_messages([], db_path=box.tmp / "style.db",
                                  matcher=types.SimpleNamespace(available=True,
                                                                is_ea_written=lambda *a: False))
    assert got["kept_drafts_moved"] == 1
    assert not any(w in _resident_text(box) for w in SECRET)
