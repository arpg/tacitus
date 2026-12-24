## Closure signals: the label store and its evaluation

Two detectors decide when work is closed. The web chat's conversation
states (`thread_state.py`: rules first, then the local model) put a
sticker on each conversation. The ledger closure pipeline
(`closure.py`, `closure_scrubber.py`, `ledger_sync.py`, the briefings'
sweeps, `ledger_reconcile.py`) closes or proposes to close ledger rows.
Each place where someone says what state the work is in is a labelled
example for both. `preprocessor/closure_labels.py` keeps those examples
in one store. `preprocessor/closure_eval.py` scores the detectors
against them.

### What is labelled

| source | where it comes from | label | gold? |
|---|---|---|---|
| `owner-tap` | the owner's "Done" or "Not done" in the web chat (`thread-state-labels.jsonl` beside the web store) | the state the owner set | yes |
| `card` | a card's status line in the web store: Sent, Created, Done, Cancelled, Sent from Outlook, Revised, Not done, a failure | `done` when settled, `open` when it failed | no (the bot records it) |
| `ledger` | rows that reached `completed`, with the provenance `closure_metrics.py` gives and the closing signal `closure.py` recorded; reopens, rejected and confirmed close proposals (`ledger_events`); `item_feedback.py` dispositions | `done`, `open` or `waiting` | the owner's reopens, rejections, confirmations, dispositions and own-word closes |
| `owner-said` | `missed-closures.log`: a closure the owner had to state, with the log's autopsy (the signals present, fired and not evaluated) | `done` | yes: the detector missed it |
| `model` | the thread-state model's answers: its state, confidence and which model answered (`model_via`: `local` or `hosted`) at the time (the engine's observer), or its state alone from the store's event log for the days before the observer ran | the model's state | no: scored against later gold |

### The record

One JSON line per event in `<private dir>/evals/closure-labels.jsonl`
(mode 0600, in a 0700 directory):

```
{"key", "at", "source", "kind", "label", "subject_type", "channel_kind",
 "origin", "thread_ref", "ledger_ref", "features": {...}}
```

- `key` is a stable hash of the event. A key is written once, so
  `collect` can run any number of times, and the live observer and
  `collect` write one record for one tap.
- `label` is one of `done`, `open`, `needs_you`, `waiting`, `working`
  or `none`. The eval reads `done` and `none` as closed.
- `thread_ref` and `ledger_ref` are short hashes of the thread and of
  the ledger id. A thread key can be a topic name, so it never goes in
  as it is. A card's record takes the `thread_ref` of the conversation
  that asked for it (its pointer, or the card's own thread).
- `features` are what a detector can read when it decides: the message
  counts; the hours since the last owner, bot and any message; the last
  author; whether the thread ends on a question; a live card, the newest
  card's kind and outcome; a pointer to a card in the DM and that card's
  outcome; a stuck turn; what the rules say and which rule says it
  (`rule_state`, `rule_id`); the state and `by` the tap replaced; the
  linked ledger row's type, status and days to its deadline; the
  interaction type (`owner_ask`, `scheduling`, `room`, `mail_card`,
  `automated`, `briefing_reply`, `bot_post`, `mail_item`). The full list
  is `FEATURE_KEYS`.

No text goes in: no mail, no message, no name, no subject.
`closure_labels.validate()` refuses a record with an unknown key and
any string that is not a short token (no space, at most 40 characters
of `[A-Za-z0-9_.:+=/-]`). The subject of an owner's ask is a class
word (`scheduling`, `drafting_email`, `drafting_doc`, `instruction`,
`lookup`, `chit_chat`, `other`), read in memory from the first owner
message by the closure analysis's patterns.

### Who writes it

- The bot, at once. `web_thread_state.observe` is the observer of the
  thread-state engine: each model answer and each owner tap becomes a
  record with the thread as the rules read it then.
- The nightly collect, as the owner (docs/SETUP.md, "Cron schedule"):

  ```
  python3 /opt/ea-system/preprocessor/closure_labels.py collect --report
  ```

  It reads every source read-only (the ledger and the web store through
  `ledger.guarded_connect`, the logs in `~/.ea` through `resident_io`)
  and appends what the store does not hold yet. A tap the observer did
  not see is rebuilt from the store as the thread stood at the tap
  (`reconstructed`); its linked rows are read as they are now.
  `--report` then writes the evaluation and appends its numbers as one
  JSON line to `<private dir>/evals/closure-eval-history.jsonl` (0600):
  the counts, the precision, recall and F1 of each detector and each
  model, and the two models' agreement; no refs and no text.
  `collect --days N` reads only the last N days; `stats` counts the
  store by source and label.

### A tap writes back to the ledger

A closure the owner has to state is a detector defect, so a tap closes
the loop where that is safe:

- **Done** on a live "This looks done" card's own thread: the
  card's Close. `ledger.py confirm` for each row its buttons name
  (`ledger_id`, `ledger_ids`) that still carries its proposal, then the
  card gives way to its status line. One tap settles the card, the rows
  and the thread; no missed closure is logged, since a signal fired.
- **Done** on any other conversation whose linked rows are open: a
  row that carries a close proposal is confirmed the same way; any other
  row closes with `ledger.py close --user-said "marked done in the web
  chat"`, which archives its mail as any close does, then
  `log_missed_closure.py` with the same words and source `web-chat`. The
  tap runs in the bot, an owner process, so it closes at once; the same
  words from a model lane would be a claim, checked when its turn ends,
  and the check's step logs the missed closure with source `chat`.
  The owner's typed "done" that the bot answers in code (quick answers,
  `preprocessor/quick_answers.py`) runs the same plan and write-back when
  the conversation has one open row and no waiting card, with his own
  words in place of that phrase in both records.
