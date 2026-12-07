"""Meetings with an item's people (calendar_people, item_context's calendar
part, ledger's `--before-event`): the incident replayed on made-up data (a
note "before our meeting" at 18:35 local, the meeting 16 days out, two
days past the 14 days a model once chose), a follow-up tied to it dated
before it and moving with it, a lookup that finds none saying so and a tie
to a meeting that was not found refused, a merged person's second address,
a title alone as possible, a kept item's lines, the budgets, one read for
a pack, the mediated verb, and the owner's local day. A pinned clock;
made-up example.org people; no calendar is read but the test's own."""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ledger  # noqa: E402
import remote_briefing  # noqa: E402,F401  (first: it puts botcore's own path in place)
import admissions_filter  # noqa: E402
import calendar_people as CP  # noqa: E402
import cases  # noqa: E402
import closure  # noqa: E402
import item_context as ic  # noqa: E402
import item_registry as R  # noqa: E402
import owner_trust  # noqa: E402
import people as P  # noqa: E402
import project_store  # noqa: E402
import remote_llm  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)

# 18:35 on Nov 30 on the owner's clock (America/Denver): Dec 1 in UTC.
NOW = datetime(2026, 12, 1, 1, 35, tzinfo=timezone.utc)
NOWS = "2026-12-01T01:35:00Z"
OWNER = "owner@example.edu"
KIT, KIT2 = "kit.moreau@example.org", "kmoreau@lab.example.net"
ADA = "ada.quill@example.org"
# The meeting with Kit: Wed Dec 16, 10:00 to 10:30 on his clock (16 days out).
MEET = CP.event(id="AAMkMeetKit" + "x" * 40, calendar="outlook", start="2026-12-16T17:00:00Z",
                end="2026-12-16T17:30:00Z", title="Budget check-in", others=[KIT])
# What a 14-day read held: other meetings, none with Kit.
NOISE = [CP.event(id=f"AAMkNoise{i}" + "y" * 40, calendar="outlook", start=f"2026-12-0{i}T16:00:00Z",
                  end=f"2026-12-0{i}T17:00:00Z", title="Lab meeting", others=[ADA]) for i in range(2, 9)]
LAST = CP.event(id="AAMkPastKit" + "z" * 40, calendar="g1@example.com", start="2026-11-02T21:00:00Z",
                end="2026-11-02T22:00:00Z", title="Kickoff", others=[KIT])


class Cal:
    """Made-up calendars: every read counted, the window applied."""

    def __init__(self, events, unread=()):
        self.events, self.unread, self.reads, self.gets = list(events), list(unread), 0, 0

    def read(self, start, end):
        self.reads += 1
        got = [e for e in self.events if start <= CP._start(e) <= end]
        return got, ["outlook", "g1@example.com"], list(self.unread)

    def get(self, calendar, event_id):
        self.gets += 1
        return next((e for e in self.events if e["id"] == event_id and e["calendar"] == calendar), None)


