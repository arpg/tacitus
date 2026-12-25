"""scripts/install/setup.sh installs a crontab that keeps the owner's jobs off ea-bot space.

The cron jobs are owner processes (docs/security-model.md, "Owner trust rules").
The crontab scripts/install/setup.sh writes sends their output to the owner-private log
directory (~/.ea-private/logs, mode 700), runs them from the deployed tree
(/opt/ea-system, EA_LIVE_DIR here) when it holds the job scripts and from
the checkout otherwise, and takes a plugin manifest's fields (ea-bot space)
into a cron line only when each has its plain shape.

Each test runs the real scripts/install/setup.sh from a scratch copy of the checkout with
stub crontab, systemctl and python3 -m pip and a scratch HOME, on a PATH
of the test's own tools and the wall's guard (tests/host_tools.toolbox):
no host directory is on it, so a stub that goes missing is a refusal or
"not found", never the host's crontab, and no host state is read or
written. The installed crontab is judged by the daily
audit's own cron parser (scripts/boundary-audit.py) and by boundary_lint.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import boundary_lint as bl  # noqa: E402

sys.path.insert(0, str(ROOT / "tests"))
import host_tools  # noqa: E402

_spec = importlib.util.spec_from_file_location("boundary_audit_for_setup",
                                               ROOT / "scripts" / "boundary-audit.py")
audit = importlib.util.module_from_spec(_spec)
sys.modules["boundary_audit_for_setup"] = audit   # dataclasses look their module up
_spec.loader.exec_module(audit)

STUBS = {
    "pip": "#!/bin/sh\nexit 0\n",
    "systemctl": "#!/bin/sh\nexit 0\n",
    # `crontab -l` prints the current table (exit 1 when there is none);
    # `crontab -` replaces it once its input ends, as the real one does
    "crontab": ('#!/bin/sh\n'
                'if [ "$1" = "-l" ]; then cat "$CRONTAB_FILE" 2>/dev/null; exit $?; fi\n'
                'if [ "$1" = "-" ]; then\n'
                '    cat > "$CRONTAB_FILE.new" && mv "$CRONTAB_FILE.new" "$CRONTAB_FILE"; exit $?\n'
                'fi\n'
                'exit 2\n'),
}
# The host's tools setup.sh runs, linked into the test's own tool dir.
NEEDED = ("bash", "sh", "cat", "mkdir", "rm", "mv", "cp", "chmod", "touch", "sed", "grep", "awk",
          "tail", "head", "sort", "uniq", "tr", "cut", "date", "uname", "id", "dirname", "basename",
          "readlink", "realpath", "env", "stat", "ls", "wc", "mktemp", "printf", "test", "true",
          "false", "find", "xargs", "tee", "git")
EARLIER = ("0 1 * * * /usr/bin/true  # the owner's own job\n"
           "0 * * * 1-5 /old/run-agent.sh morning-briefing >> /old/.ea/logs/morning.log 2>&1\n")


def _checkout(base: Path) -> Path:
    """A scratch checkout: the real scripts/install/setup.sh beside stand-ins for what it
    runs, plus the real owner-io.sh and ea_config.py it writes config and
    reads the profile's features through (with the owner's copy of the
    switches it applies: policy_switches.py and owner_trust.py)."""
    repo = base / "repo"
    for sub in ("config", "preprocessor", "skills", "scripts", "scripts/install"):
        (repo / sub).mkdir(parents=True)
    shutil.copy2(ROOT / "scripts/install/setup.sh", repo / "scripts/install/setup.sh")
    # user_init.py, which replaces a damaged ea-config.json, and what it imports
    for name in ("install_plan.py", "user_init.py", "setup_questions.py", "owner_steps.py", "product_name.py"):
        shutil.copy2(ROOT / "scripts/install" / name, repo / "scripts/install" / name)
    shutil.copy2(ROOT / "scripts" / "owner-io.sh", repo / "scripts" / "owner-io.sh")
    for name in ("ea_config.py", "policy_switches.py", "owner_trust.py", "brand.py", "published_apps.py"):
        shutil.copy2(ROOT / "preprocessor" / name, repo / "preprocessor" / name)
    (repo / "requirements.txt").write_text("")
    (repo / "CLAUDE.md").write_text("# EA\n")
    (repo / "config" / "ea-config.json").write_text("{}\n")
    (repo / "preprocessor" / "graph_client.py").write_text("")
    for script in ("run-agent.sh", "run-plugin.sh"):
        (repo / script).write_text("#!/bin/sh\n")
        (repo / script).chmod(0o755)
    return repo


def _live_tree(base: Path) -> Path:
    live = base / "opt-ea-system"
    live.mkdir()
    for script in ("run-agent.sh", "run-plugin.sh"):
        (live / script).write_text("#!/bin/sh\n")
        (live / script).chmod(0o755)
    return live


def _plugin(ea_dir: Path, folder: str, manifest) -> None:
    d = ea_dir / "plugins" / folder
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(manifest if isinstance(manifest, str) else json.dumps(manifest))


def _pip_logging_python(log: Path) -> str:
    """A python3 that runs the host's and answers `-m pip ...` itself,
    writing its arguments to `log`, one call a line."""
    real = host_tools.host_tool("python3")
    return ('#!/bin/sh\n'
            f'if [ "$1" = -m ] && [ "$2" = pip ]; then echo "$*" >> "{log}"; exit 0; fi\n'
            f'exec "{real}" "$@"\n')


def _run_setup(base: Path, live: Path, answer: str = "y", profile: str = "assistant",
               extra_env: dict | None = None, extra_args: list[str] | None = None,
               pip_log: Path | None = None, system: str | None = None):
    """scripts/install/setup.sh with stdin from a pipe, so non-interactive by itself: a
    "y" answer is --install-cron, as the setup skill runs it. With `pip_log`
    each pip call's arguments go there."""
    repo = base / "repo" if (base / "repo").exists() else _checkout(base)
    home = base / "home"
    home.mkdir(exist_ok=True)
    python = (_pip_logging_python(pip_log) if pip_log
              else host_tools.python_stub(host_tools.host_tool("python3")))
    stubs = dict(STUBS, python3=python)
    needed = NEEDED
    if system is not None:
        # uname answers `system`; never a link to the host's, which a stub would write through.
        stubs["uname"] = f"#!/bin/sh\necho {system}\n"
        needed = tuple(n for n in NEEDED if n != "uname")
    env = {
        "PATH": host_tools.toolbox(base, stubs, needed),
        "HOME": str(home),
        "EA_DIR": str(home / ".ea"),
        "EA_LIVE_DIR": str(live),
        "CRONTAB_FILE": str(base / "crontab"),
        "LANG": "C.UTF-8",
        **(extra_env or {}),
    }
    args = ["bash", str(repo / "scripts/install/setup.sh"), "--profile", profile, *(extra_args or [])]
    if answer == "y":
        args.append("--install-cron")
    r = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       env=env, timeout=120)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    return repo, home, r


