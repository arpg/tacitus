"""The Graph gate on a Mac (#851): deploy/enable-graph-gate.sh with its Mac
parts, on a fake computer (graph_gate_fakes.py), the launcher and the
sandbox it starts the gate in, the check of who asks, and the audit's
lines. The last part pins that the same script does on Linux what it did
before it knew a Mac. Made-up values only.
"""
from __future__ import annotations

import ast
import base64
import importlib.util
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "scripts"))

import graph_gate as gate_mod  # noqa: E402
import pinned_packages  # noqa: E402
from graph_gate_fakes import SIGNED_IN, TOKEN, Host  # noqa: E402

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")

MACOS = ROOT / "deploy" / "macos"
UNIT = "/Library/LaunchDaemons/org.ea-system.ea-graph-gate.plist"
GATE_TOKEN = "/var/lib/ea-keys/.ea/auth/msal_token_cache.json"
MARKER = "/etc/ea-gate/enabled"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


launcher = _load("graph_gate_run_mac", MACOS / "graph-gate-run.py")
audit = _load("boundary_audit_mac_gate", ROOT / "scripts" / "boundary-audit.py")


@pytest.fixture
def mac(tmp_path):
    return Host(tmp_path, "Darwin")


def _at(calls: list[str], start: str) -> int:
    hits = [i for i, c in enumerate(calls) if c.startswith(start)]
    assert hits, f"no call starts with {start!r}: {calls}"
    return hits[0]


# -- the install --------------------------------------------------------------
def test_a_mac_gets_the_gate_and_the_owner_keeps_no_copy(mac):
    r = mac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The Graph gate holds the Microsoft sign-in." in r.stdout
    assert "service:    active" in r.stdout and "robin@example.test" in r.stdout
    assert not mac.token.exists() and mac.at(GATE_TOKEN).read_text() == TOKEN
    assert mac.at(MARKER).exists()
    calls = mac.calls()
    assert not [c for c in calls if c.startswith(("systemctl", "useradd"))]
    # The account and the tree first, then the copy, then the gate's start,
    # and the bot starts again last.
    order = [_at(calls, c) for c in (
        "dscl . -create /Users/ea-keys", "pip ", "load-check", "install -o ea-keys -g ea-keys -m 600 -- ./msal",
        "launchctl bootstrap system", "launchctl kickstart -k system/org.ea-system.ea-chat-bot")]
    assert order == sorted(order), calls
    assert "launchctl kickstart -k system/org.ea-system.ea-mail-mediator" not in calls   # no such job here
    # The code loads as the gate's user, never as root.
    assert calls[_at(calls, "load-check") - 1] == "as ea-keys: env"
    # A job that was switched off once starts only after `enable`.
    assert _at(calls, "launchctl enable system/org.ea-system.ea-graph-gate") < _at(calls, "launchctl bootstrap")


def test_the_owners_services_start_again_under_the_label_they_have(mac):
    mac.mark("mediator")
    (mac.root / "Library/LaunchDaemons/edu.colorado.ea-chat-bot.plist").write_text("")
    r = mac.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert [c for c in mac.calls() if "kickstart" in c] == [
        "launchctl kickstart -k system/org.ea-system.ea-mail-mediator",
        "launchctl kickstart -k system/edu.colorado.ea-chat-bot"]


def test_the_account_is_a_hidden_one_with_an_id_of_its_own(mac):
    mac.run()
    made = {f.name: f.read_text().strip() for f in (mac.state / "ds/Users/ea-keys").iterdir()}
    # 498 is a user's and 497 a group's on this fake Mac.
    assert made == {"UserShell": "/usr/bin/false", "RealName": "EA Graph gate", "UniqueID": "496",
                    "PrimaryGroupID": "496", "NFSHomeDirectory": str(mac.at("/var/lib/ea-keys")),
                    "IsHidden": "1", "Password": "*"}
    calls = mac.calls()
    assert "install -d -o ea-keys -g ea-keys -m 700 /var/lib/ea-keys /var/lib/ea-keys/.ea /var/lib/ea-keys/.ea/auth" in calls
    # A second run keeps the id.
    assert mac.run().returncode == 0
    assert (mac.state / "ds/Users/ea-keys/UniqueID").read_text().strip() == "496"


@pytest.mark.parametrize("uid, gid", [("0", "490"), ("501", "490"), ("490", "0"), ("490", "501")])
def test_an_account_with_roots_id_or_a_persons_is_refused(mac, uid, gid):
    for there, name, number in (("Users", "UniqueID", uid), ("Groups", "PrimaryGroupID", gid)):
        (mac.state / "ds" / there / "ea-keys").mkdir(parents=True)
        (mac.state / "ds" / there / "ea-keys" / name).write_text(number)
    r = mac.run()
    assert r.returncode == 1 and "it needs an id of its own below 500" in r.stdout
    assert not [c for c in mac.calls() if c.startswith("dscl")]
    _nothing_moved(mac)


