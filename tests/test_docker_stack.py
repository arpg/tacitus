#!/usr/bin/env python3
"""The container stack (Dockerfile, compose.yaml, deploy/docker/) keeps the
host install's split and pins what it downloads.

- crontab.py writes the jobs of each mode, with the code in the
  image and the logs in the owner-private directory, takes a v1 plugin
  manifest's fields only when they have their plain shape, schedules a v2
  plugin from the owner's lock alone, prints the owner plugins' cron jobs
  the way ea-plugin.py does, and uses the owner's extra lines only from a
  file the owner alone can change.
- The Dockerfile pins the base image by digest and Claude Code and
  supercronic by checksum, loads no floating frontend, and gives the
  image's interpreter the /usr/bin/python3 name the host tools use.
- compose.yaml publishes no port except the web chat's, on loopback,
  runs no chat server, pins every outside image by digest, starts only
  init, the mediator and the scheduler without a profile, and derives the
  owner's home from one OWNER_USER value.
- The web chat: the bot publishes port 8470 on loopback as WEBCHAT_PORT
  and checks its health through the entrypoint; the chat seed writes a
  web block that binds the container's interfaces with the identity
  header off and public_url from WEBCHAT_PUBLIC_URL, as the owner, mode
  0600; the entrypoint keeps the private volume 0700 with the chat files
  0600; the health check wants the API's 401; the Caddy example is pinned
  and passes the request as sent.
- The Python lock holds exact versions for every top-level package.
- The entrypoint runs every owner role from /opt/ea-system, never from
  the tree in ea-bot's home, renders the install overlay as ea-bot and
  installs it in the deployed tree as the owner, at the start of each
  role that runs Claude there or checks it.
- The setup service runs the entrypoint's setup role once, on its own
  profile with a terminal and the three volumes; the role runs each
  config phase as ea-bot, writes ~/.ea/.env as ea-bot at 0640 and the
  secrets as the owner at 0600, logs in as the right user and ends with
  the doctor; the docker smoke runs that role with the answers file.
test_docker_codex.py has the parts that Codex needs.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCKER = ROOT / "deploy" / "docker"
TLS = DOCKER / "webchat-tls"
FIXTURE_PLUGINS = ROOT / "tests" / "fixtures" / "plugins"
sys.path.insert(0, str(ROOT / "preprocessor"))

import plugin_manifest as PM  # noqa: E402

_spec = importlib.util.spec_from_file_location("ea_docker_crontab", DOCKER / "crontab.py")
crontab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(crontab)

CODE = Path("/opt/ea-system")
LOGS = Path("/home/owner/.ea-private/logs")


def _ea_dir(config: dict | None = None) -> Path:
    """A scratch EA directory with a private directory beside it, mode
    0700, as the owner checks on the plugin lock want it."""
    base = Path(tempfile.mkdtemp(prefix="ea-test-docker-"))
    ea = base / "ea"
    (ea / "config").mkdir(parents=True)
    (base / "private").mkdir(mode=0o700)
    if config is not None:
        (ea / "config" / "ea-config.json").write_text(json.dumps(config))
    return ea


def _private(ea: Path) -> Path:
    return ea.parent / "private"


def _render(profile: str, ea: Path, extra: Path | None = None, log_dir: Path = LOGS) -> str:
    return crontab.render(profile, CODE, ea, log_dir, extra or ea / "no-such-extra",
                          _private(ea))


def _lock_entry(plugin_dir: Path, enabled: bool = True) -> dict:
    """A lock entry for a v2 plugin in place, accepted as it stands: what
    ea-plugin.py adopt --accept-capabilities records."""
    norm, errors = PM.load(plugin_dir)
    assert not errors, errors
    digest = PM.capability_digest(PM.capability_summary(norm))
    return {"name": norm["name"], "zone": norm["zone"], "enabled": enabled, "manifest": norm,
            "capability_digest": digest, "accepted": {"digest": digest, "how": "accepted"},
            "files": {}}


def _write_lock(private: Path, entries: list[dict]) -> None:
    lock = {"lock_version": 1, "plugins": {e["name"]: e for e in entries}}
    path = private / "plugins.lock.json"
    path.write_text(json.dumps(lock))
    path.chmod(0o600)


def _jobs(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln and not ln.startswith("#")]


def test_every_profile_gets_the_briefings_and_maintenance():
    for profile in crontab.PROFILES:
        jobs = _jobs(_render(profile, _ea_dir({"profile": profile})))
        text = "\n".join(jobs)
        for must in ("run-agent.sh morning-briefing", "run-agent.sh afternoon-catchup",
                     "run-agent.sh weekly-audit", "style_analysis.py run --dispatch",
                     "ledger_sync.py check", "closure_scrubber.py check",
                     "calendar_reconciler.py --apply", "style_profiles.py sync",
                     "quiet_hours.py flush", f"python3 {CODE}/scripts/persistence-digest.py",
                     f"python3 {CODE}/preprocessor/closure_labels.py collect --report",
                     f"python3 {CODE}/preprocessor/sentinel.py check"):
            assert must in text, (profile, must)
        for job in jobs:
            assert f" {CODE}/" in job, job
            assert job.endswith("2>&1") and f">> {LOGS}/" in job, job
            assert "/home/ea-bot" not in job and "/.ea/" not in job, job


def test_chat_jobs_only_in_the_chat_modes():
    chat = ("scheduling-check", "priority-check", "intake-check", "scheduled_sends.py")
    text = _render("reviewer", _ea_dir({"profile": "reviewer"}))
    for job in chat:
        assert job not in text, job
    for mode in ("assistant", "collaborator"):
        text = _render(mode, _ea_dir({"profile": mode, "profile_version": 2}))
        for job in chat:
            assert job in text, (mode, job)


def test_the_reports_follow_the_schedule_and_drafting_the_style_sync():
    """reports.schedule decides the report agents' days, none leaves them
    to a run by hand; drafting off (the switch, or the old name that meant
    it) drops the style sync."""
    reports = ("run-agent.sh morning-briefing", "run-agent.sh afternoon-catchup",
               "run-agent.sh weekly-audit")
    weekdays = _jobs(_render("reviewer", _ea_dir({"profile": "reviewer"})))
    assert any(j.startswith("8 * * * 1-5 ") and reports[0] in j for j in weekdays)
    daily = _jobs(_render("reviewer", _ea_dir({"profile": "reviewer",
                                               "reports": {"schedule": "daily"}})))
    assert any(j.startswith("8 * * * * ") and reports[0] in j for j in daily)
    assert any(j.startswith("6 15 * * * ") and reports[1] in j for j in daily)
    none = _render("reviewer", _ea_dir({"profile": "reviewer", "reports": {"schedule": "none"}}))
    for job in reports:
        assert job not in "\n".join(_jobs(none)), job
    assert "run-agent.sh morning-briefing --now" in none and "ledger_sync.py check" in none
    off = _render("reviewer", _ea_dir({"profile": "reviewer", "drafting": False}))
    assert "style_profiles.py sync" not in off and "ledger_sync.py check" in off
    legacy = _render(None, _ea_dir({"profile": "review-only"}))
    assert "style_profiles.py sync" not in legacy and "for the reviewer mode" in legacy


def test_admissions_jobs_follow_the_config_switch():
    off = _render("reviewer", _ea_dir({"profile": "reviewer"}))
    assert "admissions_filter.py" not in off and "admissions-digest" not in off
    on = _render("reviewer", _ea_dir({"profile": "reviewer", "admissions_filter": {"enabled": True}}))
    assert "admissions_filter.py sweep" in on and "run-agent.sh admissions-digest" in on


def test_the_mail_sorting_job_follows_the_config_switch():
    """The line is there while mail_tagger.enabled is true and absent with
    it off or not set. A line of the owner's own takes its place."""
    table = f"1-59/2 * * * *  python3 {CODE}/preprocessor/mail_tagger.py tick >> {LOGS}/mail-tagger.log 2>&1"
    for block, want in (({}, []), ({"mail_tagger": {"enabled": False}}, []),
                        ({"mail_tagger": {"enabled": True}}, [table])):
        jobs = _jobs(_render("reviewer", _ea_dir({"profile": "reviewer", **block})))
        assert [j for j in jobs if "mail_tagger.py" in j] == want, block
    ea = _ea_dir({"profile": "reviewer", "mail_tagger": {"enabled": True}})
    extra = ea / "crontab.extra"
    own = "*/2 * * * *  python3 /opt/ea-system/preprocessor/mail_tagger.py tick"
    extra.write_text(own + "\n")
    extra.chmod(0o600)
    assert [j for j in _jobs(_render("reviewer", ea, extra)) if "mail_tagger.py" in j] == [own]


