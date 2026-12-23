"""A release's packages for the assistant account's own Python environment
(preprocessor/resident_packages.py, preprocessor/release_packages.py
resident_dir, scripts/update.py resident_step; docs/updates.md "The
assistant's copy").

Everything runs in temp directories, as tests/test_update_packages.py
does: made-up wheels, a made-up index on disk (file://), a fake signed
origin, the release layout, and an assistant's copy with a venv that is
either made here by hand (folder names only) or a real one with no pip.
One account runs a test, so "the assistant's process" is a process whose
os.geteuid answers another uid than the one that holds the files."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_cli  # noqa: E402
import resident_packages as rpk  # noqa: E402
import update  # noqa: E402
import update_status as us  # noqa: E402
from test_update import (FakeHost, _not_in_a_container, _versions, commit, env, fast_gate,  # noqa: E402,F401
                         git, install, sign_tag)
from test_update_packages import (H, _apply, _release, _set_update, _spy_runs, entry, make_index,  # noqa: E402
                                  make_wheel, needs_pip, sha)

HOOK = REPO / "preprocessor" / "release_packages.py"
ME = os.geteuid()
ASSISTANT = ME + 4242
TAG = f"python{sys.version_info[0]}.{sys.version_info[1]}"

pytestmark = pytest.mark.skipif(ME == 0, reason="root holds every file: there is no other account to be")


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


# ── the hook, in the assistant's process ────────────────────────────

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


def test_the_assistant_s_process_takes_the_installed_release_s_folder_for_it(world):
    rp = world["rp"]
    world["as_assistant"]()
    assert rp.resident_dir(str(world["lanes"])) == (str(world["folder"]), "")
    path = ["/x/scripts", "/usr/lib/python3.12", "/home/a/venv/lib/python3.12/site-packages"]
    sys.path[:] = path
    assert rp.activate(str(world["lanes"])) == str(world["folder"]) == rp.ACTIVE
    assert sys.path == path[:2] + [str(world["folder"])] + path[2:], "before its own site-packages"
    info = rp.explain(str(world["lanes"]))
    assert info["kind"] == "resident" and info["folder"] == str(world["folder"]) and info["why"] == ""


def test_the_owner_and_root_never_look_at_the_assistant_s_folder(world):
    """A process that holds its own tree (the owner, a checkout) and root
    take only their own release's `.packages`: nothing here changes what
    they import, whatever the folder for the assistant holds."""
    rp = world["rp"]
    before = list(sys.path)
    assert rp.resident_dir(str(world["lanes"])) == ("", "own-tree")
    assert rp.activate(str(world["lanes"])) == "" and sys.path == before
    # the release's own processes: its tree holds the assistant's folder and they pass it by
    assert rp.activate(str(world["release"])) == "" and sys.path == before
    world["as_assistant"](0)
    assert rp.resident_dir(str(world["lanes"])) == ("", "own-tree")
    assert rp.activate(str(world["lanes"])) == "" and sys.path == before


@pytest.mark.parametrize("spoil,why", [
    ("another commit", "commit"), ("no commit in the record", "commit"),
    ("another python", "python"), ("another platform", "platform"), ("another machine", "machine"),
    ("another environment", "prefix"),
    ("no record", "record"), ("record is a link", "record"), ("record is not json", "record"),
    ("record others can write", "record"),
    ("folder is a link", "not-owners"), ("folder others can write", "not-owners"),
    ("release others can write", "not-owners"), ("a folder above others can write", "not-owners"),
    ("the copy others can write", "tree"),
    ("no folder", "none"), ("no release", "no-release"),
])
def test_anything_amiss_takes_nothing_and_says_why(world, spoil, why):
    rp, doc, record, folder, release = (world[k] for k in ("rp", "doc", "record", "folder", "release"))
    change = {"another commit": {"commit": "0" * 40}, "no commit in the record": {"commit": ""},
              "another python": {"python": "cpython-29"}, "another platform": {"platform": "made-up-os"},
              "another machine": {"machine": "made-up-cpu"},
              "another environment": {"prefix": "/made-up/venv"}}.get(spoil)
    if change:
        record.write_text(json.dumps(dict(doc, **change)))
    elif spoil == "no record":
        record.unlink()
    elif spoil == "record is a link":
        real = world["tmp"] / "elsewhere.json"
        os.replace(record, real)
        record.symlink_to(real)
    elif spoil == "record is not json":
        record.write_text("{not json")
    elif spoil == "record others can write":
        os.chmod(record, 0o666)
    elif spoil == "folder is a link":
        os.replace(folder, world["tmp"] / "pk")
        folder.symlink_to(world["tmp"] / "pk")
    elif spoil == "folder others can write":
        os.chmod(folder, 0o775)
    elif spoil == "release others can write":
        os.chmod(release, 0o770)
    elif spoil == "a folder above others can write":
        os.chmod(world["opt"], 0o777)
    elif spoil == "the copy others can write":
        os.chmod(world["lanes"], 0o775)
    elif spoil == "no folder":
        os.replace(folder, world["tmp"] / "gone")
    elif spoil == "no release":
        (world["opt"] / "ea-system").unlink()
    world["as_assistant"]()
    before = list(sys.path)
    assert rp.resident_dir(str(world["lanes"])) == ("", why)
    assert rp.activate(str(world["lanes"])) == "" and sys.path == before and rp.ACTIVE == ""
    info = rp.explain(str(world["lanes"]))
    assert info["folder"] == "" and info["why"] == why and info["detail"] == rp.WHY[why]


def test_a_sticky_folder_above_the_release_passes(world):
    """/tmp is everyone's to write and sticky: a name in it moves only by
    its holder's hand, and each name on the way is the owner's."""
    os.chmod(world["opt"], 0o1777)
    world["as_assistant"]()
    assert world["rp"].resident_dir(str(world["lanes"])) == (str(world["folder"]), "")


@pytest.mark.parametrize("whose", ["folder", "record", "release", "git", "head"])
def test_nothing_the_assistant_s_account_holds_is_taken(world, monkeypatch, whose):
    """The folder, its record, the release and the copy's `.git` must
    belong to the account that holds the copy, or to root: one that the
    assistant's own account holds (os.lstat and os.fstat patched for that
    one name) is one it could have written."""
    rp = world["rp"]
    world["as_assistant"]()
    assert rp.resident_dir(str(world["lanes"]))[0], "whole, it is taken"
    target = {"folder": world["folder"], "record": world["record"], "release": world["release"],
              "git": world["lanes"] / ".git", "head": world["lanes"] / ".git" / "HEAD"}[whose]
    real_lstat, real_fstat = os.lstat, os.fstat
    same = real_lstat(target)

    def as_theirs(st):
        fields = list(st)
        fields[4] = ASSISTANT                      # st_uid
        return os.stat_result(fields)

    def lstat(p, *a, **kw):
        st = real_lstat(p, *a, **kw)
        return as_theirs(st) if (st.st_ino, st.st_dev) == (same.st_ino, same.st_dev) else st

    def fstat(fd):
        st = real_fstat(fd)
        return as_theirs(st) if (st.st_ino, st.st_dev) == (same.st_ino, same.st_dev) else st
    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "fstat", fstat)
    folder, why = rp.resident_dir(str(world["lanes"]))
    assert folder == "" and why == {"folder": "not-owners", "record": "record", "release": "not-owners",
                                    "git": "commit", "head": "commit"}[whose]


def test_the_commit_reads_from_a_branch_a_packed_ref_and_a_detached_head(world):
    rp, lanes, head = world["rp"], world["lanes"], world["head"]
    assert rp.head_commit(str(lanes)) == head
    git(lanes, "pack-refs", "--all")
    _no_group_write(lanes)
    assert not list((lanes / ".git" / "refs" / "heads").iterdir()) and rp.head_commit(str(lanes)) == head
    git(lanes, "checkout", "-q", "--detach")
    _no_group_write(lanes)
    assert rp.head_commit(str(lanes)) == head
    for text in ("ref: refs/heads/../../HEAD\n", "ref: /etc/hostname\n", "not a ref\n", ""):
        (lanes / ".git" / "HEAD").write_text(text)
        assert rp.head_commit(str(lanes)) == ""
    assert rp.head_commit(str(world["tmp"] / "nowhere")) == ""


# ── the owner reads the assistant's environment as data ─────────────

def test_the_environment_reads_as_names_versions_and_what_each_provides(tmp_path):
    venv = fake_venv(tmp_path, {"made-up-client": "1.0", "made-up-dep": "0.4.0"},
                     records={"made-up-dep": "made_up_dep.py,,\nmade_up_ns/part/__init__.py,,\n"
                                             "../../bin/made-up,,\nmade_up_dep-0.4.0.dist-info/RECORD,,\n"})
    site = venv / "lib" / TAG / "site-packages"
    (site / "made_up_loose").mkdir()
    (site / "made_up_twice-2.0.dist-info").mkdir()
    (site / "made_up_twice-1.5.dist-info").mkdir()
    got = rpk.read_venv(venv)
    assert got.prefix == os.path.realpath(venv) and got.python == sys.implementation.cache_tag
    assert got.versions == {"made-up-client": "1.0", "made-up-dep": "0.4.0", "made-up-twice": "1.5"}
    assert got.version("Made_Up.Client") == "1.0"
    with pytest.raises(importlib.metadata.PackageNotFoundError):
        got.version("made-up-other")
    assert got.owners["made_up_client"] == ["made-up-client"]
    assert got.owners["made_up_dep"] == ["made-up-dep"] and got.owners["made_up_ns"] == ["made-up-dep"]
    assert got.owners["made_up_loose"] == ["an-unrecorded-package"], "a package no RECORD names still counts"
    assert rpk.interpreter(got) == {"python": got.python, "platform": sys.platform,
                                    "machine": os.uname().machine, "prefix": got.prefix}


@pytest.mark.parametrize("spoil", ["no venv", "no python", "two libs", "site is a link", "lib is a link"])
def test_an_environment_that_is_not_one_reads_as_none(tmp_path, spoil):
    venv = fake_venv(tmp_path, {"made-up-client": "1.0"})
    if spoil == "no venv":
        venv = tmp_path / "nowhere"
    elif spoil == "no python":
        (venv / "bin" / "python3").unlink()
    elif spoil == "two libs":
        (venv / "lib" / "python3.9").mkdir()
    elif spoil == "site is a link":
        site = venv / "lib" / TAG / "site-packages"
        os.replace(site, tmp_path / "elsewhere")
        site.symlink_to(tmp_path / "elsewhere")
    elif spoil == "lib is a link":
        os.replace(venv / "lib", tmp_path / "lib-elsewhere")
        (venv / "lib").symlink_to(tmp_path / "lib-elsewhere")
    assert rpk.read_venv(venv) is None


def test_a_link_in_the_environment_is_never_read_through(tmp_path):
    """The environment is the assistant account's to write. A RECORD or a
    dist-info folder that is a link to another file is not opened, so the
    owner's process reads nothing through it."""
    venv = fake_venv(tmp_path, {"made-up-client": "1.0"})
    site = venv / "lib" / TAG / "site-packages"
    private = tmp_path / "private.txt"
    private.write_text("made_up_secret/__init__.py,,\n")
    record = site / "made_up_client-1.0.dist-info" / "RECORD"
    record.unlink()
    record.symlink_to(private)
    elsewhere = tmp_path / "elsewhere.dist-info"
    elsewhere.mkdir()
    (elsewhere / "RECORD").write_text("made_up_other_secret/__init__.py,,\n")
    (site / "made_up_linked-1.0.dist-info").symlink_to(elsewhere)
    got = rpk.read_venv(venv)
    assert "made_up_secret" not in got.owners and "made_up_other_secret" not in got.owners
    assert got.versions == {"made-up-client": "1.0", "made-up-linked": "1.0"}, "the names are a listing"


