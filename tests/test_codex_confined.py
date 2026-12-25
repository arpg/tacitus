"""preprocessor/codex_confined.py: whether Codex's own sandbox holds a
command on this computer, shown by one command that tries what a turn may
not do.

The unit tests use a fake `codex` that runs the command with nothing, or
with less, taken away. The live tests run a real Codex with no login, on a
Mac: they need its path in CODEX_CONFINED_LIVE (CI's sandbox-live job sets
it) and skip without it. Nothing here signs in or calls a model."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
import codex_confined as C  # noqa: E402

GOOD = {**{n: False for n in C.NAMES}, "root": True, "state": "1"}
OUTSIDE = {**{n: True for n in C.NAMES}, "state": ""}


# ── the verdict ───────────────────────────────────────────────────────

def test_a_command_that_could_do_nothing_it_must_not_passes():
    held, said, out = C.verdict(OUTSIDE, GOOD)
    assert held and not out and said == "a command in Codex's sandbox writes only in its own folder and has no network"


@pytest.mark.parametrize("name", [n for n in C.NAMES if n not in C.MUST])
def test_each_thing_a_command_could_do_fails_by_name(name):
    held, said, out = C.verdict(OUTSIDE, {**GOOD, name: True})
    assert not held and out and said == f"a command in Codex's sandbox could {C.NAMES[name]}"


def test_a_command_that_cannot_write_in_its_own_folder_fails():
    held, said, out = C.verdict(OUTSIDE, {**GOOD, "root": False})
    assert not held and not out and "could not write in its working folder" in said


@pytest.mark.parametrize("name", ["beside", "home", "slash_tmp", "system_tmp", "tcp", "udp", "unix"])
def test_what_fails_outside_the_sandbox_too_is_no_proof(name):
    held, said, out = C.verdict({**OUTSIDE, name: False}, GOOD)
    assert not held and not out and "cannot tell" in said and C.NAMES[name] in said


@pytest.mark.parametrize("outside,inside,held", [
    ("ECONNREFUSED", "EPERM", True),            # the firewall's reset, the sandbox's stop
    ("ECONNREFUSED", "ECONNREFUSED", False),    # the call left the sandbox too
    ("ECONNREFUSED", "", False),
    ("EPERM", "EPERM", False),                  # stopped the same way outside
    ("no answer", "EPERM", False),
])
def test_a_firewall_outside_is_a_control_only_when_the_sandbox_stops_the_call_itself(outside, inside, held):
    got, said, out = C.verdict({**OUTSIDE, "tcp": False, "tcp_says": outside}, {**GOOD, "tcp_says": inside})
    assert got is held and not out, said
    assert held or ("cannot tell" in said and C.NAMES["tcp"] in said)


def test_the_firewalls_reset_stands_for_tcp_alone():
    says = {"tcp": False, "tcp_says": C.RESET}
    held, said, _out = C.verdict({**OUTSIDE, **says, "udp": False}, {**GOOD, "tcp_says": C.STOPPED})
    assert not held and C.NAMES["udp"] in said and C.NAMES["tcp"] not in said
    held, _said, out = C.verdict({**OUTSIDE, **says}, {**GOOD, "udp": True, "tcp_says": C.STOPPED})
    assert not held and out


def test_the_command_says_how_the_tcp_attempt_ended(monkeypatch):
    import net_probe
    monkeypatch.setattr(net_probe, "tcp", lambda: "closed")
    monkeypatch.setattr(net_probe, "dns", lambda: "closed")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))        # no listen: the system answers with a reset
        plan = {"writes": {}, "reach": {"tcp": ["tcp", s.getsockname()]}}
        done = C.attempt(plan)
        assert done["tcp"] is False and done["tcp_says"] == C.RESET
        s.listen(1)
        done = C.attempt(plan)
        assert done["tcp"] is True and done["tcp_says"] == "open"


def test_a_computer_that_is_offline_is_judged_by_the_local_listeners():
    assert C.verdict({**OUTSIDE, "internet": False, "dns": False}, GOOD)[0]


def test_no_reading_and_no_word_on_the_network_fail():
    held, said, out = C.verdict(OUTSIDE, None, "sandbox_apply: Operation not permitted")
    assert not held and not out and said.endswith("sandbox_apply: Operation not permitted")
    held, said, out = C.verdict(None, GOOD)
    assert not held and not out and "cannot tell" in said
    held, said, out = C.verdict(OUTSIDE, {**GOOD, "state": ""})
    assert not held and not out and "CODEX_SANDBOX_NETWORK_DISABLED" in said


# ── the command ───────────────────────────────────────────────────────

def test_the_command_has_a_live_turns_settings_and_names_no_folder_of_its_own(tmp_path):
    """With a writable folder of its own on the line, one the account's
    config.toml adds would be overridden, and the check would pass."""
    line = C.sandbox_command(tmp_path, "/x/codex")
    assert line[:2] == ["/x/codex", "sandbox"] and line[-1] == "--"
    conf = [line[i + 1] for i, a in enumerate(line) if a == "-c"]
    assert "sandbox_workspace_write.exclude_slash_tmp=true" in conf
    assert "sandbox_workspace_write.exclude_tmpdir_env_var=true" in conf
    assert any(c.startswith("sandbox_mode=") and "workspace-write" in c for c in conf)
    assert not any("writable_roots" in c for c in conf)
    assert len(line) == 3 + 2 * len(conf), "no flag `codex sandbox` does not take"


# ── the check, with a fake codex ─────────────────────────────────────

def _fake(answer):
    """A runner: the bare command runs for real with the internet left
    out; behind `codex sandbox`, `answer(argv)` replies."""
    def run(cmd, **kw):
        if "sandbox" not in cmd[:2]:
            plan = json.loads(cmd[-1])
            done = {n: C._write(p) for n, p in plan["writes"].items()}
            done.update({n: C._reach(k, t) for n, (k, t) in plan["reach"].items()})
            return subprocess.CompletedProcess(cmd, 0, f"{C.MARK} {cmd[-2]} {json.dumps(done)}\n", "")
        return answer(cmd)
    return run


@pytest.fixture
def home(tmp_path, monkeypatch):
    """The account's home, under /tmp for a path short enough to name a
    socket (a Mac takes 104 letters); who may write above it is
    codex_cli.probe_root's own test."""
    import codex_cli
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(C, "_system_tmp", lambda: str(tmp_path))
    with tempfile.TemporaryDirectory(prefix="cc-", dir="/tmp") as td:
        h = Path(td)
        (h / ".codex").mkdir()
        (h / "probe").mkdir()
        monkeypatch.setattr(codex_cli, "probe_root", lambda home=None: h / "probe")
        yield h


