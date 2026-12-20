# Contributing

Thank you for your interest in this project. It is research software,
maintained on a best-effort basis.

## Reporting a problem

- An install that never got going: the **Install or first-week
  feedback** issue form.
- Something that stopped working: the **Bug report** form, with the
  output of `python3 scripts/ea-doctor.py --share`, which masks your
  addresses, account names, hosts and ids.
- A question: [Discussions > Q&A](https://github.com/arpg/tacitus/discussions/categories/q-a).
- An idea: [Discussions > Ideas](https://github.com/arpg/tacitus/discussions/categories/ideas);
  it becomes an issue when it has a design and someone to build it.
- A vulnerability: a private security advisory ([SECURITY.md](SECURITY.md)).

In every report, replace real names, addresses and mail text with
made-up values. An issue labelled `needs-info` closes after three weeks
without an answer; reopen it when you have the details.

## What gets merged

The maintainer's time goes, in this order, to the approval gates, the
mediator and anything that moves data off the machine; to install
failures on Linux and macOS; then to the rest. A pull request with
tests, a clear mechanism and no new dependency is the fastest route for
anything else.

A capability for one person, one institution or one service (a form to
file, a portal to read, a list to digest, an institution's letterhead)
is a plugin, not a core change: [docs/plugins.md](docs/plugins.md). A
core change that adds a dependency, a new lane that spends model tokens,
or a change to the operating file `CLAUDE.md` needs an Ideas discussion
first; the operating file is read on every turn of every install.

## Before you start

- The [code of conduct](CODE_OF_CONDUCT.md) (Contributor Covenant 2.1)
  applies in issues, Discussions and pull requests.
- Open an issue first for a change larger than a small fix.
- Read `docs/SECURITY.md`. The approval gates (the Send and Create buttons),
  the mail mediator and the separate OS user are the core of the design. A
  change that weakens them will not be merged.
- Read `docs/plugins.md`. A capability for one person or one institution
  belongs in a plugin, not in the core.

## Making a change

1. Fork the repository (or clone it, if you have write access), make a
   branch, and open a pull request from it.
2. Turn the hooks on in your clone: `git config core.hooksPath .githooks`
   (`scripts/install/setup.sh` does it on an install). The pre-commit hook runs a secrets
   lint and a boundary lint; fix what they report and do not bypass
   them. The post-commit hook deploys only from the main checkout on
   `main`, and runs the test wall there.
3. Match the code around your change. Comments state what the code does,
   in present tense.
4. Add or update tests. Run the tests of the files you touch:
   `python3 -m pytest -q tests/test_<name>.py`. CI runs the whole wall and
   the stress run on every pull request, so you need not. Offline,
   `python3 tests/run_wall.py --changed` runs the test files your change
   can affect (for a web change also `python3 tests/webui_stress.py
   --changed`; see "Tests").
5. A change a person would notice adds its changelog entry as a file of
   its own, `changelog.d/<branch>.md`, in the form `CHANGELOG.md` holds
   ([changelog.d/README.md](changelog.d/README.md)). Do not edit
   `CHANGELOG.md` under `## Unreleased`: two pull requests that add a line
   there conflict at the second merge, so CI fails a pull request that
   does. `python3 scripts/changelog_fragments.py list` prints the
   unreleased entries; `check` names a file that does not parse.
6. Never commit real names, email addresses or mail text, in code,
   tests, commit messages or pull request descriptions. Use made-up
   values, and describe a bug by its mechanism and its date. Claude Code
   sessions in a checkout also read `.claude/CLAUDE.md`, the developer
   guide; the root `CLAUDE.md` is the EA's operating file.

## Where things are

There are three entry points: `run-agent.sh` (the scheduled agents),
`ea-chat-bot.py` (the chat listener) and
`run-plugin.sh` (plugins). Each one runs Claude Code as a subprocess
under the `ea-bot` user.

```
ea-system/                     # this repository
├── ea-chat-bot.py             # chat listener (web chat or Slack): rooms, cards, the review flow
├── run-agent.sh               # scheduled agents: briefings, audits, intake, list digests
├── run-plugin.sh              # scheduled plugins, run as ea-bot
├── CLAUDE.md                  # the operating core every lane reads; topic guides in docs/ea/
├── prompts/                   # the scheduling channel's operating files
├── botcore/botcore/chat/      # chat front end: the interface, the web and Slack adapters, cards
├── preprocessor/              # Python that spends no model tokens
│   ├── chat/                  # import shims for the chat package, which lives in botcore/botcore/chat/
│   ├── chatbot/               # the chat bot's parts, moved out of ea-chat-bot.py (docs/dev/bot-split.md)
│   ├── preprocess.py          # mail and calendar delta engine, request detection
│   ├── closure_scrubber.py    # closes ledger items from evidence before each briefing
│   ├── ledger.py              # the obligations ledger (SQLite)
│   ├── project_store.py       # projects, people, journal, context packs
│   ├── preferences.py         # standing rules in the user's words, by scope
│   ├── scheduling_engine.py   # OR-tools solver, reschedule briefs, polls
│   ├── graph_client.py        # Microsoft Graph (Outlook)
│   ├── graph_actions.py       # the CLI Claude uses to act on mail and calendar
│   ├── gmail_client.py        # Gmail drafts, threading, attachments
│   ├── mail_mediation.py      # the SAFE and GATED verb table; the ea-bot side of the mediator
│   ├── mail_mediator.py       # the owner-side service that holds the tokens
│   ├── resident_bridge.py     # the long-lived resident session
│   ├── session_registry.py    # thread-to-session registry, conversation index
│   ├── ea_channels.py         # project and session room registry
│   └── ...
├── ea_plugins/                # helpers a plugin imports: scoped ledger, mediated mail
├── skills/                    # instruction sets for the scheduled agents
├── docs/                      # INSTALL.md, SETUP.md, ARCHITECTURE.md, SECURITY.md, the runbook
├── docs/ea/                   # topic guides appended to CLAUDE.md when a message needs them
├── .claude/agents/            # the email-author subagent
├── .claude/skills/setup/      # the /setup install skill
├── config/                    # templates, copied to ~/.ea/config/ at install
├── deploy/                    # root steps: mail mediation, hardening, deck builder
├── scripts/                   # ea-bot shell, doctor, deny lists, web chat backup and relay keys
│   └── install/               # setup.sh, the service-account installers, user_init.py
└── tests/                     # the test wall, prompt evals, smoke test, lints

~/.ea/                         # per-user state, shared with ea-bot (not in the repository)
├── .env                       # settings only; ea-bot can write it, so never a secret
├── auth/                      # OAuth tokens, owned by you, unreadable to ea-bot
├── config/                    # your preferences
├── state/                     # ledger and project store (SQLite), briefings, staged actions
├── docs/<project>/            # documents the EA writes, by project
├── research/<topic>/          # folders both you and the EA write
├── plugins/<name>/            # agent-zone plugins
└── logs/

~/.ea-private/                 # owner-only (0700): secrets, chat settings, card tokens, owner logs
```

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the data flow, prompt
construction and approval gates; its File Index lists every module.

## Tests

```bash
python3 tests/run_wall.py --changed       # the test files this change can affect (what to use when working offline)
python3 tests/run_wall.py                 # every test file, the way CI runs them
python3 tests/run_wall.py --browser       # the web app's browser files alone
python3 tests/run_wall.py --no-browser --shift 40d  # every other file, every clock 40 days on
python3 -m pytest -q tests/test_<name>.py # one file
python3 tests/evals/run_evals.py --verbose  # prompt evals: real prompt assembly, judged against fixtures
./tests/smoke_test.sh                     # health of a full install
./tests/secrets_lint.sh                   # no credentials in the source
python3 tests/validate_config.py          # config files are complete
```

`--changed [<base>]` (default `origin/main`) chooses from data
(`tests/wall_select.py`): a test file runs when it changed or when it
imports a changed module, directly or through other repo modules (a
function-level import is followed one hop), names a changed file in a
string, or globs a folder the change is in. The lints, the boundary and
budget checks, the bot split check and the prompt and pack fixtures always
run (`CORE`), and so does each file that scans the whole tree. A change to
a shared root (`tests/conftest.py`, `tests/run_wall.py`,
`requirements*.txt`, `CLAUDE.md`, a file under `skills/` or `prompts/`) or
to a file nothing places runs everything. The browser files run only when
the web app, its server (`web_frontend.py` and what it imports), the stub
server or the browser fixtures changed, or for the one browser file that
changed. The run prints one line per rule and how many files it left out;
`python3 tests/wall_select.py --sample 30` shows the share of the wall
chosen for 30 past commits. The rule never chooses fewer files than it
gives; when it cannot place a file, it chooses all.

Beside the import rule there is a coverage map, `tests/wall_map.json`: for
each source file, which test files executed which functions, from one wall
run under coverage (`python3 tests/run_wall.py --record-map`, which needs
`pip install coverage`; it takes the heavy-run lock for about the length of
a full wall and is not part of CI or the deploy). With it, a changed
function selects the test files that ran that function, in place of every
file that imports its module. The map goes stale, so `--changed` trusts it
only where it still describes the checkout: a source file whose content at
the base differs from the map's selects what the import rule selects and what
the map's names say, a file the map does not know keeps the import rule, and
so does each test file that ran a function that differs
between the map's version and the base's. A test file the map has no record
of (new, or changed since) always runs, and so does each one that starts
Python children with an environment that drops the coverage hook or copies
the tree (the `opaque` ones, found by `wall_map.opaque_tests`): the import
rule is blind to what such a process reaches, as a mutation check showed.
A change outside every function (a constant, a signature,
a class body) selects every file that ran the module, and a new method
selects what ran a method of the same name. `--changed` prints how old the
map is and warns past 100 commits behind; re-make it then, in its own pull
request. `python3 tests/wall_select.py --sample 30` prints the import-only
and the map share per commit, and `--assume-fresh` reads the map as if made
just before each commit.
`python3 tests/run_wall.py --help` and `webui_stress.py --help` print
their usage; an unknown argument is an error.

On a pull request CI runs the lint, the browser tests, the wall (Linux,
current Ubuntu) and the stress run, and the required `ci` check is green
only when they pass. The other legs (Python 3.10 on Ubuntu 22.04, macOS,
Docker, the shifted clock, bootstrap and the install smoke) run on pushes
to `main`, on a pull request with the `full-ci` label and from Run
workflow; add that label only for a change to install, setup, the CI
workflows, Docker or macOS paths. The deploy hook's wall (the post-commit
wall on `main`) runs the full wall too.

Heavy runs share a small pool of slots per machine: only the browser lane
(alone or inside the wall) and the stress run take one, from
`tests/heavy_lock.py` (file locks in the temp directory; about one slot
per 8 cores, 1 to 4, or `HEAVY_LOCK_SLOTS`). The other test files take no
lock. A run that waits names who holds the slots each minute, gives up
after `--max-wait` seconds (default 1200) with exit 75, and `--no-wait`
fails at once. The deploy hook's wall has a slot reserved for it and
waits at most 30 minutes.

The wall runs the browser files (`tests/test_webui*.py`) a few at a
time (half the CPUs the load leaves free, at most four, or
`WALL_BROWSER_JOBS`) and, beside them, every other file several at a time
(the CPUs less the browser lane's, at most eight, or `WALL_JOBS`; `WALL_JOBS=1` runs them one
at a time). Each file gets a temporary directory of its own, removed when
it passes, with its own EA tree, owner-private dir and resident home in
it. No test may touch the owner's live data: the wall fails a file that
opens, lists or writes a path in the real `~/.ea`, the real
`~/.ea-private` or the resident's home (an audit hook in every Python
process the file starts, `tests/live_paths/`), and names the path and the
function that opened it. Code takes those paths from `EA_DIR`,
`owner_trust.private_dir()` and `owner_trust.resident_home()`, never
written in. The one exception is the owner-term check in
`tests/test_no_owner_data.py` (`LIVE_EXCEPTION` in `tests/run_wall.py`).
`WALL_LIVE_CHECK=off` runs the wall without the check. A file that shares what a directory cannot separate, such as a
fixed port, goes in `SERIAL` in `tests/run_wall.py` with its reason and
runs alone after the rest. Each file's
line gives its time. A failing file's line is followed by the ids of its
failing tests and the path of its whole output (under the temp
directory, `tacitus-wall-<uid>/`). A file over 90 seconds is named at the
end: split it by area well before it reaches the 240-second limit.

A test pins its clock: it gives the code the time it means, or builds its
dates from the clock the code reads. A date written into a test with the
real clock beside it passes until that date comes. `--shift 7d` (or
`WALL_CLOCK_SHIFT`) runs every file with every Python process's wall
clock that much later, file times included (`tests/live_paths/_wall_clock.py`);
CI runs the wall 40 days on (`wall-shifted`). Every file runs in
the suite's zone (`SUITE_TZ` in `tests/conftest.py`), whatever `TZ` the
shell sets; `WALL_TZ=<zone>` runs it in another on purpose, where a file
that states its clocks in the suite's zone fails by design. A test that
waits for a thread or a server waits on the state itself (an event, a
ready call, a poll with a bound far past the work), never a sleep, and a
port a test needs comes from a socket it keeps (bind port 0 where the
server listens, `tests/test_ports_stay_held.py`).

No test runs the host's crontab, systemctl, launchctl, loginctl, pip,
docker or root sudo. The wall puts a guard first on every file's PATH
(`tests/live_paths/guard/`, made per run with an entry for each such tool
the host has): a change to the host is refused and fails the file, named;
a read (`crontab -l`, `systemctl show`) is answered as a clean host would.
Its hook refuses a child that runs the host's copy by path, `python3 -m
pip install`, and a child a test starts with a PATH that reaches one of
those tools before the guard. A test that stubs a tool builds its child's
PATH with `tests/host_tools.py`: `toolbox()` (the test's own tools and the
guard, no host directory) for a script that installs or sets up, else
`stub_path()` (the stubs, the guard, the host). A stub that goes missing
then lands on the guard, never on the host's tool; `tests/test_tool_guard.py`
proves it. The one host form let through is the resident child's `sudo -u
ea-bot ...`. A repository script that sets PATH afresh for what it runs as
another user (`sudo -u ea-bot env PATH=...`: run-plugin.sh and the ones
listed in `tests/test_tool_guard.py`) runs from a test only with
`host_tools.no_resident_path()`, whose sudo runs nothing; the wall refuses
any other run of it. The wall and conftest mark each sandbox they make in
use (`tests/_tmp_retention.py`), and the sweep of old sandboxes never
removes one whose maker still runs.

### Browser tests

The web app's browser tests drive Chromium against the stub server
(`tests/webui_stub_server.py`), one file per area of the app:
`tests/test_webui_<area>.py` (Home beside the conversation, the top bar,
the thread, the composer, the thread states, the owner's actions, the
teaching, a request's card on Home, installing, releases, the relay,
Settings). `tests/test_webui.py`
holds the checks that need no browser. A new test goes in its area's
file; a new area gets its own `test_webui_<area>.py`, a name that puts it
in the wall's browser lane. It imports its fixtures from
`tests/webui_browser.py`, with the fixtures they ask for (`app` needs
`browser` and `stub_factory`). One area alone:
`python3 -m pytest -q tests/test_webui_drawer.py`; one test: add
`-k <name>`.

A change to the layout keeps `tests/test_webui_no_overlap*.py` and
`tests/test_webui_popovers.py` green: the layout rules as geometry, at
every size of the grid and in every state a person reaches
(`tests/webui_layout.py`, which lists the sizes, their areas and the
states); a new popover, menu or state goes into its list, and a new size
into one area, whose file checks it.

A stable test waits for what a person would see and acts on what has
stopped moving:

- Wait with a web-first assertion (`expect(locator).to_have_text(...)`),
  never with a sleep for something to appear. A fixed wait is only for
  proving that nothing happens, and stays short.
- A read of the page that an `assert` checks (`all_inner_texts()`,
  `count()`, `get_attribute(...)`, `evaluate(...)`, a bounding box, ...)
  is a race: the page may not have drawn it yet. Check it with `expect`,
  or with `wait_for(lambda: ...)` (`equals=` for a value), which asks
  again until it holds. `tests/test_webui_waits.py` fails a file that
  asserts on a one-shot read. A read that is a snapshot on purpose (a
  scroll position to compare with later, an event's own answer) carries
  `# settled: <the condition it comes after>` on its line; the lint
  allows only a few, so a new one is raised by hand, in review.
- Let the page's own answers land before acting: after a post,
  `echoed(page, stub, text)` (the stub answers 0.3 s later, and its reply
  scrolls the thread, which closes an open strip, and draws the message
  again); before a step that holds an element, `first_drawn(page)` (the
  app's first screen drawn and no call on its way). `settled(page)` waits until no call the page made is on its
  way (the app counts them in `<html data-calls>`) and two frames on; it
  does not wait for an event the stub has yet to send, or a read the page
  makes 300 ms after one.
- Set the stub up before the page reads it: `app(setup=lambda stub: ...)`
  runs before the page opens, so the first draw is the one the test
  checks. `stub.slow["GET /settings/details"] = [0, 1.0]` holds an answer
  back (once per request, in order), and `stub.act_gate` holds Home's
  answers until the test sets it again.
- A test that routes the page's requests (`page.route`, to hold or answer
  one) opens its context with `service_workers="block"`
  (`app(context={"service_workers": "block"})`, `request_home(app,
  workers=False)`): once the app's service worker controls the page, a
  request the worker passes on is no longer the page's, and the route
  misses it by the worker's timing. The helpers refuse `page.route` on a
  page whose context lets a worker run.
- A click re-finds its element after a redraw; `scroll_into_view_if_needed`,
  `bounding_box` and element handles do not, so take them once the page
  is still.
- Check a stub's record (`stub.posts`, `stub.clicks`) with `wait_for`, not
  a bare `assert`: a switch or a button can show its new state before its
  request reaches the stub.
- Before you call a test stable, run it under stress: the stubs answer
  each request and send each event after a random wait, and Chromium
  runs each page's CPU four times slower, so a test that reads too early,
  or a page that draws a late answer over a new one, fails.
  `python3 tests/webui_stress.py` runs every browser file 15 times that
  way, eight at once, and prints each test that ever failed;
  `--changed` stresses only the browser files the change can affect (a
  change with no web effect stresses nothing and says so), and
  `--runs 30 tests/test_webui_home.py` (or `--files a b`) narrows it. One run under stress:
  `WEBUI_STRESS=250:4:7 python3 -m pytest -q tests/test_webui_home.py`
  (the longest wait in ms, the CPU slowdown, the seed).

The app's text files have a line budget (`test_the_app_stays_small`): the
sum of the grants in `tests/webui_budget/`. A change that grows the app
adds a file of its own there, named after the change, with one line
`+N  what the lines buy`; `000-history.txt` holds the grants before that
and is closed. Two pull requests then never edit the same line.

On `main` in the deploying checkout, the post-commit hook copies each
commit to the bot's tree, runs the wall and the evals, and restarts the
bot only when running code changed, after any thread in progress ends.
CI lints every pull request once it is ready for review and runs the web
app's browser tests (the `browser` job); a draft runs nothing. A push to `main` that passes the full tiers is a release: CI
signs the next `vX.Y.Z` tag on it, and installs pick it up within the
hour ([docs/updates.md](docs/updates.md)). The patch number goes up by
default; `#minor` or `#major` as a word of its own in the pull request's
title or body raises that part.
A step each install's owner must take by hand goes in a line `Owner-steps: <the step>`
in a commit message (the squash commit, or a commit on the branch a merge
brings in); the release notes list it. A pull request body is not read
for owner steps, since it can change after the merge.
The full tiers (the wall on Linux and macOS, the Docker wall, the install
smoke, the browser files under stress) run only when a maintainer adds the `full-ci` label, or with
Actions > CI > Run workflow on a branch. Run the wall locally
before you ask for it.

### Landing several pull requests

A maintainer lands several pull requests in a set order with the merge
train, from any checkout or worktree (it needs `gh` signed in and git
2.38 or newer):

```bash
scripts/merge-train.sh 101 102 103        # the plan; nothing changes
scripts/merge-train.sh --go 101 102 103   # merge them, in this order
```

The plan simulates each squash merge against the `main` the ones before
it would leave and prints, for each, whether it merges clean, the files
it will conflict in, or that its `ci` check is not green yet. `--go`
squash merges each one once its `ci` check is green on its head; it
stops at a red check (with the failed jobs and the command to read them),
at a conflict (with the commands to resolve it; it never resolves one)
or after `--timeout` (60 minutes). Run the same command again after a
stop: merged ones are skipped. It never arms auto-merge, never pushes and
writes no working tree; at the end it prints the `git pull` that deploys,
without running it.

## Running a session as the bot

To reproduce the bot's behavior, run a session as `ea-bot` with sending
blocked:

```bash
bash scripts/ea-bot-shell.sh                       # interactive
bash scripts/ea-bot-shell.sh "<prompt>"            # one prompt
bash scripts/ea-bot-shell.sh --resume <uuid>       # continue a session
bash scripts/ea-bot-shell.sh --thread <thread_ts>  # continue a chat thread's session
EA_SHELL_MODEL=<model id> bash scripts/ea-bot-shell.sh   # pin a model
```

The shell starts Claude as `ea-bot` with the bot's tools, credentials,
working directory and deny list. Every button-required command
(`send-draft`, `create-event`, `update-event`, `delete-event`,
`schedule-send`, `send-gmail-draft`, `request-confirm`) is refused;
drafting, reading mail, the ledger and the scheduling checks all work.
A new session prints its id: `adopt session <uuid>` in a chat thread
continues it there, and `open a channel for session <uuid>` gives it a
room.

## Contributor license

Tacitus is licensed under the GNU Affero General Public License, version
3 only (`LICENSE`). Its authors may also offer it under other terms, for
example a commercial license. So that the project can do that, every
contribution comes in under these terms:

1. You keep the copyright in your contribution.
2. You grant the maintainer named in `AUTHORS` a perpetual, worldwide,
   non-exclusive, royalty-free and irrevocable license to use, copy,
   change, distribute and sublicense your contribution, and to license it
   under any terms, including AGPL-3.0 and commercial licenses. The
   maintainer may transfer this license to an entity that takes over the
   project.
3. You grant the same license under any patent claim that you can
   license and that your contribution would otherwise infringe.
4. You wrote the contribution or have the right to contribute it, and no
   employer, grant or other license prevents you from giving it under
   these terms.
5. Your contribution comes "as is", without warranty.

To accept these terms, write this line in your first pull request:

    I agree to the contributor license in CONTRIBUTING.md.

Each commit also carries a sign-off line that certifies you wrote the
change:

    Signed-off-by: Your Name <you@example.com>

`git commit -s` adds the line for you.
