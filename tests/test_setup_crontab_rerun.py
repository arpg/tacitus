"""scripts/install/setup.sh run again over an install: each line it owns
is there once, and what the install has kept stays.

Each test runs the real setup.sh on the scratch checkout of
tests/setup_crontab_fakes.py.
"""
from __future__ import annotations

import json
import shutil

from setup_crontab_fakes import _jobs, _live_tree, _run_setup, EARLIER


def test_a_rerun_keeps_the_seen_sets(tmp_path):
    """Step 6 wrote `{}` over state/seen-messages.json and
    seen-conversations.json on every run, so the re-run an upgrade asks
    for made the next intake read every recent message as new
    (2026-11-09). The files start empty once, each in the shape its reader
    takes (a list of ids, a map of conversations); a re-run keeps them."""
    live = _live_tree(tmp_path)
    _, home, _ = _run_setup(tmp_path, live)
    state = home / ".ea" / "state"
    assert json.loads((state / "seen-messages.json").read_text()) == []
    assert json.loads((state / "seen-conversations.json").read_text()) == {}
    (state / "seen-messages.json").write_text('["m1"]')
    (state / "seen-conversations.json").write_text('{"c1": 1}')
    _run_setup(tmp_path, live)
    assert json.loads((state / "seen-messages.json").read_text()) == ["m1"]
    assert json.loads((state / "seen-conversations.json").read_text()) == {"c1": 1}


def test_a_rerun_replaces_the_maintenance_lines_instead_of_doubling_them(tmp_path):
    """The kept-entries filter strips every line scripts/install/setup.sh emits, the
    python3 maintenance lines included, so a second run (a profile change,
    or pointing the jobs at the deployed tree) leaves one copy of each."""
    live = _live_tree(tmp_path)
    _run_setup(tmp_path, live, profile="reviewer")
    first = (tmp_path / "crontab").read_text()
    _run_setup(tmp_path, live, profile="assistant")
    second = (tmp_path / "crontab").read_text()
    jobs = _jobs(second)
    assert len(jobs) == len(set(jobs)), "a line is doubled"
    assert sum("ledger_sync.py check" in j for j in jobs) == 1
    assert sum("quiet_hours.py flush" in j for j in jobs) == 1
    assert sum("calendar_reconciler.py" in j for j in jobs) == 1
    assert len(jobs) > len(_jobs(first)), "assistant adds the chat lines"
    assert "profile: assistant" in second and "profile: reviewer" not in second


ADMISSIONS = "12 8 * * 1 /opt/ea-system/run-agent.sh admissions-digest >> /x/a.log 2>&1"


def test_two_reruns_leave_the_crontab_as_one_run_does(tmp_path):
    """The block is fenced: a re-run replaces it whole, so comment lines
    do not double, and a line added by hand, the admissions digest among
    them, stays where it is."""
    live = _live_tree(tmp_path)
    for profile in ("reviewer", "assistant"):
        shutil.rmtree(tmp_path / "home", ignore_errors=True)
        (tmp_path / "crontab").write_text(EARLIER + ADMISSIONS + "\n")
        _run_setup(tmp_path, live, profile=profile)
        once = (tmp_path / "crontab").read_text()
        assert once.count("# >>> EA System setup.sh") == once.count("# <<< EA System setup.sh") == 1
        # an unfenced older block and a hand-added line: the strip keeps the digest
        assert ADMISSIONS in once.splitlines() and once.count("# Ledger sync") == 1
        mine = "5 5 * * * /opt/x/run-agent.sh mine >> /x/m.log 2>&1\n"
        hand = once.replace("# >>> EA System", mine + "# >>> EA System")
        (tmp_path / "crontab").write_text(hand)
        _run_setup(tmp_path, live, profile=profile)
        _run_setup(tmp_path, live, profile=profile)
        again = (tmp_path / "crontab").read_text()
        assert again == hand, profile
        assert ADMISSIONS in again.splitlines()
        assert "5 5 * * * /opt/x/run-agent.sh mine >> /x/m.log 2>&1" in again.splitlines()


def test_a_rerun_replaces_a_closure_labels_line_added_by_hand(tmp_path):
    """The nightly closure labels were a line the owner added by hand; a
    run that installs setup.sh's lines replaces it with its own, so the
    crontab keeps one."""
    live = _live_tree(tmp_path)
    (tmp_path / "crontab").write_text(
        EARLIER + "45 1 * * * python3 /opt/ea-system/preprocessor/closure_labels.py collect "
                  "--report >> /home/owner/.ea-private/logs/closure-labels.log 2>&1\n")
    _run_setup(tmp_path, live, profile="reviewer")
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert [j for j in jobs if "closure_labels.py" in j] == [
        f"45 1 * * *         python3 {live}/preprocessor/closure_labels.py collect --report "
        f">> {tmp_path / 'home' / '.ea-private' / 'logs'}/closure-labels.log 2>&1"]
