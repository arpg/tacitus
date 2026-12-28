#!/usr/bin/env python3
"""Tests for preprocessor/sentinel.py (dead-man's switch).

The sentinel is the independent cron observer that notices a chat bot
left dead or disabled with nothing watching. These tests pin each
check's pass/fail logic, the fingerprint anti-spam, the fallback-channel
path, and the recovery message.
"""

import json
import os
import sys
import tempfile

# A temp path with no symlinked ancestor: the tree checks open each
# component without following a link, and macOS puts /var behind one.
tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
# Sandbox before import: owner_trust counts a process whose EA_DIR is the
# live tree as the owner, and sentinel then reads shared state with the
# resident's access, which cannot reach this test's temp files.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-sentinel-")
sys.path.insert(0, str(HERE.parent / "preprocessor"))

import sentinel  # noqa: E402
import sentinel_host  # noqa: E402

_REAL_EXPECTED = sentinel._expected


@pytest.fixture(autouse=True)
def _a_host_with_the_reports(monkeypatch):
    """A test runs as on a Linux host whose schedule has every report, with
    no wait between two looks; the per-kind tests below say otherwise."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    monkeypatch.setattr(sentinel, "_expected", lambda agent: True)
    monkeypatch.setattr(sentinel, "LOOK_WAIT_S", 0)


def _setup(tmp: Path):
    """Point sentinel at a temp EA_DIR layout."""
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    (tmp / "logs").mkdir(parents=True, exist_ok=True)
    sentinel.EA_DIR = tmp
    sentinel.STATE_FILE = tmp / "state" / "sentinel-state.json"
    sentinel.BOOTSTRAP_FILE = tmp / "state" / "bootstrap.json"
    sentinel.POST_SUCCESS_FILE = tmp / "state" / "agent-post-success.json"
    sentinel.LAST_RUN_FILE = tmp / "state" / "agent-last-run.json"
    sentinel.DEFERRED_FILE = tmp / "state" / "deferred-posts.json"
    sentinel.LEDGER_SYNC_LOG = tmp / "logs" / "ledger-sync.log"
    sentinel.LOG_DIR = tmp / "logs"
    sentinel.SENTINEL_LOG = tmp / "logs" / "sentinel.log"
    sentinel.CRONTAB_MASTER = tmp / "crontab.master"


class _FakeProc:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _fake_systemctl(mapping):
    """Return a fake subprocess.run keyed on the systemctl verb."""
    def run(cmd, **kw):
        if cmd[0] == "crontab":
            return _FakeProc(mapping.get("crontab -l", ""))
        key = " ".join(c for c in cmd[1:] if not c.startswith("-")
                       or c == "--user")
        for k, v in mapping.items():
            if k in " ".join(cmd):
                return _FakeProc(v)
        return _FakeProc("")
    return run


# ---------------------------------------------------------------------------
# Service checks
# ---------------------------------------------------------------------------

def test_service_active_ok():
    orig = sentinel.subprocess.run
    sentinel.subprocess.run = _fake_systemctl({"is-active": "active"})
    try:
        ok, detail = sentinel.check_service_active()
        assert ok, detail
    finally:
        sentinel.subprocess.run = orig


def test_service_inactive_fails():
    orig = sentinel.subprocess.run
    sentinel.subprocess.run = _fake_systemctl({"is-active": "inactive"})
    try:
        ok, detail = sentinel.check_service_active()
        assert not ok
        assert "NOT listening" in detail
    finally:
        sentinel.subprocess.run = orig


def test_service_disabled_fails():
    orig = sentinel.subprocess.run
    sentinel.subprocess.run = _fake_systemctl({"is-enabled": "disabled"})
    try:
        ok, detail = sentinel.check_service_enabled()
        assert not ok
        assert "reboot" in detail
    finally:
        sentinel.subprocess.run = orig


def test_duplicate_user_unit_fails():
    orig = sentinel.subprocess.run
    sentinel.subprocess.run = _fake_systemctl({"--user is-active": "active",
                                               "is-active": "active"})
    try:
        ok, detail = sentinel.check_no_user_unit()
        assert not ok
        assert "duplicate" in detail.lower()
    finally:
        sentinel.subprocess.run = orig


# ---------------------------------------------------------------------------
# Briefing-posted check
# ---------------------------------------------------------------------------

def _fake_local_now(dt):
    return lambda: dt


def test_briefing_new_install_grace():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        # POST_SUCCESS_FILE absent entirely -> pass quietly
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 10, 0))
        try:
            ok, detail = sentinel.check_briefing_posted()
        finally:
            sentinel._local_now = orig
        assert ok
        assert "new install" in detail


def test_briefing_posted_today_ok():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        now = datetime(2026, 6, 10, 10, 0)  # Wednesday 10:00
        sentinel._local_now = _fake_local_now(now)
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"morning-briefing": {"date": "2026-06-10", "ts": "x"}}))
            ok, detail = sentinel.check_briefing_posted()
            assert ok, detail
        finally:
            sentinel._local_now = orig


def test_briefing_ran_but_post_failed():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 10, 0))
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"morning-briefing": {"date": "2026-06-09", "ts": "x"}}))
            sentinel.LAST_RUN_FILE.write_text(json.dumps(
                {"morning-briefing": "2026-06-10"}))
            ok, detail = sentinel.check_briefing_posted()
            assert not ok
            assert "post never" in detail.lower() or "post" in detail
            assert "RAN" in detail
        finally:
            sentinel._local_now = orig


def test_briefing_never_ran():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 10, 0))
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"morning-briefing": {"date": "2026-06-09", "ts": "x"}}))
            ok, detail = sentinel.check_briefing_posted()
            assert not ok
            assert "NEVER RAN" in detail
        finally:
            sentinel._local_now = orig


def test_briefing_bootstrap_grace_regression_20260609():
    """A missing key must be excused while the marker file is younger
    than one agent cycle. The first agent to write the file ends the
    per-file grace with only its own key, so every other agent's key is
    absent and would otherwise read as 'RAN but post never
    succeeded'."""
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 9, 15, 10))  # Tue
        try:
            # marker file exists but has ONLY afternoon-catchup (just ran)
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-09", "ts": "x"}}))
            # the briefing DID run today (gate marker), pre-marker-system
            sentinel.LAST_RUN_FILE.write_text(json.dumps(
                {"morning-briefing": "2026-06-09"}))
            ok, detail = sentinel.check_briefing_posted()
            assert ok, f"bootstrap grace must apply: {detail}"
            assert "grace" in detail
            # the weekly audit check gets the same grace
            ok, detail = sentinel.check_weekly_audit()
            assert ok, f"weekly bootstrap grace must apply: {detail}"
        finally:
            sentinel._local_now = orig


def test_briefing_missing_key_after_grace_fails():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 11, 10, 0))  # Thu
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-10", "ts": "x"}}))
            # bootstrap anchor 30h ago -> daily grace (26h) expired
            sentinel.BOOTSTRAP_FILE.parent.mkdir(parents=True, exist_ok=True)
            sentinel.BOOTSTRAP_FILE.write_text(json.dumps(
                {"marker_first_seen_ts": time.time() - 30 * 3600}))
            sentinel.LAST_RUN_FILE.write_text(json.dumps(
                {"morning-briefing": "2026-06-11"}))
            ok, detail = sentinel.check_briefing_posted()
            assert not ok, "grace must expire after one daily cycle"
            assert "RAN" in detail
            # weekly grace (8d) still active at 30h
            ok, detail = sentinel.check_weekly_audit()
            assert ok, detail
        finally:
            sentinel._local_now = orig


def test_weekly_missing_key_after_8d_fails():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
            {"morning-briefing": {"date": "2026-06-20", "ts": "x"}}))
        sentinel.BOOTSTRAP_FILE.parent.mkdir(parents=True, exist_ok=True)
        sentinel.BOOTSTRAP_FILE.write_text(json.dumps(
            {"marker_first_seen_ts": time.time() - 9 * 24 * 3600}))
        ok, detail = sentinel.check_weekly_audit()
        assert not ok, "weekly grace must expire after 8 days"


def test_bootstrap_anchor_persists():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        sentinel.POST_SUCCESS_FILE.write_text("{}")
        age1 = sentinel._marker_system_age_hours()
        assert age1 is not None and age1 < 0.1
        anchored = json.loads(sentinel.BOOTSTRAP_FILE.read_text())
        # Second call must reuse the anchor, not re-stamp it
        sentinel._marker_system_age_hours()
        assert json.loads(sentinel.BOOTSTRAP_FILE.read_text()) == anchored


def test_briefing_weekend_skip():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 13, 10, 0))  # Saturday
        try:
            sentinel.POST_SUCCESS_FILE.write_text("{}")
            ok, detail = sentinel.check_briefing_posted()
            assert ok
            assert "weekend" in detail
        finally:
            sentinel._local_now = orig


def test_briefing_before_nine_skip():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        _setup(tmp)
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 7, 0))
        try:
            sentinel.POST_SUCCESS_FILE.write_text("{}")
            ok, detail = sentinel.check_briefing_posted()
            assert ok
            assert "not due" in detail
        finally:
            sentinel._local_now = orig


# ---------------------------------------------------------------------------
# Heartbeat / queue / failures
# ---------------------------------------------------------------------------

