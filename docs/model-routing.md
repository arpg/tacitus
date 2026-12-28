# Model routing: one table, task by task

- **Status:** built in part (2026-10-31). The table, its two floors, the
  web chat's Settings screen, the `routing` chat command and the doctor's
  `model routing` row are in `preprocessor/model_routing.py`, with
  `ea_config.get_routing` and `tests/test_model_routing.py`.
  [llm-lanes.md](llm-lanes.md) section 1.1 is the reference for what the
  code does. This page keeps why the table exists and what it means on a
  Mac. A part marked **Not built** is design the code does not have.
- **Asked for by:** the user who asked for the macOS native backend
  ([macos-native-accounts.md](macos-native-accounts.md)): with mail and
  calendars kept on the Mac, the next question is which model reads them.
- **Builds on:** the remote layer's switches ([llm-lanes.md](llm-lanes.md)
  section 1), the chat tiers (`model_tiers.py`, llm-lanes section 2.16)
  and the stakes rule.

## Words

- **local**: the OpenAI-compatible endpoint in `<private dir>/remote-llm.json`
  (`remote_llm.py`), and the `local` tier in chat. "Local" means the owner
  chose where it runs: on the Mac itself, on the owner's own server, or on a
  colleague's machine. The endpoint must use https. A model on the same Mac
  sits behind a TLS proxy (`tailscale serve`, Caddy).
- **hosted**: Claude through Claude Code, Codex through the Codex CLI, or
  Antigravity through Google's `agy` CLI. The `hosted_default` switch picks
  the provider for tasks it supports. The `hosted` map overrides that pick per
  task.
- **auto**: the remote layer's switches and the `tiers` block decide, as they
  did before the table.
- **task**: one kind of model work with its own inputs, for example "write an
  email body" or "read a new message into a record". The code has ten: `mail`,
  `tagging`, `drafting`, `digests`, `briefing`, `audit`, `scheduling`, `chat`,
  `thread_state` and `review`.

## The tasks

Each task names work that one or more switches already served. `auto`
keeps that switch. `local` and `hosted` outrank it. "What the local
model sees" is what reaches the endpoint when the task runs there. The
Settings screen names each task by its plain label (`TASKS` in
`model_routing.py`). The key is the name in `routing.json` and on the
command line.

| Task | On the Settings screen | The work | The switch `auto` keeps | What the local model sees |
|---|---|---|---|---|
| `mail` | Reading your mail | read each new message into a record (class, ask, deadline, people); the thread briefs on ledger rows with `mail = sealed` | `mail` (`enforce`, `ghost`, `sealed`) | every new message; each open row's thread |
| `tagging` | Sorting mail | Outlook categories on new mail | follows the mail gate | each new message |
| `drafting` | Writing replies | email bodies in the user's voice | `drafting` (`remote`, `ab`) | the brief, the thread, the draft |
| `digests` | Mail digests | list and admissions digests | `digests` | the digest mail |
| `briefing` | Your briefing | the morning briefing and the afternoon update; hard items are handed to Claude one thread each | `briefings` | ledger, records, calendar |
| `audit` | The weekly check | the Sunday audit; flagged items go to Claude | `audits` | ledger, briefing JSON |
| `scheduling` | Finding meeting times | the scheduling channel and the proactive scheduler; every local write passes the Claude backstop | `scheduling`; `tiers.lanes` sched-channel and proactive | the thread, solver output |
| `chat` | Talking with you | turns in topics, rooms and the DM | `tiers.lanes` main, dm and room; `@local`, `use local` | the topic's transcript |
| `thread_state` | Noticing what needs you | the state of a web chat thread the rules leave open (docs/webchat-state.md) | none: `auto` runs the local model, and the hosted model takes the threads left when it does not answer | only threads the owner has written in: the thread's messages (card titles and outcomes, never a card's body), the channel, the linked ledger rows' type, status, deadline and last action, the owner's own word on its items; a thread about anything kept below full never reaches the hosted model (the local model reads it, else code sets it) |
| `review` | Checking its own work | the briefing's pre-send review, the nightly ledger reconcile, the scheduling backstop, the hand-offs from the briefings and the audit | none: hosted only | nothing |

