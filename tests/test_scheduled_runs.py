"""The record of scheduled runs (preprocessor/scheduled_runs.py) and its
place on the status light (status_light.src_scheduled): a mode that dies
three times in a row shows in plain words with its last error line, one
clean run clears it, and run-agent.sh records every run of a mode on its
way out. Made-up data only."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import scheduled_runs as R  # noqa: E402
import status_light as L  # noqa: E402
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)
from plain_words import JARGON  # noqa: E402

NOW = 1_800_000_000.0
TRACEBACK = """[08:30:01] Running preprocessor: priority-check
Traceback (most recent call last):
  File "/opt/example/preprocess.py", line 12, in <module>
    json.dump(out, f)
TypeError: Object of type Match is not JSON serializable
[08:30:02] WARNING: Preprocessor failed.
[08:30:02] FATAL: Preprocessor failed and no stale briefing available. Aborting.
"""


@pytest.fixture
def private(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    return d


def _ctx(private, tmp_path):
    return L.Ctx(now=NOW, private=private, logs=tmp_path / "logs", sentinel_dir=tmp_path / "sentinel",
                 boundary_file=tmp_path / "audit" / "state.json", ea=tmp_path / "ea",
                 live=tmp_path / "live")


def test_the_error_line_is_the_exception_not_the_wrappers_own_lines():
    assert R.error_line(TRACEBACK) == "TypeError: Object of type Match is not JSON serializable"
    assert R.error_line("[01:00:00] Running preprocessor: x\nGraph HTTP 503 from /me/messages\n"
                        "[01:00:01] FATAL: Preprocessor failed and no stale briefing available.") \
        == "Graph HTTP 503 from /me/messages"
    assert R.error_line("") == ""


def test_three_failures_in_a_row_light_the_light_and_one_clean_run_clears_it(private, tmp_path):
    """A mode that died 201 times reached no one: no alert covered it.
    Three failed runs in a row now show on the status light with the
    run's last error line; the next clean run clears it."""
    log = tmp_path / "priority-check-20261130-083001.log"
    log.write_text(TRACEBACK)
    ctx = _ctx(private, tmp_path)
    for i in range(2):
        R.record("priority-check", 1, log=str(log), now=NOW - 1800 * (3 - i))
        assert L.src_scheduled(ctx) == []
    e = R.record("priority-check", 1, log=str(log), now=NOW - 600)
    assert e["fails"] == 3 and e["since"] == NOW - 5400
    (c,) = L.src_scheduled(ctx)
    assert c.id == "scheduled:priority-check" and c.level == "problem"
    assert c.line == "Tacitus's check for urgent mail failed 3 times in a row, so it does not do its work."
    assert "TypeError: Object of type Match is not JSON serializable" in c.detail
    assert c.since == NOW - 5400
    for words in (c.title, c.line, c.todo):
        assert not JARGON.search(words) and "\u2014" not in words, words
    R.record("priority-check", 0, now=NOW)
    assert L.src_scheduled(ctx) == []
    assert R.load()["priority-check"]["fails"] == 0


def test_a_service_that_does_not_answer_is_a_warning(private, tmp_path):
    for _ in range(3):
        R.record("intake-check", 1, error="graph_client: HTTP 503 Service Unavailable")
    (c,) = L.src_scheduled(_ctx(private, tmp_path))
    assert c.level == "warn" and c.todo.startswith("Nothing to do.")


def test_the_record_masks_what_the_error_line_carries(private):
    R.record("scheduling-check", 1, error="ValueError: no reply from pat.example@example.org")
    assert "example.org" not in json.dumps(R.load())


def test_a_job_name_that_is_not_a_name_is_refused(private):
    with pytest.raises(ValueError):
        R.record("../escape", 1)
    assert R.main(["record", "--job", "Bad Name", "--rc", "1"]) == 1


def _on_exit() -> str:
    """run-agent.sh's exit handler, as the script has it."""
    text = (REPO / "run-agent.sh").read_text()
    m = re.search(r"^on_exit\(\) \{\n.*?^\}\ntrap on_exit EXIT\n", text, re.S | re.M)
    assert m, "run-agent.sh records no run on its way out"
    return m.group(0)


def test_run_agent_records_each_run_of_a_mode_on_its_way_out(private, tmp_path):
    log = tmp_path / "intake-check.log"

    def run(body: str) -> int:
        script = ("set -euo pipefail\n"
                  f"PYTHON3={sys.executable!s}\nSCRIPT_DIR={REPO!s}\nAGENT=intake-check\n"
                  f"RUN_MARK={tmp_path / 'mark'!s}\nLOG_FILE={log!s}\n"
                  + _on_exit() + body + "\n")
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={"EA_PRIVATE_DIR": str(private),
                                   "PATH": host_tools.stub_path(base="/usr/bin:/bin")},
                              timeout=60).returncode

    for _ in range(3):
        log.write_text("ValueError: made-up failure\n")
        assert run("false") == 1                 # the run's own exit is kept
    entry = R.load()["intake-check"]
    assert entry["fails"] == 3 and entry["error"] == "ValueError: made-up failure"
    assert run("exit 0") == 0
    assert R.load()["intake-check"]["fails"] == 0
    # a run that posted a status line in place of its work exits 0 and is
    # recorded as failed, with that line
    assert run('RUN_FAILED_WHY="Claude was unavailable (made-up limit)"; exit 0') == 0
    entry = R.load()["intake-check"]
    assert entry["fails"] == 1 and entry["error"] == "Claude was unavailable (made-up limit)"
    assert run("exit 0") == 0 and R.load()["intake-check"]["fails"] == 0
