"""A draft the owner edited in its Send card keeps his text
(draft_owner.py, graph_actions.py, gmail_client.py, item_context.owner_run).

Once he saves a draft in a card's Edit window, no lane writes over its
body: not a lane's create-reply (which reuses the thread's draft), not a
lane's update-draft, not the reply queue's turn, not a scheduled run. A
chat turn he started may change it, once that run has read his text, so
the change he asked for lands on his words. The dashes he typed are his:
the send check does not block on them. A draft he never edited behaves as
it always did.

Made-up people, ids and words only; nothing reaches Graph, a model or the
real private directory."""
import io
import json
import sys
import time
import types
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_capture as dc  # noqa: E402
import draft_owner as do  # noqa: E402
import email_writer  # noqa: E402
import graph_actions as ga  # noqa: E402
import item_context  # noqa: E402
import mail_links  # noqa: E402
import mail_mediation as mm  # noqa: E402
import owner_trust  # noqa: E402
import resident_io  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ME = "owner@example.edu"
PEER = "ren.okafor@partner.example.net"
DRAFT_ID = "AAMkDraftOne=="
MSG_ID = "AAMkInbound=="
CONV = "conv-gauge-visit"
ASSISTANT = ("Hi Ren,\n\nThe gauge visit works on Thursday morning. The crew will bring the "
             "long ladder and the spare sensor, and we can walk the north bank first.\n\nBest, Kit")
LANE = ("Hi Ren,\n\nThursday morning works for the gauge visit. The crew brings the long "
        "ladder and the spare sensor; we start on the north bank.\n\nBest, Kit")
HIS = ("Ren, Thursday is fine but make it after ten \u2014 the culvert is still flooded and "
       "I would rather look from the footbridge. Skip the ladder this time.\n\nKit")
SHORTER = ("Ren, Thursday after ten \u2014 the culvert is still flooded, so we look from the "
           "footbridge. No ladder this time.\n\nKit")
EDITED_AT = datetime(2026, 3, 10, 16, 0, tzinfo=timezone.utc)
OWNER_RUN = "18c2f0a1b2c-0123456789ab"
BUTTON_RUN = "18c2f0a1b2d-ba9876543210"


class FakeGraph:
    """The mailbox: one inbound message and the drafts on its thread."""

    class AmbiguousReplyTarget(Exception):
        pass

    def __init__(self):
        self.drafts = {}
        self.writes = []
        self.created = []
        self.newest = "2026-03-10T09:00:00Z"

    def add_draft(self, did, body):
        self.drafts[did] = {"id": did, "isDraft": True, "conversationId": CONV,
                            "subject": "RE: Gauge visit", "from": {"emailAddress": {"address": ME}},
                            "toRecipients": [{"emailAddress": {"address": PEER}}],
                            "body": {"contentType": "text", "content": body},
                            "lastModifiedDateTime": "2026-03-10T15:00:00Z"}

    def body(self, did=DRAFT_ID):
        return self.drafts[did]["body"]["content"]

    def update_draft(self, mid, body, content_type="Text"):
        self.writes.append((mid, body))
        self.drafts[mid]["body"]["content"] = body
        return dict(self.drafts[mid])

    def set_draft_recipients(self, *a, **k):
        pass

    def get_message_full(self, mid):
        if mid in self.drafts:
            return dict(self.drafts[mid])
        return {"id": mid, "isDraft": False, "conversationId": CONV, "subject": "Gauge visit",
                "from": {"emailAddress": {"address": PEER}},
                "toRecipients": [{"emailAddress": {"address": ME}}],
                "body": {"contentType": "text", "content": "Can we walk the gauge on Thursday?"}}

    def conversation_latest_sender(self, conv):
        return PEER

    def reply_anchor(self, conv, mid, own, sender_only=False):
        return {"id": ""}                    # nothing newer: the reply stays

    def conversation_web_link(self, conv):
        return {"id": MSG_ID, "web_link": "https://mail.example.edu/x", "received": self.newest,
                "from": PEER}

    def graph_get(self, path, params=None):
        if path == "/me/mailFolders/drafts/messages":
            return {"value": [{"id": d["id"], "lastModifiedDateTime": d["lastModifiedDateTime"]}
                              for d in self.drafts.values()]}
        return {"value": []}

    def create_draft(self, **kw):
        did = f"AAMkDraftNew{len(self.created) + 1}=="
        self.created.append(did)
        self.add_draft(did, kw.get("body") or "")
        return dict(self.drafts[did])