# ── the updater fills the folder ────────────────────────────────────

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


def _ship_hook(pkg, tag: str) -> None:
    for rel in ("preprocessor/release_packages.py", "preprocessor/resident_packages.py"):
        commit(pkg["origin"], rel, (REPO / rel).read_text(), f"add {rel}")
    sign_tag(pkg["origin"], tag, pkg["key"])


def _resident_status(pkg) -> dict:
    return us.load_status(pkg["paths"].private).get("resident_packages") or {}


CHILD = r"""
import importlib.util, json, os, sys
real = os.geteuid
os.geteuid = lambda: real() + 4242      # the files' holder is another account
spec = importlib.util.spec_from_file_location("release_packages", sys.argv[1])
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
out = {"active": rp.ACTIVE, "explain": rp.explain()}
try:
    import made_up_client
    out.update(file=made_up_client.__file__, version=made_up_client.VERSION)
except ImportError as e:
    out["error"] = str(e)
print(json.dumps(out))
"""


def _real_venv(lanes: Path) -> Path:
    venv = lanes / ".venv"
    r = subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], capture_output=True, text=True)
    if r.returncode != 0 or not (venv / "bin" / "python3").exists():
        pytest.skip(f"this Python makes no venv: {r.stderr.strip()[-200:]}")
    if not (venv / "lib" / TAG / "site-packages").is_dir():
        pytest.skip("this venv has another layout")
    return venv


