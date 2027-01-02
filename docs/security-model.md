# Security model

Tacitus reads your mail and calendars and drafts in your name. It can
draft replies, stage events and keep its own records. It **cannot send
mail, invite anyone, move or delete an event, delete mail or publish
anything** until you tap the button on its card in the chat. That limit
is not a rule the model is asked to follow. The model runs as a
separate Unix user, `ea-bot`, which cannot read your mail tokens and
holds no chat credential, so it has nothing with which to send or to
press a button (Layers 1 and 5 below).

This page is the design: the threat model, each protection, how it
works, what it does not cover, and how you check that it is in effect.
The data flow and prompt construction are in
[ARCHITECTURE.md](ARCHITECTURE.md). The steps only you can take are in
[security-owner-steps.md](security-owner-steps.md). To report a
vulnerability, read [SECURITY.md](../SECURITY.md).

## How to read this page

- "The protections at a glance" (next) gives each protection in one row
  and names the section with the detail.
- "Terms" defines the words this page uses, such as the resident and the
  mediator.
- The figures show the boundaries, the path of a mail, the Send button,
  the web chat's sign-in and the reading of attachments. Each caption
  says what the figure shows, for a reader without a Mermaid viewer.

## Terms

- **The owner** is you: the person who installed Tacitus, and your Unix
  account. An **owner process** runs as your account: the chat bot, the
  mail mediator, the scheduled jobs, the updater, the doctor and the
  boundary audit.