@pytest.fixture
def box(tmp_path, monkeypatch):
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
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
    # The owner's process (the mediator's child, the bot).
    monkeypatch.setattr(dc, "_is_owner", lambda: True)
    monkeypatch.setattr(do, "_is_owner", lambda: True)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(do, "_clock", lambda: EDITED_AT)
    # The keep decision reads every capture as `full` here (the kept
    # thread is test_draft_capture_kept.py's).
    monkeypatch.setattr(dc, "keep_level", lambda msg, keep=None: "full")
    events = []
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(
        record=lambda action, did, verb="", **k: events.append((action, did, verb)),
        known_draft_ids=lambda *a, **k: {DRAFT_ID}))
    g = FakeGraph()
    g.add_draft(DRAFT_ID, ASSISTANT)
    monkeypatch.setattr(ga, "graph", g)
    dc.capture(DRAFT_ID, ASSISTANT, verb="create-reply", conversation_id=CONV,
               subject="RE: Gauge visit", to=[PEER])
    return types.SimpleNamespace(ea=ea, priv=priv, tmp=tmp_path, mp=monkeypatch, g=g, events=events)


def _run(box, argv, env=None) -> dict:
    """One graph_actions verb in this process, with `env` set for it."""
    saved = {}
    for k, v in (env or {}).items():
        box.mp.setenv(k, v)
        saved[k] = v
    out = io.StringIO()
    try:
        with redirect_stdout(out):
            ga.run_verb(ga.build_parser().parse_args(argv))
    finally:
        for k in saved:
            box.mp.delenv(k, raising=False)
    text = out.getvalue().strip()
    return json.loads(text) if text else {}


def _body_file(box, text, name="body.txt"):
    f = box.tmp / name
    f.write_text(text, encoding="utf-8")
    return str(f)


def _update(box, text, env=None):
    return _run(box, ["update-draft", "--message-id", DRAFT_ID, "--body", "x",
                      "--body-file", _body_file(box, text)], env)


def _reply(box, text, *more, env=None):
    return _run(box, ["create-reply", "--message-id", MSG_ID, "--conversation-id", CONV,
                      "--body", "x", "--body-file", _body_file(box, text), *more], env)


def _his_edit(box, text=HIS):
    """The bot's Edit window: update-draft with the owner's marker."""
    return _update(box, text, env={do.OWNER_EDIT_ENV: "1"})


def _register(box, run_id, *, typed=True, started=None):
    """The bot's registry of live turns (owner-private), as it writes it."""
    path = box.priv / item_context.INFLIGHT_FILE
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    data[run_id] = {"channel": "C1", "thread_ts": "1.0", "lane": "mono", "msg_ts": "1.0",
                    "owner_typed": typed, "started_at": started or time.time()}
    owner_trust.write_owner_file(path, json.dumps(data), mode=0o600)


def _capture_body():
    recs = [r for r in dc.load_all() if r.get("draft_id") == DRAFT_ID]
    assert len(recs) == 1
    return recs[0]["body"]


# ── pinned first: a draft he never edited ─────────────────────────────

def test_a_draft_he_never_edited_is_revised_by_a_lanes_update_draft(box):
    got = _update(box, LANE, env={"EA_RUN_ID": "cron-briefing-1"})
    assert got["status"] == "updated"
    assert box.g.body() == LANE and _capture_body() == LANE


def test_a_draft_he_never_edited_is_reused_by_a_lanes_create_reply(box):
    got = _reply(box, LANE, env={"EA_RUN_ID": BUTTON_RUN})
    assert got["status"] == "reused_existing_draft" and got["id"] == DRAFT_ID
    assert box.g.body() == LANE and _capture_body() == LANE and box.g.created == []