Letters have no task. The `email-author` subagent writes them, whatever
`drafting` says. A turn on Codex has no such subagent: Codex writes the
letter itself, by `docs/ea/letters.md` and `docs/ea/drafting-voice.md`.

## The routing table

The routing table lives in one owner-private file,
`<private dir>/routing.json` (0600). The file holds one key, `tasks`:

```json
{
  "tasks": {
    "mail": "local",
    "tagging": "local",
    "drafting": "local",
    "digests": "local",
    "briefing": "local",
    "audit": "hosted",
    "scheduling": "local",
    "chat": "auto",
    "thread_state": "local",
    "review": "hosted"
  }
}
```

- **Values** are `local`, `hosted` or `auto`. A task the file does not
  name takes its default: `auto` for every task but `review`, which is
  `hosted`, and `thread_state`, which is `local`. So an install with no
  file runs as it did before the table. `thread_state` is new work with
  no switch: with no local model its `local` reads `hosted` (one hosted
  call a tick at most, none when no thread is due), and the doctor does
  not warn about its default.
- **`local` with no endpoint** (`remote-llm.json` names no endpoint and
  model) reads `hosted`, as `@local` does in chat ("no local model set
  up" in the footer).
- **Only owner processes read it.** `ea_config.get_routing` takes the
  table from `routing.json` through `owner_trust.owner_routing_block`
  and nowhere else. The `routing` block in `ea-config.json` is the
  template's copy and shapes only what the resident shows: that file is
  the EA user's to write, and the table moves mail between models. A
  `routing.json` that fails the owner checks, or is not a JSON object,
  reads as the defaults, and the doctor's row FAILs.
- **Unknown tasks and values** are dropped on read (`routing_from_block`).
  `model_routing.py set` and the Settings screen refuse them with the
  reason (`routing_problems`).
- **Changing it.** The web chat's Settings screen (owner only, never on
  a relayed copy) or, as the owner, `model_routing.py set <task>
  local|hosted|auto` and `model_routing.py set-hosted` (below). Each
  change is one line in `routing-changes.jsonl` in the remote-LLM store:
  the time, `via` (`web` or `cli`), what changed (`hosted_default` for
  the switch, `hosted.<task>` for an override) and, for a web save, the
  credential that signed the request in (`cookie` or `header`) and the
  device of a relayed request.

## The hosted model: one switch

Switching from Claude to Codex and back requires changing one value,
not updating each task individually. `routing.json` holds the switch
alongside the tasks:

```json
{
  "tasks": {"chat": "auto", "briefing": "auto"},
  "hosted_default": "codex",
  "hosted": {"review": "claude"}
}
```

- **`hosted_default`** sets the provider for each supported task that runs
  hosted, either by its own value or by `auto`. Change this value and every
  supported task without an override moves together: the chat and scheduling
  lanes (their default tier), the briefings, the audit and the digests
  (`run-agent.sh` asks `model_routing.py harness`), and the tool-less calls of
  the tagger, the thread states and the review (`hosted_text`).
- **`hosted`** holds the overrides. A task the owner set apart keeps its model
  when the switch moves. This field is empty by default. "Use default" on the
  Settings screen, or `set-hosted --clear-task <task>`, removes one override.
- **A task a model cannot take** reads Claude, regardless of the switch, when
  Claude is set up. Otherwise it reads the first model set up that can take it.
- **`mail` and `drafting`** have no hosted model of their own. `mail` hosted is
  the gate off, and `drafting` hosted is the turn's own model. `show` and the
  screen name both as "the model that runs the turn".
- **No switch set** (the key absent, as on an install from before it existed):
  every task without an override runs on Claude while it is set up, and the chat and scheduling
  lanes keep a `codex` lane default from the `tiers` block, as before. Once the
  switch is set, it takes priority over that lane default.
