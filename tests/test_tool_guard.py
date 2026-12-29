"""No test reaches the host's crontab, systemctl, pip or root sudo, even
when its stubs vanish (tests/live_paths/guard, tests/live_paths/_tool_guard.py,
tests/host_tools.py).

A test ran the real setup with stub crontab, systemctl and pip first on
PATH and the host's directories after them; its sandbox was removed while
it ran and the setup wrote the owner's real crontab. Here every "host
tool" is a fake one in a directory of the test's own that leaves a mark
when it runs, so nothing on the host is touched however a check fails.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import host_tools  # noqa: E402
import run_wall  # noqa: E402

MARK = "#!/bin/sh\necho \"$0 $*\" >> \"$HOST_MARKS\"\nexit 0\n"


def _fake_host(root: Path, *names: str) -> Path:
    """A directory standing for /usr/bin: each tool leaves a mark."""
    d = root / "host-bin"
    d.mkdir(parents=True)
    for name in names:
        (d / name).write_text(MARK)
        (d / name).chmod(0o755)
    return d


def test_a_vanished_stub_lands_on_the_guard_never_on_the_host(tmp_path, monkeypatch):
    """stub_path: the stubs, the guard, the host. With the stubs gone
    mid-run, a write lands on the guard, which refuses. (The static guard:
    it has an entry for every guarded tool, whatever this host has.)"""
    monkeypatch.delenv("WALL_TOOL_GUARD", raising=False)
    host = _fake_host(tmp_path, "crontab", "systemctl", "sudo", "pip")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "crontab").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "crontab").chmod(0o755)
    marks = tmp_path / "marks"
    env = {"PATH": host_tools.stub_path(stubs, base=f"{host}:/usr/bin:/bin"), "HOST_MARKS": str(marks)}
    script = (f'rm -rf "{stubs}"; echo x | crontab -; echo crontab=$?; systemctl --user daemon-reload; '
              'echo systemctl=$?; sudo -n true; echo sudo=$?; pip install x; echo pip=$?')
    r = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert "crontab=126" in r.stdout and "systemctl=126" in r.stdout, r.stdout + r.stderr
    assert "sudo=126" in r.stdout and "pip=126" in r.stdout, r.stdout + r.stderr
    assert not marks.exists(), "a host tool ran"


def test_a_toolbox_holds_no_host_directory(tmp_path, monkeypatch):
    """toolbox: the test's own tools and the guard. With its directory
    gone, nothing is found and the guard refuses the rest. (The static
    guard, as above: the wall's has an entry only for a tool this host
    has, and a host with no crontab answers "not found" anyway.)"""
    monkeypatch.delenv("WALL_TOOL_GUARD", raising=False)
    path = host_tools.toolbox(tmp_path, {"crontab": "#!/bin/sh\nexit 0\n"}, ("sh", "rm", "echo"))
    dirs = path.split(os.pathsep)
    assert dirs[0] == str(tmp_path / "tools") and len(dirs) == 2
    assert not any(os.path.isfile(os.path.join(d, "python3")) for d in dirs)
    r = subprocess.run([str(tmp_path / "tools" / "sh"), "-c",
                        f'rm -rf "{tmp_path / "tools"}"; echo x | crontab -; echo crontab=$?; ls; echo ls=$?'],
                       env={"PATH": path}, capture_output=True, text=True, timeout=60)
    assert "crontab=126" in r.stdout and "ls=127" in r.stdout, r.stdout + r.stderr
    stub = host_tools.python_stub("/no/such/python3")
    assert 'if [ "$1" = -m ] && [ "$2" = pip ]; then exit 0; fi' in stub


CHILD = r"""
import json, os, subprocess, sys
host, stubs, guard, resident = sys.argv[1:5]
out = {}
def run(key, argv, path=None):
    env = dict(os.environ, PATH=path) if path else None
    try:
        r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        out[key] = r.returncode
    except PermissionError as e:
        out[key] = "refused"
