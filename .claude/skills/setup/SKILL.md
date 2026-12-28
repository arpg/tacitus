---
name: setup
description: Guided install of the EA system, the front door for a new user. Offers the browser setup page first, or asks here: the mode first, then the account questions one screen at a time, writes the config, runs the service-account and cron installers, ends with the doctor's checklist green, and asks the first three preference questions.
---

You are installing the EA system for the person in front of you. Work
from this repository as the invoking user; never as `ea-bot`. This skill
is the whole install: every question and every command is here.
`docs/SETUP.md` is the reference; when a step needs background (a portal's
screens, a file's keys, why a rule is shaped as it is) this skill names
the docs/SETUP.md appendix to read, by heading. Ask one question at a time
with the AskUserQuestion tool. Write each answer down before the next
question. Never guess a value the user has not given you.

## Read first: the invariants

You are a code-editing agent with write access to this repository. These
invariants come from `docs/security-model.md` and are not negotiable. If a
step fails, debug the cause; never "simplify around" it by weakening a
security check.

1. **ea-bot isolation is mandatory.** Do not remove, comment out, or add
   an opt-out to the startup FATAL in `ea-chat-bot.py` or `run-agent.sh`.
   If the bot refuses to start because the ea-bot user is missing, run
   the service-account installer (section 5); do not patch the check.
2. **Source code is read-only for ea-bot.** Do not `chmod g+w` `.py`
   files to resolve a Write-tool "Permission denied". That error is
   Layer 1 working as designed. Edit as the invoking user in the dev
   repo, never as ea-bot and never by relaxing the deployed copy.
3. **`~/.ea-private/secrets.env` is owner-private** (`chmod 600`, in a
   `0700` directory in the user's home). The chat credential and API
   secrets live there; ea-bot must not be able to read it. Do not loosen
   the mode or move a secret to a group-readable file to fix a read
   error; the read error is correct.
4. **No `EA_ISOLATION_MODE` env var, ever.** An earlier iteration had
   `auto`/`user`/`none` modes; any fail-open path invalidates Layer 1.
   Do not reintroduce it under any name, and do not suggest it.
5. **No platform-conditional isolation bypass.** `sudo -u ea-bot` works
   the same on Linux and macOS. If a Darwin-specific path fails (dscl,
   sudoers, Homebrew PATH), fix that path; never add an
   `if Darwin: skip` branch around the isolation call.

When in doubt, stop and ask the user. A ten-minute pause beats a silent
regression of the security model.

## Say why, every time

Before each question and each step the user types, say in one sentence
why you ask and how the answer helps: the question's entry in `WHY` of
`scripts/install/setup_questions.py`, or the `why` of the step in
`scripts/install/owner_steps.py`. Each section opens with a **Why:** for
the section: say it once, in your own words, when the section starts.

## How the commands run

Your Bash tool has no terminal: a command that reads an answer from the
keyboard fails there (Python's `input()` ends in EOFError). So:

- **Questions.** AskUserQuestion is multiple choice. For a name, an
  address, an id or a link, offer the likely values you know (the domain
  of the work email, the detected timezone) and tell the user to pick
  "Other" and type the value.
- **Answers files.** `scripts/install/user_init.py` never asks you anything: write the
  answers to `~/.ea-private/answers-<phase>.json` (mode 600;
  `mkdir -m 700 -p ~/.ea-private` first), then run
  `python3 scripts/install/user_init.py --answers ~/.ea-private/answers-<phase>.json --phase <phase>`.
  The keys are in docs/install-testing.md; `tests/install/answers-reviewer.json`
  is a complete example. Delete a file that holds a secret once its phase
  has run.
- **`scripts/install/setup.sh`** sees no terminal and runs non-interactive by itself: it
  never signs in and never asks. It prints the sign-in command for the
  user instead, and installs the cron lines only with `--install-cron`.
- **Steps the user types.** `python3 scripts/install/owner_steps.py list
  --mode <name>` prints the steps that need the user's own password,
  browser, phone or IT group, in order, each with where it runs and why;
  the setup page and docs/INSTALL.md show the same list, so never restate
  it. A `!` line typed in this prompt shows its output here but cannot
  read a key: only the steps the list places in Claude Code go there. The
  others fail with a `!` (`sudo: A terminal is required to authenticate`):
  ask for a second terminal in this directory, keep it for the install,
  and run them there. Give the exact line, wait for the user to say it is
  done, run the read-only check named with it, and go on only when it passes.
- **The browser page, offered first.** Ask whether they would rather
  answer on a setup page in a browser (recommended) or here. For the
  page, run `python3 scripts/install/setup_web.py` with
  `run_in_background` (`--bind <tailscale ip -4>` for a phone or laptop
  on their tailnet) and give the user the printed address with its `#t=`
  token, to them only. It asks the first-run questions of sections 1, 2,
  3 and 6, writes every other question's default, and shows the full list
  under More questions; it writes the same files and signs in to nothing
  (docs/setup-web.md). After they press Done, run section 0 and go on.

## 0. Resume

**Why:** a second run must not ask again what a first run answered.
Before the first question, read what an earlier run left behind and
skip every question it answered. Each section writes a value this list checks:

- First run `test ! -L ~/.ea || test -r ~/.ea/config || echo "log in again"`. When it prints `log in again`,
  this login is older than the root step and every check below is wrong: do "Log in again" of section 8, stop.
- `/opt/ea-system/.deployed-commit` exists: the root step of section 8 is done, and section 8 goes on after
  "Log in again". When an earlier run left a mailbox out, section 3 counts as done and 7b connects it.
- `test -f ~/.ea-private/option-c && echo "option c"` prints `option c`: section 3 is done for that Outlook
  mailbox. While it is not connected (below), section 8 connects it after "Log in again", or 7b does when it
  was left out.
- `~/.ea/config/ea-config.json` has `"mail_tagger"`: the question about sorting new mail in section 3 is answered.
- `~/.ea/config/ea-config.json` has `"profile"` and `"acknowledged"`, and `list-digests.json` is beside it
  (`setup.sh` ran): section 1 is done. With the second missing, its notice is still owed; with only the third
  missing (the browser page records the two), only its `setup.sh` run.
- `~/.ea/config/user-profile.json` has a real `name` and `email` (no placeholder): section 2 is done; its
  `institution` block has `domains` and `video.platform`: 2b is done.
- A mailbox is connected: section 3 is done, but ask its question about regulated data for each connected
  mailbox now. On a yes or a "not sure", do what section 7b says for a mailbox that is already connected. One
  is connected when `~/.ea/auth/msal_token_cache.json` exists, a `~/.ea/auth/google_token_*_gmail.json` exists, or
  `python3 preprocessor/graph_actions.py list-mail --folder inbox --top 1 | grep -q '^\[' && echo connected`
  prints `connected` (it shows no mail). Ask too whether an earlier run left a mailbox out: 7b connects it.
- `~/.ea/config/scheduling-preferences.json` names an `ea_managed_calendar.calendar_id`, and
  `user-profile.json` has a `drive_accounts` list (empty when they keep no Docs in Google), or the user said
  they never use Google: section 4 is done.
- `id ea-bot` answers and `/home/ea-bot/ea-system/CLAUDE.local.md` exists: section 5 is done.
- `~/.local/share/ea-system/models` has a word in it, or `command -v codex` prints no path, or the `Hosted model`
  line of `python3 preprocessor/model_routing.py show` lacks `(not chosen yet)`: section 5b is done.
- `python3 scripts/ea-doctor.py --profile <name>` prints no FAIL: only sections 8 and 9 remain.
- `python3 preprocessor/onboarding.py ask --count 3` prints nothing new: section 9 is done.

Tell the user in one line which sections you found done, then start at
the first one that is not.

## 1. Mode

**Why:** the mode sets how the user works with the EA, so it decides
which sections apply. Ask it first, before any other question, unless
`/setup` started with `--profile <name>` (`./install.sh --profile`): then
say which and go on. Offer these three word for word; recommend `assistant`:

- `reviewer`: No chat. It reads your mail and calendar, leaves reply drafts in your mailbox, and writes you a report when you want one.
- `assistant`: One chat on your phone. It drafts replies, finds meeting times and asks before anything goes out.
- `collaborator`: The assistant, plus a separate chat room for each big project.

`reviewer` has no chat, buttons, holds or events: the user works in the Claude
Code shell (with `codex` alone in 5b's record there is none: say that they cannot ask it anything there), sends drafts from Outlook and reads reports in
`~/.ea/state/reports/<agent>-latest.md` (a phone push when set up). A chat
mode adds the chat (the web chat or Slack): the EA channel, the DM with the
Send and Create buttons, scheduling and digests in the same app, the resident
and plugins; `collaborator` adds project and session rooms. For `reviewer` ask
two more: leave reply drafts in the mailbox (default yes; no means it only
reads and reports), and when the report comes: `weekdays`, `daily` or `none`
(only when asked). A report comes any time: `./run-agent.sh morning-briefing --now`.

Then show the notice: print the "Your responsibility" paragraph of
`README.md` word for word and ask whether they have read it and accept that
what the EA sends and files under their name is theirs. On anything but a
yes, stop; `/setup` resumes when they are ready. Never shorten the paragraph
or answer for them. On a yes, run
`./scripts/install/setup.sh --profile <name> --acknowledged` (`reviewer`:
add `--reports <answer>`). It installs the Python packages, copies every
config template into `~/.ea/config/` (a file already there is kept), records
the mode and the acknowledgment date in `ea-config.json`, and saves the cron
lines without installing them. Run it now, while `~/.ea` is still the user's
own directory, and never write `ea-config.json` by hand before it: the
template would be skipped. Then print the user's steps (How the commands
run) and say how many ask for a password. A reviewer with no drafts: then
`answers-profile.json` (`profile`, `acknowledged`, `"drafting": false`,
`reports`) and the `profile` phase. From `reviewer` to a chat mode later:
`./scripts/install/setup.sh --profile <name>` and section 6; between the
chat modes, `python3 preprocessor/ea_config.py set-profile <name>` is the
whole switch. `python3 preprocessor/ea_config.py features --profile <name>`
prints what the mode turns on. The table is docs/SETUP.md "Choose a mode".

## 2. Identity (all modes)

**Why:** the EA signs, sorts and drafts under this name, in this zone.
Ask, one at a time: full name, work email (each an "Other" answer), the
kind of work (`work-kind`: academic for teaching or research, else general;
it picks the pack, SETUP.md "Packs"), then the home timezone: offer the
machine's zone (`timedatectl show -p Timezone --value`, or `readlink
/etc/localtime` on macOS) and "Other". These are the first-run questions;
every other identity and scheduling question keeps its default and is
asked later (`LATER` in `scripts/install/setup_questions.py` says where).
Working hours are asked once, in section 4. Write the first three to
`answers-identity.json` and run the `identity` phase, then `timezone` to
`answers-scheduling.json` and the `scheduling` phase. Check: `python3
tests/validate_config.py` names no placeholder in `user-profile.json`. The keys of every config file are in docs/SETUP.md
"Config files". Last, their email signature (paste it, or skip): docs/SETUP.md "Email signature".

## 2b. Institution (all modes)

**Why:** these facts say which mail is internal and where a first email
never goes on its own. CLAUDE.md names no institution; the `institution`
block of `user-profile.json` carries it (`preprocessor/institution.py`
documents every key). The identity phase writes it with its defaults:
the work email's domain as the internal domain and the safety-rail
domain (the EA never sends a first email outside it on its own), Zoom,
no meeting link. Say so in one line. Only when the user wants to change
one, add `institution-name`, `institution-domains`,
`institution-safety-rail-domain`, `video-platform` or `video-link` to
`answers-identity.json` and run the phase again. It writes `name`,
`domains`, `safety_rail_domain`, `video.platform` and `video.link`, and
the link again as the top-level `zoom_link`, which the Create button
reads. For an install at the worked example's institution,
`config/examples/cu-boulder/user-profile.json` holds a complete block.
The root step (section 8) carries these facts into
every Claude session through the install overlay.

## 3. Your accounts (all modes)

**Why:** the EA reads only the accounts the user picks, after their sign-in. Never ask where their mail is:
offer the numbered list `python3 scripts/install/setup_accounts.py` prints (the setup page's list) with
AskUserQuestion, multiSelect, "Other" typed as `kind:address` (`outlook:you@example.edu`); a "Not yet" row
says why. On a Mac whose Mail or Calendar was not read, say which app macOS will name and why (the list prints
it), ask whether macOS may ask, and on a yes run `--ask-mac`; end setup with the removal line it prints. With
two or more picked, ask whose mail the EA works on.

**Regulated data, asked before any sign-in** of this section or section 4, also after the setup page: ask
whether a picked mailbox holds data that rules keep off outside services (student records, health information,
export-controlled work). On a yes or a "not sure", leave that mailbox out for now: out of `accounts` here, out
of `google-calendars` in section 4 (after the setup page, also out of `calendars` in
`scheduling-preferences.json`), and no sign-in to it. Say: "That mailbox needs extra protection first: an AI
model that you or your organization runs. I can switch the protection on only after the step that asks for
your computer's password, near the end. We set up the rest now and come back to that mailbox after it." With
no other mailbox, go on to section 4. After section 8, section 7b does the steps and then connects it.

Then write `accounts`, `mail-account` and each picked kind's answers below to `answers-auth.json`, run `auth`,
delete the file. Neither kind: the list's Discussions link.

**Outlook.** Ask whether they have an app registration for the EA in their
organization's Microsoft 365 tenant (most do not and cannot make one):

- Yes: ask for the application (client) id, the tenant id and the client secret ("Other" answers), and whether
  the tenant allows public client flows (then `device_code` needs no secret). Add `graph-auth-method`
  (`confidential` or `device_code`), `graph-client-id`, `graph-tenant-id`, `graph-client-secret` (confidential
  only; it goes to `~/.ea-private/secrets.env`), `"graph-sign-in-now": false` and
  `"google-calendar-now": false`. The sign-in is a step the user types:
  `! python3 preprocessor/graph_client.py --align --write` (`confidential`: a link, the redirect on
  `localhost:8400`, the scopes aligned to the app) or `! python3 preprocessor/graph_client.py` (`device_code`:
  a link and a code). Both: docs/SETUP.md "Microsoft Graph app registration".
- No: two paths (AskUserQuestion). **Ask IT**, the lasting one: fill in `docs/it-request.md` with them, have
  them send it, stop and tell them to re-run `/setup` when IT answers (section 0 resumes here). **IT will not
  register one**: say what docs/SETUP.md "Option C: no registration (outlook-web-auth)" does, from its first
  paragraph, and ask whether their organization allows it; unless it is a clear yes, ask IT. On a yes, record
  it: `mkdir -m 700 -p ~/.ea-private && touch ~/.ea-private/option-c`. Say in one line that its sign-in comes
  after the step that asks for their computer's password, and go on: it is not used before that, so section 8
  has its steps and its check. Only when 7b sent you here, do them now.

**Gmail holds the mail.** Add `"gmail-sign-in-now": false` and, when
`python3 preprocessor/published_apps.py gmail-labels` prints `asked` and the account has no sign-in,
`"gmail-labels"` (ask its question). Then section 4's Google OAuth app (Gmail API on); the sign-ins are the
lines the phase printed. Check: the doctor's `auth: gmail sign-in` row.

**Sort new mail?** Ask it after `auth`, yes by default: "Sort new mail as it comes in? I put labels on each new
message (categories in Outlook), such as needs-reply. I move and delete nothing. It uses your Claude or Codex plan,
or your own model if you have one." Write `"mail-sorting"` (true or false) to `answers-sorting.json` and run the
`sorting` phase. Do not ask when the mailbox takes no labels (Gmail without label changes, Apple Mail), a reviewer
install drafts nothing, or on a Mac that works with Claude and not Codex: a scheduled job there cannot open Claude's
sign-in. The phase prints one line when it does not ask; tell them that line.

## 4. Google Calendar and Drive (all modes, recommended)

**Why:** a Google calendar counts as busy time only after its account signs in, and a Google Docs link in mail
opens only with a Drive sign-in. Ask whether they use Google Calendar, Gmail or Google Docs. Skip this section
only if they say they never use Google. Otherwise walk them through docs/SETUP.md "Google OAuth app": a Google
Cloud project, the Calendar API, the Google Drive API (and the Gmail API when the EA drafts there), the
consent screen **published** ("In production": in "Testing" status Google ends the refresh tokens after 7
days), a Desktop OAuth client, its JSON saved as `~/.ea/auth/google_client_secret.json` (mode 600). Ask for
each Google account to read ("Other"), add them as `google-calendars` beside `timezone` in
`answers-scheduling.json`, and run the `scheduling` phase again. Then the Google sign-in for all of them, a
step the user types in the second terminal (it asks them to paste the address the browser lands on):
`python3 preprocessor/google_calendar_client.py --setup`. Check:
`python3 preprocessor/google_calendar_client.py --test`.

Then the EA-Managed calendar (docs/SETUP.md "The EA-Managed calendar"): ask them to create a secondary Google
calendar named `EA-Managed`, paste its id into `ea_managed_calendar` of `scheduling-preferences.json`, and run
`python3 preprocessor/owner_trust.py seed --calendar` as the user: the mediator allows button-free writes only
to the id in the owner-private `~/.ea-private/calendars.json`, never to one read from ea-bot's config. Ask for
their working hours (the one time this install asks) and have them add one recurring `wh Working Hours` event
there; without it the solver has no rule store and no place to hold time. It is required on `assistant` and
`collaborator` and optional on `reviewer`.

Google Drive (docs/SETUP.md "Google Drive") is not a first-run question: say in one line that a Google Docs
link in their mail opens once they sign in, later. In a chat mode the user says
`connect Google Drive <account>` in the chat and follows the link, with no terminal. Only when the user names
accounts now, write them as `drive-accounts` in `answers-drive.json` with `"google-drive-now": false` and run
the `drive` phase; on `reviewer` the sign-in is then a step they type in the second terminal:
`python3 preprocessor/drive_client.py setup --email <account>`. Check:
`python3 preprocessor/drive_client.py test`. Say that the scope is read only. An "access blocked" answer means
the Workspace administrator must allow the app: say so in one line and go on.

## 5. Service account and permissions (all modes)

**Why:** a message that tricks the EA must not reach the user's files, tokens or Send button.
`./scripts/install/setup.sh --profile <name>` ran in section 1; run it again only if the mode changed. The
service account, the install overlay and, with Claude in 5b's record, ea-bot's Claude login are part of the
one root step (section 8), which comes after the chat answers of section 6: nothing to type here. What each script does,
and the sudoers rule, are docs/SETUP.md "The service account". Do not weaken a permission to get past an
error.

On macOS the root step takes the macOS order (`deploy/apply-host-macos.sh`):
`scripts/install/setup-ea-user-macos.sh` creates `ea-bot` with `dscl`, moves `~/.ea` into ea-bot's home and
installs the sudoers rule and, with Claude, ea-bot's own Claude Code. Check after it:
`id ea-bot && test -L ~/.ea && sudo -n -u ea-bot true`. After it `~/.ea/config` belongs to `ea-bot`, and a
later `./scripts/install/setup.sh` run writes it as `ea-bot` through that rule. ea-bot has no keychain, so its
Claude login is a year-long token in ea-bot's settings (docs/macos-claude-binary.md); the doctor's
`ea-bot: Claude login` line is the check. A token login (the root step runs `scripts/install/ea-bot-token.sh`)
loads no claude.ai connector; the EA's own Google clients need none (section 7).

The install overlay (docs/SETUP.md "The install overlay") is a part of the root step too: `render`, as
`ea-bot`, turns the config into `~/.ea/config/CLAUDE.install.md`; `install`, as the invoking user who owns the
deployed tree, copies it there as `CLAUDE.local.md`, which every Claude session loads. After a later change to
`user-profile.json`, run both again by hand. The Linux form:

```bash
sudo -u ea-bot /usr/bin/python3 /home/ea-bot/ea-system/preprocessor/install_overlay.py render
python3 preprocessor/install_overlay.py install --tree /home/ea-bot/ea-system
```

You run both: the sudoers rule lets the invoking user run any command as `ea-bot` without a password. On
macOS, use `/Users/ea-bot` and the Homebrew Python (`/opt/homebrew/bin/python3`; Apple's is 3.9); the other
differences are docs/SETUP.md "macOS notes". The doctor's two `install overlay` lines confirm both steps.

## 5b. Claude or Codex (all modes)

**Why:** the EA works with the AI the user pays for, and no step may ask for the other one. Read what install.sh
recorded: `cat ~/.local/share/ea-system/models`.

- `claude`: ask nothing. Say in one line that Claude does the work.
- `codex`: ask nothing. The EA works with Codex alone: no step asks for a Claude login. When install.sh did not
  show it, read them the list in docs/SETUP.md "Claude or Codex".
- `claude codex`: ask nothing. `~/.local/share/ea-system/harness` names the one that does the work.
- Nothing: without the Codex CLI (`command -v codex` prints no path) ask nothing and say that Claude does the
  work. Else ask "Which AI should do the work?" with the two answers below; it is the plan they would rather use.
  Write the answer, one word, to that `harness` file. Then for Claude write `claude` to the `models` file beside
  it, for Codex run `bash deploy/models.sh add codex`:

- `Claude`: Claude does the work, on your Claude plan.
- `Codex`: Codex does the work, on your ChatGPT plan.

Ask nothing else about models: no task by task choice, no preset, no model of their own (7b). The
record is the whole of this section: the sign-ins of section 8 give the work to the one it names. With Codex,
alone or beside Claude, the user signs in to it twice, with one ChatGPT account: in their own account
(`codex login`, or `codex login --device-auth` on a computer without a screen; it can sort their mail) and in the EA's. Say so before the first. The second waits for the root step of section 8 on a first install; the
user types it, for a link and a code: `! bash deploy/enable-codex.sh`. It gives ea-bot its own Codex, signs it
in, tests it and, when Codex is the pick, gives it the work. On a stop it prints what to do; with Codex alone the
EA does no work until it ends well. Check: `model_routing.py show` names the pick on its `Hosted model` line.
Settings, then Models, in the chat changes it once both are set up.

## 6. Chat platform (assistant and collaborator)

**Why:** the chat shows the drafts and buttons; the platform decides who stores them. Ask once which chat platform
they want, and recommend the web chat: the bot serves it itself, as an app on their phone over their tailnet, with
no chat server, and every message, file and card stays on this machine. Slack is acceptable when they accept that
everything the EA shows them, drafts and quoted mail included, is stored by Slack. The comparison is the "Choosing
a chat platform" table in docs/INSTALL.md. The answer goes in `answers-chat.json` as `"chat-platform"` (`web` or
`slack`), and the `chat` phase records it in the chat block.

For the web chat, docs/SETUP.md "Web chat": Tailscale on this machine and their phone. Offer this machine's
tailnet name (`Self.DNSName` in `tailscale status --json`, without the last dot) and their login (`tailscale whois
<this machine's tailnet IP>`), each with "Other", as `web-chat-host` and `web-chat-login` in the same file, then
run the phase. It writes the `web` block: port 8470, base path `/chat`, `public_url` `https://<name>:8444/chat`,
`tailscale_login`. The root step in section 8 publishes it with `tailscale serve`, on Linux and macOS. Check:
`tailscale serve status` lists `/chat`. The root step has them type the address, the port and the login back on
its one screen, then copies the block to `~/.ea-private/chat.json`; the doctor's `web chat:` rows then pass.
Pairing is theirs alone (the `phone` step).

For Slack, run the phase first, then docs/SETUP.md "Slack" end to end: the
app and its scopes, its icon (`assets/tacitus-avatar.png`, uploaded by
hand), Socket Mode, the event subscriptions, the app-level token, the
private channel. Ask for the bot token, the app token, the channel id, the
channel name and the user's member id, and write `EA_SLACK_CHANNEL_ID`,
`EA_SLACK_CHANNEL_NAME` and `EA_SLACK_OWNER_ID` to `~/.ea/.env` (0640) and
`SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` to `~/.ea-private/secrets.env`
(0600); the `auth` phase does the same from `slack-bot-token`,
`slack-app-token`, `slack-channel-id`, `slack-channel-name-env` and
`slack-owner-id` in its answers file. The scopes the doctor checks are the
ones the bot calls.

The bot service comes in section 8, from the same root step that
hardens the install (docs/SETUP.md "Services"); `scripts/install/setup.sh` writes no unit.

## 7. Claude Code connectors (optional)

**Why:** a fallback only, and only with Claude: the EA's own clients read Gmail, Calendar and Drive. The claude.ai connectors come
only with a browser login of ea-bot's Claude account; a token login (the root step, section 8) loads none, and
then this section does not apply. Under a browser login the user enables them in claude.ai Settings > Connectors
as that account. Check, as ea-bot:
`sudo -n -u ea-bot env HOME=/home/ea-bot /home/ea-bot/.local/bin/claude mcp list` (docs/SETUP.md "Claude Code
connectors"). Do not enable the Gmail connector for a mailbox with regulated data (section 3).

## 7b. Advanced: a model of their own (skipped by default)

**Why:** an owner who runs a model of their own can have it write the bodies. Skip this section: do not offer
it. Run it only when the user brings it up themselves (a model they run or host), or after section 8 for a
mailbox with regulated data that section 3 left out. The commands work only after the root step of section 8;
before it they refuse and say so. Ask for its https endpoint, the model name and the API key: the
`REMOTE_LLM_API_KEY=` line into `~/.ea-private/secrets.env`,
`python3 preprocessor/remote_llm.py init --endpoint <https URL> --model <name> --drafting remote`, then
`python3 preprocessor/remote_llm.py ping`. Say that on a new install a chat message they type then reads any
mail in full, and scheduled runs do too while the mail gate is off. Else do not offer the file's other
switches (docs/SETUP.md "Remote writer", `docs/llm-lanes.md`).

For a mailbox with regulated data, go through docs/remote-llm.md "A mailbox with regulated data" with them
before it is connected, in its order: `python3 preprocessor/remote_llm.py set mail enforce`,
`python3 preprocessor/remote_llm.py set chat_reads off`, the keep list, no Gmail connector on the Claude
account. With no model of their own, or a step they cannot do, the mailbox stays out: say so in one line. When
each step is done, connect it: section 3 with every picked mailbox in `accounts`, its sign-in, and section 4
for a Google one. When its Option C plugin was stopped (below), do not install it again: run
`python3 scripts/ea-plugin.py enable outlook-web-auth`, then they type its `login`. Then they type
`sudo bash deploy/harden-permissions.sh` in the second terminal (on macOS
`sudo launchctl kickstart -k system/org.ea-system.ea-mail-mediator`), so the mail service reads the new
settings. The backfill of older Outlook mail comes after that.

If that mailbox is already connected, stop, and say that what a hosted model read before now stays read.

- After the root step: do the same steps now, before the next scheduled run or chat message. When a step
  cannot be done, take the sign-in away.
- Before the root step: take the sign-in away first, because the root step starts the scheduled runs and the
  chat before the steps can run. The mailbox is then one that section 3 left out: the root step, "Log in
  again", the steps, then connect it as above.

**Take a sign-in away** as docs/remote-llm.md "A mailbox with regulated data" lists it for that mailbox, and
ask first. With Option C (outlook-web-auth) the plugin stops before its file goes, since it signs in again by
itself; run `rm -f ~/.ea-private/option-c` too, so that section 8 leaves the mailbox out. A Google mailbox has
one file for mail, one for the calendar and one for Drive. After the root step they then type the mail service
line above, and you check that the files are still gone.

## 8. Acceptance

**Why:** the services move to a tree the EA cannot change, and the doctor proves each part works. This is the
one root step, on Linux and on macOS, which the user types in the second terminal:
`sudo bash deploy/apply-host.sh`. On Linux, in order, and only where its check finds a step missing, it
creates the service account (`scripts/install/setup-ea-user.sh`, which turns mail mediation on), renders the
install overlay, signs ea-bot in to Claude with a year-long token (it prints a link to approve, then asks for
the code and the token; with Codex alone this step is not there), publishes the web chat, hardens the install (`deploy/harden-permissions.sh`: the
owner-owned tree at `/opt/ea-system`, the owner-private files, the bot's system unit in a chat mode), installs
the cron lines and runs each root script the boundary audit finds missing (docs/SETUP.md "Hardening"). Before
the first change it shows every value on one screen: the user types back the ones that decide who can press
Send and answers yes for the rest. Each step says what it does and why; a failed step names its own script,
which also runs alone. A bot line `the chat setting <NAME> is not set` sends you back to section 6. Check:
`id ea-bot && test -L ~/.ea` and `test -f /opt/ea-system/.deployed-commit`. Then "Log in again" below. After
it, in a chat mode `systemctl is-active ea-chat-bot`, and
`python3 /opt/ea-system/scripts/boundary-audit.py --dry-run` prints no FAIL. Then the Codex step, when
Codex is in 5b's record.

On macOS the same command, typed in the same second terminal, takes the macOS order
(`deploy/apply-host-macos.sh`) behind the same one screen: the service account
(`scripts/install/setup-ea-user-macos.sh`), the install overlay, ea-bot's Claude login (with Claude), the web chat's
`tailscale serve` line, the hardened services (`deploy/macos/install-services.sh`: the owner-owned
`/opt/ea-system`, the owner-private files and the LaunchDaemons, the mediator always and the bot only with a
chat platform), mail mediation (`deploy/enable-mail-mediation.sh`) and then the cron lines (docs/SETUP.md
"launchd"). Check: `id ea-bot && test -L ~/.ea`. Then "Log in again" below. After it, the doctor's `service:`
line for the mediator passes, `sudo -n -u ea-bot test -r /Users/ea-bot/.ea/auth/msal_token_cache.json` fails
(ea-bot can no longer read the Outlook token; for Option C the file is `manual_token.txt`, after its steps), and `crontab -l` shows the `run-agent.sh morning-briefing` line
under `/opt/ea-system`. Then the Codex step here too, when Codex is in 5b's record.

**Log in again**, on Linux and on macOS, before the doctor, the briefing and 7b. The root step gave the
assistant's files to its own account, and they open only to a login made after that. Run
`test -r ~/.ea/config && echo readable`. When it prints `readable` (on a Mac it often does at once), go on.
When it prints nothing, no check below is true and no answer can be saved, so stop here. Say: "Setup is almost
done. Close your windows, log out of this computer and log in again. Then start setup again; it goes on from
here." When it prints nothing after that too, have them restart the computer. Do not work around it with
`sudo` or `newgrp`.

**Option C.** When section 3 recorded it, Outlook is not connected yet and that mailbox was not left out,
connect it now: the five steps of docs/SETUP.md "Option C: no registration (outlook-web-auth)". They type the
install and `login` with `!`, and step 5, which asks for their password, in the second terminal: it must end
with `can no longer send mail or read the raw tokens`, not with `armed`. Check: the `list-mail` line of
section 0 prints `connected`.

Then run `python3 scripts/ea-doctor.py --profile <name>` and fix every FAIL it prints, using the fix text next
to each; each fix names the docs/SETUP.md appendix for its check, and docs/SETUP.md "Troubleshooting and the
doctor's checks" maps every check name to one. Warnings about features the mode does not use are expected. So
is a missing sign-in of a mailbox that section 3 left out: do not sign in to it here.

Finish by running one briefing by hand, `./run-agent.sh morning-briefing --now` (`--now` skips the 4 AM gate),
and showing the user where the report landed: the EA channel in a chat mode, on `reviewer`
`~/.ea/state/reports/morning-briefing-latest.md` and the phone push when one is configured.

For `reviewer`, offer the phone push once (docs/SETUP.md "Phone push"): they install the ntfy app and pick a
long random topic; `answers-push.json` (`"push-configure": true`, `push-topic`) and the `push` phase write
`~/.ea-private/push.json`; `python3 preprocessor/push_notify.py test` proves it.

Say three lines: the mode installed, where the EA talks to them, and the one command that re-runs the
checklist. When section 3 left a mailbox out, do section 7b now. Then go on to section 9.

## 9. First week

**Why:** the EA learns preferences from the user's words, not guesses. Run
`python3 preprocessor/onboarding.py ask --count 3`: it prints the first three preference questions, each with
an `id`. Ask them one at a time with AskUserQuestion, as free text ("Other"), in the user's own words. After
each answer, record it before the next question:

```bash
python3 preprocessor/onboarding.py answer --id <id> --text "<their words>"
```

Do not paraphrase the answer; the text is the rule in their words. A scheduling answer (`protected-days`) is a
standing rule for drafts and the briefing; the scheduler skips a block only when it is an `nm` event on the
EA-Managed calendar (section 4), so say that once. If it prints no question, say so and end the install here.

When the three are recorded, tell the user: the morning briefing asks one more question each day for a week,
at the end of the briefing; they answer in the thread (or in the shell on `reviewer`), and saying "stop the
questions" ends the series at any time. That is the last thing the install says.