- **A table from before the switch.** The earlier Settings screen saved a model
  for every task. When `hosted_default` is absent and the file names a model for
  every task that has a choice, the switch is the one model they all name. If
  they name two models, the switch is the `chat` entry's model (the one the
  owner talks to). Each task whose entry differs from the switch stays an
  override, so no task moves. The next save writes the file in the new format. A
  file that names only some tasks keeps its entries as overrides and sets no
  switch.

```text
$ python3 /opt/ea-system/preprocessor/model_routing.py set-hosted codex
{"hosted_default": "codex", "overrides": {}, "hosted": {...}}
$ python3 /opt/ea-system/preprocessor/model_routing.py set-hosted claude --task review
$ python3 /opt/ea-system/preprocessor/model_routing.py set-hosted --clear-task review
$ python3 /opt/ea-system/preprocessor/model_routing.py show
*Hosted model:* Codex for every task not set apart.
- *Your briefing* (`briefing`): auto, hosted on Codex (default), now Codex (...)
- *Checking its own work* (`review`): hosted, hosted on Claude (override), now Claude (...)
- *Reading your mail* (`mail`): auto, hosted on the model that runs the turn, ...
```

`set <task> claude|codex` still writes a single override.

### The models set up on this computer

Routing and every fallback choose among the models that are set up here,
and no others. `model_routing.set_up()` is the one answer, and everything
that starts a model asks it: the chat turn, `run-agent.sh`,
`run-plugin.sh`, the tool-less calls, the tagger, the context export, the
resident session and Settings.

**Set up is not the same as working now.** A model is set up when its
program is where the resident can run it and, for a model that keeps one,
its login file is there. A sign-in that expired, a plan limit or a call
that timed out changes nothing: the model stays set up, the switch stays
where it is, and the failed run says what went wrong.

**A login file that is gone.** A Codex with its program and no login file
is signed out. Beside a Claude that is set up, Claude does its work. With
no other model shown here, it stays the model in use where the resident has
its own copy or the owner's table names it: its turns say how to sign in,
and no other model is started for them. `model_routing.watched()` is the
list that the doctor, the sentinel and the hourly update go by: the models
set up here, and a signed-out one that the owner's table still names.
`set-up --remove codex` ends that.

**The record.** `<private dir>/models-set-up.json` (0600) holds what a
setup step wrote down, one yes or no a model:

```json
{"models": {"claude": false, "codex": true}}
```

A model the record does not name is looked for on the computer, so an
install with no record needs no step. A check the owner cannot make counts
as set up. Only an owner process reads or writes the record. With a record
that cannot be used, no model starts, and the line in its place names the
file and what to do, or the folder and `chmod 700` where other accounts can
change the folder. With no record the folder stops nothing.

**A pick of Claude is the owner's to change.** With Claude picked, by the
switch or by a task's override, and no word on Claude in the record, the
owner's own work stays on Claude: where the computer no longer shows
Claude, that work stops and says so, with the pick to change. A pick in
Settings or `set-up --remove claude` moves it. A chat turn does not wait:
it runs on the model that is set up, and its footer says so. An install
with no pick runs on the model that is set up.

```text
$ python3 /opt/ea-system/preprocessor/model_routing.py set-up
$ python3 /opt/ea-system/preprocessor/model_routing.py set-up --add codex
$ python3 /opt/ea-system/preprocessor/model_routing.py set-up --remove claude
$ python3 /opt/ea-system/preprocessor/model_routing.py set-up --look codex
$ python3 /opt/ea-system/preprocessor/model_routing.py needs claude
```

`--look` drops a model's line, so the computer answers for it again;
`deploy/enable-codex.sh` ends with it. `needs` is for scripts: it exits 0
when the model is set up, and 3 with a plain line when it is not.

**What each lane does:**