def test_cron_heartbeat_fresh_ok():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.LEDGER_SYNC_LOG.write_text("ok\n")
        ok, detail = sentinel.check_cron_heartbeat()
        assert ok, detail


def test_cron_heartbeat_stale_fails():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.LEDGER_SYNC_LOG.write_text("old\n")
        old = time.time() - 3600
        import os
        os.utime(sentinel.LEDGER_SYNC_LOG, (old, old))
        ok, detail = sentinel.check_cron_heartbeat()
        assert not ok
        assert "STALE" in detail


def test_cron_heartbeat_missing_fails():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        ok, detail = sentinel.check_cron_heartbeat()
        assert not ok


def _gmail_backend(backend):
    import types
    real = sys.modules.get("accounts")
    fake = types.SimpleNamespace(configured=lambda kind: backend)
    sys.modules["accounts"] = fake
    return real


def _restore_accounts(real):
    if real is None:
        sys.modules.pop("accounts", None)
    else:
        sys.modules["accounts"] = real


def test_gmail_sign_in_ok_gone_nothing_to_read_and_outlook():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        real = _gmail_backend("gmail")
        try:
            sentinel.LEDGER_SYNC_LOG.write_text('{"checked": 3, "closed": 0}\n')
            assert sentinel.check_gmail_sign_in()[0]
            sentinel.LEDGER_SYNC_LOG.write_text(
                '{"error": "Could not get inbox folder: no Gmail sign-in for pat@example.test; run: x"}\n')
            ok, detail = sentinel.check_gmail_sign_in()
            assert not ok and "GONE" in detail and "example.test" not in detail
            sentinel.LEDGER_SYNC_LOG.write_text('{"checked": 0, "closed": 0}\n')
            assert sentinel.check_gmail_sign_in()[0]
            sentinel.LEDGER_SYNC_LOG.unlink()
            assert sentinel.check_gmail_sign_in()[0]
        finally:
            _restore_accounts(real)
        real = _gmail_backend("graph")
        try:
            sentinel.LEDGER_SYNC_LOG.write_text('{"error": "no Gmail sign-in for pat@example.test"}\n')
            ok, detail = sentinel.check_gmail_sign_in()
            assert ok and "does not apply" in detail
        finally:
            _restore_accounts(real)


def _tagger(tmp, cron, log=None, age_min=1):
    sentinel.TAGGER_LOG = tmp / "logs" / "mail-tagger.log"
    sentinel.subprocess.run = _fake_systemctl({"crontab -l": cron})
    if log is not None:
        sentinel.TAGGER_LOG.write_text(log)
        t = time.time() - age_min * 60
        os.utime(sentinel.TAGGER_LOG, (t, t))


TAGGER_CRON = "*/2 * * * * python3 /x/preprocessor/mail_tagger.py tick >> ~/log 2>&1\n"
RUN = "2026-01-02T03:04:05Z tagged=2 failed=0 skipped=0 flipped=0\n  needs-reply :: Secret subject\n"


def test_tagger_heartbeat_fresh_stale_failed_missing_and_absent():
    real_run = sentinel.subprocess.run
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _setup(tmp)
            _tagger(tmp, TAGGER_CRON, RUN)
            ok, detail = sentinel.check_tagger_heartbeat()
            assert ok and "Secret" not in detail
            _tagger(tmp, TAGGER_CRON, RUN, age_min=40)
            ok, detail = sentinel.check_tagger_heartbeat()
            assert not ok and "STALE" in detail
            _tagger(tmp, TAGGER_CRON, RUN + "Traceback (most recent call last):\n  File \"x\"\nValueError: Secret subject\n")
            ok, detail = sentinel.check_tagger_heartbeat()
            assert not ok and "failed" in detail and "Secret" not in detail
            _tagger(tmp, TAGGER_CRON, "2026-01-02T03:04:05Z mail_tagger: skipped; Graph throttled a recent tick (1 more to skip)\n")
            assert sentinel.check_tagger_heartbeat()[0]
            sentinel.TAGGER_LOG.unlink()
            ok, detail = sentinel.check_tagger_heartbeat()
            assert not ok and "never run" in detail
            _tagger(tmp, "0 * * * * python3 /x/ledger_sync.py check\n")
            ok, detail = sentinel.check_tagger_heartbeat()
            assert ok and "no mail tagger" in detail
    finally:
        sentinel.subprocess.run = real_run


def test_deferred_queue_stuck_fails():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.DEFERRED_FILE.write_text(json.dumps([{"text": "x"}]))
        import os
        old = time.time() - 13 * 3600
        os.utime(sentinel.DEFERRED_FILE, (old, old))
        ok, detail = sentinel.check_deferred_queue()
        assert not ok
        assert "STUCK" in detail


def test_deferred_queue_recent_ok():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.DEFERRED_FILE.write_text(json.dumps([{"text": "x"}]))
        ok, detail = sentinel.check_deferred_queue()
        assert ok, detail


def test_recent_failures_detects_fatal():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.BOOTSTRAP_FILE.write_text(json.dumps({"marker_first_seen_ts": time.time() - 9 * 86400}))
        (sentinel.LOG_DIR / "morning-briefing-20260610-040001.log").write_text(
            "starting...\nFATAL: preprocessor failed and no stale briefing\n")
        ok, detail = sentinel.check_recent_failures()
        assert not ok
        assert "FATAL" in detail


def test_recent_failures_clean_ok():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        (sentinel.LOG_DIR / "morning-briefing-20260610-040001.log").write_text(
            "starting...\nPosted to Slack.\nDone.\n")
        ok, detail = sentinel.check_recent_failures()
        assert ok, detail


# ---------------------------------------------------------------------------
# Crontab drift
# ---------------------------------------------------------------------------

def test_crontab_drift_detected():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.CRONTAB_MASTER.write_text("0 4 * * 1-5 /x/run.sh a\n")
        orig = sentinel.subprocess.run
        sentinel.subprocess.run = _fake_systemctl(
            {"crontab -l": "0 * * * 1-5 /x/run.sh a\n"})
        try:
            ok, detail = sentinel.check_crontab_drift()
            assert not ok
            assert "DRIFT" in detail
        finally:
            sentinel.subprocess.run = orig


def test_crontab_drift_names_the_lines_and_both_fixes():
    """The alert must say which jobs moved: reinstalling master is the wrong
    fix when the installed crontab holds the intended change."""
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        # Paths under the checkout the sentinel reads, so the "…/" shortening
        # holds in any worktree.
        root = str(sentinel.REPO_DIR)
        sentinel.CRONTAB_MASTER.write_text(f"0 20 * * 0 {root}/run-agent.sh weekly-audit --model opus\n")
        orig = sentinel.subprocess.run
        sentinel.subprocess.run = _fake_systemctl({"crontab -l": (
            f"0 20 * * 0 {root}/run-agent.sh weekly-audit --model claude-opus-5-5\n"
            f"30 3 * * * TOKEN=s3cret {root}/deploy/mirror/backup.sh\n")})
        try:
            ok, detail = sentinel.check_crontab_drift()
        finally:
            sentinel.subprocess.run = orig
        assert not ok and "2 line(s) only installed, 1 only in master" in detail
        assert "+ installed: 30 3 * * * TOKEN=… …/deploy/mirror/backup.sh" in detail
        assert "- master: 0 20 * * 0 …/run-agent.sh weekly-audit --model opus" in detail
        assert "s3cret" not in detail
        assert "crontab -l >" in detail and "if master is" in detail


