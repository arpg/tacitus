"""The owner's own edit of a draft is not the assistant's draft
(draft_capture.py, graph_actions.py update-draft, item_work.py).

draft_capture keeps the last body the assistant wrote for each draft in
the resident's space; the monthly style report pairs it with what the
owner sent, and the style profiles use it to tell the assistant's writing
from his. An edit the owner saves in a Send card's Edit window runs the
same update-draft as an owner process. It must not become the assistant's
draft there: the assistant's draft stays the before text, his words stay
out of the resident's space, and his edit is recorded owner-side, in the
work record when it is on, where the outcomes join reads it.

Made-up people, ids and words only; nothing reaches Graph, a model or the
real private directory."""
import io
import json
import sqlite3
import sys
import types
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_capture as dc  # noqa: E402
import draft_owner as do  # noqa: E402
import graph_actions as ga  # noqa: E402
import item_work as iw  # noqa: E402
import mail_actions as ma  # noqa: E402
import mail_mediation as mm  # noqa: E402
import resident_io  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ME = "owner@example.edu"
PEER = "ren.okafor@partner.example.net"
DRAFT_ID = "AAMkDraftOne=="
CONV = "conv-gauge-visit"
ASSISTANT = ("Hi Ren,\n\nThe gauge visit works on Thursday morning. The crew will bring the "
             "long ladder and the spare sensor, and we can walk the north bank first.\n\nBest, Kit")
REVISED = ("Hi Ren,\n\nThursday morning works for the gauge visit. The crew brings the long "
           "ladder and the spare sensor; we start on the north bank.\n\nBest, Kit")
# His own words: none of these may land in the resident's space.
HIS = ("Ren, Thursday is fine but make it after ten. Skip the ladder this time, the "
       "culvert is still flooded and I would rather look from the footbridge.\n\nKit")
HIS_WORDS = ("after ten", "culvert", "footbridge")


@pytest.fixture
def env(tmp_path, monkeypatch):
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.delenv(mm.MEDIATED_VERB_ENV, raising=False)
    monkeypatch.delenv("EA_DRAFT_OWNER_EDIT", raising=False)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    monkeypatch.setattr(dc, "STORE", ea / "state" / "draft-bodies")
    monkeypatch.setattr(dc, "_now", lambda: "2026-03-10T15:00:00Z")
    monkeypatch.setattr(ga, "_draft_events", types.SimpleNamespace(record=lambda *a, **k: None))
    patched = []

    def update_draft(mid, body, content_type="Text"):
        patched.append((mid, body))
        return {"id": mid, "conversationId": CONV, "subject": "RE: Gauge visit",
                "from": {"emailAddress": {"address": ME}},
                "toRecipients": [{"emailAddress": {"address": PEER}}],
                "body": {"contentType": "text", "content": body}}
    monkeypatch.setattr(ga, "graph", types.SimpleNamespace(update_draft=update_draft,
                                                           set_draft_recipients=lambda *a, **k: None))
    dc.capture(DRAFT_ID, ASSISTANT, verb="create-reply", conversation_id=CONV,
               subject="RE: Gauge visit", to=[PEER])
    return {"ea": ea, "priv": priv, "tmp": tmp_path, "mp": monkeypatch, "patched": patched}


def _update(env, body):
    """graph_actions update-draft in this process, as an owner process runs it."""
    f = env["tmp"] / "body.txt"
    f.write_text(body, encoding="utf-8")
    args = ga.build_parser().parse_args(["update-draft", "--message-id", DRAFT_ID, "--body", "x",
                                         "--body-file", str(f)])
    with redirect_stdout(io.StringIO()):
        ga.run_verb(args)


def _capture():
    recs = dc.load_all()
    assert len(recs) == 1
    return recs[0]


def _tree_text(root: Path) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted(root.rglob("*"))
                     if p.is_file())


# ── pinned first: the assistant revising its own draft ────────────────

