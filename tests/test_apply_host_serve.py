"""deploy/apply-host.sh, the web chat's step: which route of tailscale
serve it finds, makes, and leaves as it is."""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from apply_host_fakes import (ROOT, SERVE_FIXTURES, TYPED, WEB_LOGIN, WEB_URL,  # noqa: E402
                              _host, _logged, _on_a_terminal, serve_config, serve_fixture, served, socket_at)


def _serve_section(script, env) -> str:
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split("The install's root steps", 1)[1].split("Checking this machine", 1)[0]


DONE = r"^  done   the web chat on your tailnet$"
TO_DO = "to do  the web chat on your tailnet"


def _chat_socket(owner) -> Path:
    return owner / ".ea-private" / "webchat-serve.sock"


def test_a_route_to_the_chats_socket_is_done_and_is_never_moved_back_to_tcp(tmp_path):
    """A host that moved tailscale serve to the chat's Unix socket: the web
    chat step is done, --plan says which route it found, and a full run
    never calls tailscale serve, so the route stays on the socket. The
    status is a config with a second listener, as a real host prints."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    route = serve_fixture("socket.json", sock)
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert "on a private Unix socket, the strong way" in section
    assert TO_DO not in section and "http://127.0.0.1" not in section
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert "Step 5 of 5: the cron lines" in out and "the web chat on your tailnet" not in out.split("Step 1 of 5")[1]
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.json").read_text() == route
    # the same route while the chat is down: still done, and the line says the socket is not there
    sock.unlink()
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M) and "the socket is not there now" in section


def test_the_status_of_a_real_tailscale_reads_as_the_hand_written_one_does(tmp_path):
    """The files named `captured-<version>-*` are the output of `tailscale
    serve status --json` from a real client (host name and socket path made
    up, every other byte kept). The root step reads them as it reads the
    hand-written configs; the 1.106.4 socket capture is the same bytes
    as the hand-written one."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    captured = sorted(p.name for p in SERVE_FIXTURES.glob("captured-*.json"))
    assert {n.rsplit("-", 1)[1] for n in captured} >= {"socket.json", "tcp.json"}, captured
    for name in captured:
        kind = name.rsplit("-", 1)[1]
        if name == "captured-1.106.4-socket.json":
            assert serve_fixture(name, sock) == serve_fixture(kind, sock), name
        (state / "serve.json").write_text(serve_fixture(name, sock))
        section = _serve_section(script, env)
        assert re.search(DONE, section, re.M), (name, section)
        if kind == "socket.json":
            assert "on a private Unix socket, the strong way" in section, name
        else:
            assert "over loopback TCP, the weaker way" in section, name


def test_only_the_handler_on_the_chats_own_port_and_path_counts(tmp_path):
    """The check read the status as text and took any line with `unix:` on
    the chat's path, or the chat's TCP target anywhere, for the chat's
    route. It reads the config: the handler on exactly the chat's HTTPS
    port and path, and its target exactly."""
    script, env, log, state, owner = _host(tmp_path)
    sock = socket_at(_chat_socket(owner))
    # the chat's socket on another port, and on another path: not the chat's route
    (state / "serve.json").write_text(serve_fixture("elsewhere.json", sock))
    assert TO_DO in _serve_section(script, env)
    (state / "serve.json").write_text(serve_config(f"unix:{sock}", path="/other"))
    assert TO_DO in _serve_section(script, env)
    # the chat's TCP target as the start of another one, on another port
    (state / "serve.json").write_text(serve_config("http://127.0.0.1:8470/chatty", port=443, path="/chatty"))
    assert TO_DO in _serve_section(script, env)
    # the chat's socket path as the start of another path
    (state / "serve.json").write_text(serve_config(f"unix:{sock}.evil"))
    section = _serve_section(script, env)
    assert TO_DO in section and f"no socket is at unix:{sock}.evil" in section
    assert "the strong way" not in section
    # another program on the chat's own address
    (state / "serve.json").write_text(serve_config("http://127.0.0.1:9999/chat"))
    section = _serve_section(script, env)
    assert TO_DO in section and "it proxies to http://127.0.0.1:9999/chat, which is not the chat" in section
    # the right socket, open to the public internet
    (state / "serve.json").write_text(serve_fixture("funnel.json", sock))
    section = _serve_section(script, env)
    assert TO_DO in section and "Funnel is on for it" in section
    assert "sudo tailscale funnel --https=8444 off" in section and "the strong way" not in section
    # the TCP route among other listeners
    (state / "serve.json").write_text(serve_fixture("tcp.json"))
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M) and "over loopback TCP, the weaker way" in section