def _ledger(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    conn.executescript(project_store.SCHEMA)
    for stmt in cases.SCHEMA:
        conn.execute(stmt)
    closure.ensure_schema(conn)
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def world(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    ea = tmp_path / "ea"
    (ea / "state").mkdir(parents=True)
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": OWNER, "timezone": "America/Denver"}))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(remote_llm, "_owner", lambda: True)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    import resident_io
    monkeypatch.setattr(resident_io, "_via_child", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", _ledger(tmp_path / "obligations-ledger.db"))
    import mail_tagger
    monkeypatch.setattr(mail_tagger, "_user_addresses", lambda: {OWNER})
    monkeypatch.setattr(admissions_filter, "_user_addresses", lambda: {OWNER})
    monkeypatch.setattr(admissions_filter, "STATE_FILE", priv / "admissions-filter.json")
    monkeypatch.setattr(ledger, "_now", lambda: NOWS)
    monkeypatch.setattr(closure, "_now", lambda: NOWS)
    monkeypatch.setattr(ledger, "_row_written", lambda *a, **k: None)
    monkeypatch.setattr(ledger, "_derive_conversation_id", lambda mid: f"conv-of-{mid}")
    monkeypatch.setattr(ledger, "_graph_cli", lambda *a: pytest.fail(f"a mail read: {a}"))
    monkeypatch.setattr(P, "_record_index", lambda: {"by_id": {}, "by_conv": {}, "by_key": {}})
    monkeypatch.setattr(P, "_now", lambda: NOW)
    monkeypatch.setattr(CP, "_owner_turn", lambda: False)
    for k in ("EA_RUN_ID", "EA_PLUGIN_NAME", "EA_ROOM_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    CP.clear_cache()
    P.build(now=NOW)
    yield tmp_path
    CP.clear_cache()


def calendars(monkeypatch, events, unread=()) -> Cal:
    cal = Cal(events, unread)
    monkeypatch.setattr(CP, "SOURCE", cal)
    CP.clear_cache()
    return cal


def lodge_row(rid="response-kit1", sender=KIT, name="Kit Moreau", conv="c-kit", **meta) -> str:
    ledger.lodge({"id": rid, "type": "response_needed", "from_email": sender, "from_name": name,
                  "source_message_id": f"m-{rid}", "conversation_id": conv, "description": "The budget table",
                  "notes": "Wants the table before they meet.", "metadata": meta},
                 by="detector:needs-reply", verb="intake", skip=ledger.INTAKE_SKIPS)
    return rid


def block(rid, purpose="home_note", turn=None):
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        rows = {r["id"]: r for r in ledger.get_open_entries()}
        snap = R.Snap(today=date(2026, 11, 30), rows=rows)
        return ic.block(("row", rid), purpose=purpose, row=rid, turn=turn, snap=snap, conn=conn,
                        records=False, now=NOW)
    finally:
        conn.close()


def cli(monkeypatch, capsys, *argv) -> tuple[int, dict]:
    monkeypatch.setattr(sys, "argv", ["ledger.py", *argv])
    monkeypatch.setattr(CP, "datetime", _Pinned)
    rc = ledger.main()
    out = capsys.readouterr().out.strip().splitlines()
    return rc, json.loads(out[-1]) if out else {}


class _Pinned(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def row(rid) -> dict:
    return ledger.get_entry(rid)


def events_of(rid) -> list[dict]:
    conn = sqlite3.connect(str(ledger.DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM ledger_events WHERE entry_id = ? ORDER BY seq",
                                              (rid,))]
    finally:
        conn.close()


# ── the incident, replayed ───────────────────────────────────────────

def test_the_home_note_block_names_the_meeting_sixteen_days_out(world, monkeypatch):
    cal = calendars(monkeypatch, NOISE + [MEET, LAST])
    rid = lodge_row()
    text, ctx = block(rid)
    lines = text.splitlines()
    head = [x for x in lines if x.startswith("Meetings with the item's people")]
    assert head == ["Meetings with the item's people (his calendars, times on his clock, America/Denver; data):"]
    assert f'- Next: Wed 2026-12-16 10:00-10:30, with Kit Moreau (asker), certain: "Budget check-in" ' \
           f'(event id {MEET["id"]})' in lines
    assert '- Last: Mon 2026-11-02 14:00-15:00, with Kit Moreau (asker): "Kickoff"' in lines
    assert ic.CAL_TIE in lines
    assert "Lab meeting" not in text and "@" not in "\n".join(head)
    assert len(text) <= ic.BLOCK_CHARS["home_note"]
    assert ctx.views["calendar"] == "full" and cal.reads == 1
    # the part: certain, who of the item's people, never an address
    part = ctx.parts["calendar"]
    assert part.data["status"] == "found" and part.data["next"][0]["match"] == "certain"
    assert part.data["status"] in CP.STATUSES and part.data["next"][0]["match"] in CP.MATCHES
    assert part.data["next"][0]["with"] == [{"role": "asker", "person": P.person_for("mail", KIT),
                                             "name": "Kit Moreau"}]
    assert "@" not in json.dumps(part.data)


def test_a_follow_up_tied_to_the_meeting_is_dated_before_it_and_moves_with_it(world, monkeypatch, capsys):
    cal = calendars(monkeypatch, NOISE + [MEET, LAST])
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-kit-table", "--type", "follow_up",
                  "--description", "Send Kit the budget table before the meeting",
                  "--person", f"asker:{KIT}", "--before-event", MEET["id"])
    assert rc == 0, out
    r = row("follow_up-kit-table")
    assert r["deadline"] == "2026-12-15" and ledger.row_date(r) == "2026-12-15"
    assert r["before_event"] == {"id": MEET["id"], "calendar": "outlook", "start": "2026-12-16T17:00:00Z",
                                 "all_day": False, "lead_days": 1, "why": "with_people", "checked_at": NOWS}
    assert "due 2026-12-15" in out["tied"] and r["before_event"]["why"] in CP.TIE_WHY
    # the meeting moves two days later: the date follows, one event
    cal.events = [e if e["id"] != MEET["id"] else dict(MEET, start="2026-12-18T17:00:00Z",
                                                        end="2026-12-18T17:30:00Z") for e in cal.events]
    CP.clear_cache()
    before = len(events_of("follow_up-kit-table"))
    rep = CP.follow(apply=False, now=NOW)
    assert rep["moved"] == ["follow_up-kit-table"] and row("follow_up-kit-table")["deadline"] == "2026-12-15"
    rep = CP.follow(apply=True, now=NOW)
    assert rep["moved"] == ["follow_up-kit-table"]
    r = row("follow_up-kit-table")
    assert r["deadline"] == "2026-12-17" and r["before_event"]["start"] == "2026-12-18T17:00:00Z"
    evs = events_of("follow_up-kit-table")[before:]
    assert len(evs) == 1 and evs[0]["kind"] == "update" and evs[0]["actor"] == CP.FOLLOW_ACTOR
    assert json.loads(evs[0]["evidence"])["what"] == CP.MOVED
    # nothing moved: nothing written
    assert CP.follow(apply=True, now=NOW)["moved"] == [] and len(events_of("follow_up-kit-table")) == before + 1
    # the hold rule reads the derived date as the row's date: a hold he put on it
    # ends when the meeting's date comes near (held days before it, inside the week)
    held = dict(r, hold={"at": NOWS, "day": "2026-12-10"})
    assert ledger.is_held(held, date(2026, 12, 14)) and not ledger.is_held(held, date(2026, 12, 15))
    # a calendar that cannot be read changes nothing
    cal.unread = ["outlook"]
    CP.clear_cache()
    assert CP.follow(apply=True, now=NOW)["unread"] == ["follow_up-kit-table"]
    cal.unread = []
    # the meeting is gone: the row needs him today, his hold ends
    ledger.patch("follow_up-kit-table", meta={ledger.HOLD: {"at": NOWS, "day": "2026-11-30"}}, actor="owner")
    cal.events = [e for e in cal.events if e["id"] != MEET["id"]]
    CP.clear_cache()
    rep = CP.follow(apply=True, now=NOW)
    assert rep["gone"] == ["follow_up-kit-table"]
    r = row("follow_up-kit-table")
    assert r["deadline"] == "2026-11-30" and r["before_event"]["gone"] == NOWS and ledger.HOLD not in r
    assert r["last_action"].startswith("The meeting it was tied to is gone.")
    assert json.loads(events_of("follow_up-kit-table")[-1]["evidence"])["what"] == CP.GONE
    assert CP.follow(apply=True, now=NOW)["tied"] == 0
    # the reconciler's tick runs the same pass
    import calendar_reconciler
    assert calendar_reconciler.follow_tied_rows(apply=False)["tied"] == 0


def test_with_no_meeting_the_block_says_none_and_a_tied_follow_up_is_refused(world, monkeypatch, capsys):
    calendars(monkeypatch, NOISE + [LAST])
    rid = lodge_row()
    text, _ = block(rid)
    assert ("Meetings with the item's people (his calendars, times on his clock, America/Denver; data): none "
            "with Kit Moreau (asker) in the next 90 days; every calendar was read (2 calendars).") in text
    assert ic.CAL_NONE in text and ic.CAL_TIE not in text
    assert '- Last: Mon 2026-11-02 14:00-15:00, with Kit Moreau (asker): "Kickoff"' in text
    before = ledger.get_entry("follow_up-guess")
    for event_id in ("AAMkNotOnAnyCalendar", NOISE[0]["id"]):      # no such meeting; one with someone else
        rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-guess", "--type", "follow_up",
                      "--description", "Send Kit the table", "--person", f"asker:{KIT}",
                      "--before-event", event_id)
        assert rc == 1 and "nothing is tied" in out["error"]
    assert before is None and ledger.get_entry("follow_up-guess") is None
    # a meeting that is over, and one with a date given by hand beside it
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-guess", "--type", "follow_up",
                  "--description", "x", "--person", f"asker:{KIT}", "--before-event", LAST["id"])
    assert rc == 1 and "over" in out["error"]
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-guess", "--type", "follow_up",
                  "--description", "x", "--deadline", "2026-12-07", "--before-event", LAST["id"])
    assert rc == 1 and out["error"] == ledger.TIE_DEADLINE_REFUSED
    # the tie is never written by hand
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-guess", "--type", "follow_up",
                  "--description", "x", "--set", "before_event={\"id\": \"x\"}")
    assert rc == 1 and out["error"] == ledger.TIE_REFUSED
    with pytest.raises(ValueError):
        ledger.patch(rid, meta={"before_event": {"id": "x"}}, actor="owner")
    # with no calendar read, never "none"
    calendars(monkeypatch, [], unread=["outlook"])
    text, _ = block(rid)
    assert "none with" not in text and "could not be read now" in text and ic.CAL_UNREAD in text


