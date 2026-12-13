"""The work cases' backfill changes nothing the owner sees (issue #381, the
parts design's phase A; preprocessor/case_tree.py, item_tree.py backfill).

One made-up ledger holds work cases (a letter with its request row and
three places, one delivered; a form with no request row; a declined form
with none, closed today; a review whose request row the owner holds and
whose parts are all delivered), two rows that share a mail thread, a reply
owed, a held row and dated work. Every reader below reads the same with
the backfill applied as without it, and again after the way back:

  - the open, stale and recently closed rows the lanes list, and the
    closed rows the scrubber reads;
  - Home: what is left, on hold and done, and each item's choices;
  - the reply queue (the Replies card reads `ledger.py reply-queue`);
  - the local briefing's candidates, and the review packet's records;
  - the close policy's tier and what a case row lets close it, for every
    row and signal (a reply never closes a case row);
  - the draft gate on every thread;
  - the case briefing (each case's view and version) and its cards;
  - the item registry's keys and members, item_context.for_item's parts,
    and the work record's item for each row and case.

The readings also equal tests/fixtures/parts_no_change.json, which the
code before this change wrote (the readers' own edits change nothing for
a ledger with no item), with the `closes_on_derived` word lodge has given
each new row since. All names, addresses and places are made up.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-parts-nc-")   # never the live tree

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "botcore"))

import cases  # noqa: E402
import closure  # noqa: E402
import ledger  # noqa: E402

GOLDEN = REPO / "tests" / "fixtures" / "parts_no_change.json"
NOW = "2026-11-20T17:00:00Z"
NOW_TS = datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc).timestamp()
TODAY = date(2026, 11, 20)
ZONE = ZoneInfo("America/Denver")
SIGNALS = ("user_stated", "user_handled", "duplicate_of", "user_replied_outlook", "user_archived",
           "linked_send", "calendar_match", "inbound_ack:submission-ack", "lapsed", "llm:reconcile",
           "letter_submitted", "letter_case_done", "form_delivered", "form_declined", "review_done")


@pytest.fixture
def world(tmp_path, monkeypatch):
    import closure_policy
    import resident_io as rio
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    import project_store
    monkeypatch.setattr(ledger, "DB_PATH", state / "obligations-ledger.db")
    monkeypatch.setattr(project_store, "DB_PATH", state / "obligations-ledger.db")
    monkeypatch.setattr(ledger, "_install_tree", lambda: tmp_path / "no-tree")
    monkeypatch.setattr(rio, "_owner_check", lambda: False)
    monkeypatch.setattr(ledger, "_is_owner", lambda: True)
    monkeypatch.setattr(ledger, "_row_written", lambda rid, created: None)
    mods = [ledger, closure, cases]
    try:
        import case_tree
        mods.append(case_tree)
    except ImportError:
        pass
    for mod in mods:
        monkeypatch.setattr(mod, "_now", lambda: NOW)
    monkeypatch.setattr(ledger, "local_today", lambda: TODAY)
    # Every reader's day is the pinned one: the reply ages and the cases' "due" words too.
    backlog = ledger.reply_backlog
    monkeypatch.setattr(ledger, "reply_backlog", lambda rows, today=None, **kw: backlog(rows, today or TODAY, **kw))
    import case_surface
    monkeypatch.setattr(case_surface, "today_local", lambda: TODAY)
    # item_context.for_item reads the holds on the real day; a hold here
    # stands for as long as the world is read, as the golden file has it.
    monkeypatch.setattr(ledger, "HOLD_WEEK_DAYS", 100_000)
    import home_deeper
    jobs_for = home_deeper.jobs_for

    def pinned_jobs(fe):
        j = jobs_for(fe)
        j.clock = lambda: NOW_TS
        return j
    monkeypatch.setattr(home_deeper, "jobs_for", pinned_jobs)
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: f"conv-of-{mid}")
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    monkeypatch.setattr(ledger, "_archive_email", lambda mid: {"archived": True})
    monkeypatch.setattr(ledger, "_archive_conversation", lambda conv: {"archived": True})
    monkeypatch.setattr(closure_policy, "state", lambda signal: "")
    monkeypatch.setattr(ledger, "reply_ladder", lambda: dict(ledger.REPLY_LADDER))
    for var in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(var, raising=False)
    import project_dashboard

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc).astimezone(tz) if tz else \
                datetime(2026, 11, 20, 17, 0)
    monkeypatch.setattr(project_dashboard, "datetime", Frozen)
    seq = iter(range(1, 10_000))     # the cases' ids, the same on every run
    monkeypatch.setattr(cases.os, "urandom", lambda n: next(seq).to_bytes(n, "big"))
    c = cases.connect()
    build(c)
    c.commit()
    yield c
    c.close()


def row(c, rid: str, type_: str, *, conv: str = "", sender: str = "", desc: str = "", deadline: str = "",
        status: str = "open", meta: dict | None = None, created: str = "2026-11-10T15:00:00Z") -> None:
    ledger.lodge({"id": rid, "type": type_, "status": status, "description": desc or f"About {rid}",
                  "conversation_id": conv or None, "source_message_id": f"m-{rid}" if conv else None,
                  "from_email": sender or None, "from_name": sender.split("@")[0].title() if sender else None,
                  "deadline": deadline or None, "date_identified": created, "last_action": "",
                  "notes": "", "metadata": meta or {}}, by="detector:test", conn=c,
                 skip=ledger.INTAKE_SKIPS)


def build(c) -> None:
    """The made-up ledger (the module docstring)."""
    # A letter: the student's own request, three places, one delivered.
    row(c, "response-lr1", "response_needed", conv="conv-lr1", sender="pat.student@example.edu",
        desc="Needs response: Letter for my applications")
    lc = cases.ensure_case(c, "letter", "Pat Student", "pat.student@example.edu", actor="intake")
    cases.link_row(c, "response-lr1", lc, role="case", actor="intake")
    row(c, "deadline-lp1", "deadline", conv="conv-lp1", sender="admit@grad.example.edu",
        desc="Recommendation due: Example University", deadline="2026-12-01")
    p1 = cases.add_part(c, lc, "Example University", "2026-12-01", "portal", ledger_id="deadline-lp1",
                        conversation_id="conv-lp1", sender="admit@grad.example.edu", actor="intake")
    p2 = cases.add_part(c, lc, "Sample Institute", "2026-12-10", conversation_id="conv-lp2",
                        sender="apply@sample.example.org", actor="intake")
    cases.add_part(c, lc, "Third College", "2026-12-20", conversation_id="conv-lp3", actor="intake")
    cases.accept(c, lc, actor="owner", quote="yes, I will write it")
    cases.record_delivered(c, p2, "the portal's confirmation", actor="intake")
    del p1
    # A form with no request row of its own: a signing service's mail.
    fc = cases.ensure_case(c, "form", "", "sign@forms.example.com", title="Travel approval",
                           item="env-0001", actor="intake")
    cases.add_part(c, fc, "Travel approval", "2026-11-25", conversation_id="conv-f1",
                   sender="sign@forms.example.com", message_id="m-f1", actor="intake")
    # A declined form, no request row: closed today.
    dc = cases.ensure_case(c, "form", "", "hr@forms.example.com", title="Old survey", item="env-0002",
                           actor="intake")
    cases.add_part(c, dc, "Old survey", "", conversation_id="conv-f2", sender="hr@forms.example.com",
                   message_id="m-f2", actor="intake")
    cases.decline(c, dc, actor="owner", quote="not doing that one")
    # A review: the request row is held by the owner; its one report is in.
    row(c, "task-rv1", "task", conv="conv-rv1", sender="editor@journal.example.org",
        desc="Review invitation: manuscript 1234")
    rc = cases.ensure_case(c, "review", "", "editor@journal.example.org", title="Manuscript 1234",
                           item="MS-1234", actor="intake")
    cases.link_row(c, "task-rv1", rc, role="case", actor="intake")
    rp = cases.add_part(c, rc, "Report", "2026-11-30", conversation_id="conv-rv1",
                        sender="editor@journal.example.org", actor="intake")
    cases.accept(c, rc, actor="owner")
    ledger.patch("task-rv1", meta={"hold": {"at": "2026-11-19T15:00:00Z", "day": "2026-11-19", "inbound": "",
                                             "by": "owner"}}, actor="owner", conn=c)
    del rp
    # Two rows that share a thread, a reply owed, a held row, dated work.
    row(c, "response-s1", "response_needed", conv="conv-s1", sender="sam@example.org",
        desc="Needs response: Seminar date", created="2026-11-14T15:00:00Z")
    row(c, "sched-s1", "scheduling", conv="conv-s1", sender="sam@example.org", desc="Meeting: seminar")
    row(c, "response-x1", "response_needed", conv="conv-x1", sender="alex@example.org",
        desc="Needs response: Data form", created="2026-11-12T15:00:00Z")
    row(c, "task-h1", "task", desc="Send the slides",
        meta={"hold": {"at": "2026-11-19T15:00:00Z", "day": "2026-11-19", "inbound": "", "by": "owner"}})
    row(c, "deadline-d1", "deadline", conv="conv-d1", sender="office@example.org", deadline="2026-11-24",
        desc="Due: travel report")
    # A project holds the letter's request row, one of its places and the
    # review's request row.
    import project_store
    project_store.ensure_schema(c)
    c.execute("INSERT INTO projects (id, name, domain, kind, status, created_at, updated_at) "
              "VALUES ('lab', 'Lab', 'work', 'project', 'active', ?, ?)", (NOW, NOW))
    for lid in ("response-lr1", "deadline-lp1", "task-rv1"):
        project_store.link_ledger(c, "lab", lid)


def _rows() -> list[dict]:
    conn = ledger.guarded_connect(ledger.DB_PATH, read_only=True)
    conn.row_factory = sqlite3.Row
    try:
        return [ledger._row_to_dict(r) for r in conn.execute("SELECT * FROM ledger ORDER BY id")]
    finally:
        conn.close()


def _plain(obj):
    return json.loads(json.dumps(obj, sort_keys=True, default=str))


def _drop(rows: list[dict], *keys) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in keys} for r in rows]


# Keys a reader may now carry on a row it already listed: a part's item
# and its part metadata, an item's work metadata. A dump of whole rows
# shows them (as a dump of any new metadata would); no reader decides by
# them in phase A.
NEW_KEYS = ("parent_id", "part", "work", "days_stale")


def readings(c) -> dict:
    """What every reader in the module docstring gets, as JSON."""
    import briefing_review
    import case_briefing
    import case_surface
    import draft_gate
    import home_items
    import home_screen as H
    import item_context
    import item_registry
    import item_work
    import remote_briefing
    made = getattr(ledger, "made_item", lambda r: False)
    every = _rows()
    open_rows = ledger.get_open_entries()
    out: dict = {
        "open": _drop(open_rows, *NEW_KEYS),
        "open_all": _drop(ledger.get_open_entries(include_plugins=True), *NEW_KEYS),
        "stale": _drop(ledger.get_stale_entries(days=1), *NEW_KEYS),
        "recently_closed": ledger.get_recently_closed(days=3650),
        "closed_brief": ledger.get_closed_entries_brief(),
    }
    replies, by_id, closed = H._ledger_reads(ZONE, NOW_TS)
    src = H.Sources(now=NOW_TS, zone=ZONE, replies=replies, rows=by_id, open_ids=set(by_id), closed=closed)
    left, held, gone = H.left(src), H.on_hold(src), H.done(src, since=0)
    out["home"] = {"replies": _drop(replies, *NEW_KEYS), "left": _drop(left, "_seen", "_age", "_vip", "_why"), "on_hold": held, "done": gone,
                   "closed": [r["id"] for r in closed]}
    out["home_items"] = {x["id"]: home_items.item(src, x["id"]) for x in left + held}
    buf = io.StringIO()
    with redirect_stdout(buf):
        ledger.cmd_reply_queue(SimpleNamespace(min_age=0))
    out["reply_queue"] = buf.getvalue()
    b = {"open_obligations": open_rows, "recently_closed": ledger.get_recently_closed(days=3650)}
    cands = remote_briefing.candidates(b, today=TODAY)
    out["candidates"] = {k: {kk: vv for kk, vv in v.items() if kk not in NEW_KEYS} for k, v in cands.items()}
    ids = [r["id"] for r in every if not made(r)]    # what a briefing can name
    convs = sorted({r["conversation_id"] for r in every if r.get("conversation_id")})
    rec = ledger.records(ids, convs)
    out["review_rows"] = {i: {k: r.get(k) for k in ("id", "type", "status", "deadline", "closed_at",
                                                     "conversation_id", "description")}
                          for i, r in sorted(rec["rows"].items())}
    out["review_items"] = {i: briefing_review.item_record(
        {"ref": i, "ledger_id": i, "conversation_id": rec["rows"][i].get("conversation_id") or "", "line": i,
         "section": "needs"}, rec, level="full", projects=[], draft=None, evidence=[], shed={})
        for i in sorted(rec["rows"])}
    out["tiers"] = {r["id"]: {s: [closure.tier(s, r), cases.signal_allowed(s, r)] for s in SIGNALS}
                    for r in every if not made(r)}
    out["reply_owed"] = {r["id"]: [ledger.reply_owed(r), ledger.closes_on_reply(r), ledger.lapses(r),
                                   cases.is_case_row(r)] for r in every if not made(r)}
    by_conv: dict = {}
    for r in every:
        if r.get("conversation_id") and not made(r):
            by_conv.setdefault(r["conversation_id"], []).append(r["id"])
    out["draft_gate"] = {cv: [draft_gate._case_thread(cv), draft_gate.cron_refusal(
        run_id="cron-morning-briefing-1", conversation_id=cv, ledger_ids=ids_, body="Thanks, done.")]
        for cv, ids_ in sorted(by_conv.items())}
    loaded = case_briefing.load_all(open_only=False)
    out["case_briefing"] = {x["case"]["id"]: {"version": x["version"], "level": x["level"],
                                              "view": case_briefing.view(x, today=TODAY)}
                            for x in loaded}
    live = case_surface.load_cases()
    out["cards"] = case_surface.card_plan(live, {}, TODAY)
    snap = item_context.live_snap(today=TODAY)
    items = item_registry.build(snap)
    out["registry"] = {it.key: sorted(it.rows) for it in items}
    contexts = {}
    for it in items:
        ctx = item_context.for_item(it.key, purpose="screen_item", reader="screen")
        contexts[it.key] = {n: p.data for n, p in sorted(ctx.parts.items())}
    out["for_item"] = contexts
    out["work_items"] = {r["id"]: item_work.item_of(r) for r in open_rows}
    import case_briefing as cb
    import home_deeper
    import project_dashboard
    import web_thread_state
    out["action_requests"] = cb.request_views([c_["id"] for c_ in live], now=NOW_TS)
    out["dashboard"] = {"unfiled": project_dashboard.unfiled_items(), "desk": project_dashboard.build_desk()}
    out["deeper_versions"] = {r["id"]: home_deeper.row_version(r) for r in open_rows}
    out["thread_rows"] = web_thread_state.ledger_rows(ids, convs)
    out["work_items_cases"] = {c_["id"]: item_work.item_of(e) for c_ in live
                               for e in [case_surface.candidate(case_surface.entry(c_, TODAY))]}
    return _plain(out)


def _backfill(c) -> dict:
    import item_tree
    return item_tree.backfill(conn=c)


def test_every_reader_reads_the_same_with_the_backfill_and_after_the_way_back(world):
    import item_tree
    before = readings(world)
    got = _backfill(world)
    assert got["ops"] == {"attach": 6, "make": 2, "promote": 2}, got
    assert not got["problems"]
    after = readings(world)
    for key in before:
        assert after[key] == before[key], key
    item_tree.unbackfill(conn=world)
    assert readings(world) == before


def test_the_readings_equal_what_the_code_before_the_change_read(world):
    """The golden file is what the readers gave on this world before any
    of this change; with no backfill they still give it."""
    got = readings(world)
    want = json.loads(GOLDEN.read_text())
    for key in want:
        assert got[key] == want[key], key


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
