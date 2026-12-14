"""Draft-vs-sent pairs of mail kept from hosted models (style_analysis.py).

The monthly style job pairs each draft Tacitus wrote with the email the
owner sent instead, saves the most edited pairs' before and after text in
the resident's report folder and hands the report to the resident's
hosted session. A pair whose mail is kept below full never reaches that
report or that session: the local model may read it owner-side, and the
owner's pass takes kept text out of the reports saved before.

Made-up people, domains and words only; nothing reaches the network or the
real private directory."""
import argparse
import io
import json
import sys
import types
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import draft_capture as dc  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402
import resident_io  # noqa: E402
import style_analysis as sa  # noqa: E402

ME = "owner@example.edu"
KEPT = "lee.kept@kept.example.org"          # its domain goes on the keep list
OPEN = "sam.open@partner.example.net"
OTHER = "pat.other@partner.example.net"

DRAFT_OPEN = ("Hi Sam,\n\nThe survey dates are set for the week of the ninth, and the crew "
              "will bring the long tripod. Let me know if the gate code changed.\n\nBest, Kit")
SENT_OPEN = ("Hi Sam,\n\nThe survey dates are set for the week of the ninth. Has the gate "
             "code changed since spring? The crew brings the tripod.\n\nCheers, Kit")
DRAFT_KEPT = ("Hi Lee,\n\nThe ventilation fan in the lower gallery is due for its check, so "
              "the crew will come on Tuesday with the meter and the spare belt.\n\nBest, Kit")
SENT_KEPT = ("Hi Lee,\n\nThe north shaft stays closed until the inspector signs off. The crew "
             "comes Tuesday with the meter and checks the ventilation fan then.\n\nThanks, Lee")
# Words only the kept pair carries: its sent text, its draft, its subject,
# and the closing line that names the kept contact.
SECRET = ("north shaft", "inspector", "ventilation fan", "lower gallery", "Shaft access", "Thanks, Lee")


