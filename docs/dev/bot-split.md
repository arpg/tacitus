# Taking ea-chat-bot.py apart

`ea-chat-bot.py` was one file of 20,171 lines: 596 top-level functions, two
classes, and `handle_message_async` alone 1,475 lines. It held prompt
assembly for four lanes, the tools text, the card builders and their
handlers, the staged-action claim protocol, send execution, the reply check,
sessions and queues, and seven background loops. The code audit
(work package 11) asks for it to come apart one area at a time, by moves
that change no behavior, each deployed alone.

This note is the plan and the record. Parts 1 and 2 are done; part 3 and
after are listed at the end.

## The rule: a move changes no code

- A function or class moves with its decorators, signature and body
  unchanged. A constant moves with its expression unchanged.
- `scripts/dev/bot_split.py` makes every move from a spec (`PARTS`), so a
  move is a rerun, not an edit, and proves it: `check` compares the base
  revision's `ea-chat-bot.py` with the bot and its parts now, node for node.
- The bot imports every name a part defines back into its own namespace.
  `bot.<name>`, the calls inside the bot and every test that reads the
  bot's source find each name as before.
- A part never imports `ea-chat-bot.py`. Parts import each other in one
  direction only (the order of `PARTS`).

## Where the parts live, and why

The parts are modules of the package `preprocessor/chatbot/`, beside
`preprocessor/chat/` (the chat front end).

