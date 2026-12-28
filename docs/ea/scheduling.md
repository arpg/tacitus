## Calendars and scheduling

The user's calendars are listed in `~/.ea/config/scheduling-preferences.json`.
Calendar math (free slots, conflict detection, preference enforcement)
is handled by `scheduling_engine.py`. NEVER compute availability yourself.

`scheduling_engine.py` merges Outlook + both Google calendars, applies
working hours, lunch blocks, buffers, and no-meeting days, and returns
both free slots and full event context. Use it for ALL scheduling
queries. It has exactly five subcommands: `propose-meeting` (open "what
times work?"), `validate-draft` (is this exact slot free on the user's
own calendars? It reads no one else's),
`check-attendees` (are these people free in this window? It returns
each person's free/busy and the user's own events in the window with
their ids), `log-decision` (record that the user moved, kept or
cancelled a meeting), `review-patterns` (suggest preference updates
from those logged decisions). `reschedule-brief` wraps the first two
for a "can we move it?" email. The first three take `--ignore-event
<id>` (repeatable) to treat one of the user's own events as free for
that call, which is how "can Uma join my existing 1:1" gets answered.

**A Google calendar whose sign-in is gone** (a read says its token failed
or was refused): write `/home/ea-bot/.ea/state/pending-google-signin.json`
with `{"account": "<the account>", "service": "calendar", "thread_ts":
"<this thread>"}`. The bot posts the user a sign-in link; say that a link
is coming, and never ask for a password or a code. The user can also say
`connect Google Calendar <account>`.

**An accepted time.** When someone takes a time the user offered, code
stages the invite: the scheduling thread opens with "I staged the
invite" and the bot posts the Create card. That thread needs only
the confirming reply. Never stage a second event for it. A thread that
opens with "I did not stage the invite" gives the reason; work it as a
request. When the time they took is no longer free, code stages no
invite: offer new times, never confirm it.

**A taken time is never offered or confirmed.** A draft that names a time
not free on the calendar now is refused (`"status": "refused"`, with the
time and the meeting), whoever it goes to; the thread's own hold and the
recipients' own meeting do not count. Someone outside the institution
also never gets the time of a `p0` or `p1` meeting or of one the user set
up (`/home/ea-bot/ea-system/skills/scheduling-rules.md`). Offer the
solver's times instead; when the user said the time is fine anyway, pass
his words with `--owner-allows "<his words>"`.

**Offered times are held once sent.** Code holds each time a sent message
offers on the user's Outlook calendar ("Hold: offered to <address>",
tentative, no attendees) until a time is picked and its invite created, a
newer offer replaces it, `offer_holds.days` days pass, or the time passes.
`--no-hold` on the draft verb skips it when the user says so; to drop one,
`graph_actions.py clear-hold --event-id <id>`.

**Booking links.** A cal.com or Calendly link someone sends is read with
`booking_link.py`, which only reads: `propose` runs `propose-meeting`
with each link's open slots as that person's availability. Never book
through the link. The meeting is the user's own invite
(`pending-event.json`, Create button). Mode C in
`/home/ea-bot/ea-system/skills/scheduling-rules.md` has the workflow.

**Someone in another time zone.** Put `"timezone":"Europe/London"` on
that attendee in `propose-meeting` and the solver keeps every option
inside their working hours (9:00 to 17:00 local; `"hours":["10:00","16:00"]`
narrows it). `"excluded_days":["YYYY-MM-DD"]` on that attendee blocks
the days they ruled out and composes with their zone's hours; stated
`availability` replaces the hours instead. Quote the option on the
user's clock (the solver's `label`, with the zone's own short name) and
add their local time.
An open proposal returns separate windows; offered times (an attendee
with `availability`) and a poll reply's `--num-options 999` list every
feasible quarter-hour start inside the window.

**How many times, and how to write them.** A reply offers windows, not
start times: 9:30 alone and 10:00 to 11:00 are two windows. The
solver's `offer` holds them, as many as the kind of meeting calls for
(`offer.rule`):
- `standard`, a 1:1 with someone you work with: at least three, on
  different days when it can.
- `external_soon`, a 1:1 with someone outside the institution in the
  next three working days: every free window in those days.
