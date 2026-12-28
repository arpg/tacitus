"""The before and after texts of the monthly style report live one cycle
in the resident's space (style_analysis.py), and the owner's work record
keeps the pairs for good (item_work.py).

`state/style-analysis/<YYYY-MM>.json` holds `most_edited`: the full text
of the drafts the owner changed most and of what he sent. The resident
reads them after the run; the owner's pass at the start of the next run
takes the texts out of every saved report and keeps the figures. With the
work record on, every pair is kept there first, owner-private, with its
keep level; with it off, the texts go and nothing keeps them.

Made-up people, domains and words only; nothing reaches the network or the
real private directory."""
import argparse
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_capture as dc  # noqa: E402
import item_work as iw  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
import resident_io  # noqa: E402
import style_analysis as sa  # noqa: E402

ME = "owner@example.edu"
OPEN = "sam.open@partner.example.net"
KEPT = "lee.kept@kept.example.org"
NOW = datetime(2026, 12, 1, 11, 40, tzinfo=timezone.utc)

DRAFT_OPEN = ("Hi Sam,\n\nThe survey dates are set for the week of the ninth, and the crew "
              "will bring the long tripod. Let me know if the gate code changed.\n\nBest, Kit")
SENT_OPEN = ("Hi Sam,\n\nThe survey dates are set for the week of the ninth. Has the gate "
             "code changed since spring? The crew brings the tripod.\n\nCheers, Kit")
DRAFT_KEPT = ("Hi Lee,\n\nThe ventilation fan in the lower gallery is due for its check, so "
              "the crew will come on Tuesday with the meter and the spare belt.\n\nBest, Kit")
SENT_KEPT = ("Hi Lee,\n\nThe north shaft stays closed until the inspector signs off. The crew "
             "comes Tuesday with the meter and checks the ventilation fan then.\n\nThanks, Kit")
TEXT_WORDS = ("long tripod", "gate code", "north shaft", "ventilation fan")


@pytest.fixture
def env(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(rl, "api_key", lambda: "")          # no key: no local model
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    report = ea / "state" / "style-analysis"
    monkeypatch.setattr(sa, "REPORT_DIR", report)
    monkeypatch.setattr(sa, "LATEST", report / "latest.json")
    monkeypatch.setattr(sa, "AUDIENCE_CONFIG", ea / "config" / "style-audiences.json")
    monkeypatch.setattr(dc, "STORE", ea / "state" / "draft-bodies")
    monkeypatch.setattr(dc, "purge", lambda *a, **k: 0)
    # the work record's clock and switch (off unless a test turns it on)
    monkeypatch.setattr(iw, "_now", lambda: NOW)
    monkeypatch.setattr(iw, "_zone", lambda: ZoneInfo("America/Denver"))
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    monkeypatch.setattr(iw, "enabled", lambda: False)
    monkeypatch.setattr(iw, "_drafts_rows", lambda: {"D-open": ["r-survey"]})
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
           "keep_from_frontier": {"domains": ["kept.example.org"], "addresses": [], "admissions": True}}
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()
    return {"priv": priv, "ea": ea, "report": report, "mp": monkeypatch, "tmp": tmp_path}


def _work_record_on(env):
    env["mp"].setattr(iw, "enabled", lambda: True)


def _capture(draft_id, to, conv, subject, captured_at, body):
    dc.STORE.mkdir(parents=True, exist_ok=True)
    (dc.STORE / f"{dc._key(draft_id)}.json").write_text(json.dumps({
        "draft_id": draft_id, "conversation_id": conv, "subject": subject, "to": to,
        "verb": "create-reply", "first_captured_at": captured_at, "captured_at": captured_at,
        "revisions": 1, "body": body}), encoding="utf-8")


def _sent(mid, to, conv, subject, sent_at, body):
    return {"id": mid, "conversationId": conv, "sentDateTime": sent_at, "subject": subject,
            "from": {"emailAddress": {"address": ME, "name": "Kit Owner"}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in to],
            "body": {"contentType": "text", "content": body}}


