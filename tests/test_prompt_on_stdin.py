#!/usr/bin/env python3
"""A hosted Claude call passes its prompt on standard input. An argument
shows in the process list (/proc/<pid>/cmdline) to every local user on a
machine whose /proc has no hidepid, so no call site puts prompt text in an
argument list."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

SECRET = "PROMPT-TEXT-0451 a mail-derived sentence"


class _Done:
    returncode = 0
    stdout = '{"result": "ok", "total_cost_usd": 0.0}'
    stderr = ""


@pytest.fixture()
def seen(monkeypatch):
    monkeypatch.setenv("EA_CLAUDE_PROBE", "off")
    calls = []

    def fake_run(cmd, *a, **kw):
        calls.append((list(cmd), kw))
        return _Done()

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _assert_on_stdin(calls):
    assert calls, "no subprocess call was made"
    cmd, kw = calls[-1]
    assert kw.get("input") == SECRET
    assert not any(SECRET in part for part in cmd)
    assert "-p" in cmd


@pytest.mark.parametrize("tools", ["", "Read"])
def test_mail_privacy_run_claude_sends_the_prompt_on_stdin(seen, tools):
    import mail_privacy
    got = mail_privacy._run_claude(SECRET, "haiku", tools)
    assert got["rc"] == 0 and got["text"] == "ok"
    _assert_on_stdin(seen)


def test_the_taggers_claude_call_sends_the_prompt_on_stdin(seen, monkeypatch):
    import hosted_text
    import mail_tagger
    monkeypatch.setattr(mail_tagger, "_remote_mode", lambda: False)
    monkeypatch.setattr(hosted_text, "model_for", lambda task: "claude")
    monkeypatch.setattr(hosted_text, "is_base", lambda model: True)
    import item_work
    monkeypatch.setattr(item_work, "hosted_call", lambda *a, **k: None)
    mail_tagger.ask_model(SECRET, "haiku")
    _assert_on_stdin(seen)


def test_no_call_site_puts_a_prompt_in_an_argument_list():
    """`"-p", prompt` in a list is the old form: -p alone, the prompt as
    `input=`."""
    bad = []
    for path in sorted((ROOT / "preprocessor").glob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"""["']-p["'],\s*[A-Za-z_][A-Za-z_0-9.]*\s*[,\]]""", line):
                bad.append(f"{path.name}:{n}: {line.strip()}")
    assert not bad, bad