def test_plugin_lines_take_only_plain_fields():
    ea = _ea_dir({"profile": "reviewer"})
    logs = Path(tempfile.mkdtemp(prefix="ea-test-docker-logs-"))
    plugins = ea / "plugins"
    manifests = {
        "good": {"name": "good", "enabled": True, "schedule": "0 12 * * *",
                 "extra_schedules": [{"label": "nightly", "cron": "0 2 * * *",
                                      "args": "--enrich-pending"},
                                     {"label": "bad", "cron": "0 3 * * *", "args": "x; rm -rf /"}]},
        "off": {"name": "off", "enabled": False, "schedule": "0 1 * * *"},
        "badname": {"name": "bad name; true", "enabled": True, "schedule": "0 1 * * *"},
        "badcron": {"name": "badcron", "enabled": True, "schedule": "0 1 * * * ; id"},
    }
    for folder, m in manifests.items():
        (plugins / folder).mkdir(parents=True)
        (plugins / folder / "plugin.json").write_text(json.dumps(m))
    (plugins / "broken").mkdir()
    (plugins / "broken" / "plugin.json").write_text("{not json")
    text = _render("reviewer", ea, log_dir=logs)
    jobs = _jobs(text)
    plugin_jobs = [j for j in jobs if "run-plugin.sh" in j]
    assert plugin_jobs == [
        f"0 12 * * *  {CODE}/run-plugin.sh good >> {logs}/plugins/good/plugin.log 2>&1",
        f"0 2 * * *  {CODE}/run-plugin.sh good -- --enrich-pending >> {logs}/plugins/good/plugin.log 2>&1",
    ], plugin_jobs
    assert (logs / "plugins" / "good").is_dir()
    assert "rm -rf" not in "\n".join(jobs)
    for warn in ("badname", "badcron", "broken", "'good' (bad)"):
        assert any(warn in ln for ln in text.splitlines() if ln.startswith("# WARN")), warn


def test_v1_manifest_schedules_from_its_own_fields():
    ea = _ea_dir({"profile": "reviewer"})
    logs = Path(tempfile.mkdtemp(prefix="ea-test-docker-logs-"))
    (ea / "plugins" / "plain").mkdir(parents=True)
    (ea / "plugins" / "plain" / "plugin.json").write_text(json.dumps(
        {"name": "plain", "enabled": True, "schedule": "30 6 * * *"}))
    jobs = [j for j in _jobs(_render("reviewer", ea, log_dir=logs)) if "run-plugin.sh" in j]
    assert jobs == [f"30 6 * * *  {CODE}/run-plugin.sh plain >> {logs}/plugins/plain/plugin.log 2>&1"]


def _v2_agent_plugin(ea: Path) -> Path:
    dest = ea / "plugins" / "example-notes"
    shutil.copytree(FIXTURE_PLUGINS / "example-notes", dest)
    return dest


def test_v2_manifest_with_an_accepted_lock_schedules_from_the_lock():
    ea = _ea_dir({"profile": "reviewer"})
    logs = Path(tempfile.mkdtemp(prefix="ea-test-docker-logs-"))
    dest = _v2_agent_plugin(ea)
    _write_lock(_private(ea), [_lock_entry(dest)])
    # The live manifest changes after the lock was accepted: the lock wins.
    live = json.loads((dest / "plugin.json").read_text())
    live["capabilities"]["schedules"].append({"label": "planted", "cron": "* * * * *"})
    (dest / "plugin.json").write_text(json.dumps(live))
    text = _render("reviewer", ea, log_dir=logs)
    jobs = [j for j in _jobs(text) if "run-plugin.sh" in j]
    log = f"{logs}/plugins/example-notes/plugin.log"
    assert jobs == [
        f"0 9 * * 1-5  {CODE}/run-plugin.sh example-notes >> {log} 2>&1",
        f"0 2 * * *  {CODE}/run-plugin.sh example-notes -- --sweep >> {log} 2>&1",
    ], jobs
    assert "planted" not in text
    assert "# plugin example-notes (daily)" in text


def test_v2_manifest_without_a_lock_entry_schedules_nothing():
    ea = _ea_dir({"profile": "reviewer"})
    logs = Path(tempfile.mkdtemp(prefix="ea-test-docker-logs-"))
    dest = _v2_agent_plugin(ea)
    text = _render("reviewer", ea, log_dir=logs)
    assert "run-plugin.sh" not in text
    assert "no enabled, accepted entry" in text
    # A lock that holds the plugin disabled, or with capabilities accepted
    # for another manifest, schedules nothing either.
    _write_lock(_private(ea), [_lock_entry(dest, enabled=False)])
    assert "run-plugin.sh" not in _render("reviewer", ea, log_dir=logs)
    stale = _lock_entry(dest)
    stale["accepted"]["digest"] = "0" * 64
    _write_lock(_private(ea), [stale])
    assert "run-plugin.sh" not in _render("reviewer", ea, log_dir=logs)


def test_owner_plugin_cron_jobs_come_from_ea_plugin():
    ea = _ea_dir({"profile": "reviewer"})
    logs = Path(tempfile.mkdtemp(prefix="ea-test-docker-logs-"))
    private = _private(ea)
    dest = private / "plugins" / "example-chat-reader"
    shutil.copytree(FIXTURE_PLUGINS / "example-chat-reader", dest)
    _write_lock(private, [_lock_entry(dest)])
    text = _render("reviewer", ea, log_dir=logs)
    jobs = [j for j in _jobs(text) if "run-owner" in j]
    assert jobs == [f"0 */12 * * *  {sys.executable} {CODE}/scripts/ea-plugin.py run-owner "
                    f"example-chat-reader refresh >> {logs}/plugin-example-chat-reader-refresh.log 2>&1"]
    assert "# Owner plugins (ea-plugin.py cron-lines)" in text
    # The same function ea-plugin.py cron-lines calls, so both agree.
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "ea-plugin.py"), "cron-lines"],
                       capture_output=True, text=True,
                       env=dict(os.environ, EA_PRIVATE_DIR=str(private), EA_DIR=str(ea),
                                EA_PLUGIN_LOCAL_COPY="1"))
    assert r.returncode == 0, r.stderr
    assert "run-owner example-chat-reader refresh" in r.stdout
    # Without a lock there is no owner section at all.
    assert "Owner plugins" not in _render("reviewer", _ea_dir({"profile": "reviewer"}), log_dir=logs)


def test_extra_lines_only_from_an_owner_only_file():
    ea = _ea_dir({"profile": "reviewer"})
    extra = ea / "crontab.extra"
    extra.write_text("*/2 * * * *  python3 /opt/ea-system/preprocessor/mail_tagger.py tick\n")
    extra.chmod(0o600)
    assert "mail_tagger.py tick" in _render("reviewer", ea, extra)
    extra.chmod(0o664)
    text = _render("reviewer", ea, extra)
    assert "mail_tagger.py tick" not in text
    assert "# WARN" in text and "writable by no one else" in text


