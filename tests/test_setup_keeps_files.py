"""A setup step that changes a JSON settings file starts empty only when the
file is not there. One that is there and is damaged, or cannot be read, stays
as it is, and one line names it and says what to do."""
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MEDIATION = ROOT / "deploy" / "enable-mail-mediation.sh"
TOKEN = ROOT / "scripts" / "install" / "ea-bot-token.sh"
ENTRYPOINT = ROOT / "deploy" / "docker" / "entrypoint.sh"
GATE = ROOT / "deploy" / "enable-graph-gate.sh"
SETUP = ROOT / "scripts" / "install" / "setup.sh"
DAMAGED = {"half a file": b'{"ea_enabled": false, "env": {"KEPT"', "empty": b"", "a list": b"[1]\n",
           "not text": b'{"a": "\xff"}', "nested too deep": b"[" * 200000}


@pytest.fixture(autouse=True)
def no_wait():
    """A read that waits fails its test after 20 seconds."""
    def late(*_):
        raise RuntimeError("the read waits")

    held = signal.signal(signal.SIGALRM, late)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, held)


def _function(script: Path, name: str) -> str:
    text = script.read_text()
    start = re.search(rf"^{name}\(\) ?\{{", text, re.M).start()
    return text[start:text.index("\n}\n", start) + 3]


def _python(script: Path, marker: str) -> str:
    """The inline Python program that holds `marker`."""
    text = script.read_text()
    at = text.index(marker)
    start = text.rindex("python3 -c '\n", 0, at) + len("python3 -c '\n")
    return text[start:text.index("\n' ", at)]


def _set_flag(path: Path, tmp_path: Path, value: str = "true") -> subprocess.CompletedProcess:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "sudo").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')   # sudo -u USER CMD...
    (fake / "sudo").chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}")
    return subprocess.run(["bash", "-c", f'{_function(MEDIATION, "set_flag")}\nCONFIG="$1"\nset_flag {value}',
                           "_", str(path)], capture_output=True, text=True, env=env)


def _token(path: Path, _tmp: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", _python(TOKEN, "the token was not stored"), str(path)],
                          input="made-up-token", capture_output=True, text=True)


def _docker_token(path: Path, _tmp: Path) -> subprocess.CompletedProcess:
    home = path.parent.parent
    script = 'run_as_ea_bot() { "$@"; }\n' + _function(ENTRYPOINT, "write_claude_token") + "write_claude_token"
    return subprocess.run(["bash", "-c", script], input="made-up-token", capture_output=True, text=True,
                          env=dict(os.environ, EA_BOT_HOME=str(home)))


STEPS = {"mail mediation": (_set_flag, "ea-config.json"), "the Claude token": (_token, "settings.json"),
         "the Claude token in Docker": (_docker_token, "settings.json")}


@pytest.fixture(params=STEPS, ids=lambda s: s.replace(" ", "-"))
def step(request, tmp_path):
    run, name = STEPS[request.param]
    path = tmp_path / ".claude" / name
    path.parent.mkdir()
    return lambda: run(path, tmp_path), path


@pytest.mark.parametrize("data", DAMAGED.values(), ids=DAMAGED)
def test_a_damaged_file_stops_the_step_and_stays(step, data):
    run, path = step
    path.write_bytes(data)
    r = run()
    assert r.returncode != 0 and str(path) in r.stderr and "left as it is" in r.stderr
    assert "Traceback" not in r.stderr and len(r.stderr.strip().splitlines()) == 1
    assert path.read_bytes() == data and os.listdir(path.parent) == [path.name]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_file_that_cannot_be_read_stops_the_step_and_stays(step):
    run, path = step
    path.write_text('{"kept": 1}')
    path.chmod(0)
    r = run()
    path.chmod(0o600)
    assert r.returncode != 0 and str(path) in r.stderr and "Traceback" not in r.stderr
    assert path.read_text() == '{"kept": 1}'


@pytest.mark.parametrize("env", [None, []])
@pytest.mark.parametrize("run", [_token, _docker_token])
def test_a_token_step_leaves_a_settings_file_whose_env_is_no_object(tmp_path, run, env):
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"env": env}))
    r = run(path, tmp_path)
    assert r.returncode != 0 and "the token was not stored" in r.stderr and "Traceback" not in r.stderr
    assert json.loads(path.read_text()) == {"env": env}


def test_a_step_does_not_wait_for_a_settings_file_that_is_a_pipe(step):
    run, path = step
    os.mkfifo(path)
    r = run()
    assert r.returncode != 0 and str(path) in r.stderr and path.is_fifo()


