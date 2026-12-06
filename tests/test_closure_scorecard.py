"""The closure scorecard (preprocessor/closure_scorecard.py): how well
closing works per week, counted in code from the ledger's history and the
missed-closure log.

Pinned here, on made-up ledgers with a pinned day and zone:
  1. Each close lands on its path: decisive evidence, promoted, quiet,
     rule, a confirmed proposal, the owner's word (his signal, or a
     missed-closure line within a day), and repeats left out.
  2. Recall: an owner-stated close counts against it; a row closed,
     reopened and closed again counts once, by the close that stood.
  3. Precision: a proposal answered "Still open" counts against it; a
     close reopened counts against it; a renew leaves the close standing;
     a proposal with no answer is left out.
  4. Weeks are the owner's ISO weeks: a close late on a Sunday evening is
     that week's, whatever the UTC date.
  5. Plugin rows and items code made are left out.
  6. The weekly sentence: its words, its singulars, nothing when nothing
     finished, none of the words the owner does not use.
  7. The CLI prints the table and the JSON from a copy of the files.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import closure  # noqa: E402
import closure_scorecard as sc  # noqa: E402
import ledger  # noqa: E402

ZONE = ZoneInfo("America/Denver")
# A Wednesday; its ISO week is 2026-W48 (Nov 23 to Nov 29).
TODAY = date(2026, 12, 2)
LAST = "2026-W48"
THIS = "2026-W49"


def _db(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path) if path else ":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    return conn


class Book:
    """A made-up ledger: rows and their history, written straight in."""

    def __init__(self, path: Path | None = None):
        self.conn = _db(path)

    def row(self, rid: str, *, type_: str = "task", source: str | None = None, meta: dict | None = None):
        self.conn.execute(
            "INSERT INTO ledger (id, type, status, description, source, metadata, created_at, updated_at) "
            "VALUES (?, ?, 'open', 'A made-up item', ?, ?, '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')",
            (rid, type_, source, json.dumps(meta or {})))
        return self

    def ev(self, rid: str, kind: str, ts: str, *, signal: str = "", tier: str = "", actor: str = ""):
        self.conn.execute(
            "INSERT INTO ledger_events (ts, entry_id, kind, tier, signal, actor) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, rid, kind, tier, signal, actor))
        return self

    def weeks(self, missed=(), today: date = TODAY, n: int = 2) -> dict:
        self.conn.commit()
        return {w["week"]: w for w in sc.scorecard(self.conn, list(missed), zone=ZONE, today=today, weeks=n)}


# Times inside last week (Nov 23 to 29, Denver).
MON = "2026-11-23T16:00:00Z"
TUE = "2026-11-24T16:00:00Z"
WED = "2026-11-25T16:00:00Z"
THU = "2026-11-26T16:00:00Z"


# ── 1. paths ─────────────────────────────────────────────────────────

def test_each_close_lands_on_its_path():
    b = Book()
    closes = {
        "a": ("user_archived", "decisive"), "b": ("user_replied_outlook", "promoted"),
        "c": ("user_archived", "quiet"), "d": ("user_rule", "decisive"),
        "e": ("user_confirmed", "decisive"), "f": ("user_stated", "decisive"),
        "g": ("user_handled", "decisive"), "h": ("letter_declined", "decisive"),
        "i": ("duplicate_of", "decisive"), "j": ("detector_sibling", "decisive"),
    }
    for rid, (sig, tier) in closes.items():
        b.row(rid).ev(rid, "close", MON, signal=sig, tier=tier)
    w = b.weeks()[LAST]
    assert w["paths"] == {"evidence": 1, "promoted": 1, "quiet": 1, "rule": 1, "confirmed": 1, "owner": 3}
    assert w["duplicates"] == 2 and w["finished"] == 8


def test_a_missed_closure_line_makes_its_close_the_owners():
    b = Book().row("letter-x").ev("letter-x", "close", MON, signal="letter_submitted", tier="decisive")
    b.row("task-y").ev("task-y", "close", MON, signal="user_confirmed", tier="decisive")
    # The log line comes minutes after the first close, and hours before
    # the second (a model lane's claim, confirmed later on a card).
    missed = [("2026-11-23T16:03:00Z", "letter-x"), ("2026-11-23T09:00:00Z", "task-y")]
    w = b.weeks(missed)[LAST]
    assert w["paths"]["owner"] == 2 and w["paths"]["evidence"] == 0 and w["paths"]["confirmed"] == 0
    assert w["told"] == 2


def test_a_missed_closure_line_more_than_a_day_away_names_no_close():
    b = Book().row("r").ev("r", "close", MON, signal="user_archived", tier="decisive")
    w = b.weeks([("2026-11-25T16:00:01Z", "r")])[LAST]
    assert w["paths"]["evidence"] == 1 and w["paths"]["owner"] == 0 and w["told"] == 1


# ── 2. recall ────────────────────────────────────────────────────────

def test_an_owner_stated_close_counts_against_recall():
    b = Book().row("a").ev("a", "close", MON, signal="linked_send", tier="decisive")
    b.row("b").ev("b", "close", TUE, signal="user_stated", tier="decisive", actor="cli:chat")
    w = b.weeks()[LAST]
    assert w["finished"] == 2 and w["recall"] == 0.5 and w["alone"] == 0.5


def test_a_confirmed_proposal_is_caught_but_not_alone():
    b = Book().row("a").ev("a", "propose", MON, signal="calendar_event_match", tier="proposal")
    b.ev("a", "confirm", TUE, signal="calendar_event_match", tier="decisive", actor="user")
    b.ev("a", "close", TUE, signal="user_confirmed", tier="decisive", actor="user")
    w = b.weeks()[LAST]
    assert w["recall"] == 1.0 and w["alone"] == 0.0
    assert w["proposals"] == {"asked": 1, "confirmed": 1, "still_open": 0, "closed_otherwise": 0,
                              "pending": 0}
    assert w["precision"] == 1.0


def test_a_row_closed_reopened_and_closed_again_counts_once():
    b = Book().row("a").ev("a", "close", MON, signal="user_archived", tier="decisive", actor="ledger_sync")
    b.ev("a", "reopen", TUE, signal="user_archived", actor="cli:chat")
    b.ev("a", "close", WED, signal="user_stated", tier="decisive", actor="cli:chat")
    w = b.weeks()[LAST]
    assert w["finished"] == 1
    assert w["paths"]["owner"] == 1 and w["paths"]["evidence"] == 0
    assert w["recall"] == 0.0
    # the archive's close was wrong: against precision, and it came back
    assert w["closes_at_once"] == 1 and w["closes_stood"] == 0 and w["precision"] == 0.0
    assert w["came_back"] == 1 and w["reopens"] == 1 and w["undone"]["evidence"] == 1


def test_a_row_finished_in_two_weeks_counts_in_each():
    b = Book().row("a").ev("a", "close", MON, signal="user_archived", tier="decisive")
    b.ev("a", "renew", "2026-11-30T16:00:00Z", signal="user_archived", actor="intake")
    b.ev("a", "close", "2026-12-01T16:00:00Z", signal="user_archived", tier="decisive")
    got = b.weeks()
    assert got[LAST]["finished"] == 1 and got[THIS]["finished"] == 1
    assert got[THIS]["renews"] == 1 and got[LAST]["precision"] == 1.0


# ── 3. precision ─────────────────────────────────────────────────────

def test_a_proposal_answered_still_open_counts_against_precision():
    b = Book().row("a").ev("a", "propose", MON, signal="user_replied_outlook", tier="proposal")
    b.ev("a", "reject", TUE, signal="user_replied_outlook", tier="proposal", actor="user")
    b.row("b").ev("b", "close", MON, signal="user_archived", tier="decisive")
    w = b.weeks()[LAST]
    assert w["proposals"]["still_open"] == 1
    assert w["precision"] == 0.5
    assert w["finished"] == 1     # the rejected row is still open


def test_a_renew_leaves_the_close_standing_and_a_row_counts_once_a_week():
    b = Book().row("a").ev("a", "close", MON, signal="user_archived", tier="decisive")
    b.ev("a", "renew", TUE, signal="user_archived", actor="intake")
    b.ev("a", "close", WED, signal="user_replied_outlook", tier="promoted")
    w = b.weeks()[LAST]
    assert w["finished"] == 1 and w["paths"]["promoted"] == 1     # the later close names it
    assert w["closes_at_once"] == 2 and w["closes_stood"] == 2 and w["precision"] == 1.0
    assert w["renews"] == 1 and w["reopens"] == 0 and w["came_back"] == 0


def test_an_intake_reopen_from_before_renewals_existed_is_a_renewal():
    b = Book().row("a").ev("a", "close", MON, signal="linked_send", tier="decisive")
    b.ev("a", "reopen", TUE, signal="linked_send", actor="intake")
    w = b.weeks()[LAST]
    assert w["renews"] == 1 and w["reopens"] == 0 and w["precision"] == 1.0


def test_a_proposal_the_row_outran_counts_as_right_and_a_waiting_one_is_left_out():
    b = Book().row("a").ev("a", "propose", MON, signal="llm:reconcile", tier="proposal")
    b.ev("a", "propose", TUE, signal="calendar_event_match", tier="proposal")   # same proposal
    b.ev("a", "close", WED, signal="user_stated", tier="decisive")
    b.row("b").ev("b", "propose", THU, signal="llm:reconcile", tier="proposal")
    w = b.weeks()[LAST]
    assert w["proposals"] == {"asked": 2, "confirmed": 0, "still_open": 0, "closed_otherwise": 1,
                              "pending": 1}
    assert w["precision"] == 1.0


def test_no_closes_and_no_answers_give_no_shares():
    w = Book().weeks()[LAST]
    assert w["finished"] == 0 and w["recall"] is None and w["precision"] is None


# ── 4. weeks ─────────────────────────────────────────────────────────

def test_a_sunday_evening_close_is_that_weeks_on_the_owners_clock():
    # Monday 03:00 UTC is Sunday 20:00 in Denver: last week's.
    b = Book().row("a").ev("a", "close", "2026-11-30T03:00:00Z", signal="user_archived", tier="decisive")
    got = b.weeks()
    assert got[LAST]["finished"] == 1 and got[THIS]["finished"] == 0


def test_the_weeks_end_with_todays_oldest_first():
    assert sc.last_weeks(TODAY, 3) == ["2026-W47", "2026-W48", "2026-W49"]
    assert sc.week_start("2026-W48") == date(2026, 11, 23)
    assert sc.last_weeks(date(2027, 1, 1), 1) == ["2026-W53"]


# ── 5. rows left out ─────────────────────────────────────────────────

def test_plugin_rows_and_made_items_are_left_out():
    b = Book().row("p", source="plugin:demo").ev("p", "close", MON, signal="plugin_closed", tier="decisive")
    b.row("it", type_="item", meta={"work": {"made": "case", "kind": "letter"}})
    b.ev("it", "close", MON, signal="user_stated", tier="decisive")
    b.row("k").ev("k", "close", MON, signal="user_archived", tier="decisive")
    w = b.weeks([(MON, "p"), (MON, "k")])[LAST]
    assert w["finished"] == 1 and w["told"] == 1


# ── 6. the sentence ──────────────────────────────────────────────────

def _week(**over) -> dict:
    w = sc._blank(LAST)
    w.update(over)
    return w


def test_the_sentence_says_the_week_in_plain_words():
    paths = {"evidence": 20, "promoted": 2, "quiet": 0, "rule": 0, "confirmed": 9, "owner": 9}
    assert sc.sentence(_week(finished=40, paths=paths, came_back=2)) == (
        "Last week 31 of 40 finished items closed without you having to tell Tacitus, "
        "9 of them with a yes on a card, and 2 came back.")
    one = {"evidence": 1, "promoted": 0, "quiet": 0, "rule": 0, "confirmed": 0, "owner": 0}
    assert sc.sentence(_week(finished=1, paths=one)) == (
        "Last week 1 of 1 finished item closed without you having to tell Tacitus.")
    assert sc.sentence(_week(finished=0)) == ""


def test_the_sentence_never_uses_the_words_of_the_code():
    paths = {"evidence": 3, "promoted": 1, "quiet": 1, "rule": 1, "confirmed": 2, "owner": 4}
    text = sc.sentence(_week(finished=12, paths=paths, came_back=1)).lower()
    for word in ("recall", "precision", "ledger", "row", "signal", "proposal"):
        assert word not in text.split() and word not in text


def test_the_sentence_names_the_assistant_by_the_brand(tmp_path, monkeypatch):
    import brand
    f = tmp_path / "brand.json"
    f.write_text(json.dumps({"product": "Harbor", "assistant": "Wren"}))
    monkeypatch.setenv("EA_BRAND_FILE", str(f))
    brand.reset()
    try:
        one = {"evidence": 1, "promoted": 0, "quiet": 0, "rule": 0, "confirmed": 0, "owner": 1}
        text = sc.sentence(_week(finished=2, paths=one))
    finally:
        monkeypatch.delenv("EA_BRAND_FILE")
        brand.reset()
    assert text == "Last week 1 of 2 finished items closed without you having to tell Wren."


def test_week_line_reads_the_week_before_todays(monkeypatch):
    b = Book().row("a").ev("a", "close", MON, signal="user_archived", tier="decisive")
    b.row("b").ev("b", "close", TUE, signal="user_stated", tier="decisive")
    b.row("c").ev("c", "close", "2026-12-01T16:00:00Z", signal="user_archived", tier="decisive")
    b.conn.commit()
    seen = []
    monkeypatch.setattr(sc, "unasked_week", lambda today, zone: seen.append(today) or {
        "made": 5, "sent": 3, "dropped": 2, "open": 0,
        "line": "Last week Tacitus made 5 drafts you did not ask for. You sent 3 and dropped 2."})
    monkeypatch.setattr(sc, "sync_counts", lambda label: seen.append(label) or {})
    got = sc.week_line(today=TODAY, zone=ZONE, conn=b.conn, missed=[])
    assert got == {"week": LAST, "finished": 2, "caught": 1, "came_back": 0,
                   "line": "Last week 1 of 2 finished items closed without you having to tell Tacitus.",
                   "drafts": {"made": 5, "sent": 3, "dropped": 2, "open": 0},
                   "drafts_line": "Last week Tacitus made 5 drafts you did not ask for. You sent 3 and dropped 2.",
                   "sync": {"line": "", "runs": 0, "compared": 0, "disagreed": 0, "rows": 0}}
    assert seen == [TODAY, LAST]


def test_week_line_without_the_draft_count_still_gives_the_closing_line(monkeypatch):
    def broken(today, zone):
        raise OSError("no card registry here")
    monkeypatch.setattr(sc, "unasked_week", broken)
    b = Book().row("a").ev("a", "close", MON, signal="user_archived", tier="decisive")
    b.conn.commit()
    got = sc.week_line(today=TODAY, zone=ZONE, conn=b.conn, missed=[])
    assert got["line"].startswith("Last week 1 of 1 finished item closed")
    assert got["drafts_line"] == "" and got["drafts"] == {"made": 0, "sent": 0, "dropped": 0, "open": 0}


def test_the_weeks_table_carries_the_unasked_drafts_line():
    weeks = [{"week": "2026-W47", "made": 4, "dropped": 1}, {"week": "2026-W48", "made": 3, "dropped": 2}]
    assert sc.unasked_line(weeks) == "Drafts nobody asked for, dropped of made: 2026-W47 1 of 4; 2026-W48 2 of 3."


def test_the_archive_check_line_says_how_the_lighter_way_did():
    assert sc.sync_line({}) == ""
    assert sc.sync_line({"runs": 96}) == (
        "Last week the check that closes items you archive could not try its lighter way to read "
        "your inbox on any of its 96 runs.")
    assert sc.sync_line({"runs": 672, "compared": 670, "cmp_per_row": 20832, "cmp_listing": 1344}) == (
        "Last week the check that closes items you archive tried a lighter way to read your inbox "
        "on 670 runs. It agreed with the full way on every item. It used 1,344 mailbox requests "
        "where the full way used 20,832.")
    assert sc.sync_line({"runs": 7, "compared": 1, "disagreed": 1, "rows_disagreed": 1}) == (
        "Last week the check that closes items you archive tried a lighter way to read your inbox "
        "on 1 run. It disagreed with the full way 1 time, on 1 item.")


def test_the_archive_check_week_comes_from_its_record(tmp_path, monkeypatch):
    """ledger_sync's own record, in the owner directory, summed over the
    week's days on the owner's clock; a broken record gives no line."""
    import ledger_sync
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(ledger_sync._owner_trust, "hosts_ea_tree", lambda: False)
    monkeypatch.setattr(ledger_sync, "_zone", lambda: ZONE)
    for day, k in (("2026-11-29", 0), ("2026-11-30", 2), ("2026-12-06", 1), ("2026-12-07", 5)):
        ledger_sync._record_run({"at": f"{day}T18:00:00Z", "day": day, "runs": 96, "compared": 96,
                                 "disagreed": k, "cmp_per_row": 3000, "cmp_listing": 200,
                                 "disagreements": [{"row": f"response-{day}", "kind": "x"}] * k})
    got = sc.sync_week("2026-W49")          # Monday 2026-11-30 to Sunday 2026-12-06
    assert got["runs"] == 192 and got["compared"] == 192 and got["disagreed"] == 3 and got["rows"] == 2
    assert "on 192 runs. It disagreed with the full way 3 times, on 2 items." in got["line"]
    monkeypatch.setattr(sc, "sync_counts", lambda label: 1 / 0)
    assert sc.sync_week("2026-W49") == {"line": "", "runs": 0, "compared": 0, "disagreed": 0, "rows": 0}


# ── 7. the CLI ───────────────────────────────────────────────────────

def test_the_cli_prints_the_table_and_the_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sc, "_zone", lambda: ZONE)
    path = tmp_path / "copy.db"
    b = Book(path)
    now = datetime.now(timezone.utc)
    b.row("a").ev("a", "close", (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  signal="user_archived", tier="decisive")
    b.conn.commit()
    b.conn.close()
    log = tmp_path / "missed.log"
    log.write_text("not json\n" + json.dumps({"ts": "2026-11-23T00:00:00Z", "ledger_id": "x"}) + "\n")
    assert sc.main(["weeks", "--weeks", "3", "--db", str(path), "--log", str(log)]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[:3] == ["week", "done", "evid"]
    assert "caught / finished" in out and out.rstrip().splitlines()[-1].startswith("Open now: 1.")
    # with drafts nobody asked for in the weeks, their line follows
    monkeypatch.setattr(sc, "unasked_weeks", lambda labels, zone: [
        {"week": w, "made": 2, "dropped": 1} for w in labels])
    monkeypatch.setattr(sc, "unasked_week", lambda today, zone: {"made": 2, "dropped": 1, "line": "x"})
    assert sc.main(["weeks", "--weeks", "3", "--db", str(path), "--log", str(log)]) == 0
    last = capsys.readouterr().out.rstrip().splitlines()[-1]
    assert last.startswith("Drafts nobody asked for, dropped of made: ") and last.endswith(" 1 of 2.")
    assert sc.main(["weeks", "--weeks", "3", "--json", "--db", str(path), "--log", str(log)]) == 0
    got = json.loads(capsys.readouterr().out)
    rows = got["weeks"]
    assert len(rows) == 3 and sum(r["finished"] for r in rows) == 1
    # the made-up row is still open in the table (only its event closes it)
    assert got["open_now"] == {"open": 1, "declared": {}, "derived": {"manual": 1}, "unstored": 1}
    assert sc.main(["line", "--json", "--db", str(path), "--log", str(log)]) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"week", "line", "finished", "caught", "came_back",
                                                        "drafts", "drafts_line", "sync"}
    # with the archive check comparing in the weeks, its line comes last
    monkeypatch.setattr(sc, "sync_counts", lambda label: {"runs": 96, "compared": 96, "disagreed": 0})
    assert sc.main(["weeks", "--weeks", "2", "--db", str(path), "--log", str(log)]) == 0
    last = capsys.readouterr().out.rstrip().splitlines()[-1]
    assert last.startswith("Archive check, lighter way, disagreements of compared runs: ")
    assert last.endswith(" 0 of 96.")


def test_read_missed_skips_what_it_cannot_read(tmp_path):
    log = tmp_path / "missed.log"
    log.write_text("\n".join(["{", json.dumps({"ts": MON}), json.dumps({"ts": MON, "ledger_id": "a"}),
                              json.dumps(["x"])]) + "\n")
    assert sc.read_missed(log) == [(MON, "a")]
    assert sc.read_missed(tmp_path / "none.log") == []


def test_open_now_counts_the_open_rows_by_how_they_close():
    b = Book().row("response-aaaaaaaaaaaa").row("t1").row("t2", meta={"closes_on_derived": "manual"})
    b.row("s1", meta={"closes_on": "submission"}).row("p1", source="plugin:demo")
    b.conn.execute("UPDATE ledger SET status = 'completed' WHERE id = 't2'")
    b.conn.execute("UPDATE ledger SET type = 'waiting' WHERE id = 't1'")
    b.conn.commit()
    got = sc.open_now(b.conn)
    assert got == {"open": 3, "declared": {"submission": 1}, "derived": {"reply": 1, "manual": 1},
                   "unstored": 2}
    assert sc.open_line(got) == ("Open now: 3. How they close, declared: submission 1; derived from "
                                 "their kind: manual 1, reply 1 (2 not yet stored).")


@pytest.mark.parametrize("signal,tier,logged,path", [
    ("user_archived", "decisive", False, "evidence"),
    ("user_archived", "decisive", True, "owner"),
    ("duplicate_of", "decisive", True, "duplicate"),
    ("admissions_filter", "decisive", False, "rule"),
    ("lapsed", "decisive", False, "evidence"),
    ("user_sent_myself", "decisive", False, "evidence"),
])
def test_close_path(signal, tier, logged, path):
    assert sc.close_path(signal, tier, logged) == path
