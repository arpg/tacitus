"""A scratch checkout for the tests that run the real scripts/install/setup.sh
(tests/test_setup_crontab*.py, tests/test_setup_run.py): stub crontab,
systemctl and python3 -m pip, a scratch HOME, and a PATH of the test's own
tools and the wall's guard (tests/host_tools.toolbox), so no host state is
read or written. `audit` is the daily audit's own cron parser
(scripts/boundary-audit.py)."""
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

import host_tools

ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location("boundary_audit_for_setup",
                                               ROOT / "scripts" / "boundary-audit.py")
audit = importlib.util.module_from_spec(_spec)
sys.modules["boundary_audit_for_setup"] = audit   # dataclasses look their module up
_spec.loader.exec_module(audit)

STUBS = {
    "pip": "#!/bin/sh\nexit 0\n",
    "systemctl": "#!/bin/sh\nexit 0\n",
    # `crontab -l` prints the current table (exit 1 and one line for none);
    # `crontab -` replaces it once its input ends, as the real one does
    "crontab": ('#!/bin/sh\n'
                'if [ "$1" = "-l" ]; then\n'
                '    [ -f "$CRONTAB_FILE" ] || { echo "no crontab for you" >&2; exit 1; }\n'
                '    cat "$CRONTAB_FILE"; exit $?\n'
                'fi\n'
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
    # resident_io.py and atomic_io.py: how user_init.py reads the resident's tree
    for name in ("ea_config.py", "policy_switches.py", "owner_trust.py", "brand.py", "published_apps.py",
                 "resident_io.py", "atomic_io.py"):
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
        "EA_PRIVATE_DIR": str(home / ".ea-private"),
        "EA_BOT_HOME": str(base / "bot-home"),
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