| | One model set up | Both set up |
|---|---|---|
| The model a task runs on | that one, whatever an override, a tag or a pin says; the footer of a chat turn that named the other says it is not set up. A pick of Claude waits for the owner ("A pick of Claude" above) | the switch and the overrides decide |
| A chat turn or a tool-less call that Codex does not answer | ends, and says why and what to do | goes to Claude once, unless a chat turn had started work |
| A chat turn or a call that Claude does not answer | ends, and says why and what to do | the same: nothing takes over from Claude |
| A scheduled run that fails | posts one line with the reason | the same |
| A plugin that Claude writes | starts only with Claude set up; else it posts one line | as before |
| `use fable`, `use codex`, `escalate` | pins a model that is set up; for another the bot says it is not, and pins nothing | pins it |
| `hand back` | the model that is set up | Opus |
| `which model` | names the model the topic runs on and only pins that work here | the same |
| A measuring tool that calls Claude by name | starts only with Claude set up; else it ends with one line (exit 3) | as before |

A chat turn has started work when it ran a command that is not a known
read, changed a file or used a tool the bot does not know
(`hosted_failure.Watch`). The script that Codex makes its calls from
counts by the calls in it, or when it may still run at the end (a time-out,
a crash). Such a turn is never run again on another model,
on any install. Antigravity turns have the same rule.

**Which model a chat turn runs on**, listed from strongest to
weakest. The same order applies in the scheduling channel and the
proactive scheduler, with the `scheduling` task in place of `chat`.

| | Source | Scope | Example |
|---|---|---|---|
| 1 | a tag on the message | that turn | `@codex`, `@claude` (Opus), `@fable`, `@local` |
| 2 | a pin on the topic | the topic | `use codex`, `use claude`, `escalate`, `hand back` |
| 3 | the topic's name | the topic | `[codex] budget plan` |
| 4 | the task's value `local` | the task | `set chat local` |
| 5 | a `local` lane default | the lane | `tiers.lanes.dm = "local"` |
| 6 | the task's hosted override | the task | `set-hosted codex --task chat` |
| 7 | the switch | every task | `set-hosted codex` |
| 8 | a `codex` lane default | the lane | `tiers.lanes.main = "codex"`, only with no switch and no override |
| 9 | today's knobs, on Claude | the turn | an adopted session's model, a room's specialist, the scheduler model, the A/B's drawn arm, `EA_MODEL` |

Under Claude (6 or 7), a `fable` lane default stays `fable` and a room
keeps its specialist's model. Under Codex, these run on Codex. The
task's value `hosted` moves a pick that would run on `local` (5, the A/B
draw, a local session) to the hosted model that rows 6 or 7 name. The
stakes rule and a missing local model also move a pick to the hosted
model. `EA_MODEL` and `tiers.models.opus` name the Claude model a Claude
turn runs on. Neither setting picks between Claude and Codex.

The chat floor (described below) applies over every row. While the
floor holds, a pick that would run a chat or scheduling turn on the
owner's own model (rows 1 to 5, an A/B draw, a local session) runs on
the hosted model that rows 6 to 8 name. `model_tiers.resolve` reports
this with `floor: "local_chat"`.

## One pick for most people

The Models page opens on the switch alone, labeled
"Which AI does the work" with Claude and Codex. Every other choice stays
under Advanced, a disclosure that is closed each time the page opens.
These choices include each task's value and its own pick, the presets,
the owner's own model, and the floors' lines.
`model_routing.simple_view` gives the screen what it needs as `simple`
in the page's data:

- **The pick** saves `hosted_default` alone, at once, through the same
  route and `save` as the rest. It never writes a task's value or an
  override. A task on the owner's own model stays there, and a task set
  apart keeps its model. The change log line shows `hosted_default`
  only.
- **One model set up.** The screen shows the models set up on the
  computer ("The models set up on this computer" above). On the computer,
  the program must be on the resident's PATH and, for Codex, its login
  file (`~/.codex/auth.json` in the resident's home) present. Claude's
  login sits in a folder the owner cannot open, so only its program
  counts. When exactly one model is set up, the screen names it in place
  of the choice and offers nothing that cannot work: a save that names
  another model is refused with "Claude is not set up on this computer.
  Codex is." The choice appears by itself once a second model is set up.
- **Custom settings.** The screen shows one line with an Open Advanced
  link when a task runs on the owner's own model now (its row is
  `local` or `mixed`), when a task has an override, or, with no switch
  set, when the tiers block puts a task on the other model. The line
  says a pick changes only the tasks that follow it.