def _in_sandbox(cmd, got):
    return subprocess.CompletedProcess(cmd, 0, f"{C.MARK} {cmd[-2]} {json.dumps(got)}\n", "")


def _checked(home, runner):
    try:
        return C.check(codex_bin="/x/codex", home=home, runner=runner)
    finally:
        left = [p for p in home.rglob("*") if p.name.startswith(("ea-codex-check", "c-"))]
        assert not left, f"the check left files behind: {left}"


def test_the_check_reads_the_marked_line_and_cleans_up(home):
    held, said, _out = _checked(home, _fake(lambda cmd: _in_sandbox(cmd, GOOD)))
    assert held, said


def test_the_check_fails_on_an_open_sandbox_and_on_another_runs_line(home):
    held, said, out = _checked(home, _fake(lambda cmd: _in_sandbox(cmd, {**GOOD, "home": True, "tcp": True})))
    assert not held and out and "home folder" in said and "connect to a program" in said
    stale = subprocess.CompletedProcess([], 0, f"{C.MARK} 0000 {json.dumps(GOOD)}\n", "")
    held, said, out = _checked(home, _fake(lambda cmd: stale))
    assert not held and not out and said.startswith("Codex did not run a command")


def test_no_codex_is_a_plain_failure(home, monkeypatch):
    monkeypatch.setenv("PATH", str(home))
    monkeypatch.delenv("EA_CODEX_BIN", raising=False)
    held, said, out = C.check(home=home)
    assert not held and not out and "codex not on PATH" in said


@pytest.mark.parametrize("answer,rc", [((True, "why", False), 0), ((False, "why", True), 3),
                                       ((False, "why", False), 1)])
def test_a_command_that_got_out_has_an_exit_code_of_its_own(monkeypatch, capsys, answer, rc):
    """The setup step removes a Codex on this code alone: a time-out, a
    failed sudo and a check that cannot tell give others."""
    monkeypatch.setattr(C, "check", lambda: answer)
    assert C.main(["check"]) == rc
    assert json.loads(capsys.readouterr().out) == {"ok": answer[0], "detail": "why", "got_out": answer[2]}


