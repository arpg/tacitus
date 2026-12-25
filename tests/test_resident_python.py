"""The Python a tool call of the assistant finds on a Mac.

The setup fills one Python with the packages, and a Mac can hold several.
deploy/macos/install-services.sh puts the folder of the filled one first on
the services' PATH (preprocessor/resident_python.py); the root step writes a
service file again that lacks it; every PATH built for the assistant later
reads it from there.
"""
import os
import plistlib
import pwd
import re
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import launchd_labels  # noqa: E402
import resident_python as rp  # noqa: E402
from test_install_services_preflight import SCRIPT, _exe, _host  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BOT_UID = 54321   # nobody on the test's machine
STANDARD = "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _python(path: Path, ok=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\nexit {0 if ok else 1}\n")
    path.chmod(0o755)
    return path


def _brew(prefix: Path, version: str, patch: str = "1", ok=True) -> Path:
    """python@<version> as Homebrew lays it out; its bin/python<version>."""
    keg = prefix / "Cellar" / f"python@{version}" / f"{version}.{patch}"
    real = _python(keg / "Frameworks" / "Versions" / version / "bin" / f"python{version}", ok)
    (keg / "libexec" / "bin").mkdir(parents=True)
    (keg / "libexec" / "bin" / "python3").symlink_to(real)
    (prefix / "opt").mkdir(exist_ok=True)
    (prefix / "opt" / f"python@{version}").symlink_to(keg)
    (prefix / "bin").mkdir(exist_ok=True)
    (prefix / "bin" / f"python{version}").symlink_to(real)
    return prefix / "bin" / f"python{version}"


