# The Mac accounts probe

`scripts/dev/mac_accounts_probe.py` finds out what a Mac's own accounts let
Tacitus read: the accounts in System Settings > Internet Accounts
(Exchange, Google, iCloud), through Mail and Calendar, with no Microsoft or
Google app set up. Its report decides the design in
[issue #520](https://github.com/arpg/tacitus/issues/520) and checks the
assumptions in [macos-native-accounts.md](../macos-native-accounts.md).

**It has not run on a real Mac yet.** Its first run is its test. A line
that reads wrong, or a run that stops, is a useful finding: paste it.

## What it does and does not do

- It only reads. It does not send, move, flag, delete or mark read any
  message, and it does not create or change any event. It does not open
  Mail for you.
- It writes no file except its report, and only when you give `--out`.
- The report holds counts, yes/no answers, timings and the error texts
  macOS gives. It holds no address, no name, no subject, no message text,
  no calendar name and no event title. In an error text, an address shows
  as `x@<kind of domain>` (for example `x@edu`), an id as `<id>`, and your
  home folder as `/Users/<user>`.

## Before you run it

1. Open Mail and let it finish checking for new mail.
2. Open Terminal and go to your Tacitus checkout (`cd ~/ea-system`, or
   where you keep it). Run `git pull` to get the probe.
3. Python: a Tacitus Mac has it already. On a new Mac, the first
   `python3` asks to install the Command Line Tools; say yes and wait for
   it to finish. The probe needs no package beyond Python itself.

## The two commands

```bash
python3 scripts/dev/mac_accounts_probe.py --out ~/Desktop/mac-accounts-probe.txt
pbcopy < ~/Desktop/mac-accounts-probe.txt
```

The first runs the probe, shows the report and saves it on your Desktop.
The second copies the report, ready to paste.

A large inbox takes a while: the probe reads the date of every inbox
message, up to 20,000 per account, to find the newest ten. Several
minutes is normal.

Two more options, if you want them:

- `--show-samples` adds three samples per account and three events: each
  subject and title cut to its first three characters, each sender shown
  as `x@<kind of domain>`. Use it to check that the probe reads the right
  messages. The report without samples is the one to paste.
- `--only mail` or `--only calendar` runs one half.

## The prompts

The probe asks for two permissions, each one time. The prompts name the
app you run the probe in (Terminal, iTerm, ...), and the permission goes
to that app.

| Prompt | What "Allow" lets it do | If you click "Don't Allow" |
|---|---|---|
| "Terminal" would like full access to your Calendar | Read every calendar that Calendar shows. | The report says "denied", and the probe reads no calendar. |
| "Terminal" wants access to control "Mail" | Ask Mail for its accounts, mailboxes and messages. | The report shows error -1743, and the probe reads no mail. |

It does not ask for Contacts, Full Disk Access or control of Calendar.

If you answered a prompt before, it does not show again, and the report
says so. To see or change the permissions: System Settings > Privacy &
Security > Calendars, and > Automation. To take them back after the
probe, switch them off there, or run:

```bash
tccutil reset Calendar com.apple.Terminal
tccutil reset AppleEvents com.apple.Terminal
```

(For another app, use its bundle id in place of `com.apple.Terminal`.)

## What the report contains

Each line starts with a key, so a reply can name it.

| Key | What it answers |
|---|---|
| S1 | macOS version, build, processor, Python version |
| C1 to C3 | the Calendars permission: before, the request (which call, how long it took), after |
| C4 | the calendars, counted by kind of account (Exchange, Google, iCloud, On My Mac, subscribed), and how many are read-only |
| C5, C6 | how many events in one day and in 30 days, and how long each read took |
| C7 to C13 | for each kind of event field, on how many of the 30 days' events it is there: attendees and their answers, organizer, online meeting link (only which service: Teams, Zoom, Meet, Webex), free or busy, repeats, the ids |
| C14 | another person's free/busy: EventKit has no call for it |
| C15 | which calendar writes exist (not tried) |
| M1 to M4 | Mail running, and the Automation permission: before (asked with no prompt), the first request (how long it took), after |
| M5 | the accounts in Mail, counted by kind |
| M6 to M10, per account | the number of mailboxes and which standard ones exist (Sent, Drafts, Archive, Trash); the inbox's size; for the ten newest messages, which fields are there; which mail headers are there (by name only); whether a message can be found again by its Message-ID, and how long that took |
| M12 to M14 | the commands in Mail's scripting dictionary (none run), the fields of a message in it; draft creation, not tried |

"A prompt waited for a click" means the call took more than a second and
a half, which a prompt makes it do. macOS itself does not say whether it
showed a prompt.

## Pasting it into issue #520

1. Read the report first. Nothing in it should be personal; if a line
   looks personal, take it out and say that you did.
2. Open [issue #520](https://github.com/arpg/tacitus/issues/520) and add
   a comment.
3. Type three backticks and `text` on the first line, paste the report,
   and type three backticks on the last line:

   ````
   ```text
   Tacitus Mac accounts probe v1, ...
   ...
   ```
   ````

If the probe itself stops with a Python error, paste the last ten lines
of what it printed.

## The scripts alone

The probe's macOS calls are two JavaScript for Automation scripts in
`scripts/dev/mac_accounts_probe_jxa/`, run by `osascript`, which every Mac
has. Each also runs alone and prints its answer as JSON, with no personal
content:

```bash
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/calendar.js '{"step": "request"}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/calendar.js '{"step": "read"}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/mail.js '{"step": "status"}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/mail.js '{"step": "read"}'
```
