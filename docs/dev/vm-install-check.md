# The install check on a test machine

`scripts/dev/vm_install_check.py` runs the clean install and setup on a
disposable virtual machine over SSH, step by step, the way a new person
takes them ([INSTALL.md](../INSTALL.md), the `/setup` skill), and writes a
report of each run. Every operating system gets the same step ids, so the
reports of several machines line up as one table: one column per machine,
one row per step.

It runs from your development machine. It never runs against the machine
it runs on, and it needs a machine that may be changed and wiped.

## What it needs

- A test machine you can reach with `ssh user@address` and a key (no
  password: the harness never types one), whose account has passwordless
  `sudo`. A virtual machine with a snapshot is best.
- Nothing of yours on it. The harness sends only the made-up answers file
  (`tests/install/answers-assistant.json`; every address in it must be at
  an example domain, or the harness stops), two small scripts of its own,
  and, with `--local`, a git bundle of your committed work.
- No account of any kind: no Microsoft, Google, Claude or chat sign-in.
  The steps that need one end as **person** steps, by design.

## Commands

```bash
python3 scripts/dev/vm_install_check.py --host admin@<address>                    # main, the assistant mode
python3 scripts/dev/vm_install_check.py --host admin@<address> --ref <branch>      # a pushed branch or a tag
python3 scripts/dev/vm_install_check.py --host admin@<address> --local .           # your committed, unpushed work
python3 scripts/dev/vm_install_check.py --host admin@<address> --mode reviewer --wall
python3 scripts/dev/vm_install_check.py --host admin@<address> --reset --disposable
python3 scripts/dev/vm_install_check.py --list-steps --target ubuntu-24.04
```

| Option | Effect |
|---|---|
| `--host` | The test machine, `user@address`. Localhost, a loopback address and this machine's own names are refused before connecting; once connected, a machine with this machine's id or host name is refused too. |
| `--ref` | The branch or tag the target clones (default `main`). |
| `--local DIR` | Send the commits of the worktree `DIR` since `origin/main` as a git bundle, in place of `--ref`. Uncommitted changes are refused, so a report always names a commit. |
| `--mode` | `assistant` (default), `reviewer` or `collaborator`. |
| `--models` | `claude` (default): the person has no AI program yet, and setup installs Claude Code. `codex`: the person has Codex and no Claude, played by a made-up Codex (`tests/install/fake-codex.sh`), and no step may ask for Claude. |
| `--answers` | Another made-up answers file (the keys are in [install-testing.md](../install-testing.md)). |
| `--target` | Force a target from the table below; by default the facts pick it. |
| `--wall` | Also run `python3 tests/run_wall.py` on the target. |
| `--only a,b` | Run only these steps (`facts` and `safety` always run). |
| `--disposable` | The target may be changed and wiped even when it holds a Tacitus install or its data. Without it, such a target is refused, with what was found. |
| `--reset` | Remove what a run installed (with `--disposable`), then check nothing is left. |
| `--out DIR` | Where the reports go on this machine (default `vm-reports/`). |

## The steps

Each step has a stable id, the exact command (in the report), a time
limit and one of four results: **pass**; **person**, where it stopped at a
point only a person can pass, which the step declares in advance; **fail**,
with the last lines of output in the report (for the `root` step also the
own lines of each unit or audit script it reports as failed); **skip**, when it does not
apply or a step it needs did not pass. The run exits 0 only when no step
failed.