def _shim(home: Path, python: Path) -> None:
    link = home / rp.SHIM
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(python)


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A Mac with an owner, an ea-bot account and one empty Homebrew. The
    question to ea-bot is the file's exit code here, asked without sudo."""
    home, bot, brew = tmp_path / "owner", tmp_path / "eabot", tmp_path / "brew"
    for d in (home, bot, brew):
        d.mkdir(mode=0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(rp.sys, "platform", "darwin")
    monkeypatch.setattr(rp, "BREW_PREFIXES", (str(brew),))
    monkeypatch.setattr(rp.pwd, "getpwnam", lambda n: SimpleNamespace(pw_uid=BOT_UID, pw_gid=BOT_UID, pw_dir=str(bot)))
    monkeypatch.setattr(rp.os, "getgrouplist", lambda n, g: [g])
    monkeypatch.setattr(rp, "_runs_as_resident", lambda d, h: subprocess.run([f"{d}/python3"]).returncode == 0)
    return SimpleNamespace(home=home, bot=bot, brew=brew, tmp=tmp_path)


def test_the_filled_python_is_named_by_the_link_an_upgrade_keeps(mac):
    filled = _brew(mac.brew, "3.12")
    _brew(mac.brew, "3.15", ok=False)
    (mac.brew / "bin" / "python3").symlink_to(mac.brew / "bin" / "python3.15")
    _shim(mac.home, filled)
    want = mac.brew / "opt" / "python@3.12" / "libexec" / "bin"
    assert rp.bin_dir() == str(want) and (want / "python3").exists()


def test_with_no_record_homebrews_own_python3_is_asked(mac):
    assert rp.bin_dir() == ""
    (mac.brew / "bin").mkdir()
    (mac.brew / "bin" / "python3").symlink_to(_brew(mac.brew, "3.13"))
    assert rp.bin_dir() == str(mac.brew / "opt" / "python@3.13" / "libexec" / "bin")


def test_a_python_outside_homebrew_is_named_by_the_folder_its_link_ends_in(mac):
    real = _python(mac.tmp / "Frameworks" / "3.12" / "bin" / "python3.12")
    (real.parent / "python3").symlink_to("python3.12")
    (mac.tmp / "ulb").mkdir()
    (mac.tmp / "ulb" / "python3.12").symlink_to(real)
    _shim(mac.home, mac.tmp / "ulb" / "python3.12")
    assert rp.bin_dir() == str(real.parent)


def test_a_versioned_program_with_no_python3_beside_it_names_no_folder(mac):
    """Its folder on PATH would change nothing for a bare `python3`."""
    _shim(mac.home, _python(mac.tmp / "only" / "python3.12"))
    assert rp.bin_dir() == ""


def test_a_python_in_the_owners_home_is_never_named(mac):
    """Also not by a link outside the home that leads into it."""
    inside = _python(mac.home / "py" / "bin" / "python3")
    _shim(mac.home, inside)
    assert rp.bin_dir() == ""
    (mac.tmp / "outside").symlink_to(inside.parent)
    _shim(mac.home, mac.tmp / "outside" / "python3")
    assert rp.bin_dir() == ""
    # the one Homebrew holds is taken in its place when it has the packages
    (mac.brew / "bin").mkdir()
    (mac.brew / "bin" / "python3").symlink_to(_brew(mac.brew, "3.12"))
    assert rp.bin_dir() == str(mac.brew / "opt" / "python@3.12" / "libexec" / "bin")


def test_a_python_without_the_packages_is_not_named(mac):
    _shim(mac.home, _python(mac.tmp / "py" / "bin" / "python3", ok=False))
    assert rp.bin_dir() == ""


@pytest.mark.parametrize("where", ["bin", ".", "bin/python3"])
def test_a_folder_the_assistant_could_change_is_not_named(mac, where):
    """The services run as the owner on the same PATH."""
    top = mac.tmp / "py"
    _shim(mac.home, _python(top / "bin" / "python3"))
    assert rp.bin_dir() == str(top / "bin")
    (top / where).chmod(0o777)
    assert rp.bin_dir() == ""


@pytest.mark.parametrize("where", ["named", "hop", "end"])
def test_every_folder_on_the_way_to_the_program_is_checked(mac, where):
    """The folder named, one a link passes through, and the one it ends in."""
    _python(mac.tmp / "end" / "python3")
    for name, to in (("hop", "end"), ("named", "hop")):
        (mac.tmp / name).mkdir()
        (mac.tmp / name / "python3").symlink_to(f"../{to}/python3")
    named = str(mac.tmp / "named")
    assert rp.closed_to(named, BOT_UID, {BOT_UID})
    # the sticky bit still lets it add files beside the program and the links' ends
    (mac.tmp / where).chmod(0o777 if where == "hop" else 0o1777)
    assert not rp.closed_to(named, BOT_UID, {BOT_UID})


def test_a_link_the_assistant_owns_is_not_followed(mac, monkeypatch):
    """The sticky bit of a folder above does not guard the owner's own entry."""
    _python(mac.tmp / "real" / "python3")
    link = mac.tmp / "link"
    link.symlink_to("real")
    assert rp.closed_to(str(link), BOT_UID, {BOT_UID})
    lstat = os.lstat

    def owned(p, **kw):
        st = lstat(p, **kw)
        return SimpleNamespace(st_mode=st.st_mode, st_uid=BOT_UID) if str(p) == str(link) else st
    monkeypatch.setattr(rp.os, "lstat", owned)
    assert not rp.closed_to(str(link), BOT_UID, {BOT_UID})


def test_what_the_assistant_may_change():
    def st(mode, uid=0, gid=0):
        return SimpleNamespace(st_mode=mode, st_uid=uid, st_gid=gid)
    assert not rp._can_change(st(0o755), 7, {8}, False)
    assert rp._can_change(st(0o755, uid=7), 7, {8}, True)
    assert rp._can_change(st(0o775, gid=8), 7, {8}, False)
    assert not rp._can_change(st(0o775, gid=9), 7, {8}, False)
    # a shared folder with the sticky bit is no danger above, and is one as the folder itself
    assert not rp._can_change(st(0o1777), 7, {8}, True)
    assert rp._can_change(st(0o1777), 7, {8}, False)


def test_an_environment_whose_base_python_lacks_the_packages_is_named_itself(mac):
    """Its python3 is a link to the base Python; only by its own name does it
    hold the packages."""
    base = _python(mac.tmp / "base" / "python3")
    env = mac.tmp / "env" / "bin"
    base.write_text(f'#!/bin/sh\n[ "$0" = "{env}/python3" ]\n')
    env.mkdir(parents=True)
    (env / "python3").symlink_to(base)
    _shim(mac.home, env / "python3")
    assert rp.bin_dir() == str(env)


@pytest.mark.parametrize("version, ok", [((3, 9), False), ((3, 10), True), ((3, 14), True), ((3, 15), False)])
def test_the_question_takes_only_the_versions_setup_takes(monkeypatch, version, ok):
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace())
    monkeypatch.setattr(sys, "version_info", (*version, 1))
    with pytest.raises(SystemExit) as e:
        exec(rp._PROBE, {})
    assert e.value.code == (0 if ok else 1)