def test_deploy_integrity_drift_and_match(monkeypatch):
    # Three-legged check: repo HEAD == deployed HEAD == running-instance
    # commit. Uses two throwaway git repos + a fake instance stamp.
    import subprocess as sp
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        monkeypatch.setenv("EA_LIVE_DIR", str(tmp / "no-live"))  # never the host's services tree
        repo, dep = tmp / "repo", tmp / "dep"
        for i, d in enumerate((repo, dep)):
            d.mkdir()
            sp.run(["git", "-C", str(d), "init", "-q"], check=True)
            # the deploy tree must be owner-only, as on the live host
            d.chmod(0o755)
            (d / ".git").chmod(0o755)
            # distinct messages: same-second identical empty commits would
            # hash IDENTICALLY and defeat the drift assertion
            sp.run(["git", "-C", str(d), "-c", "user.email=t@t",
                    "-c", "user.name=t", "commit", "-q", "--allow-empty",
                    "-m", f"x{i}"], check=True)
        inst = tmp / "bot-instance.json"
        orig = (sentinel.REPO_DIR, sentinel.DEPLOY_DIR,
                sentinel.BOT_INSTANCE_FILE)
        sentinel.REPO_DIR, sentinel.DEPLOY_DIR = repo, dep
        sentinel.BOT_INSTANCE_FILE = inst
        try:
            # different HEADs (independent repos) -> DRIFT
            ok, msg = sentinel.check_deploy_integrity()
            assert not ok and "DEPLOY DRIFT" in msg
            # same repo for both -> match; no stamp -> soft-pass
            sentinel.DEPLOY_DIR = repo
            ok, msg = sentinel.check_deploy_integrity()
            assert ok and "no bot-instance stamp" in msg
            # stale instance stamp -> FAIL
            head = sp.run(["git", "-C", str(repo), "rev-parse", "--short",
                           "HEAD"], capture_output=True, text=True
                          ).stdout.strip()
            inst.write_text(json.dumps({"commit": "deadbee", "pid": 1}))
            ok, msg = sentinel.check_deploy_integrity()
            assert not ok and "STALE BOT INSTANCE" in msg
            # the deploy hook is waiting for in-flight dispatches before
            # restarting onto this commit -> not stale, no action
            pending = tmp / "deploy-pending.json"
            orig_pending = sentinel.DEPLOY_PENDING_FILE
            sentinel.DEPLOY_PENDING_FILE = pending
            try:
                import time as _t
                pending.write_text(json.dumps({"commit": head, "since": _t.time() - 300}))
                ok, msg = sentinel.check_deploy_integrity()
                assert ok and "restart pending" in msg
                # a stamp for another commit, or one older than the hook's
                # wait, does not excuse the stale instance
                pending.write_text(json.dumps({"commit": "0000000", "since": _t.time()}))
                ok, msg = sentinel.check_deploy_integrity()
                assert not ok and "STALE BOT INSTANCE" in msg
                pending.write_text(json.dumps({"commit": head, "since": _t.time() - 3600}))
                ok, msg = sentinel.check_deploy_integrity()
                assert not ok and "STALE BOT INSTANCE" in msg
            finally:
                sentinel.DEPLOY_PENDING_FILE = orig_pending
            # matching stamp -> OK
            inst.write_text(json.dumps({"commit": head, "pid": 1}))
            ok, msg = sentinel.check_deploy_integrity()
            assert ok and "deploy integrity OK" in msg
        finally:
            (sentinel.REPO_DIR, sentinel.DEPLOY_DIR,
             sentinel.BOT_INSTANCE_FILE) = orig