def _cfg(priv, *, domains=(), **over):
    """The owner's remote-llm.json. The keep list applies only where the
    file names an endpoint and a model; the key is a separate secret, so
    a model is not set up until it is there too (the `api_key` fixture)."""
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "sealed",
           "keep_from_frontier": {"domains": list(domains), "addresses": [], "admissions": True}}
    cfg.update(over)
    owner_trust.write_owner_file(priv / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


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
    # the captures are dated; the purge would follow today's date
    monkeypatch.setattr(dc, "purge", lambda *a, **k: 0)
    _cfg(priv, domains=["kept.example.org"])
    return {"priv": priv, "ea": ea, "report": report, "mp": monkeypatch, "tmp": tmp_path}


def _as_resident(env):
    env["mp"].setattr(rl, "_owner", lambda: False)


def _capture(draft_id, to, conv, subject, captured_at, body):
    dc.STORE.mkdir(parents=True, exist_ok=True)
    (dc.STORE / f"{dc._key(draft_id)}.json").write_text(json.dumps({
        "draft_id": draft_id, "conversation_id": conv, "subject": subject, "to": to,
        "verb": "create-reply", "first_captured_at": captured_at, "captured_at": captured_at,
        "revisions": 1, "body": body}), encoding="utf-8")


def _sent(mid, to, conv, subject, sent_at, body, cc=()):
    return {"id": mid, "conversationId": conv, "sentDateTime": sent_at, "subject": subject,
            "from": {"emailAddress": {"address": ME, "name": "Kit Owner"}},
            "toRecipients": [{"emailAddress": {"address": a, "name": a.split("@")[0]}} for a in to],
            "ccRecipients": [{"emailAddress": {"address": a}} for a in cc],
            "body": {"contentType": "text", "content": body}}


OPEN_MAIL = [_sent("s-open", [OPEN], "c-open", "RE: Survey dates", "2026-11-02T10:00:00Z", SENT_OPEN)]
KEPT_MAIL = [_sent("s-kept", [KEPT], "c-kept", "RE: Shaft access", "2026-11-03T10:00:00Z", SENT_KEPT)]


def _open_capture():
    _capture("D-open", [OPEN], "c-open", "RE: Survey dates", "2026-11-02T09:00:00Z", DRAFT_OPEN)


def _kept_capture():
    _capture("D-kept", [KEPT], "c-kept", "RE: Shaft access", "2026-11-03T09:00:00Z", DRAFT_KEPT)


def _run(env, mail, *, dispatch=False):
    corpus = env["tmp"] / "corpus.json"
    corpus.write_text(json.dumps(mail), encoding="utf-8")
    args = argparse.Namespace(corpus=str(corpus), days=90, own_domain="example.edu", dispatch=dispatch)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        assert sa.cmd_run(args) == 0, err.getvalue()
    return json.loads(out.getvalue()), json.loads(sa.LATEST.read_text(encoding="utf-8"))


# ── pinned first: a pair nobody keeps is reported as before ───────────

OPEN_PAIR = {
    "subject": "RE: Survey dates", "to": [OPEN], "sent_at": "2026-11-02T10:00:00Z", "revisions": 1,
    "draft_words": 31, "sent_words": 27, "length_change_pct": -13, "overlap_pct": 65,
    "drafted": DRAFT_OPEN, "sent": SENT_OPEN,
}


@pytest.mark.parametrize("owner", [True, False])
def test_an_unkept_pair_reaches_the_report_as_before(env, owner):
    if not owner:
        _as_resident(env)
    _open_capture()
    result, report = _run(env, OPEN_MAIL)
    assert report["draft_edits"] == {"pairs": 1, "median_length_change_pct": -13, "untouched": 0,
                                     "most_edited": [OPEN_PAIR], "purged": 0}
    assert report["closings"] == {"Cheers, Kit": 1}
    assert result["draft_pairs"] == 1


# ── a kept pair ───────────────────────────────────────────────────────

def _bridge(env):
    """The resident pane and the chat post, faked: what each was handed."""
    seen = {"pane": [], "chat": []}
    env["mp"].setitem(sys.modules, "resident_bridge", types.SimpleNamespace(
        enabled=lambda: True, pane_alive=lambda: True, PANE_SCRIPT="/nonexistent",
        send=lambda text: seen["pane"].append(text) or True))
    env["mp"].setitem(sys.modules, "chat_alerts", types.SimpleNamespace(
        post_to_chat=lambda channel, text: seen["chat"].append(text)))
    return seen


def _tree_text(root: Path, *, skip=()) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in sorted(root.rglob("*"))
                     if p.is_file() and not any(s in p.parts for s in skip))


def _clean(text: str, secrets=SECRET) -> bool:
    return not any(s in text for s in secrets)


def test_a_kept_pair_reaches_no_hosted_prompt_and_no_resident_file(env):
    _open_capture()
    _kept_capture()
    seen = _bridge(env)
    result, report = _run(env, OPEN_MAIL + KEPT_MAIL, dispatch=True)
    assert result["delivery"] == "dispatched" and len(seen["pane"]) == 1
    prompt = seen["pane"][0]
    assert _clean(prompt), "the resident's hosted session is handed no kept text"
    assert "1 pair is left out" in prompt and "No model of your own read them" in prompt
    # the report the resident reads: the open pair as before, the kept one counted
    edits = report["draft_edits"]
    assert edits["most_edited"] == [OPEN_PAIR]
    assert edits["pairs"] == 2 and edits["kept"] == 1 and edits["kept_local"] == 0
    assert report["closings"] == {"Cheers, Kit": 1, "Thanks": 1}, "a kept message gives its closing word"
    assert result["kept_pairs"] == 1 and result["kept_read_locally"] == 0
    # no file in the resident's tree holds it; the draft store keeps the
    # assistant's own draft from when it was written, and nothing the owner sent
    assert _clean(_tree_text(env["ea"], skip=("draft-bodies",)))
    assert _clean(_tree_text(env["ea"]), ("north shaft", "inspector", "Thanks, Lee"))
    assert not (env["priv"] / sa.KEPT_NOTES).exists(), "no local model: the pairs are only counted"


