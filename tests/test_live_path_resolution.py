"""The paths that used to be written into the code (the resident's home,
the owner-private log dir, the EA tree validate_config.py checks) now come
from the one place the rest of the code takes them, so a test run's
scratch trees cover them. On the live layout they resolve to exactly the
paths they did before: the owner's HOME is his passwd home, no
EA_PRIVATE_DIR or EA_BOT_HOME is set, and the ea-bot account's home is
/home/ea-bot. Every live layout here is made up: a stand-in passwd and
homes in the test's own directory."""
import importlib.util
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import log_paths  # noqa: E402
import owner_trust  # noqa: E402

LIVE_RESIDENT_HOME = "/home/ea-bot"


def _passwd(homes: dict):
    """A getpwnam that knows only `homes` (name: home)."""
    def getpwnam(name):
        if name in homes:
            return pwd.struct_passwd((name, "x", 990, 990, "", homes[name], "/usr/sbin/nologin"))
        raise KeyError(name)
    return getpwnam


# ── the resident's home ───────────────────────────────────────────────

def test_the_resident_home_is_the_accounts_passwd_home_on_the_live_layout(monkeypatch):
    monkeypatch.delenv("EA_BOT_HOME", raising=False)
    monkeypatch.delenv("EA_RESIDENT_USER", raising=False)
    monkeypatch.setattr(owner_trust.pwd, "getpwnam", _passwd({"ea-bot": LIVE_RESIDENT_HOME}))
    assert owner_trust.resident_user() == "ea-bot"
    assert owner_trust.resident_home() == Path(LIVE_RESIDENT_HOME)


def test_the_resident_home_follows_ea_bot_home_and_the_account_name(monkeypatch, tmp_path):
    monkeypatch.setattr(owner_trust.pwd, "getpwnam", _passwd({"ea-bot": LIVE_RESIDENT_HOME,
                                                              "helper": "/srv/helper"}))
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path / "home"))
    assert owner_trust.resident_home() == tmp_path / "home"
    monkeypatch.delenv("EA_BOT_HOME")
    monkeypatch.setenv("EA_RESIDENT_USER", "helper")
    assert owner_trust.resident_user() == "helper" and owner_trust.resident_home() == Path("/srv/helper")
    assert owner_trust.resident_home("ea-bot") == Path(LIVE_RESIDENT_HOME)


def test_without_the_account_the_resident_home_is_where_the_install_makes_it(monkeypatch):
    monkeypatch.delenv("EA_BOT_HOME", raising=False)
    monkeypatch.delenv("EA_RESIDENT_USER", raising=False)
    monkeypatch.setattr(owner_trust.pwd, "getpwnam", _passwd({}))
    monkeypatch.setattr(owner_trust.sys, "platform", "linux")
    assert owner_trust.resident_home() == Path("/home/ea-bot")
    monkeypatch.setattr(owner_trust.sys, "platform", "darwin")
    assert owner_trust.resident_home() == Path("/Users/ea-bot")


_CONSTANTS = r'''
import json, pwd, sys
real = pwd.getpwnam
def getpwnam(name):
    if name == "ea-bot":
        return pwd.struct_passwd(("ea-bot", "x", 990, 990, "", "/home/ea-bot", "/usr/sbin/nologin"))
    return real(name)
pwd.getpwnam = getpwnam
sys.path.insert(0, sys.argv[1])
import codex_harness, codex_turn, draft_ab
print(json.dumps({
    "BOT_HOME": str(codex_harness.BOT_HOME), "BOT_TREE": str(codex_harness.BOT_TREE),
    "RESIDENT": codex_harness.RESIDENT, "CODEX_TMP": str(codex_harness.CODEX_TMP),
    "LANE_CWD": str(codex_harness.LANE_CWD), "scratch": str(codex_harness.scratch_root("j1")),
    "REAL_EA_DIR": str(codex_turn.REAL_EA_DIR),
    "EA_BOT_HOME": str(draft_ab.EA_BOT_HOME), "USER_PROFILE": str(draft_ab.USER_PROFILE),
    "named": draft_ab._PATH.findall("see /home/ea-bot/.ea/state/ctx-1.txt and /home/other/x.txt"),
}))
'''


