"""A pause stops the model part of every scheduled job.

A job the installer schedules is one of three: a run of run-agent.sh, which
reads the pause itself; a script that asks a model and reads the pause
(ea_config.scheduled_pause, or pause_exit on top of it); or a script that asks
no model. This file says which each one is, so a new job has to be put in a
list before it ships. The tests of each script hold what it does in a pause."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import ea_config  # noqa: E402

# Scripts that ask a model and read the pause.
READS_THE_PAUSE = {
    "preprocessor/closure_scrubber.py",     # whose move a thread is; its other signals go on
    "preprocessor/ghost_week.py",           # the judge
    "preprocessor/ledger_reconcile.py",     # the nightly list check and the row housekeeping
    "preprocessor/mail_privacy.py",         # the local model reads new mail
    "preprocessor/mail_tagger.py",          # new mail waits for its tags; the rest goes on
    "preprocessor/remote_digests.py",
    "preprocessor/style_analysis.py",       # the report waits; the removal of old texts goes on
}
# Scripts that ask no model, so they go on in a pause.
NO_MODEL = {
    "preprocessor/admissions_filter.py",
    "preprocessor/calendar_reconciler.py",
    "preprocessor/closure_labels.py",
    "preprocessor/ledger_sync.py",
    "preprocessor/mail_gate.py",
    "preprocessor/quiet_hours.py",
    "preprocessor/scheduled_sends.py",
    "preprocessor/sentinel.py",
    "preprocessor/style_profiles.py",       # a held style report starts through style_analysis
    "scripts/outbound-review.py",
    "scripts/persistence-digest.py",
    "scripts/preferences-digest.py",
    "scripts/webchat-backup.sh",
}
READS = re.compile(r"\bea_config\.(?:scheduled_pause|pause_exit)\(")
ASKS = re.compile(r"\bhosted_text\b|\b_?run_claude\(|\bwhose_move\b|\b(?:remote_llm|_rl|rl)\.chat|"
                  r"^\s*(?:import|from) (?:claude_runner|codex_runner)\b", re.M)


def _plan():
    spec = importlib.util.spec_from_file_location(
        "ea_install_plan_pause", ROOT / "scripts" / "install" / "install_plan.py")
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return plan


def _scheduled() -> dict[str, str]:
    """{script: command} of the installer's jobs, and of the jobs an install
    with its own model adds (the table in docs/llm-lanes.md)."""
    plan, out = _plan(), {}
    for job in (*plan.REPORTS, *plan.JOBS):
        found = re.search(r"\{code\}/(\S+)", job.command)
        assert found, f"no script in the command: {job.command}"
        out[found.group(1)] = job.command
    table = (ROOT / "docs" / "llm-lanes.md").read_text(encoding="utf-8").split("| Cron (crontab.master)", 1)[1]
    rows = re.findall(r"^\| `(\w+\.py)([^`]*)`", table.split("\n\n", 1)[0], re.M)
    assert len(rows) >= 5, "the table in docs/llm-lanes.md moved"
    for name, verb in rows:
        out.setdefault(f"preprocessor/{name}", name + verb)
    return out


def test_each_scheduled_job_reads_the_pause_or_asks_no_model():
    for script, command in sorted(_scheduled().items()):
        text = (ROOT / script).read_text(encoding="utf-8")
        if script == "run-agent.sh":
            assert "ea_config.py\" pause" in text
        elif script in READS_THE_PAUSE:
            assert READS.search(text), f"{script} asks a model and does not read the pause"
        else:
            assert script in NO_MODEL, (
                f"the scheduled job `{command}` is in no list here. If it asks a model, hosted or local, make "
                "it read ea_config.scheduled_pause (or pause_exit) first and add it to READS_THE_PAUSE; else "
                "add it to NO_MODEL.")
            assert not ASKS.search(text), f"{script} asks a model: it must read the pause"


def test_the_lists_name_scheduled_scripts_only():
    assert READS_THE_PAUSE | NO_MODEL == set(_scheduled()) - {"run-agent.sh"}
    for script in READS_THE_PAUSE - {"preprocessor/remote_digests.py"}:
        assert ASKS.search((ROOT / script).read_text(encoding="utf-8")), f"{script}: the pattern finds no model call"


@pytest.mark.parametrize("state, code", [("running", None), ("paused", 0), ("owner-paused", 0), ("unreadable", 1)])
def test_a_run_ends_with_one_line_in_a_pause(monkeypatch, capsys, state, code):
    monkeypatch.setattr(ea_config, "scheduled_pause", lambda: (state, "" if state == "running" else "the line."))
    assert ea_config.pause_exit("a job") == code
    assert capsys.readouterr().out == ("" if state == "running" else "a job: the line.\n")
