"""The wall keeps every test file off the owner's live trees.

A script-style file (one with a __main__ block) runs as `python3 <file>`:
its imports bind their paths (EA_DIR, the owner-private dir) before any
conftest could set them. So the wall sets them for every file it runs,
before the interpreter starts (run_wall.file_env): an EA tree and an
owner-private dir inside the file's own temporary directory, whatever
the shell running the wall names (a developer's shell may name the live
tree), as tests/conftest.py does for a pytest run.

The tripwire: a sample script-style file, run the way the wall runs one,
from a shell whose EA_DIR, EA_PRIVATE_DIR and HOME name a sentinel tree,
imports what Home, the cases and the ledger import at module level, reads
through them, and records every path it opens (an audit hook): none may
be under the sentinel, the owner's real `.ea` and `.ea-private`, or the
resident's home."""
import os
import pwd
import site
import stat
import sys
import textwrap
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import run_wall  # noqa: E402

# Indented here (the wall reads a line that starts with its guard as this
# file's runner) and dedented when written.
SAMPLE = textwrap.dedent('''
    import os, sys
    WATCH = tuple(r.rstrip("/") + "/" for r in os.environ["WALL_TRIPWIRE"].split(os.pathsep) if r)
    opened = []


    def watch(event, args):
        if event not in ("open", "sqlite3.connect", "os.listdir", "os.scandir") or not args:
            return
        path = args[0]
        if isinstance(path, bytes):
            path = path.decode("utf-8", "replace")
        if isinstance(path, str) and (os.path.abspath(path) + "/").startswith(WATCH):
            opened.append((event, path))


    sys.addaudithook(watch)
    sys.path.insert(0, os.path.join(os.environ["WALL_REPO"], "preprocessor"))
    import case_surface, home_screen, ledger, letters, owner_trust, preferences  # noqa: E401,E402


    def main():
        for read in (case_surface.load_cases, preferences.load, ledger.get_open_entries,
                     lambda: home_screen._ea_dir(), lambda: owner_trust.private_dir().exists()):
            try:
                read()
            except Exception:
                pass
        print("OPENED", opened)
        return 1 if opened else 0


    if __name__ == "__main__":
        sys.exit(main())
''')


def _resident_home() -> str:
    try:
        return pwd.getpwnam("ea-bot").pw_dir
    except KeyError:
        return ""


def test_every_file_gets_its_own_ea_tree_and_private_dir_whatever_the_shell_says(tmp_path):
    live = {"EA_DIR": "/home/someone/.ea", "EA_PRIVATE_DIR": "/home/someone/.ea-private", "PATH": os.environ["PATH"]}
    env = run_wall.file_env(str(tmp_path), live)
    for key in ("EA_DIR", "EA_PRIVATE_DIR", "TMPDIR"):
        assert Path(env[key]).resolve().is_relative_to(tmp_path.resolve()), key
    assert stat.S_IMODE(os.stat(env["EA_PRIVATE_DIR"]).st_mode) == 0o700
    assert env["EA_CLAUDE_PROBE"] == "off" and not [k for k in env if k.startswith("GIT_")]


def test_a_script_style_file_opens_nothing_under_the_live_trees(tmp_path):
    sentinel = tmp_path / "sentinel-home"             # never made: a read there is a read of "the live tree"
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir)
    watch = [str(sentinel), str(home / ".ea"), str(home / ".ea-private"), _resident_home()]
    if (home / ".ea").exists():
        watch.append(os.path.realpath(home / ".ea"))
    sample = tmp_path / "test_sample_script_style.py"
    sample.write_text(SAMPLE)
    # a shell whose EA_DIR, private dir and home name the sentinel; the
    # user's own packages stay where they are
    shell = dict(run_wall._test_env(), EA_DIR=str(sentinel / ".ea"), EA_PRIVATE_DIR=str(sentinel / ".ea-private"),
                 HOME=str(sentinel), PYTHONUSERBASE=site.getuserbase(),
                 WALL_TRIPWIRE=os.pathsep.join(w for w in watch if w), WALL_REPO=str(TESTS.parent))
    ok, label, out = run_wall.check_file(sample, shell)
    assert ok, out[-2000:]
    assert "OPENED []" in out
    assert not sentinel.exists()
