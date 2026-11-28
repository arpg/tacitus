"""item_work: the work record. Appends and reads, the blob store, the
scrubber on each secret class, the switch, a failing store, closing a
month, the derived index, the outcomes join, forget, file modes, purpose
marking, the hooks in the call paths, and an offline replay that sends
nothing. Every test runs on a throwaway private dir with a pinned clock and
made-up data; nothing reaches a model, the network or the real store."""
import gzip
import io
import json
import os
import sqlite3
import stat
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import item_work as iw  # noqa: E402
import owner_trust  # noqa: E402

ZONE = ZoneInfo("America/Denver")
T0 = datetime(2026, 3, 10, 16, 0, tzinfo=timezone.utc)   # 10:00 local (daylight time), a Tuesday


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


@pytest.fixture
def clock(monkeypatch):
    c = Clock(T0)
    monkeypatch.setattr(iw, "_now", c)
    monkeypatch.setattr(iw, "_zone", lambda: ZONE)
    return c


@pytest.fixture
def store(tmp_path, monkeypatch, clock):
    """An owner process with the record on, on a scratch private dir."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    (tmp_path / "ea").mkdir()
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.delenv(iw.PURPOSE_ENV, raising=False)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: True)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    for k in iw.COUNTS:
        iw.COUNTS[k] = 0
    return priv / iw.DIRNAME


def _call(messages, content="the answer", lane="briefing-morning", **kw):
    return iw.local_call(messages, lane=lane, model="local-27b", settings={"temperature": 0.0},
                         ok=True, contents=[content], usage={"prompt_tokens": 9, "completion_tokens": 3},
                         latency_ms=120, **kw)


def _recs(base, kind=None):
    return [r for _m, _o, r in iw.records(base) if kind is None or r.get("kind") == kind]


def _blob_files(base):
    return sorted(p for p in base.rglob("blobs/*") if p.is_file())


# ── append and read back ─────────────────────────────────────────────

def test_a_call_is_appended_and_reads_back_with_its_input_and_output(store):
    msgs = [{"role": "system", "content": "Pick by ref."},
            {"role": "user", "content": '{"items": [{"ref": "R1", "title": "Room booking"}]}'}]
    with iw.about(task="plan", items=[iw.item(rows=["row-1"], conv="conv-1", keep="summary",
                                              view="full", ref="R1")]) as frame:
        rid = _call(msgs, content='{"get_done_today": [{"ref": "R1"}]}')
    assert rid and frame["calls"] == [rid]
    (rec,) = _recs(store, "call")
    assert rec["id"] == rid and rec["task"] == "plan" and rec["lane"] == "briefing-morning"
    assert rec["purpose"] == "work" and rec["where"] == "local" and rec["model"] == "local-27b"
    assert rec["tokens"] == {"in": 9, "out": 3} and rec["latency_ms"] == 120
    assert rec["items"] == [{"key": "conv:conv-1", "rows": ["row-1"], "conv": "conv-1",
                             "keep": "summary", "view": "full", "ref": "R1"}]
    assert rec["ts"] == "2026-03-10T10:00:00-06:00"
    month = rec["ts"][:7]
    assert iw.blob(month, rec["input"], store) == msgs
    assert iw.blob(month, rec["output"], store) == '{"get_done_today": [{"ref": "R1"}]}'


def test_the_item_key_follows_the_one_rule():
    assert iw.item(rows=["r1"], conv="c1", case="k1")["key"] == "case:k1"
    assert iw.item(rows=["r1"], conv="c1")["key"] == "conv:c1"
    assert iw.item(rows=["r1"])["key"] == "row:r1"
    assert iw.item()["key"] == ""
    case = {"kind": "case", "case": "k9", "case_rows": ["r7", "r8"], "ledger_id": "", "conversation_id": ""}
    d = iw.item_of(case)
    assert d["key"] == "case:k9" and d["rows"] == ["r7", "r8"]


def test_an_identical_input_is_stored_once(store):
    msgs = [{"role": "user", "content": "the same packet"}]
    _call(msgs, content="answer one")
    _call(msgs, content="answer two")
    _call(msgs, content="answer one")
    calls = _recs(store, "call")
    assert len(calls) == 3 and len({c["input"] for c in calls}) == 1
    assert len(_blob_files(store)) == 3        # one input, two outputs


def test_attachment_bytes_and_images_keep_a_hash_a_name_and_a_size(store):
    pic = "data:image/png;base64," + "QUJD" * 300
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "what is in the picture?"},
        {"type": "image_url", "image_url": {"url": pic}, "name": "scan.png"}]},
        {"role": "user", "content": json.dumps({"name": "plan.pdf", "size": 3,
                                                "contentBytes": "JVBERi0xLjQK"})}]
    _call(msgs)
    (rec,) = _recs(store, "call")
    stored = iw.blob(rec["ts"][:7], rec["input"], store)
    text = json.dumps(stored)
    assert "QUJDQUJD" not in text and "JVBERi0" not in text
    image = stored[0]["content"][1]
    assert image["type"] == "image" and len(image["sha256"]) == 64 and image["name"] == "scan.png"
    assert image["bytes"] > 0


# ── the scrubber ─────────────────────────────────────────────────────

# Each secret is put together here at run time, so no token shape sits in
# the source (tests/secrets_lint.sh).
JWT = "ey" + "J" + "hbGciOiJIUzI1NiJ9" + "." + "ey" + "JzdWIiOiJ4In0" + ".c2lnbmF0dXJlLXZhbHVl"
API_KEY = "s" + "k-" + "Tz9Qm2Lp8Vr4Ws6Xy1Ab3Cd5"
SLACK = "xo" + "xb-" + "11112222-33334444-AbCdEfGhIjKl"


@pytest.mark.parametrize("label, text, secret", [
    ("one-time confirmation token", "graph_actions.py send-draft --confirm-token Zq7fKx2mWp9LrT4vYb8N", "Zq7fKx2mWp9LrT4vYb8N"),
    ("card token", "EA_CARD_TOKEN=Hy6tGv3sQw1ZxCe5RbN8 graph_actions.py send-draft", "Hy6tGv3sQw1ZxCe5RbN8"),
    ("oauth token", f"the Graph token is {JWT} today", JWT),
    ("api key", f"use key {API_KEY} for it", API_KEY),
    ("chat bot token", f"SLACK_BOT_TOKEN={SLACK}", SLACK),
    ("password", "password: hunter2go", "hunter2go"),
    ("cookie header", "Cookie: session=Qx81mZ0aLk; theme=dark", "Qx81mZ0aLk"),
    ("set-cookie header", "Set-Cookie: ea_pair=Pa1rT0kenV4lue; Path=/", "Pa1rT0kenV4lue"),
    ("authorization header", "Authorization: Basic dXNlcjpzZWNyZXRwYXNz", "dXNlcjpzZWNyZXRwYXNz"),
    ("authorization inline", '{"headers": "Authorization: Bearer Rk38vNq0Lm2Xc7Tz"}', "Rk38vNq0Lm2Xc7Tz"),
    ("sign-in link with a code", "open http://localhost:8765/?code=4/0AbCdEf9gHiJ&state=Xy7z", "4/0AbCdEf9gHiJ"),
    ("magic sign-in link", "https://sso.example.edu/login?token=Mg1cL1nkT0k3n&next=/home", "Mg1cL1nkT0k3n"),
    ("pairing token", "pair_token=Pr4Ir1ngT0k3nZz", "Pr4Ir1ngT0k3nZz"),
    ("push endpoint", "https://web.push.apple.com/QmPushSubscr1pt10nT0ken", "QmPushSubscr1pt10nT0ken"),
    ("relay key", "relay_key: Rl4yK3yS3cr3tV4l", "Rl4yK3yS3cr3tV4l"),
])
def test_the_scrubber_takes_out_each_secret_class(label, text, secret):
    out = iw.scrub_text(text)
    assert secret not in out, label
    assert iw.SECRET in out, label


def test_the_scrubber_takes_out_secrets_by_key_and_button_payloads():
    card = {"text": "Send this reply?", "token": "Tk1One2Time3",
            "actions": [{"label": "Send", "value": '{"draft_id": "d1", "confirm": "Cf9Tok"}'}],
            "push": {"endpoint": "https://example.org/x", "keys": {"p256dh": "BPk3y", "auth": "Au7h"}},
            "pairing_token": "PtXy12", "usage": {"prompt_tokens": 120, "max_tokens": 900}}
    out = iw.scrub(card)
    flat = json.dumps(out)
    for s in ("Tk1One2Time3", "Cf9Tok", "BPk3y", "Au7h", "PtXy12"):
        assert s not in flat
    assert out["actions"][0]["label"] == "Send" and out["actions"][0]["value"] == "<payload>"
    assert out["usage"] == {"prompt_tokens": 120, "max_tokens": 900}
    assert out["text"] == "Send this reply?"


def test_the_scrubber_takes_out_secret_values_held_in_the_environment(monkeypatch):
    monkeypatch.setenv("REMOTE_LLM_API_KEY", "LocalEndpointKey-77Qz")
    monkeypatch.setenv("NTFY_TOKEN", "NtfyT0kenValue99")
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    out = iw.scrub_text("the config said LocalEndpointKey-77Qz and NtfyT0kenValue99 plainly")
    assert "LocalEndpointKey-77Qz" not in out and "NtfyT0kenValue99" not in out


def test_the_scrubber_leaves_plain_words_alone():
    text = ("The basic structure of the talk is set. max_tokens: 1500 and 12 tokens left. "
            "See https://example.edu/events/2026/schedule for the room.")
    assert iw.scrub_text(text) == text


def test_the_scrubber_runs_before_the_store_sees_a_byte(store):
    _call([{"role": "user", "content": f"key {API_KEY} and Cookie: sid=Qq123456"}],
          content=f"I used {JWT}")
    raw = b"".join(gzip.decompress(p.read_bytes()) for p in _blob_files(store))
    raw += b"".join(p.read_bytes() for p in store.rglob("records.jsonl"))
    for s in (API_KEY, "Qq123456", JWT):
        assert s.encode() not in raw


# ── the switch, and a store that fails ───────────────────────────────

def _write_remote_cfg(priv, **over):
    import remote_llm
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", **over}
    owner_trust.write_owner_file(priv / remote_llm.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)


def test_with_the_switch_off_nothing_is_written(tmp_path, monkeypatch, clock):
    import remote_llm
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(remote_llm, "_owner", lambda: True)
    iw.reset_switch()
    _write_remote_cfg(priv)                         # no work_record key: off
    assert not iw.enabled()
    assert _call([{"role": "user", "content": "x"}]) == ""
    assert iw.decision("rule", inputs={}) == "" and iw.shown("briefing", [(iw.item(rows=["r"]), "top", 1)]) == 0
    assert not (priv / iw.DIRNAME).exists()
    _write_remote_cfg(priv, work_record="on")
    iw.reset_switch()
    assert iw.enabled() and _call([{"role": "user", "content": "x"}])
    _write_remote_cfg(priv, work_record="yes")      # only "on" turns it on
    iw.reset_switch()
    assert not iw.enabled()
    iw.reset_switch()


def test_a_resident_process_records_nothing_and_has_no_switch(tmp_path, monkeypatch, clock):
    import remote_llm
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    _write_remote_cfg(priv, work_record="on")
    monkeypatch.setattr(iw, "_owner", lambda: False)
    monkeypatch.setattr(remote_llm, "_owner", lambda: False)
    iw.reset_switch()
    assert not iw.enabled()
    assert _call([{"role": "user", "content": "mail text"}]) == ""
    assert not (priv / iw.DIRNAME).exists()
    assert iw.main(["stats"]) == 2
    iw.reset_switch()


def test_the_store_is_refused_inside_the_resident_tree(tmp_path, monkeypatch, clock):
    tree = tmp_path / "ea"
    (tree / "private").mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("EA_DIR", str(tree))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tree / "private"))
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: True)
    before = iw.COUNTS["failed"]
    assert _call([{"role": "user", "content": "mail text"}]) == ""
    assert iw.COUNTS["failed"] == before + 1
    assert not (tree / "private" / iw.DIRNAME).exists()


def test_a_failing_store_never_raises_into_the_caller(store, monkeypatch):
    def broken():
        raise OSError("disk full")
    monkeypatch.setattr(iw, "root", broken)
    assert _call([{"role": "user", "content": "x"}]) == ""
    assert iw.verdict([{"key": "row:r1", "verdict": "kept"}]) == ""
    assert iw.COUNTS["failed"] == 2


def test_a_writer_given_odd_arguments_never_raises(store):
    assert iw.local_call(None, lane="x", model="m", settings=None, ok=True, usage="not a dict") == ""
    assert iw.hosted_call("review", "p", {"text": "a"}, model="opus", seconds=None) == ""
    assert iw.shown("briefing", [("not an item", "top", 1)]) == 0
    assert iw.decision("rule", results=5) == ""
    assert iw.COUNTS["failed"] == 4


def test_a_failing_store_leaves_the_model_call_whole(store, monkeypatch, tmp_path):
    """remote_llm.chat answers as before when the record cannot be written."""
    import remote_llm as rl
    priv = Path(os.environ["EA_PRIVATE_DIR"])
    _write_remote_cfg(priv, work_record="on")
    monkeypatch.setenv("REMOTE_LLM_API_KEY", "test-key")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(iw, "_append", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    out = {"model": "m-1", "choices": [{"message": {"content": "fine"}, "finish_reason": "stop"}],
           "usage": {"prompt_tokens": 2, "completion_tokens": 1}}
    res = rl.chat([{"role": "user", "content": "q"}], purpose="t", opener=_opener(out))
    assert res["content"] == "fine" and iw.COUNTS["failed"] == 1


def test_an_append_gives_up_while_forget_holds_the_store(store, monkeypatch):
    _call([{"role": "user", "content": "first"}])
    monkeypatch.setattr(iw, "BUSY_WAIT_S", 0.05)
    with iw._store_lock(iw.root(), True, None):
        assert _call([{"role": "user", "content": "second"}]) == ""
    assert iw.COUNTS["busy"] == 1 and len(_recs(store, "call")) == 1


# ── file modes ───────────────────────────────────────────────────────

def _mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


def test_the_store_is_owner_only(store):
    _call([{"role": "user", "content": "x"}])
    iw.sync()
    month = store / "2026-03"
    assert _mode(store) == 0o700 and _mode(month) == 0o700 and _mode(month / "blobs") == 0o700
    assert _mode(month / "records.jsonl") == 0o600 and _mode(store / "index.sqlite") == 0o600
    assert all(_mode(p) == 0o600 for p in _blob_files(store))


def test_a_group_readable_store_dir_is_tightened(store):
    store.mkdir(mode=0o700)
    os.chmod(store, 0o750)
    _call([{"role": "user", "content": "x"}])
    assert _mode(store) == 0o700


# ── purpose ──────────────────────────────────────────────────────────

def test_each_record_is_marked_with_its_purpose(store, monkeypatch):
    _call([{"role": "user", "content": "a"}], lane="mail-tune-x")
    _call([{"role": "user", "content": "b"}], lane="voice-eval-judge")
    _call([{"role": "user", "content": "c"}], lane="mail-extract")
    with iw.about(purpose="evaluation"):
        _call([{"role": "user", "content": "d"}], lane="briefing-morning")
    monkeypatch.setenv(iw.PURPOSE_ENV, "tuning")
    _call([{"role": "user", "content": "e"}], lane="draft-writer")
    got = [(r["lane"], r["purpose"]) for r in _recs(store, "call")]
    assert got == [("mail-tune-x", "tuning"), ("voice-eval-judge", "evaluation"),
                   ("mail-extract", "work"), ("briefing-morning", "evaluation"),
                   ("draft-writer", "tuning")]
    assert all(r["purpose"] in iw.PURPOSES for r in _recs(store))


# ── closing a month ──────────────────────────────────────────────────

def test_a_closed_month_is_compressed_checksummed_read_only_and_still_readable(store, clock):
    clock.at = datetime(2026, 2, 20, 18, 0, tzinfo=timezone.utc)
    _call([{"role": "user", "content": "february packet"}], content="february answer")
    with pytest.raises(ValueError):
        iw.close_month("2026-02", today=date(2026, 2, 27))
    clock.at = T0
    assert iw.close_month(today=date(2026, 3, 10)) == ["2026-02"]
    feb = store / "2026-02"
    assert (feb / "records.jsonl.gz").is_file() and not (feb / "records.jsonl").exists()
    assert _mode(feb) == 0o500 and _mode(feb / "records.jsonl.gz") == 0o400
    assert all(_mode(p) == 0o400 for p in _blob_files(store))
    assert iw.verify() == {"2026-02": []}
    (rec,) = _recs(store, "call")
    assert iw.blob("2026-02", rec["input"], store) == [{"role": "user", "content": "february packet"}]
    assert _call([{"role": "user", "content": "march"}])          # the open month takes appends
    assert iw.close_month(today=date(2026, 3, 10)) == []          # closed once
    with pytest.raises(ValueError):
        iw.close_month("2026-03", today=date(2026, 3, 10))


# ── the index ────────────────────────────────────────────────────────

def test_rebuild_index_gives_the_index_the_live_reads_built(store, clock):
    clock.at = datetime(2026, 2, 3, 15, 0, tzinfo=timezone.utc)
    with iw.about(task="plan", items=[iw.item(rows=["r1"], conv="c1"), iw.item(rows=["r2"])]):
        _call([{"role": "user", "content": "one"}])
    iw.sync()
    clock.at = T0
    _call([{"role": "user", "content": "two"}])
    iw.shown("briefing:morning-briefing", [(iw.item(rows=["r3"], conv="c3"), "top", 1)])
    iw.sync()
    iw.close_month(today=date(2026, 3, 10))
    _call([{"role": "user", "content": "three"}])
    iw.stats()
    live = iw.dump_index()
    assert iw.rebuild_index() == 4
    assert iw.dump_index() == live
    refs = {r[0] for r in live["refs"]}
    assert {"conv:c1", "row:r1", "row:r2", "conv:c3", "row:r3", ""} <= refs


def test_stats_counts_by_month_task_and_purpose(store):
    _call([{"role": "user", "content": "a"}], lane="briefing-morning")
    _call([{"role": "user", "content": "b"}], lane="mail-tune")
    st = iw.stats()
    assert st["months"]["2026-03"]["records"] == 2 and st["months"]["2026-03"]["disk_bytes"] > 0
    assert st["tasks"]["plan"]["records"] == 1 and st["tasks"]["extract"]["records"] == 1
    assert st["purposes"] == {"work": st["purposes"]["work"], "tuning": st["purposes"]["tuning"]}


# ── outcomes ─────────────────────────────────────────────────────────

def _ledger(rows, events):
    import closure
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY, conversation_id TEXT, status TEXT, "
                 "updated_at TEXT, last_action TEXT)")
    conn.executemany("INSERT INTO ledger VALUES (?,?,?,?,?)", rows)
    closure.ensure_schema(conn)
    for ts, eid, kind, signal, note, actor, *ev in events:
        closure.record_event(conn, eid, kind, signal=signal, note=note, actor=actor, ts=ts,
                             evidence=ev[0] if ev else None)
    return conn


def _z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_outcomes_join_each_shown_item_to_the_owners_first_act(store, clock):
    shown_at = T0
    iw.shown("briefing:morning-briefing", [
        (iw.item(rows=["r-a"], conv="c-a"), "top", 1),       # no reply needed, 3 hours later
        (iw.item(rows=["r-b"], conv="c-b"), "needs", 1),     # acted after 50 hours: nothing
        (iw.item(rows=["r-c"], conv="c-c"), "top", 2),       # sent as written
        (iw.item(rows=["r-d"], conv="c-d"), "flex", 1),      # Later on Home: its update event
    ])
    conn = _ledger(
        rows=[("r-a", "c-a", "closed", _z(T0), ""), ("r-b", "c-b", "closed", _z(T0), ""),
              ("r-c", "c-c", "closed", _z(T0), ""), ("r-m", "c-m", "closed", _z(T0), ""),
              ("r-m2", "c-m", "closed", _z(T0), ""),
              ("r-d", "c-d", "snoozed", _z(T0 + timedelta(hours=5)), "snoozed until Friday")],
        events=[(_z(T0 + timedelta(hours=3)), "r-a", "close", "user_handled",
                 "No reply needed: the owner's tap on Home", "home"),
                (_z(T0 + timedelta(hours=50)), "r-b", "close", "user_stated", "done", "chat"),
                (_z(T0 + timedelta(hours=1)), "r-c", "close", "linked_send", "Email sent via EA Send button", "bot"),
                (_z(T0 + timedelta(hours=2)), "r-m", "close", "user_stated", "handled it", "chat"),
                (_z(T0 + timedelta(hours=2)), "r-m2", "close", "user_stated", "handled it", "chat"),
                (_z(T0 + timedelta(hours=4)), "r-a", "close", "llm:reconcile", "looks done", "reconcile"),
                (_z(T0 + timedelta(hours=5)), "r-d", "update", "", "", "owner",
                 {"what": "later", "changed": {"status": ["open", "snoozed"]}, "surface": "home"})])
    sends = ([{"ts": _z(T0 + timedelta(hours=1, minutes=1)), "draft_id": "d-c", "outcome": "sent",
               "unchanged": True}], {"d-c": "c-c"})
    clock.at = T0 + timedelta(days=4)
    got = iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={"d-c": ["r-c"]}, draft_outcomes=sends)
    assert got["shown"] == 4 and got["pending"] == 0 and got["misses"] == 1 and got["written"] == 5
    outs = {o["items"][0]["key"]: o for o in _recs(store, "outcome")}
    assert outs["conv:c-a"]["act"] == "no_reply_needed" and outs["conv:c-a"]["seconds"] == 3 * 3600
    assert outs["conv:c-a"]["surface"] == "briefing:morning-briefing" and outs["conv:c-a"]["section"] == "top"
    assert outs["conv:c-b"]["act"] == "nothing" and outs["conv:c-b"]["seconds"] is None
    assert outs["conv:c-c"]["act"] == "sent_as_written" and outs["conv:c-c"]["seq"]
    assert outs["conv:c-d"]["act"] == "later"
    assert outs["conv:c-m"]["miss"] is True and outs["conv:c-m"]["act"] == "done"
    assert all(o["for_day"] == "2026-03-10" and o["purpose"] == "work" for o in outs.values())
    again = iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={"d-c": ["r-c"]}, draft_outcomes=sends)
    assert again["written"] == 0 and len(_recs(store, "outcome")) == 5


def test_an_open_window_waits_for_a_later_run(store, clock):
    iw.shown("briefing:afternoon-catchup", [(iw.item(rows=["r-x"]), "pending", 1)])
    conn = _ledger(rows=[], events=[])
    clock.at = T0 + timedelta(hours=30)
    got = iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={}, draft_outcomes=([], {}))
    assert got["pending"] == 1 and got["written"] == 0
    clock.at = T0 + timedelta(hours=49)
    got = iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={}, draft_outcomes=([], {}))
    assert got["nothing"] == 1 and got["written"] == 1


def test_the_nightly_job_closes_past_months_then_joins_outcomes(store, clock, monkeypatch):
    clock.at = datetime(2026, 2, 27, 17, 0, tzinfo=timezone.utc)
    iw.shown("briefing:morning-briefing", [(iw.item(rows=["r-n"], conv="c-n"), "top", 1)])
    clock.at = datetime(2026, 3, 2, 10, 0, tzinfo=timezone.utc)      # three days later
    monkeypatch.setattr(iw, "_ledger_conn", lambda: _ledger(rows=[], events=[]))
    monkeypatch.setattr(iw, "_drafts_rows", lambda: {})
    monkeypatch.setattr(iw, "_draft_outcomes", lambda: ([], {}))
    assert iw.main(["nightly"]) == 0
    assert (store / "2026-02" / "records.jsonl.gz").is_file()
    (o,) = _recs(store, "outcome")
    assert o["for_day"] == "2026-02-27" and o["act"] == "nothing" and o["ts"].startswith("2026-03-02")


def test_the_owners_acts_are_his_alone():
    rows = [("close", "user_confirmed", "", "card"), ("close", "linked_send", "", "bot"),
            ("close", "user_handled", "No reply needed: the owner's click on the Replies card", "bot"),
            ("close", "llm:reconcile", "", "reconcile"), ("close", "duplicate_of", "", "cli"),
            ("confirm", "", "", "card"), ("reject", "", "", "card"), ("hold", "", "", "home"),
            ("reopen", "", "", "intake"), ("reopen", "", "", "user"), ("fold", "", "", "cli")]
    acts = [iw.act_of({"kind": k, "signal": s, "note": n, "actor": a}) for k, s, n, a in rows]
    assert acts == ["done", "sent", "no_reply_needed", "", "", "done", "not_done", "not_done",
                    "", "not_done", ""]
    # Later and Waiting on them are update events; a lane's or code's is not his
    later, waiting = json.dumps({"what": "later"}), {"what": "waiting"}
    assert iw.act_of({"kind": "update", "actor": "owner", "evidence": later}) == "later"
    assert iw.act_of({"kind": "update", "actor": "unknown", "evidence": waiting}) == "waiting"
    assert iw.act_of({"kind": "update", "actor": "lane:morning-briefing", "evidence": later}) == ""
    assert iw.act_of({"kind": "update", "actor": "code:resurrect", "evidence": later}) == ""
    assert iw.act_of({"kind": "update", "actor": "owner", "evidence": {"changed": {}}}) == ""
    assert iw.act_of({"kind": "add", "actor": "owner"}) == "" and iw.act_of({"kind": "carded"}) == ""


# ── forget ───────────────────────────────────────────────────────────

def test_forget_removes_an_items_records_and_unshared_blobs_and_keeps_shared_ones(store, clock):
    shared = [{"role": "user", "content": "the same prompt for two items"}]
    with iw.about(task="deeper", items=[iw.item(rows=["r-a"], conv="c-a", ref="item:r-a")]):
        _call(shared, content="answer about A alone")
    with iw.about(task="deeper", items=[iw.item(rows=["r-b"], conv="c-b", ref="item:r-b")]):
        _call(shared, content="answer about B alone")
    packet = {"items": [{"ref": "R1", "title": "Lab key for the visitor", "summary": "A's words"},
                        {"ref": "R2", "title": "Budget table", "summary": "B's words"}]}
    with iw.about(task="plan", items=[iw.item(rows=["r-a"], conv="c-a", ref="R1"),
                                      iw.item(rows=["r-b"], conv="c-b", ref="R2")]):
        _call([{"role": "system", "content": "Pick."}, {"role": "user", "content": json.dumps(packet)}],
              content=json.dumps({"get_done_today": [{"ref": "R1", "why": "A first"},
                                                     {"ref": "R2", "why": "then B"}]}))
    iw.shown("briefing:morning-briefing", [(iw.item(rows=["r-a"], conv="c-a"), "top", 1)])
    before = _blob_files(store)
    plan = iw.forget("conv:c-a")
    assert plan["done"] is False and plan["records_removed"] == 2 and plan["records_cut"] == 1
    assert "backup" in plan["note"]
    assert _blob_files(store) == before                     # nothing changed without --yes
    got = iw.forget("conv:c-a", yes=True)
    assert got["done"] is True
    recs = _recs(store)
    assert not any(iw.matches(d, "conv:c-a") for r in recs for d in r.get("items") or [])
    calls = [r for r in recs if r["kind"] == "call"]
    assert len(calls) == 2
    b_alone = next(r for r in calls if r["task"] == "deeper")
    assert iw.blob("2026-03", b_alone["input"], store) == shared        # the shared blob stays
    files = {p.name for p in _blob_files(store)}
    assert b_alone["input"] in files and b_alone["output"] in files
    plan_call = next(r for r in calls if r["task"] == "plan")
    assert [d["key"] for d in plan_call["items"]] == ["conv:c-b"]
    blob_text = json.dumps(iw.blob("2026-03", plan_call["input"], store))
    blob_text += json.dumps(iw.blob("2026-03", plan_call["output"], store))
    assert "Lab key" not in blob_text and "A's words" not in blob_text and "A first" not in blob_text
    assert "Budget table" in blob_text and "then B" in blob_text
    raw = b"".join(gzip.decompress(p.read_bytes()) for p in _blob_files(store))
    assert b"answer about A alone" not in raw and b"Lab key" not in raw
    (tomb,) = _recs(store, "tombstone")
    assert tomb["count"] == 3 and "c-a" not in json.dumps(tomb)
    assert iw.forget("conv:c-a")["records_removed"] == 0
    assert not iw._query(store, "SELECT * FROM refs WHERE ref = ?", ("conv:c-a",))


def test_forget_in_a_closed_month_renews_its_checksums(store, clock):
    clock.at = datetime(2026, 2, 11, 17, 0, tzinfo=timezone.utc)
    with iw.about(items=[iw.item(rows=["r-k"], ref="item:r-k")]):
        _call([{"role": "user", "content": "kept thread record"}], content="about it")
    with iw.about(items=[iw.item(rows=["r-j"], ref="item:r-j")]):
        _call([{"role": "user", "content": "another"}], content="other")
    clock.at = T0
    iw.close_month(today=date(2026, 3, 10))
    out = iw.forget("row:r-k", yes=True)
    assert out["records_removed"] == 1 and out["blobs_removed"] == 2
    assert iw.verify() == {"2026-02": []}
    assert _mode(store / "2026-02") == 0o500
    assert [r["items"][0]["key"] for r in _recs(store, "call")] == ["row:r-j"]


def test_forget_refuses_a_key_that_names_no_item(store):
    with pytest.raises(ValueError):
        iw.forget("R1", yes=True)


# ── the hooks ────────────────────────────────────────────────────────

class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(payload, seen=None):
    def open_fn(req, timeout=None):
        if seen is not None:
            seen.append(json.loads(req.data))
        return _Resp(json.dumps(payload).encode())
    return open_fn


def test_the_local_models_one_call_logger_records_the_call_with_its_items(store, monkeypatch):
    import remote_llm as rl
    _write_remote_cfg(Path(os.environ["EA_PRIVATE_DIR"]))
    monkeypatch.setenv("REMOTE_LLM_API_KEY", "test-key")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    out = {"model": "m-1", "choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}],
           "usage": {"prompt_tokens": 5, "completion_tokens": 3}}
    with iw.about(task="plan", items=[iw.item(rows=["r1"], keep="local", view="full", ref="R1")]):
        rl.chat_json([{"role": "user", "content": "a kept thread's words"}], purpose="briefing-morning",
                     schema={"type": "object"}, schema_name="briefing_plan", opener=_opener(out))
    with pytest.raises(rl.RemoteLLMError):
        rl.chat([{"role": "user", "content": "q"}], purpose="mail-extract",
                opener=_opener({"model": "other", "choices": [{"message": {"content": "x"}}]}))
    ok, failed = _recs(store, "call")
    assert ok["task"] == "plan" and ok["ok"] is True and ok["settings"]["schema"] == "briefing_plan"
    assert ok["settings"]["thinking"] is False and ok["items"][0]["keep"] == "local"
    assert iw.blob("2026-03", ok["output"], store) == '{"a": 1}'
    assert failed["ok"] is False and failed["task"] == "extract" and "answered by other" in failed["error"]
    assert failed["output"] == ""
    assert "a kept thread's words" not in (Path(os.environ["EA_PRIVATE_DIR"]) / "remote-llm" / "calls.jsonl").read_text()


def test_a_tool_less_hosted_call_is_recorded_with_its_task(store, monkeypatch):
    import hosted_text as ht
    monkeypatch.setattr(ht, "model_for", lambda task: "claude")
    claude = lambda p, m, **kw: {"text": "verdicts", "cost_usd": 0.01, "rc": 0, "stderr": "",  # noqa: E731
                                 "usage": {"input_tokens": 40, "output_tokens": 4}}
    with iw.about(items=[iw.item(rows=["r9"], view="summary", keep="summary", ref="R9")]):
        r = ht.run("review", "the packet", "opus", claude=claude)
    assert r["text"] == "verdicts"
    (rec,) = _recs(store, "call")
    assert rec["task"] == "review" and rec["where"] == "hosted" and rec["harness"] == "claude"
    assert rec["tokens"] == {"in": 40, "out": 4} and rec["items"][0]["view"] == "summary"
    assert iw.blob("2026-03", rec["input"], store) == {"prompt": "the packet"}


def test_the_plan_verdict_names_what_code_kept_moved_and_dropped(store):
    import remote_briefing as rb
    cands = {"R1": {"ledger_id": "r1", "conversation_id": "c1"}, "R2": {"ledger_id": "r2"},
             "R3": {"ledger_id": "r3"}}
    obj = {"get_done_today": [{"ref": "R1"}, {"ref": "R9"}], "escalate": [{"ref": "R2"}],
           "drafts": [{"ref": "R3"}]}
    plan = {"get_done_today": [{"ref": "R1"}], "needs_you": [{"ref": "R2"}], "drafts": []}
    rb.plan_verdict(obj, plan, cands, calls=["c-1"])
    (v,) = _recs(store, "verdict")
    got = {r["ref"]: r["verdict"] for r in v["results"]}
    assert got == {"R1": "kept", "R2": "rewritten", "R3": "refused"} and v["calls"] == ["c-1"]


def test_the_review_items_carry_the_view_each_got():
    import briefing_review as br
    items = [{"ref": "R1", "section": "top", "ledger_id": "r1", "conversation_id": "c1"},
             {"ref": "R2", "section": "top", "ledger_id": "r2", "conversation_id": ""},
             {"ref": "R3", "section": "needs", "ledger_id": "r3", "conversation_id": "c3"},
             {"ref": "R4", "section": "needs", "ledger_id": "r4", "conversation_id": ""}]
    got = br.review_items(items, {}, {"cut": ["R4"], "withheld": ["R3"]},
                          {"r1": "full", "r2": "summary", "r3": "local", "r4": "full"})
    assert [(d["ref"], d["view"], d["keep"]) for d in got] == [
        ("R1", "full", "full"), ("R2", "summary", "summary"), ("R3", "fixed line", "local"),
        ("R4", "none", "full")]


def test_the_briefing_post_records_each_item_it_lists_as_shown(store):
    import remote_briefing as rb
    view = {"items": [{"section": "top", "ledger_id": "r1", "conversation_id": "c1", "kept": ""},
                      {"section": "top", "ledger_id": "r2", "conversation_id": "", "kept": "facts"},
                      {"section": "needs", "ledger_id": "r3", "conversation_id": "c3", "kept": ""}]}
    assert rb.note_shown("morning-briefing", view) == 3
    got = [(r["items"][0]["key"], r["section"], r["rank"], r["items"][0].get("keep", ""))
           for r in _recs(store, "shown")]
    assert got == [("conv:c1", "top", 1, ""), ("row:r2", "top", 2, "facts"), ("conv:c3", "needs", 1, "")]


# ── replay ───────────────────────────────────────────────────────────

def test_an_offline_replay_scores_stored_outputs_and_sends_nothing(store, clock, monkeypatch):
    import subprocess
    import urllib.request
    import hosted_text
    import remote_llm
    sent = []

    def refuse(*a, **k):
        sent.append(a)
        raise AssertionError("an offline replay sent something")
    monkeypatch.setattr(remote_llm, "chat", refuse)
    monkeypatch.setattr(remote_llm, "_post", refuse)
    monkeypatch.setattr(hosted_text, "run", refuse)
    monkeypatch.setattr(hosted_text, "_call", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    a, b = iw.item(rows=["r-a"], conv="c-a", ref="R1"), iw.item(rows=["r-b"], conv="c-b", ref="R2")
    with iw.about(task="plan", items=[a, b]):
        _call([{"role": "user", "content": "the kept and the open thread's words"}],
              content=json.dumps({"get_done_today": [{"ref": "R1"}], "flexes": [{"ref": "R2"}]}))
    iw.shown("briefing:morning-briefing", [(a, "top", 1), (b, "flex", 1)])
    conn = _ledger(rows=[("r-a", "c-a", "closed", _z(T0), ""), ("r-b", "c-b", "open", _z(T0), "")],
                   events=[(_z(T0 + timedelta(hours=2)), "r-a", "close", "user_stated", "done", "chat")])
    clock.at = T0 + timedelta(days=3)
    iw.outcomes(date(2026, 3, 10), conn=conn, drafts_rows={}, draft_outcomes=([], {}))
    got = iw.replay(date(2026, 3, 10), "plan", offline=True)
    assert got["calls"] == 1 and got["items"] == 2
    assert got["by_list"]["get_done_today"] == {"items": 1, "acted": 1, "nothing": 0, "no_outcome": 0,
                                                "acts": {"done": 1}}
    assert got["by_list"]["flexes"]["nothing"] == 1
    assert sent == []
    with pytest.raises(ValueError):
        iw.replay(date(2026, 3, 10), "plan", offline=False)
    assert iw.main(["replay", "--day", "2026-03-10", "--task", "plan"]) == 2
    assert sent == []


def test_a_deeper_briefing_call_carries_its_row_and_codes_verdict(store, monkeypatch, tmp_path):
    import briefing_review
    import home_deeper as D
    import ledger
    answer = json.dumps({"history": ["The visitor asked for a lab key."], "stakes": [], "unknown": [],
                         "steps": []})

    def local(prompt):
        # remote_llm.chat's logger, as the real call path runs it
        iw.local_call([{"role": "user", "content": prompt}], lane=D.PURPOSE, model="local-27b",
                      settings={}, ok=True, contents=[answer])
        return {"ok": True, "text": answer, "usage": {}, "reason": ""}
    monkeypatch.setattr(D, "LOCAL", local)
    monkeypatch.setattr(D, "_zone", lambda: ZONE)
    monkeypatch.setattr(D, "_sources", lambda: ({}, ""))
    monkeypatch.setattr(D, "_project", lambda lid, conn=None: None)
    monkeypatch.setattr(briefing_review, "read_ledger",
                        lambda ids, convs, **kw: {"rows": {}, "by_conv": {}, "naming": {}, "events": {}})
    monkeypatch.setattr(ledger, "with_owner_decisions", lambda rows, db_path=None: rows)
    row = {"id": "task-k1", "type": "task", "status": "open", "description": "Lab key for the visitor",
           "conversation_id": "conv-k1", "date_identified": "2026-03-09", "updated_at": "2026-03-09T10:00:00Z"}
    got = D.write_one(row, now=T0.timestamp(), level="summary", order=["local"],
                      store=D.Store(tmp_path / "home-briefings.sqlite"))
    assert got["calls"] == 1
    (call,) = _recs(store, "call")
    assert call["task"] == "deeper" and call["items"][0]["key"] == "conv:conv-k1"
    assert call["items"][0]["rows"] == ["task-k1"] and call["items"][0]["keep"] == "summary"
    assert call["items"][0]["view"] == "summary"
    (v,) = _recs(store, "verdict")
    assert v["calls"] == [call["id"]] and v["results"][0]["verdict"] in ("kept", "rewritten")


def test_the_writer_records_its_thread_and_what_code_did_with_the_body(store, monkeypatch, tmp_path):
    import draft_ab
    import email_writer as ew
    import remote_llm as rl
    import resident_io
    priv = Path(os.environ["EA_PRIVATE_DIR"])
    _write_remote_cfg(priv, drafting="remote")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(draft_ab, "_style_profile", lambda addr: "{}")
    monkeypatch.setattr(resident_io, "read_text", lambda p: None)

    def chat(messages, **kw):
        iw.local_call(messages, lane=kw.get("purpose") or "", model="local-27b", settings={}, ok=True,
                      contents=["Yes, the slides go out tonight."])
        return {"content": "Yes, the slides go out tonight.", "contents": ["Yes, the slides go out tonight."],
                "latency_ms": 500}

    class NoGraph:
        def __getattr__(self, name):
            raise RuntimeError("no mailbox in a test")
    out = tmp_path / "body.txt"
    ans, code = ew.write("pat@example.edu", "Pat asks about the slides. SAY: yes, tonight.", str(out),
                         conversation_id="conv-s1", graph=NoGraph(), chat=chat)
    assert code == 0 and ans["status"] == "ok"
    (call,) = _recs(store, "call")
    assert call["task"] == "draft" and call["items"][0]["key"] == "conv:conv-s1"
    (v,) = _recs(store, "verdict")
    assert v["task"] == "draft" and v["results"][0]["verdict"] == "kept" and v["calls"] == [call["id"]]
