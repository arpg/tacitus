# Setup in the browser

`scripts/install/setup_web.py` serves a first-run setup page, so a new
user answers the install questions on a phone or a laptop instead of in a
terminal. It asks the same questions as `scripts/install/user_init.py`,
checks the answers with the same code and writes the same files. The
root steps (the service account, the hardening, the services, the cron
lines) stay where they are; the page lists them at the end, word for
word, for the user to run.

```bash
python3 scripts/install/setup_web.py                       # this machine only
python3 scripts/install/setup_web.py --bind 100.101.102.103 # this machine's tailnet address
```

The script prints one address, with a token after `#t=`. Open it as
printed. From a laptop over SSH, `ssh -L 8480:127.0.0.1:8480 <host>`
and the default bind work as well. The page stops when you press
**Done**, after 60 minutes with no request (`--idle-minutes`), or on
Ctrl+C.

## One set of questions

`scripts/install/setup_questions.py` holds every question of every
phase as data: the answer key, the kind (`text`, `secret`, `yesno`,
`list`, `int`, `time`, `choice`), the label, the default sources, the
condition that shows it, the notes the terminal prints before it, and
why it is asked and how the answer helps (`WHY`, and `PHASE_WHY` for the
screen as a whole). Both front ends read it:

- `user_init.py` walks a phase's questions in order and asks each one at
  the terminal, or takes it from `--answers FILE`;
- `setup_web.py` sends the same list to the page (`GET /api/phases`) and
  resolves a posted phase with the same walk (`POST /api/answers`).

A posted phase is an answers file for that phase: the same keys
(docs/install-testing.md lists them), the same rules for an absent or
empty value, the same checks. The page's walk does not stop at the
first error: the page gets every error at once, keyed by answer, and
nothing is written until the phase is clean. Then the phase's writer in `user_init.py` (the one the
terminal calls) writes the files.