OCTOBER = [_sent("s-open", [OPEN], "c-open", "RE: Survey dates", "2026-10-20T10:00:00Z", SENT_OPEN),
           _sent("s-kept", [KEPT], "c-kept", "RE: Shaft access", "2026-10-21T10:00:00Z", SENT_KEPT)]
# the next month's mail: other threads, so October's pairs are not made again
NOVEMBER = [_sent(f"s-n{i}", [OPEN], f"c-n{i}", f"Field note {i}", f"2026-11-{10 + i}T10:00:00Z",
                  f"Hi Sam,\n\nThe gauge reading for day {i} is in the shared folder.\n\nCheers, Kit")
            for i in range(3)]


def _october_captures():
    _capture("D-open", [OPEN], "c-open", "RE: Survey dates", "2026-10-20T09:00:00Z", DRAFT_OPEN)
    _capture("D-kept", [KEPT], "c-kept", "RE: Shaft access", "2026-10-21T09:00:00Z", DRAFT_KEPT)


def _run(env, mail):
    corpus = env["tmp"] / "corpus.json"
    corpus.write_text(json.dumps(mail), encoding="utf-8")
    args = argparse.Namespace(corpus=str(corpus), days=90, own_domain="example.edu", dispatch=False)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        assert sa.cmd_run(args) == 0, err.getvalue()
    return json.loads(out.getvalue())


def _saved(env, name):
    return json.loads((env["report"] / name).read_text(encoding="utf-8"))


def _resident_text(env) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(env["report"].rglob("*")) if p.is_file())


def _without_texts(report):
    out = json.loads(json.dumps(report))
    for p in out["draft_edits"]["most_edited"]:
        for k in sa.PAIR_TEXTS:
            p.pop(k, None)
    return out


def _edits():
    base = owner_trust.private_dir() / iw.DIRNAME
    if not base.is_dir():
        return []
    return [(m, r) for m, _o, r in iw.records(base) if r.get("kind") == "edit"]


def test_the_texts_leave_the_saved_report_after_one_cycle_and_the_figures_stay(env):
    _october_captures()
    _run(env, OCTOBER)
    october = _saved(env, "2026-10.json")
    assert october["draft_edits"]["most_edited"][0]["drafted"] == DRAFT_OPEN, "the resident reads them now"
    _run(env, NOVEMBER)                       # the next month's run
    after = _saved(env, "2026-10.json")
    assert not any(w in json.dumps(after) for w in TEXT_WORDS)
    assert after == dict(_without_texts(october), keep_checked=True), "the figures are unchanged"
    pair = after["draft_edits"]["most_edited"][0]
    assert pair["draft_words"] == 31 and pair["overlap_pct"] == 65 and pair["subject"] == "RE: Survey dates"
    assert sa.render(after, []).count("RE: Survey dates") == 1, "the digest still renders"
    assert not any(w in _resident_text(env) for w in TEXT_WORDS)


def test_with_the_work_record_off_nothing_keeps_the_texts(env):
    _october_captures()
    _run(env, OCTOBER)
    result = _run(env, NOVEMBER)
    assert result["swept"]["texts"] == 2 and result["swept"]["work_record"] == 0
    assert _edits() == [] and not (env["priv"] / iw.DIRNAME).exists()


