"""No work for a room nobody reads: with debug mode off (chat_notify, Debug
mode) a lane whose post is a diagnostic does not build it, and a muted
alert that carries a real fault (the nightly eval's failing case) reaches
the status light through the record of scheduled runs. Made-up data only;
nothing here reaches the network or the real private dir."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import chat_notify  # noqa: E402
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
import mail_privacy as mp  # noqa: E402
import mail_gate as mg  # noqa: E402
import invite_eval  # noqa: E402
import scheduled_runs  # noqa: E402
import status_light as L  # noqa: E402

NOW = datetime(2026, 10, 9, 18, 0, tzinfo=timezone.utc)


def _boom(*a, **kw):
    raise AssertionError("built while debug mode is off")


@pytest.fixture
def store(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(chat_notify, "diagnostics_on", lambda: False)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
           "scheduling": "off", "shadow_until": "2099-01-01",
           "keep_from_anthropic": {"domains": ["mil"], "addresses": [], "admissions": False}}
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    return d


def test_the_mail_digest_is_not_built_while_debug_mode_is_off(store, monkeypatch, capsys):
    """The daily digest built about 17,700 characters each morning and
    then could not post them (19 withheld posts in the owner's log)."""
    monkeypatch.setattr(mg, "digest_rows", _boom)
    monkeypatch.setattr(mg, "render_digest", _boom)
    assert mg.digest(now=NOW) == {"skipped": "debug mode is off", "posted": False}
    last = rl.read(mg.DIGEST_STATE)[-1]
    assert last["until"] == NOW.isoformat(timespec="seconds")      # the window moves on
    assert "the mail digest for 'mail-digest' not built" in capsys.readouterr().out


def test_the_digest_is_built_in_debug_mode(store, monkeypatch):
    monkeypatch.setattr(chat_notify, "diagnostics_on", lambda: True)
    posted = []
    monkeypatch.setattr(mg, "_post_digest", lambda text, now: posted.append(text) or True)
    monkeypatch.setattr(mg, "digest_rows", lambda since, until: [])
    monkeypatch.setattr(mg, "render_digest", lambda rows, since, coming: "a digest")
    assert mg.digest(now=NOW)["posted"] is True and posted == ["a digest"]


def test_the_invite_eval_reads_nothing_while_debug_mode_is_off(store, monkeypatch):
    monkeypatch.setattr(rl, "read", _boom)
    assert invite_eval.run(1, post=True, json_path="") == {"skipped": "debug mode is off"}


def test_the_remote_models_report_is_not_built_while_debug_mode_is_off(store, monkeypatch):
    monkeypatch.setattr(mp, "measure", _boom)
    assert mp.report(post=True)["skipped"] == "debug mode is off"
    with pytest.raises(AssertionError):
        mp.report(post=False)                   # a report asked for by hand is built


# ── the nightly eval's failing case reaches the status light ─────────

GATES = """import sys
cmd = sys.argv[1:]
if cmd[:1] == ["enabled"]:
    print("True")
"""
RUN_EVALS = """import json, os, sys
status = os.environ["FAKE_STATUS"]
print(json.dumps({"passed": int(status == "PASS"), "failed": int(status != "PASS"), "errors": 0,
                  "total": 1, "results": [{"status": status, "error": "",
                  "fixture": {"category": "scheduling", "name": "A made-up case"}}]}))
sys.exit(0 if status == "PASS" else 1)
"""


def _eval_tree(tmp_path: Path) -> Path:
    """The script in a tree of its own, with stand-ins for its gates and
    its suite; the preprocessor is the repository's."""
    root = tmp_path / "repo"
    evals = root / "tests" / "evals"
    evals.mkdir(parents=True)
    shutil.copy(REPO / "tests" / "evals" / "run_full_if_changed.sh", evals)
    shutil.copy(REPO / "tests" / "evals" / "nightly.py", evals)
    (evals / "eval_gates.py").write_text(GATES)
    (evals / "run_evals.py").write_text(RUN_EVALS)
    (root / "preprocessor").symlink_to(REPO / "preprocessor")
    return evals / "run_full_if_changed.sh"


def test_a_failing_eval_case_reaches_the_status_light(tmp_path, monkeypatch):
    """One case failed 21 nights in a row while its alert went to a room
    debug mode hides. The verdict now also goes to the record of scheduled
    runs: a failed case the night's rerun confirms (tests/evals/nightly.py)
    shows on the light at once with the case's name, and a clean run
    clears it."""
    script = _eval_tree(tmp_path)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").write_text(host_tools.python_stub())
    (bin_dir / "python3").chmod(0o755)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    ctx = L.Ctx(now=datetime.now(timezone.utc).timestamp(), private=private, logs=tmp_path / "logs",
                sentinel_dir=tmp_path / "sentinel", boundary_file=tmp_path / "audit" / "state.json",
                ea=tmp_path / "ea", live=tmp_path / "live")

    def run(status: str) -> int:
        env = {"PATH": host_tools.stub_path(bin_dir), "HOME": str(home), "EA_PRIVATE_DIR": str(private),
               "EA_DIR": str(tmp_path / "ea"), "EA_BOT_HOME": str(tmp_path / "bot-home"), "FAKE_STATUS": status}
        return subprocess.run(["bash", str(script), "--force"], env=env, capture_output=True,
                              text=True, timeout=120).returncode

    for n in range(2):
        assert run("FAIL") == 1
        (c,) = L.src_scheduled(ctx)
    assert (c.id, c.title) == ("scheduled:nightly-eval", "Nightly self-test failed")
    assert c.line == ("Tacitus's nightly test of its own answers failed 2 times in a row: "
                      "one of its answers is not the one the test expects. The case: A made-up case.")
    assert "1 of 1 cases failed; the first: A made-up case (failed)" in c.detail
    assert run("PASS") == 0
    assert L.src_scheduled(ctx) == [] and scheduled_runs.load()["nightly-eval"]["fails"] == 0