- **Not done** on a conversation whose row carries a close proposal:
  `ledger.py reject` (on a live card, its Not done, and the card gives
  way to its status line). On a row a signal closed in the last 7 days
  (not the owner's own word, and not a duplicate fold): `ledger.py update
  --status open`, which records the reopen and vetoes the signal. A row
  the web chat's own Done closed opens again the same way. Each then
  gets `item_feedback.py --kind still_open`.

Nothing is written back for an automated post or a reply in one (a
briefing names many rows), for more than 3 rows, or for several open
rows on different mail threads; a card names its own rows, so none of
those limits holds its Close. The record's `writeback` feature says what
the tap did (`confirm`, `close`, `reject`, `reopen`, `none`, `automated`,
`ambiguous`).

### The hill climb: signals move by the owner's record

`preprocessor/closure_policy.py` learns, per signal, from the owner's
own decisions in `ledger_events`: proposals confirmed (a card, a Mark
done, the owner's word while it stood) or kept open, and closes made at
once that stood two days or that the owner reopened. A new message that
reopens a closed row (`renew`) is a new ask, not a false close.

| move | when | what changes |
|---|---|---|
| promoted | 15 or more decisions on the rows where the signal proposes, precision 0.92 or more over the last 30, none kept open in the last 10 | its proposals close at once (tier `promoted`); the bot archives the mail and posts one note in the DM with a Not done button |
| demoted | a close made at once reopened in the last 5, or precision under 0.85 | a promoted signal proposes again; a decisive one proposes until its proposals earn it back by the promotion test |

A reopen of a close made at once moves its signal at once; the nightly
run keeps the numbers. Never in the loop: the owner's word or click, a
standing rule, a duplicate, a send that names the row, the Send button's
reply close, and a model lane the resident runs. A resident's request, a
row the owner kept open and a row that waits on someone else are never
promoted.

The nightly `collect --report` runs `closure_policy.update` after the
eval. It writes `~/.ea-private/closure-policy.json` (each signal's state,
the numbers behind it, the last changes), copies it to
`~/.ea/state/closure-policy.json` for the assistant and, in debug mode,
posts each change as one line to the health channel. The file steers
owner processes, so only they read and write the owner's file; a
resident process reads the copy, takes a demotion from it and never a
promotion. The first owner read with no owner's file adopts the copy
once, bounded to what the climb could have written from the owner's
record: a promotion stands only when the proposals known by its `since`
earn it, the adoption makes no new promotion and keeps any move the
record makes toward proposing, a time after now is now, and `frozen`
stands only with no signal promoted. `update`, `freeze`, `reset` and the
at-once demotion of a reopen run in an owner process only; a reopen from
a resident lane moves its signal at the next nightly run.
`ledger.py closure-report` shows each signal's `policy` (promoted,
demoted, base, or never). The switch is `closure.hill_climb` in
`ea-config.json` (on; false turns every move off; an owner process also
needs the owner's copy, `policy_switches.py`), and an install with no chat
buttons gets no promotion (no Not done button).

```
python3 /opt/ea-system/preprocessor/closure_policy.py show [--json]
python3 /opt/ea-system/preprocessor/closure_policy.py freeze [--off]
python3 /opt/ea-system/preprocessor/closure_policy.py reset
python3 /opt/ea-system/preprocessor/closure_policy.py backtest [--days 30] [--json]
```

`backtest` replays the recorded decisions with the loop on: per signal,
the clicks the owner would not have made, the closes he would have
reopened, the clicks a demotion adds and the wrong closes it holds back.
It also says what closing renewed rows at once would do; on that record
they stay proposals.

### Reading the evaluation

```
python3 /opt/ea-system/preprocessor/closure_eval.py report [--days 30 | --since 2026-10-15] [--md|--json] [--no-write]
python3 /opt/ea-system/preprocessor/closure_eval.py trend [--last 14] [--json]
```

The report goes to `<private dir>/evals/closure-eval-latest.md` and
`.json`. The window is the last 30 days; `--days N` sets another, `0`
takes all time, and `--since` starts it at an ISO date (UTC). The daily
health report (`mail_privacy.py report --post`) carries its one line:
labels in the window, gold labels, owner taps, the F1 of the rules, the
model and the ledger pipeline, then the F1 of each model and how often
the two agree:

```
Closure labels: 40 (last 30 days), 22 gold (19 owner taps). F1: rules 0.50 (n=19), model 0.62 (n=19), ledger 0.71 (n=9). Model local F1 0.40 (n=12), hosted F1 0.71 (n=7), agree 0.80 (n=5).
```

`unknown` joins the model part while answers recorded before the record
named the model still score a tap in the window. `trend` prints the last
N nightly runs from the history, one row each: F1 (n) of the rules, the
model, each model and the ledger, and the agreement (pairs).

- **Thread-state rules** against the owner's taps, by interaction type
  and by rule id. A tap the rules left to the model counts as "not
  closed"; `covered` says how many taps a rule settled.
- **Thread-state model** against the same taps: its latest judgment on
  the thread before the tap, else the state it had set. Calibration
  buckets the confidence of its answers (below 0.6 included) against
  how often they were right. The answer counts are those in the window.
- **By model**: the local and the hosted model apart, by the record's
  `model_via`; a record from before the field is `unknown`. Each model
  is scored on the taps it judged (its own latest judgment on the thread
  before the tap), so the two can judge different threads:

  | column | what it counts |
  |---|---|
  | taps judged | taps with a judgment of this model before them |
  | precision, recall, F1 | that judgment against the tap, positive class closed |
  | judgments, unsure, unparsed | this model's answers in the window, by kind |

  Then the calibration of each model, and the agreement: each local
  judgment paired with the nearest hosted judgment on the same thread at
  most a day apart, each answer in one pair at most; the share of pairs
  with the same state, and with the same closed or open.
  **Disagreements** lists the pairs whose states differ, newest first (20
  at most): the thread ref, the local state, the hosted state, and the
  gold (the first owner tap on the thread after both answers), refs and
  states only.
- **Ledger pipeline**: caught (a rule or model close, or a confirmed
  proposal), missed (the owner's word), wrong (a close the owner
  reopened, a proposal the owner rejected), by ledger type and by
  signal, with the close precision and the proposal precision of each
  signal. Plugin rows are left out. The share of stated closures where
  no signal fired is the scrubber's backlog in one number.
- **Top disagreements**: (who, interaction type, rule id, predicted,
  gold) and how often.
- **Candidate rules**: each backtested over the recorded features. It
  shows where the rule fires on every chat record, its precision and
  recall on the taps, and its agreement with the model. The rules are:
  a card's status line, a stuck turn, a pointer to a settled card, and
  a linked row completed. 48 hours of silence is the negative example:
  the closure analysis found it wrong for 38% of the threads that end
  on the bot's prose.

Limits: the taps are few until the web chat has been in use for some
weeks; a reconstructed tap reads its linked rows and a copied card's
text as they are now; a card's status time is the row's last change.

### The scorecard: recall and precision by week

`preprocessor/closure_scorecard.py` counts, in code with no model call,
how closing went each ISO week on the owner's clock. It reads the
ledger's history (`ledger_events`, core rows only) and the missed-closure
log, read-only.

- **Paths.** Each close is one of: `evidence` (decisive evidence: his
  archive or reply, a send he approved, a date that passed), `promoted`
  and `quiet` (closed at once by the hill climb), `rule` (a standing rule
  of his), `confirmed` (a "Looks done?" he answered yes), `owner` (his
  words, a Done or Handled tap, a decline, or any close the missed-closure
  log names within a day). Repeats and siblings are counted apart and left
  out of the numbers.
- **Recall**: of the items finished in the week (rows whose close stood,
  each counted once), the share closed without the owner having to say so
  (every path but `owner`). `alone` is the same share without `confirmed`.
- **Precision**: of the closes made at once and the proposals answered in
  the week, the share that stood. A reopen undoes a close; a renew (a new
  message) does not. "Still open" on a proposal counts against it; a
  proposal still waiting is left out.
- **Blind spots** (the module's docstring has them all): an item that is
  finished but never closed counts in no week; the latest weeks have had
  less time to be reopened; a renew that hid a wrong close and a proposal
  outrun by another close count as right.

```
python3 /opt/ea-system/preprocessor/closure_scorecard.py weeks [--weeks 6] [--json]
python3 /opt/ea-system/preprocessor/closure_scorecard.py line
```

Under the table, the open rows by how they close: the `closes_on` their
writer declared, else `closes_on_derived`, the word lodge gives a row
whose writer declared none (ledger.DERIVED_BY_TYPE: a detector row or a
reply type closes on a reply; everything else, a waiting row and a
plugin's row is `manual`). The derived word is the rule the policy applies
to that kind of row; no closing decision reads it. `ledger.py backfill`
prints the word for each open row written before lodge gave one, and
`--apply` writes it.

**The owner's weekly line.** On the web chat, the first visit of a week
to Home leads "Since you last checked in" with one sentence for the week
before: "Last week 31 of 40 finished items closed without you having to
tell Tacitus, 9 of them with a yes on a card, and 2 came back." ("came
back": closed by Tacitus itself, then opened again). Home builds it once
a week (`closure_scorecard.week_line`) and keeps it in its own store. A
second line follows when Tacitus made drafts nobody asked for that week:
"Last week Tacitus made 5 drafts you did not ask for. You sent 3 and
dropped 2." (`draft_outcomes.py`), the measure of draft_gate's rule 7.