def test_deploy_integrity_on_the_updaters_release_layout(monkeypatch):
    """With the services' tree a link to a release (docs/updates.md), the
    release's commit is what the deployed copy must match, not the
    checkout's HEAD. A temp link and a made-up `.deployed-commit` stand in
    for the host's /opt/ea-system."""
    import subprocess as sp
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        repo, dep, release = tmp / "checkout", tmp / "dep", tmp / "releases" / "r1"
        release.mkdir(parents=True)
        for i, d in enumerate((repo, dep)):
            d.mkdir()
            sp.run(["git", "-C", str(d), "init", "-q"], check=True)
            d.chmod(0o755)
            (d / ".git").chmod(0o755)
            sp.run(["git", "-C", str(d), "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "--allow-empty", "-m", f"y{i}"], check=True)
        head = sp.run(["git", "-C", str(dep), "rev-parse", "--short", "HEAD"],
                      capture_output=True, text=True).stdout.strip()
        live = tmp / "live"
        live.symlink_to(release)
        monkeypatch.setenv("EA_LIVE_DIR", str(live))
        monkeypatch.setattr(sentinel, "REPO_DIR", repo)  # a checkout at another commit
        monkeypatch.setattr(sentinel, "DEPLOY_DIR", dep)
        monkeypatch.setattr(sentinel, "BOT_INSTANCE_FILE", tmp / "bot-instance.json")
        (release / ".deployed-commit").write_text(head + "\n")
        ok, msg = sentinel.check_deploy_integrity()
        assert ok and "no bot-instance stamp" in msg, msg
        (release / ".deployed-commit").write_text("abcdef0\n")
        ok, msg = sentinel.check_deploy_integrity()
        assert not ok and "DEPLOY DRIFT" in msg and "abcdef0" in msg, msg


def test_crontab_drift_ignores_self_managed():
    # A self-managing tool (hft) rewrites its own '# hft-managed' lines; that
    # must NOT register as drift, while a change to a tracked line still would.
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        sentinel.CRONTAB_MASTER.write_text(
            "0 4 * * 1-5 /x/run.sh a\n"
            "0 11 * * 1-5 /hft/bin/hft supervise  # hft-managed\n")
        orig = sentinel.subprocess.run
        sentinel.subprocess.run = _fake_systemctl(
            {"crontab -l":
             "0 4 * * 1-5 /x/run.sh a\n"
             "5 8 * * 5 /hft/bin/hft pairs-review  # hft-managed\n"})
        try:
            ok, detail = sentinel.check_crontab_drift()
            assert ok, detail  # hft lines differ but are self-managed
        finally:
            sentinel.subprocess.run = orig


def test_crontab_match_ok():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        content = "# comment\n0 4 * * 1-5 /x/run.sh a\n"
        sentinel.CRONTAB_MASTER.write_text(content)
        orig = sentinel.subprocess.run
        sentinel.subprocess.run = _fake_systemctl(
            {"crontab -l": "# different comment ok\n0 4  * * 1-5  /x/run.sh a\n"})
        try:
            ok, detail = sentinel.check_crontab_drift()
            assert ok, detail  # comments + whitespace normalized away
        finally:
            sentinel.subprocess.run = orig


# ---------------------------------------------------------------------------
# Resident auth check: ea-bot OAuth token lapse
# ---------------------------------------------------------------------------

def _login_probe(logged_in, lost_in_log=False):
    """Fake the two probes: the CLI's answer and the bot log. Claude alone
    is set up."""
    orig = (sentinel._ea_bot_logged_in, sentinel._login_lost_in_bot_log, sentinel._models_watched)
    sentinel._models_watched = lambda: ["claude"]
    sentinel._ea_bot_logged_in = lambda: logged_in
    sentinel._login_lost_in_bot_log = lambda: lost_in_log
    return orig


def _restore(orig):
    (sentinel._ea_bot_logged_in, sentinel._login_lost_in_bot_log, sentinel._models_watched) = orig


def test_ea_bot_login_gone_fails_with_the_fix(monkeypatch):
    """The CLI's own word decides. The detail carries the one restoring
    command."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    orig = _login_probe(False)
    try:
        ok, detail = sentinel.check_ea_bot_login()
        assert not ok
        assert "not logged in" in detail.lower()
        assert "sudo -u ea-bot" in detail and detail.endswith("claude auth login")
    finally:
        _restore(orig)


def test_ea_bot_login_present_ok():
    orig = _login_probe(True)
    try:
        ok, detail = sentinel.check_ea_bot_login()
        assert ok, detail
        assert "login present" in detail
    finally:
        _restore(orig)


def test_ea_bot_login_nothing_readable_skips():
    """Fail-open: no sudo grant or no binary must never page or crash."""
    orig = _login_probe(None)
    try:
        ok, detail = sentinel.check_ea_bot_login()
        assert ok
        assert "skipped" in detail
    finally:
        _restore(orig)


def test_a_claude_that_is_not_set_up_is_not_asked_about():
    orig = _login_probe(False, lost_in_log=True)
    try:
        for up in (["codex"], []):
            sentinel._models_watched = lambda: up
            assert sentinel.check_ea_bot_login() == (True, "Claude is not set up here; check does not apply")
        sentinel._models_watched = lambda: None      # not readable: looked at
        assert not sentinel.check_ea_bot_login()[0]
    finally:
        _restore(orig)


@pytest.fixture
def codex_sign_in(monkeypatch):
    """Codex alone is set up; `found[account]` is each sign-in's state,
    `claude` that of ea-bot's Claude and `owner_claude` that of the owner's.
    Codex has every task, and no plugin needs Claude."""
    import claude_cli
    import claude_login
    import codex_login as cl
    import model_routing
    import plugin_registry
    found = {"claude_sorts": False, "claude_refused": False,
             cl.ASSISTANT: cl.SIGNED_IN, cl.OWNER: cl.SIGNED_IN, "sorts": True, "up": ["codex"],
             "claude": True, "owner_claude": True, "chat": "codex", "plugins": False}
    monkeypatch.setattr(sentinel, "_models_watched", lambda: found["up"])
    monkeypatch.setattr(sentinel, "_claude_login", lambda: (found["claude"], "made up"))
    monkeypatch.setattr(claude_cli, "owner_signed_in", lambda: found["owner_claude"])
    monkeypatch.setattr(model_routing, "hosted_ready", lambda home=None: {k: k in found["up"] for k in ("claude", "codex")})
    monkeypatch.setattr(model_routing, "hosted_model",
                        lambda task, **kw: found["chat"] if task == "chat" else "codex")
    monkeypatch.setattr(plugin_registry, "claude_writes", lambda: found["plugins"])
    monkeypatch.setattr(cl, "state", lambda account: found[account])
    monkeypatch.setattr(cl, "owner_used", lambda: found["sorts"])
    monkeypatch.setattr(claude_login, "owner_used", lambda: found["claude_sorts"])
    monkeypatch.setattr(claude_login, "owner_refused", lambda: found["claude_refused"])
    return found


def test_a_lost_codex_sign_in_alerts_with_the_account_and_the_step(codex_sign_in):
    import codex_login as cl
    assert sentinel.check_ea_bot_codex_login()[0] and sentinel.check_owner_codex_login()[0]
    for gone in (cl.SIGNED_OUT, cl.REFUSED):
        codex_sign_in.update({cl.ASSISTANT: gone, cl.OWNER: cl.SIGNED_IN})
        ok, detail = sentinel.check_ea_bot_codex_login()
        assert not ok and "ea-bot's Codex is signed out" in detail
        assert "sudo -u ea-bot" in detail and "login --device-auth" in detail and "Claude" not in detail
        assert sentinel.check_ea_bot_codex_login() == (ok, detail), "the same words, so one alert"
        assert sentinel.check_owner_codex_login()[0]
        codex_sign_in.update({cl.ASSISTANT: cl.SIGNED_IN, cl.OWNER: gone})
        ok, detail = sentinel.check_owner_codex_login()
        assert not ok and "your own Codex" in detail and "sudo" not in detail
        assert sentinel.check_ea_bot_codex_login()[0]


def test_a_codex_that_gives_no_answer_or_has_no_work_alerts_nobody(codex_sign_in):
    import codex_login as cl
    codex_sign_in.update({cl.ASSISTANT: cl.UNKNOWN, cl.OWNER: cl.UNKNOWN})
    assert sentinel.check_ea_bot_codex_login()[0] and sentinel.check_owner_codex_login()[0]
    codex_sign_in.update({cl.ASSISTANT: cl.SIGNED_OUT, cl.OWNER: cl.SIGNED_OUT, "sorts": False})
    assert sentinel.check_owner_codex_login()[0], "its sign-in is the owner's own affair"
    for up, says in ((["claude"], "does not apply"), (None, "check skipped")):
        codex_sign_in.update({"up": up, "sorts": True})
        for ok, detail in (sentinel.check_ea_bot_codex_login(), sentinel.check_owner_codex_login()):
            assert ok and says in detail


@pytest.mark.parametrize("gone", ["signed-out", "refused"])
def test_the_other_model_does_the_work_only_while_its_own_sign_in_works(codex_sign_in, gone):
    """ea-bot's Codex leans on ea-bot's Claude, the owner's Codex on the
    owner's Claude. With both lost, neither alert names a stand-in."""
    import codex_login as cl
    gone = {"signed-out": cl.SIGNED_OUT, "refused": cl.REFUSED}[gone]
    codex_sign_in.update({cl.ASSISTANT: gone, cl.OWNER: gone, "up": ["claude", "codex"]})
    assert sentinel.CODEX_COVERED in sentinel.check_ea_bot_codex_login()[1]
    assert sentinel.CODEX_COVERED in sentinel.check_owner_codex_login()[1]
    codex_sign_in["claude"] = False
    ok, detail = sentinel.check_ea_bot_codex_login()
    assert not ok and "Claude" not in detail
    ok, detail = sentinel.check_ea_bot_login()
    assert not ok and sentinel.CLAUDE_SPARE not in detail
    assert sentinel.CODEX_COVERED in sentinel.check_owner_codex_login()[1], "the owner's own Claude sorts the mail"
    codex_sign_in["claude"] = True
    for lost in ({"owner_claude": False}, {"owner_claude": True, "claude_refused": True}):
        codex_sign_in.update(lost)
        assert sentinel.CODEX_COVERED in sentinel.check_ea_bot_codex_login()[1]
        ok, detail = sentinel.check_owner_codex_login()
        assert not ok and "Claude" not in detail
        assert sentinel.check_owner_claude_login()[0], "Codex is to sort the mail, so one alert"


@pytest.mark.parametrize("docker, step", [(False, "claude auth login"),
                                          (True, "docker compose run --rm owner claude auth login")])
def test_a_lost_claude_that_sorts_the_mail_alerts_with_the_step(codex_sign_in, monkeypatch, docker, step):
    import claude_login
    monkeypatch.setenv("EA_CONTAINER", "docker" if docker else "")
    monkeypatch.setattr(claude_login, "bounded", lambda *a, **k: pytest.fail("a program started"))
    codex_sign_in.update({"up": ["claude"], "sorts": False, "claude_sorts": True})
    assert sentinel.check_owner_claude_login()[0], "nothing says that it is lost"
    codex_sign_in["claude_refused"] = True
    ok, detail = sentinel.check_owner_claude_login()
    assert not ok and "your own Claude" in detail and detail.endswith(f"; fix: {step}")
    assert "ends once mail is sorted again" in detail
    assert sentinel.check_owner_claude_login() == (ok, detail), "the same words, so one alert"
    assert sentinel.check_ea_bot_login()[0] and sentinel.check_owner_codex_login()[0], "one alert, not two"


def test_a_claude_that_sorts_no_mail_alerts_nobody(codex_sign_in):
    """Mail sorting is off, or a local model or Codex does it."""
    codex_sign_in.update({"up": ["claude", "codex"], "claude_refused": True})
    assert "does not apply" in sentinel.check_owner_claude_login()[1]
    codex_sign_in["up"] = None
    ok, detail = sentinel.check_owner_claude_login()
    assert ok and "check skipped" in detail
    for up in (["codex"], []):
        codex_sign_in.update({"up": up, "claude_sorts": True})
        assert sentinel.check_owner_claude_login() == (True, "Claude is not set up here; check does not apply")


def test_a_lost_claude_stops_nothing_only_where_no_work_needs_it(codex_sign_in):
    import codex_login as cl
    codex_sign_in.update({"up": ["claude", "codex"], "claude": False})
    ok, detail = sentinel.check_ea_bot_login()
    assert not ok and sentinel.CLAUDE_SPARE in detail
    for needs in ({"chat": "claude"}, {"plugins": True}, {cl.ASSISTANT: cl.SIGNED_OUT}, {"up": ["claude"]}):
        was = dict(codex_sign_in)
        codex_sign_in.update(needs)
        ok, detail = sentinel.check_ea_bot_login()
        assert not ok and sentinel.CLAUDE_SPARE not in detail, needs
        codex_sign_in.update(was)


def test_a_turn_that_met_a_refused_token_alerts_though_the_cli_says_logged_in(monkeypatch):
    """`claude auth status` reports a stored token as a login whatever the
    server says of it (2026-10-25: a three-character paste, every turn a
    401). The bot's log line is the signal, within the window."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    orig = _login_probe(True, lost_in_log=True)
    try:
        ok, detail = sentinel.check_ea_bot_login()
        assert not ok
        assert "ea-bot-token.sh" in detail and detail.endswith("claude auth login")
    finally:
        _restore(orig)


@pytest.mark.parametrize("probe", [(True, True), (False,)])
def test_a_lost_claude_login_names_the_step_of_this_kind_of_install(monkeypatch, probe):
    """Docker: the compose command, and no script. A Mac: the script that
    makes the new token, once, by its full path."""
    script = f"bash {Path(sentinel.__file__).resolve().parent.parent}/scripts/install/ea-bot-token.sh"
    orig = _login_probe(*probe)
    try:
        monkeypatch.setattr(sys, "platform", "darwin")
        ok, detail = sentinel.check_ea_bot_login()
        assert not ok and detail.endswith(script) and detail.count("ea-bot-token.sh") == 1
        assert "sudo" not in detail and "browser login" not in detail
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("EA_CONTAINER", "docker")
        ok, detail = sentinel.check_ea_bot_login()
        assert not ok and detail.endswith("docker compose run --rm agent claude auth login")
        assert "sudo" not in detail and "ea-bot-token.sh" not in detail
    finally:
        _restore(orig)


def test_the_bot_log_signal_has_a_window():
    import tempfile
    import time as _time
    orig_dir = sentinel.LOG_DIR
    with tempfile.TemporaryDirectory() as td:
        sentinel.LOG_DIR = Path(td)
        try:
            log = Path(td) / sentinel.BOT_LOG
            assert sentinel._login_lost_in_bot_log() is False          # no log
            old = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(_time.time() - 3 * 3600))
            now = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime())
            log.write_text(f"{old},000 ERROR [mono] ea-bot's Claude login is gone: the CLI answered 'Not logged in'\n"
                           f"{now},000 INFO [mono] done in 3.0s\n")
            assert sentinel._login_lost_in_bot_log() is False          # too old
            log.write_text(log.read_text()
                           + f"{now},000 ERROR [mono] ea-bot's Claude login is gone: the CLI answered 'API Error: 401'\n")
            assert sentinel._login_lost_in_bot_log() is True
            signed_in = sentinel._claude_signed_in_at
            sentinel._claude_signed_in_at = lambda: _time.time() + 1    # a sign-in from the chat since
            try:
                assert sentinel._login_lost_in_bot_log() is False
            finally:
                sentinel._claude_signed_in_at = signed_in
        finally:
            sentinel.LOG_DIR = orig_dir


def test_ea_bot_login_is_checked_on_every_install():
    """The old check ran only in resident mode, which is off, so a lost
    login went unreported for hours. The new one has no such gate."""
    names = [n for n, _ in sentinel.CHECKS]
    assert {"ea_bot_login", "ea_bot_codex_login", "owner_codex_login", "owner_claude_login"} <= set(names)
    assert "resident_auth" not in names


# ---------------------------------------------------------------------------
# Alert plumbing: fingerprint anti-spam, fallback, recovery
# ---------------------------------------------------------------------------

class _PostRecorder:
    def __init__(self, results=None):
        self.calls = []
        self.results = results or {}

    def post_to_chat(self, channel_key, text, blocks=None,
                      priority="normal", _bypass_quiet=False, light=""):
        self.calls.append({"channel": channel_key, "text": text,
                           "priority": priority, "bypass": _bypass_quiet, "light": light})
        return self.results.get(channel_key, True)


def _run_with_failing_check(tmp, recorder, force=False):
    """Run cmd_check with exactly one failing check and a fake notifier."""
    sentinel.sys.modules["chat_alerts"] = recorder
    orig_checks = sentinel.CHECKS
    sentinel.CHECKS = [("fake_fail", lambda: (False, "fake failure"))]
    orig_enabled = sentinel._ea_enabled
    sentinel._ea_enabled = lambda: True
    try:
        return sentinel.cmd_check(as_json=False, force_alert=force)
    finally:
        sentinel.CHECKS = orig_checks
        sentinel._ea_enabled = orig_enabled
        sentinel.sys.modules.pop("chat_alerts", None)


def test_alert_posts_urgent_bypass():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder()
        rc = _run_with_failing_check(Path(td), rec)
        assert rc == 1
        assert len(rec.calls) == 1
        assert rec.calls[0]["channel"] == "ea-assistant"
        assert rec.calls[0]["priority"] == "urgent"
        assert rec.calls[0]["bypass"] is True
        # the web chat's status light may carry it (chat_notify, `light`)
        assert rec.calls[0]["light"] == "sentinel"


def test_antispam_no_realert_within_window():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder()
        _run_with_failing_check(Path(td), rec)
        assert len(rec.calls) == 1
        # Second run, same fingerprint, within 6h -> no new alert
        _run_with_failing_check(Path(td), rec)
        assert len(rec.calls) == 1
        # force overrides
        _run_with_failing_check(Path(td), rec, force=True)
        assert len(rec.calls) == 2


def test_fallback_channel_on_primary_failure():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder(results={"ea-assistant": False, "personal": True})
        orig_sleep = sentinel.time.sleep
        sentinel.time.sleep = lambda s: None
        try:
            _run_with_failing_check(Path(td), rec)
        finally:
            sentinel.time.sleep = orig_sleep
        channels = [c["channel"] for c in rec.calls]
        assert channels.count("ea-assistant") == 2  # initial + retry
        assert channels[-1] == "personal"
        assert rec.calls[-1]["text"].startswith("[The health channel did not take this.]\n")


def test_total_delivery_failure_logs_locally():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder(results={"ea-assistant": False, "personal": False})
        orig_sleep = sentinel.time.sleep
        sentinel.time.sleep = lambda s: None
        try:
            _run_with_failing_check(Path(td), rec)
        finally:
            sentinel.time.sleep = orig_sleep
        log = sentinel.SENTINEL_LOG.read_text()
        assert "alert_delivery_failed" in log


def _forget_problems():
    """The state as it is KNOWN_S after a problem went away."""
    state = json.loads(sentinel.STATE_FILE.read_text())
    state["known"] = {key: at - sentinel.KNOWN_S for key, at in state["known"].items()}
    sentinel.STATE_FILE.write_text(json.dumps(state))


def test_recovery_message_once():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder()
        _run_with_failing_check(Path(td), rec)  # failing -> alert
        assert len(rec.calls) == 1
        # Now all checks pass
        sentinel.sys.modules["chat_alerts"] = rec
        orig_checks = sentinel.CHECKS
        sentinel.CHECKS = [("fake_ok", lambda: (True, "fine"))]
        orig_enabled = sentinel._ea_enabled
        sentinel._ea_enabled = lambda: True
        try:
            rc = sentinel.cmd_check(as_json=False, force_alert=False)
            assert rc == 0 and len(rec.calls) == 1      # it may be back at once
            _forget_problems()
            rc = sentinel.cmd_check(as_json=False, force_alert=False)
            assert rc == 0
            assert len(rec.calls) == 2
            assert "is well again" in rec.calls[-1]["text"]
            # Second clean run: no more messages
            rc = sentinel.cmd_check(as_json=False, force_alert=False)
            assert rc == 0
            assert len(rec.calls) == 2
        finally:
            sentinel.CHECKS = orig_checks
            sentinel._ea_enabled = orig_enabled
            sentinel.sys.modules.pop("chat_alerts", None)


def test_an_alert_has_the_lights_words_first_and_the_detail_on_one_line(monkeypatch):
    import brand
    import status_light
    title, line = status_light.SENTINEL_WORDS["service_active"][1:3]
    said = sentinel._alert_text([
        {"check": "service_active", "detail": "ea-chat-bot is failed;\nfix: sudo systemctl restart ea-chat-bot"},
        {"check": "crontab_drift", "detail": "the crontab differs"}]).splitlines()
    assert said[:3] == [f":rotating_light: *{title}*: {line}",
                        "ea-chat-bot is failed; fix: sudo systemctl restart ea-chat-bot",
                        ":rotating_light: the crontab differs"]
    assert brand.product() in said[3] and "SENTINEL" not in "\n".join(said)
    monkeypatch.setitem(sys.modules, "status_light", None)
    assert ":rotating_light: down" in sentinel._alert_text([{"check": "service_active", "detail": "down"}]), \
        "words that cannot be read stop no alert"


def test_ea_disabled_skips_everything():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        rec = _PostRecorder()
        sentinel.sys.modules["chat_alerts"] = rec
        orig_enabled = sentinel._ea_enabled
        sentinel._ea_enabled = lambda: False
        try:
            rc = sentinel.cmd_check(as_json=False, force_alert=True)
            assert rc == 0
            assert rec.calls == []
        finally:
            sentinel._ea_enabled = orig_enabled
            sentinel.sys.modules.pop("chat_alerts", None)


# ---------------------------------------------------------------------------
# Afternoon catch-up check: timezone-aware and DATE-based. A raw
# server-time window on marker age false-alarms whenever local time
# differs from server time, or the check runs long after the post.
# ---------------------------------------------------------------------------

def test_afternoon_posted_today_ok_is_date_based():
    """Posted today counts even when the post was hours earlier, which an
    age window would fail at an evening check."""
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 21, 0))  # Wed 9pm
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-10", "ts": "hours-ago"}}))
            ok, detail = sentinel.check_afternoon_posted()
            assert ok, detail
            assert "posted today" in detail
        finally:
            sentinel._local_now = orig


def test_afternoon_before_local_gate_not_due():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 14, 0))  # Wed 2pm
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-09", "ts": "x"}}))
            ok, detail = sentinel.check_afternoon_posted()
            assert ok, detail
            assert "not due yet" in detail
        finally:
            sentinel._local_now = orig


def test_afternoon_weekend_not_expected():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 13, 19, 0))  # Sat
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-09", "ts": "x"}}))
            ok, detail = sentinel.check_afternoon_posted()
            assert ok, detail
            assert "weekend" in detail
        finally:
            sentinel._local_now = orig


def test_afternoon_missed_alarms():
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 19, 0))  # Wed 7pm
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-09", "ts": "x"}}))  # stale
            ok, detail = sentinel.check_afternoon_posted()
            assert not ok, detail
            assert "did not post" in detail
        finally:
            sentinel._local_now = orig


def test_afternoon_deferred_queue_not_alarmed():
    """A post held in the quiet-hours deferral queue is the deferred-queue
    check's concern, not a missed-catch-up alarm."""
    with tempfile.TemporaryDirectory() as td:
        _setup(Path(td))
        orig = sentinel._local_now
        sentinel._local_now = _fake_local_now(datetime(2026, 6, 10, 19, 0))  # Wed 7pm
        try:
            sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
                {"afternoon-catchup": {"date": "2026-06-09", "ts": "x"}}))
            sentinel.DEFERRED_FILE.write_text(json.dumps(
                [{"agent": "afternoon-catchup", "text": "deferred update"}]))
            ok, detail = sentinel.check_afternoon_posted()
            assert ok, detail
            assert "deferral" in detail
        finally:
            sentinel._local_now = orig



