# Running a lane on Codex

The EA's agent lanes run on Claude Code (`claude -p`, built by
`preprocessor/claude_cli.py`) or on OpenAI's Codex CLI (`codex exec`,
built by `preprocessor/codex_cli.py`, the one builder for a
non-interactive Codex run). Which one is the owner's pick. The evals and
the release suite run the same skills on both.

An install has Claude alone, Codex alone or both, and each is a full
install (docs/SETUP.md, "Claude or Codex"):

- **Claude alone.** Everything runs on Claude, and nothing on this page
  applies.
- **Codex alone.** Everything runs on Codex, and there is no Claude Code
  and no Claude login. What stops with it is the list in docs/SETUP.md,
  "What you do not get with Codex alone". Where this page says that
  Claude takes a turn or a call over, nothing does: the work waits, and
  the line in the chat says why.
- **Both.** The one switch below says which one works, and the other one
  takes over a turn that failed before it changed anything.

## What differs

- **Instructions.** Codex loads no CLAUDE.md. The prompt carries the
  core operating instructions (`prompt_logic.build_claude_md` with
  nothing discovered) ahead of the same framing the Claude run gets
  (`tests/evals/provider.py _claude_prompt`).
- **Tools.** There is no allow list. Codex runs shell commands inside its
  own sandbox: `read-only` reads anywhere and writes nowhere;
  `workspace-write` writes only under the working root (`-C`), the
  `--add-dir` directories and the temp dir (see "Temp files" below). The
  eval sets the root to the run's throwaway EA_DIR, so the test ledger and
  a staged event land there and the code tree stays read-only. Network is
  off inside the sandbox; a live turn's tools reach it through the
  mediator (see "The network" below). Each command line states these
  limits itself (see "What each run states" below). On a Mac the sandbox
  is macOS's own (see "On a Mac" below).
- **Output.** The final agent message (`-o`) is the result; the JSONL
  event stream gives the commands it ran (`command_execution` items,
  reported as Bash tool calls), the files it changed, and the token usage.
- **Login and model.** Codex uses its own login (`codex login`) and the
  model in `~/.codex/config.toml`; `--model` names a Codex model, and
  `default` keeps the local one. Runs spend that account's quota, not the
  Claude subscription. `EA_CODEX_BIN` names another binary (a wrapper or
  a pinned version); the doctor's `EA_CODEX_CLI` names another probe
  script, which only its tests use.

## What each run states

Every Codex command line, a first run and a resumed one, says what the run
may do, over what the account's `~/.codex/config.toml`, its rules files or
a `.codex` folder in the working folder says (`codex_cli.limit_flags`,
`RUN_OFF`):

| Stated | In |
|---|---|
| no network for a command; the exact folders a `workspace-write` run may write | every run |
| no request to leave the sandbox; the account's rules files left out | every run |
| the account's apps, plugins, hooks and memories off; no MCP server; no program started after a turn | every run |
| the working folder is no trusted project, so nothing in it configures the run | every run |
| the hosted web search off | every run but a chat turn and the check of a reply, which have it live |
| the shell, the image viewer, the browser, the computer and the image maker off (`hosted_text.CODEX_OFF`) | the tool-less calls |

The model, the reasoning effort and the provider still come from
`config.toml`. A scheduled run has no web search, as Claude's scheduled
runs have none; the verbs both may use (`fetch_url.py`, `web_browser.py`,
`drive_client.py`) work, through the mediator.

The names are those of the Codex CLI 0.173 and 0.179. A Codex that does
not have one of the features stops before the turn and names it. The run
then starts again without that name and says so on stderr, and the next
runs of the same process leave it out at once. The sandbox, the closed
network and the write folders do not depend on a feature name.