def test_the_log_is_the_owners_to_read_by_his_own_rule(mac):
    """The main group of a person on a Mac holds every person, so the
    folder opens to no group and the owner gets a rule that only reads."""
    mac.run()
    calls = mac.calls()
    assert "install -d -o ea-keys -g ea-keys -m 700 /var/log/ea-gate" in calls
    rule = next(c for c in calls if c.startswith("chmod +a"))
    assert rule.startswith("chmod +a user:OWNER allow ") and rule.endswith("/var/log/ea-gate")
    granted = set(rule.split(" allow ")[1].split()[0].split(","))
    assert not granted & {"write", "append", "delete", "delete_child", "add_file", "add_subdirectory",
                          "writeattr", "writeextattr", "writesecurity", "chown"}
    assert "file_inherit" in granted
    # An older rule goes first, and the job's own output is root's alone.
    assert calls.index("chmod -N /var/log/ea-gate") < calls.index(rule)
    assert "install -o root -g wheel -m 600 /dev/null /var/log/ea-graph-gate.log" in calls


def test_the_tree_is_roots_and_its_packages_are_the_pinned_list(mac):
    mac.run()
    calls = mac.calls()
    pip = next(c for c in calls if c.startswith("pip "))
    for word in ("--require-hashes", "--no-deps", "--only-binary :all:", "--isolated", "--no-cache-dir",
                 "graph-gate-packages.txt"):
        assert word in pip, word
    last = max(i for i, c in enumerate(calls) if c == "chown -R root:wheel /opt/ea-gate.new.X")
    assert last > calls.index(pip) and _at(calls, "load-check") > last
    assert json.loads(next(mac.at("/opt/ea-gate").glob(".packages*.json")).read_text())
    assert [p.name for p in mac.at("/opt").iterdir()] == ["ea-gate"]


def test_the_service_is_a_root_owned_file_that_runs_the_launcher(mac):
    mac.run()
    job = plistlib.loads(mac.at(UNIT).read_bytes())
    assert job["Label"] == "org.ea-system.ea-graph-gate" and job["KeepAlive"] and job["RunAtLoad"]
    assert job["ProgramArguments"][1:] == ["-I", str(mac.at("/opt/ea-gate/deploy/macos/graph-gate-run.py"))]
    assert "EnvironmentVariables" not in job
    calls = mac.calls()
    assert f"chown root:wheel {UNIT}.tmp" in calls and f"chmod 644 {UNIT}.tmp" in calls


# -- what goes wrong ------------------------------------------------------------
def _nothing_moved(mac):
    assert mac.token.read_text() == TOKEN
    assert not mac.at(MARKER).exists() and not mac.at(GATE_TOKEN).exists()


def test_a_gate_that_does_not_answer_leaves_the_owners_sign_in(mac):
    mac.mark("no-start")
    mac.at("/var/log/ea-graph-gate.log").write_text("the gate's last words\n")
    r = mac.run()
    assert "the gate's last words" in r.stdout
    assert r.returncode == 1 and "Your token files are as they were." in r.stdout
    _nothing_moved(mac)
    assert not (mac.state / "loaded").exists(), "the job is off again"


@pytest.mark.parametrize("says", [{"signed_in": False}, {"why": "made up"}], ids=["no sign-in", "no renewal"])
def test_a_gate_with_no_working_sign_in_leaves_the_owners_sign_in(mac, says):
    mac.info(dict(SIGNED_IN, **says))
    r = mac.run()
    assert r.returncode == 1
    _nothing_moved(mac)


@pytest.mark.parametrize("mark,words", [
    ("no-packages", "Could not install the gate's packages. Your sign-in is where it was."),
    ("no-load", "The gate's code does not load on this Mac. Your sign-in is where it was."),
    ("package-link", "A package holds a link; the gate does not install it."),
])
def test_a_tree_that_is_not_whole_is_not_put_in_place(mac, mark, words):
    mac.mark(mark)
    r = mac.run()
    assert r.returncode == 1 and words in r.stdout
    _nothing_moved(mac)
    assert not list(mac.at("/opt").iterdir())


@pytest.mark.parametrize("mark,words", [
    ("machine-intel", "needs a Mac with Apple silicon"),
    ("no-python", "Install the Command Line Tools with xcode-select --install"),
    ("python-writable", "can be changed by a user other than root"),
])
def test_a_mac_that_cannot_hold_the_gate_is_told_so_before_any_change(mac, mark, words):
    mac.mark(mark)
    r = mac.run()
    assert r.returncode == 1 and words in r.stdout and "Nothing was changed." in r.stdout
    assert mac.calls() == []
    _nothing_moved(mac)


@pytest.mark.parametrize("persons", ["python3", "python3.real"])
def test_a_python_that_is_a_persons_is_refused(mac, persons):
    """The file itself, and the file a link leads to."""
    real = mac.python.with_name("python3.real")
    mac.python.rename(real)
    mac.python.symlink_to(real)
    mac.persons(mac.python if persons == "python3" else real.resolve())
    r = mac.run()
    assert r.returncode == 1 and "can be changed by a user other than root" in r.stdout
    assert mac.calls() == []


def test_the_mac_parts_run_macoss_own_tools_only():
    """sudo on a Mac keeps the PATH of the person who runs it."""
    lines = [line for line in (MACOS / "graph-gate.sh").read_text().splitlines()
             if line and not line.startswith("#")]
    assert lines[:2] == ["PATH=/usr/bin:/bin:/usr/sbin:/sbin", "export PATH"]
    assert [line for line in lines if re.search(r"(^|export )PATH=", line)] == lines[:1]


