"""A release's new Python packages from its signed pinned list
(scripts/pinned_packages.py, scripts/update.py, docs/updates.md "New
packages").

Everything runs in temp directories: made-up wheels built here, a
made-up package index on disk (file://), a fake origin whose tags a key
made in the test signs, the release layout and a fake service host from
tests/test_update.py. pip runs for real where a test says so, offline,
writing only in the test's temporary directory (the wall's guard lets
that one form through: tests/live_paths/_tool_guard.py sandboxed_pip)."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pinned_packages as pp  # noqa: E402
import update  # noqa: E402
import update_status as us  # noqa: E402
from test_update import (FakeHost, _not_in_a_container, _versions, commit, env, fast_gate,  # noqa: E402,F401
                         git, install, keypair, sign_tag)


def _pip_ok() -> bool:
    return subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True).returncode == 0


needs_pip = pytest.mark.skipif(not _pip_ok(), reason="needs pip in this interpreter")


# ── made-up wheels and a made-up index ──────────────────────────────

def _record_hash(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def make_wheel(dest: Path, name: str, version: str, body: str = "", module: str = "") -> Path:
    """A pure-Python wheel of `name` at `version`, its module `module`
    holding `body`."""
    dist = name.replace("-", "_")
    module = module or dist
    info = f"{dist}-{version}.dist-info"
    files = {
        f"{module}/__init__.py": (body or f"VERSION = {version!r}\n").encode(),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: made-up\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/top_level.txt": f"{module}\n".encode(),
    }
    record = "".join(f"{p},{_record_hash(d)},{len(d)}\n" for p, d in files.items()) + f"{info}/RECORD,,\n"
    files[f"{info}/RECORD"] = record.encode()
    dest.mkdir(parents=True, exist_ok=True)
    whl = dest / f"{dist}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as z:
        for p, d in files.items():
            z.writestr(p, d)
    return whl


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_index(root: Path, wheels: list[Path]) -> str:
    """A simple index on disk (PEP 503): one folder per project with an
    index.html that links its files. The file:// URL pip takes."""
    for w in wheels:
        project = root / pp.normalize(w.name.split("-")[0])
        project.mkdir(parents=True, exist_ok=True)
        shutil.copy(w, project / w.name)
        links = "".join(f'<a href="{f.name}">{f.name}</a>\n' for f in sorted(project.glob("*.whl")))
        (project / "index.html").write_text(f"<!DOCTYPE html><html><body>\n{links}</body></html>\n")
    return root.resolve().as_uri() + "/"


def entry(name: str, version: str, *hashes: str, marker: str = "") -> str:
    return f"{name}=={version}" + (f" ; {marker}" if marker else "") + " \\\n" + \
        " \\\n".join(f"    --hash=sha256:{h}" for h in hashes) + "\n"


H = "a" * 64


# ── the list ────────────────────────────────────────────────────────

def test_the_list_takes_exact_hashed_entries_with_simple_markers():
    text = ("# a comment\n\n" + entry("made-up-client", "1.2.3", H, "b" * 64)
            + "made_up.helper==0.4.0rc1 ; sys_platform == 'darwin' and python_version >= \"3.10\" "
              f"--hash=sha256:{'c' * 64}\n    # via made-up-client\n")
    got = pp.parse(text)
    assert [(e.name, e.version, e.marker) for e in got] == [
        ("made-up-client", "1.2.3", ""),
        ("made_up.helper", "0.4.0rc1", "sys_platform == 'darwin' and python_version >= \"3.10\"")]
    assert got[0].hashes == (H, "b" * 64) and got[1].key == "made-up-helper"
    linux = {"sys_platform": "linux", "python_version": "3.12"}
    assert [e.name for e in pp.applicable(got, linux)] == ["made-up-client"]
    assert len(pp.applicable(got, {"sys_platform": "darwin", "python_version": "3.12"})) == 2
    assert not pp.marker_true('python_version < "3.10"', {"python_version": "3.12"})
    assert pp.marker_true('os_name == "nt" or platform_machine != "s390x"', {"os_name": "posix",
                                                                            "platform_machine": "arm64"})
    # the file pip reads is written from the parsed fields, never copied
    assert pp.requirement_text(got[:1]) == f"made-up-client==1.2.3 --hash=sha256:{H} --hash=sha256:{'b' * 64}\n"
    assert pp.parse((REPO / pp.LIST_FILE).read_text()) is not None


