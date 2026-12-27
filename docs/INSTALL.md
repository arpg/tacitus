# Installing Tacitus

An install has three parts. You prepare the accounts, which is mostly
waiting for your IT group. You run one command, and setup asks you its
questions, on a page in your browser or in the terminal. Then, for
the first week, the EA asks you one question a day to learn your
preferences.

Setup runs every command it can. A fresh `assistant` install with the
web chat, on Linux or macOS, needs seven steps from you once IT has registered
the app: one command that needs your password, the sign-ins in a
browser, and your phone. [Your steps](#your-steps) lists them. A
`reviewer` install without Google needs three.

[SETUP.md](SETUP.md) is the reference behind each step. You need it only
when a step fails or you want the background. Setup and the health check
point you to the right section.

## 1. Before you start

Start the IT request first. You can complete everything else in one
sitting.

| What | Needed for | Lead time | How |
|---|---|---|---|
| An always-on machine with `sudo` | every mode | none | Linux (a server, a NUC) or macOS. WSL2 is untested. |
| An AI plan: Claude Pro or Max, or a ChatGPT plan with Codex | every mode, one of the two or both | minutes | The assistant does its work with it, on your quota. The assistant's own account on the computer signs in for itself. Setup installs Claude Code for you; you install Codex first (`npm install -g @openai/codex`, or `brew install --cask codex` on a Mac). What differs: SETUP.md "Claude or Codex". |
| An Outlook app registration | every mode | days, sometimes weeks | Send [docs/it-request.md](it-request.md) to your IT group. It lists the permissions, the data flow and the security model. If you can register apps yourself, see SETUP.md "Microsoft Graph app registration". |
| A Google Cloud OAuth app | Google Calendar or Gmail | 15 minutes | SETUP.md "Google OAuth app". Google shows an "unverified app" screen at sign-in; continue through "Advanced". You are the only user. Publish the app, or Google ends the sign-in every 7 days. |
| An `EA-Managed` Google calendar | `assistant` and `collaborator` (optional on `reviewer`) | 2 minutes | A secondary calendar where your scheduling rules live as recurring events. Setup tells you when to create it. |
| Tailscale on the machine and on your phone | `assistant` and `collaborator` with the web chat | minutes | The bot serves the web chat on your tailnet. See [Choosing a chat platform](#choosing-a-chat-platform). In Docker, a TLS proxy and a host name take its place ([docs/docker.md](docker.md#web-chat)). |
| A Slack workspace | `assistant` and `collaborator` on Slack instead | minutes | One private channel and one bot app (SETUP.md "Slack"). |
| A model you host | advanced, optional | varies | Any OpenAI-compatible endpoint (vLLM, Ollama). It reads mail and writes drafts in place of Claude. Setup skips it unless you ask (SETUP.md "Advanced: your own model"). See [docs/remote-llm.md](remote-llm.md). |

The machine must have Python 3.10 through 3.14 installed. On macOS, use
Homebrew's Python. Apple's `/usr/bin/python3` is version 3.9, which is
too old. `install.sh` checks the Python version and names the command
that installs whatever is missing. [install-macos.md](install-macos.md)
walks you through the Mac setup one step at a time. It shows what each
step displays and what to do when it displays something unexpected.

## 2. Choose a mode

Setup asks this question first. `assistant` is the default mode.

| Mode | What you get | Time to install |
|---|---|---|
| `reviewer` | No chat. Triage, the ledger, drafts in your voice left in your mailbox, meeting times proposed in the report (no holds or events: nothing places one without the chat buttons). Reports land in `~/.ea/state/reports/<agent>-latest.md` on the schedule you pick: weekdays, every day, or only when you run `./run-agent.sh morning-briefing --now`. A phone push if you want one. You work with the EA in the Claude Code shell and send drafts from Outlook yourself. | About an hour |
| `assistant` | One chat on your phone: the web chat (or Slack) with the EA channel, your DM with the Send and Create cards, scheduling and digests in the same app, plugins. No project rooms. | Longer: the seven steps below. |
| `collaborator` | The assistant, plus a room for each big project. | The same as `assistant`. |

Without a chat, there are no cards. Sending requires a card's token. A
`reviewer` install therefore cannot send mail or create an event at all.
To configure a reviewer so that it also writes no drafts, set
`"drafting": false` in `~/.ea/config/ea-config.json`. A deny list in
every launcher enforces this setting.

To add the chat later, run
`./scripts/install/setup.sh --profile assistant --install-cron` (this
records the new mode), then run `claude "/setup"` in the checkout.
Setup skips steps that are already done. Between `assistant` and
`collaborator`, nothing else changes. Run
`python3 preprocessor/ea_config.py set-profile collaborator` to turn
the project rooms on. Run `set-profile assistant` to turn them off.

## 3. Run the installer

Run this on the machine where the EA will run:

```bash
git clone https://github.com/arpg/tacitus.git ea-system && cd ea-system && ./install.sh   # clone, install, open setup
```

Or run this from any directory, even when no checkout exists yet:

```bash
curl -fsSL https://raw.githubusercontent.com/arpg/tacitus/main/install.sh | bash   # the same installer, fetched
```

`install.sh` checks for git, curl, Python and sudo. It names the command for
anything it finds missing. It reports how many of the later steps you must
perform yourself and how many require your password. It clones the repository
to `~/ea-system` when you are not already inside a checkout, and installs the
Python packages. Running `install.sh` again reports what is already done and
moves on to the remaining steps.

It also finds out which AI you use:

- **Claude alone.** It installs Claude Code if that is missing, and opens it on
  the `/setup` skill.
- **Codex alone.** It installs no Claude Code, and no later step asks for a
  Claude login. It shows what you do not get with Codex alone, and why you sign
  in to Codex twice. Then it starts the setup page
  (`scripts/install/setup_web.py`), which asks the same questions in your
  browser with no AI behind it and ends with the steps left for the terminal.
- **Both.** It sets up both, and you pick the one that does the work.

It asks you only when the computer does not show the answer: neither program is
there, or both are and you use both (SETUP.md "Claude or Codex"). It keeps your
answer for the later steps and for the next run.

| Option | Effect |
|---|---|
| `./install.sh --check` | Print what the computer has and how many steps are yours; install nothing |
| `./install.sh --no-launch` | Install, then print the two commands to start setup by hand (`cd ~/ea-system`, then `claude "/setup"`, or the setup page on Codex) |
| `./install.sh --models codex` | Say which AI you use, `claude`, `codex` or `both`, in place of the question |
| `./install.sh --harness codex` | With both, give the work to Codex, and run setup on the setup page; `claude` gives it to Claude. `EA_HARNESS=codex` does the same |
| `EA_SRC=<dir>` | Clone somewhere other than `~/ea-system` |
| `EA_REPO=<url>` | Clone from another URL, for example your fork |
| `EA_PYTHON=<path>` | Use this Python when the first one on PATH is too old or too new |
| `EA_BRAND_FILE=<file>` | Show the product name in this JSON file's `product` key (default: `config/brand.json` when it exists, else Tacitus) |

### Keep a second terminal open

Some steps need your password or a pasted address. These are the Google
sign-in and the one root step (steps 4 and 6 below). Setup cannot type
those for you. Setup asks you to open a second terminal in the checkout. It
gives you the exact line to run there. It checks the result before it goes on.

### What setup asks

Setup first opens a page in your browser. The page shows the same questions,
one screen per topic, on your phone or laptop
([docs/setup-web.md](setup-web.md)). The page writes the same files as the
terminal and does not sign in to any service. Setup continues from where the
page stops. Alternatively, you can answer in the terminal, one question at a
time.

The first run asks about eight questions: the mode and the notice, your
name and work address, your time zone, the chat and its address, and
how Outlook signs in. Every other question keeps its default and is
asked later: in the first week (your sign-off and tone, whose mail must
never be buried), the first time you need it (Google Drive), or when you
ask. The page's "More questions" link, or
`python3 scripts/install/user_init.py --all`, shows the full list now.

1. **Mode.** `reviewer`, `assistant` or `collaborator`, and the "Your
   responsibility" notice from the README. A reviewer also picks when its
   reports come and whether it leaves drafts.
2. **You and your institution.** Name, work address and time zone. Your
   institution's mail domains start as your address's domain. A first
   email to anyone outside those domains always waits for your approval.
3. **Outlook.** The ids from your IT group, then a sign-in in the
   browser. If IT has not answered yet, setup fills in the request for
   you and stops. Run `claude "/setup"` in the checkout when IT answers;
   setup resumes where it stopped.
4. **Google** (optional). The accounts to read, a sign-in, the
   `EA-Managed` calendar, and your working hours.
5. **The service account.** It is part of the one root step (step 6
   below). Setup does not ask again which AI you use; `install.sh` has
   your answer. With both, you can change which one does the work in the
   chat's Settings, then Models.
6. **Chat** (`assistant` and `collaborator`). Setup asks which: the web chat
   (recommended, self-hosted) or Slack. For the web chat it asks this
   machine's tailnet name and your Tailscale login and writes the
   settings; the one root step publishes the chat on your tailnet.
7. **Extras** (optional). Claude Code connectors, when you use Claude. A model you host is an
   advanced step that setup skips unless you ask for it.
8. **Acceptance.** The one root step creates the service account, locks
   down permissions and installs the scheduled jobs. Then the health
   check and one briefing, so you can see where it lands.
9. **First week.** Three preference questions, in your own words.

### Your steps

Setup cannot type your password, sign in for you in a browser, or hold
your phone. These are the steps it hands to you, in install order, for
a fresh `assistant` install with the web chat on Linux. Each line says
where you do it and what it does. The list comes from
`scripts/install/owner_steps.py`, which the installer, setup and the
setup page also read; `python3 scripts/install/owner_steps.py list --mode
<name>` prints it for your machine and mode, with what each step needs.

1. **Start the installer.** In a terminal on the machine:
   `./install.sh` (section 3). It installs Claude Code (unless you use
   Codex alone) and the Python packages, then opens setup.
2. **Sign in to Outlook.** In Claude Code, with a `!` in front (in a
   terminal, without it, when setup runs on its page):
   `! python3 preprocessor/graph_client.py --align --write`. It prints a
   link for your browser and keeps the EA's permissions to what the app
   grants.
3. **Make the Google OAuth app.** In the Google Cloud console: a project,
   the Calendar API, the consent screen published, and a Desktop client
   whose JSON you save as `~/.ea/auth/google_client_secret.json`
   (SETUP.md "Google OAuth app").
4. **Sign in to Google.** In the second terminal:
   `python3 preprocessor/google_calendar_client.py --setup` signs in each
   Google account the EA reads. Once the chat runs, you can say
   `connect Google Calendar <account>` there instead.
5. **Make the EA-Managed calendar.** In Google Calendar: a secondary
   calendar named `EA-Managed` with one recurring `wh Working Hours`
   event. The solver proposes times only inside it.
6. **Run the one root step.** In the second terminal:
   `sudo bash deploy/apply-host.sh`. It shows every value it will use on
   one screen and has you type back the web chat's address, its port and
   your login, which decide who can press Send. Then, in order and only
   where its check finds a step missing, it creates the `ea-bot` user and
   turns mail mediation on, writes the install overlay, signs ea-bot in
   to Claude when you use Claude (a link for your browser, then the code
   and the token),
   publishes the web chat on your tailnet, moves the services to
   `/opt/ea-system` and starts them, installs the scheduled jobs and runs
   the root scripts the boundary audit names. Each step says what it does
   and why before it runs. After its first run, log out of the computer
   and log in again, then start setup again: the settings open only to a
   login made after it.
7. **Pair your phone and install the app on it.** Once the bot runs,
   `python3 scripts/webchat-pair.py` prints a QR code and a link that pair
   one phone or browser, once, for ten minutes. Scan it with the phone's
   camera, add the chat to the Home Screen, and turn on Notifications in
   the channel drawer. Run it again for each phone or browser; a browser
   already signed in makes codes too (Settings, then Pair a browser).

The count leaves out the IT request, which comes before the install,
and the questions you answer, since setup writes the files. Codex, alone
or beside Claude, adds two steps, and both use your own ChatGPT account.
Before step 6, `codex login` in a terminal (`codex login --device-auth` on a
computer without a screen) signs in the Codex of your own account, which sorts
your mail. After step 6, `bash deploy/enable-codex.sh`
(in Claude Code, with a `!` in front) signs ea-bot in to a Codex of its
own with a code in your browser, and tests it. Naming Google
Drive accounts adds one: the Drive sign-in, which you start in the chat
(`connect Google Drive <account>`), or on `reviewer` in the second
terminal with `python3 preprocessor/drive_client.py setup --email <account>`.
A `reviewer` install skips step 7; without Google it also skips
steps 3, 4 and 5. A `collaborator` install has the same seven steps
as `assistant`. With Slack in place of the web chat, the Slack app
(SETUP.md "Slack") comes before step 6 and there is no step 7.

Each part of step 6 is its own script, and each script also runs on its own.
The single command only orders the scripts and asks once. On macOS step 6 is
the same command, with the same one screen. It follows the macOS
order defined in `deploy/apply-host-macos.sh` (see SETUP.md "macOS notes"
and "launchd"). The steps are: the account with `dscl`
(`scripts/install/setup-ea-user-macos.sh`), the overlay, ea-bot's token
login when you use Claude (ea-bot has no keychain), the web chat's `tailscale serve` line, the
LaunchDaemons (`deploy/macos/install-services.sh`), mail mediation
(`deploy/enable-mail-mediation.sh`), and the cron lines: seven
steps for `assistant`, as on Linux.

### Use Tacitus on your other devices

Once the chat runs on one device, add the other devices from that
device.

- **With Tailscale** on the other device: sign it in to your tailnet and
  open the chat's address (`https://<host>.<tailnet>.ts.net:8444/chat`).
  Your Tailscale login signs you in. On a phone, add it to the Home
  Screen.
- **Without Tailscale** (a work laptop, a computer you cannot install
  on): this needs the relay (SETUP.md "Web chat", step 6). On a device
  that is already signed in, tap **Settings** at the top right, then
  **Devices** and **A computer**. It shows a code and an address. On the computer, open
  that address (`tacitus-ai.github.io`) and type the code. The computer
  shows a six-digit code: tap **Approve** on the first device only when
  it shows the same six digits. Never send the code through chat or mail.

A computer set up the second way runs the app from the hosted site. You
trust that site when you set it up and at each update of the app, as you
trust the relay's copy ([docs/webchat-relay.md](webchat-relay.md), "The
hosted app"). Send and Create buttons stay off on it unless you allow
them when you approve.

### Choosing a chat platform

The `assistant` and `collaborator` modes need a chat platform. The chat carries your
most sensitive text: quoted mail, draft replies, and calendar detail. The platform
determines who holds that text.

| Platform | Where the conversation lives | What leaves your machine | History | Approvals | Phone | Setup |
|---|---|---|---|---|---|---|
| The web chat (recommended) | A file in your owner-private directory, inside your backups | Notifications, encrypted to your browser; off the tailnet, sealed relay frames | Unlimited and yours | Buttons on each card | The installed web app over your tailnet, or through the relay | SETUP.md "Web chat": a settings block and one `tailscale serve` line |
| Slack | Slack's servers, under Slack's terms and retention | Every message, file and card, with drafts and quoted mail | 90 days visible on the free tier | Buttons, and an Edit dialog | The Slack app | SETUP.md "Slack" |

The EA behaves the same on both platforms. The web chat is self-hosted:
the bot serves it, and no chat server or third party holds the
conversation. Use Slack if you already use it and accept its terms. A
Slack install can also run the web chat beside it (shadow mode, SETUP.md
"Beside Slack (shadow mode)"): each post appears in both, and you can
reply in either.

New chat features are added to the web chat first. Slack continues to
work as it does now and receives fixes, but not new features. On its
own, the web chat carries every post: the briefings and the plugins'
posts appear in the `ea` channel, the mail digests appear in a channel
of their own, scheduling requests from mail open as conversations in its
Scheduling channel, and the doctor checks its settings.

## 4. Check the install

```bash
python3 scripts/ea-doctor.py --profile <name>   # check each part the mode needs
```

The doctor prints PASS, WARN or FAIL for each part. Each FAIL includes
its fix and the SETUP.md section that explains it. Warnings about
features your mode does not use are expected. You can run it again at
any time. The root step is step 6 above. Run it again from the copy in
`/opt/ea-system` (on macOS, from your checkout). It runs only what is
missing:

```bash
sudo bash /opt/ea-system/deploy/apply-host.sh   # run each root step the boundary audit finds missing
```

To see a briefing now, without waiting for the morning:

```bash
./run-agent.sh morning-briefing --now   # one briefing now; --now skips the 4 AM gate
```

On `assistant` and `collaborator`, it posts in the `ea` channel. On
`reviewer`, it is in `~/.ea/state/reports/morning-briefing-latest.md`,
and on your phone if you set up the push. The same command gives a
reviewer a report whenever it wants one.

## 5. The first week

The morning briefing ends with one preference question each day for a
week. Answer the question in the thread, or in the shell on `reviewer`.
The EA stores each answer in your own words as a standing rule. Say "stop
the questions" to end the series.

You can change each rule later. You can change a rule by asking the EA
or by editing the file:

| Setting | What it controls | Where it lives |
|---|---|---|
| Inbox mode | Whether every message is an action item, and whether archiving closes the item | `~/.ea/config/ea-config.json` |
| Stale-thread threshold | Days without a reply before a thread counts as dropped | `~/.ea/config/ea-config.json` |
| Working hours, lunch, no-meeting days, priorities | When and how the solver proposes meetings | Recurring events on the `EA-Managed` calendar |
| Per-person scheduling, VIPs | Durations, buffers and priority by person | `~/.ea/config/scheduling-preferences.json` |
| Autonomy | What the EA does without asking. Sending, creating events and deleting always need your click. | `~/.ea/config/autonomy-tiers.json` |
| Standing rules | Your preferences in your words, by scope | `~/.ea/config/preferences.json`, written when you state a rule in chat |
| Mailing lists | Lists summarized as a digest instead of triaged one by one | `~/.ea/config/list-digests.json` |
| Writing style | Greeting, closing, tone and length per person | Measured from your sent mail each week |

## Other ways to install

**Docker.** The EA runs as containers on one host. No account, unit or crontab is needed on
the host. On `assistant` and `collaborator`, the bot container serves the web chat behind a
TLS proxy that you run. A Caddy example ships beside `compose.yaml`. No chat server is
needed. Claude, Codex or both do the work, as you choose.
[docs/docker.md](docker.md) covers the first run, the volumes, Codex, the web chat and the
differences from a host install.

**Without Claude Code.** The `scripts/install/user_init.py` wizard writes your
preferences and config files interactively. It does not create the service account,
the services or the scheduled jobs. It ends with the steps left for your install,
which is the list the setup page ends with. SETUP.md has the detail. The setup page,
`python3 scripts/install/setup_web.py`, asks the same questions in a browser
([docs/setup-web.md](setup-web.md)).

```bash
python3 scripts/install/user_init.py                       # every phase
python3 scripts/install/user_init.py --phase scheduling    # one phase again
python3 scripts/install/user_init.py --style-only          # measure your writing style again
python3 scripts/install/user_init.py --update              # every phase, showing current values
```

## Upgrade

**Updates install themselves.** On an install with an update channel (a
new install's template says `auto`), an hourly job installs each new
signed release once nothing is running, and switches back on its own when
the release does not come up healthy. The morning briefing says
`Updated to vX.Y.Z` once, the doctor's `updates` row and the `version`
chat command say what runs, and
`python3 /opt/ea-system/scripts/update.py status` says the rest. A
release that needs a Python package the install lacks installs it from
the release's own signed list of exact versions and hashes, into that
release's folder. A package the list does not cover waits, and the doctor
and the briefing name the one command that installs it, after which the
next hourly run installs the release. Setting `"packages": "off"` in
`~/.ea-private/update.json` makes every such release wait.
[docs/updates.md](updates.md) is the design, and says how to turn updates
on for an install made before them.

An install with no channel (no `update` key in `ea-config.json`) updates
from its checkout. From your checkout, on `main`:

```bash
git pull                                       # fetch the new code; the post-merge hook deploys it
sudo bash /opt/ea-system/deploy/apply-host.sh  # run any root step the new code needs
python3 scripts/ea-doctor.py                   # check the result
```

On macOS, run `apply-host.sh` from your checkout. Its services step
runs only when a LaunchDaemon is missing or not loaded. After an update
that changes the LaunchDaemons or the launcher, also run
`sudo bash deploy/macos/install-services.sh` from your checkout. This
command rewrites the LaunchDaemons and the launcher. The audit's
Linux-only scripts print as not available.

`apply-host.sh` is the one root step on Linux and macOS. Run it at install time and after every
update. On an install that has the install's own steps, `apply-host.sh` says in one line that
those steps are done: the service account, the overlay, the Claude login (when you use Claude), the web chat's
address, the hardening, the cron lines. `--plan` lists each step as done. Then `apply-host.sh`
runs the boundary audit. It runs only the root scripts whose checks fail: hardening, mail
mediation, the auth pin, the network policy, ssh, the process view. On a Mac, the auth pin and
the process view have no form and are listed as not available. The script says in plain words
what each script does and why. Then it checks again. `--plan` shows what it would run and
changes nothing.

The pull runs the post-merge hook. Setup turned it on with
`git config core.hooksPath .githooks`. The hook copies the new code to
the service account and to `/opt/ea-system`. It restarts the bot only
when running code changed. It runs the tests and the prompt evals. Set
`EA_POSTCOMMIT_TESTS=0`, or set `"eval_postcommit_enabled": false` in
the owner-private `~/.ea-private/evals.json`, to skip them. The doctor
then checks the result.

**From the pre-release line (v1.2.0 and earlier) on the Outlook web token path**
(`GRAPH_AUTH_METHOD=playwright`, a pasted token, or a cron line that runs
`token_refresh.py`): v0.1.0 moved that path to the owner plugin
[outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth).
Install the plugin and replace the old cron line as its README says ("Moving from
the core's copy"). Otherwise, Outlook access stops when the current token expires.
The doctor fails `auth: outlook web token path` until you do this.

After a change to the config templates or the scheduled jobs, also run
`./scripts/install/setup.sh --profile <name> --install-cron`. This
command adds new templates, keeps the files you have, and installs the
new cron lines. In Docker: run `git pull` to get the new code,
`docker compose build` to build the new image, then
`docker compose up -d` to start the containers on it.

## Uninstall

Stop the services and jobs. Remove the files that the installers
created. Keep or delete your data. Run these commands as your own
account. Use `sudo` where shown.

On Linux:

```bash
crontab -e                                   # delete the "EA System" and "EA Plugin" lines
sudo systemctl disable --now ea-chat-bot ea-mail-mediator   # stop both services for good
sudo rm -rf /etc/systemd/system/ea-chat-bot.service* /etc/systemd/system/ea-mail-mediator.service*   # their units and drop-ins
sudo systemctl daemon-reload                 # make systemd forget the units
sudo tailscale serve --https=8444 --set-path /chat off   # stop publishing the web chat
sudo rm -f /etc/sudoers.d/ea-bot /etc/sudoers.d/ea-chat-bot   # the two sudoers rules
sudo rm -rf /opt/ea-system                   # the owner-owned code copy
rm ~/.ea && sudo mv /home/ea-bot/.ea ~/.ea && sudo chown -R "$(id -un)": ~/.ea   # keep your data
sudo userdel -r ea-bot && sudo groupdel ea   # removes /home/ea-bot (its code copy and Claude Code)
chmod o+x ~                                  # only if your home was open before
```

On macOS:

```bash
crontab -e                                   # delete the "EA System" and "EA Plugin" lines
sudo bash deploy/enable-mail-mediation.sh --rollback   # turn mail mediation off
sudo bash deploy/macos/install-services.sh --remove   # the LaunchDaemons, the launcher, its sudoers file
sudo tailscale serve --https=8444 --set-path /chat off   # stop publishing the web chat
sudo rm -f /etc/sudoers.d/ea-bot             # the sudoers rule for ea-bot
sudo rm -rf /opt/ea-system                   # the owner-owned code copy
rm ~/.ea && sudo mv /Users/ea-bot/.ea ~/.ea && sudo chown -R "$(id -un)": ~/.ea   # keep your data
sudo dscl . -delete /Users/ea-bot && sudo dscl . -delete /Groups/ea && sudo rm -rf /Users/ea-bot   # the user, the group, its home
```

These files stay until you delete them: `~/.ea` (the ledger, the config,
and the tokens in `auth/`), `~/.ea-private` (your secrets, the push and
chat settings, the web chat's history and its nightly snapshots in
`backups/webchat/`, the owner logs), the checkout, your own Claude Code
(`~/.local/bin/claude`) or Codex, and the Python packages with the
`~/.local/share/ea-system` shim. Also revoke the EA's access where you
granted it: the Microsoft app's consent (or ask IT to remove the
registration), the Google OAuth client, the claude.ai connectors, and
the Slack app if you used Slack. To remove a Docker install, run
`docker compose down -v`. The `-v` flag deletes the volumes and every
token in them.

Before you delete `~/.ea-private`, keep a copy of the web chat if you
want its history. Run `scripts/webchat-backup.sh --label final`. This
writes one snapshot to `~/.ea-private/backups/webchat/<date>-final/`. The
snapshot contains the store, its uploads, the relay key, and the pairing
token. Copy that folder somewhere private.

## If something fails

1. Run the doctor and follow the fix next to each FAIL.
2. Look the check up in SETUP.md "Troubleshooting and the doctor's
   checks", which also lists the warnings a new install expects.
3. For a running install that stopped working, see
   [docs/RUNBOOK.md](RUNBOOK.md).
4. Still stuck: open an issue with the **Install or first-week
   feedback** form. It asks for the version, the OS, the mode, the
   step and the doctor's output. Replace real names, addresses and mail
   text with made-up values.
