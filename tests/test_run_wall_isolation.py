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
resident's home.

The wall's own check (tests/live_paths/sitecustomize.py, the same audit
hook in every Python process a file starts): a file that opens, lists or
writes a path under those trees fails and its line names the path and
the function; the one listed exception is the term list
tests/test_no_owner_data.py reads."""
import os
import pwd
import site
import stat
import subprocess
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


LIVE_SAMPLE = textwrap.dedent('''
    import os, subprocess, sys
    HOME = os.environ["HOME"]


    def main():
        for read in (lambda: open(os.path.join(HOME, ".ea", "config", "user-profile.json")),
                     lambda: os.mkdir(os.path.join(HOME, ".ea-private", "logs"))):
            try:
                read()
            except OSError:
                pass
        subprocess.run([sys.executable, "-c", "import os; os.listdir(os.path.join(os.environ['HOME'], '.ea'))"],
                       capture_output=True)
        print("1 passed")
        return 0


    if __name__ == "__main__":
        sys.exit(main())
''')


def _resident_home() -> str:
    try:
        return pwd.getpwnam("ea-bot").pw_dir
    except KeyError:
        return ""


def test_every_file_gets_its_own_ea_tree_and_private_dir_whatever_the_shell_says(tmp_path):
    live = {"EA_DIR": "/home/someone/.ea", "EA_PRIVATE_DIR": "/home/someone/.ea-private",
            "EA_BOT_HOME": "/home/someone-else", "PATH": os.environ["PATH"]}
    env = run_wall.file_env(str(tmp_path), live)
    for key in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME", "TMPDIR", "WALL_LIVE_LOG",
                "EA_GRAPH_GATE_MARKER", "EA_GRAPH_GATE_SOCKET"):
        assert Path(env[key]).resolve().is_relative_to(tmp_path.resolve()), key
    # the machine's Graph gate, on or off, is not this file's
    assert not os.path.exists(env["EA_GRAPH_GATE_MARKER"])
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


def test_a_file_that_opens_lists_or_writes_a_live_path_fails_and_names_it(tmp_path):
    """Its tests pass; the wall fails it all the same, and names each path,
    from the file's own process and from a Python process it started."""
    sentinel = tmp_path / "sentinel-home"             # never made: the "live" home
    sample = tmp_path / "test_sample_live_reads.py"
    sample.write_text(LIVE_SAMPLE)
    shell = dict(run_wall._test_env(), HOME=str(sentinel), PYTHONUSERBASE=site.getuserbase(), WALL_LIVE_CHECK="on")
    ok, label, out = run_wall.check_file(sample, shell)
    assert not ok and label.startswith("opened 3 live path(s): "), label
    assert f"open {sentinel}/.ea/config/user-profile.json  via " in out
    assert f"os.mkdir {sentinel}/.ea-private/logs  via " in out
    assert f"os.listdir {sentinel}/.ea  via " in out
    assert not sentinel.exists()


def test_the_check_records_nothing_under_code_and_can_be_turned_off(tmp_path):
    root, code = tmp_path / "root", tmp_path / "root" / "code"
    code.mkdir(parents=True)
    (code / "mod.py").write_text("X = 1\n")
    log = tmp_path / "log"
    env = dict(os.environ, WALL_LIVE_ROOTS=str(root), WALL_LIVE_ALLOW=str(code), WALL_LIVE_LOG=str(log),
               WALL_LIVE_REPO=str(TESTS.parent), PYTHONPATH=str(run_wall.LIVE_HOOK))
    prog = (f"import sys; sys.path.insert(0, {str(code)!r}); import mod\n"
            f"try:\n    open({str(root / 'data.json')!r})\nexcept OSError as e:\n    print(type(e).__name__)")
    r = subprocess.run([sys.executable, "-c", prog], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "FileNotFoundError", r.stderr   # the open itself is unchanged
    recs = run_wall.live_records(str(log))
    assert [(x["event"], x["path"]) for x in recs] == [("open", str(root / "data.json"))]
    assert recs[0]["mode"] == "r"
    unshifted = {k: v for k, v in run_wall._test_env().items() if k != "WALL_CLOCK_SHIFT"}
    off = run_wall.file_env(str(tmp_path / "off"), dict(unshifted, WALL_LIVE_CHECK="off"))
    # off, no path is watched; the tool guard stays (it has no switch) and logs where the wall reads
    assert not [k for k in off if k.startswith("WALL_LIVE") and k not in ("WALL_LIVE_CHECK", "WALL_LIVE_LOG")]
    assert off["PATH"].split(os.pathsep)[0] == run_wall.tool_guard_dir() == off["WALL_TOOL_GUARD"]


def test_the_one_exception_is_the_term_list_read_by_its_own_file(tmp_path, monkeypatch):
    monkeypatch.setattr(run_wall, "owner_private_dir", lambda: str(tmp_path / "private"))
    name, terms_file = run_wall.LIVE_EXCEPTION
    terms = str(tmp_path / "private" / terms_file)
    read = {"event": "open", "path": terms, "mode": "r", "flags": os.O_RDONLY, "stack": []}
    others = [dict(read, mode="a"), dict(read, mode=None, flags=os.O_WRONLY | os.O_CREAT),
              dict(read, event="os.listdir"), dict(read, path=str(tmp_path / "private" / "secrets.env"))]
    assert run_wall.live_findings(Path(name), [read]) == []
    assert run_wall.live_findings(Path(name), others) == others
    assert run_wall.live_findings(Path("test_something_else.py"), [read]) == [read]


def test_the_exception_is_the_term_list_its_file_declares():
    name, terms_file = run_wall.LIVE_EXCEPTION
    src = (TESTS / name).read_text()
    assert f'TERMS_FILE = "{terms_file}"' in src
    assert "run_wall.LIVE_EXCEPTION" in src