def test_with_the_work_record_on_every_pair_is_kept_for_good_owner_side(env):
    _work_record_on(env)
    # the owner edited the open draft in its Send card first
    iw.edit(iw.CARD_EDIT, iw.item(conv="c-open"), DRAFT_OPEN, SENT_OPEN, draft_id="D-open")
    _october_captures()
    first = _run(env, OCTOBER)
    october = _saved(env, "2026-10.json")
    edits = october["draft_edits"]
    assert edits["in_work_record"] == 2 and edits["edited_in_card"] == 1 and edits["kept"] == 1
    assert edits["most_edited"][0]["edited_in_card"] is True
    assert first["draft_pairs"] == 2
    sent = {r["subject"]: (m, r) for m, r in _edits() if r["where"] == iw.SENT_EDIT}
    base = owner_trust.private_dir() / iw.DIRNAME
    m, r = sent["RE: Survey dates"]
    assert iw.blob(m, r["input"], base) == DRAFT_OPEN and iw.blob(m, r["output"], base) == SENT_OPEN
    assert r["purpose"] == "work" and r["items"][0]["keep"] == "full" and r["edited_in_card"] is True
    assert r["items"][0]["key"] == "conv:c-open" and r["items"][0]["rows"] == ["r-survey"]
    assert (r["draft_words"], r["sent_words"], r["overlap_pct"]) == (31, 27, 65)
    m, r = sent["RE: Shaft access"]
    assert iw.blob(m, r["output"], base) == SENT_KEPT and r["items"][0]["keep"] == "local", \
        "a kept pair is kept too, owner-private, with its level"
    # the next run: the texts leave the resident's files, the work record keeps them, once
    second = _run(env, NOVEMBER)
    assert second["swept"]["texts"] == 2 and second["swept"]["work_record"] == 0
    assert not any(w in _resident_text(env) for w in TEXT_WORDS)
    assert len([1 for _m, r in _edits() if r["where"] == iw.SENT_EDIT]) == 2
    assert all(p.stat().st_mode & 0o077 == 0 for p in base.rglob("*") if p.is_file())


OLD_OPEN = {"subject": "RE: Survey dates", "to": [OPEN], "sent_at": "2026-09-02T10:00:00Z", "revisions": 1,
            "draft_words": 31, "sent_words": 27, "length_change_pct": -13, "overlap_pct": 65,
            "drafted": DRAFT_OPEN, "sent": SENT_OPEN}
OLD_KEPT = {"subject": "RE: Shaft access", "to": [KEPT], "sent_at": "2026-09-03T10:00:00Z", "revisions": 1,
            "draft_words": 31, "sent_words": 27, "length_change_pct": -13, "overlap_pct": 40,
            "drafted": DRAFT_KEPT, "sent": SENT_KEPT}
OLD_REPORT = {"window": {"from": "2026-06-03", "to": "2026-09-01"}, "closings": {"Best": 2},
              "draft_edits": {"pairs": 2, "untouched": 0, "most_edited": [OLD_KEPT, OLD_OPEN]}}


def _old_reports(env):
    env["report"].mkdir(parents=True, exist_ok=True)
    for name in ("2026-08.json", "2026-09.json", "latest.json"):
        (env["report"] / name).write_text(json.dumps(OLD_REPORT, indent=2), encoding="utf-8")


def test_the_owners_pass_sweeps_the_reports_saved_before_once(env):
    """Reports saved before the texts expired: the pass keeps their pairs in
    the work record (each once, though three files hold them), then takes
    the texts out; a second pass changes nothing."""
    _work_record_on(env)
    _old_reports(env)
    counts = sa.sweep(sa.keep_decision())
    assert counts == {"reports": 3, "pairs": 3, "closings": 0, "texts": 3, "work_record": 2, "failed": 0}
    for name in ("2026-08.json", "2026-09.json", "latest.json"):
        edits = _saved(env, name)["draft_edits"]
        assert edits["most_edited"] == [{k: v for k, v in OLD_OPEN.items() if k not in sa.PAIR_TEXTS}]
        assert edits["kept"] == 1 and edits["pairs"] == 2
    assert not any(w in _resident_text(env) for w in TEXT_WORDS)
    kept = {r["subject"]: r for _m, r in _edits()}
    assert set(kept) == {"RE: Survey dates", "RE: Shaft access"}
    assert kept["RE: Shaft access"]["items"] == [] and kept["RE: Shaft access"]["from_report"] == "2026-08.json"
    assert sa.sweep(sa.keep_decision()) == {"reports": 0, "pairs": 0, "closings": 0, "texts": 0,
                                            "work_record": 0, "failed": 0}
    assert len(_edits()) == 2


def test_a_process_that_is_not_the_owners_leaves_the_saved_reports(env):
    _old_reports(env)
    env["mp"].setattr(rl, "_owner", lambda: False)
    _run(env, NOVEMBER)
    assert _saved(env, "2026-08.json") == OLD_REPORT, "the owner's next run sweeps them"


# ── a pause of the assistant ─────────────────────────────────────────