def test_a_folder_name_that_would_break_the_file_is_not_named(mac):
    _shim(mac.home, _python(mac.tmp / "a:b" / "python3"))
    assert rp.bin_dir() == ""


def test_the_question_is_asked_as_the_assistant_with_a_time_limit(monkeypatch):
    calls = []

    class Asked:
        rc = 0

        def __init__(self, argv, **kw):
            calls.append((argv, kw))

        def wait(self, timeout=None):
            assert timeout
            if Asked.rc is None:
                raise subprocess.TimeoutExpired("sudo", timeout)
            return Asked.rc
    monkeypatch.setattr(rp.subprocess, "Popen", Asked)
    answers = []
    for Asked.rc in (0, 1, None):
        answers.append(rp._runs_as_resident("/made/up/bin", "/made/up/home"))
    assert answers == [True, False, False]
    argv, kw = calls[0]
    assert argv[:6] == ["sudo", "-n", "-u", "ea-bot", "env", "-i"] and "/made/up/bin/python3" in argv
    assert kw["cwd"] == "/"


def test_on_linux_nothing_is_asked(monkeypatch):
    monkeypatch.setattr(rp.sys, "platform", "linux")
    monkeypatch.setattr(rp.pwd, "getpwnam", lambda n: pytest.fail("asked"))
    assert rp.bin_dir() == "" and rp.service_path() == [] and rp.service_dir() == ""


# ── the service files install-services.sh writes ─────────────────────

