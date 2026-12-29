# Remote LLM layer (optional)

> The parts now in place (the mail gate, the email writer, the remote
> digests, the briefings), their switches, worked examples and rollback are in
> **[docs/llm-lanes.md](llm-lanes.md)**. This file is the design history:
> the shadow run, its measures, the tuning harness and the A/B test.

An optional, owner-side layer that runs some EA work on an outside
OpenAI-compatible model instead of Claude. Its purpose is data
sovereignty: less of the inbox and calendar going to Anthropic. It ships
off and belongs to no install mode. The one part `/setup` offers is
the email writer (`drafting`), as the last optional screen; the rest is
switched on by the owner after reading `docs/llm-lanes.md`.

## With or without a remote model

This section is for a user who decides whether to run one. The rest of
this file is design history.

### Without a remote model (the default)

An install with no remote model has no `remote-llm.json`, so every switch
reads `off`. A file with an endpoint and every lane's switch at `off`
gives the same result.
Each lane then takes its Claude path:

| Lane | With the remote model off |
|---|---|
| Briefings | `remote_briefing.py` exits 3 and `run-agent.sh` runs the Claude lane. |
| List and admissions digests | `remote_digests.py` hands the run to `run-agent.sh`, which runs it on Claude. |
| Email bodies | `email_writer.py` exits with its fallback code, and the `email-author` subagent writes the body. |
| Mail tagger (when it is on) | One Claude call per batch. |
| Mail gate | Nothing is gated. Claude lanes read the message text. |
| Scheduling | The scheduling channel and the proactive scheduler run on Claude. |
| `@local`, `use local` | The turn runs on Opus. The footer says "(no local model set up)". |

`tests/test_remote_off.py` checks each row.