def test_a_tied_rows_date_is_not_written_by_hand_and_none_unties_it(world, monkeypatch, capsys):
    calendars(monkeypatch, [MEET])
    rid = lodge_row()
    rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--before-event", MEET["id"], "--lead-days", "3")
    assert rc == 0 and row(rid)["deadline"] == "2026-12-13"
    rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--deadline", "2026-12-01")
    assert rc == 1 and out["error"] == ledger.TIE_DEADLINE_REFUSED
    ledger.patch(rid, {"deadline": "2026-12-01", "notes": "a case's due date"}, actor="code:cases")
    assert row(rid)["deadline"] == "2026-12-13" and row(rid)["notes"] == "a case's due date"
    rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--lead-days", "2")
    assert rc == 0 and row(rid)["deadline"] == "2026-12-14"
    rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--before-event", "none")
    assert rc == 0 and "before_event" not in row(rid) and row(rid)["deadline"] == "2026-12-14"
    rc, out = cli(monkeypatch, capsys, "update", "--id", rid, "--deadline", "2026-12-01")
    assert rc == 0 and row(rid)["deadline"] == "2026-12-01"


# ── identity ─────────────────────────────────────────────────────────

def test_a_second_address_of_a_merged_person_is_the_same_person(world, monkeypatch):
    other = CP.event(id="AAMkSecondAddr" + "q" * 40, calendar="g1@example.com", start="2026-12-10T18:00:00Z",
                     end="2026-12-10T19:00:00Z", title="Lab visit", others=[KIT2])
    calendars(monkeypatch, [other])
    rid = lodge_row()
    a, b = P.person_for("mail", KIT), P.ensure_ident("mail", KIT2)
    text, _ = block(rid)
    assert "none with Kit Moreau (asker)" in text           # two persons: no match
    P.merge(a, b, by="owner:test", now=NOW)
    CP.clear_cache()
    text, ctx = block(rid)
    assert '- Next: Thu 2026-12-10 11:00-12:00, with Kit Moreau (asker), certain: "Lab visit"' in text
    got = CP.events_with([KIT], now=NOW)                        # the verb, by the first address
    assert got["status"] == "found" and got["people"][0]["next"][0]["id"] == other["id"]
    assert KIT2 not in json.dumps(got)                          # never an address the caller did not give


