```text
==========================================================================================

ooooooooooooo       .o.         .oooooo.   ooooo ooooooooooooo oooooo     oooo  .oooooo..o
8'   888   `8      .888.       d8P'  `Y8b  `888' 8'   888   `8  `888.     .8'  d8P'    `Y8
     888          .8"888.     888           888       888        `888.   .8'   Y88bo.
     888         .8' `888.    888           888       888         `888. .8'     `"Y8888o.
     888        .88ooo8888.   888           888       888          `888.8'          `"Y88b
     888       .8'     `888.  `88b    ooo   888       888           `888'      oo     .d8P
    o888o     o88o     o8888o  `Y8bood8P'  o888o     o888o           `8'       8""88888P'

==========================================================================================
                                   sine ira et studio
```

**The short tour is at [arpg.github.io/tacitus](https://arpg.github.io/tacitus/).** This README is the long one.

**Tacitus** is an executive assistant that you run yourself. Its
assistant, the EA, reads your mail, keeps a ledger of what you owe to
whom, drafts replies in your voice and finds meeting times across all
your calendars. You work with it in a private chat, from your desk or
your phone. It is built on [Claude Code](https://claude.ai/claude-code)
or [Codex](https://openai.com/codex/): the model reads and writes, and
plain Python does the rest.

The EA prepares and you decide. It cannot send an email, invite anyone
to a meeting, or move or delete an event until you tap the button on its
card. The check behind that tap is code that runs under your account.
The model runs as a separate Unix user that holds no mail token and no
chat credential, and it cannot change the code it runs.

Tacitus runs on one always-on Linux or macOS machine that you or your
department control. It works on one mail account, in Outlook (Microsoft
365) or Gmail: setup lists the accounts the machine already knows, and
you pick yours. Outlook needs an app registration with delegated
permissions ([docs/it-request.md](docs/it-request.md) lists them for an
IT group); Gmail needs a Google OAuth app of your own
([docs/SETUP.md](docs/SETUP.md#gmail-with-no-microsoft-account)). It also
needs a Claude or ChatGPT subscription, and Tailscale to reach the chat
from a phone. Tacitus runs no service that holds your data: the tokens,
the ledger and the chat history stay on that machine. The code is free
software under the AGPL, and every gate this page names is in this
repository.

## How you talk to it

You write to it from your phone as you would to a colleague: "Reply to
Nico and say Tuesday works." "Find a time with Ari and Oakley next
week." "That's done." "Open a channel for the field-trial proposal."

The chat is the web chat that the bot serves itself, with no chat server
to run. The bot keeps the conversation in a file on your machine and
serves it to your browser over your tailnet. On a phone, add it to the
Home Screen: it is a progressive web app (PWA), so it opens full screen
like an app, and a new card, a message in your DM or an alert arrives as
a notification while the app is closed.

<img src="docs/figures/webchat-phone.png" alt="The web chat on a phone: a draft reply on a card with its Send button" width="300">

The `ea` channel holds the conversations, one thread each. Your DM holds
every confirmation card. In the collaborator mode each big project also
gets a room of its own.

| You say | The EA does |
|---|---|
| "reply to Nico and say Tuesday works" | Drafts in your voice; a card with Send / Edit / No reply needed / Cancel comes under the reply and on Home (your DM on Slack) |
| "that's done" / "snooze the vendor thread until Wednesday" | Closes or snoozes the ledger item and archives the mail |
| "find a time with Ari and Oakley next week" | Runs the solver over every calendar, proposes times, stages the invite behind a Create button |
| "fill the When2Meet in that email" | Reads the poll, shows the conflicts, fills it when you say so |
| "open a channel for the field-trial proposal" | Creates the project room and posts the project's context (collaborator mode) |
| "never show me DOE PAMS notices" | Records the rule in your words; every later briefing obeys it |

Off the tailnet, a phone reaches the web chat through a relay that sees
only ciphertext ([docs/webchat-relay.md](docs/webchat-relay.md)). Slack
also works if you accept that Slack stores the conversation, and the web
chat can run beside it: each post appears in both, and you answer in
either. New chat features land in the web chat; Slack keeps working as
it is. [docs/INSTALL.md](docs/INSTALL.md#choosing-a-chat-platform)
compares the two.

### The web chat without Tailscale

Tailscale is the short path to the web chat, not the only one. Three
ways need none:

- **On the machine that runs the bot.** Open
  `http://127.0.0.1:8470/chat/` (the `port` and `base_path` of the `web`
  block) and paste the pairing token from `webchat-pair.token` in your
  private directory. Nothing leaves the machine.