run("absolute", [os.path.join(host, "crontab"), "-l"])
run("by_name", ["crontab", "-"], path=f"{stubs}:{host}")
run("stub_first", ["/bin/sh", "-c", "true"], path=f"{stubs}:{host}")
run("guarded", ["/bin/sh", "-c", "true"], path=f"{stubs}:{guard}:{host}")
run("pip", [sys.executable, "-m", "pip", "install", "nothing-here"])
run("pip_flags", [sys.executable, "-E", "-s", "-m", "pip", "download", "nothing-here"])
box = os.environ["TMPDIR"]
run("pip_out_of_box", [sys.executable, "-E", "-m", "pip", "install", "--no-index",
                       "--target", "/var/tmp/not-the-box", "nothing-here"])
run("pip_in_box", [sys.executable, "-E", "-m", "pip", "download", "--isolated", "--no-cache-dir",
                   "--no-deps", "--no-index", "--dest", os.path.join(box, "dl"), "nothing-here"])
run("root_sudo", [os.path.join(host, "sudo"), "-n", "true"])
run("resident_sudo", [os.path.join(host, "sudo"), "-n", "-u", resident, "true"])
script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "reset.sh")
run("reset_unstubbed", ["bash", script], path=f"{guard}:{host}:/usr/bin:/bin")
run("reset_syntax", ["bash", "-n", script], path=f"{guard}:{host}:/usr/bin:/bin")
run("reset_stubbed", ["bash", script], path=f"{sys.argv[5]}:{guard}:/usr/bin:/bin")
print(json.dumps(out))
"""


def test_the_hook_refuses_a_host_tool_and_a_path_that_reaches_one(tmp_path):
    """In a process the wall starts: a host tool by path or by name, pip
    install (interpreter flags before -m or not), root sudo and a test's
    child PATH with a host tool before the guard are refused and logged;
    the guarded PATH, the resident's sudo and a pip that writes and reads
    only in the test's temporary directory pass."""
    host = _fake_host(tmp_path, "crontab", "sudo")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "echo").write_text("#!/bin/sh\nexit 0\n")
    # the child runs as a test of a repository rooted at tmp_path
    (tmp_path / "repo" / "tests").mkdir(parents=True)
    child = tmp_path / "repo" / "tests" / "child.py"
    child.write_text(CHILD)
    # a repository script that sets PATH afresh for what it runs as the resident
    (tmp_path / "repo" / "reset.sh").write_text(
        '#!/bin/bash\nsudo -n -u the-resident env PATH="/usr/bin:/bin" crontab -l\n')
    no_resident = Path(host_tools.no_resident_path(tmp_path / "sandbox").split(os.pathsep)[0])
    log = tmp_path / "sandbox" / "live-paths"
    (tmp_path / "sandbox").mkdir(exist_ok=True)
    marks = tmp_path / "marks"
    guard = str(host_tools.GUARD)
    env = {k: v for k, v in os.environ.items() if not k.startswith("WALL_")}
    env.update(PYTHONPATH=str(TESTS / "live_paths"), WALL_TOOL_GUARD=guard, WALL_LIVE_LOG=str(log),
               TMPDIR=str(tmp_path / "sandbox"),
               WALL_LIVE_REPO=str(tmp_path / "repo"), HOST_MARKS=str(marks),
               PATH=os.pathsep.join([guard, os.environ.get("PATH", "/usr/bin:/bin")]))
    r = subprocess.run([sys.executable, str(child), str(host), str(stubs), guard, "the-resident",
                        str(no_resident)],
                       env=dict(env, EA_RESIDENT_USER="the-resident"),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    for key in ("absolute", "by_name", "stub_first", "pip", "pip_flags", "pip_out_of_box", "root_sudo",
                "reset_unstubbed"):
        assert got[key] == "refused", (key, got)
    assert got["guarded"] == 0 and got["resident_sudo"] == 0 and got["reset_syntax"] == 0, got
    assert got["pip_in_box"] not in ("refused", 0), "pip ran, offline, and found nothing to fetch"
    assert got["reset_stubbed"] == 1, "the test's own sudo ran, and nothing past it"
    assert marks.read_text().split() == [str(host / "sudo"), "-n", "-u", "the-resident", "true"]
    recs = [json.loads(ln) for f in log.glob("*.jsonl") for ln in f.read_text().splitlines()]
    assert len(recs) == 8 and all(rec["event"] == "tool" for rec in recs)
    assert any(rec["stack"] and rec["stack"][0].startswith("tests/child.py") for rec in recs)


@pytest.mark.skipif(not host_tools.host_tool("sudo"), reason="no sudo on this host")
def test_a_file_that_runs_a_host_tool_fails_the_wall_named(tmp_path):
    """The wall's own guard is first on every file's PATH: a file whose
    run reaches root sudo fails, the tool named in its line."""
    f = tmp_path / "test_reaches_root.py"
    f.write_text("import subprocess\n\n\ndef test_it():\n"
                 "    subprocess.run(['sudo', '-n', 'true'], capture_output=True)\n")
    ok, label, out = run_wall.check_file(f)
    assert not ok and "host tool(s) a test must stub: sudo -n true" in label, label
    shutil.rmtree(tmp_path, ignore_errors=True)


# The repository's scripts that set PATH afresh, each for the commands it
# runs as another user: the resident (`sudo -u ea-bot env PATH=...`) or,
# from a root install step, the owner (`sudo -u <owner> env -i ... PATH=`,
# `runuser -u <owner> -- env -i ... PATH=`). A test runs one only through
# host_tools.no_resident_path, whose sudo runs nothing; the wall refuses
# any other run (runuser does nothing for a user who is not root). A new
# one is reviewed here.
RESETTING = {"run-plugin.sh", "scripts/ea-resident-inner.sh", "scripts/ea-bot-shell.sh",
             "deploy/enable-deck-builder.sh", "deploy/enable-mail-mediation.sh",
             "deploy/enable-codex.sh", "deploy/harden-permissions.sh",
             "deploy/install-overleaf-token.sh", "deploy/macos/install-services.sh",
             "deploy/enable-graph-gate.sh", "deploy/macos/graph-gate.sh",
             # As the owner: the gateway's own status verb.
             "deploy/macos/tool-gateway.sh",
             "deploy/apply-host.sh", "deploy/apply-host-macos.sh",
             # It prints the PDF reader's wrapper, which starts the child with env -i.
             "deploy/macos/mediator-sandbox.sh"}


def _resetting(root) -> set:
    """The repository's scripts at `root` that set PATH afresh: its own
    files only (tests/repo_files.py), never a copy in another worktree or
    an ignored folder of a developer's checkout."""
    sys.path.insert(0, str(TESTS / "live_paths"))
    import _tool_guard
    import repo_files
    return {p.relative_to(root).as_posix() for p in repo_files.files("*.sh", root=root)
            if not set(p.relative_to(root).parts) & {"tests", "node_modules", ".git"}
            and _tool_guard.resets_path(str(p))}


def test_the_scripts_that_set_path_afresh_are_the_reviewed_ones():
    found = _resetting(TESTS.parent)
    assert found == RESETTING, ("a script that sets PATH afresh: run it from a test only through "
                                f"host_tools.no_resident_path, and list it here: {sorted(found ^ RESETTING)}")


@pytest.mark.parametrize("with_git", [True, False])
def test_the_scan_counts_no_script_of_another_worktree_or_an_ignored_folder(tmp_path, with_git):
    """A developer's checkout holds other worktrees (.claude/worktrees/<name>)
    and ignored folders (docs/_local) with copies of the scripts: the scan
    counts the repository's own script alone, with git and without it (the
    Docker image and a tarball install have no .git)."""
    fresh = "#!/bin/sh\nexport PATH=/usr/bin:/bin\n"
    root = tmp_path / "checkout"
    (root / "deploy").mkdir(parents=True)
    (root / "deploy" / "own.sh").write_text(fresh)
    (root / ".gitignore").write_text(".claude/*\ndocs/_local/\n")
    other = root / ".claude" / "worktrees" / "x"
    (other / "deploy").mkdir(parents=True)
    (other / "deploy" / "y.sh").write_text(fresh)
    (other / ".git").write_text("gitdir: /nowhere/.git/worktrees/x\n")  # a worktree's own .git file
    (root / "docs" / "_local").mkdir(parents=True)
    (root / "docs" / "_local" / "z.sh").write_text(fresh)
    nested = root / "vendor" / "lib"  # a nested repository, not ignored
    nested.mkdir(parents=True)
    (nested / "w.sh").write_text(fresh)
    if with_git and not shutil.which("git"):
        pytest.skip("no git on this host")
    if shutil.which("git"):
        subprocess.run(["git", "-C", str(nested), "init", "-q"], check=True)
    else:
        (nested / ".git").mkdir()
    if with_git:
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", ".gitignore", "deploy/own.sh"], check=True)
        subprocess.run([*git, "commit", "-qm", "own"], check=True)
    assert _resetting(root) == {"deploy/own.sh"}


def _guard_module():
    sys.path.insert(0, str(TESTS / "live_paths"))
    import _tool_guard
    return _tool_guard


@pytest.mark.parametrize("argv,words", [
    (["python3", "-m", "pip", "install", "x"], ["install", "x"]),
    (["python3", "-E", "-I", "-m", "pip", "install", "x"], ["install", "x"]),
    (["python3", "-Em", "pip", "install", "x"], ["install", "x"]),
    (["python3", "-Impip", "download", "x"], ["download", "x"]),
    (["python3", "-mpip", "install", "x"], ["install", "x"]),
    (["python3", "-X", "dev", "-m", "pip", "install", "x"], ["install", "x"]),
    (["python3", "-Xdev", "-W", "ignore", "-m", "pip", "install", "x"], ["install", "x"]),
    (["python3", "-EsXdev", "-m", "pip.__main__", "install"], ["install"]),
    (["python3", "--check-hash-based-pycs", "never", "-m", "pip", "install"], ["install"]),
    (["python3", "-m", "pipx", "install", "x"], None),
    (["python3", "-c", "import pip"], None),
    (["python3", "-Ec", "-m pip install"], None),
    (["python3", "script.py", "-m", "pip"], None),
])
def test_pip_is_seen_behind_any_interpreter_option(argv, words):
    assert _guard_module().pip_args(argv) == words


def test_a_sandboxed_pip_writes_and_reads_only_in_the_box_and_reads_no_configuration(tmp_path):
    g = _guard_module()
    box = str(tmp_path) + os.sep
    inside = lambda p: os.path.realpath(p).startswith(box)  # noqa: E731
    dl, idx = str(tmp_path / "dl"), (tmp_path / "idx").as_uri()
    req = tmp_path / "req.txt"
    req.write_text("made-up-client==1.0 --hash=sha256:" + "a" * 64 + "\n")
    base = ["download", "--isolated", "--no-cache-dir", "--dest", dl, "--index-url", idx, "-r", str(req)]
    assert g.sandboxed_pip(base, inside)
    assert g.sandboxed_pip(["install", "--isolated", "--no-cache-dir", "--no-index", "--target", dl,
                            str(tmp_path / "a.whl")], inside)
    assert g.sandboxed_pip(["install", "--isolated", "--no-cache-dir", "--no-index", f"-t{dl}"], inside)
    refused = [
        [w for w in base if w != "--isolated"],                                      # pip's config applies
        [w for w in base if w != "--no-cache-dir"],                                  # the user's cache
        base[:-2] + ["--cache-dir", "/var/tmp/not-the-box"],
        ["download", "--isolated", "--no-cache-dir", "--no-index", "--dest", dl, "-fhttps://example.invalid/"],
        ["download", "--isolated", "--no-cache-dir", "--no-index", "--dest", dl,
         "-ihttps://example.invalid/simple"],
        ["download", "--isolated", "--no-cache-dir", "--no-index", "--dest", dl,
         "--find-links=https://example.invalid/"],
        ["download", "--isolated", "--no-cache-dir", "--dest", dl, "--index-url", idx,
         "--extra-index-url", "https://example.invalid/simple"],
        ["download", "--isolated", "--no-cache-dir", "--dest", "/var/tmp/not-the-box", "--no-index"],
        ["install", "--isolated", "--no-cache-dir", "--no-index", "--user", "x"],
        ["install", "--isolated", "--no-cache-dir", "--no-index", "--target", dl, "-e", "."],
        ["install", "--isolated", "--no-cache-dir", "--no-index", "--target", dl, "-qe", "."],
        ["install", "--isolated", "--no-cache-dir", "--no-index", "--target", dl,
         "https://example.invalid/made_up_client-1.0-py3-none-any.whl"],
        ["download", "--isolated", "--no-cache-dir", "--no-index", "--dest", dl, "--log", "/var/tmp/pip.log"],
        ["uninstall", "--isolated", "x"],
    ]
    for words in refused:
        assert not g.sandboxed_pip(words, inside), words
    # a requirement file outside the box, or one that names an index, a URL or an include
    outside_req = ["download", "--isolated", "--no-cache-dir", "--dest", dl, "--index-url", idx,
                   "-r", "/var/tmp/req.txt"]
    assert not g.sandboxed_pip(outside_req, inside)
    for text in ("--index-url https://example.invalid/simple\nmade-up-client==1.0\n",
                 "made-up-client @ https://example.invalid/a.whl\n", "-r /var/tmp/more.txt\n",
                 "made-up-client==1.0 --extra-index-url https://example.invalid/\n",
                 "./made_up_client-1.0-py3-none-any.whl\n"):
        req.write_text(text)
        assert not g.sandboxed_pip(base, inside), text


def test_the_static_guard_has_an_entry_for_every_guarded_tool():
    sys.path.insert(0, str(TESTS / "live_paths"))
    import _tool_guard
    missing = [t for t in _tool_guard.TOOLS if not (host_tools.GUARD / t).is_file()]
    assert not missing, missing
    assert "systemctl" in _tool_guard.TOOLS and "tailscale" in _tool_guard.TOOLS


def _guard(tool, *args, reads=False):
    env = {"PATH": os.pathsep.join([str(host_tools.GUARD), "/usr/bin", "/bin"])}
    if reads:
        env["WALL_GUARD_READS"] = "1"
    return subprocess.run(["/bin/sh", str(host_tools.GUARD / tool), *args], env=env,
                          capture_output=True, text=True, timeout=30)


def test_the_guard_refuses_tailscale_and_systemctl_and_answers_a_read_as_a_clean_host():
    for tool, args in (("tailscale", ("up",)), ("tailscale", ("serve", "--bg", "8080")),
                       ("systemctl", ("restart", "x.service"))):
        for reads in (False, True):
            r = _guard(tool, *args, reads=reads)
            assert r.returncode == 126 and "not for tests" in r.stderr, (tool, args, reads, r.stderr)
    assert _guard("tailscale", "status", "--json").returncode == 126
    for args in (("status", "--json"), ("ip", "-4"), ("serve", "status", "--json")):
        r = _guard("tailscale", *args, reads=True)
        assert r.returncode == 1 and "tailscaled" in r.stderr, (args, r.stderr)
    r = _guard("systemctl", "show", "tailscaled.service", "-p", "MainPID", reads=True)
    assert r.returncode == 0 and r.stdout.strip() == "0"


def test_the_hook_refuses_the_host_systemctl_and_tailscale_by_path(tmp_path):
    host = _fake_host(tmp_path, "systemctl", "tailscale")
    (tmp_path / "sandbox").mkdir()
    log = tmp_path / "sandbox" / "live-paths"
    marks = tmp_path / "marks"
    guard = str(host_tools.GUARD)
    code = ("import subprocess, sys, json\n"
            "out = {}\n"
            "for tool in ('systemctl', 'tailscale'):\n"
            "    try:\n"
            "        subprocess.run([sys.argv[1] + '/' + tool, 'show'], capture_output=True)\n"
            "        out[tool] = 'ran'\n"
            "    except PermissionError:\n"
            "        out[tool] = 'refused'\n"
            "print(json.dumps(out))\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WALL_")}
    env.update(PYTHONPATH=str(TESTS / "live_paths"), WALL_TOOL_GUARD=guard, WALL_LIVE_LOG=str(log),
               WALL_LIVE_REPO=str(tmp_path / "repo"), HOST_MARKS=str(marks),
               TMPDIR=str(tmp_path / "sandbox"),
               PATH=os.pathsep.join([guard, "/usr/bin", "/bin"]))
    r = subprocess.run([sys.executable, "-c", code, str(host)], env=env, capture_output=True,
                       text=True, timeout=60)
    assert json.loads(r.stdout) == {"systemctl": "refused", "tailscale": "refused"}, r.stderr
    assert not marks.exists(), "a host tool ran"