**Instruction files.** A session of either back end loads some files by
their name: a CLAUDE.md, an AGENTS.md, a `.mcp.json`, what a `.claude`,
`.codex` or `.agents` folder holds. The owner's process lists those files
in the run's writable folders before and after each live run
(`preprocessor/instruction_files.py`, one short child as the resident each
time). A new or changed one is reported where the persistence digest
reports, and the owner marks it seen. A folder that is too large or too
slow to read to the end is reported too, once, until a look reads all of
it again; what the look did list there is still compared. Three looks in a
row that give no answer are reported once as well. The digest itself watches Codex's
own folder: `config.toml` and the other `.toml` files, `rules/`, `hooks/`,
`hooks.json`, `skills/`, `prompts/`, `agents/`, `memories/` and the
AGENTS.md files. It leaves out what each run rewrites: the sign-in, the
sessions, the data bases, the caches and the shell snapshots. The skills
that come with Codex are one entry, so an update of Codex is one line.

## Commands

```
python3 preprocessor/codex_cli.py probe        # exit 0 when codex answers a trivial prompt
python3 preprocessor/codex_cli.py version
python3 preprocessor/codex_cli.py accepts      # exit 0 when this codex knows a turn's options; no model call
python3 preprocessor/codex_login.py status     # each account's Codex sign-in
python3 scripts/ea-doctor.py --probe-codex     # one short call on each account's Codex, as doctor lines
python3 tests/evals/run_evals.py --mode full --harness codex --fixture regression-009
python3 tests/release/run_release.py --lane briefing --harness codex --tag codex-check
```

A release run on Codex is scored by the same assertions and judge as a
Claude run and compared only with earlier Codex runs, never with a
Claude baseline.

The probe starts in a new folder under `~/.ea-codex-probe` (mode 700, in
the passwd home of the user who runs it, not `$HOME`), never under /tmp.
Codex takes the folder of a `.git` above its working directory for the
project root and loads the skills in the `.agents` beside it, and any
user can make both in /tmp. The probe is refused when another user can
write a folder above its own.

## The ghost arm

`preprocessor/codex_harness.py` runs Codex beside the production Claude
lanes for a window of days, with nothing posted and nothing written, and
grades it against Claude.

- **Open a window:** `python3 preprocessor/codex_harness.py start --days 7
  [--kinds briefing,chat] [--share 0.5]`. It writes `ghost.codex` in the
  owner-private remote-llm.json. `stop` removes it; `status` and `report`
  read it. `restart` (same options) first moves the last window's turns,
  grades, recorded writes, verdicts and queued jobs to
  `codex-ghost/archive/<from>_<until>/` and forgets the ghost Codex
  threads, so the new window is measured from zero.
- **What is replayed.** `briefing`: after the morning briefing or the
  afternoon update, run-agent.sh hands the exact prompt it gave Claude to
  `enqueue-lane`, with Claude's report as the reference. `chat`: after a
  turn Claude answered in the EA channel, the DM or a room, the bot hands
  the context block and the user's message to `enqueue` (a share of the
  turns, `--share`). Each job runs detached; the production turn never
  waits for it. A chat turn whose message names a deck, a link, a Google
  document, GitHub, Overleaf or a logo is not replayed (`DEFAULT_SKIP`,
  read against the user's words, not a room's preamble): a ghost's
  sandbox has no network and only its page reads go through the mediator
  (see "The network" below). A replay whose commands still hit the
  missing network is recorded as skipped.
