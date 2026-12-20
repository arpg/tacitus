"""The wall puts a `python3` that is its own interpreter first on every
file's PATH, so a shell script a test runs does not pick Apple's 3.9 on a
Mac (where CI's setup-python hides it)."""
import os
import shutil
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import run_wall  # noqa: E402


def test_a_bare_python3_in_a_files_environment_is_the_walls_interpreter():
    with tempfile.TemporaryDirectory(prefix="wall-python-test-") as tmp:
        env = run_wall.file_env(tmp, {"PATH": "/usr/bin:/bin", "HOME": tmp})
        shim = shutil.which("python3", path=env["PATH"])
        # the wall's guard refuses to run a program it does not know in a test, so
        # the test reads the wrapper instead of running it
        assert f'exec "{sys.executable}" "$@"' in Path(shim).read_text()
        assert os.access(shim, os.X_OK)
        first = env["PATH"].split(os.pathsep)
        assert first[0] == env["WALL_TOOL_GUARD"] and Path(shim).parent == Path(first[1])


def test_the_shim_directory_is_made_once_and_the_header_names_the_interpreter():
    assert run_wall.python_shim_dir() == run_wall.python_shim_dir()
    assert "python3 on every file's PATH is this interpreter" in (TESTS / "run_wall.py").read_text()
