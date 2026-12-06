"""reply_check_report: both logs, catches need a read, each pass costs its own."""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import reply_check_report as rr  # noqa: E402


def _rec(ts, *, changed, reads_after, cost=None, delta=False, room="ea-x", thread="t1", ok=True):
    r = {"ts": ts, "room": room, "thread_ts": thread, "model": "m", "effort": "xhigh",
         "reasons": ["ledger-status-without-read"], "reads_before": {"ledger": 0, "mail": 0, "web": 0},
         "reads_after": reads_after, "claims": {"ledger": ["x is still open."], "mail": [], "negative": []},
         "second_pass_ok": ok, "changed": changed, "second_pass_s": 10.0}
    if cost is not None:
        r["second_pass_cost_usd"] = cost
    if delta:
        r["cost_is_delta"] = True
    return r


def test_load_merges_the_pre_move_copy_once(tmp_path):
    log = tmp_path / "reply-check.jsonl"
    (tmp_path / "pre-move").mkdir()
    old = _rec("2026-09-25T18:00:00+00:00", changed=False, reads_after={"ledger": 1}, thread="a")
    both = _rec("2026-09-29T18:00:00+00:00", changed=True, reads_after={"ledger": 1}, thread="b")
    new = _rec("2026-09-30T18:00:00+00:00", changed=True, reads_after={"ledger": 1}, thread="c")
    (tmp_path / "pre-move" / "reply-check.jsonl").write_text(
        json.dumps(old) + "\n" + json.dumps(both) + "\n")
    log.write_text(json.dumps(both) + "\n" + json.dumps(new) + "\n")
    rows = rr.load(log, rr._day("2026-09-24"), None)
    assert [r["thread_ts"] for r in rows] == ["a", "b", "c"]
    assert rr.load(log, rr._day("2026-09-30"), None)[0]["thread_ts"] == "c"


def test_a_catch_needs_a_read_behind_the_change():
    rows = [
        _rec("2026-10-01T00:00:00+00:00", changed=True, reads_after={"ledger": 1, "mail": 0, "web": 0}),
        _rec("2026-10-01T00:01:00+00:00", changed=True, reads_after={"ledger": 0, "mail": 0, "web": 0}),
        _rec("2026-10-01T00:02:00+00:00", changed=False, reads_after={"ledger": 1, "mail": 0, "web": 0}),
        _rec("2026-10-01T00:03:00+00:00", changed=True, reads_after={}, ok=False),
    ]
    rows[1]["read_made"] = False  # the field, when present, is authoritative
    s = rr.summarize(rows, {"ea-x": 10})
    assert (s["catches"], s["unverified_changes"], s["false_alarms"], s["second_pass_failed"]) == (1, 1, 1, 1)
    assert s["by_room"]["ea-x"]["unverified"] == 1


def test_pass_cost_is_the_delta_or_the_bot_log_pairing(tmp_path):
    # a record logged as a delta is taken as is; a legacy record (running
    # total) is paired with the bot log's mono-check line within 2 s; the
    # log's local stamps carry the offset of their own date
    when = datetime(2026, 9, 30, 10, 22, 18, 597000).astimezone()
    bot = tmp_path / "slack-bot.log"
    stamp = lambda dt: dt.strftime("%Y-%m-%d %H:%M:%S,") + f"{dt.microsecond // 1000:03d}"
    bot.write_text(
        f"{stamp(when.replace(second=2, microsecond=259000))} INFO [mono] done in 129.9s | turns=8 | "
        "tokens=4+1cache->2 | cost=$50.2215 | tools: Bash(8s)\n"
        f"{stamp(when)} INFO [mono-check] done in 16.2s | turns=2 | tokens=4+1cache->818 | "
        "cost=$50.5372 | tools: Bash(2s)\n")
    legacy = rr.marginal_costs(bot)
    assert len(legacy) == 1 and abs(legacy[0][1] - 0.3157) < 1e-6
    utc_ts = when.astimezone(timezone.utc).isoformat()
    old = _rec(utc_ts, changed=True, reads_after={"ledger": 1}, cost=50.537)
    assert abs(rr._pass_cost(old, legacy) - 0.3157) < 1e-6
    new = _rec("2026-10-05T00:00:00+00:00", changed=True, reads_after={"ledger": 1}, cost=0.21, delta=True)
    assert rr._pass_cost(new, legacy) == 0.21
    far = _rec("2026-09-30T16:22:30+00:00", changed=True, reads_after={"ledger": 1}, cost=50.537)
    assert rr._pass_cost(far, legacy) is None
    s = rr.summarize([old, new, far], {}, legacy)
    assert (s["passes_costed"], s["passes_uncosted"]) == (2, 1)
    assert abs(s["second_pass_cost_usd"] - 0.53) < 1e-6
    text = rr.render(s, "2026-09-24", "now")
    assert "catches (changed after a read): 3" in text and "1 passes without a cost" in text