def test_a_name_in_a_title_alone_is_possible_never_certain(world, monkeypatch, capsys):
    coffee = CP.event(id="AAMkCoffee" + "c" * 40, calendar="outlook", start="2026-12-09T22:00:00Z",
                      end="2026-12-09T22:30:00Z", title="Coffee: Moreau, Kit", others=[])
    with_ada = CP.event(id="AAMkAdaKit" + "d" * 40, calendar="outlook", start="2026-12-11T22:00:00Z",
                        end="2026-12-11T22:30:00Z", title="Kit Moreau and Ada", others=[ADA])
    calendars(monkeypatch, [coffee, with_ada])
    rid = lodge_row()
    assert CP.match(coffee, CP.resolve([P.person_for("mail", KIT)])[0]) == "possible"
    assert CP.match(with_ada, CP.resolve([KIT])[0]) == ""       # others on it, Kit not among them
    text, ctx = block(rid)
    assert ctx.parts["calendar"].data["status"] == "possible"
    assert "none certain with Kit Moreau (asker) in the next 90 days. Possible only:" in text
    assert ("- Possible: Wed 2026-12-09 15:00-15:30, with Kit Moreau (asker), possible (only its title names "
            "them; it lists no one)") in text
    assert ic.CAL_POSSIBLE in text and ic.CAL_TIE not in text
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-coffee", "--type", "follow_up",
                  "--description", "x", "--person", f"asker:{KIT}", "--before-event", coffee["id"])
    assert rc == 1 and "only its title names them" in out["error"]
    # named by the owner, in a turn he started: tied
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-coffee", "--type", "follow_up",
                  "--description", "x", "--person", f"asker:{KIT}", "--before-event", coffee["id"],
                  "--owner-named")
    assert rc == 1                                              # the flag alone proves nothing
    monkeypatch.setattr(CP, "_owner_turn", lambda: True)
    rc, out = cli(monkeypatch, capsys, "add", "--id", "follow_up-coffee", "--type", "follow_up",
                  "--description", "x", "--person", f"asker:{KIT}", "--before-event", coffee["id"],
                  "--owner-named")
    assert rc == 0 and row("follow_up-coffee")["before_event"]["why"] == "owner_named"