def _jobs(text: str) -> list[str]:
    """The job lines: no comment, and no assignment (the Mac's PATH line)."""
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
            and not re.match(r"[A-Za-z_][A-Za-z0-9_]*=", ln.strip())]


def _in(root: Path):
    def inside(path: str) -> bool:
        p = os.path.abspath(path)
        return p == str(root) or p.startswith(str(root) + "/")
    return inside


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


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


def test_the_template_carries_the_web_chat_backup_and_the_monthly_style_run(tmp_path):
    """docs/SETUP.md's schedule lists a nightly web chat backup and a monthly
    style measurement; the template had neither, so an install that took
    it lost both (2026-11-09). The backup line follows the chat block: the
    web chat as the frontend or beside it. A Slack install gets no line,
    since the script exits with an error where there is no store.
    The kept-entries filter strips both on a re-run, so neither doubles."""
    live = _live_tree(tmp_path)
    cfg = tmp_path / "home" / ".ea" / "config"
    cfg.mkdir(parents=True)
    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "slack"}}))
    _run_setup(tmp_path, live, profile="collaborator")
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert sum("style_analysis.py run --dispatch" in j for j in jobs) == 1
    assert not any("webchat-backup.sh" in j for j in jobs)

    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "slack", "shadow": "web"}}))
    _run_setup(tmp_path, live, profile="collaborator")
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert sum("scripts/webchat-backup.sh" in j for j in jobs) == 1
    assert sum("style_analysis.py run --dispatch" in j for j in jobs) == 1

    _run_setup(tmp_path, live, profile="collaborator")
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert sum("scripts/webchat-backup.sh" in j for j in jobs) == 1
    assert sum("style_analysis.py run --dispatch" in j for j in jobs) == 1

    # the reviewer mode runs no chat, though the template's block names
    # the web chat: no store, so no backup line
    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
    _run_setup(tmp_path, live, profile="reviewer")
    assert "webchat-backup.sh" not in (tmp_path / "crontab").read_text()


