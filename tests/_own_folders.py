"""The process of a test run reaches none of the owner's folders, however it
is started.

The owner-private folder (owner_trust.private_dir), the EA tree (EA_DIR)
and the resident's home (owner_trust.resident_home) default to the real
ones, in the home folders the system's accounts name. As this file loads,
each one the environment does not name becomes a new empty folder.

`tests/__init__.py` loads it: Python runs that before any file of this
folder that is imported as `tests.<name>`, which is how pytest imports
every test file, also with `--noconftest`, `--confcutdir` or one file
named. `conftest.py` loads it too, for a program that imports conftest
alone. The wall names the three for each file (run_wall.file_env). A test
file imported by its bare name in another program runs none of these:
owner_trust.hand_run_test answers for it.

A child process inherits them. A test that builds a child's environment
from nothing names the three there itself (tests/test_child_env_lint.py).

It sets these three and nothing else: the live lanes of CI run with
`--noconftest` to keep the real host tools and HOME.
"""
import os
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import _tmp_retention  # noqa: E402  (a sandbox made here is marked in use)

# No symlinked ancestor: macOS keeps /var, where its temp folder is, behind one.
_TMP = os.path.realpath(tempfile.gettempdir())
# A literal prefix each, so _tmp_retention removes a kept one after a day.
for _name, _make in (("EA_PRIVATE_DIR", lambda: tempfile.mkdtemp(prefix="ea-private-test-", dir=_TMP)),
                     ("EA_BOT_HOME", lambda: tempfile.mkdtemp(prefix="ea-bot-home-test-", dir=_TMP)),
                     ("EA_DIR", lambda: tempfile.mkdtemp(prefix="ea-test-session-", dir=_TMP))):
    if not os.environ.get(_name):
        os.environ[_name] = _make()
        _tmp_retention.mark_in_use(os.environ[_name])
