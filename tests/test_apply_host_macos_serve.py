"""deploy/apply-host.sh on macOS: the web chat's route on the tailnet, read
from the config when it is there.

The fake Mac is in tests/apply_host_macos_fakes.py.
"""
import os
import subprocess

import pytest

from apply_host_fakes import _logged, _on_a_terminal, serve_config, serve_fixture
from apply_host_macos_fakes import _installed_mac

pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="the owner is the test's user, never root")


def _mac_plan_section(script, env) -> str:
    r = subprocess.run(["bash", str(script), "--plan"], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout.split("The install's root steps on macOS", 1)[1].split("Checking this machine", 1)[0]


def test_on_a_mac_a_route_that_is_there_is_read_from_the_config_and_left(tmp_path):
    """A Mac publishes over loopback TCP. A route you moved to a socket of
    your own counts as done and is named; a route on the chat's address
    that is not the chat, or a status that cannot be read, is not "no
    route": the step publishes nothing over it."""
    script, env, log, state, owner = _installed_mac(tmp_path)
    assert "tailscale serve reaches it over loopback TCP" in _mac_plan_section(script, env)
    (state / "serve.json").write_text(serve_fixture("tcp.json"))
    section = _mac_plan_section(script, env)
    assert "  done   the web chat on your tailnet" in section and "over loopback TCP" in section
    # the chat's own path on a socket target
    (state / "serve.json").write_text(serve_fixture("socket.json", owner / ".ea-private" / "webchat-serve.sock"))
    section = _mac_plan_section(script, env)
    assert "  done   the web chat on your tailnet" in section and "private Unix socket" in section
    calls = len(_logged(log))
    for route, said in ((serve_config("http://127.0.0.1:9999/chat"), "which is not the chat"), (None, "could not be read")):
        if route is None:
            (state / "status-fails").touch()
        else:
            (state / "serve.json").write_text(route)
        assert "to do  the web chat on your tailnet" in _mac_plan_section(script, env)
        rc, out = _on_a_terminal(script, env, "yes\n")
        assert rc == 1, out
        assert said in out and "nothing was published or changed" in out
        assert "the web chat on your tailnet: failed" in out and len(_logged(log)) == calls