def test_the_backup_line_follows_the_owners_chat_file_when_there_is_one(tmp_path):
    """After the owner seed step an owner process takes the chat settings
    from ~/.ea-private/chat.json, and the chat block left in ea-config.json
    need not name the web chat. A check of ea-config.json alone found no
    web chat there, and since the filter strips the backup line, a re-run
    removed the line an install had and wrote none. The owner's file
    decides when it is there: the line survives a re-run, and it goes when
    that file says the web chat is off, whatever ea-config.json says. A
    file someone else can write is not the owner's and is not read."""
    live = _live_tree(tmp_path)
    home = tmp_path / "home"
    cfg = home / ".ea" / "config"
    cfg.mkdir(parents=True)
    priv = home / ".ea-private"
    priv.mkdir(mode=0o700)
    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "slack"}}))
    chat = priv / "chat.json"
    chat.write_text(json.dumps({"frontend": "slack", "shadow": "web", "web": {}}))
    chat.chmod(0o600)
    backup = "30 3 * * * /opt/ea-system/scripts/webchat-backup.sh >> /x/webchat-backup.log 2>&1\n"
    (tmp_path / "crontab").write_text(EARLIER + backup)

    for _ in range(2):
        _run_setup(tmp_path, live, profile="collaborator")
        jobs = _jobs((tmp_path / "crontab").read_text())
        assert sum("scripts/webchat-backup.sh" in j for j in jobs) == 1, jobs

    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
    chat.write_text(json.dumps({"frontend": "slack"}))
    _run_setup(tmp_path, live, profile="collaborator")
    assert "webchat-backup.sh" not in (tmp_path / "crontab").read_text()

    chat.write_text(json.dumps({"frontend": "slack"}))
    chat.chmod(0o666)
    _run_setup(tmp_path, live, profile="collaborator")
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert sum("scripts/webchat-backup.sh" in j for j in jobs) == 1, jobs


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


CLOSURE_LABELS = ("45 1 * * *", "preprocessor/closure_labels.py collect --report")
_CRON = re.compile(r"^(\S+ \S+ \S+ \S+ \S+)\s+(?:python3 )?(\S.*?)\s+>>\s+\S+\s+2>&1$")


def _keys(lines, code: str) -> set[tuple[str, str]]:
    """(schedule, command without python3 and the code directory) of each
    job line."""
    out = set()
    for ln in lines:
        m = _CRON.match(ln.strip())
        if m:
            out.add((m.group(1), m.group(2).replace(code.rstrip("/") + "/", "")))
    return out


def _doc_lists() -> tuple[dict[str, set], set]:
    """docs/SETUP.md "Cron schedule": the lines setup.sh writes, by the
    `# ---- <when> ----` section that says when, and the lines it leaves
    to add by hand."""
    text = (ROOT / "docs" / "SETUP.md").read_text()
    sec = text[text.index("## Cron schedule"):text.index("### The venv on the cron PATH")]
    writes, by_hand = re.findall(r"^```\n(.*?)^```", sec, re.S | re.M)[:2]
    sections: dict[str, set] = {}
    name = ""
    for ln in writes.splitlines():
        m = re.match(r"# ---- (.+) ----$", ln)
        if m:
            name = m.group(1)
            sections[name] = set()
        elif name:
            sections[name] |= _keys([ln], "/opt/ea-system")
    return sections, _keys(by_hand.splitlines(), "/opt/ea-system")


