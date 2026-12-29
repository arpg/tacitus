"""The tool gateway's form on a Mac (deploy/macos/tool-gateway.sh), on a
made-up computer: the real scripts run from a checkout of the test's own,
root's folders lie under the test's directory, and each tool that changes a
computer is a stub that logs its call. One test starts the real gateway on
a free port. Made-up values only."""
import getpass
import http.client
import importlib.util
import json
import os
import plistlib
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import host_tools

ROOT = Path(__file__).resolve().parents[1]
LABEL = "org.ea-system.ea-tool-gateway"
ENDPOINT = {"endpoint": "https://llm.example.test/v1", "model": "made-up-model"}
TOOLS = ("bash", "sh", "env", "awk", "grep", "cat", "cmp", "mkdir", "rm", "mv", "cp", "dirname", "date", "seq", "tail")


class Mac:
    def __init__(self, base: Path):
        self.base, self.me = base, getpass.getuser()
        self.state, self.code, self.live = base / "state", base / "checkout", base / "live"
        self.owner, self.bot, self.daemons = base / "owner", base / "bot", base / "daemons"
        self.rules = base / "netpolicy.pf"
        self.priv = self.owner / ".ea-private"
        for d in (self.state, self.priv, self.bot, self.daemons, self.live / "preprocessor"):
            d.mkdir(parents=True)
        (self.priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
        (self.live / "preprocessor" / "tool_gateway.py").write_text("")
        self.log = self.state / "log"
        self.log.write_text("")
        self.set("uid", 0)
        for rel in ("deploy/enable-tool-gateway.sh", "deploy/macos/tool-gateway.sh", "deploy/macos/launchd-reload.sh"):
            text = (ROOT / rel).read_text()
            if rel.endswith("macos/tool-gateway.sh"):
                for old, new in (("LIVE=/opt/ea-system\n", f"LIVE={self.live}\n"),
                                 ("PLISTS=/Library/LaunchDaemons\n", f"PLISTS={self.daemons}\n"),
                                 ("RULES=/etc/ea/resident-netpolicy.pf\n", f"RULES={self.rules}\n")):
                    assert text.count(old) == 1, old
                    text = text.replace(old, new)
            dst = self.code / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(text)
        # The gateway's Python: it answers the status verb from the job's pid.
        self.python = self.code / ".venv" / "bin" / "python3"
        self.python.parent.mkdir(parents=True)
        self.python.write_text(f'#!/bin/sh\n[ "$2" = status ] || exit 9\n[ -s "{self.state}/pid" ] && [ ! -e '
                               f'"{self.state}/mute" ] && echo \'{{"up": true}}\' || echo \'{{"up": false}}\'\n')
        self.python.chmod(0o755)
        self.plist = self.daemons / f"{LABEL}.plist"
        self.path = host_tools.toolbox(base, self._stubs(), TOOLS)

    def set(self, name, value=""):
        (self.state / name).write_text(f"{value}\n")

    def _stubs(self):
        head = f'#!/bin/bash\nS="{self.state}"\nlog(){{ echo "$*" >> "$S/log"; }}\n'
        return {
            "uname": "#!/bin/sh\necho Darwin\n",
            "id": head + f'case "$*" in -u) cat "$S/uid" ;; "-u "*) echo 501 ;; -un) [ "$(cat "$S/uid")" = 0 ] && echo root || echo "{self.me}" ;;\n'
                         '  "-gn "*) echo staff ;; *) exit 1 ;; esac\n',
            "dscl": head + f'case "$3" in "/Users/{self.me}") echo "NFSHomeDirectory: {self.owner}" ;;\n'
                           f'  /Users/ea-bot) echo "NFSHomeDirectory: {self.bot}" ;; *) exit 56 ;; esac\n',
            "sudo": head + 'log "as $2"\nshift 2\nexec "$@"\n',
            "chown": head + 'log "chown $*"\n',
            "chmod": head + f'log "chmod $*"\nexec "{host_tools.host_tool("chmod")}" "$@"\n',
            "install": head + 'log "install $*"\nfor to; do :; done\n[ "$1" = -d ] && exec mkdir -p "$to"\nexec cp /dev/null "$to"\n',
            "sleep": "#!/bin/sh\nexit 0\n",
            "plutil": head + f'exec "{sys.executable}" -c \'import plistlib,sys; plistlib.load(open(sys.argv[1], "rb"))\' "$2"\n',
            "launchctl": head + """[ "$1" = print ] || log "launchctl $*"
case "$1" in
  print) [ -s "$S/pid" ] && printf '\\tpid = %s\\n' "$(cat "$S/pid")" || exit 113 ;;
  bootstrap) [ ! -e "$S/no-start" ] && echo 4242 > "$S/pid" ;;
  bootout) [ -s "$S/pid" ] && rm "$S/pid" ;;
esac
""",
        }

    def run(self, *args, script="deploy/enable-tool-gateway.sh", env=None):
        self.log.write_text("")
        return subprocess.run(["bash", str(self.code / script), *args], capture_output=True, text=True, cwd="/",
                              stdin=subprocess.DEVNULL, timeout=60,
                              env={"PATH": self.path, "SUDO_USER": self.me, "HOME": str(self.owner), **(env or {})})

    def files(self):
        return {p: p.read_bytes() for d in (self.daemons, self.priv) for p in d.rglob("*") if p.is_file()}


@pytest.fixture
def mac(tmp_path):
    return Mac(tmp_path)


def test_the_service_runs_the_deployed_gateway_as_the_owner_and_holds_no_secret(mac):
    (mac.priv / "secrets").mkdir()
    (mac.priv / "secrets" / "made-up").write_text("made-up-secret-value")
    r = mac.run()
    assert r.returncode == 0, r.stderr
    text = mac.plist.read_text()
    job = plistlib.loads(text.encode())
    assert job["Label"] == LABEL and job["UserName"] == mac.me and job["InitGroups"] is True
    assert job["ProgramArguments"] == [str(mac.python), str(mac.live / "preprocessor/tool_gateway.py"), "serve"]
    assert job["KeepAlive"] is True and job["RunAtLoad"] is True
    assert job["EnvironmentVariables"] == {"HOME": str(mac.owner), "EA_DIR": f"{mac.bot}/.ea", "PYTHONUNBUFFERED": "1",
                                           "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    assert "made-up-secret-value" not in text and "example.test" not in text and "token" not in text.lower()
    calls = mac.log.read_text()
    assert f"chown root:wheel {mac.plist}.tmp" in calls and f"chmod 644 {mac.plist}.tmp" in calls
    assert f"launchctl bootstrap system {mac.plist}" in calls
    assert f"as {mac.me}" in calls.splitlines(), "its status is asked as the owner, never as root"
    assert re.search(rf"install -o {mac.me} -g staff -m 600 /dev/null \S+\.launchd\.log", calls)
    assert "next, once" not in r.stdout, "no network policy, so no step for it"


def test_a_second_run_changes_nothing(mac):
    assert mac.run().returncode == 0
    before = mac.files()
    r = mac.run()
    assert r.returncode == 0 and "nothing changed" in r.stdout
    assert mac.files() == before and "launchctl" not in mac.log.read_text()


def test_rollback_leaves_no_service_file(mac):
    assert mac.run().returncode == 0
    r = mac.run("--rollback")
    assert r.returncode == 0 and f"launchctl bootout system/{LABEL}" in mac.log.read_text()
    assert list(mac.daemons.iterdir()) == []
    assert mac.run("--rollback").returncode == 0, "twice is no fault"


@pytest.mark.parametrize("option", [[], ["--rollback"]], ids=["install", "rollback"])
def test_without_sudo_it_stops_before_it_changes_anything(mac, option):
    mac.set("uid", 501)
    before = mac.files()
    r = mac.run(*option)
    assert r.returncode == 1 and "run with sudo" in r.stderr and len(r.stderr.splitlines()) == 1
    assert mac.files() == before and mac.log.read_text() == ""


@pytest.mark.parametrize("gone,says", [("endpoint", "no endpoint to gate"), ("code", "install-services.sh")])
def test_with_a_part_missing_it_stops_with_one_line(mac, gone, says):
    (mac.priv / "remote-llm.json" if gone == "endpoint" else mac.live / "preprocessor" / "tool_gateway.py").unlink()
    r = mac.run()
    assert r.returncode == 1 and says in r.stderr and not mac.plist.exists()


def test_a_gateway_that_does_not_answer_is_a_failure(mac):
    mac.set("mute")
    r = mac.run()
    assert r.returncode == 1 and "does not answer" in r.stderr


def test_a_job_that_launchd_does_not_load_is_a_failure(mac):
    mac.set("no-start")
    r = mac.run()
    assert r.returncode == 1 and "is NOT loaded" in r.stderr
    assert "does not answer" not in r.stderr, "it stops there: no wait for a job that is not loaded"


def test_status_needs_no_root_and_changes_nothing(mac):
    mac.set("uid", 501)
    before = mac.files()
    r = mac.run("--status")
    assert r.returncode == 0 and "is not installed" in r.stdout and '"up": false' in r.stdout
    assert mac.files() == before
    mac.set("uid", 0)
    mac.run()
    mac.set("uid", 501)
    r = mac.run("--status")
    assert "runs (pid 4242)" in r.stdout and '"up": true' in r.stdout


def test_the_next_step_is_told_only_when_the_network_policy_lacks_the_port(mac):
    mac.rules.write_text("# graph 127.0.0.1 3069\n")
    assert "enable-resident-netpolicy.sh" in mac.run().stdout
    mac.rules.write_text("#   gateway 127.0.0.1 3070\n")
    assert "enable-resident-netpolicy.sh" not in mac.run().stdout


def _process(mac):
    """A process that leaves a mark when it is asked to end."""
    code = ("import pathlib, signal, sys\n"
            "def end(*_):\n    pathlib.Path(sys.argv[1]).touch()\n    sys.exit(1)\n"
            "signal.signal(signal.SIGTERM, end)\nprint('ready', flush=True)\nwhile True: signal.pause()\n")
    p = subprocess.Popen([sys.executable, "-c", code, f"{mac.state}/ended"], stdout=subprocess.PIPE)
    p.stdout.readline()
    return p


@pytest.mark.parametrize("comes_back", [True, False], ids=["comes-back", "stays-down"])
def test_a_restart_ends_the_owners_own_process_and_waits_for_the_next(mac, comes_back):
    assert mac.run().returncode == 0
    mac.set("uid", 501)
    old = _process(mac)
    try:
        # The job's pid is the old process until it ends; then launchd's next.
        stub = mac.base / "tools" / "launchctl"
        stub.unlink()
        after = "4243" if comes_back else ""
        stub.write_text(f'#!/bin/bash\n[ "$1" = print ] || {{ echo "$*" >> "{mac.log}"; exit 1; }}\n'
                        f'[ ! -e "{mac.state}/ended" ] && p={old.pid} || p={after}\n'
                        '[ -n "$p" ] && printf "\\tpid = %s\\n" "$p"\n')
        stub.chmod(0o755)
        if comes_back:   # a busy computer gets its time to end the process
            (mac.base / "tools" / "sleep").write_text(f'#!/bin/sh\nexec "{host_tools.host_tool("sleep")}" 0.2\n')
        r = mac.run("--restart")
        assert old.wait(timeout=10) != 0
    finally:
        old.kill()
    if comes_back:
        assert r.returncode == 0 and "restarted and answers" in r.stdout
    else:
        assert r.returncode == 1 and f"FAIL: the tool gateway did not restart; run: sudo launchctl kickstart -k system/{LABEL}" in r.stderr
    assert mac.log.read_text().replace("as ", "") == "", "no launchctl verb that needs root"


def test_a_restart_says_nothing_where_no_gateway_runs(mac):
    mac.set("uid", 501)
    r = mac.run("--restart")
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


@pytest.mark.parametrize("legacy", [False, True], ids=["new", "legacy"])
def test_the_label_is_the_one_the_doctor_looks_for(mac, monkeypatch, legacy):
    monkeypatch.syspath_prepend(str(ROOT / "preprocessor"))
    import launchd_labels
    monkeypatch.setattr(launchd_labels, "PLIST_DIR", mac.daemons)
    if legacy:
        (mac.daemons / f"{launchd_labels.LEGACY_PREFIX}.ea-chat-bot.plist").write_text("")
    assert mac.run().returncode == 0
    assert launchd_labels.plist_path(launchd_labels.label("ea-tool-gateway")).is_file()


# ── uninstall, reset and the deploy ───────────────────────────────────

def test_an_uninstall_removes_the_gateways_service_too(mac):
    assert mac.run().returncode == 0
    text = (ROOT / "deploy/macos/install-services.sh").read_text()
    for real, made_up in (("/Library/LaunchDaemons", mac.daemons), ("/usr/local/libexec", mac.base / "libexec"),
                          ("/etc/sudoers.d", mac.base / "sudoers.d")):
        assert real in text
        text = text.replace(real, str(made_up))
    (mac.code / "deploy/macos/install-services.sh").write_text(text)
    (mac.code / ".git").mkdir()
    mac.python.write_text("#!/bin/sh\nexit 0\n")   # it has the packages
    r = mac.run("--remove", script="deploy/macos/install-services.sh")
    assert r.returncode == 0, r.stderr
    assert f"launchctl bootout system/{LABEL}" in mac.log.read_text() and list(mac.daemons.iterdir()) == []


def test_the_reset_of_a_test_mac_looks_for_the_service_file(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts" / "dev"))
    import vm_install_check
    assert f"/Library/LaunchDaemons/{LABEL}.plist" in vm_install_check.FAMILIES["macos"]["owned_files"]


@pytest.mark.parametrize("changed,code,said", [
    ("preprocessor/made_up.py", 0, "[deploy] made-up line"),
    ("preprocessor/made_up.py", 1, "[deploy] warning: made-up line"),
    ("docs/made-up.md", 0, None)], ids=["restarted", "failed", "no-code-changed"])
def test_a_deploy_restarts_the_gateway_and_never_stops_on_it(mac, changed, code, said):
    text = (ROOT / "deploy/macos/deploy.sh").read_text()
    start = '\nCHANGED="$(git -C '   # what follows the copy: the restarts
    assert text.count(start) == 1
    (mac.code / "deploy/macos/deploy.sh").write_text(
        f'set -uo pipefail\nREPO_ROOT="{mac.code}" OLD_HEAD=a REPO_HEAD=b PRIV="{mac.priv}" BOT=made-up-bot MED=made-up-mediator\n'
        f'red() {{ echo "$*"; }}\ngit() {{ echo "{changed}"; }}\n' + text[text.index(start):])
    (mac.code / "deploy/macos/tool-gateway.sh").write_text(
        f'echo "gateway $*" >> "{mac.log}"\necho "{"FAIL: " if code else ""}made-up line" >&2\nexit {code}\n')
    r = mac.run(script="deploy/macos/deploy.sh")
    assert r.returncode == 0 and r.stdout.splitlines()[-1] == "[deploy] done", r.stderr
    asked = [ln for ln in mac.log.read_text().splitlines() if ln.startswith("gateway")]
    assert asked == (["gateway --restart"] if said else [])
    assert said is None or said in r.stdout.splitlines()


# ── the doctor ────────────────────────────────────────────────────────

@pytest.fixture
def doctor(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("ea_doctor_tool_gateway", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(mod, "LAUNCHD_PLIST", str(tmp_path / "{}.plist"))
    said = []
    for level in ("ok", "warn", "info", "fail"):
        monkeypatch.setattr(mod, level, lambda *a, _l=level, **k: said.append((_l, *a)))
    mod.said, mod.priv, mod.dir = said, priv, tmp_path
    return mod


def _plist(doctor, program="/opt/ea-system/preprocessor/tool_gateway.py"):
    path = doctor.dir / f"{LABEL}.plist"
    path.write_bytes(plistlib.dumps({"ProgramArguments": ["/made/up/python3", program, "serve"]}))
    return path


def test_the_doctor_row_is_there_only_with_a_model_of_the_owners(doctor):
    doctor.check_launchd_tool_gateway()
    assert doctor.said == []
    (doctor.priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
    doctor.check_launchd_tool_gateway()
    [(level, name, detail)] = doctor.said
    assert level == "info" and name == f"service: {LABEL}" and "sudo bash deploy/enable-tool-gateway.sh" in detail


def test_the_doctor_reaches_the_row_on_a_mac(doctor, monkeypatch):
    (doctor.priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor, "check_launchd_services", lambda: None)
    doctor.check_services()
    assert [s[1] for s in doctor.said] == [f"service: {LABEL}"]


def _stat(monkeypatch, path, uid=0, mode=0o100644):
    st, real = os.stat_result((mode, 1, 1, 1, uid, 0, 1, 0, 0, 0)), Path.stat
    monkeypatch.setattr(Path, "stat", lambda self, **k: st if self == path else real(self, **k))


UP = {"up": True, "port": 3070, "model": ENDPOINT["model"]}


@pytest.mark.parametrize("printed,status,level,says", [
    ("\tpid = 4242\n", UP, "ok", "it answers"),
    ("\tpid = 4242\n", {"up": False, "port": 3070}, "warn", "does not answer"),
    ("\tpid = 4242\n", {**UP, "model": "another-model"}, "warn", "not for the model"),
    ("\tstate = waiting\n", None, "warn", "not running"),
    (None, None, "warn", "not loaded")], ids=["up", "silent", "another-model", "waiting", "not-loaded"])
def test_the_doctor_says_if_the_gateway_runs_and_answers(doctor, monkeypatch, printed, status, level, says):
    monkeypatch.syspath_prepend(str(ROOT / "preprocessor"))
    import remote_llm
    import tool_gateway
    (doctor.priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
    _stat(monkeypatch, _plist(doctor))
    monkeypatch.setattr(remote_llm, "config", lambda: dict(ENDPOINT))
    monkeypatch.setattr(tool_gateway, "status", lambda: status)
    monkeypatch.setattr(doctor.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(
        cmd, 113 if printed is None else 0, printed or "", ""))
    doctor.check_launchd_tool_gateway()
    [(got, _, detail, *_)] = doctor.said
    assert got == level and says in detail


def test_the_doctor_names_the_removal_when_the_model_is_gone(doctor):
    _plist(doctor)
    doctor.check_launchd_tool_gateway()
    [(level, _, detail, fix)] = doctor.said
    assert level == "warn" and "remote-llm.json is missing" in detail
    assert "sudo bash deploy/enable-tool-gateway.sh --rollback" in fix


@pytest.mark.parametrize("wrong", [{"uid": 501}, {"mode": 0o100664}, {"mode": 0o100646}, {"program": "/made/up/other.py"}],
                         ids=["owner", "group-writes", "all-write", "program"])
def test_the_doctor_warns_of_a_service_file_that_is_not_roots_alone_or_runs_other_code(doctor, monkeypatch, wrong):
    (doctor.priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
    monkeypatch.setattr(doctor.subprocess, "run", lambda *a, **k: pytest.fail("no need to ask launchd"))
    path = _plist(doctor, wrong["program"]) if "program" in wrong else _plist(doctor)
    _stat(monkeypatch, path, **{k: v for k, v in wrong.items() if k != "program"})
    doctor.check_launchd_tool_gateway()
    [(level, _, detail, *_)] = doctor.said
    assert level == "warn" and "not root's alone" in detail


# ── the real gateway ──────────────────────────────────────────────────

def _ask(port, headers):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", "/v1/models", headers=headers)
        return conn.getresponse().status
    finally:
        conn.close()


def test_the_real_gateway_wants_its_token_and_listens_on_this_computer_only(tmp_path):
    home, priv, ea = tmp_path / "home", tmp_path / "home" / ".ea-private", tmp_path / "ea"
    for d in (home, priv, ea):
        d.mkdir(mode=0o700)
    (priv / "remote-llm.json").write_text(json.dumps(ENDPOINT))
    (priv / "remote-llm.json").chmod(0o600)
    env = {"HOME": str(home), "EA_DIR": str(ea), "EA_PRIVATE_DIR": str(priv), "EA_BOT_HOME": str(tmp_path / "bot"),
           "PATH": os.environ["PATH"], "PYTHONUNBUFFERED": "1"}
    # The owner check asks for an install's folders, which a test has not.
    # The server takes a free port itself and says which.
    start = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import remote_llm; remote_llm._owner = lambda: True; "
             "import tool_gateway; srv = tool_gateway.make_server(0); print(srv.server_address[1]); srv.serve_forever()")
    p = subprocess.Popen([sys.executable, "-c", start, str(ROOT / "preprocessor")],
                         env=env, stdout=subprocess.PIPE, text=True)
    try:
        port = int(p.stdout.readline())
        assert _ask(port, {}) == 401
        assert _ask(port, {"Authorization": "Bearer made-up"}) == 401
        files = [f for f in priv.rglob("*") if f.is_file() and "token" in f.name]
        assert len(files) == 1 and files[0].stat().st_mode & 0o077 == 0
        assert _ask(port, {"Authorization": f"Bearer {files[0].read_text().strip()}"}) == 200
        with socket.socket() as other, pytest.raises(OSError):
            other.settimeout(3)
            other.connect(("127.0.0.2", port))
    finally:
        p.terminate()
        p.wait(timeout=10)
