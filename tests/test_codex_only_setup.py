"""The three installs: Claude alone, Codex alone, both.

What install.sh was told (deploy/models.sh reads it) decides which steps
ask for which sign-in. The root step runs here on the fake hosts of
apply_host_fakes.py and apply_host_macos_fakes.py. Which model does the work
after deploy/enable-codex.sh is in test_codex_only_work.py, and the step that
adds Claude is in test_codex_only_token.py. No real Codex, Claude, account,
login, download or model."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import apply_host_fakes as linux_host  # noqa: E402
import apply_host_macos_fakes as mac_host  # noqa: E402
import host_tools  # noqa: E402
from apply_host_fakes import _logged, _on_a_terminal, picked  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
ON_LINUX = pytest.mark.skipif(sys.platform == "darwin", reason="the step's Linux form")
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")
REMOVE = "model_routing set-up --remove claude"


# ── deploy/models.sh ─────────────────────────────────────────────────

def _models(home: Path, code: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", f'. "{REPO}/deploy/models.sh"; {code}', "x", str(home)],
                          capture_output=True, text=True, env={"PATH": host_tools.stub_path(), "HOME": str(home)})


@pytest.mark.parametrize("text, claude, codex", [
    (None, True, False), ("", True, False), ("claude\n", True, False), ("codex\n", False, True),
    ("claude codex\n", True, True), ("something else\n", True, False)])
def test_every_step_reads_the_answer_the_same_way(tmp_path, text, claude, codex):
    """With no answer, as on an install made before the question, Claude is
    wanted, so each step does what it did."""
    f = tmp_path / ".local/share/ea-system/models"
    if text is not None:
        f.parent.mkdir(parents=True)
        f.write_text(text)
    assert (_models(tmp_path, 'models_want_claude "$1"').returncode == 0) is claude
    assert (_models(tmp_path, 'models_want_codex "$1"').returncode == 0) is codex


@pytest.mark.parametrize("had, add, now", [
    (None, "codex", "claude codex"), ("claude", "codex", "claude codex"), ("codex", "claude", "claude codex"),
    ("codex", "codex", "codex"), ("claude codex", "claude", "claude codex"), (None, "claude", "")])
def test_a_second_model_is_added_to_the_answer(tmp_path, had, add, now):
    (tmp_path / ".local/share/ea-system").mkdir(parents=True)
    if had:
        picked(tmp_path, had)
    assert _models(tmp_path, f'models_add "$1" {add}').returncode == 0
    assert _models(tmp_path, 'models_picked "$1"').stdout.strip() == now


# ── the one root step ────────────────────────────────────────────────

HOSTS = [pytest.param(linux_host, id="linux", marks=ON_LINUX), pytest.param(mac_host, id="mac", marks=NOT_ROOT)]


def _root_step(host, tmp_path, models, *, token=None):
    script, env, log, state, owner = host._host(tmp_path)
    if models:
        picked(owner, models)
    if token is not None:
        (script.parents[1] / "scripts/install/ea-bot-token.sh").write_text(token)
    rc, out = _on_a_terminal(script, env, f"{host.WEB_URL}\n8470\n{host.WEB_LOGIN}\nyes\n")
    return rc, out, log, (script, env, state, owner)


@pytest.mark.parametrize("host", HOSTS)
def test_with_codex_alone_the_root_step_asks_for_no_claude_login(tmp_path, host):
    rc, out, log, (script, env, _state, _owner) = _root_step(host, tmp_path, "codex")
    assert rc == 0, out
    said = _logged(log)
    assert not [ln for ln in said if ln.startswith("ea-bot-token")] and REMOVE in said
    assert "Claude" not in out, "nothing on the screen names a program the person did not pick"
    assert re.search(r"Next: sign \S+ in to Codex\. As yourself, without sudo, run", out)
    assert out.rstrip().endswith(f"bash {script.parent}/enable-codex.sh")
    # Once Codex is signed in, a later run says nothing of it.
    (tmp_path / "bot" / ".codex").mkdir()
    (tmp_path / "bot" / ".codex" / "auth.json").write_text("MADE-UP\n")
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "all done" in r.stdout and "enable-codex" not in r.stdout, r.stdout + r.stderr


@ON_LINUX
def test_the_plan_with_codex_alone_names_no_claude_step(tmp_path):
    script, env, log, _state, owner = linux_host._host(tmp_path)
    picked(owner, "codex")
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Claude" not in r.stdout and "ea-bot-token" not in r.stdout and _logged(log) == []


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("models", [None, "claude", "claude codex"])
def test_with_claude_picked_the_root_step_signs_it_in(tmp_path, host, models):
    rc, out, log, _ = _root_step(host, tmp_path, models)
    assert rc == 0, out
    said = _logged(log)
    assert [ln for ln in said if ln.startswith("ea-bot-token")] and REMOVE not in said
    assert ("Next: sign" in out) is (models == "claude codex")


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("models, recorded", [("claude codex", True), ("claude", False), (None, False)])
def test_a_claude_that_was_never_signed_in_is_recorded_only_beside_codex(tmp_path, host, models, recorded):
    """With Claude alone the record stays as it is, so that the doctor goes
    on saying that the sign-in is missing."""
    rc, out, log, _ = _root_step(host, tmp_path, models, token="exit 1\n")
    assert rc == 1, out
    assert (REMOVE in _logged(log)) is recorded
    assert ("Claude is not signed in, so" in out) is recorded
    if recorded:
        assert "To add Claude, run: bash " in out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