def test_another_python_version_is_named_and_the_way_back_works(mac):
    """The package list is for one Python version. pip would end with an
    error of its own that reads as a network one."""
    script = (MACOS / "graph-gate.sh").read_text()
    version = re.search(r"^PY_FOR=(\S+)$", script, re.M).group(1)
    assert f"({version})" in (MACOS / "graph-gate-packages.txt").read_text()
    assert f"({version})" in (ROOT / "docs" / "security-model.md").read_text()
    assert mac.run().returncode == 0
    mac.python_version("3.12")
    for args in ((), ("--update",)):
        r = mac.run(*args)
        assert r.returncode == 1 and "is 3.12, and this version of the gate needs 3.9" in r.stdout
        assert "enable-graph-gate.sh --rollback" in r.stdout and mac.calls() == []
    assert mac.run("--rollback").returncode == 0 and mac.token.read_text() == TOKEN


def test_no_sign_in_file_changes_nothing(mac):
    mac.token.unlink()
    r = mac.run()
    assert r.returncode == 1 and "nothing was changed" in r.stdout
    assert [c for c in mac.calls() if not c.startswith("as OWNER: git")] == []


# -- the options ----------------------------------------------------------------
def test_the_settings_stay_through_an_update_and_a_repair(mac):
    env = mac.at("/etc/ea-gate/gate.env")
    assert mac.run("--enforce").returncode == 0
    assert mac.run("--pass-hours", "3").returncode == 0
    assert mac.run("--chat-sign-in", "off").returncode == 0
    for args in ((), ("--update",)):
        assert mac.run(*args).returncode == 0
        text = env.read_text()
        assert "EA_GATE_MODE=enforce\n" in text and "EA_GATE_PASS_HOURS=3\n" in text
        assert "EA_GATE_CHAT_SIGNIN=off\n" in text
    assert mac.run("--observe").returncode == 0
    assert "EA_GATE_MODE=observe\n" in env.read_text()


def test_an_update_that_does_not_load_leaves_the_running_gate(mac):
    mac.run()
    before = (mac.at("/opt/ea-gate") / "COMMIT").read_text()
    (mac.code / "preprocessor" / "graph_gate.py").write_text("# another\n")
    mac.commit("another")
    mac.mark("no-load")
    r = mac.run("--update")
    assert r.returncode == 1 and (mac.state / "loaded").exists()
    assert (mac.at("/opt/ea-gate") / "COMMIT").read_text() == before
    mac.unmark("no-load")
    assert mac.run("--update").returncode == 0
    assert (mac.at("/opt/ea-gate") / "COMMIT").read_text() != before


def _gate_text(host) -> str:
    return (host.at("/opt/ea-gate") / "preprocessor" / "graph_gate.py").read_text()


def _commit(host, text: str) -> str:
    (host.code / "preprocessor" / "graph_gate.py").write_text(text)
    host.commit(text.strip("# \n"))
    return host.head()


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
@pytest.mark.parametrize("held_by", ["the checkout", "the updater"])
def test_an_update_installs_the_live_version(tmp_path, system, held_by):
    """The live release is another commit than the checkout's HEAD: the gate
    is the release's, also when only the updater has that commit. The
    checkout's own is installed only when the owner asks for it."""
    host = Host(tmp_path, system)
    first = host.head()
    live = _commit(host, "# the live one\n")
    if held_by == "the updater":
        host.history()
        subprocess.run(["git", "reset", "-q", "--hard", first], cwd=host.code, check=True, capture_output=True)
        subprocess.run(["git", "reflog", "expire", "--expire=now", "--all"], cwd=host.code, check=True)
        subprocess.run(["git", "gc", "-q", "--prune=now"], cwd=host.code, check=True, capture_output=True)
    else:
        _commit(host, "# a newer one\n")
    host.release(live)
    for args in ((), ("--update",)):
        r = host.run(*args)
        assert r.returncode == 0, r.stdout + r.stderr
        assert _gate_text(host) == "# the live one\n"
        assert (host.at("/opt/ea-gate") / "COMMIT").read_text().strip() == live
    assert "The gate runs the gate and list of the installed release." in r.stdout
    r = host.run("--update", "--from-checkout")
    assert r.returncode == 0, r.stdout + r.stderr
    assert (host.at("/opt/ea-gate") / "COMMIT").read_text().strip() == host.head() != live
    assert "The gate runs the repo's gate and list." in r.stdout


@pytest.mark.parametrize("already", [False, True])
def test_an_update_takes_the_release_the_layout_step_leaves(tmp_path, already):
    """A tree written under umask 002, moved into the release layout, and a
    release in that layout which a run by hand left open to a group."""
    import pwd

    from scripts import update
    pc = Host(tmp_path, "Linux")
    assert pc.run().returncode == 0
    live, me = pc.at("/opt/ea-system"), pwd.getpwuid(os.getuid()).pw_name
    live.mkdir()
    pc.at("/opt").chmod(0o755)
    (live / ".deployed-commit").write_text(pc.head() + "\n")
    if already:
        update.layout(live, me, private=tmp_path)
    (live / ".deployed-commit").chmod(0o664)
    assert not already or pc.run("--update").returncode == 1
    update.layout(live, me, private=tmp_path)
    r = pc.run("--update")
    assert r.returncode == 0 and "of the installed release." in r.stdout, r.stdout + r.stderr


