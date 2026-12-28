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
import json
import os
import pwd
import site
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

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


# ── a run with no conftest, or no pytest ─────────────────────────────

# Loaded by the child before pytest reads a file: the accounts' home folders
# become the stand-ins, and only then do the settings that name them go.
STAND_IN = textwrap.dedent('''
    import os, pwd
    from pathlib import Path
    HOME, BOT = os.environ["STAND_IN_HOME"], os.environ["STAND_IN_BOT"]
    real = pwd.getpwuid(os.getuid())


    def record(home):
        return pwd.struct_passwd((*real[:5], home, real[6]))


    pwd.getpwuid = lambda uid: record(HOME)
    pwd.getpwnam = lambda name: record(BOT if name == "ea-bot" else HOME)
    assert str(Path.home()) == os.environ["HOME"] == HOME == os.path.expanduser("~")
    assert pwd.getpwuid(os.geteuid()).pw_dir == HOME
    for name in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME"):
        del os.environ[name]
''')


def _stand_ins(tmp_path):
    """(home, the resident's home, an environment that names nothing else)."""
    home, bot = tmp_path / "home", tmp_path / "bot-home"
    for d in (home / ".ea-private", home / ".ea", bot / ".ea"):
        d.mkdir(parents=True, mode=0o700)
    (tmp_path / "hook").mkdir()
    (tmp_path / "hook" / "stand_in_homes.py").write_text(STAND_IN)
    (tmp_path / "tmp").mkdir()
    env = {k: v for k, v in run_wall._test_env().items() if not k.startswith(("WALL_", "PYTEST_"))}
    env.update(HOME=str(home), EA_DIR=str(home / ".ea"), EA_PRIVATE_DIR=str(home / ".ea-private"), EA_BOT_HOME=str(bot),
               STAND_IN_HOME=str(home), STAND_IN_BOT=str(bot), TMPDIR=str(tmp_path / "tmp"),
               PYTHONPATH=str(tmp_path / "hook"), PYTHONUSERBASE=site.getuserbase(), PYTHONDONTWRITEBYTECODE="1")
    return home, bot, env


def _nothing_written(*homes) -> bool:
    return not [p for h in homes for p in h.rglob("*") if p.name not in (".ea", ".ea-private")]


@pytest.mark.parametrize("how", ["--noconftest", "--confcutdir=/", "conftest"])
def test_a_run_reaches_no_real_folder_with_or_without_conftest(tmp_path, how):
    """The three folders a run gets when the environment names none, in a
    child whose accounts' homes are stand-ins: new ones, never the homes'."""
    home, bot, env = _stand_ins(tmp_path)
    said = tmp_path / "said"
    probe = ("import json, os, pathlib, tests, owner_trust as o; pathlib.Path(os.environ['SAID']).write_text("
             "json.dumps([str(o.private_dir()), str(o.ea_dir()), str(o.resident_home())]))")
    (tmp_path / "hook" / "probe_at_end.py").write_text(
        f"def pytest_sessionfinish(session):\n    import sys\n    sys.path.insert(0, {str(TESTS.parent / 'preprocessor')!r})\n"
        f"    exec({probe!r})\n")
    flags = [] if how == "conftest" else [how]
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "stand_in_homes", "-p", "probe_at_end", "-p", "no:cacheprovider",
                        *flags, "tests/test_graph_gate.py::test_a_tap_asks_the_gate_and_hands_the_answer_on"],
                       cwd=TESTS.parent, env=dict(env, SAID=str(said)), capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    got = [Path(p) for p in json.loads(said.read_text())]
    assert all(p.is_relative_to((tmp_path / "tmp").resolve()) and p.is_dir() for p in got), got
    assert len(set(got)) == 3 and _nothing_written(home, bot)


def test_a_test_that_names_no_folder_writes_in_the_runs_own(tmp_path):
    """The case itself: a test of this folder that sets no private folder
    and keeps a record there, run with --noconftest."""
    home, bot, env = _stand_ins(tmp_path)
    (tmp_path / "hook" / "keeps_a_record.py").write_text(textwrap.dedent(f'''
        import sys


        def pytest_runtest_call(item):
            sys.path.insert(0, {str(TESTS.parent / "preprocessor")!r})
            import gate_passkey_page as page
            page.note_origins([{{"origin": "https://made-up.example.org"}}])
            assert (page.owner_trust.private_dir() / page.ORIGINS).exists()
    '''))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "--noconftest", "-p", "stand_in_homes", "-p", "keeps_a_record",
                        "-p", "no:cacheprovider", "tests/test_tmp_retention.py", "-k", "prefix"],
                       cwd=TESTS.parent, env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and " passed" in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
    assert list((tmp_path / "tmp").glob("ea-private-test-*/gate-passkey-origins.json"))
    assert _nothing_written(home, bot)


@pytest.mark.parametrize("name", ["tests.test_graph_gate", "test_graph_gate"])
def test_a_test_file_imported_alone_reaches_no_real_folder(tmp_path, name):
    """By its package name it gets folders of its own; by its bare name the
    defaults are paths that cannot exist, in the modules that ask too
    (tests/test_ea_dir_default.py)."""
    home, bot, env = _stand_ins(tmp_path)
    prog = ("import stand_in_homes, sys\n"
            f"sys.path[:0] = [{str(TESTS.parent)!r}, {str(TESTS)!r}, {str(TESTS.parent / 'preprocessor')!r}]\n"
            f"import {name}, owner_trust as o, onboarding, ea_channels\n"
            "print(o.private_dir(), o.ea_dir(), o.resident_home(), onboarding.EA_DIR, ea_channels.EA_DIR)")
    r = subprocess.run([sys.executable, "-c", prog], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    got = r.stdout.split()
    own = str((tmp_path / "tmp").resolve()) + os.sep if name.startswith("tests.") else os.devnull + os.sep
    assert len(got) == 5 and all(p.startswith(own) for p in got), got
    assert _nothing_written(home, bot)


# ── the wall ─────────────────────────────────────────────────────────

def test_every_file_gets_its_own_ea_tree_and_private_dir_whatever_the_shell_says(tmp_path):
    live = {"EA_DIR": "/home/someone/.ea", "EA_PRIVATE_DIR": "/home/someone/.ea-private",
            "EA_BOT_HOME": "/home/someone-else", "PATH": os.environ["PATH"]}
    env = run_wall.file_env(str(tmp_path), live)
    for key in ("EA_DIR", "EA_PRIVATE_DIR", "EA_BOT_HOME", "TMPDIR", "WALL_LIVE_LOG"):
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


def test_the_folder_a_codex_probe_starts_in_is_watched():
    import codex_cli
    assert str(Path(pwd.getpwuid(os.geteuid()).pw_dir) / codex_cli.PROBE_DIR_NAME) in run_wall.live_roots({})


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
