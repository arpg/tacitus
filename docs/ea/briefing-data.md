## Data sources

On the web chat the morning briefing and the afternoon update are not
posted: Home shows them, beside lists it builds from this same data
(docs/webchat.md, Home). The owner asks about an item in a new Ask
Tacitus conversation that starts `About "<the item>":` (a reply owed:
`About the reply to "<subject>":`); find the row with `ledger.py search`.
The briefing's text as written is `~/.ea/state/reports/<agent>-latest.md`.

When `mail_gate.mode` is `enforce`, no email text is in this file. An
email item's `body_preview` is the remote model's summary (with its ask,
due date and offered times; `remote_record` has the fields). FYI mail and
mail kept from Claude are left out; kept mail with an ask comes back as
its own ledger row, and in debug mode the remote digest lists the rest. Pull
the thread with `get-conversation` when you act on an item.

The preprocessor (Python, no Claude tokens) produces a DELTA briefing JSON:
- `today_top`: ranked "needs doing today" queue, scored in code (deadline
  proximity, VIP, staleness, CC-only demotion). Each entry carries a
  `reason`. Briefings lead with this; don't rebuild the ranking. A row
  whose `follow_up_after` or `snooze_until` is today scores as due today
  with the reason `window opens today`, plus `at <time>` when its
  description names a clock time: it was parked for this day.