def test_another_socket_of_yours_warns_and_one_in_the_assistants_home_fails(tmp_path):
    """A socket route that is not the chat's own counted as done and
    "strong" whatever the socket. One of yours, in a folder only you can
    write, is left and named with the line that moves it. One in the
    assistant's home is not taken: the step fails and changes nothing."""
    script, env, log, state, owner = _host(tmp_path)
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    calls = len(_logged(log))
    mine = socket_at(tmp_path / "srv" / "chat.sock")
    mine.parent.chmod(0o700)
    (state / "serve.json").write_text(serve_config(f"unix:{mine}"))
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert f"on unix:{mine}, a socket of yours that is not the chat's own" in section
    fix = f"sudo tailscale serve --bg --https=8444 --set-path /chat unix:{_chat_socket(owner)}"
    assert fix in section and "the strong way" not in section
    # and on a run without --plan, in one line
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "The install's root steps: all done." in r.stdout
    assert f"a socket of yours that is not the chat's own" in r.stdout and fix in r.stdout
    # the same folder, open to another account
    mine.parent.chmod(0o777)
    section = _serve_section(script, env)
    assert TO_DO in section and "another account can write the folder" in section
    mine.parent.chmod(0o700)
    # a socket in the assistant's home
    theirs = socket_at(tmp_path / "bot" / "run" / "chat.sock")
    route = serve_config(f"unix:{theirs}")
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert TO_DO in section and f"is inside {tmp_path / 'bot'}, which the assistant controls" in section
    assert "the strong way" not in section
    rc, out = _on_a_terminal(script, env, "yes\n")
    assert rc == 1, out
    assert "nothing was published or changed" in out and "the web chat on your tailnet: failed" in out
    assert len(_logged(log)) == calls and (state / "serve.json").read_text() == route


def test_a_route_over_tcp_is_left_as_it_is_and_every_run_prints_the_line_that_moves_it(tmp_path):
    """An install from before the socket: the step counts as done, so an
    update changes nothing by itself; --plan and a plain run both say the
    route is the weaker one and print the line that moves it."""
    script, env, log, state, owner = _host(tmp_path)
    route = serve_config("http://127.0.0.1:8470/chat")
    (state / "serve.json").write_text(route)
    section = _serve_section(script, env)
    assert re.search(DONE, section, re.M), section
    assert "over loopback TCP, the weaker way, and this step leaves it so" in section
    fix = f"sudo tailscale serve --bg --https=8444 --set-path /chat unix:{_chat_socket(owner)}"
    assert fix in section
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert not any(ln.startswith("tailscale") for ln in _logged(log)), _logged(log)
    assert (state / "serve.json").read_text() == route
    r = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "The install's root steps: all done." in r.stdout, r.stdout + r.stderr
    assert "the web chat: tailscale serve reaches it over loopback TCP, the weaker way" in r.stdout
    assert fix in r.stdout


def test_a_tailscale_that_takes_no_socket_target_gets_tcp_with_the_reason(tmp_path):
    script, env, log, state, owner = _host(tmp_path)
    (state / "no-unix").touch()
    rc, out = _on_a_terminal(script, env, TYPED)
    assert rc == 0, out
    assert "did not take the chat's private socket as a target" in out
    assert "Publishing over loopback TCP instead, the weaker way" in out
    # the step's own line says which way it went
    assert "the web chat on your tailnet: done over loopback TCP, the weaker way" in out
    calls = [ln for ln in _logged(log) if ln.startswith("tailscale")]
    assert [c.rsplit(" ", 1)[1].split(":", 1)[0] for c in calls] == ["unix", "http"], calls
    assert served(state) == "http://127.0.0.1:8470/chat"


def _seeded(owner, **web) -> None:
    """Your private chat.json, as the hardening writes it."""
    f = owner / ".ea-private" / "chat.json"
    f.write_text(json.dumps({"frontend": "web", "web": {"port": 8470, "public_url": WEB_URL,
                                                        "tailscale_login": WEB_LOGIN, **web}}))
    f.chmod(0o600)


def _drive(script, env, call: str):
    """Run `call` with the script's own functions, as root on the fake
    host: the script up to where it starts its steps, then the call."""
    src = Path(script).read_text()
    head = src[:src.index('INSTALL_FAILED=""\ninstall_steps || exit 1')]
    return subprocess.run(["bash", "-c", head + "\n" + call, str(script)], capture_output=True, text=True,
                          env=env, stdin=subprocess.DEVNULL)


RUN_SERVE = 'read_plan; unit_run web-serve; echo "rc=$? note=$UNIT_NOTE"'


def _serve_calls(log) -> list[str]:
    return [ln.rsplit(" ", 1)[1] for ln in _logged(log) if ln.startswith("tailscale serve")]


