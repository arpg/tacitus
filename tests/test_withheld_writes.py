"""What the scheduling backstop's withhold leaves behind.

A write that code refused or that failed did not happen: the backstop
reads it as not made, with its status, and the undo, the code reply and
the counts never treat it as written (sched_agent.NOT_WRITTEN, one list
taken from the verbs' own answers). A withheld turn that revised a draft
that already existed puts the draft's earlier text back, from the
owner's own record of it before the revision (draft_events.keep_before,
graph_actions restore-draft), and its Send card is drawn again from that
text; when the earlier text was not kept, the card loses its Send button
with a plain line. A draft the turn made is deleted as before.

Made-up people, ids and words only; nothing reaches Graph, a model or the
real private directory."""
import io
import json
import re
import sys
import time
import types
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT))
import draft_capture as dc  # noqa: E402
import draft_events as de  # noqa: E402
import draft_owner as do  # noqa: E402
import graph_actions as ga  # noqa: E402
import mail_mediation as mm  # noqa: E402
import owner_trust  # noqa: E402
import resident_io  # noqa: E402
import sched_agent as sa  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
ME = "owner@example.edu"
PEER = "sam.lind@partner.example.net"
DRAFT_ID = "AAMkDraftOne=="
MSG_ID = "AAMkInbound=="
CONV = "conv-field-trip"
EARLIER = ("<html><head></head><body><div>Hi Sam,</div><div><br></div><div>The field trip plan "
           "looks good to me. I will bring the maps and the spare boots.</div><div><br></div>"
           "<div>Best, Kit</div><hr><div id=\"divRplyFwdMsg\"><b>From:</b> Sam</div>"
           "<div>Here is the plan for the field trip.</div></body></html>")
LANE = ("Hi Sam,\n\nThe plan works. I will bring the maps, the spare boots and the long rope "
        "for the river crossing.\n\nBest, Kit")
HIS = "Sam, the plan is fine. Skip the rope this time and bring two extra maps.\n\nKit"
RUN = "18c2f0a1b2c-0123456789ab"
OTHER_RUN = "18c2f0a1b2d-ba9876543210"


# ── the one list ─────────────────────────────────────────────────────

def _fn_src(src: str, name: str) -> str:
    start = src.index(f"\ndef {name}(")
    end = src.index("\ndef ", start + 1)
    return src[start:end]


def _statuses(text: str) -> set:
    return set(re.findall(r'"status":\s*"([a-z_]+)"', text))


# What the write verbs answer when they wrote something.
WRITTEN = {"reply_draft_created", "draft_created", "reused_existing_draft", "updated",
           "hold_cleared", "staged", "created", "deleted", "ok"}


def test_the_not_written_list_is_every_answer_of_the_write_verbs_that_wrote_nothing():
    """Read from the code of every verb a scheduling turn writes through:
    each answer is either a write or on the list, and every entry on the
    list is an answer some verb gives."""
    ga_src = (ROOT / "preprocessor" / "graph_actions.py").read_text()
    found = set()
    for name in ("cmd_create_reply", "cmd_create_draft", "cmd_update_draft", "cmd_clear_hold"):
        found |= _statuses(_fn_src(ga_src, name))
    found |= _statuses(_fn_src((ROOT / "preprocessor" / "offer_check.py").read_text(), "refusal"))
    found |= _statuses(_fn_src((ROOT / "preprocessor" / "graph_client.py").read_text(), "clear_hold"))
    found |= _statuses(_fn_src((ROOT / "preprocessor" / "mail_actions.py").read_text(), "cmd_delegated"))
    found |= _statuses(_fn_src((ROOT / "preprocessor" / "sched_agent.py").read_text(), "live_write"))
    found |= _statuses((ROOT / "preprocessor" / "mail_mediator.py").read_text())
    cal = (ROOT / "preprocessor" / "google_calendar_client.py").read_text()
    found |= {s for s in _statuses(cal) if s in ("created", "updated", "deleted")}
    found.add(do.STATUS)                         # draft_owner.answer, by its constant
    assert "owner_edited" == do.STATUS
    assert found - WRITTEN - set(sa.NOT_WRITTEN) == set(), "an answer that is neither a write nor listed"
    assert set(sa.NOT_WRITTEN) <= found, "a listed answer no verb gives"
    assert {"needs_owner", "owner_edited", "skipped", "refused", "error"} <= set(sa.NOT_WRITTEN)


