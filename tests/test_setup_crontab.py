"""scripts/install/setup.sh installs a crontab that keeps the owner's jobs off ea-bot space.

The cron jobs are owner processes (docs/security-model.md, "Owner trust rules").
The crontab scripts/install/setup.sh writes sends their output to the owner-private log
directory (~/.ea-private/logs, mode 700), runs them from the deployed tree
(/opt/ea-system, EA_LIVE_DIR here) when it holds the job scripts and from
the checkout otherwise, and takes a plugin manifest's fields (ea-bot space)
into a cron line only when each has its plain shape.

The schedule and its twins (the docs, the Docker crontab) are in
tests/test_setup_crontab_schedule.py, a second run over an install in
tests/test_setup_crontab_rerun.py, and what setup.sh does beside the
crontab in tests/test_setup_run.py. The scratch checkout and its stubs
are in tests/setup_crontab_fakes.py.

Each test runs the real scripts/install/setup.sh from a scratch copy of the checkout with
stub crontab, systemctl and python3 -m pip and a scratch HOME, on a PATH
of the test's own tools and the wall's guard (tests/host_tools.toolbox):
no host directory is on it, so a stub that goes missing is a refusal or
"not found", never the host's crontab, and no host state is read or
written. The installed crontab is judged by the daily
audit's own cron parser (scripts/boundary-audit.py) and by boundary_lint.
"""
from __future__ import annotations

import json
import plistlib
import re
import sys

import pytest
from setup_crontab_fakes import (
    _checkout, _in, _jobs, _live_tree, _mode, _plugin, _run_setup, audit, EARLIER, ROOT,
)

sys.path.insert(0, str(ROOT / "scripts"))

import boundary_lint as bl  # noqa: E402


def test_the_template_names_no_resident_log_sink():
    hits = [h for h in bl.lint_shell("scripts/install/setup.sh", (ROOT / "scripts/install/setup.sh").read_text())
            if h.rule == "cron-log"]
    assert not hits, "\n".join(h.render() for h in hits)


def test_jobs_run_from_the_deployed_tree_and_log_to_the_owner_private_dir(tmp_path):
    ea_dir = tmp_path / "home" / ".ea"
    _plugin(ea_dir, "demo", {"name": "demo", "enabled": True, "schedule": "0 12 * * *",
                             "extra_schedules": [{"label": "nightly", "cron": "0 2 * * *",
                                                  "args": "--enrich-pending"}]})
    _plugin(ea_dir, "off", {"name": "off", "enabled": False, "schedule": "0 3 * * *"})
    (tmp_path / "crontab").write_text(EARLIER)
    live = _live_tree(tmp_path)
    repo, home, _ = _run_setup(tmp_path, live)
    crontab = (tmp_path / "crontab").read_text()
    logs = home / ".ea-private" / "logs"

    # the daily audit finds nothing: no job writes into, or runs from, ea-bot space
    assert audit.cron_findings(crontab, _in(ea_dir)) == []
    assert audit.cron_findings(crontab, _in(repo)) == [], "the jobs do not run the checkout"

    jobs = [j for j in _jobs(crontab) if "run-agent.sh" in j or "run-plugin.sh" in j
            or "preprocess.py" in j]
    assert len(jobs) == 8, jobs      # 6 agent lines, the plugin and its nightly pass
    assert not any("preprocess.py" in j for j in jobs), "run-agent.sh runs the preprocessor"
    for job in _jobs(crontab):
        if "/usr/bin/true" in job:
            continue
        sinks = re.findall(r">>\s*(\S+)", job)
        assert sinks and all(_in(logs)(s) for s in sinks), job
        assert f"{live}/run-agent.sh " in job or f"{live}/run-plugin.sh " in job \
            or f"python3 {live}/preprocessor/" in job or f"python3 {live}/scripts/" in job, job
    # the maintenance lines every profile gets, and the ones the chat profile adds
    for script in ("ledger_sync.py check", "closure_scrubber.py check --json", "quiet_hours.py flush",
                   "scheduled_sends.py check", "calendar_reconciler.py --apply", "style_profiles.py sync"):
        assert f"python3 {live}/preprocessor/{script}" in crontab, script
    assert (f"40 6 * * *         python3 {live}/scripts/persistence-digest.py "
            f">> {logs}/persistence-digest.log 2>&1") in crontab
    assert f"{live}/run-agent.sh intake-check" in crontab
    assert f"{live}/run-plugin.sh demo -- --enrich-pending >> {logs}/plugins/demo/" in crontab
    assert "run-plugin.sh off" not in crontab
    # an earlier EA line is replaced; the owner's own line stays
    assert "/old/" not in crontab and "/usr/bin/true  # the owner's own job" in crontab

    assert _mode(home / ".ea-private") == 0o700 and _mode(logs) == 0o700
    assert _mode(logs / "plugins") == 0o700 and _mode(logs / "plugins" / "demo") == 0o700
    assert not (ea_dir / "logs" / "plugins").exists(), "no plugin log dir in ea-bot space"


