# Setup in the browser

`scripts/install/setup_web.py` serves a first-run setup page. A new user
answers the install questions on a phone or a laptop instead of in a
terminal. The page asks the same questions as
`scripts/install/user_init.py`. It checks the answers with the same code
and writes the same files. The root steps (the service account, the
hardening, the services, the cron lines) stay where they are. The page
lists them at the end, word for word, for the user to run.

```bash
python3 scripts/install/setup_web.py                       # this machine only
python3 scripts/install/setup_web.py --bind 100.101.102.103 # this machine's tailnet address
```

The script prints one address. The address includes a token after
`#t=`. Open it as printed. From a laptop over SSH,
`ssh -L 8480:127.0.0.1:8480 <host>` and the default bind work as
well. The page stops when you press **Done**, after 60 minutes with
no request (`--idle-minutes`), or on Ctrl+C.

## One set of questions

`scripts/install/setup_questions.py` holds every question of every phase
as data. Each entry includes the answer key, the kind (`text`, `secret`,
`yesno`, `list`, `int`, `time`, `choice`), the label, the default
sources, the condition that shows it, the notes the terminal prints
before it, and why it is asked and how the answer helps (`WHY`, and
`PHASE_WHY` for the screen as a whole). Both front ends read this file:

- `user_init.py` walks a phase's questions in order and asks each one at
  the terminal, or takes it from `--answers FILE`;
- `setup_web.py` sends the same list to the page (`GET /api/phases`) and
  resolves a posted phase with the same walk (`POST /api/answers`).

A posted phase is an answers file for that phase. It uses the same keys (docs/install-testing.md
lists them), the same rules for an absent or empty value, and the same checks. The page's walk does
not stop at the first error. The page gets every error at once, keyed by answer. Nothing is written
until the phase is clean. Then the phase's writer in `user_init.py` (the one the terminal calls)
writes the files.

A writer never discards a damaged settings file. It copies the file to
`<name>.damaged-<time>` in the same directory, starts a new one and says so in one line. In place of a
damaged `ea-config.json` the new file has the `reviewer` mode, the pause on and each policy switch
off, since what the old one said is not known; the mode question changes the mode, and
`policy_switches.py resume` and `set` change the rest after setup. `scripts/install/setup.sh` does the
same before it reads the mode.

After the root step the writers read a settings file with the assistant's own access, as they write it. A
file that this access cannot read, or that is not a plain file, stops the phase, and nothing is written.

A step that changes one setting in a file (mail mediation, the Claude token, a passkey for Send) starts
an empty file only when there is none. When the file is there and is damaged or cannot be read, the
step leaves it as it is, names it and says what to do. In Docker the containers start all the same.
`setup.sh` does the same with a cron table it cannot read, and saves its entries for later.

The page has a Previous button, so a phase posted again must not undo a
later one. The scheduling writer keeps the reply styles (the style
phase) and the VIP contacts the EA learned. The autonomy writer takes
archive-as-completion from the inbox phase posted in the same session,
else from `autonomy-tiers.json`, as the terminal's `--phase autonomy`
does. It keeps what it does not ask about: the permissions given for one
contact, the tasks it has no question for (with "ask first" for every
task, only the ones that ask first or need a button), and any other key.
A task's note goes when its tier changes. As the owner it takes them from
the owner's own tiers, not from the copy in `config/`; with no tiers of
the owner's own yet, it takes the copy over first, as every first owner
read does, and names the contacts for the person to check. Else the page
and the terminal say for how many contacts the settings stay. The identity writer keeps the institution's letterhead and
boilerplate from the file as it is, not from the copy without the
template's values.

A default comes from a list of sources. The system uses the first source
that has a value. The sources are: the existing config file (the `--update`
view: `GET /api/answers`), an earlier answer of the phase (the institution
name from the university, the internal domain from the work address), the
detected timezone, and a literal. A question that only the terminal can act
on (`graph-sign-in-now`, `google-calendar-now`, the "add another" loop
questions, the writing-style scan) is marked `terminal_only` and is not on
the page.

