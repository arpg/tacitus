# EA System Reference

Run `./install.sh` to install. The script clones this repository,
installs the Python packages and Claude Code, and opens Claude Code on
`/setup`. With Codex doing the work, it opens the
[setup page in a browser](#setup-in-the-browser) in its place, and with
Codex alone it installs no Claude Code
([Claude or Codex](#claude-or-codex)). The `/setup` skill (`.claude/skills/setup/SKILL.md`) asks the
questions one at a time and runs every command. It offers the setup page
first. It stops only
for steps that need you. On Linux, a fresh `assistant` install with the
[web chat](#web-chat) comes to seven steps of yours. INSTALL.md
"[Your steps](INSTALL.md#your-steps)" lists them. Read this file when a
step needs background. The appendices below are named, not numbered.
The skill and the doctor's fix texts point into them by name.

```mermaid
flowchart TB
    s1["1. Start the installer: ./install.sh<br/>(yours)"] --> q["Setup's questions, in a browser page or here:<br/>the mode, your name and address, the time zone,<br/>the chat, your accounts from the list"]
    q --> s2["2. Sign in to Outlook, or to Gmail<br/>(yours, in a browser)"]
    s2 --> s3["3. Make the Google OAuth app<br/>(yours, in the Google Cloud console)"]
    s3 --> s4["4. Sign in to Google<br/>(yours, in a browser)"]
    s4 --> s5["5. Make the EA-Managed calendar<br/>(yours, in Google Calendar)"]
    s5 --> s6["6. The one root step: sudo bash deploy/apply-host.sh<br/>(yours, your password)"]
    s6 --> root["As root: the assistant's account, the overlay, its Claude login (when you use Claude),<br/>the web chat on your tailnet, the hardened services, your settings,<br/>the cron lines; then the audit's fixes: mail mediation,<br/>the network limit, the ssh and cron denials"]
    root --> s7["7. Open the chat on your phone and add it to the Home Screen<br/>(yours)"]
    s7 --> doc["The doctor: python3 scripts/ea-doctor.py, no FAIL"]
```

*Figure 1. The install, from `./install.sh` to the doctor, on Linux and
on a Mac. The steps marked "yours" need your hands: a browser sign-in,
the Google console, your password or your phone; setup runs everything
else and shows the exact line for each of yours. Steps 3 to 5 are only
for an install that uses Google calendars. With Codex, the two Codex
sign-ins are steps too ([Claude or Codex](#claude-or-codex)). The one root step runs the
same command on both systems; on a Mac it takes the Mac's order (the
services as LaunchDaemons, the mediator's sandbox, the network limit as
pf rules) and lists the auth pin and the process view as not available.
`python3 scripts/install/owner_steps.py list --mode <mode> --platform
<linux|macos>` prints the steps for your machine.*

- [Prerequisites](#prerequisites)
- [Choose a mode](#choose-a-mode)
- [Setup in the browser](#setup-in-the-browser)
- [Microsoft Graph app registration](#microsoft-graph-app-registration)
- [Your accounts](#your-accounts)
- [Gmail, with no Microsoft account](#gmail-with-no-microsoft-account)
- [Google OAuth app](#google-oauth-app)
- [Web chat](#web-chat)
- [Slack](#slack)
- [The service account](#the-service-account)
- [Claude or Codex](#claude-or-codex)
- [Services](#services)
- [Updates](#updates)
- [Cron schedule](#cron-schedule)
- [Hardening](#hardening)
- [Config files](#config-files)
- [Email signature](#email-signature)
- [Optional features](#optional-features)
- [Advanced: your own model](#advanced-your-own-model)
- [Docker](#docker)
- [macOS notes](#macos-notes)
- [Troubleshooting and the doctor's checks](#troubleshooting-and-the-doctors-checks)

## Prerequisites

- **Claude or Codex**, or both: a Claude Pro or Max plan (setup installs Claude Code), or
  a ChatGPT plan with the Codex CLI installed. The agents use your quota. `ea-bot` (the
  service account) has its own copy of the program and its own sign-in
  ([Claude or Codex](#claude-or-codex)).
- **Python 3.10+** (`python3 --version`). Use 3.12+ on Ubuntu 24.04 and later, where the
  system Python is PEP 668 managed (see
  [Python packages in three places](#python-packages-in-three-places)).
- **A Microsoft 365 / Outlook account** and an app registration for the EA in that tenant
  ([Microsoft Graph app registration](#microsoft-graph-app-registration)).
- **An always-on machine**: Linux (a server, a NUC) or macOS. WSL2 is untested. The cron
  jobs and, in the `assistant` and `collaborator` modes, the chat bot run there.
- **For `assistant` and `collaborator`**: Tailscale on this machine and on your phone for
  the [web chat](#web-chat) (recommended); or a Slack workspace where you can install an
  app.
- **Optional**: one or more Google accounts for calendar merging and the EA-Managed rules
  calendar; a Gmail account the EA may draft from.
- **pip packages**: run `pip install -r requirements.txt`. For a Slack chat, also run
  `-r requirements-slack.txt` ([Slack](#slack)). Playwright
  (`pip install playwright && playwright install chromium`) is needed only by form-filling
  plugins. On Ubuntu or Debian, Chromium also wants
  `libnspr4 libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2`.

## Choose a mode

There are three modes. You set one as `"profile"` in
`~/.ea/config/ea-config.json`. The `/setup` command asks for it first.
Every component reads the mode. `scripts/install/setup.sh` installs the
cron lines and services for the selected mode. `run-agent.sh` delivers
reports where the mode says. The launchers add the drafting deny list
when drafting is off. The bot opens rooms only where the mode has them.
`ea-doctor.py` checks only what the mode needs.
`python3 preprocessor/ea_config.py features --profile <name>` prints what
a mode turns on.

| mode | what you get |
|---|---|
| `reviewer` | No chat. Outlook triage, the ledger, drafts in your voice left in your mailbox, meeting times proposed as text in the report (no holds and no events: the bot that places a staged hold is part of the chat platform), reports as files in `~/.ea/state/reports/<agent>-latest.md` on the schedule you pick, sent by phone push when one is configured. You work with the EA in the Claude Code shell (`scripts/ea-bot-shell.sh`), which needs Claude, and you send every draft from Outlook yourself. With Codex alone it reads, drafts and reports, and you cannot ask it anything. |
| `assistant` (default) | One chat (the web chat the bot serves, recommended and self-hosted; or Slack): the EA channel, the direct message with the Send and Create buttons, scheduling and digests in the same app, the resident session, plugins. No project rooms: a request for one gets an answer that rooms come with `collaborator`. |
| `collaborator` | `assistant` plus project rooms (`#ea-<project>`, one specialist session each), session rooms (`#tmp-<id8>`), the room picker, and a room opened by itself for each project the EA registers. |

The flags behind each mode are in `PROFILE_FEATURES` in
`preprocessor/ea_config.py`. The `chat` flag means any chat front end:

| mode | chat | buttons | drafting | resident | rooms | plugins |
|---|---|---|---|---|---|---|
| `reviewer` | no | no | yes | no | no | no |
| `assistant` | yes | yes | yes | yes | no | yes |
| `collaborator` | yes | yes | yes | yes | yes | yes |

Without a chat platform, there are no confirmation cards. The send
verbs need a card's token. So a `reviewer` install cannot send mail or
create a real calendar event by construction.

**Drafting.** Set `"drafting": false` in `ea-config.json` to turn
drafting off in any mode. Every launcher (`run-agent.sh`,
`run-plugin.sh`, the ea-bot shell, the resident pane and the chat bot)
adds `scripts/disallowed-tools.no-drafting.txt` to its deny list. The
chat bot reads the setting when it starts. With drafting off, the EA
reads, tracks and reports and writes nothing to the mailbox. Only a
literal `false` turns it off.

**Your copy of the switches.** `ea-config.json` belongs to the assistant's
user, which can write it. The switches there that open a gate (drafting,
guestless events, the closure hill climb, the admissions filter) have a
second copy that is yours alone, `~/.ea-private/policy.json`. The parts of
Tacitus that run as you take a switch as on only when both copies say on.
Turning a switch off in `ea-config.json` works as before. Turning one on
needs your copy too: `python3
/opt/ea-system/preprocessor/policy_switches.py set
<switch> on` (as yourself; it turns both copies on). Your copy is made
from `ea-config.json` by the first scheduled run, and setup records an
answer that turns a switch on in it. `policy_switches.py show` lists
both copies and what applies.

**When reports come.** Set `"reports": {"schedule": ...}` to set the cron
lines of the report agents (the morning briefing, the afternoon catch-up
and the weekly audit). Valid values are `weekdays` (the default),
`daily`, or `none`. The value `none` leaves them to a run by hand. Setup
asks for this value for a reviewer.
`./scripts/install/setup.sh --reports <value> --install-cron` records it
and writes the lines. To run a report at any time:
`./run-agent.sh morning-briefing --now`. The doctor's `reports` row says
which schedule the install has.

**Changing modes.** Between `assistant` and `collaborator` only the rooms
change. The bot reads the mode on each room request. Run
`python3 preprocessor/ea_config.py set-profile collaborator` (or
`set-profile assistant`) to switch. Rooms opened earlier stay where they
are. To add or drop the chat, run
`./scripts/install/setup.sh --profile <mode> --install-cron`. For a chat,
then do the chat platform and the services ([Hardening](#hardening)
again, to write the bot's unit). The web chat needs no chat server.

**Older names.** An install set up before the three modes stores
`email` (now `reviewer`), `review-only` (now `reviewer` with
`"drafting": false`) or `assistant` with no `"profile_version": 2`. That
older `assistant` had project rooms, so it reads as `collaborator`. Each
old name keeps working as its mode; nothing changes until you rename it.
`ea-doctor.py` shows a `profile name` warning with the rename, and
`python3 preprocessor/ea_config.py normalize-profile` asks for a yes,
then writes the mode and `"profile_version": 2` (with `"drafting":
false` for `review-only`). `scripts/install/setup.sh` and `ea-doctor.py`
take the old names on `--profile` too, with a note; on an install that
still stores the older `assistant`, `--profile assistant` keeps
`collaborator` until the rename.

**The notice.** Before the installer runs, `/setup` shows the "Your
responsibility" paragraph of the README and asks whether you accept it.
On a yes, it runs `scripts/install/setup.sh` with `--acknowledged`. This
records the date as `"acknowledged": {"responsibility": "YYYY-MM-DD"}`
in `ea-config.json`, once. `ea-doctor.py` warns while that value is
missing. An install made by hand records it the same way:
`./scripts/install/setup.sh --profile <name> --acknowledged`.

The defaults in the code: an `ea-config.json` with no `"profile"` (and
`scripts/install/setup.sh` with no `--profile`) means `assistant`, and
an absent `chat` block means Slack, so an older Slack install with no
block keeps Slack. The template's `chat` block names the web chat
(`"frontend": "web"`), so a new install that copies it runs the web chat
until it chooses Slack. Setup copies a template only where no file is
there yet. The `chat` phase of `scripts/install/user_init.py` (and
`--chat web` or `slack`) offers the platform the install already chose,
or the web chat if none was chosen. A Slack choice writes
`"frontend": "slack"` over the template's block. The `/setup` skill
always records the mode and the chat platform you choose, so the chat
default does not apply to an install it makes.

### Phone push

This step is optional and applies only to `reviewer`. Without a chat channel, a report
is saved as a file in `~/.ea/state/reports/`. To view reports on your phone, install
the ntfy app. Choose a long random topic name. Then write the owner-private file
`~/.ea-private/push.json` with mode 600. The script
`scripts/install/user_init.py --phase push` also writes this file:

```json
{"ntfy_url": "https://ntfy.sh", "topic": "<a long random name>"}
```

Each report then sends a push notification containing only the report
name. Add `"include_text": true` to send the report text as well. If you
do this, the text is stored on the ntfy server. Add `"click": "<URL>"` to
open a specific page from the push notification. Add `NTFY_TOKEN=` in
`~/.ea-private/secrets.env` to use a protected topic. Run
`python3 preprocessor/push_notify.py test` to send a test push. The file
is owner-private by design. The file `ea-config.json` is the EA's own
space. The EA must not choose where report text goes.

## Setup in the browser

The install questions are also available as a web page that you open
on a phone or a laptop. This is the first option that `/setup`
offers:

```bash
python3 scripts/install/setup_web.py                    # this machine only
python3 scripts/install/setup_web.py --bind "$(tailscale ip -4)"   # your tailnet
```

Open the address it prints, including its `#t=` token (a new token each run).
From a laptop over SSH, `ssh -L 8480:127.0.0.1:8480 <host>` and the default
bind also work. The page asks for the mode and the notice, then walks through
every phase of `scripts/install/user_init.py` that writes config, one phase per
screen. It applies the same checks and writes the same files as
`user_init.py --answers`. The question definitions are in one list,
`scripts/install/setup_questions.py`. Every screen, question, and remaining
step explains why it is asked and how the answer helps. These explanations are
in `WHY` and `PHASE_WHY` in that list, and in the `why` of each step in
`setup_web.next_steps`. The terminal and `/setup` give the same reasons. The
page signs in to nothing and runs no root step. Its last screen runs the doctor
and lists, word for word, the commands that are left (`setup.sh`, the sign-ins,
the service account, the overlay, the hardening, the cron lines). Run it before
`scripts/install/setup-ea-user.sh`, as you would the `user_init.py` phases.
After that script, `~/.ea` belongs to ea-bot. It binds only a loopback or a
Tailscale address. It stops on Done or after an hour without a request. It puts
the client secret and the chat tokens in `~/.ea-private/secrets.env`.
[docs/setup-web.md](setup-web.md) is the design.

## Microsoft Graph app registration

The Graph API provides the EA with access to Outlook mail and calendar. Both
authentication paths require an app registration in your Microsoft 365
tenant. Most people cannot create an app registration themselves.
`docs/it-request.md` is the packet to send to your IT group. It requests the
application (client) id, the tenant id, a client secret, the delegated
permissions the EA calls, and admin consent. It also states that the EA
works with public client flows disabled, as most university tenants
configure them. `docs/AUTHENTICATION.md` covers token lifetimes and failure
modes. Without any registration, an owner-side plugin can supply tokens from
another source (`docs/plugins.md`). The published plugin is
[outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth).
It saves the token that Outlook on the web holds for your own signed-in
session (Option C below). Once the project publishes its own app, an install
signs in with no registration at all (Option D below).

### Option A: confidential client

This option uses the auth-code flow with a client secret. An
IT-provisioned registration supports this flow when "Allow public
client flows" is off. The registration must have a **Web** platform
redirect URI that matches `GRAPH_REDIRECT_URI` below. Put non-secret
settings in `~/.ea/.env`. Put the secret in `~/.ea-private/secrets.env`
(mode 600):

```bash
# ~/.ea/.env
GRAPH_AUTH_METHOD=confidential
GRAPH_CLIENT_ID=<application-client-id>
GRAPH_AUTHORITY=https://login.microsoftonline.com/<tenant-id>
GRAPH_REDIRECT_URI=http://localhost:8400/callback

# ~/.ea-private/secrets.env
GRAPH_CLIENT_SECRET=<client-secret-value>
```

`python3 scripts/install/user_init.py --phase auth` prompts for these values, writes
both files, and runs the sign-in. To set this up by hand, run
`python3 preprocessor/graph_client.py`. This opens a browser and catches the redirect
locally. Then align the requested scopes to what the app grants:

```bash
python3 preprocessor/graph_client.py --align --write   # sign in, then write the scopes the app grants to ~/.ea/.env
```

The cached refresh token renews the access token automatically. No cron
job and no manual refresh are needed.

### Option B: MSAL public client

When the tenant allows public client flows. Two keys in `~/.ea/.env`:
`GRAPH_CLIENT_ID` and `GRAPH_AUTH_METHOD=device_code` (or `interactive`
for a browser sign-in, which needs a public-client redirect URI on the
registration). `python3 scripts/install/user_init.py --phase auth` writes them and signs
in; by hand, write the two lines and run
`python3 preprocessor/graph_client.py`. A tenant that blocks third-party
apps answers AADSTS1001010 or AADSTS65002; then Option A is the path.

### Option C: no registration (outlook-web-auth)

Use this option when IT will not register an app. The owner plugin
[outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth)
opens Outlook on the web in a headless browser every 30 minutes. It uses
your own signed-in session. It saves the token that Outlook holds. This
lets the EA read your mail and calendar without an app registration. It
does not bypass sign-in or multi-factor authentication. It gives the EA
access that your IT group did not register an app for. Use it only where
your organization's rules allow it. Keep the IT request open as the lasting
path.

Do these steps after the root step (`sudo bash deploy/apply-host.sh`), in a
login made after it. Before the root step the EA uses no plugin's sign-in,
so step 3 can work and the EA still reports no sign-in. As the owner, from
the checkout:

1. Install Playwright and Chromium in the Python that runs `ea-plugin.py`. When
   `python3 -c "import playwright"` fails, follow step 3 of "Python packages in three places" (your
   user site and `playwright install chromium`; on Linux also the Chromium libraries under
   "Prerequisites").
2. Run
   `python3 scripts/ea-plugin.py install git:https://github.com/arpg/tacitus-plugin-outlook-web-auth.git@v1.0.0`.
   This prints the capabilities and stops, because an owner plugin always asks for consent. Read the
   capabilities, then run the command again with `--accept-capabilities`.
3. The first sign-in opens a visible browser on this machine. Run
   `EA_CORE_DIR="$PWD" python3 ~/.ea-private/plugins/outlook-web-auth/outlook_web.py login`, then
   `... outlook_web.py check` must report a token.
4. Add the harvest to your crontab, beside the lines already there:
   ```bash
   crontab -l 2>/dev/null | grep -qF 'run-owner outlook-web-auth harvest' || \
     { crontab -l 2>/dev/null; python3 scripts/ea-plugin.py cron-lines | grep -F 'run-owner outlook-web-auth harvest'; } | crontab -
   ```
5. Run `sudo bash deploy/enable-mail-mediation.sh` again. The root step had no token to test, so it only
   armed mail mediation. This run makes the new token yours alone, tests that the EA cannot read it, and
   ends with "can no longer send mail or read the raw tokens".

The sign-in cookies last about 90 days. The harvest alerts in the EA
channel a week before they expire. Run `outlook_web.py login` to
renew them. The plugin's README has the token lifetimes and the
recovery steps.

### Option D: no registration (the published app)

The Tacitus project registers one multitenant Entra app. The app is a
public client with no secret. Every install can sign in through it. See
[published-oauth-apps.md](published-oauth-apps.md) for the design. This
option works once `PUBLISHED_GRAPH_CLIENT_ID` in
`preprocessor/published_apps.py` holds the app's id. Until the project
registers the app, the id is empty. When the id is empty, this option does
not appear.

1. Your institution's IT consents to the app once, for everyone. Send them
   [it-request.md](it-request.md), section "No registration: consent to the Tacitus
   app". Include the link that
   `python3 preprocessor/published_apps.py admin-consent-url` prints.
2. Run `python3 scripts/install/user_init.py --phase auth` and choose option 0
   (`published`, the default). This clears `GRAPH_CLIENT_ID`, `GRAPH_AUTH_METHOD`,
   `GRAPH_AUTHORITY` and `GRAPH_SCOPES` in `~/.ea/.env`. It writes the minimum
   `GRAPH_SCOPES` your mode needs into `~/.ea-private/secrets.env`. The published
   sign-in reads `GRAPH_SCOPES` only from `~/.ea-private/secrets.env`, along with
   `GRAPH_REDIRECT_URI` and `GRAPH_AUTH_METHOD`. Then it signs in. To do this by
   hand: leave `GRAPH_CLIENT_ID` unset and run
   `python3 preprocessor/graph_client.py`.
3. The sign-in opens a browser on this machine and catches the redirect on
   `localhost:8400`. If no browser is available here (SSH, no display), the sign-in
   prints a code to enter in any browser. If IT blocks that device-code flow, set
   `GRAPH_AUTH_METHOD=interactive` in `~/.ea-private/secrets.env`. Connect with
   `ssh -L 8400:localhost:8400 <host>`. Open the printed link on your laptop.

`GRAPH_CLIENT_ID` in `~/.ea/.env` always takes priority over the
published app. Options A and B work as before. An "AADSTS65001" or
"AADSTS90094" error means the tenant has not consented yet. Complete
step 1. Run `ea-doctor.py` to see the path in use
(`auth: graph sign-in path`).

### Test the Graph sign-in

```bash
python3 preprocessor/graph_actions.py calendar-view --days 1            # reads today's calendar
python3 preprocessor/graph_actions.py list-mail --folder inbox --top 1  # reads the newest message in the inbox
```

The token cache is stored at `~/.ea/auth/msal_token_cache.json`. If
the file is corrupted, the client recovers it on load by keeping its
first JSON object.

## Your accounts

The mail step opens on a list of accounts that this computer already
knows. The person selects their account from the list instead of
entering a mail location or typing an address.
`scripts/install/setup_accounts.py` builds the list. The terminal, the
setup page and `/setup` all read this list. Run the script alone to see
the list. The script only reads and changes nothing:

- what an earlier setup recorded: the work address and the Gmail accounts
  in `user-profile.json`;
- the sign-ins: the Microsoft account in `auth/msal_token_cache.json`, and
  each address with a Gmail or Google Calendar token;
- on Linux, GNOME Online Accounts (Settings > Online Accounts) and
  Thunderbird's identities; on a Mac, the accounts in Mail and the
  calendar accounts in Calendar.

On a Mac, macOS asks for permission before a program reads Mail or
Calendar. Setup reads them only where the permission is already given. The
option "Look in this Mac's Mail and Calendar" on the page (type `mac` at
the terminal's question, or run `setup_accounts.py --ask-mac` alone) lets
macOS ask for permission. The prompt appears on the Mac's screen and names
the app that setup runs in. That app then keeps the permission. Setup says
which app and why before macOS asks. Setup finds the app name from
`TERM_PROGRAM`. If setup does not recognize the app, it says "the app you
run setup in, usually Terminal". After macOS was asked, the list and the
page's last steps say where to remove the permission: System Settings,
Privacy & Security, Automation (Mail, under that app) and Calendars (that
app). Setup never opens Mail. Open Mail first so that setup can read its
accounts.

An Exchange or Microsoft 365 account is Outlook. A Google account is Gmail. A work
address at the organization's own domain is classified by the domain's MX records.
`*.mail.protection.outlook.com` means Microsoft 365. `aspmx.l.google.com` or
`*.google.com` means Google Workspace. Setup sends one DNS query for that MX
record to the resolver in `/etc/resolv.conf`. The query carries only the domain
name, with a two-second limit. When every record names one service, the address is
offered once, in that kind. Its row says where that came from and how to add the
other kind. A mail filter in front of the domain, a mixed answer, an error, no
network or no resolver leave the address offered both ways. `EA_SETUP_MX=off`
skips the query. An account only the Mac's own Mail and Calendar read (iCloud,
another mail server) is listed as "This Mac's Mail and Calendar". An Exchange or
Google account that Mail has is listed as Outlook or Gmail, and a second time as
"Read it through this Mac's Mail". Neither of these two can be picked yet: reading
mail through this Mac's Mail is being tested
([macos-native-accounts.md](macos-native-accounts.md)). Not listed? Add it as
`kind:address`. A service that is neither: ask in Discussions.

What the picks write:

- **Outlook alone:** the Graph settings, as before the list.
- **Gmail alone:** the Gmail choice below.
- **Outlook and Gmail:** with two or more picked, setup asks whose mail
  is read (`mail-account`). Both copies of the choice
  (`preprocessor/accounts.py`) name it. The other Google accounts'
  calendars count toward free time, and their addresses count as yours
  (`gmail_accounts`). With Gmail's mail and an Outlook account, the
  calendar view and colleagues' free/busy are Outlook's.

## Gmail, with no Microsoft account

A person with no Microsoft account picks only a Gmail account in the
accounts list. An answers file may still say `"mail-source": "gmail"` and
`gmail-account`. Setup then asks no Microsoft question. It writes the
choice twice. The first copy is `mail` and `calendar` in
`~/.ea/config/ea-config.json`, which is the assistant's own copy. The
second copy is `~/.ea-private/accounts.json`, which intake, the ledger
sync and the bot read. The assistant cannot change the second copy. Mail
comes from the Gmail account (`mail.backend` `gmail`). The calendar view
comes from the same account's Google calendar (`calendar.backend`
`google`). No one else's free/busy is read (`availability.provider`
`none`). The people you invite pick from the times offered.

The sign-ins come after the Google OAuth app setup below (turn on the
Gmail API as well as the Calendar API). From the chat, with no terminal,
say `connect Gmail you@gmail.com` and
`connect Google Calendar you@gmail.com`: the bot posts a link for each,
and you paste back the address the browser lands on
([Signing in from the chat](#signing-in-from-the-chat)). In a terminal,
setup prints them with your address, and with `--labels` when you allowed
label changes (below):

```bash
python3 preprocessor/gmail_client.py --setup --email you@gmail.com --labels
python3 preprocessor/google_calendar_client.py --setup
```

A Gmail sign-in from the chat asks for no label changes unless you say so.
`connect Gmail you@gmail.com with labels` asks for them on the same Google
screen. The tagger, the admissions filter and the list digests need label
changes. A person with no terminal has no other way to allow them. The
chat command asks only where the Google client may ask for them and the
account has no Gmail sign-in yet. An account signed in without them is
never widened from the chat. Use the terminal command below instead. A
sign-in again from the chat asks for them only when the account's sign-in
allows them already.

`python3 preprocessor/accounts.py show` prints both copies and what an owner
process reads. `accounts.py set --mail gmail --mail-account <address>`
writes the owner's copy by hand. The doctor checks both sign-ins and names
any difference between the two copies.

When the owner's copy is there and cannot be read (damaged, or open for
others to write), Tacitus reads no mail and no main calendar. It never reads
Outlook in place of the account you chose. The status light, Home and the
solver say so in one plain sentence. Run setup again to write the file new, or
run `accounts.py set` with both `--mail` and `--calendar`. With no such file,
owner processes read Outlook.

What Gmail cannot give (To Do lists,
Teams chats, a message's change time) is in the docstring of
`preprocessor/gmail_backend.py`.

The mail tagger, the list digests, the admissions filter, the
writing-style refresh and the sent index all read the same Gmail
account. Three of them change labels. The tagger's categories become
Gmail labels of the same names. An applicant's mail moves to the label
`admissions-inquiries`. A posted digest leaves the inbox. Changing
labels needs one more Google permission, `gmail.modify`.

**Sort new mail as it comes in.** Setup asks this once, after the accounts.
Yes is the default. The tagger then puts labels on each new message
(categories in Outlook), such as `needs-reply`. It moves and deletes nothing.
It uses your Claude or Codex plan, or your own model if you have one. Mail
that you keep from Claude and Codex never goes to them. The answer is
`mail_tagger.enabled` in `ea-config.json`, and the schedule has the tagger's
line while it is true.

Setup does not ask where sorting cannot work, and in a terminal one line says
why:

- The mailbox takes no labels: Gmail without label changes, or Apple Mail.
- A reviewer install writes no drafts.
- On a Mac, Claude is the one that would sort. Claude Code keeps your sign-in
  in the keychain, which a scheduled job cannot open. Codex can sort, or a
  model of your own. With Codex set up: `python3 preprocessor/model_routing.py
  set-hosted codex --task tagging`.

Where sorting is on, setup always asks, so that you can turn it off. An update
never asks and never turns it on. On an install that has made a briefing or a
ledger without it, the default is no. To change it later:

```bash
python3 scripts/install/user_init.py --phase sorting
./scripts/install/setup.sh --install-cron
```

**Label changes at the first sign-in.** A new Gmail install answers one
more question, `gmail-labels` ("Let the assistant change your Gmail
labels?", yes by default). A yes puts `--labels` on the Gmail sign-in.
Google then asks for label changes on the same screen as the rest. A no
leaves it off. You can also untick it on Google's screen. The sign-in
then saves the other permissions and prints the command for later.

`gmail.modify` allows adding and removing labels on your messages. This
covers the tagger's labels, the admissions label, the read flag, and
taking a message out of the inbox. It also allows making labels.
Google's scope would also allow moving a message to Trash. No Tacitus
command does that, and none deletes mail. Nothing else changes. The
token stays in the owner-private auth directory. The assistant's own
user cannot read that directory. Every send still waits for your click
on Send (docs/security-model.md, "Gmail label changes").

Setup asks this question only when the Google client may ask for the
scope. Through your own Google Cloud client (this section's path today)
it always asks. Through the Tacitus desktop client it waits until Google
approves `gmail.modify` for that client (`GMAIL_LABELS_AT_NEW_SIGN_IN` in
`preprocessor/published_apps.py`). Run
`python3 preprocessor/published_apps.py gmail-labels` to see which case
applies. An install that has already signed in to Gmail is never asked
again. A sign-in again keeps what its token has. To allow label changes
later:

```bash
python3 preprocessor/gmail_client.py setup --email you@gmail.com --labels
```

Without it, the three tools read your mail and change nothing. The
doctor shows one informational line, `auth: gmail label changes`, with
the command.

## Google OAuth app

Each install needs its own Google Cloud project. The EA uses this project to read
your Google calendars. It also reads Google Docs and Drive files once a Drive
account signs in ([Google Drive](#google-drive)). When a Gmail account is
configured, the EA drafts there. Once the project publishes its desktop client
(`PUBLISHED_GOOGLE_CLIENT_ID` in `preprocessor/published_apps.py`,
[published-oauth-apps.md](published-oauth-apps.md)), skip steps 1 to 4. When
`~/.ea/auth/google_client_secret.json` does not exist, the sign-in in step 5 uses
the published client. A client secret file of your own always takes priority.

1. At [console.cloud.google.com](https://console.cloud.google.com/)
   create a project (for example "EA Assistant").
2. **Enable the Google Calendar API** (APIs & Services > Library). If the
   EA will draft in Gmail, enable the Gmail API the same way. For Google
   Docs links, enable the Google Drive API
   ([Google Drive](#google-drive)).
3. **OAuth consent screen**: choose External, set the app name to "EA
   Assistant", and add your email as a test user. Then **publish the
   app** (OAuth consent screen > Publish app) so its status is "In
   production". In "Testing" status, Google ends every refresh token
   after 7 days. The EA then loses calendar and Gmail access each week.
   You are the only user, so Google's app review does not apply. At
   sign-in, Google shows an "unverified app" screen. Continue through
   "Advanced". A Google Workspace account can choose "Internal" instead,
   which needs no publishing.
4. **Credentials > Create Credentials > OAuth client ID**, application
   type **Desktop app**. Download the JSON and save it as
   `~/.ea/auth/google_client_secret.json`, mode 600.
5. Put the accounts to read in `calendars` of
   `~/.ea/config/scheduling-preferences.json` (the setup command reads
   that file, so the config templates must exist first), then sign in
   once per account and test. From the chat: say
   `connect Google Calendar <account>` for each account and follow the
   link ([Signing in from the chat](#signing-in-from-the-chat)). In a
   terminal:

   ```bash
   python3 preprocessor/google_calendar_client.py --setup   # one browser sign-in per account in `calendars`
   python3 preprocessor/google_calendar_client.py --test    # reads each account's calendars with its token
   ```

   Each account's token is saved to
   `~/.ea/auth/google_token_<account>.json`, regardless of which sign-in
   method you used.

### Signing in from the chat

Chat sign-in is the default method. The terminal sign-in methods
described above remain available for installations that have no
chat. To sign in through the chat, send one of these messages:

| Say | Signs in | Asks Google for | The token |
|---|---|---|---|
| `connect Google Calendar <account>` | the account's Google calendars | `calendar` (`google_calendar_client.SCOPES`) | `~/.ea/auth/google_token_<account>.json` |
| `connect Gmail <account>` | the account's Gmail | `gmail.send`, `gmail.readonly`, `gmail.compose` (`gmail_client.SCOPES`); `gmail.modify` too only when the account's sign-in allows label changes already, or when you say `connect Gmail <account> with labels` for an account with no Gmail sign-in yet | `~/.ea/auth/google_token_<account>_gmail.json` |
| `connect Google Drive <account>` | the account's Drive, read only | `drive.readonly` | `~/.ea/auth/google_token_<account>_drive.json` |

Explanation of each step:

1. **The bot posts a link.** The EA posts the same link when a read
   detects that the sign-in has expired (`pending-google-signin.json`).
   The person may not have access to a terminal, and the EA cannot sign
   anyone in on their own.
2. **Open the link on any device and sign in.** Allow the access request
   and leave each permission box ticked. Google grants only the
   permissions you tick, and the client needs each of its own scopes.
3. **Paste the address the browser lands on** (a page that does not load)
   back into the chat. That address contains the one-time code. The bot,
   which is an owner process, trades the code for the token using the
   PKCE verifier it kept owner-private (`preprocessor/google_signin.py`).
   The code never reaches a model and works only once.

The token is saved to the same file that the terminal sign-in writes to,
with owner-only permissions. The mail mediator uses the token on the EA's
behalf. The ea-bot never reads the token. When a Google calendar's
sign-in has expired, the status light shows "A calendar cannot be read"
and offers a Connect option.

### Google Drive

**Why:** your mail links to Google Docs, Sheets and Slides that only your
account can open: meeting notes, a draft to review, a shared budget.
`fetch_url.py` has no Google sign-in, so Google answers those links with
HTTP 401. The EA has to ask you to paste the text. The claude.ai Drive
connector does not help when ea-bot logs in with a setup token, because a
setup token loads no connector
([Claude Code connectors](#claude-code-connectors)).
`preprocessor/drive_client.py` reads the files through your own Google
client with one scope, `drive.readonly`. It lists and reads what the
account can open. It cannot change, share or delete a file.

1. **Turn on the Google Drive API** in the same Google Cloud project
   (APIs & Services > Library > Google Drive API > Enable). Why: without
   it, every read answers "the Google Drive API is not enabled".
2. **List the accounts** as `drive_accounts` in
   `~/.ea/config/user-profile.json`: the `drive` phase of
   `scripts/install/user_init.py`, the setup page's Google Drive screen
   and `/setup` section 4 write it. Why: setup signs each listed account
   in, and the doctor's `auth: google drive` row checks each one.
3. **Sign each account in.** Why: the token is what lets the EA open a
   private file. From the chat, with no terminal
   ([Signing in from the chat](#signing-in-from-the-chat)): say
   `connect Google Drive you@gmail.com`. The bot posts a link (the EA
   posts the same one when a read finds no account, through
   `pending-google-signin.json`). Open it on any device, sign in, allow
   the read-only access, and paste the address the browser lands on (a
   page that does not load) back into the chat. The bot, an owner
   process, trades the code in it for the token
   (`preprocessor/google_signin.py`). The code reaches no model and works
   only once. With no chat, in a terminal:

   ```bash
   python3 preprocessor/drive_client.py setup --email you@example.edu   # one browser sign-in; paste the address it lands on
   python3 preprocessor/drive_client.py test                            # each account's name, as Drive reports it
   ```

   The token lands in `~/.ea/auth/google_token_<account>_drive.json`. It
   has owner-only permissions, like the other tokens. The mail mediator
   uses it on the EA's behalf. ea-bot never reads it.

A Google Workspace account (a university's Google, for example) can
answer "Access blocked" or `admin_policy_enforced` at the sign-in. The
Workspace administrator limits which apps may read Drive. Ask them to
trust your OAuth client for Drive. In the Google Admin console, go to
Security, API controls, Manage third-party app access. Add the app by
the client id in your client JSON and mark it trusted. Until then, the
EA asks you for a document's text. A personal Gmail account has no such
policy.

The EA's side of this is `docs/ea/web-reading.md`, "Google Docs,
Sheets, Sheets and Drive files": `read` for the text, `search` to find
a file, `download` to save one for `doc_text.py`.

### The EA-Managed calendar

The scheduler has no config-based working hours. Every day and time rule
is a tokened event on a dedicated Google calendar that you can see and
drag. A tokened event is a calendar event whose title starts with a
short code, such as `wh`, that the scheduler recognizes. Without this
calendar and at least one `wh` event, `propose-meeting` returns an error
rather than guessing hours. The calendar is required on `assistant` and
`collaborator` (the Create button writes there) and optional on
`reviewer`, where the doctor warns instead.

1. In Google Calendar (any authenticated account), create a secondary calendar
   named **EA-Managed**.
2. Copy its id (Settings > "Integrate calendar" > Calendar ID; it ends in
   `@group.calendar.google.com`) into `~/.ea/config/scheduling-preferences.json`:

   ```json
   "ea_managed_calendar": {
     "email": "you@gmail.com",
     "calendar_id": "<calendar-id>@group.calendar.google.com"
   }
   ```

3. Hand the id to the owner side once, as yourself:
   `python3 preprocessor/owner_trust.py seed --calendar`. This writes
   `~/.ea-private/calendars.json`, which holds the calendar id and the account that holds it. Run
   the command again to add the account to an older file. The mediator lets the EA write that
   calendar, and only that one, without a button. The mediator trusts only this owner-private file.
   The config file above is ea-bot's own, so an owner process never takes the id from it. Until the
   file exists, holds and the reconciler's writes are refused, and the doctor says so
   (`EA-Managed calendar (owner copy)`). The same holds for an older file that names no account
   (`EA-Managed calendar (owner account)`): add it with
   `python3 preprocessor/owner_trust.py seed --calendar --calendar-account <the Google account>`.
4. Seed the standing rules as recurring events on that calendar. The leading word of the title is
   the token. The rest of the title is a label the solver echoes back:
   - `wh Working Hours`: recurring weekly, for example Mon-Fri 9:00-17:00. Required; slots are
     proposed only inside `wh` windows.
   - `nm Lunch` (12:00-13:00 daily) or `nm No-meeting Friday` (all-day recurring): hard blocks.
     Optional.
   - `p2 Prefer mornings` (15:00-17:00): a mild penalty. `p1` is a strong penalty, `p0` a hard
     block, `wr` informational. Optional.
5. Colors (optional): green `wh`, red `nm` and `p0`, amber `p1` and `p2`, graphite `wr`. After edits
   in the UI, normalize with
   `python3 preprocessor/google_calendar_client.py recolor-tokens --email you@gmail.com --calendar-id <calendar_id>`.

Two markers complete the vocabulary. An event on any calendar whose title
contains `[note]` is informational: it records when something happens
without blocking scheduling. The calendar protection reconciler (a cron
job) maintains `p0 [auto] <title>` mirrors of standing attendee-less
commitments it finds on the real calendars (a lecture series, a focus
block) so the solver can never offer those slots away. Do not create
`[auto]` events by hand. Deleting one is a permanent release, the
intended way to opt a commitment out. To change any rule later, edit the
calendar, never a config file (`docs/SCHEDULING.md`,
`skills/scheduling-rules.md`).

## Web chat

This is the chat the bot serves itself. It is the recommended platform for `assistant`
and `collaborator`. It consists of a phone-first web app and a JSON API on a loopback
port. It requires no chat server and no Docker. You reach it over your tailnet. On a
phone, you add it to the Home Screen, where it runs as an app (a PWA). A phone off the
tailnet can pair through a relay that sees only ciphertext
([docs/webchat-relay.md](webchat-relay.md)). The contract and the API are in
[docs/webchat.md](webchat.md). The security rules are in docs/security-model.md "Web chat".
The table in [INSTALL.md](INSTALL.md#choosing-a-chat-platform) compares it with Slack.

You need Tailscale on this machine and on your phone. If HTTPS is off
for your tailnet, the first `tailscale serve` says how to turn it on.
In Docker the steps differ. A TLS proxy you run takes the place of
`tailscale serve`. Tailscale is optional in Docker. The pairing token
is the sign-in ([docs/docker.md](docker.md#web-chat), Web chat).

1. **The settings.** `/setup` asks for this machine's tailnet name and
   your Tailscale login. It writes the chat block into `ea-config.json`.
   `scripts/install/user_init.py --chat web --web-host <name> --web-login <login>`
   does the same. [Hardening](#hardening) copies it into
   `~/.ea-private/chat.json` (mode 600, in the 0700 directory) once you
   type back the frontend, `public_url`, `port`, `tailscale_login` and,
   when the block sets them, `pair_token_file`, `store_path` and
   `unix_socket` (`owner_trust.py seed --chat`; the
   `--chat-public-url`, `--chat-port`, `--chat-tailscale-login`,
   `--chat-pair-token-file`, `--chat-store-path` and `--chat-unix-socket`
   flags give them instead). It refuses a store or token file in ea-bot's
   tree, and a store or socket in a folder another account can open. By hand, as yourself, write the block
   to `chat.json` directly:

   ```json
   {
     "frontend": "web",
     "web": {
       "public_url": "https://<host>.<tailnet>.ts.net:8444/chat",
       "tailscale_login": "<your Tailscale login, as `tailscale whois` reports it>"
     }
   }
   ```

   The bot serves the web chat only from this owner-private file. A block
   in `ea-config.json` never serves, because the resident can change it.
   The other keys take their defaults: `bind` 127.0.0.1, `port` 8470,
   `base_path` `/chat` (docs/webchat.md, Config). Hardening keeps a
   `chat.json` that exists and starts the bot on it. The doctor's
   `web chat:` rows check the settings, the sign-in, the store (its size,
   its messages, the newest one's age), the nightly backup, the push
   subscriptions and the relay.
2. **Publish it on your tailnet**, on an HTTPS port of its own. On Linux,
   point tailscale serve at the chat's Unix socket. The bot opens this
   socket beside its store once it runs (step 3):

   ```bash
   sudo tailscale serve --bg --https=8444 --set-path /chat unix:$HOME/.ea-private/webchat-serve.sock   # Linux: the strong way
   sudo tailscale serve --bg --https=8444 --set-path /chat http://127.0.0.1:8470/chat               # macOS, or before the bot has run
   ```

   The doctor's `web chat: Tailscale sign-in` row prints the first line
   with this install's own path. On the Unix socket, the kernel tells the
   bot which process connected. Only the Tailscale daemon counts. Over
   loopback TCP, the bot can tell only that a socket of tailscaled's
   connected. This is the weaker mode. The doctor and the status light
   name this mode until you switch. Switching is the same command with
   the `unix:` target. It replaces the route, and the TCP port keeps
   serving the paired browsers and the relay. Until you switch, the
   install works as before, with the limits below.

   You do not need `sudo` when `tailscale set --operator=<you>` has made you
   this machine's Tailscale operator. The chat needs its own origin: one app
   per origin. A deck or any other page on the chat's origin could call the
   chat as you. So decks stay on 443, and `deck_serve.py` refuses a deck on
   the chat's port. The port in `public_url` must be the `--https` port.
   Tailscale adds your login as a request header, and this header serves as
   the sign-in. The bot accepts it only on tailscaled's own connection.
   Setting `"trust_tailscale_header": false` turns this off, and pairing by
   token is then the only sign-in. On macOS the header counts only on a
   Tailscale release the bot lists as safe, from the standalone app or a
   `tailscaled` in folders only root may change; on today's releases every
   browser on a Mac, including your laptop's, pairs once with a one-time
   code (step 4), and the 401 a tailnet device gets before that says so
   (docs/macos-compat.md, D). The header counts only for a request
   from another device on your tailnet, with Tailscale 1.98 or newer. Over
   loopback TCP, the header counts only on a Tailscale release the bot lists
   as safe for that, or once the assistant's account cannot use tailscaled's
   local API (`sudo bash deploy/enable-resident-netpolicy.sh` denies it;
   Linux only). Otherwise, each browser pairs once until you switch to the
   Unix socket (Linux only).
   The doctor's `web chat: Tailscale sign-in` row shows the sign-in method
   in use, the version, and the fix.
   Use only this HTTPS proxy form of `tailscale serve`. A raw TCP forward
   (`--tcp`) to the chat's port would let any device on the tailnet send
   the sign-in header.
3. **Start the bot.** On a new install, the hardening step starts the bot.
   On a running install, `sudo systemctl restart ea-chat-bot` makes it read
   the new settings. Then open the `public_url` on your phone and add it to
   the Home Screen.
4. Pairing works without Tailscale on the phone, for a browser on the
   bot's own computer, and for every browser on a Mac. The quick way is a
   one-time code: `python3 scripts/webchat-pair.py` in a terminal on the
   bot's computer prints a QR code and a link that pair one browser, once,
   for ten minutes; a browser already paired makes one too (Settings, then
   Pair a browser). The chat tells you each time a browser pairs, and
   Settings, then Paired browsers, lists them with Remove for each. Or the
   long-lived token: the bot
   writes a token to `<private dir>/webchat-pair.token` (the
   `pair_token_file` key moves it; mode 0600, at least 16 characters). You
   enter the token once in the app. Replacing the token signs every paired
   browser out and drops their notification subscriptions.
5. For notifications with the app closed, open the channel drawer and turn
   on **Notifications**. On an iPhone or iPad, this works only in the app
   added to the Home Screen. A card, a message from the bot in your DM, an
   alert, the morning briefing, the afternoon update, and the bot's answer
   in a conversation you wrote in each notify you once. Digests, notices,
   and progress lines do not notify you. The briefing and the answers wait
   for the end of your quiet hours. The `notify_push` block in
   [docs/webchat.md](webchat.md#config) turns them off or sends them at
   once. **Settings** in the app's top bar has the same switches under
   Notifications, and a change there counts at once. The bot then sends
   encrypted pushes over https to your browser's push service (Google,
   Apple, Mozilla, or Microsoft). It needs the `cryptography` package, which
   the install already has. The drawer lists the browsers that get
   notifications, each with a Revoke button.
6. Off the tailnet, a phone reaches the chat through a relay. This needs a
   key file, a `relay` block in the `web` block, and a pairing done once
   from "Pair a phone" in the web chat, on the tailnet or on this machine
   (`http://127.0.0.1:8470/chat/`, no Tailscale needed)
   ([docs/webchat-relay.md](webchat-relay.md), "Owner steps").
7. **Use Tacitus on your other devices.** With Tailscale on the device, open
   the `public_url` there, signed in to your tailnet. Without Tailscale, in
   the app on a device already signed in, go to **Settings**, **Devices**,
   then **A computer**. Open the address it shows on the computer (the
   hosted app, `https://tacitus-ai.github.io/`) and type the code. Then
   approve the computer's six-digit code on the first device. This needs the
   relay (step 6). `"hosted_app"` in the `relay` block names another hosted
   copy, and `""` turns the handoff off
   ([docs/webchat-relay.md](webchat-relay.md), "The hosted app").

The store is `<private dir>/webchat.sqlite`; files you upload from the
app sit beside it. Standalone, the chat has the `ea` channel, your DM,
Scheduling and, on `collaborator`, the project rooms. When a scheduling request arrives by
mail, the EA opens a conversation for it in Scheduling and proposes
times there; you can also ask for a meeting in `ea`. `"sched": false`
in the `web` block turns Scheduling off; requests then wait in `ea`.
The scheduled reports (the briefings, the plugins' posts) land in
`ea`, each in a thread of its own; a `notify` map in the `web` block
sends a notifier key elsewhere, such as
`"notify": {"personal": {"channel": "dm"}}`. A file the EA attaches in a
thread goes through the bot, which posts it in that thread.

The mail digests (the mail kept from Claude, the list and admissions
digests, a briefing preview) land in a channel of their own, "Mail
digests", which appears with the first one. The mail kept from Claude
and a briefing preview are the bot's own reports: they post only in
debug mode (Settings, Debug mode), as do the health channel's reports;
an alert there posts either way, in `ea` while debug mode is off
([docs/webchat.md](webchat.md#debug-mode)), except the ones the status
light in the app's top bar carries: a service down, a sign-in lost, a
safety check, a plugin switched off, and the reports to read, which the
light keeps until you mark them read
([docs/webchat.md](webchat.md#status-light)). Claude never reads it, and
the `notify` map cannot move a digest out of it. The direct message of
an alert (`alert.py`, a page watch) lands in your DM; a `personal`
entry in the map moves it.

**Backups.** The web chat's history lives only in your owner-private
directory, so back it up each night: `scripts/webchat-backup.sh` copies
the store (through SQLite's backup API, so a store the bot is writing
comes out whole), the uploads beside it, your state overrides
(`thread-state-labels.jsonl`), the push key, the relay key file, the
pairing token, `chat.json`, the room record, the card registry and the
closure labels (`evals/`) into `~/.ea-private/backups/webchat/<date>/`,
mode 0700. It keeps seven days; a snapshot taken with `--label <word>`
stays until you delete it.
The cron line is in [Cron schedule](#cron-schedule). `--list` lists the
snapshots, and `--restore <name>` prints the steps that put one back (stop
the bot, move the current files aside, copy the snapshot in, start the
bot) and changes nothing itself. The doctor's `web chat: backup` row
warns when the newest snapshot is more than two days old. The daily
`/home` mirror, where you keep one, copies the snapshots too; they hold
the relay key and the pairing token, so keep them as private as the
directory they sit in.

### Beside Slack (shadow mode)

With Slack already running, the web chat can mirror it. The bot posts to
both. You can read and answer in either. The web side never blocks the
Slack side. Keep `"frontend": "slack"` in `~/.ea-private/chat.json`. Add
`"shadow": "web"` and the `web` block of step 1 to it:

```json
"shadow": "web",
"web": {
  "public_url": "https://<host>.<tailnet>.ts.net:8444/chat",
  "tailscale_login": "<your Tailscale login, as `tailscale whois` reports it>"
}
```

Then publish the port (step 2) and restart the bot
(`sudo systemctl restart ea-chat-bot`). Each start copies the last week
of Slack history into the web chat's store. The `"backfill_days"`
setting in the `web` block controls this. Set it to 0 to turn the copy
off. The app opens with your recent threads. The scheduled reports post
to Slack through its webhooks and stay there. The web chat does not
mirror them.

## Slack

Slack is the third-party option. Choose it when you already use Slack daily and
accept that everything the EA shows you, including drafts and quoted mail, is stored
by Slack under Slack's terms. Create a free workspace of your own at
[slack.com/get-started](https://slack.com/get-started). One channel and one bot app
are all it needs. Your EA conversations, mail data, and approval buttons stay inside
that workspace. A shared lab workspace also works. Private channels are invisible to
admins who are not members. However, there is a risk: another member could install an
app with scopes that read private channels. Run
`python3 scripts/install/user_init.py --phase auth` to collect the tokens and channel
id once the app exists.

Slack's two Python packages (`slack-bolt`, `slack-sdk`) are listed in
`requirements-slack.txt`, not in `requirements.txt`, because the web chat
never imports them. The setup chat question installs them when you choose
Slack. `install.sh` and `scripts/install/setup.sh` add them on every run
while the chat runs on Slack. The system determines the active chat from
the owner's `chat.json`, or from the chat block of `ea-config.json`.
`scripts/install/install_plan.py` makes this decision. No step removes a
package. The doctor's `slack: packages` row fails with the command when
one is missing. The bot then stops with the same line.

### The Slack app

1. Go to [api.slack.com/apps](https://api.slack.com/apps) and select
   **Create New App** > **From scratch**. Name the app (for example "EA
   Assistant") and pick the workspace. Under **Basic Information > Display
   Information**, upload `assets/tacitus-avatar.png` as the **App icon**.
   Slack has no API for this.
2. Go to **OAuth & Permissions** > **Bot Token Scopes**. The bot calls
   every one of these scopes, and the doctor checks them:
   - `channels:history`, `channels:read`: public channels
   - `chat:write`: post messages and confirmation blocks
   - `files:read`, `files:write`: files shared in the EA channel (receipts)
     and uploads (screenshots)
   - `groups:history`, `groups:read`: read and list private channels (the
     EA channel)
   - `groups:write`: create private project channels
     (`open a channel for <project>`), invite you, and set their topic.
     Without this scope, those commands answer with a line instead of a
     channel.
   - `im:history`, `im:write`: the DM, where confirmation buttons arrive
   - `reactions:write`: the eyes and check reactions on your messages
3. Select **Install to workspace** and copy the **Bot User OAuth Token**
   (`xoxb-...`).
4. Go to **Socket Mode** and enable it. No request URL is needed anywhere.
5. Go to **Event Subscriptions** and turn on Enable Events. Under
   "Subscribe to bot events", add `message.groups` (private channels) and
   `message.im` (DMs). Without these events, the bot connects but receives
   nothing. The log shows "Bolt app is running" and no message events.
6. Go to **Interactivity & Shortcuts** and turn on Interactivity. This
   enables the Send and Cancel buttons.
7. If Slack asks you to reinstall the app after adding scopes or events, do
   so. The bot token may change, so update the secrets file.

### The app-level token

Go to **Basic Information** > **App-Level Tokens** > **Generate
Token and Scopes**. Name the token `socket-mode`. Add the scope
`connections:write`. Generate the token, then copy the `xapp-...`
token.

### The private channel

Create a **private** channel (for example `ea-assistant`). Invite the bot
by running `/invite @EA Assistant`. Then copy the bot's **Channel ID**
from "View channel details". Copy your own **member ID** from your
profile menu. This member ID is the owner id. Only the owner's clicks
count.

### The Slack environment files

`~/.ea/.env` holds the ids. This file has mode 640 and contains no secrets.
`~/.ea-private/secrets.env` holds the tokens. This file has mode 600 and lives
inside a directory with mode 0700. `.env.example` and `.env.secrets.example`
are the templates for these two files.

| Variable | File | Source |
|---|---|---|
| `EA_SLACK_CHANNEL_ID` | `~/.ea/.env` | the channel's id (`C0XXXXXXXXX`) |
| `EA_SLACK_CHANNEL_NAME` | `~/.ea/.env` | the channel's name |
| `EA_SLACK_OWNER_ID` | `~/.ea/.env` | your member id (`UXXXXXXXX`) |
| `SLACK_BOT_TOKEN` | `~/.ea-private/secrets.env` | the Bot User OAuth Token (`xoxb-...`) |
| `SLACK_APP_TOKEN` | `~/.ea-private/secrets.env` | the app-level token (`xapp-...`) |

`EA_SLACK_OWNER_ID` controls who can click Send. Only the user whose id
matches this value can click Send. Without this variable, the bot refuses
every button click. On a hardened install, the notifier's webhooks
(`slack_webhooks.json`) live in `~/.ea-private/`. The template for this
file is in `config/`.

## The service account

The EA runs its AI, Claude or Codex, as a dedicated `ea-bot` Unix user.
This user can read the code and the config but cannot change them.
This is Layer 1 of the security model (`docs/security-model.md`). It
prevents a prompt-injected EA from tampering with the bot. This
requirement is mandatory on every host. The bot and `run-agent.sh`
refuse to start without the user. There is no opt-out variable.

Run `./scripts/install/setup.sh --profile <name>` first, while `~/.ea` is still yours.
This command copies the config templates and records the mode. In a terminal, it also
runs the Graph and Google sign-ins when their files are present. It asks whether to
install the cron lines. If the script has no terminal on its standard input (such as
Claude Code's Bash tool or a pipe), it is non-interactive by default. It does not sign
in. It prints the sign-in command to run by hand. It saves the cron lines unless
`--install-cron` is given. Then, once:

```bash
sudo bash scripts/install/setup-ea-user.sh          # Linux
sudo bash scripts/install/setup-ea-user-macos.sh    # macOS (dscl instead of useradd; /Users/ea-bot)
```

### What the installer does

Both scripts are idempotent. They perform the same steps, in this order:

1. Create the group `ea` and the user `ea-bot` (hidden, UID 499 on
   macOS), and add you to `ea`.
2. Deploy the source to `<ea-bot home>/ea-system/` as a git clone owned
   by you, group `ea`, read-only for ea-bot. The post-commit hook keeps
   it at HEAD.
3. Move `~/.ea` into ea-bot's home (`ea-bot:ea`, group-writable state,
   read-only config) and leave `~/.ea` in your home as a symlink to it.
   `auth/` stays yours (you, group `ea`, `0750`; each token yours alone):
   it is handed to you before any other step and never to ea-bot. Mode
   fixes in ea-bot's trees run as ea-bot, and a re-run hands ea-bot no
   file it does not already own.
   From then on `scripts/install/setup.sh` writes config as ea-bot through the sudoers
   rule, so a later `./scripts/install/setup.sh` run (a mode change, or re-pointing
   the cron lines after hardening) needs nothing else.
4. Close your home to other users (no `o+x`): ea-bot never enters it.
5. Write ea-bot's Claude Code settings and, when you use Claude, install ea-bot's **own**
   Claude Code at `<ea-bot home>/.local/bin/claude` with the native
   installer; it keeps itself current. Your copy is never shared or
   copied. If the download fails, run it yourself:
   `sudo -u ea-bot env HOME=/home/ea-bot bash -c 'curl -fsSL https://claude.ai/install.sh | bash'`
   (`/Users/ea-bot` on macOS).
6. Install the sudoers rule below.
7. (Linux) Run `deploy/enable-mail-mediation.sh`: the owner-side mail
   mediator service that holds the Graph and Google tokens and performs
   the EA's safe mail operations, so ea-bot can read and draft but never
   send or see a token. If the tokens are not signed in yet it arms
   mediation and says how to finish; re-run it with `sudo` after the
   sign-ins. On macOS the mediator is a LaunchDaemon, so the script does
   not run here: the one root step runs
   `deploy/macos/install-services.sh` and then
   `deploy/enable-mail-mediation.sh` after it ([launchd](#launchd)).
8. Verify: the user and group exist, sudo works, the deployed source is
   readable and not writable by ea-bot, state is writable, and your home
   is private.

### The sudoers rule

```
<you> ALL=(ea-bot) NOPASSWD: ALL
Defaults:<you> env_keep += "PYTHONPATH"
```

A narrower rule that names only ea-bot's claude binary and the overlay
render would match only those exact command lines. The bot,
`run-agent.sh`, the ea-bot shell and the doctor start claude as
`sudo -u ea-bot env VAR=... claude`. `scripts/owner-io.sh` runs
`sudo -n -u ea-bot sh -c ...` for every read and write in ea-bot space.
`resident_io` runs `/usr/bin/python3 -I` as ea-bot. sudo matches `env`,
`sh` and `python3` in those commands. Under the narrow rule, every cron
lane fails with "a password is required". Allowing `env` alone would not
be narrower, because `env` can run anything. Your account is already in
the `sudo` group, so this is not a privilege change. The rule also gives
ea-bot nothing, because it lets you become the less-privileged user. The
Docker image writes the same rule.

### After the installer

1. Log out of the computer and log in again, so your login carries the `ea` group.
   Until then your commands cannot read the settings in `~/.ea`: the doctor shows FAILs that are not
   true, and `user_init.py` and the setup page stop and say so. Check: `test -r ~/.ea/config`
   succeeds. When it still fails, restart the computer. On macOS it often succeeds at once.
2. Sign ea-bot in to the AI you use. For Codex, run `bash deploy/enable-codex.sh`
   ([Claude or Codex](#claude-or-codex)). For Claude on Linux, run
   `sudo -u ea-bot env HOME=/home/ea-bot claude`,
   then `/login`, then Ctrl+C. The claude.ai connectors come with that account
   ([Claude Code connectors](#claude-code-connectors)). Trigger one tool there so its
   OAuth completes. For Claude on macOS, run `bash scripts/install/ea-bot-token.sh`: `/login`
   needs a keychain, and ea-bot has none. The doctor checks `ea-bot: Claude login`.
3. When the bot starts, confirm that the output shows
   `isolation: ENFORCED user=ea-bot home=/... script_dir=/.../ea-system`. A startup
   FATAL about a missing ea-bot user means the installer did not complete. Run the
   installer again rather than touching the check.

## Claude or Codex

**Why:** the EA does its work with an AI you already pay for. It works with
Claude (a Claude Pro or Max plan), with Codex (a ChatGPT plan), or with both.
Each of the three is a full install, and `install.sh` carries your answer through
every later step.

| You use | What setup does | Which AI does the work |
|---|---|---|
| Claude alone | installs Claude Code where it is missing and signs ea-bot in to Claude | Claude |
| Codex alone | installs no Claude Code, asks for no Claude login, copies your Codex to ea-bot and signs ea-bot in to it | Codex |
| Both | does both | the one you pick; Settings has the choice at any time |

**How setup knows.** `install.sh` looks at the computer first. With one of the two
programs there, it takes that one and asks nothing. With both there and a sign-in
for only one of them, it takes that one. It asks one question in two cases: neither
program is there, or both are there and nothing tells them apart. A Claude program
where nobody ever signed in to Claude does not count as set up. To say it yourself, use
`./install.sh --models claude`, `--models codex` or `--models both`; with both,
`--harness codex` gives the work to Codex. The answer is kept in
`~/.local/share/ea-system/models` and `harness`, and a second run of `install.sh`
keeps it.

### What you do not get with Codex alone

- Plugins that run on a schedule and have Claude write their post do not run. Plugins
  you use in the chat, and those that need no AI, do.
- Connections you made in a Claude account do not come along. Gmail, Google Calendar
  and Google Drive work through a Google sign-in of their own.
- No second AI takes over. When Codex fails or your plan reaches its limit, the work
  stops until Codex is back.
- Talking to the assistant in a terminal window, in place of the chat, needs Claude. The
  reviewer mode has no chat, so there you cannot ask it anything: pick the assistant
  mode if you want to.

`install.sh` shows this list before it installs anything.

In Docker, `docker compose run --rm setup` asks the same question. Codex needs one line in
compose's settings file first ([docker.md, Codex](docker.md#codex)).

### The two Codex sign-ins

You sign in to Codex twice, both times with your own ChatGPT account.

1. **In your own account on this computer:** `codex login`. On a computer without a
   screen, use `codex login --device-auth`: it shows a link and a code for the browser of
   your phone or another computer. This Codex can sort your mail, so the text of the
   mail that it sorts stays with your account.
2. **For ea-bot:** `bash deploy/enable-codex.sh`, in a terminal in the checkout, after
   the root step has made ea-bot's account (in Claude Code, with a `!` in front). This
   Codex answers you in the chat and does the scheduled work. It is separate, so it
   cannot open your files or use your sign-in.

The second step copies your Codex into ea-bot's space, shows a link and a code for any
browser, makes one short test call and records that Codex is set up. With Codex alone,
or with Codex as your pick, it then gives the work to Codex. On a Mac it first shows
that Codex's own sandbox keeps a command in its folder and off the network. When it
does not, the step installs nothing and stops before the sign-in
([docs/codex-harness.md](codex-harness.md), "On a Mac").

In Docker, setup asks for ea-bot's sign-in first. It then offers yours, which can sort
your mail and which you can leave out ([docker.md](docker.md#mail-sorting), Mail sorting).

### When a Codex sign-in ends

You can sign in again from your phone. A reply that failed for this has a card under it.
The status light and Settings, Models have a **Sign in again** button that asks for the
same card, and so do the words `connect Codex` in the chat.

1. Tap **Sign in** on the card. It shows a link and a code after a few seconds.
2. Tap the link. OpenAI's page opens in a new tab. Sign in with your ChatGPT account.
3. Tap **Copy** next to the code, and paste the code on OpenAI's page.
4. Go back to the chat. The card says that Codex is signed in. Tap **Try again** under
   the message that got no answer, or send it once more.

The code works for 15 minutes. Type it only on OpenAI's page, and never type a code that
someone sent you. When both Codex sign-ins ended, the card says so and shows two codes,
one after the other, and names the one each code is for. If OpenAI's page does not take codes, turn on device code sign-in in
ChatGPT, under Settings, Security. The same card works on Slack.

Your old sign-in stays until Codex takes the new one. If you used another ChatGPT account
than before, the card says so. If Codex worked with an OpenAI key, the card says before you
tap that it will work with your ChatGPT account from then on.

The card also makes the first sign-in for ea-bot, when `deploy/enable-codex.sh` has put
Codex in place and the sign-in was skipped. On a computer where the card cannot work, the
answer names the command for the terminal. That is so when another account on the
computer can change your Codex program, or when Codex keeps its login in a keyring. On a
Mac the card works after `deploy/enable-codex.sh` has checked your Codex program.

The card works in the Docker install too. Where Codex is not turned on there, the answer
to `connect Codex` names the setup command ([docker.md](docker.md), Codex). In Docker the
card renews the assistant's sign-in alone. Your own, which sorts your mail, has a command
([docker.md](docker.md#mail-sorting), Mail sorting).

### When the Claude sign-in ends

You can sign in to Claude Code again from your phone, in the web chat. The card comes from
the same places as Codex's, and from the words `connect Claude`. Settings, Models warns from seven
days before a sign-in ends.

In Docker the card renews the assistant's sign-in alone. Your own, which sorts your mail, has a
command ([docker.md](docker.md#mail-sorting), Mail sorting).

1. Tap **Sign in** on the card, then **Open Anthropic**. Anthropic's own page opens in a new
   tab. Sign in with the account that has your Claude plan.
2. The page gives you a code. Copy all of it, with the `#` in the middle. A short number that
   comes by mail is not this code: type it on Anthropic's page.
3. Go back to the chat, paste the code on the card and tap **Send**. You can take 15 minutes,
   and the card still works when your phone loaded the app again.
4. The card says that Claude is signed in. Tap **Try again** under the message that got no
   answer, or send it once more.

Never paste a code that someone sent you, and never send the code as a message. Claude Code
on the computer makes the sign-in and keeps it; Tacitus does not keep the code. A sign-in that
you cancel before you send the code changes nothing. After you send it, the sign-in may already be
complete, and the card says so. When an old token from `scripts/install/ea-bot-token.sh` is there and
Anthropic refuses it, it goes after the new sign-in has worked once. When Tacitus cannot remove
it, the card names the line to take out.

At the computer you can also sign in another way, for example with a Console account or your
organization's sign-on: the card shows the command. On a Mac, and where you talk to the assistant
on Slack alone, you sign in at the computer
([Troubleshooting](#troubleshooting-and-the-doctors-checks)).

### Add the other one later

One command adds the second AI. Then the choice between the two appears in Settings,
and the AI that does the work stays the same until you change it. The one exception is a
pick you already made: when you picked both and gave the work to one that is not signed
in yet, that one takes the work once it is.

- **To add Claude:** `bash scripts/install/ea-bot-token.sh`. It installs Claude Code for
  ea-bot, shows a link for the sign-in and tests it.
- **To add Codex:** install Codex, run `codex login` (without a screen,
  `codex login --device-auth`), then
  `bash deploy/enable-codex.sh`.

### Change which one does the work

The pick is the routing table's one switch, `hosted_default`
([docs/model-routing.md](model-routing.md), "The hosted model: one
switch"). Reading your mail and writing replies follow the AI that does
the work at that moment. When only one of the two is set up on the
computer, everything runs on that one. Change the pick any time:

- In the web chat: Settings, then Models. The page opens on this one
  choice, "Which AI does the work", and a tap saves it. With only one of
  the two set up, the page names it in place of the choice. Each task's
  own pick, the presets and your own model are under Advanced, closed
  until you open it.
- As the owner: `python3 preprocessor/model_routing.py set-hosted claude|codex`.
  `python3 preprocessor/model_routing.py set-up` says which ones are set up.

A pick saves the switch alone. A task you set apart under Advanced, and
a task on your own model, stay where they are. The page says so in one
line while you have any such override.

## Services

Two long-lived services run **as you**, never as ea-bot. The mail mediator
(`preprocessor/mail_mediator.py`) runs in every mode. The chat bot (`ea-chat-bot.py`)
runs on `assistant` and `collaborator`. On Linux, each service is a system unit.
`deploy/enable-mail-mediation.sh` writes the mediator's unit.
`scripts/install/setup-ea-user.sh` runs that script. [Hardening](#hardening)
(`deploy/harden-permissions.sh`) writes the bot's unit once the chat platform is
configured. `scripts/install/setup.sh` runs as you and writes no unit. On macOS, both
services are LaunchDaemons ([launchd](#launchd)).

### systemd

The bot runs as the system unit
`/etc/systemd/system/ea-chat-bot.service`, never as a user unit. A user
unit runs inside your `user@<uid>.service`, which keeps the
supplementary groups it started with. After the installer adds you to
group `ea`, the bot could not read the EA's group-`ea` files until
every session ended. The system unit declares the group itself.
`sudo bash deploy/harden-permissions.sh` writes it (the system unit)
when the mode has a chat platform and no unit exists yet:

```ini
# /etc/systemd/system/ea-chat-bot.service (written by harden-permissions.sh)
[Unit]
Description=EA chat bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=<you>
Group=<your group>
SupplementaryGroups=ea
Environment=HOME=/home/<you>
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

The drop-in `ea-chat-bot.service.d/harden.conf` gives the unit its `ExecStart` (the
interpreter the script found, then `/opt/ea-system/ea-chat-bot.py`),
`WorkingDirectory=/opt/ea-system`, and the owner-private environment files. The script
enables and starts the unit. It also writes `/etc/sudoers.d/ea-chat-bot`, which allows
only `systemctl restart ea-chat-bot.service`, so the deploy hook can restart the bot. An
existing system unit is kept and gets the drop-in. A user unit
(`~/.config/systemd/user/ea-chat-bot.service`, from an older `scripts/install/setup.sh`)
is reported with the step that retires it. The script writes no system unit beside it,
because two bots would both take the chat events. Run
`systemctl --user disable --now ea-chat-bot`, remove the file, run
`systemctl --user daemon-reload`, then run the script again.

With an update channel on, the same script also writes
`tacitus-update.service` and `tacitus-update.timer`. The timer runs
hourly, as you, with the `ea` group. The script makes `/opt/ea-system`
the updater's release layout ([Updates](#updates)).

`systemctl status ea-chat-bot` should show `active (running)`.
`journalctl -u ea-chat-bot -n 20 --no-pager` should show the startup line.
Do not add `StandardOutput=append:` lines. The bot has its own
`logging.FileHandler`, and the two together duplicate every line. The
doctor lists `service: ea-chat-bot` (required on `assistant` and
`collaborator`) and `service: ea-mail-mediator`, `service: ea-dashboard`
(optional; see [Project dashboard](#project-dashboard) for its token).

### launchd

macOS has neither systemd nor the hardening script.
`sudo bash deploy/macos/install-services.sh` provides both in every mode.
It seeds `/opt/ea-system` and the owner-private files. It installs root
LaunchDaemons that run as you from `/opt/ea-system`. A root-owned
launcher loads the environment from `~/.ea-private/bot.env` and
`secrets.env`. The mail mediator always loads this environment. The chat
bot loads it only when the mode has a chat platform. `--status` reports
the current state. `--remove` undoes the installation. Then
`sudo bash deploy/enable-mail-mediation.sh` turns mediation on. On Linux,
`scripts/install/setup-ea-user.sh` runs this step. The one root step,
`sudo bash deploy/apply-host.sh`, runs both in that order. It uses the
values its one screen confirmed (`--confirmed`), so the seed asks
nothing. On a chat mode, run the services script after the chat platform
is configured. Its third step seeds `~/.ea-private/chat.json` from the
`chat` block only when that file is missing. The design, the deploy hook
and the troubleshooting are in
[docs/macos-services.md](macos-services.md).

## Updates

An install with an update channel set installs each new signed release
automatically. The update script is `scripts/update.py`. On Linux,
`tacitus-update.timer` runs it every hour. On macOS, the
`<prefix>.tacitus-update` LaunchDaemon runs it. The script runs as the
current user. It installs a release only when the release tag verifies
against `.release-key.pub`. It installs a release only when the bot and
the cron lanes are idle. It switches back to the previous release when the
services do not come up healthy. The update channel is set by
`update.channel` in `ea-config.json`. Valid values are `auto`, `latest`,
`stable`, and `off`. The file `~/.ea-private/update.json` is owner-private
and takes priority over `ea-config.json`. The root step that creates the
release layout and installs the timer is the hardening script. On Linux,
this is `deploy/harden-permissions.sh`. On macOS, this is
`deploy/macos/install-services.sh`. An install with no channel set keeps
deploying from its checkout's post-commit hook. For the design, commands,
and the steps to turn this on for an existing install, see
[docs/updates.md](updates.md).

## Cron schedule

The cron jobs run as the owner's processes (see `docs/security-model.md`, "Owner trust
rules"). `scripts/install/setup.sh` prints the cron entries for the current mode and
installs them when you confirm, or when you pass `--install-cron`. A non-interactive
run (`EA_NONINTERACTIVE=1`, `--non-interactive`, or no terminal on standard input)
without that flag saves the entries to `~/.ea-private/crontab-template.txt` instead.
Run `scripts/install/setup.sh` again after hardening so the cron lines point to
`/opt/ea-system` (the committed code that the deploy hook or the updater keeps in
step), never to the checkout. Output goes to the owner-private `~/.ea-private/logs`
directory (mode 700). Times use the machine's local timezone. Each cron line starts
at minute 0 and 30 where the exact minute does not matter, because many jobs starting
together on the hour trigger Microsoft's throttling of mail reads. The deferred-send
check keeps `*/5`.

The jobs that read the inbox (the mail tagger, the admissions sweep, and
the three checks) share one listing of the inbox. The tagger and the
checks also share one listing of Sent Items in the same way. The first job
in a given minute lists the folder. The other jobs use that listing as
long as no move or send happened after it and the listing is still fresh
enough. The tagger needs the listing to be under a minute old (it runs
every two minutes). The other jobs need it to be under two and a half
minutes old. See `preprocessor/mail_snapshot.py`. Run
`python3 /opt/ea-system/preprocessor/mail_snapshot.py status` to see each
listing's age and the listings per day by folder. Their cron lines need no
change for this. The deferred-send check and the quiet-hours flush exit
immediately when their queue is empty.

The ledger sync (`ledger_sync.py check`) reads each open row's mail on
every run. It also tries a lighter approach: one listing of the whole
inbox, which answers most rows at once. Until you switch, the lighter
approach only compares. Run
`python3 /opt/ea-system/preprocessor/ledger_sync.py reads` to see the
comparison. Home's first visit of a week gives last week's count. Run
`reads --set listing` to make the listing decide (see docs/RUNBOOK.md,
"The ledger sync's reads").

Here is what `scripts/install/setup.sh` writes, by mode (see
`preprocessor/ea_config.py` features). The lines come from one table,
`scripts/install/install_plan.py`. The Docker image's schedule writes the
same entries (see docs/docker.md, "Modes and cron jobs"):

```
# ---- every mode ----
# The report agents follow reports.schedule: these lines for weekdays (the
# default); "*" in place of 1-5 for daily; none of the three for none, where
# a report runs only by hand (./run-agent.sh morning-briefing --now).
# Morning briefing: hourly; run-agent.sh runs it once, at 4 AM in
# the user's CURRENT timezone (home or travel, quiet_hours.due_local), then
# quiet hours hold delivery until the local morning. The same hourly tick
# posts the weekly usage tip in a chat mode (one new thing to try, after
# the first week's onboarding questions; docs/ea/usage-tips.md).
8 * * * 1-5        /opt/ea-system/run-agent.sh morning-briefing >> ~/.ea-private/logs/morning.log 2>&1
6 15 * * 1-5       /opt/ea-system/run-agent.sh afternoon-catchup >> ~/.ea-private/logs/afternoon.log 2>&1
9 20 * * 0         /opt/ea-system/run-agent.sh weekly-audit --model opus >> ~/.ea-private/logs/weekly.log 2>&1
# Ledger sync: closes rows on sent mail and archive actions between briefings.
4-59/15 * * * *    python3 /opt/ea-system/preprocessor/ledger_sync.py check >> ~/.ea-private/logs/ledger-sync.log 2>&1
# Closure evidence between briefings: closes a row on decisive evidence and
# puts the rest on the confirm card (with a chat channel).
20 7-14,16-21 * * * python3 /opt/ea-system/preprocessor/closure_scrubber.py check --json >> ~/.ea-private/logs/closure-scrubber-cron.log 2>&1
# Calendar protection reconciler: p0 [auto] mirrors of standing commitments,
# which the solver reads when it proposes times (in a report too), and the
# ledger rows tied to a meeting move with it.
7,37 * * * *       python3 /opt/ea-system/preprocessor/calendar_reconciler.py --apply >> ~/.ea-private/logs/calendar-reconciler.log 2>&1
# Quiet hours: deliver posts held during the local night once the window ends
# (the digests and the outbound review below post in every mode).
1-59/15 * * * *    python3 /opt/ea-system/preprocessor/quiet_hours.py flush >> ~/.ea-private/logs/quiet-hours.log 2>&1
# Persistence digest: each change to the ea-bot files that steer later
# sessions goes to the health channel. The doctor FAILs after 36 hours
# without a completed run. The same tick rotates the owner's logs
# (preprocessor/log_rotate.py, "Logs" below): an append log past 10 MB is
# copied to <name>.log.1.gz and truncated in place (four copies kept),
# per-run logs a week old go into <agent>-<YYYYMM>.tar.gz and the
# scheduling dumps a month old into scheduler/<YYYYMM>.tar.gz (twelve
# months kept); a record is never rotated, and one past 50 MB is named.
# Then it tidies old scratch files in ~/.ea/state (preprocessor/state_tidy.py,
# "Old scratch files" below): a report until you turn it on.
40 6 * * *         python3 /opt/ea-system/scripts/persistence-digest.py >> ~/.ea-private/logs/persistence-digest.log 2>&1
# Standing-rule digest: each new or changed rule in preferences.json.
32 6 * * *         python3 /opt/ea-system/scripts/preferences-digest.py >> ~/.ea-private/logs/preferences-digest.log 2>&1
# Outbound review: web requests and model web-tool calls that could carry mail out.
45 6 * * *         python3 /opt/ea-system/scripts/outbound-review.py >> ~/.ea-private/logs/outbound-review.log 2>&1
# Nightly, after the 01:30 ledger reconcile: every Done marker (owner taps,
# card outcomes, ledger closes and reopens, missed closures, model answers)
# into the owner-private closure label store, then its evaluation and the
# closure hill climb's step, which picks the closure signals to trust
# (docs/ea/closure-signals.md). Writes ~/.ea-private/evals and
# ~/.ea-private/closure-policy.json (copied to
# ~/.ea/state/closure-policy.json for the assistant).
45 1 * * *         python3 /opt/ea-system/preprocessor/closure_labels.py collect --report >> ~/.ea-private/logs/closure-labels.log 2>&1

# Health check: looks for a stopped bot, a job that did not run and an ended
# sign-in, and says so in chat and on the web chat's status light
# (docs/RUNBOOK.md, section 5).
9-59/10 * * * *    python3 /opt/ea-system/preprocessor/sentinel.py check >> ~/.ea-private/logs/sentinel.log 2>&1

# ---- with drafting on (every mode, unless "drafting": false) ----
# Weekly: refresh per-contact style profiles from sent mail with real bodies.
20 4 * * 1         python3 /opt/ea-system/preprocessor/style_profiles.py sync --days 21 >> ~/.ea-private/logs/style-profiles.log 2>&1
# Monthly: re-measure the writing-style corpus (see below), and purge the
# draft copies it pairs with what was sent (a reviewer's drafts are copied too).
40 4 1 * *         python3 /opt/ea-system/preprocessor/style_analysis.py run --dispatch >> ~/.ea-private/logs/style-analysis.log 2>&1

# ---- assistant and collaborator (need the chat platform and its buttons) ----
2 8-20 * * 1-5     /opt/ea-system/run-agent.sh scheduling-check >> ~/.ea-private/logs/scheduling-check.log 2>&1
11,41 8-18 * * 1-5 /opt/ea-system/run-agent.sh priority-check >> ~/.ea-private/logs/priority-check.log 2>&1
# Intraday ledger capture. Silent: items surface on the desk (and in the rooms
# on collaborator). It also stages invites and fills the scheduling queue the
# chat bot works through, so a mode with no chat leaves it to the reports.
3-59/10 7-19 * * 1-5 /opt/ea-system/run-agent.sh intake-check >> ~/.ea-private/logs/intake-check.log 2>&1
# Deferred sends (the Schedule button). Needs the signing key below.
*/5 * * * *        python3 /opt/ea-system/preprocessor/scheduled_sends.py check >> ~/.ea-private/logs/scheduled-sends.log 2>&1

# ---- assistant and collaborator, where the web chat runs (frontend or shadow web) ----
# The web chat's own data (the store, its uploads, the relay key, the pairing
# token, the closure labels): a snapshot each night in
# ~/.ea-private/backups/webchat, seven days kept (Web chat, Backups).
33 3 * * *         /opt/ea-system/scripts/webchat-backup.sh >> ~/.ea-private/logs/webchat-backup.log 2>&1

# ---- with mail sorting on (every mode, "mail_tagger": {"enabled": true}) ----
# Puts Outlook categories or Gmail labels on new mail
# (docs/ea/outlook-categories.md). Setup asks whether you want it.
1-59/2 * * * *     python3 /opt/ea-system/preprocessor/mail_tagger.py tick >> ~/.ea-private/logs/mail-tagger.log 2>&1
```

`./run-agent.sh morning-briefing --now` runs the briefing by hand at any hour (`--now`
skips the 4 AM gate). `scripts/install/setup.sh` does not write this line. Add the lines
you want with `crontab -e`:

```
# Optional: the admissions lines follow the admissions switch. Prospective-
# student mail to the admissions-inquiries folder (silent; does nothing
# until `policy_switches.py set admissions_filter on`, which turns it on in
# your copy and in ea-config.json), and its weekly ranked summary. The
# Docker image's schedule writes both while the switch is on.
1-59/5 * * * *     python3 /opt/ea-system/preprocessor/admissions_filter.py sweep >> ~/.ea-private/logs/admissions-filter.log 2>&1
12 8 * * 1         /opt/ea-system/run-agent.sh admissions-digest >> ~/.ea-private/logs/admissions-digest.log 2>&1
# Nightly full-mode evals (Claude tokens, from your quota); only if
# prompt-affecting files changed. Runs from the checkout because it reads
# git history.
10 2 * * *         $(pwd)/tests/evals/run_full_if_changed.sh >> ~/.ea-private/logs/eval-full.log 2>&1
# Owner plugins' jobs: `python3 /opt/ea-system/scripts/ea-plugin.py cron-lines`
# prints the lines for the plugins you installed (docs/plugins.md).
```

A run of `scripts/install/setup.sh` that installs its lines writes them
between a begin marker line and an end marker line. On a re-run, it
replaces that block entirely. Every line outside the markers, including
lines you added by hand, stays. A crontab from before the markers loses
its old block once, except for the admissions digest line.

An hourly update does not change the crontab. When a new version adds a line,
such as the health check, run `./scripts/install/setup.sh --install-cron` once.
If a line outside the markers already runs the health check
(`sentinel.py check`) or the mail sorting (`mail_tagger.py tick`), setup
keeps it and writes no second one.

On an install that keeps a `crontab.master`, add lines to the master and
run `crontab <master>`. The sentinel's `crontab_drift` check compares the
two and alerts in either direction (see `docs/RUNBOOK.md`, section 5).
After `--install-cron`, run `crontab -l > ~/crontab.master`: setup does not
change the master.

### The venv on the cron PATH

The `run-agent.sh` entries locate the repo venv by themselves. The bare
`python3` entries do not. When the packages live in a venv instead of
the system Python, add the following line at the top of the crontab:

```cron
SHELL=/bin/bash
PATH=/home/<you>/ea-system/.venv/bin:/usr/local/bin:/usr/bin:/bin
```

On a Mac, setup.sh writes such a line itself, as the first line in its block. Cron's own PATH on
a Mac is `/usr/bin:/bin`, and the `python3` there is Apple's 3.9. So setup.sh names the python3
that `install.sh` recorded:
`PATH=/Users/<you>/.local/share/ea-system/bin:/opt/homebrew/opt/python@3.12/libexec/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`.
The second folder is the one that the service files name
(`docs/macos-services.md`, "Python environments"). The assistant's own tool calls in a scheduled
run take their `python3` from it, because the first folder is in your home, which the assistant
cannot enter. The line has no second folder when the service files name none.

Cron applies a PATH assignment only to the lines below it. Your own lines above the block keep
their own PATH. The doctor's `crontab: python3 for the jobs` check reports which python3 the
block's jobs use, and warns when the block lacks the second folder. The root step
(`sudo bash deploy/apply-host.sh`) rewrites the block when the line or that folder is missing. An
hourly update does not change the crontab.

### The deferred-send signing key

A one-time confirmation token lasts 30 minutes. A scheduled send can fire
days later. So the queue entry carries an HMAC over
`(draft_id, send_after, fingerprint)`. The fingerprint identifies the
draft content you reviewed. The `*/5` job verifies the HMAC before it
uses the Graph token. The key must be readable by **you** and not by
`ea-bot`. This asymmetry is the control, because
`~/.ea/state/scheduled-sends.json` sits in a group-writable directory. As
the owner:

```bash
KEY=/home/ea-bot/.ea/auth/scheduled-send-hmac.key   # where the */5 job looks for the key
head -c 48 /dev/urandom | base64 > "$KEY"          # 48 random bytes, as text
chmod 600 "$KEY"                                   # readable by you alone
sudo chown <you>:<you> "$KEY"                 # only if it came out group-owned by ea
sudo -u ea-bot cat "$KEY"                     # must fail
```

The key must be at least 32 bytes after whitespace is stripped. Without
a valid key, `graph_actions.py schedule-send` refuses with
`cannot sign the scheduled send` before it consumes the token.
`scheduled_sends.py check` holds every queued entry and raises an alarm
instead of sending. This is the intended fail-closed state. It is not a
permission to loosen the requirement.

`~/.ea/auth` is `<you>:ea 750`, so ea-bot cannot add, remove or rename an
entry in it. However, ea-bot owns `~/.ea`. This means ea-bot can rename
the whole auth directory away and make its own. The owner checks then
refuse that directory. A re-run of the setup scripts or of
`deploy/enable-mail-mediation.sh` stops at it rather than adopt it. Never
`chown` a key or token from such a directory to yourself. The checks
trust any file you own. Move the directory aside. Make a new one
(`sudo install -d -o <you> -g ea -m 0750 /home/ea-bot/.ea/auth`). Sign in
again or restore the tokens from your own backup. Make a new key as
above. A deferred send signed with the old key is held and needs a new
card. Entries those scripts find in auth/ that are not yours go to an
owner-only `auth/.quarantine-*` directory with a `NOTE.txt`. Read the
note, do the same, then delete the directory.

### Writing style upkeep

The system calibrates drafts against what you actually send. Two cron jobs
keep this calibration current. `style_profiles.py sync` runs weekly and
answers the question: how does this person get written to? It tracks
sign-off style, message length, question rate, hedge rate, and real
examples to mimic. Without this weekly sync, the profiles accumulate only
255-character previews from the briefing.
`style_analysis.py run --dispatch` runs monthly, with drafting on. It
measures the whole corpus, snapshots results to
`~/.ea/state/style-analysis/<YYYY-MM>.json`, diffs against the previous
month, and hands what changed to the resident session. When the session is
down, it posts the digest to chat instead. The same run harvests
draft-vs-sent pairs from `~/.ea/state/draft-bodies/`. `graph_actions.py`
writes these pairs inline. The system purges them after each monthly read.
A pair whose mail you keep away from hosted models stays out of the
report. The system only counts it, or reads it with your own model when
one is set up. The before and after texts stay in a report until the next
monthly run removes them. With the work record on, that run keeps every
pair there permanently first. An edit you save in a Send card's Edit
window stays out of the store. The store keeps Tacitus's original draft.
No later run writes over your edit unless you ask for the change in chat.
A draft for a thread you keep away from hosted models is kept in your
private directory instead. The store is shared between the two users, so
create it with the setgid bit set:

```bash
sudo -u ea-bot mkdir -p ~ea-bot/.ea/state/draft-bodies      # the store, made by ea-bot
sudo -u ea-bot chmod 2775 ~ea-bot/.ea/state/draft-bodies    # setgid, so both users' files keep group ea
```

Audience segmentation works by email domain.
`~/.ea/config/style-audiences.json` splits a shared domain. Example:
`{"dean@example.edu": "leadership", "phd1@example.edu": "students"}`.
`style_profiles.py get --contact <addr>` shows a contact's current target
style. `style_analysis.py show` displays the last report.

### Quiet hours and travel mode

Proactive posts that would be sent during your local night are held and
delivered as a single morning digest. The `quiet_hours` and
`travel_mode` settings in `ea-config.json` control this behavior. The
`flush` cron job delivers the held posts. While travelling, run
`python3 preprocessor/quiet_hours.py set-travel --timezone Europe/Lisbon --until 2026-05-20`.
The system reverts to the home timezone after `until`. Run
`clear-travel` to end travel mode early.

### Logs

Two folders hold logs. `~/.ea-private/logs` holds logs that only your
processes write, such as the crons, the bot, and the mediator.
`~/.ea/logs` holds logs that the assistant's own processes write. The
daily persistence digest tick bounds them
(`preprocessor/log_rotate.py`), and each kind follows its own rule:

| Kind | Files | Bound |
|---|---|---|
| append log | `~/.ea-private/logs/<name>.log`: the cron lines above, `slack-bot.log`, `sentinel.log`, `graph-client.log`, `mail-tagger.log`, `ledger-sync.log`, `update.log`, `boundary-audit.log`, `*.launchd.log` and the rest | past 10 MB it is copied to `<name>.log.1.gz` and truncated in place; four copies are kept |
| per-run log | `<agent>-YYYYMMDD-HHMMSS.log`, `<agent>-failed-attempt-*.txt`; a plugin's `plugins/<name>/YYYY-MM-DD.log` and `<name>-failed-*.txt` | a week after its run it goes into its month's archive; twelve months of archives are kept |
| dump folder | `~/.ea-private/logs/scheduler/<YYYY-MM-DD>/`, the bot's scheduling dumps (docs/SCHEDULING.md) | a day's folder 30 days old goes into `scheduler/<YYYYMM>.tar.gz`; twelve months are kept |
| record | `~/.ea-private/logs`: `mail-mediator.log` (the mediator's audit), `claude-cost.log`, `outbound-owner.jsonl`, `web-tools.jsonl`, `reply-check.jsonl`, `mcp.jsonl`, `state-tidy.jsonl` and every other `.jsonl`; `~/.ea/logs`: `missed-closures.log`, `closure-scrubber.log`, `open-claims-audit.jsonl`, `item-feedback.jsonl`, `fetch-url.log`; the Graph gate's `/var/log/ea-gate/gate.log` (the gate's audit, one line per verdict, read whole by the boundary audit) | never rotated or removed |

A record is a log that a measurement, a backtest, or an audit reads in full. The closure
measurements and the closure corpus read the missed-closure and auto-close logs. The
outbound review reads the fetch log and the two owner-side request logs from a byte cursor
that reports a shrink. The reply check's report reads its record. Rotating a record would
lose its history or raise a false alarm, so its size bound is a warning, not a rotation.
Past 50 MB, the daily tick names the record in `persistence-digest.log`, and the doctor's
`logs: records` row warns. Nothing writes in `~/.ea/logs` or `/var/log/ea-gate` to bound a
record. The daily tick reads only the size of each record in those locations. The two old
near-miss files are the state tidy's ("Old scratch files", below).

`~/.ea-private/logs/pre-move/` holds old log copies on installs that
existed before the logs moved to the private folder. Nothing writes to
or reads from this folder. Remove it when you no longer need it.

### Old scratch files

Tacitus writes scratch files in `~/.ea/state` while it works. These
include the brief for each email, the body file a draft is made from, and
a poll's answer list. Tacitus also writes other files in
`~/.ea/state/scratch/`, each one for a single step, under a name it picks.
These files include a body text, a preview image, a helper script and its
output, and a folder for one task (CLAUDE.md, "File locations"). Nothing
reads these files once the step that wrote them is done, so they
accumulate. The daily persistence digest tick runs the tidy
(`preprocessor/state_tidy.py`) after the log rotation. The tidy moves a
file of a recognized class into a monthly archive in
`~/.ea/state/tidy-archive/` once the file has not changed for its required
time, and then removes it. An archive stays for six months. The tidy never
touches a name that no class holds. Documents, letters, staged files,
stores, registries and the ledger stay where they are. Any folder Tacitus
made at the top of `state` also stays. Documents belong in
`~/.ea/docs/<project>/`, which the tidy never reads.

The tidy counts items it leaves at the top of `~/.ea/state` by kind
(documents, images, scripts) in its daily line and its weekly report.
Older installs hold documents and one-off files there from before the
scratch folder existed. The tidy does not move or remove any of them.
Move the ones you keep to `~/.ea/docs/<project>/` and delete the rest
yourself.

The tidy starts in report mode. Each day it writes what it would remove in
`~/.ea-private/logs/persistence-digest.log`. Once a week it tells you the
count (the status light's history on the web chat). Nothing is removed
until you turn it on. In the web app, Settings, Home, has the row "Tidy old
scratch files" with Report, On and Off (the bot writes the switch as your
process). From a terminal:

```bash
python3 /opt/ea-system/preprocessor/state_tidy.py set apply    # report: count only; off: nothing
python3 /opt/ea-system/preprocessor/state_tidy.py status       # the switch and the last runs
```

The switch is `~/.ea-private/state-tidy.json`, and it is yours alone. The
work runs as `ea-bot`, the user that owns those folders. Your daily tick
starts it with `sudo -n -u ea-bot` and reads back only its counts.

| Class | Files | Written by | Read by | Kept | Then |
|---|---|---|---|---|---|
| `brief` | `state/*.txt` with a part `brief` or `brief<n>` | the EA, for the email writer (CLAUDE.md, `prompts/CLAUDE-scheduling.md`); `letters_work.py` | `email_writer.py write --brief-file`, once (the mediator reads it into a private copy) | 30 days | pack |
| `body` | `state/*.txt` with a part `body` or `body<n>` (`reply-body.txt`) | `email_writer.py --out`; the EA | `mail_actions.py`, `graph_actions.py`, `gmail_client.py` `--body-file`, once | 30 days | pack |
| `reply` | `state/reply-*.txt` | the EA, under the older body-file rule | `--body-file`, once | 30 days | pack |
| `poll-slots` | `state/poll-slots-*.json` | the EA (`skills/fill-poll.md`) | `poll_filler.py --available-file`, once | 30 days | pack |
| `doc-review` | `state/doc-review-<n>.md` | `doc_review.py fetch --out` (docs/ea/doc-review.md) | `doc_review.py update --file`, once; the pull request holds the text, and each change starts from a new fetch | 30 days | pack |
| `mcp-reply` | `state/mcp/reply-<16 hex>.txt` | `mcp_tools.py`, one per staged reply | `mail_actions.py --body-file`, once | 30 days | pack |
| `id-handles` | `state/id-handles/<run>.json` | `id_handles.save`, one table per run | `id_handles.load`, within that run only | 7 days | remove |
| `near-miss-log` | `logs/closure-scrubber-suppressed.log` | an older closure check; the check writes to `~/.ea-private/logs` | nothing | 7 days unchanged | pack |
| `near-miss-seen` | `logs/closure-scrubber-suppressed-seen.json` | the same | nothing; its keys last 30 days | 31 days unchanged | remove |
| `scratch` | every file in `state/scratch/` and the folders below it (six levels, never through a link) | the EA (CLAUDE.md, "File locations"; `docs/ea/gmail.md`, `letters.md`, `web-reading.md`); `fetch_url.py --save-image` | the step that wrote it, once | 30 days | pack; an empty folder there unchanged for 30 days is removed |

The times are long compared to the one read each file gets. A brief or a
body is read in the same minute it is written, and a revision writes a new
one. Only a plain file with one link that `ea-bot` owns is taken (the two
near-miss files whoever made them, since no code uses them now). A link, a
folder reached through a link, and a file of another user are left. To get
a file back: `tar -xzf ~/.ea/state/tidy-archive/<class>-<YYYYMM>.tar.gz`.
Each member's name starts with its last change, in UTC.

## Hardening

`sudo bash deploy/apply-host.sh` is the one root step, on both Linux and macOS. On a new
install, run from your checkout, it first takes the install's own root steps. It runs
each step in order, and only when its check finds it missing. The steps are: the service
account (`scripts/install/setup-ea-user.sh`), the install overlay, ea-bot's year-long
Claude login when you use Claude (`scripts/install/ea-bot-token.sh`), the hardening below,
the private settings for a value new since the hardening, the web chat's
`tailscale serve` line (on Linux its private socket, which the bot opens once the
hardening has started it; a route to the chat that is there already is left as it is, and
any other route on the chat's address fails the step without a change:
docs/security-owner-steps.md, step 3), and the
cron lines (`scripts/install/setup.sh --install-cron`). Before the first change, it shows
every value it will use on one screen. You run this confirmation yourself
(`owner_trust.py confirm`). The Slack owner id, the web chat's address, port, login,
pairing token file, store path and socket path, and the EA-Managed calendar id are typed back. A wrong value would
hand ea-bot your Send button or a credential. The platform, the calendar's account and
your poll name take one yes. The hardening seed then takes those values (`--confirmed`)
and asks nothing. Each step says what it does and why before it runs. Each script also
runs on its own, with every check it makes.

Then, and on every run after setup and after every update
(`sudo bash /opt/ea-system/deploy/apply-host.sh`), it runs every step below that the boundary audit
finds missing. It runs them in order and checks again. On an install where the install's own steps
are done, it says so in one line and asks nothing. `--plan` lists each step as done. On macOS, the
install's own steps take the macOS order (`deploy/apply-host-macos.sh`, behind the same one screen).
The macOS steps are: the service account (`scripts/install/setup-ea-user-macos.sh`), the overlay,
ea-bot's token login, the `tailscale serve` line, the LaunchDaemons
(`deploy/macos/install-services.sh --confirmed`, [launchd](#launchd)), mail mediation and the cron
lines. Of the audit's scripts, it runs four on macOS: mail mediation, the network policy (pf rules
in place of nftables: `deploy/enable-resident-netpolicy.sh` runs
`deploy/macos/resident-netpolicy.sh`), ssh's `DenyUsers` drop-in (`deploy/ssh-deny-resident.sh`;
macOS includes `sshd_config.d` too) and the lines that deny cron and `at` to ea-bot
(`deploy/deny-resident-cron.sh`, in `/usr/lib/cron`, the Mac form of the hardening's scheduling
step). It prints the other scripts as not available. They are Linux-only: the auth pin and the
process view. Each one is printed with what the audit found. They do not fail the command. A
hardening line about the services themselves is printed to do by hand, with its macOS fix,
`deploy/macos/install-services.sh`. [macos-parity.md](dev/macos-parity.md) lists every difference.
The sections below say what each step does.

The bot and the mail mediator run as you. By default, they load their
environment and run their code from ea-bot's home directory. ea-bot can
rewrite or rename that directory. A prompt-injected EA is an ea-bot
shell. So those paths are an escalation route to your account, which
holds the mail tokens. One idempotent, owner-agnostic script closes this
route. On Linux, run it once as root after the service account exists
(and, in a chat mode, after the chat platform exists). Run it in every
mode:

```bash
sudo bash deploy/harden-permissions.sh   # services from /opt/ea-system, owner-private settings, the bot's unit
```

The hardening script derives the owner from `$SUDO_USER` (or `--owner NAME`). It
copies the code to `/opt/ea-system`. The parent directory `/opt` is root-owned. The
deploy hook keeps the code at HEAD, or with an update channel on, the updater keeps it
at the newest signed release. The script points both services to `/opt/ea-system` and
uses the interpreter from your private home. It loads `EA_MODEL` from an owner-owned
`~/.ea-private/bot.env` instead of ea-bot's `.env`. It copies the chat block to the
owner-private `chat.json` that the bot trusts. It copies a legacy `.env.secrets` to
`~/.ea-private/secrets.env` when that file is missing. The script first reports which
bot unit it found. In a mode with a chat platform and no unit, it writes the bot's
system unit ([systemd](#systemd)). A user unit left by an older
`scripts/install/setup.sh` is reported with the step that retires it. The script adds
systemd drop-ins and verifies that the services came back on the new path. On
`reviewer`, with no chat platform, there is no bot unit. The script says so, skips
that unit's drop-in and restart, and still seeds `/opt/ea-system`, the owner-private
files, and the mediator's drop-in when that unit exists. The mediator's drop-in is
its sandbox: the file system read-only but for what it writes, your settings and the
chat's store read-only to it, your credential stores hidden. Where AppArmor 4 or later
runs, the script also loads the profile `ea-mail-mediator`
(`/etc/apparmor.d/ea-mail-mediator`), which keeps those files read-only by path even
after your programs rewrite them; it restarts the mediator and sends it one request to
check that it still answers, and falls back to the read-only mounts alone, saying so,
when it does not. The audit's `mediator guard:` line shows which guard holds
(docs/security-model.md, "The mediator's sandbox"). To revert, remove
`/etc/systemd/system/*.service.d/harden.conf` and reload; unload the profile with
`sudo apparmor_parser -R /etc/apparmor.d/ea-mail-mediator` and remove the file. Afterwards, run
`./scripts/install/setup.sh --profile <name> --install-cron` once more so the cron
lines run `/opt/ea-system`. The doctor's `hardening:` checks warn until the script has
run. The full model is `docs/security-model.md`; the steps that keep it in effect are
in [security-owner-steps.md](security-owner-steps.md).

These invariants hold on every host, and no install step may weaken
them: ea-bot isolation (no opt-out, no platform-conditional bypass),
source read-only for ea-bot, secrets owner-private, no
`EA_ISOLATION_MODE` variable. The `/setup` skill repeats them for the
agent running the install.

## Config files

`scripts/install/setup.sh` copies every template in `config/` to `~/.ea/config/`. It
skips files that already exist. `python3 scripts/install/user_init.py` fills the same
files from a terminal form. The form has these phases: `identity`, `scheduling`,
`inbox`, `autonomy`, `groups`, `deadlines`, `style`, `auth`, `sorting`, `drive`,
`tone`, `reimbursement`, `vip`, `push`, `state`. Use `--phase <name>` to rerun one phase. Use
`--update` to show current values. Use `--answers FILE` to run without a terminal.
`tests/validate_config.py` names any placeholder left in the files. After the service
account exists, the directory belongs to ea-bot. Owner tools write it through
`scripts/owner-io.sh`.

**`user-profile.json`**: `name`, `email`, `role`, `department`, `background`,
`slack_channel`, `bio_blurb`, the Google calendar accounts (`calendar_accounts`: the
assistant reads these calendars but never counts events from them as yours, so a shared or
family calendar goes here), your other addresses (`alt_emails`, labeled "Your other
addresses" during setup: mail from them counts as yours in every part of the assistant,
alongside `email`, `gmail_accounts` and the other keys that `preprocessor/institution.py`
names in `OWNER_ADDRESS_KEYS`), `drive_accounts` (the Google accounts the Drive reader signs
in, [Google Drive](#google-drive)), and the `institution` block. The `institution` block
says which mail is internal, where the safety rail sits, and which video platform you use.
`preprocessor/institution.py` documents every key. The keys are: `name`, `domains` (the
internal mail domains, a list), `related_domains`, `safety_rail_domain` (the assistant never
sends a first email outside this domain on its own; usually the first internal domain),
`video.platform` and `video.link` (your personal meeting link; put it in the top-level
`zoom_link` too, which the Create button reads), `boilerplate_tokens`, `boilerplate_phrases`
and `letterhead`. A field left out falls back to the domain of your email.
`config/examples/cu-boulder/` is a worked example for one institution. Its
`user-profile.json` holds a complete block. Its README lists the features that need an
adapter per institution.

**`ea-config.json`**: `profile` (the mode) and `profile_version`. `drafting`. `reports.schedule`
([Choose a mode](#choose-a-mode)). The `chat` block: frontend, server, bot, owner id, streams,
`notify` map, and `diagnostics`. Debug mode is off by default. When set to true, the bot posts its
own checks and reports ([docs/webchat.md](webchat.md#debug-mode)). The web chat's `web` block and
`diagnostics` count only in the owner-private `chat.json`. The web chat's Settings and
`chat_notify.py debug on|off` write that file. The operational toggles: `ea_enabled` (the master
pause: no scheduled job asks a model, hosted or your own, and the bot answers "EA is paused".
Agent runs exit at once. A job that is already running when you pause finishes first. New mail
waits for its tags, the nightly list check waits for the next night, and the monthly style report
comes with the first weekly style refresh after the pause.
Work that needs no model continues: token refresh, ledger sync, the health check, and the removal
of old draft texts. A plugin's own scheduled code (`ea-plugin.py run-owner`) continues too, because
it starts no assistant turn. The assistant's own account can write this file, so for a pause only you can lift run `python3 preprocessor/policy_switches.py pause`, and `resume` to lift it, which also starts a new file when this one is damaged; while a damaged file hides the pause, no scheduled run starts and chat answers nothing). `log_level` (`EA_DEBUG` overrides to DEBUG and does not turn on debug mode in the chat;
the bot needs a restart for this one). `quiet_hours` and `travel_mode`. `admissions_filter`.
`mail_gate`. `priority_alerts.mode`, which controls what new mail breaks through as a priority
alert: `"people"` (the default: mail from someone in `vip_senders.txt` and mail you flagged),
`"all"` (also mail the sender marked important and mail that says "urgent", "deadline" and the like)
or `"off"` (`preprocessor/priority_alerts.py`; `report` measures each trigger on your own alerts).
Missing toggles default to on. The nightly full-mode evals and the weekly release tests run a model
as the owner. Their switches (`eval_full_enabled`, `release_tests_enabled`) are in the owner-private
`~/.ea-private/evals.json` instead (`docs/EVAL.md`). The post-commit hook's test switch is there too
(`eval_postcommit_enabled`). `EA_POSTCOMMIT_TESTS` in the committer's environment overrides it.

**`scheduling-preferences.json`**: timezone, the Google `calendars` the
solver merges, `ea_managed_calendar` (email and id), default duration,
clustering and buffers. The working hours and no-meeting rules are
events on the EA-Managed calendar, never keys here.

**`autonomy-tiers.json`**: the tier of each task type (`button-required`,
`ask-first`, `do-and-tell`, `fire-and-forget`), `per_contact_overrides`,
the auto-promote threshold and the inbox-as-completion toggle. Setup
writes this file. From then on, the owner's process keeps the tiers in the
private directory and this file is its copy, so a hand edit here is
overwritten. Change a tier in chat ("for letter uploads, just do them")
or, as the owner, with `autonomy_tiers.py promote`.

**`preferences.json`**: your standing rules in your own words, with
scopes. `preprocessor/preferences.py add ...` writes this file, and
the lanes inject the matching rules into each skill.

**`preprocessor-config.json`**: inbox philosophy (Inbox Zero or relaxed),
the stale-thread threshold, the writing-style window.
**`group-senders.json`**: group lists for noisy-thread detection.
**`deadline-senders.json`**: sender domain to deadline category. Your
email signature is not here. It is owner-private, in
`~/.ea-private/signature.txt` (see "Email signature" below).
**`vip_senders.txt`**: one address per line. New mail from these people
is a priority alert (`priority_alerts.mode` in `ea-config.json`).
**`list-digests.json`**: the mailing lists the list-digest agent triages
and archives. **`reimbursement-config.json`**: submitter name and email,
the form URL. An institution plugin may ship the adapter that files the
form (`config/examples/cu-boulder/README.md`). **`ea-channels.json`**:
the project rooms (`#ea-<project>`) and session mirrors (`#tmp-<id8>`);
the bot writes it on `open a channel for
<project>`. Mode 664.
**`slack_webhooks.json`**: the Slack notifier's webhooks (Slack installs
only; hardening moves the live copy to `~/.ea-private/`).
**`github.json`**: the EA's GitHub identity ([GitHub identity](#github-identity)).
**`active-projects.md`**: current grants, deadlines, program officers.
**`style-audiences.json`** (optional): address to audience, see
[Writing style upkeep](#writing-style-upkeep).

State files are created before the first run, either by hand or by running
`scripts/install/user_init.py --phase state`. The file
`~/.ea/state/obligations-ledger.json` must contain `[]`. The files
`seen-messages.json` and `seen-conversations.json` must each contain `{}`.

### Role vocabulary

The engine uses a set of words to describe your kind of work. These words
come from the install's own `role-vocabulary.json` file, which is
produced by `preprocessor/role_vocabulary.py`. The words control several
decisions: which mail confirms a submission and closes an item, which
mail is automated, and which topics route mail to a plugin. The owner's
processes read the file only from `~/.ea-private/role-vocabulary.json`.
The bot keeps a copy in `~/.ea/config/role-vocabulary.json` for the
assistant's own lanes. An edit to the copy is overwritten. To change the
words, edit the private file and restart the bot. Every key you leave out
falls back to your pack's file when you chose a pack ([Packs](#packs)).
If the pack does not define the key, the shipped default applies:
`packs/general/role-vocabulary.json`. This default describes a person
with mail, meetings and paperwork, with no academic words, no institution
and no funder. Setup never copies those files. The system reads them in
place, so a later release can improve them.

| Key | What it sets |
|---|---|
| `mail_owner` | Whose mail the tagger labels ("the user's", "a professor's") |
| `profile_fallback` | The tagger's line about you when `user-profile.json` cannot be read |
| `domains` | The domain words: categories, project domains and mail records (2 to 8 lowercase words) |
| `topics` | The topic tags and what each means (`{"purchasing": "quotes, orders, invoices."}`, up to 12); a plugin's mail trigger may name them |
| `grant_keywords` | Words that mark a dropped thread as grant work; empty: never |
| `confirmation_senders` | Review, conference or funder addresses whose mail confirms a submission, beside the built-in event systems |
| `automated_sender_domains`, `automated_subjects` | Publisher domains and subject phrases of automated mail, beside the built-in ones |
| `style_rules` | Your own house-style lines, added to the product's drafting rules |

`packs/academic/role-vocabulary.json` is the academic set.
`packs/academic/earlier-installs.json` holds the house-style lines that
every install had before the academic set file existed. An install set up
before then, whose profile names an academic address (`.edu`, `.edu.<cc>`
or `.ac.<cc>`; example domains do not count), keeps both files with no
step. `role_vocabulary.py adopt` writes them as its own file once. This
happens from setup, after the identity answers, and from `run-agent.sh`
before each run. A new install gets the academic set without the earlier
lines. Until the adopt step runs, the loader reads the two files in
place. Nothing replaces a file that is already there. The profile sits in
the assistant's space, so it can only choose between the two sets the
repository ships.

A file that cannot be read, or a key that fails its check, is left out
with one log line. The default applies in that case.
`role_vocabulary.py show` prints the words in use and their source.
`role_vocabulary.py check
<file>` checks a file before you install it; `role_vocabulary.py sync`
rewrites the copy from your file; `tests/validate_config.py` checks the
copy. The modules read the file once when they start: restart
the bot after an edit.

### Packs

A pack defines the kind of work an install does, as data
(`preprocessor/packs.py`). Setup asks one question, "What kind of work
do you do?", and records the answer. The questions after it depend on
the answer. Only the `academic` pack asks for a style for external
academics, a style for students, and a tier for uploading letters of
recommendation. The other pack writes its own defaults for those. The
organization question says "University/Organization" in the `academic`
pack and "Organization" in the other pack. Two packs ship:

- `general`, the default: for an independent professional or an office
  worker. It defines every prompt fragment and word list.
- `academic`: for a professor, a lecturer, or a researcher. It includes
  everything the engine carried for a professor before packs existed:
  the funder and agency keywords, the review and funder systems whose
  mail confirms a submission, the publishers whose mail is automated,
  the roles that make a reply a decision (a dean, a program officer),
  the first-week questions about funding, reviewing, and applicant mail,
  the Overleaf and admissions guides, and the admissions digest.

A pack is a directory at `packs/<id>/`:

| File | What it holds |
|---|---|
| `pack.json` | `id`, `title`, `for`, `description`, `aliases`, `mode`, `vocabulary`, `examples`, `first_questions`, `guides`, `skills`, `add_ons` |
| `role-vocabulary.json` | The [role vocabulary](#role-vocabulary) an install of this kind starts from |
| `prompts.json` | The prompt fragments: the role sentence each lane's prompt opens with ("You plan the user's morning briefing for their assistant.") and the clauses that name the work (`packs.FRAGMENTS` lists them) |
| `lists.json` | Word lists code matches against: the roles that make a reply a decision, the kinds of confidential mail |
| `questions.json` | The first-week questions only this kind of work needs, and its own wording of shared ones |
| `prompts/`, `guides/`, `skills/` | A whole prompt, a topic guide or a skill only this pack carries |

A pack other than `general` sets only the values it words its own way.
All other values come from `general`. The `guides` key names the optional
topic guides the assistant loads: letters, reviews, reports, overleaf,
and admissions-inquiries. Every other guide always loads. The keys
`mode`, `vocabulary`, and `examples` control what the product front shows
and suggests. The engine does not act on them. The keys in `pack.json`
that the front's starting packs share mean the same thing in both places.
A front pack names an engine pack by an alias: `professor` maps to
`academic`, and `independent` and `office` map to `general`.

The pack choice decides prompts, the senders whose mail closes items,
and the words that make a reply a decision. The owner's processes read
the choice only from `~/.ea-private/pack-choice.json`. The bot keeps a
copy in `~/.ea/config/pack-choice.json` for the assistant's own lanes.
An edit to the copy is overwritten. An install with no choice recorded
runs `academic` when its profile names an academic address (as for the
role vocabulary) and `general` otherwise.

To change the pack, run `python3 preprocessor/packs.py choose general`
(or `academic`) as the owner, from the checkout, then restart the bot.

`packs.py show` prints the pack in use and the reason for it.
`packs.py list` lists the available packs. `packs.py check` checks
each pack directory.

### Secrets

The project uses two environment files. This split is the security
model.

- `~/.ea/.env`: mode 640, owned by `ea-bot:ea`, for non-secret settings only. It holds the
  Graph keys (`GRAPH_AUTH_METHOD`, `GRAPH_CLIENT_ID`, `GRAPH_AUTHORITY`, `GRAPH_REDIRECT_URI`,
  `GRAPH_SCOPES`), the `EA_SLACK_*` ids, `EA_MODEL` (the bot's Claude model), the optional
  `EA_SCHED_CHANNEL_ID`, `EA_RESIDENT_MODEL`, `EA_BRIEFING_MODEL` (the model for briefings,
  when it should differ from `EA_MODEL`), `EA_LITERAL_COMMANDS` (set to `0` to leave out the
  rule that the cron and plugin prompts carry by default: one granted command per shell call,
  because their allowlists reject a call that includes a part they do not grant, such as a
  `cd`), and `EA_DASH_*`. The owner's loader (`scripts/owner-io.sh env`) reads only config keys
  from this file. It skips any secret placed here and prints a warning.
- `~/.ea-private/secrets.env`: mode 600, owned by you, inside a directory with mode 0700. It
  holds the chat credential (`SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`; the web chat needs none,
  and the bot writes its pairing token beside its store), `GRAPH_CLIENT_SECRET`,
  `REMOTE_LLM_API_KEY`, and `NTFY_TOKEN`. The ea-bot subprocess must not be able to read this
  file. A read error from the subprocess is correct. Never loosen the mode to fix it.

An install migrated from an older host may still have tokens in
`~/.ea/.env` or `~/.ea/.env.secrets`. Owner processes never take a secret
from `~/.ea/.env`. They accept the legacy `.env.secrets` file only when it
is a regular file that you own and no one else can write. Move any token
still in `~/.ea/.env` by hand. Delete the legacy copies. Then restart the
bot. The doctor reports where each secret comes from.

### The install overlay

`CLAUDE.md` is the product core and names no person or institution. The
install's own facts (the mode, the `institution` block, the chat
streams, the sites in `github.json`, the digested lists) are rendered
from the config into `~/.ea/config/CLAUDE.install.md`. The rendered file
is installed beside `CLAUDE.md` in ea-bot's deployed tree as
`CLAUDE.local.md`. Claude Code loads `CLAUDE.local.md` in every chat
turn. The cron lane reads the rendered copy into its prompt under
"Install facts (CLAUDE.local.md)".

```bash
sudo -u ea-bot /usr/bin/python3 /home/ea-bot/ea-system/preprocessor/install_overlay.py render
python3 preprocessor/install_overlay.py install --tree /home/ea-bot/ea-system
```

`render` runs as ea-bot and finds the tree from the account's passwd
home, so it needs no environment. Type it as shown, with no `env`. On
macOS the home is `/Users/ea-bot` and the interpreter is your own Python
3.10+ (Apple's `/usr/bin/python3` is 3.9), for example
`/opt/homebrew/bin/python3`. `install` runs as you, the owner of the
deployed tree. The file is gitignored, so a deploy keeps it. `install`
writes only into a tree in ea-bot's home and skips your own checkout,
since the text comes from config ea-bot can write. Run both again after
any change to `user-profile.json`, `ea-config.json`, `github.json` or
`list-digests.json`. `install_overlay.py show` prints what the config
renders now. The doctor's two `install overlay` lines check both copies.


## Email signature

A draft created through the mail API does not get a signature from the mail
app. When a signature is set, every draft ends with it. The signature
appears under the draft's text and its closing, above the quoted thread or
the forwarded messages. The mail app renders it in its usual font (Aptos
12pt on Outlook, a plain sans-serif on Gmail). When no signature is set,
drafts stay exactly as they were.

Setup asks for the signature after your identity. You can skip this
step. To set or change the signature later, put the plain text in a file
and run the following command as yourself at a terminal:

```bash
python3 preprocessor/house_style.py set-signature --file ~/signature-draft.txt
```

The command checks the text and saves it as
`~/.ea-private/signature.txt` with mode 600, so only you can write to
it. An empty file removes the signature. Delete your draft file after
running the command. Run `house_style.py show` to print the signature
in use.

- **Plain text only.** No HTML is allowed. Every character shows as
  typed, so a signature carries no link, image or formatting (your mail
  app may still show an address in it as a link). The signature has at
  most 10 lines of 120 characters each.
- **No closing.** The writer picks your closing for each person ("Best,"
  then your first name, or "Thanks,"), so the signature holds only the
  lines under the closing: your full name, title, and contact lines. If
  the text has a line that is only `--`, the lines above it are taken as
  a closing and left out.
- **No dashes your writing rules forbid.** No em dash, no en dash, and no
  `--` inside a line. The pre-send check would stop every draft that
  contains these.
- **The Edit box on a Send card** shows your text without the signature.
  Save puts the signature back once.

The assistant cannot change the signature. The signature is read only
from your private folder, and only by the parts that run as you
(docs/security-model.md, "Owner trust rules").

## Optional features

### Claude Code connectors

**Why:** a second, optional way into Gmail, Google Calendar and Google
Drive, for an install that uses Claude. The EA's own clients (`gmail_client.py`,
`google_calendar_client.py`, [Google Drive](#google-drive)'s
`drive_client.py`) cover all three without them.

The lanes can call Gmail, Google Calendar, Google Drive, and Slack on a
Slack install, through the claude.ai account connectors. A tool
allowlist is a list of tools an agent is permitted to call. The tool
allowlists in `run-agent.sh` and `ea-chat-bot.py` grant
`mcp__claude_ai_Gmail__*`, `mcp__claude_ai_Google_Calendar__*` and
`mcp__claude_ai_Slack__*` read verbs. The chat bot and a plugin with
Drive context get the `mcp__claude_ai_Google_Drive__*` ones. These are
not servers you add with `claude mcp add`. Claude Code loads them from
the claude.ai account it is logged in with, and only under a browser
login (`/login`). A setup-token login
(`scripts/install/ea-bot-token.sh`, and every macOS install) loads no
connector at all. Running `claude mcp list` as ea-bot then prints "No
MCP servers configured". When a sign-in from the chat replaces a setup token that Anthropic
refuses, it keeps the connectors off as before: `ENABLE_CLAUDEAI_MCP_SERVERS` is `"false"` in
the `env` of ea-bot's `~/.claude/settings.json`; take that line out to have them. Enable them in claude.ai Settings > Connectors
(claude.ai/customize/connectors) for the account ea-bot logs in with.
The lanes run as ea-bot. Finish each connector's sign-in there. Check as
ea-bot:

```bash
sudo -u ea-bot env HOME=/home/ea-bot /home/ea-bot/.local/bin/claude mcp list   # the connectors ea-bot's login sees
```

It lists `claude.ai Gmail` and `claude.ai Google Calendar` (and
`claude.ai Slack` on a Slack install) as connected. On a Team or
Enterprise plan an admin may have to allow a connector first. The tool
allowlist denies the connectors' write verbs (send, create draft, create
event). Drafts go through `gmail_client.py` and events through the
confirmation cards.

### GitHub identity

Three tools commit as a GitHub account owned by the EA: the doc-review
flow (working documents as pull requests in a private repository that you
review and merge), the public sites the EA keeps (GitHub Pages), and
Overleaf pushes. All three read `~/.ea/config/github.json`. Copy the
template with `cp config/github.json ~/.ea/config/github.json`, then fill
it in. Every key is documented in its `_doc` block. If a verb needs an
empty key, it stops with one line naming that key:

- `bot_login`, `bot_email`: a second GitHub account for the EA. Grant it
  write access per repository.
- `bot_token_dir`: the directory under ea-bot's `~/.config/` that holds
  that account's token for the sites (`~/.config/<dir>/token`, 0600,
  ea-bot's).
- `doc_review.repo`, `doc_review.owner_login`: the private review
  repository and your own login (only your reviews count). Its
  fine-grained token is `~/.config/doc-review/token` in ea-bot's home
  (`docs/ea/doc-review.md`).
- `sites`: the Pages sites by slug (`docs/ea/sites.md`).

### Deck hosting

`assistant` and `collaborator` only, on Linux only, and optional. The core carries only the hosting
boundary for a deck plugin: `sudo bash deploy/enable-deck-builder.sh`
(`--status`, `--rollback`) bind-mounts your presentations workspace
read-only under `/srv/ea/` (`root:ea 0750`), copies your node for ea-bot
to `~ea-bot/.local/node`, enables linger for ea-bot so a deck's static
server outlives a bot restart, and restarts the mediator so it executes
`deck_serve`, the one step across the user boundary. Funnel is never
available to the EA. The deck tool itself (scaffold, lint, build, render,
PDF) is a plugin, since every owner builds slides their own way; install
one with `ea-plugin.py` and run its own init. Without a plugin the
enable script changes nothing the EA uses.

### Personal plugins

Some features are not suitable for the core codebase. These features run as plugins under
`~/.ea/plugins/<name>/`, in their own private repositories. They are never part of EA
core. A plugin can be **scheduled**, **interactive**, or both. A scheduled plugin uses
cron through `run-plugin.sh` and runs in a sandbox as the ea-bot user. An interactive
plugin defines a chat block in `plugin.json` that the live bot loads when it receives a
matching message. To install a plugin, run
`gh repo clone <owner>/ea-plugin-<name> ~/.ea/plugins/<name>`. If the plugin needs
secrets, fill in its `.env.secrets` file. Then run `bash scripts/install/setup.sh`. This
script sets up the cron lines. An interactive plugin becomes active after a bot restart.
The design, the `plugin.json` schema, and the trust model are described in
`docs/plugin-architecture.md`.

### Opik

Opik provides trace browsing and quality dashboards for the agents. The
instrumentation is already in the code but stays dormant. Enabling Opik
only starts the server that the instrumentation reports to. Skip Opik on
a machine with less than 16 GB of RAM, because its stack uses 4 GB or
more. Run `pip install opik`. Start the local stack as described in
Opik's own self-hosting guide (github.com/comet-ml/opik, "Local
installation"). This repository does not include a compose file for Opik.
Then run `opik configure --use_local` with `http://localhost:5173`. You
can enable Opik later, on another machine. See `docs/EVAL.md` for the
eval suite.

### Project dashboard

`preprocessor/project_dashboard.py` is an optional drag-and-drop board
over the project store. It runs as the `ea-dashboard` service. On
Linux, run `bash deploy/enable-dashboard.sh` as your own user, not as
root. The script writes the service as your systemd user unit and
starts it. Pass `--status` to see where it serves. Pass `--rollback` to
remove it. The server writes the store through the `ea` group. A
systemd user unit only has the groups that your user manager started
with. If the install added you to `ea` after the user manager started,
the script says so and names the restart. The dashboard runs on Linux
only. On a Mac and in Docker the script stops with one line and changes
nothing. Use Home in the web app there.

The dashboard binds to `EA_DASH_BIND` when that variable is set. Otherwise
it binds to the Tailscale IP. Otherwise it binds to 127.0.0.1. It listens
on `EA_DASH_PORT`, which defaults to 8377. Any address other than loopback
requires the shared token `EA_DASH_TOKEN`. Without the token, every device
on the tailnet could rewrite the store. Set the token once as an owner
secret:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'   # a long random value
scripts/set-secret.sh EA_DASH_TOKEN                              # paste it at the prompt
systemctl --user restart ea-dashboard
```

The dashboard reads `EA_DASH_TOKEN` from its environment, else from the private
`secrets.env`. Open the board once as `http://<address>:8377/?t=<token>`. With no
token and no `EA_DASH_BIND`, the dashboard serves 127.0.0.1 only, with no
warning. The Tailscale address is its own default, not something you asked for.
With `EA_DASH_BIND` set to an address other than loopback and no token, it also
serves 127.0.0.1 only, and says so. It does not exit, so a `Restart=on-failure`
unit does not loop. The journal shows a `WARNING` line. The doctor shows
`dashboard: loopback fallback` until the token is set and the service restarts.

## Advanced: your own model

Setup skips this section unless you ask for it. The web chat keeps it
under Advanced on the Models page. This section is for an owner who
runs their own model. The model must use an OpenAI-compatible endpoint.
The owner wants the model to read mail or write drafts in place of
Claude or Codex. The routing table
([docs/model-routing.md](model-routing.md)) determines which task runs
on the model. The lanes the model can take are described in
[docs/llm-lanes.md](llm-lanes.md).

### Chat turns on your own model

Your own model needs one more service before it can take a chat turn:
the tool gateway. Name your model first (see "Remote writer" below).
Chat turns on your own model also need Claude Code on the computer.

```bash
bash deploy/enable-tool-gateway.sh          # Linux: as your own user
sudo bash deploy/enable-tool-gateway.sh     # Mac: from your own account
sudo bash deploy/enable-resident-netpolicy.sh   # once, if the script asks for it
```

`--status` says if it runs. `--rollback` removes it (with `sudo` on a
Mac). Only this computer can reach the gateway. Updates restart it. Without
it, Claude or Codex answers instead, and the line under the answer says
"(your own model did not answer)".

### Remote writer

By default, the AI that does the work drafts email bodies: Claude, using the
`email-author` subagent that runs as ea-bot, or Codex. The remote writer lets you
use a model you run yourself, or any OpenAI-compatible endpoint, so the
thread text and the draft never reach Anthropic or OpenAI for that step. It needs
an https URL that serves `/v1/chat/completions` (vLLM, llama.cpp's
server, Ollama behind a TLS proxy, a hosted provider), the model name,
and an API key. The key and the switch file are owner-only. ea-bot can
neither read the key nor point the writer elsewhere. The call runs
through the mail mediator as you. A plain `http://` endpoint is refused.

```bash
echo 'REMOTE_LLM_API_KEY=<your key>' >> ~/.ea-private/secrets.env   # the key, in your private secrets file
python3 preprocessor/remote_llm.py init \
    --endpoint https://llm.example.edu/v1 --model <model name> --drafting remote   # the switch file, drafting on
python3 preprocessor/remote_llm.py ping      # one round trip: model name and latency
```

On a new install `init` also sets `chat_reads` to `full`: a chat message
you type lets the hosted model read any of your mail in full, mail you
keep on this machine too. The same setting decides how much of a kept
message goes into a file for the Claude app when you type an ask to
include it. The mail gate stays off, and while it is off scheduled runs
read any mail in full too, but for mail that a privacy rule you stated in
chat keeps.

`set chat_reads off` alone does not protect a mailbox with regulated data.
It holds back only the mail your keep list and your privacy rules keep
(applicant mail is one built-in rule). The keep list and the built-in rules
hold a read back only while the mail gate is on
(`python3 preprocessor/remote_llm.py set mail enforce`); a rule you stated
holds without it. Before
you connect such a mailbox, do each step in docs/remote-llm.md, "A mailbox
with regulated data". The steps work after the root step
(`sudo bash deploy/apply-host.sh`); before it, `init` and `set` refuse and
say so. A `remote-llm.json` that is already there keeps the
setting it has.

No restart is needed. `remote_llm.py switches` shows each switch.
`remote_llm.py set drafting off` returns the bodies to the AI that does the work. The same
file carries the larger lanes (the mail gate, digests, briefings, the
scheduling agent), which stay off until you turn them on
(`docs/llm-lanes.md`). The doctor reports the writer's state and fails
only when a switch is on with no key. When the endpoint is down or the
model asks a question, the lane falls back to the subagent for that draft
and says so. Letters stay on the subagent. A model that writes well in
someone's voice needs real context (the thread, the profile and the voice
guide run to several thousand tokens) and a chat template that follows a
system prompt. A 27B instruction model with a 131k window has run in
daily use. Read the first few drafts.

## Docker

The EA also runs as a small set of containers built from one image. The two-user split is kept
inside the image. There is no `ea-bot` account, systemd unit or crontab on the host.
[docs/docker.md](docker.md) describes the full procedure. It covers the settings file, the volumes,
the sign-ins through the `owner` and `signin` services, the overlay, and what the doctor shows along
the way. On `assistant` and `collaborator`, the bot container serves the web chat.
`WEBCHAT_PUBLIC_URL` in compose's `.env` names its address. A TLS proxy serves it. You can use the
Caddy example in `deploy/docker/webchat-tls/` or your own proxy. The pairing token on the
`ea-private` volume is the sign-in credential (docs/docker.md, Web chat).
The containers work with Claude, with Codex or with both. Codex needs one line in compose's `.env`
first (docs/docker.md, Codex). `tests/install/docker-smoke.sh` runs the fresh-install path in a
container.

## macOS notes

The installation steps are the same on macOS. This section lists the
differences.

- **The service account**: `sudo bash scripts/install/setup-ea-user-macos.sh` uses
  `dscl` and `sysadminctl` instead of `useradd`; ea-bot is a hidden
  account (UID 499) with its home at `/Users/ea-bot`. The code looks the
  home up with `pwd.getpwnam`, so nothing is hardcoded; read `/Users/ea-bot`
  wherever this file says `/home/ea-bot`. `docs/macos-compat.md` has the
  manual `dscl` fallback if the script fails on a macOS version.
- **Python**: Apple's `/usr/bin/python3` is 3.9, below the floor. Use the
  Homebrew interpreter (`/opt/homebrew/bin/python3`, or
  `/usr/local/bin/python3` on Intel) for every owner-side step and for
  the overlay render as ea-bot. `ortools` has no wheel for the newest
  CPython yet, so the interpreter is 3.14 at most (install.sh installs
  `python@3.12` when the Homebrew one is newer).
- **Python packages**: the setup on a Mac makes no venv. `install.sh` and
  `scripts/install/setup.sh` run `pip install --break-system-packages -r
  requirements.txt` (Homebrew's Python is marked externally managed, so pip
  needs that flag), and the packages go into Homebrew's own
  `site-packages`, for example `/opt/homebrew/lib/python3.12/site-packages`.
  A `brew upgrade` of that Python to a new minor version starts a new, empty
  `site-packages`; run `./install.sh` again and it installs the packages
  there. pip runs with `--no-warn-script-location`, so the "not on PATH"
  warnings about its scripts do not show: nothing here runs them by name.
  The assistant's tool calls in the chat run the same Python:
  `deploy/macos/install-services.sh` puts its folder first on the services'
  PATH (`docs/macos-services.md`, "Python environments"). A Python in your
  home, such as one from pyenv, stays off that PATH, since the assistant
  cannot enter your home; the tool calls then run the first `python3` in
  `/usr/local/bin` and `/opt/homebrew/bin`. The doctor's `ea-bot: packages`
  row names what the Python they run lacks, and the fix: `sudo bash
  deploy/apply-host.sh` when another Python holds the packages (an install
  from before this order gets its service files again), else the `pip`
  command for that `python3`. When that `python3` is Apple's 3.9 or newer
  than 3.14, the packages do not install on it. The row then names step 2
  of "Python packages in three places",
  which gives the assistant an environment of its own; its tool calls in
  the chat use it once it holds every package.
- **ea-bot's Claude Code** (when you use Claude) is its own native install at
  `/Users/ea-bot/.local/bin/claude`; ea-bot has no keychain, so its login
  is a `CLAUDE_CODE_OAUTH_TOKEN` in `/Users/ea-bot/.claude/settings.json`
  (`docs/macos-claude-binary.md`). The doctor's `ea-bot: Claude login`
  check reads either place.
- **Services**: launchd, through `deploy/macos/install-services.sh`,
  which is also the hardening step ([launchd](#launchd)), in every
  mode. Order: the service account, the chat platform and its secret
  (in a chat mode), then the services, then mail mediation; after the
  chat answers, `sudo bash deploy/apply-host.sh` runs them in that
  order ([Hardening](#hardening)).
- **Google OAuth**: copy the config templates before
  `google_calendar_client.py --setup`, which reads
  `scheduling-preferences.json`; with the OAuth app still in "Testing",
  each Google account must be a listed test user.
- **Deploys**: the post-commit hook hands off to `deploy/macos/deploy.sh`
  (`git archive` into `/opt/ea-system`, `launchctl kickstart`).

## Troubleshooting and the doctor's checks

Run `python3 scripts/ea-doctor.py` to check every prerequisite the
running system depends on. The script is read-only. It prints the fix
next to each missing prerequisite. Use `--profile <mode>` to check only
what that mode needs. Use `--ci` to check only the templates, which is
what the test wall runs. Use `--json` for machine-readable output. Use
`--expect-missing NAME,NAME` to exit with code 0 when every FAIL starts
with one of the given names. A prefix such as `config:` covers a family
of names. An install is done when the script reports `0 FAIL`. Warnings
about features the mode does not use are expected. CI tests the install
itself. CI runs the unit wall and then the whole path, non-interactively,
on a fresh runner with no accounts (`docs/install-testing.md`).

| Check | Where it is set up |
|---|---|
| `repo:`, `python`, `template: config/<name>` | the checkout; [Prerequisites](#prerequisites) |
| `ea-bot user`, `owner in group ea`, `ea-bot: ea-system`, `ea-bot: .local/bin/claude`, `ea-bot: Claude login`, `resident trust` | [The service account](#the-service-account) |
| `ea-bot: a model to answer with`, `ea-bot: Codex program`, `ea-bot: Codex login`, `your Codex login`, `codex: *` | [Claude or Codex](#claude-or-codex); [codex-harness.md](codex-harness.md) (only where Codex is set up) |
| `dir: ~/.ea/<name>`, `private dir`, `private store:`, `webhooks:` | the service account and [Hardening](#hardening) |
| `profile`, `profile name`, `reports` | [Choose a mode](#choose-a-mode) |
| `config: <name>`, `validate_config.py` | [Config files](#config-files) |
| `~/.ea/.env`, `env: <KEY>`, `secret: <KEY>`, `~/.ea-private/secrets.env` | [Secrets](#secrets); [The Slack environment files](#the-slack-environment-files) |
| `chat: frontend`, `web chat: *`, `slack: *` | [Web chat](#web-chat), [Slack](#slack) |
| `auth: graph sign-in path`, `auth: msal_token_cache.json`, `auth: graph token source` | [Microsoft Graph app registration](#microsoft-graph-app-registration) |
| `auth: google client`, `auth: google tokens`, `auth: google drive`, `EA-Managed calendar`, `EA-Managed calendar (owner copy)` | [Google OAuth app](#google-oauth-app), [Google Drive](#google-drive), [The EA-Managed calendar](#the-ea-managed-calendar) |
| `auth: scheduled-send-hmac.key`, `owner trust: scheduled-send key` | [The deferred-send signing key](#the-deferred-send-signing-key) |
| `native accounts*`, `the Tacitus app`, `auth: graph and google tokens` | [macos-native-accounts.md](macos-native-accounts.md) (a Mac on the native backend) |
| `install overlay: rendered`, `install overlay: in the lanes' tree` | [The install overlay](#the-install-overlay) |
| `systemd`, `service: <unit>`, `hardening: *` | [Services](#services), [Hardening](#hardening) |
| `owner trust: *` | [Hardening](#hardening) (`owner_trust.py seed`) |
| `crontab`, `crontab: health check`, `crontab.master` | [Cron schedule](#cron-schedule) |
| `remote LLM (optional)`, `phone push (optional)`, `deck builder` | [Optional features](#optional-features), [Phone push](#phone-push) |

### Expected misses on a new install

`docs/install-testing.md` lists the names an install with no accounts produces. The
install smoke test names them with `--expect-missing`: `ea-bot: Claude login` (no
`/login` yet; with Codex alone the name is `ea-bot: a model to answer with`), `auth: msal_token_cache.json` (no Graph sign-in yet), and
`EA-Managed calendar` (a FAIL on `assistant` and `collaborator`, a WARN on `reviewer`).
Other names a bare machine can print: `ea-bot: .local/bin/claude` (the download did not
finish), `ea-bot user`, `owner in group ea`, `dir: ~/.ea/<name>`,
`profile: name and email`, `~/.ea/.env`, `env: <KEY>`, `secret: <KEY>`,
`service: <unit>`, `crontab`. What the smoke test leaves as a WARN (systemd absent in a
container, `crontab.master`, the optional `EA_*` settings, the Google tokens, the deck
builder) is the normal state of a new install.

### Common failures

- **The bot does not respond**: `systemctl status ea-chat-bot` and
  `journalctl -u ea-chat-bot -n 50`. Usual causes: a wrong channel id or
  owner id, an expired token, a stream the bot is not subscribed to.
- **Graph errors**: the token may be expired; sign in again from the
  chat (say `connect Outlook`, then tap Sign in on its card;
  docs/AUTHENTICATION.md, "Signing in again from the chat"), or in a
  terminal (`python3 preprocessor/graph_client.py`), or re-run
  `python3 scripts/install/user_init.py --phase auth`. With the Graph
  gate on, sign in again as the gate at the computer
  (`sudo bash deploy/enable-graph-gate.sh --sign-in`), or with `connect
  Outlook` where root turned the gate's sign-in from the chat on
  (docs/AUTHENTICATION.md, "Signing in again from the chat").
- **Google "No credentials"**: `python3 preprocessor/google_calendar_client.py --setup`
  for the account named.
- **A connector fails**: `claude mcp list` as ea-bot names it; enable
  it again in claude.ai Settings > Connectors for the account ea-bot
  logs in with ([Claude Code connectors](#claude-code-connectors)).
- **Cron jobs do not run**: `crontab -l`; paths must be absolute; the
  logs are `~/.ea-private/logs/` (the owner's jobs) and `~/.ea/logs/`
  (the EA's own). The bare `python3` lines need the venv on PATH
  ([The venv on the cron PATH](#the-venv-on-the-cron-path)).
- **Write-tool "Permission denied" on repo files as ea-bot**: correct;
  the source is read-only for ea-bot. Edit as yourself in the checkout,
  never by relaxing the deployed copy.
- **A `-p` lane exits silently with no output**: see
  [Trust state in .claude.json](#trust-state-in-claudejson).
- **The Claude login fails or has expired** (the doctor's `ea-bot: Claude
  login`, the sentinel's `ea_bot_login` alert on the health channel (on
  the web chat while debug mode is off, the status light's "Claude sign-in
  needs you"), or
  a chat reply that says the assistant "is offline"; the CLI answers a run
  with no login with "Not logged in" and exit 0, so nothing else fails):
  from the web chat, except on a Mac, say `connect Claude`
  ([When the Claude sign-in ends](#when-the-claude-sign-in-ends)). At the
  computer, in a terminal, the step is the one that the reply, the
  sentinel and the doctor name. On Linux: `cd / && sudo -u ea-bot env
  HOME=/home/ea-bot /home/ea-bot/.local/bin/claude auth login`. In Docker:
  `docker compose run --rm agent claude auth login`. On a Mac: `bash
  scripts/install/ea-bot-token.sh`. That script makes a long-lived token
  (`claude setup-token`), stores it as ea-bot and proves it with one short
  call. The token lasts a year; run the script again before the year ends
  (`docs/macos-claude-binary.md`). It works on Linux too. A stored token
  the server refuses reads as logged in to `claude auth status` and fails
  every run with a 401: the bot's reply and the sentinel name it from the
  first one, and the sentinel says so once a day until you sign in again,
  from the chat or at the computer, or until a run answers. Your own Claude
  Code's login is separate:
  `claude auth login`, or in Docker `docker compose run --rm owner claude
  auth login`. Where that Claude sorts your mail, the sentinel's
  `owner_claude_login` and the status light say when Anthropic turned its
  last run away. After a sign-in at the computer, both change once mail is
  sorted again. On a Mac a new sign-in does not help there, so both name Codex
  or `user_init.py --phase sorting`, which turns sorting off.
- **The Codex sign-in has ended** (the doctor's `ea-bot: Codex login` or
  `your Codex login`, the sentinel's `ea_bot_codex_login` or
  `owner_codex_login`, or the status light's "Codex sign-in needs you"):
  say `connect Codex` in the chat ([When a Codex sign-in
  ends](#when-a-codex-sign-in-ends)), or run the command that the doctor
  prints, in a terminal. Both show a link and a code to type there. ea-bot
  and your own account sign in separately; the row names the one that is
  signed out, and the card repairs each one that is. In Docker it repairs
  ea-bot's alone, and the doctor names the command for yours.
- **Microsoft says "Need admin approval"** (`AADSTS65001`: no consent
  for the app; `AADSTS90094`: the permissions need an administrator):
  your tenant lets only its administrators grant the EA's Graph
  permissions. Send `docs/it-request.md` to your IT group; it names the
  app, the permissions and the consent they grant. Sign in again when
  they answer ([Microsoft Graph app registration](#microsoft-graph-app-registration)).
- **pip refuses to install** with "externally-managed-environment" (PEP
  668: Debian, Ubuntu, Homebrew): `install.sh` and `scripts/install/setup.sh` pass
  `--break-system-packages` only to an interpreter marked that way, so
  this means pip ran from another `python3`; run `./install.sh` again, or
  name the interpreter with `EA_PYTHON=/path/to/python3 ./install.sh`.
- **pip fails building a package** on a Python newer than 3.14: the
  requirements publish wheels for 3.10 to 3.14 (`ortools` is the last to
  catch up). `install.sh` picks the first interpreter in that range and
  names one that is too new; install Python 3.12 (or 3.13) and run it
  again, or point `EA_PYTHON` at it.
- **No sudo rights**: the service account, hardening and mediation steps
  run as root (`scripts/install/setup-ea-user.sh`, `deploy/harden-permissions.sh`,
  `deploy/enable-mail-mediation.sh`), and `install.sh --check` reports
  whether you can. An account that cannot `sudo` cannot install the EA on
  that machine: ask its administrator to run those steps, or to add you
  to the `sudo` group (`wheel` on some distributions, `admin` on macOS).
  There is no install without the ea-bot user.
- **`scripts/install/setup.sh` printed "No Graph sign-in yet. Sign in yourself"**: it ran
  with no terminal (Claude Code, a pipe), so it did not try the sign-in.
  Run the command it printed yourself, in Claude Code with a `!` in front
  or in a terminal: `python3 preprocessor/graph_client.py` (with
  `--align --write` for the confidential client). "no GRAPH_CLIENT_ID"
  means the app registration is not in `~/.ea/.env` yet: run the `auth`
  phase of `scripts/install/user_init.py` first. "Graph token expired and no refresh
  token available" from an older `scripts/install/setup.sh` is the same thing: no
  sign-in yet.

### Python packages in three places

On a PEP 668 system Python (Ubuntu 24.04 and later), the bot, the cron
jobs, and the Claude subprocesses each resolve `python3` to a
different interpreter. Because of this, the requirements go in three
places, plus a plugin venv:

```bash
# 1. your project venv, used by the bot's own Python (with the chat on
#    Slack, add -r $HOME/ea-system/requirements-slack.txt: only the bot
#    imports Slack's client)
python3 -m venv $HOME/ea-system/.venv
$HOME/ea-system/.venv/bin/pip install -r $HOME/ea-system/requirements.txt

# 2. ea-bot's project venv, used by ea-bot subprocesses (run-agent.sh puts
#    $SCRIPT_DIR/.venv/bin first on PATH). Run this as yourself, with no
#    sudo. ea-bot can rearrange its own home at any moment, so nothing there
#    is run: the venv is built and filled in a folder of yours, then copied
#    in as files, into the folder the step stands in once that folder is
#    seen to be yours alone to write. The scripts in the venv's bin name the
#    folder they were made in, so only its python goes along (use
#    `python3 -m pip`, `python3 -m playwright`).
(
  py=/usr/bin/python3   # on a Mac: Homebrew's python3.10 to 3.14, such as
                        # /opt/homebrew/bin/python3.12, and /Users/ea-bot below
  umask 022             # ea-bot reads the venv; nobody but you writes it
  cd / || exit 1        # `python3 -m` runs what it finds in the current folder
  made=$(mktemp -d) || exit 1
  trap 'rm -rf "$made"' EXIT
  "$py" -m venv "$made/venv" || exit 1
  "$made/venv/bin/python3" -m pip install -r "$HOME/ea-system/requirements.txt" || exit 1
  find "$made/venv/bin" -type f ! -name 'python*' -delete || exit 1
  cd -P /home/ea-bot/ea-system || exit 1
  if [ "$(pwd -P)" != /home/ea-bot/ea-system ] || [ ! -O . ] \
      || [ -n "$(find . -maxdepth 0 \( -perm -020 -o -perm -002 \))" ]; then
    echo "stop: the copy of the code is not a folder that is yours alone to write" >&2; exit 1
  fi
  rm -rf ./.venv.new ./.venv.old && cp -RPp "$made/venv" ./.venv.new || exit 1
  if [ -e ./.venv ] || [ -L ./.venv ]; then mv ./.venv ./.venv.old || exit 1; fi
  mv ./.venv.new ./.venv && rm -rf ./.venv.old
)

# 3. user-site for both users: the post-draft hook and claude's bash
#    subshells call bare `python3`, which is /usr/bin/python3 and looks in
#    $HOME/.local/lib/pythonX.Y/site-packages. poll_filler.py, fetch_url.py,
#    email_to_pdf.py and the Playwright adapters run here, so playwright
#    lands here too, and its browser binary once per user (it lives in
#    ~/.cache/ms-playwright/ and is found by $HOME, not by import path).
python3                         -m pip install --user --break-system-packages -r $HOME/ea-system/requirements.txt
sudo -u ea-bot /usr/bin/python3 -m pip install --user --break-system-packages -r /home/ea-bot/ea-system/requirements.txt
$HOME/.local/bin/playwright install chromium
sudo -u ea-bot env HOME=/home/ea-bot /home/ea-bot/.local/bin/playwright install chromium

# 4. ea-bot's plugin venv, used by run-plugin.sh for plugins with extra
#    dependencies; ea-bot's own, so plugins can write ~/.cache and ~/.ea/auth
sudo -u ea-bot /usr/bin/python3 -m venv /home/ea-bot/.local/venv
sudo -u ea-bot /home/ea-bot/.local/venv/bin/pip install playwright requests \
    google-api-python-client google-auth google-auth-oauthlib google-auth-httplib2
sudo -u ea-bot env HOME=/home/ea-bot /home/ea-bot/.local/venv/bin/playwright install chromium
```

On a distribution newer than Playwright's support list (Ubuntu 26.04
with Playwright 1.60, which stops at 24.04), prefix each
`playwright install` with
`PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64` to fetch the newest
supported build. A `pip install --user` as ea-bot fails under PEP 668
with `externally-managed-environment`. The installer does not run one.

### Trust state in .claude.json

The interactive login `sudo -u ea-bot env HOME=/home/ea-bot claude`
rewrites `/home/ea-bot/.claude.json`. It replaces the `projects` dict
with an entry for the directory it was launched from. The bot runs claude
with `cwd=/home/ea-bot/ea-system`. The scheduling and reply lanes run
from `~/.local/state/ea-lanes/<lane>`. When those paths are not listed in
`projects` with `hasTrustDialogAccepted: true`, claude treats them as
untrusted. It then asks for permission to read `~/.ea/config/*`. In `-p`
mode, it gets no answer and exits silently. After the login, restore
trust as ea-bot, or edit the file as root:

```python
import json, copy
p = '/home/ea-bot/.claude.json'
d = json.load(open(p))
d.setdefault('projects', {})
trust = {'hasTrustDialogAccepted': True, 'projectOnboardingSeenCount': 1}
for path in ('/home/ea-bot', '/home/ea-bot/ea-system', '/home/ea-bot/.ea',
             '/home/ea-bot/.local/state/ea-lanes/scheduling',
             '/home/ea-bot/.local/state/ea-lanes/reply'):
    d['projects'].setdefault(path, {}).update(copy.deepcopy(trust))
json.dump(d, open(p, 'w'), indent=2)
```

The doctor's `resident trust` check reports the trust state.