# ── the keep rule and the budgets ────────────────────────────────────

def test_a_kept_items_lines_carry_times_and_references_never_titles_or_addresses(world, monkeypatch):
    calendars(monkeypatch, [MEET, LAST])
    rid = lodge_row("response-kept1", kept_level="Kept on your machine")
    text, ctx = block(rid)                                       # a lane on its own
    assert ctx.level == "local" and ctx.views["calendar"] == "fixed line"
    pid = P.person_for("mail", KIT)
    assert f"- Next: Wed 2026-12-16 10:00-10:30, with {pid} (asker), certain (event id {MEET['id']})" in text
    assert "Budget check-in" not in text and "Kickoff" not in text and "Kit Moreau" not in text
    assert "@" not in "\n".join(x for x in text.splitlines() if "Meeting" in x or x.startswith("- "))
    assert ic.calendar_block(("row", rid), purpose="deeper", level="local", now=NOW)[1].startswith(
        "- Next: Wed 2026-12-16 10:00-10:30, with " + pid)
    # the same item at facts: the name, still no title
    rid = lodge_row("response-facts1", conv="c-kit-facts", kept_level="Facts only")
    text, ctx = block(rid)
    assert ctx.views["calendar"] == "facts" and "with Kit Moreau (asker), certain" in text
    assert "Budget check-in" not in text