def test_deploy_integrity_tolerates_a_docs_only_gap_but_not_a_runtime_one(monkeypatch):
    """The deploy hook restarts the bot only for runtime files, so after a
    docs-only commit the running instance is one commit behind by design.
    The sentinel must not page for that, and must still page when a
    runtime file changed in the gap."""
    import subprocess as sp
    with tempfile.TemporaryDirectory() as td:
        monkeypatch.setenv("EA_LIVE_DIR", str(Path(td) / "no-live"))  # never the host's services tree
        repo = Path(td) / "repo"
        repo.mkdir()
        sp.run(["git", "-C", str(repo), "init", "-q"], check=True)
        # the deploy tree must be owner-only, as on the live host
        repo.chmod(0o755)
        (repo / ".git").chmod(0o755)
        git = ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t"]

        def commit(path: str, msg: str) -> str:
            f = repo / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(msg)
            sp.run(git + ["add", path], check=True)
            sp.run(git + ["commit", "-q", "-m", msg], check=True)
            return sp.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True).stdout.strip()

        base = commit("ea-chat-bot.py", "runtime v1")
        inst = Path(td) / "bot-instance.json"
        inst.write_text(json.dumps({"commit": base, "pid": 1}))
        orig = (sentinel.REPO_DIR, sentinel.DEPLOY_DIR, sentinel.BOT_INSTANCE_FILE)
        sentinel.REPO_DIR = sentinel.DEPLOY_DIR = repo
        sentinel.BOT_INSTANCE_FILE = inst
        try:
            commit("docs/ARCHITECTURE.md", "docs only")
            commit("tests/test_x.py", "a test")
            commit("skills/foo.md", "a skill")
            ok, msg = sentinel.check_deploy_integrity()
            assert ok and "non-runtime files only" in msg, msg
            commit("preprocessor/sentinel.py", "runtime v2")
            ok, msg = sentinel.check_deploy_integrity()
            assert not ok and "STALE BOT INSTANCE" in msg, msg
            # an instance commit the deployed repo does not know still pages
            inst.write_text(json.dumps({"commit": "deadbee", "pid": 1}))
            ok, msg = sentinel.check_deploy_integrity()
            assert not ok and "STALE BOT INSTANCE" in msg, msg
        finally:
            (sentinel.REPO_DIR, sentinel.DEPLOY_DIR, sentinel.BOT_INSTANCE_FILE) = orig