With a remote model set up and no answer from it (the tool gateway is not
installed, or the model's server is down), a `local` chat turn goes to
Claude or Codex, and the footer says "(your own model did not answer)".

### Any OpenAI-compatible endpoint

The layer speaks the OpenAI chat-completions API. It works with:

- vLLM (`vllm serve <model>`);
- Ollama (its `/v1` API);
- a hosted provider that serves open-weight models.

Two rules:

1. **The endpoint must be https.** The config refuses an `http://` URL,
   also on this machine. Mail travels to the endpoint, and on loopback
   another local user could listen on the port first. For a local server,
   put a TLS proxy in front of it, for example `tailscale serve` or Caddy.
2. **The key goes in the owner-private secrets file**, as
   `REMOTE_LLM_API_KEY=` in `~/.ea-private/secrets.env`.

Then set it up and test it:

```bash
python3 preprocessor/remote_llm.py init --endpoint https://<host>/v1 --model <name> --drafting remote
python3 preprocessor/remote_llm.py ping
```

On a new install (no `remote-llm.json` yet) `init` sets two things: the
email writer, and `chat_reads` at `full`, and it says so. With `full`, a
chat message you type lets the hosted model read any of your mail in
full, mail you keep on this machine too. The mail gate starts at `off`,
and while it is off a scheduled run and a button tap read any mail in full
too, but for the mail that a privacy rule you stated keeps ("Rules with no
local model", below). When a mailbox holds
restricted or regulated data, read the next section before you connect it.

`init` over a file that is there keeps the reading that file has: a file
with no `chat_reads` stays at `off`. A file that is damaged or cannot be
read is refused and left as it is. The mail, digest, briefing and
scheduling switches are separate decisions (`docs/llm-lanes.md`).

### A mailbox with regulated data

Restricted or regulated data is student records under FERPA, health
information, export-controlled or classified work, and anything your
institution's data policy keeps off outside services. `chat_reads` at
`off` does not protect it alone. Do not connect such a mailbox unless all
of these are true:

1. The mail gate is on:
   `python3 preprocessor/remote_llm.py set mail enforce` (or the `mail`
   task is `local` in the routing table).
2. Chat reads are off:
   `python3 preprocessor/remote_llm.py set chat_reads off`.
3. Every sender of such data is on the keep list (`keep_from_frontier`,
   below). With `mail` at `enforce`, mail the keep list and the privacy
   rules do not keep reaches a hosted model in full.
4. A Gmail mailbox is not connected to the Claude account the EA runs on
   ("The hosted Gmail connector", below).

Do the four steps before you connect the mailbox. On a new install, first
do the root step (`sudo bash deploy/apply-host.sh`), then log out of the
computer and log in again: `init` and `set` refuse until the root step has
run, and its files open only to a login made after it. The `/setup` skill
leaves such a mailbox out until then, and connects it after the four steps.

When such a mailbox is already connected and the root step has not run,
take its sign-in away before you run it. The root step starts the scheduled
runs and the chat, and the four steps come after it. Delete that mailbox's
files in `~/.ea/auth`, then connect it again after the four steps:

- **Outlook:** `msal_token_cache.json`. With outlook-web-auth
  (SETUP.md "Option C"), first run
  `python3 scripts/ea-plugin.py disable outlook-web-auth`, since the plugin
  signs in again by itself; then delete `manual_token.txt` too. To connect
  the mailbox again, do not install the plugin a second time: run
  `python3 scripts/ea-plugin.py enable outlook-web-auth`, then its `login`
  (step 3 of Option C).
- **Google:** `google_token_<account>_gmail.json` (mail),
  `google_token_<account>.json` (calendar) and
  `google_token_<account>_drive.json` (Drive), the ones that exist.
  `you@example.com` is `you_at_example_com` in a file name.

After the root step, do the four steps at once, or take the sign-in away in
the same way and then run `sudo bash deploy/harden-permissions.sh` (on macOS
`sudo launchctl kickstart -k system/org.ea-system.ea-mail-mediator`): the
mail service can hold a sign-in in memory until it starts again. Check that
the files are still gone.

Your model starts with
the mail of the last hour. To give it older Outlook mail as well, connect
the mailbox and run
`python3 preprocessor/mail_privacy.py backfill --days N`: the summary of
a kept message comes from that read. The files do not wait for it.

With all four true, a mail read that goes through the mail mediator gives
a hosted model this:

- **The text of a message kept on this machine:** in a chat turn you
  type, the summary your own model wrote. Any other run gets one fixed
  line, or a refusal.
- **The files of a kept message:** none, in any run. For each file, the
  mediator reads the message and its thread in the mailbox, sent mail and
  drafts included, and one kept message keeps the files of its thread. A
  check that fails refuses the file ("The files of an Outlook message" and
  "Gmail reads", under "Enforce" below).

"Not covered", at the end of "Enforce", lists what does not pass the
mediator. If the summary may not leave this machine, or your policy allows
no hosted model near such mail, do not connect the mailbox. The doctor's
line "chat reads of kept mail" says whether the gate is on.

### The privacy trade-off of a hosted endpoint

The remote model reads everything its switches give it. With `mail` at
`enforce` that is every new message. A hosted endpoint therefore moves
your mail to that provider instead of to Anthropic or OpenAI. Choose it
by its contract (no retention, no training on your data) and by where it
runs. A model on a machine you control keeps the mail with you; that is
the case this layer was built for. The `keep_from_frontier` list limits
the hosted models (Claude, Codex) only, never the remote model.

### The sizing cost of running without one

With the remote model off, these lanes come back to Claude and use your
plan's limits:

- **The briefings:** two runs each weekday, each with its own audit
  pass. On one heavy install they cost about $2.50 a day at API list
  prices.
- **The digests:** one run per digest mail.
- **The email bodies:** the `email-author` subagent writes each one
  inside the chat turn that asked for it.
- **The mail tagger, when it is on:** one call every two minutes while
  mail arrives.
- **The mail gate:** Claude lanes read the full message text, so each
  turn carries more context.

Chat turns are most of the use either way. The remote model changes the
background load, not the conversations you start.

## The parts

Two parts, each behind its own switch:

| Part | Module | What it does |
|---|---|---|
| `mail` | `preprocessor/mail_privacy.py` | Extracts each new message into a fixed record (sensitivity class, ask, deadline, scheduling content, people and roles, tone, Outlook state and domain tags, summary). Builds a calendar shim and a reduced briefing from those records. |
| `scheduling` | `preprocessor/sched_agent.py` + `skills/sched-agent.md` | A scheduling agent that drives the same tools as the scheduling lane (the OR-tools solver, `reschedule-brief`, `check-attendees`, booking links, polls, calendar reads) through a JSON step protocol. |

The shared client and switchboard is `preprocessor/remote_llm.py`.

Two pieces sit beside the parts. `preprocessor/tool_gateway.py` is the
tool gateway: the endpoint serves the model with native tool calling
off, and the gateway, on loopback as the owner, renders a harness's tool
list into the model's own tool prompt and parses the `<tool_call>`
blocks back, under the Anthropic Messages API (Claude Code through
`ANTHROPIC_BASE_URL`) or the OpenAI chat API (opencode, Qwen Code).
`sched_agent.backstop_review` is the Claude backstop on the scheduling
agent's live writes: every draft, staged event or hold it makes is
reviewed before the user sees a button, and a withheld turn is undone
and handed to Claude. Both in `docs/llm-lanes.md` §2.14. On top of
them `preprocessor/model_arms.py` runs the model A/B (§2.15): a chat
topic draws an arm on its first message, `claude` or `remote` (the same
Claude Code harness on the on-prem model through the gateway), keeps it,
and every turn, Send, Cancel and calendar button in it is scored per
arm; `model_arms.py enable` opens the window, `report` is the
scorecard, `which model` and `use claude` work in any topic.

## Modes

A switch reads `off` or `shadow`; the mail switch can also read
`enforce` or `sealed`, and the scheduling switch `enforce`.

- **off**: every verb, cron and hook returns at once. Nothing is sent.
- **shadow**: the remote model runs beside the live Claude lanes and
  records what it would have done. Claude's inputs and actions do not
  change. Nothing the shadow does is posted, sent, staged or written to
  the mailbox or calendar.
- **enforce** (mail only): the remote model reads every message first
  and Claude's bulk lanes see only what the mail gate lets through. See
  "Enforce" below.
- **ghost** (mail only): enforce, plus a dated week in which every
  lane's read is sealed on the side and recorded, so a judge can grade
  what `sealed` would have cost before it is set (`ghost_week.py`,
  section 2.13 of `docs/llm-lanes.md`). Past its window it reads enforce.
- **sealed** (mail only) and **enforce** for scheduling are the
  cutovers; `remote_llm.py set` refuses each without the ghost week's GO.

A shadow switch reads `off` after `shadow_until`, and one with no end
date reads `off`: a shadow run always stops by itself. `enforce` has no
end date; it stays until the switch is changed. `set <switch> <value>
--days N` opens the ghost window for `mail ghost` and `scheduling
shadow` (and moves `shadow_until` for the latter).

## Config and trust

`<private_dir>/remote-llm.json` (owner-only, ea-bot cannot write it):

```json
{"endpoint": "https://llm.example.edu/v1",
 "model": "your-model-name",
 "mail": "shadow", "scheduling": "shadow",
 "shadow_until": "2026-10-26",
 "keep_from_frontier": {"domains": ["mil", "contractor.example.com"],
                        "addresses": [], "admissions": true}}
```

- The key is the owner secret `REMOTE_LLM_API_KEY` in the private
  `secrets.env` (`remote_llm.py init` writes the file). Only owner processes read it; `remote_llm.chat()`
  refuses in any other process. `scripts/set-secret.sh REMOTE_LLM_API_KEY`
  stores it; no other name for the key is read.
- The endpoint must be https. The client checks that each answer names
  the configured model.
- **`image_model`** names the model on the same endpoint that reads an
  image in mail (`mail_actions.py describe-attachment`, mail_images.py),
  or `false` to send it none. Without the key the main `model` reads
  images when its name marks it multimodal (`-mm`, `-vl`, `vision`,
  `omni`, as in `qwen3.8-mm`), and none reads them otherwise. An image
  read has its own circuit breaker (`remote-llm-image`), so a model that
  fails on pictures never closes the mail gate's. With no image model the
  verb answers `{"need": "no image model"}` and, outside sealed mail,
  saves the picture for the lane to open. The resize or conversion before
  the model call runs in a child as the resident, never in the owner's
  process (docs/security-model.md, "Mail attachments").
- **The remote endpoint receives every message.** Nothing gates what goes
  to it.
- **`keep_from_frontier`** (read under its old name `keep_from_anthropic`
  too, with a doctor warning to rename it) names the mail that stays on
  your machine, away from every hosted model: Claude, Codex, or one added
  later (a chat turn you type reads it in full unless `chat_reads` is
  `off`). A domain covers its subdomains (`mil` covers `army.mil`). Every
  participant (from, to, cc and, on the user's own mail, bcc) is checked; with `admissions` on (the
  default), applicant mail counts too. How far each message is kept is
  its keep level, below ("Keep from frontier models"). `domains` and
  `addresses` are lists; one domain or one address written as plain text
  reads as a list of one. A list that is not as it should be, or a
  `remote-llm.json` that is there and cannot be read, keeps mail private
  ("When the rules cannot be read", below).
- The scheduling agent's tools run **as ea-bot** through
  `sudo -n -u ea-bot`, so mail and calendar reads go through the mail
  mediator exactly as Claude's do. The agent has Claude's privileges and
  none of the owner's. Its writes (drafts, staged events, holds, poll
  fills, decision logs) are validated and recorded, never run.
- The store is `<private_dir>/remote-llm/` (0700, files 0600). It holds
  the extraction records, the shadow turns and transcripts, the release
  log and the reports. `calls.jsonl` records sizes, timings and errors
  of every request, never prompt or completion text.
- All requests from every process share one lock, so the crons and the
  agent never stack calls on the server. A circuit breaker pauses calls
  after three failures in a row; an answer that says the model is loading
  is not a failure (below).
- `<private_dir>/routing.json` (owner-only) is the routing table over
  these switches: per task `local`, `hosted` or `auto`, with the stakes
  and keep floors in code (`docs/llm-lanes.md` 1.1).

### When the server reloads the model

A server shared with other people may keep one model loaded at a time.
When someone asks it for another model, yours is evicted, and your next
call makes it load yours again: about 3.5 minutes (218 s measured; the
slowest first answer after a load took 287 s). Meanwhile the server
answers in a few ways, and `remote_llm.classify` sorts them:

| Answer | Class |
|---|---|
| 503 "backend ... was reloaded N s ago; not reloading again for M s" | loading; the hint sets when to ask again |
| 503 "model-switcher could not make ... ready: ... a switch is already in progress; retry shortly" | loading |
| 503 "model-switcher unreachable ... while loading", a read timeout, a 5xx whose backend dropped its connection | loading while a load is on or was just seen, or when the last call succeeded (within a day); else down |
| Any of the above for longer than 10 minutes (two slow loads back to back) | down |
| Connection refused, the endpoint's name does not resolve, HTTP 401 or 403 | down |
| Anything else (another 5xx, an answer from another model, bad JSON) | error |

A loading answer never counts toward a breaker; down and error count as
every failure did before. The load in progress is kept in
`<private_dir>/remote-llm/reload-state.json` (since when, about until
when, the last answer's form). What a caller does depends on who waits on
it (`remote_llm.call_lane`):

- **Background lanes** (the cron ticks, the briefings, the digests, the
  audit, the reconcile): one process is the loader. It holds
  `remote-llm/loader.lock`, sleeps until about when the model is up, and
  asks again with a read timeout of 330 seconds, long enough for the first
  answer after a load; it gives up after that long in all. A tick that
  finds a loader at work (the tagger, the extraction tick, a chat job run
  by a cron lane) skips without a request and runs again in minutes; a job
  waits, without a request, for the loader's outcome, then makes its call.
  A message the extraction tick meets during a load costs none of its
  three attempts, and the tick reads it next time.
  Mail that arrives while the server is down costs none either: it waits,
  and the tick reads it when the server answers again. An answer that
  cannot be used (empty, not JSON, a refused request) spends an attempt.
  A message can also be the cause itself: the server breaks on its text
  each time. The tick asks for the waiting mail in turn, so that message
  does not hold up the others. A call with no answer counts against a
  message only when the server answers for other mail in the same tick.
  After ten of those over at least two days the tick gives it up. An
  outage counts for nothing, however long it is and whatever it looks
  like (refused, a timeout, HTTP 502).
  Your own replies, which the tick reads for the thread briefs, wait the
  same way: for up to 14 days while the server answers nobody. A reply the
  server breaks on (a timeout, a dropped connection, HTTP 500) is asked for
  ten times over about 28 hours, with a longer wait after each try. A
  request with no answer when the tick's time ends (75 seconds) is a try
  too, also while the server loads the model; a reply that still waits for
  a free slot has used none. Then the reply is left alone, except for one
  more try when the tick reads its thread again for newer mail.
- **Interactive callers** (the writer, whose budget is shorter than a
  load, the chat lane on the local tier through the tool gateway, a
  question or an image read inside a turn, the spoken commute, the bot's
  own small jobs): `ModelLoadingError`
  at once, "your own model is loading, about N minutes", and the caller's
  own fallback runs. The writer answers with its usual fallback; on a
  thread kept from hosted models the reason is fixed words and no body
  leaves the owner's side, as for any other fallback. The tool gateway
  answers 503 with `x-should-retry: false`, so the harness stops and the
  bot redoes the turn on its hosted model. A load never sends kept mail to
  a hosted model: every fallback keeps the keep levels it keeps for any
  other failure.

`calls.jsonl` records each failure's `class` and `form`, and the answer
that ends a load its `reload_s` (time lost) or, past 10 minutes,
`outage_s`. `remote_llm.py reloads [--days N]` prints reloads, time lost
and the failures apart from them, by day; the weekly report has the same
line. The status light says nothing while the model loads, and nothing
while the loading answers last at most as long as the loads measured on this
install (`remote_llm.load_grace_s`); past that they show at once, the
detail naming what the server answered.

That grace comes from the loads themselves. On a server other people
switch to their own models, one episode is often two or three loads in a
row (theirs, then yours, sometimes again: about 3.5, 7.5 or 11 minutes),
so one load's length is no measure of a normal one. Each episode that
ends in an answer adds its length to `reload-state.json` (an install from
before takes the last two weeks from `calls.jsonl` at its next load). The
light waits the 95th percentile of the last 14 days' episodes plus a
minute, never less than 10 minutes (two slow loads) and never more than
20, so an outage still shows. With fewer than ten episodes measured it
waits 10 minutes. The weekly report's reload line says how long it waits.

The extraction setup the tuning harness froze names the model it was
tuned on; the live tick asks for the configured model whatever that name
says, since on a one-model server a request for another model evicts the
configured one for every lane.

What only the server's owner can change: keeping the model loaded (a
pinned model is never evicted), and removing retired model names from the
server's list, so no one asks for one by accident and evicts the model in
use.

## Keep from frontier models (`preprocessor/privacy_rules.py`)

"Frontier" means every hosted model. Each check keys on the model's class
(`model_routing.is_hosted`), never on its name, so a switch from Claude to
Codex, or a third hosted model, changes nothing below.

Each extraction record carries a keep level. The level is decided in code,
again at every read, from the facts the extraction stored (`keep_facts`:
the keep-list reason, the applicant score, the act of the user that exempts
it, the participants, the addresses of the people it quotes), the rules in
force and the user's engagement now.
The facts come from the whole text of the message, the quoted history
included; the model gets the new text alone. A reader that shows a part of
a message scores the whole of it too, with no second read of the mailbox,
and marks the row (`admissions_filter.whole_score`); the mediator takes the
mark out of every row it hands on. A read that carries text is decided from that text
and from the record, and the closer of the two holds
(`mail_privacy.text_decision`). When a read of a message or a thread finds
a closer level than the record has, the record gets that level, so every
other reader (a search, a list, the ledger, the scheduled lanes) follows.

A quote counts by who wrote it (`admissions_filter.match`,
`mail_privacy._as_quoted`), and each person's words count by themselves:

- the user's own words, or those of someone at the institution, do not
  close the mail of a person he writes with. From anyone else the address
  on a quote is only a claim, so the words count;
- someone else's words count, also when the one who quotes them is no
  applicant. When the user opened the message they come from (a rule, a
  restored sender, a person he writes with) and that message is in the
  thread, the reply is no closer than it is;
- the user's own message or draft is as close as the message it quotes or
  answers, and as the rules for the people it goes to.

The keep list and the rules for a person, a name or a domain count for the
people a message quotes too, whoever sent the message and whatever it is
about (`privacy_rules.quoted_people`, `_quoted_level`). Each address on the
From line of a quoted message or on the line that introduces the words of a
reply ("On ... wrote:"), in the languages of
`admissions_filter._sender_words`, counts as the sender of a message of
his own, and the strictest level holds. An address in other words, such as
the contact on a call for proposals or the organizer on an invitation,
quotes nobody, and neither do the user's own words above that line. The
score of applicant mail is not a part of this: it reads the text as it is
(`_lines`), and the search for the people reads its own copy
(`_people_lines`). So:

- a rule that opens a person opens nothing where he is quoted;
- the user's own address on a quote closes nothing, but his reply that
  quotes a kept person is as closed as that person's mail;
- a quote that gives a name and no address is held to the rules by name.
  With no such rule it does not change the level;
- a message that quotes more than 400 people (`QUOTED_FROM_CAP`) stays on
  the machine when the keep list or a rule names an address or a domain.

The record holds the addresses and the ids of the matching rules by name, no
quoted words and no name. A record without them decides from what it has,
and the next read of the message or its thread adds what the text shows. In
the same way a new rule by name counts for a name in a quote from the next
read of the message on; a rule for an address or a domain counts at once.

One phrase of the applicant kind counts at the start of a text. Further
down (`BODY_CHARS`) a newsletter or a proposal has one by the way, so more
than one must be there. What the user opened (a rule, a restored sender or
thread, his own mail) stays open.

A rule that opens mail ("mail from this address is normal mail") is for the
one who wrote the message. A rule for the address of a mailing list does
not open a post whose sender is the person who posted it: each person who
posts needs a rule. In the same way two people who quote the same
applicant need a rule each.

| Level | Plain words | The cron lanes | A chat turn | Ledger, threads, cards | Files |
|---|---|---|---|---|---|
| `local` | Kept on your machine | dropped; a cron read is refused | the local model's record, never the text (a turn he did not type: a fixed line) | a `kept-` row with the record's summary (not for applicant mail, which the weekly admissions digest covers) | never read or described |
| `facts` | Facts only | `FACT_FIELDS` alone: sender, subject, dates, offered and taken times, the kind of ask, the deadline, file names | the same | rows and cards from the facts; the brief has no gist | never |
| `summary` | Summary | the record: summary, ask, deadline, times; no verbatim quote | the same | rows, threads and cards as sealed mail; the brief names the level | never |
| `full` | Normal mail | as the mail mode gives | as the mail mode gives | the rows, threads and cards of normal mail | read; applicant files stay on the machine |

A hosted model works an item with no owner asking in that turn (a
hand-off from a scheduled lane, a scheduled lane's reply draft) only at
`summary` or `full`; the local writer still drafts a `facts` reply in the
remote briefing, and no scheduled run drafts on a `local` thread. A
channel hosted turns read names a kept item in code's fixed words only.
One check decides it for every path (`preprocessor/keep_gate.py`,
docs/llm-lanes.md 2.3), and when it cannot read the records every item
from mail reads `local`.

The table is the rule with `chat_reads` at `off`; the next section says
what a chat turn reads when it is `full`. The Files column does not wait
for the local model: each file read is decided from the message and its
thread ("The files of an Outlook message" and "Gmail reads", below).

### Chat reads (`chat_reads`, `item_context.reads`)

One rule decides how far a hosted turn reads the owner's mail, wherever
mail text enters a turn: the mediator's reads (`get-message`,
`get-conversation`, `search`, `list-mail`, the file reads, `ask`), the
bot's prefetch of a message and its inbox presearch, the item blocks of a
chat turn, a Home note and a hand-off, and the resident's `ledger.py get`,
`list` and `search`.

| The turn | `chat_reads` | Mail kept at a level reads at |
|---|---|---|
| A chat turn the owner started (he typed the message, or a Home note) | `full` | full: the real text, keep-list mail and its files too |
| A chat turn the owner started | `off` | its level, with `local` read as the record (the table above) |
| A lane on its own: a scheduled run, a plugin, the briefing, the reconcile, a button's turn (Draft, Done, the reply queue), a turn the bot re-runs after a restart, any run id the bot did not register | either | its level: `local` is one fixed line with the date (a cron or plugin run: refused); a kept ledger row prints its dates and that line |

The same rule holds where rows and mail reach a lane on its own in bulk:
`ledger.py reply-queue`, `claims`, `proposals`, `promoted` and `dump`
print an entry about a kept row as `get` does; the preprocessor writes its
output file twice (`briefing_copy.py`): the whole data to
`<private_dir>/briefings/` for the owner's own readers (the local
briefing lane, Home, the bot's briefing extract, the list digest), and to
`state/` the view a lane on its own may read (a kept entry as its fixed
line, or its facts; every other entry whole). The open-claims audit's
hosted verdict and the scheduling agent's hosted backstop read the rows
and mail they are handed the same way; the backstop reads a draft on a
kept thread, or to a kept address, as where it goes and code's checks of
its times, never its text. The export of a chat thread hands a hosted model
and the assistant's account its emails and rows the same way
(`mail_privacy.messages_view`), by the rules in force when it hands them
over, and its first line says how many emails are not there in full. While
the rules cannot be read it hands over no email and no row, and when the
check itself does not run no hosted model writes the summary; the owner's own copy, his local model's prompt and the
plain record that code writes with no model have them whole. A modal window of the app (the
Ask window, a draft's Edit window, a project note) is acted on only when
the owner submitted it; a question he types in the Ask window is a turn
he started.

"The owner started it" is proven, never claimed: the bot's owner-private
registry of live turns names the run with his typed message
(`item_context.run_turn`, from `owner_staged`), for at most three hours.
A resident process cannot read that registry, so its ledger reads ask the
mediator (`turn_reads.py check`, a SAFE verb). A read his `full` turn gets
in place of a seal or a keep view carries a `_note` that says it is the
full text; a fixed line carries one that says why.

`chat_reads` lives in the owner-private `remote-llm.json`
(`remote_llm.py set chat_reads full` or `off`); the doctor says which
rule is in force. `init` writes `full` on a new install, where no file
is yet. A missing file, a file with no `chat_reads`, a damaged file and
one that cannot be read all count as `off`, and no update adds the key.
`full` is right only when every mailbox the EA reads may go to a hosted
model whenever you ask in chat. For a read of mail, the table holds while
the mail gate is on (`mail` at `enforce`, `ghost` or `sealed`, or the
`mail` task `local`). With the gate off, as `init` leaves it, the mediator
gives every run any mail in full with either setting, but for the mail that
a rule the user stated keeps ("Rules with no local model", below), which
follows this table with one sentence in place of the record. "A mailbox with
regulated data", above, lists what to set. The hosted Gmail connector does
not follow this setting ("The hosted Gmail connector", below). Lanes that run on
their own read the same with either setting. The work record notes, per
turn, whether the proof was there and the setting (`reads` on a `turn`
record), and per mediated read of kept mail its level and what the turn
got (a `mail_read` decision with the run id), so an export keeps what a
hosted model read apart from what only the local model saw.

### The hosted Gmail connector

A chat turn and a cron agent are granted the connector's
`search_threads` and `get_thread`, by choice; the grants are in
`run-agent.sh` and `preprocessor/chatbot/turn_prompt.py`. These reads go
from the hosted model to Gmail and do not pass the mail mediator, so no
keep level applies to them. For kept Gmail mail that means a hosted
model, in a turn you start or in a scheduled run, can read the message in
full through the connector, with `chat_reads` at `off` too. The keep
levels hold for every Gmail read the mediator runs. When a Gmail mailbox
holds mail that must not reach a hosted model, do not connect it to the
Claude account the EA runs on (claude.ai, Settings, Connectors).

### Files for the Claude app (`handoff_reads`)

The Claude button, or an ask for a hand-off typed in chat, runs one turn
that writes a `.claude.md` file the owner shares into the Claude app
(skills/claude-handoff.md). The button shows only while Claude is set up on
the computer ([Claude or Codex](SETUP.md#claude-or-codex)); a typed ask works
on every install. The file leaves this machine, so its turn
reads mail by its own setting, never by `chat_reads` and never by whether
the ask was a tap or typed words:

| `handoff_reads` | The turn that writes the file | The file's first line |
|---|---|---|
| `off` (the default) | reads each kept message at its keep level, as a lane on its own; runs in a fresh session, so nothing an earlier turn of the conversation read at a higher level is in its context | "mail kept on this machine is in this file only as its keep level allows", then each kept item of the conversation and of the turn's reads at the level the file has it |
| `full` | reads any mail at full, kept mail and a letter's materials too, in the conversation's own session | "by the owner's setting, this file may include mail kept on this machine" |

With `off`, a kept item the owner's own typed words in the ask name (its
sender's name, address or domain) and ask to include ("include", "put",
"add") goes in: code appends it, read at the level his `chat_reads` gives a
turn he started, and the first lines say so. A new install has
`chat_reads` at `full`, so there such an item goes into the file in full;
with `off` a `local` item goes in as its summary. A tap names nothing. The bot
attaches a `.claude.md` file only from such a turn, as code's copy with
that header (`handoff_file.py`); any other turn's stays a path, and a file
the resident stages for upload goes as plain Markdown. The work record
keeps, per file, the setting and each item with its keep level and the
level the file has it (a `claude_file` decision with the run id), so an
export can tell what left the machine.

What code does not decide: the file's prose is the model's, and the
conversation's own messages reach the turn as history, as they reach every
turn of that conversation, so a reply in it that quoted kept mail (a turn
the owner typed with `chat_reads` at `full`) can reach the file.

`handoff_reads` lives in the owner-private `remote-llm.json`
(`remote_llm.py set handoff_reads full`). Set it to `full` only when every
mailbox the EA reads may go to the Claude app whenever you tap the Claude
button: do not use it when a mailbox holds restricted or regulated data
(student records under FERPA, health information, export-controlled or
classified work, anything your institution's data policy keeps off outside
services). The doctor names it on the chat-reads line.

The gate applies under `enforce`, `ghost` and `sealed`; under `off` and
`shadow` only the rules the user stated hold a read back ("Rules with no
local model", below), and the other levels only label. `mail_privacy.FACT_FIELDS` is the one list a `facts`
view keeps. The release log counts reads by level and by the model of the
turn (`EA_TURN_MODEL`, a name kept as data: the request comes from the
resident, so nothing gates on it). `mail_privacy.py report` shows the
counts by level and by reason; the doctor shows the rules in force.

**The rules** are the user's, in plain sentences, and they are a policy,
so they live with the owner: `privacy-rules.json` in the owner-private
directory, beside `remote-llm.json`. Only an owner process reads them for
a decision or changes them. The built-in ones are seeded there:

| Rule | Matcher | Level |
|---|---|---|
| `privacy-keep-list` | anyone on `keep_from_frontier` (owner-private; this rule only shows it and cannot be retired) | local |
| `privacy-applicant-mail` | mail from outside the institution the admissions filter scores as applicant mail | local |
| `privacy-engaged-applicants` | applicant mail where the user has written in the thread or to the sender (the engaged-person store, filled from the user's sent mail), or has moved the sender or the thread back out of the admissions folder | summary |
| `privacy-applicant-files` | the files on applicant mail | local at every level |

A rule the user adds outranks them. A person rule names one address or a
first and last name and may open that person's mail (`summary` or
`full`); a domain rule only keeps mail closer (`local` or `facts`). Nothing
in the store raises the keep list, which only the owner-private config
changes. The first-week questions ask once about applicant mail
(`applicant-mail`: 1 nothing, 2 facts only, 3 summary, the default).

A rule for a person or a domain also decides about an item on the list
before a hosted model works it with no owner asking (docs/llm-lanes.md
2.3). There the item gets the level that mail from its sender, with the
same people copied, would get, also when no record of its mail is stored
(`keep_gate.rules_level`). A copy of an item that is cut to a few fields
carries its people along for that check (`keep_gate.people`). The user's own addresses count for nothing
there, and the stricter of the rule and the record applies.

Only what the user did lifts applicant mail (`privacy_rules.OWNER_ACTS`).
What the sender chose lifts nothing: a sentence that says the message
answers the user, a sentence that introduces a student, a colleague on
the Cc line. The admissions filter still leaves such a message in the
inbox. So a referral from a person the user has never written to is kept
on the machine until the user answers it. The answer counts when it is in
the sent mail of the mailbox the owner's mail tick reads: one sent from a
second account, such as Gmail beside Outlook, does not lift the level. A
record that still holds an older exemption of that kind reads `local` too.

**Rules with no local model.** A rule the user stated holds on every
install: with no model of his own, and with the `mail` switch at `off` or
`shadow` (`privacy_rules.stated_holds`). It counts for a person, a name, a
domain, applicant mail (`topic`) and its files. The keep list and the
built-in rules hold a read back only with the mail gate on.

- No summary of such mail exists, so a reader gets one sentence in place of
  the text: "This mail is private by a rule of yours: open it in your mail
  app." (`mail_privacy.private_line`). A rule at `local` leaves the ids and
  the date. A rule at `facts` leaves the headers, and one at `summary` reads
  as `facts`.
- It holds for a message, a thread, a search, a list and the files, in
  Outlook, Gmail and Mac mail, and for Teams chats. A scheduled run is
  refused such a message and loses its row from a list. A chat turn the user
  typed reads it in full only with `chat_reads` at `full`.
- For one message the mail service reads the thread too, so a colleague's
  message in a thread with a kept person is as private as that thread. A
  thread that cannot be read refuses the read. A row of an Outlook search or
  list is decided from its own headers and preview and the other rows of the
  same thread there.
- An item on the list shows its neutral line ("A kept message from Nov 17
  needs you."). A read or a scheduled run that finds such mail stores its
  level with its ids and no text (`mail_gate.Gate`), so the item, its
  thread and a request that waits in the scheduling queue get it too.
- Two limits. An applicant message whose first lines do not say what it is
  gets its level when it is first read as a whole. A colleague's message in
  a thread with a kept person counts as ordinary mail in a scheduled run
  until a run or a read has seen the kept person in that thread.
- The tagger leaves such mail out of the hosted call and marks it as seen,
  with no category. A plugin of the assistant's account does not get it.
- When the user states such a rule in chat, the line that says it is saved
  says too that Tacitus does not read the text of that mail from then on.
  With `chat_reads` at `full` it says that scheduled runs do not read it,
  and that a chat still does when he asks.
- An install with no stated rule pays one look at the store's time stamp per
  read, and its mail reads as it is.

**When the rules cannot be read.** Nobody can then say whom they name, so
Tacitus keeps mail private and says so. It counts as such when
`privacy-rules.json` is there and cannot be read or is not in its form,
when one entry of it is not a rule the code knows or can match nobody
(its number is named, never its text), when the keep list is not in its
form, when the mail gate's own settings (`mail`, `endpoint`, `model`) are
not values the code can use, and when `remote-llm.json` is there and
cannot be read. A new rule that can match nobody is refused.

- No mail is above `facts`, and mail that the part still readable keeps
  closer stays closer. Every Teams chat is kept.
- With `remote-llm.json` unreadable, the mail gate reads `enforce` and
  every other switch reads off. With `mail` alone not a value it knows, or
  on with no `endpoint` and `model` it can use, the gate reads `enforce`
  too. No pass over the mail runs while there is no model to read it.
  To run with no model of your own, set `mail` to `off`: mail then reads
  as it does with no model set up, and the rules you stated still hold.
  Only a routing table that says `mail` runs on `local` still holds the
  gate then, until it says `auto`. Capital letters and spaces around the
  word do not matter.
- With the gate `off` and an `endpoint` written that cannot be used (it is
  not https, or there is no `model`), a keep list that names a domain or an
  address holds as it does with a model that works: the places that apply
  the rules on their own keep the mail it and the rules name. The status
  light and the doctor say so until the endpoint is corrected or taken out.
  With no `endpoint` written, the list keeps nothing back, as on an install
  with no model.
- With the gate `off`, or with no model of your own, `privacy-rules.json`
  that cannot be read holds mail and Teams chats as above for a user who
  stated a rule. `privacy-rules-last.json` beside it is the last copy that
  could be read, and it tells whether he did. With no such copy, mail is
  held. A user who never stated a rule reads his mail as it is.
- The way back from chat is "repair my privacy rules", on the user's own
  words alone (`preferences.py repair`, applied by `owner_staged.py`). It
  puts the last good copy in place and names each rule it put back. The
  damaged file stays as `privacy-rules-damaged.json`.
- The tagger leaves mail it could not check without a mark, so it sorts it
  once the rules can be read.
- With the gate `off` and a model that works, a damaged keep list alone,
  or damaged rules of a user who stated none, hold less: the places that apply the rules on their own (sorting,
  digests, plugins, open items) hold mail to its facts, and Teams chats
  are read as they are.
- While mail is held back, the status light shows "Your privacy settings
  need a repair" and pushes it. The sentinel's `privacy_readable` check
  says the same line on Slack, where there is no light. `ea-doctor.py`
  names the file, or the entry, and the step. The doctor alone warns of a
  setting that starts with `keep_` and that no code reads, and of a keep
  list with no model of your own, which keeps nothing back.
- No level is stored for mail held for this reason: mail reads as before
  once the file is repaired.

A file that is not there is a new install, and changes nothing. With no
`privacy-rules.json` yet, the rules move into it once from the owner's
preferences (`preferences.json`). While that file is there and cannot be
read, nothing is stored, mail is held as above and the doctor names it; the
next read tries again.

**Open one kept thread.** One quoted applicant can keep a whole thread,
and the people in it can be many, so the user can open that one thread
with one button and no rule for each person. The opened item of a kept
thread in the web chat (docs/webchat.md, "Kept mail") has **Show this
thread to Tacitus**. A line asks first: the hosted models in use can then
read this thread like the user's other mail, new messages in it too, and
no other private thread opens. **Keep it private again** puts the thread
back. It is on each Home item of an opened thread, one in Done today too,
and Settings, Models lists every opened thread with the same button, also
one with no item on Home or no mail left.

- *The act.* The bot, an owner process, writes the conversation id into
  `opened_threads` in `privacy-rules.json`
  (`privacy_rules.open_thread`, called by `preprocessor/thread_keep.py`
  alone). The assistant's account can neither read nor write that file,
  and the copy for display does not hold the list. No mail text, model or
  scheduled lane makes the act.
  The act carries the version of the item the user saw, and the thread is
  part of it: an item that stands for another thread by then is refused,
  with a line that says it changed.
- *What it lifts.* Applicant mail in that thread reads `full`, whoever
  wrote or quotes it, also from `summary` once the user has answered. The
  files on it stay local.
- *What stays.* The keep list and a rule that keeps a person or a domain,
  for a person whose words a message quotes or whom the row names too, a
  message the user's own model held back, and a row written from mail held
  back. The item then has no button, and one line says which of them keeps
  the thread, with no name.
- *Private again.* The thread gets the level its rules give it now, and
  the line after the tap says it: private, the headers alone, a summary,
  or still open when no rule keeps it.
  With no record of the thread left nobody knows its level: its rows then
  keep no words of it, and stay on the user's machine until a message of
  the thread is read again.
- *When.* At once: levels are decided on each read, so the old messages
  need no new pass, and a long-running process reads the file again when
  it changes. The thread's open rows get their new brief with the tap, its
  closed rows too when it is private again. When a row still reads closer
  than its thread, the line after the tap says the item changes later, and
  a later mail tick writes it.
- *With no local model.* Only a rule the user stated about applicant mail
  gives the button there. No record of the thread exists, so the item asks
  the mailbox for the thread when it opens. Where a rule for a person, a
  name or a domain keeps the thread, the line says how to end that rule in
  chat.
- *When there is no button.* No hosted model is set up on this computer,
  nothing keeps the thread's mail from them, or, with the mail gate on, the
  thread has no record yet.

**Mail the user sent.** A message is the user's own when his mailbox shows
that he sent it, and never by its sender line alone (`own_mail.py`):

| Mailbox | What shows it |
|---|---|
| Outlook | the message is in the folder Sent Items (its `parentFolderId` is the id of `sentitems`), it is no draft, and its sender is an address of the user |
| Gmail | the message has the label `SENT` and none of `DRAFT`, `INBOX`, `SPAM` and `TRASH`, its sender is an address of the user, and it has none of the headers a delivered message gets on its way (`own_mail.DELIVERY_HEADERS`: `Delivered-To`, `Return-Path`, `Received-SPF`, `Authentication-Results`, `ARC-*` and others) |

A read verb gives the answer on each row as `sent_copy`. A message that
does not pass is read, scored and kept as any sender's is. That holds for
a sent message the user moved to another folder, a copy that a mailing
list returns to the Inbox, a message in a shared mailbox, and mail other
software sends in the user's name. When the id of Sent Items cannot be
read, the tick leaves such a message for its next run.

In Outlook the lift of a thread and of a person comes from the messages
the tick finds in Sent Items, and it stays when a noted message is moved
later. A sent message that is filed before the tick lists it, or that is
in another folder when the tick fills its stores again, lifts nothing.
Mail from that person is `local` until the user writes to him again. The
tick gives no notice of it. A question that is filed at once is not
seen as a question that waits for an answer either.

An automatic reply (the header `Auto-Submitted` with a value other than
`no`, or a subject that starts with "Automatic reply:" or its form in the
languages of `own_mail._AUTO_SUBJECT`) is not the user writing: it lifts
no thread and no person. The tick asks for the headers of the sent mail.
When that read fails, it counts nothing and tries again on its next run.

The drafts of the user are his own: only his own programs and the EA
write a draft in his mailbox.

```
preferences.py list --scope privacy
preferences.py add --kind instruction --scope privacy \
  --text "Treat Pat Doe as a normal correspondent." --quote "<the user's words>" \
  --match person:pat@example.org --level full
preferences.py retire --id privacy-applicant-mail --quote "<the user's words>"
```

Run as the owner (his own shell), `add` and `retire` change the store at
once. Run by any other process (a chat turn on any model, a scheduled
run, a plugin, a shell as the resident) they check the rule and answer
`{"status": "staged"}` (`owner_staged.py`); after the chat turn the bot,
as the owner, applies the change only when `--quote` holds the owner's
own words from the message that started the turn, as he typed it (the
whole message, or three words or more standing in it as whole words)
and name what the rule is about (the person, the name or the domain, or
applicant mail and its files), and the reply says what was saved or why
not. "Yes, do that" saves no privacy rule: the model reads the owner's
message, so a piece of it is no proof by itself. A scheduled run or a
button's turn has no typed message, so nothing it stages is applied. The
privacy onboarding answer goes the same way (`--text`). A privacy rule
left in the preferences store does nothing; the first owner read after
the move adopted the ones it held, as they were. `state/privacy-rules-view.json`
is the owner's copy for display: the resident's `list` reads it, no
decision does, and the owner rewrites it after every change.

The engaged-person store (`<private_dir>/remote-llm/engaged.json`) holds
each address the user has written to; the tick adds to it from the
user's sent mail, and its first read takes a year of Sent Items. The same
read fills `sent_threads` in the tick's state: the conversations the user
wrote in, with his latest message in each. Both carry the number of the
rule that filled them (`privacy_rules.ENGAGED_VERSION` and `SENT_RULE`).
An entry of another rule counts for nothing: the next tick that can read
Sent Items fills both again. Until then applicant mail is `local`, and a
stored record of the user's own message is not used. The brief of a thread
with such a record gets the stricter level at once, and the thread is
fetched after that read; the other briefs are written as usual. A record
of his own message whose text is in Sent Items is used again; the others
are read again when an open ledger row needs them, within the tick's
limit. A thread that is gone from the mailbox is fetched once, and its
brief then holds no messages. A new
thread from an applicant the user has answered starts at the engaged
level, and the user's reply lifts that applicant's earlier mail too. The
style profiles, the VIP file, the list settings and the project store are
resident space, so none of them lifts a level; a snooze the EA wakes is
no restore by the user (`ea_moves.moved_in_by_ea`).

The people store (`<private_dir>/people/people.sqlite`; the folder 0700,
the file 0600) gives each address and Teams identity a stable person: one
record per person, the addresses and names seen for them and where each
came from, and the "same person?" questions not yet asked. Only the
owner's own processes open it: `people.py build`, run by hand or by the
owner's nightly job. The resident cannot read it, and no hosted model sees
it. Code joins two addresses by itself only on proof (one address written
two ways, one Teams entry that shows both, the user's own addresses);
everything else waits as a question for the user. No keep decision reads
it yet: the keep list, the privacy rules and the engaged-person store
above still decide alone.

The preferences digest shows every privacy rule added or retired too. A
rule that opens mail names one person by address, and nothing in the
store raises the keep list. A rule by name only keeps mail closer: the
sender chooses the name, so a new rule by name that would open mail is
refused with a line that asks for the address, and an older one opens
nothing (it applies only where it is stricter than the level without it;
the doctor lists such rules).

The style profiles (`state/style-profiles.db`, which every hosted lane
reads through `style_profiles.py get`) hold no text of mail kept below
full. The owner's write pass decides each sent message's level with the
same decision; a kept message gives the profile its numbers and its
closing word, and its sample and closing line go to
`<private_dir>/style-kept.db`. A contact the keep list or a rule takes
later is moved out on the next pass. The local writer (`email_writer.py`)
reads the kept samples back as the owner; a hosted reader gets them only
in a chat turn the owner started, with `owner_turn`'s proof and
`chat_reads` at `full` (the project pack the bot adds to that turn). A
turn's own `style_profiles.py get` reads the resident's database, so it
never has them: the writer drafts with them owner-side, and his turn can
read his sent mail itself.

The monthly style report (`state/style-analysis/`, which the resident's
hosted session reads) takes the same decision: a draft-vs-sent pair whose
mail is kept below full stays out of it and is only counted, or read by
the local model as the owner when one is set up (its notes go to
`<private_dir>/style-analysis-kept.json`). Each run also takes such pairs
out of the reports saved before, and the before and after texts of every
pair out of them once their cycle is over; with the work record on, the
pairs are kept there for good first, kept ones too, owner-private.

### Questions about mail (`preprocessor/mail_ask.py`)

A lane that gets the record (sealed mail, or kept mail in any mode)
sees a summary of two sentences, the ask and the deadline. The record
is made from a message's new text, so a forward's record covers the
note above the forwarded part and none of what was forwarded. A lane
asks for a fact the record leaves out:

```
mail_actions.py ask --provider outlook --conversation-id <id> --question "<the fact>"
mail_actions.py ask --provider outlook --message-id <id> --question "<the fact>"
```

The verb runs owner-side (a mediated read, on its own thread like an
image read). The local model reads the whole text, forwarded and quoted
parts included (a reply's quoted history is left to the thread, a
forward is read whole), and the lane gets its answer alone with the
messages it names. The thread's strictest keep level holds, read by the
chat-reads rule: at `facts` the verb answers nothing; at `local` a lane on
its own gets no answer, and a chat turn the owner started gets one as at
`summary`; below `full` the answer is in the model's own words (a run of
12 words copied from the mail is asked again once, then refused) and the
files are not read; at `full` the PDFs are read too. With `chat_reads` at
`full` his turn reads every level as `full`. A cron lane's question about
a kept thread is refused before it runs, as its reads are.

## The shadow run

| What | Where | When |
|---|---|---|
| Extract new mail | `mail_privacy.py tick` | owner cron, every 10 min |
| Reduce each new briefing | `mail_privacy.py shadow-briefing` | owner cron, weekdays at :35 |
| Claude sample: the briefing prompt on the full and on the reduced briefing (Read only, nothing posted), plus a judge's comparison; skipped where Claude is not set up | `mail_privacy.py claude-sample` | Tue and Thu at :50, once a day |
| Re-run each scheduling turn | `sched_agent.py run-job` | spawned by the bot after every Claude turn whose modules include scheduling (scheduling channel, proactive requests, scheduling turns elsewhere); not behind a remote-arm turn Claude redid, whose own row is the measure (llm-lanes.md, section 2.15) |
| Record which threads a mail read handed to a lane | `mail_privacy.note_release` | the mediator, after it answers a read verb |
| Record Claude's staged events and the user's button outcomes | `sched_agent.note_claude_staged`, `note_event_outcome` | the bot |
| Numbers to the health channel, in debug mode alone | `mail_privacy.py report --post` | daily 17:30 |
| Final report and grading sheets (private markdown) | `mail_privacy.py final-report` | posted by the report on `shadow_until` |

The report's header names each switch and the date its window ends. A
line whose measure is not running is left out: the briefing reduction
outside `mail = shadow`, the drafting A/B unless `drafting = ab`, and
the shadow scheduling counters while the ghost week reports the same
turns over its window.

`mail_privacy.py backfill --days N` extracts older mail once. Its output
counts under `waiting` the mail the server gave no answer for: run it
again when the server is up.
`mail_privacy.py redo-withheld` re-extracts mail an earlier version held
back from the remote model.

### What is measured

Mail:
- needs-reply recall and precision against the messages the user
  answered within three days;
- ledger recall (rows created from a thread the shadow saw) and deadline
  recall and same-date rate;
- state and domain tag agreement with `mail_tagger` (Haiku, or the
  remote model itself under `enforce`: then the measure is the record's
  per-message state against the tagger's, two prompts on one model);
- confidential share and kinds;
- how much mail is kept from frontier models, by reason and by level;
- chat reads of a thread the shadow classed confidential or kept, by
  level and by the model that read it (the reads an enforce mode would
  block or gate);
- briefing size before and after, previews replaced;
- latency, cold starts, errors, characters sent.

Scheduling (both sides scored the same way):
- invented times (shadow only: a time not inside a solver window of that
  turn; must be zero);
- validity of every named time per a fresh `validate-draft`;
- rule breaks (dashes, `**`, Teams, weekday/date mismatch, declining,
  tool talk, reply-all on a poll);
- mode agreement and proposed-time overlap with Claude;
- whether the event the user created by button was among each side's
  times;
- latency, steps, schema failures, cold starts, errors.

### Pass levels

- needs-reply: catch at least as many of the user's direct replies as
  Claude's reference labels do on the same messages (`nr_recall_outcome`
  against `nr_recall_reference`), and agree with those labels at an F1 of
  0.9 or more. Even Claude's labels catch only about 77% of direct replies:
  the rest are replies with nothing asked of the user (thanks, courtesy
  notes, small follow-ups), so a fixed 95% is out of reach for any model;
- deadline recall at or above 95%;
- zero invented times;
- graded scheduling replies "send as is" or "minor edit" at 90% or more,
  and no worse than Claude's;
- fewer than 2% mail errors and 5% scheduling errors;
- a fix for cold starts (the server swaps models; a cold call takes
  about 4.5 minutes) before any interactive use.

## Tuning (`preprocessor/mail_tuning.py`)

The first week showed the live extraction prompt missing a third of the
messages the user answered. The tuning harness searches for a better
setup before the clean measurement window starts.

**Decisions versus representation.** The remote model decides (needs a
reply, by when, what action, how urgent, how sensitive) and represents
(a free-text `brief` Claude would read instead of the mail). Decisions
are scored; the brief, the instructions, the thread context, worked
examples, the model, thinking and voting all evolve.

**Labels.**
- Outcomes, automatic: did the user reply within three days, and was that
  reply to this message (no one else wrote in between); ledger rows and
  their deadlines.
- Reference labels: Claude (Sonnet) answers the triage questions from the
  raw message and the four thread messages before it, judging each
  message as of its arrival. Batches never hold two messages of one
  thread, so a label cannot lean on what happened later.
- Mail labelled `keep_from_frontier` (any level below full) never goes to Claude: no reference
  label, and never shown to the optimizer. It is scored on the outcome
  label alone (`nr_recall_outcome_kept`).

**Score.** Weighted: needs-reply F1 against the reference (0.35),
needs-reply recall against direct replies (0.30), action accuracy
(0.15), sensitivity F1 (0.10), reply-by date match (0.10), less a small
penalty for a brief over 700 characters. Pass levels stay as above.

**Splits.** dev: Oct 1 to 5 (stratified sample of 150), val: Oct 6 to the
freeze (100), test: mail received after the freeze. Each candidate is
judged with "today" set to the day the message arrived.

**Search.** Reflective evolution: each round, the two best candidates on
dev go to Claude (Opus) with their scores and up to twelve failures
(missed replies first); it writes two revised setups for each. Finalists
are scored once on val. `freeze --candidate ID` writes the private
`extract-prompt.json`; from then on the live tick uses that setup
(instructions, thread context fetched per message, worked examples) on
the configured model, whatever model the setup was scored on, and the
reports cover mail received after the freeze only.

**Baseline frozen 2026-10-09 12:58 UTC: `c004`.** Four earlier thread
messages, no thinking, one worked example (a "no reply needed" message),
dev score 0.837: catches 95% of the user's direct replies against Claude's
77% on the same messages, 16 of 20 disputes with Claude settled in its
favour by what the user did. Reports from then on cover mail received
after the freeze. Known flaw to fix before the next round: the scored dev
sample takes every "needs a reply" message first, so the example pool
holds only negatives and a candidate asking for 3 or 6 examples got 1 or 3
negative ones. Reserve a balanced example set before sampling, then
re-score the leaders together.

```bash
python3 preprocessor/mail_tuning.py dataset      # cache text and thread (private)
python3 preprocessor/mail_tuning.py outcomes
python3 preprocessor/mail_tuning.py label --limit 500
python3 preprocessor/mail_tuning.py evolve --rounds 4 --children 2
python3 preprocessor/mail_tuning.py board --split val
python3 preprocessor/mail_tuning.py freeze --candidate c0NN
```

## Drafting A/B (`preprocessor/draft_ab.py`)

A live experiment, not a shadow: for each new Outlook draft whose body
came from the `email-author` subagent in a bot run, a blind coin flip
(`qwen_share`, default 0.5) decides who writes the body the user sees.

- **Same context.** The remote model gets what the subagent gets: its
  instructions (`.claude/agents/email-author.md`), the recipient's style
  profile and the voice guide (the two reads the subagent makes with its
  tools, done for it), the caller's prompt, and the text of any file that
  prompt names. Its body goes through the same em-dash fix and replaces
  Claude's body in the draft, quoted thread kept, before the Send card is
  posted. A remote body that is empty, asks for more (`NEED:`) or takes
  over 60 seconds is dropped and Claude's body stays (a fallback).
- **Paired by text.** A draft takes part only when the subagent's
  returned text is its body (`author_match`: 0.6 or more of the body's
  words, in order). A run can make a draft with `email_writer.py` and
  also call the subagent for another email, one whose contact has no
  address yet; that draft is the writer's and keeps its body (recorded as
  mode `writer` in the remote mode). The bot keeps the subagent's result
  whole in the run's tool log for this pairing.
- **Blind.** The card does not say who wrote the body; the assignment is
  in the private store.
- **The score is the user's edits.** The Send button reads the body
  being sent, and after the send records its word-level edit ratio
  against the body shown, whether it was sent unchanged (ratio at or
  below 0.02), and the revision rounds in between; Cancel records a
  rejection (a later send replaces it). Edits made in Outlook, through
  the Edit button or by asking for a revision all count.
- **The other version.** Claude's body is kept for a remote-arm draft and
  the remote body is generated in the background for a Claude-arm draft,
  so each sent draft also says which writer's first version was closer to
  what went out (secondary: the shown version anchors the edits).
- **Scorecard**, in the daily report and the final report: per writer,
  drafts, sent, unchanged, mean and median edit ratio, revision rounds,
  cancelled, fallbacks, and a 95% bootstrap interval for the difference
  in mean edit ratio (remote minus Claude).
- Not covered: drafts made by the cron lanes (the morning sweep), Gmail
  drafts, and drafts written without the subagent.

Switch: `"drafting": "ab"` in remote-llm.json, within `shadow_until`.

**Remote writer.** `"drafting": "remote"` ends the experiment and makes
the remote model the writer of every draft the A/B covered: no draw, no
end date. The subagent still runs first, so Claude's body is the
fallback when the remote one is empty, asks for more or is late (a cold
model swap takes longer than the 60-second limit). The send measure keeps
running; the report shows these drafts as `remote_writer`, apart from the
A/B's numbers. Revisions the user asks for are still written by the
Claude session, and the cron-lane and Gmail drafts stay with Claude.

### Drafting backtest (`preprocessor/draft_backtest.py`)

The A/B replayed on the past weeks' subagent drafts: the remote model
writes from the same prompt (style profile cut to mail sent before the
draft), and each pair is scored by edit ratio against what the user sent
(anchored on Claude, whose body he edited) and by a blind Sonnet judge in
both orders. Kept mail never reaches the judge.

`draft_review.py serve` puts the same pairs on a tailnet page for the
user's own blind vote: the task, the two bodies as Draft 1 and Draft 2
(order drawn per item, notes to the caller cut), a pick and an optional
"send as is / light edits / rewrite" per body. The writers, the sent
email and the judge's verdicts show after the vote. The server listens on
127.0.0.1 under a token path, adds one `tailscale serve` route (refused
while a Funnel is on) and removes it on exit; a request must carry the
node owner's `Tailscale-User-Login`. Votes go to
`draft-backtest/votes.jsonl`; `draft_review.py summary` and the backtest
report give the tally. The user recognises his own sent wording, which
often is Claude's, so the vote leans toward Claude.

### The user's own emails as examples (`preprocessor/sent_index.py`)

The writer drafts closer to the user's voice from their real emails than
from a description of their style. With the `voice_examples` switch on,
`email_writer.py` puts a few of them in the writer's instructions: up to
three to the same recipient that are closest to the brief's `SAY:` part,
then up to three to anyone. Mail the EA wrote is never an example
(`ea_written.py`), and neither is mail from the draft's own conversation.
The record lists the examples by id, date and score.

`sent_index.py sync` indexes Sent Items into `<private_dir>/sent-index.db`
(owner-only): the user's own text, the recipients, whether the EA wrote
it, and an embedding. It reads page by page from a watermark, so a run
that stops on a Graph error resumes where it stopped. The first run starts
at `FIRST_SINCE`; after that the weekly `style_profiles.py sync` hands the
index the mail it already fetched. The embeddings come from an
OpenAI-compatible `/v1/embeddings` endpoint on the owner's machine:
`embed_endpoint` and `embed_model` in remote-llm.json, by default a local
Ollama at `http://127.0.0.1:11434/v1` with `qwen3-embedding:0.6b`
(`ollama pull qwen3-embedding:0.6b`). The examples go only to the remote
writer, which runs when drafting is local; a hosted route turns the
writer off.

Turn it on after the evaluation below shows a gain:

    python3 preprocessor/remote_llm.py set voice_examples on

### Voice evaluation (`preprocessor/voice_eval.py`)

Can the user tell their own email from the writer's? Held-out items are
real emails the user wrote (from the index, never EA-written). The remote
model writes the brief an assistant would have been given for each, and
the writer drafts from that brief once per arm: `baseline` (as today) and
`examples` (plus the user's emails closest to the brief, drawn only from
mail sent before the item and outside its conversation).

- `judge`: the remote model sees four other real emails by the user, then
  the real and drafted emails in both orders, and names the real one. Its
  accuracy per arm is a quick proxy; lower means a closer voice.
- `serve`: the user's blind vote on a tailnet page (the same route and
  owner check as `draft_review.py`). Each item appears in one arm only, so
  no real email is seen twice; the arm and the brief show after the vote.
  A pick rate near one half means the writer passes.

`build`, `generate`, `judge` and `summary` print counts and rates, never
email text. The store is `remote-llm/voice-eval/`.

## Digests on the remote model (`preprocessor/remote_digests.py`)

The two cron lanes that read mail in bulk, `list-digest` (every list in
`list-digests.json`) and the weekly
`admissions-digest`, run on the remote model instead of Claude when the
switch is on. The user approved the remote model for all mail, so no mail
these lanes read goes to Anthropic.

- **Same input, same post.** `list_digest.collect()` and
  `admissions_filter.collect()` read the mail as the preprocess step does.
  The remote model makes the judgment the skill asks of Claude: which
  items to post, their rank and their facts, and which students are worth
  a look. It gets the user's rules for the same scopes (per list entry
  `newsletters`, `newsletters:<list>` and the list's `scopes`; for
  admissions the scopes in the skill's header). Code writes the post in
  the skill's shape and posts it (see "Where it goes"). For list
  digests only,
  `list_digest.archive()` then moves the mail to Archive (`posted`, or
  `silent` with no post when nothing was worth posting).
- **Links.** The model picks links by index and code copies them from the
  item, so the model types no URL in the post. For a `prioritize` list
  with `follow_links`, a first call sets items aside by name, the page
  behind each other item is read owner-side under fetch_url's address
  policy (plain requests, no JavaScript, no PDFs; at most 20 per email,
  nearest deadline first, 2,500 characters each), and a second call ranks.
- **Failure.** An endpoint error, the open circuit breaker or a failed
  post posts nothing and archives nothing. The run exits non-zero and the
  mail waits for the next run. There is no fall-back to Claude.
- **Record.** `remote-llm/digests.jsonl` holds one line per run: counts,
  the disposition, the host and outcome of each fetch, and the post text.
  Stdout (the cron log) carries counts only.
- **Differences from the Claude lanes.** An email the parser cannot split
  is one item, so the post has at most one section for it. A page that
  needs JavaScript reads as empty. With chat on, the post is not copied
  to `~/.ea/state/reports/`. The admissions header uses a colon where the
  skill's template has an em-dash.
- **Where it goes.** Where the enforce-mode digest goes
  (`chat_notify.post_digest`): on the web chat the digest channel, "Mail digests" (kind `digest`,
  made with the first digest); on Slack the `mail-digest` webhook when
  one is mapped, else `ea-assistant`. The Claude lanes' chat
  reader reads only the EA channel and never a channel of kind `digest`,
  so the post's text does not reach Claude. A digest never waits in the
  quiet-hours queue, which sits in the resident's space. The
  `*-digest-latest.json` files the Claude lanes left in `~/.ea/state/`
  are removed when the switch goes on.

Switch: `"digests": "remote"` in `remote-llm.json` (default `off`, no end
date). The crontab runs the module for both lanes:

```
30 15,18 * * *  python3 /opt/ea-system/preprocessor/remote_digests.py list-digest >> /home/<you>/.ea-private/logs/list-digest.log 2>&1
0 8 * * 1       python3 /opt/ea-system/preprocessor/remote_digests.py admissions-digest >> /home/<you>/.ea-private/logs/admissions-digest.log 2>&1
```

With the switch off, each verb execs `run-agent.sh <agent>` from the same
tree, and the Claude lane runs. `--dry-run` always takes the
remote path: it builds the post and prints counts, and it posts, archives
and writes nothing (the post is in the run record).

## Enforce (`preprocessor/mail_gate.py`)

The goal is that no mail reaches Claude in bulk. Claude still reads a
thread when a lane acts on it or the user asks in a room or thread.

- **The gate.** The preprocessor's detectors run on the raw inbox (a
  "thanks" the remote model files as FYI still proves a thread is not
  dropped). What they return goes through `mail_gate.Gate` before the
  ledger, the scheduling queue or any lane's JSON sees it: actionable
  mail (needs a reply, a task, a decision, a meeting time) carries the
  remote model's summary, ask, due date and offered times in place of
  the preview; FYI and awaiting-reply mail is left out; mail kept on
  your machine (level `local`) is left out, and mail kept at `facts` or
  `summary` passes as its level's view, marked `kept_level`. Subjects,
  senders and ids stay. Each mode's JSON carries a `mail_gate` block with
  the counts.
- **Held mail.** Mail the remote model has not read is read inline
  (four at a time, 60 to 120 seconds per run); what is still unread is
  held, out of the run's seen sets, so a later run surfaces it. Mail
  unread four hours after it arrived passes as sender, subject and ids
  (`remote_unread`), so an endpoint outage loses nothing. It
  is read once the endpoint answers again.
- **The remote digest.** `mail_gate.py digest` (cron, three times a
  weekday and once a day at weekends) posts the left-out mail to the
  web chat's digest channel ("Mail digests", kind `digest`), or on Slack
  to the `mail-digest` webhook:
  kept mail first (flagged when it needs a reply), then FYI mail by
  domain. Code renders it from the remote model's records; no Claude
  model sees it, and the briefing's chat reader reads none of those
  places. With none of them (Slack without that webhook, or no chat) it
  posts nothing, says so and keeps its window for the next run; the EA
  channel is never the fall-back. Mail the list digest covers is not
  repeated. Mail read late (after an outage) is in the first digest after
  its read, for three days after it arrived; each message is in one digest
  only. It is a diagnostic: it posts only in debug mode
  (docs/webchat.md, Debug mode), and with debug mode off each run still
  moves its window on.
- **Cron lanes' reads.** A `cron-` run (a Codex ghost's `cron-ghost-codex-`
  included) reads no `local` thread through the mediator: a read of one
  such message or thread is refused before it runs, and search and list
  results lose those rows (`mail_privacy.release_precheck` /
  `release_filter`). Every lane, a cron lane or a bot run (a room, a
  thread, the DM, on Claude or Codex), gets a kept message as its level's
  view and is refused the files of a kept message; a turn the owner typed
  reads both in full unless `chat_reads` is `off`.
- **When the check itself does not run.** With the mail gate on, or with a
  rule the user stated, a read of mail or of a message's files that was not
  checked is refused in every lane, on Outlook, Gmail and a Mac's mail (`mail_mediator._gate_error`,
  which knows these verbs without the gate). A chat turn, on Claude or
  Codex, gets one sentence to pass on: the mail was not shown because the
  privacy check did not run, this does not mean that anything is missing,
  and asking again usually works. The mediator's log has the reason of a
  read it refused. A chat turn the owner typed with `chat_reads` at `full`
  still gets the text of its mail, with a note that kept mail can be in it
  unmarked: his registry of live turns and his setting show that he opened
  it, not the gate. The files of a message that the check did not decide,
  and the list of them, stay refused there. A thread he opened with the
  button is no exception, since only the gate can say whether another rule
  keeps mail in it. A draft, a flag or any other write goes on, and with
  the mail gate off and no such rule nothing is refused.
