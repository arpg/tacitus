#!/usr/bin/env python3
"""Take ea-chat-bot.py apart by moving code, unchanged, into part modules
under preprocessor/chatbot/ (docs/dev/bot-split.md).

    python3 scripts/dev/bot_split.py plan              # each part: its spans, lines and bound names
    python3 scripts/dev/bot_split.py apply             # move every part in PARTS not moved yet
    python3 scripts/dev/bot_split.py apply --parts 3   # the first three parts only
    python3 scripts/dev/bot_split.py check             # the wiring, and each change since origin/main
    python3 scripts/dev/bot_split.py check --base <rev> # one move from <rev> to the work tree

A part is a list of spans of top-level statements of ea-chat-bot.py, named
by the first and last name they define. A span starts at the first line
after the statement before it that is not blank (so the comments above
its first statement come along) and ends at its last statement, or at a
comment line named by `start_at` and `end_at`; with `comments="stay"` it
starts at its first statement and the comments above stay in the bot.
The spans go into the part in the bot's order, or as listed with
`in_order=False`. `apply` cuts the spans out
of the work tree's ea-chat-bot.py, writes each part's module (its
docstring, the imports its code needs in the form the bot made them, the
names it is bound, then the spans as they were), and puts in the bot,
where the part's first span was, the import of every name the part
defines. A part whose names the bot no longer defines is done and is
left alone, so `apply` runs again after a merge: take the other side's
ea-chat-bot.py, run `apply`, and the parts are made again from it.

A part that reads a runtime object of the bot is bound it (`bind` lists
them; a part from part 3 on lists none and is bound every name it cannot
import); the bot binds them where it imports the part, or, when the bot
makes one of those names further down (a function defined later, a name
another part defines), right after the statement that makes the last of
them. Between the import and such a late bind no code of the part may run
while the bot is imported (`apply` refuses a statement there that could
call it). A name a part the bot imports earlier defines is imported from
that part, and `apply` rewrites a part already made that was bound such a
name. A part with `into` adds its spans to a part that is there. A
part's handlers keep their decorators: the part imports the bot's
registry, `app`, from the package, where the bot puts it as it makes it.

`check` proves two things. The structure, in any commit: every top-level
definition of the bot and its parts is in one file, the bot imports back
exactly the names each part defines, every name each file reads resolves
there, each part's BOUND names are bound by one bind call after the bot
makes them, no part imports the bot or loads a part with handlers before
its place, and a part with handlers takes the bot's registry. The move:
each change since the merge base with origin/main (each commit, then the
work tree) is taken on its own. A change that moves code (a function or
class changes file, or a part is new) must change no function or class
(the same AST: decorators, signature and body) and leave every other
statement as it was; what the move adds is listed by kind (the part
modules' docstrings and imports, the logger, the BOUND names and their
placeholders, and in the bot the imports, the bind calls and the
registry put on the package), and so is such a statement an earlier move
added and this one writes anew; the handlers register in the order
before. A change that edits code in place is listed as an edit, which
the move proof does not judge; a change that does both fails. With
`--base <rev>` the move proof runs from that revision to the work tree in
one step (a rerun of every part from a new main). Every problem is
printed, and the exit status is 1.
"""
from __future__ import annotations

import argparse
import ast
import builtins
import collections
import subprocess
import symtable
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BOT = "ea-chat-bot.py"
PKG = "preprocessor/chatbot"
LOGGER = 'log = logging.getLogger("ea-chat-bot")'
MOVED = "Moved from ea-chat-bot.py with every body unchanged (docs/dev/bot-split.md)."
# The bot's handler registry on the package, set where the bot makes it, so
# a part's @app.action decorators register on it as the part is imported.
REGISTRY = "_chatbot.app = app"
# Calls that, made while the bot is imported, run none of the code they are
# given or could reach: bind and the commute's set_hooks keep the functions
# they are given; the room lock's decorator wraps one, and the wrapper runs
# only when the room is opened.
INERT = {"_chatbot.bind", "_commute_order.set_hooks", "_one_room_at_a_time"}
REGISTRY_LINES = ["# A part's handlers register on this registry as the part is imported",
                  "# (preprocessor/chatbot/__init__.py, app; docs/dev/bot-split.md).",
                  REGISTRY]