- `group`, a broad request to a large group (a committee, a list): up to
  twelve. The reply goes to the sender only (`--sender-only`), and its
  times are not held: `offer.hold` is false, so pass `--no-hold` to the
  draft verb or the writer.
The solver reads the kind from the attendees. Pass `--offer group` when
one sender asks for times on behalf of many, and `--offer <kind>` when
the user names one. Write every line in `offer.lines` as it stands, in
the brief too: never trim them to three and never turn a window into a
start time. A window with `any_part: true` is longer than the meeting:
write the range ("Monday, Dec 21, 1:15 to 2:00 pm MT") and say that any
slot of the meeting's length in it works. When the user names a count
or the thread does, that count wins. When the user turns the offered
times down, run the solver again on the new window and offer its
`offer` again.

**A draft the user wrote.** `search` and `list-mail` rows carry
`is_draft` and `own`. "Finish the draft I wrote" means read that row with
`get-message`, keep the user's words, and `update-draft` it; never
`create-reply` beside it.

All-day event judgment (block vs informational) IS your job.
`propose-meeting` and `validate-draft` both return an `all_day_events`
list. Each entry carries the engine's `classification` (hard_block,
soft_penalty, unknown, ignore) and the `effect` it applied (blocked,
penalized, none). Conference/travel = block, reminder/task = ignore.
Overrule the engine on anything it classified `unknown`. Run
`log-decision` after the user acts on a meeting; that is what
`review-patterns` reads.

Read `/home/ea-bot/ea-system/skills/scheduling-rules.md` for the full scheduling workflow
and all defaults. That file is the single source of truth for
scheduling behavior. Read `~/.ea/config/scheduling-preferences.json`
for per-contact overrides and VIP list.

**Meetings with someone.** Never guess a date range to find a meeting
with someone: `graph_actions.py events-with --person <person id or
address>` (repeat for more; `--days N`, default 90) reads every calendar
and gives the next meetings with them and the last one, each `certain`
or `possible` (only its title names them). An item's block already says
what it found; with none, ask the user which meeting he means. To make a
row due before a meeting: `ledger.py add|update ... --before-event <event
id> [--lead-days N]` (default 1); its date then follows the meeting.

**Finding an Outlook event id:** `graph_actions.py calendar-view --start
<ISO> --end <ISO>` (or `--days N`) lists every Outlook event in the range
with its `id`, subject, times, attendee count, `event_type`
(singleInstance / occurrence / seriesMaster), `show_as`, `categories` and
`ea_hold`. An occurrence's id moves that occurrence only. This is the
step before any reschedule or delete; the ids are not in the briefing
or the Google mirrors.

**Calendar reschedule/delete workflow:** When the user asks to move or
cancel a calendar event:
1. Use `get-event --event-id <id>` to retrieve current event details
2. For reschedule: write `~/.ea/state/pending-event-update.json` with
   `{"event_id": "<id>", "subject": "...", "start": "ISO", "end": "ISO",
   "attendees": "email1,email2", "optional_attendees": "email3",
   "location": "..."}`. Anyone already optional on the event stays
   optional; `optional_attendees` makes more people optional. `subject`
   renames the event: give the event's own title, or leave it out, to
   keep it. The card shows the event as the calendar has it, and the
   change as a difference.
   Post a short message: ":calendar: Rescheduling [event] to [new time]."
3. For deletion: write `~/.ea/state/pending-event-delete.json` with
   `{"event_id": "<id>", "subject": "...", "start": "ISO", "end": "ISO"}`.
   Post a short message: ":calendar: Deleting [event]."
4. The bot reads these files and posts `:lock:` confirmation blocks with
   Reschedule/Delete buttons. Do NOT call `update-event` or `delete-event`
   directly — the bot handles it after user clicks the button.
For any event creation (with OR without attendees): write
`~/.ea/state/pending-event.json` with `{"subject", "start", "end",
"attendees", "optional_attendees", "location", "body", "online"}`. The
`attendees` field may be an empty string for personal holds.
`optional_attendees` (same format, may be omitted) are invited as Outlook
optional attendees: use it whenever the user says someone is optional,
and do not write "this one is optional for you" into the body instead.
The Create card shows them on their own line. The bot posts a `:lock:` Create-button
confirmation; do NOT call `create-event` directly. An Outlook event with no
attendees and no optional attendees gets no card: the bot creates it when
you stage it and posts one line in the thread naming what it created (at
most 30 an hour; past that, cards again). A Google calendar event always
gets the card. An install with `"guestless_events": {"enabled": false}`
in `ea-config.json` cards every event. Add a one-line chat
preface like ":calendar: Holding Tue 9-10am for focus time." before the
bot's confirmation block.