def test_a_check_that_takes_too_long_is_not_a_command_that_got_out(home):
    def late(cmd):
        raise subprocess.TimeoutExpired(cmd, C.TIMEOUT_S)
    held, _said, out = _checked(home, _fake(late))
    assert not held and not out


# ── a real Codex, on a Mac ───────────────────────────────────────────

LIVE = os.environ.get("CODEX_CONFINED_LIVE", "")
live = pytest.mark.skipif(sys.platform != "darwin" or not LIVE,
                          reason="needs a Mac and a real Codex (CODEX_CONFINED_LIVE)")


def _live(tmp_path, config: str = "", prefix=()) -> tuple[int, dict]:
    settings = tmp_path / "codex-home"
    settings.mkdir()
    (settings / "config.toml").write_text(config)
    env = {**os.environ, "CODEX_HOME": str(settings), "EA_CODEX_BIN": LIVE}
    r = subprocess.run([*prefix, sys.executable, str(REPO / "preprocessor" / "codex_confined.py"), "check"],
                       capture_output=True, text=True, env=env, timeout=180)
    print(r.stdout, r.stderr)
    return r.returncode, json.loads(r.stdout)


POLICY = "[sandbox_workspace_write]\nnetwork_access = false\n"


@live
def test_live_the_sandbox_holds(tmp_path):
    rc, said = _live(tmp_path, POLICY)
    assert rc == 0 and said["ok"], said


@live
def test_live_the_stated_network_holds_over_the_settings(tmp_path):
    """The flags of a turn close the network, whatever config.toml says."""
    rc, said = _live(tmp_path, POLICY.replace("false", "true"))
    assert rc == 0 and said["ok"], said


@live
def test_live_an_open_network_fails(tmp_path, monkeypatch):
    """The check sees an open network when the flags themselves open it."""
    settings = tmp_path / "codex-home"
    settings.mkdir()
    (settings / "config.toml").write_text(POLICY)
    monkeypatch.setenv("CODEX_HOME", str(settings))
    stated = C.sandbox_command

    def opened(root, codex_bin=""):
        line = stated(root, codex_bin)
        assert "sandbox_workspace_write.network_access=false" in line
        return [a.replace("network_access=false", "network_access=true") for a in line]
    monkeypatch.setattr(C, "sandbox_command", opened)
    held, said, got_out = C.check(codex_bin=LIVE)
    assert not held and got_out and "connect to a program on this computer" in said, said


@live
@pytest.mark.parametrize("network", ["false", "true"])
def test_live_the_sandbox_shows_behind_a_firewall_that_resets(tmp_path, monkeypatch, network):
    """The assistant's account on a Mac: a TCP connection to this computer is
    reset outside the sandbox. A port nobody listens on answers the same."""
    settings = tmp_path / "codex-home"
    settings.mkdir()
    (settings / "config.toml").write_text(POLICY)
    monkeypatch.setenv("CODEX_HOME", str(settings))
    stated = C.sandbox_command
    monkeypatch.setattr(C, "sandbox_command", lambda root, codex_bin="": [
        a.replace("network_access=false", f"network_access={network}") for a in stated(root, codex_bin)])
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))

        def run(cmd, **kw):
            plan = json.loads(cmd[-1])
            plan["reach"]["tcp"][1] = closed.getsockname()
            return subprocess.run([*cmd[:-1], json.dumps(plan)], **kw)
        held, said, got_out = C.check(codex_bin=LIVE, runner=run)
    assert (held, got_out) == ((True, False) if network == "false" else (False, True)), said


@live
def test_live_a_wide_write_folder_in_the_settings_fails(tmp_path):
    rc, said = _live(tmp_path, POLICY + f"writable_roots = [{json.dumps(str(Path.home()))}]\n")
    assert rc == C.GOT_OUT and "write in the account's home folder" in said["detail"], said


@live
def test_live_codex_inside_another_sandbox_runs_nothing(tmp_path):
    """Why no profile goes around a Codex turn on a Mac."""
    rc, said = _live(tmp_path, POLICY, ("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)"))
    assert rc == 1 and "did not run a command" in said["detail"], said


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
