#!/usr/bin/env python3
"""The install steps after the questions, in install order: the one list
that the setup page, the end of the terminal wizard (user_init.py,
render_page), install.sh, docs/INSTALL.md "Your steps" and the /setup
skill read.

An `owner` step is the person's own: setup cannot type their password,
sign in for them in a browser, hold their phone or wait for their IT
group. Each one says where it runs, why it is needed, what it asks for
(`password`: sudo asks for it; `browser`: a sign-in or a console in a
browser; `device`: a second device; `it_wait`: a wait for the IT group)
and the command, when there is one. The other steps are commands setup
runs itself; the setup page lists them too, for a person who finishes at
the terminal (`page`).

    python3 scripts/install/owner_steps.py list [--mode M] [--platform linux|macos]
        [--chat web|slack] [--no-google] [--codex] [--drive] [--harness claude|codex]
        [--models claude|codex|both] [--mail outlook|gmail] [--json]
    python3 scripts/install/owner_steps.py summary [--mode M] [--platform linux|macos]
        [--harness claude|codex] [--models claude|codex|both]

`list` prints the owner's steps for one install; `summary` prints the
short count install.sh shows. `--mail gmail` is an install for a person
with no Microsoft account: no Outlook sign-in and no IT group to wait for,
and one Google sign-in step for Gmail and the same account's calendar. `--models` is
what the assistant works with: with codex alone no step names a Claude
login, and with codex or both the two Codex sign-ins are steps.
`--harness` is the one that does the work: with codex the steps that would
be typed in Claude Code are typed in a terminal. install.sh records both
answers (recorded_models, recorded_harness). Standard library only:
install.sh runs it before the Python packages are installed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
import setup_questions as Q  # noqa: E402

MODES = ("reviewer", "assistant", "collaborator")
PLATFORMS = ("linux", "macos")
HARNESSES = ("claude", "codex")
# What does not come with Codex alone, one line each. install.sh shows the
# same list (codex_alone) before it installs anything, and docs/SETUP.md
# "Claude or Codex" holds it too.
CODEX_ALONE = (
    "Plugins that run on a schedule and have Claude write their post do not run. Plugins you "
    "use in the chat, and those that need no AI, do.",
    "Connections you made in a Claude account do not come along. Gmail, Google Calendar and "
    "Google Drive work through a Google sign-in of their own.",
    "No second AI takes over. When Codex fails or your plan reaches its limit, the work stops "
    "until Codex is back.",
    "Talking to the assistant in a terminal window, in place of the chat, needs Claude. The "
    "reviewer mode has no chat, so there you cannot ask it anything: pick the assistant mode if "
    "you want to.",
)
MAIL_SOURCES = ("outlook", "gmail")
FLAGS = ("password", "browser", "device", "it_wait")
# The line that publishes the web chat on the tailnet (the one root step
# runs it; setup prints it). On Linux the target is the chat's Unix socket
# in your private folder: the kernel names the process that connected, so
# your Tailscale login counts only when the Tailscale daemon itself sent the
# request. A Mac has no such socket (the Tailscale app cannot reach one),
# so there the target is the chat's loopback port
# (docs/security-owner-steps.md, step 3).
WEB_SERVE_SOCKET = "$HOME/.ea-private/webchat-serve.sock"
WEB_SERVE_WHY = {
    "linux": "It points Tailscale at the chat's private socket, where only the Tailscale "
             "program itself can connect.",
    "macos": "On a Mac it points Tailscale at the chat's own port on this computer: a Mac "
             "has no private socket for it.",
}


def web_serve_line(platform: str = sys.platform) -> str:
    """The `tailscale serve` line for this platform (sys.platform's form or
    "linux"/"macos"): the Unix socket on Linux, loopback TCP on a Mac."""
    target = (f"http://127.0.0.1:{Q.WEB_PORT}{Q.WEB_BASE_PATH}"
              if platform in ("darwin", "macos", "mac") else f"unix:{WEB_SERVE_SOCKET}")
    return (f"sudo tailscale serve --bg --https={Q.WEB_SERVE_PORT} --set-path "
            f"{Q.WEB_BASE_PATH} {target}")


WEB_SERVE_LINE = web_serve_line()

HERE_PROMPT = "Claude Code, with a `!` in front"
SECOND = "the second terminal"
# Where a Claude Code step is typed when setup runs without Claude Code.
TERMINAL = "a terminal in the checkout"


def harness_file() -> Path:
    """Where install.sh records the program setup runs on."""
    named = os.environ.get("EA_HARNESS_FILE") or ""
    return Path(named) if named else Path.home() / ".local" / "share" / "ea-system" / "harness"


def recorded_harness() -> str:
    """claude or codex, as install.sh recorded it; "" when nothing usable is
    recorded."""
    try:
        word = harness_file().read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return ""
    return word if word in HARNESSES else ""


def models_file() -> Path:
    """Where install.sh records what the assistant works with."""
    named = os.environ.get("EA_MODELS_FILE") or ""
    return Path(named) if named else Path.home() / ".local" / "share" / "ea-system" / "models"


def recorded_models() -> tuple[str, ...]:
    """("claude",), ("codex",) or both, as install.sh recorded it; () when
    nothing usable is recorded (deploy/models.sh reads the same file)."""
    try:
        words = tuple(models_file().read_text(encoding="utf-8").split())
    except (OSError, ValueError):
        return ()
    return words if words in (("claude",), ("codex",), HARNESSES) else ()


def models_for(harness: str = "", models=(), codex: bool = False) -> tuple[str, ...]:
    """What the assistant works with: `models` when named, else Claude, with
    Codex beside it when it does the work or `codex` asks for it."""
    picked = tuple(m for m in HARNESSES if m in models) or ("claude",)
    return HARNESSES if "codex" not in picked and (codex or (harness == "codex" and not models)) else picked


OUTLOOK_WHY = ("{assistant} reads your mail and calendar only after you sign in. The token stays "
               "on this machine, in a file only you can read.")
DRIVE_WHY = ("A Google Docs link in your mail is private to your account, so {assistant} cannot "
             "open it without this sign-in. The sign-in is read only.")
DRIVE_FIRST = ("Turn on the Google Drive API in the same Google Cloud project first "
               "(docs/SETUP.md 'Google Drive'). ")
DRIVE_COMMANDS = ["python3 preprocessor/drive_client.py setup --email {account}"]
DRIVE_CHECK = ["python3 preprocessor/drive_client.py test"]
GMAIL_WHY = ("{assistant} reads your mail and your calendar only after you sign in. The tokens stay "
             "on this machine, in files only you can read.")


def _step(id_: str, title: str, why: str, text, commands=(), *, owner: bool = False,
          page: bool = True, where: str = "", check=(), when: dict | None = None,
          variants: dict | None = None, codex_alone: dict | None = None, chat_text: str = "",
          no_chat: dict | None = None, no_screen: str = "",
          **flags) -> dict:
    unknown = set(flags) - set(FLAGS)
    if unknown:
        raise TypeError(f"{id_}: unknown flags {sorted(unknown)}")
    return {"id": id_, "title": title, "why": why, "text": text, "where": where,
            "commands": commands if isinstance(commands, dict) else list(commands),
            "check": list(check), "owner": owner, "page": page, "when": when or {},
            "variants": variants or {}, "codex_alone": codex_alone or {}, "chat_text": chat_text,
            "no_chat": no_chat or {}, "no_screen": no_screen,
            **{f: bool(flags.get(f)) for f in FLAGS}}


# Every step, in install order. `when` names the install it belongs to:
# platform (linux, macos), chat (a chat mode), chat_platform (web, slack),
# google, codex (the assistant works with Codex, alone or beside Claude),
# drive (Drive accounts named), drafting, mail (outlook, gmail: where the
# mail is read), outlook (an Outlook account is in use: the mail, or the
# calendar beside Gmail's mail). `codex_alone` holds the words that differ
# when the assistant works with Codex alone, `no_chat` those that differ in
# a mode without a chat, and `no_screen` the command to type in place of the
# step's own on a computer without a screen.
STEPS: list[dict] = [
    _step("installer", "Start the installer",
          "It installs Claude Code, or uses the Codex you have, and the Python packages, "
          "then opens setup.",
          "Installs Claude Code, or uses the Codex you have, and the Python packages, then "
          "opens setup. It asks which AI does the work only when both are here or neither is.",
          ["./install.sh"], owner=True, page=False, where="a terminal on this machine",
          codex_alone={
              "why": "It uses the Codex you have, installs the Python packages, then opens setup.",
              "text": "Uses the Codex you have, installs the Python packages, then opens setup."}),
    _step("checkout", "Go to the checkout",
          "Every command below names its scripts from the checkout.",
          "Run each command below from the checkout, in a terminal on this machine.",
          ["cd {repo}"]),
    _step("packages", "Install the packages and templates",
          "{assistant}'s scripts need these Python packages, and every config file this page "
          "did not write starts from its template.",
          "Installs the Python packages, copies the config templates this page did not "
          "write and saves the cron lines without installing them.",
          ["./scripts/install/setup.sh --profile {profile}"]),
    _step("outlook", "Sign in to Outlook", OUTLOOK_WHY, "", owner=True, where=HERE_PROMPT,
          browser=True, it_wait=True, when={"outlook": True}, variants={
              "confidential": {
                  "text": "Prints a link, waits for the browser's redirect on localhost:8400 "
                          "and aligns the scopes to what the app grants.",
                  "commands": ["python3 preprocessor/graph_client.py --align --write"]},
              "device_code": {
                  "text": "Prints a link and a code for any browser.",
                  "commands": ["python3 preprocessor/graph_client.py"]},
              "published": {
                  "title": "Sign in to Outlook (no registration)",
                  "text": "Signs in through the Tacitus app: a browser on this machine, or a "
                          "code for any browser. Your institution's IT consents to the app "
                          "once (docs/it-request.md, 'No registration: consent to the "
                          "Tacitus app').",
                  "commands": ["python3 preprocessor/graph_client.py"]},
              "none": {
                  "text": "No app registration yet: docs/it-request.md asks IT for one, and "
                          "docs/SETUP.md 'Option C: no registration (outlook-web-auth)' is "
                          "the other path: its sign-in comes after the root step below and a new "
                          "login, and the Outlook screen can wait until then. With an app "
                          "registration, answer the Outlook screen again.",
                  "commands": []}}),
    _step("google-app", "Make the Google OAuth app",
          "{assistant} signs in to Google through an app of your own, so no one else holds "
          "the access.",
          "A project, the Calendar API, the consent screen published, and a Desktop client "
          "whose JSON you save as ~/.ea/auth/google_client_secret.json "
          "(docs/SETUP.md 'Google OAuth app').",
          owner=True, page=False, where="the Google Cloud console, in a browser",
          when={"google": True}, browser=True),
    _step("google-signin", "Sign in to Google",
          "A Google calendar counts toward your free time only after its account signs in.",
          "Optional. After docs/SETUP.md 'Google OAuth app', with the client secret saved "
          "as ~/.ea/auth/google_client_secret.json. It asks you to paste the address your "
          "browser lands on.",
          ["python3 preprocessor/google_calendar_client.py --setup"],
          check=["python3 preprocessor/google_calendar_client.py --test"],
          owner=True, where=SECOND, when={"google": True, "mail": "outlook"}, browser=True,
          chat_text="Optional. After docs/SETUP.md 'Google OAuth app'. Once the chat runs, say "
                    "there: connect Google Calendar {account}. The bot posts a link; sign in, "
                    "then paste back the address your browser lands on. No terminal is needed. "
                    "Or run this in the second terminal:"),
    _step("gmail-signin", "Sign in to Gmail and Google Calendar", GMAIL_WHY,
          "After docs/SETUP.md 'Google OAuth app'. Each sign-in prints a link and asks you to "
          "paste the address your browser lands on: first Gmail, then the same account's "
          "calendar.",
          ["python3 preprocessor/gmail_client.py --setup --email {gmail}{gmail_labels}",
           "python3 preprocessor/google_calendar_client.py --setup"],
          check=["python3 preprocessor/google_calendar_client.py --test"],
          owner=True, where=SECOND, when={"mail": "gmail"}, browser=True,
          chat_text="After docs/SETUP.md 'Google OAuth app'. Once the chat runs, say there: "
                    "connect Gmail {gmail}, then connect Google Calendar {gmail}. Each posts a "
                    "link; sign in, then paste back the address your browser lands on. No "
                    "terminal is needed. A sign-in from the chat never allows label changes: "
                    "that stays a terminal step, the first command below with --labels. Or run "
                    "these in the second terminal:"),
    _step("ea-managed", "Make the EA-Managed calendar",
          "Your scheduling rules live there as events, and the solver proposes times only "
          "inside your working hours.",
          "A secondary Google calendar named EA-Managed with one recurring 'wh Working "
          "Hours' event (docs/SETUP.md 'The EA-Managed calendar').",
          owner=True, page=False, where="Google Calendar, in a browser",
          when={"google": True}, browser=True),
    _step("drive-terminal", "Sign in to Google Drive", DRIVE_WHY,
          DRIVE_FIRST + "Each sign-in asks you to paste the address your browser lands on.",
          DRIVE_COMMANDS, check=DRIVE_CHECK, owner=True, where=SECOND,
          when={"drive": True, "chat": False}, browser=True),
    _step("style", "Measure your writing style",
          "A draft that matches your greetings, sign-offs and tone needs fewer edits.",
          "Reads 90 days of sent mail, once your mail account is signed in.",
          ["python3 scripts/install/user_init.py --style-only"], when={"drafting": True}),
    _step("slack-app", "Set up the Slack app",
          "{assistant} talks to you in this chat, and the bot needs its settings to connect.",
          "docs/SETUP.md 'Slack': the app, its scopes, Socket Mode and the private channel. "
          "The tokens and ids you gave above are saved; the root step below starts the bot.",
          owner=True, where="Slack's app settings, in a browser",
          when={"chat": True, "chat_platform": "slack"}, browser=True),
    # Mail text goes to the owner's own Codex (hosted_text, the tagger).
    _step("codex-own", "Sign in to Codex in your own account",
          "You sign in to Codex twice, both times with your own ChatGPT account. This first one is "
          "for the Codex in your own account on this computer. It can sort your mail, so the text "
          "of your mail stays with your account.",
          "Opens your browser. Skip it when the second line already says that you are logged in.",
          ["codex login"], check=["codex login status"], owner=True, where=SECOND,
          no_screen="codex login --device-auth",
          when={"codex": True}, browser=True),
    # Every step that needs your password is this one command, which runs
    # only what its checks find missing (deploy/apply-host.sh; on macOS its
    # order is deploy/apply-host-macos.sh): the service account, the install
    # overlay, ea-bot's token login, the web chat's tailscale serve line, the
    # hardened services (on macOS the LaunchDaemons, then mail mediation),
    # the cron lines, then the root scripts the boundary audit names.
    _step("root", "Run the one root step",
          "One command does each step that needs your password, in order, and only the "
          "ones still missing: {assistant}'s own account, its Claude login, the web chat's "
          "address on your tailnet, the hardened services and the scheduled jobs.",
          "It shows every value it will use on one screen and has you type back the ones "
          "that decide who can press Send. Then each step says what it does and why before "
          "it runs; the Claude login prints a link for your browser. After its first "
          "run, log out of this computer and log in again: the settings open only to a login "
          "made after it. Run it again after every update (docs/SETUP.md 'Hardening').",
          ["sudo bash deploy/apply-host.sh"], owner=True, where=SECOND,
          password=True, browser=True, codex_alone={
              "why": "One command does each step that needs your password, in order, and only the "
                     "ones still missing: {assistant}'s own account, the web chat's address on "
                     "your tailnet, the hardened services and the scheduled jobs.",
              "text": "It shows every value it will use on one screen and has you type back the "
                      "ones that decide who can press Send. Then each step says what it does and "
                      "why before it runs. After its first run, log out of this computer and log "
                      "in again: the settings open only to a login made after it. Run it again "
                      "after every update (docs/SETUP.md 'Hardening').",
              "browser": False}),
    _step("codex", "Sign {assistant} in to Codex",
          "This is the second Codex sign-in, with the same ChatGPT account. {assistant} has an "
          "account of its own on this computer (ea-bot), so that it cannot open your files. The "
          "Codex there answers you in the chat and does the scheduled work.",
          "Copies your Codex to ea-bot, shows a link and a code to sign ea-bot in with your "
          "browser, and makes one short test call. With Codex alone, or with Codex as your pick, "
          "it then gives the work to Codex. The check's first lines say which AI does the work "
          "(docs/SETUP.md 'Claude or Codex').",
          ["bash deploy/enable-codex.sh"],
          check=["python3 preprocessor/model_routing.py show"],
          owner=True, where=HERE_PROMPT, when={"codex": True},
          no_chat={
              "why": "This is the second Codex sign-in, with the same ChatGPT account. {assistant} has "
                     "an account of its own on this computer (ea-bot), so that it cannot open your "
                     "files. The Codex there does the scheduled work."},
          browser=True, codex_alone={
              "text": "Copies your Codex to ea-bot, shows a link and a code to sign ea-bot in with "
                      "your browser, makes one short test call and gives the work to Codex. "
                      "{assistant} does no work before this step is done "
                      "(docs/SETUP.md 'Claude or Codex')."}),
    _step("checklist", "Run the checklist and a first briefing",
          "The doctor proves each part works and names the fix for each part that does "
          "not. The briefing shows the whole path once.",
          "Fix each FAIL with the fix printed beside it.",
          ["python3 scripts/ea-doctor.py --profile {profile}",
           "./run-agent.sh morning-briefing --now"]),
    _step("phone", "Pair your phone and install the app on it",
          "The cards with the Send and Create buttons come to your phone.",
          "Once the bot runs, this command prints a QR code and a link that pair one phone "
          "or browser, once, for ten minutes. Scan it with the phone's camera, add the chat "
          "to the Home Screen, and turn on Notifications in the channel drawer. Run it again "
          "for each phone or browser; a signed-in browser makes codes too (Settings, then "
          "Pair a browser).",
          ["python3 scripts/webchat-pair.py"], owner=True,
          where="a terminal on this machine, then your phone",
          when={"chat": True, "chat_platform": "web"}, device=True),
    # A chat mode signs in to Drive from the chat, so the bot must run first.
    _step("drive-chat", "Sign in to Google Drive", DRIVE_WHY,
          DRIVE_FIRST + "Once the chat runs, say there: connect Google Drive {account}. The "
          "bot posts a link; sign in, then paste back the address your browser lands on. "
          "No terminal is needed. Or run these in a terminal:",
          DRIVE_COMMANDS, check=DRIVE_CHECK, owner=True, where="the chat",
          when={"drive": True, "chat": True}, browser=True),
    _step("onboarding", "Answer the first-week questions",
          "{assistant} learns your preferences from your own words, not from guesses.",
          "Answer each in your own words: python3 preprocessor/onboarding.py answer --id "
          "<id> --text \"<your words>\".",
          ["python3 preprocessor/onboarding.py ask --count 3"]),
]


def platform_name(value: str) -> str:
    """linux or macos, from either form (sys.platform's darwin too)."""
    return "macos" if value in ("darwin", "macos", "mac") else "linux"


def select(mode: str = "assistant", platform: str = "linux", *, chat_platform: str = "web",
           google: bool = True, codex: bool = False, drive: bool = False,
           drafting: bool = True, outlook: str = "confidential", accounts=(),
           harness: str = "claude", models=(), mail: str = "outlook", gmail: str = "",
           gmail_labels: bool = False, outlook_account: bool | None = None,
           repo: Path | str = REPO) -> list[dict]:
    """Every step of this install, in order, with its text and commands for
    this platform. Any mode but reviewer has the chat; the mode is written
    into the commands as given. `models` is what the assistant works with
    (models_for): with codex in it the two Codex sign-ins are steps, and
    with codex alone no step names a Claude login. With harness codex, setup
    runs without Claude Code, and a step typed in Claude Code is typed in a
    terminal. With mail "gmail" (no
    Microsoft account) the Outlook sign-in drops out and the Google app and
    the Gmail sign-in are steps; `gmail` is the address, and with
    `gmail_labels` (the person allowed label changes at setup) the Gmail
    sign-in asks for them too. `outlook_account` True keeps the Outlook
    sign-in beside Gmail's mail (an Outlook account picked for its
    calendar); None means an Outlook account exactly when the mail is
    Outlook's."""
    plat = platform_name(platform)
    models = models_for(harness, models, codex)
    codex, alone = "codex" in models, models == ("codex",)
    harness = "codex" if alone else harness
    mail = mail if mail in MAIL_SOURCES else "outlook"
    google = google or mail == "gmail"
    facts = {"platform": plat, "chat": mode != "reviewer", "chat_platform": chat_platform,
             "google": google, "codex": codex, "drive": drive, "drafting": drafting,
             "mail": mail,
             "outlook": mail == "outlook" if outlook_account is None else bool(outlook_account)}
    accounts = [a for a in accounts if a] or ["<account>"]
    fill = {"profile": mode, "repo": str(repo), "account": accounts[0],
            "assistant": Q.assistant_name(), "gmail": gmail or "<your Gmail address>",
            "gmail_labels": " --labels" if gmail_labels else ""}
    out = []
    for step in STEPS:
        if any(facts.get(k) != v for k, v in step["when"].items()):
            continue
        s = {**step, **step["variants"].get(outlook, {}), **(step["codex_alone"] if alone else {}),
             **({} if facts["chat"] else step["no_chat"])}
        commands = s["commands"].get(plat, []) if isinstance(s["commands"], dict) else s["commands"]
        text = s["text"].get(plat, "") if isinstance(s["text"], dict) else s["text"]
        if facts["chat"] and s["chat_text"]:
            text = s["chat_text"]
        if s["no_screen"]:
            text += (f" On a computer without a screen, type {s['no_screen']} instead: it shows a link "
                     "and a code for the browser of your phone or another computer.")
        lines = []
        for cmd in commands:
            names = accounts if "{account}" in cmd else accounts[:1]
            lines += [cmd.format(**{**fill, "account": a}) for a in names]
        where = TERMINAL if harness == "codex" and s["where"] == HERE_PROMPT else s["where"]
        out.append({"id": s["id"], "title": s["title"].format(**fill),
                    "why": s["why"].format(**fill),
                    "text": text.format(**fill), "where": where, "commands": lines,
                    "check": [c.format(**fill) for c in s["check"]], "owner": s["owner"],
                    "no_screen": s["no_screen"],
                    "page": s["page"], **{f: s[f] for f in FLAGS}})
    return out


def owner_steps(mode: str = "assistant", platform: str = "linux", **kw) -> list[dict]:
    """The person's own steps for this install, in order."""
    return [s for s in select(mode, platform, **kw) if s["owner"]]


def counts(steps: list[dict]) -> dict:
    return {"total": len(steps), **{f: sum(1 for s in steps if s[f]) for f in FLAGS}}


def outlook_method(env: dict, published: bool) -> str:
    """The Outlook variant for an install's .env: its sign-in method, the
    project's published app when it has no client id of its own, else none."""
    method = env.get("GRAPH_AUTH_METHOD", "")
    if method == "confidential":
        return "confidential"
    if method in ("device_code", "interactive"):
        return "device_code"
    if not env.get("GRAPH_CLIENT_ID") and published:
        return "published"
    return "none"


def page_steps(ctx: dict, platform: str = sys.platform, env: dict | None = None,
               repo: Path | str = REPO) -> list[dict]:
    """The steps the setup page lists after its questions, for the mode,
    chat platform, drafting choice and Drive accounts in ctx, the Outlook
    method in env and the program install.sh recorded (ctx "harness" when
    given). Each step's commands are followed by its check; a step's `items`
    are a list, shown one to a line before its text."""
    env = env or {}
    profile = ctx.get("profile") or "assistant"
    files = ctx.get("files") or {}
    profile_file = files.get(Q.PROFILE_FILE) or {}
    drive = [str(a) for a in profile_file.get("drive_accounts") or [] if isinstance(a, str)]
    published = bool(Q.published_graph_client_id())
    harness = ctx.get("harness") or recorded_harness() or "claude"
    models = models_for(harness, ctx.get("models") or (() if ctx.get("harness") else recorded_models()))
    steps = select(profile, platform, chat_platform="web" if ctx.get("chat") == "web" else "slack",
                   google=True, drive=bool(drive), accounts=drive,
                   drafting=ctx.get("recorded_drafting", True) is not False,
                   outlook=outlook_method(env, published), harness=harness, models=models,
                   mail=ctx.get("recorded_mail_source") or "outlook",
                   gmail=ctx.get("recorded_gmail_account") or "",
                   gmail_labels=bool(ctx.get("gmail_labels_ask"))
                   and ctx.get("recorded_gmail_labels") is True,
                   outlook_account=ctx.get("recorded_outlook"), repo=repo)
    out = [{"id": s["id"], "title": s["title"], "why": s["why"], "text": s["text"],
            "commands": s["commands"] + s["check"], "owner": s["owner"],
            **{f: s[f] for f in FLAGS}}
           for s in steps if s["page"]]
    if models == ("codex",):
        out.insert(0, {"id": "codex-alone", "title": "What you do not get with Codex alone",
                       "why": "You picked Codex alone. Read this before the first step below.",
                       "items": list(CODEX_ALONE),
                       "text": "To add Claude later, run: bash scripts/install/ea-bot-token.sh",
                       "commands": [], "owner": False, **{f: False for f in FLAGS}})
    accounts = Q.accounts_source()
    scope = accounts.mac_scope() if platform == "darwin" else None
    if scope and scope.accounts:
        import native_accounts
        here = native_accounts.calendars_from_mac()
        fill = here and not scope.calendars
        out.append({"id": "mac-accounts", "title": "What is read from this Mac",
                    "why": "You chose the mail in this Mac's Mail app.",
                    "text": native_accounts.scope_line(scope, here)
                    + (" To add your calendars, run the line below on this Mac and answer yes when macOS asks."
                       if fill else ""),
                    "commands": ["python3 preprocessor/native_accounts.py fill-scope"] if fill else [],
                    "owner": False, **{f: False for f in FLAGS}})
    if platform == "darwin" and accounts.MAC_ASKED:
        out.append({"id": "mac-permission", "title": "Remove the Mail and Calendar permission when you no longer want it",
                    "why": "Setup asked macOS to let the app it runs in read Mail's and Calendar's accounts, and "
                           "that app keeps the answer.",
                    "text": accounts.mac_removal(), "commands": [], "owner": False,
                    **{f: False for f in FLAGS}})
    return out


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def summary(mode: str | None = None, platform: str = "linux", harness: str = "claude",
            mail: str = "outlook", models=()) -> str:
    """The short "Yours to do" lines install.sh prints: how many steps are the
    person's after the installer, and what they ask for."""
    chosen = mode in MODES
    mode = mode if chosen else "assistant"
    plat = platform_name(platform)
    harness = harness if harness in HARNESSES else "claude"
    steps = [s for s in owner_steps(mode, plat, harness=harness, models=models, mail=mail)
             if s["id"] != "installer"]
    c = counts(steps)
    asks = [_plural(c["password"], "asks for your password", "ask for your password"),
            _plural(c["browser"], "happens in a browser", "happen in a browser")]
    if c["device"]:
        asks.append(_plural(c["device"], "needs your phone", "need your phone"))
    if c["it_wait"]:
        asks.append(_plural(c["it_wait"], "waits on your IT group", "wait on your IT group"))
    which = f"{mode} mode" if chosen else f"{mode} mode (the default; setup asks first)"
    where = "macOS" if plat == "macos" else "Linux"
    text = (f"Setup runs every command it can. For {which} on {where}, "
            f"{_plural(c['total'], 'more step needs', 'more steps need')} you. "
            + "Some need more than one thing, so the counts below overlap and do not add up to "
            f"{c['total']}: " + ", ".join(asks[:-1]) + (" and " if len(asks) > 1 else "") + asks[-1] + ". "
            "Setup gives you each one when it comes, with the exact line to type. "
            "Without Google there are fewer.")
    return "Yours to do\n" + textwrap.fill(text, width=72, initial_indent="  ",
                                           subsequent_indent="  ")


def describe(step: dict) -> str:
    """What a step asks for, in words."""
    asks = [w for f, w in (("password", "your password"), ("browser", "a browser"),
                           ("device", "your phone"), ("it_wait", "your IT group")) if step[f]]
    return ", ".join(asks) if asks else "nothing more"


def render_list(steps: list[dict], mode: str, platform: str) -> str:
    c = counts(steps)
    where = "macOS" if platform_name(platform) == "macos" else "Linux"
    out = [f"Your steps in {mode} mode on {where}: {c['total']}, "
           f"{_plural(c['password'], 'asks', 'ask')} for your password.", ""]
    for i, s in enumerate(steps, 1):
        out.append(f"{i:2d}. {s['title']}")
        out.append(f"    Where: {s['where']}")
        for cmd in s["commands"]:
            out.append(f"    Type:  {cmd}")
        if s["no_screen"]:
            out.append(f"    Type:  {s['no_screen']}  (in its place, on a computer without a screen)")
        for cmd in s["check"]:
            out.append(f"    Check: {cmd}")
        out.append(f"    Why:   {s['why']}")
        out.append(f"    Needs: {describe(s)}")
    return "\n".join(out)


def render_page(steps: list[dict]) -> str:
    """The setup page's last list (page_steps) as terminal text: the steps
    left after the questions, in order, each with why it is needed, what
    it does and the lines to type. The terminal wizard (user_init.py) ends
    with it."""
    c = counts([s for s in steps if s["owner"]])
    out = [f"The steps left: {len(steps)}, {c['total']} of them yours "
           f"({_plural(c['password'], 'asks', 'ask')} for your password).", ""]
    for i, s in enumerate(steps, 1):
        out.append(f"{i:2d}. {s['title']}")
        out.append(textwrap.fill(f"Why:   {s['why']}", width=72, initial_indent="    ",
                                 subsequent_indent="           "))
        for item in s.get("items", ()):
            out.append(textwrap.fill(f"- {item}", width=72, initial_indent="    ",
                                     subsequent_indent="      "))
        if s["text"]:
            out.append(textwrap.fill(s["text"], width=72, initial_indent="    ",
                                     subsequent_indent="    "))
        for cmd in s["commands"]:
            out.append(f"    Type:  {cmd}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The install steps that are the owner's own.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "summary"):
        p = sub.add_parser(name)
        p.add_argument("--mode", choices=MODES, default=None)
        p.add_argument("--platform", default=sys.platform,
                       help="linux or macos (default: this machine)")
        p.add_argument("--harness", choices=HARNESSES, default=None,
                       help="the program setup runs on (default: what install.sh recorded, "
                            "else claude)")
        p.add_argument("--models", choices=(*HARNESSES, "both"), default=None,
                       type=lambda v: "both" if v.split() == list(HARNESSES) else v,
                       help="what the assistant works with (default: what install.sh recorded, "
                            "else what --harness implies)")
        if name == "list":
            p.add_argument("--chat", choices=("web", "slack"), default="web")
            p.add_argument("--no-google", action="store_true")
            p.add_argument("--codex", action="store_true")
            p.add_argument("--drive", action="store_true")
            p.add_argument("--mail", choices=MAIL_SOURCES, default="outlook",
                           help="where the mail is: outlook, or gmail for a person with no "
                                "Microsoft account")
            p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    harness = a.harness or recorded_harness() or "claude"
    models = (HARNESSES if a.models == "both" else (a.models,) if a.models
              else () if a.harness else recorded_models())
    if a.cmd == "summary":
        print(summary(a.mode, a.platform, harness, models=models))
        return 0
    mode = a.mode or "assistant"
    steps = owner_steps(mode, a.platform, chat_platform=a.chat, google=not a.no_google,
                        codex=a.codex, drive=a.drive, harness=harness, models=models, mail=a.mail)
    if a.json:
        print(json.dumps({"mode": mode, "platform": platform_name(a.platform),
                          "counts": counts(steps), "steps": steps}, indent=1))
    else:
        print(render_list(steps, mode, a.platform))
    return 0


if __name__ == "__main__":
    sys.exit(main())