- **The resident** (also **the assistant's account**, **`ea-bot`**) is
  the separate Unix user that runs the model (Claude Code, Codex or
  another harness), and every process that runs as that user.
- **The owner-private directory** is `~/.ea-private` (mode 0700, yours).
  It holds the secrets, the chat settings and store, the card tokens and
  the owner logs. The resident cannot open it.
- **Ea-bot space** is everything under `/home/ea-bot`, including `~/.ea`
  (a link there): the config, the state, the ledger and the files the
  resident reads and writes. An owner process takes nothing from it on
  trust ("Owner trust rules").
- **A lane** is one kind of model run: a chat turn, a scheduled agent
  (the briefing, the audit) or a plugin run. Each lane has its own tool
  grants.
- **The mail mediator** (`ea-mail-mediator`) is the owner service that
  holds the mail tokens and runs, for the resident, the verbs that read
  mail and make drafts.
- **SAFE and GATED verbs.** The mediator's verb table
  (`preprocessor/mail_mediation.py`). A SAFE verb reads, searches or
  changes a draft. A GATED verb reaches other people or deletes, and
  runs only with a one-time token.
- **A card** is a message in the chat with buttons (Send, Create,
  Reschedule, Delete, Publish, Cancel). **A one-time token** is a random
  value the bot makes when you press such a button. It allows that one
  action for 30 minutes and works once.
- **The Graph gate** is an optional service that holds
  the Microsoft sign-in so that no process of your account does.
- **The doctor** (`scripts/ea-doctor.py`) is the health check you run.
  **The boundary audit** (`scripts/boundary-audit.py`) runs as you every
  day and checks the boundaries on the running system. **The status
  light** is the web chat's health icon, which shows a problem until it
  clears and a security notice until you read it.
- **The root step** is `sudo bash /opt/ea-system/deploy/apply-host.sh`,
  the one root command for the install and after updates
  ([security-owner-steps.md](security-owner-steps.md)).
- **The tailnet** is your Tailscale network: your own devices.

## The protections at a glance

Each row names a protection, what it protects, against whom, its
limit, how you see that it is in effect, and the step it needs from
you. The threats are: **a hijacked assistant** (a mail that steers the
model, a prompt injection), **a hostile attachment** (a file built to
attack its reader), **another local account** on the same computer,
**a compromised owner-side service** (a fault in a process that runs as
you), and **a network peer** (a device on your network or tailnet).

| Protection | Protects | Against | Limit | Verify | Owner step |
|---|---|---|---|---|---|
| The separate account (Layer 1) | your files, tokens, secrets and the code the services run | a hijacked assistant | the resident can change its own space: preferences, ledger rows, drafts. A Mac cannot hide processes from it or pin the token folder | the boundary audit; the doctor's `owner trust` and `hardening:` rows | the root step |
| Tool restriction (Layer 2) | the verbs that send, delete or publish, and the import route around them | a hijacked assistant | a deny rule matches a spelling, so it is a backstop; the resident pane runs in bypass mode with the deny list alone | the lanes' `dontAsk` mode and the deny list in every lane; the audit's Claude settings line | none |
| One-time tokens and the content fingerprint (Layers 3 and 4) | every send, event, delete, deferred send and publish | a hijacked assistant | you can approve a bad draft: the card shows all of it, so read it | the lock on each card; a changed draft gets a new card | none |
| Mail mediation (Layer 5) | the mail tokens | a hijacked assistant | the resident still reads mail and makes drafts through the mediator's SAFE verbs | the audit's mediator lines and decoy requests; the doctor's `mediator` row | the root step |
| The mediator's sandbox (Layer 5) | your other files and services | a compromised owner-side service: a fault in the mediator or a tool it runs | the network stays open; without AppArmor 3 or later a guarded file is writable after its first rewrite until the mediator restarts; on a Mac the profile is allow-default | the audit's `mediator guard:` line; the doctor's `hardening:` rows | the root step |
| The Graph gate (Layer 6, optional) | the Microsoft sign-in | a compromised owner-side service, a process of your account | a process of your account can still ask for a confirmed send, unless a passkey is installed; Google tokens stay yours | the audit's `graph gate:` lines; `enable-graph-gate.sh --status` | installing it, then `--update` when the audit asks |
| Attachment reading ("Mail attachments") | owner processes, and the mail tokens, from a sender's file | a hostile attachment | the separated level does not confine `pdftotext` to a set of files; the not-read level gives no text | the doctor's `PDF reader` row; `pdf_child.py --check`; the status light | a kernel with Landlock, or poppler's `pdftotext` |
| The network limit ("Threat model") | this computer's services, your local networks, your tailnet and the Tailscale daemon's controls | a hijacked assistant | the internet stays open, so it is no egress control; on a Mac ICMP and multicast pass | `enable-resident-netpolicy.sh --status`; the audit's `tailscaled:` line; the doctor's `network policy` row | the root step, or step 2 |
| The web chat's sign-in ("Web chat") | the chat, its cards and their buttons | another local account, a network peer, a hijacked assistant | over loopback TCP the proof is weaker; a browser on the bot's own computer pairs with the token; a device paired through the relay trusts the relay's copy of the app | the doctor's `web chat: Tailscale sign-in` row | the private socket (step 3) |
| Sign-in addresses left out ("Outlook sign-in from the chat") | the code in a pasted sign-in address | a hijacked assistant | on Slack your message stays as you sent it; only the readers leave the code out | none needed | none |
| The AI sign-in card ("AI sign-in from the chat") | your Codex or Claude account, and the login the assistant works with | a hijacked assistant, another local account | OpenAI's page gives the login to whoever made the code, so a code from anywhere but this card is yours to turn down; a changed copy of the assistant's own Claude Code could show a link that asks for more, or keep the login, which the assistant's account holds in any case | `hosted-signin.log` in the owner's logs | none |
| Owner trust rules | owner processes, from data planted in ea-bot space | a hijacked assistant | content the resident writes still shapes what the EA does and shows, by design | `scripts/boundary_lint.py` in the pre-commit hook and CI; the doctor's `owner trust` rows | none |
| Plugin secrets and the lock ([plugins.md](plugins.md)) | a plugin's secrets, and what a plugin may do | another local account, a hijacked assistant | an old-style plugin you never adopted is unchecked; a plugin's code runs as the resident with its secrets | `ea-plugin.py verify`; the doctor's plugin rows | rotate or adopt when the doctor says (steps 5 and 6) |
| Signed updates and pinned packages ([updates.md](updates.md)) | the code and Python packages that run as you | a network peer, a change on GitHub without the signing key | whoever holds the release signing key; system packages are never installed | the doctor's `updates` row; `update.py status` | none, unless updates are off |
| The outbound review ("Not claimed") | it detects, it does not prevent | a hijacked assistant that sends data out in a web request | requests the resident leaves out of its own log, and the resident pane's calls | the daily review's post, and a notice on the status light | read the notices |

```mermaid
flowchart TB
    subgraph phone["Your phone or laptop"]
        card["The chat: cards with their buttons"]
    end
    subgraph owner["Your account: owner processes"]
        bot["Chat bot<br/>checks your tap, mints the one-time token"]
        med["Mail mediator, in its sandbox<br/>holds the mail tokens"]
        jobs["Scheduled jobs, updater,<br/>doctor, boundary audit"]
        priv[("~/.ea-private<br/>secrets, chat store, card tokens")]
    end
    subgraph resident["The assistant's account: ea-bot"]
        model["Claude Code or Codex sessions"]
        space[("ea-bot space: ~/.ea<br/>config, ledger, staged actions")]
    end
    subgraph rootowned["Owned by root"]
        code["/opt/ea-system<br/>the code the services run"]
        gate["Graph gate, optional<br/>holds the Microsoft sign-in"]
        netlimit["Network limit on ea-bot"]
    end
    cloud["Microsoft 365, Gmail, Google Calendar"]
    card -->|"your tap"| bot
    model -->|"SAFE verbs, through a queue"| med
    bot -->|"GATED verb with the token"| med
    model --x|"cannot open"| priv
    model --- space
    bot --- priv
    jobs --- priv
    med --> gate
    gate --> cloud
    med --> cloud
    netlimit --x|"refuses local services and networks"| model
    code -.->|"read only"| model
```

*Figure 1. The trust boundaries. Three kinds of account run Tacitus.
Your account runs the chat bot, the mail mediator and the scheduled
jobs, and owns `~/.ea-private`. The assistant's account, `ea-bot`, runs
the model and owns ea-bot space; it cannot open your private directory,
and it reaches mail only through the mediator's SAFE verbs. Root owns
the code the services run, the optional Graph gate and the network
limit on `ea-bot`. A GATED verb runs only with the token the bot makes
at your tap.*

```mermaid
flowchart LR
    inbox["Mail arrives<br/>at Microsoft or Google"]
    subgraph ownerside["Owner processes"]
        intake["Intake and briefing jobs<br/>read new mail with your token"]
        local["Your own model, when set up<br/>reads each message, writes a record"]
        pdf["PDF reader child<br/>sandboxed, separated or not read"]
        botc["Chat bot<br/>reads the draft itself, posts the card"]
    end
    subgraph residentside["ea-bot"]
        ledger[("Ledger and briefing data")]
        lane["Claude or Codex lane<br/>reads records, pulls a thread on request"]
    end
    medq["Mail mediator<br/>SAFE verbs: read, draft"]
    draft[("The draft,<br/>in your Drafts folder")]
    you["You: read the card, tap Send"]
    inbox --> intake
    intake --> local
    intake --> pdf
    local --> ledger
    intake --> ledger
    ledger --> lane
    lane -->|"read a thread, make a draft"| medq
    medq --> draft
    botc -->|"one read"| draft
    botc --> you
```

*Figure 2. The path of a mail, from its arrival to a card. A mail's
text and files are untrusted. Owner processes fetch them with your
token; your own model, when you set one up, reads each message and
writes a record ([llm-lanes.md](llm-lanes.md)); a sender's PDF is read
by a child process at the level this computer allows ("Mail
attachments"); an image an owner process converts goes to a child that
runs as `ea-bot`. The model's lanes run as `ea-bot` and read the
records and, when a task needs it, one thread through the mediator. The
bot reads each new draft itself and shows all of it on a card; nothing
reaches anyone until you tap.*

---

## Autonomy Tiers

Every action the EA can take falls into one of four tiers. The owner holds the tier
definitions in `<private_dir>/autonomy-tiers.json`. The EA reads a copy at
`~/.ea/config/autonomy-tiers.json`. A promotion from any lane is staged and applied
by the owner's process only when the user gives explicit instructions
(`preprocessor/owner_staged.py`):

| Tier | Approval | Example |
|------|----------|---------|
| **button-required** | Tap Send or Create on the card in the chat (code-enforced) | Send email, calendar invite, delete email/event |
| **ask-first** | Post in the chat, wait for the user's approval | Draft email, scheduling response |
| **do-and-tell** | Do it, then say so in the chat | Archive email, calendar hold, LoR upload |
| **fire-and-forget** | Silent, included in next briefing | Update ledger, post summaries |

Button-required actions **cannot be promoted**. The code permanently
gates them. No prompt or configuration change can override this gate.
The user can promote other tiers by saying so in the chat. For example,
the user can promote scheduling from ask-first to do-and-tell for a
specific contact.

---

## Confirmation Gate (Code-Enforced)

Actions that reach other people or destroy something require your tap
on the card's button in the chat (the web chat or Slack). The code
enforces this requirement, not prompt instructions, so a prompt
injection cannot get around it. The model has no way to press a button:
it holds no chat credential (Layer 4).

### Gated actions

| Action | Tier | Why |
|--------|------|-----|
| Send email | button-required | Sends as you to recipients |
| Create a calendar event with attendees, or any event on a Google calendar | button-required | Invites people, or shows on a calendar others see. An Outlook event with no attendees mails no one: when the EA stages one, the bot creates it at once and posts one line that names it, up to 30 an hour; more, or every one when the owner turns `guestless_events` off, get a Create card (`preprocessor/chatbot/event_cards.py`) |
| Reschedule calendar event | button-required | May send updated invites |
| Delete calendar event | button-required | Removes from calendar, may notify |
| Schedule deferred send | button-required | Will send email at a future time |
| Delete email | button-required | Permanent, irreversible |
| Publish a site, push to Overleaf | button-required | Puts the EA's work in front of the public, partners or co-authors ("Public publishing" under Layer 3) |
| Generic web form data entry, uploads and submission | button-required | Autosave and upload widgets can disclose data before Submit. `web_browser.py` first stages an exact plan for review; only the owner's click authorizes execution |
| Sign in to Outlook again from the chat | button-required | A new mail sign-in is the owner's to make. See "Outlook sign-in from the chat" below |
| Sign in to Codex or Claude again from the chat | button-required | The approval hands your account to the program that made the code or the link. See "AI sign-in from the chat" below |

### Outlook sign-in from the chat

`preprocessor/outlook_signin.py` runs on the owner side. Where the Graph
gate holds the Microsoft sign-in (Layer 6), the gate is signed in again
at the computer. The chat and the status light name
`enable-graph-gate.sh --sign-in`. Where root turned the gate's sign-in
from the chat on, the gate makes the sign-in itself. The owner's side
only relays the link and the pasted address. "A sign-in from the chat"
under Layer 6 says what turning it on trades. The owner's own sign-in
never runs where root installed the gate. Whether a process asks the gate
follows `EA_GRAPH_GATE_MARKER` first (a test hook). Each step also reads
root's marker at its fixed path (`graph_gate_client.installed`). A
process whose environment points the hook elsewhere is refused with the
gate's step all the same.

- **The trigger is a tap.** `connect Outlook` (the owner's own message, or the status
  light's Sign in again, which says it) only posts a :lock: card. The tap on its Sign in
  button is checked the same way every card is checked: the owner's id, a button and not a
  reaction or a typed code, and the 48-hour guard. The tap claims the card once in an
  owner-private record. A second tap, a redelivery, or a tap after a restart finds the
  card already claimed. At that moment it mints a one-time token
  (`graph_actions.py request-confirm --action outlook_sign_in`, bound to the card's
  nonce). The `begin` step consumes the token and the claimed card before anything reaches
  Microsoft. No staged file asks for a card. The mediator runs no verb of it.
  `request-confirm` is gated in the mediator and on the model lanes' deny list. Any
  command that names `outlook_signin` is also gated, including its path, `-m`, and `-c`.
  Each step refuses a process that is not the owner's.
- **The link and the code.** The link uses Microsoft's authorization-code flow with PKCE
  on the loopback redirect the app registers, with the cache's account as the login hint.
  Its state, verifier, and nonce wait in the owner-private directory (0600) for 15
  minutes. The link takes the card's place and leaves it when the sign-in ends or expires.
  The owner pastes the address the browser lands on, with or without its `http://`. The
  bot answers it itself, before any model, and runs `finish` with the text on stdin, never
  on a command line. `finish` claims the link by renaming its record first. If two pastes
  arrive, or a paste and the expiry race, one wins and the other finds the record gone.
  The record then keeps no verifier, and a second paste never changes the card. The code
  works once, and only with that verifier.
- **No copy of a pasted address goes on.** A link the bot did not send (one a steered
  assistant posted, with a verifier of its own) would make the code in its address worth
  something to whoever holds that verifier. So every place that hands chat text to a model
  or keeps it for one leaves any sign-in address's code out
  (`preprocessor/signin_addresses.py`): the bot's message log, the owner's kept words, the
  thread history a turn reads, the chat the briefing and the lanes read (`chat_read.py`),
  a conversation's export, its default title, and the conversation index. On the web chat
  the store keeps the owner's words with the address left out from its first write on
  (botcore's `owner_text`, which the chat package points at `signin_addresses.redact`).
  The bot is handed the message as typed. The store's row, its search index, and its event
  log never hold the code, even before the bot answers. Slack lets a bot change only its
  own posts, so there the owner's message stays as sent and only those readers leave the
  code out. An address whose state is no link the bot sent (Outlook's or Google's), or
  that has no state at all, gets a warning not to go on with that link, never a way on
  with it.
- **Only the same account.** `finish` trades the code into a cache of its own and merges
  it into the owner's MSAL cache. The cache is read again and written under the cache lock
  every writer takes, with graph_client's owner checks. The merge happens only when the
  account that signed in (its `uid.utid`) is the one the cache held. A refresh another
  process wrote meanwhile stays. A sign-in as anyone else, from a link someone else opened
  or an address someone else made, saves nothing. A cache with no account yet is refused.
  The first sign-in stays at the computer, where the account is chosen.
- **The record.** `outlook-signin.log` in the owner's log folder has the time and step of
  each link, refusal, and sign-in, and a hash of the account's id. It never holds a code,
  a link, or a token. A sign-in also writes its time owner-private. The status light and
  the sentinel read this to clear "Mail sign-in needs you" before the next mail check.

### AI sign-in from the chat

`preprocessor/hosted_signin.py` signs in to Codex and to Claude on the owner
side, and `preprocessor/chatbot/model_signin.py` draws the card. Most rules
hold for both; "Claude Code signs itself in" below has what differs.
Codex asks OpenAI
for a link and a code. The owner opens the link on any device, signs in
and types the code there. OpenAI then gives the login to the program that
made the code. So the card shows only a link and a code from a program
that the assistant cannot change.

- **The trigger is a tap.** `connect Codex` or `connect Claude` (the
  owner's own message, or a button in Settings or on the status light,
  which says it) only posts a :lock: card. The bot also posts the card under a reply that failed
  because the sign-in ended; its own code reads the run's error for that.
  The tap on Sign in has the checks of every card: the owner's id, a
  button and not a reaction or a typed code, and the 48-hour guard. It
  claims the card once in an owner-private record and mints a one-time
  token bound to that card (`graph_actions.py request-confirm --action
  hosted_sign_in`). Which account the sign-in is for comes from the
  record, never from the button. No staged file, ledger row or text of the
  assistant asks for a sign-in or changes the card. The model lanes' deny
  list and the mediator gate name the script, and each step refuses a
  process that is not the owner's.
- **The program, for Codex.** It is the owner's own Codex. The assistant's copy in its
  own folder is never the one that shows a code. Every folder on the
  program's path must be closed to other accounts
  (`owner_trust.held_path`). npm installs a launcher that starts the real
  program: that program is checked the same way and runs directly, so no
  `node` takes part. On a Mac it is the program that the setup step
  checked. An install with no such program shows no code: the reply names
  the step at the computer. In the Docker install it is the image's own
  Codex, by its path, which root alone can change. A sign-in is offered
  there only in a container whose sandbox check passed and that keeps
  ea-bot's login in a volume ("Codex in a container").
- **Its folder.** Each Codex sign-in runs in a new 0700 folder of the owner's
  own, with none of the bot's secrets in its environment. `codex login`
  ends the login of the folder it runs in, so the working login is never
  there. The folder goes when the sign-in ends.
- **The link and the code.** For Codex the link must be exactly the one
  device page of OpenAI, and the code must have its exact form, each alone on its
  line. Another link or another form there ends the sign-in; a link inside
  a sentence is passed over. The program's own output is never shown, kept
  or logged.
- **Where they show.** The link and the code stay in the bot's memory
  while they work. The web chat's store, its event log and its pushes hold
  a card without them; the app reads them from `/api/settings/signin-live`,
  which answers only the owner's signed-in browser, and only where that
  browser may press a card. The app draws them on the one card whose
  sign-in runs. On Slack they are on the card itself, never in
  the notification text, until the card changes at the end. A Slack
  workspace that keeps edited messages can keep them longer; the code
  works once and for 15 minutes.
- **One at a time.** One sign-in runs, and a second tap starts none. It
  ends on Cancel, after 15 minutes, and when the bot stops: the end of its
  stdin makes it stop the program and all that the program started. The bot
  ends a sign-in that is past its time, and each helper it starts has a
  time limit, so one that hangs keeps no later sign-in waiting. At the
  next start the bot settles a card that a stop cut off.
- **The login.** The working login stays until the new one is whole and
  the program that made it says that it is signed in. The new one is
  written by the account it is for, to a new 0600 file beside
  the old one, and renamed onto it; no link is followed. A login that is
  kept in a keyring and not in a file is signed in at the computer. When
  the new login is of another account than the one before, the card says
  so, without its address. It also says when the one before was an OpenAI
  key, or could not be read. The mail mediator can only read the folder
  with the sign-in's records.
- **The record.** `hosted-signin.log` in the owner's log folder has the
  time, the step and whether the account changed. It never holds a code,
  a link, a login or an address.
  A sign-in also writes its time owner-private, and the status light reads
  it to clear "Codex sign-in needs you" or "Claude sign-in needs you" at
  once.

**Claude Code signs itself in.** For Claude the web app is a window on
Claude Code's own sign-in, as a terminal is. Tacitus has no sign-in to
Anthropic of its own: it is no client there, and it asks for, exchanges and
keeps no login.

- **What runs.** `claude auth login`, unmodified, as the account that needs
  the login and with that account's own home. The card shows the link that
  Claude Code printed. The person signs in on Anthropic's own page, which
  gives a code, and pastes the code on the card. Claude Code exchanges it
  and writes its login where it always does. No code of Tacitus opens,
  copies or moves that file.
- **The way of the code.** From the owner's request to the program's stdin,
  through the memory of the bot and of its child, and to nothing else. It
  is on no command line and in no environment, file, log, message, audit
  row or error text, and it is dropped as soon as it is written. The link
  is on no command line of Tacitus, and the program starts no browser here:
  its `BROWSER` names nothing that can run. The field
  in the app has no name and is in no form, it asks the browser to
  remember nothing, and it is empty before the request leaves. The code
  is never asked for as a chat message.
- **Who may give it.** `/api/settings/signin-live` gives the link to, and
  takes the code from, a request that may press a card's buttons, and from
  no other. The request names the card and the one question that it
  answers, so a code for another card, or a second code for one question,
  is refused. The state is in the bot, so the card still takes the code
  after the phone loaded the app again. Slack has no such place: the card
  there sends the person to the web app, and on an install without the web
  app the reply names the step at the computer.
- **The program, and what is left.** The owner's sign-in runs the owner's
  own Claude Code, held to the path rules above. The assistant's sign-in
  runs the assistant's own copy as the assistant's account, because the
  login has to be written there by the program that uses it. The assistant
  can change that copy. A changed copy could keep the login, or show a link
  of its own. As for the first, the assistant's account reads its own login
  file in any case, and that holds for a sign-in at the computer too. A
  browser login has more of the account's rights than a setup token, which
  can only ask a model; Connectors below has what holds those. For the
  second, the card shows a link
  only when the whole of it has the form of Anthropic's sign-in page, so it
  cannot lead to another site. It could still ask Anthropic for more rights
  than Claude Code does, or give the login to someone else who made the
  link; Anthropic's page names what is asked. That risk is also there when
  a person runs the same copy in a terminal. Only the owner's tap starts a
  sign-in, so a link that comes without one is not from this card. While it
  runs, Claude Code also listens on this computer for its own browser, so
  another program here can end the sign-in; the card then says that it
  failed.
- **The login before.** An attempt that ends before the code is sent, or
  whose code Anthropic refuses, leaves it as it is: Claude Code writes only
  after the exchange. Once Claude Code has the code it can finish. So Cancel,
  the time limit or a bot that stops gives it a moment to end, looks at
  which login is in place, and says so on the card. When nothing tells, the
  card says that the sign-in may be complete and where to look.
- **A kept token.** A token
  in the account's settings (`scripts/install/ea-bot-token.sh`) goes before
  a login made in a browser. So after the sign-in one short run without the
  token proves the new login. Only then, and only when a run on the token
  shows that Anthropic refuses it, does the token go. A token that works
  stays. So does one that gave no clear answer, and the card then names it
  and where it is. A refused token that cannot be taken out is no success:
  the card names the line to take out, and the status light stays on.
- **Connectors.** A browser login can load the account's claude.ai
  connectors and Claude Code's own tools that publish, share or notify, and
  a setup token loads none. When a refused token is taken
  away, the assistant's settings turn the connectors off
  (`ENABLE_CLAUDEAI_MCP_SERVERS`). That is a setting of the assistant's own
  account, a default and no wall. The model lanes' deny lists hold the
  connectors' write verbs and those tools by name, whatever the setting
  says.
- **Two accounts.** The assistant's Claude, and the owner's where it sorts
  the mail, each sign in for themselves. The card asks for the ones that
  are signed out, one after the other. No login goes from one account to
  the other.
- **It leaves nothing running.** The child holds the program by its stdin.
  Cancel, the time limit and the end of the bot close it, and that ends
  the program and all that it started, also as the other account.
- **The other ways stay.** The card names the command for the computer,
  where Claude Code offers its other sign-in methods. On a Mac the sign-in
  is done there for both accounts, since Claude Code keeps logins in the
  Keychain there.
- **When it ends.** Settings, Models reads `claude auth status`, which
  names the end of a browser login and starts no model run. It warns from
  seven days before. A release of Claude Code that does not name the end,
  as the one in the Docker image, gets no warning.

### Ungated actions (safe to call directly)

| Action | Tier | Why safe |
|--------|------|----------|
| Create/edit/delete drafts | ungated | No external effect (drafts are disposable) |
| "Done: I sent it" (close obligation) | ungated | User confirms they already sent from Outlook; closes ledger item only |
| Archive email | do-and-tell | Moves to archive (reversible, not deletion) |
| Read/search email and calendar | ungated | Read-only |
| Read Google Docs and Drive files | ungated | Read-only: `drive_client.py read`, `search` and `download`, SAFE verbs the mediator runs with a token that holds only the `drive.readonly` scope; no Drive write verb exists. A download lands in the resident's own space through the mediator's output staging, and the owner side never parses a file's bytes |
| Ask for a Google sign-in link | ungated | The EA stages `pending-google-signin.json` (an account and a service: Drive, Calendar or Gmail) and the bot posts a sign-in link; `connect Google Drive <account>`, `connect Google Calendar <account>` and `connect Gmail <account>` do the same. Each asks for the scopes its client asks for in a terminal, and Gmail asks for label changes only when the account's sign-in allows them already or the user's own chat message says `with labels` for an account with no Gmail sign-in (never from the staged file, never widening a token). Nothing is granted until the user approves at Google and pastes the address the browser lands on. The bot answers that message itself and never hands it to a model, and no reader that hands chat text on keeps the code ("No copy of a pasted address goes on", above); an address no link of the bot's made gets a warning; it claims the link by renaming its record before anything else, so of two pastes one trades the code and the other hears it was used, and trades the code with the PKCE verifier it kept in the owner-private directory (`preprocessor/google_signin.py`), so the code alone redeems nothing and works once. The log names the message and keeps the code out |
| Read Teams DMs | ungated | Read-only. Through Graph, the SAFE verb `graph_actions.py get-teams-chats` with a separate delegated Chat.Read token; or a SAFE verb of the teams-dms owner plugin (`get-teams-dms`, the Teams chat service), run by the mediator from the owner's lock. The plugin wins when installed. While the mail gate enforces, a chat with a person the keep list or a rule keeps below full is a fixed line; with the gate off, one with a person that a rule the owner stated keeps (`mail_privacy.chats_view`), except in the owner's own chat turn with `chat_reads` at `full` |
| Create/move/delete an attendee-less hold on the EA-Managed calendar | ungated | The assistant's own rule store. Nothing on it has attendees, so nothing there mails anyone, and `calendar_reconciler.py` rewrites it every 30 minutes anyway. Enforced on both sides of the mediation boundary; every other calendar write stays button-required. Which calendar that is comes from the owner-private `calendars.json` (`owner_trust.py seed --calendar`), never from the resident's own `scheduling-preferences.json`; with no such file, no calendar write is ungated and the reconciler writes nothing. Only a process known to be the resident (its user, or a test's scratch tree) reads the config's id, as a hint; every other process, including an owner process the owner checks misclassify, reads the private file only (`mail_mediation.owner_side`). A move or delete there also needs the event to have no attendees and EA-Managed as its organizer. |

### Gmail label changes

On a Gmail install, four components change labels: the mail tagger, the
admissions filter, the list digests, and the archive-on-close feature.
Changing labels requires Google's `gmail.modify` scope. This scope is
separate from `gmail.send`, `gmail.readonly`, and `gmail.compose`, which
every Gmail sign-in already holds. A new install's setup asks for the
`gmail.modify` scope at the first sign-in when the person says yes
(docs/SETUP.md, "Gmail, with no Microsoft account"). Anyone can add the
scope later by running
`gmail_client.py setup --email <account> --labels`.

- **What it allows.** Adding and removing labels on messages. This
  includes the tagger's labels, `admissions-inquiries`, the read flag,
  and the inbox label that an archive removes. It also allows making new
  labels. Google's scope also allows moving a message to Trash and
  sending. No Tacitus verb trashes or deletes mail. Sending is not a new
  power, because `gmail.send` was already held.
- **What does not change.** The token stays the owner's (Layer 5). The
  `ea-bot` user cannot read it. The resident reaches Gmail only through
  the mediator's SAFE verbs. `send-draft` and `send-gmail-draft` stay
  GATED. They are refused at the shim and at the mediator. A send still
  needs the owner's click on Send and its one-time token (Layer 3).
- **Who decides.** The scope request is fixed in code. The person's
  answer becomes a `--labels` flag on the command they type. The
  published client asks for the scope only once
  `GMAIL_LABELS_AT_NEW_SIGN_IN` in `preprocessor/published_apps.py` is
  on. This happens after Google's restricted-scope review. Nothing in
  `~/.ea` widens a sign-in. A token without the scope is never widened
  without `--labels`. An install that signed in before is never asked
  again.

### How the gate works

When the model creates an email draft or stages a calendar action, the
bot finds the new draft and posts a confirmation card in the chat. On
Slack it looks like this:

> :lock: **Confirm send**
> **To:** recipient@example.com
> **Subject:** RE: Meeting next week
>
> [Full email body displayed here]
>
> [ :outbox_tray: Send ] [ Cancel ]

On the web chat the card has the same fields and real buttons, and a
press is a request to the bot's own API ("On the web chat", below). On
Slack, a click on **Send** sends an interaction payload to the bot. The
bot runs Slack in Socket Mode, so the payload arrives on the websocket
the bot opened itself with its app-level token (`SLACK_APP_TOKEN`). The
bot does not check a request signature (`SLACK_SIGNING_SECRET` is not
used anywhere). It trusts the payload because of the connection it came
on. Either way, the bot then checks that the press is the owner's (on
Slack, the owner id from the owner-private `chat.json`), issues a
one-time token (valid 30 minutes, consumed on use), and runs the
action.

**A send approval is bound to the content, not only to the draft id.**
`update-draft`, `attach-file`, `remove-attachment` and `create-reply`
(which revises the EA's existing draft in a thread) stay un-gated SAFE
verbs, so the LLM can change a draft after its card is up. Each Send and
Schedule card therefore carries a content fingerprint
(`preprocessor/draft_fingerprint.py`). A content fingerprint is a SHA-256
hash computed over a canonical form of To, Cc, Bcc, From and Reply-To
(addresses and display names, and a hash of each raw header value, so two
different malformed headers that parse alike still differ), Subject, every
body part, and the attachment list (name, type, size and a SHA-256 of the
bytes, or the attachment id where the API gives no bytes). One module
computes the fingerprint for Outlook and Gmail.

- **Card post.** The bot computes the fingerprint on the owner side from its own read of the draft
  (`graph_actions.py draft-snapshot`, or `get-gmail-draft --with-fingerprint`). This is the same
  read the card renders. The bot stores the fingerprint in the owner-private registry
  (`draft-confirmations.json`), next to the card's message id. Nothing ea-bot writes feeds the
  fingerprint. The card shows Bcc and Reply-To when there is one.
- **The card shows all of it, or offers no Send.** The fingerprint covers the whole body, so the
  card carries the whole body text. The authored part comes first, in full. The rest of the body is
  collapsed in a block the web app opens on a tap, or split across Slack sections. The quote
  boundary is text the model can write. So the collapsed part is only text that ends an earlier sent
  or received message of the thread, as the owner-side read finds it
  (`mail_links.verified_quote_start`, run by `draft-snapshot` and `get_draft`). With no such match,
  or no thread to read, nothing is collapsed. The label says only that it matches an earlier
  message. A Gmail draft with more than one plain or HTML text part shows every part. When the whole
  text cannot fit in one card (on Slack, 50 blocks; the web app shows a body of any length), the
  body is cut as before. The card says so plainly and has no Send or Schedule button. The owner
  opens the draft in Outlook or Gmail and sends it from there. A click on an older card for such a
  draft sends nothing. A field value longer than a card shows (`card_text.field_limit`) is cut with
  a marker. That card has no Send or Schedule button either. A Gmail card shows the From line, which
  the fingerprint covers. The text extract drops tag attributes. So the card adds a warning line
  with each remote resource the HTML loads when it is opened (image `src`/`srcset`, `background`,
  `<link href>`, CSS `url()` and `@import`). `cid:` and `data:` parts are inside the message and are
  not listed.
- **Click.** The bot reads the draft again and recomputes the fingerprint. On a mismatch, or when
  the registry row has no fingerprint or belongs to another card of the same draft, nothing is sent.
  The clicked card is replaced with a status line. A new card shows the current content.
- **Token.** `request-confirm --action send` refuses to mint without `--fingerprint`. The one-time
  token stores the fingerprint. `send-draft` and `send-gmail-draft` refuse a send token without one.
  They pass the fingerprint to the library, whose process-local approval is bound to
  `(action, draft id, fingerprint)`.
- **Send.** `graph_client.send_draft` and `gmail_client.send_draft` read the draft once more right
  before the send. They answer `"changed"` (nothing sent) when the fingerprint differs. A send with
  no fingerprint is blocked at both layers.
- **No edit between the check and the send.** The check and the send are two requests. The mail
  mediator runs the resident's SAFE verbs at any time. One owner-side lock per draft
  (`preprocessor/draft_lock.py`, files in the owner-private directory) closes that window. The send
  path holds the draft's lock from its last read to the send. The mediator holds the lock around
  every draft-changing verb (`DRAFT_EDIT_VERBS` in `mail_mediation.py`). `create-reply`, which finds
  its draft itself, holds the whole mailbox. An owner process that runs such a verb itself (the bot,
  the remote briefing, the scheduling pipeline) takes the same lock in the `graph_actions.py` or
  `gmail_client.py` it starts (`mail_mediation.hold_owner_draft_lock`). A child the mediator started
  leaves the lock to the mediator. The bot's `restore-draft` (a withheld revision undone;
  `graph_actions` and `gmail_client`) holds the draft's lock itself. It is no SAFE verb. It refuses
  a mediated child and any process but the owner's. The body it writes is the owner's own record of
  the draft before the revision (`draft_events.keep_before`), never an argument. The card it redraws
  gets the fingerprint of the restored text. An edit that arrives during a send waits. After 30
  seconds it is refused with nothing changed. A send that cannot get the lock sends nothing. Gmail's
  `drafts.send` names the draft by id. The installed discovery document describes the Draft
  `message` field only as the draft's content, not as what a send with it sends. So the send does
  not rely on it. The lock carries the guarantee.
- **Card text is inert.** A subject, a display name, a location, a plugin item's fields, a commit
  subject and the body come from the model or from mail. A frontend renders card text as markup.
  `botcore/botcore/chat/card_text.py` is the one place that makes such text inert. Every field value
  renders on one line as literal text (a code element in the web app; on Slack with `&`, `<` and `>`
  escaped). Invisible and reordering characters (bidi controls, zero-width and other format or
  control characters) show as `[U+202E]` marks. A builder wraps each model or mail value it writes
  into card text in `card_text.inert`. In the web app the title, the fields and the lines come first
  and the body last, as plain preformatted text. No body can push the recipients out of view or hide
  what follows. A labelled link in card text shows its target. In the web app a target longer than
  60 characters shows its site, read from the address itself, and the whole address on hover. On
  Slack a special token (`<!channel>`, `<@U1>`, `<#C1>`) outside a span shows as typed. A plugin
  template fills each value as a span. A precision spec (`{x:.20}`) cuts the value before it is
  wrapped, with the visible marker. That card has no approve button. In the web app and on Slack the
  buttons are real elements. The body cannot imitate them.
- **One draft, one Send.** Every Send button sends the one draft its card shows. No card sends
  several. A press on a Send-all card from before that card was removed sends nothing.
- **Card refresh.** A revised draft gets a new card when the draft-events journal
  (`~/.ea/state/draft-events.jsonl`) records the change. That journal is ea-bot-writable, so it only
  keeps the cards current. It is not the guard. A draft changed with no journal record, or with a
  forged one, still fails the fingerprint check at click time.
- **What a send closes.** The rows a sent draft closes come from the owner's record of the draft
  (the owner-private `draft-ledger-links.json`, written by the mediator's child or the bot when it
  runs a draft verb with `--ledger-id`). The card's registry row kept this list when the card went
  up. The journal may narrow that list, never widen it. A row only the journal names, or whose notes
  quote the draft id, gets a close proposal for the owner to confirm. The bot adds the rows of the
  item a turn was about (`draft_events.bind`, from its own frame or the owner-private record of the
  item's conversation, never from the resident's files). The journal does not narrow these rows.
  Each closes only where a send may finish it (`ledger.send_finishes`).

```mermaid
sequenceDiagram
    autonumber
    participant R as Model (ea-bot)
    participant M as Mail mediator (you)
    participant B as Chat bot (you)
    participant T as Mail tools the bot runs (you)
    participant Y as You, in the chat
    R->>M: create-reply (a SAFE verb)
    M-->>R: draft id
    B->>T: draft-snapshot: one read of the draft
    B->>B: content fingerprint FP, kept owner-private
    B->>Y: card: To, Cc, Bcc, Subject, the whole body, files
    Y->>B: tap Send, on the bot's own connection
    B->>B: owner, button and card age checked
    B->>T: read the draft again: FP changed? a new card, no send
    B->>T: request-confirm bound to FP: a token for 30 minutes, once
    B->>T: send-draft with the token
    T->>T: token checked by the command and the library, draft read under its lock, FP checked
    T-->>B: sent
    B->>Y: a status line replaces the card
```

*Figure 3. The Send button's confirmation path. The model can make and
change a draft at any time through the mediator's SAFE verbs, but it
can neither mint a token nor press a button. The bot, which runs as
you, computes the content fingerprint from its own read of the draft,
mints the token only at your tap, and binds it to that fingerprint. The
token is checked by the command and again by the library, and the draft
is read once more just before the send, under a lock that holds off any
edit. A draft that changed since the card was drawn is not sent; a new
card shows its current text. The bot runs the tools itself, as you
(`graph_actions.py request-confirm`, then `mail_actions.py
send-draft`); the model's lanes are denied both.*

The same pattern applies for calendar invites (Create/Cancel),
rescheduling (Reschedule/Cancel), and deletion (Delete/Cancel). The click
does what the card showed. The card shows everything that reaches other
people.

- **Create.** The card shows every attendee and optional attendee, and the
  whole event text as the calendar receives it, including the join block
  that an online invite adds. The payload behind the button is stored in
  the owner-private store (`button-payloads.json`). Nothing ea-bot writes
  after the card is posted changes what the click creates. When the
  payload could not be stored and the inline button value had to drop the
  text, the card has no Create button.
- **Reschedule and Delete.** The bot reads the event itself
  (`graph_actions.py get-event`, or `google_calendar_client.py get-event`,
  a verb ea-bot cannot call) and builds the card from that read, never
  from the staged labels. The card includes the title, the time, the
  organizer, whether the owner organizes it (so a delete sends a
  cancellation, which the card states), the series, and every attendee.
  The staged change appears as a difference: the new time, the attendees
  added and removed, and a staged `subject` that differs from the event's
  title, which indicates a rename. The payload keeps a fingerprint of the
  read, covering every field the card shows and the event text by hash,
  with attendee responses left out. At the time of the click, the bot
  reads the event again. If the read fails, the payload has no
  fingerprint, or the fingerprint differs, nothing is changed. The card is
  replaced with a status line, and a new card shows the event as it is
  now. A change on a Google calendar names the version of the event that
  was read, so Google refuses it when the event changed in between. A
  Google event whose whole guest list the bot cannot read gets no button.
- **Shown in full, or no button.** Link markup (`<url|label>`,
  `[label](url)`) shows its target. A card that cannot show all of its
  content in one message (on Slack, its 50 blocks and its section and
  field sizes) is posted short, says so, and has only Cancel or Keep. The
  same applies to a card with a field value longer than the frontends
  display (`card_text.field_limit`, the limit they cut at). A cut Subject,
  Location, Repeats, Rename or Organizer withholds the button. Each
  attendee and each name on a card line is an inert span, so a newline or
  markup in a name cannot start a line that reads as a field.
- **The time shown is the time sent.** A staged time with an offset is
  converted once, owner-side, to the user's zone and kept with no offset
  (`_event_time_local`). The card shows that local time, and the payload
  holds it. The gated verbs send the time with the user's zone beside it.
  `graph_client` converts any time that still carries an offset the same
  way, because Graph reads `dateTime` in the `timeZone` sent with it.

**On the web chat**, the confirmation card posts in the owner's DM in the
bot's own web app. Each action has a real button. When Settings > Home >
Where you answer is set to "in the conversation", a card that a
conversation asked for posts in that conversation instead (docs/webchat.md,
Home). Every place in the web chat holds the owner and the bot alone. The
card shows nothing to anyone the DM would not show. Where the card is drawn
changes nothing about who can press it. A click sends a request to the
bot's own API. The API serves only the owner's signed-in devices (Web chat,
below). A device paired through the relay presses a card button only when
the owner allowed it there. The core receives the value stored with the
card, never a value from the browser. The token is minted at the click. It
is bound to the fingerprint of what that card shows, wherever the card is.
A draft that changed before the click sends nothing. In the DM, the old
card gives way to a new one. In its conversation, the same card is drawn
again with the current text and its new fingerprint. The next click sends
only what the card then shows.

**A typed approval sends nothing.** The bot answers a typed "send it",
"approve" or "create it" in code when one card waits in the conversation
(quick answers, `preprocessor/quick_answers.py`). It replies with one line
that the card waits for the owner's tap, with a link to it. The step builds
an action event only for a card's own Cancel (`CANCEL_ACTIONS`). The bot's
press handler refuses any other action id before a handler runs. No code in
the step mints or uses a confirmation token
(`tests/test_quick_answers.py`). On Slack, the bot refuses to start when
`EA_SLACK_OWNER_ID` is the bot's own id. A card action by the bot's own id
is refused whatever the setting. The same 48-hour stale-card guard refuses
an old card on both platforms. After that, the flow is identical: one-time
token, gated verb, status line.

**What leaves the machine.** The gate is the same on both platforms.
The custody of the conversation is not. The web chat keeps every
message, file and card body (draft email text, quoted mail) in a store
in the owner-private directory on the EA's machine. The store is
reached over the owner's tailnet. The chat traffic that leaves is the
Web Push notifications, encrypted to the owner's browser. Off the
tailnet, relay frames are sealed end to end (Web chat, below). On
Slack, all of it is stored by Slack. That is why the web chat is the
recommended platform. Slack is the alternative for an owner who accepts
that custody.

```mermaid
flowchart LR
    subgraph box["This machine, reached over your tailnet"]
        bot["EA bot and Claude sessions"]
        web["Web chat store<br/>every message, file and card stays here"]
        med["Mail mediator<br/>holds the mail tokens"]
        bot <--> web
        bot --> med
    end
    subgraph outside["Outside the machine"]
        anth["Anthropic API<br/>the prompts and replies of every Claude turn"]
        mail["Microsoft 365 and Google<br/>your mail and calendars"]
        push["Browser push services<br/>notifications encrypted to your browser"]
        relay["Relay, off the tailnet only<br/>sealed frames, ciphertext only"]
        slack["Slack cloud (Slack install only)<br/>every message, file and card,<br/>drafts and quoted mail included"]
    end
    bot --> anth
    med --> mail
    bot -.-> push
    bot -.-> relay
    bot -.-> slack
```

---

## Defense-in-Depth Layers

Security rests on six layers. Each holds on its own, so getting past one
does not get past the others. Layers 1 to 5 are on every install. Layer
6, the Graph gate, is optional.

### Layer 1: Process isolation (OS-enforced)

The model runs as a dedicated Unix user, `ea-bot`, not as your account.
File permissions keep it from changing the code and from your files.
The chat bot, the mail mediator and the scheduled jobs run as you.

**Protects** your files, tokens, secrets and the code the services run.
**Against** a hijacked assistant. **Limit:** the resident can change
its own space (preferences, ledger rows, drafts), and that steers what
the EA does next, though not a gate. **Verify:** the boundary audit and
the doctor's `owner trust` and `hardening:` rows. **Owner step:** the
root step.

| Path | ea-bot access |
|------|--------------|
| Owner services' code (`/opt/ea-system`) | Read only (root-owned parent) |
| Lanes' code copy (`/home/ea-bot/ea-system`) | Read only files, but in ea-bot's home (see below) |
| Config (`~/.ea/config/`) | Read + write (ea-bot-owned) |
| State/ledger (`~/.ea/state/`) | Read + write (shared group) |
| Auth tokens (`~/.ea/auth/`) | No access -- owner-owned, `0600` or `0660` in the owner's own group (see Layer 5); on Linux a mount point (bound onto itself), which it cannot rename ("The auth directory is pinned") |
| Owner-private dir (`~/.ea-private`: secrets, chat settings, card stores, owner logs) | No access (owner home, `0700`) |
| Owner's home (`/home/<you>/`) | No access (private) |

Everything under `/home/ea-bot`, including `~/.ea`, is **ea-bot space**.
The ea-bot user owns every directory along each path under that tree. A
path inside ea-bot space is therefore not trustworthy to an owner
process, even when the file itself is owned by that owner process. The
rules that owner processes follow for ea-bot space are in "Owner trust
rules" below.

**Mandatory, code-enforced.** `ea-chat-bot.py` and `run-agent.sh`
refuse to start unless the `ea-bot` Unix user exists. There is no
opt-out env var, no "skip on macOS" fallback, and no dev mode that
disables isolation. Any fail-open path would invalidate every
guarantee in the "What prompt injection cannot do" section below, so
the architecture does not include one. If you see a startup log line
that is *not* `isolation: ENFORCED ...`, the bot is not actually
running and you need to create the ea-bot user.

Setup:
- Linux: `sudo bash scripts/install/setup-ea-user.sh`
- macOS: `sudo bash scripts/install/setup-ea-user-macos.sh`

See [SETUP.md](SETUP.md#the-service-account). macOS user management uses
`dscl` instead of `useradd`. The account and its file permissions are the
same on both platforms. What each system provides around the account
differs. A Mac hides no process from the ea-bot user and cannot pin the
token folder. Its network policy uses pf rules that leave ICMP and IPv6
link-local traffic out. [dev/macos-parity.md](dev/macos-parity.md) lists
every difference with its state.

### Layer 2: Tool restriction

**Protects** the verbs that send, delete or publish, and the routes
around them. **Against** a hijacked assistant. **Limit:** a deny rule
matches a spelling, so the deny list is a backstop; the resident pane
runs in bypass mode with the deny list alone (below). **Verify:** every
headless lane's command line carries `--permission-mode dontAsk` and the
shared deny list; the boundary audit warns about hooks, allow rules or a bypass
default in ea-bot's Claude settings, and about a Codex config, rules file
or AGENTS.md in ea-bot's `~/.codex` that a run never needs. **Owner step:**
none.

The model can call only the Python scripts on an allow list, set
through `--allowedTools`. The scripts on that list are `graph_actions.py`,
`gmail_client.py`, `google_calendar_client.py`, `drive_client.py` (read
only, through the mediator), `scheduling_engine.py`, `fetch_url.py`,
`email_to_pdf.py`, `doc_text.py` (reads only files under the EA's document
folders), `doc_write.py` (writes only .docx and .xlsx files under them; a
sheet value starting with `=` is written as text, never as a formula),
`poll_filler.py`, `compile_letter.py`, `ledger.py`, `project_store.py`, and
`style_profiles.py`. The scripts of an enabled plugin are also allowed, one
rule per entry point (docs/plugins.md). Every lane builds those rules from
`plugin_registry.py`. For a v2 plugin, the rules cover the accepted
templates over the files the owner's lock hashed, and only while the files
match that hash. For a v1 plugin, the rules cover the files on disk. A
permission rule's `*` crosses `/`. The lanes may write a plugin's `state/`
dir. The integrity hash and the persistence digest skip that dir. No rule is
a glob on a plugin directory, and no rule names a file under a state dir.
The LLM cannot run arbitrary Python, import libraries directly, or execute
unwhitelisted commands.

**The allow list is a boundary because every headless lane runs in
`dontAsk` mode.** ea-bot's Claude settings set `"defaultMode": "auto"`.
In auto mode, a tool outside `--allowedTools` goes to the auto-mode
classifier and can be approved. Every `claude -p` command line therefore
passes `--permission-mode dontAsk`. Under `dontAsk`, the CLI refuses any
tool the allow list does not name. The Python lanes (the chat, room and
DM lanes, the remote arm, the context export, the owner tools and the arm
backtest) take this from `claude_cli.apply`. That function raises on a
command that asks for another mode or for bypass. run-agent.sh and
run-plugin.sh write `dontAsk` into their own command line. `dontAsk`
still honors the allow rules and runs the hooks in ea-bot's
`~/.claude/settings.json`. The boundary audit warns when that file sets
hooks, allow rules or a bypassPermissions default. The interactive
resident pane and the ea-bot shell run in bypass on purpose (below).

**A hosted harness with no allow list runs with no network.** Codex and
Antigravity run a turn's shell commands with no allow list. The sandbox's
closed network is what keeps a turn from sending what it reads anywhere.
The bot's own network tools go through the mediator as the resident
(`mail_mediation.RESIDENT_NET`), within the limits of the run (Layer 5,
"The limits of a run"). Every Codex command line states the closed network,
the folders a run may write, and that the account's apps, plugins, hooks,
memories, MCP servers and rules files are off (`codex_cli.limit_flags`,
`RUN_OFF`). The hosted web search is on in a chat turn and in the check of
a reply, and off in every other run. No config file of the account or of
the working folder widens a run (docs/codex-harness.md, "What each run
states"). Codex sets `CODEX_SANDBOX_NETWORK_DISABLED` in each command of a
sandbox with no network.
On a Mac, Codex's own sandbox is the only one
around a turn, since macOS sandboxes do not nest. `codex_confined.py` runs
one command in it as ea-bot and shows that the command writes only in its
folder and has no network. `deploy/enable-codex.sh` runs it on the
new copy before that copy replaces the one in use. When it does not pass,
the step removes the new copy and stops before the sign-in. It then checks
the Codex that ea-bot had before. It removes that one when a command got
out of its sandbox. When the check gives no clear answer, that one stays,
and the step names the command that gives the work to Claude. A turn on
a Mac starts ea-bot's own copy by its path, so no other Codex on the
machine runs one (`codex_cli.resident_program`). One call is no turn: the
call that sorts mail runs your own Codex, as you, read-only and with every
tool off (`hosted_text.codex`, `as_owner`). On a Mac it starts only the
Codex that passed the step's last check, else Claude sorts the mail. The
step removes the record of a pass (`~/.ea-private/codex-checked`) before a
check. After a pass it writes there the path and the SHA-256 of the program
it checked, and both are compared before each call. The mail mediator cannot change that record. The doctor repeats
the check and FAILs when it does not pass. The `agy` CLI states nothing. An Antigravity
turn starts only on a network probe that passed
(`antigravity_turn.net_probe`). The probe runs one command in the `agy`
sandbox, in the live turns' mode and policy. That command must reach no
public address or name and see no proxy setting. The same command run as
ea-bot outside the sandbox must reach the internet. The result is kept in
the owner-private directory (`sandbox_proof.py`), where ea-bot cannot
write a pass. A pass holds for a day and for one `agy` binary. When no
pass is in force, the Claude run takes the turn. The probe shows the
sandbox at that moment. A change ea-bot makes to the CLI's own settings
stands until the next probe, a day at most.

**Codex in a container.** Codex keeps its own sandbox in the Docker install
(docs/docker.md, Codex). It makes one with the kernel's user namespaces,
which Docker's default settings refuse. `deploy/docker/codex.yaml` allows
them, and only where a person turned Codex on.

- *What it is.* A seccomp list, which is Docker's default plus five calls:
  `clone` for a new user namespace and any other namespaces asked for with it
  (Codex makes all of its own in one call), `unshare` for a new user
  namespace and nothing beside it, and `mount`, `umount2` and `pivot_root`
  (`deploy/docker/codex-seccomp.md`). And an AppArmor name in place of
  `docker-default`: `unconfined`, or `runc` where Ubuntu asks for a named
  profile. No service is privileged, none gets a capability, and the masks
  that Docker puts on `/proc` and `/sys` stay.
- *Which containers.* The ones that can run a turn: `bot`, `scheduler`,
  `setup`, `agent` and `owner`. The mediator, which holds the mail tokens,
  `init` and `signin` keep Docker's defaults. With Claude alone every
  container does.
- *What it costs.* A program in these five containers can make namespaces of
  its own and hold every capability inside them. It has no more rights over
  the computer or the container, and it reaches much more of the kernel's
  code: mounts, network devices, the packet filter and packet sockets. A
  fault in that code can lead out of the container. That is what an owner
  weighs for the bot and the scheduler, which hold the owner's sign-ins and
  secrets; without Codex neither has the allowance. AppArmor no longer stops
  a write in `/proc` or `/sys` that the other limits allow. The rest of the
  container's wall stays: its users are not root, and it has Docker's few
  capabilities.
- *What a refusal does.* At each start of these containers root asks for the
  check (`codex_confined.py check`, as ea-bot) and keeps the answer in
  `/run/ea-codex`, where neither ea-bot nor the owner can write.
  `codex_cli.run` starts no Codex turn without an answer that passed. There
  is no setting for a run without the sandbox.
- *Which program runs.* The check, each turn and the doctor start the image's
  own Codex by its path, with the image's own folders as the PATH. The check
  does not pass when anyone but root can change that Codex or the program
  that makes its sandbox.
- *Whose sign-in it uses.* ea-bot's is in the `ea-bot-codex` volume. The
  owner's own, which sorts the mail, is in `owner-codex`: the folder is
  0700 and the sign-in 0600, both the owner's, and root sets that again at
  each start. Only `scheduler`, `setup` and `owner` have the volume. The
  containers of the bot and of the agent shell do not. The owner's own Claude
  sign-in is kept the same way in `owner-claude`. The bot's container learns
  that one of these sign-ins ended from the record of the last run in the
  private volume, which has a time and no word of the sign-in.

**Connectors load only where a lane grants one.** The account's claude.ai
connectors (task trackers, docs, design, CRM, as well as Gmail, Calendar and
Drive) load into any run that does not pass `--strict-mcp-config`. A lane
that grants no connector tool passes `--strict-mcp-config` and sets
`ENABLE_CLAUDEAI_MCP_SERVERS=false` (`claude_cli.no_connector_env`). These
lanes are: the chat lanes when `_needs_mcp` says no, the remote arm, the
context export, the plugin runs whose manifest grants no connector verb, the
cron audit's tool-less verdict, and the owner tools. A lane that keeps the
connectors (the chat lanes with MCP on, the cron agents) reaches only the
read verbs its allow list names, because `dontAsk` refuses the rest. For the
bypass lanes, the shared deny list names every connector that no lane uses,
by server, and the write verbs of any connector by glob
(`mcp__claude_ai_*__*_create*` and the like).

**MCP grants are listed one by one, never as a glob.** A glob such as
`mcp__claude_ai_Gmail__*` or `mcp__claude_ai_Google_Calendar__*` would
also match `send_message`, `reply`, `forward`, `trash_message`,
`trash_thread`, `create_event`, `update_event`, `delete_event` and
`respond_to_event`. The confirm-token gate does not cover these verbs,
since it guards CLI verbs only, and mail mediation does not either,
since it sees only Bash shell-outs. So each grant is spelled out: 5
Gmail read/draft verbs, 4 Google Calendar read verbs (`run-agent.sh`
only), 3 Slack read verbs. The same list appears in `run-agent.sh` (`MCP_GMAIL` /
`MCP_GCAL` / `MCP_SLACK`) and `ea-chat-bot.py` (`_MCP_TOOLS`). The
resident pane (`scripts/ea-resident-inner.sh`) runs in bypass mode with
no allow list. For it, the deny list below is the only tool-level layer.

The `--allowedTools` glob for `graph_actions.py` is coarse
(`Bash(python3 .../graph_actions.py *)`) because it has to cover dozens
of legitimate subcommands. A complementary `--disallowedTools` list
denies the dangerous subset by name, regardless of how the LLM
constructs the command:

- `send-draft`, `send-gmail-draft`, and `send-draft` on `gmail_client.py`
  and `mail_actions.py` (the bot sends through `mail_actions.py`, which
  runs the provider send and its token and fingerprint check)
- `create-event`, `update-event`, `delete-event`
- `schedule-send`
- `request-confirm` (denied because it would otherwise let the LLM
  mint its own confirmation token and chain into `send-draft`)
- `gmail_client.py send-draft` (Gmail's own send path)
- `scheduled_sends.py add` (a send lever wearing a delay: it parks a
  draft the `*/5` cron later sends. The approved path is
  `graph_actions.py schedule-send` behind its confirm token.)
- `python3 -c *graph_client*` and the same for `graph_actions`,
  `gmail_client`, `google_calendar_client`, `drive_client`: a verb denial matches a
  command line, but importing the module and calling its function does
  not, so the import route is denied structurally
- every Gmail MCP send/delete verb and every Google Calendar MCP write
  verb, plus the three Slack MCP posting verbs
- `site_tools.py publish` and `overleaf_tools.py push`, which run only
  from the bot after the owner's click ("Public publishing" under Layer
  3), and raw `git push` in its plain form, behind a global option (`-c`,
  `-C`, `--git-dir`, `--work-tree`, any `--option`), as `send-pack` or the
  `git-remote-https` helper, as `subtree push`, and through an alias set
  for the call or in config. These rules match a spelling, so they are a
  backstop, not a boundary: a shell spells a push in more ways than a list
  holds. The boundary is that no lane grants raw git and the git tools
  push only from the bot after the owner's click

**The cron lanes have no web tools of the model's own.** `run-agent.sh`
leaves `WebFetch` and `WebSearch` out of its allowlist and adds both to
its `--disallowedTools`, and `run-plugin.sh` denies them too (no manifest
can grant them). The denial is a second layer under the lanes' `dontAsk`
mode, kept because a deny rule holds whatever the mode, and it reaches
subagents. A scheduled run reads untrusted mail with no one
watching; the page reads it needs go through `fetch_url.py`, which logs
every request. The chat and room lanes keep both tools; the bot records
each call (below, "Not claimed").

`google_calendar_client.py create-event` is not denied, on purpose (the
owner's decision). It is the EA-Managed auto-hold carve-out described
under Layer 5. Both the shim and the owner-side mediator enforce
`--calendar-id == EA-Managed` and no attendees. The client checks again:
without a button's approval, `create_event` and `_patch_event` refuse any
guest. `tests/test_gcal_ea_managed_writes.py` pins this. Every other Google
calendar stays GATED for the resident. On the owner side, the client
itself requires a one-time `create_google_event`, `update_google_event` or
`delete_google_event` token for such a calendar. Only the Create,
Reschedule or Delete button mints that token, and it holds for exactly
the guests on the card (`event_guests.confirm_key`). The carve-out refuses any
request that carries `--confirm-token`. The library functions check again
on their own (`create_event`, `_patch_event`, `_remove_event`). A write to
any calendar other than EA-Managed needs a process-local approval. The CLI
mints this approval after it has consumed the button token. The approval
is bound to the account, calendar, and title or event id. It is spent on
first use. An un-gated move or delete on EA-Managed reads the event first.
It goes ahead only when the event has no attendees and EA-Managed
organizes it (`ea_managed_event_refusal`). A meeting that someone else
invited the calendar to is not the EA's to change. On Outlook,
`clear-hold` likewise counts an event without `isOrganizer: true` as not
the user's.

The deny list lives in `scripts/disallowed-tools.txt`. Every Claude
invocation path loads it: the chat bot, `run-agent.sh` (cron-driven
agents), `run-plugin.sh` (plugin runs), `scripts/ea-bot-shell.sh`
(interactive shells for the operator), and
`scripts/ea-resident-inner.sh`. Both `python3 *graph_actions.py <cmd>`
and bare `*graph_actions.py <cmd>` patterns are denied. This covers
invocations with or without an explicit interpreter prefix.

This list is the ONLY enforcement layer for the resident lane. The
resident lane runs Claude with `--dangerously-skip-permissions`. In that
lane, the allowlist is moot and only `--disallowed-tools` still bites.
Anything omitted from the file is reachable from that lane.

The chat and cron lanes grant `Write` and `Edit` only as `Edit(path)`
rules on the paths the EA writes. These paths are listed in
`preprocessor/resident_write_paths.py`: state, docs, letters, research,
receipts, exports, plugin state, the tier file, the deck, site, doc-review
and Overleaf clones, `/tmp`. The shared deny list refuses the file tools
on ea-bot's Claude settings, CLAUDE.md files, user skills, agents,
commands and plugins, its systemd user units, and its shell rc files. This
applies in every lane, including the resident pane. It also refuses them
on the other files a later session loads
(`resident_write_paths.STEERING_RULES`): `~/.claude.json`, auto-memory,
rules and output styles, a project's `.claude/settings*.json` or
`.mcp.json` in any directory, the CLAUDE.md and CLAUDE.local.md files in
the docs and research folders, and the lane directories. It also refuses
them on every `.git` directory and `.gitattributes` file
(`resident_write_paths.DENIED_RULES`), because the clones sit inside the
write paths. The same rules name the places of Codex: its folder in
ea-bot's home, a `.codex` or `.agents` folder in any directory, and the
AGENTS.md files where a CLAUDE.md is refused. A Codex run is held by its
sandbox, which keeps it out of ea-bot's home and `~/.ea/config`. In the
folders it may write, the owner's process reports a new or changed
instruction file after each live run
(`preprocessor/instruction_files.py`), and a folder that it could not look
through to the end. On source files, the file tools also
fail at the OS level, because `ea-bot` lacks write permission.

MCP tools are conditionally enabled per-message on the per-thread lane.
When the task can be handled via Bash tools alone (scheduling, polls,
drafts, ledger ops), MCP servers are not started. This reduces the
attack surface.

**`fetch_url.py` enforces its own network access rules.** It is the EA's
only general-purpose outbound-network primitive. The URLs it receives
come from untrusted email. It enforces an SSRF (Server-Side Request
Forgery) policy in code (B8-01):

- only `http` and `https` schemes are allowed;
- the URL must name one plain host. `url_host.read()` is the one reader for
  every module that checks a host and then connects, and for the daily
  review. It refuses a URL with a control character, and one whose host
  part holds user info, a backslash, white space, a percent sign, a port
  out of range or a name that is not valid. It returns the URL rebuilt
  from the host it read (an international name in its ASCII form), and
  that text is what the request contacts, so the host that is checked is
  the host that is contacted. A redirect target passes the same reader.
  A host with a letter that the two editions of the name standard read as
  two names (sharp s, final sigma, a joiner) is refused too, and the
  reason says to give the host in its `xn--` form, which is accepted;
- the host must resolve to a globally routable address. The function
  `_classify_address()` refuses loopback, RFC1918, link-local (including
  `169.254.169.254` and `fd00:ec2::254`), CGNAT/Tailscale `100.64/10`,
  multicast, reserved, unique-local IPv6, and the IPv4-mapped / 6to4 /
  Teredo forms of any of those;
- redirects are followed one hop at a time with `allow_redirects=False`.
  Each hop is re-validated. A public URL cannot redirect the fetcher to
  an internal service. The maximum is 5 hops.
- DNS is pinned to the validated addresses for the life of the request
  (`pinned_dns()`). A DNS rebind between the check and the connect cannot
  redirect the request to a different address. While a host is pinned, no
  other name resolves for that request, except a proxy the environment
  names.
- the browser path (`--js`, and `web_browser.py`) has no working network of
  its own. The browser stops each request of every page, frame and worker
  (`Fetch` of its debugging protocol), `browser_broker()` makes it in
  Python under the same policy, and the browser gets the answer. A
  redirect goes back to the browser with a target that names one plain
  host, and the request that follows it is stopped and checked like the
  first. The browser applies its own rules to each hop: a cookie stays
  with its site, and a page reads another site's answer only when that
  site allows it. A form's data is not sent on to another site. A page's
  WebSocket reaches no server. The requests of a page run at the same
  time, at most 16, each on a connection of its own that is pinned to its
  own checked host. The address goes out as the browser wrote it. One
  response is at most 8 MiB, and all of one browser run together 128 MiB.
  One time limit covers the whole run (60 seconds for `--js`, 110 for
  `web_browser.py`): at its end the browser closes. A read without
  `--js` has one time limit too, all of its hops and the body together
  (`http_answer.within`: 60 seconds for a page, 100 for a saved image);
- raw HTML is capped at 2 MB;
- `--save-image` is the one mode that writes to disk. It applies the same
  policy and log. It saves only a PNG, JPEG, GIF or WebP file, identified
  by its first bytes. It never saves SVG, which can carry script. It
  never saves a page or an archive. The file is at most 15 MB. It is
  written to a new file (`O_EXCL | O_NOFOLLOW`, mode 0644, a plain file
  name) in a folder that resolves under the decks' workspace or
  `~/.ea/state`. A GET with a URL was already possible, so saving the
  body opens no new way out. The log records the file's size, type,
  SHA-256 and destination.
- every fetch, block and error is appended as one JSONL record (URL,
  resolved IP, method, outcome) to `~/.ea/logs/fetch-url.log`.

**The on-demand browser (`web_browser.py`) uses the mediator queue without
owner privileges.** The service drops to the `ea-bot` user with a clean
environment and a fresh browser context. It does not use any owner token,
cookie or login session. Every HTTP request, redirect and subresource is
fulfilled by `fetch_url.py`'s broker, through the same host reader,
public-address policy and pinned DNS. Requests
ignore environment proxies and netrc credentials. Service workers,
WebSockets and downloads are blocked. Chromium uses a nonworking proxy,
with QUIC disabled and WebRTC configured to prevent non-proxied UDP. Only
the checked Python broker has a working HTTP transport. This follows the
proxy handling described in
[RFC 8828](https://www.rfc-editor.org/rfc/rfc8828.html). These are browser
configuration controls, not a separate kernel network namespace.
Screenshots use the confined resident writer.

Public reads need no card, as with the existing readers. Generic data
entry is broader than the older domain-restricted scheduling poll tools.
Both fill and submit first stage an owner confirmation card. Writes fail
closed without the mediated owner-confirmation service. The one-use token
binds the exact form URL, actions, answer values, permitted HTTPS
origins, upload hashes, final control and success marker. The card
refuses hidden formatting or a payload it cannot show in full. The
mediator never accepts an approval token from a model's request. Its
clean worker can only stage. Only the bot's owner-click executor supplies
the token to the resident worker. Files are confined to existing EA
roots. No links are allowed. Each file is at most 20 MiB. The system
rechecks file hashes and freezes the verified bytes before entry. Once
entry starts, all requests, including GETs and redirects, must remain on
the approved HTTPS origins. A click without completion text, or a
submission timeout, the browser's own time limit included, is an unknown
outcome. It is not a successful
submission. It is not a safe automatic retry.

This preserves the existing owner/credential and internal-network
boundaries and adds a code gate for the new disclosure capability. It does
**not** prevent general exfiltration through an allowed read URL. A
convinced model can still put text in a URL, just as with `WebFetch` or
`fetch_url.py` (the stated limitation below). A browser compromise also
runs with the resident's existing Unix permissions, as with the older
Playwright tools. This is not a claim of a separate browser OS sandbox.

The other modules that reach the network log there too
(`preprocessor/outbound_log.py`): `booking_link.py`'s cal.com and Calendly reads,
`list_digest.py`'s redirect walk (each HEAD hop), and `poll_filler.py`'s reads
and submissions (host, poll id, the fields sent and their sizes). An owner
process writes the same records to the owner-private `outbound-owner.jsonl`
instead. The bot's weather read for the forecast line at the top of Today
(`sky.py`) is an owner process and logs there. Weather is on by default: an
install that knows an exact place (a home place the owner saved, a place his
phone sent with his permission, a "Where am I?" place, or a calendar place:
a trip block's, or on the day he flies the place his flight goes to, so the
rounded place of his destination is sent too)
asks Open-Meteo for the forecast at that place, one GET to
`api.open-meteo.com` with the place rounded to 0.1 degree (about 11 km) and
a request that the answer name that place's time zone (`timezone=auto`), at
most every 30 minutes and only while a device reads Home or one looked in
the last two hours. An install that never gave a place sends nothing. To
turn it off: Settings, Home, Weather, or `python3 preprocessor/sky.py mode
off` as the owner; off also deletes what the phone reported about where it
is (docs/webchat.md, Weather). `poll_filler.py fill-poll` puts only the
user's configured display name on a poll and refuses any other `--name`.
`email_to_pdf.py` renders with scripts off, the browser context offline and every
request the mail's HTML makes aborted, so a receipt PDF fetches no image or
tracking pixel. The count it refused goes on the log.

### Layer 3: Token-gated commands (defense-in-depth)

**Protects** every send, event, delete, deferred send and publish.
**Against** a hijacked assistant. **Limit:** the token proves your
press, not your judgment: read the card, which shows everything that
reaches other people. **Verify:** a card's buttons carry a lock; a
draft that changed after its card gets a new card. **Owner step:**
none.

`send-draft`, `create-event`, `update-event`, `delete-event`, and
`schedule-send` require a one-time token. (The bot creates an Outlook
event with no attendees without a press, "Gated actions" above, but it
runs the same token check to do so; the model cannot call the verb.) A token is a random value
that the bot generates and that a gated command must present before
it will run. Tokens work as follows:

- The bot's Python code generates a token only when the owner presses
  the card's button in the chat.
- The bot keeps the tokens in `pending-confirmations.json`, with file
  locking, in the owner-private directory. (Only on an install without
  mail mediation, where the tools run in the resident's process, does
  the file sit in `~/.ea/state`; `graph_actions._owner_state_dir`.)
- Each token is valid for 30 minutes and is consumed on use, so it works
  only once.
- The CLI layer (`graph_actions.py`) validates the token. After
  validation, it mints a process-local approval for the library layer
  (`graph_client.py`).
- For a send, the token is bound to the content fingerprint of the draft
  the owner reviewed. The send verb re-reads the draft and refuses to
  proceed if the content has changed (see "A send approval is bound to
  the content" above).

The LLM never sees or generates tokens. Layer 2 above denies the LLM
access to the `request-confirm` subcommand that mints tokens. Because
the LLM cannot call this subcommand, it cannot mint its own token.

**The state directory is not a trust anchor.** The `ea-bot` user owns
`~/.ea/state`, and the directory is group-writable (setgid `ea`). The
model's user can read, rename, or replace any file in it. So no gate
rests on a file there. What prevents misuse is threefold. First, a
gated verb runs only with a live token that the bot's Python code mints
after an owner action. Second, the CLI and the library each validate the
token independently. Third, the mail tokens sit with the owner-side
mediator (Layer 5). A file that ea-bot writes in the state directory can
make a token lookup fail. It cannot make a send happen.

The bot's own confirmation bookkeeping lives outside ea-bot's reach, in the private
directory `/home/<you>/.ea-private/` (`EA_PRIVATE_DIR`, owner-only `0700`;
`/home/<you>` itself is closed to ea-bot). This directory holds the card registry
(`chat-cards.json`: each live card and its action values), the two button stores
(`button-payloads.json`, `draft-confirmations.json`), and the Slack webhook file.
If a reader cannot find a button store in the private directory, it looks once at
the earlier path under `~/.ea/state` and moves the file to the private directory.

**The two checks are independent.** After the CLI validates and
consumes the real token, it calls
`graph_client.issue_inprocess_approval(action, identifier)`. That call
mints a random value bound to `(action, identifier)`, which exists only
in that process's memory and is spent on its first use. The library
checks that value (`_validate_library_token`); no string on disk, and no
prefix, satisfies it. Every gated library call checks it:
`create_event`, `delete_event` and `update_event` always, a pure change
of time included, since Outlook mails a reschedule to every attendee.

**Deferred sends carry a second, longer-lived credential.** A one-time
token expires in 30 minutes. A scheduled send may fire days later. The
queue file (`~/.ea/state/scheduled-sends.json`) sits in an
ea-bot-writable directory, so the file alone proves nothing.
`schedule-send` therefore signs the entry with an HMAC-SHA256 over
`(draft_id, send_after, fingerprint)` (payload version 2), keyed by
`~/.ea/auth/scheduled-send-hmac.key` (owner-only `0600`, minimum 32
bytes). The fingerprint is the content the owner reviewed on the Schedule
card. `schedule-send` takes the fingerprint from the one-time token,
checks that the draft still has it, and the queue entry stores it beside
the signature. The `*/5` cron re-verifies that signature before it
touches the Graph token. Then it reads the draft again and sends only
when its content still has the signed fingerprint. `send_draft` checks
once more right before the send. A draft changed after the click is
dropped with an alarm and nothing is sent. Verification is
**fail-closed**: a missing key, an unreadable key, or a short key means
nothing sends. An entry that ea-bot writes, edits, re-times, copies onto
a different draft, or re-points at other content fails verification and
is dropped with an alarm. A bare `pre-approved:` marker fails too. A
version 1 entry (`pre-approved:v1:`) binds no content, so the cron
drops it with an alarm that says to schedule it again, even when its
MAC is valid. The rows the send closes are bound at the same click:
`schedule-send` takes the rows the owner's record of the draft names
then, no wider than the rows the card held when it went up, and signs
that list with the same key, bound to the entry's credential
(`scheduled_sends.rows_signature`). When the send goes out, only a list
whose signature verifies is closed. A row the draft came to name after
the click, a row only the queue entry names, and every row of an entry
with no signed list get a close proposal for the owner to confirm; the
mail itself still goes out as approved. Both checks that can fail
without user involvement (ISO parse, key readable) run BEFORE the
one-time token is consumed, so an operational fault never burns an
approval.

The HMAC guarantee needs a key `ea-bot` cannot replace. Write permission
lives on the directory, so the key's own mode is not enough: the auth
directory itself is the owner's, never `ea-bot`'s at any moment
(`scripts/install/setup-ea-user.sh`, `deploy/tree-custody.sh`; Layer 5,
"Mail mediation is installed by the mandatory hardening"), and on Linux
it is pinned so that `ea-bot` cannot rename it aside ("The auth
directory is pinned").

**Public publishing.** `site_tools.py publish` (a GitHub Pages site, or a
private status site that partners read) and `overleaf_tools.py push` put
the EA's work in front of other people. They are button-required too
(`preprocessor/publish_gate.py`). The EA commits in its clone and stages
`~/.ea/state/pending-publish.json` naming the target and one commit. The
bot claims the file, runs the tool's read-only `preview` as ea-bot (from
the bot's own deployed tree, with a clean environment), and posts a card.
The card shows the files the commit changes, the remote head it lands on,
the first added lines of each file (with counts of the rest), and a scan
of the added lines for email headers, email addresses, phone numbers and
message-id-like strings. The scan runs owner side on the diff text. For a
site, the card names the repository. Its reach comes from GitHub's
anonymous answer for that repository. Its title and address come from an
owner-private `~/.ea-private/sites.json` when the owner keeps one.
(github.json is ea-bot space, so the card says when they come from there,
and a sites.json that names another repository stops the card.) The click
mints a one-time token bound to {target, commit, base}, plus the
repository for a site and the project id for an Overleaf push. The bot
runs the gated verb as ea-bot with the token in `EA_CARD_TOKEN`. The verb
refuses unless the remote head still equals the base the card showed, the
clone still names the project the card showed, and the token takes. Then
it pushes exactly that commit (never a force). A refusal before the push
leaves the token unspent. A token works once.

The clones are ea-bot space, so every git call of `site_tools.py`,
`doc_review.py` and `overleaf_tools.py` goes through one runner,
`preprocessor/safe_git.py`. It clears `GIT_*`, turns system and global
config off, reads attributes from the empty tree (no `.gitattributes`
applies), overrides the single keys that name a program or a diff prefix
(hooks, fsmonitor, pager, editor, ssh command, credential helper, gpg
programs, diff prefixes), and refuses a clone whose `.git` is not a plain
directory, whose `.git/config` holds a key outside a short allowlist
(no filters, diff or merge drivers, includes, URL rewrites, push URLs,
proxies or aliases), or whose `.git/info` holds an attributes or grafts
file. Fetch and push go to a URL built from owner-trusted config
(`github.json` for a site and the review repo, the bound project id for
Overleaf), never the clone's remote. The preview diff the card shows and
scans runs with `--no-textconv --no-ext-diff --text --src-prefix=a/
--dst-prefix=b/`, so no attribute hides a change as binary.
The tokens use plugin_cards' store under a card id no plugin manifest can
declare: on a mediated install the bot mints into the owner-private
directory and the verb's check goes through the mediator's `plugin_cards
consume-token`, so no file ea-bot writes passes it. The limit: the GitHub
and Overleaf credentials sit in ea-bot space, so the gate binds the EA's
tools, not the credentials. A lane with raw git or a raw HTTP client and
the token could push without it; the lanes grant neither, the deny list
names `git push`, and the resident pane (bypass mode) is bounded by that
list alone. `doc_review.py` (the private review repo) stays un-gated.

### Layer 4: Interactive confirmation (owner action on the bot's own connection)

On Slack, the bot runs Socket Mode. Interaction payloads arrive on the
websocket that the bot opened with its app-level token. The bot does not
verify a signature on these payloads because `SLACK_SIGNING_SECRET` is
unused. The payload identifies the Slack user who clicked. The bot checks
that user id against `EA_SLACK_OWNER_ID` before it performs any other action.
The security anchor is the combination of the connection and the owner check.
Only Slack can send a payload on that socket. Only a user in the workspace
can click. Only the owner's click passes the check. The LLM cannot reach the
socket because it cannot read `SLACK_APP_TOKEN` from
`~/.ea-private/secrets.env`, which has owner permissions `0600`.

On the web chat, the security anchor is the bot's own HTTP API on
loopback. This API accepts a request as the owner's only with the
owner's credential. This credential is the Tailscale login header on
tailscaled's own connection for a request from another device of the
tailnet, or the pairing cookie described in the Web chat section below.
A 48-hour guard limits a card's life. The LLM cannot open the store,
read the pairing token, or post as the owner.

The primary barrier under both methods is Layer 1. The LLM runs as
`ea-bot`. It holds no chat credential. It cannot mint confirmation
tokens. It cannot run the gated verbs.

### Layer 5: Token custody (mail mediation)

Layers 1 to 4 keep the model from *asking for* a send. Layer 5 removes
the *capability* underneath it.

**Protects** the mail tokens. **Against** a hijacked assistant.
**Limit:** the resident still reads mail and makes and changes drafts
through the mediator's SAFE verbs, so it reads what you can read.
**Verify:** the audit's mediator lines (with their decoy requests) and
the doctor's `mediator` row. **Owner step:** the root step. The Microsoft Graph and Google OAuth tokens in
`~/.ea/auth/` are the owner's: `0600`, or `0660` in the owner's own
group, which the owner checks accept only while that group holds no other
user. So the `ea-bot` user that runs the LLM cannot read them and cannot mint a Graph/Gmail access token at all. A
send therefore has no credential to use, independent of any prompt or verb
gate.

The resident still needs to read mail and create drafts, which require those
tokens. The SAFE verbs (search, read, draft, reversible inbox ops) are
transparently forwarded to an owner-side systemd service called
`ea-mail-mediator`. This service holds the tokens and executes requests on
ea-bot's behalf via a request queue in `~/.ea/state/mail-queue`. An answer
there that no caller takes is removed after an hour. The GATED
verbs (send, send-gmail-draft, schedule-send, calendar create/update/delete)
are refused. They are refused **twice**: first at the ea-bot shim
(`preprocessor/mail_mediation.py`), and again server-side at the mediator
(`preprocessor/mail_mediator.py`). The mediator re-validates every request
against a default-deny allowlist. Even a resident that bypasses its own shim
and writes a raw `send-draft` request straight into the queue is refused by
the service that holds the tokens.

**Path confinement.** Every file-path flag (`--output`, `--body-file`, `--path`,
`--file`, `--screenshot`, `--attachment`, `--out`, `--dest`, `--input`) must resolve
inside `~/.ea/uploads`, `~/.ea/receipts`, `~/.ea/state` or `/tmp`. A symlink whose
real target leaves those roots is rejected. The checking process must also be able
to prove the path is valid. A path with a part it may not look at (a folder it may
not search, a link loop, a link that leads nowhere) is refused as "cannot be
checked". The function `mail_mediation.path_place` reads only `os.lstat` and
`os.path.realpath(strict=True)`, so it gives the same answer on every supported
Python (`Path.is_symlink()` does not). The attachment read folder is 2770 so that
the mediator, a member of the group, can look in. `_file_args()` parses both argv
spellings argparse accepts, `--body-file /path` and `--body-file=/path`, so the `=`
form gets the same check. The owner-side mediator runs the same function again.
The mediator also forwards a length-capped,
charset-restricted `EA_RUN_ID` into the child environment. This ensures mediated
draft mutations are attributed to the dispatch that caused them.

**Option spellings.** Path confinement matches a file flag by its exact
spelling, so no other spelling may reach a file option. Every mediated
parser and subparser sets `allow_abbrev=False`. This means
`--body-f /path` is an unrecognized argument, not `--body-file`. Both
halves of the boundary also refuse a request that carries any option token
that is not an exact option of that verb's parser, with or without
`=value`, and a short or alias spelling of a file option
(`mail_mediation.option_error`, run first in `sanitize()`). The option set
comes from the source of the tool the mediator executes, so it cannot
drift from the parser. `tests/test_mail_mediation.py` checks it against
the parser argparse builds. An owner plugin's parser is not readable
there, so for a plugin verb a strict prefix of a file flag is refused. A
request that gives an option twice is refused too, unless that verb's
parser appends it (`action="append"`, `extend` or `count`, read from the
same source). Argparse acts on the last use, and a check that read another
use could approve one `--calendar-id` while the child wrote another.
`tests/test_mediator_argv_tripwire.py` sets every single-value option of
every mediated verb twice.

**The verb that runs is the verb that was checked.** The allowlist reads
the request's verb field, and argparse takes the subcommand from argv, so
`argv[0]` must equal that verb. Nothing comes before the subcommand, so no
top-level option can be set. The mediator also passes the checked verb to
the child (`EA_MEDIATED_VERB`), and each mediated tool's own parser exits 2
unless it resolved that verb with every top-level option at its default
(`mail_mediation.check_child_parse`). `gmail_client.py send-draft` consumes
the same one-time Send token as `graph_actions.py send-gmail-draft`, and
`recolor-tokens` writes the EA-Managed calendar only, so no Gmail send or
calendar write rests on the verb check alone.
`tests/test_mediator_argv_tripwire.py` checks the outcome with each tool's
`build_parser()`.

**The limits of a run.** The assistant writes the request, so the run
label in it proves nothing by itself. The mediator decides once per
request what the run may do (`mail_mediator._standing`), the same for a
Claude run and a Codex run:

| The run | What proves it | Its limits |
|---|---|---|
| a chat turn, a button's turn, a side draft, the proactive scheduler | a live entry in the bot's own registry (`~/.ea-private/bot-inflight.json`), which the assistant cannot read or write | none beyond the verb table and the gates; the draft gate still asks the proactive scheduler for its evidence |
| the check that reads a reply before it posts | a mark on its run id that the bot keeps in `~/.ea-private/checked-runs/` before the check starts and never takes back | reads only (`mail_mediation.READ_VERBS`): every verb not in that list is refused, also when the request is handled after the check or the turn ended |
| the assistant's shell, the resident pane, a tool or a card step that an owner process runs as the assistant | a random token that the owner's side makes before the start and keeps in `~/.ea-private/owner-runs.json` (`preprocessor/owner_runs.py`); a shell's ends when the shell closes | as a chat turn |
| a scheduled run, a scheduled plugin, an MCP call | nothing: its label begins with `cron-`, and no token lifts that | the draft gate, the keep rules for mail, and of the network tools only the page read, the booking links and the grants of its plugins; no deck is put on the network or taken off it (`SCHEDULED_REFUSED`) |
| any other run | nothing | a scheduled run's |

When the registry gives no answer, a run has a scheduled run's limits, so
it keeps its reads, and the mediator's log gives the reason
(`REGISTRY-UNREADABLE`). Each refusal says what to do instead. A turn's
entry counts its age from the start of its latest run of the model, so a
turn that needs several keeps its rights to its end. A registry the bot
could not write is written again until it is, so a turn that ended leaves
it. The check of a reply does not run when its mark cannot be kept, and the
first reply posts.

An owner plugin's verb is a read when its manifest says so (`reads`,
docs/plugins.md), which the owner accepts with the plugin's other
capabilities. For a verb whose manifest does not say it, a name that begins
as a read does (`PLUGIN_READ_PREFIXES`) is taken as one.

The verbs that write a draft are refused for every run while drafting is
off for the install (`mail_mediation.DRAFTING_VERBS`). The mediator reads
that switch as an owner process does, and an unreadable one counts as off.
The lanes' deny list (`scripts/disallowed-tools.no-drafting.txt`) still
says the same to a Claude run. `tests/test_mediator_run_limits.py` compares
the two and holds a verdict for every verb in the table.

**Limit:** all runs of the assistant are one account of the computer, and
the system does not hide the processes of one account from each other. So
these limits hold a run to its own kind; they are no wall between two runs
of the assistant that are live at the same moment. The gated verbs
do not rest on them: no label and no token opens one.
**Verify:** `REFUSED-CHECK`, `REFUSED-SCHEDULED` and `REFUSED-DRAFTING` in
the mediator's log. **Owner step:** the root step, which makes the token
file and the folder of marks read-only to the mediator's sandbox; start a
new shell and a new resident pane after the update, since an older one has
no token.

**The mediator's sandbox.** `ea-mail-mediator.service` runs with
`ProtectSystem=strict` and `ProtectHome=read-only`. The file system is
read-only to the mediator except ea-bot's home (the queue, the token
files and the allowed roots), `/tmp`, sudo's state, its staging root and
the owner-private directory. Of that owner-private directory, what owner
processes outside the sandbox load and trust stays read-only: the
services' env files, the chat, mail account and update settings, the
plugin lock and its policy, the card and confirmation stores, the record
of your own words, the work the chat bot carries on with after a restart
or a failed turn, the web chat's store and keys. `PRIVATE_READONLY` in
`deploy/mediator-sandbox.sh` and in `deploy/macos/mediator-sandbox.sh`
is the list, the same names in both, which a test compares. A new file
that an owner process writes there and trusts goes in both. A longer
list reaches an install only with the root step
(`sudo bash deploy/harden-permissions.sh`, on a Mac
`sudo bash deploy/macos/install-services.sh`). Until it runs, the audit's
`mediator guard` line on Linux and the doctor's `hardening:` line on a
Mac say that the profile in place is from an older list. The files the
mediator itself writes there (the plugin card tokens, the
owner plugins' folder) stay writable to it.
The owner's credential stores are hidden (`~/.ssh`, `~/.gnupg`, cloud and
developer tool logins, browser profiles, the keyring, the owner's own
Claude login). Its network is not limited. **Protects** your other files and services
from a fault in the mediator or in a tool it runs, such as a parser bug
that a crafted mail triggers. **Against** a compromised owner-side
service. **Limit:** the network stays open; the sandbox does not yet
close every path from the mediator to your other processes and session
services (#941); and without AppArmor 3 or later, a guarded file is writable to
the mediator after its first rewrite until the mediator restarts
(#942). **Verify:** the audit's `mediator guard: owner files stay
read-only to the mediator` line and the doctor's `hardening:` rows.
**Owner step:** the root step. `NoNewPrivileges=` and the
options that imply it stay off, because the resident-side file copies run
through `sudo -u ea-bot`. `deploy/mediator-sandbox.sh` holds the lines.
`enable-mail-mediation.sh` writes them into the unit and
`harden-permissions.sh` into its drop-in.

Two guards keep those owner files read-only. The first is a read-only
mount of each file (`ReadOnlyPaths=`) and an inaccessible mount of the
credential stores (`InaccessiblePaths=`). A mount sits on the file it was
made on. Owner processes rewrite these files by rename
(`owner_trust.write_owner_file`). The kernel's `vfs_rename` calls
`detach_mounts` on the replaced file. This unmounts every mount on it in
every mount namespace. After the first rewrite, the new file is writable to
the mediator until the unit restarts. A name that does not exist when the
unit starts gets no mount. `tests/test_mediator_guard_live.py` shows both
guards on a real unit, on a disposable GitHub-hosted runner only. The second
guard applies where AppArmor 3 or later runs (Ubuntu, Debian, SUSE). The
unit runs under the profile `ea-mail-mediator`
(`/etc/apparmor.d/ea-mail-mediator`, written and loaded by the same two
scripts). The profile allows what an unconfined process may do, except
leaving the profile, loading policy, making a user namespace, or changing
mounts. The profile refuses a write, a new file, a rename onto or away, a
removal, and a hard link at each listed name by its path. It also refuses
any read of the credential stores. A path rule does not care which file sits
at the name. So a rewrite, a name made later, and a path through another
process's `/proc/<pid>/root` change nothing. The profile has two forms
with the same denials. AppArmor 4 has one rule for all an unconfined
process may do and one for a user namespace. The form for AppArmor 3
(Ubuntu 22.04, Debian 12) lists the classes that parser knows and, in
place of the user namespace rule, refuses the capability every change of
mounts needs. A parser and a kernel of different ages do not always agree
on what a rule covers, so the step asks, under each form, whether a
process can still make a unix socket and is refused a look into another
process, and takes the first form where both hold, or none. It asks under
a trial name, so a running mediator keeps the profile it has until a form
is chosen. Where the profile cannot load (no AppArmor, as on Fedora and
RHEL; a home path a profile cannot carry plainly), the unit keeps the
mounts alone. That is a weaker level, and it stays one (#942): a guard by
path on such a host needs the trusted files in a read-only folder of their
own, a move of data that is not made. The audit, the doctor and the status
light say which level the host has, with the reason. After the restart,
`harden-permissions.sh` checks the mediator's label and sends one harmless
request through its queue, on every host. When the mediator does not
answer, the step leaves out in turn the lines a newer step added (the
profile; the process list of its own; the hidden session and daemon
folders; all of them), keeps the first form in which it answers, fails,
and names what it left out. When it answers no way, none of those lines is
the cause and the whole sandbox stays on. The drop-in a run replaces stays
beside the new one (`harden.conf.before-<time>`, a name systemd does not
read), and the step prints the copy that goes back. The boundary audit and
the doctor read the guard on the running unit (`preprocessor/mediator_guard.py`). This
reads the mediator's AppArmor label and checks `access(W_OK)` of each listed
file through its `/proc/<pid>/root`, which answers from the mediator's own
mounts and writes nothing. The result is one of three outcomes: a pass under
the profile when the profile file is the one this code writes (a warning
when it differs or cannot be compared: the label names a profile, not what
it holds), a warning that names each file writable to the mediator, or a
result that says the guard rests on mounts alone. One listed name is a
socket, `webchat-serve.sock`, which root's `tailscale serve` connects to:
whoever holds the name gets your web chat's requests. The profile refuses a
bind, a removal and a rename at it. Its mount stops a move of the name
aside only until the bot makes the socket again, so the audit reads the
mediator's mount table for it and names it when no mount is on it. The
warning says why the profile is not in use, names what else is open, and
names a fix only when one changes the level: the root step on a host that
can run the profile or whose unit lacks a line, a restart of the mediator
when a mount went, none when the mounts are all the host has. A host whose
AppArmor runs can still not hold the profile: the root step declines it
when the parser takes no form of it, when no form serves under the kernel,
or when the home's path has a character a profile does not carry plainly.
A try that gave no answer is none of these: the step keeps no reason for
it and stays the fix. One case of no answer does become a reason: a socket
the mediator's work needs that fails under the profile with the same error
number, in the same forms, on two runs of the step in a row.
The step then leaves its reason in
`/etc/ea/mediator-apparmor.declined`, a file of root's that the mediator
cannot write, and takes the file away when a later run loads the profile.
Beside the reason it keeps what the reason is tied to: the kernel, the
parser, and one word for what the step asked (its forms, each form's
profile text, the code that asks). The guard reads the file only as a
regular file that root holds and no one else can write, and makes that
word again from the code it runs. The warning then gives the step's reason
and names the step as one to run again after an AppArmor or kernel update,
not as a fix for now. Once the running kernel or the parser is another one
than the step asked, or an update of Tacitus changes what the step asks,
the step is the fix again. The status light shows the audit's row.

The mounts are the mediator's own, and it runs as you, so two ways lead
past them to everything you may write (#941). Each is closed twice where
the host allows. The first is another of your processes: its `/proc` entry
leads into its own mounts, where none of the sandbox's apply, and shows its
memory and environment. The profile refuses the mediator every look into
another process. Others may still look at the mediator, which is how the
audit reads it. On systemd 257 or later the unit also sets `PrivatePIDs=yes`,
so the mediator has a process list of its own with no other process in it.
Process 1 of such a list is handed every process whose parent ends first,
so the mediator forks at its start (`preprocessor/first_process.py`):
process 1 stays as a small first process that waits for whatever it is
handed and passes a stop on, and the mediator runs as its child and waits
only for the children it starts. Without
the profile `ProtectProc=invisible` hides what other users run. With the
profile that line is left out, since the kernel hides from a process each
`/proc` entry it may not look into and the mediator's own programs would
not see one another. The second is your session's sockets, since a
read-only mount does not stop a connect. The unit hides `/run/user` (the
user bus, your service manager, the agents, the display), `/run/screen` and
the display's folders in `/tmp` as whole folders, and your tmux folder when
it exists at the start. The profile refuses a listed set by path whenever
it is made (key agents, terminal multiplexers, the display, the bus,
editors' servers) and the session bus as D-Bus names it. The display's
cookie files and the input method's bus folder are hidden with the
credential stores. A socket with an abstract address has no path (the
display's, which on many desktops asks a local user for no cookie). The
profile carries one rule that refuses a connect and a datagram to every
such address, where the host's kernel holds it: each kernel line mediates
those its own way, so the root step asks, under the profile, whether a
process is refused such a connect and such a datagram and keeps the
sockets its work needs, and writes the rule only then. The step's output,
the profile on disk and the audit's verdict say which form the host has.
A step that got no answer from the kernel says that, not that the kernel
lacks the rule, and the audit warns until a run of the step has an
answer. A third way is a group: systemd gives the unit every
group your account has, and a group can open a daemon that acts as root for
whoever connects (a container or virtual machine manager's control
socket). The mediator needs none of them, so the unit hides those sockets
and their folders and the profile refuses them by path. Without the
profile the hiding of a socket lasts until its daemon makes the socket
again, and the audit names one that answers. What stays open: with neither
the profile nor systemd 257, another process of yours through `/proc`;
without the profile, a socket made in `/tmp` after the mediator starts and
every socket with an abstract address; with it, a socket with an abstract
address where the kernel does not hold the rule; and at either level a
file or a socket of yours under `/tmp` or your home, or a daemon's socket a
group of yours opens, with a name the lists do not have. `/tmp` is a write
root the mediator shares with the assistant's account, and the mediator
runs as you. A `/tmp` of the mediator's own does not fit: the programs it
starts as the assistant's account (a Codex turn's forwarded verbs, a
plugin's script, the browser tools) share the unit's mounts and name files
in the real `/tmp` themselves. So your session is closed to the mediator
as far as the lists and the rule on abstract addresses reach, not as a
class (#941 stays open for that), and the audit's verdict ends with what
the host's level leaves open. `sandbox-live` in CI tries each way on three
Ubuntu releases, makes the calls of the mediator's own work in the same
unit and runs `mail_mediator.py` itself in it, where it also leaves a
process behind in the unit's process list and shows the first process
clears it.

On macOS, the mediator's LaunchDaemon starts it through a root-owned launcher
with `--sandbox`. This runs the mediator under `sandbox-exec` with a root-owned
profile. The profile is `deploy/macos/mediator-sandbox.sh`, written by
`deploy/macos/install-services.sh`. The profile allows everything by default and
denies only what it names. It denies writes outside the same roots. It also
denies writes to the owner's own temporary and cache folders, which macOS keeps
per user, and to `/dev`. It denies writes to the same read-only owner-private
files, and a change to the owner-private folder itself. These files are
matched by path, so if an owner process rewrites one, it stays read-only. `tests/test_mediator_guard_live.py` shows this on a
GitHub-hosted Mac, and runs `mail_mediator.py` itself under the profile
there: it answers a request through its queue, and a PDF read from inside
the profile gives the text and the confinement of a read outside it. It denies reads and writes of the owner's credential stores:
the keychains, `~/.ssh`, `~/.gnupg`, browser profiles, and cloud and developer
tool logins. It denies launchd job creation, preference writes, Apple Events, the
keychain's services, mounts and the system's services that make them, and starting `launchctl`, `osascript`, `open`, `defaults` or
`security`. Your session is out of reach as on Linux (#941): a connect to
a unix socket is refused except the system's own in `/private/var/run` and
those in the mediator's own places (your key agents and terminal
multiplexers sit in `/private/tmp`, your home and your temporary folder),
and so is a look at another process's program path, working directory and
open files. The process list and a process's memory use stay readable, since
the PDF reader's memory watch reads them. What the profile does not name
stays open, including network access.
The profile names a remote address only as localhost or any. The Apple Events
denial does not stop every Apple Event: the profile refuses to start `osascript`,
but code of the mediator's own could still send one. The profile stays
allow-default; a deny-default profile is not built, since a wrong one stops mail
and no Mac with real accounts is there to prove it on. The launcher exports only the keys a
service takes from its env files. A missing or loose profile stops the mediator
rather than running it unconfined. After the switch, the root step requires the
same pid twice and one harmless request answered through the queue
(`preprocessor/mediator_ping.py`). If either check fails, the mediator goes back
to the launcher without the sandbox. The step then fails and says so. The
doctor's `hardening:` line names the profile and asks the same question.

macOS does not start any setuid program from inside a sandbox. So `sudo`
is the one program the profile lets out, under `with no-sandbox`. A
profile cannot narrow which command that sudo runs. sudo runs only what
the owner's sudoers rules allow without a password: commands as ea-bot,
the two service restarts, and the PDF reader's wrapper. Those commands run
outside the mediator's sandbox, unlike the Linux unit's. A command as
ea-bot has ea-bot's own rights and no more. The wrapper runs the PDF
reader's child under the PDF reader's own sandbox. A restart starts a
service under its own launcher. A sandboxed process cannot apply a sandbox
of its own. So an owner-side PDF read inside the mediator's tree starts
its child through that wrapper (`sudo -n -u <owner>
/usr/local/libexec/ea-pdf-read
<pages>`), which takes a page count and nothing else and runs the child
under the PDF reader's profile (`pdf_child.py --profile`).

**File transfer with the resident's own access.**
The mediator stages every file argument through an owner-private
directory, so the child only ever opens private copies. The bytes of a
resident-named source are read, and the bytes for a resident-named
destination are written, by an isolated child running as ea-bot
(`python3 -I ... --confined-io`), so no path reaches beyond what ea-bot
could read or write itself. Whether that child can run is decided once per
process from the sudoers policy (`sudo -n -l`), which ea-bot cannot
influence. When the child can run, any outcome other than a framed success
refuses that file (fail closed). Only a host whose sudoers does not allow
the child falls back to the in-process path (O_NOFOLLOW confinement as the
owner), and the audit log records `RESIDENT-IO-FALLBACK`. The chat outbox
follows the same rule: the bot reads a staged file as ea-bot into a
private copy and uploads the copy. A file a reply names (`reply_files.py`)
also follows this rule: the bot reads it as ea-bot, with the size check
made on the descriptor it reads, and with no owner fallback. A reply can
bring the owner only a file ea-bot could post itself with
`chat_upload.py`.

**Mail attachments.** **Protects** owner processes, and the mail
tokens, from a sender's file. **Against** a hostile attachment.
**Limit:** the separated level does not confine `pdftotext` to a set
of files, and the not-read level gives no text (below). **Verify:** the
doctor's `PDF reader` row, `python3 preprocessor/pdf_child.py --check`
and the status light. **Owner step:** where the doctor names one, a
kernel with Landlock and seccomp (Linux) or poppler's `pdftotext`.

No mediated verb parses a sender's file where the mail token is. A document parser (PDF, Word, a spreadsheet) runs as the
resident. `mail_actions.py read-attachment` and
`graph_actions.py scan-attachments` are not mediated. Each runs in the
caller's own process and fetches the file through the mediated
`get-message` or `get-attachments` and `download-attachment`. It stores the
file in a folder of its own under `~/.ea/state/attachment-reads/` and
removes the folder when the read ends (`attachment_reads.py`). The keep
gate meets those reads as it met the verbs before: the files of kept mail
are refused at the download, for every lane, except in a chat turn the
owner typed with `chat_reads` at `full`. That is decided from the message and its thread in the
mailbox, on Outlook and on Gmail, and an error while deciding refuses the
read. A download that is itself saved mail, or an archive the mediator did not
look through completely (`docs/remote-llm.md`), is refused before it is handed
over, for the same lanes (`mail_privacy.release_files`). An image decoder also runs as the resident. The resize
or conversion the local image model needs (`describe-attachment`) and the
shrink of a photo a Gmail draft attaches run in a child as ea-bot
(`mail_images.as_resident`, `sudo -n -u ea-bot env -i ... python3 -I`, from
`/`). The image goes on the child's stdin and never in a file. The owner
takes back only an image the child says it made, of a kind it may make, at
the length it names and with that kind's first bytes. The owner never
decodes the image: the local model's endpoint does. The child gets only
bytes the same run may download. A mediated call has passed the keep gate.
The owner's own call asks the gate first and, for kept files, converts
nothing. In sealed mail a picture's bytes pass through that child's memory
while the lane still gets text. The lane could download the same file
(`download-attachment` is not sealed, docs/remote-llm.md "Not built"). With
no child (no resident account, or a sudoers policy that refuses it) nothing
is decoded owner-side. An image of a type the model takes goes as it is,
and any other is not read.

The owner's own PDF reads run in a confined child (`pdf_child.py`) where the platform
provides a sandbox, and otherwise at a weaker level that is shown below. The remote
model's extraction reads the text of up to two PDFs per message for its record
(`mail_privacy.attachments_of`, which `mail_actions.py ask` and a sealed read's
inline extraction also run), and the preprocessor reads its attachment hints
(`preprocess.py`, `pdf_utils.scan_message_pdf_attachments`). Kept mail is among what
those read, so the parse cannot go to the resident. `pdf_utils.extract_text_from_pdf`
sends every read from an owner process to a child of that process, which receives the
bytes on stdin. Before it reads them, the child has an empty environment and `/` as
its working directory, limits its memory (1 GB), CPU time (60 s), open files, and
file size (none), and confines itself with whatever the platform provides for any
user, with no install step:

| | Linux (Landlock and seccomp) | macOS (sandbox-exec) |
|---|---|---|
| Reads | the system's programs and libraries, the Python install and its packages, `preprocessor/` | the same |
| Never reads | anything else: the owner's home outside those folders, the owner-private folder, the EA tree, the token files, `/tmp` | the same |
| Writes | nothing | nothing |
| Network | no socket at all (seccomp), so neither TCP nor the mail gate's Unix socket | none |
| Other processes | no ptrace; no signal outside its domain (Landlock 6 and later) | signals to itself only |
| Memory | the kernel's address-space limit | the owner's watch, below |

macOS does not enforce the memory limit. Both `setrlimit` calls, for
`RLIMIT_AS` and `RLIMIT_DATA`, fail there. So the owner enforces the
limit itself. Every 100 ms, the owner sums the memory of the child's
process group. It reads each process's resident size or physical
footprint, whichever is larger, using libproc. If the total exceeds 1 GB,
the owner ends the group and the read fails with the message "the PDF
reader went past its memory bound". The bound can be at most one interval
late. `--check` names this mechanism `rss-watch`. The CPU time limit
holds on both platforms.

The owner accepts only a clean frame from a child that reports it is
fully confined. The frame contains the status, the text's length, how
the child was confined, and then the text. The text must be UTF-8, must
match the stated length, and must stay under 4 MB. Anything else is a
failed read, never text. A child that cannot fully confine itself reads
nothing. No owner process imports the PDF library or starts a PDF tool
itself.

**The level, and a host with no sandbox.** Each owner process chooses
once, before any mail leaves it, the level at which it reads
(`pdf_child.choose`). A probe child, started the same way as the reader,
confines itself and reports how. The probe never sees a PDF, so no PDF
can select a weaker level for itself. Any error in the choice, such as a
probe that does not answer cleanly or a check that fails, results in the
last level, and nothing is read.

| Level | When | What reads the PDF |
|---|---|---|
| sandboxed | the probe holds Landlock and seccomp (Linux) or sandbox-exec (macOS) | the confined child above |
| separated | no sandbox (a kernel without Landlock or with Landlock off, a container whose seccomp profile refuses the Landlock calls, an architecture the filter does not know, a Mac without sandbox-exec), and poppler's `pdftotext` is installed | `pdftotext` in a separate child (`pdf_fallback.py`), below |
| not read | neither | nothing; the record's attachment and the briefing's hints say "the PDF was not read on this computer", never that it held no text |

```mermaid
flowchart TB
    start["An owner process starts, before any mail leaves it"] --> probe["A probe child confines itself<br/>and reports how; it never sees a PDF"]
    probe --> q1{"Landlock and seccomp (Linux)<br/>or sandbox-exec (macOS) hold?"}
    q1 -->|yes| sandboxed["Sandboxed: the confined child reads the PDF<br/>no file but the system's, no write, no socket,<br/>1 GB and 60 s"]
    q1 -->|no| q2{"poppler's pdftotext installed?"}
    q2 -->|yes| separated["Separated: pdftotext in a separate child<br/>empty environment, limits, no new socket on Linux,<br/>as ea-bot for a file the keep gate gives it"]
    q2 -->|no| notread["Not read: no text, and the record says<br/>the PDF was not read on this computer"]
    probe -->|"any error"| notread
    separated --> light["The status light: PDFs read with less protection"]
    notread --> light2["The status light: PDFs in mail are not read"]
```

*Figure 5. How an owner process chooses the level at which it reads a
sender's PDF. The choice is made once, by a probe that reads no PDF, so
no PDF can pick a weaker level for itself; any error in the choice
means the PDF is not read. The sandboxed level confines the reader to
the system's own files with no write and no network. The separated
level runs poppler's `pdftotext` in a separate process with limits but
without a fixed set of files (its limit is stated below). The doctor's
`PDF reader` row and `python3 preprocessor/pdf_child.py --check` name
the level on this computer.*

The separated child is a short program (`python3 -I -S -c`) that starts
`pdftotext` with the PDF on its stdin. Before `pdftotext` starts, the
child sets a fixed environment with no owner variable. The environment
contains a path, the locale, and a home and temporary folder. These
folders are a private folder, mode 0700, removed when the read ends. The
child has no descriptor but its three pipes. It sets limits on memory (1
GB), CPU time (60 s), file size (none), open files (64), processes (it can
start none), and core files. A time bound ends the child in the program
and again in the owner. On Linux, the child sets no_new_privs and refuses
every new socket with seccomp. Where seccomp is not available, the child
takes a network namespace of its own. This provides no network, but a Unix
socket at a path, such as the mail gate's, stays reachable. macOS provides
neither of these without root, and the child reports this. The child runs
as the assistant account, through the sudo rule the install already has
(`sudo -n -u ea-bot env -i ...`, checked first in list mode). It runs for
a file the keep gate would hand that account anyway. This applies when the
gate is off, or when the keep decision of the message and its thread keeps
no file. Every owner path that reads a PDF asks the gate's own question,
from the message and its thread in the mailbox
(`mail_privacy.message_files_reach_resident`; `pdf_as_assistant` for the
mail reader and for a question about mail), and only where a PDF would be
read that way. These owner reads never hand a file from kept mail to
the assistant account. A chat turn the owner typed with `chat_reads` at
`full` is the exception to the keep gate itself: the mediator gives it the
file, and the assistant account reads it. In an owner read of a kept
file, and where no such sudo rule exists, the child runs as the owner. The owner takes the child's stdout as mail
content. This is untrusted text, converted to UTF-8 with replacement, with
control characters removed, at most 4 MB, then the same caps as a body. A
read past the size or the time, or with a non-zero exit, is a failed read.
The program's own first line on stderr names what held (for example
`nnp+seccomp`).

What the separated level does not protect against: `pdftotext` there is
not confined to a set of files. As the owner, a parser exploit can read
every file the owner can read, the token cache and the owner-private
folder included. Where no seccomp or network namespace holds (any Mac
without sandbox-exec), the exploit can reach the network and the mail
gate's socket. As the assistant account, the exploit can read what that
account reads, never a mail token. The PDF's bytes are in that account's
process while the read lasts. This is why only files the gate would give
it go there. The limits bound how long and how large such an attack
runs, not what it reads.

The level shows: each owner process logs one line for a read below the
sandbox, and records the level used in the owner-private folder
(`pdf-reader.json`). The status light shows this as a warning ("PDFs read
with less protection", "PDFs in mail are not read").
`python3 preprocessor/pdf_child.py --check` and the doctor's "PDF reader"
row (`python3 scripts/ea-doctor.py`, every run but `--ci`, which checks
only the templates) print the level on this host and what holds there.

Mail mediation is installed by the mandatory hardening. `scripts/install/setup-ea-user.sh`
runs `deploy/enable-mail-mediation.sh`. That same enabler script is the ops tool. It
accepts `--status` and `--rollback`. The enabler locks the tokens first. No failure,
check, or rollback gives a token back to ea-bot. A broken forward path or a rollback
leaves the resident with no mail, never with a token. The setup scripts treat the auth
directory the same way on every run (`deploy/tree-custody.sh`). The auth directory and
everything in it go to the owner before any other step. They are never ea-bot's, not for a
moment. A re-run is therefore safe on a mediated install. Root adopts nothing in the auth
directory. An auth directory that neither the owner nor root owns stops the run. The
script prints recovery steps: move the directory aside, make a new one as the owner, put
tokens back only from the owner's own backup or sign in again, and make a new
scheduled-send key. An entry the owner does not own, or a file with more than one link,
moves into an owner-only `auth/.quarantine-*` directory with a note. Such a file is never
chowned. The owner checks accept any file the owner owns. A chown would turn a key ea-bot
knows into a trust anchor. The first move of a fresh install is no exception, since its
auth/ comes from the owner's home.

**The auth directory is pinned.** `~ea-bot/.ea` is the resident's own directory. The owner of a
directory may rename any entry in it. Without more, the resident could move `auth/` (or `.ea`
itself) aside and leave an empty one. The owner checks refuse that directory, so the result is no
mail, not a planted token. On Linux, `deploy/pin-auth-dir.sh` (root; `--status`, `--rollback`,
`--print`) removes even that. It bind-mounts `~ea-bot/.ea` and `~ea-bot/.ea/auth` each onto
themselves. The kernel refuses to rename or remove a mount point. `/home` is root's, so nothing from
`/home` down to the token files can be moved by the resident. Nothing moves and every path stays as
it was, so no code, plugin or unit changes. The script checks the result by trying both renames as
ea-bot. The daily audit warns when either mount is missing (`check_auth_pinned`). macOS has no such
mount here, and keeps the no-mail residual. On the test Mac, ea-bot renamed `auth/` and put it back.
The audit says so there as a WARN that apply-host.sh lists as not available on macOS. A deny-delete
ACL on `auth/` stops its own rename on a Mac, but not one of `~/.ea` above it. The resident owns
`~/.ea` and may change its ACL, so the install sets none. Design and rollout:
[mail-mediation-spec.md](mail-mediation-spec.md).

**Deck hosting uses the same boundary.** A deck plugin builds slide decks in the EA's own workspace
(`/home/ea-bot/presentations/`). The core serves them on the owner's tailnet. The owner's
presentations tree is a read-only bind mount at `/srv/ea/presentations`. It sits under a
`root:ea 0750` directory, so only the `ea` group can traverse it. `/home/<you>` itself stays closed.
The static file server runs as ea-bot on a loopback port in the EA's own range (3050-3069). The one
step that reaches beyond the host is the `tailscale serve` route. This route is a tailscaled write
that only the operator user (the owner) may make, so it is a mediated tool.
`preprocessor/deck_serve.py` forwards through `mail_mediation`. The mediator re-runs it as the owner
and re-validates: plain slug; EA port range; the target port's LISTEN socket must be owned by
ea-bot, read from `/proc/net/tcp`; a path already served by another user is never taken over; no
Funnel may be enabled on the node. Only then does it call `tailscale serve --set-path=/<slug>`.
There is no funnel verb on either side. `scripts/disallowed-tools.txt` denies `tailscale funnel` and
`serve reset` for every lane. The owner's `build-deck.sh` reaches tailscale only through the PATH
shim `scripts/deck-bin/tailscale`. The shim maps its two writes onto those verbs. It maps its reads
onto `deck_serve.py read`, a fixed set of tailscale reads that the owner side runs (the status reads
without the peer list). It refuses the rest. So ea-bot never uses tailscaled's local API itself. The
closing check (`curl https://<node>/<slug>/`) goes through `scripts/deck-bin/curl`. The resident's
network policy refuses it tailscale serve. The shim asks the mediated `deck_serve.py status` whether
the route is the resident's. It then fetches the deck's loopback port. A deck the EA stages is
reachable from the owner's tailscale devices and nowhere else. The PDF is how one leaves the
tailnet. `deploy/enable-deck-builder.sh` installs this (root: mounts, linger for ea-bot so servers
outlive a bot restart, mediator restart).

**Watched transcript folders cross the boundary one file at a time.**
The owner can name folders where meeting transcripts land
(docs/transcripts.md). The list lives in the owner-private directory. A
chat turn can only stage a change. The bot applies the change only when
the owner uses their own words to name the folder (`owner_staged.py`).
An owner process lists each folder without following a link. It refuses
`/`, the home folder, hidden and system folders, the resident's space,
and the private directory. It reads each file through directory
descriptors opened without following a link. It copies a file into
`~/.ea/uploads/transcripts/` with the resident's access only when the
file reads as a meeting transcript. The resident never reads the folder.
Nothing the resident writes chooses which owner file is read.

**How it is checked.** As `ea-bot`, every token file is unreadable,
`import graph_client` stops at the token read, `send-draft` is refused
at the shim and when written straight into the queue, a `--body-file`
path outside the roots and a link to `/etc/passwd` are refused, and the
SAFE reads and drafts work through the mediator. The daily boundary
audit sends the mediator decoy requests in several spellings, each
naming an owner-only file, and fails when one is not refused.

---

### Layer 6: The Graph gate (the owner holds no Microsoft token)

Mail mediation keeps the tokens from the resident. The Graph gate also
keeps the Microsoft sign-in away from the owner's own processes: the bot,
the mediator, a scheduled job, and a coding session at the owner's
terminal. The Graph gate is optional. Enable it, on Linux or on a Mac
with Apple silicon, with `sudo bash deploy/enable-graph-gate.sh` from
your git checkout.

**Protects** the Microsoft sign-in. **Against** a compromised
owner-side service or another process of your account. **Limit:** a
process of your account that is set against you can still ask for a
confirmed send, unless a passkey is installed; the Google tokens stay
yours. **Verify:** the audit's `graph gate:` lines and `bash
deploy/enable-graph-gate.sh --status`. **Owner step:** installing it,
then `--update` when the audit says its list differs
([security-owner-steps.md](security-owner-steps.md), step 4).

- **Who holds the sign-in.** A dedicated user, `ea-keys`, owns it. That user has a home directory
  (`/var/lib/ea-keys`) that no other user can open. The MSAL cache lives there. The gate is the only
  process that runs as that user (`ea-graph-gate.service`; on a Mac see "On a Mac" below). The gate is a process that controls
  which Graph requests leave the system.
- **What it runs.** The gate runs `preprocessor/graph_gate.py` from `/opt/ea-gate`. This directory
  holds a copy of the committed `preprocessor/` and `botcore/` that root owns. It runs on the system
  Python with root's packages only (`python3 -I`). A deploy does not touch it. A change to the gate
  or its list reaches it only by `enable-graph-gate.sh --update`, run with sudo. The boundary audit
  warns when the installed copy differs from the version that is live.
- **How a request gets out.** `graph_client` sends each request to the gate on a local socket
  (`graph_gate_client.py`). It has no token. Its `authenticate()` raises. The gate serves only the
  owner's uid, which it checks from the socket's peer credentials. So the resident still goes
  through the mediator. The gate reads the request against a fixed list (`graph_gate_policy.py`),
  adds the token, and sends it. It reads each answer once, up to 71 MB (`MAX_ANSWER`, what one
  message on the socket can carry), and at most twice that in all from the connection. A larger
  answer is an error (status 413, which no caller tries again), and the connection is closed. The
  sign-in's own requests, in the gate and on a computer without one, read an answer the same way, up
  to 1 MB (`IDENTITY_MAX_ANSWER` in `graph_client.py`, many times the largest token). A larger one
  gives the same error. It does not count as a missing sign-in, so nobody has to sign in again.
- **The list.** Reads are allowed. Drafts, reply and forward drafts, moves, marks, files on a draft,
  folders, task lists, free-busy lookups, and events with no guests are allowed. A delete of a
  message is allowed when the gate itself reads that the message is a draft. A change or a delete of
  an event is allowed when the gate itself reads that it has no guests. A send, an event with
  guests, and the other deletes need a confirmation. Everything else is refused: `sendMail` and the
  reply, forward, and meeting-answer calls that send with no draft, mailbox rules, forwarding,
  mailbox settings, `$batch`, and every write outside `/me` (the directory, groups, apps). The
  sign-in may carry permissions that Tacitus never uses. The gate refuses each request that would
  use one.
- **The confirmation.** `graph_client` names it (`confirming`) only after its own token check
  passed. The gate cannot see the owner's tap. A process of the owner that is set on it can write a
  confirmation. The gate checks that it names this message, and for a send the fingerprint of the
  reviewed content, and writes it down. With no passkey installed, what the gate adds is that such a
  send is no accident, is on the record, and is limited in number.
- **The owner's passkey.** With a passkey installed, the caller's word no longer sends. The owner's
  device must sign for each send (`graph_gate_passkey.py`).
  - *Making one.* Settings, "Passkey for Send" in the web app makes a passkey on the device
    (WebAuthn, ES256, user verification required) and posts its public half. The bot keeps this as a
    request in the owner-private directory. `sudo bash deploy/enable-graph-gate.sh --passkey` shows
    the request's code and address, asks the owner to compare the code with the one the app shows,
    and writes the public half to `/etc/ea-gate/passkeys.json` (root's file, read by the gate). No
    process of the owner's user can write that file. None has the private half, which never leaves
    the device. A file that is there and cannot be used does not count as
    no passkey: the gate refuses each send, and `--status` says what to do.
  - *A send.* A tap on Send, Schedule, or Send all in the web app is first answered 428 with a
    challenge. The gate made this challenge for exactly the drafts of that card and the content
    fingerprints the card showed. The device signs it (a face, a finger, the device's code). The app
    sends the tap again with the signature. The gate checks it: an installed key, this challenge,
    the address the key was made on, a person present and verified, a valid signature. On a yes the
    gate keeps a ticket for each draft and fingerprint. The send that follows spends it. A challenge
    lives five minutes and is used once. A ticket lives fifteen minutes and sends once. A draft
    changed after the tap has another fingerprint and no ticket.
  - *The day pass.* So that a day of sends does not ask for a signature each time, an accepted
    signature for a send makes a day pass. A day pass is a long random value that goes
    back once, through the bot's answer, to the device that signed. The device keeps it (the app's
    IndexedDB on that address, sealed with a non-extractable key). The gate keeps only its SHA-256,
    in memory. A later tap on Send carries the pass. The gate checks it against the hash and gives
    the tickets for that card's drafts with no new signature. The log line of such a send says
    `"proof":"pass"`. A pass lives 12 hours (`EA_GATE_PASS_HOURS` in `/etc/ea-gate/gate.env`, or
    `--pass-hours N`; 0 means a signature for every send). A pass ends when the gate restarts or a
    passkey is removed. A wrong or ended pass is refused. The app drops it, and the device signs.
    The pass is in no file on the computer and in no log. The bot keeps nothing of it after the
    request. So a process of the owner's user (a coding session, a script) has no pass. Its send is
    refused inside the window as outside it. Reading the pass out of the bot's memory or off the
    loopback connection needs root. What is left: such a process could change the bot's deployed
    code, restart the bot, and catch the pass at the owner's next tap. That is a deliberate change
    with a trace in the deploy record, not an accident or one injected command.
  - *A scheduled send.* The tap on Schedule always signs, pass or no pass, for the draft, its
    content, and its send time. The gate keeps that ticket in its own home, across restarts, valid
    from the send time for seven days.
  - *Send all.* One tap, one signature, one ticket for each draft the card listed with unchanged
    content.
  - *Slack.* A Slack button cannot ask a device to sign. On an install with a passkey, a send from
    Slack is refused by the gate with a line that says to use the web app. An install that sends
    from Slack installs no passkey and keeps the confirmation above.
  - *A lost device.* `sudo bash deploy/enable-graph-gate.sh --passkey-remove CODE` (or `all`) takes
    a key out. With none left, the gate is back to the confirmation above. Only root can do this.
  - *What it covers.* Sends from Outlook. An event with guests, a delete of mail, and a Gmail send
    keep the confirmation above.
  - *What it does not prove.* The device signs a challenge, and the page that shows the draft comes
    from the bot, a process of the owner's user. A process of that user set on it could show one
    draft and ask the device to sign for another. It cannot send with no tap at all: each send costs
    one check of the owner by the device.
- **A sign-in from the chat** (`preprocessor/graph_gate_signin.py`), off unless root turns it on.
  With it on, the owner signs the gate in again from a tap in the chat, as on an install without the
  gate ("Outlook sign-in from the chat", above), and the gate keeps the Microsoft sign-in. With it
  off (the default), the gate is signed in again at the
  computer, `sudo bash deploy/enable-graph-gate.sh --sign-in`, and the chat and the status light
  name that step.
  - *Turning it on.* `sudo bash deploy/enable-graph-gate.sh --chat-sign-in on` (after `--update` on
    a gate installed before it) writes `EA_GATE_CHAT_SIGNIN=on` to the root-owned
    `/etc/ea-gate/gate.env`, which no process of the owner's user can write. It says what it trades
    (below), and asks before it does. `--chat-sign-in off` turns it off. `--update` and a repair
    keep what is set and never turn it on. Only then does the gate's `info` name `"signin"`, and the
    owner's side asks for it only where it does.
  - *What turning it on trades.* The flow below keeps the token, the verifier, and the code's worth
    inside the gate. It does not keep a process of the owner's user that is set against the owner
    from making a sign-in link of its own: the same public client id, Microsoft's own login host, a
    loopback redirect, its own PKCE verifier, posted in the chat as the bot (it can read the bot's
    chat token). The owner cannot tell that link from the gate's. If the owner signs in there and
    pastes the address, that process reads the address (it can read the chat) and trades the code
    with its own verifier. This gives a Microsoft token outside the gate, which the gate was
    installed to prevent. Such a process could always send the owner a sign-in link. What the chat
    sign-in adds is that pasting an address into the chat becomes the routine way back. With it off,
    the gate is signed in only at the computer, as root, in a step that does not depend on the
    owner's account being sound. The warning for an address no link of the bot's made does not help
    here: that process can read the address before the bot answers. Turn it on where a phone is the
    only way back and the owner's account is trusted. Leave it off where the gate is there to hold
    the line against that account. A tap that the device signs would narrow this risk but not close
    it, and it is not built.
  - *A confidential client.* With a client secret, a code is traded only with that secret. The
    installer copies the secret into the gate's `gate.env` and leaves the owner's copy in
    `~/.ea-private/secrets.env`. So the owner's account can read it and trade a code for a link of
    the install's own app: no change to the picture above. With the owner's copy removed (a step of
    its own, not made by the installer), a code from a look-alike link for the install's app is
    worth nothing outside the gate. A link for another public client with a loopback redirect still
    works for that process, and Microsoft's page then names that other app.
  - *Who may ask.* The socket serves root and the owner's uid alone (the kernel's peer credentials,
    `EA_GATE_ALLOW_UIDS`). Any other uid, the assistant's among them, gets a refusal before its
    request is read.
  - *The tap's token is the gate's.* At the owner's tap on the :lock: card,
    `request-confirm --action outlook_sign_in` asks the gate for the token (`signin_confirm`). The
    gate makes it, keeps only its SHA-256 in memory, bound to the card's nonce and the action, one
    per card, for five minutes, and hands the value back once. The owner's store keeps it as well,
    so `begin` checks it on both sides. `signin_begin` spends it at the gate, used once right or
    wrong. A token the gate did not issue (the owner store's own, a forged one, one for another card
    or action, one used or too old) starts nothing. As for a send, the gate cannot see the tap. A
    process of the owner's user set on it can run `request-confirm` itself and get a link of the
    gate's, which signs in nothing but the gate's own account into the gate's own cache.
  - *Denial, and only denial.* Such a process can also take the taps' tokens (six in ten minutes) or
    the links (four at once, each card one, a newer one for a card ending its older one) and so keep
    the owner from a sign-in from the chat for a while. It gets no token by it. The step at the
    computer is not affected.
  - *What the gate holds, whoever asks.* The link is for the account the gate's cache holds (none:
    refused, the first sign-in stays at the computer), on Microsoft's own login host (the link the
    gate made is checked for it), with PKCE on a loopback redirect. The flow, its verifier, and
    nonce stay in the gate's memory for 15 minutes, and a restart ends them. The pasted address's
    query goes to the gate (`signin_finish`), which claims the link first (of two pastes one wins),
    trades the code itself, and keeps the result only when the token answer's own account is the one
    the link was made for (an address that carries the owner's `client_info` does not count). The
    gate's own links give the owner's processes the link, the account's name, and reason codes. They
    never give a token, a verifier, or a code that can be traded, since such a code works only with
    the verifier the gate kept. Microsoft's words reach the chat cut to plain characters.
  - *Time.* Each request to Microsoft gives up after 15 seconds without an answer, and after 35
    for the whole answer (a host with several addresses, none of which answers, can take up to 15
    more). A finish keeps nothing that took longer than 40 seconds, and the owner's side waits 60,
    so when the chat says that nothing changed, nothing will. The gate's `info` answers from a snapshot of its sign-in, made again on a
    thread of its own outside the token lock, so a provider that does not answer slows neither
    `info` nor a request whose token is good.
  - *The save.* Under the token lock, the gate's cache in memory takes the merged entries first,
    from the object in hand, then the file is merged under the cache lock (a refresh saved meanwhile
    stays). When the file cannot be written, memory goes back as it was: the sign-in is kept in both
    or in neither.
  - *The record.* The gate's log has a line for each tap's token, link, and sign-in or refusal, with
    the caller's uid and pid and a hash of the account's id. It never has a link, a code, or a
    token. A link or a sign-in the log cannot record is not given or kept.
  - *What it runs.* The gate's sign-in uses graph_client and the modules it imports. The boundary
    audit compares each module the gate runs with the repo's HEAD (the list is derived from the
    gate's imports by `tests/test_graph_gate.py`) and names `--update` while one differs. The list
    of Graph requests does not change.
- **The record.** `/var/log/ea-gate/gate.log` has one line for every write before it leaves: the
  caller's uid and pid, the request, the verdict, and for a send the people and the subject (the
  gate reads the draft itself). The owner can read the file and cannot change it. A write the log
  cannot record is not made.
- **The limit.** 60 sends an hour and 200 a day, whoever asks (`EA_GATE_SEND_PER_HOUR`,
  `EA_GATE_SEND_PER_DAY` in the root-owned `/etc/ea-gate/gate.env`).
- **Observe, then enforce.** An install starts in observe mode: the gate sends what the list would
  refuse and marks the line `"observed"`. Read those lines for a day or two, then `--enforce`. A
  request to an address that is not Microsoft's mail API is refused in both modes. The token never
  goes there.
- **On a Mac.** The same script takes the same steps in the same order, and the gate's code, list,
  record, limits and options are the same (`deploy/macos/graph-gate.sh`). What macOS does its own way:
  - *The account.* `ea-keys` is a hidden user with an id of its own below 500, no password and no
    shell.
  - *The Python.* The gate runs on Apple's Python from the Command Line Tools, since root alone can
    change it. The packages it needs are a list with fixed versions and hashes
    (`deploy/macos/graph-gate-packages.txt`), inside the gate's own tree. One of them has no current
    version for an Intel Mac, so the script says so there and changes nothing. The list is for one
    Python version (3.9). If Apple's tools bring another one, the gate stops and Outlook mail is off.
    `--rollback` then gives the sign-in back to you at once. After an update whose list is for the
    new version, install the gate again. Until then the script says so and changes nothing.
  - *The service.* A LaunchDaemon (`org.ea-system.ea-graph-gate`) starts a small program of root's.
    It makes the socket's folder, reads the gate's settings, becomes `ea-keys` and starts the gate
    in a sandbox. The sandbox lets the gate write only in its own folders, and it cannot read the
    people's homes. Its last words are in `/var/log/ea-graph-gate.log`, which only root reads.
  - *The network.* macOS has no form of the unit's address-family limit, and the sandbox leaves the
    network open.
  - *Who asks.* The gate reads the caller's uid and pid from the socket, as on Linux. A caller it
    cannot read is not served.
  - *The sign-in.* `--sign-in` prints a link. Open it in a browser on that Mac.

This section does not cover the following. The Google tokens stay the
owner's. A sign-in that an owner plugin supplies (no MSAL cache) is not
moved. The installer stops and says so. The refresh token the owner held
before the move stays valid at Microsoft until the owner signs out
everywhere and signs in again as the gate (`--sign-in`; or
`connect Outlook` in the chat, where root turned that on).

## The MCP server (optional, off by default)

`scripts/tacitus-mcp.py` (docs/mcp.md) lets the owner's other tools on
this machine read the ledger, the projects and free times, lodge a ledger
row, and stage a reply draft or an event. It is a new entry point, so it
follows the same rules every lane follows and adds no new holder of
anything.

- **Who runs it.** The owner's tool starts it over stdio, so it runs as the
  owner. It listens on no socket or port. It does three things itself: it
  reads its on switch from `<private_dir>/mcp.json` through the owner checks
  (`owner_trust.read_owner_file`), it appends to its call log in the owner
  log directory, and it speaks MCP. It imports no mail or calendar client,
  reads no token file, opens no resident store and never opens the store the
  bot mints confirmation tokens into.
- **Who does the work.** Each call runs as one resident child
  (`sudo -n -u ea-bot`, as the scheduling agent's tools run):
  `preprocessor/mcp_tools.py` from the resident's tree. Mail and calendar
  verbs go through the resident's shim and the mediator, which stays the
  only holder of a mail token. The child refuses to run in an owner process.
- **Nothing gated is reachable.** `mcp_tools.CALLS` lists each tool's
  (script, verb) pairs, all SAFE in the mediation table or the resident's
  own ledger and project store. `run_tool` refuses any other pair, every
  GATED verb and the options that carry a token or the owner's words
  (`--confirm-token`, `--owner-allows`, `--force`). A reply is a draft and
  gets the Send card. An event is a staged `pending-event.<token>.json` and
  gets the Create card. An event with no guest is refused, since the bot
  creates one of those with no card. `tests/test_mcp_server.py` walks the
  verb table.
- **What a caller reads.** The child's run id is a scheduled lane's
  (`cron-mcp-<client>-...`). Kept rows and mail are read at their keep
  level, as for a lane on its own (`item_context.reader_levels`). The
  mediator refuses such a run's read of a thread kept on the machine. The
  owner side drops every field that holds a raw body (`RAW_KEYS`), cuts each
  result to a bounded size, and wraps it as untrusted content from the
  owner's mailbox, with no angle bracket left inside that could close the
  wrapper.
- **Off until the owner turns it on.** If there is no `mcp.json`, if it says
  anything other than `"enabled": true`, or if it fails the owner checks,
  the server refuses to start. Each call checks again. Only an owner process
  writes it (`tacitus-mcp.py enable`). Each call appends one line to
  `mcp.jsonl` (time, client, tool, item id, outcome), never an argument or a
  result. A result whose line cannot be written is withheld.

Not claimed: the calling tool runs as the owner with whatever it may do
by itself, and this server does not limit that. The wrapper labels the
results as data; it cannot stop a calling model from following text in
them. A row an MCP client lodges is resident data, as any lane's row is.

## Resident pane: why it runs in bypass mode

The resident orchestrator (tmux `ea-resident`, an interactive Claude
Code session running as ea-bot) runs with
`--dangerously-skip-permissions`. This is a deliberate decision, not a
relaxation of the security model:

**Why**: an interactive permission prompt has nobody at the keyboard. A
call that is not on the allow list raises a prompt, and the prompt
holds the whole dispatch lane until the bridge times out. In a session
that code drives, a prompt is a denial of service against the EA
itself.

**Why it is safe, the layers that still apply**:

| Layer | Status under bypass |
|---|---|
| ea-bot Unix user isolation (OS) | UNCHANGED: this is the sandbox. Source read-only, owner home unreachable, secrets unreadable. The user separation exists precisely so tool-level permission prompts are not the boundary. |
| `--disallowed-tools` deny list | STILL ENFORCED: deny rules apply in bypass mode. send-draft / create-event / update-event / delete-event / schedule-send / request-confirm remain blocked at the CLI layer. |
| Confirm-token gate (code) | UNCHANGED: gated graph_actions verbs refuse to run without a one-time token only the bot's Python can mint after the owner presses the card's button. |
| Mail mediation / token custody | UNCHANGED: ea-bot cannot read the mail tokens (owner-only); SAFE ops run via the owner-side mediator, send/mutate refused there too. Bypassing the per-tool prompt grants no token access. |
| Owner confirmation on the bot's own chat connection | UNCHANGED |

The bypass removes the per-tool ASK. The ea-bot user could already
run any binary it can execute through an allowlisted Bash glob
escape. The prompt layer was friction, not a boundary. (Owner's
framing: "it should always be able to do anything as the ea-bot user
that such a user has access to, that was the purpose of unix user
separation.")

One-time setup: bypass mode requires a per-user acceptance dialog.
`scripts/ea-resident-pane.sh ensure` pre-seeds this dialog for
ea-bot. If the dialog appears in the pane, select "Yes, I accept".

---

## Threat Model: What Prompt Injection Cannot Do

A malicious email can convince the LLM to act. Even in that case:

- **Cannot send email**: the `ea-bot` user holds no mail token (they are
  the owner's, `0600` or `0660` in a group of the owner alone), so there is no send-capable credential; the send verb
  is *also* token-gated, the token minted only at the owner's press of the card's button
- **Cannot read the OAuth tokens**: `~/.ea/auth/*` is the owner's (`0600`,
  or `0660` in a group that holds only the owner);
  ea-bot reads and drafts only through the mediator, which refuses send and
  every other externally-visible verb
- **Cannot click the Send button on Slack**: button payloads reach the
  bot only on the Socket Mode websocket it opened with
  `SLACK_APP_TOKEN`, which ea-bot cannot read, and the bot accepts only
  the owner's user id
- **Cannot press a button in the web chat**: the bot takes a click only
  with the owner's credential (the Tailscale login on a connection proven
  to be tailscale serve's, for a request from another device of the
  tailnet; or the pairing token, which lives in the owner-private
  directory). The network policy below is not what holds this line:
  tailscaled makes connections that local programs ask it for, and the
  policy never sees them. The chat's Unix socket, which only the Tailscale
  daemon can open, and the deny of tailscaled's local API to ea-bot are
  (Web chat)
- **Cannot delete email or events**: delete operations are
  button-required and token-gated
- **Cannot modify source code**: OS permission denied (`ea-bot` user
  has read-only access)
- **Cannot import libraries directly**: `python3 -c *graph_client*` and
  the equivalents for `graph_actions`, `gmail_client`,
  `google_calendar_client` and `drive_client` are on the deny list, so the import route
  around the CLI verb gates is closed structurally
- **Cannot schedule a deferred send**: `schedule-send` and
  `scheduled_sends.py add` are both denied, and the queue entry the cron
  acts on must carry an HMAC signed with a key `ea-bot` cannot read. A
  queue entry it writes by hand, or edits to fire earlier, or copies
  onto a different draft, fails verification and is dropped. Verification
  is fail-closed: no readable key means nothing sends.
- **Cannot change what an approved send says**: a click or a queued send
  is bound to the content fingerprint of the draft the owner reviewed.
  An `update-draft`, `attach-file`, `remove-attachment` or `create-reply`
  after the card makes the click post a new card and makes the cron drop
  the send; `tests/test_send_content_binding.py` runs every SAFE verb
  that can change a draft against both
- **Cannot reach internal network services through `fetch_url.py`**:
  one reading of the URL's host, scheme and public-address policy,
  per-hop redirect re-validation, pinned DNS, and a browser whose every
  request the same policy makes (Layer 2)
- **Cannot connect to this host's services or to local networks**, once
  `deploy/enable-resident-netpolicy.sh` is installed (the limits close
  this item: the internet stays open, Unix sockets are outside it, and
  on a Mac ICMP and multicast pass): an nftables table
  matches ea-bot's sockets (`meta skuid`) and refuses every address of
  this host, loopback, the private, link-local, CGNAT and tailnet ranges,
  multicast, the on-link prefixes and their NAT64 and 6to4 forms, on IPv4
  and IPv6. The allowlist is the resolver in `/etc/resolv.conf`, the EA's
  own deck servers (127.0.0.1:3050-3069) and the tool gateway's loopback
  port. tcp 443 on the tailnet addresses stays shut: it fronts every
  `tailscale serve` route, the owner's own too, so build-deck.sh's closing
  check runs through `scripts/deck-bin/curl`, which asks the mediated
  `deck_serve.py status` for the route and fetches the deck's loopback
  port. A listener of ea-bot answers loopback clients only. Unix sockets (the
  mediator queue, tailscaled's LocalAPI, D-Bus) are outside it, and so is
  any connection another process makes: tailscaled makes connections that
  a local program asks it for, from its own socket, so "tcp 443 stays
  shut" does not hold for a connection tailscaled makes for ea-bot. The
  same root step therefore denies ea-bot tailscaled's local API (an ACL
  entry on the socket's directory before each daemon start, a path unit
  as a backstop, one daemon restart; Web chat). What
  keeps the web chat's owner sign-in from ea-bot is the chat's own checks
  (Web chat), not this policy. The
  internet stays open, so this is not an egress control either. The daily
  boundary audit probes it as ea-bot (`preprocessor/resident_netpolicy.py`).
  On macOS the same command loads the same facts and allowlist as pf rules
  matched on ea-bot's uid, in the anchor `com.apple/250.ea-resident`, which
  the stock `/etc/pf.conf` evaluates, so no system file is edited
  (`deploy/macos/resident-netpolicy.sh`; root renders them with the system's
  `/usr/bin/python3`, never an interpreter the owner can replace). A root
  LaunchDaemon runs a root-owned loader at boot, every minute and when the
  resolver's file changes. Each run it holds a pf enable reference of its
  own (another program's `pfctl -d` is undone at once), refills the tables
  of this Mac's addresses and of its interfaces' networks from the live
  interfaces (a network joined after the root step, a public LAN or a
  global IPv6 prefix included), and checks that the policy is in effect,
  not only loaded: pf on, the main ruleset still evaluating `anchor
  "com.apple/*"`, lo0 not skipped, no earlier anchor passing outgoing
  packets quick, and at most every five minutes a connect as ea-bot to a
  listener of its own on loopback that must fail. It writes what it found
  to `/var/run/ea-resident-netpolicy.state`, which the doctor, the status
  light and the audit read, so a policy not in effect shows within a
  minute; and it logs at most one line a minute counting pf's refusals of
  ea-bot. When the rules file is missing, not root's alone or refused by
  pf, it loads a fallback that refuses every local range with no allowlist.
  It exits 1 in either case. A refusal is a reset (TCP) or an ICMP answer
  (UDP), so a client fails at once, except on lo0, where pf's answer does
  not reach the socket and a connect to this Mac runs to its timeout.
  Link-local through lo0 (this Mac's own link-local addresses) is refused
  to every user, the owner's processes too, since pf finds no socket owner
  there. What Linux covers and this does not: pf matches the user of TCP
  and UDP only, so ICMP passes; and it finds no owner for a packet to a
  neighbour's IPv6 link-local address or to a multicast group, so ea-bot
  can reach a device on the local network at its link-local address and
  send multicast (#909). The audit's line names these
- **Cannot switch off a gate by editing config**: the send, calendar and
  deferred-send gates are token-checked in code, the deny list lives in
  the repo, and the mediation off-switch counts only when the owner or root
  owns it. The chat settings the bot trusts (server, bot account, owner
  id) come from the owner-private `chat.json`, not from ea-config.json.
  Note that `~/.ea/config/` itself is ea-bot-owned (preferences,
  autonomy tiers, profile, VIP list): an injection can change those
  preferences, and so the EA's later behaviour, but not a gate. The
  daily persistence digest (`scripts/persistence-digest.py`) reports every
  change to those files, and to the other ea-bot stores that steer later
  sessions (Claude's and Codex's own settings, rules, hooks, skills and
  instruction files included), as a notice the owner must mark seen (on the
  status light in the web chat; in the health channel on Slack)
- **Cannot turn its own reply into an instruction**: the bot never
  dispatches a message it posted, live or in the restart catch-up, so a
  reply an email steered cannot come back as the owner's request
- **Cannot reach beyond the review repo through GitHub**: the EA's GitHub account's
  fine-grained token covers one private repo (Contents and Pull requests).
  It cannot create, delete or reconfigure a repo, add a collaborator,
  reach any other private repo, or run Actions (off for the org). It can
  write that repo's branches, including `main` (no branch protection on
  the Free plan)

- **Cannot publish a site or push to Overleaf through its tools**: the
  lanes are denied both actions. They refuse without a one-time token.
  The bot mints this token when the owner clicks. The token is bound to
  the exact commit the card showed. See "Public publishing" under Layer
  3. The credentials themselves sit in ea-bot space, which is the
     stated limit there.

**Not claimed:** general data exfiltration. `WebFetch` and `WebSearch`
(chat and room lanes; the cron lanes deny both), `fetch_url.py` and the
modules above all reach the public internet by design. `WebFetch` fetches
from this host, as ea-bot, with none of `fetch_url.py`'s address policy.
`WebSearch`'s query travels in the model request. `fetch_url.py`'s policy
is an SSRF control, not an egress control. It stops the fetcher from
reaching *inward*. It does not stop a convinced model from putting text in
a URL it is allowed to fetch.

The detection surface is three logs, reviewed daily by
`scripts/outbound-review.py`: `~/.ea/logs/fetch-url.log` for the scripted
fetcher and the other modules run by ea-bot. The owner-private
`web-tools.jsonl` (`preprocessor/web_tool_log.py`), where the bot records
every `WebFetch` URL and `WebSearch` query from the stream-json of the
chat and room runs it parses itself, and `log_claude_cost.py` any from a
cron pipe. The owner-private `outbound-owner.jsonl`, with the owner
processes' requests and, for each brief the `email_writer.py write` verb
sends to the remote endpoint, its size, a hash, its first 200 characters
and the size of the whole request.

The review flags an email address on any host, user info or a host part
that is not one plain host on any host, and a long or encoded path
segment, query name, query value or DNS label (high entropy, a hex run of 48 or more,
hex runs of 96 in all across a path, or a one-case base32-like run), many
subdomains under one domain, a volume spike or a count well above a host's
recent days, a new host with many requests, a poll submitted under a name
that is not the owner-private `profile.json` name, and web tools in a cron
lane. It lists the hosts first seen that day and counts the writer's
briefs. With no `profile.json` it lists the poll names, marked unchecked.

A request of the assistant's browser counts under the host in its URL. The
page is one request to its host. The parts that it loads (scripts, styles,
data) come from many hosts, so they have limits of their own, for one host and
for new hosts under one domain. The limit for one host grows with the pages
opened in the same minutes, and is lower for a new host. A request that got no
answer counts like one that did. New hosts that only parts of pages reached have
a line of their own in the post, which is no flag. The first request that goes
to such a host by itself makes it a new host.

The post shows text from a log as plain text, in a code span, with a length
limit. A line break, another control character, a direction mark and the
characters that have a meaning in a post are shown by their number, such as
`[U+000A]`. A long list of one kind is cut, and the post says how many more
there are. The refused requests to one site share one line. What the post
leaves out is whole in the review's own log,
`~/.ea-private/logs/outbound-review.log`, and the post says so.

Each log has its own cursor, a byte offset with the file's inode and a
hash of the bytes before it, in the owner-private directory, so no time in
a record moves any cursor. With no cursor file there (a first run, or a
removed file), or one that is refused or is not JSON, each log is read
from its start (its last 8 MB at most, the bytes left out named) and the
post carries a LOG CHECK line that says why. A bad file is renamed aside,
not overwritten. The copy an older version kept in ea-bot space never
seeds the cursor. A legacy time-only cursor with a time in the future is
ignored and named.

ea-bot can write `fetch-url.log`, so a record there with a future time, a
time that is not ISO or a time out of order, a line that is not JSON, and
a log that shrank, changed under the cursor (any reviewed byte, a
same-size rewrite included) or was replaced are each named in the post.
ea-bot can still leave a request out of `fetch-url.log` by not calling the
logger (raw sockets from a lane with a shell are not in any log), and can
rewrite or drop its own records after the cursor before the next review
reads them. The review vouches only for bytes it has read, so such a
record is the same as one never written.

Identity and link-wrapper hosts that only their provider runs (the
Microsoft and Google sign-in hosts, Safe Links, URL Defense) skip the
length and encoding checks, not the email check or the check of the host
part. A tenant's host (a
SharePoint site, a Zoom or Box vanity name) is anyone's who buys a tenant,
so it is exempt only when the owner lists that exact host in the
owner-private `outbound-hosts.json` (`token_hosts`, `id_path_hosts`,
`id_query_hosts`). `token_hosts` skips every length and encoding check on
that host, and `id_path_hosts` skips the entropy check on its paths.
`id_query_hosts` is the narrow one, for a document host whose links carry a
file's path and its sharing token. In one URL there, two query values may
have the form of a file path of up to 400 characters, each name in it
judged as a segment of the URL's own path, and one may be a sharing token
(`w` and 32 hex digits). A path with a query of its own, with an at sign or
with a second layer of percent-encoding is flagged, and so is a longer
value. The email check, the path checks and the check of the query names
stay. A URL that names the host with a port gets no exemption, and neither
does a `WebFetch` URL. The checks catch common encodings, not every one, so list only a host
whose operator may see that data. A name with a wildcard is not used.
The post gives one CHECK line to the flagged redirects of one link on such a
host. The fetcher and the list digest write one random id on every hop of one
call, and only hops with the same id share a line. They must also be inside a
minute, be flagged for the same kind of reason about a query value, and add
to the first URL no more than the few short values that a redirect adds, with
every byte and every separator counted. The
line gives the number of different URLs and the first of them.
The review's own log, `~/.ea-private/logs/outbound-review.log`, has each one
whole. No check changes, and the number at the end of a long list counts
flagged URLs, not lines. Another host, an email address, another reason, a
record with no id, a request of the assistant's browser and a `WebFetch` keep
a line each.
`own_addresses` there names the mailboxes a Safe Links `data=` value may
carry. The session transcripts under ea-bot's home hold the same calls,
but ea-bot can rewrite them, so the review reads only the owner-side copy.
The resident pane's own calls appear only in its transcripts and are not
in the review. Detection, not prevention.

### Owner services off the ea-bot tree

The EA runs its model as `ea-bot`, but the bot and the mail mediator run
as the owner. Nothing they load or write may be steered from ea-bot's
tree, which a prompt-injected resident controls:
- **Env files:** the services load `EA_MODEL` from the owner-owned
  `~/.ea-private/bot.env` and the secrets from `~/.ea-private/secrets.env`
  (`deploy/harden-permissions.sh`; see "Owner trust rules"), never a file
  in ea-bot's tree.
- **Code:** the services run code from `/opt/ea-system` (parent
  root-owned), and the mediator its interpreter from the owner's private
  home, never from ea-bot's `~/ea-system`, whose parent ea-bot owns. The
  updater or the deploy hook keeps `/opt/ea-system` current; the
  hardening makes it.
- **State writes:** owner processes write state through `atomic_io`: a
  random `mkstemp` name, then `os.replace`, so a link that ea-bot puts at
  the name is replaced, never followed.

`deploy/harden-permissions.sh` (owner-agnostic, idempotent, reversible) sets
the first two. It is a required install step (SETUP.md "Hardening"), and
`ea-doctor` warns until it is run ("hardening: services off the ea-bot tree").
`atomic_io` is always on.

**Owner logs:** a log that an owner process appends to in the shared logs
directory could be steered by a link that ea-bot puts at its name, and that
directory cannot be hardened in place, since its ownership is mixed. So every
log written only by an owner process lives in `log_paths.owner_log_dir()` (`~/.ea-private/logs`, mode 700, ea-bot cannot
traverse). These include the cron redirect sinks (`crontab.master`), the owner-only
direct writers (sentinel's ledger-sync and sentinel logs, owner plugins' cron jobs,
the mail mediator's audit), the per-run agent and plugin logs (`run-agent.sh`,
`run-plugin.sh`) and the cost log (`log_claude_cost.py`). Sentinel scans the owner
dir for the agent logs. A log an ea-bot process writes stays in the shared
`~/.ea/logs` (`missed-closures.log`, `fetch-url.log`), where ea-bot can reach it and
where the owner does not create-append across users. Activated by
`crontab ~/crontab.master`.

### Owner trust rules

Owner processes (the bot, the mediator, the crons, the deploy hook) hold
the tokens. They must not take anything from ea-bot space on trust. The
rules, and where each is enforced:

- **Env files are data.** No owner script sources, evals or executes a
  file from ea-bot space. `scripts/owner-io.sh env` (shell) and
  `preprocessor/owner_trust.py` (Python) parse `KEY=VALUE` lines against
  allowlists. `~/.ea/.env` supplies only non-secret settings, never a
  path, interpreter or loader variable. Secrets come from the environment,
  then `~/.ea-private/secrets.env`, then the legacy `~/.ea/.env.secrets`
  only if it is a regular file, not a symlink, owned by this user and
  writable by no one else.
- **A plugin's secrets never pass through an owner process.**
  `run-plugin.sh` starts a plugin's collector and its Claude run behind
  `preprocessor/plugin_env.py`, run as the resident on the system's
  python3 with `-I -S` (not on the resident's own venv, whose files it can
  change): the helper reads the plugin's `.env.secrets` as data, sets the
  names the plugin may set in its own environment and runs the command.
  Which names: the resident can write the file and the plugin's
  `plugin.json`, so the owner's lock decides, by the secret names of the
  manifest the owner accepted (docs/plugins.md, "secrets"); and no name
  on the helper's deny list (the loader's, a shell's, the proxies' and
  certificates', an interpreter's, the Claude CLI's, every `EA_*`) is set
  whatever the manifest says. The sudo command lines carry the file's path
  and the declared names, never a value: an argument list shows to every
  local account for the run's length, and a Mac has no `hidepid`.
  `tests/test_no_token_on_argv.py` runs both commands and reads the
  process list while they run, with a stub sudo that stays the command's
  parent as sudo does.
- **Units load owner-private env files only.** After
  `deploy/harden-permissions.sh`, both services' `EnvironmentFile`s are
  in `~/.ea-private`; the script refuses to finish if a unit still loads a
  file in ea-bot space.
- **Packages go one way: from the owner's release to ea-bot, read
  only.** A release's Python packages come from its signed pinned list
  into the release's own folders, which the owner holds
  (docs/updates.md, "New packages"). An owner or root process takes only
  `.packages` of its own release. The second folder, for ea-bot's own
  environment, is taken only by a process whose copy of the code another
  account holds, and only when the folder, its record and every folder
  above them are that owner's or root's alone and the record names that
  process's interpreter and the commit its copy is at
  (`preprocessor/release_packages.py`). To fill it the owner reads
  ea-bot's environment as a listing (folder names and `RECORD` lines,
  no link followed) and never runs its interpreter or pip
  (`preprocessor/resident_packages.py`); a false listing changes which
  verified files go into ea-bot's folder and never holds an update.
- **Trust anchors are checked where they are used.** The scheduled-send
  HMAC key, the token files and the auth directory must be owned by this
  user, not symlinks, and not writable by any other user, and a file must
  have one link; the checks run on open descriptors, and the HMAC key
  fails closed. The checks see who owns a file now, not who wrote it: a
  file the resident wrote and root then chowned to the owner passes them.
  So no root step adopts an entry in auth/ (`deploy/tree-custody.sh`
  quarantines it), and no fix line in the doctor or the audit says to
  chown a trust anchor; they say to make a new key and sign in again. A
  ctime fingerprint does not close this gap: the owner's token writers
  replace the token files many times a day and a mode change moves the
  ctime too, so every writer would have to keep the fingerprint. The link
  count matters most on macOS, which has no `fs.protected_hardlinks`:
  there the resident can give any file it can reach a second name. A harvested token
  file is `0600` when mail mediation is on (`owner_trust.token_file_mode`,
  `owner_trust.py token-modes`). Graph sign-in accepts an authority
  only on Microsoft's login host and a redirect only on the loopback
  interface.
- **The EA-Managed calendar comes from the owner.** The mediator, its
  children, the calendar reconciler and every other process not known to
  be the resident take the EA-Managed calendar id (and the account that
  holds it) from `~/.ea-private/calendars.json` only, and write no
  calendar without it. A write with no button signs in as the account
  that file names, whatever account the request names; a file that names
  the calendar and no account gets no such write, and the doctor says so.
  scheduling-preferences.json keeps a copy for the lanes' wording.
- **Whose mail is the owner's comes from the owner.** user-profile.json
  names the owner's addresses and the institution's mail domains, and the
  resident can write it. An owner process counts an address as his, or a
  domain as internal or related, only when `~/.ea-private/identity.json`
  names it too (`preprocessor/owner_identity.py`): the resident's file
  can take a value away, never add one. Each scheduled run makes that
  copy once from the profile (`adopt`); setup accepts the answers it
  writes; `owner_identity.py accept` takes a later one, and the doctor
  says when a value waits. A copy that fails the checks counts nothing.
- **The owner's pause is the owner's.** `ea_enabled` in ea-config.json
  pauses every model run, and the resident can lift a pause set there.
  `policy_switches.py pause` writes a pause into
  `~/.ea-private/policy.json`, which the bot and the scheduled runs read
  whatever the resident's file says; `policy_switches.py resume` lifts
  both. The line a chat message gets while paused names the pause that
  holds: under the owner's own it names `resume` and not ea-config.json.
  While a pause holds, a chat message starts no assistant turn even when
  that line cannot be posted. In chat, a policy.json or an ea-config.json
  that is there and cannot be used (damaged, or with an owner or a mode
  that fails the checks) counts as a pause: the message gets a line that
  names the file, and no assistant turn. A scheduled run reads the pause
  the same way (`ea_config.py pause` in run-agent.sh and run-plugin.sh,
  `ea_config.scheduled_pause` in the scripts that ask a model): it starts
  only on the answer that nothing is paused. Where a job has work that
  needs no model, only its model part waits: the mail tagger, the closure
  check and the style run, which still removes old draft texts. The bot's
  own background readers (the conversation states and the briefings made
  ahead of a tap) wait too. `tests/test_pause_scheduled_jobs.py` names
  every scheduled job. A plugin's own scheduled code (`ea-plugin.py
  run-owner`) is no assistant turn, and goes on.
  When the pause cannot be read, or the check gives no answer, the run
  logs one `REFUSED` line and exits 1. The doctor's `chat pause` rows
  (`pause` in a mode with no chat) name the file, the reason and the
  repair, and the status light is red while it lasts (it reads the pause
  itself, on each tick). The sentinel's
  `pause_readable` check alerts too. `resume` renames an
  ea-config.json that cannot be used to `ea-config.json.damaged-<time>`,
  as the resident and with no link followed, and starts a new one. It
  exits 1 while chat and the scheduled runs stay blocked. A file that is not there is no pause.
- **A close on the owner's word is checked against his words.** A quote
  under three words in a row counts only in his newest message
  (`closure.claim_heard`). A repeat folds at once only into the row
  that was on the list first.
- **Mail reaches a row only by the keys the row came with.** A row is
  joined to the owner's mail by its thread on either provider and by
  its source message. When a write that was not the owner's set one of
  those keys (`ledger._thread_set_by_lane`; a model's match counts as
  not his, in any process), evidence that arrives through the row's
  mail proposes on it and never closes it (`closure.thread_is_lanes`):
  his reply or archive, a service's acknowledgement, his answer to an
  invite. Such a row does not fold at once into a row of that thread,
  and the sweep that closes a thread's earlier rows with the row his
  reply answered leaves it open with a proposal.
- **A scheduled send closes the rows the owner's click bound to it.**
  The click signs the list, no wider than the rows the card held when it
  went up, and the owner's side records which list the newest click on
  a draft signed (`scheduled_sends.note_press`). Any other row is
  proposed. The same record keeps the rows the clicked card named
  (`scheduled_sends.note_card`) and the time the mail goes out
  (`scheduled_sends.note_sent`). From these Home says "Sent" on a row that
  stays open; they close nothing.
- **A work case closes a row only on the owner's record.** The owner's
  side keeps its own record of the rows it put into a work case, and
  where (`~/.ea-private/case-links.json`, `case_links.py`: intake, the
  owner's tap, his shell; never a model lane's verb, and never a step
  that links rows by the ledger as it stands). What a lane says about
  a case's row is a claim the owner's step checks after the run
  (`ledger.py check-claims`), and otherwise a proposal the owner
  confirms:
  - a repeat folds when the record holds both rows in the same place
    of the case they share now (`ledger.owner_joined`): one part, or
    the case's own request. Rows of two parts are two pieces of work;
  - a delivery closes the part's row when the record holds that row in
    that case (`ledger.owner_linked`);
  - a decline closes on the owner's words, found in his own messages.

  A fold a case verb itself makes (a second row on a part, a merge of
  two cases) is a proposal when a lane ran the verb.
- **The owner's decisions on his items are his own record.** The ledger
  is a database the resident can write: a row's `closed_by`, its
  `close_vetoes` and the event log say who closed it and what the owner
  kept open, and all three are fields the resident could write. Each
  close an owner process makes, each row the owner keeps open or opens
  again, and his answer to a Same matter offer also go into
  `~/.ea-private/owner-decisions.jsonl` (`preprocessor/decision_record.py`:
  0600, appended, row ids, signal names and hashes only). An owner
  process asks that record where it honours such a decision, and reads
  the decision's facts from the record's line, not from the row: which
  signal closed a row, at which tier and by which actor; a hash of the
  words a close rests on; the signals of the proposal a close answered.
  A close the row says was the owner's, with no line, is not his: Home
  shows it as the assistant's, with Not done, the Closed without asking
  page lists it, and it is no word of his on the thread. A close the
  record holds under another signal, or on other words, is read as the
  record has it. The hill climb credits one decision for each close line,
  and only for the signals that line names. It counts a refusal the
  record holds (a kept-open row, a close he opened again) whatever the
  event log says. A refusal taken off the row still stands. A merge of a
  pair he said is not the same matter is taken apart on the next run, in
  either direction. A row the resident opens again on his word is written
  into the record by the owner's step after the turn
  (`closure.note_seen_open`), so the earlier close written back onto the
  row does not stand. The record decides from one hour after it begins.
  It begins with the set of rows that are closed then; such a row keeps
  the state the ledger gives it, and the hill climb's credit from before
  the record is capped at what stood then. The doctor reports a record
  that cannot be used. The limits: the resident can still write a close
  into the database, and such a close is read as the assistant's own; a
  merge of one of a kept-apart pair into a third row is not undone; a
  close event of the owner's word from before the record is read from the
  event log.
- **Ids from resident state are checked before use.** An owner process
  that builds a Graph path from an id it read in ea-bot space (the
  snoozed-messages records `wake-snoozed` acts on) checks it with the
  mediator's plain-id test first (`mail_mediation.is_plain_id`); a record
  that fails is escalated and kept, and nothing is sent. The same test
  holds at every other entry: graph_actions, gmail_client,
  google_calendar_client and drive_client refuse a non-plain id option whoever runs them
  (`refuse_unplain_ids`); graph_client checks every id it puts into a
  request path (`_id`), since its whole-path check cannot see a slash
  inside an id; the draft journal drops a record whose draft id fails; the
  bot refuses a staged event id or deferred-send draft id that fails; and
  ledger_sync and the dashboard skip a ledger row whose mail id fails. A
  run's short id handles (`id_handles`) resolve only in a process whose
  effective user is the resident, never in an owner process, whatever its
  environment says.
- **Chat settings come from the owner.** Owner processes read the chat
  block from `~/.ea-private/chat.json`; ea-config.json keeps a copy for
  the lanes' wording. On Slack the owner id is `slack.owner_user_id` there:
  the bot never takes EA_SLACK_OWNER_ID from `~/.ea/.env`, which ea-bot
  can rewrite, and refuses to start without it. Without chat.json an owner process refuses to run a
  chat frontend, with an error naming the seed step, and `ea-doctor`
  reports it. The seed (`owner_trust.py seed`) copies chat.json and
  calendars.json from ea-bot's files once: it shows every value and writes
  the file only after the operator types back each trusted one (the
  frontend; on Slack the owner id; on the web chat, alone or as the
  shadow, `web.public_url`, `web.port`, `web.tailscale_login`,
  `web.pair_token_file`, `web.store_path` and `web.unix_socket`; the
  EA-Managed calendar id) or passes it with
  its flag (`--chat-frontend`, `--chat-owner-id`, `--chat-public-url`,
  `--chat-port`, `--chat-tailscale-login`, `--chat-pair-token-file`,
  `--chat-store-path`, `--chat-unix-socket`, `--calendar-id`, ...).
  It refuses a web `store_path` or `pair_token_file` that is relative or
  lies in ea-bot's tree, the rule the bot itself serves by.
  Root gives the chat's socket path to `tailscale serve`
  (`deploy/apply-host.sh`), so the seed and the root step's plan also
  refuse a `web.unix_socket`, or a `web.store_path` the socket lies
  beside, whose folder another account could open or fill
  (`owner_trust.socket_dir_problem`): a folder in ea-bot's home or tree;
  one that is not the owner's, or that has any permission for group or
  others; or one under a folder that another account, or a group with
  another member, can write. A sticky folder above counts only for an
  entry that exists and is the owner's. The plan then carries no socket
  path at all. The root step's screen keeps the chat block it showed, and
  the seed it starts (`--confirmed`) writes chat.json from that block,
  not from a second read of ea-bot's copy. The root step stops when the
  serve values on the screen are not the ones it read before the screen,
  and it takes the values for `tailscale serve` from chat.json alone,
  read again after the hardening wrote it. profile.json (the one name the EA may put on an
  outside poll) is written the same way (`--profile-name`).
  Slack webhooks are read from `~/.ea-private/slack_webhooks.json` only.
- **The names come from the owner.** Owner processes take the product's
  and the assistant's names only from `~/.ea-private/brand.json`, after
  the owner checks, and fall back to the engine's default; the copy in
  `~/.ea/config/brand.json` is for the lanes' wording, written by the bot
  with ea-bot's access. Each name is checked before it reaches a page, a
  push or a post (docs/brand.md).
- **The role vocabulary comes from the owner.** Its words steer owner
  decisions (the confirmation senders close ledger rows, the automated
  senders keep mail out of the ledger, the topic words route mail to
  plugins), so owner processes read it only from
  `~/.ea-private/role-vocabulary.json`, after the owner checks, over the
  shipped default. The copy in `~/.ea/config/role-vocabulary.json` is for
  the resident's lanes, written by the bot with ea-bot's access; an owner
  process never opens it. An install with no file whose profile is
  academic reads the academic set the repository ships, so the profile
  can only choose between two shipped sets (docs/SETUP.md, Role
  vocabulary).
- **The email signature comes from the owner.** It rides on every draft,
  the owner's own card edits included, so it is read only from
  `~/.ea-private/signature.txt`, after the owner checks, and only by an
  owner process; there is no copy in ea-bot's tree, since every draft
  verb runs owner-side and no resident lane shows it. It is plain text,
  escaped before it enters an HTML body, so it carries no markup, and it
  holds none of the dashes the writing rules forbid
  (`preprocessor/house_style.py`; docs/SETUP.md, Email signature).
- **The pack is the owner's choice.** The pack picks prompt text, the
  roles that make a reply a decision and, under the role vocabulary, the
  senders whose mail closes rows, so owner processes read the choice only
  from `~/.ea-private/pack-choice.json`, after the owner checks. The copy
  in `~/.ea/config/pack-choice.json` is for the resident's lanes, written
  by the bot with ea-bot's access; an owner process never opens it. A
  choice names a pack the repository ships and nothing else: the pack's
  files are code, so neither the choice nor the resident adds a word of
  its own. With no choice, an academic profile picks the academic pack,
  as for the role vocabulary (docs/SETUP.md, Packs).
- **Where the bot posts is the owner's choice.** A staged file, a thread
  key and the room registry (`ea-channels.json`) are ea-bot space, so each
  only asks. The bot posts a staged action, or a background delivery, only
  in the EA channel, the scheduling channel, the owner's DM, or a
  registered room; anything else falls back to the EA channel. It serves a
  registered room only when the owner-private record
  `~/.ea-private/owner-rooms.json` names it as a room the bot created for
  the owner, it is not one of the bot's own channels (EA, scheduling, DM,
  a notify target), it is private, and the chat API lists no member but
  the owner and the bot (checked owner side, again after five minutes).
  The same check gates every room path: the opening and reopening pack,
  the back-link, and room hygiene's archive and unarchive (an unarchive
  only of a room the pass itself archived, by the owner record). A
  staged rename (`pending-rename.json`) renames a project's room only
  when the owner record names it; the registry row alone renames
  nothing, and the intent of a rename stays owner side
  (`project-renames.json`). The
  first start with no record takes over each registered room whose
  members are exactly the owner and the bot, once, and logs every row it
  leaves out. A confirmation card goes only to the owner's DM; with no
  DM, one line in the thread names the setting. In every channel, a message
  is an instruction only when its user id is the owner's (live and in the
  restart catch-up); a sender's address or bot flag proves nothing.
- **Owner code never comes from ea-bot's tree.** `scripts/ea-bot-shell.sh`
  refuses to run from a tree under ea-bot's home (run
  `/opt/ea-system/scripts/ea-bot-shell.sh`). `install_overlay.py install`
  reads the rendered overlay with the resident's access, a link refused,
  and writes `CLAUDE.local.md` only into a tree in resident space, never
  the owner's own checkout. `ea-plugin.py test` runs a plugin's suite only
  when its files match the owner's lock, and an agent-zone suite as ea-bot.
- **Writes into ea-bot space happen as ea-bot, or by replacement.** Owner
  shell writes and reads that cross into ea-bot space go through
  `scripts/owner-io.sh` (as ea-bot). Owner Python state writes use
  `atomic_io` (random temp name, then replace), so a link at the name is
  replaced, never followed.
- **Old scratch files go as ea-bot.** The daily tidy of `~/.ea/state` and
  `~/.ea/logs` (`preprocessor/state_tidy.py`, docs/SETUP.md "Old scratch
  files") removes nothing with the owner's access: the owner's tick starts
  the sweep as one isolated child (`sudo -n -u ea-bot /usr/bin/python3 -I`),
  the sweep refuses to run in an owner process, and the owner takes back
  only its counts, as bounded numbers. It takes only the file classes it
  names, never through a link; the one class that goes below its folder is
  the assistant's own scratch folder (`state/scratch`). Whether it removes anything is the owner's
  switch (`~/.ea-private/state-tidy.json`, read through the owner checks);
  without it the tidy only reports. The closure check's near-miss log,
  which only owner processes write, lives in the owner-private log folder.
- **The deploy trusts only the committer's repo.** `/opt/ea-system` is
  built from `git archive` of the committed HEAD. git runs in the lanes'
  copy only after a pinned check that it is a real, committer-owned tree,
  with every `GIT_*` variable cleared. Only a commit in the main checkout
  on `main` deploys. Tests never inherit `GIT_*` variables
  (`tests/conftest.py`, `tests/run_wall.py`), so a fixture repo cannot act
  on the real one. The hook's test wall is switched off only by the owner
  (`EA_POSTCOMMIT_TESTS`, or `eval_postcommit_enabled` in the private
  `evals.json`), never by ea-config.json.
- **An owner-run model with tools reads only repository content.** The
  nightly full-mode evals and the weekly release tests' briefing lane run
  `claude -p` with tools as the owner (`tests/evals/provider.py`). The run
  starts in a scratch directory outside any checkout and outside the
  system temp dir, made in an owner-only (0700) directory
  (`~/.ea-eval-scratch`, or `EA_EVAL_SCRATCH`) that no other user can
  write above, and refuses to start when any memory file sits on its path
  but the repository CLAUDE.md it copied in. It takes its config from
  repository fixtures, loads no settings file and no MCP server, offers
  only the listed tools in `dontAsk` mode under the shared deny list
  (Bash only for the ledger's read verbs and add, update and propose on
  the run's own ledger: no close, which archives mail, and no verb that
  takes a database path), and confines its file tools to the scratch
  directory. The Codex
  harness is refused where the owner can read the resident's home. The
  run gates are the owner's (`~/.ea-private/evals.json`,
  `~/.ea-private/evals/last-full-commit`). Tool-less owner turns (the
  release judge) keep `--tools ""` with a strict empty MCP config.

The owner's crons also run the deployed tree `/opt/ea-system`. An edit
saved in the checkout but not committed never runs in production.

`scripts/ea-doctor.py` (`check_owner_trust`) reports each of these on the live install
from metadata only. `scripts/boundary-audit.py` checks them daily from cron and posts
to the health channel only when a result changes. Sentinel's alerts, the daily
outbound-web, preference-rule and persistence reviews, and plugin integrity failures
also post there. The chat key is `health`. The main EA channel is the fallback when no
health channel is configured, or while debug mode keeps the web chat's health room out
of the top bar. Debug mode is off by default. It holds back only the bot's own
reports. Each check above posts in any mode. An outbound review that finds a
protection that did not hold also posts in any mode (docs/webchat.md, Debug mode). On
the web chat, in either mode, the status light carries these items instead of a post
(docs/webchat.md, Status light). The sentinel's, the audit's and a plugin's state come
from their own owner-private records. The alerts the owner must read are kept as
notices in the owner's store until he marks each one seen (Got it), in his own web
chat only: a relayed session can read a notice's plain words and cannot mark it seen. These are: the
sealed-mail tripwire and an outbound review where a protection did not hold (red, with
a push), and an outbound review with requests to look at, the persistence watch and
the preference-rule digest (a warning). Each also stays in the light's two-week history.
In debug mode the health room logs each post as written. When the light is not
running, each one posts. The light reads what comes from the resident's space (the
breakers, user-profile.json) as a condition in fixed words only. It shows a
condition's log lines only in the owner's own web chat, never through the relay. The
log lines come from owner logs that hold no mail. They are bounded and masked
(`log_redact`).

sshd refuses logins for the resident, which controls its own
`authorized_keys`. `deploy/ssh-deny-resident.sh` (root; --status,
--rollback) adds a `DenyUsers` drop-in. The script validates the drop-in
with `sshd -t` before the reload. Where a socket starts sshd (Ubuntu 24.04),
it first makes the runtime directory that check needs. The audit checks the
drop-in. On macOS the same
drop-in is read, because its `sshd_config` includes `sshd_config.d/*`.
Launchd starts sshd per connection, so there is nothing to reload. On
macOS, PAM also refuses an account whose shell is `/usr/bin/false`, which
is ea-bot's account. Remote Login set to some users refuses the others. The
drop-in holds whatever those two settings are. The resident schedules
nothing of its own. Cron and `at` refuse it. On Linux, the hardening's deny
lines in `/etc` enforce this. On macOS, `deploy/deny-resident-cron.sh` in
`/usr/lib/cron` enforces it. The test Mac's `cron.deny` named only the
guest account, and ea-bot installed a crontab there. Launchd keeps no job
for the resident on a Mac. A bootstrap, load or submit from ea-bot is
refused there. Every difference between the two systems, with its state, is
in [dev/macos-parity.md](dev/macos-parity.md).

**Known limits.** A Python state write by an owner process lands under its
fixed name in whatever directory the state path resolves to. The name and
content are the owner's, not ea-bot's. Content ea-bot writes (preferences,
ledger rows, staged cards) still shapes what the EA does and shows, by
design, but not a gate. Plugin manifests set their plugin's allowed tools
inside the shared deny list.

#### For developers and agents

Code that runs as the owner can reach ea-bot space only through the
approved helpers. These helpers are `owner_trust` (secrets, env files as
data, trust anchors, the chat block), `resident_io` (reads and writes with
the resident's access), `atomic_io` (a write by replacement),
`ledger.guarded_connect` (the shared SQLite files) and
`scripts/owner-io.sh` (shell). A path under `~/.ea` or `/home/ea-bot` is
resident space. A plain write (`open(..., "w")`, `write_text`, `mkdir`,
`rename`) to a path in resident space is a bypass. A plain read of a file
that is then written back is a bypass. A trust anchor or env file read by
path is a bypass. A `sqlite3.connect` to a path in resident space is a
bypass. A `source` or a shell `>` that targets resident space is a bypass.
A unit or crontab line that points to resident space is also a bypass.

`scripts/boundary_lint.py` finds these bypasses statically, in about two
seconds, and names the helper to use for each hit. The pre-commit hook
runs the script on the staged files and blocks a new hit.
`tests/test_boundary_lint.py` runs the script on the whole tree. Accepted
exceptions are in `tests/boundary_baseline.json`, each with a reason. The
test also fails when a listed line no longer matches a hit, so the list
only shrinks: when you fix one, remove its line. Fix a new hit with the
named helper. Add a baseline line only for an exception a reviewer
accepts. The script's docstring says what it treats as resident space and
what it leaves out (code on the resident side of an owner check,
resident-only tools, and the install and diagnostic steps run at a
terminal).

`scripts/owner_facts_lint.py` checks the second half of the rule: each
fact that decides a security question has one reader. Its table (`FACTS`)
names each fact, the copy in resident space, the owner-private source and
the one function that applies that source in an owner process: the
owner's addresses and the institution's domains (`identity.json`,
`institution.owner_addresses`, `own_address`, `own_draft_gmail`, `domains`), the pause and
the gate switches (`policy.json`, `ea_config.is_ea_enabled`,
`owner_allows`), the routing (`routing.json`), the chat owner
(`chat.json`), the autonomy tiers, the closure policy, the plugin
lock, the plugin install policy (`plugins-policy.json`), the EA-Managed
calendar and its account (`calendars.json`,
`mail_mediation.ea_managed_calendar_id`), the privacy rules
(`privacy-rules.json`; the copy is the view for display) and which
standing rules are the owner's own (`owner-rules.json`,
`preferences.rule_provenance`; the copy is the stamp on each rule and
setting of `preferences.json`). Two facts are not in the table, and the
script's first lines say why: the install mode has no owner-private
source, and the remote model's settings have no copy in resident space.
Any other read of the copy from code that can run in an owner
process fails `tests/test_owner_facts_lint.py`. An accepted read is a
line in `EXCEPTIONS` with its reason; a listed line that no longer
matches fails too. To read one of these facts, call its reader; pass it
the profile you already parsed when you have one.

**What it CAN do (by design):**
- Create a draft: drafts sit in Outlook Drafts harmlessly until the
  user clicks Send
- Archive email: reversible, and reported to the user via do-and-tell
- Update the obligations ledger: state files are read-write for
  `ea-bot` by design
- Read email/calendar data: necessary for the EA to function

---

## Approval flow, as text

The text form of Figure 3, for a reader in a terminal.

```
  Claude subprocess                Bot (ea-chat-bot.py)           The chat
  (runs as ea-bot)                 (runs as the owner)             (you)
  ~~~~~~~~~~~~~~~~~~~~             ~~~~~~~~~~~~~~~~~~~~            ~~~~~~~~

  create-reply --body "..."
       |
  Draft saved in
  Outlook Drafts
  (no external effect)
       |
  subprocess exits -------->  detect new draft
                                   |
                              draft-snapshot (one read):
                              To/CC/BCC/Subject/Body/files
                              + content fingerprint FP
                              FP -> owner-private registry
                                   |
                              :lock: Confirm send  ------>  User reviews
                              [Send] [Cancel]               full email text
                                                                 |
  update-draft / attach-file      handle_approve_send()  <-------+
  (SAFE; may run at any time)     (the bot's own connection:    (taps Send)
                                   the web chat's API or Slack's
                                   Socket Mode; owner checked)
                              verify_button_user()
                                   |
                              execute_send(FP from registry)
                              0. re-read draft; FP changed?
                                 -> no send, new card
                              1. preflight-check
                              2. issue one-time token (binds FP)
                              3. send-draft --confirm-token
                                 (validated at CLI + library;
                                  draft re-read, FP checked
                                  right before the send)
                                   |
                              :white_check_mark: Sent.
```

Calendar events follow the same pattern. Claude writes a pending JSON
file. The bot detects the file and posts a confirmation block. The
user clicks to approve. The bot then executes the action with a
one-time token. On the web chat, the column on the right is the DM in
the web app, or the conversation that asked for the card, where you
answer. The click is a press of the card's button there. Every other
step is the same.

---

## The buttons and their gates

A briefing carries no Snooze, Close or Reply buttons. The user says it
in the chat instead ("that's done", "snooze that until Monday", "reply
to Eli"), and gives the snooze's length.

The buttons the bot posts fall into two groups:

- **Gated** (`approve_send`, `approve_schedule_send`, `approve_event`,
  `approve_event_update`, `approve_event_delete`, `plugin_card_approve`,
  `approve_publish`, `approve_teams_chat`): each button creates a one-time token after
  `_verify_button_user()` confirms that the press is the owner's. A
  plugin card's token is valid for that card and that exact item
  (`plugin_cards.mint_token`, docs/plugins.md); a publish card's token
  is valid for that target, commit, and base; a Teams card's token is
  valid for that chat or person and that exact text.
- **Un-gated by nature**: the matching `cancel_*` buttons (they only
  replace the block with a status line), `sent_myself` (closes a ledger
  item the user says they already handled from Outlook), and the App
  Home controls (`home_refresh`, `home_ask*`, `home_item_done`,
  `home_card_menu`, `home_file`). None of these buttons has an external
  effect on anyone other than the user.

---

## Web chat

The bot's own web chat (docs/webchat.md) holds the owner's DM, every card
with its Send button, and the recent history. The bot serves it over HTTP
on loopback. `tailscale serve` publishes it on the tailnet. These rules
are in code (`botcore/botcore/chat/web_frontend.py`, its tests in
`tests/test_web_hardening.py`).

**Protects** the chat, its cards and their buttons. **Against** another
local account, a network peer and a hijacked assistant. **Limit:** over
loopback TCP the proof is weaker (below); a browser on the bot's own
computer pairs once with the token; a device paired through the relay
trusts the relay's copy of the app ("The relay's trust levels").
**Verify:** the doctor's `web chat: Tailscale sign-in` row, and the
status light, which names the weaker mode while it is in use. **Owner
step:** point `tailscale serve` at the chat's private socket
([security-owner-steps.md](security-owner-steps.md), step 3).

```mermaid
flowchart TB
    phone["A browser on another device of your tailnet"] --> ts["tailscaled and tailscale serve<br/>set Tailscale-User-Login and X-Forwarded-For"]
    ts -->|"Linux, the strong way"| sock["Unix socket webchat-serve.sock<br/>in the owner-private directory"]
    ts -->|"the weaker way"| tcp["Loopback TCP port"]
    sock --> peer1{"The kernel names the peer:<br/>root, the Tailscale daemon?"}
    tcp --> peer2{"The peer is the daemon's socket, still connected,<br/>a TUN device, and the release listed as safe<br/>or the assistant kept out of the daemon's controls?"}
    peer1 -->|yes| src{"One forwarded address, in the tailnet's ranges,<br/>not this machine; Tailscale 1.98 or newer;<br/>the login is the owner's?"}
    peer2 -->|yes| src
    src -->|yes| owner["The request is the owner's"]
    peer1 -->|no| cookie{"The ea_web cookie equals the pairing token?"}
    peer2 -->|no| cookie
    src -->|no| cookie
    cookie -->|yes| owner
    cookie -->|no| refused["401: refused, with the reason and where the token is"]
    relay["A phone off the tailnet"] -->|"sealed frames"| relaysrv["The relay: ciphertext only"]
    relaysrv --> rclient["The bot's relay client, on loopback<br/>with the pairing cookie; card buttons only where allowed"]
    rclient --> cookie
```

*Figure 4. How the web chat decides that a request is the owner's.
Your Tailscale login counts only when the connection is proven to come
from `tailscale serve`, for a request from another device of your
tailnet. On Linux the private Unix socket makes that proof with the
kernel's word on the peer; over loopback TCP the bot can prove less, so
the login counts only under the extra conditions shown. Every other
request needs the pairing token in the `ea_web` cookie. A phone off the
tailnet reaches the chat through the relay, which sees only sealed
frames; the bot's relay client signs in with the cookie and marks
whether that device may press card buttons. A browser on the bot's own
computer also pairs with the token, since a request that starts on this
machine never counts as the owner's login.*

**What makes a request the owner's.** One of two credentials:

1. The `Tailscale-User-Login` header equal to `web.tailscale_login`, on a
   connection proven to be tailscale serve's, for a request from another
   device on the tailnet (`botcore/botcore/chat/tailnet_source.py`; one
   check, `web_frontend.login_refusal`, for the chat and the review
   pages). tailscaled sets the header and strips one a client sent, so
   the proof is about the connection. tailscale serve reaches the chat
   one of two ways:

   - **The Unix socket** (Linux; the strong way). The chat also listens on
     `webchat-serve.sock` beside its store, in the owner-private directory that no other
     account can open. The setting `web.unix_socket` moves the socket to a different
     directory. That directory must pass the store's own check: it must belong to this
     user, have mode 0700, and be outside the resident's tree. If it does not, no socket
     is made and TCP serves alone. Setting `web.unix_socket` to `""` turns the Unix socket
     off. The kernel names the process that connected through `SO_PEERCRED`. That process
     must be root and must be the Tailscale daemon itself. The chat identifies the daemon
     by its executable, which the owner can read. If that is not available, it uses the
     main pid that systemd records for the daemon unit. On a host without systemd, it uses
     the process name. The socket accepts no TCP connections. So no program that can make
     a loopback TCP connection, including tailscaled, can pass for tailscale serve there.
     The owner points tailscale serve at the socket once (docs/SETUP.md, Web chat, step
     2).
   - **Loopback TCP** (the weaker way: until the owner points tailscale serve at the
     socket, and on a host without it). The bot finds the client end of the TCP
     connection in `/proc/net/tcp` and `/proc/net/tcp6`, and requires that it belongs
     to the Tailscale daemon running as root: the main pid that systemd records for its
     unit, or, without systemd, a process named `tailscaled` whose uid the kernel
     reports as 0. A process of another account with the same name never counts. The
     chat keeps the result and looks it up again on a mismatch. It then checks that its
     own end of the connection is still connected (`connection_up`), so a client that
     drops its connection after its request cannot leave the answer to another socket.
     This proves a socket of the daemon's, but not that tailscale serve wrote the
     request: the daemon also opens connections that local programs ask it for. So over
     TCP the header counts only when, as well, the daemon uses a kernel TUN device (not
     userspace networking mode), and either its release is one the chat lists as safe
     for this (`DIAL_SAFE`: 1.98) or the owner's own read shows that the assistant's
     account cannot use the daemon's local API at all (`resident_blocked`): every daemon
     socket's directory refuses that account, by an ACL entry or the mode; the daemon
     started after the root step put that deny in place, so no connection from before it
     survives (the unit's start time against the drop-in's, both read as the owner); and
     the daemon opens no SOCKS5 or HTTP proxy listener of its own. Once tailscale serve
     routes the chat to its Unix socket, the header over TCP stops counting. The setting
     `web.tailscale_header_tcp` controls this: `"auto"` is the default, `"on"` keeps the
     check as the owner's explicit choice, and `"off"` never takes it. A chat store older
     than these checks that already holds messages keeps the header over TCP, on the
     checks that came before them, for seven days from the bot's first start on them (the
     store's `tcp_header_grace_from`, written before the TCP listener serves), so an
     owner away from the computer with an unpaired phone has time to act. The status
     light shows the grace as a problem, a must-read notice names the two steps and the
     end date, and the doctor row says the date. A store made by this code carries the
     no-grace mark from its creation, whoever opens it first, so a new install gets no
     grace. The review pages (`draft_review.py`, `voice_eval.py`) take the same
     check through one function, with the same hint and the same grace.
   - **Loopback TCP on macOS** (`botcore/botcore/chat/mac_peer.py`). A Mac
     has no `/proc`, and the standalone app's network extension runs in
     Apple's app sandbox, which refuses it a connect to a Unix socket
     outside its own containers, so TCP is the only way there. The
     kernel's TCP socket list (`net.inet.tcp.pcblist_n`, which any user
     may read) gives the client socket's record, and at each request the
     pair must have exactly one established kernel socket (a user-space
     network stack's flow is listed with no uid and makes the answer no);
     the list held still while the kernel wrote it, or, on a machine whose
     sockets change under every read, two reads in a row show the same
     socket for the pair (the same kernel handles and socket generation,
     uid and processes), and one changed read alone is never an answer;
     root made it; the process that last used it is, at that moment,
     Tailscale's daemon itself, a root process running from the daemon's
     installed path (the standalone app's extension, whose bundle must
     carry Tailscale's code signature, or `tailscaled` in folders root
     alone may change); and it is no other process's delegate. A socket
     made by root is no proof of who asked for it, so the record's last
     user decides. Then the up check and the Linux TCP path's checks apply
     through the same code, with one rule narrower: on a Mac the header
     counts only on a release on the shared list (`DIAL_SAFE`), and no
     other proof lifts that rule there (`resident_blocked` is False on a
     Mac). What the root step does on a Mac denies only the assistant's
     direct access, and a root-made socket some other process obtains is
     beyond both a uid-matched firewall rule and a deny entry on the
     daemon's socket. So on today's releases a Mac pairs with a one-time
     code (docs/webchat.md, Pairing); when a release joins the list, the
     header starts to count with no further step. A Mac install gets no
     grace: the header never counted there before, and a grace mark in a
     store brought over from Linux does not apply. With the App Store app
     (its extension runs as the signed-in user, whose uid every process
     of that user has) and on other systems this path is off.

   Either way, the request must come from another device on the tailnet.
   Three conditions must all hold. First, tailscaled must be version 1.98
   or newer. Second, the `X-Forwarded-For` header must hold exactly one
   address, and that address must be inside the tailnet's ranges
   (100.64.0.0/10, fd7a:115c:a1e0::/48). The `tailscale serve` command
   sets this header to the source device's address. It replaces any value
   the client sent. Third, that address must not belong to this machine.
   It must not be a loopback address. It must not be a tailscaled service
   address. It must not be a tailnet address that the daemon reports for
   this node. It must not be an interface address. The bot checks the
   kernel's interface table and runs a bind test. The kernel only binds
   addresses it holds. tailscaled also forwards a request that starts on
   this machine. It does so with the node owner's login. So a browser on
   the bot's own machine pairs once with the token.

   The node's addresses, the version, the TUN mode, and the serve routes'
   Unix targets come from `tailscale status --json` and
   `tailscale serve status --json`. The bot runs these commands as the
   owner, from a fixed path that only root or the owner can change, and
   caches the result for one minute. One caller reads at a time, outside
   any lock. The other callers take the last answer. While the daemon
   cannot be read, the header does not count. A refused header leaves the
   cookie as the way in. The 401 response says why and where the token
   is. The bot logs each reason once. The doctor's
   `web chat: Tailscale sign-in` row and the status light show which
   sign-in method is active, with the serve command and the root step as
   the fixes. `web.trust_tailscale_header: false` turns the header off.

   The limit over TCP: there the peer check proves only a socket of the
   daemon's, and the release list, the local API proof and the source
   checks carry the rest. The Unix socket takes TCP out of the proof. The
   root step
   (`deploy/enable-resident-netpolicy.sh`) takes tailscaled's local API
   away from ea-bot, durably. On Linux a drop-in for the daemon's unit runs
   `ExecStartPre=+` to put an ACL entry for ea-bot on the socket's
   directory. It sets the entry the same as the default ACL, which the
   socket inherits. This runs at every start, before the socket exists. A
   systemd path unit puts the entry on the socket too, as a backstop. The
   step ends with one restart of a daemon that started before the deny.
   This restart is last and happens without waiting for it, so no earlier
   connection survives. The tailnet drops for a few seconds. If you run
   the step over the tailnet, the restart goes on after the step returns.
   A boundary audit line (`tailscaled:`) checks the proof and that a
   connect made as ea-bot fails. ea-bot's own reads of tailscaled go
   through the mediated `deck_serve.py read`.
   On a Mac the root LaunchDaemon that keeps the network policy loaded
   denies the assistant's account direct access to the daemons' local
   API, as defence in depth: a deny on the standalone app's folder, which
   files made there later inherit, so a new token file is born denied; a
   deny on the open-source daemon's socket, put back after the daemon
   makes it (the socket lives in a shared folder no deny may cover, so
   there is a window until the next run); a best-effort look for a
   connection of the account's to that socket left from before the deny;
   and pf refusing it the app's loopback port. The audit's Mac line says
   "the resident's direct access ... is denied", no more, and the web
   chat's sign-in does not rest on it.

   Only the HTTP(S) proxy form of `tailscale serve` is supported (`--https`
   or `--http` with an `http://` or `unix:` target). A raw TCP forward to
   the chat's port (`tailscale serve --tcp`) passes each tailnet peer's
   bytes through unchanged on tailscaled's own connection, so any peer on
   the tailnet could send the header.

   One more reason to switch to the Unix socket: while the bot is down (a
   restart, a deploy), its loopback TCP port is free. Any local account,
   ea-bot included, could bind it and receive what tailscale serve
   forwards there, including the owner's login and cookies. The resident's
   network policy refuses ea-bot's connects, not its listeners' answers to
   a loopback client. The bot binds the port at once on start, and a
   restart leaves the gap as short as before. The Unix socket, in a
   directory no other account can open, has no such gap.
2. The `ea_web` cookie equal to the pairing token in `pair_token_file`
   (HttpOnly, SameSite=Strict, Secure on https). A token file shorter than
   16 characters is refused with a log line. Pairing attempts run one at a
   time under one lock, with a pause after a wrong token, and the pairing
   route reads at most 1 KiB. A browser paired with a one-time code gets
   a cookie of its own in place of the token, with the same attributes:
   a random id and secret, the secret kept as a hash in the owner-private
   store and checked on every request. The owner removes one browser
   alone (Settings, then Paired browsers), hears of each pairing in the
   chat and on the status light, and finds each code made and each
   pairing in `webchat-pairing.log` beside the store. A request through
   the relay reaches none of the routes that make a code or list or
   remove a browser. A browser paired with a code has less than the
   owner's own sign-in: it makes no code, removes no browser but itself,
   changes no relay device and saves no setting, so removing it leaves
   nothing it set up. A wrong code waits the pause and closes nothing;
   the owner hears of repeated ones at most once a day. A caller who is
   not signed in is never told why pairing is off. Replacing the token
   still signs every browser out (docs/webchat.md, Pairing).

**The loopback rule.** The server binds loopback, and loopback is not
trust: every local user reaches the port, and a page can rebind a name
to 127.0.0.1. A loopback peer is the owner only with the cookie, or with
the header on a connection proven to be tailscale serve's for a request
from another device of the tailnet. The Unix socket is no loopback: no
other account can open its directory.

**What the bot serves at all.** `WebFrontend.start()` serves only a chat
block from the owner-private `chat.json` (`ea_config.get_chat_source`
says where the block came from; `chat.load_frontend` passes it on), so
the resident cannot choose the bind address, the public URL, the login
or the token file through `ea-config.json`. The store directory must be
the bot user's, mode 0700; the store and the token file mode 0600 with
one link; the token's directory writable by no one else; and none of
them inside the EA tree or the resident's home. Otherwise start()
refuses: standalone it raises, and in shadow mode it logs why and the
bot runs on its primary alone (the composite writes nothing to the web
store and copies no history). A command-line sender's writer-only side
serves nothing and runs only in owner processes.

**The origin rule: one app per origin.** A browser isolates pages by
origin (scheme, host and port). A page on the chat's origin, a deck on
the same host and port for one, could call the API with the owner's
cookie, and `tailscale serve` adds the owner's login to every request on
that host and port. So the chat has an HTTPS port of its own
(`tailscale serve --bg --https=8444 --set-path /chat
unix:<private dir>/webchat-serve.sock` on Linux, and the same line with
`http://127.0.0.1:8470/chat` on a Mac, docs/SETUP.md), and `deck_serve.py` refuses
a deck route on the chat's port (the port in `public_url`, or a route on
443 to the chat's loopback port). In code, before auth, every `/api/`
request:

- names this server in `Host`: exactly `public_url`'s host and port, or `127.0.0.1`,
  `[::1]` or `localhost` with the server's port. Anything else returns 421, because a
  rebound name arrives with the attacker's host.
  On the Unix socket `tailscale serve` sends `Host: localhost` and puts the name the
  browser asked for in `X-Forwarded-Host`, replacing any a client sent. The chat reads
  that header only on a connection the kernel names as the root Tailscale daemon's,
  still up after the lookup (the socket's one peer check, which the sign-in shares),
  and only when the request carries exactly one with one value. On every TCP listener and from any other peer of the socket it reads `Host`
  and ignores `X-Forwarded-Host`.
- is refused (403) with `Sec-Fetch-Site: cross-site` or `same-site`, including GET
  requests. A page on another port of the same host is same-site.
- as a POST, PATCH or DELETE, carries an `Origin` equal to `public_url`'s scheme,
  host and port. A missing Origin is refused. A loopback client that sends no
  identity header (the relay client) may send this server's loopback origin instead.

Every response carries `Cross-Origin-Resource-Policy: same-origin`. The
app's pages include a CSP with `script-src 'self'`,
`frame-ancestors 'none'` and `form-action 'none'`.

**Bounds.** The server allows at most 64 open connections. It allows
at most 8 connections from a single address, unless that address is
loopback (setting: `web.peer_connections`). When the limit is
reached, the server closes one connection immediately. The server
drops a client that has been stalled for 30 seconds. A chunked body
must use chunk sizes of 1 to 8 hex digits only. The server refuses a
chunk that exceeds the body limit before reading it. Before reading
an unread body, the server reads at most 64 KiB to form an error
answer.

**Notifications.** The bot pushes only to exact push-service hosts
(`fcm.googleapis.com`, `updates.push.services.mozilla.com`,
`web.push.apple.com`, `jmt<n>.google.com`, one name under
`notify.windows.com`). It follows no redirect. The store records a hash
of the pairing token. When the token changes, the store drops every
subscription. Replacing the token cuts each device off from
notifications and from the API. The store drops a subscription that the
app has not posted again for 30 days. The drawer lists the subscriptions
(`GET /api/push/subscriptions`). This shows the push service's host and
the dates, never the endpoint. It includes a Revoke button
(`POST /api/push/revoke`). A card's notification shows "Tacitus" and the
card's title, never a field, a line or the body. A recipient address
must not show on a locked screen. The system pads each payload to a
multiple of 256 bytes.

**The owner's web messages.** In shadow mode, the system posts the
owner's web message into the primary as the bot. It adds a "You (web)"
mark before the message. The mark does not prove anything, because
anything that can post as the bot can write the mark. The web front end
keeps the primary id of each such message in
`<store dir>/webchat-owner-ids.json`. This file has mode 0600 and
stores the newest 5,000 ids. The history copy and `chat_read.py` treat
a bot message as the owner's message only if its id is in that list.

**The relay's trust levels** (docs/webchat-relay.md). The relay is a
public service that forwards frames sealed end to end. The system
treats the relay as honest but curious at best, and possibly
compromised. What a device may do depends on where its code comes from.
The system records the code source at pairing:

| Device | Its code comes from | What it may do |
|---|---|---|
| Own origin (the default on the tailnet) | the bot's tailnet origin, cached by the service worker | everything, card actions included |
| Relay origin, paired with the bundle hash ("Phone not on your network", or `webchat-relay.py pair --relay-origin`) | the relay's copy of the app at pairing, which checks itself against the bot's signed manifest (the QR carries its hash), then the bot's releases through the sealed channel; a relay that serves changed code on purpose can skip the check and claim it passed | once approved, read and chat (everything but the card actions), attested or not, with no `chat.json` opt-in; card actions only when the owner allows them for that device ("Allow card buttons on this phone", or `approve --cards`). Its check of its own code is recorded (`bundle_verified`, the release) and grants nothing (the app's code, below) |
| Hosted ("Add a device", then "A computer", at the hosted app) | the hosted app's copy at setup (the Pages site of `tacitus-ai/tacitus-ai.github.io`, built hourly from the newest signed release), checked against the bot's signed manifest as a relay copy is, then the bot's releases through the sealed channel; whoever can push to that repository can serve changed code at setup and in each `sw.js` | what a relay-origin device with the bundle hash may do: once approved, read and chat; card actions only when the owner allows them for that device |
| Relay origin without a hash (paired before the signed bundle) | the relay's copy, unchecked, which a compromised relay can change (read what the phone shows, type as the owner) | nothing unless the owner-private `chat.json` sets `relay_origin_access`: `"read"` (GET only), `"chat"` (everything but the card actions) or `"all"`; the default is `"off"`. Let in, card actions also when the owner allows them for that device |
| Waiting for approval | either | nothing: every request is a 403 and no event stream opens |

A pairing link is a bearer credential for ten minutes. Whoever spends it
first registers a device. Every new device waits until the owner
approves it in the web chat (on the tailnet or the bot's machine). The
owner compares a six-digit code from the handshake's transcript hash.
The phone shows this code. "Add a device" and `webchat-relay.py show`
list it. The bot posts a notice of each new device in the owner's DM. On
the bot's own origin, the app takes only the pairing secret from a link.
It takes the relay, install and keys from `/api/relay/status` on the
tailnet. A crafted link cannot replace a pairing. A relay that serves
the app runs the bot's release. A copy of another release fails its
check against the bundle hash and stops. Never send a pairing link
through chat or mail. Removing a device ends its sessions and its open
event streams at once. It also drops the push subscriptions made through
it or naming it.

The relay client marks each request `X-Tacitus-Relay-Cards: allow` or
`deny`, and the web front end itself refuses on `deny` (403) a card
action, a window a card opened, a choice on Home and its undo, a
conversation's Done or Not done (either can answer a close card, close
an item and archive its mail, or open one again; marking a conversation
as waiting stays a chat action), a push subscription and a revoke. The relay client never
forwards `/api/pair...`, `/api/relay/...` (except a phone's
`/api/relay/attest`, in exactly that spelling, below) or a plain request
for the event stream, nor any header of the phone's but `content-type`,
`accept` and `last-event-id` (printable ASCII). It must sign in with the pairing
cookie (the login header from the bot's own process is not tailscaled's)
and post with this server's loopback origin. It follows no redirect from
the relay or the loopback server, takes at most 64 frames from an
answer, bounds the work waiting for its workers, never reads or logs the
relay's error text, and pauses after an early empty answer. The key file
must be a regular file of the bot's uid, mode 0600, in a directory no
other user may write, outside the resident's tree.

**The app's code** (docs/webchat.md, Code integrity). End-to-end
encryption in a page protects only against parties that do not deliver
the page's code. So the bot signs the app. At start, the bot hashes each
file under `webui/` and `headers.json`. `headers.json` holds the security
headers the bot serves the page with, including its policy. The bot signs
the list with an Ed25519 key. The key is in the relay key file, under
`sign_private`, when a relay runs. The bot serves the signed manifest at
`<base>/manifest.sig.json` and at `/api/bundle`. The manifest is never a
file on disk. The app's service worker serves a file only when its sha256
hash appears in the manifest. The worker keeps each copy with the headers
the release names. The worker stops the app when a file matches no signed
manifest and the worker holds no checked copy. Stopping means the worker
deletes its copies and shows a refusal page with no script. The bot logs
a warning when a file under `webui/` no longer matches what it signed.
This way a change to the static folder shows on both sides. A phone off
the tailnet takes each new release from the bot, through the relay
(`/api/app/<file>`). The files travel in sealed frames. The page and the
worker check each file against the manifest. The worker takes the
manifest only under the key of the one it trusts and only with every
file. The relay can hold such an update back. The relay cannot change
one.

The browser takes a service worker script only from the page's origin. So
`sw.js` is a small loader. The worker's code is `bundle.js`, a signed
file. At each start, the loader runs the copy of `bundle.js` that the
worker kept, as text. It does this only when that copy's sha256 matches
the trusted manifest. Otherwise, the loader runs the copy that came with
`sw.js`. That one text is the only text the worker runs as code. The
worker's policy alone includes `'unsafe-eval'`. The bot sends `sw.js`
with no policy. The relay sends it with `WORKER_CSP`. The page's policy
has no `'unsafe-eval'`. A release that changes the worker's code thus
reaches a phone off the tailnet, sealed. A change to `sw.js` reaches it
only from the page's origin.

A relay-origin phone checks the relay's copy against the manifest it
fetches from the bot through the sealed channel. It first checks the
bundle hash from the pairing QR code, then the key that signed it. The
phone brings each file the copy lacks from the bot. Then it posts the
bundle hash to `/api/relay/attest`. After that first check, the phone
takes each new release from the bot through the sealed channel, never
from the relay. It attests the new hash. The bot records the check and
the release on the device, for the owner to see. The record grants
nothing. This check stops a copy that is not the bot's, such as another
release, a changed file, or a stale copy. It does not stop a relay that
serves changed code on purpose. That code can skip the check and post
the hash, which is public. The browser installs any new service worker
the relay sends. The service worker's loader chooses the code the worker
runs. The attestation is a claim that the phone's code makes.

Pairing through the relay trusts the relay's copy of the app at pairing
time and at each update of the service worker. Such a device, once
approved, reads and chats whether or not it attested. The relay client
sends `X-Tacitus-Relay-Cards: allow` for it only when the owner allowed
card buttons for that device (`cards_allowed`, set only by
`POST /api/relay/approve` with `"cards": true` in the owner's web chat,
the "Allow card buttons on this phone" box there, or
`webchat-relay.py approve --cards`). A relay-origin device paired without
the bundle hash (before the signed bundle) also gets it when chat.json
says `"all"`. `relay_origin_access: "off"` keeps every such device out. A
device paired through the own origin (the tailnet) has no such trust: the
relay never delivers its code.

**The hosted app** (docs/webchat-relay.md, "The hosted app"). A computer that cannot join the
tailnet runs the app from `https://tacitus-ai.github.io/` (`hosted_app` in the `relay` block; `""`
turns it off). The owner starts the setup from a device already signed in. The bot seals an ordinary
one-time pairing under a key derived from a ten-symbol code. The key uses one PBKDF2 block of
600,000 rounds. The bot takes the mailbox and the key from it by HMAC. The mailbox is per relay.
This means the relay that holds the sealed setup cannot test codes cheaply. No other relay the
computer asks learns its mailbox. The bot leaves the sealed pairing at the relay for one read. A
phone through the relay holds at most two codes open and makes ten a day. It removes only a computer
it added. The owner types the code on the computer and approves its six-digit code as for any
device. The site's workflow (`hosted/deploy.yml`) publishes only a release tag that verifies against
the release key pinned in the Pages repository. The tag must be on a commit in `main`'s history. The
workflow uses pinned actions and no secret. The site is trusted as the relay's copy is. This trust
applies at setup, when its page reads the code, and at each fetch of `sw.js`. Write access to the
Pages repository stays with the owner alone. No bot account, deploy key or write token has access. A
ruleset blocks force pushes and deletions on its `main`. No other repository of the organization
publishes Pages, since GitHub would serve it on the same origin. A hosted device gets no more than a
relay-origin one. But that is a great deal. It chats as the owner. Whoever controls the host can
approve in text what the chat approves in text. They can also change the tiers the owner can change
by chat. Only the card buttons stay closed unless the owner allows them on that computer.

**The shared-origin rule for the relay.** The rule above also applies to
the relay. A browser gives a paired phone's key to every page of the
origin that holds it. A relay that serves the app (`--static`) gets a
hostname of its own. On a host that also serves other pages, the relay
runs without `--static`. The script `relay/install.sh` does this unless
`--with-app` is given. In that setup, only own-origin devices exist. The
nginx block takes `/relay/` with `^~`. It ignores the relay's
`X-Accel-*` headers. It hides the relay's `Set-Cookie` and
`Service-Worker-Allowed` headers. It answers `/relay/healthz` with 404,
because the counts there are for a monitor on the relay host. The relay
host stays off the tailnet. Alternatively, the tailnet's ACL keeps the
relay host from reaching the bot host.

---

## One owner per install

Each install serves one owner: its own machine, its own sign-ins and its
own chat (the web chat, or a Slack workspace of its own). No install
holds another's tokens or reads another's mail or chat. A relay that
several installs share passes sealed frames only (docs/webchat-relay.md).

### Code-Level Hardening (applies to all deployments)

**Secrets isolation:** The chat credential and API secrets (`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`,
`GRAPH_CLIENT_SECRET`) are stored in `~/.ea-private/secrets.env`. The file has `chmod 600`
permissions and sits in the owner's `0700` private directory. The `ea-bot` subprocess user cannot
reach this file. Non-sensitive config (channel ID, model, Graph client ID) stays in `~/.ea/.env`.
Owner processes read that file as data for an allowlist of keys and never for a secret.

**Secrets on the web chat:** The web chat has no API key. Its
credential is the pairing token. The bot writes the pairing token
beside its store in the owner-private directory. Nothing passes the
token to the Claude subprocess.

**Notifier webhooks:** The Slack incoming-webhook file
(`slack_webhooks.json`) lives in the owner-private directory, where
ea-bot cannot read it, so the model cannot post to a channel with it. An
owner process reads only that copy (with the owner checks). A process
that is not the owner's reads the copy in `~/.ea/config`, where one is
left. On the web chat, the notifier writes the
owner-private store from an owner process, so there is no equivalent
file.

**Dashboard marker:** The phone dashboard's chat bar posts the owner's
text as the bot with a marker. The bot dispatches that text as if the
owner typed it. The bot accepts the marker only on a message whose
author is the bot's own user id. A marker typed by anyone else is
treated as plain text.

**Subprocess token restriction:** The Claude subprocess does NOT receive
`SLACK_BOT_TOKEN` in its environment. Only `EA_SLACK_CHANNEL_ID` (a
non-sensitive public identifier) is passed through.

**MCP tool scoping:** The Claude subprocess only has access to
`slack_read_channel`, `slack_read_thread`, and `slack_read_user_profile`.
Broad search tools (`slack_search_public_and_private`,
`slack_search_channels`, `slack_search_users`) are removed from the
allowed tools list.

**Channel privacy validation:** On Slack, the bot checks on startup that
the EA channel is private. It refuses to start on a public channel. The
web chat has no other members: its only users are the owner and the
bot. A registered project or session room is served only when the owner room
record names it, it is private, and its members are the owner and the bot.

**Explicit owner verification:** On Slack, button presses are checked
against the owner id in the owner-private `chat.json`
(`slack.owner_user_id`; "Chat settings come from the owner"). Without
it, the bot logs an error at startup and refuses every press. There is no
first-click owner assignment. A refused click also gets a visible reply
in the conversation that holds the card (at most one a minute there),
which names the setting to fix. On the web chat, a request is the
owner's only when it carries the owner's credential (Web chat, above).

---

## File Reference

| File | Security role |
|------|-------------|
| `scripts/install/setup-ea-user.sh` | Creates `ea-bot` user, `ea` group, file permissions |
| `ea-chat-bot.py`, `preprocessor/chatbot/` | Button handlers, token issuance, user verification |
| `preprocessor/chat/` | Chat frontends; the owner check on Slack; the card registry |
| `botcore/botcore/chat/web_frontend.py` | Web chat: serves only the owner-private block and files; Host, Sec-Fetch-Site and Origin checks; the login header only on tailscaled's connection, still up after the lookup (Web chat, above) |
| `botcore/botcore/chat/tailnet_source.py` | Web chat: the login header only from tailscaled 1.98 or newer on a TUN device, for a request whose forwarded source is another device of the tailnet; the node's addresses and the daemon's version from `tailscale status` run as the owner (Web chat, above) |
| `botcore/botcore/chat/mac_peer.py` | On macOS, the client socket's record from the kernel's TCP socket list (its creator's uid and the process that last used it), that process checked as Tailscale's root daemon at each request (path, uid, the standalone app's signature) (Web chat, above) |
| `/home/<you>/.ea-private/` | owner-only `0700`: card registry, the web chat's store, button stores, Slack webhook file |
| `preprocessor/graph_actions.py` | CLI-level token validation (defense layer 1) |
| `preprocessor/graph_client.py` | Library-level token validation (defense layer 2) |
| `preprocessor/mail_mediation.py` | ea-bot shim: forward SAFE verbs, refuse GATED (Layer 5) |
| `preprocessor/mail_mediator.py` | owner-side service: holds tokens, re-validates, executes SAFE verbs |
| `preprocessor/graph_gate.py` | The Graph gate (optional): the one process that holds the Microsoft sign-in, as its own user from a root-owned tree; checks each request against `graph_gate_policy.py`, logs every write, limits sends (docs/security-model.md, Layer 6) |
| `preprocessor/graph_gate_policy.py` | The gate's list as a pure function: allow, check one fact, confirm, deny |
| `preprocessor/graph_gate_passkey.py` | The check of the owner's passkey signature for a send (WebAuthn, ES256), pure |
| `preprocessor/graph_gate_signin.py` | The gate's own sign-in from the chat, off unless root turns it on: the link (PKCE, loopback redirect, Microsoft's login host, the gate's account), the claim of a pasted address, the code trade and the account check, inside the gate (Layer 6, "A sign-in from the chat") |
| `preprocessor/gate_passkey_page.py` | Settings, Passkey for Send: keeps a new passkey as a request for the root step; the drafts a tap on Send stands for |
| `preprocessor/graph_gate_client.py` | The owner's side: `graph_client` sends its requests to the gate and holds no token |
| `preprocessor/outlook_signin.py` | Outlook signs in again from the chat: begun only by the owner's tap (a token minted at the tap), the code traded owner side, the cache saved only for the account it held ("Outlook sign-in from the chat", above); where the Graph gate holds the sign-in and root turned its chat sign-in on, the gate's token, link and trade, relayed |
| `preprocessor/claude_login.py` | Claude Code's sign-ins: whether each account has one and when it ends, `claude auth login` run for the chat as the account that needs it, the check of the new login before a refused token is taken away, and the owner-side record of when a run of each account was last turned away and when that login ends (times, no text) |
| `preprocessor/hosted_signin.py` | Codex and Claude sign in again from the chat: begun only by the owner's tap (a token minted at the tap), for Codex and the owner's own Claude the program is one the assistant cannot change, the assistant's own Claude sign-in runs the assistant's copy ("The program, and what is left", above), the login written as the account it is for ("AI sign-in from the chat", above) |
| `preprocessor/signin_addresses.py` | A pasted sign-in address (Google's or Outlook's, with or without its scheme): found, its code left out of every reader that hands chat text on, and the warning for one no link of the bot's made |
| `preprocessor/plugin_cards.py` | plugin card click tokens: minted owner-private on a mediated install; a resident executor's check is the mediated SAFE verb `plugin_cards consume-token`, so no token file the resident writes counts |
| `deploy/enable-mail-mediation.sh` | Installs/arms mediation; `--status` / `--rollback` (the tokens stay owner-only either way) |
| `deploy/pin-auth-dir.sh` | Linux: `~ea-bot/.ea` and `~ea-bot/.ea/auth` each bound onto itself, so the resident cannot rename either; `--status` / `--rollback` / `--print` |
| `deploy/tree-custody.sh` | The root installers' rules for ea-bot space: auth/ goes to the owner before anything else and only when the owner or root owns it already, an entry the owner does not own (or a file with other names) is quarantined, never chowned, mode fixes run as ea-bot, ownership is handed over only in a tree moved in that run |
| `preprocessor/deck_serve.py` | Deck route tool: mediated `serve`/`off`/`status`, and `read` (a fixed set of tailscale reads run owner-side, the status reads without the peer list); owner-side validation (slug, EA port range, ea-bot-owned listener, no takeover, no Funnel) |
| `preprocessor/doc_review.py` | Working docs as GitHub pull requests, run as ea-bot in its own clone with the fine-grained token of the EA's own GitHub account. Not mediated: the token is the boundary (one repo in a private GitHub org of the owner's, Contents and Pull requests read/write; it cannot create, delete or reconfigure a repo, add a collaborator, or reach any other private repo). The org gives members no base access and no repo creation. Branch protection needs a paid plan, so the token can push to `main` or merge; the guide forbids it and the daily `/home` backup keeps the clone. `purge` deletes only a `.md` under `~/.ea/docs` after a matching read-back |
| `deploy/install-overleaf-token.sh`, `preprocessor/overleaf_tools.py` | Overleaf git access, run as ea-bot from its clones through `overleaf_tools.py` (the lane has no raw git) with a token minted on the EA's own Overleaf account (`~/.config/overleaf/token`, read by a `get`-only credential helper beside it). Not mediated: the token is the boundary, and the boundary is the collaborator list in Overleaf, which only the owner edits (Editor to write, Viewer to read; a project the EA is not invited to answers "Authentication failed"). The owner's own account-wide token never enters ea-bot space. Overleaf keeps full history, so a push is reversible by the owner, and git's stock `store` helper is kept away from this host because it erases the credential after any failed login. The tool runs git through `safe_git.py` (system and global config, hooks and attributes off; a clone whose `.git/config` holds anything outside a short allowlist, with no filters, drivers, includes, URL rewrites or proxies, is refused), sends the token only to `git.overleaf.com`, and never forces a push. `push` runs only from the bot after the owner clicks the card (publish_gate.py), with a token bound to the project id as well as the commit and base |
| `scripts/deck-bin/tailscale` | PATH shim for the owner's deck scripts under ea-bot: the reads become `deck_serve.py read` and the two route writes deck_serve calls, so ea-bot never uses tailscaled's local API itself; everything else refused |
| `scripts/deck-bin/curl` | PATH shim for the same scripts: the deck check `https://<node>/<slug>/` becomes the deck's loopback port once the mediated `deck_serve.py status` shows the route is the resident's; every other call is the real curl |
| `deploy/enable-deck-builder.sh` | Read-only mounts of the owner's presentations under `/srv/ea`, linger for ea-bot, mediator restart; `--status` / `--rollback` |
| `preprocessor/scheduled_sends.py` | HMAC approval credential for deferred sends (over draft id, time and content fingerprint); fail-closed verification in the `*/5` cron |
| `preprocessor/draft_fingerprint.py` | The content fingerprint a send approval is bound to (recipients, subject, body, attachments), Outlook and Gmail |
| `preprocessor/fetch_url.py` | SSRF policy on the only outbound-network primitive, the browser's requests included; JSONL audit log |
| `preprocessor/url_host.py` | The one reading of a URL's host for every check and connection; refuses a URL that does not name one plain host |
| `preprocessor/publish_gate.py` | The publish card for `site_tools.py publish` and `overleaf_tools.py push`: the staged request, the diff scan, the token bound to target, commit and base, and the project id for Overleaf (plugin_cards' store), and the resident runs of `preview` and the gated verb |
| `preprocessor/safe_git.py` | The one git runner of `site_tools.py`, `doc_review.py` and `overleaf_tools.py`: no system or global config, attributes from the empty tree, overrides for the keys that name a program or a diff prefix, a clone refused for any `.git/config` key outside the allowlist or an `info/attributes` or `info/grafts` file; the review diff flags |
| `preprocessor/web_tool_log.py` | Owner-private record of the model's `WebFetch` URLs and `WebSearch` queries, written from the stream-json the bot and the cron pipe parse; read by the daily outbound review |
| `preprocessor/rate_limits.py` | Owner-private `claude-rate-limits.json`: the plan's usage windows from each run's `rate_limit_event`, written only by an owner process from the stream-json it parses; window names and statuses must be plain tokens and percentages numbers, so the footer it feeds carries no text from the run |
| `preprocessor/turn_usage.py` | A reply's usage line from the plan of the provider that ran the turn; Codex's windows from the owner-private `codex-ghost/limits.json` that `codex_harness.limits` writes from `codex app-server` run as the resident: percentages and reset times as numbers, the plan's name only as a plain token, so a reply carries no text of the reading |
| `deploy/enable-resident-netpolicy.sh` | ea-bot's per-user nftables policy (table `inet ea_resident`, unit `ea-resident-netpolicy.service`): this host and local networks refused, internet open; `--status` / `--rollback` / `--print` |
| `preprocessor/resident_netpolicy.py` | Renders that ruleset (and its pf form for macOS) with each range and allowlist entry's reason; the probes the boundary audit runs as ea-bot |
| `deploy/macos/resident-netpolicy.sh`, `deploy/macos/resident-netpolicy-load.sh` | The macOS form: pf rules in the anchor `com.apple/250.ea-resident`, loaded by the root LaunchDaemon `org.ea-system.ea-resident-netpolicy` at boot and every five minutes, with a fallback that refuses every local range |
| `scripts/disallowed-tools.txt` | The deny list every Claude invocation loads (Layer 2) |
| `~/.ea-private/pending-confirmations.json` | One-time token store (30-minute life), in the bot's own process; in `~/.ea/state` only on an install without mail mediation (Layer 3) |
| `preprocessor/draft_lock.py` | One owner-side lock per draft, held by a send from its last read to the send and by the mediator around every draft-changing verb |
| `preprocessor/pdf_child.py`, `preprocessor/pdf_fallback.py` | A sender's PDF read for an owner process: the level chosen once by a probe; the sandboxed child (Landlock and seccomp, or sandbox-exec); the separated `pdftotext` child; `--check` prints the level ("Mail attachments") |
| `preprocessor/mediator_guard.py` | Read-only, as the owner: whether the running mediator's guard on owner files holds; the audit and the doctor show the verdict |
| `preprocessor/plugin_env.py` | Runs a scheduled plugin's commands as the resident with the secrets its accepted manifest declares; the deny list of names never loaded |
| `preprocessor/google_signin.py` | Google sign-ins from the chat: PKCE, the link claimed before the code is traded |
| `scripts/update.py`, `preprocessor/release_packages.py` | The updater: signed tags against the pinned key, the pinned package install, the health gate and the rollback (docs/updates.md) |
| `~/.ea/auth/scheduled-send-hmac.key` | owner-only `0600` signing key for deferred sends |
| `~/.ea/logs/fetch-url.log` | Per-fetch JSONL audit trail (URL, resolved IP, outcome) |
| `~/.ea/config/autonomy-tiers.json` | The EA's copy of the per-action autonomy tiers; the owner's own copy is `<private_dir>/autonomy-tiers.json`, and an edit here is overwritten |
