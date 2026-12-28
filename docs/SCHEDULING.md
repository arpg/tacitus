# Scheduling System

The EA scheduling system proposes meeting times by merging multiple
calendars, applying preference constraints, and solving for optimal
slots using constraint programming.

## Overview

The `propose-meeting` command in `scheduling_engine.py` is the single
entry point for all scheduling. It:

1. Reads the user's merged calendar (Outlook + Google accounts)
2. Checks internal attendees' availability via Microsoft Graph API
3. Accepts stated availability windows for external attendees
4. Applies hard and soft constraints read live from tokened events on
   the EA-Managed calendar (numeric weights come from
   `scheduling-preferences.json`)
5. Solves for the best slots using Google OR-Tools CP-SAT
6. Returns ranked options and conditional options (e.g., movable 1:1s)

```bash
python3 preprocessor/scheduling_engine.py propose-meeting \
  --duration 30 --days-ahead 7 --num-options 5 \
  --attendees '[{"email":"person@example.edu","name":"Name","type":"internal"}]'
```

## Preferences model

Scheduling truth lives in three layers. The first two are calendars the
user can see and drag; only numeric tuning stays in config.

**Layer 1, busy.** Every real meeting on Outlook and the blocking
Google calendars hard-blocks its slot through the merged busy view. A
meeting with two or more attendees is immovable by construction and
needs no declaration anywhere. This is why the EA-Managed calendar does
not carry a copy of every meeting: a mirror of an ordinary meeting would
change nothing the solver does.

**Layer 2, rules.** Day/time policy lives as tokened, usually
recurring events on the EA-Managed calendar. The leading word of the
title is the token; the rest is a human label the solver echoes back in
its output:

| token | meaning | effect |
|-------|---------|--------|
| `wh`  | working hours | slots proposed ONLY inside these windows |
| `nm`  | no meetings | hard block (lunch, no-meeting Friday) |
| `p0`  | hard constraint | hard block |
| `p1`  | strong preference | large soft penalty (`p1` weight) |
| `p2`  | mild preference | small soft penalty (`p2` weight) |
| `wr`  | working remotely | informational only, never blocks |

There is **no config fallback**: if the horizon has no `wh` window,
`propose-meeting` returns an error rather than guessing hours. The
solver's output carries `calendar_preferences.tokens` (exactly what was
read, with every token key present so an empty list means "that rule
does not exist right now"), `excluded` (what was dropped and by which
token), and per-option `applied_preferences`. Weekends are hard-blocked
regardless of tokens.

**Layer 3, movability declarations (`[auto]` mirrors).** The calendar
protection reconciler (`preprocessor/calendar_reconciler.py`, cron every
30 minutes) reflects EVERY timed event that costs the user time as an
`[auto]` event on EA-Managed: a series as ONE recurring mirror anchored
to the source series id, a one-off meeting as one single mirror anchored
to its event id, and a series whose pattern has no RRULE form (monthly,
yearly) occurrence by occurrence. The rule name is written into the
event description. The token level is the movability policy, defaulted
from the meeting's shape and thereafter owned by the user:

| source shape | default mirror | meaning |
|---|---|---|
| a level on the source title (`p0 ...`, `[note]`) | that level | the user's own label; wins over every default |
| an event on the family calendar | `[note] [auto]` | visible, never blocks |
| a mirror the user deleted | `[note] [auto]` | released; deleting the note too ends it |
| invite not accepted (tentative, no response) | `p2 [auto]` | on the calendar, not yet a commitment |
| zero other people | `p0 [auto]` | personal commitment (lecture, visit, hold); never offered away |
| 1:1 with someone inside the institution | `p1 [auto]` | offerable in relaxation and as a poll overbook, ranked down |
| 1:1 with someone outside it | `p0 [auto]` | a moved outside meeting takes weeks to land |
| group meeting | `p0 [auto]` | stands; nobody offers away a department meeting |

"Other people" leaves out the user and rooms; a title that names a 1:1
("1:1", "1-on-1", "A <> B", "Sam / Pat") counts as one even when the
other person appears under two addresses. A one-off already covered by a
hand-placed token of the same or a higher level gets no mirror, and a
one-off mirror stays after its meeting ends; a one-off moved or
cancelled while still ahead retimes or removes its mirror without a
chat post.