def _kept_draft_context():
    """ea-chat-bot.py's _reply_kept_context, on its own."""
    from preprocessor import chat as _chat

    class _Log:
        def warning(self, *a, **k):
            pytest.fail(f"the Draft turn's meetings were not read: {a}")
    src = bot_source.text()
    start = src.index("def _reply_kept_context(")
    ns = {"_chat": _chat, "log": _Log()}
    exec(src[start:src.index("\ndef ", start + 10)], ns)
    return ns["_reply_kept_context"]


def test_a_kept_items_draft_turn_carries_its_meetings_as_its_level_allows(world, monkeypatch):
    import keep_gate
    monkeypatch.setattr(keep_gate, "_records", lambda: (lambda item: "full"))
    calendars(monkeypatch, [MEET, LAST])
    rid = lodge_row()
    pid = P.person_for("mail", KIT)
    head = "Meetings with the item's people (his calendars, times on his clock, America/Denver; data):"
    nxt = f"- Next: Wed 2026-12-16 10:00-10:30, with {{who}} (asker), certain{{title}} (event id {MEET['id']})"
    last = "- Last: Mon 2026-11-02 14:00-15:00, with {who} (asker){title}"
    want = {
        "local": [head, nxt.format(who=pid, title=""), last.format(who=pid, title=""), ic.CAL_TIE],
        "facts": [head, nxt.format(who="Kit Moreau", title=""), last.format(who="Kit Moreau", title=""),
                  ic.CAL_TIE],
        "summary": [head, nxt.format(who="Kit Moreau", title=': "Budget check-in"'),
                    last.format(who="Kit Moreau", title=': "Kickoff"'), ic.CAL_TIE],
    }
    for level, lines in want.items():
        assert ic.calendar_block(("row", rid), purpose="chat_item", level=level, now=NOW) == lines, level
    monkeypatch.setattr(CP, "datetime", _Pinned)
    monkeypatch.setattr(ic, "datetime", _Pinned)
    entry = {"id": rid, "message_id": f"m-{rid}", "conversation_id": "c-kit", "from": KIT,
             "from_name": "Kit Moreau", "subject": "The budget table"}
    tail = ("Its text, summary and notes stay there; do not read the thread or the row's notes. Write the "
            "brief from the owner's words in this prompt (with none, the brief says: answer their latest "
            "message as the owner would), then run email_writer.py with these ids and `--ledger-id "
            f"{rid}`: the local writer reads the thread on the owner's machine and makes the draft itself.")
    ids = [f"Message id: m-{rid}", "Conversation id: c-kit"]
    assert _kept_draft_context()(entry, "local").splitlines() == [
        f"Ledger item {rid}: a reply on a thread kept on the owner's machine; nothing of its text leaves it.",
        *ids, *want["local"], tail]
    assert _kept_draft_context()(entry, "facts").splitlines() == [
        f"Ledger item {rid}: a reply on a thread kept on the owner's machine (facts only).",
        f"From: Kit Moreau <{KIT}>", "Subject: The budget table", *ids, *want["facts"], tail]