## Screens

The setup page runs one phase per screen. Previous and Next buttons move between screens in the
order of a full terminal run. The phases are: `profile` (the mode, reviewer, assistant or
collaborator, the reviewer's two switches, and the "Your responsibility" notice from README.md, word
for word), `identity`, `scheduling`, `inbox`, `autonomy`, `groups`, `deadlines`, `style`, `chat`
(the chat platform, the web chat first, with this machine's tailnet name and the owner's Tailscale
login; only on `assistant` and `collaborator`), `auth` ("Your accounts": a box for each account this
computer knows, from `scripts/install/setup_accounts.py`, a row to add one as kind and address, the
account whose mail is read when two or more are ticked, then the app registration values of an
Outlook account; never a sign-in. On a Mac whose Mail and Calendar were not read, a button posts
`POST /api/accounts/mac`, which lets macOS ask on the Mac's screen and returns the list again),
`sorting` (whether to sort new mail as it comes in, yes by default; left out where sorting cannot work:
docs/SETUP.md, "Sort new mail as it comes in"), `drive` (the Google accounts the Drive reader signs in,
never the sign-in itself), `reimbursement`, `vip`, `push`. A phase that asks this install nothing is left out. Each screen shows its reason
under the intro ("Why this step"). Each question shows its reason above its help. Each remaining
command on the last screen shows why it is needed. Next posts the phase. An error shows under its
field. The mode, the kind of work (the pack: only `academic` is asked the academic styles and the
letter-upload tier), the chat platform and the mailbox decide what the later screens ask. The page reads the
phases again after each change. The last screen runs the `state` phase, then the doctor
(`scripts/ea-doctor.py --json`), and shows its checklist as green, amber and red rows, with each
fix, and the commands that are left. The page is phone first. It follows the system's dark or light
theme. It is three files: `setup_web/index.html`, `setup.js`, `setup.css`.

The page opens on the first run with only the questions the install cannot work without
(`first_run` in `setup_questions.py`). These are: the mode and the notice, the name and
the work address, the time zone, the chat and its address, your accounts with the
Outlook sign-in's values, and whether to sort new mail. They appear in `profile`, `identity`, `scheduling`, `chat`,
`auth` and `sorting`. Each other question carries `later`, which says where it is asked instead:
a first-week question (`config/onboarding-questions.json`), its first use, or on
request ("settings"). The page shows that line under the question. A first-run screen
posts its first-run answers. The later ones take their defaults. When the last screen
runs `state`, each later phase that was not posted and whose file is still the
template's (or absent) gets its question defaults (`user_init.write_later_defaults`).
These are the values Enter on each question gives. A file written since stays as it is.
"More questions" on every screen opens the full list in the order above. The terminal's
`user_init.py --all` asks the same full list.

The `profile` phase is new and also available on the terminal
(`user_init.py --phase profile`, keys `profile`, `acknowledged`, and for
`reviewer` `drafting` and `reports`). It records `"profile"` with
`"profile_version": 2` and `"acknowledged"` in `ea-config.json` the way
`setup.sh --profile <name> --acknowledged` does. For a reviewer it also
records `"drafting": false` when drafts are off and `reports.schedule`
(`weekdays`, `daily` or `none`). It starts from the template when the
file does not exist yet. So `setup.sh` run later finds them recorded and
changes none.

## What stays on the terminal

The page lists these items at the end. It includes the
commands from `scripts/install/owner_steps.py`. This is the
same list that the installer, docs/INSTALL.md "Your steps"
and `/setup` read.

- `./scripts/install/setup.sh --profile <name>`: the Python packages, the
  config templates the page did not write, the saved cron lines;
- the Graph and Google sign-ins (a browser redirect on this machine or a
  pasted address), and the writing-style scan, which reads sent mail;
- the one root step (`sudo bash deploy/apply-host.sh`), on Linux and
  macOS: the service account, the install overlay, ea-bot's Claude login
  (when you use Claude),
  the web chat's `tailscale serve` line, the hardening and services
  (on macOS the LaunchDaemons, then mail mediation), the cron install
  and the remaining root steps, with one screen of values first; the
  Slack app on a Slack install; the doctor, the first briefing, the
  first-week questions.

These items are also terminal only: more than one group list or
deadline domain per run and `--style-only`. The page asks nothing about
models: `install.sh` has the answer, Claude, Codex or both, and the steps
at the end of the page follow it (docs/SETUP.md "Claude or Codex"). With
Codex, the two Codex sign-ins are among them, and with Codex alone the
list starts with what you do not get. The page asks nothing about a model
of the owner's own.

## API

Every route under `/api/` requires a token. Send the token in the
`X-Setup-Token` header.

| Route | Does |
|---|---|
| `GET /api/phases` | the web phases and their questions for this install's mode and chat platform, the notice, the finishing steps |
| `GET /api/answers` | the current value of every question: the existing config, else the default |
| `POST /api/answers` | `{"phase": id, "answers": {key: value}}`: 422 with `{"errors": {key: message}}`, or 200 with the files written |
| `POST /api/doctor` | runs the doctor; `{"results": [{status, name, detail, fix}], "pass", "warn", "fail"}` |
| `POST /api/done` | answers, then stops the server |

## Bounds and trust

The patterns come from the web chat
(`botcore/botcore/chat/web_frontend.py`):

- It binds to loopback by default. `--bind` accepts only a loopback
  address or a Tailscale address (100.64.0.0/10, fd7a:115c:a1e0::/48).
  The page carries a client secret and chat tokens over plain HTTP. It is
  served only where the network itself is private, such as WireGuard on
  the tailnet. `--host NAME` adds a name the browser may use, such as the
  MagicDNS name.
- Each run generates a token of 32 random bytes. The token appears in the
  address after `#`. The fragment never reaches a request line, a log, or
  a Referer header. The page keeps the token in `sessionStorage` and
  sends it as `X-Setup-Token`. The server compares the token in constant
  time. No identity header counts.
- Every request must name this server in `Host`. A request without the
  correct `Host` gets a 421 response. A request made by a page of another
  site is refused, based on the `Sec-Fetch-Site` header. A POST must
  carry this page's exact `Origin` and a JSON body.
- A request body is at most 64 KiB. Answers are at most 2,000 characters
  and 50 list items, one line each. The socket timeout is 30 seconds. The
  server allows 16 connections at once. The doctor stops after 120
  seconds.
- The pages load only their own files. The Content-Security-Policy is
  `default-src 'none'`, with scripts and styles from `'self'`. No inline
  code is allowed. Nothing loads from another origin. Every answer uses
  `no-store`. The page draws text as text, never as HTML.
- A secret is never read back. `GET /api/answers` returns no secret, and
  the page never stores an answer. The Graph client secret and the Slack
  tokens go to the owner-private `~/.ea-private/secrets.env` (0600 in a
  0700 directory). The push settings go to `~/.ea-private/push.json`. The
  same writer as the terminal writes both files. ea-bot never reads
  either file (docs/security-model.md, `preprocessor/owner_trust.py`).
- It refuses to run as root or as `ea-bot`. It writes `~/.ea` as the
  invoking user. It belongs before the service account, as the
  `user_init.py` phases do. After `setup-ea-user.sh` the config belongs
  to ea-bot. A write then fails with a message that says so.

## Tests

The test file is `tests/test_setup_web.py`. It covers the following
areas. The phases JSON serves as the definitions. Posted answers write
byte for byte what `user_init.py --answers --phase <p>` writes from
`tests/install/answers-reviewer.json`. Validation errors come back keyed
and write nothing. The tests cover the token, Host, Origin and size
gates. The doctor route returns rows. Done stops the server. The tests
cover the bind rule. Where Playwright and Chromium are installed, the
tests also cover the page in a phone-sized browser, from the mode screen
to the checklist.
