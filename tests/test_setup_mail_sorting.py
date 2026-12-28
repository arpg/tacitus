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


def _briefed(ea):
    (ea / "state" / "briefing-latest.json").write_text("{}")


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


def test_an_install_at_work_keeps_what_it_has(run, capsys):
    """Setup run again on an install that has made a briefing: nothing
    recorded stays off unless the person says yes, and yes stays yes."""
    _briefed(run.ea)
    assert run({"profile": "assistant"}) == {"enabled": False}
    assert "--install-cron" not in capsys.readouterr().out
    assert run({"profile": "assistant"}, {"mail-sorting": True}) == {"enabled": True}
    assert "./scripts/install/setup.sh --install-cron" in capsys.readouterr().out
    assert run() == {"enabled": True}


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
