# macOS Compatibility

The install on a Mac is [install-macos.md](install-macos.md), step by step,
and every difference from a Linux install, with how far it is shown to work
and the issue that holds the open work, is in
[dev/macos-parity.md](dev/macos-parity.md). This page keeps what the first
installs on a Mac taught and what the code now does about each point.

A Mac can also skip the Graph and Google app registrations and use the
accounts in System Settings > Internet Accounts, through EventKit and
Mail.app: [macos-native-accounts.md](macos-native-accounts.md) (a design
with a prototype; #520).

---

## What the code handles on its own

### 1. Claude binary location (`ea-chat-bot.py`)

`CLAUDE_BIN` is found by searching the `CLAUDE_BIN` env var → ea-bot's own
`<ea-bot home>/.local/bin/claude` → `/usr/local/bin/claude` → `/usr/bin/claude`
→ `which claude`. No hardcoded path. The bot launches Claude as ea-bot, so the
binary has to be one ea-bot can execute: your own install (under your home,
which stays private) is not, and the setup scripts give ea-bot its own native
install in its own home, which updates itself. Never share or sync your copy
into ea-bot's space.

### 2. Process isolation (`ea-chat-bot.py`, `run-agent.sh`)

Isolation runs Claude subprocesses as a separate `ea-bot` Unix user so
Claude cannot touch source code, config, or auth tokens. It is
**mandatory**: Layer 1 of the security model (`docs/security-model.md`). Both
`ea-chat-bot.py` and `run-agent.sh` refuse to start if the `ea-bot` user is
missing, and there is no `EA_ISOLATION_MODE` opt-out. An earlier iteration
of the code auto-disabled isolation on Darwin; that behaviour has been
removed because any fail-open path silently invalidates the security model.

`sudo -u ea-bot` behaves the same way on a Mac. The differences are in
the tools and in what macOS offers around the account; the parity table
lists each, among them the ones a Mac cannot give yet (other users'
processes stay visible, the token folder cannot be pinned, no network
policy).

- The ea-bot user's home lives under `/Users/`. The code looks the path up
  via `pwd.getpwnam`, so no path is hardcoded.
- User management uses `dscl` rather than `useradd`.

**Setup:** the one root step, `sudo bash deploy/apply-host.sh`, runs
`scripts/install/setup-ea-user-macos.sh` as its first step. It creates a
hidden `ea-bot` service account (UID 499, not on the login window, shell
`/usr/bin/false`, no password), deploys the source tree to
`/Users/ea-bot/ea-system/`, sets the same permission model as the Linux
script (source read-only, state read-write, config read-only), gives
ea-bot its own Claude Code, and writes the sudoers rule that lets you run
any command as ea-bot (the bot and `run-agent.sh` run `sudo -u ea-bot env
... claude`, so a claude-only rule would refuse them; it gives ea-bot
nothing). Re-runnable.

**Manual fallback** if the script hits issues on your macOS version:
```bash
sudo dscl . -create /Users/ea-bot
sudo dscl . -create /Users/ea-bot UserShell /usr/bin/false
sudo dscl . -create /Users/ea-bot RealName "EA Bot"
sudo dscl . -create /Users/ea-bot UniqueID 499
sudo dscl . -create /Users/ea-bot PrimaryGroupID 499
sudo dscl . -create /Users/ea-bot NFSHomeDirectory /Users/ea-bot
sudo dscl . -create /Users/ea-bot IsHidden 1
sudo dscl . -create /Users/ea-bot Password '*'    # dscl -passwd refuses '*' on current macOS
sudo mkdir -p /Users/ea-bot && sudo chown ea-bot:ea /Users/ea-bot && sudo chmod 750 /Users/ea-bot
```
Then run the root step again; it does only what is still missing, and
the bot's startup log says `isolation: ENFORCED user=ea-bot home=/Users/ea-bot ...`.

### 3. Python

Apple's `/usr/bin/python3` is 3.9, below the floor. `install.sh` installs
Homebrew's `python@3.12` when no supported one is there, records it as
`~/.local/share/ea-system/bin/python3`, and installs the packages into it;
a Mac install has no venv (docs/SETUP.md "macOS notes"). The services name
that interpreter, and the crontab block `scripts/install/setup.sh` writes
starts with a `PATH` line that names it, since cron's own PATH finds
Apple's 3.9 (#865).

### 4. Portable shell

`readlink -f`, `stat -c` and coreutils `timeout` are not on a Mac (or not
in the same form). The scripts that run there resolve links with Python or
`cd -P`, fall back to `stat -f`, and `run-plugin.sh` bounds a plugin's run
with `scripts/run-bounded.py` where `timeout` is missing (#866). The root
step's macOS order is bash 3.2, the one macOS ships.

### 5. Timezone detection (`scripts/install/user_init.py`)

`detect_system_timezone()` tries `systemsetup -gettimezone` on Darwin
before falling back to `timedatectl` and `/etc/timezone`.

### 6. Services

The bot and the mail mediator are root-owned LaunchDaemons that run as
you (`deploy/macos/install-services.sh`, the macOS form of the hardening;
[macos-services.md](macos-services.md)). The root step writes and loads
them; there is no LaunchAgent to write by hand.

---

## Still by hand on a Mac

### A. Order: config templates before Google auth

Copy the config templates (`scripts/install/setup.sh`) BEFORE running Google Calendar auth
(SETUP.md "Google OAuth app").
`google_calendar_client.py --setup` reads `~/.ea/config/scheduling-preferences.json`
and fails if it doesn't exist. Populate the `calendars` section with the user's
Google accounts before running `--setup`.

### B. Google Cloud OAuth: add test users

Google Cloud projects in "Testing" mode require each Google account to be added
as a test user before it can complete the OAuth flow:
APIs & Services → OAuth consent screen → Test users → Add users

### C. Slack app: Event Subscriptions

SETUP.md "The Slack app" lists this step; it was missing once. After enabling Socket Mode and
Interactivity:
1. Event Subscriptions → Enable Events → On
2. Subscribe to bot events: `message.channels` and `message.groups`
3. Save (reinstall app if prompted)

Without this, the bot connects but receives zero message events. Symptom: logs
show "Bolt app is running" but no "RAW message event" lines appear.

### D. Web chat: the Tailscale sign-in needs Tailscale running as root

The web chat takes the `Tailscale-User-Login` header only when the
connection's client end belongs to Tailscale's own daemon. Linux reads
`/proc/net/tcp`; a Mac has no `/proc`, so the bot reads the kernel's TCP
socket list (`net.inet.tcp.pcblist_n`) for the client socket's record:
root must have made it, and the process that last used it must be
Tailscale's daemon running as root from where it is installed
(`botcore/botcore/chat/mac_peer.py`; docs/security-model.md "Web chat" has the
whole rule). Which Tailscale you run decides:

- **The standalone app** (from tailscale.com): its network extension
  `io.tailscale.ipn.macsys.network-extension` runs as root. A browser on
  your tailnet signs in without pairing once the checks below hold.
- **Homebrew's `tailscaled`**, started with `sudo brew services start
  tailscale`: root too, the same. Started without `sudo` it runs as you,
  as below.
- **The App Store app**: its extension runs as you. Every process of
  yours has that uid, so no check can tell the extension's connection
  from theirs, and the header is not taken. A tailnet device gets `401
  {"error": "not the owner", "hint": ...}` until it is paired: pair each
  browser once with `~/.ea-private/webchat-pair.token` (SETUP.md "Web
  chat", step 4); the `ea_web` cookie keeps it signed in.

Over loopback TCP the shared checks then apply as on Linux: Tailscale
1.98 or newer on its TUN device, a request from another device of the
tailnet, and a release the chat lists as safe over TCP or proof that the
assistant's account cannot use the daemon's local API. On a Mac that
proof comes from the root step for the network policy (`sudo bash
deploy/enable-resident-netpolicy.sh`): its job puts a deny for the
assistant on the standalone app's token files and the open-source
daemon's socket every minute, checks as the assistant that a read and a
connect fail and that no earlier connection is left, keeps pf refusing
the assistant this Mac's loopback port, and records it; the chat reads
that record, at most three minutes old. A Mac install gets no grace. The
doctor's `web chat: sign-in` row names the Tailscale it finds and its
version, and its `web chat: Tailscale sign-in` row says whether the
login counts and the fix. The `tailscale serve` line is the same for all three, and only
its HTTP(S) proxy form is supported: a raw TCP forward (`tailscale serve
--tcp`) to the chat's port would let any tailnet peer send the sign-in
header. A Unix socket target
(`tailscale serve unix:<path>`) is no way round this: the standalone
app's extension runs in Apple's app sandbox, which refuses it a connect
to a socket outside its own containers.