def test_an_update_with_a_plain_live_tree_installs_the_checkouts_commit(tmp_path):
    pc = Host(tmp_path, "Linux")
    live = pc.at("/opt/ea-system")
    live.mkdir()
    (live / ".deployed-commit").write_text("abcdef0\n")
    assert pc.run().returncode == 0
    new = _commit(pc, "# another\n")
    assert pc.run("--update").returncode == 0
    assert (pc.at("/opt/ea-gate") / "COMMIT").read_text().strip() == new
    r = pc.run("--update", "--from-check")
    assert r.returncode == 1 and "--from-checkout or nothing" in r.stdout and pc.calls() == []


@pytest.mark.parametrize("spoil", ["no file", "a link", "not a commit", "short", "another user's",
                                   "unknown commit", "dangling",
                                   *(f"{what} {mode}" for what in ("file", "release", "releases", "opt")
                                     for mode in ("775", "757"))])
def test_a_live_version_that_cannot_be_read_or_trusted_changes_nothing(tmp_path, spoil):
    pc = Host(tmp_path, "Linux")
    assert pc.run().returncode == 0
    before = pc.head()
    tree = pc.release(_commit(pc, "# the live one\n"))
    named = tree / ".deployed-commit"
    if spoil == "no file":
        named.unlink()
    elif spoil == "a link":
        (tmp_path / "elsewhere").write_text(named.read_text())
        named.unlink()
        named.symlink_to(tmp_path / "elsewhere")
    elif spoil == "not a commit":
        named.write_text("HEAD\n")
    elif spoil == "short":
        named.write_text(named.read_text()[:6] + "\n")
    elif spoil == "another user's":
        stub = Path(shutil.which("id", path=pc.path))
        stub.write_text(pc._swap(stub.read_text(), f"echo {os.getuid()} ;;", f"echo {os.getuid() + 1} ;;"))
    elif spoil == "unknown commit":
        named.write_text("0123456\n")
    elif spoil == "dangling":
        (tree.parent / "current").unlink()
    else:
        what, mode = spoil.split()
        {"file": named, "release": tree, "releases": tree.parent, "opt": pc.at("/opt")}[what].chmod(int(mode, 8))
    r = pc.run("--update")
    assert r.returncode == 1 and "Nothing was changed." in r.stdout, r.stdout + r.stderr
    assert (pc.at("/opt/ea-gate") / "COMMIT").read_text().strip() == before
    assert not [c for c in pc.calls() if not c.startswith("as OWNER: ")]


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_a_gate_that_does_not_come_back_is_no_success(tmp_path, system):
    """The old gate's socket is still there when the new one does not start."""
    host = Host(tmp_path, system)
    assert host.run().returncode == 0
    host.mark("no-start")
    for args in (("--update",), ("--enforce",), ("--pass-hours", "3")):
        r = host.run(*args)
        assert r.returncode == 1 and "The gate did not come back." in r.stdout, args


def test_the_sign_in_from_the_chat_is_asked_before_it_is_on(mac):
    mac.run()
    env = mac.at("/etc/ea-gate/gate.env")
    mac.types("n")
    r = mac.run("--chat-sign-in", "on")
    assert r.returncode == 1 and "Nothing was changed." in r.stdout
    assert "EA_GATE_CHAT_SIGNIN" not in env.read_text()
    mac.types("y")
    r = mac.run("--chat-sign-in", "on")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "EA_GATE_CHAT_SIGNIN=on\n" in env.read_text()


def test_a_passkey_goes_in_and_out(mac):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    import graph_gate_passkey as pk
    mac.run()
    r = mac.run("--passkey")
    assert r.returncode == 1 and "No passkey waits to be installed." in r.stdout
    public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    key = {"id": "made-up", "public_key": base64.urlsafe_b64encode(public).decode().rstrip("="),
           "rp_id": "ea.example.test", "origin": "https://ea.example.test", "name": "a phone"}
    waiting = mac.owner / ".ea-private" / "gate-passkey-pending.json"
    waiting.write_text(json.dumps(key))
    kept = mac.at("/etc/ea-gate/passkeys.json")
    mac.mark("no-load")
    r = mac.run("--passkey")
    assert r.returncode == 1 and "Run first: sudo bash deploy/enable-graph-gate.sh --update" in r.stdout
    mac.unmark("no-load")
    mac.types("n")
    assert mac.run("--passkey").returncode == 1 and not kept.exists() and waiting.exists()
    mac.types("y")
    r = mac.run("--passkey")
    assert r.returncode == 0, r.stdout + r.stderr
    code = pk.code_of(key["public_key"])
    assert code in r.stdout and [k["id"] for k in json.loads(kept.read_text())["keys"]] == ["made-up"]
    assert not waiting.exists() and "chown root:ea-keys /etc/ea-gate/passkeys.json" in mac.calls()
    r = mac.run("--passkey-remove", "0000-0000")
    assert r.returncode == 1 and "Nothing was removed." in r.stdout
    assert mac.run("--passkey-remove", code).returncode == 0
    assert json.loads(kept.read_text())["keys"] == []


