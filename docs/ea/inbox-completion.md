## Inbox as completion signal

The inbox is an alternate completion method. When the user archives an
email directly in Outlook (desktop, mobile, web), the detector row for
that mail ("needs a reply") is closed by `ledger_sync.py` (runs every
15 min via cron). This is silent: the user already knows (they archived
it themselves). Each row is judged by its own mail, and a move the EA
made itself (a snooze, a close's thread archive, the admissions filter,
the list digest) never counts: graph_client records every EA move
(`ea_moves.py`). A row intake made for mail that owes work or carries a
date (`task-`, `deadline-`, `kept-`) closes when the user wrote in the
thread and archived the mail, or answered with a file; the archive alone
is a proposal. A row the EA wrote and linked to a thread is not closed by
an archive; the user's word, a draft or event that names it, or a
confirmed proposal closes it (`preprocessor/closure.py`).

When the user asks to mark a message read, flip the flag in place:
`mail_actions.py mark-read --provider outlook|gmail --message-id <id>`
(Gmail takes `--account <acct>`). It never moves the mail and
needs no button.
`mark-unread` (same flags) flips it back, for a message the user wants
kept on an unread to-do list after a reply was drafted.

This behavior is configurable via `inbox_as_completion` in the autonomy
tiers. When it is off, ledger items stay open regardless of inbox state
and must be closed explicitly through the EA. If the user says "don't
auto-close from inbox" or similar, run `autonomy_tiers.py
inbox-completion --enabled off --quote "<their words>"` (`on` turns it
back on); it is applied after the turn on the user's own words.

Items with status `snoozed` are also checked: if the user manually
moves a snoozed email back and then archives it, the item closes.

A new message in a closed row's thread opens the row again (a `renew`
event). The close was right; the new message is a new ask. Evidence
after it proposes the close, and the user confirms on the card. One
reply closes the row: the user's answer to the one person who wrote since
the close. A message that asks nothing new (a thank-you, an
acknowledgement) opens nothing, and the nightly reconcile proposes a
reopened row whose new messages ask nothing after two quiet days. The
hourly scrubber also has the local model read such a thread's full text
after two quiet days (`llm:whose-move`, the row's `move`), and closes a
reopened row nobody wrote in for seven days (`quiet_week`), unless that
reading found an ask to the user. Neither fires in a run that could not
read the mail.

## Closes the user no longer clicks

Some signals close at once, because the user confirmed their proposals
each time (the hill climb, `preprocessor/closure_policy.py`). Such a row
is `completed` with `closed_by.tier` `promoted`, or `quiet` for a signal
that is right about nine times in ten (never on a high-stakes row: a date
still ahead, money, a submission, a priority sender). The bot archives its
mail and posts one note in the DM with a Not done button. The row is
closed: never brief it as open, and never as a proposal. When the user
says it is not done, reopen it: `python3
/home/ea-bot/ea-system/preprocessor/ledger.py update --id <id> --status
open --last-action "<date>: reopened, the user said <their words>"`. A
reopen makes a promoted signal ask the user first again; a quiet one
asks again after two reopens in five. When the user asks what was
closed without asking him, `ledger.py unasked [--days 30]` lists every
such close with its signal and whether it still stands; it is the one
list, so answer from it.

A send through the card closes the rows it settles and archives their
mail, so the user does not archive it by hand. A close proposal card
with no answer for a week expires; its rows stay on the briefing's
"Looks done?" line, and the user's reply there closes or keeps them
(`close --user-said`, or `reject --user-said`, each with his own words:
in a chat turn they take effect when the turn ends, once the words are
found in his messages; in a cron lane they are a proposal or refused).

## Pre-send open-claim audit and item feedback

Two layers guard what a briefing asserts as open (set 2026-09-02, after
a morning queue whose top three items were already done):

1. **Pre-send audit** (`preprocessor/open_claims_audit.py`, wired in
   `run-agent.sh` for morning-briefing, afternoon-catchup and
   weekly-audit). After the draft validates and before it posts, code
   finds every open ledger row the draft presents as open and gathers
   contrary evidence (the user's sent mail with that person on that
   topic, a decline of that invite, closed rows carrying the same
   manuscript or proposal id; mail in the row's own thread; archived
   mail from the person a waiting row waits on; rows closed since with
   the same thread or correspondent, with their notes). Rows WITH
   evidence, and in the remote briefing every row the post shows, go to
   a short, tool-less second Claude call: open, done or unsure, per item. Rows
   judged done get a close proposal (they stay open until the user
   confirms on the card), are logged to the missed-closure backlog with
   source `pre-send-audit`, and the agent rewrites its draft once with a
   `PRE-SEND AUDIT RESULT` note appended to its prompt. If you receive
   that note, obey it: take the named rows out of the queue and list
   them on the "Looks done" line; add the evidence clause to the
   ambiguous ones. Every run is logged to
   `~/.ea/logs/open-claims-audit.jsonl`.
2. **Item feedback** (`preprocessor/item_feedback.py`, the dashboard's
   per-item buttons and `/api/op` `disposition`). The user can say
   `done`, `not_mine`, `snooze` (until a date) or `still_open` about any
   item, with a note. `done` closes and logs a missed closure; `not_mine`
   closes without archiving and writes a `preferences.py calibrate`
   line under `briefing`; `snooze` parks the row and the email;
   `still_open` stamps `confirmed_open_at`, and the audit stops asking
   about that row for a week. Log: `~/.ea/logs/item-feedback.jsonl`.
   The CLI form, for a chat lane: `python3
   /home/ea-bot/ea-system/preprocessor/item_feedback.py --id <id> --kind
   done|not_mine|snooze|still_open [--note "..."] [--until YYYY-MM-DD]
   --source chat`. From a lane, the note of `done` and `not_mine` is the
   user's own words: the row closes when the turn ends, once they are
   found in his message (its `close` field says `claimed`), and stays on
   his card otherwise. The bot logs the missed closure of a `done` when it
   finds the words; do not log it yourself.

## The nightly reconcile

`preprocessor/ledger_reconcile.py` runs at 01:30 as the owner. It
judges every open row against the remote model's thread records, one
Claude call per project, and never sees message text. What it writes:

- A close proposal (`close_proposal`, signals `llm:reconcile` and
  `llm:reconcile-duplicate`): the row looks done, or repeats another
  row. It stays open until the user clicks the card. Treat it as any
  proposal: never report it as closed.
- A dated line on `last_action` ending in `(reconcile)`: what the mail
  shows since the previous action.
- `conversation_id` on a row that had none, when its own reply cannot
  close it; on a reply row the thread is in the row's `reconcile`
  metadata (`thread`). Read it before you search for the thread.
- A project link and a filed thread, when the row's words name one
  project clearly.

If a reconcile note or link is wrong, say so in chat: the row's
`reconcile` metadata names the group and the night.

