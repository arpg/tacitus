"""A made-up Claude Code for the sign-in tests (test_claude_signin.py): no
network, no account, made-up logins.

`install(folder, how)` writes `claude`, which answers `auth status`, `auth
login` and one short run (`-p`) as Claude Code does. A login is the file
`login.json` in the .claude folder of its HOME; a kept token is
env.CLAUDE_CODE_OAUTH_TOKEN of the settings.json there, and goes before the
login unless `--settings` leaves it out. `auth login` prints a link and reads a
code from its stdin. A paste that is no whole code of this sign-in gets one of
the real program's sentences (NOT_A_CODE) and a new question; any other code
but `how["code"]` is refused. With a good code it waits `linger` seconds before
it keeps the login, and `linger_after` before it says that it is done; with
`slow_exit` it stays for a while after it closed its output. A short run takes
`turn_wait` seconds, and one on a kept token gives `token_says` (a status and
its words) as an error. It notes what it was started with, never a code.
"""
from __future__ import annotations

import json
from pathlib import Path

LINK = "https://claude.ai/oauth/authorize?made-up=1&state=made-up"
CODE = "made-up-code-7Q4#made-up-state-9Z"
# A paste of each kind, and what Claude Code 2.1.349 says to it.
NOT_A_CODE = {
    "http://localhost:4321/callback?code=made-up": (
        "That address only works in a browser on this machine. Open the sign-in address shown above instead, "
        "and paste the code its last page shows."),
    "https://claude.ai/made-up": (
        "That's a web address, not the code. If it's a sign-in link, open it in your browser. If the last page "
        "shows a code, paste it here."),
    "482913": (
        "That looks like a verification code. Enter it in your browser, on the page that asks for it. If a page "
        "then shows a longer code, paste it here."),
    "made-up-other-5R1#another-sign-in": (
        "That code is not from this sign-in. Paste the code shown after opening the address above."),
}
HALF = "That doesn't look like the full code. Copy all of it, including the # in the middle."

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
    time.sleep(how.get("turn_wait", 0))
    if token() and how.get("token_says"):
        status, words = how["token_says"]
        print(json.dumps({"is_error": True, "api_error_status": status, "result": words})); raise SystemExit(1)
    if how.get("limit") or how.get("token_limit") and token():
        print(json.dumps({"is_error": True, "result": "You've hit your session limit"})); raise SystemExit(1)
    print(json.dumps({"is_error": False, "result": "OK"} if good else {"is_error": True, "api_error_status": 401,
        "result": "Failed to authenticate. API Error: 401 Invalid bearer token"}))
    raise SystemExit(0 if good else 1)
assert args == ["auth", "login"], args
n = note("run")
if how.get("child"):
    (here / "child").write_text(str(subprocess.Popen(["/bin/sleep", "300"]).pid))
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
    why = json.loads(r"""@NOT_A_CODE@""").get(said.strip()) or ("" if "#" in said else "@HALF@")
    if not why:
        break
    print(why)
    print("Paste code here if prompted > ", end="", flush=True)
if how.get("hang"):
    time.sleep(300)
if said.strip() != how["code"]:
    print("\n" + how.get("wrong", "Couldn't log in: That code wasn't accepted. Codes work once and expire after a few minutes."))
    raise SystemExit(1)
time.sleep(how.get("linger", 0))
login.write_text(json.dumps({"email": how.get("email", "pat@example.test"), "n": n + 1, "ends": how.get("ends")}))
time.sleep(how.get("linger_after", 0))
print("\nLogin successful.", flush=True)
if how.get("slow_exit"):
    os.close(1)
    os.close(2)
    time.sleep(how["slow_exit"])
'''


def install(folder: Path, **how) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o755)
    (folder / "how.json").write_text(json.dumps({"code": CODE, **how}))
    exe = folder / "claude"
    exe.write_text(SCRIPT.replace("@HERE@", str(folder)).replace("@LINK@", LINK).replace("@HALF@", HALF)
                   .replace("@NOT_A_CODE@", json.dumps(NOT_A_CODE)))
    exe.chmod(0o755)
    return exe