@pytest.mark.parametrize("status", sa.NOT_WRITTEN)
def test_a_write_that_was_not_made_reads_as_not_made_everywhere(status, monkeypatch):
    monkeypatch.setattr(sa, "owner_word_lines", lambda job, turn: "(none)")
    turn = {"reply": "I drafted the reply.", "writes": [
        {"tool": "create-reply", "args": {"message_id": "m1", "conversation_id": CONV, "body": "Tuesday works."},
         "executed": True, "result": status, "ids": {}},
        {"tool": "update-draft", "args": {"draft_id": DRAFT_ID, "body": "Tuesday then."},
         "executed": True, "result": status, "ids": {}}]}
    wrote = sa._backstop_material({}, turn, [])["writes"]
    assert f"### create-reply -> {status}: {sa.BACKSTOP_NOT_MADE}" in wrote
    assert f"### update-draft -> {status}: {sa.BACKSTOP_NOT_MADE}" in wrote
    assert not sa._wrote_something(turn) and sa._tried_a_write(turn)
    assert "I drafted" not in sa.fallback_reply(turn)

    def never(*a, **k):
        raise AssertionError("nothing to undo")
    assert sa.withdraw_writes(turn, {"run_id": RUN}, runner=never, remover=never, restorer=never) == []
    # a made write beside it reads as it always did
    made = dict(turn["writes"][0], result="reply_draft_created", ids={"id": "d1"})
    assert f"### create-reply -> reply_draft_created\n" in sa._backstop_material({}, {"writes": [made]}, [])["writes"]
    assert "NOT MADE" in sa.BACKSTOP_PROMPT and "tells the user the truth" in sa.BACKSTOP_PROMPT


def test_a_live_turn_whose_draft_the_gate_refused_is_still_reviewed(monkeypatch, tmp_path):
    import remote_llm as rl
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "config", lambda: {"endpoint": "https://example.invalid/v1", "model": "m",
                                               "mail": "off", "scheduling": "enforce"})
    monkeypatch.setattr(sa, "build_prompt", lambda job: ([{"role": "user", "content": "t"}], None))
    monkeypatch.setattr(sa, "backstop_model", lambda: "opus")
    monkeypatch.setattr(sa, "owner_word_lines", lambda job, turn: "(none)")
    script = [{"action": "create-reply", "args_json": json.dumps({"message_id": "m1", "conversation_id": CONV,
                                                                   "body": "Tuesday works."}), "note": "n"},
              {"action": "create-draft", "args_json": json.dumps({"to": PEER, "subject": "Trip",
                                                                   "body": "Tuesday works."}), "note": "n"},
              {"action": "reply", "args_json": json.dumps({"text": "I drafted the reply."}), "note": "n"}]
    answers = {"create-reply": {"status": "needs_owner", "reason": "the owner said no reply on this thread"},
               "create-draft": {"error": "no such mailbox"}}

    def runner(cmd, timeout=0):
        return 0, json.dumps(answers[cmd[cmd.index("python3") + 2]]), ""
    seen = []

    def judge(prompt, schema, model):
        seen.append(prompt)
        return {"verdict": "withhold", "issues": [{"kind": "content", "detail": "No draft was made."}],
                "note": "n"}, {"cost_usd": 0.0}
    turn = sa.run_live({"run_id": "proactive-1a2b-abc", "thread_ts": "t1", "user_msg": "find a time"},
                       chat=lambda messages, **kw: (script.pop(0), {"latency_ms": 5}), runner=runner,
                       writer=lambda *a, **k: (0, "", ""), judge=judge, validate=False)
    assert [w["result"] for w in turn["writes"]] == ["needs_owner", "error"]   # an answer with only an error
    (prompt,) = seen
    assert f"### create-reply -> needs_owner: {sa.BACKSTOP_NOT_MADE}" in prompt
    assert f"### create-draft -> error: {sa.BACKSTOP_NOT_MADE}" in prompt
    assert turn["fallback"] == "claude" and turn["withdrawn"] == []


# ── the text before a revision, kept and put back ────────────────────