def test_the_module_paths_are_the_ones_written_before_on_the_live_layout(tmp_path):
    """codex_harness and draft_ab read the resident's home once, at import:
    a fresh interpreter with the live layout's passwd and environment."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("EA_BOT_HOME", "EA_RESIDENT_USER", "EA_BOT_SCRIPT_DIR")}
    env["EA_DIR"] = str(tmp_path / "ea")
    r = subprocess.run([sys.executable, "-c", _CONSTANTS, str(ROOT / "preprocessor")],
                       capture_output=True, text=True, env=env, timeout=60, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got == {
        "BOT_HOME": "/home/ea-bot", "BOT_TREE": "/home/ea-bot/ea-system", "RESIDENT": "ea-bot",
        "CODEX_TMP": "/home/ea-bot/.ea/state/codex-tmp", "LANE_CWD": "/home/ea-bot/.ea/state/codex-lane",
        "scratch": "/home/ea-bot/.ea/state/codex-ghost/j1/ea", "REAL_EA_DIR": "/home/ea-bot/.ea",
        "EA_BOT_HOME": "/home/ea-bot", "USER_PROFILE": "/home/ea-bot/.ea/config/user-profile.json",
        "named": ["/home/ea-bot/.ea/state/ctx-1.txt"],
    }


def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_live_paths", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_reads_the_resident_home_from_the_one_place(monkeypatch, tmp_path):
    doctor = _doctor()
    monkeypatch.delenv("EA_BOT_HOME", raising=False)
    monkeypatch.delenv("EA_RESIDENT_USER", raising=False)
    monkeypatch.setenv("EA_RESIDENT_USER", "helper")     # the doctor checks ea-bot whatever it says
    monkeypatch.setattr(pwd, "getpwnam", _passwd({"ea-bot": LIVE_RESIDENT_HOME, "helper": "/srv/helper"}))
    assert doctor._resident_home() == Path(LIVE_RESIDENT_HOME)
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path))
    assert doctor._resident_home() == tmp_path
    monkeypatch.setattr(pwd, "getpwnam", _passwd({}))
    with pytest.raises(KeyError):
        doctor._resident_home()      # no account: each check says so as before


# ── the owner-private log dir ─────────────────────────────────────────

def test_owner_logs_are_where_they_were_on_the_live_layout(monkeypatch, tmp_path):
    """HOME is the passwd home and no EA_PRIVATE_DIR is set: the logs are
    in `.ea-private/logs` in that home, as Path.home() put them."""
    home = tmp_path / "owner"
    home.mkdir()
    monkeypatch.delenv("EA_PRIVATE_DIR", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(owner_trust, "owner_home", lambda: home)
    d = log_paths.owner_log_dir()
    assert d == Path.home() / ".ea-private" / "logs" == home / ".ea-private" / "logs"
    assert d.is_dir() and (d.stat().st_mode & 0o077) == 0 and (d.parent.stat().st_mode & 0o077) == 0
    assert log_paths.owner_log("ledger-reconcile.log") == d / "ledger-reconcile.log"


def test_owner_logs_follow_the_private_dir_setting(monkeypatch, tmp_path):
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(owner_trust, "owner_home", lambda: tmp_path / "never")
    assert log_paths.owner_log_dir() == tmp_path / "private" / "logs"
    assert not (tmp_path / "never").exists()


# ── validate_config.py ────────────────────────────────────────────────

def _validate(env_extra: dict, drop=()) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("EA_DIR", "CI", *drop)}
    env.update(env_extra)
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "validate_config.py")],
                       capture_output=True, text=True, env=env, timeout=60, cwd=str(ROOT))
    return r.stdout + r.stderr


def test_validate_config_checks_home_ea_on_the_live_layout(tmp_path):
    home = tmp_path / "owner"
    (home / ".ea" / "config").mkdir(parents=True)
    out = _validate({"HOME": str(home)})
    assert f"not found at {home}/.ea/config/user-profile.json" in out


def test_validate_config_checks_the_tree_the_doctor_names(tmp_path):
    """ea-doctor.py runs it with EA_DIR set to the tree it checks."""
    home, tree = tmp_path / "owner", tmp_path / "tree"
    (home / ".ea" / "config").mkdir(parents=True)
    (tree / "config").mkdir(parents=True)
    out = _validate({"HOME": str(home), "EA_DIR": str(tree), "EA_PRIVATE_DIR": str(tmp_path / "private"),
                     "EA_BOT_HOME": str(tmp_path / "bot-home")})
    assert f"not found at {tree}/config/user-profile.json" in out
    assert str(home) not in out
