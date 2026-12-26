"""A made-up Codex for the sign-in tests (test_hosted_signin.py): no
network, no account, made-up logins.

`install(folder, how)` writes npm's layout: `codex` in `folder` links to a
launcher in the package, and the launcher starts the program, which answers
`--version`, `login status` and `login --device-auth` as Codex does. `how` says what the
device sign-in prints and does; the program waits for the file `approve`
beside it before it writes the login, as the real one waits for OpenAI.
"""
from __future__ import annotations

import base64
import json
import platform
from pathlib import Path

LINK = "https://auth.openai.com/codex/device"
CODE = "ABCD-12345"

SCRIPT = r'''#!/usr/bin/python3
import json, os, pathlib, signal, subprocess, sys, time
here = pathlib.Path("@HERE@")
how = json.loads((here / "how.json").read_text())
home = pathlib.Path(os.environ.get("CODEX_HOME") or pathlib.Path(os.environ["HOME"]) / ".codex")
args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli 9.9.9"); raise SystemExit
if args == ["login", "status"]:
    # `refuses`: a login that the program does not take, by a part of its text.
    if (home / "auth.json").exists() and how.get("refuses", "\0") not in (home / "auth.json").read_text():
        print("Logged in using ChatGPT"); raise SystemExit
    print("Not logged in"); raise SystemExit(1)
assert args == ["login", "--device-auth"], args
# The real one ends the login of its own folder before it asks for a new one.
if (home / "auth.json").exists():
    (here / "revoked").write_text("yes")
    (home / "auth.json").unlink()
turn = len(list(here.glob("run-*"))) + 1
(here / f"run-{turn}").write_text(json.dumps({"pid": os.getpid(), "home": str(home), "env": sorted(os.environ),
    "settings": (home / "config.toml").read_text()}))
if how.get("child"):
    p = subprocess.Popen(["/usr/bin/sleep", "300"])
    (here / "child").write_text(str(p.pid))
if how.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if how.get("before"):
    print(how["before"], flush=True)
if how.get("no_code"):
    print(how["no_code"], file=sys.stderr); raise SystemExit(1)
print("\nWelcome to Codex\n\nFollow these steps to sign in with ChatGPT using device code authorization:\n")
print("1. Open this link in your browser and sign in to your account")
print("   \x1b[94m" + how.get("link", "https://auth.openai.com/codex/device") + "\x1b[0m\n")
if how.get("silent"):
    sys.stdout.flush(); time.sleep(300)
print("2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m")
code = how.get("codes", ["ABCD-12345"])[min(turn, len(how.get("codes", [1]))) - 1]
print("   \x1b[94m" + code + "\x1b[0m\n")
print("\x1b[90mDevice codes are a common phishing target. Never share this code.\x1b[0m\n", flush=True)
if how.get("fail"):
    print(how["fail"], file=sys.stderr); raise SystemExit(1)
if how.get("flood"):
    print("x" * 200000, flush=True); time.sleep(300)
while not (here / f"approve-{turn}").exists():
    time.sleep(0.02)
login = how["logins"][min(turn, len(how["logins"])) - 1]
(home / "auth.json").write_text(login if isinstance(login, str) else json.dumps(login))
print("Successfully logged in")
'''


def login(user: str, n: int = 1) -> dict:
    """A login file for the made-up `user`."""
    part = base64.urlsafe_b64encode(json.dumps(
        {"sub": user, "email": f"{user}@example.test",
         "https://api.openai.com/auth": {"chatgpt_user_id": user, "chatgpt_account_id": f"acct-{user}"}}
    ).encode()).decode().rstrip("=")
    return {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "last_refresh": "2026-01-01T00:00:00Z",
            "tokens": {"id_token": f"e30.{part}.made-up", "access_token": f"made-up-access-{user}-{n}",
                       "refresh_token": f"made-up-refresh-{user}-{n}", "account_id": f"acct-{user}"}}


def install(folder: Path, **how) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    how.setdefault("logins", [login("pat", 2), login("pat", 3)])
    (folder / "how.json").write_text(json.dumps(how))
    pkg = folder / "lib" / "codex"
    real = program(pkg / "node_modules" / "@openai" / "codex-linux-x64" / "vendor", folder)
    launcher = pkg / "bin" / "codex.js"
    launcher.parent.mkdir(exist_ok=True)
    launcher.write_text(f'#!/bin/sh\nexec "{real}" "$@"\n')
    launcher.chmod(0o755)
    exe = folder / "codex"
    if not exe.is_symlink():
        exe.symlink_to(launcher)
    folder.chmod(0o755)
    return exe


def program(vendor: Path, folder: Path) -> Path:
    """The program itself, where a package keeps it for this computer; its
    notes go in `folder`."""
    kind = {"arm64": "aarch64"}.get(platform.machine(), platform.machine())
    real = vendor / f"{kind}-unknown-linux-musl" / "bin" / "codex"
    real.parent.mkdir(parents=True, exist_ok=True)
    real.write_text(SCRIPT.replace("@HERE@", str(folder)))
    real.chmod(0o755)
    return real
