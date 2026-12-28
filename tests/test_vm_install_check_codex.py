"""The install check for a person who uses Codex alone: scripts/dev/
vm_install_check.py --models codex, and the made-up Codex it installs
(tests/install/fake-codex.sh). Nothing here starts a real Codex."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import test_vm_install_check as base  # noqa: E402

vic = base.vic
_fixed_local_names = base._fixed_local_names    # an autouse fixture holds in its own module only
FAKE = ROOT / "tests" / "install" / "fake-codex.sh"
GOOD = [("install.sh --no-launch", lambda: vic.Result(0, "[install] Using Codex.\nReady.\nrecorded: codex\n")),
        ("root-step.exp", lambda: vic.Result(1, "    steps to run = web-serve\nfailed: web-serve\n")),
        ("owner_steps.py list", lambda: vic.Result(0, "Type:  codex login\nType:  bash deploy/enable-codex.sh\n")),
        ("model_routing.py set-up", lambda: vic.Result(
            0, '{"set_up": ["codex"], "recorded": {}}\n*Hosted model:* Codex for every task not set apart.\n'))]


def _codex(tmp_path, overrides=(), args=()):
    rc, rep, runner = base._run(tmp_path, args=("--models", "codex", *args), overrides=[*overrides, *GOOD])
    return rc, {s["id"]: s for s in rep["steps"]}, rep, runner


def test_codex_alone_runs_its_own_steps_and_passes(tmp_path):
    rc, rows, rep, runner = _codex(tmp_path)
    assert rc == 0, rep["verdict"]
    for sid in ("codex-program", "install", "codex", "owner-steps", "codex-alone"):
        assert rows[sid]["result"] == "pass", rows[sid]
    assert runner.sent["~/vmcheck/codex/bin/codex"] == FAKE.read_bytes()
    said = next(c for c in runner.calls if "enable-codex.sh" in c)
    assert said.index("codex login --device-auth") < said.index("bash deploy/enable-codex.sh")
    doctors = [c for c in runner.calls if "ea-doctor.py" in c]
    assert len(doctors) == 2 and not any("Claude login" in c for c in doctors)
    assert rep["models"] == "codex" and next(tmp_path.glob("*.md")).name.endswith("-assistant-codex.md")


def test_a_run_for_claude_leaves_the_codex_steps_out(tmp_path):
    _, rep, runner = base._run(tmp_path)
    for row in rep["steps"]:
        if row["id"] in ("codex-program", "codex", "owner-steps", "codex-alone"):
            assert (row["result"], row["note"]) == ("skip", "only with --models codex")
    assert not any("codex" in c for c in runner.calls)
    assert all("ea-bot: Claude login" in c for c in runner.calls if "ea-doctor.py" in c)


@pytest.mark.parametrize("step, pattern, line", [
    ("root-plan", "apply-host.sh --plan", "  to do  ea-bot's Claude login: a browser and your Claude account"),
    ("doctor", "ea-doctor.py", "         fix: bash /home/tester/ea-system/scripts/install/ea-bot-token.sh"),
    ("setup-mode", "setup.sh --profile", "Now sign ea-bot in to Claude."),
    ("install", "install.sh --no-launch", "recorded: codex\ncurl -fsSL https://claude.ai/install.sh | bash"),
])
def test_a_step_that_asks_for_claude_fails(tmp_path, step, pattern, line):
    out = line + "\n66 ok, 17 warn, 0 FAIL  (/home/tester/.ea)\n"
    rc, rows, _, _ = _codex(tmp_path, overrides=[(pattern, lambda: vic.Result(0, out))])
    assert rc == 1 and rows[step]["result"] == "fail"
    assert rows[step]["note"].startswith("with Codex alone, it asks for Claude: ")


def test_a_commit_title_that_names_claude_is_no_request_for_it(tmp_path):
    title = "0abc123 You can sign in to Claude again from the web app\n"
    assert vic.ASKS_FOR_CLAUDE.search(title)
    rc, rows, rep, _ = _codex(tmp_path, overrides=[("git log --oneline", lambda: vic.Result(0, title))])
    assert rc == 0 and rows["fetch"]["result"] == "pass", rep["verdict"]


def test_what_the_service_account_script_prints_for_claude_is_found():
    """The lines that script has for an install with Claude, as they stand."""
    text = (ROOT / "scripts" / "install" / "setup-ea-user.sh").read_text()
    said = [ln.split('"', 1)[1].rsplit('"', 1)[0] for ln in text.splitlines()
            if ln.strip().startswith("echo ") and "claude" in ln.split("echo ", 1)[1].lower()]
    asks = [ln for ln in said if vic.ASKS_FOR_CLAUDE.search(ln)]
    for part in ("Claude Code in (/login", "env HOME=$EA_BOT_HOME claude", "Installing Claude Code for ea-bot"):
        assert any(part in ln for ln in asks), part
    assert not [ln for ln in asks if "gets no Claude Code" in ln]


def test_the_persons_steps_with_codex_alone_hold_no_request_for_claude():
    sys.path.insert(0, str(ROOT / "scripts" / "install"))
    import owner_steps as O
    for mode in O.MODES:
        for plat in O.PLATFORMS:
            said = O.render_list(O.owner_steps(mode, plat, models=("codex",)), mode, plat)
            for s in O.page_steps({"profile": mode, "chat": "web", "harness": "codex", "models": ("codex",)}, plat):
                said += "\n".join(["", s["title"], s["why"], *s.get("items", ()), s["text"], *s["commands"]])
            assert "What you do not get with Codex alone" in said
            hit = vic.ASKS_FOR_CLAUDE.search(vic.OFFERS_CLAUDE.sub("", said))
            assert not hit, (mode, plat, hit[0])


def test_a_list_without_the_codex_sign_ins_fails(tmp_path):
    bad = [("owner_steps.py list", lambda: vic.Result(0, "Type:  sudo bash deploy/apply-host.sh\n"))]
    rc, rows, _, _ = _codex(tmp_path, overrides=bad)
    assert rc == 1 and "both Codex sign-ins" in rows["owner-steps"]["note"]


def test_the_list_of_what_codex_alone_lacks_is_no_request_for_claude():
    whole = (ROOT / "install.sh").read_text()
    text = whole.split("codex_alone() {", 1)[1].split("\n}\n", 1)[0]
    assert "Claude account" in text and not vic.ASKS_FOR_CLAUDE.search(text)
    offer = [ln.split('"')[1] for ln in whole.splitlines() if "To add Claude later" in ln]
    assert len(offer) == 1 and vic.ASKS_FOR_CLAUDE.search(offer[0])
    assert not vic.ASKS_FOR_CLAUDE.search(vic.OFFERS_CLAUDE.sub("", offer[0]))


def test_the_offer_to_add_claude_later_passes_and_a_request_beside_it_does_not(tmp_path):
    offer = "  To add Claude later, run one command: bash scripts/install/ea-bot-token.sh\n"
    _, rows, _, _ = _codex(tmp_path, overrides=[("install.sh --check", lambda: vic.Result(0, offer))])
    assert rows["install-check"]["result"] == "pass", rows["install-check"]
    both = offer + "Now sign in to Claude.\n"
    (tmp_path / "again").mkdir()
    _, rows, _, _ = _codex(tmp_path / "again", overrides=[("install.sh --check", lambda: vic.Result(0, both))])
    assert rows["install-check"]["result"] == "fail"


@pytest.mark.parametrize("said, why", [
    ('{"set_up": ["claude", "codex"]}\n*Hosted model:* Codex for every task\n', "set up:"),
    ('{"set_up": ["codex"]}\n*Hosted model:* Claude for every task. Only Codex is set up on this computer.\n', "Claude"),
    ('{"set_up": ["codex"]}\n*Hosted model:* Codex for every task\nfound: /home/ea-bot/.local/bin/claude\n',
     "a Claude was installed"),
])
def test_codex_alone_is_looked_at_and_not_assumed(tmp_path, said, why):
    rc, rows, _, _ = _codex(tmp_path, overrides=[("model_routing.py set-up", lambda: vic.Result(0, said))])
    assert rc == 1 and rows["codex-alone"]["result"] == "fail" and why in rows["codex-alone"]["note"]


def test_an_answer_that_is_not_codex_fails_the_install(tmp_path):
    bad = [("install.sh --no-launch", lambda: vic.Result(0, "Ready.\nrecorded: claude\n"))]
    _, rows, _, _ = _codex(tmp_path, overrides=bad)
    assert rows["install"]["result"] == "fail" and "did not take Codex" in rows["install"]["note"]


def test_a_machine_with_a_real_program_is_refused(tmp_path):
    bad = [("command -v $p", lambda: vic.Result(0, "found: /usr/bin/claude\n"))]
    _, rows, _, runner = _codex(tmp_path, overrides=bad)
    assert rows["codex-program"]["result"] == "fail" and "/usr/bin/claude" in rows["codex-program"]["note"]
    assert "~/vmcheck/codex/bin/codex" not in runner.sent


def test_the_claude_sign_in_is_no_person_step_with_codex_alone(tmp_path):
    out = "    steps to run = bot-login\nfailed: bot-login\n"
    _, rows, _, _ = _codex(tmp_path, overrides=[("root-step.exp", lambda: vic.Result(1, out))])
    assert rows["root"]["result"] == "fail"


# ── The made-up Codex, as the product calls it ───────────────────────
@pytest.fixture
def fake(tmp_path, monkeypatch):
    program = tmp_path / "bin" / "codex"
    program.parent.mkdir()
    program.write_bytes(FAKE.read_bytes())
    program.chmod(0o755)
    (tmp_path / "home").mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "CODEX_HOME": str(tmp_path / "home/.codex")}

    def run(*args, cwd=None):
        return subprocess.run([str(program), *args], env=env, cwd=cwd, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=30)
    run.program, run.env = program, env
    return run


def test_the_made_up_codex_signs_in_once_and_says_so(fake):
    out = fake("login", "status")
    assert out.returncode == 1 and "Not logged in" in out.stderr
    assert fake("login", "--device-auth").returncode == 0
    out = fake("login", "status")
    assert out.returncode == 0 and out.stderr.startswith("Logged in")
    auth = Path(fake.env["CODEX_HOME"]) / "auth.json"
    assert json.loads(auth.read_text()) == {"made_up": True} and auth.stat().st_mode & 0o077 == 0


def test_the_made_up_codex_answers_the_products_own_test_question(fake):
    """codex_cli.py probe is what deploy/enable-codex.sh asks before it
    records Codex as set up."""
    import codex_cli
    assert codex_cli.CODEX_BIN == os.environ.get("EA_CODEX_BIN", "codex"), "the variable that picks the program"
    # A PATH with no Codex: a developer's own must never answer here.
    path = f"{fake.program.parent}:{ROOT}/tests/live_paths/guard:/usr/bin:/bin"
    assert shutil.which("codex", path=path) == str(fake.program)
    env = {**fake.env, "EA_CODEX_BIN": str(fake.program), "PATH": path,
           "EA_DIR": str(Path(fake.env["HOME"]) / ".ea")}
    # The probe's own folder is in the account's home, which HOME does not
    # move: here it is one of the test's (test_codex_cli.py tests the real rule).
    folder = Path(fake.env["HOME"]) / "probe"
    folder.mkdir(mode=0o700)
    probe = [sys.executable, "-c", "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import codex_cli; "
             "codex_cli.probe_root = lambda: Path(sys.argv[2]); sys.exit(codex_cli.main(['probe']))",
             str(ROOT / "preprocessor"), str(folder)]

    def ask():
        return subprocess.run(probe, env=env, capture_output=True, text=True, timeout=60)
    assert ask().returncode != 0, "not signed in"
    fake("login", "--device-auth")
    out = ask()
    assert out.returncode == 0, out.stdout + out.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="the system sandbox of a Mac")
def test_the_made_up_codex_keeps_a_command_in_its_folder(fake, tmp_path):
    inside, outside = tmp_path / "in", tmp_path / "out"
    inside.mkdir()
    line = f"echo a > here; echo b > {outside}; echo $CODEX_SANDBOX_NETWORK_DISABLED"
    out = fake("sandbox", "-c", "k=v", "--", "/bin/sh", "-c", line, cwd=inside)
    assert out.stdout.strip() == "1" and (inside / "here").exists() and not outside.exists()