def test_the_docker_sign_in_step_says_the_token_was_not_stored():
    script = """set -euo pipefail
        ai_picked() { echo claude; }; claude_logged_in() { return 1; }; run_as_ea_bot() { :; }
        say() { :; }; ask() { REPLY=2; }; ask_secret() { REPLY=made-up; }; log() { echo "log: $*"; }
        write_claude_token() { cat > /dev/null; return 1; }
        SETUP_ANSWERS=""
        """ + _function(ENTRYPOINT, "setup_claude_login") + "setup_claude_login\necho went on"
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert "log: the token was not stored" in r.stdout and r.stdout.endswith("went on\n"), r.stdout + r.stderr


def test_a_missing_file_starts_empty_and_a_sound_one_keeps_its_keys(step):
    run, path = step
    r = run()
    assert r.returncode == 0, r.stderr
    assert len(json.loads(path.read_text())) == 1
    path.write_text('{"kept": 1}')
    assert run().returncode == 0
    now = json.loads(path.read_text())
    assert now.pop("kept") == 1 and len(now) == 1


def test_the_check_of_the_mediation_flag_writes_nothing(tmp_path):
    path = tmp_path / "ea-config.json"
    for text, code in (("{half", 1), ('{"kept": 1}', 0)):
        path.write_text(text)
        assert _set_flag(path, tmp_path, "check").returncode == code and path.read_text() == text
    path.unlink()
    assert _set_flag(path, tmp_path, "check").returncode == 0 and not path.exists()


# ── the container ────────────────────────────────────────────────────

@pytest.fixture
def volume(tmp_path):
    spec = importlib.util.spec_from_file_location("ea_docker_prepare", ROOT / "deploy" / "docker" / "prepare_ea_dir.py")
    prep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prep)
    ea, claude, code = tmp_path / ".ea", tmp_path / ".claude", tmp_path / "code"
    for d in (ea / "config", ea / "auth", claude, code / "config"):
        d.mkdir(parents=True)
    (code / "config" / "ea-config.json").write_text('{"profile": "assistant"}')
    return lambda: prep.prepare(ea, claude, code, "reviewer", True), ea / "config" / "ea-config.json"


@pytest.mark.parametrize("data", DAMAGED.values(), ids=DAMAGED)
def test_a_container_start_leaves_a_damaged_config(volume, capsys, data):
    """The start goes on: the rest of the volume is prepared, and the line
    says how to start a new file."""
    start, path = volume
    path.write_bytes(data)
    start()
    said = capsys.readouterr().err
    assert path.read_bytes() == data and f"{path} is damaged, so it was left as it is" in said
    assert "--phase profile" in said and "mail mediation turned on" not in said
    assert (path.parents[2] / ".claude" / "settings.json").is_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_container_start_leaves_a_config_it_cannot_read(volume, capsys):
    start, path = volume
    path.write_text('{"ea_enabled": false}')
    path.chmod(0)
    start()
    path.chmod(0o600)
    said = capsys.readouterr().err
    assert path.read_text() == '{"ea_enabled": false}' and "not readable for ea-bot" in said
    assert f"agent mv {path} {path}.old" in said and "docker compose up -d" in said


@pytest.mark.parametrize("make", [Path.mkdir, os.mkfifo])
def test_a_container_start_leaves_a_config_that_is_no_plain_file(volume, capsys, make):
    """user_init.py stops on one too, so the line names the move."""
    start, path = volume
    make(path)
    start()
    said = capsys.readouterr().err
    assert path.exists() and not path.is_file()
    assert f"agent mv {path} {path}.old" in said and "docker compose up -d" in said and "user_init.py" not in said


def test_mediation_is_on_again_after_the_advice_for_a_damaged_config(volume, monkeypatch, capsys):
    """The advice ends with the start that turns it on in the new file."""
    start, path = volume
    path.write_text("{half")
    start()
    assert capsys.readouterr().err.rstrip().split("mail mediation")[0].count("docker compose up -d") == 1
    monkeypatch.syspath_prepend(str(ROOT / "scripts" / "install"))
    import user_init
    monkeypatch.setenv("EA_PRIVATE_DIR", str(path.parents[2] / "private"))
    for name in ("EA_DIR", "CONFIG_DIR", "STATE_DIR", "AUTH_DIR"):
        monkeypatch.setattr(user_init, name, getattr(user_init, name))
    user_init.use_ea_dir(path.parents[1])
    user_init.write_profile({"profile": "assistant"}, {})
    start()
    assert json.loads(path.read_text())["mail_mediation"] == {"enabled": True}