def _rule(match, level):
    """The owner's privacy store holding one rule (with the built-ins)."""
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    prefs.add_rule(data, kind="instruction", scopes=["privacy"], text=f"Keep {match} at {level}.",
                   quote="x", source="chat", match=match, level=level, date_str="2026-11-01")
    pr.change(lambda d: d.update(rules=data["rules"]))
    pr.reset()


@pytest.mark.parametrize("case", ["copied", "drafted to", "a rule of the owner's"])
def test_a_pair_with_a_kept_contact_anywhere_on_it_is_held_back(env, case):
    if case == "a rule of the owner's":
        # no keep list at all: the owner's own rule on the recipient
        owner_trust.write_owner_file(env["priv"] / rl.CONFIG_FILE, b"{}", mode=0o600)
        _rule(f"person:{OTHER}", "local")
        _capture("D-r", [OTHER], "c-r", "RE: Shaft access", "2026-11-03T09:00:00Z", DRAFT_KEPT)
        mail = [_sent("s-r", [OTHER], "c-r", "RE: Shaft access", "2026-11-03T10:00:00Z", SENT_KEPT)]
    elif case == "copied":
        _capture("D-cc", [OTHER], "c-cc", "RE: Shaft access", "2026-11-03T09:00:00Z", DRAFT_KEPT)
        mail = [_sent("s-cc", [OTHER], "c-cc", "RE: Shaft access", "2026-11-03T10:00:00Z", SENT_KEPT,
                      cc=[KEPT])]
    else:
        # the draft named the kept contact; the owner sent it to someone else
        _capture("D-to", [KEPT, OTHER], "c-to", "RE: Shaft access", "2026-11-03T09:00:00Z", DRAFT_KEPT)
        mail = [_sent("s-to", [OTHER], "c-to", "RE: Shaft access", "2026-11-03T10:00:00Z", SENT_KEPT)]
    _run(env, mail)
    report = json.loads(sa.LATEST.read_text(encoding="utf-8"))
    assert report["draft_edits"]["kept"] == 1 and report["draft_edits"]["most_edited"] == []
    # the message itself went to nobody kept: its closing line stays as before
    secrets = SECRET[:-1] if case == "drafted to" else SECRET
    assert _clean(sa.LATEST.read_text(encoding="utf-8"), secrets)


def test_the_owners_own_model_reads_the_kept_pairs_owner_side(env, capsys):
    env["mp"].setattr(rl, "api_key", lambda: "k-test")
    asked = []

    def chat(messages, **kw):
        asked.append(messages)
        return {"content": json.dumps({"lessons": ["The user softens the opening line."]}),
                "contents": ["x"], "model": "m-1", "latency_ms": 5}
    env["mp"].setattr(rl, "chat", chat)
    _open_capture()
    _kept_capture()
    seen = _bridge(env)
    result, report = _run(env, OPEN_MAIL + KEPT_MAIL, dispatch=True)
    # the local model read the kept pair, and only that pair
    assert len(asked) == 1
    local = asked[0][1]["content"]
    assert "north shaft" in local and "ventilation fan" in local and "Survey dates" not in local
    # its notes stay owner-side
    notes = json.loads((env["priv"] / sa.KEPT_NOTES).read_text(encoding="utf-8"))
    assert notes["lessons"] == ["The user softens the opening line."] and notes["read"] == 1
    assert (env["priv"] / sa.KEPT_NOTES).stat().st_mode & 0o077 == 0
    assert report["draft_edits"]["kept_local"] == 1 and result["kept_read_locally"] == 1
    assert "Your own model read 1" in seen["pane"][0]
    for text in (seen["pane"][0], _tree_text(env["ea"], skip=("draft-bodies",))):
        assert _clean(text) and "softens the opening" not in text
    # `show` prints the notes for the owner; a resident process cannot open them
    capsys.readouterr()
    assert sa.cmd_show(None) == 0
    assert "The user softens the opening line." in capsys.readouterr().out
    _as_resident(env)
    assert sa.cmd_show(None) == 0
    assert "softens the opening" not in capsys.readouterr().out