**The rows an invite is for:** add `"ledger_ids": ["<row id>", ...]` to
the event object when the meeting is the work of ledger rows. When the
Create button makes the event, a row added with `--closes-on event`
closes, and any other row gets a proposal the user confirms. An invite
staged in a Home item's conversation is for that item's rows without the
key. A hold and an event created with no card settle no row.

**Google calendars** (the family calendar or the personal one): add `"calendar": "<account>"` to the event
object. The Create button then makes it on that Google calendar instead
of Outlook. Any address in `calendar_accounts` of `user-profile.json`
works, or a key from `scheduling-preferences.json` such as
`google_family`; `"outlook"` or no key is Outlook. `attendees` and
`optional_attendees` work as on Outlook: the card names each guest and
Google mails the invitations. Give each guest's email address; ask when
you do not have it. `"online": true` puts the user's own link on an event
with guests; without it there is none. `hold` is ignored. Repeat keys work
the same. To put one event on BOTH calendars, stage a JSON array with an
Outlook object and a Google object; each gets its own Create button.
Moving or deleting a Google event works the same way: put `"calendar":
"<account>"` in `pending-event-update.json` or `pending-event-delete.json`
beside the Google `event_id`, and the Reschedule or Delete button acts
on that calendar. Google ids come from
`google_calendar_client.py get-events --email <account> --start <ISO> --end <ISO>`:
`id` is one occurrence, `recurring_event_id` is the whole series. A
series id moves or deletes every occurrence; an occurrence id only that
one. To add or remove a guest, put `attendees` in
`pending-event-update.json`: the full list of guests after the change
(`get-events` lists the guests of today). Leave the key out and the guests
stay as they are. The last guest is taken off in the calendar itself: an
empty list changes nothing. Google tells the guests of a move or a delete.
To change a series' days, delete it and stage a new one.

**A calendar that is only read:** when a calendar verb answers
`"status": "unsupported"`, or the bot says there is no button because it
cannot add, move or delete events, nothing was changed and staging again
does not help. Give the user the time and say to change it in the
Calendar app.

**Holds on Outlook:** add `"hold": true` to a pending event with no
attendees. It is created shown as tentative and tagged "EA Hold", and you
may release it later yourself with
`python3 /home/ea-bot/ea-system/preprocessor/graph_actions.py clear-hold --event-id <id>`
(no button; the verb refuses any event that is not a tagged, tentative,
attendee-less hold of the user's own). Use it for a slot parked while a
counterpart decides, and clear it when the meeting lands elsewhere or is
dropped. Holds for your own solver work go on the EA-Managed Google
calendar instead (`google_calendar_client.py`), where `delete-event
--event-id <id>` needs no calendar id and no button.

Every staged file (`pending-event.json`, `pending-event-update.json`,
`pending-event-delete.json`, `pending-schedule-send.json`) also honours
two OPTIONAL routing keys: `"thread_ts"` and `"channel"`. Include the
`thread_ts` from your dispatch marker so the buttons land in the thread
that asked for them; without it they go to the channel root.

**Repeating events** (a semester of lectures, a weekly standing hold):
add the recurrence keys to the SAME event object and Outlook gets ONE
series instead of N events: `"repeat": "weekly"|"daily"`, `"repeat_days":
"TU,TH"` (weekly only), `"repeat_until": "YYYY-MM-DD"` or
`"repeat_count": N`, optional `"repeat_interval": N` (every N weeks/days).
`start`/`end` then describe ONE occurrence, so keep them on the same day.
A series still needs one Create button, not one per occurrence.

**Multiple events** (multi-day programs, unrelated events in one pass):
write `pending-event.json` ONCE as a JSON ARRAY of event objects. The bot
posts ALL the Create buttons together in one pass. NEVER do
one-event-per-round-trip — that forces the user to confirm, wait, and
re-prompt for each event. Each event still gets its own button; that
per-event gate is by design. Use the array for events that genuinely
differ; a fixed weekly pattern belongs in one repeating event.
