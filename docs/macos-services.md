# macOS: the EA's services under launchd

*Written 2026-10-16 during a macOS `/setup`.* *Companion
document: [macos-claude-binary.md](macos-claude-binary.md).*

## Why this exists

The `assistant` and `collaborator` modes run two long-lived services as the **owner** (not
ea-bot): the chat bot and the mail mediator. On Linux, these services run as systemd
units. The script `deploy/harden-permissions.sh` hardens them (SETUP.md "Hardening").
Neither systemd nor that script exists on macOS. So the services are ported to launchd
here. The port keeps the hardened behaviour, not the mechanism:

| Guarantee (Linux, after 9b) | macOS |
|---|---|
| Code runs from `/opt/ea-system`, an owner-owned export under root-owned `/opt`, never from ea-bot's clone | same path, same `git archive` export |
| Interpreter from the owner's private home | `~/ea-system/.venv/bin/python3` |
| Environment only from owner-private files (`EnvironmentFile=` of `~/.ea-private/bot.env`, `secrets.env`) | the root-owned launcher `/usr/local/libexec/ea-service-run.sh` parses those two files |
| Unit files ea-bot cannot edit (`/etc/systemd/system`) | root-owned plists in `/Library/LaunchDaemons` |
| `SupplementaryGroups=ea` | `UserName` + `InitGroups`: launchd reads the owner's current groups at each start, so no re-login is needed after joining `ea` |
| Deploy hook restarts via a narrow sudoers grant | the same, for two `launchctl kickstart` commands |
| The mediator's systemd sandbox (`deploy/mediator-sandbox.sh`: writes only to its roots, `~/.ssh` and `~/.gnupg` hidden) | a sandbox-exec profile with the same roots, which the launcher applies (`deploy/macos/mediator-sandbox.sh`) |

## What is installed

Run `sudo bash deploy/macos/install-services.sh` after the chat platform is
configured (see "Order" below). The script is re-runnable. `--status`
reports the current state. `--remove` undoes the install, but it leaves
`/opt/ea-system` and `~/.ea-private` in place. Run the script from the
owner's checkout (`~/ea-system`), never from `/opt/ea-system`. The script
determines the repository from its own location. The deployed copy has no
`.git` directory and no venv. The script refuses to run from
`/opt/ea-system`.

| Path | Owner, mode | Role |
|---|---|---|
| `/Library/LaunchDaemons/org.ea-system.ea-chat-bot.plist` | root:wheel 644 | runs `/opt/ea-system/ea-chat-bot.py` as the owner |
| `/Library/LaunchDaemons/org.ea-system.ea-mail-mediator.plist` | root:wheel 644 | runs `/opt/ea-system/preprocessor/mail_mediator.py` as the owner, with `EA_DIR` set |
| `/usr/local/libexec/ea-service-run.sh` | root:wheel 755 | loads the env files, then execs the service (the mediator under its sandbox) |
| `/usr/local/libexec/ea-mail-mediator.sb` | root:wheel 644 | the mediator's sandbox profile: it writes only under ea-bot's home, `/tmp`, `~/.ea-mediator-staging`, your own temporary and cache folders, `/dev` and `~/.ea-private` (but not the files your other services load from there), cannot read your credential stores, and may not create a launchd job, write a preference or send an Apple Event (docs/security-model.md, "The mediator's sandbox") |
| `/usr/local/libexec/ea-pdf-read`, `ea-pdf-child.sb` | root:wheel 755, 644 | the PDF reader's child for a process inside the mediator's sandbox, under the PDF reader's own profile |
| `/opt/ea-system/` | owner:ea 750 | the code both services run; `.deployed-commit` names its commit |
| `~/.ea-private/bot.env` | owner 600 | `CLAUDE_BIN=/Users/ea-bot/.local/bin/claude`, `EA_MODEL` |
| `~/.ea-private/secrets.env` | owner 600 | chat token, API secrets (you write it) |
| `~/.ea-private/chat.json` | owner 600 | the chat block the bot trusts: the frontend, the web chat's settings or Slack's owner id (seeded once) |
| `~/.ea-private/logs/<label>.launchd.log` | owner 600 | each service's stdout and stderr |
| `/etc/sudoers.d/ea-services` | root 440 | owner may run `launchctl kickstart -k` for these two labels only, and `ea-pdf-read` as the owner |
| `/Library/LaunchDaemons/org.ea-system.tacitus-update.plist` | root:wheel 644 | with an update channel on: runs `/opt/ea-system/scripts/update.py run --jitter 900` as the owner every hour; output in `~/.ea-private/logs/update.log` ([updates.md](updates.md)) |
| `/Library/LaunchDaemons/org.ea-system.ea-tool-gateway.plist` | root:wheel 644 | only with your own model, after `sudo bash deploy/enable-tool-gateway.sh`: runs `/opt/ea-system/preprocessor/tool_gateway.py` as the owner on 127.0.0.1; it holds no secret; `--rollback` removes it, and so does `--remove` here |