def test_a_local_model_that_fails_leaves_the_kept_pairs_counted(env):
    env["mp"].setattr(rl, "api_key", lambda: "k-test")

    def chat(messages, **kw):
        raise rl.RemoteLLMError("server error")
    env["mp"].setattr(rl, "chat", chat)
    _kept_capture()
    result, report = _run(env, KEPT_MAIL)
    assert report["draft_edits"]["kept"] == 1 and report["draft_edits"]["kept_local"] == 0
    assert not (env["priv"] / sa.KEPT_NOTES).exists()
    assert _clean(sa.LATEST.read_text(encoding="utf-8"))


# ── text written before ───────────────────────────────────────────────

OLD_KEPT = {"subject": "RE: Shaft access", "to": [KEPT], "sent_at": "2026-09-03T10:00:00Z", "revisions": 1,
            "draft_words": 31, "sent_words": 27, "length_change_pct": -13, "overlap_pct": 40,
            "drafted": DRAFT_KEPT, "sent": SENT_KEPT}
OLD_OPEN = dict(OPEN_PAIR, sent_at="2026-09-02T10:00:00Z")
OLD_REPORT = {"window": {"from": "2026-06-03", "to": "2026-09-01"},
              "closings": {"Thanks, Lee": 3, "Best": 2, "Best, Kit": 1},
              "draft_edits": {"pairs": 2, "untouched": 0, "most_edited": [OLD_KEPT, OLD_OPEN]}}


def _old_reports(env):
    env["report"].mkdir(parents=True, exist_ok=True)
    for name in ("2026-09.json", "latest.json"):
        (env["report"] / name).write_text(json.dumps(OLD_REPORT, indent=2), encoding="utf-8")


def _saved(env, name):
    return json.loads((env["report"] / name).read_text(encoding="utf-8"))


def _figures(pair):
    """A saved pair once its cycle is over: the texts gone, the figures kept."""
    return {k: v for k, v in pair.items() if k not in sa.PAIR_TEXTS}


def test_the_owners_pass_takes_old_kept_text_out_of_the_saved_reports(env):
    _old_reports(env)
    keep = sa.keep_decision()
    assert sa.sweep(keep) == {"reports": 2, "pairs": 2, "closings": 4, "texts": 2, "work_record": 0,
                              "failed": 0}
    for name in ("2026-09.json", "latest.json"):
        data = _saved(env, name)
        assert data["draft_edits"]["most_edited"] == [_figures(OLD_OPEN)]
        assert data["draft_edits"]["kept"] == 1
        assert data["draft_edits"]["pairs"] == 2, "the numbers stay"
        # the closing lines no longer say whose mail they came from: cut
        # to their words, once
        assert data["closings"] == {"Best": 3, "Thanks": 3} and data[sa.CHECKED_KEY] is True
    assert _clean(_tree_text(env["report"]))
    assert sa.sweep(keep) == {"reports": 0, "pairs": 0, "closings": 0, "texts": 0, "work_record": 0,
                              "failed": 0}
    # a contact the keep list takes later comes out on the next pass
    _cfg(env["priv"], domains=["kept.example.org", "partner.example.net"])
    assert sa.sweep(sa.keep_decision())["pairs"] == 2
    assert _saved(env, "latest.json")["draft_edits"]["most_edited"] == []
    assert "survey dates" not in _tree_text(env["report"]).lower()