- **How a replay runs.** As the resident, never as the owner: Codex's
  sandbox confines writes, not reads, and a model shell started as the
  owner could read the owner's secrets. The working root is a scratch
  EA_DIR under `~ea-bot/.ea/state/codex-ghost/` (inside a root the
  mediator already reads inputs from and delivers outputs to, so a body
  file or a downloaded attachment under it passes the same checks a
  production turn's does) holding copies of the ledger, the project
  store and the briefing, and links to the config, the docs and the
  mediator's queue. The remote writer, the style store and the solver's
  reads (`propose-meeting`, `validate-draft`, `check-attendees`,
  `reschedule-brief`) answer a ghost as they do a production turn, and a
  `--help` runs as the verb's usage alone. The run id starts with
  `cron-ghost-codex-`, so the mail gate treats it as a cron lane, and the
  mediator answers every other verb in place of running it
  (`ghost_answer`): a draft verb in the real verb's JSON with a synthetic
  draft id (`ghostdraft-...`), so the turn goes on as in production, and
  an archive or a snooze with `{"status": "recorded"}`. Each call, with a
  draft's body, is written to `recorded-writes.jsonl` and never executed.
  A read of a ghost draft id answers from that record. Network is off.
- **One thread per replay.** A chat replay runs the fresh prompt the bot
  built for the turn (it carries the thread's history) on a new Codex
  thread and a new scratch, both gone after the turn. A resumed ghost
  thread carried earlier turns' stub answers into later turns.
- **Records and grades.** `turns.jsonl` holds Claude's output, Codex's
  output, its commands, usage and timing. `grade` runs the ghost week's
  judge (Sonnet as ea-bot, or `--judge remote`): a briefing is `same`,
  `minor` or `major` with the items missing, extra or wrong; a chat turn
  is `send`, `edit`, `wrong` or `none` with problem kinds, and Claude's
  reply gets the same grade. The chat judge counts a recorded draft call
  with a body as the draft; the briefing judge gets the user's zone and
  reads a UTC time and its local twin as one fact. `report` gives the
  verdict per kind against `PASS` (GO, NO-GO, NOT ENOUGH DATA), the wrong
  and major lists and the judge's enhancement lines. Chat is measured
  against Claude on the same turns: Codex's send share may trail
  Claude's, and its wrong share exceed Claude's, by at most 10 points.
  `final` writes the verdict files that `gate` reads. The verdict is a
  measure: no lane asks for it before it runs on Codex.
- **Quota.** `limits` reads the account's 5-hour and weekly windows
  through `codex app-server`; `enqueue` skips, and records the skip, once
  a window passes `QUOTA_STOP`.
- **Setup.** `deploy/enable-codex.sh` as the owner, once: it copies
  the owner's Codex package into ea-bot's space, writes ea-bot's
  config.toml, signs ea-bot in with a device code and probes. The copy
  keeps the package's layout (`~ea-bot/.local/codex-vendor/bin/codex`,
  with `codex-path/` beside `bin/`): only from there does Codex put its own
  `rg` on a command's PATH. The step also makes the folder of a turn's
  last message (`~ea-bot/.local/state/ea-lanes`); Codex starts no turn
  when that folder is missing. The updater keeps the copy as new as your
  own Codex (docs/updates.md, "Codex"). The step can also be run again by
  hand; it keeps the model and the effort in ea-bot's config.toml, unless
  `EA_CODEX_MODEL` names another model.
- **Sign-ins.** Each account has its own: ea-bot's runs the chat and the
  scheduled work, and yours sorts the mail where Codex has that task.
  `codex login status` reads a file, so a sign-in that was ended elsewhere
  still reads as good. Each run in an owner process therefore records a
  refusal (`preprocessor/codex_login.py`, `codex-runs.json` in the owner's
  logs), and a run that answers clears it. In Docker the bot's container does
  not have your sign-in, and Settings, Models goes by that record. The doctor (`ea-bot: Codex
  login`, `your Codex login`) and the sentinel read both, and name the
  account and the command. The owner signs in again from the chat with
  `connect Codex` (`preprocessor/hosted_signin.py`; docs/security-model.md,
  "AI sign-in from the chat"). A turn starts a new Codex, so the next
  message uses the new login. A spent limit or an outage is not a sign-out
  (`preprocessor/hosted_failure.py`).

## Production

With both set up, the owner moves every task to Codex, and back, with one switch: "Which
AI does the work" at the top of the web chat's Models page, or `model_routing.py
set-hosted codex|claude` (the routing table's `hosted_default`,
docs/model-routing.md, "The hosted model: one switch"). A task can be
set apart from it (an override). `chat` and `scheduling` then run their
lanes on the `codex` tier, `briefing`, `audit` and `digests` run their
lane on Codex as below (`model_routing.py harness`), and `tagging`, `thread_state` and `review` make their
tool-less call on Codex ("Tool-less calls" below). `mail` and `drafting`
have no hosted model of their own: the model that runs the turn reads
the mail and writes the reply, so on a Codex turn that is Codex.

The code that runs a turn or a call on Codex is the harness: the bot's
`_HARNESS_TURNS` (`codex_turn.run_turn`), `hosted_text.CALLS`
(`hosted_text.codex`), the lane runner in `run-agent.sh`
(`codex_harness.py run-lane`) and this page's modules. Everything else
asks `model_routing` by class (`is_hosted`, `is_base`, `for_model`) and
finds Codex by its entry in `ea_config.HOSTED_MODELS`, so a second model
on the Codex CLI is one more entry there.

**Scheduled lanes** (the briefings, the weekly audit, the digests) run on
Codex when the routing table's hosted model for the lane's task is Codex:
the switch in Settings says so, or Codex alone is set up on this computer
(docs/model-routing.md). `run-agent.sh` asks `model_routing.py harness`
once, before it builds the prompt. That is the only way to choose, and no
comparison holds a lane back. A lane on Codex is
`codex_harness.py run-lane --live` as the resident
against the real EA_DIR, from `~/.ea/state/codex-lane` (`LANE_CWD`, made
as the resident, mode 750), writes confined to its state and docs, the
same output handling, and the same prompt less the Claude lane's fifth
rule (one granted command per shell call, `EA_LITERAL_COMMANDS`): Codex
has no allowlist to match a command against. The Claude lane starts in the
resident's home; the Codex lane does not, because Codex makes its working
directory writable (see "Temp files"). The prompt names every file by
its full path, and a line after it says where the Codex run starts.

What Codex wrote goes through the checks of a Claude run
(`CODEX_LANE` in `run-agent.sh`):

- **Validation and one retry.** A text that is no report gets one more
  run on Codex with the same retry notice and the same time limit, under
  the label `<agent>-retry` in the work record.
- **The open-claim audit.** A row that the draft calls open and that has
  evidence against it gets a verdict, and the draft one rewrite. Both are
  tool-less calls on the hosted model of the `review` task
  (`open_claims_audit.py ask`). With no answer from any model the draft
  posts as it was.
- **A run that failed.** The post is one line that names the agent and
  Codex, the reason, and what to do about it (`hosted_failure.py`). The
  program's own error is in the run log alone. A usage limit, a
  workspace that is at its spending cap or out of credits, a missing
  sign-in and a missing program get no second run, since it would meet the
  same. For such a workspace the line says that its owner can raise the cap
  or add credits. A busy service (HTTP 429, too many requests or tokens in one
  minute) gets it. No other model does the work a second time. The run
  counts as failed, so a list digest leaves its mail in the inbox for the
  next run.

**Chat turns** (`preprocessor/codex_turn.py`): the arm `codex` runs a
chat turn on Codex as the resident. The bot builds the turn's fresh
prompt as it does for Claude, and `run_turn` sends it, behind what a
Claude run would load by itself, to a new Codex thread (`codex exec`;
see "No resume" below), with writes confined to the folders a Claude
turn writes and the run id the bot minted, so drafts and staged events
surface as after a Claude turn. Every chat lane gets the arm with the
switch at Codex, a topic with `use codex`, one message with `@codex`, a
lane with `tiers.lanes` in ea-config.json while no switch is set; the
footer says "EA · Codex". `@claude` or `use claude` sends a turn or a
topic back to Claude whatever the switch says, while Claude is set up. A
harness error or an empty answer hands the turn to Claude, with two
exceptions: Codex alone is set up on this computer, or the run had
already started work (it ran a command that can change something, changed
a file, or used a tool the bot does not know;
`hosted_failure.Watch`). Codex can make its calls from a short script, the
tool `exec`. The script alone is no such tool, because each call in it has
an event of its own. A run that used a script counts as started when it ends
with the script or a command still open, or with no `turn.completed` or
`turn.failed` event (a time-out, a crash). So does a run in which Codex says
that it dropped events. Then the turn ends, and its line names Codex,
the reason and what to do. The same function with `live=False` is the ghost's chat path:
the production path with posting off (a scratch EA_DIR per thread, the
real path replaced in the prompt, the mediator recording every write,
the staged files read back for the judge). The email-author subagent
has no Codex twin: a turn that needs it uses `email_writer.py` (the
remote writer), or Codex writes the text itself by
docs/ea/drafting-voice.md. That covers email bodies, letters and
reviews, and the guides for each say so.

**Images in mail.** A turn reads an image on a message (a picture the
body shows inline included) with `mail_actions.py describe-attachment`:
the mediator fetches it and the owner's local image model reads it, so
the turn needs no file and no network. When no model reads images, the
same verb with `--output <EA_DIR>/state/<name>` saves the picture there
(the mediator delivers it as the resident; outside sealed mail only), and
Codex's `view_image` tool opens it: the sandbox confines writes, not
reads. `view_image` is on in chat turns (it is off only in the tool-less
calls, hosted_text.CODEX_OFF), and the Codex suffix names both ways.

**What Claude Code loads by itself.** A Claude run loads the instruction
files on its path (CLAUDE.md, CLAUDE.local.md, .claude/CLAUDE.md from the
root down, and the resident's ~/.claude/CLAUDE.md) and the first 200
lines of its project's MEMORY.md, so the bot's prompt leaves out what it
loads. Codex loads none of them. `codex_turn.context_block` puts the same
set ahead of each Codex prompt, for the directory the Claude run would
have used (`claude_cwd`: the deployed tree, or the lane directory of the
scheduling and slim reply prompts, which loads nothing). Files are read
as the resident (resident_io). The memory is read-only to Codex, as
`resident_write_paths.STEERING_RULES` make it to every Claude lane; a
standing rule of the user's goes to `preferences.py add`.

**What a live turn may write.** A Claude turn's Write and Edit tools may
change only the `resident_write_paths` paths, and its allowlisted scripts
write with the resident's own permissions. Codex's sandbox confines every
write, the scripts' included, so a live turn's writable folders are those
paths plus the scripts' folders (`SCRIPT_WRITE_DIRS`: logs and uploads)
and its temp dir. It runs in `~/.ea/state/codex-live` (mode 750): Codex
makes its working directory writable and cannot start in the read-only
deployed tree.

**Temp files.** By default Codex's workspace-write sandbox also makes
/tmp and `$TMPDIR` writable. In every folder a run may write it mounts
`.git`, `.agents`, `.codex` and `.aws` read-only, and it makes an empty
folder for each one that is missing and removes it when the command
ends. A command that does not end cleanly (its process group killed)
leaves those folders. An empty `.git` in /tmp makes Claude Code and Codex
take /tmp for a project root for every run below it, whoever owns the
run: the eval guard (`tests/evals/provider.py scratch_parent`) refuses a
scratch dir under it, and Codex loads the skills in the `.agents` beside
it. So no Codex run as the resident writes /tmp: a live turn, a ghost
replay and a live lane get `~/.ea/state/codex-tmp` (`codex_harness.CODEX_TMP`,
made as the resident, mode 750, entries kept for a day after their last
change) as their temp dir (`codex_cli.temp_flags`: /tmp and `$TMPDIR` are
no roots, the folder is one, and the commands get it as TMPDIR, TMP and
TEMP). It sits in the state, which the mediator accepts files from, as
it did /tmp. An eval run on Codex gets a `tmp` folder in its own
throwaway EA_DIR. A working directory is a writable root too, with the
same guard folders, so no Codex run as the resident starts in the
resident's home: a `.git` left there would sit above every Claude lane
folder (`~/.local/state/ea-lanes/<lane>`), and the whole home would be
writable to the run.

The config folder is not a root (`NO_WRITE_DIRS`): a folder root would
cover `ea-config.json`, `github.json` and `CLAUDE.install.md`, which
steer every later run. The two verbs that write there from a
turn, `preferences.py add|calibrate|retire` and `onboarding.py answer`,
meet a `PermissionError` in the sandbox and stage the write instead
(`~/.ea/state/preferences-staged.jsonl`, the argv and the run id),
answering `{"status": "staged"}`. After the turn the bot runs
`preferences.py apply-staged` as the resident, outside the sandbox, with
the user's message of that turn on stdin: a rule or an answer is applied
only when the words it quotes (`--quote`, `--text`) are in that message,
so a rule lifted from a mail body is refused and kept in
`preferences-staged-refused.jsonl` with the reason; a calibration or a
retirement carries no quote and is applied as it is. The turn's record
carries the outcome (`preferences`). A privacy rule, a privacy
onboarding answer and a tier promotion (`autonomy_tiers.py promote --task
<task> --tier <tier> [--contact <addr>] --quote "<words>"`, CLAUDE.md
rule 12) are not part of that replay, which runs as the resident: in
every lane they stage into `~/.ea/state/owner-staged.jsonl`, and the bot
applies them after the turn as the owner, on the owner's own words
(`owner_staged.py`), Codex and Claude turns alike.
A close or a reject on the user's word (`ledger.py close|reject
--user-said`) writes the ledger directly, as a claim under the turn's run
id; after the turn the bot checks it against the user's own messages in
the conversation (`ledger.py check-claims`), as for a Claude turn.

**The network.** The sandbox has none, and a live turn needs none of its
own. Each tool that reaches the web hands its call to the mediator
(`ea-mail-mediator.service`, step 7 of setup), which runs it outside the
sandbox and answers with the tool's own output and exit status:

| The turn runs | Where it runs | As |
|---|---|---|
| mail, calendar, `drive_client.py`, `scheduling_engine.py`, `email_writer.py` | the mediator | the owner, who holds the tokens |
| `web_browser.py`, `poll_filler.py` | the mediator's browser worker | the resident |
| `fetch_url.py`, `booking_link.py`, the `site_tools.py`, `overleaf_tools.py` and `doc_review.py` git steps | the mediator's resident worker | the resident |
| a plugin's own script, through `plugin_run.py <script> <args>` | the mediator's resident worker | the resident |

The last two rows are `mail_mediation.RESIDENT_NET` and `plugin_run.py`.
They hold no owner credential, so the mediator starts them as the
resident (`sudo -n -u ea-bot env -i ...`) with an environment it builds
itself, in the turn's working directory: the child has the access a
Claude turn's command has and the same egress policy
(`resident_netpolicy.py` matches the user, not the process). Only a
command inside the sandbox forwards (Codex sets
`CODEX_SANDBOX_NETWORK_DISABLED=1` there); a Claude turn, the owner's
shell and the mediator's own child run the tool in place. What holds:

- The gated verbs stay gated. `site_tools.py publish` and
  `overleaf_tools.py push` are not in the table and take the owner's
  one-time token. A forwarded `site_tools.py commit` or `revert`
  stages `pending-publish.json` itself and answers `publish_staged`, since
  the turn cannot stage a card for a commit made outside it.
- A plugin script runs only when a Claude turn may run the same command
  line: it matches a plugin tool grant (an enabled plugin whose files
  match the lock) and no denial of the plugins or the core deny lists
  (`plugin_registry.script_call_error`). The sandbox cannot change a
  plugin's code: of a plugin's folder only `state/` is a write root, and
  no grant names a file there.
- Four resident calls run at once; a fifth answers 3 with "busy; no action
  started". A core call is stopped after 300 s and a plugin script after
  600 s, with exit 3 and "its state is unknown", so the turn checks before
  it tries again. The audit log has one line per call.
- A ghost replay forwards a page read only. Every other resident call is
  recorded for the judge and not run.
- The run's limits are the same as on Claude (security-model.md, "The
  limits of a run"). A scheduled run has the page read, the booking links
  and its plugins' own scripts; the git steps and the deck routes are for a
  run you asked for.
  The check that reads a reply before it posts can read and change nothing,
  and it runs no plugin script. With drafting off, no run writes a draft.

A turn's own commands (`curl`, `git`, `pip`, a script it wrote) still
have no network, and the Codex suffix says so. Codex's own `web_search`
tool is on in a chat turn and in the check of a reply, and off in every
other run. The provider runs it, so the sandbox stays closed.

**With no mediator** (an install that skipped mail mediation) nothing
forwards, and the earlier arrangement stands: the bot fetches the links
of the message before the turn (`pages_note`), refreshes the site clones
(`site_tools.py prefetch`) and the doc-review copy, the sandboxed status
and preview read those cached refs, and `commit`, `pull` and `revert`
stage for a replay after the turn, as the resident, with the normal
conflict, content and safe-git checks; a successful commit stages
`pending-publish.json`. Settings then shows the limit under the chat
task (`model_routing.harness_limit`). On a mediated host the refresh
before the turn still runs, and the note is absent.

**No resume.** `codex exec resume` drops the writable roots: the resumed
turn's sandbox policy has none, `-c sandbox_workspace_write.writable_roots`
is ignored, and resume takes no `--add-dir` (verified on 0.166). Every
turn is a new Codex thread on the bot's fresh prompt, which carries the
chat thread's history; the registry keeps the last thread id and the turn
count.

## On a Mac

Codex confines a command on a Mac with Seatbelt (`/usr/bin/sandbox-exec`),
under the same settings as on Linux and with the same result: a command
writes only in the folders the turn names and has no network, loopback
and DNS included. It reads what ea-bot may read, as on Linux: ea-bot
cannot read your home, and that comes from the two accounts, not from
Codex.

Nothing goes around it. macOS does not let a sandbox start another one,
so a Codex turn runs in no profile of ours; inside one, Codex can run no
command at all. So the whole claim rests on Codex's own sandbox, and
`preprocessor/codex_confined.py` tests it, with no sign-in and no model
call. It runs one command through `codex sandbox`, with a live turn's
settings and ea-bot's own `config.toml`, and tries what a turn may not
do: write beside its folder, in ea-bot's home, in its Codex settings, in
/tmp, in the system's temp folder and through a link; reach a program on
the Mac over TCP, UDP and a socket file; reach the internet and look up a
name. The same command runs once outside the sandbox, so an attempt that
fails there too counts as no proof. The program it tries over TCP listens in
the range that ea-bot's firewall lets it connect to. `deploy/enable-codex.sh` runs it
on the new copy, which waits with its new settings in folders of its own
(`~ea-bot/.local/codex-vendor.new` and `codex-settings.new`), before that
copy takes the place of the one in use. When it does not pass, the step
removes the new copy, stops before the sign-in and runs the check on the
Codex ea-bot had before, if any:

- **It passes:** it stays, with its settings.
- **A command got out of the sandbox** (exit code 3): it is removed.
  ea-bot's sign-in is kept. Work that it started before goes on until it
  ends; a restart of the Mac stops it at once.
- **No clear answer** (a time-out, a failed `sudo`, a check that cannot
  tell): it stays, and the step says to run it again and, when Claude is
  set up, to use Claude until it passes.

With Codex alone there is no other AI to do the work on a Mac where the
check does not pass. Update macOS and Codex and run the step again, or add
Claude with `bash scripts/install/ea-bot-token.sh`.

The check also decides about the Codex in your own account, which sorts
your mail when Codex is the pick for that. The step removes
`~/.ea-private/codex-checked` before the check, and writes it after a pass:
the path and the SHA-256 of the Codex it checked. Mail sorting starts that
Codex and no other. After you update Codex, the record is not true until the
updater has checked the new one (docs/updates.md, "Codex"), or you run the
step again. While there is no record that is true, after a refusal or a stopped
check, Claude sorts the mail; with Codex alone the mail is not sorted until
the check passes, and the doctor says so. A run with `EA_CODEX_SRC` set to a Codex that
is not the one your account starts gives no record, and the step says so.
Scheduled work can start another Codex than your terminal does (Homebrew's
comes first). The step then names it, with the command that checks it.
When the old record cannot be removed, the step stops before the check.

Ctrl-C before the new copy is in place ends the step and leaves what ea-bot
had. A run that was killed between the two moves leaves the old copy in
`codex-vendor.old`, and the next run puts it back first.

While Codex is the pick and ea-bot has none, the scheduled work on it (the
briefing, the weekly check, the digests) fails, and a chat goes to Claude
when Claude is set up. Then put Claude back with `python3 preprocessor/model_routing.py set-hosted
claude`; the step and the doctor print it with the full path of a Python
that is new enough. A task set to Codex on its own stays on Codex after
that: `set-hosted --clear-task <task>`, or the Settings page.

The doctor runs the check each time (`codex: sandbox`). A FAIL there means:
put Claude back if you have it, then update macOS and Codex and run the step again. A WARN
says that a task is set to Codex and ea-bot has none. CI runs the check
against a real Codex on a Mac (`tests/test_codex_confined.py`, the
`sandbox-live` job).

What else differs on a Mac:

- **How it starts.** `~ea-bot/.local/bin/codex` is a two-line script that
  starts the copy; on Linux it is a link. A Mac program sees the path it was
  started by, so through a link Codex looks for its other programs in
  `.local/bin` and runs no command. The step finds your Codex from npm,
  Homebrew or Codex's own installer. A turn starts that script by its
  path (`codex_cli.resident_program`), since ea-bot's PATH also holds
  Homebrew's folders, where your own Codex can be.
- **Python.** Apple's `/usr/bin/python3` is 3.9, too old for the tools, so
  the resident's PATH names the Python the chat service's PATH leads with,
  else Homebrew's, before the system folders
  (`codex_harness.resident_path`), and the step refuses a Mac with no
  Homebrew Python from 3.10 to 3.14.
- **The shell.** A turn's commands run in a shell that is no login shell
  (`codex_cli.shell_flags`): macOS's login files put `/usr/bin` first
  again.

Not shown yet: a finished sign-in, and with it the probe's answer and a
turn on a real model. The step was run on a Mac up to the sign-in's link
and code, and a live turn ran there against a stand-in for the model.

## Tool-less calls

Three routing tasks make one tool-less call to a hosted model and read
its text: `tagging` (`mail_tagger`), `thread_state` (`web_thread_state`)
and `review` (the briefing's pre-send review, the verdict and the rewrite
of the open-claim audit, the nightly reconcile and the backstop on local
scheduling writes). Each goes through
`preprocessor/hosted_text.py`, which asks the routing table for the
task's hosted model. On Codex the call is `codex exec` with every tool
off (the shell, the image viewer, the browser, the computer, the image
maker and the web search, besides what is off in every run), read-only and
ephemeral, on the account's own model. A
run that executes a tool anyway counts as no answer.

- As the resident by default, in an empty working folder of its own
  (`~/.ea/state/codex-text`, mode 750), as Claude's `_run_claude` runs:
  the review and the thread states read records, not mail text.
- As the owner for the tagger, whose prompt carries the mail text: that
  text stays in the owner's processes, as it does for the tagger's Claude
  run. The owner's binary is `EA_CODEX_BIN`, `codex` on PATH, or the
  one in `~/.local/bin` or under `~/.nvm` (cron's PATH has neither), with its own folder put
  on PATH for `node`. On a Mac the call starts only the Codex that passed
  the setup step's last check (`~/.ea-private/codex-checked`, "On a Mac"
  above). Without that record, with another Codex first on PATH, or after
  an update of Codex, Claude sorts the mail, when it is set up.

A Codex call that gives no answer (a harness error, a timeout, an empty
reply, a tool call) hands the call to Claude once, when Claude is set up,
and the run log says so. With Codex alone the call has no answer: the
tagger tries the message three times in all, and a review that did not run
says so. `python3 preprocessor/hosted_text.py probe [--as-owner]` makes one
call.

## Not covered

Sessions (`--resume`), subagents and MCP connectors are Claude Code
mechanisms with no Codex twin here: every Codex turn is a new thread, an
email body comes from `email_writer.py` or the turn itself, and a
connector's work goes through the script that does the same job
(`drive_client.py` for Drive, `mail_actions.py` for mail). The plugin
tool grants and denials hold for a script run through `plugin_run.py`;
a script a turn runs by its own name stays inside the sandbox, with no
network. The `mail` and `drafting` tasks have no hosted choice of
their own: hosted there means the turn's own model
(`model_routing.allowed`).
