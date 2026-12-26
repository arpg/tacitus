"""The Graph gate on a Mac (#851): deploy/enable-graph-gate.sh with its Mac
parts, on a fake computer (graph_gate_fakes.py), the launcher and the
sandbox it starts the gate in, the check of who asks, and the audit's
lines. The last part pins that the same script does on Linux what it did
before it knew a Mac. Made-up values only.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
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
    r = mac.run()
    assert r.returncode == 1 and "Your token files are as they were." in r.stdout
    _nothing_moved(mac)
    assert not (mac.state / "loaded").exists(), "the job is off again"


def test_a_gate_with_no_working_sign_in_leaves_the_owners_sign_in(mac):
    mac.info(dict(SIGNED_IN, signed_in=False))
    r = mac.run()
    assert r.returncode == 1
    _nothing_moved(mac)


@pytest.mark.parametrize("mark,words", [
    ("no-packages", "Could not install the gate's packages. Your sign-in is where it was."),
    ("no-load", "The gate's code does not load on this Mac. Your sign-in is where it was."),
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
    (mac.state / "no-load").unlink()
    assert mac.run("--update").returncode == 0
    assert (mac.at("/opt/ea-gate") / "COMMIT").read_text() != before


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
    assert pc.run().returncode == 1
    assert pc.calls()[-1] == "systemctl stop ea-graph-gate" and pc.token.read_text() == TOKEN


def test_another_system_is_refused_before_any_change(tmp_path):
    other = Host(tmp_path, "FreeBSD")
    r = other.run()
    assert r.returncode == 1 and "on Linux with systemd, or on a Mac" in r.stdout and other.calls() == []