`@claude`, `@codex`, `@fable`, `@local`, `use ...`, `set-hosted`,
`set`, `preset` and the `routing` chat command are the advanced
paths. They work as before.

## Presets

A preset is a named table of settings: task values, a switch, and
overrides. `apply` writes a preset's task values and its switch. A
preset without a switch leaves the switch as it is. `apply` also
replaces the entire override map with the preset's overrides, so a
built-in preset clears every override. `save` stores the current table
under a name in `routing.json`'s `presets`. A later save under the same
name replaces the earlier one.

| Preset | On the screen | Task values | Switch |
|---|---|---|---|
| `private` | Private | `auto` for mail, tagging, drafting, digests, briefing and audit (the remote switches put them on the own model where it is set up for them), `local` for thread_state, `hosted` for chat, scheduling and review | unchanged |
| `claude` | All Claude | `hosted` for every task, `local` for thread_state | `claude` |
| `codex` | All Codex | `hosted` for every task, `local` for thread_state | `codex` |

The built-in presets are defined in `BUILTIN_PRESETS` in
`model_routing.py`. They are never written to disk. A saved preset
cannot use a built-in preset's name. Under the keep floor, a preset's
`hosted` value for mail, tagging, or digests is written as `auto`,
and the response includes a line that says so. If a value is refused
by another floor, such as the chat floor or the stakes floor, the
entire preset is refused.

```text
$ python3 /opt/ea-system/preprocessor/model_routing.py preset list
private: Private. Mail, replies, digests, your briefing and the weekly check go to ...
claude (now): All Claude. Claude does every task. Your own model notices what needs you.
codex: All Codex. Codex does every task. Your own model notices what needs you.
$ python3 /opt/ea-system/preprocessor/model_routing.py preset save "Travel week" --note "on the road"
$ python3 /opt/ea-system/preprocessor/model_routing.py preset apply codex
```

Under Advanced, the Models page has a Presets row at the top. The row contains
a button for each preset. The button for the preset that matches the current
table is pressed. When a saved preset and a built-in preset produce the same
table, the saved preset's button is pressed. The row also has a
"Save current as..." button, which opens the browser's own dialog to ask for a
name. A pressed button is sent alone on Save as `{"preset": "<name>"}`.
"Save current as..." sends `{"preset": {"save": "<name>"}}`. The rows redraw
from the response. The change log line of an applied preset names it
(`preset`). A saved preset appears as `presets.<name>`.

## Adding a hosted model

The policy code never names a hosted model directly. It asks
`model_routing` by class. The classes are `is_hosted(name)`,
`is_local(name)`, `is_base(name)`, and `for_model(name)`.
`is_base(name)` identifies the model the bot's own harness runs and
every fallback goes to, which is Claude. `for_model(name)` finds a
registry entry from a key, a chat tier, an arm, or a recorded model id.
A new hosted model is:

1. **One entry in `ea_config.HOSTED_MODELS`:** its name, its harness, its
   chat tier, its arm, the prefixes of its model ids, and the routing
   tasks it can take. The tiers, the aliases (`@<tier>`, `use <tier>`,
   `[<tier>]`), the footer's name, the A/B arms, the Settings choices,
   the switch, and the validation all take it from there.
2. **A harness, when it runs on a program that has none yet:** a turn
   runner in the bot's `_HARNESS_TURNS`, a tool-less call in
   `hosted_text.CALLS`, a lane runner in `run-agent.sh`, and a line in
   `HARNESS_LIMITS` when the harness cannot do something in chat.
   `harness_limit` decides whether the limit holds on this host. Codex's
   limit holds only with no mediator. A model on the Codex CLI reuses
   Codex's harness and needs none of these.

`tests/test_hosted_switch.py` adds a made-up model with one entry and
checks that each of those places takes it. It also scans the production
code for a branch on a hosted model's name. A new branch fails the test
unless its file is in the test's allowlist with the reason. Valid
reasons are a harness file or a record that labels the hosted side of a
measure.

## How the lanes read it

