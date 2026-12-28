# Contributing

Thank you for your interest in this project. This is research
software. It is maintained on a best-effort basis.

## Reporting a problem

- If the install did not complete or you have feedback from the first week, use the **Install
  or first-week feedback** issue form.
- If something stopped working, use the **Bug report** form. Include the output of
  `python3 scripts/ea-doctor.py --share`. This command masks your addresses, account names,
  hosts and ids.
- For a question, go to
  [Discussions > Q&A](https://github.com/arpg/tacitus/discussions/categories/q-a).
- For an idea, go to
  [Discussions > Ideas](https://github.com/arpg/tacitus/discussions/categories/ideas). An idea
  becomes an issue when it has a design and someone to build it.
- For a vulnerability, submit a private security advisory ([SECURITY.md](SECURITY.md)).

In every report, replace real names, addresses and mail text with
made-up values. An issue labelled `needs-info` closes after three weeks
without an answer. Reopen the issue when you have the details.

## What gets merged

The maintainer spends time in this order of priority: approval gates,
the mediator, and anything that moves data off the machine; then
install failures on Linux and macOS; then the rest. A pull request that
includes tests, a clear mechanism, and no new dependency is the fastest
route to merge for anything else.

A capability that serves one person, one institution, or one service (a
form to file, a portal to read, a list to digest, an institution's
letterhead) is a plugin, not a core change:
[docs/plugins.md](docs/plugins.md). A core change that adds a
dependency, a new lane that spends model tokens, or a change to the
operating file `CLAUDE.md` needs an Ideas discussion first. The
operating file is read on every turn of every install.

## Before you start

- The [code of conduct](CODE_OF_CONDUCT.md) (Contributor Covenant 2.1)
  applies in issues, Discussions and pull requests.
- Open an issue first for a change larger than a small fix.
- Read `docs/security-model.md`. The approval gates (the Send and Create buttons),
  the mail mediator and the separate OS user are the core of the design. A
  change that weakens them will not be merged.
- Read `docs/plugins.md`. A capability for one person or one institution
  belongs in a plugin, not in the core.

## Making a change

1. Fork the repository, or clone it if you have write access. Create a branch. Open a
   pull request from that branch.
2. Enable the hooks in your clone: `git config core.hooksPath .githooks`
   (`scripts/install/setup.sh` does this during an install). The pre-commit hook runs a
   secrets lint and a boundary lint. Fix what they report. Do not bypass them. The
   post-commit hook deploys only from the main checkout on `main`, and runs the test wall
   there.
3. Match the style of the code around your change. Comments state what the code does, in
   present tense.
4. Add or update tests. Run the tests of the files you change:
   `python3 -m pytest -q tests/test_<name>.py`. CI runs the full test wall and the stress
   run on every pull request, so you do not need to run them yourself. Offline,
   `python3 tests/run_wall.py --changed` runs the test files your change can affect. For
   a web change, also run `python3 tests/webui_stress.py --changed`; see "Tests".
5. A change that a person would notice must include a changelog entry as its own file,
   `changelog.d/<branch>.md`, in the format used in `CHANGELOG.md`
   ([changelog.d/README.md](changelog.d/README.md)). Do not edit `CHANGELOG.md` under
   `## Unreleased`: two pull requests that add a line there conflict at the second merge,
   so CI fails a pull request that does. `python3 scripts/changelog_fragments.py list`
   prints the unreleased entries. `check` names a file that does not parse.
6. Never commit real names, email addresses, or mail text, in code, tests, commit
   messages, or pull request descriptions. Use made-up values. Describe a bug by its
   mechanism and its date. Claude Code sessions in a checkout also read
   `.claude/CLAUDE.md`, the developer guide. The root `CLAUDE.md` is the EA's operating
   file.

## Where things are

The project has three entry points. `run-agent.sh` starts the
scheduled agents. `ea-chat-bot.py` starts the chat listener.
`run-plugin.sh` starts plugins. Each entry point runs Claude Code as
a subprocess under the `ea-bot` user.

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
├── docs/                      # INSTALL.md, SETUP.md, ARCHITECTURE.md, security-model.md, the runbook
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

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) describes the data flow,
prompt construction, and approval gates. Its File Index lists every
module.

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

`--changed [<base>]` (default `origin/main`) selects which test files to
run. The selection logic lives in `tests/wall_select.py`. A test file runs
when it changed, or when it imports a changed module directly or through
other repo modules (a function-level import is followed one hop), or when
it names a changed file in a string, or when it globs a folder the change
is in. The lints, the boundary and budget checks, the bot split check, and
the prompt and pack fixtures always run (the `CORE` set). Each file that
scans the whole tree also always runs. A change to a shared root
(`tests/conftest.py`, `tests/run_wall.py`, `requirements*.txt`,
`CLAUDE.md`, a file under `skills/` or `prompts/`) or to a file that
nothing places runs everything. The browser files run only when the web
app, its server (`web_frontend.py` and what it imports), the stub server,
or the browser fixtures changed, or when the one browser file itself
changed. The run prints one line per rule and how many files it left out.
`python3 tests/wall_select.py --sample 30` shows the share of the wall
chosen for 30 past commits. The rule never chooses fewer files than it
gives. When it cannot place a file, it chooses all.
`python3 tests/run_wall.py --help` and `webui_stress.py --help` print
their usage. An unknown argument is an error.

On a pull request, CI runs the lint, the browser tests, the wall (Linux,
current Ubuntu), and the stress run. The required `ci` check is green
only when all of them pass. The other legs (Python 3.10 on Ubuntu 22.04,
macOS, Docker, the shifted clock, bootstrap, and the install smoke) run
on pushes to `main`, on a pull request with the `full-ci` label, and from
Run workflow. Add the `full-ci` label only for a change to install,
setup, the CI workflows, Docker, or macOS paths. The macOS wall and the
Docker wall also run on a pull request whose diff touches one of those
paths, without the label. The `changes` job in `ci.yml` lists those paths
in one place (`PLATFORM_PATHS`). The deploy hook's wall (the post-commit
wall on `main`) runs the full wall too.