def test_jobs_fall_back_to_the_checkout_before_the_tree_is_deployed(tmp_path):
    (tmp_path / "home" / ".ea-private").mkdir(parents=True, mode=0o755)
    (tmp_path / "home" / ".ea-private").chmod(0o755)
    repo, home, r = _run_setup(tmp_path, tmp_path / "not-deployed")
    crontab = (tmp_path / "crontab").read_text()
    jobs = _jobs(crontab)
    assert jobs and all(f"{repo}/" in j for j in jobs), jobs
    assert "not-deployed/run" not in crontab
    assert "the jobs run from this checkout" in r.stdout
    assert audit.cron_findings(crontab, _in(home / ".ea")) == []
    assert _mode(home / ".ea-private") == 0o700, "an existing private dir is made the owner's alone"
    assert _mode(home / ".ea-private" / "logs") == 0o700


def test_a_manifest_field_that_is_not_plain_never_becomes_a_cron_line(tmp_path):
    ea_dir = tmp_path / "home" / ".ea"
    _plugin(ea_dir, "shell", {"name": "shell", "enabled": True,
                              "schedule": "* * * * * touch /tmp/owned #"})
    _plugin(ea_dir, "pct", {"name": "pct", "enabled": True, "schedule": "0 1 * * %"})
    _plugin(ea_dir, "badname", {"name": "x\n* * * * * touch /tmp/owned", "enabled": True,
                                "schedule": "0 12 * * *"})
    _plugin(ea_dir, "dots", {"name": "../../bin", "enabled": True, "schedule": "0 12 * * *"})
    _plugin(ea_dir, "extra", {"name": "extra", "enabled": True, "schedule": "0 12 * * *",
                              "extra_schedules": [
                                  {"label": "a\n* * * * * touch /tmp/owned", "cron": "0 2 * * *"},
                                  {"cron": "0 3 * * *", "args": "--x; touch /tmp/owned"},
                                  {"cron": "0 4 * * * touch /tmp/owned"},
                                  {"cron": "0 5 * * *", "args": ["--x"]},
                                  "not a dict"]})
    _plugin(ea_dir, "list", "[1, 2]")
    _plugin(ea_dir, "broken", "{not json")
    live = _live_tree(tmp_path)
    _, home, _ = _run_setup(tmp_path, live, profile="reviewer")
    crontab = (tmp_path / "crontab").read_text()
    assert "owned" not in "\n".join(_jobs(crontab)), crontab
    # the reviewer mode: no chat checks, no intake, no deferred sends; the
    # ledger sync, scrubber, reconciler, quiet-hours flush and style sync
    # stay, and the mode is recorded
    jobs = "\n".join(_jobs(crontab))
    for absent in ("scheduling-check", "priority-check", "intake-check",
                   "scheduled_sends.py"):
        assert absent not in jobs, absent
    for present in ("ledger_sync.py check", "closure_scrubber.py check", "calendar_reconciler.py",
                    "quiet_hours.py flush", "style_profiles.py sync", "morning-briefing",
                    "afternoon-catchup", "weekly-audit", "scripts/persistence-digest.py"):
        assert present in jobs, present
    assert json.loads((home / ".ea" / "config" / "ea-config.json").read_text())["profile"] == "reviewer"
    plugin_jobs = [j for j in _jobs(crontab) if "run-plugin.sh" in j]
    # the plain plugin line and the one plain extra schedule (its label made one line)
    assert [j.split(">>")[0].split() for j in plugin_jobs] == [
        ["0", "12", "*", "*", "*", f"{live}/run-plugin.sh", "extra"],
        ["0", "2", "*", "*", "*", f"{live}/run-plugin.sh", "extra"],
    ], plugin_jobs
    assert "# EA Plugin: extra (a?* * * * * touch /tmp/owned)" in crontab
    assert audit.cron_findings(crontab, _in(ea_dir)) == []
    assert not (home / ".ea-private" / "bin").exists(), "a name never steers the log dir"


def test_skipped_entries_are_saved_where_only_the_owner_can_change_them(tmp_path):
    live = _live_tree(tmp_path)
    _, home, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    saved = home / ".ea-private" / "crontab-template.txt"
    assert saved.is_file() and _mode(saved) == 0o600
    assert not (home / ".ea" / "crontab-template.txt").exists()
    assert not (tmp_path / "crontab").exists(), "nothing is installed"
    assert audit.cron_findings(saved.read_text(), _in(home / ".ea")) == []
    assert str(saved) in r.stdout


STUB_REGISTRY = '''
import types

LOCK = {"v2demo": [
    {"label": "default", "cron": "0 12 * * *", "args": []},
    {"label": "weekly", "cron": "0 1 * * 1", "args": ["--coverage"]},
    {"label": "bad", "cron": "0 3 * * *", "args": ["--x;", "touch", "/tmp/owned"]}]}


def get_plugin(name):
    if name not in LOCK:
        return None
    return types.SimpleNamespace(name=name, manifest={"capabilities": {"schedules": LOCK[name]}})
'''