def test_the_hand_off_carries_the_meetings_within_its_budget(world, monkeypatch):
    calendars(monkeypatch, [MEET, LAST])
    rid = lodge_row()
    text, ctx = block(rid, purpose="handoff")
    lines = text.splitlines()
    at = lines.index("Meetings with the item's people (his calendars, times on his clock, America/Denver; data):")
    assert lines[at:at + 4] == [
        lines[at],
        f'- Next: Wed 2026-12-16 10:00-10:30, with Kit Moreau (asker), certain: "Budget check-in" '
        f'(event id {MEET["id"]})',
        '- Last: Mon 2026-11-02 14:00-15:00, with Kit Moreau (asker): "Kickoff"', ic.CAL_TIE]
    assert ctx.views["calendar"] == "full" and len(text) <= ic.BLOCK_CHARS["handoff"]
    # a hand-off is a lane on its own: a kept item's lines carry times and references alone
    kept = lodge_row("response-kept2", conv="c-kit-kept", kept_level="Kept on your machine")
    text, ctx = block(kept, purpose="handoff")
    assert ctx.views["calendar"] == "fixed line"
    assert f"- Next: Wed 2026-12-16 10:00-10:30, with {P.person_for('mail', KIT)} (asker), certain " \
           f"(event id {MEET['id']})" in text.splitlines()
    assert "Budget check-in" not in text and "Kit Moreau" not in text
    # over its budget the meetings keep their head, the next one and the rule
    ledger.patch(rid, {"notes": "n " * 3000, "description": "d " * 600}, actor="owner")
    text, _ = block(rid, purpose="handoff")
    assert len(text) <= ic.BLOCK_CHARS["handoff"] and "- Next: " in text and ic.CAL_TIE in text


def test_the_block_keeps_its_budget_and_drops_the_further_meetings_first(world, monkeypatch):
    many = [CP.event(id=f"AAMkMany{i}" + "m" * 140, calendar="outlook", start=f"2026-12-1{i}T17:00:00Z",
                     end=f"2026-12-1{i}T17:30:00Z", title="T" * 200, others=[KIT]) for i in range(5)]
    calendars(monkeypatch, many + [LAST])
    rid = lodge_row()
    text, _ = block(rid)
    assert "- Then: " in text and "- Last: " in text
    for line in text.splitlines():
        if line.startswith(("- Next", "- Then", "- Last")):
            assert len(line) <= ic.CALENDAR_LINE_CHARS
    full = len(text)
    # over its budget: the further meeting goes first, then the last one, then the notes are cut
    monkeypatch.setitem(ic.BLOCK_CHARS, "home_note", full - 20)
    text, _ = block(rid)
    assert "- Then: " not in text and "- Last: " in text and "Notes: Wants the table" in text
    monkeypatch.setitem(ic.BLOCK_CHARS, "home_note", full - 400)
    text, _ = block(rid)
    assert "- Then: " not in text and "- Last: " not in text and "- Next: " in text
    monkeypatch.setitem(ic.BLOCK_CHARS, "home_note", 3000)
    ledger.patch(rid, {"notes": "n " * 2000, "description": "d " * 400}, actor="owner")
    text, _ = block(rid)
    assert len(text) <= ic.BLOCK_CHARS["home_note"]
    assert "- Next: " in text and ic.CAL_TIE in text and "Conversation id: c-kit" in text


def test_one_read_of_the_calendars_serves_every_item_of_a_pack(world, monkeypatch):
    cal = calendars(monkeypatch, [MEET, LAST])
    a = lodge_row()
    b = lodge_row("response-ada1", sender=ADA, name="Ada Quill", conv="c-ada")
    conn = sqlite3.connect(str(ledger.DB_PATH))
    try:
        rows = {r["id"]: r for r in ledger.get_open_entries()}
        snap = R.Snap(today=date(2026, 11, 30), rows=rows)
        got = ic.for_items([("row", a), ("row", b)], purpose="review", reader="hosted", snap=snap, conn=conn,
                           records=False, calendar=True, now=NOW)
        plain = ic.for_items([("row", a)], purpose="review", reader="hosted", snap=snap, conn=conn,
                             records=False)
    finally:
        conn.close()
    assert cal.reads == 1
    assert [c.parts["calendar"].data["status"] for c in got] == ["found", "none"]
    assert "calendar" not in plain[0].parts and "calendar" in plain[0].missing
    # outside the owner's process, with the owner's calendars, nothing is read
    monkeypatch.setattr(CP, "SOURCE", None)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: False)
    ps = [{"identity": got[0].parts["identity"], "people": got[0].parts["people"]}]
    ic._add_calendar(ps, {}, now=NOW)
    assert "calendar" not in ps[0]


