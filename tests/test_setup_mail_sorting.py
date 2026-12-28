"""Setup's question about mail sorting (mail_tagger.enabled): yes is the
default, an install at work keeps what it has, and a mailbox that takes no
label is not asked."""
import builtins
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "install"))
import setup_questions as Q  # noqa: E402
import user_init  # noqa: E402


@pytest.fixture
def run(tmp_path, monkeypatch):
    """run(cfg, answers) runs `user_init.py --answers <file> --phase sorting`
    in an EA directory whose ea-config.json is `cfg`, and returns the
    mail_tagger block it leaves. Nothing may wait for a person."""
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("EA_MODELS_FILE", str(tmp_path / "models"))
    monkeypatch.setenv("EA_HARNESS_FILE", str(tmp_path / "harness"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(builtins, "input", lambda p="": pytest.fail(f"input() called: {p!r}"))
    cfg_file = ea / "config" / "ea-config.json"

    def go(cfg=None, answers=None, phase="sorting"):
        if cfg is not None:
            cfg_file.write_text(json.dumps(cfg))
        (tmp_path / "answers.json").write_text(json.dumps(answers or {}))
        monkeypatch.setattr(sys, "argv", ["user_init.py", "--ea-dir", str(ea), "--answers",
                                          str(tmp_path / "answers.json"), "--phase", phase])
        user_init.main()
        return json.loads(cfg_file.read_text()).get("mail_tagger")
    go.ea = ea
    return go


GMAIL = {"backend": "gmail", "account": "pat@example.org"}
CRON_STEP = "./scripts/install/setup.sh --install-cron"


def _sign_in(ea, *scopes):
    """A made-up Gmail sign-in with these permissions."""
    (ea / "auth").mkdir(exist_ok=True)
    (ea / "auth" / "google_token_pat_at_example_org_gmail.json").write_text(json.dumps(
        {"scopes": ["https://www.googleapis.com/auth/" + s for s in scopes]}))


def test_a_new_install_sorts_mail_unless_the_answer_is_no(run):
    new = {"profile": "assistant"}
    assert run(new) == {"enabled": True}, "an answers file without the key takes the default"
    assert run(new, {"mail-sorting": True}) == {"enabled": True}
    assert run(new, {"mail-sorting": False}) == {"enabled": False}
    assert run() == {"enabled": False}, "a second run offers the answer already given"


def test_the_other_keys_stay(run):
    assert run({"profile": "assistant", "mail_tagger": {"model": "haiku"}, "mail": {"backend": "graph"}},
               {"mail-sorting": True}) == {"model": "haiku", "enabled": True}
    kept = json.loads((run.ea / "config" / "ea-config.json").read_text())
    assert kept["profile"] == "assistant" and kept["mail"] == {"backend": "graph"}


@pytest.mark.parametrize("made", ["briefing-latest.json", "obligations-ledger.db"])
def test_an_install_at_work_keeps_what_it_has(run, made):
    """Setup run again on an install that has worked: nothing recorded stays
    off unless the person says yes, and yes stays yes. The list that setup
    itself writes is no sign of work."""
    (run.ea / "state" / "obligations-ledger.json").write_text("[]")
    assert run({"profile": "assistant"}) == {"enabled": True}
    (run.ea / "state" / made).write_text("{}")
    assert run({"profile": "assistant"}) == {"enabled": False}


def test_a_new_answer_names_the_step_that_changes_the_schedule(run, capsys):
    """For a yes and for a no, where the schedule may be written already. A
    first setup writes it itself, and a no that changes nothing needs none."""
    def said(*a):
        run(*a)
        return capsys.readouterr().out
    new = {"profile": "assistant"}
    assert CRON_STEP not in said(new) and CRON_STEP not in said(new, {"mail-sorting": False})
    assert "To start it now: " + CRON_STEP in said(None, {"mail-sorting": True})
    assert "It has stopped. To take it off the schedule too: " + CRON_STEP in said(None, {"mail-sorting": False})
    assert CRON_STEP not in said(None, {"mail-sorting": False})
    (run.ea / "state" / "briefing-latest.json").write_text("{}")
    assert CRON_STEP not in said(new)
    assert "To start it now: " + CRON_STEP in said(new, {"mail-sorting": True})


@pytest.mark.parametrize("cfg, asked", [
    ({}, True),
    ({"mail": {"backend": "graph"}}, True),
    ({"mail": {"backend": "gmail", "account": "pat@example.org", "labels": True}}, True),
    ({"mail": {"backend": "gmail", "account": "pat@example.org", "labels": False}}, False),
    ({"mail": {"backend": "gmail", "account": "pat@example.org"}}, False),
    ({"mail": {"backend": "macos", "account": ""}}, False),
    ({"profile": "reviewer"}, True),
    ({"profile": "reviewer", "drafting": False}, False),
])
def test_only_a_mailbox_that_takes_labels_is_asked(run, cfg, asked):
    cfg = {"profile": "assistant", **cfg}
    assert run(cfg, {"mail-sorting": True}) == ({"enabled": True} if asked else None)
    ctx = user_init.context(load=False, tz="America/Denver")
    assert ctx["sorting_ask"] is asked
    assert ("sorting" in [p["id"] for p in Q.describe(ctx)]) is asked, "the setup page shows the same"


def test_the_accounts_answers_decide_in_the_same_run(run, monkeypatch):
    """A terminal run reads the install's facts once, before the accounts
    are picked; the sorting question follows what the accounts wrote."""
    run({"profile": "assistant"})
    monkeypatch.setattr(user_init, "ANSWERS", {})
    ctx = user_init.context(load=False, tz="America/Denver")
    assert ctx["sorting_ask"] is True
    user_init.save_config("ea-config.json", {"profile": "assistant", "mail": {"backend": "gmail"}})
    user_init.phase_sorting(ctx)
    assert ctx["sorting_ask"] is False
    assert "mail_tagger" not in user_init.load_existing("ea-config.json")


def test_a_permission_that_came_later_opens_the_question(run, capsys):
    """Label changes can be allowed after setup, by the sign-in alone."""
    for labels in ({}, {"labels": False}):
        cfg = {"profile": "assistant", "mail": {**GMAIL, **labels}}
        _sign_in(run.ea, "gmail.readonly")
        assert run(cfg, {"mail-sorting": True}) is None
        out = capsys.readouterr().out
        assert "does not allow label changes" in out and f"--email {GMAIL['account']} --labels" in out
        _sign_in(run.ea, "gmail.readonly", "gmail.modify")
        assert run(cfg, {"mail-sorting": True}) == {"enabled": True}
    (run.ea / "auth" / "google_token_pat_at_example_org_gmail.json").write_text("{not json")
    assert run(cfg, {"mail-sorting": True}) is None


def test_the_accounts_step_run_again_keeps_the_label_answer(run):
    """An account that has signed in is not asked about labels again."""
    def labels(account, *asked):
        user_init.write_gmail_choice(account, *asked)
        return json.loads((run.ea / "config" / "ea-config.json").read_text())["mail"].get("labels")
    run({"profile": "assistant"})
    assert labels(GMAIL["account"], True) is True
    assert labels(GMAIL["account"].upper()) is True
    assert labels(GMAIL["account"], False) is False and labels(GMAIL["account"]) is False
    assert labels("sam@example.org") is None, "another account has no answer yet"


@pytest.mark.parametrize("cfg, why", [
    ({"mail": GMAIL}, "does not allow label changes"),
    ({"mail": {"backend": "macos", "account": ""}}, "needs Outlook or Gmail"),
    ({"profile": "reviewer", "drafting": False}, "puts no labels"),
])
def test_where_it_cannot_work_one_line_says_so_and_on_can_be_turned_off(run, capsys, cfg, why):
    cfg = {"profile": "assistant", **cfg}
    assert run(cfg, {"mail-sorting": True}) is None
    assert [why in ln for ln in capsys.readouterr().out.splitlines() if "Mail sorting: " in ln] == [True]
    on = {**cfg, "mail_tagger": {"enabled": True}}
    assert run(on) == {"enabled": True}
    assert run(on, {"mail-sorting": False}) == {"enabled": False}


@pytest.mark.parametrize("picked, worker, asked", [
    ("claude", "claude", False), ("claude codex", "claude", False), ("", "", False),
    ("claude codex", "codex", True), ("codex", "codex", True)])
def test_on_a_mac_claude_is_not_offered_the_sorting(run, tmp_path, monkeypatch, capsys, picked, worker, asked):
    """Claude Code keeps the sign-in in the keychain, which a scheduled job
    cannot open, so a yes would sort nothing."""
    import mail_tagger
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    (tmp_path / "models").write_text(picked)
    (tmp_path / "harness").write_text(worker)
    assert run({"profile": "assistant"}) == ({"enabled": True} if asked else None)
    assert ("Claude cannot do it" in capsys.readouterr().out) is not asked
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: True)
    assert run({"profile": "assistant"}) == {"enabled": True}, "a model of their own sorts"


@pytest.mark.parametrize("sorts", ["claude", "codex"])
def test_on_a_mac_the_routing_table_says_who_sorts_once_a_model_is_set_up(run, tmp_path, monkeypatch, sorts):
    import mail_tagger
    import model_routing
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    (tmp_path / "models").write_text("claude codex")
    (tmp_path / "harness").write_text("claude" if sorts == "codex" else "codex")
    monkeypatch.setattr(model_routing, "set_up_marks", lambda: {"claude": True, "codex": True})
    monkeypatch.setattr(model_routing, "hosted_model", lambda task: sorts)
    assert run({"profile": "assistant"}) == ({"enabled": True} if sorts == "codex" else None)


@pytest.mark.parametrize("flags", [[], ["--all"]])
def test_the_whole_terminal_setup_asks_it_directly_after_the_accounts(run, monkeypatch, flags):
    went = []
    for name in [n for n in vars(user_init) if n.startswith("phase_")]:
        monkeypatch.setattr(user_init, name, lambda *a, _n=name, **k: went.append(_n))
    monkeypatch.setattr(user_init, "write_later_defaults", lambda ctx: [])
    monkeypatch.setattr(user_init, "prompt_yn", lambda *a, **k: False)
    monkeypatch.setattr(user_init, "ANSWERS", None)
    monkeypatch.setattr(sys, "argv", ["user_init.py", "--ea-dir", str(run.ea), *flags])
    user_init.main()
    assert went.count("phase_sorting") == 1
    assert went[went.index("phase_auth") + 1] == "phase_sorting"