def _as_assistant(pkg, venv: Path) -> dict:
    r = subprocess.run([str(venv / "bin" / "python3"), "-B", "-c", CHILD,
                        str(pkg["lanes"] / "preprocessor" / "release_packages.py")],
                       capture_output=True, text=True, cwd=str(pkg["tmp"]))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@needs_pip
def test_an_update_fills_the_assistant_s_folder_and_its_own_python_takes_it(pkg, capsys):
    """The whole way on a real environment: the assistant's venv (made
    here, with no package) lacks what the release needs; the update
    installs it from the pinned list into the release's second folder; a
    process of that venv, from the assistant's copy, imports it from
    there; the owner's side installed nothing and takes nothing."""
    venv = _real_venv(pkg["lanes"])
    pinned = entry("made-up-client", "1.2.5", sha(pkg["wd"])) + entry("made-up-dep", "0.4.0", sha(pkg["dep"]))
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", pinned)
    _ship_hook(pkg, "v0.1.4")
    assert _apply(pkg) == 0
    out = capsys.readouterr().out
    assert "the assistant's packages: installed made-up-client==1.2.5, made-up-dep==0.4.0" in out
    releases = pkg["opt"] / "ea-system.releases"
    release = releases / "v0.1.4"
    assert os.readlink(releases / "current") == "v0.1.4"
    assert not (release / ".packages").exists(), "the owner's interpreter lacked nothing"
    folder = release / ".packages.resident"
    assert (folder / "made_up_client" / "__init__.py").exists() and (folder / "made_up_dep").is_dir()
    for p in [folder, *folder.rglob("*")]:
        mode = p.stat().st_mode
        assert not mode & 0o022 and mode & 0o004, f"{p}: the owner's to write, everyone's to read"
    doc = json.loads((release / ".packages.resident.json").read_text())
    head = git(pkg["lanes"], "rev-parse", "HEAD")
    assert doc["commit"] == head == git(pkg["origin"], "rev-parse", "v0.1.4^{commit}")
    assert doc["prefix"] == os.path.realpath(venv) and doc["python"] == sys.implementation.cache_tag
    assert doc["release"] == "v0.1.4" and [r["name"] for r in doc["installed"]] == ["made-up-client", "made-up-dep"]
    st = _resident_status(pkg)
    assert st["version"] == "v0.1.4" and st["why"] == "" and len(st["installed"]) == 2
    assert not list(pkg["paths"].dir.glob(".pinned-*")), "pip's files are removed"
    # the assistant's own Python, from the assistant's copy
    got = _as_assistant(pkg, venv)
    assert got["active"] == str(folder) and got["explain"]["kind"] == "resident"
    assert got["version"] == "1.2.5" and got["file"].startswith(str(folder))
    # the owner's process on the same copy, and on the release, takes nothing
    for tree in (pkg["lanes"], pkg["live"]):
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "import release_packages as rp; print(repr(rp.ACTIVE))",
                            str(tree / "preprocessor")], capture_output=True, text=True, cwd=str(pkg["tmp"]))
        assert r.stdout.strip() == "''", r.stderr
    # the lanes lead with the venv: the release's folder holds what it lacks
    assert claude_cli.resident_venv_missing(venv, pkg["live"] / "requirements.txt") == []
    assert rpk.supplied(pkg["live"], venv) == {"made-up-client": "1.2.5", "made-up-dep": "0.4.0"}