def test_a_draft_he_never_edited_leaves_no_record(box):
    assert do.mark(DRAFT_ID) is None and do.check(DRAFT_ID) == ""
    assert not (box.priv / do.FILE).exists()


# ── his edit, then a lane on its own ──────────────────────────────────

def test_his_edit_is_recorded_owner_side_with_the_work_record_off(box):
    import item_work
    box.mp.setattr(item_work, "enabled", lambda: False)
    _his_edit(box)
    m = do.mark(DRAFT_ID)
    assert m and m["conversation_id"] == CONV and m["edited_at"] == "2026-03-10T16:00:00Z"
    assert m["dashes"] == ["em|after ten|the culvert"]
    raw = (box.priv / do.FILE).read_text()
    assert "footbridge" not in raw, "the record holds the fact, never his text"
    assert (box.priv / do.FILE).stat().st_mode & 0o077 == 0
    assert box.g.body() == HIS and _capture_body() == ASSISTANT


def test_his_edit_survives_a_lanes_update_draft(box):
    _his_edit(box)
    got = _update(box, LANE, env={"EA_RUN_ID": BUTTON_RUN})
    assert got["status"] == "owner_edited" and not {"id", "draft_id"} & set(got)
    assert "Nothing was changed" in got["reason"] and "Do not update this draft" in got["do_this_instead"]
    assert box.g.body() == HIS and _capture_body() == ASSISTANT
    assert ("skipped", "", "update-draft:owner-edited") in box.events


def test_his_edit_survives_a_lanes_create_reply(box):
    _his_edit(box)
    got = _reply(box, LANE, env={"EA_RUN_ID": BUTTON_RUN})
    assert got["status"] == "owner_edited"
    assert box.g.body() == HIS and box.g.created == [] and _capture_body() == ASSISTANT


def test_his_edit_survives_the_reply_queues_draft_turn(box):
    """Draft it on the Replies card starts a turn from a button: the bot's
    registry has the run, but not as a message he typed."""
    _his_edit(box)
    _register(box, BUTTON_RUN, typed=False)
    got = _reply(box, LANE, env={"EA_RUN_ID": BUTTON_RUN})
    assert got["status"] == "owner_edited" and box.g.body() == HIS


def test_his_edit_survives_a_scheduled_run_even_with_force(box):
    _his_edit(box)
    box.mp.setattr(ga, "_draft_gate", lambda: types.SimpleNamespace(
        autonomous_run=lambda rid: str(rid).startswith("cron-"),
        gated_run=lambda rid: str(rid).startswith(("cron-", "proactive-")), cron_refusal=lambda **k: "",
        NEEDS_OWNER_HINT=""))
    got = _reply(box, LANE, env={"EA_RUN_ID": "cron-briefing-1"})
    assert got["status"] == "owner_edited"
    got = _reply(box, LANE, "--force", env={"EA_RUN_ID": "cron-briefing-1"})
    assert got["status"] == "owner_edited", "no draft beside his either"
    assert box.g.body() == HIS and box.g.created == []


def test_a_newer_message_on_the_thread_is_named_in_the_answer(box):
    _his_edit(box)
    got = _update(box, LANE, env={"EA_RUN_ID": "cron-briefing-1"})
    assert "newer message" not in got["do_this_instead"] and got["news"] is False
    box.g.newest = "2026-03-10T18:30:00Z"
    got = _update(box, LANE, env={"EA_RUN_ID": "cron-briefing-1"})
    assert "A newer message came in on this thread after his edit" in got["do_this_instead"]
    assert got["news"] is True
    assert box.g.body() == HIS


