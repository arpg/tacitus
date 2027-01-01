# EA System Architecture

Prompt construction, data flow, tool availability, and approval gates.

For the security threat model, autonomy tiers, and "what prompt
injection cannot do", see [security-model.md](security-model.md). For auth
pathways and token lifetimes, see [AUTHENTICATION.md](AUTHENTICATION.md).
For the resident-session lifecycle and per-dispatch context selection,
see [llm-harness.md](llm-harness.md).

**Keeping this document current**: A pre-commit hook warns when files
depicted here change without an update to this document. See
[Drift Detection](#drift-detection) at the bottom.

---

## One turn at a time per session

A message that arrives while its thread's session is still on the
message before it waits. The bot reacts with an hourglass at once,
takes the session's lock when the running turn has posted, swaps the
hourglass for eyes as the session starts reading, and ends with the
usual check or cross. The resident lane signals its queue the same way,
with the reaction and no text. A wait longer than twenty minutes ends
with a cross and one line asking for the message again.

## Deploys never silence a thread

The post-commit hook deploys every commit but restarts the bot only when
code the running process holds in memory changed (`ea-chat-bot.py`,
`preprocessor/*.py`, the deny lists, `requirements.txt`); skills, docs,
CLAUDE.md, config templates and agent definitions are read per dispatch
and are live as soon as the copy lands. Before a restart the hook waits
up to four minutes for `~/.ea/state/bot-inflight.json` to show no
per-thread run. The bot mirrors its live dispatches to that file; on
SIGTERM it stops taking new work, parks any message that arrives with a
one-line notice, gives the runs in flight up to eighty seconds to post,
and exits. The next instance re-dispatches whatever was interrupted or
parked, in its own channel and thread, with one line saying so; a
resident turn is left alone because its pane kept working and the
router delivers its reply.

## Signed releases update an install

A green push to `main` is a release: CI's `release` job signs the next
`vX.Y.Z` tag (SSH key in the `release` environment's secret;
`.release-key.pub` is the trust root, pinned on each install as
`release_key` in the owner-private `update.json`). On an install with an
update channel, `scripts/update.py` runs hourly as the owner: it fetches
the tags and `main` into an owner-private cache, picks the channel's
newest release that verifies against the pinned key, lies in `main`'s
history, names no key the pin lacks and is newer than what runs,
exports it to
`/opt/ea-system.releases/<tag>`, runs a smoke, waits until no chat turn
or cron lane runs, moves ea-bot's copy with `scripts/deploy.sh`, renames
a new `current` link over the old one (`/opt/ea-system` is a root-owned
link to it), restarts the bot and the mediator, and reads the bot's log
for 60 seconds: one main process, the frontend connected, no traceback.
A failure switches the link back and holds the version back. The
services resolve their own path at start, so each keeps the release it
started from until its restart; that is why every update restarts both,
and why the release before stays on disk. A tree the post-commit hook
writes, with no channel set, is left to the hook, and the hook leaves a
release layout alone. Design: docs/updates.md.

## Rooms follow their project, and Slack decides what is archived

Rooms are the collaborator mode's (the `rooms` feature of
`preprocessor/ea_config.py`). In the assistant mode every path below
that would open a room (the command, the staged `pending-channel.json`,
the picker and its Create button, the room for a new project, Home's
Open a room, a session room) answers `ROOMS_OFF_TEXT` (Home: plain words)
in `ea-chat-bot.py` instead, and Home offers no room: rooms come
with the collaborator mode, and `ea_config.py set-profile collaborator`
turns them on. `_rooms_on()` reads the mode on each call, so the switch
needs no restart. `add-project` says in its output whether a room
follows, the install overlay tells the EA that the mode has none, and
the web chat's `/api/me` carries `rooms` (the bot sets the front end's
`rooms_enabled` to `_rooms_on`), so the app shows New room only with rooms.

A room opens by itself for a project made during a chat turn
(`_open_rooms_for_new_projects`). A project made anywhere else is
offered one on Home (`preprocessor/room_offers.py`, docs/webchat.md, A
room for a new project): Open a room runs `_open_project_channel`
through Home's `hooks.room`, Not now is kept in Home's own store. Room
openings run one at a time on every path (`_one_room_at_a_time`), and
each room opened tells Home, so its offer goes at once.

The room hygiene pass reads Slack's archived flag for every private
channel each cycle and records who archived a room in the channel
registry: "bot" when it did because the project went dormant or closed,
"user" when the owner did it in Slack (or from the web app's room
menu). A room the owner archived stays archived and its
project journal says so; only a room the bot archived reopens when the
project is active again. A room the owner brings back while its project
is dormant or closed stays open until the project's status changes.
`open a channel for <project>` reopens an archived room, reposts the
pack and journals the reopening.
The board and App Home badges carry the archived state.

A project created during a Slack turn gets its room without a second
command: after detection, each lane asks the store for projects created
since the run started (`projects_created_since`) and, for every active
one with no registered channel, runs the same `_open_project_channel`
path the command uses (private channel named `#ea-<id>`, owner invited,
registry row, opening pack), then posts the link in the thread and a
link back to the thread in the room. The check is idempotent on the
registry, so a concurrent dispatch that sees the same new row opens
nothing. A room for a project that already exists is asked for either
as the direct command (`open|create|make|start|spin up … channel|room
for <project>`, answered without Claude) or, in any other words, by the
model staging `pending-channel.json` with the project id; that staged
kind (`open_channel`) rides the same claim protocol as the calendar
files, is swept by the events poller when written out of band, and runs
`_open_project_channel` with the thread announcement and back-link.

A room request that names no known project does not bounce. The
resolver (`_resolve_project_candidates`) opens a room only for an exact
id or a clear winner from the store's matcher; anything weaker, or no
match at all, returns fuzzy candidates (`project_store.suggest_projects`:
the strict hits first, then token overlap and difflib similarity over
ids, names and aliases) and the reply is a Block Kit picker: the closest
projects as Open buttons, a `static_select` of every active project,
and a Create button. Open and the menu run `_open_project_channel` from
the click and turn the picker into a status line. Create dispatches one
instruction into the thread's own Claude session (`_dispatch_room_create`,
the same `handle_message_async` path the App Home desk uses): register
the project from the conversation with `add-project`, link its ledger
items, people and URLs, say nothing about a room; the row it writes
brings the room through `projects_created_since`. "open a channel for
this project" (or "for it", or a bare "open a channel") resolves the
project from the thread (`_open_project_channel_from_thread`): a project
room answers itself, otherwise the thread text goes through the matcher
and the ledger ids the EA named in backticks are followed to their
projects; one clear winner opens, anything else is the picker.

### A project and its room rename together

A project has three names: its display name (the store's `name`), its
room's name (the chat room's own, copied into the registry and the owner
room record) and its id (the key of every project table, the registry,
ledger links, sessions and folders, which never changes).
`preprocessor/project_rename.py` changes the first two as one, in the
bot, through two doors. Door 1 is the room menu: a `channel_rename` of a
project room (the web app's room menu, or Slack) runs `_rename_project`
with the room's new name, and the display name follows it
(`display_name_from_room`: the `ea-` prefix dropped, a slug's dashes
read as spaces with the case the current name gives each word, a name
typed with spaces kept as typed, and a room name that is only the
current name re-slugged keeps the name). Door 2 is chat: the model cannot
rename a room, so it stages `pending-rename.json` (`{"project": "<id>",
"name": "<new name>"}`), the `rename_project` kind of the claim protocol,
swept with the room requests (`CHANNEL_ACTION_FILES`); after the turn
`_rename_project_action` runs the rename and posts one line in the
thread. `update-project --name` on a project with a room is refused and
names that file; on a project with no room it renames the store alone.

The room's name is the display name through `ea_channels.slug`, the rule
that names every new project room (`project_rename.room_name_for`, which
`_open_project_channel` uses too): "Harbor Survey 2027" gets
`ea-harbor-survey-2027`, cut to the chat app's limit. Under the room lock
(`_ROOM_OPEN_LOCK`) the rename checks the project, the name and that no
other room holds the room name; writes its intent to the owner-private
`project-renames.json`; renames the chat room (`ChatFrontend.rename`: the
web chat's store, Slack's `conversations.rename`, the shadow
composite's primary then its mirror), the registry, the owner room
record and the store's name (the old name kept as an alias, a journal
note), then sets the room's description; and drops the intent. Each step
leaves alone what is right already, so the room hygiene loop
(`_finish_project_renames`, at start and every tick) takes an intent a
stop left to its end, and a second rename to the same name changes
nothing. A name another room holds, and a chat app that refuses the
rename, fail before the registry or the store change. Only a room the
owner room record names is renamed. The owner's words name the project
and the room, never the id; the room's opening post and description show
the name only.

## The review interface

Every draft the EA creates gets one :lock: block in the owner's DM. It
shows the recipients, the subject, the files on the draft and the body.
When the body proposes meeting times, a preflight line checks each one
against the user's calendars (`validate-draft`) and the internal recipients'
own (`check-attendees`), for the length the draft states; a calendar
invite's Create card carries the same invitee check. Before the card, the
draft gate on times (`offer_check.refusal`, run by `graph_actions` and
`mail_actions` where the draft is made) refuses a draft that names a time
not free on the calendar now, whoever it goes to (the thread's own hold
and the recipients' own meeting aside); for someone outside the
institution the refusal names the rule that a `p0` or `p1` meeting, or one
the owner set up, is never theirs (`scheduling_engine.RequestGuard`). The
lane passes the owner's words as `--owner-allows` when he said the time is
fine anyway. A staged invite's Create card names what its time overlaps
(`offer_check.event_check`), and an invite that would give someone outside
such a time gets no card: the thread gets the reason and one turn is told
it, unless the staged event carries `owner_allows`. It has four
buttons, five on a card whose send from the mail program the router's
check cannot see (`_sends_seen`: a Gmail card with no account, or a mail
system the check does not read); an Outlook or Gmail card settles by
itself when its draft leaves Drafts, or when the user answers the thread
himself in the mail program (`_reconcile_vanished_drafts`, below).
The buttons: Send (mints the token and sends), Edit (opens the body in
a modal; Save runs `update-draft` and redraws the draft's live block, the
one the registry names, so the reviewed text is the sent text; a draft
whose card is retired or past the click window gets a new card, and a sent
one or one a send has claimed gets none), No reply needed (deletes the
draft, archives the source thread and closes the ledger row: the owner
dealt with it or no reply is owed; when the delete fails or a send holds
the draft's lock, it archives and closes nothing and says so), Done: I sent
it (on such a card, and on a card posted before the check covered its
system: closes and archives, the mail went out from Outlook; while a read shows
the draft still in Drafts and its thread has no mail of the owner's since
the card, it closes nothing, the card keeps its buttons and a line under it
says so) and Cancel (keeps the draft, asks what to do instead). Each draft
has its own card; no card sends several at once.

Which ledger rows a send closes (`_close_ledger_for_draft`, shared by
Send, Done: I sent it, No reply needed and a send found in Outlook; the closure policy
above): the rows the draft names, whatever their type, and then the reply
row on its conversation; every other open row on the thread gets a
proposal. A draft names a row with `--ledger-id` on `create-draft`,
`create-reply` or `update-draft` (Outlook or Gmail); the id rides on the
draft-events record, and a draft id quoted in a row's notes or last
action counts too. The reply row is a detector row first, then a
`response_needed`, `follow_up` or `draft_pending` row
(`ledger.closes_on_reply`). A task, deadline or meeting row on the same
thread that the draft does not name stays open, and so does any row
waiting on someone else: a thread carries more than one obligation, and
a reply in it can be about any of them.

The requesting thread gets a one-line pointer to the block's permalink,
posted with unfurls off: Slack unfurls a message permalink as a copy of
the message, buttons included and clickable, and a click on the copy
would edit the pointer while the real block kept its buttons (and, for
a staged event, consume the payload the real button needs). The Slack
frontend resolves every click through `SlackFrontend._resolve_card`,
which maps a click arriving on an unfurl (`attachments[].is_msg_unfurl`)
back to the channel and ts of the block it shows, so the `ActionEvent`
each handler and the stale guard receive names the real card, and
pointers posted before the change still resolve correctly. The pointer
is the one place that says where the block is: the prompts tell the
model never to say it, and the bot takes such a clause out of a turn's
reply before posting it (`style_guard.strip_card_pointers`). The result
of a press shows on the block itself; the conversation that asked for it
gets the line once more, with no web push (`_post_result`), and a request
made in the DM gets none there. On the web chat with Where you answer set
to in the conversation, a card a conversation asked for is posted in that
conversation under the reply (`_card_home`): no pointer, no second line,
and every later state on the same message; Action requests and Home list
it as a link (docs/webchat.md, Home, One list).

A click reaches the bot as an interaction payload on its own Socket
Mode websocket, opened with the app-level token; the bot verifies no
Slack signature and checks the clicker against the owner id in the
owner-private `chat.json` (`slack.owner_user_id`). In
the web chat the same card is a message in the DM (the app's Action
requests, which takes button presses only) with the same buttons;
a click reaches the bot through the app's own API, which serves only
the owner (docs/webchat.md, Identity and auth). A card that withholds
its approval (more than one card shows) has no primary action, so no
button is the default (`ConfirmationCard.no_default`). A draft
outcome (Send, Done: I sent it, No reply needed, a send or delete found in Outlook)
names the ledger rows it closed on its one status line, never in a post
per row. See the Chat front-end layer section.

## Reschedule requests: detected in minutes, answered by the solver

`preprocess.detect_scheduling_requests` also matches reschedule
phrasing ("no longer works", "can't make it", "push our meeting",
"something came up") and tags each request `kind: reschedule | new`.
Both the hourly scheduling check and the ten-minute intake run it,
register new requests in the ledger (`register_new_scheduling_requests`,
one `sched-` row per message so nothing re-notifies) and merge them into
`~/.ea/state/scheduling-proactive-queue.json` (`write_proactive_queue`:
a union by conversation id with a three-day expiry, never an overwrite,
so a second writer cannot drop an entry the bot has not opened). The
bot's proactive tick (every five minutes, outside quiet hours) opens one
queued request per tick as a thread in the scheduling channel. For a
reschedule the seed instruction runs `scheduling_engine.py
reschedule-brief --conversation-id <id>` first: one mediated, read-only
call that returns the thread, the upcoming meeting(s) with the sender
and their Outlook event ids, the sender's history with the user (usual
weekday, median start, typical length), the solver's `propose-meeting`
options re-ranked by that history, any sender-proposed `--times`
validated, and a `recommendation` decided in code
(`recommend_reschedule`): `stage_reschedule` when exactly one meeting
matches and either a proposed time validates clean or the best-fit
option is unconditional at fit 0.75 or better; otherwise
`offer_options` with the reason. The lane then writes
`pending-event-update.json` (the Reschedule button appears in the DM
with a pointer in the thread) or proposes the top three as a scheduler
would. The move itself never bypasses the button.

## Accepted times: the invite staged by code

When the other side takes a time the user offered, no model stages the
invite. `detect_scheduling_requests` grounds the acceptance first: the
reply's own words (`sched_thread_state.new_text`: HTML made text, quoted
history cut) name one of the times in the user's last offer in the
thread, by its date and clock (`invite_offer.stands`) or, in a sentence
that says yes, by a day or a clock only that time has, the clock read on
each offered date (`invite_offer.taken`), or the remote record's
`confirmation` names the one time offered (`match_offered`; a
record that chose one of several opens a thread with that reason). A
reply an Outlook rule filed outside the Inbox counts when the record
store names it, calls it a confirmation, and finds it in a conversation
the user offered times in (`_replies_elsewhere`; one read per such
reply, none once the acceptance log has it). The times are read zone by zone
(`sched_agent.extract_times`): an offer that writes each slot on two
clocks ("3:30-4:00 PM MT (5:30-6:00 PM ET)") names one time, not two.
One rule reads the words around a time, in their answer and in the
owner's own reply: `invite_offer._takes` takes nothing from a clause that
says no, asks, sets a condition or names a clock on another zone; a word
about something else beside the time does not count. An offered time with
such a doubt is `unsure`: its item carries an `acceptance` with that
reason and no event, so it passes `mail_gate.Gate.acceptances` and
`register_new_scheduling_requests` as an accepted time does and opens a
thread, or, for mail kept from hosted models, puts the reason on its row.
In the owner's reply, `invite_offer._settles` takes the doubted time when
his yes answers the doubt.
`sched_acceptance.build_event` then writes the event in the
`pending-event.json` shape (subject from the thread, the accepted slot
on the user's clock, its length from the reply, the offer or
`preferred_duration_minutes`, the one who accepted and the others the
offer went to as attendees, nobody only CC'd, `online` unless the thread
says phone or in person, `source: "sched-acceptance"`), or the reason it
cannot: the offer went to more than three people or not to the one who
answered, the reply hedges or says they send the invite, the reply took
a window longer than the meeting, no length is known, the time has
passed. A window taken by its day alone stages at the window's start with
a note that they named no start (`names_start` reads their own words, also
when the record gave the time; "after 1 PM" and "the 1 PM window" name
none); when the message says more than a yes, its greeting, closing and
signature aside (`plain_yes`), the thread opens with the start left open
(`open_start`). `sched_acceptance.quiet_existing` then drops an
acceptance whose invite exists already (a waiting Create card for that time and person,
this thread's earlier staged invite, a Send card's offer, or the meeting
on a calendar of the owner's by invitee, or by title on the main one,
shown free too), logged once with
status `exists`, so it gets no row and no thread. `queue_scheduling` registers the request
(an acceptance whose message a needs-response row already holds still
goes on, once, with that row), runs `validate-draft` on the slot with
the invitees as its recipients (a conflict is noted, not fatal; an event
at that time that is this meeting or that an invitee is on stops it, and
so does anything else there but the thread's own hold, so a taken time
is never confirmed; the log's lock keeps the intake and the hourly check
from staging one reply twice),
releases the thread's holds on the other offered times, sets the row's
`last_action`, logs the acceptance in
the owner store (`sched-acceptances.jsonl`) and queues the item with its
`staged_event`. The bot's proactive tick posts the thread's line and the
Create card through the same `_post_staged_action` every staged event
takes, then starts one turn that only drafts the confirming reply. Mail
kept from Anthropic reaches the queue only this way (`Gate.acceptances`,
no text): its card is posted and no turn runs. An acceptance code cannot
stage opens the thread as before, its reason in the first line.
`invite_eval` scores the staged invites nightly; `sched_backtest`
replays the window's threads and counts what code would stage.

## Confirmed times: the invite offered on the sent reply's card

A reply that agrees a meeting time leaves one step, the calendar invite,
which the owner used to type. When such a reply goes out (the Send
button, or a send from Outlook that settles its card), the bot hands the
settled card to `invite_offer.after_send` in the background
(`_offer_invite`, with the bot's card verbs as `invite_offer.Hooks`;
Outlook drafts only). Code alone decides, from the owner's own read of the
thread (`get-conversation`) and the reply's own words
(`invite_offer.own_words`): the reply takes exactly one of the times their
latest message offered (`took`), confirms the time they took from the
owner's own offer (`agreed`, `sched_thread_state.analyze`), or sets one
time itself in a sentence that is no question and sets it (`set`). The
thread is read only when the reply names a dated time or a day and a
clock, or the thread's record says their message offers or takes a time.
No offer when the reply hedges, names several or other times, or asks
them for the invite; when their message says they send it; when the
meeting is on a calendar already (`on_calendar`: an event over the slot
that an invitee is on, or on the main calendar, `calendar_people.is_main`,
one whose title names it, shown free too, never an EA hold or an event
everyone else on it declined; one read of every calendar side by side,
`calendar_people.between`, at most a minute, a calendar not read taken as
"not found" with no loss to the others); or when an invite for that time
waits already (the acceptance step's log, a Create card's stored payload, another offer). The event
invites the reply's To line, never the owner or anyone only CC'd.

An offer turns the settled card into kind `invite_offer`: the send's own
status line, a line naming the invite, and one button, Send an invite,
whose value names the draft alone. The card waits in Action requests. A
tap (`handle_send_invite`, then `invite_offer.on_tap`) claims the offer
once, reads the time and the calendar again, and posts the Create card
through `_post_event_confirmation`, which returns where the card went, so
the status line links to it; the event is created only by Create, and its
creation releases the thread's hold under it. The router's sweep
(`_sweep_invite_offers`, every five minutes, `invite_offer.sweep_cards`) takes the button away when
the time passes, after the 48-hour click window, or once the meeting shows
up on the calendar (read again at most every half hour). Offers live in
the owner-private `invite-offers.json`; `invite_offer.py report` counts
them by state.

## Holds the EA may clear itself

A sent offer holds its times (`offer_holds.py`). When a message that
offers or confirms times goes out (the Send button, "I sent it myself", or
a send from Outlook the bot notices), each time it names that is free gets
an Outlook EA hold titled "Hold: offered to <address>", recorded against
the thread in the owner-private `offer-holds.json`. A staged acceptance
releases the thread's other holds, an event created over a hold releases
it, a newer offer on the thread replaces them, and the bot's tick releases
those past `offer_holds.days` (a preferences setting, 0 for none) or past
their time. `--no-hold` on a draft verb and the setting at 0 place none.

Two kinds of hold exist, and both are released without a button. On
the EA-Managed Google calendar every event is the EA's own (no
attendees, rewritten by the reconciler), so `google_calendar_client.py
update-event` and `delete-event` run un-gated; the mediator shim
(`mail_mediation.is_ea_managed_autohold`) accepts them with no
`--calendar-id` (the client defaults to EA-Managed and
`_require_ea_managed` refuses every other calendar) or with the
EA-Managed id, and refuses any other calendar; `create-event` still has
to name the calendar because its client default is the primary. On
Outlook a hold is an event staged with `"hold": true` and no attendees:
`create-event --hold` makes it `showAs: tentative` with the "EA Hold"
category (`graph_client.EA_HOLD_CATEGORY`), and `graph_actions.py
clear-hold --event-id` (SAFE, mediated) deletes it only when
`graph_client.is_ea_hold` accepts it: tagged, tentative, no attendees,
the user as organiser. Those four together describe nothing but the
EA's own holds, so the general `delete-event` stays token-gated and
`clear-hold` is not a route around it; a refusal names the failed check
and points at `pending-event-delete.json`. `calendar-view` rows carry
`categories` and `ea_hold`, and it is the source of Outlook event ids
for every reschedule or delete.

## Guestless events need no Create card

On by default; `"guestless_events": {"enabled": false}` in
`ea-config.json` turns it off, and then every staged event gets its
Create card. The bot takes it as on only when the owner's copy of the
switch allows it too (Policy switches, below), so an edit of
`ea-config.json` can turn it off but never on.

A staged Outlook event with no attendees and no optional attendees mails
no one, so `_post_staged_action` creates it through
`_create_guestless_event` before any card is drawn: the bot mints the
token and runs `create-event` exactly as a click would
(`_execute_event_create`), then posts one line in the thread listing what
it created. The card stays for an event with any guest, for every Google
calendar event (a family calendar shows it to others), past
`_GUESTLESS_PER_HOUR` creates in an hour, and after a failed create. A
subject and times already created within a week are skipped
(`guestless-events.json` in the owner-private dir). Update and delete
keep their buttons.

Cron agents label their drafts `EA_RUN_ID=cron-<agent>-<ts>`; the
router's sweep posts those blocks at the channel root as soon as it
sees them, so the morning briefing's drafts are reviewable the moment
the briefing lands. The morning briefing drafts every routine reply and
scheduling proposal itself and surfaces only the decisions it cannot
make.

## Policy switches: the owner's copy

Four on and off switches in `ea-config.json` open or close a gate an
owner process applies: `drafting`, `guestless_events`, `closure_hill_climb`
(the closure hill climb) and `admissions_filter`. Their usual home is the
resident's file. An owner process (the bot, the launchers, the owner
crons) takes a switch as on only when the owner's copy,
`~/.ea-private/policy.json` (0600), allows it too
(`preprocessor/policy_switches.py`; `ea_config.owner_allows` for the
accessors that read the install's own file). So an edit of the resident's
file can turn a switch off, never on past the owner's copy. A resident
process reads its own file, as before.

The owner's copy starts as the resident's: every scheduled run, as it
starts and before it looks at either pause (`run-agent.sh`:
`policy_switches.py adopt`), writes each switch the copy does not name
from the resident's file, the value every process used until then. While
that file is there and cannot be used, no switch is copied, so a default is
never taken for your setting; the next run that can read it copies them. A
read never writes, because the mail mediator and the tools it runs are owner
processes that read `policy.json` where they cannot write it. With no
owner's copy yet, a switch reads as the resident's file says it; once the
copy exists, a switch it does not name (one a newer release adds) reads as
off until `adopt` names it. Setup
records a switch it turns on in the owner's copy too (when it runs as the
owner), and `policy_switches.py set <switch> on|off` changes one as the
owner; `on` also turns the resident's copy on. A copy that fails the owner
checks reads as off for every switch. `policy_switches.py show` lists both
copies and what applies.

## Timed alerts and page watches

A stream post is read when the owner opens the stream; the morning
briefing is one such post at 04:00. A moment with a clock time (tickets
on sale at 10:00, a registration that opens at noon, a portal that
closes at 5 pm) needs a notification that reaches a device, so it has a
channel of its own:

- `preprocessor/chat/direct.py` is the one place that sends or schedules
  a direct message to the owner. On Slack there is no server-side
  schedule: `send_direct` falls back to an urgent post in the personal
  channel and `schedule_direct` raises. On the web chat,
  `schedule_direct` queues the post in the web chat's store
  (`scheduled_posts`) and the bot's tail thread posts it in the DM channel
  at its moment; `cancel_scheduled` drops it (docs/webchat.md, CLI
  senders).
- `preprocessor/alert.py schedule --id <ledger id> --at <ISO local>
  [--lead 15]` schedules that message for `lead` minutes before the
  moment and records it on the row (`alert_at`, `alert_scheduled_id`),
  so the verb is idempotent and `cancel` can undo it. A lane without the
  owner's chat credential (the resident runs as ea-bot) appends the
  request to `state/pending-alerts.jsonl`; the owner's cron runs
  `alert.py flush` every five minutes. When the chat block runs the web
  chat, `direct.web_notify` also queues the alert as a Web Push for the
  same moment, which the bot's push worker sends.
- `preprocessor/page_watch.py` watches a URL for a sentence to
  disappear (`--absent`) or appear (`--present`); the owner's cron runs
  `check` every 15 minutes, and a change sends the direct message, posts
  to the personal channel and annotates the linked ledger row, once per
  flip. Watches live in `state/page-watches.json`, results in
  `state/page-watch-state.json`.
- The briefing scorer treats a row whose `follow_up_after` or
  `snooze_until` is today as due today (reason `window opens today`,
  with the clock time from its description), and the briefing skill
  puts it first and checks that an alert exists.

Both scripts write into resident space through `resident_io` and are
registered with the boundary tripwire. They are granted to the agent
lanes (`run-agent.sh`) and the chat lane (`_BASH_ONLY_TOOLS`).

## Resident turns and late drafts

The resident bridge posts a dispatch's reply when the segment between
its marker and the next one ends in turn-final text. A background
subagent breaks that reading: the model ends its turn when it launches
one, so `resident_bridge.segment_background_pending` holds the dispatch
open while the segment has more "Async agent launched" tool results than
task notifications, in both the live await and the router's late-reply
recovery. The primer keeps the email-author subagent in the foreground
and forbids background agents from creating drafts or staging events.
A launch is resolved by its task notification or by a blocking
`TaskOutput` read of that task, and the hold is bounded; the late-reply
path never holds. A dispatch marker can arrive folded into a tool result
when the TUI queued the paste mid-turn, so marker matching reads tool
results too, and a late reply frees only the foreground slot its own
dispatch left held. If a draft still lands with no dispatch to claim it
(its journal record carries no run id), `_sweep_late_resident_drafts` in
the router attributes it to the resident completion, late reply or
routed background report whose window holds it and posts the Send block
in that thread once; a record nobody owns after five minutes gets its
block at the EA channel root. The sweep is guarded by the
draft-confirmation registry and skipped while a resident turn is in
flight. It runs on every router tick whether or not the resident pane is
on, as do the outbox drain and the check that settles a block whose
draft was sent or deleted in Outlook or Gmail; with `resident_mode: false` the
sweep is what gives a cron agent's or a shell's draft its Send block.

## Install modes

`profile` in `~/.ea/config/ea-config.json` (`ea_config.get_profile`,
`profile_features`) names the mode: `reviewer` (Outlook, ledger,
drafting, reports in `~/.ea/state/reports/` on `reports.schedule`, no
chat platform; with nothing to read `pending-event.json`, proposed holds
and events stay text in the report), `assistant` (one chat: the EA
channel, the DM with the cards, scheduling and digests, the resident,
plugins; no rooms) and `collaborator` (`assistant` plus project and
session rooms). `PROFILE_FEATURES` holds the flags; `chat` means any
chat front end (`feature slack` on the CLI still answers). A stored name without
`"profile_version": 2` is an older name and reads through
`LEGACY_PROFILES` (the older `assistant` had rooms, so it reads as
`collaborator`), with one log line per process, until
`ea_config.py normalize-profile` renames it after a yes; the doctor
warns until then. `"drafting": false` turns drafting off in any mode:
every launcher, the chat bot included, then adds
`scripts/disallowed-tools.no-drafting.txt` to its deny list. The
launchers and the bot run as the owner and take drafting as on only when
the owner's copy of the switch allows it too (Policy switches, below).
`scripts/install/setup.sh --profile` installs the cron lines for the mode
(the report agents follow `reports.schedule`: weekdays, daily or none;
the bot's system unit comes from `deploy/harden-permissions.sh`),
`run-agent.sh` writes every report to
`~/.ea/state/reports/<agent>-latest.md` and posts to the chat only when
the mode has one, and `scripts/ea-doctor.py --profile` checks only what
the mode needs. The `/setup` skill (`.claude/skills/setup/SKILL.md`)
asks for the mode first.

## Capability plugins

A plugin is one directory with a `plugin.json` at its root, in its own
repo (docs/plugins.md). A v1 manifest decides for itself, as before. A v2
manifest declares capabilities, and the owner's lock
(`<private_dir>/plugins.lock.json`, written by `scripts/ea-plugin.py`)
decides what acts: the source commit, the SHA-256 of every file, the
manifest (its `context` grants included) and the capability digest the
owner accepted. Owner processes act on the locked manifest copy, never
on the live file, and a directory whose name is in the lock is never read
as a v1 plugin, whatever its live `plugin.json` says
(`plugin_registry.locked_names`; `run-plugin.sh` and `scripts/install/setup.sh` follow
the same rule). The install policy comes only from the owner-private
`plugins-policy.json`.

Where the core reads the lock:

- **Approval pipeline.** A card a plugin declares joins the staged-action
  claim protocol (`PLUGIN_ACTION_FILES` in `ea-chat-bot.py`, swept by
  `_plugin_cards_poller`). On a click the bot claims the card once, mints
  a one-time token for that card and item (`plugin_cards.mint_token`,
  into the owner-private directory on a mediated install) and runs the
  declared executor, as the resident or, for an owner-zone plugin, as the
  owner. A resident executor's `consume_token` is the mediated SAFE verb
  `plugin_cards consume-token`, so the mediator takes the token as the
  owner and no token file the resident writes counts.
- **Mediated verbs.** An owner-zone plugin's verb travels as tool
  `plugin:<name>` (`plugin_verbs.py`, or an alias on a core tool such as
  `graph_actions.py <verb>`). `mail_mediation` classifies it from the lock
  in the owner's process; `mail_mediator` runs it from the private plugin
  dir after the owner and integrity checks.
- **Auth.** `graph_client.authenticate` asks owner-zone auth sources for a
  token after the MSAL cache and before any interactive sign-in; a token
  with the Outlook audience routes requests to the Outlook REST API.
- **Owner commands.** An owner plugin's verbs and cron jobs run with
  `EA_CORE_DIR` and the core's preprocessor directory on `PYTHONPATH`
  (`plugin_registry.owner_command_env`). Code that needs a verb's output
  calls `plugin_verbs.call_alias`, as the preprocessor does for the Teams
  DMs the teams-dms plugin reads (`graph_actions.py get-teams-dms`); the
  keep rules apply to both (`mail_privacy.chats_view`).
- **Prompts and tools.** Chat triggers load plugin skills; tool grants and
  denials join every lane; `claude_cli.plugin_dir_flags()` gives the chat
  lanes `--plugin-dir` for declared Claude Code plugins.
- **Mail and network.** Mail rules reach the closure scrubber and the
  remote model's keep list; local endpoints reach the resident's network
  policy.

## Remote LLM layer (experimental, off by default)

The parts in place, their switches and worked examples:
`docs/llm-lanes.md`.

`preprocessor/remote_llm.py` is an owner-side client for an outside
OpenAI-compatible endpoint, configured only in the private
`remote-llm.json` with the key in the private `secrets.env`. Two parts
sit behind it, each with an `off` / `shadow` switch and an end date:
`mail_privacy.py` (per-message extraction, the calendar shim, a reduced
briefing) and `sched_agent.py` (a scheduling agent whose tools run as
ea-bot through the mediator, with every write recorded and none run).
In shadow mode nothing reaches the Claude lanes: the bot hands each
finished scheduling turn to the agent after posting, the mediator notes
which threads each mail read released after answering, and the button
executors note what the user created. The remote endpoint receives every
message; the `keep_from_frontier` list (read under its old name
`keep_from_anthropic` too) and the user's privacy rules give each record a
keep level, which an enforce mode applies to every hosted model alike.

Keep levels (`privacy_rules.py`). "Frontier" is every hosted model: Claude,
Codex or one added later, and each check keys on the class
(`model_routing.is_hosted`), never the name. A record is `local` (kept on
the machine: no cron lane sees it, a chat turn gets the remote record, never
the text), `facts` (`mail_privacy.FACT_FIELDS` alone), `summary` (the remote
record, no text, no verbatim quote) or `full`. The level is decided in code at
every read from the facts the extraction stored, the rules in force (the
owner-private `privacy-rules.json` beside the keep list, the built-in ones
seeded there; a resident process only stages a change, which the bot
applies after the turn on the owner's own words, `owner_staged.py`) and the
engagement now, from evidence the resident cannot write (the user wrote in
the thread or to the person: the engaged-person store, filled from sent
mail; a sender the user moved back out of the admissions folder; a thread
the user opened with its button, `preprocessor/thread_keep.py`; never the
message's own words or its Cc line). The keep list in the
owner-private config is a floor no stored rule raises. With no local model, or the mail switch off, the rules the user stated hold
alone (`privacy_rules.stated_holds`, `mail_privacy.gate_context`): a reader gets one fixed sentence in
place of the text, and no model makes a summary (docs/remote-llm.md, "Rules with no local model"). Applicant mail is `local` until the user writes back, then
`summary`, the owner's ceiling, so the ledger, the scheduling sweep and the
thread brief track it. The files of kept mail, and of applicant mail at every
level, reach no lane: the mediator decides each file read from the message
and its thread in the mailbox (`mail_privacy.file_decision`), and an error
refuses it. A chat turn the owner types reads kept mail and its files in
full unless `chat_reads` is `off` (docs/remote-llm.md, "Chat reads"). The mail gate, the mediator's reads, the tagger, the
plugin mail triggers and the hosted admissions digest apply the level; the
release log counts reads by level and by the turn's model. One part is live rather than shadow:
drafting (`draft_ab.py`). For a new Outlook draft written by the
email-author subagent in a bot run, the remote model's body (same context
as the subagent) goes in the draft before `_surface_run_drafts` posts the
Send card: always in the `remote` mode, where the remote model is the
writer and Claude's body is the fallback, or on a blind coin flip in the
`ab` mode. `_execute_send` reads the body being sent and records the
user's edits after the send, and Cancel records a rejection. The Send button and its token gate are unchanged.

The mail switch also reads `enforce`, with no end date. Then the
preprocessor builds a `mail_gate.Gate` over the mail each run fetched:
the detectors still read the raw inbox, but what they return reaches the
ledger, the scheduling queue and the lanes' JSON as the remote model's
records, with FYI and kept mail left out and unread mail held for a later
run. `mail_gate.py digest` posts the left-out mail to the digest
channel from code (the web chat's Mail digests, Slack's `mail-digest`
webhook), in debug mode alone. The mediator refuses a `cron-` run's read of a kept
thread (`mail_privacy.release_precheck` / `release_filter`), and the
tagger calls the remote model. Two things keep an ask from falling
through that gate. A needs-response item that carries a remote record
is typed by it when it becomes a ledger row (`preprocess.mail_row_kind`):
a dated todo or decision is a `deadline` row, an undated one a `task`
row, the rest the `response_needed` row as before, so a nudge about owed
work tracks the work and archiving the nudge does not close it. A kept
message that asks for something, which no lane will ever see, gets a
row from the owner's mail tick instead (`mail_privacy.sync_kept_rows`):
the subject, the remote model's one-line summary, its ask and deadline,
typed the same way, under a `kept-` id that no archive closes and that
the thread's own records close (the user's reply, or a later message
that asks nothing). Email bodies come from the mediated
`email_writer.py write`, which the mediator runs on a thread of its own
(`ASYNC_TOOLS`) so a slow call never holds the queue; the `email-author`
subagent is the fallback. With `briefings` at `remote`, `run-agent.sh`
runs `remote_briefing.py` instead of Claude for the morning briefing and
the afternoon update: code numbers the candidates, one remote call picks
them by ref, code applies the rails (an afternoon pick the sent folder or
the EA channel already shows the user on leaves "since this morning" for
an "Already in motion" line), writes the reply bodies through the writer
and renders the post. The pre-send review (`briefing_review.py`) then
gives the hosted model each item with its ledger row, history, closed
rows on its thread with the owner's words, thread brief, rooms and
staged reply; code holds a reply against the owner's recorded decision
and drops closed, snoozed and repeated rows first, and applies the
model's drops, moves, holds and rewrites by ref. Only then are the
replies it did not hold staged, the hand-offs queued and the room slices
posted. When the review fails, the open-claims audit asks about every
row the post shows, as before. No scheduled lane drafts a reply the
owner must decide (`draft_gate.py`): one against his earlier word on the
thread, a choice only he makes, a yes or no to taking part in a program
or committee, or a big reply-all becomes a decision, and `create-reply`
refuses it for any `cron-` run. A meeting request is the scheduling
lane's and is drafted as before. A reply in a category whose drafts
nobody asked for he drops more often than he sends (`draft_gate`
rule 7, `UNASKED_HELD`: a reply to someone inside the institution that
is not about a meeting) is not drafted either: the row's queue
record says `offered`, and the Replies card and Home show the thread from
the ladder's first rung with Draft it. `draft_outcomes.py report` gives
each category's rate. Both runs then work the reply
queue: the briefing JSON's `reply_backlog` (`ledger.reply_backlog`) holds
the threads that have waited a day or more for the user's reply, aged from
the other side's last message. A second remote call answers draft, decide
or leave for the oldest ones with no draft; code applies the same rails,
records the outcome on the row (`reply_queue`, cleared by a newer message)
and adds one queue line to the post. The ladder is a draft at one day, a
name on that line at three and a place in `today_top` at five, unless the
`reply.ladder` setting moves it; every reader, the intake's ranking too,
takes it from `ledger.reply_ladder()`. The Claude
lane's skills do the same and record with `ledger.py note-reply`. The
preprocessor also sets a snoozed row back to `open` on its day.

Mail records distinguish an email answer from the work requested in an
email (`response_mode`: email, submission, document, form, other, none,
unknown). `mail_completion.py` reads that mode, a row's declared
`closes_on=submission`, or explicit work verbs in an older record's ask.
Letter requests, uploads, reports and forms remain open work with their
deadlines; they stay out of the reply queue and scheduled reply drafts.
An acknowledgement cannot close them or erase an overdue work date.
Intake declares submission/form work to close on submission and document
work to close manually. Cached thread briefs are normalized and refreshed
without another model call. A real question about accepting the work or
its logistics can still require an email answer.

A letter the owner is asked to write about a person (a recommendation, a
reference, a nomination, a letter of support or a character letter) is a
letter case (`letters.py`): one case per person, with a destination per
program, employer, award or portal, each with its due date, how it is
submitted and a state (asked, accepted or declined, drafted, ready,
submitted). Intake reads every fetched message's record
(`preprocess.ingest_letters`): the local model's `letter` field, or rules
for the common shape of request, reminder and confirmation mail, with
sender patterns a plugin may add (`mail_rules.letter_request_senders`,
`letter_confirm_senders`). A request joins the case of the same address or
of a name that matches without doubt; a name that only may match asks the
owner once, and the answer is remembered. A portal's automated request,
which the needs-response detector drops, gets its own row. Each
destination has one open row with `closes_on=submission` and metadata
`letter`; the person's own ask is the case's row. A letter row is never a
reply owed (`ledger.reply_owed`), so the reply queue, the Replies card,
the inbox scan block and Home leave it out; `closure.settle`, `propose`
and `propose_or_promote` refuse every signal on it but the owner's word or
click, `letter_submitted` (a portal's confirmation, the upload tool, the
owner), `letter_declined`, the case closing, a repeat, and a linked send
when the letter goes by email. No scheduled lane drafts an email reply to
a letter request (`draft_gate` rule 6). A new case brings one question
with three answers (Yes / Yes, ask for materials / No). A case keeps the
strictest keep level of its mail; `view` and `summary_line` name no one
below `summary`.

A letter case is one kind of work case (`cases.py`): work someone asks
the owner for that ends with something delivered, not with a reply. One
store (`cases`, `case_parts`, `case_materials`, `case_questions`,
`case_aliases`, `case_events` in the ledger database) and one machine run
every kind; a kind is a declaration in `case_kinds/` (letter, review,
form, report) or a plugin manifest's `case_kinds` data: its words, its
first decision, its delivery word and signals, its detection rules, its
tiers, ladder and guide. `letters.py` is the letter kind's API over the
store. A row of a case of any kind carries `letter` or `work_case`
metadata, and every reader asks `cases.is_case_row`; closure asks
`cases.signal_allowed` (the owner's word, the kind's delivery, decline or
case-done signal, a repeat, a send of a part that goes by email). Intake
(`preprocess.ingest_letters`) runs every kind whose detection is on
(letter and form by default; `ea-config.json` `case_detection` turns a
kind on or off); a kind that is off is opened in chat (`cases.py open`).
A confirmation that matches no part for sure asks the owner which part
once (a `part` question) and remembers the answer. The local model's
record carries a `work` field (kind, role, counterpart, item, due) beside
`letter`; it fills facts the rules leave out and sets the record's
response mode from the kind. The letter tables of the first letter
release move into the store with the owner's `cases.py migrate --apply`;
until then they are read through temporary views and the store takes no
writes.

A case has one date it is done by (`cases.do_by`, `case_dates.py`): the
owner gives it with his yes ("Yes, by Tue Dec 1", the earliest date a part
states, or a date he picks). A yes with no date takes the earliest date a
part states with no question (`cases.stated_date`, also when a case gains
its first dated part; the bot tells him in one line for all of them);
only a case with parts and no date anywhere gets one date card, and one
with no part waits silently. Every part is due by the date; a part's own
date is kept and counts only when it is earlier (once the work is ready
and the date has passed, a part still open is late only against its own),
and a part that comes later with an earlier date moves the case's date
(`cases.pull_date`, an event the owner is told once). A dated case is
quiet until its lead time (the kind's `lead`: letters 7 days, forms 3,
reviews 10, reports 7; `case_lead_days` in `ea-config.json`; a case's own
`lead_days` or `start_on`): no card, no Home item, no line in the daily
briefing (`quiet_cases`, the weekly review's). Then its block posts once
("Time to write the letter"), again only when what it shows changed
(`case_surface.block_sig`), on a loud rung (the day before, the day, the
day after) or a new message; once the work is ready it is the delivery
list. A press that did nothing redraws its own card with the bot's words
(`ConfirmationCard.failed`). A date is a picker (`CardAction.date`): the
web chat sends the picked day, Slack a datepicker, and the web server
refuses any other text for it.

The bot puts the same queue in front of the owner once a day
(`_post_reply_queue`, a router tick that runs with or without the
resident): from 08:00 local and outside quiet hours it reads `ledger.py
reply-queue --min-age 3` and posts one Replies card in the DM for the
threads with no live Send card, each with where its reply stands (a draft
whose Send card closed, a question for the owner, a meeting to place, no
draft). "One by one" posts a card per thread in that card's thread. The
web chat has no card to press first: the tick posts each thread as its own
card at the top of Action requests (`_reply_blocks_up`), oldest first, at
most ten live at once, and never a second card for a row whose card is
still live (that card is drawn again in place, with no push, when what it
shows changed: `_reply_sig`). The new cards push once, with how many
replies wait (`ChatFrontend.one_push`). With one list on (the web chat's
default, `ChatFrontend.one_list`; docs/webchat.md, Home, "One list") the
tick posts no card: each reply is a Home item with the same choices, one
push opens Home, and a turn Home starts runs in the item's one
conversation with a card-less turn record Home reads (`_home_turns`). The
close cards, the close notes and the case cards give way to Home items the
same way, each press through Home's hooks into the code the card's button
ran. On Home no tap starts a turn: an item's one turn comes from the
owner's note on it (`_home_note`), posted as his message in the item's
one conversation and run there with the item's context; it answers,
drafts (its Send card as any draft's), or both, and its record
(`home-notes.json`, `_home_notes`) is what the item shows. A meeting
thread's two fixed notes are the exception (`home_items.meeting_tap`,
`_home_tap`): Reply with times and Send an invite post code's words as a
tap's (never his typed words) and run the same note turn with a direction
code writes: solver times in a reply draft, or an invite staged in
`pending-event.json` for the Create card. The item's
mail is the bot's own graph_actions read when it opens (`_home_mail`),
as a Send card's quoted thread is, and no model reads it.
"Draft" starts a turn there that writes the reply for that one row; for
a draft that exists it posts a new Send card instead. "Draft" takes one
line of the owner's words (`CardAction.ask`): the turn writes the reply
that says it, a decline too, and on a question that line is the answer.
Each row's turn runs in a side session of the thread
(`session_registry.side_key`, one per row) with its own brief and body
files, so drafts started one after another are written at the same time
and post in the thread. The turn that only asks the owner a question runs
on the thread's own session, which reads the owner's typed answer; a
resumed thread session with side sessions in its thread reads the thread
so far, and every thread session there gets the ids of the drafts made in
the thread (`_side_drafts_note`), so a change asked for there revises the
right draft. On the web chat, which has no modal, Edit on a Send card asks
for the change in the conversation that the card's value names, with a
link under the card. A draft from no conversation is asked about under
its card. With one list (the web chat's default), a draft whose
conversation is in Action requests or none is asked about in its item's
own conversation (`item_threads`, by the draft's mail conversation), and
the revised draft draws the same Send card again in place
(`_refresh_send_confirmation`, which sets its new fingerprint); otherwise
a revision posts a new card and retires the old one
(`_repost_send_confirmation`). A question that a
run recorded with answers (`reply_queue.choices`: two or three, 48
characters at most, from the remote call's `choices` or `note-reply
--choice`) shows one button per answer in place of "Draft", and the
card has no default action. A tap starts the same turn with that answer as
the owner's decision; "Other answer" starts the turn that asks. The click
is refused when the row no longer offers that answer. Every row card ends
with the two quiet choices of a reply on Home: "Later" snoozes the row to
a day the owner picks (a date action from tomorrow to a year on, three
days on to start; a press with no day is three days on), and "No reply
needed" deletes the row's draft and closes the row as the owner's word,
which archives its mail. A line typed on the card that says only that no
reply is needed (`ledger.no_reply_line`: the whole line, in a fixed form)
runs "No reply needed" and starts no turn. When another open row holds
the thread in the inbox, it closes each one that a reply would finish
(`ledger.closes_on_reply`) the same way; a row that no reply finishes
stays open, and the status line names it and says the thread stays in the
inbox. On Slack the next day's card retires the cards of the day
before, so one Replies card is live at a time
(`reply-queue-cards.json` in the owner-private dir). The card's buttons name
their rows as `row` and `rows`, never `ledger_id`, so the web chat's Mark
done on the Replies thread closes nothing.
On the web chat a press on a row records its turn (`reply-turns.json` in
the owner-private dir) and the row's card shows that turn's real outcome
when the turn itself ends (`handle_message_async` hands its end and its
run's drafts to `_reply_turn_ended`): the draft's Send request, the
question or the reason the turn recorded with `ledger.py note-reply`
(`decision`, `blocked`, `left`), or that it could not write it; a Send
card whose draft names the row takes over late (`_reply_draft_carded`),
and the row's posts carry its tag so its block shows only its own lines
(docs/webchat.md, Action requests).

Where the room slices are on
(Slack; the web chat only with `"briefing_rooms": true`, since Home lists
every item there), each project room with items in the post then gets its
slice in a new topic (`briefing_rooms.py`), each thread once, posted only
to rooms the owner's record names and opened by what it holds (the first
item's title, "and N more"). An
item's project is its ledger link, its filed thread, or the mail tagger's
project call on its mail when the item's words show a trace of that project;
with no tagger call, the word match alone, where a generic name word scores
nothing and a tie that name words decide places nothing. A row a project
room's turn adds is linked to the room's project as it is written (the bot
sets `EA_ROOM_PROJECT` for the turn; `ledger.py add` and `update` read it,
and so does a work case opened or given a row there: its rows go under the
room's project, each link one `project` event in the case's history,
unless the case is already under another project).
The nightly reconcile links rows by the same test, and a row gets its
project soon after it is made too (`project_intake.py`, after each
preprocessor run and at the end of the nightly reconcile, over the core
rows of the last four days, closed ones included): that test where it
speaks, else the tagger's call when it is also the top project by word
similarity (TF-IDF of the row's mail record against each project's name,
aliases, summary, journal, filed messages and firmly linked rows, cosine
0.1), else no project. Such a link is a guess, an annotation only: it
shows where a project tag shows, while the closure signal on a project's
people, the merge scan and This week read only the firm links
(`project_store.firm_links`), the words never learn from a guess, and the
nightly placement makes a guess firm only by making the same link it
always made. Every link writes one `linked` ledger event with its actor
and its source (owner, assistant, reconcile, intake); the owner's or the
assistant's link replaces a guess. A new mail row that may be a new
chain of an open row's matter (the same sender within a week, or the
same project and a person both rows share) carries an offer naming that
row (`same_matter.py`); the owner answers it on Home (Same matter: one
item, a merge he made, `project_store.merge_items`, with a `merged`
event; Not the same: apart for good). An offer closes, merges and ranks
nothing by itself, and Home lists no reply for a row merged into an open
row. A work case (a
letter in `letters.py`, a review, a form or a report in `cases.py`;
`case_surface.py` builds what shows, `letter_surface.py` is the letters'
layer over it) is one item in all of this: the preprocessor takes its
parts' rows and mail out of every list and the ranking
(`case_surface.without`, `apply_briefing`), adds `letter_cases` and
`work_cases` with one code-built line per case at its keep level (a new
message from the other side on one of its threads ends the line), and
ranks a case due within two days into `today_top` (ref `letter:<id>` or
`case:<id>`). The remote lane gives each case a `C` ref that only the
do-list or the flexes may take, prints code's line wherever it goes (the
date banner when its next date is within three days, else one list of
cases headed by the kind's words or "Work you owe"), and the pre-send
review refuses to drop it or rewrite its line while a part is open. A
room places a case only by its rows' project links and names it by its
kind and counterpart. The bot's router tick (`_post_letter_cards`) posts
a new case's one decision and one block per open case in the owner's DM,
and posts the block again on a loud rung of the kind's date ladder or a
new message after the block; a press goes to `letters_work.answer` for a
letter, to `case_surface.answer` (the store's own verbs, and one EA turn
for a draft or a decline written for the owner's Send) for every other
kind, and no case card mints or carries a confirmation token, since none
sends anything. A delivery notice that matches no part for sure is a
"Which one was it?" card; nothing is marked delivered before the answer. Items the
remote model cannot handle go to a queue the bot drains each tick
(`_remote_escalation_tick`): the pending hand-offs (up to two, the rest
next tick) share one EA topic and one Claude session, which reads each
item's thread and reports one numbered line per item, under a turn limit
of 600 s per item up to 1200 s. With `audits` at `remote`,
`remote_audit.py` writes the Sunday audit the same way from the ledger,
the briefing JSON and the closure numbers, and queues its hand-offs to
that tick; off, or on any failure, the Claude lane runs.

Two further values close the remaining reads. With the mail switch at
`sealed`, the mediator's `release_filter` passes every lane's
`get-message`, `get-conversation`, `search-mail` and `list-mail` output
through `mail_privacy.seal_output`: each message's text becomes the
remote model's record, a message it has not read is extracted inside the
mediator within a budget, and any failure refuses the read. The record
lists the message's attachments with `inline` and `image` flags, inline
images included (Graph's `hasAttachments` counts none of those), so a
lane knows a picture is there; `describe-attachment` reads it as text and
never hands a sealed lane the picture itself. The record is made from a
message's new text, so a fact it leaves out (what a forward carried, a
detail past the summary) is one question away: `mail_actions.py ask`
(mail_ask.py) has the local model read the whole text owner-side and
hands the lane its answer alone, in the thread's keep-level terms. At the end of
each `mail_privacy.py tick`, `sync_briefs` composes a `thread_brief` for
every open ledger row with a conversation id (one line per message, the
user's own replies extracted too, the latest ask, deadline, offered
times and people) and writes it into the row's metadata through
`ledger.set_metadata`, so a room reads `ledger.py get` and needs no mail
read; the briefing's hand-offs carry the same brief in the prompt. The
same step, and each preprocess run, writes the level the privacy rules give
each row on it, open or closed (`sync_levels`, docs/llm-lanes.md), for the
lanes that cannot read the rules. A
thread is fetched again when mail arrives in it or when the user sends in
it (the tick keeps `sent_threads`, his latest send per conversation, from
Sent Items). For the keep levels and for `sent_threads`, a message is his
own when the mailbox shows that he sent it (`own_mail.sent_by_user`;
docs/remote-llm.md, "Mail the user sent"). The record of the user's own message
keeps what he asked the recipients (`asked_of_them`, `awaits_reply`);
when the thread ends on such a message the brief carries
`waiting_on_reply`, and for `ledger.WAITING_DAYS` the row stays off the
ranked queue and the do-list and sits on the post's "Waiting on replies"
line. After that it returns tagged "no answer to your question since". With
the scheduling switch at `enforce`, `handle_message_async` calls
`_remote_scheduling_live` for a scheduling-channel or proactive turn
before it would spawn Claude: `sched_agent.run_live` runs the agent with
its writes real (drafts, holds and decisions as the resident under the
turn's run id; staged events written to the resident's state with the
thread's routing keys; a poll fill refused), and the handler's own
post-run steps surface the Send and Create buttons as for Claude. A turn
that wrote nothing and has no reply hands the turn to Claude; one that
wrote something and stopped gets a code-written reply. Every turn that
ran a write passes the Claude backstop first (`sched_agent.backstop_review`):
it reads the owner's standing word on every thread and item the writes
touched, and a write code refused or that failed (`NOT_WRITTEN`) as not
made. On a withhold the drafts the turn made are deleted, and a draft it
revised gets back its text from before the turn (kept owner-side before
the revision, `draft_events.keep_before`; put back by
`graph_actions` or `gmail_client restore-draft`; a Gmail draft gets its
whole message back) with its Send card drawn again from that
text, or, when that text was not kept, its card retired with a plain
line (`_settle_withheld_revisions`, on the agent's, the pipeline's and
the on-prem arm's turns alike). Full design,
measures and pass levels: `docs/remote-llm.md`; the state of play and
worked examples: `docs/llm-lanes.md`.

One owner-private table sits over the switches: the routing table
(`model_routing.py`, `docs/llm-lanes.md` 1.1). It gives each task
(`mail`, `tagging`, `drafting`, `digests`, `briefing`, `audit`,
`scheduling`, `chat`, `review`) `local`, `hosted` or `auto` (the switch
decides, every task's default but `review`), and each lane asks it where
it reads its switch: `remote_llm.mode` for the mail and scheduling
parts, `local_for` in the writer, the digests, the briefings, the audit
and the tagger, and `model_tiers.resolve` for the chat and scheduling
lanes, where a topic's own tag, pin or name still outranks it. Two
floors sit under it: `review` is hosted only, and `mail` and `tagging`
take `hosted` only while the keep list is empty. The table is
`<private_dir>/routing.json`, written by the web chat's Settings screen
(`/api/settings/routing`) and `model_routing.py set`; owner processes
never read the `routing` block in `ea-config.json`. Which hosted model a
task runs on is one switch, `hosted_default` (Claude or Codex), with
per-task overrides over it (`model_routing.py set-hosted`). The
Settings screen opens on that switch alone and keeps the rest under
Advanced; a pick there saves the switch and nothing else
(`model_routing.simple_view`, `hosted_ready`). The hosted
models are one registry (`ea_config.HOSTED_MODELS`), and the policy code
asks `model_routing` by class (`is_hosted`, `is_local`, `is_base`,
`for_model`) instead of naming a model (docs/model-routing.md). Presets
keep whole tables under a name (`model_routing.py preset`), and while
`local_chat_ready` is false the chat floor keeps chat and scheduling turns
off the owner's own model (`model_tiers.resolve` carries
`floor: "local_chat"`).

Neither cutover is set blind. `mail = ghost` and `scheduling = shadow`
open a dated week (`ghost_week.py`) in which every lane's mail read is
sealed on the side and recorded, every scheduling turn is shadowed, and
a daily judge grades both against what the turn did; the week ends in
GO, NO-GO or NOT ENOUGH DATA per part, and `remote_llm.py set` refuses
`mail sealed` and `scheduling enforce` without a GO. `ghost_backtest.py`
runs the same judge on past exchanges from the EA's transcripts.

## One item: the registry in shadow

An item is one obligation: the ledger rows the owner would settle as one
thing, with the work case, the waiting cards and the conversations that
name them. It is a view over the ledger, not a store of its own
(`preprocessor/item_registry.py`). One function gives its key, first
match wins: `case:<case id>` when the row or its mail thread belongs to
an open work case, else `conv:<conversation id>` when the row has a mail
thread (a Gmail thread id likewise), else `row:<ledger id>`. A row merged
into another (`item_merges`) is followed to its primary first. Two asks
on one thread are one item: a lead row decides its state, the others are
its parts. A draft resolves through the rows its journal records name
(`draft_events`), a card through its values (`web_requests._keys`), a
chat conversation through the rows and threads it names; one that names
two items attaches to none. Each item has one state in code (done, looks
done, held, later, waiting, confirm, working, needs you; held wins over
confirm) and one next step.

No surface reads the registry yet. With `"registry": "shadow"` in the web
block's `home` (owner-private `chat.json`; `"off"`, the default, runs
nothing), Home's tick builds the items at most every five minutes and
compares them with the lists it built: an item in two places, a held
item whose card still shows (`held_card_left`), a ref that moved, a state
Home places elsewhere, a line that names no item, a draft with no row
behind it, an item that needs the owner and shows nowhere. Each goes once
a day, codes and keys only (row ids hashed), to
`<private dir>/item-registry/disagreements.jsonl`; `item_registry.py
report --days N` counts them. A failure in it is logged and never stops
the tick.

The key rule has one spelling, `item_registry.key_of`, which the work
record's `item_work.item_key` calls, and `item_registry.primary` follows a
merge. With the work record on, the tick also records what Home lists
(`item_registry.shown_changes`; The work record, below).

## Parts inside one item: the tree in shadow

The planned shape gives an item parts, one level deep: a request, and
under it each thing owed for it (#381). Before any column or row changes,
`preprocessor/item_tree.py` derives, read-only, the tree that shape would
hold today. `derive(snap)` reads the registry's snapshot: a work case is
one item, its request row becoming the item itself (else an item named
for the case), its other rows its parts; a mail thread with two or more
open rows outside any case gets an item made by code
(`item-<thread id's last 12 characters>`), whichever row came first, and
each row keeps its id as a part; a merge (`item_merges`) is the same
thing twice and joins nothing; every other open row stands alone.
`compare` logs where that differs from the registry: `split`, `join`,
`case_no_row`, `part_other_thread`, `thread_case_mix`, `orphan_part`,
`merge_pair`.

A second output measures placement across threads, by the rules a study
of a real ledger found safe (#381), with no word lists. For each open row
that stands alone, code would attach it on its own to the item with a
part on its thread (`thread`), to a row on its thread closed in the last
30 days (`renew`), or to a row open or closed in the last 120 days that
shares a reference identifier (`ref`, `project_store.ENTITY_RE`). Else it
would only offer at most three items: `r2`, the same counterpart, text
similarity 0.3 or more, within 45 days, both open at once; or
`r3` (at most two, only when r2 finds none), the same project, within 14
days, similarity 0.2 or more. Similarity is a TF-IDF cosine over
character 3- to 5-grams with names taken out. The stream veto removes a
pair whose two rows each have three or more near-identical rows (digits
masked) from their sender on other threads and that share no identifier
(`veto` lines count it). A row attaches to its one best item; two items
are never put together through it. `form` lines count the items the
attaches would make.

The same counterpart is decided by person where it can be: in an owner
process, once the people store and the rows' links exist
(`people.counterparts`), a row's people are those on its asker, about,
owed_to and waiting_on links, merges followed, an office or a system only
through `about`, never the owner. When both rows have people, a shared
person decides and name tokens leave the test; when either has none, the
test is the one before the store: the address, a person-name token from
the data's own name fields, or a rare participant of the thread record. An
r2 line decided by person carries `basis` (`person` when the name tokens
agree, `person_only` when only the people store finds the counterpart);
`apart` lines count the pairs the tokens would have matched that the
people store keeps apart. `item_tree.py report` counts r2 by basis, so a
week of the shadow shows what the store changes.

It runs from Home's tick beside the registry's shadow, under the same
`home.registry` "shadow" setting and at most every five minutes, on a
thread of its own when Home runs in the background, inside a guard: a
failure is logged and never stops the tick. The placement pass reads the
ledger once, read-only, and only when the ledger, the day or the tree
changed. Lines go once per code, rule and key pair a day to
`<private dir>/item-tree/shadow.jsonl`: codes, rules, keys hashed (`row:#`,
`item:#` and 12 hex characters) and counts, never a title, a name or a
line of text. `item_tree.py report --days N` counts the lines by code and
by rule; `item_tree.py plan` prints the census a backfill would produce
(items, parts, request rows, shared threads, repeats), counts only, and a
line on the database's parts column below. Both run only as the owner.

**The parts column.** A ledger row may name its
item in `parent_id`; an item is a row of type `item`, every trait off, so
no rule keyed on a type set reaches one. Only code writes either
(below, the backfill of work cases): `ledger.lodge` and `ledger.patch` take a part's item by their
own `parent_id` argument and a type `item` only with `item_type`; the
command line refuses `add --type item`, `--set type=item`, a change of an
item's type and `--set parent_id`, and `ledger.py types` lists `item`
apart, under `code_types`. A move is in the update event's `changed`, old
and new, whole. SQLite triggers hold the shape for every writer of the
file, a direct `sqlite3` write included: a part's item exists, is
top-level, is an item and has the part's source; a row is never its own
item and an item is never a part; a row that holds parts never becomes a
part; an item that holds parts keeps its type, id and source and is never
deleted. The column, its index (`idx_ledger_parent`) and the triggers
are migrations: every open of the ledger (`ledger.migrate`) adds whatever
is missing and puts back an index or trigger whose text is not its
definition, in one short transaction that a failure rolls back whole,
leaving the ledger as it was and usable; the sentinel runs the same step
every ten minutes (`ledger_parts`) and reports a failure to the health
channel once. `ledger.is_item`, `parent_of` and `parts_of` read it (a key
lookup and the index). The resident can still change the file; until the
database leaves its reach (#381), a guard it drops is back at the next
open, and `item_tree.py plan` counts any row that breaks the shape.

**Roll-up.** An item takes no evidence of its own (`closure.settle`'s item
branch refuses a reply, an archive, a calendar match, a lapse or a
model's reading, as a close and as a proposal). `ledger.roll_up`, called
from `ledger.status_changed` after a part's own events, closes it when its
last open part closes (`parts_done`, or `parts_declined` when every part
was declined), reopens it when a part is reopened (`part_reopened`),
renews it when a part is renewed or a new open part joins, and closes it
(`item_emptied`) when its last part is taken out. These signals are
structural: decisive, never the owner's word, never moved by the hill
climb, left out of the close labels and the work record's acts. The
owner's word on the whole item closes every open part first (each close
names the item, `with_item`), then the item; a model lane's close of an
item with two or more open parts needs `ledger.py close --all-parts`, and
is otherwise refused with the parts' titles (a `refuse` event). Not done
on an item its own close ended reopens those parts with it; on an item
whose parts closed one by one, `update --status open` answers with the
closed parts and asks which.

**Work cases onto rows (phase A: the case store stays the writer).**
`item_tree.py backfill --cases-only`, the owner's step, mirrors each work
case onto rows through `preprocessor/case_tree.py`, one transaction per
case: the request row becomes the case's item (its id, thread, events,
hold and project links kept; `work` names the case and the type it had),
a case with no request row gets an item whose id is the case's, and each
part's row goes under it with `part` naming the case part. Every attach is
an event with the old and the new item; `--dry-run` prints counts and
hashed ids only; `verify` checks the rows against the store and the
readers, and the tree's shape straight from the tables (every part of a
case under one top-level item), and fails when any source it checks
could not be read (`case_surface.load_cases(errors=...)` says so to a
caller that asks); `unbackfill` turns it all back from the events; `metrics` counts
structure writes, roll-up closes and refusals by lane. From the backfill
on, each case write in `cases.py` ends with one `case_tree.mirror` call
(dual-write), which never fails the case's write. A case's item follows
its case, not its parts: the case store closes it as it always closed the
case's own row, and roll-up leaves it alone. Nothing the owner sees
changes: a row's dict and the readers' own queries show a promoted row
with the type it had (`ledger.shown_type`, `SHOWN_TYPE_SQL`), and every
list leaves out an item made as a new row (`ledger.made_item`,
`MADE_ITEM_SQL`, in the shared source filter). Rows that share a mail
thread stay as they are until the surfaces move (the design's B3).

**A case keeps its own row.** The counterpart's first request is the
case's row (`case_ledger_id`) for good: a later request of theirs never
takes it over (`cases.second_request`). By what the store holds, it is a
new ask (a place the case lacks: a new part, the mail's row folded into
the case's row, a closed case row renewed), a repeat (nothing new, on the
same thread or with the same subject: folded), or, where code cannot
tell, a row of its own with a proposal to put the two together that the
owner confirms. A case event `request` says which. `item_tree.py verify`
counts cases an earlier takeover left with a closed case row and an open
request row (`cases.taken_over`); `cases.py repair-request-rows
[--dry-run]`, the owner's step, gives each its first open request row
back, and the mirrored rows follow.

## Item context: what Tacitus knows about an item

What Tacitus knows about one obligation (the owner's earlier word on its
thread, the thread's record, its people, its project) reaches each lane by
its own path today: copied into a new row's notes and metadata by some
creation paths, read live by others, packed again by the briefing, the
pre-send review, the deeper briefing, the Draft turn and a chat turn.
`preprocessor/item_context.py` is the one owner-side module every lane is
to read instead. It reads and never writes the ledger. Every pack that
carries the owner's word reads it there (below); the other parts move
onto it one lane per pull request, against the golden pins in
`tests/test_context_packs.py`, which record what each pack carries of
the owner's word.

**Parts.** `for_item(thing, purpose=, reader=)` returns a `Context`:
the item's key (from `item_registry`; `item_registry.members` says which
rows and threads a key covers, so the module joins nothing of its own),
its keep level (`keep_gate.levels`, the strictest of its rows, failing
closed) and typed parts, each with its source, the time its source last
changed, the keep level its content needs, whose words it holds
(`owner`, `mail`, `assistant`, `code`), a version hash and its size. Built
from what exists today: `identity` (key, rows, lead row, case, state, next
step), `row`, `owner_word`, `thread` (the row's copy of the local model's
record; the record store itself is not read yet), `project` (explicit
links only) and `people` (the sender and the record's people; in an owner
process, once the people store and the rows' links exist, also the item's
people by role from `item_people`, through `people.people_part`: a role,
an opaque and stable person reference, the person's name and kind, the
row, never an address; a hosted reader gets the role and the reference at
every level, the name and kind from `facts` up, and nothing of anyone's
tone) and, when a caller asks for it, `calendar` (below). Each part
lists what it does not yet cover; the parts not built (`mail_text`,
`history`, `work`, `outcomes`, `rules`, `conversation`, `digest`) are
listed as missing. Rows come through `ledger.records`, the
ledger's read function (rows by id, every row on the threads named, their
transitions, the rows whose events name an item, as of a time), which the
pre-send review's `read_ledger` now calls.

**Meetings with the item's people** (the `calendar` part,
`preprocessor/calendar_people.py`). A turn never picks a date range to
find a meeting: the part reads every calendar the owner has (Outlook
through Graph, each Google account's own calendar) once for a whole call,
from 90 days back to the `calendar.days_ahead` setting ahead (90 days by
default), and matches the item's people (its links
in the roles asker, owed_to, waiting_on and about, not everyone copied;
the lead row's sender when no link names the asker) by the event's
attendees and organizer against every address of the whole person in the
people store, merges followed. A name in an event's title is no identity:
an event with no one but the owner on it whose title holds every word of
one of the person's full names is a `possible` match, never a certain
one; cancelled events and the EA's own holds are no meetings. The part
holds the next three meetings and the last one, who of the item's people
is on each, the events the item's rows name (a meeting a row is tied to,
the thread's offer holds, a staged event), and what the lookup found:
`found`, `possible`, `none` (every calendar read), `unread` (a calendar
could not be read, never "none") or `no_people`. Times, event ids and
person references go to a hosted reader at every level; a title only
above Facts; a name from Facts up; an address never (a calendar is named
`outlook` or `google`). It is built only when asked (`for_items(...,
calendar=True)`), in an owner process: the chat item block (the Draft
turn and the desk ask), the Home note's block, the hand-off's block, a
kept item's Draft turn and Home note (through `calendar_block`, at the
item's level) and the deeper briefing's packet
(`meetings_with_its_people`). The plan, the pre-send review, the reply
queue, the thread states and the scheduling lanes do not read it yet. A block always says what the lookup found
and carries the fixed rule for it: with none, "ask him which meeting he
means, or tell him none was found; never guess a date, and never tie a
follow-up to a meeting". Over its budget a block drops the further
meetings first, then the last one.

How the part reads the calendars. The span is read in two parts kept in
the process: the days back (only for the last meeting), read again every
six hours in the background, and the days ahead from where the days back
end, kept five minutes. One read of a part runs at a time and every caller
that needs it waits on it. A prompt waits at most eight seconds for the
days ahead (a cold read of the whole span took about 13 seconds on one
install, the days ahead alone about 2 to 5). When they do not come in that
time (slow) or their read raises (failed), the prompt gets the last good
read up to three hours old, and the block says its age in the head ("as
read 20 minutes ago (a fresh read was slow)") and in the rule (give that
age with any date or time from it); with none that young, the block says
the read was slow, or failed, or which kind of calendar could not be read,
never a blanket line. The slow read goes on and fills the cache. The
rule for a read that gave nothing tells the model to say nothing about
the calendars unless the owner's words or the reply turn on a date or a
meeting. The bot reads both parts at its start and every 15 minutes
(`calendar_people.start_warm`), so a turn after a restart or a quiet spell
finds them read. The logger `calendar_people` (the bot's log and journal)
says a read slower than a prompt waits with its seconds, a prompt that
stopped waiting and what it got, each calendar not read by kind and the
error's type (never an address), a read that failed as a whole, and a
calendar read again. A calendar the days ahead did not read twice in a row
goes to the status light's "A calendar cannot be read"
(`calendar_reads.mark`): an Outlook or a Mac one only where the calendar
backend is that one, cleared by the next good read; a Google one, cleared by the
preprocess's next good read.

**A row tied to a meeting.** `ledger.py add|update --before-event <event
id> [--lead-days N] [--owner-named]` ties a row to a meeting: the
metadata `before_event` ({id, calendar, start, lead_days, why}), written
only through the named argument of `ledger.patch` and `ledger.lodge`
(never `--set`), after `calendar_people.check_tie` read the calendars
owner-side (the mediated `graph_actions.py check-tie` from a resident
process). It refuses a meeting that is not on a calendar within the
horizon, is over or cancelled, or is not with the row's people (a certain
match, or one of the thread's offer holds); a meeting the owner named in a
turn he started (`run_turn`'s proof) is tied with `--owner-named`. The
row's deadline is derived (`ledger.tie_due`: the meeting's day on his
clock less the lead), so Home, the briefing and the hold rule read it as
any deadline, and a hand-written `--deadline` on a tied row is refused
until `--before-event none` unties it. The calendar reconciler's tick
(every half hour) runs `calendar_people.follow`: a moved meeting moves
the row's date with one `update` event (`the meeting it is tied to
moved`); a meeting gone makes the row due that day with its hold ended
and the last action "The meeting it was tied to is gone. Ask the owner
what to do with it."; a calendar it cannot read changes nothing.

**The owner's local day.** A decision's `at` is the day on his clock
(`user_tz.local_day`), not the UTC date of its stamp: a tap at 18:35 on
Nov 30 reads "On Nov 30" in `word_line`, "decided this thread on
2026-11-30" in the Draft turn, the scan block and the Home note, and so
in the review, the deeper briefing, the Replies card, Home and the thread
states. The review's and the deeper briefing's close stamps are on his
clock to the minute (`user_tz.local_minute`).

**The owner's word** (`owner_word(keys, as_of=)`) is one definition. A
close of any row the item covers under `WORD_SIGNALS` (what he said in
chat, his Handled or No reply needed click, a standing rule of his, the
old dashboard's Done: the ledger's `OWNER_SIGNALS` and the review's own
set in one) is his word on the item. A newer word on the same row
replaces the older. A reopen of any row of the item, other than a renewal
on new mail, ends every earlier word on the item at once; a renewal
leaves it standing. No word ends with age: a "no reply" stands until the
item is reopened. A row closed before the event log existed has no close
event; its metadata stands in: `closed_by` naming one of those signals is
his word (source `before_log`), timed by its `at` (else the row's
`closed_at`), in his words only when `closed_by` kept his quote, else
what he did; whether it meant no reply is read from that quote and the
closing line it kept. `reopened_at`, or the row open again with no
`renewed_at`, ends it. A close the log records always wins over the
metadata, and a close whose metadata names no signal of his (most old
rows) is no word and blocks nothing: it cannot be told from a close by
code. `said` holds only text he wrote; `text` and
`provenance` say what describes the decision and whose words those are,
so code's words for his click and the assistant's last action are never
labelled his. A decision has room for a follow-up (`{ask, after}`) and a
source of `chat`, for the words he says about one item in chat; nothing
writes those yet. On a work case's key his word also holds the case's own
decision (`cases.accept` or `decline`, with his quote when he gave one).
The other three signal sets in the code
(`closure.USER_SIGNALS`, `closure_labels`, `home_screen.OWNER_SIGNALS`)
answer whether the owner's act closed a row, not what his word on the
item is, and stay as they are.

**Where the lanes read it.** `attach_words(items, lane=)` sets each
row's, candidate's or queue entry's `owner_said` to the live word on its
item (`words_for`: one registry pass and one ledger read for a batch),
and drops the key where he has none, so a row's copy (its metadata
`owner_said`, the line `carry_owner_decisions` puts first in its notes)
is never read; `own_notes` takes that line out of the notes a pack
shows. `word_line` is the one way a pack shows it: his own words in
quotes ("On Mar 4 the user said: ..."), else what he did in code's plain
words ("On Mar 5 the user marked this as needing no reply."); the
assistant's text on a decision it described follows, as the assistant's
note, only where `word_notes` (through `view`) lets the reader have it.
The plan and the reply queue (`remote_briefing.candidates`,
`backlog_candidates`), the hand-off (`_escalation`; `check_plan` drops a
no-reply item from it), the pre-send review (`item_record`, its
same-thread rows, and its code hold, which reads the one word with no day
limit: a no-reply word holds a draft at any age, any other closed word
until mail comes after it), the deeper briefing, the reply queue's CLI
(the Replies card, the Draft turn, the chat scan block), the chat
briefing extract, the nightly reconcile, Home's quick briefing and note,
the briefing file (`preprocess`, in the carried shape: his own words in
`said`, no note), the draft gate (`cron_refusal`), the scheduling
pipeline, its backstop and the proactive scheduler all read it so. A
proactive scheduler's turn runs under `proactive-<id>`
(`draft_gate.PROACTIVE_PREFIX`): the draft gate holds his earlier word
against its drafts (and no other rule), and its tick asks the one quiet
question with no model turn on a thread he said gets no reply. One
exception reads a copy: a copied decision on a row the item does not
cover (a conversation id that moved) is read from that row's own close
events and counted in the shadow log as `copy_fallback`. When the ledger
cannot be read, a lane keeps the word it carries, never with a copy's
text as his.

**The keep decision** is `view(part, level, reader, purpose)`, delegating
to `keep_gate`. His own model (`local`) and code see every part whole. A
hosted model in a lane that runs on its own (a scheduled run, a plugin,
the briefing, the reconcile, any turn with no typed message of his) gets
the fixed line for an item kept on the machine and each higher level as
`keep_gate` gives it today; his own words go at every level. A chat turn
the owner started reads every part at full, the keep list's mail too,
when the owner-private `chat_reads` setting is `full`:
`remote_llm.py init` writes that where no config file is yet, and never
adds it to a file that is there.
`chat_reads` `off`, which a missing key and a file that does not read
count as, keeps the stricter rule: such a turn reads kept mail as the mail gate gives a chat read
today (the local model's record at `local`). "A chat turn the owner
started" is proven, never claimed: `owner_turn(msg_id)` makes the proof
only in the owner's process and only while the bot keeps his typed
message for that turn (`owner_staged.holds`); a string, a hand-made proof
or a turn with no typed message gets the strict view. The same rule
(`reads`, with `run_turn` as the proof in any owner process: the mail
mediator's child checks the forwarded run id against the bot's live
registry) decides the mediator's mail reads, the bot's prefetch and inbox
presearch, the item blocks (`block`: the chat item and Home note, 3,000
characters; the hand-off, 4,000) and the resident's ledger reads
(`rows_for_reader`, asking the mediator through `turn_reads.py check`,
for `get`, `list`, `search`, `reply-queue`, `claims`, `proposals`,
`promoted` and `dump`). Rows and mail a lane on its own is handed in bulk
read through `rows_for_lane` (the open-claims audit's hosted verdict, the
scheduling backstop) and `briefing_view`: the preprocessor writes its
output file twice (`briefing_copy.py`), the whole data owner-private for
the owner's own readers (the local briefing lane, Home, the bot's
extract, the list digest) and the lanes' view into `state/`. A block's
Context says what it sent (`sent_parts`), and the turn's work record
keeps it; docs/remote-llm.md "Chat reads" has the table.

What the owner typed is decided in one place (`owner_words.py`): a tap's
fixed text (the Claude button, a status action, a Home step) holds no
typed words, and a pasted return block from the Claude app is his
instruction whose words are never his; the bot keeps only the words he
typed (`owner_staged.remember`, the registry's `owner_words`), so no
privacy rule, tier, rule raise, close on his word or letter decision is
confirmed on a tap's or a block's words. A turn that carries out a block
still counts as his for reading. A hand-off for the Claude app reads by
`handoff_reads`, not `chat_reads`, and the bot attaches its file only as
code's copy with a header on what it holds (`handoff_file.py`;
docs/remote-llm.md, "Files for the Claude app").

**The shadow.** With `"item_context": "shadow"` in the private
`remote-llm.json` (off by default; `remote_llm.py set item_context
shadow`), two lanes compare the owner's word their packs carry with
`owner_word`: the local briefing run's candidates (`plan`), and the rows
the web chat's thread-state rules read (`thread_state`, at most every
five minutes). Each difference goes once a day per lane, code and key to
`<private dir>/item-context/shadow.jsonl`, codes and hashed keys only:
`copy_missing` (his word live, none in the pack), `copy_only` (a word in
the pack, none live), `differs` (`what`: `decisions`, `provenance` or
`both`), and from any lane `copy_fallback` (above). Since the plan reads
the word live, its lane logs nothing but a fallback.
`item_context.py report --days N` counts them by lane and code.
A failure is one line on stderr; neither the run nor the engine waits on
it or changes.

**The copies audit.** `item_context.py audit-copies [--json]`, as the
owner, read-only, compares each open row's copy of his word (metadata
`owner_said`, the line in its notes) with the live read: (a) his word
live and no copy, (b) a copy and no word live, (c) both, with different
decisions; and how many copies give words that are not his as his.
Counts and hashed keys only.

**Thread states.** The web chat's thread-state call reads its items
through `for_conversations`, a section of its own beside the item packs:
what a conversation names (rows, mail conversations, the thread opened
for an item, the cards it links to), their keep level, the owner's word
and their state. Its messages go to a hosted model only when everything
it names is kept at `full` (`view` of the `conversation` part); one that
names nothing reads as `local` where the install keeps mail on its own
machine. Anything else goes to the owner's own model, or code sets its
state. His word reaches the call with its provenance, and code admits the
model's answer against it; the rules read it too (`conversation_stands`):
his Not done holds the item and puts the conversation aside until the hold
ends, and under his no-reply word an open reply row needs nothing.
`state_codes` logs where a conversation's state and its item's state
disagree, without changing which one wins (docs/webchat-state.md, "What
the model reads about items").

## The commute: work for a spoken conversation, and its work order

`preprocessor/commute.py` and `commute_order.py` (docs/webchat.md, "The
commute"). Three steps, each code's:

1. The pick, once a workday morning from Home's tick behind the web
   block's `home.commute` (`off` | `shadow` | `on`; `off` while Claude is
   not set up here, `Home.commute_mode`). `live_snap` reads the
   item registry's items with their states and steps, their keep levels,
   his word, each letter's status (letters_work.status), each reply's
   stored deeper briefing ("What Tacitus does not know"), his Later and
   Not done acts from `ledger_events` (item_work.act_of), the showings he
   left from the work record's outcomes, the projects (next action,
   decisions, linked rows) and his marks. `candidates` applies the hard
   filters and the kinds' tests, by structure alone; `pick` fills one
   kind per batch to the commute's minutes and scores it work done x
   urgency x a learned weight per kind (`learned_weights`, written as
   `learned` settings, never over his own). Shadow writes hashed keys to
   `<private dir>/commute/shadow.jsonl`; `on` keeps the day's batches in
   the owner-private `<private dir>/commute/record.json` with labels (L1,
   L2), keys, levels and a random code per commute.
2. The text (`brief`): plain text rendered by code within
   `TEXT_CHARS` (4,000) for a paste into the Claude app and a voice talk:
   the rules for Claude, the work order's shape, then the items, each
   from `item_context.for_item` with the `commute` purpose, which is a
   hosted reader on its own, and whose PURPOSES entry names the
   owner-side `handoff_reads` (`item_context.purpose_full`: at `full`
   every part reads at full). Per item it takes the thread record's ask,
   the sender's name, the offered choices, the deeper briefing's
   unknowns, a case's places, notes and questions, never a mail's text, a
   link, a path or a draft's words. A `plan` or `put_off` item also
   carries its background (`BACKGROUND`, seven levels): the row's notes
   (`item_context.own_notes`, through `_plain`) and its project from the
   snapshot (`_project_lines`: summary, people, the decisions `_decided`
   ranks, the other open items). It sheds the background a level at a
   time, then optional lines, then the last items. A `plan` item that is
   `plan_readable` carries a reading in place of the notes and the
   decisions: `make_plan_reading` asks the owner's local model (purpose
   `commute-plan-reading`, `PLAN_SCHEMA`) from `_plan_input` (the row,
   the files its notes name that doc_text may read, the project and its
   journal through `_journal`); `ensure_readings` keeps it in the record
   by item key, version and day, beside the documents' readings. With
   the `commute.texts` setting at 2, `brief` bounds the items alone and
   its manifest's `cut` splits the text (`texts_of`); `prepare` stores
   two files (`file`, `file2`) and `card` gives the second as `next`.
   A `talk_through` item (a review with a document) carries a reading
   instead: `make_reading` asks the owner's local model (remote_llm,
   purpose `commute-reading`) on this machine, from item_context's
   `mail_text` part for the local reader, which the owner's own read
   fills (`commute.read_thread`: graph_actions get-conversation or the
   Gmail thread, quotes cut, attached documents downloaded to the
   owner-private commute folder, read whole through doc_text and
   removed), and keeps it in the record by item and version
   (`ensure_readings`, from `ready` and the shell, never from a tap); it
   goes into the text only where the item's view is full (`readable`).
   `prepare` puts the text in the web store (`store.add_file`) under a
   random `owner-commute-` id, never in the resident's space; `GET
   /api/files/{id}` serves an `owner-` file only to a request that may
   act on a card, and the card's Copy for Claude fetches it and writes it
   to the clipboard inside the tap. The record keeps its manifest (per
   item the level, views, reading, what was left out) and each item's
   `version` (its state, step, words, dates, documents, case and letter,
   per row its status, last change and newest inbound mail, and a
   document's reading once made). `ready`, from Home's tick with the
   switch `on`, makes each choice's readings and then its text right
   after the pick, so a tap copies at once, and checks the texts every
   `commute.check_minutes` until he copies one: first `stamps`, one
   read-only read by key of each text's rows, cases and projects (the
   `targets` its items rest on); only a moved stamp, or a document still
   waiting for its reading, reads the snapshot, where a changed version
   makes the text again, the stale one first out of the web store
   (`WebStore.remove_file`), and an item no longer its choice's work
   leaves it. The stamp kept is the one read before that snapshot. His
   marks are for one commute: `act` start clears those of the items it
   sent, and the pick (`settle_marks`) those whose item closed or is no
   longer commute work. A tap with no text ready prepares it then, from
   the readings already made. `sweep` takes every text out of the web
   store once its window closes. `card` is the Home card, ready to draw,
   in Home's payload (`home_screen.commute_card` places it: a normal day,
   before his work day ended).
3. The order (`commute_order`): the bot hands a pasted message that holds
   a commute's block (a `TACITUS RETURN` line, then `commute: <id>  code:
   <code>`) to `receive` before any turn; no model reads it. `parse` reads
   the fixed shape (per item DECISION, WHY, DO and its kind's lists; an
   order in the earlier shape too, and one that holds only some items),
   `check` joins it to its commute (id, code, state, age),
   `plan` splits each item into a turn (letter draft, reply draft, a case's
   yes or answers, pass on), code's own writes (to-dos through
   `ledger.lodge`, the project's next action and decisions, waiting until
   a date) and what waits for his tap (a close proposal through
   `closure.propose`, never promoted; a case's own No). The item turns run
   in each item's own conversation (the bot's `_item_conversation`), on a
   prompt that starts with `TURN_HEAD` and quotes the order's lines as
   data, his DECISION as the writer's SAY and his WHY as its KNOW. The
   bot keeps each as a work order's run with no words of his
   (`_TURN_WORDS`, the registry's `work_order`; `order_run` reads it), so
   the letter verbs record its answers as the order's and refuse an
   approval or a decline on its words (turn_reads.py said). When the
   last turn ends (`turn_ended`, or `sweep` after three hours), one
   summary goes where the order was pasted.

The work record (item_work, when on) keeps the pick (`commute_pick`), the
text (`commute_brief`, its text as input) and the order (a `verdict` per
line, its text as output): the pairs for tuning the owner's own model.

## People: the shadow

Today a person is one mail address, and what is known about a person is
spread over the ledger's senders, the project store's people table, the
style store, the case store and the owner-private mail records and engaged
list. `preprocessor/people.py` is the first step of the people store, the
second core store beside the ledger: it reads all of them, builds the
identity graph, and counts it. It writes no source, changes no prompt and
shows the owner nothing. Owner process only: `read_sources`, `census` and
`directory_probe` raise `NotOwner` (plain words) in any other process, and
the CLI refuses.

**Identifiers.** `ident("mail", value)` lowercases, trims spaces and angle
brackets, and accepts only what privacy_rules' address pattern accepts;
`ident("teams", value)` takes a directory object id (a GUID, bare or as
`8:orgid:<guid>`). A name is never a key (`ident("name", ...)` raises): name
forms are attributes, compared only through `privacy_rules.name_key`.

**Sources** (`read_sources(owner=True)`), each behind its own guard, so a
missing one is `missing` and a failing one `failed` (one stderr line, no
content): the ledger's senders, the thread briefs' senders and record names,
the people table and its aliases, `project_people`, `project_messages`, the
case counterparts and their aliases, the style store; and, owner-side, the
owner's addresses (`institution.owner_addresses`, read once), the
engaged list, the mail records (sender, sender's name and participants;
streamed, no other field kept) and the Teams read in the briefing data.
Every SQLite source opens read-only (`ledger.guarded_connect`, `query_only`).

**The graph** (`graph`). Code links on proof only: the same identifier after
normalizing (P1), one object that carries a Teams id and an address (P2), and
the owner's own addresses as one `self` person. Everything else is a
proposal between two whole persons: the same full name on two persons with
an address (C1), the same local part on two hosts of one registrable domain
(C2, `outbound_review.registrable`), an address a lane wrote as an alias
(C3), a Teams name equal to the name of exactly one person with an address
(C5). Never, not even a proposal: a one-word name, the same local part at
unrelated domains (both counted), or a chain: a proposal joins two persons
its own rule joins. A person is `service` (an office or a system) by
structure: every identifier is an address with a role-shaped local part
(its first word is one of the office and system words the people census in
issue #405 counted, or the same local part recurs at three or more unrelated
domains) and no name form of it is a full name. No other word list is used.

**The census.** `people.py census [--json]`: counts only, never a name, an
address or a hash. Sources read or skipped, distinct identifiers by source,
what the exact rules collapse, links, people (with two or more identifiers,
services, self), proposals by rule, the people if every proposal were
confirmed, what is never proposed, names in the records that reach one
person, several or none, and the core rows whose sender has a person today
(the people table) and after (the graph).

**The shadow.** With `"people": "shadow"` in the private `remote-llm.json`
(off by default; `remote_llm.py set people shadow`), the local briefing run
starts `people.py shadow` next to the item context shadow (never on a dry
run), in a process of its own, so the post never waits for it. At most
once a day, and within 30 seconds of reading, it appends to
`<private dir>/people/shadow.jsonl` salted hashes (salt in `.salt` there,
0600) and counts only, once per code and key a day: `would_link:<rule>`,
`would_propose:<rule>`, `new_ident`, `proposal_gone:<rule>`,
`link_gone:<rule>` (against the last run's hashed sets in
`shadow-state.json`), `baseline` on the first run, `sources_changed` when
other sources were read than last time (a failed source counts as unread;
nothing is compared), `incomplete` when the reads ran out of time, and one
`census` line with the day's counts; a run that fails writes one `failed`
line (the error's kind). Once the store exists (below), the same run also
says how it differs from the fresh graph: `store_new_ident` for an
identifier the next build adds, `store_new_proposal:<rule>` for a question
it has not recorded (keyed as that question's `would_propose` line), and
one `store` line of counts; `store_unread` when it could not be read.
`people.py report --days N` reads them. The post and the run record never
change; a failure to start it is one line on stderr.

**Directory reads.** `people.py directory-probe [--json]`, as the owner,
says which directory reads the current Microsoft sign-in would allow: a
user by object id (proof that joins Teams and mail), a user's company,
department, job title and manager, chat members, the owner's frequent
people and contacts. It reads the scopes the cached Graph tokens were
granted (the token cache's `target`, through `graph_scopes.py`; no token is
decoded or sent), else the `GRAPH_SCOPES` setting, and makes no network
call. Where no read gives proof, the store will ask the owner instead.

**Organizations and roles** are not filled. The module names the words the
store uses, after the W3C Organization Ontology (the owner's choice):
`Organization`, `OrganizationalUnit`, `Role`, `Post`, `Membership` (member,
organization, role, `member_during`) and `ReportsTo`, with the Microsoft
Graph and SCIM fields a directory read would fill (`companyName`,
`department`, `jobTitle`, `manager`) mapped onto them in a comment. `level`
is not an ORG term: an attribute of a role or a post that only the owner or
a directory read sets, which policy will key on. The store creates their
tables empty (below).

## People: the store

`people.sqlite` in `<private dir>/people/` (the folder 0700, the file
0600), the second core store beside the ledger. It gives every sender a
stable person id. It changes no surface and no prompt, and nothing reads it
to make a decision yet.

**Who opens it.** Only an owner process, through `people.py`: the folder
and the file pass the same checks as every owner-private store (this
user's own, not a link, not writable by another, outside every resident
tree; the file single-linked; modes set 0700 and 0600 on each write).
Any other process gets `NotOwner` in plain words from every function, the
lookups included, and nothing is created. A filtered view for the resident
is a later step; until then the resident has no read of the store.

**Tables.** `persons` (an opaque `p_` id that is never reused; `kind`
person, service or self, and who set it; `name_only` for a person known
only by name; `merged_into`; created and updated), `identifiers` (the
normalized `mail:` or `teams:` identifier is the key, so one person each;
the person, the source and time it was first seen, and who asserted it:
owner, directory, header, assistant, model or code; a later header raises
a lane's word, nothing lowers it), `names` (name forms with their
`name_key`, the identifier they came with, source and src; never a key),
`facts` (a field and value with who wrote it and when; nothing writes it
yet), `proposals` (one row per pair of persons: the first rule and every
rule that found it, first seen, `open`, `confirmed` or `rejected`, and
`asked_at`, `answered_at`, `answered_by`), `vetoes` (a pair the owner
called two people), `events` (append-only by trigger: create, link, src,
kind, propose, ask, merge, unmerge, veto, each with its actor), and the
ORG tables `org_organizations`, `org_units`, `org_roles`, `org_posts`,
`org_memberships`, `org_reports_to`, empty, with a `level` on a role or a
post that only `owner` or `directory` may set (a check in the schema).

**The build.** `people.py build [--dry-run] [--json]`, as the owner,
reads the sources (`read_sources`), builds the graph, and writes one
person per graph person: the owner's own addresses as the one `self`
person first, then every other. Links come by proof only: the same
identifier after normalizing (P1), one object with a Teams id and an
address (P2), the owner's own addresses. When a proof joins identifiers
that are already two persons, code merges them (the actor `code:build`),
unless the owner called that pair two people. Every question the graph
makes (C1, C2, C3, C5) is recorded `open` and never applied; a pair that
is already one person, vetoed, or asked before in any state is not asked
again. C4 (a name-only person's full name equal to a name of exactly one
person with an address) is the store's own question. One transaction per
batch of 500, so a build stopped between batches leaves each batch before
it whole and the next build finishes the work; a second build changes
nothing; a later one adds identifiers, names and questions and never drops
a person. One build runs at a time (`.build.lock` there). `--dry-run` runs
the same writes on a copy in memory (the store, when there is one, is
opened read-only) and prints the same counts. The output is counts only:
people, identifiers by rule, name forms, merges by proof, questions by
rule, and what the store holds after.

**The nightly refresh** is the owner's own crontab line (the install adds
none):
`50 2 * * *  python3 /opt/ea-system/preprocessor/people.py build >> $HOME/.ea-private/logs/people-build.log 2>&1`.

**Merge and its undo.** A merge points one person at another
(`merged_into`) and moves no identifier, so `unmerge(merge event)` clears
one field, writes `unmerge` and vetoes the pair. `merge`, `confirm`
(the owner's "Same person": a merge naming the question), `reject`
("Different people": the question rejected and the pair vetoed) and
`unmerge` take `by="owner:..."` only; no command-line verb, mediated verb
or lane reaches them, and the card that asks is a later step. Each merge
event records what it would carry by the owner's decisions, read from his
policy files and never written to them: a keep crosses at once and only
downward (to the side with none, every identifier there); his engagement,
person rules, per-person autonomy and admissions restores cross to the
other side's addresses on his word, and a merge by proof lists them under
`waits_for_owner`. Policy still reads its own files.

**Lookups for later steps.** `person_for(kind, value)` (merges followed to
the end), `identifiers_of(person)`, `names_of(person)` (the owner's first,
then a directory's or a header's, a lane's, a model's) and
`kind_of(person)`, read-only, each one connection or the caller's.
`ensure_person(name_form=..., about=True)` gives the person an item is
about a record at once (owner decision 2): the name-only record of that
full name when one exists, else a new one, joined to a person with an
address only by a C4 question; a one-word name always makes a new record
and is never asked about.

**The pace of questions.** `next_proposal(now)` gives the one "Same
person?" question to show: at most one a day (the day of `now` in its own
zone) and five in any seven days, counted from the `ask` events that
`mark_asked` writes. A question asked today and not answered stays the
day's question. Otherwise the order is: never asked first; then the pairs
that touch the most open core rows by sender, so an answer first joins up
work that is still open; then the most rows in all; then the most rules
that agree; then the oldest. It returns ids and counts only.

**Forgetting a person** (owner decision 6) is not built; its place in the
module is marked. It will delete the person from this store and list the
policy entries that name them, and it does not rewrite the work record.

## People: the links to rows

Who a row involves is one table in the ledger database, `item_people`
(`ref`, `role`, `ident`, `person_id`, `src`, `at`, `by`; one line per row,
role and identifier), created by the ledger's migration list. It changes no
surface, and nothing reads it to make a decision: no keep, privacy, tier or
send check reads a row's people.

**What a line says.** `ref` is a ledger row: a plain row, an item or a
part. A link stays on the row it describes (the request row or item holds
asker and about; a part holds owed_to, waiting_on and copied), so nothing
moves when a row becomes a part. `role` is `asker` (the source message's
sender), `owed_to` (who receives the deliverable when that is not the
asker: a portal, a program, a journal's office), `waiting_on` (whom the
owner waits for), `copied` (the To and Cc besides the owner and the sender,
at most 20) or `about` (the person a request is about). `ident` is what the
source named and is never rewritten: `mail:<address>` or `teams:<id>`
(normalized by `people.ident`), `name:<as written>`, `pid:<person id>`.
`person_id` is the people store's person, filled only by an owner process.
`src` is where the link came from, best first: `owner`, `header`, `code`
(structure over the headers, as a waiting row's other side), `case`,
`record` (the local model's record named the role), `assistant` (a lane's
claim). `by` is the writer's actor.

**One writer.** `ledger.write_people(db, ref, add=..., remove=...)`, in the
caller's transaction. A new link is written as given; a link the row has
keeps its identifier and its writer, takes a better src (a header confirms
a lane's claim; nothing lowers one) and a person when it had none. Each
change is one `update` event on the row (the `ledger_events` shape), whose
evidence names each link by role, identifier kind and a hash, never an
address or a name; the backfill's events say `backfill`.

**The lodge step.** `people` in `ledger.LODGE_STEPS`, on every creation
path. It works out the links before the insert (`people.lodge_links`) and
folds them into the row's `add` event. Identity is code's: the local
model's record names a role (the letter's person and destinations, the
work's counterpart), and a name reaches a person with an address only when
the thread's own headers pair that name with exactly one address; any other
name for `about` makes a name-only person at once (owner decision 2,
`people.ensure_person`) and one for `owed_to` a name-only office or system
(`people.ensure_service`), each joined to someone only by the owner's
answer to a C4 question. The work's counterpart is owed only when the
headers do not pair it with the sender. In an owner process with a people
store, each link gets its person at once (an address first seen there
becomes a person of one identifier, `people.ensure_ident`; the store is
never created here), and the owner is never waited on or copied. What
each path has:

| Path | verb | What the step reads |
|---|---|---|
| intake's rows (`preprocess.update_ledger_from_analysis`) | intake | the sender and its name, the To and Cc (the owner's address and group lists left out), the record the item carries, and the owner's mail records of the message and its thread |
| `add_entry` (intake's scheduling and priority rows) | add_entry | the sender and its name, and the mail records |
| a work case's new row (`cases._new_row`) | case | the sender of the message the case read, and the mail records |
| a kept-mail row (`mail_privacy.sync_kept_rows`) | kept | the sender, and the mail records (participants, the letter and work fields) |
| the CLI's `add` (the lanes, the plugin helper) | add | `--from-email` as the asker and each `--person ROLE:WHO`, all the assistant's claim |

A row a new person's message reopens (`renew`) takes the same step
(`ledger.link_people`): the new asker and the message's copied people are
added, and the links the row has stay. The addresses the row named before
stay in its metadata (`earlier_senders`), and the keep check reads them with
the one it names now.

The first four and the reopen are owner processes, so their sender is a
`header` link. A resident process (a chat turn's `ledger.py add`) cannot
open the people store or the mail records: every link it writes is
`assistant` with no person, and a name it gives never reaches an existing
person.

**The owner's pass.** The nightly `people.py build` gives every link with no
person its person (`fill_links`), as lodge would have, and removes a
waiting or copied link that turns out to be the owner. `people.py
link-items [--dry-run | --apply]` is the backfill for rows that exist, a
dry run unless `--apply`: from the same structure (the sender of every row
that has one, header when a message is behind it; the thread's
participants and the record's roles where the mail records hold them; a
work case's counterpart and a letter part's destination), one transaction
per batch of 500 rows, each row's change one event marked `backfill`.
Idempotent; the dry run resolves people on a copy of the store in memory
and writes nothing; counts only.

**A lane's claim never outranks the headers.** It is kept with its
provenance. `people_of` marks a claimed asker other than the one the
headers give, and a claimed role for someone the headers or code already
give another role, as not standing.

**Readers** (owner process; read-only). `people.people_of(ref)`: the row's
links and its parts' (`ledger.parts_of`), and for a part its item's asker
and about, each with its whole person (merges followed) and `standing`.
`people.items_of(person, roles=None)`: the rows a whole person is on,
including links no pass has filled yet that carry one of their
identifiers. The item context's `people` part (`people.people_part`, below
"Item context"). The item tree's R2 (`people.counterparts`, below "Parts
inside one item").

## The work record: every model call, kept for good

`preprocessor/item_work.py` keeps what the models were asked, what they
answered, what code did with it and what the owner did next, so the owner's
own model can be scored and later tuned on his own work. It changes no
surface and is off by default (`"work_record": "on"` in the private
`remote-llm.json`; `remote_llm.py set work_record on`).

**Store.** `<private dir>/item-work/` (0700, files 0600), written only by
`item_work.py`: `YYYY-MM/records.jsonl`, one JSON line per record, appended
and never rewritten; `YYYY-MM/blobs/<sha256>`, each input and output once,
gzip, named by the hash of its scrubbed text (an identical prompt is stored
once a month); `index.sqlite`, derived (item key, task, month, offset,
record id, time) and caught up by each reader, so `rebuild-index` recreates
it from the months and it is never backed up or trusted. `close-month`
compresses a past month to `records.jsonl.gz`, writes `SHA256SUMS` and makes
the month read-only; `verify` checks it.

**Records.** Each carries `purpose` (work, tuning or evaluation: a frame's
word, then `EA_WORK_PURPOSE`, then the lane: `mail-tune*` is tuning,
`voice-eval*`, `ghost-*`, `draft-backtest` and pings are evaluation, a
briefing `--dry-run` is evaluation) and its items: the key (case, else
thread, else row: `item_work.item_key`, which is `item_registry.key_of`,
so the record and the registry keep one rule; Home's own records carry the
registry's key, merges followed), the member row ids and the thread, so a
later key change still resolves (a `conv:`, `row:` or `case:` key written
before stays valid, and `matches` finds it by its rows), and where the
caller knows them each item's keep level and the view it got (full,
summary, fixed line, none). A merged row keeps its own row id in the
record; the outcomes join follows `item_merges` to the primary for every
row it compares. Kinds: `call` (task, lane, model, local or hosted,
harness, settings, run id, tokens, latency, input and output hashes),
`decision` (a rail or a hard check, with its inputs), `verdict` (kept,
refused or rewritten, and why), `shown` (surface, section, rank; Home's
own also `change`, `since`, `ref`), `act` (the owner's choice on Home),
`outcome`, `edit` (the EA's draft as input and the owner's own text as
output: `card`, his edit in a Send card's Edit window; `sent`, a draft
against the email he sent, from the monthly style report), `tombstone`,
and `turn` (one tool-using run of a harness; below).

**What Home lists.** With the record on, each tick asks
`item_registry.shown_changes` what changed since the last look and writes
a `shown` record (surface `home`, section `left`, `held` or `done`, rank,
the item) only for a change: `new` (it appears), `moved` (another
section, `was` the old one), `rank` (three places or more from the rank
last recorded: one finished item above moves the rest one place, and
three changes the first screen of a phone), `day` (the first look of a
new day finds it still listed, so a long-listed item has a showing a day,
as a briefing post is one) and `gone` (off Home two looks in a row and a
minute or more after the first of them, so a choice hidden for its
30-second undo and undone records nothing, however close the looks). A look
where nothing changed builds no items. A look whose ledger read failed
records nothing. The last look is kept in Home's store (`work-shown`), so
a restart records nothing again. A key on two lines is recorded at its
first. Volume: Home lists about 10 to 30 items in Left for you, a few to
15 in Open, not now and up to 40 in So far today; a day brings about 15
to 30 appearances and as many leavings, 10 to 20 moves, a few dozen rank
moves after briefings and choices, and one `day` record per item still
listed: about 100 to 300 records a day, about 400 bytes each (under
50 MB a year before a month is compressed). `SHOWN_DAY_MAX` (1,500)
bounds a day; past it nothing more is written that day (`dropped` counts
it). It never stops or slows the tick: the guard is `_shadow`'s.

**The owner's choices on Home.** `home_items.Acts.act` records each
choice that went through (`act`: the choice, its act word, the item, the
time; a note, his words for a draft or an answer keep his words); a
choice that waits for its undo carries a hash of its undo token, and an
Undo records `undo` with the same hash. A link (`open`, `outlook`) is
recorded and never joined.

**Hooks**, each behind the switch, none of which changes what its caller
returns: `remote_llm.chat` (the local model's one call logger, so every
local lane), `hosted_text.run` and `hosted_text.call` (every tool-less
hosted call: the review, thread states, the reconcile, the scheduling
backstop, the deeper briefing, Codex tagging), `item_work.about` frames
that name the items in `remote_briefing.ask_plan` and `ask_backlog`,
`briefing_review.review_briefing` and `home_deeper.write_one`, `_work` and
`hosted_pass`, and `email_writer.write`; verdicts after `check_plan`, the
review's `check_verdicts` and hard checks, `check_answer` and the writer's
post-processing; the plan's draft rails as decisions; and each item a live
briefing post lists as `shown` (`remote_briefing.note_shown`); what Home
lists and the owner's choices there (above); the direct tool-less Claude
calls that bypass `hosted_text` (the tagger's own run, the ghost judge, the
backtest replay, the tuning reference) as `call`s. Every tool-using run is
a `turn` (below).

**Tool-using turns.** A `turn` is one run of a harness that uses tools: a
chat turn in any room, thread or DM (`_run_claude_streaming`, every run of
`handle_message_async`, the reply check's second pass included), a Replies
row's side session and a Home note's turn (their row or item named by an
`item_work.about` frame), the Codex arm's turn and its ghost
(`codex_turn.run_turn`), a cron or plugin lane on Claude
(`log_claude_cost.py`, given the lane's prompt in an owner-only temp file by
`run-agent.sh` and `run-plugin.sh`) or on Codex (`codex_harness.run_lane_live`
and its replays), the mail sample's run with tools, the arm backtest, and
the on-prem model's turns through the tool gateway (Claude Code is the
harness, so they come through the same runner; the gateway's own model
calls are `call`s as before). It is a kind of its own because one turn is
many model requests and tool runs: `replay` and the call statistics keep
their meaning. Its source is the event stream an owner process already
reads while the turn runs (Claude Code's stream-json, Codex's `--json`),
which the runner keeps (`item_work.Capture`, at most 16 MiB) and hands over
when the run ends (`turn_capture`). In the bot the hand-over is an
in-memory queue to the recorder thread (`start_turn_worker`), which writes
the spool at once; every other process writes the spool itself. A spool is
`<store>/pending/<id>.spool`, owner-only: one header line (the
dispatcher's facts: lane, room, model, effort, session id and whether it
was resumed or kept on disk, run id, purpose, items, exit; the prompt it
composed) and the raw event lines. A drainer records it and deletes it: the
bot's thread (on each hand-over and every 30 seconds), else `item_work.py
drain-turns` or the nightly job. One drainer runs at a time (a lock in
`pending/`); a spool already recorded is deleted without a second record
(a drain that stopped between the write and the delete); one that fails is
tried three times, then deleted with its place noted in `failures.jsonl`.
So a restart between a turn and its recording loses nothing written to
`pending/`; a turn handed over in the last milliseconds before the process
ended, before its spool was written, is lost to the record (the harness's
own session file still holds it; nothing reads it back), and a turn run
with the switch off is never recorded. With the switch off a drain records
nothing and deletes spools older than a day.

**What a turn record keeps.** The record (`item_work.record_turn`, an adapter per stream:
`ClaudeStreamAdapter`, `CodexJsonAdapter`) keeps: time, task, lane, room
kind, harness and its version, model (as dispatched and as reported),
effort, the session id, whether it was resumed, the turn's place among the
session's recorded turns (`turn-sessions.json`), run id, items, purpose,
tokens, cost and latency as the harness reports them, and the exit; `input`
is the prompt as code built it, cut into paragraph runs at boundaries
chosen by content (`prompt_chunks`) so a run of 2 KiB or more (the
operating text, guides, skills) is stored once a month by hash; `steering`
lists the texts the harness itself added, each stored once by hash: its
init line (tools, agents, skills, settings), the operating file a run in
the deployed tree loads (`CLAUDE.md` read from the owner's own code tree,
the same commit; its hash is its version), and from the resident's session
file the system prompt and tool list of each request shape the turn used
and the context the harness attached (`api-request-shape` and `attachment`
lines; Claude Code 2.1.322 writes them in print mode); `output` is the
transcript: each assistant message (text, thinking without its signature,
tool calls with their arguments), each tool result, subagent messages with
their parent call, and the result line, in order. A tool result of 4 KiB or
more is its own blob, stored once a month by hash; any text over 128 KiB
keeps its head, the sha256 of the whole and its true size (Claude Code
hands a model at most about 30,000 characters of a command's output and
25,000 tokens of a file, so nearly every result is kept whole; what is
lost is the tail of a longer one, which the model saw only from Codex's
full command output). `effects` is what the turn did, read from its tool
calls in code: each EA script and verb with the call's success, the drafts
made or changed (with the draft id from the result), ledger verbs that
write, cards staged (`pending-*.json`), files written, subagents and web
tools. The threads and rows its commands name (`--conversation-id`,
`--ledger-id`, a ledger verb's `--id`) join its items with `via: tool`, so
`forget` finds the turn by them; a turn's parts are listed in its `blobs`,
and forget removes them with any item the turn named.

**Untrusted reads.** The resident's session file is read with the resident's own access
(`resident_io.read_bytes`: a child as `ea-bot`, the final name never
followed, only a single-linked regular file), so a link planted there can
hand the owner nothing the resident could not read; its path is built only
from a session id that is a UUID and the working directory with every
other character a `-`; a file over 8 MiB is not used; it is parsed as JSON
lines and nothing else, a torn last line is left out, and the turn is found
by the uuids its stream carried, so a file replaced under the name gives no
steering, never another turn's. A spool is read back the same way an owner
file is (`read_spool`: not a link, this user's single-linked file in its
own directory, at most 48 MiB, unchanged while read, the shape it must
have). Nothing is written to the resident's space.

**Turns and privacy.** The scrubber runs on the prompt, the steering, every event and
the record line before a byte is hashed or stored. A tool call that reads a
secrets file (by name: `.env`, `secrets.*`, credentials, keys, token files
and caches; or by folder: `.ea-private`, `auth`, `.ssh`, `.gnupg`, `.aws`)
or dumps the environment (`env`, `printenv`, `/proc/*/environ`) keeps its
arguments, scrubbed, and its result becomes a fixed withheld line
(`reads_secrets`). The environment the runner gives the harness (the
gateway's token among it) is never recorded: only whether
`ANTHROPIC_BASE_URL` was set. A turn on the on-prem model through the
gateway is `where: local`, `export: local` (its tool results may hold raw
mail text; it may train or score the owner's own model only); a hosted
turn is `where: hosted`, `export: as-sent` (it holds only what went to that
provider at each mail's keep level, since the resident's tools read kept
mail through the mediator's sealed records).

**Sizes of turns**, measured on made-up fixtures (no live data was read;
the day counts are counts of log lines): a fresh-session chat turn with eight tool calls (about 190 KB of
stream and prompt) stores about 54 KB once the month's steering exists (84
KB for the first, which stores the operating file and the guides); a
resumed turn with four calls (47 KB) stores about 16 KB. The bot's log
shows 19 chat turns on a median day of October and November, 39 at the
90th percentile and 73 at most, plus a few lane runs: about 0.6 MB a day,
1.2 MB at the 90th percentile, so 0.2 to 0.45 GB a year, and about six
small files a turn.

**Outcomes.** `item_work.py outcomes [--day D]` (default three days back,
so every window has closed; `nightly` closes the past months first, the
one cron line the owner adds) joins each `shown` to the owner's first act
within 48 hours: the ledger's events (a user or linked close, a confirm,
a reject, a hold, a reopen by him, and Later and Waiting on them as the
`update` event's `what` when no lane, detector or code made it;
`act_of`), his choices on Home (`act`: done, no reply needed, later,
waiting, not done, told Tacitus for a draft, his words, an answer, a note
or Ask, answered for a question or a case's step), and the send measure's
sends (as written or after edits) and cancels (`draft_ab`, with
`draft_events` naming the rows). A choice on Home and the ledger write
behind it are one act: a ledger event of the same act on the same item
from two minutes before the choice (Not done writes at once) to 15
minutes after it is dropped. An Undo takes its choice back. A Home `rank`
or `gone` record is no showing of its own. The outcome names what
followed its first act in the window (`then`, up to three: the send
after Tell Tacitus, with its edits). No act is `nothing`; an act of his
on an item nothing showed in the 48 hours before it is a miss, and a
choice on Home never is. A rerun writes nothing twice. One act can answer
several showings (a morning post and Home): count acts from the ledger
and the choices, showings from the outcomes.

**Privacy.** Only an owner process writes or reads the store: the switch
reads off in any other process, the CLI refuses one, and the store is
refused inside a resident tree. The local model's calls, the writer and the
deeper briefing run in owner processes (the crons, the mediator's child,
the bot); hosted calls are recorded in the owner process that makes them,
so no mail text reaches the resident's space on the record's account. A
scrubber runs before every write (one-time tokens, button payloads, OAuth
and API tokens, passwords, cookies, authorization headers, sign-in links'
codes, pairing, push and relay keys, the environment's secret values); an
image or attachment's bytes become a hash, a name and a size. Every writer
swallows its failure, counts it and notes the place in `failures.jsonl`;
an append waits at most a second for `forget` or `close-month`. Records of
kept mail are stored like any other, with their keep level, so an export
can give `local` and `facts` records to the owner's own model alone; the
store has no path to a hosted model. `replay --offline` scores stored
outputs against outcomes and sends nothing; a replay that calls a model is
a later step, and its hosted half must rebuild the packet through
`briefing_review.item_record` at the stricter of the levels then and now.

**Forget.** `item_work.py forget --item <key> [--yes]` is the one rewrite:
a record about the item alone goes, a record about several keeps the others
with this item's entries cut from its input and output (by the `ref` each
item carries; a blob whose item cannot be cut is dropped), a blob no record
names is deleted, a closed month gets new checksums, and a tombstone (the
key's hash, the date, the count) is appended. Without `--yes` it only says
what would go. The nightly mirror and any backup checkpoint keep the old
months until they age out.

## Operating instructions: core plus topic guides

`CLAUDE.md` is the short core every lane reads: identity, voice rules,
autonomy tiers, personal rules, the rooms, the safety gates and the
numbered rules. Each workflow lives in one guide under `docs/ea/`
(drafting voice, scheduling, letters, polls, list digests, reimbursement,
Gmail, briefing data, web reading, scheduled sends and snooze, inbox
completion, project store). `prompt_logic.detect_needed_modules` names
the modules a message needs and `build_claude_md` assembles their guides
(`TOPIC_FILES`) for the chat per-thread and cron lanes; interactive
sessions read a guide with the Read tool. A chat turn runs in the
deployed tree, where Claude Code loads CLAUDE.md and CLAUDE.local.md
itself, so its prompt embeds only the guides; a Codex turn gets those
files and the memory index ahead of the same prompt
(`codex_turn.context_block`). The thread a follow-up answers adds the
scheduling guide when it is about meeting times (a scheduling phrase or
two clock times) and the message drafts or talks about the times.
`claude_cli.discovered_memory(args, cwd)` decides this: a `--bare` run
(the remote arm) or a directory without the file (the context export
runs in ea-bot's home) gets the core and the overlay in the prompt
instead. The export's briefing comes from the remote model, else from the
hosted model that chats run on (`hosted_text.run("chat")`): that Claude
run, or a tool-less call to another model with the manifest in its
prompt. With no answer the thread gets the reason and the export carries
the plain record. Email and letter
bodies come from the `email-author` subagent in `.claude/agents/`, which
carries its own model.

Two prompts carry all their instructions: the scheduling prompt
(`prompts/CLAUDE-scheduling.md`, and its compact form for the remote arm) and
the slim reply prompt. They run outside the tree, each in its own
directory under the resident's `~/.local/state/ea-lanes/`
(`session_registry.LANES`, `prepare_lane_dir`), so Claude Code adds no
CLAUDE.md or CLAUDE.local.md to them. Claude Code also reads memory
files above the working directory, and `~/.ea` holds a copy of
CLAUDE.md, which is why the directories are not under `~/.ea`;
`claude_cli.memory_on_path` checks the whole way up, and a lane whose
directory cannot be made clean runs in the tree. Only the project
subagents are mirrored in. A session's transcript lives in its working
directory's project folder, so a resume runs where the session began
(`session_registry.session_cwd`), and the paths those prompts use are
absolute.

The core names no person and no institution. The install's own facts
(the user, the institution's domains and video platform, the chat
streams, the sites, the digested lists, and free-form notes in
`~/.ea/config/install-notes.md`) are rendered from config by
`preprocessor/install_overlay.py render` into
`~/.ea/config/CLAUDE.install.md`. `install_overlay.py install` copies it
beside CLAUDE.md in the resident's deployed tree as `CLAUDE.local.md`
(gitignored), which Claude Code loads in that directory with no approval
step. It reads the rendered file with the resident's access, a link
refused, and skips any tree outside resident space: the text is the
resident's, so an owner's own checkout never loads it. `build_claude_md`
appends the rendered copy only for a run that does not load
`CLAUDE.local.md` itself. Institution values in
code come from the profile's `institution` block through
`preprocessor/institution.py`, and so does the one answer to which
addresses are the user's own (`owner_addresses`, every address key of the
profile); the directory under `config/examples/` is
the worked example for one institution. Dated evidence behind the rules lives in
`docs/ea/incidents.md`.

The cron lane (`run-agent.sh`) runs claude from ea-bot's home, where no
`CLAUDE.local.md` is discovered, so it puts the overlay into the prompt
itself: it reads `~/.ea/config/CLAUDE.install.md` as ea-bot through
`scripts/owner-io.sh read`, drops the file's title line and appends the
text to the skill under `## Install facts (CLAUDE.local.md)`. A missing
overlay is a log line, not a failed run. When the mode has no chat
platform (`ea_config.py feature chat` fails: the reviewer mode), it also appends a `## No chat channel` block, since the
skills are written for the chat case and only the bot reads a staged
file or posts a button: stage no `pending-event*.json` or
`pending-schedule-send.json`, leave a draft in Drafts for the user to
send from Outlook, describe each proposed event and draft as text, skip
the chat-replies step, and write the report for
`~/.ea/state/reports/<agent>-latest.md` and the phone push. The user
rules (`preferences.py render --skill`) come after both blocks.

After the skill the prompt repeats the `CLAUDE.md` rules the cron lane
gets wrong: four, and a fifth on the command shape unless
`EA_LITERAL_COMMANDS=0`. The lane's allowlist is matched literally under
`dontAsk`, so the fifth rule says one granted command per Bash call and
names only the lane's grants, with no draft verb when drafting is off
(`tests/test_fresh_install_path.py` checks the names against the
allowlist and the deny lists). A lane on Codex has no allowlist and gets
four. `run-plugin.sh` adds a shorter rule of the same kind under the same
switch; it names no command, since each plugin has its own grants.

The scheduling channel is the lane with the shortest memory: each
thread is one `claude -p` session on `prompts/CLAUDE-scheduling.md` (the
scheduler's own operating file), started with the scheduling rules, the
staged-event guide and the scheduling-scoped user rules in the prompt.
A new thread starts from nothing and runs on `models.scheduler` from
`ea-config.json` (empty means the per-thread default). The resident,
the room binding and the conversation index never touch it; what it knows is on the
calendar, in the staged files and in its own thread.

## Chat front-end layer

The bot core talks to its chat platform through one interface,
`ChatFrontend` (`botcore/botcore/chat/base.py`, aliased as
`preprocessor/chat/base.py`). The web chat, which the bot serves
itself, is the recommended platform. Slack is the third-party
alternative and behaves exactly as it did before the layer existed (an
install with no `chat` block runs Slack); the web chat can mirror it
(shadow mode). An in-memory frontend serves the tests. The platform is
`chat.frontend` (and `chat.shadow`) in the chat block, which owner processes read from
`~/.ea-private/chat.json`, and `chat.load_frontend()` builds it at
startup. The bot binds the result to the module name `FRONTEND`.

The senders outside the bot follow the same block. `chat_notify` (the
briefings, the digests, the plugins' posts, the quiet-hours flush) runs
in owner processes: on Slack a webhook, on the web chat a writer-only
web front end that adds each post to the store the bot serves, whose tail thread pushes it to the open streams. The
resident holds no credential and may not open that store, so
`chat_upload` run as ea-bot stages its file or thread text in the outbox
(`chat_outbox`), and the bot posts it through its own front end, in the
channel the thread key names (docs/webchat.md, CLI senders).

```mermaid
flowchart LR
    core["Bot core (ea-chat-bot.py)<br/>handlers take InboundMessage and ActionEvent<br/>confirmations are ConfirmationCard"]
    abc["ChatFrontend interface (chat/base.py)<br/>post, update, react, post_card, rooms, files, history<br/>capabilities and limits"]
    core --> abc
    abc --> web["WebFrontend<br/>the bot's own web app and API,<br/>SQLite store, SSE, card buttons"]
    abc --> slack["SlackFrontend<br/>bolt Socket Mode, Block Kit buttons"]
    abc --> mem["MemoryFrontend<br/>the tests"]
    web --> W[("Store in the owner-private dir")]
    slack --> S[("Slack cloud")]
    cli["chat_notify, chat_read, chat_upload<br/>cron agents, the briefing reader, owner uploads"]
    cli -. "routed by chat.frontend" .-> W
    cli -.-> S
    res["chat_upload as ea-bot"] -. "outbox, drained by the bot" .-> core
```

The core never names a platform: it asks `supports()` for a capability,
posts a `ConfirmationCard`, and receives one `ActionEvent` when the
owner presses one of its buttons.

**The interface.** Every call the core makes to a chat platform is a
method: `start`, `run_forever`, `ping`, `supports(cap)`; `post`,
`update`, `react`, `unreact`; `post_card`, `update_card`,
`replace_card_with_status`, `message_posted_at`; `dm_channel`, `is_dm`,
`channel_info`, `mention`, `room_url`, `permalink`, `thread_replies`,
`recent_messages`; `create_private_room`, `invite`, `set_description`,
`archive`, `unarchive`, `archived_map`; `upload`, `download`; and, for
the LLM, `prompt_strings` and `llm_tool_grants`. `publish_home` and
`open_modal` are Slack-only and return False elsewhere. Each frontend
declares `capabilities` (`buttons`, `modals`, `home_tab`, ...) and
`limits` (message, card body, room name and topic lengths); the core
asks `supports()` instead of naming a platform.
Neutral types live in `chat/types.py`: `InboundMessage`, `ActionEvent`,
`ViewEvent`, `MessageRef`, `RoomRef`, `FileRef`, `ChannelInfo`, and the
`Status` enum whose values are today's reaction names (eyes, hourglass,
check, cross, ...).

**The adapters.**

- `SlackFrontend` (`chat/slack_frontend.py`) owns the bolt App and the
  WebClient and runs Socket Mode. It translates Slack events into the
  neutral types (`_inbound`, `_action_event`, `_view_event`), resolves a
  click on a permalink unfurl back to the real card (`_resolve_card`),
  and renders each card to the exact Block Kit the bot built before the
  layer existed; `tests/fixtures/slack_cards` holds those blocks as
  goldens. Slack error strings map to the typed `ChatError` family
  (`RoomNameTaken`, `NotPermitted`, `AlreadyArchived`, `NotSupported`).
- `MemoryFrontend` (`chat/memory_frontend.py`) records every outbound
  call and lets tests inject messages and clicks through the same
  registry the real frontends use.
- `WebFrontend` (`chat/web_frontend.py`) is Tacitus's own chat: the bot
  process serves a phone-first web app (`chat/webui/`, static files, no
  build step) and a JSON API over loopback HTTP, stdlib only. Messages,
  cards, reactions and files live in a SQLite store; the browser follows
  one server-sent event stream with replay from the last seen sequence.
  The owner reaches it over the tailnet on an origin of its own
  (`tailscale serve --https=<port>` proxies a path to the port; its
  identity header is the login, on tailscaled's own connection only) or
  by a pair token. It serves only the owner-private chat block, from
  private files outside the resident's tree (docs/security-model.md, Web
  chat). With the app closed, a new card, a bot message in the DM (Action
  requests in the app) and a
  loud alert arrive as Web Push notifications (`chat/web_push.py`:
  VAPID and `aes128gcm` with the `cryptography` package, to the
  browser vendors' push services only). Alone it makes the EA channel,
  the DM and Scheduling (`sched_channel`, off with `"sched": false` in
  the web block), where the proactive scheduler opens a thread for each
  scheduling request. Outbound text passes through
  `chat/text.py:mrkdwn_to_markdown`, so the LLM writes Slack mrkdwn on
  every platform. A room rename from the app reaches the core as an
  `InboundMessage` with subtype `channel_rename`, so the core's
  room-rename branch runs unchanged (for a project room, the project
  rename's door 1). The contract is `docs/webchat.md`.
- `ShadowFrontend` (`chat/shadow_frontend.py`) drives a primary (Slack)
  and mirrors every post, update, card, status line, reaction and file
  into a shadow (the web front end) under the primary's ids, and takes
  the owner's input from either side: a web message is posted into the
  primary as the bot with a `**You (web):**` mark, its primary id kept in
  the web chat's owner-private list (which the history copy and
  `chat_read.py` go by, never the mark), then dispatched to the core as
  the owner. A shadow failure is logged and never reaches
  the core. `chat.shadow` in the chat block names it. At start it copies
  the last `web.backfill_days` of the primary's history on a daemon
  thread, as quiet rows (no event, never unread), and only the rooms the
  bot made for the owner (`room_filter`).

**The handler registry, and why the name `app` survives.** Each frontend
carries a `HandlerRegistry` with `action`, `view` and `event`
decorators. The bot binds `app = FRONTEND.registry`, so the decorator
text `@app.action("approve_send")` that tests pin stays byte-identical
while the handlers take neutral events. A frontend translates a click
into one `ActionEvent` (its `source` says where it came from) and
dispatches it; the handler does not know the difference.
Messages arrive as `InboundMessage` through `dispatch_message`, and
`on_message` keeps its gate order (EA channel, scheduling channel, DM,
project and session rooms, owner-only in rooms, dashboard marker,
subtypes). On Slack, `start()` registers one catch-all bolt listener per
kind that acks first and then dispatches, so ack timing is as before.

**Cards and the card registry.** A confirmation (send a draft, create,
move or delete an event, a scheduled send, a plugin's card, the room
picker) is a neutral `ConfirmationCard`
(`chat/cards.py`): title, fields, body, actions, an optional select,
footer. Each `CardAction` has an id, a label, a value, a style and a
short `word`. An action with `ask` (a few words that name what to write)
takes one line of the owner's words with the press, 300 characters at
most, in `ActionEvent.text`: a field above the buttons in the web app,
nothing on Slack. A frontend drops the line for an action that does not
ask. The frontend renders the card: Block Kit buttons on Slack, a card
with its buttons in the web app's DM. `CardRegistry` is a JSON file
(`chat-cards.json`, atomic replace, a 7-day sweep) with one row per live
card: kind, channel, message id, posted time, the actions with their
values and words, the thread and the EA channel, and status. The core
writes the row after `post_card`. A click is read against the row, so a
card survives a restart, and a click from any user other than the owner
is refused. The 48-hour stale guard reads the card's posted time from
the registry first, then from the frontend.

**The private directory.** `~/.ea/state` is ea-bot-owned and setgid
group-writable, so anything there can be replaced by the LLM user.
State the bot must trust lives in `EA_PRIVATE_DIR`, default
`/home/<you>/.ea-private/` (owner-only `0700`): the card registry, the
web chat's store, the button stores
(`button-payloads.json`, `draft-confirmations.json`) and the Slack
webhook file. See [security-model.md](security-model.md) Layer 3.

**Thread identity.** `channel` and `thread_ts` keep their names through
the core and are opaque strings whose shape belongs to the frontend.
Slack values are Slack's own bytes (channel ids, message ts), so every
state file keyed by them stays valid. Web chat values are the store's
own: the channels `main`, `dm`, `sched` and `digests`, rooms `r<n>`,
messages `w<seq>` and threads `t<seq>` (docs/webchat.md, Implementation
notes). Every key passes
`THREAD_KEY_RE` (no whitespace, no `]`), so it survives inside the
bridge's `[slack-dispatch thread=... id=...]` and `[deliver:...]`
markers, whose literals are unchanged. `ea_channels` accepts the web
chat's room ids `r<n>` beside Slack ids, and
room slugs take their length from `FRONTEND.limits.room_name_chars`.

**Notifier, reader and upload CLIs.** Three modules carry chat traffic
outside the bot process, each routed by the same `chat` config:

- `preprocessor/chat_notify.py`: the zero-token notifier for cron
  agents, plugins and the preprocessor. `post()` holds the quiet-hours
  gate and the `SPLIT_MARKER` split, then sends Slack webhook payloads
  byte for byte, or on the web chat writes each part into the store as
  the bot, all parts in one new thread, in the channel that
  `chat.web.notify[<channel_key>]` names, else the EA channel
  (docs/webchat.md, CLI senders). `post_as_bot()`
  is the direct bot post that `scheduled_sends` and owner plugins use
  for alerts. `chat_notify.py llm-grants` prints the chat tools the LLM
  gets on the configured platform. `chat_alerts.post_to_chat` calls
  it for `run-agent.sh`, `run-plugin.sh` and the plugins;
  `slack_notifier`, the old name, is a shim that older plugins import.
- `preprocessor/chat_read.py`: the owner-side history reader for the
  briefing (`fetch_recent_messages`, `summarize_for_briefing`), with the
  dict shape `slack_reader` always produced. `slack_reader.py` is a shim.
- `preprocessor/chat_upload.py`: the LLM-runnable upload and thread-post
  CLI, with `slack_upload.py`'s flags and JSON output. With a credential
  it calls the frontend; without one (the ea-bot case) it stages the job
  through `chat_outbox` for the bot to deliver. `slack_upload.py` is a
  shim.

**LLM-facing strings.** The prompt sites and `resident_context` take the
platform wording from `prompt_strings()` (the frontend) or
`chat.prompt_strings_for_config()` (no client built). On Slack the
strings are the sentences the prompts always had, so assembled Slack
prompts are byte-identical. `llm_tool_grants()` is the three Slack MCP
read verbs on Slack and empty on the web chat; `_MCP_TOOLS` holds only the
Gmail grants and the chat grant is appended per frontend.

**Config.** `ea_config.DEFAULTS["chat"]` is
`{"frontend": "slack", "shadow": "", "web": {...}}` (the `web` keys and
their defaults are in docs/webchat.md, Config); `ea_config.get_chat()`
fills every missing key. The default means a Slack install needs no
config change. `chat.frontend` takes `web` or `slack` (`memory` in the
tests); any other value stops the bot at start, and the doctor fails it.
The web chat needs no secret, and owner processes take the chat block
from `~/.ea-private/chat.json` (docs/security-model.md, "Owner trust
rules"). Slack keeps its
`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and the `EA_SLACK_*` lines in
`.env`. `ea_config feature slack` is an alias of `feature chat`. The
unit name stays `ea-chat-bot.service` on every frontend.

```
  Slack (Socket Mode)          web chat (HTTP and SSE)       tests
        |                            |                          |
  SlackFrontend               WebFrontend                 MemoryFrontend
  _inbound / _action_event    the JSON API, the store,    inject_message,
  Block Kit renderers         card buttons                click
        \___________________________|__________________________/
                                    |
                     InboundMessage / ActionEvent / ViewEvent
                                    |
                  FRONTEND.registry  (bound as `app` in the bot)
                                    |
             on_message, @app.action handlers, @app.view handlers
                                    |
           dispatch to Claude (resident / per-thread), post-run detection
                                    |
         FRONTEND.post / post_card / react / upload   CardRegistry (private dir)
                                    |
                       back out through the same frontend

  cron agents, plugins -> chat_alerts         -> chat_notify -> webhook | web chat store
  briefing             -> slack_reader shim   -> chat_read   -> frontend (read only)
  LLM (ea-bot)         -> chat_upload         -> frontend, or chat_outbox -> bot
```

## 1. System Overview

Two entry points, one shared execution model.

```
                  SCHEDULED (cron)                      REAL-TIME (Slack)
                  ~~~~~~~~~~~~~~~~                      ~~~~~~~~~~~~~~~~~~
                  run-agent.sh                          ea-chat-bot.py
                       |                                (systemd daemon)
                       |                                     |
               --------+--------                    ---------+----------
               |               |                    |                  |
       preprocess.py     skill .md file       on_message()       @app.action()
       (zero tokens)     (one per agent)      (user text)        (button clicks)
               |               |                    |                  |
               v               v                    v                  |
        briefing-latest.json   |   chat_sessions=resident & pane up?   |
               |               |          (resident_bridge.py)         |
               +-------+-------+           yes |      | no (default)   |
                       |                       |      |                |
                       v                       v      v                |
              PROMPT assembly         tmux inject    per-thread        |
                       |              into RESIDENT  session:          |
                       v              interactive    claude -p         |
              sudo -u ea-bot          Claude         --resume <uuid>   |
              claude -p <stdin        (ea-bot, tmux  (slack_           |
              --allowedTools "..."    ea-resident)   sessions.py)      |
                       |                   |             |             |
                       v                   v             |             |
              validate output         reply via          |             |
                       |              transcript         |             |
                       v              segment match      |             |
              chat_alerts.py               |             |             |
              (post to channel)            +------+------+             |
                       |                          |                    |
              may also stage                      v                    |
              pending-*.json         detect drafts (journal)           |
                       |             + CLAIM staged files              |
                       v                          |                    |
              sweeper threads                     |                    |
              (bot daemons, 60s tick,             |                    |
               age-gated fallback)                |                    |
                       |                          |                    |
                       +--------------------------+                    |
                                                  |                    |
                                                  v                    |
                                     :lock: confirmation               |
                                     block in Slack                    |
                                     [Send] [Cancel]                   |
                                                                       |
                                            user clicks a button       |
                                                  +--------------------+
                                                  v
                                     PYTHON ONLY — ZERO LLM:
                                     verify clicker == channel owner
                                     issue one-time confirm token
                                     execute the preformed gated action
                                     (send-draft / create-event / ...)
```

**Key invariants**:
- Claude always runs as `ea-bot` Unix user (process isolation)
- Source code is read-only for `ea-bot` (OS-enforced)
- Claude never holds `SLACK_BOT_TOKEN`. Dispatch replies are relayed by the bot;
  out-of-dispatch runs (cron/plugin/external) post via post-only incoming
  webhooks in `chat_alerts.py`. Webhooks reach the channel but cannot
  thread, so file uploads AND thread-targeted text stage to `state/outbox/`
  for the bot to send (`chat_outbox.py`).
- Button-required actions need a cryptographic token the LLM cannot generate
- A `:lock:` block has three producers: the post-run scan on a Slack
  dispatch (mono lane and resident lane), and two 60s daemon sweepers for
  staging files written with no dispatch behind them (cron, plugin,
  maintenance shell). Each staged file has exactly ONE owner, taken by an
  atomic rename, and all producers render through the same
  `_post_staged_action`. Widening who can *stage* an action leaves who can
  *approve* one unchanged. See §5, "Staged actions and the claim protocol".

---

## 2. Scheduled Agent Flow (`run-agent.sh`)

Invoked by cron (morning, afternoon, weekly) or manually.

```
  cron / manual invocation
       |
       v
  run-agent.sh <agent-name> [--model sonnet|opus] [--rerun]
       |
       v
  AGENT-TO-SKILL MAPPING (case statement -- exactly eight arms)
  +-------------------------------+---------------------------+
  | Agent                         | Skill file                |
  +-------------------------------+---------------------------+
  | morning-briefing              | morning-briefing.md       |
  | afternoon-catchup             | afternoon-catchup.md      |
  | weekly-audit                  | weekly-audit.md           |
  | list-digest                   | list-digest.md            |
  | admissions-digest             | admissions-digest.md (*)  |
  | scheduling-check              | (none -- preprocessor     |
  | priority-check                |  only, no Claude)         |
  | intake-check                  |                           |
  +-------------------------------+---------------------------+
  (*) a skill of the academic pack (packs/academic/skills/);
      run-agent.sh asks packs.py skill-path for it
       |
       v
  PREPROCESSOR (Python, zero Claude tokens)
  preprocess.py --mode <full-daily|full-weekly|scheduling-check|...>
       |
       +---> accounts.py             The mail and calendar client of the
       |     -> graph_client.py      configured backend: Outlook, or
       |     -> gmail_backend.py     Gmail and a Google calendar
       +---> google_calendar_client  2 Google Calendar accounts
       +---> slack_reader.py         Recent Slack messages
       +---> ledger.py               Open obligations from SQLite
       +---> scheduling_engine.py    Merged availability
       |
       v
  briefing-latest.json (DELTA: only new items since last run)
       |   (per-mode outputs since 2026-08-11: priority-check writes
       |    priority-latest.json, scheduling-check writes
       |    scheduling-latest.json — the stub modes no longer clobber
       |    the daily briefing that resident dispatches read all day.
       |    full-daily also now emits: today_top / everything_else
       |    (priority queue scored in code), handled_by_reply
       |    (sent-mail cross-referencing incl. new-thread replies to
       |    the same person+subject), and per-item mentioned_in_chat.)
       v
  DELTA SIZE CHECK
  Is delta empty AND agent is NOT always-run?
       |                    |
      yes                  no
       |                    |
       v                    v
  "Nothing new"       PROMPT CONSTRUCTION
  (post to Slack,     PROMPT = preamble
   skip Claude)              + cat(skills/<agent>.md)    [INLINED]
                             + path to briefing JSON     [REFERENCED]
                             + path to CLAUDE.md         [REFERENCED]
                             + four CLAUDE.md rules, five with the
                               command-shape rule (EA_LITERAL_COMMANDS)
                             + output format rules
                             + forbidden patterns
                             + workflow order
                      |
                      v
                 ALLOWED_TOOLS (full set, always the same):
                   MCP: ENUMERATED, never wildcarded --
                        MCP_GMAIL (5 read/draft verbs),
                        MCP_GCAL  (4 read verbs),
                        MCP_SLACK (3 read verbs)
                   Bash: graph_actions, gmail_client,
                         google_calendar_client, scheduling_engine,
                         ledger, project_store, style_profiles,
                         closure_metrics, fetch_url, drive_client,
                         email_to_pdf, doc_text, poll_filler, booking_link,
                         compile_letter,
                         each plugin entry point (plugin_registry
                         tool-grants; never a state dir), cat, ls
                   File: Read, Write, Edit
                   Web: WebFetch, WebSearch
                   plus --disallowedTools from
                        scripts/disallowed-tools.txt
                      |
                      v
                 printf %s "$PROMPT" | sudo -u ea-bot claude -p
                   --model $MODEL --allowedTools "$TOOLS"
                      |
                      v
                 OUTPUT VALIDATION
                   - Empty? FAIL
                   - Meta-commentary ("state updated")? FAIL
                   - Missing format anchor (:sunny: / :coffee:)? FAIL
                   - On failure: retry once with explicit instructions
                      |
                      v
                 chat_alerts.py --> post to Slack channel
```

**Always-run agents** (never skipped even with empty delta):
morning-briefing, afternoon-catchup, weekly-audit
These three default to `--model opus` (the daily digests are the
product); every other agent defaults to sonnet. `--model` overrides.

**Preprocessor-only agents** (no Claude invocation):
scheduling-check, priority-check, intake-check -- these run the
preprocessor and exit. scheduling-check and priority-check post
notifications directly via `chat_alerts.py`; intake-check is silent
(it captures ordinary needs-response mail into the ledger, which
surfaces on the desk / App Home rather than in Slack).

**admissions filter and admissions-digest** (prospective-student mail,
`preprocessor/admissions_filter.py` + the academic pack's
`packs/academic/skills/admissions-digest.md`;
optional per install, off unless ea-config.json sets
`admissions_filter.enabled` and the owner's copy of the switch allows it,
`policy_switches.py set admissions_filter on`): `admissions_filter.py sweep` runs from a five-minute owner cron and at
the start of every inbox-reading preprocess mode (`ADMISSIONS_SWEEP_MODES`
in preprocess.py). It judges each new outside inbox message in code
(applicant-intent patterns on the subject and the new body text) and
moves matches to the Outlook folder `admissions-inquiries`, created on
first use. Never moved: internal senders, anyone the user has written to
(style-profiles.db plus 30 days of sent mail, by address or name), a
conversation the user sent in, an internal colleague on the message, a reply to
the user, a third-party referral, a list, a VIP. A moved message the user
drags back is detected by its conversation and received time, and its
sender and conversation are allowed for good. State and the move log are
owner-private (`admissions-filter.json`, `admissions-filter.jsonl`). The
weekly `admissions-digest` agent (Monday 08:00) reads the folder's last
seven days grouped by sender and posts one ranked summary; it moves,
drafts and ledgers nothing, and an empty week exits before Claude.
After a reply goes out on an applicant thread (Send, "Done: I sent it", or
an Outlook send the bot detects) the bot runs `file-conversation`, which
moves that conversation's inbound mail into the folder. The bot's
`_reconcile_vanished_drafts` check rides the router tick and settles any
live Send block whose draft left Drafts outside the card, Outlook and
Gmail alike. Every minute it reads each draft of a card inside its click
window (older live rows every five minutes) with one `graph_actions.py
draft-states` run per account, a small read per id that answers "draft"
or "gone"; only a gone draft's thread is read. "Sent from Outlook" (or
Gmail) when the user's own mail went out in the conversation after the
block was posted (then the same ledger close, filing and offer holds as
Send); "Deleted in Outlook" once the draft has
been gone three minutes with no such mail, since Sent Items can trail a
send. When a press of Send had no clear answer (`unsure` on the row), the
check reads the row too, for a day, although its card is closed: a mail
sent since that press (`unsure_at`) turns the card to "Sent" and closes the
rows, and with none found the card keeps saying that the mail may have gone
out, never that it was deleted. A new Send card for that draft keeps the
time of that press and carries a warning line. Cancel ends the look. A
press that has no result after three minutes (the row is still `sending`,
as after a restart of the bot) counts as one with no clear answer: the card
and the conversation say so. The check settles a row only while it is as
the check read it, so a click in the same moment and the check never both
act. A send from the mail
program settles its card about a minute after it leaves Drafts.

A draft that is still in Drafts while the user answered the thread himself
in the mail program closes its card too (`_retire_answered_in_mail`, every
five minutes, for cards inside their click window). One listing of the
account's sent mail, headers only, serves every open card: the newest 100
in Outlook, in one read. Gmail reads each mail it lists, so there the
listing holds only mail to the people on the open cards, the newest 50. The
answer must
be in the draft's conversation, newer than the card and than the draft's
last change (the mail service's own time, `changed` in `draft-states`), and
go to everyone on the draft's To line; a forward, an automatic reply and a
meeting response do not count. The draft is read once more before its card
closes, and one that was sent or changed during the pass is left to the
next pass. The card says "You answered this in Outlook (or Gmail). The
draft is still in your Drafts." and is filed. When another draft of the
conversation went out from here since, the mail may be that one, and the
card says "A reply already went out in this thread. The draft is still in
your Drafts." The row is `retired` with `answered`, so a later revision
posts a new card, nothing is recorded as sent, the Replies card does not
ask for it, and Draft with no words of his says the same line and posts no
card. Home leaves out the thread's reply from then on (`answered_at` and
`answered_conv`, `home_items.sent_of`) until the other side writes again.
The ledger rows are left to `closure_scrubber.py`, which reads the user's
own replies. A
Schedule card names no conversation, so this check does not read it, and a
send that already waits in the queue goes out as approved.

**The send record** (`preprocessor/send_record.py`) keeps one line per
draft that goes out, in the owner-private `draft-sends.jsonl` (0600):
an opaque id (a hash of the draft id), the mail system, the path (the
Send button, the mail program as the check above found it, or "Done: I
sent it"), when the card was posted and when the mail went, and how far
the words that went moved from the words drafted: edited or not, the
similarity ratio, and the words added and removed. No text, subject or
recipient. The drafted body is the assistant's last text on the card: its
revisions replace it, while the owner's edit in the card's Edit window
(which also sets `edited_in_card`) and a change made outside the card do
not. While the card is open the registry row holds that body as salted
word hashes (`send_record.hold`), never words, and the row loses it when
the card settles. `send_record.py report [--weeks N] [--json]` gives, by
week, the share sent by each path, the share edited before sending
(overall and by path) and the median edit size.

**Draft outcomes** (`preprocessor/draft_outcomes.py`) count how each
draft with a Send card ends, by who asked for it, read-only and in
counts alone. A draft nobody asked for is one a scheduled lane's run or
the proactive scheduler made (`draft_gate.gated_run`); a briefing run's
record splits its morning sweep's drafts from its reply queue's. The
outcome is the send record's line, else the card's settled line in the
web chat store (sent, cancelled, deleted in the mail program, Handled),
else live or retired in the card registry. The row a draft answers gives
its categories: the ledger type, the sender (inside or outside the
institution, VIP, first contact from the sent index), the thread's age
when drafted, whether the mail asks for a reply, the record's kind, a
meeting or a reply. `draft_outcomes.py report [--weeks N] [--json]`
prints the drop rate of each, the asked-for drafts beside them,
draft_gate rule 7's categories (the ones its thresholds pick and the
ones it holds), and the edit measure of the send record and of the
drafting A/B's Send-button record. `backtest` replays rule 7 on the
weeks' drafts nobody asked for: the drafts it would not have made, the
dropped ones among them (saved work) and the sent ones (lost help).
`line` is last week's count, the line Home shows under the closing line.

**list-digest** (mailing-list digests and newsletters,
`preprocessor/list_digest.py` + `skills/list-digest.md`): the
preprocessor finds each mail named in `~/.ea/config/list-digests.json`
in the inbox, splits it into items (plain-text digests by their dash
rules; HTML newsletters one item per content link, with section, due
date, NEW flag, and click-tracking redirects resolved to the real page
under fetch_url's address policy) and drops job posts in code; Claude
judges the rest against the user's profile, in `filter` mode (post the
few relevant snippets) or `prioritize` mode (fetch each candidate's page
with fetch_url.py, check eligibility, post a ranked shortlist), and
writes the post (or the one-line `NOTHING_RELEVANT` sentinel, which
suppresses it); run-agent.sh posts, THEN calls `list_digest.py archive`
on the mails. A failed run, a failed
validation or a failed post leaves them in the inbox for the next pass.
No digest in the inbox exits before Claude with no Slack message.
The worked example (`list-digests.json` under `config/examples/`)
configures three lists: a public robotics digest (filter) and two
university funding newsletters (both prioritize; one newsletter's layout
puts a whole section in one table cell, so the newsletter parser
segments each item's line around its link). Mail from a configured list
is invisible to every other inbox detector (`preprocess._is_list_mail`):
it is never a needs-response row, a dropped thread, a deadline or a
priority alert.

A plugin's schedules run through `run-plugin.sh`, not this script
(docs/plugins.md). A plugin job that needs the owner's approval stages
its card's pending file, and the bot posts the cards (the
manuscript-reviewers plugin's weekly coverage check is one example).

The `reply`, `triage`, `thread-digest`, `rsvp-handler`,
`deadline-watchdog`, `compose-letter`, `recruiter-pipeline`,
`dispute-tracker`, `family-sync` and `calendar-bridge` arms were removed
from this script on 2026-08-22 (audit B7-17): no cron entry, no in-repo
caller and no log family ever invoked them here. Those skills are still
live -- the chat bot's keyword router (`prompt_logic.SKILL_SIGNALS`)
loads them.

---

## 3. Chat Bot Message Flow (`ea-chat-bot.py`)

The model plans its own work inside a persistent conversation: no
classifier or decomposer splits a message into steps before it. One
narrow step runs first on the web chat, quick answers (below, after the
bot's own commands): a whole message that is one of a few fixed phrases,
in a conversation that gives it one target, with no words read for the
target.

Two dispatch lanes. `chat_sessions` in `ea-config.json` picks one: by
default (`per-topic`) every turn takes the per-thread lane (3b), and
`resident` sends the main channel and the DM to the resident pane first
(3a), with the per-thread lane behind it.

### 3a. Resident orchestrator (`chat_sessions: resident`): `resident_bridge.py`

A long-lived INTERACTIVE Claude Code session runs as ea-bot in tmux
session `ea-resident` (attach: `~/attach-ea.sh`). It is the
orchestrator: one continuous conversation, billed on the Max
subscription, watchable and typeable by the owner.

```
  Slack message arrives
       |
  on_message() ---- filter: our channel? not bot? not edit/delete?
       v
  handle_message_async()  [background thread, deduped by msg timestamp; its
       |                   phases, _turn_gate to _turn_after, in preprocessor/chatbot/turn_*.py]
       +---- "usage"/"quota"? --> zero-token report, return
       +---- context-export in thread? --> 3-phase flow, return
       |
  _detect_skill(msg) --> skill .md instructions by keyword match
       |
  chat_sessions: resident AND resident_mode enabled
       AND thread NOT sticky to per-thread lane?
       |
  _try_resident_dispatch():
       ensure_healthy()            pane up + TUI at input prompt
       _load_briefing_extract()    entity-grounded obligations data
       inject via tmux:            [slack-dispatch thread=<ts> id=<msg_ts>]
                                   + message + briefing extract + skills
                                   + protocol block
       (bracketed paste; if the orchestrator is mid-turn the TUI
        QUEUES the input — no lock-waiting, no spill-on-busy)
       |
  dispatch_and_await():            reply matched to THIS dispatch by
                                   transcript SEGMENT (between its
                                   marker and the next marker), read
                                   via sudo tail of the session JSONL
       |
  post reply to thread; then post-run detection (see 3c)
```

**Context selection (`resident_context.py`).** The dispatch is not the
same boilerplate every turn. Because the resident is one continuous
conversation, the durable operating primer + house STYLE_RULES are
injected ONCE per session; a 2-line guardrail and the entity-matched
briefing extract ride EVERY dispatch; skill `.md` blobs and scheduling
rules are gated per (session, thread). A session-keyed tracker
(`~/.ea/state/resident-context.json`) records what each thread has already
been sent this session; rotation changes the `session_id`, which
auto-resets the tracker. `build_dispatch()` is pure and unit-tested. Full
detail: [llm-harness.md](llm-harness.md) §4.

Long tasks: the orchestrator launches BACKGROUND subagents (Agent
tool), replies immediately, and stays responsive. Completion reports
are turns starting `[deliver:<thread_ts>]`; the bot's
`resident_router_loop` (5s transcript tail) posts them to the right
Slack thread (uuid-deduped via `resident-router.json`).

Dispatch failure modes: a turn that exceeds the response window is retained as a
pending entry and delivered late by the router; a turn that hits a Claude
usage/session limit raises `ResidentUsageLimitError` (detected from the transcript
slice, with a pane-capture fallback for an already-blocked prompt), and the bot
posts a `:warning:` with the reset time instead of timing out silently.

The pane runs `--dangerously-skip-permissions`: the ea-bot UNIX USER
is the sandbox (see security-model.md "Resident Pane"); the
`--disallowed-tools` deny list and the code-level confirm-token gates
still apply. An interactive permission prompt would otherwise freeze
the lane with nobody at the keyboard.

Multi-event confirmations: `pending-event.json` may be a JSON ARRAY —
one dispatch yields N :lock: Create buttons together (each still
individually click-gated).

The pane is a Claude session. Where Claude is not set up
(`model_routing.is_set_up`), `ensure` starts nothing and says so,
`resident_bridge.enabled()` is false, and each turn takes the lane below.

Lifecycle: `scripts/ea-resident-pane.sh ensure|status|stop|rotate`;
a crashed pane resumes the SAME session id. Sentinel check:
`resident_pane`.

### 3b. Per-thread sessions (the default lane): `session_registry.py`

Every turn takes this lane by default. With `chat_sessions: resident` it
takes the turns the pane does not: the pane is down, the thread is
already sticky to this lane, or the channel is a room or the scheduling
channel. Each chat thread maps to a persistent headless Claude session:
first message runs `claude -p --session-id <uuid>` with the FULL
assembled prompt (below); replies run `--resume <uuid>` with a slim
continuation. Resume failure → invalidate + fresh session with the
full prompt (thread history is fetched every reply exactly for this
fallback). A turn stopped by its clock (600 s with nothing on the
stream, or the ceiling of 3600 s for the whole turn, in a room too) is
not a resume failure: the session keeps the turn so
far and stays bound (a room thread stays on its room's session), so
the next message, `continue`, resumes it. The prompt goes to claude on
stdin, since one argument is capped at 128 KiB.
Registry: `~/.ea/state/slack-sessions.json` (7d resume window, 14d
prune).

### 3c. Post-run detection (both lanes)

Drafts are detected via the DRAFT-EVENTS JOURNAL (`draft_events.py`):
graph_actions.py (Outlook) and gmail_client.py (Gmail, records stamped
`system: gmail` with the account) record create/update/delete mutations
to `~/.ea/state/draft-events.jsonl` in code; the bot snapshots the
offset before the run and nets the events after (created − deleted →
:lock: Send confirmation; updated → existing button stays valid and the
live block is re-rendered with the revised body and files). This
replaced stdout-regex scanning (8 historical fixes in that mechanism).
The per-thread lane runs this netting (`_surface_run_drafts`) after a
timed-out run as well, with the staged event actions, since the records
name that run's id and the late-draft sweep leaves such records to their
dispatch. The claude.ai Gmail connector's draft verbs are denied (its
create_draft rewrote every link as a google.com/url?q= redirect), so a
Gmail draft comes from gmail_client.py and is journalled. The detectors
for a draft made through the connector stay as a backstop; such a draft
passes through no CLI, so it is found three other ways, in order: the id in the MCP tool result,
captured as the run streams (`ClaudeResult.gmail_draft_ids`); the id
quoted in the reply text; and, when the run called the Gmail
`create_draft` tool and neither produced an id, `gmail_client.py
list-drafts --since <run start>` (a read the bot runs as the owner). Each
detector skips ids the confirmation registry already holds, so a draft
gets one block.

A file the reply names goes on the thread after it (`reply_files.py`,
`_attach_reply_files`): in the resident lane (the foreground reply and
the late one), the per-thread lane and the router's async deliveries.
Each full path in the reply (absolute, or `~/` for ea-bot's home; in a
code span, as a word, or a name with spaces running to the end of its
line) of a type a person opens (PDF, Office, CSV, image, zip) is read as
ea-bot through `chat_outbox.materialize_for_owner`, with a 10 MB cap
checked on the descriptor that is read, and no owner fallback. When the
file was written does not matter: a reply that names a file an earlier
turn made brings it again. A file the turn uploaded itself
(`chat_upload.py --file`) is skipped, and a (thread, sha256) log that the
outbox drain also writes sends the same bytes to one thread once.

The Gmail client writes every Gmail draft, as plain text. A reply names
the message it answers (`create-draft --reply-to-message-id`, or
`--thread-id`) and the client sets threadId, In-Reply-To and References,
defaulting the subject and recipient from the original, and quotes the
original below the new text ("On <date> <sender> wrote:", `>` lines;
`--no-quote` leaves it out). `update-draft` takes the new text only: it
reads the draft's threading, its quoted history (`mail_links.quote_start`)
and its attachment parts back and keeps all three. `attach-file --draft-id --file [--max-image-px N]` adds files to an
existing draft: the Gmail API has no attachment endpoint, so the draft
is read raw, rebuilt as multipart/mixed with the new parts (id, thread,
headers and prior attachments kept) and written with drafts().update;
`--max-image-px` re-encodes photos so a batch fits the 25 MB cap. Both
are SAFE mediated verbs; `--file` is staged and confined like every
FILE_FLAGS input.

The Send and Schedule cards warn about redirect links
(`mail_links.redirect_links`: `google.com/url?q=` and Outlook SafeLinks)
in the draft's new text. `_fetch_draft_body` looks in the Outlook HTML,
hrefs included, above the reply marker, and `get_draft` looks in the
Gmail text above the quote and the HTML above `gmail_quote`; a link in
the quoted email is the sender's. The line sits beside the scheduling
check.

The confined roots (`mail_mediation._allowed_roots`) are the EA's
`uploads/`, `receipts/`, `docs/`, `research/`, `state/` and `/tmp`.
`~/.ea/research/<topic>/` is the folder the owner and the EA both write:
group `ea`, setgid, default ACLs, so a file either side creates stays
editable by the other, and the owner's research tree reaches each folder
through a symlink at the old path. A project names its folder in
`instructions` (so `pack` carries the path); the EA's own notes stay in
`~/.ea/docs/<project>/`, linked into the folder as `ea-notes/`.

A Send click first claims the draft: `_claim_draft_for_send` moves the
confirmation entry from `live` to `sending` under the registry lock and
hands it to exactly one caller, so a double-click or a Slack-redelivered
interaction is refused with "already sending / already sent" instead of
firing a second send (the first deletes a Gmail draft, so a second would
404 over the "Sent" line). A send that fails because the draft is already
gone is recorded as the success it was; a real failure returns the entry
to `live`. The entry stores `email_system` and `gmail_email` so a later
read of the draft by its id (a refresh of the block, an edit) goes to its
own client. A `deleted` journal record for a draft whose block is still
live retires that block (`_retire_deleted_drafts`, in both lanes and the
late sweep), so a rewrite never leaves dead buttons behind.

A card's read of a draft made a moment before can miss it: Outlook
answers 404 for a short time. `_read_draft_again` reads it again after
1, 2 and 4 seconds (`DRAFT_READ_RETRY_S`), and the post-draft preflight
does the same. A read that still misses posts one plain line in the
thread (`_draft_read_failed_line`), or nothing when the draft-events
journal shows the draft deleted. No failure line the owner reads carries
a request address or an id: a send, schedule, event or edit failure
names a plain reason (`_plain_error`: not found, limited, signed out, no
answer, or the error's own words without addresses and ids), and a turn
that stops on an error of the bot's own says so in one line
(`TURN_FAILED_LINE`) while the log keeps the error.

Every :lock: block is posted to the owner's DM with the bot; when the
originating conversation is a thread, the bot also drops a one-line
pointer with a permalink in that thread. After detection, each lane
compares the reply text with what the run posted
(`button_promises.promised`): a reply that names a button while the run
posted no block gets a :warning: line in the thread, so a missed draft is
reported instead of promised.

Calendar actions and deferred sends come from the staged `pending-*.json`
files, taken through the CLAIM PROTOCOL (§5, "Staged actions and the
claim protocol"): the dispatch calls `_claim_event_actions(newer_than=
<run start>)`, which atomically renames each staged file into
`state/event-claims/` before reading it. `newer_than` is what keeps a
dispatch to the files ITS OWN turn staged; anything older belongs to
whoever wrote it, and the out-of-band sweepers pick that up instead.
A per-thread turn also has a staging token, the first 8 hex characters
of its session id (`session_registry.stage_token`). Its prompt names the
token (`STAGE_TOKEN_NOTE`), and the turn writes
`pending-event.<token>.json` in place of `pending-event.json`, and the
same for every other kind. Two turns that stage at the same time, such
as the Replies card's side sessions, then never write over each other.
The turn's claim (`token=`) takes its own token's files at any age and
no other conversation's. The sweepers take every token
(`any_token=True`), and a tokened payload with no `thread_ts` goes to
the thread whose session has the token. The bare names stay valid for
the lanes with no token: the resident, crons and plugins' own jobs.

### 3d. Full-prompt assembly (per-thread lane, first message)

```
  === SINGLE-STEP CLAUDE PATH ===
       |
  _detect_needed_modules(msg)          [prompt_logic.py]
  (keyword scan: scheduling, polls, reimbursement, lor, snooze)
       |
  build_claude_md(needed_modules)      [prompt_logic.py]
  (the topic guides; the core and the overlay only when the run
   does not load them from its cwd: claude_cli.discovered_memory)
       |
  _load_briefing_extract(msg)
  (entity-score obligations from briefing, return top-N matches)
       |
  _reply_scan_for(channel)             [reply_scan.py]
  (ONLY IF the "scan" module is detected: an inbox scan, "anything
   else?". The live reply queue, today's replies too, as the REPLIES
   THAT WAIT block with the rule to account for every row; a project
   room gets its project's rows and the count of the rest. Appended to
   the fresh prompt and the continuation alike)
       |
  _build_scheduling_context(needed_modules)
  (inline scheduling-rules.md + scheduling-preferences.json
   ONLY IF "scheduling" module is detected; with ea-config.json
   scheduling_digest on, a Claude turn gets the stamped digest in
   prompts/CLAUDE-scheduling-remote.md and a line naming the full file)
       |
  _needs_mcp(msg, needed_modules)
  (return False if task is self-contained: scheduling, polls,
   drafts, ledger ops -- saves MCP server startup + tokens)
       |
  _build_allowed_tools(use_mcp)
  (if use_mcp: MCP tools + Bash tools
   else: Bash tools only + --strict-mcp-config,
   no connector)
       |
  PROMPT ASSEMBLY                      [see Diagram 4 for full structure]
       |
  sudo -u ea-bot claude -p --model $MODEL   (prompt on stdin)
    --output-format stream-json --verbose --allowedTools "$TOOLS"
    --permission-mode dontAsk
  (every claude -p command line, here and in run-agent.sh, run-plugin.sh
   and the owner tools, takes its login flags from preprocessor/claude_cli.py:
   the CLI's bare-mode opt-out when it lists one, never --bare or a key)
  (via _run_claude_streaming(): Popen + line-by-line event parsing,
   logs tool_use/tool_result in real time, returns ClaudeResult dataclass;
   a watchdog stops the run at its limit with SIGTERM, which sudo relays)
       |
  parse JSON response: { "result": "...", "usage": {...} }
       |
  draft_events.read_since(offset)      Outlook drafts via the journal
                                       (graph_actions writes it in code;
                                        no stdout regex — see §3c)
  _claim_event_actions(               atomically claim the pending-*.json
      newer_than=run_started)          files THIS run staged (single
                                       object OR array form)
  _post_claimed_actions(...)           render each claimed action's
                                       :lock: block, failures isolated
       |
       +---- draft found? --> _post_send_confirmation()
       |                      (:lock: block with Send/Cancel)
       |
       +---- event action? --> _post_event_*_confirmation()
       |                       (:lock: block with action/Cancel)
       |
  reply_scan.unanswered / footer       a scan turn: each block row the
                                       reply neither named nor acted on
                                       gets a line under the reply,
                                       built in code
  post response text to Slack thread (chunked at 3000 chars)
  append usage footer
  swap reaction: :eyes: --> :white_check_mark:
```

---

## 4. Prompt Construction

What Claude actually sees. Two different compositions depending on path.

### 4a. Chat Bot Prompt (conditional, token-optimized)

```
  PROMPT
   |
   +-- 1. Static preamble
   |      "You are the EA agent responding to a real-time Slack message."
   |
   +-- 2. CLAUDE.md  [CONDITIONALLY STRIPPED]
   |      |
   |      +-- Always kept:
   |      |     Your role, Communication style, Slack channel info,
   |      |     Calendars and scheduling (overview), Autonomy tiers,
   |      |     Safety rules, Confirmation gate, Pre-send review,
   |      |     Rules 1-15, File locations, Data sources
   |      |
   |      +-- Conditional sections (kept only when module keyword matches):
   |            Module            Trigger keywords (prompt_logic.py)
   |            ~~~~~~            ~~~~~~~~~~~~~~~~
   |            "lor"           : "letter of rec", "reference letter", "letter case"
   |                              (or a thread about a letter) -> letters.md
   |            "polls"         : "when2meet", "doodle", "fill poll", "timeful"
   |            "reimbursement" : "receipt", "reimburs*", "expense"
   |            "snooze"        : "snooz*", "remind me", "schedule send"
   |
   |      Keywords match whole words and phrases (prompt_logic.has_keyword):
   |      "letter" is not found in "newsletter", "move my" not in "remove
   |      my". A keyword takes its plural; a trailing "*" marks a stem.
   |
   |      When a section is NOT needed, it's replaced with a one-liner:
   |      e.g., "Poll filling: ask-first. Detailed workflow loaded when relevant."
   |
   +-- 3. User profile (user-profile.json)
   |      Name, email, role, department, Slack channel
   |
   +-- 4. Briefing extract  [ENTITY-SCORED SUBSET]
   |      |
   |      +-- Top-N matching obligations
   |      |   (scored by person name, poll URL, keyword match)
   |      +-- Anti-hallucination warning (if no/low-confidence matches)
   |      +-- Pre-fetched inbox results  [CONDITIONAL, ~1-2s]
   |      |   When entities aren't matched in the ledger, _presearch_inbox()
   |      |   runs search-mail for up to 3 entities in parallel (ThreadPoolExecutor)
   |      |   and injects message IDs + subject + preview so the LLM doesn't
   |      |   waste a tool call searching during execution.
   |      +-- Pre-fetched email body  [CONDITIONAL, ~1-2s]
   |      |   When there's a high-confidence obligation match AND reply intent
   |      |   ("reply", "draft", "respond"), _prefetch_email_body() fetches the
   |      |   full email body (stripped HTML, max 5KB) so Claude can draft a reply
   |      |   in 1 tool call instead of 3. Only fetches top-1 match.
   |      +-- Merged availability (if scheduling/polls module needed)
   |      +-- Working hours
   |      +-- Matching deadlines
   |
   +-- 6. Skill instructions  [0-N skill .md files by keyword]
   |      Loaded by _detect_skill() keyword matching, whole words
   |      (prompt_logic.SKILL_SIGNALS):
   |        "reply to"        --> reply.md
   |        "letter", "lor"   --> compose-letter.md
   |        "fill poll"       --> fill-poll.md
   |        "archive"         --> triage.md
   |        "digest", "tldr"  --> thread-digest.md
   |        "rsvp"            --> rsvp-handler.md
   |        "deadlines"       --> deadline-watchdog.md
   |        "pipeline"        --> recruiter-pipeline.md
   |        "family schedule" --> family-sync.md
   |        "sync calendar"   --> calendar-bridge.md
   |        "claude handoff"  --> claude-handoff.md
   |          (or a plain request, "a file for the Claude app":
   |          asks_for_claude_file, which owner_words.is_handoff_ask
   |          reads too; context-export.md then stays out)
   |        "export this"     --> context-export.md
   |        "dispute"         --> dispute-tracker.md
   |      Multiple skills can load if message spans concerns.
   |      Interactive PLUGINS contribute their own triggers through
   |      plugin_registry.plugin_signals (a skill that moved out of
   |      skills/ into a plugin keeps its triggers this way).
   |
   +-- 7. Scheduling context  [ONLY IF "scheduling" module detected]
   |      +-- skills/scheduling-rules.md (full workflow), or with
   |      |   scheduling_digest on, on Claude, its stamped digest and path
   |      +-- scheduling-preferences.json (working hours, VIPs, overrides)
   |
   +-- 8. Task block
   |      Thread history (if reply) or user message
   |
   +-- 9. Tools documentation block
   |      Available CLI commands + usage examples
   |
   +-- 10. Efficiency rules
   |      Turn budget, forbidden reads, entity accuracy rules
   |
   +-- 11. OWNER_TEXT_RULE
          A draft is named by its recipient and subject, never by a draft
          id, a message id, a script verb or a script name. The scheduling
          prompt, the slim reply prompt and a resumed session's reminders
          carry the same line.
```

### 4b. Scheduled Agent Prompt (simpler, full-context)

```
  PROMPT
   |
   +-- 1. Preamble
   |      "You are running as the EA agent '<name>' at <timestamp>."
   |      + preprocessor warning (if stale briefing)
   |
   +-- 2. Skill file content  [SINGLE FILE, INLINED via cat]
   |      e.g., skills/morning-briefing.md (entire file)
   |
   +-- 3. File references  [PATHS ONLY -- Claude reads them via Read tool]
   |      +-- briefing-latest.json
   |      +-- CLAUDE.md
   |
   +-- 4. Output rules
   |      +-- Critical: only final turn's text is captured
   |      +-- Format anchor (:sunny: or :coffee: on first line)
   |      +-- Forbidden patterns (no meta-commentary)
   |      +-- Workflow order: read data -> update state -> write output
   |
   +-- 5. Allowed tools  [FULL SET, unconditional]
          All MCP tools + all Bash wrappers + Read/Write/Edit + Web
```

---

## 5. Approval Gate Flow

How button-required actions move from Claude's intent to actual execution.

### Email Send Flow

```
  Claude subprocess                Bot (ea-chat-bot.py)           Slack UI
  (runs as ea-bot)                 (runs as the owner)             (user)
  ~~~~~~~~~~~~~~~~~~~~             ~~~~~~~~~~~~~~~~~~~~            ~~~~~~~~

  create-reply
  --message-id X --body Y
  (or create-draft)
       |
  Draft saved in
  Outlook Drafts
  (no external effect)
       |
  subprocess exits -------->  draft-events journal (§3c)
                              (Gmail MCP: output scan)
                                    |
                                    v
                              _post_send_confirmation()
                              Fetch draft from Outlook
                              Build Block Kit :lock: msg
                              showing To/CC/Subject/Body
                                    |
                                    v
                              :lock: Confirm send  ------>  User reviews
                              [Send] [Cancel]               full email text
                                                                 |
                              handle_approve_send()  <-----------+
                              (ActionEvent from the        (clicks Send)
                               frontend: Socket Mode
                               click, or a click in
                               the web chat)
                              _verify_button_user()
                                    |
                                    v
                              _execute_send()
                              1. preflight-check (empty body?
                                 missing recipients? Teams link?)
                              2. request-confirm --> one-time token
                                 (owner-private pending-confirmations.json,
                                  30-min TTL, file-locked)
                              3. send-draft --confirm-token <token>
                                 (validated at CLI + library layers)
                                    |
                                    v
                              :white_check_mark: Sent.
                              Update Slack confirmation block
```

### Calendar Event Flow

Same pattern: Claude writes `pending-event.json` (create),
`pending-event-update.json` (reschedule), or
`pending-event-delete.json` (delete) --> bot claims the file -->
posts :lock: block --> user clicks --> bot issues token --> bot executes.

Any staged payload may hold a single object or a JSON ARRAY. The array
form fans out to one `:lock:` button per entry, posted together in one
pass, and every entry keeps its own click gate. Two OPTIONAL keys are
honoured on any staged payload: `thread_ts` and `channel`, which pin the
confirmation to the conversation that asked for it. They are routing
only -- `_post_staged_action` strips them before building the action, so
they never reach the event or the send.

A create entry with `"calendar": "<Google account>"` (an address in the
profile's `calendar_accounts`, or a Google key from
`scheduling-preferences.json`) goes on that Google calendar.
`_google_calendar_account` resolves it when the card is posted; an
unknown name, or a guest with no email address, refuses the card with a
line in the thread. The click mints a `create_google_event` token bound to
the account, the title and the guests (`event_guests.confirm_key`) and
runs `google_calendar_client.py create-event` with it and the same repeat
flags, and the client refuses every calendar but EA-Managed without that
token. Google mails the guests. The update and delete files take the same
key: the Reschedule or Delete click mints `update_google_event` or
`delete_google_event` bound to the account and the event id (an update
that names guests binds them too) and runs the client's `update-event` or
`delete-event` with `--email` and the token. A Google patch replaces the
whole guest list, so the client reads the event and keeps the entry, and
so the answer, of each guest who stays (`event_guests.merged`).
Without a token those verbs edit EA-Managed only, and the mediation
carve-out never passes a request that carries one.

The card shows what the click sends. A Create card carries every
attendee and the whole event text as the calendar gets it
(`_invite_body_as_sent` adds the join block of an online invite). A
Reschedule or Delete card is built from the bot's own read of the event
(`_read_calendar_event`: `graph_actions.py get-event`, or the owner-only
`google_calendar_client.py get-event`), with the staged change shown as a
difference, and the payload keeps the read's fingerprint. At the click
`_event_unchanged_since_card` reads the event again; on a failed read, a
missing fingerprint or a different one, the executor mints no token,
replaces the card with a status line and posts a new card
(`_recard_event_change`). A Google change carries the etag of that read
(`--if-version`), so Google refuses the write when the event has another
one, and the same new card follows. A card that names no new time says
Change instead of Reschedule, and a staged change that leaves the event
as it is gets no card. A card that cannot show all of it in one message
has only Cancel (`_withhold_event_approval`).

### Deferred Send Flow (`:lock:` Schedule)

The LLM cannot call `schedule-send` (denied in
`scripts/disallowed-tools.txt` and in `mail_mediation.GATED`) and cannot
call `request-confirm` to mint itself a token. It STAGES
`~/.ea/state/pending-schedule-send.json` with `draft_id`, `send_after`
(ISO), `description`, optional `ledger_id`, and the routing keys.

```
  LLM stages pending-schedule-send.json
       |
  claimed (atomic rename) by the dispatch scan, or by
  _pending_events_poller once it is old enough
       |
  _post_schedule_send_confirmation()  -->  :lock: [Schedule] [Cancel]
       |
  owner clicks  -->  handle_approve_schedule_send()
       |
  _execute_schedule_send():
    0. re-read the draft; its content fingerprint must equal the one
       the Schedule card stored (owner-private registry), else a new card;
       a draft whose whole text does not fit in one card is refused (that
       card has no Schedule button)
    1. preflight-check on the draft (it fires unattended, so this
       matters MORE here than on an immediate send)
    2. request-confirm --fingerprint FP --> one-time token (30-min TTL)
    3. graph_actions.py schedule-send --confirm-token <token>
         a. validate send_after parses as ISO, and the key is readable
            (both BEFORE the one-time token is consumed, so a missing
             key does not burn an approval)
         b. consume the one-time token; re-read the draft, FP must match
         c. scheduled_sends.make_send_token(draft_id, send_after, FP)
            -> HMAC-SHA256 (payload v2) keyed by
               ~/.ea/auth/scheduled-send-hmac.key (owner-only)
         d. scheduled_sends.py add --fingerprint FP --confirm-token=<HMAC>
    After step 3 began, only a clear answer decides: "Scheduled", "already
    scheduled" with its time when an earlier press queued the same mail, or
    "Not scheduled" for a refusal. With no answer, an empty one or one that
    cannot be read, the card says that it is not known (_SCHEDULE_UNSURE)
    and nothing is queued again by itself.
       |
  */5 cron: scheduled_sends.py check (runs as the owner)
    re-verifies the HMAC over (draft_id, send_after, FP) before touching
    the Graph token; a queue entry ea-bot edited, re-timed, re-pointed or
    copied onto another draft fails and is dropped with a Slack alarm;
    then re-reads the draft and drops the send (alarm, nothing sent) when
    its content no longer has FP; a v1 entry is dropped too. The re-read
    and the send run under the draft's lock (draft_lock.py), which the
    mail mediator also holds around every draft-changing verb, and an
    owner-side graph_actions or gmail_client run of one takes itself
```

One human click authorises one draft at one time. See security-model.md
Layer 3 for why the signature, not the queue file, is the authority.

Events created through `graph_client.create_event` carry `showAs: "busy"` in
the Graph payload. Colleagues read the user's Outlook free/busy before
proposing a time, so an event that landed as Free would be invisible to the
people the event exists to inform. Graph defaults new events to busy today;
the payload now says so. `isOnlineMeeting` stays `False` in the same payload
to keep Teams from auto-attaching.

### Recurring series

A semester of lectures used to be N separate `create-event` calls with N
buttons, so it never made it onto the calendar at all. One event object can
now describe a whole series:

```
  pending-event.json (flat keys, alongside subject/start/end/...)
    "repeat":          "weekly" | "daily"
    "repeat_days":     "TU,TH"          weekly only, two-letter codes
    "repeat_interval": N                every N weeks/days (default 1)
    "repeat_until":    "YYYY-MM-DD"     last date of the series
    "repeat_count":    N                occurrences (alternative to _until)
       |
  _repeat_fields()          pulls the present keys out of the event dict
  _repeat_summary()         renders "weekly on TU,TH until 2026-12-03"
       |
       v
  :lock: block gains a "Repeats:" line, and the values ride along in the
  button payload so the click has everything it needs
       |
  user clicks Create
       |
  _execute_event_create() forwards them as --repeat / --repeat-days /
  --repeat-interval / --repeat-until / --repeat-count
       |
  graph_actions.cmd_create_event
    1. no --confirm-token?          -> BLOCKED  (unchanged, still first)
    2. _recurrence_from_args()      -> BLOCKED on a bad flag combination
    3. _validate_and_consume_token() -> token spent HERE
    4. graph.create_event(recurrence=...)
```

`start`/`end` describe ONE occurrence, so `_recurrence_from_args` rejects a
start and end on different days: that would turn a 2-hour lecture into a
15-week block. `graph_client.parse_repeat_days` maps `TU,TH` to Graph's
weekday names and raises on an unknown code, and `build_recurrence` assembles
the `{pattern, range}` object, resolving `repeat_until` to an `endDate` range
and `repeat_count` to a `numbered` range in the user's timezone.

The order in that gate list carries a safety property. Recurrence validation
sits after the no-token BLOCK and before the token is consumed, so a typo in
`--repeat-days` returns an error with the one-time approval still unspent and
the user can click Create again on the same block. With no `--repeat` flag,
`create-event` behaves as it always has.

The array form and the recurrence keys answer different questions: use the
array for events that differ, and one repeating event for a fixed weekly
pattern.

### Staged actions and the claim protocol

These staging files carry an action from a Claude run to a `:lock:` block,
a room or a link (`STAGED_ACTION_FILES` in `ea-chat-bot.py`):

| Key | File | Sweeper set |
|---|---|---|
| `event_create` | `pending-event.json` | `CALENDAR_ACTION_FILES` |
| `event_update` | `pending-event-update.json` | `CALENDAR_ACTION_FILES` |
| `event_delete` | `pending-event-delete.json` | `CALENDAR_ACTION_FILES` |
| `schedule_send` | `pending-schedule-send.json` | `SCHEDULE_ACTION_FILES` |
| `open_channel` | `pending-channel.json` | `CHANNEL_ACTION_FILES` |
| `rename_project` | `pending-rename.json` | `CHANNEL_ACTION_FILES` |
| `publish` | `pending-publish.json` | `PUBLISH_ACTION_FILES` |
| `google_signin` | `pending-google-signin.json` | `GOOGLE_SIGNIN_ACTION_FILES` |

Each card an enabled plugin declares adds its own pending file as
`plugin_card:<plugin>:<card>` in `PLUGIN_ACTION_FILES` (docs/plugins.md).
A plugin can never take one of the files above.

Three consumers want those files: the mono lane's post-run scan, the
resident lane's post-turn scan, and the out-of-band sweepers. Until
2026-08-22 all three did a non-atomic `exists() -> read_text() ->
unlink()`, so the sweeper stole a live dispatch's event mid-turn and
posted its button at the channel root, and the read/unlink gap could
publish two live buttons for one event (audit B3b-01, B3b-02, B6-04).

**ONE OWNER, taken by an atomic rename:**

- `_claim_staged_file(name, min_age_s, newer_than)` `os.rename`s
  `state/<name>.json` into `state/event-claims/<name>.<pid>.<uuid8>`.
  The rename IS the claim: on POSIX exactly one racing consumer wins,
  and the winner then works from the inode it validated. Nothing ever
  deletes `state/<name>.json` by name again, so a delete can no longer
  destroy a newer staged write nobody has read.
- `_claim_event_actions()` claims EVERY eligible file in one pass (the
  old scan returned on the first hit and left the rest to the racing
  poller, B3b-20b) and tags each action with `_route` (the payload's
  `thread_ts`/`channel`) and `_mtime`.
- `_recover_abandoned_claims()` re-opens claim files whose owner died
  mid-post, so a bot restart cannot strand a staged action inside the
  claims directory.
- `_post_staged_action()` renders every kind, shared by all three
  consumers so the lanes cannot drift apart in what they show.
  `_post_claimed_actions()` wraps it per-action so event 2 of 3 failing
  cannot swallow event 3.

**Age gates.** A dispatch claims with `newer_than=<its own run start>`:
a file written before its turn began belongs to whoever wrote it. The
sweepers claim with `min_age_s` instead -- `EVENT_SWEEP_IDLE_AGE_S = 120`
when nothing is running, `EVENT_SWEEP_BUSY_AGE_S` when a dispatch
is live, `ROOM_TIMEOUT_SECONDS + 300` (longer than the turn ceilings,
`TIMEOUT_SECONDS` and `ROOM_TIMEOUT_SECONDS`, and the resident 420 s
await). So the sweeper is a FALLBACK for aged orphans, never a competitor.

```
  WRITER                       CONSUMER                          RESULT
  ~~~~~~                       ~~~~~~~~                          ~~~~~~

  Claude, inside a Slack  -->  _claim_event_actions(              :lock: in the
  dispatch                       newer_than=run start)            originating
                               (post-run, immediate)              thread

  cron agent / plugin /   -->  _pending_events_poller() for       :lock: routed
  maintenance shell            calendar + schedule_send;          by the payload's
                               _plugin_cards_poller() for         thread_ts, else
                               plugin cards (60s tick, age-gated) by the dispatch
                                                                  that was live
                                                                  when it was
                                                                  written, else
                                                                  channel root
```

Attribution beats the old `thread_ts=None`: a payload carrying
`thread_ts`/`channel` is posted there; failing that,
`_dispatch_that_could_have_written(mtime)` finds the single dispatch that
was running when the file was staged. Only a genuinely orphaned file
lands at the channel root. Every staged file belongs to exactly one
sweeper set, so a file written outside a dispatch can never sit on disk
with no buttons -- the 2026-08-04 silent drop this protocol exists to
prevent (pinned by `tests/test_schedule_send_flow.py`).

What does not move: the sweepers widen the set of writers that can raise
a confirmation. Approval still requires a click from the verified channel
owner, the token is still minted only by bot code after that click, and
`graph_actions.py` still refuses an untokened create/update/delete/send.

### The EA-Managed calendar and the protection reconciler

The EA-Managed calendar is the transparent rule store for scheduling:
every day/time preference is a visible, draggable event there rather
than a config value or a remembered instruction. Three kinds of event
live on it:

1. **Tokens** (`wh`/`nm`/`p0`/`p1`/`p2`/`wr`), hand-placed by the user.
   The solver reads them live each run; there is no config fallback.
   Full vocabulary in [SCHEDULING.md](SCHEDULING.md) and
   `skills/scheduling-rules.md`.
2. **Auto-holds**: non-token events the assistant creates to reserve
   proposed times. Reclaimable by design.
3. **`[auto]` mirrors**, written by
   `preprocessor/calendar_reconciler.py`: one for every timed
   commitment found on the real calendars (a recurring mirror per
   series, a single one per one-off meeting), whose token level
   declares that commitment's priority, and the solver uses that level
   in place of the raw event (`p0` immovable, `p1` blocks but offerable
   in relaxation, `p2` a penalty only, `[note]` free time). Level
   defaults come from the meeting shape (zero other people `p0`, 1:1
   inside the institution `p1`, 1:1 outside it `p0`, group `p0`, not accepted `p2`, family
   calendar `[note]`); a level on the source title wins; a deleted
   mirror returns as a `[note]`. Levels belong to the user afterward:
   the reconciler preserves level edits and manages times only.

The reconciler exists because protection used to live in inference. A
recurring, zero-attendee, shown-as-busy timed event (a lecture, a focus
block) is a standing commitment, and the movability heuristic once
classified that same shape as an offerable 1:1. The reconciler makes
the protection declarative: Exchange is scanned first through
`graph_actions.py` subprocesses (the mediated path that works for
ea-bot), then the blocking Google calendars; the same commitment on two
calendars is deduped by its weekly time signature, and the mirror is
anchored to the source series id, which is written into the mirror's
description together with the rule name.

Lifecycle is source-anchored. A moved series retimes its mirror; a
deleted series removes it; a single cancelled source instance cancels
the matching mirror occurrence, so a holiday-cancelled lecture releases
that afternoon. The user deleting a mirror is detected through
showDeleted tombstones, appended to `scheduling-decisions.json` as a
release decision, and never recreated. Safety properties: events
without the `[auto]` marker are never touched in either direction; a
failed source fetch (or a `calendar-view` response missing
`series_master_id`, the stale-code signature) freezes that source's
mirrors, because an outage and a mass cancellation are
indistinguishable from here; and Google-normalized RRULEs are compared
semantically so storage rewrites do not plan phantom retimes.

The reconciler sits OUTSIDE the confirmation-gate flow
above: it runs owner-side on cron (`7,37 * * * *`), writes only to the
attendee-less EA-Managed calendar (no invites can be sent), and its
write path is not a model-invocable tool. Every applied change posts
one summary to Slack, warning-prefixed only when protection decreased.
Dry-run is the default CLI behavior; `--apply` is required to write.
The mirrors also feed poll filling: when answering a Doodle or
When2Meet, `p0` overlaps are unavailable outright and `p1 [auto]`
overlaps are the overbook candidates offered for approval, so the
movability policy the user can read on the calendar is the same one
every scheduling surface applies.

### EA-Managed calendar writes (un-gated by design)

`update-event` and `delete-event` on `google_calendar_client.py` edit the
EA-Managed calendar with no confirmation token. That calendar is the
assistant's own rule store: preference tokens (`wh`/`nm`/`p0`/`p1`/`p2`/`wr`)
and attendee-less holds. Nothing on it mails anyone when it moves, and
`calendar_reconciler.py` already rewrites it on a 30-minute cron, so a human
in the loop adds nothing.

Both verbs call `_require_ea_managed()` first and refuse any other calendar
id, returning a hint pointing at `pending-event-update.json` /
`pending-event-delete.json`. That keeps them from becoming a path around the
button gate for real meetings, where a move or a cancellation notifies
attendees. The library write functions repeat the check themselves: any
other calendar needs a process-local approval the CLI mints after it has
consumed the button token, and an un-gated move or delete reads the event
first and needs no attendees and EA-Managed as its organizer.

Which calendar is EA-Managed: on the owner side (the mediator, its
children, the reconciler, and any process not known to be the resident)
the id and account in the owner-private `calendars.json`, and no calendar
write without that file or without an account in it; on the resident side the copy in
scheduling-preferences.json, a hint for the shim's pre-check.

`list-ea-managed` exists because the mutating verbs need an event id and
`get_events` returns solver-shaped availability with the ids dropped.

Until 2026-08-05 these verbs did not exist at all, while the bot's scheduler
tracer already listed them — so the assistant would try to move a hold, find
no such command, and report a permissions problem it did not have (the
account holds `owner` on the calendar).

---

### Action Gating Summary

```
  BUTTON-REQUIRED (code-enforced, cannot be promoted)
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
  Action                     Token validated at        Trigger
  ------                     ------------------        -------
  send-draft                 graph_actions.py +        :lock: Send button
                             graph_client.py
  create-event (with         graph_actions.py +        :lock: Create button
   attendees; an Outlook      graph_client.py           (one per event; a
   event with none is                                   series is one button)
   created by the bot at
   once, same token check)
  create/update/delete-     google_calendar_client.py :lock: Create /
   event on a Google          (token bound to account,  Reschedule / Delete
   calendar ("calendar"       title or event id, and    (staged with
   key; not EA-Managed)       guests)                   "calendar": <account>)
  update-event               graph_actions.py +        :lock: Reschedule button
                             graph_client.py
  delete-event               graph_actions.py +        :lock: Delete button
                             graph_client.py
  schedule-send              graph_actions.py +        :lock: Schedule button
                             graph_client.py

  UNGATED (Claude calls directly via Bash)
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
  create-draft, create-reply, update-draft, delete-draft
  get-message, get-conversation, search-mail, list-mail,
  get-event, calendar-view
  get-attachments, download-attachment, attach-file
  scan-attachments (not mediated: it runs as the resident and fetches
                        through get-attachments and download-attachment,
                        attachment_reads.py)
  resolve-contact, preflight-check, create-todo
  archive-message / archive-conversation (usually via ledger close)
  snooze-message, wake-snoozed
  scheduling_engine.py (propose-meeting, validate-draft,
                        log-decision, review-patterns)
  style_profiles.py sync (a Sent Items read in mail_mediation.SAFE,
                        run owner-side; get and stats read the local
                        database in place)
  google_calendar_client.py (get-events, list-ea-managed: plain reads in
                        mail_mediation.SAFE; create/update/delete-event pass
                        ONLY via the EA-Managed carve-out, which checks the
                        --calendar-id in mail_mediation on both the ea-bot
                        shim and the owner-side mediator, and is refused a third
                        time by _require_ea_managed in the client)
  gmail_client.py (search, get-message, get-thread, get-draft,
                        create-draft, update-draft, delete-draft,
                        list-attachments, download-attachment — all in
                        mail_mediation.SAFE; send-draft stays GATED behind
                        the :lock: Send button. download-attachment's
                        --output goes through the same OUTPUT_FLAGS staging
                        as the graph_actions twin)
  mail_actions.py describe-attachment (an image on a message, inline ones
                        included, fetched owner-side and read as text by
                        the local image model, remote_llm.image_model, its
                        resize in a child as the resident (mail_images.py);
                        on a mediator thread of its own, ASYNC_VERBS. With no
                        model it answers need and, outside sealed mail,
                        saves the image to its staged --output)
  mail_actions.py ask (one question about a message or a thread,
                        answered owner-side by the local model from the
                        full text, forwards included; facts-level mail
                        answers nothing, kept mail in the model's own
                        words; ASYNC_VERBS)
  poll_filler.py (read-poll, fill-poll)
  booking_link.py (read, propose: cal.com/Calendly open slots over a public GET,
                        fed to propose-meeting; it has no booking verb)
  ledger.py (add, update, close, list, search, stats)
  project_store.py, style_profiles.py
  fetch_url.py, email_to_pdf.py
  doc_text.py (read-only text of a .docx, .xlsx, PDF or text file under ~/.ea)
  doc_write.py (a .docx from markdown, an .xlsx from CSV rows or a template)

  MCP TOOLS (ENUMERATED -- no wildcards anywhere)
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
  Until 2026-08 run-agent.sh granted `mcp__claude_ai_Gmail__*` and
  `mcp__claude_ai_Google_Calendar__*`. Those globs also matched
  send_message / reply / forward / trash_* / create_event /
  update_event / delete_event / respond_to_event -- none of which the
  confirm-token gate, mail_mediation (it only sees Bash shell-outs) or
  the deny list could stop. Every grant is now spelled out. Keep
  run-agent.sh's MCP_GMAIL / MCP_GCAL / MCP_SLACK blocks and the bot's
  `_MCP_TOOLS` in sync; the resident pane has no allow list (bypass
  mode) and relies on scripts/disallowed-tools.txt alone.

  Gmail (4, read):
    search_threads, get_thread, list_drafts, list_labels
    (there is no read_message on the live connector -- reads come back
     through get_thread. create_draft and update_draft are in
     scripts/disallowed-tools.txt: create_draft rewrote every link as a
     google.com/url?q= redirect. Gmail drafts go through gmail_client.py)

  Google Calendar (4, READ-ONLY -- run-agent.sh only):
    list_calendars, list_events, get_event, search_events
    (suggest_time is deliberately omitted: scheduling_engine.py is the
     only sanctioned source of proposed times. The chat bot and the
     resident grant NO gcal MCP at all -- they use
     google_calendar_client.py via Bash, because the MCP gcal tools are
     unreliable in subprocess environments.)

  Slack (3, READ-ONLY -- write via bot output):
    slack_read_channel, slack_read_thread, slack_read_user_profile

  Denied outright in scripts/disallowed-tools.txt (all lanes):
    Gmail send_message / reply / forward / trash_message /
    trash_thread / mark_*_spam; every Google Calendar write verb;
    Slack send_message / send_message_draft / schedule_message

  Disabled when _needs_mcp() returns False (per-thread lane only):
    scheduling ops, poll filling, draft revisions, ledger-only tasks
    (saves MCP server startup cost + token overhead)
```

---

## 6. Preprocessing Pipeline (`preprocess.py`)

Runs before Claude, consumes zero Claude tokens.

```
  preprocess.py --mode <mode>
       |
       +--- graph_client.py -----> Outlook inbox (last 48h)
       |                           Outlook sent (last 7d)
       |                           Outlook calendar (today + 7d)
       |                           Outlook drafts
       |                           Outlook working hours / mailbox settings
       |
       +--- google_calendar_client.py --> Google Calendar #1 (today + 7d)
       |                                  Google Calendar #2 (today + 7d)
       |
       +--- slack_reader.py -----> Slack channel (last 24h messages)
       |
       +--- ledger.py (SQLite) --> Open obligations
       |                           Stale obligations (no action > N days)
       |
       +--- config files --------> autonomy-tiers.json (the owner's copy)
       |                           scheduling-preferences.json
       |                           preprocessor-config.json
       |                           vip_senders.txt
       |                           group-senders.json
       |                           deadline-senders.json
       |
       v
  ANALYSIS (all Python, zero tokens)
       |
       +--- detect_dropped_threads()     new inbound with no reply
       +--- detect_needs_response()      emails signaling response expected
       +--- detect_scheduling_requests() availability / meeting requests
       +--- detect_unreimbursed_travel() unreimbursed trip findings
       +--- detect_deadlines()           upcoming deadline items
       +--- detect_pending_rsvps()       unanswered event invitations
       +--- detect_noisy_group_threads() group reply-all chains
       +--- compute_merged_availability() free slots across 3 calendars
       +--- analyze_writing_style()      per-contact greeting/closing/tone
       +--- enrich_with_attachment_hints() PDF attachment text extraction
       |
       v
  briefing-latest.json
  {
    "mode": "full-daily",
    "new_dropped_threads": [...],
    "new_needs_response": [...],
    "new_scheduling_requests": [...],
    "travel_reimbursement": [...],
    "deadline_items": [...],
    "pending_rsvps": [...],
    "recent_chat_messages": {...},
    "availability_merged": [...],
    "todays_events": [...],
    "tomorrows_events": [...],
    "writing_style": {...},
    "open_obligations": [...],
    "stale_obligations": [...],
    "working_hours": {...}
  }
```

**Modes** (`MODES` in `preprocess.py`):
- `full-daily`: Delta briefing (new items only) for morning/afternoon
- `full-weekly`: Complete briefing for weekly audit (resets delta tracking)
- `scheduling-check`: Preprocessor-only, posts scheduling alerts to Slack
- `priority-check`: Preprocessor-only, posts priority email alerts: what
  fires is `priority_alerts.mode` (people and flags by default, all, or
  off, which reads no mail), and each alert says why
  (`preprocessor/priority_alerts.py`)
- `intake-check`: Preprocessor-only and SILENT -- intraday capture of
  ordinary needs-response mail into the ledger, so an item does not have
  to wait for the 4 AM full-daily to exist. Writes `intake-latest.json`.

---

## 7. Process Isolation

**Owner services off the ea-bot tree (2026-09-28).** The bot and mail
mediator run as the owner but must not trust anything ea-bot controls.
`deploy/harden-permissions.sh` (a required install step, SETUP.md "Hardening")
runs both services from `/opt/ea-system` (parent root-owned) with the
interpreter from the owner's private home and `EA_MODEL` from an owner-owned
`~/.ea-private/bot.env`, not ea-bot's `.env`. State writes use `atomic_io`
(random temp names, so an ea-bot symlink cannot redirect them). Logs written
only by owner processes (crons, agents, plugins, sentinel, the mediator,
cost) go to `~/.ea-private/logs` via `log_paths.owner_log_dir()`; logs an
ea-bot process writes stay in the shared `~/.ea/logs` (`fetch-url.log`,
`missed-closures.log`). `ea-doctor` checks the service hardening. Full
rationale: docs/security-model.md, "Owner services off the ea-bot tree".


```
  +-----------------+          +-----------------+
  |  owner (you)    |          |  ea-bot (service)|
  |                 |          |                  |
  | ea-chat-bot.py |  sudo    | claude -p ...    |
  | (bot process)   | -------> | (LLM subprocess) |
  | run-agent.sh    |          |                  |
  |                 |          |                  |
  | Has access to:  |          | Has access to:   |
  |  - Everything   |          |  - Source (read)  |
  |  - Slack API    |          |  - State (read/   |
  |  - Issue tokens |          |    write)         |
  |  - Click-gate   |          |  - Config (read/  |
  |                 |          |    write)         |
  |                 |          |  - Auth: NONE     |
  |                 |          |  - NOT owner home |
  +-----------------+          +-----------------+

  ea-bot CANNOT:
    - Modify source code (.py, .md, .sh) -- OS permission denied
    - Generate confirmation tokens -- only bot code can
    - Click Slack buttons -- clicks arrive only on the bot's own
      Socket Mode socket (app token, owner-only) and must carry the
      owner's user id; the web chat serves its buttons only to the
      owner's signed-in devices
    - Access owner's home directory -- chmod o-x
    - Run arbitrary Python -- allowedTools whitelist
    - Read the mail tokens or send mail: owner-only 0600; read/draft
      go through the owner-side mail mediator, send/mutate refused (Layer 5)
```

Since 2026-07-13, ea-bot has **no** direct access to the Graph/Google
tokens (they are owner-only `0600`). The LLM's SAFE verbs (search, read,
draft) are forwarded to the owner-side `ea-mail-mediator` service that
holds the tokens; GATED verbs (send, calendar mutate) are refused at the
ea-bot shim and again, server-side, at the mediator. The scheduling solver
(`scheduling_engine.py`) is mediated the same way: it reads calendars but
never sends, so under mediation it runs owner-side with the token instead of
faulting when ea-bot cannot read the cache at `import graph_client`. One
scoped exception is un-gated: attendee-less holds on the dedicated
EA-Managed calendar (a personal block that emails no one). See
[security-model.md](security-model.md) Layer 5 and
[mail-mediation-spec.md](mail-mediation-spec.md).

On-demand public web access also uses this queue (`web_browser.py
read|fill|submit`), but the mediator drops to `ea-bot` before starting the
browser. It supplies a clean environment and a fresh browser context, not
owner credentials or a saved login. Each HTTP request, redirect and
subresource goes through the existing public-address policy and pinned
DNS; WebSockets, service workers and downloads are blocked. Uploads are
confined to the existing file roots. Codex's sandbox retains no network
access. Live prompts name this tool even when the latest message has no
URL, covering email-discovered links and retries missed by prefetch.

The other tools a Codex turn needs the network for take the same route
(`mail_mediation.RESIDENT_NET`): a page fetch (`fetch_url.py`), a booking
link read, the site, Overleaf and doc-review git steps, and a plugin's own
script through `plugin_run.py`. Only a command inside the sandbox forwards
one; the mediator runs it as `ea-bot` with an environment it builds, in
the turn's working directory, under the resident's egress policy, four at
a time, with a time limit. None holds an owner credential, so none is in
the mediator's owner table, and the gated publish and push verbs are not
among them. A plugin script runs only when the plugin tool grants and the
deny lists give a Claude turn the same command line. A ghost run forwards
a page read only. docs/codex-harness.md ("The network") has the table.
Fill and submit first stage `pending-browser.json`. The bot shows the
exact plan on an owner confirmation card, then mints a one-time token
bound to its URL, answers, upload hashes and HTTPS origins. The mediator's
model-requested workers receive no approval token and can only stage;
the owner-click executor drops to the resident and verifies the token
before data entry. Upload bytes are checked against their reviewed hashes.
After data entry begins, every request must stay on an approved HTTPS
origin. Submission also requires an observed completion message. A missing confirmation or a
submission timeout is an unknown outcome, never an automatic retry. The
existing autonomy tiers and button gates still govern external actions.

The same boundary carries deck hosting. The deck tool itself (scaffold,
lint, build, render, PDF) is a plugin, not core: every owner builds
slides their own way, so the core keeps only what crosses the user
boundary. ea-bot builds in its own workspace against the owner's tree,
read through a read-only bind mount at `/srv/ea/presentations`; the
build, the loopback static server and the PDF are ea-bot's; the
`tailscale serve` route is a mediated verb (`preprocessor/deck_serve.py`,
re-validated owner-side: EA port range, ea-bot-owned listener, no
takeover, no Funnel) reached through the PATH shim
`scripts/deck-bin/tailscale`. The result is a tailnet-only URL; there is
no funnel verb anywhere in the EA. `deploy/enable-deck-builder.sh`
installs the mounts, node for ea-bot, linger and the mediator restart,
and reports whether ea-bot can read the theme a plugin's `deck.theme`
names.

---

## 8. Dispatch Instrumentation (`dispatch_log.py`)

Structured logging of every message dispatch decision. Not a feedback
loop — measurement for precision analysis. The user reviews data and
decides what to promote/intercept/pre-fetch.

```
  Message dispatched
       |
  dispatch_log.py records:
    - path: claude_single, or quick for a message answered in code
      (quick_answers.py: its action, what it did, the time to the answer
      and the conversation's hash; flagged user_correction when his next
      message corrects it or he taps Not done on it); handler,
      fast_reschedule and claude_multi in rows from before the
      session-per-thread lane
    - entities extracted + ledger match score + gap to runner-up
    - briefing IDs injected into prompt
    - Claude tool calls (name, elapsed, args summary)
    - redundant searches (Claude searched for data already in prompt)
    - used_preloaded_ids (Claude referenced pre-injected Message IDs)
    - outcome: draft, event, ledger op, user correction
    - auto-classified category
    - the prompt's size by part (prompt_size.py): lane, total bytes,
      and each part's bytes (operating file, overlay, each guide and
      skill, user rules, indexes, thread history, briefing, tools,
      wrapper); names and sizes only, never text
```

**Categories:**
| Category | Meaning |
|---|---|
| `handler-correct` | Python handler fired, no user correction |
| `handler-wrong` | Python handler fired, user corrected in thread |
| `claude-efficient` | Claude used pre-loaded IDs, minimal tool calls |
| `claude-redundant-search` | Claude searched for data already in prompt |
| `claude-needed-search` | Claude needed data NOT in prompt (pre-load gap) |
| `claude-complex` | Claude genuinely needed multi-turn reasoning |

**CLI:**
```bash
python3 preprocessor/dispatch_log.py stats           # Precision by category/path
python3 preprocessor/dispatch_log.py redundant       # What Claude searched unnecessarily
python3 preprocessor/dispatch_log.py gaps            # What we should pre-load
python3 preprocessor/dispatch_log.py recent          # Last 20 dispatches
python3 preprocessor/prompt_size.py report           # Prompt bytes per lane: median, p90, heaviest parts
```

The bot measures each chat turn's prompt where it assembles it
(`_turn_prompt`, the turn's prompt phase in `preprocessor/chatbot/turn_compose.py`): every lane names the parts its prompt carries,
and the text no part claims is the wrapper, so the parts sum to the
prompt. A fresh run in the deployed tree also counts the memory files
the harness loads by itself (`CLAUDE.md`, `CLAUDE.local.md`); a resumed
turn counts only the continuation it sends. The same record rides on the
turn's work record (`item_work.py`, meta `prompt_size`) and in one log
line per turn. The cron lanes assemble their prompts in `run-agent.sh`
and are not measured here.

**DB:** `~/.ea/state/dispatch-log.db` (SQLite, retained indefinitely)

---

## 9. Writing Style Measurement

Two components, split by the question they answer. Both measure sent
mail in Python and cost no Claude tokens; only the monthly
interpretation reaches a model.

**`style_profiles.py` — per contact, read at drafting time.**
SQLite at `~/.ea/state/style-profiles.db`. Three tables: `profiles`
(legacy running totals), `msgs` (one row per message), `snippets` (up to
3 real examples per contact). Aggregates are reduced from `msgs` on
read, not accumulated, because the questions that calibrate a draft
cannot be answered by a running total — a mean word count is dragged by
one outlier, and a last-write-wins `closing` column reports `Best` for
someone who signs off bare 84% of the time.

Ingestion is keyed per `(contact, sent_at)` and idempotent. Two feeds
overlap by design: `preprocess.py` folds each briefing's sent mail in as
a side effect (bodies are `bodyPreview`, capped at 255 chars), and a
weekly cron runs `sync --days 21` with real bodies, revisiting the same
window and upgrading rows in place. Every addressee of a thread up to
`MAX_CONVERSATION_RECIPIENTS` is credited; past that it is a broadcast
and no model for a draft to one person.

Quoted history, Outlook disclaimers and Zoom invite boilerplate are
stripped before any feature is extracted — invite text rides over the
signature on every hold and otherwise reads as the user's prose.

Mail the EA wrote is left out (`ea_written.py`). A sent message whose
text comes mostly from an EA body, in runs of three words or more, is
the writer's prose even after the user's edits; folded in, it teaches
the writer its own voice as the user's. The EA bodies come from
`draft_capture`'s store and the remote writer's logs. The first sync
that can read those logs reaches back `FIRST_PURGE_DAYS` once and
purges what the profiles already hold of such mail. The profile reports
contractions as guidance from the measured rate (`contractions`,
`contraction_rate`), not a yes/no flag, and a closing is at most four
words.

The database is resident space and every hosted lane reads it, so it
holds no text of mail kept from hosted models. The owner's write pass
asks `mail_privacy.row_decision` for each sent message's keep level; a
kept message gives the profile its numbers and its closing word alone,
and its sample and closing line go to the owner-private `style-kept.db`.
Each pass also moves out a contact the keep list or a rule keeps now,
with SQLite's secure delete on. `profile_for` puts the kept part back for
a reader `item_context.view` gives the whole of it: the local writer, or
a hosted reader in a chat turn the owner started with `chat_reads` at
`full`.

**`draft_capture.py`: what the user changed, not just what they write.**
`graph_actions.py` calls it on `create-draft`, `create-reply` and
`update-draft`, storing the EA-authored body under
`~/.ea/state/draft-bodies/`. `update-draft` overwrites (the baseline for
a diff is the last thing the EA wrote, not its first attempt) and
`delete-draft` drops the record (a discarded draft was never sent).
The owner's own edit is not the EA's: the bot runs the `update-draft` of
a Send card's Edit window with `EA_DRAFT_OWNER_EDIT` in that child's
environment (a mediated child, which runs a resident's request, drops
it). The capture then stays the EA's draft, nothing of his text is
written in resident space, and with the work record on his edit is kept
owner-side as an `edit` record (where `card`), which the outcomes join
reads to call the send `sent_after_edit`. The Send card is not affected:
its fingerprint, the one-time token and the registry read the draft from
the mail service.

Whatever the work record's switch, that edit also leaves an owner-private
record (`draft_owner.py`, `~/.ea-private/draft-owner-edits.json`): the
draft, its thread, when, and the words around each dash he typed, never
his text. A draft with that record keeps his text. `update-draft`,
`create-reply`'s reuse of the thread's draft (and its `--force`/`--to`
sibling) and Gmail's `update-draft` ask `draft_owner.check` first: a
scheduled lane, the reply queue's turn or any run he did not start
changes nothing and is told to say in one line whether a newer message
came in on the thread since his edit; a chat turn he started
(`item_context.owner_run`: the bot's owner-private registry of live turns
marks the run whose message he typed, `owner_staged.holds`) is told to
read his text first, and its write goes ahead once that run has read it
(`get-message`/`get-draft` of the draft where the lane gets its text, or
the writer's `--draft-id` revision, which reads it owner-side). His
revision is not a capture. The dashes he typed are his: the send-time
check does not block on them and the bot's dash backstop
(`EA_DRAFT_BOT_REWRITE`, the one bot write such a draft takes) leaves
them as typed. The drafting A/B does not swap the body of such a draft.

A capture for a thread kept from hosted models is not written in resident
space. In an owner process (the mediator's child runs every draft verb a
lane asks for) `capture` asks the draft's keep level
(`mail_privacy.row_decision` through `style_profiles._Keep`, the thread's
level and each recipient's included); below `full` the body goes to
`~/.ea-private/draft-bodies-kept.json`. The writer does not move it back:
only the remote briefing's own `create-reply` vouches for the local writer
(`EA_DRAFT_WRITER`), and a resident's request cannot prove its body is a
hosted lane's own, so an unknown writer counts as the local one. Owner
processes read both stores (`load_all`), so the style report's pairs,
`ea_written`, `draft_backtest` and `create-reply`'s provenance check are
unchanged; the style profiles' write pass moves out of the shared store
what a keep decision keeps now (`sweep_kept`).

The writer's body for such a thread never reaches a hosted lane either
(`email_writer.py`, "Where the body goes"). The local writer reads kept mail
in full; its body goes back to the lane (stdout and `--out`) only when the
mail gate does not change reads, or the thread, the draft and every recipient
read `full`, or the run is a chat turn the owner started with `chat_reads`
at `full`. Otherwise the writer runs the lane's own draft verb itself
(`mail_actions.py` in a child process that takes the draft lock and journals
the change as a lane's call does, with no owner claim), writes nothing to
`--out`, and answers with the draft id and a fixed line (`keep_gate.kept_line`
below Summary). The lane names the rows with `--ledger-id` on the writer. The
reply queue's Draft turn on such a thread gets the row's ids, not its notes,
and the bot clears every `reply-body*.txt` in the resident's state an hour
after it was written.

At harvest the captures are paired against sent mail on `conversationId`
— which survives the send, unlike the draft's own id — taking the
earliest message sent *after* the capture, with an exact-subject
fallback for a fresh draft that had no conversation yet.

Retention is one month, purged by the monthly harvest. These are a
shadow copy of outgoing mail, so they live exactly one cycle: long
enough to be learned from, not long enough to accumulate. The corpus
rates say how the user writes; these pairs say what they take *out* of
what the EA writes, which is the part a style guide keeps getting wrong.

**`style_analysis.py`: the whole corpus, monthly.**
Fetches ~90 days of sent mail with full bodies, reuses the same
extraction, and segments by audience (domain, with per-address
overrides in `~/.ea/config/style-audiences.json`). Snapshots to
`~/.ea/state/style-analysis/<YYYY-MM>.json`, diffs against the previous
month, and reports only movement past `DRIFT_FRACTION` on a segment with
at least `MIN_SEGMENT_MESSAGES` behind it.

Anything that moved is dispatched into the resident pane
(`resident_bridge.send`) with instructions to reconcile it against the
measured-voice section of `docs/ea/drafting-voice.md`. The measurement is deterministic;
deciding whether a drift is durable or a one-month artifact is not, and
that judgment is the only part that reaches a model. If the pane is
unreachable the digest posts to Slack directly, so a report is never
silently lost.

The report folder is resident space and the resident's hosted session
reads the report, so it holds no text of mail kept from hosted models.
The monthly run is an owner process: it asks the style profiles' keep
decision (`mail_privacy.row_decision` for each sent message, and the keep
list and the owner's rules for each address the draft went to) and
`item_context.view` for a hosted reader of a lane that runs on its own,
so `chat_reads` never applies. A kept pair stays out of
`draft_edits.most_edited` and `draft_edits.kept` counts it; with a local
model set up the owner's own model reads the kept pairs and its notes go
to the owner-private `style-analysis-kept.json` (`show`, run as the
owner, prints them). A kept message gives the corpus figures its closing
word alone. Each run first sweeps the saved reports: a pair the decision
keeps now comes out, and a report saved before the decision has its
closing lines cut to their closing words once (`keep_checked`).

The before and after texts in `most_edited` live one cycle: the same
owner pass at the start of the next run takes `drafted` and `sent` out of
every saved report and keeps the figures, the subject and the recipients.
With the work record on, the owner's run first keeps every pair there for
good, kept mail's included: an `edit` record (where `sent`, the draft and
the sent text as blobs, the thread and rows, the keep level, the figures,
and `edited_in_card` for a draft the owner changed in its Send card), each
pair once. With the work record off the texts go and nothing keeps them.

```bash
python3 preprocessor/style_profiles.py get --contact name@example.edu
python3 preprocessor/style_analysis.py run [--dispatch] [--corpus dump.json]
python3 preprocessor/style_analysis.py show
```

---

## 10. Personalization (`preferences.py`)

The judgment that makes the EA one user's assistant (what to surface, what
to skip, who they are eligible for, how high the bar sits) has one home:
`~/.ea/config/preferences.json`, a store of scoped rules in the user's own
words (`kind`: instruction, prefer, avoid, fact; `scopes`: `*`, `briefing`,
`mail-triage`, `funding`, `newsletters`, `newsletters:<list>`, `scheduling`,
`drafting`, `manuscripts`) plus a calibration log of how past runs landed.
Before 2026-09-01 that judgment was hardcoded into skills (the briefing's
compliance-noise rules), written as CLAUDE.md prose, or held only in a
developer's memory, so a correction was a commit and a deploy.

```
  skill.md  <!-- scopes: briefing, mail-triage -->      plugin.json "scopes": [...]
       |                                                         |
       v                                                         v
  run-agent.sh ---- preferences.py render --skill ----> appended to SKILL_CONTENT
  run-plugin.sh --- preferences.py render --skill --scope ...  (same)
  ea-chat-bot.py _detect_skill -- preferences.render_for_skills(loaded) -> skill blob
  list_digest.py -- preferences.select(newsletters, newsletters:<list>, list.scopes)
                    -> entry["rules"] inside list-digest-latest.json
```

The rendered block (`## User rules (scopes: ...)`) states that it outranks
the skill text. Selection: a rule scoped `a` applies to requests for `a`
and `a:child`; `*` applies everywhere; retired rules never render. Writes
(`add`, `calibrate`, `retire`) are a read-modify-write under one `flock`,
in place, because both the owner (dev shell) and ea-bot (the resident,
recording a correction the user made in Slack) write the same file and
the config directory is not group-writable. CLAUDE.md "Personal rules"
tells every lane to record corrections with `preferences.py add` and
never in a skill. A scheduled plugin run is the exception: its rules are
in its prompt, and it has no grant of the CLI, since no message of the
owner's is in the run (docs/plugins.md). Tests: `tests/test_preferences.py`.

Beside the prose rules the store holds typed settings: values code reads
with `preferences.setting(key, default)`, which gives the value and its
provenance (`default`, `owner`, `assistant`, `learned`). Only the keys in
`preferences.SETTINGS` exist (the urgency horizons, the reply ladder,
Home's list lengths, its minutes per kind, the owner's work day and the
most minutes an item takes after work); each names the module
constant that is its default, and a stored value replaces it. No key
names a policy (`is_policy_key` reads the gate switches, the keep levels
and the tiers from where they live), so a setting never reads a value
for one. `set-setting` stores the owner's value from his own process and
the assistant's from any other (a resident process needs `--quote`);
`learn_setting` is code's write, with its evidence, and never replaces a
value set in chat. Every rule records who wrote it the same way. The
store is resident space, so its stamp only shows: what counts is the
owner's own record (`preprocessor/owner_rules.py`,
`<private_dir>/owner-rules.json`), the rule ids and setting keys he set,
each with a hash of the rule's words or the value, so an edit after the
fact drops it. His own process records what it writes at once. A rule or
a value a chat turn writes on his quoted words (`add --quote`,
`set-setting --quote`) is saved as the assistant's, works at once, and is
staged; after the turn the bot raises it to his when the quote is his own
words in the message he typed (owner_staged's words check) and shares a
word with the rule that says what it is about (a setting: gives the
value). A scheduled run, a plugin's run and the replay of a Codex turn's
writes stage nothing. The first owner read seeds the record with the
rules that counted as his until then (no stamp, or `owner`). Only his
rule closes an item through `ledger.py close --user-rule`: a model lane
cannot read the record, so its citation is a claim the owner's step
settles after the run (the bot after a chat turn, `run-agent.sh` after a
scheduled run, both `ledger.py check-claims`); in an owner process
`setting()` calls a value his only on that record. Tests:
`tests/test_owner_rules.py`. The daily digest reports changed settings.
The local writer (`email_writer`) and the local briefing planner render
the `drafting` rules with `render_rules`: the owner's words only, no
calibration notes, no privacy rule, bounded. Tests:
`tests/test_preference_settings.py`.

The store starts empty, so the first week fills it one question a day
(`preprocessor/onboarding.py`, the bank in
`config/onboarding-questions.json`). `preprocess.py` puts the day's
question in the briefing JSON as `onboarding_question`
(`onboarding.next_questions(count=1)`, which records it as asked); it is
null while a question asked today is still open, once the bank is done or
`stop` ran, or when `onboarding.enabled` in ea-config.json is false. The
morning briefing in a chat mode ends with it, and the turn that reads
the user's answer runs `onboarding.py answer`, which adds a rule through
`preferences.py` (kind and scope from the question, the answer as the
quote, source `onboarding`, id `onboarding-<question id>`). State is
`~/.ea/state/onboarding.json`. The reviewer mode answers the bank in one
sitting (`onboarding.py ask --count N`, `scripts/install/user_init.py --phase
preferences`). The chat bot's and `run-agent.sh`'s tool lists allow
`onboarding.py`.

After the first week, `preprocessor/usage_tips.py` suggests one thing the
owner has not used yet, once a week, in plain words with one line to
try (docs/ea/usage-tips.md). Its catalogue is code: each tip carries a
detector that reads, read-only, what the bot keeps (the web chat's store,
the draft journal, the ledger, the preferences store, the uploads, the
room registry, the routing table), so a feature in use is never
suggested. The morning briefing's hourly weekday tick runs
`usage_tips.py post` before run-agent.sh's 4 AM gate; it posts through
`chat_notify` to the EA channel, its own thread, with a web push at
normal urgency (`chat.direct.web_notify`) whose tap opens that thread
(`chat_notify.post` returns its key on the web chat; `web_thread_url`),
on a weekday morning after that day's briefing, 7 days after the last
tip. A tip with no answer in 7 days is offered once more 14 days later,
and never more than twice. The chat bot answers
*more*, *not now* and *never* in a tip's thread with no model call
(`_handle_usage_tip_reply`, first in `_handle_bot_command`); *never*
adds the rule `usage-tips-stop` (kind instruction, scope briefing) to
the preferences store, which outranks the code. State is
`~/.ea/state/usage-tips.json`.

## Drift Detection

A pre-commit hook (`.githooks/pre-commit`) warns when files depicted in
this document change without this document also being updated.

The manifest of tracked files is at `.githooks/architecture-manifest.txt`.
If you add new files to the architecture or change how they interact,
update both this document and the manifest.

To install the hooks (once per clone):
```bash
git config core.hooksPath .githooks/
```

---

## File Index

Files that participate in prompt construction and action execution:

| File | Role in architecture |
|------|---------------------|
| `run-agent.sh` | Scheduled agent orchestrator; prompt assembly, output validation |
| `ea-chat-bot.py` | Slack daemon; message routing, prompt assembly, confirmation gates; daemon pollers for staging files written outside a dispatch (`_pending_events_poller`, `_plugin_cards_poller`) |
| `preprocessor/chatbot/` | The bot's parts: its code, moved out of `ea-chat-bot.py` unchanged, one area to a module: the scheduler trace, the turns running now, running Claude as the resident, what a turn's prompt is made of and the tools text, the confirmation cards, the owner-side event reads, the staged-action claims, the reply check and the other arms' turns, the remote briefing's hand-offs, the owner-private store paths, work cases, the Replies card and Home's items with their notes, the proactive scheduling dialogue with its offer holds and invite offers, the resident router and the watchdog, the watcher of working documents under review, the Send and Schedule cards, the Create, Reschedule and Delete cards, send execution (a press on Send or Schedule, the create-event pipeline, who may press a button, the passkey for a send) with its handlers, close proposals with Home's one list, the draft-confirmation registry and the rows a send settles, the posting of what a turn staged, the calendar presses, the draft edit and quoted-thread handlers, App Home with the room hygiene loop, the owner-side read of a draft, the scheduling check on a draft, plugin, publish and browser cards with the pending-events poller, context exports, the resident's dispatch and the files a reply names, the late and vanished draft sweeps, the bot's own commands, project rooms, usage tips with a room's session, quick answers, and the message turn's state with its five phases (the gate, the session and lane, the prompt, the run, and what follows the run; `handle_message_async` calls them and keeps the turn's exception handlers); and, as new code, with its buttons' handlers, the filing of a dropped file (`file_drop.py`: one receipt per file, a transcript's turn in its project's room; `filedrop_file` files a file already in the uploads) and the watched transcript folders' hook (`transcripts.py`: the pass each minute from the event sweeper, in a worker of its own; the cards it staged; Import and Skip, which file through `filedrop_file`). The bot imports every name back and binds each part the runtime objects it reads (`chatbot.bind`), after the last of them is made, and a name another part defines is imported from that part when the bot imports it first; a part's handlers keep their decorators and register on the bot's registry, which the bot puts on the package (`chatbot.app`) as it makes it; `docs/dev/bot-split.md` |
| `preprocessor/prompt_logic.py` | Module detection (the message, plus the thread as context for two cases: a drafting request in a thread about meeting someone also loads the scheduling guide, since a yes to a meeting carries times; any message in a thread about a letter loads the letters guide, and one in a transcript offer's thread, which names its offers on a `Ref:` line, the transcripts guide), the topic guides (an optional guide only when the install's pack names it, `packs.loads_guide`), complexity classification, CLAUDE.md stripping, briefing extraction (each obligation row with its conversation id and a one-line thread brief, and the rule to read the thread by that id rather than search for the person) |
| `preprocessor/role_vocabulary.py` | The role vocabulary: the tagger's owner, domain and topic words, the grant keywords, the confirmation senders, the automated publishers and the install's own house-style lines (`STYLE_RULES`), owner processes from `~/.ea-private/role-vocabulary.json` and the resident's lanes from the copy in `~/.ea/config/` (`sync_view`), over `config/defaults/role-vocabulary.json`; an academic install with no file reads `config/examples/academic/` and `adopt` writes it once |
| `preprocessor/packs.py` | Packs: the kind of work an install does as data (`packs/<id>/`): the prompt fragments each lane's role sentence comes from, word lists (the reply rail's roles, the record's confidential kinds), the first-week questions, the optional guides and skills; the install's choice from `pack-choice.json`, owner processes from the owner-private file; no choice and an academic profile run the academic pack (docs/SETUP.md, "Packs") |
| `preprocessor/draft_capture.py` | EA draft bodies retained one month; paired against sent mail so the monthly harvest can learn from the user's edits |
| `preprocessor/style_profiles.py` | Per-contact writing style; per-message rows reduced on read (sign-off, median/p90 length, question/exclamation/hedge rates) + real examples to mimic |
| `preprocessor/sent_index.py` | The user's own sent mail with local embeddings (owner-only); the writer's examples of their voice when `voice_examples` is on |
| `preprocessor/send_record.py` | One line per draft that goes out (owner-only, numbers only): the path, the card and send times, and how far the sent words moved from the drafted ones; `report` by week |
| `preprocessor/draft_outcomes.py` | How each draft with a Send card ends (sent, dropped, open), by who asked for it: the morning sweep, the reply queue, the proactive scheduler or the owner; the drop rate by ledger type, sender, contact, age, ask, record kind and meeting; the edit measure; read-only, counts only |
| `preprocessor/voice_eval.py` | Blind test of the writer's voice: held-out real emails, back-translated briefs, one draft per arm, a judge and the user's vote |
| `preprocessor/ea_written.py` | Which sent messages came from an EA body, so profiles and examples use only the user's own mail |
| `preprocessor/style_analysis.py` | Monthly corpus-wide voice measurement; audience segmentation, month-over-month drift, dispatches the interpretation to the resident pane |
| `preprocessor/preprocess.py` | Zero-token briefing generation from mail/calendar/Slack; the sent-reply index (same thread, recipient+subject, and recipient alone: mail to the sender in another thread after theirs sets `wrote_to_since` on the open item, which the afternoon update holds out of "since this morning") |
| `preprocessor/project_intake.py` | The project link at intake (docs/llm-lanes.md 2.19): after each preprocessor run and at the end of the nightly reconcile, the core rows of the last four days with no link and no loose mark get today's placement, else the tagger's call when it is the top project by word similarity (`Words`, cosine 0.1), else none; each link a guess (`project_store.guessed_links`) with its `linked` event; code only, no model call; `"project_link": "off"` in remote-llm.json turns it off |
| `preprocessor/same_matter.py` | May belong with (docs/llm-lanes.md 2.19): after the project link at intake, a new open mail row names one open row on another thread from the same sender within a week, or of its project with a shared person (`offer_for`), kept on the row as `belongs` with one event; Home's opened item shows it with Same matter and Not the same (`answer`, through `project_store.py same-matter`: a merge the owner made, or apart for good); `report` counts offers and answers; code only, no model call; `"merge_offer": "off"` in remote-llm.json turns it off |
| `preprocessor/letters_work.py` | The work on a letter case (`docs/ea/letters.md`) over the `letters.py` store: the owner's first decision (`decide`: yes, ask only for what the request did not include, or a decline with its reply brief; every answer needs the owner's words), the request's files saved as materials, the email-author brief (materials, earlier letters, the owner's points; unsupported facts and ratings become questions), one copy per destination checked for any other destination's name, the PDF on the letterhead or plain, approval, and the submission steps by method. `answer()` is the Action requests buttons' handler in the owner's process: store only, then at most one EA turn. No output carries a letter's text; a case kept from hosted models gets no content verb |
| `preprocessor/autonomy_tiers.py` | A task's autonomy tier: `promote --task --tier [--contact] --quote`, the user's promotion in chat (CLAUDE.md rule 12), a per-contact override when the task allows one, never a button-required task; `show`. The tiers are the owner's (`<private_dir>/autonomy-tiers.json`, adopted from the copy on the first owner read); `~/.ea/config/autonomy-tiers.json` is the copy the resident reads, rewritten by the owner after each change and kept in step after chat turns. From any process but the owner's a promotion is staged (`owner_staged.py`) and applied after the turn on the user's own words |
| `preprocessor/brand.py` | The names a person meets (docs/brand.md): product, assistant, engine, tagline, home page, each checked, a refused or missing one falling back to `config/brand.json` key by key. An owner process reads `<private_dir>/brand.json`; any other reads the copy `~/.ea/config/brand.json`, which the bot rewrites at start and after chat turns (`sync_view`); `EA_BRAND_FILE` names a file for install time and tests |
| `preprocessor/house_style.py` | The owner's email signature on every draft: plain text from `<private_dir>/signature.txt`, read with the owner checks and only in an owner process (no copy in the EA tree), escaped into the HTML that `graph_client`'s draft calls and `gmail_client._build_raw` build, under the new text and the writer's closing and above the quoted thread; `editable_text` gives a Send card's Edit box the text without it; with no signature every body is unchanged; `set-signature` (owner) checks and writes it |
| `botcore/botcore/chat/names.py` | The names the chat shows (the product's, the assistant's), from the source the bot installs (`use`); the EA's chat package gives it the brand. Push titles, thread states and the web front end (`/api/me` `brand`, the signed `brand.webmanifest`) read it |
| `preprocessor/owner_staged.py` | The changes only the owner's process makes: a privacy rule (`preferences.py add|retire --scope privacy`, a privacy onboarding answer), a tier promotion, and a watched transcript folder or its automatic import (`transcript_watch.py`, whose quote must name the folder). A resident process stages them (`state/owner-staged.jsonl`, with the run id); after each chat turn the bot applies the turn's records as the owner, each only when its quote is the owner's own words in the message as he typed it (`remember`; the whole message, or three words or more as whole words), logs each to `<private_dir>/owner-staged.jsonl` and adds a line to the reply; then raises the turn's preference rules and settings on the same words (`owner_rules.after_turn`) |
| `preprocessor/owner_rules.py` | The owner's record of the preference rules and settings he set (`<private_dir>/owner-rules.json`): each rule id or setting key with a hash of its words or value, how it came (`chat`, `owner`, `legacy`) and the message id. `ledger.active_rule` and `preferences.setting` trust it in an owner process; the store's own stamp only shows. A chat turn's rule or value on his quoted words is staged (`state/owner-rules-staged.jsonl`) and raised after the turn when the quote is his own words in his typed message and names what it changes; the first owner read seeds the record from the rules that counted as his before it; `prune` drops an edited or withdrawn one; `show`, `confirm --rule|--setting` in his shell |
| `preprocessor/case_links.py` | The owner's record of the rows his side put into a work case (`<private_dir>/case-links.json`): `cases.link_row` writes it in an owner process (intake, the owner's tap, his shell), never a case verb a model lane ran. The owner's step after a run (`ledger.py check-claims`) reads it to settle what a lane said about a case's row: a fold of two rows closes when the record holds both in the same place of the case they share now (`ledger.owner_joined`), a delivery when it holds the row in that case (`ledger.owner_linked`); else the row keeps a proposal |
| `preprocessor/preferences.py` | Personalization layer: the user's scoped rules (`~/.ea/config/preferences.json`), rendered into every skill that declares matching scopes; written from any lane under a lock. Privacy rules are not stored here: `add` and `retire` on scope `privacy` change the owner's privacy store in an owner process and are staged in any other (`owner_staged.py`); `list`, `show` and `digest` show that store's rules |
| `preprocessor/policy_switches.py` | The owner's copy of the policy switches (`~/.ea-private/policy.json`): drafting, guestless events, the closure hill climb, the admissions filter; an owner process takes one as on only when both copies say on; adopted once from `ea-config.json` |
| `preprocessor/admissions_filter.py` | Moves prospective-student mail to the `admissions-inquiries` folder (5-min cron + every preprocess mode), never a known contact or internal thread; `collect` feeds the weekly admissions-digest agent |
| `preprocessor/list_digest.py` | list-digest agent's code half: splits digests and newsletters into items, resolves tracking redirects, drops job posts, attaches the user's rules per list, archives after the post |
| `CLAUDE.md` | Operating instructions; conditionally stripped per-message |
| `skills/*.md` | Task-specific instructions loaded by keyword match |
| `preprocessor/graph_actions.py` | Outlook CLI with confirmation-token gating; HTML body stripping for get-message and get-conversation (which reads a whole thread in one GET on conversationId, quoted history stripped); `--repeat*` flags on create-event, validated before the token is consumed |
| `preprocessor/graph_client.py` | MSAL auth + Graph API library (defense-in-depth token validation); the sign-in's loopback listener takes only the redirect with the flow's state, on 127.0.0.1 and ::1; the published app's scopes, redirect and method come only from the private secrets.env; search_messages uses single-page fetch (not graph_get_all); `parse_repeat_days`/`build_recurrence` for series; `showAs: busy` on created events |
| `preprocessor/accounts.py` | The accounts seam: `mail()` and `calendar()` return the client of `mail.backend` and `calendar.backend`. `graph` gives the graph_client module itself, so the mediator and the Graph gate stay in every path; `gmail` gives a `gmail_backend.GmailBackend` and `google` a `google_calendar_backend.GoogleCalendarBackend`, and `macos` a `native_accounts.NativeMailClient` or `NativeCalendarClient`, which only read. `calendar_write_refusal` is the plain line for a calendar that is only read, and `calendar_write_note` tells a lane so in its prompt. Owner processes read the choice from the owner-private `accounts.json`, resident processes from ea-config.json; `disagreements` names a difference for the doctor and `set` writes the owner's copy; an owner's copy that is there and cannot be read raises `AccountsUnreadable`, one plain sentence, and nothing is read. Its docstring holds the contract intake and ledger_sync need from a backend, and READER_CONTRACT, what the mail tagger, the list digests, the admissions filter, the style refresh, the sent index and the reschedule brief call; `doctor_rows` fails a backend that is not wired; `share_tick_reads` turns on the shared inbox listing (`mail_snapshot.py`) in a scheduled reader's process |
| `preprocessor/gmail_backend.py` | The Gmail backend of the accounts seam: intake's and ledger_sync's mail contract and the other readers' functions over one Gmail account through gmail_client's token handling, each message in Graph's shape (the field map and the readers' mapping are in its docstring); starred for flagged, labels for folders and for the tagger's categories, list mail by List-Id, no To Do lists and no chats; Gmail's rate refusals retried and counted; a label write without the `--labels` sign-in raises `LabelsNotAllowed` |
| `preprocessor/mail_routes.py` | The assistant's Outlook mail verbs on a Gmail install: graph_actions asks it before a call leaves, and a mail verb answers with its Gmail command (TWINS) or why it is Outlook only (OUTLOOK_ONLY); archive-message and archive-conversation run on the Gmail backend (ON_GMAIL). With the mail on this Mac only the reads in ON_MAC run and every other verb is refused (`refuse_on_mac`), in the caller and again in the mediator's child, before an approval is spent. Nothing answers on an Outlook install |
| `preprocessor/google_calendar_backend.py` | The Google calendar backend of the accounts seam: the primary calendar of one Google account as Graph calendarView events, through google_calendar_client's token handling; working hours stay on the EA-Managed calendar |
| `preprocessor/scheduling_engine.py` | Calendar math: five subcommands (`propose-meeting`, `validate-draft`, `check-attendees`, `log-decision`, `review-patterns`) plus `reschedule-brief`; `--ignore-event <id>` treats one of the user's own events as free for a call; an open proposal returns separate windows while offered times and a poll reply (`ENUMERATE_FROM` options) keep every quarter-hour start; an attendee's `timezone` (and `hours`) becomes stated availability of their working hours on the user's clock; `[note]` marker drops informational events from busy intervals; `_is_movable_block` treats only exactly-one-attendee events as offerable 1:1s; `RequestGuard` keeps a request from outside the institution (decided from the addresses) off every `p0` or `p1` meeting and every meeting the owner set up (no conditional option, no `--ignore-event`, `validate-draft --recipients` lists `blocked_for_requester`) unless `--owner-allows` carries his words; all-day events classified and reported as `all_day_events` for LLM judgment ([SCHEDULING.md](SCHEDULING.md)) |
| `preprocessor/event_time.py` | Whether a calendar event costs the user time: the one test (declined, shown as free, an accepted invite) that the solver and the reconciler share |
| `preprocessor/calendar_reconciler.py` | Protection reconciler: mirrors standing attendee-less commitments onto EA-Managed as `p0 [auto]` holds; source-anchored lifecycle incl. per-occurrence release; user deletion = logged permanent release; cron `7,37 * * * *`, dry-run by default; posts nothing: a protection-reducing or failed action is one line in `calendar-reconciler.log`, and a failed one also writes a `calendar-reconciler-failed-attempt-<stamp>.txt` that the sentinel's recent-failures check shows on the status light for a day |
| `preprocessor/poll_filler.py` | Scheduling poll automation (Playwright + Timeful API) |
| `preprocessor/letters.py` | Letter cases: one per person the owner was asked to write for, each destination tracked to its submission; detection (`detect`), intake (`ingest`), the owner's questions (`questions`, `answer`), the hooks every reader asks (`is_letter_row`, `letter_signal_allowed`, `summary_line`), and `migrate` (a read-only dry run; `--apply` is the owner's) |
| `preprocessor/ledger.py` | SQLite obligations ledger CLI. One word per meaning: a main-EA row's `type` is one of `TYPES` (response_needed, follow_up, scheduling, task, deadline, waiting, reimbursement, dispute, draft_pending; `ledger.py types`), other spellings fold in through `TYPE_ALIASES` and any other word is refused; plugin rows keep their own types. The type `item` (a request that holds parts) is code's alone (`CODE_TYPES`). `status` is open, follow_up, snoozed or completed (readers still accept the old `closed`). `--set` keys fold hyphens and old names onto their columns, so a misspelt column never lands in metadata; `date_identified` is stored as `YYYY-MM-DDTHH:MM:SSZ`. `normalize [--apply]` folds existing rows the same way. Every new row, from any path, comes in through `lodge`; every change to a row, through `patch`. A row whose writer declared no `closes_on` gets `closes_on_derived`, the word its kind gives (`DERIVED_BY_TYPE`), which no closing decision reads; `backfill [--apply]` gives it to older rows |
| `preprocessor/closure_scorecard.py` | How closing went, per ISO week, in code: items finished by path (evidence, promoted, quiet, rule, a confirmed proposal, the owner's word), proposals and their answers, reopens and renews, recall and precision, from `ledger_events` and the missed-closure log, read-only; the open rows by how they close; `week_line`, the sentence Home's first visit of a week shows, with the line for last week's drafts nobody asked for (draft_outcomes.py) (docs/ea/closure-signals.md, "The scorecard") |
| `preprocessor/chat/` | Chat front-end layer: `ChatFrontend` interface and `HandlerRegistry` (`base.py`), neutral types, `ConfirmationCard` and `CardRegistry` (`cards.py`), text conversion, the Slack, web, shadow and memory frontends; each of these modules is the same object as its namesake in `botcore/botcore/chat/`, and `__init__.py` (`load_frontend`) builds the frontend the chat block names |
| `preprocessor/chat_notify.py` | Zero-token notifier routed by the chat frontend (Slack webhooks or the web chat's store); the debug-mode gate (`diagnostic=True`, `diagnostics_on`, `debug on\|off`); `post_as_bot`; `llm-grants` |
| `preprocessor/chat_read.py` | Recent EA-channel messages for the briefing, through the configured frontend |
| `preprocessor/chat_upload.py` | LLM-runnable upload and thread post; stages through `chat_outbox` when no credential is readable |
| `botcore/botcore/chat/find.py` | Find or ask's rule: how the words the owner types pick and order rows (a word's start, its inside, one typing error; title over detail; a state word as a filter). `WebFrontend.find` ranks the to-dos, people and conversations with it (docs/webchat.md, Find or ask) |
| `botcore/botcore/chat/web_frontend.py` | `WebFrontend`, the bot's own web chat: serves the static app (`chat/webui/`, no build step) and a JSON API over loopback HTTP, stdlib only; keeps messages, cards, reactions, files and the read marks per thread (every device shows the store's unread counts) in a SQLite store in the owner-private directory; one server-sent event stream with replay from the last seen sequence. The owner signs in by the Tailscale login header on tailscaled's own connection, or by the pairing cookie; it serves only the owner-private chat block, and refuses another origin before auth; at most 64 connections, 8 from one address other than loopback (`peer_connections`) (docs/webchat.md, docs/security-model.md "Web chat") |
| `botcore/botcore/chat/shadow_frontend.py` | `ShadowFrontend`: drives a primary (Slack) and mirrors every post, update, card, status line, reaction and file into the web front end under the primary's ids; takes the owner's input from either side (a web message goes into the primary as the bot, its id kept in the owner-private list); copies the last `web.backfill_days` of history at start; a shadow failure is logged and never reaches the core |
| `botcore/botcore/chat/web_push.py` | Web Push for the web chat: a VAPID key pair made on first use, each payload encrypted to the subscription (RFC 8291, `aes128gcm`, the `cryptography` package) and padded, sent only to the browser vendors' push hosts with no redirect; a card shows only its title, a DM message its first line; one push per thread in two minutes |
| `botcore/botcore/chat/action_requests.py` | Action requests as blocks in the web chat (docs/webchat.md, Action requests): a request's folded words from its card's kind and labelled fields (the action, who, what, when; its title for a card with none), and its urgency (overdue, soon by two working days, calm; the `requests` row of `botcore/botcore/chat/urgency.py`) from its linked deadline, its event's start, its buttons' last day and its wait; a request Tacitus is acting on (`working`), the request a status line links to (`next`) and the bot's lines that belong to it, by tag (`lines_of`) |
| `botcore/botcore/chat/urgency.py` | When an item is overdue, soon or calm, for every surface: one function (`level`, `fire`) and one horizon every surface shares (`SHARED`, the `urgency.soon` setting's default: through the end of the second working day after today, a weekend not counted), each surface's own row kept for an owner who sets it to none (`HORIZONS`), and the hook a host installs for its settings (`use`); `preprocessor/urgency.py` is the same module with the preference store installed |
| `preprocessor/briefing_sections.py` | The briefing's sections in one map: each section's words on the post, a room post and the pre-send review, and the orders each keeps (the review's rank, the post's thread order, the room order, the sections of the list each run keeps beside it for the hosted pass) |
| `preprocessor/web_requests.py` | The EA's view of each request in Action requests, read-only: the project and deadline from the ledger rows and the mail conversation its buttons name (project_store's `project_ledger` and `project_messages`), and an event card's start from its staged payload |
| `preprocessor/web_rooms.py` | The project rooms as the web app shows them (docs/webchat.md, Home beside the conversation), read-only: each room's project (`briefing_rooms.rooms`, the owner-checked rooms, and the store's names), which `/api/channels` puts on the room's row; and the room a new topic's words name at the pack's own threshold (`project_store.match_projects`, 3), which the post's answer carries as `suggest` |
| `botcore/botcore/chat/picture_size.py` | A picture's width and height as a browser shows it, from the first bytes the caller holds (PNG, JPEG with its Exif turn, GIF, WebP), and None on any doubt; the web chat puts them in the file's record (docs/webchat.md, Message JSON) so a picture that loads late moves nothing |
| `botcore/botcore/chat/web_push_policy.py` | Which bot posts in the web chat push (docs/webchat.md, Notifications): a notifier's thread in the DM (a direct message, the relay's notice) and an answer to the owner there, never the bot's own lines in Action requests (a card pushes itself; an auto-close note with Not done does not), the opening of a morning briefing or an afternoon update, the bot's answer in a conversation the owner wrote in; never a digest, a nudge, a progress line or a notice the owner never wrote in; the `notify_push` switches; the text fingerprint that lets one text push once; no answer push within two minutes of a card the conversation asked for in the DM; the alerts whose text a conversation carries, which the owner's reply there clears |
| `preprocessor/briefing_review.py` | The pre-send review of the remote briefings and the weekly audit (docs/llm-lanes.md, "The pre-send review"): the packet built in code with keep levels held, code's own checks, one tool-less hosted call by ref, the verdicts applied to the post, the rooms and the staged replies, the run record and the state the status light reads |
| `preprocessor/sentinel_host.py` | What the sentinel asks of its kind of computer: whether the bot and the mail mediator run and start with it (systemd, launchd, or the containers' network and the time that the bot writes to `bot-alive`), the owner's schedule, and the command that starts a service again |
| `preprocessor/status_light.py` | The web chat's status light (docs/webchat.md, Status light): the conditions now from the state the system keeps (the sentinel's results, the breakers, the boundary audit, the plugins, the notices, the plan reading, the local model, the relay, the updater, Drive, the briefing's pre-send review, the scheduled jobs that keep failing, the calendars that cannot be read, the privacy rules that cannot be read, working hours that are not set, the PDF reads' level below the sandbox), the worst level, the memory of since and cleared in the store, one push for what turns red, and each condition's bounded, masked log lines |
| `preprocessor/teams_directory.py` | The addresses of a person in a Teams chat by directory id, for the keep rules (docs/remote-llm.md, "Teams chats"): Microsoft's list of the people the owner works with (`/me/people`), joined on the exact id for users of the organization only, kept for 24 hours in `teams-directory.json` (owner-private). Every known address and name of a person counts, the people store's too; a name, a guest, an unknown id, a failed read or an old list proves nothing, and the chat stays kept |
| `preprocessor/calendar_reads.py` | The record of the calendars the owner's last calendar read could not read (`calendar-reads.json`, owner-private): each account with its kind, since when, the last read and a fixed kind of reason. The preprocess notes every read before it works out free time (`compute_merged_availability`), a good read drops an account, and the status light shows one condition for them all, naming only their kind. The bot's meetings lookup (`calendar_people`) marks one calendar at a time (`mark`) when its days ahead did not read it twice in a row, and drops an Outlook or Mac calendar it reads well. The calendars on a Mac are one entry, with a condition of their own. The same read notes `no_working_hours` (since when, the last read) while the EA-Managed calendar it read holds no `wh` event, which the light shows as Working hours are not set; a read that finds one, or no EA-Managed calendar, drops it, and a failed read of that calendar keeps it. It notes `no_ea_calendar` in the same way while the scheduling preferences name no EA-Managed calendar; the light shows that only on a mode that creates events |
| `preprocessor/scheduled_runs.py` | The record of each scheduled job's latest runs (`scheduled-runs.json`, owner-private): failures in a row, since when, and the last error line of the run's log, masked. run-agent.sh records every run of a mode on its way out (a run that posted a status line in place of its work as failed); the status light shows a job whose last three runs failed (one for the weekly release tests, which `tests/release/run_weekly.sh` records, and one for the nightly self-test, which records only a failure it confirmed: `tests/evals/nightly.py`), and one clean run clears it. A self-test keeps the ids of the cases that failed at least once on its last run (`cases`) and the name of the case a failed run names (`case`) |
| `preprocessor/cli_limit.py` | A Claude CLI answer that is a usage or rate limit, by its reason: a rejected `rate_limit_event`, an error field (429, `rate_limit_error`), else the CLI's limit line at the start of the answer (the five-hour and the weekly forms, and the older one that ends in the reset time as epoch seconds), with the window and the reset when given. The self-tests (`tests/evals/provider.py`, `tests/release/run_release.py`) stop at the first case that meets one and say "could not run" in one quiet line |
| `preprocessor/system_notices.py` | The system's own notices in the web chat (docs/webchat.md, System notices): the record of each one's thread (`system-notices.json`, owner-private) and when it stops counting as unread (a priority alert once its mail is answered or past open in the ledger, a run's status line once a later run of the job ends cleanly, an alert for the light once the light runs, any after three days, never a check the owner must read), settled from the status light's tick; the dry-run cleanup of notices from before the record |
| `preprocessor/priority_alerts.py` | Which new mail is a priority alert (`priority_alerts.mode`: people and flags, all, off), the triggers a message trips and the plain words an alert gives for them; `report`, each trigger's alerts and what became of their mail within a day, read-only, counts only |
| `preprocessor/log_rotate.py` | The bound of every log (docs/SETUP.md, "Logs"), run by the daily persistence digest as the owner: in the owner-private log directory an append log past 10 MB is copied to `<name>.log.1.gz` and truncated in place (copy-truncate, its writer keeps appending), per-run logs and a plugin's day logs and failed dumps a week old go into their month's archive, and the bot's scheduling dumps (`scheduler/<YYYY-MM-DD>/`) a month old into `scheduler/<YYYYMM>.tar.gz`; a record (RECORDS, SHARED, every `.jsonl`: what a measurement, a backtest or an audit reads whole) is never rotated, and one past 50 MB is named in its output and the doctor's `logs: records` row; in the shared `~/.ea/logs`, where every log is a record or a state tidy class, it reads sizes only |
| `preprocessor/state_tidy.py` | The tidy of old scratch files in the assistant's state and log folders, run by the daily persistence digest after the log rotation (docs/SETUP.md, Old scratch files): a fixed list of classes (the writer's briefs, body files, poll answer lists, review copies, the run tables of id_handles, the near-miss files the closure check no longer writes there, and the assistant's scratch folder `state/scratch` by age alone, the folders below it included), each with its folder, name pattern and time; a file past its time goes into its month's `state/tidy-archive/<class>-<YYYYMM>.tar.gz` and is then removed, or is removed where nothing in it outlives its run; any other name, a link, a file with more links and another user's file are left, and what is left at the top of `state/` is counted by kind (documents, images, scripts). The sweep runs as the resident (`sudo -n -u ea-bot`, `python3 -I`), the owner reads back its counts as data; the owner-private switch (`state-tidy.json`) is report until the owner sets apply; a record per run and a tell at most weekly (the `tidy` event) |
| `preprocessor/room_offers.py` | Which new projects Home offers a room (docs/webchat.md, A room for a new project): `offers` (active, horizon project, no room, an active parent, made in the last `home.room_offer_days` days, not one the owner said Not now to) and `recent` (the store and the room registry, read-only); no model |
| `preprocessor/item_change.py` | What counts as changed since an item was shown (docs/webchat.md, Still open): the one test (`changed`: a work event on the row, mail on its thread, its date, a week), the ledger events that are work, the owner-private record of what Home and the briefing showed, and the verdict selection takes (new, changed, today, quiet); the nightly reconcile's change test asks it too |
| `preprocessor/repeat_report.py` | A read-only report, numbers only: per day and per kind, the showings of open items, the items shown the day before with no change, the showings with no act in 48 hours and the lines beside a card, from the work record, the ledger and the stored posts; `--after` replays them under the Still open and one-place rules |
| `preprocessor/home_screen.py` | The web chat's Today, the Home pane (docs/webchat.md, Home): one ranked list of what waits on the owner (waiting requests, close proposals, the briefing's ranking with the upstream rules, replies owed a day or more, work cases, conversations that wait on him), what is still open with no change at its tail, each row's reason in code (`reason`), the count line (`heading`), what he set aside himself (`on_hold`), what got done today and by whom, today's calendar, every item kept from hosted models in keep_gate's fixed words (`mark_keep`, failing closed), the `home` event, its Settings page and the This week page (`Home.week`, `WeekPage`); all built in code, read-only, nothing written by a model |
| `preprocessor/home_insight.py` | This week's patterns (docs/webchat.md, Home, This week): what counts as important (a high priority, a VIP sender, a piece of work, a dated item of a project or goal; never age), the ledger's history read-only (rows, closes that stand, project links, work cases), the five kinds counted in code, and each said as one plain line that names its items (`week_lines`) or is not shown |
| `preprocessor/sky.py` | The forecast line at the top of Today (docs/webchat.md, Weather): where the owner is (the home place, a place his phone sent, the trip's place from "Where am I?", today's trip block on the calendar, else the time zone's city) and where he goes today, from the calendar alone (`destination`: the place today's flight goes to, `flight_to`, else the place of a trip block that starts today, placed with the event's coordinates, a city tzdata names or the airports table, and ahead of a phone still at home); the weather from a provider (Open-Meteo by default) asked by an owner process only and only for a place he, his phone or his calendar gave, the place rounded to 0.1 degree, at most every 30 minutes, kept in the owner-private `sky-weather.json`, each place's answer apart; the one line for the rest of the day or the night (`tile`, `_line`; sunrise and sunset computed with no network to tell the two apart), with the place before it only away from home, shown while the reading is under three hours old; the settings page and owner CLI on the owner-private `sky.json` (weather on by default) |
| `scripts/sky_airports.py` | Builds `preprocessor/sky_airports.tsv`, the airports table shipped with Tacitus, which `sky.airports` reads to place a flight's destination: each large airport with scheduled flights, its three-letter code, its place to two decimals and its town, from OurAirports (public domain); run once by hand on the downloaded source |
| `scripts/sky_places.py` | Builds `preprocessor/sky_places.bin`, the places table shipped with Tacitus, of which `sky.zones` reads the time zones' reference points (tzdata, public domain); the file also holds large cities, a land mask and a desert grid from Natural Earth (public domain) and Beck et al. 2018 (CC BY 4.0), which nothing reads now; run once by hand on downloaded sources |
| `preprocessor/home_deeper.py` | The deeper briefing on a Home item (docs/webchat.md, Home, "The deeper briefing"): one stored briefing per open row in an owner-private file, never the ledger, written by the owner's own model when the row or its thread changes (`refresh`, from the mail tick; `backfill`) and by the hosted model for the day's list after each briefing run (`hosted_pass`, in a process of its own, kept mail left out); a read-only packet built in code at the item's keep level; a strict answer shape; code's check of every number, day, name and moment word against the packet and of every step against the draft and keep gates; the tap's read (stored, stale or missing), its refresh job and bounds, the moment's lines added in code, the `home-item` event, and a conversation seeded with the briefing |
| `preprocessor/case_briefing.py` | The briefing on a work case of any kind (docs/webchat.md, Home, "The briefing on a case"): the case, its events, its version and its moves from the case store (`cases.py`) and every word from the kind's declaration and `case_surface.words`, with no code for one kind; code's lines read at the tap (the nearest date, what changed since the owner's last look, what was asked, the parts, what came in and what is missing) above a stored model part checked against a read-only packet; next steps that run the case card's own answers through `home_items` (never a decline); the same owner-private file as the row briefings, written at the mail tick and by the hosted pass; a look on opening the Home item or the case's block in Action requests (the web front end's `thread_opened` hook, `web_requests.looked`) |
| `preprocessor/item_registry.py` | One item (One item: the registry in shadow): the key rule (case, else mail thread, else row after its merge), what each thing resolves to (a row, a conversation, a draft, a card, a close proposal, a view item, a case, a chat conversation), the items of one snapshot with a lead row and parts, each item's state and next step in code, and the shadow Home's tick runs with `home.registry` "shadow": its disagreements with Home's lists, once a day, codes and keys only, in an owner-private log; `report --days N`; pure but for that log |
| `preprocessor/home_briefing_queue.py` | ledger.py's row-written hook for Home's stored briefings: in the resident's process it appends the id of an open row it added or changed to a small file in the resident's state, which the owner's refresh (home_deeper) writes first; standard library only, about 1 ms a write |
| `preprocessor/log_redact.py` | The masking the doctor's `--share` report and the status light's log lines share: credential shapes, secret values, addresses, home-path names, URLs, hosts, long ids |
| `preprocessor/web_notify_settings.py` | The web chat's Notifications settings (`/api/settings/notify`): the `notify_push` switches read from the running front end and written into the owner-private `chat.json` through `owner_trust.write_owner_file`, in force at once; debug mode (`/api/settings/debug`), the chat block's `diagnostics` in the same file; and Show agent and model details (`/api/settings/details`), the web block's `show_details` |
| `botcore/botcore/chat/relay_client.py` | The bot side of the relay: `start_relay` from the `web` block's `relay` block; a thread that long-polls the relay (outbound only), opens each sealed request, replays it on the loopback web chat with the pairing cookie and seals the answer, with bounds on whatever the relay hands it and no redirect followed; the owner-private key file (`KeyStore`), pairing links, device approval by a code from the handshake (a DM notice per new device), revocation that ends a device's streams, relay-origin devices that read and chat once paired against the signed app bundle (card buttons only when the owner approves the device with `cards`; one paired without the hash only when `chat.json` opts in), `rotate` (a new relay token, install id and client key, with a backup of the old file; the running client takes it at its next poll), and the CLI behind `scripts/webchat-relay.py` (docs/webchat-relay.md) |
| `botcore/botcore/chat/relay_crypto.py` | The relay protocol with no I/O: the pairing link, a Noise-IK-shaped X25519 handshake, HKDF-SHA256 into one AES-256-GCM key per direction, sealed frames with a counter and a replay window, the pairing code from the transcript hash; `tests/fixtures/relay_vectors.json` fixes its bytes for the app's WebCrypto copy. Also the web app's Ed25519 signing: the canonical manifest, the bundle hash, `sign_manifest`, `verify_manifest` |
| `botcore/botcore/chat/web_bundle.py` | The web app's signed bundle: every file under `webui/` and its sha256, and `headers.json` (the security headers of the app's page), signed at start with the key from the relay key file (docs/webchat.md, Code integrity); served at `manifest.sig.json` and `/api/bundle`, checked against the disk, signed again by `refresh_bundle()`; `webui/bundle.js` checks it in the browser and holds the service worker's code, which `sw.js` loads |
| `botcore/botcore/chat/relay_qr.py` | The app's QR encoder (`webui/qr.js`) in Python, module for module, so `webchat-relay.py pair` draws the pairing link on a terminal |
| `botcore/botcore/chat/mac_peer.py` | macOS: the client socket of a loopback connection from the kernel's TCP socket list, and whether the process that last used it is Tailscale's root daemon (docs/security-model.md, Web chat) |
| `scripts/webchat-pair.py` | Owner command: a one-time pairing code for a phone or a browser, as a link and a QR code on the terminal (docs/webchat.md, Pairing) |
| `relay/relay_server.py` | The relay: one stdlib script with no repository imports that matches phones and bots by install id and forwards frames it cannot read; one in-memory route per online install, nothing on disk, no frame content in its log, per-install limits, a bot's token and a phone's key checked before any body is read; optional `--static` copy of the web app (on a hostname of its own only) and `--allow-file` of install ids |
| `relay/install.sh`, `relay/snippets/` | The operator's install of the relay: a named commit (or a tag the release key signed), a confined unit the script writes, no app unless `--with-app`; the nginx blocks for the `http` block and the HTTPS server block |
| `scripts/webchat-relay.py` | Owner CLI for the relay's key file: `init` (the key file, the install id, the `relay` block), `show`, `pair` (a one-time pairing as a QR code on the terminal, or `--print-link`), `approve`, `revoke`, `rotate` (a new relay token, so a new install id and client key; `--devices keep` or `drop`) |
| `scripts/webchat-backup.sh` | Owner cron job: a nightly snapshot of the web chat's own data (the store through SQLite's backup API, the uploads, the state labels, the push key, the relay key, the pairing token, `chat.json`, the room record, the card registry, the closure labels) into `<private dir>/backups/webchat/<date>/`, mode 0700, seven days kept (a `--label` snapshot stays); `--restore <name>` prints the steps and changes nothing (docs/SETUP.md, Web chat, Backups) |
| `scripts/install/setup_web.py` | The first-run setup page: the install questions in a browser, on loopback or a Tailscale address, behind a per-run token in the URL fragment; each posted phase is checked by `user_init.py`'s walk and written by its writers; the last screen runs the doctor and lists the commands left; signs in to nothing and runs no root step (docs/setup-web.md) |
| `scripts/install/setup_questions.py` | Every install question as data (answer key, kind, label, default sources, condition, notes), read by `user_init.py` and `setup_web.py`; the README's "Your responsibility" notice for the profile phase |
| `scripts/install/owner_steps.py` | The install steps after the questions, in order, each with why, where it runs, what it asks of the owner (a password, a browser, a second device, a wait for IT) and its command: the one list the setup page, `install.sh`'s summary, docs/INSTALL.md "Your steps" and the `/setup` skill read; standard library only |
| `scripts/install/product_name.py` | The product name the install path shows: the `product` key of `EA_BRAND_FILE` or `config/brand.json`, checked, else Tacitus; read by the doctor and the setup headings |
| `preprocessor/mail_links.py` | Redirect links in an email body (google.com/url?q=, SafeLinks) and where its quoted history starts; the Send card warning and gmail_client's quoting use it |
| `preprocessor/reply_files.py` | The files a reply names, for the bot to attach after the turn: path extraction, the turn's own uploads, the (thread, digest) sent log |
| `preprocessor/reply_anchor.py` | Which message an Outlook create-reply goes under: a newer message of the same exchange (in the Inbox, a folder under it or Archive; written by a person; from someone the reply reaches; after the owner's last message) when the reply then reaches everyone it reached, the same person with `--sender-only`; else the message asked for. Pure; `graph_client.reply_anchor` reads the thread, and the `anchor` line of create-reply's answer says where the reply went or why it stayed (dates and counts, never names) |
| `preprocessor/draft_gate.py` | Whether a scheduled lane may draft a reply without the owner's word in that turn: never against his earlier decision on the thread (`item_context.owner_word`, read live; a no-reply thread gets one quiet question; the proactive scheduler's turns are held by this rule alone), never for a choice only he makes, a yes or no to taking part in a program, committee, panel or board, a reply-all to 10 or more, or a thread kept on the machine, or a `facts` thread whose body is not the local writer's (`keep_gate`), or a letter request (`letters.is_letter_request`, or a conversation with an open letter row); a meeting request is the scheduling lane's and is never read as a choice or an invitation; `check` for the remote briefing, `cron_refusal` for `graph_actions` create-reply and create-draft and `mail_actions` on Gmail (status `needs_owner`) |
| `preprocessor/event_guests.py` | The guests of an event on a Google calendar: the check that each is an address, Google's attendee list for a create, the merged list for a change, and the key a button's token is bound to; read by the bot and by `google_calendar_client` |
| `preprocessor/offer_check.py` | The times a draft names: `proposed_times` (the Send card preflight), `offered_times` and `offered_slots` (the lines that offer or confirm a time, one per date, a "between" window kept whole); `refusal`, the draft gate on times that `graph_actions` create-reply, create-draft and update-draft and `mail_actions` on Gmail run where the draft is made: a draft naming a time not free now is refused for any recipient (status `refused`, with the time, the meeting and what to do), with the outside rule named for someone outside the institution, unless `--owner-allows` carries the owner's words; `event_check` for a staged invite's Create card; `dated_slots`, a reply's dated times without the proposal cue (invite_offer); fails open |
| `preprocessor/calendar_people.py` | Meetings with people, read by person: every calendar (Outlook or the ones on a Mac, each Google account) read in two kept parts, the days ahead (five minutes) and the days back (six hours), one read of a part at a time, a slow or failed read served by the last good one with its age, warmed by the bot every 15 minutes (`start_warm`), slow and failed reads logged apart and a calendar not read twice in a row sent to the status light; matched by attendee and organizer against every address of a person (people store, merges followed), a title alone only `possible`; `between` (the events of one short span, read now, for `invite_offer.on_calendar`), `events_with` (the mediated `graph_actions.py events-with`), `check_tie` (`check-tie`, for `ledger.py --before-event`), `follow` (tied rows follow their meetings, from the calendar reconciler's tick); the `calendar.days_ahead` setting |
| `preprocessor/invite_offer.py` | The invite a confirming reply leaves, offered on its settled Send card: `plan` (code only: the reply takes one of their times, confirms the one they took from the owner's offer, or sets one time itself; the event for the reply's To line), `check` and `on_calendar` (no offer when the meeting is on one of the owner's calendars, shown free too, or an invite for that time waits), `offer` (the card: the send's line and one button, Send an invite), `claim` and `tap` (one tap stages the Create card, never creates), `sweep` (the button goes when the time passes, the click window ends or the meeting appears); `after_send`, `on_tap` and `sweep_cards`, the bot's three runs over the card verbs it lends (`Hooks`); owner-private `invite-offers.json`, `report` counts by state |
| `preprocessor/offer_holds.py` | Holds on the times a sent offer promised: `place` after a send (Outlook EA holds titled "Hold: offered to <address>", at most four, only on free times), `release` when the other side picks one, `release_overlapping` when an event is created there, `sweep` for the stale (`offer_holds.days`) and the past; `--no-hold` marks; owner-private `offer-holds.json` |
| `preprocessor/keep_gate.py` | The one keep check before a hosted model works an item with no owner asking (docs/llm-lanes.md 2.3): the strictest of what a row, its metadata and its thread brief say, the level of the thread's records and of the message's own, the keep list, and the privacy rules for the people the item names, with a record of the mail or without one; `summary` and `full` may be handed off or drafted by a scheduled lane, `local` and `facts` stay on the owner's own model (the remote briefing's local writer may still draft `facts`); `kept_line`, the fixed words a channel hosted turns read shows for a kept item; fails closed (every item from mail, or with a person's address on it, reads `local`). The remote briefing's candidates and reply queue, the weekly audit, the hand-off queue and the bot's tick, `draft_gate`, the inbox scan block, the pre-send review's packet, the nightly reconcile and the briefing JSON's rows read it |
| `preprocessor/thread_keep.py` | One kept mail thread opened to the hosted models by the owner's tap on its Home item, and kept private again (docs/remote-llm.md, "Open one kept thread"): `state` says what the item offers or which kind of rule keeps the thread all the same, `show` writes the act through `privacy_rules.open_thread` and the briefs of the thread's rows; owner process only |
| `preprocessor/opened_threads.py` | The list of opened threads in the web app's Settings, Models (`/api/settings/opened`): each by the subject and the person Home shows, with Keep it private again through Home's own hook; it cannot open a thread |
| `preprocessor/reply_scan.py` | The replies that wait, for a chat turn that scans the inbox (the `scan` module): the reply queue as a prompt block with the rule to account for every row, a project room's part of it, and after the turn the footer that names each row the reply left out |
| `preprocessor/slack_reader.py` | Shim over `chat_read` |
| `preprocessor/chat_alerts.py` | The zero-token alerts over `chat_notify` (`post_to_chat`); `slack_notifier.py`, the old name, is a shim |
| `preprocessor/dispatch_log.py` | Dispatch instrumentation; SQLite log + precision analysis CLI |
| `preprocessor/quick_answers.py` | Quick answers on the web chat: "done", "cancel", "send it" and "try again" as the whole message, answered in code when the conversation gives each one target (the Done button's write-back, the card's own Cancel, a pointer to the card, the failed message once more); the failed-turn record and the note for the session's next turn |
| `preprocessor/prompt_size.py` | A chat turn's prompt bytes by named part (`measure`), the record on the dispatch-log row and the work record, and the per-lane report (median, 90th percentile, heaviest parts) |
| `preprocessor/ledger_sync.py` | The mail sync (cron, every 15 minutes): the user's archive of a detector row's own mail closes it, of intake's other mail rows proposes (closes with his own message in the thread), of a row the EA wrote says nothing; an answer it cannot read is unknown and never closes. A `waiting` row whose thread got a message from anyone but the user since the wait began (`waiting_since`) becomes `response_needed` and is on the do-list again (`wake_waiting`). Its `reads` setting (owner-private `ledger-sync.json`, `ledger_sync.py reads --set`): `per-row` reads each row's message, and its thread when the id is gone; `listing` answers the rows from one whole listing of the inbox (`get_inbox_index`, used only when its length is the folder's count), leaves unread the rows no answer about mail out of the inbox can change, reads the rest as `per-row` does, and reads every row once a day; `shadow`, the default, decides `per-row` and compares the listing's plan. The record (`ledger-sync-reads.json`, counts and row ids) gives the weekly line on Home (`closure_scorecard.sync_line`) |
| `preprocessor/address_lines.py` | The people on a From, To, Cc or Bcc line that a reader holds as text (Gmail, the Mac accounts): each address in the line counts (`people`, `sender`), and a line that a message repeats is one line (`joined`). `mail_privacy.py`, `gmail_backend.py`, `gmail_client.py`, `mail_actions.py` and `native_accounts.py` use it, so each decides about the same people |
| `preprocessor/own_mail.py` | Whether the user sent a message, from what his mailbox says: its folder in Outlook, its labels and headers in Gmail (`sent_by_user`, `gmail_sent`), and whether it is an automatic reply (`automatic`) or shows that it was delivered (`delivered`). `mail_privacy.py`, `mail_gate.py`, the draft capture and the read verbs (`sent_copy` on a row) ask it |
| `preprocessor/mail_snapshot.py` | One listing of the inbox and one of Sent Items per tick for the scheduled readers: after `accounts.share_tick_reads` (the entry points of the mail tagger, the admissions sweep and the preprocessor's runs), `accounts.mail()` gives `SharedReads`, whose inbox window reads (up to three days; the tagger's list since its last tick) and Sent Items window reads (`get_sent` up to seven days without bodies; the tagger's list on sentDateTime since its last tick) come from the folder's last listing when it is younger than the reader's max age (60 s for the tagger, 150 s for the others) and no move or send came after it (`ea_moves.record`, `sent_quietly` from graph_client, gmail_client and the Mac backend, and every write through the wrapper retire it; a Sent Items listing made within 60 s of a send serves only its own reader); one reader lists under a lock while the others wait; on Gmail the tagger's small read never makes a listing, and a Sent Items listing is made only by a read of its whole window. The store is `<private_dir>/mail-snapshot/`, through owner_trust's checks; `status` gives each listing's age and the listings a day by folder |
| `preprocessor/mail_mediation.py` | ea-bot shim: SAFE/GATED verb classification, EA-Managed auto-hold carve-out, path confinement on both argv spellings, forwards a sanitized `EA_RUN_ID` and the caller's Graph breaker lane (`EA_GRAPH_LANE`; docs/RUNBOOK.md section 10); `RESIDENT_NET` and `sandbox_forward`, the calls a Codex turn's sandbox hands over to run as the resident with the network |
| `preprocessor/mail_mediator.py` | owner-side service: holds the tokens, re-validates every request server-side, executes SAFE verbs with no shell; runs a Codex sandbox's resident-net calls and plugin scripts as the resident, never as the owner (`_handle_resident`); decides once per request what the run behind it may do, from the bot's registry or a token or mark of `owner_runs.py`, never from its label (`_standing`, docs/security-model.md, "The limits of a run"); serves the queue in one loop and runs the reads that may wait for the local model beside it, three at a time (`_reads`, docs/mail-mediation-spec.md, "What runs beside the queue loop") |
| `preprocessor/owner_runs.py` | The proof that the owner's side started a run with no chat turn behind it (the assistant's shell, the resident pane, the tools and card steps an owner process runs as the assistant): a random token in the owner-private `owner-runs.json`, carried in `EA_OWNER_RUN`; opens no gated verb. Also the marks of the runs that checked a reply (`checked-runs/`, one empty file per run id), which the mediator holds to reads for good |
| `preprocessor/mediator_guard.py` | Read-only, as the owner on Linux: whether the running mediator's guard on owner files holds and at which level (its AppArmor label, `access(W_OK)` of each listed file through its `/proc/<pid>/root`, its mount table for the web chat's socket, whether its process list is its own, `/run/user` hidden and a root-acting daemon's socket open to it, and whether this host can run the profile); the boundary audit and the doctor show the verdict, the status light the audit's (docs/security-model.md, "The mediator's sandbox") |
| `preprocessor/graph_gate.py` | The Graph gate (optional): the one process that holds the Microsoft sign-in, as its own user from a root-owned tree; checks each request against `graph_gate_policy.py`, logs every write, limits sends (docs/security-model.md, Layer 6). `deploy/enable-graph-gate.sh` installs it; its Mac parts are `deploy/macos/graph-gate.sh`, the starter `graph-gate-run.py`, the sandbox `graph-gate.sb` and the package list `graph-gate-packages.txt` |
| `preprocessor/graph_gate_policy.py` | The gate's list as a pure function: allow, check one fact, confirm, deny |
| `preprocessor/graph_gate_passkey.py` | The check of the owner's passkey signature for a send (WebAuthn, ES256), pure |
| `preprocessor/graph_gate_signin.py` | The gate's own sign-in from the chat (off unless root turns it on): the link, the claim of a pasted address, the code trade and the account check, inside the gate (docs/security-model.md, Layer 6) |
| `preprocessor/gate_passkey_page.py` | Settings, Passkey for Send: keeps a new passkey as a request for the root step; the drafts a tap on Send stands for |
| `preprocessor/graph_gate_client.py` | The owner's side: `graph_client` sends its requests to the gate and holds no token |
| `preprocessor/http_answer.py` | Two limits for one HTTP answer. `reader()`: the body, read once and up to a size: the Graph gate reads Microsoft Graph's answers with it, `graph_client` the ones a Microsoft sign-in gets (`_identity_client`). `within()`: the time for the whole answer, headers, body and redirects together; past it the caller sees `ReadTimeout`. Both of those use it, and `graph_client._direct`, a Graph request on an install with no gate, and the readers of web pages: `fetch_url` (without `--js`), `remote_digests.fetch_page` and `list_digest.resolve_redirect` |
| `preprocessor/plugin_run.py` | `plugin_run.py <script.py> <args>`: a plugin's own script from a Codex turn, run by the mediator as the resident outside the sandbox when the plugin tool grants allow that command line and no deny rule matches (`plugin_registry.script_call_error`); everywhere else the script runs in place |
| `preprocessor/native_accounts.py` | The macOS native-accounts backend's Python side (docs/macos-native-accounts.md): the JSON protocol to Tacitus.app, the helper, over an owner-private queue served by the owner's launch agent; `NativeMailClient` and `NativeCalendarClient` in graph_client's shapes against Mail.app and EventKit; gated helper verbs need a one-call approval minted after graph_client's token check; the owner-private scope of accounts, mailboxes and calendars; `backends()`; the doctor rows; `FakeNativeHelper` for tests (`read_only=True` answers as the app does). The accounts seam gives `NativeCalendarClient` for `calendar.backend` `macos`: reads only, a read that fails raises and never looks like an empty calendar, a change gets `no_writes_line`. The mail client is not wired |
| `preprocessor/graph_scopes.py` | The Graph permissions a verb uses (`NEEDED`), the ones a planned feature will use (`PLANNED`), and the token cache's granted permission names (each entry's `target` and `client_id`; no token is decoded); the doctor's `auth: graph sign-in permissions` row, a WARN with counts by kind when the saved sign-in carries permissions outside those lists, owner process only |
| `preprocessor/published_apps.py` | The OAuth clients the project registers once (docs/published-oauth-apps.md): the multitenant Entra app's and the Google desktop client's ids (empty until registered), the Graph scopes per profile, the admin-consent link, and `GMAIL_LABELS_AT_NEW_SIGN_IN` (off until Google approves gmail.modify for the published client; then a new Gmail install's setup asks to allow label changes through it too); graph_client and the Google clients use them only when the user configured no client of their own |
| `preprocessor/availability.py` | Other people's free/busy for the solver (`scheduling_engine._schedule_detail`): `availability.provider` graph (getSchedule), owa (the outlook-web-auth token) or none (no colleague read; options are offered and the invitees pick); a Mac's own and shared calendars answer first through EventKit |
| `deploy/macos/tacitus-native/` | The macOS helper. `app/` is every source of Tacitus.app: `main.swift` (the reads of EventKit and Contacts, the permission checks, `call` and `serve`; a verb that changes something is refused), `Sandbox.swift` (the profile it puts on itself and the proof that it holds), `Queue.swift` (what it takes from the queue, `running.json`, the stop after an update), `mail.js` (JXA for Mail, built into the program), the bundle's files and `build-app.sh`. Beside it: the owner's launch agent, the example scope file and `helper.json`, the record of the one build a release brings |
| `scripts/native_app.py` | Tacitus.app on a Mac, as the owner: `install`, `ensure` (the hourly updater, `scripts/update.py`), `status`, `remove`. It fetches the build that `helper.json` of the installed release names, checks size, sha256 and code hashes, exchanges it with the old app in one step and puts the old one back when the new one does not start (docs/macos-native-accounts.md, "The app on a Mac") |
| `.github/workflows/mac-helper.yml`, `scripts/dev/mac_helper_record.py` | The build of Tacitus.app on GitHub, once for each change of its source: built, tried, attested, kept in the prerelease `mac-helper-<source>`. The script makes and fetches the record, and CI's `mac-helper-record` job checks a committed one (docs/macos-native-accounts.md, "The build on GitHub") |
| `preprocessor/model_arms.py` | The model A/B: one arm per chat topic (`claude`, or `remote` = the same Claude Code harness on the on-prem model through the tool gateway), drawn by share inside a window and sticky; turns, draft sends and cancels (edit ratio) and calendar buttons scored per lane and arm; `which model` / `use claude` pins; a remote scheduling turn passes the Claude backstop before any button; the arm runs bare (`REMOTE_ARM_ARGS`: three tools, no CLAUDE.md or memory discovery) and Claude's redo runs on the lane prompt |
| `ea-chat-bot.py` (model arms) | A then B on the scheduling channel: every new topic draws the on-prem arm (`model_arms.arm_for`, share 1.0), the turn runs on the gateway with the compact prompt, and Claude reviews every scheduling turn it takes (`_backstop_remote_turn`: the drafts it made or revised, each read back by id with its thread and the rows it names, the events it staged and the owner's standing word on them, or the reply alone when it wrote nothing) before anything is posted; a withheld or failed turn is withdrawn (its drafts deleted, Outlook and Gmail alike, the drafts it revised put back with their cards, `_restore_remote_revisions`) and rerun on Claude under the same run id (`_rerun_on_claude`); the arm's clock is `REMOTE_ARM_TIMEOUT_S` |
| `preprocessor/model_routing.py` | The routing table: `local`, `hosted` or `auto` per task, read in owner processes from `<private_dir>/routing.json` (`ea_config.get_routing`); each lane's decision point asks it (`remote_llm.mode`, `remote_llm.local_for`, `model_tiers.resolve`); the stakes floor (`review` hosted only) and the keep floor (`mail`, `tagging`, `digests` never hosted while the keep list keeps anything, the admissions rule included); the web chat's Settings screen (`WebSettings`), the doctor's `model routing` row and the `routing` chat command |
| `preprocessor/model_tiers.py` | Who the user is talking to: `local` (the on-prem arm), `opus` (the default), `fable` and `codex` (the Codex arm), picked by a message tag (`@fable`, `ask fable:`, stripped before the prompt), a topic pin (`use fable`, `escalate`, `hand back`; `tier` on the session row), the topic's name (`[fable] ...`) or the lane's default (`tiers.lanes`), in that order; a high-stakes message never runs on `local` unless tagged; a daily Fable budget; the footer label ("EA · local, checked by Claude"); `which model`; turns recorded per tier for the 17:30 report (`tier-turns.jsonl`) |
| `preprocessor/codex_cli.py` | The one builder for a non-interactive Codex run (`codex exec`): the prompt on stdin, the sandbox (`read-only`, `workspace-write` with `--add-dir` and a `tmp_dir` that stands in for /tmp and `$TMPDIR`), the JSONL events parsed to messages, commands, files and usage, a `prefix` that runs it as the resident, a probe that starts in `~/.ea-codex-probe` (0700, no other user able to write a folder above it), and threads (`thread_id` back from a run; `resume=` continues one, but a resumed run loses the writable roots, so codex_turn never resumes); each command line states its own limits (`limit_flags`, `RUN_OFF`: the network, the write folders, the web search, the account's apps, plugins, hooks, memories, MCP servers and rules), over any config file, and a feature name this Codex does not have is left out on a second start |
| `preprocessor/instruction_files.py` | The look before and after a live Codex run for the files a session loads by their name (CLAUDE.md, AGENTS.md, `.mcp.json`, what a `.claude`, `.codex` or `.agents` folder holds) in the folders the run writes: listed and hashed by a short child as the resident, a new or changed one reported as the persistence digest reports; a folder whose look stops at a limit is reported once per state with what the look did list, and looks that give no answer when they repeat (`instruction-looks.json` in the owner-private directory); no look holds up a turn |
| `preprocessor/codex_turn.py` | One chat turn on Codex as the resident: the fresh prompt the bot built for Claude, behind what a Claude run in the same directory loads by itself (`context_block`: the instruction files on its path and the memory index, read-only), on a new Codex thread each turn (`codex exec resume` drops the writable roots; the owner-private registry keeps the last thread id), answering in the shape the bot reads from Claude. Live: the real EA_DIR, run from `state/codex-live`, writes confined to the `resident_write_paths` folders and the folders the allowlisted scripts write (`live_write_paths`; never `config`, which holds the files that steer later runs), the resident's own temp dir in place of /tmp (`codex_harness.CODEX_TMP`), the bot's run id; after the turn, `_apply_staged` runs `preferences.py apply-staged` as the resident with the user's message on stdin, so a preference or onboarding write the sandbox refused is applied only when the words it quotes are the user's. Ghost (`live=False`): a scratch EA_DIR with the real path replaced in the prompt, the mediator's queue the one real writable path besides the temp dir, the staged files read back; the ghost arm passes `persist=False`, so each replay is a new thread on a new scratch, removed after the turn |
| `preprocessor/hosted_failure.py` | A hosted model's run that gave no answer: the kind (a usage limit, a workspace at its spending cap or out of credits, a busy service, a sign-in, a missing program, a timeout), one plain line with the reason and what to do, never the program's own text, and whether the run had already started work, so no second model does it twice; the chat bot, the scheduled lanes, the plugins and the export use it |
| `preprocessor/codex_harness.py` | The Codex harness: a lane on Codex for real (`run_lane_live`) and the resident environment, scratch roots and prompt suffix a chat turn on Codex uses; and the ghost arm: a window (`ghost.codex` in the owner-private config), one replay per finished Claude turn (a briefing lane's exact prompt from run-agent.sh; a chat turn's exact prompt from the bot) run detached as the resident; the mediator records every write on a `cron-ghost-codex-` run id and executes none, answering a draft verb in the real verb's JSON with a synthetic draft id (`ghost_answer`), and runs reads, the solver's reads and `--help`; chat turns that need the network are skipped; `grade` with the ghost week's judge against Claude's output; `report`, `final`, `gate` (GO, NO-GO, NOT ENOUGH DATA per kind against `PASS`; chat against Claude's grades on the same turns); `restart` archives a window; `limits` from `codex app-server`; no lane asks `gate`: the owner's Settings pick the program; a live lane (`run_lane_live`) starts in `state/codex-lane`, never the resident's home |
| `preprocessor/turn_usage.py` | The usage line under a chat reply, for the provider that ran the turn (the bot passes `model_routing.harness_of` the tier): Claude's plan from `claude_usage.footer_usage`; Codex's windows from the reading `codex_harness.limits` saves (`cached_limits`, no call while the reply waits; a reading older than `LIMITS_TTL_S` starts one background refresh per gap); the elapsed time alone for the local model, an unknown provider or a failed read; under Claude's `usage` report, the report of each other harness some task runs on (`more_reports`; Codex's) |
| `ea-chat-bot.py` (Codex arm) | `_codex_turn_live` runs a turn drawn or pinned to the `codex` arm through `codex_turn.run_turn`, with the directory the Claude run would use (`claude_cwd`); Claude takes the turn on a harness error or an empty answer; the footer says Codex; `_codex_ghost_turn` hands a turn Claude answered, with the prompt it got, to the ghost |
| `preprocessor/antigravity_turn.py` | The optional Antigravity chat and scheduling provider runs the official `agy` CLI as the resident, with the fresh chat prompt on stdin and its reply and tool results in the event stream. Each turn starts in a fresh scratch directory, and only on a network probe that passed (`net_probe`: one command in the sandbox reaches nothing, the same command outside it reaches the internet; the result in `sandbox_proof.py`), else the Claude run takes the turn. The terminal sandbox grants the usual chat write paths and the bot's tools reach mail and calendar through the existing approval pipeline. A project-room reply check starts a fresh Antigravity conversation. The CLI's child goes to the bot's live-run registry, so Cancel stops it; a stop or a timeout is SIGTERM, which `sudo` passes to `agy` (`run_cli`). A run that never reached `agy` (exit 126 or 127, or a `sudo` refusal, with no event) hands the turn to Claude. If a failed turn may already have run tools, the bot surfaces the existing cards before the user retries. |
| `preprocessor/id_handles.py` | Short handles (`m3`, `c2`, `e4`) for the 150-character Outlook ids within one run: added beside every id a mediated read prints, resolved back in the next call's argv by the ea-bot shims of graph_actions, scheduling_engine and google_calendar_client, only in a process whose effective user is the resident (an owner process resolves nothing); a model never retypes a long id |
| `preprocessor/remote_sched_prompt.py` | The scheduling lane's compact prompt for the on-prem arm (`prompts/CLAUDE-scheduling-remote.md` + profile identity + scheduling rules + request, a fifth of the lane prompt), and its rebuild from a recorded lane prompt for the replay |
| `preprocessor/local_http.py` | `LocalHTTPServer`, the server class of the pages this machine serves for its owner (the project board, the setup page, the tool gateway, the review pages): it binds without a lookup of its own address's name; the web chat and the relay do the same in their own classes |
| `preprocessor/tool_gateway.py` | owner service on loopback (a systemd user unit; a LaunchDaemon on a Mac): tool calling for the on-prem model (the endpoint serves it with native tool calling off); renders a harness's tool list into the model's own tool prompt and parses the `<tool_call>` blocks back, under the Anthropic Messages API (Claude Code through `ANTHROPIC_BASE_URL`) or the OpenAI chat API (opencode); bearer token, the endpoint key never leaves the owner; the resident reaches it through the `gateway` entry of the network policy |
| `preprocessor/mcp_server.py` | The read-and-stage MCP server over stdio, off by default (docs/mcp.md): runs as the owner from his own tool, reads its switch from `<private_dir>/mcp.json`, logs one line per call to the owner log directory, checks each call's arguments, runs each call as one resident child and wraps the answer as untrusted data with no raw body field, bounded; no mail client, no token, no network listener. `scripts/tacitus-mcp.py` starts it (`serve`, `enable`, `disable`, `status`) |
| `preprocessor/mcp_tools.py` | The resident side of one MCP call: `CALLS` lists each tool's (script, verb) pairs, all SAFE or the resident's own ledger and project store; `run_tool` refuses any other pair, every GATED verb and token options; a reply is a draft (`mail_actions.py`), an event a staged `pending-event.<token>.json`; refuses to run in an owner process |
| `preprocessor/deck_serve.py` | Mediated tailnet route for a deck: `serve`/`off`/`status`, validated owner-side (slug, EA port range, ea-bot-owned listener, no takeover, no Funnel), and `read`, the deck scripts' fixed tailscale reads run owner-side |
| `preprocessor/doc_review.py` | Working documents as pull requests in the private review repo `<your-org>/doc-review`: runs as ea-bot in its clone `~/doc-review` with the fine-grained token of the EA's own GitHub account (`~/.config/doc-review/token`), registry in `~/.ea/state/doc-reviews.json`; the bot's `doc_review_loop` runs `poll` as ea-bot, hands a submitted review to the EA in the document's thread and posts merges |
| `preprocessor/site_tools.py` | The EA's sites (`sites` in `~/.ea/config/github.json`): public GitHub Pages sites, and private ones (`private: true`, served by another host from a periodic pull of `main` behind sign-in, where `publish` returns `live: null`); runs as ea-bot in one clone per site under `~/presentations/sites/<slug>`, pushing to `main` as the EA's own GitHub account (`<bot>`) with that account's one classic token (`~/.config/<bot>/token`, repo scope; the account has write, not admin, on each site repository); `commit` commits locally, and `publish` runs only from the bot after the owner clicks the card (publish_gate.py, a one-time token bound to the commit and the GitHub head the card showed), pushes exactly that commit, never forces, refuses an added line with an em-dash or a commit that is not a fast-forward of GitHub, and waits until the live site serves the pushed files; a Jekyll site built by GitHub Actions (`build`) first waits for that workflow's run on the pushed commit (public API, no token), then compares only the files Jekyll copies unchanged, and a failed build returns `live: false` with `build_url`; `add-file` copies a PDF or an image from a deck folder (`/srv/ea/presentations/decks`, `~/presentations/decks`) into the clone, since the lane has no cp; git runs with hooks off and the credential helper on the command line |
| `preprocessor/overleaf_tools.py` | The EA's Overleaf clones (under `~/.ea/docs`, `~/.ea/research`, `~/.ea/letters`, `~/.ea/state`, `~/proposals`, `~/letters-of-recommendation`): `list`, `clone`, `status`, `diff` (`--overleaf` for what Overleaf has), `commit`, `pull`, `preview`, `push` (gated: it runs only from the bot after the owner clicks the card, publish_gate.py, and pushes exactly the commit the card showed); runs as ea-bot with the token on the EA's own Overleaf account (`~/.config/overleaf/token`), commits as the EA's own GitHub account; pull merges Overleaf's newer commits and stops on a conflict unless `--prefer local|overleaf`; nothing forces; commit, preview and push refuse an em-dash (or a LaTeX `---`) on an added line; git runs with system and global config off, hooks off and the credential helper on the command line, refuses a clone whose `.git/config` holds a key outside `SAFE_KEYS`, and fetches and pushes to the URL built from the project id |
| `preprocessor/scheduled_sends.py` | Deferred-send queue; HMAC approval credential keyed by the owner-only `~/.ea/auth/scheduled-send-hmac.key`, re-verified by the */5 cron before any send; an approved send waits, with no attempt counted, while the mail is a Mac's own |
| `preprocessor/fetch_url.py` | Web page content extraction and the page's images; `--save-image` keeps one raster image in a deck's folder or `~/.ea/state`; from a Codex turn's sandbox the fetch runs through the mediator as the resident |
| `preprocessor/url_host.py` | The one reader of a URL's host, for the code that checks a host and then connects (`fetch_url.py`, `web_browser.py`, `remote_digests.py`, `list_digest.py`, `browser_gate.py`) and for `outbound_review.py` |
| `preprocessor/email_to_pdf.py` | Email body to PDF conversion |
| `preprocessor/net_probe.py` | One line saying whether this process reaches the internet (a TCP connection to a public address, a name lookup, a proxy setting); the Antigravity network probe runs it in the `agy` sandbox and outside it |
| `preprocessor/sandbox_proof.py` | The owner-private record of the last Antigravity network probe (`antigravity-net.json`): a pass holds for a day and one `agy` binary, a failure for ten minutes; `model_routing.hosted_ready` reads it |
| `preprocessor/attachment_reads.py` | A message's files fetched and read as the resident: `graph_actions.py scan-attachments` (its LOCAL_VERBS) lists the files and downloads each PDF it reads through the mediated reads into a folder of its own under `~/.ea/state/attachment-reads/`, reads the text with `pdf_utils` there and removes the folder; `read-attachment` shares its fetch helpers |
| `preprocessor/pdf_child.py` | A sender's PDF read for an owner process (the mail extraction, `ask`, the preprocessor's attachment hints): the level is chosen once per process by a probe child that reads no PDF (`choose`; any error is not-read). Sandboxed: `pdf_utils.extract_text_from_pdf` hands the bytes to a child with an empty environment and memory, CPU and file limits, confined by Landlock and seccomp on Linux or sandbox-exec on macOS (no owner file, no write, no socket), that reads nothing unless fully confined, and takes back only a checked frame of text. Separated: `pdf_fallback.py`. Not read: no text, and the fixed line "the PDF was not read on this computer". A level below the sandbox is logged once and recorded (`pdf-reader.json`, owner-private) for the status light; `--check` and the doctor print it (docs/security-model.md, "Mail attachments") |
| `preprocessor/pdf_fallback.py` | The separated fallback on a host with no sandbox: poppler's pdftotext started by a short program (`python3 -I -S -c`) with a fixed environment, a private temporary folder, no descriptor but its pipes, no_new_privs and a seccomp filter with no socket (else a network namespace of its own) on Linux, and limits on memory, CPU, file size, open files and processes; run as the assistant account through sudo for a file the keep gate would hand it, else as the owner; stdout taken as untrusted text, bounded in size and time |
| `preprocessor/doc_text.py` | Read-only text of a .docx (comments, tracked changes), an .xlsx (every sheet, with cell addresses), PDF or text file under the EA's document folders |
| `preprocessor/file_intake.py` | A file dropped with no conversation chosen: its kind by cheap rules (a transcript by speaker turns and timestamps; a .vtt's cues joined per speaker), a one-line gist, the project match over its salient part with the filing rule (file at a score of 3 with a lead of 2, else ask), the meeting's time from the file name; run as the resident from the bot (`inspect_file`); docs/webchat.md, Filing a dropped file |
| `preprocessor/transcript_watch.py` | Watched transcript folders (docs/transcripts.md), the owner's side: the folder list and `auto_import` in `<private_dir>/transcripts.json` (changed by the owner's shell, the Settings page's Meeting transcripts row (`WebSettings`, `/api/settings/transcripts`, in the bot's process), or a chat turn's `add-folder`/`remove-folder`/`auto` staged through `owner_staged.py`); `tick` lists each folder two levels deep without following a link, takes a file unchanged for a minute, once (the seen index by path, size, time and SHA-256 in `<private_dir>/transcript-watch.json`), keeps it only when `transcript_formats.detect` reads a meeting, copies that one file into `uploads/transcripts/<offer id>/` with the resident's access, matches the calendar event and offers the day's batch as a card staged for the bot (`bot_tick`, which the bot's minute step runs: `preprocessor/chatbot/transcripts.py`) or, with no bot step, a plain post; `act` runs an Import or Skip press in the bot's process |
| `preprocessor/transcript_offer.py` | Transcript offers: the offer's wording and card (Import and Skip, values with batch and offer ids only), the offers index the assistant reads (`uploads/transcripts/offers.json`), `hand_to_intake` (an imported transcript filed as a dropped file is, through the bot's file-drop part `filedrop_file`, with a WebVTT rendering for a form that is not cues), and the assistant's `list`, `show`, `import` and `skip` when the owner answers a plain post in words |
| `preprocessor/transcript_formats.py` | Meeting transcripts in the forms recorder apps write (Zoom's .vtt and saved captions, the name-and-time and `Speaker N:` forms, SubRip, JSON segments) read into turns of speaker, start, end and text; the name and content rule for what counts as a meeting transcript; `register` adds a form |
| `scripts/update.py` | The updater: fetch and verify signed release tags (`git verify-tag` against the key pinned in `update.json`, an ED25519 signature, the tag's own name bound to its ref, the commit in `main`'s history, a key list the pin covers), check the release's requirement lists against its own interpreter (a package missing or below its floor installs from the release's signed pinned list, `requirements-pinned.txt`, into the new release's own `.packages` before the switch, through `scripts/pinned_packages.py`; one the list does not cover, or with `"packages": "off"` in `update.json`, holds the release with the one command to run, retried hourly), stage and smoke a release, wait for idle, move ea-bot's copy, switch `/opt/ea-system.releases/current`, restart, the 60-second health gate and its rollback, the installed release's notes in the status file (from its GitHub Release, else made again from the cache) and the changes behind the channel; `layout` (root, once), `next-version` (CI), `relay` (the relay host) |
| `scripts/pinned_packages.py` | The pinned list a release may install Python packages from (`requirements-pinned.txt`, docs/updates.md "New packages"): the strict parse (exact versions and sha256 hashes, simple markers; any other line refuses the list), the plan (each missing package covered), pip download (`--no-deps --require-hashes --only-binary=:all:`, `python3 -I`, no pip configuration) and its own check of each file (hash, metadata, the WHEEL file's tags), the dependencies the wheels declare on this machine fetched the same way and nothing else, the offline install into the release's `.packages`, its own check of the folder against each `RECORD` and against hiding another distribution's package, the record `.packages.json` (with `sys.prefix`), and the import check in a child with the folder taken; reason codes for each failure; `check`, and `line NAME==VERSION` for the maintainer |
| `preprocessor/release_packages.py` | Puts the running release's own `.packages` on `sys.path`, before the interpreter's site-packages, when the folder and its record are the owner's and name this interpreter; every module that imports a package from outside the standard library imports it first (tests/test_release_packages.py). In the assistant account's process, on its own copy of the code, it takes the installed release's `.packages.resident` instead, when the folder, its record and every folder above are the owner's alone and the record names that process's interpreter and the copy's commit; `explain()` and running the file say which folder a process takes or why none |
| `preprocessor/resident_packages.py` | The owner's side of a release's packages for the assistant account's environment (docs/updates.md, "The assistant's copy"): reads that venv as data (its lib folder, dist-info names, `RECORD` first fields; no link followed, its interpreter never run), the record `.packages.resident.json`, and what the installed release holds for a venv (`supplied`), which the lanes' PATH check and the doctor count (tests/test_resident_packages.py) |
| `preprocessor/update_status.py` | The updater's read side: the effective channel (`update.json`; `update.channel` in ea-config.json counts only as `auto`; then the tree's kind), the installed version, the release notes the updater recorded, and the doctor's `updates` row (with the changes behind), the `version` answer (the first three changes) and the morning briefing's one line (the changes since the last briefing) |
| `scripts/release_notes.py` | Release notes from the history between two release tags: one change per first-parent commit (a merge commit's pull request title, a squash commit's subject), the `Owner-steps:` lines of the commit messages and, in CI, of the pull request bodies; Markdown for the GitHub Release the `release` job creates, `--json`, and the parser the updater reads a Release body back with |
| `preprocessor/doc_write.py` | A .docx from markdown (with Word comments anchored on its text), or an .xlsx from CSV rows, alone or into a copy of a template (header, styles and other sheets kept), under the EA's document folders |

## Rooms: threads, project channels, session mirrors, DMs, the shell (2026-09-05)

Every place the user talks to the EA is a Claude session run as ea-bot in
`/home/ea-bot/ea-system`; what makes one "a Slack thread's", "a channel's"
or "the shell's" is a registry row. `preprocessor/session_registry.py` maps
thread_ts to a session (`adopt()` binds a thread to an EXISTING session,
`set_title()`/`recent()` are the conversation index, and `names()` gives
the web chat the names the owner gave conversations, its titles in Recent);
`preprocessor/ea_channels.py` maps a private channel to a project
(`#ea-<project>`, kind project) or to one session (`#tmp-<id8>`, kind
session). Both kinds run on a session of their own: a session room on the
conversation it mirrors, a project room on a specialist minted on its
first message and kept on the channel row (`set_session`). Every new
thread in a room is bound to the room's session before lookup, so the
room is one conversation with the project pack in hand; a room whose
session has no transcript yet starts with the full prompt. A project
room's session that has passed `rooms.rotate_bytes` (ea-config) is
replaced before the turn (`_maybe_rotate_room_session`): the room keeps
its model and effort, its threads move to the new session
(`session_registry.repoint_session`), and the new session starts with the
project pack, the thread's history and a note to read the journal. A
room's reply check settles each flagged status claim with one code
read first (`reply_verify.py`: the ledger row, or the thread through
`get-conversation`); only a contradiction, an unresolved claim or a
negative claim goes to the second pass (`reply_check_pass.py`), on the
harness that answered: a Claude turn resumes its session, a Codex turn
gets a new Codex thread (`codex_turn.run_check`; `codex exec resume`
drops the sandbox's writable roots, which a ledger read and a mail read
need) whose prompt carries the user's message, the reply and the turn's
commands. The first pass's staged files are claimed before the pass, so
the pass can neither rewrite nor remove them, and their cards post at the
turn's claim; a pass that fails or times out posts the first reply. The
triggers are named patterns in `preprocessor/reply_check.py`, with every
threshold the check and its report use; a pattern whose logged passes
caught nothing is retired there with its count. A turn the local model
answered gets no check, and every turn it examines is one line of
`reply-check.jsonl`: a bounce with its patterns, reads, change and cost,
a turn that held with its time and cost, each naming its harness (a
Codex turn's cost is a token figure). `reply_check_report.py` reads that log (and the
bot log for older weeks): catches by trigger and pattern, time, cost
and its share, a weekly table, a backtest of the trigger set, and the
weekly line Home shows beside last week's closing line. With
`chat_sessions: per-topic` (ea-config.json, the default) the EA channel
and the owner's DM take the same per-thread path: every topic is its own
session, a topic whose session is new starts with the topic's history,
and the resident pane takes no chat turns, so one topic's context never
leaks into, or is rotated away under, another. With `resident` the old
routing holds: the resident lane refuses scoped rooms
(`_try_resident_dispatch`) and serves the EA channel and the DM, a topic
spilling to its own session only while the pane is busy. A per-thread
run claims only the draft-journal records labelled with its own run id
(`claim_since(..., accept_unlabelled=False)`); unlabelled records (the
resident's, a shell's) go to the late-draft sweep. The bot answers five commands itself, with no Claude call
and before the EA switch (`_handle_bot_command`): `adopt session <uuid>
[as <model>]`, `conversations`, `name this conversation <t>`, `open a
channel for <project> | for session <uuid> | for this conversation`,
and `version` (the installed release, `preprocessor/update_status.py`).
The Google sign-in is answered there too (`preprocessor/google_signin.py`):
`connect Google Drive <account>` (or `connect Google Calendar`, `connect
Gmail`) posts a sign-in link for that service, as a staged
`pending-google-signin.json` does, and a pasted loopback address with a
sign-in state finishes it owner side, so its one-time code never reaches
a model and the message log keeps it out. Every reader that hands chat
text to a model or keeps it for one (the thread history a turn reads,
`chat_read.py`, a conversation's export, its default title, the
conversation index, the kept words, the log) leaves a sign-in address's
code out (`preprocessor/signin_addresses.py`), and the web chat's store
keeps the pasted message with it left out from the first write on
(`botcore/botcore/chat/owner_text.py`), while the bot is handed the
message as typed. A paste claims its link before it trades the code, so a
second paste of one address trades nothing. An
address no link of the bot's made, or one with no state, gets a warning
and no model call. Outlook's sign-in again is
answered there first (`preprocessor/outlook_signin.py`): `connect Outlook`
posts a :lock: card (kind `signin`) and starts nothing; only the owner's
tap on its Sign in button starts one, with a token minted at the tap
(`graph_actions.py request-confirm --action outlook_sign_in`, bound to the
card's nonce) that the owner-side `begin` step consumes before it asks
Microsoft for the link. A pasted address whose state is an Outlook link's
finishes it owner side, and the MSAL cache is saved only for the account
it already held. No staged file asks for it, and each step runs as a
subprocess of the bot with its request on stdin. Where the Graph gate
holds the sign-in, the command names the gate's own step.
Codex's sign-in again has the same form (`preprocessor/hosted_signin.py`,
`preprocessor/chatbot/model_signin.py`): `connect Codex` posts the card,
and so does a reply that failed because the sign-in ended
(`turn_after.py`). The owner's tap mints a token
(`request-confirm --action hosted_sign_in`) and starts one child process,
which runs the owner's Codex in a new folder, reads its link and code,
checks that Codex takes the new login, and writes it to the account that
needs it. The bot ends a child that is past its time. The bot holds
the link and the code in memory (`hosted_signin.LIVE`); the web app reads
them from `/api/settings/signin-live`, and the stored card has neither.
`connect Claude` has the same card and the same child process
(`preprocessor/claude_login.py`). There the child runs `claude auth login`
as the account that needs the login. It writes the code that the owner
pasted to the program's stdin; the code comes from the web app through
`signin-live`. Claude Code writes its own login. One short run then proves it
before a kept token that Anthropic refuses is taken out of the settings.
The web chat's Cancel button passes the message and run IDs directly to
`_cancel_thread_runs`. A typed `stop` or `cancel` uses the same registry
after stripping the room or DM header. The registry tracks the running
Codex or Claude process and carries the stop across model fallback or a
reply check (`preprocessor/turn_cancel.py`). The request gets no model
reply, and drafts made before the stop keep their cards. The stopped request
stays in the session's transcript with no answer, so the stop writes its words on
the session's row (`stopped_request`) and the thread's next turn takes
them off and says in its prompt that the request is withdrawn
(`turn_cancel.take_stop_note`); without that note the resumed session
did the stopped request and then the new one. A message deleted while it waits
behind a running turn never starts (`on_delete_message`, `_WITHDRAWN`).
**Quick answers** (`preprocessor/quick_answers.py`, `_quick_answer`): on
the web chat, after the stop check and the EA switch and before the
model turn, a reply the owner typed whose whole text, trimmed and in lower
case with a trailing `.` or `!` taken off, is one of a fixed list of
phrases is answered in code when the conversation gives it one target.
"done" closes the conversation's one open row through the Done button's
own planner and write-back (`web_thread_state.writeback_plan` and
`run_writeback`, with his words as the `--user-said` record and the
missed-closure log after the answer) when no card waits there, and the
line it posts has Not done; "cancel" runs the one waiting card's own
Cancel handler (a Send, Schedule, Create, Reschedule or Delete card for
this conversation, posted or changed after his previous message); "send
it" points at the one waiting card and presses nothing; "try again" runs
his previous message again through the model path when the bot recorded
that its turn failed (an error, no output, or never started; the
owner-private `failed-turns.json`). Anything else, or a conversation with
two items, none, two cards or a card the store does not hold, runs the
model turn as before. The step is what the deleted fast path was not: the
old handlers matched words inside any sentence and scored ledger rows
against the names in the text, and one closed an unrelated row; this one
reads no target from the words. Each use is a dispatch-log row on path
`quick` (section 8), and the answer leaves one line on the session's row
(`quick_answer_notes`) that the thread's next turn reads, as the stop
note is read. The line a failed turn posts carries a Try again button
(`_failed_line`, `handle_retry_turn`) that runs the message again once; it
and a typed "try again" take the same record (`Failures.take`). One answer
runs at a time per conversation, and the same
words again within two seconds of an answer get none (`quick_answers.Gate`).
The web block's `quick_answers: false` in the owner-private `chat.json`
turns it off (`ea_config.quick_answers_on`); the Settings switch "Answer
done, cancel and try again at once" writes it (`web_notify_settings.QuickSettings`).
The clock does not cut a turn that is working
(`preprocessor/turn_watch.py`): a run stops when its stream has been
quiet for `STALL_SECONDS` (600 s, a hung tool call) or at the turn's
ceiling (`TIMEOUT_SECONDS`, `ROOM_TIMEOUT_SECONDS`, 3600 s); the
3-minute heartbeat carries the turn's steps and, past `CANCEL_HINT_S`,
"Say `cancel` to stop." A stopped turn keeps its work: the drafts get
their cards, and `continue` resumes the session.
Channel creation needs the Slack scope `groups:write`; the bot creates the
private channel, invites the owner, sets the topic, registers it, posts
the project's opening context (with a link to the board's
`/?open=<project>`), journals it and republishes App Home. The markers
are shared: the board card and the App Home card carry the same `#ea-`
badge linked to the channel. Trust boundary unchanged: private rooms
only, owner only, the deny list and confirm tokens as everywhere. One
driver per session at a time.

## Closure pipeline: what closes a ledger item (2026-08-28)

### The closure policy: decisive or proposed (`preprocessor/closure.py`)

Two goals: no row closes by mistake, and every row that is done is closed
or put in front of the user. Every closer names a signal and calls
`closure.settle`, which decides what that signal may do to that row:

| Evidence | Closes on its own | Otherwise |
|---|---|---|
| The user's word (`close --user-said`), a click (No reply needed, Done: I sent it, the dashboard, item feedback, a confirmed proposal), a standing rule (`--user-rule <rule id>`) | every row | |
| A sent draft or scheduled send that names the row (`--ledger-id`, as the owner's record of the draft has it) | every row but a wait | proposal |
| An invite the Create button made for the row (`linked_event`: the item its turn was about, `item_drafts.event_rows`) | a row declared `closes_on: event` | proposal; a row only the staged file's `ledger_ids` names is proposed, unless the Create card showed it on a "Closes:" line |
| The user's reply to the correspondent (`user_replied_*`, the Send button's reply row) | a reply row: detector, `response_needed`, `follow_up`, `draft_pending`, or `closes_on: reply` | proposal |
| On a row a new message reopened: the user's answer to the one person who wrote since the close (`replied_to_new_ask`; the scrubber, and the bot at a send, read the thread) | a reply row the user has not kept open | proposal |
| On such a row, when more than one person has written since the close: the user's reply (`replied_several_asked`, the scrubber), which can leave one of them without an answer | none | proposal |
| The user's archive of the row's own mail (`ledger_sync`) | a detector row | proposal on intake's other mail rows (`task-`, `deadline-`, `kept-`); nothing on a row the EA wrote |
| The user's message in the thread and his archive of the mail (`replied_and_archived`, `ledger_sync`); his reply with a file (`replied_with_document`, the scrubber) | a row intake made from that mail, unless its work is a submission or a form | proposal |
| A submission acknowledgement in the row's thread; the user's answer to the invite | a row declared `closes_on: submission` / `event` | proposal |
| A duplicate folded into a row that stays open (`--duplicate-of`) | every row (from a model lane: a row on the same thread or work case) | proposal |
| An owner-set rule applied by owner code (`admissions_filter`); a plugin's own close of its row (`plugin_closed`) | every row; the plugin's row | |
| Anything else: calendar match, cross-thread confirmation, a project member's note, sibling or identifier closes, a model's verdict (the briefing, the pre-send audit, the mail tick) | never | proposal |

On a Mac's own mail an acknowledgement is a proposal on every row and is
never promoted (`closure.on_macs_mail`). The user's reply there is the copy in
a Sent mailbox (`sent_copy`), not a message whose sender line names him
(`closure_scrubber._by_the_user`). `ledger_sync` counts that copy with his
archive only when it went to the row's sender, and leaves a row alone when no
mailbox holds its mail.

A model lane's word is a claim until it is checked. A chat turn's
`close --user-said "<words>"` leaves the row open with the claim
(`close_claim`) and a proposal; when the turn ends the bot (an owner
process) reads the owner's own messages in that conversation from the
chat and runs `ledger.py check-claims`: words found close the row on them
(`user_stated`, its mail archived), words not found leave the proposal
for his tap, with a line in the thread and an `update` event that says
why. The check marks each closed row `missed` when no proposal stood on it
before the turn (`first_run` on the proposal names the run that made the
first one); a rule, a repeat, a decline and a close with `--not-mine` are
never missed. The bot then runs `log_missed_closure.py` for each missed
row, source `chat`; no lane may run that script. His own messages are the words he typed: never a tap's fixed text,
a pasted block or a file's name. In shadow mode a web message reaches the
primary as the bot's post, and with the web chat alone his message is a
row of the web chat's own store whose text is what was sent (a tap's or
a Home step's fixed text), so in both it counts only through the bot's
owner-private note of what he typed (`owner_staged.typed_of`,
`noted_only`); a message whose note is gone gives no words. A lane with
no message of his (a cron lane, a plugin run, a shell)
only proposes. `reject --user-said` from a lane is checked the same way;
without his words a lane cannot reject, and `proposals --mark-carded`,
`confirm` and `hold` are the owner's alone. `--user-rule` takes the id of
an active rule in the preferences store (`preferences.py list`): from a
lane it is a claim that the owner's step after the run (the bot, or
`run-agent.sh` for a scheduled run) closes when his own record says the
rule is his (`owner_rules.py`) and otherwise leaves as a proposal; a lane's
`--duplicate-of` closes at once only for two rows of one thread or work
case whose row it repeats is open. An owner process names the signal of
its close (`--signal`, or the word it passes); a close that names none is
refused, never recorded as the owner's word. A row's `source` is set once,
by the plugin helper in its plugin's run (`ea_plugins/ledger.py`), and
`update --set source=` is refused; `ledger.is_core_row` and
`ledger.CORE_ROW_SQL` are the one test of a core row (a blank source is
one).

The rows a send closes come from the owner's record of the draft: the
mediator's child (or the bot) that ran the draft verb keeps its
`--ledger-id` rows in the owner-private `draft-ledger-links.json`
(`draft_events.owner_ledger_ids`), the Send card's registry row keeps
them as they were when the card went up, and the resident's
`draft-events.jsonl` may narrow them, never widen them. A row only the
journal names, or whose notes quote the draft id, is proposed instead.
A turn about one Home item (a note, a tap, Draft, or any turn in the
item's one conversation) binds that item's rows to its drafts in code
(`preprocessor/item_drafts.py`, `draft_events.bind`), so a send closes the
item the owner acted from whatever the model passed as `--ledger-id`. A
bound row closes only where a send may finish it (`ledger.send_finishes`:
a reply row, or one that closes by hand); one that closes on a submission
or an event, work beyond an email or a row that waits on someone else stays
open with no proposal; Home's row for it then says what was sent and what
still waits (`home_screen._after`, from the sent Send cards' rows the bot
hands Home, `Hooks.sent`, `home_items.sent_of`).

An invite works the same way (`item_drafts.event_rows`). One staged in a
turn about an item is for the item's rows, and the staged event may name
more (`"ledger_ids"` in `pending-event.json`, the resident's file). The
rows ride in the Create card's payload, kept owner-side in
`button-payloads.json`, never in a button's value. When the press creates
the event, the bot settles them (`_close_ledger_for_event`): an item's
row goes to `closure.settle` with `linked_event`, which closes a row
declared `closes_on: event` and proposes any other. A row only the staged
file names is proposed, unless the owner's own read of it at card time
(`item_drafts.closing_rows`, the same policy) says the event is its
deliverable: the card then shows a "Closes: <its text>" line (cut and made
inert), the payload keeps the shown ids as `closes` (at most three, a
subset of `named`), and the press settles those like a bound row, so the
press approves what the card showed and a row added later never rides on
an old press. A hold and a guestless event,
created with no card, settle no row.

A proposal leaves the row open with `close_proposal` in its metadata. The
bot's router puts new proposals on one card in the owner's DM (Close all,
or one by one with Close / Not done); the briefing JSON carries them as
`close_proposals`, keeps them out of `today_top`, and the post lists them on
a "Looks done?" line. "Not done" and a reopen are the user's judgment of
the whole row at that moment (`close_vetoes["*"]`): no evidence from
before it closes or proposes the row again, under any signal name. One
Outlook send reaches the bot as `reply_in_thread`, the scrubber as
`user_replied_outlook` and the mail tick as `user_wrote_in_thread`, so a
refusal keyed on the signal name alone carded the same send twice. Newer
evidence is heard; on a row the user kept open it proposes, and only the
user's word, a duplicate or a send that names the row closes it. On a row
a reply does not finish by itself, a refused reply signal is refused for
good: his next message in the thread is the same guess, and only a reply
with a file, evidence of another kind or his word is heard. A model
signal has no evidence clock, so a refusal silences it for 14 days. The
scrubber moves past a refused signal to the next one, so stale evidence
does not hide newer evidence of another kind. Plugin rows keep their own
lifecycle: their closes are recorded, never second-guessed.

"Not done" also means "not now": after the reject or the reopen, the bot
and the web chat's write-back run `ledger.py hold` (owner processes only),
which records `hold` (when, and the thread's latest inbound then) in the
row's metadata. The row stays open and closure signals still reach it,
but `ledger.is_held` keeps it out of Home's list (folded into "Open, not
now", `home_screen.on_hold`), the briefing's lists
(`preprocess.without_held`, `remote_briefing._live_row`), the reply queue
(`reply_backlog`) and the "Looks done?" line, until a newer inbound
message, its date coming two days away (`HOLD_DUE_DAYS`; only a date that
was further off on the day of the hold, `hold_date_counts`) or a new
proposal ends it at read time, or the owner's work on it ends it for good (`ledger.py
unhold`, or any status `update` sets). `ledger.py list` marks a held row
`held: true` for the hosted lane (docs/webchat.md, Open, not now).

The table is where each signal starts. The closure hill climb
(`preprocessor/closure_policy.py`) moves whole signals by the owner's
record with them, read nightly from `ledger_events`, one record per signal
and kind of row (`closure.policy_key`: the signal's name on detector rows,
`<signal>+task` on intake's other mail rows, `<signal>+work` on rows the EA
or the owner wrote), so a wrong close on a tracked row never moves the
signal on mail rows: a signal whose
proposals he confirmed (15 decisions or more, precision 0.92 or more, none
kept open in the last 10) is promoted and closes at once, do-and-tell (the
bot archives the mail and posts a note with a Not done button that waits on
nobody); a signal whose at-once closes he reopened (one in the last 5, or
precision under 0.85) is demoted and proposes. Between proposing and
promoted is `quiet`: a signal right about nine times in ten (10 decisions
or more, precision 0.85 or more, at most one kept open in the last 10)
closes at once too, with no card, but never a high-stakes row
(`closure.high_stakes`: a date still ahead, money or a dispute, work
delivered somewhere else than by mail, a priority sender's mail), which
still gets its card. A quiet close also leaves a high-stakes sibling in
its thread open, and a quiet signal is promoted only on the proposals the
owner answered, never on quiet closes nobody reopened. A frozen policy
and a reset one (`unseeded`) start no signal quiet. A quiet close is listed like a promoted one, with
Not done, and Home keeps it listed a day longer than other closes. One
reopen does not move a quiet signal; it proposes again when two of its
last five decisions were wrong or its precision since it began falls
under 0.80. The owner can set one signal by hand (`closure_policy.py
hand <signal> quiet|ask|auto`, in his own file only): quiet closes it
quietly before its record earns it, under the same fail rule; ask keeps
it proposing. `progress` says what a signal still needs before it earns
quiet and how long at its recent rate; the answered-elsewhere signal
(`llm:reconcile-elsewhere`) is watched: `show` prints its progress, and
its move to closing without a card, or back, is told in the EA channel,
not only in debug mode. `ledger.py unasked` lists every close made
without a card, with whether it still stands. The web app shows both on
Settings, Closed without asking (`preprocessor/closed_unasked_page.py`,
`/api/settings/closed`, docs/webchat.md): that list with Not done on each
close that stands, and each signal's hand, set in the bot's process from
the owner's own web chat only. The owner's word and
clicks, a duplicate, a standing rule and a send that names the row stay
decisive and out of the loop. The state steers owner processes, so it is
the owner's: `~/.ea-private/closure-policy.json`, read and written only by
owner processes, copied after each change to
`~/.ea/state/closure-policy.json` for what the resident shows. A resident
process takes a demotion from that copy and never a promotion. The first
owner read with no owner's file adopts the resident's copy once, bounded
to what the climb could have written from the owner's record (a promotion
the record does not earn is dropped). Each move posts one line to the
health channel; `closure.hill_climb` in `ea-config.json` turns it off, and
the owner's copy of the switch (Policy switches, below) decides whether it
may be on. A new
message on a closed row's thread reopens it as a `renew` and names its
sender, so a reply to them is the one that counts. His reply closes a
reopened reply row (`replied_to_new_ask`) only when one other person has
written in the thread since the close; when more have, a reply to any of
them is `replied_several_asked`, and one to somebody who has not asked is a
forward. An automatic reply is nobody's message here, and a message from an
address his Sent Items hold is his own, also when his profile does not name
it. On a row he kept open, a reply with a file stays
`replied_with_document`, so it is put to him after he refused a bare reply.
A thread the scrubber cannot read gives no signal in that run, and
the next run reads it again. The close stood
(no false close, no veto on its signal), older evidence is refused, and
newer evidence proposes, since on the owner's record a reply or an
archive ends an active thread's work less often. A new message whose
record asks nothing, or only for an acknowledgement
(`ledger.record_courtesy_only`), reopens nothing. The nightly reconcile
reads each reopened row's thread for the rest: a `no_ask` verdict (the
messages since the close thank, confirm, report or discuss, and ask him
nothing) proposes the close under `llm:reconcile-no-ask` once the thread
has been quiet for two days (`ledger_reconcile.no_ask_holds`). A reopened
row is one more kind of row for the hill climb (`<key>+renewed`,
`closure.is_renewed`), with its own record. Four kinds of evidence start
quiet there, on a backtest over one mailbox, until the install's own
record says otherwise (`closure_policy.SEEDED`, `SEEDED_RENEWED`): the
owner's reply or archive after the new message, where it closes the row
without that message (but for `replied_several_asked`, which asks until
the owner's own answers earn it a move); the nightly `no_ask`; `llm:whose-move`, the local
model's reading of the thread's full text, on this machine, once the
thread has been quiet two days (`preprocessor/whose_move.py`: what his
own last message did, what the mail since does, whether anything falls
to him; kept on the row as `move`, read once per latest message); and
`quiet_week`, seven days in which nobody wrote in the thread. A reading
that finds an ask keeps the nightly `no_ask` and `quiet_week` off the
row: it stays a reply he owes, in the reply queue, until he answers. Code
holds a `no_ask` to the reading's own two steps (his last act left
nothing open, the later mail puts nothing to him); any other pair is
`unsure`. Both signals read quiet from the row's brief, so they wait for
a run that read the inbox and sent mail and saw nothing later in the
thread, and one run reads at most `MOVE_READS_PER_RUN` threads.
A waiting row is never
promoted, but for the user's archive of a waiting detector row's own mail.

Proposals of one hour share one card; "One by one" posts the row cards in
that card's thread. Each row shows its thread: the batch card the newest
message, a row card the last three (`ledger.py proposals` `recent`: who,
the day and the remote model's gist from the thread brief, never the
mail's text, and no gist of a kept thread, since card text is chat
history a model reads), and a link to the newest mail. The bot looks
the Outlook link up when it posts the card (`graph_actions.py
web-links`, by conversation, since a folder move changes a message's
id); a Gmail thread's link is built from its thread id. A card with no
answer for 7 days gives way to an
expiry line, and its rows stay on the briefing's "Looks done?" line. Each
button names its rows, so the web chat's Done on the card's thread
is its Close (`web_thread_state.py`). A send's close archives the mail it
settles.

**Every row is born in one place: `ledger.lodge`.** The CLI's `add` (the
model lanes and the plugin helper), `add_entry` (intake's scheduling and
priority rows), intake's own rows (`preprocess.update_ledger_from_analysis`:
mail, scheduling, dropped-thread and travel rows), a work case's new row
(`cases._new_row`, in the case's own transaction) and a kept-mail row
(`mail_privacy.sync_kept_rows`) all call it. It always checks, and writes
nothing when one refuses: the id is new, a project given can take the
row, no metadata only the close policy writes, the source (only the
running plugin's own tag), the status, the type and `closes_on`; and it
records one `add` event in the insert's transaction with the caller's
actor (`by`), surface and verb. Its other steps (`ledger.LODGE_STEPS`:
the end-on-add rule, the conversation id read from the message, the
owner's earlier word, placement, the note for Home, the row's people in
`item_people`, folded into the `add` event: "People: the links to rows";
a pending line in `thread_keys` for a row lodged from a message, which
`thread_keys.py` fills from the provider and nothing joins on:
docs/macos-native-accounts.md, "The row key")
run unless the caller
leaves one out by name, with its reason (`skip`): intake keeps the type
its detector gives, names no project and leaves Home's note out
(`ledger.INTAKE_SKIPS`); intake's own inserts read no mail; its scheduling
and dropped-thread rows, like a case's rows, carry no earlier word (every
drafting lane reads that from the thread); a case's row also takes no end
date from its words. A caller that lodges inside its own transaction
passes its connection and commits itself; placement then writes in that
transaction under a savepoint, so a failure to place undoes only the
placement. A case's new row is placed like any row a project room's turn
adds, unless the case's other rows are already under another project.
`closure_harness.py` seeds closed rows into its sandbox copy directly; it
is a replay, not the ledger.

**Every change to a row comes in through one function: `ledger.patch`.**
The CLI's `update`, the library setters (`set_metadata`,
`set_last_action`, `note_reply`), hold and unhold, the archive flag a
close sets, the woken snoozes and follow-ups, the owner's earlier word,
`normalize`, `repair-ids`, intake's reopen on a newer message and its
note on a staged draft that is gone (`preprocess.py`), a work case's
link, dates, note and merge (`cases.py`), the letter migration's reopen,
the mail sync's id repair and marks (`ledger_sync.py`), the nightly
reconcile's note and thread (`ledger_reconcile.py`) and the kept-mail
update (`mail_privacy.py`) all call it. It reads the row under the write
lock (`BEGIN IMMEDIATE`, or inside the caller's open transaction), works
the change out from that read (a column or a metadata key may be given as
a function of its current value; `ledger.DROP` removes a key) and writes
the row and its event together, so two writers that change different
metadata keys never lose each other's. With the caller's connection it
commits nothing. It always checks, and writes nothing when one refuses:
the columns, `closes_on`, the status and the type (a status that names a
type sets it), no change of source, no close-policy metadata, and no
close of an open row (a close is `closure.settle`'s). A closed row set
open is reopened the way every reopen is (`closure.note_reopen`: its
event, a veto on the signal that closed it, `reopened_at`, and
`archive_not_evidence` after an archive's close), or as intake's renew
(`closure.note_renew`). Its other steps (`ledger.PATCH_STEPS`: a status
or a date ends the owner's hold, a new last action on a closed row keeps
the closing line, a closed row set completed again takes a new
`closed_at`, a reopen of a close made at once demotes its signal) run
unless the caller leaves one out by name, with its reason (`skip`): the
date sweeps and intake's reopen keep a hold, `normalize` keeps a hold and
`closed_at`, the appending writers and the owner-side setters keep no
closing line, and the letter migration's reopen demotes no signal.
A close is `closure.settle`'s decision, and its row change comes in by
`ledger.write_close`, `patch`'s sibling on the same lock and transaction:
the row, its detector siblings the same evidence answers, each with its
`close` event as the write's one event, in the shape every reader of
closes knows. The fold that hands a repeat's newer date to the row it
repeats, and the bot's card and note stamps, are `patch` writes with
their own events (`fold`, `update`). `ledger.status_changed` is called
exactly once for each write that changes a row's status, on every path
(the closes included): the seam where a part's state will roll up to its
item. A close of a row another process closed after `settle` read it
writes nothing and records no second close (the answer says the row was
already closed, and by which signal), so no close is counted twice. The
close policy's own state (a proposal, a claim, a reject's vetoes) comes in
by `ledger.write_policy_meta`: only the keys the policy changed are
written, onto the metadata as read under the write lock, so another
writer's key survives; it is the one path that writes the close-policy
keys, and it never changes a status. A metadata key named like a column
is never written (`lodge` and `patch` refuse it and name the column to
set) and never read over the column (`_row_to_dict`); `normalize` moves an
old row's key into its empty column.

A row says what finishes it when it is written: `ledger.py add
--closes-on reply|submission|event|manual|lapse`. That is how a task whose
deliverable is an email closes on the reply without a click, while a portal
submission in the same thread never does.

`lapse` is a date that ends the row: a vote, an RSVP, a sign-up or an
event, where nothing is owed once the day is over. Intake declares it on a
dated row whose mail record names no ask and wants no reply, and
`ledger.lapses` reads the same of an older row from its thread brief.
Each preprocessor run, `ledger.close_lapsed` settles the rows whose date
has passed under the `lapsed` signal: decisive on a row the EA declared
to lapse, or on an intake row whose thread the user never wrote in; a
proposal on one he wrote in or kept open. An intake row lapses only while
its whole thread asks nothing: a later ask keeps it. The briefing names the closed rows once under "Quietly
handled", and the nightly reconcile can propose `lapsed` for a row the
EA wrote whose thread shows the chance ended (the results came out, the
event was held). Work still owed after its date never lapses. The
reconcile leaves a row that lapses on its own to that run, so no card goes
up for a row code closes by morning, and the bot takes down a live close
card once none of its rows still waits on the user.

A row the EA writes from chat with no mail behind it (`ledger.chat_row`)
can never close on mail evidence, so its date ends it. `add` takes the
date its description names ("Review Tuesday team run of show") as
`event_date` when it has no `--deadline`, follow-up date or
`--closes-on`, and warns loudly when there is none. Once that date passes,
`close_lapsed` proposes the close under `date_passed` (never a close; a
row that waits on others is left alone). A last action that names a
document the EA made (`~/.ea/docs/`, `~/.ea/letters/`) is kept as the
row's `delivered`; on a `draft_pending` row it proposes the close under
`delivered`. A `task` or `deadline` row whose description says someone
else does the work is stored as `waiting`; such a row stays off the
do-list, the decisions and the hand-offs until its date passes or its
thread asks the user something, and the briefing's line for it is
code's, never an action a model made up. A row closed with
`--duplicate-of` hands the row it repeats its date when its mail is
newer, and closes it too when the close carries the user's words
(`--user-said`, from a model lane once they are found); a confirmed
duplicate proposal hands over the date only.

Every transition (close, reopen, renew, propose, confirm, reject) is a
row in `ledger_events` with its signal, actor and evidence, and `ledger.py
closure-report` counts per signal the closes later reopened (false
closes) or renewed, the proposals confirmed and rejected, the closes the
user had to state, and the hill climb's state for the signal. Every other
change to a row is an event too, written in the same transaction as the
change (`record_change`): `add` for a new row (every path, through
`lodge`) and one `update` for each write through `patch` (every writer
above, and a carded or noted proposal), or the transition its caller
names there (`hold`, `unhold`). A reopen keeps its own event, and the
update beside it leaves out what the reopen records. A refresh the syncs
rewrite many times a day records none: `patch` takes a named reason from
`ledger.QUIET` (the thread brief, the kept-mail stamp), and such a write
may change that one key and nothing else. Its evidence says what changed: short
values as `[old, new]` (`meta.<key>` for metadata), the thread ids
(`conversation_id`, `gmail_thread_id`) whole whatever their length, text and structured
values (a description, notes, a last action, the sender) as their lengths
and short hashes, never the words; `what` for the owner's act it records
(`later`, `waiting`); `verb`; and `via` (the run and whether the process
is the owner's). The actor is the caller's own word (`--actor` on every
writing verb, or the library caller's: `owner`, `lane:<name>`,
`detector:<name>`, `code:<name>`), `unknown` when it names none; `--surface`
(home, card, chat) says where. On a verb whose actor column the close
policy fills (close, propose, confirm, reject, a reopen), the caller's
words go in the evidence (`caller`, `surface`). A failed event is noted
on stderr and never fails the write. A reader keeps to the kinds it knows
(`closure.HISTORY_KINDS` are the transitions): the review's and the deeper
briefing's history, the hill climb, the labels, the owner's earlier word
and `closure-report` leave `add` and `update` out. The detector-sibling sweep takes only the asks that came before
the evidence; an archive closes one row per mail; a linked send on another
thread closes its row alone. `graph_client` records every mail move the EA
makes (`ea_moves.py`, owner-private), and `ledger_sync` never reads an EA
move as the user's archive. A close archives the thread only when nothing
on it is open. `closure_scrubber.py check` also runs hourly between the
briefings (cron), so evidence closes a row before the user has to. Its
Graph reads are bounded (`read_graph`): the fields the signals use, capped
pages, a calendar window sized to the open scheduling rows, a 240-second
limit and one retry ladder per run.

The harness scores precision on closes and recall on closed-or-proposed;
`auto_recall` (closed with no click) is the floor to raise.

Ten signals in `preprocessor/closure_scrubber.py` run before every briefing.
Five join on `conversation_id`; `confirmation_email` joins cross-conversation
on a machine-sender allowlist. Four reach rows with no conversation id:
`sender_reply_match` (the user's Sent mail, joined on the recipient address,
or since 2026-09-02 on a "First Last" the description spells out when the row
has no address), `project_member_completion` (an inbound from a project
member whose SUBJECT asserts completion, when the entry is the project's only
open row), `meeting_response_sent` (2026-09-02: the user's own
Accepted/Declined/Tentative for the invite an RSVP-shaped row quotes) and
`identifier_siblings_closed` (2026-09-02: every manuscript or proposal id the
row's description names was closed elsewhere by the user's own archive or
triage action, never by a scrubber match; standing "monitor ... per policy"
rows are exempt). The last three each answer one of the stale items that led
the 2026-09-02 briefing. `scrub_closures` also reads `outlook_archive`,
because archiving a conversation moves the user's own sent copy out of Sent
Items and a folder-scoped Sent view therefore hides finished threads.

A row no signal reaches gets one fact from the same sent mail: the user's
later messages to its people in another conversation
(`ledger.wrote_elsewhere`, metadata `elsewhere`; a row with a Gmail thread
id alone reads the Gmail sent read the reply signal makes, its thread ids,
times and recipients). It is no signal: on one
mailbox over six weeks such a message answered the row 18 times and was
followed by the user's own reply in the row's thread 25 times. The ranking,
Home, the reply queue and the briefings say it instead of "reply owed";
`draft_gate` rule 8 offers the row rather than drafting it; a drafting
turn's item block names those threads and says to read them first; the
email writer reads the user's own messages there for a row its
`--ledger-id` names and keeps them out of the body
(`email_writer.already_said`, under the keep decision of "Where the body
goes"); the
nightly reconcile reads them beside the row's own, and its `done` there is
`llm:reconcile-elsewhere`, a proposal until the hill climb earns it the
quiet tier.

Two more layers sit around the scrubber since 2026-09-02, both from the user's
"are these really open?" request. **The pre-send audit**
(`preprocessor/open_claims_audit.py`) runs inside run-agent.sh after a
briefing draft validates and before it posts: it finds every open ledger
row the draft presents as open (its id, its today_top slot, or two of its
distinctive words on one line of the draft), gathers contrary evidence at
the scrubber's own standard (two row words in a subject, or one when the
mail is with the row's correspondent by address or spelled-out name; a
meeting response only when an RSVP-shaped row quotes the invite; closed
rows sharing a manuscript/proposal id), and asks a tool-less sonnet call
for a verdict on the rows that have evidence. The remote briefing passes
the rows it renders by id: each is asked with or without mail evidence,
and its evidence adds mail in the row's own thread, archived mail from
the person a waiting row waits on, and rows closed since with the same
thread or correspondent, notes included. Kept mail is removed before a
hosted model's verdict. With another hosted model than Claude on the
`review` task, that model gives the verdict and the rewrite
(`open_claims_audit.py ask`). `done` rows get a close
proposal (`ledger.py propose`; they stay open for the user's confirm) and
are logged to the missed-closure backlog (source `pre-send-audit`); the
agent then rewrites its draft once with a `PRE-SEND AUDIT RESULT` note. Open is not the whole test: a row the draft
names that a future `follow_up_after` or `snooze_until` parks
(`ledger.parked_until`) goes under `parked` with no model call, needs three
of its words on one line, and the note tells the rewrite to drop it.
`build_today_top` skips parked rows, and the briefing JSON stamps
`parked_until` on them. Nothing posts from the audit, and a rewrite
that fails validation is discarded. **Item feedback**
(`preprocessor/item_feedback.py`, dashboard buttons, `/api/op`
`disposition`): done / not_mine / snooze / still_open with a note, each
routed to the ledger AND to the place that learns from it (the
missed-closure log, the preferences calibration, or a `confirmed_open_at`
stamp the audit honours for a week). Logs:
`~/.ea/logs/open-claims-audit.jsonl`, `~/.ea/logs/item-feedback.jsonl`.

THE CEILING IS ID CAPTURE, NOT THE SIGNALS. Measured against a corpus
rebuilt from production history: an entry with no `conversation_id`
scores 0% closure recall at every revision of the scrubber ever shipped,
while the identical entry carrying the id scores 100%. That corpus is
owner-private (`scripts/build_closure_corpus.py` writes it to
`~/.ea-private/closure_corpus.real.json`); the committed
`tests/fixtures/closure_corpus.json` is invented data from
`tests/fixtures/closure_corpus_synthetic.py` with the same orphan and
repaired-twin pairs. `ledger.py add`
therefore derives `conversation_id` from `source_message_id`, warns on stderr
when a row has no ids at all, and `ledger.py repair-ids` backfills history.

Regression safety: `preprocessor/closure_harness.py` executes the real
scrubber per corpus case in a sandbox and scores precision AND recall;
`tests/test_closure_recall.py` fails the wall when either drops, on the
synthetic corpus always and on the real one when it is present. Every change
to this pipeline before 2026-08-28 was justified by a false-positive count
alone, which a scrubber that closed nothing would have passed.

Three rules bound what one thread's evidence can close. **A reopen
outranks older evidence:** `ledger.py update --status open` on a closed row
stamps `reopened_at`, and every scrubber signal measures "after the entry"
from the later of `date_identified` and `reopened_at`, so the reply, sibling
close or meeting that a human already overruled never closes the row again
(the structural veto store only knows closes the scrubber itself made).
**A wait is delivered by the other side:** a `waiting` row
(`ledger.is_waiting`) is never closed by the user's own send, neither by
`user_replied_*` nor by the Send / Done: I sent it / No reply needed buttons. **Siblings sweep only
duplicates:** the detector rows (`ledger.DETECTOR_PREFIXES`) are several
rows for one ask, so `ledger.py close`, `ledger_sync` and `closed_sibling`
sweep each other; a task or a wait the EA logged from the same thread is its
own obligation and stays open, and the buttons close the thread's detector
row before any other. Corpus cases from a white paper, a wait on a
sponsor's answer and a journal manuscript pin all three.