Heavy runs share a small pool of slots per machine. Only the browser lane
(alone or inside the wall) and the stress run take a slot. The slot pool
comes from `tests/heavy_lock.py`, which uses file locks in the temp
directory. The pool has about one slot per 8 cores, clamped to 1 through
4, or you can set `HEAVY_LOCK_SLOTS`. The other test files take no lock.
A run that waits names who holds the slots each minute. It gives up after
`--max-wait` seconds (default 1200) with exit 75. `--no-wait` fails at
once. The deploy hook's wall has a slot reserved for it and waits at most
30 minutes.

The wall runs the browser files (`tests/test_webui*.py`) a few at a time. It uses half the CPUs the
load leaves free, at most four, or `WALL_BROWSER_JOBS`. It runs every other file several at a time
beside the browser files. It uses the CPUs less the browser lane's share, at most eight, or
`WALL_JOBS`. `WALL_JOBS=1` runs them one at a time. Each file gets a temporary directory of its own,
removed when it passes. The directory contains its own EA tree, owner-private dir and resident home.
No test may touch the owner's live data. The wall fails a file that opens, lists or writes a path in
the real `~/.ea`, the real `~/.ea-private` or the resident's home. An audit hook in every Python
process the file starts enforces this (`tests/live_paths/`). The wall names the path and the
function that opened it. Code takes those paths from `owner_trust.ea_dir()`,
`owner_trust.private_dir()` and `owner_trust.resident_home()`, never written in
(`tests/test_ea_dir_default.py` and `tests/test_private_dir_default.py` refuse a new spelling of the
first two). The one exception is the owner-term check in
`tests/test_no_owner_data.py` (`LIVE_EXCEPTION` in `tests/run_wall.py`). `WALL_LIVE_CHECK=off` runs
the wall without the check. A file that shares what a directory cannot separate, such as a fixed
port, goes in `SERIAL` in `tests/run_wall.py` with its reason. It runs alone after the rest. Each
file's line gives its time. A failing file's line is followed by the ids of its failing tests and
the path of its whole output (under the temp directory, `tacitus-wall-<uid>/`). A file over 90
seconds is named at the end. Split it by area well before it reaches the 240-second limit.

A test pins its clock. It gives the code the time it means, or builds its dates
from the clock the code reads. A date written into a test with the real clock
beside it passes until that date comes. `--shift 7d` (or `WALL_CLOCK_SHIFT`)
runs every file with every Python process's wall clock that much later, file
times included (`tests/live_paths/_wall_clock.py`). CI runs the wall 40 days on
(`wall-shifted`). Every file runs in the suite's zone (`SUITE_TZ` in
`tests/conftest.py`), whatever `TZ` the shell sets. `WALL_TZ=<zone>` runs it in
another on purpose, where a file that states its clocks in the suite's zone
fails by design. A test that waits for a thread or a server waits on the state
itself (an event, a ready call, a poll with a bound far past the work), never a
sleep. A port a test needs comes from a socket it keeps (bind port 0 where the
server listens, `tests/test_ports_stay_held.py`).