def test_a_wrong_option_prints_the_whole_note(mac):
    r = mac.run("--no-such-option")
    assert r.returncode == 2 and mac.calls() == []
    lines = r.stdout.splitlines()
    assert lines[0].startswith("# enable-graph-gate.sh: ") and "# On a Mac the same command" in r.stdout
    assert all(line.startswith("#") for line in lines)


def test_status_tells_an_installed_gate_from_none(mac):
    r = mac.run("--status")
    assert r.returncode == 0 and "installed:  no" in r.stdout and "service:    not installed" in r.stdout
    mac.run()
    r = mac.run("--status")
    assert "installed:  yes" in r.stdout and "token files still the owner's: none" in r.stdout
    assert not [c for c in mac.calls() if not c.startswith("as OWNER: ")], "a status changes nothing"


def test_rollback_gives_the_sign_in_back_and_removes_the_job(mac):
    mac.run()
    r = mac.run("--rollback")
    assert r.returncode == 0, r.stdout + r.stderr
    assert mac.token.read_text() == TOKEN and not mac.at(GATE_TOKEN).exists()
    assert not mac.at(MARKER).exists() and not mac.at(UNIT).exists()
    calls = mac.calls()
    assert _at(calls, "launchctl bootout") < _at(calls, "install -o OWNER") < _at(calls, "launchctl kickstart")


def test_the_sign_in_is_copied_only_after_the_job_is_gone(mac):
    """launchctl returns before the job has ended."""
    mac.run()
    mac.mark("slow-stop")
    assert mac.run("--rollback").returncode == 0
    assert _at(mac.calls(), "install -o OWNER") and "the job still runs" not in mac.calls()


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
@pytest.mark.parametrize("why", ["disk-full", "a link"])
def test_a_rollback_that_stops_half_way_loses_nothing(tmp_path, system, why):
    host = Host(tmp_path, system)
    assert host.run().returncode == 0
    if why == "disk-full":
        host.mark("disk-full")
    else:
        host.auth.rename(host.bot / "moved")
        host.auth.symlink_to(host.bot / "moved")
    r = host.run("--rollback")
    assert r.returncode == 1 and "The gate still holds the Microsoft sign-in" in r.stdout
    assert "is the owner's again" not in r.stdout
    assert host.at(GATE_TOKEN).read_text() == TOKEN and host.at(MARKER).exists()
    assert not host.token.exists(), "no part of the file stays with the owner"
    # The gate comes back from there, and so does the sign-in later.
    assert host.run("--update").returncode == 0
    assert host.run("--enforce").returncode == 0
    if why == "disk-full":
        host.unmark("disk-full")
    else:
        host.auth.unlink()
        (host.bot / "moved").rename(host.auth)
    assert host.run("--rollback").returncode == 0
    assert host.token.read_text() == TOKEN and not host.at(GATE_TOKEN).exists()


def test_the_gates_sign_in_prints_its_link(mac):
    """The gate's user has no screen: its Python hands the link to echo."""
    mac.run()
    r = mac.run("--sign-in")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "in a browser on this Mac." in r.stdout
    assert "sign-in BROWSER=/bin/echo %s" in mac.calls()


# -- the launcher ------------------------------------------------------------------
def test_the_launcher_takes_settings_only_from_roots_file(tmp_path, monkeypatch):
    f = tmp_path / "gate.env"
    f.write_text("EA_GATE_MODE=enforce\n# a note\nGRAPH_CLIENT_ID='made-up'\nnot a line\nA-B=x\n")
    f.chmod(0o640)
    with pytest.raises(SystemExit, match="not root's alone"):
        launcher.settings(str(f))           # the test's user, not root
    real = os.fstat

    def as_root(fd):
        st = list(real(fd))
        st[4] = 0
        return os.stat_result(st)
    monkeypatch.setattr(launcher.os, "fstat", as_root)
    assert launcher.settings(str(f)) == {"EA_GATE_MODE": "enforce", "GRAPH_CLIENT_ID": "made-up"}
    f.chmod(0o666)
    with pytest.raises(SystemExit):
        launcher.settings(str(f))
    link = tmp_path / "link"
    link.symlink_to(f)
    with pytest.raises(OSError):
        launcher.settings(str(link))


def test_the_launcher_makes_the_sockets_folder_and_follows_no_link(tmp_path):
    d = tmp_path / "ea-gate"
    launcher.make_run_dir(str(d), os.getuid(), os.getgid())
    assert d.stat().st_mode & 0o777 == 0o755
    launcher.make_run_dir(str(d), os.getuid(), os.getgid())
    link = tmp_path / "link"
    link.symlink_to(d)
    with pytest.raises(OSError):
        launcher.make_run_dir(str(link), os.getuid(), os.getgid())
    with pytest.raises(SystemExit, match="belongs to another user"):
        launcher.make_run_dir(str(d), os.getuid() + 1, os.getgid())