@pytest.mark.parametrize("line", [
    f"made-up-client @ https://example.invalid/made_up_client-1.0-py3-none-any.whl --hash=sha256:{H}",
    f"made-up-client @ file:///var/tmp/made_up_client-1.0-py3-none-any.whl --hash=sha256:{H}",
    f"./made_up_client-1.0-py3-none-any.whl --hash=sha256:{H}",
    f"/var/tmp/made_up_client-1.0-py3-none-any.whl --hash=sha256:{H}",
    f"git+https://example.invalid/made-up-client.git@v1#egg=made-up-client --hash=sha256:{H}",
    f"made-up-client[fast]==1.0 --hash=sha256:{H}",
    f"made-up-client>=1.0 --hash=sha256:{H}",
    f"made-up-client===1.0 --hash=sha256:{H}",
    f"made-up-client==1.0.* --hash=sha256:{H}",
    f"made-up-client==1.0+local --hash=sha256:{H}",
    "made-up-client==1.0",
    f"made-up-client==1.0 --hash=md5:{'a' * 32}",
    f"made-up-client==1.0 --hash=sha256:{'a' * 63}",
    f"made-up-client==1.0 --hash=sha256:{H}  # an inline comment",
    f"made-up-client==1.0 --hash=sha256:{H} --index-url https://example.invalid/simple",
    f"made-up-client==1.0 ; (sys_platform == 'linux') --hash=sha256:{H}",
    f"made-up-client==1.0 ; extra == 'fast' --hash=sha256:{H}",
    f"made-up-client==1.0 ; sys_platform > 'linux' --hash=sha256:{H}",
    "-r other-requirements.txt",
    "--index-url https://example.invalid/simple",
    "--extra-index-url https://example.invalid/simple",
    "--find-links /var/tmp/wheels",
    "-e .",
    "--trusted-host example.invalid",
])
def test_any_other_line_refuses_the_whole_list(line):
    good = entry("made-up-helper", "0.4.0", H)
    with pytest.raises(pp.ListError):
        pp.parse(good + line + "\n")


def test_a_name_twice_or_a_dangling_continuation_refuses_the_list():
    with pytest.raises(pp.ListError, match="named twice"):
        pp.parse(entry("made-up-client", "1.0", H) + entry("Made_Up.Client", "1.1", H))
    with pytest.raises(pp.ListError, match="past the end"):
        pp.parse("made-up-client==1.0 \\\n")
    with pytest.raises(pp.ListError, match="continues into"):
        pp.parse("made-up-client==1.0 \\\n# a comment\n    --hash=sha256:" + H + "\n")


def test_the_plan_needs_every_missing_package_covered_and_adds_what_the_list_holds():
    entries = pp.parse(entry("made-up-client", "1.2.3", H) + entry("made-up-dep", "0.4.0", H)
                       + entry("made-up-old", "2.0", H) + entry("made-up-mac", "1.0", H, marker="sys_platform == 'darwin'"))
    have = {"made-up-old": "2.1", "made-up-dep": "0.3"}
    import importlib.metadata as md

    def version(name):
        if name not in have:
            raise md.PackageNotFoundError(name)
        return have[name]
    env = {"sys_platform": "linux"}
    todo, uncovered = pp.plan(entries, [("made-up-client", "1.2", "")], version, env)
    # the missing one, and the dependency the install holds older; never a
    # newer one the install has, nor an entry for another platform
    assert [e.label for e in todo] == ["made-up-client==1.2.3", "made-up-dep==0.4.0"] and uncovered == []
    todo, uncovered = pp.plan(entries, [("made-up-client", "1.3", ""), ("made-up-other", "", "")], version, env)
    assert todo == [] and uncovered == ["made-up-client (the pinned list has 1.2.3, below 1.3)",
                                        "made-up-other (not in the pinned list)"]
    todo, uncovered = pp.plan(entries, [("made-up-mac", "", "")], version, env)
    assert todo == [] and uncovered == ["made-up-mac (not in the pinned list)"]


