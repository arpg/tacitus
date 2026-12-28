"""scripts/ea-bot-shell.sh runs as the owner and runs Python and reads deny
lists from the tree it sits in. ea-bot owns the directory above its
~/ea-system and can swap that tree, so the script refuses to run from a
tree under ea-bot's home and names /opt/ea-system instead."""
import subprocess
from pathlib import Path
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import host_tools  # noqa: E402  (PATHs that never reach the host's crontab, systemctl, pip)

ROOT = Path(__file__).resolve().parents[1]
SHELL = (ROOT / "scripts" / "ea-bot-shell.sh").read_text()


def _guard() -> str:
    start = SHELL.index("OWNER_CODE_DIR=/opt/ea-system")
    end = SHELL.index("esac\n", start) + len("esac\n")
    return SHELL[start:end]


def _env(home: Path) -> dict:
    return {"PATH": host_tools.stub_path(base="/usr/bin:/bin"), "EA_BOT_HOME": str(home),
            "EA_DIR": str(home / ".ea"), "EA_PRIVATE_DIR": str(home.parent / "private")}


def _run_guard(where: Path, home: Path) -> subprocess.CompletedProcess:
    scripts = where / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "guard.sh"
    script.write_text("set -euo pipefail\n" + _guard() + 'echo "code=$CODE_DIR"\n')
    return subprocess.run(["bash", str(script)], capture_output=True, text=True,
                          env=_env(home))


def test_the_shell_refuses_to_run_from_ea_bots_tree(tmp_path):
    home = tmp_path / "ea-bot-home"
    r = _run_guard(home / "ea-system", home)
    assert r.returncode == 1 and "refusing to run owner-side code" in r.stderr
    assert "/opt/ea-system" in r.stderr


def test_the_shell_runs_from_a_tree_outside_ea_bots_home(tmp_path):
    home = tmp_path / "ea-bot-home"
    home.mkdir()
    r = _run_guard(tmp_path / "checkout", home)
    assert r.returncode == 0 and f"code={tmp_path / 'checkout'}" in r.stdout


def test_a_link_into_ea_bots_tree_is_resolved_first(tmp_path):
    home = tmp_path / "ea-bot-home"
    (home / "ea-system").mkdir(parents=True)
    link = tmp_path / "looks-like-mine"
    link.symlink_to(home / "ea-system")
    scripts = home / "ea-system" / "scripts"
    scripts.mkdir()
    (scripts / "guard.sh").write_text("set -euo pipefail\n" + _guard())
    r = subprocess.run(["bash", str(link / "scripts" / "guard.sh")], capture_output=True,
                       text=True, env=_env(home))
    assert r.returncode == 1


def _resident_path(tmp_path: Path, system: str) -> str:
    """The PATH the script gives ea-bot, with a helper that names a folder."""
    (tmp_path / "preprocessor").mkdir(exist_ok=True)
    (tmp_path / "preprocessor" / "resident_python.py").write_text(
        "import sys\nassert sys.argv[1:] == ['--installed'] and sys.flags.isolated\nprint('/made/up/bin')\n")
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "uname").write_text(f"#!/bin/sh\necho {system}\n")
    (fake / "uname").chmod(0o755)
    choose = SHELL[SHELL.index('PY_DIR=""\n'):SHELL.index("# The proof to the mail mediator")]
    [line] = [ln for ln in SHELL.splitlines() if ln.startswith('    PATH="')]
    r = subprocess.run(["bash", "-c", f"set -euo pipefail\n{choose}\nX={line.strip()[5:-2]}\necho \"$X\""],
                       capture_output=True, text=True,
                       env={"PATH": host_tools.stub_path(fake, base="/usr/bin:/bin"),
                            "CODE_DIR": str(tmp_path), "EA_BOT_HOME": "/made/up/home",
                            "EA_DIR": str(tmp_path / "ea"), "EA_PRIVATE_DIR": str(tmp_path / "private")})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_on_a_mac_the_assistants_python3_is_the_one_setup_filled(tmp_path):
    system = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/bin:/made/up/home/.local/bin"
    venv = "/made/up/home/ea-system/.venv/bin"
    assert _resident_path(tmp_path, "Darwin") == f"{venv}:/made/up/bin:{system}"
    assert _resident_path(tmp_path, "Linux") == f"{venv}:{system}"


def test_the_owner_side_python_comes_from_the_checked_tree():
    body = SHELL[SHELL.index("esac\n"):]
    assert "$SCRIPT_DIR/../preprocessor" not in SHELL
    for script in ("ea_config.py", "plugin_registry.py", "session_registry.py"):
        assert f'"$CODE_DIR/preprocessor/{script}"' in body, script
    # the inline snippets never import from the caller's working directory
    assert "python3 -c" not in SHELL.replace("`python3 -c`", "")
    assert SHELL.index("EA_BOT_HOME=$(") < SHELL.index("OWNER_CODE_DIR=")