def test_the_remote_briefing_puts_his_edited_draft_to_him(box):
    """Its own create-reply on that thread changes nothing; the briefing
    claims no draft and asks him instead, in its decision line."""
    import remote_briefing
    calls, noted = [], []
    _his_edit(box)
    box.g.newest = "2026-03-10T18:30:00Z"

    def runner(argv, env):
        calls.append(argv[1])
        for k, v in env.items():
            box.mp.setenv(k, v)
        try:
            return 0, _reply(box, LANE)
        finally:
            for k in ("EA_RUN_ID", "EA_DRAFT_WRITER"):
                box.mp.delenv(k, raising=False)
    cand = {"message_id": MSG_ID, "conversation_id": CONV, "ledger_id": "r-gauge"}
    got = remote_briefing.stage_reply(cand, LANE, run_id="cron-remote-briefing-1", runner=runner,
                                      note=lambda *a: noted.append(a))
    assert got["ok"] is False and "a newer message came in" in got["owner"]
    assert calls == ["create-reply"] and noted == [], "no draft claimed, no ledger note"
    assert box.g.body() == HIS


def test_a_resident_request_cannot_claim_his_edit_or_the_backstop(box):
    """In a mediated child both markers are dropped before the verb runs."""
    import mail_actions as ma
    _his_edit(box)
    box.mp.setenv(mm.MEDIATED_VERB_ENV, "update-draft")
    box.mp.setenv(do.OWNER_EDIT_ENV, "1")
    box.mp.setenv(do.BOT_REWRITE_ENV, "1")
    box.mp.setattr(sys, "argv", ["mail_actions.py", "update-draft", "--provider", "outlook",
                                 "--draft-id", DRAFT_ID, "--body-file", _body_file(box, LANE)])
    out = io.StringIO()
    with redirect_stdout(out):
        ma.main()
    assert json.loads(out.getvalue())["status"] == "owner_edited"
    assert box.g.body() == HIS


def test_a_registry_entry_past_its_age_is_no_proof(box):
    _register(box, OWNER_RUN, started=time.time() - item_context.OWNER_RUN_TTL_S - 60)
    assert item_context.owner_run(OWNER_RUN) is False
    _register(box, OWNER_RUN)
    assert item_context.owner_run(OWNER_RUN) is True
    assert item_context.owner_run("") is False and item_context.owner_run("not-registered") is False


# ── his own request in chat ───────────────────────────────────────────

def test_his_request_in_chat_revises_from_his_text(box):
    _his_edit(box)
    _register(box, OWNER_RUN)
    env = {"EA_RUN_ID": OWNER_RUN}
    # Revising from the assistant's own earlier draft is refused first.
    first = _update(box, LANE, env=env)
    assert first["status"] == "owner_edited"
    assert f"get-draft --provider outlook --draft-id {DRAFT_ID}" in first["do_this_instead"]
    assert box.g.body() == HIS
    # The read of his text, in the same run.
    read = _run(box, ["get-message", "--message-id", DRAFT_ID, "--raw-html"], env)
    assert read["body"] == HIS and "his text" in read["owner_edited"]
    # The change he asked for, on his text, goes in.
    done = _update(box, SHORTER, env=env)
    assert done["status"] == "updated" and box.g.body() == SHORTER
    assert do.edited(DRAFT_ID), "still his draft for every later lane"
    assert _capture_body() == ASSISTANT, "his words stay out of the resident's space"
    assert not any("footbridge" in p.read_text() for p in box.ea.rglob("*") if p.is_file())
    # A lane on its own still leaves it.
    assert _update(box, LANE, env={"EA_RUN_ID": BUTTON_RUN})["status"] == "owner_edited"
    assert box.g.body() == SHORTER


def test_the_writers_revision_reads_his_text_owner_side(box):
    _his_edit(box)
    _register(box, OWNER_RUN)
    box.mp.setenv("EA_RUN_ID", OWNER_RUN)
    text, conv = email_writer.draft_text(DRAFT_ID, graph=box.g)
    assert "footbridge" in text and conv == CONV
    box.mp.delenv("EA_RUN_ID")
    assert _update(box, SHORTER, env={"EA_RUN_ID": OWNER_RUN})["status"] == "updated"


