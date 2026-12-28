"""A made-up update for the tests of a release's packages for the assistant
account's own Python environment (test_resident_packages.py,
test_resident_packages_retry.py): an environment made by hand, the
assistant's copy with an installed release beside it (`world`), and an
installed updater with a made-up index (`pkg`).

Everything runs in temp directories, as tests/test_update_packages.py
does: made-up wheels, a made-up index on disk (file://), a fake signed
origin, the release layout, and an assistant's copy with a venv that is
either made here by hand (folder names only) or a real one with no pip.
One account runs a test, so "the assistant's process" is a process whose
os.geteuid answers another uid than the one that holds the files."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import update  # noqa: E402
import update_status as us  # noqa: E402
from test_update import _not_in_a_container, _versions, env, git, install  # noqa: E402,F401
from test_update_packages import H, _set_update, make_index, make_wheel  # noqa: E402

HOOK = REPO / "preprocessor" / "release_packages.py"
ME = os.geteuid()
ASSISTANT = ME + 4242
TAG = f"python{sys.version_info[0]}.{sys.version_info[1]}"


def _hook(path: Path = HOOK):
    spec = importlib.util.spec_from_file_location("release_packages_resident_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _no_group_write(top: Path) -> None:
    for dirpath, dirs, files in os.walk(top):
        for n in dirs + files:
            p = os.path.join(dirpath, n)
            if not os.path.islink(p):
                os.chmod(p, os.stat(p).st_mode & ~0o022)
    os.chmod(top, os.stat(top).st_mode & ~0o022)


def fake_venv(lanes: Path, have: dict | None = None, lib: str = TAG, records: dict | None = None,
              home: str | None = None) -> Path:
    """An environment as the owner reads it: `bin/python3`, one lib folder,
    a dist-info folder per held package (`records`: its RECORD text), and a
    pyvenv.cfg naming the interpreter it was made from (the updater's own
    unless `home` says another; "" writes none)."""
    venv = lanes / ".venv"
    (venv / "bin").mkdir(parents=True)
    if home != "":
        (venv / "pyvenv.cfg").write_text(f"home = {home or update._updater_base()}\ninclude-system-site-packages = false\n")
    (venv / "bin" / "python3").write_text("")
    site = venv / "lib" / lib / "site-packages"
    site.mkdir(parents=True)
    for name, version in (have or {}).items():
        info = site / f"{name.replace('-', '_')}-{version}.dist-info"
        info.mkdir()
        (info / "RECORD").write_text((records or {}).get(name, f"{name.replace('-', '_')}/__init__.py,,\n"))
    return venv


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The assistant's copy (a git tree at one commit), an installed
    release that holds a folder for this interpreter and that commit, and
    the live link. The files belong to this account; `as_assistant()`
    makes this process another one."""
    lanes = tmp_path / "home" / "ea-system"
    (lanes / "preprocessor").mkdir(parents=True)
    (lanes / "preprocessor" / "release_packages.py").write_text(HOOK.read_text())
    git(lanes, "init", "-q")
    git(lanes, "add", "-A")
    git(lanes, "commit", "-qm", "the release")
    head = git(lanes, "rev-parse", "HEAD")
    opt = tmp_path / "opt"
    release = opt / "ea-system.releases" / "v0.1.4"
    folder = release / ".packages.resident"
    (folder / "made_up_client").mkdir(parents=True)
    (folder / "made_up_client" / "__init__.py").write_text("VERSION = '1.2.3'\n")
    rp = _hook()
    doc = dict(rp.resident_interpreter(), schema=1, release="v0.1.4", commit=head,
               installed=[{"name": "made-up-client", "version": "1.2.3", "sha256": H}])
    (release / ".packages.resident.json").write_text(json.dumps(doc))
    os.symlink("v0.1.4", release.parent / "current")
    os.symlink("ea-system.releases/current", opt / "ea-system")
    _no_group_write(tmp_path / "home")
    _no_group_write(opt)
    os.chmod(release, 0o750)
    monkeypatch.setenv("EA_LIVE_DIR", str(opt / "ea-system"))
    monkeypatch.setattr(sys, "path", list(sys.path))

    def as_assistant(uid: int = ASSISTANT):
        monkeypatch.setattr(os, "geteuid", lambda: uid)
    return {"lanes": lanes, "release": release, "folder": folder, "record": release / ".packages.resident.json",
            "doc": doc, "head": head, "opt": opt, "rp": rp, "as_assistant": as_assistant, "tmp": tmp_path}


@pytest.fixture
def pkg(install, tmp_path, monkeypatch):
    """tests/test_update_packages.py's install: v0.1.1 installed, a made-up
    index, and an owner interpreter that holds the made-up client, so
    only the assistant's environment can lack it."""
    w1 = make_wheel(tmp_path / "wheels", "made-up-client", "1.2.3")
    wd = make_wheel(tmp_path / "wheels", "made-up-client", "1.2.5", requires=["made-up-dep>=0.4"])
    dep = make_wheel(tmp_path / "wheels", "made-up-dep", "0.4.0")
    url = make_index(tmp_path / "index", [w1, wd, dep])
    _set_update(install, package_index=url)
    _versions(monkeypatch, {"made-up-client": "1.3.0", "made-up-dep": "0.4.0"})
    os.chmod(install["opt"], 0o755)
    return dict(install, w1=w1, wd=wd, dep=dep, url=url)


def _resident_status(pkg) -> dict:
    return us.load_status(pkg["paths"].private).get("resident_packages") or {}