class FakeGraph:
    """One inbound message and one draft on its thread."""

    class AmbiguousReplyTarget(Exception):
        pass

    def __init__(self):
        self.drafts = {}
        self.set_bodies = []

    def add_draft(self, did, body, content_type="html"):
        self.drafts[did] = {"id": did, "isDraft": True, "conversationId": CONV, "subject": "RE: Field trip",
                            "from": {"emailAddress": {"address": ME}},
                            "toRecipients": [{"emailAddress": {"address": PEER}}],
                            "body": {"contentType": content_type, "content": body},
                            "lastModifiedDateTime": "2026-03-10T15:00:00Z"}

    def body(self, did=DRAFT_ID):
        return self.drafts[did]["body"]["content"]

    def update_draft(self, mid, body, content_type="Text"):
        self.drafts[mid]["body"] = {"contentType": content_type.lower(), "content": body}
        return dict(self.drafts[mid])

    def set_draft_body(self, mid, content, content_type="HTML"):
        self.set_bodies.append((mid, content, content_type))
        self.drafts[mid]["body"] = {"contentType": content_type.lower(), "content": content}
        return dict(self.drafts[mid])

    def set_draft_recipients(self, *a, **k):
        pass

    def get_message_full(self, mid):
        if mid in self.drafts:
            return json.loads(json.dumps(self.drafts[mid]))
        return {"id": mid, "isDraft": False, "conversationId": CONV, "subject": "Field trip",
                "from": {"emailAddress": {"address": PEER}},
                "toRecipients": [{"emailAddress": {"address": ME}}],
                "body": {"contentType": "text", "content": "Here is the plan for the field trip."}}

    def conversation_latest_sender(self, conv):
        return PEER

    def graph_get(self, path, params=None):
        if path == "/me/mailFolders/drafts/messages":
            return {"value": [{"id": d["id"], "lastModifiedDateTime": d["lastModifiedDateTime"]}
                              for d in self.drafts.values()]}
        return {"value": []}

    def throttle_line(self, e):
        return None

    @staticmethod
    def _split_quoted_thread(body):
        import graph_client
        return graph_client._split_quoted_thread(body)