@needs_pip
def test_a_failed_gate_takes_the_assistant_s_packages_back_with_the_code(pkg, monkeypatch):
    venv = _real_venv(pkg["lanes"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    _ship_hook(pkg, "v0.1.4")
    assert _apply(pkg, FakeHost(healthy=lambda n: n != 1)) == 1
    releases = pkg["opt"] / "ea-system.releases"
    assert os.readlink(releases / "current") == "v0.1.1"
    assert git(pkg["lanes"], "rev-parse", "HEAD") == pkg["first"]
    # the copy is back at the old release, and the installed release holds
    # no folder for the assistant: its process takes nothing
    assert not (releases / "v0.1.1" / ".packages.resident").exists()
    assert "resident_packages" not in us.load_status(pkg["paths"].private)
    rp = _hook()
    monkeypatch.setattr(os, "geteuid", lambda: ASSISTANT)
    assert rp.resident_dir(str(pkg["lanes"]), str(pkg["live"])) == ("", "none")
    assert venv.exists()


@needs_pip
def test_an_environment_that_holds_the_package_gets_no_folder(pkg, monkeypatch, capsys):
    fake_venv(pkg["lanes"], {"made-up-client": "1.3.0"})
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    assert calls == [] and "the assistant's packages" not in capsys.readouterr().out
    assert not (pkg["live"] / ".packages.resident").exists() and _resident_status(pkg) == {}


@needs_pip
def test_a_package_below_its_floor_comes_from_the_list_and_goes_first(pkg, capsys):
    """The assistant's environment holds the client below the release's
    floor: the newer one installs into the folder (its own top-level name
    is its own to replace), and the lanes' check counts it."""
    venv = fake_venv(pkg["lanes"], {"made-up-client": "1.0"})
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    assert "the assistant's packages: installed made-up-client==1.2.3" in capsys.readouterr().out
    assert (pkg["live"] / ".packages.resident" / "made_up_client" / "__init__.py").exists()
    assert rpk.supplied(pkg["live"], venv) == {"made-up-client": "1.2.3"}
    assert rpk.supplied(pkg["live"], pkg["tmp"] / "another-venv") == {}


@needs_pip
def test_a_package_that_would_hide_one_of_the_environment_installs_nothing_and_holds_nothing(pkg, capsys):
    """The environment holds a `made_up_client` package that no distribution
    there records: the folder goes before it on the path, so the wheel is
    refused for the assistant; the release installs all the same."""
    venv = fake_venv(pkg["lanes"])
    (venv / "lib" / TAG / "site-packages" / "made_up_client").mkdir()
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    out = capsys.readouterr().out
    assert "the assistant's packages: the pinned install failed [hidden]" in out
    assert os.readlink(pkg["opt"] / "ea-system.releases" / "current") == "v0.1.3"
    live = pkg["live"]
    assert not (live / ".packages.resident").exists() and not (live / ".packages.resident.json").exists()
    st = us.load_status(pkg["paths"].private)
    assert "held_back" not in st and st["resident_packages"]["why"].startswith("the pinned install failed [hidden]")
    assert st["resident_packages"]["lacks"] == ["made-up-client>=1.2 (not installed)"]
    assert claude_cli.resident_venv_missing(venv, live / "requirements.txt") == ["made-up-client"]


@needs_pip
def test_a_wrong_hash_for_the_assistant_leaves_no_folder_and_the_release_installs(pkg, capsys):
    fake_venv(pkg["lanes"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", H))
    assert _apply(pkg) == 0
    assert "the assistant's packages: the pinned install failed [" in capsys.readouterr().out
    live = pkg["live"]
    assert us.installed(live)["version"] == "v0.1.3"
    assert not (live / ".packages.resident").exists() and not (live / ".packages.resident.json").exists()
    assert "the pinned install failed" in _resident_status(pkg)["why"]
    assert not list(pkg["paths"].dir.glob(".pinned-*"))


@pytest.mark.parametrize("case", ["empty list", "no list", "not covered", "installs off", "another python",
                                  "list refused"])
def test_what_the_list_does_not_offer_runs_no_pip_and_never_holds_the_release(pkg, monkeypatch, capsys, case):
    """The list ships empty: an environment that lacks a package then gets
    no folder and no line in the log, and the release installs as it did
    before. Each other reason is said once and kept for the doctor."""
    fake_venv(pkg["lanes"], lib="python3.9" if case == "another python" else TAG)
    pinned = {"empty list": "# nothing yet\n", "no list": None,
              "not covered": entry("made-up-other", "1.0", H),
              "list refused": "made-up-client>=1.0\n"}.get(case, entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    if case == "installs off":
        _set_update(pkg, packages="off")
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", pinned)
    assert _apply(pkg) == 0 and calls == []
    out = capsys.readouterr().out
    assert us.installed(pkg["live"])["version"] == "v0.1.3"
    assert not (pkg["live"] / ".packages.resident").exists()
    st = us.load_status(pkg["paths"].private)
    assert "held_back" not in st
    why = st["resident_packages"]["why"]
    if case in ("empty list", "no list"):
        assert "the assistant's packages" not in out, "quiet when the list offers nothing"
    else:
        assert "the assistant's packages: its environment lacks made-up-client>=1.2 (not installed)" in out
    assert {"empty list": "names no package", "no list": "has no requirements-pinned.txt",
            "not covered": "does not cover made-up-client", "installs off": "package installs are off",
            "another python": "cpython-39", "list refused": "is refused"}[case] in why


def test_no_copy_and_no_environment_do_nothing(pkg, monkeypatch):
    commit_ = _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    update.fetch_tags(pkg["paths"].cache, pkg["paths"].repo_url)
    assert update.resident_plan(pkg["paths"], commit_) is None, "no venv in the copy"
    paths = update.Paths(live=pkg["live"], private=pkg["priv"], ea=pkg["ea"], lanes=False,
                         repo_url=str(pkg["origin"]))
    assert update.resident_plan(paths, commit_) is None, "no copy"


def test_as_root_nothing_installs_for_the_assistant(pkg, monkeypatch):
    fake_venv(pkg["lanes"])
    commit_ = _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    update.fetch_tags(pkg["paths"].cache, pkg["paths"].repo_url)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    plan = update.resident_plan(pkg["paths"], commit_)
    assert plan["todo"] is None and "never as root" in plan["why"]


@needs_pip
def test_a_dry_run_fills_the_scratch_copy_only(pkg, capsys):
    fake_venv(pkg["lanes"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg, dry_run=True) == 0
    assert "the assistant's packages: installed made-up-client==1.2.3" in capsys.readouterr().out
    releases = pkg["opt"] / "ea-system.releases"
    assert os.readlink(releases / "current") == "v0.1.1" and not list(releases.glob("*/.packages.resident"))


# ── the doctor ──────────────────────────────────────────────────────

def _doctor(monkeypatch, pkg, home: Path):
    spec = importlib.util.spec_from_file_location("ea_doctor_resident", REPO / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_resident_home", lambda: home)
    monkeypatch.setattr(mod, "REPO", Path(os.path.realpath(pkg["live"])))
    monkeypatch.setattr(mod, "_private_dir", lambda: pkg["priv"])

    monkeypatch.setenv("EA_LIVE_DIR", str(pkg["live"]))

    def rows():
        mod.RESULTS.clear()
        mod.check_resident_packages(pkg["paths"].ea)
        mod.check_packages_here()
        return list(mod.RESULTS)
    return rows


@pytest.fixture
def home(pkg):
    """The assistant's home as the doctor finds it: `<home>/ea-system` is
    the copy."""
    home = pkg["tmp"] / "bot-home"
    home.mkdir()
    (home / "ea-system").symlink_to(pkg["lanes"])
    return home


@needs_pip
def test_the_doctor_names_what_came_from_the_list_and_a_copy_at_another_commit(pkg, home, monkeypatch):
    venv = fake_venv(pkg["lanes"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    rows = _doctor(monkeypatch, pkg, home)
    [r] = rows()
    assert r["name"] == "ea-bot: packages" and r["status"] == "PASS"
    assert "from the release's pinned list: made-up-client 1.2.3" in r["detail"]
    # the copy moves to another commit: its processes take nothing until the two match
    git(pkg["lanes"], "reset", "-q", "--hard", pkg["first"])
    _no_group_write(pkg["lanes"] / ".git")
    [r] = rows()
    assert r["status"] == "WARN" and "its copy of the code is not at the installed release" in r["detail"]
    assert f"sudo -u ea-bot {home / 'ea-system' / '.venv' / 'bin' / 'python3'} " \
           f"{home / 'ea-system' / 'preprocessor' / 'release_packages.py'}" in r["fix"]
    assert venv.exists()


def test_the_doctor_says_which_packages_the_environment_lacks_and_why_the_update_left_them(
        pkg, home, monkeypatch):
    venv = fake_venv(pkg["lanes"], {"made-up-old": "1.0"})
    _release(pkg, "v0.1.3", "made-up-client>=1.2\nmade-up-old>=2.0\n", entry("made-up-other", "1.0", H))
    _versions(monkeypatch, {"made-up-client": "1.3.0", "made-up-old": "2.0"})
    assert _apply(pkg) == 0
    import pwd
    real = pwd.getpwnam       # the assistant's account holds its environment
    monkeypatch.setattr(pwd, "getpwnam",
                        lambda n: type("P", (), {"pw_uid": os.geteuid()})() if n == "ea-bot" else real(n))
    [r] = _doctor(monkeypatch, pkg, home)()
    assert r["name"] == "ea-bot: packages" and r["status"] == "WARN"
    assert "its Python environment lacks made-up-client>=1.2, made-up-old>=2.0 (installed 1.0)" in r["detail"]
    assert "its lanes run on the system python3 until then" in r["detail"]
    assert "the update to v0.1.3 did not install them: its requirements-pinned.txt does not cover " \
           "made-up-client (not in the pinned list), made-up-old (not in the pinned list)" in r["detail"]
    # the list is the copy beside the environment, never the release's own file
    assert r["fix"].split(";")[0] == (f"run: sudo -u ea-bot {home / 'ea-system' / '.venv'}/bin/python3 "
                                      f"-m pip install -r {home / 'ea-system' / 'requirements.txt'}")
    assert str(Path(os.path.realpath(pkg["live"])) / "requirements.txt") not in r["fix"]
    assert venv.exists()


def test_the_doctor_on_the_assistant_s_own_python_says_what_it_takes(world, monkeypatch):
    """Run as the assistant's account from its copy, the doctor's process
    is the one that takes the folder: one row says so, or why not. The
    owner's run has no such row."""
    spec = importlib.util.spec_from_file_location("ea_doctor_here", REPO / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rp = world["rp"]
    monkeypatch.setattr(mod, "release_packages", rp)
    monkeypatch.setattr(rp, "TREE", str(world["lanes"]))
    monkeypatch.setattr(rp.explain, "__defaults__", (str(world["lanes"]), None))
    mod.RESULTS.clear()
    mod.check_packages_here()
    assert mod.RESULTS == [], "the owner: no row"
    world["as_assistant"]()
    mod.check_packages_here()
    [r] = mod.RESULTS
    assert r["status"] == "PASS" and str(world["folder"]) in r["detail"]
    world["record"].write_text(json.dumps(dict(world["doc"], python="cpython-29")))
    mod.RESULTS.clear()
    mod.check_packages_here()
    [r] = mod.RESULTS
    assert r["status"] == "WARN" and "the folder is for another Python version" in r["detail"]


# ── the lanes follow the hook's rule; bounds on what is read ────────

@needs_pip
def test_the_lanes_count_the_release_s_package_only_while_the_copy_is_at_its_commit(pkg):
    """The hook takes the folder only when the assistant's copy is at the
    record's commit. The lanes' PATH check follows the same rule, so a
    copy the update could not move never leads the PATH with a venv that
    lacks the package."""
    venv = fake_venv(pkg["lanes"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    req = pkg["live"] / "requirements.txt"
    assert rpk.taken(pkg["live"], venv) == {"made-up-client": "1.2.3"}
    assert claude_cli.resident_venv_missing(venv, req) == []
    assert claude_cli.resident_path_dirs(venv, "/h/.local/bin", req) == [str(venv / "bin"), "/h/.local/bin"]
    git(pkg["lanes"], "reset", "-q", "--hard", pkg["first"])
    _no_group_write(pkg["lanes"] / ".git")
    assert rpk.supplied(pkg["live"], venv) == {"made-up-client": "1.2.3"}, "the record still names the venv"
    assert rpk.taken(pkg["live"], venv) == {}
    assert claude_cli.resident_venv_missing(venv, req) == ["made-up-client"]
    assert claude_cli.resident_path_dirs(venv, "/h/.local/bin", req) == []
    # a copy with no .git at all: the hook takes nothing there either
    os.rename(pkg["lanes"] / ".git", pkg["lanes"] / ".git-away")
    assert claude_cli.resident_venv_missing(venv, req) == ["made-up-client"]


@needs_pip
def test_a_fill_that_another_try_could_pass_is_kept_as_not_final(pkg):
    fake_venv(pkg["lanes"])
    _set_update(pkg, package_index=(pkg["tmp"] / "index-that-is-away").as_uri())
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    assert us.installed(pkg["live"])["version"] == "v0.1.3"
    st = _resident_status(pkg)
    assert "the pinned install failed" in st["why"] and st["final"] is False
    assert not (pkg["live"] / ".packages.resident").exists()


def test_a_version_too_long_to_be_one_is_passed_by_and_never_reported(tmp_path):
    """A dist-info folder name is the assistant account's to write. Its
    version reaches the owner's doctor row and status file, so a word
    longer than a version is no version."""
    venv = fake_venv(tmp_path, {"made-up-client": "1.0"})
    site = venv / "lib" / TAG / "site-packages"
    (site / ("made_up_long-1." + "a" * 200 + ".dist-info")).mkdir()
    (site / ("made_up_edge-1." + "0" * (rpk.MAX_VERSION - 2) + ".dist-info")).mkdir()
    got = rpk.read_venv(venv)
    assert "made-up-long" not in got.versions
    assert len(got.versions["made-up-edge"]) == rpk.MAX_VERSION == 40
    assert all(len(v) <= rpk.MAX_VERSION for v in got.versions.values())


def test_the_status_entry_keeps_no_long_word_from_the_environment(pkg):
    fake_venv(pkg["lanes"], {"made-up-client": "1.0!" + "x" * (rpk.MAX_VERSION - 4)})
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-other", "1.0", H))
    assert _apply(pkg) == 0
    [word] = _resident_status(pkg)["lacks"]
    assert word.startswith("made-up-client>=1.2 (installed 1.0 x") and "!" not in word and len(word) < 80


def test_record_files_that_name_too_many_things_read_as_no_environment(tmp_path, monkeypatch):
    """The RECORD files are the assistant account's to write. The owner's
    process keeps a bounded count of names from them, and past the count
    the environment reads as none: nothing is installed for it."""
    lines = "".join(f"made_up_{i}/__init__.py,,\n" for i in range(30))
    venv = fake_venv(tmp_path, {"made-up-a": "1.0", "made-up-b": "1.0"},
                     records={"made-up-a": lines, "made-up-b": lines.replace("made_up_", "made_up_b")})
    assert len(rpk.read_venv(venv).owners) == 60
    monkeypatch.setattr(rpk, "MAX_TOPS", 40)
    assert rpk.read_venv(venv) is None
    monkeypatch.setattr(rpk, "MAX_TOPS", 60)
    assert rpk.read_venv(venv) is not None
    monkeypatch.undo()
    assert rpk.MAX_TOPS <= 50_000 and rpk.MAX_RECORDS_TOTAL <= 16_000_000
    # a RECORD past the size bound is passed by, and what it names is not kept
    monkeypatch.setattr(rpk, "MAX_RECORD", 100)
    got = rpk.read_venv(venv)
    assert got.versions == {"made-up-a": "1.0", "made-up-b": "1.0"} and "made_up_1" not in got.owners


def test_the_doctor_says_when_another_account_holds_the_environment(pkg, home, monkeypatch):
    """pip run as the assistant's account cannot write into a venv folder
    another account holds: the row says who holds it. Here the release's
    pinned list does not cover the package, so the updater promises no
    other try and its run is not the fix: the row names no command."""
    import pwd
    fake_venv(pkg["lanes"], {"made-up-old": "1.0"})
    _release(pkg, "v0.1.3", "made-up-old>=2.0\n", entry("made-up-other", "1.0", H))
    _versions(monkeypatch, {"made-up-old": "2.0"})
    assert _apply(pkg) == 0
    rows = _doctor(monkeypatch, pkg, home)
    real = pwd.getpwnam

    def account(uid):
        return lambda n: type("P", (), {"pw_uid": uid})() if n == "ea-bot" else real(n)
    monkeypatch.setattr(pwd, "getpwnam", account(ME))
    [r] = rows()
    assert r["status"] == "WARN" and "holds that environment's folder" not in r["detail"]
    assert r["fix"].startswith("run: sudo -u ea-bot ")
    monkeypatch.setattr(pwd, "getpwnam", account(ASSISTANT))
    [r] = rows()
    assert r["status"] == "WARN" and "made-up-old>=2.0 (installed 1.0)" in r["detail"]
    assert f"the account {pwd.getpwuid(ME).pw_name} holds that environment's folder, not ea-bot" in r["detail"]
    st = _resident_status(pkg)
    assert "not in the pinned list" in st["why"] and "final" not in st
    assert "not in the pinned list" in r["detail"]
    fix = r["fix"].split("; what its own Python takes")[0]
    assert fix.startswith("no command: ") and "update.py" not in fix and "run:" not in fix
    assert str(home) not in fix and "sudo" not in fix


@needs_pip
def test_the_doctor_names_the_updaters_run_for_a_fill_it_tries_again(pkg, home, monkeypatch, capsys):
    """Another account holds the environment and the first fill failed in
    a way another try can pass. Before the try is due the fix says after
    when; once due it is the updater's run, and that run fills the folder
    so the row passes."""
    import pwd
    import shlex
    _failed_first_fill(pkg)
    rows = _doctor(monkeypatch, pkg, home)
    real = pwd.getpwnam
    monkeypatch.setattr(pwd, "getpwnam",
                        lambda n: type("P", (), {"pw_uid": ASSISTANT})() if n == "ea-bot" else real(n))
    cmd = ["python3", str(pkg["live"] / "scripts" / "update.py"), "run"]
    [r] = rows()
    fix = r["fix"].split("; what its own Python takes")[0]
    after = _resident_status(pkg)["retry_after"]
    assert r["status"] == "WARN" and "the updater fills the release's own folder" in r["detail"]
    assert f"by hand, after {after}, run: " in fix and shlex.split(fix.split("run: ")[1]) == cmd
    _make_due(pkg)
    [r] = rows()
    fix = r["fix"].split("; what its own Python takes")[0]
    assert shlex.split(fix.removeprefix("run: ")) == cmd and str(home) not in fix
    # the run the row names makes the try
    _set_update(pkg, package_index=pkg["url"])
    assert _apply(pkg) == 0
    assert "trying again for v0.1.3" in capsys.readouterr().out
    assert [x["status"] for x in rows() if x["name"] == "ea-bot: packages"] == ["PASS"]


# ── another try, once the release is installed ───────────────────────

def _make_due(pkg, **entry_kw) -> None:
    """The status entry as a later run finds it, its next try now (or
    with the keys of `entry_kw` set)."""
    st = us.load_status(pkg["paths"].private)
    st["resident_packages"].update(dict(retry_at=0, **entry_kw))
    update.save_status(pkg["paths"], st)


def _failed_first_fill(pkg):
    fake_venv(pkg["lanes"])
    _set_update(pkg, package_index=(pkg["tmp"] / "index-that-is-away").as_uri())
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    st = _resident_status(pkg)
    assert st["final"] is False and st["attempts"] == 1 and st["retry_at"] > 0 and st["retry_after"]
    assert not (pkg["live"] / ".packages.resident").exists()


@needs_pip
def test_a_later_run_fills_the_installed_release_when_the_index_is_back(pkg, capsys, monkeypatch):
    _failed_first_fill(pkg)
    _set_update(pkg, package_index=pkg["url"])
    _make_due(pkg)
    assert _apply(pkg) == 0
    out = capsys.readouterr().out
    assert "trying again for v0.1.3" in out and "installed made-up-client==1.2.3" in out
    release = pkg["live"]
    assert (release / ".packages.resident" / "made_up_client" / "__init__.py").exists()
    doc = json.loads((release / ".packages.resident.json").read_text())
    assert doc["release"] == "v0.1.3" and doc["commit"] == git(pkg["origin"], "rev-parse", "v0.1.3^{commit}")
    st = _resident_status(pkg)
    assert st["why"] == "" and len(st["installed"]) == 1
    assert not {"final", "retry_at", "retry_after"} & set(st)
    assert not list((pkg["opt"] / "ea-system.releases").glob(".staging-resident-*"))
    assert not list(pkg["paths"].dir.glob(".pinned-*"))
    for p in [release / ".packages.resident", *(release / ".packages.resident").rglob("*")]:
        assert not p.stat().st_mode & 0o022 and p.stat().st_mode & 0o004
    monkeypatch.setattr(os, "geteuid", lambda: ASSISTANT)
    monkeypatch.setattr(sys, "prefix", str(pkg["lanes"] / ".venv"))     # the assistant's own environment
    folder, why = _hook().resident_dir(str(pkg["lanes"]), str(release))
    assert why == "" and os.path.realpath(folder) == os.path.realpath(release / ".packages.resident")


@needs_pip
def test_a_run_before_the_next_try_runs_no_pip(pkg, monkeypatch):
    _failed_first_fill(pkg)
    _set_update(pkg, package_index=pkg["url"])
    calls = _spy_runs(monkeypatch)
    assert _apply(pkg) == 0
    assert calls == [] and not (pkg["live"] / ".packages.resident").exists()


@needs_pip
def test_a_final_failure_is_not_tried_again(pkg, monkeypatch):
    _failed_first_fill(pkg)
    _set_update(pkg, package_index=pkg["url"])
    _make_due(pkg, final=True)
    calls = _spy_runs(monkeypatch)
    assert _apply(pkg) == 0
    assert calls == [] and not (pkg["live"] / ".packages.resident").exists()


@needs_pip
def test_a_try_that_fails_again_backs_off_and_leaves_the_release_as_it_was(pkg, monkeypatch):
    _failed_first_fill(pkg)
    _make_due(pkg)                                       # the index is still away
    before = sorted(p.name for p in pkg["live"].iterdir())
    assert _apply(pkg) == 0
    st = _resident_status(pkg)
    assert st["attempts"] == 2 and st["final"] is False and st["retry_at"] > 0
    assert sorted(p.name for p in pkg["live"].iterdir()) == before
    assert not list((pkg["opt"] / "ea-system.releases").glob(".staging-resident-*"))


@needs_pip
def test_a_try_that_fails_midway_leaves_no_folder_and_no_record(pkg, monkeypatch):
    _failed_first_fill(pkg)
    _set_update(pkg, package_index=pkg["url"])
    _make_due(pkg)
    real = os.rename

    def rename(src, dst, *a, **kw):
        if str(dst).endswith(".packages.resident.json"):
            raise OSError("no space left")
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(os, "rename", rename)
    assert _apply(pkg) == 0
    live = pkg["live"]
    assert not (live / ".packages.resident").exists() and not (live / ".packages.resident.json").exists()
    st = _resident_status(pkg)
    assert "the pinned install failed" in st["why"] and st["attempts"] == 2


@needs_pip
def test_a_retry_for_a_release_that_is_no_longer_installed_does_nothing(pkg, monkeypatch):
    _failed_first_fill(pkg)
    _make_due(pkg, version="v0.0.9")
    calls = _spy_runs(monkeypatch)
    assert _apply(pkg) == 0 and calls == []


@needs_pip
def test_an_environment_that_lacks_nothing_now_drops_the_entry(pkg):
    _failed_first_fill(pkg)
    (pkg["lanes"] / ".venv" / "lib" / TAG / "site-packages" / "made_up_client-1.3.0.dist-info").mkdir()
    _make_due(pkg)
    assert _apply(pkg) == 0
    assert "resident_packages" not in us.load_status(pkg["paths"].private)


@needs_pip
def test_the_doctor_and_status_say_when_the_next_try_is(pkg, home, monkeypatch, capsys):
    _failed_first_fill(pkg)
    st = _resident_status(pkg)
    [r] = _doctor(monkeypatch, pkg, home)()
    assert f"the updater tries again after {st['retry_after']}" in r["detail"]
    capsys.readouterr()
    update._print_status(us.load_status(pkg["paths"].private), False)
    assert f"the next try is after {st['retry_after']}" in capsys.readouterr().out


@pytest.mark.parametrize("home", ["/opt/another-build/bin", ""])
def test_an_environment_not_shown_to_be_of_the_updaters_build_gets_no_folder(pkg, monkeypatch, capsys, home):
    fake_venv(pkg["lanes"], home=home)
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0 and calls == []
    assert us.installed(pkg["live"])["version"] == "v0.1.3"
    assert not (pkg["live"] / ".packages.resident").exists()
    st = _resident_status(pkg)
    assert "not shown to be made from the updater" in st["why"]
    assert ("names none" in st["why"]) == (home == "")
    assert "the pip command below installs them" in st["why"] and "final" not in st


def test_another_python_version_says_the_pip_command_installs_them(pkg):
    fake_venv(pkg["lanes"], lib="python3.9")
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", H))
    assert _apply(pkg) == 0
    assert "cpython-39" in _resident_status(pkg)["why"]
    assert "the pip command below installs them" in _resident_status(pkg)["why"]


def test_the_environment_reads_the_interpreter_its_config_names(tmp_path):
    venv = fake_venv(tmp_path, home="/usr/lib/made-up/bin")
    assert rpk.read_venv(venv).base == "/usr/lib/made-up/bin"
    (venv / "pyvenv.cfg").write_text("home = relative/bin\n")
    assert rpk.read_venv(venv).base == ""
    (venv / "pyvenv.cfg").write_text("home = /x\n" + "y" * 9000)
    assert rpk.read_venv(venv).base == ""
    (venv / "pyvenv.cfg").unlink()
    (venv / "pyvenv.cfg").symlink_to("/etc/hostname")
    assert rpk.read_venv(venv).base == ""


# ── the build check, with the interpreter reached through a link ────

def test_an_interpreter_reached_through_a_link_from_another_folder_is_the_same_build(tmp_path, monkeypatch):
    """Homebrew, Nix and alternatives-style installs reach the interpreter
    file through a link into another folder: a venv made from the link
    names the link's folder as `home`, which is not the folder of the file
    the link leads to. The config is written by hand, since a framework
    build (macOS) resolves the link itself and names the real folder."""
    real_exe = os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)
    linkbin = tmp_path / "linkbin"
    linkbin.mkdir()
    link = linkbin / "python3"
    link.symlink_to(real_exe)
    venv_dir = fake_venv(tmp_path, home=str(linkbin))
    venv = rpk.read_venv(venv_dir)
    assert venv is not None and os.path.realpath(venv.base) == os.path.realpath(linkbin)
    assert os.path.realpath(linkbin) != os.path.dirname(real_exe)
    monkeypatch.setattr(sys, "_base_executable", str(link), raising=False)
    assert os.path.realpath(venv.base) in update._updater_builds()
    # the same check, the other way round: run through the link's target
    monkeypatch.setattr(sys, "_base_executable", real_exe, raising=False)
    assert os.path.realpath(venv.base) not in update._updater_builds()
    assert os.path.dirname(real_exe) in update._updater_builds()
    # a folder of another interpreter file is another build, a folder of a
    # link to this one is the same build
    other = tmp_path / "other"
    other.mkdir()
    (other / "python3").write_text("")
    assert not update._same_build(str(other)) and not update._same_build("")
    (other / "python3").unlink()
    (other / "python3").symlink_to(real_exe)
    assert update._same_build(str(other))


def test_a_real_environment_made_through_a_link_is_the_same_build(tmp_path, monkeypatch):
    """Whichever folder the interpreter puts in `home` (the link's on
    Linux, the real file's on a macOS framework build), the run that made
    it reads it as its own build."""
    real_exe = os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)
    linkbin = tmp_path / "linkbin"
    linkbin.mkdir()
    link = linkbin / "python3"
    link.symlink_to(real_exe)
    made = subprocess.run([str(link), "-m", "venv", "--without-pip", str(tmp_path / "venv")],
                          capture_output=True, text=True)
    assert made.returncode == 0, made.stderr
    venv = rpk.read_venv(tmp_path / "venv")
    assert venv is not None
    monkeypatch.setattr(sys, "_base_executable", str(link), raising=False)
    assert update._same_build(venv.base)


@needs_pip
def test_an_environment_made_through_a_link_gets_its_folder(pkg, monkeypatch, capsys):
    real_exe = os.path.realpath(getattr(sys, "_base_executable", "") or sys.executable)
    linkbin = pkg["tmp"] / "linkbin"
    linkbin.mkdir()
    (linkbin / "python3").symlink_to(real_exe)
    monkeypatch.setattr(sys, "_base_executable", str(linkbin / "python3"), raising=False)
    fake_venv(pkg["lanes"], home=str(linkbin))
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    assert "the assistant's packages: installed made-up-client==1.2.3" in capsys.readouterr().out
    assert (pkg["live"] / ".packages.resident" / "made_up_client" / "__init__.py").exists()