# The parts, in the order they are made. A part imports only from parts the
# bot imports before it, and is bound what the rest of the bot holds. A part
# comes after the parts that take code it is bound, so its bind goes after
# their import, where a rerun one part at a time puts it too. `bind` names
# the bot's own runtime objects the part reads (chatbot.bind); a part that
# lists none is bound every name it reads that it cannot import. `anchor`
# names the statement the bot's import goes after, when it cannot go where
# the first span was. A part with `into` adds its spans to a part that is
# there already (one written as new code): `doc_edits` change that part's
# docstring and `bot_edits` the bot's comment above its import.
PARTS = [
    dict(module="sched_trace", title="The scheduler trace",
         doc="""The scheduler trace: which scheduling or calendar tool fired for an
exchange, with its key arguments, result and time, as a footer on the
reply and a JSON dump per exchange (docs/SCHEDULING.md).""",
         spans=[("_SCHEDULER_TOOL_PATTERNS", "_write_scheduler_dump")], bind=[]),

    dict(module="turns", title="A turn's clocks, what it carries and the turns running now",
         doc="""A turn's clocks, the words the owner typed for it, and the registry of
the turns running now: the in-flight message keys, one lock per session,
and each dispatch with its run id, kept in memory and mirrored to the
owner-private bot-inflight.json for a restart and the deploy hook.""",
         spans=[("STALL_SECONDS", "ROOM_TIMEOUT_SECONDS"), ("_active_lock", "SESSION_WAIT_MAX_S"),
                ("_session_lock", "_session_lock"), ("_dispatch_lock", "_prune_dispatches_locked"),
                ("_inflight_file", "_mono_dispatches_active"),
                ("_dispatches_active", "_dispatch_that_could_have_written"),
                ("_TURN_WORDS", "_TURN_WORDS_MAX"), ("_keep_owner_words", "_keep_owner_words")],
         bind=[]),

    dict(module="claude_run", title="Running Claude as the resident",
         doc="""Running Claude as the resident: the isolated command line (sudo -u
ea-bot, the lane's environment), the streamed run with its tool log,
retries and work record, the result, and stopping a thread's runs; and
the mediator's checks the command line and the staged ids use. The
isolation check itself stays in ea-chat-bot.py, which binds the user,
home and binary it settles at its start (docs/security-model.md, Layer 1).""",
         # The streamed run goes last, so its block ends where the file ends,
         # as it ended at the logging section in the bot.
         spans=[("_NOT_LOGGED_IN", "_login_lost_message"), ("_plain_mail_id", "_mediation_enabled"),
                ("_note_rate_limits", "_note_rate_limits"), ("_cancel_thread_runs", "_cancel_thread_runs"),
                ("_sudo_claude_cmd", "_turn_record_end")],
         in_order=False,
         bind=["EA_DIR", "SCRIPT_DIR", "EA_BOT_USER", "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "CLAUDE_BIN"]),

    dict(module="turn_prompt", title="What a turn's prompt is made of",
         doc="""What a turn's prompt is made of, outside the templates themselves: the
skills and operating instructions it loads, the lane directories, the
notes a thread turn reads, the mail it reads ahead, the briefing extract,
the conversation and project indexes, the scheduling context, the tools a
lane is granted and the tools text it reads.""",
         spans=[("_read_file_safe", "_detect_skill"), ("SIDE_HISTORY_NOTE", "OWNER_TEXT_RULE"),
                ("_STYLE_RULES", "_owner_staged"), ("ORDER_NOTE", "HANDOFF_KEPT_NOTE"),
                ("_detect_skills_logic", "_load_briefing_extract"),
                ("_CONV_INDEX_CACHE", "_load_disallowed_tools"), ("_MCP_TOOLS", "_tools_block")],
         bind=["EA_DIR", "SCRIPT_DIR", "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "FRONTEND",
               "REMOTE_ARM_ARGS", "_USER_GOOGLE_CALENDARS", "_resident_text"]),

    dict(module="cards", title="Confirmation cards",
         doc="""Confirmation cards: one pure function per card kind, from the
builder's inputs to a ConfirmationCard, and _post_card, which posts one
and records it in the card registry.""",
         spans=[dict(first="_CARD_EMDASH", last="_card_ref", start_at="# ── Confirmation cards",
                     end_at="# ── End confirmation cards")],
         bind=["FRONTEND", "_CARDS"]),

    dict(module="event_reads", title="Owner-side event reads",
         doc="""Owner-side event reads: the bot's own read of an event a Reschedule or
Delete card shows, as the owner, and the check at the click that the
event still reads the same.""",
         spans=[dict(first="_event_time_text", last="_recard_event_change",
                     start_at="# ── Owner-side event reads",
                     end_at="# ── End owner-side event reads")],
         bind=["SCRIPT_DIR", "_post_event_update_confirmation", "_post_event_delete_confirmation"]),

    dict(module="staged_claims", title="The staged-action claim protocol",
         doc="""The staged-action claim protocol: the files a turn stages for a
button, claimed by one consumer through an atomic rename, with the
staging tokens and the recovery of claims a crash left behind; and the
thread a staged action posts in.""",
         spans=[dict(first="STAGED_ACTION_FILES", last="_web_thread_channel",
                     start_at="# === staged-action claim protocol")],
         bind=["EA_DIR", "FRONTEND"]),

    dict(module="arms", title="The reply check and the turns of the other arms",
         doc="""The reply check for project rooms, and the turns the arms beside Claude
Code run: the Codex harness and its ghost window, the remote model's
scheduling turns and pipeline, what a withheld turn puts back, and
Claude's backstop of a remote turn.""",
         # The section's header stays in the bot above the import.
         spans=[dict(first="_REPLY_CHECK_LOG", last="_backstop_remote_turn", comments="stay")],
         bind=["SCRIPT_DIR", "FRONTEND", "CHANNEL_ID", "SCHED_CHANNEL_ID", "_USER_EMAIL",
               "_load_draft_confirms", "_draft_confirmation_state", "_replace_buttons_with_status",
               "_channel_scope", "_fetch_draft_body", "_refresh_send_confirmation"]),

    dict(module="handoffs", title="Hand-offs from the remote briefing",
         doc="""Hand-offs from the remote briefing (docs/llm-lanes.md): the items the
remote model queues for Claude, opened as one EA topic per batch with the
threads' briefs in one Claude turn, and the loop that runs it. The queue's
and the seen list's paths stay in ea-chat-bot.py, which makes them at its
start, and are bound here.""",
         spans=[("REMOTE_ESCALATION_INTERVAL_S", "remote_escalation_loop")],
         bind=["REMOTE_ESCALATIONS", "REMOTE_ESCALATIONS_SEEN", "FRONTEND", "CHANNEL_ID",
               "_resident_text", "_ledger_cli", "_note_turn_items", "_untrusted_field",
               "handle_message_async"]),

    # Part 2 (docs/dev/bot-split.md).
    dict(module="private_state", title="The owner-private stores",
         doc="""The owner-private stores: the path of an owner-only store in the
owner-only private directory, with the one-time copy of an older store
from the resident's state directory. A part that keeps a store makes its
path with it as the part is imported, so it is imported here, not bound.""",
         spans=[("_private_state", "_private_state")], bind=["EA_DIR"]),

    dict(module="cases", title="Work cases",
         doc="""Work cases (case_surface.py; letters through letter_surface.py): a new
case's one decision, one block per open case with its parts, dates and
states, the loud rungs of the date ladder and a new message on a case's
thread; the presses on them, the turns they start in the card's thread, and
the choices Home runs on a case.""",
         # Its turns run in the conversations the Replies part keeps for Home's
         # items, which the bot imports later: bound, not imported.
         spans=[("_LETTER_CARDS", "handle_case")],
         bind=["FRONTEND", "OWNER_USER_ID", "_CARDS", "_home_push", "_item_conversation",
               "_keep_item_conversation", "_one_list", "_replace_buttons_with_status",
               "_resolve_dm_channel", "_strip_slack_markup", "_verify_button_user",
               "handle_message_async"]),

    dict(module="replies", title="The Replies card and Home's items",
         doc="""The Replies card and Home's items: the replies that wait, on one card a
day or one request each, their taps and the turns that draft them, with
the restart-safe record of each turn; Home's items opened in place, the
choices only the bot runs for one, and the owner's notes on an item with
the one turn that reads each.""",
         # _reply_after_run stays in the bot: it reads _DRAINING, which the
         # bot's SIGTERM handler sets again (a global statement).
         spans=[("_REPLY_CARDS", "REPLY_LATER"), ("REPLY_ASK_SAY", "_reply_running"),
                ("_reply_draft_carded", "_home_mail")],
         bind=["CHANNEL_ID", "CLOSE_PROPOSAL_CHECK_S", "FRONTEND", "OWNER_USER_ID", "_CARDS",
               "_CARDS_HERE", "_GMAIL_ACCOUNT", "_LEDGER_OPEN_STATUSES", "_reply_after_run",
               "_build_send_confirmation", "_draft_confirmation_state", "_graph_json",
               "_handled_delete_draft", "_home_push", "_item_context", "_ledger_cli",
               "_load_draft_confirms", "_mark_draft_confirmation", "_one_list",
               "_open_project_channel", "_post_send_confirmation", "_proposal_mail_links",
               "_replace_buttons_with_status", "_resolve_dm_channel", "_rooms_on",
               "_verify_button_user", "handle_message_async"]),

    dict(module="sched_dialogue", title="The proactive scheduling dialogue",
         doc="""The proactive scheduling dialogue (docs/SCHEDULING.md): a scheduling
request the scheduling check queued, opened as a conversation in the
scheduling channel, with its acceptance and follow-up turns; the holds on
the times a sent offer promised (offer_holds), and the invite a confirming
reply leaves (invite_offer) with its Send invite button.""",
         # The queue's path stays in the bot, which makes it from EA_DIR at its
         # start; its section header stays above it.
         spans=[dict(first="SCHED_PROACTIVE_SEEN", last="scheduling_proactive_loop", comments="stay")],
         bind=["CHANNEL_ID", "FRONTEND", "SCHED_CHANNEL_ID", "SCHED_PROACTIVE_QUEUE", "_CARDS",
               "_USER_FIRST_NAME", "_card_value", "_graph_json", "_load_button_payloads",
               "_post_event_confirmation", "_post_staged_action", "_reject_if_stale_confirmation",
               "_replace_buttons_with_status", "_resident_text", "_verify_button_user",
               "handle_message_async"]),

    dict(module="router", title="The resident router and the watchdog",
         doc="""The resident router and the watchdog: the loop that delivers what the
resident staged (its posts and files, the cards it asked for) and runs the
minute sweeps, and the watchdog of a dead connection.""",
         spans=[("WATCHDOG_INTERVAL", "watchdog_loop")],
         bind=["CHANNEL_ID", "EA_DIR", "FRONTEND", "SCHED_CHANNEL_ID", "_SENT_FILES",
               "_attach_reply_files", "_channel_scope", "_expire_close_cards", "_file_digest",
               "_note_promoted_closes", "_note_resident_completion", "_post_close_proposals",
               "_reconcile_vanished_drafts", "_resident_post_run_detection", "_resolve_dm_channel",
               "_smart_chunk", "_sweep_invite_offers", "_sweep_late_resident_drafts",
               "_sweep_offer_holds"]),

    dict(module="doc_review_watch", title="Working documents under review",
         doc="""Working documents under review (docs/ea/doc-review.md): the watcher that
polls the open reviews and hands a submitted one to the EA in the
document's own conversation; a merge gets one line there.""",
         # The review URL's pattern stays in the bot, which makes it from the
         # profile's review repository at its start.
         spans=[("DOC_REVIEW_INTERVAL_S", "_doc_review_cli"), ("_doc_review_event", "doc_review_loop")],
         bind=["CHANNEL_ID", "EA_BOT_HOME", "EA_BOT_SCRIPT_DIR", "EA_DIR", "FRONTEND",
               "_DOC_REVIEW_URL_RE", "_USER_FIRST_NAME", "_channel_scope", "handle_message_async"]),

    # Part 3 (docs/dev/bot-split.md): send execution. The draft-confirmation
    # registry stays where it stood, above the Replies section, so Replies
    # imports what it reads of it, and the registry is bound the two Replies
    # names it reads (a late bind). Each part comes after the parts that take
    # code it is bound, so a rerun one part at a time binds it where a rerun
    # of all of them does.
    dict(module="send_cards", title="The Send and Schedule cards",
         doc="""The Send and Schedule cards: a draft read again while it is not there
yet, the card built and posted where it goes (in its conversation, or the
owner's DM with a pointer) and drawn again in place after a rewrite, an
error said in plain words; what a turn posted, for the check of a reply
that names a button; and the Gmail drafts the journal did not record.""",
         spans=[("_ERROR_URL_RE", "_post_unjournalled_gmail_drafts")],),

    dict(module="event_cards", title="The Create, Reschedule and Delete cards",
         doc="""The Create, Reschedule and Delete cards of a staged calendar event: the
online meeting's link and the recurrence, the button payloads kept
owner-side, the guestless events created with no card, the Google
calendar a staged event names, and what a Create card checks on the
user's calendars and the invitees'.""",
         spans=[("_ONLINE_PLACEHOLDERS", "_refuse_event_card")],),

    dict(module="send", title="Send execution: the Send, Schedule and Create presses",
         doc="""Send execution (docs/security-model.md): a press on Send reads the draft again
and sends only what its card showed (the fingerprint), through the
preflight, a one-time token and the send verb, and a draft that changed
gets a new card instead; a press on Schedule signs its queue entry the same
way; a press on Create runs the create-event pipeline. With them, who may
press a button, the owner's passkey for a send (the Graph gate), the guard
on a stale card, and the Send and Schedule cards' handlers.""",
         spans=[("_CHANGED_DRAFT_NOTE", "handle_retired_bulk_card")],),

    dict(module="close_cards", title="Close proposals, and Home's one list",
         doc="""Close proposals (closure.py): the rows a signal says look done, gathered
on one card in the owner's DM with Close all, and Close or Still open per
row; the notes for the closes a promoted signal made at once, with Reopen;
the presses on both and the quick answer's Not done. With them the one
list of the web chat (_one_list), where Home lists those rows instead of
the cards, and the one notification that opens Home (_home_push).""",
         spans=[("_CLOSE_BATCHES", "_quick_reopened")]),

    dict(module="drafts", title="The draft-confirmation registry and the rows a send settles",
         doc="""The draft-confirmation registry and the ledger rows a send settles: per
draft, whether a Send card with live buttons is up and the fingerprint of
what it shows, claimed by one press; the drafts a run made, revised or
deleted given their send path again; the rows a sent or handled draft
closes or proposes, with the outcome's one line in its conversation; and
the check, after a turn, of the closes it made on the owner's word.""",
         spans=[("_DRAFT_CONFIRMS", "_close_ledger_for_draft")],),

    dict(module="staged_posting", title="Posting what a turn staged",
         doc="""Posting what a turn staged, the end of the claim protocol
(staged_claims.py): the thread a claimed action posts in, and the card or
the step for each kind of action (an event, a deferred send, a plugin's
card, a room, a publish, a browser step, a sign-in).""",
         spans=[dict(first="_staged_route", last="_post_claimed_actions",
                     end_at="# === end staged-action claim protocol")],),

    dict(module="event_presses", title="The Create, Reschedule and Delete presses",
         doc="""The Create, Reschedule and Delete presses (docs/security-model.md): each reads
its payload from the owner-side store, refuses a stale card, checks at
the press that the event still reads as its card showed, mints a one-time
token and runs the calendar verb; Cancel drops the payload.""",
         spans=[("handle_approve_event", "handle_cancel_event_delete")]),

    # The two parts written as new code take their handlers from the bot, the
    # one pattern for a handler: code moved into a part that is there already.
    dict(module="file_drop", into=True, spans=[("on_filedrop_pick", "on_filedrop_wrong")],
         doc_edits=[("""New code, not a move (docs/dev/bot-split.md). The bot calls filedrop_start
from its message handler and the three button handlers from its own
@app.action handlers; it binds what this part reads of its own objects.""",
                     """New code, not a move (docs/dev/bot-split.md), but for the @app.action
handlers of the receipt's three buttons at its end, moved here unchanged
from the bot. The bot calls filedrop_start from its message handler and
binds what this part reads of its own objects.""")],
         bot_edits=[("# handler hands it over (filedrop_start); the receipt's buttons come here.\n",
                     "# handler hands it over (filedrop_start); the part handles the receipt's\n"
                     "# buttons.\n")]),
    dict(module="transcripts", into=True, spans=[("on_transcript_import", "on_transcript_skip")],
         doc_edits=[("from the bot's Import and Skip handlers,\n",
                     "from the Import and Skip handlers below,\n"),
                    ("""New code, not a move (docs/dev/bot-split.md). The bot calls
transcripts_tick from its sweep and transcripts_press from its two
@app.action handlers; it binds what this part reads of its own objects.""",
                     """New code, not a move (docs/dev/bot-split.md), but for the @app.action
handlers of Import and Skip at its end, moved here unchanged from the bot.
The bot calls transcripts_tick from its sweep and binds what this part
reads of its own objects.""")],
         bot_edits=[("# cards; Import and Skip come here, from the owner only, one press per card.\n",
                     "# cards; the part handles Import and Skip, from the owner only, one press\n"
                     "# per card.\n")]),
    # Part 4 (docs/dev/bot-split.md): the rest of the handlers and their
    # pollers.
    dict(module="quick", title="Quick answers and Try again",
         doc="""Quick answers (quick_answers.py): a "done", "cancel", "send it" or "try
again" that is the whole message, in a conversation that gives it one
meaning, answered in code with no model, with the record of each answer
and the note the session reads later; and the Try again button on a
failed turn's line.""",
         spans=[("_quick_failures", "_quick_corrected"), ("_quick_failed", "handle_retry_turn")]),
    dict(module="room_sessions", title="Usage tips, the bot's own commands and a room's session",
         doc="""Usage tips, the bot's own commands and a room's session: the owner's
word in a tip's own thread (more, not now, never), the messages the bot
answers with no model (adopt a session, the conversations, naming one,
opening a room, the version), a room bound to the session it continues,
and a room's session started over when it grows too large, with its
journal line.""",
         spans=[("_handle_usage_tip_reply", "_journal_room_rotation")]),
    dict(module="rooms", title="Project rooms",
         doc="""Project rooms (docs/webchat.md, Rooms): opening a project's or a
session's room, one at a time, with its intro and the pointer back; the
picker when the project is not known and its three buttons; Google
sign-in links; the staged room opens and project renames, and the rooms
for new projects.""",
         spans=[("ROOMS_OFF_TEXT", "_open_rooms_for_new_projects")]),
    dict(module="bot_commands", title="The words of the bot's own commands",
         doc="""The words of the bot's own commands: the patterns that name a command,
the web chat's names for the conversations and the names the owner gave
them, and the colleague commands (adopt a session, list conversations,
name one, open a room).""",
         spans=[("_CONVERSATIONS_RE", "_colleague_command")]),
    dict(module="draft_sweeps", title="The late and vanished draft sweeps",
         doc="""The late and vanished draft sweeps: a draft the resident made after its
turn ended gets its Send card, and a draft that left Drafts outside its
card (sent from Outlook or Gmail, or deleted) settles its card and rows,
with the owner-side reads of drafts and sent mail they use.""",
         spans=[("LATE_DRAFT_WINDOW_S", "_sweep_late_resident_drafts")]),
    dict(module="resident_dispatch", title="The resident's dispatch and the files a reply names",
         doc="""The resident's dispatch (resident_bridge.py): a message run in the
long-lived resident session, with what follows its run (drafts, staged
cards, files); and the files a reply names by full path, attached once
to its thread.""",
         spans=[("_SENT_FILES", "_try_resident_dispatch")]),
    dict(module="context_export", title="Context exports",
         doc="""Context exports: a thread's context as a file, in three phases. The
owner's side gathers the mail and files into a private workspace; the
remote model, or Claude from a copy of the manifest, writes the briefing;
the bundle is uploaded. A basic briefing stands in when none is
written.""",
         spans=[("CONTEXT_EXPORT_MANIFEST_CHARS", "_write_fallback_briefing")]),
    dict(module="plugin_cards", title="Plugin, publish and browser cards, and the pending-events poller",
         doc="""Plugin, publish and browser cards (docs/plugins.md, publish_gate.py):
each card from its staged file, its approve and cancel handlers, one
press per card, and the run the press starts; and the pending-events
poller, the sweeper that claims staged files a turn left and posts
their cards.""",
         spans=[("_plugin_card_entry", "_pending_events_poller")]),
    dict(module="sched_preflight", title="The scheduling check on a draft",
         doc="""The scheduling check on a draft (offer_check.py): the times a draft
proposes, read against the live calendar before its Send card goes up,
and the invitees who are not free then.""",
         spans=[("_extract_proposed_times", "_attendee_check_lines")]),
    dict(module="draft_reads", title="The owner-side read of a draft",
         doc="""The owner-side read of a draft: its recipients, subject, body (the new
text above the quoted thread), files and content fingerprint, as the
bot reads it for a card and a send, and whether a draft is still
unsent.""",
         spans=[("_fetch_draft_body", "_draft_still_unsent")]),
    dict(module="home_desk", title="App Home and the room hygiene loop",
         doc="""App Home, the phone-native desk: its publisher and loop, the asks and
files sent from it, its card menu and journal, an item done there; and
the hygiene loop that keeps the project rooms registered and journals
what it changed.""",
         spans=[("_publish_home", "_home_publisher_loop")]),
    dict(module="draft_edit", title="The draft edit and quoted-thread handlers",
         doc="""The draft edit and quoted-thread handlers: the quoted thread shown and
hidden on a Send card, the owner's edit of a draft in the card and its
modal, and Handled, which deletes the draft and settles its rows.""",
         spans=[("_toggle_quoted", "handle_draft_handled")]),
    dict(module="catchup", title="The catch-up and the channel privacy check",
         doc="""The catch-up: messages that arrived while no listener was running are
walked, and only the owner's are dispatched; and the check that refuses to
start in a public channel.""",
         spans=[("_catchup_spawn", "_validate_channel_privacy")]),
    dict(module="room_scope", title="The room scope and the owner-only rule for rooms",
         doc="""The room scope: which channel a message came from belongs to the
owner's rooms, the membership check that lets the bot post and take
instructions in a room only when the owner and the bot are in it, and the
registered rooms the bot adopts.""",
         spans=[("_CHANNEL_SCOPE_CACHE", "_record_owner_room")]),
    dict(module="dash_rewrite", title="The post-draft hook and the dash rewrite",
         doc="""The post-draft hook and the dash rewrite: the check a draft gets after
it is made, and the rewrite that takes an em-dash or en-dash out of a
body the owner did not write that way, with the rules that mask what
must keep its dash.""",
         spans=[("_EMDASH_ERROR_FRAGMENT", "_run_post_draft_hook")]),
    # Part 5 (docs/dev/bot-split.md, #721): handle_message_async was cut into
    # its five phases and the state they share, as edits proven by the turn's
    # recordings (tests/turn_harness.py); each moves here unchanged.
    dict(module="turn_state", title="The turn's state",
         doc="""The turn's state (TurnState): what a message turn's phases share with
its exception handlers and its `finally` in handle_message_async, which
stays in the bot, and the web chat's stop button for the turn.""",
         spans=[("TurnState", "TurnState")]),
    dict(module="turn_gate", title="The turn's gate",
         doc="""The turn's gate, its first phase: the hand-off's side session, the
message parked while the bot drains for a restart, the ack reaction,
`stop`, `usage`, the bot's own commands, the tier tag, the EA switch and
the quick answers, before any model turn.""",
         spans=[("_turn_gate", "_turn_gate")]),
    dict(module="turn_session", title="The turn's session and lane",
         doc="""The turn's session and lane, its second phase: the correction record,
the thread's context, the skills, the context export, the resident pane,
the session lookup under the room's rotation lock and the session lock,
the stopped and quick notes, the staging token, the model and the effort.""",
         spans=[("_turn_session", "_turn_session")]),
    dict(module="turn_compose", title="The turn's prompt",
         doc="""The turn's prompt, its third phase: the modules a message needs, the
scheduling and slim reply lanes, the inbox scan, the model A/B draw and
the tier, the scheduling, slim reply and main templates, the indexes,
the continuation of a resumed session and the prompt's size record. What
a prompt is made of is in turn_prompt.py.""",
         spans=[("_turn_prompt", "_turn_prompt")]),
    dict(module="turn_run", title="The turn's run",
         doc="""The turn's run, its fourth phase: the run id and its dispatch, the live
scheduling agent, the pipeline and hosted arms, the heartbeat, the
Claude run with the remote arm's backstop and its redo on Claude, and
the session's bookkeeping, to the reply.""",
         spans=[("_turn_run", "_turn_run")]),
    dict(module="turn_after", title="After the turn's run",
         doc="""After the turn's run, its last phase: the reply check, the scan footer,
the owner's staged changes, the style guard, the footer and the records,
the post, the drafts and the staged cards, rooms, files, the button
promise and the shadow runs.""",
         spans=[("_turn_after", "_turn_after")]),
]

BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__conditional_annotations__"}


# ── reading a module ──────────────────────────────────────────────────

def top_statements(tree):
    """(first line, last line, node) of each top-level statement, its
    decorators included."""
    out = []
    for n in tree.body:
        s = n.lineno
        if getattr(n, "decorator_list", None):
            s = min(d.lineno for d in n.decorator_list)
        out.append((s, n.end_lineno, n))
    return out


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
           ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def module_stores(n) -> list[str]:
    """The names a statement stores in the module's own scope: not the
    variables of a comprehension, a lambda or a nested def."""
    out = []

    def visit(x):
        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
            out.append(x.id)
        for child in ast.iter_child_nodes(x):
            if isinstance(child, _SCOPES):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    out.append(child.name)
                continue
            visit(child)
    visit(n)
    return out


def bound_names(n) -> list[str]:
    """The names a top-level statement binds, in order."""
    out = []
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.append(n.name)
    elif isinstance(n, (ast.Import, ast.ImportFrom)):
        out += [(a.asname or a.name).split(".")[0] for a in n.names]
    else:
        out += module_stores(n)
    return list(dict.fromkeys(out))


def free_names(text: str) -> list[str]:
    """The global names code reads that it does not bind itself."""
    st = symtable.symtable(text, "<part>", "exec")
    defined, used = set(), set()
    for sym in st.get_symbols():
        if sym.is_assigned() or sym.is_imported():
            defined.add(sym.get_name())
        if sym.is_referenced():
            used.add(sym.get_name())

    def walk(t):
        for sym in t.get_symbols():
            if sym.is_global():
                used.add(sym.get_name())
        for ch in t.get_children():
            walk(ch)
    for ch in st.get_children():
        walk(ch)
    return sorted(used - defined - BUILTINS)


def import_reads(n):
    """(name, kept) for each name a top-level statement reads while the
    module is imported: not inside a function or lambda body, but a
    function's decorators and defaults and a class's body included.
    `kept` is True when the read runs nothing: the name is the whole value
    an assignment stores, or a call to one of INERT, or a name given to one."""
    out = []

    def visit(x, parent):
        if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Load):
            out.append((x.id, (isinstance(parent, (ast.Assign, ast.AnnAssign)) and parent.value is x)
                        or (isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and x in parent.decorator_list and x.id in INERT)))
        if isinstance(x, ast.Call) and ast.unparse(x.func) in INERT:
            for a in x.args + [k.value for k in x.keywords]:
                if isinstance(a, ast.Name):
                    out.append((a.id, True))
                else:
                    visit(a, x)
            return
        if isinstance(x, ast.Lambda):
            for d in x.args.defaults + [d for d in x.args.kw_defaults if d is not None]:
                visit(d, x)
            return
        if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in x.decorator_list + x.args.defaults + [d for d in x.args.kw_defaults if d is not None]:
                visit(d, x)
            return
        for child in ast.iter_child_nodes(x):
            visit(child, x)
    visit(n, None)
    return out


def reads_graph(trees) -> dict:
    """name -> the names read by the top-level statements that set it, in
    every module given: what calling a function, or using a value, can
    reach."""
    g = collections.defaultdict(set)
    for tree in trees:
        for s, e, n in top_statements(tree):
            reads = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}
            for nm in bound_names(n):
                g[nm] |= reads
    return g


