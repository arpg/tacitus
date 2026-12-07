# Taking ea-chat-bot.py apart

`ea-chat-bot.py` was one file of 20,171 lines: 596 top-level functions, two
classes, and `handle_message_async` alone 1,475 lines. It held prompt
assembly for four lanes, the tools text, the card builders and their
handlers, the staged-action claim protocol, send execution, the reply check,
sessions and queues, and seven background loops. The code audit
(work package 11) asks for it to come apart one area at a time, by moves
that change no behavior, each deployed alone.

This note is the plan and the record. Part 1 is done; parts 2 and after
are listed at the end.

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
  at start, values read from the profile at start, and functions still in
  the bot. A part lists them in `BOUND`, holds `None` for each, and the bot
  binds them (`chatbot.bind`) right after it imports the part, at the place
  the part's code used to start. `bind` takes exactly the names in `BOUND`,
  so a missing or extra name stops the bot at start. `bot_split.py apply`
  refuses a bound name that the bot makes after that place or sets again
  later (a `global` statement included), and a part whose import-time code
  (a decorator, a default argument, a module-level statement) reads a bound
  name. So from the binding on, the part and the bot hold the same object
  for the whole run.
- **Patched names.** One test imports the whole bot
  (`tests/test_post_draft_hook.py`) and patches `_private_tmp`,
  `_remote_text` and `_replace_dashes` on it before it calls the dash
  rewrite. None of those moved and no moved function reads them, so each
  patch reaches the same code as before. No test patches a bound name.
  Every other test reads the bot's source and runs slices of it with its
  own names, which a move does not touch.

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

## Rerunning a part after a merge

A part is done when the bot no longer defines its first name. After a
merge that touches the bot, take the other side's `ea-chat-bot.py`, run
`python3 scripts/dev/bot_split.py apply`, and every part is made again from
it; `check` then proves the result.

## Parts 2 and after

Each part is one pull request, deployed alone, between feature work: it
conflicts with any open pull request on the bot.

1. **Part 2: the Replies card and Home's cards** (the reply queue card,
   its taps and turns, Home notes, about 3,000 lines). Its handlers carry
   `@app.action` decorators, which run when the part is imported, so the
   part needs `app` before its import: the bot sets the registry on the
   package (`chatbot.app`) when it makes it, and a handler part imports it
   from there. `tests/test_post_draft_hook.py` then counts the handlers in
   `bot_source.text()`.
2. **Part 3: the staged posting and send execution**: the rest of the
   claim section, the draft-confirmation registry, deferred sends, the
   passkey for a send and `_execute_send`. The audit's third item.
3. **Part 4: the loops**: the proactive scheduling dialogue, offer holds,
   invite offers, the doc-review watcher, the watchdog, the catch-up, the
   resident router and the pollers. The audit's fourth item.
4. **Part 5: the rest of the handlers**: App Home, project rooms, publish
   and plugin cards, close proposals, work cases, usage tips, quick
   answers and the bot's own commands.
5. **Part 6 and after: `handle_message_async`.** Not a move: it is one
   function, so cutting it changes bodies. It comes apart along its
   phases, one pull request each: the gate (draining, withdrawn messages,
   quick answers), the session and lane choice, the prompt, the run with
   its retries and fallbacks, and what follows the run (claims, cards,
   footers). Each phase becomes a function with explicit inputs. The four
   prompt templates become builders in `turn_prompt.py` that take the
   turn's values; their proof is byte-identical prompts on the evals and
   `tests/test_prompt_size.py`.
6. **Into botcore**, once front-end-neutral and free of EA state: the
   in-flight keys and session locks, the watchdog of a dead connection and
   the text chunking the bot still keeps beside botcore's own.

As the parts take the bot's helpers, a bound name becomes an import from
the part that defines it; `BOUND` lists shrink to the objects the bot makes
at start.