def test_the_tailnet_source_file_loaded_by_path_gets_the_stand_in_readers():
    """A script that loads the module from its file under a name of its own
    (the doctor does) reads no host daemon and no systemd unit."""
    import importlib.util
    src = TESTS.parent / "botcore" / "botcore" / "chat" / "tailnet_source.py"
    spec = importlib.util.spec_from_file_location("_tailnet_source_by_path_test", src)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.read_facts() == (None, "no daemon in tests")
    assert mod.unit_show("tailscaled.service", ("MainPID",)) is None
    assert mod.daemon_main_pids() == frozenset()
    assert set(mod._REAL) >= {"read_facts", "unit_show", "daemon_main_pids"}


def test_the_hook_refuses_a_host_tool_whose_file_name_is_capitalised(tmp_path):
    """The Mac app's CLI is `Tailscale`: macOS file names are case-insensitive."""
    d = tmp_path / "app"
    d.mkdir()
    (d / "Tailscale").write_text(MARK)
    (d / "Tailscale").chmod(0o755)
    (tmp_path / "sandbox").mkdir()
    marks = tmp_path / "marks"
    guard = str(host_tools.GUARD)
    code = ("import subprocess, sys\n"
            "try:\n"
            "    subprocess.run([sys.argv[1] + '/Tailscale', 'status'], capture_output=True)\n"
            "    print('ran')\n"
            "except PermissionError:\n"
            "    print('refused')\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WALL_")}
    env.update(PYTHONPATH=str(TESTS / "live_paths"), WALL_TOOL_GUARD=guard,
               WALL_LIVE_LOG=str(tmp_path / "sandbox" / "live-paths"), WALL_LIVE_REPO=str(tmp_path / "repo"),
               HOST_MARKS=str(marks), TMPDIR=str(tmp_path / "sandbox"),
               PATH=os.pathsep.join([guard, "/usr/bin", "/bin"]))
    r = subprocess.run([sys.executable, "-c", code, str(d)], env=env, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "refused", r.stderr
    assert not marks.exists(), "a host tool ran"


@pytest.mark.parametrize("python", [sys.executable, "/usr/bin/python3"])
def test_a_shell_scripts_own_pip_installs_nothing(python):
    """`python3 -m pip install` inside a shell script is out of the hook's
    sight; pip's settings in every test's environment refuse it."""
    if not os.path.exists(python) or subprocess.run([python, "-m", "pip", "--version"], capture_output=True).returncode:
        pytest.skip("no pip in this interpreter")
    with tempfile.TemporaryDirectory() as tmp:
        for env in (dict(os.environ), run_wall.file_env(tmp)):
            r = subprocess.run(["sh", "-c", 'x="$1"; "$x" -m pip install nothing-here', "sh", python],
                               env=env, capture_output=True, text=True, timeout=60)
            assert r.returncode != 0
            assert "virtualenv" in r.stderr or "No matching distribution" in r.stderr, r.stderr