def test_the_launcher_leaves_root_or_stops(monkeypatch):
    now = {"uid": 0, "calls": []}

    def setuid(uid):
        if uid == 0 and now["uid"] != 0 and not now.get("leaky"):
            raise PermissionError
        now["calls"].append(("setuid", uid))
        now["uid"] = uid if uid else now["uid"]
    monkeypatch.setattr(launcher.os, "setgroups", lambda g: now["calls"].append(("setgroups", g)))
    monkeypatch.setattr(launcher.os, "setgid", lambda g: now["calls"].append(("setgid", g)))
    monkeypatch.setattr(launcher.os, "setuid", setuid)
    monkeypatch.setattr(launcher.os, "getuid", lambda: now["uid"])
    monkeypatch.setattr(launcher.os, "geteuid", lambda: now["uid"])
    monkeypatch.setattr(launcher.os, "getegid", lambda: 498)
    launcher.become(498, 498)
    assert now["calls"] == [("setgroups", [498]), ("setgid", 498), ("setuid", 498)]
    now.update(uid=0, leaky=True)
    with pytest.raises(SystemExit, match="could not leave root"):
        launcher.become(498, 498)


@pytest.fixture
def started(monkeypatch):
    """main() with each step that needs root replaced by a line in a list."""
    steps = []

    def step(name, answer=None):
        return lambda *a: steps.append((name, *a)) or answer
    who = types.SimpleNamespace(pw_uid=496, pw_gid=497)
    monkeypatch.setattr(launcher.pwd, "getpwnam", lambda name: who if name == "ea-keys" else None)
    monkeypatch.setattr(launcher, "settings", step("settings", {"EA_GATE_MODE": "enforce"}))
    for name in ("trim_log", "make_run_dir", "become"):
        monkeypatch.setattr(launcher, name, step(name))
    for name in ("umask", "chdir", "execve"):
        monkeypatch.setattr(launcher.os, name, step(name))
    monkeypatch.setenv("MADE_UP", "from launchd")
    return steps, who


def test_the_launcher_does_each_step_and_then_becomes_the_gate(started):
    steps, _who = started
    launcher.main()
    assert steps == [
        ("settings", "/etc/ea-gate/gate.env"),
        ("trim_log", 2),
        ("make_run_dir", "/var/run/ea-gate", 496, 497),
        ("umask", 0o027),
        ("chdir", "/"),
        ("become", 496, 497),
        ("execve", "/usr/bin/sandbox-exec", launcher.command(launcher.TREE),
         {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "EA_GATE_MODE": "enforce"})]


@pytest.mark.parametrize("ids", [{"pw_uid": 0}, {"pw_gid": 0}])
def test_the_launcher_stops_when_the_gates_user_is_root(started, ids):
    steps, who = started
    vars(who).update(ids)
    with pytest.raises(SystemExit, match="must not be root"):
        launcher.main()
    assert steps == []


def test_the_job_log_starts_again_once_it_is_large(tmp_path):
    f = tmp_path / "log"
    for size, left in ((launcher.LOG_MAX, launcher.LOG_MAX), (launcher.LOG_MAX + 1, 0)):
        f.write_bytes(b"x" * size)
        with f.open("ab") as fh:
            launcher.trim_log(fh.fileno())
        assert f.stat().st_size == left


def test_the_gate_starts_in_its_sandbox():
    words = launcher.command("/opt/ea-gate")
    assert words[:3] == ["/usr/bin/sandbox-exec", "-f", "/opt/ea-gate/deploy/macos/graph-gate.sb"]
    assert "-I" in words and words[-1] == "/opt/ea-gate/preprocessor/graph_gate.py"
    rules = re.sub(r";.*", "", (MACOS / "graph-gate.sb").read_text())
    assert "(deny file-write*)" in rules and '(deny file-read* (subpath "/Users"))' in rules
    assert "(deny job-creation)" in rules
    assert set(re.findall(r'\((?:subpath|literal) "(/(?:private|dev)[^"]*)"\)', rules)) == {
        "/private/var/lib/ea-keys", "/private/var/log/ea-gate", "/private/var/run/ea-gate", "/dev/null"}


# -- who asks ------------------------------------------------------------------------
class _Conn:
    """A Mac's local socket: xucred (version, uid, ...) and the pid."""

    def __init__(self, version=0, uid=501, pid=77, broken=False):
        self.version, self.uid, self.pid, self.broken = version, uid, pid, broken

    def getsockopt(self, level, name, size=0):
        assert level == 0
        if self.broken:
            raise OSError("no such option")
        if name == 0x001:
            return struct.pack("=IIh2x16I", self.version, self.uid, 1, *([0] * 16))[:size]
        assert name == 0x002
        return struct.pack("=i", self.pid)


def test_the_asker_is_read_from_the_socket_or_not_served(monkeypatch):
    monkeypatch.setattr(gate_mod.sys, "platform", "darwin")
    assert gate_mod._peer(_Conn()) == (501, 77)
    for conn in (_Conn(version=9), _Conn(broken=True)):
        with pytest.raises(OSError):
            gate_mod._peer(conn)


def test_the_mediator_reaches_the_gate_from_its_sandbox():
    """The mediator's profile refuses the unix sockets outside the folders
    it lists; the gate's socket is in one of them."""
    r = subprocess.run(["bash", "-c", f'. "{MACOS}/mediator-sandbox.sh"; mediator_sandbox_profile /h/robin /h/bot'],
                       capture_output=True, text=True)
    allowed = re.findall(r'\(remote unix-socket \(subpath "([^"]+)"\)\)', r.stdout)
    script = (MACOS / "graph-gate.sh").read_text()
    where = re.search(r"^SOCKET=(\S+)$", script, re.M).group(1)
    assert any(f"/private{where}".startswith(p + "/") for p in allowed), allowed
    code = (ROOT / "preprocessor" / "graph_gate.py").read_text()
    assert f'SOCKET_PATH = "{where}" if sys.platform == "darwin"' in code