def test_pip_resolves_nothing_builds_nothing_and_reads_no_configuration():
    down = pp.pip_download_words("/x/python3", "https://pypi.org/simple/", "/w/dl", "/w/req.txt", "/w/c")
    inst = pp.pip_install_words("/x/python3", "/t/.packages", ["/w/dl/a.whl"])
    for words in (down, inst):
        assert words[:4] == ["/x/python3", "-E", "-m", "pip"]
        for flag in ("--isolated", "--no-deps", "--only-binary=:all:", "--no-input"):
            assert flag in words
        for never in ("--user", "--break-system-packages", "--pre", "--extra-index-url", "--trusted-host",
                      "-e", "--editable", "--upgrade-strategy"):
            assert never not in words
    assert "--require-hashes" in down and down[down.index("--index-url") + 1] == "https://pypi.org/simple/"
    assert "--no-index" in inst and inst[inst.index("--target") + 1] == "/t/.packages"
    env = pp.child_env({"HOME": "/h", "PATH": "/bin", "PIP_INDEX_URL": "https://evil.invalid/",
                        "PYTHONPATH": "/evil", "PIP_CONFIG_FILE": "/evil.conf", "HTTPS_PROXY": "http://p:3128"})
    assert env == {"HOME": "/h", "PATH": "/bin", "HTTPS_PROXY": "http://p:3128", "PIP_CONFIG_FILE": os.devnull}
    assert pp.index_ok("https://pypi.org/simple/") and pp.index_ok("file:///srv/mirror/simple/")
    assert not pp.index_ok("http://pypi.org/simple/") and not pp.index_ok("git+https://x.invalid/y")


