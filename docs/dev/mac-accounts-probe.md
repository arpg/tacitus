# The Mac accounts probe

`scripts/dev/mac_accounts_probe` finds out what a Mac's own accounts let
Tacitus read: the accounts in System Settings > Internet Accounts
(Exchange, Google, iCloud), through Mail and Calendar, with no Microsoft or
Google app set up. Its report decides the design in
[issue #520](https://github.com/arpg/tacitus/issues/520) and checks the
assumptions in [macos-native-accounts.md](../macos-native-accounts.md)
("Design for the native backend" there lists the questions that wait for
it).

**Its checks are against a made-up Mac; no report from a real account is
on the issue yet.** A line that reads wrong, or a run that stops, is a
useful finding: paste it.

## What it does and does not do

- It only reads. It does not send, move, flag, delete or mark read any
  message, and it does not create or change any event. After its reads it
  reads each message's read state again and prints that nothing changed
  it (line M16).
- It reads message headers, not message texts. `--read-bodies` adds the
  text and the raw source of the ten messages; without it neither is read.
- It does not open Mail unless you agree: it asks in the terminal ("Open
  Mail now? [y/N]"), or you give `--open-mail`. With no answer it leaves
  Mail closed and reads no mail. Mail, once open, checks for new mail as it
  always does; the probe leaves it open.
- It writes no file except its report, and only when you give `--out`.
  That file is readable by you alone, and the probe does not write through
  a symbolic link at that name.
- The report holds counts, yes/no answers, timings, the error texts macOS
  gives, one row per message and one row per event of today. An address
  shows as `x@<kind of domain>` (for example `x@edu`), a subject as its
  length, a calendar as its number. It holds no address, name, subject,
  message text, calendar name or event title.
- **The report holds no clock time finer than the hour.** Each message
  row has the date and the hour the mail arrived in (`2026-01-31T09Z`).
  Each row for an event of today has its length in minutes and how many
  minutes it starts after the day's first timed event; an all-day event,
  one that starts at midnight and one that lasts a day or longer have
  their length only. Take those rows (M15, C5) out before you paste if
  you do not want that public either.
- In an error text from macOS an address shows as `x@<kind of domain>`, an
  id as `<id>` and your home folder as `/Users/<user>`. Nothing else in an
  error text is masked, so read those lines for a name before you paste.

## Before you run it

1. Open Mail and let it finish checking for new mail.
2. Open **Terminal** on the Mac itself (not an SSH session; see "Over SSH")
   and go to your Tacitus checkout (`cd ~/ea-system`, or where you keep
   it). Run `git pull` to get the probe.
3. Python: a Tacitus Mac has it already. On a Mac with none, the entry
   says so and names the one command that installs Apple's Command Line
   Tools; it never starts that install itself. The probe needs no package
   beyond Python itself.

## The two commands

```bash
scripts/dev/mac_accounts_probe --out ~/Desktop/mac-accounts-probe.txt
pbcopy < ~/Desktop/mac-accounts-probe.txt
```

The first runs the probe, shows the report and saves it on your Desktop.
The second copies the report, ready to paste.

A large inbox takes a while: the probe reads the date of every inbox
message, up to 20,000 per account, to find the newest ten. Several
minutes is normal. `--account 2` reads the mailboxes and messages of
account 2 alone (the numbers are in the report's `account N` lines) and
only lists the others.

More options, if you want them:

| Option | What it does |
|---|---|
| `--account N` | Reads one Mail account; the others are listed with their kind and masked address. |
| `--only mail`, `--only calendar` | Runs one half. |
| `--read-bodies` | Also reads the text and raw source of the ten messages, and times it. |
| `--open-mail` | Opens Mail when it is not running, without asking. |
| `--no-prompts` | Raises no macOS prompt: reads only what you allowed before. |
| `--allow-prompts` | In an SSH session, lets macOS raise its prompts on the Mac's screen. |
| `--show-samples` | Adds three samples per account and three events: each subject and title cut to its first three characters. |
| `--show-personal` | Shows the real names, addresses, subjects and titles, and each mail's and each event's time to the minute, for your own screen. The report's second line then says DO NOT PASTE THIS REPORT. Use it to check that the probe reads the right things. |

## The prompts

The probe asks for two permissions, each one time. The prompts name the
app you run the probe in (Terminal, iTerm, ...), and the permission goes
to that app, not to the probe: afterwards every script run in that app
may read your calendars and control Mail, until you take the permission
back. Lines P1 to P5 of the report say which app that is, whether a
prompt showed in this run, and how to take the permissions back.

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

(For another app, use its bundle id, which line P5 prints.)

## Over SSH

A prompt cannot be answered through SSH: it shows on the Mac's screen,
names the SSH server's helper (`sshd-keygen-wrapper`), and waits. With
nobody logged in at the screen a request waits its full time (two minutes
for Calendars) and comes back with no answer. So in an SSH session the
probe raises no prompt and reads only what was allowed before. It sends
Mail nothing unless macOS says outright that the permission is allowed: a
permission never answered, any other answer, and a check that fails all
mean no mail is read, and line M3 says which. With nothing allowed it
finishes in under a second.

When you are logged in at the Mac's screen as the same user (at the Mac,
or over Screen Sharing), one command does the whole run from SSH:

```bash
scripts/dev/mac_accounts_probe --via-terminal
```

It asks Terminal on the Mac's screen to run the probe, so the prompts
name Terminal and you answer them there; the report comes back to the SSH
session. The report passes through a private temporary folder, which the
command removes when it ends. It takes the options above except `--out`.
With nobody logged in at the screen it stops and says so, and when the
run in Terminal leaves no report it ends with an error.

## What the report contains

Each line starts with a key, so a reply can name it.

| Key | What it answers |
|---|---|
| S1 | macOS version, build, processor, Python version |
| P1 to P3 | where the run started (an app, or SSH), who is logged in at the screen, whether this run may raise a prompt |
| C1 to C3 | the Calendars permission: before, the request (which call, how long it took), after |
| C4 | the calendars, counted by kind of account (Exchange, Google, iCloud, On My Mac, subscribed), and how many are read-only; one `C4 sN` row per calendar account with its kind and its masked name |
| C5, C6 | how many events in one day and in 30 days, and how long each read took; one `C5 #N` row per event of today: how many minutes it lasts, how many minutes after the day's first timed event it starts (none for an all-day event, one that starts at midnight or one that lasts a day or longer), whether attendees and an organizer are there, the calendar by number |
| C7 to C13 | for each kind of event field, on how many of the 30 days' events it is there: attendees and their answers, organizer, online meeting link (only which service: Teams, Zoom, Meet, Webex), free or busy, repeats, the ids |
| C14 | another person's free/busy: EventKit has no call for it |
| C15 | which calendar writes exist (not tried) |
| M1 to M4 | Mail running (and whether the probe opened it), and the Automation permission: before (asked with no prompt), the first request (how long it took), after |
| M5 | the accounts in Mail, counted by kind; one `account N` line each with its kind and its own addresses, masked |
| M6 to M10, per account | the number of mailboxes and which standard ones exist (Sent, Drafts, Archive, Trash); the inbox's size; for the ten newest messages, which fields are there; whether a message has a conversation or thread id; which mail headers are there (by name only); whether a message can be found again by its Message-ID, and how long that took |
| M15, per message | the date and the hour it arrived in, masked sender, the subject's length, whether it has a Message-ID, References, In-Reply-To and Thread-Index, its read state, its mailbox |
| M16 | the read state of those messages after the probe's reads: unchanged on how many |
| M12 to M14 | the commands in Mail's scripting dictionary (none run), the fields of a message in it; draft creation, not tried. `sdef` reads the dictionary and needs Xcode; with only the Command Line Tools the probe reads the dictionary file inside Mail's bundle, and M12 says so. It then lists every command of a standard dictionary file that Mail's file includes, also where the include names only a part of that file |
| P4, P5 | which prompts this run raised, the app that holds the permissions, how to take them back |

"A prompt waited for a click" means the call took more than a second and
a half, which a prompt makes it do. macOS itself does not say whether it
showed a prompt.

## Pasting it into issue #520

1. Read the report first. Apart from the hours in the M15 rows and the
   lengths in the C5 rows, nothing in it should be personal; if a line looks personal, take it
   out and say that you did. Never paste a report
   made with `--show-personal`.
2. Open [issue #520](https://github.com/arpg/tacitus/issues/520) and add
   a comment.
3. Type three backticks and `text` on the first line, paste the report,
   and type three backticks on the last line:

   ````
   ```text
   Tacitus Mac accounts probe v3, ...
   ...
   ```
   ````
4. Add one line: which kinds of account the Mac has (for example "one
   Exchange work account, one iCloud"), and the exact words of each prompt
   macOS showed.

If the probe itself stops with a Python error, paste the last ten lines
of what it printed.

## How it is built

The entry `scripts/dev/mac_accounts_probe` is a shell script: it finds a
Python 3 without making macOS raise an install dialog, and it does the
hand-over to Terminal. `mac_accounts_probe.py` builds the report and is
the only part that starts a program: `osascript`, `sdef`, `sw_vers`, and
`open` with one fixed argument list (Mail, in the background). The macOS
calls are two JavaScript for Automation scripts in
`scripts/dev/mac_accounts_probe_jxa/`, run by `osascript`, which every Mac
has: Mail through its scripting dictionary, EventKit through the
Objective-C bridge. The bridge loads EventKit and CoreServices with only
the Command Line Tools installed (no Xcode), so the probe needs no
compiled helper. Python holds the report because the
masking and the report are then tested on every machine
(`tests/test_mac_accounts_probe.py`, against a made-up Mac).

Each script also runs alone and prints its answer as JSON, with no
personal content:

```bash
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/calendar.js '{"step": "request", "ask": false}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/calendar.js '{"step": "read"}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/mail.js '{"step": "status"}'
osascript -l JavaScript scripts/dev/mac_accounts_probe_jxa/mail.js '{"step": "read", "ask": false}'
```