@pytest.fixture
def box(tmp_path, monkeypatch):
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    for name in ("EA_RUN_ID", mm.MEDIATED_VERB_ENV, do.OWNER_EDIT_ENV, do.BOT_REWRITE_ENV, "EA_DRAFT_WRITER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(dc, "STORE", ea / "state" / "draft-bodies")
    monkeypatch.setattr(dc, "_is_owner", lambda: True)
    monkeypatch.setattr(dc, "keep_level", lambda msg, keep=None: "full")
    monkeypatch.setattr(do, "_is_owner", lambda: True)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(de, "_is_owner", lambda: True)
    monkeypatch.setattr(de, "JOURNAL", ea / "state" / "draft-events.jsonl")
    monkeypatch.setattr(ga, "_ea_authored_draft_ids", lambda conv: [DRAFT_ID])
    monkeypatch.setattr(ga, "_time_refusal", lambda *a, **k: None)
    g = FakeGraph()
    g.add_draft(DRAFT_ID, EARLIER)
    monkeypatch.setattr(ga, "graph", g)
    return types.SimpleNamespace(ea=ea, priv=priv, tmp=tmp_path, mp=monkeypatch, g=g)


def _run(box, argv, env=None) -> dict:
    for k, v in (env or {}).items():
        box.mp.setenv(k, v)
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            ga.run_verb(ga.build_parser().parse_args(argv))
    finally:
        for k in env or {}:
            box.mp.delenv(k, raising=False)
    text = out.getvalue().strip()
    return json.loads(text) if text else {}


def _update(box, text, run=RUN, env=None):
    f = box.tmp / "body.txt"
    f.write_text(text, encoding="utf-8")
    return _run(box, ["update-draft", "--message-id", DRAFT_ID, "--body", "x", "--body-file", str(f)],
                {"EA_RUN_ID": run, **(env or {})} if run else env)


def _restore(box, run=RUN, env=None):
    return _run(box, ["restore-draft", "--message-id", DRAFT_ID, "--run-id", run], {"EA_RUN_ID": run, **(env or {})})


def _journal() -> list:
    return [ev for _off, ev in de.read_records(0)]


def test_a_runs_revision_keeps_the_text_before_it_owner_side(box):
    assert _update(box, LANE)["status"] == "updated" and box.g.body() == LANE
    kept = de.body_before(DRAFT_ID, RUN)
    assert kept["content"] == EARLIER and kept["content_type"] == "HTML" and kept["conversation_id"] == CONV
    # the run's second revision keeps the first one's before text
    assert _update(box, LANE + " Again.")["status"] == "updated"
    assert de.body_before(DRAFT_ID, RUN)["content"] == EARLIER
    # another run keeps its own
    assert _update(box, "Hi Sam, see you there.", run=OTHER_RUN)["status"] == "updated"
    assert de.body_before(DRAFT_ID, OTHER_RUN)["content"] == LANE + " Again."
    path = box.priv / de.BEFORE_FILE
    assert path.stat().st_mode & 0o077 == 0
    assert not (box.ea / "state" / de.BEFORE_FILE).exists()
    # no run id, the owner's own edit and the bot's rewrite keep nothing
    box.mp.setattr(de, "BEFORE_FILE", "before-2.json")
    _update(box, "Hi Sam, plain.", run="")
    _update(box, HIS, run="", env={do.OWNER_EDIT_ENV: "1"})
    _update(box, "Hi Sam, a rewrite.", run=OTHER_RUN, env={do.BOT_REWRITE_ENV: "1"})
    assert not (box.priv / "before-2.json").exists()


def test_create_reply_reusing_the_threads_draft_keeps_the_text_before_it(box):
    f = box.tmp / "reply.txt"
    f.write_text(LANE, encoding="utf-8")
    box.mp.setattr(ga.graph, "conversation_latest_sender", lambda conv: PEER, raising=False)
    got = _run(box, ["create-reply", "--message-id", MSG_ID, "--conversation-id", CONV, "--body", "x",
                     "--body-file", str(f)], {"EA_RUN_ID": RUN})
    assert got["status"] == sa.REUSED and got["id"] == DRAFT_ID
    assert de.body_before(DRAFT_ID, RUN)["content"] == EARLIER


def test_restore_puts_back_the_whole_body_and_undoes_the_runs_revision(box):
    _update(box, LANE)
    got = _restore(box)
    assert got == {"status": "restored", "message_id": DRAFT_ID}
    assert box.g.body() == EARLIER and box.g.set_bodies == [(DRAFT_ID, EARLIER, "HTML")]
    acts = [(ev["action"], ev["run_id"]) for ev in _journal() if ev.get("draft_id") == DRAFT_ID]
    assert acts == [("updated", RUN), ("restored", RUN)]
    net = de.effective_drafts(_journal(), RUN, accept_unlabeled=False)
    assert DRAFT_ID not in net["updated"]
    # a revision after the restore is the run's revision again
    assert DRAFT_ID in de.effective_drafts(_journal() + [{"action": "updated", "draft_id": DRAFT_ID,
                                                          "run_id": RUN}], RUN)["updated"]
    assert de.body_before(DRAFT_ID, RUN) is None                     # used once
    capture = [r for r in dc.load_all() if r.get("draft_id") == DRAFT_ID][0]
    assert "spare boots" in capture["body"] and "plan for the field trip" not in capture["body"]
    assert _restore(box)["status"] == "unavailable"


def test_restore_is_the_bots_alone(box):
    _update(box, LANE)
    assert _restore(box, env={mm.MEDIATED_VERB_ENV: "restore-draft"})["status"] == "refused"
    box.mp.setattr(ga, "_mediated", True, raising=False)           # the entry point's flag
    assert _restore(box)["status"] == "refused"
    box.mp.delattr(ga, "_mediated")
    box.mp.setattr(owner_trust, "is_owner_process", lambda: False)
    assert _restore(box)["status"] == "refused"
    assert box.g.body() == LANE
    for tool, verbs in list(mm.SAFE.items()) + list(getattr(mm, "GATED", {}).items()):
        assert "restore-draft" not in verbs, tool


def test_restore_with_nothing_kept_changes_nothing(box):
    _update(box, LANE, run="")                                      # a revision with no run: nothing kept
    assert _restore(box)["status"] == "unavailable" and box.g.body() == LANE and box.g.set_bodies == []


def test_his_edit_before_a_revision_refuses_the_lane_so_nothing_is_kept(box):
    """draft_owner (#414): a lane on its own never revises a draft he
    edited, so no withheld revision of his text can arise."""
    box.mp.setattr(do, "_clock", lambda: datetime.now(timezone.utc) - timedelta(minutes=5))
    _update(box, HIS, run="", env={do.OWNER_EDIT_ENV: "1"})
    got = _update(box, LANE, run="cron-briefing-1")
    assert got["status"] == do.STATUS and box.g.body() == HIS
    assert de.body_before(DRAFT_ID, "cron-briefing-1") is None


def test_his_edit_after_the_revision_keeps_his_text(box):
    _update(box, LANE)
    box.mp.setattr(do, "_clock", lambda: datetime.now(timezone.utc) + timedelta(minutes=5))
    _update(box, HIS, run="", env={do.OWNER_EDIT_ENV: "1"})
    assert _restore(box)["status"] == do.STATUS and box.g.body() == HIS and box.g.set_bodies == []


# ── the undo ──────────────────────────────────────────────────────────

def _w(tool, args, result, ids=None):
    return {"tool": tool, "args": args, "executed": True, "result": result, "ids": ids or {}}


def test_the_undo_puts_revisions_back_and_deletes_what_the_turn_made():
    cmds, asked = [], []

    def runner(cmd, timeout=0):
        cmds.append(cmd)
        return 0, "{}", ""

    def restorer(did, run):
        asked.append((did, run))
        return {"status": "restored" if did == DRAFT_ID else "unavailable", "reason": "not kept"}
    turn = {"writes": [
        _w("create-reply", {"message_id": "m1", "conversation_id": CONV, "body": "b"}, "reply_draft_created",
           {"id": "AAMkNew=="}),
        _w("update-draft", {"draft_id": "AAMkNew==", "body": "b2"}, "updated"),       # its own new draft
        _w("update-draft", {"draft_id": DRAFT_ID, "body": "b3"}, "updated"),
        _w("create-reply", {"message_id": "m2", "conversation_id": CONV, "body": "b4"}, sa.REUSED,
           {"id": DRAFT_ID}),                                                          # the same draft again
        _w("create-reply", {"message_id": "m3", "conversation_id": "conv-other", "body": "b5"}, sa.REUSED,
           {"id": "AAMkOld=="})]}
    done = sa.withdraw_writes(turn, {"run_id": RUN}, runner=runner, remover=lambda *a, **k: (0, "", ""),
                              restorer=restorer)
    assert asked == [(DRAFT_ID, RUN), ("AAMkOld==", RUN)]
    deleted = [c[c.index("--message-id") + 1] for c in cmds if "delete-draft" in c]
    assert deleted == ["AAMkNew=="]                                    # the created draft, as before
    assert [(d.get("draft_id"), d.get("restore"), d["ok"]) for d in done if d.get("restore")] == [
        (DRAFT_ID, "restored", True), ("AAMkOld==", "unavailable", False)]


# ── the Send card ────────────────────────────────────────────────────

def _card_ns(tmp: Path):
    import atomic_io
    import chat as _chat
    from chat.memory_frontend import MemoryFrontend
    frontend = MemoryFrontend()
    built = {"fp": "fp-restored"}
    retired_cards = []
    ns = {"json": json, "re": re, "os": __import__("os"), "time": time, "_atomic": atomic_io,
          "threading": __import__("threading"), "datetime": datetime, "timezone": timezone,
          "EA_DIR": tmp, "MAX_CONFIRM_AGE_HOURS": 48,
          "_private_state": lambda name: tmp / name,
          "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                       warning=lambda *a, **k: None, error=lambda *a, **k: None),
          "_post_send_confirmation": lambda *a, **k: None, "_chat": _chat, "FRONTEND": frontend,
          "_one_list": lambda: False,
          "_CARDS": types.SimpleNamespace(retire=lambda ref: retired_cards.append(ref))}
    start = BOT_SRC.index("# Draft-confirmation registry")
    exec(compile(BOT_SRC[start:BOT_SRC.index("def _replace_buttons_with_status", start)], "bot", "exec"), ns)
    ns["_owner_draft_rows"] = lambda did: []

    def build(channel, thread_ts, draft_id, *a, **k):
        return types.SimpleNamespace(fields=[], content_fingerprint=built["fp"]), None
    ns["_build_send_confirmation"] = build
    for name in ("_card_ref", "_card_summary", "_replace_buttons_with_status", "_refresh_send_confirmation",
                 "_settle_withheld_revisions", "_settled_lines"):
        exec(compile(_fn_src(BOT_SRC, name), "bot", "exec"), ns)
    for const in ("WITHHELD_PUT_BACK", "WITHHELD_CARD_RETIRED", "WITHHELD_RETIRED_NOTE"):
        m = re.search(rf"^{const} = (\(.*?\)|\".*?\")\n", BOT_SRC, re.S | re.M)
        ns[const] = eval(m.group(1))
    return ns, frontend


def test_a_restored_draft_s_card_is_drawn_again_from_the_restored_text(tmp_path):
    ns, fe = _card_ns(tmp_path)
    ns["_note_draft_confirmation"](DRAFT_ID, "D_OWNER", "111.1", "C1", "T1", fingerprint="fp-before")
    posted = ns["_load_draft_confirms"]()[DRAFT_ID]["posted_at"]
    back, retired = ns["_settle_withheld_revisions"](
        [{"draft_id": DRAFT_ID, "restore": "restored", "ok": True}], "test")
    assert (back, retired) == (1, 0)
    entry = ns["_load_draft_confirms"]()[DRAFT_ID]
    assert entry["status"] == "live" and entry["message_ts"] == "111.1" and entry["posted_at"] == posted
    assert entry["fingerprint"] == "fp-restored"                       # the buttons send what it shows
    assert [u["ref"].id for u in fe.updates if "card" in u] == ["111.1"]
    assert ns["_settled_lines"](back, retired) == "\nThe earlier draft was put back."


def test_a_revision_that_cannot_be_put_back_loses_its_send_button(tmp_path):
    ns, fe = _card_ns(tmp_path)
    ns["_note_draft_confirmation"](DRAFT_ID, "D_OWNER", "111.1", "C1", "T1", fingerprint="fp-before")
    ns["_note_draft_confirmation"]("AAMkHis==", "D_OWNER", "222.2", "C1", "T1", fingerprint="fp-his")
    back, retired = ns["_settle_withheld_revisions"](
        [{"draft_id": DRAFT_ID, "restore": "unavailable", "ok": False, "error": "not kept"},
         {"draft_id": "AAMkHis==", "restore": "owner_edited", "ok": False}], "test")
    assert (back, retired) == (0, 1)
    (status,) = [u for u in fe.updates if "status" in u]
    assert status["ref"].id == "111.1" and "could not put its earlier text back" in status["status"]
    assert "Open the draft in your mail" in status["status"]
    assert ns["_load_draft_confirms"]()[DRAFT_ID]["status"] == "retired"
    assert ns["_load_draft_confirms"]()["AAMkHis=="]["status"] == "live"      # his text, his card
    assert "could not be put back" in ns["_settled_lines"](back, retired)
    for text in (ns["WITHHELD_CARD_RETIRED"], ns["WITHHELD_RETIRED_NOTE"]):
        assert "—" not in text and "ledger" not in text and "row" not in text.split()


def test_every_path_settles_its_withheld_revisions_and_says_so():
    hm = _fn_src(BOT_SRC, "_turn_run")
    i = hm.index("gone = _withdraw_remote_turn(st.run_id, st.journal_offset)")
    assert "_settle_withheld_revisions(\n                _restore_remote_revisions(st.run_id, st.journal_offset)" \
        in hm[i:i + 300]
    assert "+ _settled_lines(back, retired))" in hm[i:i + 1500]
    pipe = _fn_src(BOT_SRC, "_pipeline_scheduling_live")
    assert '"result": str(write.get("status") or "created")' in pipe
    assert 'back, retired = _settle_withheld_revisions(gone, "pipeline arm")' in pipe
    assert "+ _settled_lines(back, retired))" in pipe
    local = _fn_src(BOT_SRC, "_remote_scheduling_live")
    assert '_settle_withheld_revisions(turn.get("withdrawn") or [], "remote scheduling")' in local
    # a remote turn's created drafts are deleted as before
    assert "for draft_id in sorted(net[\"created\"]):" in _fn_src(BOT_SRC, "_withdraw_remote_turn")


def test_the_remote_arms_revisions_are_put_back_under_the_runs_id(monkeypatch):
    import preprocessor
    for name, mod in (("draft_events", de), ("sched_agent", sa)):
        monkeypatch.setitem(sys.modules, f"preprocessor.{name}", mod)
        monkeypatch.setattr(preprocessor, name, mod, raising=False)
    events = [{"action": "created", "draft_id": "AAMkNew==", "run_id": RUN},
              {"action": "updated", "draft_id": DRAFT_ID, "run_id": RUN},
              {"action": "updated", "draft_id": GDRAFT, "run_id": RUN, "system": "gmail", "email": GMAIL},
              {"action": "updated", "draft_id": "AAMkElse==", "run_id": OTHER_RUN}]
    monkeypatch.setattr(de, "read_since", lambda offset: list(events))
    asked = []
    monkeypatch.setattr(sa, "restore_draft", lambda did, run, system="outlook", email="": asked.append(
        (did, run, system, email)) or {"status": "restored"})
    ns = {}
    exec(compile(_fn_src(BOT_SRC, "_restore_remote_revisions"), "bot", "exec"), ns)
    recs = ns["_restore_remote_revisions"](RUN, 0)
    assert asked == [(DRAFT_ID, RUN, "outlook", ""), (GDRAFT, RUN, "gmail", GMAIL)]
    assert recs[0] == {"tool": "update-draft", "draft_id": DRAFT_ID, "restore": "restored", "ok": True, "error": ""}


def test_restore_draft_runs_the_verb_as_this_process_under_the_runs_id(monkeypatch):
    ran = {}

    def run(cmd, **kw):
        ran.update(cmd=cmd, env=kw.get("env") or {})
        return types.SimpleNamespace(returncode=0, stdout='{"status": "restored", "message_id": "x"}', stderr="")
    monkeypatch.setattr(sa.subprocess, "run", run)
    assert sa.restore_draft(DRAFT_ID, RUN)["status"] == "restored"
    assert ran["cmd"][1].endswith("graph_actions.py") and ran["cmd"][2:] == [
        "restore-draft", "--message-id", DRAFT_ID, "--run-id", RUN]
    assert ran["env"]["EA_RUN_ID"] == RUN and "sudo" not in ran["cmd"]
    monkeypatch.setattr(sa.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
        returncode=1, stdout="", stderr="boom"))
    assert sa.restore_draft(DRAFT_ID, RUN) == {"status": "error", "message": "boom"}
    # a Gmail draft goes to gmail_client, with its account
    monkeypatch.setattr(sa.subprocess, "run", run)
    assert sa.restore_draft(GDRAFT, RUN, system="gmail", email=GMAIL)["status"] == "restored"
    assert ran["cmd"][1].endswith("gmail_client.py") and ran["cmd"][2:] == [
        "restore-draft", "--email", GMAIL, "--draft-id", GDRAFT, "--run-id", RUN]
    assert sa.restore_draft(GDRAFT, RUN, system="gmail")["status"] == "unavailable"