| Id | What it checks | May stop at a person |
|---|---|---|
| `facts` | OS name and version, CPU, memory, free disk (at least 4 GB), the system Python, git | |
| `safety` | The target is not this machine and has no Tacitus install or data (or `--disposable`) | |
| `prereqs` | What `install.sh` asks for, installed the way its hint says (on a Mac, `brew install python@3.12`) | Homebrew, the Command Line Tools, sudo rights |
| `fetch` | The code, cloned to `~/ea-system` | |
| `codex-program` | `--models codex` only: the made-up Codex is on the machine as the person's own, and no other AI program is | |
| `install-check` | `./install.sh --check` | |
| `install` | `./install.sh --no-launch`: the AI program and the Python packages; with `--models codex` it finds Codex, asks nothing and records it. Setup itself starts with `claude "/setup"`, which needs a Claude sign-in, so the harness runs setup's own commands next | |
| `setup-mode` | `scripts/install/setup.sh --profile <mode> --acknowledged` (the skill's section 1) | |
| `setup-questions` | Each setup phase from the made-up answers (`user_init.py --answers`, the skill's sections 2 to 6) | |
| `doctor-setup` | The doctor after setup: its only FAILs are the ones the root step and the accounts fill | |
| `root-plan` | `sudo bash deploy/apply-host.sh --plan` | |
| `root` | The one root step, driven by `expect`: each value on its one screen typed back as shown, then yes | ea-bot's Claude sign-in (a browser and a Claude account); on a machine with no Tailscale, the web chat's `web-serve` unit. With `--models codex` the first of these is a failure |
| `codex` | `--models codex` only: `codex login --device-auth`, the person's own sign-in, then `bash deploy/enable-codex.sh`, which puts Codex on ea-bot's account and signs it in | |
| `root-again` | The root step a second time: it runs nothing but the person steps, and a listing of what the root step owns (the service files, the sudoers rules, the private settings, the account, the service process ids, the cron lines) is the same before and after | the same |
| `doctor` | `scripts/ea-doctor.py --profile <mode>`: its only FAILs are the three no account can fill ([install-testing.md](../install-testing.md), "Expected misses") | |
| `first-run-services` | The mediator, and in a chat mode the bot, are running | |
| `first-run-webchat` | The web chat answers on `127.0.0.1:8470/chat/` (chat modes) | |
| `first-run-briefing` | `./run-agent.sh morning-briefing --now` completes, or stops at the first account it needs | the Outlook sign-in |
| `owner-steps` | `--models codex` only: `scripts/install/owner_steps.py list` names both Codex sign-ins, and nothing of Claude | |
| `codex-alone` | `--models codex` only: Codex is the one model on record and does the work, and neither account has a Claude program | |
| `wall` | `python3 tests/run_wall.py` with the install's Python, as CI runs it: its test tools installed, `HOME` and `EA_DIR` pointed at empty folders (`--wall` only) | |

On a machine with no accounts, a clean run ends with `root`, `root-again`
and `first-run-briefing` as person steps and every other step passed; a
machine with no Tailscale (a CI runner) also stops `root` at `web-serve`. The
first report's wall had one failure, a check of the installed Claude Code's
wording that only a machine with Claude Code runs (#785).

With `--models codex` the output of every step but `wall` is also searched
for a request for Claude: a sign-in, a login command, a start of the program
or its install.
One hit fails the step, with the line in the report. The made-up Codex says
it is signed in once `codex login` has run, answers OK to setup's test
question and, on a Mac, runs a command under the system's own sandbox so
that the sandbox check passes. It proves the steps of setup, not the
answers or the sandbox of the real Codex.

## What differs between systems

The steps are the same everywhere; the differences are data in the
script. `TARGETS` names each system and version, how to recognise it from
the facts, and its prerequisites, each with its check, the command the
harness runs to install it, or a hint for a person. `FAMILIES` holds what
every version of one system shares: the service account's home, how to
read a service, the files the root step owns and what `--reset` removes.

| Target | Family | Run on a real machine |
|---|---|---|
| `macos-26` | macos | yes: [the first report](vm-install-check-macos-26.md) |
| `macos-15` | macos | not yet |
| `ubuntu-22.04` | linux | not yet (CI runs the unit wall and the mediator's sandbox there, not this check) |
| `ubuntu-24.04` | linux | yes, by CI: `install-check-linux (ubuntu-24.04)` |
| `ubuntu-26.04` | linux | yes, by CI: `install-check-linux (ubuntu-latest)`, which is 26.04 today |

A new system is a row in `TARGETS` (and a family when its tools differ).
CI runs the steps, the root step included, on a fresh Ubuntu 24.04
machine, a fresh `ubuntu-latest` machine and a fresh Mac
([In CI](#in-ci)), so no one keeps a Linux virtual machine for it.
`tests/test_vm_install_check.py` runs every step against a scripted Ubuntu
machine on each pull request. The test Mac can run on a schedule
([Scheduled run](#scheduled-run)).

## The reports

Each run writes `<time>-<target>-<mode>.json` and `.md` (with `-codex` after
the mode for `--models codex`) under `--out`: the
machine's facts at the top (no host name, no address, no machine id), then
one row per step, then the command and the last lines of each step that
stopped. The JSON has the same rows as data. The last line printed is the
verdict, for example `PASS: 13 passed, 3 stop at a person, 0 failed, 1
skipped`.

## Reset

`--reset --disposable` removes what a run installed, so a machine without
snapshots can be used again: the Tacitus cron lines, the services and
their launcher, the web chat's `tailscale serve` line, the sudoers rules,
on a Mac ssh's `DenyUsers` drop-in, ea-bot's lines in the cron and `at`
deny files and its network policy (the boot job, the pf anchor's rules and
enable reference, the rules file and the loader), `/opt/ea-system`, the
`ea-bot` account, group and home, `~/.ea`,
`~/.ea-private`, the checkout, the Python shim, the Claude Code that
`install.sh` installed and the made-up Codex with its sign-in. Then it checks that nothing of Tacitus is left.

It does not remove: the Python the `prereqs` step installed and the
packages pip put into it, Homebrew and the Command Line Tools (or the apt
packages on Linux), the privacy permissions macOS recorded, and Claude
Code's own settings (`~/.claude`, `~/.claude.json`), which may predate the
run. A snapshot restore is the only full reset.

## A machine on your private network

When the test machine is on your tailnet, the root step publishes its web
chat there (`tailscale serve`), as it does on a real install. The chat has
a made-up login, so no one can sign in, and `--reset` turns the line off.
Keep the machine off any network that reaches a live install.

## In CI

`--ci` runs the same steps on the machine it is started on, through a
local runner, and only when that machine is a GitHub-hosted runner
(`GITHUB_ACTIONS=true`, `RUNNER_ENVIRONMENT=github-hosted`, a workspace);
anywhere else it refuses with exit 2 before it changes anything. The
runner is a disposable machine, so `--disposable` is implied, `--host`,
`--local` and `--reset` are refused, and the code under test is the
runner's own checkout (a pull request's merge commit), cloned as a new
person's checkout.

`.github/workflows/ci.yml` has three jobs, `install-check-linux`,
`install-check-macos` and `install-check-codex`. The Linux job runs twice, on `ubuntu-latest` and on
`ubuntu-24.04`; the macOS job runs on `macos-latest`; the Codex
job is the check with `--models codex`, on `ubuntu-latest` and on
`macos-latest`. All three run on a push to main, on a pull request with the `full-ci` label and on Run workflow, and
never on a plain pull request.
Each job's summary holds the report table, and the report files are kept as
the artifact `install-check-<runner>` (`install-check-ubuntu-24.04`; the Mac's
is `install-check-macos`, the Codex job's `install-check-codex-<runner>`). On a runner with no accounts a clean
run ends as the table above says: `root`, `root-again` and
`first-run-briefing` stop at a person, every other step passes.

The guard's refusal is unit tested from the real environment; its accept
path is proven only by these jobs.

## Scheduled run

`scripts/dev/install_check_scheduled.py --target <name>` is the call for a
scheduler. One run resets the test machine, runs the check against it,
keeps the last reports (`--keep`, default 8) in
`~/.ea-private/install-check/reports/`, writes one line to
`~/.ea-private/logs/install-check-<date>.log` and records the verdict in the
record of scheduled runs, job `install-check`. The status light shows one
warning entry, "Install check failed", with the failing step ids, until a
later run is green. It posts nothing to the chat and pushes nothing.

The target is a name in `~/.ea-private/install-check-targets.json`, a file
only its owner can write (the wrapper refuses another):

```json
{"targets": {"test-mac": {"host": "user@address", "mode": "assistant", "ref": "main",
                          "restore": "optional command that restores the machine's snapshot"}}}
```

Only `host` is required. With no `restore`, the harness's own
`--reset --disposable` runs. The address stays in that file: the log, the
reports and the status light carry the name and the step ids.

It skips, with one line in its log and no record, when the machine does not
answer a key sign-in or other heavy runs hold every slot of the machine's pool
(`tests/heavy_lock.py`); a reset that fails, or a harness that refuses,
records nothing either.

Installing the schedule is an owner step. One line, weekly on Sunday at
03:00, in the owner's crontab and in `crontab.master` beside it:

```
0 3 * * 0 python3 /home/crh/ea-system/scripts/dev/install_check_scheduled.py --target test-mac >/dev/null 2>&1
```
