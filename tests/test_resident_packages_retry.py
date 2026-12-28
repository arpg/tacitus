"""What the doctor says about the assistant's packages, and the updater's next
try for a fill that failed (scripts/update.py resident_step,
scripts/ea-doctor.py check_resident_packages; docs/updates.md "The
assistant's copy"). The first fill and what a process takes are in
test_resident_packages.py, the made-up update in resident_packages_world.py."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
# The world first: it sets the path to scripts/ and preprocessor/.
from resident_packages_world import (  # noqa: E402,F401  (fixtures among them)
    ASSISTANT, ME, REPO, TAG, _hook, _no_group_write, _not_in_a_container, _resident_status, env, fake_venv,
    install, pkg, world)
import update  # noqa: E402
import update_status as us  # noqa: E402
from test_update import _versions, git  # noqa: E402
from test_update_packages import H, _apply, _release, _set_update, _spy_runs, entry, needs_pip, sha  # noqa: E402

pytestmark = pytest.mark.skipif(ME == 0, reason="root holds every file: there is no other account to be")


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
def test_a_fill_that_another_try_could_pass_is_kept_as_not_final(pkg):
    fake_venv(pkg["lanes"])
    _set_update(pkg, package_index=(pkg["tmp"] / "index-that-is-away").as_uri())
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    assert us.installed(pkg["live"])["version"] == "v0.1.3"
    st = _resident_status(pkg)
    assert "the pinned install failed" in st["why"] and st["final"] is False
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