Editing the token word on a mirror changes the policy (promote a `p1`
1:1 to `p0` and it becomes untouchable); the reconciler preserves level
edits and manages times only. Lifecycle follows the source: a moved
series retimes the mirror, a deleted series removes it, and a single
cancelled source instance (a lecture skipped for a holiday) cancels the
matching mirror occurrence. The USER deleting a mirror is a decision:
logged to `scheduling-decisions.json` as a release and never recreated.
The reconciler never touches events lacking the `[auto]` marker, and a
failed source fetch freezes that source's mirrors instead of removing
them.

The solver reads the mirror level in place of the raw event
(`_build_busy_intervals`, `_mirror_level`): `p0` blocks and is never
offered away, `p1` blocks but the relaxation pass may offer it, `p2`
does not block (its token adds the p2 penalty) and `[note]` is free
time. An option that sits on a `p2` or `[note]` event says "Overlaps X".
Events find their mirror by the reconciler's source key (Exchange series
or event id, Google calendar and series or event id); a Google copy of
an Exchange series finds the Exchange mirror by its identical
occurrence. An event with no mirror yet, made since the last reconciler
run, keeps the exactly-one-attendee heuristic below. Beyond solver ranking, the
declarations drive poll filling (`skills/fill-poll.md`): `p0` overlaps
are never offered in a Doodle/When2Meet response, `p1` overlaps are the
overbook candidates, which is what makes high-stakes polls (deans,
defenses, sponsors) answerable with maximum honest availability.

Remaining soft signals with no calendar token: clustering (prefer slots
near existing meetings; there is no separate back-to-back penalty) and
a slight preference for earlier days in the window. Both are weights,
not time rules (see the weight reference below).

### Relaxation passes

When the primary pass finds fewer options than requested, the solver
runs a relaxation pass:

- **movable_1on1**: Treats 1:1 meetings as soft conflicts. A 1:1 is an
  event with EXACTLY one attendee besides the organizer
  (`_is_movable_block`). Zero attendees is a personal block and is
  never offered away; non-token EA-Managed holds are the exception,
  since holds are reclaimable by design. These appear as
  `conditional_options` with a label like "Move 1:1 with Jordan
  (Tue 10:00) to accommodate."

Conditional options are presented separately so the user can decide
whether to move the conflicting meeting. A slot covered by any `p0`
token, including an `[auto]` mirror, survives relaxation: it is a hard
block in both passes.

### All-day event handling

All-day events are classified by the solver using keywords:

- **Hard block**: "conference", "travel", "vacation", "out of office"
- **Soft penalty**: "hold", "tentative", "placeholder"
- **Ignored**: "deadline", "reminder", "birthday", "task"

The LLM makes the final judgment call on ambiguous all-day events.

An event that runs from midnight to midnight on the user's clock is an
all-day event, also when its calendar does not mark it as one. Its title
is judged as above until it has an `[auto]` mirror on the EA-Managed
calendar. Then the level of the mirror decides, as for any other meeting:
`p0` closes the day and `[note]` leaves it free.

Any other timed event is busy from its start to its end, however long: a
workshop from Monday 08:00 to Tuesday 18:00 leaves Tuesday evening free.
A day whose working hours are all under such an event is listed in
`infeasible_days` (`unavailable_days` in the briefing) with the name of
the event.

A timed event that the calendar shows as free, or that the user declined,
costs no time, at any length. One kind stays busy: an invite from someone
else that the user accepted, also when it came marked as free, because that
mark is the organizer's. The solver and the `[auto]` mirrors ask the same
function (`preprocessor/event_time.py`), so an event that costs no time has
no mirror, and every answer (free time in the briefing, offered times, the
check of a named time) agrees. An EA hold and a tentative event stay busy.
A level on the title (`p0 ...`) has no effect on an event that costs no time.

### Informational events (`[note]`)

Some calendar entries record WHEN something happens without committing
the user's time: the house cleaner, a delivery window, someone else's
travel. Any event whose title contains `[note]` is dropped from the busy
intervals the solver builds. An all-day `[note]` is also dropped from the
list handed to the LLM for the block-or-ignore judgment above.