- **A phone, through a relay.** Create the relay key with
  `python3 scripts/webchat-relay.py init --key-file ~/.ea-private/webchat-relay.json --relay-url https://<relay>`,
  add the `relay` block it prints to the `web` block of
  `~/.ea-private/chat.json`, and restart the bot. In the chat on the
  bot's machine, open Settings, then Devices, then "Phone not on your
  network", and scan the code with the phone. Tap Approve only when the
  phone and the chat show the same six digits. Then add the app to the
  phone's home screen.
- **A computer you cannot install on.** This also needs the relay. On
  a device that is already signed in, open Settings, then Devices, then "A computer". Open the
  address it shows on the computer, type the code, and approve it from
  the first device when the six digits match.

What to know before you choose one:

- The relay passes sealed frames and sees no text. A phone or computer
  paired this way runs the app from the relay's or the hosted site's
  copy, so you trust that copy when you pair and at each update of the
  app.
- Send and Create buttons are off on a device paired through the relay
  until you allow them for that device.
- Never send a pairing link or code through chat or mail: whoever opens
  it first gets the pairing.
- The hosted relay is not open yet. Until it is, run the relay
  yourself on a hostname of its own (`relay/install.sh --with-app`).

The steps in full, and what a relay can and cannot do, are in
[docs/webchat-relay.md](docs/webchat-relay.md#owner-steps) and
[docs/INSTALL.md](docs/INSTALL.md#use-tacitus-on-your-other-devices).

## Install

1. Send [docs/it-request.md](docs/it-request.md) to your IT group for the Outlook app registration. This is usually the longest wait.
2. On the machine, run `git clone https://github.com/arpg/tacitus.git ea-system && cd ea-system && ./install.sh`, or `curl -fsSL https://raw.githubusercontent.com/arpg/tacitus/main/install.sh | bash` from anywhere. `./install.sh --check` only lists what is missing.
3. The assistant works with Claude (a Claude Pro or Max plan), with Codex (a ChatGPT plan) or with both. The installer sees what you have, asks only when it cannot tell, and [says what differs](docs/SETUP.md#claude-or-codex). Then it opens setup: you answer the questions on a page on your phone or laptop, one screen per topic.
4. Setup runs the rest. It stops only for a step that needs your password, a browser sign-in or your phone: [seven steps](docs/INSTALL.md#your-steps) for the full install with the web chat on Linux, one of them a single command with your password.
5. Setup is done when the health check, `python3 scripts/ea-doctor.py`, reports no FAIL.

[docs/INSTALL.md](docs/INSTALL.md) walks through the install, upgrades
and removal. [docs/SETUP.md](docs/SETUP.md) is the reference behind each
step. To run in containers, read [docs/docker.md](docs/docker.md).

Setup asks first which mode you want. `assistant` is the default. Take
`reviewer` if you want no chat at all: it is the quickest install, about
an hour once IT has registered the app. You can change the mode later.

| Mode | What you get |
|---|---|
| `reviewer` | No chat. Triage, the ledger, drafts in your voice left in your mailbox, meeting times proposed in the report (no holds or events: nothing places one without the chat buttons). Reports land in `~/.ea/state/reports/<agent>-latest.md` on the schedule you pick (weekdays, every day, or only when you run one), with a phone push if you want one. You send drafts from Outlook yourself. `"drafting": false` in `ea-config.json` turns the drafts off. |
| `assistant` (default) | One chat on your phone: the web chat (or Slack): Home with the Send and Create cards (your DM on Slack) and the conversation beside it, scheduling and digests, plugins. No project rooms. |
| `collaborator` | The assistant, plus a room for each big project. |

## What stays on your machine

Your mail stays with your mail provider. Tacitus keeps its own copy of
your work on your machine: the ledger, the project store, your rules,
the chat history and the tokens that open your mailbox. No Tacitus
service holds any of it. With the web chat, three things leave the
machine besides the calls to your mail and calendar provider:

- **Model calls.** Claude or Codex sees the text that a task needs. With
  a model you host and the mail gate on ([docs/llm-lanes.md](docs/llm-lanes.md)),
  that model reads the mail first, the hosted model works from its
  summaries, and a keep list holds the senders you name away from the
  hosted model, except in a chat message you type, unless `chat_reads`
  is `off`. With no model of your own, you can still say in chat whose
  mail stays private; the hosted model then does not read that mail.
- **Notifications.** Each one is encrypted to your browser and goes
  through your browser's push service (Google, Apple, Mozilla or
  Microsoft), which cannot read it. A card's notification shows only the
  card's title, never its fields or body; a message in your DM shows its
  first line.
- **Relay frames.** Off the tailnet, the phone and the bot seal each
  request and answer end to end. The relay passes ciphertext and sees
  only the install id, the kind and size of each frame, and the timing.
  A phone paired on your tailnet runs app code that the relay never
  serves.

The hosted relay is the only paid part of Tacitus, and it is not open
yet. You can run the same relay yourself. All of the code, the relay
included, stays under the AGPL.

## What a day looks like

- **A briefing waits when you wake up.** The EA reads the night's mail
  at 4 AM and holds the post until morning: what needs you today, which
  replies it has drafted, and which threads have waited too long.
- **Routine replies are already written**, in the voice you use with
  each person, each one on a card that you approve with one tap.
- **Scheduling is a sentence.** The EA reads Outlook and every Google
  calendar you name and applies your rules (working hours, lunch,
  no-meeting days, who gets priority). A constraint solver (OR-tools
  CP-SAT) finds the times on your real calendars; the model never works
  out free slots from its context. The same solver fills scheduling
  polls on When2Meet, WhenIsGood, Doodle, Framadate and Timeful.
- **Obligations close themselves.** When you reply, accept an invite or
  archive a thread, the matching ledger item closes. When you have to
  tell the EA that something is done, it logs that as a defect to fix.
- **Each project gets a room** (collaborator mode) with a specialist
  session that already knows the project's people, mail and decisions.

## Why you can trust it with your inbox

An assistant that can act on your mail is useful only if you can be
sure that it does not act as you. Code and the operating system enforce
this limit. By design, we take the position that the model is not
trustworthy, and we verify its output as we would that of a capable
human assistant.

- **Nothing leaves without your approval.** Sending mail, creating or
  moving an event, and deleting anything each need a one-time token. The
  chat bot mints that token only when you press the button on its card.
  The model holds no chat credential, so it cannot press the button.
- **The model holds no keys.** The model runs as a separate Unix user,
  `ea-bot`. Your Outlook and Google tokens belong to you and it cannot
  read them. It reads mail and writes drafts through a mediator that
  runs as you and refuses to send without an action that only you can
  take.
- **The model cannot change its own rules.** The code it runs is
  read-only to it. A new release comes only as a tag signed with the
  project's key, which the updater checks before it installs anything;
  a release that does not come up healthy is switched back
  ([docs/updates.md](docs/updates.md)).
- **A hostile attachment stays contained.** A sender's PDF is read in a
  sandboxed process away from your mail sign-in, or by a separate
  limited reader, or not at all, and the status light says which.
- **The chat is yours alone.** The web chat counts a request as yours
  only with your Tailscale login from another device of your tailnet,
  the pairing token, or a device you paired and approved.
- **You can read all of it.** The gates are in this repository.
  [docs/security-model.md](docs/security-model.md) has the threat model,
  each protection with its limits, and what a prompt injection cannot
  do. [docs/security-owner-steps.md](docs/security-owner-steps.md) lists
  the few steps that are yours, such as the one root command after
  setup. To report a vulnerability, read [SECURITY.md](SECURITY.md).

```mermaid
sequenceDiagram
    autonumber
    participant You
    participant Chat as Chat (web chat or Slack)
    participant Bot as Bot (runs as you)
    participant LLM as Claude/Codex (ea-bot user)
    participant Mail as Mail mediator (runs as you)
    You->>Chat: "reply to Nico and say Tuesday works"
    Chat->>Bot: message event
    Bot->>LLM: dispatch into the thread's session
    LLM->>Mail: create-reply (a draft, seen by no one else)
    Mail-->>LLM: draft id
    LLM-->>Bot: reply text
    Bot->>Chat: card with To, Subject, Body and Send / Edit / Cancel
    You->>Chat: Send (one tap)
    Chat->>Bot: your action, on the bot's own connection
    Bot->>Bot: owner check, then a one-time token (single use, 30 minutes)
    Bot->>Mail: send-draft with the token
    Bot->>Chat: a status line replaces the card
```

The EA may undo only its own tentative holds without a button: an entry
on its own rules calendar, or an Outlook event it created as tentative,
tagged and without attendees.

## What it does

| Feature | Status | What it does |
|---|---|---|
| Triage and the obligations ledger | Stable | Reads the inbox before each briefing (morning, afternoon, weekly); in the assistant and collaborator modes it also checks new mail every 10 minutes during business hours. Finds what needs a reply and which threads were dropped, ranks them, and tracks each one until it closes. |
| Drafts in your voice | Stable | Learns from 90 days of your sent mail how you write to each person: greeting, closing, length, formality. The draft to your dean reads differently from the draft to your student. |
| The review card | Stable | One card per draft with Send, Edit, No reply needed and Cancel. The text you approve is the text that goes out. Send it from Outlook or Gmail instead, or delete it there, and the card settles by itself within about a minute. Outlook and Gmail share the flow. |
| Scheduling | Stable | An OR-tools solver over Outlook and your Google calendars. Your rules live as recurring events on a calendar you edit in your calendar app. Detects reschedule requests within minutes. Fills When2Meet, Doodle and similar polls after you see the conflicts. |
| Rooms and memory | Stable | One session per conversation and, in the collaborator mode, one specialist per project room. A project store holds people, filed mail and a decision journal. Rules you state in chat are stored in your words and applied wherever they fit. |
| Web chat | Stable | The bot's own chat, installed on your phone as an app, with notifications and a relay for off the tailnet. Runs alone or beside Slack. The chat that new features land in first. See [docs/webchat.md](docs/webchat.md). |
| Your other devices | Beta | With Tailscale, open the chat's address on the device. Without it, open Settings, then Devices, and tap A computer: type the code it shows at the hosted app on the computer, and approve the computer from your phone. See [docs/INSTALL.md](docs/INSTALL.md#use-tacitus-on-your-other-devices). |
| Plugins | Stable | Personal and institution features live in plugins with declared capabilities, outside the core. See [docs/plugins.md](docs/plugins.md). |
| Local model for mail | Beta | Reads and summarizes mail, writes drafts, and posts digests on a model you host. See [docs/llm-lanes.md](docs/llm-lanes.md). |
| Updates | Stable | An hourly job installs each signed release when nothing is running and switches back when the release is not healthy. No button, no command. See [docs/updates.md](docs/updates.md). |
| Letters of recommendation | Beta | Finds the matching letter in your files, uploads it to the portal, then reports. It matches by student name, so check that the letter fits the program. |
| Slide decks | Beta | Builds Slidev decks from your theme and serves them on your tailnet only, with a PDF. |

## How it works

```mermaid
flowchart TB
    subgraph chat["Your chat: the web chat the bot serves, or Slack"]
        direction LR
        ea["ea<br/>one thread per conversation"]
        rooms["ea-(project) rooms<br/>one specialist per room"]
        dm["DM<br/>every confirmation card"]
    end
    bot["chat bot (runs as you)<br/>routes each message to a Claude/Codex session,<br/>posts the cards, holds the chat credential"]
    sessions["Claude/Codex sessions, run as the sandboxed ea-bot user"]
    cron["cron lanes<br/>briefings, audits, intake, plugins"]
    pre["preprocessor (Python, no model calls)<br/>ledger, project store, closure pipeline,<br/>scheduling solver, style profiles, preferences"]
    med["mail mediator (runs as you)<br/>holds the tokens, refuses to send"]
    apis["Outlook (Microsoft Graph), Gmail, Google Calendar"]
    chat <--> bot
    bot <--> sessions
    cron --> sessions
    sessions --> pre
    pre --> med
    med --> apis
```

Most of the work is plain Python that spends no model tokens: reading
the inbox, merging calendars, solving for meeting times, and closing
ledger items from evidence. The model does the judgment: the briefing,
the reply, the conversation. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
covers prompt construction, data flow and the approval gates.

## Documentation

**Using it**
- [docs/INSTALL.md](docs/INSTALL.md): prepare, install, upgrade, uninstall
- [docs/SETUP.md](docs/SETUP.md): the reference behind every setup step and health check
- [docs/setup-web.md](docs/setup-web.md): the setup page in a browser
- [docs/webchat.md](docs/webchat.md): the web chat, its API and its notifications
- [docs/webchat-relay.md](docs/webchat-relay.md): the relay for a phone off the tailnet
- [docs/SCHEDULING.md](docs/SCHEDULING.md): the solver and your scheduling rules
- [docs/install-macos.md](docs/install-macos.md): the install on a Mac
- [docs/llm-lanes.md](docs/llm-lanes.md): running mail through a model you host
- [docs/updates.md](docs/updates.md): how an install updates itself
- [docs/RUNBOOK.md](docs/RUNBOOK.md): day-to-day operation and recovery

**Reviewing it**
- [docs/security-model.md](docs/security-model.md): threat model, each protection and its limits
- [docs/security-owner-steps.md](docs/security-owner-steps.md): the owner's steps, with how to verify and undo each
- [SECURITY.md](SECURITY.md): how to report a vulnerability
- [docs/mail-mediation-spec.md](docs/mail-mediation-spec.md): why the model holds no mail token
- [docs/it-request.md](docs/it-request.md): permissions, data flow and a security summary for your IT group

**Building on it**
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): rooms, prompts, data flow, approval gates
- [docs/llm-harness.md](docs/llm-harness.md): the resident session and how context is chosen
- [docs/plugins.md](docs/plugins.md): writing a plugin
- [docs/mcp.md](docs/mcp.md): the MCP server, for your other AI tools on the same machine
- [docs/EVAL.md](docs/EVAL.md): evaluation and quality tracking
- [CONTRIBUTING.md](CONTRIBUTING.md): the code layout, the tests, and how to make a change
- [CHANGELOG.md](CHANGELOG.md): what each release contains

## Status and support

This is research software from a university robotics lab, with one
maintainer, who built it in a moment of desperation in March 2026 and has
improved and run it ever since.
The mail is in Outlook or Gmail; an account that only a Mac's own Mail
app reads, such as iCloud, shows in setup's list but cannot be picked
yet. Linux is the primary platform. macOS is supported: the install,
the services, mail mediation with the mediator's sandbox and the
assistant's network limit work there, and the update job is in place.
[docs/dev/macos-parity.md](docs/dev/macos-parity.md) lists every
difference; the main ones are that a Mac cannot pin
the token folder or hide other processes from the assistant's account,
and takes no Tailscale sign-in in the web chat (each browser pairs once
with the token). Windows (WSL2 is untested) and a hosted service are out
of scope until someone contributes them. Expect rough edges in the install.

- A question or help with an install: [Discussions](https://github.com/arpg/tacitus/discussions).
- A bug: [an issue](https://github.com/arpg/tacitus/issues/new/choose),
  with the output of `python3 scripts/ea-doctor.py --share` (it masks
  your addresses and account names).
- A feature: an Ideas discussion first. A capability for one person,
  one institution or one service is a [plugin](docs/plugins.md), which
  needs no change to the core.
- A vulnerability: a [private advisory](SECURITY.md), never a public issue.

Replies come within about a week ([SUPPORT.md](SUPPORT.md) has the
order of priority). Pull requests with tests move faster than issues.

## The name

*Tacitus* is Latin for silent. Cornelius Tacitus was the Roman historian
who wrote down what the people in power did, and he opened his Annals
with a promise to do it *sine ira et studio*, without anger or favour.
The assistant takes both from him. It works quietly, mostly at night, and
it keeps an exact record of what you owe to whom. It takes no side and no
action of its own: a Roman letter was the secretary's work until its
sender pressed a ring into the wax, and here your tap is that seal.

In the code the assistant is the EA, and that name runs through the
system: the `ea-bot` user, the `~/.ea` directory and the `ea` chat
channels.

## Your responsibility

Tacitus is not an ordinary program. Running it, you give an assistant
read access to your mailbox and calendars and let it draft mail in
your voice, stage calendar events, fill polls, upload letters and
publish sites as you. Every send and every event still waits for your
click, and the assistant cannot sign anything or move money, but it decides
what to draft, what to file and what to leave alone, and language
models make mistakes. What goes out under your name is yours: read
what you approve, keep your own eyes on the ledger, and do not run it
on an account whose mail you are not entitled to let a third party
read (a hosted model sees what the gate lets through; see
`docs/llm-lanes.md`). The authors do not review any install and have no
view into yours. The software comes with no warranty of any kind, as
the license below says in full; `/setup` shows this paragraph once and
records that you read it.

## License

Copyright (C) 2026 the authors listed in [AUTHORS](AUTHORS).

Tacitus is free software under the GNU Affero General Public License,
version 3 only (`AGPL-3.0-only`); see [LICENSE](LICENSE). You may use,
change and run it. If you offer a changed version as a network service,
you must publish your changes under the same license. The authors may
also offer Tacitus under other terms, so contributions come in under the
contributor license in [CONTRIBUTING.md](CONTRIBUTING.md).

Map data. The places table shipped with Tacitus
(`preprocessor/sky_places.bin`, built by `scripts/sky_places.py`) is made
from [Natural Earth](https://www.naturalearthdata.com/) populated places
and land (public domain) and from Beck, H.E., N.E. Zimmermann, T.R.
McVicar, N. Vergopolan, A. Berg and E.F. Wood, *Present and future
Köppen-Geiger climate classification maps at 1-km resolution*, Scientific
Data 5, 180214 (2018), under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); Tacitus keeps
only its 0.5 degree present-day map, reduced to desert and steppe. The
airports table (`preprocessor/sky_airports.tsv`, built by
`scripts/sky_airports.py`) is made from
[OurAirports](https://ourairports.com/data/) (public domain): the large
airports with scheduled flights, each with its code, its place and its
town.