def test_a_lanes_update_draft_replaces_the_before_text(env):
    _update(env, REVISED)
    rec = _capture()
    assert rec["body"] == REVISED and rec["revisions"] == 2
    assert rec["conversation_id"] == CONV and env["patched"] == [(DRAFT_ID, REVISED)]


def test_a_resident_request_through_the_mediator_is_the_assistants_revision(env):
    """The mediator runs a lane's update-draft as the owner. A claim of the
    owner's Edit window in that child's environment is not his: the child
    drops it, and the revision replaces the before text as any lane's does."""
    f = env["tmp"] / "lane-body.txt"
    f.write_text(REVISED, encoding="utf-8")
    env["mp"].setenv(mm.MEDIATED_VERB_ENV, "update-draft")
    env["mp"].setenv("EA_DRAFT_OWNER_EDIT", "1")
    env["mp"].setattr(sys, "argv", ["mail_actions.py", "update-draft", "--provider", "outlook",
                                    "--draft-id", DRAFT_ID, "--body-file", str(f)])
    with redirect_stdout(io.StringIO()):
        assert ma.main() == 0
    assert _capture()["body"] == REVISED


# ── the owner's edit in the card ──────────────────────────────────────

ZONE = ZoneInfo("America/Denver")
T0 = datetime(2026, 3, 10, 16, 0, tzinfo=timezone.utc)   # 10:00 local, a Tuesday


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def owner(env):
    """The bot's own process (the owner's), with the work record on and its
    clock pinned."""
    clock = Clock(T0)
    env["mp"].setattr(dc, "_is_owner", lambda: True)
    env["mp"].setattr(do, "_is_owner", lambda: True)
    env["mp"].setattr(iw, "_owner", lambda: True)
    env["mp"].setattr(iw, "enabled", lambda: True)
    env["mp"].setattr(iw, "_now", clock)
    env["mp"].setattr(iw, "_zone", lambda: ZONE)
    env["mp"].setattr(iw, "_ENV_SECRETS", None)
    env["mp"].setenv(dc.OWNER_EDIT_ENV, "1")
    env["clock"] = clock
    return env


def _edits(env):
    base = env["priv"] / iw.DIRNAME
    return [(m, r) for m, _o, r in iw.records(base) if r.get("kind") == "edit"] if base.is_dir() else []


def _sent(text, when="2026-03-10T17:00:00Z"):
    return {"id": "s-1", "conversationId": CONV, "sentDateTime": when, "subject": "RE: Gauge visit",
            "from": {"emailAddress": {"address": ME}},
            "toRecipients": [{"emailAddress": {"address": PEER}}],
            "body": {"contentType": "text", "content": text}}


def test_an_owner_edit_keeps_the_assistants_draft_as_the_before_text(owner):
    _update(owner, HIS)
    rec = _capture()
    assert rec["body"] == ASSISTANT and rec["revisions"] == 1, "the capture is the assistant's draft"
    assert owner["patched"] == [(DRAFT_ID, HIS)], "the draft in the mailbox has his text"
    # the pair is the assistant's draft against what he sent: edited
    import style_analysis as sa
    pairs = dc.pair_with_sent([_sent(HIS)])
    assert len(pairs) == 1 and pairs[0]["drafted"].startswith("Hi Ren") and "culvert" in pairs[0]["sent"]
    assert pairs[0]["overlap_pct"] < 98
    owner["mp"].setattr(dc, "purge", lambda *a, **k: 0)
    summary = sa.harvest_edits([_sent(HIS)])
    assert summary["pairs"] == 1 and summary["untouched"] == 0, "counted as edited, not as sent unedited"


def test_none_of_his_text_lands_in_the_residents_space(owner):
    _update(owner, HIS)
    _update(owner, HIS + "\nOne more line about the culvert.")
    resident = _tree_text(owner["ea"])
    assert not any(w in resident for w in HIS_WORDS)
    # owner-side, in the work record: the assistant's draft and his text
    edits = _edits(owner)
    assert len(edits) == 2 and all(r["where"] == iw.CARD_EDIT for _m, r in edits)
    month, rec = edits[0]
    base = owner["priv"] / iw.DIRNAME
    assert iw.blob(month, rec["input"], base) == ASSISTANT and iw.blob(month, rec["output"], base) == HIS
    assert rec["purpose"] == "work" and rec["draft_id"] == DRAFT_ID
    assert rec["items"][0]["key"] == f"conv:{CONV}" and rec["items"][0]["keep"]
    assert all(p.stat().st_mode & 0o077 == 0 for p in base.rglob("*") if p.is_file())