def reaches(graph: dict, targets: set) -> set:
    """The names whose code can reach one of `targets`, the targets included."""
    found, grew = set(targets), True
    while grew:
        grew = False
        for nm, reads in graph.items():
            if nm not in found and reads & found:
                found.add(nm)
                grew = True
    return found


def wrap_items(prefix: str, items, suffix: str, indent: str = "    ", width: int = 99) -> str:
    """`prefix`, the items packed into lines of at most `width`, `suffix`."""
    out, cur = [prefix], indent
    for x in items:
        piece = x + ","
        if len(cur) + len(piece) + 1 > width and cur.strip():
            out.append(cur.rstrip())
            cur = indent
        cur += piece + " "
    if cur.strip():
        out.append(cur.rstrip())
    out.append(suffix)
    return "\n".join(out) + "\n"


# ── apply ─────────────────────────────────────────────────────────────

class Bot:
    """ea-chat-bot.py as text and statements."""

    def __init__(self, text: str):
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.tree = ast.parse(text)
        self.stmts = top_statements(self.tree)
        # The statement that first binds each name; the bot's imports of a
        # part's names do not count, so a moved name is not found here.
        self.first_def = {}
        for i, (s, e, n) in enumerate(self.stmts):
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot"):
                continue
            for name in bound_names(n):
                self.first_def.setdefault(name, i)
        self.imports = {}     # name -> the import that binds it, as the bot wrote it
        for s, e, n in self.stmts:
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot"):
                continue
            for a in getattr(n, "names", []) if isinstance(n, (ast.Import, ast.ImportFrom)) else []:
                if isinstance(n, ast.Import):
                    self.imports.setdefault((a.asname or a.name).split(".")[0], ("import", a.name, a.asname))
                else:
                    self.imports.setdefault(a.asname or a.name,
                                            ("from", "." * n.level + (n.module or ""), a.name, a.asname))
        self.stores = collections.defaultdict(list)   # name -> lines of the statements that set it
        for s, e, n in self.stmts:
            for name in bound_names(n):
                self.stores[name].append(s)
        self.globals_rebound = {x for sub in ast.walk(self.tree) if isinstance(sub, ast.Global)
                                for x in sub.names}

    def stmt_index(self, name: str) -> int:
        if name not in self.first_def:
            raise SystemExit(f"bot_split: ea-chat-bot.py defines no top-level {name!r}")
        return self.first_def[name]

    def span_lines(self, span) -> tuple[int, int]:
        """The first and last line (1-based) of a span."""
        if isinstance(span, tuple):
            span = dict(first=span[0], last=span[1])
        i, j = self.stmt_index(span["first"]), self.stmt_index(span["last"])
        start = self.stmts[i - 1][1] + 1 if i else 1
        while start < self.stmts[i][0] and not self.lines[start - 1].strip():
            start += 1
        end = self.stmts[j][1]
        if span.get("comments") == "stay":
            start = self.stmts[i][0]
        if span.get("start_at"):
            start = self._comment_line(span["start_at"], 1, self.stmts[i][0], last=True)
        if span.get("end_at"):
            nxt = self.stmts[j + 1][0] if j + 1 < len(self.stmts) else len(self.lines) + 1
            end = self._comment_line(span["end_at"], end + 1, nxt)
        return start, end

    def _comment_line(self, prefix: str, lo: int, hi: int, last: bool = False) -> int:
        hits = [ln for ln in range(lo, hi) if self.lines[ln - 1].startswith(prefix)]
        if not hits:
            raise SystemExit(f"bot_split: no line starts with {prefix!r} where the span needs it")
        return hits[-1] if last else hits[0]