def test_a_v2_plugin_takes_its_cron_lines_from_the_owners_lock(tmp_path):
    """A v2 manifest says nothing about enabled or schedules; the owner's
    lock (plugin_registry.get_plugin) does, one cron line per schedule."""
    ea_dir = tmp_path / "home" / ".ea"
    repo = _checkout(tmp_path)
    (repo / "preprocessor" / "plugin_registry.py").write_text(STUB_REGISTRY)
    _plugin(ea_dir, "v2demo", {"manifest_version": 2, "name": "v2demo", "enabled": False,
                               "capabilities": {"schedules": [{"cron": "* * * * *"}]}})
    _plugin(ea_dir, "v2off", {"manifest_version": 2, "name": "v2off", "enabled": True,
                              "capabilities": {"schedules": [{"cron": "0 9 * * *"}]}})
    live = _live_tree(tmp_path)
    _run_setup(tmp_path, live)
    crontab = (tmp_path / "crontab").read_text()
    plugin_jobs = [j.split(">>")[0].split() for j in _jobs(crontab) if "run-plugin.sh" in j]
    assert plugin_jobs == [
        ["0", "12", "*", "*", "*", f"{live}/run-plugin.sh", "v2demo"],
        ["0", "1", "*", "*", "1", f"{live}/run-plugin.sh", "v2demo", "--", "--coverage"],
    ], plugin_jobs
    assert "# EA Plugin: v2demo (weekly)" in crontab
    jobs = "\n".join(_jobs(crontab))
    assert "owned" not in jobs and "v2off" not in jobs


def test_on_a_mac_the_block_names_a_supported_python_for_cron(tmp_path):
    """On the test Mac cron ran every job with PATH=/usr/bin:/bin, where
    python3 is Apple's 3.9: the deferred-send line failed every five minutes
    with a TypeError from a 3.10 annotation, and so did every other python3
    line and run-agent.sh's Python. On a Mac the block starts with a PATH
    line naming the python3 install.sh recorded; cron gives it to the lines
    below it only, so the owner's own lines above keep theirs."""
    live = _live_tree(tmp_path)
    (tmp_path / "crontab").write_text(EARLIER)
    shim = tmp_path / "home" / ".local" / "share" / "ea-system" / "bin"
    shim.mkdir(parents=True)
    (shim / "python3").symlink_to(sys.executable)
    _run_setup(tmp_path, live, system="Darwin")
    lines = (tmp_path / "crontab").read_text().splitlines()
    begin = lines.index("# >>> EA System setup.sh (begin: setup.sh replaces everything to the end line)")
    assert lines[begin + 1] == f"PATH={shim}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    assert not any(ln.startswith("PATH=") for ln in lines[:begin])
    assert "0 1 * * * /usr/bin/true  # the owner's own job" in lines[:begin]
    assert any("run-agent.sh morning-briefing" in ln for ln in lines[begin + 2:])


def _service_file(tmp_path, lead):
    """A made-up service file that names `lead`, and in the scratch checkout
    the real helper, told that this is a Mac with that file."""
    daemons = tmp_path / "LaunchDaemons"
    daemons.mkdir(exist_ok=True)
    path = f"/x/.venv/bin:{lead}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    (daemons / "org.ea-system.ea-mail-mediator.plist").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {"PATH": path}}))
    repo = _checkout(tmp_path)
    (repo / "preprocessor" / "resident_python.py").write_text(
        "import pathlib, sys\n"
        f"sys.path.insert(0, {str(ROOT / 'preprocessor')!r})\n"
        "import launchd_labels, resident_python as rp\n"
        f"sys.platform, launchd_labels.PLIST_DIR = 'darwin', pathlib.Path({str(daemons)!r})\n"
        "assert sys.argv[1:] == ['--installed']\nprint(rp.installed_dir())\n")


@pytest.mark.parametrize("recorded", [True, False])
def test_on_a_mac_the_block_names_the_folder_of_the_service_file_next(tmp_path, recorded):
    """The assistant cannot enter the owner's home, so a bare python3 in a
    scheduled briefing's tool call comes from the second folder."""
    live = _live_tree(tmp_path)
    lead = tmp_path / "filled"
    lead.mkdir()
    (lead / "python3").symlink_to(sys.executable)
    _service_file(tmp_path, lead)
    shim = tmp_path / "home" / ".local" / "share" / "ea-system" / "bin"
    if recorded:
        shim.mkdir(parents=True)
        (shim / "python3").symlink_to(sys.executable)
    _run_setup(tmp_path, live, system="Darwin")
    [line] = [ln for ln in (tmp_path / "crontab").read_text().splitlines() if ln.startswith("PATH=")]
    first = f"{shim}:{lead}" if recorded else f"{lead}"
    assert line == f"PATH={first}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def test_on_linux_the_block_has_no_path_line(tmp_path):
    live = _live_tree(tmp_path)
    (tmp_path / "python3").symlink_to(sys.executable)
    _service_file(tmp_path, tmp_path)
    _run_setup(tmp_path, live, system="Linux")
    assert not [ln for ln in (tmp_path / "crontab").read_text().splitlines() if ln.startswith("PATH=")]
