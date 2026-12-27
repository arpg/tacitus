"""A setup step that changes a JSON settings file starts empty only when the
file is not there. One that is there and is damaged, or cannot be read, stays
as it is, and one line names it and says what to do."""
import importlib.util
import json
import os
import re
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
           "not text": b'{"a": "\xff"}'}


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


def _set_flag(path: Path, tmp_path: Path, then: str = "") -> subprocess.CompletedProcess:
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "sudo").write_text('#!/bin/sh\nshift 2\nexec "$@"\n')   # sudo -u USER CMD...
    (fake / "sudo").chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}")
    return subprocess.run(["bash", "-c", f'{_function(MEDIATION, "set_flag")}\nCONFIG="$1"\nset_flag true{then}',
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


def test_a_missing_file_starts_empty_and_a_sound_one_keeps_its_keys(step):
    run, path = step
    r = run()
    assert r.returncode == 0, r.stderr
    assert len(json.loads(path.read_text())) == 1
    path.write_text('{"kept": 1}')
    assert run().returncode == 0
    now = json.loads(path.read_text())
    assert now.pop("kept") == 1 and len(now) == 1


def test_the_rollback_goes_on_without_the_flag(tmp_path):
    """The owner's kill file turns mediation off, not the flag."""
    path = tmp_path / "ea-config.json"
    path.write_text("{half")
    [line] = [ln.strip() for ln in _function(MEDIATION, "rollback").splitlines() if ln.strip().startswith("set_flag")]
    assert line.startswith("set_flag false || ylw ")
    r = _set_flag(path, tmp_path, " || true\necho went on")
    assert r.stdout == "went on\n" and path.read_text() == "{half"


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
    assert path.read_text() == '{"ea_enabled": false}' and "not readable for ea-bot" in capsys.readouterr().err


# ── the passkeys for Send ────────────────────────────────────────────

def _passkeys(path: Path, *args: str) -> subprocess.CompletedProcess:
    script = _function(GATE, "passkey_edit") + 'passkey_edit "$@"'
    return subprocess.run(["bash", "-c", script, "_", *args], input="{}", capture_output=True, text=True,
                          env=dict(os.environ, PY=sys.executable, GATE_TREE=str(ROOT), PASSKEYS=str(path)))


@pytest.mark.parametrize("data", [*DAMAGED.values(), b"{}", b'{"keys": null}'])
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


# ── setup.sh records the mode ────────────────────────────────────────

@pytest.mark.parametrize("text", ["", "{half", "[1]"])
def test_setup_records_no_mode_in_a_config_it_did_not_read(text):
    """A read that gave nothing usable prints no file to write."""
    program = _python(SETUP, 'd["profile_version"] = 2')
    args = [sys.executable, "-c", program, "assistant", "record", "", "", "0"]
    r = subprocess.run(args, input=text, capture_output=True, text=True)
    assert r.returncode not in (0, 3) and r.stdout == ""
    r = subprocess.run(args, input='{"ea_enabled": false}', capture_output=True, text=True)
    assert json.loads(r.stdout) == {"ea_enabled": False, "profile": "assistant", "profile_version": 2}
