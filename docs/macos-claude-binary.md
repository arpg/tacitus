# macOS: the claude binary ea-bot runs

*First written 2026-10-16 on a macOS install during `/setup`. Revised 2026-10-16 with
the v1.2.0 upgrade: ea-bot now has its own Claude Code.*

This page is for an install that uses Claude, alone or beside Codex. With
Codex alone, ea-bot has no Claude Code and none of this applies
(SETUP.md "Claude or Codex").

## The decision

ea-bot runs **its own native install** of Claude Code at `/Users/ea-bot/.local/bin/claude` (a
symlink into `/Users/ea-bot/.local/share/claude/versions/`). The install updates itself.
Nothing is copied from the owner's install. `scripts/install/setup-ea-user-macos.sh` step 6b
installs it. `scripts/ea-doctor.py` checks it. This is upstream's design (CHANGELOG v1.2.0,
SETUP.md "The service account").

| Path | Owner | What it is |
|---|---|---|
| `/Users/ea-bot/.local/bin/claude` | ea-bot | The binary ea-bot runs. |
| `~/.ea-private/bot.env` | owner 600 | `CLAUDE_BIN=/Users/ea-bot/.local/bin/claude` pins the bot to it. |
| `/Users/ea-bot/.claude/settings.json` | ea-bot 600 | ea-bot's login token (below). No `DISABLE_AUTOUPDATER`. |

## Why, and what it gives up

The owner's install lives under the owner's home directory. Access to that
directory is closed to ea-bot on purpose (`docs/security-model.md`: a
prompt-injected EA is an ea-bot shell). Because ea-bot cannot read or
execute the owner's install, ea-bot cannot run it.

The first macOS install used a root-owned copy at `/usr/local/bin/claude`.
A root LaunchDaemon synced this copy from the owner's version every six
hours. That design was replaced for two reasons:

- **The gain was narrow.** A root-owned binary stops an injected ea-bot
  session from replacing the program it runs. However, ea-bot still controls
  its own `~/.claude` directory, which holds settings, hooks, and MCP
  config. A hook can run any command when claude starts. So an injected
  session can persist through config with either design. In both designs,
  the injected code runs only as ea-bot.
- **It cost a root job and a lasting fork.** A root process read files from
  the owner's home. Every upstream release caused a conflict in the setup
  script, the doctor, and these docs.

What remains true: the binary is writable by ea-bot. After an injection,
treat ea-bot's entire `~/.local` and `~/.claude` directories as
attacker-controlled. The owner's home stays closed. Nothing runs ea-bot's
binary as the owner or as root.

Rejected earlier, still rejected: ACLs that let ea-bot traverse the owner's
home to `~/.local/bin`. Granting "search" on the home directory lets ea-bot
open any world-readable file whose name it can guess. On that install,
these files include `~/.huggingface_token`, `~/.docker/config.json`,
`~/.zshrc`, and `~/.zshenv`.

## How each caller finds claude

- **The bot** (`ea-chat-bot.py`, `_detect_claude_bin`): The bot checks for the binary in this order.
  First, it uses the path in `$CLAUDE_BIN`, which is set in `bot.env`. If that is not set, it uses
  `/Users/ea-bot/.local/bin/claude` if the owner can see it. If that path does not exist, it uses
  `/usr/local/bin/claude`. If none of those exist, it runs `which claude`. The startup log line
  names the choice: `claude_bin=...`.
- **Cron agents** (`run-agent.sh`): Cron agents invoke the binary through
  `sudo -u ea-bot env PATH="$EA_BOT_HOME/.local/bin:$PATH" bash -c "... claude ..."`.
- **The ea-bot shell** (`scripts/ea-bot-shell.sh`): The ea-bot shell uses the same lookup order as
  the bot, tested as ea-bot.

## ea-bot's Claude login: a long-lived token, not the keychain

On macOS, Claude Code stores its login in the keychain. It does not fall back
to a file. ea-bot is a hidden service account. It has no login keychain.
Because of this, running `/login` as ea-bot ends in "Couldn't save your
login". A keychain dialog offering "Reset To Defaults" appears in the owner's
desktop session. **Click Cancel there**. The effect of a reset on the owner's
keychain is unclear. The risk is to the owner's own keychain.

A keychain made for ea-bot does not solve the problem. macOS unlocks a
keychain per security session. Tested 2026-10-16: a test keychain unlocked
from the owner's shell read fine from three later sudo sessions. It failed
from cron's session with exit 36 (user interaction not allowed).

So ea-bot uses a subscription token instead:

```bash
cd / && sudo -u ea-bot env HOME=/Users/ea-bot /Users/ea-bot/.local/bin/claude setup-token
```

The token is approved in the browser with the EA's subscription account. It is stored as
`env.CLAUDE_CODE_OAUTH_TOKEN` in `/Users/ea-bot/.claude/settings.json` (ea-bot, mode 600). The one
root step (`sudo bash deploy/apply-host.sh`) does both through `scripts/install/ea-bot-token.sh`
when the token is missing. The script runs the command above. It reads the pasted token without
echoing it. It writes the token as ea-bot. It proves the token with one short turn. Claude reads
that file at every start. The bot, cron and `scripts/ea-bot-shell.sh` all get the token with no code
change.