# ── the passkeys for Send ────────────────────────────────────────────

def _passkeys(path: Path, *args: str) -> subprocess.CompletedProcess:
    script = _function(GATE, "passkey_edit") + 'passkey_edit "$@"'
    return subprocess.run(["bash", "-c", script, "_", *args], input="{}", capture_output=True, text=True,
                          env=dict(os.environ, PY=sys.executable, GATE_TREE=str(ROOT), PASSKEYS=str(path)))


@pytest.mark.parametrize("data", [*DAMAGED.values(), b"{}", b'{"keys": null}'], ids=len)
def test_a_damaged_passkey_file_stays(tmp_path, data):
    path = tmp_path / "passkeys.json"
    path.write_bytes(data)
    for args in (("add", "show"), ("add", "install"), ("remove", "all")):
        r = _passkeys(path, *args)
        assert r.returncode != 0 and f"{path} cannot be read or is damaged" in r.stderr
        assert "Traceback" not in r.stderr
    assert path.read_bytes() == data and os.listdir(tmp_path) == [path.name]


def test_passkeys_start_empty_with_no_file(tmp_path):
    path = tmp_path / "passkeys.json"
    assert "the request is not a passkey" in _passkeys(path, "add", "show").stderr
    assert "no installed passkey has that code" in _passkeys(path, "remove", "all").stderr
    kept = [{"id": n, "public_key": n, "rp_id": "x.example", "origin": "https://x.example", "name": n}
            for n in ("one", "two")]
    path.write_text(json.dumps({"keys": kept}))
    sys.path.insert(0, str(ROOT / "preprocessor"))
    import graph_gate_passkey as pk
    r = _passkeys(path, "remove", pk.code_of("one"))
    assert r.returncode == 0, r.stderr
    assert [k["id"] for k in json.loads(path.read_text())["keys"]] == ["two"]


def test_a_passkey_file_with_one_damaged_entry_stays(tmp_path):
    """An edit would drop that entry: the device it stands for."""
    path = tmp_path / "passkeys.json"
    sound = {"id": "one", "public_key": "one", "rp_id": "x.example", "origin": "https://x.example", "name": "one"}
    path.write_text(json.dumps({"keys": [sound, dict(sound, id="two", public_key=7)]}))
    held = path.read_text()
    for args in (("add", "install"), ("remove", "all")):
        r = _passkeys(path, *args)
        assert r.returncode != 0 and f"{path} cannot be read or is damaged" in r.stderr
    assert path.read_text() == held


# ── the files with one KEY=value a line ──────────────────────────────

# Lines that are not all text. The locale makes grep look for them.
ODD = b"# caf\xe9\nB=\xff\nC=\0\n"
UTF8 = {"LC_ALL": "C.UTF-8"}


def _gate_setting(tmp_path: Path) -> subprocess.CompletedProcess:
    script = "set -uo pipefail\nchown(){ :; }\n" + _function(GATE, "die").replace("red", "echo") \
        + _function(GATE, "gate_setting") + "gate_setting NTFY_TOKEN 2\n"
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, GATE_ETC=str(tmp_path), GATE_ENV=str(tmp_path / "file"), GATE_USER="g", **UTF8))


def _set_secret(tmp_path: Path) -> subprocess.CompletedProcess:
    (tmp_path / "file").rename(tmp_path / "secrets.env")
    try:
        return subprocess.run(["bash", str(ROOT / "scripts" / "set-secret.sh"), "NTFY_TOKEN"], input="2\n", capture_output=True,
                              text=True, timeout=60, env=dict(os.environ, EA_PRIVATE_DIR=str(tmp_path), **UTF8))
    finally:
        (tmp_path / "secrets.env").rename(tmp_path / "file")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
@pytest.mark.parametrize("run", [_gate_setting, _set_secret])
def test_one_line_is_written_only_with_the_others_kept(tmp_path, run):
    path = tmp_path / "file"
    for held, now in (("NTFY_TOKEN=1\nB=1\n", "B=1\nNTFY_TOKEN=2\n"), ("NTFY_TOKEN=1\n", "NTFY_TOKEN=2\n")):
        path.write_text(held)
        r = run(tmp_path)
        assert r.returncode == 0 and path.read_text() == now, r.stderr
    path.write_bytes(b"NTFY_TOKEN=1\n" + ODD)
    r = run(tmp_path)
    assert r.returncode == 0 and path.read_bytes() == ODD + b"NTFY_TOKEN=2\n"
    assert run is _gate_setting or "(1 characters" in r.stdout
    path.write_text("NTFY_TOKEN=1\nB=1\n")
    path.chmod(0)
    r = run(tmp_path)
    path.chmod(0o600)
    assert r.returncode == 1 and "could not be read" in r.stdout + r.stderr
    assert path.read_text() == "NTFY_TOKEN=1\nB=1\n" and os.listdir(tmp_path) == ["file"]