def test_breaker_detail_names_the_service_and_error_kind_only():
    """The service, and one of a fixed set of kinds of error: no failure
    count and no text of the error."""
    import retry_policy
    orig = retry_policy.open_breakers
    retry_policy.open_breakers = lambda: [
        {"service": "remote-llm", "failures": 15, "opens": 4,
         "last_error": "HTTP 502: <html><title>502 Proxy Error</title>..."},
        {"service": "remote-llm-tune", "failures": 3, "last_error": "timed out after 330s"}]
    try:
        ok, detail = sentinel.check_circuit_breakers()
        assert not ok
        assert detail.startswith("circuit breaker OPEN: remote-llm (HTTP 5xx), "
                                 "remote-llm-tune (timeout) ")
        assert "15" not in detail and "<html>" not in detail
        retry_policy.open_breakers = lambda: []
        assert sentinel.check_circuit_breakers() == (True, "no open circuit breakers")
    finally:
        retry_policy.open_breakers = orig


def test_breaker_detail_says_what_each_graph_lane_does():
    """The interactive Graph breaker never fails a call fast, so its line
    says the owner's actions still try once; the background one fails fast."""
    import retry_policy
    orig = retry_policy.open_breakers

    def detail(*services):
        retry_policy.open_breakers = lambda: [
            {"service": s, "failures": 3, "last_error": "HTTP 504 after 6 attempts"}
            for s in services]
        ok, text = sentinel.check_circuit_breakers()
        assert not ok
        return text

    try:
        assert detail("graph") == (
            "circuit breaker OPEN: graph (HTTP 5xx) — "
            "the owner's own mail actions still try once each")
        bg = detail("graph-background")
        assert bg.endswith("— background mail jobs are failing fast"), bg
        both = detail("graph-background", "graph")
        assert both.endswith("— background mail jobs wait while the owner's own "
                             "mail actions still try once each"), both
        assert "external service" not in both
        mixed = detail("graph", "remote-llm")
        assert mixed.endswith(
            "— mail: the owner's own mail actions still try once each. "
            "remote-llm: external service down; calls are failing fast"), mixed
        assert detail("remote-llm").endswith(
            "— external service down; calls are failing fast")
    finally:
        retry_policy.open_breakers = orig


def test_an_outage_that_answers_502_503_and_504_in_turn_is_one_alert():
    """The detail is the alert's fingerprint: a server error's code changes
    from probe to probe in one outage, so every 5xx code reads the same.
    A 429 is another kind of trouble and reads as itself."""
    import retry_policy
    orig = retry_policy.open_breakers
    seen = set()
    try:
        for code in (502, 503, 504, 502):
            retry_policy.open_breakers = lambda c=code: [
                {"service": "graph-background", "failures": 3,
                 "last_error": f"HTTP {c} after 6 attempts"}]
            seen.add(sentinel.check_circuit_breakers()[1])
        assert len(seen) == 1 and "(HTTP 5xx)" in seen.pop()
        retry_policy.open_breakers = lambda: [
            {"service": "graph", "failures": 3, "last_error": "HTTP 429 after 6 attempts"}]
        assert "(HTTP 429)" in sentinel.check_circuit_breakers()[1]
    finally:
        retry_policy.open_breakers = orig


def test_a_graph_breaker_alerts_only_after_it_stays_open_for_the_grace():
    """Microsoft's 502 and 504 bursts open a Graph breaker for minutes and
    clear by themselves: a Graph breaker open less than the grace since its
    first opening is no alert. Past the grace it alerts; another breaker,
    and a Graph entry without `since`, alert at once."""
    import retry_policy
    orig = retry_policy.open_breakers
    now = time.time()
    grace = sentinel.GRAPH_OPEN_GRACE_S

    def check(*entries):
        retry_policy.open_breakers = lambda: [
            {"failures": 3, "last_error": "HTTP 504 after 6 attempts", **e} for e in entries]
        return sentinel.check_circuit_breakers()

    try:
        ok, text = check({"service": "graph-background", "since": now - 600})
        assert ok and "no alert yet" in text, text
        ok, text = check({"service": "graph", "since": now - 60},
                         {"service": "graph-background", "since": now - 600})
        assert ok, text
        ok, text = check({"service": "graph-background", "since": now - grace - 60})
        assert not ok and text.startswith("circuit breaker OPEN: graph-background"), text
        ok, text = check({"service": "graph-background"})
        assert not ok, text
        ok, text = check({"service": "graph-background", "since": now - 60},
                         {"service": "remote-llm", "since": now - 60})
        assert not ok and text.startswith("circuit breaker OPEN: remote-llm (HTTP 5xx"), text
        assert "graph-background" not in text
    finally:
        retry_policy.open_breakers = orig


# ---------------------------------------------------------------------------
# Each kind of install: a fresh one gives no alert, a real fault does
# ---------------------------------------------------------------------------

sys.path.insert(0, str(HERE.parent / "scripts" / "install"))
import install_plan  # noqa: E402

KINDS = ("linux", "mac", "docker")
WEDNESDAY_LATE = datetime(2026, 6, 10, 20, 0)


class _Install:
    """A made-up install: what its service manager, its containers and its
    model programs answer. `down` holds the services that do not run,
    `calls` every command asked."""

    def __init__(self, monkeypatch, tmp, kind, chat, web, models):
        import accounts
        import claude_login
        import codex_login
        import ea_config
        import launchd_labels
        import mail_mediation
        import mediator_ping
        import resident_bridge
        self.kind, self.down, self.disabled, self.calls = kind, set(), set(), []
        self.units = {"ea-mail-mediator"} | ({"ea-chat-bot"} if chat else set())
        self.log_in = {m: None for m in models}       # nobody signed in yet
        self.crontab = install_plan.setup_block(profile="x", code="/opt/ea-system", log_dir=tmp / "logs",
                                                reports="weekdays", chat=chat, drafting=True, webchat=web)
        _setup(tmp)
        mp = monkeypatch
        mp.setattr(sys, "platform", "darwin" if kind == "mac" else "linux")
        if kind == "docker":
            mp.setenv("EA_CONTAINER", "docker")
        private = tmp / "private"
        private.mkdir(mode=0o700)
        (private / "crontab").write_text(self.crontab)
        mp.setattr(sentinel.owner_trust, "private_dir", lambda: private)
        mp.setattr(sentinel, "_expected", _REAL_EXPECTED)
        mp.setattr(sentinel, "SERVICE", "ea-chat-bot.service")
        mp.setattr(sentinel, "DEPLOY_DIR", tmp / "bot-home" / "ea-system")
        mp.setattr(sentinel, "BOT_INSTANCE_FILE", tmp / "bot-home" / "bot-instance.json")
        mp.setattr(sentinel, "TAGGER_LOG", tmp / "logs" / "mail-tagger.log")
        mp.setattr(sentinel, "_local_now", _fake_local_now(WEDNESDAY_LATE))
        mp.setattr(sentinel, "_models_watched", lambda: list(models))
        mp.setattr(sentinel, "_claude_spare", lambda: False)
        mp.setattr(sentinel, "_claude_covers", lambda account: False)
        mp.setattr(claude_login, "status", lambda account: {"loggedIn": self.log_in["claude"]})
        mp.setattr(codex_login, "owner_used", lambda: "codex" in models)
        mp.setattr(codex_login, "state", lambda account: {
            None: codex_login.UNKNOWN, True: codex_login.SIGNED_IN, False: codex_login.SIGNED_OUT,
        }[self.log_in["codex"]])
        mp.setattr(accounts, "configured", lambda kind, **kw: "graph")
        mp.setattr(resident_bridge, "enabled", lambda: True)
        mp.setattr(resident_bridge, "session_id", lambda: "")
        mp.setattr(mail_mediation, "mediation_active_for_resident", lambda: True)
        mp.setattr(mediator_ping, "ping", lambda t: (
            (False, "the mediator did not answer a request within 10 s") if "ea-mail-mediator" in self.down
            else (True, "the mediator answered a request within 10 s")))
        mp.setattr(ea_config, "get_chat_source", lambda: ({"frontend": "web" if web else "slack", "web": {}}, True))
        mp.setattr(sentinel_host, "mode_has_chat", lambda: chat)
        mp.setattr(sentinel_host, "_web_answers", lambda cfg: "ea-chat-bot" not in self.down)
        mp.setattr(sentinel.shutil, "which", lambda name: f"/usr/bin/{name}" if kind == "linux" else None)
        mp.setattr(launchd_labels, "label", lambda name: f"org.example.{name}")
        plists = tmp / "plists"
        plists.mkdir()
        for u in self.units:
            (plists / f"org.example.{u}.plist").write_text("")
        mp.setattr(launchd_labels, "plist_path", lambda label: plists / f"{label}.plist")
        mp.setattr(sentinel.subprocess, "run", self.run)

    def run(self, argv, **kw):
        self.calls.append(argv)
        words = " ".join(argv)
        if argv[0] == "crontab" and self.kind != "docker":
            return _FakeProc(self.crontab)
        if argv[0] == "systemctl" and self.kind == "linux" and "--user" not in argv:
            unit = argv[-1].removesuffix(".service")
            if unit not in self.units:
                return _FakeProc("not-found\n" if "LoadState" in words else "inactive\n", 0)
            if "is-active" in argv:
                return _FakeProc("failed\n" if unit in self.down else "active\n")
            if "is-enabled" in argv:
                return _FakeProc("disabled\n" if unit in self.disabled else "enabled\n")
            return _FakeProc("loaded\n")
        if argv[0] == "launchctl" and self.kind == "mac":
            if argv[1] == "print-disabled":
                return _FakeProc("".join(f'\t"org.example.{u}" => {"disabled" if u in self.disabled else "enabled"}\n'
                                         for u in self.units))
            return (_FakeProc("", 113) if argv[-1].removeprefix("system/org.example.") in self.down
                    else _FakeProc("service = {\n\tpid = 41\n}\n"))
        if argv[0] in ("crontab", "systemctl", "launchctl"):
            raise FileNotFoundError(argv[0])
        return _FakeProc("", 128)       # git, in a folder that is not there

    def failing(self):
        return {r["check"]: r["detail"] for r in sentinel.run_checks() if not r["ok"]}

    def in_use(self):
        """Two weeks later: every job ran, and every sign-in was made."""
        long_ago = time.time() - 14 * 86400
        sentinel.BOOTSTRAP_FILE.write_text(json.dumps({"marker_first_seen_ts": long_ago, "bot_seen_ts": long_ago}))
        (sentinel.STATE_FILE.parent / "running.json").write_text(json.dumps({"last": time.time(), "since": long_ago}))
        self.log_in = dict.fromkeys(self.log_in, True)
        now = datetime.now(timezone.utc).isoformat()
        sentinel.POST_SUCCESS_FILE.write_text(json.dumps(
            {a: {"date": WEDNESDAY_LATE.date().isoformat(), "ts": now} for a in sentinel.MONITORED_AGENTS}))
        sentinel.LEDGER_SYNC_LOG.write_text('{"closed": 0}\n')