def _written(tmp_path, monkeypatch, *, chosen):
    """Run the whole script on a made-up Mac and return the PATH of each
    service file it writes. `chosen` gets the folder of a Homebrew and the
    owner's home, and makes the Python that setup filled."""
    repo, calls, env = _host(tmp_path, git=True, python_ok=True)
    owner, bindir = tmp_path / "owner", tmp_path / "bin"
    dirs = {"/Library/LaunchDaemons": tmp_path / "ld", "/usr/local/libexec": tmp_path / "libexec",
            "/etc/sudoers.d": tmp_path / "sudoers", "/opt/ea-system": tmp_path / "live"}
    text = SCRIPT.read_text()
    for old, new in dirs.items():
        new.mkdir()
        text = text.replace(old, str(new))
    (repo / "deploy" / "macos" / "install-services.sh").write_text(text)
    (repo / "deploy" / "macos" / "mediator-sandbox.sh").write_text(
        "mediator_sandbox_profile() { :; }\npdf_read_wrapper() { :; }\n")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "update.py").write_text("import sys\nif 'channel' in sys.argv: print('latest')\n")
    (repo / "deploy" / "macos" / "launchd-reload.sh").chmod(0o755)
    (tmp_path / "live" / "preprocessor").mkdir()
    (tmp_path / "live" / "preprocessor" / "pdf_child.py").write_text("print('profile')\n")
    brew = tmp_path / "brew"
    brew.mkdir()
    chosen(brew, owner)
    # The real helper, told that this is a Mac and which one.
    (repo / "preprocessor" / "resident_python.py").write_text(
        "import os, sys\nfrom types import SimpleNamespace\n"
        f"sys.path.insert(0, {str(ROOT / 'preprocessor')!r})\n"
        f"os.environ['PATH'] = {env['PATH']!r}\n"
        "import resident_python as rp\nsys.platform = 'darwin'\n"
        f"rp.BREW_PREFIXES = ({str(brew)!r},)\n"
        f"rp.pwd.getpwnam = lambda n: SimpleNamespace(pw_uid={BOT_UID}, pw_gid={BOT_UID}, pw_dir={str(tmp_path / 'eabot')!r})\n"
        "rp.os.getgrouplist = lambda n, g: [g]\nprint(rp.bin_dir())\n")
    uid = os.getuid()
    _exe(bindir / "sudo", '#!/bin/bash\nwhile [ $# -gt 0 ]; do case "$1" in -n) shift ;; -u) shift 2 ;; *) break ;; esac; done\nexec "$@"\n')
    _exe(bindir / "stat", f'#!/bin/bash\ncase "$2" in %u) echo {uid} ;; %Lp) echo 700 ;; esac\n')
    _exe(bindir / "install", '#!/bin/bash\nargs=()\nwhile [ $# -gt 0 ]; do case "$1" in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac; done\n'
         'exec /usr/bin/install "${args[@]}"\n')
    for name in ("chown", "plutil", "visudo", "sleep", "getconf", "git"):
        _exe(bindir / name, "#!/bin/bash\nexit 0\n")
    _exe(bindir / "launchctl", "#!/bin/bash\nexit 1\n")   # no job answers: the script ends there, its files written
    r = subprocess.run(["bash", str(repo / "deploy" / "macos" / "install-services.sh")], cwd=tmp_path,
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
    paths = {}
    for f in (tmp_path / "ld").glob("*.plist"):
        paths[f.name.split(".")[-2]] = plistlib.loads(f.read_bytes())["EnvironmentVariables"]["PATH"]
    assert set(paths) == {"ea-chat-bot", "ea-mail-mediator", "tacitus-update"}, r.stdout + r.stderr
    monkeypatch.setattr(launchd_labels, "PLIST_DIR", tmp_path / "ld")
    monkeypatch.setattr(rp.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(owner))
    return repo, r.stdout, paths


def test_the_services_path_leads_with_the_python_setup_filled(tmp_path, monkeypatch):
    """#1074: python@3.12 filled beside a newer Homebrew python3."""
    def chosen(brew, owner):
        filled = _brew(brew, "3.12")
        # it runs the owner's own steps too
        Path(os.path.realpath(filled)).write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
        _shim(owner, filled)
        _brew(brew, "3.15", ok=False)
        (brew / "bin" / "python3").symlink_to(brew / "bin" / "python3.15")
    repo, out, paths = _written(tmp_path, monkeypatch, chosen=chosen)
    lead = str(tmp_path / "brew" / "opt" / "python@3.12" / "libexec" / "bin")
    assert set(paths.values()) == {f"{repo}/.venv/bin:{lead}:{STANDARD}"}
    assert f"the assistant's tool calls run {lead}/python3" in out
    # what the assistant's PATHs are then made of
    assert rp.service_path() == [lead, *STANDARD.split(":")]
    assert rp.service_dir() == lead


def test_a_python_in_the_owners_home_leaves_the_services_path_as_it_is(tmp_path, monkeypatch):
    # _host's shim is a program in the owner's home
    repo, out, paths = _written(tmp_path, monkeypatch, chosen=lambda brew, owner: None)
    assert set(paths.values()) == {f"{repo}/.venv/bin:{STANDARD}"}
    assert "names the system folders only" in out
    assert rp.service_path() == STANDARD.split(":") and rp.service_dir() == ""


# ── who reads it back ────────────────────────────────────────────────

def test_a_codex_turn_and_the_mediators_children_take_the_same_python(tmp_path, monkeypatch):
    import codex_harness
    import mail_images
    import mail_mediator
    import owner_trust
    before = mail_mediator._resident_path("/home/x")
    assert before.endswith("/.local/bin:/usr/local/bin:/usr/bin:/bin") or sys.platform == "darwin"
    monkeypatch.setattr(rp.sys, "platform", "darwin")
    lead = _python(tmp_path / "filled" / "python3").parent
    monkeypatch.setattr(rp, "service_dir", lambda: str(lead))
    system = [str(lead), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    assert codex_harness.resident_path()[2:] == system
    assert mail_mediator._resident_path("/Users/x").split(":")[1:] == [
        "/Users/x/ea-system/.venv/bin", "/Users/x/.local/bin", *system]
    # the image reader a mail verb starts
    monkeypatch.setattr(owner_trust, "resident_user", lambda: "ea-bot")
    monkeypatch.setattr(rp.pwd, "getpwnam", lambda n: SimpleNamespace(pw_dir="/Users/x"))
    [path] = [a for a in mail_images.resident_cmd(["shrink"]) if a.startswith("PATH=")]
    assert path == "PATH=" + mail_mediator._resident_path("/Users/x")


def _named(tmp_path, monkeypatch, lead):
    """A Mac whose service file names `lead`."""
    (tmp_path / "ld").mkdir()
    (tmp_path / "ld" / "org.ea-system.ea-mail-mediator.plist").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {"PATH": f"/x/.venv/bin:{lead}:{STANDARD}"}}))
    monkeypatch.setattr(launchd_labels, "PLIST_DIR", tmp_path / "ld")
    monkeypatch.setattr(rp.sys, "platform", "darwin")