On a new install, the labels start with `org.ea-system`. An install that
was deployed under the legacy prefix keeps its original labels. The
installers and `preprocessor/launchd_labels.py` use whichever plist is
already installed. In the commands below, read `org.ea-system` as the
prefix that applies to your install.

Both plists set `KeepAlive`, which restarts the service on exit. The restart
is throttled to 10 s for the bot and 5 s for the mediator. Both plists also
set `RunAtLoad`, which starts the service at boot without requiring a login.

The launcher refuses to start a service if an env file, or the directory it is in, is not owned
by the owner, is group-writable or world-writable, or is a symlink. The launcher logs the
refusal and exits with code 78. The launcher reads `KEY=VALUE` lines only. It never evaluates
them as shell commands. For the mediator, the launcher then runs
`/usr/bin/sandbox-exec -f /usr/local/libexec/ea-mail-mediator.sb`. The launcher refuses to
start the mediator when that profile is missing, or when the profile or `/usr/local/libexec` is
not owned solely by root. An update does not change that profile. The doctor compares it with
the one the code writes now and names the root step when the two differ, and
`sudo bash deploy/apply-host.sh` then counts the services as not done. The launcher exports only the keys that a service takes from the env
files. It prints any other key to stderr.

**The mediator's sandbox.** This is the macOS equivalent of the Linux
unit's sandbox (see docs/security-model.md, "The mediator's sandbox"). macOS does
not start any setuid program from inside a sandbox. Because of this, `sudo`
(the resident-side file copies run through `sudo -u ea-bot`) is the one
program the profile starts outside the sandbox. A sandboxed process also
cannot apply a sandbox of its own. The PDF reader's child process applies a
stricter sandbox. It is started from inside the mediator's sandbox through
`sudo -n -u <you> /usr/local/libexec/ea-pdf-read`. This is a root-owned
wrapper. It takes a page count and nothing else. It runs the child under
the PDF reader's profile.

## Order

The single root step, `sudo bash deploy/apply-host.sh` from the checkout,
runs these steps in this order. Each step runs only when its check finds
it missing. Each step uses the values its one screen confirmed. See
`deploy/apply-host-macos.sh`. The overlay, ea-bot's token login, and the
`tailscale serve` line sit between steps 1 and 3. The cron lines come
last. Each step also runs alone:

1. `sudo bash scripts/install/setup-ea-user-macos.sh` (the service account and its own
   Claude Code).
