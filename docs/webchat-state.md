# Web chat: the state of a conversation (contract, v0)

Every thread in the web chat gets one **state**, shown as a sticker on
its card. A **Needs you** view gathers the threads that wait on the owner
across every channel. These include mail that needs a reply, a question
the bot asked, a card with live buttons, and a scheduling thread waiting
for a pick. Rules set the state when the evidence is decisive. A model
sets the state when the evidence is not. The owner can override the state
with one tap. The web chat's default is one list (docs/webchat.md, Home,
"One list"). With one list, the Needs you view and its count give way to
Home. Home lists each `needs_you` conversation that is not already about
one of its items.

The bot side is `botcore/botcore/chat/thread_state.py`, which contains
the rules, the model step's prompt and parser, and the engine. The
store and routes are in `web_frontend.py`. The EA's ledger read and
model route are in `preprocessor/web_thread_state.py`. "Changes from
v0" at the end of this page lists where this page departs from the
contract as first agreed.

## States

| state | meaning | sticker (plain words) |
|---|---|---|
| `needs_you` | the owner's next action is required | "Needs you" |
| `working` | the bot is on it (its hourglass is up, or the owner's last message has no reply yet) | "Working" |
| `waiting` | waiting on someone else or on a date (a reply from a third party, a snooze, a deadline ahead) | "Waiting" |
| `done` | closed: nothing left to do here | "Done" |
| `none` | no action implied (a briefing, a digest, a notice, small talk) | no sticker |

The `by` field records who set the state: `rule`, `model` or `owner`. An
`owner` state is sticky. Rules and the model do not change it until
a new message arrives in the thread after the owner set it. The `reason`
field contains one short plain sentence for the owner. Examples: "The
card still has its Send button", "You asked for the budget draft and the
bot has not answered", "The model read the thread: the colleague has not
replied yet".

## Rules (decisive, in this order; the first that fires wins)

1. Owner override newer than the last message: keep it. His Not done
   on a conversation whose item is now held (it holds the item, as on
   Home and the cards) reads as put aside: `waiting`, by him, "You put
   this aside for now." When the hold ends with nothing new in the
   conversation, his Not done stands: `needs_you`, "You put this aside,
   and it needs you again."
1b. A conversation imported from the retired Zulip front end (its key is
   Zulip's, `stream:<id>:topic:<topic>`) whose owner has not written in
   it in the web chat within `ACTIVE_DAYS`: `none`, by rule, "This
   conversation came from the old chat: it needs nothing from you until
   you write in it." A message of his own brings the other rules back.
   `preprocessor/imported_threads.py` ends the states set before this
   rule (a dry run by default; `--apply` writes them; never a state the
   owner set).
1a. The owner's change to a live card. The owner wrote after every card
   the conversation holds or links to (after its posting, a revision in
   place and its outcome), and the bot has not answered (rule 3's test):
   the owner is changing what the card holds ("make it shorter", "add the
   budget line"), and the card is about to be replaced.
   - within 20 minutes of the owner's message (or of the bot's last
     progress line): `working`, "Tacitus is working on your change.";
   - past 20 minutes, or a failed turn: `needs_you`, "Tacitus did not
     answer this. Ask again." (a stuck turn, as in rule 3).
   Once the bot answers (a new card, a card revised in place, or a
   message), rules 2 and 2b decide again. A finished turn with no words
   and a message the history copy took in are no answer and no change:
   rules 2 and 2b decide. The rule runs where rule 2 finds a live card in
   the thread and where rule 2b finds a live linked card, so it outranks
   only those two, and rule 2a keeps its place.
2. A card in the thread whose buttons are live (and no rule 1a):
   `needs_you`. A card is live while its row is still a `card` (the bot
   has recorded no outcome: a pressed card becomes a `status` row with
   the bot's status line), it has an action or a select, and it is
   younger than the card registry keeps cards (7 days; an older card's
   buttons no longer act). A card marked `undo` is never live: it is a
   note of something already done whose button only undoes it (the
   closure hill climb's note for a row it closed at once, with Not done),
   and it waits on nobody. A Send or Create card that lives in the
   conversation that asked for it (docs/webchat.md, Home, "Where you
   answer: in the conversation") is such a card: rule 2 and rule 4 read it
   there, and the store links no conversation to a card in itself.
2a. The relay's notice of a new device (its text names the pairing code):
   `needs_you` ("A phone waits for your approval.") while a device with
   that code waits for approval, `done` once it is approved or removed.
   With no relay running the rule waits, and rule 7 applies.
2b. The conversation's cards in Action requests. A card the owner asked
   for in another conversation is posted in the DM (the web app's Action
   requests), and the bot leaves a one-line pointer where it was asked
   ("The Send button for this draft is in Action requests: [open it](...)",
   or "in your DM" on Slack and in what the store held before, or "in its
   conversation" for a card that lives in another conversation; Create, Reschedule, Delete, Schedule,
   Publish and a plugin's button alike). The store links the two (Store,
   `card_link`). One linked card still live (rule 2's test, and no rule
   1a): `needs_you`, "Its request in Action requests waits for you." A press
   under way within 20 minutes: `working`. Every linked card acted on
   (rule 4's status line, or a text card's) and no owner message in
   the conversation after the last of them: `done`, "Its card was
   handled: <its status line in plain words>" ("Its cards were handled:
   ..." for several). A failed or expired card, a press stuck past 20
   minutes, or a link to a card the store does not hold decides
   nothing, and the later rules run; the model then reads
   each linked card as one line (The model). A bot line after the
   outcome does not reopen it; an owner message does.
3. The owner wrote last, and the bot has posted nothing since but
   progress lines (`:hourglass...`) or a failed-turn notice (`:x:`,
   `:warning:`):
   - a failed turn (the `x` or `warning` reaction on the owner's message,
     or a failed-turn notice): `needs_you`, "Tacitus did not answer this.
     Ask again.";
   - within 20 minutes of the owner's message (or of the bot's last
     progress line): `working`;
   - past 20 minutes: `needs_you`, "Tacitus did not answer this. Ask
     again." (a stuck turn).
   The bot's check on the owner's message (a finished turn with no words)
   and a message the history copy took in (its reactions are not
   copied) are not decisive here.
3c. A card whose status line shows the bot acting on the press
   (`:hourglass...`, "Sending...") within the last 20 minutes: `working`.
4. A card acted on (its status line as the bot records it: Sent, Created,
   Done, Cancelled; not a failure, `:x:` or `:warning:`, and not an
   expiry, `:zzz:`) and no later message that asks anything (a later
   owner message, or a bot message with a question mark outside links
   and code): `done`. A close-proposal card with no answer for 7 days
   gives way to an expiry line (its rows stay on the briefing's "Looks
   done?" line), so its thread leaves Needs you: rule 7 then reads it as
   a post that needs nothing.
5. Dropped. The bot's `white_check_mark` sits on nearly every owner
   message, including threads that ended open: it marks a finished turn,
   not a closed conversation. A thread that ends on the bot's prose goes
   to the model; silence for some hours is no rule either.
5a. An item the owner put aside: when every item its linked rows belong
   to is held (Not done, `ledger.is_held`) or covered by his no-reply
   word, and one is held: `waiting`, "You put this aside for now." A
   message from Tacitus does not end it; the hold's own ends do (new mail
   on its thread, its date near, his own work on it). His own message in
   the conversation is his work: it ends the hold (`ledger.py unhold`),
   as Home's note does. The host reads the word (`stands`, from the rows
   as they are now) for each batch of threads with linked rows.
6. A ledger row linked to the thread (by a conversation id or a
   `ledger_id` in a card, or a row id in the text): an `open` or
   `follow_up` row of type `response_needed`, `scheduling` or
   `draft_pending` -> `needs_you`; else a row whose status is `waiting` or
   `snoozed` -> `waiting`; else, when every linked row is `completed` ->
   `done`. An open row of any other type (`task`, `deadline`, `waiting`,
   `reimbursement`, `dispute`) is no rule: the thread goes to the model
   with the row's type, status, deadline and last action. Under the
   owner's standing word that no reply is needed, covering every item the
   rows belong to (no open row on them but the reply, no reopen since), an
   open reply row needs nothing: `done`, "You said this needs no reply."
   (the same admission as the model's answer). A live card, an
   unanswered or failed turn and his own tap still say needs you: they
   are about the conversation, not the item.
7. The thread's first message is from the bot and the owner never wrote
   in it: `none`, whatever it says, whether or not a notifier key was
   recorded and whether or not its title matches a known pattern. Only
   the earlier rules give such a thread a state: a live card (2), a
   new-device notice (2a), a linked card (2b), the bot acting on a press
   or a card acted on (3c, 4), or a linked ledger row (6). The notifier
   key and the title only name the post in the reason, in plain words:
   "The morning briefing: it needs nothing from you until you write in
   it." ("A digest", "The weekly audit", "A health check from Tacitus",
   "A notice from Tacitus" for a recorded notifier key, "A card from
   Tacitus", else "A post from Tacitus").
   So a thread Tacitus started with a question in it gets no sticker
   until the owner engages. A briefing hand-off still gets its sticker
   through its ledger link (rule 6). The closure analysis found 94% of
   automated posts never touched by the owner, and over 99% of health
   and ops posts, so a missed ask in an untouched post is the rare case,
   and a notice the model read as an ask ("held back, review") is the
   common one.
8. Otherwise: ask the model. The owner has written in every thread that
   gets here.

## The stale shelf

A `needs_you` or `waiting` state is stale when its conversation has been
quiet for 7 days. Quiet is measured from the newer of two timestamps: the
thread's last message (the bot's nudge does not count), and the owner's own
tap (an owner-set state is fresh for 7 days from the tap). The state's own
`at` timestamp does not count. A new state on an old conversation therefore
goes straight to the shelf. The rules and the model re-judge old
conversations all the time. A state set today on a conversation that has
been quiet for a month is not this week's work. Each tick sets every mark
from that age, in both directions. A message that lands takes the
conversation off the shelf. Each time a mark changes, one `thread_state`
event is emitted. A write of the state does the same for its own row
(`thread_state.is_stale`). The threads rows, the needs rows, the POST's
answer and every `thread_state` event carry `stale`. The app shows a stale
state with a muted sticker. Today does not list it (The app).
The sticker still counts its days from `state_at`. The conversation's own
age is the row's `last_at`, or `state_at` when `state_by` is `owner`. The
app has this value in every row.

## The nudge

When a `needs_you` conversation's owner last wrote in it 24 hours ago or
more, the bot posts one line there: "Still need this? Reply here, or tap
Done." A conversation the owner never wrote in gets no nudge. The
state's own `at` does not count. The conversation must not be on the
stale shelf: a conversation active within 7 days is eligible, an older
one shelves instead. The bot nudges each conversation at most once,
tracked in the `nudges` table. The bot never nudges a state the owner
set, because the owner just said so (Not done). The bot never nudges a
conversation that opens with an automated post (rule 7's test: a
notifier key, or the title patterns) or with a card. The bot never
nudges while a card in it or linked to it is live, because its button is
the nudge. At most 10 nudges per tick, the longest waiting first, in
channels that are not archived. The bot sends none while the owner's
quiet hours hold (the EA's `quiet_hours.should_defer("normal")`; a check
that fails counts as quiet).

The nudge is a bot message that exists only in the web store. The
`post_nudge` function writes the message and its `nudges` row in one
transaction. The nudge shows in the thread and counts as unread, like
any other bot message. It sends no push notification. In shadow mode,
nothing reaches the primary. The rules engine and the model never read
the nudge. The engine drops the ids listed in `nudges` from the thread
it evaluates. Because of this, `judged_seq` stays where it was. No rule
moves. The model is not asked again. Through the relay, the nudge is one
more message.

## The model

The routing table (docs/model-routing.md) has a task called
`thread_state`. Its default value is `local`. The engine reads this route
once per tick (`web_thread_state.route`):

- `local` (set to local, with a local model set up): the engine calls the
  local endpoint (`remote_llm.chat`, purpose `chat-thread-state`, with
  the answer's JSON schema), the same way `tagging` uses it. It makes one
  call per thread.
- `hosted` (set to hosted, or set to local or auto with no local model
  set up: the table reads `local` with no endpoint as hosted): the engine
  calls Claude. It makes one call per tick (below).
- `auto` (set to auto, with a local model): the engine tries the local
  model first. When the local model does not answer (it is down, or its
  circuit breaker is open), the threads it left that tick go to the
  hosted call.

The model is asked only about threads the owner has written in. Rule 7
settles every thread that Tacitus started and the owner never wrote
in.

Input: the thread's messages (author, time,
text, card titles and outcomes; never a card's body, fields or quoted
mail), one line for each card the conversation links to in Action
requests, placed by the time it last changed, in the shape of a card in
the thread (`[bot, <time>] card "Confirm send" in Action requests: Sent.`;
`: failed` for a failed press, without its words; `: expired` past the
card registry's 7 days; `: waiting for a button` while live; a link to
no card the store holds gives no line), the channel's kind and
name, the linked ledger rows' type, status, deadline and last action,
the owner's own word on the items the conversation names (below), and
today's date. The prompt is
`thread_state.PROMPT`. Output, JSON only: `{"state": one of the five,
"reason": "<one sentence in plain words>", "confidence": 0..1}`, parsed
strictly (one object, a code fence allowed, nothing else; exactly those
three keys). The reason kept is its first sentence without Markdown or
emoji codes. Below 0.6 confidence, and on an answer that does not
parse, the thread keeps its previous state (`none` when it had none),
`by` is `model` and the reason says the model was unsure or gave no
answer it could use. A call that no model answers writes nothing; the
next tick asks again.

**The hosted step.** This is one tool-less run of the Claude CLI as the
resident (`mail_privacy._run_claude`: the call the nightly ledger
reconcile, the briefing's pre-send review and the scheduling backstop
make). It uses the `thread_state` model from the `models` section of
`ea-config.json`, or `opus` if none is set, with a 5-minute limit. It
runs in the bot's own process on a worker thread of the engine, never as
a chat turn. The rules keep running on every change while it waits.
While one call is under way, the next tick starts none. One call holds
up to 20 threads, newest first, as many as fit 100 KB of prompt (a
command-line argument holds 128 KiB). The rest wait for the next tick.
The prompt is `thread_state.BATCH_PROMPT`. It uses the same words as the
local prompt. Each thread's part (`batch_part`: its channel, its linked
rows, the owner's word and its messages, as the local prompt gives them,
at what the keep rule below lets a hosted model read) sits under a ref
line (`=== conversation c1 ===`). A message line always opens with its
author, so no message can forge a ref line. Output: one JSON array of
`{"ref", "state", "reason", "confidence"}`. The output is parsed as
strictly as the local answer (`parse_batch`: one array, a code fence
allowed, nothing else; each item has exactly those keys, checked as
`parse_answer` checks one). The same 0.6 confidence floor applies. A
thread whose item fails the checks, or that the array answers twice,
keeps its state as an answer that does not parse does. A thread the
array leaves out writes nothing and is asked again next tick. An answer
that is no array at all counts as an answer that does not parse for each
thread. A run that fails (no login, a usage limit, the time limit)
writes nothing, keeps every state, and is logged once an hour. The next
tick asks again. Cost: one hosted call a tick at most (every 5 minutes),
and none when no thread is due. A change the rules leave open brings the
tick forward only for the local model. The hosted call keeps the
5-minute pace, and one call holds what the tick gathers. What Claude
reads is the thread text a chat turn in that topic shows it when the
chat runs hosted. With the `chat` task set to local, set `thread_state`
to local too to keep chat text off the hosted model. Each answer the
observer hears carries `via` (local or hosted). Its closure label keeps
it as `model_via`. `closure_eval.py` scores the two models apart
(docs/ea/closure-signals.md, "By model").

**What the model reads about items.** The thread-state call is a lane
that runs on its own, never a turn the owner started. What a hosted
model may read about a conversation follows the keep level of what the
conversation is about (`web_thread_state.about`, through
`item_context.for_conversations` and its one keep decision, `view`):

- What it covers: the rows it links to, the mail conversations its cards
  name, the thread an alert or a hand-off opened for an item
  (`item_threads`), and the cards it links to in Action requests. Its
  level is the strictest of theirs (`keep_gate`, failing closed: mail
  whose records cannot be read is `local`). The level controls which
  conversations reach the hosted model.
- Its messages go to the hosted model only when that level is `full`.
  The messages mix the owner's words with Tacitus's, and a turn he
  started may have read kept mail into them. A conversation about
  anything kept below `full` is not in the hosted call at all: no ref
  line, no rows, no messages. The owner's own model reads it whole
  (`web_thread_state.kept_answer`, whatever the route, when a local
  model is set up). When no local model answers, code sets its state,
  `by` rule, so a model reads it again once one can
  (`thread_state.code_state`: the owner's standing word; an open linked
  row is needs you, or waiting when it waits on someone; Tacitus's last
  message asks him something; else the state stays).
- A conversation that names no item has no level to read. On an install
  that keeps mail on its own machine (a local model is set up) it reads
  as `local` and goes the same way: a turn he started may have restated
  kept mail in it without naming the mail. On an install with
  no local model it goes to the hosted call: a rule the user stated keeps
  the text of that mail out of the turns, so the conversation holds none.
  With `chat_reads` at `full` his typed turns read that mail by his own
  choice, so there such a conversation can restate it in the call.
- In the hosted call each linked row goes at its item's view (a kept
  row: its type, status and date and the fixed line, never its last
  action), and a card's title at its own items' level (a kept card:
  `home_screen.kept_title`, and its outcome in one word). Today only
  conversations at `full` reach the call, so these views are a second
  wall, not the first.
- A failure to read any of this keeps every conversation of that batch
  off the hosted model.

The owner's word reaches both models as his word
(`item_context.owner_word`): his quote where he gave one, else the
decision in plain words that say whose words they are ("by his tap; the
app's words for it", "Tacitus's note, not his words"). The close note of
a row his word closed is left out of the row. A reopen ends his word at
once. The model proposes and code admits (`thread_state.admit`): when his
word that no reply is needed covers every item the conversation names (no
open row on them but the reply he said needs none), or he holds one with
Not done and the rest are covered or held, the model may set done, none,
waiting or working. A needs you becomes done
("You said this needs no reply.") or waiting
("You put this aside for now."). The closure label keeps the model's own
state beside the one written. The rules hold to the same word (rules 1,
5a and 6).

Each call's record (`item_work`, task `thread_state`) names the items it
was about, with their keep level and the views the call took. An answer
code held to his word is a `verdict`. A state code set with no model is
a `decision`. With the item context shadow on, each tick also compares
every conversation's state with the state of the items it names. It uses
codes and hashed keys only, and changes neither
(`item_context.py report`). It reports `done_open` (the conversation
says done; an item it names is open and needs him), `held_needs_you` (it
says needs you; an item is held), and `no_reply_needs_you` (it says
needs you; his no-reply word covers every item), with who set the
conversation's state. It also reports `kept_off` (a conversation the
keep rule holds off the hosted model, counted on either route) and
`kept_code` (one code set), `linked` or `unlinked`. It also reports
`not_done_unheld` (a Not done that held nothing, so it needs him as
before), `linked` or `unlinked`.

When the model runs: a tick every 5 minutes. The tick first runs the
rules over every thread with a message in the last 14 days (newest
first, at most 500; channels not archived). A rule that turns with time
(the 20 minutes, a card's age, a ledger row closed, a phone approved)
moves the sticker with no new message. The rules also run over every
thread in Needs you, whatever its age (500 threads in all at most). A
state the rules now settle moves on the next tick: a model's state on a
thread the owner never wrote in turns `none` with no new message. It
then asks the model about the threads the rules leave open (each one the
owner has written in) whose newest `seq` is past the `judged_seq`
recorded for them, or whose state a rule set and no rule holds now,
newest first. On the local model, 20 calls per tick at most, and none
after a call that no model answered. On the hosted model, one call. The
first tick runs at start. With the local model, a change the rules
cannot settle brings the next tick forward to one minute after the last
one. Rules run at once on every event that changes a thread (a message,
a card outcome, a reaction, in the bot or a command-line sender: the
engine reads the store's event log every second). A sticker never waits
for the model when a rule is decisive.

The event stream counts live events from the moment it subscribes. Its
watermark is read under the store's lock with the subscription. An
event a client causes as soon as it reads the stream's first line is
never taken for an old one.

## Store

Opening the store creates new tables in `webchat.sqlite`:

```
thread_state(channel TEXT, thread_key TEXT, state TEXT, by TEXT, reason TEXT,
             at REAL, judged_seq INTEGER, stale INT DEFAULT 0,
             PRIMARY KEY (channel, thread_key))
thread_origin(channel TEXT, thread_key TEXT, origin TEXT, at REAL,
              PRIMARY KEY (channel, thread_key))
```

`judged_seq` is the newest message sequence number that the state was
judged on. For the owner's override, it is the newest sequence number
when the owner set the override. `at` changes when the state, `by`, or
the reason changes. A write that changes only `judged_seq` is silent. A
rule's or the model's write never replaces a newer write. The write is
dropped when the row was judged on a newer message, or when the owner
set the override on the same message or a newer one. `stale` is the
stale shelf's mark. A store from before this column existed gets the
column at 0. `thread_origin` holds the notifier key of an automated post
that opened the thread. This is `chat_notify`'s channel key, or
`notifier` for its other posts. Rule 7 reads `thread_origin`. A moved
thread takes both rows with it.

```
card_link(channel TEXT, thread_key TEXT, card_channel TEXT, card_id TEXT, at REAL,
          PRIMARY KEY (channel, thread_key, card_channel, card_id))
nudges(channel TEXT, thread_key TEXT, msg_id TEXT, at REAL, PRIMARY KEY (channel, thread_key))
```

`card_link` links a conversation to a card in another thread. A card row's own JSON names the
conversation it reports back to, using `ea_channel` and `thread_ts` as the card registry keeps them.
The store creates the link when the card is stored or changed, through post_card and mirror_card
alike. A bot message that holds a pointer links the conversation it sits in to the card its link
names. The pointer is the web chat's hash route (`#/<channel>/<thread>/<message>`) or Slack's
permalink. A card in the conversation's own thread is not linked. The rows the store held before the
table existed are linked once, when the states start. This is tracked by the meta key
`card_link_backfill`. The rules then run on every linked conversation in a channel that is not
archived, whatever its age. At most 500 conversations are processed. A change to a card (`card`,
`status`, or `update` event) runs the rules on the conversations linked to it. A moved conversation
takes its links and its nudge with it. A card filed in another channel stays linked.

Each override is also a labelled example: one JSON line in
`thread-state-labels.jsonl` beside the store (the owner-private dir,
0600), `{"at", "channel", "thread_key", "state", "previous_state",
"previous_by", "message_count"}`, never any text, so the model step can
be scored later.

**Closure labels.** The EA hands the engine an observer
(`web_thread_state.observe`): each owner tap and each model answer (its
state and confidence) also becomes a record in the closure label store,
`<private dir>/evals/closure-labels.jsonl`, with the thread's features
as the rules read them then and no text. A nightly `closure_labels.py
collect` adds the card outcomes, the ledger's closes, reopens and
proposals, the missed-closure log, and any tap the observer missed;
`closure_eval.py` scores the rules, the model and the ledger pipeline
against the owner's labels. A tap also writes back to a linked ledger
row where that is safe. Done on a live "This looks done" card's thread
is the card's Close: it confirms the rows the card's buttons name, and
the card gives way to its status line, so one tap settles the card, the
rows and the thread. Done elsewhere confirms a linked row that carries a
close proposal, and closes any other open linked row on the owner's word
(its mail is archived as any close archives it) and logs the missed
closure. Not done rejects a close proposal (on a live card, its Not
done) or reopens a row a signal closed in the last 7 days, and holds
each row it kept open or opened again; any other open linked row is held
as it is (at most 3). Not done means what it means on Home and the cards:
still open, not now (docs/webchat.md, "Open, not now"). The engine then
reads the thread again, and rule 1 puts it aside. A Not done with nothing
to hold (no linked row, or none open) is as before: needs you, and the
shadow counts it (`not_done_unheld`). See docs/ea/closure-signals.md.

The header button flips its label when a rule changes the open thread's state. A
press on a card settles it a moment later. A tap that lands within 2 seconds of
a flip was aimed at the old label, so the app drops it. A card's Done followed
at once by the header's Done never lands as Not done.

## API (under `base_path`, owner-only like the rest)

- `GET /api/channels/<id>/threads` (the existing threads route) rows gain `state`, `state_by`, `state_reason`, `state_at` and `stale`; a thread with no state row has `"state": "none"`, `state_by` and `state_at` null, `state_reason` "" and `stale` false.
- `GET /api/needs` -> `{"threads": [...]}`: every thread whose state is `needs_you` and not stale (a stale one is on the shelf, and `waiting` is the other side's move), in channels that are not archived, less one the owner put aside (`aside`), each row as the threads route gives it plus `channel` and `channel_name`, newest first (by `last_at`). The state engine and Today read the whole set in the store (`WebStore.needs`), not this route. Cap 200. One query; it moves no read mark (the app does not call it: Today lists what waits, and this route is for the relay). `needs` is a reserved channel id: the store refuses a channel with it.
- `POST /api/threads/<channel>/<thread_key>/state` (both parts URL-encoded) body `{"state": "done" | "needs_you" | "waiting"}` -> the thread's row as the threads route gives it, with `channel_name`; `state_by` becomes `owner`. Only those three are settable (400 for anything else, 404 for an unknown channel or thread; a message id names its thread). Through the relay this is a chat action, allowed for an approved device at "chat" (it changes no mail and sends nothing); a device kept off the card buttons may still take it.
- SSE event `thread_state`: `{"channel", "thread_key", "state", "by", "reason", "at", "stale", "tap", "aside"}` on every change (`aside`: put aside with Not done, `thread_state.put_aside`), and whenever a state's stale mark changes (on or off the shelf).

A threads row:

```json
{"seq": 41, "channel": "dm", "id": "w41", "thread_key": "t41", "author": "bot",
 "kind": "card", "text": ":lock: **Confirm send**", "card": {"...": "..."}, "file": null,
 "reactions": [], "posted_at": 1793570000.0, "updated_at": 1793570000.0,
 "reply_count": 0, "last_at": 1793570000.0, "state": "needs_you", "state_by": "rule",
 "state_reason": "The card \"Confirm send\" still has its buttons.", "state_at": 1793570001.2,
 "stale": false}
```

A needs row is the same as a threads row, with `"channel_name": "dm"`.

## The app

- **Sticker** on each thread card: top-right beside the time. `needs_you` filled in the orange with
  weight (docs/webchat.md, One orange), `waiting` in the ink on the wash, `working` muted with a small pulse (none under reduced
  motion), `done` muted with a check. `none` shows nothing. The reason is the card's `title`
  attribute and is read by screen readers.
- **What waits on the owner** is on Today, one ranked list from `/api/home` (docs/webchat.md,
  Today); the app makes no read of `/api/needs` and draws no Needs you list, "This week" part or
  "Older" shelf. A conversation folded at
  Today's foot (Still open) has one button, "Done with the N conversations". This button asks once
  and then posts `done` to the state route for each conversation, one at a time.
- **A stale sticker** is muted (grey on the wash, no orange) and says how long the state has waited: "Needs
  you · 9 days", "Waiting · 16 days", in every list.
- **Filter chips** at the top of a channel's thread list: All, Needs you, Waiting, Done. The choice
  is per browser (localStorage), default All.
- **Override**: in the thread header a small button "Done" (or "Not done" when the state is done).
  Long-press on a card does the same on a phone. It calls the state route. The sticker updates from
  the SSE event. After a Not done, the item holds its place and the sticker is "Waiting"
  ("You put this aside for now."). The conversation leaves the Needs you list: it is under the
  Waiting chip of its channel.
- The app keeps every id and class the tests pin. New strings are plain words. The line cap in
  `test_the_app_stays_small` rises with a reason line.

## Out of scope for v0

Slack does not support stickers. In shadow mode, the state is stored
only in the web store.

## Changes from v0

The original contract is recorded in the first commit of this
page. The bot side changed it in the following ways:

- **The conversation learns its card's outcome.** The closure analysis found
  that 63% of cards come from an owner conversation whose state never saw the
  card in the DM. Rule 2b, the `card_link` table and its backfill are new. A
  change to a card runs the rules on its conversations.
- **The stale shelf.** A state open past a day is usually abandoned. The data
  shows that 78% of the owner conversations open at 24 hours never settle, and
  13 of 16 live cards were 9 to 32 days old. The `stale` flag is set on the
  rows and the events, marked by the tick past 7 days. The app shows the muted
  sticker with its age.
- **The nudge** after 24 hours (the `nudges` table): one line, sent once, never
  read by the rules or the model.
- **The stale age is the conversation's, not the state's.** The first eval
  against the owner's taps showed that every state was new, so nothing was
  shelved for a week while Needs you filled with old conversations. `stale`
  counts from the thread's last message or the owner's tap, whichever is newer,
  checked both ways each tick. A new state on an old conversation is stale at
  once. The nudge's 24 hours count from the owner's last message (or tap), and
  it never goes to a conversation on the shelf.
- **Rule 7 covers every thread the owner never wrote in.** A notice the history
  copy took in with no notifier key, matching no title pattern, got "Needs you"
  because the model read "held back, review" as an ask. A thread Tacitus
  started that the owner never wrote in is `none` unless an earlier rule fired.
  The model reads only threads the owner wrote in. The tick runs the rules over
  every thread in Needs you too, so the model's old states there turn `none` at
  once. The nudge needs the owner's message or tap.
- **The hosted model step** is built. The same eval showed that the local model
  called every tapped conversation needs_you, and the owner marked them done.
  `hosted`, and `local` or `auto` with no local model set up, ask Claude, one
  call a tick over up to 20 threads. `auto` with a local model hands it the
  threads the local model could not answer.
- **The owner's change to a card outranks the card** (rule 1a: a reply such as
  "make it shorter" under a live card kept the sticker on Needs you while the
  bot worked on the change and the card was about to be replaced). An owner
  message after every card the conversation holds or links to, with no answer
  yet, is `working` ("Tacitus is working on your change.") for 20 minutes and a
  stuck turn after, ahead of rules 2 and 2b. A new card, a revised card or a
  message from the bot hands the conversation back to them. Every other rule
  keeps its place, and the model is not asked about more threads than before.
  Its closure label's rule id is `1a-reply-over-card`; its stuck turn is
  `3-stuck`, as rule 3's is.

- **From the closure analysis** (the owner's past conversations, cards
  and ledger rows): rule 5 (the bot's check => done) is dropped. Rule 3
  has a second half: no answer past 20 minutes, or a failed turn, is
  `needs_you` ("Tacitus did not answer this. Ask again."). Rule 6 hands
  an open row of a type outside the three to the model with its deadline
  and last action, and reads `waiting` as a status. Rule 2a (the
  new-device notice) is new. Overrides are logged as labelled examples.
  The model's reason is cut to one sentence.
- **The threads route** is the existing `/api/channels/<id>/threads`,
  not `/api/threads?channel=<id>`.
- **Rule 2** counts a card older than the card registry's 7 days as not
  live. **Rule 3c** (the bot acting on a press) is added beside rule 3.
  **Rule 4** does not count a failed status line (`:x:`, `:warning:`) as
  acted on, and "asks anything" is a later owner message or a bot
  question mark.
- **Rule 7** reads a notifier key that `chat_notify` records in
  `thread_origin` when it posts.
- **The model**: an answer that does not parse keeps the previous state,
  like low confidence does. A call no model answers writes nothing.
- **The tick** runs the rules over every active thread (cap 500) before
  the model pass. It re-asks the model about a rule's state that no
  longer holds. It comes forward to one minute after a change the rules
  left open.
- **`/api/needs`** leaves out archived channels, and `needs` is a
  reserved channel id. **The POST** answers the thread's row (with
  `channel_name`), as the app reads it.
- **Writing back to the ledger**, out of scope in v0, is in: an owner's
  Done closes a linked open row on their word and logs the missed
  closure. Not done rejects a proposal or reopens a recent automatic
  close (docs/ea/closure-signals.md). The engine has an `observer` for
  this, which also keeps each tap and model answer as a closure label.
- **The store** writes never go back: a stale model answer or a rule
  never replaces a newer judgment or the owner's override. A moved
  thread takes its state.
- **Linked cards reach the model** (a failed or expired card in the DM
  left rule 2b undecided, and the model's prompt did not say the card
  existed): each linked card is one line in the prompt's messages, local
  and hosted alike. Both prompts say what a card in Action requests is.
- **No nudge after Not done** (the nudge asked "Still need this?" a day
  after the owner tapped Not done): a state the owner set is never
  nudged. The nudge's clock is the owner's last message alone.