def test_a_read_in_another_run_or_before_a_new_edit_does_not_count(box):
    _his_edit(box)
    _register(box, OWNER_RUN)
    _register(box, "18c2f0a1b2e-aaaaaaaaaaaa")
    _run(box, ["get-message", "--message-id", DRAFT_ID], {"EA_RUN_ID": "18c2f0a1b2e-aaaaaaaaaaaa"})
    assert _update(box, SHORTER, env={"EA_RUN_ID": OWNER_RUN})["status"] == "owner_edited"
    _run(box, ["get-message", "--message-id", DRAFT_ID], {"EA_RUN_ID": OWNER_RUN})
    box.mp.setattr(do, "_clock", lambda: datetime(2026, 3, 10, 16, 5, tzinfo=timezone.utc))
    _his_edit(box, HIS + "\nOne more line.")
    assert _update(box, SHORTER, env={"EA_RUN_ID": OWNER_RUN})["status"] == "owner_edited", \
        "he edited again after the read"


def test_on_a_kept_thread_the_turn_is_told_to_use_the_writer(box):
    """Where the lane would get the thread's record instead of his text, its
    read proves nothing; the writer reads his text owner-side."""
    box.mp.setattr(do, "lane_sees_text", lambda msg: False)
    _his_edit(box)
    _register(box, OWNER_RUN)
    _run(box, ["get-message", "--message-id", DRAFT_ID], {"EA_RUN_ID": OWNER_RUN})
    got = _update(box, SHORTER, env={"EA_RUN_ID": OWNER_RUN})
    assert got["status"] == "owner_edited"
    assert f"email_writer.py write with --draft-id {DRAFT_ID}" in got["do_this_instead"]


# ── the bot's own writes ──────────────────────────────────────────────

def test_the_dash_backstop_may_write_and_leaves_the_capture(box):
    _his_edit(box)
    fixed = HIS.replace("make it after ten", "make it after ten,")
    got = _update(box, fixed, env={do.BOT_REWRITE_ENV: "1"})
    assert got["status"] == "updated" and box.g.body() == fixed
    assert _capture_body() == ASSISTANT


def test_the_drafting_ab_does_not_swap_his_text(box):
    import draft_ab
    import remote_llm
    _his_edit(box)
    box.mp.setattr(remote_llm, "config", lambda: {"drafting": "remote"})
    assert draft_ab.assign(DRAFT_ID, [], run_id=OWNER_RUN, graph=box.g) == {}
    assert box.g.body() == HIS


def test_delete_draft_forgets_the_record(box):
    _his_edit(box)
    box.g.delete_draft = lambda mid: box.g.drafts.pop(mid)
    box.g.graph_get = lambda path, params=None: {"isDraft": True}
    _run(box, ["delete-draft", "--message-id", DRAFT_ID])
    assert do.mark(DRAFT_ID) is None


# ── his dashes ────────────────────────────────────────────────────────

def test_his_dash_does_not_block_the_send_check_and_the_assistants_does():
    keys = do.dash_keys(HIS)
    assert mail_links.new_text_errors(HIS, False) != []
    assert mail_links.new_text_errors(HIS, False, own_dashes=keys) == []
    added = HIS + "\n\nThe gauge \u2014 the north one \u2014 is fine."
    errs = mail_links.new_text_errors(added, False, own_dashes=keys)
    assert len(errs) == 1 and "em-dash" in errs[0]
    html = "<div>Ren, Thursday is fine but make it after ten \u2014 the culvert is still flooded</div>"
    assert mail_links.new_text_errors(html, True, own_dashes=keys) == []


def test_a_dash_he_typed_is_his_only_where_his_words_stand_around_it():
    keys = do.dash_keys("We meet at the gauge -- then lunch.")
    assert keys == ["hh|the gauge|then lunch"]
    assert do.own_dash_spans("Later we meet at the gauge -- then lunch!", keys) != []
    assert do.own_dash_spans("We meet at the bridge -- then lunch.", keys) == []


def test_the_send_checks_read_his_dashes_from_the_record(box):
    import gmail_client
    import graph_client
    _his_edit(box)
    assert graph_client._owner_dashes(DRAFT_ID) == ["em|after ten|the culvert"]
    src = (ROOT / "preprocessor" / "gmail_client.py").read_text()
    assert "own_dashes=own" in src and gmail_client._draft_owner_mod() is do


