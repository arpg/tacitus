# Taking ea-chat-bot.py apart

`ea-chat-bot.py` was one file of 20,171 lines: 596 top-level functions, two
classes, and `handle_message_async` alone 1,475 lines. It held prompt
assembly for four lanes, the tools text, the card builders and their
handlers, the staged-action claim protocol, send execution, the reply check,
sessions and queues, and seven background loops. The code audit
(work package 11) asks for it to come apart one area at a time, by moves
that change no behavior, each deployed alone.

This note is the plan and the record. Parts 1 to 5 are done; what is left
is listed at the end.

## The rule: a move changes no code

- A function or class moves with its decorators, signature and body
  unchanged. A constant moves with its expression unchanged.
- `scripts/dev/bot_split.py` makes every move from a spec (`PARTS`), so a
  move is a rerun, not an edit, and proves it: `check` compares the bot
  and its parts before the move with after, node for node.
- The bot imports every name a part defines back into its own namespace.
  `bot.<name>`, the calls inside the bot and every test that reads the
  bot's source find each name as before.
- A part never imports `ea-chat-bot.py`. A part imports only from a part
  the bot imports before it, so parts import each other in one direction
  only.

## What `check` proves

The code goes on changing after a part moves: a fix edits a function in
a part, a feature adds one. Compared with the bot before the split, every
such edit is a difference, so from part 4 on `check` proves the two
things that stay true, and keeps the byte-for-byte proof for the commits
that move code.

- **The structure, in every commit.** Every top-level definition of the
  bot and its parts is in one file. The bot imports back exactly the names
  each part defines and binds none of them again. Every name each file
  reads resolves in that file. Each part's `BOUND` names are bound by one
  bind call, each to the bot's object of that name, after the bot makes
  it, and a part with no `BOUND` has no bind call. No part imports the
  bot, and none loads a part with handlers before the bot imports it (a
  part with no handlers may load early: nothing it registers moves). A
  part with handlers takes `app` from the package after the bot puts its
  registry there.
- **Each change since `origin/main`, on its own.** `check` takes each
  commit since the merge base with `origin/main`, then the work tree,
  against the state before it. A change that moves code (a function or
  class changes file, or a part is new) gets the move proof: every
  function and class the same AST, every other statement where it was,
  what the move adds listed by kind, the handlers in the order before. A
  change that edits code in place is listed as an edit, which the move
  proof does not judge: it is reviewed as code. A change that does both
  fails: a move is a commit of its own. A merge commit is named, and a
  move it brings onto a new main is proved with `--base`.
- **`check --base <rev>`** runs the move proof from `<rev>` to the work
  tree in one step, as when every part is made again on a new main
  (Rerunning a part after a merge, below).

On `main`, with no change of its own, `check` proves the structure alone,
and passes. `tests/test_bot_parts.py` pins the structure in the wall, in a
tree with no git; the move proof needs git and the commit before.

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
  run. The spec of a part from part 3 on names no bound names: `apply`
  binds each name the part reads that the bot keeps, or that a part the
  bot imports after it defines, and imports every other; the part's
  `BOUND` is the record.
- **A bound name becomes an import.** A name that a part the bot imports
  before this one defines is imported from that part, never bound. When a
  move puts such a name in a part, `apply` rewrites every part already
  there that was bound it: the name leaves its `BOUND` and placeholders,
  it gains the import, and the bot's bind call of it loses the name;
  nothing else in the part changes. The import is the same object the bind
  gave, made earlier.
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
  dispatches. This is the one pattern. `file_drop.py` and `transcripts.py`,
  new code written before the registry was on the package, kept thin
  `@app.action` wrappers in the bot until part 3 moved them into their
  parts.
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
  (`file_drop.py`, `transcripts.py`) set the names those parts read on the
  part itself (`monkeypatch.setattr(fd, "_replace_buttons_with_status",
  ...)`), which reaches the part's code whether the name is bound there or
  imported. No module looks a moved name up on the bot at run time
  (`transcript_offer` loads the file-drop part by its module name). Every
  other test reads the bot's source and runs slices of it with its own
  names, which a move does not touch.