The marker works on ANY calendar and matches anywhere in the title,
case-insensitively, so `[note] house cleaner` and `house cleaner [note]`
both work and an existing event can be tagged in place without retyping
its title. That is what separates it from the preference tokens (`wh`,
`nm`, `p0`, `p1`, `p2`, `wr`), which must lead the title and only carry
meaning on the EA-Managed calendar. See `skills/scheduling-rules.md` for
the token vocabulary.

Implemented as `_is_note_event()` in `scheduling_engine.py`, applied in
`_build_busy_intervals()` and `_get_all_day_events_on_date()`.

## Contact resolution

Attendee email addresses are resolved via Microsoft Graph People API
(`resolve-contact` command). The solver uses:

- **Internal attendees** (`type: "internal"`): the user's own domain (`@example.edu` here)
  addresses. Their free/busy is checked via Graph API `getSchedule`.
- **External attendees** (`type: "external"`): Provide `availability`
  windows parsed from their email (e.g., "I'm free Tuesday 2-5 PM").
  The solver intersects these with the organizer's availability.

## Solver behavior

The CP-SAT solver:

1. Builds a grid of 15-minute slot indices across the search window
2. Hard-blocks slots that violate hard constraints
3. Assigns soft costs to remaining slots based on preferences
4. Minimizes total weighted cost to find optimal slots
5. Returns up to `num_options` ranked results
6. If fewer than `num_options` found, runs relaxation passes

Calendar sources checked:
- Outlook (via Graph API, in preprocessor)
- Google Calendar primary (via Google Calendar API)
- Google Calendar secondary (optional, configurable)

## Preference tuning guide

Day/time rules are calendar events, and changing one is a calendar
operation: drag or edit the tokened event on the EA-Managed calendar in
any Google Calendar UI, and the solver reflects it on its next run. The
solver reads no config keys for working hours, preferred hours, no-meeting
blocks or no-meeting days (`working_hours`, `preferred_hours`,
`no_meeting_blocks`, `no_meeting_days`), and has no fallback for them; a
`scheduling-preferences.json` without them is correct.

### Change working hours

Drag the recurring `wh Working Hours` event (e.g. `wh` 9:00-17:00
Mon-Thu). Windows can differ per day: a separate shorter `wh Friday
working hours` event gives Friday its own hours. Deleting all `wh`
events for a period makes `propose-meeting` return an error for that
period, so a standing `wh` series should always exist. While the
calendar read before each briefing and scheduling check finds no `wh`
event in the days it reads ahead, the web chat's status light shows
"Working hours are not set" (a warning, no push); the next read that
finds one clears it. With no EA-Managed calendar set up at all, an
`assistant` or `collaborator` install shows "No calendar for working
hours" the same way (a `reviewer` install shows nothing, since the
calendar is optional there); docs/SETUP.md, The EA-Managed calendar,
has the steps.

### Change preferred hours

Create or drag a `p2` event over the hours to DISCOURAGE, e.g.
`p2 Prefer mornings` covering 15:00-17:00. Slots inside it still appear
but rank lower. Use `p1` for a strong preference. Delete the event to
disable the preference.

### Add or remove lunch blocks and no-meeting days

Both are `nm` events: a recurring `nm Lunch` 12:00-13:00, or an all-day
recurring `nm No-meeting Friday`. Delete the event to reopen the time.

### Protect or release a standing commitment

Recurring attendee-less busy events are mirrored automatically as
`p0 [auto]` holds by the reconciler. To release one, delete the mirror
on the EA-Managed calendar: the release is logged and permanent. To
protect something the rule does not catch (e.g. a specific recurring
1:1 that must never be offered as movable), create a hand-placed `p0`
event over it; events without `[auto]` are yours and the reconciler
never touches them. Tag an event `[note]` anywhere in its title to mark
it informational: it stops blocking and stops being surfaced for
all-day judgment.

After manual UI edits, `google_calendar_client.py recolor-tokens`
restores the token color convention (green `wh`, red `nm`/`p0`, amber
`p1`/`p2`, graphite `wr`).

### Adjust solver weights

Add a `solver_weights` key to override any default weight:

```json
"solver_weights": {
  "lunch_overlap": 5.0,
  "after_preferred": 1.0
}
```

Higher values make the solver avoid those slots more strongly. A value
of 0 disables the penalty entirely.