def test_the_health_check_is_not_written_beside_the_owners_own_line():
    """The scheduler writes the schedule at each start. The owner's extra
    line for the health check takes the place of the table's, unless the
    line is a comment or its file is one the scheduler does not take."""
    ea = _ea_dir({"profile": "assistant"})
    extra = ea / "crontab.extra"
    own = "*/20 * * * *  python3 /opt/ea-system/preprocessor/sentinel.py check"
    table = f"9-59/10 * * * *  python3 {CODE}/preprocessor/sentinel.py check >> {LOGS}/sentinel.log 2>&1"
    for text, mode, want in ((own, 0o600, [own]), ("# " + own, 0o600, [table]), (own, 0o666, [table])):
        extra.write_text(text + "\n")
        extra.chmod(mode)
        jobs = _jobs(_render("assistant", ea, extra))
        assert [j for j in jobs if "sentinel.py" in j] == want


def test_main_reads_the_profile_from_the_config():
    ea = _ea_dir({"profile": "assistant", "profile_version": 2})
    r = subprocess.run([sys.executable, str(DOCKER / "crontab.py"), "--ea-dir", str(ea),
                        "--private-dir", str(_private(ea)), "--log-dir", str(ea / "logs"),
                        "--extra", str(ea / "none")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "for the assistant mode" in r.stdout and "priority-check" in r.stdout
    # the old name without its marker had project rooms: it reads as collaborator
    old = _ea_dir({"profile": "assistant"})
    r = subprocess.run([sys.executable, str(DOCKER / "crontab.py"), "--ea-dir", str(old),
                        "--private-dir", str(_private(old)), "--log-dir", str(old / "logs"),
                        "--extra", str(old / "none")],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "for the collaborator mode" in r.stdout, r.stderr
    bad = _ea_dir({"profile": "everything"})
    r = subprocess.run([sys.executable, str(DOCKER / "crontab.py"), "--ea-dir", str(bad),
                        "--private-dir", str(_private(bad))],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "unknown profile" in r.stderr


def test_dockerfile_pins_its_downloads():
    text = (ROOT / "Dockerfile").read_text()
    base = re.search(r"^ARG PYTHON_IMAGE=(\S+)$", text, re.M)
    assert base and re.search(r"@sha256:[0-9a-f]{64}$", base.group(1)), "base image digest"
    for arg in ("CLAUDE_CODE_SHA256_X64", "CLAUDE_CODE_SHA256_ARM64",
                "SUPERCRONIC_SHA256_X64", "SUPERCRONIC_SHA256_ARM64"):
        assert re.search(rf"^ARG {arg}=[0-9a-f]{{64}}$", text, re.M), arg
    assert re.search(r"^ARG CLAUDE_CODE_VERSION=\d+\.\d+\.\d+$", text, re.M)
    assert re.search(r"^ARG SUPERCRONIC_VERSION=v\d+\.\d+\.\d+$", text, re.M)
    for path in ("/usr/local/bin/supercronic", "/tmp/claude", "/tmp/codex.tgz"):
        assert f'\n    echo "${{sum}}  {path}" | sha256sum -c -; \\\n' in text, path
    assert text.count("sha256sum") == 3 and "sha1sum" not in text
    assert "syntax=" not in text, "a syntax directive pulls a floating frontend image"
    assert not re.search(r"curl[^\n]*\|\s*(ba)?sh", text), "no piped installers"
    assert "pip install --no-deps -r /tmp/requirements.lock" in text


def test_dockerfile_provides_usr_bin_python3():
    """The host tools name /usr/bin/python3 (ea-doctor.py, run-plugin.sh,
    plugin_cards.py, the setup skill); the slim base image has only
    /usr/local/bin/python3, so the image links the name to the same
    interpreter rather than install a second one."""
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"ln -s\S* /usr/local/bin/python3 /usr/bin/python3", text), \
        "the Dockerfile must give /usr/bin/python3 to the image's interpreter"
    assert not re.search(r"apt-get install[^\n\\]*\bpython3\b", text), \
        "a Debian python3 would be a second interpreter without the pinned packages"


def test_compose_ports_images_and_profiles():
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = doc["services"]
    always = sorted(n for n, s in services.items() if not s.get("profiles"))
    assert always == ["init", "mediator", "scheduler"], always
    assert services["bot"]["profiles"] == ["assistant", "collaborator"]
    for name in ("agent", "owner", "signin"):
        assert services[name]["profiles"] == ["tools"], name
    ea_image = services["init"]["image"]
    for name, s in services.items():
        image = s.get("image", "")
        if image != ea_image:
            assert re.search(r"@sha256:[0-9a-f]{64}$", image), (name, image)
        for port in s.get("ports") or []:
            assert name == "bot" and str(port).startswith("127.0.0.1:"), (name, port)
    mounts = services["mediator"]["volumes"]
    assert "ea-data:/home/ea-bot/.ea" in mounts
    # One OWNER_USER value names the owner in the image and its home, so
    # the private volume's mount point follows it.
    assert "ea-private:/home/${OWNER_USER:-owner}/.ea-private" in mounts, mounts
    assert services["mediator"]["build"]["args"]["OWNER_USER"] == "${OWNER_USER:-owner}"
    assert "ea-bot-claude:/home/ea-bot/.claude" in mounts


def test_compose_settings_are_in_the_example():
    example = (DOCKER / "env.example").read_text()
    defined = set(re.findall(r"^([A-Z][A-Z0-9_]*)=", example, re.M))
    for path in (ROOT / "compose.yaml", DOCKER / "codex.yaml", TLS / "compose.caddy.yaml"):
        compose = path.read_text()
        used = set(re.findall(r"\$\{([A-Z][A-Z0-9_]*)", compose))
        used |= set(re.findall(r'environment: "([A-Z][A-Z0-9_]*)"', compose))
        assert used - {"EA_IMAGE"} <= defined, (path.name, sorted(used - defined))


def test_python_lock_is_exact_and_covers_the_top_level():
    def pins(path: Path) -> dict[str, str]:
        out = {}
        for ln in path.read_text().splitlines():
            if ln.strip() and not ln.startswith("#"):
                m = re.fullmatch(r"([A-Za-z0-9_.-]+)==([0-9A-Za-z.+-]+)", ln.strip())
                assert m, f"{path.name}: not an exact pin: {ln}"
                out[m.group(1).lower().replace("_", "-")] = m.group(2)
        return out
    lock = pins(DOCKER / "requirements.lock")
    top = pins(DOCKER / "requirements.top")
    for name, version in top.items():
        assert lock.get(name) == version, (name, version, lock.get(name))
    # the image keeps the Slack client whatever the chat: both host lists
    wanted = set()
    for req in ("requirements.txt", "requirements-slack.txt"):
        for ln in (ROOT / req).read_text().splitlines():
            m = re.match(r"([A-Za-z0-9_.-]+)", ln.strip())
            if m and not ln.startswith("#"):
                wanted.add(m.group(1).lower().replace("_", "-"))
    assert {"slack-bolt", "slack-sdk"} <= wanted
    assert wanted - {"pypdf"} <= set(top), sorted(wanted - set(top))


def test_the_lock_meets_every_floor_the_host_install_holds():
    """#874: the image runs no version the host install refuses: each
    non-optional line of the two requirement files has a lock entry at or
    above its floor."""
    sys.path.insert(0, str(ROOT / "scripts" / "install"))
    import install_plan as ip
    norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()  # noqa: E731
    lock = {norm(m.group(1)): m.group(2)
            for m in (re.match(r"^([A-Za-z0-9._-]+)==(\S+)", ln)
                      for ln in (DOCKER / "requirements.lock").read_text().splitlines()) if m}
    short = []
    for req in ("requirements.txt", "requirements-slack.txt"):
        for name, floor, optional in ip.requirement_lines((ROOT / req).read_text()):
            have = lock.get(norm(name))
            if optional:
                continue
            if have is None or (floor and ip.below(have, floor)):
                short.append((req, name, floor, have))
    assert not short, short


def test_shell_scripts_parse_and_new_files_have_no_dashes():
    for script in ("entrypoint.sh", "lock.sh"):
        r = subprocess.run(["bash", "-n", str(DOCKER / script)], capture_output=True, text=True)
        assert r.returncode == 0, (script, r.stderr)
    files = [ROOT / "Dockerfile", ROOT / "compose.yaml", ROOT / "compose.codex.yaml", ROOT / ".dockerignore",
             ROOT / "docs" / "docker.md", *sorted(p for p in DOCKER.iterdir() if p.is_file()),
             *sorted(p for p in TLS.iterdir() if p.is_file())]
    for f in files:
        text = f.read_text()
        assert "—" not in text and "–" not in text, f


def test_entrypoint_keeps_the_host_split():
    text = (DOCKER / "entrypoint.sh").read_text()
    assert 'setpriv --reuid="$OWNER_USER"' in text
    assert "setpriv --reuid=ea-bot --regid=ea" in text
    assert "owner-io.sh\" env" in text, "the owner's env comes from the host install's loader"
    assert 'runuser -u ea-bot -- python3 "$CODE_DIR/deploy/docker/prepare_ea_dir.py"' in text
    # root changes nothing in ea-bot space by name: no chown, chmod, install
    # or redirect on a path under ea-bot's home
    for ln in text.splitlines():
        code = ln.split("#", 1)[0]
        if re.search(r"\b(chown|chmod|install)\b|>\s*\"?\$", code):
            assert "$EA_DIR" not in code and "$EA_BOT_HOME" not in code, ln
    docker = (ROOT / "Dockerfile").read_text()
    assert "ALL=(ea-bot) NOPASSWD: ALL" in docker and "visudo -cf" in docker
    # ea-bot's processes see the same mediation setting as the owner's
    assert 'env_keep += "PYTHONPATH EA_CONTAINER EA_MAIL_MEDIATION"' in docker
    for path in ("$ea/auth", "$ea/state/mail-queue", "/home/ea-bot/.claude",
                 '"/home/$OWNER_USER/.ea-private"'):
        assert path in docker, path


def test_owner_roles_run_from_the_owner_copy():
    """The bot, the mediator and the scheduler run as the owner, who holds
    the tokens, so their command lines name /opt/ea-system (parent root)
    and never the tree in ea-bot's home, whose parent ea-bot owns and could
    rename aside to plant code (docs/security-model.md, owner services off the
    ea-bot tree). The overlay install, which legitimately names the
    ea-bot tree, lives in its own function, not in a role's command."""
    text = (DOCKER / "entrypoint.sh").read_text()
    assert 'CODE_DIR=/opt/ea-system' in text
    for role in ("bot", "health", "mediator", "scheduler", "owner"):
        body = _role(text, role)
        commands = "\n".join(ln.split("#", 1)[0] for ln in body.splitlines())
        for bad in ("/home/ea-bot", "$DEPLOY_DIR", "$EA_BOT_HOME", "ea-system"):
            assert bad not in commands, (role, bad, commands)
    for role in ("bot", "health", "mediator", "scheduler"):
        assert '"$CODE_DIR' in _role(text, role), role


def _shell_fn(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{\n") + 1
    return text[start:text.index("\n}\n", start) + 3]


def _role(text: str, name: str) -> str:
    start = text.index(f"\n    {name})\n")
    return text[start:text.index("\n        ;;\n", start)]


def test_entrypoint_renders_and_installs_the_overlay_as_the_right_users():
    text = (DOCKER / "entrypoint.sh").read_text()
    render = _shell_fn(text, "render_overlay")
    install = _shell_fn(text, "install_overlay")
    assert "runuser -u ea-bot -- " in render and "install_overlay.py\" render" in render
    assert 'setpriv --reuid="$OWNER_USER"' in install
    assert 'install_overlay.py" install --tree "$DEPLOY_DIR"' in install
    assert "runuser" not in install.split("render_overlay")[-1], "the owner installs, not ea-bot"
    init = _role(text, "init")
    assert init.index("prepare_volumes") < init.index("render_overlay")
    for role in ("bot", "agent", "owner"):
        body = _role(text, role)
        assert body.index("install_overlay") < body.index("cd "), role
    for role in ("mediator", "scheduler", "health"):
        assert "overlay" not in _role(text, role), role
    assert "CLAUDE.local.md" in (ROOT / ".dockerignore").read_text().splitlines()


def test_the_overlay_steps_write_the_tree_copy(tmp_path=None):
    """Run the entrypoint's install_overlay with runuser and setpriv
    stubbed to record the user and run the rest as this user. Makes its
    own temp dir, so the file's script runner can call it too."""
    tmp_path = Path(tmp_path or tempfile.mkdtemp(prefix="docker-overlay-"))
    text = (DOCKER / "entrypoint.sh").read_text()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "runuser").write_text('#!/bin/bash\necho "runuser $2" >> "$CALLS"\nshift 3\nexec "$@"\n')
    (bindir / "setpriv").write_text('#!/bin/bash\necho "setpriv $1" >> "$CALLS"\n'
                                    'while [ "$1" != env ]; do shift; done\nexec "$@"\n')
    for stub in bindir.iterdir():
        stub.chmod(0o755)
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "config" / "user-profile.json").write_text(json.dumps(
        {"name": "Test User", "email": "test@example.edu",
         "institution": {"name": "Example University", "domains": ["example.edu"]}}))
    tree = tmp_path / "tree"
    tree.mkdir(mode=0o755)
    tree.chmod(0o755)
    calls = tmp_path / "calls.log"
    script = ("set -euo pipefail\nlog() { printf '%s\\n' \"$*\" >&2; }\n"
              + _shell_fn(text, "render_overlay") + _shell_fn(text, "install_overlay")
              + "install_overlay\n")
    env = dict(os.environ, PATH=f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
               CALLS=str(calls), EA_DIR=str(ea), EA_BOT_HOME=str(tmp_path),
               OWNER_HOME=str(tmp_path), OWNER_USER="owner", CODE_DIR=str(ROOT),
               DEPLOY_DIR=str(tree), EA_PRIVATE_DIR=str(tmp_path / "no-private"))
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert calls.read_text().splitlines() == ["runuser ea-bot", "setpriv --reuid=owner"]
    rendered = (ea / "config" / "CLAUDE.install.md").read_text()
    assert "Test User" in rendered and "example.edu" in rendered
    assert (tree / "CLAUDE.local.md").read_text() == rendered


def _prepare_module():
    spec = importlib.util.spec_from_file_location("ea_docker_prepare", DOCKER / "prepare_ea_dir.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _volume_tree() -> tuple[Path, Path, Path]:
    base = Path(tempfile.mkdtemp(prefix="ea-test-docker-vol-"))
    ea, claude, code = base / ".ea", base / ".claude", base / "code"
    for d in (ea / "config", ea / "auth", claude, code / "config"):
        d.mkdir(parents=True)
    (code / "config" / "ea-config.json").write_text(json.dumps({"profile": "assistant", "x": 1}))
    (code / "config" / "vip_senders.txt").write_text("# none\n")
    return ea, claude, code


def test_prepare_fills_a_new_volume():
    prep = _prepare_module()
    ea, claude, code = _volume_tree()
    prep.prepare(ea, claude, code, "reviewer", True)
    cfg = json.loads((ea / "config" / "ea-config.json").read_text())
    assert cfg["profile"] == "reviewer" and cfg["profile_version"] == 2 and cfg["x"] == 1
    assert cfg["mail_mediation"] == {"enabled": True}
    assert (ea / "config" / "vip_senders.txt").read_text() == "# none\n"
    assert oct((ea / "config" / "vip_senders.txt").stat().st_mode & 0o777) == "0o640"
    for d in prep.SHARED_DIRS:
        assert (ea / d).is_dir(), d
    assert (ea / "state" / "mail-queue").is_dir()
    settings = json.loads((claude / "settings.json").read_text())
    assert settings["env"]["DISABLE_AUTOUPDATER"] == "1"
    assert oct((claude / "settings.json").stat().st_mode & 0o777) == "0o600"


def test_prepare_maps_an_old_profile_name():
    prep = _prepare_module()
    ea, claude, code = _volume_tree()
    prep.prepare(ea, claude, code, "review-only", False)
    cfg = json.loads((ea / "config" / "ea-config.json").read_text())
    assert (cfg["profile"], cfg["profile_version"], cfg["drafting"]) == ("reviewer", 2, False)


def test_prepare_keeps_an_existing_config():
    prep = _prepare_module()
    ea, claude, code = _volume_tree()
    (ea / "config" / "ea-config.json").write_text(json.dumps({"profile": "assistant"}))
    (claude / "settings.json").write_text('{"model": "mine"}\n')
    (ea / "auth" / "mediation-disabled").write_text("")
    prep.prepare(ea, claude, code, "reviewer", True)
    cfg = json.loads((ea / "config" / "ea-config.json").read_text())
    assert cfg == {"profile": "assistant"}, "existing profile kept, rollback file respected"
    assert (claude / "settings.json").read_text() == '{"model": "mine"}\n'
    (ea / "auth" / "mediation-disabled").unlink()
    prep.prepare(ea, claude, code, None, False)
    assert "mail_mediation" not in json.loads((ea / "config" / "ea-config.json").read_text())


def test_prepare_never_writes_through_a_planted_link():
    prep = _prepare_module()
    ea, claude, code = _volume_tree()
    target = ea.parent / "outside.txt"
    target.write_text("untouched\n")
    (ea / "config" / "vip_senders.txt").symlink_to(target)
    prep.prepare(ea, claude, code, "email", False)
    assert target.read_text() == "untouched\n"
    assert (ea / "config" / "vip_senders.txt").is_symlink()


def test_adopt_file_keeps_the_content():
    prep = _prepare_module()
    ea, _claude, _code = _volume_tree()
    f = ea / "config" / "user-profile.json"
    f.write_text('{"name": "A"}\n')
    f.chmod(0o644)
    prep.adopt_file(f, 0o640)
    assert f.read_text() == '{"name": "A"}\n'
    assert oct(f.stat().st_mode & 0o777) == "0o640"
    assert not list(f.parent.glob(".*.adopt"))


def test_compose_setup_service_runs_the_role_once_with_a_terminal():
    """`docker compose run --rm setup` is the first configuration: its own
    profile keeps it out of `up`, a terminal carries the questions and the
    logins, the three volumes take what it writes, and the host's network
    lets a confidential-client redirect to localhost:8400 reach it."""
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / "compose.yaml").read_text())
    s = doc["services"]["setup"]
    assert s["profiles"] == ["setup"]
    assert s["entrypoint"] == ["/usr/local/bin/ea-entrypoint", "setup"]
    assert s["command"] == []
    assert s["stdin_open"] is True and s["tty"] is True
    for mount in ("ea-data:/home/ea-bot/.ea",
                  "ea-private:/home/${OWNER_USER:-owner}/.ea-private",
                  "ea-bot-claude:/home/ea-bot/.claude"):
        assert mount in s["volumes"], mount
    assert s["network_mode"] == "host"
    assert "init" in s["depends_on"]
    assert "restart" not in s


def test_entrypoint_setup_role_runs_the_phases_as_ea_bot_in_order():
    """The config phases run as ea-bot in its deployed tree, in the order a
    full scripts/install/user_init.py run asks them; auth, tone, push and summary are not
    among them (the role's own steps, the owner's push, nothing). The
    owner's push phase names no ea-bot step."""
    text = (DOCKER / "entrypoint.sh").read_text()
    assert 'setup_role "$@"' in _role(text, "setup")
    sys.path.insert(0, str(ROOT / "scripts" / "install"))
    import user_init
    m = re.search(r'^SETUP_PHASES="([^"]+)"$', text, re.M)
    assert m, "the entrypoint lists the phases in SETUP_PHASES"
    listed = m.group(1).split()
    assert set(listed) <= set(user_init.ALL_PHASES), set(listed) - set(user_init.ALL_PHASES)
    assert listed == [p for p in user_init.ALL_PHASES if p in listed], "a full run's order"
    for must in ("identity", "scheduling", "inbox", "autonomy", "groups", "deadlines",
                 "style", "sorting", "reimbursement", "vip"):
        assert must in listed, must
    for absent in ("auth", "tone", "push", "summary", "state"):
        assert absent not in listed, absent
    ea_bot = _shell_fn(text, "run_as_ea_bot")
    assert "setpriv --reuid=ea-bot --regid=ea --init-groups" in ea_bot
    assert "umask 027" in ea_bot and 'cd "$1"' in ea_bot and '"$DEPLOY_DIR"' in ea_bot
    phases = _shell_fn(text, "setup_config_phases")
    assert ('run_as_ea_bot python3 "$DEPLOY_DIR/scripts/install/user_init.py" "${SETUP_PHASE_ARGS[@]}" '
            '--phase "$phase"') in phases
    assert "for phase in $SETUP_PHASES; do" in phases
    state = _shell_fn(text, "setup_state_phase")
    assert 'run_as_ea_bot python3 "$DEPLOY_DIR/scripts/install/user_init.py"' in state and "--phase state" in state
    assert '"${SETUP_CHAT_ARGS[@]}"' in state, "the web chat block rides on the state phase"
    push = _shell_fn(text, "setup_push_phase")
    assert 'run_as_owner python3 "$CODE_DIR/scripts/install/user_init.py"' in push and "--phase push" in push
    assert "ea_bot" not in push and "ea-bot" not in push


def test_entrypoint_setup_role_writes_env_as_ea_bot_0640_and_secrets_as_owner_0600():
    text = (DOCKER / "entrypoint.sh").read_text()
    env = _shell_fn(text, "write_ea_env")
    assert "run_as_ea_bot python3" in env and "env_file.py" in env
    assert '--path "$EA_DIR/.env" --mode 0640' in env
    assert "run_as_owner" not in env
    secret = _shell_fn(text, "write_owner_secret")
    assert "run_as_owner python3" in secret and "env_file.py" in secret
    assert '--path "$PRIV_DIR/secrets.env" --mode 0600' in secret
    assert "ea_bot" not in secret
    # the secret travels on stdin, never in an argument
    assert "printf '%s\\n' \"$2\" | jq -R" in secret
    graph = _shell_fn(text, "setup_graph_env")
    assert "write_owner_secret GRAPH_CLIENT_SECRET" in graph and "write_ea_env" in graph
    for key in ("GRAPH_AUTH_METHOD", "GRAPH_CLIENT_ID", "GRAPH_AUTHORITY", "GRAPH_REDIRECT_URI"):
        assert key in graph, key
    # ea-bot's copy of the answers has no secret in it
    m = re.search(r"^SETUP_SECRET_KEYS='(\[.*\])'$", text, re.M)
    assert m, "SETUP_SECRET_KEYS names the answer keys ea-bot never reads"
    keys = json.loads(m.group(1))
    for key in ("graph-client-secret", "slack-bot-token", "slack-app-token"):
        assert key in keys, key
    copy = _shell_fn(text, "setup_answers_copy")
    assert "delpaths" in copy and "$SETUP_SECRET_KEYS" in copy
    chat = _shell_fn(text, "setup_chat_env")
    assert "setup_has_chat || return 0" in chat, "chat values only with chat"
    has_chat = _shell_fn(text, "setup_has_chat")
    assert "assistant" in has_chat and "collaborator" in has_chat
    for key in ("EA_SLACK_CHANNEL_ID", "EA_SLACK_CHANNEL_NAME", "EA_SLACK_OWNER_ID",
                "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "--chat web"):
        assert key in chat, key


def test_entrypoint_setup_role_logs_in_as_the_right_users_and_ends_with_the_doctor():
    text = (DOCKER / "entrypoint.sh").read_text()
    login = _shell_fn(text, "setup_claude_login")
    assert "run_as_ea_bot claude auth login" in login
    assert "run_as_ea_bot claude setup-token" in login
    assert "run_as_owner" not in login
    assert 'if [ -n "$SETUP_ANSWERS" ]' in login, "--answers skips the login"
    graph = _shell_fn(text, "setup_graph_signin")
    assert 'run_as_owner_with_env python3 "$CODE_DIR/preprocessor/graph_client.py"' in graph
    assert "ea_bot" not in graph
    doctor = _shell_fn(text, "setup_doctor")
    assert 'run_as_owner_with_env python3 "$CODE_DIR/scripts/ea-doctor.py"' in doctor
    assert '--profile "$SETUP_PROFILE" --expect-missing "$expect"' in doctor
    assert 'expect="EA-Managed calendar"' in doctor
    assert "ea-bot: Claude login" in doctor and "auth: msal_token_cache.json" in doctor
    role = _shell_fn(text, "setup_role")
    order = ["prepare_volumes", "setup_answers_copy", "setup_ai_question", "setup_config_phases", "setup_graph_env",
             "setup_chat_env", "setup_state_phase", "setup_push_phase", "setup_claude_login",
             "setup_codex_login", "setup_ai_routing", "setup_graph_signin", "setup_tone_phase", "setup_google_signin", "install_overlay",
             "setup_doctor"]
    positions = [role.index(step) for step in order]
    assert positions == sorted(positions), "the role's steps run in the documented order"
    assert role.rstrip().endswith("setup_doctor\n}"), "the doctor's status is the role's"
    assert '[ ! -t 0 ]' in role, "without --answers the role needs a terminal"


def test_entrypoint_setup_role_reads_tone_as_the_owner_and_writes_it_as_ea_bot():
    """The owner holds the mail token, so it computes the style baseline to
    a file; ea-bot writes that file into its own config."""
    text = (DOCKER / "entrypoint.sh").read_text()
    tone = _shell_fn(text, "setup_tone_phase")
    assert '[ "$SETUP_GRAPH_SIGNED_IN" = 1 ] || return 0' in tone, "no token, no tone"
    assert ('run_as_owner_with_env python3 "$CODE_DIR/scripts/install/user_init.py" "${SETUP_PHASE_ARGS[@]}"'
            in tone)
    assert '--phase tone --out "$dir/baseline.json"' in tone
    assert 'chown "$OWNER_USER" "$dir"' in tone and 'rm -rf "$dir"' in tone
    assert "run_as_ea_bot sh -c" in tone
    assert '"$EA_DIR/config/writing-style-baseline.json" < "$dir/baseline.json"' in tone
    assert tone.index("run_as_owner_with_env") < tone.index("run_as_ea_bot")


def test_docker_smoke_runs_the_setup_role_with_the_answers_file():
    smoke = ROOT / "tests" / "install" / "docker-smoke.sh"
    r = subprocess.run(["bash", "-n", str(smoke)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    text = smoke.read_text()
    assert '"$IMAGE" setup --answers /answers.json' in text
    assert "answers-reviewer.json" in text
    for mount in (":/home/ea-bot/.ea", "/.ea-private", ":/home/ea-bot/.claude",
                  '"$ANSWERS:/answers.json:ro"'):
        assert mount in text, mount
    assert "docker volume create" in text and "docker volume rm" in text
    assert "trap cleanup EXIT" in text
    assert "no unexpected FAIL" in text, "the doctor's verdict decides"
    # the host path it ran before is still there
    assert "tests/install/smoke.sh" in text and "useradd" in text


def _env_file_module():
    spec = importlib.util.spec_from_file_location("ea_docker_env_file", DOCKER / "env_file.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_env_file_merges_in_place_sets_the_mode_and_refuses_a_link():
    ef = _env_file_module()
    d = Path(tempfile.mkdtemp(prefix="ea-test-docker-env-"))
    p = d / ".env"
    p.write_text("# note\nGRAPH_CLIENT_ID=old\nEA_MODEL=x\n")
    ef.write(p, {"GRAPH_CLIENT_ID": "new", "GRAPH_AUTH_METHOD": "device_code"}, 0o640)
    assert p.read_text() == "# note\nGRAPH_CLIENT_ID=new\nEA_MODEL=x\nGRAPH_AUTH_METHOD=device_code\n"
    assert oct(p.stat().st_mode & 0o777) == "0o640"
    r = subprocess.run([sys.executable, str(DOCKER / "env_file.py"), "--path", str(p),
                        "--mode", "0600"], input='{"EA_MODEL": "y"}', capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr
    assert "EA_MODEL=y" in p.read_text() and oct(p.stat().st_mode & 0o777) == "0o600"
    new = d / "sub" / "secrets.env"
    ef.write(new, {"GRAPH_CLIENT_SECRET": "s"}, 0o600)
    assert new.read_text() == "GRAPH_CLIENT_SECRET=s\n"
    assert oct(new.stat().st_mode & 0o777) == "0o600"
    target = d / "target"
    target.write_text("untouched\n")
    link = d / "link"
    link.symlink_to(target)
    with pytest.raises(OSError):
        ef.write(link, {"A": "b"}, 0o600)
    assert target.read_text() == "untouched\n"
    for bad in ({"bad key": "x"}, {"A": "x\ny"}):
        with pytest.raises(SystemExit):
            ef.write(p, bad, 0o600)


def test_docs_say_what_setup_asks_and_how_its_network_works():
    """docs/docker.md says the setup role runs the tone phase (it does,
    after the mail sign-in) and that setup and signin need host
    networking, which Docker Desktop turns on only by a setting, with the
    device-code flow as the way around it."""
    docs = (ROOT / "docs" / "docker.md").read_text()
    entry = (DOCKER / "entrypoint.sh").read_text()
    compose = (ROOT / "compose.yaml").read_text()
    assert "setup_tone_phase\n" in entry and "`tone` is not asked" not in docs
    assert "The tone phase" in docs
    assert compose.count("network_mode: host") == 2, "setup and signin"
    assert "network_mode: host" in docs and "Enable host networking" in docs
    assert "device_code" in docs[docs.index("network_mode: host"):][:900]


def _docker_module(name: str):
    spec = importlib.util.spec_from_file_location(f"ea_docker_{name}", DOCKER / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _private_dir() -> Path:
    """A scratch private directory of this user's, mode 0700, as the
    ea-private volume holds it."""
    priv = Path(tempfile.mkdtemp(prefix="ea-test-docker-chat-")) / "private"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    return priv


def _mode(path: Path) -> int:
    return path.lstat().st_mode & 0o777


def test_compose_bot_publishes_the_web_chat_on_loopback_and_checks_its_health():
    """The bot's web chat port goes to the host's loopback only, as
    WEBCHAT_PORT, and to the compose network; the health check runs the
    entrypoint's role; every EA service gets the public address (the
    setup role seeds it) and the container flag (the doctor's wording)."""
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / "compose.yaml").read_text())
    bot = doc["services"]["bot"]
    assert bot["ports"] == ["127.0.0.1:${WEBCHAT_PORT:-8470}:8470"]
    assert [str(p) for p in bot["expose"]] == ["8470"]
    hc = bot["healthcheck"]
    assert hc["test"] == ["CMD", "/usr/local/bin/ea-entrypoint", "health"]
    for key in ("interval", "timeout", "retries", "start_period"):
        assert key in hc, key
    for name in ("setup", "bot", "owner", "scheduler"):
        env = doc["services"][name]["environment"]
        assert env["WEBCHAT_PUBLIC_URL"] == "${WEBCHAT_PUBLIC_URL:-}", name
        assert env["EA_CONTAINER"] == "docker", name
    seed = _docker_module("chat_seed")
    assert (seed.WEB_BIND, seed.WEB_PORT) == ("0.0.0.0", 8470), "the port compose publishes"


def test_chat_seed_writes_the_web_block_with_the_header_off():
    """The seed, as the owner: the web chat alone, bound to the container's
    interfaces on the port compose publishes, public_url from
    WEBCHAT_PUBLIC_URL with the base path, the identity header off, in a
    0600 chat.json. The bot reads it so."""
    priv = _private_dir()
    env = dict(os.environ, EA_PRIVATE_DIR=str(priv), WEBCHAT_PUBLIC_URL="https://chat.example.test")

    def seed(*args, env=env, stdin=None):
        return subprocess.run([sys.executable, str(DOCKER / "chat_seed.py"), *args], env=env,
                              input=stdin, capture_output=True, text=True)

    r = seed("web")
    assert r.returncode == 0, r.stderr
    path = priv / "chat.json"
    assert _mode(path) == 0o600 and _mode(priv) == 0o700
    block = json.loads(path.read_text())
    assert block["frontend"] == "web" and block["shadow"] == ""
    assert block["web"] == {"bind": "0.0.0.0", "port": 8470, "base_path": "/chat",
                            "public_url": "https://chat.example.test/chat",
                            "trust_tailscale_header": False, "peer_connections": 0}

    import ea_config
    from chat.web_frontend import WebFrontend
    web = ea_config.chat_from_block(block)["web"]
    fe = WebFrontend.from_config(web, store_path=priv / "webchat.sqlite", trusted_config=True)
    assert fe.trust_tailscale_header is False, "no tailscaled in the stack: the token signs in"
    assert fe.peer_connections == 0, "every proxied request comes from the proxy's address"
    assert (fe.bind, fe.port, fe.base_path) == ("0.0.0.0", 8470, "/chat")
    assert fe.loopback_url() == "http://127.0.0.1:8470/chat", "the relay client stays on loopback"
    assert fe.pair_token_file == priv / "webchat-pair.token"
    assert fe.public_origin() == ("https", "chat.example.test", 443)
    # a proxy passes the public Host; one that names the bot's service is misdirected
    assert fe.host_allowed("chat.example.test") and not fe.host_allowed("bot:8470")

    # a later run keeps every other key, and with no address the one there
    block["web"]["notify"] = {"personal": {"channel": "dm"}}
    path.write_text(json.dumps(block))
    r = seed("web", env=dict(env, WEBCHAT_PUBLIC_URL=""))
    assert r.returncode == 0, r.stderr
    web = json.loads(path.read_text())["web"]
    assert web["public_url"] == "https://chat.example.test/chat"
    assert web["notify"] == {"personal": {"channel": "dm"}}
    r = seed("web", "--public-url", "https://other.example.test/tacitus/")
    web = json.loads(path.read_text())["web"]
    assert (web["public_url"], web["base_path"]) == ("https://other.example.test/tacitus",
                                                     "/tacitus")

    # the relay block (docs/webchat-relay.md, Config), and its removal
    install = "abcdefghijklmnopqrstuvwxyz"
    r = seed("relay", "--url", "https://relay.example.test/", "--install-id", install)
    assert r.returncode == 0, r.stderr
    relay = json.loads(path.read_text())["web"]["relay"]
    assert relay == {"url": "https://relay.example.test", "install_id": install}
    assert seed("relay", "--url", "http://relay.example.test").returncode == 2
    assert seed("relay", "--off").returncode == 0
    assert "relay" not in json.loads(path.read_text())["web"]
    assert _mode(path) == 0o600

    # refused: an address that is not one, a link planted at chat.json, a
    # private directory that is not a directory of this user's
    for bad in ("ftp://chat.example.test/chat", "https://chat.example.test/chat?x=1",
                "https://someone@chat.example.test/chat", "chat.example.test"):
        assert seed("web", "--public-url", bad).returncode == 2, bad
    path.unlink()
    target = priv.parent / "elsewhere.json"
    target.write_text("{}")
    path.symlink_to(target)
    assert seed("web").returncode == 1
    assert target.read_text() == "{}"
    path.unlink()
    r = seed("web", env=dict(env, EA_PRIVATE_DIR=str(target)))
    assert r.returncode != 0 and "run it as the owner" in r.stderr
    # the whole block from stdin, for Slack
    r = seed("write", stdin=json.dumps({"frontend": "slack"}))
    assert r.returncode == 0, r.stderr
    assert json.loads(path.read_text())["frontend"] == "slack" and _mode(path) == 0o600


def test_chat_seed_shadow_keeps_the_primary():
    seed = _docker_module("chat_seed")
    slack = {"frontend": "slack", "kept": {"any": "key"}}
    block = seed.chat_block(slack, "https://chat.example.test/chat", shadow=True)
    assert block["frontend"] == "slack" and block["shadow"] == "web"
    assert block["kept"] == slack["kept"] and block["web"]["trust_tailscale_header"] is False
    with pytest.raises(ValueError):
        seed.chat_block({}, "https://chat.example.test/chat", shadow=True)
    assert seed.check_public_url("https://h.example.test") == ("https://h.example.test/chat",
                                                               "/chat")


def test_entrypoint_seeds_the_web_chat_as_the_owner():
    """The setup role offers the web chat first, takes its address from
    WEBCHAT_PUBLIC_URL unless typed, and writes chat.json as the owner
    through the seed; ea-bot's copy only names the platform."""
    text = (DOCKER / "entrypoint.sh").read_text()
    chat = _shell_fn(text, "setup_chat_env")
    assert 'ask chat-frontend "Chat platform: web or slack" web' in chat
    assert "ask webchat-public-url" in chat and '"${WEBCHAT_PUBLIC_URL:-}"' in chat
    assert 'write_owner_web_chat "$url"' in chat and "SETUP_CHAT_ARGS=(--chat web)" in chat
    # the template's block names the web chat, so Slack is written over it
    assert "SETUP_CHAT_ARGS=(--chat slack)" in chat
    assert "webchat-pair.token" in chat, "the role says how to read the token"
    web = _shell_fn(text, "write_owner_web_chat")
    assert 'run_as_owner python3 "$CODE_DIR/deploy/docker/chat_seed.py" web --public-url "$1"' in web
    assert "ea_bot" not in web
    health = _role(text, "health")
    assert 'as_owner python3 "$CODE_DIR/deploy/docker/healthcheck.py"' in health


def test_entrypoint_keeps_the_private_volume_0700_with_the_chat_files_0600():
    """Run the entrypoint's prepare_private_volume with chown stubbed (the
    test is not root): the directory ends 0700 and the chat settings, the
    pairing token and the relay key 0600, and a symlink is left as it is.
    The owner can change any name in the volume, so no step follows a
    link: chown is always -h, and find picks what chmod changes."""
    tmp = Path(tempfile.mkdtemp(prefix="docker-private-"))
    bindir = tmp / "bin"
    bindir.mkdir()
    (bindir / "chown").write_text('#!/bin/bash\necho "chown $*" >> "$CALLS"\n')
    for stub in bindir.iterdir():
        stub.chmod(0o755)
    priv = tmp / "private"
    priv.mkdir()
    priv.chmod(0o755)
    names = ("chat.json", "webchat-pair.token", "webchat-relay.json", "secrets.env")
    for name in names:
        (priv / name).write_text("x\n")
        (priv / name).chmod(0o644)
    outside = tmp / "outside"
    outside.write_text("x\n")
    outside.chmod(0o644)
    (priv / "bot.env").symlink_to(outside)
    calls = tmp / "calls.log"
    calls.write_text("")
    text = (DOCKER / "entrypoint.sh").read_text()
    script = "set -euo pipefail\n" + _shell_fn(text, "prepare_private_volume") + "prepare_private_volume\n"
    env = dict(os.environ, PATH=f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
               CALLS=str(calls), PRIV_DIR=str(priv), OWNER_USER="owner")
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert _mode(priv) == 0o700 and _mode(priv / "logs") == 0o700
    chowns = calls.read_text().splitlines()
    assert chowns and all(c.startswith("chown -h owner:owner ") for c in chowns), chowns
    for name in names:
        assert _mode(priv / name) == 0o600, name
        assert any(f" {priv / name}" in c for c in chowns), name
    assert any(c.endswith(f" {priv / 'logs'}") or f" {priv / 'logs'} " in c for c in chowns)
    assert _mode(outside) == 0o644 and "bot.env" not in calls.read_text()
    assert 'prepare_private_volume' in _shell_fn(text, "prepare_volumes")
    fn = _shell_fn(text, "prepare_private_volume")
    code = "\n".join(ln.split("#", 1)[0] for ln in fn.splitlines())
    assert "install " not in code and "chown -h" in code and code.count("find ") == 3

    # a link at logs, at a settings name, or the volume's directory itself is never followed
    calls.write_text("")
    victim_dir = tmp / "victim-dir"
    victim_dir.mkdir()
    victim_dir.chmod(0o755)
    shutil.rmtree(priv / "logs")
    (priv / "logs").symlink_to(victim_dir)
    (priv / "chat.json").unlink()
    (priv / "chat.json").symlink_to(outside)
    r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert _mode(victim_dir) == 0o755 and _mode(outside) == 0o644
    assert "logs" not in calls.read_text() and "chat.json" not in calls.read_text()
    calls.write_text("")
    linked = tmp / "linked-private"
    linked.symlink_to(victim_dir)
    r = subprocess.run(["bash", "-c", script], env=dict(env, PRIV_DIR=str(linked)),
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert _mode(victim_dir) == 0o755 and calls.read_text() == ""


def test_healthcheck_wants_the_apis_401_from_the_web_chat():
    hc = _docker_module("healthcheck")
    assert hc.probe_url({"bind": "0.0.0.0", "port": 8470, "base_path": "/chat"}) == (
        "http://127.0.0.1:8470/chat/api/me", "127.0.0.1:8470")
    assert hc.probe_url({"bind": "::", "port": 9, "base_path": ""})[0] == "http://[::1]:9/api/me"
    from chat.web_frontend import WebFrontend
    priv = _private_dir()
    fe = WebFrontend({"bind": "127.0.0.1", "port": 0, "base_path": "/chat",
                      "public_url": "https://chat.example.test/chat",
                      "trust_tailscale_header": False},
                     store_path=priv / "webchat.sqlite", trusted_config=True)
    fe.poll_s = 0.05
    fe.start()
    try:
        ok, line = hc.check({"bind": "0.0.0.0", "port": fe.port, "base_path": "/chat"})
        assert ok, line
        assert "owner check on" in line
        assert _mode(priv / "webchat.sqlite") == 0o600 and _mode(priv / "webchat-pair.token") == 0o600
        ok, line = hc.check({"bind": "0.0.0.0", "port": fe.port, "base_path": "/other"})
        assert not ok and "404" in line
    finally:
        fe.stop()
    ok, line = hc.check({"bind": "127.0.0.1", "port": fe.port, "base_path": "/chat"}, timeout=2)
    assert not ok and "does not answer" in line


def test_healthcheck_passes_a_block_without_the_web_chat():
    """Run as a process that is not the owner's (the test), the check reads
    ea-config.json: no web chat passes; a web chat from there fails, since
    the bot serves none from it."""
    base = Path(tempfile.mkdtemp(prefix="ea-test-docker-health-"))
    ea = base / "ea"
    (ea / "config").mkdir(parents=True)
    env = dict(os.environ, EA_DIR=str(ea), EA_PRIVATE_DIR=str(base / "none"))
    cfg = ea / "config" / "ea-config.json"
    for block, rc, words in (({"frontend": "slack"}, 0, "no web chat"),
                             ({"frontend": "web"}, 1, "owner-private chat.json")):
        cfg.write_text(json.dumps({"chat": block}))
        r = subprocess.run([sys.executable, str(DOCKER / "healthcheck.py")], env=env,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == rc, (block, r.stdout, r.stderr)
        assert words in r.stdout, r.stdout


def test_caddy_example_is_pinned_and_passes_the_request_as_sent():
    """deploy/docker/webchat-tls/: the image by digest, on the assistant
    profile with the bot, its Caddyfile path relative to compose.yaml's
    directory, and a Caddyfile that proxies to bot:8470 without rewriting
    the Host or the path and streams the events."""
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((TLS / "compose.caddy.yaml").read_text())
    svc = doc["services"]["webchat-tls"]
    assert re.search(r"@sha256:[0-9a-f]{64}$", svc["image"]), svc["image"]
    assert svc["profiles"] == ["assistant", "collaborator"] and "bot" in svc["depends_on"]
    assert svc["environment"]["WEBCHAT_HOST"].startswith("${WEBCHAT_HOST:?")
    mount = next(v for v in svc["volumes"] if "Caddyfile" in v)
    assert (ROOT / mount.split(":")[0]).resolve() == (TLS / "Caddyfile").resolve()
    assert mount.endswith(":ro")
    assert "webchat-tls" in doc["volumes"]
    caddy = (TLS / "Caddyfile").read_text()
    code = "\n".join(ln.split("#", 1)[0] for ln in caddy.splitlines())
    assert "{$WEBCHAT_HOST} {" in code
    assert "reverse_proxy bot:8470" in code and "flush_interval -1" in code
    for bad in ("strip_prefix", "handle_path", "rewrite"):
        assert bad not in code, bad
    # header_up only removes the headers that only the bot's own parts set
    ups = [ln.split() for ln in code.splitlines() if "header_up" in ln]
    assert sorted(u[1] for u in ups) == ["-Tailscale-User-Login", "-X-Tacitus-Relay",
                                         "-X-Tacitus-Relay-Cards"], ups
    assert all(len(u) == 2 for u in ups), "a removal, never a value"
    # the narrowing blocks are there for the owner to turn on
    assert "remote_ip" in caddy and "client_auth" in caddy and "whole internet" in caddy
    assert all(port.startswith("${WEBCHAT_TLS_BIND:-0.0.0.0}:") for port in svc["ports"]), svc["ports"]
    assert "compose.override.yaml" in (ROOT / ".gitignore").read_text().splitlines()
    assert "compose.override.yaml" in (ROOT / ".dockerignore").read_text().splitlines()


def test_docs_say_how_to_pair_and_put_tls_in_front():
    docs = (ROOT / "docs" / "docker.md").read_text()
    start = docs.index("## Web chat")
    web = docs[start:docs.index("\n## ", start + 1)]
    for must in ("WEBCHAT_PUBLIC_URL", "WEBCHAT_PORT", "WEBCHAT_HOST",
                 '"trust_tailscale_header": false', "webchat-pair.token",
                 "cp deploy/docker/webchat-tls/compose.caddy.yaml compose.override.yaml",
                 "proxy_set_header Host $http_host", "chat_seed.py web", "chat_seed.py relay",
                 "webchat-relay.py init", "relay: connected", "healthy", "0700", "0600",
                 "whole internet", "WEBCHAT_TLS_BIND", "remote_ip", "client_auth",
                 "limit_req", "limit_conn", '"peer_connections": 0',
                 'proxy_set_header X-Tacitus-Relay ""'):
        assert must in web, must
    example = (DOCKER / "env.example").read_text()
    assert "WEBCHAT_PUBLIC_URL=" in example and "WEBCHAT_PORT=8470" in example


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
