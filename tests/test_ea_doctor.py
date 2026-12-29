#!/usr/bin/env python3
"""scripts/ea-doctor.py: the install checklist as code, read-only.

Runs it in --ci mode (templates only) so the wall proves the checklist
itself runs anywhere, and drives the live checks against a scratch
EA_DIR to prove a bare directory is reported as the misses it has, with
a fix on each, and that nothing is written.

Usage:
    python3 tests/test_ea_doctor.py
"""
from __future__ import annotations

import json
import os
import pwd
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DOCTOR = REPO / "scripts" / "ea-doctor.py"


def _run(*args, ea_dir=None, private_dir=None, env_extra=None):
    env = dict(os.environ)
    env.update(env_extra or {})
    if ea_dir:
        env["EA_DIR"] = str(ea_dir)
    # never the host's real private dir
    env["EA_PRIVATE_DIR"] = str(private_dir or tempfile.mkdtemp(prefix="ea-doctor-private-"))
    return subprocess.run([sys.executable, str(DOCTOR), *args], capture_output=True,
                          text=True, env=env, timeout=120)


def test_ci_mode_checks_only_the_repo_and_passes():
    r = _run("--ci", "--json")
    assert r.returncode == 0, r.stdout + r.stderr
    doc = json.loads(r.stdout)
    names = {x["name"] for x in doc["results"]}
    assert "template: config/user-profile.json" in names
    assert "template: config/ea-channels.json" in names
    assert not any(n.startswith(("service:", "slack:", "env:", "ea-bot")) for n in names), names
    assert doc["fail"] == 0