def test_forget_takes_his_edit_and_its_texts_out_of_the_work_record(owner):
    _update(owner, HIS)
    base = owner["priv"] / iw.DIRNAME
    assert len(_edits(owner)) == 1 and list(base.rglob("blobs/*"))
    got = iw.forget(f"conv:{CONV}", yes=True)
    assert got["records_removed"] == 1 and got["blobs_removed"] == 2
    assert _edits(owner) == [] and not list(base.rglob("blobs/*"))


def test_his_edit_carries_the_keep_decision_of_the_thread(owner):
    """A recipient on the keep list: the record says `local`. The record is
    owner-private either way; nothing goes to the resident's space."""
    import mail_privacy as mp
    import owner_trust
    import preferences as prefs
    import privacy_rules as pr
    import remote_llm as rl
    owner["mp"].setattr(rl, "_owner", lambda: True)
    owner["mp"].setattr(rl, "_breaker", lambda *a: None)
    owner["mp"].setattr(rl, "api_key", lambda: "")
    owner["mp"].setattr(prefs, "PREFS_FILE", owner["ea"] / "config" / "preferences.json")
    owner["mp"].setattr(mp, "_user_addresses", lambda: {ME})

    def keep_list(domains):
        cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
               "keep_from_frontier": {"domains": domains, "addresses": [], "admissions": True}}
        owner_trust.write_owner_file(owner["priv"] / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
        mp._INDEX_CACHE.update(mtime=None, index=None)
        pr.reset()
    keep_list([])
    _update(owner, HIS)
    keep_list(["partner.example.net"])
    _update(owner, HIS)
    levels = [r["items"][0]["keep"] for _m, r in _edits(owner)]
    assert levels == ["full", "local"]
    assert not any(w in _tree_text(owner["ea"]) for w in HIS_WORDS)


def test_a_resident_process_keeps_the_before_text_and_records_nothing(owner):
    owner["mp"].setattr(dc, "_is_owner", lambda: False)
    _update(owner, HIS)
    assert _capture()["body"] == ASSISTANT and _edits(owner) == []
    assert not any(w in _tree_text(owner["ea"]) for w in HIS_WORDS)


def test_a_lane_after_his_edit_leaves_his_text_and_the_before_text(owner):
    """A lane's revision after his edit no longer replaces his text
    (draft_owner, tests/test_draft_owner_protect.py): the mailbox keeps his
    words and the capture keeps the assistant's draft."""
    _update(owner, HIS)
    owner["mp"].delenv(dc.OWNER_EDIT_ENV)
    _update(owner, REVISED)
    assert owner["patched"] == [(DRAFT_ID, HIS)]
    assert _capture()["body"] == ASSISTANT and len(_edits(owner)) == 1


def _ledger(rows, events):
    import closure
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY, conversation_id TEXT, status TEXT, "
                 "updated_at TEXT, last_action TEXT)")
    conn.executemany("INSERT INTO ledger VALUES (?,?,?,?,?)", rows)
    closure.ensure_schema(conn)
    for ts, eid, kind, signal, note, actor in events:
        closure.record_event(conn, eid, kind, signal=signal, note=note, actor=actor, ts=ts)
    return conn