# ── Gmail ─────────────────────────────────────────────────────────────

GMAIL = "kit.owner@example.com"
GDRAFT = "r1234567890123"
THREAD = "thr-field-trip"
RAW_BEFORE = "RnJvbTogS2l0CgpUaGUgcGxhbiBsb29rcyBnb29kIHRvIG1lLg"      # made-up base64url


class FakeGmail:
    """The Gmail API's drafts() chain for one account."""

    def __init__(self):
        self.raw, self.updates, self.deleted, self._call = RAW_BEFORE, [], [], None

    def users(self):
        return self

    def drafts(self):
        return self

    def get(self, userId, id, format="full"):
        self._call = ("get", id, format)
        return self

    def update(self, userId, id, body):
        self._call = ("update", id, body)
        return self

    def delete(self, userId, id):
        self._call = ("delete", id)
        return self

    def execute(self):
        kind, did = self._call[0], self._call[1]
        if kind == "get":
            return {"id": did, "message": {"id": "gm-1", "threadId": THREAD, "raw": self.raw}}
        if kind == "update":
            self.updates.append((did, self._call[2]))
            self.raw = self._call[2]["message"]["raw"]
            return {"id": did, "message": {"id": "gm-2", "threadId": THREAD}}
        self.deleted.append(did)
        return {}