def _fake_pip(index_dir: Path, *, install_ok=True, drop: str = ""):
    """A stand-in for pip that checks no hash: download copies the named
    files from the index folder, install unpacks the wheels (leaving out
    `drop`). It lets a test hand the updater's own checks a file pip
    would have refused, or a target pip left half written."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        verb = argv[4]
        if verb == "download":
            req = Path(argv[argv.index("-r") + 1]).read_text()
            dest = Path(argv[argv.index("--dest") + 1])
            for line in req.splitlines():
                name, version = line.split()[0].split("==")
                for f in (index_dir / pp.normalize(name)).glob(f"*-{version}-*.whl"):
                    shutil.copy(f, dest / f.name)
            return subprocess.CompletedProcess(argv, 0, "", "")
        target = Path(argv[argv.index("--target") + 1])
        target.mkdir()
        for w in argv[argv.index("--target") + 2:]:
            with zipfile.ZipFile(w) as z:
                for n in z.namelist():
                    if drop and n.endswith(drop):
                        continue
                    z.extract(n, target)
        return subprocess.CompletedProcess(argv, 0 if install_ok else 1, "", "" if install_ok else
                                           "ERROR: made-up failure half way")
    run.calls = calls
    return run


def test_the_updater_checks_each_file_and_the_target_itself(tmp_path):
    good = make_wheel(tmp_path / "w", "made-up-client", "1.2.3")
    index_dir = tmp_path / "idx"
    make_index(index_dir, [good])
    work = tmp_path / "work"
    work.mkdir()
    # a file whose hash the list does not name: refused before any install
    wrong = pp.parse(entry("made-up-client", "1.2.3", H))
    run = _fake_pip(index_dir)
    with pytest.raises(pp.InstallError, match="is not one the pinned list names"):
        pp.install(wrong, tmp_path / "t1", work, index="file:///unused/", run=run)
    assert [c[4] for c in run.calls] == ["download"] and not (tmp_path / "t1").exists()
    # a half-written target: a file its RECORD names is not there
    right = pp.parse(entry("made-up-client", "1.2.3", sha(good)))
    shutil.rmtree(work)
    work.mkdir()
    with pytest.raises(pp.InstallError, match="missing"):
        pp.install(right, tmp_path / "t2", work, index="file:///unused/",
                   run=_fake_pip(index_dir, drop="__init__.py"))
    # pip's own failure half way
    shutil.rmtree(work)
    work.mkdir()
    with pytest.raises(pp.InstallError, match="pip install failed: ERROR: made-up failure"):
        pp.install(right, tmp_path / "t3", work, index="file:///unused/", run=_fake_pip(index_dir, install_ok=False))
    # a file in the target that no RECORD names, and one that differs
    shutil.rmtree(work)
    work.mkdir()
    rows = pp.install(right, tmp_path / "t4", work, index="file:///unused/", run=_fake_pip(index_dir))
    assert rows == [{"name": "made-up-client", "version": "1.2.3", "sha256": sha(good)}]
    (tmp_path / "t4" / "planted.py").write_text("x = 1\n")
    with pytest.raises(pp.InstallError, match="in no RECORD"):
        pp.verify_target(tmp_path / "t4", right)
    (tmp_path / "t4" / "planted.py").unlink()
    (tmp_path / "t4" / "made_up_client" / "__init__.py").write_text("VERSION = 'changed'\n")
    with pytest.raises(pp.InstallError, match="does not match its RECORD"):
        pp.verify_target(tmp_path / "t4", right)


def test_a_downloaded_file_not_on_the_list_is_refused(tmp_path):
    a = make_wheel(tmp_path / "w", "made-up-client", "1.2.3")
    b = make_wheel(tmp_path / "w", "made-up-extra", "9.9")
    dl = tmp_path / "dl"
    dl.mkdir()
    shutil.copy(a, dl)
    shutil.copy(b, dl)
    with pytest.raises(pp.InstallError, match="not in the pinned list"):
        pp.check_wheels(pp.parse(entry("made-up-client", "1.2.3", sha(a))), dl)
    (dl / b.name).unlink()
    (dl / "made_up_client-1.2.3.tar.gz").write_text("sdist")
    with pytest.raises(pp.InstallError, match="not a wheel"):
        pp.check_wheels(pp.parse(entry("made-up-client", "1.2.3", sha(a))), dl)


@needs_pip
def test_real_pip_installs_from_a_local_index_and_refuses_a_wrong_hash(tmp_path):
    good = make_wheel(tmp_path / "w", "made-up-client", "1.2.3")
    url = make_index(tmp_path / "idx", [good])
    work = tmp_path / "work"
    work.mkdir()
    rows = pp.install(pp.parse(entry("made-up-client", "1.2.3", sha(good))), tmp_path / "t", work,
                      index=url, cache=tmp_path / "cache")
    assert rows[0]["sha256"] == sha(good)
    assert (tmp_path / "t" / "made_up_client" / "__init__.py").read_text() == "VERSION = '1.2.3'\n"
    assert not (os.stat(tmp_path / "t").st_mode & 0o022)
    shutil.rmtree(work)
    work.mkdir()
    with pytest.raises(pp.InstallError, match="pip download failed"):
        pp.install(pp.parse(entry("made-up-client", "1.2.3", H)), tmp_path / "t2", work, index=url)
    assert not (tmp_path / "t2").exists()


def test_the_maintainer_line_takes_every_wheel_hash_from_pypi():
    doc = {"urls": [{"packagetype": "bdist_wheel", "digests": {"sha256": "b" * 64}},
                    {"packagetype": "sdist", "digests": {"sha256": "c" * 64}},
                    {"packagetype": "bdist_wheel", "digests": {"sha256": H}}],
           "info": {"requires_dist": ["made-up-dep>=0.4"]}}
    seen = []
    line, requires = pp.entry_line("made-up-client==1.2.3", lambda url: seen.append(url) or doc)
    assert seen == ["https://pypi.org/pypi/made-up-client/1.2.3/json"]
    assert line == f"made-up-client==1.2.3 \\\n    --hash=sha256:{H} \\\n    --hash=sha256:{'b' * 64}"
    assert requires == ["made-up-dep>=0.4"]
    with pytest.raises(pp.ListError):
        pp.entry_line("made-up-client>=1.2", lambda url: doc)


def test_the_check_command_reads_this_repository_s_list(capsys):
    assert pp.main(["check"]) == 0
    assert "requirements-pinned.txt" in capsys.readouterr().out


# ── a whole update ──────────────────────────────────────────────────

def _set_update(install, **kw) -> None:
    p = install["priv"] / "update.json"
    doc = json.loads(p.read_text()) if p.exists() else {}
    doc.update(kw)
    p.write_text(json.dumps(doc))
    os.chmod(p, 0o600)


def _release(install, tag: str, requirements: str, pinned: str | None, key=None) -> str:
    """A signed release `tag` whose requirements.txt and pinned list are
    these (None: no list)."""
    origin = install["origin"]
    (origin / "requirements.txt").write_text(requirements)
    if pinned is None:
        (origin / pp.LIST_FILE).unlink(missing_ok=True)
    else:
        (origin / pp.LIST_FILE).write_text(pinned)
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "--allow-empty", "-m", f"the lists of {tag}")
    sign_tag(origin, tag, key or install["key"])
    return git(install["origin"], "rev-parse", f"{tag}^{{commit}}")


@pytest.fixture
def pkg(install, tmp_path, monkeypatch):
    """The install of tests/test_update.py on v0.1.1 (v0.1.2 signed and
    newer), a made-up index with two versions of a made-up client, the
    owner's update.json naming that index, and an interpreter that holds
    no made-up package."""
    w1 = make_wheel(tmp_path / "wheels", "made-up-client", "1.2.3")
    w2 = make_wheel(tmp_path / "wheels", "made-up-client", "1.3.0")
    dep = make_wheel(tmp_path / "wheels", "made-up-dep", "0.4.0")
    url = make_index(tmp_path / "index", [w1, w2, dep])
    _set_update(install, package_index=url)
    _versions(monkeypatch, {})
    return dict(install, w1=w1, w2=w2, dep=dep, url=url, index_dir=tmp_path / "index")


def _apply(install, host=None, **kw) -> int:
    return update.apply(install["paths"], host or FakeHost(), channel="latest", gate_kw=fast_gate(),
                        idle_probe=lambda: [], **kw)


def _spy_runs(monkeypatch) -> list:
    """Every pip the updater starts, recorded (and run)."""
    calls = []
    real = subprocess.run

    def run(argv, *a, **kw):
        if isinstance(argv, list) and argv[2:4] == ["-m", "pip"]:
            calls.append(argv)
        return real(argv, *a, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    return calls


@needs_pip
def test_a_release_that_needs_a_package_installs_it_from_its_list_into_its_own_folder(pkg, monkeypatch, capsys):
    pinned = entry("made-up-client", "1.2.3", sha(pkg["w1"])) + entry("made-up-dep", "0.4.0", sha(pkg["dep"]))
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", pinned)
    # the hook ships in the release, so the test can run it from there
    commit(pkg["origin"], "preprocessor/release_packages.py",
           (REPO / "preprocessor" / "release_packages.py").read_text(), "the hook")
    sign_tag(pkg["origin"], "v0.1.4", pkg["key"])
    host = FakeHost()
    assert _apply(pkg, host) == 0
    out = capsys.readouterr().out
    assert "packages: installed made-up-client==1.2.3, made-up-dep==0.4.0" in out
    releases = pkg["opt"] / "ea-system.releases"
    assert os.readlink(releases / "current") == "v0.1.4" and host.restarts == ["ea-chat-bot"]
    live = pkg["live"]
    assert (live / ".packages" / "made_up_client" / "__init__.py").exists()
    assert not (releases / "v0.1.1" / ".packages").exists(), "the release before keeps its own folder"
    doc = json.loads((live / ".packages.json").read_text())
    assert doc["release"] == "v0.1.4" and doc["python"] == sys.implementation.cache_tag
    assert [r["name"] for r in doc["installed"]] == ["made-up-client", "made-up-dep"]
    assert doc["list_sha256"] == hashlib.sha256(pinned.encode()).hexdigest()
    st = us.load_status(pkg["paths"].private)
    assert st["last_apply"]["packages"] == ["made-up-client==1.2.3", "made-up-dep==0.4.0"]
    assert st["packages"]["version"] == "v0.1.4" and "held_back" not in st
    assert not list(pkg["paths"].dir.glob(".pinned-*")), "pip's files are removed"
    # the owner sees it: the doctor, version and the briefing line
    status, detail, _fix = us.doctor_row(live, pkg["priv"], pkg["ea"])
    assert status == "PASS" and "Python packages from its pinned list: made-up-client 1.2.3, made-up-dep 0.4.0" in detail
    assert "made-up-client 1.2.3" in us.version_text(live, pkg["priv"], pkg["ea"])
    # the release's own processes take the folder; the services' tree runs it
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import release_packages, made_up_client; "
            "print(release_packages.ACTIVE); print(made_up_client.__file__)")
    r = subprocess.run([sys.executable, "-c", code, str(live / "preprocessor")], capture_output=True,
                       text=True, cwd=str(pkg["tmp"]))
    active, where = r.stdout.split()
    assert active == str(releases / "v0.1.4" / ".packages") and where.startswith(active), r.stderr


@needs_pip
def test_the_briefing_names_the_packages_once(pkg):
    us.mark_briefed(pkg["live"], pkg["priv"])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    line = us.briefing_line(pkg["live"], pkg["priv"])
    assert "It installed Python packages from the release's signed list: made-up-client 1.2.3." in line


@needs_pip
def test_a_wrong_hash_holds_the_release_and_leaves_the_running_one(pkg, monkeypatch):
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", H))
    host = FakeHost()
    assert _apply(pkg, host) == 1
    assert us.installed(pkg["live"])["version"] == "v0.1.1" and host.restarts == []
    assert not list((pkg["opt"] / "ea-system.releases").glob(".staging-*"))
    assert not (pkg["opt"] / "ea-system.releases" / "v0.1.3").exists()
    held = us.load_status(pkg["priv"])["held_back"]
    assert held["version"] == "v0.1.3" and held["pinned"].startswith("the pinned install failed: pip download failed")
    assert [c[4] for c in calls] == ["download"], "nothing installs after a refused download"
    status, detail, fix = us.doctor_row(pkg["live"], pkg["priv"], pkg["ea"])
    assert status == "WARN" and "the pinned install failed" in detail and fix.startswith("run: ")


def test_a_package_the_list_does_not_cover_waits_for_the_owner_and_runs_no_pip(pkg, monkeypatch, capsys):
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\nmade-up-other>=2\n",
             entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 1 and calls == []
    held = us.load_status(pkg["priv"])["held_back"]
    assert held["pinned"] == "its requirements-pinned.txt does not cover made-up-other (not in the pinned list)"
    assert "made-up-other>=2" in held["command"] and us.installed(pkg["live"])["version"] == "v0.1.1"
    capsys.readouterr()
    assert _apply(pkg) == 0, "the next run says it still waits"
    assert "v0.1.3 still waits for" in capsys.readouterr().out and calls == []


def test_an_entry_with_a_url_or_a_path_refuses_the_list_and_installs_nothing(pkg, monkeypatch):
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n",
             f"made-up-client @ {pkg['w1'].as_uri()} --hash=sha256:{sha(pkg['w1'])}\n")
    assert _apply(pkg) == 1 and calls == []
    assert "requirements-pinned.txt is refused" in us.load_status(pkg["priv"])["held_back"]["pinned"]
    _release(pkg, "v0.1.4", "made-up-client>=1.2\n", f"{pkg['w1']} --hash=sha256:{sha(pkg['w1'])}\n")
    assert _apply(pkg) == 1 and calls == []
    assert us.load_status(pkg["priv"])["held_back"]["version"] == "v0.1.4"


def test_a_release_with_no_list_waits_as_before(pkg, monkeypatch):
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", None)
    assert _apply(pkg) == 1 and calls == []
    assert us.load_status(pkg["priv"])["held_back"]["pinned"] == "the release has no requirements-pinned.txt"


@needs_pip
def test_a_tampered_list_is_never_read(pkg, monkeypatch, tmp_path):
    """The list is read from the verified commit only. A newer tag on a
    commit whose list names other bytes, signed by a key the pin lacks,
    is refused before its list is read; and a list on disk (the EA user's
    copy, the live tree) is never one the updater reads."""
    evil = make_wheel(tmp_path / "evil", "made-up-client", "1.2.4", body="EVIL = True\n")
    make_index(pkg["index_dir"], [evil])
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    intruder = keypair(tmp_path, "intruder")
    _release(pkg, "v0.1.4", "made-up-client>=1.2.4\n", entry("made-up-client", "1.2.4", sha(evil)), key=intruder)
    (pkg["lanes"] / pp.LIST_FILE).write_text(entry("made-up-client", "1.2.4", sha(evil)))
    read = []
    real = update.package_plan

    def spy(paths, commit_id, gap):
        read.append(commit_id)
        return real(paths, commit_id, gap)
    monkeypatch.setattr(update, "package_plan", spy)
    assert _apply(pkg) == 0
    assert read == [git(pkg["origin"], "rev-parse", "v0.1.3^{commit}")]
    assert us.installed(pkg["live"])["version"] == "v0.1.3"
    assert json.loads((pkg["live"] / ".packages.json").read_text())["installed"][0]["sha256"] == sha(pkg["w1"])


@needs_pip
def test_a_failed_gate_after_an_install_switches_back_to_the_old_release_and_its_packages(pkg):
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg) == 0
    releases = pkg["opt"] / "ea-system.releases"
    before = (releases / "v0.1.3" / ".packages.json").read_text()
    files_before = sorted(str(p.relative_to(releases / "v0.1.3")) for p in (releases / "v0.1.3" / ".packages").rglob("*"))
    # v0.1.4 raises the floor; its list pins 1.3.0; the new release then crashes
    _release(pkg, "v0.1.4", "made-up-client>=1.3\n", entry("made-up-client", "1.3.0", sha(pkg["w2"])))
    host = FakeHost(healthy=lambda n: n != 1)
    assert _apply(pkg, host) == 1
    assert os.readlink(releases / "current") == "v0.1.3"
    assert us.load_status(pkg["priv"])["held_back"]["version"] == "v0.1.4"
    # the release that runs again has the packages it had, untouched
    assert (releases / "v0.1.3" / ".packages.json").read_text() == before
    assert sorted(str(p.relative_to(releases / "v0.1.3")) for p in (releases / "v0.1.3" / ".packages").rglob("*")) \
        == files_before
    assert (pkg["live"] / ".packages" / "made_up_client" / "__init__.py").read_text() == "VERSION = '1.2.3'\n"
    st = us.load_status(pkg["priv"])
    assert st["packages"]["version"] == "v0.1.3" and st["installed"] == "v0.1.3"


def test_an_install_that_fails_half_way_leaves_nothing_staged(pkg, monkeypatch):
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    real = pp.install

    def half(entries, target, work, **kw):
        return real(entries, target, work, **dict(kw, run=_fake_pip(pkg["index_dir"], install_ok=False)))
    loaded = update._pinned()
    monkeypatch.setattr(loaded, "install", half)
    monkeypatch.setattr(update, "_pinned", lambda: loaded)
    host = FakeHost()
    assert _apply(pkg, host) == 1 and host.restarts == []
    releases = pkg["opt"] / "ea-system.releases"
    assert os.readlink(releases / "current") == "v0.1.1"
    assert not list(releases.glob(".staging-*")) and not (releases / "v0.1.3").exists()
    held = us.load_status(pkg["priv"])["held_back"]
    assert "pip install failed: ERROR: made-up failure half way" in held["pinned"]
    # the next run tries the release again
    monkeypatch.setattr(loaded, "install", real)
    if _pip_ok():
        assert _apply(pkg, host) == 0 and us.installed(pkg["live"])["version"] == "v0.1.3"


def test_with_installs_off_the_release_waits_as_before(pkg, monkeypatch):
    calls = _spy_runs(monkeypatch)
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    _set_update(pkg, packages="off")
    # the EA user's config cannot turn installs back on
    (pkg["ea"] / "config" / "ea-config.json").write_text(json.dumps(
        {"profile": "assistant", "update": {"channel": "auto", "packages": "install"}, "packages": "install"}))
    assert _apply(pkg) == 1 and calls == []
    held = us.load_status(pkg["priv"])["held_back"]
    assert held["pinned"].startswith("package installs are off") and held["command"]
    assert update.packages_setting(pkg["priv"]) == "off"
    _set_update(pkg, packages="sometimes")
    assert update.packages_setting(pkg["priv"]) == "off", "a value it does not know is off"
    _set_update(pkg, packages="install")
    assert update.packages_setting(pkg["priv"]) == "install"


def test_an_update_json_the_owner_does_not_hold_alone_changes_nothing(pkg):
    """update.json is read only when it is the owner's and no one else can
    write it: a loose one is ignored, and so is its index."""
    _set_update(pkg, packages="off", package_index="https://mirror.invalid/simple/")
    os.chmod(pkg["priv"] / "update.json", 0o666)
    assert update.packages_setting(pkg["priv"]) == "install"
    assert update.package_index(pkg["priv"]) == pp.DEFAULT_INDEX
    os.chmod(pkg["priv"] / "update.json", 0o600)
    assert update.package_index(pkg["priv"]) == "https://mirror.invalid/simple/"
    _set_update(pkg, package_index="http://mirror.invalid/simple/")
    assert update.package_index(pkg["priv"]) == pp.DEFAULT_INDEX


def test_as_root_the_updater_installs_nothing(pkg, monkeypatch):
    calls = _spy_runs(monkeypatch)
    commit_id = _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    update.fetch_tags(pkg["paths"].cache, pkg["paths"].repo_url)
    gap = update.package_gap(pkg["paths"], commit_id)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    todo, why, _text = update.package_plan(pkg["paths"], commit_id, gap)
    assert todo is None and "never as root" in why and calls == []


@needs_pip
def test_a_dry_run_installs_into_the_scratch_copy_only(pkg, capsys):
    _release(pkg, "v0.1.3", "made-up-client>=1.2\n", entry("made-up-client", "1.2.3", sha(pkg["w1"])))
    assert _apply(pkg, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "pinned list: installs made-up-client==1.2.3" in out and "in the scratch copy" in out
    assert us.installed(pkg["live"])["version"] == "v0.1.1"
    assert not (pkg["opt"] / "ea-system.releases" / "v0.1.3").exists()


@needs_pip
@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS wall")
def test_on_macos_the_install_and_the_hook_take_this_interpreter(tmp_path):
    """macOS: Homebrew's Python is externally managed, and a --target
    install needs no --break-system-packages; the record names darwin and
    this machine (arm64 or x86_64), and the hook takes the folder."""
    good = make_wheel(tmp_path / "w", "made-up-client", "1.2.3")
    url = make_index(tmp_path / "idx", [good])
    tree = tmp_path / "release"
    tree.mkdir(mode=0o750)
    work = tmp_path / "work"
    work.mkdir()
    entries = pp.parse(entry("made-up-client", "1.2.3", sha(good)))
    rows = pp.install(entries, tree / pp.TARGET, work, index=url)
    pp.write_manifest(tree, pp.manifest(rows, "v0.1.3", "x"))
    doc = json.loads((tree / pp.MANIFEST).read_text())
    assert doc["platform"] == "darwin" and doc["machine"] == os.uname().machine
    spec = importlib.util.spec_from_file_location("rp_mac", REPO / "preprocessor" / "release_packages.py")
    rp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rp)
    assert rp.packages_dir(str(tree)) == str(tree / pp.TARGET)