@pytest.fixture
def install(monkeypatch, tmp_path):
    def make(kind, chat=True, web=True, models=("claude",)):
        inst = _Install(monkeypatch, tmp_path, kind, chat, web, models)
        monkeypatch.setattr(sentinel, "_updater_release", lambda live=None: None)
        sentinel._note_run()
        return inst
    return make


@pytest.mark.parametrize("models", [("claude",), ("codex",), ("claude", "codex"), ()])
@pytest.mark.parametrize("chat,web", [(False, False), (True, True), (True, False)])
@pytest.mark.parametrize("kind", KINDS)
def test_a_fresh_install_of_each_kind_gives_no_alert(install, kind, chat, web, models):
    """Before the first briefing, with nobody signed in: reviewer (no chat),
    the chat modes on the web chat and on Slack, each set of models."""
    inst = install(kind, chat, web, models)
    results = sentinel.run_checks()
    assert [r for r in results if not r["ok"]] == []
    assert [r for r in results if "crashed" in r["detail"]] == []
    assert len(results) == len(sentinel.CHECKS)
    inst.log_in = dict.fromkeys(inst.log_in, False)       # the program is there, no sign-in yet
    assert inst.failing() == {}


@pytest.mark.parametrize("kind", KINDS)
def test_a_check_that_cannot_apply_says_so(install, kind):
    """No green lie: a check with nothing to look at names that."""
    inst = install(kind, chat=False, web=False, models=("codex",))
    inst.crontab = ""
    (sentinel.owner_trust.private_dir() / "crontab").write_text("")
    said = {r["check"]: r["detail"] for r in sentinel.run_checks()}
    for name in ("service_active", "service_enabled", "briefing_posted", "afternoon_posted",
                 "weekly_audit", "ea_bot_login", "gmail_sign_in", "resident_pane"):
        assert sentinel_host.NOT_HERE in said[name], (name, said[name])
    if kind != "linux":
        assert sentinel_host.NOT_HERE in said["no_duplicate_bot"]
        assert not [c for c in inst.calls if c[0] == "systemctl"]
    if kind == "docker":
        assert sentinel_host.NOT_HERE in said["deploy_integrity"]


@pytest.mark.parametrize("kind,step", [
    ("linux", "sudo systemctl restart ea-chat-bot"),
    ("mac", "sudo launchctl kickstart -k system/org.example.ea-chat-bot"),
    ("docker", "docker compose restart bot")])
def test_a_stopped_bot_alerts_on_each_kind_with_its_own_step(install, kind, step):
    inst = install(kind)
    assert inst.failing() == {}
    inst.down = {"ea-chat-bot"}
    found = inst.failing()          # on the first day too
    assert list(found) == ["service_active"]
    assert "NOT listening" in found["service_active"] and found["service_active"].endswith(step)


def test_a_container_that_never_answered_is_still_starting(install):
    inst = install("docker")
    inst.down = {"ea-chat-bot"}
    assert inst.failing() == {}


def test_slack_alone_in_docker_is_judged_by_the_time_the_bot_writes(install):
    inst = install("docker", web=False)
    alive = sentinel.owner_trust.private_dir() / sentinel_host.ALIVE_FILE

    def wrote(text):
        sentinel.owner_trust.write_owner_file(alive, text)

    said = lambda: next(r for r in sentinel.run_checks() if r["check"] == "service_active")  # noqa: E731
    assert said()["ok"], "a bot that never wrote is still starting"
    wrote(str(int(time.time()) - 3600))
    assert said()["ok"], "the first day"
    sentinel_host.note_bot_alive()
    assert said()["ok"] and int(alive.read_text()) > time.time() - 5
    wrote(str(int(time.time()) - 16 * 60))
    assert said()["ok"], "the computer woke a moment ago"
    inst.in_use()
    wrote(str(int(time.time()) - 14 * 60))
    assert said()["ok"]
    wrote(str(int(time.time()) - 16 * 60))
    row = said()
    assert not row["ok"] and row["detail"].endswith("docker compose restart bot")
    for text in ("", "soon <@here>", "nan", "9" * 5000, "{}"):
        wrote(text)
        ok, detail = sentinel_host.container_bot()
        assert ok is None and "here" not in detail, text[:20]
    wrote(str(int(time.time()) - 3600))
    assert sentinel_host.container_bot()[0] is False
    alive.chmod(0o666)
    assert sentinel_host.container_bot()[0] is None, "a file that another account can write says nothing"


def test_the_bot_writes_its_time_in_the_containers_only(install, monkeypatch):
    install("linux", web=False)
    alive = sentinel.owner_trust.private_dir() / sentinel_host.ALIVE_FILE
    sentinel_host.note_bot_alive()
    assert not alive.exists()
    monkeypatch.setenv("EA_CONTAINER", "docker")
    sentinel_host.note_bot_alive()
    assert abs(int(alive.read_text()) - time.time()) < 5
    monkeypatch.setattr(sentinel.owner_trust, "private_dir", lambda: alive / "no-folder")
    sentinel_host.note_bot_alive()      # and it never raises


@pytest.mark.parametrize("kind", ["linux", "mac"])
def test_a_bot_that_will_not_start_with_the_computer_alerts(install, kind):
    inst = install(kind)
    inst.disabled = {"ea-chat-bot"}
    assert "reboot" in inst.failing()["service_enabled"]


@pytest.mark.parametrize("kind,step", [
    ("linux", "sudo systemctl restart ea-mail-mediator"),
    ("mac", "sudo launchctl kickstart -k system/org.example.ea-mail-mediator"),
    ("docker", "docker compose restart mediator")])
def test_a_stopped_mail_helper_alerts_on_each_kind(install, kind, step):
    inst = install(kind)
    inst.down = {"ea-mail-mediator"}
    assert inst.failing()["mail_mediator"].endswith(step)


@pytest.mark.parametrize("kind", KINDS)
def test_a_missed_briefing_and_a_lost_sign_in_alert_once_in_use(install, monkeypatch, kind):
    inst = install(kind, models=("claude", "codex"))
    monkeypatch.setattr(sentinel, "CHECKS", [c for c in sentinel.CHECKS if c[0] != "deploy_integrity"])
    inst.in_use()
    assert inst.failing() == {}
    posted = json.loads(sentinel.POST_SUCCESS_FILE.read_text())
    posted["morning-briefing"]["date"] = "2026-06-09"
    sentinel.POST_SUCCESS_FILE.write_text(json.dumps(posted))
    assert "NEVER RAN" in inst.failing()["briefing_posted"]
    inst.log_in = {"claude": False, "codex": False}
    assert {"ea_bot_login", "ea_bot_codex_login", "owner_codex_login"} <= set(inst.failing())
    old = time.time() - 3600
    os.utime(sentinel.LEDGER_SYNC_LOG, (old, old))
    assert "STALE" in inst.failing()["cron_heartbeat"]