def _stamp(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S,") + f"{dt.microsecond // 1000:03d}"


def test_bot_log_runs_find_the_rooms_and_each_runs_own_cost(tmp_path):
    t = datetime(2026, 10, 6, 9, 0, 0)
    at = lambda s: _stamp(t.replace(second=s))
    bot = tmp_path / "slack-bot.log"
    bot.write_text("\n".join([
        f"{at(0)} INFO thread stream:7:topic:Plan bound to room session aaaaaaaa… (#ea-lab)",
        f"{at(1)} INFO [mono] done in 40.0s | turns=3 | tokens=1+2cache->3 | cost=$10.0000 | tools: Bash(1s)",
        f"{at(2)} INFO Posted chunk 1/1 to Slack thread stream:7:topic:Plan",
        f"{at(3)} INFO Session: NEW bbbbbbbb… for thread stream:4:topic:Hello",
        f"{at(4)} INFO [mono] done in 20.0s | turns=2 | tokens=1+2cache->3 | cost=$0.5000 | tools: Bash(1s)",
        f"{at(5)} INFO Posted chunk 1/1 to Slack thread stream:4:topic:Hello",
        f"{at(10)} INFO [mono] done in 30.0s | turns=3 | tokens=1+2cache->3 | cost=$11.0000 | tools: Bash(1s)",
        f"{at(11)} INFO reply check ['negative-claim'] reads={{'ledger': 0}}: second pass on aaaaaaaa…",
        f"{at(20)} INFO [mono-check] done in 9.0s | turns=1 | tokens=1+2cache->3 | cost=$11.2500 | tools: Bash(1s)",
        f"{at(21)} INFO Posted chunk 1/1 to Slack thread stream:7:topic:Plan",
    ]) + "\n")
    runs = rr.bot_log_runs([bot])
    assert [(r["label"], r["room"]) for r in runs] == [("mono", True), ("mono", False), ("mono", True),
                                                       ("mono-check", True)]
    # first sight of a resumed room session: its earlier total is unknown
    assert runs[0]["cost"] is None and runs[1]["cost"] == 0.5
    assert abs(runs[2]["cost"] - 1.0) < 1e-9 and abs(runs[3]["cost"] - 0.25) < 1e-9
    c = rr.chat_cost(runs, None, None)
    assert (c["turns"], c["room_turns"], c["passes"]) == (3, 2, 1)
    assert c["pass_cost"] == 0.25 and c["room_cost"] == 2.0            # the unknown turn at the mean
    assert abs(c["share_of_room_cost"] - 0.25 / 2.25) < 1e-3
    assert abs(c["share_of_room_time"] - 9 / 79) < 1e-3
    # rotated copies are read oldest first
    (tmp_path / "slack-bot.log.1").write_text("")
    (tmp_path / "slack-bot.log.2.gz").write_bytes(b"")
    assert [p.name for p in rr.bot_logs(bot)] == ["slack-bot.log.2.gz", "slack-bot.log.1", "slack-bot.log"]


def _bounce(ts, claims, *, changed=True, read=True, reads_before=None, cost=0.2, secs=12.0, **extra):
    r = {"ts": ts, "room": "ea-lab", "thread_ts": "t", "model": "claude-x", "reasons": [],
         "reads_before": reads_before or {"ledger": 0, "mail": 0, "web": 0},
         "reads_after": {"ledger": int(read), "mail": 0, "web": 0}, "read_made": read,
         "claims": {"ledger": [], "mail": [], "negative": [], **claims},
         "second_pass_ok": True, "changed": changed, "second_pass_s": secs,
         "second_pass_cost_usd": cost, "cost_is_delta": True}
    r.update(extra)
    return r


def test_the_backtest_keeps_every_catch_and_names_a_lost_one():
    rows = [
        _bounce("2026-10-01T10:00:00+00:00", {"ledger": ["Two reviews are still open."]}),
        _bounce("2026-10-01T11:00:00+00:00", {"ledger": ["I replied on the review and closed it."]},
                changed=False),
        _bounce("2026-10-01T12:00:00+00:00", {"mail": ["No reply to the second note."]}, read=False),
        _bounce("2026-10-01T13:00:00+00:00", {"ledger": ["I replied and closed it."]}),   # a catch it drops
        _bounce("2026-10-01T14:00:00+00:00", {"ledger": ["The form is still open."]},
                reads_before={"ledger": 1, "mail": 0, "web": 0}),                       # a read: never fired
    ]
    b = rr.backtest(rows)
    assert (b["before"], b["after"]) == (4, 1)
    assert (b["catches_before"], b["catches_after"]) == (2, 1)
    assert b["lost"] == [{"ts": "2026-10-01T13:00:00+00:00", "reasons": [], "patterns": ["ledger:closed-on"]}]
    assert b["dropped"]["unchanged"] == 1 and b["dropped"]["no read"] == 1
    assert b["saved_s"] == 36.0 and b["saved_usd"] == 0.6 and b["never_fires_today"] == 1
    text = rr.render_backtest(b, "2026-10-01", "now")
    assert "catches lost: 1" in text and "2026-10-01T13:00:00+00:00" in text


def test_patterns_and_outcomes_of_old_and_new_records():
    old = _bounce("2026-10-01T10:00:00+00:00", {"ledger": ["I closed it.", "A $900 deposit is due now."]})
    assert rr.patterns(old) == ["ledger:(none today)", "ledger:closed-on"]
    new = _bounce("2026-10-02T10:00:00+00:00", {}, patterns=["negative:did-not-find"], claim_similarity=0.4)
    assert rr.patterns(new) == ["negative:did-not-find"]
    assert rr.outcome(new) == "catch" and rr.rewritten(new) is True and rr.rewritten(old) is None
    assert rr.outcome(_bounce("t", {}, verified_by="code")) == "held in code"
    s = rr.summarize([old, new])
    assert s["catches"] == 2 and s["catches_rewritten"] == 1 and s["by_pattern"]["ledger:closed-on"]["catch"] == 1
    assert s["second_pass_median_s"] == 12.0 and s["second_pass_p90_s"] == 12.0


def test_the_weeks_and_the_line_from_the_newer_records(tmp_path):
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("UTC")
    turn = lambda ts, total, **kw: {"ts": ts, "thread_ts": ts, "bounce": False, "session": "s1",
                                    "turn_s": 30.0, "turn_total_usd": total, "session_total_usd": total, **kw}
    rows = [
        turn("2026-01-05T09:00:00+00:00", 1.0),
        turn("2026-01-05T10:00:00+00:00", 2.0),
        {**_bounce("2026-01-06T10:00:00+00:00", {"ledger": ["Two reviews are still open."]}, cost=0.5),
         "bounce": True, "session": "s1", "turn_s": 40.0, "turn_total_usd": 3.0, "session_total_usd": 3.5},
        turn("2026-01-07T10:00:00+00:00", 4.5),
    ]
    log = tmp_path / "reply-check.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    w = rr.weeks(rr.load(log, None, None), zone=zone, today=datetime(2026, 1, 14).date(), n=2)
    assert [x["week"] for x in w] == ["2026-W02", "2026-W03"]
    last = w[0]
    # four turns examined; known turn costs 1.0 + 1.0 + 1.0, the pass 0.5
    assert (last["checks"], last["catches"], last["room_turns"]) == (1, 1, 4)
    assert last["cost_share"] == round(0.5 / 3.5, 4)
    line = rr.sentence(last)
    assert line == ("Last week Tacitus double-checked 1 of 4 replies in your project rooms and changed it "
                    "after a fresh look. The checks were 14% of what the chat cost.")
    got = rr.week_line(today=datetime(2026, 1, 14).date(), zone=zone, log=log, assistant="Tacitus")
    assert got["line"] == line and got["checks"] == 1 and got["week"] == "2026-W02"
    # no check: no line; older records give no count of replies and no share
    assert rr.sentence({"checks": 0}) == ""
    assert rr.sentence({"checks": 5, "catches": 0, "room_turns": None, "cost_share": None}) == (
        "Last week Tacitus double-checked 5 replies in your project rooms and kept each one as it was.")
    assert "\u2014" not in line and "\u2013" not in line


def test_codex_turns_count_in_the_weeks_and_the_line_by_their_tokens(tmp_path):
    """A Codex turn's record names its harness and carries token figures:
    its cost share is taken in tokens, Claude's in dollars, and the line
    weighs the two by their turns. No Codex pass is a $0 pass."""
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("UTC")
    claude = lambda ts, total, **kw: {"ts": ts, "thread_ts": ts, "bounce": False, "session": "s1",
                                      "turn_s": 30.0, "turn_total_usd": total, "session_total_usd": total, **kw}
    codex = lambda ts, units, **kw: {"ts": ts, "thread_ts": ts, "harness": "codex", "bounce": False,
                                     "session": "th-" + ts[11:13], "turn_s": 50.0, "turn_total_usd": 0.0,
                                     "turn_units": units, **kw}
    rows = [
        claude("2026-01-05T09:00:00+00:00", 1.0),
        claude("2026-01-05T10:00:00+00:00", 2.0),
        {**_bounce("2026-01-06T10:00:00+00:00", {"ledger": ["Two reviews are still open."]}, cost=0.5),
         "bounce": True, "session": "s1", "turn_s": 40.0, "turn_total_usd": 3.0, "session_total_usd": 3.5},
        codex("2026-01-07T09:00:00+00:00", 9000.0),
        {**codex("2026-01-07T10:00:00+00:00", 9000.0), "bounce": True,
         **{k: v for k, v in _bounce("x", {"mail": ["Dana hasn't replied."]}, cost=0.0, secs=20.0).items()
            if k not in ("ts", "thread_ts", "model", "room")},
         "second_pass_units": 1000.0, "verified_by": "codex"},
        {**codex("2026-01-07T11:00:00+00:00", 8000.0), "bounce": True,
         **{k: v for k, v in _bounce("x", {"negative": ["There is no notice."]}, cost=0.0, secs=300.0).items()
            if k not in ("ts", "thread_ts", "model", "room")},
         "second_pass_ok": False, "changed": False, "failure": "codex timed out after 300s",
         "second_pass_units": 0.0, "verified_by": "codex"},
    ]
    log = tmp_path / "reply-check.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in rows))
    loaded = rr.load(log, None, None)
    s = rr.summarize(loaded)
    assert set(s["by_harness"]) == {"claude", "codex"}
    cl, cx = s["by_harness"]["claude"], s["by_harness"]["codex"]
    assert (cl["examined"], cl["bounces"], cl["catches"]) == (3, 1, 1)
    assert (cx["examined"], cx["bounces"], cx["catches"], cx["failed"]) == (3, 2, 1, 1)
    # Claude's first turn of a session has no known cost: two known turns
    assert cl["cost_share"] == round(0.5 / 2.5, 4)
    assert cx["cost_share"] == round(1000.0 / (1000.0 + 26000.0), 4)
    # the two shares weighed by their known turns, two and three
    assert s["cost_share"] == round((cl["cost_share"] * 2 + cx["cost_share"] * 3) / 5, 4)
    assert s["token_passes"] == 2 and s["token_pass_units"] == 1000.0
    assert s["passes_costed"] == 1 and s["passes_uncosted"] == 0, "a Codex pass is not a dollar pass"
    assert s["second_pass_failed"] == 1
    text = rr.render(s, "2026-01-05", "2026-01-12")
    assert "by harness: claude: 1 checks of 3 turns" in text and "codex: 2 checks of 3 turns" in text
    assert "passes costed in tokens (Codex): 2, 1,000 token units" in text
    got = rr.week_line(today=datetime(2026, 1, 14).date(), zone=zone, log=log, assistant="Tacitus")
    assert got["checks"] == 3 and got["catches"] == 2
    assert got["line"].startswith("Last week Tacitus double-checked 3 of 6 replies in your project rooms "
                                  "and changed 2 of them after a fresh look.")
    # an older record with no harness is Claude's; a pass costed in tokens has no dollar cost
    assert rr.harness({}) == "claude"
    assert rr._pass_cost({"second_pass_units": 5.0, "cost_is_delta": True}, []) is None
    assert rr._pass_cost({"second_pass_cost_usd": 0.3, "cost_is_delta": True}, []) == 0.3