def test_the_step_itself_never_replaces_a_route_that_appeared_after_the_listing(tmp_path):
    """unit_run's own guard, reached with a route that was not there when
    the steps were listed: either kind is left, and no `tailscale serve`
    call is made."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    for route, said in ((serve_fixture("socket.json", _chat_socket(owner)), "the chat's private Unix socket"),
                        (serve_fixture("tcp.json"), "over loopback TCP, the weaker way")):
        (state / "serve.json").write_text(route)
        r = _drive(script, env, RUN_SERVE)
        assert "rc=0 note=\n" in r.stdout and "left as it is: " in r.stdout and said in r.stdout, r.stdout + r.stderr
        assert _serve_calls(log) == [] and (state / "serve.json").read_text() == route
    # a route it does not take is not replaced either
    route = serve_config("http://127.0.0.1:9999/chat")
    (state / "serve.json").write_text(route)
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "nothing was published or changed" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == [] and (state / "serve.json").read_text() == route
    # with no route it publishes on the socket
    (state / "serve.json").unlink()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0 note=\n" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == [f"unix:{_chat_socket(owner)}"]


def test_a_status_that_cannot_be_read_is_not_no_route(tmp_path):
    """A failed `tailscale serve status` read as "no route", so a host with
    the socket route could reach the publish, and its TCP fallback. It is
    unknown: the step is not done, publishes nothing and fails."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    (state / "serve.json").write_text(serve_fixture("socket.json", _chat_socket(owner)))
    (state / "status-fails").touch()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "the route could not be read" in r.stdout, r.stdout + r.stderr
    assert "nothing was published or changed" in r.stdout and _serve_calls(log) == []
    section = _serve_section(script, env)
    assert TO_DO in section and "the route could not be read" in section
    # an answer that is not the serve config is unknown too
    (state / "status-fails").unlink()
    (state / "serve.json").write_text("Warning: client version != tailscaled server version\n")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and _serve_calls(log) == [], r.stdout + r.stderr


def test_only_the_refusal_of_a_socket_target_falls_back_to_tcp(tmp_path):
    """Any failure of the socket call was read as "an older release" and
    answered with a TCP publish. Only that release's refusal is; another
    error (a busy port, a daemon that restarts) stops the step with
    nothing published."""
    script, env, log, state, owner = _host(tmp_path)
    _seeded(owner)
    (state / "unix-error").write_text("error: listener already exists for port 8444\n")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "listener already exists for port 8444" in r.stdout, r.stdout + r.stderr
    assert "nothing was published over TCP" in r.stdout
    assert _serve_calls(log) == [f"unix:{_chat_socket(owner)}"] and not (state / "serve.json").exists()
    # the release's own refusal: TCP, and the result says so
    (state / "unix-error").unlink()
    (state / "no-unix").touch()
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0 note= over loopback TCP, the weaker way" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log)[1:] == [f"unix:{_chat_socket(owner)}", "http://127.0.0.1:8470/chat"]


def test_the_route_is_built_from_your_private_chat_settings_only(tmp_path):
    """Root gave tailscale serve values read from the assistant's copy of
    the config. The step runs only once your private chat.json exists, and
    takes its values from that file."""
    script, env, log, state, owner = _host(tmp_path, web={"port": 8471})
    r = _drive(script, env, RUN_SERVE)
    assert "rc=1" in r.stdout and "waits for your private chat settings" in r.stdout, r.stdout + r.stderr
    assert _serve_calls(log) == []
    # chat.json names another port and turns the socket off: those are the values used
    _seeded(owner, port=8472, unix_socket="")
    r = _drive(script, env, RUN_SERVE)
    assert "rc=0" in r.stdout and _serve_calls(log) == ["http://127.0.0.1:8472/chat"], r.stdout + r.stderr


def test_a_socket_the_assistant_could_open_is_refused_before_anything_runs(tmp_path):
    """With no private chat.json yet the plan reads the assistant's copy of
    the config. A socket path there, or a store the socket lies beside, in
    the assistant's tree or home or in a folder anyone can write, gave root
    that path for `tailscale serve`. It is a refusal: nothing runs."""
    wide = tmp_path / "wide"
    wide.mkdir()
    wide.chmod(0o777)
    for n, (web, word) in enumerate((
            ({"unix_socket": str(tmp_path / "h0" / "owner" / ".ea" / "run" / "c.sock")}, "which the resident controls"),
            ({"unix_socket": "/home/ea-bot/run/c.sock"}, "which the resident controls"),
            ({"store_path": str(wide / "webchat.sqlite")}, "mode 0o777"))):
        script, env, log, state, owner = _host(tmp_path / f"h{n}", web=web)
        r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "setup's config cannot be taken as it is" in r.stdout and word in r.stdout, r.stdout
        assert "unix:" not in r.stdout and "the web chat on your tailnet" not in r.stdout
        rc, out = _on_a_terminal(script, env, TYPED)
        assert rc == 1 and "Nothing was changed." in out and word in out, out
        assert _logged(log) == [] and not (state / "serve.json").exists()


def test_the_macos_order_keeps_tcp_and_leaves_a_route_it_finds():
    """macOS has no socket of the chat's: its order publishes over TCP
    only, behind the same read of the route (tests/test_apply_host_macos_serve.py
    runs it)."""
    mac = (ROOT / "deploy" / "apply-host-macos.sh").read_text()
    step = mac.split("mac_run(){")[1].split("    web-serve)")[1].split("    services)")[0]
    assert "unix:" not in step and step.index('serve_read "$ts"') < step.index('"$ts" serve --bg')