def _docker_crontab():
    spec = importlib.util.spec_from_file_location("ea_docker_crontab_setup",
                                                  ROOT / "deploy" / "docker" / "crontab.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _docker_text(docker, tmp_path, mode: str, config: dict, chat_json: dict | None = None) -> str:
    """The Docker schedule for `mode` with `config` as its ea-config.json and,
    when given, `chat_json` as the owner's chat.json in its private dir."""
    ea = tmp_path / f"docker-{mode}-{len(list(tmp_path.glob('docker-*')))}" / "ea"
    (ea / "config").mkdir(parents=True)
    private = ea.parent / "private"
    private.mkdir(mode=0o700)
    (ea / "config" / "ea-config.json").write_text(json.dumps(config))
    if chat_json is not None:
        (private / "chat.json").write_text(json.dumps(chat_json))
        (private / "chat.json").chmod(0o600)
    return docker.render(mode, Path("/opt/ea-system"), ea, Path("/home/owner/.ea-private/logs"),
                         ea / "no-such-extra", private)


def test_the_docs_and_the_docker_schedule_list_the_lines_setup_writes(tmp_path):
    """The lines setup.sh writes for each mode are the docs' sections for
    that mode, no line the docs leave to a hand is among them, and the
    nightly closure labels run in every mode. The Docker image's schedule
    writes the same lines for the same mode and chat block: both render
    scripts/install/install_plan.py's table."""
    sections, by_hand = _doc_lists()
    every = sections["every mode"]
    drafting = sections['with drafting on (every mode, unless "drafting": false)']
    chat = sections["assistant and collaborator (need the chat platform and its buttons)"]
    web = sections["assistant and collaborator, where the web chat runs (frontend or shadow web)"]
    assert CLOSURE_LABELS in every
    assert {k for _s, k in by_hand} == {"preprocessor/admissions_filter.py sweep",
                                        "run-agent.sh admissions-digest",
                                        "$(pwd)/tests/evals/run_full_if_changed.sh"}
    live = _live_tree(tmp_path)
    cfg = tmp_path / "home" / ".ea" / "config"
    cfg.mkdir(parents=True)
    docker = _docker_crontab()
    for mode, want in (("reviewer", every | drafting),
                       ("assistant", every | drafting | chat | web),
                       ("collaborator", every | drafting | chat | web)):
        (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
        _run_setup(tmp_path, live, profile=mode)
        written = _keys(_jobs((tmp_path / "crontab").read_text()), str(live))
        assert written == want, (mode, written ^ want)
        assert not written & by_hand, mode
        text = _docker_text(docker, tmp_path, mode, {"profile": mode, "profile_version": 2,
                                                     "chat": {"frontend": "web"}})
        theirs = _keys(_jobs(text), "/opt/ea-system")
        assert CLOSURE_LABELS in theirs, mode
        assert theirs == written, (mode, written - theirs, theirs - written)


def test_the_docker_backup_line_follows_the_owners_chat_file(tmp_path):
    """The container writes the web chat's backup where the host does: in a
    chat mode where the web chat runs, by the owner's chat.json when it is
    there, else by the config's chat block; never for a reviewer."""
    docker = _docker_crontab()
    backup = "scripts/webchat-backup.sh"
    cases = (("assistant", {"chat": {"frontend": "web"}}, None, True),
             ("assistant", {"chat": {"frontend": "slack"}}, None, False),
             ("collaborator", {"chat": {"frontend": "slack"}}, {"frontend": "slack", "shadow": "web"},
              True),
             ("collaborator", {"chat": {"frontend": "web"}}, {"frontend": "slack"}, False),
             ("reviewer", {"chat": {"frontend": "web"}}, {"frontend": "web"}, False))
    for mode, config, chat_json, want in cases:
        text = _docker_text(docker, tmp_path, mode, {"profile": mode, "profile_version": 2, **config},
                            chat_json)
        assert (backup in "\n".join(_jobs(text))) is want, (mode, config, chat_json)


def test_both_installers_write_one_table():
    """setup.sh and the Docker schedule take every fixed line from
    install_plan.py: neither file holds a schedule of its own."""
    setup = (ROOT / "scripts/install/setup.sh").read_text()
    docker = (ROOT / "deploy" / "docker" / "crontab.py").read_text()
    for job in ("ledger_sync.py check", "calendar_reconciler.py --apply", "quiet_hours.py flush",
                "run-agent.sh intake-check", "style_analysis.py run", "webchat-backup.sh >>"):
        assert job not in setup and job not in docker, job
    assert "install_plan.py\" cron" in setup and "install_plan.wanted_jobs(" in docker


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


def test_skipped_entries_are_saved_where_only_the_owner_can_change_them(tmp_path):
    live = _live_tree(tmp_path)
    _, home, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    saved = home / ".ea-private" / "crontab-template.txt"
    assert saved.is_file() and _mode(saved) == 0o600
    assert not (home / ".ea" / "crontab-template.txt").exists()
    assert not (tmp_path / "crontab").exists(), "nothing is installed"
    assert audit.cron_findings(saved.read_text(), _in(home / ".ea")) == []
    assert str(saved) in r.stdout


def test_no_terminal_and_no_token_exits_0_after_printing_the_sign_in_command(tmp_path):
    """Claude Code's Bash tool gives scripts/install/setup.sh no terminal. With no Graph
    token the run must not try the sign-in (it would stop at a prompt
    nobody answers): it prints the one command the user runs and goes on."""
    live = _live_tree(tmp_path)
    repo = _checkout(tmp_path)
    # a sign-in attempt would fail the run, as the real one does with no token
    (repo / "preprocessor" / "graph_client.py").write_text(
        "raise RuntimeError('Graph token expired and no refresh token available')\n")
    home = tmp_path / "home"
    (home / ".ea").mkdir(parents=True)
    (home / ".ea" / ".env").write_text("GRAPH_AUTH_METHOD=device_code\nGRAPH_CLIENT_ID=abc\n")
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    assert "Non-interactive run (standard input is not a terminal)" in r.stdout
    assert "No Graph sign-in yet. Sign in yourself" in r.stdout
    assert f"python3 {repo}/preprocessor/graph_client.py" in r.stdout
    assert "RuntimeError" not in r.stdout + r.stderr
    assert "Install these cron entries?" not in r.stdout
    assert not (tmp_path / "crontab").exists(), "no terminal and no --install-cron: nothing installed"
    assert (home / ".ea-private" / "crontab-template.txt").is_file()


def test_a_git_checkout_gets_the_deploy_hooks(tmp_path):
    """git pull deploys only through the post-merge hook, so scripts/install/setup.sh points
    core.hooksPath at .githooks when the checkout names no hooks directory,
    says so, and leaves a value that is already set alone."""
    live = _live_tree(tmp_path)
    repo = _checkout(tmp_path)
    (repo / ".githooks").mkdir()
    git = ["git", "-C", str(repo)]
    subprocess.run(git + ["init", "-q"], check=True)
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    got = subprocess.run(git + ["config", "--get", "core.hooksPath"], capture_output=True, text=True)
    assert got.stdout.strip() == ".githooks"
    assert "core.hooksPath set to .githooks" in r.stdout
    subprocess.run(git + ["config", "core.hooksPath", "/elsewhere"], check=True)
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    got = subprocess.run(git + ["config", "--get", "core.hooksPath"], capture_output=True, text=True)
    assert got.stdout.strip() == "/elsewhere" and "already /elsewhere" in r.stdout
    guide = (ROOT / "docs/INSTALL.md").read_text()
    upgrade = guide[guide.index("## Upgrade"):guide.index("## Uninstall")]
    assert "git pull" in upgrade and "post-merge" in upgrade and "ea-doctor.py" in upgrade
    uninstall = guide[guide.index("## Uninstall"):guide.index("## If something fails")]
    for step in ("install-services.sh --remove", "/etc/sudoers.d/ea-bot", "userdel", "/opt/ea-system"):
        assert step in uninstall, step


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


def test_the_reports_schedule_and_the_old_names_shape_the_cron_lines(tmp_path):
    """--reports records reports.schedule and writes the report agents for
    it: daily runs every day, none leaves only the command to run one by
    hand. An old name on the command line maps to its mode with a note;
    the one that meant no drafts records "drafting": false, and the style
    sync goes."""
    live = _live_tree(tmp_path)
    _, home, r = _run_setup(tmp_path, live, profile="reviewer", extra_args=["--reports", "daily"])
    cfg = home / ".ea" / "config" / "ea-config.json"
    doc = json.loads(cfg.read_text())
    assert doc["reports"]["schedule"] == "daily" and doc["profile_version"] == 2
    jobs = _jobs((tmp_path / "crontab").read_text())
    assert any(j.startswith("8 * * * * ") and "morning-briefing" in j for j in jobs), jobs
    _run_setup(tmp_path, live, profile="reviewer", extra_args=["--reports", "none"])
    crontab = (tmp_path / "crontab").read_text()
    jobs = "\n".join(_jobs(crontab))
    for absent in ("morning-briefing", "afternoon-catchup", "weekly-audit"):
        assert absent not in jobs, absent
    assert "run-agent.sh morning-briefing --now" in crontab and "ledger_sync.py check" in jobs
    _, _, r = _run_setup(tmp_path, live, profile="review-only")
    assert "is an old name" in r.stdout
    doc = json.loads(cfg.read_text())
    assert (doc["profile"], doc["drafting"]) == ("reviewer", False)
    assert "style_profiles.py sync" not in "\n".join(_jobs((tmp_path / "crontab").read_text()))


def test_acknowledged_records_the_notice_date_once(tmp_path):
    """--acknowledged writes the date the user read the responsibility
    notice beside the profile; a later run without the flag keeps it,
    and a later run with it does not move the date."""
    live = _live_tree(tmp_path)
    repo, home, r = _run_setup(tmp_path, live, answer="n")
    cfg = home / ".ea" / "config" / "ea-config.json"
    assert "acknowledged" not in json.loads(cfg.read_text())
    _, _, r = _run_setup(tmp_path, live, answer="n", extra_args=["--acknowledged"])
    assert "responsibility notice acknowledged" in r.stdout
    doc = json.loads(cfg.read_text())
    when = doc["acknowledged"]["responsibility"]
    assert doc["profile"] == "assistant" and len(when) == 10 and when[4] == "-"
    doc["acknowledged"]["responsibility"] = "2026-01-02"
    cfg.write_text(json.dumps(doc))
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer", extra_args=["--acknowledged"])
    doc = json.loads(cfg.read_text())
    assert doc["profile"] == "reviewer" and doc["acknowledged"]["responsibility"] == "2026-01-02"
    _, _, r = _run_setup(tmp_path, live, answer="n", profile="reviewer")
    assert "Profile already recorded" in r.stdout
    assert json.loads(cfg.read_text())["acknowledged"]["responsibility"] == "2026-01-02"



SLACK_REQS = "slack-bolt>=1.30.0\nslack-sdk>=3.48.0\n"


def _pip_installs(log: Path) -> list[str]:
    return [ln for ln in log.read_text().splitlines() if ln.startswith("-m pip install")] \
        if log.exists() else []


@pytest.mark.parametrize("profile, config, chat_json, slack", [
    # a new install: no ea-config.json yet, so the template's web chat
    ("assistant", None, None, False),
    # the owner's install: the web chat, with or without the seed step's file
    ("collaborator", {"chat": {"frontend": "web"}}, None, False),
    ("collaborator", {"chat": {"frontend": "slack"}}, {"frontend": "web", "web": {}}, False),
    # a Slack install, by its config before the seed and by the owner's file after it
    ("assistant", {"chat": {"frontend": "slack"}}, None, True),
    ("collaborator", {"chat": {"frontend": "web"}}, {"frontend": "slack"}, True),
    # an older Slack install whose file has no chat block
    ("assistant", {"profile": "assistant", "profile_version": 2}, None, True),
    # no chat at all
    ("reviewer", {"chat": {"frontend": "slack"}}, {"frontend": "slack"}, False),
])
def test_setup_installs_slacks_packages_only_where_the_chat_runs_on_slack(
        tmp_path, profile, config, chat_json, slack):
    """Every run installs requirements.txt; a chat mode whose chat runs on
    Slack also gets requirements-slack.txt. The run after a switch to Slack
    (setup's re-run in docs/INSTALL.md "Upgrade", and the root step's cron
    step) adds the Slack packages; no run removes a package, so the web
    chat install that has them keeps them."""
    repo = _checkout(tmp_path)
    (repo / "requirements.txt").write_text("requests>=2\n")
    (repo / "requirements-slack.txt").write_text(SLACK_REQS)
    (repo / "config" / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
    home = tmp_path / "home"
    if config is not None:
        (home / ".ea" / "config").mkdir(parents=True)
        (home / ".ea" / "config" / "ea-config.json").write_text(json.dumps(config))
    if chat_json is not None:
        priv = home / ".ea-private"
        priv.mkdir(parents=True, mode=0o700)
        (priv / "chat.json").write_text(json.dumps(chat_json))
        (priv / "chat.json").chmod(0o600)
    log = tmp_path / "pip.log"
    _, _, r = _run_setup(tmp_path, _live_tree(tmp_path), answer="n", profile=profile, pip_log=log)
    [call] = _pip_installs(log)
    args = call.split()
    assert args[args.index("-r") + 1] == f"{repo}/requirements.txt", call
    assert ("requirements-slack.txt" in call) is slack, call
    assert ("Slack's packages too" in r.stdout) is slack
    assert "uninstall" not in log.read_text()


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


def test_on_linux_the_block_has_no_path_line(tmp_path):
    live = _live_tree(tmp_path)
    _run_setup(tmp_path, live, system="Linux")
    assert not [ln for ln in (tmp_path / "crontab").read_text().splitlines() if ln.startswith("PATH=")]