## Weight reference

| Weight | Default | What it penalizes |
|--------|---------|-------------------|
| `after_preferred` | 0.5 | Slots at or after `preferred_hours.end` |
| `lunch_overlap` | 3.0 | Slots overlapping a lunch block |
| `preferred_slot_miss` | 2.0 | Outside a stated preference from `--constraints` |
| `preferred_window_miss` | 1.5 | Outside a preferred window constraint |
| `clustering` | 1.0 | Far from other meetings (breaks focus blocks) |
| `later_in_week` | 0.5 | Later working days in the search window (counted from its first day, not by weekday) |
| `all_day_hold_tentative` | 2.0 | Days with tentative/hold all-day events |
| `all_day_unknown` | 1.0 | Days with unclassified all-day events |

## Common scenarios

### "Find a time to meet with X next week"

```bash
python3 preprocessor/scheduling_engine.py propose-meeting \
  --duration 30 --days-ahead 7 --num-options 5 \
  --attendees '[{"email":"x@example.edu","name":"X","type":"internal"}]'
```

The solver checks both calendars, applies all preferences, and returns
5 ranked options. Morning slots rank highest (before 3 PM), afternoon
slots (3-5 PM) appear but rank lower.

### "When can I meet with an external collaborator who is free Tue/Thu afternoons?"

```bash
python3 preprocessor/scheduling_engine.py propose-meeting \
  --duration 60 --days-ahead 14 --num-options 5 \
  --attendees '[{"email":"collaborator@example.edu","name":"Collaborator","type":"external",
    "availability":[
      {"day":"2026-04-21","start":"13:00","end":"17:00"},
      {"day":"2026-04-23","start":"13:00","end":"17:00"}
    ]}]'
```

The solver intersects the external availability with the organizer's
free time and preferences.

### "Fill a When2Meet poll"

Treat the poll's time grid as an external attendee's availability.
The solver returns which poll slots are free, conflicted, or
conditionally available (movable 1:1s).

### "I need to meet with someone but my week is packed"

If the primary pass finds few options, the solver automatically tries
relaxation (movable 1:1s). Conditional options appear with labels like
"Move 1:1 with Jordan (Tue 10:00) to accommodate" so you can decide.

### "They said one of my times works"

