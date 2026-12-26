"""A made-up Claude Code for the sign-in tests (test_claude_signin.py): no
network, no account, made-up logins.

`install(folder, how)` writes `claude`, which answers `auth status`, `auth
login` and one short run (`-p`) as Claude Code does. A login is the file
`login.json` in the .claude folder of its HOME; a kept token is
env.CLAUDE_CODE_OAUTH_TOKEN of the settings.json there, and goes before the
login unless `--settings` leaves it out. `auth login` prints a link, reads a
code from its stdin, says so and waits when the code has no "#", and refuses
any code but `how["code"]`. With a good code it waits `linger` seconds before
it keeps the login, and `linger_after` before it says that it is done. It
notes what it was started with, never a code.
"""
from __future__ import annotations

import json
from pathlib import Path

LINK = "https://claude.ai/oauth/authorize?made-up=1&state=made-up"
CODE = "made-up-code-7Q4#made-up-state-9Z"

SCRIPT = r'''#!/usr/bin/python3 -I
import json, os, pathlib, signal, subprocess, sys, time
here = pathlib.Path("@HERE@")
how = json.loads((here / "how.json").read_text())
home = pathlib.Path(os.environ["HOME"]) / ".claude"
login, settings, args = home / "login.json", home / "settings.json", sys.argv[1:]
def note(name):
    n = len(list(here.glob(name + "-*"))) + 1
    (here / f"{name}-{n}").write_text(json.dumps({"pid": os.getpid(), "args": args, "home": str(home.parent),
        "env": dict(os.environ)}))
    return n
def token():
    env = json.loads(settings.read_text()).get("env", {}) if settings.exists() else {}
    if "--settings" in args:
        env.update(json.loads(args[args.index("--settings") + 1])["env"])
    return env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
if args == ["auth", "status"]:
    doc = json.loads(login.read_text()) if login.exists() else {}
    print(json.dumps({"loggedIn": bool(doc or token()), "loginExpiresAt": doc.get("ends"), "email": doc.get("email")}))
    raise SystemExit(0 if doc or token() else 1)
if args[:1] == ["-p"]:
    note("turn")
    if token():
        good = token() == how.get("good_token")
    else:
        good = login.exists() and not how.get("login_refused")
    if how.get("limit") or how.get("token_limit") and token():
        print(json.dumps({"is_error": True, "result": "You've hit your session limit"})); raise SystemExit(1)
    print(json.dumps({"is_error": False, "result": "OK"} if good else {"is_error": True, "api_error_status": 401,
        "result": "Failed to authenticate. API Error: 401 Invalid bearer token"}))
    raise SystemExit(0 if good else 1)
assert args == ["auth", "login"], args
n = note("run")
if how.get("child"):
    (here / "child").write_text(str(subprocess.Popen(["/usr/bin/sleep", "300"]).pid))
if how.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if how.get("fail"):
    print(how["fail"]); raise SystemExit(1)
print("Opening browser to sign in...")
print("If the browser didn't open, visit: " + how.get("link", "@LINK@") + "\n")
print("Paste code here if prompted > ", end="", flush=True)
while True:
    said = sys.stdin.readline()
    if not said:
        time.sleep(300)     # the end of its input alone does not end the real one
    if "#" in said:
        break
    print("That doesn't look like the full code. Copy all of it, including the # in the middle.")
    print("Paste code here if prompted > ", end="", flush=True)
if how.get("hang"):
    time.sleep(300)
if said.strip() != how["code"]:
    print("\n" + how.get("wrong", "Couldn't log in: That code wasn't accepted. Codes work once and expire after a few minutes."))
    raise SystemExit(1)
time.sleep(how.get("linger", 0))
login.write_text(json.dumps({"email": how.get("email", "pat@example.test"), "n": n + 1, "ends": how.get("ends")}))
time.sleep(how.get("linger_after", 0))
print("\nLogin successful.")
'''


def install(folder: Path, **how) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o755)
    (folder / "how.json").write_text(json.dumps({"code": CODE, **how}))
    exe = folder / "claude"
    exe.write_text(SCRIPT.replace("@HERE@", str(folder)).replace("@LINK@", LINK))
    exe.chmod(0o755)
    return exe