# -- the packages and Apple's Python ----------------------------------------------------
def test_the_package_list_is_pinned_and_hashed():
    entries = pinned_packages.parse((MACOS / "graph-gate-packages.txt").read_text())
    assert {"msal", "requests", "cryptography"} <= {e.name for e in entries}
    assert all(e.hashes for e in entries)


def test_every_module_the_gate_runs_loads_on_apples_python():
    """Apple's Python is 3.9, which reads `X | None` in a signature as a
    sum unless the module postpones its annotations."""
    late = []
    for rel in audit.GATE_FILES + audit.GATE_FILES_DARWIN:
        if not rel.endswith(".py"):
            continue
        tree = ast.parse((ROOT / rel).read_text(), feature_version=(3, 9))
        if any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
               and any(a.name == "annotations" for a in n.names) for n in tree.body):
            continue
        notes = [a for n in ast.walk(tree) for a in (
            [n.annotation] if isinstance(n, (ast.arg, ast.AnnAssign)) else
            [n.returns] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) else []) if a]
        if any(isinstance(b, ast.BinOp) for a in notes for b in ast.walk(a)):
            late.append(rel)
    assert not late, f"add `from __future__ import annotations` to {late}"


# -- the audit --------------------------------------------------------------------------
def test_the_audit_names_the_macs_job_and_compares_its_files(tmp_path):
    ea = tmp_path / "ea"
    (ea / "auth").mkdir(parents=True)
    ctx = audit.Ctx(ea_dir=ea, private=tmp_path / "private", owner_home=tmp_path, owner_logs=tmp_path / "logs",
                    live_tree=tmp_path / "live", lanes_tree=None, eabot_home=None, resident=None, repo=ROOT)
    marker = tmp_path / "enabled"
    marker.write_text("")

    def rows(system):
        return {r["name"]: r for r in audit.check_graph_gate(
            ctx, marker=marker, tree=tmp_path / "gate", home=tmp_path / "keys", env_file=tmp_path / "env",
            info={}, log=tmp_path / "log", system=system)}
    answers = "graph gate: it enforces and it answers"
    assert rows("Darwin")[answers]["fix"].startswith("sudo launchctl print system/org.ea-system.ea-graph-gate; ")
    assert rows("Linux")[answers]["fix"].startswith("systemctl status ea-graph-gate; ")
    same = "graph gate: its list is the committed one"
    assert "graph-gate.sb" in rows("Darwin")[same]["detail"]
    assert "graph-gate.sb" not in rows("Linux")[same]["detail"]
    script = (MACOS / "graph-gate.sh").read_text()
    paths = re.search(r'^GATE_PATHS="\$GATE_PATHS ([^"]+)"', script, re.M).group(1).split()
    assert sorted(paths) == sorted(audit.GATE_FILES_DARWIN)
    assert all((ROOT / rel).is_file() for rel in paths)


def test_the_doctor_names_where_a_macs_gate_says_why(tmp_path, monkeypatch):
    import graph_gate_client
    doctor = _load("ea_doctor_mac_gate", ROOT / "scripts" / "ea-doctor.py")
    (tmp_path / "auth").mkdir()
    monkeypatch.setattr(doctor, "_read_backends", lambda d: {
        "mail": "graph", "calendar": "graph", "availability": "graph"})
    monkeypatch.setattr(doctor, "check_google_backends", lambda *a: None)
    monkeypatch.setattr(graph_gate_client, "on", lambda: True)
    monkeypatch.setattr(graph_gate_client, "info", lambda fresh=False: {"ok": False})
    rows = []
    monkeypatch.setattr(doctor, "rec", lambda status, name, detail="", fix="", **k: rows.append((name, detail, fix)))
    for system, named in (("darwin", True), ("linux", False)):
        rows.clear()
        monkeypatch.setattr(doctor.sys, "platform", system)
        doctor.check_auth(tmp_path, env={})
        (fix,) = [f for n, d, f in rows if n == "auth: graph sign-in (the Graph gate)"]
        assert ("/var/log/ea-graph-gate.log" in fix) is named and "--status" in fix
    monkeypatch.setattr(graph_gate_client, "info", lambda fresh=False: {
        "ok": True, "signed_in": True, "why": "made up"})
    rows.clear()
    doctor.check_auth(tmp_path, env={})
    ((detail, fix),) = [(d, f) for n, d, f in rows if n == "auth: graph sign-in (the Graph gate)"]
    assert "could not renew it: made up" in detail and "--status" in fix      # and no word to sign in again
    monkeypatch.setattr(graph_gate_client, "info", lambda fresh=False: {
        "ok": True, "signed_in": True, "mode": "enforce", "passkeys_unusable": True})
    failed = []
    monkeypatch.setattr(doctor, "fail", lambda name, detail="", fix="", **k: failed.append((name, detail, fix)))
    doctor.check_auth(tmp_path, env={})
    ((detail, fix),) = [(d, f) for n, d, f in failed if n == "auth: graph sign-in (the Graph gate)"]
    assert "passkey file cannot be used" in detail and "--status" in fix