@pytest.fixture
def held(env, monkeypatch):
    """The monthly run and the weekly sync as the schedule makes them."""
    import ea_config
    import institution
    import mail_mediation
    import style_profiles as sp
    calls = {"synced": [], "dispatch": [], "local": [], "purge": 0, "mediated": False}

    def purge(*a, **k):
        calls["purge"] += 1
        return 0
    monkeypatch.setattr(sa, "fetch", lambda days: list(OCTOBER))
    monkeypatch.setattr(sa, "dispatch", lambda path, digest: calls["dispatch"].append(path.name) or "sent")
    monkeypatch.setattr(sa, "read_kept", lambda pairs: calls["local"].append(len(pairs)) or 0)
    monkeypatch.setattr(dc, "purge", purge)
    monkeypatch.setattr(institution, "own_domain", lambda: "example.edu")
    monkeypatch.setattr(mail_mediation, "forward_or_none", lambda *a, **k: None)
    monkeypatch.setattr(mail_mediation, "check_child_parse", lambda *a, **k: calls["mediated"])
    monkeypatch.setattr(sp, "cmd_sync", lambda args: calls["synced"].append(1))

    def pause(state):
        monkeypatch.setattr(ea_config, "scheduled_pause", lambda: (state, "" if state == "running" else "the line."))
    calls["pause"] = pause
    monkeypatch.setattr(sys, "argv", ["style_analysis.py", "run", "--dispatch"])
    calls["run"] = sa.main
    calls["sync"] = lambda: sp.main(["sync", "--days", "21"])
    return calls


@pytest.mark.parametrize("state, code", [("paused", 0), ("owner-paused", 0), ("unreadable", 1)])
def test_in_a_pause_the_old_texts_go_and_no_report_is_made(env, held, capsys, state, code):
    _old_reports(env)
    _october_captures()
    held["pause"](state)
    assert held["run"]() == code
    assert held["dispatch"] == held["local"] == [] and held["purge"] == 1
    assert not any(w in _resident_text(env) for w in TEXT_WORDS), "the texts whose cycle is over leave"
    assert sorted(p.name for p in env["report"].iterdir()) == ["2026-08.json", "2026-09.json", "latest.json"]
    assert capsys.readouterr().out.splitlines()[0] == "style_analysis: the line."


def test_a_held_report_is_made_by_the_first_weekly_sync_after_the_pause(env, held):
    _october_captures()
    held["pause"]("paused")
    held["run"]()
    assert held["sync"]() == 0 and held["dispatch"] == [] and held["purge"] == 1, "still paused: it waits"
    held["pause"]("running")
    assert held["sync"]() == 0
    assert held["dispatch"] == ["2026-10.json"] and held["local"] == [1]
    assert _saved(env, "2026-10.json")["draft_edits"]["pairs"] == 2, "the pairs of the pause are in it"
    assert held["sync"]() == 0 and len(held["dispatch"]) == 1, "made once"
    assert len(held["synced"]) == 3


def test_a_sync_the_assistant_asks_for_makes_no_held_report(env, held, monkeypatch):
    import style_profiles as sp
    held["pause"]("paused")
    held["run"]()
    held["pause"]("running")
    held["mediated"] = True
    assert held["sync"]() == 0 and held["dispatch"] == []
    held["mediated"] = False
    monkeypatch.setattr(sp, "_owner", lambda: False)
    assert held["sync"]() == 0 and held["dispatch"] == []


def test_a_held_report_that_fails_ends_the_sync_with_1_and_stays_owed(env, held, monkeypatch, capsys):
    def no_mail(days):
        raise OSError("no answer")
    held["pause"]("paused")
    held["run"]()
    held["pause"]("running")
    with monkeypatch.context() as m:
        m.setattr(sa, "fetch", no_mail)
        assert held["sync"]() == 1 and held["dispatch"] == []
    assert "the held style report was not made" in capsys.readouterr().err
    assert held["sync"]() == 0 and held["dispatch"] == ["2026-10.json"]


def test_a_run_with_no_pause_is_as_ever_and_a_sync_after_it_makes_none(env, held):
    held["pause"]("running")
    assert held["run"]() == 0 and held["dispatch"] == ["2026-10.json"]
    held["sync"]()
    assert len(held["dispatch"]) == 1