No model stages this invite. The ten-minute intake and the hourly
check find the reply that takes a time from the user's last offer in
the thread, by its clock or by a day only that time has ("Tuesday works
for me", "Tuesday at 2:15 PM works", also when the offered Tuesday is
weeks away), also when an Outlook rule filed the reply in a folder, and
`sched_acceptance.py` builds the event: the thread's subject, the
accepted slot on the user's clock, the length from the reply, the offer
("a 30-minute Zoom") or the preference `preferred_duration_minutes`, the
one who accepted and the others the offer went to (at most three in all;
nobody only CC'd), and the user's video link unless the thread says
phone or in person. `validate-draft` checks the slot; a conflict is
named in the thread, and the Create card waits for the click. A turn
then drafts the confirming reply. Code hands the thread to the model
instead, with its reason in the first line, when the offer went to more
people or to someone else, the reply hedges ("probably", "instead") or
says they send the invite, the record alone chose one of several offered
times, the reply took a window longer than the meeting, no length is
known, or the time has passed. When the invite exists already (a Create
card for it waits, it was staged before, or the meeting is on the
calendar, even shown free), nothing is staged and no thread opens. For a
window longer than the meeting, that needs two things. First, the whole
message is a yes and nothing more: a condition, a request, a question or
a second time opens the thread. Second, the meeting is in the window: a
card or an event inside it, about as long as the offer says, with the
other person on it and nobody the offer did not go to. The event is not
cancelled, not declined, not part of a series and not made before their
answer; the name in a title does not count.

This check reads every calendar of yours: Outlook or the Mac's own, and
each Google account. At an exact time, a title that names the person
counts too, on your main calendar only: Outlook, the Mac's own, or the
Google account you chose for your calendar. On any other Google calendar
only a person on the event counts, since it may be a family's. An event
that everyone else on it declined never counts. A calendar that cannot be
read, or has no answer in a minute, proves nothing and takes nothing from
the others, so the thread opens or the card is posted as usual. The
thread's turn also looks for the meeting first (`events-with`), and
drafts nothing when it is booked.

A window is taken by its day too: you offer "Tuesday, 1:00-4:00 PM" and
they answer "Tuesday works". They named no start. With nothing more in
the message than a greeting, thanks and a signature, the Create card is
for the start of the window, and a line says that they named no start
time. With anything more in it ("Tuesday works, could we do it after
2?"), or with the meeting in the window already, the thread opens and the
start is left to find. "Tuesday at 1:00 works" names the start: the card
carries no such line. "Tuesday after 1:00" and "the 1:00 PM window" name
none.

An answer names a time by a weekday, a date, a clock, or a day and a
clock. One rule reads them all. The answer takes no time when it leaves a
doubt:

- It says no or maybe, or it asks ("Does Tue Dec 1 at 2:15 PM work?").
- It puts a condition ("if we can use Zoom"), or takes the time for one way
  to meet only ("only on Zoom").
- It only limits the start of a single time ("after 2:15 PM"), or names a
  part of the day that the time is not in ("Tuesday morning").
- Its clock is on their own zone ("2 PM my time", "2 PM London time").
- It likes another day or time better ("3 PM would be better").
- Two offered dates fit it, it says "next Tuesday" with no date, or "this
  Tuesday" when the offered one is later, or it names another date or
  month. An offered date that has passed does not count when a later one
  fits.

Words about something else do not undo the yes: "Tue Dec 1 at 2:15 PM
works. Can we use Zoom?", "..., I can't do Wednesday", "..., no need for
an agenda". Your own place is your clock: with your calendar on Mountain
Time, "2:15 PM Denver time" is 2:15 PM. An answer that gives both clocks
("2:15 PM MT / 4:15 PM my time works") takes your time.

An offer is read by the same clocks. "2 PM my time" from them and "2 PM
your time" from you name no time that Tacitus can place, so it offers no
invite for them. The same holds for "Times are in my time zone" from
them. "2 PM ET" is placed. A zone that stands once beside a list counts
for each time of the list that has no zone of its own: "Tue Dec 1 at 2
PM or 4 PM ET" is 2 PM ET and 4 PM ET. A line under another, a semicolon
and "Times are in ET" make a list too. An offer on both clocks counts on
yours, for each of its times: "2 PM (4 PM your time) or 10 AM (12 PM
your time)" from you is 2 PM and 10 AM. A place that Tacitus does not
know, beside a time you write, is your own clock. When you offer times
on their clock alone, a scheduling thread opens for a yes to a day or a
clock, and for any answer with a date and a clock: a question, a "maybe"
or another time. The thread says that you must check the hour.

When they write "2 PM ET" and your reply says "see you Tuesday at 2 PM",
you may repeat their words or mean 2 PM here, so Tacitus offers no invite.
"See you Tuesday at 2 PM MT" is clear.

A weekday alone in your reply is the next day of that name, but not when
the mail names a later date. After "Tue Dec 1 at 2 PM my time" on
November 20, "see you Tuesday at 12 PM" gets no invite. "See you Tuesday,
Dec 1 at 12 PM" does.

No answer is lost. A scheduling thread opens and reads the answer when
it names a date and clock you offered and leaves a doubt, says yes to a
day or a clock of one offered time with a doubt, takes more than one of
your times ("Tuesday or Wednesday works", "Either works for me"), names
another date and clock ("Thu Dec 3 at 1 PM", "Thu Dec 3 after 1 PM"),
asks for your date with a limit ("Could we do Tue Dec 1 after 2 PM?"), or
says yes to a clock you did not offer ("Tuesday and Wednesday after 3 PM
work"). No Create card appears for these. When the local model reads a
plain yes and their words name another hour or day ("4 PM works", "2:15
PM works, but 4 PM is better", "Let's do Wednesday") or say no yes to
the hour ("2:15 is a bit late"), the thread opens too. "Both work, let's
do Tuesday" takes Tuesday.

A yes to the day alone, beside an hour that can be on that day, opens a
thread and no card: "Tuesday works! I can come at 4 PM" is another hour,
and "Tuesday works. My flight leaves at 6 PM" is not, but code cannot
tell them apart. "Tuesday works. How about 3?" opens the thread that says
they named a time you did not offer. A yes that names your hour ("Tuesday at 2:15 works, my
flight leaves at 6 PM") gets its card.

Mail that Tacitus keeps away from hosted models opens no thread: the
reason goes on its item in your list. Any other answer stays in your
mail as an ordinary message.

An answer that takes an offered window leaves the start to your
confirming reply: "see you Tuesday at 2:30 PM" puts the invite at 2:30 PM.
When they limited the start ("Tuesday after 2 PM works") and your reply
does not name it, Tacitus offers no invite.

Your reply settles an answer that left a condition or a maybe: they write
"2:15 PM works if we can use Zoom", you write "Zoom is fine, see you
Tuesday", and the Send an invite button is for the date you offered. After
a no, a question or a time on their clock, only a reply that names one of
your times does.

The hour of a limit is no start. "Tuesday after 3 PM works" from them and
"see you Tuesday" from you give no invite for 3 PM; "see you Tuesday at
3:30 PM" does. When they ask for "Tue Dec 1 at 2 PM or after 4 PM", only
a reply that names 2 PM gets the invite for it. After "Tuesday at 2 PM or
Wednesday after 1 PM", "see you Tuesday" gets the invite for 2 PM, and
"see you then" gets none. "Reply by 5 PM Monday" is no limit. "From 2 PM for an hour"
and "from 2 until 3 PM" name a start.

A short yes takes no hour that nobody agreed on. When they refuse 2:15
PM, or name another hour ("Tuesday at 4 works"), "see you Tuesday" gets
no invite for the 2:15 PM you offered. The same holds when they leave
both of your times open and your reply does not say which day, and when
your reply sets another day than the one they took. Write one of your
offered hours in your reply, and its invite is there. A deadline for
something else ("Could you review the form by Friday at 5 PM?") is no
time to meet.

```bash
python3 preprocessor/sched_thread_state.py analyze --thread-file thread.json   # what the thread says
python3 preprocessor/sched_backtest.py --days 14                               # what code would have staged
```

## Scheduler trace (the chat guidepost)

Every Slack reply that involved the scheduling engine carries a
visible footer showing exactly which tool fired, with key args and
result count. Format:

```
Tuesday May 26: 9:00, 10:30, 10:45, 11:00, 11:15, 11:30 AM all free.
Want me to draft a reply?

─────
:calendar: propose-meeting (duration=30, days-ahead=7, attendees=2) → 6 options /1.2s
```

This is appended automatically by `ea-chat-bot.py:_format_scheduler_trace`
whenever `cr.tool_calls` contains a call to `scheduling_engine.py`,
`google_calendar_client.py get-events`/`create-event`/`update-event`/
`delete-event`, or `graph_actions.py get-event`/`create-event`/
`update-event`/`delete-event`. Replies that didn't touch any of those
get no footer (so the `:calendar:` marker stays meaningful).

The summary reads the call's whole output, not the stored snippet. A
verb that Graph failed reads `→ Outlook did not answer` or
`→ Outlook throttled`. On the Codex arm the time comes from the
command's start and end events (`codex_cli.clock_command`) and the
summary from `codex_cli.parse_events`' `summarize` hook, which the bot
sets to `_scheduler_trace_summary`.

If the trace would push the last reply chunk past 3000 chars (Slack's
practical message-size limit), it's posted as a separate follow-up
message instead.

### Per-exchange dump files

Each scheduling exchange also writes a forensic JSON dump to
`~/.ea-private/logs/scheduler/<YYYY-MM-DD>/<msg_ts>.json`, but ONLY when ≥1
scheduler tool actually fired (keeps the directory small). The dump
captures the user message, full tool-call args (un-truncated unlike
`slack-bot.log`), elapsed times, result snippets, the Claude text
output, and the trace posted to Slack, everything needed to
reproduce a "this reply was wrong" without re-running the pipeline.

To open the most-recent dump on the host:

```
ls -t ~/.ea-private/logs/scheduler/$(date +%F)/*.json | head -1 | xargs jq .
```

A day's folder 30 days old goes into `scheduler/<YYYYMM>.tar.gz` beside it
(members `<YYYY-MM-DD>/<msg_ts>.json`; the daily log rotation,
`preprocessor/log_rotate.py`), and twelve months of archives are kept.