def test_the_gate_keeps_the_owners_settings_at_the_next_enable(tmp_path):
    path = tmp_path / "gate.env"
    path.write_bytes(b"EA_GATE_MODE=observe\n" + ODD + b"GRAPH_CLIENT_ID=\xff\nEA_GATE_PASS_HOURS=9\n")
    script = "set -euo pipefail\nchown(){ :; }\n" + _function(GATE, "write_env") + "write_env enforce\n"
    r = subprocess.run(["bash", "-c", script], capture_output=True, timeout=60, env=dict(
        os.environ, GATE_ETC=str(tmp_path), GATE_ENV=str(path), GATE_USER="g", REAL_UID="1", GATE_HOME="/x", **UTF8))
    assert r.returncode == 0, r.stderr
    now = path.read_bytes().splitlines()
    assert now[0] == b"EA_GATE_MODE=enforce" and now[-2:] == [b"GRAPH_CLIENT_ID=\xff", b"EA_GATE_PASS_HOURS=9"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_the_git_credentials_are_replaced_only_when_they_were_read(tmp_path):
    [line] = re.findall(r'as_bot "(if \[ -f ~/\.git-credentials .*)" \\\n',
                        (ROOT / "deploy" / "install-overleaf-token.sh").read_text())
    script = f'as_bot() {{ bash -c "$1"; }}\nas_bot "{line}"'
    path = tmp_path / ".git-credentials"

    def run():
        return subprocess.run(["bash", "-c", script], capture_output=True, env=dict(os.environ, HOME=str(tmp_path), **UTF8))
    path.write_bytes(ODD + b"https://x@git.overleaf.com\n")
    assert run().returncode == 0 and path.read_bytes() == ODD
    other, overleaf = "https://x@other.example\n", "https://x@git.overleaf.com\n"
    for held, now in ((other + overleaf, other), (overleaf, "")):
        path.write_text(held)
        assert run().returncode == 0 and path.read_text() == now
    path.write_text(other)
    path.chmod(0)
    r = run()
    path.chmod(0o600)
    assert r.returncode != 0 and path.read_text() == other


# ── setup.sh records the mode ────────────────────────────────────────

def _record_step(tmp_path: Path, owner_io: str) -> subprocess.CompletedProcess:
    """The step of setup.sh as it stands, with an owner-io.sh of the test's."""
    text = SETUP.read_text()
    start = text.index("\nset +e\nPROFILE_JSON=")
    step = text[start:text.index("\n# Make scripts executable", start)]
    (tmp_path / "owner-io.sh").write_text("#!/bin/sh\n" + owner_io)
    (tmp_path / "owner-io.sh").chmod(0o755)
    (tmp_path / "ea" / "config").mkdir(parents=True, exist_ok=True)
    script = (f"set -euo pipefail\nid() {{ return 1; }}\n{_function(SETUP, 'config_write')}"
              f"{_function(SETUP, 'config_unread')}{step}\necho went on")
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                          env=dict(os.environ, EA_DIR=str(tmp_path / "ea"), OWNER_IO=str(tmp_path / "owner-io.sh"),
                                   SCRIPT_DIR=str(ROOT), PROFILE="assistant", PROFILE_ACTION="record"))


def test_setup_stops_with_the_reason_when_the_config_is_not_read(tmp_path):
    path = tmp_path / "ea" / "config" / "ea-config.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"ea_enabled": false}')
    r = _record_step(tmp_path, 'echo "made-up reason" >&2\nexit 1\n')
    assert r.returncode == 1 and "went on" not in r.stdout
    assert "left as it is: made-up reason. Fix: chmod go-w" in r.stderr and "--profile assistant again" in r.stderr
    path.write_text("{half")
    r = _record_step(tmp_path, 'cat "$2"\n')
    assert r.returncode == 1 and "it is damaged. Fix: move it away" in r.stderr
    assert path.read_text() == "{half"
    path.write_text('{"ea_enabled": false}')
    r = _record_step(tmp_path, '[ "$1" = write ] && exec cat > "$2"\ncat "$2"\n')
    assert r.returncode == 0 and "Profile recorded: assistant" in r.stdout and r.stdout.endswith("went on\n")
    assert json.loads(path.read_text()) == {"ea_enabled": False, "profile": "assistant", "profile_version": 2}