No test runs the host's crontab, systemctl, launchctl, loginctl, pip, docker,
or root sudo. The wall places a guard first on every file's PATH
(`tests/live_paths/guard/`, created per run with an entry for each such tool
the host has). A change to the host is refused and fails the file, named. A
read (`crontab -l`, `systemctl show`) is answered as a clean host would. The
guard's hook refuses a child that runs the host's copy by path,
`python3 -m pip install`, and a child a test starts with a PATH that reaches
one of those tools before the guard. A test that stubs a tool builds its
child's PATH with `tests/host_tools.py`. Use `toolbox()` (the test's own
tools and the guard, no host directory) for a script that installs or sets
up. Otherwise use `stub_path()` (the stubs, the guard, the host). A stub that
goes missing then lands on the guard, never on the host's tool.
`tests/test_tool_guard.py` proves this. The one host form let through is the
resident child's `sudo -u ea-bot ...`. A repository script that sets PATH
afresh for what it runs as another user (`sudo -u ea-bot env PATH=...`:
run-plugin.sh and the ones listed in `tests/test_tool_guard.py`) runs from a
test only with `host_tools.no_resident_path()`, whose sudo runs nothing. The
wall refuses any other run of it. The wall and conftest mark each sandbox
they make in use (`tests/_tmp_retention.py`). The sweep of old sandboxes
never removes one whose maker still runs. A folder a test left read-only
goes with its sandbox.

### Browser tests

The web app's browser tests drive Chromium against the stub server
(`tests/webui_stub_server.py`). There is one file per area of the app:
`tests/test_webui_<area>.py`. The areas are: Home beside the
conversation, the top bar, the thread, the composer, the thread states,
the owner's actions, the teaching, a request's card on Home, installing,
releases, the relay, Settings. `tests/test_webui.py` holds the checks
that need no browser. A new test goes in its area's file. A new area gets
its own `test_webui_<area>.py`. This name puts it in the wall's browser
lane. It imports its fixtures from `tests/webui_browser.py`, with the
fixtures they ask for (`app` needs `browser` and `stub_factory`). To run
one area alone: `python3 -m pytest -q tests/test_webui_drawer.py`. To run
one test, add `-k <name>`.

A change to the layout must keep `tests/test_webui_no_overlap*.py` and
`tests/test_webui_popovers.py` green. These files check the layout rules
as geometry, at every size of the grid and in every state a person
reaches (`tests/webui_layout.py`, which lists the sizes, their areas and
the states). A new popover, menu or state goes into its list. A new size
goes into one area, whose file checks it.

A stable test waits for what a person would see and acts on what has
stopped moving:

- Use a web-first assertion (`expect(locator).to_have_text(...)`) to wait for something to appear.
  Never use a sleep. A fixed wait is only for proving that nothing happens, and it must stay short.