There is no compile step and no `apply`. Each lane reads the table at
the point where it already reads its switch. This happens on the lane's
next run or turn, with no restart. If the table cannot be read, each
switch keeps its current value.

| Task | Decision point | `local` | `hosted` |
|---|---|---|---|
| `mail` | `remote_llm.mode("mail")` (`model_routing.mail_mode`) | `off` and `shadow` read `enforce`; `ghost` and `sealed` stay | the gate is off |
| `tagging` | `mail_tagger._remote_mode` | the local model tags | the hosted model tags: Claude Haiku, or Codex as the owner (`hosted_text`); with both set up Claude takes a tick that Codex did not answer |
| `drafting` | `email_writer.writer_on`, `draft_ab.mode` | the writer (`remote`) | the `email-author` subagent, or the model that runs the turn where there is none |
| `digests` | `remote_digests.main` | the remote lane | the hosted lane, on Claude or Codex |
| `briefing` | `remote_briefing.active` | the remote lane | the hosted lane, on Claude or Codex |
| `audit` | `remote_audit.active` | the remote lane | the hosted lane, on Claude or Codex |
| `scheduling` | `model_tiers.resolve` (lanes sched-channel, proactive); `remote_llm.mode("scheduling")` | the lane's tier is `local`; `scheduling enforce` still needs its ghost-week GO | the agent is off, and the lane's local picks run on `opus` |
| `chat` | `model_tiers.resolve` (lanes main, dm, room) | the lane's tier is `local` | a pick that would run on `local` runs on `opus` |
| `thread_state` | `web_thread_state.route` | the local model judges a thread the rules leave open, one thread a call (`auto`: the hosted call takes the threads left when it does not answer) | one tool-less hosted call a tick (`hosted_text.run`, as the reconcile and the backstop: Claude with the `thread_state` model in `models`, else opus, or Codex) over up to 20 threads, one JSON array back; none when no thread is due; a failure keeps the states and logs once an hour |
| `review` | `remote_briefing.audit_judge` | refused | always, on Claude or Codex (`hosted_text`) |

`remote_llm.py switches` shows each switch's `effective` value after
the table is applied.

**Precedence in chat and scheduling turns:** the table in "The hosted
model: one switch" above is the one place precedence is written.
`hosted` changes only a pick that would otherwise run on `local`. The
stakes rule applies to every pick except the tag (below).

## The floors

Three rules in code sit under every value. No file lowers them.

0. **The chat floor, for now.** `chat` (the lanes main, dm and room) and
   `scheduling` (sched-channel and proactive) never run on the owner's own
   model while `local_chat_ready` in `ea-config.json` is false, which is
   the default. `set chat local`, `set scheduling local` and a preset that
   names either `local` are refused with one line. An `@local` tag or a
   `use local` pin on those lanes answers with the same line, pins
   nothing, and runs the turn on the hosted model. A lane default, the
   table's `local` and an A/B draw (the on-prem arm, the pipeline) also
   run on the hosted model. The scheduling agent's `enforce` reads
   `shadow`. `model_tiers.resolve` carries `floor: "local_chat"` and the
   note `local_chat`, which the footer says as "your own model: not yet".
   The bot logs it. The Settings screen disables "Your own model" on those
   two rows and shows the line under them. `show` says
   "your own model: not yet" on them. The line, in plain words:

   > Your own model does not hold up in conversation yet. Talking with you
   > and finding meeting times stay on Claude or Codex for now.

   Setting `local_chat_ready` to true lifts this floor once the local
   model holds up in conversation.

1. **The stakes floor.** `review` is hosted only: `routing_from_block` gives it
   `hosted` whatever the file says, and a save of `local` is refused. In chat and
   scheduling turns, the per-message stakes rule (`model_tiers.STAKES_RE`: money, a
   budget, a contract, a legal matter, a dean or a program officer, a decline,
   tenure, personnel, a complaint) moves a `local` pick to `opus`, as it does a lane
   default. The user's own `@local` tag stays the one exception. The local briefing
   keeps its own rails in `remote_briefing`: no draft to a dean or a program officer,
   on money, a contract or a legal matter, or for a decline. Each of these becomes a
   decision for the user. **Not built:** the stakes rule on every task. A draft the
   local writer is asked for, and a briefing item, that match the stakes rule are not
   moved to the hosted model by the table.