@pytest.mark.parametrize("text", ["", "{half", "[1]"])
def test_setup_records_no_mode_in_a_config_it_did_not_read(text):
    """A read that gave nothing usable prints no file to write."""
    program = _python(SETUP, 'd["profile_version"] = 2')
    args = [sys.executable, "-c", program, "assistant", "record", "", "", "0"]
    r = subprocess.run(args, input=text, capture_output=True, text=True)
    assert r.returncode not in (0, 3) and r.stdout == ""
    r = subprocess.run(args, input='{"ea_enabled": false}', capture_output=True, text=True)
    assert json.loads(r.stdout) == {"ea_enabled": False, "profile": "assistant", "profile_version": 2}


def _setup_stretch(tmp_path: Path, first: str, last: str, head: str) -> subprocess.CompletedProcess:
    """setup.sh from the line `first` to before the line `last`, after `head`."""
    text = SETUP.read_text()
    start = text.index("\n" + first)
    return subprocess.run(["bash", "-c", f"set -euo pipefail\n{head}\n{text[start:text.index(last, start)]}"],
                          capture_output=True, text=True, timeout=60,
                          env=dict(os.environ, EA_DIR=str(tmp_path / "ea"), SCRIPT_DIR=str(tmp_path / "code"),
                                   OWNER_IO=str(ROOT / "scripts" / "owner-io.sh"), PROFILE="assistant",
                                   OWNER_PRIVATE_DIR=str(tmp_path)))


def test_setup_stops_on_a_config_that_is_no_plain_file(tmp_path):
    for d in ("ea/config", "code/config"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "code" / "config" / "ea-config.json").write_text("{}")
    path = tmp_path / "ea" / "config" / "ea-config.json"
    os.mkfifo(path)
    r = _setup_stretch(tmp_path, 'for path in "$SCRIPT_DIR"/config/*', "\n# The mode lives in",
                       _function(SETUP, "config_write") + _function(SETUP, "config_unread"))
    assert r.returncode == 1 and path.is_fifo()
    assert f"could not read {path}" in r.stderr and "it is not a plain file. Fix: move it away" in r.stderr


@pytest.mark.parametrize("says,code", [("crontab: a made-up failure", 1), ("no crontab for you", 0),
                                       ("crontab: no crontab for you", 0)])   # Linux, macOS
def test_setup_replaces_a_cron_table_only_when_it_was_read(tmp_path, says, code):
    """Only "no crontab" is an empty table. Any other answer stops the run,
    with the entries saved."""
    head = """CRON_BEGIN="# begin"; CRON_END="# end"; REPLY=y; CRONTAB_ENTRIES="the entries"
        crontab() { if [ "$1" = -l ]; then echo "$SAYS" >&2; return 1; fi; cat > "$OWNER_PRIVATE_DIR/table"; }
        SAYS=""" + f"'{says}'"
    r = _setup_stretch(tmp_path, "CRONTAB_TEMPLATE=", "\n# 8. The chat bot service", head)
    assert r.returncode == code, r.stderr
    saved = tmp_path / "crontab-template.txt"
    if code:
        assert not (tmp_path / "table").exists() and saved.read_text() == "the entries\n"
        assert f"could not be read ({says})" in r.stderr and "--install-cron again" in r.stderr
    else:
        assert "the entries" in (tmp_path / "table").read_text() and not saved.exists()


def test_setup_keeps_every_line_of_a_cron_table(tmp_path):
    """The owner's own jobs stay, also one with a name that is not UTF-8."""
    own = b"0 1 * * * /usr/bin/backup /home/x/caf\xe9\n", b"0 2 * * * /x/run-agent.sh admissions-digest # \xe9\n"
    (tmp_path / "held").write_bytes(b"".join(own) + b"0 3 * * * /x/run-agent.sh morning-briefing\n")
    head = """CRON_BEGIN="# begin"; CRON_END="# end"; REPLY=y; CRONTAB_ENTRIES="the entries"; export LC_ALL=C.UTF-8
        crontab() { if [ "$1" = -l ]; then cat "$OWNER_PRIVATE_DIR/held"; else cat > "$OWNER_PRIVATE_DIR/table"; fi; }"""
    r = _setup_stretch(tmp_path, "CRONTAB_TEMPLATE=", "\n# 8. The chat bot service", head)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "table").read_bytes() == b"".join(own) + b"the entries\n"