# -- Linux -------------------------------------------------------------------------------
_LINUX_USER = [
    "useradd --system --user-group --home-dir /var/lib/ea-keys --shell /usr/sbin/nologin ea-keys"]
_LINUX_FOLDERS = [
    "install -d -o ea-keys -g ea-keys -m 700 /var/lib/ea-keys /var/lib/ea-keys/.ea /var/lib/ea-keys/.ea/auth",
    "install -d -o ea-keys -g ownergroup -m 2750 /var/log/ea-gate",
    "install -d -o root -g root -m 755 /etc/ea-gate"]
_LINUX_TREE = [
    "as OWNER: git", "as OWNER: git",
    "chown -R root:root /opt/ea-gate.new.X", "chmod -R u=rwX,go=rX /opt/ea-gate.new.X"]
_LINUX_ENV = ["chown root:ea-keys /etc/ea-gate/.gate.env.X", "chmod 640 /etc/ea-gate/.gate.env.X"]
_LINUX_COPY = [
    "systemctl daemon-reload",
    "install -o ea-keys -g ea-keys -m 600 -- ./msal_token_cache.json /var/lib/ea-keys/.ea/auth/msal_token_cache.json",
    "chmod 600 /var/lib/ea-keys/.ea/auth/msal_token_cache.json"]
_LINUX_START = ["systemctl enable ea-graph-gate", "systemctl restart ea-graph-gate"]
_LINUX_CLIENTS = ["systemctl try-restart ea-mail-mediator", "systemctl try-restart ea-chat-bot"]
_LINUX_STATUS = ["systemctl is-active ea-graph-gate", "as OWNER: python3"]


def test_linux_takes_the_same_steps_in_the_same_order(tmp_path):
    """The calls the script made on Linux when it had no Mac form."""
    pc = Host(tmp_path, "Linux")
    steps = [
        ((), ["as OWNER: git", *_LINUX_USER, *_LINUX_FOLDERS, *_LINUX_TREE, *_LINUX_ENV, *_LINUX_COPY,
              *_LINUX_START, "as OWNER: python3", "chmod 644 /etc/ea-gate/enabled", *_LINUX_CLIENTS,
              *_LINUX_STATUS]),
        (("--status",), _LINUX_STATUS),
        (("--enforce",), [*_LINUX_ENV, *_LINUX_START, "as OWNER: python3"]),
        (("--update",), ["as OWNER: git", *_LINUX_TREE, *_LINUX_START, "as OWNER: python3", "as OWNER: python3"]),
        (("--sign-in",), ["as ea-keys: env", "sign-in BROWSER=", *_LINUX_START, "as OWNER: python3"]),
        (("--rollback",), [
            "systemctl stop ea-graph-gate", "systemctl disable ea-graph-gate",
            "install -o OWNER -g ownergroup -m 600 -- /var/lib/ea-keys/.ea/auth/msal_token_cache.json "
            "./msal_token_cache.json", "chmod 600 ./msal_token_cache.json", *_LINUX_CLIENTS]),
    ]
    for args, want in steps:
        r = pc.run(*args)
        assert r.returncode == 0, (args, r.stdout, r.stderr)
        assert pc.calls() == want, args
    assert pc.token.read_text() == TOKEN
    pc.mark("no-start")
    r = pc.run()
    assert r.returncode == 1 and "the last words of the gate" in r.stdout
    assert pc.calls()[-1] == "systemctl stop ea-graph-gate" and pc.token.read_text() == TOKEN


_LINUX_UNIT = """\
[Unit]
Description=EA Graph gate (holds the Microsoft sign-in; checks each request against a fixed list)
After=network-online.target
Wants=network-online.target

[Service]
User=ea-keys
Group=ea-keys
EnvironmentFile=/etc/ea-gate/gate.env
ExecStart=/python3 -I /opt/ea-gate/preprocessor/graph_gate.py
Restart=always
RestartSec=3
RuntimeDirectory=ea-gate
RuntimeDirectoryMode=0755
UMask=0027
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
RestrictNamespaces=yes
LockPersonality=yes
ReadWritePaths=/var/lib/ea-keys /var/log/ea-gate

[Install]
WantedBy=multi-user.target
"""


def test_the_linux_service_and_its_socket_are_the_same(tmp_path):
    pc = Host(tmp_path, "Linux")
    assert pc.run().returncode == 0
    unit = pc.at("/etc/systemd/system/ea-graph-gate.service").read_text()
    assert unit.replace(str(pc.root), "") == _LINUX_UNIT
    script = (ROOT / "deploy" / "enable-graph-gate.sh").read_text()
    where = re.search(r"^SOCKET=(\S+)$", script, re.M).group(1)
    assert where == "/run/ea-gate/gate.sock"
    assert f'else "{where}"' in (ROOT / "preprocessor" / "graph_gate.py").read_text()


def test_another_system_is_refused_before_any_change(tmp_path):
    other = Host(tmp_path, "FreeBSD")
    r = other.run()
    assert r.returncode == 1 and "on Linux with systemd, or on a Mac" in r.stdout and other.calls() == []