- **It expires about a year after it is made: renew around 2027-10.** Run the
  command above again and replace the value. `scripts/ea-doctor.py` reports the
  login as `CLAUDE_CODE_OAUTH_TOKEN in .claude/settings.json (renew yearly)`.
  When the token lapses, every EA turn fails with an authentication error.
- ea-bot can read the token, as on Linux, where ea-bot owns its
  `.credentials.json`.
- **Keep one copy of the token, in this file.** Claude takes
  `env.CLAUDE_CODE_OAUTH_TOKEN` from its settings over the same name in its
  environment. It also takes either of those over a browser login. A
  `CLAUDE_CODE_OAUTH_TOKEN` line in the owner's `~/.ea-private/bot.env` or
  `secrets.env` is a second copy that nothing uses. The service loads every
  line of those files (systemd `EnvironmentFile=`, or `ea-service-run.sh` on a
  Mac), but no Claude call the bot makes gets it. Chat turns, the cron lanes,
  the hosted text calls, the judges and the tuning runs all sign in from this
  file. A value passed on a `sudo` command line would show in the process list
  to every local account. The legacy `~/.ea/.env.secrets` is not read for it
  (`scripts/owner-io.sh` and `owner_trust.SECRET_KEYS` leave the name out).
  However, a hardening run (`owner_trust.py seed`) copies that whole file into
  `secrets.env` when `secrets.env` is missing. A token there can stay behind as
  an old copy. To change accounts, run `scripts/install/ea-bot-token.sh` again,
  delete the line from `bot.env`, `secrets.env` and `.env.secrets`, then
  restart the chat bot and the resident.
- The token covers the model. The claude.ai connectors (Gmail, Google Calendar
  MCP) may not come with it. The EA reads Outlook and the Google calendars
  through its own clients and the mail mediator.
- The reply footer and the `usage` chat command read the plan's windows from
  the `rate_limit_event` each Claude run prints (`preprocessor/rate_limits.py`,
  docs/ea/usage-tracking.md), so they work on this token. The usage endpoint
  (`https://api.anthropic.com/api/oauth/usage`) does not accept this token. It
  answers HTTP 429 or a scope error while model calls on the same token work.
  `preprocessor/claude_usage.py` keeps it as the last fallback only, with this
  token alone: it never opens the file that a browser login is in.
- `connect Claude` in the chat names this step on a Mac: the sign-in card does
  not work there, since Claude Code keeps a browser login in the Keychain.
- Set it without printing it: copy the token, then pipe `pbpaste` into a
  `sudo -u ea-bot` writer, and clear the clipboard with `pbcopy < /dev/null`.

## sudoers

The file `/etc/sudoers.d/ea-bot` contains the rule
`<owner> ALL=(ea-bot) NOPASSWD: ALL`.

The upstream script writes `NOPASSWD: <claude path>`. Both callers
(`ea-chat-bot.py` and `run-agent.sh`) run `sudo -u ea-bot env ...`. The
command that sudo matches is therefore `/usr/bin/env`, not the claude
binary. A rule that names only the claude path refuses both callers. Tested
on macOS, 2026-10-16: `sudo -n -u ea-bot <claude> --version` worked, but
`sudo -n -u ea-bot env HOME=/Users/ea-bot <claude> --version` returned
`sudo: a password is required`. A rule that names `/usr/bin/env` is no
narrower, because env can run any command. The rule lets the owner switch
to the less-privileged ea-bot account. It does not grant ea-bot any
additional privileges. This issue was reported upstream.

Test note: running `claude` as ea-bot from inside the owner's home directory
fails with `error: An unknown error occurred (Unexpected)`. This happens
because ea-bot cannot access the owner's working directory. Run the command
from `/` or `/tmp` instead.

## Troubleshooting

**Which binary does the bot run?** Run
`grep claude_bin= ~/.ea-private/logs/org.ea-system.ea-chat-bot.launchd.log | tail -1`
to find the path the bot uses.

**Is ea-bot's install current?**
```bash
cd / && sudo -u ea-bot env HOME=/Users/ea-bot /Users/ea-bot/.local/bin/claude --version
cd / && sudo -u ea-bot env HOME=/Users/ea-bot /Users/ea-bot/.local/bin/claude update
```

**It is missing.** Reinstall as ea-bot by running
`sudo -u ea-bot env HOME=/Users/ea-bot bash -c 'curl -fsSL https://claude.ai/install.sh | bash'`.

**The EA fails with `sudo: a password is required`.** The sudoers rule
no longer matches the command the caller runs. This usually happens
because a re-run of an upstream setup script overwrote the rule with a
claude-only version. Check with `sudo -l -U <owner>`. The output must
list `(ea-bot) NOPASSWD: ALL`.