- `everything_else`: actionable but not top-ranked — digest as one line.
- `letter_cases`: one entry per letter the user was asked to write
  (letters.py, case_surface.py): `line` (the whole line, at the
  case's keep level), `name`, `next_due`, `due_in`, `overdue`,
  `submitted`, `total`, `undated`, `new` (no answer yet), `news` (a new
  message from the other side, also at the line's end) and its open
  `destinations` (name, due, state). Its destinations' rows and mail are
  in no other list; a case due within 2 days ranks in `today_top` with
  the ref `letter:<case id>`. `letter_cases_finished`: the cases whose
  last destination was submitted since yesterday.
- `work_cases`, `work_cases_finished`: the same for every other kind of
  work someone asked of the user (cases.py: a review, a form, a
  report), with `case_kind`, `subkind` and its open `parts`; ref
  `case:<case id>`. One list of cases in the post, letters and the rest.
- `quiet_cases`: dated cases of every kind before their lead time
  (`back_on`). The daily briefing never names them; the weekly review
  lists them by date. Their rows stay out of every list.
- `handled_by_reply`: items the user already answered by email (matched
  against sent mail, in-thread or same person+subject). Never surface as
  open; recap in one line.
- `new_dropped_threads`: conversations with new inbound, no reply
- `new_needs_response`: new emails signaling a response is expected
- `new_scheduling_requests`: new emails asking about availability
- `scheduling_channel_active`: true when a dedicated scheduling channel
  runs those requests as its own conversations. Condense them to a
  one-line handoff instead of briefing them in full.
- `travel_reimbursement`: unreimbursed travel findings
- `availability_merged`: free slots across ALL three calendars (Outlook + both Google)
  Already merged by the preprocessor — no need to re-check.
- `calendar_fetch_errors`: non-empty when a calendar source failed to
  load. `availability_merged` is then INCOMPLETE: warn, do not schedule.
- `open_obligations`: the running ledger of tracked items. A row with
  `parked_until` is not actionable before that date (a future follow-up
  or snooze date). Do not raise it anywhere in the post, not even as a
  flex. The ranker keeps it out of `today_top`, and the pre-send audit
  strips it from a draft that names it.
- Held rows: the user tapped Not done on a row ("still open, not now").
  It is in no list of this file. `ledger.py list`, `get` and `search` show
  it with `held: true`: never brief it, count it or draft for it. It comes
  back on its own (new mail on its thread, a date that was further off
  when it was held coming two days away, or a week after the hold), and `held` is gone then. When the user asks for one back in chat, run
  `ledger.py unhold --id <id>`.
- Still open: an item a post or Home showed before, with no act and no
  change since (no work event on its row, no new mail on its thread, no
  date come, under a week), is not in this file's lists for the post: the
  post counts such items in one line, and Home folds them under Still
  open. Never name one as new. A snoozed row the other side wrote on since
  the owner put it off is open again (`resurrected`), as on its day.
- One item, one place: an item whose card waits for a tap (a Send
  card, a close card, the Replies card) is the card's. Never list it as a
  line of its own; a draft is its Send card.
- `recently_closed`: ledger items closed in the last 7 days.
  DO-NOT-SURFACE list. Never brief anything here as open or pending.
- `lapsed`: rows this run closed because their date passed and their
  mail asked nothing of the user (a vote, a talk, an RSVP). Name them in
  one "Quietly handled" line, never as missed. An open row whose mail
  asks nothing (`ledger.lapses`) is never a to-do or OVERDUE.
- `staged_drafts`: the Outlook Drafts folder, verbatim. This is the ONLY
  permissible source for a "click Send" instruction; ledger notes about
  drafts go stale the moment the user sends.
- `reply_backlog`: the open rows whose thread has waited a day or more
  for the user's reply, one per thread, oldest first (at most 40; `total`
  counts them all). `age_days` runs from the other side's last message,
  and `rung` is the step it is on: `draft` at 1 day (make the reply
  ahead), `name` at 3 (the briefing's reply-queue line names it), `ask`
  at 5 (it also ranks in `today_top`). `message_id`, `conversation_id`
  and `from` name the message to answer. `has_draft` true means a reply
  waits in Drafts (null: the folder was not read). `queued` is what an
  earlier run recorded about this same message with `ledger.py
  note-reply` (a draft, a decision asked with the `choices` it offered,
  nothing to send, or `offered`: the reply waits for the user's Draft it);
  a newer message clears it. `kept` marks mail whose text stays on the user's
  machine. Draft only an entry with `has_draft` false, `queued` empty
  and `kept` false. `elsewhere` (also on an `open_obligations` row) means
  the user wrote to these people in another thread after their message
  (`at`, `conversation_ids`): never call it a reply he owes, and draft it
  only after reading those threads, with what they settled in `KNOW:`.
- `auto_merged`: sibling items folded into one group this run (shared
  ticket, manuscript or award id). Announce each in one line so a bad
  merge is caught.
- `todays_events` / `tomorrows_events`: Outlook calendar
- `working_hours`: from Outlook mailbox settings
- `deadline_items`, `pending_rsvps`, `noisy_group_threads`: extracted
  from the same inbox pass, no extra API calls
- `stale_obligations`, `resurrected_follow_ups`, `woken_snoozed`,
  `scheduled_sends_due_today`: automated bookkeeping. The last one is
  the day-of preview that gives the user a chance to cancel a queued send.
- `writing_style`: recent-window voice data (see Communication style)
- `onboarding_question`: the first-week question of the day
  (`preprocessor/onboarding.py next`, docs/ea/onboarding.md), or null.
  The morning briefing ends with it under `:seedling: *One question*`.
- `recent_chat_messages`: the last 24h of the EA channel, already
  fetched. Includes `pending_instructions` (user messages with no bot
  reply yet). Read this instead of a chat read.
- `recent_teams_dms`: Teams 1:1 and group chats from the last 24h (whole text in each message's `body`), read by the
  teams-dms owner plugin when it is installed (for a tenant that blocks
  Graph Chat.Read), otherwise through Graph when the app has Chat.Read
  consent. Empty when neither source is available. For a wider window run
  `graph_actions.py get-teams-chats --days <N>` (Graph) or the plugin's
  `get-teams-dms --days <N>`. Sending: `docs/ea/teams-chat.md`. A chat with `kept_level` is held back
  because someone in it is kept on the user's machine or could not be
  checked: it has `message_count`, `latest` and a `note`, and nothing
  else. Use the note as it is. Do not guess who it is or which reason holds.

### Thread context fields (on each email item)

Each item in `new_needs_response` and `new_dropped_threads` includes:
- `to`: list of To recipient addresses
- `cc`: list of CC recipient addresses
- `user_is_direct_recipient`: true if the user is in the To field
- `user_is_cc_only`: true if the user is only CC'd (not in To)
- `user_already_replied_in_thread`: true if the user sent a message
  in this conversation and new inbound arrived after

**Use these fields to avoid tone-deaf triage:**
- If `user_is_cc_only` is true, the email is likely informational.
  Do NOT suggest "want to send a quick thanks?" or draft a reply
  unless the body clearly asks the user to act. Read the `body_preview`
  and `to` field to understand who the email is actually addressing.
- If `user_already_replied_in_thread` is true, this is a follow-up
  message in a thread the user already participated in. It may be
  informational (someone else also replying). Only flag it if the new
  message directly asks the user a new question.
- When summarizing: describe the thread from the user's perspective,
  not the sender's. "Harper replied to Oakley's committee request
  (you're CC'd)" is correct. "Harper agreed to serve, want to
  thank him?" misreads the thread.

You also have direct access via MCP connectors to:
- Gmail (read, draft, send)

For Google Calendar, use the Python client directly (NOT MCP):
```bash
python3 /home/ea-bot/ea-system/preprocessor/google_calendar_client.py \
  get-events --email <email> --start <ISO> --end <ISO>
python3 /home/ea-bot/ea-system/preprocessor/google_calendar_client.py \
  create-event --email <email> --summary "..." --start <ISO> --end <ISO>
```
This works for BOTH Google accounts and auto-refreshes tokens. Do NOT
use gcal MCP tools — they are unreliable in subprocess environments.

The chat is the web chat (on a Slack install the same rules hold, and
the Slack read tool a lane may grant is for when you have no briefing).
You have no chat read tool on the web chat: `recent_chat_messages` in
the briefing (the name predates the web chat) carries the recent
EA-channel messages, and a dispatch carries its own thread. You hold no
chat credential either: the bot's credentials live in the owner's
private directory, which you cannot reach; do not look for a key in any env file. Posting still
works, and the path depends on how you were invoked:

- **Resident or room dispatch** (a chat message routed to you): write your
  reply as text. The bot relays it into the thread. Call no chat tool.
- **Cron agent or plugin run**: `run-agent.sh` and `run-plugin.sh` capture
  your FINAL text output and post it. Same rule: write the message, call
  no chat tool. Text you write BEFORE a tool call is dropped, so do every
  tool call first.
- **Posting text or a file into a THREAD**, from any invocation, including
  one where nothing captures your stdout: `chat_upload.py` (full command
  below). It stages the job for the bot to deliver. You have no path that
  posts to a channel outside a thread.

Use emoji shortcodes (`:sunny:`, `:email:`) not unicode, and
`*single asterisks*` for bold (Slack mrkdwn), not `**double**`; the bot
converts both for the web chat.

A file of a type a person opens needs no upload, whenever it was
written: write its full path in the reply and the bot attaches it after
the turn (the rule is in CLAUDE.md, under the chat channel). To attach
any other file, such as a Markdown source, or one from a run whose reply
the bot does not post, shell out to `chat_upload.py`:

```bash
python3 /home/ea-bot/ea-system/preprocessor/chat_upload.py \
  --channel <the channel of your dispatch, e.g. main> \
  --thread-ts <the thread key from your dispatch> \
  --file <path> [--file <path> ...] \
  [--comment "initial comment"]
```

The thread key is the `thread=` value of your `[slack-dispatch ...]`
marker (or the thread your prompt names), for example `t1234`; the file
lands in that thread. Swap `--file` for `--text "..."` to post a message with no
attachment into that thread.

You run as `ea-bot` and, by design, hold no chat credential, so this helper
does NOT post directly. It STAGES each job in `~/.ea/state/outbox/`, and the
bot, which holds the key, delivers it to the thread within a few seconds.
That is why `--thread-ts` is REQUIRED. The helper prints
`{"status": "queued", ...}` per job; the post itself happens bot-side.

For Outlook actions, shell out to `graph_actions.py`. NEVER import
`graph_client` directly (e.g. `python3 -c "import graph_client"`): under
mail mediation the Graph token cache belongs to the owner, unreadable to you,
so direct imports fail with PermissionError. Every supported operation is
a `graph_actions.py` verb, which forwards through the mediator. If a verb
you need is missing, say so instead of importing around it.