- **The files of an Outlook message.** Before a file is handed over
  (`download-attachment`, `scan-attachments`, `read-attachment`,
  `describe-attachment`, and the letter lane's own fetch), the mediator
  reads the message and its thread from the mailbox and decides from
  them (`mail_privacy.file_decision`): every address on each message, the
  text, the people a quoted or forwarded text names, and any record of
  the thread. The strictest message decides for the whole thread. An
  error, a thread that cannot be read whole, a message of the thread that
  names no sender (a draft aside) or a person on it given by a directory
  name in place of a mail address refuses the file in every lane, and the
  mediator's log has a line with the reason. A thread that quotes more than 400
  people keeps its files. The check is one Graph request for the thread, or
  two when the mediator does not know the thread yet, and one more for a
  thread over 100 messages; it has 20 seconds, the reading included, runs under the Graph gate,
  and serves the thread's next files for one minute. A download by a
  file's id lists nothing first, so with a known thread it makes the same
  number of requests as before the check. The list of a message's files
  passes the same check in a cron lane and in a turn the user did not
  type, and is refused for a message kept on the machine; at `facts` and
  `summary`, and in a turn he typed, the file names are part of what the
  lane reads. An error refuses the list too, so a thread that cannot be
  checked gives no list in those lanes, though no message of it is kept.
  The rule does not depend on the model the turn runs on: the mediator
  cannot prove that model. The draft verbs can name files in their answer
  (a Gmail forward, a file taken off a draft, a Gmail draft's preflight).
  Where the list is refused, they give the number of files with no names
  (`mail_mediator._names_as_count`). A turn the user typed with
  `chat_reads` at `full` gets the files with no check.
- **A file that is itself mail.** A saved message (`.eml`, `.msg`,
  `winmail.dat`, a mailbox) has people and text of its own, which the
  message it came with does not name. So the mediator looks at each
  downloaded file before it hands it over (`mail_privacy.release_files`),
  on Outlook and on Gmail: its name, its type and its bytes. A `.msg` file
  counts only when its bytes are an Outlook file's, and a git patch, a
  series of them and a web page saved by a browser do not count. Text
  counts as saved mail when it starts with a sender and a header only mail
  has, or with the lines a mail program saves: a sender, people with an
  address, and a date or a subject. People given by name alone count when
  the text says when it was sent, to whom and with what subject; a memo
  that has a date in that place comes through. The lines count in the language the
  mail program wrote them in (eight of them besides English), in any
  Unicode form, and under the line that marks a forwarded message. The
  look is for a saved mail that somebody attached without a thought for
  the keep rules, in the forms that ordinary programs write.
- **An archive** is handed over only when the mediator looked through it
  completely. Each byte of a ZIP file has to belong to a member, to the
  directory or to the end record (up to 16 zero or white-space bytes may
  follow it), each member has to unpack to the size
  and the checksum the directory gives (in the 32-bit or the 64-bit form),
  and each member has to pass the check of a file. A file in a file is
  looked through the same way, four levels down.
- **An Office file** (`docx`, `xlsx`, `pptx`, `odt`) is a ZIP file, so the
  same rule holds. A picture that Office stores with gzip (`.emz`,
  `.wmz`, `.svgz`) is unpacked and checked. An old Office file (`doc`,
  `xls`, `ppt`) is an OLE file, and so is an object in a new one. Its
  bytes are searched for an Outlook message, for the name of a stored mail
  file, and for an archive. A ZIP file that Office itself puts there (a
  theme, a chart's sheet, another Office document) is known by the names
  of its members and comes through; another archive is refused. The
  objects stored inside an OLE file are not opened, so the text of a file
  in one is not checked.
- **Every other archive** is refused: one with a password, another
  compression method or damage, one of another kind (`.7z`, `.rar`, `.gz`,
  `.tar` and the like, by name, type or bytes), a file that holds one, and
  one past the limits. A name that scans and meshes have too (`.001`,
  `.z`, `.br`) counts only when the bytes are not text, a picture or a
  PDF, and the small file that macOS puts beside each file of a ZIP file,
  under the same name, is no archive. The limits are 10,000 files, 128 MB
  of content and two seconds of work for the whole look, all levels
  together, and they are checked before the work. Time that other work
  takes on the machine does not count.
- **Who is refused.** Saved mail, such an archive, and a file of a
  message that is attached to a Gmail message are refused in every lane
  but a turn the user typed with `chat_reads` at `full`. The user opens
  it in the mail program. The text of an attached Gmail message is not
  part of the text of the message that carries it.
- **Gmail reads.** A Gmail read through the mediator (`gmail_client.py`
  `search`, `get-message`, `get-thread`, `get-draft`, `list-attachments`
  and `download-attachment`, `mail_actions.py --provider gmail`, and
  `graph_actions.py get-gmail-draft`) passes the same rule as its Outlook
  twin (`mail_privacy.gmail_read`). The local model keeps no record of
  Gmail mail, so each row's level is decided in code from the row itself:
  its sender, its recipients and the text it carries. A kept row comes
  back as the keep view an Outlook row gets. For a message or a thread
  read, the local model reads each kept row's own text for that one read
  (`mail_privacy._transient_records`, through `process`, the function
  that reads Outlook mail) and the view is made from its record: the
  summary, the ask and the dates at `summary`, the record's facts at
  `facts`. The record is written to no file. The mediator holds it in
  its own memory (400 records at most, gone at its restart), by the
  message's id and a digest of its text, so a second read of the same
  message asks the local model nothing. No thread and no file is read
  for it. Reads that need new records take turns with the local model,
  and each waits 20 seconds at most from the start of its turn; when they
  end, no further call starts, and a call already with the model
  ends on its own and serves the next read. Such a late call keeps its
  place with the model until it ends; a read whose turn finds no free
  place asks nothing and comes back at once. A thread with more kept rows
  than one read takes gets its newest rows first. A row the model was not
  asked for or does not answer for in time, a draft (alone or inside a thread) and a
  search row come back with no summary (`remote_unread`; with
  `read_again` when one more read has the model read it). A cron lane
  loses a row kept on the machine and is refused such a message or a
  thread that holds one. The release log counts a Gmail read as it does
  an Outlook one, with `provider` on each row.

  No row is more open than its thread. With no record to give a thread's
  level, the mediator reads the thread itself, owner-side, before it
  serves one message, one draft or a message's files, and takes the
  strictest level among the thread's messages; a thread it cannot read
  refuses the read. A search reads each distinct thread of its rows, up
  to `GMAIL_SEARCH_THREADS` (25); a row of a thread past that, or of one
  that cannot be read, is withheld as kept. A forward opens a thread of
  its own, so text that a message quotes or forwards counts as the text
  of the people named on its header lines (`From:`, `To:`, `Cc:`) and on
  a reply's "On ... wrote:" line. Quoted text with no such line and no
  kept message in its thread is not recognised. A turn that reads in
  full (`chat_reads`) asks for no thread.

  The files of a kept Gmail message, and the list of them where an
  Outlook message's list is refused, are refused before the read runs:
  the mediator reads the message and its thread first to decide. A row
  at `full` comes back as the Gmail verb printed it, in every mode. This
  is the rule for every Gmail read the mail mediator runs. It is not the
  rule for the hosted Gmail connector ("The hosted Gmail connector",
  above).
- **The tagger** (`mail_tagger.py`) calls the remote model instead of
  Claude Haiku. Under `off` or `shadow`, with a local model set up, the
  hosted tagger still never gets kept mail: those messages go to the
  local model in a batch of their own.
- **The writer.** With `"drafting": "remote"`, lanes get email bodies
  from `email_writer.py write` (a mediated verb that runs on its own
  mediator thread), the `email-author` subagent only on a fallback;
  `draft_ab.note_writer_draft` matches the draft to the writer's record
  so the send measure covers it. The brief is ea-bot's text, so each one
  sent is also recorded in the owner-private `outbound-owner.jsonl`
  (size, hash, first 200 characters, size of the whole request), and the
  daily outbound review posts a count and size line.
  On a thread or to a recipient kept below full, in a run the owner did
  not start with `chat_reads` at full, the body stays owner-side: the
  writer makes the draft itself and the lane gets its id and a fixed line
  (docs/llm-lanes.md 2.4).

**Teams chats.** The keep list and the person, name and domain rules hold
for Teams chats too (`mail_privacy.chats_view`, on
`privacy_rules.chat_decision`), wherever mail is gated (`mail` at
`enforce`, `ghost` or `sealed`); elsewhere the rules the user stated hold
for them alone. One owner-side function serves the
briefing data, the priority check and the mediator's release of
`get-teams-chats` and of an owner plugin's `get-teams-dms`. A chat with
anyone in it kept below full comes back as a fixed line: how many messages
and when the last one came, with no name, topic, id or text. The other
chats come back whole. The applicant rules do not apply, since a chat is
not scored. The owner's own chat turn with `chat_reads` at `full` reads
every chat in full, as it reads mail.

A rule needs the person's address. Graph gives one for each member of a
1:1 or group chat; an entry without one, an author who has left the chat
and a member list Graph cut short count as a person the rules cannot
check. When the keep list or a rule names an address or a domain, a chat
with such a person is kept.

Some sources give a person's directory id and no address: the teams-dms
plugin from version 1.1.0 for everyone, Graph for an author who has left.
`preprocessor/teams_directory.py` then finds the address in the list
Microsoft keeps of the people you work with (`/me/people`, permission
`People.Read`, on the mail sign-in), by the exact id. Microsoft's page for
that list calls the id only "the person's unique identifier". For a user of
your organization it was the directory object id in every case measured, and
an id of another kind would match nobody. A name never proves who a person is. The entry must be
a user of your organization with an address, and every address on it must be
readable. A guest, an outside contact, an id the list does not hold and a
group with one unknown member stay kept. So does every such chat when the
list cannot be read, when the sign-in has no `People.Read` (the published
app does not ask for it), and with a plugin older than 1.1.0, which gives
no ids.

Every address Tacitus knows for a person is held to the rules, and the
strictest answer stands: the address the chat gives, the addresses in the
list, the sign-in name, those the list has under the same full name, and
those the people store holds for the same person. The last two can hold a
chat back but never open one. A rule by name is held to the name the chat
shows, the name in the list and the names in the people store. An address
or a name found this way is used for the decision and is not added to the
chat.

A rule for one address covers a person's other addresses only when Tacitus
knows that they are the same person's. To keep a person's chats, name the
address they have at your organization, or add a rule for each address and
one by name.

The list is one request, kept in `teams-directory.json` in the owner's
private directory for 24 hours. It is read for the first chat that has an
id, also when the chat gives the address. An id it does not hold, for a
person with no address, starts a new read, at most once an hour, and a
failed read is tried again after 15 minutes. An older list is not used:
without a current one, a chat that gives its addresses is held to those,
and one that gives none is kept. No request is made when no keep list and
no rule can hold a chat back.

When the rules cannot be read (above), every chat is kept. A Teams answer
with content outside its list of chats is refused, and a scheduled run gets
no chats when the check itself fails.

Not covered: the user's own sent mail where it appears, ledger notes
written before enforce, and the other verbs of a plugin.

## Operating it

The switches are read and set with `remote_llm.py switches` and
`remote_llm.py set <switch> <value>` (docs/llm-lanes.md, section 1).

```bash
python3 /opt/ea-system/preprocessor/remote_llm.py status     # switches, key, store
python3 /opt/ea-system/preprocessor/remote_llm.py ping       # one tiny request
python3 /opt/ea-system/preprocessor/mail_privacy.py status
python3 /opt/ea-system/preprocessor/mail_privacy.py report   # numbers so far
python3 /opt/ea-system/preprocessor/sched_agent.py report
python3 /opt/ea-system/preprocessor/sched_agent.py run-text --force --text "..."  # one manual turn
python3 /opt/ea-system/preprocessor/remote_digests.py list-digest --dry-run       # counts only
```

To stop a part, set its switch (`remote_llm.py set mail off`, and so on;
docs/llm-lanes.md, section 6). To remove what was stored:
`mail_privacy.py purge`. A commit that changes mediation code restarts
the mediator as well as the bot.

## Sealed mail and the live scheduling agent

Two values added after enforce, both documented in `docs/llm-lanes.md`:

- `mail = sealed`: every lane's mail read, rooms and threads included,
  returns the remote model's record in place of the text, except in a
  turn the owner typed with `chat_reads` at `full`
  (`mail_privacy.seal_output`, applied by the mediator's `release_filter`).
  A message it has not read is extracted inside the mediator within a
  budget. The thread brief (`mail_privacy.thread_brief`, written onto the
  ledger row by `sync_briefs` at the end of each tick) carries the same
  facts, so a Claude session can act from `ledger.py get` alone.
- `scheduling = enforce`: the scheduling channel and the proactive
  scheduler are answered by `sched_agent.run_live` before Claude would
  start; its writes run as the resident under the turn's run id, so the
  bot's Send and Create buttons follow as for a Claude turn. A turn that
  fails before writing anything falls back to Claude.

Each is gated by a ghost week (`ghost_week.py`): `mail = ghost` and
`scheduling = shadow --days 7` record what the cutover would have done,
a judge grades it daily, and the final verdict (GO, NO-GO, NOT ENOUGH
DATA) is what `remote_llm.py set` checks. `ghost_backtest.py` runs the
same judge on past exchanges from the EA's transcripts, grading the
ledger brief beside the record and, with `--replay`, re-running turns on
the sealed inputs for a true A/B.

## Not built

The calendar shim live, pseudonymization,
the local model's stored records for Gmail mail (so `sealed` seals no
ordinary Gmail mail, and a Gmail thread has no thread brief),
the seal on files (`scan-attachments` and `download-attachment` return the
text and files of normal mail in every mode, `sealed` too), and the live
agent for scheduling turns inside the EA channel, the DM and the project
rooms, which stay on Claude because those sessions hold the rest of the
conversation.