- A one-shot read of the page (`all_inner_texts()`, `count()`, `get_attribute(...)`,
  `evaluate(...)`, a bounding box, and so on) that an `assert` checks is a race condition: the page
  may not have drawn the value yet. Check it with `expect`, or with `wait_for(lambda: ...)` (use
  `equals=` for a value), which retries until the condition holds. `tests/test_webui_waits.py` fails
  any file that asserts on a one-shot read. A read that is intentionally a snapshot (a scroll
  position to compare with a later one, an event's own answer) must carry
  `# settled: <the condition it comes after>` on its line. The lint allows only a few of these, so a
  new one is raised by hand, in review.
- Let the page's own answers land before acting. After a post, call `echoed(page, stub, text)`: the
  stub answers 0.3 s later, and its reply scrolls the thread, which closes an open strip, and draws
  the message again. Before a step that holds an element, call `first_drawn(page)`: the app's first
  screen is drawn and no call is on its way. `settled(page)` waits until no call the page made is on
  its way (the app counts them in `<html data-calls>`) and two frames have passed. It does not wait
  for an event the stub has yet to send, or a read the page makes 300 ms after one.
- Set the stub up before the page reads it. `app(setup=lambda stub: ...)` runs before the page
  opens, so the first draw is the one the test checks.
  `stub.slow["GET /settings/details"] = [0, 1.0]` holds an answer back (once per request, in order),
  and `stub.act_gate` holds Home's answers until the test sets it again.
- A test that routes the page's requests (`page.route`, to hold or answer one) must open its context
  with `service_workers="block"` (`app(context={"service_workers": "block"})`,
  `request_home(app, workers=False)`). Once the app's service worker controls the page, a request
  the worker passes on is no longer the page's, and the route misses it by the worker's timing. The
  helpers refuse `page.route` on a page whose context lets a worker run.
- A click re-finds its element after a redraw. `scroll_into_view_if_needed`, `bounding_box` and
  element handles do not re-find, so take them once the page is still.
- Check a stub's record (`stub.posts`, `stub.clicks`) with `wait_for`, not a bare `assert`: a switch
  or a button can show its new state before its request reaches the stub.
- Before you call a test stable, run it under stress. The stubs answer each request and send each
  event after a random wait, and Chromium runs each page's CPU four times slower. A test that reads
  too early, or a page that draws a late answer over a new one, fails.
  `python3 tests/webui_stress.py` runs every browser file 15 times that way, eight at once, and
  prints each test that ever failed. `--changed` stresses only the browser files the change can
  affect (a change with no web effect stresses nothing and says so), and
  `--runs 30 tests/test_webui_home.py` (or `--files a b`) narrows it. One run under stress:
  `WEBUI_STRESS=250:4:7 python3 -m pytest -q tests/test_webui_home.py` (the longest wait in ms, the
  CPU slowdown, the seed).

The app's text files have a line budget, enforced by
`test_the_app_stays_small`. The budget is the sum of the grants in
`tests/webui_budget/`. A change that grows the app adds a file of its own
there, named after the change. The file contains one line:
`+N  what the lines buy`. `000-history.txt` holds the grants before that
and is closed. Two pull requests then never edit the same line.

On `main` in the deploying checkout, the post-commit hook copies each commit to the bot's tree. It
runs the wall and the evals. It restarts the bot only when running code changed, and only after any
thread in progress ends. CI lints every pull request once it is ready for review. CI also runs the
web app's browser tests (the `browser` job). A draft pull request runs nothing. A push to `main`
that passes the full tiers is a release. CI signs the next `vX.Y.Z` tag on it. Installs pick it up
within the hour ([docs/updates.md](docs/updates.md)). The patch number goes up by default. `#minor`
or `#major` as a word of its own in the pull request's title or body raises that part. A step each
install's owner must take by hand goes in a line `Owner-steps: <the step>` in a commit message. This
can be the squash commit, or a commit on the branch a merge brings in. The release notes list it. A
pull request body is not read for owner steps, since it can change after the merge. The full tiers
(the wall on Linux and macOS, the Docker wall, the install smoke, the browser files under stress)
run only when a maintainer adds the `full-ci` label, or when the diff touches a platform path (the
macOS and Docker walls), or with Actions > CI > Run workflow on a branch. Run the wall locally
before you ask for it.

### Landing several pull requests

A maintainer can land several pull requests in a set order using the
merge train. The merge train works from any checkout or worktree. It
requires `gh` signed in and git 2.38 or newer:

```bash
scripts/merge-train.sh 101 102 103        # the plan; nothing changes
scripts/merge-train.sh --go 101 102 103   # merge them, in this order
```

The plan simulates each squash merge against the `main` branch as it
would be after the previous pull requests in the set are merged. For each
pull request, it prints whether it merges cleanly, the files where it
will conflict, or that its `ci` check is not green yet. The `--go` flag
squash merges each pull request once its `ci` check is green on its head.
It stops at a red check, showing the failed jobs and the command to read
them. It stops at a conflict, showing the commands to resolve it. It
never resolves a conflict. It stops after `--timeout` (60 minutes). Run
the same command again after a stop. Already-merged pull requests are
skipped. The merge train never arms auto-merge, never pushes, and writes
no working tree. At the end, it prints the `git pull` command that
deploys the changes, without running it.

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
working directory, and deny list. Every command that requires a button
(`send-draft`, `create-event`, `update-event`, `delete-event`,
`schedule-send`, `send-gmail-draft`, `request-confirm`) is refused.
Drafting, reading mail, the ledger, and the scheduling checks all
work. A new session prints its id. To continue the session in a chat
thread, type `adopt session <uuid>` in that thread. To give the
session a room, type `open a channel for session <uuid>`.

## Contributor license

Tacitus is licensed under the GNU Affero General Public License, version
3 only (`LICENSE`). The authors may also offer it under other terms, for
example a commercial license. To allow this, every contribution must
come under these terms:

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