def test_the_pass_judges_an_old_pair_by_its_sent_message_when_the_run_has_it(env):
    """The saved pair names only its draft's recipient; the message the run
    fetched shows it was copied to a kept contact."""
    _old_reports(env)
    sent = _sent("s-old", [OPEN], "c-open", "RE: Survey dates", OLD_OPEN["sent_at"], SENT_OPEN, cc=[KEPT])
    result, report = _run(env, [sent] + OPEN_MAIL)
    assert result["swept"]["pairs"] == 4, "in both files, the kept pair and the one copied to them"
    assert _saved(env, "2026-09.json")["draft_edits"]["most_edited"] == []


def test_the_pass_runs_only_in_an_owner_process(env):
    _old_reports(env)
    _as_resident(env)
    result, _report = _run(env, OPEN_MAIL)
    assert "swept" not in result and "kept_pairs" not in result
    assert _saved(env, "2026-09.json") == OLD_REPORT, "the resident cannot read the keep list"


# ── the wording ───────────────────────────────────────────────────────

def test_the_strings_of_the_job_carry_no_em_dash():
    import style_profiles as sp
    report = {"window": {"from": "2026-08-01", "to": "2026-11-01"},
              "overall": {"messages": 3, "words": 90, "median_words": 30, "p90_words": 40,
                          "bare_sign_off_pct": 60, "hedges_per_1k": 1.0},
              "em_dashes": {"corpus_messages": 3, "true_em_dash": {"occurrences": 1, "messages": 1},
                            "double_hyphen": {"occurrences": 0, "messages": 0}},
              "segments": {}, "draft_edits": {"pairs": 2, "untouched": 0, "median_length_change_pct": -10,
                                              "most_edited": [OPEN_PAIR], "kept": 1, "kept_local": 0}}
    texts = [sa.render(report, []), sa.RESIDENT_PROMPT, sa.KEPT_PROMPT, sa.kept_line(2, 1), sa.kept_line(1, 0)]
    con = sp.sqlite3.connect(":memory:")
    con.row_factory = sp.sqlite3.Row
    con.execute("CREATE TABLE msgs (contact, sent_at, words, closing, questions, exclamations, hedges, "
                "contractions)")
    con.execute("INSERT INTO msgs VALUES ('a@example.org', '2026-11-01', 20, '', 0, 0, 0, 0)")
    texts.append(sp._reduce_msgs(con, "a@example.org")["sign_off"])
    assert texts[-1] == "bare: just the name, no closing word"
    assert all("\u2014" not in t for t in texts)
    assert "em-dash: 1 in 1/3 msgs" in texts[0] and "1 pair is left out" in texts[0]



# ── a mode with no chat gets the digest as a report file ──────────────

def test_a_reviewer_gets_the_digest_as_a_report_file_and_no_chat_post(env):
    import ea_config
    _open_capture()
    _kept_capture()
    seen = _bridge(env)
    cfg = env["ea"] / "config" / "ea-config.json"
    cfg.write_text(json.dumps({"profile": "reviewer", "profile_version": 2}), encoding="utf-8")
    env["mp"].setattr(ea_config, "CONFIG_FILE", cfg)
    target = env["ea"] / "state" / "reports" / "style-analysis-latest.md"
    env["mp"].setattr(sa, "REPORT_FILE", target)
    pushed = []
    env["mp"].setitem(sys.modules, "push_notify", types.SimpleNamespace(
        push=lambda agent, text: pushed.append((agent, text))))
    result, _report = _run(env, OPEN_MAIL + KEPT_MAIL, dispatch=True)
    assert result["delivery"] == "report-file"
    assert seen == {"pane": [], "chat": []}
    text = target.read_text(encoding="utf-8")
    assert "1 pair is left out" in text and _clean(text)
    assert pushed and pushed[0][0] == "style-analysis"


def test_a_chat_mode_keeps_the_resident_then_chat_order(env):
    _open_capture()
    seen = _bridge(env)
    result, _report = _run(env, OPEN_MAIL, dispatch=True)
    assert result["delivery"] == "dispatched" and len(seen["pane"]) == 1