@pytest.fixture
def gbox(tmp_path, monkeypatch):
    import gmail_client as gc
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    for name in ("EA_RUN_ID", mm.MEDIATED_VERB_ENV, do.OWNER_EDIT_ENV, do.BOT_REWRITE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(de, "_is_owner", lambda: True)
    monkeypatch.setattr(do, "_is_owner", lambda: True)
    monkeypatch.setattr(de, "JOURNAL", ea / "state" / "draft-events.jsonl")
    # the owner-side lock a CLI run holds to its exit is draft_lock's own tests'
    monkeypatch.setattr(mm, "hold_owner_draft_lock", lambda *a, **k: None)
    svc = FakeGmail()
    monkeypatch.setattr(gc, "_get_service", lambda email, interactive=False: svc)

    def update_draft(email, draft_id, to, subject, body, **kw):
        svc.raw = "bmV3IHRleHQ"
        return {"draft_id": draft_id, "message_id": "gm-2", "thread_id": THREAD}
    monkeypatch.setattr(gc, "update_draft", update_draft)
    return types.SimpleNamespace(gc=gc, svc=svc, tmp=tmp_path, mp=monkeypatch)


def _gmail(gbox, argv, env=None) -> dict:
    for k, v in (env or {}).items():
        gbox.mp.setenv(k, v)
    gbox.mp.setattr(sys, "argv", ["gmail_client.py", *argv])
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            gbox.gc.main()
    finally:
        for k in env or {}:
            gbox.mp.delenv(k, raising=False)
    return json.loads(out.getvalue() or "{}")


def test_a_withheld_turns_gmail_draft_is_deleted_and_gets_no_card(gbox, monkeypatch):
    import preprocessor
    monkeypatch.setitem(sys.modules, "preprocessor.draft_events", de)
    monkeypatch.setattr(preprocessor, "draft_events", de, raising=False)
    made = [{"action": "created", "draft_id": "AAMkNew==", "run_id": RUN},
            {"action": "created", "draft_id": GDRAFT, "run_id": RUN, "system": "gmail", "email": GMAIL}]
    monkeypatch.setattr(de, "read_since", lambda offset: list(made))
    ran = []

    def run(cmd, **kw):
        ran.append((cmd, kw))
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
    ns = {"subprocess": types.SimpleNamespace(run=run), "SCRIPT_DIR": ROOT, "os": __import__("os"),
          "log": types.SimpleNamespace(warning=lambda *a: None, info=lambda *a: None)}
    exec(compile(_fn_src(BOT_SRC, "_withdraw_remote_turn"), "bot", "exec"), ns)
    assert ns["_withdraw_remote_turn"](RUN, 0) == ["AAMkNew==", GDRAFT]
    (out_cmd, out_kw), (g_cmd, g_kw) = ran
    assert out_cmd[1].endswith("graph_actions.py") and out_cmd[2:] == ["delete-draft", "--message-id", "AAMkNew=="]
    assert g_cmd[1].endswith("mail_actions.py") and g_cmd[2:] == [
        "delete-draft", "--provider", "gmail", "--account", GMAIL, "--draft-id", GDRAFT]
    assert g_kw["env"]["EA_RUN_ID"] == RUN and g_kw["cwd"] == str(ROOT)
    # the lock mail_actions holds owner-side for it, as graph_actions does on Outlook
    assert mm.draft_lock_scope("mail_actions", "delete-draft",
                               ["delete-draft", "--provider", "gmail", "--draft-id", GDRAFT]) == ([GDRAFT], False)
    # the delete itself, journalled under the run's id, so the redo's claim offers no card
    got = _gmail(gbox, ["delete-draft", "--email", GMAIL, "--draft-id", GDRAFT], {"EA_RUN_ID": RUN})
    assert got["status"] == "deleted" and gbox.svc.deleted == [GDRAFT]
    (rec,) = [ev for ev in _journal() if ev.get("draft_id") == GDRAFT]
    assert (rec["action"], rec["run_id"], rec["system"], rec["email"]) == ("deleted", RUN, "gmail", GMAIL)
    assert GDRAFT not in de.effective_drafts(made + _journal(), RUN, accept_unlabeled=False)["created"]


def test_a_withheld_gmail_revision_gets_its_whole_message_back(gbox):
    """Restored, not retired: the Gmail API reads a draft's whole message
    (format raw) and takes it back in drafts().update, text, headers and
    files at once."""
    f = gbox.tmp / "body.txt"
    f.write_text(LANE, encoding="utf-8")
    got = _gmail(gbox, ["update-draft", "--email", GMAIL, "--draft-id", GDRAFT, "--body-file", str(f)],
                 {"EA_RUN_ID": RUN})
    assert got["draft_id"] == GDRAFT and gbox.svc.raw != RAW_BEFORE
    kept = de.body_before(GDRAFT, RUN)
    assert (kept["content"], kept["content_type"], kept["conversation_id"]) == (RAW_BEFORE, "raw", THREAD)
    # only the bot puts it back
    assert _gmail(gbox, ["restore-draft", "--email", GMAIL, "--draft-id", GDRAFT, "--run-id", RUN],
                  {"EA_RUN_ID": RUN, mm.MEDIATED_VERB_ENV: "restore-draft"})["status"] == "refused"
    got = _gmail(gbox, ["restore-draft", "--email", GMAIL, "--draft-id", GDRAFT, "--run-id", RUN],
                 {"EA_RUN_ID": RUN})
    assert got == {"status": "restored", "draft_id": GDRAFT}
    assert gbox.svc.updates[-1] == (GDRAFT, {"message": {"raw": RAW_BEFORE, "threadId": THREAD}})
    acts = [(ev["action"], ev["run_id"], ev.get("system")) for ev in _journal() if ev.get("draft_id") == GDRAFT]
    assert acts == [("updated", RUN, "gmail"), ("restored", RUN, "gmail")]
    assert GDRAFT not in de.effective_drafts(_journal(), RUN, accept_unlabeled=False)["updated"]
    assert _gmail(gbox, ["restore-draft", "--email", GMAIL, "--draft-id", GDRAFT, "--run-id", RUN],
                  {"EA_RUN_ID": RUN})["status"] == "unavailable"           # used once
    # attaching or removing a file is a revision too: the message before it is kept
    src = (ROOT / "preprocessor" / "gmail_client.py").read_text()
    for verb, call in (("attach-file", "attach_files("), ("remove-attachment", "remove_attachment(")):
        branch = src[src.index(f'elif args.command == "{verb}":'):]
        assert branch.index("_keep_before(args.email, args.draft_id)") < branch.index(call), verb


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