2. **The keep floor.** `mail`, `tagging` and `digests` read new mail in an owner
   process (`digests` the list and admissions mail), so `hosted` there would hand
   kept mail to a hosted model, Claude or Codex. While the keep list
   (`keep_from_frontier` in `remote-llm.json`, read under its old name
   `keep_from_anthropic` too) keeps anything (a domain, an address, or
   the admissions rule, which is on unless it says `"admissions": false`), `hosted`
   on any of the three reads `auto`, and a save of `hosted` is refused. The mail gate
   and the mediator's kept checks then keep that mail from every other task, as
   before the table, except a chat turn the owner types, unless `chat_reads` is
   `off`. An install with no local model keeps the admissions rule on too,
   so its Settings screen offers `local` and `auto` for these three. `auto` runs them
   on Claude there, as before. The line under these rows names admissions mail only
   while the admissions switch (`admissions_filter.enabled`) is on. Elsewhere it says
   "a kind of mail" (`model_routing.keep_floor`).

**When both apply** (a contract question from a kept domain), neither
model decides. The local model writes its record, and the item goes to
the user as a decision with that record only, the way a kept message
that asks for something becomes a `kept-` ledger row. **Not built** as a
routing rule. The `kept-` row and the briefing's rails are the paths
today.

## Visible, and checked

- The doctor's `model routing` row (its own row, beside "remote LLM")
  names the tasks on each model now (local, mixed, hosted), the local
  model's state from its breaker and its last call, and where the table
  came from. It WARNs on a task set to `local` with no local model and on
  a local model that does not answer, and FAILs on a refused
  `routing.json`. **Not built:** the floor moves of the past week in that
  row.
- The `routing` chat command prints each task's value, the model it runs
  on now and why.
- **Plain words.** The Settings screen, the `routing` chat command and
  `model_routing.py show` give each task's label and line, why it runs
  where it runs, the floors and every refusal in plain words: "your own
  model" for local, the hosted model's name ("Claude", "Codex") for
  hosted, and no term of the code. Each task's choice on the screen
  reads "Your own model", the task's hosted model by name (Claude or
  Codex) and "Auto"; the words "Local" and "Hosted" are the code's.
  `tests/plain_words.py` lists the words the screen never uses, which
  the app's own text avoids too, and `tests/test_routing_presets_floor.py`
  holds the presets, the chat floor's line and the choices to it.
  `show --verbose` and the doctor keep the code's terms:
  the switches, the lanes and the local model's last error. `set` prints
  a refusal in those terms.
- **Not built:** per-task lines in the 17:30 report (local and hosted
  counts and the floor moves, from `tier-turns.jsonl` and
  `remote-llm/calls.jsonl`, sizes and timings only, never text).
- `tests/test_model_routing.py` checks the defaults against the
  template, that each lane follows the table at its decision point, that
  every floor holds against a file and a save, that `local` with no local
  model keeps every lane on the hosted model, that only owner processes read and
  write `routing.json`, that a table that cannot be read leaves each
  switch as it is, and that every string the Settings screen can show is
  plain. `tests/test_models_set_up.py` runs every task with fake programs:
  with one model set up, with the other, and with both.

## What the table adds over the switches

- **One place.** The choice was spread over the switches in
  `remote-llm.json` and the `tiers` block of `ea-config.json`. The table
  names tasks the way the owner thinks of them.
- **Judgment stays hosted.** `review` cannot be moved to the local model.
  The stakes rule sits over a local table value in chat and scheduling
  turns. Drafts and briefing items are not built (above).
- **The keep floor on the tasks that read new mail.** `mail`, `tagging`
  and `digests` cannot go to Claude while the keep list keeps anything.
  This includes the admissions rule.