def test_the_horizon_is_a_setting(world, monkeypatch):
    import preferences
    monkeypatch.setattr(preferences, "PREFS_FILE", world / "preferences.json")
    calendars(monkeypatch, [MEET])
    rid = lodge_row()
    preferences.update(lambda d: preferences.set_setting(d, "calendar.days_ahead", 10, provenance="owner"))
    CP.clear_cache()
    text, _ = block(rid)
    assert "none with Kit Moreau (asker) in the next 10 days" in text
    with pytest.raises(ValueError):
        preferences.check_value("calendar.days_ahead", 0)


# ── the verb ─────────────────────────────────────────────────────────

def test_events_with_is_a_mediated_read_by_person(world, monkeypatch, capsys):
    import codex_harness
    import graph_actions
    import mail_mediation
    import turn_progress
    calendars(monkeypatch, NOISE + [MEET, LAST])
    assert {"events-with", "check-tie"} <= mail_mediation.SAFE["graph_actions"]
    assert not {"events-with", "check-tie"} & mail_mediation.GATED["graph_actions"]
    assert set(mail_mediation.parser_options("graph_actions", "events-with")) >= {"--person", "--days"}
    assert "--person" in mail_mediation.repeatable_options("graph_actions", "events-with")
    assert "events-with" in codex_harness.GHOST_READ_VERBS["graph_actions"]
    assert turn_progress.SCRIPTS["graph_actions"]["events-with"] == "reading the calendar"
    monkeypatch.setattr(CP, "datetime", _Pinned)
    graph_actions.cmd_events_with(argparse.Namespace(person=[KIT], days=None))
    got = json.loads(capsys.readouterr().out)
    assert got["status"] == "found" and got["days_ahead"] == 90
    nxt = got["people"][0]["next"][0]
    assert (nxt["id"], nxt["subject"], nxt["match"], nxt["start_local"]) == (
        MEET["id"], "Budget check-in", "certain", "2026-12-16T10:00:00-07:00")
    assert got["people"][0]["last"]["subject"] == "Kickoff"
    import id_handles
    assert id_handles._is_event_row(nxt)                         # a run's short handle goes beside its id
    for bad in (["Kit Moreau"], []):
        with pytest.raises(SystemExit):
            graph_actions.cmd_events_with(argparse.Namespace(person=bad, days=None))
        assert "no identity" in capsys.readouterr().out
    graph_actions.cmd_check_tie(argparse.Namespace(event_id=MEET["id"], person=[KIT], conversation_id="",
                                                   lead_days=1, owner_named=False))
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert set(CP.ROLES) == set(P.COUNTERPART_ROLES) == set(ledger.TIE_ROLES)


# ── the owner's local day ────────────────────────────────────────────

def test_a_decision_made_in_his_evening_reads_as_that_day(world):
    import reply_scan
    import web_thread_state
    d = ic.decision(row="r1", conversation_id="c1", ts="2026-12-01T01:35:00Z", signal="user_stated",
                    text="Not before our meeting.", provenance="owner", no_reply=True)
    assert d["at"] == "2026-11-30"
    assert ic.word_line([d]) == 'On Nov 30 the user said: "Not before our meeting." No reply goes out.'
    assert ic.carried([d])[0]["at"] == "2026-11-30"
    assert ic.as_decision(ic.carried([d])[0])["at"] == "2026-11-30"
    assert "decided this thread on 2026-11-30" in reply_scan.owner_said({"owner_said": [d]})
    assert web_thread_state.word_line(d).startswith("2026-11-30, in his own words")
    assert ledger._local_date_of("2026-12-01T01:35:00Z") == "2026-11-30"
