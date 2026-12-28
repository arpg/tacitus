# Running the EA in Docker

The EA runs as a small set of containers from one image. The image keeps
the security split of a host install: two users, the tokens with the
owner, Claude and Codex with `ea-bot`. You need no `ea-bot` account, no systemd unit
and no crontab on the host.

This is stage 1: one image that contains both users and a sudo rule
inside it. Stage 2 is described at the end of this page. Stage 2 is
not built.

The containers work with Claude, with Codex or with both. Setup asks
which one does the work. Codex needs one line in the settings file first
([Codex](#codex)).

## What runs

| Service | User | What it does | Starts with |
|---|---|---|---|
| `init` | root, then ea-bot | Checks the volumes, prepares ea-bot's space as ea-bot (config templates, copied-in files, the mode, mail mediation), fixes the owner's private volume, renders the install overlay, then exits. | every `up` |
| `mediator` | owner | The mail mediator. It holds the Graph and Gmail tokens and runs the agent's safe mail operations. | `up` |
| `scheduler` | owner | supercronic with the cron jobs of your mode. | `up` |
| `bot` | owner | The chat bot, and the web chat on port 8470 of its container (published on the host's loopback). | `--profile assistant` (or `collaborator`) |
| `webchat-tls` | (its own) | Caddy, TLS in front of the web chat, from the example in `deploy/docker/webchat-tls/` ([Web chat](#web-chat)). | `--profile assistant`, once copied in |
| `setup` | root, then ea-bot and the owner in turn | The first configuration, once: which AI does the work, the config questions as `ea-bot`, `~/.ea/.env` and the owner's secrets, the Claude or Codex sign-in as `ea-bot`, a second one as the owner if you want your mail sorted, the mail sign-in as the owner, the overlay, the doctor. | `run` only |
| `agent` | ea-bot | A shell or a command as `ea-bot`, in its deployed tree. | `run` only |
| `owner` | owner | A shell or a command as the owner, with the EA environment loaded. | `run` only |
| `signin` | owner | The owner role on the host's network, for sign-ins that redirect to `localhost`. | `run` only |

The owner reaches `ea-bot` only through `sudo -u ea-bot`, as on a host
install. `ea-bot` cannot read the owner's home directory, the owner's
secrets, or the tokens once mediation is on.

## Requirements

- Docker Engine 24 or later with Compose v2. Buildx is optional;
  `docker compose build` works without it. Codex needs Compose 2.20 or
  later.
- About 4 GB of disk for the image: 1.0 GB packed and 2.8 GB unpacked.
  Codex is 0.2 GB and 0.4 GB of that, and it is in every image.
- An amd64 or arm64 machine that stays on.

`setup` and `signin` run with `network_mode: host`. This setting lets the
Microsoft auth-code flow redirect to `localhost:8400` reach the
container. On Linux, the container shares the host's own network. Docker
Desktop (macOS, Windows) supports host networking only when you turn it
on: Settings, Resources, Network, "Enable host networking" (Docker
Desktop 4.34 or later). Without this setting, the container still reaches
the internet, but a browser on your Mac cannot reach its
`localhost:8400`. The code also allows the device-code flow as an
alternative. Answer `device_code` for the Graph auth method to use it.
The tenant must allow public client flows. This flow prints a link and a
code that you can open in any browser, and it needs no redirect. The
Google sign-in already asks you to paste the address back, so it also
needs no redirect.

## Quick start

Copy the settings file and edit it. Set `TZ` to your timezone, because the cron schedules use it.
Set `EA_PROFILE` to the mode you want: `reviewer` (no chat, reports as files, the default here),
`assistant` (one chat) or `collaborator` (a chat plus a room for each big project). Set `OWNER_UID`
and `OWNER_GID` to your own user and group IDs (`id -u`, `id -g`) when you want to read the volumes
from the host.

```bash
cp deploy/docker/env.example .env
```

Will Codex do the work, alone or beside Claude? Then open `.env` and take the `# ` off the
start of the line `COMPOSE_FILE=compose.codex.yaml`. On Ubuntu 23.10 or later, also write
`EA_CODEX_APPARMOR=runc` ([Codex](#codex)).

Then run three commands:

```bash
docker compose build                 # 1. the image (a few minutes)
docker compose run --rm setup        # 2. the first configuration, once
docker compose up -d                 # 3. the stack; setup's last line has your own command
```

Step 2 asks the setup questions in your terminal and ends with the doctor's checklist
([First run](#first-run-docker-compose-run---rm-setup) says what it does). Two of its steps need
you in a browser: the Claude or Codex sign-in for `ea-bot` and the Microsoft sign-in. Step 3 starts `init`,
the mediator and the scheduler. `docker compose --profile assistant up -d` adds the chat bot
(the same for `collaborator`). In a chat mode, the chat is the web chat the bot serves itself,
so the stack needs no chat server. Set `WEBCHAT_PUBLIC_URL` in `.env` before step 2 and put TLS
in front ([Web chat](#web-chat)).

To check the install again later:

```bash
docker compose run --rm owner python3 /opt/ea-system/scripts/ea-doctor.py --profile reviewer
```

Use your own mode. In a container, the doctor also warns that
systemd is not available and that `crontab.master` is missing. Both
warnings are expected: compose replaces systemd, and supercronic
replaces the crontab.

## First run: `docker compose run --rm setup`

The `setup` service runs the entrypoint's `setup` role once, with a
terminal. It replaces the container's `/setup` script. On the host, the
skill runs `sudo`, the service-account and cron installers, and the
owner's own Claude Code. None of these exist inside the container. So the
role performs the same work using the users already present in the image.
Each step runs as the user who owns the files it writes. This follows the
same split as the host install. The `~/.ea` directory (the `ea-data`
volume) is ea-bot's space, with mode 0750. The config files and
`~/.ea/.env` are written as `ea-bot`. The secrets, the push settings, and
the tokens belong to the owner. The owner cannot create files in `~/.ea`.
ea-bot cannot enter `~/.ea-private`. The `init` service runs first,
because `setup` depends on it. After `init` completes, the volumes hold
the config templates.

First the role asks **which AI does the work**, with the question and the
four answers of `install.sh`: Claude, Codex, both with Claude at work, or
both with Codex at work. With Codex in the answer, it runs Codex's safety
check ([Codex](#codex)). When the check does not pass, the role says what
to change, records nothing and stops. The answer goes in the `ea-private`
volume. An install with no answer on record runs on Claude.

Then, in order:

1. **The configuration questions**, as `ea-bot`: `scripts/install/user_init.py --phase
   <phase>` for `identity` (your name, email, role and the institution
   block: domains, the safety-rail domain, the video platform and your
   meeting link), `scheduling`, `inbox`, `autonomy`, `groups`,
   `deadlines`, `style`, `sorting` ([Mail sorting](#mail-sorting)),
   `reimbursement` and `vip`, then `state`. Each
   writes one file under `~/.ea/config/`, mode 0640. Enter takes the
   default; a value still equal to the config template's placeholder
   (`Your Name`, the example role) is never offered as one. `tone` comes
   later, in step 6b: it reads your sent mail, which needs the mail
   token.

2. **`~/.ea/.env`**: the Microsoft Graph app registration (SETUP.md, Microsoft Graph app registration). The role asks the auth method (`confidential` or
   `device_code`), the application id, the tenant id (written as
   `GRAPH_AUTHORITY`) and, for a confidential client, the redirect URI
   and the client secret. The non-secret keys go in `~/.ea/.env`, written
   as `ea-bot` at mode 0640 so the owner's loader (`scripts/owner-io.sh
   env`) can take them through group `ea`; the secret goes in the
   owner-private `secrets.env` at mode 0600, never in `.env`. With no app
   registration yet, answer `skip` and have IT fill `docs/it-request.md`;
   run `setup` again when they answer.

3. **The chat values**, on `assistant` and `collaborator` only: the web chat
   (the default: its address, `WEBCHAT_PUBLIC_URL` unless you type
   another, into the owner-private `chat.json`; [Web chat](#web-chat))
   or Slack (the channel id and name and your member id into `.env`, the
   two tokens into `secrets.env`; SETUP.md, Slack).

4. **The phone push**, on `reviewer`, as the owner:
   `scripts/install/user_init.py --phase push` writes the owner-private `push.json`.

5. **The Claude login for `ea-bot`**, when Claude is in your answer, interactive: run
   `claude auth login`. Open the link it prints, sign in with the
   subscription the EA runs on, and paste the code back. Alternatively,
   run `claude setup-token` to create a long-lived token. The role
   stores this token in ea-bot's Claude settings. Renew the token
   yearly. `docs/macos-claude-binary.md` describes the same token on
   macOS. The login lives in the `ea-bot-claude` volume.

   **The Codex sign-in for `ea-bot`**, when Codex is in your answer:
   `codex login --device-auth` prints a link and a code. Open the link on
   any device and type the code there. The role also writes ea-bot's Codex
   settings, the same ones a host install has, and keeps a model you chose
   earlier. Both live in the `ea-bot-codex` volume.

   **Your own sign-in**, to Claude or Codex. Your mail is sorted apart from
   the assistant, so the AI that sorts it needs a second sign-in. You can
   leave it out ([Mail sorting](#mail-sorting)). It lives in the
   `owner-claude` or the `owner-codex` volume.

6. **The Microsoft sign-in**, as the owner, interactive:
   `preprocessor/graph_client.py` uses the settings from step 2. The
   device code flow prints a link and a code for any browser. The
   confidential flow prints a link to open on this machine and waits for
   the redirect on `localhost:8400`. The `setup` service runs on the
   host's network for this, like `signin`. After a confidential sign-in,
   the role aligns the requested scopes to what the app grants
   (`--align --write`). The token lands in `~/.ea/auth` as the owner's
   file.

6b. **The tone phase**, right after a successful Microsoft sign-in:
`scripts/install/user_init.py --phase tone` runs as the owner, who holds the mail
token. It writes the style baseline from your sent mail to a directory only the
owner can enter. Then `ea-bot` writes it into its config as
`writing-style-baseline.json`. If there is no sign-in, the step is skipped. The
weekly style sync does the same work once the token is available.

7. **Google Calendar**, when `~/.ea/auth/google_client_secret.json` is
   already in place (SETUP.md, Google OAuth app); otherwise the role prints the
   command for later ([Mail and calendar sign-in](#mail-and-calendar-sign-in)).

8. **The install overlay**, rendered as `ea-bot` and installed in the
   deployed tree as the owner ([Install overlay](#install-overlay)).

9. **The doctor**, as the owner:
   `ea-doctor.py --profile <yours> --expect-missing <names>`. The role's exit
   status is the doctor's. The expected misses are the EA-Managed calendar
   (SETUP.md, Google OAuth app: create it in Google Calendar and put its id in
   `scheduling-preferences.json`; a warning on `reviewer`) and whichever
   sign-ins you skipped. Everything else the doctor prints as a warning
   (systemd, `crontab.master`, the optional `EA_*` settings, the Google tokens,
   the deck builder) is the container's normal state. A FAIL names its fix.

Run `setup` again to change an answer. Each phase shows the current
value as its default and rewrites its file. A login that already
exists is kept. Finish with the command that setup prints last: each
container reads the answer about the AI when it starts. In a mode with a chat
the command names the bot's profile, since `up` leaves the bot as it was
without it.

**Without prompts.** `--answers FILE` takes every answer from a JSON file by key
(`scripts/install/user_init.py --answers`; `docs/install-testing.md` lists the keys, and
the role adds `ai` (`claude`, `codex`, `both-claude` or `both-codex`; without it the
recorded answer stays, and Claude is the first one), `chat-frontend` (`web` or `slack`),
`webchat-public-url`, `slack-owner-id` and `claude-login`). It asks nothing and skips the
sign-ins, which need a terminal.
Mount the file where the argument names it:

```bash
docker compose run --rm -v ./answers.json:/answers.json:ro setup --answers /answers.json
```

`ea-bot` reads a copy of the file with the secret keys removed
(`graph-client-secret`, the chat tokens). The owner's steps read the
same copy. Root writes the secrets. The install smoke runs the role
this way (`tests/install/docker-smoke.sh setup`, with
`tests/install/answers-reviewer.json`).

## Volumes

| Volume | Mounted at | Holds |
|---|---|---|
| `ea-data` | `/home/ea-bot/.ea` | `~/.ea` of a host install: config, state, the ledger, the auth directory, plugins. |
| `ea-private` | `/home/<OWNER_USER>/.ea-private` | The owner's secrets (`secrets.env`), the chat settings (`chat.json`), the web chat's store and pairing token, the plugin lock, logs and the generated crontab. Mode 0700. |
| `ea-bot-claude` | `/home/ea-bot/.claude` | ea-bot's Claude Code login, config file and session transcripts. |
| `owner-claude` | `/home/<OWNER_USER>/.claude` | Your own Claude sign-in, which sorts your mail. Mode 0700. Only in the `scheduler`, `setup` and `owner` containers. |
| `ea-bot-codex` | `/home/ea-bot/.codex` | ea-bot's Codex sign-in, settings and sessions. Only with `compose.codex.yaml`. |
| `owner-codex` | `/home/<OWNER_USER>/.codex` | Your own Codex sign-in, which sorts your mail. Mode 0700. Only with `compose.codex.yaml`, and only in the `scheduler`, `setup` and `owner` containers. |

`OWNER_USER` in `.env` (default `owner`) names the owner user in the
image. The same value sets the owner's home directory and the mount
point listed above.

The volumes outlive the containers. `docker compose down` keeps them.
`docker compose down -v` deletes them, and with them every token, the
ledger and the Claude and Codex sign-ins.

Use these named volumes, not bind mounts. The image holds each volume's directories with
their owners and modes, which are the same ones `scripts/install/setup-ea-user.sh` sets
on a host. Docker copies these directories into a new named volume. `init` stops with a
message when a volume belongs to the wrong user, rather than chown a tree that `ea-bot`
can change.

The code is in the image, not in a volume. `/opt/ea-system` holds the
owner's jobs and services. The bot, the mediator, the scheduler and the
`owner` role all run from it. Its parent directory belongs to root.
`/home/ea-bot/ea-system` is where the chat lanes start their Claude and
Codex sessions. Both directories belong to the owner, and no one else can write
them. No owner process runs code from the copy in ea-bot's home. ea-bot
owns the parent of that copy (`docs/security-model.md`, owner services off
the ea-bot tree).

## Claude login

`ea-bot` needs its own Claude login. The `setup` role asks for it. To do
it again later, run Claude Code as `ea-bot`:

```bash
docker compose run --rm agent claude auth login
```

Follow the link it prints and paste the code back. The login is kept in
the `ea-bot-claude` volume. From the web chat, `connect Claude` does the
same ([SETUP.md](SETUP.md#when-the-claude-sign-in-ends)).

Your own Claude, which sorts your mail, has a sign-in of its own
([Mail sorting](#mail-sorting)).

To log in without a browser on this machine, create a long-lived token
instead:

```bash
docker compose run --rm agent claude setup-token
```

Then set `CLAUDE_CODE_OAUTH_TOKEN` in ea-bot's Claude settings.
Follow the same steps that `docs/macos-claude-binary.md` describes
for macOS. The `setup` role does this when you choose the token. Claude
uses a token in these settings before any other login. When the token stops
working, put a new one there, or remove it and sign in with the first
command.

The image pins Claude Code by version and checksum. The first start turns
the self-updater off in ea-bot's settings. To move to a new version, see
[Upgrade](#upgrade).

## Codex

Codex runs each command of its work in a sandbox of its own. The sandbox
lets the command write in one folder and gives it no network. Docker's
default settings do not let Codex make that sandbox. So Codex needs an
allowance, and `compose.codex.yaml` holds it.

**To turn it on**, in the file `.env`, on Linux, Mac and Windows alike:

1. Take the `# ` off the start of this line. Is the line not there? Then
   add it, without the `# `:

   ```bash
   COMPOSE_FILE=compose.codex.yaml
   ```

2. Only on a computer with Ubuntu 23.10 or later, change the next setting
   to this, or add it when it is not there. Everywhere else, leave
   `unconfined`, or no line at all:

   ```bash
   EA_CODEX_APPARMOR=runc
   ```

3. Run setup and pick Codex:

   ```bash
   docker compose run --rm setup
   ```

4. Start the stack again with the command that setup prints last. With a
   chat it is this one. Without a chat, it has no `--profile assistant`:

   ```bash
   docker compose --profile assistant up -d --force-recreate
   ```

The same four steps add Codex to an install that runs on Claude. A chat that
runs answers nothing on Codex until step 4.

Setup offers each earlier answer as the default. For the AI question it
offers the one that does the work now, also when you changed that on the
chat's Models page. Press Enter to keep it. Another answer changes it.

**The check.** Setup runs one command in the sandbox and looks at what it
can reach. It needs no sign-in and asks no model. When the check does not
pass, setup says which line to change and stops. Your install stays as it
was. The containers that run the AI check again each time they start. When
the check does not pass there, no Codex turn starts, and `docker compose
logs bot` (or `scheduler`) says what to change. The doctor shows the same
in its row `codex: sandbox`. To run the check by hand:

```bash
docker compose run --rm agent python3 /home/ea-bot/ea-system/preprocessor/codex_confined.py check
```

| The check says | Cause | What to do |
|---|---|---|
| `No permissions to create a new namespace` | the allowance is not on | step 1, and step 2 on Ubuntu |
| `Failed RTM_NEWADDR` | Ubuntu lets only programs with a named profile make a sandbox | `EA_CODEX_APPARMOR=runc` |
| `is not the one that it came with` | the Codex in the image changed | `docker compose build` |
| `Failed to make / slave` | Docker's own AppArmor profile is on | `EA_CODEX_APPARMOR=unconfined`, or `runc` on Ubuntu |

**What it allows, and where.** The five services that can run a turn have
the allowance: `bot`, `scheduler`, `setup`, `agent` and `owner`. `init`,
`mediator` and `signin` keep Docker's defaults. No service is privileged and
none gets a capability. [security-model.md](security-model.md), "Codex in a
container", says what the allowance costs.

**The sign-in.** When the Codex sign-in ends, say `connect Codex` in the
chat and tap **Sign in** on the card (SETUP.md, When a Codex sign-in ends).
The new sign-in stays when the containers are made again. At the computer,
or without a chat, this command does the same:

```bash
docker compose run --rm agent codex login --device-auth
```

**The second sign-in** sorts your mail ([Mail sorting](#mail-sorting)).

**With an override file.** `COMPOSE_FILE` names every file that Compose
reads. With a `compose.override.yaml` (the Caddy example, say), name both:

```bash
COMPOSE_FILE=compose.codex.yaml:compose.override.yaml
```

On Windows, put a `;` between the two names.

**To go back to Claude**, run setup and pick Claude. Then put the `# ` back
and run the command that setup prints last.

## Mail sorting

**The second sign-in.** Your mail is sorted apart from the assistant, so the
AI that sorts it needs a sign-in of your own. Setup offers it after the first
one. With both Claude and Codex, it offers the one that sorts your mail, or the
one that does the work while mail sorting is off. It can be the same account.
You can leave it out: that AI then cannot sort your mail, and everything else
works. The doctor says so in its row `claude: sorting mail` or `codex: sorting
mail`. A local model that sorts your mail needs no sign-in.

One command makes this sign-in later, or again when it ends (the card in the
chat does not):

```bash
docker compose run --rm owner claude auth login            # Claude
docker compose run --rm owner codex login --device-auth    # Codex
```

The assistant's account cannot read it, and neither sign-in is copied to the
other. When it ends, Settings, Models says that you are signed out for sorting
your mail and gives the command. The mail that came in the meantime waits.
Settings changes back once that mail is sorted.

**Turn it on or off.** Setup asks whether to sort new mail as it comes in. Yes is
the default. It puts labels on each new message (categories in Outlook) and
moves or deletes nothing. The answer is `mail_tagger.enabled` in
`~/.ea/config/ea-config.json`. The scheduler has the job while it is `true`. An
update never turns it on. To change it later, answer the question again and
restart the scheduler:

```bash
docker compose run --rm agent python3 /home/ea-bot/ea-system/scripts/install/user_init.py --phase sorting
docker compose restart scheduler
```

A `mail_tagger.py tick` line of your own in `crontab.extra` stays, and the
scheduler then adds no second one.

## Config

On the first start, the `init` service copies the config templates into
`ea-data` and writes `EA_PROFILE` into the new `ea-config.json`. To
change the mode later, edit `ea-config.json` or run
`python3 preprocessor/ea_config.py set-profile <mode>`.

To replace a config file, copy it in and start again:

```bash
docker compose cp ./user-profile.json mediator:/home/ea-bot/.ea/config/user-profile.json
docker compose up -d
```

`init` runs on every `up`. It runs as `ea-bot`. When it finds a
copied-in config file (or `~/.ea/.env`), it rewrites that file as an
`ea-bot` file with mode 0640, readable by group `ea`.

Store secrets in `secrets.env` in the `ea-private` volume, not in
`.env`:

```bash
docker compose cp ./secrets.env mediator:/home/owner/.ea-private/secrets.env
docker compose up -d
```

`init` sets the owner and mode 0600 on `secrets.env`, `bot.env`,
`crontab.extra`, `chat.json`, `webchat-pair.token` and
`webchat-relay.json`. It sets the directory to mode 0700.

## A step by hand

The `setup` role is the normal path. Each of its steps can also be run
on its own later, as a single `docker compose run`, to apply a change
or to repeat a step that was skipped. The user who runs each step is
the file owner. The
[First run](#first-run-docker-compose-run---rm-setup) section describes
this split.

- **A config phase**, run as `ea-bot` through the `agent` service:

  ```bash
  docker compose run --rm agent python3 /home/ea-bot/ea-system/scripts/install/user_init.py --phase scheduling
  ```

  The phases are `identity`, `scheduling`, `inbox`, `autonomy`, `groups`, `deadlines`,
  `style`, `sorting`, `reimbursement`, `vip`, `state` and `summary`. The `push` phase runs as the
  owner, using `owner` in place of `agent`
  (`/opt/ea-system/scripts/install/user_init.py`). The `auth` phase does not run inside
  the container. It signs in as the user that runs it, so running it as ea-bot would
  place the client secret in ea-bot's own private directory. The `setup` role's own
  `.env` step and the owner's sign-in replace it. A finished `user-profile.json` can be
  copied in instead:

  ```bash
  docker compose run --rm -T agent sh -c 'umask 027; cat > /home/ea-bot/.ea/config/user-profile.json' < ./user-profile.json
  ```

- **`~/.ea/.env`**, the non-secret settings (`GRAPH_AUTH_METHOD`,
  `GRAPH_CLIENT_ID`, `GRAPH_AUTHORITY`, `GRAPH_REDIRECT_URI`,
  `GRAPH_SCOPES`, `EA_MODEL`, the `EA_SLACK_*` ids; the timezone comes
  from `TZ` in compose's `.env`), written as `ea-bot` and readable by
  group `ea` so the owner's loader can take its config keys:

  ```bash
  docker compose run --rm -T agent sh -c 'umask 027; cat > /home/ea-bot/.ea/.env' < ./ea.env
  ```

  The loader (`scripts/owner-io.sh env`) takes only the config keys
  from this file. It skips any secret it finds and prints a
  warning.

- **`secrets.env`**, the owner-private secrets (`GRAPH_CLIENT_SECRET`,
  the Slack tokens), written as the owner with mode 0600:

  ```bash
  docker compose run --rm -T owner sh -c 'umask 077; cat > "$HOME/.ea-private/secrets.env"' < ./secrets.env
  ```

- **The sign-ins**, run as the owner
  ([Mail and calendar sign-in](#mail-and-calendar-sign-in)): the
  `signin` service for the auth-code flow, the `owner` service for the
  device-code flow and for Google.

Then run `docker compose up -d`. The `init` service adopts a copied-in
file as ea-bot's (mode 0640) and renders the install overlay from the
new config. Each service installs the overlay at start.

## Install overlay

`CLAUDE.md` names no person and no institution. The install's own facts
(your name, the institution block of `user-profile.json`, the chat
streams, the sites and lists) live in the install overlay. The install
overlay is a file that holds install-specific facts.
`preprocessor/install_overlay.py` renders the install overlay from the
config. Claude Code loads the rendered file as `CLAUDE.local.md` beside
`CLAUDE.md` in the deployed tree.

The entrypoint does both steps at start, after `init` has put the config
in place:

1. `render`, as `ea-bot`: writes `~/.ea/config/CLAUDE.install.md` in the
   `ea-data` volume. `init` does this on every `up`.
2. `install --tree /home/ea-bot/ea-system`, as the owner, who owns the
   tree: copies it there as `CLAUDE.local.md`.

The tree is in the image, not in a volume. So `bot`, `agent` and `owner`
render again and install their own copy each time they start. After you
change `user-profile.json` or another config file, run
`docker compose up -d` and `docker compose restart bot`. A failed step is
logged and the service still starts. The chat prompts then carry the
overlay themselves.

## Mail and calendar sign-in

Sign-ins run as the owner. The tokens belong to the owner from the
start.

- **Microsoft Graph, auth-code flow** (the confidential client most
  universities provision). The flow waits for the browser's redirect on
  `localhost:8400`. Run it on the host's network:

  ```bash
  docker compose run --rm signin
  ```

  Open the link it prints in a browser on this machine.

- **Microsoft Graph, device-code flow** (where the tenant allows it):

  ```bash
  docker compose run --rm owner python3 /opt/ea-system/preprocessor/graph_client.py
  ```

- **Google accounts.** The setup prints a link. Paste the address your
  browser lands on back into the terminal:

  ```bash
  docker compose run --rm owner python3 /opt/ea-system/preprocessor/google_calendar_client.py --setup
  ```

The sign-ins write the token files as the owner, with mode 0600 or 0660 in the owner's own group.
The mediator reads these files, and `ea-bot` cannot. Sign in again in the container rather than
copying token files in from a host install. A copied file arrives as root, and `init` does not
change files in the auth directory.

## Modes and cron jobs

The scheduler writes its crontab at every start. It uses
`deploy/docker/crontab.py` and reads the mode from `ea-config.json`. Each
mode gets the same lines a host install of that mode gets. The same table
in `scripts/install/install_plan.py` defines these lines. SETUP.md, under
"Cron schedule", lists them:

- **Every mode:** ledger sync, the closure scrubber, the calendar reconciler, the digests, the
  outbound review, the nightly closure labels, the quiet-hours flush, and the health check
  (`sentinel.py check`, [RUNBOOK.md](RUNBOOK.md)).
- **The reports:** the morning briefing, the afternoon update, and the weekly audit. These follow
  `reports.schedule`, which accepts `weekdays` (the default), `daily`, or `none`. The value `none`
  leaves them to a manual run (`run-agent.sh morning-briefing --now`).
- **While drafting is on:** the weekly style sync and the monthly style analysis.
- **assistant and collaborator:** also the scheduling and priority checks, the intraday intake, and
  the deferred sends. These modes also include the web chat's nightly backup where the web chat
  runs. The `chat.json` in the `ea-private` volume names it. The snapshots stay in that volume, so
  they guard against a damaged store, not a lost volume. Copy the volume itself elsewhere to guard
  against a lost volume.
- **Mail sorting:** every two minutes, when `mail_tagger.enabled` in `ea-config.json` is `true`
  ([Mail sorting](#mail-sorting)).
- **Admissions filter and digest:** when `ea-config.json` enables `admissions_filter`. A host
  install adds these two by hand.
- **Plugins:** one line per schedule of each plugin in `~/.ea/plugins/`. A v1 plugin's own
  `plugin.json` decides its schedule. A v2 plugin is scheduled from the owner's lock
  (`plugins.lock.json` in the `ea-private` volume), so it needs an enabled, accepted entry there
  first:
  `docker compose run --rm owner python3 /opt/ea-system/scripts/ea-plugin.py install git:<url> --accept-capabilities`
  (`docs/plugins.md`). Owner plugins' cron jobs are the lines `ea-plugin.py cron-lines` prints.

To add your own lines, put them in `crontab.extra` in the `ea-private`
volume, then run `docker compose up -d` and
`docker compose restart scheduler`. The scheduler uses the file only when
it belongs to the owner and no one else can write it. `init` sets that.

The container does not include the nightly evals (they read git
history) or the browser token harvests of a host install.

## Web chat

In the `assistant` and `collaborator` modes the bot serves its own chat. The chat is a
web app you add to your phone's home screen (SETUP.md, Web chat; the contract is
docs/webchat.md). In Docker it needs no Tailscale. A TLS proxy you run puts it on an
HTTPS address. You sign in once per browser with the pairing token.

**Where it listens.** The bot binds port 8470 on every interface of its
own container. A proxy on the compose network reaches it as `bot:8470`.
Compose also publishes it on this machine's loopback as
`127.0.0.1:${WEBCHAT_PORT}` (default 8470) for a proxy on the host, and
on no other address. Inside the container the relay client and the
health check reach it on `127.0.0.1`. A request through the proxy or the
published port comes from the compose network, never from the
container's loopback, so it gets no loopback allowance. It must name the
public host in `Host` and, on a POST, carry the public `Origin`. So
`http://127.0.0.1:8470/chat/` in a browser on the host loads the page
but cannot pair. Open the chat at its public address.

**The settings.** Set the address before the first run, in `.env`:

```bash
WEBCHAT_PUBLIC_URL=https://tacitus.example.edu/chat
```

The `setup` role offers it as the default answer and writes the
owner-private `chat.json` on the `ea-private` volume:

```json
{
  "frontend": "web",
  "shadow": "",
  "web": {
    "bind": "0.0.0.0",
    "port": 8470,
    "base_path": "/chat",
    "public_url": "https://tacitus.example.edu/chat",
    "trust_tailscale_header": false
  }
}
```

**The address path.** The path of the address is the chat's base path
(`/chat` when the address has none). The proxy passes it unchanged. The
identity header is off: no tailscaled runs in the stack, so the pairing
token is the sign-in. To change the address later, or to add the web
chat to an install that runs on Slack (`--shadow` keeps Slack and
mirrors it, as webchat.md, Shadow mode describes), run the same seed as
the owner and restart the bot:

```bash
docker compose run --rm owner python3 /opt/ea-system/deploy/docker/chat_seed.py web --public-url https://tacitus.example.edu/chat
docker compose run --rm owner python3 /opt/ea-system/deploy/docker/chat_seed.py web --shadow
docker compose run --rm owner python3 /opt/ea-system/deploy/docker/chat_seed.py show
docker compose restart bot
```

Without `--public-url` the seed takes `WEBCHAT_PUBLIC_URL`. With
neither it keeps the address `chat.json` has.

**The store and the token.** Both live on the `ea-private` volume, in
the owner's 0700 directory: `webchat.sqlite` (the messages, mode 0600,
uploads beside it) and `webchat-pair.token` (mode 0600), which the bot
writes on its first start. The bot serves the web chat only when
`chat.json`, the directory and these files are the owner's with these
modes. On every `up`, `init` makes the directory 0700 and a `chat.json`,
token or relay key copied in the owner's at 0600. Otherwise `docker
compose logs bot` says `web chat: not serving:` and why, and the health
check fails. To read the token:

```bash
docker compose run --rm owner sh -c 'cat "$HOME/.ea-private/webchat-pair.token"'
```

Open the public address, paste the token when the app asks, and add the
app to the home screen. To sign every browser out, delete the token file
and restart the bot. It writes a new one, and the notification
subscriptions made under the old one are dropped.

```bash
docker compose run --rm owner sh -c 'rm "$HOME/.ea-private/webchat-pair.token"'
docker compose restart bot
```

**TLS in front.** A browser keeps the pairing cookie only over HTTPS,
and installs the app and takes notifications only there. The chat needs
an origin of its own (scheme, host and port). Serve nothing else on its
host name and port.

**What the proxy exposes.** The Caddy example below, as shipped, serves
the chat's pages and its sign-in page to anyone who can reach the host
name. On a public DNS name, the whole internet can reach it. The
pairing token is then the only lock on everything behind it. Anyone can
try tokens (the bot answers one try at a time, with a pause after each
wrong one) or hold connections open. Give the host name only the reach
you need:

- *Listen on one address.* `WEBCHAT_TLS_BIND` in `.env` sets the
  address that Caddy's ports are published on (default `0.0.0.0`, which
  means every address). Set it to the campus or VPN interface's
  address.
- *Allow only your networks.* Uncomment the `remote_ip` block in the
  `Caddyfile` and list the networks. Caddy sees the client's address
  only when Docker's port publishing preserves it. Docker's iptables
  path preserves it for IPv4. The userland proxy does not preserve it.
  Check the access log before you rely on this.
- *Require a client certificate.* The commented `client_auth` block in
  the `Caddyfile` admits only browsers that hold a certificate signed
  by your own CA. Each phone and browser needs one installed.
- *Limit each client's rate.* Caddy's stock image has no rate limiter.
  Adding one requires a custom build with a rate-limit module. nginx
  has a rate limiter, shown below.

The Caddyfile removes `Tailscale-User-Login`, `X-Tacitus-Relay` and
`X-Tacitus-Relay-Cards` from every request it passes on. Only tailscaled
and the bot's relay client set these headers, never a client on the
internet. On a host install, the bot caps the connections one address
may hold at 8 out of 64. Behind a proxy, every request comes from the
proxy's address. In that case, the setup role writes
`"peer_connections": 0` into the web block. The per-client limits belong
in the proxy.

- *Caddy on the compose network* (`deploy/docker/webchat-tls/`). Set
  `WEBCHAT_HOST` to the host name of `WEBCHAT_PUBLIC_URL`, then:

  ```bash
  cp deploy/docker/webchat-tls/compose.caddy.yaml compose.override.yaml
  docker compose --profile assistant up -d
  ```

  Compose reads `compose.override.yaml` together with `compose.yaml`, so
  the `webchat-tls` service starts with the bot. With Codex, `COMPOSE_FILE`
  in `.env` must name this file too ([Codex](#codex)). It publishes
  `WEBCHAT_HTTPS_PORT` (443) and `WEBCHAT_HTTP_PORT` (80). It keeps its
  certificates in the `webchat-tls` volume. It passes every request to
  `bot:8470` with the `Host`, path and body unchanged, and the event
  stream is unbuffered. For a public DNS name that reaches this machine
  on ports 80 and 443, Caddy gets a Let's Encrypt certificate and renews
  it automatically. For a certificate from your institution, mount its
  directory (the commented line in the compose file) and uncomment the
  `tls` line in the `Caddyfile`. A name under `.localhost` gets a
  certificate from Caddy's own authority. A browser warns about this
  certificate, so use it for testing only.
- *nginx on the host*, in the `server` block of the chat's host name with
  your certificate, proxying to the published port:

  ```nginx
  # in the http block: per-client limits, by the client's address
  limit_req_zone  $binary_remote_addr zone=tacitus_req:10m rate=10r/s;
  limit_conn_zone $binary_remote_addr zone=tacitus_conn:10m;

  location /chat/ {
      proxy_pass http://127.0.0.1:8470;   # WEBCHAT_PORT; no path here, so the path goes as sent
      proxy_set_header Host $http_host;   # the bot answers only for public_url's host and port
      proxy_set_header Tailscale-User-Login "";   # only tailscaled sets these
      proxy_set_header X-Tacitus-Relay "";        # only the bot's relay client sets these
      proxy_set_header X-Tacitus-Relay-Cards "";
      proxy_http_version 1.1;
      proxy_set_header Connection "";
      proxy_buffering off;                # the event stream
      proxy_read_timeout 1h;
      client_max_body_size 50m;           # uploads
      limit_req  zone=tacitus_req burst=40 nodelay;
      limit_conn tacitus_conn 8;          # each open tab holds one event stream
      # allow 192.0.2.0/24; deny all;     # only your networks
  }
  ```

- *`tailscale serve` on the host*, for an install on a tailnet:
  `sudo tailscale serve --bg --https=8444 --set-path /chat
  http://127.0.0.1:8470/chat`, with `WEBCHAT_PUBLIC_URL` the
  `https://<host>.<tailnet>.ts.net:8444/chat` it gives. Sign-in is still
  the pairing token: the bot never sees tailscaled's connection.

**Health.** The bot container's health check (the entrypoint's `health`
role, every minute, as the owner) asks the web chat for `/api/me` on the
container's loopback with no credential and wants its 401. `docker
compose ps` shows the bot `healthy`, and `docker inspect --format
'{{json .State.Health}}'` on its container keeps the last answers. A
chat block without the web chat passes. The bot also writes the time to
`bot-alive` in the `ea-private` volume every minute. On an install with
Slack alone, the scheduler's health check (`sentinel.py`) reads that time,
and alerts once it is more than 15 minutes old. With a web chat, it asks
the web chat over the containers' network. The doctor's `web chat:` rows
check the settings, the sign-in and the store:

```bash
docker compose run --rm owner python3 /opt/ea-system/scripts/ea-doctor.py --profile assistant
```

**The relay.** A phone that is not on the network the proxy serves can
reach the chat through a relay. The relay sees only ciphertext
(docs/webchat-relay.md). The bot's relay client makes outbound HTTPS
requests only. It does not need an open port. As the owner, create the
key file on the `ea-private` volume. Then add the `relay` block to
`chat.json`. Set the install id to the value the key file creation
printed. Include only `url` and `install_id` in the block. The key file
keeps its default location beside the store. Then restart the bot:

```bash
docker compose run --rm owner sh -c 'python3 /opt/ea-system/scripts/webchat-relay.py init --key-file "$HOME/.ea-private/webchat-relay.json" --relay-url https://relay.example.net'
docker compose run --rm owner python3 /opt/ea-system/deploy/docker/chat_seed.py relay --url https://relay.example.net --install-id <install id>
docker compose restart bot
```

Run `docker compose logs bot`. It should say `relay: connected`. Add a
phone or a computer from "Add a device" in the web chat at its public
address. Choose "Another phone" or "A computer" (docs/webchat-relay.md,
Owner steps, from step 6; the commands there run through
`docker compose run --rm owner`). `chat_seed.py relay --off` removes the
block.

## Upgrade

```bash
git pull                     # or a release: git fetch --tags && git checkout vX.Y.Z
docker compose build
docker compose up -d         # with a chat: docker compose --profile assistant up -d
```

Your `.env` stays as it is, so it has no line for a setting that is new. To
use Codex on an older install, add the lines that [Codex](#codex) names.

The updater (`scripts/update.py`, [updates.md](updates.md)) does not run
inside a container, because the code is already in the image. Running
`update.py check` inside a container still reports which signed release
is the newest on the channel.

The volumes keep the state, the config and the logins. The new code brings the
versions of Claude Code, Codex and supercronic that the image holds. Once a
month a workflow (`.github/workflows/image-pins.yml`) looks for newer ones that
have been out for two weeks, checks them against each vendor's checksums and
opens a pull request with the full CI. To merge it, a person reads the versions,
sees that the full CI has passed, presses **Approve workflows to run** on the
pull request and waits until the checks that this starts have finished: GitHub
holds the pull request's own checks until then. Claude Code moves only to a
version in its vendor's stable channel.

To move them yourself, run this and build again. It changes only the version
and checksum lines in the Dockerfile. Without `--write` it only says what is
newer. It needs `gpg`, for the vendor's signature on Claude Code's checksums:

```bash
python3 scripts/dev/bump_image_pins.py --write
```

To move a Python package, edit `deploy/docker/requirements.top`, run
`bash deploy/docker/lock.sh`, and rebuild.

## Differences from a host install

- **No systemd.** Restart the bot with `docker compose restart bot`. A
  runbook step that runs `systemctl restart ea-chat-bot` maps to this.
- **No deploy hook.** A commit does not change a running container. Build
  and `up` again.
- **No resident pane.** Chat runs one Claude session per topic, which is
  the default. The tmux resident is not started.
- **The web chat sits behind your TLS proxy**, not `tailscale serve`: the
  identity header is off and the pairing token is the sign-in
  ([Web chat](#web-chat)).
- **Debian packages** come from the trixie archive at build time. The base
  image, the Python packages, supercronic, Claude Code and Codex are pinned.
- **You choose the second sign-in**, of Claude or of Codex. Without it no
  mail is sorted, unless a local model does that work, and the doctor gives a
  warning or a note, not a failure. The card in the chat renews ea-bot's
  sign-in alone; a command renews yours ([Mail sorting](#mail-sorting)).

## Stage 2 (not built)

Stage 1 keeps a sudo rule inside the image: the owner may run any command
as `ea-bot`. Stage 2 replaces that rule with a runner service. The runner
service would run as `ea-bot` in its own container. It would take turn
requests from the bot over a Unix socket on a shared volume. A shared
volume is a directory that both containers can access. After stage 2,
neither the bot nor the mediator would have a way to start `ea-bot`
processes directly. The agent container would have no sudo at all. Build
stage 2 only after stage 1 has run for a full week.