The page has a Previous button, so a phase posted again must not undo
a later one: the scheduling writer keeps the reply styles (the style
phase) and the VIP contacts the EA learned, and the autonomy writer
takes archive-as-completion from the inbox phase posted in the same
session, else from `autonomy-tiers.json`, as the terminal's `--phase
autonomy` does. The
identity writer keeps the institution's letterhead and boilerplate from
the file as it is, not from the copy without the template's values.

A default comes from a list of sources, the first that has a value: the
existing config file (the `--update` view: `GET /api/answers`), an
earlier answer of the phase (the institution name from the university,
the internal domain from the work address), the detected timezone, a
literal. A question that only the terminal can act on (`graph-sign-in-now`,
`google-calendar-now`, the "add another" loop questions, the writing-style
scan) is marked `terminal_only` and is not on the page.

## Screens

One phase per screen, Previous and Next, in the order of a full terminal
run: `profile` (the mode, reviewer, assistant or collaborator, the
reviewer's two switches, and the "Your responsibility" notice from
README.md, word for word), `identity`, `scheduling`, `inbox`, `autonomy`,
`groups`, `deadlines`, `style`, `chat` (the chat platform, the web chat
first, with this machine's tailnet name and the owner's Tailscale login;
only on `assistant` and `collaborator`), `auth` ("Your accounts": a box for
each account this computer knows, from `scripts/install/setup_accounts.py`,
a row to add one as kind and address, the account whose mail is read when
two or more are ticked, then the app registration values of an Outlook
account; never a sign-in. On a Mac whose Mail and Calendar were not read,
a button posts `POST /api/accounts/mac`, which lets macOS ask on the Mac's
screen and returns the list again), `drive` (the Google accounts the Drive reader signs in, never
the sign-in itself), `reimbursement`, `vip`, `push`. A phase that asks this install
nothing is left out. Each screen shows its reason under the intro
("Why this step"), each question its reason above its help, and each
remaining command on the last screen why it is needed. Next posts the phase; an error shows under its
field. The mode, the kind of work (the pack: only `academic` is asked the
academic styles and the letter-upload tier) and the chat platform decide
what the later screens ask, so the page reads the phases again after
each. The last screen runs the `state` phase,
then the doctor (`scripts/ea-doctor.py --json`), and shows its checklist
as green, amber and red rows, with each fix, and the commands that are
left. The page is phone first, follows the system's dark or light theme,
and is three files: `setup_web/index.html`, `setup.js`, `setup.css`.

The page opens on the first run: only the questions the install cannot
work without (`first_run` in `setup_questions.py`): the mode and the
notice, the name and the work address, the time zone, the chat and its
address, and your accounts with the Outlook sign-in's values, in `profile`, `identity`,
`scheduling`, `chat` and `auth`. Each other question carries `later`,
where it is asked instead: a first-week question
(`config/onboarding-questions.json`), its first use, or on request
("settings"), and the page shows that line under it. A first-run screen
posts its first-run answers; the later ones take their defaults. When the
last screen runs `state`, each later phase that was not posted and whose
file is still the template's (or absent) gets its question defaults
(`user_init.write_later_defaults`): the values Enter on each question
gives. A file written since stays as it is. "More questions" on every
screen opens the full list in the order above; the terminal's
`user_init.py --all` asks the same full list.

The `profile` phase is new and also on the terminal
(`user_init.py --phase profile`, keys `profile`, `acknowledged`, and for
`reviewer` `drafting` and `reports`). It records `"profile"` with
`"profile_version": 2` and `"acknowledged"` in `ea-config.json` the way
`setup.sh --profile <name> --acknowledged` does, and for a reviewer
`"drafting": false` when drafts are off and `reports.schedule`
(`weekdays`, `daily` or `none`). It starts from the template when the
file does not exist yet, so `setup.sh` run later finds them recorded and
changes none.

## What stays on the terminal

The page lists these at the end, with the commands, from
`scripts/install/owner_steps.py` (the list the installer,
docs/INSTALL.md "Your steps" and `/setup` read):

- `./scripts/install/setup.sh --profile <name>`: the Python packages, the
  config templates the page did not write, the saved cron lines;
- the Graph and Google sign-ins (a browser redirect on this machine or a
  pasted address), and the writing-style scan, which reads sent mail;
- the one root step (`sudo bash deploy/apply-host.sh`), on Linux and
  macOS: the service account, the install overlay, ea-bot's Claude login,
  the web chat's `tailscale serve` line, the hardening and services
  (on macOS the LaunchDaemons, then mail mediation), the cron install
  and the remaining root steps, with one screen of values first; the
  Slack app on a Slack install; the doctor, the first briefing, the
  first-week questions.

Also terminal only: more than one group list or deadline domain per
run, `--style-only`, and the one model question, Claude or Codex, which
`/setup` asks after the service account and only when Codex is on the
machine (docs/SETUP.md "Claude or Codex"). The page asks nothing about
models, and nothing about a model of the owner's own.

## API

Every route under `/api/` needs the token in the `X-Setup-Token` header.

| Route | Does |
|---|---|
| `GET /api/phases` | the web phases and their questions for this install's mode and chat platform, the notice, the finishing steps |
| `GET /api/answers` | the current value of every question: the existing config, else the default |
| `POST /api/answers` | `{"phase": id, "answers": {key: value}}`: 422 with `{"errors": {key: message}}`, or 200 with the files written |
| `POST /api/doctor` | runs the doctor; `{"results": [{status, name, detail, fix}], "pass", "warn", "fail"}` |
| `POST /api/done` | answers, then stops the server |

## Bounds and trust

The patterns are the web chat's (`botcore/botcore/chat/web_frontend.py`):

- It binds loopback by default. `--bind` takes a loopback address or a
  Tailscale address (100.64.0.0/10, fd7a:115c:a1e0::/48) and nothing
  else: the page carries a client secret and chat tokens over plain HTTP,
  so it is served only where the network itself is private (WireGuard on
  the tailnet). `--host NAME` adds a name the browser may use (the
  MagicDNS name).
- A token of 32 random bytes per run, printed in the address after `#`:
  the fragment never reaches a request line, a log or a Referer. The page
  keeps it in `sessionStorage` and sends it as `X-Setup-Token`; it is
  compared in constant time. No identity header counts.
- Every request names this server in `Host` (421 otherwise); a request a
  page of another site made (`Sec-Fetch-Site`) is refused; a POST carries
  this page's exact `Origin` and a JSON body.
- A body of at most 64 KiB, answers of at most 2,000 characters and 50
  list items, one line each; a 30-second socket timeout; 16 connections
  at once; the doctor stops after 120 seconds.
- The pages load only their own files (`default-src 'none'`, scripts and
  styles from `'self'`, no inline code, nothing from another origin);
  every answer is `no-store`. The page draws text as text, never as HTML.
- A secret is never read back: `GET /api/answers` returns no secret, and
  the page never stores an answer. The Graph client secret and the Slack
  tokens go to the owner-private `~/.ea-private/secrets.env` (0600 in a
  0700 directory) and the push settings to `~/.ea-private/push.json`,
  by the same writer as the terminal; ea-bot never reads either
  (docs/security-model.md, `preprocessor/owner_trust.py`).
- It refuses to run as root or as `ea-bot`, and it writes `~/.ea` as the
  invoking user, so it belongs before the service account, as the
  `user_init.py` phases do. After `setup-ea-user.sh` the config belongs
  to ea-bot and a write fails with a message that says so.

## Tests

`tests/test_setup_web.py`: the phases JSON is the definitions; posted
answers write byte for byte what `user_init.py --answers --phase <p>`
writes from `tests/install/answers-reviewer.json`; validation errors come
back keyed and write nothing; the token, Host, Origin and size gates;
the doctor route returns rows; Done stops the server; the bind rule; and,
where Playwright and Chromium are installed, the page in a phone-sized
browser from the mode screen to the checklist.