- **No change until the owner sets a value.** Every task but `review`
  defaults to `auto`. A new install and an install with its switches set
  both run as before. The design's `hosted` default for a task with no
  entry was not built. A task added later takes the default
  `ea_config.DEFAULTS` gives it.
- **One switch between hosted models.** Claude to Codex and back is
  `hosted_default`. The per-task overrides are kept across a flip. No
  lane needs an edit when the owner swaps them.

What it does not add: a model choice inside a task (that stays the
switches and the tiers), or any change to what the mediator lets either
model do. The gates, the buttons and the mediator are the same for both.

## On a Mac

The `local` endpoint can be the Mac itself. Run an OpenAI-compatible
server (llama.cpp, Ollama or an MLX server) on loopback. Place it behind
`tailscale serve` or Caddy for https. Then run
`remote_llm.py init --endpoint https://...`. A 27B model at 4-bit
quantization uses about 15 GB of weights, so the Mac needs 32 GB or more
of unified memory. With the native backend
([macos-native-accounts.md](macos-native-accounts.md)) and every task but
`review` set to `local` in the Settings screen, mail and calendars stay on
the Mac. Claude then sees only the `review` work, letters, the stakes
turns and the owner's own `@opus` or `@fable` picks. With `mail` at
`local` the mail gate is on. In a read through the mail mediator it keeps
the text of the keep list's mail from every scheduled run and button tap;
the hosted Gmail connector does not pass the mediator
([remote-llm.md](remote-llm.md), "The hosted Gmail connector"). On a new install `init` writes
`chat_reads` at `full`, so a turn the owner types that runs on a hosted
model (a stakes turn, an `@opus` or `@fable` pick) can read any mail in
full, the keep list's too. With `remote_llm.py set chat_reads off`, such a turn gets the
local model's summary of kept mail and never its text
([remote-llm.md](remote-llm.md), "Chat reads").

## Antigravity

Antigravity can take chat and scheduling turns through Google's `agy` CLI.
Install an `agy` version that supports `--settings` and JSON streaming on the
EA service account's PATH. Run `agy` interactively as that account to sign in.
Settings, Models shows whether it is signed in, from what its last run said
(`preprocessor/antigravity_login.py`); no run starts for that. Then verify it
from the owner account. Run
`python3 -m preprocessor.antigravity_turn` from the EA checkout. This command
checks that the CLI answers and that its sandbox has no network (below).

Select Antigravity in Models, set it for Chat or Scheduling in Advanced, or start
a chat message with `@antigravity`. For briefings, audits, reviews and other
background tasks, use a per-task override to keep using Codex when Antigravity is
the default. Antigravity runs each chat turn in a separate sandbox. The bot's
normal approval cards cover mail and calendar actions. Cancel stops
an Antigravity turn at once, as it stops a Codex or Claude turn. A turn past its
time limit is stopped the same way: the bot asks `agy` to end (SIGTERM, which
`sudo` passes on) and ends it after ten seconds if it is still running. When `agy`
cannot run at all (not installed on the service account's PATH, or `sudo` refuses
it), the Claude run takes the turn with the usual fallback notice.

The CLI runs a turn's shell commands with no allow list. As for Codex, the
sandbox's closed network is what keeps a turn from sending what it reads
anywhere. Codex states that itself; `agy` does not. So a turn starts only
on a network probe that passed. The probe runs one command in the `agy`
sandbox, in the live turns' mode and policy, that opens a TCP connection
to a public address, looks up a public name and checks for a proxy setting
(`preprocessor/net_probe.py`). It also runs the same command as
the service account outside the sandbox. The probe passes when the
sandboxed command ran, reached nothing and saw no proxy, while the one
outside reached the internet. If the outside command cannot reach the
internet, the check cannot tell. The result is kept in the owner's
private folder (`antigravity-net.json`, `sandbox_proof.py`). A pass holds
for a day and for the `agy` binary it was made with. After that, the next
turn probes again. A failure stands for ten minutes. With no pass in
force, an Antigravity turn does not start. The Claude run takes the turn,
and Models shows Antigravity as not set up. The readiness command above
runs both probes and keeps the result. An install that never picks
Antigravity runs none of this.