- **A part imported alone.** A part that keeps a store makes the store's
  path as it is imported, with `private_state._private_state`, which the
  bot binds its EA tree before it imports any other part. A test that
  imports a part alone, or a part that imports such a part, calls
  `bot_source.bind_private_state()` first.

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

The isolation check (Layer 1, docs/security-model.md) stays in the bot with its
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
parts; two allowlists name the parts (`tests/tripwire_writers.py`)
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
- `tests/tripwire_writers.py` lists the three parts with an owner
  write, each in the owner-private directory.
- `tests/test_bot_parts.py` binds `private_state.py` a scratch EA tree when
  it imports a part alone, as the bot binds its own first.
- `scripts/llm_lane_examples.py` reads the untrusted-field fence from
  `sched_dialogue.py`.

## Part 3

Seven parts, and the handlers of the two parts written as new code: 4,211
lines and 151 functions and classes, 22 of them handlers (23
registrations: the old Send-all card's handler has two). Send execution
(the plan's part 3), and two areas of the plan's part 4: close proposals
and the event approvals. `ea-chat-bot.py` goes from 12,563 lines to 8,460
(the imports back and the binds stay in it).

| Part | What it holds | Lines moved | Defs | Handlers | Bound |
|---|---|---|---|---|---|
| `send_cards.py` | The Send and Schedule cards: built, posted where they go, drawn again after a rewrite; an error in plain words; what a turn posted | 553 | 24 | 0 | 8 |
| `event_cards.py` | The Create, Reschedule and Delete cards, the button payloads, guestless events, the Google calendar a staged event names | 620 | 28 | 0 | 12 |
| `send.py` | Send execution: `_execute_send`, deferred sends, the create-event pipeline, who may press a button, the passkey for a send, the stale-card guard, the Send and Schedule handlers | 980 | 19 | 6 | 20 |
| `close_cards.py` | Close proposals and their notes, with Home's one list and its push | 586 | 32 | 5 | 7 |
| `drafts.py` | The draft-confirmation registry, the rows a send settles, the check of a turn's closes | 931 | 32 | 0 | 15 |
| `staged_posting.py` | Posting what a turn staged: the rest of the claim section | 141 | 3 | 0 | 7 |
| `event_presses.py` | The Create, Reschedule and Delete presses | 354 | 8 | 6 | 9 |
| `file_drop.py`, `transcripts.py` | Their buttons' handlers, from the bot | 46 | 5 | 5 | 1 more |

Nothing of send execution changed but its place: the confirmation tokens,
the fingerprint checks, the Graph gate's proof (`_gate_proof`, the passkey
hook the web chat calls) and the claim of a press are the same nodes, now
in `send.py` and `drafts.py`. The web chat's passkey hook calls
`_gate_proof` by its name in the bot, which imports it back.

### The registry and the Replies part

The draft-confirmation registry and the Replies part call each other: a
Send card's registry row tells the Replies rows of its draft that the card
is up (`_reply_draft_carded`), and the Replies part reads the registry (a
draft's state, its row, a mark). The registry stays where it stood in the
bot, above the Replies section, so the bot imports `drafts.py` first:

- the Replies part imports the five registry names it reads
  (`_load_draft_confirms`, `_draft_confirmation_state`,
  `_mark_draft_confirmation`, `_replace_buttons_with_status`,
  `_LEDGER_OPEN_STATUSES`), and six more from `send.py` and
  `close_cards.py`; it was bound all eleven;
- the registry is bound the two Replies names it reads
  (`_reply_draft_carded`, `_replaced_card_line`) with a late bind, right
  after the bot imports the Send card part, the last part whose names it
  is bound. Between its import and that bind nothing runs its code while
  the bot is imported, which `apply` checks.

The import graph keeps one direction, and the cycle costs one late bind;
no shared part is needed. The Replies part is still bound the three
Send-card names it reads (`_build_send_confirmation`,
`_post_send_confirmation`, `_resolve_dm_channel`): the bot imports
`send_cards.py` after it.

### What `apply` and `check` do now

- **Bound names rewritten as imports.** Nine parts already there lose
  bound names to imports from the new parts (A bound name becomes an
  import, above): `replies.py` from 27 bound names to 16, `cases.py` 12 to
  8, `sched_dialogue.py` 16 to 9, `arms.py` 11 to 7, `router.py` 19 to 15,
  `handoffs.py` 9 to 6, `event_reads.py` 3 to 1, `file_drop.py` and
  `transcripts.py` one each. `handoffs.py` was already bound two names of
  parts the bot imports before it (`_note_turn_items`, `_untrusted_field`).
- **Into a part there already.** A spec with `into` adds its spans to a
  part that is there (`file_drop.py`, `transcripts.py`): after its code,
  with `app` and what the code reads imported, the names it must be bound
  added to its `BOUND`, the bot's import of its names and its bind call
  written anew; `doc_edits` and `bot_edits` change the sentences that said
  where the handlers were.
- **The order of `PARTS`.** A part comes after the parts that take code it
  is bound, so its late bind goes after their import, where a rerun one
  part at a time puts it too: `send_cards`, `event_cards`, `send`,
  `close_cards`, `drafts`, `staged_posting`, `event_presses`. Which part
  imports which follows the bot's order of imports, not this list.
- **`check`** accepts a statement an earlier move added and this move
  writes anew (an import, a docstring, `BOUND` and its placeholders, a bind
  call), and proves what such a rewrite could break: every name each file
  of the bot reads resolves in that file, each `BOUND` name is bound by
  the bot, and the handlers register in the base's order (read from the
  bot and its imports: a part's handlers where the bot first imports it).

### Stayed in the bot

`_one_list` and `_home_push` went with close proposals, where they stood.
Not moved: the draft edit and quoted-thread handlers (clean, part 4's
first item), the post-draft hook and the dash rewrite (a test patches
`_private_tmp`, `_remote_text` and `_replace_dashes` on the bot and runs
them), and the rest of part 4.

### The proof

- `python3 scripts/dev/bot_split.py check --base <the revision before>`:
  every function and class unchanged; the statements the move adds are 9
  docstrings, 107 imports, 7 loggers, 16 `BOUND` lists, 74 placeholders and
  16 bind calls; it writes anew 9 `BOUND` lists, 9 bind calls, 2
  docstrings, 2 imports and 32 placeholders; every name resolves; the 62
  handlers register in the base's order, 33 of them now from parts. A
  rerun of `apply` from the base, all at once or one part at a time (as
  the commits are), makes the same files.
- The registry at run time: the bot imported as
  `tests/test_post_draft_hook.py` imports it holds, on the base and after,
  the same 62 handlers in the same order (51 actions by name, 4 by
  pattern, 3 views, 3 events, the message handler). After that import
  every global a part's code reads is the very object the bot holds under
  that name (1,059 names).
- `scripts/boundary_lint.py --all`: the same hits before and after.
- The prompt evals: 20/20, every assembled prompt byte-identical;
  `tests/test_packs.py` passes unchanged.
- The wall after each part's commit, `tests/webui_stress.py`, and the
  diagnostic run that fails a slice of the bot's source crossing a file's
  end.
- `tests/test_bot_parts.py` (also in a copy of the tree with no `.github`
  and no git) now also pins that every name a part reads is defined,
  imported or bound in the part.

### What the tests needed

- `tests/bot_source.py` has `bind_private_state()` (A part imported alone,
  above): `test_file_drop.py`, `test_transcript_wiring.py`,
  `test_owner_routing.py`, `test_web_rooms.py`, `test_web_sched.py`,
  `test_bot_wiring.py`, `test_plain_failures.py` and
  `test_antigravity_turn.py` call it before they import a part.
- `tests/test_post_draft_hook.py` imports every part afresh before it
  imports the bot: a part an earlier file imported alone in the same
  process holds the package's own registry, which the bot's bind refuses.
- `test_post_send_closure.py`, `test_ledger_policy_checks.py` and
  `test_item_draft_binding.py` take the ledger helpers a send runs by the
  names they define (`bot_source.defs()`, the same block in the bot or in
  a part, so in every commit of a move); `test_button_flow.py`,
  `test_closure_policy.py` and the eval judge (`tests/evals/judge.py`)
  read their blocks with `bot_source.block()`, which now also stops a
  block whose end marker went to another part; `test_brand_surfaces.py`
  and `test_today_notices.py` read the bot's text from its parts too.
- `tests/tripwire_writers.py` lists the three new parts with an owner
  write (`drafts.py`, `event_cards.py`, `close_cards.py`), each in the
  owner-private directory.

## Part 4

Twelve parts: 4,082 lines and 126 functions and classes, 26 of them
handlers. The rest of the handlers and their pollers (the plan's part 4).
`ea-chat-bot.py` goes from 8,478 lines to 4,584; of the bot's 62 handler
registrations, 59 are now in parts, and the bot keeps the message, the
deleted message and the catch-all events.

| Part | What it holds | Lines moved | Defs | Handlers | Bound |
|---|---|---|---|---|---|
| `draft_edit.py` | The draft edit and quoted-thread handlers: the quoted thread shown and hidden, the edit in the card and its modal, Handled | 358 | 9 | 5 | 12 |
| `home_desk.py` | App Home: its publisher and loop, its asks, files, card menu and journal; the room hygiene loop | 423 | 20 | 11 | 7 |
| `draft_reads.py` | The owner-side read of a draft, and whether it is still unsent | 160 | 2 | 0 | 1 |
| `sched_preflight.py` | The scheduling check on a draft's proposed times and invitees | 137 | 4 | 0 | 2 |
| `plugin_cards.py` | Plugin, publish and browser cards with their handlers, and the pending-events poller | 453 | 20 | 6 | 17 |
| `context_export.py` | Context exports | 245 | 2 | 0 | 8 |
| `resident_dispatch.py` | The resident's dispatch and the files a reply names | 406 | 5 | 0 | 9 |
| `draft_sweeps.py` | The late and vanished draft sweeps, with the owner-side reads of drafts and sent mail | 371 | 11 | 0 | 8 |
| `bot_commands.py` | The words of the bot's own commands and the colleague commands | 204 | 4 | 0 | 12 |
| `rooms.py` | Project rooms: opening, the picker and its buttons, Google sign-in links, renames, rooms for new projects | 786 | 30 | 3 | 12 |
| `room_sessions.py` | Usage tips, the bot's own commands and a room's session | 303 | 7 | 0 | 9 |
| `quick.py` | Quick answers and Try again | 236 | 12 | 1 | 6 |

### How it was made

- **The order of `PARTS`.** A part is bound only names of parts the bot
  imports after it, so the parts are made in the reverse of the bot's
  order (`quick` first, `draft_edit` last): each late bind then goes after
  the import of the part that holds the name, where a rerun of all the
  parts puts it too.
- **A late bind stops at a new import block.** When a late bind looks for
  the binds standing after its place, it passes over code that moves in
  the same run, and before part 4 it also passed the bind standing beyond
  that code. One part at a time, that code is already an import block,
  which stops it. `apply` now stops where a part made in the same run puts
  its import block, so both reruns place the bind the same way.
- **`quick.py` has two spans.** The close-proposal part's late bind stands
  between `_quick_corrected` and `_quick_failed` in the bot; the two spans
  leave it there.
- **Bound names rewritten as imports.** Eight parts already there read
  names from the new parts instead of a bind: `router.py` from 15 bound
  names to 8, `staged_posting.py` 7 to 4, `send_cards.py` 8 to 6, and
  `arms.py`, `event_cards.py`, `file_drop.py`, `sched_dialogue.py` and
  `transcripts.py` one each.

### Stayed in the bot

- Nothing of the room scope, the catch-up, the post-draft hook or the
  dash rewrite: they moved to `room_scope.py`, `catchup.py` and
  `dash_rewrite.py`. The bot's own user id is now `BOT_USER_ID_CELL`, a
  one-item list the bot never replaces (#722), and the dash rewrite's test
  patches the names in the module that holds the rewrite (#723).
- `handle_message_async` (part 5, #721), the message and catch-all event
  handlers, and the isolation check, the logging, the values read at start
  and `main`.

### The proof

- `python3 scripts/dev/bot_split.py check` on the branch: the structure
  holds (each definition in one file, every name resolved, every part
  bound after what it gets, 62 handlers on the bot's registry), and each
  of the twelve move commits gets the move proof against the commit before
  it: every function and class unchanged, every other statement where it
  was, the handlers in the order before. The first commit changes the tool
  and the tests and moves nothing. `check` passes on `main` before it.
- A rerun of `apply` from `main`, all at once or one part at a time (as
  the commits are), makes the same files.
- The registry at run time: the bot imported as
  `tests/test_post_draft_hook.py` imports it holds, on `main` and after,
  the same 62 handlers in the same order. After that import every global a
  part's code reads is the very object the bot holds under that name.
- `scripts/boundary_lint.py --all`: the same hits before and after.
- The prompt evals: 20/20, every assembled prompt byte-identical;
  `tests/test_packs.py` passes unchanged.
- The wall after each commit, `tests/webui_stress.py`, and the diagnostic
  run that fails a slice of the bot's source crossing a file's end (its one
  hit is a prefix of the whole text that `tests/test_draft_owner_edits.py`
  takes to count lines, which still holds).

### What the tests needed

- `tests/bot_source.py`: in the text tests read, each part's import block
  and each late bind in the bot stands as `def _part_block():`, so a slice
  of the bot's own code from one def to the next stops where a part's code
  began and never takes the bot's wiring; `block()` ends a block whose end
  marker went to a part at the first such marker; `defs()` passes over a
  part's placeholders.
- Slices whose start moved read through `bot_source.block()`:
  `test_bot_wiring.py`, `test_release_review_fixes.py`,
  `test_google_signin.py`, `test_room_rotation.py`, `test_style_guard.py`.
- `test_bot_wiring.py` asserts the order it means, inside
  `handle_message_async`: the bot's own commands (adopt, rooms) are
  answered before the EA switch and the session lookup; it had used the
  order of the text, which no longer says it across files.
- `test_web_rooms.py` reads a value past a part's placeholder;
  `test_update.py` reads the version command's pattern from the bot and
  its parts; `test_lane_modes.py` scans the parts too and takes the bot
  and its parts as one program for the sudo-builder rule.
- `tests/tripwire_writers.py` lists `context_export.py`, whose
  workspace is in the owner-private directory and whose manifest and
  briefing go through `resident_io`.
- `tests/test_bot_parts.py` pins that each top-level name is defined in
  one file.

## Part 5

`handle_message_async`, 1,596 lines and the bot's one long function, is
cut into its five phases and the state they share, and each moves to a
part of its own (#721). A cut is not a move: one function becomes five,
so each phase's body changes its indent and gains a first and a last
line. The proof is of behaviour, and it was built before the cut.
`ea-chat-bot.py` goes from 3,825 lines to 2,510; `handle_message_async`
is 193 lines: the five calls, the three exception handlers and the
`finally`, which stay in the bot.

### The recordings, made first

`tests/turn_harness.py` drives the real `handle_message_async` with a
fake at every name the turn reads from outside its body: the front end
(posts, edits, reactions, the stop button), the model arms and harnesses
(the Claude run, Codex, Antigravity, the on-prem agent, the pipeline),
the mediator-side helpers (drafts, staged cards, the claims), the session
registry, the config, the clocks and the heartbeat's thread. Each fake
writes down its call with its arguments, in order, with every log line
and whatever escapes the turn; a case scripts what the fakes return. The
constants the turn reads are made-up markers, so a recording changes only
when the turn's own code changes, never with a guide, a prompt file or a
helper's body. A fake replaces a name in the bot and in every part that
holds the same object, so the same recordings hold the code wherever it
lives: one function in the bot, five in the bot, five in parts.

- 166 cases (`tests/turn_cases.py`): the main channel, a thread, a project
  room, a session room, the DM, the scheduling channel, an upload, a stop
  before, during and after the run, a draft and an event staged, each arm
  and harness (Claude, Codex, the Antigravity fallback, the on-prem arm
  with its redo and backstop, the pipeline, the live scheduling agent), a
  queued second message under the hourglass, an error in the arm, the
  reply check sending a reply back once, `usage` and a plan's limit, a
  restart that cuts a run short, and a failure at each best-effort step.
- The recordings (`tests/turn_goldens/`, each long text once in
  `texts.txt` under the hash of its bytes) are the same on Python 3.10,
  3.12 and 3.14 and under any hash seed; `tests/test_turn_record.py` holds
  the turn to them byte for byte. A change that means to change what the
  turn does writes them again (`python3 tests/turn_harness.py --update`),
  and the diff is reviewed with it.
- `python3 tests/turn_harness.py --coverage` counts every `if` and loop
  both ways and every handler of the turn: 300 of 300 taken. With
  `--expressions` (Python 3.14) it counts every branch side the compiler
  makes, conditional expressions and each operand of `and` and `or`
  included, once per place in the source: 645 of 646. The one left cannot
  be reached: inside `if live_cr is None or pipeline_turn is not None`, the
  test `live_cr is not None and pipeline_turn is not None` meets a turn
  with `live_cr` only when it has a `pipeline_turn`.

### The cut

- **The state** (`TurnState`). What the handlers and the `finally` read,
  checked against the code: `run_id`, the stop button's state with
  `set_turn_control` as a method, `heartbeat_stop`, `stage_tok`,
  `keep_inflight`, `run_started`, `run_timeout`, `journal_offset`,
  `turn_end`, `run_drafts`, `check_held`, `hosted_notice` (the plan's
  `codex_notice`) and `held_session_lock`; and `failed_ref`, which the run
  sets and the last phase reads. The turn sets each on the state where it
  set the local, so a handler reads what the turn had reached when it
  stopped. `user_msg` and `turn_msg`, in the plan's list, stay locals of
  the handler: the gate fixes them and nothing after it changes them.
- **The phases.** Each takes the values it reads as keyword arguments
  and returns the ones a later phase reads; a phase that can end the turn
  returns None there.

  | Phase | Function | From the turn | Takes | Gives | Ends the turn |
  |---|---|---|---|---|---|
  | 1 | `_turn_gate` | a pasted pairing link, the hand-off's side session, the parked message, the ack, `stop`, `usage`, the bot's commands, the tier tag, the EA switch, the quick answers | 8 | 8 | when one of them answered |
  | 2 | `_turn_session` | the correction record, the thread's context, the skills, the context export, the resident pane, the session lookup and lock, the notes, the token, the model and effort | 11 | 14 | a context export, the resident took it, the session stayed busy, the message was deleted |
  | 3 | `_turn_prompt` | the modules, the lanes, the tools text, the scan, the A/B draw and the tier, the four templates, the indexes, the size record | 22 | 25 | never |
  | 4 | `_turn_run` | the journal offset, the run id, the live agent, the pipeline and hosted arms, the heartbeat, the Claude run with the backstop and redo, the session's bookkeeping, the empty reply | 34 | 20 | a restart cut the run short |
  | 5 | `_turn_after` | the reply check, the scan footer, the owner's staged changes, the style guard, the footer and records, the post, drafts and cards, rooms, files, the promise, the shadow runs | 40 | none | never |

- **The drain flag.** The gate takes `draining=_DRAINING` (the plan's
  first option). The run reads the flag a second time, as the model
  returns, minutes after the gate, which the plan did not list; the
  SIGTERM handler sets it while a run goes, so the run takes
  `draining=lambda: _DRAINING` and reads the bot's flag at that moment, as
  before.
- **What else changed in the bodies.** The run's closures (the heartbeat,
  Claude's command line, the redo on Claude) close over the run's own
  values as they did over the turn's; the command line builder goes on to
  the reply check in the last phase. A phase that reads a module an
  earlier phase imported in its body (the session registry, the draft
  journal) imports it again: a lookup of a loaded module.
- **One commit each**: the state, then the gate, what follows the run,
  the run, the prompt and the session, each with every recording byte for
  byte the same. `check` lists each as an edit.

### The moves

Six parts, made by `apply` one part per commit after the cut; every body
unchanged.

| Part | What it holds | Lines moved | Bound |
|---|---|---|---|
| `turn_state.py` | `TurnState` | 39 | 1 |
| `turn_gate.py` | `_turn_gate` | 130 | 4 |
| `turn_session.py` | `_turn_session` | 205 | 6 |
| `turn_compose.py` | `_turn_prompt` (what a prompt is made of, and its four templates, stay in `turn_prompt.py`) | 466 | 10 |
| `turn_run.py` | `_turn_run` | 344 | 11 |
| `turn_after.py` | `_turn_after` | 363 | 8 |

### The proof

- `python3 scripts/dev/bot_split.py check` on the branch: the six cut
  commits listed as edits; each move commit with the move proof (every
  function and class unchanged, every other statement where it was, what
  the move adds listed by kind) and the 62 handlers in the order before,
  59 of them in parts. A rerun of `apply` all at once makes the same files
  as one part at a time.
- The recordings: byte for byte the same after every commit of the cut
  and of the moves.
- The prompt evals: 20/20 on `main` and here, every `output_full`
  byte-identical; `tests/test_packs.py` and `tests/test_prompt_size.py`
  pass.
- `scripts/boundary_lint.py --all`: the same 13 hits before and after.
- The wall and the stress run in CI.

### What the tests needed

- `tests/bot_source.py` gains `turn()`: the five phases in the order they
  run, then `TurnState` and `handle_message_async`, each found by name in
  the bot or a part. The tests that read the turn's text read it there;
  their needles follow the cut (the state's values such as `st.run_id`, a
  phase's code four columns less deep, `draining` and `draining()`, the
  templates in `_turn_prompt`), and two tests that read an order across
  the turn read it from `turn()`, since the bot's text lists the parts by
  file name.

### Found by the recordings

- A stalled turn whose draft detection or staged-card claim raises posts
  no stall line: the timeout handler's inner `except Exception as e`
  unbinds its `e`, and the line reads `e.timeout` (case `stall_resumed`
  records the `UnboundLocalError`). Recorded as it is; #823.

## Parts written as parts

`model_signin.py` (the AI sign-in card) was never in `ea-chat-bot.py`. It
follows the same rules: the bot imports every name it defines back and
binds `FRONTEND`, `_CARDS` and `_swap_reaction`.

## Rerunning a part after a merge

A part is done when the bot no longer defines its first name. After a
merge that touches the bot, take the other side's `ea-chat-bot.py` and
`preprocessor/chatbot/` (`apply` edits parts that are there: it moves code
into one, and rewrites bound names as imports), run
`python3 scripts/dev/bot_split.py apply`, and every part is made again from
them; `check` then proves the result.

## After part 5

Each part is one pull request, deployed alone, between feature work: it
conflicts with any open pull request on the bot.

1. **Done: the templates as builders** (#824). The prompt phase moved
   unchanged, with its scheduling, slim reply, main and continuation
   templates as f-strings inside `_turn_prompt`. Each is now a builder in
   `turn_prompt.py` (`scheduling_prompt`, `reply_prompt`, `main_prompt`,
   `continuation_prompt`): it takes the values its text reads, under the
   names the text reads them by, and returns the prompt with its named
   parts. `_turn_prompt` calls them and adds the indexes, the notes and
   the size record. The turn's recordings (every prompt is held there by
   its bytes) did not change, and `tests/test_prompt_size.py` reads each
   template and its parts from the builders.
2. **Done: what read a name the bot sets again, and what a test patched
   on the bot.** The room scope and the catch-up moved after the user id
   became a cell (#722); the dash rewrite moved after its test patched the
   names where it looks them up (#723).
3. **Into botcore**, once front-end-neutral and free of EA state: the
   in-flight keys and session locks, the watchdog of a dead connection and
   the text chunking the bot still keeps beside botcore's own.

As the parts take the bot's helpers, a bound name becomes an import from
the part that defines it; `BOUND` lists shrink to the objects the bot makes
at start.
