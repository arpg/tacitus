# Security policy

Tacitus reads your mail and calendars and drafts in your name. Its
design keeps the model from acting without your tap on a button. The
design is in [docs/security-model.md](docs/security-model.md): the
threat model, each protection and its limits, and what a prompt
injection cannot do. The steps an owner takes to keep the protections
in effect are in
[docs/security-owner-steps.md](docs/security-owner-steps.md).

## Reporting a vulnerability

Report privately through GitHub's private vulnerability reporting:
[open a security advisory](https://github.com/arpg/tacitus/security/advisories/new).
Only you and the repository's maintainers see it. Never open a public issue, a
discussion or a pull request for a vulnerability, and never post one in
a public chat.

The project has one maintainer. Expect a first reply within seven days.

## What to include

- The version: the `version` command in the chat, or
  `python3 /opt/ea-system/scripts/update.py status` on the computer.
- The platform: Linux (which distribution), macOS (which version) or
  Docker, and the chat front end (the web chat or Slack).
- Which protection the problem crosses. A report helps most when it
  names one of these:
  - a way to send mail, create, change or delete an event, or delete
    mail without your tap on the button;
  - a way for the assistant's account (`ea-bot`) to read your tokens,
    your private directory or your settings, or to change what your
    own processes run or trust;
  - a way for the text of a mail or an attachment to run code or act
    outside the reader that handles it;
  - a way for mail content to reach a hosted model when the mail gate
    keeps it back;
  - a way into the web chat without your Tailscale login or the pairing
    token;
  - a way to install a release, a package or a plugin that the
    signature, the pinned list or your accepted manifest does not cover.
- The steps that show the problem, with made-up names, addresses and
  mail text. Never send real mail content or a real token.
- What an attacker gains, and what they need first (an account on the
  computer, a mail you open, a device on your tailnet).

## What to expect

The maintainer confirms the report or asks for more detail, works on a
fix in the private advisory, and publishes the advisory once a release
carries the fix. Tell us in the report if you want to be credited.

## Supported versions

| Version | Fixes |
|---|---|
| The newest signed release (the `latest` channel) | Yes |
| The release the `stable` channel points to | Yes |
| Any older release | No: update |

A fix ships as a new signed release. An install on the `latest` or the
`stable` channel installs it by itself within the hour
([docs/updates.md](docs/updates.md)). An install with updates off
(`"channel": "off"` in `~/.ea-private/update.json`) must update by hand.
Some fixes also need a step from the owner, such as a root command; the
doctor names it, and
[docs/security-owner-steps.md](docs/security-owner-steps.md) lists each
one.

## What is not a vulnerability here

- The model writing a poor draft. You read each draft before you send
  it.
- A machine, chat server or token that its own configuration exposes,
  such as a pairing token posted in a public place.
- A limit that [docs/security-model.md](docs/security-model.md) states,
  for example what a process running as your own user can do.
- Claude Code's own behaviour, which belongs to Anthropic's program.