def is_done(bot: Bot, part) -> bool:
    span = part["spans"][0]
    first = span[0] if isinstance(span, tuple) else span["first"]
    return first not in bot.first_def


def part_names(path: Path) -> set[str]:
    """The names a part's moved code defines: not its docstring, header
    imports, logger, BOUND or the placeholders of its bound names."""
    return set(part_names_of(path.read_text(encoding="utf-8")))


def part_names_of(text: str) -> list[str]:
    """part_names of a part's text, in the order the part defines them."""
    first, bound = first_moved_line(text), part_bound_of(text)
    return list(dict.fromkeys(
        nm for s, e, n in top_statements(ast.parse(text)) if s >= first
        and added_kind(f"{PKG}/x.py", n, {f"{PKG}/x.py": bound}) not in (
            "docstring", "logger", "BOUND", "placeholder") for nm in bound_names(n)))


def import_text(imports) -> list[str]:
    """Import lines: the standard library first, then the project's, each
    in the form the bot wrote it."""
    def top(i):
        return i[1].lstrip(".").split(".")[0]

    uniq = sorted(set(imports), key=lambda i: (top(i) not in sys.stdlib_module_names,
                                               i[0] != "import", top(i), i[1], str(i[2:])))
    head, done = [], set()
    for i in uniq:
        if i[0] == "import":
            head.append(f"import {i[1]}" + (f" as {i[2]}" if i[2] else ""))
        elif i[1] not in done:
            done.add(i[1])
            names = sorted({j for j in uniq if j[0] == "from" and j[1] == i[1]},
                           key=lambda j: (j[2].lower(), j[3] or ""))
            items = [j[2] + (f" as {j[3]}" if j[3] else "") for j in names]
            line = f"from {i[1]} import " + ", ".join(items)
            if len(line) > 99:
                line = wrap_items(f"from {i[1]} import (", items, ")").rstrip("\n")
            head.append(line)
    return head


def module_key(m: str):
    """The order a part's imports of other parts are written in: the order
    of PARTS, then the parts written by hand, by name."""
    mods = [q["module"] for q in PARTS]
    return (mods.index(m) if m in mods else len(mods), m)


def part_import_line(mod: str, names) -> str:
    """A part's import of names from another part."""
    items = sorted(names)
    line = f"from {PKG.replace('/', '.')}.{mod} import " + ", ".join(items)
    if len(line) > 99:
        line = wrap_items(f"from {PKG.replace('/', '.')}.{mod} import (", items, ")").rstrip("\n")
    return line


def bound_text(binds) -> str:
    """A part's BOUND and the placeholder of each name in it."""
    one = "BOUND = (" + ", ".join(f'"{b}"' for b in binds) + ("," if len(binds) == 1 else "") + ")"
    head = one if len(one) <= 99 else wrap_items("BOUND = (", [f'"{b}"' for b in binds], ")").rstrip("\n")
    return "\n".join([head] + [f"{b} = None" for b in binds]) + "\n"


def bind_text(m: str, binds) -> str:
    """The bot's bind call of a part."""
    return wrap_items(f"_chatbot.bind(\n    _{m}_part,", [f"{b}={b}" for b in binds], ")")


def names_import_text(m: str, names) -> str:
    """The bot's import of every name a part defines."""
    return wrap_items(f"from preprocessor.chatbot.{m} import (  # noqa: E402,F401", names, ")")


def edit_part(text: str, *, bound=None, from_parts=None, add_app: bool = False,
              doc_edits=(), tail: str = "") -> str:
    """An existing part with its header changed and moved code added: the
    names of `from_parts` ({part: names}) imported from those parts, into
    the import of that part it has, else on a line after its last import
    of a part; `app` imported from the package when `add_app`; BOUND and
    its placeholders made `bound` (None leaves them); each (old, new) of
    `doc_edits` made in its docstring, where `old` occurs once; `tail`
    after its own code."""
    tree = ast.parse(text)
    lines = text.splitlines(keepends=True)
    first = first_moved_line(text)
    head = [(s, e, n) for s, e, n in top_statements(tree) if s < first]
    pkg_mod = PKG.replace("/", ".")
    inserts = collections.defaultdict(list)    # line -> text put before it
    replace = {}                                # first line -> (last line, text)
    if doc_edits:
        s, e, n = head[0]
        if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)):
            raise SystemExit("bot_split: a part to edit has no docstring")
        doc = "".join(lines[s - 1:e])
        for old, new in doc_edits:
            if doc.count(old) != 1:
                raise SystemExit(f"bot_split: the docstring holds {old[:60]!r} {doc.count(old)} times")
            doc = doc.replace(old, new)
        replace[s] = (e, doc)
    imports = [(s, e, n) for s, e, n in head if isinstance(n, (ast.Import, ast.ImportFrom))]
    of_parts = {n.module.rsplit(".", 1)[1]: (s, e, n) for s, e, n in imports
                if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(pkg_mod + ".")}
    after = max([e for s, e, n in of_parts.values()] or [e for s, e, n in imports] or [0]) + 1
    has_app = any(isinstance(n, ast.ImportFrom) and n.module == pkg_mod and [a.name for a in n.names] == ["app"]
                  for s, e, n in imports)
    if add_app and not has_app:
        inserts[min([s for s, e, n in of_parts.values()] or [after])].append(f"from {pkg_mod} import app\n")
    for mod in sorted(from_parts or {}, key=module_key):
        if mod in of_parts:
            s, e, n = of_parts[mod]
            replace[s] = (e, part_import_line(mod, set(from_parts[mod]) | {a.name for a in n.names}) + "\n")
        else:
            # After the last import of a part made before it, so the lines
            # stand in one order however many reruns added them.
            lower = [e for m_, (s, e, n) in of_parts.items() if module_key(m_) < module_key(mod)]
            at = (max(lower) + 1) if lower else min([s for s, e, n in of_parts.values()] or [after])
            inserts[at].append(part_import_line(mod, from_parts[mod]) + "\n")
    if bound is not None:
        old = part_bound_of(text)
        stmt = [(s, e) for s, e, n in head if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "BOUND" for t in n.targets)]
        if len(stmt) != 1 or not bound:
            raise SystemExit("bot_split: a part to edit has no BOUND, or would be left with none")
        holders = [e for s, e, n in head
                   if added_kind(f"{PKG}/x.py", n, {f"{PKG}/x.py": old}) == "placeholder"]
        replace[stmt[0][0]] = (max([stmt[0][1]] + holders), bound_text(sorted(bound)))
    out, ln = [], 1
    while ln <= len(lines):
        out += inserts.get(ln, [])
        if ln in replace:
            end, new = replace[ln]
            out.append(new)
            ln = end + 1
            continue
        out.append(lines[ln - 1])
        ln += 1
    out += inserts.get(len(lines) + 1, [])
    return "".join(out) + ("\n\n" + tail if tail else "")