def test_a_lost_deployed_tree_alerts_after_the_first_day(install):
    inst = install("linux")
    assert inst.failing() == {}
    inst.in_use()
    assert "DEPLOY TREE UNSAFE" in inst.failing()["deploy_integrity"]


def test_the_checks_jobs_have_time_after_the_computer_wakes(install):
    inst = install("mac")
    inst.in_use()
    old = time.time() - 9 * 3600
    os.utime(sentinel.LEDGER_SYNC_LOG, (old, old))
    running = sentinel.STATE_FILE.parent / "running.json"
    running.write_text(json.dumps({"last": old, "since": old - 86400}))
    sentinel._note_run()
    assert sentinel.check_cron_heartbeat()[0]
    was = json.loads(running.read_text())
    running.write_text(json.dumps({**was, "since": time.time() - 46 * 60}))
    sentinel._note_run()
    assert not sentinel.check_cron_heartbeat()[0]


def test_a_service_that_restarts_is_looked_at_again(monkeypatch):
    answers = iter([(False, "stopping"), (True, "running")])
    monkeypatch.setattr(sentinel, "_bot_state", lambda: next(answers))
    assert sentinel.check_service_active() == (True, "running")
    monkeypatch.setattr(sentinel, "_bot_state", lambda: (False, "x is failed"))
    assert not sentinel.check_service_active()[0]


def test_an_unreadable_schedule_keeps_the_checks_on(install, monkeypatch):
    install("linux")
    monkeypatch.setattr(sentinel_host, "schedule", lambda: None)
    assert _REAL_EXPECTED("morning-briefing") is True


def test_a_report_that_another_schedule_runs_is_still_expected(install, monkeypatch):
    """No line here, yet it posted before: expected while reports have a
    schedule."""
    import ea_config
    install("linux")
    monkeypatch.setattr(sentinel_host, "schedule", lambda: "")
    assert _REAL_EXPECTED("morning-briefing") is False
    sentinel.POST_SUCCESS_FILE.write_text(json.dumps({"morning-briefing": {"date": "2026-06-09", "ts": "x"}}))
    monkeypatch.setattr(ea_config, "get_report_schedule", lambda *a: "weekdays")
    assert _REAL_EXPECTED("morning-briefing") is True
    monkeypatch.setattr(ea_config, "get_report_schedule", lambda *a: "none")
    assert _REAL_EXPECTED("morning-briefing") is False


# ---------------------------------------------------------------------------
# An alert that nobody could take, and two schedules
# ---------------------------------------------------------------------------

@pytest.fixture
def alerts(monkeypatch, tmp_path):
    """cmd_check with one check that fails in the words of `say["text"]`
    ("" is well), a chat that takes nothing, and a push that is `push`."""
    import push_notify
    _setup(tmp_path)
    say = {"text": "a thing is broken", "name": "thing", "push": "not configured", "pushed": []}
    rec = _PostRecorder(results={"ea-assistant": False, "personal": False})
    monkeypatch.setitem(sys.modules, "chat_alerts", rec)
    monkeypatch.setattr(sentinel, "_ea_enabled", lambda: True)
    monkeypatch.setattr(sentinel.time, "sleep", lambda s: None)

    def run():
        name = say["name"]
        monkeypatch.setattr(sentinel, "CHECKS", [(name, lambda: (not say["text"], say["text"] or "fine"))])
        return sentinel.cmd_check(as_json=False, force_alert=False)

    def push(trigger, body, **kw):
        say["pushed"].append(kw["note"])
        return say["push"]
    monkeypatch.setattr(push_notify, "push", push)
    return say, rec, run


def _age_state(**by):
    state = json.loads(sentinel.STATE_FILE.read_text())
    sentinel.STATE_FILE.write_text(json.dumps({k: v - by.get(k, 0) if k in by else v for k, v in state.items()}))


def test_an_alert_with_no_channel_is_tried_again_and_then_once_an_hour(alerts):
    say, rec, run = alerts
    for _ in range(sentinel.QUICK_TRIES + 4):
        assert run() == 1
    assert len(rec.calls) == 3 * sentinel.QUICK_TRIES        # two tries and the fallback, each run
    _age_state(last_try_ts=sentinel.SLOW_TRY_S)
    run()
    assert len(rec.calls) == 3 * (sentinel.QUICK_TRIES + 1)
    assert json.loads(sentinel.results_file().read_text())["since"], "the results name it all the same"
    rec.calls.clear()
    say["text"] = ""
    assert run() == 0
    _forget_problems()
    assert run() == 0
    assert rec.calls == [], "an alert that reached nobody has no recovery to tell"


def test_the_push_takes_an_alert_that_no_chat_took(alerts):
    say, rec, run = alerts
    say["push"] = "sent"
    run()
    run()
    assert len(say["pushed"]) == 1 and "found a problem" in say["pushed"][0]
    say["text"] = ""
    run()
    _forget_problems()
    run()
    assert len(say["pushed"]) == 2 and say["pushed"][1].endswith("is well again.")


def test_a_stopped_bot_is_pushed_though_the_chat_stored_the_post(alerts):
    say, rec, run = alerts
    rec.results.clear()                                      # the post is taken
    run()
    assert say["pushed"] == []
    say.update(name="service_active", text="ea-chat-bot is inactive")
    run()
    assert len(say["pushed"]) == 1
    say["text"] = "ea-chat-bot is failed"                    # one outage, another word for it
    run()
    assert len(say["pushed"]) == 1


def test_an_age_that_grows_is_the_same_alert(alerts):
    say, rec, run = alerts
    rec.results.clear()
    for age in ("47m", "57m", "3h", "2.5d"):
        say["text"] = f"log untouched for {age} (15-min job)"
        run()
    assert len(rec.calls) == 1
    say["text"] = "log missing"
    run()
    assert len(rec.calls) == 2


def test_two_schedules_give_one_alert(alerts):
    say, rec, run = alerts
    rec.results.clear()
    held = sentinel._only_run()
    assert run() == 0 and rec.calls == [], "while another run is on, this one ends"
    held.close()
    run()
    run()
    assert len(rec.calls) == 1


# ---------------------------------------------------------------------------
# sentinel_host: what this computer answers
# ---------------------------------------------------------------------------

def test_the_schedule_is_read_where_each_kind_keeps_it(monkeypatch, tmp_path):
    ran = lambda *a: (lambda argv, **kw: _FakeProc(*a))  # noqa: E731
    monkeypatch.setattr(sentinel_host.subprocess, "run", ran("1 2 * * * x\n"))
    assert sentinel_host.schedule() == "1 2 * * * x\n"
    monkeypatch.setattr(sentinel_host.subprocess, "run", ran("", 1, "no crontab for owner"))
    assert sentinel_host.schedule() == ""
    monkeypatch.setattr(sentinel_host.subprocess, "run", ran("", 1, "not allowed"))
    assert sentinel_host.schedule() is None
    monkeypatch.setenv("EA_CONTAINER", "docker")
    monkeypatch.setattr(sentinel.owner_trust, "private_dir", lambda: tmp_path)
    assert sentinel_host.schedule() is None
    (tmp_path / "crontab").write_text("3 4 * * * y\n")
    assert sentinel_host.schedule() == "3 4 * * * y\n"


def test_the_bots_container_is_asked_as_its_health_check_asks(monkeypatch):
    """A 401 in the server's own words is a bot that runs; any other answer
    or none is not. The request carries no credential."""
    import io
    seen = []

    class Opener:
        def __init__(self, answer):
            self.answer = answer

        def open(self, req, timeout):
            seen.append(req)
            raise self.answer

    def ask(answer, web):
        monkeypatch.setattr(sentinel_host.urllib.request, "build_opener", lambda *a: Opener(answer))
        return sentinel_host._web_answers(web)

    def refused(code, body):
        return sentinel_host.urllib.error.HTTPError("u", code, "no", {}, io.BytesIO(body))

    assert ask(refused(401, b'{"error": "not the owner"}'), {})
    assert seen[-1].full_url == "http://bot:8470/chat/api/me" and seen[-1].get_header("Host") == "127.0.0.1:8470"
    assert not {"Authorization", "Cookie"} & set(seen[-1].headers)
    assert ask(refused(401, b'{"error": "not the owner"}'), {"port": 8500, "base_path": "/"})
    assert seen[-1].full_url == "http://bot:8500/api/me"
    assert not ask(refused(401, b"a proxy's page"), {})
    assert not ask(refused(502, b""), {})
    assert not ask(OSError("no route"), {})


def test_a_mediator_that_could_not_be_asked_is_no_answer(monkeypatch):
    import mediator_ping
    for line, state in (("the mediator answered a request within 10 s", True),
                        ("the mediator did not answer a request within 10 s", False),
                        ("the request did not run (OSError)", None)):
        monkeypatch.setattr(mediator_ping, "ping", lambda t: (state is True, line))
        assert sentinel_host.container_mediator()[0] is state


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
