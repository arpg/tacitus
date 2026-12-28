"""The schedule scripts/install/setup.sh writes, and the same lines
in the docs and in the Docker schedule.

Each test runs the real setup.sh on the scratch checkout of
tests/setup_crontab_fakes.py.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

from setup_crontab_fakes import _jobs, _live_tree, _run_setup, EARLIER, ROOT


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


SORTING = ("1-59/2 * * * *", "preprocessor/mail_tagger.py tick")


def test_the_mail_sorting_line_follows_its_switch(tmp_path):
    """With mail_tagger.enabled true, setup.sh and the Docker schedule add
    the one line the docs name, in every mode and on a Mac; with it off,
    absent, or anything but a literal true, neither writes it."""
    sections, _by_hand = _doc_lists()
    assert sections['with mail sorting on (every mode, "mail_tagger": {"enabled": true})'] == {SORTING}
    docker = _docker_crontab()

    def lines(mode, block, system=None):
        base = tmp_path / (system or "Linux")
        cfg = base / "home" / ".ea" / "config"
        cfg.mkdir(parents=True, exist_ok=True)
        live = base / "opt-ea-system"
        if not live.exists():
            _live_tree(base)
        config = {"chat": {"frontend": "web"}, **block}
        (cfg / "ea-config.json").write_text(json.dumps(config))
        _run_setup(base, live, profile=mode, system=system)
        host = _keys(_jobs((base / "crontab").read_text()), str(live))
        config.update(profile=mode, profile_version=2)
        box = _keys(_jobs(_docker_text(docker, tmp_path, mode, config)), "/opt/ea-system")
        assert host == box, (mode, block)
        return host

    for mode in ("reviewer", "assistant"):
        off = lines(mode, {})
        assert SORTING not in off
        assert lines(mode, {"mail_tagger": {"enabled": True}}) == off | {SORTING}, mode
    assert SORTING in lines("assistant", {"mail_tagger": {"enabled": True}}, system="Darwin")
    for block in ({"enabled": False}, {"enabled": "yes"}, {"model": "haiku"}, True):
        assert lines("assistant", {"mail_tagger": block}) == lines("assistant", {}), block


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