def apply(tree_root: Path, upto: int | None) -> dict:
    bot_path = tree_root / BOT
    bot = Bot(bot_path.read_text(encoding="utf-8"))
    parts = PARTS[:upto] if upto else PARTS
    todo = [p for p in parts if not is_done(bot, p)]
    pkg = tree_root / PKG
    made_now = {p["module"] for p in todo if not p.get("into")}
    # Every part there is but the ones made now: its text, and the names it
    # defines (a part made before, or one written by hand).
    existing = {path.stem: path.read_text(encoding="utf-8") for path in sorted(pkg.glob("*.py"))
                if path.name != "__init__.py" and path.stem not in made_now} if pkg.is_dir() else {}
    done_names = {}       # name -> the part already there that defines it
    for m, t in existing.items():
        for nm in part_names_of(t):
            done_names.setdefault(nm, m)

    owner = {}            # bot line -> index in todo
    for k, p in enumerate(todo):
        for span in p["spans"]:
            a, b = bot.span_lines(span)
            for ln in range(a, b + 1):
                if ln in owner:
                    raise SystemExit(f"bot_split: line {ln} is in two spans")
                owner[ln] = k
    for s, e, n in bot.stmts:
        if len({owner.get(ln) for ln in range(s, e + 1)}) > 1:
            raise SystemExit(f"bot_split: a span cuts the statement at line {s} ({bound_names(n)})")

    moved = {k: [] for k in range(len(todo))}
    defined_by = {}
    for s, e, n in bot.stmts:
        k = owner.get(s)
        if k is not None:
            moved[k].append((s, e, n))
            for nm in bound_names(n):
                defined_by.setdefault(nm, k)
    staying = {}
    for s, e, n in bot.stmts:
        if owner.get(s) is None:
            for nm in bound_names(n):
                staying.setdefault(nm, s)

    made_end = {}         # name -> the last line of the last statement the bot keeps that sets it
    for s, e, n in bot.stmts:
        if owner.get(s) is None:
            for nm in bound_names(n):
                made_end[nm] = e
    graph = reads_graph([bot.tree] + [ast.parse(t) for t in existing.values()])
    # Where the bot imports each part: a part there already at its import of
    # the part's names, a part made now where its first span is (or its
    # anchor). A part's code moved into an existing part loads with it.
    import_at = {(n.module or "").rsplit(".", 1)[1]: e for s, e, n in bot.stmts if isinstance(n, ast.ImportFrom)
                 and (n.module or "").startswith("preprocessor.chatbot.")}
    for q in todo:
        if q.get("into"):
            if q["module"] not in import_at or q["module"] not in existing:
                raise SystemExit(f"bot_split: {q['module']}, which a part moves code into, is not a part "
                                 f"the bot imports")
            if set(part_names_of(existing[q["module"]])) & {nm for k, p in enumerate(todo) if p is q
                                                           for s, e, n in moved[k] for nm in bound_names(n)}:
                raise SystemExit(f"bot_split: {q['module']}.py defines code the bot still has; take it "
                                 f"from the bot's revision")
        else:
            import_at[q["module"]] = ((bot.stmts[bot.stmt_index(q["anchor"])][1] + 1) if q.get("anchor")
                                      else min(bot.span_lines(sp)[0] for sp in q["spans"]))
    # A bound name the bot imports from a part is made where that import is.
    for nm, k in defined_by.items():
        made_end.setdefault(nm, import_at[todo[k]["module"]])
    for nm, m in done_names.items():
        made_end.setdefault(nm, import_at.get(m, 0))
    # The bot's bind call and its import of the names of each part there.
    bind_stmt, names_stmt = {}, {}
    for s, e, n in bot.stmts:
        if (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                and ast.unparse(n.value.func) == "_chatbot.bind"):
            bind_stmt[ast.unparse(n.value.args[0])[1:-len("_part")]] = (s, e)
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot."):
            names_stmt[n.module.rsplit(".", 1)[1]] = (s, e)

    def defining(nm):
        """The part that defines a name once the move is made, or None."""
        return todo[defined_by[nm]]["module"] if nm in defined_by else done_names.get(nm)

    def importable(nm, at, me):
        """The part a name comes from when the bot imports it before line
        `at`: a part reads it from there, not from a bind."""
        m = defining(nm)
        return m if m and m != me and import_at.get(m, 10 ** 9) < at else None

    # The first statement at or after the place where each part made now
    # puts its import block.
    todo_anchor = set()
    for q in todo:
        if not q.get("into"):
            at = ((bot.stmts[bot.stmt_index(q["anchor"])][1] + 1) if q.get("anchor")
                  else min(bot.span_lines(sp)[0] for sp in q["spans"]))
            todo_anchor.add(min([s for s, e, n in bot.stmts if s >= at] or [10 ** 9]))
    modules, blocks, late_binds, problems = {}, {}, {}, []
    replace_at = {}       # bot line -> (last line, text): a bind or an import of a part there, rewritten
    registry = []         # the import lines of parts with handlers: the bot puts its registry on the package
    for k, p in enumerate(todo):
        m, into = p["module"], p.get("into", False)
        listed = [bot.span_lines(sp) for sp in p["spans"]]
        spans = sorted(listed)
        text = "\n\n\n".join("".join(bot.lines[a - 1:b]).strip("\n")
                              for a, b in (spans if p.get("in_order", True) else listed)) + "\n"
        own = {nm for s, e, n in moved[k] for nm in bound_names(n)}
        if into:
            own |= set(part_names_of(existing[m]))
            anchor = import_at[m]
        else:
            anchor = (bot.stmts[bot.stmt_index(p["anchor"])][1] + 1) if p.get("anchor") else spans[0][0]
        imports, from_parts, binds, logger, uses_app = [], {}, [], False, False
        # A part that lists no `bind` is bound every name it reads that the bot
        # keeps, or that a part the bot imports after it defines; it imports
        # a name a part the bot imports before it defines.
        auto = "bind" not in p
        for nm in free_names(text):
            if nm in own:
                continue
            src = importable(nm, anchor, m)
            if not auto and nm in p["bind"]:
                if src:
                    problems.append(f"{m}: bind names {nm}, which {src} defines and the bot imports "
                                    f"first; import it from there")
                binds.append(nm)
            elif nm == "log":
                logger = True
            elif nm == "app":
                # The handler registry: the part's decorators register on it
                # as the part is imported (chatbot.app, set by the bot).
                imports.append(("from", "preprocessor.chatbot", "app", None))
                registry.append(anchor)
                uses_app = True
            elif nm in bot.imports:
                imports.append(bot.imports[nm])
            elif auto and src:
                from_parts.setdefault(src, set()).add(nm)
            elif auto and (nm in staying or nm in defined_by or nm in done_names):
                binds.append(nm)
            elif nm in defined_by:
                from_parts.setdefault(todo[defined_by[nm]]["module"], set()).add(nm)
            elif nm in done_names:
                from_parts.setdefault(done_names[nm], set()).add(nm)
            elif nm in staying:
                problems.append(f"{m}: {nm} (bot line {staying[nm]}) is read but not bound")
            else:
                problems.append(f"{m}: {nm} is not defined anywhere")
        for nm in sorted(set(p.get("bind", ())) - set(binds)):
            problems.append(f"{m}: bind names {nm}, which the part does not read")
        # A part the bot imports further down would be imported, and its
        # handlers registered, at this part's import: a part imports only
        # from parts the bot imports before it.
        for mod in sorted(from_parts):
            if import_at.get(mod, 0) >= anchor:
                problems.append(f"{m}: imports from {mod}, which the bot imports later "
                                f"(line {import_at.get(mod)}); bind its names instead")
        if into:
            # Code moved into a part there already: the part keeps its
            # header, with the imports and the bound names the code adds,
            # and the bot's bind and import of it say so.
            have = existing[m]
            had = {nm for s, e, n in top_statements(ast.parse(have))
                   if isinstance(n, (ast.Import, ast.ImportFrom)) for nm in bound_names(n)}
            for i in imports:
                name = (i[3] or i[2]) if i[0] == "from" else (i[2] or i[1]).split(".")[0]
                if name not in had and name != "app":
                    problems.append(f"{m}: the moved code reads {name}, which {m}.py does not import")
            if logger and "log" not in set(part_names_of(have)) | {nm for s, e, n in top_statements(
                    ast.parse(have)) for nm in bound_names(n)}:
                problems.append(f"{m}: the moved code logs, and {m}.py has no logger")
            want = set(part_bound_of(have)) | set(binds)
            for nm in sorted(want):
                src = importable(nm, anchor, m)
                if src:
                    from_parts.setdefault(src, set()).add(nm)
            final = sorted(nm for nm in want if not importable(nm, anchor, m))
            if m not in bind_stmt:
                problems.append(f"{m}: the bot does not bind it")
                continue
            for nm in final:
                if made_end.get(nm, 0) >= bind_stmt[m][0]:
                    problems.append(f"{m}: bound {nm} is made after the bind (line {bind_stmt[m][0]})")
            modules[m] = edit_part(have, bound=final, from_parts=from_parts, add_app=uses_app,
                                   doc_edits=p.get("doc_edits", ()), tail=text)
            s, e = bind_stmt[m]
            replace_at[s] = (e, bind_text(m, final))
            s, e = names_stmt[m]
            names = part_names_of(have) + [nm for nm in dict.fromkeys(
                nm for s_, e_, n in moved[k] for nm in bound_names(n))]
            replace_at[s] = (e, names_import_text(m, names))
            continue
        # The bind goes in the import block, or, when the bot makes a bound
        # name after the import, right after the statement that makes the
        # last of them.
        bind_at = max([anchor] + [made_end[nm] + 1 for nm in binds if nm in made_end])
        if bind_at > anchor:
            # After the binds of parts made before that stand there already,
            # so a rerun puts them in the order of PARTS; code moving now is
            # passed over, but where a part made now puts its import block
            # the binds stop, as they stop at that block in a rerun one part
            # at a time.
            for s, e, n in bot.stmts:
                if s < bind_at:
                    continue
                if s in todo_anchor:
                    break
                if owner.get(s) is not None:
                    continue
                if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                        and ast.unparse(n.value.func) == "_chatbot.bind"):
                    break
                bind_at = e + 1
        for nm in binds:
            if nm not in staying and defined_by.get(nm, k) == k and nm not in done_names:
                problems.append(f"{m}: bound {nm} is not a name the bot keeps or imports "
                                f"from another part")
            late = [ln for ln in bot.stores[nm] if ln >= bind_at and owner.get(ln) is None]
            if late or nm in bot.globals_rebound:
                problems.append(f"{m}: bound {nm} is set again after the part's bind "
                                f"(line {late[0] if late else 'a global statement'})")
        # Between the import and a later bind no code of the part may run:
        # what the bot runs there while it is imported never calls a function
        # of the part, nor one of the bot's or a part's that reaches one. It
        # may store a reference to one (a hook the front end calls once it
        # runs, from main).
        if bind_at > anchor:
            reaching = reaches(graph, {n.name for s, e, n in moved[k] if isinstance(
                n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))})
            for s, e, n in bot.stmts:
                if anchor <= s < bind_at and owner.get(s) != k:
                    # A name the statement sets itself is judged by what the
                    # statement reads (a loop's variable, a try's import).
                    mine = set(bound_names(n))
                    for nm in sorted({nm for nm, kept in import_reads(n)
                                      if nm in reaching and not kept and nm not in mine}):
                        problems.append(f"{m}: bot line {s} can run the part's code ({nm}) "
                                        f"before its bind at line {bind_at}")
        # The module's own names differ in a part.
        for s, e, n in moved[k]:
            dunder = {x.id for x in ast.walk(n) if isinstance(x, ast.Name) and x.id in ("__file__", "__name__")}
            if dunder:
                problems.append(f"{m}: line {s} reads {sorted(dunder)}, which is the part's own")
        # A name the part defines that a `global` statement sets again must
        # be set and read only in the part: the bot's imported copy would
        # keep the old object.
        for nm in sorted(own & bot.globals_rebound):
            sites = [s for s, e, n in bot.stmts if any(isinstance(x, ast.Global) and nm in x.names
                                                       for x in ast.walk(n))]
            readers = [s for s, e, n in bot.stmts if owner.get(s) != k
                       and any(isinstance(x, ast.Name) and x.id == nm for x in ast.walk(n))]
            if any(owner.get(s) != k for s in sites) or readers:
                problems.append(f"{m}: {nm} is set again by a global statement (line "
                                f"{sites[0]}) and read outside the part (line "
                                f"{(readers or [s for s in sites if owner.get(s) != k])[0]})")
        # Code that runs when the part is imported must not read a bound
        # name: it is None until the bot binds it.
        for s, e, n in moved[k]:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                at_import = list(getattr(n, "decorator_list", []))
                if hasattr(n, "args"):
                    at_import += n.args.defaults + [d for d in n.args.kw_defaults if d is not None]
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                at_import = []
            else:
                at_import = [n]
            for x in at_import:
                read = {sub.id for sub in ast.walk(x) if isinstance(sub, ast.Name)} & set(binds)
                if read:
                    problems.append(f"{m}: line {s} reads {sorted(read)} at import")
        # Bot code between the part's first span and its import must not
        # read the part's names when the bot is imported.
        for s, e, n in bot.stmts:
            if owner.get(s) is None and spans[0][0] <= s < anchor and not isinstance(
                    n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                read = {sub.id for sub in ast.walk(n) if isinstance(sub, ast.Name)} & own
                if read:
                    problems.append(f"{m}: bot line {s} reads {sorted(read)} before the import")

        head = import_text(imports + ([("import", "logging", None)] if logger else []))
        for mod in sorted(from_parts, key=module_key):
            head.append(part_import_line(mod, from_parts[mod]))
        out = ['"""' + p["doc"].strip("\n") + "\n\n" + MOVED + '\n"""\n', "\n".join(head) + "\n"]
        if logger:
            out.append("\n" + LOGGER + "\n")
        if binds:
            binds.sort()
            bl = ["", "# Bound by ea-chat-bot.py when it imports this module (chatbot.bind):",
                  "# the bot's own objects, made once at its start and never replaced."]
            if bind_at > anchor:
                bl[1:] = ["# Bound by ea-chat-bot.py once it has made the last of them, before any",
                          "# code of this module runs (chatbot.bind): the bot's own objects, never",
                          "# replaced after that."]
            out.append("\n".join(bl) + "\n" + bound_text(binds))
        out.append("\n\n" + text)
        modules[m] = "".join(out)
        names = list(dict.fromkeys(nm for s, e, n in moved[k] for nm in bound_names(n)))
        blocks[anchor] = (p, names, binds, bind_at == anchor)
        if binds and bind_at > anchor:
            late_binds.setdefault(bind_at, []).append((p, binds))

    # A part there already whose bound name a part the bot imports before it
    # now defines reads that name from there: its BOUND, its imports and the
    # bot's bind of it change, and nothing else. Every name it is still bound
    # is made before the bind.
    into_mods = {p["module"] for p in todo if p.get("into")}
    for m, t in existing.items():
        if m in into_mods or not part_bound_of(t):
            continue
        if m not in bind_stmt:
            problems.append(f"{m}: it lists BOUND names and the bot does not bind it")
            continue
        old = part_bound_of(t)
        from_parts = {}
        for nm in sorted(old):
            src = importable(nm, import_at.get(m, 0), m)
            if src:
                from_parts.setdefault(src, set()).add(nm)
        final = sorted(nm for nm in old if not importable(nm, import_at.get(m, 0), m))
        for nm in final:
            if made_end.get(nm, 0) >= bind_stmt[m][0]:
                problems.append(f"{m}: bound {nm} is made after the bind (line {bind_stmt[m][0]})")
        if from_parts:
            modules[m] = edit_part(t, bound=final, from_parts=from_parts)
            s, e = bind_stmt[m]
            replace_at[s] = (e, bind_text(m, final))

    bind_helper = "from preprocessor import chatbot as _chatbot"
    app_end = made_end.get("app")
    shared = [s for s, e, n in bot.stmts if dump(n) == dump(ast.parse(REGISTRY).body[0])]
    if registry:
        if app_end is None:
            problems.append("a part registers handlers and the bot makes no `app`")
        elif min(registry) <= (shared[0] if shared else app_end):
            problems.append("a part with handlers is imported before the bot puts `app` on the package "
                            f"(line {shared[0] if shared else app_end})")
    if problems:
        raise SystemExit("bot_split: the parts cannot be made:\n  " + "\n  ".join(problems))

    # The bot: each part's import where its first span was, its bind there
    # or after the last name it is bound to, the spans cut, the binds and
    # imports of parts there already rewritten where they stand, at most two
    # blank lines where code left.
    # The bind helper's import goes before the first bind; an older one
    # further down is then left out.
    have_helper = False
    items = []
    ln = 1
    while ln <= len(bot.lines):
        if ln in late_binds:
            for p, binds in late_binds[ln]:
                m = p["module"]
                blk = [f"# ── Bound: {PKG}/{m}.py ".ljust(76, "─") + "\n",
                       f"# {p['title']}: bound here, once the bot has made each name it reads.\n",
                       bind_text(m, binds)]
                items += [("gap",), ("late", "".join(blk)), ("gap",)]
        if ln in blocks:
            p, names, binds, bind_here = blocks[ln]
            m = p["module"]
            head = f"# ── Moved to {PKG}/{m}.py ".ljust(76, "─") + "\n"
            blk = [head, f"# {p['title']}.\n",
                   "# Moved unchanged (docs/dev/bot-split.md); every name it defines stays importable here.\n"]
            if binds:
                if not have_helper:
                    blk.append(bind_helper + "  # noqa: E402\n")
                    have_helper = True
                blk.append(f"from preprocessor.chatbot import {m} as _{m}_part  # noqa: E402\n")
                if bind_here:
                    blk.append(bind_text(m, binds))
            blk.append(names_import_text(m, names))
            items += [("block", "".join(blk)), ("gap",)]
        if ln in owner:
            if not items or items[-1] != ("gap",):
                items.append(("gap",))
            ln += 1
            continue
        if ln in replace_at:
            end, new = replace_at[ln]
            items.append(("line", new))
            ln = end + 1
            continue
        if bot.lines[ln - 1].startswith(bind_helper):
            if have_helper:
                ln += 1
                continue
            have_helper = True
        items.append(("line", bot.lines[ln - 1]))
        if registry and ln == app_end and REGISTRY not in bot.text:
            if not have_helper:
                items.append(("line", bind_helper + "  # noqa: E402\n"))
                have_helper = True
            items += [("line", line + "\n") for line in REGISTRY_LINES]
        ln += 1
    out, i, last = [], 0, None
    while i < len(items):
        it = items[i]
        if it[0] == "gap":
            before = 0
            while out and out[-1] == "\n":
                out.pop()
                before += 1
            j = i + 1
            while j < len(items) and items[j] == ("gap",):
                j += 1
            after = 0
            while j < len(items) and items[j] == ("line", "\n"):
                after += 1
                j += 1
            keep = min(max(before, after), 2)
            if (j < len(items) and items[j][0] == "block") or last == "block":
                keep = max(keep, 1)
            if (j < len(items) and items[j][0] == "late") or last == "late":
                keep = 2
            out += ["\n"] * keep
            i = j
            continue
        if it[0] == "block" and out and out[-1] != "\n":
            out.append("\n")
        out.append(it[1])
        last = it[0]
        i += 1
    text = "".join(out)
    # A part that takes code into it may change the bot's comment above its
    # import, which said where that code was.
    for p in todo:
        for old, new in p.get("bot_edits", ()):
            if text.count(old) != 1:
                raise SystemExit(f"bot_split: the bot holds {old[:60]!r} {text.count(old)} times")
            text = text.replace(old, new)
    bot_path.write_text(text, encoding="utf-8")
    pkg.mkdir(exist_ok=True)
    for m, t in modules.items():
        (pkg / f"{m}.py").write_text(t, encoding="utf-8")
    return {m: t.count("\n") for m, t in modules.items()}


# ── check ─────────────────────────────────────────────────────────────

def git_show(rev: str, path: str) -> str | None:
    r = subprocess.run(["git", "-C", str(REPO), "show", f"{rev}:{path}"],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def git_parts(rev: str) -> dict[str, str]:
    r = subprocess.run(["git", "-C", str(REPO), "ls-tree", "--name-only", f"{rev}:{PKG}"],
                       capture_output=True, text=True)
    names = [n for n in r.stdout.split() if n.endswith(".py") and n != "__init__.py"] \
        if r.returncode == 0 else []
    return {f"{PKG}/{n}": git_show(rev, f"{PKG}/{n}") or "" for n in names}


def tree_parts(root: Path) -> dict[str, str]:
    return {f"{PKG}/{p.name}": p.read_text(encoding="utf-8")
            for p in sorted((root / PKG).glob("*.py")) if p.name != "__init__.py"} \
        if (root / PKG).is_dir() else {}


def dump(n) -> str:
    return ast.dump(n, include_attributes=False)


def inventory(files: dict[str, str]):
    """Functions and classes by name, and the other statements, of each file."""
    defs, others = collections.defaultdict(list), []
    for path, text in files.items():
        tree = ast.parse(text)
        for s, e, n in top_statements(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                defs[n.name].append((path, s, e - s + 1, dump(n)))
            else:
                others.append((path, s, n))
    return defs, others


def added_kind(path: str, n, part_bound: dict[str, set]) -> str | None:
    """The kind of a statement the move adds, or None when it is not one."""
    if isinstance(n, (ast.Import, ast.ImportFrom)):
        return "import"
    if path.startswith(PKG):
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            return "docstring"
        if dump(n) == dump(ast.parse(LOGGER).body[0]):
            return "logger"
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            name, bound = n.targets[0].id, part_bound.get(path, set())
            if name == "BOUND":
                return "BOUND"
            if name in bound and isinstance(n.value, ast.Constant) and n.value.value is None:
                return "placeholder"
    elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) and ast.unparse(n.value.func) == "_chatbot.bind":
        return "bind"
    elif dump(n) == dump(ast.parse(REGISTRY).body[0]):
        return "registry"
    return None


def import_aliases(n):
    """(module, name, alias) for each name an import binds."""
    if isinstance(n, ast.Import):
        return [(a.name, None, a.asname) for a in n.names]
    return [("." * n.level + (n.module or ""), a.name, a.asname) for a in n.names]


def import_problems(old: dict, new: dict, added_imports) -> list[str]:
    """An import the move adds must bind a name as the base bot did (the
    same module object), or be the bot's import of a part. The bot imports
    from a part exactly the names the part's moved code defines, and binds
    none of them anywhere else."""
    out = []
    base = {al for s, e, n in top_statements(ast.parse(old[BOT]))
            if isinstance(n, (ast.Import, ast.ImportFrom)) for al in import_aliases(n)}
    for path, s, n in added_imports:
        for mod, name, alias in import_aliases(n):
            if mod == "preprocessor.chatbot" and alias is None and name != "app":
                out.append(f"{path}:{s}: imports {name} from the package; only the registry `app` comes from there")
                continue
            if mod.startswith("preprocessor.chatbot") or (mod, name, alias) == ("preprocessor", "chatbot", "_chatbot"):
                continue
            if (mod, name, alias) not in base:
                out.append(f"{path}:{s}: imports {name or mod} from {mod} as the base bot did not")
    bot_tree = ast.parse(new[BOT])
    binders = collections.Counter()
    for s, e, n in top_statements(bot_tree):
        if not (isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot.")):
            binders.update(set(bound_names(n)))
    for s, e, n in top_statements(bot_tree):
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("preprocessor.chatbot."):
            path = n.module.replace(".", "/") + ".py"
            defined = set()
            for ps, pe, pn in top_statements(ast.parse(new.get(path, ""))):
                if isinstance(pn, (ast.Import, ast.ImportFrom)) and pe < first_moved_line(new.get(path, "")):
                    continue
                if added_kind(path, pn, {path: part_bound_of(new.get(path, ""))}) in (
                        "docstring", "logger", "BOUND", "placeholder"):
                    continue
                defined |= set(bound_names(pn))
            got = {a.asname or a.name for a in n.names}
            if got != defined:
                out.append(f"{BOT}:{s}: imports from {n.module} {sorted(got - defined)} it does not "
                           f"define, and leaves out {sorted(defined - got)}")
            for nm in sorted(got):
                if binders[nm]:
                    out.append(f"{BOT}:{s}: {nm} comes from {n.module} and is bound again in the bot")
    return out


def part_bound_of(text: str) -> set:
    for s, e, n in top_statements(ast.parse(text)):
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BOUND" for t in n.targets):
            return set(ast.literal_eval(n.value))
    return set()


def first_moved_line(text: str) -> int:
    """The first line of a part's moved code: after its docstring, header
    imports, logger and BOUND names."""
    tree = ast.parse(text)
    bound = part_bound_of(text)
    for s, e, n in top_statements(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            continue
        if added_kind("preprocessor/chatbot/x.py", n, {"preprocessor/chatbot/x.py": bound}):
            continue
        return s
    return 10 ** 9


def unresolved(text: str) -> dict:
    """{name: the function that reads it} for each global a module's code
    reads that the module never defines, imports or assigns, and that is no
    builtin: Python finds such a name only when the line runs."""
    top = symtable.symtable(text, "<module>", "exec")
    defined = {s.get_name() for s in top.get_symbols()
               if s.is_assigned() or s.is_imported() or s.is_namespace()} | BUILTINS | {"__spec__", "__package__"}

    def assigned_as_global(table):
        for s in table.get_symbols():
            if s.is_global() and s.is_assigned():
                defined.add(s.get_name())
        for child in table.get_children():
            assigned_as_global(child)

    out = {}

    def read(table):
        for s in table.get_symbols():
            if s.is_referenced() and s.is_global() and s.get_name() not in defined:
                out.setdefault(s.get_name(), table.get_name())
        for child in table.get_children():
            read(child)
    for child in top.get_children():
        assigned_as_global(child)
    for s in top.get_symbols():
        if s.is_referenced() and s.get_name() not in defined:
            out.setdefault(s.get_name(), "<module>")
    for child in top.get_children():
        read(child)
    return out


def handler_order(files: dict[str, str]) -> list[tuple[str, str]]:
    """(decorator and handler, file) of each handler the bot registers, in
    the order it registers them: its own where each stands, a part's where
    the bot first imports the part (after the parts that part imports
    first), each def's decorators from the innermost out."""
    trees = {path: ast.parse(text) for path, text in files.items()}
    order, loaded = [], set()

    def load(path):
        if path not in loaded and path in trees:
            loaded.add(path)
            walk(path, trees[path])

    def walk(path, tree):
        for n in tree.body:
            if isinstance(n, ast.ImportFrom) and n.module == PKG.replace("/", "."):
                for a in n.names:
                    load(f"{PKG}/{a.name}.py")
            elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith(PKG.replace("/", ".") + "."):
                load(n.module.replace(".", "/") + ".py")
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                order.extend((f"{ast.unparse(d)} {n.name}", path) for d in reversed(n.decorator_list)
                             if isinstance(d, ast.Call) and ast.unparse(d.func).startswith("app."))
    load(BOT)
    return order


def defined_names(path: str, text: str) -> set[str]:
    """The names a file of the bot defines at top level: its functions,
    classes and assignments; not its imports, and in a part not its
    docstring, logger, BOUND or the placeholders of its bound names."""
    bound = part_bound_of(text) if path.startswith(PKG) else set()
    out = set()
    for s, e, n in top_statements(ast.parse(text)):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            continue
        if path.startswith(PKG) and added_kind(path, n, {path: bound}) in (
                "docstring", "logger", "BOUND", "placeholder"):
            continue
        out |= set(bound_names(n))
    return out


def has_handlers(parts: dict[str, str], m: str) -> bool:
    text = parts.get(f"{PKG}/{m}.py", "")
    return any(isinstance(d, ast.Call) and ast.unparse(d.func).startswith("app.")
               for n in ast.parse(text).body for d in getattr(n, "decorator_list", []))


def part_closure(parts: dict[str, str], m: str) -> list[str]:
    """A part and every part its import loads, by its own imports of parts."""
    pkg, out, todo = PKG.replace("/", "."), [], [m]
    while todo:
        x = todo.pop()
        if x in out or f"{PKG}/{x}.py" not in parts:
            continue
        out.append(x)
        todo += [n.module.rsplit(".", 1)[1] for n in ast.parse(parts[f"{PKG}/{x}.py"]).body
                 if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(pkg + ".")]
    return out


def structure(files: dict[str, str]) -> tuple[list[str], list[str]]:
    """What holds of the bot and its parts in every commit, a later edit of
    a function's body included: (report lines, problems). Every top-level
    definition is in exactly one file; the bot imports back exactly the
    names each part defines and binds none of them again; every name each
    file reads resolves in that file; each part's BOUND names are bound by
    one bind call in the bot, each to the bot's object of that name, made
    before the call, and a part with no BOUND has no bind call; a part
    never imports the bot, nor a part the bot imports after it that would
    load a part with handlers early; a part with handlers takes `app` from
    the package after the bot put its registry there."""
    bad = []
    bot_stmts = top_statements(ast.parse(files[BOT]))
    parts = {p: t for p, t in files.items() if p.startswith(PKG)}
    where = collections.defaultdict(list)
    for path, text in sorted(files.items()):
        for nm in defined_names(path, text):
            where[nm].append(path)
    for nm, paths in sorted(where.items()):
        if len(paths) > 1:
            bad.append(f"{nm} is defined in {len(paths)} files: {', '.join(paths)}")
    bad += import_problems({BOT: ""}, files, [])
    for path, text in sorted(files.items()):
        for nm, at in sorted(unresolved(text).items()):
            bad.append(f"{path}: {at} reads {nm}, which the file does not define, import or bind")
    # The bot's first import of each part, its bind call of each part, and
    # where each name the bot binds is first made.
    imported_at, binds, made = {}, {}, {}
    pkg = PKG.replace("/", ".")
    for s, e, n in bot_stmts:
        if isinstance(n, ast.ImportFrom) and n.module == pkg:
            for a in n.names:
                imported_at.setdefault(a.name, s)
        elif isinstance(n, ast.ImportFrom) and (n.module or "").startswith(pkg + "."):
            imported_at.setdefault(n.module.rsplit(".", 1)[1], s)
        if added_kind(BOT, n, {}) == "bind":
            m = ast.unparse(n.value.args[0])
            if m in binds:
                bad.append(f"{BOT}:{s}: {m} is bound twice")
            binds[m] = (s, n.value.keywords)
        for nm in bound_names(n):
            made.setdefault(nm, s)
    registry_at = next((s for s, e, n in bot_stmts if dump(n) == dump(ast.parse(REGISTRY).body[0])), None)
    for path, text in sorted(parts.items()):
        m = Path(path).stem
        tree = ast.parse(text)
        if m not in imported_at:
            bad.append(f"{path}: the bot does not import it")
            continue
        bound, call = part_bound_of(text), binds.pop(f"_{m}_part", None)
        if bound and call is None:
            bad.append(f"{path}: BOUND lists names and the bot does not bind it")
        elif call is not None:
            s, kws = call
            if {k.arg for k in kws} != bound:
                bad.append(f"{BOT}:{s}: binds {m} {sorted({k.arg for k in kws} ^ bound)} against its BOUND")
            for k in kws:
                if not (isinstance(k.value, ast.Name) and k.value.id == k.arg):
                    bad.append(f"{BOT}:{s}: binds {m}'s {k.arg} to another name")
                elif made.get(k.arg, 10 ** 9) >= s:
                    bad.append(f"{BOT}:{s}: binds {m}'s {k.arg} before the bot makes it")
        for n in tree.body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                names = [n.module or ""] if isinstance(n, ast.ImportFrom) else [a.name for a in n.names]
                if any("ea_chat_bot" in x or "ea-chat-bot" in x for x in names):
                    bad.append(f"{path}: imports the bot")
            if isinstance(n, ast.ImportFrom) and (n.module or "").startswith(pkg + "."):
                # A part the bot imports later loads here, with the parts it
                # imports: harmless unless one of them registers handlers,
                # which would then register before their place.
                dep = n.module.rsplit(".", 1)[1]
                early = [x for x in part_closure(parts, dep)
                         if imported_at.get(x, 10 ** 9) >= imported_at[m] and has_handlers(parts, x)]
                if early:
                    bad.append(f"{path}: imports from {dep}, which loads {', '.join(early)} with "
                               f"handlers before the bot imports it")
        if any(isinstance(d, ast.Call) and ast.unparse(d.func).startswith("app.")
               for n in tree.body for d in getattr(n, "decorator_list", [])):
            if not any(isinstance(n, ast.ImportFrom) and n.module == pkg and [a.name for a in n.names] == ["app"]
                       for n in tree.body):
                bad.append(f"{path}: has handlers and does not import `app` from the package")
            if registry_at is None or registry_at >= imported_at[m]:
                bad.append(f"{path}: has handlers and the bot imports it before it puts `app` on the package")
    for m in sorted(binds):
        bad.append(f"{BOT}:{binds[m][0]}: binds {m}, which is no part")
    handlers = handler_order(files)
    lines = [f"{BOT} {files[BOT].count(chr(10))} lines and {len(parts)} parts: each definition in one file, "
             f"every name resolved, {sum(1 for t in parts.values() if part_bound_of(t))} parts bound after "
             f"what they get, {len(handlers)} handlers ({sum(1 for h, p in handlers if p.startswith(PKG))} in "
             f"parts) on the bot's registry"]
    return lines, bad


def move_proof(old: dict, new: dict) -> tuple[list[str], list[str]]:
    """The proof that the code moved and nothing else changed between two
    states of the bot and its parts: (report lines, differences). Every
    function and class is in the new state exactly once, with the same AST
    (decorators, signature and body); every other statement is there as it
    was; what the move adds is listed by kind, and so is such a statement
    an earlier move added and this one writes anew; every name each file
    reads resolves there, each BOUND name is bound, and the handlers
    register in the old state's order."""
    old_defs, old_other = inventory(old)
    new_defs, new_other = inventory(new)
    bad = []
    moved = collections.defaultdict(list)
    for name, olds in sorted(old_defs.items()):
        news = new_defs.get(name, [])
        if len(olds) != len(news):
            bad.append(f"{name}: {len(olds)} definition(s) before, {len(news)} now "
                       f"({', '.join(f'{p}:{s}' for p, s, _, _ in news) or 'none'})")
            continue
        for (op, os_, ol, od), (np_, ns, nl, nd) in zip(sorted(olds, key=lambda x: x[3]),
                                                        sorted(news, key=lambda x: x[3])):
            if od != nd:
                bad.append(f"{name}: the AST differs ({op}:{os_} -> {np_}:{ns})")
            elif np_ != op:
                moved[(op, np_)].append((name, nl))
    for name in sorted(set(new_defs) - set(old_defs)):
        bad.append(f"{name}: a new definition at {new_defs[name][0][0]}:{new_defs[name][0][1]}")

    part_bound = {path: part_bound_of(text) for path, text in new.items() if path.startswith(PKG)}
    old_bound = {path: part_bound_of(text) for path, text in old.items() if path.startswith(PKG)}
    left = collections.Counter(dump(n) for _, _, n in old_other)
    added = collections.Counter()
    added_imports = []
    for path, s, n in new_other:
        d = dump(n)
        if left[d]:
            left[d] -= 1
            continue
        kind = added_kind(path, n, part_bound)
        if kind:
            added[kind] += 1
            if kind == "import":
                added_imports.append((path, s, n))
        else:
            bad.append(f"{path}:{s}: a statement the base does not have: {ast.unparse(n)[:120]!r}")
    # A statement an earlier move added (an import, a docstring, BOUND and
    # its placeholders, a bind call) may be written again: a part takes more
    # code, or reads a name from a part instead of a bind. What reads the
    # names it bound is proved below: every name resolves in its file.
    gone = collections.Counter(left)
    replaced = collections.Counter()
    for path, s, n in old_other:
        if gone[dump(n)] > 0:
            gone[dump(n)] -= 1
            kind = added_kind(path, n, old_bound)
            if kind in ("import", "docstring", "BOUND", "placeholder", "bind"):
                replaced[kind] += 1
            else:
                bad.append(f"{path}:{s}: a statement that is gone: {ast.unparse(n)[:120]!r}")
    bad += import_problems(old, new, added_imports)
    for path, text in sorted(new.items()):
        for nm, where in sorted(unresolved(text).items()):
            bad.append(f"{path}: {where} reads {nm}, which the file does not define, import or bind")
    for path, text in sorted(new.items()):
        if path.startswith(PKG):
            for nm in sorted(part_bound[path] - {k.arg for s, e, n in top_statements(ast.parse(new[BOT]))
                                                 if added_kind(BOT, n, {}) == "bind"
                                                 and ast.unparse(n.value.args[0]) == f"_{Path(path).stem}_part"
                                                 for k in n.value.keywords}):
                bad.append(f"{path}: BOUND names {nm}, which the bot does not bind")
    before, after = handler_order(old), handler_order(new)
    if [h for h, _ in before] != [h for h, _ in after]:
        i = next((i for i, (a, b) in enumerate(zip(before, after)) if a[0] != b[0]), min(len(before), len(after)))
        bad.append(f"the handlers register in another order from #{i + 1}: "
                   f"{before[i:i + 1] or 'none'} at the base, {after[i:i + 1] or 'none'} now")

    lines = [f"{BOT} {old[BOT].count(chr(10))} lines before, {new[BOT].count(chr(10))} now"]
    for (src, dst), items in sorted(moved.items()):
        lines.append(f"  {src} -> {dst}: {len(items)} functions and classes, {sum(n for _, n in items)} lines")
    for path, text in new.items():
        if path.startswith(PKG) and path not in old:
            lines.append(f"  {path}: {text.count(chr(10))} lines")
    lines.append("  statements the move adds: "
                 + (", ".join(f"{v} {k}" for k, v in sorted(added.items())) or "none"))
    lines.append("  statements it writes anew in their place: "
                 + (", ".join(f"{v} {k}" for k, v in sorted(replaced.items())) or "none"))
    lines.append(f"  handlers: {len(after)}, registered in the order before "
                 f"({sum(1 for h, p in after if p.startswith(PKG))} of them in parts)")
    return lines, bad


def commit_kind(old: dict, new: dict) -> tuple[str, list[str]]:
    """("move", ...) when a definition changed file or a part is new, ("edit",
    the functions and classes changed in place, made or removed) when
    none did, ("mixed", both) when a change does both, ("none", []) when
    the bot and its parts are the same."""
    if old == new:
        return "none", []
    old_defs, new_defs = inventory(old)[0], inventory(new)[0]
    moved, edited = [], []
    for name in sorted(set(old_defs) | set(new_defs)):
        olds, news = old_defs.get(name, []), new_defs.get(name, [])
        if sorted(p for p, *_ in olds) != sorted(p for p, *_ in news) and olds and news:
            moved.append(name)
        if sorted(d for *_, d in olds) != sorted(d for *_, d in news):
            edited.append(name if olds and news else f"{name} ({'new' if news else 'removed'})")
    if any(p.startswith(PKG) and p not in old for p in new):
        moved = moved or ["a new part"]
    if moved and edited:
        return "mixed", [f"moved {', '.join(moved[:6])}", f"changed {', '.join(edited[:6])}"]
    if moved:
        return "move", moved
    return "edit", edited or ["statements outside functions and classes"]


def files_at(rev: str | None) -> dict[str, str]:
    """The bot and its parts at a revision, or in the work tree for None."""
    if rev is None:
        return {BOT: (REPO / BOT).read_text(encoding="utf-8"), **tree_parts(REPO)}
    bot = git_show(rev, BOT)
    if bot is None:
        raise SystemExit(f"bot_split: no {BOT} at {rev}")
    return {BOT: bot, **git_parts(rev)}


def git_lines(*args: str) -> list[str]:
    r = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else []


def check(base: str | None = None) -> int:
    """With `base`: the move proof from that revision to the work tree, and
    the structure. Without: the structure of the work tree, and each
    change since the merge base with origin/main (each commit, then the
    work tree) taken on its own: a change that moves code gets the move
    proof against the state before it; a change that edits code is listed
    as an edit; a change that does both fails."""
    tree = files_at(None)
    lines, bad = structure(tree)
    print(lines[0])
    if base:
        proof, diffs = move_proof(files_at(base), tree)
        print(f"base {base}: " + proof[0])
        print("\n".join(proof[1:]))
        bad += diffs
    else:
        mb = (git_lines("merge-base", "HEAD", "origin/main") or [""])[0]
        paths = [BOT, PKG]
        commits = git_lines("rev-list", "--reverse", "--no-merges", f"{mb}..HEAD", "--", *paths) if mb else []
        merges = git_lines("rev-list", "--merges", f"{mb}..HEAD", "--", *paths) if mb else []
        steps = [(c, f"{c}~1") for c in commits] + [(None, "HEAD")]
        print(f"changes since the merge base with origin/main ({mb[:8] or 'none'}):"
              + ("" if commits or files_at(None) != files_at("HEAD") else " none"))
        for c, parent in steps:
            kind, what = commit_kind(files_at(parent), files_at(c))
            if kind == "none":
                continue
            label = c[:8] if c else "work tree"
            if kind == "move":
                proof, diffs = move_proof(files_at(parent), files_at(c))
                print(f"  {label} moves code: " + "; ".join(p.strip() for p in proof[1:]))
                bad += [f"{label}: {d}" for d in diffs]
            elif kind == "edit":
                print(f"  {label} edits code in place, not a move: {', '.join(what[:8])}"
                      + (f" and {len(what) - 8} more" if len(what) > 8 else ""))
            else:
                bad.append(f"{label} moves code and changes it ({'; '.join(what)}): a move is a commit "
                           f"of its own")
        for m in merges:
            print(f"  {m[:8]} is a merge: prove a move it brings onto a new main with "
                  f"`check --base <that main>`")
    if bad:
        print(f"\n{len(bad)} problem(s):")
        for b in bad:
            print(f"  {b}")
        return 1
    print("each move changed no function or class, and the wiring holds")
    return 0


def plan() -> None:
    bot = Bot((REPO / BOT).read_text(encoding="utf-8"))
    for p in PARTS:
        if is_done(bot, p):
            print(f"{p['module']}: moved")
            continue
        spans = [bot.span_lines(sp) for sp in p["spans"]]
        print(f"{p['module']}: {sum(b - a + 1 for a, b in spans)} lines in {len(spans)} span(s) "
              f"{spans}; bound: {', '.join(p['bind']) or 'nothing' if 'bind' in p else 'what it cannot import'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="move ea-chat-bot.py's code into preprocessor/chatbot/")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    a = sub.add_parser("apply")
    a.add_argument("--parts", type=int, help="make only the first N parts")
    c = sub.add_parser("check")
    c.add_argument("--base", help="prove one move from this revision to the work tree (default: each change "
                                   "since the merge base with origin/main on its own)")
    args = ap.parse_args(argv)
    if args.cmd == "plan":
        plan()
        return 0
    if args.cmd == "apply":
        made = apply(REPO, args.parts)
        print("made: " + (", ".join(f"{m} ({n} lines)" for m, n in made.items()) or "nothing"))
        return 0
    return check(args.base)


if __name__ == "__main__":
    sys.exit(main())