- **Not botcore.** `botcore/botcore/` is the chat front-end abstraction: a
  package that installs on its own and knows nothing about mail or a
  user's data (`botcore/README.md`). Every area in part 1 reads EA state
  (drafts, the ledger, the resident's files, the mediator) and imports
  `preprocessor` modules, so it belongs on the EA's side. Code moves to
  botcore when it is front-end-neutral and EA-free; the candidates are
  listed under the later parts.
- **Inside `preprocessor/`.** The deploy hook (`.githooks/post-commit`)
  and the macOS deploy restart the bot, and the sentinel counts the
  running bot stale, when a file matching `preprocessor/.*\.py` changes; a
  new top-level directory would deploy without a restart. The deploy and the signed release are `git archive`s
  of the whole tree, so the new files need no manifest entry there. The
  release smoke compiled `preprocessor/*.py` only: it now compiles
  `preprocessor/chatbot/*.py` too (`scripts/update.py`, `smoke`), and so
  does CI's syntax check (`.github/workflows/ci.yml`).
- **One package, not loose files.** `preprocessor/` holds some 250
  modules; the bot's parts are many more once all parts are done, and
  they read best together.

## How a part is wired

- **Imports.** A part imports what its code reads in the form the bot
  imported it (`import rate_limits as _rate_limits`,
  `from preprocessor import brand as _brand`), so each name is the same
  module object in the part and in the bot. The bot puts `preprocessor/`
  on `sys.path` before it imports any part, as before.
- **The logger.** `log = logging.getLogger("ea-chat-bot")` in a part is the
  bot's own logger object.
- **Bound names.** A few of the bot's runtime objects cannot be imported:
  the chat front end (`FRONTEND`), the card registry (`_CARDS`), the
  resident's user, home and Claude binary that the isolation check settles
  at start, values read from the profile at start, functions still in the
  bot, and names another part defines that the bot imports further down. A
  part lists them in `BOUND`, holds `None` for each, and the bot binds them
  (`chatbot.bind`) right after it imports the part, at the place the
  part's code used to start. `bind` takes exactly the names in `BOUND`, so
  a missing or extra name stops the bot at start. `bot_split.py apply`
  refuses a bound name that the bot sets again after the bind (a `global`
  statement included), and a part whose import-time code (a decorator, a
  default argument, a module-level statement) reads a bound name. So from
  the binding on, the part and the bot hold the same object for the whole
  run.
- **A late bind.** When the bot makes a bound name below the part's import
  (a function defined further down, `handle_message_async` above all, or a
  name of a part the bot imports later), the bind goes right after the
  statement that makes the last of them, after any binds of earlier parts
  that stand there, so a rerun keeps the order of `PARTS`. The import stays
  where the part's code began, so the bot's code below finds its names as
  before. Between the import and the bind no code of the part may run while
  the bot is imported: `apply` refuses a module-level statement there that
  calls a function of the part, or a function of the bot or of a part that
  reaches one (by the names each reads, transitively). Storing a reference
  is allowed (Home's hooks, which the front end calls once it runs, from
  `main`), and `INERT` names the calls known to run nothing they are given
  (`chatbot.bind`, the commute's `set_hooks`, the room lock's decorator).
- **Handlers.** A handler moves with its area, its decorator unchanged.
  The decorator runs as the part is imported, so the part imports the
  registry, `app`, from the package: the bot puts its registry there
  (`_chatbot.app = app`) the line after it makes it, before it imports any
  part with handlers, and each handler registers where it stood in the bot,
  in the same order. `bind` refuses a part whose handlers went on another
  registry (one imported before the bot set `app`), and a part imported
  alone, in a test, registers on the package's own registry, which nothing
  dispatches. This is the one pattern: `file_drop.py` and `transcripts.py`,
  new code written before the registry was on the package, keep thin
  `@app.action` wrappers in the bot that call into them; part 3 moves those
  wrappers into their parts.
- **What stays.** A statement that reads a bound name at import stays in
  the bot and is bound to the part: a path made from `EA_DIR`, a value made
  from the front end or the profile. So does a function that reads a name
  the bot sets again (`_DRAINING`, `BOT_USER_ID`, which a `global` statement
  sets): the part's copy would keep the old value. `apply` refuses a part
  that imports from a part the bot imports later (that part and its
  handlers would load at this part's import), a moved name a `global`
  statement sets where the bot reads it, and moved code that reads
  `__file__` or `__name__`.
- **Patched names.** One test imports the whole bot
  (`tests/test_post_draft_hook.py`) and patches `_private_tmp`,
  `_remote_text` and `_replace_dashes` on it before it calls the dash
  rewrite; `patch("subprocess.run")` replaces the module's attribute, which
  every part reads too. None of the three moved and no moved function reads
  them, so each patch reaches the same code as before. No test patches on
  the bot a name that moved code reads; the tests of the new-code parts
  (`file_drop.py`, `transcripts.py`) set the names those parts are bound on
  the part itself, which no move touches. No module looks a moved name up
  on the bot at run time (`transcript_offer` loads the file-drop part by
  its module name). Every other test reads the bot's source and runs
  slices of it with its own names, which a move does not touch.

## Part 1

Nine parts, 4,285 lines and 151 functions and classes, from the areas
least tied to the bot's globals. `ea-chat-bot.py` goes from 20,171 lines to
16,013 (the imports back add 127).

| Part | What it holds | Lines moved | Defs | Bound |
|---|---|---|---|---|
| `sched_trace.py` | The scheduler trace: which scheduling tool fired, the footer and the dump | 211 | 5 | none |
| `turns.py` | A turn's clocks, the owner's typed words per message, the in-flight keys, session locks and the dispatch registry | 215 | 14 | none |
| `claude_run.py` | The isolated command line, the streamed run, its result, stopping a thread's runs, the mediator checks | 630 | 16 | 6 |
| `turn_prompt.py` | Skills and operating instructions, lane directories, thread-turn notes, mail read ahead, the briefing extract, indexes, the scheduling context, tool grants and the tools text | 1,068 | 26 | 8 |
| `cards.py` | The confirmation card builders and `_post_card` | 677 | 33 | 2 |
| `event_reads.py` | The owner-side event reads behind Reschedule and Delete cards | 225 | 9 | 3 |
| `staged_claims.py` | The staged-action claim protocol: files, tokens, the atomic claim, recovery | 422 | 18 | 2 |
| `arms.py` | The reply check for project rooms, the Codex and remote arms' turns, withheld revisions, Claude's backstop | 531 | 18 | 11 |
| `handoffs.py` | Hand-offs from the remote briefing and their loop | 306 | 12 | 9 |

The isolation check (Layer 1, docs/SECURITY.md) stays in the bot with its
startup audit line; `claude_run.py` is bound the user, home and binary it
settles. In the claim protocol, the claims moved and the posting
(`_staged_route`, `_post_staged_action`, `_post_claimed_actions`) stayed,
since it calls handlers defined later in the bot; the section's end marker
stays with it. The reply check's section header stays in the bot above its
import. In `claude_run.py` the streamed run comes last, so a block of it
ends where the file ends, as it ended at the logging section in the bot.

### What stays in ea-chat-bot.py

The entry point and its wiring: the secrets, the front end, the handler
registry and the card registry, the values read at start, the isolation
check, the logging setup and the binding of each part. The handlers
(`@app.action`, `@app.view`, `@app.event`), `handle_message_async` and its
helpers, the pollers and loops, and `main`.

### The proof

- `python3 scripts/dev/bot_split.py check --base <the revision before>`:
  every function and class of the old bot is in the bot or a part exactly
  once with the same AST, every other statement is there as it was, and
  what the move adds is listed by kind (docstrings, imports, loggers,
  `BOUND` and its placeholders, bind calls). An import the move adds binds
  a name as the old bot did, and the bot's import of a part names exactly
  the part's definitions, none bound again in the bot.
- `scripts/boundary_lint.py --all`: the same 13 hits before and after; the
  staged claim's accepted rename moved with its file
  (`tests/boundary_baseline.json`).
- The prompt evals (`tests/evals/run_evals.py`) build byte-identical prompts;
  `tests/test_packs.py` passes unchanged.
- The wall, its browser files and `tests/webui_stress.py`.
- `tests/test_bot_parts.py` pins the wiring for good: the bot imports back
  every name of every part, a part never imports the bot, the parts import
  in one direction, each `BOUND` list is bound once with the bot's objects
  of those names, every part imports, and the release smoke and CI compile
  the parts.

### What the tests needed

The tests read the bot's source and run slices of it. `tests/bot_source.py`
gives them the bot and its parts: `text()` (each file ends in a line of its
own, `def _end_of_file():`, so a slice from one def to the next stops at
its file's end) and `block(start, end)` (a block a part took the start of
ends where the part's file ends). A test that read `ea-chat-bot.py` reads
`bot_source.text()`; a slice whose end stayed in the bot became a
`block()`; a list of files scanned for a rule (the brand words, the
retired labels, hard-coded zones, model names in branches) gained the
parts; two allowlists name the parts (`tests/test_boundary_tripwire.py`)
and the baseline line moved with its file. `scripts/llm_lane_examples.py`
reads the hand-off prompt builders from `handoffs.py`. `tests/test_post_draft_hook.py`
and `tests/test_update.py` still read `ea-chat-bot.py` itself: one counts
the handlers, which stay there, the other the bot's own path.

## Part 2

Six parts, 3,780 lines and 152 functions and classes, 10 of them
handlers: the Replies card and Home's cards (the plan's part 2), and three
of the loops. `ea-chat-bot.py` goes from 16,120 lines to 12,436 (the
imports back, the binds and the registry line add 179).

| Part | What it holds | Lines moved | Defs | Handlers | Bound |
|---|---|---|---|---|---|
| `private_state.py` | The path of an owner-only store, with the one-time copy of an older one | 27 | 1 | 0 | 1 |
| `cases.py` | Work cases: a new case's decision, a block per open case, the date ladder's loud rungs, the presses and their turns, Home's choices on a case | 583 | 25 | 3 | 12 |
| `replies.py` | The Replies card, its taps and drafting turns with their record; Home's items opened in place and the owner's notes on one | 2,160 | 94 | 6 | 27 |
| `sched_dialogue.py` | The proactive scheduling dialogue, the holds on offered times, the invite a confirming reply leaves | 598 | 22 | 1 | 16 |
| `router.py` | The resident router and the watchdog | 298 | 5 | 0 | 19 |
| `doc_review_watch.py` | The watcher of working documents under review | 114 | 5 | 0 | 9 |

`private_state.py` comes first. A part that keeps a store makes its path
with `_private_state` as it is imported, which a bound name (None until
the bind) cannot do, so the parts import it; the bot imports and binds it
where the function stood, before any of the bot's own code calls it.

Where the order asked for more than a move:

- Work cases and the Replies part call each other. The bot imports cases
  first, where it stood above the Replies section, so the Replies part
  imports the case cards and `_press_value` from it, and cases binds the
  three Replies names it reads (the item conversations and
  `_strip_slack_markup`). Both are bound right after `handle_message_async`,
  and nothing between their imports and that bind runs their code: the
  window holds Home's hooks, which store references.
- The router reads the scheduling dialogue's two sweeps, which the bot
  imports below it, and is bound right after that import.
- Stayed in the bot: `_CARDS_HERE` (made from the front end),
  `_reply_after_run` (reads `_DRAINING`) and the commute in the Replies
  section; the scheduling queue's path (made from `EA_DIR`) with the
  section's header; the review URL's pattern (made from the profile); the
  catch-up (reads `BOT_USER_ID`).

### The proof

- `python3 scripts/dev/bot_split.py check --base <the revision before>`:
  every function and class unchanged; the statements the move adds are 6
  docstrings, 67 imports, 5 loggers, 6 `BOUND` lists, 84 placeholders, 6
  bind calls and the registry line. A rerun of `apply` from the base bot,
  all at once or one part at a time, makes the same files.
- The registry: the bot imported as `tests/test_post_draft_hook.py`
  imports it holds, before the move and after, the same 62 handlers in the
  same registration order (51 actions by name, 4 by pattern, 3 views, 3
  events, the message handler). After that import every global a part's
  code reads is the very object the bot holds under that name (659 names).
- `scripts/boundary_lint.py --all`: the same 13 hits before and after.
- The prompt evals: 20/20, every assembled prompt byte-identical;
  `tests/test_packs.py` passes unchanged.
- The wall after each part's commit, its browser files and
  `tests/webui_stress.py`; the diagnostic run that fails a slice crossing a
  file's end is clean.
- `tests/test_bot_parts.py`, which also passes in a copy of the tree with
  no `.github` and no git, pins the new wiring: every bind comes after the
  names it gives, a part with handlers imports `app` from the package
  after the bot put its registry there, and `bind` refuses a part whose
  handlers are on another registry.

### What the tests needed

- `tests/test_post_draft_hook.py` counts the handlers in
  `bot_source.text()`.
- `tests/test_reply_card.py` runs the Replies part's section and then what
  stayed in the bot up to the quoted-thread toggle, the code one slice ran
  before, and reads Home's hooks where the bot sets them.
- `tests/test_case_surface.py`, `test_quiet_cases.py` and
  `test_letter_surface.py` read the cases section from its part.
- `tests/test_boundary_tripwire.py` lists the three parts with an owner
  write, each in the owner-private directory.
- `tests/test_bot_parts.py` binds `private_state.py` a scratch EA tree when
  it imports a part alone, as the bot binds its own first.
- `scripts/llm_lane_examples.py` reads the untrusted-field fence from
  `sched_dialogue.py`.

## Rerunning a part after a merge

A part is done when the bot no longer defines its first name. After a
merge that touches the bot, take the other side's `ea-chat-bot.py`, run
`python3 scripts/dev/bot_split.py apply`, and every part is made again from
it; `check` then proves the result.

## Part 3 and after

Each part is one pull request, deployed alone, between feature work: it
conflicts with any open pull request on the bot.

1. **Part 3: the staged posting and send execution**: the rest of the
   claim section (`_staged_route`, `_post_staged_action`,
   `_post_claimed_actions`), the draft-confirmation registry, deferred
   sends, the passkey for a send, `_execute_send` and the Send card's
   builders. The registry calls into the Replies part (a Send card tells
   the Replies rows of its draft) and the Replies part reads the registry,
   so one side binds the other's names; five of the Replies part's bound
   names become imports. The `file_drop.py` and `transcripts.py` wrappers
   move into their parts, so every handler follows the one pattern. The
   audit's third item.
2. **Part 4: the rest of the handlers and their pollers**: App Home and
   its publisher, project rooms and their hygiene loop, publish and plugin
   cards with the pending-events and plugin-card pollers, close proposals,
   usage tips, quick answers, the draft edit and quoted-thread handlers,
   the event approvals, the catch-up and the bot's own commands.
3. **Part 5 and after: `handle_message_async`.** Not a move: it is one
   function, so cutting it changes bodies. It comes apart along its
   phases, one pull request each: the gate (draining, withdrawn messages,
   quick answers), the session and lane choice, the prompt, the run with
   its retries and fallbacks, and what follows the run (claims, cards,
   footers). Each phase becomes a function with explicit inputs. The four
   prompt templates become builders in `turn_prompt.py` that take the
   turn's values; their proof is byte-identical prompts on the evals and
   `tests/test_prompt_size.py`.
4. **Into botcore**, once front-end-neutral and free of EA state: the
   in-flight keys and session locks, the watchdog of a dead connection and
   the text chunking the bot still keeps beside botcore's own.

As the parts take the bot's helpers, a bound name becomes an import from
the part that defines it; `BOUND` lists shrink to the objects the bot makes
at start.
