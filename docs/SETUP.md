# EA System Reference

Install with `./install.sh`: it installs Claude Code, clones this
repository, installs the Python packages and opens Claude Code on
`/setup`. The `/setup` skill (`.claude/skills/setup/SKILL.md`) asks the
questions, one at a time, and runs every command; it offers the
[setup page in a browser](#setup-in-the-browser) first. It stops only
for what needs you: on Linux, a fresh `assistant` install with the
[web chat](#web-chat) comes to seven steps of yours, which INSTALL.md
"[Your steps](INSTALL.md#your-steps)" lists. This file is what to
read when a step needs background: the appendices below are named, not
numbered, and the skill and the doctor's fix texts point into them by
name.

- [Prerequisites](#prerequisites)
- [Choose a mode](#choose-a-mode)
- [Setup in the browser](#setup-in-the-browser)
- [Microsoft Graph app registration](#microsoft-graph-app-registration)
- [Google OAuth app](#google-oauth-app)
- [Web chat](#web-chat)
- [Slack](#slack)
- [The service account](#the-service-account)
- [Claude or Codex](#claude-or-codex)
- [Services](#services)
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

- **Claude Code** with a Max or Pro subscription. The agents use your
  quota; `ea-bot` (the service account) logs in with its own copy.
- **Optional: Codex**, the Codex CLI signed in to a ChatGPT plan, on
  Linux. With it on the machine, setup asks once whether Claude or Codex
  does the work ([Claude or Codex](#claude-or-codex)).
- **Python 3.10+** (`python3 --version`); 3.12+ on Ubuntu 24.04 and
  later, where the system Python is PEP 668 managed (see
  [Python packages in three places](#python-packages-in-three-places)).
- **A Microsoft 365 / Outlook account** and an app registration for the
  EA in that tenant ([Microsoft Graph app registration](#microsoft-graph-app-registration)).
- **An always-on machine**: Linux (a server, a NUC) or macOS. WSL2 is
  untested. The cron jobs and, in the `assistant` and `collaborator`
  modes, the chat bot run there.
- **For `assistant` and `collaborator`**: Tailscale on this machine and on your phone for
  the [web chat](#web-chat) (recommended); or a Slack workspace where
  you can install an app.
- **Optional**: one or more Google accounts for calendar merging and the
  EA-Managed rules calendar; a Gmail account the EA may draft from.
- **pip packages**: `pip install -r requirements.txt`, and for a Slack
  chat `-r requirements-slack.txt` too ([Slack](#slack)). Playwright
  (`pip install playwright && playwright install chromium`) is needed only
  by form-filling plugins; on Ubuntu or Debian Chromium also wants
  `libnspr4 libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2
  libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1
  libasound2`.

## Choose a mode

Three modes, set as `"profile"` in `~/.ea/config/ea-config.json` and
asked first by `/setup`. Every lane reads it: `scripts/install/setup.sh`
installs the cron lines and services for it, `run-agent.sh` delivers
reports where it says, the launchers add the drafting deny list when
drafting is off, the bot opens rooms only where the mode has them, and
`ea-doctor.py` checks only what it needs.
`python3 preprocessor/ea_config.py features --profile <name>` prints what
a mode turns on.

| mode | what you get |
|---|---|
| `reviewer` | No chat. Outlook triage, the ledger, drafts in your voice left in your mailbox, meeting times proposed as text in the report (no holds and no events: the bot that places a staged hold is part of the chat platform), reports as files in `~/.ea/state/reports/<agent>-latest.md` on the schedule you pick, sent by phone push when one is configured. You work with the EA in the Claude Code shell (`scripts/ea-bot-shell.sh`) and send every draft from Outlook yourself. |
| `assistant` (default) | One chat (the web chat the bot serves, recommended and self-hosted; or Slack): the EA channel, the direct message with the Send and Create buttons, scheduling and digests in the same app, the resident session, plugins. No project rooms: a request for one gets an answer that rooms come with `collaborator`. |
| `collaborator` | `assistant` plus project rooms (`#ea-<project>`, one specialist session each), session rooms (`#tmp-<id8>`), the room picker, and a room opened by itself for each project the EA registers. |

The flags behind each mode (`PROFILE_FEATURES` in
`preprocessor/ea_config.py`; the `chat` flag means any chat front end):

| mode | chat | buttons | drafting | resident | rooms | plugins |
|---|---|---|---|---|---|---|
| `reviewer` | no | no | yes | no | no | no |
| `assistant` | yes | yes | yes | yes | no | yes |
| `collaborator` | yes | yes | yes | yes | yes | yes |

Without a chat platform there are no confirmation cards, and the send
verbs need a card's token, so a `reviewer` install cannot send mail or
create a real calendar event by construction.

**Drafting.** `"drafting": false` in `ea-config.json` turns drafting off
in any mode: every launcher (`run-agent.sh`, `run-plugin.sh`, the ea-bot
shell, the resident pane and the chat bot, which reads it when it
starts) adds `scripts/disallowed-tools.no-drafting.txt` to its deny
list, so the EA reads, tracks and reports and writes nothing to the
mailbox. Only a literal `false` turns it off.

**Your copy of the switches.** `ea-config.json` belongs to the assistant's
user, which can write it. So the switches there that open a gate
(drafting, guestless events, the closure hill climb, the admissions
filter) have a second copy that is yours alone,
`~/.ea-private/policy.json`, and the parts of Tacitus that run as you
take a switch as on only when both copies say on. Turning a
switch off in `ea-config.json` works as before; turning one on needs your
copy too: `python3 /opt/ea-system/preprocessor/policy_switches.py set
<switch> on` (as yourself; it turns both copies on). Your copy is made
from `ea-config.json` the first time it is needed, and setup records an
answer that turns a switch on in it. `policy_switches.py show` lists
both copies and what applies.

**When reports come.** `"reports": {"schedule": ...}` sets the cron lines
of the report agents (the morning briefing, the afternoon catch-up and
the weekly audit): `weekdays` (the default), `daily`, or `none`, which
leaves them to a run by hand. Setup asks it for a reviewer;
`./scripts/install/setup.sh --reports <value> --install-cron` records it
and writes the lines. A report at any time:
`./run-agent.sh morning-briefing --now`. The doctor's `reports` row says
which schedule the install has.

**Changing modes.** Between `assistant` and `collaborator` only the
rooms change, and the bot reads the mode on each room request:
`python3 preprocessor/ea_config.py set-profile collaborator` (or
`set-profile assistant`) is the whole switch. Rooms opened earlier stay
where they are. To add or drop the chat, run
`./scripts/install/setup.sh --profile <mode> --install-cron`; for a chat,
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
On a yes it runs `scripts/install/setup.sh` with `--acknowledged`, which
records the date as `"acknowledged": {"responsibility": "YYYY-MM-DD"}`
in `ea-config.json`, once. `ea-doctor.py` warns while that value is
missing. An install made by hand records it the same way:
`./scripts/install/setup.sh --profile <name> --acknowledged`.

The defaults in the code: an `ea-config.json` with no `"profile"` (and
`scripts/install/setup.sh` with no `--profile`) means `assistant`, and
an absent `chat` block means Slack, so an older Slack install with no
block keeps Slack. The template's `chat` block names the web chat
(`"frontend": "web"`), so a new install that copies it runs the web chat
until it chooses Slack; setup copies a template only where no file is
there yet.
The `chat` phase of `scripts/install/user_init.py` (and `--chat web` or
`slack`) offers the platform the install already chose, else the web
chat, and a Slack choice writes `"frontend": "slack"` over the
template's block. The `/setup` skill always records the mode and the
chat platform you choose, so the chat default does not apply to an
install it makes.

### Phone push

Optional, for `reviewer`. With no chat channel, a report
is a file in `~/.ea/state/reports/`. To see it on your phone, install the
ntfy app, choose a long random topic name, and write the owner-private
`~/.ea-private/push.json` (mode 600; `scripts/install/user_init.py --phase push` writes
it too):

```json
{"ntfy_url": "https://ntfy.sh", "topic": "<a long random name>"}
```

Each report then sends a push with its name only. Add
`"include_text": true` to send the report text too (it then sits on the
ntfy server), `"click": "<URL>"` to open a page from the push, and
`NTFY_TOKEN=` in `~/.ea-private/secrets.env` for a protected topic.
`python3 preprocessor/push_notify.py test` sends one push. The file is
owner-private on purpose: `ea-config.json` is the EA's own space, and the
EA must not choose where report text goes.

## Setup in the browser

The install questions also come as a page you answer on a phone or a
laptop, the first option `/setup` offers:

```bash
python3 scripts/install/setup_web.py                    # this machine only
python3 scripts/install/setup_web.py --bind "$(tailscale ip -4)"   # your tailnet
```

Open the address it prints, with its `#t=` token (a new one each run).
From a laptop over SSH, `ssh -L 8480:127.0.0.1:8480 <host>` and the
default bind work too. The page asks the mode and the notice, then
every phase of `scripts/install/user_init.py` that writes config, one per
screen, with the same checks and the same files as `user_init.py
--answers`; the definitions are one list, `scripts/install/setup_questions.py`.
Every screen, question and remaining step says why it is asked and how
the answer helps (`WHY` and `PHASE_WHY` there, the `why` of each step in
`setup_web.next_steps`); the terminal and `/setup` give the same reasons.
It signs in to nothing and runs no root step: its last screen runs the
doctor and lists, word for word, the commands that are left (`setup.sh`,
the sign-ins, the service account, the overlay, the hardening, the cron
lines). Run it before `scripts/install/setup-ea-user.sh`, as you would
the `user_init.py` phases: after that script `~/.ea` belongs to ea-bot.
It binds only a loopback or a Tailscale address, stops on Done or after
an hour without a request, and puts the client secret and the chat
tokens in `~/.ea-private/secrets.env`. [docs/setup-web.md](setup-web.md)
is the design.

## Microsoft Graph app registration

The Graph API gives the EA Outlook mail and calendar. Both auth paths
need an app registration in your Microsoft 365 tenant, and most people
cannot create one themselves: `docs/it-request.md` is the packet to
send your IT group. It asks for the application (client) id, the tenant
id, a client secret, the delegated permissions the EA calls, admin
consent, and says the EA works with public client flows off, as most
university tenants set them. `docs/AUTHENTICATION.md` covers token
lifetimes and failure modes. Without any registration, an owner-side
plugin can supply tokens from another source (`docs/plugins.md`): the
published one is
[outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth),
which saves the token Outlook on the web holds for your own signed-in
session (Option C below). Once the project publishes its own app, an
install signs in with no registration at all (Option D below).

### Option A: confidential client

The auth-code flow with a client secret. This is what an IT-provisioned
registration supports when "Allow public client flows" is off. The
registration needs a **Web** platform redirect URI equal to
`GRAPH_REDIRECT_URI` below. Non-secret settings go in `~/.ea/.env`, the
secret in `~/.ea-private/secrets.env` (mode 600):

```bash
# ~/.ea/.env
GRAPH_AUTH_METHOD=confidential
GRAPH_CLIENT_ID=<application-client-id>
GRAPH_AUTHORITY=https://login.microsoftonline.com/<tenant-id>
GRAPH_REDIRECT_URI=http://localhost:8400/callback

# ~/.ea-private/secrets.env
GRAPH_CLIENT_SECRET=<client-secret-value>
```

`python3 scripts/install/user_init.py --phase auth` asks for these values, writes both
files and runs the sign-in. By hand: `python3 preprocessor/graph_client.py`
opens a browser and catches the redirect locally. Then align the
requested scopes to what the app grants:

```bash
python3 preprocessor/graph_client.py --align --write   # sign in, then write the scopes the app grants to ~/.ea/.env
```

The cached refresh token renews silently; no cron and no manual refresh.

### Option B: MSAL public client

When the tenant allows public client flows. Two keys in `~/.ea/.env`:
`GRAPH_CLIENT_ID` and `GRAPH_AUTH_METHOD=device_code` (or `interactive`
for a browser sign-in, which needs a public-client redirect URI on the
registration). `python3 scripts/install/user_init.py --phase auth` writes them and signs
in; by hand, write the two lines and run
`python3 preprocessor/graph_client.py`. A tenant that blocks third-party
apps answers AADSTS1001010 or AADSTS65002; then Option A is the path.

### Option C: no registration (outlook-web-auth)

When IT will not register an app. The owner plugin
[outlook-web-auth](https://github.com/arpg/tacitus-plugin-outlook-web-auth)
opens Outlook on the web in a headless browser with your own signed-in
session every 30 minutes and saves the token Outlook holds, so the EA
reads your mail and calendar with no app registration. It does not get
around sign-in or multi-factor authentication, but it gives the EA access
your IT group did not register an app for: use it only where your
organization's rules allow it, and keep the IT request open as the
lasting path. As the owner, from the checkout:

1. Playwright and Chromium in the Python that runs `ea-plugin.py`: when
   `python3 -c "import playwright"` fails, step 3 of "Python packages in
   three places" (your user site and `playwright install chromium`; on
   Linux also the Chromium libraries under "Prerequisites").
2. `python3 scripts/ea-plugin.py install git:https://github.com/arpg/tacitus-plugin-outlook-web-auth.git@v1.0.0`
   prints the capabilities and stops, since an owner plugin always asks
   for consent; read them, then run it again with `--accept-capabilities`.
3. The first sign-in opens a visible browser on this machine:
   `EA_CORE_DIR="$PWD" python3 ~/.ea-private/plugins/outlook-web-auth/outlook_web.py login`,
   then `... outlook_web.py check` must report a token.
4. The harvest goes in your crontab, beside the lines already there:
   ```bash
   crontab -l 2>/dev/null | grep -qF 'run-owner outlook-web-auth harvest' || \
     { crontab -l 2>/dev/null; python3 scripts/ea-plugin.py cron-lines | grep -F 'run-owner outlook-web-auth harvest'; } | crontab -
   ```

The sign-in cookies last about 90 days; the harvest alerts in the EA
channel a week before, and `outlook_web.py login` renews them. The
plugin's README has the token lifetimes and the recovery steps.

### Option D: no registration (the published app)

The Tacitus project registers one multitenant Entra app, a public client
with no secret, and every install can sign in through it
([published-oauth-apps.md](published-oauth-apps.md) is the design). It
works once `PUBLISHED_GRAPH_CLIENT_ID` in `preprocessor/published_apps.py`
holds the app's id; until the project registers it, the id is empty and
this option does not appear.

1. Your institution's IT consents to the app once, for everyone:
   [it-request.md](it-request.md), "No registration: consent to the
   Tacitus app", is the paragraph to send them, with the link
   `python3 preprocessor/published_apps.py admin-consent-url` prints.
2. `python3 scripts/install/user_init.py --phase auth`, choice 0
   (`published`, the default). It clears `GRAPH_CLIENT_ID`, `GRAPH_AUTH_METHOD`,
   `GRAPH_AUTHORITY` and `GRAPH_SCOPES` in `~/.ea/.env`, writes the least
   `GRAPH_SCOPES` your mode needs into `~/.ea-private/secrets.env`
   (the only place the published sign-in reads it, with
   `GRAPH_REDIRECT_URI` and `GRAPH_AUTH_METHOD`), and signs in. By hand:
   leave `GRAPH_CLIENT_ID` unset and run `python3 preprocessor/graph_client.py`.
3. The sign-in opens a browser on this machine and catches the redirect
   on `localhost:8400`. With no browser here (SSH, no display), it prints
   a code to enter in any browser. Where IT blocks that device-code flow,
   set `GRAPH_AUTH_METHOD=interactive` in `~/.ea-private/secrets.env`, connect with
   `ssh -L 8400:localhost:8400 <host>`, and open the printed link on your
   laptop.

`GRAPH_CLIENT_ID` in `~/.ea/.env` always wins over the published app, so
Options A and B work as before. An "AADSTS65001" or "AADSTS90094" answer
means the tenant has not consented yet: step 1. `ea-doctor.py` names the
path in use (`auth: graph sign-in path`).

### Test the Graph sign-in

```bash
python3 preprocessor/graph_actions.py calendar-view --days 1            # reads today's calendar
python3 preprocessor/graph_actions.py list-mail --folder inbox --top 1  # reads the newest message in the inbox
```

The token cache is `~/.ea/auth/msal_token_cache.json`. A torn file is
recovered on load (the client keeps its first JSON object).

## Your accounts

The mail step opens on a list of the accounts this computer already
knows, and the person ticks theirs instead of saying where their mail is
or typing an address. `scripts/install/setup_accounts.py` makes the list
(the terminal, the setup page and `/setup` all read it; run it alone to
see it). It reads, and changes nothing:

- what an earlier setup recorded, the work address and the Gmail
  accounts in `user-profile.json`;
- the sign-ins: the Microsoft account in `auth/msal_token_cache.json`, and
  each address with a Gmail or Google Calendar token;
- on Linux, GNOME Online Accounts (Settings > Online Accounts) and
  Thunderbird's identities; on a Mac, the accounts in Mail and the
  calendar accounts in Calendar.

On a Mac, macOS asks before a program reads Mail or Calendar. Setup reads
them only where the permission is already given; "Look in this Mac's Mail
and Calendar" on the page (`mac` typed at the terminal's question,
`setup_accounts.py --ask-mac` alone) lets macOS ask, on the Mac's screen,
naming the app setup runs in, which then keeps the permission. Setup says
which app and why before macOS asks (the app is found from
`TERM_PROGRAM`; an app it does not know is "the app you run setup in,
usually Terminal"), and once macOS was asked, the list and the page's last
steps say where to remove it: System Settings, Privacy & Security,
Automation (Mail, under that app) and Calendars (that app). Mail is never
opened by setup: open it first for its accounts.

An Exchange or Microsoft 365 account is Outlook; a Google one is Gmail. A
work address at the organization's own domain is placed by the domain's
MX records: `*.mail.protection.outlook.com` is Microsoft 365, and
`aspmx.l.google.com` or `*.google.com` is Google Workspace. Setup sends
one DNS query for that MX record to the resolver in `/etc/resolv.conf`,
carrying only the domain name, with a two-second limit; when every record
names one service, the address is offered once, in that kind, and its row
says where that came from and how to add the other kind. A mail filter in
front of the domain, a mixed answer, an error, no network or no resolver
leave the address offered both ways. `EA_SETUP_MX=off` skips the query. An account
only the Mac's own Mail and Calendar read (iCloud, another mail server) is
listed as "This Mac's Mail and Calendar" and cannot be picked until the
assistant reads mail through them
([macos-native-accounts.md](macos-native-accounts.md)). Not listed? Add it
as `kind:address`. A service that is neither: ask in Discussions.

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
accounts list (an answers file may still say `"mail-source": "gmail"` and
`gmail-account`). Setup then asks no
Microsoft question and writes the choice twice: `mail` and `calendar` in
`~/.ea/config/ea-config.json` (the assistant's own copy) and
`~/.ea-private/accounts.json` (the copy intake, the ledger sync and the
bot read; the assistant cannot change it). Mail comes from the Gmail
account (`mail.backend` `gmail`), the calendar view from the same
account's Google calendar (`calendar.backend` `google`), and no one
else's free/busy is read (`availability.provider` `none`: the people you
invite pick from the times offered).

The sign-ins, after the Google OAuth app below (turn on the Gmail API as
well as the Calendar API). From the chat, with no terminal, say `connect
Gmail you@gmail.com` and `connect Google Calendar you@gmail.com`: the bot
posts a link for each, and you paste back the address the browser lands
on ([Signing in from the chat](#signing-in-from-the-chat)). In a
terminal, setup prints them with your address, and with `--labels` when
you allowed label changes (below):

```bash
python3 preprocessor/gmail_client.py --setup --email you@gmail.com --labels
python3 preprocessor/google_calendar_client.py --setup
```

A Gmail sign-in from the chat asks for no label changes unless you say so:
`connect Gmail you@gmail.com with labels` asks for them on the same Google
screen. Why: the tagger, the admissions filter and the list digests need
them, and a person with no terminal has no other way to allow them. It
asks only where the Google client may ask for them and the account has no
Gmail sign-in yet; an account signed in without them is never widened from
the chat (use the terminal command below). A sign-in again from the chat
asks for them only when the account's sign-in allows them already.

`python3 preprocessor/accounts.py show` prints both copies and what an
owner process reads; `accounts.py set --mail gmail --mail-account <address>`
writes the owner's copy by hand. The doctor checks both sign-ins and names
any difference between the two copies. What Gmail cannot give (To Do
lists, Teams chats, a message's change time) is in the docstring of
`preprocessor/gmail_backend.py`.

The mail tagger, the list digests, the admissions filter, the
writing-style refresh and the sent index read the same Gmail account.
Three of them change labels: the tagger's categories become Gmail labels
of the same names, an applicant's mail moves to the label
`admissions-inquiries`, and a posted digest leaves the inbox. Changing
labels needs one more Google permission, `gmail.modify`.

**Label changes at the first sign-in.** A new Gmail install answers one
more question, `gmail-labels` ("Let the assistant change your Gmail
labels?", yes by default). A yes puts `--labels` on the Gmail sign-in,
and Google asks for label changes on the same screen as the rest. A no
leaves it off. You can also untick it on Google's screen: the sign-in
then saves the other permissions and prints the command for later.

What `gmail.modify` allows: adding and removing labels on your messages
(the tagger's labels, the admissions label, the read flag, taking a
message out of the inbox) and making labels. Google's scope would also
allow moving a message to Trash; no Tacitus command does that, and none
deletes mail. Nothing else changes. The token stays in the owner-private
auth directory, which the assistant's own user cannot read, and every
send still waits for your click on Send (docs/security-model.md, "Gmail label
changes").

Setup asks the question only when the Google client may ask for the
scope. Through your own Google Cloud client (this section's path today)
it always does. Through the Tacitus desktop client it waits until Google
approves `gmail.modify` for that client
(`GMAIL_LABELS_AT_NEW_SIGN_IN` in `preprocessor/published_apps.py`);
`python3 preprocessor/published_apps.py gmail-labels` says which applies.
An install that has already signed in to Gmail is never asked again,
and a sign-in again keeps what its token has. To allow label changes
later:

```bash
python3 preprocessor/gmail_client.py setup --email you@gmail.com --labels
```

Without it the three read your mail and change nothing, and the doctor
shows one informational line, `auth: gmail label changes`, with the
command.

## Google OAuth app

Each install needs its own Google Cloud project; the EA reads your
Google calendars with it, reads Google Docs and Drive files once a Drive
account signs in ([Google Drive](#google-drive)) and, when a Gmail
account is configured, drafts there. Once the project publishes its desktop client
(`PUBLISHED_GOOGLE_CLIENT_ID` in `preprocessor/published_apps.py`,
[published-oauth-apps.md](published-oauth-apps.md)), skip steps 1 to 4:
with no `~/.ea/auth/google_client_secret.json`, the sign-in in step 5
uses the published client. A client secret file of your own always wins.

1. At [console.cloud.google.com](https://console.cloud.google.com/)
   create a project (for example "EA Assistant").
2. **Enable the Google Calendar API** (APIs & Services > Library). If the
   EA will draft in Gmail, enable the Gmail API the same way; for Google
   Docs links, the Google Drive API ([Google Drive](#google-drive)).
3. **OAuth consent screen**: External, app name "EA Assistant", your
   email as a test user. Then **publish the app** (OAuth consent screen >
   Publish app) so its status is "In production". In "Testing" status
   Google ends every refresh token after 7 days, and the EA loses
   calendar and Gmail access each week. You are the only user, so
   Google's app review does not apply; at sign-in Google shows an
   "unverified app" screen and you continue through "Advanced". A Google
   Workspace account can choose "Internal" instead, which needs no
   publishing.
4. **Credentials > Create Credentials > OAuth client ID**, application
   type **Desktop app**. Download the JSON and save it as
   `~/.ea/auth/google_client_secret.json`, mode 600.
5. Put the accounts to read in `calendars` of
   `~/.ea/config/scheduling-preferences.json` (the setup command reads
   that file, so the config templates must exist first), then sign in
   once per account and test. From the chat: say `connect Google
   Calendar <account>` for each account and follow the link ([Signing in
   from the chat](#signing-in-from-the-chat)). In a terminal:

   ```bash
   python3 preprocessor/google_calendar_client.py --setup   # one browser sign-in per account in `calendars`
   python3 preprocessor/google_calendar_client.py --test    # reads each account's calendars with its token
   ```

   Each account's token lands in `~/.ea/auth/google_token_<account>.json`,
   from either sign-in.

### Signing in from the chat

The chat sign-in is the default; the terminal ones above stay for an
install with no chat. Say one of these in the chat:

| Say | Signs in | Asks Google for | The token |
|---|---|---|---|
| `connect Google Calendar <account>` | the account's Google calendars | `calendar` (`google_calendar_client.SCOPES`) | `~/.ea/auth/google_token_<account>.json` |
| `connect Gmail <account>` | the account's Gmail | `gmail.send`, `gmail.readonly`, `gmail.compose` (`gmail_client.SCOPES`); `gmail.modify` too only when the account's sign-in allows label changes already, or when you say `connect Gmail <account> with labels` for an account with no Gmail sign-in yet | `~/.ea/auth/google_token_<account>_gmail.json` |
| `connect Google Drive <account>` | the account's Drive, read only | `drive.readonly` | `~/.ea/auth/google_token_<account>_drive.json` |

Why each step:

1. **The bot posts a link.** The EA posts the same one when a read finds
   the sign-in gone (`pending-google-signin.json`). Why: the person may
   have no terminal, and the EA cannot sign anyone in.
2. **Open it on any device and sign in.** Allow the access and leave each
   box ticked. Why: Google gives only what you tick, and the client needs
   each of its own scopes.
3. **Paste the address the browser lands on** (a page that does not load)
   back into the chat. Why: that address holds the one-time code. The
   bot, an owner process, trades it for the token with the PKCE verifier
   it kept owner-private (`preprocessor/google_signin.py`). The code
   reaches no model and works only once.

The token lands in the same file the terminal sign-in writes, owner-only;
the mail mediator uses it on the EA's behalf, and ea-bot never reads it.
The status light's "A calendar cannot be read" offers Connect when a
Google calendar's sign-in is gone.

### Google Drive

**Why:** your mail links to Google Docs, Sheets and Slides that only your
account can open: meeting notes, a draft to review, a shared budget.
`fetch_url.py` has no Google sign-in, so Google answers those links with
HTTP 401, and the EA has to ask you to paste the text. The claude.ai
Drive connector is no way around it when ea-bot logs in with a setup
token, which loads no connector ([Claude Code
connectors](#claude-code-connectors)). `preprocessor/drive_client.py`
reads the files through your own Google client with one scope,
`drive.readonly`: it lists and reads what the account can open, and it
cannot change, share or delete a file.

1. **Turn on the Google Drive API** in the same Google Cloud project
   (APIs & Services > Library > Google Drive API > Enable). Why: without
   it every read answers "the Google Drive API is not enabled".
2. **List the accounts** as `drive_accounts` in
   `~/.ea/config/user-profile.json`: the `drive` phase of
   `scripts/install/user_init.py`, the setup page's Google Drive screen
   and `/setup` section 4 write it. Why: setup signs each listed account
   in, and the doctor's `auth: google drive` row checks each one.
3. **Sign each account in.** Why: the token is what lets the EA open a
   private file. From the chat, with no terminal ([Signing in from the
   chat](#signing-in-from-the-chat)): say `connect Google
   Drive you@gmail.com`. The bot posts a link (the EA posts the same one
   when a read finds no account, through `pending-google-signin.json`);
   open it on any device, sign in, allow the read-only access, and paste
   the address the browser lands on (a page that does not load) back into
   the chat. The bot, an owner process, trades the code in it for the
   token (`preprocessor/google_signin.py`); the code reaches no model and
   works only once. With no chat, in a terminal:

   ```bash
   python3 preprocessor/drive_client.py setup --email you@example.edu   # one browser sign-in; paste the address it lands on
   python3 preprocessor/drive_client.py test                            # each account's name, as Drive reports it
   ```

   The token lands in
   `~/.ea/auth/google_token_<account>_drive.json`, owner-only like the
   other tokens, and the mail mediator uses it on the EA's behalf; ea-bot
   never reads it.

A Google Workspace account (a university's Google, for example) can
answer "Access blocked" or `admin_policy_enforced` at the sign-in: the
Workspace administrator limits which apps may read Drive. Ask them to
trust your OAuth client for Drive (Google Admin console, Security, API
controls, Manage third-party app access: add the app by the client id in
your client JSON and mark it trusted). Until then the EA asks you for a
document's text. A personal Gmail account has no such policy.

The EA's side of it is `docs/ea/web-reading.md`, "Google Docs, Sheets,
Slides and Drive files": `read` for the text, `search` to find a file,
`download` to save one for `doc_text.py`.

### The EA-Managed calendar

The scheduler has no config-based working hours: every day and time rule
is a tokened event on a dedicated Google calendar you can see and drag.
Without this calendar and at least one `wh` event, `propose-meeting`
returns an error rather than guessing hours. It is required on
`assistant` and `collaborator` (the Create button writes there) and
optional on `reviewer`, where the doctor warns instead.

1. In Google Calendar (any authenticated account) create a secondary
   calendar named **EA-Managed**.
2. Copy its id (Settings > "Integrate calendar" > Calendar ID; it ends in
   `@group.calendar.google.com`) into `~/.ea/config/scheduling-preferences.json`:

   ```json
   "ea_managed_calendar": {
     "email": "you@gmail.com",
     "calendar_id": "<calendar-id>@group.calendar.google.com"
   }
   ```

3. Hand the id to the owner side once, as yourself:
   `python3 preprocessor/owner_trust.py seed --calendar`. It writes
   `~/.ea-private/calendars.json` (the calendar id and the account that
   holds it; run it again to add the account to an older file). The
   mediator lets the EA write that
   calendar, and only that one, without a button, and it trusts only this
   owner-private file: the config file above is ea-bot's own, so an owner
   process never takes the id from it. Until the file exists, holds and
   the reconciler's writes are refused, and the doctor says so
   (`EA-Managed calendar (owner copy)`).
4. Seed the standing rules as recurring events on that calendar. The
   leading word of the title is the token; the rest is a label the solver
   echoes back:
   - `wh Working Hours`: recurring weekly, for example Mon-Fri 9:00-17:00.
     Required; slots are proposed only inside `wh` windows.
   - `nm Lunch` (12:00-13:00 daily) or `nm No-meeting Friday` (all-day
     recurring): hard blocks. Optional.
   - `p2 Prefer mornings` (15:00-17:00): a mild penalty. `p1` is a strong
     penalty, `p0` a hard block, `wr` informational. Optional.
5. Colors (optional): green `wh`, red `nm` and `p0`, amber `p1` and
   `p2`, graphite `wr`. After edits in the UI, normalize with
   `python3 preprocessor/google_calendar_client.py recolor-tokens --email you@gmail.com --calendar-id <calendar_id>`.

Two markers complete the vocabulary. An event on any calendar whose title
contains `[note]` is informational: it records when something happens
without blocking scheduling. The calendar protection reconciler (a cron
job) maintains `p0 [auto] <title>` mirrors of standing attendee-less
commitments it finds on the real calendars (a lecture series, a focus
block) so the solver can never offer those slots away. Do not create
`[auto]` events by hand; deleting one is a permanent release, the
intended way to opt a commitment out. To change any rule later, edit the
calendar, never a config file (`docs/SCHEDULING.md`,
`skills/scheduling-rules.md`).

## Web chat

The chat the bot serves itself, and the recommended platform for
`assistant` and `collaborator`: a phone-first web app and a JSON API on a loopback port,
with no chat server and no Docker. You reach it over your tailnet. On a
phone you add it to the Home Screen, where it runs as an app (a PWA). A
phone off the tailnet can pair through a relay that sees only ciphertext
([docs/webchat-relay.md](webchat-relay.md)). The contract and the API
are in [docs/webchat.md](webchat.md), the security rules in
docs/security-model.md "Web chat". The table in
[INSTALL.md](INSTALL.md#choosing-a-chat-platform) compares it with
Slack.

You need Tailscale on this machine and on your phone. If HTTPS is off
for your tailnet, the first `tailscale serve` says how to turn it on.
In Docker the steps differ: a TLS proxy you run takes the place of
`tailscale serve`, Tailscale is optional, and the pairing token is the
sign-in ([docs/docker.md](docker.md#web-chat), Web chat).

1. **The settings.** `/setup` asks for this machine's tailnet name and
   your Tailscale login and writes the chat block into `ea-config.json`
   (`scripts/install/user_init.py --chat web --web-host <name>
   --web-login <login>` does the same). [Hardening](#hardening) copies it
   into `~/.ea-private/chat.json` (mode 600, in the 0700 directory) once
   you type back the frontend, `public_url`, `port`, `tailscale_login`
   and `pair_token_file` (`owner_trust.py seed --chat`; the
   `--chat-public-url`, `--chat-port`, `--chat-tailscale-login` and
   `--chat-pair-token-file` flags give them instead), and refuses a store
   or token file in ea-bot's tree. By hand, as yourself, write the block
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

   The bot serves the web chat only from this owner-private file; a
   block in `ea-config.json`, which the resident can change, never
   serves. The other keys take their defaults: `bind` 127.0.0.1, `port`
   8470, `base_path` `/chat` (docs/webchat.md, Config). Hardening keeps
   a `chat.json` that exists and starts the bot on it. The doctor's
   `web chat:` rows check the settings, the sign-in, the store (its size,
   its messages, the newest one's age), the nightly backup, the push
   subscriptions and the relay.
2. **Publish it on your tailnet**, on an HTTPS port of its own. On
   Linux point tailscale serve at the chat's Unix socket, which the bot
   opens beside its store once it runs (step 3):

   ```bash
   sudo tailscale serve --bg --https=8444 --set-path /chat unix:$HOME/.ea-private/webchat-serve.sock   # Linux: the strong way
   sudo tailscale serve --bg --https=8444 --set-path /chat http://127.0.0.1:8470/chat               # macOS, or before the bot has run
   ```

   The doctor's `web chat: Tailscale sign-in` row prints the first line
   with this install's own path. On the Unix socket the kernel tells the
   bot which process connected, and only the Tailscale daemon counts;
   over loopback TCP the bot can tell only that a socket of tailscaled's
   connected, the weaker mode, which the doctor and the status light name
   until you switch. Switching is the same command with the `unix:`
   target: it replaces the route, and the TCP port keeps serving the
   paired browsers and the relay. Until then the install works as before,
   with the limits below.

   `sudo` is not needed when `tailscale set --operator=<you>` has made
   you this machine's Tailscale operator. The chat needs its own origin:
   one app per origin. A deck or any other page on the chat's origin
   could call the chat as you, so decks stay on 443 and `deck_serve.py`
   refuses a deck on the chat's port. The port in `public_url` must be
   the `--https` port. Tailscale adds your login as a request header,
   which is the sign-in; the bot takes it only on tailscaled's own
   connection (`"trust_tailscale_header": false` turns it off, and
   pairing by token is then the only sign-in). On macOS that connection
   must come from Tailscale running as root: the standalone app from
   tailscale.com, or Homebrew's `tailscaled` started with `sudo brew
   services start tailscale`. The App Store app runs as you, so with it
   every browser, your laptop's too, pairs by token once (step 4), and the
   401 a tailnet device gets before that says so. The header counts only
   for a request from another device of your tailnet, with Tailscale 1.98
   or newer. Over loopback TCP it counts only on a Tailscale release the
   bot lists as safe for that, or once the assistant's account cannot use
   tailscaled's local API (`sudo bash deploy/enable-resident-netpolicy.sh`
   denies it, on Linux and on a Mac); otherwise each browser pairs once
   until you switch to the Unix socket (Linux). The doctor's `web chat:
   Tailscale sign-in` row shows the way in use, the version and the fix.
   Use only this HTTPS proxy form of `tailscale serve`: a raw TCP forward
   (`--tcp`) to the chat's port would let any device on the tailnet send
   the sign-in header.
3. **Start the bot.** On a new install the hardening step starts it. On
   a running install, `sudo systemctl restart ea-chat-bot` makes it read
   the new settings. Then open the `public_url` on your phone and add it
   to the Home Screen.
4. Without Tailscale on the phone, for a browser on the bot's own
   computer, and for every browser on a Mac with the App Store Tailscale
   app, pairing by token works: the bot
   writes a token to `<private dir>/webchat-pair.token` (the
   `pair_token_file` key moves it; mode 0600, at least 16 characters)
   and you enter it once in the app. Replacing the token signs every
   paired browser out and drops their notification subscriptions.
5. For notifications with the app closed, open the channel drawer and
   turn on **Notifications**. On an iPhone or iPad this works only in the
   app added to the Home Screen. A card, a message from the bot in your
   DM, an alert, the morning briefing, the afternoon update and the bot's
   answer in a conversation you wrote in each notify you once; digests,
   notices and progress lines do not, and the briefing and the answers
   wait for the end of your quiet hours (the `notify_push` block in
   [docs/webchat.md](webchat.md#config) turns them off or sends them at
   once). **Settings** in the app's top bar has the same switches under
   Notifications, and a change there counts at once. The bot then sends
   encrypted pushes over
   https to your browser's push service (Google, Apple, Mozilla or
   Microsoft); it needs the `cryptography` package, which the install
   already has. The drawer lists the browsers that get notifications,
   each with a Revoke button.
6. Off the tailnet, a phone reaches the chat through a relay: a key file,
   a `relay` block in the `web` block, and a pairing done once from "Pair
   a phone" in the web chat, on the tailnet or on this machine
   (`http://127.0.0.1:8470/chat/`, no Tailscale needed)
   ([docs/webchat-relay.md](webchat-relay.md), "Owner steps").
7. **Use Tacitus on your other devices.** With Tailscale on the device,
   open the `public_url` there, signed in to your tailnet. Without it,
   in the app on a device already signed in: **Settings**, **Devices**, then
   **A computer**. Open the address it shows on the computer (the hosted
   app, `https://tacitus-ai.github.io/`) and type the code. Then approve
   the computer's six-digit code on the first device. This needs the
   relay (step 6). `"hosted_app"` in the `relay` block names another
   hosted copy, and `""` turns the handoff off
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

With Slack already running, the web chat can mirror it: the bot posts to
both, and you can read and answer in either. The web side never blocks
the Slack side. Keep `"frontend": "slack"` in `~/.ea-private/chat.json`
and add `"shadow": "web"` and the `web` block of step 1 to it:

```json
"shadow": "web",
"web": {
  "public_url": "https://<host>.<tailnet>.ts.net:8444/chat",
  "tailscale_login": "<your Tailscale login, as `tailscale whois` reports it>"
}
```

Then publish the port (step 2) and restart the bot
(`sudo systemctl restart ea-chat-bot`). Each start copies the last week
of Slack history into the web chat's store (`"backfill_days"` in the
`web` block; 0 turns the copy off), so the app opens with your recent
threads. The scheduled reports post to Slack through its webhooks and
stay there: the web chat does not mirror them.

## Slack

Slack is the third-party option. Take it when you already live in Slack
and accept that everything the EA shows you, drafts and quoted mail
included, is stored by Slack under Slack's terms. Create a free workspace of your
own at [slack.com/get-started](https://slack.com/get-started): one channel
and one bot app are all it needs, and your EA conversations, mail data
and approval buttons stay inside it. A shared lab workspace works too
(private channels are invisible to admins who are not members), with the
risk that another member installs an app with scopes that read private
channels. `python3 scripts/install/user_init.py --phase auth` collects the tokens and
channel id once the app exists.

Slack's two Python packages (`slack-bolt`, `slack-sdk`) are in
`requirements-slack.txt`, not in `requirements.txt`, since the web chat
never imports them. Setup's chat question installs them when you pick
Slack, and `install.sh` and `scripts/install/setup.sh` add them on every
run while the chat runs on Slack (the owner's `chat.json`, else the chat
block of `ea-config.json`; `scripts/install/install_plan.py` decides). No
step removes a package. The doctor's `slack: packages` row fails with the
command when one is missing, and the bot then stops with the same line.

### The Slack app

1. [api.slack.com/apps](https://api.slack.com/apps) > **Create New App** >
   **From scratch**; name it (for example "EA Assistant") and pick the
   workspace. Under **Basic Information > Display Information**, upload
   `assets/tacitus-avatar.png` as the **App icon**; Slack has no API for
   it.
2. **OAuth & Permissions** > **Bot Token Scopes**. The bot calls every one
   of these, and the doctor checks them:
   - `channels:history`, `channels:read`: public channels
   - `chat:write`: post messages and confirmation blocks
   - `files:read`, `files:write`: files shared in the EA channel (receipts)
     and uploads (screenshots)
   - `groups:history`, `groups:read`: read and list private channels (the
     EA channel)
   - `groups:write`: create private project channels (`open a channel for
     <project>`), invite you and set their topic; without it those
     commands answer with a line instead of a channel
   - `im:history`, `im:write`: the DM, where confirmation buttons arrive
   - `reactions:write`: the eyes and check reactions on your messages
3. **Install to workspace** and copy the **Bot User OAuth Token**
   (`xoxb-...`).
4. **Socket Mode**: enable it. No request URL is needed anywhere.
5. **Event Subscriptions**: Enable Events on; under "Subscribe to bot
   events" add `message.groups` (private channels) and `message.im` (DMs).
   Without these the bot connects and receives nothing: the log shows
   "Bolt app is running" and no message events.
6. **Interactivity & Shortcuts**: Interactivity on. This enables the
   Send and Cancel buttons.
7. If Slack asks you to reinstall the app after adding scopes or events,
   do so; the bot token may change, so update the secrets file.

### The app-level token

**Basic Information** > **App-Level Tokens** > **Generate Token and
Scopes**: name it `socket-mode`, add the scope `connections:write`,
generate, and copy the `xapp-...` token.

### The private channel

Create a **private** channel (for example `ea-assistant`), invite the bot
(`/invite @EA Assistant`), and copy its **Channel ID** from "View channel
details". Copy your own **member ID** from your profile menu: it is the
owner id, and only that user's clicks count.

### The Slack environment files

`~/.ea/.env` (mode 640, non-secret) takes the ids; `~/.ea-private/secrets.env`
(mode 600, in a 0700 directory) takes the tokens. `.env.example` and
`.env.secrets.example` are the templates.

| Variable | File | Source |
|---|---|---|
| `EA_SLACK_CHANNEL_ID` | `~/.ea/.env` | the channel's id (`C0XXXXXXXXX`) |
| `EA_SLACK_CHANNEL_NAME` | `~/.ea/.env` | the channel's name |
| `EA_SLACK_OWNER_ID` | `~/.ea/.env` | your member id (`UXXXXXXXX`) |
| `SLACK_BOT_TOKEN` | `~/.ea-private/secrets.env` | the Bot User OAuth Token (`xoxb-...`) |
| `SLACK_APP_TOKEN` | `~/.ea-private/secrets.env` | the app-level token (`xapp-...`) |

`EA_SLACK_OWNER_ID` is what makes only you able to click Send. Without
it the bot refuses every button click. The
notifier's webhooks (`slack_webhooks.json`) live in `~/.ea-private/` on a
hardened install; the template is in `config/`.

## The service account

The EA runs its Claude subprocesses as a dedicated `ea-bot` Unix user
that can read the code and the config but cannot change them. This is
Layer 1 of the security model (`docs/security-model.md`), the mechanism that
keeps a prompt-injected EA from tampering with the bot, and it is
mandatory on every host: the bot and `run-agent.sh` refuse to start
without the user, and there is no opt-out variable.

Run `./scripts/install/setup.sh --profile <name>` first, while `~/.ea` is still yours:
it copies the config templates and records the mode. In a terminal it
also runs the Graph and Google sign-ins when their files are there and
asks whether to install the cron lines. With no terminal on its standard
input (Claude Code's Bash tool, a pipe) it is non-interactive by itself:
it signs in nowhere, prints the sign-in command to run by hand, and
saves the cron lines unless `--install-cron` is given. Then, once:

```bash
sudo bash scripts/install/setup-ea-user.sh          # Linux
sudo bash scripts/install/setup-ea-user-macos.sh    # macOS (dscl instead of useradd; /Users/ea-bot)
```

### What the installer does

Both scripts are idempotent and do the same things, in this order:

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
5. Write ea-bot's Claude Code settings and install ea-bot's **own**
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

A narrower rule naming only ea-bot's claude binary and the overlay render
would match only those exact command lines. The bot, `run-agent.sh`, the
ea-bot shell and the doctor start claude as `sudo -u ea-bot env VAR=...
claude`, `scripts/owner-io.sh` runs `sudo -n -u ea-bot sh -c ...` for
every read and write in ea-bot space, and `resident_io` runs
`/usr/bin/python3 -I` as ea-bot; sudo matches `env`, `sh` and `python3`
there, so under the narrow rule every cron lane dies with "a password is
required". Allowing `env` alone would be no narrower, since `env` runs
anything. Your account is already in the `sudo` group, so this is not a
privilege change, and it gives ea-bot nothing: the rule lets you become
the less-privileged user. The Docker image writes the same rule.

### After the installer

1. Log out and back in (or `newgrp ea`) so your shell carries the `ea`
   group. Until then, commands that read ea-bot's group files run through
   `sudo -u <you>`.
2. Log ea-bot's Claude Code in:
   `sudo -u ea-bot env HOME=/home/ea-bot claude`, then `/login`, then
   Ctrl+C. The claude.ai connectors come with that account
   ([Claude Code connectors](#claude-code-connectors)); trigger one tool there so its
   OAuth completes. The doctor checks `ea-bot: Claude login`.
3. When the bot starts, confirm
   `isolation: ENFORCED user=ea-bot home=/... script_dir=/.../ea-system`.
   A startup FATAL about a missing ea-bot user means the installer did
   not complete; run it again rather than touching the check.

## Claude or Codex

**Why:** the EA does its work with one AI, and you pick which. Claude is
always set up: ea-bot's own Claude login ([The service account](#the-service-account))
runs every install. Codex is a second choice for an owner who has the
Codex CLI and a ChatGPT plan.

Setup asks one question after the service account, and only when
`codex` is on your PATH on Linux: Claude or Codex. Without Codex, or on
macOS, it asks nothing and Claude does the work. `install.sh` records
the program setup started on in `~/.local/share/ea-system/harness`, and
the question starts from it. With Codex and no Claude Code (or
`./install.sh --harness codex`), the installer installs no Claude Code
and starts the setup page, which lists the Codex sign-in among the
steps for the terminal. On Codex, you type
`! bash deploy/enable-codex.sh` in Claude Code (in a terminal
when setup runs on the page): it copies your
Codex into ea-bot's space, signs ea-bot in with a link and a code for
any browser, and ends with a probe. Setup then runs
`python3 preprocessor/model_routing.py set-hosted codex`. On Claude it
runs `set-hosted claude`.

The pick is the routing table's one switch, `hosted_default`
([docs/model-routing.md](model-routing.md), "The hosted model: one
switch"). Reading your mail and writing replies stay on Claude whatever
the pick, so an install on Codex keeps its Claude login too. Change it
any time:

- In the web chat: Settings, then Models. The page opens on this one
  choice, "Which AI does the work", and a tap saves it. With only one of
  the two set up, the page names it in place of the choice. Each task's
  own pick, the presets and your own model are under Advanced, closed
  until you open it.
- As the owner: `python3 preprocessor/model_routing.py set-hosted claude|codex`.

A pick saves the switch alone. A task you set apart under Advanced, and
a task on your own model, stay where they are, and the page says so in
one line while you have one.

## Services

Two long-lived services run **as you**, never as ea-bot: the mail
mediator (`preprocessor/mail_mediator.py`) in every mode, and the
chat bot (`ea-chat-bot.py`) on `assistant` and `collaborator`. On Linux each is a system
unit: `deploy/enable-mail-mediation.sh` (which `scripts/install/setup-ea-user.sh` runs)
writes the mediator's, and [Hardening](#hardening)
(`deploy/harden-permissions.sh`) writes the bot's once the chat platform
is configured. `scripts/install/setup.sh` runs as you and writes no unit. On macOS
both are LaunchDaemons ([launchd](#launchd)).

### systemd

The bot is the system unit `/etc/systemd/system/ea-chat-bot.service`,
never a user unit: a user unit runs in your `user@<uid>.service`, which
keeps the supplementary groups it started with, so after the installer
adds you to group `ea` the bot could not read the EA's group-`ea` files
until every session ended. The system unit declares the group itself.
`sudo bash deploy/harden-permissions.sh` writes it when the mode has a
chat platform and no unit exists yet:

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

and the drop-in `ea-chat-bot.service.d/harden.conf` gives it its
`ExecStart` (the interpreter the script found, then
`/opt/ea-system/ea-chat-bot.py`), `WorkingDirectory=/opt/ea-system` and
the owner-private environment files. It enables and starts the unit, and
writes `/etc/sudoers.d/ea-chat-bot` (`systemctl restart
ea-chat-bot.service` only) so the deploy hook can restart the bot. An
existing system unit is kept and gets the drop-in. A user unit
(`~/.config/systemd/user/ea-chat-bot.service`, from an older `scripts/install/setup.sh`)
is reported with the step that retires it, and the script writes no
system unit beside it, since two bots would both take the chat events:
`systemctl --user disable --now ea-chat-bot`, remove the file,
`systemctl --user daemon-reload`, then run the script again.

With an update channel on, the same script also writes
`tacitus-update.service` and `tacitus-update.timer` (hourly, as you, with
the `ea` group) and makes `/opt/ea-system` the updater's release layout
([Updates](#updates)).

`systemctl status ea-chat-bot` should show `active (running)` and
`journalctl -u ea-chat-bot -n 20 --no-pager` the startup line. Do not add
`StandardOutput=append:` lines: the bot has its own `logging.FileHandler`,
and the two together duplicate every line. The doctor lists
`service: ea-chat-bot` (required on `assistant` and `collaborator`) and
`service: ea-mail-mediator`, `service: ea-dashboard` (optional; see
[Project dashboard](#project-dashboard) for its token).

### launchd

macOS has neither systemd nor the hardening script.
`sudo bash deploy/macos/install-services.sh` is both, in every mode:
it seeds `/opt/ea-system` and the owner-private files and installs root
LaunchDaemons that run as you from `/opt/ea-system`, with the environment
loaded by a root-owned launcher from `~/.ea-private/bot.env` and
`secrets.env`: the mail mediator always, and the chat bot only when the
mode has a chat platform. `--status` reports and `--remove` undoes.
Then `sudo bash deploy/enable-mail-mediation.sh` turns mediation on (on
Linux `scripts/install/setup-ea-user.sh` runs it). The one root step,
`sudo bash deploy/apply-host.sh`, runs both in that order, with the
values its one screen confirmed (`--confirmed`), so the seed asks
nothing. On a chat mode, run the services
script after the chat platform is configured: its third step seeds
`~/.ea-private/chat.json` from the `chat` block only when that file is
missing. The design, the
deploy hook and the troubleshooting are in
[docs/macos-services.md](macos-services.md).

## Updates

An install with an update channel installs each new signed release
itself: `scripts/update.py`, run hourly by `tacitus-update.timer` (Linux)
or the `<prefix>.tacitus-update` LaunchDaemon (macOS), as you. It installs
a release only when its tag verifies against `.release-key.pub`, only
when the bot and the cron lanes are idle, and switches back when the
services do not come up healthy. The channel is `update.channel` in
`ea-config.json` (`auto`, `latest`, `stable` or `off`), or the
owner-private `~/.ea-private/update.json`, which outranks it. The root
step that makes the release layout and installs the timer is the
hardening script (`deploy/harden-permissions.sh`, or
`deploy/macos/install-services.sh`). An install with no channel set keeps
deploying from its checkout's post-commit hook. Design, commands and
the steps to turn it on for an existing install:
[docs/updates.md](updates.md).

## Cron schedule

The cron jobs are owner processes (`docs/security-model.md`, "Owner trust
rules"). `scripts/install/setup.sh` prints the entries for the mode and installs them
when you confirm, or with `--install-cron`; a non-interactive run
(`EA_NONINTERACTIVE=1`, `--non-interactive`, or no terminal on standard
input) without that flag saves them to
`~/.ea-private/crontab-template.txt` instead. Run it again after
hardening so the lines run `/opt/ea-system` (the committed code the
deploy hook, or the updater, keeps in step), never the checkout. Output goes to the
owner-private `~/.ea-private/logs` (mode 700). Times are the machine's
local timezone. Each line starts off minute 0 and 30 where its exact
minute does not matter, since many jobs starting together on the hour
draw Microsoft's throttling of mail reads; the deferred-send check keeps
`*/5`.

The jobs that read the inbox (the mail tagger, the admissions sweep and
the three checks) share one listing of it, and the tagger and the checks
share one listing of Sent Items the same way: the first job of a minute
lists the folder, and the others take that listing while no move or send
came after it and it is fresh enough for them (under a minute for the
tagger, which runs every two; under two and a half for the rest). See
`preprocessor/mail_snapshot.py`; `python3
/opt/ea-system/preprocessor/mail_snapshot.py status` shows each listing's
age and the listings a day by folder. Their cron lines need no change for
it. The
deferred-send check and the quiet-hours flush end at once when their queue
is empty.

The ledger sync (`ledger_sync.py check`) reads each open row's mail on
every run, and beside it tries a lighter way: one listing of the whole
inbox, which answers most rows at once. Until you switch, the lighter way
only compares; `python3 /opt/ea-system/preprocessor/ledger_sync.py reads`
shows the comparison, and Home's first visit of a week gives last week's
count. `reads --set listing` makes the listing decide (docs/RUNBOOK.md,
"The ledger sync's reads").

What `scripts/install/setup.sh` writes, by mode (`preprocessor/ea_config.py`
features). The lines come from one table, `scripts/install/install_plan.py`,
and the Docker image's schedule writes the same ones (docs/docker.md,
"Modes and cron jobs"):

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
```

`./run-agent.sh morning-briefing --now` runs the briefing by hand at any
hour (`--now` skips the 4 AM gate). Lines `scripts/install/setup.sh` does not write; add
the ones you want with `crontab -e`:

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
between a begin and an end marker line and replaces that block whole on a
re-run; every line outside the markers, the ones you added by hand
included, stays. A crontab from before the markers loses its old block
once, the admissions digest line excepted.

On an install that keeps a `crontab.master`, add lines to the master and
run `crontab <master>`: the sentinel's `crontab_drift` check compares the
two and alerts in either direction (`docs/RUNBOOK.md`, section 5).

### The venv on the cron PATH

The `run-agent.sh` entries find the repo venv on their own; the bare
`python3` entries do not. Where the packages live in a venv rather than
the system Python, put at the top of the crontab:

```cron
SHELL=/bin/bash
PATH=/home/<you>/ea-system/.venv/bin:/usr/local/bin:/usr/bin:/bin
```

On a Mac, setup.sh writes such a line itself, first in its block: cron's
own PATH there is `/usr/bin:/bin`, whose `python3` is Apple's 3.9, so it
names the python3 `install.sh` recorded
(`PATH=/Users/<you>/.local/share/ea-system/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin`).
cron hands an assignment to the lines below it only, so your own lines
above the block keep theirs. The doctor's `crontab: python3 for the jobs`
check says which python3 the block's jobs get, and the root step writes
the block again when that line is missing.

### The deferred-send signing key

A one-time confirmation token lives 30 minutes; a scheduled send may fire
days later. So the queue entry carries an HMAC over `(draft_id,
send_after, fingerprint)`, where the fingerprint is the draft content you
reviewed, and the `*/5` job verifies it before touching the Graph
token. The key must be readable by **you** and not by `ea-bot`; that
asymmetry is the control, since `~/.ea/state/scheduled-sends.json` sits
in a group-writable directory. As the owner:

```bash
KEY=/home/ea-bot/.ea/auth/scheduled-send-hmac.key   # where the */5 job looks for the key
head -c 48 /dev/urandom | base64 > "$KEY"          # 48 random bytes, as text
chmod 600 "$KEY"                                   # readable by you alone
sudo chown <you>:<you> "$KEY"                 # only if it came out group-owned by ea
sudo -u ea-bot cat "$KEY"                     # must fail
```

The key must be at least 32 bytes after whitespace is stripped. Without
it `graph_actions.py schedule-send` refuses with `cannot sign the
scheduled send` before it consumes the token, and `scheduled_sends.py
check` holds every queued entry and alarms rather than sending: the
intended fail-closed state, not a permission to loosen.

`~/.ea/auth` is `<you>:ea 750`, so ea-bot cannot add, remove or rename an
entry in it. ea-bot owns `~/.ea`, though, so it can rename the whole auth
directory away and make its own. The owner checks then refuse that
directory, and a re-run of the setup scripts or of
`deploy/enable-mail-mediation.sh` stops at it rather than adopt it. Never
`chown` a key or token from such a directory to yourself: the checks
trust any file you own. Move the directory aside, make a new one
(`sudo install -d -o <you> -g ea -m 0750 /home/ea-bot/.ea/auth`), sign
in again or restore the tokens from your own backup, and make a new key
as above. A deferred send signed with the old key is held and needs a new
card. Entries those scripts find in auth/ that are not yours go to an
owner-only `auth/.quarantine-*` directory with a `NOTE.txt`; read it, do
the same, then delete the directory.

### Writing style upkeep

Drafts are calibrated against what you send, and two crons keep that
true. `style_profiles.py sync` (weekly) answers "how does this person get
written to": sign-off, length, question and hedge rates, real examples to
mimic. Without it the profiles accumulate only 255-character previews
from the briefing. `style_analysis.py run --dispatch` (monthly, with
drafting on) measures the whole corpus, snapshots to
`~/.ea/state/style-analysis/<YYYY-MM>.json`, diffs against the previous
month and hands what moved to the resident session (or posts the digest
to chat when the session is down). The same run harvests draft-vs-sent
pairs from `~/.ea/state/draft-bodies/` (written inline by
`graph_actions.py`, purged after each monthly read); a pair whose mail you
keep away from hosted models stays out of the report and is only counted,
or read by your own model when one is set up. The before and after texts
stay in a report until the next monthly run takes them out; with the work
record on, that run keeps every pair there for good first. An edit you
save in a Send card's Edit window stays out of the store: the store keeps
Tacitus's draft, and no later run writes over your edit unless you ask
for the change in chat. A draft for a thread you keep away from hosted
models is kept in your private directory instead. That store is shared
between the two users, so create it setgid:

```bash
sudo -u ea-bot mkdir -p ~ea-bot/.ea/state/draft-bodies      # the store, made by ea-bot
sudo -u ea-bot chmod 2775 ~ea-bot/.ea/state/draft-bodies    # setgid, so both users' files keep group ea
```

Audience segmentation is by email domain; `~/.ea/config/style-audiences.json`
(`{"dean@example.edu": "leadership", "phd1@example.edu": "students"}`)
splits a shared domain. `style_profiles.py get --contact <addr>` shows a
contact's current target; `style_analysis.py show` the last report.

### Quiet hours and travel mode

Proactive posts that would land during your local night are held and
flushed as one morning digest (`quiet_hours` and `travel_mode` in
`ea-config.json`; the `flush` cron is what delivers them). While
travelling: `python3 preprocessor/quiet_hours.py set-travel --timezone
Europe/Lisbon --until 2026-05-20`; it reverts to the home timezone after
`until`, and `clear-travel` ends it early.

### Logs

Two folders hold logs: `~/.ea-private/logs`, which only your processes
write (the crons, the bot, the mediator), and `~/.ea/logs`, which the
assistant's own processes write. The daily persistence digest tick
bounds them (`preprocessor/log_rotate.py`), each kind by its own rule:

| Kind | Files | Bound |
|---|---|---|
| append log | `~/.ea-private/logs/<name>.log`: the cron lines above, `slack-bot.log`, `sentinel.log`, `graph-client.log`, `mail-tagger.log`, `ledger-sync.log`, `update.log`, `boundary-audit.log`, `*.launchd.log` and the rest | past 10 MB it is copied to `<name>.log.1.gz` and truncated in place; four copies are kept |
| per-run log | `<agent>-YYYYMMDD-HHMMSS.log`, `<agent>-failed-attempt-*.txt`; a plugin's `plugins/<name>/YYYY-MM-DD.log` and `<name>-failed-*.txt` | a week after its run it goes into its month's archive; twelve months of archives are kept |
| dump folder | `~/.ea-private/logs/scheduler/<YYYY-MM-DD>/`, the bot's scheduling dumps (docs/SCHEDULING.md) | a day's folder 30 days old goes into `scheduler/<YYYYMM>.tar.gz`; twelve months are kept |
| record | `~/.ea-private/logs`: `mail-mediator.log` (the mediator's audit), `claude-cost.log`, `outbound-owner.jsonl`, `web-tools.jsonl`, `reply-check.jsonl`, `mcp.jsonl`, `state-tidy.jsonl` and every other `.jsonl`; `~/.ea/logs`: `missed-closures.log`, `closure-scrubber.log`, `open-claims-audit.jsonl`, `item-feedback.jsonl`, `fetch-url.log`; the Graph gate's `/var/log/ea-gate/gate.log` (the gate's audit, one line per verdict, read whole by the boundary audit) | never rotated or removed |

A record is a log that a measurement, a backtest or an audit reads
whole: the closure measurements and the closure corpus read the
missed-closure and auto-close logs, the outbound review reads the fetch
log and the two owner-side request logs from a byte cursor that reports a
shrink, and the reply check's report reads its record. Rotating one would
lose that history or raise a false alarm, so its bound is a warning: past
50 MB the daily tick names it in `persistence-digest.log` and the doctor's
`logs: records` row warns. Nothing writes in `~/.ea/logs` or `/var/log/ea-gate` to bound it:
your tick reads only the size of each record there, and the two old
near-miss files are the state tidy's ("Old scratch files", below).

`~/.ea-private/logs/pre-move/`, on an install from before the logs moved
to the private folder, holds the old copies; nothing writes or reads it,
so remove it when you no longer want it.

### Old scratch files

Tacitus writes scratch files in `~/.ea/state` while it works: the brief
for each email, the body file a draft is made from, a poll's answer list,
and in `~/.ea/state/scratch/` every other file it makes for one step under
a name it picks (a body text, a preview image, a helper script and its
output, a folder for one task; CLAUDE.md, "File locations"). Nothing
reads them once the step that wrote them is done, and they pile up. The
daily persistence digest tick, after the log rotation, runs the tidy
(`preprocessor/state_tidy.py`): a file of a class below goes into a
monthly archive in `~/.ea/state/tidy-archive/` once it has not changed for
its time, and is then removed. An archive stays six months. A name no
class holds is never touched: documents, letters, staged files, stores,
registries and the ledger stay where they are, and so does any folder
Tacitus made at the top of `state`. Documents belong in
`~/.ea/docs/<project>/`, which the tidy never reads.

What the tidy leaves at the top of `~/.ea/state`, it counts by kind
(documents, images, scripts) in its daily line and its weekly report:
older installs hold documents and one-off files there from before the
scratch folder. It moves and removes none of them; move the ones you keep
to `~/.ea/docs/<project>/` and delete the rest yourself.

It starts in report mode: each day it writes what it would remove in
`~/.ea-private/logs/persistence-digest.log`, and once a week it tells you
the count (the status light's history on the web chat). Nothing is
removed until you turn it on. In the web app, Settings, Home, has the row
"Tidy old scratch files" with Report, On and Off (the bot writes the switch
as your process). From a terminal:

```bash
python3 /opt/ea-system/preprocessor/state_tidy.py set apply    # report: count only; off: nothing
python3 /opt/ea-system/preprocessor/state_tidy.py status       # the switch and the last runs
```

The switch is `~/.ea-private/state-tidy.json`, yours alone. The work runs
as `ea-bot`, the user that owns those folders: your daily tick starts it
with `sudo -n -u ea-bot` and reads back only its counts.

| Class | Files | Written by | Read by | Kept | Then |
|---|---|---|---|---|---|
| `brief` | `state/*.txt` with a part `brief` or `brief<n>` | the EA, for the email writer (CLAUDE.md, `prompts/CLAUDE-scheduling.md`); `letters_work.py` | `email_writer.py write --brief-file`, once (the mediator reads it into a private copy) | 30 days | pack |
| `body` | `state/*.txt` with a part `body` or `body<n>` (`reply-body.txt`) | `email_writer.py --out`; the EA | `mail_actions.py`, `graph_actions.py`, `gmail_client.py` `--body-file`, once | 30 days | pack |
| `reply` | `state/reply-*.txt` | the EA, under the older body-file rule | `--body-file`, once | 30 days | pack |
| `poll-slots` | `state/poll-slots-*.json` | the EA (`skills/fill-poll.md`) | `poll_filler.py --available-file`, once | 30 days | pack |
| `doc-review` | `state/doc-review-<n>.md` | `doc_review.py fetch --out` (docs/ea/doc-review.md) | `doc_review.py update --file`, once; the pull request holds the text, and each change starts from a new fetch | 30 days | pack |
| `mcp-reply` | `state/mcp/reply-<16 hex>.txt` | `mcp_tools.py`, one per staged reply | `mail_actions.py --body-file`, once | 30 days | pack |
| `id-handles` | `state/id-handles/<run>.json` | `id_handles.save`, one table per run | `id_handles.load`, within that run only | 7 days | remove |
| `near-miss-log` | `logs/closure-scrubber-suppressed.log` | the closure check before this release; it now writes to `~/.ea-private/logs` | nothing | 7 days unchanged | pack |
| `near-miss-seen` | `logs/closure-scrubber-suppressed-seen.json` | the same | nothing; its keys last 30 days | 31 days unchanged | remove |
| `scratch` | every file in `state/scratch/` and the folders below it (six levels, never through a link) | the EA (CLAUDE.md, "File locations"; `docs/ea/gmail.md`, `letters.md`, `web-reading.md`); `fetch_url.py --save-image` | the step that wrote it, once | 30 days | pack; an empty folder there unchanged for 30 days is removed |

The times are long against the one read each file gets: a brief or a body
is read in the same minute it is written, and a revision writes a new one.
Only a plain file with one link that `ea-bot` owns is taken (the two
near-miss files whoever made them, since no code uses them now); a link, a
folder reached through a link and a file of another user are left. To get
a file back: `tar -xzf ~/.ea/state/tidy-archive/<class>-<YYYYMM>.tar.gz`;
each member's name starts with its last change, in UTC.

## Hardening

`sudo bash deploy/apply-host.sh` is the one root step, on Linux and
macOS. On a new install, from your checkout, it first takes the install's own root steps,
in order and each only when its check finds it missing: the service
account (`scripts/install/setup-ea-user.sh`), the install overlay,
ea-bot's year-long Claude login (`scripts/install/ea-bot-token.sh`), the
web chat's `tailscale serve` line, the hardening below, the private
settings for a value new since the hardening, and the cron lines
(`scripts/install/setup.sh --install-cron`). Before the first change it
shows every value it will use on one screen (`owner_trust.py confirm`,
run as you): the Slack owner id, the web chat's address, port, login and
pairing token file and the EA-Managed calendar id are typed back, since
a wrong one would hand ea-bot your Send button or a credential; the
platform, the calendar's account and your poll name take one yes. The
hardening seed then takes those values (`--confirmed`) and asks nothing.
Each step says what it does and why before it runs, and each script also
runs on its own, with every check it makes.

Then, and on every run after setup and after every update
(`sudo bash /opt/ea-system/deploy/apply-host.sh`), it runs every step
below that the boundary audit finds missing, in order, and checks again.
On an install where the install's own steps are done it says so in one
line and asks nothing (`--plan` lists each step as done). On macOS the install's own steps take the macOS
order (`deploy/apply-host-macos.sh`, behind the same one screen): the
service account (`scripts/install/setup-ea-user-macos.sh`), the overlay,
ea-bot's token login, the `tailscale serve` line, the LaunchDaemons
(`deploy/macos/install-services.sh --confirmed`, [launchd](#launchd)),
mail mediation and the cron lines. Of the audit's scripts it runs four
there: mail mediation, the network policy (pf rules in place of
nftables: `deploy/enable-resident-netpolicy.sh` runs
`deploy/macos/resident-netpolicy.sh`), ssh's `DenyUsers` drop-in
(`deploy/ssh-deny-resident.sh`; macOS includes `sshd_config.d` too) and
the lines that deny cron and `at` to ea-bot (`deploy/deny-resident-cron.sh`,
in `/usr/lib/cron`, the Mac form of the hardening's scheduling step). It
prints the others as not available (they are Linux-only: the auth pin,
the process view), each with what the audit found,
and they do not fail the command; a hardening line about the services
themselves is printed to do by hand, with its macOS fix,
`deploy/macos/install-services.sh`. [macos-parity.md](dev/macos-parity.md)
lists every difference. The sections below say what each step does.

The bot and the mail mediator run as you, but by default they load their
environment and run their code from ea-bot's home, which ea-bot can
rewrite or rename. A prompt-injected EA is an ea-bot shell, so those
paths are an escalation route to your account, which holds the mail
tokens. One idempotent, owner-agnostic script closes it; on Linux run it
once as root after the service account (and, in a chat mode, the chat
platform) exists, in every mode:

```bash
sudo bash deploy/harden-permissions.sh   # services from /opt/ea-system, owner-private settings, the bot's unit
```

It derives the owner from `$SUDO_USER` (or `--owner NAME`), copies the
code to `/opt/ea-system` (parent `/opt` is root-owned; the deploy hook
keeps it at HEAD, or with an update channel on, the updater keeps it at
the newest signed release), points both services there with the interpreter from
your private home, loads `EA_MODEL` from an owner-owned
`~/.ea-private/bot.env` instead of ea-bot's `.env`, copies the chat block
to the owner-private `chat.json` the bot trusts, and copies a legacy
`.env.secrets` to `~/.ea-private/secrets.env` when that file is missing.
It first says which bot unit it found. On a mode with a chat
platform and no unit it writes the bot's system unit
([systemd](#systemd)); a user unit left by an older `scripts/install/setup.sh` is
reported with the step that retires it. It adds systemd drop-ins and
verifies the services came back on the new path. On `reviewer`, with no
chat platform, there is no bot unit: the script says so, skips that
unit's drop-in and restart, and still seeds `/opt/ea-system`, the
owner-private files and the mediator's drop-in when that unit exists.
Revert by removing
`/etc/systemd/system/*.service.d/harden.conf` and reloading. Afterwards
run `./scripts/install/setup.sh --profile <name> --install-cron` once more so the cron
lines run `/opt/ea-system`. The doctor's `hardening:` checks warn until the script
has run. The full model is `docs/security-model.md`.

Invariants that hold on every host, and that no install step may weaken:
ea-bot isolation (no opt-out, no platform-conditional bypass), source
read-only for ea-bot, secrets owner-private, no `EA_ISOLATION_MODE`
variable. The `/setup` skill repeats them for the agent running the
install.

## Config files

`scripts/install/setup.sh` copies every template in `config/` to `~/.ea/config/`,
skipping files that exist. `python3 scripts/install/user_init.py` fills the same files
from a terminal form (phases: `identity`, `scheduling`, `inbox`,
`autonomy`, `groups`, `deadlines`, `style`, `auth`, `drive`, `tone`,
`reimbursement`, `vip`, `push`, `state`; `--phase <name>` reruns one,
`--update` shows current values, `--answers FILE` runs with no terminal).
`tests/validate_config.py` names any placeholder left. After the service
account exists the directory is ea-bot's; owner tools write it through
`scripts/owner-io.sh`.

**`user-profile.json`**: `name`, `email`, `role`, `department`,
`background`, `slack_channel`, `bio_blurb`, the Google calendar
accounts (`calendar_accounts`: read for their calendars and never
counted as you, so a shared or family calendar goes there), your other
addresses (`alt_emails`, setup's "Your other addresses": mail from them
counts as yours in every part of the assistant, with `email`,
`gmail_accounts` and the other keys `preprocessor/institution.py`
names in `OWNER_ADDRESS_KEYS`), `drive_accounts` (the Google accounts the Drive reader signs
in, [Google Drive](#google-drive)), and the `institution` block that
says which mail is internal, where the safety rail sits and which video
platform you use
(`preprocessor/institution.py` documents every key): `name`, `domains`
(the internal mail domains, a list), `related_domains`,
`safety_rail_domain` (the EA never sends a first email outside it on its
own; usually the first internal domain), `video.platform` and
`video.link` (your personal meeting link; put it in the top-level
`zoom_link` too, which the Create button reads), `boilerplate_tokens`,
`boilerplate_phrases` and `letterhead`. A field left out falls back to
the domain of your email. `config/examples/cu-boulder/` is a worked
example for one institution: its `user-profile.json` holds a complete
block, and its README lists the features that need an adapter per
institution.

**`ea-config.json`**: `profile` (the mode) and `profile_version`;
`drafting`; `reports.schedule` ([Choose a mode](#choose-a-mode)); the `chat` block (frontend, server, bot,
owner id, streams, `notify` map, and `diagnostics`, debug mode: off by
default, true posts the bot's own checks and reports
([docs/webchat.md](webchat.md#debug-mode)); the web chat's `web` block and
`diagnostics` count only in the owner-private `chat.json`, which the web
chat's Settings and `chat_notify.py debug on|off` write); the operational toggles `ea_enabled`
(the master pause: cron agents exit at once and the bot answers "EA is
paused"; token refresh and ledger sync continue),
`log_level` (`EA_DEBUG` overrides to DEBUG and does not turn on debug
mode in the chat; the bot needs a restart for this one); `quiet_hours` and `travel_mode`;
`admissions_filter`; `mail_gate`; `priority_alerts.mode`, which new mail
breaks through as a priority alert: `"people"` (the default: mail from
someone in `vip_senders.txt` and mail you flagged), `"all"` (also mail
the sender marked important and mail that says "urgent", "deadline" and
the like) or `"off"` (`preprocessor/priority_alerts.py`; `report`
measures each trigger on your own alerts). Missing toggles default to on. The
nightly full-mode evals and the weekly release tests run a model as the
owner, so their switches (`eval_full_enabled`, `release_tests_enabled`)
are in the owner-private `~/.ea-private/evals.json` instead
(`docs/EVAL.md`). The post-commit hook's test switch is there too
(`eval_postcommit_enabled`), and `EA_POSTCOMMIT_TESTS` in the
committer's environment overrides it.

**`scheduling-preferences.json`**: timezone, the Google `calendars` the
solver merges, `ea_managed_calendar` (email and id), default duration,
clustering and buffers. The working hours and no-meeting rules are
events on the EA-Managed calendar, never keys here.

**`autonomy-tiers.json`**: the tier of each task type (`button-required`,
`ask-first`, `do-and-tell`, `fire-and-forget`), `per_contact_overrides`,
the auto-promote threshold and the inbox-as-completion toggle. Setup
writes it; from then on the owner's process keeps the tiers in the private
directory and this file is its copy, so a hand edit here is overwritten.
Change a tier in chat ("for letter uploads, just do them") or, as the
owner, with `autonomy_tiers.py promote`.

**`preferences.json`**: your standing rules in your own words, with
scopes; `preprocessor/preferences.py add ...` writes it and the lanes
inject the matching rules into each skill.

**`preprocessor-config.json`**: inbox philosophy (Inbox Zero or relaxed),
the stale-thread threshold, the writing-style window.
**`group-senders.json`**: group lists for noisy-thread detection.
**`deadline-senders.json`**: sender domain to deadline category.
Your email signature is not here: it is owner-private, in
`~/.ea-private/signature.txt` (see "Email signature" below).
**`vip_senders.txt`**: one address per line; new mail from these people
is a priority alert (`priority_alerts.mode` in `ea-config.json`).
**`list-digests.json`**: the mailing lists the list-digest agent triages
and archives.
**`reimbursement-config.json`**: submitter name and email, the form URL;
an institution plugin may ship the adapter that files the form
(`config/examples/cu-boulder/README.md`).
**`ea-channels.json`**: the project rooms (`#ea-<project>`) and session
mirrors (`#tmp-<id8>`); the bot writes it on `open a channel for
<project>`. Mode 664.
**`slack_webhooks.json`**: the Slack notifier's webhooks (Slack installs
only; hardening moves the live copy to `~/.ea-private/`).
**`github.json`**: the EA's GitHub identity ([GitHub identity](#github-identity)).
**`active-projects.md`**: current grants, deadlines, program officers.
**`style-audiences.json`** (optional): address to audience, see
[Writing style upkeep](#writing-style-upkeep).

State files (`~/.ea/state/obligations-ledger.json` as `[]`,
`seen-messages.json` and `seen-conversations.json` as `{}`) are created
by `scripts/install/user_init.py --phase state` or by hand before the first run.

### Role vocabulary

The words the engine uses for your kind of work come from the install's
own `role-vocabulary.json` (`preprocessor/role_vocabulary.py`). Its words
steer decisions (which mail confirms a submission and closes an item,
which mail is automated, which topics route mail to a plugin), so the
owner's processes read it only from `~/.ea-private/role-vocabulary.json`;
the bot keeps a copy in `~/.ea/config/role-vocabulary.json` for the
assistant's own lanes, and an edit to the copy is overwritten. To change
the words, edit the private file and restart the bot.
Every key you leave out comes from your pack's file when you chose a
pack ([Packs](#packs)), then from the shipped default,
`packs/general/role-vocabulary.json`: a person with mail, meetings and
paperwork, with no academic words, no institution and no funder. Setup
never copies those files; they are read in place, so a later release can
improve them.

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
`packs/academic/earlier-installs.json` holds the house-style
lines every install had before this file existed. An install set up
before then, whose profile names an academic address (`.edu`, `.edu.<cc>`
or `.ac.<cc>`; example domains do not count), keeps both with no step:
`role_vocabulary.py adopt` writes them as its own file once, from setup
(after the identity answers; a new install gets the academic set without
the earlier lines) and from `run-agent.sh` before each run, and until
then the loader reads them in its place. Nothing replaces a file that is
there. The profile sits in the assistant's space, so it can only choose
between the two sets the repository ships.

A file that cannot be read, or a key that fails its check, is left out
with one log line, and the default applies. `role_vocabulary.py show`
prints the words in use and their source; `role_vocabulary.py check
<file>` checks a file before you install it; `role_vocabulary.py sync`
rewrites the copy from your file; `tests/validate_config.py` checks the
copy. The modules read the file once when they start: restart
the bot after an edit.

### Packs

A pack is the kind of work an install does, as data
(`preprocessor/packs.py`). Setup asks one question, "What kind of work
do you do?", and records the answer. The questions after it follow the
answer: only `academic` is asked for a style for external academics, a
style for students and a tier for uploading letters of recommendation
(another pack writes their defaults), and the organization question
says University/Organization there and Organization elsewhere. Two
packs ship:

- `general`, the default: an independent professional or an office
  worker. It defines every prompt fragment and word list.
- `academic`: a professor, a lecturer or a researcher. It is everything
  the engine carried for a professor before packs existed: the funder
  and agency keywords, the review and funder systems whose mail confirms
  a submission, the publishers whose mail is automated, the roles that
  make a reply a decision (a dean, a program officer), the first-week
  questions about funding, reviewing and applicant mail, the Overleaf
  and admissions guides and the admissions digest.

A pack is a directory `packs/<id>/`:

| File | What it holds |
|---|---|
| `pack.json` | `id`, `title`, `for`, `description`, `aliases`, `mode`, `vocabulary`, `examples`, `first_questions`, `guides`, `skills`, `add_ons` |
| `role-vocabulary.json` | The [role vocabulary](#role-vocabulary) an install of this kind starts from |
| `prompts.json` | The prompt fragments: the role sentence each lane's prompt opens with ("You plan the user's morning briefing for their assistant.") and the clauses that name the work (`packs.FRAGMENTS` lists them) |
| `lists.json` | Word lists code matches against: the roles that make a reply a decision, the kinds of confidential mail |
| `questions.json` | The first-week questions only this kind of work needs, and its own wording of shared ones |
| `prompts/`, `guides/`, `skills/` | A whole prompt, a topic guide or a skill only this pack carries |

A pack other than `general` sets only what it words its own way; the rest
comes from `general`. `guides` names the optional topic guides the
assistant loads (letters, reviews, reports, overleaf,
admissions-inquiries); every other guide always loads. `mode`,
`vocabulary` and `examples` are what the product front shows and
suggests; the engine does not act on them. The keys `pack.json` shares
with the front's starting packs mean the same there, and a front pack
names an engine pack by an alias: `professor` is `academic`,
`independent` and `office` are `general`.

The choice decides prompts, the senders whose mail closes items and the
words that make a reply a decision, so the owner's processes read it
only from `~/.ea-private/pack-choice.json`; the bot keeps a copy in
`~/.ea/config/pack-choice.json` for the assistant's own lanes, and an
edit to the copy is overwritten. An install with no choice recorded runs
`academic` when its profile names an academic address (as for the role
vocabulary) and `general` otherwise.

To change the pack, run `python3 preprocessor/packs.py choose general`
(or `academic`) as the owner, from the checkout, then restart the bot.

`packs.py show` prints the pack in use and why; `packs.py list` lists
the packs; `packs.py check` checks each pack directory.

### Secrets

Two environment files, and the split is the security model:

- `~/.ea/.env`: mode 640, `ea-bot:ea`, non-secret settings only. The
  Graph keys (`GRAPH_AUTH_METHOD`, `GRAPH_CLIENT_ID`, `GRAPH_AUTHORITY`,
  `GRAPH_REDIRECT_URI`, `GRAPH_SCOPES`), the `EA_SLACK_*` ids, `EA_MODEL`
  (the bot's Claude model), the optional `EA_SCHED_CHANNEL_ID`,
  `EA_RESIDENT_MODEL`, `EA_BRIEFING_MODEL` (the briefings' model when it
  should differ from `EA_MODEL`), `EA_LITERAL_COMMANDS` (`0` leaves out
  the rule the cron and plugin prompts carry by default: one granted
  command per shell call, since their allowlists refuse a call with a
  part they do not grant, such as a `cd`), `EA_DASH_*`. The owner's loader
  (`scripts/owner-io.sh env`) takes only config keys from it and skips a
  secret put here with a warning.
- `~/.ea-private/secrets.env`: mode 600, yours, in a 0700 directory. The
  chat credential (`SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`; the web chat
  needs none, and the bot writes its pairing token beside its store), `GRAPH_CLIENT_SECRET`,
  `REMOTE_LLM_API_KEY`, `NTFY_TOKEN`. The ea-bot subprocess must not be able to read it; a read
  error there is correct, never a reason to loosen the mode.

An install migrated from an older host may keep tokens in `~/.ea/.env` or
`~/.ea/.env.secrets`. Owner processes never take a secret from
`~/.ea/.env`, and they accept the legacy `.env.secrets` only while it is a
regular file you own that no one else can write. Move any token still in
`~/.ea/.env` by hand, delete the legacy copies, and restart the bot. The
doctor reports where each secret comes from.

### The install overlay

`CLAUDE.md` is the product core and names no person or institution. The
install's own facts (the mode, the `institution` block, the chat
streams, the sites in `github.json`, the digested lists) are rendered
from the config into `~/.ea/config/CLAUDE.install.md`, and installed
beside `CLAUDE.md` in ea-bot's deployed tree as `CLAUDE.local.md`, which
Claude Code loads in every chat turn; the cron lane reads the rendered
copy into its prompt under "Install facts (CLAUDE.local.md)".

```bash
sudo -u ea-bot /usr/bin/python3 /home/ea-bot/ea-system/preprocessor/install_overlay.py render
python3 preprocessor/install_overlay.py install --tree /home/ea-bot/ea-system
```

`render` runs as ea-bot and finds the tree from the account's passwd
home, so it needs no environment; type it as shown, with no `env`. On
macOS the home is `/Users/ea-bot` and the interpreter is your own Python
3.10+ (Apple's `/usr/bin/python3` is 3.9), for example
`/opt/homebrew/bin/python3`. `install` runs as you, the owner of the
deployed tree; the file is gitignored, so a deploy keeps it. It writes
only into a tree in ea-bot's home and skips your own checkout, since the
text comes from config ea-bot can write. Run both
again after any change to `user-profile.json`, `ea-config.json`,
`github.json` or `list-digests.json`. `install_overlay.py show` prints
what the config renders now; the doctor's two `install overlay` lines
check both copies.


## Email signature

A draft made through the mail API gets no signature from the mail app.
With a signature set, every draft ends with it: under the draft's text and
its closing, above the quoted thread or the forwarded messages, in the mail
app's usual font (Aptos 12pt on Outlook, a plain sans-serif on Gmail).
Without one, drafts stay exactly as they were.

Setup asks for it after your identity; you can skip. To set or change it
later, put the plain text in a file and run, as yourself at a terminal:

```bash
python3 preprocessor/house_style.py set-signature --file ~/signature-draft.txt
```

It checks the text and saves it as `~/.ea-private/signature.txt` (mode
600), where only you can write; an empty file removes it. Delete your
draft file after. `house_style.py show` prints the signature in use.

- **Plain text only.** No HTML: every character shows as typed, so a
  signature carries no link, image or formatting (your mail app may still
  show an address in it as a link). At most 10 lines of 120 characters.
- **No closing.** The writer picks your closing for each person ("Best,"
  then your first name, or "Thanks,"), so the signature holds only the
  lines under it: your full name, title, contact lines. If the text has a
  line that is only `--`, the lines above it are taken as a closing and
  left out.
- **No dashes your writing rules forbid**: no em dash, no en dash, no
  `--` inside a line (the pre-send check would stop every draft).
- **The Edit box on a Send card** shows your text without the signature;
  Save puts it back once.

The assistant cannot change the signature: it is read only from your
private folder, and only by the parts that run as you (docs/security-model.md,
"Owner trust rules").

## Optional features

### Claude Code connectors

**Why:** a second, optional way into Gmail, Google Calendar and Google
Drive. The EA's own clients (`gmail_client.py`,
`google_calendar_client.py`, [Google Drive](#google-drive)'s
`drive_client.py`) cover all three without them.

The lanes can call Gmail, Google Calendar and Google Drive, and Slack on
a Slack install, through the claude.ai account connectors: the tool
allowlists in `run-agent.sh` and `ea-chat-bot.py` grant
`mcp__claude_ai_Gmail__*`, `mcp__claude_ai_Google_Calendar__*` and
`mcp__claude_ai_Slack__*` read verbs, and the chat bot and a plugin with
Drive context the `mcp__claude_ai_Google_Drive__*` ones. These are not
servers you add with `claude mcp add`; Claude Code loads them from the
claude.ai account it is logged in with, and only under a browser login
(`/login`). A setup-token login
(`scripts/install/ea-bot-token.sh`, and every macOS install) loads no
connector at all, and `claude mcp list` as ea-bot then prints "No MCP
servers configured". Enable them in claude.ai Settings > Connectors
(claude.ai/customize/connectors) for the account ea-bot logs in with
(the lanes run as ea-bot), and finish each one's sign-in there. Check
as ea-bot:

```bash
sudo -u ea-bot env HOME=/home/ea-bot /home/ea-bot/.local/bin/claude mcp list   # the connectors ea-bot's login sees
```

It lists `claude.ai Gmail` and `claude.ai Google Calendar` (and
`claude.ai Slack` on a Slack install) as connected. On a Team or
Enterprise plan an admin may have to allow a connector first. The
connectors' write verbs (send, create draft, create event) are denied by
the tool allowlist; drafts go through `gmail_client.py` and events
through the confirmation cards.

### GitHub identity

Three tools commit as a GitHub account of the EA's own: the doc-review
flow (working documents as pull requests in a private repository you
review and merge), the public sites the EA keeps (GitHub Pages), and
Overleaf pushes. All three read `~/.ea/config/github.json`
(`cp config/github.json ~/.ea/config/github.json`, then fill it in; every
key is documented in its `_doc` block, and a verb that needs an empty key
stops with one line naming it):

- `bot_login`, `bot_email`: a second GitHub account for the EA; grant it
  write access per repository.
- `bot_token_dir`: the directory under ea-bot's `~/.config/` holding that
  account's token for the sites (`~/.config/<dir>/token`, 0600, ea-bot's).
- `doc_review.repo`, `doc_review.owner_login`: the private review
  repository and your own login (only your reviews count); its
  fine-grained token is `~/.config/doc-review/token` in ea-bot's home
  (`docs/ea/doc-review.md`).
- `sites`: the Pages sites by slug (`docs/ea/sites.md`).

### Deck hosting

`assistant` and `collaborator` only, and optional. The core carries only the hosting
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

Features nobody else would run live as plugins under
`~/.ea/plugins/<name>/`, in their own private repositories, never in EA
core: **scheduled** (cron through `run-plugin.sh`, sandboxed as ea-bot)
or **interactive** (a chat block in `plugin.json` that the live bot loads
on a matching message), or both. Install one with
`gh repo clone <owner>/ea-plugin-<name> ~/.ea/plugins/<name>`, fill in
its `.env.secrets` if it needs any, and run `bash scripts/install/setup.sh` (it wires the
cron lines; an interactive plugin works after a bot restart). The design,
the `plugin.json` schema and the trust model are in
`docs/plugin-architecture.md`.

### Opik

Trace browsing and quality dashboards for the agents. The instrumentation
is in the code and dormant; enabling Opik only starts the server it
reports to. Skip it on a machine with less than 16 GB of RAM (its stack
uses 4 GB or more). `pip install opik`, start the local stack as Opik's
own self-hosting guide says (github.com/comet-ml/opik, "Local
installation"; this repository ships no compose file for it), then
`opik configure --use_local` with `http://localhost:5173`. It can be
enabled later, on another machine. `docs/EVAL.md` has the eval suite.

### Project dashboard

`preprocessor/project_dashboard.py` is the optional drag-and-drop board
over the project store, run as the `ea-dashboard` service. On Linux,
`bash deploy/enable-dashboard.sh` (as you, no root) writes it as your
systemd user unit and starts it; `--status` says where it serves and
`--rollback` removes it. The server writes the store through the `ea`
group, and a user unit has only the groups your user manager started
with: when the install added you to `ea` after that, the script says so
and names the restart. macOS and Docker have no dashboard service.

It binds `EA_DASH_BIND` when set, else the Tailscale IP, else 127.0.0.1,
on `EA_DASH_PORT` (default 8377). Any address other than loopback needs the
shared token `EA_DASH_TOKEN`, because every device on the tailnet could
otherwise rewrite the store. Set it once as an owner secret:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'   # a long random value
scripts/set-secret.sh EA_DASH_TOKEN                              # paste it at the prompt
systemctl --user restart ea-dashboard
```

The dashboard reads `EA_DASH_TOKEN` from its environment, else from the
private `secrets.env`. Open the board once as `http://<address>:8377/?t=<token>`.
With no token and no `EA_DASH_BIND`, the dashboard serves 127.0.0.1
only, with no warning: the Tailscale address is its own default, not
something you asked for. With `EA_DASH_BIND` set to an address other than
loopback and no token, it also serves 127.0.0.1 only, and says so: it does
not exit (so a `Restart=on-failure` unit does not loop), the journal
shows a `WARNING` line, and the doctor shows `dashboard: loopback
fallback` until the token is set and the service restarts.

## Advanced: your own model

Setup skips this section unless you ask for it, and the web chat keeps
it under Advanced on the Models page. It is for an owner who runs a
model of their own, an OpenAI-compatible endpoint, and wants it to read
mail or write drafts in place of Claude or Codex. Which task runs on it
is the routing table ([docs/model-routing.md](model-routing.md)); the
lanes it can take are [docs/llm-lanes.md](llm-lanes.md).

### Remote writer

By default the email bodies the EA drafts come from Claude (the
`email-author` subagent, running as ea-bot). The remote writer has them
written by a model you run yourself, or any OpenAI-compatible endpoint,
so the thread text and the draft never reach Anthropic for that step. It
needs an https URL that serves `/v1/chat/completions` (vLLM, llama.cpp's
server, Ollama behind a TLS proxy, a hosted provider), the model name,
and an API key. The key and the switch file are owner-only; ea-bot can
neither read the key nor point the writer elsewhere, and the call runs
through the mail mediator as you. A plain `http://` endpoint is refused.

```bash
echo 'REMOTE_LLM_API_KEY=<your key>' >> ~/.ea-private/secrets.env   # the key, in your private secrets file
python3 preprocessor/remote_llm.py init \
    --endpoint https://llm.example.edu/v1 --model <model name> --drafting remote   # the switch file, drafting on
python3 preprocessor/remote_llm.py ping      # one round trip: model name and latency
```

No restart is needed. `remote_llm.py switches` shows each switch;
`remote_llm.py set drafting off` returns the bodies to Claude. The same
file carries the larger lanes (the mail gate, digests, briefings, the
scheduling agent), which stay off until you turn them on
(`docs/llm-lanes.md`). The doctor reports the writer's state and fails
only when a switch is on with no key. When the endpoint is down or the
model asks a question, the lane falls back to the subagent for that draft
and says so; letters stay on the subagent. A model that writes well in
someone's voice needs real context (the thread, the profile and the
voice guide run to several thousand tokens) and a chat template that
follows a system prompt; a 27B instruction model with a 131k window has
run in daily use. Read the first few drafts.

## Docker

The EA also runs as a small set of containers from one image, keeping
the two-user split inside the image: no `ea-bot` account, systemd unit
or crontab on the host. [docs/docker.md](docker.md) is the whole
procedure (the settings file, the volumes, the sign-ins through the
`owner` and `signin` services, the overlay, what the doctor shows along
the way). On `assistant` and `collaborator` the bot container serves the web
chat: `WEBCHAT_PUBLIC_URL` in compose's `.env` names its address, a TLS proxy (the Caddy example in `deploy/docker/webchat-tls/`,
or your own) serves it, and the pairing token on the `ea-private` volume
is the sign-in (docs/docker.md, Web chat). `tests/install/docker-smoke.sh`
runs the fresh-install path in a container.

## macOS notes

The install is the same on a Mac; these are the differences.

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
- **Python packages**: a Mac install has no venv. `install.sh` and
  `scripts/install/setup.sh` run `pip install --break-system-packages -r
  requirements.txt` (Homebrew's Python is marked externally managed, so pip
  needs that flag), and the packages go into Homebrew's own
  `site-packages`, for example `/opt/homebrew/lib/python3.12/site-packages`.
  A `brew upgrade` of that Python to a new minor version starts a new, empty
  `site-packages`; run `./install.sh` again and it installs the packages
  there. pip runs with `--no-warn-script-location`, so the "not on PATH"
  warnings about its scripts do not show: nothing here runs them by name.
- **ea-bot's Claude Code** is its own native install at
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

`python3 scripts/ea-doctor.py` is the checklist as code: read-only, every
prerequisite the running system depends on, with the fix printed next to
each miss. `--profile <mode>` checks what that mode needs, `--ci` only
the templates (what the test wall runs), `--json` is machine-readable,
and `--expect-missing NAME,NAME` exits 0 when every FAIL starts with one
of the names (a prefix such as `config:` covers a family). An install is
done when it reports `0 FAIL`; warnings about features the mode does
not use are expected. The install itself is tested: CI runs the unit wall
and then the whole path, non-interactively, on a fresh runner with no
accounts (`docs/install-testing.md`).

| Check | Where it is set up |
|---|---|
| `repo:`, `python`, `template: config/<name>` | the checkout; [Prerequisites](#prerequisites) |
| `ea-bot user`, `owner in group ea`, `ea-bot: ea-system`, `ea-bot: .local/bin/claude`, `ea-bot: Claude login`, `resident trust` | [The service account](#the-service-account) |
| `dir: ~/.ea/<name>`, `private dir`, `private store:`, `webhooks:` | the service account and [Hardening](#hardening) |
| `profile`, `profile name`, `reports` | [Choose a mode](#choose-a-mode) |
| `config: <name>`, `validate_config.py` | [Config files](#config-files) |
| `~/.ea/.env`, `env: <KEY>`, `secret: <KEY>`, `~/.ea-private/secrets.env` | [Secrets](#secrets); [The Slack environment files](#the-slack-environment-files) |
| `chat: frontend`, `web chat: *`, `slack: *` | [Web chat](#web-chat), [Slack](#slack) |
| `auth: graph sign-in path`, `auth: msal_token_cache.json`, `auth: graph token source` | [Microsoft Graph app registration](#microsoft-graph-app-registration) |
| `auth: google client`, `auth: google tokens`, `auth: google drive`, `EA-Managed calendar`, `EA-Managed calendar (owner copy)` | [Google OAuth app](#google-oauth-app), [Google Drive](#google-drive), [The EA-Managed calendar](#the-ea-managed-calendar) |
| `auth: scheduled-send-hmac.key`, `owner trust: scheduled-send key` | [The deferred-send signing key](#the-deferred-send-signing-key) |
| `native accounts*`, `auth: graph and google tokens` | [macos-native-accounts.md](macos-native-accounts.md) (a Mac on the native backend) |
| `install overlay: rendered`, `install overlay: in the lanes' tree` | [The install overlay](#the-install-overlay) |
| `systemd`, `service: <unit>`, `hardening: *` | [Services](#services), [Hardening](#hardening) |
| `owner trust: *` | [Hardening](#hardening) (`owner_trust.py seed`) |
| `crontab`, `crontab.master` | [Cron schedule](#cron-schedule) |
| `remote LLM (optional)`, `phone push (optional)`, `deck builder` | [Optional features](#optional-features), [Phone push](#phone-push) |

### Expected misses on a new install

`docs/install-testing.md` lists the names an install with no accounts
produces, and the install smoke names them with `--expect-missing`:
`ea-bot: Claude login` (no `/login` yet), `auth: msal_token_cache.json`
(no Graph sign-in yet), and `EA-Managed calendar` (a FAIL on `assistant`
and `collaborator`, a WARN on `reviewer`). Other names a bare machine can print: `ea-bot:
.local/bin/claude` (the download did not finish), `ea-bot user`, `owner
in group ea`, `dir: ~/.ea/<name>`, `profile: name and email`,
`~/.ea/.env`, `env: <KEY>`, `secret: <KEY>`, `service: <unit>`,
`crontab`. What the smoke leaves as a WARN (systemd absent in a
container, `crontab.master`, the optional `EA_*` settings, the Google
tokens, the deck builder) is the normal state of a new install.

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
  a chat reply that starts "The EA is offline"; the CLI answers a run
  with no login with "Not logged in" and exit 0, so nothing else fails):
  ea-bot logs in with its own copy of Claude Code. On Linux, `sudo -u ea-bot env HOME=/home/ea-bot
  claude`, then `/login`, then Ctrl+C, in a terminal (it is a full-screen
  program). A long-lived `claude setup-token` login (the macOS way, and
  the Docker image's) lasts a year and needs no renewal in between:
  `bash scripts/install/ea-bot-token.sh` makes it, stores it as ea-bot
  and proves it with one short call; run it again before the year ends
  (`docs/macos-claude-binary.md`). A stored token the server refuses
  reads as logged in to `claude auth status` and fails every turn with a
  401: the bot's reply and the sentinel name it from the first such turn. Your own Claude Code's
  login is separate: `claude`, then `/login`.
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

On a PEP 668 system Python (Ubuntu 24.04 and later) the bot, the cron
jobs and the Claude subprocesses resolve `python3` differently, so the
requirements go in three places, plus a plugin venv:

```bash
# 1. your project venv, used by the bot's own Python (with the chat on
#    Slack, add -r $HOME/ea-system/requirements-slack.txt: only the bot
#    imports Slack's client)
python3 -m venv $HOME/ea-system/.venv
$HOME/ea-system/.venv/bin/pip install -r $HOME/ea-system/requirements.txt

# 2. ea-bot's project venv, used by ea-bot subprocesses (run-agent.sh puts
#    $SCRIPT_DIR/.venv/bin first on PATH)
sudo python3 -m venv /home/ea-bot/ea-system/.venv
sudo /home/ea-bot/ea-system/.venv/bin/pip install -r /home/ea-bot/ea-system/requirements.txt
sudo chown -R <you>:ea /home/ea-bot/ea-system/.venv
sudo find /home/ea-bot/ea-system/.venv -type d -exec chmod g+rx {} \;
sudo find /home/ea-bot/ea-system/.venv -type f -exec chmod g+r  {} \;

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
with Playwright 1.60, which stops at 24.04), prefix each `playwright
install` with `PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64` to
fetch the newest supported build. A `pip install --user` as ea-bot fails
under PEP 668 with `externally-managed-environment`; the installer no
longer runs one.

### Trust state in .claude.json

The interactive login `sudo -u ea-bot env HOME=/home/ea-bot claude`
rewrites `/home/ea-bot/.claude.json` and replaces its `projects` dict
with an entry for the directory it was launched from. The bot runs claude
with `cwd=/home/ea-bot/ea-system` (the scheduling and reply lanes in
`~/.local/state/ea-lanes/<lane>`); when those paths are not in
`projects` with `hasTrustDialogAccepted: true`, claude treats them as
untrusted, asks for permission to read `~/.ea/config/*`, gets no answer
in `-p` mode, and exits silently. After the login, restore trust (as
ea-bot, or on the file as root):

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

The doctor's `resident trust` check reports the state.