# ── the wiring ────────────────────────────────────────────────────────

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _fn_body(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    end = BOT_SRC.find("\ndef ", start + 1)
    return BOT_SRC[start:end]


def test_the_bot_registers_whether_the_owner_typed_the_turns_message():
    reg = _fn_body("_register_dispatch")
    assert "_owner_staged.holds(msg_ts)" in reg and '"owner_typed": owner_typed' in reg
    assert '"bot-inflight.json"' in _fn_body("_inflight_file") and item_context.INFLIGHT_FILE == "bot-inflight.json"


def _backstop(tmp, monkeypatch, body, keys):
    """The bot's dash backstop, run on `body` with `keys` as his dashes;
    (ok, status, the body it wrote, the environment of its update-draft)."""
    import re as _re
    from unittest.mock import patch
    import atomic_io
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    ns = {"re": _re, "json": json, "os": __import__("os"), "_atomic": atomic_io, "EA_DIR": tmp,
          "SCRIPT_DIR": ROOT, "EA_BOT_HOME": str(tmp), "_private_tmp": lambda: tmp / "state",
          "log": types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                       warning=lambda *a, **k: None, error=lambda *a, **k: None),
          "_remote_text": lambda *a, **k: (_ for _ in ()).throw(AssertionError("no model call"))}
    start = BOT_SRC.index("_EMDASH_ERROR_FRAGMENT")
    end = BOT_SRC.index("def _run_post_draft_hook", start)
    exec(compile(BOT_SRC[start:end], "ea-chat-bot.py[block]", "exec"), ns)
    mods = [do]
    try:
        import preprocessor.draft_owner as pdo
        mods.append(pdo)
    except ImportError:
        pass
    for m in mods:
        monkeypatch.setattr(m, "keys_for", lambda did: list(keys))
    seen = {}

    def fake_run(cmd, **kw):
        r = types.SimpleNamespace(stdout="{}", stderr="", returncode=0)
        if "get-message" in cmd:
            r.stdout = json.dumps({"body": body, "body_type": "text"})
        elif "update-draft" in cmd:
            seen["body"] = Path(cmd[cmd.index("--body-file") + 1]).read_text(encoding="utf-8")
            seen["env"] = kw.get("env") or {}
        return r
    with patch("subprocess.run", side_effect=fake_run):
        ok, status = ns["_auto_rewrite_remove_dashes"](DRAFT_ID)
    return ok, status, seen.get("body"), seen.get("env") or {}


def test_the_dash_backstop_keeps_his_dash_and_fixes_the_assistants(tmp_path, monkeypatch):
    revised = SHORTER + "\n\nThe gauge \u2014 the north one \u2014 is fine."
    ok, status, body, env = _backstop(tmp_path, monkeypatch, revised, do.dash_keys(HIS))
    assert ok, status
    assert "after ten \u2014 the culvert" in body, "his dash stays as he typed it"
    assert "The gauge, the north one, is fine." in body
    assert env.get(do.BOT_REWRITE_ENV) == "1"


def test_the_dash_backstop_finds_nothing_to_do_on_his_dashes_alone(tmp_path, monkeypatch):
    ok, status, body, _env = _backstop(tmp_path, monkeypatch, HIS, do.dash_keys(HIS))
    assert ok is False and "no em/en dashes" in status and body is None


def test_the_dash_backstop_on_a_draft_he_never_edited_is_unchanged(tmp_path, monkeypatch):
    ok, status, body, _env = _backstop(tmp_path, monkeypatch, HIS, [])
    assert ok, status
    assert "\u2014" not in body and "after ten, the culvert" in body


def test_the_dash_backstop_marks_its_write_and_holds_his_dashes():
    fn = _fn_body("_auto_rewrite_remove_dashes")
    assert "env={**os.environ, _do.BOT_REWRITE_ENV: \"1\"}" in fn
    assert "_do.own_dash_spans(new_part, _do.keys_for(draft_id))" in fn
    assert "os.environ[_do.BOT_REWRITE_ENV]" not in BOT_SRC
