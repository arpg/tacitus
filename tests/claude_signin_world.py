"""A scratch install for the tests of Claude Code's own sign-in from the chat
(test_claude_signin.py, test_claude_signin_ends.py, test_claude_signin_sent.py):
the `place` fixture, a tapped card, a sign-in in this process or in the bot's
child, and the looks at what is still running.

The made-up Claude Code is fake_claude_signin.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-claude-signin-")

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(HERE))

import pytest  # noqa: E402

import claude_login as C  # noqa: E402
import codex_harness  # noqa: E402
import fake_claude_signin as fake  # noqa: E402
import graph_actions as ga  # noqa: E402
import hosted_signin as H  # noqa: E402
import owner_trust  # noqa: E402
import sentinel  # noqa: E402

A, O = C.ASSISTANT, C.OWNER
OWNER_USED = C.owner_used       # the real one; `place` puts its own answer there
TOKEN = "made-up-kept-token"
OLD = {"email": "pat@example.test", "n": 1, "ends": None}
ENDS = "2099-01-02T03:04:05Z"


@pytest.fixture
def place(tmp_path, monkeypatch):
    """An owner process on a scratch install on Linux: the assistant's home
    and the owner's, each with a login and settings of its own, and one
    made-up Claude Code."""
    priv, bot, own, prog = (tmp_path / n for n in ("private", "bot", "own", "prog"))
    for d in (priv, bot, own):
        d.mkdir(mode=0o700)
    exe = fake.install(prog)
    for home in (bot, own):
        (home / ".claude").mkdir(mode=0o700)
        (home / ".claude" / "login.json").write_text(json.dumps(OLD))
        (home / ".local" / "bin").mkdir(parents=True)
        (home / ".local" / "bin" / "claude").symlink_to(exe)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("HOME", str(own))
    monkeypatch.setenv("EA_CLAUDE_BIN", str(exe))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("EA_CONTAINER", raising=False)
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_FILE", priv / "pending-confirmations.json")
    monkeypatch.setattr(ga, "PENDING_CONFIRMS_LOCK", priv / "pending-confirmations.lock")
    monkeypatch.setattr(codex_harness, "BOT_HOME", bot)
    monkeypatch.setattr(codex_harness, "_bot_env", lambda extra=None: ["env", "-i", f"HOME={bot}", "PATH=/usr/bin:/bin"])
    monkeypatch.setattr(H, "trusted_program", lambda key: str(exe))
    monkeypatch.setattr(C, "owner_used", lambda: True)
    monkeypatch.setattr(sentinel, "LOG_DIR", priv / "logs")

    class Place:
        private, homes = priv, {A: bot, O: own}
        folder = prog

        def how(self, **how):
            fake.install(prog, **how)

        def login(self, account=A):
            f = self.homes[account] / ".claude" / "login.json"
            return json.loads(f.read_text()) if f.exists() else None

        def keep_token(self, account=A, **more):
            f = self.homes[account] / ".claude" / "settings.json"
            f.write_text(json.dumps({"model": "made-up", "env": {C.TOKEN_VAR: TOKEN, "OTHER": "1"}, **more}))

        def settings(self, account=A):
            return json.loads((self.homes[account] / ".claude" / "settings.json").read_text())

        def notes(self, what="run"):
            return [json.loads(p.read_text()) for p in sorted(prog.glob(what + "-*"))]

        def everything(self):
            """Every name and byte under the scratch install but the made-up
            program's own answers, and what is in the pages."""
            out = []
            for p in sorted(tmp_path.rglob("*")):
                out.append(p.name)
                if p.is_file() and p not in (prog / "how.json", exe) and not p.is_symlink():
                    out.append(p.read_text(errors="replace"))
            return "\n".join(out)
    return Place()


def _card(accounts=(A,)) -> tuple[str, str]:
    nonce = H.new_card("claude", list(accounts))
    assert H.claim_card(nonce) == "ok"
    return nonce, ga._mint_confirmation(H.TOKEN_ACTION, nonce, "made-up tap")


def _run(accounts=(A,), codes=(fake.CODE,), request=None, then_close=False):
    """A tapped card's sign-in in this process, with a person who pastes
    `codes` one for each question; None closes the card, and `then_close`
    closes it right after the first code."""
    nonce, token = _card(accounts)
    lines, left, (r, w) = [], list(codes), os.pipe()
    opened = [True]

    def emit(line):
        lines.append(line)
        if line["status"] == "ask" and left:
            code = left.pop(0)
            if code is None:
                os.close(w)
                opened[0] = False
            else:
                os.write(w, (code + "\n").encode())
                if then_close:
                    os.close(w)
                    opened[0] = False
    try:
        return H.run(request or {"token": token, "nonce": nonce}, r, emit), lines
    finally:
        os.close(r)
        if opened[0]:
            os.close(w)


def _alive(pid: int) -> bool:
    """Asked of `ps`, which a Mac has too."""
    said = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(said) and not said.startswith("Z")


def _gone(pid: int) -> bool:
    end = time.time() + 8
    while _alive(pid) and time.time() < end:
        time.sleep(0.02)
    return not _alive(pid)


def _lost(place, ago=0):
    """The bot's log says that a turn met a login that is refused."""
    (place.private / "logs").mkdir(exist_ok=True)
    at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - ago))
    (place.private / "logs" / sentinel.BOT_LOG).write_text(f"{at},000 ERROR [mono] ea-bot's {sentinel.LOGIN_LOST_MARKER}\n")


def _spawn(place, monkeypatch, **sets):
    """The bot's child as it runs, on the scratch install of `place`.
    `sets`: numbers of hosted_signin that this child has in place of its own."""
    start = ("import os, sys; sys.path.insert(0, %r); import hosted_signin as H, claude_login as C, codex_harness, "
             "owner_trust, graph_actions as ga; from pathlib import Path; "
             "bot, priv = %r, Path(os.environ['EA_PRIVATE_DIR']); sys.platform = 'linux'; "
             "owner_trust.is_owner_process = lambda: True; codex_harness.BOT_HOME = Path(bot); "
             "codex_harness._bot_env = lambda e=None: ['env', '-i', 'HOME=' + bot, 'PATH=/usr/bin:/bin']; "
             "ga.PENDING_CONFIRMS_FILE = priv / 'pending-confirmations.json'; "
             "ga.PENDING_CONFIRMS_LOCK = priv / 'pending-confirmations.lock'; "
             "vars(H).update(%r); "
             "raise SystemExit(H.main(['run']))") % (str(REPO / "preprocessor"), str(place.homes[A]), sets)
    return lambda: subprocess.Popen([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, bufsize=1, start_new_session=True)


def _bot(place, monkeypatch, on_ask, **sets):
    """The bot's side of a tapped card: (the sign-in's end, the Live)."""
    live = H.Live(_spawn(place, monkeypatch, **sets))
    nonce, token = _card()
    assert live.take("claude", nonce, "C1", "m1")
    return live.run(token, lambda line: on_ask(live, nonce, line)), live