def test_every_required_template_is_in_the_repo_and_documented():
    sys.path.insert(0, str(REPO / "scripts"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    setup = (REPO / "docs/SETUP.md").read_text()
    for name in mod.REQUIRED_CONFIG:
        assert (REPO / "config" / name).exists(), name
        assert name in setup, f"docs/SETUP.md never mentions {name}"
    for scope in mod.REQUIRED_SLACK_SCOPES:
        assert f"`{scope}`" in setup, f"docs/SETUP.md does not list the Slack scope {scope}"
    for key in mod.REQUIRED_ENV + mod.REQUIRED_SECRETS:
        assert key in setup, f"docs/SETUP.md does not mention {key}"


def test_a_bare_ea_dir_reports_misses_with_fixes_and_writes_nothing():
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d = Path(td)
        before = sorted(p.name for p in d.iterdir())
        r = _run("--json", ea_dir=d)
        assert r.returncode == 1, "a bare directory must FAIL"
        doc = json.loads(r.stdout)
        fails = {x["name"]: x for x in doc["results"] if x["status"] == "FAIL"}
        for name in ("config: user-profile.json", "~/.ea/.env", "secret: SLACK_BOT_TOKEN",
                     "auth: msal_token_cache.json"):
            assert name in fails, (name, sorted(fails))
            assert fails[name]["fix"], f"{name} has no fix line"
        assert sorted(p.name for p in d.iterdir()) == before, "the doctor wrote into EA_DIR"


def test_an_optional_setting_at_its_default_is_info_not_a_warning():
    """#923: an unset optional env name and an absent optional config file
    are info rows; the warn count, the closing line and the JSON keep them
    apart; a real warning stays a warning."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d = Path(td)
        r = _run("--json", "--profile", "assistant", ea_dir=d)
        doc = json.loads(r.stdout)
        rows = {x["name"]: x for x in doc["results"]}
        optional = [x for n, x in rows.items() if n.startswith(("env (optional)", "config (optional)"))]
        assert optional and all(x["status"] == "INFO" and not x["fix"] for x in optional), optional
        assert not [x for x in doc["results"] if x["status"] == "WARN" and "(optional)" in x["name"]
                    and x["detail"] in ("unset; default applies", "absent; defaults apply")]
        assert doc["info"] == sum(x["status"] == "INFO" for x in doc["results"]) >= len(optional)
        assert doc["pass"] + doc["warn"] + doc["fail"] + doc["info"] == len(doc["results"])
        text = _run("--profile", "assistant", ea_dir=d).stdout
        assert any(ln.startswith("[ info ] env (optional): ") for ln in text.splitlines()), text
        assert f", {doc['info']} info" in text and "[ warn ] env (optional)" not in text
        # the real misses still FAIL, the real warnings still WARN
        assert rows["config: user-profile.json"]["status"] == "FAIL"


def test_private_dir_stores_and_webhooks_are_checked():
    """The private dir must be 0700 and the owner's; a click-time store
    left in ~/.ea/state is a warning; the webhook file must be in the
    private dir, and a copy left in ~/.ea/config is a warning."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d, priv = Path(td) / "ea", Path(td) / "private"
        (d / "state").mkdir(parents=True)
        (d / "config").mkdir()
        priv.mkdir(mode=0o700)
        (d / "state" / "button-payloads.json").write_text("{}")
        (d / "config" / "slack_webhooks.json").write_text("{}")
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        assert res["private dir"]["status"] == "PASS", res["private dir"]
        assert res["private store: button-payloads.json"]["status"] == "WARN"
        assert res["private store: draft-confirmations.json"]["status"] == "PASS"
        assert res["webhooks: slack_webhooks.json"]["status"] == "FAIL"
        assert "sudo -u ea-bot rm" in res["webhooks: slack_webhooks.json"]["fix"]
        # moved: the config check reads the private copy; a leftover warns
        (priv / "slack_webhooks.json").write_text("{}")
        os.chmod(priv, 0o755)
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        assert res["webhooks: slack_webhooks.json"]["status"] == "WARN"
        assert res["private dir"]["status"] == "FAIL", "0755 is not crh-only"
        (d / "config" / "slack_webhooks.json").unlink()
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        assert res["webhooks: slack_webhooks.json"]["status"] == "PASS"
        assert res["config: slack_webhooks.json"]["status"] == "PASS"


def test_a_web_chat_install_is_not_asked_for_anything_slack():
    """With chat.frontend web the doctor names no Slack env, secret,
    scheduling channel or webhook file, required or optional, and asks for
    no secret at all: the bot serves the web chat itself."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d, priv = Path(td) / "ea", Path(td) / "private"
        (d / "config").mkdir(parents=True)
        priv.mkdir(mode=0o700)
        (d / "config" / "ea-config.json").write_text(json.dumps(
            {"profile": "assistant", "chat": {"frontend": "web"}}))
        (d / ".env").write_text("EA_MODEL=x\n")
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        # the bot's unit keeps its name on every frontend
        slack = [n for n in res if ("SLACK" in n.upper() or "EA_SCHED_CHANNEL_ID" in n)
                 and n != "service: ea-chat-bot"]
        assert slack == [], slack
        assert [n for n in res if n.startswith("secret: ")] == []
        assert res["chat frontend"]["status"] == "PASS" and res["chat frontend"]["detail"] == "web"


def test_a_frontend_that_is_not_web_or_slack_fails():
    """The bot runs the web chat or Slack. Another frontend in the chat
    block FAILs, and the fix names both, with the self-hosted web chat
    first; --ci, which never fails on the install's state, warns."""
    for frontend in ("zulip", "irc"):
        _check_unknown_frontend(frontend)


def _check_unknown_frontend(frontend: str) -> None:
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d, priv = Path(td) / "ea", Path(td) / "private"
        (d / "config").mkdir(parents=True)
        priv.mkdir(mode=0o700)
        (d / "config" / "ea-config.json").write_text(json.dumps(
            {"profile": "assistant", "chat": {"frontend": frontend}}))
        for args, status in ((("--json",), "FAIL"), (("--json", "--ci"), "WARN")):
            r = _run(*args, "--profile", "assistant", "--ea-dir", str(d), private_dir=priv)
            row = {x["name"]: x for x in json.loads(r.stdout)["results"]}["chat frontend"]
            assert row["status"] == status, (args, row)
            assert f"{frontend!r} is not web or slack" in row["detail"]
            assert "to web (the self-hosted web chat" in row["fix"] and "or slack" in row["fix"]
            assert "chat.json" in row["fix"] and "ea-config.json" in row["fix"]


def test_the_secrets_check_names_the_owner_private_file():
    """The secrets check and every secret fix name ~/.ea-private/secrets.env;
    none offers the legacy file in ea-bot's tree."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d, priv = Path(td) / "ea", Path(td) / "private"
        d.mkdir()
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        assert "~/.ea/.env.secrets" not in res
        assert res["~/.ea-private/secrets.env"]["status"] == "FAIL"
        for x in res.values():
            assert ".env.secrets" not in x["fix"], x
        assert "~/.ea-private/secrets.env" in res["secret: SLACK_BOT_TOKEN"]["fix"]
        priv.mkdir(mode=0o700)
        (priv / "secrets.env").write_text("SLACK_BOT_TOKEN=a\nSLACK_APP_TOKEN=b\n")
        os.chmod(priv / "secrets.env", 0o600)
        r = _run("--json", "--profile", "assistant", ea_dir=d, private_dir=priv)
        res = {x["name"]: x for x in json.loads(r.stdout)["results"]}
        assert res["~/.ea-private/secrets.env"]["status"] == "PASS", res["~/.ea-private/secrets.env"]


def test_the_reviewer_mode_asks_for_no_chat_key():
    """No chat platform: no Slack key, required or optional, and
    the ~/.ea/.env fix points at the Graph keys, not the Slack appendix."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d, priv = Path(td) / "ea", Path(td) / "private"
        d.mkdir()
        r = _run("--json", "--profile", "reviewer", ea_dir=d, private_dir=priv)
        results = json.loads(r.stdout)["results"]
        names = [x["name"] for x in results]
        chat = [n for n in names if any(k in n.upper() for k in ("SLACK", "EA_SCHED"))
                and not n.startswith(("config", "service"))]
        assert chat == [], chat
        env = next(x for x in results if x["name"] == "~/.ea/.env")
        assert env["status"] == "WARN" and "GRAPH_" in env["fix"] and "Slack" not in env["fix"]


def test_text_output_prints_a_fix_under_each_miss():
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        r = _run(ea_dir=Path(td))
        assert "[ FAIL ] config: user-profile.json" in r.stdout
        assert "fix: cp" in r.stdout
        assert r.stdout.strip().splitlines()[-1].endswith(f"({td})")


def test_expect_missing_exits_zero_only_when_every_fail_is_named():
    """--expect-missing names checks, or prefixes of their names, whose
    FAIL is expected; the exit code counts the others. A name that
    matches no FAIL is reported and changes nothing."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d = Path(td)
        fails = [x["name"] for x in json.loads(_run("--json", ea_dir=d).stdout)["results"]
                 if x["status"] == "FAIL"]
        assert len(fails) > 2, fails
        # every FAIL named, plus one that does not occur: exit 0
        r = _run("--json", "--expect-missing", ",".join(fails + ["EA-Managed calendar"]), ea_dir=d)
        assert r.returncode == 0, r.stdout[-800:]
        doc = json.loads(r.stdout)
        assert doc["fail"] == len(fails), "the FAILs are still reported"
        assert doc["unexpected_fail"] == []
        assert doc["expected_missing_unmatched"] == ["EA-Managed calendar"]
        # one left out: exit 1, and the JSON names it
        r = _run("--json", "--expect-missing", ",".join(fails[1:]), ea_dir=d)
        assert r.returncode == 1
        assert json.loads(r.stdout)["unexpected_fail"] == [fails[0]]
        # a prefix covers a family: "config:" stands for every config FAIL
        config_fails = [n for n in fails if n.startswith("config:")]
        assert config_fails
        others = [n for n in fails if not n.startswith("config:")]
        r = _run("--json", "--expect-missing", ",".join(["config:"] + others), ea_dir=d)
        assert r.returncode == 0, json.loads(r.stdout)["unexpected_fail"]
        # the text output says what was expected and what was not
        r = _run("--expect-missing", fails[0], ea_dir=d)
        assert r.returncode == 1
        assert f"expected missing: {fails[0]}" in r.stdout
        assert "unexpected FAIL: " in r.stdout and fails[1] in r.stdout
        r = _run("--expect-missing", ",".join(fails), ea_dir=d)
        assert r.returncode == 0 and "no unexpected FAIL" in r.stdout
        # without the flag nothing changes
        r = _run("--json", ea_dir=d)
        assert r.returncode == 1 and "unexpected_fail" not in json.loads(r.stdout)


def test_probe_codex_runs_the_named_script_and_says_what_it_answered():
    """--probe-codex runs a probe script: exit 0 is ok, an absent script or
    a failed stand-in a WARN. EA_CODEX_CLI names the script, so the test
    never runs a real codex (tests/test_doctor_model_logins.py has the
    accounts it asks)."""
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d = Path(td)
        good = d / "good.py"
        good.write_text("import sys; print('codex says OK'); sys.exit(0)\n")
        bad = d / "bad.py"
        bad.write_text("import sys; print('no codex here', file=sys.stderr); sys.exit(1)\n")

        def probe(script: Path) -> dict:
            r = _run("--json", "--probe-codex", ea_dir=d, env_extra={"EA_CODEX_CLI": str(script)})
            return {x["name"]: x for x in json.loads(r.stdout)["results"]}["codex probe"]

        absent = probe(d / "missing.py")
        assert absent["status"] == "WARN" and "nothing to probe" in absent["detail"]
        assert probe(good) == {"status": "PASS", "name": "codex probe", "detail": "codex says OK", "fix": ""}
        failed = probe(bad)
        assert failed["status"] == "WARN" and "rc=1" in failed["detail"] and "no codex here" in failed["detail"]
        capped = d / "capped.py"
        capped.write_text("import sys; print('You hit your spend cap set by the owner of your workspace.', "
                          "file=sys.stderr); sys.exit(1)\n")
        at_cap = probe(capped)
        assert at_cap["status"] == "WARN"
        assert at_cap["fix"] == "the workspace has reached its spending cap; its owner can raise it. Then probe again"
        # without the flag the probe does not run; in --ci mode neither
        for args in (("--json",), ("--json", "--ci", "--probe-codex")):
            r = _run(*args, ea_dir=d, env_extra={"EA_CODEX_CLI": str(good)})
            assert "codex probe" not in {x["name"] for x in json.loads(r.stdout)["results"]}, args


def _results(priv: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        r = _run("--json", ea_dir=Path(td), private_dir=priv)
    return {x["name"]: x for x in json.loads(r.stdout)["results"]}


def _private_file(priv: Path, name: str, doc) -> None:
    p = priv / name
    p.write_text(json.dumps(doc))
    p.chmod(0o600)


def test_the_persistence_digest_fails_after_36_hours_without_a_run():
    """No snapshot yet is a WARN (a new install); a recent run passes; a
    run more than 36 hours old FAILs."""
    from datetime import datetime, timedelta, timezone
    priv = Path(tempfile.mkdtemp(prefix="ea-doctor-private-"))
    got = _results(priv)["persistence digest"]
    assert got["status"] == "WARN" and "no run yet" in got["detail"] and got["fix"]
    for hours, status in ((2, "PASS"), (35, "PASS"), (37, "FAIL"), (24 * 9, "FAIL")):
        when = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        _private_file(priv, "persistence-digest.json", {"checked": when, "files": {}})
        got = _results(priv)["persistence digest"]
        assert got["status"] == status, (hours, got)
        if status == "FAIL":
            assert "36 h" in got["detail"] and "persistence-digest.py" in got["fix"]
    _private_file(priv, "persistence-digest.json", {"files": {}})
    assert _results(priv)["persistence digest"]["status"] == "FAIL"


def test_the_dashboard_loopback_fallback_is_a_warning():
    sys.path.insert(0, str(REPO / "preprocessor"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_dash", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    import project_dashboard
    assert mod.DASH_FALLBACK_FILE == project_dashboard.FALLBACK_FILE
    priv = Path(tempfile.mkdtemp(prefix="ea-doctor-private-"))
    assert "dashboard: loopback fallback" not in _results(priv)
    _private_file(priv, mod.DASH_FALLBACK_FILE,
                  {"wanted": "100.101.102.103", "bound": "127.0.0.1", "since": "2030-01-01T00:00:00Z"})
    got = _results(priv)["dashboard: loopback fallback"]
    assert got["status"] == "WARN" and "100.101.102.103" in got["detail"]
    assert "EA_DASH_TOKEN" in got["fix"] and "set-secret.sh" in got["fix"]


def test_share_masks_identities_and_keeps_the_report_shape():
    """--share is what a user pastes into a public issue: addresses, the
    account in a home path, URLs, hosts and long ids become placeholders;
    check names, statuses and ea-bot's own paths stay."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = ("[  ok  ] slack: auth.test  (bot ea-bot@chat.example id 9)\n"
            "[ FAIL ] profile: name and email  (pat.lee@example.edu)\n"
            "           fix: edit /home/patlee/.ea/config/user-profile.json\n"
            "[  ok  ] deploy tree  (/home/ea-bot/ea-system at 903f647)\n"
            "[ warn ] chat site  (https://eps.tail1234.ts.net:8443, host eps.tail1234.ts.net)\n"
            "[  ok  ] calendar  (id 0123456789abcdef0123456789abcdef)\n")
    masked = mod.share_mask(text)
    for gone in ("pat.lee@example.edu", "ea-bot@chat.example", "/home/patlee", "eps.tail1234",
                 "0123456789abcdef0123456789abcdef", "https://"):
        assert gone not in masked, gone
    for kept in ("[ FAIL ] profile: name and email", "/home/ea-bot/ea-system", "903f647",
                 "/home/<user>/.ea/config/user-profile.json", "<email>", "<host>", "<id>", "<url>"):
        assert kept in masked, kept
    r = subprocess.run([sys.executable, str(DOCTOR), "--ci", "--share"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.rstrip().endswith("(--share: addresses, account names, hosts and ids masked)")


def test_the_responsibility_notice_warns_until_acknowledged():
    with tempfile.TemporaryDirectory(prefix="ea-doctor-") as td:
        d = Path(td)
        (d / "config").mkdir()
        cfg = d / "config" / "ea-config.json"
        cfg.write_text("{}")
        doc = json.loads(_run("--json", ea_dir=d).stdout)
        res = {x["name"]: x for x in doc["results"]}
        assert res["responsibility notice"]["status"] == "WARN"
        assert "--acknowledged" in res["responsibility notice"]["fix"]
        cfg.write_text(json.dumps({"acknowledged": {"responsibility": "2026-10-25"}}))
        doc = json.loads(_run("--json", ea_dir=d).stdout)
        res = {x["name"]: x for x in doc["results"]}
        assert res["responsibility notice"]["status"] == "PASS"
        assert "2026-10-25" in res["responsibility notice"]["detail"]


def test_the_login_check_reads_the_cli_s_own_answer():
    """A credentials file can exist with its tokens wiped; the doctor asks
    `claude auth status` and parses only a boolean loggedIn."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_under_test", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._login_state('{"loggedIn": true, "authMethod": "claude.ai"}') is True
    assert mod._login_state('{\n  "loggedIn": false,\n  "authMethod": "none"\n}') is False
    assert mod._login_state("Not logged in · Please run /login") is None
    assert mod._login_state("") is None
    assert mod._login_state('{"loggedIn": "yes"}') is None

def _cron_rows(crontab_out, rc=0, master=False, container=False):
    """The rows check_cron() records for a fake `crontab -l` and a home with or
    without a crontab.master."""
    import importlib.util
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("ea_doctor_cron", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home = Path(tempfile.mkdtemp(prefix="ea-doctor-home-"))
    if master:
        (home / "crontab.master").write_text("0 4 * * * run\n")
    fake = subprocess.CompletedProcess(["crontab", "-l"], rc, stdout=crontab_out, stderr="")
    env = {"EA_CONTAINER": "docker"} if container else {}
    with patch.object(mod.subprocess, "run", return_value=fake), \
         patch.object(mod.Path, "home", return_value=home), \
         patch.dict(os.environ, env):
        if not container:
            os.environ.pop("EA_CONTAINER", None)
        mod.RESULTS.clear()
        mod.check_cron()
    return {r["name"]: r for r in mod.RESULTS}


def test_a_new_install_with_no_crontab_fails_the_doctor():
    got = _cron_rows("", rc=1)
    assert got["crontab"]["status"] == "FAIL"
    assert "apply-host.sh" in got["crontab"]["fix"] and "--install-cron" in got["crontab"]["fix"]


def test_a_crontab_without_the_ea_block_fails_when_there_is_no_master():
    got = _cron_rows("0 1 * * * something-else\n")
    assert got["crontab"]["status"] == "FAIL" and "no EA System block" in got["crontab"]["detail"]


def test_a_crontab_with_the_block_and_no_master_only_warns_about_the_master():
    got = _cron_rows("# >>> EA System setup.sh (begin)\n0 4 * * * run\n# <<< EA System setup.sh (end)\n")
    assert "crontab" not in got and got["crontab.master"]["status"] == "WARN"


def test_a_crontab_with_no_health_check_line_warns_with_the_step():
    """An hourly update does not change the crontab, so an install from
    before the line hears of it here; a line of the owner's own counts, a
    commented one does not, and a container's schedule is not a crontab."""
    block = "# >>> EA System setup.sh (begin)\n0 4 * * * run\n# <<< EA System setup.sh (end)\n"
    own = "*/10 * * * * python3 /opt/ea-system/preprocessor/sentinel.py check >> /x/s.log 2>&1\n"
    name = "crontab: health check"
    for master in (False, True):
        row = _cron_rows(block + "# " + own, master=master)[name]
        assert row["status"] == "WARN" and "setup.sh --install-cron" in row["fix"]
        assert row["fix"].endswith("/crontab.master") is master, "setup adds no line to the master"
        assert name not in _cron_rows(own + block, master=master)
    assert name not in _cron_rows("", rc=1, container=True)


def test_a_container_keeps_the_master_warning_with_no_crontab():
    got = _cron_rows("", rc=1, container=True)
    assert "crontab" not in got and got["crontab.master"]["status"] == "WARN"


def test_an_existing_master_keeps_its_comparison():
    got = _cron_rows("", rc=1, master=True)
    assert got["crontab"]["status"] == "FAIL" and got["crontab"]["fix"].startswith("crontab ")


def _ea_bot_user_row(mode):
    import importlib.util
    from unittest.mock import patch
    spec = importlib.util.spec_from_file_location("ea_doctor_home", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home = Path(tempfile.mkdtemp(prefix="ea-doctor-bothome-"))
    (home / "ea-system").mkdir()
    home.chmod(mode)
    me = pwd.getpwuid(os.getuid())
    with patch.object(mod, "_resident_home", return_value=home), \
         patch.object(mod.pwd, "getpwnam", return_value=me), \
         patch.object(mod, "check_model_logins", lambda h, d: None):
        mod.RESULTS.clear()
        try:
            mod.check_users_and_dirs(home)
        except Exception:
            pass
    return next(r for r in mod.RESULTS if r["name"] == "ea-bot user")


def test_a_resident_home_open_to_other_users_is_a_warning_with_the_fix():
    row = _ea_bot_user_row(0o755)
    assert row["status"] == "WARN" and "chmod 750" in row["fix"]
    assert _ea_bot_user_row(0o750)["status"] == "PASS"


def test_the_mac_user_step_closes_the_home_and_verifies_its_mode():
    text = (REPO / "scripts/install/setup-ea-user-macos.sh").read_text()
    assert 'chmod 750 "$EA_BOT_HOME"' in text
    assert "ea-bot home mode (750 expected)" in text


def _closed_install(tmp_path):
    """(~/.ea as a link, the resident's home it points into)."""
    home = tmp_path / "resident"
    for rel in ("config", "state", "logs", "auth"):
        (home / ".ea" / rel).mkdir(parents=True)
    link = tmp_path / ".ea"
    link.symlink_to(home / ".ea")
    return link, home


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every directory")
def test_a_login_made_before_the_root_step_gets_one_line_and_no_mkdir(tmp_path, monkeypatch, capsys):
    """The home opens to its group and not to this login: the owner's bits
    are off here, which closes it to the test as a missing group does."""
    mod = _doctor_module()
    link, home = _closed_install(tmp_path)
    monkeypatch.setattr(mod.grp, "getgrnam", lambda n: types.SimpleNamespace(gr_gid=home.stat().st_gid))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(sys, "argv", ["ea-doctor.py", "--json", "--ea-dir", str(link)])
    home.chmod(0o050)
    try:
        code = mod.main()
    finally:
        home.chmod(0o700)
    out = capsys.readouterr().out
    doc = json.loads(out)
    fails = [x for x in doc["results"] if x["status"] == "FAIL"]
    assert code == 1 and [x["name"] for x in fails] == ["this login"], fails
    assert "log out of the computer" in fails[0]["fix"] and "log in again" in fails[0]["fix"]
    assert "mkdir" not in out and "missing" not in out
    assert not {"profile", "owner in group ea"} & {x["name"] for x in doc["results"]}
    # The same tree in a login that opens it goes through every check.
    r = _run("--json", ea_dir=link)
    names = {x["name"] for x in json.loads(r.stdout)["results"]}
    assert "this login" not in names and "config: user-profile.json" in names


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every directory")
@pytest.mark.parametrize("mode", [0o000, 0o010])
def test_a_config_directory_closed_to_the_group_is_no_old_login(tmp_path, monkeypatch, mode):
    """No new login opens a directory whose mode is wrong, so its own row
    and fix come instead."""
    mod = _doctor_module()
    link, home = _closed_install(tmp_path)
    monkeypatch.setattr(mod.grp, "getgrnam", lambda n: types.SimpleNamespace(gr_gid=home.stat().st_gid))
    config = home / ".ea" / "config"
    config.chmod(mode)
    try:
        assert mod.login_before_root_step(link) is False and mod.RESULTS == []
        monkeypatch.setattr(mod, "_resident_home", lambda: tmp_path)
        monkeypatch.setattr(mod.pwd, "getpwnam", lambda n: pwd.getpwuid(os.getuid()))
        monkeypatch.setattr(mod, "check_model_logins", lambda h, d: None)
        monkeypatch.setattr(mod, "check_claude_token_copies", lambda h, e: None)
        mod.check_users_and_dirs(link)
        [row] = [r for r in mod.RESULTS if r["name"] == "dir: ~/.ea/config"]
        assert row["status"] == "FAIL" and "chmod 750" in row["fix"]
        config.chmod(0o050)
        assert mod.login_before_root_step(link) is True
    finally:
        config.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every directory")
def test_a_directory_that_is_there_and_closed_is_not_called_missing(tmp_path, monkeypatch):
    mod = _doctor_module()
    link, home = _closed_install(tmp_path)
    (home / ".ea" / "auth").rmdir()
    me = pwd.getpwuid(os.getuid())
    monkeypatch.setattr(mod, "_resident_home", lambda: tmp_path)
    monkeypatch.setattr(mod.pwd, "getpwnam", lambda n: me)
    monkeypatch.setattr(mod, "check_model_logins", lambda h, d: None)
    monkeypatch.setattr(mod, "check_claude_token_copies", lambda h, e: None)

    def rows():
        mod.RESULTS.clear()
        mod.check_users_and_dirs(link)
        return {r["name"]: r for r in mod.RESULTS if r["name"].startswith("dir: ")}

    assert rows()["dir: ~/.ea/auth"]["detail"] == "missing"
    home.chmod(0)
    try:
        closed = rows()
    finally:
        home.chmod(0o700)
    assert len(closed) == 4
    for row in closed.values():
        assert row["status"] == "FAIL" and "cannot reach it" in row["detail"]
        assert "mkdir" not in row["fix"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every directory")
@pytest.mark.parametrize("mode", [0o000, 0o600, 0o300])
@pytest.mark.parametrize("name", ["auth", "config"])
def test_a_closed_auth_or_config_directory_gets_one_row_with_its_mode(tmp_path, name, mode):
    """The files in a directory this login cannot open are not missing, and
    a cp into it fails: one row names the directory and the chmod."""
    link, home = _closed_install(tmp_path)
    ea = home / ".ea"
    for f in (REPO / "config").glob("*.json"):
        (ea / "config" / f.name).write_text(f.read_text())
    (ea / "auth" / "scheduled-send-hmac.key").write_text("made-up")
    (ea / "auth" / "msal_token_cache.json").write_text("{}")
    (ea / name).chmod(mode)
    try:
        r = _run("--json", ea_dir=link)
    finally:
        (ea / name).chmod(0o700)
    assert "Traceback" not in r.stderr, r.stderr[-1500:]
    rows = json.loads(r.stdout)["results"]
    [closed] = [x for x in rows if x["name"] == f"dir: ~/.ea/{name}"]
    assert closed["status"] == "FAIL" and "chmod 750" in closed["fix"]
    assert "this login cannot open it" in closed["detail"]
    about = {"auth": ("auth: ", "owner trust: "), "config": ("config", "install overlay", "pause", "webhooks")}[name]
    wrong = [x for x in rows if x["name"].startswith(about)
             and ("missing" in x["detail"] or "absent" in x["detail"] or x["fix"].startswith("cp "))
             and x["name"] not in ("owner trust: chat settings", "owner trust: secrets")]
    assert wrong == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens every directory")
def test_a_closed_directory_has_its_row_before_the_root_step_also(tmp_path, monkeypatch):
    mod = _doctor_module()
    link, home = _closed_install(tmp_path)

    def nobody(name):
        raise KeyError(name)

    monkeypatch.setattr(mod.pwd, "getpwnam", nobody)
    monkeypatch.setattr(mod, "_resident_home", lambda: nobody("ea-bot"))

    def rows():
        mod.RESULTS.clear()
        mod.check_users_and_dirs(link)
        return {r["name"]: r["fix"] for r in mod.RESULTS if r["name"].startswith("dir: ")}

    assert rows() == {}
    for name in ("config", "auth"):
        (home / ".ea" / name).chmod(0)
        try:
            assert rows() == {f"dir: ~/.ea/{name}": f"chmod 750 {link / name}"}
        finally:
            (home / ".ea" / name).chmod(0o700)
    # Closed by the directory above: a chmod of the folder itself would fail.
    (home / ".ea").chmod(0)
    try:
        above = rows()
    finally:
        (home / ".ea").chmod(0o700)
    assert set(above) == {"dir: ~/.ea/config", "dir: ~/.ea/auth"}
    assert all(f"ls -ld {link}/ " in fix and "chmod" not in fix for fix in above.values())
    # Another login's folder is not this login's to chmod.
    (home / ".ea" / "auth").chmod(0)
    monkeypatch.setattr(mod.os, "geteuid", lambda: os.getuid() + 1)
    try:
        assert "chmod" not in rows()["dir: ~/.ea/auth"]
    finally:
        (home / ".ea" / "auth").chmod(0o700)


def _doctor_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_gmail_owner", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_gmail_account_in_no_owner_key_is_a_warning_and_a_listed_one_passes():
    mod = _doctor_module()
    with tempfile.TemporaryDirectory() as d:
        ea = Path(d)
        (ea / "config").mkdir()
        prof = ea / "config" / "user-profile.json"
        prof.write_text(json.dumps({"email": "pat@example.edu"}))
        mod.RESULTS.clear()
        mod.check_gmail_is_owner(ea, "pat.example@gmail.com")
        assert [r["status"] for r in mod.RESULTS] == ["WARN"]
        assert "gmail_accounts" in mod.RESULTS[0]["fix"]
        prof.write_text(json.dumps({"email": "pat@example.edu",
                                    "gmail_accounts": ["Pat.Example@gmail.com"]}))
        mod.RESULTS.clear()
        mod.check_gmail_is_owner(ea, "pat.example@gmail.com")
        assert [r["status"] for r in mod.RESULTS] == ["PASS"]


def _token_rows(tmp_path, files: dict[str, str], settings_token: str | None):
    """The rows check_claude_token_copies() records, with made-up env files
    in a private dir and a made-up answer from the ea-bot probe."""
    import hashlib
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_tokens", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    ea = tmp_path / "ea"
    ea.mkdir(mode=0o700)
    for name, text in files.items():
        d = ea if name == ".env.secrets" else priv
        (d / name).write_text(text)
        (d / name).chmod(0o600)
    answer = ("none" if settings_token is None
              else hashlib.sha256(settings_token.encode()).hexdigest()[:12])
    fake = subprocess.CompletedProcess(["probe"], 0, stdout=answer + "\n", stderr="")
    from unittest.mock import patch
    with patch.object(mod, "_private_dir", return_value=priv), \
         patch.object(mod, "_as_ea_bot", return_value=fake):
        mod.RESULTS.clear()
        mod.check_claude_token_copies(tmp_path / "home", ea)
    return mod.RESULTS


def test_the_token_copy_check_says_nothing_without_a_copy(tmp_path):
    assert _token_rows(tmp_path, {"secrets.env": "OTHER=1\n"}, "sk-made-up-a") == []


def test_one_copy_warns_by_file_name_and_prints_no_token_or_hash(tmp_path):
    import hashlib
    rows = _token_rows(tmp_path, {"secrets.env": "CLAUDE_CODE_OAUTH_TOKEN=sk-made-up-b\n"}, None)
    assert [r["status"] for r in rows] == ["WARN"] and "secrets.env" in rows[0]["name"]
    text = json.dumps(rows)
    assert "sk-made-up-b" not in text
    assert hashlib.sha256(b"sk-made-up-b").hexdigest()[:8] not in text
    assert "remove the CLAUDE_CODE_OAUTH_TOKEN line" in text


def test_two_equal_copies_say_same_and_two_different_say_differs(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    same = _token_rows(tmp_path / "a", {"bot.env": "CLAUDE_CODE_OAUTH_TOKEN=sk-made-up-c\n"},
                       "sk-made-up-c")
    assert "the same token" in json.dumps(same)
    diff = _token_rows(tmp_path / "b", {"secrets.env": "CLAUDE_CODE_OAUTH_TOKEN=sk-made-up-d\n"},
                       "sk-made-up-e")
    assert "DIFFERS" in json.dumps(diff)


def _bot_venv(tmp_path, present):
    """A made-up ea-bot home with a venv that lists `present` packages, and a requirements file."""
    home = tmp_path / "bothome"
    venv = home / "ea-system" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python3").write_text("")
    site = venv / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    for name in present:
        (site / f"{name}-1.0.dist-info").mkdir()
    req = tmp_path / "requirements.txt"
    req.write_text("alpha>=1\nbeta==2\n")
    return home, venv, req


def _ea_bot_is(monkeypatch, uid):
    """The account ea-bot has this number, whatever this machine's accounts are."""
    import pwd
    import types
    real = pwd.getpwnam
    monkeypatch.setattr(pwd, "getpwnam",
                        lambda n: types.SimpleNamespace(pw_uid=uid) if n == "ea-bot" else real(n))


def _packages_doctor(tmp_path, monkeypatch, present):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_pk", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    home, venv, req = _bot_venv(tmp_path, present)
    (home / "ea-system" / "requirements.txt").write_text(req.read_text())
    monkeypatch.setattr(mod, "_resident_home", lambda: home)
    monkeypatch.setattr(mod, "REPO", tmp_path)

    def rows():
        mod.RESULTS.clear()
        mod.check_resident_packages()
        return list(mod.RESULTS)
    return mod, home, venv, req, rows


def test_the_doctor_checks_the_assistants_packages_and_names_the_command(tmp_path, monkeypatch):
    mod, home, venv, req, rows = _packages_doctor(tmp_path, monkeypatch, ["alpha", "beta"])
    _ea_bot_is(monkeypatch, os.geteuid())
    assert [(r["name"], r["status"]) for r in rows()] == [("ea-bot: packages", "PASS")]
    (venv / "lib" / "python3.12" / "site-packages" / "beta-1.0.dist-info").rmdir()
    [r] = rows()
    assert r["status"] == "WARN" and "beta" in r["detail"] and "alpha" not in r["detail"]
    assert r["fix"] == f"run: sudo -u ea-bot {venv}/bin/python3 -m pip install -r " \
                       f"{home / 'ea-system' / 'requirements.txt'}"
    # no account: no row
    def no_account():
        raise KeyError("ea-bot")
    monkeypatch.setattr(mod, "_resident_home", no_account)
    assert rows() == []


@pytest.fixture
def system_python(tmp_path, monkeypatch):
    """The doctor on a Linux install where ea-bot has no venv, with `sudo`
    answered by `ask` (what it prints and its exit code, or an exception)."""
    mod, home, venv, req, rows = _packages_doctor(tmp_path, monkeypatch, [])
    monkeypatch.syspath_prepend(str(DOCTOR.parent / "install"))  # REPO is a folder of the test's here
    monkeypatch.setattr(mod.sys, "platform", "linux")
    req = tmp_path / "requirements.txt"
    req.write_text("# list\nalpha>=1\nBeta_Two>=2.10  # words\ngamma\ndelta>=1  # optional\n")
    bare = tmp_path / "bare"
    bare.mkdir()
    monkeypatch.setattr(mod, "_resident_home", lambda: bare)
    import resident_python
    monkeypatch.setattr(resident_python, "service_path", lambda: [])
    monkeypatch.setattr(resident_python, "bin_dir", lambda: "")
    calls = []

    class Asked:
        def __init__(self, argv, **kw):
            calls.append((argv, kw))
            if isinstance(Asked.answer, Exception):
                raise Asked.answer
            self.returncode, out = Asked.answer
            self.stdout = tempfile.TemporaryFile()
            self.stdout.write(out)
            self.stdout.seek(0)

        def wait(self, timeout=None):
            assert timeout
            return self.returncode
    monkeypatch.setattr(mod.subprocess, "Popen", Asked)

    def ask(stdout=b"", returncode=0, error=None):
        Asked.answer = error or (returncode, stdout)
        return rows()
    return mod, bare, calls, ask


HELD = b"alpha 1.0\nBeta_Two 2.10.1\ngamma 0.1\n"


def test_with_no_environment_the_row_is_about_the_system_python(system_python):
    mod, home, calls, ask = system_python
    [r] = ask(HELD)
    assert (r["name"], r["status"]) == ("ea-bot: packages", "PASS")
    assert "delta" not in r["detail"]
    [(argv, kw)] = calls
    assert argv[:5] == ["sudo", "-n", "-u", "ea-bot", "env"] and f"HOME={home}" in argv
    # the optional package is not asked about, and ea-bot's user site counts
    assert argv[-3:] == ["alpha", "Beta_Two", "gamma"] and "-I" not in argv
    assert kw["stdin"] == subprocess.DEVNULL and "shell" not in kw

    [r] = ask(b"Beta_Two 2.10\n")
    assert r["status"] == "WARN" and r["detail"].endswith("which lacks alpha>=1, gamma")
    assert 'docs/SETUP.md, "Python packages in three places"' in r["fix"]


def test_a_system_package_below_its_floor_counts_as_lacking(system_python):
    mod, home, calls, ask = system_python
    [r] = ask(b"alpha 0.0.1\nBeta_Two 2.9.9\ngamma 0.0.1\n")
    assert r["status"] == "WARN"
    assert r["detail"].endswith("which lacks alpha>=1 (installed 0.0.1), Beta_Two>=2.10 (installed 2.9.9)")
    # a package whose version cannot be read is not called held
    [r] = ask(b"alpha None\nBeta_Two 2.10\ngamma 1\n")
    assert r["detail"].endswith("which lacks alpha>=1")


def test_on_a_mac_the_row_names_the_command_for_the_python_the_chat_uses(system_python, monkeypatch):
    """The setup on a Mac makes no venv, and a run of install.sh can fill
    another Python than the one the chat's tool calls run."""
    mod, home, calls, ask = system_python
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod.shutil, "which", lambda name, path=None: "/opt/homebrew/bin/python3")
    monkeypatch.setattr(mod, "_python_version", {"/opt/homebrew/bin/python3": (3, 12)}.get)
    [r] = ask(b"alpha 1\nBeta_Two 2.10\n")
    assert r["status"] == "WARN" and r["detail"].endswith("which lacks gamma")
    assert "in the chat" in r["detail"]
    assert r["fix"].startswith("run: /opt/homebrew/bin/python3 -m pip install --break-system-packages -r "
                               f"{mod.REPO / 'requirements.txt'} ")
    assert '"macOS notes"' in r["fix"] and "three places" not in r["fix"]
    assert ask(HELD)[0]["status"] == "PASS"
    # no chat: the scheduled runs take the python3 of cron's block, which has its own row
    calls.clear()
    monkeypatch.setattr(mod, "NEEDS_CHAT", False)
    assert ask(b"") == [] and calls == []


def test_on_a_mac_the_row_asks_the_chat_services_path_and_names_the_step_that_mends_it(system_python, monkeypatch):
    import resident_python
    mod, home, calls, ask = system_python
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod.shutil, "which", lambda name, path=None: path.split(":")[0] + "/python3")
    monkeypatch.setattr(mod, "_python_version", lambda p: (3, 12))
    monkeypatch.setattr(resident_python, "service_path", lambda: ["/usr/local/bin", "/usr/bin"])
    monkeypatch.setattr(resident_python, "bin_dir", lambda: "/filled/bin")
    [r] = ask(b"alpha 1\n")
    assert "PATH=/usr/local/bin:/usr/bin" in calls[-1][0]
    assert r["status"] == "WARN" and r["fix"].startswith("sudo bash deploy/apply-host.sh ")
    assert "/filled/bin/python3" in r["fix"] and "pip" not in r["fix"]
    # the service has it first already: what lacks goes into that Python
    monkeypatch.setattr(resident_python, "service_path", lambda: ["/filled/bin", "/usr/bin"])
    [r] = ask(b"alpha 1\n")
    assert "PATH=/filled/bin:/usr/bin" in calls[-1][0]
    assert r["fix"].startswith("run: /filled/bin/python3 -m pip install ")


@pytest.mark.parametrize("py,version,shown", [
    ("/usr/bin/python3", (3, 9), "/usr/bin/python3 is Python 3.9"),
    ("/opt/homebrew/bin/python3", (3, 15), "/opt/homebrew/bin/python3 is Python 3.15"),
    ("/opt/homebrew/bin/python3", None, "not known"),
    (None, None, "not known")])
def test_on_a_mac_the_row_names_no_pip_command_for_a_python_the_packages_do_not_install_on(
        system_python, monkeypatch, py, version, shown):
    mod, home, calls, ask = system_python
    monkeypatch.setattr(mod.sys, "platform", "darwin")
    monkeypatch.setattr(mod.shutil, "which", lambda name, path=None: py)
    monkeypatch.setattr(mod, "_python_version", lambda p: version)
    [r] = ask(b"alpha 1\nBeta_Two 2.10\n")
    assert r["status"] == "WARN" and "pip" not in r["fix"]
    assert '"Python packages in three places": step 2' in r["fix"]
    assert shown in r["fix"] and "3.10 to 3.14" in r["fix"]


def test_with_no_environment_and_no_answer_there_is_no_row(system_python):
    mod, home, calls, ask = system_python
    assert ask(b"", returncode=1) == []
    assert ask(error=FileNotFoundError("sudo")) == []
    assert len(calls) == 2


def test_an_environment_that_is_broken_or_unreadable_is_not_called_absent(system_python):
    """The row says what is wrong with it, and nothing in it is run."""
    mod, home, calls, ask = system_python
    venv = home / "ea-system" / ".venv"

    def row_says(why):
        [r] = ask(HELD)
        assert (r["name"], r["status"]) == ("ea-bot: packages", "WARN")
        assert why in r["detail"] and str(venv) in r["detail"]
        assert "it has no Python environment of its own" not in r["detail"]
        assert '"Python packages in three places": step 2' in r["fix"] and "sudo" not in r["fix"]
    venv.parent.mkdir(parents=True, exist_ok=True)
    venv.symlink_to(home / "gone")
    row_says("it is a link to a folder that is not there")
    venv.unlink()
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python3").symlink_to(sys.executable)
    row_says("no site-packages folder")
    (venv / "lib" / "python3.12" / "site-packages").mkdir(parents=True)
    (venv / "bin" / "python3").unlink()
    (venv / "bin" / "python3").symlink_to(home / "gone")
    row_says("links to a Python that is not there")
    (venv / "bin" / "python3").unlink()
    (venv / "bin" / "python3").symlink_to(sys.executable)
    for shut, why in ((venv / "bin", "cannot reach its bin/python3"),
                      (venv, "your account cannot read that folder")):
        shut.chmod(0)
        try:
            if not os.access(shut, os.R_OK):    # root reads it all the same
                row_says(why)
        finally:
            shut.chmod(0o755)
    assert calls == []


def test_a_question_that_does_not_end_does_not_hold_the_doctor(system_python, monkeypatch):
    """The child is sudo, so the owner's kill is refused, and what it runs
    loads ea-bot's own user site first, which can stall."""
    import time
    mod, home, calls, ask = system_python
    monkeypatch.undo()
    monkeypatch.syspath_prepend(str(DOCTOR.parent / "install"))
    monkeypatch.setattr(mod, "_HELD_WAIT_S", 0.5, raising=False)
    started = []

    class Stalled(subprocess.Popen):
        def __init__(self, argv, **kw):
            kw.pop("cwd", None)
            super().__init__([sys.executable, "-I", "-S", "-c", "import time; time.sleep(20)"], **kw)
            started.append(self)

        def send_signal(self, sig):
            raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(mod.subprocess, "Popen", Stalled)
    monkeypatch.setattr(mod.sys, "platform", "linux")
    mod.RESULTS.clear()
    t0 = time.monotonic()
    try:
        mod._check_resident_system_python(home, home.parent / "requirements.txt")
        took = time.monotonic() - t0
    finally:
        for p in started:
            os.kill(p.pid, 9)
            p.wait()
            p.stdout.close()
    assert started and mod.RESULTS == [] and took < 10


def test_the_packages_answer_has_a_size_limit(system_python, monkeypatch):
    """The child is not read past the limit: its own write then fails."""
    mod, home, calls, ask = system_python
    monkeypatch.undo()
    monkeypatch.syspath_prepend(str(DOCTOR.parent / "install"))
    started = []

    class Long(subprocess.Popen):
        def __init__(self, argv, **kw):
            super().__init__([sys.executable, "-I", "-S", "-c",
                              "import os\nfor _ in range(1024): os.write(1, b'gamma 0.1\\n' * 100)"], **kw)
            started.append(self)
    monkeypatch.setattr(mod.subprocess, "Popen", Long)
    monkeypatch.setattr(mod.sys, "platform", "linux")
    mod.RESULTS.clear()
    mod._check_resident_system_python(home, home.parent / "requirements.txt")
    [p] = started
    assert mod.RESULTS == [] and p.stdout.closed
    assert p.wait(timeout=30) != 0


def test_the_row_shows_no_text_of_the_assistants_own(system_python):
    """What answers runs as ea-bot, so the row prints only names the
    release's own list holds and the numbers of a version."""
    mod, home, calls, ask = system_python
    [r] = ask(b"alpha 0.5 run: sudo rm -rf /\nrun: sudo rm -rf /\n\xff\xfe\x1b[31mred\n"
              b"gamma extra\nBeta_Two 1.\x1b[31mred\n" + b"x" * 20000)
    assert r["status"] == "WARN"
    assert r["detail"].endswith("which lacks alpha>=1 (installed 0.5), Beta_Two>=2.10 (installed 1), gamma")
    for foreign in ("rm -rf", "\x1b", "red", "extra", "xxx"):
        assert foreign not in r["detail"] + r["fix"]


def test_the_packages_question_is_answered_by_the_interpreter_it_runs_in():
    mod = _doctor_module()
    out = subprocess.run([sys.executable, "-c", mod._HELD_PROBE, "pytest", "no-such-package-here"],
                         capture_output=True, text=True, timeout=30)
    assert (out.returncode, out.stdout.split()) == (0, ["pytest", pytest.__version__])


def test_the_packages_fix_gives_the_owner_no_command_on_a_path_in_the_assistants_home(tmp_path, monkeypatch):
    """Two layouts on a plain tree. The assistant's home is the assistant's
    to rearrange, so a command that names a path there runs as ea-bot or
    is not named. When another account holds the environment and the tree
    is plain, the updater's run installs nothing, so the row names no
    command at all."""
    import pwd
    import shlex
    me = pwd.getpwuid(os.geteuid()).pw_name
    mod, home, venv, req, rows = _packages_doctor(tmp_path, monkeypatch, ["alpha"])
    monkeypatch.setenv("EA_LIVE_DIR", str(tmp_path))
    copy = home / "ea-system" / "requirements.txt"

    # this account holds the folder, ea-bot is another account
    _ea_bot_is(monkeypatch, os.geteuid() + 4242)
    [r] = rows()
    assert r["status"] == "WARN"
    assert f"the account {me} holds that environment's folder, not ea-bot" in r["detail"]
    assert "the updater fills" not in r["detail"]
    assert r["fix"].startswith("no command: ") and "run:" not in r["fix"]
    assert "update.py" not in r["fix"] and "sudo" not in r["fix"]
    assert ("docs/SETUP.md" in r["fix"] and "your decision" in r["fix"]) or "docs/docker.md" in r["fix"]
    assert str(home) not in r["fix"] and str(tmp_path) not in r["fix"]
    # the copy of the list is not part of that fix, so the row says nothing of it
    copy.write_text("alpha>=1\n")
    [r] = rows()
    assert "not the release's list" not in r["detail"] and str(home) not in r["fix"]
    copy.write_text(req.read_text())

    # ea-bot holds the folder: as ea-bot, with the copy in its own home
    _ea_bot_is(monkeypatch, os.geteuid())
    [r] = rows()
    assert "holds that environment's folder" not in r["detail"]
    words = shlex.split(r["fix"].removeprefix("run: "))
    assert words == ["sudo", "-u", "ea-bot", f"{venv}/bin/python3", "-m", "pip", "install", "-r", str(copy)]
    assert str(req) not in r["fix"]
    assert os.stat(venv).st_uid == os.stat(copy).st_uid == pwd.getpwnam("ea-bot").pw_uid

    # a copy that is not the release's list: the row says what the command installs
    assert "not the release's list" not in r["detail"]
    copy.write_text("alpha>=1\n")
    [r] = rows()
    assert "its copy of requirements.txt is not the release's list" in r["detail"]
    copy.unlink()
    [r] = rows()
    assert "its copy of requirements.txt is not the release's list" in r["detail"]


def _updater_layout(tmp_path, entry, installed="v9.9.1", channel=None):
    """A made-up release layout (the live tree is a link into its release
    folder), the owner-private directory with the updater's status, and an
    EA directory. `entry` is the status entry `resident_packages`."""
    release = tmp_path / "opt" / "made-up.releases" / installed
    release.mkdir(parents=True)
    live = tmp_path / "opt" / "made up"
    live.symlink_to(release)
    private, ea = tmp_path / "private", tmp_path / "ea"
    (private / "update").mkdir(parents=True)
    (ea / "config").mkdir(parents=True)
    status = private / "update" / "status.json"
    status.write_text(json.dumps({"installed": installed, "resident_packages": entry}))
    status.chmod(0o600)
    if channel:
        (private / "update.json").write_text(json.dumps({"channel": channel}))
        (private / "update.json").chmod(0o600)
    return live, private, ea


def test_the_packages_fix_is_the_updaters_run_only_where_that_run_makes_a_try(tmp_path, monkeypatch):
    """Another account holds the environment. The updater's run is the fix
    only where the run can install something: a release layout, a channel
    that is on, and a fill of the installed release that it tries again.
    On a plain tree, with the channel off, and for a package the pinned
    list does not cover, that run exits 0 and changes nothing, so it is
    not named."""
    import shlex
    sys.path.insert(0, str(REPO / "preprocessor"))
    import claude_cli
    # these layouts are a host's, also when the tests run in a container
    monkeypatch.setattr(claude_cli._update_status(), "in_container", lambda: False)
    venv = tmp_path / "bothome" / "ea-system" / ".venv"
    venv.mkdir(parents=True)
    again = {"version": "v9.9.1", "why": "the pinned install failed [index]", "final": False,
             "attempts": 1, "retry_at": 5000.0, "retry_after": "2031-02-03T04:05:06Z"}

    def fix(entry, now=6000.0, **kw):
        base = tmp_path / f"case{len(list(tmp_path.iterdir()))}"
        base.mkdir()
        live, private, ea = _updater_layout(base, entry, **kw)
        return live, claude_cli.resident_fix(venv, live, private, ea, holder="made-up-admin", now=now)

    # a try is due: the run, by the live tree's path (quoted: it holds a space)
    live, (kind, text) = fix(again)
    assert kind == "updater"
    assert shlex.split(text.removeprefix("run: ")) == ["python3", str(live / "scripts" / "update.py"), "run"]
    # not due yet: a run now makes no try, so the text says after when
    live, (kind, text) = fix(again, now=4000.0)
    assert kind == "updater" and not text.startswith("run: ")
    assert "after 2031-02-03T04:05:06Z, run: python3 " in text and "tries again by itself" in text
    live, (kind, text) = fix(dict(again, retry_after="$(made up)"), now=4000.0)
    assert "made up)" not in text and "after its next try is due, run: python3 " in text

    def no_updater(got):
        kind, text = got[1]
        assert kind == "owner" and text.startswith("no command: "), text
        assert "update.py" not in text and "run:" not in text and str(venv.parent.parent) not in text

    # the pinned list does not cover the package: the entry promises no try
    no_updater(fix({"version": "v9.9.1", "why": "made-up-pkg is not in the pinned list", "attempts": 2}))
    no_updater(fix(dict(again, final=True)))
    no_updater(fix(dict(again, why="")))
    no_updater(fix(None))
    # an entry for another release than the installed one
    no_updater(fix(dict(again, version="v9.9.0")))
    # updates are off: the run saves its status and returns
    no_updater(fix(again, channel="off"))
    # a plain tree: the same entry, and the code tree is a folder
    base = tmp_path / "plain"
    base.mkdir()
    live, private, ea = _updater_layout(base, again)
    plain = live.resolve()
    no_updater((plain, claude_cli.resident_fix(venv, plain, private, ea, holder="made-up-admin", now=6000.0)))
    # with no status to read, no updater path is assumed
    no_updater((live, claude_cli.resident_fix(venv, live, holder="made-up-admin")))
    no_updater((None, claude_cli.resident_fix(venv, holder="made-up-admin")))
    # in a container the code is the image's: the same entry names no run,
    # and the text names the image's own step
    monkeypatch.setattr(claude_cli._update_status(), "in_container", lambda: True)
    live, got = fix(again)
    no_updater((live, got))
    assert "docs/docker.md" in got[1] and "SETUP.md" not in got[1]


def test_only_ea_bot_runs_a_command_that_names_a_path_in_its_home(tmp_path, monkeypatch):
    """Whoever the environment's holder reads as, a command that names a
    path under the assistant's home starts with `sudo -u ea-bot`, and that
    command pastes whole when the home's path holds a space."""
    import pwd
    import shlex
    sys.path.insert(0, str(REPO / "preprocessor"))
    import claude_cli
    monkeypatch.setattr(claude_cli._update_status(), "in_container", lambda: False)
    home = tmp_path / "bot home"
    venv = home / "ea-system" / ".venv"
    venv.mkdir(parents=True)
    me = pwd.getpwuid(os.geteuid()).pw_name
    again = {"version": "v9.9.1", "why": "the pinned install failed [index]", "final": False, "retry_at": 0}
    live, private, ea = _updater_layout(tmp_path, again)

    for holder in (me, "root", "made-up-admin", "#4242"):
        for args in ((live, private, ea), ()):
            kind, text = claude_cli.resident_fix(venv, *args, holder=holder)
            assert kind in ("updater", "owner") and str(home) not in text and "sudo" not in text, text
    kind, text = claude_cli.resident_fix(venv, live, private, ea, holder="")
    assert kind == "pip"
    assert shlex.split(text.removeprefix("run: ")) == [
        "sudo", "-u", "ea-bot", str(venv / "bin" / "python3"), "-m", "pip", "install", "-r",
        str(venv.parent / "requirements.txt")]
    # the holder read from the folder: this account holds it, ea-bot is another
    _ea_bot_is(monkeypatch, os.geteuid() + 4242)
    kind, text = claude_cli.resident_fix(venv, live, private, ea)
    assert kind == "updater" and str(home) not in text and "-m pip" not in text, text
    _ea_bot_is(monkeypatch, os.geteuid())
    assert claude_cli.resident_fix(venv, live, private, ea)[0] == "pip"


def _pdf_level(monkeypatch, choice):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ea_doctor_pdf", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.path.insert(0, str(REPO / "preprocessor"))
    import pdf_child
    import pdf_fallback

    def choose(refresh=False):
        if isinstance(choice, BaseException):
            raise choice
        return choice
    monkeypatch.setattr(pdf_child, "choose", choose)
    monkeypatch.setattr(pdf_fallback, "probe", lambda user="", runner=None: "nnp+seccomp")
    mod.RESULTS.clear()
    mod.check_pdf_reader()
    [r] = mod.RESULTS
    assert r["name"] == "PDF reader"
    return r


def test_the_doctor_names_the_level_a_sender_s_pdf_is_read_at(monkeypatch):
    """The sandbox passes; the separated fallback and no read at all are
    warnings that say what holds and what to change; an error in the
    choice reads as not read (#662)."""
    r = _pdf_level(monkeypatch, {"level": "sandboxed", "confined": "landlock-8+seccomp", "tool": "",
                                 "user": "", "why": ""})
    assert (r["status"], r["detail"]) == ("PASS", "sandboxed (landlock-8+seccomp)")
    r = _pdf_level(monkeypatch, {"level": "separated", "confined": "no-landlock+seccomp",
                                 "tool": "/usr/bin/pdftotext", "user": "made-up-assistant", "why": "no sandbox here"})
    assert r["status"] == "WARN" and r["detail"].startswith("separated fallback: no sandbox here")
    assert "as the assistant account (made-up-assistant)" in r["detail"] and "nnp+seccomp" in r["detail"]
    assert "could read what that account can read" in r["detail"] and "Landlock" in r["fix"]
    r = _pdf_level(monkeypatch, {"level": "separated", "confined": "no-sandbox-exec",
                                 "tool": "/usr/bin/pdftotext", "user": "", "why": "no sandbox here"})
    assert "reads in a separate, limited process as you" in r["detail"]
    r = _pdf_level(monkeypatch, {"level": "not-read", "confined": "no-landlock+no-seccomp", "tool": "",
                                 "user": "", "why": "no sandbox here and no pdftotext"})
    assert r["status"] == "WARN" and r["detail"].startswith("not read: no sandbox here and no pdftotext")
    assert "poppler-utils" in r["fix"]
    r = _pdf_level(monkeypatch, RuntimeError("made up"))
    assert r["status"] == "WARN" and r["detail"] == "not read: the level could not be chosen (RuntimeError)"


def test_every_run_of_the_host_prints_the_pdf_row_and_ci_skips_it():
    """A quick run printed no "PDF reader" row: `--ci` checks only the
    templates, so it skips every check of the host, this row included.
    Every other run in a login that opens the settings prints it, PASS or
    WARN, at any level."""
    import ast
    tree = ast.parse(DOCTOR.read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    host = [n for n in ast.walk(main) if isinstance(n, ast.If) and ast.unparse(n.test) == "readable and (not a.ci)"]
    called = {c.func.id for n in host for c in ast.walk(n)
              if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    assert "check_pdf_reader" in called and "check_pdf_reader" in {
        c.func.id for c in ast.walk(main) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
    outside = [c for c in main.body if not isinstance(c, ast.If) and "check_pdf_reader" in ast.unparse(c)]
    assert outside == []


def test_a_plugin_whose_secrets_went_on_sudos_line_is_told_to_rotate_them(tmp_path, monkeypatch):
    """Runs before the runner kept a plugin's secrets off the command line
    put them on sudo's, which the system's sudo log keeps. The doctor
    names each plugin that ran then (a run log dated before the runner's
    mark) and still has the same .env.secrets, from names and times only,
    and the line goes once the file is newer than that run."""
    import importlib.util
    import time
    spec = importlib.util.spec_from_file_location("ea_doctor_rotation", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ea, priv = tmp_path / "ea", tmp_path / "private"
    now = time.time()
    day = 86400

    def plugin(name, *, secrets_at, runs, mark_at=None):
        d = ea / "plugins" / name
        d.mkdir(parents=True)
        if secrets_at is not None:
            (d / ".env.secrets").write_text("MADE_UP_TOKEN=made-up\n")
            os.utime(d / ".env.secrets", (secrets_at, secrets_at))
        logs = priv / "logs" / "plugins" / name
        logs.mkdir(parents=True)
        for at in runs:
            f = logs / time.strftime("%Y-%m-%d.log", time.localtime(at))
            f.write_text("[t] Starting plugin run\n")
            os.utime(f, (at, at))
        if mark_at is not None:
            (logs / mod.SECRETS_OFF_ARGV_MARK).write_text("")
            os.utime(logs / mod.SECRETS_OFF_ARGV_MARK, (mark_at, mark_at))

    plugin("old-runs", secrets_at=now - 30 * day, runs=[now - 10 * day, now - day], mark_at=now - day)
    plugin("never-switched", secrets_at=now - 30 * day, runs=[now - 10 * day])
    plugin("rotated", secrets_at=now - 2 * day, runs=[now - 10 * day, now - 5 * day], mark_at=now - day)
    plugin("new-only", secrets_at=now - 30 * day, runs=[now - 2 * day], mark_at=now - 3 * day)
    plugin("no-secrets", secrets_at=None, runs=[now - 10 * day], mark_at=now - day)
    monkeypatch.setattr(mod, "_others_read_system_log", lambda: False)
    mod.RESULTS.clear()
    mod.check_plugin_secret_rotation(ea, priv)
    assert mod.RESULTS == [], "nobody else can read the log, so there is nothing to do"
    monkeypatch.setattr(mod, "_others_read_system_log", lambda: True)
    mod.check_plugin_secret_rotation(ea, priv)
    named = {r["name"]: r for r in mod.RESULTS}
    assert set(named) == {"plugin old-runs: rotate its secrets",
                          "plugin never-switched: rotate its secrets"}, named
    row = named["plugin old-runs: rotate its secrets"]
    assert row["status"] == "WARN" and "sudo" in row["detail"] and "made-up" not in json.dumps(row)


def test_who_else_can_read_the_systems_log(monkeypatch):
    """Another administrator, another member of the log's group and a user
    whose own group it is count. The owner, root and a service account that
    cannot sign in do not. A list that cannot be read counts as somebody."""
    import grp
    import importlib.util
    import pwd
    from types import SimpleNamespace as NS
    spec = importlib.util.spec_from_file_location("ea_doctor_log_readers", DOCTOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    me = os.getuid()

    def user(name, uid, gid=5000, shell="/bin/bash"):
        return NS(pw_name=name, pw_uid=uid, pw_gid=gid, pw_shell=shell)

    def group(name, gid, *members):
        return NS(gr_name=name, gr_gid=gid, gr_mem=list(members))

    owner = user("owner", me)
    daemon = user("logger", 101, shell="/usr/sbin/nologin")
    assistant = user("assistant", me + 1)
    guest = user("guest", me + 2)

    def ask(users, groups):
        monkeypatch.setattr(pwd, "getpwall", lambda: [user("root", 0, 0), *users])
        monkeypatch.setattr(grp, "getgrall", lambda: groups)
        return mod._others_read_system_log()

    alone = [group("sudo", 27, "owner"), group("adm", 4, "logger", "owner"), group("games", 60, "guest")]
    assert ask([owner, daemon, assistant, guest], alone) is False
    assert ask([owner, guest], [group("sudo", 27, "owner", "guest")]) is True
    assert ask([owner, guest], [group("systemd-journal", 9, "guest")]) is True
    assert ask([owner, user("guest", me + 2, gid=4)], [group("adm", 4)]) is True
    assert ask([owner], [group("wheel", 10, "owner", "from-a-directory")]) is True

    def broken():
        raise OSError("no list")
    monkeypatch.setattr(pwd, "getpwall", broken)
    assert mod._others_read_system_log() is True


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