def _z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_work_records_outcome_says_sent_after_edit(owner):
    iw.shown("briefing:morning-briefing", [(iw.item(rows=["r-gauge"], conv=CONV), "top", 1),
                                           (iw.item(rows=["r-other"], conv="conv-other"), "top", 2)])
    owner["clock"].at = T0 + timedelta(minutes=20)
    _update(owner, HIS)                       # his edit in the card, then Send
    conn = _ledger(
        rows=[("r-gauge", CONV, "closed", _z(T0), ""), ("r-other", "conv-other", "closed", _z(T0), "")],
        events=[(_z(T0 + timedelta(hours=1)), "r-gauge", "close", "linked_send",
                 "Email sent via EA Send button", "bot"),
                (_z(T0 + timedelta(hours=2)), "r-other", "close", "linked_send",
                 "Email sent via EA Send button", "bot")])
    owner["clock"].at = T0 + timedelta(days=4)
    got = iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={DRAFT_ID: ["r-gauge"]},
                      draft_outcomes=([], {}))
    outs = {o["items"][0]["key"]: o for _m, _o, o in iw.records(owner["priv"] / iw.DIRNAME)
            if o.get("kind") == "outcome"}
    assert outs[f"conv:{CONV}"]["act"] == "sent_after_edit"
    assert outs["conv:conv-other"]["act"] == "sent", "no edit in the card, no send measure: a send"
    assert got["acts"] == {"sent_after_edit": 1, "sent": 1} and got["misses"] == 0


def test_an_edit_names_only_the_first_send_after_it(owner):
    owner["clock"].at = T0 - timedelta(days=1)
    _update(owner, HIS)
    events = [(_z(T0 - timedelta(hours=20)), "r-gauge", "close", "linked_send", "sent", "bot"),
              (_z(T0 + timedelta(hours=1)), "r-gauge", "close", "linked_send", "sent", "bot")]
    acts = iw.owner_acts(T0 - timedelta(days=2), T0 + timedelta(days=1),
                         conn=_ledger([("r-gauge", CONV, "closed", _z(T0), "")], events),
                         drafts_rows={}, draft_outcomes=([], {}), base=owner["priv"] / iw.DIRNAME)
    assert [a["act"] for a in acts] == ["sent", "sent_after_edit", "sent"]


# ── the wiring ────────────────────────────────────────────────────────

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _fn_body(name: str) -> str:
    start = BOT_SRC.index(f"\ndef {name}(")
    end = BOT_SRC.find("\ndef ", start + 1)
    return BOT_SRC[start:end]


def test_the_edit_window_marks_its_update_draft_as_the_owners():
    edit = _fn_body("_apply_draft_edit")
    assert "env={**os.environ, _dc.OWNER_EDIT_ENV: \"1\"}" in edit and '"update-draft"' in edit
    # the marker is set on that one child, never in the bot's own environment
    assert "os.environ[_dc.OWNER_EDIT_ENV]" not in BOT_SRC and "putenv" not in edit


def test_the_send_card_reads_the_draft_from_the_mailbox_not_the_capture():
    """The card's fingerprint, the one-time token and the registry come from
    the draft as the mail service holds it: no Send path reads the capture."""
    lines = [i for i, line in enumerate(BOT_SRC.splitlines()) if "draft_capture" in line]
    start = BOT_SRC[:BOT_SRC.index("\ndef _apply_draft_edit(")].count("\n") + 1
    end = start + _fn_body("_apply_draft_edit").count("\n")
    assert all(start <= i <= end for i in lines)
    assert "--with-fingerprint" in _fn_body("_fetch_draft_body")


def test_a_mediated_child_drops_the_claim_in_both_mail_tools():
    ga_src = (ROOT / "preprocessor" / "graph_actions.py").read_text(encoding="utf-8")
    main = ga_src[ga_src.index('if __name__ == "__main__":\n    parser = build_parser()'):]
    assert main.index("check_child_parse") < main.index("_draft_capture.drop_owner_claim(_mediated)") \
        < main.index("run_verb(args)")
    ma_src = (ROOT / "preprocessor" / "mail_actions.py").read_text(encoding="utf-8")
    body = ma_src[ma_src.index("def main() -> int:"):]
    assert body.index("check_child_parse") < body.index("drop_owner_claim(_mediated)") \
        < body.index("args.func(args)")