2. On `assistant` and `collaborator`, the chat platform (SETUP.md "Web
   chat", or "Slack" with its tokens in `~/.ea-private/secrets.env`). On
   `reviewer` there is none.
3. `sudo bash deploy/macos/install-services.sh`, in every mode. It
   installs the mediator job always and the bot job only when the mode
   has a chat platform (a bot job from an earlier mode is removed).
   Step 3 of it seeds
   `chat.json` from `ea-config.json`'s chat block **only when the file is
   missing**. Run before step 2, it would freeze the template values, and the
   bot would keep reading them. To re-seed after a chat change: delete
   `~/.ea-private/chat.json` and re-run the installer.
   Step 3 never asks a question (it runs two sudo hops down, where a typed
   answer does not arrive): a value the seed must confirm comes as a flag
   it passes through (`--confirmed FILE` from the one root step's screen,
   `--calendar-account <addr>`, `--profile-name "<name>"`,
   `--calendar-id`, the `--chat-*` flags of `owner_trust.py seed`), or you
   run `python3 preprocessor/owner_trust.py seed` at a terminal first. A
   missing value stops the installer before step 4 and prints both forms.
4. `sudo bash deploy/enable-mail-mediation.sh` (macOS-aware): turns the flag
   on, self-tests the ea-bot → mediator path, then makes the tokens
   owner-only.

## Deploys

`.githooks/post-commit` becomes active after you run
`git config core.hooksPath .githooks`. When a commit lands on `main` in the
main checkout, this hook calls `deploy/macos/deploy.sh` on macOS. You can
also run that script by hand, as the owner:

1. fetches HEAD into ea-bot's clone (`/Users/ea-bot/ea-system`), after
   checking that the directory exists, is owned by the owner, and is not
   writable by others;
2. mirrors HEAD into `/opt/ea-system` with `git archive`;
3. if bot code changed, waits up to 1200 s for in-flight turns (tracked in
   `~/.ea-private/bot-inflight.json`), then runs
   `sudo -n launchctl kickstart -k`;
4. if mediation code changed, restarts the mediator the same way.

Commits on another branch (such as an install branch) do not trigger
a deploy. Run `bash deploy/macos/deploy.sh` to deploy them.

## Python environments

Three interpreters are in use. Each one must have a `requirements.txt`:

| Who | Interpreter | Made by |
|---|---|---|
| the services (owner) | `~/ea-system/.venv` (Python 3.14; `ortools` has no 3.15 wheel yet) | `python3.14 -m venv .venv` in the repo |
| ea-bot's Claude and its tool calls | `/Users/ea-bot/ea-system/.venv` (the bot puts it first on PATH when it holds every package of `requirements.txt`); with no such venv, the Python setup filled (below) | the owner, in the deployed clone, which the owner owns; else `install.sh` |
| cron (`/opt/ea-system/run-agent.sh` and bare `python3` lines) | the owner's venv, through a `PATH=` line at the top of the crontab, or the Python `install.sh` recorded, through the block's own line; the assistant's tool calls in a scheduled run take the folder below | `scripts/install/setup.sh` / SETUP.md "The venv on the cron PATH" |

`/opt/ea-system/.venv` never exists. Every deploy mirrors git, and the venv is
not in git.

**The services' PATH.** The bot hands its own PATH to the assistant's tool
calls. `install-services.sh` writes it into the three service files: the
checkout's `.venv/bin`, the folder of the Python setup filled, then
`/usr/local/bin`, `/opt/homebrew/bin` and the system folders. So a bare
`python3` in a chat turn is the filled one, also beside a newer Homebrew
`python3`. `preprocessor/resident_python.py` finds that folder:

- It follows the record of `install.sh`, then `/opt/homebrew/bin/python3`
  and `/usr/local/bin/python3`, to the folder where the link ends.
- For Homebrew it names `opt/python@3.12/libexec/bin`, not the versioned
  folder in the `Cellar`: a `brew upgrade` removes that one.
- It takes a folder only when ea-bot can start its `python3` with the
  packages, and when ea-bot can change nothing in it, above it or on
  the way its links take: the services run as you on the same PATH. It
  never takes a folder in your home. With none, the PATH names the system
  folders only, and the step says so.

These also read the folder back from the service file, which only root
writes:

- a Codex turn and the mediator's ea-bot children;
- a scheduled plugin (`run-plugin.sh`): its `collect.py` runs on that
  Python when ea-bot has no environment of its own, and its model step has
  the folder on its PATH;
- `scripts/ea-bot-shell.sh`, a plugin's card and its tests, the web form
  step, and the publish step of a site or an Overleaf project;
- the crontab block, where `setup.sh` writes the folder after the folder of
  `install.sh`'s record, which is in your home and closed to ea-bot. A
  scheduled briefing hands the block's PATH on to the assistant.

The web form step takes the first Python that holds the form tool's
libraries: ea-bot's environments, then that Python, then `/usr/bin/python3`.
The small helpers that read or tidy ea-bot's files run on
`/usr/bin/python3`.

An hourly update writes neither the service files nor the crontab. So the
scripts and the code above change with the update, and take the folder when
the service file names it. The service files and the crontab block of a Mac
installed before this order need `sudo bash deploy/apply-host.sh` once: it
counts the services, the cron lines or both as steps to do, and writes them
again.

## Troubleshooting

**State of everything:** `sudo bash deploy/macos/install-services.sh --status`

**A service is not running.**
```bash
sudo launchctl print system/org.ea-system.ea-chat-bot | grep -E 'state|pid|last exit'
tail -30 ~/.ea-private/logs/org.ea-system.ea-chat-bot.launchd.log
```
- `last exit code = 78` and an `ea-service-run:` line: an env file or
  `~/.ea-private` has the wrong owner or mode. Fix with `chmod 600` /
  `chmod 700`; do not loosen the launcher. For the mediator, the line may
  name its sandbox profile: run `sudo bash deploy/macos/install-services.sh`
  again, which writes it root-owned.
- A Python traceback: the service's own error. For the bot, the usual causes
  are a chat platform not configured, or `chat.json` seeded with template
  values (re-seed as in "Order").
- Restarting every 10 s: `KeepAlive` is restarting a crash. The log has it.

**Restart by hand:** `sudo launchctl kickstart -k system/org.ea-system.ea-chat-bot`
**Stop until next boot:** `sudo launchctl bootout system/org.ea-system.ea-chat-bot`
**Start again:** `sudo launchctl bootstrap system /Library/LaunchDaemons/org.ea-system.ea-chat-bot.plist`

**`Bootstrap failed: 5: Input/output error`.** The old instance is still
being torn down (the bot drains in-flight work for up to 80 s after its
SIGTERM) and launchd refuses a second copy of the label until it is gone.
Wait until `sudo launchctl print system/<label>` says the service could
not be found, then run the `bootstrap` line again. The installer's step 7
and `deploy/macos/launchd-reload.sh` do this wait for you.

**The bot runs old code.** Compare `cat /opt/ea-system/.deployed-commit` with
`git rev-parse --short HEAD`. If they differ, `bash deploy/macos/deploy.sh`. If
they match, restart the bot.

**The deploy says it could not restart.** `/etc/sudoers.d/ea-services` is
missing or names other labels. Re-run `install-services.sh`. Check with
`sudo -l`.

**The deploy says UNSAFE DEPLOY TREE.** `/Users/ea-bot/ea-system` or its
`.git` is not owned by you, or is group- or world-writable, or is a symlink.
That is the check working: something changed the tree. Look before fixing;
`sudo bash scripts/install/setup-ea-user-macos.sh` re-creates a safe copy if you move the bad
one aside.

**ea-bot's tool calls fail with `ModuleNotFoundError`.** With no venv for
ea-bot, run the doctor: its `ea-bot: packages` row names the fix. A venv
that is there is stale: rebuild `/Users/ea-bot/ea-system/.venv` as the owner with
step 2 of "Python packages in three places" ([SETUP.md](SETUP.md)). Do not
run `venv` or `pip` in that folder.
A venv that lacks a requirement does not lead the chat lane's PATH; the
bot's log names the missing packages at start (`tool PATH:`).

**After a macOS upgrade.** Plists in `/Library/LaunchDaemons` survive. If
System Settings > General > Login Items & Extensions lists them under
"Allow in the Background" as off, turn them on.

## Restarts and FileVault

With FileVault on, after an unplanned reboot (power loss, crash) the Mac
waits at the FileVault password screen and **nothing runs**: no
LaunchDaemon and no cron. This is FileVault working as intended. Keep
FileVault on, since this machine holds the mail tokens.

- For planned restarts, such as macOS updates, run
  `sudo fdesetup authrestart`. This command stores the unlock credential for
  one restart, so the Mac comes back without needing a password.
- Once the Mac is unlocked, the LaunchDaemons start the mediator and the
  chat bot. The bot then serves the web chat again. The `tailscale serve`
  route is a Tailscale setting and is not affected by the restart.