def test_the_folder_is_named_only_while_a_python3_is_in_it(tmp_path, monkeypatch, capsys):
    lead = tmp_path / "filled"
    _named(tmp_path, monkeypatch, lead)
    assert rp.service_dir() == str(lead)
    assert rp.installed_dir() == "" and rp.with_installed("/bin") == "/bin"
    _python(lead / "python3")
    assert rp.installed_dir() == str(lead) and rp.with_installed("/bin") == f"{lead}:/bin"
    # what the scripts run
    monkeypatch.setattr(sys, "argv", ["resident_python.py", "--installed"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    runpy.run_path(str(ROOT / "preprocessor" / "resident_python.py"), run_name="__main__")
    assert capsys.readouterr().out == f"{lead}\n"


@pytest.mark.parametrize("damage", [lambda whole: whole[:whole.index(b"PATH")], lambda whole: b"", None])
def test_a_service_file_nobody_can_read_names_no_folder(tmp_path, monkeypatch, damage):
    """Cut short, empty or missing: the callers keep their own PATH."""
    _named(tmp_path, monkeypatch, _python(tmp_path / "filled" / "python3").parent)
    [plist] = (tmp_path / "ld").iterdir()
    assert rp.installed_dir()
    if damage:
        plist.write_bytes(damage(plist.read_bytes()))
    else:
        plist.unlink()
    assert rp.installed_dir() == "" and rp.with_installed("/bin") == "/bin"


def test_a_folder_that_is_also_a_standard_one_is_still_named(tmp_path, monkeypatch):
    _named(tmp_path, monkeypatch, "/usr/local/bin")
    assert rp.service_dir() == "/usr/local/bin"


def test_the_program_finds_its_neighbour_when_it_runs_isolated():
    program = str(ROOT / "preprocessor" / "resident_python.py")
    code = ("import runpy, sys; sys.platform = 'darwin'; sys.argv = ['x', '--installed']; "
            f"runpy.run_path({program!r}, run_name='__main__'); assert 'launchd_labels' in sys.modules")
    r = subprocess.run([sys.executable, "-I", "-c", code], cwd="/", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("system", ["darwin", "linux"])
def test_what_the_bot_starts_as_the_assistant_takes_the_same_python(tmp_path, monkeypatch, system):
    """A plugin's card, a plugin's tests and the publish step."""
    import plugin_cards
    import plugin_install
    import publish_gate
    lead = _python(tmp_path / "filled" / "python3").parent
    _named(tmp_path, monkeypatch, lead)
    monkeypatch.setattr(rp.sys, "platform", system)
    home = tmp_path / "eabot"
    monkeypatch.setattr(rp.pwd, "getpwnam", lambda n: SimpleNamespace(pw_dir=str(home)))
    standard = "/usr/local/bin:/usr/bin:/bin"
    mac = system == "darwin"
    python = f"{lead}/python3" if mac else "/usr/bin/python3"
    path = f"PATH={lead}:{standard}" if mac else f"PATH={standard}"

    assert plugin_cards.resident_python(home, home / "ea-system") == python
    seen = []
    plugin = SimpleNamespace(name="demo", zone="agent", dir=tmp_path, manifest={}, entry={})
    spec = {"id": "note", "title": "Note", "approve": {"command": ["python3", "{plugin_dir}/x.py"], "user": "resident"}}
    plugin_cards.execute(plugin, spec, {}, "approve", resident_home=home,
                         runner=lambda argv, **kw: seen.append(argv) or (0, '{"ok": true}', ""))
    assert path in seen[0] and python in seen[0]

    monkeypatch.setattr(plugin_install, "_runs_as_resident", lambda zone: True)
    argv, _ = plugin_install.suite_command(tmp_path, tmp_path, "agent")
    assert path in argv and python in argv

    argv = publish_gate.resident_argv("site", ["preview"], tree=tmp_path, home=home, ea_dir="/e")
    assert path in argv and argv[argv.index("-E") - 1] == python

    # an environment of the assistant's own still comes first
    own = _python(home / ".local" / "venv" / "bin" / "python3")
    assert plugin_cards.resident_python(home, home / "ea-system") == str(own)
    assert plugin_install._resident_python() == str(own)


def test_the_standard_folders_are_those_the_script_writes():
    [line] = re.findall(r'^PATH_LIST="(.*)"$', SCRIPT.read_text(), re.M)
    assert line == "$REPO_DIR/.venv/bin:${PY_DIR:+$PY_DIR:}" + ":".join(rp.STANDARD_DIRS)
